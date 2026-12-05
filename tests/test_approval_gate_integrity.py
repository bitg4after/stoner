"""M2c cutover gate integrity (#139 review): the missing-event rate must be real for every source it gates.

All writes use temporary stores and fake channels (conftest isolation plus the userrun/S9 fixtures).
"""
import time

import pytest

from stoner import approval, store, userrun
from tests.test_approval_read_model import NOW, WORKER, add_run, rerun_migration
from tests import test_operation_request as s9
from tests.test_operation_request import env as operation_env  # noqa: F401 (isolated S9 fixture)
from tests.test_userrun import T0, env, quiet, register, script  # noqa: F401


def caught(conn, kind):
    return [(c["source_id"], c["state"]) for c in approval.caught_by_sync(conn) if c["source_kind"] == kind]


def test_a_later_import_counts_writes_it_fills_into_a_seeded_ledger_as_missed(monkeypatch):
    """Review 1: a schema change reruns the import. For a source already in the ledger, whatever it fills in is a
    write the dual-write missed and must keep the gate closed, not reopen it as a clean 'import'."""
    monkeypatch.setattr(time, "time", lambda: NOW)
    conn = store.connect()
    with conn:
        store.insert_session(conn, WORKER, "claude", None, [], "/tmp", None, NOW - 500)
        add_run(conn, "seen", "requested")
        approval.follow(conn, "run", ["seen"], NOW)
        conn.execute("UPDATE user_run SET state = 'announced', announced_at = ? WHERE id = 'seen'", (NOW - 90,))
    assert not approval.comparison(conn, NOW)["run"]["ready"]
    conn.close()
    conn = rerun_migration(store.connect())
    try:
        assert caught(conn, "run") == [("seen", "presented")]
        report = approval.comparison(conn, NOW)["run"]
        assert report["state_mismatches"] == 0 and report["missing_event_rate"] == pytest.approx(1 / 2)
        assert not report["ready"]
        with conn:
            assert approval.switch(conn, "run", "ledger", NOW)[0] is False
    finally:
        conn.close()


def test_run_listen_pass_catches_a_missed_run_write(env):  # noqa: F811
    """Review 2: without a catch-up a missed run write never shows in the rate."""
    rid = register(env, script(env))
    with env.conn:
        env.conn.execute("UPDATE user_run SET state = 'canceled', finished_at = ? WHERE id = ?", (T0, rid))
    userrun.flush(env.conn, env.ch, T0 + 1, log=quiet)
    assert caught(env.conn, "run") == [(rid, "revoked")]
    assert approval.comparison(env.conn, T0 + 1)["run"]["missing_event_rate"] > 0


def test_operation_listen_pass_catches_a_missed_s9_write(operation_env, monkeypatch):  # noqa: F811
    e = operation_env
    s9.refuse_attach(e, monkeypatch)
    source = s9.only(e)
    with e.conn:
        e.conn.execute("UPDATE operation_request SET state = 'revoked' WHERE id = ?", (source["id"],))
    s9.cycle(e, source["created_at"] + 1)
    assert caught(e.conn, "operation") == [(source["id"], "revoked")]
    assert approval.comparison(e.conn, source["created_at"] + 1)["operation"]["missing_event_rate"] > 0


def test_reconcile_expires_orphaned_codex_items_after_a_grace(monkeypatch):
    """A producer killed before close() leaves a presented codex item. Listen closes it as a visible catch-up, but
    only after a grace period so it never races the live producer's own expiry event."""
    monkeypatch.setattr(time, "time", lambda: NOW)
    conn = store.connect()
    try:
        with conn:
            for sid, expires in (("orphan", NOW - approval.CODEX_GRACE - 1), ("live", NOW - 1)):
                approval.record(conn, {"source_kind": "codex", "source_id": sid, "state": "presented",
                                       "event_id": f"{sid}#offer", "created_at": NOW - 900, "expires_at": expires,
                                       "subject": "Bash", "at": NOW - 900})
            approval.reconcile(conn, NOW)
        states = {i["source_id"]: i["state"] for i in approval.items(conn)}
        assert states == {"orphan": "expired", "live": "presented"}
        assert caught(conn, "codex") == [("orphan", "expired")]
    finally:
        conn.close()


def test_a_source_without_a_catch_up_is_not_measured_and_cannot_switch(monkeypatch):
    """A rate that cannot rise is not evidence: such a source reports 'not measured' and the switch is refused."""
    monkeypatch.setattr(time, "time", lambda: NOW)
    monkeypatch.setattr(approval, "CATCH_UP_KINDS", tuple(k for k in approval.CATCH_UP_KINDS if k != "run"))
    conn = store.connect()
    try:
        with conn:
            store.insert_session(conn, WORKER, "claude", None, [], "/tmp", None, NOW - 500)
            add_run(conn, "clean", "announced")
            approval.follow(conn, "run", ["clean"], NOW)
            ok, report = approval.switch(conn, "run", "ledger", NOW)
        assert not ok
        assert (report["measured"], report["missing_event_rate"], report["ready"]) == (False, None, False)
        assert approval.mode(conn, "run") == "legacy"
        assert approval.comparison(conn, NOW)["remote"]["measured"] is True
    finally:
        conn.close()


def test_every_gated_source_has_a_catch_up():
    assert set(approval.CATCH_UP_KINDS) == set(approval.KINDS)
