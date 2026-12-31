"""사용자 메모 → macOS 미리알림 연동 (docs/design/reminders-sync.md). 기본 꺼짐: stoner install-reminders 로 켬.

- 대상: 사람이 직접 쓴 **지금 본문**이 확인되는 메모(memo.human_ids) 중 note·pending. 작성 주체로 거름 — author 가
  비었어도 근거가 없거나, 사람이 쓴 뒤 다른 경로(MCP·세션·Rust MCP)가 본문을 고쳤으면 안 보냄.
  Slack 자동 메모는 별도 동의가 있고 원본과 기한이 확인된 항목만 번호와 기한으로 연동함.
  approved(허락 범위)·done(끝난 일 기록)은 보내지 않음. 켜는 순간 이미 닫힌 메모는 새로 만들지 않음.
- 방향: stoner → 미리알림, 그리고 완료 체크만 되돌림 (미리알림에서 체크·해제 → 메모 닫기·다시 열기).
  제목 수정·삭제·사람이 넣은 항목은 stoner 에 가져오지 않음 (받는 것은 완료 여부 1비트뿐).
  체크를 메모에 쓰는 순간 한 트랜잭션 안에서 연결·종류·사람 근거·계획 때 본 메모 상태를 다시 확인 (달라졌으면 다음 회차).
- 실행: 메모를 남기거나 고치거나 닫으면 별도 프로세스로 한 회차(kick, 메모 저장을 기다리게 하지 않음) +
  launchd 가 5분마다 한 회차. 실패한 op 는 메모별로 늦춰 다시 하고(reminder_fail), STUCK_AFTER 번 넘게 실패하면 조치 필요.
- 목록: 미리알림 앱의 기본 계정 안에서 이름으로 찾음. 목록 ID 가 바뀌면(설정 변경 등) 사용자 삭제가 아니라 새 목록에 다시 만듦.
- 보내는 것: 본문 첫 줄(머리표 뺌, 자격 증명 모양 가림, 80자) 또는 'stoner 메모 #ID'(reminders_title=id),
  메모 칸 'stoner #ID · <만들기 표식>', 기한. 만들기 표식은 요청마다 새로 뽑아 reminder_create 에 먼저 적음 →
  만든 뒤 멈췄을 때 그 표식이 정확히 하나 맞는 항목만 다시 잇고(다른 DB 의 같은 번호와 섞이지 않음), 그 회차에는 체크를 가져오지 않음.

plan() 은 부수효과 없는 함수: 메모·연결·미리알림 현재 상태 → 할 일. sync_once() 가 실행 (어댑터는 reminders_osa)."""
import fcntl
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Protocol

from stoner import i18n, store

_EN = {
    "stoner 메모 #{id}": "stoner memo #{id}",
    "미리알림 연동이 꺼져 있음 → stoner install-reminders": "Reminders sync is off → stoner install-reminders",
    "미리알림 연동 실패: {code}": "Reminders sync failed: {code}",
    "미리알림 권한 없음 → 시스템 설정 → 개인정보 보호 및 보안 → 자동화 에서 stoner(또는 터미널)의 '미리알림' 을 켤 것":
        "no permission for Reminders → System Settings → Privacy & Security → Automation: turn on 'Reminders' for stoner "
        "(or your terminal)",
    "미리알림 응답 없음 → 화면에 stoner 의 '미리알림' 제어를 묻는 창이 떠 있으면 허용할 것 (stoner 업그레이드 뒤 다시 물음)":
        "no response from Reminders → if macOS is asking whether stoner may control Reminders, allow it "
        "(it asks again after a stoner upgrade)",
    "같은 이름의 미리알림 목록이 둘 이상 — 하나만 남기거나 stoner config set reminders_list 로 다른 이름":
        "more than one Reminders list has this name — keep one, or choose another name with stoner config set reminders_list",
    "만들기 {c} · 고치기 {u} · 지우기 {d} · 완료 가져옴 {p} · 지워짐 표시 {r} · 실패 {f}":
        "created {c} · updated {u} · deleted {d} · completion pulled {p} · marked removed {r} · failed {f}",
    "할 일 없음": "nothing to do",
    "메모 #{id} 는 미리알림에 연결된 적 없음": "memo #{id} was never linked to Reminders",
    "메모 #{id}: 다음 회차에 미리알림을 다시 만듦": "memo #{id}: the reminder will be created again on the next run",
    "(미리보기) 메모 #{id}: 연결을 지우고 다음 회차에 다시 만들 예정": "(dry run) memo #{id}: would drop the link and create it again",
    "메모 #{id} 미리알림에서 완료": "memo #{id} completed in Reminders",
    "메모 #{id} 미리알림에서 완료 해제": "memo #{id} reopened in Reminders",
    "연결 {n}건 지움": "removed {n} links",
    "미리알림 op 실패: {items}": "Reminders ops failed: {items}",
    "메모 #{id} 미리알림 반영이 {n}번 연속 실패 ({code}) — 조치 필요": "memo #{id}: Reminders failed {n} times in a row ({code}) — needs action",
}
t = i18n.translator(_EN)

ENABLED = "reminders_enabled"     # install-reminders 만 켬 (stoner config 로는 못 켬, memo._notify 가 같은 키를 봄)
LIST = "reminders_list"           # stoner config set 으로 바꿈 (cli.CONFIG_KEYS)
TITLE = "reminders_title"
TITLE_MODES = ("body", "id")
KINDS = ("note", "pending")       # 보내는 종류. approved·done 은 보내지 않음 (사용자 결정 2026-12-06)
TITLE_MAX = 80
MARK = re.compile(r"stoner #(\d+) · ([0-9a-f]{16})")
PERMISSION_DENIED = "-1743"
GONE = "-1728"                    # 항목이 이미 없음 (지우기는 성공으로 봄)
BACKOFF_BASE, BACKOFF_MAX = 300.0, 6 * 3600.0
STUCK_AFTER = 5
_LONG_TOKEN = re.compile(r"[A-Za-z0-9_\-+/=]{32,}")  # 이름 없는 긴 키 (해시·토큰) — 할 일 제목에는 필요 없음


class ReminderError(Exception):
    """미리알림 호출 실패. args[0] 은 짧은 코드 (osascript 오류 번호·timeout 등) — 본문은 담지 않음."""


@dataclass(frozen=True)
class Remote:
    rid: str
    title: str
    notes: str
    done: bool
    modified: float | None = None


@dataclass(frozen=True)
class Link:
    memo_id: int
    rid: str
    list_id: str
    pushed_hash: str
    pushed_done: bool
    pushed_at: float
    seen_modified: float | None = None
    removed_at: float | None = None


@dataclass(frozen=True)
class Op:
    op: str                 # create | update | delete
    memo_id: int
    rid: str = ""
    title: str = ""
    notes: str = ""
    due: float | None = None
    done: bool = False


@dataclass(frozen=True)
class Result:
    memo_id: int
    rid: str
    ok: bool
    error: str = ""


@dataclass
class Plan:
    ops: list[Op] = field(default_factory=list)
    pulls: list[tuple[int, bool]] = field(default_factory=list)       # (메모, 끝냄 여부) — 미리알림 체크를 가져옴
    links: dict[int, Link | None] = field(default_factory=dict)       # 쓸 연결 (None: 지움). create 는 실행 뒤 rid 로 씀
    tokens: dict[int, str] = field(default_factory=dict)              # create 마다 새 만들기 표식
    cleanup: set[int] = field(default_factory=set)   # 연결 전에 멈춘 만들기 중 대상에서 빠진 것: 그 항목을 지우고 표식을 비움

    def empty(self) -> bool:
        return not (self.ops or self.pulls or self.links or self.cleanup)


class Adapter(Protocol):
    def snapshot(self, list_name: str, create: bool = True) -> tuple[str, dict[str, Remote]]: ...

    def apply(self, list_name: str, ops: list[Op]) -> list[Result]: ...


# ---------- 설정 ----------

def enabled(conn) -> bool:
    return store.get_setting(conn, ENABLED, "") == "1"


def list_name(conn) -> str:
    return store.get_setting(conn, LIST, "").strip() or "stoner"


def title_mode(conn) -> str:
    value = store.get_setting(conn, TITLE, "").strip().lower()
    return value if value in TITLE_MODES else "body"


# ---------- 보낼 내용 ----------

def mask(text: str) -> str:
    """제목에서 자격 증명 모양을 가림: userrun 의 비밀값 패턴(Bearer·API 키 할당·AWS·JWT·GitHub 등) + 채널 토큰·URL 속 키
    (channels.redact) + 이름 없는 32자 넘는 토큰. 모양이 정해진 것만 가릴 수 있음 → 내용을 아예 안 보내려면 reminders_title=id."""
    from stoner import userrun
    return _LONG_TOKEN.sub(userrun.SECRET, userrun.redact_output(text))


def title_for(m, mode: str) -> str:
    """미리알림 제목. body: 본문 첫 줄(머리표 뺌) → 자격 증명 가림 → 80자. id: 내용 없이 번호만."""
    from stoner import memo, slack_memo
    if mode == "id":
        return t("stoner 메모 #{id}", id=m.id)
    if (m.source or "").startswith(slack_memo.PREFIX):
        return f"Stoner · Slack #{m.id}"
    first = mask(memo._strip_tag((m.body or "").splitlines()[0] if m.body else "").strip())
    if len(first) > TITLE_MAX:
        first = first[:TITLE_MAX - 1].rstrip() + "…"
    return first or t("stoner 메모 #{id}", id=m.id)


def notes_for(memo_id: int, token: str) -> str:
    return f"stoner #{memo_id} · {token}"


def new_token() -> str:
    return secrets.token_hex(8)


def digest(title: str, due: float | None) -> str:
    return hashlib.sha256(json.dumps([title, due]).encode()).hexdigest()[:16]


def marker(notes: str) -> tuple[int, str] | None:
    m = MARK.search(notes or "")
    return (int(m[1]), m[2]) if m else None


def eligible(m, users: set[int]) -> bool:
    return m.id in users and m.kind in KINDS


def fingerprint(m) -> tuple:
    """계획 때 본 메모 상태. 적용 직전에 다시 읽어 다르면 그 메모는 이번 회차에 손대지 않음."""
    return (m.body, m.stored_kind, m.done_at, m.changed_at, m.until, m.source)


# ---------- 계획 (부수효과 없음) ----------

def _reconcile(m, link: Link, r: Remote, mode: str, now: float, plan: Plan, allow_pull: bool = True) -> None:
    """연결된 메모 하나: 완료 체크 가져오기·충돌 판정·제목/기한 갱신."""
    want_done = m.done_at is not None
    link_done = None
    if allow_pull and r.done != link.pushed_done and r.done != want_done:
        # 미리알림 쪽이 바뀜. stoner 쪽도 마지막으로 보낸 뒤 바뀌었고 그게 더 늦으면(같으면) stoner 가 이김
        touched = max(m.changed_at or 0, m.done_at or 0, m.created_at)
        if not (touched > link.pushed_at and touched >= (r.modified or 0)):
            plan.pulls.append((m.id, r.done))
            want_done = r.done
    elif not allow_pull and r.done and not want_done:
        # 연결 복구인데 사용자가 미리알림에서 이미 완료함: 완료 쪽을 따름 (체크를 되돌리지 않음).
        # 이번엔 연결이 없어 메모에 쓸 수 없으므로, 원격 체크는 그대로 두고 연결에는 '아직 완료를 안 보냄'으로 남김
        # → 다음 회차가 이를 사용자 체크로 보고 메모로 가져옴 (보통 경로의 다시 확인·충돌 규칙을 그대로 거침)
        want_done, link_done = True, False
    title = title_for(m, mode)
    h = digest(title, m.until)
    new = replace(link, seen_modified=r.modified, pushed_done=want_done if link_done is None else link_done)
    if h != link.pushed_hash or r.done != want_done:
        token = (marker(r.notes) or (0, ""))[1] or new_token()
        plan.ops.append(Op("update", m.id, link.rid, title, notes_for(m.id, token), m.until, want_done))
        new = replace(new, pushed_hash=h, pushed_at=now)
    if new != link:
        plan.links[m.id] = new


def plan(memos: dict, users: set[int], links: dict[int, Link], list_id: str, remote: dict[str, Remote],
         mode: str, now: float, pending: dict[int, str] | None = None, blocked: set[int] | None = None,
         token: Callable[[], str] = new_token) -> Plan:
    """memos: 대상 후보(열린 메모 + 연결된 메모), users: 연동 근거가 확인된 메모 ID, links: 메모 ID → 연결,
    remote: rid → 미리알림 목록의 현재 항목, pending: 메모 ID → 연결 전 만들기 표식(reminder_create),
    blocked: 실패로 다음 시도를 늦춘 메모 (이번 회차에 손대지 않음)."""
    out, pending, blocked = Plan(), pending or {}, blocked or set()
    linked = {lk.rid for lk in links.values()}
    by_token: dict[tuple[int, str], list[Remote]] = {}
    for r in remote.values():
        if r.rid not in linked and (mk := marker(r.notes)):
            by_token.setdefault(mk, []).append(r)
    for mid, link in links.items():
        if link.removed_at or mid in blocked:
            continue
        m, r = memos.get(mid), remote.get(link.rid)
        if list_id and link.list_id != list_id:  # 목록이 바뀜 (설정·다른 목록) ≠ 사용자가 지움 → 새 목록에 다시 만듦
            # 먼저 새 목록에 만들다 멈춘 항목(표식)이 있는지 대조: 정확히 하나면 그걸로 잇고, 둘 이상이면 보류
            found = by_token.get((mid, pending[mid]), []) if mid in pending else []
            if len(found) > 1:
                continue
            if len(found) == 1 and m is not None and eligible(m, users):
                r = found[0]
                _reconcile(m, Link(mid, r.rid, list_id, "", False, 0.0), r, mode, now, out, allow_pull=False)
                continue
            out.links[mid] = None
            if m is not None and eligible(m, users) and m.done_at is None:
                out.tokens[mid] = token()
                out.ops.append(Op("create", mid, "", title_for(m, mode), notes_for(mid, out.tokens[mid]), m.until, False))
        elif r is None:  # 미리알림에서 지움 → 메모는 열린 채, 다시 만들지 않음 (--relink 로 되살림)
            out.links[mid] = replace(link, removed_at=now)
        elif m is None or m.kind not in KINDS:  # 메모가 사라졌거나 종류가 대상에서 빠짐 (approved·done) → 지움
            out.ops.append(Op("delete", mid, link.rid))
            out.links[mid] = None
        elif mid not in users:
            # 사람 근거가 없음 (근거 없는 편집·이전 버전에서 올라와 해시가 빈 메모): 지우지도 고치지도 않고 보류.
            # 새 본문은 안 보내고(유출 없음), 사용자 미리알림도 안 지움(데이터 손실 없음). 사람이 다시 고치면 이어짐
            continue
        else:
            _reconcile(m, link, r, mode, now, out)
    for mid, tok in pending.items():  # 연결 전에 멈춘 만들기인데 이제 대상이 아님 → 그 항목(표식이 맞는 것)만 지움
        m = memos.get(mid)
        if mid in links or mid in blocked or (m is not None and eligible(m, users) and m.done_at is None):
            continue
        found = by_token.get((mid, tok), [])
        if len(found) > 1:  # 같은 표식이 둘 이상 — 사용자 복사본일 수 있음: 지우지 않고 표식도 남김 (보류)
            continue
        out.cleanup.add(mid)
        out.ops += [Op("delete", mid, r.rid) for r in found]
    for m in memos.values():
        if m.id in links or m.id in blocked or not eligible(m, users):
            continue
        found = by_token.get((m.id, pending[m.id]), []) if m.id in pending else []
        if len(found) == 1:  # 만든 뒤 연결 전에 멈춘 항목: 표식이 정확히 하나 맞을 때만 잇고, 이번엔 체크를 안 가져옴
            r = found[0]
            _reconcile(m, Link(m.id, r.rid, list_id, "", False, 0.0), r, mode, now, out, allow_pull=False)
        elif len(found) > 1:
            continue  # 같은 표식이 둘 이상 — 어느 것이 원본인지 모름: 잇지도 새로 만들지도 않음
        elif m.done_at is None:
            out.tokens[m.id] = token()
            out.ops.append(Op("create", m.id, "", title_for(m, mode), notes_for(m.id, out.tokens[m.id]), m.until, False))
    return out


# ---------- DB ----------

_LINK_COLS = "memo_id, reminder_id, list_id, pushed_hash, pushed_done, pushed_at, seen_modified, removed_at"


def load_links(conn) -> dict[int, Link]:
    return {r[0]: Link(r[0], r[1], r[2], r[3], bool(r[4]), r[5], r[6], r[7])
            for r in conn.execute(f"SELECT {_LINK_COLS} FROM reminder_link")}


def _slack_enabled(conn) -> bool:
    return enabled(conn) and store.get_setting(conn, "slack_memos", "off") == "reminders"


def _paused_slack(conn) -> set[int]:
    """연동 동의를 거두면 이미 만든 Slack 항목과 복구 표식을 보존함."""
    if _slack_enabled(conn):
        return set()
    return {r[0] for r in conn.execute(
        "SELECT id FROM memo WHERE origin='slack_watch' AND "
        "(id IN (SELECT memo_id FROM reminder_create) OR id IN (SELECT memo_id FROM reminder_link))")}


def _trusted_ids(conn, ids: list[int]) -> set[int]:
    """기존 사람 메모의 근거와 별도로 Slack 연동 동의·원본 일치를 매번 확인함."""
    from stoner import memo
    users = memo.human_ids(conn, ids)
    if _slack_enabled(conn):
        from stoner import slack_memo
        users |= slack_memo.reminder_ids(conn, ids)
    return users


def load_memos(conn, links: dict[int, Link]) -> tuple[dict, set[int]]:
    """(대상 후보 메모, 그중 연동 근거가 확인된 메모 ID)."""
    from stoner import memo
    candidates = memo.HUMAN_SQL
    if _slack_enabled(conn):
        candidates += " OR origin='slack_watch'"
    rows = conn.execute(f"SELECT {memo.COLUMNS} FROM memo WHERE done_at IS NULL AND ({candidates})").fetchall()
    memos = {r[0]: memo.Memo(*r) for r in rows}
    missing = [i for i in links if i not in memos]
    for i in range(0, len(missing), 500):
        chunk = missing[i:i + 500]
        for r in conn.execute(f"SELECT {memo.COLUMNS} FROM memo WHERE id IN ({','.join('?' * len(chunk))})", chunk):
            memos[r[0]] = memo.Memo(*r)
    users = set()
    ids = list(memos)
    for i in range(0, len(ids), 500):
        users |= _trusted_ids(conn, ids[i:i + 500])
    return memos, users


def _write_link(conn, link: Link) -> None:
    conn.execute(f"INSERT INTO reminder_link ({_LINK_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                 "ON CONFLICT(memo_id) DO UPDATE SET reminder_id = excluded.reminder_id, list_id = excluded.list_id, "
                 "pushed_hash = excluded.pushed_hash, pushed_done = excluded.pushed_done, pushed_at = excluded.pushed_at, "
                 "seen_modified = excluded.seen_modified, removed_at = excluded.removed_at",
                 (link.memo_id, link.rid, link.list_id, link.pushed_hash, int(link.pushed_done), link.pushed_at,
                  link.seen_modified, link.removed_at))


def _log(conn, now: float, mid: int, done: bool) -> None:
    summary = t("메모 #{id} 미리알림에서 완료", id=mid) if done else t("메모 #{id} 미리알림에서 완료 해제", id=mid)
    conn.execute("INSERT INTO event_log (ts, kind, summary, payload, source) VALUES (?, ?, ?, ?, 'reminders')",
                 (now, "memo_done" if done else "memo_reopen", summary, json.dumps({"memo": mid})))


def counts(p: Plan, results: list[Result] | None = None) -> dict:
    kinds = [o.op for o in p.ops]
    return {"c": kinds.count("create"), "u": kinds.count("update"), "d": kinds.count("delete"), "p": len(p.pulls),
            "r": sum(1 for lk in p.links.values() if lk and lk.removed_at),
            "f": sum(1 for r in results or [] if not r.ok)}


def _blocked(conn, now: float) -> set[int]:
    return {r[0] for r in conn.execute("SELECT memo_id FROM reminder_fail WHERE next_at > ?", (now,))}


def _pull(conn, mid: int, done: bool, seen, rid: str, now: float) -> bool:
    """미리알림 체크를 메모에 씀. 한 트랜잭션 안에서 연결·종류·사람 근거·계획 때 본 상태를 다시 확인하고, 다르면 안 씀."""
    from stoner import memo
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        cur = memo.get(conn, mid)
        row = conn.execute("SELECT reminder_id FROM reminder_link WHERE memo_id = ?", (mid,)).fetchone()
        ok = (cur is not None and fingerprint(cur) == fingerprint(seen) and cur.kind in KINDS
              and row is not None and row[0] == rid and mid in _trusted_ids(conn, [mid]))
        if ok:
            conn.execute("UPDATE memo SET done_at = ?, changed_at = ? WHERE id = ?", (now if done else None, now, mid))
            _log(conn, now, mid, done)
        conn.commit()
        return ok
    except BaseException:
        conn.rollback()
        raise


def _record_results(conn, ops: list[Op], results: list[Result], now: float) -> list[tuple[int, int, str]]:
    """op 결과를 실패 기록에 반영. 돌려줌: STUCK_AFTER 번 넘게 연속 실패한 (메모, 횟수, 코드)."""
    from stoner import health
    by_memo = {r.memo_id: r for r in results}
    stuck = []
    for op in ops:
        r = by_memo.get(op.memo_id)
        if r is None:
            continue
        if r.ok or (op.op == "delete" and r.error == GONE):
            conn.execute("DELETE FROM reminder_fail WHERE memo_id = ?", (op.memo_id,))
            continue
        row = conn.execute("SELECT count FROM reminder_fail WHERE memo_id = ?", (op.memo_id,)).fetchone()
        n = (row[0] if row else 0) + 1
        wait = min(BACKOFF_BASE * 2 ** (n - 1), BACKOFF_MAX)
        conn.execute("INSERT INTO reminder_fail (memo_id, count, error, next_at) VALUES (?, ?, ?, ?) "
                     "ON CONFLICT(memo_id) DO UPDATE SET count = excluded.count, error = excluded.error, "
                     "next_at = excluded.next_at", (op.memo_id, n, r.error[:40], now + wait))
        if n >= STUCK_AFTER:
            stuck.append((op.memo_id, n, r.error[:40]))
            health.observe(conn, "reminders_stuck", {"id": f"{op.memo_id}:{n}", "memo": op.memo_id, "code": r.error[:40]},
                           now, source="reminders")
    return stuck


def _sole_deletes(items: dict[str, Remote], pending: dict[int, str]) -> tuple[list[Op], set[int]]:
    """연결 전에 멈춘 만들기의 항목 지우기: 표식이 정확히 하나 맞을 때만 지움. 둘 이상이면 사용자 복사본일 수 있어
    아무것도 지우지 않고 그 메모를 돌려줌 (보류: 표식은 남김). 돌려줌: (지우기 op, 보류한 메모 ID)."""
    found: dict[int, list[str]] = {}
    for it in items.values():
        mk = marker(it.notes)
        if mk and pending.get(mk[0]) == mk[1]:
            found.setdefault(mk[0], []).append(it.rid)
    ops = [Op("delete", mid, rids[0]) for mid, rids in found.items() if len(rids) == 1]
    return ops, {mid for mid, rids in found.items() if len(rids) > 1}


def _clear_stale_creates(conn, adapter: Adapter, name: str, paused=()) -> set[int]:
    """다른 목록(설정을 바꾸기 전 목록)을 향해 만들다 멈춘 요청: 그 목록에서 표식이 맞는 항목만 지우고 표식을 비움.
    그 목록을 읽거나 지우지 못하면 표식을 남기고 그 메모는 이번 회차에 새로 만들지 않음 (돌려줌: 그런 메모 ID)."""
    rows = [r for r in conn.execute("SELECT memo_id, token, list_name FROM reminder_create")
            if r[2] not in ("", name) and r[0] not in paused]
    held: set[int] = set()
    for old in {r[2] for r in rows}:
        group = [r for r in rows if r[2] == old]
        try:
            _, items = adapter.snapshot(old, create=False)
            ops, ambiguous = _sole_deletes(items, {mid: tok for mid, tok, _ in group})
            results = adapter.apply(old, ops) if ops else []
        except ReminderError:
            held |= {r[0] for r in group}
            continue
        failed = {r.memo_id for r in results if not (r.ok or r.error == GONE)} | ambiguous
        held |= failed
        with conn:
            for mid, _, _ in group:
                if mid not in failed:
                    conn.execute("DELETE FROM reminder_create WHERE memo_id = ?", (mid,))
    return held


def sync_once(conn, adapter: Adapter, now: float | None = None, dry_run: bool = False) -> tuple[Plan, list[Result]]:
    """한 회차. 미리알림 호출이 실패하면 ReminderError (DB 는 그대로). op 하나가 실패하면 그 메모의 연결은 안 바꾸고
    다음 시도를 늦춤. 계획 뒤 메모가 바뀌었으면 그 메모는 이번 회차에 손대지 않음 (다음 회차에 다시 계획)."""
    from stoner import memo
    now = now or time.time()
    name = list_name(conn)
    paused = _paused_slack(conn)
    stale = set() if dry_run else _clear_stale_creates(conn, adapter, name, paused)
    list_id, remote = adapter.snapshot(name, create=not dry_run)
    links = load_links(conn)
    memos, users = load_memos(conn, links)
    pending = {mid: tok for mid, tok, where in conn.execute("SELECT memo_id, token, list_name FROM reminder_create")
               if where in ("", name)}
    p = plan(memos, users, links, list_id, remote, title_mode(conn), now, pending, _blocked(conn, now) | stale | paused)
    if dry_run or p.empty():
        return p, []
    skip = _paused_slack(conn)
    seen = {mid: m for mid, m in memos.items()}
    for mid, done in p.pulls:
        if _pull(conn, mid, done, memos[mid], links[mid].rid, now):
            seen[mid] = memo.get(conn, mid)
        else:
            skip.add(mid)
    # 적용 직전 다시 읽기: 계획 뒤 바뀐(또는 사람 근거를 잃은) 메모의 만들기·고치기는 버림
    keep = [o.memo_id for o in p.ops if o.op != "delete"]
    fresh = {m.id: m for m in (memo.get(conn, i) for i in keep) if m}
    still = _trusted_ids(conn, list(fresh)) if fresh else set()
    for o in p.ops:
        if o.op != "delete" and (o.memo_id not in fresh or o.memo_id not in still
                                 or fingerprint(fresh[o.memo_id]) != fingerprint(seen[o.memo_id])
                                 or fresh[o.memo_id].kind not in KINDS):
            skip.add(o.memo_id)
    # 지우기도 다시 확인: 계획 뒤 메모가 다시 대상이 됐거나(사람이 고침·종류 되돌림) 연결이 바뀌었으면 지우지 않음
    now_links = load_links(conn)
    for o in p.ops:
        if o.op != "delete" or o.memo_id in p.cleanup:
            continue
        cur = memo.get(conn, o.memo_id)
        lk = now_links.get(o.memo_id)
        back = cur is not None and cur.kind in KINDS and o.memo_id in _trusted_ids(conn, [o.memo_id])
        if back or lk is None or lk.rid != o.rid:
            skip.add(o.memo_id)
    ops = [o for o in p.ops if o.memo_id not in skip]
    with conn:  # 만들기 표식은 만들기 전에 먼저 남김 (만든 뒤 멈추면 이 표식으로만 다시 이음, 목적지 목록도 같이)
        for o in ops:
            if o.op == "create":
                conn.execute("INSERT INTO reminder_create (memo_id, token, created_at, list_name) VALUES (?, ?, ?, ?) "
                             "ON CONFLICT(memo_id) DO UPDATE SET token = excluded.token, created_at = excluded.created_at, "
                             "list_name = excluded.list_name", (o.memo_id, p.tokens[o.memo_id], now, name))
    results = adapter.apply(name, ops) if ops else []
    by_memo = {r.memo_id: r for r in results}
    with conn:
        for mid in p.cleanup - skip:  # 고아 항목을 다 지웠으면(또는 없으면) 표식을 비움
            rs = [r for r in results if r.memo_id == mid]
            if all(r.ok or r.error == GONE for r in rs):
                conn.execute("DELETE FROM reminder_create WHERE memo_id = ?", (mid,))
        for mid, link in p.links.items():  # 연결 지우기·고치기 먼저, 새로 만든 연결은 그 뒤 (목록 바뀜: 지우고 다시 만듦)
            if mid in skip:
                continue
            r = by_memo.get(mid)
            op = next((o for o in ops if o.memo_id == mid), None)
            if r is not None and not r.ok and not (op and op.op == "delete" and r.error == GONE):
                continue
            if link is None:
                conn.execute("DELETE FROM reminder_link WHERE memo_id = ?", (mid,))
            else:
                _write_link(conn, link)
        for o in ops:
            r = by_memo.get(o.memo_id)
            if o.op == "create" and r and r.ok and r.rid:
                _write_link(conn, Link(o.memo_id, r.rid, list_id, digest(o.title, o.due), False, now))
                conn.execute("DELETE FROM reminder_create WHERE memo_id = ?", (o.memo_id,))
            elif o.op == "update" and r and r.ok:
                conn.execute("DELETE FROM reminder_create WHERE memo_id = ?", (o.memo_id,))  # 복구로 이은 경우
        stuck = _record_results(conn, ops, results, now)
    for mid, n, code in stuck:
        print(t("메모 #{id} 미리알림 반영이 {n}번 연속 실패 ({code}) — 조치 필요", id=mid, n=n, code=code), file=sys.stderr)
    p.ops = ops
    return p, results


def relink(conn, memo_id: int) -> bool:
    """미리알림에서 지워진(또는 연결된) 메모의 연결을 지움 → 다음 회차에 다시 만듦 (열린 사람 메모일 때)."""
    with conn:
        conn.execute("DELETE FROM reminder_fail WHERE memo_id = ?", (memo_id,))
        return conn.execute("DELETE FROM reminder_link WHERE memo_id = ?", (memo_id,)).rowcount > 0


def purge(conn, adapter: Adapter) -> tuple[int, int]:
    """stoner 가 만든 미리알림 항목만 지움 (목록 자체·사람이 넣은 항목은 그대로): 연결된 것 + 연결 전에 멈춘 만들기(표식이
    맞는 것). 지우기에 성공했거나 이미 없는 것의 연결·표식만 비우고, 실패한 것은 남겨 다시 정리할 수 있게 함.
    돌려줌: (정리한 수, 실패한 수)."""
    name = list_name(conn)
    stale = _clear_stale_creates(conn, adapter, name)
    links = load_links(conn)
    live = [lk for lk in links.values() if not lk.removed_at]
    ops = [Op("delete", lk.memo_id, lk.rid) for lk in live]
    pending = {mid: tok for mid, tok, where in conn.execute("SELECT memo_id, token, list_name FROM reminder_create")
               if where in ("", name) and mid not in links}
    ambiguous: set[int] = set()
    if pending:
        _, items = adapter.snapshot(name, create=False)
        more, ambiguous = _sole_deletes(items, pending)
        ops += more
    results = adapter.apply(name, ops) if ops else []
    bad = {r.memo_id for r in results if not (r.ok or r.error == GONE)} | ambiguous
    with conn:
        for lk in links.values():
            if lk.memo_id not in bad:
                conn.execute("DELETE FROM reminder_link WHERE memo_id = ?", (lk.memo_id,))
        for mid in pending:
            if mid not in bad:
                conn.execute("DELETE FROM reminder_create WHERE memo_id = ?", (mid,))
    done = (len(links) - len(bad & set(links))) + (len(pending) - len(bad & set(pending)))
    return done, len(bad) + len(stale)


# ---------- 비동기 실행 (메모 저장을 막지 않음) ----------

def _paths() -> tuple[Path, Path]:
    d = store.data_dir()
    return d / "reminders.lock", d / "reminders.dirty"


def command() -> list[str]:
    from stoner import distribution
    return [distribution.command(), "reminders", "sync", "--quiet"]


def kick(conn, memo_id: int | None = None) -> bool:
    """메모가 바뀐 뒤 부름: 켜져 있고 사람 메모(또는 이미 연결된 메모)면 한 회차를 별도 프로세스로 띄우고 바로 돌아옴.
    어떤 실패도 삼킴 (메모 저장은 이미 끝남, launchd 회차가 다시 함). 띄웠으면 True."""
    try:
        if not enabled(conn):
            return False
        if memo_id is not None:
            linked = conn.execute("SELECT 1 FROM reminder_link WHERE memo_id = ?", (memo_id,)).fetchone()
            if not linked and memo_id not in _trusted_ids(conn, [memo_id]):
                return False
        _, dirty = _paths()
        dirty.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        dirty.touch(mode=0o600)
        _spawn(command())
        return True
    except Exception:
        return False


def _popen_detached(argv: list[str]) -> None:
    subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, close_fds=True)


def _spawn(argv: list[str]) -> None:
    """동기화 자식을 띄우고 기다리지 않음. 테스트는 conftest 가 이 함수를 기록 전용으로 바꿈 (실제 미리알림 보호)."""
    _popen_detached(argv)


def run(conn, adapter: Adapter, quiet: bool = False, dry_run: bool = False, rounds: int = 3) -> int:
    """잠금을 잡고 회차를 돌림. 다른 프로세스가 돌고 있으면 바로 0 (그쪽이 dirty 표시를 보고 한 번 더 돎).
    돌리는 동안 메모가 또 바뀌면(dirty) 최대 rounds 번까지 다시. 종료 코드: 0 정상 · 1 미리알림 호출 실패 ·
    2 op 일부 실패 (다음 시도는 늦춰 둠). 출력에는 메모 번호·짧은 오류 코드만 (본문·제목 없음)."""
    lock_path, dirty = _paths()
    lock_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        code = 0
        for _ in range(rounds):
            if not dry_run:  # 미리보기는 다음 동기화 신호(dirty)를 소비하지 않음
                dirty.unlink(missing_ok=True)
            now = time.time()
            try:
                p, results = sync_once(conn, adapter, now, dry_run)
            except ReminderError as e:
                return _failed(conn, e.args[0] if e.args else "error", now, record=not dry_run)
            if not quiet:
                if dry_run:
                    for o in p.ops:
                        print(f"{o.op} #{o.memo_id}" + (f" {o.rid}" if o.rid else ""))
                    for mid, done in p.pulls:
                        print(f"{'done' if done else 'undo'} #{mid}")
                print(t("만들기 {c} · 고치기 {u} · 지우기 {d} · 완료 가져옴 {p} · 지워짐 표시 {r} · 실패 {f}",
                        **counts(p, results)) if not p.empty() else t("할 일 없음"))
            failed = [(r.memo_id, r.error) for r in results if not r.ok]
            code = 2 if failed else 0
            if failed:
                print(t("미리알림 op 실패: {items}", items=" ".join(f"#{m}:{e}" for m, e in failed)), file=sys.stderr)
            if dry_run or not dirty.exists():
                return code
        return code
    finally:
        os.close(fd)


def _failed(conn, code: str, now: float, record: bool = True) -> int:
    """미리알림 호출 실패: health 기록(코드만, 본문 없음, 미리보기면 안 남김) + 안내. 종료 코드 1.
    같은 오류는 시각이 바뀔 때마다 한 줄만 기록 (12시대에 한 번, 13시대에 한 번) — 권한 창에 답할 때까지 5분마다 같은 줄이 쌓이지 않게."""
    from stoner import health
    if record:
        health.observe(conn, "reminders_error", {"id": f"{code}@{int(now // 3600)}", "code": code}, now, source="reminders")
        conn.commit()
    if code == PERMISSION_DENIED:
        print(t("미리알림 권한 없음 → 시스템 설정 → 개인정보 보호 및 보안 → 자동화 에서 stoner(또는 터미널)의 '미리알림' 을 켤 것"),
              file=sys.stderr)
    elif code == "timeout":
        print(t("미리알림 응답 없음 → 화면에 stoner 의 '미리알림' 제어를 묻는 창이 떠 있으면 허용할 것 (stoner 업그레이드 뒤 다시 물음)"),
              file=sys.stderr)
    elif code == "9001":
        print(t("같은 이름의 미리알림 목록이 둘 이상 — 하나만 남기거나 stoner config set reminders_list 로 다른 이름"),
              file=sys.stderr)
    else:
        print(t("미리알림 연동 실패: {code}", code=code), file=sys.stderr)
    return 1


def main(action: str, dry_run: bool = False, relink_id: int | None = None, quiet: bool = False) -> int:
    """stoner reminders sync [--dry-run] [--relink ID] [--quiet]. --dry-run 은 DB·미리알림 어느 쪽에도 쓰지 않음
    (relink 도 예정만 보여 주고, 목록이 없어도 만들지 않음)."""
    conn = store.connect()
    if relink_id is not None:
        if dry_run:
            known = conn.execute("SELECT 1 FROM reminder_link WHERE memo_id = ?", (relink_id,)).fetchone()
            print(t("(미리보기) 메모 #{id}: 연결을 지우고 다음 회차에 다시 만들 예정", id=relink_id) if known
                  else t("메모 #{id} 는 미리알림에 연결된 적 없음", id=relink_id))
        else:
            print(t("메모 #{id}: 다음 회차에 미리알림을 다시 만듦", id=relink_id) if relink(conn, relink_id)
                  else t("메모 #{id} 는 미리알림에 연결된 적 없음", id=relink_id))
    if not enabled(conn):
        if not quiet:
            print(t("미리알림 연동이 꺼져 있음 → stoner install-reminders"))
        return 0
    from stoner import reminders_osa
    return run(conn, reminders_osa.OsaAdapter(), quiet=quiet, dry_run=dry_run)
