"""M8 enforcement: send --require 가 explain 과 같은 판정으로 새 배정을 거름.
모드 capability_routing = off | warn(기본) | enforce(터미널 승인한 값일 때만). 명시 대상(session:)은
capability_routing_explicit = warn(기본) | enforce(터미널 승인) 일 때만 거절. 설계: docs/design/m8.md"""
import json
import sys
import time

import pytest

from stoner import adapters, cli, engine_capabilities, ingress, store

QUEUE = "codex-queue-worker"      # 쉬는 Codex: codex queue 로 깨울 수 있음
PASSIVE = "codex-passive-worker"  # hook 없는 Codex: 깨울 방법 없음 (수동 우편함)
GENERIC = "generic-pane-worker"   # 전달 방식 없음
DISPATCHER = "dispatcher-session"


@pytest.fixture
def conn(monkeypatch, tmp_path):
    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.setattr(adapters, "codex_cli", lambda: "/fixture/codex")
    monkeypatch.setattr(store, "_alive", lambda pid: pid == 4242)
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {})
    monkeypatch.setattr(adapters, "cmux_surface_of", lambda pid: None)
    monkeypatch.setattr(adapters, "push", lambda conn, now, herdr=None: [])
    db = store.connect()
    now = time.time()
    with db:
        for sid, agent in ((PASSIVE, "codex"), (QUEUE, "codex"), (GENERIC, "gemini")):
            store.insert_session(db, sid, agent, None, [], str(tmp_path), 4242, now)
        adapters.codex_wait(db, QUEUE, now)
    yield db
    db.close()


def with_dispatcher(conn):
    with conn:
        store.insert_session(conn, DISPATCHER, "claude", None, [], "/", 4242, time.time())
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', ?, ?)",
                     (DISPATCHER, time.time()))


def setting(conn, key, value, approved=False):
    with conn:
        store.set_setting(conn, key, value)
        if approved:  # 사람이 터미널에서 숫자를 따라 친 것과 같은 기록 (테스트는 터미널이 아니라 직접 남김)
            store.approve_setting(conn, key)


def send(monkeypatch, capsys, destination, *required, kind="handoff", sender="user"):
    argv = ["stoner", "send", "review the change", "--from", sender, "--kind", kind, "--to", destination]
    for name in required:
        argv += ["--require", name]
    monkeypatch.setattr(sys, "argv", argv)
    code, reason = 0, ""
    try:
        cli.main()
    except SystemExit as e:  # 문자열 종료 사유는 인터프리터가 stderr 로 찍음
        code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        reason = e.code if isinstance(e.code, str) else ""
    out = capsys.readouterr()
    return code, out.out, out.err + reason


def messages(conn, to_value=None):
    rows = conn.execute("SELECT kind, sender, to_type, to_value, body FROM message ORDER BY created_at").fetchall()
    return [r for r in rows if to_value is None or r[3] == to_value]


# ---------- 모드 판정 ----------

def test_default_mode_is_warn(conn):
    assert engine_capabilities.mode(conn) == "warn"
    assert engine_capabilities.explicit_mode(conn) == "warn"


def test_enforce_without_terminal_approval_stays_warn(conn):
    setting(conn, engine_capabilities.MODE, "enforce")
    setting(conn, engine_capabilities.EXPLICIT, "enforce")
    assert engine_capabilities.mode(conn) == "warn"
    assert engine_capabilities.explicit_mode(conn) == "warn"
    setting(conn, engine_capabilities.MODE, "enforce", approved=True)
    assert engine_capabilities.mode(conn) == "enforce"


def test_off_and_warn_need_no_approval_and_unknown_value_is_warn(conn):
    setting(conn, engine_capabilities.MODE, "off")
    assert engine_capabilities.mode(conn) == "off"
    setting(conn, engine_capabilities.MODE, "bogus")
    assert engine_capabilities.mode(conn) == "warn"


def test_config_set_validates_and_does_not_approve_from_an_agent_shell(conn, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["stoner", "config", "set", engine_capabilities.MODE, "bogus"])
    with pytest.raises(SystemExit):
        cli.main()
    monkeypatch.setattr(sys, "argv", ["stoner", "config", "set", engine_capabilities.MODE, "enforce"])
    cli.main()
    assert store.get_setting(conn, engine_capabilities.MODE, "") == "enforce"
    assert engine_capabilities.mode(conn) == "warn"  # 에이전트 셸(테스트)은 숫자 승인을 못 함


def test_changing_the_value_drops_an_earlier_approval(conn, monkeypatch, capsys):
    setting(conn, engine_capabilities.MODE, "enforce", approved=True)
    for value in ("warn", "enforce"):
        monkeypatch.setattr(sys, "argv", ["stoner", "config", "set", engine_capabilities.MODE, value])
        cli.main()
    assert engine_capabilities.mode(conn) == "warn"


@pytest.mark.parametrize(("alias", "name"), [("wake", "wake@idle"), ("resume", "resume@exited"), ("ask", "ask.present")])
def test_short_capability_names(alias, name):
    assert engine_capabilities.normalize([alias, name]) == [name]


def test_unknown_capability_is_refused(conn, monkeypatch, capsys):
    code, _, _ = send(monkeypatch, capsys, f"session:{QUEUE}", "teleport")
    assert code != 0
    assert messages(conn) == []


# ---------- warn (기본) ----------

def test_warn_sends_and_tells_the_dispatcher(conn, monkeypatch, capsys):
    with_dispatcher(conn)
    code, out, err = send(monkeypatch, capsys, f"session:{PASSIVE}", "wake")
    assert code == 0
    assert [m[:4] for m in messages(conn, PASSIVE)] == [("handoff", "user", "session", PASSIVE)]
    assert "wake@idle" in err and QUEUE[:8] in err  # 부족한 능력과 대안
    notes = messages(conn, DISPATCHER)
    assert len(notes) == 1 and notes[0][:2] == ("event", "stoner")
    assert PASSIVE[:8] in notes[0][4] and "wake@idle" in notes[0][4]


def test_warn_from_the_dispatcher_itself_only_prints(conn, monkeypatch, capsys):
    with_dispatcher(conn)
    code, _, err = send(monkeypatch, capsys, f"session:{PASSIVE}", "wake@idle", sender=DISPATCHER)
    assert code == 0 and "wake@idle" in err
    assert messages(conn, DISPATCHER) == []
    assert len(messages(conn, PASSIVE)) == 1


def test_off_sends_without_warning(conn, monkeypatch, capsys):
    with_dispatcher(conn)
    setting(conn, engine_capabilities.MODE, "off")
    code, _, err = send(monkeypatch, capsys, f"session:{PASSIVE}", "wake@idle")
    assert code == 0 and "wake@idle" not in err
    assert messages(conn, DISPATCHER) == []
    assert len(messages(conn, PASSIVE)) == 1


def test_capable_target_passes_silently(conn, monkeypatch, capsys):
    with_dispatcher(conn)
    setting(conn, engine_capabilities.MODE, "enforce", approved=True)
    setting(conn, engine_capabilities.EXPLICIT, "enforce", approved=True)
    code, _, err = send(monkeypatch, capsys, f"session:{QUEUE}", "wake@idle")
    assert code == 0 and "wake@idle" not in err
    assert messages(conn, DISPATCHER) == []


def test_no_requirement_changes_nothing(conn, monkeypatch, capsys):
    setting(conn, engine_capabilities.MODE, "enforce", approved=True)
    setting(conn, engine_capabilities.EXPLICIT, "enforce", approved=True)
    code, _, _ = send(monkeypatch, capsys, f"session:{PASSIVE}")
    assert code == 0 and len(messages(conn, PASSIVE)) == 1


# ---------- enforce ----------

def test_enforce_refuses_an_implicit_address_and_suggests_alternatives(conn, monkeypatch, capsys):
    setting(conn, engine_capabilities.MODE, "enforce", approved=True)
    code, _, err = send(monkeypatch, capsys, "agent:gemini", "wake@idle")
    assert code != 0
    assert messages(conn) == []
    assert "wake@idle" in err and QUEUE[:8] in err


def test_enforce_only_warns_for_an_explicit_target_by_default(conn, monkeypatch, capsys):
    setting(conn, engine_capabilities.MODE, "enforce", approved=True)
    code, _, err = send(monkeypatch, capsys, f"session:{PASSIVE}", "wake@idle")
    assert code == 0 and "wake@idle" in err
    assert len(messages(conn, PASSIVE)) == 1


def test_enforce_refuses_an_explicit_target_when_approved(conn, monkeypatch, capsys):
    setting(conn, engine_capabilities.MODE, "enforce", approved=True)
    setting(conn, engine_capabilities.EXPLICIT, "enforce", approved=True)
    code, _, err = send(monkeypatch, capsys, f"session:{PASSIVE}", "wake@idle")
    assert code != 0
    assert messages(conn) == []
    assert QUEUE[:8] in err


def test_explicit_enforce_needs_its_own_approval(conn, monkeypatch, capsys):
    setting(conn, engine_capabilities.MODE, "enforce", approved=True)
    setting(conn, engine_capabilities.EXPLICIT, "enforce")  # 승인 없음 → warn
    code, _, _ = send(monkeypatch, capsys, f"session:{PASSIVE}", "wake@idle")
    assert code == 0 and len(messages(conn, PASSIVE)) == 1


def test_informational_event_to_a_passive_inbox_is_not_refused(conn, monkeypatch, capsys):
    setting(conn, engine_capabilities.MODE, "enforce", approved=True)
    setting(conn, engine_capabilities.EXPLICIT, "enforce", approved=True)
    code, _, err = send(monkeypatch, capsys, f"session:{PASSIVE}", "wake@idle", kind="event")
    assert code == 0 and "wake@idle" not in err
    assert len(messages(conn, PASSIVE)) == 1


def test_sessionless_address_is_not_applicable(conn, monkeypatch, capsys):
    setting(conn, engine_capabilities.MODE, "enforce", approved=True)
    monkeypatch.setattr(sys, "argv", ["stoner", "send", "hi", "--from", "user", "--to", "role:nobody",
                                      "--require", "wake@idle"])
    cli.main()
    assert len(messages(conn)) == 1


def test_require_with_new_session_is_refused_before_launch(conn, monkeypatch, capsys, tmp_path):
    def launch(*args, **kwargs):
        pytest.fail("launched a new session")

    monkeypatch.setattr(ingress, "handoff_new", launch)
    code, _, _ = send(monkeypatch, capsys, f"new:{tmp_path}", "wake@idle")
    assert code != 0
    assert messages(conn) == []


# ---------- explain 과 같은 판정 ----------

@pytest.mark.parametrize(("mode", "explicit", "destination", "verdict"), [
    ("warn", "warn", f"session:{PASSIVE}", "warn"),
    ("off", "warn", f"session:{PASSIVE}", "pass"),
    ("enforce", "warn", f"session:{PASSIVE}", "warn"),
    ("enforce", "enforce", f"session:{PASSIVE}", "refuse"),
    ("enforce", "warn", "agent:gemini", "refuse"),
    ("enforce", "enforce", f"session:{QUEUE}", "pass"),
])
def test_explain_shows_the_verdict_send_applies(conn, monkeypatch, capsys, mode, explicit, destination, verdict):
    setting(conn, engine_capabilities.MODE, mode, approved=True)
    setting(conn, engine_capabilities.EXPLICIT, explicit, approved=True)
    monkeypatch.setattr(sys, "argv", ["stoner", "send", "x", "--from", "user", "--kind", "handoff", "--to", destination,
                                      "--require", "wake@idle", "--explain", "--json"])
    cli.main()
    plan = json.loads(capsys.readouterr().out)
    assert plan["enforcement"] == {"mode": mode, "explicit_mode": explicit, "verdict": verdict}
    assert messages(conn) == []
    code, _, _ = send(monkeypatch, capsys, destination, "wake@idle")
    assert (code != 0) == (verdict == "refuse")
    assert bool(messages(conn)) == (verdict != "refuse")


def test_send_uses_the_explain_decision(conn, monkeypatch, capsys):
    calls = []
    original = engine_capabilities.explain

    def spy(*args, **kwargs):
        plan = original(*args, **kwargs)
        calls.append(plan["required"])
        return plan

    monkeypatch.setattr(engine_capabilities, "explain", spy)
    send(monkeypatch, capsys, f"session:{PASSIVE}", "wake")
    assert calls == [["wake@idle"]]
