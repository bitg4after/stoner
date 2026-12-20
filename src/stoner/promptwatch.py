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
- 화면은 조용한 세션(턴이 열린 채 hook 활동이 SCREEN_QUIET 넘게 없음)만, 세션마다 SCREEN_EVERY 초에 한 번 읽음"""
import sqlite3

from stoner import i18n, store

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
WAIT_LEAD = 15.0         # 대기 시작보다 이만큼 먼저 만든 채널 글까지 그 대기의 글로 봄 (PermissionRequest 기록 → 대기 순서 차이)
WAIT_REASONS = ("permission", "question")

_screens: dict[str, tuple[float, float, bool]] = {}  # 세션 → (읽은 시각, 그때 last_seen_at, 확인 창이 보였는지)


def _watched(conn: sqlite3.Connection, sid: str) -> bool:
    from stoner import remote
    if remote.away(conn):
        return True
    if conn.execute("SELECT 1 FROM spawned_work WHERE session_id = ? AND closed_at IS NULL", (sid,)).fetchone():
        return True
    return remote.from_channel(conn, sid)


def _screen_dialog(conn: sqlite3.Connection, sid: str, seen: float, now: float, screen=None) -> bool:
    """그 세션 화면 맨 아래에 확인 창이 보이는지 (SCREEN_EVERY 동안은 지난 결과). 터미널을 모르면 False."""
    from stoner import remote
    cached = _screens.get(sid)
    if cached and cached[1] == seen and now - cached[0] < SCREEN_EVERY:
        return cached[2]
    if screen is None:
        term = remote._surface(conn, sid)
        screen = remote._screen(term) if term else ""
    shown = remote.dialog_shown(screen)
    _screens[sid] = (now, seen, shown)
    return shown


def waiting(conn: sqlite3.Connection, sid: str, now: float, screen=None) -> tuple[float, bool] | None:
    """(대기 시작, 화면으로만 봤는지) 또는 None. hook 기록이 먼저, 없으면 조용한 세션 화면.
    screen: 화면을 읽는 대신 쓸 글 (테스트용)."""
    row = conn.execute("SELECT last_seen_at, turn_ended_at FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    if not row:
        return None
    seen, ended = row[0] or 0.0, row[1]
    wait = conn.execute(
        f"SELECT since FROM session_wait WHERE session_id = ? AND cleared_at IS NULL "
        f"AND reason IN ({','.join('?' * len(WAIT_REASONS))})", (sid, *WAIT_REASONS)).fetchone()
    if wait and not (ended and ended > wait[0]):  # 대기 뒤 턴이 끝났으면 정리 hook 이 빠져 남은 기록
        return wait[0], False
    if ended and ended >= seen:  # 마지막 hook 이 Stop: 쉬는 중이라 확인 창이 아님
        return None
    if now - seen < SCREEN_QUIET:
        return None
    return (seen, True) if _screen_dialog(conn, sid, seen, now, screen) else None


def _posted(conn: sqlite3.Connection, sid: str, since: float) -> bool:
    """그 대기를 이미 채널 글로 올렸는지 (remote.post·runask·Codex 승인 대기 안내 모두 sent_at 을 남김)."""
    return conn.execute("SELECT 1 FROM remote_ask WHERE session_id = ? AND created_at >= ? AND sent_at IS NOT NULL "
                        "AND external_id IS NOT NULL LIMIT 1", (sid, since - WAIT_LEAD)).fetchone() is not None


def _failover_told(conn: sqlite3.Connection, sid: str, since: float) -> bool:
    from stoner import failover
    return conn.execute("SELECT 1 FROM watchdog WHERE kind = ? AND ref = ? AND alerted_at >= ?",
                        (failover.KIND, sid, since)).fetchone() is not None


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


def check(conn: sqlite3.Connection, now: float, live=None, log=lambda *_: None, screens: dict | None = None) -> list[str]:
    """한 회차. 채널로 보낼 알림 글 목록. screens: 세션 → 화면 글 (테스트용, 주면 터미널을 읽지 않음)."""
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
    prior = {ref: (since, alerted) for ref, since, alerted in
             conn.execute("SELECT ref, since, alerted_at FROM watchdog WHERE kind = ?", (KIND,))}
    waits: set[str] = set()
    out: list[str] = []
    for sid in ids:
        s = watchdog.load_session(conn, sid)
        if not s or s.continued_in or (blocked and s.agent == "claude"):
            continue
        is_disp = sid in disp
        if not is_disp and not _watched(conn, sid):
            continue
        found = waiting(conn, sid, now, None if screens is None else screens.get(sid, ""))
        if not found or now - found[0] > watchdog.WINDOW:
            continue
        since, screen_only = found
        waits.add(sid)
        old = prior.get(sid)
        if old and abs(old[0] - since) < 1 and old[1]:
            continue  # 이 대기는 이미 알림 (또는 채널 글로 올라가 있어 넘김)
        if now - since < wait_sec:
            continue
        told = _failover_told(conn, sid, since) if is_disp else _posted(conn, sid, since)
        reason = conn.execute("SELECT reason FROM session_wait WHERE session_id = ? AND cleared_at IS NULL",
                              (sid,)).fetchone()
        what = _what(conn, sid, since, screen_only, reason[0] if reason else None)
        ago = watchdog._ago(now - since)
        with conn:
            conn.execute("INSERT INTO watchdog (kind, ref, since, attempts, alerted_at) VALUES (?, ?, ?, 0, ?) "
                         "ON CONFLICT(kind, ref) DO UPDATE SET since = excluded.since, alerted_at = excluded.alerted_at",
                         (KIND, sid, since, now))
        if told:
            continue
        if is_disp:
            out.append(t("🛑 디스패처 {name} 가 확인 창에 {ago}째 멈춤 ({what}) — 답할 때까지 채널 요청이 처리되지 않음. "
                         "컴퓨터에서 확인해 주세요", name=s.name, ago=ago, what=what))
        else:
            out.append(t("⏳ {name} 확인 창 {ago}째 대기 ({what}) — 컴퓨터에서 확인해 주세요 (/pending)",
                         name=s.name, ago=ago, what=what))
    gone = [ref for ref in prior if ref not in waits]
    if gone:
        with conn:
            conn.executemany("DELETE FROM watchdog WHERE kind = ? AND ref = ?", [(KIND, ref) for ref in gone])
    for sid in [k for k in _screens if k not in ids]:
        _screens.pop(sid, None)
    return out
