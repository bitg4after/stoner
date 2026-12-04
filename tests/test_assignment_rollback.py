"""M1a rollback with the real pre-M1a code, and backfill failures that must not block an upgrade."""
import sqlite3
from contextlib import closing

import pytest

from stoner import assignment, store
from tests.test_assignment_migration_cli import (  # noqa: F401
    NEW_KEYS, OWNER, all_assignments, board, legacy_view, old_cli, old_copy, old_src, owners, rerun_migration,
    user_version,
)


def has_assignment_storage(path) -> bool:
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE '%assignment%'").fetchone())


def test_drop_sql_returns_ledger_to_old_code_and_reupgrade_backfills(old_copy, old_src, monkeypatch, capsys):  # noqa: F811
    original, working = old_copy
    upgraded = board(monkeypatch, capsys)
    assert all_assignments(working) == [(1, 1, OWNER, "aaaa0001", None)]
    with closing(sqlite3.connect(working)) as db:
        db.executescript(assignment.DROP_SQL)
    assert not has_assignment_storage(working)
    assert owners(working) == owners(original)
    # The pre-M1a CLI migrates the dropped ledger to its own schema and shows the same legacy board.
    old = old_cli(old_src)
    assert old == legacy_view(upgraded) and not set(NEW_KEYS) & old.keys()
    assert user_version(working) == old_cli(old_src, "version")
    assert not has_assignment_storage(working)
    # The new code then recreates the table and backfills the same row.
    assert board(monkeypatch, capsys) == upgraded
    assert all_assignments(working) == [(1, 1, OWNER, "aaaa0001", None)]


def test_failed_backfill_rolls_back_and_retries_idempotently(old_copy, monkeypatch, capsys):  # noqa: F811
    original, working = old_copy
    real = assignment.backfill

    def broken(conn):
        real(conn)  # writes the row, then fails before the migration finishes
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as m:
        m.setattr(assignment, "backfill", broken)
        result = board(monkeypatch, capsys)  # the upgrade and board still succeed
    assert user_version(working) == store.SCHEMA_VERSION
    assert all_assignments(working) == []  # the partial backfill was rolled back
    assert {r["id"] for r in result["open"]} == {1, 2, 3}
    assert owners(working) == owners(original)
    rerun_migration(working)
    assert board(monkeypatch, capsys) == board(monkeypatch, capsys)
    assert all_assignments(working) == [(1, 1, OWNER, "aaaa0001", None)]
    rerun_migration(working)
    board(monkeypatch, capsys)
    assert all_assignments(working) == [(1, 1, OWNER, "aaaa0001", None)]


@pytest.mark.parametrize("error", [ValueError("bad row"), sqlite3.IntegrityError("UNIQUE constraint failed")])
def test_backfill_error_never_blocks_connect(old_copy, monkeypatch, error):  # noqa: F811
    _, working = old_copy

    def fail(conn):
        raise error

    monkeypatch.setattr(assignment, "backfill", fail)
    store.connect().close()
    assert user_version(working) == store.SCHEMA_VERSION
    assert all_assignments(working) == []
