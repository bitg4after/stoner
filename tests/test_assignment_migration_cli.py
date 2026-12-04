"""M1a compatibility using a synthetic copy of the pre-assignment ledger."""
import json
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

from stoner import cli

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


def test_old_board_preserves_unassigned_and_effectively_completed_tasks(old_copy, monkeypatch, capsys):
    original, working = old_copy
    result = board(monkeypatch, capsys)
    assert {r["id"]: r["owner"] for r in result["open"]} == {1: OWNER, 2: None, 3: OWNER}
    assert {r["id"]: r["state"] for r in result["recent_done"]} == {4: "done", 5: "done"}
    assert owners(working) == owners(original)


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="M1a verified backfill is idempotent")
def test_only_verified_open_pairs_get_epoch_one_across_reopens(old_copy, monkeypatch, capsys):
    _, working = old_copy
    board(monkeypatch, capsys)
    assert assignments(working) == [(1, 1, OWNER, "aaaa0001")]
    board(monkeypatch, capsys)
    assert assignments(working) == [(1, 1, OWNER, "aaaa0001")]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="M1a surfaces conflicting historical links")
def test_conflict_is_visible_with_original_recipient_and_no_new_owner(old_copy, monkeypatch, capsys):
    original, working = old_copy
    result = board(monkeypatch, capsys)
    assert "assignment_conflicts" in result
    conflicts = result["assignment_conflicts"]
    assert [(c["task_id"], c["handoff_id"], c["owner"], c["recipient"]) for c in conflicts] == [
        (3, "aaaa0003", OWNER, OTHER)
    ]
    assert owners(original) == owners(working)


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="M1a additive upgrade preserves downgrade compatibility")
def test_shadow_upgrade_and_restore_preserve_legacy_ledger(old_copy, monkeypatch, capsys):
    original, working = old_copy
    before = owners(original)
    board(monkeypatch, capsys)
    assert assignments(working) == [(1, 1, OWNER, "aaaa0001")]
    # The old reader can project the upgraded ledger without down-migrating it.
    assert owners(working) == before
    # Rehearse operator rollback on a disposable DB, leaving the backup intact.
    with closing(sqlite3.connect(original)) as src, closing(sqlite3.connect(working)) as dst:
        src.backup(dst)
    with closing(sqlite3.connect(working)) as restored:
        assert restored.execute("PRAGMA user_version").fetchone() == (1,)
        assert not restored.execute("SELECT 1 FROM sqlite_master WHERE name='assignment'").fetchone()
    assert owners(working) == before
    board(monkeypatch, capsys)
    assert assignments(working) == [(1, 1, OWNER, "aaaa0001")]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="M1a never chooses a winner for a shared handoff")
def test_duplicate_handoff_is_left_for_review(old_copy, monkeypatch, capsys):
    _, working = old_copy
    with closing(sqlite3.connect(working)) as legacy, legacy:
        legacy.execute("UPDATE task SET owner=?, handoff_id='aaaa0001' WHERE id=2", (OWNER,))
    result = board(monkeypatch, capsys)
    assert assignments(working) == []
    assert {c["task_id"] for c in result["assignment_conflicts"]} == {1, 2, 3}
