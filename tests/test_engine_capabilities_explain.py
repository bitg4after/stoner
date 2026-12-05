"""M8 explain-only: 미리보기가 실제 push 와 같은 판정을 쓰는지, 새 거부 동작, 경유·세션 없는 주소·대안 제외.
계약 테스트는 test_engine_capabilities.py (#132). 여기는 구현 PR #134 리뷰에서 나온 경우들."""
import json
import sys
import time

import pytest

from stoner import adapters, cli, mailbox, store

QUEUE = "codex-queue-worker"
PASSIVE = "codex-passive-worker"
GENERIC = "generic-pane-worker"


@pytest.fixture
def conn(monkeypatch, tmp_path):
    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.setattr(adapters, "codex_cli", lambda: "/fixture/codex")
    monkeypatch.setattr(store, "_alive", lambda pid: pid == 4242)
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {})
    monkeypatch.setattr(adapters, "cmux_surface_of", lambda pid: None)
    db = store.connect()
    now = time.time()
    with db:
        for sid, agent in ((PASSIVE, "codex"), (QUEUE, "codex"), (GENERIC, "gemini")):
            store.insert_session(db, sid, agent, None, [], str(tmp_path), 4242, now)
        adapters.codex_wait(db, QUEUE, now)
    yield db
    db.close()


@pytest.fixture
def no_effects(monkeypatch):
    def effect(*args, **kwargs):
        pytest.fail("explain attempted to notify a worker")

    originals = {}
    for name in ("push", "codex_queue", "run", "cmux_message"):
        originals[name] = getattr(adapters, name)
        monkeypatch.setattr(adapters, name, effect)
    return originals


def cli_run(monkeypatch, capsys, *argv):
    monkeypatch.setattr(sys, "argv", ["stoner", "send", "review the change", *argv])
    cli.main()
    return capsys.readouterr().out


def explain(monkeypatch, capsys, destination, *required, kind="handoff", sender="user"):
    args = ["--from", sender, "--kind", kind, "--to", destination, "--explain", "--json"]
    for name in required:
        args += ["--require", name]
    return json.loads(cli_run(monkeypatch, capsys, *args))


def delivered(conn):
    return conn.execute("SELECT session_id, adapter FROM delivery").fetchall()


def test_recorded_cmux_surface_is_not_trusted_when_the_tty_is_a_herdr_pane(conn, monkeypatch, capsys, no_effects):
    # hook 이 기록한 surface 는 herdr 안 세션이 바깥 cmux 탭에서 물려받은 값일 수 있음 → push 는 herdr 로 보냄
    with conn:
        conn.execute("UPDATE agent_session SET cmux_surface = 'outer-tab' WHERE session_id = ?", (GENERIC,))
    panes = {GENERIC: {"agent_status": "idle", "pane_id": "pane-g"}}
    monkeypatch.setattr(adapters, "herdr_agents", lambda: panes)
    plan = explain(monkeypatch, capsys, f"session:{GENERIC}", "wake@idle")
    assert plan["transport"] == "herdr-prompt"

    monkeypatch.setattr(adapters, "push", no_effects["push"])
    monkeypatch.setattr(adapters, "run", lambda argv, **kw: "ok")
    cli_run(monkeypatch, capsys, "--from", "user", "--kind", "handoff", "--to", f"session:{GENERIC}")
    assert delivered(conn) == [(GENERIC, plan["transport"])]


def test_unrecorded_cmux_tab_found_by_tty_is_previewed_as_cmux(conn, monkeypatch, capsys, no_effects):
    monkeypatch.setattr(adapters, "cmux_surface_of", lambda pid: "surface-by-tty" if pid == 4242 else None)
    plan = explain(monkeypatch, capsys, f"session:{GENERIC}", "wake@idle")
    assert (plan["transport"], plan["eligible"], plan["missing"]) == ("cmux-message", True, [])

    monkeypatch.setattr(adapters, "push", no_effects["push"])
    monkeypatch.setattr(adapters, "cmux_message", lambda surface, notice: surface == "surface-by-tty")
    cli_run(monkeypatch, capsys, "--from", "user", "--kind", "handoff", "--to", f"session:{GENERIC}")
    assert delivered(conn) == [(GENERIC, plan["transport"])]


@pytest.mark.parametrize("argv", [
    ["--to", f"session:{QUEUE}", "--require", "wake@idle"],
    ["--to", f"session:{QUEUE}", "--json"],
    ["--to", "new", "--explain"],
])
def test_preview_only_flags_refuse_instead_of_sending(conn, monkeypatch, capsys, no_effects, argv):
    monkeypatch.setattr(sys, "argv", ["stoner", "send", "review the change", "--from", "user", "--kind", "handoff", *argv])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code not in (0, None)
    assert conn.execute("SELECT COUNT(*) FROM message").fetchone() == (0,)


def test_informational_event_to_passive_inbox_is_sent_passively(conn, monkeypatch, capsys, no_effects):
    plan = explain(monkeypatch, capsys, f"session:{PASSIVE}", "wake@idle", kind="event")
    assert (plan["target"], plan["missing"], plan["eligible"]) == (PASSIVE, ["wake@idle"], False)
    assert plan["next_action"] == "send_passive"
    handoff = explain(monkeypatch, capsys, f"session:{PASSIVE}", "wake@idle")
    assert handoff["next_action"] == "select_capable_session"


def test_dispatcher_routing_is_shown_with_the_original_address(conn, monkeypatch, capsys, no_effects):
    with conn:
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', ?, ?)",
                     (GENERIC, time.time()))
    plan = explain(monkeypatch, capsys, f"session:{QUEUE}", "wake@idle", sender=PASSIVE)
    assert plan["routed_from"] == f"session:{QUEUE}"
    assert plan["target"] == GENERIC
    assert "role:dispatcher" in plan["notice"]
    assert conn.execute("SELECT COUNT(*) FROM message").fetchone() == (0,)


@pytest.mark.parametrize(("required", "action"), [((), "send"), (("wake@idle",), "not_applicable")])
def test_sessionless_address_does_not_ask_to_select_a_session(conn, monkeypatch, capsys, no_effects, required, action):
    plan = explain(monkeypatch, capsys, "channel:telegram", *required, kind="event")
    assert (plan["recipients"], plan["target"], plan["alternatives"]) == ([], None, [])
    assert plan["next_action"] == action


def test_role_sessions_are_not_suggested_as_alternatives(conn, monkeypatch, capsys, no_effects):
    assert QUEUE in explain(monkeypatch, capsys, f"session:{PASSIVE}", "wake@idle")["alternatives"]
    with conn:
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', ?, ?)",
                     (QUEUE, time.time()))
    assert explain(monkeypatch, capsys, f"session:{PASSIVE}", "wake@idle")["alternatives"] == []
    assert mailbox.pending_for(conn, PASSIVE, time.time()) == []
