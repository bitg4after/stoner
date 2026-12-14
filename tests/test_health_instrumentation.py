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
    # stoner 자기 보호는 확인창을 안 띄움 (0.2.9) → 기록도 없음
    assert _check("s1", "Bash", {"command": "stoner config set telegram_allowed_users 4242"}, "tu-self") is None
    assert _check("s1", "Bash", {"command": "ls"}, "tu-allow") in (None, "allow")
    with conn:  # 표시가 붙은 세션: push 는 확인, 비밀값 읽기는 확인창 없이 거부
        conn.execute("INSERT INTO session_guard VALUES ('s1', 'UBOB', 1.0)")
    secret = "git push origin telegram-4242"
    assert _check("s1", "Bash", {"command": secret}, "tu-ask") == guard.ASK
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
    events = {p["session"]: p for p in _rows(conn, health.WAKE_ATTEMPT)}
    assert len(_rows(conn, health.WAKE_ATTEMPT)) == 2
    assert events["live"]["transport"] == ["cmux-message", "cmux-paste"]
    assert events["live"]["engine"] == events["gone"]["engine"] == "claude"
    assert events["gone"]["reason"] == "no_surface" and events["gone"]["transport"] == []
    with conn:
        mailbox.mark_delivered(conn, [m.id for m in mailbox.pending_for(conn, "live", 106)], "live", "hook", 106)
    watchdog.check(conn, 107.0)
    assert not conn.execute("SELECT 1 FROM watchdog WHERE kind = 'wake' AND ref = 'live'").fetchone()
    assert {p["session"]: p for p in _rows(conn, health.WAKE_ATTEMPT)} == events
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


@pytest.mark.parametrize(("accepted", "contract_result", "reason"), [
    (True, None, None),
    (False, None, "queue_failed"),
    (True, "ok", None),
    (False, "not_run", "queue_failed"),
    (False, "unknown", "queue_unconfirmed"),
])
def test_push_records_codex_queue_result_without_notice(wake_env, monkeypatch, accepted, contract_result, reason):
    from stoner import engine_contract

    conn = wake_env
    now = 100
    sid = "codex-fixture"
    with conn:
        if contract_result is not None:
            key = engine_contract.TARGETS["codex-queue"]
            store.set_setting(conn, key, "on")
            store.approve_setting(conn, key)
        store.insert_session(conn, sid, "codex", None, [], "/private/fixture", os.getpid(), now - 10)
        adapters.codex_wait(conn, sid, now - 1)
        mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value=sid, body="private body",
                     now=now, priority="wake")
    monkeypatch.setattr(watchdog, "codex_cmux_surface", lambda *_: None)
    monkeypatch.setattr(adapters, "codex_queue", lambda *_: accepted)
    monkeypatch.setattr(adapters, "codex_queue_outcome", lambda *_: contract_result)
    adapters.push(conn, now, {})
    event, = _rows(conn, health.WAKE_ATTEMPT)
    assert event["engine"] == "codex"
    assert event["transport"] == ["codex-queue"]
    assert event["outcome"] == ("delivered" if accepted else "failed")
    assert event["reason"] == reason
    assert "private" not in json.dumps(event)
