"""L4 engine adapter contract v1 conformance (docs/design/l4.md, docs/spec/engine-adapter-v1.md).

The contract is in-process and not wired into delivery yet: nothing here may change push, hooks or
codex queue. Shadow helpers only resolve and render, they never wake or prompt.

Conformance items (l4.md 'Conformance tests'), each run for every operation the adapter supports:
exact target selection, repeated request ID, late receipt after timeout, unsupported capability,
disconnect before/after effect, unknown version, replaced session/epoch, redacted errors. A minimal
third-party fake completes a handoff without engine-specific changes to core.
"""
import json
import time
from pathlib import Path

import pytest

from stoner import adapters, mailbox, store
from stoner import engine_contract as ec

FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "engine_contract_v1.json").read_text())
SIDS = FIXTURES["sessions"]
T, O, U = SIDS["target"], SIDS["other"], SIDS["undeclared"]
REFS = {"wake": {"messages": ["m1"]}, "ask": {"request": "q1"}, "resume": {"checkpoint": "c1"}}
OPS = tuple(REFS)
CAP = {"wake": "wake@idle", "ask": "ask.present", "resume": "resume@exited"}


class Targets:
    """Core-owned view of the current target identity and epoch (replaced sessions resolve forward)."""

    def __init__(self):
        self.current = {T: (T, 1), O: (O, 1)}

    def __call__(self, session, task=None):
        return self.current.get(session)


@pytest.fixture
def world():
    targets = Targets()
    core = ec.Core(targets, clock=lambda: 1000.0)
    fake = ec.FakeAdapter("fake/1", sessions={T, O})
    token = core.register(fake)
    return core, fake, token, targets


def env(op, rid="r1", session=T, epoch=1, deadline=None, contract=ec.CONTRACT, task=1):
    return ec.Envelope(contract=contract, request_id=rid, operation=op, session=session, epoch=epoch,
                       deadline=deadline, ref=REFS.get(op, {}), task=task if epoch is not None else None)


# ---------- fixtures ----------

@pytest.mark.parametrize("case", FIXTURES["cases"], ids=lambda c: c["name"])
def test_published_fixtures_match_the_reference_fake(world, case):
    core, fake, _, _ = world
    raw = dict(case["envelope"], session=SIDS[case["envelope"]["session"]])
    receipt = core.send("fake/1", ec.Envelope.from_dict(raw))
    want = dict(case["expect"])
    if "resulting_session" in want:
        want["resulting_session"] = SIDS[want["resulting_session"]]
    assert {k: receipt.to_dict()[k] for k in want} == want
    assert receipt.contract == ec.CONTRACT and receipt.request_id == raw["request_id"]


def test_contract_names_four_operations_and_eight_outcomes():
    assert ec.OPERATIONS == ("wake", "ask", "resume", "report")
    assert set(ec.OUTCOMES) == {"accepted", "delivered", "acknowledged", "unsupported", "stale_target",
                                "timeout", "retryable_failure", "permanent_failure"}
    # operation → M8 capability is the same mapping engine_capabilities declares
    from stoner import engine_capabilities
    for op, cap in CAP.items():
        assert engine_capabilities.OPERATIONS[cap] == op and ec.REQUIRED[op] == cap
        assert ec.capability_for(op) == (cap,)
    assert {engine_capabilities.OPERATIONS[c] for c in ec.capability_for("report")} == {"report"}


def test_envelope_round_trips_and_carries_no_command_or_credential():
    e = env("wake", deadline=2000.0)
    assert ec.Envelope.from_dict(e.to_dict()) == e
    assert set(e.to_dict()) == {"contract", "request_id", "operation", "session", "task", "epoch", "deadline",
                                "ref"}


# ---------- conformance, per operation ----------

@pytest.mark.parametrize("op", OPS)
def test_exact_target_selection(world, op):
    core, fake, _, _ = world
    r = core.send("fake/1", env(op, session=O))
    assert r.outcome == "delivered" and r.session == O
    assert [(c.operation, c.session) for c in fake.calls] == [(op, O)]


@pytest.mark.parametrize("op", OPS)
def test_repeated_request_id_has_one_effect(world, op):
    core, fake, _, _ = world
    first = core.send("fake/1", env(op, rid="dup"))
    again = core.send("fake/1", env(op, rid="dup"))
    assert again == first and len(fake.calls) == 1
    # dedupe key is (adapter, operation, request ID): another operation with the same ID is separate
    other = next(o for o in OPS if o != op)
    core.send("fake/1", env(other, rid="dup"))
    assert len(fake.calls) == 2


@pytest.mark.parametrize("op", OPS)
def test_late_receipt_after_timeout_is_reconciled_before_retry(world, op):
    core, fake, token, _ = world
    fake.script[(op, "slow")] = ec.DeadlineExceeded()
    r = core.send("fake/1", env(op, rid="slow"))
    assert (r.outcome, r.effect, r.error) == ("timeout", "unknown", "deadline")
    assert not core.may_fallback(r)  # ambiguous: legacy fallback only when no effect is certified
    late = core.report("fake/1", token, T, {"contract": ec.CONTRACT, "type": "receipt", "operation": op,
                                            "request_id": "slow", "task": 1, "epoch": 1, "evidence": "shown at 10:00"})
    assert late.outcome == "acknowledged"
    retry = core.send("fake/1", env(op, rid="slow"))
    assert (retry.outcome, retry.late) == ("acknowledged", True)
    assert len(fake.calls) == 1  # no second effect


@pytest.mark.parametrize(("answer", "outcome", "calls"), [
    ("none", "delivered", 2),       # adapter certifies nothing happened → retried once
    ("occurred", "delivered", 1),   # it did happen → recorded, not repeated
    ("unknown", "timeout", 1),      # still ambiguous → no retry
])
def test_timeout_without_receipt_asks_adapter_to_reconcile(world, answer, outcome, calls):
    core, fake, _, _ = world
    fake.script[("wake", "slow")] = ec.DeadlineExceeded()
    core.send("fake/1", env("wake", rid="slow"))
    fake.script.pop(("wake", "slow"))
    fake.reconciled[("wake", "slow")] = answer
    assert core.send("fake/1", env("wake", rid="slow")).outcome == outcome
    assert len(fake.calls) == calls


@pytest.mark.parametrize("op", OPS)
def test_unsupported_capability_is_not_attempted(world, op):
    core, _, _, targets = world
    limited = ec.FakeAdapter("limited/1", sessions={T}, capabilities={CAP[o]: "supported" for o in OPS if o != op})
    core.register(limited)
    r = core.send("limited/1", env(op))
    assert (r.outcome, r.effect, r.error) == ("unsupported", "none", "unsupported_capability")
    assert limited.calls == [] and core.may_fallback(r)


@pytest.mark.parametrize("op", OPS)
@pytest.mark.parametrize(("effect", "outcome", "fallback"), [
    ("none", "retryable_failure", True),
    ("occurred", "delivered", False),
    ("unknown", "timeout", False),
])
def test_disconnect_before_and_after_effect(world, op, effect, outcome, fallback):
    core, fake, _, _ = world
    fake.script[(op, "cut")] = ec.Disconnected(effect)
    r = core.send("fake/1", env(op, rid="cut"))
    assert (r.outcome, r.effect) == (outcome, effect)
    assert core.may_fallback(r) is fallback


@pytest.mark.parametrize("op", OPS)
def test_unknown_version_is_refused_without_effect(world, op):
    core, fake, token, _ = world
    r = core.send("fake/1", env(op, contract="stoner-engine/2"))
    assert (r.outcome, r.error) == ("permanent_failure", "unknown_version") and fake.calls == []
    rep = core.report("fake/1", token, T, {"contract": "stoner-engine/2", "type": "progress"})
    assert (rep.outcome, rep.error) == ("permanent_failure", "unknown_version")


@pytest.mark.parametrize("op", OPS)
def test_replaced_session_or_epoch_is_stale(world, op):
    core, fake, token, targets = world
    targets.current[T] = (T, 2)  # reassigned: new epoch
    assert core.send("fake/1", env(op, rid="e1", epoch=1)).outcome == "stale_target"
    targets.current[T] = (O, 2)  # session continued in another one
    assert core.send("fake/1", env(op, rid="s1", epoch=2)).outcome == "stale_target"
    assert fake.calls == []


def test_late_receipt_for_an_old_epoch_is_not_recorded(world):
    core, fake, token, targets = world
    fake.script[("wake", "slow")] = ec.DeadlineExceeded()
    core.send("fake/1", env("wake", rid="slow"))
    targets.current[T] = (T, 2)
    late = core.report("fake/1", token, T, {"contract": ec.CONTRACT, "type": "receipt", "operation": "wake",
                                            "request_id": "slow", "task": 1, "epoch": 1})
    assert late.outcome == "stale_target"
    assert core.ledger[("fake/1", "wake", "slow")].outcome == "timeout"


@pytest.mark.parametrize("op", OPS)
def test_errors_are_redacted(world, op):
    core, fake, _, _ = world
    secret = "sk-ant-api03-SECRETSECRETSECRET"
    fake.script[(op, "boom")] = RuntimeError(f"codex queue --message 'x' failed with token {secret} in /Users/me/.x")
    r = core.send("fake/1", env(op, rid="boom"))
    assert (r.outcome, r.error) == ("permanent_failure", "adapter_error")
    dumped = json.dumps([x.to_dict() for x in core.ledger.values()])
    assert secret not in dumped and "codex queue" not in dumped and "/Users/me" not in dumped


def test_adapter_evidence_is_scrubbed(world):
    core, fake, token, _ = world
    rep = core.report("fake/1", token, T, {"contract": ec.CONTRACT, "type": "progress",
                                           "evidence": "Bearer abcdefghijklmnopqrstuvwxyz0123"})
    assert "abcdefghijklmnop" not in json.dumps(rep.to_dict())


# ---------- report: authority and authentication ----------

def test_report_needs_the_registered_token_and_a_declared_session(world):
    core, _, token, _ = world
    ev = {"contract": ec.CONTRACT, "type": "progress"}
    assert core.report("fake/1", "wrong", T, ev).error == "unauthenticated"
    assert core.report("nobody/1", token, T, ev).error == "unauthenticated"
    assert core.report("fake/1", token, U, ev).error == "undeclared_session"
    assert core.report("fake/1", token, T, ev).outcome == "acknowledged"


def test_reported_status_cannot_grant_permission(world):
    core, _, token, _ = world
    for key in ("decision", "approved", "grant", "allow"):
        r = core.report("fake/1", token, T, {"contract": ec.CONTRACT, "type": "permission", key: "allow"})
        assert (r.outcome, r.error) == ("permanent_failure", "authority_not_accepted")
    ok = core.report("fake/1", token, T, {"contract": ec.CONTRACT, "type": "permission"})
    assert ok.outcome == "acknowledged" and "grant" not in json.dumps(ok.to_dict())


def test_observation_reports_need_the_matching_capability(world):
    core, _, _, _ = world
    blind = ec.FakeAdapter("blind/1", sessions={T}, capabilities={"ask.present": "supported"})
    tok = core.register(blind)
    for kind in ("permission", "question"):
        assert core.report("blind/1", tok, T, {"contract": ec.CONTRACT, "type": kind}).outcome == "unsupported"
    # presentation and observation are independent: it can still present
    assert core.send("blind/1", env("ask")).outcome == "delivered"


def test_adapter_cannot_receipt_another_sessions_request(world):
    core, fake, token, _ = world
    fake.script[("wake", "slow")] = ec.DeadlineExceeded()
    core.send("fake/1", env("wake", rid="slow", session=T))
    r = core.report("fake/1", token, O, {"contract": ec.CONTRACT, "type": "receipt", "operation": "wake",
                                         "request_id": "slow", "task": 1, "epoch": 1})
    assert r.outcome == "permanent_failure" and r.error == "unknown_request"


def test_fake_declaration_uses_the_m8_shape():
    fake = ec.FakeAdapter("fake/1", sessions={T})
    decl = fake.declaration()
    from stoner import engine_capabilities
    assert set(decl["capabilities"]) == set(engine_capabilities.CAPABILITIES)
    assert decl["adapter_version"] == "fake/1"


# ---------- third-party fake completes a handoff (real mailbox, isolated DB) ----------

class MinimalAdapter:
    """What a third party writes: identity, declared sessions/capabilities, one operation."""
    identity = "acme-term/0.1"

    def __init__(self, sid):
        self.sid, self.seen = sid, []

    def sessions(self):
        return {self.sid}

    def declaration(self):
        return ec.declaration_for(self.identity, {"wake@idle": "supported"})

    def wake(self, envelope):
        self.seen.append(envelope.ref["messages"])
        return {"outcome": "delivered", "evidence": "typed notice into pane 3"}


def test_minimal_third_party_adapter_completes_a_handoff():
    conn = store.connect()
    now = time.time()
    sid = "44444444-0000-4000-8000-000000000004"
    with conn:
        store.insert_session(conn, sid, "acme", None, [], "/tmp", None, now)
        mid = mailbox.send(conn, kind="handoff", sender="user", to_type="session", to_value=sid,
                           body="do the thing", now=now)
    core = ec.Core(ec.db_targets(conn), clock=lambda: now, sink=ec.MailboxSink(conn))
    adapter = MinimalAdapter(sid)
    token = core.register(adapter)
    wake = core.send(adapter.identity, ec.Envelope(contract=ec.CONTRACT, request_id="w1", operation="wake",
                                                   session=sid, epoch=None, deadline=None,
                                                   ref={"messages": [mid]}))
    assert wake.outcome == "delivered" and adapter.seen == [[mid]]
    for state in ("accepted", "completed"):
        r = core.report(adapter.identity, token, sid, {"contract": ec.CONTRACT, "type": "receipt",
                                                       "message_id": mid, "state": state})
        assert r.outcome == "acknowledged"
    assert conn.execute("SELECT state FROM message WHERE id = ?", (mid,)).fetchone() == ("completed",)
    assert conn.execute("SELECT adapter FROM delivery WHERE message_id = ?", (mid,)).fetchone() == ("acme-term/0.1",)
    # unsupported operations of the minimal adapter are refused by core, not by engine-specific code
    assert core.send(adapter.identity, ec.Envelope(contract=ec.CONTRACT, request_id="a1", operation="ask",
                                                   session=sid, epoch=None, deadline=None,
                                                   ref={"request": "q"})).outcome == "unsupported"
    conn.close()


def test_mailbox_sink_refuses_a_receipt_for_a_message_to_someone_else():
    conn = store.connect()
    now = time.time()
    a, b = "55555555-0000-4000-8000-000000000005", "66666666-0000-4000-8000-000000000006"
    with conn:
        for s in (a, b):
            store.insert_session(conn, s, "acme", None, [], "/tmp", None, now)
        mid = mailbox.send(conn, kind="handoff", sender="user", to_type="session", to_value=b, body="x", now=now)
    core = ec.Core(ec.db_targets(conn), clock=lambda: now, sink=ec.MailboxSink(conn))
    adapter = MinimalAdapter(a)
    token = core.register(adapter)
    r = core.report(adapter.identity, token, a, {"contract": ec.CONTRACT, "type": "receipt",
                                                 "message_id": mid, "state": "completed"})
    assert (r.outcome, r.error) == ("permanent_failure", "not_recipient")
    assert conn.execute("SELECT state FROM message WHERE id = ?", (mid,)).fetchone() == ("submitted",)
    conn.close()


# ---------- shadow: pure resolution and rendering of the existing paths ----------

@pytest.fixture
def legacy(monkeypatch, tmp_path):
    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.setattr(adapters, "codex_cli", lambda: "/fixture/codex")
    monkeypatch.setattr(store, "_alive", lambda pid: pid == 4242)
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "/fixture/cmux")
    calls = []
    monkeypatch.setattr(adapters, "run", lambda argv, **kw: calls.append(argv) or "ok")
    conn = store.connect()
    yield conn, calls, tmp_path
    conn.close()


def _seed(conn, sid, agent, tmp_path, *, waiting=False):
    now = time.time()
    with conn:
        store.insert_session(conn, sid, agent, None, [], str(tmp_path), 4242, now)
        if waiting:
            adapters.codex_wait(conn, sid, now)
        mid = mailbox.send(conn, kind="handoff", sender="user", to_type="session", to_value=sid, body="b", now=now)
    return mid


@pytest.mark.parametrize("route", ["codex-queue", "cmux-message", "herdr-prompt"])
def test_shadow_wake_matches_what_push_sends(legacy, monkeypatch, route):
    conn, calls, tmp_path = legacy
    sid = "77777777-0000-4000-8000-000000000007"
    agent = "gemini" if route == "herdr-prompt" else "codex"
    mid = _seed(conn, sid, agent, tmp_path, waiting=route == "codex-queue")
    monkeypatch.setattr(adapters, "cmux_surface_of", lambda pid: "SURF-1" if route == "cmux-message" else None)
    herdr = {sid: {"pane_id": "p1", "agent_status": "idle"}} if route == "herdr-prompt" else {}
    now = time.time()
    shadow = ec.shadow_wake(conn, sid, now, herdr)
    assert calls == [] and conn.execute("SELECT COUNT(*) FROM delivery").fetchone() == (0,)
    assert shadow["transport"] == route and shadow["envelope"]["ref"] == {"messages": [mid]}
    assert shadow["envelope"]["operation"] == "wake" and shadow["envelope"]["contract"] == ec.CONTRACT
    with conn:
        adapters.push(conn, now, herdr=herdr)
    assert len(calls) == 1 and (calls[0][4].removeprefix("--message=") if route == "codex-queue" else calls[0][-1]) == shadow["notice"]


def test_shadow_wake_for_claude_names_rewake_and_the_hook_messages(legacy):
    conn, calls, tmp_path = legacy
    sid = "88888888-0000-4000-8000-000000000008"
    mid = _seed(conn, sid, "claude", tmp_path)
    shadow = ec.shadow_wake(conn, sid, time.time(), {})
    assert shadow["transport"] == "claude-rewake" and shadow["envelope"]["ref"] == {"messages": [mid]}
    assert [m.id for m in mailbox.pending_for(conn, sid, time.time())] == [mid]  # nothing marked delivered
    assert calls == []


def test_shadow_wake_with_nothing_to_wake_is_none(legacy):
    conn, calls, tmp_path = legacy
    sid = "99999999-0000-4000-8000-000000000009"
    with conn:
        store.insert_session(conn, sid, "codex", None, [], str(tmp_path), 4242, time.time())
    assert ec.shadow_wake(conn, sid, time.time(), {}) is None and calls == []


# ---------- #166 review r1 ----------

def _handoff(conn, sid, body="review", now=None):
    now = now or time.time()
    with conn:
        if not conn.execute("SELECT 1 FROM agent_session WHERE session_id = ?", (sid,)).fetchone():
            store.insert_session(conn, sid, "acme", None, [], "/tmp", None, now)
        return mailbox.send(conn, kind="handoff", sender="user", to_type="session", to_value=sid, body=body, now=now)


def _db_core(conn, sid, **kw):
    core = ec.Core(ec.db_targets(conn), sink=ec.MailboxSink(conn), **kw)
    adapter = MinimalAdapter(sid)
    return core, adapter, core.register(adapter)


def _state(conn, mid):
    return conn.execute("SELECT state FROM message WHERE id = ?", (mid,)).fetchone()[0]


def _wake(sid, mid, rid="w1", **kw):
    return ec.Envelope(contract=ec.CONTRACT, request_id=rid, operation="wake", session=sid, ref={"messages": [mid]}, **kw)


# ① one effect per request key, even concurrently or when the mailbox write fails

def test_concurrent_identical_wake_calls_the_adapter_once(world):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    core, fake, _, _ = world
    calls, gate = [], threading.Event()

    def wake(e):
        calls.append(e.request_id)
        gate.wait(0.2)  # the second sender arrives while the first is still inside the adapter
        return {"outcome": "delivered"}

    fake.wake = wake
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: core.send("fake/1", env("wake")), range(2)))
    assert len(calls) == 1 and results[0] == results[1] and results[0].outcome == "delivered"


def test_mailbox_write_failure_retries_only_the_write():
    conn = store.connect()
    sid = "aaaa0001-0000-4000-8000-000000000001"
    mid = _handoff(conn, sid)
    core, adapter, _ = _db_core(conn, sid)
    real, fails = core.sink, [1]

    class Flaky:
        def delivered(self, *a):
            if fails:
                fails.pop()
                raise OSError("fixture sink unavailable")
            real.delivered(*a)

        def acked(self, *a):
            real.acked(*a)

    core.sink = Flaky()
    first = core.send(adapter.identity, _wake(sid, mid))
    assert first.outcome == "delivered" and adapter.seen == [[mid]]
    assert [m.id for m in mailbox.pending_for(conn, sid, time.time())] == [mid]  # not yet reflected
    again = core.send(adapter.identity, _wake(sid, mid))
    assert again == first and adapter.seen == [[mid]]  # adapter not called again
    assert mailbox.pending_for(conn, sid, time.time()) == []
    conn.close()


# ② a replayed receipt event never moves a finished handoff backwards

def test_replayed_accept_receipt_does_not_reopen_a_completed_handoff():
    conn = store.connect()
    sid = "aaaa0002-0000-4000-8000-000000000002"
    mid = _handoff(conn, sid)
    core, adapter, token = _db_core(conn, sid)
    core.send(adapter.identity, _wake(sid, mid))

    def receipt(state, event_id=None):
        ev = {"contract": ec.CONTRACT, "type": "receipt", "message_id": mid, "state": state}
        if event_id:
            ev["event_id"] = event_id
        return core.report(adapter.identity, token, sid, ev)

    first = receipt("accepted", "e1")
    assert receipt("completed", "e2").outcome == "acknowledged" and _state(conn, mid) == "completed"
    assert receipt("accepted", "e1") == first  # same event again: recorded result, no write
    assert _state(conn, mid) == "completed"
    late = receipt("accepted", "e3")  # a new, older-state event
    assert (late.outcome, late.error) == ("permanent_failure", "out_of_order") and _state(conn, mid) == "completed"
    conn.close()


# ③ every confirmed wake is reflected in the mailbox once

def test_async_wake_receipt_marks_the_message_delivered():
    conn = store.connect()
    sid = "aaaa0003-0000-4000-8000-000000000003"
    mid = _handoff(conn, sid)
    core, adapter, token = _db_core(conn, sid)
    adapter.wake = lambda e: {"outcome": "accepted"}
    assert core.send(adapter.identity, _wake(sid, mid)).outcome == "accepted"
    assert [m.id for m in mailbox.pending_for(conn, sid, time.time())] == [mid]
    seen = core.report(adapter.identity, token, sid, {"contract": ec.CONTRACT, "type": "receipt",
                                                      "operation": "wake", "request_id": "w1"})
    assert seen.outcome == "acknowledged" and mailbox.pending_for(conn, sid, time.time()) == []
    conn.close()


@pytest.mark.parametrize("path", ["disconnect-after", "reconcile-occurred"])
def test_confirmed_wake_without_a_direct_result_is_reflected(path):
    conn = store.connect()
    sid = "aaaa0004-0000-4000-8000-000000000004"
    mid = _handoff(conn, sid)
    core, adapter, _ = _db_core(conn, sid)

    def cut(e):
        raise ec.Disconnected("occurred") if path == "disconnect-after" else ec.DeadlineExceeded()

    adapter.wake = cut
    core.send(adapter.identity, _wake(sid, mid))
    if path == "reconcile-occurred":
        adapter.reconcile = lambda op, rid: "occurred"
        assert core.send(adapter.identity, _wake(sid, mid)).outcome == "delivered"
    assert mailbox.pending_for(conn, sid, time.time()) == []
    assert conn.execute("SELECT COUNT(*) FROM delivery WHERE message_id = ?", (mid,)).fetchone() == (1,)
    conn.close()


# ④ reconcile names the operation; its errors are codes, never adapter text

def test_reconcile_receives_the_operation(world):
    core, fake, _, _ = world
    asked = []
    fake.reconcile = lambda op, rid: asked.append((op, rid)) or "unknown"
    for op in ("wake", "ask"):
        fake.script[(op, "shared")] = ec.DeadlineExceeded()
        core.send("fake/1", env(op, rid="shared"))
    for op in ("wake", "ask"):
        core.send("fake/1", env(op, rid="shared"))
    assert asked == [("wake", "shared"), ("ask", "shared")]


def test_reconcile_error_is_redacted_and_keeps_the_timeout(world):
    core, fake, _, _ = world
    fake.script[("wake", "slow")] = ec.DeadlineExceeded()
    core.send("fake/1", env("wake", rid="slow"))

    def busy(op, rid):
        raise RuntimeError("token sk-ant-api03-SECRETSECRET at /Users/me/x")

    fake.reconcile = busy
    r = core.send("fake/1", env("wake", rid="slow"))
    assert (r.outcome, r.effect, r.error) == ("timeout", "unknown", "adapter_error")
    assert "SECRET" not in json.dumps(r.to_dict()) and len(fake.calls) == 1


# ⑤ epoch is checked per task, not per session

def test_epoch_is_checked_against_its_own_task():
    from stoner import assignment, tasks
    conn = store.connect()
    now = time.time()
    a_sid, b_sid = "aaaa0005-0000-4000-8000-000000000005", "aaaa0006-0000-4000-8000-000000000006"
    first, second = _handoff(conn, a_sid, "first", now), _handoff(conn, b_sid, "second", now)
    with conn:
        a = tasks.add(conn, "A", now, owner=a_sid, handoff_id=first)
        b = tasks.add(conn, "B", now, owner=b_sid, handoff_id=second)
    with conn:
        assignment.reassign(conn, b, 1, a_sid, now)
    assert assignment.latest(conn, a)[0] == 1 and assignment.latest(conn, b)[0] == 2
    core, adapter, _ = _db_core(conn, a_sid)
    assert core.send(adapter.identity, _wake(a_sid, first, "x1", task=a, epoch=1)).outcome == "delivered"
    assert core.send(adapter.identity, _wake(a_sid, second, "x2", task=b, epoch=2)).outcome == "delivered"
    assert core.send(adapter.identity, _wake(a_sid, second, "x3", task=b, epoch=1)).outcome == "stale_target"
    assert core.send(adapter.identity, _wake(a_sid, first, "x4", epoch=1)).error == "malformed"  # epoch needs a task
    conn.close()


# ⑥ the Claude shadow renders exactly what the rewake hook prints

def test_claude_shadow_notice_is_the_rewake_output(capsys):
    conn = store.connect()
    sid = "aaaa0007-0000-4000-8000-000000000007"
    now = time.time()
    with conn:
        store.insert_session(conn, sid, "claude", None, [], "/tmp", None, now)
        mailbox.send(conn, kind="handoff", sender="user", to_type="session", to_value=sid,
                     body="scheduled weekly report", now=now)
        # The rewake waits for the Stop hook to commit the turn boundary.
        conn.execute("UPDATE agent_session SET claude_stop_pending = 1 WHERE session_id = ?", (sid,))
    before = conn.total_changes
    shadow = ec.shadow_wake(conn, sid, now, {})
    assert conn.total_changes == before
    assert adapters.wait_and_wake(sid, adapters.WAIT_MARGIN_SEC + 2, poll=0.05) == 2
    assert capsys.readouterr().err.strip() == shadow["notice"].strip()
    conn.close()


# ---------- #166 review r2 ----------

def _bounded(fn, seconds=3.0):
    """fn 을 daemon 스레드에서 돌려 교착이면 실패로 (테스트 프로세스는 멈추지 않게)."""
    import threading
    box = {}

    def run():
        try:
            box["value"] = fn()
        except BaseException as e:  # noqa: BLE001 — 테스트 스레드 예외를 본 스레드로
            box["error"] = e

    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(seconds)
    assert not th.is_alive(), "deadlock: send did not return"
    if "error" in box:
        raise box["error"]
    return box["value"]


# ① the adapter callback runs outside the request lock

@pytest.mark.parametrize("returns", ["accepted", "delivered"])
def test_receipt_reported_inside_the_callback_does_not_deadlock(world, returns):
    core, fake, token, _ = world
    inner = []

    def wake(e):
        inner.append(core.report("fake/1", token, T, {"contract": ec.CONTRACT, "type": "receipt",
                                                      "operation": "wake", "request_id": e.request_id}))
        return {"outcome": returns}

    fake.wake = wake
    r = _bounded(lambda: core.send("fake/1", env("wake")))
    assert inner[0].outcome == "acknowledged"
    # the receipt that arrived first wins over the callback's own return value
    assert r.outcome == "acknowledged" and core.ledger[("fake/1", "wake", "r1")] == r


def test_receipt_inside_the_callback_reflects_the_wake_once():
    def scenario():  # sqlite 연결은 만든 스레드에서만 쓸 수 있어 전부 같은 (제한 시간) 스레드에서
        conn = store.connect()
        sid = "bbbb0001-0000-4000-8000-000000000001"
        mid = _handoff(conn, sid)
        core, adapter, token = _db_core(conn, sid)

        def wake(e):
            core.report(adapter.identity, token, sid, {"contract": ec.CONTRACT, "type": "receipt",
                                                       "operation": "wake", "request_id": e.request_id})
            return {"outcome": "delivered"}

        adapter.wake = wake
        outcome = core.send(adapter.identity, _wake(sid, mid)).outcome
        rows = conn.execute("SELECT COUNT(*) FROM delivery WHERE message_id = ?", (mid,)).fetchone()
        conn.close()
        return outcome, rows

    assert _bounded(scenario) == ("acknowledged", (1,))


def test_different_request_keys_progress_together(world):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    core, fake, _, _ = world
    both = threading.Barrier(2)

    def wake(e):
        both.wait(timeout=2)
        return {"outcome": "delivered"}

    fake.wake = wake
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda rid: core.send("fake/1", env("wake", rid=rid)), ["a", "b"]))
    assert [r.outcome for r in results] == ["delivered", "delivered"]


def test_a_reentrant_send_of_the_same_request_does_not_deadlock(world):
    core, fake, _, _ = world
    inner = []

    def wake(e):
        inner.append(core.send("fake/1", env("wake")))
        return {"outcome": "delivered"}

    fake.wake = wake
    assert _bounded(lambda: core.send("fake/1", env("wake"))).outcome == "delivered"
    assert (inner[0].outcome, inner[0].effect) == ("timeout", "unknown") and len(fake.calls) == 0


# ② the finished-state check and the ACK write share one write transaction

def test_ack_state_check_and_write_share_one_transaction():
    conn = store.connect()
    sid = "bbbb0002-0000-4000-8000-000000000002"
    mid = _handoff(conn, sid)
    core, adapter, token = _db_core(conn, sid)
    core.send(adapter.identity, _wake(sid, mid))
    seen = []

    def trace(sql):
        if sql.startswith("SELECT to_type, to_value, kind, state"):
            seen.append(("read", conn.in_transaction))
        if sql.startswith("UPDATE message SET state ="):
            seen.append(("write", conn.in_transaction))

    conn.set_trace_callback(trace)
    ev = {"contract": ec.CONTRACT, "type": "receipt", "message_id": mid, "state": "completed"}
    assert core.report(adapter.identity, token, sid, ev).outcome == "acknowledged"
    conn.set_trace_callback(None)
    assert seen == [("read", True), ("write", True)]
    assert not conn.in_transaction and _state(conn, mid) == "completed"
    conn.close()


def test_refused_ack_leaves_no_open_transaction():
    conn = store.connect()
    sid = "bbbb0003-0000-4000-8000-000000000003"
    mid = _handoff(conn, sid)
    core, adapter, token = _db_core(conn, sid)
    for state, outcome in (("completed", "acknowledged"), ("accepted", "permanent_failure")):
        r = core.report(adapter.identity, token, sid, {"contract": ec.CONTRACT, "type": "receipt",
                                                       "message_id": mid, "state": state})
        assert r.outcome == outcome and not conn.in_transaction
    assert _state(conn, mid) == "completed"
    conn.close()


# ③ a reconcile that confirms the effect is checked against the original target first

def test_reconcile_occurred_after_reassignment_is_stale(world):
    core, fake, _, targets = world
    fake.script[("wake", "slow")] = ec.DeadlineExceeded()
    core.send("fake/1", env("wake", rid="slow"))
    fake.reconciled[("wake", "slow")] = "occurred"
    targets.current[T] = (T, 2)  # reassigned between the timeout and the retry
    r = core.send("fake/1", env("wake", rid="slow"))
    # the effect is kept on record (not certified none, so no retry or fallback); only the current assignment is untouched
    assert (r.outcome, r.effect, r.error) == ("stale_target", "occurred", "stale_target")
    assert core.ledger[("fake/1", "wake", "slow")] == r and not core.may_fallback(r)
    assert core.send("fake/1", env("wake", rid="slow")) == r and len(fake.calls) == 1


def test_reconcile_occurred_after_reassignment_is_not_written_to_the_mailbox():
    from stoner import assignment, tasks
    conn = store.connect()
    now = time.time()
    a, b = "bbbb0004-0000-4000-8000-000000000004", "bbbb0005-0000-4000-8000-000000000005"
    mid = _handoff(conn, a, "job", now)
    with conn:
        store.insert_session(conn, b, "acme", None, [], "/tmp", None, now)
        task = tasks.add(conn, "job", now, owner=a, handoff_id=mid)
    core, adapter, _ = _db_core(conn, a)
    adapter.wake = lambda e: (_ for _ in ()).throw(ec.DeadlineExceeded())
    assert core.send(adapter.identity, _wake(a, mid, task=task, epoch=1)).outcome == "timeout"
    with conn:
        assignment.reassign(conn, task, 1, b, now)
    adapter.reconcile = lambda op, rid: "occurred"
    assert core.send(adapter.identity, _wake(a, mid, task=task, epoch=1)).outcome == "stale_target"
    assert conn.execute("SELECT COUNT(*) FROM delivery WHERE message_id = ? AND adapter = ?",
                        (mid, adapter.identity)).fetchone() == (0,)
    conn.close()
