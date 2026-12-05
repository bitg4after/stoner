"""#171 post-merge review (.brief/stoner-review-171-postmerge-20261206.md), both on the L4 path only (default off).

① A trial (6e074ae) receipt has no session_id/envelope. After the upgrade the migration restores them from verifiable
  evidence (request ID, stored receipt, message hash, fingerprint), so the unconfirmed A stays claimed and a new push
  sends only B. A row that cannot be verified pauses the contract path for the sessions it may belong to and tells the
  dispatcher once.
② The caller that took over the legacy fallback holds its messages until its push ends (the next route delivered, or
  recorded its own result). An overlapping push gets wait instead of minting the next request number (#1) for the
  same messages. A hold left by a dead process or past its lease is ignored.
"""
import json
import time

import pytest

from stoner import adapters, engine_contract as ec, mailbox, store
from tests.test_engine_contract_activation import QUEUE, _handoff, _turn_on, legacy_world
from tests.test_engine_contract_pr170 import _dispatcher, _notices


@pytest.fixture
def legacy(monkeypatch, tmp_path):
    yield from legacy_world(monkeypatch, tmp_path)


# ---------- ① trial receipts after the upgrade ----------

TRIAL_TABLE = """CREATE TABLE engine_receipt (
    adapter         TEXT NOT NULL,
    operation       TEXT NOT NULL,
    request_id      TEXT NOT NULL,
    receipt         TEXT NOT NULL,
    messages        TEXT NOT NULL DEFAULT '[]',
    fingerprint     TEXT,
    route           TEXT,
    reflected       INTEGER NOT NULL DEFAULT 0,
    fallback        INTEGER NOT NULL DEFAULT 0,
    updated_at      REAL NOT NULL,
    PRIMARY KEY (adapter, operation, request_id)
)"""  # 6e074ae store.py, verbatim


def _trial_reservation(conn, mid, *, rid=None, receipt_session=QUEUE):
    """What 6e074ae left when the queue call never returned: an in-flight reservation for [mid], no session column."""
    rid = rid or ec.push_request_id(QUEUE, [mid])
    env = ec.Envelope(contract=ec.CONTRACT, request_id=rid, operation="wake", session=QUEUE, ref={"messages": [mid]})
    pending = ec.Receipt(adapter="codex-queue", operation="wake", request_id=rid, session=receipt_session,
                         outcome="timeout", effect="unknown", error="in_flight", at=time.time())
    with conn:
        conn.execute("DROP TABLE engine_receipt")
        conn.execute(TRIAL_TABLE)
        conn.execute("INSERT INTO engine_receipt (adapter, operation, request_id, receipt, messages, fingerprint, "
                     "updated_at) VALUES ('codex-queue', 'wake', ?, ?, ?, ?, ?)",
                     (rid, json.dumps(pending.to_dict()), json.dumps([mid]), env.fingerprint(), time.time()))
        conn.execute("PRAGMA user_version = 1955455255")  # the trial's schema version
    return rid, env


def _upgrade(conn):
    conn.close()
    return store.connect()


def test_a_trial_reservation_keeps_its_message_after_the_upgrade(legacy):
    conn, calls, _, _ = legacy
    _turn_on(conn, "codex-queue")
    a = _handoff(conn, QUEUE)
    rid, env = _trial_reservation(conn, a)
    conn = _upgrade(conn)
    row = conn.execute("SELECT session_id, envelope FROM engine_receipt WHERE request_id = ?", (rid,)).fetchone()
    assert row[0] == QUEUE and json.loads(row[1]) == env.to_dict()

    b = _handoff(conn, QUEUE)
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert len(calls) == 1 and calls[0][0] == "/fixture/codex"
    stored = [json.loads(m) for (m,) in conn.execute("SELECT messages FROM engine_receipt ORDER BY updated_at")]
    assert stored == [[a], [b]]  # the new request carries only B
    assert conn.execute("SELECT message_id FROM delivery").fetchall() == [(b,)]


def test_a_restored_trial_reservation_closes_once_the_mailbox_records_it(legacy):
    conn, calls, _, _ = legacy
    _turn_on(conn, "codex-queue")
    a = _handoff(conn, QUEUE)
    _trial_reservation(conn, a)
    conn = _upgrade(conn)
    with conn:
        mailbox.mark_delivered(conn, [a], QUEUE, "hook", time.time())  # hook delivery reached the session
        adapters.push(conn, time.time(), herdr={})
    assert calls == []  # reconciled from the delivery row: nothing is sent again
    assert ec.DbLedger(conn).unresolved(QUEUE) == []


@pytest.mark.parametrize("broken", ["receipt_session", "request_id"])
def test_an_unverifiable_trial_row_holds_its_messages_and_tells_the_dispatcher_once(legacy, broken):
    conn, calls, _, _ = legacy
    _turn_on(conn, "codex-queue")
    _dispatcher(conn)
    a = _handoff(conn, QUEUE)
    if broken == "receipt_session":  # evidence disagrees: the receipt names another session
        _trial_reservation(conn, a, receipt_session="someone-else")
    else:  # the request ID is not a push ID, so its session cannot be checked against the receipt
        _trial_reservation(conn, a, rid="custom-request")
    conn = _upgrade(conn)
    assert conn.execute("SELECT session_id FROM engine_receipt").fetchall() == [(None,)]

    b = _handoff(conn, QUEUE)
    for _ in range(2):
        with conn:
            adapters.push(conn, time.time(), herdr={})
    assert [c[0] for c in calls] == ["/fixture/codex"]  # B goes ahead; A is never announced again
    assert conn.execute("SELECT message_id FROM delivery").fetchall() == [(b,)]
    assert len(_notices(conn)) == 1 and "cannot be verified" in _notices(conn)[0][0]
    assert a in ec.recover(conn, QUEUE, "codex", time.time())

    with conn:  # once A is delivered (hook), the hold lifts on its own
        mailbox.mark_delivered(conn, [a], QUEUE, "hook", time.time())
    assert ec.recover(conn, QUEUE, "codex", time.time()) == set()


def test_an_unverifiable_trial_row_for_another_session_does_not_pause_this_one(legacy):
    conn, calls, _, _ = legacy
    _turn_on(conn, "codex-queue")
    other = "22222222-0000-4000-8000-000000000002"
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender="user", to_type="session", to_value=other, body="x",
                           now=time.time())
    rid = ec.push_request_id(other, [mid])
    _trial_reservation(conn, mid, rid=rid, receipt_session="someone-else")
    conn = _upgrade(conn)
    _handoff(conn, QUEUE)
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert [c[0] for c in calls] == ["/fixture/codex"]


# ---------- ② the fallback stays claimed until its next route ends ----------

@pytest.mark.parametrize("second_queue", ["ok", "not_run"])
def test_an_overlapping_push_waits_while_another_caller_runs_the_fallback(legacy, monkeypatch, second_queue):
    conn, calls, outcome, surfaces = legacy
    _turn_on(conn, "codex-queue")
    surfaces["surface"] = "fixture-pane"
    mid = _handoff(conn, QUEUE)
    outcome["contract"] = "not_run"  # the first caller's queue fails before running → it takes the cmux fallback
    route = adapters.wake_route
    overlapped = []

    def interleave(*args, **kw):
        result = route(*args, **kw)
        if args[0] == QUEUE and kw.get("queue") is False:  # between the fallback claim and the cmux send
            monkeypatch.setattr(adapters, "wake_route", route)
            outcome["contract"] = {"/fixture/codex": second_queue, "/fixture/cmux": "ok"}
            with store.connect() as other:
                overlapped.extend(adapters.push(other, time.time(), herdr={}))
        return result

    monkeypatch.setattr(adapters, "wake_route", interleave)
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert [c[0] for c in calls] == ["/fixture/codex", "/fixture/cmux"]  # cmux once, no second queue call
    assert overlapped == [(QUEUE, "delivery unconfirmed → reconciled next round")]
    assert conn.execute("SELECT message_id, adapter FROM delivery").fetchall() == [(mid, "cmux-message")]
    assert conn.execute("SELECT COUNT(*) FROM engine_receipt").fetchone()[0] == 1  # no #1 request
    assert conn.execute("SELECT fallback, fallback_state FROM engine_receipt").fetchall() == [(1, "done")]


def test_a_failed_fallback_is_released_so_the_next_round_retries(legacy):
    conn, calls, outcome, surfaces = legacy
    _turn_on(conn, "codex-queue")
    surfaces["surface"] = "fixture-pane"
    _handoff(conn, QUEUE)
    outcome["contract"], outcome["ok"] = "not_run", False  # queue never ran, legacy cmux failed too
    with conn:
        adapters.push(conn, time.time(), herdr={})
    outcome["contract"] = "ok"
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert [c[0] for c in calls] == ["/fixture/codex", "/fixture/cmux", "/fixture/codex"]
    assert conn.execute("SELECT adapter FROM delivery").fetchall() == [("codex-queue",)]


@pytest.mark.parametrize("left", ["dead_process", "expired"])
def test_a_hold_left_behind_does_not_block(legacy, left):
    conn, calls, _, _ = legacy
    _turn_on(conn, "codex-queue")
    mid = _handoff(conn, QUEUE)
    rid = ec.push_request_id(QUEUE, [mid])
    env = ec.Envelope(contract=ec.CONTRACT, request_id=rid, operation="wake", session=QUEUE, ref={"messages": [mid]})
    none = ec.Receipt(adapter="codex-queue", operation="wake", request_id=rid, session=QUEUE,
                      outcome="retryable_failure", effect="none", error="disconnected", at=time.time())
    now = time.time()
    holder, until = ("2147483646:gone", now + 60) if left == "dead_process" else (ec.fallback_holder(), now - 1)
    ledger = ec.DbLedger(conn)
    assert ledger.claim_fallback(("codex-queue", "wake", rid), none, [mid], env.fingerprint(), holder=holder,
                                 until=until)
    assert ledger.held(QUEUE, now) == set()
    with conn:
        adapters.push(conn, now, herdr={})
    assert [c[0] for c in calls] == ["/fixture/codex"]  # the next attempt (#1) goes ahead
    assert conn.execute("SELECT request_id FROM engine_receipt WHERE fallback = 0").fetchall() == [(rid + "#1",)]


def test_a_live_hold_blocks_other_callers_but_not_its_holder(legacy):
    conn, _, _, _ = legacy
    mid = _handoff(conn, QUEUE)
    rid = ec.push_request_id(QUEUE, [mid])
    env = ec.Envelope(contract=ec.CONTRACT, request_id=rid, operation="wake", session=QUEUE, ref={"messages": [mid]})
    none = ec.Receipt(adapter="codex-queue", operation="wake", request_id=rid, session=QUEUE,
                      outcome="retryable_failure", effect="none", error="disconnected", at=time.time())
    me, now = ec.fallback_holder(), time.time()
    ledger = ec.DbLedger(conn)
    ledger.claim_fallback(("codex-queue", "wake", rid), none, [mid], env.fingerprint(), holder=me,
                          until=now + ec.FALLBACK_LEASE)
    assert ledger.held(QUEUE, now) == {mid} and ledger.held(QUEUE, now, me) == set()
    assert ec.recover(conn, QUEUE, "codex", now) == {mid}
    ec.finalize_fallback(conn, me)  # the push ended without starting a next route: void, the next round retries
    assert ledger.held(QUEUE, now) == set()
    assert conn.execute("SELECT fallback_state FROM engine_receipt").fetchall() == [("void",)]


def test_off_never_writes_a_hold(legacy):
    conn, calls, outcome, surfaces = legacy
    surfaces["surface"] = "fixture-pane"
    _handoff(conn, QUEUE)
    outcome["ok"] = False
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert conn.execute("SELECT COUNT(*) FROM engine_receipt").fetchone()[0] == 0
