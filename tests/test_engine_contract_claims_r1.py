"""PR #173 review round 1 (.brief/stoner-review-173-20261206.md). Default off is unchanged; all of this is the L4 path.

1. A holder whose lease ran out can no longer send: a successor voids the hold in the ledger first, and the old
   holder must move its hold to `sending` (compare-and-set on its own token) right before the next route runs.
2. A next route that may have run is recorded. Accepted-but-unrecorded (lost reply, exception, process died while
   `sending`) stays unconfirmed: the messages are never sent again by any route, and the dispatcher is told once.
   Only a next route that certainly never started releases the messages for a retry.
3. A trial row whose receipt text cannot be read still holds its readable message IDs, and prune never raises on it.
4. Conflicting evidence about a trial row's session no longer pauses other mail: only the row's own messages are held
   (they are never re-sent), and other mail to every candidate goes ahead.
"""
import json
import time

import pytest

from stoner import adapters, engine_contract as ec, mailbox, store
from tests.test_engine_contract_activation import QUEUE, _handoff, _turn_on, legacy_world
from tests.test_engine_contract_claims import _trial_reservation, _upgrade
from tests.test_engine_contract_pr170 import _dispatcher, _notices


@pytest.fixture
def legacy(monkeypatch, tmp_path):
    yield from legacy_world(monkeypatch, tmp_path)


def _per_command(monkeypatch, calls, verdicts):
    """run_outcome by command: verdicts maps '/fixture/codex' · '/fixture/cmux' · 'herdr' to ok · not_run · unknown,
    or to a callable returning one (it may raise)."""
    def run_outcome(argv, **kw):
        calls.append(argv)
        v = verdicts[argv[0]]
        return v() if callable(v) else v
    monkeypatch.setattr(adapters, "run_outcome", run_outcome)


def _sends(calls, exe):
    return sum(1 for c in calls if c[0] == exe)


# ---------- 1. an expired holder cannot send after a successor took over ----------

def test_a_holder_past_its_lease_does_not_send_after_a_successor_took_over(legacy, monkeypatch):
    conn, calls, _, surfaces = legacy
    _turn_on(conn, "codex-queue")
    surfaces["surface"] = "fixture-pane"
    mid = _handoff(conn, QUEUE)
    _per_command(monkeypatch, calls, {"/fixture/codex": "not_run", "/fixture/cmux": "ok"})
    route = adapters.wake_route
    start = time.time()

    def interleave(*args, **kw):  # the first holder stalls (sleep, clock jump) past its lease before cmux
        result = route(*args, **kw)
        if args[0] == QUEUE and kw.get("queue") is False:
            monkeypatch.setattr(adapters, "wake_route", route)
            with store.connect() as other:
                adapters.push(other, start + ec.FALLBACK_LEASE + 1, herdr={})
        return result

    monkeypatch.setattr(adapters, "wake_route", interleave)
    with conn:
        results = adapters.push(conn, start, herdr={})
    assert _sends(calls, "/fixture/cmux") == 1  # the successor's; the stale holder stood down
    assert results == [(QUEUE, "delivery unconfirmed → reconciled next round")]
    assert conn.execute("SELECT message_id, adapter FROM delivery").fetchall() == [(mid, "cmux-message")]


# ---------- 2. a next route that may have run stays unconfirmed ----------

@pytest.mark.parametrize("cmux", ["unknown", "raises"])
def test_a_next_route_that_may_have_run_is_never_sent_again(legacy, monkeypatch, cmux):
    conn, calls, _, surfaces = legacy
    _turn_on(conn, "codex-queue")
    _dispatcher(conn)
    surfaces["surface"] = "fixture-pane"
    mid = _handoff(conn, QUEUE)

    def accepted_then_lost():
        raise RuntimeError("cmux accepted, then the reply was lost")

    _per_command(monkeypatch, calls, {"/fixture/codex": "not_run",
                                      "/fixture/cmux": "unknown" if cmux == "unknown" else accepted_then_lost})
    with conn:
        if cmux == "raises":
            with pytest.raises(RuntimeError):
                adapters.push(conn, time.time(), herdr={})
        else:
            adapters.push(conn, time.time(), herdr={})
    _per_command(monkeypatch, calls, {"/fixture/codex": "ok", "/fixture/cmux": "ok", "herdr": "ok"})
    for _ in range(2):
        with conn:
            adapters.push(conn, time.time() + 2 * ec.FALLBACK_LEASE, herdr={})
    assert _sends(calls, "/fixture/codex") == 1 and _sends(calls, "/fixture/cmux") == 1
    assert len(_notices(conn)) == 1
    with conn:  # the hook delivered it: the hold closes and nothing more is sent
        mailbox.mark_delivered(conn, [mid], QUEUE, "hook", time.time())
    assert ec.DbLedger(conn).held(QUEUE, time.time()) == set()


def test_a_process_that_died_while_sending_leaves_the_message_unconfirmed(legacy, monkeypatch):
    conn, calls, _, _ = legacy
    _turn_on(conn, "codex-queue")
    _dispatcher(conn)
    mid = _handoff(conn, QUEUE)
    rid = ec.push_request_id(QUEUE, [mid])
    env = ec.Envelope(contract=ec.CONTRACT, request_id=rid, operation="wake", session=QUEUE, ref={"messages": [mid]})
    none = ec.Receipt(adapter="codex-queue", operation="wake", request_id=rid, session=QUEUE,
                      outcome="retryable_failure", effect="none", error="disconnected", at=time.time())
    dead = "2147483646:gone"  # the worker that took the fallback and started cmux, then died
    ledger = ec.DbLedger(conn)
    ledger.claim_fallback(("codex-queue", "wake", rid), none, [mid], env.fingerprint(), holder=dead,
                          until=time.time() + ec.FALLBACK_LEASE)
    assert ec.begin_next(conn, dead, QUEUE)
    _per_command(monkeypatch, calls, {"/fixture/codex": "ok", "/fixture/cmux": "ok"})
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert calls == [] and len(_notices(conn)) == 1


def test_a_next_route_that_never_started_releases_the_messages(legacy, monkeypatch):
    conn, calls, _, surfaces = legacy
    _turn_on(conn, "codex-queue")
    surfaces["surface"] = "fixture-pane"
    _handoff(conn, QUEUE)
    _per_command(monkeypatch, calls, {"/fixture/codex": "not_run", "/fixture/cmux": "not_run",
                                      "herdr": "not_run"})
    herdr = {QUEUE: {"pane_id": "p1", "agent_status": "idle"}}
    with conn:
        adapters.push(conn, time.time(), herdr=herdr)
    assert [c[0] for c in calls] == ["/fixture/codex", "/fixture/cmux", "herdr"]  # the chain goes on
    _per_command(monkeypatch, calls, {"/fixture/codex": "ok"})
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert [c[0] for c in calls][-1] == "/fixture/codex"
    assert conn.execute("SELECT adapter FROM delivery").fetchall() == [("codex-queue",)]


# ---------- 3. an unreadable trial receipt still holds its message IDs ----------

def test_an_unreadable_trial_receipt_still_holds_its_messages(legacy):
    conn, calls, _, _ = legacy
    _turn_on(conn, "codex-queue")
    _dispatcher(conn)
    a = _handoff(conn, QUEUE)
    rid, _ = _trial_reservation(conn, a)
    with conn:
        conn.execute("UPDATE engine_receipt SET receipt = ? WHERE request_id = ?", (json.dumps({"adapter": "x"}), rid))
    conn = _upgrade(conn)
    b = _handoff(conn, QUEUE)
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert [json.loads(m) for (m,) in conn.execute("SELECT messages FROM engine_receipt WHERE request_id != ?",
                                                   (rid,))] == [[b]]
    assert len(_notices(conn)) == 1


def test_prune_survives_an_unreadable_receipt_with_everything_off(legacy, monkeypatch):
    conn, calls, _, _ = legacy
    a = _handoff(conn, QUEUE)
    rid, _ = _trial_reservation(conn, a)
    with conn:
        conn.execute("UPDATE engine_receipt SET receipt = ?, updated_at = 0 WHERE request_id = ?",
                     (json.dumps({"adapter": "x"}), rid))
    conn = _upgrade(conn)
    monkeypatch.setattr(ec, "_pruned_at", {})
    with conn:
        adapters.push(conn, time.time(), herdr={})  # must not raise
    assert conn.execute("SELECT COUNT(*) FROM engine_receipt").fetchone()[0] == 1  # kept: it may still be open


# ---------- 4. conflicting candidates hold only the row's own messages ----------

def test_conflicting_candidates_do_not_pause_other_mail(legacy):
    conn, calls, _, _ = legacy
    _turn_on(conn, "codex-queue")
    p = "33333333-0000-4000-8000-000000000003"
    with conn:
        a = mailbox.send(conn, kind="handoff", sender="user", to_type="session", to_value=p, body="x",
                         now=time.time())
    _trial_reservation(conn, a, rid=ec.push_request_id(p, [a]), receipt_session=QUEUE)  # receipt says QUEUE
    conn = _upgrade(conn)
    b = _handoff(conn, QUEUE)  # the other candidate's own mail
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert [c[0] for c in calls] == ["/fixture/codex"]
    assert conn.execute("SELECT message_id FROM delivery").fetchall() == [(b,)]
    assert a in ec.recover(conn, p, "codex", time.time())  # A stays held for its recipient until delivered
    with conn:
        mailbox.mark_delivered(conn, [a], p, "hook", time.time())
    assert ec.recover(conn, p, "codex", time.time()) == set()
