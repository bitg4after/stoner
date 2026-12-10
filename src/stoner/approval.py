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
(`remote.CODEX_WORKER`) are left out.

M2c: S9 one-time confirmations (`operation_request`) are projected too, dual-written from `oprequest._event`.
`stoner approval source KIND ledger|legacy` chooses, per source, whether the run list, /pending and the task board
show the ledger rows or the legacy tables (default legacy); `stoner approval inbox [--json]` shows the result and
the per-source comparison that gates a switch to the ledger. Only presentation changes: authority, legacy writes
and dual-writes are the same in both modes, so switching back needs no repair.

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

RUN, REMOTE, OPERATION, CODEX = "run", "remote", "operation", "codex"
KINDS = (RUN, REMOTE, OPERATION, CODEX)
LEGACY, LEDGER = "legacy", "ledger"
MODES = (LEGACY, LEDGER)
# M3 범위 반복 승인 (scope.py): listen 메모리가 원본, 이 표는 거울. 원본 표가 없어 KINDS(전환 gate·approval source)에 넣지 않음
SCOPE = "scope"
WORK = "work"  # 작업 단위 승인 (workapprove.py): 범위와 같이 listen 메모리가 원본, 이 표는 거울
_PRODUCED = (CODEX, SCOPE, WORK)  # 원본 표가 없고 생산자가 이벤트로 쓰는 출처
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
# S9 one-time confirmations already use this state vocabulary (oprequest.OPEN + oprequest.FINAL)
_OPERATION_SQL = ("SELECT id, kind, requester, canonical_subject, payload_digest, created_at, expires_at, state, "
                  "decided_by, decided_at FROM operation_request")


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


def _operation_item(r) -> dict:
    op_id, kind, requester, subject, digest, created, expires, state, decided_by, decided_at = r
    mapped = state if state in STATES else UNKNOWN
    decided = decided_at if mapped in (APPROVED, DECLINED) else None
    at = created if mapped == REQUESTED else decided
    # The code typed and the card stay with listen; the execution result (result_ref) is not an approval receipt.
    return {"source_kind": OPERATION, "source_id": op_id, "subject": f"{kind}: {subject}", "scope": f"sha256:{digest}",
            "risk": None, "requested_by": requester, "created_at": created, "shown_at": None, "expires_at": expires,
            "state": mapped, "decided_at": decided, "actor_ref": decided_by if decided else None, "receipt_ref": None,
            "at": at}


def _source_items(conn, kind: str | None = None, ids=None) -> list[dict]:
    items = []
    for k, sql, key, build in ((RUN, _RUN_SQL, "id", _run_item), (REMOTE, _REMOTE_SQL, "token", _remote_item),
                               (OPERATION, _OPERATION_SQL, "id", _operation_item)):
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
    Codex items have no source table: only an open one past its deadline is closed as expired.
    origin 'import' (the upgrade) stays 'import' only for a source with no ledger rows yet. For a source already in
    the ledger, a later import (any schema change reruns it) can only fill writes the dual-write missed, so those
    transitions are marked 'sync' and count in the M2c missing-event rate instead of reopening the gate."""
    seeded = set()
    if origin == "import":
        seeded = {k for k, in conn.execute("SELECT DISTINCT source_kind FROM approval")}

    def mark(k: str) -> str:
        return "sync" if k in seeded else origin

    n = sum(_apply(conn, item, now, mark(item["source_kind"])) for item in _source_items(conn, kind, ids))
    if kind in (None, CODEX):
        if origin == "import":  # the same rule as listen's reconcile: grace, and never a live producer's card
            n += _expire_codex(conn, now - CODEX_GRACE, mark(CODEX), ids, spare=live_producers(conn))
        else:
            n += _expire_codex(conn, now, mark(CODEX), ids)
    return n


# Sources with a listen-side catch-up (remote.flush for remote, reconcile for the rest). Only for these can the
# missing-event rate rise above 0; any other source reports "not measured" and cannot switch to the ledger.
CATCH_UP_KINDS = (RUN, REMOTE, OPERATION, CODEX)
# A live codex producer publishes its own expiry at the deadline; listen closes an orphan only this much later.
CODEX_GRACE = 120.0
# Run and S9 rows a catch-up pass re-projects: anything created within this window (open ones are newer still).
CATCH_UP_WINDOW = 7 * 86400


def reconcile(conn: sqlite3.Connection, now: float) -> int:
    """Listen's catch-up pass for run, S9 and codex (remote has its own in remote.flush). Each part is guarded and
    only appends what the dual-write missed, marked 'sync'. Commit is the caller's. Returns transitions appended."""
    n = 0
    for kind, table in ((RUN, "user_run"), (OPERATION, "operation_request")):
        try:  # a failed read skips only this source, never the others
            ids = [r[0] for r in conn.execute(f"SELECT id FROM {table} WHERE created_at > ?",
                                              (now - CATCH_UP_WINDOW,))]
        except sqlite3.Error:
            continue
        if ids:  # recent rows only (a few hundred at most), well under SQLite's bound-variable limit
            n += catch_up(conn, kind, ids, now)
    n += _guarded(conn, "approval_catch_up_codex",
                  lambda: _expire_codex(conn, now - CODEX_GRACE, "sync", spare=live_producers(conn, prune=True)))
    return n


# ---------- codex producer liveness (#143 review) ----------
# A running bridge registers its instance (the prefix of its source IDs) with its pid and removes it after close().
# A catch-up never closes a card whose producer is still running: after Mac sleep the bridge closes its own cards at
# the wall deadline (codex_telegram.Approvals._expired), and an orphan is only a card whose producer is gone.
# Display only: liveness decides whether the ledger shows a card as expired, never whether anything is allowed.
PRODUCER_KEY = "codex_producer:"


def register_producer(conn: sqlite3.Connection, instance: str, pid: int, start: float | None = None,
                      registered_at: float | None = None) -> None:
    """start: the process start time (agents._start_times, UTC seconds). With it, a later process that reuses the pid
    is not taken for this producer; without it (ps unavailable) liveness falls back to the pid alone.
    registered_at: when the bridge registered (wall clock, no process spawned). A process behind the pid that started
    after this cannot be the bridge, even before listen has stamped start (#147 review)."""
    import json
    conn.execute("INSERT INTO setting (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (PRODUCER_KEY + instance, json.dumps({"pid": pid, "start": start, "registered_at": registered_at})))


def unregister_producer(conn: sqlite3.Connection, instance: str) -> None:
    conn.execute("DELETE FROM setting WHERE key = ?", (PRODUCER_KEY + instance,))


def _pid_alive(pid: int) -> bool:
    import os
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # exists, owned by someone else
        return True
    except OSError:
        return False
    return True


def producer_alive(conn: sqlite3.Connection, instance: str) -> bool:
    return instance in live_producers(conn)


def live_producers(conn: sqlite3.Connection, prune: bool = False) -> set[str]:
    """Instances whose registered process is still running: the pid answers kill -0 and, when a start time was
    recorded and ps can read the pid's current one, the two agree (within 1 s, ps lstart resolution). A reused pid
    therefore counts as dead. prune (listen's reconcile, which writes): drop the registrations of dead ones and stamp
    the start time on a registration that has none yet, the first time listen sees it (a bridge registers its pid
    only, so it spawns nothing but the App Server; listen's pass follows within seconds). Until then, a process
    behind the pid that started more than 1 s after registered_at is a reuse, not the bridge: dead, never stamped,
    however long listen was stopped."""
    import json

    def num(v):
        return float(v) if isinstance(v, (int, float)) else None

    live, dead, alive = set(), [], []
    for key, value in conn.execute("SELECT key, value FROM setting WHERE key LIKE ?", (PRODUCER_KEY + "%",)):
        try:
            data = json.loads(value)
            if isinstance(data, dict):
                pid, start, since = data.get("pid"), num(data.get("start")), num(data.get("registered_at"))
            else:
                pid, start, since = int(data), None, None  # a bare integer is the #143 format: pid only
            pid = int(pid)
        except (TypeError, ValueError):
            dead.append(key)
            continue
        if not _pid_alive(pid):
            dead.append(key)
        else:
            alive.append((key, pid, start, since))
    need = sorted({pid for _, pid, start, since in alive if start is not None or since is not None or prune})
    starts = None
    if need:
        from stoner import agents
        starts = agents._start_times(need)
    for key, pid, start, since in alive:
        if start is None:
            if starts and pid in starts and since is not None and starts[pid] > since + 1:
                dead.append(key)  # started after the bridge registered: the pid was reused
                continue
            live.add(key[len(PRODUCER_KEY):])
            if prune and starts and pid in starts:
                register_producer(conn, key[len(PRODUCER_KEY):], pid, start=starts[pid], registered_at=since)
        elif starts is None or (pid in starts and abs(starts[pid] - start) <= 1):
            live.add(key[len(PRODUCER_KEY):])  # ps unavailable: trust kill -0, as agents does
        else:
            dead.append(key)
    if prune:
        conn.executemany("DELETE FROM setting WHERE key = ?", [(k,) for k in dead])
    return live


_OPEN = (REQUESTED, PRESENTED)


def _expire_codex(conn, now: float, origin: str, ids=None, spare=frozenset()) -> int:
    """A producer that died without close() leaves open codex items. Past the deadline no answer can arrive.
    spare: producer instances still running; their cards are theirs to close."""
    rows = conn.execute("SELECT id, source_id, expires_at FROM approval WHERE source_kind = ? AND state IN (?, ?) "
                        "AND expires_at IS NOT NULL AND expires_at <= ?", (CODEX, *_OPEN, now)).fetchall()
    wanted = None if ids is None else {str(i) for i in ids}
    n = 0
    for approval_id, source_id, expires in rows:
        if wanted is not None and source_id not in wanted:
            continue
        if source_id.split(":", 1)[0] in spare:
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
                           "WHERE source_kind NOT IN (?, ?, ?)", _PRODUCED)}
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
       "이중 기록이 놓쳐 sync 가 메운 전이 {n}건:": "{n} transitions the dual-write missed and a sync filled in:",
       "{kind}: {mode} 표시로 바꿈": "{kind}: now shown from {mode}",
       "{kind}: 원장 표시로 바꾸지 않음 — 원본과 다름 (원본 {source}·원장 {ledger}건, 상태 다름 {states}건, "
       "누락률 {rate}). 고치지 않음": "{kind}: not switched to the ledger — it differs from the source "
       "(source {source}, ledger {ledger}, state mismatches {states}, missing-event rate {rate}). Nothing was fixed",
       "측정 안 됨": "not measured",
       "{rate} (최근 {days}일)": "{rate} (last {days} days)",
       "표시 소스": "presentation", "열린 승인 없음": "no open approvals"}


def items(conn: sqlite3.Connection) -> list[dict]:
    cur = conn.execute("SELECT id, source_kind, source_id, subject, scope, risk, requested_by, created_at, shown_at, "
                       "expires_at, state, decided_at, actor_ref, receipt_ref FROM approval")
    names = [d[0] for d in cur.description]
    rows = [dict(zip(names, r)) for r in cur.fetchall()]
    return sorted(rows, key=lambda r: (_ORDER.get(r["state"], len(STATES)), -(r["created_at"] or 0)))


# ---------- M2c: inbox presentation, one source at a time ----------
# The mode only chooses which rows the run list, /pending and the task board *show*. Every click, code and grant is
# still checked by the source process against its own pending request (decision 1), and every legacy write and
# dual-write continues in both modes, so switching back to legacy needs no repair. The mode lives in the `setting`
# table: a forged value changes what is shown, never what is authorized.
MODE_KEY = "approval_inbox_{kind}"


def mode(conn: sqlite3.Connection, kind: str) -> str:
    row = conn.execute("SELECT value FROM setting WHERE key = ?", (MODE_KEY.format(kind=kind),)).fetchone()
    return LEDGER if row and row[0] == LEDGER else LEGACY


def modes(conn: sqlite3.Connection) -> dict[str, str]:
    return {k: mode(conn, k) for k in KINDS}


def _aged_out(kind: str, state: str | None, created, now: float) -> bool:
    """A closed remote ledger row whose source the legacy clean-up deleted: history, not drift."""
    return (kind == REMOTE and state not in _OPEN and created is not None and created < now - REMOTE_RETENTION)


# The missing-event rate counts only transitions inside this recent window (setting, days; default 7, the same span
# as CATCH_UP_WINDOW). A miss from a past deployment problem (2026-12-06: listen ran old code without the dual-write)
# then stops blocking the gate once a clean window has passed; count and state checks are not windowed.
GATE_WINDOW_KEY = "approval_gate_window_days"
GATE_WINDOW_DAYS = 7


def gate_window_days(conn: sqlite3.Connection) -> float:
    row = conn.execute("SELECT value FROM setting WHERE key = ?", (GATE_WINDOW_KEY,)).fetchone()
    try:
        days = float(row[0]) if row else GATE_WINDOW_DAYS
    except (TypeError, ValueError):
        return GATE_WINDOW_DAYS
    return days if 0 < days < float("inf") else GATE_WINDOW_DAYS


def comparison(conn: sqlite3.Connection, now: float | None = None) -> dict[str, dict]:
    """Per source: counts, state mismatches and the missing-event rate (docs/design/m2.md, Migration).
    missing_event_rate = transitions of that source inside the recent window (gate_window_days) a catch-up sync had
    to append / all its transitions inside that window (later imports into a seeded ledger count too, see sync).
    measured: the source has a catch-up (CATCH_UP_KINDS); without one the rate could never rise, so it is None and
    the source is not ready. ready: measured, no count difference, no state mismatch and a rate of 0. Reads only."""
    now = time.time() if now is None else now
    days = gate_window_days(conn)
    since = now - days * 86400
    diff = mismatches(conn, now)
    caught = {}
    for c in caught_by_sync(conn):
        if c["at"] is not None and c["at"] > since:
            caught[c["source_kind"]] = caught.get(c["source_kind"], 0) + 1
    totals = dict(conn.execute("SELECT a.source_kind, COUNT(*) FROM approval_transition t JOIN approval a "
                               "ON a.id = t.approval_id WHERE t.at > ? GROUP BY a.source_kind", (since,)).fetchall())
    out = {}
    for kind in KINDS:
        has_source = kind != CODEX  # codex items have no legacy table: only the rate applies
        present = {i["source_id"] for i in _source_items(conn, kind)} if has_source else set()
        # an aged-out row is history only once the legacy clean-up really deleted its source (#176 review 6)
        ledger = [r for r in conn.execute("SELECT source_id, state, created_at FROM approval WHERE source_kind = ?",
                                          (kind,))
                  if r[0] in present or not _aged_out(kind, r[1], r[2], now)]
        mine = [m for m in diff if m["source_kind"] == kind]
        total = totals.get(kind, 0)
        measured = kind in CATCH_UP_KINDS
        rate = (caught.get(kind, 0) / total if total else 0.0) if measured else None
        entry = {"source_count": len(present) if has_source else None,
                 "ledger_count": len(ledger),
                 "state_mismatches": sum(1 for m in mine if m["ledger_state"] and m["source_state"]),
                 "missing_in_ledger": sum(1 for m in mine if not m["ledger_state"]),
                 "missing_in_source": sum(1 for m in mine if not m["source_state"]),
                 "missing_event_rate": rate, "measured": measured, "window_days": days}
        counts_match = not has_source or entry["source_count"] == entry["ledger_count"]
        entry["ready"] = measured and counts_match and not mine and rate == 0
        out[kind] = entry
    return out


def switch(conn: sqlite3.Connection, kind: str, new_mode: str, now: float | None = None) -> tuple[bool, dict]:
    """Change one source's presentation. Going to ledger needs a clean comparison for that source; a refusal repairs
    nothing. Going back to legacy is always allowed. Commit is the caller's. (switched, that source's comparison)"""
    if kind not in KINDS or new_mode not in MODES:
        raise ValueError(f"unknown approval source or mode: {kind} {new_mode}")
    report = comparison(conn, now)[kind]
    if new_mode == LEDGER and not report["ready"]:
        return False, report
    conn.execute("INSERT INTO setting (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (MODE_KEY.format(kind=kind), new_mode))
    return True, report


def sort_key(r: dict):
    return (_ORDER.get(r["state"], len(STATES)), -(r["created_at"] or 0))


def open_items(conn: sqlite3.Connection, kind: str, source_mode: str | None = None) -> list[dict]:
    """Open (requested/presented) items of one source as its selected presentation shows them, in inbox order.
    ledger: the ledger rows. legacy: the source rows projected on the fly (nothing written). Codex has no legacy
    inbox: its legacy presentation is the bridge's own card."""
    source_mode = source_mode or mode(conn, kind)
    if source_mode == LEDGER:
        rows = [r for r in items(conn) if r["source_kind"] == kind and r["state"] in _OPEN]
    elif kind == CODEX:
        rows = []
    else:
        rows = [{k: v for k, v in i.items() if k != "at"} for i in _source_items(conn, kind) if i["state"] in _OPEN]
    return sorted(rows, key=sort_key)


def inbox(conn: sqlite3.Connection, now: float | None = None) -> dict:
    """`stoner approval inbox --json`: every source's mode, the open items each presentation shows (one ordering for
    the task board and Telegram), and the per-source comparison that gates a switch. Reads only."""
    selected = modes(conn)
    listed = sorted((i for k in KINDS for i in open_items(conn, k, selected[k])), key=sort_key)
    return {"sources": selected, "items": listed, "comparison": comparison(conn, now)}


def line(item: dict, who: str | None = None) -> str:
    """One inbox line, the same on the task board, /pending and the run list: what, from whom, risk and deadline."""
    parts = [f"{item['source_kind']} #{item['source_id']}", item.get("subject") or "-"]
    if who:
        parts.append(who)
    if item.get("risk"):
        parts.append(f"risk {item['risk']}")
    if item.get("expires_at"):
        parts.append("~" + time.strftime("%H:%M", time.localtime(item["expires_at"])))
    return " · ".join(parts)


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


def inbox_main(as_json: bool) -> None:
    """`stoner approval inbox [--json]`: reads only."""
    import json
    from stoner import i18n, store
    t = i18n.translator(_EN)
    conn = store.connect()
    try:
        data = inbox(conn)
    finally:
        conn.close()
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    print(t("표시 소스") + ": " + " · ".join(f"{k} {m}" for k, m in data["sources"].items()))
    print("\n".join(line(i) for i in data["items"]) or t("열린 승인 없음"))


def source_main(kind: str, new_mode: str) -> int:
    """`stoner approval source KIND ledger|legacy`: 0 when switched, 1 when the comparison refused it."""
    from stoner import i18n, store
    t = i18n.translator(_EN)
    conn = store.connect()
    try:
        with conn:
            ok, report = switch(conn, kind, new_mode)
    finally:
        conn.close()
    if ok:
        print(t("{kind}: {mode} 표시로 바꿈", kind=kind, mode=new_mode))
        return 0
    print(t("{kind}: 원장 표시로 바꾸지 않음 — 원본과 다름 (원본 {source}·원장 {ledger}건, 상태 다름 {states}건, "
            "누락률 {rate}). 고치지 않음", kind=kind, source=report["source_count"] if report["source_count"]
            is not None else "-", ledger=report["ledger_count"], states=report["state_mismatches"],
            rate=t("측정 안 됨") if report["missing_event_rate"] is None
            else t("{rate} (최근 {days}일)", rate=f"{report['missing_event_rate']:.0%}", days=f"{report['window_days']:g}")))
    return 1
