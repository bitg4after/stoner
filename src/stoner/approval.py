"""Approval read model, M2a shadow stage (docs/design/m2.md).

The `approval` table (store.SCHEMA) projects run requests (`user_run`) and remote permission asks (`remote_ask`)
into one state vocabulary, one row per native source ID, with an append-only `approval_transition` log. It is
filled once by the upgrade (`store.connect` migration) and then written alongside each legacy transition
(dual-write: `userrun._event`, the remote record/post/answer paths and the end of `remote.flush`).
`stoner approval [--json]` shows the ledger and `mismatches`, the current shadow differences, without syncing.

Every row here is a display and audit projection. Authority stays with the source process: run codes live in
listen memory and remote buttons are checked against the current pending `remote_ask` row. Nothing reads this
table to run, answer or grant anything, so a forged or deleted row changes nothing but what this report shows.
Codes, commands, card text and channel content stay with their owners: the ledger keeps a short subject, a
target digest, times and the source's actor and receipt references.

Only permission asks are approvals. AskUserQuestion choices/questions and unmanaged Codex status-only notices
(`remote.CODEX_WORKER`) are left out. M2c (inbox switch-over) changes presentation; until then the
/pending, run list and task board read the legacy tables as before.

M2b: the managed Codex bridge (codex_telegram.Approvals) has no legacy table. It publishes redacted events
(offer, verified decision, expiry, Codex-side resolution, disconnect) that `record` writes as source kind `codex`,
idempotent per event_id. Its items are never drift in `mismatches`; `sync` only expires a presented codex item
past its deadline (a producer killed before close()), as a visible catch-up in caught_by_sync.

Rollback: the change is additive. A pre-M2a binary reads the upgraded ledger as-is and ignores both tables.
To remove them, run DROP_SQL or restore the pre-upgrade backup; the next newer binary imports the same rows again.
"""
import hashlib
import sqlite3
import time

DROP_SQL = """
DROP TABLE IF EXISTS approval_transition;
DROP TABLE IF EXISTS approval;
DELETE FROM setting WHERE key = 'schema_code_time';
PRAGMA user_version = 0;
"""

RUN, REMOTE, CODEX = "run", "remote", "codex"
SCOPE = "scope"  # M3 범위 반복 승인 (scope.py): listen 메모리가 원본, 이 표는 거울
_PRODUCED = (CODEX, SCOPE)  # 원본 표가 없고 생산자가 이벤트로 쓰는 출처
REQUESTED, PRESENTED, APPROVED, DECLINED = "requested", "presented", "approved", "declined"
EXPIRED, REVOKED, UNKNOWN = "expired", "revoked", "execution-unknown"
STATES = (REQUESTED, PRESENTED, APPROVED, DECLINED, EXPIRED, REVOKED, UNKNOWN)
# remote.flush deletes remote_ask rows older than this: a ledger row whose source aged out is history, not drift
REMOTE_RETENTION = 7 * 86400

_RUN_RAN = ("running", "done", "failed", "timeout", "stopped", "lost")
_REMOTE_OPEN = {"recorded": REQUESTED, "queued": REQUESTED, "posting": REQUESTED, "forwarded": REQUESTED,
                "sent": PRESENTED}
_REMOTE_CLOSED = {"expired": EXPIRED, "timeout": EXPIRED, "reissued": REVOKED}

_RUN_SQL = ("SELECT id, path, sha256, requester, state, created_at, expires_at, announced_at, approved_by, approved_at, "
            "approved_ext, finished_at FROM user_run")
# Only permission asks. Codex status-only notices are M2b; choices and questions are not approvals.
_REMOTE_SQL = ("SELECT token, session_id, tool_name, danger, state, created_at, sent_at, answered_at, answer, command, "
               "full_summary, summary FROM remote_ask WHERE kind = 'permission' AND mode IS NOT 'codex-worker'")


def _digest(*parts) -> str:
    return "sha256:" + hashlib.sha256("\0".join(str(p or "") for p in parts).encode()).hexdigest()


# Per-install secret for codex scope digests (the existing `setting` table; bug reports list only its keys and mask
# its values). Keyed so a short command (`git push`, `rm -rf build`) cannot be recovered from a ledger row, a
# `stoner approval --json` export or a report by hashing guesses. Someone who can read this key from the same DB
# can still test guesses: the digest only groups identical targets, it is not access control.
SCOPE_KEY = "approval_scope_key"


def scope_key(conn: sqlite3.Connection) -> bytes:
    """This install's scope key, created once (32 random bytes). Concurrent first calls agree. Commit is the caller's."""
    import secrets
    sql = "SELECT value FROM setting WHERE key = ?"
    row = conn.execute(sql, (SCOPE_KEY,)).fetchone()  # usually there: a read takes no write lock
    if row is None:
        conn.execute("INSERT OR IGNORE INTO setting (key, value) VALUES (?, ?)", (SCOPE_KEY, secrets.token_hex(32)))
        row = conn.execute(sql, (SCOPE_KEY,)).fetchone()
    return bytes.fromhex(row[0])


def scope_digest(key: bytes, *parts, ephemeral: bool = False) -> str:
    """Keyed target digest (HMAC-SHA256): equal for the same target under one install's key, unguessable without it.
    ephemeral: a one-connection key (the install key was unavailable); its prefix tells readers not to group it."""
    import hmac
    prefix = "hmac-sha256-ephemeral:" if ephemeral else "hmac-sha256:"
    return prefix + hmac.new(key, "\0".join(str(p or "") for p in parts).encode(), hashlib.sha256).hexdigest()


def _run_item(r) -> dict:
    (run_id, path, sha, requester, state, created, expires, announced, approved_by, approved_at, approved_ext,
     finished) = r
    actor, decided, receipt = None, None, None
    if state in ("requested",):
        mapped, at = REQUESTED, created
    elif state == "announced":
        mapped, at = PRESENTED, announced or created
    elif state == "expired":
        mapped, at = EXPIRED, finished
    elif approved_by and approved_at is not None and state in _RUN_RAN + ("refused", "error"):
        # The code was typed: approved. Only `lost` leaves the outcome unknown; the approval itself stands.
        mapped, at = (UNKNOWN, finished) if state == "lost" else (APPROVED, approved_at)
        actor, decided, receipt = approved_by, approved_at, approved_ext
    elif state in _RUN_RAN:
        mapped, at = UNKNOWN, finished  # ran or finished with no recorded approver: consent is never inferred
    else:  # canceled, and refused/error before any approval: the request was withdrawn
        mapped, at = REVOKED, finished
    return {"source_kind": RUN, "source_id": run_id, "subject": path, "scope": f"sha256:{sha}", "risk": None,
            "requested_by": requester, "created_at": created, "shown_at": announced, "expires_at": expires,
            "state": mapped, "decided_at": decided, "actor_ref": actor, "receipt_ref": receipt, "at": at}


def _remote_item(r) -> dict:
    token, sid, tool, danger, state, created, sent, answered, answer, command, full, summary = r
    decided = None
    if state in _REMOTE_OPEN:
        mapped = _REMOTE_OPEN[state]
        at = sent if mapped == PRESENTED and sent is not None else created
    elif state == "done" and answer in ("y", "n"):
        mapped, at, decided = (APPROVED if answer == "y" else DECLINED), answered, answered
    elif state in _REMOTE_CLOSED:
        mapped, at = _REMOTE_CLOSED[state], None
    else:
        # done without a y/n answer (button-less danger notice), handled at the terminal (stale), withdrawn from the
        # channel (cancelled, skipped) or never delivered (failed): no decision was observed
        mapped, at = UNKNOWN, None
    # remote_ask records no presser, so the actor stays unknown
    return {"source_kind": REMOTE, "source_id": token, "subject": tool or "permission",
            "scope": _digest(tool, command or full or summary), "risk": danger, "requested_by": sid,
            "created_at": created, "shown_at": sent, "expires_at": None, "state": mapped, "decided_at": decided,
            "actor_ref": None, "receipt_ref": None, "at": at}


def _source_items(conn, kind: str | None = None, ids=None) -> list[dict]:
    items = []
    for k, sql, key, build in ((RUN, _RUN_SQL, "id", _run_item), (REMOTE, _REMOTE_SQL, "token", _remote_item)):
        if kind and kind != k:
            continue
        if ids is None:
            rows = conn.execute(sql).fetchall()
        else:
            ids = list(ids)
            if not ids:
                continue
            glue = " AND " if " WHERE " in sql else " WHERE "
            rows = conn.execute(f"{sql}{glue}{key} IN ({','.join('?' * len(ids))})", ids).fetchall()
        items += [build(r) for r in rows]
    return items


_FIELDS = ("subject", "scope", "risk", "requested_by", "created_at", "shown_at", "expires_at", "state", "decided_at",
           "actor_ref", "receipt_ref")


def _apply(conn, item: dict, now: float, origin: str = "") -> bool:
    """Bring one ledger row in line with its source item. Appends a transition only when the state changes.
    origin prefixes the transition's source_event_id: '' for dual-write, 'sync' for a catch-up (a write the
    dual-write missed, see caught_by_sync), 'import' for the upgrade."""
    row = conn.execute("SELECT id, state FROM approval WHERE source_kind = ? AND source_id = ?",
                       (item["source_kind"], item["source_id"])).fetchone()
    values = [item[f] for f in _FIELDS]
    if row is None:
        approval_id = conn.execute(
            f"INSERT INTO approval (source_kind, source_id, {', '.join(_FIELDS)}) "
            f"VALUES (?, ?, {', '.join('?' * len(_FIELDS))})",
            (item["source_kind"], item["source_id"], *values)).lastrowid
        changed = True
    else:
        approval_id, changed = row[0], row[1] != item["state"]
        current = conn.execute(f"SELECT {', '.join(_FIELDS)} FROM approval WHERE id = ?", (approval_id,)).fetchone()
        if tuple(current) == tuple(values):
            return False
        conn.execute(f"UPDATE approval SET {', '.join(f + ' = ?' for f in _FIELDS)} WHERE id = ?",
                     (*values, approval_id))
    if changed:
        seq = conn.execute("SELECT COUNT(*) FROM approval_transition WHERE approval_id = ?", (approval_id,)).fetchone()[0]
        conn.execute("INSERT OR IGNORE INTO approval_transition (approval_id, source_event_id, state, at) "
                     "VALUES (?, ?, ?, ?)",
                     (approval_id, f"{origin + ':' if origin else ''}{seq + 1}:{item['state']}", item["state"],
                      item["at"] if item["at"] is not None else now))
    return changed


def _guarded(conn, name: str, fn) -> int:
    """Run a shadow write in a savepoint. Any failure rolls back only the shadow write, never the legacy one."""
    conn.execute(f"SAVEPOINT {name}")
    try:
        n = fn()
    except Exception:  # noqa: BLE001 — shadow data must never block the source path
        conn.execute(f"ROLLBACK TO {name}")
        n = 0
    conn.execute(f"RELEASE {name}")
    return n


def follow(conn: sqlite3.Connection, kind: str, ids, now: float | None = None) -> int:
    """Dual-write: project these source rows right after a legacy write (same transaction, commit is the caller's).
    Shadow data only: any failure here is swallowed and never blocks the legacy write. Returns transitions appended."""
    now = time.time() if now is None else now
    return _guarded(conn, "approval_follow",
                    lambda: sum(_apply(conn, item, now) for item in _source_items(conn, kind, ids)))


def catch_up(conn: sqlite3.Connection, kind: str, ids, now: float) -> int:
    """After a pass that should already have dual-written these rows: project them again, guarded, marking any
    transition it has to add as 'sync' so the miss stays visible in caught_by_sync instead of vanishing."""
    return _guarded(conn, "approval_catch_up", lambda: sync(conn, now, kind, ids))


def sync(conn: sqlite3.Connection, now: float, kind: str | None = None, ids=None, origin: str = "sync") -> int:
    """Project every source row (or one kind, or these IDs). Idempotent: unchanged rows append nothing.
    Commit is the caller's. Never deletes a ledger row, so history survives the source's own clean-up.
    Codex items have no source table: only an open one past its deadline is closed as expired."""
    n = sum(_apply(conn, item, now, origin) for item in _source_items(conn, kind, ids))
    if kind in (None, CODEX):
        n += _expire_codex(conn, now, origin, ids)
    return n


_OPEN = (REQUESTED, PRESENTED)


def _expire_codex(conn, now: float, origin: str, ids=None) -> int:
    """A producer that died without close() leaves open codex items. Past the deadline no answer can arrive."""
    rows = conn.execute("SELECT id, source_id, expires_at FROM approval WHERE source_kind = ? AND state IN (?, ?) "
                        "AND expires_at IS NOT NULL AND expires_at <= ?", (CODEX, *_OPEN, now)).fetchall()
    wanted = None if ids is None else {str(i) for i in ids}
    n = 0
    for approval_id, source_id, expires in rows:
        if wanted is not None and source_id not in wanted:
            continue
        conn.execute("UPDATE approval SET state = ? WHERE id = ?", (EXPIRED, approval_id))
        conn.execute("INSERT OR IGNORE INTO approval_transition (approval_id, source_event_id, state, at) "
                     "VALUES (?, ?, ?, ?)",
                     (approval_id, f"{origin + ':' if origin else ''}{source_id}#{EXPIRED}", EXPIRED, expires))
        n += 1
    return n


def record(conn: sqlite3.Connection, event: dict, *, keep_state: bool = False) -> bool:
    """M2b: write one managed Codex producer event (codex_telegram.Approvals), or an M3 scope event (scope.py).
    Commit is the caller's. Idempotent per event_id: returns False for an event already recorded. A late open event
    (presented after the decision) is kept as history but never reopens a decided item. keep_state appends the
    transition (a scope's use or its result) without changing the item's state. Display only, grants nothing."""
    kind = event.get("source_kind")
    if kind not in _PRODUCED or event.get("state") not in STATES or not event.get("event_id"):
        raise ValueError("not a codex or scope approval event")
    source_id, state, event_id = event["source_id"], event["state"], event["event_id"]
    row = conn.execute("SELECT id, state FROM approval WHERE source_kind = ? AND source_id = ?",
                       (kind, source_id)).fetchone()
    values = {f: event.get(f) for f in _FIELDS}
    if row is None:
        approval_id = conn.execute(
            f"INSERT INTO approval (source_kind, source_id, {', '.join(_FIELDS)}) "
            f"VALUES (?, ?, {', '.join('?' * len(_FIELDS))})",
            (kind, source_id, *values.values())).lastrowid
    else:
        approval_id, current = row
        if conn.execute("SELECT 1 FROM approval_transition WHERE approval_id = ? AND source_event_id = ?",
                        (approval_id, event_id)).fetchone():
            return False
        if keep_state:
            values["state"] = current
        elif state in _OPEN and current not in _OPEN:
            values["state"] = current  # a late offer: keep the decision, fill only what is missing
            for f in ("decided_at", "actor_ref", "receipt_ref"):
                values[f] = None
        # COALESCE keeps what an earlier event set when this one leaves a field empty
        conn.execute(f"UPDATE approval SET {', '.join(f'{f} = COALESCE(?, {f})' for f in _FIELDS)} WHERE id = ?",
                     (*values.values(), approval_id))
    conn.execute("INSERT OR IGNORE INTO approval_transition (approval_id, source_event_id, state, at) "
                 "VALUES (?, ?, ?, ?)", (approval_id, event_id, state, event.get("at") or time.time()))
    return True


def caught_by_sync(conn: sqlite3.Connection) -> list[dict]:
    """Transitions a catch-up sync had to add: legacy writes the dual-write missed (M2c's missing-event rate)."""
    return [{"source_kind": k, "source_id": s, "state": state, "at": at} for k, s, state, at in conn.execute(
        "SELECT a.source_kind, a.source_id, t.state, t.at FROM approval_transition t JOIN approval a "
        "ON a.id = t.approval_id WHERE t.source_event_id LIKE 'sync:%' ORDER BY t.rowid")]


def mismatches(conn: sqlite3.Connection, now: float | None = None) -> list[dict]:
    """Shadow comparison: items whose ledger state differs from what the source shows now. Reads only.
    A missing side is None. A closed remote item whose source the legacy clean-up deleted after REMOTE_RETENTION
    is not drift; one still open in the ledger is (its closing write was missed)."""
    now = time.time() if now is None else now
    source = {(i["source_kind"], i["source_id"]): i["state"] for i in _source_items(conn)}
    # codex items (M2b) and scope items (M3) have no legacy source to compare with
    ledger = {(k, s): (state, created) for k, s, state, created in
              conn.execute("SELECT source_kind, source_id, state, created_at FROM approval "
                           "WHERE source_kind NOT IN (?, ?)", _PRODUCED)}
    found = []
    for key in sorted(source.keys() | ledger.keys()):
        have, (want, created) = source.get(key), ledger.get(key, (None, None))
        if have == want:
            continue
        if (have is None and key[0] == REMOTE and want not in (REQUESTED, PRESENTED) and created is not None
                and created < now - REMOTE_RETENTION):
            continue
        found.append({"source_kind": key[0], "source_id": key[1], "ledger_state": want, "source_state": have})
    return found


_ORDER = {s: i for i, s in enumerate(STATES)}
_EN = {"승인 원장 비어 있음": "approval ledger is empty",
       "원장과 원본이 다른 항목 {n}건 (원장은 고치지 않음):": "{n} items differ from their source (the ledger is not fixed):",
       "이중 기록이 놓쳐 sync 가 메운 전이 {n}건:": "{n} transitions the dual-write missed and a sync filled in:"}


def items(conn: sqlite3.Connection) -> list[dict]:
    cur = conn.execute("SELECT id, source_kind, source_id, subject, scope, risk, requested_by, created_at, shown_at, "
                       "expires_at, state, decided_at, actor_ref, receipt_ref FROM approval")
    names = [d[0] for d in cur.description]
    rows = [dict(zip(names, r)) for r in cur.fetchall()]
    return sorted(rows, key=lambda r: (_ORDER.get(r["state"], len(STATES)), -(r["created_at"] or 0)))


def main(as_json: bool) -> None:
    """`stoner approval [--json]`: the ledger and the current shadow differences. Never syncs or writes:
    a report that re-projected first would always compare clean."""
    import json
    from stoner import i18n, store
    t = i18n.translator(_EN)
    conn = store.connect()
    try:
        listed, diff, caught = items(conn), mismatches(conn), caught_by_sync(conn)
    finally:
        conn.close()
    if as_json:
        print(json.dumps({"items": listed, "mismatches": diff, "caught_by_sync": caught}, ensure_ascii=False,
                         indent=2))
        return
    if not listed:
        print(t("승인 원장 비어 있음"))
    for r in listed:
        print(f"{r['source_kind']:<6} {r['source_id']:<16} {r['state']:<17} {r['subject'] or '-'}")
    if diff:
        print(t("원장과 원본이 다른 항목 {n}건 (원장은 고치지 않음):", n=len(diff)))
        for m in diff:
            print(f"  {m['source_kind']:<6} {m['source_id']:<16} {m['ledger_state'] or '-'} → {m['source_state'] or '-'}")
    if caught:
        print(t("이중 기록이 놓쳐 sync 가 메운 전이 {n}건:", n=len(caught)))
        for c in caught:
            print(f"  {c['source_kind']:<6} {c['source_id']:<16} {c['state']}")
