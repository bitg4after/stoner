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
    assert calls and all(c == ["wake@idle"] for c in calls)  # 판정 + 저장 직후 재판정 (같은 함수)


# ---------- #165 리뷰 후속 ----------

def test_mixed_group_is_judged_on_every_actual_recipient(conn, monkeypatch, capsys):
    # agent:codex 는 QUEUE(깨울 수 있음)와 PASSIVE(수동) 둘 다에 감: 하나만 보고 pass 하면 안 됨. warn 은 전달을 바꾸지 않음
    with_dispatcher(conn)
    monkeypatch.setattr(sys, "argv", ["stoner", "send", "x", "--from", "user", "--kind", "handoff", "--to", "agent:codex",
                                      "--require", "wake", "--explain", "--json"])
    cli.main()
    plan = json.loads(capsys.readouterr().out)
    assert plan["enforcement"]["verdict"] == "warn" and plan["eligible"] is False
    assert plan["lacking"] == [PASSIVE]
    code, _, err = send(monkeypatch, capsys, "agent:codex", "wake")
    assert code == 0 and PASSIVE[:8] in err
    assert [m[2:4] for m in messages(conn) if m[1] == "user"] == [("agent", "codex")]
    assert len(messages(conn, DISPATCHER)) == 1
    setting(conn, engine_capabilities.MODE, "enforce", approved=True)
    code, _, err = send(monkeypatch, capsys, "agent:codex", "wake")
    assert code != 0 and QUEUE[:8] in err  # 받을 수 있는 쪽을 명시 대상으로 고르라고
    assert len([m for m in messages(conn) if m[1] == "user"]) == 1


@pytest.mark.parametrize("destination", ["new", "new:{cwd}"])
def test_require_refuses_both_new_session_forms(conn, monkeypatch, capsys, tmp_path, destination):
    def launch(*args, **kwargs):
        pytest.fail("launched a new session")

    monkeypatch.setattr(ingress, "handoff_new", launch)
    code, _, _ = send(monkeypatch, capsys, destination.format(cwd=tmp_path), "wake@idle")
    assert code != 0
    assert messages(conn) == []


def test_event_that_becomes_a_handoff_is_judged_as_a_handoff(conn, monkeypatch, capsys):
    # dispatcher 가 기존 handoff 를 ref 로 단 event 는 우편함이 handoff 로 저장함 → 수동 우편함 예외 아님
    with_dispatcher(conn)
    with conn:
        from stoner import mailbox
        hid = mailbox.send(conn, kind="handoff", sender="user", to_type="session", to_value=DISPATCHER, body="job",
                           now=time.time())
    monkeypatch.setattr(sys, "argv", ["stoner", "send", "do it", "--from", DISPATCHER, "--kind", "event",
                                      "--ref", f"#{hid}", "--to", f"session:{PASSIVE}", "--require", "wake"])
    cli.main()
    err = capsys.readouterr().err
    assert "wake@idle" in err
    assert [m[0] for m in messages(conn, PASSIVE)] == ["handoff"]


def test_informational_event_to_a_passive_group_is_not_warned(conn, monkeypatch, capsys):
    with_dispatcher(conn)
    code, _, err = send(monkeypatch, capsys, "agent:gemini", "wake", kind="event")
    assert code == 0 and "wake@idle" not in err
    assert messages(conn, DISPATCHER) == []
    setting(conn, engine_capabilities.MODE, "enforce", approved=True)
    code, _, _ = send(monkeypatch, capsys, "agent:gemini", "wake", kind="event")
    assert code == 0 and len([m for m in messages(conn) if m[1] == "user"]) == 2


def test_repeated_warnings_are_folded_into_one_dispatcher_event(conn, monkeypatch, capsys):
    with_dispatcher(conn)
    for _ in range(3):
        code, _, err = send(monkeypatch, capsys, f"session:{PASSIVE}", "wake")
        assert code == 0 and "wake@idle" in err  # 보낸 쪽에는 매번 경고
    notes = messages(conn, DISPATCHER)
    assert len(notes) == 1 and "×3" in notes[0][4]


def test_alternatives_are_ids_that_resolve(conn, monkeypatch, capsys, tmp_path):
    twins = ("samepref-queue-1", "samepref-queue-2")
    with conn:
        for sid in twins:
            store.insert_session(conn, sid, "codex", None, [], str(tmp_path), 4242, time.time())
            adapters.codex_wait(conn, sid, time.time())
    _, _, err = send(monkeypatch, capsys, f"session:{PASSIVE}", "wake")
    for sid in twins:
        assert sid in err
        assert store.expand_session(conn, sid) == sid


def test_no_declared_support_does_not_suggest_a_new_session(conn, monkeypatch, capsys):
    _, _, err = send(monkeypatch, capsys, f"session:{PASSIVE}", "resume")
    assert "resume@exited" in err and "--to new" not in err


# ---------- #165 2차 리뷰 후속 ----------

LATE = "codex-late-joiner"


def test_other_connection_cannot_register_between_check_and_store(conn, monkeypatch, capsys, tmp_path):
    # 판정·저장이 한 쓰기 트랜잭션: 그 사이 다른 연결(다른 프로세스의 hook 등)은 세션을 등록하지 못함
    import sqlite3
    with conn:
        store.touch_session(conn, PASSIVE, time.time(), ended=True)
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    original = engine_capabilities.explain
    blocked = []

    def racy(*args, **kwargs):
        plan = original(*args, **kwargs)
        other = sqlite3.connect(path, timeout=0.05)
        try:
            other.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at) VALUES (?, 'codex', 0, 0)",
                          (LATE,))
            other.commit()
        except sqlite3.OperationalError as e:
            blocked.append(str(e))
        finally:
            other.close()
        return plan

    monkeypatch.setattr(engine_capabilities, "explain", racy)
    code, _, _ = send(monkeypatch, capsys, "agent:codex", "wake")
    assert code == 0
    assert blocked and all("locked" in b for b in blocked)


def test_session_registered_before_store_is_rechecked(conn, monkeypatch, capsys, tmp_path):
    # 그룹에 깨울 수 있는 QUEUE 만 열려 있어 pass 였는데, 판정 뒤·저장 전에 수동 세션이 들어옴 → 저장 직후 재판정으로 경고
    with_dispatcher(conn)
    with conn:
        store.touch_session(conn, PASSIVE, time.time(), ended=True)
    original = engine_capabilities.explain
    joined = []

    def racy(db, *args, **kwargs):
        plan = original(db, *args, **kwargs)
        if not joined:  # 보내는 쪽 연결로 (같은 트랜잭션 안의 순서만 흉내)
            store.insert_session(db, LATE, "codex", None, [], str(tmp_path), 4242, time.time())
            joined.append(LATE)
        return plan

    monkeypatch.setattr(engine_capabilities, "explain", racy)
    code, _, err = send(monkeypatch, capsys, "agent:codex", "wake")
    assert code == 0 and LATE[:8] in err
    assert len(messages(conn, DISPATCHER)) == 1


def test_enforce_refuses_a_required_handoff_to_a_group_address(conn, monkeypatch, capsys):
    # 그룹 주소는 읽는 때의 소속으로 맞춰서, 나중에 들어온 세션이 검증 없이 같은 배정을 받을 수 있음 → session: 으로 지정
    with conn:
        store.touch_session(conn, PASSIVE, time.time(), ended=True)
    setting(conn, engine_capabilities.MODE, "enforce", approved=True)
    code, _, err = send(monkeypatch, capsys, "agent:codex", "wake")
    assert code != 0 and QUEUE[:8] in err
    assert messages(conn) == []
    code, _, _ = send(monkeypatch, capsys, "agent:codex", "wake", kind="event")  # 정보성 event 는 그대로
    assert code == 0 and len(messages(conn)) == 1
    code, _, _ = send(monkeypatch, capsys, f"session:{QUEUE}", "wake")
    assert code == 0


def test_warning_already_delivered_to_the_dispatcher_is_not_rewritten(conn, monkeypatch, capsys):
    from stoner import mailbox
    with_dispatcher(conn)
    send(monkeypatch, capsys, f"session:{PASSIVE}", "wake")
    (first_id, first_body), = conn.execute("SELECT id, body FROM message WHERE to_value = ?", (DISPATCHER,)).fetchall()
    with conn:
        mailbox.mark_delivered(conn, [first_id], DISPATCHER, "test", time.time())
    send(monkeypatch, capsys, f"session:{PASSIVE}", "wake")
    notes = conn.execute("SELECT id, body FROM message WHERE to_value = ? ORDER BY created_at", (DISPATCHER,)).fetchall()
    assert len(notes) == 2 and notes[0] == (first_id, first_body)


def test_changed_lacking_recipients_get_a_new_warning(conn, monkeypatch, capsys, tmp_path):
    with_dispatcher(conn)
    send(monkeypatch, capsys, "agent:codex", "wake")  # PASSIVE 부족
    with conn:
        store.touch_session(conn, PASSIVE, time.time(), ended=True)
        store.insert_session(conn, LATE, "codex", None, [], str(tmp_path), 4242, time.time())
    send(monkeypatch, capsys, "agent:codex", "wake")  # 이번엔 LATE 부족
    notes = [m[4] for m in messages(conn, DISPATCHER)]
    assert len(notes) == 2
    assert PASSIVE[:8] in notes[0] and LATE[:8] not in notes[0] and "×" not in notes[0]
    assert LATE[:8] in notes[1]


def test_capability_order_does_not_split_the_fold(conn, monkeypatch, capsys):
    with_dispatcher(conn)
    send(monkeypatch, capsys, f"session:{PASSIVE}", "wake", "ask")
    send(monkeypatch, capsys, f"session:{PASSIVE}", "ask", "wake")
    notes = messages(conn, DISPATCHER)
    assert len(notes) == 1 and "×2" in notes[0][4]


# ---------- MCP send require: CLI 와 같은 판정·모드 ----------

def mcp_send(monkeypatch, destination, *required, kind="handoff", sender=None):
    from stoner import mcp_server
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    args = {"body": "review the change", "to": destination, "kind": kind}
    if required:
        args["require"] = list(required)
    if sender:
        args["session"] = sender
    try:
        return True, mcp_server.call("send", args)
    except ValueError as e:
        return False, str(e)


def test_mcp_send_schema_lists_the_same_capabilities_as_the_cli():
    from stoner import shared
    send_tool = next(t for t in shared.mcp_tools() if t["name"] == "send")
    prop = send_tool["inputSchema"]["properties"]["require"]
    assert prop["type"] == "array"
    assert set(prop["items"]["enum"]) == {*engine_capabilities.CAPABILITIES, *engine_capabilities.ALIASES}
    assert "require" not in send_tool["inputSchema"].get("required", [])


def test_mcp_warn_sends_and_tells_the_dispatcher_like_the_cli(conn, monkeypatch, capsys):
    with_dispatcher(conn)
    ok, out = mcp_send(monkeypatch, f"session:{PASSIVE}", "wake")
    assert ok and len(messages(conn, PASSIVE)) == 1
    assert "wake@idle" in out and QUEUE[:8] in out  # 같은 경고 줄을 결과에 붙임
    notes = messages(conn, DISPATCHER)
    assert len(notes) == 1 and notes[0][:2] == ("event", "stoner")
    # CLI 와 같은 묶음 키: 같은 요구를 CLI 로 한 번 더 보내면 같은 알림의 횟수만 올라감
    send(monkeypatch, capsys, f"session:{PASSIVE}", "wake")
    notes = messages(conn, DISPATCHER)
    assert len(notes) == 1 and "×2" in notes[0][4]


def test_mcp_enforce_refuses_without_creating_a_message(conn, monkeypatch, capsys):
    setting(conn, engine_capabilities.MODE, "enforce", approved=True)
    ok, out = mcp_send(monkeypatch, "agent:gemini", "wake@idle")
    assert not ok and messages(conn) == []
    _, _, cli_err = send(monkeypatch, capsys, "agent:gemini", "wake@idle")
    assert out in cli_err  # CLI 거절 문구와 같은 판정·같은 글 (CLI 는 '전송 실패: ' 를 앞에 붙임)


def test_mcp_explicit_target_follows_the_explicit_mode(conn, monkeypatch):
    setting(conn, engine_capabilities.MODE, "enforce", approved=True)
    ok, _ = mcp_send(monkeypatch, f"session:{PASSIVE}", "wake@idle")
    assert ok and len(messages(conn, PASSIVE)) == 1
    setting(conn, engine_capabilities.EXPLICIT, "enforce", approved=True)
    ok, out = mcp_send(monkeypatch, f"session:{PASSIVE}", "wake@idle")
    assert not ok and QUEUE[:8] in out and len(messages(conn, PASSIVE)) == 1


def test_mcp_off_and_capable_targets_send_silently(conn, monkeypatch):
    with_dispatcher(conn)
    ok, out = mcp_send(monkeypatch, f"session:{QUEUE}", "wake")
    assert ok and "wake@idle" not in out
    setting(conn, engine_capabilities.MODE, "off")
    ok, out = mcp_send(monkeypatch, f"session:{PASSIVE}", "wake")
    assert ok and "wake@idle" not in out and messages(conn, DISPATCHER) == []


@pytest.mark.parametrize("destination", ["new", "new:/tmp"])
def test_mcp_require_with_a_new_session_is_refused_before_launch(conn, monkeypatch, destination):
    launched = []
    monkeypatch.setattr(ingress, "handoff_new", lambda *a, **k: launched.append(a) or ("x", ""))
    ok, out = mcp_send(monkeypatch, destination, "wake", sender=DISPATCHER)
    assert not ok and "new" in out
    assert launched == [] and messages(conn) == []


def test_mcp_unknown_capability_is_refused(conn, monkeypatch):
    ok, _ = mcp_send(monkeypatch, f"session:{QUEUE}", "teleport")
    assert not ok and messages(conn) == []


def test_mcp_routine_cannot_carry_require(conn):
    from stoner import mcp_server
    assert "require" not in mcp_server.ROUTINE_FIELDS["send"]
