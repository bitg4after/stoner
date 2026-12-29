"""PR #173 review round 2 (.brief/stoner-review-173-r2-20261206.md). L4 path only; default off is unchanged.

1. A hold left by the previous build (63b1788: owner and lease, no state) is kept as unconfirmed after the upgrade:
   that build never recorded whether the next route had started.
2. The original owner's final result wins: if another caller marked its `sending` hold `unknown` (lease ran out while
   the command was still running) and the owner then reports `not_run`, the messages are released and the chain goes on.
3. An unknown hold that could not notify (no dispatcher yet) notifies once a dispatcher exists.
4. The legacy next route's notice is built from the messages still live in the transaction that moves the hold to
   `sending`, so a message delivered by hook in the meantime is not announced again.
"""
import time

import pytest

from stoner import adapters, engine_contract as ec, mailbox, store
from tests.test_engine_contract_activation import QUEUE, _handoff, _turn_on, legacy_world
from tests.test_engine_contract_claims import _upgrade
from tests.test_engine_contract_claims_r1 import _per_command, _sends
from tests.test_engine_contract_pr170 import _dispatcher, _notices


@pytest.fixture
def legacy(monkeypatch, tmp_path):
    yield from legacy_world(monkeypatch, tmp_path)


def _claim(conn, mid, holder, until):
    rid = ec.push_request_id(QUEUE, [mid])
    env = ec.Envelope(contract=ec.CONTRACT, request_id=rid, operation="wake", session=QUEUE, ref={"messages": [mid]})
    none = ec.Receipt(adapter="codex-queue", operation="wake", request_id=rid, session=QUEUE,
                      outcome="retryable_failure", effect="none", error="disconnected", at=time.time())
    ec.DbLedger(conn).claim_fallback(("codex-queue", "wake", rid), none, [mid], env.fingerprint(), holder=holder,
                                     until=until)
    return rid


# ---------- 1. a hold from the previous build stays unconfirmed ----------

def test_a_hold_left_by_the_previous_build_stays_unconfirmed_after_the_upgrade(legacy, monkeypatch):
    conn, calls, _, _ = legacy
    _turn_on(conn, "codex-queue")
    _dispatcher(conn)
    mid = _handoff(conn, QUEUE)
    _claim(conn, mid, "2147483646:gone", time.time() + 60)  # the 63b1788 worker died after cmux accepted
    with conn:
        conn.execute("ALTER TABLE engine_receipt DROP COLUMN fallback_state")  # 63b1788 had no state column
        conn.execute("PRAGMA user_version = 1254981924")  # 63b1788's schema version
    conn = _upgrade(conn)
    assert conn.execute("SELECT fallback_state FROM engine_receipt").fetchall() == [("unknown",)]
    _per_command(monkeypatch, calls, {"/fixture/codex": "ok", "/fixture/cmux": "ok"})
    for _ in range(2):
        with conn:
            adapters.push(conn, time.time(), herdr={})
    assert calls == [] and len(_notices(conn)) == 1


def test_a_released_hold_from_the_previous_build_is_not_held(legacy):
    conn, _, _, _ = legacy
    mid = _handoff(conn, QUEUE)
    rid = _claim(conn, mid, "2147483646:gone", time.time() + 60)
    with conn:  # 63b1788 cleared owner and lease when the push ended
        conn.execute("UPDATE engine_receipt SET fallback_owner = NULL, fallback_until = NULL WHERE request_id = ?",
                     (rid,))
        conn.execute("ALTER TABLE engine_receipt DROP COLUMN fallback_state")
        conn.execute("PRAGMA user_version = 1254981924")
    conn = _upgrade(conn)
    assert conn.execute("SELECT fallback_state FROM engine_receipt").fetchall() == [(None,)]
    assert ec.DbLedger(conn).held(QUEUE, time.time()) == set()


@pytest.mark.parametrize("owner", ["2147483646:gone", None])
def test_a_stateless_hold_written_after_the_migration_is_unconfirmed_at_recovery(legacy, monkeypatch, owner):
    """r3: the migration runs only when the schema number changes. A row 0f2ed44 left with no state (same schema
    number) or one a still-running 63b1788 worker wrote after the upgrade keeps state NULL; recovery treats an owned
    one as unconfirmed. A released one (no owner) retries normally."""
    conn, calls, _, _ = legacy
    _turn_on(conn, "codex-queue")
    _dispatcher(conn)
    mid = _handoff(conn, QUEUE)
    rid = _claim(conn, mid, "2147483646:gone", time.time() + 60)
    with conn:
        conn.execute("UPDATE engine_receipt SET fallback_state = NULL, fallback_owner = ? WHERE request_id = ?",
                     (owner, rid))
    _per_command(monkeypatch, calls, {"/fixture/codex": "ok", "/fixture/cmux": "ok"})
    for _ in range(2):
        with conn:
            adapters.push(conn, time.time(), herdr={})
    if owner:
        assert calls == [] and len(_notices(conn)) == 1
    else:
        assert [c[0] for c in calls] == ["/fixture/codex"] and _notices(conn) == []


# ---------- 2. the owner's final result wins ----------

def test_the_owners_not_run_releases_a_hold_another_caller_marked_unknown(legacy, monkeypatch):
    conn, calls, _, surfaces = legacy
    _turn_on(conn, "codex-queue")
    surfaces["surface"] = "fixture-pane"
    mid = _handoff(conn, QUEUE)
    start = time.time()

    def cmux_slow_then_not_run():  # meanwhile another connection recovers past the lease
        with store.connect() as other:
            ec.recover(other, QUEUE, "codex", start + ec.FALLBACK_LEASE + 1)
        assert other is not None
        return "not_run"

    _per_command(monkeypatch, calls, {"/fixture/codex": "not_run", "/fixture/cmux": cmux_slow_then_not_run})
    adapters.push(conn, start, herdr={})
    assert [c[0] for c in calls] == ["/fixture/codex", "/fixture/cmux"]
    assert not ec.DbLedger(conn).held(QUEUE, start + ec.FALLBACK_LEASE + 2)
    _per_command(monkeypatch, calls, {"/fixture/codex": "ok", "/fixture/cmux": "ok"})
    adapters.push(conn, start + ec.FALLBACK_LEASE + 2, herdr={})
    assert conn.execute("SELECT message_id, adapter FROM delivery").fetchall() == [(mid, "codex-queue")]


# ---------- 3. an unknown hold notifies once a dispatcher exists ----------

def test_an_unknown_hold_notifies_once_a_dispatcher_exists(legacy, monkeypatch):
    conn, calls, _, surfaces = legacy
    _turn_on(conn, "codex-queue")
    surfaces["surface"] = "fixture-pane"
    _handoff(conn, QUEUE)
    _per_command(monkeypatch, calls, {"/fixture/codex": "not_run", "/fixture/cmux": "unknown"})
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert conn.execute("SELECT fallback_state, notified FROM engine_receipt").fetchall() == [("unknown", 0)]
    _dispatcher(conn)
    for _ in range(3):
        ec.recover(conn, QUEUE, "codex", time.time())
    assert len(_notices(conn)) == 1
    assert _sends(calls, "/fixture/cmux") == 1


# ---------- 4. the notice covers only the messages still live when sending starts ----------

def test_a_message_delivered_by_hook_before_the_next_route_is_not_announced_again(legacy, monkeypatch):
    conn, calls, _, surfaces = legacy
    _turn_on(conn, "codex-queue")
    surfaces["surface"] = "fixture-pane"
    a, b = _handoff(conn, QUEUE), _handoff(conn, QUEUE)
    _per_command(monkeypatch, calls, {"/fixture/codex": "not_run", "/fixture/cmux": "ok"})
    route = adapters.wake_route
    notice = adapters.pending_notice
    scopes = []

    def interleave(*args, **kw):
        result = route(*args, **kw)
        if args[0] == QUEUE and kw.get("queue") is False:  # hook delivers A right before the cmux fallback
            monkeypatch.setattr(adapters, "wake_route", route)
            with store.connect() as other:
                mailbox.mark_delivered(other, [a], QUEUE, "hook", time.time())
        return result

    def record(c, sid, pending):
        scopes.append(sorted(m.id for m in pending))
        return notice(c, sid, pending)

    monkeypatch.setattr(adapters, "wake_route", interleave)
    monkeypatch.setattr(adapters, "pending_notice", record)
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert scopes[-1] == [b]  # the cmux notice
    assert sorted(conn.execute("SELECT message_id, adapter FROM delivery").fetchall()) == sorted(
        [(a, "hook"), (b, "cmux-message")])
