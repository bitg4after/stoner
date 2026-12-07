"""PR #170 review (.brief/stoner-review-170-20261205.md): recovery of activated delivery, one section per finding."""
import json
import time

import pytest

from stoner import adapters, engine_capabilities, engine_contract as ec, mailbox, store
from tests.test_engine_contract_activation import PANE, QUEUE, _handoff, _turn_on, legacy_world

DISP = "dddd0001-0000-4000-8000-000000000001"


@pytest.fixture
def legacy(monkeypatch, tmp_path):
    yield from legacy_world(monkeypatch, tmp_path)


def _reservation(conn, mid, sid=QUEUE, transport="codex-queue", at=None):
    """A request a crashed process reserved and never finished (the same DB state whether the queue got it or not)."""
    env = ec.Envelope(contract=ec.CONTRACT, request_id=ec.push_request_id(sid, [mid]), operation="wake", session=sid,
                      ref={"messages": [mid]})
    key = (transport, "wake", env.request_id)
    pending = ec.Receipt(adapter=transport, operation="wake", request_id=env.request_id, session=sid,
                         outcome="timeout", effect="unknown", error="in_flight", at=at or time.time())
    assert ec.DbLedger(conn).claim(key, pending, [mid], env.fingerprint(), None, env.to_dict())
    return key


def _dispatcher(conn):
    with conn:
        store.insert_session(conn, DISP, "claude", None, [], "/tmp", None, time.time())
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES (?, ?, ?)",
                     (mailbox.DISPATCHER_ROLE, DISP, time.time()))


def _notices(conn):
    return conn.execute("SELECT body FROM message WHERE to_value = ? AND sender = 'stoner'", (DISP,)).fetchall()


def _receipt(conn, key):
    return ec.DbLedger(conn).get(key)


# ---------- 1. elapsed time is not evidence of no effect ----------

def test_an_unfinished_reservation_is_never_resent_however_long_it_waits(legacy):
    conn, calls, _, _ = legacy
    _dispatcher(conn)
    _turn_on(conn, "codex-queue")
    mid = _handoff(conn, QUEUE)
    now = time.time()
    key = _reservation(conn, mid, at=now)
    for later in (1, 301, 86400):
        with conn:
            adapters.push(conn, now + later, herdr={})
    assert calls == []
    assert ec.phase(_receipt(conn, key)) == "in_flight"
    assert len(_notices(conn)) == 1  # the dispatcher hears about it once, so a person can recover it
    # the hook path delivers the message later: reconcile now sees the delivery and the request closes
    with conn:
        mailbox.mark_delivered(conn, [mid], QUEUE, "hook-inject", now)
        adapters.push(conn, now + 86401, herdr={})
    assert calls == [] and ec.phase(_receipt(conn, key)) == "occurred"
    assert ec.DbLedger(conn).unresolved(QUEUE) == []


# ---------- 2. a lost response is unknown, not "no effect" ----------

def test_a_lost_response_stays_unknown_and_does_not_fall_back(legacy):
    conn, calls, outcome, _ = legacy
    _turn_on(conn, "codex-queue")
    _handoff(conn, QUEUE)
    outcome["contract"] = "unknown"  # the queue may have accepted it, then the reply was lost (timeout, exit 1)
    herdr = {QUEUE: {"pane_id": "p1", "agent_status": "idle"}}
    with conn:
        adapters.push(conn, time.time(), herdr=herdr)
    assert [c[0] for c in calls] == ["/fixture/codex"]  # no herdr in the same push
    stored = json.loads(conn.execute("SELECT receipt FROM engine_receipt").fetchone()[0])
    assert (stored["outcome"], stored["effect"]) == ("timeout", "unknown")
    with conn:
        adapters.push(conn, time.time() + 600, herdr=herdr)
    assert len(calls) == 1


def test_run_outcome_tells_not_started_from_lost(tmp_path):
    from stoner import proc
    assert proc.run_outcome([str(tmp_path / "missing")]) == "not_run"
    assert proc.run_outcome(["/bin/sh", "-c", "exit 0"]) == "ok"
    assert proc.run_outcome(["/bin/sh", "-c", "exit 3"]) == "unknown"
    assert proc.run_outcome(["/bin/sh", "-c", "sleep 5"], timeout=0.2) == "unknown"


# ---------- 3. new mail, another route or turning the target off never skips recovery ----------

@pytest.mark.parametrize("change", ["new_mail", "route", "off"])
def test_an_unfinished_request_is_recovered_before_any_new_send(legacy, change):
    conn, calls, _, surfaces = legacy
    _turn_on(conn, "codex-queue")
    mid = _handoff(conn, QUEUE)
    key = _reservation(conn, mid)
    if change == "new_mail":
        _handoff(conn, QUEUE)
    elif change == "route":
        _turn_on(conn, "cmux-message")
        with conn:
            adapters.stop_waiter(conn, QUEUE)  # the waiter ended: the route is now cmux
        surfaces["surface"] = "SURF-1"
    else:
        with conn:
            store.set_setting(conn, ec.TARGETS["codex-queue"], "off")
    with conn:
        results = adapters.push(conn, time.time() + 2, herdr={})
    if change == "new_mail":  # the new message goes out alone; the unconfirmed one is never announced again
        assert len(calls) == 1 and mid not in " ".join(calls[0])
        sent = [json.loads(m) for (m,) in conn.execute("SELECT messages FROM engine_receipt WHERE request_id != ?",
                                                       (key[2],))]
        assert len(sent) == 1 and mid not in sent[0]
    else:
        assert calls == [] and dict(results)[QUEUE] == "delivery unconfirmed → reconciled next round"
    assert ec.phase(_receipt(conn, key)) == "in_flight"


# ---------- 4. completion and waiter release only after the mailbox write ----------

def test_a_failed_mailbox_write_is_not_reported_as_delivered(legacy, monkeypatch):
    conn, calls, _, _ = legacy
    _turn_on(conn, "codex-queue")
    mid = _handoff(conn, QUEUE)
    real = mailbox.mark_delivered
    monkeypatch.setattr(mailbox, "mark_delivered", lambda *a: (_ for _ in ()).throw(store.sqlite3.OperationalError("locked")))
    with conn:
        results = adapters.push(conn, time.time(), herdr={})
    assert dict(results)[QUEUE] == "delivery unconfirmed → reconciled next round"
    assert conn.execute("SELECT waiter_token FROM agent_session WHERE session_id = ?", (QUEUE,)).fetchone()[0]
    assert conn.execute("SELECT reflected FROM engine_receipt").fetchone() == (0,)
    monkeypatch.setattr(mailbox, "mark_delivered", real)
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert len(calls) == 1  # only the DB write was redone
    assert conn.execute("SELECT message_id FROM delivery").fetchall() == [(mid,)]
    assert conn.execute("SELECT waiter_token FROM agent_session WHERE session_id = ?", (QUEUE,)).fetchone() == (None,)


# ---------- 5. the real push envelope carries the task and epoch ----------

def _task(conn, mid, sid, epoch=1):
    now = time.time()
    with conn:
        tid = conn.execute("INSERT INTO task (handoff_id, title, state, created_at, updated_at) "
                           "VALUES (?, 't', 'open', ?, ?)", (mid, now, now)).lastrowid
        conn.execute("INSERT INTO assignment (task_id, epoch, session_id, handoff_id, assigned_at) VALUES (?, ?, ?, ?, ?)",
                     (tid, epoch, sid, mid, now))
    return tid


def test_push_envelope_has_the_task_and_epoch_and_a_reassignment_blocks_the_delivery(legacy):
    conn, calls, outcome, _ = legacy
    _turn_on(conn, "codex-queue")
    mid = _handoff(conn, QUEUE)
    tid = _task(conn, mid, QUEUE)

    def reassign():  # same session, new epoch, while the queue call is out
        conn.execute("UPDATE assignment SET ended_at = ? WHERE task_id = ?", (time.time(), tid))
        conn.execute("INSERT INTO assignment (task_id, epoch, session_id, assigned_at) VALUES (?, 2, ?, ?)",
                     (tid, QUEUE, time.time()))
        conn.commit()

    outcome["during"] = reassign
    with conn:
        adapters.push(conn, time.time(), herdr={})
    stored = json.loads(conn.execute("SELECT receipt FROM engine_receipt").fetchone()[0])
    assert (stored["task"], stored["epoch"]) == (tid, 1)
    assert (stored["outcome"], stored["effect"]) == ("stale_target", "occurred")
    assert conn.execute("SELECT COUNT(*) FROM delivery").fetchone() == (0,)


def test_mixed_tasks_are_each_checked_when_marking_delivery(legacy):
    conn, calls, outcome, _ = legacy
    _turn_on(conn, "codex-queue")
    first, second = _handoff(conn, QUEUE), _handoff(conn, QUEUE)
    _task(conn, first, QUEUE)
    other = _task(conn, second, QUEUE)
    outcome["during"] = lambda: (conn.execute("UPDATE assignment SET ended_at = 1 WHERE task_id = ?", (other,)),
                                 conn.commit())
    with conn:
        adapters.push(conn, time.time(), herdr={})
    envelope = json.loads(conn.execute("SELECT envelope FROM engine_receipt").fetchone()[0])
    assert set(envelope["ref"]["assignments"]) == {first, second} and envelope["task"] is None
    assert conn.execute("SELECT COUNT(*) FROM delivery").fetchone() == (0,)


# ---------- 6. the M8 submission decision reaches the L4 call ----------

def _plan(sid, transport, version, required):
    return {"required": required, "recipients": [{"session_id": sid, "transport": transport,
                                                  "adapter_version": version}]}


def _enforce(conn):
    with conn:
        store.set_setting(conn, engine_capabilities.MODE, "enforce")
        store.approve_setting(conn, engine_capabilities.MODE)


@pytest.mark.parametrize("mode", ["warn", "enforce"])
def test_the_submitted_requirement_is_judged_again_at_execution(legacy, mode):
    conn, calls, _, _ = legacy
    _dispatcher(conn)
    _turn_on(conn, "codex-queue")
    if mode == "enforce":
        _enforce(conn)
    mid = _handoff(conn, QUEUE)
    with conn:  # submitted while the session was on herdr, requiring ask.present, which codex-queue does not declare
        engine_capabilities.record_plan(conn, mid, _plan(QUEUE, "herdr-prompt", "herdr-prompt/1", ["ask.present"]))
    for _ in range(2):
        with conn:
            adapters.push(conn, time.time(), herdr={})
    stored = json.loads(conn.execute("SELECT receipt FROM engine_receipt").fetchone()[0])
    route = json.loads(conn.execute("SELECT route FROM engine_receipt").fetchone()[0])
    assert route["missing"] == ["ask.present"]
    if mode == "enforce":  # refused as M8 enforce would, recorded, dispatcher told once, nothing sent
        assert calls == [] and (stored["outcome"], stored["error"]) == ("unsupported", "unsupported_capability")
        assert len(_notices(conn)) == 1
    else:  # warn: sent, but through the contract so a lost reply is still tracked
        assert len(calls) == 1 and (stored["outcome"], stored["effect"]) == ("delivered", "occurred")


def test_the_route_records_the_submitted_route_and_the_rejudgement(legacy):
    conn, calls, _, _ = legacy
    _turn_on(conn, "codex-queue")
    mid = _handoff(conn, QUEUE)
    with conn:
        engine_capabilities.record_plan(conn, mid, _plan(QUEUE, "herdr-prompt", "herdr-prompt/1", ["wake@idle"]))
    with conn:
        adapters.push(conn, time.time(), herdr={})
    route = json.loads(conn.execute("SELECT route FROM engine_receipt").fetchone()[0])
    assert route["required"] == ["wake@idle"] and route["rejudged"] is True
    assert route["submitted"] == [{"message": mid, "transport": "herdr-prompt", "adapter_version": "herdr-prompt/1"}]


def test_cli_send_with_require_records_the_plan(monkeypatch):
    import sys
    from stoner import cli
    conn = store.connect()
    sid = "eeee0001-0000-4000-8000-000000000001"
    with conn:
        store.insert_session(conn, sid, "codex", None, [], "/tmp", None, time.time())
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {})
    monkeypatch.setattr(sys, "argv", ["stoner", "send", "--to", f"session:{sid}", "--kind", "handoff",
                                      "--require", "wake", "do it"])
    cli.main()
    row = store.connect().execute("SELECT session_id, required FROM engine_route").fetchone()
    assert row == (sid, json.dumps(["wake@idle"]))


# ---------- 7. the ACK and the event record commit together ----------

def _ack_core(conn, sid):
    core = ec.Core(ec.db_targets(conn), sink=ec.MailboxSink(conn), ledger=ec.DbLedger(conn))
    token = core.register(ec.FakeAdapter("fake/1", sessions={sid}))
    return core, token


def test_a_failed_event_write_rolls_back_the_ack(monkeypatch):
    conn = store.connect()
    sid = "ffff0001-0000-4000-8000-000000000001"
    with conn:
        store.insert_session(conn, sid, "codex", None, [], "/tmp", None, time.time())
        mid = mailbox.send(conn, kind="handoff", sender="user", to_type="session", to_value=sid, body="b",
                           now=time.time())
    core, token = _ack_core(conn, sid)
    ev = {"contract": ec.CONTRACT, "type": "receipt", "message_id": mid, "state": "completed", "event_id": "e1"}
    real = ec.DbLedger.put_event

    def broken(self, *a, **kw):
        raise store.sqlite3.OperationalError("disk I/O")

    monkeypatch.setattr(ec.DbLedger, "put_event", broken)
    with pytest.raises(store.sqlite3.OperationalError):
        core.report("fake/1", token, sid, ev)
    assert conn.execute("SELECT state FROM message WHERE id = ?", (mid,)).fetchone() == ("submitted",)
    monkeypatch.setattr(ec.DbLedger, "put_event", real)
    first = core.report("fake/1", token, sid, ev)
    done_at = conn.execute("SELECT state_ack_at FROM message WHERE id = ?", (mid,)).fetchone()[0]
    restarted, token2 = _ack_core(store.connect(), sid)
    assert restarted.report("fake/1", token2, sid, ev) == first
    assert conn.execute("SELECT state_ack_at FROM message WHERE id = ?", (mid,)).fetchone()[0] == done_at


def test_the_same_event_from_two_connections_applies_once(monkeypatch):
    conn = store.connect()
    sid = "ffff0002-0000-4000-8000-000000000002"
    with conn:
        store.insert_session(conn, sid, "codex", None, [], "/tmp", None, time.time())
        mid = mailbox.send(conn, kind="handoff", sender="user", to_type="session", to_value=sid, body="b",
                           now=time.time())
    ev = {"contract": ec.CONTRACT, "type": "receipt", "message_id": mid, "state": "completed", "event_id": "e1"}
    first_core, t1 = _ack_core(conn, sid)
    other = store.connect()
    second_core, t2 = _ack_core(other, sid)
    second_ledger = second_core.ledger
    real = second_ledger.event
    looks = []

    def racing(ekey):  # the second connection looked before the first committed
        looks.append(ekey)
        return None if len(looks) == 1 else real(ekey)

    monkeypatch.setattr(second_ledger, "event", racing)
    first = first_core.report("fake/1", t1, sid, ev)
    done_at = conn.execute("SELECT state_ack_at FROM message WHERE id = ?", (mid,)).fetchone()[0]
    assert second_core.report("fake/1", t2, sid, ev) == first
    assert conn.execute("SELECT state_ack_at FROM message WHERE id = ?", (mid,)).fetchone()[0] == done_at


# ---------- retention ----------

def test_retention_keeps_unfinished_requests():
    conn = store.connect()
    ledger = ec.DbLedger(conn)
    old = time.time() - ec.RETENTION - 10

    now = time.time()
    with conn:  # a 30-day handoff still pending after 14 days, and one that expired
        live = mailbox.send(conn, kind="handoff", sender="user", to_type="session", to_value=QUEUE, body="b", now=old)
        conn.execute("UPDATE message SET expires_at = ? WHERE id = ?", (now + 16 * 86400, live))
        gone = mailbox.send(conn, kind="handoff", sender="user", to_type="session", to_value=QUEUE, body="b", now=old)
        conn.execute("UPDATE message SET expires_at = ? WHERE id = ?", (now - 1, gone))
        done = mailbox.send(conn, kind="handoff", sender="user", to_type="session", to_value=QUEUE, body="b", now=old)
        mailbox.mark_delivered(conn, [done], QUEUE, "codex-queue", old)

    def put(rid, outcome, effect, error=None, reflected=0, messages=(), op="wake", resulting=None):
        r = ec.Receipt(adapter="codex-queue", operation=op, request_id=rid, session=QUEUE, outcome=outcome,
                       effect=effect, error=error, resulting_session=resulting)
        with conn:
            conn.execute("INSERT INTO engine_receipt (adapter, operation, request_id, receipt, reflected, session_id, "
                         "messages, updated_at) VALUES ('codex-queue', ?, ?, ?, ?, ?, ?, ?)",
                         (op, rid, json.dumps(r.to_dict()), reflected, QUEUE, json.dumps(list(messages)), old))

    put("done", "delivered", "occurred", reflected=1, messages=[done])
    put("failed", "retryable_failure", "none", "disconnected", messages=[live])
    put("open", "timeout", "unknown", "in_flight", messages=[live])
    put("unreflected", "delivered", "occurred", messages=[live])
    put("open-expired", "timeout", "unknown", "in_flight", messages=[gone])
    put("resume-waiting", "accepted", "occurred", op="resume")
    put("resume-done", "delivered", "occurred", op="resume", resulting=PANE)
    with conn:
        conn.execute("INSERT INTO engine_event (adapter, event_id, session_id, message_id, state, receipt, at) "
                     "VALUES ('fake/1', 'e', ?, 'm', '', '{}', ?)", (QUEUE, old))
        for mid in (live, gone, done):
            conn.execute("INSERT INTO engine_route (message_id, session_id, transport, adapter_version, required, "
                         "decided_at) VALUES (?, ?, 'codex-queue', 'codex-queue/1', '[]', ?)", (mid, QUEUE, old))
    ledger.prune(now - ec.RETENTION, now)
    left = {r[0] for r in conn.execute("SELECT request_id FROM engine_receipt")}
    assert left == {"open", "unreflected", "resume-waiting"}
    assert conn.execute("SELECT COUNT(*) FROM engine_event").fetchone() == (0,)
    assert [r[0] for r in conn.execute("SELECT message_id FROM engine_route")] == [live]


# ---------- resume follow-up from the earlier review table ----------

def test_a_later_receipt_fills_the_resume_session():
    core = ec.Core(lambda s, t=None: (s, None))
    fake = ec.FakeAdapter("fake/1", sessions={QUEUE})
    token = core.register(fake)

    def resume(e):
        core.report("fake/1", token, QUEUE, {"contract": ec.CONTRACT, "type": "receipt", "operation": "resume",
                                             "request_id": e.request_id})
        return {"outcome": "delivered"}

    fake.resume = resume
    env = ec.Envelope(contract=ec.CONTRACT, request_id="r1", operation="resume", session=QUEUE,
                      ref={"checkpoint": "c1"})
    assert core.send("fake/1", env).resulting_session is None
    again = core.report("fake/1", token, QUEUE, {"contract": ec.CONTRACT, "type": "receipt", "operation": "resume",
                                                 "request_id": "r1", "resulting_session": PANE})
    assert again.resulting_session == PANE and core.ledger[("fake/1", "resume", "r1")].resulting_session == PANE


# ---------- round 2 (.brief/stoner-review-170-r2-20261205.md) ----------

def test_overlapping_pushes_never_announce_the_same_message_twice(legacy):
    """r2-1: a second worker with an older pending list runs while the first is inside codex queue."""
    conn, calls, outcome, _ = legacy
    _turn_on(conn, "codex-queue")
    first = _handoff(conn, QUEUE)
    stale = [m for m in mailbox.pending_for(conn, QUEUE, time.time()) if m.id == first]
    _handoff(conn, QUEUE)
    other = store.connect()
    seen = []

    def overlap():
        if not seen:
            seen.append(ec.deliver(other, "codex-queue", QUEUE, "codex", stale, time.time(),
                                   lambda notice: adapters.codex_queue_outcome(QUEUE, notice)))

    outcome["during"], outcome["contract"] = overlap, "unknown"
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert seen == ["wait"] and len(calls) == 1  # the first message is already held by the first request
    with conn:
        assert ec.deliver(conn, "codex-queue", QUEUE, "codex", stale, time.time(),
                          lambda notice: adapters.codex_queue_outcome(QUEUE, notice)) == "wait"
    assert len(calls) == 1


def test_a_delivered_message_in_an_old_list_is_not_sent_again(legacy):
    conn, calls, _, _ = legacy
    _turn_on(conn, "codex-queue")
    mid = _handoff(conn, QUEUE)
    stale = mailbox.pending_for(conn, QUEUE, time.time())
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert ec.deliver(conn, "codex-queue", QUEUE, "codex", stale, time.time(),
                      lambda notice: adapters.codex_queue_outcome(QUEUE, notice)) == "wait"
    assert len(calls) == 1 and conn.execute("SELECT message_id FROM delivery").fetchall() == [(mid,)]


def test_push_with_everything_off_leaves_the_callers_transaction_alone(monkeypatch):
    """r2-2: the periodic prune must not commit what the caller has not committed."""
    monkeypatch.setattr(ec, "_pruned_at", {})
    conn = store.connect()
    conn.execute("INSERT INTO setting (key, value) VALUES ('probe_key', 'x')")
    assert conn.in_transaction
    adapters.push(conn, time.time(), herdr={})
    conn.rollback()
    assert conn.execute("SELECT 1 FROM setting WHERE key = 'probe_key'").fetchone() is None
    with conn:
        adapters.push(conn, time.time(), herdr={})  # outside a transaction the prune runs on its own
    assert ec._pruned_at


def test_an_expired_unconfirmed_message_does_not_hold_up_later_mail(legacy):
    """r2-3: only the unconfirmed messages wait; once they expire nothing is blocked."""
    conn, calls, _, _ = legacy
    _turn_on(conn, "codex-queue")
    mid = _handoff(conn, QUEUE)
    key = _reservation(conn, mid)
    with conn:
        conn.execute("UPDATE message SET expires_at = ? WHERE id = ?", (time.time() - 1, mid))
        store.set_setting(conn, ec.TARGETS["codex-queue"], "off")
    later = _handoff(conn, QUEUE)
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert len(calls) == 1 and conn.execute("SELECT message_id FROM delivery").fetchall() == [(later,)]
    assert ec.phase(_receipt(conn, key)) == "in_flight"  # the unknown effect stays on record


def test_the_dispatcher_notice_waits_for_a_dispatcher(legacy):
    """r2-4: no dispatcher yet → nothing marked; one appears → told once, even across repeated recoveries."""
    conn, calls, _, _ = legacy
    _turn_on(conn, "codex-queue")
    mid = _handoff(conn, QUEUE)
    key = _reservation(conn, mid)
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert conn.execute("SELECT notified FROM engine_receipt WHERE request_id = ?", (key[2],)).fetchone() == (0,)
    _dispatcher(conn)
    for _ in range(2):
        with conn:
            adapters.push(conn, time.time(), herdr={})
        ec.recover(store.connect(), QUEUE, "codex", time.time())  # another connection recovering too
    assert len(_notices(conn)) == 1 and calls == []


def test_a_database_from_the_previous_pr_head_upgrades():
    """6e074ae created engine_receipt without session_id/envelope/notified; the index must come after the columns."""
    conn = store.connect()
    with conn:
        conn.execute("DROP INDEX IF EXISTS engine_receipt_session")
        conn.execute("DROP TABLE engine_receipt")
        conn.execute("CREATE TABLE engine_receipt (adapter TEXT NOT NULL, operation TEXT NOT NULL, request_id TEXT NOT "
                     "NULL, receipt TEXT NOT NULL, messages TEXT NOT NULL DEFAULT '[]', fingerprint TEXT, route TEXT, "
                     "reflected INTEGER NOT NULL DEFAULT 0, fallback INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT "
                     "NULL, PRIMARY KEY (adapter, operation, request_id))")
        conn.execute("INSERT INTO engine_receipt (adapter, operation, request_id, receipt, updated_at) "
                     "VALUES ('codex-queue', 'wake', 'old', '{}', 1)")
        conn.execute("PRAGMA user_version = 1955455255")
    conn.close()
    conn = store.connect()
    cols = {r[1] for r in conn.execute("PRAGMA table_info(engine_receipt)")}
    assert {"session_id", "envelope", "notified"} <= cols
    assert conn.execute("SELECT request_id FROM engine_receipt").fetchall() == [("old",)]
    assert conn.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
