"""PR #154 third review: upgrading a ledger written by main (before spawned_work.launch_expires_at existed).

Launches recorded by the old code have no launch expiry on their spawned_work row. The upgrade copies the expiry of
a still-present Codex reservation (codex_launch) onto the row, inside the migration transaction, so purging that
reservation later does not revive a failed launch. A launch whose reservation was already purged before the upgrade
cannot be told apart by engine: any launch still without a SessionStart once the reservation TTL has passed since it
was spawned (spawned_at + CODEX_LAUNCH_TTL) counts as failed — a Claude worker reaches SessionStart within seconds.
"""
from contextlib import closing

import pytest

from stoner import mailbox, store
from tests.test_assignment_lease_cli import NOW, OTHER, conn, handoff  # noqa: F401
from tests.test_assignment_parallel_handoff import task_of
from tests.test_assignment_reassign_review import launch, owned


def as_written_by_main(conn) -> None:  # noqa: F811
    """Return the ledger to the shape main (b7fac24) leaves: no launch_expires_at column, an older schema stamp."""
    with conn:
        conn.execute("ALTER TABLE spawned_work DROP COLUMN launch_expires_at")
        conn.execute("PRAGMA user_version = 1")


def upgraded() -> None:
    with closing(store.connect()) as fresh:  # the next process to open the ledger migrates it
        assert fresh.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION


def test_upgrade_carries_the_reservation_expiry_onto_the_launch_record(conn, monkeypatch, tmp_path):  # noqa: F811
    src, mid = launch(conn, monkeypatch, tmp_path, "codex")
    sid = task_of(conn, mid).owner
    reserved, = conn.execute("SELECT expires_at FROM codex_launch WHERE launch_id = ?", (sid,)).fetchone()
    as_written_by_main(conn)
    upgraded()
    assert conn.execute("SELECT launch_expires_at FROM spawned_work WHERE session_id = ?", (sid,)).fetchone() == (
        reserved,)
    later = reserved + 1
    with conn:  # the next Codex launch purges the expired reservation
        store.reserve_codex_launch(conn, "unrelated-launch", str(tmp_path), later)
    other = handoff(conn, src, to=OTHER, now=later)
    assert task_of(conn, mid) is None and owned(conn, other) == [(OTHER, other)]


@pytest.mark.parametrize("engine", ["codex", "claude"])
def test_launch_without_expiry_fails_once_the_launch_window_passed(conn, monkeypatch, tmp_path, engine):  # noqa: F811
    src, mid = launch(conn, monkeypatch, tmp_path, engine)
    as_written_by_main(conn)
    with conn:  # the reservation was already purged before the upgrade: no expiry to carry over
        conn.execute("DELETE FROM codex_launch")
    upgraded()
    within = handoff(conn, src, to=OTHER, now=NOW + store.CODEX_LAUNCH_TTL - 1)
    assert task_of(conn, mid) is not None and task_of(conn, within).owner == OTHER  # still launching: kept
    after = handoff(conn, src, to=OTHER, now=NOW + store.CODEX_LAUNCH_TTL + 1)
    assert task_of(conn, mid) is None and owned(conn, after) == [(OTHER, after)]


def test_reassign_reads_lineage_before_the_first_write(conn, monkeypatch, tmp_path):  # noqa: F811
    """A send that writes before the message (a new tag, a Codex reservation) still reads the process lineage
    before taking the write lock, so OS calls never run while other writers wait."""
    from tests.test_assignment_fencing_cli import trust_dispatcher
    from tests.test_assignment_lease_cli import DISP, channel_request
    src = channel_request(conn)
    trust_dispatcher(conn)
    seen = []
    real = mailbox._ancestors
    monkeypatch.setattr(mailbox, "_ancestors", lambda pid: seen.append(conn.in_transaction) or real(pid))
    with conn:
        mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=OTHER, body="x", now=NOW,
                     refs=[f"#{src}"], reassign=True, tag_new="lineage-order=test tag")
    assert seen == [False], seen


def test_codex_launch_reassign_reads_lineage_before_the_reservation(conn, monkeypatch, tmp_path):  # noqa: F811
    from stoner import ingress
    from tests.test_assignment_fencing_cli import trust_dispatcher
    from tests.test_assignment_lease_cli import DISP, channel_request
    src = channel_request(conn)
    trust_dispatcher(conn)
    with conn:
        store.set_setting(conn, "dispatcher_command", "preset:tmux")
    monkeypatch.setenv("STONER_ROOT", str(tmp_path))
    monkeypatch.setattr(ingress, "spawn", lambda *args, **kwargs: None)
    seen = []
    real = mailbox._ancestors
    monkeypatch.setattr(mailbox, "_ancestors", lambda pid: seen.append(conn.in_transaction) or real(pid))
    mid, _ = ingress.handoff_new(conn, DISP, str(tmp_path), "take over", NOW, refs=[src], engine="codex",
                                 reassign=True)
    assert seen == [False], seen
    assert task_of(conn, mid) is not None
