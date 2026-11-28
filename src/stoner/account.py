"""Claude 계정 문제(로그인 만료·사용 한도) 감지 → 채널에 1회 알림, 풀리면 1회 (docs/spec/account-v1.md).

계정 공통이라 세션마다 알리지 않고 종류(kind)마다 한 건만 둠.
- hook: Claude `StopFailure`(API 오류로 턴이 끝남) → record_failure. 이때 쉬는 세션 깨우기 대기자(Stop hook)도 안 뜸
- listen: `claude auth status --json` 을 주기적으로 봐서 만료 전 미리 알림·만료 즉시 감지, 풀림 판정
"""
import json
import os
import shutil
import sqlite3
import subprocess
import time
from datetime import datetime
from pathlib import Path

from stoner import i18n, store

_EN = {
    "로그인 만료": "Login expired",
    "사용 한도": "Usage limit",
    "⚠️ [{label}] Claude 세션이 멈춤 ({at}, {who})": "⚠️ [{label}] Claude sessions stopped ({at}, {who})",
    "컴퓨터에서 /login 필요. 그동안 온 메시지는 보관했다가 로그인 뒤 처리":
        "Run /login on the computer. Messages that arrive meanwhile are kept and handled after login",
    "한도가 풀리거나 늘어날 때까지 처리 못 함. 그동안 온 메시지는 보관":
        "Nothing can run until the limit resets or is raised. Messages that arrive meanwhile are kept",
    "✅ [{label}] 풀림 ({at}). 멈춘 동안 {min}분": "✅ [{label}] resolved ({at}). Stopped for {min} min",
    "밀린 메시지가 있는 세션 깨움: {who}": "Woke sessions with pending messages: {who}",
    "⏰ Claude 로그인이 {at} 에 만료됨 ({left} 남음). 미리 /login 해 두면 멈추지 않음":
        "⏰ Claude login expires at {at} ({left} left). Run /login beforehand to avoid a stop",
    "⚠️ 로그인 만료 상태 — 컴퓨터에서 /login 하면 이 메시지부터 처리 (#{id})":
        "⚠️ Login expired — this message is kept and handled after /login on the computer (#{id})",
    "⚠️ 사용 한도에 걸린 상태 — 한도가 풀리면 처리 (#{id})":
        "⚠️ Usage limit reached — this message is kept and handled once the limit resets (#{id})",
    "외 {n}": "+{n}",
    "{h}시간": "{h}h",
    "{m}분": "{m}m",
    "claude auth status 로 로그인 만료를 확인하는 주기 (초, 0 이면 끔. 막힌 동안은 30초)":
        "How often to check login expiry with claude auth status (sec, 0 = off; every 30 sec while blocked)",
    "로그인 만료 이만큼 전에 미리 알림 (시간, 0 이면 끔)": "Warn this long before login expiry (hours, 0 = off)",
}
t = i18n.translator(_EN)

# StopFailure error → 종류. 그 밖(overloaded·server_error·max_output_tokens 등)은 잠깐이거나 그 턴만의 문제라 안 봄
KINDS = {
    "authentication_failed": "login", "oauth_org_not_allowed": "login", "cloud_credential_error": "login",
    "verification_required": "login",
    "rate_limit": "limit", "billing_error": "limit", "account_on_hold": "limit",
}
BLOCKING = ("login", "limit")
EXPIRING = "expiring"          # 만료 전 미리 알림 (막힌 상태 아님)
LABELS = {"login": "로그인 만료", "limit": "사용 한도"}

SETTINGS = {
    "account_status_sec": (300.0, "claude auth status 로 로그인 만료를 확인하는 주기 (초, 0 이면 끔. 막힌 동안은 30초)"),
    "login_warn_hours": (24.0, "로그인 만료 이만큼 전에 미리 알림 (시간, 0 이면 끔)"),
}
BLOCKED_STATUS_SEC = 30        # 로그인이 막힌 동안 풀렸는지 확인하는 주기
STATUS_AT = "account_status_at"
STATUS_BAD = "account_status_bad"     # 마지막으로 본 만료·로그아웃 claude auth status 결과 (정상이면 빈 값)
# 세션 정상 응답으로 풀렸는데 claude auth status 는 그대로인 결과. 데스크톱 앱처럼 CLI 로그인과 별개 인증을 쓰는
# 세션만 돌면 CLI 는 계속 로그아웃이라, 이 결과로 다시 알리면 알림·풀림이 확인 주기마다 반복됨
STATUS_STALE = "account_status_stale"
SCAN_AT = "account_scan_at"
RESOLVED_AT = "account_resolved_at"   # 마지막으로 풀린 시각 (dispatcher 재촉·알림이 막힌 동안을 빼고 셈)
DETAIL_MAX = 300
TAIL_MAX = 2 * 1024 * 1024     # 풀림 판정 때 transcript 를 이만큼만 읽음
OTHERS_MAX = 10                # 멈춘 세션 말고 더 볼 최근 세션 수 (막힌 동안 30초마다)
OTHERS_TAIL = 256 * 1024


def setting(conn: sqlite3.Connection, key: str) -> float:
    default = SETTINGS[key][0]
    raw = store.get_setting(conn, key, "")
    try:
        return max(0.0, float(raw)) if raw else default
    except ValueError:
        return default


def blocked(conn: sqlite3.Connection) -> str | None:
    """지금 막혀 있으면 그 종류 (login 이 우선)."""
    kinds = {r[0] for r in conn.execute("SELECT kind FROM account_issue WHERE kind IN ('login', 'limit')")}
    return next((k for k in BLOCKING if k in kinds), None)


def tracks_session(conn: sqlite3.Connection, sid: str | None) -> bool:
    """The stored account state applies to Claude, including the default dispatcher."""
    if sid is None:
        return True
    row = conn.execute("SELECT agent FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    if row:
        return row[0] == "claude"
    return conn.execute("SELECT 1 FROM codex_launch WHERE launch_id = ?", (sid,)).fetchone() is None


def resolved_at(conn: sqlite3.Connection) -> float:
    try:
        return float(store.get_setting(conn, RESOLVED_AT, "") or 0)
    except ValueError:
        return 0.0


def notice(kind: str, msg_id: str) -> str:
    """막힌 동안 들어온 채널 메시지에 바로 다는 답."""
    if kind == "login":
        return t("⚠️ 로그인 만료 상태 — 컴퓨터에서 /login 하면 이 메시지부터 처리 (#{id})", id=msg_id)
    return t("⚠️ 사용 한도에 걸린 상태 — 한도가 풀리면 처리 (#{id})", id=msg_id)


def _sessions(raw: str | None) -> dict:
    try:
        return json.loads(raw or "{}")
    except ValueError:
        return {}


def _size(path: str | None) -> int:
    try:
        return os.path.getsize(path) if path else 0
    except OSError:
        return 0


def upsert(conn: sqlite3.Connection, kind: str, now: float, error: str | None = None, detail: str | None = None,
           sid: str | None = None, transcript: str | None = None, expires_at: str | None = None) -> bool:
    """문제 기록. 이미 있으면 세션만 더함. 새로 생겼으면 True."""
    row = conn.execute("SELECT sessions FROM account_issue WHERE kind = ?", (kind,)).fetchone()
    sessions = _sessions(row[0]) if row else {}
    if sid and sid not in sessions:
        # 이 위치 뒤에 정상 응답·로그인 성공이 생기면 풀린 것
        sessions[sid] = [transcript, _size(transcript)]
    if row:
        conn.execute("UPDATE account_issue SET last_at = ?, sessions = ? WHERE kind = ?",
                     (now, json.dumps(sessions), kind))
        return False
    conn.execute("INSERT INTO account_issue (kind, error, detail, since, last_at, sessions, expires_at) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (kind, error, (detail or "")[:DETAIL_MAX] or None, now, now, json.dumps(sessions), expires_at))
    return True


def record_failure(conn: sqlite3.Connection, sid: str, payload: dict, now: float) -> str | None:
    """StopFailure hook. 계정 문제면 기록하고 종류 반환."""
    kind = KINDS.get(str(payload.get("error") or ""))
    if not kind:
        return None
    detail = payload.get("last_assistant_message") or payload.get("error_details")
    with conn:
        upsert(conn, kind, now, str(payload.get("error")), str(detail) if detail else None, sid,
               payload.get("transcript_path"))
        if kind == "login":  # listen 이 다음 회차에 바로 auth status 를 봐서 다시 로그인 전 만료 시각을 남기게
            store.set_setting(conn, STATUS_AT, "0")
    return kind


# ---------- claude auth status ----------

def _claude() -> str | None:
    for c in (shutil.which("claude"), "/opt/homebrew/bin/claude", str(Path.home() / ".local/bin/claude")):
        if c and os.access(c, os.X_OK):
            return c
    return None


def auth_status() -> dict | None:
    """`claude auth status --json` (토큰은 안 나옴). 못 읽으면 None."""
    exe = _claude()
    if not exe:
        return None
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_CODE_", "CLAUDECODE"))}
    try:
        out = subprocess.run([exe, "auth", "status", "--json"], capture_output=True, text=True, timeout=20,
                             env=env, stdin=subprocess.DEVNULL)
        data = json.loads(out.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return {"logged_in": bool(data.get("loggedIn")), "expires_at": data.get("loginExpiresAt")}


def _ts(iso: str | None) -> float | None:
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() if iso else None
    except ValueError:
        return None


# ---------- 풀림 판정 ----------

def _recovered_in(path: str | None, offset: int, since: float, tail: int = TAIL_MAX, strict: bool = False) -> bool:
    """기록 위치(offset) 뒤, since 보다 늦은 오류 아닌 assistant 응답이나 /login 성공이 있으면 True.
    strict(멈춘 세션이 아닌 다른 세션): 기록 위치를 모르므로 시각이 있는 줄만 봄."""
    if not path:
        return False
    try:
        with open(path, "rb") as f:
            size = f.seek(0, 2)
            if size <= offset:
                return False
            f.seek(max(offset, size - tail))
            lines = f.read().splitlines()
    except OSError:
        return False
    for raw in lines:
        if b'"assistant"' not in raw and b"Login successful" not in raw:
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        ts = _ts(d.get("timestamp"))
        if (ts is None and strict) or (ts is not None and ts <= since):
            continue
        if d.get("type") == "assistant" and not d.get("isApiErrorMessage"):
            return True
        if d.get("type") == "user" and "<local-command-stdout>Login successful" in json.dumps(d, ensure_ascii=False):
            return True
    return False


def transcript_of(sid: str) -> str | None:
    """Claude transcript 위치 (~/.claude/projects/<cwd>/<id>.jsonl)."""
    found = list((Path.home() / ".claude" / "projects").glob(f"*/{sid}.jsonl"))
    return str(found[0]) if found else None


def _others_recovered(conn, row: dict, sessions: dict) -> bool:
    """멈춘 세션이 아닌 곳(다른 탭에서 /login, 새 세션)에서 정상 응답이 났는지. 멈춘 뒤 hook 활동이 있던 Claude 세션만."""
    sids = [r[0] for r in conn.execute(
        "SELECT session_id FROM agent_session WHERE agent = 'claude' AND ended_at IS NULL AND last_seen_at > ? "
        "ORDER BY last_seen_at DESC LIMIT ?", (row["since"], OTHERS_MAX)) if r[0] not in sessions]
    return any(_recovered_in(transcript_of(s), 0, row["last_at"], OTHERS_TAIL, strict=True) for s in sids)


def _at(ts: float) -> str:
    return time.strftime("%H:%M", time.localtime(ts))


def _left(sec: float) -> str:
    return t("{h}시간", h=int(sec // 3600)) if sec >= 3600 else t("{m}분", m=max(1, int(sec // 60)))


def _who(conn, sessions: dict) -> str:
    if not sessions:
        return "claude auth status"
    names = []
    for sid in sessions:
        row = conn.execute("SELECT title FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
        names.append(f"{row[0]} ({sid[:8]})" if row and row[0] else sid[:8])
    return names[0] + (" " + t("외 {n}", n=len(names) - 1) if len(names) > 1 else "")


def alert_text(conn, kind: str, row: dict) -> str:
    head = t("⚠️ [{label}] Claude 세션이 멈춤 ({at}, {who})", label=t(LABELS[kind]), at=_at(row["since"]),
             who=_who(conn, _sessions(row["sessions"])))
    tail = t("컴퓨터에서 /login 필요. 그동안 온 메시지는 보관했다가 로그인 뒤 처리") if kind == "login" else \
        t("한도가 풀리거나 늘어날 때까지 처리 못 함. 그동안 온 메시지는 보관")
    detail = row.get("detail")
    return "\n".join([head] + ([detail] if detail and kind == "limit" else []) + [tail])


def _rows(conn) -> list[dict]:
    cur = conn.execute("SELECT kind, error, detail, since, last_at, sessions, expires_at, alerted_at FROM account_issue")
    return [dict(zip([c[0] for c in cur.description], r)) for r in cur.fetchall()]


def check(conn: sqlite3.Connection, now: float, send, status=auth_status) -> list[str]:
    """한 회차 (listen 관리 흐름). send(text) 로 채널에 보냄. 풀린 문제의 세션 목록 반환 (밀린 메시지 깨우기용)."""
    rows = {r["kind"]: r for r in _rows(conn)}
    st = None
    every = setting(conn, "account_status_sec")
    last = float(store.get_setting(conn, STATUS_AT, "") or 0)
    if every and now - last >= (BLOCKED_STATUS_SEC if "login" in rows else every):
        st = status()
        with conn:
            store.set_setting(conn, STATUS_AT, str(now))
    if st:
        exp = _ts(st["expires_at"])
        bad = not st["logged_in"] or (exp is not None and exp <= now)
        sig = json.dumps([st["logged_in"], st["expires_at"]])
        stale = store.get_setting(conn, STATUS_STALE, "")
        with conn:
            store.set_setting(conn, STATUS_BAD, sig if bad else "")
            if stale and stale != sig:
                store.set_setting(conn, STATUS_STALE, "")
                stale = ""
        if bad and "login" not in rows and sig != stale:
            with conn:
                upsert(conn, "login", now, "auth_status", expires_at=st["expires_at"])
            rows = {r["kind"]: r for r in _rows(conn)}
        elif "login" in rows and rows["login"]["expires_at"] is None:
            with conn:  # hook 으로 먼저 알게 된 경우: 그때의 만료 시각을 남겨 다시 로그인했는지 비교
                conn.execute("UPDATE account_issue SET expires_at = ? WHERE kind = 'login'", (st["expires_at"] or "",))
            rows["login"]["expires_at"] = st["expires_at"] or ""
        warn = setting(conn, "login_warn_hours") * 3600
        old = rows.get(EXPIRING)
        if old and old["expires_at"] != st["expires_at"]:
            with conn:  # 다시 로그인해서 만료 시각이 바뀜
                conn.execute("DELETE FROM account_issue WHERE kind = ?", (EXPIRING,))
            rows.pop(EXPIRING)
        if warn and st["logged_in"] and exp and now < exp <= now + warn and EXPIRING not in rows and "login" not in rows:
            send(t("⏰ Claude 로그인이 {at} 에 만료됨 ({left} 남음). 미리 /login 해 두면 멈추지 않음",
                   at=time.strftime("%m-%d %H:%M", time.localtime(exp)), left=_left(exp - now)))
            with conn:
                upsert(conn, EXPIRING, now, "expiring", expires_at=st["expires_at"])
                conn.execute("UPDATE account_issue SET alerted_at = ? WHERE kind = ?", (now, EXPIRING))
    woke: list[str] = []
    scan = any(k in rows for k in BLOCKING) and now - float(store.get_setting(conn, SCAN_AT, "") or 0) >= BLOCKED_STATUS_SEC
    if scan:
        with conn:
            store.set_setting(conn, SCAN_AT, str(now))
    for kind in BLOCKING:
        row = rows.get(kind)
        if not row:
            continue
        sessions = _sessions(row["sessions"])
        fixed = any(_recovered_in(p, off, row["last_at"]) for p, off in sessions.values()) or \
            (scan and _others_recovered(conn, row, sessions))
        if kind == "login" and st and st["logged_in"]:
            exp = _ts(st["expires_at"])
            fixed = fixed or (exp is not None and exp > now and row["expires_at"] not in (None, st["expires_at"]))
        if fixed:
            if row["alerted_at"]:
                send(t("✅ [{label}] 풀림 ({at}). 멈춘 동안 {min}분", label=t(LABELS[kind]), at=_at(now),
                       min=int((now - row["since"]) // 60)))
            with conn:
                conn.execute("DELETE FROM account_issue WHERE kind = ?", (kind,))
                store.set_setting(conn, RESOLVED_AT, str(now))
                if kind == "login" and (bad_sig := store.get_setting(conn, STATUS_BAD, "")):
                    store.set_setting(conn, STATUS_STALE, bad_sig)
            woke += [s for s in sessions if s not in woke]
        elif not row["alerted_at"]:
            send(alert_text(conn, kind, row))
            with conn:
                conn.execute("UPDATE account_issue SET alerted_at = ? WHERE kind = ?", (now, kind))
    return woke
