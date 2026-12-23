"""M6 `stoner health`: handoff·approval·run·wake·guard health for one local-calendar week (docs/design/m6.md).

Observations are small versioned `event_log` rows (`health.v1.<kind>`) holding only identifiers, timestamps and fixed metric
fields — never message bodies, command text or approval codes. Writing one never blocks the action it describes.
Readers deduplicate by the payload `id` because mixed-version producers can replay the same observation.
The CLI and the weekly report share `build` and the window from `digest.period`."""
import json
import sqlite3
import statistics
import time
from collections import Counter, defaultdict
from datetime import date, datetime
from uuid import uuid4

from stoner import i18n

PREFIX = "health.v1."
STARTED = PREFIX + "collection_started"
FIRST_ACCEPTANCE = PREFIX + "first_acceptance"
WAKE_ATTEMPT = PREFIX + "wake_attempt"
OWNER_TRANSITION = PREFIX + "owner_transition"
DISPATCHER_LEFT = PREFIX + "dispatcher_left"  # a session that gave up the dispatcher role (ingress.former_dispatchers)
GUARD_PROMPT = PREFIX + "guard_prompt"
GUARD_LABEL = PREFIX + "guard_label"
STALE_WRITE = PREFIX + "stale_write"  # M1c: a refused write of a superseded or expired assignment (assignment.py)
# M2b: one row per managed Codex turn with ledger write counts (events, deferred, failed_writes, dropped).
# The missing-event rate M2c compares for the codex source; not yet shown by `stoner health`.
APPROVAL_LEDGER_WRITE = PREFIX + "approval_ledger_write"
# metric → observation kinds whose earliest row also proves collection was on
METRICS = {"handoffs": (FIRST_ACCEPTANCE,), "wake": (WAKE_ATTEMPT,), "reassignments": (OWNER_TRANSITION,),
           "guard": (GUARD_PROMPT, GUARD_LABEL), "stale_writes": (STALE_WRITE,)}
OPEN_ASK_DONE = ("cancelled", "timeout", "skipped", "failed", "stale")
RUN_FAILED = ("failed", "error", "lost")
OBSERVATION_ID_WINDOW = 7 * 86400

_EN = {
    "건강 지표 {label}": "health {label}",
    "handoff   보냄 {n} · 미수락 {u} · 첫 수락 {d}": "handoffs  submitted {n} · unaccepted {u} · first acceptance {d}",
    "실행      만료 {e} · 실행 실패 {f}": "runs      expired {e} · execution failures {f}",
    "승인 {src:<9} 결정 {d} · 열림 {n}{oldest}": "approval {src:<9} decision {d} · open {n}{oldest}",
    " (가장 오래 {s})": " (oldest {s})",
    "담당 변경  {n}{cov}": "reassign  {n}{cov}",
    "깨우기    실패 {f} · 보류 {n}{cov}": "wake      failed {f} · deferred {n}{cov}",
    "  실패 분해  {counts}": "  failures  {counts}",
    "사유 미기록": "reason unrecorded",
    "guard     확인창 {p} · 오탐 표시 {fp} (표시 명령은 후속){cov}":
        "guard     prompts {p} · false-positive labels {fp} (labeling command is a follow-up){cov}",
    "지난 배정  거부 {s} · 만료 {e} · 보류 회신 {h}{cov}": "stale     refused {s} · expired {e} · held replies {h}{cov}",
    "측정 안 됨": "unmeasured", " · {date} 부터 계측": " · instrumented since {date}",
    "중앙값 {med} · 최대 {max} (표본 {n})": "median {med} · max {max} (n={n})", "표본 없음": "no samples",
}
t = i18n.translator(_EN)


# ---------- 기록 (실패해도 원래 동작은 계속) ----------

def observe(conn: sqlite3.Connection, kind: str, payload: dict, now: float, source: str = "health") -> bool:
    """관측 한 줄. 같은 id 가 이미 있으면 다시 쓰지 않음. 실패(잠금·trigger·옛 DB)는 삼키고 False — 전달·수락을 막지 않음."""
    try:
        conn.execute("SAVEPOINT health_observe")
    except sqlite3.Error:
        return False
    try:
        conn.execute(
            "INSERT INTO event_log (ts, kind, summary, payload, source) SELECT ?, ?, ?, ?, ? WHERE NOT EXISTS "
            "(SELECT 1 FROM event_log WHERE kind = ? AND ts >= ? AND json_extract(payload, '$.id') = ?)",
            (now, kind, kind, json.dumps(payload, separators=(",", ":")), source, kind, now - OBSERVATION_ID_WINDOW,
             str(payload["id"])))
        conn.execute("RELEASE health_observe")
        return True
    except sqlite3.Error:
        try:
            conn.execute("ROLLBACK TO health_observe")
            conn.execute("RELEASE health_observe")
        except sqlite3.Error:
            pass
        return False


def record_wake(conn, session: str, engine: str, transport: list[str], outcome: str, reason: str | None,
                now: float, *, source: str, event_id: str | None = None) -> None:
    """A transport result. Queue acceptance and prompt submission alone do not prove message pickup."""
    try:
        if event_id is not None and conn.execute(
            "SELECT 1 FROM event_log WHERE kind = ? AND ts >= ? AND json_extract(payload, '$.id') = ? LIMIT 1",
            (WAKE_ATTEMPT, now - OBSERVATION_ID_WINDOW, event_id),
        ).fetchone():
            return
        # The listener allows long lock waits for its own writes. Wake telemetry must yield to an active writer.
        timeout, = conn.execute("PRAGMA busy_timeout").fetchone()
        conn.execute("PRAGMA busy_timeout = 0")
        try:
            # Keep observe's conditional insert to deduplicate concurrent producers after the read above.
            observe(conn, WAKE_ATTEMPT, {
                "id": event_id or uuid4().hex, "session": session, "adapter": engine, "engine": engine,
                "transport": transport, "outcome": outcome, "reason": reason,
            }, now, source=source)
        finally:
            conn.execute(f"PRAGMA busy_timeout = {timeout}")
    except sqlite3.Error:
        pass


def mark_started(conn: sqlite3.Connection, now: float) -> None:
    """이 DB 에서 계측을 켠 시각 (첫 관측과 별개). ensure_started 가 DB 마다 한 번 부름 — 지표마다 처음 한 줄만 남김."""
    for metric in METRICS:
        try:
            if not conn.execute("SELECT 1 FROM event_log WHERE kind = ? AND json_extract(payload, '$.metric') = ? "
                                "LIMIT 1", (STARTED, metric)).fetchone():
                observe(conn, STARTED, {"id": f"{metric}:v1", "metric": metric}, now, source="schema")
        except sqlite3.Error:
            return


STARTED_SETTING = "health_v1_started"


def ensure_started(conn: sqlite3.Connection, now: float) -> None:
    """연결할 때마다 부름: setting 한 줄(기본 키)만 보고, 없을 때 한 번 계측 시작 표시를 남김. 실패해도 연결은 그대로."""
    try:
        if conn.execute("SELECT 1 FROM setting WHERE key = ?", (STARTED_SETTING,)).fetchone():
            return
        with conn:
            mark_started(conn, now)
            conn.execute("INSERT OR IGNORE INTO setting (key, value) VALUES (?, ?)", (STARTED_SETTING, repr(now)))
    except sqlite3.Error:
        pass


# ---------- 읽기 ----------

def _num(x):
    if x is None:
        return None
    x = round(float(x), 3)
    return int(x) if x.is_integer() else x


def _dist(values: list[float]) -> dict:
    return {"samples": len(values), "median": _num(statistics.median(values)) if values else None,
            "max": _num(max(values)) if values else None}


def _rate(part: int, whole: int):
    return part / whole if whole else None


def _observations(conn, kind: str, start: float, end: float) -> dict[str, tuple[float, dict]]:
    """id → (처음 본 시각, payload). 같은 id 가 여러 번 기록돼도 하나."""
    seen: dict[str, tuple[float, dict]] = {}
    for ts, payload in conn.execute("SELECT ts, payload FROM event_log WHERE ts >= ? AND ts < ? AND kind = ? "
                                    "ORDER BY ts", (start, end, kind)):
        try:
            data = json.loads(payload or "")
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("id") is not None and str(data["id"]) not in seen:
            seen[str(data["id"])] = (ts, data)
    return seen


def _coverage(conn, metric: str, start: float, end: float) -> dict:
    kinds = METRICS[metric]
    row = conn.execute(
        f"SELECT MIN(ts) FROM event_log WHERE ts < ? AND ((kind = ? AND json_extract(payload, '$.metric') = ?) "
        f"OR kind IN ({','.join('?' * len(kinds))}))", (end, STARTED, metric, *kinds)).fetchone()
    first = row[0] if row else None
    if first is None:
        return {"coverage": "unmeasured", "first_instrumented_date": None}
    return {"coverage": "full" if first <= start else "partial",
            "first_instrumented_date": datetime.fromtimestamp(first).date().isoformat()}


def _handoffs(conn, start: float, end: float, now: float) -> dict:
    cohort = conn.execute("SELECT id, created_at, state FROM message WHERE kind = 'handoff' AND created_at >= ? "
                          "AND created_at < ?", (start, end)).fetchall()
    accepted = _observations(conn, FIRST_ACCEPTANCE, start, now + 1)
    delays = [accepted[mid][0] - at for mid, at, _ in cohort if mid in accepted]
    return {"submitted": len(cohort), "unaccepted": sum(1 for *_, state in cohort if state == "submitted"),
            "first_acceptance_seconds": _dist(delays), **_coverage(conn, "handoffs", start, end)}


def _runs(conn, start: float, end: float) -> dict:
    rows = conn.execute("SELECT state, started_at, exit_code FROM user_run WHERE created_at >= ? AND created_at < ?",
                        (start, end)).fetchall()
    started = [(state, code) for state, at, code in rows if at is not None]
    failures = sum(1 for state, code in started if state in RUN_FAILED or (code or 0) != 0)
    expired = sum(1 for state, *_ in rows if state == "expired")
    return {"registered": len(rows), "expired": expired, "expiry_rate": _rate(expired, len(rows)),
            "started": len(started), "execution_failures": failures, "failure_rate": _rate(failures, len(started))}


def _approval(rows: list[tuple[float, float | None, bool]], now: float) -> dict:
    """(처음 보인 시각, 결정 시각, 아직 열림). 결정 시간과 열린 나이를 따로."""
    open_at = [shown for shown, decided, is_open in rows if decided is None and is_open]
    return {"decision_seconds": _dist([decided - shown for shown, decided, _ in rows if decided is not None]),
            "open_count": len(open_at), "oldest_open_seconds": _num(now - min(open_at)) if open_at else None}


def _approvals(conn, start: float, end: float, now: float) -> dict:
    asks = conn.execute("SELECT sent_at, answered_at, state FROM remote_ask WHERE kind = 'permission' "
                        "AND sent_at >= ? AND sent_at < ?", (start, end)).fetchall()
    runs = conn.execute("SELECT announced_at, approved_at, state FROM user_run WHERE announced_at >= ? "
                        "AND announced_at < ?", (start, end)).fetchall()
    return {"remote_ask": _approval([(s, a, st not in OPEN_ASK_DONE) for s, a, st in asks], now),
            "user_run": _approval([(s, a, st == "announced") for s, a, st in runs], now)}


def _wake(conn, start: float, end: float) -> dict:
    events = _observations(conn, WAKE_ATTEMPT, start, end)
    failed_by_engine = defaultdict(Counter)
    deferred = failed = 0
    for _, payload in events.values():
        if payload.get("outcome") == "deferred":
            deferred += 1
        elif payload.get("outcome") == "failed":
            failed += 1
            engine = payload.get("engine") or payload.get("adapter")
            if engine not in ("claude", "codex", "gemini"):
                engine = "unknown"
            reason = payload.get("reason")
            failed_by_engine[engine][reason if isinstance(reason, str) and reason else "unrecorded"] += 1
    attempts = len(events) - deferred
    return {"attempts": attempts, "failed": failed, "deferred": deferred, "failure_rate": _rate(failed, attempts),
            "failed_by_engine": {engine: dict(counts) for engine, counts in sorted(failed_by_engine.items())},
            **_coverage(conn, "wake", start, end)}


def _guard(conn, start: float, end: float, now: float) -> dict:
    prompts = _observations(conn, GUARD_PROMPT, start, end)
    labels = _observations(conn, GUARD_LABEL, start, now + 1)
    false_pos = {str(p.get("prompt_id")) for _, p in labels.values()
                 if p.get("label") == "false_positive" and str(p.get("prompt_id")) in prompts}
    return {"prompts": len(prompts), "false_positives": len(false_pos), **_coverage(conn, "guard", start, end)}


def _stale_writes(conn, start: float, end: float) -> dict:
    """M1c: writes refused because the writer's assignment was superseded (stale) or its lease ran out
    (expired), and late replies kept for review (held)."""
    seen = [p.get("outcome") for _, p in _observations(conn, STALE_WRITE, start, end).values()]
    return {"stale": seen.count("stale"), "expired": seen.count("expired"), "held": seen.count("held"),
            **_coverage(conn, "stale_writes", start, end)}


def build(conn: sqlite3.Connection, start: float, end: float, label: str, now: float) -> dict:
    """[start, end) 지역 달력 구간. CLI 와 주간 report 가 같이 씀."""
    owners = _observations(conn, OWNER_TRANSITION, start, end)
    return {"start": start, "end": end, "label": label,
            "handoffs": _handoffs(conn, start, end, now),
            "runs": _runs(conn, start, end),
            "approvals": _approvals(conn, start, end, now),
            "reassignments": {"count": len(owners), **_coverage(conn, "reassignments", start, end)},
            "wake": _wake(conn, start, end),
            "guard": _guard(conn, start, end, now),
            "stale_writes": _stale_writes(conn, start, end)}


# ---------- 출력 ----------

def _secs(x) -> str:
    if x is None:
        return "-"
    x = float(x)
    return f"{x:.0f}s" if x < 120 else f"{x / 60:.0f}m" if x < 7200 else f"{x / 3600:.1f}h"


def _frac(part: int, whole: int) -> str:
    return f"{part}/{whole} ({part / whole:.0%})" if whole else f"{part}/0 (-)"


def _d(dist: dict) -> str:
    if not dist["samples"]:
        return t("표본 없음")
    return t("중앙값 {med} · 최대 {max} (표본 {n})", med=_secs(dist["median"]), max=_secs(dist["max"]),
             n=str(dist["samples"]))


def _cov(section: dict) -> str:
    if section["coverage"] == "unmeasured":
        return f" [{t('측정 안 됨')}]"
    if section["coverage"] == "partial":
        return t(" · {date} 부터 계측", date=section["first_instrumented_date"])
    return ""


def render_text(data: dict) -> str:
    h, r, a = data["handoffs"], data["runs"], data["approvals"]
    lines = [t("건강 지표 {label}", label=data["label"]),
             t("handoff   보냄 {n} · 미수락 {u} · 첫 수락 {d}", n=str(h["submitted"]), u=str(h["unaccepted"]),
               d=_d(h["first_acceptance_seconds"])) + _cov(h),
             t("실행      만료 {e} · 실행 실패 {f}", e=_frac(r["expired"], r["registered"]),
               f=_frac(r["execution_failures"], r["started"]))]
    for src, ap in a.items():
        oldest = t(" (가장 오래 {s})", s=_secs(ap["oldest_open_seconds"])) if ap["open_count"] else ""
        lines.append(t("승인 {src:<9} 결정 {d} · 열림 {n}{oldest}", src=src, d=_d(ap["decision_seconds"]),
                       n=str(ap["open_count"]), oldest=oldest))
    lines.append(t("담당 변경  {n}{cov}", n=str(data["reassignments"]["count"]), cov=_cov(data["reassignments"])))
    w = data["wake"]
    lines.append(t("깨우기    실패 {f} · 보류 {n}{cov}", f=_frac(w["failed"], w["attempts"]),
                   n=str(w["deferred"]), cov=_cov(w)))
    failures = [f"{engine} {t('사유 미기록') if reason == 'unrecorded' else reason} {count}"
                for engine, counts in w["failed_by_engine"].items() for reason, count in sorted(counts.items())]
    if failures:
        lines.append(t("  실패 분해  {counts}", counts=" · ".join(failures)))
    g = data["guard"]
    lines.append(t("guard     확인창 {p} · 오탐 표시 {fp} (표시 명령은 후속){cov}", p=str(g["prompts"]), fp=str(g["false_positives"]),
                   cov=_cov(g)))
    s = data["stale_writes"]
    lines.append(t("지난 배정  거부 {s} · 만료 {e} · 보류 회신 {h}{cov}", s=str(s["stale"]), e=str(s["expired"]),
                   h=str(s["held"]), cov=_cov(s)))
    return "\n".join(lines) + "\n"


def run(day: date, prev: bool, fmt: str) -> dict:
    from stoner import digest, store
    start, end, label = digest.period("weekly", day, prev)
    conn = store.connect()
    try:
        data = build(conn, start, end, label, time.time())
    finally:
        conn.close()
    print(json.dumps(data, ensure_ascii=False, indent=2) if fmt == "json" else render_text(data), end="\n" if fmt == "json" else "")
    return data
