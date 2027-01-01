"""M8 explain-only contract (docs/design/m8.md). L4 operations are directional.

The declaration lookup is read-only and can be exercised by future L4 adapter fixtures.
At the user boundary, send --explain --json previews the normal destination and accepts
repeatable --require flags. Recipients list all currently open sessions matched by the address
with each session's missing capabilities. Target is the recommendation for the given requirements. A preview may recommend a target but never sends a message.
"""
import importlib
import json
import sys
import time

import pytest

from stoner import adapters, cli, hook, mailbox, store


QUEUE = "codex-queue-worker"
PASSIVE = "codex-passive-worker"
OPERATIONS = {
    "wake@idle": "wake",
    "resume@exited": "resume",
    "ask.present": "ask",
    "observe.permission": "report",
    "observe.question": "report",
}


class MissingM8(Exception):
    """Only absence of the new interface is an expected failure."""


@pytest.fixture
def conn(monkeypatch, tmp_path):
    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.setattr(adapters, "codex_cli", lambda: "/fixture/codex")
    monkeypatch.setattr(store, "_alive", lambda pid: pid == 4242)
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {})
    db = store.connect()
    now = time.time()
    with db:
        for sid in (PASSIVE, QUEUE):
            store.insert_session(db, sid, "codex", None, [], str(tmp_path), 4242, now)
        adapters.codex_wait(db, QUEUE, now)
    yield db
    db.close()


def send(conn, kind, target, sender="user"):
    with conn:
        return mailbox.send(conn, kind=kind, sender=sender, to_type="session", to_value=target,
                            body="review the change", now=time.time())


@pytest.mark.parametrize("outcome", ["queued", "disconnected", "missing-cli", "exited"])
def test_push_preserves_the_explicit_handoff_until_ack(conn, monkeypatch, outcome):
    mid = send(conn, "handoff", QUEUE)
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return "Queued" if outcome == "queued" else None

    monkeypatch.setattr(adapters, "run", run)
    if outcome == "missing-cli":
        monkeypatch.setattr(adapters, "codex_cli", lambda: None)
    if outcome == "exited":
        with conn:
            store.touch_session(conn, QUEUE, time.time(), ended=True)
    with conn:
        adapters.push(conn, time.time(), herdr={})

    assert [cmd[:4] for cmd in calls] == (
        [["/fixture/codex", "queue", "--thread", QUEUE]] if outcome in {"queued", "disconnected"} else []
    )
    assert conn.execute("SELECT id, to_value, state, state_ack_at FROM message").fetchall() == [
        (mid, QUEUE, "submitted", None)
    ]
    receipts = conn.execute("SELECT message_id, session_id, adapter, acked_at FROM delivery").fetchall()
    assert receipts == ([(mid, QUEUE, "codex-queue", None)] if outcome == "queued" else [])
    assert conn.execute("SELECT last_prompt_at FROM agent_session WHERE session_id = ?", (QUEUE,)).fetchone() == (None,)
    assert [m.id for m in mailbox.pending_for(conn, QUEUE, time.time())] == ([] if receipts else [mid])
    assert mailbox.pending_for(conn, PASSIVE, time.time()) == []


def test_disconnected_queue_keeps_the_assigned_herdr_worker_pending(conn, monkeypatch):
    with conn:
        conn.execute("INSERT INTO spawned_session (session_id, spawned_at) VALUES ('dispatcher', ?)", (time.time(),))
    mid = send(conn, "handoff", QUEUE, sender="dispatcher")
    panes = {sid: {"agent_status": "idle", "pane_id": f"pane-{sid}"} for sid in (PASSIVE, QUEUE)}
    calls = []

    monkeypatch.setattr(adapters, "codex_queue_outcome", lambda sid, *_: calls.append(sid) or "not_run")
    reads = (["herdr", "agent", "list"], ["herdr", "pane", "process-info"])
    monkeypatch.setattr(adapters, "run", lambda args, **kw: None if args[:3] in reads else pytest.fail("unexpected terminal input"))
    for _ in range(2):
        adapters.push(conn, time.time(), panes)
    assert calls == [QUEUE, QUEUE]
    assert conn.execute("SELECT session_id, handoff_id FROM assignment").fetchall() == [(QUEUE, mid)]
    assert not conn.execute("SELECT 1 FROM delivery").fetchone()
    assert [m.id for m in mailbox.claim_pending(conn, QUEUE, time.time(), "hook-inject")] == [mid]


def test_passive_session_can_collect_an_informational_event(conn, monkeypatch, capsys):
    mid = send(conn, "event", PASSIVE)
    with conn:
        assert adapters.push(conn, time.time(), herdr={}) == []
    assert conn.execute("SELECT COUNT(*) FROM delivery").fetchone() == (0,)
    payload = {"session_id": PASSIVE, "hook_event_name": "PreToolUse"}
    assert mid in json.loads(hook.handle("codex", payload, time.time()))["hookSpecificOutput"]["additionalContext"]
    monkeypatch.setattr(sys, "argv", ["stoner", "inbox", "--session", PASSIVE])
    cli.main()
    assert mid in capsys.readouterr().out
    assert conn.execute("SELECT message_id, session_id FROM delivery").fetchall() == [(mid, PASSIVE)]


def declarations():
    try:
        return importlib.import_module("stoner.engine_capabilities")
    except ModuleNotFoundError as exc:
        if exc.name == "stoner.engine_capabilities":
            raise MissingM8("missing engine_capabilities declaration lookup") from exc
        raise


@pytest.mark.parametrize(("engine", "transport", "supported"), [
    ("claude", "claude-rewake", {"wake@idle"}),
    ("codex", "codex-queue", {"wake@idle"}),
    ("generic", "herdr-prompt", {"wake@idle"}),
    ("generic", None, set()),
])
def test_versioned_declaration_names_l4_operation_and_evidence(engine, transport, supported):
    table = declarations().declaration(engine, transport)
    assert table["version"]
    for name, operation in OPERATIONS.items():
        entry = table["capabilities"][name]
        assert entry["operation"] == operation
        assert entry["status"] in {"supported", "unsupported", "unknown"}
        if transport is None:
            assert entry["status"] == "unknown"
        if name in supported:
            assert entry["status"] == "supported"
        if entry["status"] != "unknown":
            assert entry["evidence"] and table["adapter_version"]


def test_unverified_adapter_version_does_not_inherit_tested_support():
    table = declarations().declaration("codex", "codex-queue", adapter_version="unverified-future-version")
    assert all(table["capabilities"][name]["status"] == "unknown" for name in OPERATIONS)


@pytest.fixture
def explain(conn, monkeypatch, capsys):
    # A preview must not perform delivery, including waking unrelated queued work.
    def effect(*args, **kwargs):
        pytest.fail("explain attempted to notify a worker")

    monkeypatch.setattr(adapters, "push", effect)
    monkeypatch.setattr(adapters, "codex_queue", effect)
    monkeypatch.setattr(adapters, "run", effect)
    monkeypatch.setattr(adapters, "cmux_message", effect)

    def preview(destination, *required, kind="handoff"):
        argv = ["stoner", "send", "review the change", "--from", "user", "--kind", kind,
                "--to", destination, "--explain", "--json"]
        for name in required:
            argv.extend(["--require", name])
        monkeypatch.setattr(sys, "argv", argv)
        try:
            cli.main()
        except SystemExit as exc:
            stderr = capsys.readouterr().err
            if exc.code == 2 and "unrecognized arguments: --explain" in stderr:
                raise MissingM8("missing send --explain option") from exc
            pytest.fail(f"explain exited {exc.code}: {stderr}")
        return json.loads(capsys.readouterr().out)

    return preview


def test_explicit_target_lists_missing_requirements_and_a_capable_alternative(conn, explain):
    plan = explain(f"session:{PASSIVE}", "wake@idle")
    assert plan["target"] == PASSIVE
    assert plan["missing"] == ["wake@idle"]
    assert QUEUE in plan["alternatives"]
    assert plan["next_action"] == "select_capable_session"


def test_engine_address_makes_the_same_handoff_pending_for_both_sessions(conn):
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender="user", to_type="agent", to_value="codex",
                           body="review", now=time.time())
    for sid in (PASSIVE, QUEUE):
        assert [m.id for m in mailbox.pending_for(conn, sid, time.time())] == [mid]


def recipients(plan):
    return sorted((r["session_id"], r["missing"]) for r in plan["recipients"])


def test_candidate_filter_resolves_actual_transport_within_the_same_engine(conn, explain):
    plan = explain("agent:codex", "wake@idle")
    assert recipients(plan) == sorted([(PASSIVE, ["wake@idle"]), (QUEUE, [])])
    assert plan["declaration_version"] == declarations().declaration("codex", "codex-queue")["version"]
    assert plan["target"] == QUEUE
    # 그룹 주소는 실제로 받을 세션 모두로 판정 (#165 리뷰 P1): PASSIVE 도 같은 handoff 를 받으므로 부족함
    assert (plan["missing"], plan["lacking"], plan["eligible"]) == (["wake@idle"], [PASSIVE], False)
    assert plan["alternatives"] == [QUEUE]  # 명시 대상으로 고르면 그 세션만 받음


def test_passive_only_pool_provides_a_next_action(conn, explain):
    with conn:
        store.touch_session(conn, QUEUE, time.time(), ended=True)
    plan = explain("agent:codex", "wake@idle")
    assert recipients(plan) == [(PASSIVE, ["wake@idle"])]
    assert plan["target"] is None
    assert plan["missing"] == ["wake@idle"]
    assert plan["alternatives"] == []
    assert plan["next_action"] == "select_capable_session"


@pytest.mark.parametrize(("supported", "required"), [
    ("ask.present", "observe.permission"),
    ("ask.present", "observe.question"),
    ("observe.permission", "ask.present"),
    ("observe.question", "ask.present"),
    ("observe.question", "observe.permission"),
])
def test_handoff_needs_each_requested_direction(explain, monkeypatch, supported, required):
    # Model a one-direction adapter using the same declaration read by production routing.
    registry = declarations()
    original = registry.declaration

    def one_direction(engine, transport, **kwargs):
        table = original(engine, transport, **kwargs)
        if transport != "codex-queue":
            return table
        entries = {
            name: dict(entry, status="supported" if name == supported else "unsupported", evidence="one-direction fixture")
            for name, entry in table["capabilities"].items()
        }
        return dict(table, capabilities=entries)

    monkeypatch.setattr(registry, "declaration", one_direction)
    target = f"session:{QUEUE}"
    assert explain(target, supported)["missing"] == []
    assert explain(target, supported, required)["missing"] == [required]


def test_dead_target_retains_declaration_but_cannot_take_an_idle_wake(conn, explain):
    target = f"session:{QUEUE}"
    assert explain(target, "wake@idle")["eligible"] is True
    with conn:
        store.touch_session(conn, QUEUE, time.time(), ended=True)
    plan = explain(target, "wake@idle")
    assert plan["target"] == QUEUE
    assert plan["capabilities"]["wake@idle"]["status"] == "supported"
    assert plan["eligible"] is False


def test_missing_codex_cli_makes_queue_wake_ineligible(explain, monkeypatch):
    monkeypatch.setattr(adapters, "codex_cli", lambda: None)
    plan = explain(f"session:{QUEUE}", "wake@idle")
    assert plan["target"] == QUEUE
    assert plan["eligible"] is False


def test_informational_preview_needs_no_wake_or_receipt(conn, explain):
    plan = explain(f"session:{PASSIVE}", kind="event")
    assert plan["target"] == PASSIVE
    assert plan["missing"] == []
    assert conn.execute("SELECT COUNT(*) FROM message").fetchone() == (0,)


def test_repeated_preview_after_turnover_never_dispatches_or_changes_assignments(conn, explain):
    with conn:
        conn.execute("INSERT INTO spawned_session (session_id, spawned_at) VALUES ('dispatcher', ?)", (time.time(),))
    mid = send(conn, "handoff", QUEUE, sender="dispatcher")
    assert conn.execute("SELECT session_id, handoff_id FROM assignment WHERE ended_at IS NULL").fetchall() == [(QUEUE, mid)]
    before = routing_state(conn)
    waiters = waiter_state(conn)
    initial = explain("agent:codex", "wake@idle")
    assert initial["target"] == QUEUE
    assert recipients(initial) == sorted([(PASSIVE, ["wake@idle"]), (QUEUE, [])])
    assert waiter_state(conn) == waiters
    assert routing_state(conn) == before
    with conn:
        store.touch_session(conn, QUEUE, time.time(), ended=True)
        adapters.codex_wait(conn, PASSIVE, time.time())
    waiters = waiter_state(conn)
    refreshed = explain("agent:codex", "wake@idle")
    assert refreshed["target"] == PASSIVE
    assert recipients(refreshed) == [(PASSIVE, [])]
    assert waiter_state(conn) == waiters
    assert routing_state(conn) == before
    assert mailbox.pending_for(conn, PASSIVE, time.time()) == []


def routing_state(conn):
    return tuple(conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                 for table in ("message", "delivery", "task", "assignment"))


def waiter_state(conn):
    return conn.execute("SELECT session_id, waiter_token, waiter_until FROM agent_session ORDER BY session_id").fetchall()
