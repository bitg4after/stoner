"""docs/design/l4.md "Known gaps (to close before activation)". L4 path only; default off is unchanged.

1. Hook delivery after the notice is built: once a legacy next route moved its hold to `sending` and fixed its
   notice, hook delivery (and the MCP launch claim) leaves those messages alone until the route reports. The notice
   then names exactly the messages that route delivers.
2. Process identity: a hold's owner carries its process start time next to the pid, so a reused pid does not keep a
   dead process's hold alive until its lease runs out. An owner written by an older build (pid only) is still read.
"""
import os
import time

import pytest

from stoner import adapters, engine_contract as ec, hook, proc, store
from tests.test_engine_contract_activation import QUEUE, _handoff, _turn_on, legacy_world
from tests.test_engine_contract_claims_r1 import _per_command


@pytest.fixture
def legacy(monkeypatch, tmp_path):
    yield from legacy_world(monkeypatch, tmp_path)


# ---------- 1. hook delivery while the next route is sending ----------

def test_hook_does_not_deliver_messages_the_sending_route_announced(legacy, monkeypatch):
    conn, calls, _, surfaces = legacy
    _turn_on(conn, "codex-queue")
    surfaces["surface"] = "fixture-pane"
    a, b = _handoff(conn, QUEUE), _handoff(conn, QUEUE)
    notices, hooked = [], []
    notice = adapters.pending_notice

    def record(c, sid, pending):
        notices.append(sorted(m.id for m in pending))
        return notice(c, sid, pending)

    def cmux_running():  # the hook fires while cmux is starting, after the notice was built
        with store.connect() as other:
            hooked.append(hook._deliver_mail(other, QUEUE, time.time()))
        return "ok"

    monkeypatch.setattr(adapters, "pending_notice", record)
    _per_command(monkeypatch, calls, {"/fixture/codex": "not_run", "/fixture/cmux": cmux_running})
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert hooked == [None]  # nothing left for the hook: both are being announced by cmux
    assert notices[-1] == sorted([a, b])
    assert sorted(conn.execute("SELECT message_id, adapter FROM delivery").fetchall()) == sorted(
        [(a, "cmux-message"), (b, "cmux-message")])


def test_hook_still_delivers_other_mail_while_a_route_is_sending(legacy, monkeypatch):
    conn, calls, _, surfaces = legacy
    _turn_on(conn, "codex-queue")
    surfaces["surface"] = "fixture-pane"
    a = _handoff(conn, QUEUE)
    later = []

    def cmux_running():
        with store.connect() as other:
            later.append(_handoff(other, QUEUE))  # new mail after the notice was fixed
            later.append(hook._deliver_mail(other, QUEUE, time.time()))
        return "ok"

    _per_command(monkeypatch, calls, {"/fixture/codex": "not_run", "/fixture/cmux": cmux_running})
    with conn:
        adapters.push(conn, time.time(), herdr={})
    c, rendered = later
    assert rendered and c in rendered and a not in rendered
    assert sorted(conn.execute("SELECT message_id, adapter FROM delivery").fetchall()) == sorted(
        [(a, "cmux-message"), (c, "hook-inject")])


def test_hook_delivers_once_the_sending_route_lost_its_reply(legacy, monkeypatch):
    """A lost reply leaves the hold `unknown`; as before, a hook delivery is what closes it."""
    conn, calls, _, surfaces = legacy
    _turn_on(conn, "codex-queue")
    surfaces["surface"] = "fixture-pane"
    a = _handoff(conn, QUEUE)
    _per_command(monkeypatch, calls, {"/fixture/codex": "not_run", "/fixture/cmux": "unknown"})
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert conn.execute("SELECT fallback_state FROM engine_receipt WHERE fallback = 1").fetchall() == [("unknown",)]
    assert a in hook._deliver_mail(conn, QUEUE, time.time())


def test_off_hook_delivery_is_unchanged(legacy):
    conn, _, _, _ = legacy
    a = _handoff(conn, QUEUE)
    assert a in hook._deliver_mail(conn, QUEUE, time.time())
    assert conn.execute("SELECT message_id, adapter FROM delivery").fetchall() == [(a, "hook-inject")]
    assert conn.execute("SELECT COUNT(*) FROM engine_receipt").fetchone() == (0,)


# ---------- 2. process identity ----------

def _claim(conn, holder, *, until):
    mid = _handoff(conn, QUEUE)
    rid = ec.push_request_id(QUEUE, [mid])
    env = ec.Envelope(contract=ec.CONTRACT, request_id=rid, operation="wake", session=QUEUE, ref={"messages": [mid]})
    none = ec.Receipt(adapter="codex-queue", operation="wake", request_id=rid, session=QUEUE,
                      outcome="retryable_failure", effect="none", error="disconnected", at=time.time())
    ledger = ec.DbLedger(conn)
    assert ledger.claim_fallback(("codex-queue", "wake", rid), none, [mid], env.fingerprint(), holder=holder,
                                 until=until)
    return ledger, mid


def test_the_holder_names_this_process_with_its_start_time():
    pid, _, _ = ec.fallback_holder().partition(":")
    assert pid == f"{os.getpid()}@{proc.start_id(os.getpid())}"
    assert ec._holder_alive(ec.fallback_holder())


def test_a_reused_pid_does_not_keep_a_dead_claimed_hold(legacy):
    conn, _, _, _ = legacy
    now = time.time()
    reused = f"{os.getpid()}@{proc.start_id(os.getpid())}0:gone"  # same pid, another process start
    ledger, _ = _claim(conn, reused, until=now + ec.FALLBACK_LEASE)
    assert ledger.held(QUEUE, now) == set()
    assert conn.execute("SELECT fallback_state FROM engine_receipt").fetchall() == [("void",)]


def test_a_reused_pid_does_not_keep_a_dead_sending_hold(legacy):
    conn, _, _, _ = legacy
    now = time.time()
    reused = f"{os.getpid()}@{proc.start_id(os.getpid())}0:gone"
    ledger, mid = _claim(conn, reused, until=now + ec.FALLBACK_LEASE)
    assert ledger.begin_next(reused, QUEUE, now=now) == ([mid], None)
    assert ledger.held(QUEUE, now) == {mid}  # still held, but recorded as unconfirmed at once
    assert conn.execute("SELECT fallback_state FROM engine_receipt").fetchall() == [("unknown",)]


def test_a_live_holder_keeps_its_hold(legacy):
    conn, _, _, _ = legacy
    now = time.time()
    ledger, mid = _claim(conn, ec.fallback_holder(), until=now + ec.FALLBACK_LEASE)
    assert ledger.held(QUEUE, now) == {mid}
    assert conn.execute("SELECT fallback_state FROM engine_receipt").fetchall() == [("claimed",)]


def test_an_owner_from_an_older_build_is_read_by_pid(legacy):
    conn, _, _, _ = legacy
    now = time.time()
    ledger, mid = _claim(conn, f"{os.getpid()}:older", until=now + ec.FALLBACK_LEASE)
    assert ledger.held(QUEUE, now) == {mid}
    assert not ec._holder_alive("2147483646:older")


def test_unknown_start_time_falls_back_to_the_pid(monkeypatch):
    monkeypatch.setattr(proc, "start_id", lambda pid: None)
    assert ec.fallback_holder().partition(":")[0] == str(os.getpid())
    assert ec._holder_alive(f"{os.getpid()}@123:x")  # cannot tell → trust the pid, as before
