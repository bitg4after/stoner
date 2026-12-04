"""Task assignments (docs/design/m1.md): M1a backfill and shadow comparison, M1b dual-write and fencing.

The `assignment` table (store.SCHEMA) records which session holds an open task, one epoch per attempt.

M1b dual-write (`sync`): every task write that sets an owner, a handoff or a finished state updates the
assignment in the same transaction. A new handoff or a new owner ends the active row and adds the next
epoch; a finished task ends its active row; a reopened task gets a new epoch. Tasks with no assignment
history and no handoff (manual rows, legacy rows) stay unassigned.

M1b fencing: an ACK with a state (`fence_ack`), a session's `stoner task set` (`fence_task_write`) and a
task-linked reply (`fence_reply`) must come from the latest epoch's session. A stale ACK or task write is
refused with `Stale`, naming the current epoch. A stale reply is not delivered: one copy per
(source message, task, epoch, session, body) goes to `held_reply` for dispatcher review and `Held` is
raised. A resend of the same text adds nothing; a different text (a later final result) is kept too.
A held reply never moves the task, its note or its assignment.

Reply binding (which replies are task-linked):
1. `reply_to` is a handoff linked to a task, now (`task.handoff_id`) or earlier (`assignment.handoff_id`).
2. Ambiguously bound: `reply_to` is another message addressed to the sender whose own `reply_to` or
   `refs` (`#id`) name such a handoff, one hop only (a dispatcher follow-up about the task). A follow-up
   of a follow-up, or one that names no task handoff, is general mail.
The fence applies only when the sender holds or held an assignment of that task, so other sessions'
replies stay general mail. A sender that is the current session of every candidate task replies as
usual. Otherwise several candidate tasks, or a legacy handoff (no assignment rows) linked to several
tasks, are refused with `Ambiguous`. A legacy handoff linked to one task keeps the old flow.

Leases, heartbeats and reassignment (M1c) come later.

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

from stoner import i18n

_EN = {
    "할 일 #{id} 은 이제 epoch {epoch} ({owner}) 배정 — 이 세션의 쓰기는 반영하지 않음":
        "task #{id} is now epoch {epoch} ({owner}); this session's write was not applied",
    "회신 보류: 할 일 #{id} 은 이제 epoch {epoch} ({owner}) 배정 — 전달하지 않고 dispatcher 검토로 남김 "
    "(stoner task --json held_replies). 다른 세션이 맡았으니 다른 주소로 다시 보내지 말 것":
        "reply held: task #{id} is now epoch {epoch} ({owner}); not delivered, kept for dispatcher review "
        "(stoner task --json held_replies). Another session owns the task: do not resend it another way",
    "메시지 {id} 가 할 일 여러 개({tasks})에 이어져 어느 배정인지 알 수 없음 — 반영하지 않음 (dispatcher 에게 확인)":
        "message {id} is linked to several tasks ({tasks}), so the assignment is ambiguous; not applied "
        "(ask the dispatcher)",
}
t = i18n.translator(_EN)


class Stale(ValueError):
    """The writer's assignment is not the task's current one. Carries the current epoch."""

    def __init__(self, task_id: int, epoch: int, owner: str):
        self.task_id, self.epoch, self.owner = task_id, epoch, owner
        super().__init__(t("할 일 #{id} 은 이제 epoch {epoch} ({owner}) 배정 — 이 세션의 쓰기는 반영하지 않음",
                           id=task_id, epoch=epoch, owner=owner[:8]))


class Held(ValueError):
    """A late task-linked reply was kept in held_reply instead of being delivered."""

    def __init__(self, task_id: int, epoch: int, owner: str):
        self.task_id, self.epoch, self.owner = task_id, epoch, owner
        super().__init__(t("회신 보류: 할 일 #{id} 은 이제 epoch {epoch} ({owner}) 배정 — 전달하지 않고 dispatcher 검토로 남김 "
                           "(stoner task --json held_replies). 다른 세션이 맡았으니 다른 주소로 다시 보내지 말 것",
                           id=task_id, epoch=epoch, owner=owner[:8]))


class Ambiguous(ValueError):
    def __init__(self, message_id: str, task_ids):
        super().__init__(t("메시지 {id} 가 할 일 여러 개({tasks})에 이어져 어느 배정인지 알 수 없음 — 반영하지 않음 "
                           "(dispatcher 에게 확인)", id=message_id, tasks=", ".join(f"#{i}" for i in sorted(task_ids))))


# Also clears the schema stamp, so the next process of either version migrates the ledger to its own schema
# (an older one would otherwise keep the newer stamp, and a newer one would skip the backfill).
DROP_SQL = """
DROP INDEX IF EXISTS idx_assignment_active;
DROP INDEX IF EXISTS idx_assignment_handoff;
DROP TABLE IF EXISTS assignment;
DROP TABLE IF EXISTS held_reply;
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

    Assignments of tasks that have since finished are not reported: rows backfilled by M1a before
    dual-write can stay active after a legacy finish."""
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


# ---------- M1b: dual-write ----------

def begin(conn: sqlite3.Connection) -> None:
    """Take the write lock before a fence check, so the check and the write see the same assignment
    (design: BEGIN IMMEDIATE). Inside an open transaction the caller already decided the order."""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")


def latest(conn: sqlite3.Connection, task_id: int) -> tuple[int, str, str | None, float | None] | None:
    """(epoch, session, handoff, ended_at) of the task's newest assignment, or None if it never had one."""
    return conn.execute("SELECT epoch, session_id, handoff_id, ended_at FROM assignment WHERE task_id = ? "
                        "ORDER BY epoch DESC LIMIT 1", (task_id,)).fetchone()


def _end(conn, task_id: int, now: float, reason: str) -> None:
    conn.execute("UPDATE assignment SET ended_at = ?, reason = ? WHERE task_id = ? AND ended_at IS NULL",
                 (now, reason, task_id))


def sync(conn: sqlite3.Connection, task_id: int, now: float, *, handoff_id: str | None = None,
         reason: str = "reassigned") -> None:
    """Make the assignment follow the task row just written (same transaction as the task write).

    handoff_id: a handoff this write newly linked to the task. It starts a new epoch unless the active
    row already holds it. A finished or ownerless task ends its active row. A task that never had an
    assignment gets one only from a handoff link."""
    from stoner import store, tasks
    row = conn.execute("SELECT owner, state FROM task WHERE id = ?", (task_id,)).fetchone()
    if not row:
        return
    owner = store.resolve_session(conn, row[0]) if row[0] else None
    last = latest(conn, task_id)
    active = last if last and last[3] is None else None
    if row[1] in tasks.DONE_STATES or not owner:
        if active:
            _end(conn, task_id, now, row[1] if owner else "unowned")
        return
    if last is None and not handoff_id:
        return
    if active and store.resolve_session(conn, active[1]) == owner and handoff_id in (None, active[2]):
        return
    if active:
        _end(conn, task_id, now, reason)
    bound = handoff_id and conn.execute("SELECT 1 FROM assignment WHERE handoff_id = ?", (handoff_id,)).fetchone()
    conn.execute("INSERT INTO assignment (task_id, epoch, session_id, handoff_id, assigned_at) VALUES (?, ?, ?, ?, ?)",
                 (task_id, (last[0] if last else 0) + 1, owner, None if bound else handoff_id, now))


# ---------- M1b: fencing ----------

def _check_current(conn, task_id: int, me: str) -> None:
    """Raise Stale unless `me` is the session of the task's newest epoch (active, or the one that finished it)."""
    from stoner import store
    last = latest(conn, task_id)
    if last and store.resolve_session(conn, last[1]) != me:
        raise Stale(task_id, last[0], last[1])


def _handoff_tasks(conn, message_id: str) -> tuple[list[int], bool]:
    """Tasks a handoff is linked to → (task ids, superseded). superseded: the link survives only in an
    assignment row because a later handoff or owner took the task over."""
    ids = [r[0] for r in conn.execute("SELECT id FROM task WHERE handoff_id = ? ORDER BY id", (message_id,))]
    if ids:
        return ids, False
    row = conn.execute("SELECT task_id FROM assignment WHERE handoff_id = ?", (message_id,)).fetchone()
    return ([row[0]], True) if row else ([], False)


def fence_ack(conn: sqlite3.Connection, message_id: str, session_id: str) -> None:
    """A state ACK of a handoff by its recipient. Legacy rule: a handoff with no assignment rows may
    stand for its task only when it is the only task linked to it."""
    from stoner import store
    me = store.resolve_session(conn, session_id)
    ids, superseded = _handoff_tasks(conn, message_id)
    if not ids:
        return
    if len(ids) > 1:
        raise Ambiguous(message_id, ids)
    last = latest(conn, ids[0])
    if last and superseded:
        raise Stale(ids[0], last[0], last[1])
    _check_current(conn, ids[0], me)


def fence_task_write(conn: sqlite3.Connection, task_id: int, caller: str) -> None:
    """`stoner task set` by a session that is not the dispatcher."""
    from stoner import store
    _check_current(conn, task_id, store.resolve_session(conn, caller))


def _reply_tasks(conn, reply_to: str, me: str) -> set[int]:
    """Tasks a reply to `reply_to` from `me` is bound to (module docstring, 'Reply binding')."""
    import json

    from stoner import store
    row = conn.execute("SELECT to_type, to_value, reply_to, refs FROM message WHERE id = ?", (reply_to,)).fetchone()
    to_me = bool(row and row[0] == "session" and row[1] and store.resolve_session(conn, row[1]) == me)
    ids, _ = _handoff_tasks(conn, reply_to)
    if ids:  # rule 1
        if len(ids) > 1 and to_me and not conn.execute(
                f"SELECT 1 FROM assignment WHERE task_id IN ({','.join('?' * len(ids))})", ids).fetchone():
            raise Ambiguous(reply_to, ids)  # legacy: one handoff shared by several tasks without assignment rows
    elif to_me:  # rule 2, one hop
        try:
            refs = [r.removeprefix("#") for r in json.loads(row[3] or "[]") if isinstance(r, str)]
        except (ValueError, TypeError):
            refs = []
        for linked in dict.fromkeys(filter(None, [row[2], *refs])):
            ids += _handoff_tasks(conn, linked)[0]
    return {tid for tid in ids
            if any(store.resolve_session(conn, s) == me
                   for (s,) in conn.execute("SELECT session_id FROM assignment WHERE task_id = ?", (tid,)))}


def fence_reply(conn: sqlite3.Connection, reply_to: str, sender: str, body: str, now: float) -> None:
    """Before a reply is stored: let a current-assignment or unrelated reply through, refuse an ambiguous
    one, and hold a late one (committed here, so the caller's rollback on Held keeps the held copy)."""
    from stoner import store
    import hashlib

    me = store.resolve_session(conn, sender)
    ids = _reply_tasks(conn, reply_to, me)
    current = {tid for tid in ids if store.resolve_session(conn, latest(conn, tid)[1]) == me}
    if current == ids:  # the sender holds every candidate now (or there is none): ordinary reply
        return
    if len(ids) > 1:
        raise Ambiguous(reply_to, ids)
    task_id = next(iter(ids))
    last = latest(conn, task_id)
    mine = max(e for e, s in conn.execute("SELECT epoch, session_id FROM assignment WHERE task_id = ?", (task_id,))
               if store.resolve_session(conn, s) == me)
    # A resend of the same text is one copy; a different text (e.g. a later final result) is kept as well.
    digest = hashlib.sha256(body.encode()).hexdigest()
    conn.execute("INSERT OR IGNORE INTO held_reply (reply_to, task_id, epoch, session_id, body_hash, body, held_at) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?)", (reply_to, task_id, mine, me, digest, body, now))
    conn.commit()
    raise Held(task_id, last[0], last[1])


# ---------- M1b: what workers and the dispatcher see ----------

def delivery_line(conn: sqlite3.Connection, message_id: str) -> str | None:
    """Metadata line of a task handoff in inboxes and hook delivery: '    task #<id> · epoch <n>'.
    Rust (native/src/mailbox.rs assignment_line) prints the same line."""
    try:
        row = conn.execute("SELECT task_id, epoch FROM assignment WHERE handoff_id = ?", (message_id,)).fetchone()
    except sqlite3.OperationalError:  # ledger not upgraded yet
        return None
    return f"    task #{row[0]} · epoch {row[1]}" if row else None


def held(conn: sqlite3.Connection) -> list[dict]:
    """Every held late reply, oldest first, for `stoner task --json` (no review/clear command yet)."""
    try:
        rows = conn.execute("SELECT task_id, epoch, reply_to, session_id, body, held_at FROM held_reply "
                            "ORDER BY held_at, rowid").fetchall()
    except sqlite3.OperationalError:
        return []
    return [dict(zip(("task_id", "epoch", "reply_to", "session_id", "body", "held_at"), r)) for r in rows]
