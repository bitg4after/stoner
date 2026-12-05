"""M2c upgrade path: S9 requests made before the operation projection existed (temporary store only)."""
import time

from stoner import approval, store
from tests.test_approval_read_model import NOW, WORKER, rerun_migration, transitions


def test_upgrade_imports_existing_s9_rows_without_counting_them_as_missed(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: NOW)
    conn = store.connect()
    with conn:
        conn.execute("INSERT INTO operation_request (id, kind, requester, canonical_subject, destination, "
                     "payload_digest, created_at, expires_at, state) "
                     "VALUES ('old', 'attachment', ?, '/r', 'telegram:x', 'ab', ?, ?, 'presented')",
                     (WORKER, NOW - 30, NOW + 570))
    assert not approval.comparison(conn, NOW)["operation"]["ready"]  # a pre-M2c ledger has no operation rows
    conn.close()
    conn = rerun_migration(store.connect())
    try:
        rows = [r for r in approval.items(conn) if r["source_kind"] == "operation"]
        assert [(r["source_id"], r["state"], r["expires_at"]) for r in rows] == [("old", "presented", NOW + 570)]
        assert approval.comparison(conn, NOW)["operation"] == {
            "source_count": 1, "ledger_count": 1, "state_mismatches": 0, "missing_in_ledger": 0,
            "missing_in_source": 0, "missing_event_rate": 0.0, "measured": True, "ready": True,
            "window_days": 7}
        assert approval.caught_by_sync(conn) == [] and len(transitions(conn)) == 1
    finally:
        conn.close()


def test_switch_refusal_leaves_the_mode_and_the_ledger_alone(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: NOW)
    conn = store.connect()
    try:
        with conn:
            conn.execute("INSERT INTO operation_request (id, kind, requester, canonical_subject, destination, "
                         "payload_digest, created_at, expires_at, state) "
                         "VALUES ('new', 'launch', ?, '/w', 'new:claude', 'cd', ?, ?, 'requested')",
                         (WORKER, NOW - 30, NOW + 570))
            ok, report = approval.switch(conn, "operation", "ledger", NOW)
        assert not ok and report["missing_in_ledger"] == 1
        assert approval.mode(conn, "operation") == "legacy" and approval.items(conn) == []
        with conn:
            assert approval.switch(conn, "operation", "legacy", NOW)[0]  # going back is never gated
    finally:
        conn.close()
