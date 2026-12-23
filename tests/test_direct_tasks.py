"""사용자가 직접 연 세션의 할 일 줄 (hook.did_work → agent_session.work_at → tasks.add_direct)."""
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from stoner import hook, mailbox, store, tasks, titles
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
