"""M1a compatibility using a synthetic copy of the pre-assignment ledger."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest

from stoner import cli, store, tasks

NOW = 1_800_000_000
OWNER = "first-worker"
OTHER = "second-worker"

# Freeze the legacy columns used by old task and handoff readers. Creating this
# fixture from the code under test would silently upgrade it before the test.
LEGACY = """
CREATE TABLE agent_session(
    session_id TEXT PRIMARY KEY, agent TEXT NOT NULL, agent_version TEXT, env_stack TEXT,
    start_cwd TEXT, pid INTEGER, owner TEXT, host TEXT, started_at REAL NOT NULL,
    last_seen_at REAL NOT NULL, last_prompt_at REAL, ended_at REAL, turn_ended_at REAL
);
CREATE TABLE task(
    id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT UNIQUE, handoff_id TEXT, channel TEXT,
    title TEXT NOT NULL, owner TEXT, state TEXT NOT NULL, next_step TEXT, note TEXT,
    created_at REAL NOT NULL, updated_at REAL NOT NULL, done_at REAL, manual_state_at REAL,
    title_origin TEXT
);
CREATE TABLE message(
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, sender TEXT NOT NULL, to_type TEXT NOT NULL,
    to_value TEXT, ticket_key TEXT, subject TEXT, body TEXT NOT NULL, refs TEXT, reply_to TEXT,
    priority TEXT NOT NULL DEFAULT 'normal', state TEXT NOT NULL, created_at REAL NOT NULL,
    expires_at REAL, state_ack_at REAL
);
PRAGMA user_version = 1;
"""


@pytest.fixture
def old_copy(tmp_path, monkeypatch):
    original = tmp_path / "pre-assignment.sqlite"
    working = tmp_path / "upgrade.sqlite"
    with closing(sqlite3.connect(original)) as db, db:
        db.executescript(LEGACY)
        db.executemany(
            "INSERT INTO agent_session(session_id,agent,started_at,last_seen_at) VALUES (?,'claude',?,?)",
            [(sid, NOW - 500, NOW - 1) for sid in (OWNER, OTHER)],
        )
        for mid, recipient, state in [("aaaa0001", OWNER, "accepted"), ("aaaa0003", OTHER, "submitted"),
                                      ("aaaa0004", OWNER, "completed"), ("aaaa0005", OWNER, "completed")]:
            db.execute(
                "INSERT INTO message(id,kind,sender,to_type,to_value,body,refs,state,created_at,state_ack_at) "
                "VALUES (?,'handoff','user','session',?,'sample','[]',?,?,?)",
                (mid, recipient, state, NOW - 100, None if state == "submitted" else NOW - 10),
            )
        for tid, handoff, owner, state in [(1, "aaaa0001", OWNER, "working"), (2, None, None, "waiting-session"),
                                           (3, "aaaa0003", OWNER, "working"), (4, "aaaa0004", OWNER, "done"),
                                           (5, "aaaa0005", OWNER, "working")]:
            db.execute(
                "INSERT INTO task(id,handoff_id,title,owner,state,created_at,updated_at,done_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (tid, handoff, f"Task {tid}", owner, state, NOW - 100, NOW - 20, NOW - 10 if tid == 4 else None),
            )
    with closing(sqlite3.connect(original)) as src, closing(sqlite3.connect(working)) as dst:
        src.backup(dst)
    monkeypatch.setenv("STONER_DB", str(working))
    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.setattr(time, "time", lambda: NOW)
    return original, working


def board(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["stoner", "task", "--json"])
    cli.main()
    return json.loads(capsys.readouterr().out)


def owners(path: Path):
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        return db.execute("SELECT id, owner, state, handoff_id FROM task ORDER BY id").fetchall()


def assignments(path: Path):
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        assert db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='assignment'").fetchone(), (
            "M1a assignment storage is missing"
        )
        return db.execute("SELECT task_id, epoch, session_id, handoff_id FROM assignment "
                          "WHERE ended_at IS NULL ORDER BY task_id, epoch").fetchall()


def all_assignments(path: Path):
    """Every assignment row, ended ones included, so idempotency counts history too."""
    assignments(path)  # same missing-feature check
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        return db.execute("SELECT task_id, epoch, session_id, handoff_id, ended_at FROM assignment "
                          "ORDER BY task_id, epoch").fetchall()


def add_legacy(path: Path, tid: int, handoff: str | None, owner: str | None, state: str = "working",
               message: tuple[str, str] | None = None):
    """Add a legacy task, optionally with its handoff message (recipient, ack state)."""
    with closing(sqlite3.connect(path)) as db, db:
        if message:
            recipient, ack = message
            db.execute(
                "INSERT INTO message(id,kind,sender,to_type,to_value,body,refs,state,created_at,state_ack_at) "
                "VALUES (?,'handoff','user','session',?,'sample','[]',?,?,?)",
                (handoff, recipient, ack, NOW - 100, None if ack == "submitted" else NOW - 10),
            )
        db.execute("INSERT INTO task(id,handoff_id,title,owner,state,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                   (tid, handoff, f"Task {tid}", owner, state, NOW - 100, NOW - 20))


def rerun_migration(path: Path):
    """Make the next connect take the migration path again, as after a crash before the version stamp."""
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA user_version = 1")


# Last main commit before M1a (#110). Its src is the pre-assignment code an operator rolls back to.
OLD_REF = "8a5fb30"
NEW_KEYS = ("assignment_conflicts", "assignment_mismatches", "held_replies",  # held_replies: M1b
            "launch_intents", "expired_assignments",  # M1c
            "cleanup_assignments",  # #265
            "backlog_order", "counts")
_OLD_RUN = """
import json, sys, time
time.time = lambda: {now}
from stoner import cli, store
if sys.argv[1] == "version":
    print(store.SCHEMA_VERSION)
else:
    sys.argv = ["stoner", "task", "--json"]
    cli.main()
"""


@pytest.fixture(scope="module")
def old_src(tmp_path_factory):
    """src/ of OLD_REF, extracted with git archive. The CLI runs it in a subprocess, so no M1a code is loaded."""
    repo = Path(__file__).resolve().parents[1]
    if not shutil.which("git") or subprocess.run(["git", "-C", str(repo), "cat-file", "-e", f"{OLD_REF}^{{commit}}"],
                                                 capture_output=True).returncode:
        pytest.skip(f"pre-M1a commit {OLD_REF} is not available")
    dest = tmp_path_factory.mktemp("pre-m1a")
    archive = subprocess.run(["git", "-C", str(repo), "archive", OLD_REF, "src"], capture_output=True, check=True)
    subprocess.run(["tar", "-x", "-C", str(dest)], input=archive.stdout, check=True)
    src = dest / "src"
    assert not (src / "stoner" / "assignment.py").exists()
    # Older than the code under test, so it respects the newer schema stamp as a pre-update process would.
    os.utime(src / "stoner" / "store.py", (0, 0))
    return src


def old_cli(src: Path, what: str = "task"):
    """Run the pre-M1a code on $STONER_DB: its task board as JSON, or its schema version."""
    env = {**os.environ, "PYTHONPATH": str(src)}
    out = subprocess.run([sys.executable, "-c", _OLD_RUN.format(now=NOW), what], env=env, capture_output=True,
                         text=True, check=True).stdout
    return json.loads(out)


def legacy_view(result: dict) -> dict:
    view = {k: v for k, v in result.items() if k not in NEW_KEYS}
    # The old CLI displayed an unassigned wait by its stored state. Compare the same ledger on both versions.
    view["open"] = [{**row, "shown_state": row["state"]} if row["owner"] is None and row["shown_state"] == "backlog" else row
                    for row in result["open"]]
    return view


def user_version(path: Path) -> int:
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        return db.execute("PRAGMA user_version").fetchone()[0]


def test_dispatcher_warned_for_legacy_completed_reply(old_copy):
    from stoner import mailbox

    _, working = old_copy
    with closing(sqlite3.connect(working)) as c, c:
        c.execute("UPDATE message SET sender=? WHERE id='aaaa0004'", (OTHER,))
    notes = []
    with closing(store.connect()) as c, c:
        c.execute("INSERT INTO session_role(role,session_id,assigned_at) VALUES('dispatcher',?,?)", (OTHER, NOW))
        mailbox.send(c, sender=OTHER, kind="reply", reply_to="aaaa0004", to_type="session",
                     to_value=OWNER, body="follow", now=NOW + 1, notes=notes)
        assert not c.execute("SELECT 1 FROM assignment WHERE task_id=4").fetchone()
    assert len(notes) == 1 and "#4" in notes[0]


def test_old_board_preserves_unassigned_and_effectively_completed_tasks(old_copy, monkeypatch, capsys):
    original, working = old_copy
    result = board(monkeypatch, capsys)
    assert {r["id"]: r["owner"] for r in result["open"]} == {1: OWNER, 2: None, 3: OWNER}
    assert {r["id"]: r["state"] for r in result["recent_done"]} == {4: "done", 5: "done"}
    assert owners(working) == owners(original)


def test_only_verified_open_pairs_get_epoch_one_across_reopens(old_copy, monkeypatch, capsys):
    _, working = old_copy
    board(monkeypatch, capsys)
    assert all_assignments(working) == [(1, 1, OWNER, "aaaa0001", None)]
    board(monkeypatch, capsys)
    # Count every row, ended ones included: a rerun must not add history either.
    assert all_assignments(working) == [(1, 1, OWNER, "aaaa0001", None)]


def test_conflict_is_visible_with_original_recipient_and_no_new_owner(old_copy, monkeypatch, capsys):
    original, working = old_copy
    result = board(monkeypatch, capsys)
    assert "assignment_conflicts" in result
    conflicts = result["assignment_conflicts"]
    assert [(c["task_id"], c["handoff_id"], c["owner"], c["recipient"]) for c in conflicts] == [
        (3, "aaaa0003", OWNER, OTHER)
    ]
    assert owners(original) == owners(working)


def test_shadow_upgrade_and_restore_preserve_legacy_ledger(old_copy, old_src, monkeypatch, capsys):
    original, working = old_copy
    before = owners(original)
    upgraded = board(monkeypatch, capsys)
    assert assignments(working) == [(1, 1, OWNER, "aaaa0001")]
    assert upgraded["counts"]["backlog"] == 1
    assert next(row["shown_state"] for row in upgraded["open"] if row["id"] == 2) == "backlog"
    upgraded_version = user_version(working)
    # The pre-M1a CLI reads the upgraded ledger as-is: no down-migration, assignments untouched, no new keys.
    old = old_cli(old_src)
    assert not set(NEW_KEYS) & old.keys()
    assert old == legacy_view(upgraded)
    assert user_version(working) == upgraded_version
    assert assignments(working) == [(1, 1, OWNER, "aaaa0001")]
    assert owners(working) == before
    # Operator rollback: restore the backup over the working copy, then run the old CLI on it.
    with closing(sqlite3.connect(original)) as src, closing(sqlite3.connect(working)) as dst:
        src.backup(dst)
    restored = old_cli(old_src)
    assert restored == legacy_view(upgraded)
    assert owners(working) == before
    # The old CLI ran its own migration path: its version stamp, and no assignment storage.
    assert user_version(working) == old_cli(old_src, "version") != upgraded_version
    with closing(sqlite3.connect(f"{working.as_uri()}?mode=ro", uri=True)) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE '%assignment%'").fetchone()
    assert user_version(original) == 1
    assert owners(original) == before
    # Upgrading again after the rollback backfills the same single assignment.
    assert board(monkeypatch, capsys) == upgraded
    assert all_assignments(working) == [(1, 1, OWNER, "aaaa0001", None)]


def test_duplicate_handoff_is_left_for_review(old_copy, monkeypatch, capsys):
    _, working = old_copy
    with closing(sqlite3.connect(working)) as legacy, legacy:
        legacy.execute("UPDATE task SET owner=?, handoff_id='aaaa0001' WHERE id=2", (OWNER,))
    result = board(monkeypatch, capsys)
    assert assignments(working) == []
    assert {c["task_id"] for c in result["assignment_conflicts"]} == {1, 2, 3}


def effective_open_owners(path: Path):
    """What tasks._effective_task reports for open tasks: the legacy truth M1a shadows."""
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        result = {}
        for record in db.execute(tasks._VIEW_SQL + "ORDER BY t.id").fetchall():
            task, _ = tasks._effective_task(db, record)
            if task.state in tasks.OPEN_STATES:
                result[task.id] = task.owner
        return result


def test_shadow_comparison_matches_effective_task_and_reports_drift(old_copy, monkeypatch, capsys):
    _, working = old_copy
    result = board(monkeypatch, capsys)
    assert "assignment_mismatches" in result
    active = {tid: sid for tid, _, sid, _ in assignments(working)}
    effective = effective_open_owners(working)
    # Task 5 is open in legacy fields but effectively done: terminal tasks stay historical.
    assert 5 not in effective and 5 not in active
    # Every assignment agrees with the legacy effective owner.
    assert all(effective[tid] == sid for tid, sid in active.items())
    assert result["assignment_mismatches"] == []
    # A legacy write that bypasses dual-write makes the two disagree; the shadow shows it without fixing it.
    with closing(sqlite3.connect(working)) as legacy, legacy:
        legacy.execute("UPDATE task SET owner=? WHERE id=1", (OTHER,))
    result = board(monkeypatch, capsys)
    assert [(m["task_id"], m["owner"], m["session_id"], m["epoch"]) for m in result["assignment_mismatches"]] == [
        (1, OTHER, OWNER, 1)
    ]
    assert assignments(working) == [(1, 1, OWNER, "aaaa0001")]


def test_fresh_install_has_empty_assignment_storage(tmp_path, monkeypatch, capsys):
    fresh = tmp_path / "fresh-install.sqlite"
    monkeypatch.setenv("STONER_DB", str(fresh))
    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.setattr(time, "time", lambda: NOW)
    for _ in range(2):
        result = board(monkeypatch, capsys)
        assert result["open"] == [] and result["recent_done"] == []
        assert {"assignment_conflicts", "assignment_mismatches"} <= result.keys()
        assert result["assignment_conflicts"] == [] and result["assignment_mismatches"] == []
        assert all_assignments(fresh) == []


def test_interrupted_backfill_resumes_without_duplicates(old_copy, monkeypatch, capsys):
    _, working = old_copy
    add_legacy(working, 6, "aaaa0006", OWNER, message=(OWNER, "accepted"))
    board(monkeypatch, capsys)
    assert assignments(working) == [(1, 1, OWNER, "aaaa0001"), (6, 1, OWNER, "aaaa0006")]
    # Crash after the first row was written but before the rest and the version stamp.
    with closing(sqlite3.connect(working)) as db, db:
        db.execute("DELETE FROM assignment WHERE task_id = 6")
    rerun_migration(working)
    board(monkeypatch, capsys)
    assert all_assignments(working) == [(1, 1, OWNER, "aaaa0001", None), (6, 1, OWNER, "aaaa0006", None)]


def test_backfill_keeps_existing_epochs(old_copy, monkeypatch, capsys):
    _, working = old_copy
    board(monkeypatch, capsys)
    assert assignments(working) == [(1, 1, OWNER, "aaaa0001")]
    # A later attempt already moved task 1 to epoch 2; the original epoch-1 row is retained as history.
    with closing(sqlite3.connect(working)) as db, db:
        db.execute("UPDATE assignment SET ended_at = ?, reason = 'revoked', handoff_id = NULL WHERE task_id = 1",
                   (NOW - 5,))
        db.execute("INSERT INTO assignment(task_id, epoch, session_id, handoff_id, assigned_at) "
                   "VALUES (1, 2, ?, 'aaaa0001', ?)", (OWNER, NOW - 5))
        rows = db.execute("SELECT * FROM assignment ORDER BY task_id, epoch").fetchall()
    rerun_migration(working)
    board(monkeypatch, capsys)
    with closing(sqlite3.connect(working)) as db:
        assert db.execute("SELECT * FROM assignment ORDER BY task_id, epoch").fetchall() == rows


def test_concurrent_upgrades_backfill_one_row(old_copy):
    _, working = old_copy
    start, errors = threading.Barrier(2), []

    def upgrade():
        try:
            start.wait()
            conn = store.connect()
            try:
                with conn:
                    tasks.as_json(conn, NOW)
            finally:
                conn.close()
        except Exception as e:  # noqa: BLE001 — reported below with the row check
            errors.append(e)

    workers = [threading.Thread(target=upgrade) for _ in range(2)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(30)
    assert all_assignments(working) == [(1, 1, OWNER, "aaaa0001", None)]
    assert errors == []


def test_dangling_and_declined_links_get_no_assignment(old_copy, monkeypatch, capsys):
    _, working = old_copy
    add_legacy(working, 6, "aaaa0099", OWNER)  # handoff message no longer exists
    add_legacy(working, 7, "aaaa0007", OWNER, message=(OWNER, "declined"))
    result = board(monkeypatch, capsys)
    assert assignments(working) == [(1, 1, OWNER, "aaaa0001")]
    # Declined is terminal: historical, not a conflict. The dangling link is surfaced without a recipient.
    assert {r["id"]: r["state"] for r in result["recent_done"]}[7] == "declined"
    conflicts = {c["task_id"]: (c["handoff_id"], c["owner"], c["recipient"]) for c in result["assignment_conflicts"]}
    assert conflicts[6] == ("aaaa0099", OWNER, None)
    assert 7 not in conflicts
    assert {r["id"]: r["owner"] for r in result["open"]}[6] == OWNER


LEGACY_TABLES = ("agent_session", "task", "message")


def table_info(path: Path, table: str):
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        return db.execute(f"PRAGMA table_info({table})").fetchall()


def test_upgrade_keeps_legacy_columns(old_copy, monkeypatch, capsys):
    original, working = old_copy
    board(monkeypatch, capsys)
    assignments(working)
    for table in LEGACY_TABLES:
        before, after = table_info(original, table), table_info(working, table)
        # Same name, type, NOT NULL, default and key, in the same position; new columns only append.
        assert after[:len(before)] == before, table
        # Epochs live in the assignment table, not in legacy rows old readers project.
        assert not {"epoch", "assignment_epoch"} & {c[1] for c in after}, table
