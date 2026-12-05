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

    def __call__(self, session):
        return self.current.get(session)


@pytest.fixture
def world():
    targets = Targets()
    core = ec.Core(targets, clock=lambda: 1000.0)
    fake = ec.FakeAdapter("fake/1", sessions={T, O})
    token = core.register(fake)
    return core, fake, token, targets


def env(op, rid="r1", session=T, epoch=1, deadline=None, contract=ec.CONTRACT):
    return ec.Envelope(contract=contract, request_id=rid, operation=op, session=session, epoch=epoch,
                       deadline=deadline, ref=REFS.get(op, {}))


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
    assert set(e.to_dict()) == {"contract", "request_id", "operation", "session", "epoch", "deadline", "ref"}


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
                                            "request_id": "slow", "epoch": 1, "evidence": "shown at 10:00"})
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
    fake.reconciled["slow"] = answer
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
                                            "request_id": "slow", "epoch": 1})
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
                                         "request_id": "slow", "epoch": 1})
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
    mid = _seed(conn, sid, "codex", tmp_path, waiting=route == "codex-queue")
    monkeypatch.setattr(adapters, "cmux_surface_of", lambda pid: "SURF-1" if route == "cmux-message" else None)
    herdr = {sid: {"pane_id": "p1", "agent_status": "idle"}} if route == "herdr-prompt" else {}
    now = time.time()
    shadow = ec.shadow_wake(conn, sid, now, herdr)
    assert calls == [] and conn.execute("SELECT COUNT(*) FROM delivery").fetchone() == (0,)
    assert shadow["transport"] == route and shadow["envelope"]["ref"] == {"messages": [mid]}
    assert shadow["envelope"]["operation"] == "wake" and shadow["envelope"]["contract"] == ec.CONTRACT
    with conn:
        adapters.push(conn, now, herdr=herdr)
    assert len(calls) == 1 and calls[0][-1 if route != "codex-queue" else 5] == shadow["notice"]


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
