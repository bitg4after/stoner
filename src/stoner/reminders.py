"""사용자 메모 → macOS 미리알림 연동 (docs/design/reminders-sync.md). 기본 꺼짐: stoner install-reminders 로 켬.

- 대상: 사람이 직접 남긴 메모(memo.HUMAN_SQL: top·사람 터미널·채널 /memo 로 남긴 근거가 있는 것) 중 note·pending.
  작성 주체로 거름: author 가 비었어도 근거(origin·inbound)가 없으면 안 보냄 (세션 모르는 MCP·옛 메모·dispatcher 메모).
  approved(허락 범위)·done(끝난 일 기록)은 보내지 않음. 켜는 순간 이미 닫힌 메모는 새로 만들지 않음.
- 방향: stoner → 미리알림, 그리고 완료 체크만 되돌림 (미리알림에서 체크·해제 → memo --done·--undo).
  제목 수정·삭제·사람이 넣은 항목은 stoner 에 가져오지 않음 (받는 것은 완료 여부 1비트뿐).
- 실행: 메모를 남기거나 고치거나 닫으면 별도 프로세스로 한 회차(kick, 메모 저장을 기다리게 하지 않음) +
  launchd 가 5분마다 한 회차 (실패한 것은 다음 회차에 다시). 동시에 둘이 돌지 않게 잠금 파일.
- 보내는 것: 본문 첫 줄(머리표 뺌, channels.redact, 80자) 또는 'stoner 메모 #ID'(reminders_title=id), 메모 칸 'stoner #ID', 기한.

plan() 은 부수효과 없는 함수: 메모·연결·미리알림 현재 상태 → 할 일. sync_once() 가 실행 (어댑터는 reminders_osa)."""
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol

from stoner import i18n, store

_EN = {
    "stoner 메모 #{id}": "stoner memo #{id}",
    "미리알림 연동이 꺼져 있음 → stoner install-reminders": "Reminders sync is off → stoner install-reminders",
    "미리알림 연동 실패: {code}": "Reminders sync failed: {code}",
    "미리알림 권한 없음 → 시스템 설정 → 개인정보 보호 및 보안 → 자동화 에서 stoner(또는 터미널)의 '미리알림' 을 켤 것":
        "no permission for Reminders → System Settings → Privacy & Security → Automation: turn on 'Reminders' for stoner "
        "(or your terminal)",
    "같은 이름의 미리알림 목록이 둘 이상 — 하나만 남기거나 stoner config set reminders_list 로 다른 이름":
        "more than one Reminders list has this name — keep one, or choose another name with stoner config set reminders_list",
    "만들기 {c} · 고치기 {u} · 지우기 {d} · 완료 가져옴 {p} · 지워짐 표시 {r} · 실패 {f}":
        "created {c} · updated {u} · deleted {d} · completion pulled {p} · marked removed {r} · failed {f}",
    "할 일 없음": "nothing to do",
    "메모 #{id} 는 미리알림에 연결된 적 없음": "memo #{id} was never linked to Reminders",
    "메모 #{id}: 다음 회차에 미리알림을 다시 만듦": "memo #{id}: the reminder will be created again on the next run",
    "메모 #{id} 미리알림에서 완료": "memo #{id} completed in Reminders",
    "메모 #{id} 미리알림에서 완료 해제": "memo #{id} reopened in Reminders",
    "연결 {n}건 지움": "removed {n} links",
}
t = i18n.translator(_EN)

ENABLED = "reminders_enabled"     # install-reminders 만 켬 (stoner config 로는 못 켬, memo._notify 가 같은 키를 봄)
LIST = "reminders_list"           # stoner config set 으로 바꿈 (cli.CONFIG_KEYS)
TITLE = "reminders_title"
TITLE_MODES = ("body", "id")
KINDS = ("note", "pending")       # 보내는 종류. approved·done 은 보내지 않음 (사용자 결정 2026-12-06)
TITLE_MAX = 80
MARK = re.compile(r"(?:^|\s)stoner #(\d+)\b")
PERMISSION_DENIED = "-1743"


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

    def empty(self) -> bool:
        return not (self.ops or self.pulls or self.links)


class Adapter(Protocol):
    def snapshot(self, list_name: str) -> tuple[str, dict[str, Remote]]: ...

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

def title_for(m, mode: str) -> str:
    """미리알림 제목. body: 본문 첫 줄(머리표 뺌) → 비밀값 가림 → 80자. id: 내용 없이 번호만."""
    from stoner import channels, memo
    if mode == "id":
        return t("stoner 메모 #{id}", id=m.id)
    first = memo._strip_tag((m.body or "").splitlines()[0] if m.body else "").strip()
    first = channels.redact(first)
    if len(first) > TITLE_MAX:
        first = first[:TITLE_MAX - 1].rstrip() + "…"
    return first or t("stoner 메모 #{id}", id=m.id)


def notes_for(memo_id: int) -> str:
    return f"stoner #{memo_id}"


def digest(title: str, due: float | None) -> str:
    return hashlib.sha256(json.dumps([title, due]).encode()).hexdigest()[:16]


def marker(notes: str) -> int | None:
    m = MARK.search(notes or "")
    return int(m[1]) if m else None


def eligible(m, users: set[int]) -> bool:
    return m.id in users and m.kind in KINDS


# ---------- 계획 (부수효과 없음) ----------

def _reconcile(m, link: Link, r: Remote, mode: str, now: float, plan: Plan) -> None:
    """연결된 메모 하나: 완료 체크 가져오기·충돌 판정·제목/기한 갱신."""
    want_done = m.done_at is not None
    if r.done != link.pushed_done and r.done != want_done:
        # 미리알림 쪽이 바뀜. stoner 쪽도 마지막으로 보낸 뒤 바뀌었고 그게 더 늦으면(같으면) stoner 가 이김
        touched = max(m.changed_at or 0, m.done_at or 0, m.created_at)
        if not (touched > link.pushed_at and touched >= (r.modified or 0)):
            plan.pulls.append((m.id, r.done))
            want_done = r.done
    title = title_for(m, mode)
    h = digest(title, m.until)
    new = replace(link, seen_modified=r.modified, pushed_done=want_done)
    if h != link.pushed_hash or r.done != want_done:
        plan.ops.append(Op("update", m.id, link.rid, title, notes_for(m.id), m.until, want_done))
        new = replace(new, pushed_hash=h, pushed_at=now)
    if new != link:
        plan.links[m.id] = new


def plan(memos: dict, users: set[int], links: dict[int, Link], list_id: str, remote: dict[str, Remote],
         mode: str, now: float) -> Plan:
    """memos: 대상 후보(열린 사용자 메모 + 연결된 메모), users: 사용자 메모 ID, links: 메모 ID → 연결,
    remote: rid → 미리알림 목록의 현재 항목."""
    out = Plan()
    linked = {lk.rid for lk in links.values()}
    recover: dict[int, Remote] = {}
    for r in remote.values():  # 만든 뒤 연결을 쓰기 전에 멈춘 항목: 메모 칸 'stoner #ID' 로 다시 이음
        mid = marker(r.notes)
        if r.rid not in linked and mid is not None and mid not in links:
            recover.setdefault(mid, r)
    for mid, link in links.items():
        if link.removed_at:
            continue
        m, r = memos.get(mid), remote.get(link.rid)
        if r is None:  # 미리알림에서 지움 → 메모는 열린 채, 다시 만들지 않음 (--relink 로 되살림)
            out.links[mid] = replace(link, removed_at=now)
        elif m is None or not eligible(m, users):  # 메모가 사라졌거나 대상에서 빠짐
            out.ops.append(Op("delete", mid, link.rid))
            out.links[mid] = None
        else:
            _reconcile(m, link, r, mode, now, out)
    for m in memos.values():
        if m.id in links or not eligible(m, users):
            continue
        if r := recover.get(m.id):
            _reconcile(m, Link(m.id, r.rid, list_id, "", False, 0.0), r, mode, now, out)  # 빈 해시 → 늘 갱신하고 연결을 씀
        elif m.done_at is None:
            out.ops.append(Op("create", m.id, "", title_for(m, mode), notes_for(m.id), m.until, False))
    return out


# ---------- DB ----------

_LINK_COLS = "memo_id, reminder_id, list_id, pushed_hash, pushed_done, pushed_at, seen_modified, removed_at"


def load_links(conn) -> dict[int, Link]:
    return {r[0]: Link(r[0], r[1], r[2], r[3], bool(r[4]), r[5], r[6], r[7])
            for r in conn.execute(f"SELECT {_LINK_COLS} FROM reminder_link")}


def load_memos(conn, links: dict[int, Link]) -> tuple[dict, set[int]]:
    """(대상 후보 메모, 그중 사람이 직접 남긴 메모 ID). 후보: 열린 사람 메모 + 연결된 메모(닫혔거나 종류가 바뀐 것 포함)."""
    from stoner import memo
    rows = conn.execute(f"SELECT {memo.COLUMNS} FROM memo WHERE done_at IS NULL AND {memo.HUMAN_SQL}").fetchall()
    memos = {r[0]: memo.Memo(*r) for r in rows}
    users = set(memos)
    missing = [i for i in links if i not in memos]
    for i in range(0, len(missing), 500):
        chunk = missing[i:i + 500]
        marks = ",".join("?" * len(chunk))
        for r in conn.execute(f"SELECT {memo.COLUMNS} FROM memo WHERE id IN ({marks})", chunk):
            memos[r[0]] = memo.Memo(*r)
        users |= {r[0] for r in conn.execute(f"SELECT id FROM memo WHERE id IN ({marks}) AND {memo.HUMAN_SQL}", chunk)}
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


def sync_once(conn, adapter: Adapter, now: float | None = None, dry_run: bool = False) -> tuple[Plan, list[Result]]:
    """한 회차. 미리알림 호출이 실패하면 ReminderError (DB 는 그대로). op 하나가 실패하면 그 메모의 연결은 안 바꿈 → 다음 회차에 다시."""
    from stoner import memo
    now = now or time.time()
    name = list_name(conn)
    list_id, remote = adapter.snapshot(name)
    links = load_links(conn)
    memos, users = load_memos(conn, links)
    p = plan(memos, users, links, list_id, remote, title_mode(conn), now)
    if dry_run or p.empty():
        return p, []
    for mid, done in p.pulls:  # 미리알림 체크 → 메모 (사람이 한 일이라 author 는 그대로)
        memo.done(conn, mid, now, undo=not done, notify=False)
        with conn:
            _log(conn, now, mid, done)
    results = adapter.apply(name, p.ops) if p.ops else []
    by_memo = {r.memo_id: r for r in results}
    with conn:
        for op in p.ops:
            r = by_memo.get(op.memo_id)
            if op.op == "create" and r and r.ok and r.rid:
                _write_link(conn, Link(op.memo_id, r.rid, list_id, digest(op.title, op.due), False, now))
        for mid, link in p.links.items():
            r = by_memo.get(mid)
            if r is not None and not r.ok and not (link is None and r.error == "-1728"):  # -1728: 이미 없음 → 지운 것으로
                continue
            if link is None:
                conn.execute("DELETE FROM reminder_link WHERE memo_id = ?", (mid,))
            else:
                _write_link(conn, link)
    return p, results


def relink(conn, memo_id: int) -> bool:
    """미리알림에서 지워진(또는 연결된) 메모의 연결을 지움 → 다음 회차에 다시 만듦 (열린 사용자 메모일 때)."""
    with conn:
        return conn.execute("DELETE FROM reminder_link WHERE memo_id = ?", (memo_id,)).rowcount > 0


def purge(conn, adapter: Adapter) -> int:
    """연결된 미리알림 항목만 지우고 연결을 비움 (목록 자체·사람이 넣은 항목은 그대로)."""
    links = [lk for lk in load_links(conn).values() if not lk.removed_at]
    if links:
        adapter.apply(list_name(conn), [Op("delete", lk.memo_id, lk.rid) for lk in links])
    with conn:
        n = conn.execute("DELETE FROM reminder_link").rowcount
    return n


# ---------- 비동기 실행 (메모 저장을 막지 않음) ----------

def _paths() -> tuple[Path, Path]:
    d = store.data_dir()
    return d / "reminders.lock", d / "reminders.dirty"


def command() -> list[str]:
    from stoner import distribution
    return [distribution.command(), "reminders", "sync", "--quiet"]


def kick(conn, memo_id: int | None = None) -> bool:
    """메모가 바뀐 뒤 부름: 켜져 있고 사용자 메모면 한 회차를 별도 프로세스로 띄우고 바로 돌아옴.
    어떤 실패도 삼킴 (메모 저장은 이미 끝남, launchd 회차가 다시 함). 띄웠으면 True."""
    try:
        if not enabled(conn):
            return False
        if memo_id is not None:
            from stoner import memo
            row = conn.execute(f"SELECT 1 FROM memo WHERE id = ? AND {memo.HUMAN_SQL} UNION ALL "
                               "SELECT 1 FROM reminder_link WHERE memo_id = ?", (memo_id, memo_id)).fetchone()
            if not row:
                return False
        _, dirty = _paths()
        dirty.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        dirty.touch(mode=0o600)
        subprocess.Popen(command(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True)
        return True
    except Exception:
        return False


def run(conn, adapter: Adapter, quiet: bool = False, dry_run: bool = False, rounds: int = 3) -> int:
    """잠금을 잡고 회차를 돌림. 다른 프로세스가 돌고 있으면 바로 0 (그쪽이 dirty 표시를 보고 한 번 더 돎).
    돌리는 동안 메모가 또 바뀌면(dirty) 최대 rounds 번까지 다시."""
    lock_path, dirty = _paths()
    lock_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        for _ in range(rounds):
            dirty.unlink(missing_ok=True)
            now = time.time()
            try:
                p, results = sync_once(conn, adapter, now, dry_run)
            except ReminderError as e:
                return _failed(conn, e.args[0] if e.args else "error", now)
            if not quiet:
                if dry_run:
                    for o in p.ops:
                        print(f"{o.op} #{o.memo_id}" + (f" {o.rid}" if o.rid else ""))
                    for mid, done in p.pulls:
                        print(f"{'done' if done else 'undo'} #{mid}")
                print(t("만들기 {c} · 고치기 {u} · 지우기 {d} · 완료 가져옴 {p} · 지워짐 표시 {r} · 실패 {f}",
                        **counts(p, results)) if not p.empty() else t("할 일 없음"))
            if any(not r.ok for r in results):
                print(f"reminders: failed ops {[(r.memo_id, r.error) for r in results if not r.ok]}", file=sys.stderr)
            if dry_run or not dirty.exists():
                return 0
        return 0
    finally:
        os.close(fd)


def _failed(conn, code: str, now: float) -> int:
    """미리알림 호출 실패: health 기록(코드만, 본문 없음) + 안내. 종료 코드 1."""
    from stoner import health
    health.observe(conn, "reminders_error", {"id": f"{int(now)}", "code": code}, now, source="reminders")
    conn.commit()
    if code == PERMISSION_DENIED:
        print(t("미리알림 권한 없음 → 시스템 설정 → 개인정보 보호 및 보안 → 자동화 에서 stoner(또는 터미널)의 '미리알림' 을 켤 것"),
              file=sys.stderr)
    elif code == "9001":
        print(t("같은 이름의 미리알림 목록이 둘 이상 — 하나만 남기거나 stoner config set reminders_list 로 다른 이름"),
              file=sys.stderr)
    else:
        print(t("미리알림 연동 실패: {code}", code=code), file=sys.stderr)
    return 1


def main(action: str, dry_run: bool = False, relink_id: int | None = None, quiet: bool = False) -> int:
    """stoner reminders sync [--dry-run] [--relink ID] [--quiet]."""
    conn = store.connect()
    if relink_id is not None:
        print(t("메모 #{id}: 다음 회차에 미리알림을 다시 만듦", id=relink_id) if relink(conn, relink_id)
              else t("메모 #{id} 는 미리알림에 연결된 적 없음", id=relink_id))
    if not enabled(conn):
        if not quiet:
            print(t("미리알림 연동이 꺼져 있음 → stoner install-reminders"))
        return 0
    from stoner import reminders_osa
    return run(conn, reminders_osa.OsaAdapter(), quiet=quiet, dry_run=dry_run)
