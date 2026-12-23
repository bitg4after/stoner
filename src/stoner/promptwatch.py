"""확인 창에 오래 멈춘 세션을 채널에 바로 알림 (stoner listen 감시 회차). 규격: docs/spec/watchdog-v1.md

hook 길(remote.py: PermissionRequest·Notification → 채널 버튼)은 여러 이유로 빠질 수 있음
- Notification 이 안 오거나, 시간이 지나 끝난 PreToolUse 기다림(mode=hook) 행에 묻힘
- 세션 터미널을 몰라 건너뜀(remote._surface), 채널 일을 받은 세션으로 안 보임(remote.from_channel)
- 버튼이 만료(remote_answer_ttl_sec)된 뒤 다시 알리지 않는 창 (위험 작업·dispatcher 자신의 창)
- 새 Claude 권한 창 형식(맨 아래 'ctrl+x y … · ctrl+x d deny')은 예전 화면 문구로 안 잡힘
그래서 hook 기록(session_wait 의 권한·질문 대기)이나 화면(remote.dialog_shown)으로 확인 창이 watchdog_prompt_sec 넘게
열려 있으면 채널에 한 번 알림.
- 대상: 살아 있는 dispatcher · stoner 가 띄운 작업 세션 · 채널 일을 받은 세션, 자리 비움(remote_away)이면 전부
- 대기 하나에 알림 하나: watchdog 표(kind=prompt-wait, ref=세션, since=대기 시작)에 알린 시각을 남기고, 대기가 풀리거나
  다른 대기로 바뀌면 지움
- 그 대기를 이미 채널 글(버튼·위험 안내·Codex 승인 대기 안내)로 올렸으면 따로 안 보냄. dispatcher 자신의 창은 예외
  (채널 요청이 다 밀리므로 늘 알림) — 단 stoner watchdog(failover)이 그 창을 이미 알렸으면 안 보냄
- 알림은 dispatcher 를 거치지 않고 채널로 바로 (ingress.notify): dispatcher 가 바로 그 창에 멈췄을 수 있음
- 화면은 조용한 세션(턴이 열린 채 hook 활동이 SCREEN_QUIET 넘게 없음)만, 세션마다 SCREEN_EVERY 초에 한 번 읽음
- 한 회차에 화면 읽기는 READ_BUDGET 초까지만 시작하고 남은 세션은 다음 회차로 넘김 (_Reads, 순서는 _read_order). 이 감시는 채널 회신·승인 버튼을
  보내는 스레드에서 돌아서, 세션이 많을 때 한꺼번에 읽으면 그만큼 회신이 밀림 (2026-12-23: 세션 27개에 약 8초)"""
import sqlite3
import time

from stoner import adapters, i18n, store

_EN = {
    "🛑 디스패처 {name} 가 확인 창에 {ago}째 멈춤 ({what}) — 답할 때까지 채널 요청이 처리되지 않음. 컴퓨터에서 확인해 주세요":
        "🛑 Dispatcher {name} has been stuck at a prompt for {ago} ({what}) — channel requests wait until it is answered. "
        "Please answer on the computer",
    "⏳ {name} 확인 창 {ago}째 대기 ({what}) — 컴퓨터에서 확인해 주세요 (/pending)":
        "⏳ {name} has been waiting at a prompt for {ago} ({what}) — please answer on the computer (/pending)",
    "권한 확인": "permission",
    "질문": "question",
    "화면에서 감지": "seen on screen",
    "위험: {kind}": "risky: {kind}",
}
t = i18n.translator(_EN)

KIND = "prompt-wait"     # watchdog 표 기록 종류
SETTING = "watchdog_prompt_sec"
SCREEN_QUIET = 60.0      # 턴이 열린 채 hook 활동이 이만큼 없을 때만 화면을 읽음 (작업 중인 세션은 안 읽음)
SCREEN_EVERY = 60.0      # 같은 세션 화면은 이 간격으로만 다시 읽음 (cmux·herdr·Orca 호출을 아낌)
READ_BUDGET = 0.5        # 한 회차에 화면 읽기를 새로 시작할 수 있는 시간 (초). 적어도 하나는 읽음
WAITING_FIRST = 600.0    # 읽는 순서: 디스패처·확인 창이 떠 있다고 아는 세션은 이만큼 더 미뤄진 것처럼 앞에 둠
MOVED_FIRST = 300.0      # 마지막으로 읽은 뒤 움직인(또는 한 번도 안 읽은) 세션
WAIT_LEAD = 15.0         # 대기 시작보다 이만큼 먼저 만든 채널 글까지 그 대기의 글로 봄 (PermissionRequest 기록 → 대기 순서 차이)
WAIT_REASONS = ("permission", "question")

SCREEN_MISSES = 3         # 화면으로만 본 대기는 새로 읽은 화면에서 이만큼 연달아 안 보여야 풀린 것으로 봄 (한 번 읽기 실패로 다시 알리지 않게)
FAILOVER_MARGIN = 180.0  # stoner watchdog(failover)이 디스패처 창을 먼저 알릴 여유 (감시기는 1분마다)

_screens: dict[str, tuple[float, float, str]] = {}  # 세션 → (읽은 시각, 그때 last_seen_at, 화면 상태)
_postponed: dict[str, float] = {}  # 세션 → 읽을 차례인데 처음 넘긴 시각 (읽으면 지움)


class _Later(Exception):
    """이번 회차의 화면 읽기 시간을 다 씀 → 이 세션은 다음 회차에 판정."""


class _Reads:
    """한 회차의 화면 읽기: cmux 탭 목록은 한 번만 읽어 나눠 쓰고, READ_BUDGET 이 지나면 더 읽지 않음."""

    def __init__(self, budget: float | None = READ_BUDGET):
        self.budget, self.started, self.tabs = budget, None, []

    def surfaces(self) -> list[dict]:
        self.tabs = self.tabs or adapters.cmux_surfaces()  # 못 읽었으면(빈 목록) 다음 세션 때 다시 읽음
        return self.tabs

    def read(self, conn: sqlite3.Connection, sid: str) -> str:
        from stoner import remote
        if self.started is None:
            self.started = time.monotonic()
        elif self.budget is not None and time.monotonic() - self.started >= self.budget:
            raise _Later
        row = conn.execute("SELECT pid FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
        term = adapters.terminal_of(row[0] if row else None, sid, surfaces=self.surfaces)
        return remote._screen(term) if term else ""


def _read_order(conn: sqlite3.Connection, ids, disp: set[str], now: float) -> list[str]:
    """화면을 읽을 순서: 미뤄진 시간 + 우선 가산이 큰 순. 가산이 정해져 있어 우선이 아닌 세션도 오래 미뤄지면 앞으로 옴."""
    seen = dict(conn.execute("SELECT session_id, last_seen_at FROM agent_session WHERE ended_at IS NULL"))
    waits = {sid for (sid,) in conn.execute(
        f"SELECT session_id FROM session_wait WHERE cleared_at IS NULL AND reason IN ({','.join('?' * len(WAIT_REASONS))})",
        WAIT_REASONS)}

    def key(sid: str) -> tuple[float, float]:
        cached = _screens.get(sid)
        first = 0.0
        if sid in disp or sid in waits or (cached and cached[2] in DIALOG_STATES):
            first = WAITING_FIRST
        elif not cached or cached[1] != seen.get(sid):
            first = MOVED_FIRST
        return -(now - _postponed.get(sid, now) + first), cached[0] if cached else 0.0

    return sorted(ids, key=key)


def _watched(conn: sqlite3.Connection, sid: str) -> bool:
    from stoner import remote
    if remote.away(conn):
        return True
    if conn.execute("SELECT 1 FROM spawned_work WHERE session_id = ? AND closed_at IS NULL", (sid,)).fetchone():
        return True
    return remote.from_channel(conn, sid)


DIALOG_STATES = ("dialog", "card")


def screen_state(screen: str | None) -> str:
    """card(새 단축키 줄 창) · dialog(그 밖의 확인 창) · busy(작업 중 표시) · other(그 밖) · unknown(못 읽음)."""
    from stoner import remote, watchdog
    if not screen or not screen.strip():
        return "unknown"
    if remote.card_shown(screen):
        return "card"  # 새 단축키 줄 창 — 턴이 끝난 뒤에도 떠 있음
    if remote.dialog_shown(screen):
        return "dialog"
    if any(m in screen.lower() for m in watchdog.BUSY_MARKS):
        return "busy"
    return "other"


def _screen(conn: sqlite3.Connection, sid: str, seen: float, now: float, screen=None, reads: _Reads | None = None) -> str:
    """그 세션 화면 상태 (SCREEN_EVERY 동안은 지난 결과). screen: 터미널을 읽는 대신 쓸 글 (테스트용).
    이번 회차에 더 읽을 수 없으면 _Later."""
    cached = _screens.get(sid)
    if cached and cached[1] == seen and now - cached[0] < SCREEN_EVERY:
        return cached[2]
    if screen is None:
        screen = (reads or _Reads()).read(conn, sid)
    state = screen_state(screen)
    _screens[sid] = (now, seen, state)
    _postponed.pop(sid, None)
    return state


def waiting(conn: sqlite3.Connection, sid: str, now: float, wait_sec: float, screen=None,
            reads: _Reads | None = None) -> tuple[float, bool] | None:
    """(대기 시작, 화면으로만 봤는지) 또는 None. hook 기록이 먼저, 없으면 조용한 세션 화면.
    hook 기록은 PostToolUse 에만 풀려서 터미널에서 허용한 뒤 도구가 오래 돌면 계속 열려 있음 → 알릴 때가 됐는데 화면이
    작업 중(확인 창 없음)이면 대기로 보지 않음."""
    row = conn.execute("SELECT last_seen_at, turn_ended_at FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    if not row:
        return None
    seen, ended = row[0] or 0.0, row[1]
    wait = conn.execute(
        f"SELECT since FROM session_wait WHERE session_id = ? AND cleared_at IS NULL "
        f"AND reason IN ({','.join('?' * len(WAIT_REASONS))})", (sid, *WAIT_REASONS)).fetchone()
    if wait and not (ended and ended > wait[0]):  # 대기 뒤 턴이 끝났으면 정리 hook 이 빠져 남은 기록
        if now - wait[0] >= wait_sec and _screen(conn, sid, seen, now, screen, reads) == "busy":
            return None
        return wait[0], False
    if now - seen < SCREEN_QUIET:
        return None
    state = _screen(conn, sid, seen, now, screen, reads)
    if ended and ended >= seen:  # 마지막 hook 이 Stop: 예전 형식 창은 없음. auto mode 거부 카드는 턴이 끝난 뒤에 뜸 (12-20 실측)
        return (seen, True) if state == "card" else None
    return (seen, True) if state in DIALOG_STATES else None


def _posted(conn: sqlite3.Connection, sid: str, since: float) -> bool:
    """그 대기를 이미 채널 글로 올렸는지 (remote.post·runask·Codex 승인 대기 안내 모두 sent_at 을 남김)."""
    return conn.execute("SELECT 1 FROM remote_ask WHERE session_id = ? AND created_at >= ? AND sent_at IS NOT NULL "
                        "AND external_id IS NOT NULL LIMIT 1", (sid, since - WAIT_LEAD)).fetchone() is not None


def _failover_told(conn: sqlite3.Connection, sid: str, since: float) -> bool:
    from stoner import failover
    return conn.execute("SELECT 1 FROM watchdog WHERE kind = ? AND ref = ? AND alerted_at >= ?",
                        (failover.KIND, sid, since)).fetchone() is not None


def _failover_wait(conn: sqlite3.Connection, now: float) -> float | None:
    """stoner watchdog(failover)이 돌고 있고 디스패처 확인 창을 보면 그 기준 초 (그 뒤 FAILOVER_MARGIN 까지는 맡김), 아니면 None."""
    from stoner import failover
    dialog = failover.setting(conn, "failover_dialog_sec")
    checked = float(store.get_setting(conn, failover.CHECKED_KEY, "0") or 0)
    return dialog if dialog > 0 and 0 <= now - checked <= failover.LEASE_SEC else None


def _what(conn: sqlite3.Connection, sid: str, since: float, screen_only: bool, reason: str | None) -> str:
    from stoner import remote
    row = conn.execute("SELECT kind, tool_name, danger FROM remote_ask WHERE session_id = ? AND kind != 'question' "
                       "AND created_at >= ? ORDER BY created_at DESC LIMIT 1", (sid, since - WAIT_LEAD)).fetchone()
    parts = []
    if row:
        parts.append(row[1] or t("질문" if row[0] == "choice" else "권한 확인"))
        if row[2] and row[2] != "?":
            parts.append(t("위험: {kind}", kind=remote.t(row[2])))
    else:
        parts.append(t("질문" if reason == "question" else "권한 확인"))
    if screen_only:
        parts.append(t("화면에서 감지"))
    return " · ".join(parts)


def _forget(conn: sqlite3.Connection, prior: dict, gone: list[str], ids: dict) -> None:
    """풀린 대기의 기록을 지움. 화면으로만 본 대기는 세션이 그대로 조용하면 새로 읽은 화면에서 SCREEN_MISSES 번 연달아
    안 보일 때만 (읽기 실패·화면 갱신 중 한 번으로 지우면 같은 창을 다시 알림)."""
    drop = []
    for ref in gone:
        since, _, screen_only, misses, counted = prior[ref]
        cached = _screens.get(ref)
        seen = conn.execute("SELECT last_seen_at FROM agent_session WHERE session_id = ?", (ref,)).fetchone()
        quiet = ref in ids and seen and abs((seen[0] or 0) - since) < 1
        if screen_only and quiet and cached and cached[2] not in DIALOG_STATES:
            if cached[0] > (counted or 0):
                misses += 1
                with conn:
                    conn.execute("UPDATE watchdog SET attempts = ?, attempt_at = ? WHERE kind = ? AND ref = ?",
                                 (misses, cached[0], KIND, ref))
            if misses < SCREEN_MISSES:
                continue
        drop.append(ref)
    if drop:
        with conn:
            conn.executemany("DELETE FROM watchdog WHERE kind = ? AND ref = ?", [(KIND, ref) for ref in drop])


def check(conn: sqlite3.Connection, now: float, live=None, log=lambda *_: None, screens: dict | None = None,
          budget: float | None = READ_BUDGET) -> list[str]:
    """한 회차. 채널로 보낼 알림 글 목록. screens: 세션 → 화면 글 (테스트용, 주면 터미널을 읽지 않음).
    budget: 화면 읽기를 새로 시작할 수 있는 시간 (None 이면 끝까지 읽음: 한 회차만 도는 listen --once)."""
    from stoner import account, ingress, watchdog
    wait_sec = watchdog.setting(conn, SETTING)
    if wait_sec <= 0:
        return []
    if live is None:
        from stoner import agents
        live = agents.live_sessions()
    ids = store.live_ids(conn, live)
    role = ingress.get_role(conn)
    disp = set(store.session_chain(conn, role.session_id)) if role else set()
    blocked = account.blocked(conn)
    prior = {ref: (since, alerted, tried == "screen", attempts or 0, attempt_at) for ref, since, alerted, tried, attempts, attempt_at
             in conn.execute("SELECT ref, since, alerted_at, tried, attempts, attempt_at FROM watchdog WHERE kind = ?", (KIND,))}
    waits: set[str] = set()
    out: list[str] = []
    reads = _Reads(budget)
    for sid in _read_order(conn, ids, disp, now):
        s = watchdog.load_session(conn, sid)
        if not s or s.continued_in or (blocked and s.agent == "claude"):
            continue
        is_disp = sid in disp
        if not is_disp and not _watched(conn, sid):
            continue
        try:
            found = waiting(conn, sid, now, wait_sec, None if screens is None else screens.get(sid, ""), reads)
        except _Later:
            _postponed.setdefault(sid, now)
            waits.add(sid)  # 아직 모름: 이미 알린 기록을 지우지 않고 다음 회차에 다시 봄
            continue
        if not found or now - found[0] > watchdog.WINDOW:
            continue
        since, screen_only = found
        waits.add(sid)
        old = prior.get(sid)
        if old and abs(old[0] - since) < 1 and old[1]:
            if old[3]:  # 화면에서 다시 보임 → 놓친 횟수 초기화
                with conn:
                    conn.execute("UPDATE watchdog SET attempts = 0 WHERE kind = ? AND ref = ?", (KIND, sid))
            continue  # 이 대기는 이미 알림 (또는 채널 글로 올라가 있어 넘김)
        due = wait_sec
        if is_disp and (fo := _failover_wait(conn, now)) is not None:
            due = max(wait_sec, fo + FAILOVER_MARGIN)  # 디스패처 창은 failover 알림(교체 버튼)에 먼저 맡김
        if now - since < due:
            continue
        told = _failover_told(conn, sid, since) if is_disp else _posted(conn, sid, since)
        reason = conn.execute("SELECT reason FROM session_wait WHERE session_id = ? AND cleared_at IS NULL",
                              (sid,)).fetchone()
        what = _what(conn, sid, since, screen_only, reason[0] if reason else None)
        ago = watchdog._ago(now - since)
        with conn:
            conn.execute("INSERT INTO watchdog (kind, ref, since, attempts, alerted_at, tried) VALUES (?, ?, ?, 0, ?, ?) "
                         "ON CONFLICT(kind, ref) DO UPDATE SET since = excluded.since, alerted_at = excluded.alerted_at, "
                         "attempts = 0, attempt_at = NULL, tried = excluded.tried",
                         (KIND, sid, since, now, "screen" if screen_only else "hook"))
        if told:
            continue
        if is_disp:
            out.append(t("🛑 디스패처 {name} 가 확인 창에 {ago}째 멈춤 ({what}) — 답할 때까지 채널 요청이 처리되지 않음. "
                         "컴퓨터에서 확인해 주세요", name=s.name, ago=ago, what=what))
        else:
            out.append(t("⏳ {name} 확인 창 {ago}째 대기 ({what}) — 컴퓨터에서 확인해 주세요 (/pending)",
                         name=s.name, ago=ago, what=what))
    if gone := [ref for ref in prior if ref not in waits]:
        _forget(conn, prior, gone, ids)
    for known in (_screens, _postponed):
        for sid in [k for k in known if k not in ids]:
            known.pop(sid, None)
    return out
