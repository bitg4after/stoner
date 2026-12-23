"""띄웠지만 시작하지 못한 작업 세션을 찾아 한 번 알림.

시작 창(새 MCP 서버 고르기·폴더 신뢰 등)에 멈추면 hook 이 아직 안 돌아 세션 기록이 없음 → 메시지 감시(watchdog)·확인 창 감시
(promptwatch)가 모두 건너뛰어, 넘긴 일이 아무 말 없이 멈춰 있었음. 창 문구는 버전마다 바뀌므로 문구로 찾지 않고
'띄운 지 한참인데 첫 지시를 받은 기록이 없음' 으로 찾고, 지금 화면을 그대로 보여 줌."""
import re
import sqlite3
from dataclasses import dataclass

from stoner import adapters, i18n, watchdog
from stoner.proc import run

_EN = {
    "⚠️ 띄운 세션이 {ago}째 시작하지 않음: {name}": "⚠️ A session stoner started has not begun for {ago}: {name}",
    "맡긴 일: #{id}": "Its work: #{id}",
    "화면:": "Screen:",
    "프로세스 없음 — 시작하다 끝났거나 탭이 닫힘": "no process: it exited while starting, or the tab was closed",
    "화면을 못 읽음": "its screen could not be read",
    "Codex 세션이라 프로세스를 찾지 못함 — 탭이 떠 있는지 직접 확인": "a Codex session, whose process cannot be looked up: check whether its tab is open",
    "할 수 있는 것: 탭이 멈춰 있으면 그 탭에서 답하기 · 탭이 없으면 다른 세션에 넘기기":
        "Options: answer in that tab if it is waiting · hand the work to another session if there is no tab",
    "할 수 있는 것: 그 탭에서 골라 주면 이어서 시작함 · 다른 세션에 넘기기":
        "Options: answer it in that tab and it goes on · hand the work to another session",
    "할 수 있는 것: 다른 세션에 넘기기": "Options: hand the work to another session",
    "시작 못 함 ({n}개) — 그 탭의 창에 답하면 시작함": "not started ({n}) — each begins once you answer in its tab",
}
t = i18n.translator(_EN)

KIND = "unstarted"          # watchdog 기록 종류: 세션마다 한 번
SETTING = "watchdog_unstarted_sec"
BUSY_AGAIN_SEC = 60.0       # 일하는 중으로 보인 세션은 이만큼 뒤에 다시 봄 (회차마다 프로세스·화면을 읽지 않게)
SCREEN_KEEP = 8             # 알림에 넣을 화면 줄 수
_EDGE = " │┃|╭╰╮╯─━"
_busy_until: dict[str, float] = {}


@dataclass
class Unstarted:
    session_id: str
    title: str
    handoff_id: str | None
    since: float
    alive: bool | None  # None = 알 수 없음 (Codex)
    screen: list[str]

    @property
    def why(self) -> str:
        if self.alive is None:
            return t("Codex 세션이라 프로세스를 찾지 못함 — 탭이 떠 있는지 직접 확인")
        if not self.alive:
            return t("프로세스 없음 — 시작하다 끝났거나 탭이 닫힘")
        return " / ".join(self.screen[:2]) if self.screen else t("화면을 못 읽음")


def _pids() -> dict[str, int]:
    """세션 ID → 프로세스. 시작 창에 멈춘 Claude 는 실행 중 세션 목록에 아직 없어 명령 인자(--session-id)로 찾음."""
    found = {}
    for line in (run(["ps", "-axo", "pid=,command="], timeout=5) or "").splitlines():
        pid, _, command = line.strip().partition(" ")
        if m := re.search(r"\s--session-id[ =]([0-9a-f-]{36})(?:\s|$)", command):
            found[m[1]] = int(pid)
    return found


def _screen(pid: int, sid: str) -> str:
    from stoner import remote
    term = adapters.terminal_of(pid, sid)
    return remote._screen(term) if term else ""


def _lines(screen: str) -> list[str]:
    from stoner import runask
    lines = [x for line in screen.splitlines() if (x := line.strip(_EDGE))]
    return [runask.mask(x)[:120] for x in lines[-SCREEN_KEEP:]]


def find(conn: sqlite3.Connection, now: float, untold=False) -> list[Unstarted]:
    """맡은 일이 아직 열려 있는데 첫 지시를 받은 기록이 없는 세션. Codex 는 기동 예약이 끝난 뒤부터 (그 전에는 이어받는 중).
    받는 세션의 기록이 있고 메시지 감시가 이미 알린 것은 뺌. untold: 아직 안 알린 것만 (매 회차 화면을 다시 읽지 않게)."""
    after = watchdog.setting(conn, SETTING)
    if after <= 0:
        return []
    rows = conn.execute(
        "SELECT w.session_id, COALESCE(w.title, ''), m.id, w.spawned_at, w.engine FROM spawned_work w "
        "JOIN message m ON m.kind = 'handoff' AND m.to_type = 'session' AND m.to_value = w.session_id "
        "AND m.state NOT IN ('completed', 'failed', 'declined') AND (m.expires_at IS NULL OR m.expires_at > ?1) "
        "WHERE w.closed_at IS NULL AND w.spawned_at > ?2 AND COALESCE(w.launch_expires_at, w.spawned_at + ?3) <= ?1 "
        "AND NOT EXISTS (SELECT 1 FROM agent_session s WHERE s.session_id = w.session_id "
        "AND (s.last_prompt_at IS NOT NULL OR s.turn_ended_at IS NOT NULL OR s.continued_in IS NOT NULL)) "
        "AND NOT EXISTS (SELECT 1 FROM watchdog d WHERE d.kind = 'wake' AND d.ref = w.session_id AND d.alerted_at IS NOT NULL) "
        "AND NOT (?4 AND EXISTS (SELECT 1 FROM watchdog d WHERE d.kind = ?5 AND d.ref = w.session_id)) "
        "GROUP BY w.session_id ORDER BY w.spawned_at", (now, now - watchdog.WINDOW, after, untold, KIND)).fetchall()
    if untold:
        rows = [r for r in rows if _busy_until.get(r[0], 0) <= now]
    pids = _pids() if rows else {}
    out = []
    for sid, title, mid, since, engine in rows:
        pid = pids.get(sid)
        screen = _screen(pid, sid) if pid else ""
        if any(m in screen.lower() for m in watchdog.BUSY_MARKS):
            _busy_until[sid] = now + BUSY_AGAIN_SEC
            continue  # 이미 일하는 중 (기록만 늦음)
        out.append(Unstarted(sid, title or sid[:8], mid, since, None if engine == "codex" and not pid else bool(pid), _lines(screen)))
    return out


def check(conn: sqlite3.Connection, now: float) -> list[watchdog.Alert]:
    """한 회차. 아직 안 알린 것만 채널 알림으로 돌려주고, 일을 넘긴 세션에도 알림."""
    alerts = []
    for u in find(conn, now, untold=True):
        lines = [t("⚠️ 띄운 세션이 {ago}째 시작하지 않음: {name}", ago=watchdog._ago(now - u.since), name=u.title),
                 t("맡긴 일: #{id}", id=u.handoff_id)]
        lines += [t("화면:"), *(f"> {x}" for x in u.screen)] if u.screen else [u.why]
        lines.append(t("할 수 있는 것: 그 탭에서 골라 주면 이어서 시작함 · 다른 세션에 넘기기") if u.alive
                     else t("할 수 있는 것: 다른 세션에 넘기기") if u.alive is False
                     else t("할 수 있는 것: 탭이 멈춰 있으면 그 탭에서 답하기 · 탭이 없으면 다른 세션에 넘기기"))
        text = "\n".join(lines)
        with conn:
            conn.execute("INSERT INTO watchdog (kind, ref, since, attempts, alerted_at) VALUES (?, ?, ?, 0, ?)",
                         (KIND, u.session_id, u.since, now))
            watchdog._tell_senders(conn, [u.handoff_id], u.session_id, text, now)
        alerts.append(watchdog.Alert(text, u.handoff_id))
    return alerts


def listing(conn: sqlite3.Connection, now: float) -> list[str]:
    """stoner close --stale 끝에 붙일 줄."""
    found = find(conn, now)
    return [t("시작 못 함 ({n}개) — 그 탭의 창에 답하면 시작함", n=len(found)), *(f"  {u.title} ({u.session_id[:8]}) — {u.why}" for u in found)] if found else []
