"""M4 follow-up: one-time guard exceptions wired to listen, and terminal approval for the table evaluator
(docs/design/m4.md "One-time correction" and "Migration and rollback").

- `guard_evaluator=table` takes effect only when the value was approved in a terminal (`store.command_approved`), like
  `scope_matching=on`. A value an agent or script wrote keeps the legacy evaluator.
- `guard_exceptions=on` (terminal approval) plus the approved table evaluator turns exceptions on. Default off.
- The agent can only ask (`stoner exception request "<command>"`). listen posts a card (operation request kind
  `guard-exception`) in the run approval chat. A person's code there makes listen recheck the decision and grant one
  use in listen memory (`guard_policy.Exceptions`), bound to that request, the session, the rule, the target
  fingerprint and the policy version, for 10 minutes.
- The hook asks listen over a socket only for an ask decision of the table (never deny, incomplete or the
  dispatcher). A redeemed use lifts the guard's objection (no hook output); it is never an auto-approval.
- listen restart, a policy rollover and switching the evaluator back (listen cycle) drop every pending exception.
"""
import json
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from stoner import cli, guard, store
from tests.test_operation_request import (  # noqa: F401  (env is a fixture)
    T0, card, code_of, cycle, env, group, requests, type_in,
)
from tests.test_userrun import RUN_CHAT

SESSION = "agent-1"
COMMAND = "launchctl setenv FOO 1"  # self.listen: ask in a plain session, deny in the dispatcher


def gx():
    from stoner import guard_exception
    return guard_exception


def gp():
    from stoner import guard_policy
    return guard_policy


@pytest.fixture(autouse=True)
def _fresh():
    try:
        gx().restart()
    except ImportError:
        pass
    yield
    try:
        gx().restart()
    except ImportError:
        pass


def approve(conn, key, value) -> None:
    with conn:
        store.set_setting(conn, key, value)
        store.approve_setting(conn, key)


def turn_on(env) -> None:
    approve(env.conn, "guard_evaluator", "table")
    approve(env.conn, "guard_exceptions", "on")


def hook(command=COMMAND, session=SESSION, cwd="/tmp"):
    out = guard.check({"session_id": session, "hook_event_name": "PreToolUse", "tool_name": "Bash",
                       "tool_input": {"command": command}, "cwd": cwd})
    return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else None


def wire(env, monkeypatch):
    """The hook transport, in process: the hook reaches this process's listen memory."""
    module = gx()
    monkeypatch.setattr(module, "ask_listen",
                        lambda session, cwd, command: module.redeem(env.conn, session, cwd, command, env.clock["now"])
                        is not None)


def ask(monkeypatch, capsys, command=COMMAND, *extra) -> str:
    monkeypatch.setattr(sys, "argv", ["stoner", "exception", "request", command, *extra])
    monkeypatch.chdir("/tmp")
    cli.main()
    return capsys.readouterr().out


def granted(env, monkeypatch, capsys, command=COMMAND, at=T0) -> str:
    ask(monkeypatch, capsys, command)
    cycle(env, at + 1)
    type_in(env, group(1, code_of(env)), at + 10)
    rows = [r for r in requests(env) if r["kind"] == "guard-exception"]
    assert rows and rows[-1]["state"] == "approved" and rows[-1]["result_ref"], rows
    return rows[-1]["id"]


# ---------------------------------------------------------------- ② table evaluator needs terminal approval


def test_unapproved_table_setting_keeps_the_legacy_evaluator(env):
    mention = "grep -rn 'launchctl setenv' docs"
    assert hook(mention) == "ask"  # legacy asks for the mention today
    with env.conn:
        store.set_setting(env.conn, "guard_evaluator", "table")  # what a session can write
    assert gp().evaluator(env.conn) == "legacy"
    assert hook(mention) == "ask"
    approve(env.conn, "guard_evaluator", "table")  # a person in a terminal
    assert gp().evaluator(env.conn) == "table"
    assert hook(mention) is None
    with env.conn:
        store.set_setting(env.conn, "guard_evaluator", "legacy")
    assert gp().evaluator(env.conn) == "legacy" and hook(mention) == "ask"  # rollback needs no approval


def test_config_set_outside_a_terminal_does_not_approve_the_evaluator(env, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    for key, value in (("guard_evaluator", "table"), ("guard_exceptions", "on")):
        monkeypatch.setattr(sys, "argv", ["stoner", "config", "set", key, value])
        cli.main()
        assert "approve" in capsys.readouterr().out
        assert store.get_setting(env.conn, key, "") == value
        assert store.command_approved(env.conn, key, value) is False
        monkeypatch.setattr(sys, "argv", ["stoner", "config", "approve", key])
        with pytest.raises(SystemExit):
            cli.main()
        assert store.command_approved(env.conn, key, value) is False
    assert gp().evaluator(env.conn) == "legacy" and gp().exceptions_enabled(env.conn) is False


def test_config_rejects_unknown_exception_values(env, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["stoner", "config", "set", "guard_exceptions", "always"])
    with pytest.raises(SystemExit):
        cli.main()


def test_exceptions_need_both_approved_settings(env):
    assert gp().exceptions_enabled(env.conn) is False
    with env.conn:
        store.set_setting(env.conn, "guard_exceptions", "on")
    assert gp().exceptions_enabled(env.conn) is False  # not approved
    approve(env.conn, "guard_exceptions", "on")
    assert gp().exceptions_enabled(env.conn) is False  # legacy evaluator
    approve(env.conn, "guard_evaluator", "table")
    assert gp().exceptions_enabled(env.conn) is True
    approve(env.conn, "guard_exceptions", "off")
    assert gp().exceptions_enabled(env.conn) is False


# ---------------------------------------------------------------- ① request → card → grant → one redeem


def test_cli_only_requests_and_grants_nothing(env, monkeypatch, capsys):
    turn_on(env)
    wire(env, monkeypatch)
    out = ask(monkeypatch, capsys)
    rows = requests(env)
    assert len(rows) == 1 and rows[0]["kind"] == "guard-exception" and rows[0]["id"] in out
    assert hook() == "ask"  # a request alone lifts nothing
    assert gx().redeem(env.conn, SESSION, "/tmp", COMMAND, T0) is None


def test_request_is_refused_when_off_or_nothing_to_except(env, monkeypatch, capsys):
    with pytest.raises(SystemExit):
        ask(monkeypatch, capsys)  # exceptions off
    turn_on(env)
    for command in ("ls -la", "eval \"$X\""):  # no objection · ambiguous parse
        with pytest.raises(SystemExit):
            ask(monkeypatch, capsys, command)
    assert requests(env) == []


def test_dispatcher_cannot_request_or_redeem(env, monkeypatch, capsys):
    from stoner import ingress
    turn_on(env)
    with env.conn:
        ingress.assign(env.conn, SESSION, T0)
    with pytest.raises(SystemExit):
        ask(monkeypatch, capsys)
    assert hook() == "deny"


def test_approved_card_lifts_one_objection_once(env, monkeypatch, capsys):
    turn_on(env)
    wire(env, monkeypatch)
    rid = granted(env, monkeypatch, capsys)
    shown = card(env)
    assert "self.listen@unmarked" in shown and rid in shown
    assert hook() is None  # no objection: Claude Code's own permission check still applies
    assert hook() == "ask"  # one use only
    events = env.conn.execute("SELECT payload FROM event_log WHERE kind = 'guard_exception'").fetchall()
    assert events and all(COMMAND not in p for (p,) in events)


def test_hook_output_is_never_an_auto_allow(env, monkeypatch, capsys):
    turn_on(env)
    wire(env, monkeypatch)
    granted(env, monkeypatch, capsys)
    out = guard.check({"session_id": SESSION, "hook_event_name": "PreToolUse", "tool_name": "Bash",
                       "tool_input": {"command": COMMAND}, "cwd": "/tmp"})
    assert out is None


def test_exception_is_bound_to_session_rule_and_target(env, monkeypatch, capsys):
    from stoner import hook as hook_mod
    hook_mod.handle("claude", {"session_id": "agent-2", "hook_event_name": "SessionStart", "cwd": "/tmp"}, T0 - 40)
    turn_on(env)
    wire(env, monkeypatch)
    granted(env, monkeypatch, capsys)
    assert hook("launchctl setenv BAR 1") == "ask"  # other target
    assert hook("stoner config set summarizer x") == "ask"  # other rule (self.setting)
    assert hook(session="agent-2") == "ask"  # other session
    assert hook() is None  # the bound one is still there


def test_exception_expires_after_ten_minutes(env, monkeypatch, capsys):
    turn_on(env)
    wire(env, monkeypatch)
    granted(env, monkeypatch, capsys)
    env.clock["now"] = T0 + 10 + 600
    assert hook() == "ask"


def test_listen_restart_expires_every_exception(env, monkeypatch, capsys):
    turn_on(env)
    wire(env, monkeypatch)
    granted(env, monkeypatch, capsys)
    gx().restart()
    assert hook() == "ask"


def test_policy_rollover_drops_pending_exceptions(env, monkeypatch, capsys):
    turn_on(env)
    wire(env, monkeypatch)
    granted(env, monkeypatch, capsys)
    gx().rollover("m4.next")
    assert hook() == "ask"


def test_switching_the_evaluator_back_invalidates_pending_exceptions(env, monkeypatch, capsys):
    turn_on(env)
    wire(env, monkeypatch)
    granted(env, monkeypatch, capsys)
    with env.conn:
        store.set_setting(env.conn, "guard_evaluator", "legacy")
    gx().sweep(env.conn)  # listen cycle
    approve(env.conn, "guard_evaluator", "table")
    assert hook() == "ask"


def test_listen_cycle_sweeps_exceptions(env, monkeypatch):
    from stoner import ingress
    seen = []
    monkeypatch.setattr(gx(), "sweep", lambda conn: seen.append(conn))
    ingress.run_flush(env.conn, env.ch, T0, log=lambda *_: None)
    assert seen


def test_ended_session_cannot_redeem(env, monkeypatch, capsys):
    turn_on(env)
    wire(env, monkeypatch)
    granted(env, monkeypatch, capsys)
    with env.conn:
        env.conn.execute("UPDATE agent_session SET ended_at = ? WHERE session_id = ?", (T0 + 20, SESSION))
    assert gx().redeem(env.conn, SESSION, "/tmp", COMMAND, T0 + 30) is None


def test_session_becoming_guarded_does_not_match(env, monkeypatch, capsys):
    turn_on(env)
    wire(env, monkeypatch)
    granted(env, monkeypatch, capsys)
    with env.conn:
        env.conn.execute("INSERT INTO session_guard VALUES (?, 'UBOB', 1.0)", (SESSION,))
    assert hook() == "ask"


def test_forged_rows_never_create_an_exception(env, monkeypatch, capsys):
    turn_on(env)
    wire(env, monkeypatch)
    with env.conn:
        env.conn.execute("INSERT INTO operation_request (id, kind, requester, canonical_subject, destination, "
                         "payload_digest, created_at, expires_at, state, result_ref, payload) VALUES "
                         "('f00d01', 'guard-exception', ?, '/tmp', 'guard:self.listen@unmarked', 'x', ?, ?, "
                         "'approved', 'exception:f00d01', '{}')", (SESSION, T0, T0 + 600))
    assert hook() == "ask"


def test_declined_or_wrong_person_grants_nothing(env, monkeypatch, capsys):
    from tests.test_operation_request import OTHER
    turn_on(env)
    wire(env, monkeypatch)
    ask(monkeypatch, capsys)
    cycle(env, T0 + 1)
    code = code_of(env)
    type_in(env, group(1, code, author=OTHER), T0 + 10)
    assert hook() == "ask"
    type_in(env, group(2, "/run no " + code.split()[-1]), T0 + 11)
    type_in(env, group(3, code), T0 + 12)
    assert hook() == "ask"


def test_decision_change_before_approval_revokes(env, monkeypatch, capsys):
    turn_on(env)
    wire(env, monkeypatch)
    ask(monkeypatch, capsys)
    cycle(env, T0 + 1)
    code = code_of(env)
    with env.conn:
        env.conn.execute("INSERT INTO session_guard VALUES (?, 'UBOB', 1.0)", (SESSION,))
    type_in(env, group(1, code), T0 + 10)
    assert [r["state"] for r in requests(env)] == ["revoked"]


def test_listener_loss_keeps_the_objection(env, monkeypatch, capsys):
    turn_on(env)
    granted(env, monkeypatch, capsys)

    def gone(*_):
        raise ConnectionRefusedError

    monkeypatch.setattr(gx(), "ask_listen", gone)
    assert hook() == "ask"


def test_exceptions_off_never_asks_listen(env, monkeypatch):
    approve(env.conn, "guard_evaluator", "table")
    called = []
    monkeypatch.setattr(gx(), "ask_listen", lambda *a: called.append(a) or True)
    assert hook() == "ask" and called == []


# ---------------------------------------------------------------- socket: redeem only, atomic


@pytest.fixture
def served(env, monkeypatch):
    module = gx()
    path = Path(tempfile.mkdtemp(dir="/tmp")) / "g.sock"  # AF_UNIX paths must stay short
    monkeypatch.setattr(module, "socket_path", lambda: path)
    monkeypatch.setattr(module.time, "time", lambda: env.clock["now"])
    stop = threading.Event()
    th = threading.Thread(target=module.serve, args=(stop,), daemon=True)
    th.start()
    for _ in range(200):
        if path.exists():
            break
        time.sleep(0.01)
    yield module
    stop.set()
    th.join(timeout=5)
    shutil.rmtree(path.parent, ignore_errors=True)


def test_two_hooks_race_for_one_use(env, monkeypatch, capsys, served):
    turn_on(env)
    granted(env, monkeypatch, capsys)
    results, start = [], threading.Barrier(2)

    def one():
        start.wait()
        results.append(served.ask_listen(SESSION, "/tmp", COMMAND))

    threads = [threading.Thread(target=one) for _ in range(2)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=10)
    assert sorted(results) == [False, True]


def test_socket_has_no_grant_path(env, monkeypatch, capsys, served):
    turn_on(env)
    for op in ("grant", "issue", "load"):
        reply = served._call({"op": op, "session": SESSION, "cwd": "/tmp", "command": COMMAND})
        assert reply.get("ok") is False
    assert served.ask_listen(SESSION, "/tmp", COMMAND) is False


def test_userrun_flush_handles_the_new_kind(env, monkeypatch, capsys):
    """The card stays in the run approval chat and the code never reaches another conversation."""
    turn_on(env)
    ask(monkeypatch, capsys)
    cycle(env, T0 + 1)
    code = code_of(env)
    assert all(code not in text for thread, text, _ in env.ch.sent if thread != RUN_CHAT)
