"""M8 explain-only: 미리보기가 실제 push 와 같은 판정을 쓰는지, 새 거부 동작, 경유·세션 없는 주소·대안 제외.
계약 테스트는 test_engine_capabilities.py (#132). 여기는 구현 PR #134 리뷰에서 나온 경우들."""
import json
import sys
import time

import pytest

from stoner import adapters, cli, ingress, mailbox, store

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
    # --require 만은 이제 보냄 (M8 강제, tests/test_engine_capabilities_enforce.py)
    ["--to", f"session:{QUEUE}", "--json"],
    ["--to", "new:{cwd}", "--explain"],
])
def test_preview_only_flags_refuse_instead_of_sending(conn, monkeypatch, capsys, no_effects, tmp_path, argv):
    # new:<실제 폴더> 로 줘야 거부 분기가 빠졌을 때 handoff_new 가 새 세션을 띄우는 경로까지 감 (빈 경로 오류로 우연히 통과하지 않게)
    def launch(*args, **kwargs):
        pytest.fail("explain launched a new session")

    monkeypatch.setattr(ingress, "handoff_new", launch)
    argv = [a.format(cwd=tmp_path) for a in argv]
    monkeypatch.setattr(sys, "argv", ["stoner", "send", "review the change", "--from", "user", "--kind", "handoff", *argv])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code not in (0, None)
    assert conn.execute("SELECT COUNT(*) FROM message").fetchone() == (0,)


def push_outcome(conn, monkeypatch, capsys, no_effects, sid):
    """평소 send 로 보내고 진짜 push 를 돌린 결과: (push 결과 줄, delivery 방식)."""
    monkeypatch.setattr(adapters, "push", no_effects["push"])
    queued = []
    monkeypatch.setattr(adapters, "codex_queue", lambda s, text, cwd=None: queued.append(s) or True)
    monkeypatch.setattr(adapters, "run", lambda argv, **kw: "ok")
    out = cli_run(monkeypatch, capsys, "--from", "user", "--kind", "handoff", "--to", f"session:{sid}")
    return out, queued, delivered(conn)


def test_busy_codex_is_previewed_and_pushed_as_turn_end_queue(conn, monkeypatch, capsys, no_effects):
    with conn:
        store.touch_session(conn, PASSIVE, time.time(), prompt=True)
    plan = explain(monkeypatch, capsys, f"session:{PASSIVE}", "wake@idle")
    assert (plan["transport"], plan["eligible"]) == ("codex-queue", True)
    out, queued, receipts = push_outcome(conn, monkeypatch, capsys, no_effects, PASSIVE)
    assert "busy → delivered via codex queue at turn end" in out
    assert (queued, receipts) == ([], [])  # 턴 끝 Stop hook 이 codex queue 로 전달


def test_dead_pid_session_has_no_transport_and_push_skips_it(conn, monkeypatch, capsys, no_effects):
    with conn:
        conn.execute("UPDATE agent_session SET pid = 9999 WHERE session_id = ?", (GENERIC,))
    monkeypatch.setattr(adapters, "cmux_surface_of", lambda pid: "surface-by-tty")  # 죽었으면 tty 를 찾아도 안 씀
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {GENERIC: {"agent_status": "idle", "pane_id": "pane-g"}})
    plan = explain(monkeypatch, capsys, f"session:{GENERIC}", "wake@idle")
    assert (plan["transport"], plan["eligible"], plan["missing"]) == (None, False, ["wake@idle"])
    out, queued, receipts = push_outcome(conn, monkeypatch, capsys, no_effects, GENERIC)
    assert GENERIC[:8] not in out
    assert (queued, receipts) == ([], [])


def test_expired_codex_waiter_is_not_previewed_or_pushed_as_queue(conn, monkeypatch, capsys, no_effects):
    with conn:
        conn.execute("UPDATE agent_session SET waiter_until = ? WHERE session_id = ?", (time.time() - 1, QUEUE))
    plan = explain(monkeypatch, capsys, f"session:{QUEUE}", "wake@idle")
    assert plan["transport"] is None
    out, queued, receipts = push_outcome(conn, monkeypatch, capsys, no_effects, QUEUE)
    assert (queued, receipts) == ([], [])
    assert "outside herdr" in out


def test_push_and_explain_share_one_route_decision(conn, monkeypatch, capsys, no_effects):
    # push 가 판정을 따로 하지 않고 wake_route 를 부름: 판정을 바꾸면 두 경로가 같이 바뀜
    calls = []
    original = adapters.wake_route

    def spy(sid, *args, **kwargs):
        calls.append(sid)
        return original(sid, *args, **kwargs)

    monkeypatch.setattr(adapters, "wake_route", spy)
    explain(monkeypatch, capsys, f"session:{QUEUE}", "wake@idle")
    assert QUEUE in calls
    calls.clear()
    push_outcome(conn, monkeypatch, capsys, no_effects, QUEUE)
    assert calls == [QUEUE]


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


@pytest.mark.parametrize("fallback", ["cmux-message", "herdr-prompt"])
def test_failed_codex_queue_can_notify_cmux_but_not_type_into_herdr(conn, monkeypatch, capsys, no_effects, fallback):
    plan = explain(monkeypatch, capsys, f"session:{QUEUE}", "wake@idle")
    assert plan["transport"] == "codex-queue"

    tried, cmux_sent, prompts = [], [], []
    monkeypatch.setattr(adapters, "push", no_effects["push"])
    monkeypatch.setattr(adapters, "codex_queue", lambda sid, text, cwd=None: tried.append(sid) and False)
    if fallback == "cmux-message":
        monkeypatch.setattr(adapters, "cmux_surface_of", lambda pid: "surface-by-tty" if pid == 4242 else None)
        monkeypatch.setattr(adapters, "cmux_message", lambda surface, notice: cmux_sent.append(surface) or True)
    else:
        monkeypatch.setattr(adapters, "herdr_agents", lambda: {QUEUE: {"agent_status": "idle", "pane_id": "pane-q"}})
        monkeypatch.setattr(adapters, "codex_queue_outcome", lambda sid, *_: tried.append(sid) or "not_run")
    monkeypatch.setattr(adapters, "run", lambda argv, **kw: prompts.append(argv[:4]) or "ok")
    out = cli_run(monkeypatch, capsys, "--from", "user", "--kind", "handoff", "--to", f"session:{QUEUE}")

    assert tried == [QUEUE]
    if fallback == "cmux-message":
        assert delivered(conn) == [(QUEUE, fallback)]
        assert (cmux_sent, prompts) == (["surface-by-tty"], [])
        assert "notice delivered via cmux" in out
    else:
        reads = (["herdr", "agent", "list"], ["herdr", "pane", "process-info"])
        assert (cmux_sent, [p for p in prompts if p[:3] not in reads]) == ([], [])
        assert delivered(conn) == []
    # 대기자는 codex queue 로 전달했을 때만 내림: 다른 방식으로 알린 뒤에도 '쉬는 중' 기록은 그대로
    assert conn.execute("SELECT waiter_token FROM agent_session WHERE session_id = ?", (QUEUE,)).fetchone() == (
        adapters.CODEX_WAITER,)
