"""사용자가 직접 연 세션의 할 일 줄 (hook.did_work → agent_session.work_at → tasks.add_direct)."""
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from stoner import hook, ingress, mailbox, runask, store, tasks, titles, watcher
from tests.test_native_compare import base_env, seed_db

NOW = 1_800_000_000.0
DISP, DIRECT = "disp-session-1", "direct-session-1"


def tool(name, **tool_input):
    return {"hook_event_name": "PostToolUse", "cwd": "/Users/nobody/repo", "tool_name": name, "tool_input": tool_input}


WORK = {
    "edit": tool("Edit", file_path="/Users/nobody/repo/a.py"),
    "relative": tool("Write", file_path="docs/a.md"),
    "outside repo": tool("Write", file_path="/Users/nobody/Documents/plan.html"),
    "notebook": tool("NotebookEdit", notebook_path="/Users/nobody/a.ipynb"),
    "patch": tool("apply_patch", input="*** Begin Patch\n*** Update File: src/x.py\n*** End Patch"),
    "commit": tool("Bash", command="cd /tmp/x && git commit -m 'a'"),
    "commit in dir": tool("Bash", command="GIT_EDITOR=true git -C /Users/nobody/repo -c user.name=x commit --amend"),
    "push": tool("Bash", cmd=["git push", "echo ok"]),
    "worktree": tool("Bash", command="git worktree add ../x -b feat/x"),
    "branch": tool("Bash", command="git fetch; git switch -c feat/x"),
}
LOOKUP = {
    "read": tool("Read", file_path="/Users/nobody/repo/a.py"),
    "search": tool("Bash", command="rg 'git commit' /Users/nobody/repo; git log --oneline; git status"),
    "list worktrees": tool("Bash", command="git worktree list && git checkout main && git switch main"),
    "commit-graph": tool("Bash", command="git commit-graph verify"),
    "temp script": tool("Write", file_path="/private/tmp/claude/q.py"),
    "temp var": tool("Write", file_path="/var/folders/a/q.sql"),
    "memory": tool("Write", file_path="~/.claude/projects/p/memory/a.md"),
    "failed edit": {**tool("Edit", file_path="/Users/nobody/repo/a.py"), "hook_event_name": "PostToolUseFailure"},
    "no input": {"hook_event_name": "PostToolUse", "cwd": "/Users/nobody/repo", "tool_name": "Bash"},
}


@pytest.mark.parametrize("payload", WORK.values(), ids=WORK)
def test_work_signal(payload):
    assert hook.did_work(payload)


@pytest.mark.parametrize("payload", LOOKUP.values(), ids=LOOKUP)
def test_lookup_is_not_work(payload):
    assert not hook.did_work(payload)


def test_native_hook_records_same_work_signal(native_dir, tmp_path):
    cases = {**WORK, **LOOKUP}

    def fill(conn):
        for name in cases:
            store.insert_session(conn, name, "claude", "1", [], "/x", os.getpid(), 1.0)
    out = {}
    for impl, cmd in (("py", [sys.executable, "-m", "stoner.entry", "hook", "claude"]),
                      ("rs", [str(native_dir / "stoner-hook"), "claude"])):
        root = tmp_path / impl
        root.mkdir()
        seed_db(root / "db.sqlite", fill)
        # Rust 가 Python 에 넘기면 차이를 못 보므로 넘기지 못하게 함
        env = base_env(root, HOME="/Users/nobody", **({"STONER_PYTHON": "/usr/bin/false"} if impl == "rs" else {}))
        for name, payload in cases.items():
            subprocess.run(cmd, input=json.dumps({**payload, "session_id": name}), text=True, env=env, check=True)
        conn = sqlite3.connect(root / "db.sqlite")
        out[impl] = {n for (n,) in conn.execute("SELECT session_id FROM agent_session WHERE work_at IS NOT NULL")}
        assert conn.execute("SELECT COUNT(*) FROM agent_session WHERE last_seen_at > 1").fetchone()[0] == len(cases)
        conn.close()
    assert out["py"] == out["rs"] == set(WORK)


@pytest.fixture
def conn(monkeypatch):
    monkeypatch.setattr(titles, "meta_for", lambda sid, agent: ("릴레이 설정 정리", None))
    c = store.connect()
    with c:
        for sid in (DISP, DIRECT):
            store.insert_session(c, sid, "claude", "1", [], "/x", os.getpid(), NOW - 1000)
            c.execute("UPDATE agent_session SET last_prompt_at = ?, work_at = ? WHERE session_id = ?", (NOW - 900, NOW - 800, sid))
        c.execute("INSERT INTO spawned_session (session_id, spawned_at) VALUES (?, 1.0)", (DISP,))
    yield c
    c.close()


def change(conn, sql, *args):
    with conn:
        conn.execute(sql, args)


def rows(conn):
    return conn.execute("SELECT title, owner, state FROM task ORDER BY id").fetchall()


def test_working_session_gets_one_row(conn):
    assert tasks.add_direct(conn, NOW) == 1
    assert tasks.add_direct(conn, NOW + 60) == 0
    assert rows(conn) == [("릴레이 설정 정리", DIRECT, "working")]  # dispatcher 세션은 빠짐
    assert conn.execute("SELECT COUNT(*) FROM assignment").fetchone()[0] == 0  # 자동 재배정 대상이 아님


@pytest.mark.parametrize("column", ["work_at", "last_prompt_at"])
def test_no_row_without_work_or_prompt(conn, column):
    change(conn, f"UPDATE agent_session SET {column} = NULL")
    assert tasks.add_direct(conn, NOW) == 0


def test_no_row_for_ended_or_dead_session(conn):
    change(conn, "UPDATE agent_session SET ended_at = ?", NOW)
    assert tasks.add_direct(conn, NOW) == 0
    change(conn, "UPDATE agent_session SET ended_at = NULL, pid = 99999999")
    assert tasks.add_direct(conn, NOW) == 0


def test_no_row_for_launched_worker(conn):
    change(conn, "INSERT INTO spawned_work (session_id, spawned_at) VALUES (?, 1.0)", DIRECT)
    assert tasks.add_direct(conn, NOW) == 0


@pytest.mark.parametrize("state", ["working", "done", "declined"])
def test_manual_row_is_not_duplicated(conn, state):
    with conn:
        tasks.add(conn, "손으로 넣음", NOW - 100, owner=DIRECT, state=state)
    assert tasks.add_direct(conn, NOW) == 0
    assert len(rows(conn)) == 1


def test_handoff_row_is_not_duplicated_even_after_reassign(conn):
    with conn:
        mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=DIRECT, body="할 일", now=NOW - 100)
        store.insert_session(conn, "other", "claude", "1", [], "/x", os.getpid(), NOW)
        tid = conn.execute("SELECT id FROM task").fetchone()[0]
        tasks.update(conn, tid, NOW - 50, owner="other")
    assert tasks.add_direct(conn, NOW) == 0
    assert len(rows(conn)) == 1


def test_row_follows_continued_session(conn):
    tasks.add_direct(conn, NOW)
    with conn:
        store.insert_session(conn, "next", "claude", "1", [], "/x", os.getpid(), NOW)
        assert store.merge_session(conn, DIRECT, "next", NOW)
    assert tasks.add_direct(conn, NOW + 60) == 0
    assert [r[1] for r in rows(conn)] == ["next"]


def test_work_before_continuation_still_counts(conn):
    with conn:
        store.insert_session(conn, "next", "claude", "1", [], "/x", os.getpid(), NOW)
        store.merge_session(conn, DIRECT, "next", NOW)
    assert tasks.add_direct(conn, NOW) == 1
    assert [r[1] for r in rows(conn)] == ["next"]


def test_ended_session_moves_to_needs_check(conn):
    tasks.add_direct(conn, NOW)
    change(conn, "UPDATE agent_session SET ended_at = ? WHERE session_id = ?", NOW + 10, DIRECT)
    assert [r.shown_state for r in tasks.board(conn, NOW + 20)[0]] == [tasks.OWNER_ENDED]


def test_row_added_while_reading_titles_wins(conn, monkeypatch):
    def meta(sid, agent):
        other = store.connect()
        with other:
            tasks.add(other, "먼저 넣음", NOW, owner=DIRECT)
        other.close()
        return "늦은 제목", None
    monkeypatch.setattr(titles, "meta_for", meta)
    assert tasks.add_direct(conn, NOW) == 0
    assert [r[0] for r in rows(conn)] == ["먼저 넣음"]


@pytest.mark.parametrize("agent,path,lines", [
    ("claude", ".claude/projects/p/{sid}.jsonl", [
        {"type": "user", "isMeta": True, "message": {"content": "숨은 글"}},
        {"type": "user", "message": {"content": "<command-name>/clear</command-name>"}},
        {"type": "user", "message": {"content": "배포 스크립트 고쳐줘\n자세한 설명"}},
        {"type": "user", "message": {"content": "다음 말"}}]),
    ("codex", ".codex/sessions/2027/01/15/rollout-1-{sid}.jsonl", [
        {"type": "session_meta", "payload": {"id": DIRECT}},
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"text": "<environment_context>"}]}},
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
            {"text": "배포 스크립트 고쳐줘\n자세한 설명"}]}}]),
])
def test_first_prompt_titles_unnamed_session(conn, monkeypatch, tmp_path, agent, path, lines):
    monkeypatch.setattr(titles, "meta_for", lambda sid, agent: (None, None))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    change(conn, "UPDATE agent_session SET agent = ?", agent)
    assert tasks.add_direct(conn, NOW) == 0  # 아직 제목도 대화 기록도 없음 → 다음 회차
    f = tmp_path / path.format(sid=DIRECT)
    f.parent.mkdir(parents=True)
    f.write_text("".join(json.dumps(x, separators=(",", ":")) + "\n" for x in lines))
    assert tasks.add_direct(conn, NOW) == 1
    assert rows(conn)[0][0] == "배포 스크립트 고쳐줘"


# ---------- #373 후속 ----------

def end(conn, at=NOW + 10):
    change(conn, "UPDATE agent_session SET ended_at = ? WHERE session_id = ?", at, DIRECT)


def handoff(conn, body="넘긴 일", at=NOW + 30, **kw):
    with conn:
        return mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=DIRECT, body=body, now=at, **kw)


def test_row_closes_when_session_ends_and_reopens_on_new_prompt(conn):
    tasks.add_direct(conn, NOW)
    assert tasks.close_direct(conn, NOW + 5) == 0
    end(conn)
    assert tasks.close_direct(conn, NOW + 60) == 1
    assert tasks.close_direct(conn, NOW + 120) == 0
    assert rows(conn) == [("릴레이 설정 정리", DIRECT, "done")]
    assert tasks.board(conn, NOW + 60)[0] == []
    change(conn, "UPDATE agent_session SET ended_at = NULL WHERE session_id = ?", DIRECT)  # claude -r: 열기만 함
    assert tasks.close_direct(conn, NOW + 180) == 0
    change(conn, "UPDATE agent_session SET last_prompt_at = ? WHERE session_id = ?", NOW + 200, DIRECT)
    assert tasks.close_direct(conn, NOW + 240) == 1
    assert rows(conn) == [("릴레이 설정 정리", DIRECT, "working")]
    assert conn.execute("SELECT done_at, note FROM task").fetchone() == (None, None)


@pytest.mark.parametrize("agent, closed", [("claude", 1), ("codex", 0)])  # Codex 는 데몬 pid 라 종료 근거가 아님
def test_dead_process_closes_row(conn, agent, closed):
    tasks.add_direct(conn, NOW)
    change(conn, "UPDATE agent_session SET pid = 99999999, agent = ? WHERE session_id = ?", agent, DIRECT)
    assert tasks.close_direct(conn, NOW + 60) == closed


@pytest.mark.parametrize("touch", [{"state": "waiting-user"}, {"next_step": "내일 이어서"}, {"title": "직접 고친 제목"}])
def test_row_someone_edited_stays_open(conn, touch):
    tasks.add_direct(conn, NOW)
    with conn:
        tasks.update(conn, 1, NOW + 5, **touch)
    end(conn)
    assert tasks.close_direct(conn, NOW + 60) == 0


def test_manually_finished_row_is_not_reopened(conn):
    tasks.add_direct(conn, NOW)
    with conn:
        tasks.update(conn, 1, NOW + 5, state="done")
    change(conn, "UPDATE agent_session SET last_prompt_at = ? WHERE session_id = ?", NOW + 20, DIRECT)
    assert tasks.close_direct(conn, NOW + 60) == 0


def test_handoff_and_manual_rows_stay_open_when_session_ends(conn):
    with conn:
        tasks.add(conn, "손으로 넣음", NOW, owner=DIRECT)
    handoff(conn)
    end(conn, NOW + 40)
    assert tasks.close_direct(conn, NOW + 60) == 0
    assert [r[2] for r in rows(conn)] == ["working", "working"]


def test_watcher_reports_only_rows_that_do_not_close_themselves(conn):
    tasks.add_direct(conn, NOW)
    with conn:
        tasks.add(conn, "손으로 넣음", NOW, owner=DIRECT)
        old = tasks.add(conn, "옛 줄", NOW, owner=DIRECT)
        conn.execute("UPDATE task SET title_origin = NULL WHERE id = ?", (old,))  # title_origin 이 없던 때 만든 줄
    end(conn)
    assert set(watcher.local(conn, NOW + 20)) == {"task #2", "task #3"}


def test_unreadable_transcript_does_not_block_other_sessions(conn, monkeypatch):
    def meta(sid, agent):
        if sid == DIRECT:
            raise PermissionError(sid)
        return "다른 일", None
    monkeypatch.setattr(titles, "meta_for", meta)
    with conn:
        store.insert_session(conn, "direct-session-2", "claude", "1", [], "/x", os.getpid(), NOW)
        conn.execute("UPDATE agent_session SET last_prompt_at = ?, work_at = ? WHERE session_id = 'direct-session-2'", (NOW, NOW))
    assert tasks.add_direct(conn, NOW) == 1
    assert rows(conn) == [("다른 일", "direct-session-2", "working")]


def test_former_dispatcher_gets_no_row(conn):
    with conn:
        conn.execute("DELETE FROM spawned_session")  # 직접 맡은 세션이거나 띄운 기록이 7일 뒤 지워짐
        ingress.assign(conn, DISP, NOW - 500)
        ingress.assign(conn, "new-dispatcher", NOW - 400)
        store.insert_session(conn, "next", "claude", "1", [], "/x", os.getpid(), NOW)
        store.merge_session(conn, DISP, "next", NOW)  # 그 뒤 다른 ID 로 이어져도
    assert tasks.add_direct(conn, NOW) == 1
    assert [r[1] for r in rows(conn)] == [DIRECT]


def test_released_dispatcher_gets_no_row(conn):
    with conn:
        conn.execute("DELETE FROM spawned_session")
        ingress.assign(conn, DISP, NOW - 500)
        ingress.unassign(conn)
    assert tasks.add_direct(conn, NOW) == 1
    assert [r[1] for r in rows(conn)] == [DIRECT]


def test_handoff_takes_over_the_automatic_row(conn):
    tasks.add_direct(conn, NOW)
    mid = handoff(conn, subject="리뷰 반영")
    assert rows(conn) == [("리뷰 반영", DIRECT, "working")]
    assert conn.execute("SELECT handoff_id FROM task").fetchone() == (mid,)
    assert conn.execute("SELECT session_id, handoff_id FROM assignment").fetchall() == [(DIRECT, mid)]
    with conn:
        mailbox.ack(conn, mid, DIRECT, NOW + 50, state="completed")
    assert rows(conn)[0][2] == "done"
    handoff(conn, "둘째 일", NOW + 60)  # 이미 handoff 의 줄이면 전처럼 따로 한 줄
    assert [r[0] for r in rows(conn)] == ["리뷰 반영", "둘째 일"]


def test_existing_request_row_replaces_the_automatic_row(conn):
    with conn:
        store.set_setting(conn, "telegram_allowed_users", "U1")
        request = mailbox.send(conn, kind="event", sender="external:telegram", to_type="session", to_value=DISP,
                               body="배포해줘", now=NOW - 500, external_ok=True)
        conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, status, message_id, received_at) "
                     "VALUES ('telegram', 'T1:1', 'T1', 'U1', '배포해줘', 'routed', ?, ?)", (request, NOW - 500))
        tasks.add(conn, "배포해줘", NOW - 400, source_id=request, title_origin="auto")
    assert tasks.add_direct(conn, NOW) == 1
    mid = handoff(conn, refs=[f"#{request}"])
    assert [(r[1], r[2]) for r in rows(conn)] == [(DIRECT, "working"), (DIRECT, "done")]
    assert conn.execute("SELECT handoff_id FROM task WHERE id = 1").fetchone() == (mid,)
    change(conn, "UPDATE agent_session SET last_prompt_at = ? WHERE session_id = ?", NOW + 50, DIRECT)
    assert tasks.close_direct(conn, NOW + 60) == 0  # 합친 줄은 되살아나지 않음


@pytest.mark.parametrize("text, secret", [
    ("비번은 hunter2 야", "hunter2"), ("서버 비밀번호: tiger", "tiger"), ("비번이 1234", "1234"), ("비번 hunter2 로 접속", "hunter2"),
    ("비밀 번호는 '호랑이 셋'", "호랑이 셋"), ("pw는 abcd", "abcd"), ("비번은hunter2", "hunter2"), ("비번 P@ssword", "P@ssword"),
    ("인증번호는 482913", "482913"), ("토큰은 a1b2c3d4e5 로 해", "a1b2c3d4e5"),
])
def test_korean_secret_sentence_is_masked_in_title(conn, monkeypatch, text, secret):
    monkeypatch.setattr(titles, "meta_for", lambda sid, agent: (text, None))
    assert tasks.add_direct(conn, NOW) == 1
    title = rows(conn)[0][0]
    assert secret not in title and runask.MASK in title


@pytest.mark.parametrize("text", [
    "비밀번호 재설정 화면 고쳐줘", "비밀번호는 8자 이상이어야 해", "비번이 틀렸다고 나와", "암호화는 AES로 바꿔줘", "비밀번호 UI 수정",
    "비밀번호 DP-1459 반영", "PW=$HOME/x make", "토큰은 usage.py 에서 세고 있어", "토큰 사용량 표시", "인증번호가 안 와",
])
def test_ordinary_korean_sentence_is_not_masked(text):
    assert runask.mask(text) == text
