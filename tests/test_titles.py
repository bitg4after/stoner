import json
import time

from stoner import adapters, mailbox, store, titles, top


def write(path, entries):
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + "\n")


def test_claude_title_priority(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(titles, "_paths", {})
    monkeypatch.setattr(titles, "_seen", {})
    d = tmp_path / ".claude/projects/-x"
    d.mkdir(parents=True)
    f = d / "s1.jsonl"
    write(f, [{"type": "ai-title", "aiTitle": "자동 제목"}, {"type": "user", "message": {"content": "hi"}}])
    assert titles.meta_for("s1", "claude") == ("자동 제목", None)
    write(f, [{"type": "ai-title", "aiTitle": "자동 제목"}, {"type": "custom-title", "customTitle": "내가 붙인 이름"},
              {"type": "ai-title", "aiTitle": "새 자동 제목"}])
    import os
    os.utime(f, (time.time() + 5, time.time() + 5))
    assert titles.meta_for("s1", "claude")[0] == "내가 붙인 이름"    # /rename 이 자동 제목보다 우선
    assert titles.meta_for("nope", "claude") == (None, None)


def test_claude_title_outside_tail(tmp_path, monkeypatch):
    monkeypatch.setattr(titles, "TAIL_BYTES", 100)
    monkeypatch.setattr(titles, "_full", set())
    f = tmp_path / "s.jsonl"
    write(f, [{"type": "agent-name", "agentName": "앞쪽 이름"}] + [{"type": "user", "pad": "x" * 50}] * 5)
    assert titles._claude_meta(str(f))[0] == "앞쪽 이름"            # 끝부분에 없으면 처음부터 한 번 읽음


def test_refresh_codex(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    monkeypatch.setattr(titles, "_codex", (0.0, {}))
    (tmp_path / ".codex").mkdir()
    write(tmp_path / ".codex/session_index.jsonl", [{"id": "c1", "thread_name": "옛 이름"}, {"id": "c1", "thread_name": "DP-1 검토"}])
    conn = store.connect()
    with conn:
        conn.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at) VALUES ('c1', 'codex', 1, 1)")
    titles.refresh(conn)
    assert conn.execute("SELECT title FROM agent_session").fetchone()[0] == "DP-1 검토"


def test_continued_marker_ignored_when_old_id_resumed():
    """표시 뒤에 옛 ID 로 대화가 이어지면(resume) 합치지 않음. 표시 뒤 메타 줄·더 이른 시각 줄은 무시."""
    mark = {"type": "continued-in", "timestamp": "2026-11-10T07:16:17.401Z", "sessionId": "old",
            "continuedInSessionId": "new"}
    meta = [{"type": "cost-state"}, {"type": "queue-operation", "timestamp": "2026-11-10T07:16:18Z"}]
    lines = [json.dumps(e) for e in [mark, *meta]]
    assert titles.continued_in_from(lines)[0] == "new"
    resumed = lines + [json.dumps({"type": "user", "timestamp": "2026-11-12T01:00:00Z"})]
    assert titles.continued_in_from(resumed) is None
    again = resumed + [json.dumps(mark | {"timestamp": "2026-11-13T00:00:00Z", "continuedInSessionId": "new2"})]
    assert titles.continued_in_from(again)[0] == "new2"


def test_prompt_on_merged_old_id_reopens_it(tmp_path, monkeypatch):
    """합친 옛 ID 로 프롬프트가 오면 연결을 끊고 살림 → 그 ID 로 보낸 메시지가 다시 그 세션으로 감."""
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    from stoner import hook
    conn = store.connect()
    with conn:
        for sid in ("old", "new"):
            conn.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at) VALUES (?, 'claude', 1, 1)",
                         (sid,))
        store.merge_session(conn, "old", "new", 5)
    hook.handle("claude", {"session_id": "old", "hook_event_name": "PostToolUse", "cwd": "/tmp"}, 10.0)
    assert store.resolve_session(conn, "old") == "new"           # 도구 기록만으로는 안 끊음
    hook.handle("claude", {"session_id": "old", "hook_event_name": "UserPromptSubmit", "cwd": "/tmp", "prompt": "x"}, 11.0)
    assert conn.execute("SELECT continued_in, ended_at FROM agent_session WHERE session_id = 'old'").fetchone() == (None, None)
    with conn:
        mid = mailbox.send(conn, kind="event", sender="x", to_type="session", to_value="old", body="b", now=12)
    assert conn.execute("SELECT to_value FROM message WHERE id = ?", (mid,)).fetchone()[0] == "old"


def test_continued_session_is_merged(tmp_path, monkeypatch):
    """대화를 백그라운드로 옮겨 새 세션 ID 로 이어지면 옛 세션 기록을 새 세션으로 합치고, 옛 ID 는 연결로만 남김."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    monkeypatch.setattr(titles, "_paths", {})
    monkeypatch.setattr(titles, "_seen", {})
    d = tmp_path / ".claude/projects/-x"
    d.mkdir(parents=True)
    write(d / "old.jsonl", [{"type": "ai-title", "aiTitle": "백오피스"},
                            {"type": "continued-in", "timestamp": "2026-11-03T09:05:50.410Z", "sessionId": "old",
                             "continuedInSessionId": "new"}])
    conn = store.connect()
    with conn:
        conn.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at) VALUES ('old', 'claude', 10, 50)")
        store.touch_worktrees(conn, "old", ["/w/a", "/w/b"], 20)
        conn.execute("INSERT INTO session_pr VALUES ('old', 'https://gh/pr/1', 30)")
        mid = mailbox.send(conn, kind="event", sender="x", to_type="session", to_value="old", body="b", now=40)
    titles.refresh(conn)
    assert conn.execute("SELECT ended_at FROM agent_session WHERE session_id = 'old'").fetchone()[0] is None  # 새 세션 기록 전

    with conn:
        conn.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at) VALUES ('new', 'claude', 60, 70)")
        store.touch_worktrees(conn, "new", ["/w/a"], 65)
    titles.refresh(conn)
    old = conn.execute("SELECT continued_in, ended_at FROM agent_session WHERE session_id = 'old'").fetchone()
    assert old == ("new", 1793696750.41)
    assert conn.execute("SELECT started_at FROM agent_session WHERE session_id = 'new'").fetchone()[0] == 10
    assert conn.execute("SELECT session_id, worktree_path, first_seen_at, last_seen_at, touches FROM session_worktree "
                        "ORDER BY worktree_path").fetchall() == [("new", "/w/a", 20, 65, 2), ("new", "/w/b", 20, 20, 1)]
    assert conn.execute("SELECT session_id FROM session_pr").fetchall() == [("new",)]
    assert conn.execute("SELECT to_value FROM message WHERE id = ?", (mid,)).fetchone()[0] == "new"
    with conn:
        later = mailbox.send(conn, kind="event", sender="x", to_type="session", to_value="old", body="b", now=80)
    assert conn.execute("SELECT to_value FROM message WHERE id = ?", (later,)).fetchone()[0] == "new"  # 옛 ID 로 보내도

    herdr_out = json.dumps({"result": {"agents": [{"pane_id": "wX:p2", "agent_session": {"value": "old"}}]}})
    monkeypatch.setattr(adapters, "run", lambda *a, **k: herdr_out)
    assert adapters.herdr_agents()["new"]["pane_id"] == "wX:p2"     # herdr 는 옛 ID 로만 알고 있음

    _, old_lines = top.detail(conn, "session", "old", 2e9, "/")
    _, new_lines = top.detail(conn, "session", "new", 2e9, "/")
    assert any(getattr(x, "ref", None) == "new" and "→ new" in x.text for x in old_lines)
    assert any("이전 ID" in str(x) and "old" in str(x) for x in new_lines)


def test_merge_moves_dispatcher_records_and_fixes_old_ones(tmp_path, monkeypatch):
    """대화가 새 세션 ID 로 이어지면 dispatcher 역할·띄운 기록도 따라감. 예전 merge 가 옛 ID 에 남긴 기록은 refresh 가 옮김."""
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    conn = store.connect()
    with conn:
        for sid in ("old", "new", "legacy", "now"):
            store.insert_session(conn, sid, "claude", None, [], "/tmp", None, 1)
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', 'old', 1)")
        conn.execute("INSERT INTO spawned_session (session_id, spawned_at) VALUES ('old', 1)")
        store.merge_session(conn, "old", "new", 5)
    assert conn.execute("SELECT session_id FROM session_role").fetchall() == [("new",)]
    assert conn.execute("SELECT session_id FROM spawned_session").fetchall() == [("new",)]
    with conn:  # 옮기기 전 코드로 합친 기록: continued_in 만 생기고 역할·띄운 기록은 옛 ID 에 남음
        conn.execute("UPDATE session_role SET role = 'other', session_id = 'legacy'")
        conn.execute("UPDATE spawned_session SET session_id = 'legacy'")
        conn.execute("UPDATE agent_session SET continued_in = 'now' WHERE session_id = 'legacy'")
    titles.refresh(conn)
    assert conn.execute("SELECT session_id FROM session_role").fetchall() == [("now",)]
    assert conn.execute("SELECT session_id FROM spawned_session").fetchall() == [("now",)]
    assert store.fix_continued_dispatcher_records(conn) == 0  # 한 번 옮기면 할 일 없음


def test_refresh_reads_transcripts_outside_write_lock(tmp_path, monkeypatch):
    """대화 기록 읽기 중에는 쓰기 트랜잭션이 없어야 함. 첫 세션 제목 UPDATE 뒤에 다음 세션 기록(수백 MB 일 수 있음)을
    읽으면 그동안 쓰기 잠금을 쥐어 listen·send 가 'database is locked' 로 죽음 (2026-12-06, stoner top·sync)."""
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    conn = store.connect()
    with conn:
        for sid in ("a", "b", "c"):
            conn.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at) VALUES (?, 'claude', 1, 1)",
                         (sid,))
    in_tx = []

    def fake(sid, agent, work):
        in_tx.append(conn.in_transaction)
        return f"제목 {sid}", None

    monkeypatch.setattr(titles, "_title_for", fake)
    titles.refresh(conn)
    assert in_tx == [False, False, False]
    assert conn.execute("SELECT title FROM agent_session ORDER BY session_id").fetchall() == [
        ("제목 a",), ("제목 b",), ("제목 c",)]
    in_tx.clear()
    titles.refresh_all(conn)
    assert in_tx and not any(in_tx)


def test_refresh_keeps_title_written_while_reading(tmp_path, monkeypatch):
    """리뷰 #177 ①: 대화 기록을 읽는 동안 다른 연결이 쓴 제목을 옛 파일 제목으로 덮어쓰지 않음 (refresh·refresh_all)."""
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    conn = store.connect()
    with conn:
        conn.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at, title) "
                     "VALUES ('a', 'claude', 1, 1, NULL), ('b', 'claude', 1, 1, '옛 제목')")
    other = store.connect()

    def fake(sid, agent, work):
        if sid == "b":  # 두 번째 세션을 읽는 동안 다른 연결이 두 세션 제목을 바꿈
            with other:
                other.execute("UPDATE agent_session SET title = '새 제목 ' || session_id")
        return "파일 제목", None

    monkeypatch.setattr(titles, "_title_for", fake)
    titles.refresh_all(conn)
    conn.commit()
    assert conn.execute("SELECT title FROM agent_session WHERE session_id = 'a'").fetchone()[0] == "새 제목 a"
    with conn:
        conn.execute("UPDATE agent_session SET title = '옛 제목'")
    titles.refresh(conn)
    assert dict(conn.execute("SELECT session_id, title FROM agent_session")) == {"a": "새 제목 a", "b": "새 제목 b"}


def test_refresh_all_merge_recheck_and_move_under_one_lock(tmp_path, monkeypatch):
    """리뷰 #177 r2 ②: refresh_all 이 A 의 이관 자격을 확인한 직후 다른 연결이 A 를 C 로 이관하려 해도 끼어들지 못함
    → A 의 continued_in 과 A 의 PR 기록 소유자가 같음 (고치기 전: continued_in=B, PR 은 C)."""
    import sqlite3
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    conn = store.connect()
    with conn:
        conn.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at, title) "
                     "VALUES ('A', 'claude', 1, 1, 't'), ('B', 'claude', 2, 2, 't'), ('C', 'claude', 3, 3, 't')")
        conn.execute("INSERT INTO session_pr VALUES ('A', 'https://github.com/o/r/pull/1', 1)")
    other = sqlite3.connect(str(tmp_path / "db.sqlite"), timeout=0.1)
    real, blocked = titles._unmerged, []

    def unmerged(c, sid):
        ok = real(c, sid)
        if sid == "A" and not blocked:  # 확인 직후 다른 연결이 A → C 이관을 시도
            try:
                with other:
                    store.merge_session(other, "A", "C", 5)
                blocked.append(False)
            except sqlite3.OperationalError:
                blocked.append(True)
        return ok

    monkeypatch.setattr(titles, "_unmerged", unmerged)
    monkeypatch.setattr(titles, "_title_for", lambda sid, agent, work: (None, ("B", 4) if sid == "A" else None))
    with conn:
        titles.refresh_all(conn)
    cont = conn.execute("SELECT continued_in FROM agent_session WHERE session_id = 'A'").fetchone()[0]
    owner = conn.execute("SELECT session_id FROM session_pr").fetchone()[0]
    assert blocked == [True] and cont == owner == "B"
