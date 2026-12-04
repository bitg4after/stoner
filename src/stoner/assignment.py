"""Task assignments, M1a shadow stage (docs/design/m1.md).

The `assignment` table (store.SCHEMA) records which session holds an open task, one epoch per attempt.
In M1a it is written only by the backfill that runs inside the `store.connect` migration and read only
for the shadow comparison in `stoner task --json`. `task.owner` and the handoff ACK flow stay the
source of truth: nothing here changes what the board shows or how handoffs behave. Fencing (M1b) and
leases (M1c) come later.

Backfill gives epoch 1 only to an effectively open task whose handoff is a session handoff, is linked
from no other task, and was sent to the session that owns the task. Every other open task with a
handoff link is reported as a conflict for review and never gets a new owner. Tasks without a handoff
stay unassigned and available for dispatch. Terminal tasks stay historical.

Rollback: the change is additive. A pre-M1a binary reads the upgraded ledger as-is and ignores the
table. To remove the table, run DROP_SQL (legacy tables are untouched; the schema stamp is cleared so the
next process migrates to its own schema) or restore the pre-upgrade backup. Either way the next newer
binary recreates the table and backfills the same rows.
"""
import sqlite3

# Also clears the schema stamp, so the next process of either version migrates the ledger to its own schema
# (an older one would otherwise keep the newer stamp, and a newer one would skip the backfill).
DROP_SQL = """
DROP INDEX IF EXISTS idx_assignment_active;
DROP INDEX IF EXISTS idx_assignment_handoff;
DROP TABLE IF EXISTS assignment;
DELETE FROM setting WHERE key = 'schema_code_time';
PRAGMA user_version = 0;
"""

SHARED, DANGLING, RECIPIENT = "shared-handoff", "missing-handoff", "recipient-differs"


def _open_links(conn: sqlite3.Connection):
    """(task, recipient, handoff created_at, problem) for each effectively open task with a handoff link.

    problem is None for a verified owner/handoff pair, else SHARED, DANGLING or RECIPIENT."""
    from stoner import store, tasks
    shared = {h for (h,) in conn.execute(
        "SELECT handoff_id FROM task WHERE handoff_id IS NOT NULL GROUP BY handoff_id HAVING COUNT(*) > 1")}
    marks = ",".join("?" * len(tasks.OPEN_STATES))
    rows = conn.execute(tasks._VIEW_SQL + f"WHERE t.state IN ({marks}) AND t.handoff_id IS NOT NULL ORDER BY t.id",
                        tasks.OPEN_STATES).fetchall()
    base = len(tasks.COLUMNS)
    for record in rows:
        task, _ = tasks._effective_task(conn, record)
        if task.state not in tasks.OPEN_STATES:
            continue
        to_value, handoff_at = record[base + 1], record[base + 3]
        recipient = store.resolve_session(conn, to_value) if to_value else None
        if task.handoff_id in shared:
            problem = SHARED
        elif recipient is None:
            problem = DANGLING
        elif recipient != task.owner:
            problem = RECIPIENT
        else:
            problem = None
        yield task, recipient, handoff_at, problem


def backfill(conn: sqlite3.Connection) -> int:
    """Give each verified open task an epoch-1 assignment (rows added). Idempotent: a task or handoff
    that already has any assignment row, ended ones included, is left alone."""
    added = 0
    for task, _, handoff_at, problem in list(_open_links(conn)):
        if problem:
            continue
        cur = conn.execute(
            "INSERT INTO assignment (task_id, epoch, session_id, handoff_id, assigned_at) SELECT ?, 1, ?, ?, ? "
            "WHERE NOT EXISTS (SELECT 1 FROM assignment WHERE task_id = ? OR handoff_id = ?)",
            (task.id, task.owner, task.handoff_id, handoff_at, task.id, task.handoff_id))
        added += cur.rowcount
    return added


def conflicts(conn: sqlite3.Connection) -> list[dict]:
    """Open tasks whose historical handoff link cannot be verified. Shown for review, never resolved here."""
    return [{"task_id": task.id, "handoff_id": task.handoff_id, "owner": task.owner, "recipient": recipient,
             "reason": problem}
            for task, recipient, _, problem in _open_links(conn) if problem]


def mismatches(conn: sqlite3.Connection) -> list[dict]:
    """Active assignments of open tasks whose session differs from the legacy effective owner.

    Assignments of tasks that have since finished are not reported: M1a does not dual-write, so those
    rows are closed when fencing (M1b) takes over the write path."""
    from stoner import store, tasks
    try:
        active = conn.execute("SELECT task_id, epoch, session_id FROM assignment WHERE ended_at IS NULL "
                              "ORDER BY task_id").fetchall()
    except sqlite3.OperationalError:  # ledger not upgraded yet
        return []
    result = []
    for task_id, epoch, session_id in active:
        record = conn.execute(tasks._VIEW_SQL + "WHERE t.id = ?", (task_id,)).fetchone()
        if not record:
            continue
        task, _ = tasks._effective_task(conn, record)
        if task.state in tasks.OPEN_STATES and task.owner != store.resolve_session(conn, session_id):
            result.append({"task_id": task_id, "owner": task.owner, "session_id": session_id, "epoch": epoch})
    return result
