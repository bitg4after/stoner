"""무응답 세션 감시 (stoner listen 관리 흐름에서 돎). 규격: docs/spec/watchdog-v1.md

세션 주소로 간 깨울 메시지(wake·handoff·reply)를 그 세션이 못 가져가면
① wake_sec 뒤 깨우기, 다시 wake_sec 뒤 한 번 더 ② 그래도 안 가져가면 alert_sec 뒤 채널·보낸 세션에 알림 (한 번).
바쁜 세션(최근 hook 활동, 화면이 작업 중)은 다음 hook 에서 받으므로 판정하지 않음.
handoff 를 받고 stall_sec 넘게 확인(ack)·답·상태 변경이 없어도 한 번 알림.
깨우기는 고정 문구만 씀 (다른 세션이 쓴 본문을 넣지 않음). 터미널 입력은 wake_terminal 설정이 켜졌을 때만 (기본 켜짐, off 로 끔)."""
import json
import os
import sqlite3
import subprocess
import time
from dataclasses import dataclass
from functools import cache

from stoner import adapters, codextab, health, i18n, mailbox, store
from stoner.proc import TRUSTED_PS, run, start_id

SELF_KIND = "self-addressed"  # watchdog 기록 종류: 보낸 세션 자신에게 간 메시지마다 한 번 (#233)
APP_WAKE_ASK = ("⏰ {name} 가 메시지 {n}건 ({ids}) 을 {ago}째 안 가져감 — {why}, stoner 의 깨우기 수단은 "
                "안 통함.\nClaude 데스크톱 앱에서 열린 세션이면 앱의 세션 메시지로 그 세션에 짧은 입력(예: 'stoner inbox 확인')을 "
                "보내 깨워 주세요. 세션 ID: {sid}\n{wait} 안에 안 가져가면 사용자에게 알림.")
SELF_NOTICE = "⚠️ #{id} ({kind}) 가 보낸 세션 {name} 자신에게 가서 아무에게도 배달되지 않음 — --to 로 받을 곳(예: role:dispatcher)을 정해 다시 보낼 것"

_EN = {
    "#{id} {state} 이후 {min}분간 해당 요청의 진행 기록 없음. 현재 배정과 회신 여부 확인 필요. 중복 실행·권한 확대 금지.":
        "#{id} {state}: no progress recorded for this request for {min} minutes. Check ownership and replies. "
        "Do not duplicate the work or extend permissions.",
    "{role} 정기 보고 요청 #{id} 전달 후 {min}분간 보고 회신 기록 없음. 보고 여부 확인 필요.":
        "{role}: no recorded report {min} minutes after delivery of request #{id}. Check whether it was sent.",
    "❓ 사용자에게 한 질문이 답 없이 만료됨 — 다시 물을지 정하세요 (끝난 일이면 stoner memo --done ID)": (
        "❓ questions to the user expired unanswered — decide whether to ask again (if the work is done: stoner memo --done ID)"),
    "  질문 #{id} · 보낸 때 {ago} · PENDING 메모 {memos}": "  question #{id} · sent {ago} · pending memo {memos}",
    "깨운 뒤 다시 확인하기까지 기다리는 초": "seconds to wait after a wake attempt before checking again",
    "두 번 깨워도 안 가져가면 알리기까지 더 기다리는 초": "extra seconds after the second wake before alerting",
    "herdr 에 띄운 작업 세션이 이만큼 지나도 시작하지 않았으면 cmux 로 한 번 다시 띄움 (초, 0 이면 끔, launchcheck.py)":
        "start a worker once more in cmux when it has not begun this long after its launch in herdr (seconds, 0 turns it "
        "off, launchcheck.py)",
    "띄운 작업 세션이 이만큼 지나도 첫 지시를 받지 못하면 한 번 알림 — 시작 창에 멈춤 등 (초, 0 이면 끔, unstarted.py)":
        "alert once when a session stoner started has not received its first prompt after this long, for example because it is "
        "stuck at a startup dialog (seconds, 0 turns it off, unstarted.py)",
    "확인 창(권한·질문)이 이만큼 열려 있으면 채널에 한 번 알림 — hook 기록 또는 화면 감지 (초, 0 이면 끔, promptwatch.py)":
        "alert the channel once when a prompt (permission or question) stays open this long — from hook records or the "
        "screen (seconds, 0 = off, promptwatch.py)",
    "handoff 를 받고 확인 없이 이만큼 지나면 알림 (초, 0 이면 끔)":
        "alert when a delivered handoff has no ack for this long (seconds, 0 = off)",
    "최근 hook 활동이 이 안이면 바쁜 세션으로 보고 판정 안 함 (초)":
        "skip sessions with hook activity within this many seconds (busy)",
    "기본 on: 쉬는 세션 입력창에 고정 알림 문구를 넣고 보냄 (입력 중·확인 창이면 안 넣음). off 면 끔":
        "default on: type a fixed notice into an idle session's prompt and submit it (skipped over drafts and dialogs). "
        "off turns it off",
    "세션 종료됨 (프로세스 없음)": "session ended (no process)",
    "깨울 대기자가 있는데 안 가져감": "a waiter exists but did not pick it up",
    "쉬는 중이고 깨울 대기자 없음": "idle with no waiter",
    "작업 중 — 지금 도는 도구나 턴이 끝나면 메시지를 받음": "working: gets messages when the current tool or turn ends",
    "턴이 끝났다는 기록 없음 — 긴 작업 중이거나 Esc 로 멈춤 (마지막 활동 {ago} 전)":
        "no record that its turn ended: a long step or stopped with Esc (last activity {ago} ago)",
    "쉬는 중이고 자동으로 못 깨움 — 그 탭에 아무 글이나 입력하면 받음 (마지막 활동 {ago} 전)":
        "idle and could not be woken automatically — type anything in that tab and it gets the message (last activity {ago} ago)",
    "쉬는 중, 알림을 안 읽음": "idle, notice not read",
    "Codex 승인 대기 — /pending 으로 확인": "waiting for Codex approval — see /pending",
    "stoner 가 닫은 Codex 탭이라 깨우지 않음": "stoner closed this Codex tab, so it is not woken",
    "할 수 있는 것: 다른 세션에 넘기기 · 탭 다시 열기 (codex resume {sid})":
        "options: hand it to another session · reopen the tab (codex resume {sid})",
    "확인 창에서 멈춤 — 그 탭에서 답하면 메시지를 받음": "stopped at a prompt — gets the message once you answer in that tab",
    "Codex 작업 중 — 다음 훅에서 메시지를 받을 수 있음": "Codex is busy — it can pick up messages at the next hook",
    "Codex 작업 중 (확인 창 없음) — 다음 도구 호출 때 받음":
        "Codex is working (no approval prompt) — gets it at its next tool call",
    "⏳ {name}: #{id} · {reason}": "⏳ {name}: #{id} · {reason}",
    "cmux 탭 찾음": "found cmux tab",
    "codex queue": "codex queue",
    "cmux 잠든 탭 깨움": "woke hibernated cmux tab",
    "cmux 알림": "cmux notice",
    "터미널 입력": "typed into terminal",
    "Codex 자동 입력 보류: 입력 상태 또는 탭 소유 확인 불가":
        "Codex automatic input unavailable: could not confirm prompt state or terminal ownership",
    "Codex 붙여넣기 또는 제출 미확인: 탭에서 확인":
        "Codex paste or submission unconfirmed: inspect the tab",
    "⚠️ {name}: {ids} · 앞선 Codex 붙여넣기 또는 제출이 미확인이어서 대기 중. 탭에서 확인":
        "⚠️ {name}: {ids} are waiting because an earlier Codex paste or submission is unconfirmed. Inspect the tab.",
    "herdr 입력": "herdr prompt", "Orca 입력": "Orca input",
    "깨울 수단 없음": "no way to wake",
    "⚠️ 세션 무응답: {name}\n메시지 {n}건 ({ids}) {ago}째 안 가져감\n이유: {reason}\n시도: {tried}\n{hint}":
        "⚠️ Session not responding: {name}\n{n} messages ({ids}) not picked up for {ago}\nReason: {reason}\n"
        "Tried: {tried}\n{hint}",
    "할 수 있는 것: 그 탭에서 아무 입력 · 다른 세션에 넘기기 · stoner config set wake_terminal on (꺼 둔 자동 입력 다시 켜기)":
        "Options: type anything in that tab · hand it to another session · "
        "stoner config set wake_terminal on (turn auto typing back on)",
    "할 수 있는 것: 그 탭에서 아무 입력 · 다른 세션에 넘기기":
        "Options: type anything in that tab · hand it to another session",
    "할 수 있는 것: 다른 세션에 넘기기 · 세션 다시 열기 (claude --resume {sid})":
        "Options: hand it to another session · reopen it (claude --resume {sid})",
    "✅ {name} 가 메시지를 가져감": "✅ {name} picked up its messages",
    APP_WAKE_ASK: "⏰ {name} has not picked up {n} message(s) ({ids}) for {ago}: {why}. Stoner's "
                  "own wake routes did not work.\nIf it is open in the Claude desktop app, wake it with the app's "
                  "session message: send that session a short input (e.g. 'check stoner inbox'). Session ID: {sid}\n"
                  "If it still has not picked them up in {wait}, the user is alerted.",
    "dispatcher 에 앱 깨우기 요청": "asked the dispatcher to wake it via the app",
    " · dispatcher 에게 Claude 앱 세션 메시지로 깨워 달라고 하기": " · ask the dispatcher to wake it via a Claude app session message",
    "⏳ {name} 가 #{id} 를 받고 {min}분째 확인·답 없음": "⏳ {name} got #{id} {min} min ago with no ack or reply",
    "watchdog: {sid} 깨우기 {n}회차 → {tried}": "watchdog: {sid} wake attempt {n} → {tried}",
    "watchdog: {sid} Codex cmux → {tried}": "watchdog: {sid} Codex cmux → {tried}",
    SELF_NOTICE: "⚠️ #{id} ({kind}) went to its own sender {name} and reaches no one. "
                 "Resend it with --to naming the recipient (e.g. role:dispatcher)",
    "{h}시간": "{h}h", "{m}분": "{m}m", "{s}초": "{s}s",
}
t = i18n.translator(_EN)

# 설정 키 → (기본값, 설명). stoner config 로 바꿈
SETTINGS = {
    "watchdog_wake_sec": (5.0, "깨운 뒤 다시 확인하기까지 기다리는 초"),
    "watchdog_alert_sec": (10.0, "두 번 깨워도 안 가져가면 알리기까지 더 기다리는 초"),
    "watchdog_stall_sec": (1800.0, "handoff 를 받고 확인 없이 이만큼 지나면 알림 (초, 0 이면 끔)"),
    "watchdog_busy_sec": (60.0, "최근 hook 활동이 이 안이면 바쁜 세션으로 보고 판정 안 함 (초)"),
    "watchdog_app_wake_sec": (300.0, "살아 있는 Claude 세션이 안 가져가면 사용자에게 알리기 전에 dispatcher 에게 앱으로 깨워 "
                                     "달라고 하고 기다리는 초 (0 이면 바로 알림)"),
    "watchdog_launch_sec": (30.0, "herdr 에 띄운 작업 세션이 이만큼 지나도 시작하지 않았으면 cmux 로 한 번 다시 띄움 (초, 0 이면 끔, "
                                  "launchcheck.py)"),
    "watchdog_unstarted_sec": (180.0, "띄운 작업 세션이 이만큼 지나도 첫 지시를 받지 못하면 한 번 알림 — 시작 창에 멈춤 등 "
                                      "(초, 0 이면 끔, unstarted.py)"),
    "watchdog_prompt_sec": (300.0, "확인 창(권한·질문)이 이만큼 열려 있으면 채널에 한 번 알림 — hook 기록 또는 화면 감지 "
                                   "(초, 0 이면 끔, promptwatch.py)"),
}
WAKE_TERMINAL = "wake_terminal"
WAKE_TERMINAL_HELP = "기본 on: 쉬는 세션 입력창에 고정 알림 문구를 넣고 보냄 (입력 중·확인 창이면 안 넣음). off 면 끔"
WAKES = 2                   # 알리기 전 깨우기 횟수
WINDOW = 86400              # 이보다 오래된 메시지는 안 봄 (listen 을 오래 껐다 켰을 때 옛 메시지로 알림이 쏟아지지 않게)
SCREEN_LINES = 15
CODEX_CMUX_WRITE = "codex-cmux-write"
APP_WAKE = "app-wake"       # dispatcher 에게 앱 세션 메시지로 깨워 달라고 한 기록 (#285). since = 부탁한 시각
BUSY_MARKS = ("esc to interrupt",)  # Claude·Codex 가 작업 중일 때 화면에 보이는 문구
CODEX_DIALOG_MARKS = ("Would you like", "Do you want", "Press enter to confirm")  # Codex 확인 창 문구 (remote.codex_dialog)


def setting(conn: sqlite3.Connection, key: str) -> float:
    default = SETTINGS[key][0]
    raw = store.get_setting(conn, key, "")
    try:
        return max(0.0, float(raw)) if raw else default
    except ValueError:
        return default


def terminal_on(conn: sqlite3.Connection) -> bool:
    """기본 켜짐. 설정이 없거나 비었으면 on, off 등으로 직접 끈 값은 그대로 꺼짐."""
    return (store.get_setting(conn, WAKE_TERMINAL, "").strip().lower() or "on") in ("1", "on", "true", "yes")


@dataclass
class Session:
    session_id: str
    agent: str
    pid: int | None
    surface: str | None
    title: str | None
    last_seen_at: float
    ended_at: float | None
    waiter_token: str | None
    waiter_until: float | None
    continued_in: str | None

    @property
    def name(self) -> str:
        return f"{self.title} ({self.session_id[:8]})" if self.title else self.session_id[:8]

    def waiter_live(self, now: float) -> bool:
        return bool(self.waiter_token and self.waiter_until and self.waiter_until > now)


@dataclass
class Alert:
    text: str
    message_id: str | None  # 채널 대화를 찾을 메시지 (없으면 기본 대화)
    managed_approval: bool = False


def load_session(conn: sqlite3.Connection, sid: str) -> Session | None:
    row = conn.execute("SELECT session_id, agent, pid, cmux_surface, title, last_seen_at, ended_at, waiter_token, "
                       "waiter_until, continued_in FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    return Session(*row) if row else None


def undelivered(conn: sqlite3.Connection, now: float, exclude=frozenset()) -> dict[str, list[tuple[str, float]]]:
    """세션 → 아직 안 가져간 깨울 메시지 [(id, created_at)] (오래된 순). 자기가 보낸 것은 원래 전달 안 되므로 뺌."""
    out: dict[str, list[tuple[str, float]]] = {}
    agent = "COALESCE((SELECT agent FROM agent_session WHERE session_id = m.to_value), 'claude')"
    for mid, sid, created in conn.execute(
            "SELECT m.id, m.to_value, m.created_at FROM message m WHERE m.to_type = 'session' "
            "AND m.sender != m.to_value AND (m.expires_at IS NULL OR m.expires_at > ?1) AND m.created_at > ?2 "
            "AND (m.priority = 'wake' OR m.kind IN ('handoff', 'reply')) "
            f"AND {mailbox.GUARD_DELIVERY_SQL.format(agent=agent)} "
            "AND NOT EXISTS (SELECT 1 FROM delivery d WHERE d.message_id = m.id AND d.session_id = m.to_value) "
            "ORDER BY m.created_at", (now, now - WINDOW)):
        if sid not in exclude:
            out.setdefault(sid, []).append((mid, created))
    return out


# ---------- cmux ----------

def screen(surface: str) -> str | None:
    exe = adapters.cmux_cli()
    return run([exe, "read-screen", "--surface", surface, "--lines", str(SCREEN_LINES)], timeout=5,
               env=adapters._cmux_env()) if exe else None


def tty_of(pid: int | None) -> str | None:
    out = run(["ps", "-o", "tty=", "-p", str(pid)], timeout=5) if pid else None
    tty = (out or "").strip()
    return tty if tty and "?" not in tty else None


def cmux_surfaces() -> list[dict]:
    return adapters.cmux_surfaces()


def locate_surface(s: Session, *, surfaces=None) -> str | None:
    """세션의 cmux 탭을 프로세스 tty 로 찾음. 같은 tty 탭이 여럿이면 세션 제목으로 고르고, 그래도 하나가 아니면 모름.
    맞는 tty 가 없으면 tty 가 비어 있는 탭(stoner 가 띄운 세션)을 프로세스 환경값으로 찾음 (adapters.cmux_surface_by_env).
    이 길이 없던 동안 띄운 세션은 화면을 못 읽어, 긴 도구를 돌리는 중인데 '쉬는 중' 으로 알리고 정말 쉴 때는 못 깨웠음."""
    tty = tty_of(s.pid)
    if not tty:
        return None
    tabs = (surfaces or cmux_surfaces)()
    found = [x for x in tabs if x.get("tty") == tty and x.get("type", "terminal") == "terminal"]
    if len(found) > 1 and s.title:
        found = [x for x in found if x.get("title") == s.title]
    if not found and not any(x.get("tty") == tty for x in tabs):
        return adapters.cmux_surface_by_env(s.pid, tabs)
    return found[0].get("id") if len(found) == 1 else None


def codex_cmux_surface(conn, sid: str, pid: int | None, *, tty: str | None = None) -> str | None:
    """A unique terminal for a live Codex process that is not shared by open threads."""
    if not pid or not store._alive(pid) or store.session_in_herdr(conn, sid) or conn.execute(
            "SELECT 1 FROM agent_session WHERE agent = 'codex' AND pid = ? AND session_id != ? "
            "AND ended_at IS NULL AND continued_in IS NULL", (pid, sid)).fetchone():
        return None
    tty = tty or tty_of(pid)
    if not tty:
        return None
    matches = [tab["id"] for tab in cmux_surfaces() if tab.get("tty") == tty
               and tab.get("type", "terminal") == "terminal" and tab.get("id")]
    return matches[0] if len(matches) == 1 else None


def cmux_paste(surface: str, text: str) -> bool:
    """비어 있다고 확인된 입력창에만 고정 문구 전송. 확인 이후 경합도 cmux가 거절하도록 --force는 쓰지 않음."""
    exe = adapters.cmux_cli()
    if not exe or _cmux_input_block(exe, surface):
        return False
    return run([exe, "paste", "--surface", surface, "--submit", "--", text], timeout=10,
               env=adapters._cmux_env()) is not None


def cmux_unhibernate(surface: str) -> bool:
    exe = adapters.cmux_cli()
    return bool(exe) and run([exe, "agent-hibernation", "wake", surface], timeout=15,
                             env=adapters._cmux_env()) is not None


def orca_term(s: Session) -> adapters.Term | None:
    """Orca 터미널에서 도는 세션의 터미널. herdr 안 세션은 바깥 Orca handle 을 물려받아서 herdr 에 있으면 None."""
    if s.session_id in adapters.herdr_agents():
        return None
    handle = adapters.orca_terminal_of(s.pid)
    return adapters.Term("orca", handle) if handle else None


def orca_screen(term: adapters.Term) -> str:
    from stoner import remote
    return remote._screen(term)


def orca_type(term: adapters.Term, text: str) -> bool:
    """입력창에 고정 문구를 넣고 보냄. 확인 창이 화면에 보이면 안 보냄 (remote.type_in)."""
    from stoner import remote
    return remote.type_in(term, text)


# ---------- 판정 ----------

def busy(s: Session, now: float, busy_sec: float, scr: str | None) -> bool:
    """작업 중이면 다음 hook(도구 사용·턴 끝)에서 메시지를 받으므로 기다림. 대기자가 있으면 턴이 끝난 것."""
    if not s.waiter_token and now - s.last_seen_at < busy_sec:
        return True
    return bool(scr) and any(m in scr for m in BUSY_MARKS)


def _ago(sec: float) -> str:
    if sec >= 3600:
        return t("{h}시간", h=int(sec // 3600))
    if sec >= 60:
        return t("{m}분", m=int(sec // 60))
    return t("{s}초", s=int(sec))


def turn_open(conn, s: Session, now: float) -> str | None:
    """마지막 입력 뒤 턴이 끝났다는 기록이 없는 Claude 세션이면 그 상태를 적은 글, 아니면 None (lanes.judge 와 같은 신호).
    도구 하나가 도는 동안에는 hook 이 없어 busy_sec 를 쉽게 넘기므로 lane_stuck_sec(기본 10분, Bash 도구의 최대 시간)까지는
    일하는 중으로 봄. 그 뒤에는 Esc 로 멈춘 턴(끝 기록이 없음)과 구분되지 않음."""
    if s.agent != "claude" or s.waiter_live(now) or not conn.execute(
            "SELECT 1 FROM agent_session WHERE session_id = ? AND last_prompt_at > COALESCE(turn_ended_at, 0)",
            (s.session_id,)).fetchone():
        return None
    if working(conn, s, now):
        return t("작업 중 — 지금 도는 도구나 턴이 끝나면 메시지를 받음")
    return t("턴이 끝났다는 기록 없음 — 긴 작업 중이거나 Esc 로 멈춤 (마지막 활동 {ago} 전)", ago=_ago(now - s.last_seen_at))


def working(conn, s: Session, now: float) -> bool:
    from stoner import lanes
    return now - s.last_seen_at < lanes._num(conn, "lane_stuck_sec")


def reason(s: Session, alive: bool, now: float, turn: str | None = None) -> str:
    """turn: 턴이 열린 세션이면 turn_open 의 글."""
    if not alive:
        return t("세션 종료됨 (프로세스 없음)")
    if turn:
        return turn
    if s.waiter_live(now):
        return t("깨울 대기자가 있는데 안 가져감")
    if s.agent == "claude":
        return t("쉬는 중이고 자동으로 못 깨움 — 그 탭에 아무 글이나 입력하면 받음 (마지막 활동 {ago} 전)",
                 ago=_ago(now - s.last_seen_at))
    return t("쉬는 중, 알림을 안 읽음")


def codex_approval_wait(conn, sid: str) -> bool:
    return conn.execute("SELECT 1 FROM session_wait WHERE session_id = ? AND reason = 'permission' "
                        "AND cleared_at IS NULL", (sid,)).fetchone() is not None


def dialog_wait(conn, sid: str, read_screen) -> bool:
    """Claude 질문·권한 확인 창이 떠 있다고 볼 근거가 있는지 (글로 끝난 질문 ask-text·ask-reply 는 창이 아님).
    hook 기록(session_wait)은 Esc 로 닫거나 터미널에서 허용한 뒤 도구가 도는 동안에도 열려 있음 → 대기 뒤 턴이 끝났으면
    남은 기록으로 보고, 화면을 읽을 수 있으면 창이 보일 때만 대기. 화면을 못 읽을 때만 hook 기록을 따름.
    read_screen: 화면 글을 읽는 함수 (열린 기록이 있을 때만 부름)."""
    from stoner import remote
    if not conn.execute("SELECT 1 FROM session_wait w JOIN agent_session s USING (session_id) WHERE w.session_id = ? "
                        "AND w.reason IN ('question', 'permission') AND w.cleared_at IS NULL "
                        "AND (s.turn_ended_at IS NULL OR s.turn_ended_at <= w.since)", (sid,)).fetchone():
        return False
    scr = read_screen()
    return not (scr and scr.strip()) or remote.dialog_shown(scr) or remote.question_shown(scr)


def _claude_screen(s: Session, in_herdr: bool, locate) -> str | None:
    """Claude 세션 화면 글 (cmux 탭 → Orca, herdr 안이면 그 pane). 못 찾거나 못 읽으면 빈 값."""
    from stoner import remote
    if in_herdr:
        term = adapters.herdr_terminal(s.session_id)
        return remote._screen(term) if term else None
    if surf := locate(s):
        return screen(surf)
    return orca_screen(term) if (term := orca_term(s)) else None


def codex_prompt_shown(conn, sid: str, scr: str | None) -> bool:
    """Codex 확인 창이 떠 있다고 볼 근거가 있는지. 근거는 PermissionRequest hook 이 연 대기(session_wait)인데, 이 대기는
    승인한 뒤에도 그 도구가 끝날 때(PostToolUse)까지 열려 있음 → 승인 뒤 긴 명령이 도는 동안 승인 대기로 오판함.
    그래서 화면이 작업 중(esc to interrupt)이고 확인 창 문구가 없으면 승인 대기가 아님. 화면을 못 읽으면 hook 기록을 따름."""
    if not codex_approval_wait(conn, sid):
        return False
    return not (scr and any(m in scr.lower() for m in BUSY_MARKS) and not any(m in scr for m in CODEX_DIALOG_MARKS))


def _notice(conn: sqlite3.Connection, sid: str, ids) -> str:
    """깨우기 고정 문구. 총수·handoff 수·dispatcher 배정 수·착수할 수 있는 handoff 수를 모두 이번에 깨울 대상으로 고른
    메시지(ids, undelivered 가 고른 세션 직접 주소 메시지)에서 셈 (#151 리뷰: broadcast 등 다른 메시지가 섞이지 않게).
    첫 깨우기(adapters.pending_notice)와 같은 함수로 만듦."""
    ids = set(ids)
    pending = [m for m in mailbox.pending_for(conn, sid, time.time()) if m.id in ids]
    return adapters.pending_notice(conn, sid, pending)


def wake(
    conn: sqlite3.Connection, s: Session, ids: list[str], alive: bool, *, locate=None, now: float | None = None,
    why: list[str] | None = None,
) -> list[str]:
    """Try the available routes and return the labels used in watchdog alerts.
    why: 수단을 건너뛰어 못 전했으면 그 이유 코드(health 와 같은 값)를 붙여 줌 (listen 로그용)."""
    at = time.time() if now is None else now
    tried = []
    transports = []
    delivered = False
    skipped = None

    def attempt(transport, ok, label):
        nonlocal delivered
        transports.append(transport)
        if ok:
            delivered = True
            tried.append(t(label))
        return ok

    def finish(code: str | None) -> list[str]:
        if skipped and code == skipped and why is not None:
            why.append(code)
        health.record_wake(conn, s.session_id, s.agent, transports, "failed" if code else "delivered",
                           code, at, source="watchdog", event_id=f"{s.session_id}@{now!r}" if now is not None else None)
        return tried

    if s.agent == "codex" and codextab.closed(conn, s.session_id):
        skipped = "codex_tab_closed"
        return finish(skipped)
    info = adapters.herdr_agents().get(s.session_id) if s.agent in ("codex", "claude") else None
    in_herdr = store.session_in_herdr(conn, s.session_id) or info is not None
    if s.agent == "codex":
        if in_herdr:
            outcome = adapters.wake_herdr_codex(conn, s.session_id, info, at, ids)
            if outcome not in ("ok", "not_run", "unknown"):
                skipped = outcome
                return finish(skipped)
            attempt("codex-queue", outcome == "ok", "codex queue")
            return finish({"ok": None, "not_run": "queue_failed"}.get(outcome, "queue_unconfirmed"))
        # Codex sessions can share a daemon and have no unique terminal.
        cwd = conn.execute("SELECT start_cwd FROM agent_session WHERE session_id = ?", (s.session_id,)).fetchone()
        if attempt("codex-queue",
                   adapters.codex_queue(s.session_id, _notice(conn, s.session_id, ids), cwd[0] if cwd else None),
                   "codex queue"):
            return finish(None)
    surface = None if in_herdr else s.surface
    if alive and not in_herdr:
        # 기록된 surface 는 물려받은 값일 수 있어 알림 대상으로 믿지 않음 → 프로세스 tty 로 찾은 탭에 보냄
        surface = (locate or locate_surface)(s)
        if surface and not s.surface:
            with conn:
                conn.execute("UPDATE agent_session SET cmux_surface = ? WHERE session_id = ?", (surface, s.session_id))
            s.surface = surface
            tried.append(t("cmux 탭 찾음"))
    if not alive and not in_herdr:
        # cmux 가 쉬는 에이전트를 재워(hibernate) 프로세스가 없을 수 있음 → 그 탭에서 다시 살림
        if surface and adapters.cmux_locate(surface):
            attempt("cmux-unhibernate", cmux_unhibernate(surface), "cmux 잠든 탭 깨움")
    else:
        notice = _notice(conn, s.session_id, ids)
        if surface:
            attempt("cmux-message", adapters.cmux_message(surface, notice), "cmux 알림")
        if terminal_on(conn):
            pasted = surface and s.agent != "codex" and attempt("cmux-paste", cmux_paste(surface, notice), "터미널 입력")
            if not pasted and (s.agent != "codex" or not surface):
                if s.agent not in ("codex", "claude"):
                    info = adapters.herdr_agents().get(s.session_id)
                if info and s.agent == "claude" and info.get("agent_status") in ("idle", "done"):
                    skipped = "herdr_wait_hook"
                elif info and info.get("pane_id") and info.get("agent_status") in ("idle", "done"):
                    ok = run(["herdr", "agent", "prompt", info["pane_id"], notice], timeout=10) is not None
                    attempt("herdr-prompt", ok, "herdr 입력")
                elif not in_herdr and not info and not surface and (term := orca_term(s)):
                    attempt("orca-input", orca_type(term, notice), "Orca 입력")
                elif in_herdr:
                    skipped = (f"herdr_status={info.get('agent_status')}" if info and info.get("pane_id")
                               else "herdr_unmapped")
    failed = {
        "codex-queue": "queue_failed", "cmux-unhibernate": "unhibernate_failed", "cmux-message": "cmux_message_failed",
        "cmux-paste": "paste_failed", "herdr-prompt": "herdr_prompt_failed", "orca-input": "orca_input_failed",
    }
    code = failed[transports[-1]] if transports else skipped or "no_surface"
    return finish(None if delivered else code)


def _cmux_payload(raw: str | None, surface: str) -> dict:
    try:
        data = json.loads(raw or "")
    except ValueError:
        return {}
    if isinstance(data, dict) and str(data.get("surface_id")).lower() == surface.lower():
        return data
    return {}


def _codex_cmux_paste(exe: str, surface: str, notice: str) -> tuple[str, str | None]:
    """Distinguish a proven refusal from a write that may already have happened."""
    try:
        result = subprocess.run([exe, "--json", "--id-format", "uuids", "paste", "--surface", surface,
                                 "--submit", "--", notice],
                                capture_output=True, text=True, timeout=10,
                                env={**(adapters._cmux_env() or os.environ), "LC_ALL": "C", "LANG": "en_US.UTF-8"})
    except OSError:
        return "unavailable", "paste_failed"
    except subprocess.TimeoutExpired:
        return "uncertain", "paste_timeout"
    if result.returncode:
        if "so nothing was sent" in result.stderr:
            if "holds text someone is typing" in result.stderr:
                return "deferred", "draft"
            if "waiting on a question or dialog" in result.stderr:
                return "deferred", "dialog"
        return "uncertain", "paste_unconfirmed"
    payload = _cmux_payload(result.stdout, surface)
    if payload.get("delivery") == "delivered" and payload.get("submitted") is True and not payload.get("submit_error"):
        return "submitted", None
    return "uncertain", "paste_unconfirmed"


def _foreground_tty(pid: int) -> str | None:
    out = run([TRUSTED_PS, "-o", "uid=,pgid=,tpgid=,tty=", "-p", str(pid)], timeout=5)
    fields = (out or "").split()
    if len(fields) == 4:
        uid, pgid, foreground, tty = fields
        if (uid == str(os.geteuid()) and pgid == foreground and pgid.isdigit() and int(pgid) > 0
                and tty != "-" and "?" not in tty):
            return tty
    return None


def _cmux_input_block(exe: str, surface: str) -> tuple[str, str] | None:
    state = _cmux_payload(run([exe, "rpc", "surface.input_state", json.dumps({"surface_id": surface})],
                              timeout=5, env=adapters._cmux_env()), surface)
    if state.get("terminal") is not True or state.get("agent") is not True:
        return "unavailable", "state_unknown"
    if state.get("state") in ("draft", "dialog"):
        return "deferred", state["state"]
    if state.get("lifecycle") == "running":
        return "deferred", "busy"
    if state.get("state") != "empty" or state.get("blocks_typing") is not False:
        return "unavailable", "state_unknown"
    return None


def _wake_codex_cmux(
    conn, sid: str, pid: int, ids: list[str], surface: str, transports: list[str],
) -> tuple[str, str | None]:
    from stoner import agents

    original_process = start_id(pid)
    visible = screen(surface) or ""
    if any(mark in visible.lower() for mark in BUSY_MARKS):
        return "deferred", "busy"
    exe = adapters.cmux_cli()
    if not exe:
        return "unavailable", "state_unknown"
    if not original_process:
        return "unavailable", "pid_mismatch"
    transports.append("cmux-input-state")
    if block := _cmux_input_block(exe, surface):
        return block
    if not any(line.lstrip().startswith("›") for line in visible.splitlines()):
        return "unavailable", "state_unknown"
    # Refresh process ownership and terminal routing after the screen and input-state reads.
    owners = agents._codex_live()
    tty = _foreground_tty(pid)
    if (not owners or owners.get(sid) != pid or list(owners.values()).count(pid) != 1
            or not tty or codex_cmux_surface(conn, sid, pid, tty=tty) != surface
            or start_id(pid) != original_process):
        return "unavailable", "pid_mismatch"
    if block := _cmux_input_block(exe, surface):
        return block
    if start_id(pid) != original_process:
        return "unavailable", "pid_mismatch"
    s = load_session(conn, sid)
    now = time.time()
    if not s or s.pid != pid or s.ended_at is not None or s.continued_in or not terminal_on(conn):
        return "deferred", "session_changed"
    if codex_approval_wait(conn, sid):
        return "deferred", "dialog"
    if not adapters.codex_waiting(s.agent, s.waiter_token, s.waiter_until, now):
        return "deferred", "session_changed"
    remaining = [m for m in mailbox.pending_for(conn, sid, now) if m.id in ids]
    if not remaining:
        return "deferred", "no_pending"
    notice = adapters.pending_notice(conn, sid, remaining)
    # Reserve before the external call so an interrupted listener cannot paste twice.
    with conn:
        reserved = conn.execute(
            "INSERT OR IGNORE INTO watchdog (kind, ref, since, attempts, tried) VALUES (?, ?, ?, 0, ?)",
            (CODEX_CMUX_WRITE, sid, now, json.dumps([m.id for m in remaining]))).rowcount
    if not reserved:
        return "uncertain", None  # Another listener owns this attempt and its observation.
    transports.append("cmux-paste")
    outcome, code = _codex_cmux_paste(exe, surface, notice)
    if outcome in ("deferred", "unavailable"):
        with conn:
            conn.execute("DELETE FROM watchdog WHERE kind = ? AND ref = ?", (CODEX_CMUX_WRITE, sid))
    return outcome, code


def _record_deferred(conn, s: Session, oldest_id: str, transports: list[str], code: str, now: float) -> None:
    # The listener can see the same draft or dialog every poll while the oldest message stays pending.
    health.record_wake(conn, s.session_id, s.agent, transports, "deferred", code, now, source="watchdog",
                       event_id=f"deferred:{s.session_id}:{oldest_id}:{code}")


def _watch(conn, kind: str, ref: str):
    return conn.execute("SELECT since, attempts, attempt_at, alerted_at, tried FROM watchdog WHERE kind = ? AND ref = ?",
                        (kind, ref)).fetchone()


def codex_cmux_write_pending(conn, sid: str, ids) -> bool:
    reservation = _watch(conn, CODEX_CMUX_WRITE, sid)
    return bool(reservation and set(json.loads(reservation[4])).intersection(ids))


def _managed_worker(conn, sid: str) -> bool:
    return conn.execute("SELECT 1 FROM spawned_work WHERE session_id = ? AND closed_at IS NULL",
                        (sid,)).fetchone() is not None


def _tell_senders(conn, msg_ids: list[str], target: str, text: str, now: float, *, managed_approval=False) -> None:
    """메시지를 보낸 세션(사람·채널·stoner 말고)에도 알림. 채널 알림과 겹치지 않게 깨우지 않음 (다음 hook 에서 받음)."""
    marks = ",".join("?" * len(msg_ids))
    senders = {r[0] for r in conn.execute(
        f"SELECT DISTINCT m.sender FROM message m JOIN agent_session s ON s.session_id = m.sender "
        f"WHERE m.id IN ({marks})", msg_ids)} - {target}
    if managed_approval:
        # 작업 세션의 승인 대기는 별도 지연 알림으로 dispatcher 에 전달.
        from stoner import ingress
        if role := ingress.get_role(conn):
            senders = {sid for sid in senders if store.resolve_session(conn, sid) != role.session_id}
    for sender in sorted(senders):
        mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=sender, body=text, now=now,
                     reply_to=msg_ids[0])


def _dispatcher(conn) -> str | None:
    from stoner import ingress
    role = ingress.get_role(conn)
    return store.resolve_session(conn, role.session_id) if role else None


def _ask_app_wake(conn, s: Session, msgs, now: float, wait_sec: float, disp: str, why: str) -> bool:
    """알리기 전에 dispatcher 에게 앱 세션 메시지로 깨워 달라고 함 (#285: stoner 는 세션이 Claude 데스크톱 앱 안에 있는지
    모르지만 dispatcher 는 앱 기능으로 깨울 수 있었음). 이번 대기에서 한 번만. True 면 아직 기다리는 중 → 알리지 않음.
    wait_sec 가 0 이면 False (지금처럼 바로 알림)."""
    if wait_sec <= 0:
        return False
    if prior := _watch(conn, APP_WAKE, s.session_id):
        return now - prior[0] < wait_sec
    text = t(APP_WAKE_ASK, name=s.name, n=len(msgs), ids=" ".join(f"#{m}" for m, _ in msgs[:5]),
             ago=_ago(now - msgs[0][1]), sid=s.session_id, wait=_ago(wait_sec), why=why)
    with conn:
        conn.execute("INSERT INTO watchdog (kind, ref, since, attempts) VALUES (?, ?, ?, 0) "
                     "ON CONFLICT(kind, ref) DO UPDATE SET since = excluded.since", (APP_WAKE, s.session_id, now))
        mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=disp, body=text, now=now,
                     priority="wake", reply_to=msgs[0][0])
    return True


def _alert_messages_behind_cmux_write(conn, s: Session, msgs, reserved_ids: set[str], last_reported: float | None,
                                     now: float, grace: float) -> Alert | None:
    waiting = [(mid, created) for mid, created in msgs if mid not in reserved_ids
               and (last_reported is None or created > last_reported) and now - created >= grace]
    if not waiting:
        return None
    new_ids = [mid for mid, _ in waiting]
    text = t("⚠️ {name}: {ids} · 앞선 Codex 붙여넣기 또는 제출이 미확인이어서 대기 중. 탭에서 확인",
             name=s.name, ids=" ".join(f"#{mid}" for mid in new_ids))
    with conn:
        conn.execute("UPDATE watchdog SET alerted_at = ? WHERE kind = ? AND ref = ?",
                     (waiting[-1][1], CODEX_CMUX_WRITE, s.session_id))
        _tell_senders(conn, new_ids, s.session_id, text, now)
    return Alert(text, new_ids[0])


def _finished_codex_waits(conn, now):
    """A missing PostToolUse must not keep completed commands on the board. A more recent hook alone proves nothing."""
    from stoner import remote, waittab
    waits = conn.execute(
        "SELECT w.session_id,w.since,w.tool_use_id,p.created_at FROM session_wait w JOIN agent_session s USING(session_id) "
        "JOIN codex_pending_command p ON p.session_id=w.session_id AND p.tool_key=w.tool_use_id "
        "WHERE w.cleared_at IS NULL AND w.reason='permission' AND w.tool_use_id LIKE 'in:%' AND s.agent='codex' "
        "AND s.ended_at IS NULL AND s.continued_in IS NULL AND w.since>=? AND p.created_at BETWEEN w.since AND ? "
        "AND NOT EXISTS(SELECT 1 FROM session_guard WHERE session_id=w.session_id)", (now - remote.PENDING_KEEP, now - 10)).fetchall()
    for sid, since, key, latest in waits:
        if mailbox.is_dispatcher(conn, sid):
            continue
        from stoner import top_history
        commands = conn.execute("SELECT command,created_at FROM codex_pending_command WHERE session_id=? AND created_at>=? "
                                "ORDER BY created_at", (sid, since)).fetchall()
        if not commands or commands[0][1] != since or commands[-1][1] != latest or not top_history.commands_finished(sid, commands, now):
            continue
        # A new approval can arrive while the file is read, even for the exact same command.
        with conn:
            conn.execute(waittab.DEFER_RESTORE_SQL + " AND since=? AND tool_use_id=? AND reason='permission' "
                         "AND NOT EXISTS (SELECT 1 FROM session_guard WHERE session_id=session_wait.session_id) "
                         "AND NOT EXISTS (SELECT 1 FROM codex_pending_command WHERE session_id=? AND created_at>?)",
                         (now, sid, since, key, sid, latest))


def check(conn: sqlite3.Connection, now: float, live=None, exclude=frozenset(), log=lambda *_: None) -> list[Alert]:
    """한 회차. 채널로 보낼 알림 목록 반환 (보낸 세션에 알리는 것은 여기서 함).
    live: agents.live_sessions() 결과 (프로세스 기준 생존 판정). 없으면 판정할 세션이 있을 때만 만듦."""
    # Reuse tab identities only for this check; screen reads still reflect the current state.
    surfaces = cache(cmux_surfaces)
    by_session: dict[str, str | None] = {}

    def locate(s: Session) -> str | None:
        if s.session_id not in by_session:
            by_session[s.session_id] = locate_surface(s, surfaces=surfaces)
        return by_session[s.session_id]

    wake_sec, alert_sec, stall_sec, busy_sec, app_wake_sec = (
        setting(conn, k) for k in ("watchdog_wake_sec", "watchdog_alert_sec", "watchdog_stall_sec", "watchdog_busy_sec",
                                   "watchdog_app_wake_sec"))
    from stoner import remote
    from stoner import autonomy
    with conn:
        autonomy.remind(conn, now)
    _finished_codex_waits(conn, now)
    remote.notify_dispatcher_of_waits(conn, now, wake_sec + alert_sec, WINDOW)
    alerts: list[Alert] = []
    pending = undelivered(conn, now, exclude)
    for sid, since, alerted_at in conn.execute(
            "SELECT ref, MIN(since), MAX(alerted_at) FROM watchdog WHERE kind IN ('wake', 'approval-wait', ?, ?) GROUP BY ref",
            (CODEX_CMUX_WRITE, APP_WAKE),
    ).fetchall():
        if sid in pending or sid in exclude:
            continue
        with conn:
            conn.execute("DELETE FROM watchdog WHERE kind IN ('wake', 'approval-wait', ?, ?) AND ref = ?",
                         (CODEX_CMUX_WRITE, APP_WAKE, sid))
        took = conn.execute("SELECT 1 FROM delivery WHERE session_id = ? AND delivered_at >= ?", (sid, since)).fetchone()
        if alerted_at and took and (s := load_session(conn, sid)):  # 만료로 빠진 것은 회복이 아님
            alerts.append(Alert(t("✅ {name} 가 메시지를 가져감", name=s.name), None))
    ids = None
    for sid, msgs in pending.items():
        oldest = msgs[0][1]
        if now - oldest < wake_sec:
            continue  # 대기자는 3초마다 봄 → 그 안에 가져가는 게 보통
        s = load_session(conn, sid)
        if not s or s.continued_in:
            continue
        if ids is None:
            if live is None:
                from stoner import agents
                live = agents.live_sessions()
            ids = store.live_ids(conn, live)
        alive = store.is_live(live, ids, s.agent, sid, s.ended_at, s.pid)
        w = _watch(conn, "wake", sid)
        mids = [mid for mid, _ in msgs]
        reservation = _watch(conn, CODEX_CMUX_WRITE, sid)
        if reservation:
            reserved_ids = set(json.loads(reservation[4]))
            if reserved_ids.isdisjoint(mids):
                with conn:
                    conn.execute("DELETE FROM watchdog WHERE kind IN ('wake', ?) AND ref = ?", (CODEX_CMUX_WRITE, sid))
                reservation = w = None
            elif alert := _alert_messages_behind_cmux_write(conn, s, msgs, reserved_ids, reservation[3],
                                                           now, wake_sec + alert_sec):
                alerts.append(alert)
        live_pid = live.pids.get(sid) if s.agent in live.agents else None
        in_herdr = store.session_in_herdr(conn, sid)
        codex_wait = alive and s.agent == "codex" and codex_approval_wait(conn, sid)
        # Claude 는 질문·확인 창이 열리면 대기자를 일부러 내림 (remote.handle_hook) → 깨울 수 없고 답한 뒤 hook 이 넣음 (#ee1fa4ba)
        claude_wait = (alive and s.agent == "claude" and not s.waiter_live(now)
                       and dialog_wait(conn, sid, lambda: _claude_screen(s, in_herdr, locate)))
        if codex_wait or claude_wait:
            surf = locate(s) if codex_wait and not in_herdr and s.pid == live_pid else None
            approval = claude_wait or codex_prompt_shown(conn, sid, screen(surf) if surf else None)
            # 확인 창 없이 작업 중이면 깨울 수 없고(입력 불가) 다음 도구 호출 hook 이 메시지를 넣음 → 그 이유를 알림
            unseen = codex_wait and codextab.closed(conn, sid)  # 답할 탭이 없음 → /pending 으로 보내지 않음
            _record_deferred(conn, s, mids[0], [], "dialog" if approval else "busy", now)
            prior = _watch(conn, "approval-wait", sid)
            if now - oldest >= wake_sec + alert_sec and (not prior or msgs[-1][1] > prior[3]):
                text = t("⏳ {name}: #{id} · {reason}", name=s.name, id=msgs[0][0],
                         reason=t("stoner 가 닫은 Codex 탭이라 깨우지 않음") if unseen
                         else t("확인 창에서 멈춤 — 그 탭에서 답하면 메시지를 받음") if claude_wait
                         else t("Codex 승인 대기 — /pending 으로 확인") if approval
                         else t("Codex 작업 중 (확인 창 없음) — 다음 도구 호출 때 받음"))
                managed = codex_wait and approval and _managed_worker(conn, sid)
                with conn:
                    conn.execute("INSERT INTO watchdog (kind, ref, since, attempts, alerted_at) "
                                 "VALUES ('approval-wait', ?, ?, 0, ?) "
                                 "ON CONFLICT(kind, ref) DO UPDATE SET alerted_at = excluded.alerted_at",
                                 (sid, oldest, now))
                    _tell_senders(conn, [m for m, _ in msgs], sid, text, now, managed_approval=managed)
                alerts.append(Alert(text, msgs[0][0], managed))
            continue
        if w and w[3] and w[1] >= WAKES:
            if reservation or msgs[-1][1] <= w[3]:
                continue
            with conn:
                conn.execute("UPDATE watchdog SET attempts = 0, attempt_at = NULL, alerted_at = NULL, tried = NULL "
                             "WHERE kind = 'wake' AND ref = ?", (sid,))
                conn.execute("DELETE FROM watchdog WHERE kind = ? AND ref = ?", (APP_WAKE, sid))
            w = (w[0], 0, None, None, None)
        if alive and busy(s, now, busy_sec, None):
            continue
        surf = locate(s) if not in_herdr and alive and (s.agent != "codex" or s.pid == live_pid) else None
        scr = screen(surf) if surf else (orca_screen(o) if not in_herdr and alive and (o := orca_term(s)) else None)
        # 화면을 읽었으면 화면을, herdr 가 쉬는 중이라고 하면 그것을 따름 (Esc 로 멈춘 턴은 끝 기록이 없음)
        seen = bool(scr and scr.strip()) or in_herdr and (
            adapters.herdr_agents().get(sid) or {}).get("agent_status") in ("idle", "done")
        turn = turn_open(conn, s, now) if alive and not seen else None
        if alive and (busy(s, now, busy_sec, scr) or (turn and working(conn, s, now))):
            continue
        if w is None:
            with conn:
                conn.execute("INSERT INTO watchdog (kind, ref, since, attempts) VALUES ('wake', ?, ?, 0)", (sid, oldest))
            w = (oldest, 0, None, None, None)
        _, attempts, attempt_at, _, tried = w
        if attempts < WAKES and (attempts == 0 or now - attempt_at >= wake_sec):
            from stoner import engine_contract
            transports = []
            cmux_outcome, code = None, None
            if reservation:
                cmux_outcome = "uncertain"
            elif (alive and adapters.codex_waiting(s.agent, s.waiter_token, s.waiter_until, now)
                    and terminal_on(conn) and "codex-queue" not in engine_contract.enabled_targets(conn)
                    and (surface := codex_cmux_surface(conn, sid, s.pid)) and sid not in adapters.herdr_agents()):
                cmux_outcome, code = (_wake_codex_cmux(conn, sid, s.pid, mids, surface, transports)
                                      if s.pid == live_pid else ("unavailable", "pid_mismatch"))
            if cmux_outcome == "deferred":
                _record_deferred(conn, s, mids[0], transports, code, now)
                continue
            if cmux_outcome:
                done = [t({
                    "submitted": "터미널 입력",
                    "uncertain": "Codex 붙여넣기 또는 제출 미확인: 탭에서 확인",
                    "unavailable": "Codex 자동 입력 보류: 입력 상태 또는 탭 소유 확인 불가",
                }[cmux_outcome])]
                if cmux_outcome == "unavailable" and "cmux-paste" not in transports:
                    _record_deferred(conn, s, mids[0], transports, code, now)
            else:
                why = []
                done = wake(conn, s, mids, alive, locate=locate if s.agent != "codex" or surf else lambda _: None,
                            now=now, why=why)
            if cmux_outcome or (not alive and not done):
                attempts = WAKES  # This path has no safe automatic retry.
            else:
                attempts += 1
            seen = (tried or "").split(", ") + done  # 같은 수단을 두 번 써도 한 번만 적음
            tried = ", ".join(dict.fromkeys(x for x in seen if x)) or None
            with conn:
                conn.execute("UPDATE watchdog SET attempts = ?, attempt_at = ?, tried = ? WHERE kind = 'wake' AND ref = ?",
                             (attempts, now, tried, sid))
                # A paste may already have happened. Save its result with the required watchdog write,
                # using the writer lock already held by the update above.
                if "cmux-paste" in transports:
                    health.record_wake(conn, sid, s.agent, transports, "failed" if code else "delivered",
                                       code, now, source="watchdog", event_id=f"{sid}@{now!r}")
            if cmux_outcome:
                log(t("watchdog: {sid} Codex cmux → {tried}", sid=sid[:8], tried=", ".join(done)))
            else:
                log(t("watchdog: {sid} 깨우기 {n}회차 → {tried}", sid=sid[:8], n=attempts,
                      tried=", ".join(done) or ("- (" + ", ".join(why) + ")" if why else "-")))
            attempt_at = now
            if attempts < WAKES:
                continue
        if attempts < WAKES or (alive and now - attempt_at < alert_sec):
            continue
        # 데스크톱 앱 세션이면 dispatcher 가 앱 기능으로 깨울 수 있음 (#285). 받는 세션이 dispatcher 자신이면 해당 없음
        app_wake = alive and s.agent == "claude" and (disp := _dispatcher(conn)) is not None \
            and not mailbox._same_session(conn, sid, disp)
        if app_wake and _ask_app_wake(conn, s, msgs, now, app_wake_sec, disp,
                                      turn or t("쉬는 중이고 깨울 대기자 없음")):
            continue
        if app_wake and _watch(conn, APP_WAKE, sid):
            tried = ", ".join(x for x in (tried, t("dispatcher 에 앱 깨우기 요청")) if x)
        unseen = s.agent == "codex" and codextab.closed(conn, sid)
        if unseen:
            hint = t("할 수 있는 것: 다른 세션에 넘기기 · 탭 다시 열기 (codex resume {sid})", sid=sid)
        elif not alive:
            hint = t("할 수 있는 것: 다른 세션에 넘기기 · 세션 다시 열기 (claude --resume {sid})", sid=sid)
        elif terminal_on(conn):
            hint = t("할 수 있는 것: 그 탭에서 아무 입력 · 다른 세션에 넘기기")
        else:
            hint = t("할 수 있는 것: 그 탭에서 아무 입력 · 다른 세션에 넘기기 · stoner config set wake_terminal on (꺼 둔 자동 입력 다시 켜기)")
        if app_wake:
            hint += t(" · dispatcher 에게 Claude 앱 세션 메시지로 깨워 달라고 하기")
        blocked = None
        if alive and in_herdr and s.agent == "codex" and not unseen:
            info = adapters.herdr_agents().get(sid) if terminal_on(conn) else None
            blocked = adapters.herdr_codex_block(conn, sid, info, now)
        text = t("⚠️ 세션 무응답: {name}\n메시지 {n}건 ({ids}) {ago}째 안 가져감\n이유: {reason}\n시도: {tried}\n{hint}",
                 name=s.name, n=len(msgs), ids=" ".join(f"#{m}" for m, _ in msgs[:5]), ago=_ago(now - oldest),
                 reason=t("stoner 가 닫은 Codex 탭이라 깨우지 않음") if unseen
                 else adapters.herdr_codex_text(blocked, sid) if blocked else reason(s, alive, now, turn),
                 tried=tried or t("깨울 수단 없음"), hint=hint)
        with conn:
            conn.execute("UPDATE watchdog SET alerted_at = ? WHERE kind = 'wake' AND ref = ?", (now, sid))
            _tell_senders(conn, [m for m, _ in msgs], sid, text, now)
        alerts.append(Alert(text, msgs[0][0]))
    if stall_sec > 0:
        alerts.extend(_stalled(conn, now, stall_sec, busy_sec, exclude, locate))
        _progress_reminders(conn, now, stall_sec, exclude)
    alerts.extend(_self_addressed(conn, now))
    return alerts


def _self_addressed(conn, now: float) -> list[Alert]:
    """보낸 세션 자신에게 간 깨울 메시지(handoff·reply·wake). 자기 메시지는 전달하지 않으므로 배달 0건으로 조용히 남음
    (undelivered 도 뺌, #233). 메시지마다 한 번: 보낸 세션과 dispatcher 에 알림. dispatcher 가 없거나 보낸 쪽이
    dispatcher 면 채널 알림으로."""
    from stoner import ingress
    # 받는 곳이 자기 자신인지는 Python 에서 판정: 앞부분 ID·이어진 세션·role 담당 세션까지 풀어야 해서 SQL 동등 비교로는 못 잡음
    rows = conn.execute(
        "SELECT m.id, m.kind, m.sender, m.to_type, m.to_value FROM message m WHERE m.to_type IN ('session', 'role') "
        "AND (m.expires_at IS NULL OR m.expires_at > ?1) AND m.created_at > ?2 "
        "AND (m.priority = 'wake' OR m.kind IN ('handoff', 'reply')) "
        "AND NOT EXISTS (SELECT 1 FROM delivery d WHERE d.message_id = m.id) "
        "AND NOT EXISTS (SELECT 1 FROM watchdog w WHERE w.kind = ?3 AND w.ref = m.id) ORDER BY m.created_at",
        (now, now - WINDOW, SELF_KIND)).fetchall()
    rows = [(mid, kind, sender) for mid, kind, sender, to_type, to_value in rows
            if store.session_exists(conn, sender) and mailbox.addressed_to_self(conn, sender, to_type, to_value)]
    if not rows:
        return []
    role = ingress.get_role(conn)
    disp = store.resolve_session(conn, role.session_id) if role else None  # 이어진 dispatcher 에 한 번만
    alerts = []
    for mid, kind, sender in rows:
        s = load_session(conn, sender)
        text = t(SELF_NOTICE, id=mid, kind=kind, name=s.name if s else sender[:8])
        to_dispatcher = disp and not mailbox._same_session(conn, sender, disp)
        with conn:
            conn.execute("INSERT INTO watchdog (kind, ref, since, attempts, alerted_at) VALUES (?, ?, ?, 0, ?)",
                         (SELF_KIND, mid, now, now))
            if s:
                mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=sender, body=text,
                             now=now, reply_to=mid)
            if to_dispatcher:
                mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=disp,
                             body=text, now=now, reply_to=mid)
        if not to_dispatcher:
            alerts.append(Alert(text, mid))
    return alerts


def _progress_reminders(conn, now, stall_sec, exclude):
    """진행이 끊긴 인계마다 한 번만 내부 알림. 깨우기·재배정은 기존 lease 판정에 맡김."""
    from stoner import assignment, autonomy, goals, lease_failover

    # 같은 세션의 다른 hook은 진행 근거가 아님. 정기 보고는 요청을 실제로 받은 때부터 기다림.
    due = (
        "SELECT t.id, m.id, m.sender, m.to_value, m.state, t.updated_at FROM assignment a "
        "JOIN task t ON t.id=a.task_id AND t.owner=a.session_id AND t.handoff_id=a.handoff_id "
        "JOIN message m ON m.id=a.handoff_id AND m.to_value=a.session_id "
        "LEFT JOIN watchdog w ON w.kind='progress' AND w.ref=m.id "
        "WHERE a.ended_at IS NULL AND t.state='working' AND t.done_at IS NULL "
        "AND m.state IN ('accepted','working') AND (m.expires_at IS NULL OR m.expires_at>?1) "
        "AND t.updated_at>?2 AND t.updated_at<=?3 AND (w.since IS NULL OR w.since<t.updated_at) "
        "UNION ALL SELECT NULL, m.id, m.sender, m.to_value, r.role, d.delivered_at "
        "FROM session_role r JOIN goal g ON r.role='goal:'||g.name AND g.state='open' "
        "JOIN message m ON m.to_type||':'||m.to_value='session:'||r.session_id "
        "JOIN delivery d ON d.session_id=r.session_id AND d.message_id=m.id AND d.status='delivered' "
        "WHERE m.sender='stoner' AND m.kind='event' AND instr(m.body,r.role||?4)=1 "
        "AND m.created_at>=r.assigned_at AND m.created_at>?2 AND d.delivered_at<=?3 "
        "AND (m.expires_at IS NULL OR m.expires_at>?1) "
        "AND NOT EXISTS (SELECT 1 FROM watchdog w WHERE w.kind='progress' AND w.ref=m.id) "
        "AND NOT EXISTS (SELECT 1 FROM message p WHERE p.sender=r.session_id AND p.kind='reply' "
        "AND p.created_at>=d.delivered_at AND (p.to_type='channel' OR (p.to_type='session' AND p.to_value=?5)) "
        "AND (p.reply_to=m.id OR instr(p.body,'[정기 보고]')=1 OR instr(p.body,'[progress] [정기 보고]')=1))")
    args = (now, now - WINDOW, now - stall_sec, autonomy._report_head(""), _dispatcher(conn))
    if not conn.execute(due + " LIMIT 1", args).fetchone():
        return
    with conn:
        assignment.begin(conn)
        waits = lease_failover._waits(conn, now)
        disp = _dispatcher(conn)
        for tid, mid, sender, sid, state, since in conn.execute(due, (*args[:4], disp)).fetchall():
            if sid in exclude or sid in waits:
                continue
            if tid and (not mailbox.assignment_mark(conn, "handoff", sender, mid) or goals.resting_lead(conn, sid, tid)):
                continue
            recipients = {sid, disp} - {None}
            if mailbox._guarded_send(conn, "stoner", now, reply_to=mid):
                recipients = {s for s in recipients if not mailbox._unguardable(conn, "session", s)}
                if not recipients:
                    continue
            minutes = int((now - since) // 60)
            if tid:
                text = t("#{id} {state} 이후 {min}분간 해당 요청의 진행 기록 없음. 현재 배정과 회신 여부 확인 필요. 중복 실행·권한 확대 금지.",
                         id=mid, state=state, min=minutes)
            else:
                text = t("{role} 정기 보고 요청 #{id} 전달 후 {min}분간 보고 회신 기록 없음. 보고 여부 확인 필요.",
                         id=mid, role=state, min=minutes)
            conn.execute("INSERT INTO watchdog(kind,ref,since,attempts,alerted_at) VALUES ('progress',?,?,0,?) "
                         "ON CONFLICT(kind,ref) DO UPDATE SET since=excluded.since, alerted_at=excluded.alerted_at",
                         (mid, since, now))
            for recipient in recipients:
                mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=recipient,
                             reply_to=mid, body=text, now=now)


def _stalled(conn, now: float, stall_sec: float, busy_sec: float, exclude, locate) -> list[Alert]:
    """전달됐는데 확인(ack)·답·상태 변경이 없는 handoff. 메시지마다 한 번."""
    rows = conn.execute(
        "SELECT m.id, m.to_value, d.delivered_at FROM message m "
        "JOIN delivery d ON d.message_id = m.id AND d.session_id = m.to_value "
        "WHERE m.to_type = 'session' AND m.kind = 'handoff' AND m.state = 'submitted' AND d.acked_at IS NULL "
        "AND d.delivered_at <= ?1 AND m.created_at > ?2 "
        "AND NOT EXISTS (SELECT 1 FROM message r WHERE r.reply_to = m.id AND r.sender = m.to_value) "
        "AND NOT EXISTS (SELECT 1 FROM watchdog w WHERE w.kind = 'stall' AND w.ref = m.id)",
        (now - stall_sec, now - WINDOW)).fetchall()
    alerts = []
    for mid, sid, delivered in rows:
        if sid in exclude:
            continue
        s = load_session(conn, sid)
        text = t("⏳ {name} 가 #{id} 를 받고 {min}분째 확인·답 없음", name=s.name if s else sid[:8], id=mid,
                 min=int((now - delivered) // 60))
        approval = False
        if s and s.agent == "codex" and s.ended_at is None and not s.continued_in:
            surf = locate(s)
            scr = screen(surf) if surf else None
            approval = codex_prompt_shown(conn, sid, scr)
            if approval:
                status = t("Codex 승인 대기 — /pending 으로 확인")
            else:
                status = (t("Codex 작업 중 — 다음 훅에서 메시지를 받을 수 있음")
                          if busy(s, now, busy_sec, scr) else reason(s, True, now))
            text = t("⏳ {name}: #{id} · {reason}", name=s.name, id=mid, reason=status)
        managed = approval and _managed_worker(conn, sid)
        with conn:
            conn.execute("INSERT INTO watchdog (kind, ref, since, attempts, alerted_at) VALUES ('stall', ?, ?, 0, ?)",
                         (mid, delivered, now))
            _tell_senders(conn, [mid], sid, text, now, managed_approval=managed)
        alerts.append(Alert(text, mid, managed))
    return alerts


ASK_GRACE = 86400           # 질문이 답 없이 만료되고 이만큼 지나면 dispatcher 에 '다시 물을지' 알림
ASK_WINDOW = 14 * 86400     # 만료된 지 이보다 오래된 질문은 안 봄 (처음 켤 때 옛 질문 알림이 쏟아지지 않게)
ASK_KIND = "ask-expired"    # watchdog 기록 종류: 질문 메시지마다 한 번
# lease_failover.RESUME_KIND·CANDIDATE_KIND·LEGACY_KIND (watchdog 을 부를 때 그 모듈을 import 하지 않게 여기에도 둠)
LEASE_KINDS = ("lease-resume", "lease-candidate", "lease-legacy", "lease-alive", "lease-released")


def expired_asks(conn: sqlite3.Connection, now: float) -> str | None:
    """PENDING 메모에 이어진 채널 질문이 답(인용 답장) 없이 만료되고 ASK_GRACE 가 지났으면 dispatcher 에 event 하나로 알림.
    질문마다 한 번. 메모는 닫지 않음 (다시 물을지·닫을지는 dispatcher 가 정함). 보낸 알림 글(없으면 None)."""
    from stoner import ingress, memo, report
    role = ingress.get_role(conn)
    if not role:
        return None  # dispatcher 가 없으면 status 블록에만 보임
    fresh: dict[str, tuple[memo.Ask, list[int]]] = {}
    for m, asks in memo.waiting(conn, now):
        for a in asks:
            if (a.expired(now) and now - ASK_WINDOW <= a.expires_at <= now - ASK_GRACE
                    and not _watch(conn, ASK_KIND, a.id)):
                fresh.setdefault(a.id, (a, []))[1].append(m.id)
    if not fresh:
        return None
    lines = [t("❓ 사용자에게 한 질문이 답 없이 만료됨 — 다시 물을지 정하세요 (끝난 일이면 stoner memo --done ID)")]
    for a, memos in sorted(fresh.values(), key=lambda p: p[0].created_at):
        lines.append(t("  질문 #{id} · 보낸 때 {ago} · PENDING 메모 {memos}", id=a.id,
                       ago=report.ago(a.created_at, now), memos=" ".join(f"#{i}" for i in memos)))
    text = "\n".join(lines)
    with conn:
        for a, _ in fresh.values():
            conn.execute("INSERT INTO watchdog (kind, ref, since, attempts, alerted_at) VALUES (?, ?, ?, 0, ?)",
                         (ASK_KIND, a.id, now, now))
        mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=role.session_id, body=text,
                     now=now)
    return text


def prune(conn: sqlite3.Connection, now: float) -> None:
    from stoner import failover, news
    news.prune(conn, now)  # Also runs when source polling is disabled.
    cutoff = now - 2 * WINDOW
    # 만료 질문 알림 기록은 ASK_WINDOW 동안 남김 (지우면 같은 질문을 다시 알림). 배정 failover 기록(LEASE_KINDS)은 그 배정이
    # 끝날 때 lease_failover 가 지움 — 열린 배정의 후보 알림을 기간이 지났다고 지우면 같은 후보를 다시 알림
    # 닫은 탭 기록은 알릴 때까지 남김: 아직 안 실었거나(tried 없음), 실은 정기 보고 요청을 dispatcher 가 아직 못 받음 (만료되면 다시 실음)
    args = (ASK_KIND, cutoff, now - ASK_WINDOW, *LEASE_KINDS, failover.CLOSED_TAB)
    # autonomy.remind owns the report cursors and removes them when the owner changes.
    where = ("(kind NOT IN ('autonomy', ?1, ?4, ?5, ?6, ?7, ?8) AND since < ?2 AND NOT (kind = ?9 AND (tried IS NULL OR EXISTS ("
             "SELECT 1 FROM message m WHERE m.id = watchdog.tried AND NOT EXISTS (SELECT 1 FROM delivery d WHERE d.message_id = m.id))))) "
             "OR (kind = ?1 AND since < ?3)")
    if conn.execute(f"SELECT 1 FROM watchdog WHERE {where} LIMIT 1", args).fetchone():
        with conn:
            conn.execute(f"DELETE FROM watchdog WHERE {where}", args)
