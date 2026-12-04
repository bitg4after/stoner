"""M1a rollback: dropping the shadow assignment table leaves legacy data intact and a re-upgrade backfills again."""
import sqlite3
from contextlib import closing

from stoner import assignment, store
from tests.test_assignment_migration_cli import NOW, OWNER, all_assignments, old_copy, owners  # noqa: F401


def test_drop_sql_reverts_to_legacy_and_reupgrade_backfills(old_copy):  # noqa: F811
    original, working = old_copy
    store.connect().close()
    assert all_assignments(working) == [(1, 1, OWNER, "aaaa0001", None)]
    with closing(sqlite3.connect(working)) as db, db:
        db.executescript(assignment.DROP_SQL)
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE '%assignment%'").fetchone()
        db.execute("PRAGMA user_version = 1")
    assert owners(working) == owners(original)
    store.connect().close()
    assert all_assignments(working) == [(1, 1, OWNER, "aaaa0001", None)]
