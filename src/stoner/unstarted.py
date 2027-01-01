"""띄웠지만 시작하지 못한 작업 세션을 찾아 한 번 알림.

시작 창(새 MCP 서버 고르기·폴더 신뢰 등)에 멈추면 hook 이 아직 안 돌아 세션 기록이 없음 → 메시지 감시(watchdog)·확인 창 감시
(promptwatch)가 모두 건너뛰어, 넘긴 일이 아무 말 없이 멈춰 있었음. Codex 폴더 신뢰 창은 따로 처리하고, 그 밖은
'띄운 지 한참인데 첫 지시를 받은 기록이 없음' 으로 찾고, 지금 화면을 그대로 보여 줌."""
import re
import sqlite3
from dataclasses import dataclass

from stoner import adapters, assignment, i18n, store, watchdog
from stoner.proc import run

_EN = {
    "Codex 폴더 신뢰 확인 대기 · cmux {tab} ({surface}). 폴더를 확인하고 신뢰할 때만 ‘Trust and continue’를 선택한 뒤 Enter를 누르세요.":
        "Codex is waiting for folder trust in cmux {tab} ({surface}). Check the folder. Only if you trust it, select ‘Trust and continue’ and press Enter.",
    "⚠️ 띄운 세션이 {ago}째 시작하지 않음: {name}": "⚠️ A session stoner started has not begun for {ago}: {name}",
    "맡긴 일: #{id}": "Its work: #{id}",
    "화면:": "Screen:",
    "프로세스 없음 — 시작하다 끝났거나 탭이 닫힘": "no process: it exited while starting, or the tab was closed",
    "화면을 못 읽음": "its screen could not be read",
    "프로세스를 찾지 못함 — 탭이 떠 있는지 직접 확인": "its process could not be looked up: check whether its tab is open",
    "할 수 있는 것: 탭이 멈춰 있으면 그 탭에서 답하기. 탭이 없으면 다른 세션에 넘기기":
        "Options: answer in that tab if it is waiting. If there is no tab, hand the work to another session",
    "할 수 있는 것 (하나만): 그 탭에서 골라 주면 이어서 시작함 · 다른 세션에 넘기고 그 탭은 답하지 말고 닫기":
        "Options (pick one): answer it in that tab and it goes on · hand the work to another session and close that tab without answering",
    "넘기려면 옛 할 일을 함께 닫을 것 (둘이 같은 일을 하지 않게): stoner send … --kind handoff --supersedes {task}":
        "when handing it on, close the old one with it so that two sessions do not do the same work: "
        "stoner send … --kind handoff --supersedes {task}",
    "이 세션에 남은 다른 할 일: {tasks} — 함께 닫거나 넘길 것": "other open tasks of this session: {tasks}. Close them or hand them on as well",
    "할 수 있는 것: 다른 세션에 넘기기": "Options: hand the work to another session",
    "시작 못 함 ({n}개)": "not started ({n})",
    "그 탭에서 답하면 시작함": "begins once you answer in its tab",
    "맡긴 일 #{id} 를 다른 세션에 다시 넘기기": "hand its work #{id} to another session",
    "탭이 있으면 그 탭에서 답하고, 없으면 맡긴 일 #{id} 를 다시 넘기기": "answer in its tab if there is one, or hand its work #{id} on again",
}
t = i18n.translator(_EN)

KIND = "unstarted"          # watchdog 기록 종류: 세션마다 한 번
SETTING = "watchdog_unstarted_sec"
TRUST_PROMPT = "Trust this folder?"
BUSY_AGAIN_SEC = 60.0       # 일하는 중으로 보인 세션은 이만큼 뒤에 다시 봄 (회차마다 프로세스·화면을 읽지 않게)
SCREEN_KEEP = 8             # 알림에 넣을 화면 줄 수
_EDGE = " │┃|╭╰╮╯─━"
_busy_until: dict[str, float] = {}
_trust_retry: dict[str, float] = {}


@dataclass
class Unstarted:
    session_id: str
    title: str
    handoff_id: str | None
    since: float
    alive: bool | None  # None = 알 수 없음 (Codex, 프로세스 목록을 못 읽음)
    screen: list[str]

    @property
    def why(self) -> str:
        if self.alive is None:
            return t("프로세스를 찾지 못함 — 탭이 떠 있는지 직접 확인")
        if not self.alive:
            return t("프로세스 없음 — 시작하다 끝났거나 탭이 닫힘")
        return " / ".join(self.screen[:2]) if self.screen else t("화면을 못 읽음")

    @property
    def next(self) -> str:
        if self.alive:
            return t("그 탭에서 답하면 시작함")
        if self.alive is None:
            return t("탭이 있으면 그 탭에서 답하고, 없으면 맡긴 일 #{id} 를 다시 넘기기", id=self.handoff_id)
        return t("맡긴 일 #{id} 를 다른 세션에 다시 넘기기", id=self.handoff_id)


def _pids() -> dict[str, int] | None:
    """세션 ID → 프로세스 (목록을 못 읽으면 None). 시작 창에 멈춘 Claude 는 실행 중 세션 목록에 아직 없어 명령 인자(--session-id)로 찾음."""
    found = {}
    out = run(["ps", "-axo", "pid=,command="], timeout=5)
    if not out:
        return None
    for line in out.splitlines():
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
        "WHERE NOT EXISTS (SELECT 1 FROM assignment a WHERE a.handoff_id=m.id AND a.ended_at IS NOT NULL) "
        "AND w.closed_at IS NULL AND w.spawned_at > ?2 AND COALESCE(w.launch_expires_at, w.spawned_at + ?3) <= ?1 "
        "AND NOT EXISTS (SELECT 1 FROM agent_session s WHERE s.session_id = w.session_id "
        "AND (s.last_prompt_at IS NOT NULL OR s.turn_ended_at IS NOT NULL OR s.continued_in IS NOT NULL)) "
        "AND NOT EXISTS (SELECT 1 FROM watchdog d WHERE d.kind = 'wake' AND d.ref = w.session_id AND d.alerted_at IS NOT NULL) "
        "AND NOT (?4 AND EXISTS (SELECT 1 FROM watchdog d WHERE d.kind = ?5 AND d.ref = w.session_id)) "
        "GROUP BY w.session_id ORDER BY w.spawned_at", (now, now - watchdog.WINDOW, after, untold, KIND)).fetchall()
    if untold:
        rows = [r for r in rows if _busy_until.get(r[0], 0) <= now]
    pids = _pids() if rows else {}
    if pids is None and untold:
        return []  # 살아 있는 세션을 '프로세스 없음' 으로 알리면 같은 일을 둘이 하게 됨 → 다음 회차에 다시
    out = []
    for sid, title, mid, since, engine in rows:
        pid = (pids or {}).get(sid)
        screen = _screen(pid, sid) if pid else ""
        if any(m in screen.lower() for m in watchdog.BUSY_MARKS):
            _busy_until[sid] = now + BUSY_AGAIN_SEC
            continue  # 이미 일하는 중 (기록만 늦음)
        out.append(Unstarted(sid, title or sid[:8], mid, since, None if not pid and (engine == "codex" or pids is None) else bool(pid), _lines(screen)))
    return out


def codex_tag(sid: str) -> str:
    return f"[codex-{sid[:8]}]"


def _trust_dialog(screen: str) -> bool:
    lines = [x for line in screen.splitlines() if (x := line.strip(_EDGE))]
    if TRUST_PROMPT not in lines:
        return False
    # Only a numbered menu at the bottom, with exactly one selected row.
    tail = "\n".join(lines[lines.index(TRUST_PROMPT) + 1:])
    menu = re.search(
        r"(?m)^(› )?1\. Trust and continue\n(› )?2\. Open restricted"
        r"(?:\n(› )?3\. (?:Exit|Quit|Back to Agent Command Center))?"
        r"(?:\nPress [Ee]nter to continue)?\Z", tail)
    return bool(menu and sum(bool(x) for x in menu.groups()) == 1)


def _current_launch(conn, sid, mid, now):
    if mid:
        return conn.execute(
            "SELECT 1 FROM assignment a JOIN task t ON t.id=a.task_id JOIN message m ON m.id=a.handoff_id "
            "WHERE a.handoff_id=? AND a.ended_at IS NULL AND a.session_id=? AND t.owner=a.session_id "
            "AND t.handoff_id=m.id AND t.done_at IS NULL AND m.to_value=a.session_id AND m.kind='handoff' "
            "AND m.state IN ('submitted','accepted','working') AND (m.expires_at IS NULL OR m.expires_at>?)",
            (mid, sid, now)).fetchone()
    from stoner import lease_failover
    attempt = conn.execute(
        "SELECT task_id, epoch, owner, owner_seen_at, lease_until, approval_id, engine "
        "FROM assignment_launch_attempt WHERE launch_id=? AND engine='codex'", (sid,)).fetchone()
    return attempt and lease_failover.replacement_current(conn, *attempt, now)


def _trust_prompts(conn, now: float) -> list[watchdog.Alert]:
    """기동 전에는 세션 PID가 없어서 실행별 이름을 붙인 cmux 탭의 현재 화면만 읽음."""
    after = watchdog.setting(conn, SETTING)
    rows = conn.execute(
        "SELECT w.session_id, w.handoff_id, w.title, l.expires_at FROM codex_launch l "
        "JOIN spawned_work w ON w.session_id=l.launch_id LEFT JOIN watchdog d ON d.kind=? AND d.ref=w.session_id "
        "WHERE w.engine='codex' AND w.closed_at IS NULL AND l.expires_at>0 "
        "AND (w.spawned_at<=? OR l.expires_at<=?) AND (d.ref IS NULL OR l.expires_at<=?)",
        (KIND, now - (after or 180), now + BUSY_AGAIN_SEC, now + BUSY_AGAIN_SEC),
    ).fetchall()
    for sid, until in list(_trust_retry.items()):
        if until <= now:
            del _trust_retry[sid]
    rows = [r for r in rows if (r[3] <= now or r[0] not in _trust_retry) and _current_launch(conn, r[0], r[1], now)]
    if not rows or not (exe := adapters.cmux_cli()):
        return []
    tabs = adapters.cmux_surfaces()
    alerts = []
    for sid, mid, title, expiry in rows:
        _trust_retry[sid] = now + BUSY_AGAIN_SEC
        matches = [s for s in tabs if s.get("type") == "terminal" and s.get("id")
                   and (s.get("title") or "").endswith(codex_tag(sid))]
        if len(matches) != 1:
            continue
        tab, = matches
        screen = run([exe, "read-screen", "--surface", tab["id"]], timeout=5, env=adapters._cmux_env()) or ""
        if not _trust_dialog(screen):
            continue
        deadline = max(expiry, now + store.CODEX_LAUNCH_TTL)
        with conn:
            # cmux may have taken seconds. Recheck the handoff or staged epoch under the write lock.
            assignment.begin(conn)
            if not _current_launch(conn, sid, mid, now):
                continue
            if not conn.execute("UPDATE codex_launch SET expires_at=? WHERE launch_id=? AND expires_at=? "
                                "AND EXISTS (SELECT 1 FROM spawned_work WHERE session_id=? AND handoff_id IS ? "
                                "AND closed_at IS NULL)",
                                (deadline, sid, expiry, sid, mid)).rowcount:
                continue
            conn.execute("UPDATE spawned_work SET launch_expires_at=? WHERE session_id=?", (deadline, sid))
            conn.execute("UPDATE assignment_launch_attempt SET retry_at=? WHERE launch_id=?", (deadline, sid))
            first = conn.execute("INSERT OR IGNORE INTO watchdog (kind, ref, since, alerted_at, tried) VALUES (?,?,?,?,?)",
                                 (KIND, sid, now, now if after > 0 else None, TRUST_PROMPT)).rowcount
            if not first:
                conn.execute("UPDATE watchdog SET since=? WHERE kind=? AND ref=?", (now, KIND, sid))
            if first and after > 0:
                text = t("Codex 폴더 신뢰 확인 대기 · cmux {tab} ({surface}). 폴더를 확인하고 신뢰할 때만 ‘Trust and continue’를 선택한 뒤 Enter를 누르세요.",
                         tab=f"{title or 'stoner-work'} {codex_tag(sid)}", surface=tab.get("ref") or tab["id"])
                alerts.append(watchdog.Alert(text, mid))
    return alerts


def check(conn: sqlite3.Connection, now: float) -> list[watchdog.Alert]:
    """한 회차. 아직 안 알린 것만 채널 알림으로 돌려주고, 일을 넘긴 세션에도 알림."""
    alerts = _trust_prompts(conn, now)
    for u in find(conn, now, untold=True):
        lines = [t("⚠️ 띄운 세션이 {ago}째 시작하지 않음: {name}", ago=watchdog._ago(now - u.since), name=u.title),
                 t("맡긴 일: #{id}", id=u.handoff_id)]
        lines += [t("화면:"), *(f"> {x}" for x in u.screen)] if u.screen else [u.why]
        lines.append(t("할 수 있는 것 (하나만): 그 탭에서 골라 주면 이어서 시작함 · 다른 세션에 넘기고 그 탭은 답하지 말고 닫기") if u.alive
                     else t("할 수 있는 것: 다른 세션에 넘기기") if u.alive is False
                     else t("할 수 있는 것: 탭이 멈춰 있으면 그 탭에서 답하기. 탭이 없으면 다른 세션에 넘기기"))
        text = "\n".join(lines)
        task = conn.execute("SELECT id FROM task WHERE handoff_id = ? ORDER BY id DESC LIMIT 1", (u.handoff_id,)).fetchone()
        others = [f"#{tid}" for tid, in conn.execute("SELECT task_id FROM assignment WHERE session_id = ? AND ended_at IS NULL "
                                                     "AND task_id IS NOT ? ORDER BY task_id", (u.session_id, task and task[0]))]
        hint = [t("넘기려면 옛 할 일을 함께 닫을 것 (둘이 같은 일을 하지 않게): stoner send … --kind handoff --supersedes {task}", task=task[0])] if task else []
        if others:
            hint.append(t("이 세션에 남은 다른 할 일: {tasks} — 함께 닫거나 넘길 것", tasks=", ".join(others)))
        try:
            with conn:
                conn.execute("INSERT INTO watchdog (kind, ref, since, attempts, alerted_at, tried) VALUES (?, ?, ?, 0, ?, ?)",
                             (KIND, u.session_id, u.since, now, u.why))
                watchdog._tell_senders(conn, [u.handoff_id], u.session_id, "\n".join([text, *hint]), now)
        except sqlite3.OperationalError:  # DB 잠김: 이미 기록한 알림은 돌려주고 이것은 다음 회차에
            break
        alerts.append(watchdog.Alert(text, u.handoff_id))
    return alerts


def listing(conn: sqlite3.Connection, now: float) -> list[str]:
    """stoner close --stale 끝에 붙일 줄."""
    found = find(conn, now)
    return [t("시작 못 함 ({n}개)", n=len(found)), *(f"  {u.title} ({u.session_id[:8]}) — {u.why} → {u.next}" for u in found)] if found else []
