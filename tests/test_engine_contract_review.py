"""L4 contract review before activation (.brief/stoner-review-l4-contract-20261205.md), one section per finding."""
import threading
import time

import pytest

from stoner import engine_capabilities, engine_contract as ec, mailbox, store

A = "aaaa0001-0000-4000-8000-000000000001"
B = "aaaa0002-0000-4000-8000-000000000002"
C = "aaaa0003-0000-4000-8000-000000000003"


class Targets:
    def __init__(self, *sids):
        self.current = {s: (s, 1) for s in sids}

    def __call__(self, session, task=None):
        return self.current.get(session)


def env(op="wake", rid="r1", session=A, **kw):
    ref = {"wake": {"messages": ["m1"]}, "ask": {"request": "q1"}, "resume": {"checkpoint": "c1"}}[op]
    return ec.Envelope(contract=kw.pop("contract", ec.CONTRACT), request_id=rid, operation=op, session=session,
                       ref=kw.pop("ref", ref), **kw)


@pytest.fixture
def world():
    targets = Targets(A, B)
    core = ec.Core(targets, clock=lambda: 1000.0)
    fake = ec.FakeAdapter("fake/1", sessions={A, B})
    token = core.register(fake)
    return core, fake, token, targets


def _session(conn, sid, now=None):
    now = now or time.time()
    with conn:
        if not conn.execute("SELECT 1 FROM agent_session WHERE session_id = ?", (sid,)).fetchone():
            store.insert_session(conn, sid, "acme", None, [], "/tmp", None, now)


def _handoff(conn, sid, now=None):
    _session(conn, sid, now)
    with conn:
        return mailbox.send(conn, kind="handoff", sender="user", to_type="session", to_value=sid, body="b",
                            now=now or time.time())


class Recorder:
    def __init__(self):
        self.written = []

    def delivered(self, session, ids, adapter, now, current=None):
        if current is not None and not current():
            raise ec.StaleTarget(session)
        self.written.append((session, tuple(ids)))

    def acked(self, *a):
        pass


# ---------- 1. restart and two processes ----------

def test_a_second_process_does_not_send_a_request_already_in_flight():
    first_conn, second_conn = store.connect(), store.connect()
    first = ec.Core(lambda s, t=None: (s, None), ledger=ec.DbLedger(first_conn))
    second = ec.Core(lambda s, t=None: (s, None), ledger=ec.DbLedger(second_conn))
    fa, fb = ec.FakeAdapter("fake/1", sessions={A}), ec.FakeAdapter("fake/1", sessions={A})
    first.register(fa)
    second.register(fb)
    seen = []

    def wake(e):  # while process 1 is inside the adapter, process 2 sends the same request
        seen.append(second.send("fake/1", env()))
        return {"outcome": "delivered"}

    fa.wake = wake
    assert first.send("fake/1", env()).outcome == "delivered"
    assert (seen[0].outcome, seen[0].effect) == ("timeout", "unknown") and fb.calls == []
    assert second.send("fake/1", env()).outcome == "delivered" and fb.calls == []  # recorded result, no second call


# ---------- 2. fallback reasons and a single legacy caller ----------

@pytest.mark.parametrize(("code", "allowed"), [("adapter_error", True), ("malformed", False),
                                               ("undeclared_session", False), ("unknown_version", False)])
def test_permanent_failure_falls_back_only_for_adapter_errors(world, code, allowed):
    core, fake, _, _ = world
    fake.script[("wake", "x")] = ec.PermanentError(code)
    r = core.send("fake/1", env(rid="x"))
    assert (r.outcome, r.effect) == ("permanent_failure", "none") and core.may_fallback(r) is allowed


def test_contract_rejections_never_fall_back(world):
    core, _, _, targets = world
    targets.current[A] = (A, 2)
    rejected = [core.send("fake/1", env(rid="v", contract="stoner-engine/9")),
                core.send("fake/1", env(rid="m", ref={})),
                core.send("fake/1", env(rid="u", session=C)),
                core.send("fake/1", env(rid="s", task=1, epoch=1))]
    assert [r.error for r in rejected] == ["unknown_version", "malformed", "undeclared_session", "stale_target"]
    assert not any(core.may_fallback(r) for r in rejected)


def test_only_one_caller_takes_the_legacy_send_even_after_a_restart():
    conn = store.connect()
    _session(conn, A)
    core = ec.Core(ec.db_targets(conn), ledger=ec.DbLedger(conn))
    fake = ec.FakeAdapter("fake/1", sessions={A})
    core.register(fake)
    fake.script[("wake", "r1")] = ec.Disconnected("none")
    r = core.send("fake/1", env())
    assert core.claim_fallback("fake/1", env(), r) is True
    assert core.claim_fallback("fake/1", env(), r) is False  # a second caller with the same receipt
    again = core.send("fake/1", env())
    assert again == r and len(fake.calls) == 1  # the same request is not retried either
    restarted = ec.Core(ec.db_targets(store.connect()), ledger=ec.DbLedger(store.connect()))
    restarted.register(fake)
    assert restarted.claim_fallback("fake/1", env(), r) is False


def test_fallback_is_refused_when_the_target_changed(world):
    core, fake, _, targets = world
    fake.script[("wake", "r1")] = ec.Disconnected("none")
    r = core.send("fake/1", env())
    targets.current.pop(A)
    assert core.claim_fallback("fake/1", env(), r) is False
    assert core.claim_fallback("fake/1", env(session=B), r) is False  # not the receipt of this request


# ---------- 3. one request ID per recipient ----------

def test_a_group_message_gets_one_request_per_recipient():
    conn = store.connect()
    now = time.time()
    for sid in (A, B):
        _session(conn, sid, now)
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender="user", to_type="agent", to_value="acme", body="all", now=now)
    shadows = [ec.shadow_wake(conn, sid, now, herdr={}) for sid in (A, B)]
    ids = [s["envelope"]["request_id"] for s in shadows]
    assert ids[0] != ids[1] and all(s["envelope"]["ref"] == {"messages": [mid]} for s in shadows)

    core = ec.Core(ec.db_targets(conn), sink=ec.MailboxSink(conn), ledger=ec.DbLedger(conn))
    fake = ec.FakeAdapter("fake/1", sessions={A, B, C})
    token = core.register(fake)
    for s in shadows:
        assert core.send("fake/1", ec.Envelope.from_dict(s["envelope"])).outcome == "delivered"
    assert len(fake.calls) == 2
    rows = conn.execute("SELECT session_id FROM delivery WHERE message_id = ? ORDER BY session_id", (mid,)).fetchall()
    assert rows == [(A,), (B,)]
    # group ACK is judged by the actual delivery record, and each recipient's ACK stays separate
    ev = {"contract": ec.CONTRACT, "type": "receipt", "message_id": mid}
    assert core.report("fake/1", token, A, ev).outcome == "acknowledged"
    acked = dict(conn.execute("SELECT session_id, acked_at IS NOT NULL FROM delivery WHERE message_id = ?", (mid,)))
    assert acked == {A: 1, B: 0}
    assert core.report("fake/1", token, B, ev).outcome == "acknowledged"
    _session(conn, C, now)
    assert core.report("fake/1", token, C, ev).error == "not_recipient"


def test_same_key_with_a_different_envelope_is_a_conflict(world):
    core, fake, _, _ = world
    core.send("fake/1", env(rid="shared", session=A))
    r = core.send("fake/1", env(rid="shared", session=B))
    assert (r.outcome, r.error, r.effect) == ("permanent_failure", "request_conflict", "none")
    assert len(fake.calls) == 1 and not core.may_fallback(r)


# ---------- 4. receipt state transitions ----------

def test_an_expired_request_is_not_recorded_and_cannot_be_acknowledged(world):
    core, fake, token, _ = world
    r = core.send("fake/1", env(rid="late", deadline=1.0))
    assert (r.outcome, r.effect, r.error) == ("timeout", "none", "deadline") and fake.calls == []
    assert ("fake/1", "wake", "late") not in core.ledger
    rep = core.report("fake/1", token, A, {"contract": ec.CONTRACT, "type": "receipt", "operation": "wake",
                                           "request_id": "late"})
    assert rep.error == "unknown_request"


def test_a_receipt_cannot_turn_a_certified_no_effect_into_an_effect(world):
    core, fake, token, _ = world
    fake.script[("wake", "cut")] = ec.Disconnected("none")
    r = core.send("fake/1", env(rid="cut"))
    rep = core.report("fake/1", token, A, {"contract": ec.CONTRACT, "type": "receipt", "operation": "wake",
                                           "request_id": "cut"})
    assert (rep.outcome, rep.error) == ("permanent_failure", "out_of_order")
    assert core.ledger[("fake/1", "wake", "cut")] == r


def test_handoff_state_only_moves_forward():
    conn = store.connect()
    mid = _handoff(conn, A)
    core = ec.Core(ec.db_targets(conn), sink=ec.MailboxSink(conn), ledger=ec.DbLedger(conn))
    token = core.register(ec.FakeAdapter("fake/1", sessions={A}))

    def ack(state, eid):
        return core.report("fake/1", token, A, {"contract": ec.CONTRACT, "type": "receipt", "message_id": mid,
                                                "state": state, "event_id": eid})

    assert ack("working", "e1").outcome == "acknowledged"
    late = ack("accepted", "e0")  # an older receipt under a new event ID
    assert (late.outcome, late.error) == ("permanent_failure", "out_of_order")
    assert conn.execute("SELECT state FROM message WHERE id = ?", (mid,)).fetchone() == ("working",)
    assert ack("working", "e1").outcome == "acknowledged"  # replay of the same event
    clash = ack("completed", "e1")  # same event ID, different content
    assert (clash.outcome, clash.error) == ("permanent_failure", "request_conflict")


# ---------- 5. a direct result is checked against the current assignment ----------

def test_a_direct_result_after_reassignment_keeps_the_effect_but_not_the_delivery():
    targets = Targets(A)
    sink = Recorder()
    core = ec.Core(targets, clock=lambda: 1000.0, sink=sink)
    fake = ec.FakeAdapter("fake/1", sessions={A})
    core.register(fake)

    def wake(e):
        targets.current[A] = (A, 2)  # reassigned while the adapter was working
        return {"outcome": "delivered"}

    fake.wake = wake
    r = core.send("fake/1", env(task=1, epoch=1))
    assert (r.outcome, r.effect, r.error) == ("stale_target", "occurred", "stale_target")
    assert sink.written == [] and not core.may_fallback(r)


def test_a_retried_mailbox_write_rechecks_the_target_inside_the_write():
    targets = Targets(A)
    sink = Recorder()
    core = ec.Core(targets, clock=lambda: 1000.0, sink=sink)
    fake = ec.FakeAdapter("fake/1", sessions={A})
    core.register(fake)
    real = sink.delivered
    sink.delivered = lambda *a: (_ for _ in ()).throw(OSError("locked"))
    assert core.send("fake/1", env(task=1, epoch=1)).outcome == "delivered"
    sink.delivered = real
    targets.current[A] = (A, 2)
    r = core.send("fake/1", env(task=1, epoch=1))
    assert (r.outcome, r.effect) == ("stale_target", "occurred") and sink.written == []
    assert core.unreflected() == []


# ---------- 6. resume keeps the session it continued in ----------

def test_resume_receipt_inside_the_callback_keeps_the_resulting_session(world):
    core, fake, token, _ = world

    def resume(e):
        core.report("fake/1", token, A, {"contract": ec.CONTRACT, "type": "receipt", "operation": "resume",
                                         "request_id": e.request_id, "resulting_session": B})
        return {"outcome": "delivered", "resulting_session": B}

    fake.resume = resume
    r = core.send("fake/1", env("resume"))
    assert (r.outcome, r.resulting_session) == ("acknowledged", B)


def test_resume_receipt_without_a_session_is_filled_from_the_direct_result(world):
    core, fake, token, _ = world

    def resume(e):
        core.report("fake/1", token, A, {"contract": ec.CONTRACT, "type": "receipt", "operation": "resume",
                                         "request_id": e.request_id})
        return {"outcome": "delivered", "resulting_session": B}

    fake.resume = resume
    assert core.send("fake/1", env("resume")).resulting_session == B


def test_resume_without_a_known_session_stays_unconfirmed(world):
    core, fake, _, _ = world
    fake.script[("resume", "r1")] = {"outcome": "delivered"}
    r = core.send("fake/1", env("resume"))
    assert (r.outcome, r.effect, r.resulting_session) == ("accepted", "occurred", None)
    fake.script[("resume", "r2")] = ec.DeadlineExceeded()
    core.send("fake/1", env("resume", rid="r2"))
    fake.reconciled[("resume", "r2")] = {"effect": "occurred", "resulting_session": B}
    assert (core.send("fake/1", env("resume", rid="r2")).outcome,
            core.ledger[("fake/1", "resume", "r2")].resulting_session) == ("delivered", B)


def test_db_targets_let_resume_reach_an_exited_session():
    conn = store.connect()
    _session(conn, A)
    with conn:
        conn.execute("UPDATE agent_session SET ended_at = ? WHERE session_id = ?", (time.time(), A))
    core = ec.Core(ec.db_targets(conn))
    fake = ec.FakeAdapter("fake/1", sessions={A})
    core.register(fake)
    assert core.send("fake/1", env("wake")).outcome == "stale_target"
    assert core.send("fake/1", env("resume")).outcome == "delivered"


# ---------- 7. waiting on another thread is bounded, and every exit wakes waiters ----------

def test_another_thread_returns_at_its_own_deadline():
    core = ec.Core(lambda s, t=None: (s, None), wait_limit=10.0)
    fake = ec.FakeAdapter("fake/1", sessions={A})
    core.register(fake)
    entered, release = threading.Event(), threading.Event()

    def wake(e):
        entered.set()
        release.wait(5)
        return {"outcome": "delivered"}

    fake.wake = wake
    first = threading.Thread(target=lambda: core.send("fake/1", env()))
    first.start()
    assert entered.wait(2)
    started = time.time()
    r = core.send("fake/1", env(deadline=time.time() + 0.2))
    assert time.time() - started < 2 and (r.outcome, r.effect) == ("timeout", "unknown")
    release.set()
    first.join(5)
    assert core.ledger[("fake/1", "wake", "r1")].outcome == "delivered"


def test_waiters_wake_even_when_recording_the_result_fails():
    class Flaky(ec.MemoryLedger):
        def __setitem__(self, key, value):
            if value.outcome == "delivered":
                raise OSError("disk full")
            super().__setitem__(key, value)

    core = ec.Core(lambda s, t=None: (s, None), ledger=Flaky(), wait_limit=10.0)
    fake = ec.FakeAdapter("fake/1", sessions={A})
    core.register(fake)
    entered, release, waited = threading.Event(), threading.Event(), {}

    def wake(e):
        entered.set()
        release.wait(5)
        return {"outcome": "delivered"}

    fake.wake = wake

    def first():
        with pytest.raises(OSError):
            core.send("fake/1", env())

    t1 = threading.Thread(target=first)
    t1.start()
    assert entered.wait(2)

    def second():
        start = time.time()
        waited["r"] = core.send("fake/1", env())
        waited["s"] = time.time() - start

    t2 = threading.Thread(target=second)
    t2.start()
    time.sleep(0.1)
    release.set()
    t1.join(5)
    t2.join(5)
    assert waited["s"] < 5 and waited["r"].outcome == "timeout"


def test_declaration_is_read_outside_the_request_lock(world):
    core, fake, _, _ = world
    held = []
    real = fake.declaration

    def declaration():
        held.append(core._lock(("fake/1", "wake", "r1")).locked())
        return real()

    fake.declaration = declaration
    core.send("fake/1", env())
    assert held and not any(held)


# ---------- 8. input checks and masked errors at the whole adapter boundary ----------

@pytest.mark.parametrize("raw", [
    {"request_id": None}, {"request_id": 7}, {"session": None}, {"epoch": "1", "task": 1}, {"task": True},
    {"deadline": "soon"}, {"ref": {"messages": []}}, {"ref": {"messages": [1]}}, {"ref": "m1"},
])
def test_envelope_fields_are_checked_before_stringifying(world, raw):
    core, fake, _, _ = world
    base = {"contract": ec.CONTRACT, "request_id": "r1", "operation": "wake", "session": A,
            "ref": {"messages": ["m1"]}}
    e = ec.Envelope.from_dict({**base, **raw})
    assert "None" not in (e.request_id, e.session)
    r = core.send("fake/1", e)
    assert (r.outcome, r.error) == ("permanent_failure", "malformed") and fake.calls == []


@pytest.mark.parametrize(("op", "ref"), [("ask", {}), ("ask", {"request": 3}), ("resume", {"checkpoint": None})])
def test_operation_refs_are_checked(world, op, ref):
    core, fake, _, _ = world
    assert core.send("fake/1", env(op, ref=ref)).error == "malformed" and fake.calls == []


@pytest.mark.parametrize("broken", ["sessions", "declaration"])
def test_metadata_failures_are_masked_as_adapter_errors(world, broken):
    core, fake, token, _ = world
    setattr(fake, broken, lambda: (_ for _ in ()).throw(RuntimeError("token sk-ant-api03-SECRET in /Users/me")))
    r = core.send("fake/1", env())
    assert (r.outcome, r.effect, r.error) == ("permanent_failure", "none", "adapter_error") and fake.calls == []
    rep = core.report("fake/1", token, A, {"contract": ec.CONTRACT, "type": "progress"})
    assert rep.error == "adapter_error" and "SECRET" not in str(rep.to_dict())


@pytest.mark.parametrize("returned", [["delivered"], "delivered", {"outcome": "delivered", "resulting_session": 5}])
def test_a_bad_return_value_does_not_claim_no_effect(world, returned):
    core, fake, _, _ = world
    op = "resume" if isinstance(returned, dict) else "wake"
    fake.script[(op, "r1")] = returned
    r = core.send("fake/1", env(op))
    assert r.effect != "none" and not core.may_fallback(r)


@pytest.mark.parametrize("event", [
    {"type": "receipt", "request_id": "r1", "operation": None},
    {"type": "receipt", "request_id": 5, "operation": "wake"},
    {"type": "receipt", "message_id": ["m"]},
    {"type": "progress", "task": "1"},
])
def test_report_fields_are_checked(world, event):
    core, _, token, _ = world
    r = core.report("fake/1", token, A, {"contract": ec.CONTRACT, **event})
    assert (r.outcome, r.error) == ("permanent_failure", "malformed") and "None" not in r.request_id


# ---------- 9. the adapter M8 judged is the adapter L4 calls ----------

def test_route_must_match_the_running_declaration(world):
    core, fake, _, _ = world
    r = core.send("fake/1", env(), route={"adapter": "fake/1", "adapter_version": "fake/0"})
    assert (r.outcome, r.error) == ("permanent_failure", "route_mismatch") and fake.calls == []
    other = core.send("fake/1", env(rid="r2"), route={"adapter": "other/1", "adapter_version": "fake/1"})
    assert other.error == "route_mismatch"
    route = {"adapter": "fake/1", "adapter_version": "fake/1"}
    assert core.send("fake/1", env(rid="r3"), route=route).outcome == "delivered"
    assert core.ledger.route(("fake/1", "wake", "r3")) == route


def test_push_records_the_route_m8_evaluates_for_the_session(monkeypatch, tmp_path):
    from stoner import adapters
    monkeypatch.setattr(adapters, "codex_cli", lambda: "/fixture/codex")
    monkeypatch.setattr(store, "_alive", lambda pid: pid == 4242)
    monkeypatch.setattr(adapters, "run", lambda argv, **kw: "ok")
    conn = store.connect()
    now = time.time()
    with conn:
        store.insert_session(conn, A, "codex", None, [], str(tmp_path), 4242, now)
        adapters.codex_wait(conn, A, now)
        key = ec.TARGETS["codex-queue"]
        store.set_setting(conn, key, "on")
        store.approve_setting(conn, key)
        mid = mailbox.send(conn, kind="handoff", sender="user", to_type="session", to_value=A, body="b", now=now)
    m8 = engine_capabilities._session(conn, A, [], now, {})  # what send_plan judges for this recipient
    with conn:
        adapters.push(conn, now, herdr={})
    rid = ec.push_request_id(A, [mid])
    stored = ec.DbLedger(conn).route(("codex-queue", "wake", rid))
    assert (m8["transport"], m8["adapter_version"]) == ("codex-queue", stored["adapter_version"])
    assert stored["adapter"] == "codex-queue"
