"""stoner 가 띄운 세션의 터미널 탭 닫기 (`stoner close`, failover.close_old).

에이전트 세션은 터미널 탭을 직접 닫지 못함 (cmux 탭 닫기는 Claude 권한 확인에 걸림) → stoner 가 대신 닫되, 닫아도 되는지는
stoner 가 기록으로 확인함 (부르는 세션의 말을 믿지 않음):
  - stoner 가 띄운 기록이 있는 세션만: `--to new` 작업 세션(spawned_work) · 디스패처로 띄운 세션(spawned_session).
    사용자가 직접 연 탭은 닫지 않음
  - 지금 디스패처는 닫지 않음
  - 작업 세션은 끝났을 때만: 그 세션 앞으로 온 handoff 가 모두 끝난 상태(completed·failed·declined)이고 못 받은 메시지가 없음.
    옛 디스패처는 못 받은 메시지를 지금 디스패처로 옮긴 뒤 닫음
  - 쉬고 있을 때만: 프로세스 목록으로 확인한 그 세션의 터미널 화면에 작업 중·확인 창 표시가 없고 최근 hook 활동이 없음
닫으면 그 탭의 에이전트 프로세스도 끝남. 대화는 남아서 `claude --resume <ID>` (Codex 는 `codex resume <ID>`) 로 다시 열 수 있음."""
import sqlite3

from stoner import adapters, i18n, store, watchdog

_EN = {
    "모르는 세션": "unknown session",
    "세션 ID 앞부분이 여러 세션과 맞음": "the ID prefix matches several sessions",
    "stoner 가 띄운 세션이 아님 (사용자가 연 탭은 닫지 않음)": "not a session stoner spawned (tabs the user opened are never closed)",
    "stoner 가 이미 한 번 닫은 세션 (다시 연 탭은 닫지 않음)":
        "stoner already closed this session once (a reopened tab is never closed)",
    "지금 dispatcher 는 닫지 않음": "the current dispatcher is never closed",
    "프로세스 없음 (이미 끝난 세션)": "no process (the session has already ended)",
    "끝나지 않은 일 있음: {ids} (그 세션이 stoner ack <id> --state completed 한 뒤에)":
        "unfinished work: {ids} (after that session runs stoner ack <id> --state completed)",
    "아직 못 받은 메시지 {n}건": "{n} undelivered messages",
    "못 받은 메시지를 넘겨받을 dispatcher 없음": "no dispatcher to take over its undelivered messages",
    "쉬는 중이 아니거나 화면을 확인 못 함 (작업 중·확인 창·최근 {sec}초 안 활동)":
        "not idle, or its screen cannot be checked (working, at a prompt, or active within {sec}s)",
    "터미널 닫기 실패": "closing the terminal failed",
    "닫음 (다시 열기: {cmd})": "closed (reopen: {cmd})",
}
t = i18n.translator(_EN)

OPEN_STATES = ("submitted", "accepted", "working")
WORK_KEEP_SEC = 30 * 86400  # 작업 세션을 띄운 기록을 이만큼 남김


def record_work(conn: sqlite3.Connection, session_id: str, now: float) -> None:
    """`--to new` 로 띄운 작업 세션 기록 (ingress.handoff_new). 커밋은 부른 쪽."""
    conn.execute("DELETE FROM spawned_work WHERE spawned_at < ?", (now - WORK_KEEP_SEC,))
    conn.execute("INSERT OR REPLACE INTO spawned_work (session_id, spawned_at) VALUES (?, ?)", (session_id, now))


TABLES = {"work": "spawned_work", "dispatcher": "spawned_session"}


def kind_of(conn: sqlite3.Connection, sid: str) -> tuple[str | None, bool]:
    """stoner 가 띄운 기록: ('work' | 'dispatcher' | None(기록 없음 → 닫지 않음), stoner 가 이미 한 번 닫았는지)."""
    for kind, table in TABLES.items():
        row = conn.execute(f"SELECT closed_at FROM {table} WHERE session_id = ?", (sid,)).fetchone()
        if row:
            return kind, row[0] is not None
    return None, False


def find(conn: sqlite3.Connection, ref: str) -> list[str]:
    """세션 ID 또는 그 앞부분(8자 이상)과 맞는 세션 ID 들."""
    if len(ref) < 8:
        return []
    return [r[0] for r in conn.execute("SELECT session_id FROM agent_session WHERE substr(session_id, 1, ?) = ? LIMIT 2",
                                       (len(ref), ref))]


def reopen(conn: sqlite3.Connection, sid: str) -> str:
    """닫은 세션을 다시 여는 명령 (그 세션의 에이전트에 맞게)."""
    row = conn.execute("SELECT agent FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    return f"codex resume {sid}" if row and row[0] == "codex" else f"claude --resume {sid}"


def idle_terminal(s: watchdog.Session, pid: int, now: float, idle_sec: float) -> adapters.Term | None:
    """그 세션이 도는 터미널 — 분명히 쉬고 있을 때만 (아니면 None). pid 는 프로세스 목록으로 확인한 값이어야 함
    (기록된 pid 는 다른 프로세스가 물려받았을 수 있음). 화면을 못 읽으면 쉬는지 알 수 없으므로 None."""
    from stoner import remote
    if now - s.last_seen_at < idle_sec:
        return None
    term = adapters.terminal_of(pid, s.session_id)
    scr = remote._screen(term) if term else ""
    # 작업 중 표시는 대소문자를 가리지 않고 봄 (ingress.nudge 가 Codex 화면을 볼 때와 같음)
    if not scr.strip() or any(m in scr for m in remote.DIALOG_MARKS) or any(m in scr.lower() for m in watchdog.BUSY_MARKS):
        return None
    return term


def close(conn: sqlite3.Connection, sid: str, now: float, live=None, idle_sec: float | None = None) -> tuple[bool, str]:
    """그 세션의 터미널 탭을 닫음. (닫았는지, 결과 또는 닫지 않은 이유). idle_sec: 이만큼 hook 활동이 없어야 쉬는 것으로 봄
    (기본 watchdog_busy_sec)."""
    from stoner import agents, ingress, remote
    kind, closed = kind_of(conn, sid)
    if not kind:
        return False, t("stoner 가 띄운 세션이 아님 (사용자가 연 탭은 닫지 않음)")
    if closed:  # 그 뒤에 살아 있다면 사용자가 claude --resume 으로 다시 연 것 (같은 세션 ID) → 사용자 탭
        return False, t("stoner 가 이미 한 번 닫은 세션 (다시 연 탭은 닫지 않음)")
    role = ingress.get_role(conn)
    if role and role.session_id == store.resolve_session(conn, sid):
        return False, t("지금 dispatcher 는 닫지 않음")
    live = agents.live_sessions() if live is None else live
    pid = store.live_ids(conn, live).get(sid)
    s = watchdog.load_session(conn, sid)
    if not pid or not s or s.continued_in:
        return False, t("프로세스 없음 (이미 끝난 세션)")
    unread = [m for m, _ in watchdog.undelivered(conn, now).get(sid, [])]
    if kind == "work":
        left = [r[0] for r in conn.execute(
            f"SELECT id FROM message WHERE to_type = 'session' AND to_value = ? AND kind = 'handoff' "
            f"AND state IN ({','.join('?' * len(OPEN_STATES))}) AND (expires_at IS NULL OR expires_at > ?) "
            "ORDER BY created_at", (sid, *OPEN_STATES, now))]
        if left:
            return False, t("끝나지 않은 일 있음: {ids} (그 세션이 stoner ack <id> --state completed 한 뒤에)",
                            ids=" ".join(f"#{m}" for m in left[:5]))
        if unread:
            return False, t("아직 못 받은 메시지 {n}건", n=len(unread))
    elif unread and not role:
        return False, t("못 받은 메시지를 넘겨받을 dispatcher 없음")
    idle_sec = watchdog.setting(conn, "watchdog_busy_sec") if idle_sec is None else idle_sec
    term = idle_terminal(s, pid, now, idle_sec)
    if not term:
        return False, t("쉬는 중이 아니거나 화면을 확인 못 함 (작업 중·확인 창·최근 {sec}초 안 활동)", sec=int(idle_sec))
    if kind == "dispatcher" and role:
        with conn:
            ingress.readdress(conn, role.session_id, now, old_sid=sid)
    if not remote.close(term):
        return False, t("터미널 닫기 실패")
    with conn:  # 한 번만 닫음: 닫은 기록은 띄운 기록과 같이 남음 (사용자가 다시 연 뒤에 또 닫지 않게)
        conn.execute(f"UPDATE {TABLES[kind]} SET closed_at = ? WHERE session_id = ?", (now, sid))
    return True, t("닫음 (다시 열기: {cmd})", cmd=reopen(conn, sid))


def close_ref(conn: sqlite3.Connection, ref: str, now: float, live=None) -> tuple[bool, str, str]:
    """`stoner close <세션 ID 또는 앞부분>`: (닫았는지, 세션 이름, 결과 또는 이유)."""
    from stoner import remote
    found = find(conn, ref)
    if len(found) != 1:
        return False, ref, t("세션 ID 앞부분이 여러 세션과 맞음") if found else t("모르는 세션")
    ok, text = close(conn, found[0], now, live)
    return ok, remote._name(conn, found[0]), text
