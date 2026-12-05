"""PR #170 review round 3 ① (.brief/stoner-review-170-r3-20261205.md): the legacy fallback after a contract
transport carries only the messages that request certified as not sent (effect=none), never the caller's full list."""
import time

import pytest

from stoner import adapters, engine_contract as ec, mailbox, store
from tests.test_engine_contract_activation import QUEUE, _handoff, _turn_on, legacy_world


@pytest.fixture
def legacy(monkeypatch, tmp_path):
    yield from legacy_world(monkeypatch, tmp_path)


@pytest.mark.parametrize("prior", ["ok", "unknown"])
def test_the_cmux_fallback_after_a_failed_queue_carries_only_the_unsent_messages(legacy, monkeypatch, prior):
    conn, calls, outcome, surfaces = legacy
    _turn_on(conn, "codex-queue")
    surfaces["surface"] = "fixture-pane"
    a = _handoff(conn, QUEUE)
    stale = mailbox.pending_for(conn, QUEUE, time.time())  # another push read only A
    b = _handoff(conn, QUEUE)
    notices = []
    notice = adapters.pending_notice

    def record(c, sid, pending):
        notices.append(tuple(m.id for m in pending))
        return notice(c, sid, pending)

    monkeypatch.setattr(adapters, "pending_notice", record)
    route = adapters.wake_route

    def interleave(*args, **kw):  # after this push read A+B, the other push queues A (accepted, or reply lost)
        monkeypatch.setattr(adapters, "wake_route", route)
        outcome["contract"] = prior
        with store.connect() as other:
            ec.deliver(other, "codex-queue", QUEUE, "codex", stale, time.time(),
                       lambda text: adapters.codex_queue_outcome(QUEUE, text))
        # this push's queue for B fails before running; the cmux next route (recorded under the hold) succeeds
        outcome["contract"] = {"/fixture/codex": "not_run", "/fixture/cmux": "ok"}
        return route(*args, **kw)

    monkeypatch.setattr(adapters, "wake_route", interleave)
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert notices == [(a,), (b,), (b,)]  # other queue · this queue · cmux fallback
    assert [c[0] for c in calls] == ["/fixture/codex", "/fixture/codex", "/fixture/cmux"]
    cmux = conn.execute("SELECT message_id FROM delivery WHERE adapter = 'cmux-message'").fetchall()
    assert cmux == [(b,)]
