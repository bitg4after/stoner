"""M6 producers on their real code paths (docs/design/m6.md): start markers, guard prompts, wake attempts,
and keeping health observations out of progress views."""
import json
import os
import time

import pytest

from stoner import adapters, digest, guard, health, hook, mailbox, report, store, top, watchdog


def _rows(conn, kind):
    return [json.loads(p) for (p,) in conn.execute("SELECT payload FROM event_log WHERE kind = ? ORDER BY id", (kind,))]


def _markers(conn):
    return sorted(p["metric"] for p in _rows(conn, health.STARTED))


@pytest.mark.parametrize("own_schema", [False, True])
def test_existing_db_with_same_schema_records_collection_start_once(own_schema):
    # A DB made by the previous release: same schema version, no health rows and no start setting.
    conn = store.connect()
    with conn:
        conn.execute("DELETE FROM event_log WHERE kind LIKE 'health.v1.%'")
        conn.execute("DELETE FROM setting WHERE key = ?", (health.STARTED_SETTING,))
    conn.close()
    conn = store.connect(own_schema=own_schema)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
    assert _markers(conn) == sorted(health.METRICS)
    conn.close()
    conn = store.connect()
    assert _markers(conn) == sorted(health.METRICS)  # 다시 열어도 한 번만


def test_collection_start_failure_does_not_block_connect():
    conn = store.connect()
    with conn:
        conn.execute("DELETE FROM event_log WHERE kind LIKE 'health.v1.%'")
        conn.execute("DELETE FROM setting WHERE key = ?", (health.STARTED_SETTING,))
        conn.execute("CREATE TRIGGER reject_health BEFORE INSERT ON event_log WHEN NEW.kind LIKE 'health.v1.%' "
                     "BEGIN SELECT RAISE(ABORT, 'fixture collection outage'); END")
    conn.close()
    conn = store.connect()
    assert conn.execute("SELECT 1").fetchone() == (1,) and _markers(conn) == []


def _check(sid, tool, tool_input, tool_use_id):
    out = guard.check({"session_id": sid, "hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input,
                       "cwd": "/repo", "tool_use_id": tool_use_id})
    return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else None


def test_guard_records_only_prompts_it_shows_without_command_text():
    conn = store.connect()
    with conn:
        store.insert_session(conn, "s1", "claude", None, [], "/repo", None, time.time())
    secret = "stoner config set telegram_allowed_users 4242"
    assert _check("s1", "Bash", {"command": secret}, "tu-ask") == guard.ASK
    assert _check("s1", "Bash", {"command": "ls"}, "tu-allow") in (None, "allow")
    with conn:  # 표시가 붙은 세션의 비밀값 읽기는 확인창 없이 거부
        conn.execute("INSERT INTO session_guard VALUES ('s1', 'UBOB', 1.0)")
    secret_file = str(guard._home() / ".aws/credentials")
    assert _check("s1", "Read", {"file_path": secret_file}, "tu-deny") == guard.DENY
    raw = conn.execute("SELECT summary || payload FROM event_log WHERE kind = ?", (health.GUARD_PROMPT,)).fetchall()
    assert [p["id"] for p in _rows(conn, health.GUARD_PROMPT)] == ["tu-ask"]
    assert "4242" not in "".join(r[0] for r in raw) and "telegram" not in "".join(r[0] for r in raw)


@pytest.fixture
def wake_env(monkeypatch):
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    monkeypatch.setattr(adapters, "cmux_message", lambda s, text: True)
    monkeypatch.setattr(adapters, "cmux_locate", lambda s: None)
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {})
    monkeypatch.setattr(watchdog, "cmux_paste", lambda s, text: True)
    monkeypatch.setattr(watchdog, "screen", lambda s: None)
    monkeypatch.setattr(watchdog, "locate_surface", lambda s, **_: "SURF")
    monkeypatch.setattr(watchdog, "orca_term", lambda s: None)
    return store.connect()


def _session(conn, sid, alive):
    hook.handle("claude", {"session_id": sid, "hook_event_name": "SessionStart", "cwd": "/tmp"}, 10.0)
    with conn:
        conn.execute("UPDATE agent_session SET pid = ?, last_seen_at = 10 WHERE session_id = ?",
                     (os.getpid() if alive else None, sid))
        if not alive:
            conn.execute("UPDATE agent_session SET ended_at = 10 WHERE session_id = ?", (sid,))
    with conn:
        mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value=sid, body="private body",
                     now=100.0, priority="wake")


def test_watchdog_records_each_wake_attempt_and_outcome(wake_env):
    conn = wake_env
    _session(conn, "live", alive=True)
    _session(conn, "gone", alive=False)  # 살릴 수단 없음 → 실패한 시도
    watchdog.check(conn, 105.0)
    watchdog.check(conn, 105.0)  # 같은 라운드 다시 불러도 새 시도가 아니면 기록 없음
    got = {p["session"]: (p["outcome"], p["adapter"]) for p in _rows(conn, health.WAKE_ATTEMPT)}
    assert got == {"live": ("delivered", "claude"), "gone": ("failed", "claude")}
    assert len(_rows(conn, health.WAKE_ATTEMPT)) == 2
    wake = health.build(conn, 0.0, 1000.0, "fixture", 1000.0)["wake"]
    assert (wake["attempts"], wake["failed"], wake["failure_rate"]) == (2, 1, 0.5)


def test_health_observations_stay_out_of_progress_views():
    conn = store.connect()
    now = time.time()
    with conn:
        conn.execute("INSERT INTO event_log (ts, kind, summary, payload, source) VALUES (?, 'pr_opened', "
                     "'visible-progress', NULL, 'sync')", (now,))
        for kind in (health.WAKE_ATTEMPT, health.GUARD_PROMPT, health.FIRST_ACCEPTANCE):
            conn.execute("INSERT INTO event_log (ts, kind, summary, payload, source) VALUES (?, ?, 'health-marker', "
                         "'{\"id\":\"x\"}', 'fixture')", (now, kind))
    logged = report.log(conn, 50)
    assert "visible-progress" in logged and "health-marker" not in logged
    shown = " ".join(i.text for i in top.event_section(conn, "/", 50, None).items) + \
        repr(top.event_section(conn, "/", 50, None).items)
    assert "visible-progress" in shown and "health-marker" not in shown
    for kind in ("daily", "weekly"):
        built = json.dumps(digest.build(conn, kind, now - 10, now + 10, "fixture", now), ensure_ascii=False)
        assert "visible-progress" in built and "health-marker" not in built


def test_weekly_html_shows_the_health_summary(monkeypatch, capsys):
    from stoner import cli
    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.setattr("sys.argv", ["stoner", "report", "weekly", "--format", "html"])
    cli.main()
    page = capsys.readouterr().out
    assert '<details class="health">' in page and "handoffs  submitted 0" in page


def test_start_setting_key_matches_the_store_fast_path():
    import inspect
    assert f"key = '{health.STARTED_SETTING}'" in inspect.getsource(store.connect)
