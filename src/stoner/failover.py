"""디스패처 장애 감시 (stoner watchdog). launchd 가 1분마다 한 번 실행 — stoner listen·dispatcher·LLM 을 거치지 않음.

이상 신호 (하나라도 있으면 '디스패처 이상'):
  (a) 확인 창: 디스패처 세션의 권한 확인·선택 창이 dialog_sec 넘게 열려 있음
      (hook 기록 remote_ask 이후 hook 활동이 없음, 또는 cmux 화면에 확인 창 문구)
      확인 창 멈춤은 dialog_replace_sec 넘게 그대로면 버튼 없이 바로 교체 (자동 거부가 먼저 돌고, 그것도 안 되면 교체).
      버튼 없는 교체는 hook 기록으로 확인한 창만 — 화면 문구로만 잡은 창은 알리기만 함
  (b) 프로세스: 사용자 채널 요청이 밀렸는데 디스패처 역할이 없거나 그 세션 프로세스가 없음
  (c) 무응답: 사용자 채널(external) 요청이 alert_sec 넘게 확인(ack)·상태 변경·답장 없음
이상을 처음 보면 채널로 바로 알림(이유 포함), 같은 사건은 realert_sec 마다 다시 알림.
알림에 [새 디스패처로 교체]·[그대로 기다림] 버튼을 달고 사용자가 [교체] 를 눌러야만 교체함 (기본. 누름은 listen 이 처리,
버튼을 못 다는 채널은 /dispatcher new). grace_sec 를 0 보다 크게 두면 그 시간 뒤에도 그대로일 때 묻지 않고 교체 (자동 교체,
[그대로 기다림] 을 누른 사건은 빼고).
교체 전 통신 확인: '무응답' 을 알릴 때마다 그 디스패처를 고정 문구로 깨워 봄 (ping). 그 뒤 hook 활동이 생겼으면 통신이 되는
것이므로 자동 교체는 미룸. [교체] 버튼은 그때나 깨운 지 ping_sec 이 안 됐을 때 바로 바꾸지 않고 그 사실과 [그래도 교체] 를
보냄 (통신은 되는데 일을 못 하는 디스패처도 있어서 막지는 않고 사용자가 정함).
맥 절전: 감시기가 sleep_gap_sec 넘게 못 돌았으면 자다 깬 것으로 보고 그 뒤 alert_sec 동안은 판정하지 않음 (유예도 다시 셈).
교체: dispatcher_command 로 새 디스패처를 띄워 역할을 넘기고 밀린 요청을 옮긴 뒤 채널에 알림.
기존 세션은 끄지 않고 역할만 뗌 (그 세션에는 깨우지 않는 알림 한 건). close_sec 뒤에도 쉬고 있으면 그 탭을 닫음
(stoner 가 디스패처로 띄운 세션만, close_old). --to new 로 띄운 작업 세션도 일을 끝내고 쉬면 탭을 닫음 (close_done).
split-brain 방지: DB 리스(failover_lease)를 잡은 감시기 하나만 판정·교체. 교체는 역할이 그대로일 때만(비교 후 교체),
cooldown_sec 안에는 다시 교체하지 않음."""
import json
import sqlite3
import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from stoner import i18n, mailbox, store, watchdog

if TYPE_CHECKING:
    from stoner.ingress import LaunchProfile

# ingress 는 무거워서(채널·remote 등) 쓰는 함수 안에서 가져옴 — cli 가 설정 목록 때문에 이 모듈을 늘 불러옴

_EN = {
    "사용자 채널 요청이 이만큼 처리 표시(ack·상태·답장) 없으면 디스패처 이상 (초)":
        "dispatcher is abnormal when a user channel request has no ack/state/reply for this long (seconds)",
    "디스패처 확인 창이 이만큼 열려 있으면 이상 (초)": "dispatcher is abnormal when a confirmation prompt stays open this long (seconds)",
    "이상 알림 뒤 이만큼 그대로면 묻지 않고 새 디스패처로 교체 (초, 기본 0 = 알림의 버튼을 눌러야만 교체)":
        "replace the dispatcher without asking when still abnormal this long after the alert "
        "(seconds, default 0 = only when the alert's button is pressed)",
    "교체한 뒤 다음 교체까지 최소 간격 (초)": "minimum seconds between replacements",
    "디스패처 확인 창이 이만큼 열려 있으면 버튼 없이 새 디스패처로 교체 (초, 0 이면 끔)":
        "replace the dispatcher without asking when its prompt stays open this long (seconds, 0 = off)",
    "확인 창이 {min}분 뒤에도 그대로면 새 디스패처로 교체": "will replace the dispatcher if the prompt is still open in {min} min",
    "같은 이상을 다시 알리는 간격 (초)": "seconds between repeated alerts about the same problem",
    "디스패처 권한 확인 창이 이만큼 열려 있으면 자동 거부 (초, 0 이면 끔)":
        "auto-deny a dispatcher permission prompt open this long (seconds, 0 = off)",
    "🚫 디스패처 확인 창을 {ago} 동안 아무도 안 눌러 자동 거부함: {what}":
        "🚫 Auto-denied the dispatcher's prompt left unanswered for {ago}: {what}",
    "[stoner failover] 확인 창이 {ago} 동안 열려 있어 자동 거부함 ({what}). 확인이 필요한 일은 직접 하지 말고 "
    "채널로 사용자 확인을 받은 뒤 작업 세션에 넘길 것.":
        "[stoner failover] Your prompt was open for {ago}, so it was auto-denied ({what}). Do not do work that needs "
        "confirmation yourself; get the user's OK on the channel and hand it to a working session.",
    "디스패처: {name} ({state})": "dispatcher: {name} ({state})",
    "살아 있음": "alive", "종료됨": "ended",
    "판정: {verdict}": "verdict: {verdict}",
    "확인 안 된 요청: {ids}": "unacked requests: {ids}",
    "마지막 교체: {ago} 전 {old} → {new} ({why})": "last swap: {ago} ago {old} → {new} ({why})",
    "감시기: 마지막 실행 {ago} 전": "watchdog: last run {ago} ago",
    "감시기: 실행 기록 없음 (등록: stoner install-watchdog)": "watchdog: no runs yet (register: stoner install-watchdog)",
    "사용법: /dispatcher (상태) · /dispatcher new (새 디스패처로 교체) · /dispatcher back (직전 디스패처로 되돌림)":
        "usage: /dispatcher (status) · /dispatcher new (replace with a new dispatcher) · "
        "/dispatcher back (return to the previous dispatcher)",
    "사용자 요청 (/dispatcher new)": "user request (/dispatcher new)",
    "새 디스패처를 이미 띄우는 중: {sid}": "a new dispatcher is already starting: {sid}",
    "교체 못 함: {why}": "cannot replace: {why}",
    "🔁 새 디스패처 띄움: {new} (이전 {old}, 옮긴 요청 {ids}). 되돌리기: /dispatcher back":
        "🔁 New dispatcher started: {new} (was {old}, moved {ids}). Undo: /dispatcher back",
    "되돌릴 교체 기록 없음": "no replacement to undo",
    "이미 {sid} 가 디스패처": "{sid} is already the dispatcher",
    "직전 디스패처 {sid} 가 살아 있지 않음 → /dispatcher new": "previous dispatcher {sid} is not alive → /dispatcher new",
    "되돌림": "reverted",
    "↩️ 디스패처를 {old} 로 되돌림 (옮긴 요청 {ids}). {new} 는 끄지 않고 역할만 뗌":
        "↩️ Dispatcher returned to {old} (moved {ids}). {new} keeps running without the role",
    "[stoner failover] 사용자가 디스패처를 {old} 로 되돌림. 옮긴 요청 {ids} 은 답하지 말 것. 새 요청도 받지 말 것.":
        "[stoner failover] The user returned the dispatcher role to {old}. Do not answer the moved requests {ids}. "
        "Take no new requests.",
    "[stoner failover] 디스패처 역할이 다시 너에게 돌아옴. stoner inbox 로 대기 요청을 확인할 것.":
        "[stoner failover] The dispatcher role is back with you. Check waiting requests with stoner inbox.",
    "확인 창 대기 {ago}째 ({what})": "waiting at a confirmation prompt for {ago} ({what})",
    "확인 창": "prompt",
    "터미널 화면": "terminal screen",
    "디스패처 세션 없음": "no dispatcher session",
    "디스패처 세션 종료됨 (프로세스 없음)": "dispatcher session ended (no process)",
    "응답 없음 (마지막 활동 {ago} 전)": "not responding (last activity {ago} ago)",
    "못 본 채 쉬는 요청을 다시 깨워 보냄: {ids}": "re-sent requests it went idle without seeing, to wake it: {ids}",
    "⚠️ 디스패처 이상: {name}\n이유: {reasons}\n밀린 요청: {ids}\n{next}":
        "⚠️ Dispatcher problem: {name}\nReason: {reasons}\nPending requests: {ids}\n{next}",
    "⚠️ 디스패처 이상 계속 ({ago}째): {name}\n이유: {reasons}\n밀린 요청: {ids}\n{next}":
        "⚠️ Dispatcher problem continues ({ago}): {name}\nReason: {reasons}\nPending requests: {ids}\n{next}",
    "없음": "none",
    "{min}분 뒤에도 그대로면 새 디스패처로 교체": "will replace the dispatcher if still like this in {min} min",
    "자동 교체 안 함: {why}": "not replacing automatically: {why}",
    "자동 교체 안 함 — 버튼을 누르거나 /dispatcher new 를 보내야 교체":
        "not replacing automatically — press the button or send /dispatcher new to replace",
    "🔁 새 디스패처로 교체": "🔁 Replace with a new dispatcher",
    "⏳ 그대로 기다림": "⏳ Keep waiting",
    "이미 다른 디스패처로 바뀜": "The dispatcher has already changed",
    "지금은 디스패처 이상으로 보지 않음 → 교체 안 함 (그래도 바꾸려면 /dispatcher new)":
        "Not seen as a dispatcher problem right now → not replacing (send /dispatcher new to replace anyway)",
    "그대로 둠": "Left as is",
    "⏳ 디스패처 그대로 둠: {name}\n이유: {reasons}\n밀린 요청: {ids}\n"
    "교체 안 함. 계속 이상이면 다시 알림 — 바꾸려면 /dispatcher new":
        "⏳ Dispatcher left as is: {name}\nReason: {reasons}\nPending requests: {ids}\n"
        "Not replacing. Will alert again if this continues — send /dispatcher new to replace",
    "교체함: {new}": "Replaced: {new}",
    "되돌리기: /dispatcher back": "Undo: /dispatcher back",
    "교체 전에 옛 디스패처를 깨워 보고 응답을 기다리는 시간 (초, 0 이면 확인 없이 교체)":
        "how long to wait for the old dispatcher to respond to a wake before replacing it (seconds, 0 = replace without checking)",
    "감시기가 이만큼 못 돌았으면 맥이 자다 깬 것으로 보고 failover_alert_sec 동안 판정 안 함 (초, 0 이면 끔)":
        "when the watchdog has not run for this long, treat it as the Mac waking from sleep and skip judging for "
        "failover_alert_sec (seconds, 0 = off)",
    "교체하고 이만큼 지난 뒤 쉬고 있는 옛 디스패처의 탭을 닫음 (초, 0 이면 안 닫음)":
        "close an idle old dispatcher's tab this long after the replacement (seconds, 0 = never)",
    "깨운 뒤 다시 움직임 (마지막 활동 {ago} 전)": "active again after the wake (last activity {ago} ago)",
    "{ago} 전에 깨워 봄 — 곧 응답할 수 있음": "woken {ago} ago — it may respond soon",
    "아래 글에서 한 번 더 확인": "Confirm once more in the message below",
    "🔎 디스패처 {name}: {sign}\n밀린 요청: {ids}\n그래도 새 디스패처로 바꾸려면 아래 버튼 (또는 /dispatcher new)":
        "🔎 Dispatcher {name}: {sign}\nPending requests: {ids}\n"
        "To replace it with a new dispatcher anyway, use the button below (or /dispatcher new)",
    "🔁 그래도 교체": "🔁 Replace anyway",
    "맥이 방금 자다 깨서 {min}분 뒤부터 다시 판정함 → 교체 안 함 (그래도 바꾸려면 /dispatcher new)":
        "The Mac just woke from sleep; judging resumes in {min} min → not replacing (send /dispatcher new to replace anyway)",
    "디스패처를 깨워 봄 — 다시 움직이면 [교체] 를 눌러도 한 번 더 물음":
        "woke the dispatcher — if it becomes active again, [Replace] asks once more",
    "🧹 쉬고 있는 옛 디스패처 탭 닫음": "🧹 Closed idle old dispatcher tabs",
    "다시 열기: {cmd}": "reopen: {cmd}",
    "🧹 끝난 작업 세션 탭 닫음": "🧹 Closed tabs of finished work sessions",
    "dispatcher_command 미설정": "dispatcher_command not set",
    "dispatcher_command 승인 필요 (터미널에서 stoner config approve dispatcher_command)":
        "dispatcher_command needs approval (stoner config approve dispatcher_command in a terminal)",
    "{ago} 전에 교체함 (다음 교체는 {left} 뒤부터)": "replaced {ago} ago (next replacement allowed in {left})",
    "herdr 가 다시 켜지며 되살아나기를 기다림": "waiting for it to come back as herdr restarts",
    "새 디스패처를 띄우는 중": "a new dispatcher is starting",
    "띄우기 실패 뒤 {left} 뒤 다시 시도": "spawn failed; retrying in {left}",
    "새 디스패처 띄우기 실패: {err}": "failed to spawn a new dispatcher: {err}",
    "🔁 디스패처 교체함: {old} → {new}\n이유: {reasons}\n옮긴 요청: {ids}\n기존 세션은 끄지 않고 역할만 뗌":
        "🔁 Dispatcher replaced: {old} → {new}\nReason: {reasons}\nMoved requests: {ids}\n"
        "The old session was not killed; only its role was removed",
    "✅ 디스패처 정상으로 돌아옴: {name}": "✅ Dispatcher back to normal: {name}",
    "[stoner failover] 디스패처 역할이 {new} 로 넘어감 (이유: {reasons}). 옮긴 요청 {ids} 은 새 디스패처가 처리하므로 "
    "답하지 말 것. 새 요청도 받지 말 것.":
        "[stoner failover] The dispatcher role moved to {new} (reason: {reasons}). The moved requests {ids} are handled "
        "by the new dispatcher, so do not answer them. Take no new requests.",
    "다른 감시기가 실행 중 → 건너뜀": "another watchdog holds the lease → skipped",
    "채널 열기 실패 ({channel}): {err} → 알림 없이 판정만": "cannot open channel ({channel}): {err} → checking without alerts",
    "정상": "ok",
    "디스패처 {name}: {state}": "dispatcher {name}: {state}",
}
t = i18n.translator(_EN)

# 설정 키 → (기본값, 설명). stoner config 로 바꿈
SETTINGS = {
    "failover_alert_sec": (300.0, "사용자 채널 요청이 이만큼 처리 표시(ack·상태·답장) 없으면 디스패처 이상 (초)"),
    "failover_dialog_sec": (300.0, "디스패처 확인 창이 이만큼 열려 있으면 이상 (초)"),
    "failover_grace_sec": (0.0, "이상 알림 뒤 이만큼 그대로면 묻지 않고 새 디스패처로 교체 (초, 기본 0 = 알림의 버튼을 눌러야만 교체)"),
    "failover_dialog_replace_sec": (600.0, "디스패처 확인 창이 이만큼 열려 있으면 버튼 없이 새 디스패처로 교체 (초, 0 이면 끔)"),
    "failover_cooldown_sec": (1800.0, "교체한 뒤 다음 교체까지 최소 간격 (초)"),
    "failover_realert_sec": (3600.0, "같은 이상을 다시 알리는 간격 (초)"),
    "failover_deny_sec": (600.0, "디스패처 권한 확인 창이 이만큼 열려 있으면 자동 거부 (초, 0 이면 끔)"),
    "failover_ping_sec": (30.0, "교체 전에 옛 디스패처를 깨워 보고 응답을 기다리는 시간 (초, 0 이면 확인 없이 교체)"),
    "failover_sleep_gap_sec": (180.0, "감시기가 이만큼 못 돌았으면 맥이 자다 깬 것으로 보고 failover_alert_sec 동안 판정 안 함 (초, 0 이면 끔)"),
    "failover_close_sec": (600.0, "교체하고 이만큼 지난 뒤 쉬고 있는 옛 디스패처의 탭을 닫음 (초, 0 이면 안 닫음)"),
    "work_close_sec": (1800.0, "--to new 로 띄운 작업 세션이 일을 끝내고 이만큼 활동이 없으면 그 탭을 닫음 (초, 0 이면 안 닫음)"),
}
KIND = "failover"                  # watchdog 표의 사건 기록 (ref = 디스패처 세션, 없으면 "-")
TELL_TRIES = 8                     # 닫은 탭 알림을 채널로 보내다 실패하면 TELL_RETRY_SEC 부터 두 배씩 늘려 이만큼까지 (약 10시간)
TELL_RETRY_SEC = 300.0
CLOSED_TAB = "closed-tab"          # watchdog 표: 닫고 아직 안 알린 작업 세션 (ref = 세션, tried = 실어 보낸 정기 보고 요청 ID)
REOPENED_SEC = 300.0              # 닫고 이만큼 지나도 그 세션의 프로세스가 있으면 사용자가 다시 연 탭 (닫은 직후에는 끝나는 중일 수 있음)
LEASE_KEY = "failover_lease"       # "<토큰> <만료 시각>"
LEASE_SEC = 180.0
REPLACED_KEY = "failover_replaced_at"
LAST_KEY = "failover_last"         # 마지막 교체 기록 (JSON)
FAILED_KEY = "failover_failed_at"  # 마지막 띄우기 실패 시각 (RETRY_SEC 뒤 다시 시도)
CHECKED_KEY = "failover_checked_at"  # 감시기가 마지막으로 돈 시각 (/dispatcher 상태에 보임)
RESUMED_KEY = "failover_resumed_at"  # 감시기가 오래 못 돌다(맥 절전) 다시 돈 시각 → 그 뒤 alert_sec 동안 판정 안 함
HOLD_KEY = "failover_hold"         # 사용자가 [그대로 기다림] 을 누른 사건 ("<ref> <since>") → 그 사건은 자동 교체 안 함
# 알림 버튼 데이터 '<종류>:<사건 ref>'. Telegram callback_data 는 64바이트까지 (fr:<36자 ID> = 39).
# FORCE: 통신 확인에서 "움직이긴 함" 을 본 뒤 누르는 [그래도 교체] (확인을 다시 하지 않음)
REPLACE, WAIT, FORCE = "fr", "fw", "fx"
RETRY_SEC = 300.0
# 창이 아직 열려 있을 수 있는 기록. expired 는 버튼만 만료된 것 (listen 이 먼저 만료시켜도 창은 그대로 → 자동 거부·감시 대상)
OPEN_ASK = ("recorded", "queued", "forwarded", "sent", "expired")
WAIT_SLACK = 2.0  # 대기 기록(waittab.mark)과 창 기록(remote_ask)은 같은 hook 에서 거의 같은 시각
WAIT_LEAD = 15.0  # PermissionRequest 기록 없이 Notification 이 만든 창 기록은 대기(PermissionRequest 때 엶)보다 몇 초 늦음
# 위험 작업 확인 창은 채널에 버튼 없이 알리고 바로 state 'done' 이 됨 (remote.post) — 답이 없으면 창은 아직 열려 있음
OPEN_ASK_SQL = (f"(state IN ({','.join(repr(s) for s in OPEN_ASK)}) "
                "OR (state = 'done' AND danger IS NOT NULL AND answered_at IS NULL))")


def setting(conn: sqlite3.Connection, key: str) -> float:
    default = SETTINGS[key][0]
    raw = store.get_setting(conn, key, "")
    try:
        return max(0.0, float(raw)) if raw else default
    except ValueError:
        return default


# ---------- 리스 (감시기 하나만) ----------

def acquire(conn: sqlite3.Connection, token: str, now: float) -> bool:
    """리스를 잡음. 다른 토큰이 만료 전이면 False. BEGIN IMMEDIATE 로 읽기·쓰기를 한 번에 (두 감시기가 동시에 잡지 못하게)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        owner, _, until = store.get_setting(conn, LEASE_KEY, "").partition(" ")
        try:
            held = owner and owner != token and float(until) > now
        except ValueError:
            held = False
        if held:
            conn.rollback()
            return False
        store.set_setting(conn, LEASE_KEY, f"{token} {now + LEASE_SEC}")
        conn.commit()
        return True
    except BaseException:
        conn.rollback()
        raise


def release(conn: sqlite3.Connection, token: str) -> None:
    with conn:
        conn.execute("DELETE FROM setting WHERE key = ? AND value LIKE ?", (LEASE_KEY, f"{token} %"))


# ---------- 판정 ----------

@dataclass
class Diagnosis:
    sid: str | None
    name: str
    alive: bool
    reasons: list[str]
    stuck: list[str]        # 디스패처 몫인데 처리 표시가 없는 사용자 채널 요청 (오래된 순, 교체 때 옮김)
    spawned_at: float | None = None
    warning: str | None = None  # 새 디스패처를 띄울 때 경고 (원칙 파일 없음 등, replace 가 채움)
    idle: bool = False          # 이유가 '응답 없음' (살아 있고 확인 창도 아닌데 처리 표시 없음)
    dialog_since: float | None = None  # 이유가 hook 기록(remote_ask)으로 확인한 확인 창이면 그 창이 열린 시각 (화면 문구만이면 None)
    last_seen_at: float = 0.0
    launch_report: str | None = None

    @property
    def abnormal(self) -> bool:
        return bool(self.reasons)


def pending_external(conn: sqlite3.Connection, sid: str | None, now: float, *,
                     deliverable_only: bool = False) -> list[tuple[str, float]]:
    """디스패처(역할 주소 또는 그 세션 주소)로 온 사용자 채널 요청 중 ack·상태 변경·그 세션의 답장이 없는 것.
    전달됐는지는 보지 않음 (확인 창에 멈춘 동안 Stop hook 주입으로 '전달됨' 이 될 수 있음).
    감시는 현재 세션에 전달 가능한 요청만 집계하고, 역할 승계는 모든 미처리 요청을 유지."""
    from stoner import ingress
    agent = "COALESCE((SELECT agent FROM agent_session WHERE session_id = ?4), 'claude')"
    guard_filter = f"AND {mailbox.GUARD_DELIVERY_SQL.format(agent=agent)} " if deliverable_only else ""
    return conn.execute(
        "SELECT m.id, m.created_at FROM message m WHERE m.sender LIKE 'external:%' AND m.kind = 'handoff' "
        "AND m.state = 'submitted' AND (m.expires_at IS NULL OR m.expires_at > ?1) AND m.created_at > ?2 "
        "AND ((m.to_type = 'role' AND m.to_value = ?3) OR (m.to_type = 'session' AND m.to_value = ?4)) "
        f"{guard_filter}"
        "AND NOT EXISTS (SELECT 1 FROM delivery d WHERE d.message_id = m.id AND d.acked_at IS NOT NULL) "
        "AND NOT EXISTS (SELECT 1 FROM message r WHERE r.reply_to = m.id AND r.sender = ?4) "
        "ORDER BY m.created_at", (now, now - watchdog.WINDOW, ingress.ROLE, sid or "")).fetchall()


def open_dialog(conn: sqlite3.Connection, s: watchdog.Session, now: float) -> tuple[float, str, bool] | None:
    """(열린 시각, 무엇, 기록으로 확인했는지) 또는 None. hook 기록: 마지막 확인 창 기록 뒤 hook 활동이 없으면 아직 열려 있음
    (허용하면 도구가 돌아 PostToolUse 가, 거부하면 다음 동작이 기록됨). 기록이 없으면 cmux 화면 문구로.
    화면 경로의 '열린 시각' 은 마지막 활동 시각일 뿐 창이 뜬 시각이 아님 (오래 쉬다 처음 보인 창·문구 오탐·Esc 직후
    갱신 전 화면일 수 있음) → 버튼 없는 교체(dialog_replace_sec)의 근거로 쓰지 않음 (세 번째 값 False)."""
    from stoner import remote
    row = conn.execute(
        f"SELECT COALESCE(origin_at, created_at), tool_name, kind FROM remote_ask WHERE session_id = ? AND kind != 'question' "
        f"AND {OPEN_ASK_SQL} AND created_at > ? ORDER BY created_at DESC LIMIT 1",
        (s.session_id, now - watchdog.WINDOW)).fetchone()
    if row and s.last_seen_at <= row[0]:
        return row[0], row[1] or t("확인 창"), True
    # 창이 열린 동안에도 병렬 도구·백그라운드 작업의 PostToolUse 가 last_seen_at 을 올림 (12-10 디스패처가 gh api 창에 1.5시간
    # 멈췄는데 '응답 없음' 으로만 잡힘) → 이 창과 함께 연 대기(session_wait)가 안 풀렸으면 '확인 창' 으로 알림.
    # 단 그 대기는 PostToolUse 에만 풀려 터미널에서 허용한 뒤 도구가 오래 돌아도 열려 있음 → 버튼 없는 교체의 근거로 쓰지 않음
    if row and _wait_open(conn, s.session_id, row[0]):
        return row[0], row[1] or t("확인 창"), False
    surface = watchdog.locate_surface(s)
    scr = watchdog.screen(surface) if surface else None
    if remote.dialog_shown(scr):
        return s.last_seen_at, t("터미널 화면"), False
    return None


def _wait_open(conn: sqlite3.Connection, sid: str, since: float) -> bool:
    """그 창을 기록할 때 연 확인 창 대기(권한·질문)가 아직 안 풀림. 대기는 그 도구 실행·프롬프트·Stop·세션 끝에만 풀림.
    대기가 열린 시각이 창 기록과 가까울 때만 (정리 hook 이 빠져 남은 더 오래된 대기는 근거로 쓰지 않음 — 버튼 없는 교체의 근거라서)."""
    return conn.execute("SELECT 1 FROM session_wait WHERE session_id = ? AND cleared_at IS NULL "
                        "AND reason IN ('permission', 'question') AND since BETWEEN ? AND ?",
                        (sid, since - WAIT_LEAD, since + WAIT_SLACK)).fetchone() is not None


def mark_run(conn: sqlite3.Connection, now: float) -> None:
    """감시기 회차 시작: 돈 시각을 남김. 지난 회차와 sleep_gap_sec 넘게 벌어졌으면 맥이 자다 깬 것(또는 감시기가 꺼져 있었음)
    → 깬 시각을 남겨 그 뒤 alert_sec 동안은 판정하지 않음 (자는 동안은 디스패처도 못 움직였으므로 '응답 없음' 이 아님)."""
    gap = setting(conn, "failover_sleep_gap_sec")
    last = float(store.get_setting(conn, CHECKED_KEY, "0") or 0)
    with conn:
        if gap > 0 and last and now - last > gap:
            store.set_setting(conn, RESUMED_KEY, repr(now))
        store.set_setting(conn, CHECKED_KEY, repr(now))


def resumed_at(conn: sqlite3.Connection) -> float:
    return float(store.get_setting(conn, RESUMED_KEY, "0") or 0)


def diagnose(conn: sqlite3.Connection, now: float, live=None) -> Diagnosis | None:
    """None: 판정하지 않음 (계정이 막힘 — account 알림이 따로 감 / 띄운 디스패처가 아직 뜨는 중 / 맥이 방금 자다 깸)."""
    from stoner import account, ingress
    if 0 <= now - resumed_at(conn) < setting(conn, "failover_alert_sec"):
        return None
    role = ingress.get_role(conn)
    sid = role.session_id if role else None
    if account.tracks_session(conn, sid) and account.blocked(conn):
        return None
    if role and role.spawned_at and not store.session_exists(conn, sid):
        if now - role.spawned_at < ingress.SPAWN_GRACE or ingress.dispatcher_hook_review_waiting(conn, sid, now):
            return None
    s = watchdog.load_session(conn, sid) if sid else None
    alive = bool(s) and ingress.is_alive(conn, sid, live)
    pending = pending_external(conn, sid, now, deliverable_only=True)
    late = [c for _, c in pending if now - c >= setting(conn, "failover_alert_sec")]
    reasons, idle, dialog_since = [], False, None
    if s and alive and (d := open_dialog(conn, s, now)) and now - d[0] >= setting(conn, "failover_dialog_sec"):
        reasons.append(t("확인 창 대기 {ago}째 ({what})", ago=watchdog._ago(now - d[0]), what=d[1]))
        dialog_since = d[0] if d[2] else None  # 버튼 없는 교체는 기록으로 확인한 창만 (open_dialog)
    if late:
        if not role:
            reasons.append(t("디스패처 세션 없음"))
        elif not alive:
            reasons.append(t("디스패처 세션 종료됨 (프로세스 없음)"))
        elif not reasons:
            reasons.append(t("응답 없음 (마지막 활동 {ago} 전)", ago=watchdog._ago(now - s.last_seen_at)))
            idle = True
    name = s.name if s else (sid[:8] if sid else "-")
    return Diagnosis(sid, name, alive, reasons, [m for m, _ in pending], role.spawned_at if role else None,
                     idle=idle, last_seen_at=s.last_seen_at if s else 0.0, dialog_since=dialog_since)


def rewake(conn: sqlite3.Connection, d: Diagnosis) -> list[str]:
    """'응답 없음' 인 디스패처가 마지막 활동 때나 그 뒤에 '전달됨' 이 된 밀린 요청은 실제로 못 봤을 수 있음
    (턴 끝 hook 주입·async hook 출력 유실 등). 그 전달 기록을 지워 깨우기 대기자(hook-wait)가 다시 깨워 보내게 함.
    유예(grace) 안에 처리 표시가 생기면 교체하지 않음. 다시 보낸 요청 ID."""
    if not (d.idle and d.sid and d.stuck):
        return []
    marks = ",".join("?" * len(d.stuck))
    ids = [r[0] for r in conn.execute(
        f"SELECT message_id FROM delivery WHERE session_id = ? AND acked_at IS NULL AND delivered_at >= ? "
        f"AND message_id IN ({marks})", (d.sid, d.last_seen_at, *d.stuck))]
    if ids:  # 커밋은 부른 쪽 (check 의 with conn)
        conn.execute(f"DELETE FROM delivery WHERE session_id = ? AND message_id IN ({','.join('?' * len(ids))})",
                     (d.sid, *ids))
    return ids


# ---------- 알림·교체 ----------

def _ids(ids: list[str]) -> str:
    if not ids:
        return t("없음")
    shown = " ".join(f"#{m}" for m in ids[:5])
    return shown + (f" +{len(ids) - 5}" if len(ids) > 5 else "")


def _notify(conn, ch, d: Diagnosis | None, text: str, log, buttons: list | None = None) -> bool:
    """보내다 실패했으면 False (보낼 채널이 없는 것은 실패가 아님)."""
    from stoner import ingress
    log(text.splitlines()[0])
    return ch is None or ingress.notify(conn, ch, d.stuck[0] if d and d.stuck else None, text, log, buttons) is not False


def unusable(conn: sqlite3.Connection) -> str | None:
    """dispatcher_command 로 새 디스패처를 띄울 수 없는 이유 (버튼·명령·자동 교체 모두 막힘, 없으면 None)."""
    from stoner import ingress
    template, approved = ingress.dispatcher_template(conn)
    if not approved:
        return t("dispatcher_command 승인 필요 (터미널에서 stoner config approve dispatcher_command)")
    if not template:
        return t("dispatcher_command 미설정")
    return None


def responded(d: Diagnosis, pinged: float | None) -> bool:
    """깨워 본(ping) 뒤 그 디스패처에 hook 활동이 있었음 = 통신이 됨 (밀린 요청은 아직 그대로일 수 있음).
    자동 교체는 미루고(blocker), [교체] 버튼은 한 번 더 물음(answer_button). 활동 시각은 그 세션의 hook 만 바꿈 —
    깨우는 쪽은 안 바꿈. 확인 창에 멈췄거나 죽은 세션은 해당 없음."""
    return bool(d.idle and pinged and d.last_seen_at > pinged)


def blocker(conn: sqlite3.Connection, d: Diagnosis, now: float, pinged: float | None = None) -> str | None:
    """지금 자동 교체를 미루는 이유 (없으면 None). 사용자가 누른 교체(버튼·/dispatcher new)는 이걸 보지 않음."""
    if responded(d, pinged):
        return t("깨운 뒤 다시 움직임 (마지막 활동 {ago} 전)", ago=watchdog._ago(now - d.last_seen_at))
    last = float(store.get_setting(conn, REPLACED_KEY, "0") or 0)
    cooldown = setting(conn, "failover_cooldown_sec")
    if last and now - last < cooldown:
        return t("{ago} 전에 교체함 (다음 교체는 {left} 뒤부터)", ago=watchdog._ago(now - last),
                 left=watchdog._ago(cooldown - (now - last)))
    failed = float(store.get_setting(conn, FAILED_KEY, "0") or 0)
    if failed and now - failed < RETRY_SEC:
        return t("띄우기 실패 뒤 {left} 뒤 다시 시도", left=watchdog._ago(RETRY_SEC - (now - failed)))
    if d.spawned_at and now - d.spawned_at < setting(conn, "failover_grace_sec") and not d.alive:
        return t("새 디스패처를 띄우는 중")  # listen 이 막 띄운 세션 → 겹쳐 띄우지 않음
    from stoner import lease_failover
    if d.sid and not d.alive and lease_failover.restoring(conn, d.sid, now):
        return t("herdr 가 다시 켜지며 되살아나기를 기다림")  # 겹쳐 띄우면 디스패처가 둘이 됨
    return None


def replace(conn: sqlite3.Connection, d: Diagnosis, now: float, root: str, profile: "LaunchProfile | None" = None) -> str:
    """새 디스패처를 띄우고 역할·밀린 요청을 넘김. 새 세션 ID. 띄우기 실패면 OSError, 역할이 그새 바뀌었으면 ValueError.
    한 트랜잭션(BEGIN IMMEDIATE) 안에서 역할을 다시 확인한 뒤 띄움 → listen 이나 다른 감시기와 겹쳐 둘을 띄우지 않음.
    이미 트랜잭션 안이면(listen 이 받은 /dispatcher new) 그 트랜잭션을 씀 (커밋은 부른 쪽)."""
    from stoner import ingress, launchcheck
    template, _ = ingress.dispatcher_template(conn)
    template, instead = ingress.usable_launcher(template)  # 쓰기를 시작하기 전에 (기다리는 동안 DB 를 잠그지 않음)
    new = str(uuid.uuid4())
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN IMMEDIATE")
    try:
        role = ingress.get_role(conn)
        if (role.session_id if role else None) != d.sid:
            raise ValueError("role changed")
        cwd, prompt, d.warning = ingress.dispatcher_start(conn, root)  # 고정 폴더·원칙 파일 (listen 이 띄울 때와 같음)
        profile = profile or ingress.dispatcher_launch_profile(conn, d.sid)
        d.launch_report = ingress.spawn_dispatcher(conn, template, new, cwd, prompt, now, profile, d.stuck)
        if instead:
            launchcheck.record(conn, new, instead, now)
            d.launch_report += "\n" + ingress.t("↪️ dispatcher 를 {tool} 로 대신 띄움: {why}", tool=ingress.FALLBACK["herdr"], why=instead)
        if d.sid:
            launchcheck.withdraw(d.sid)  # 아직 시작하지 않은 옛 탭이 뒤늦게 시작하지 못하게
        conn.execute("INSERT OR REPLACE INTO spawned_session (session_id, spawned_at) VALUES (?, ?)", (new, now))
        # 살아 있는 옛 세션: 사용자 요청만 옮기고(아래) 옛 세션이 넘긴 일의 답장은 그대로 둠
        ingress.assign(conn, new, now, spawned=True, old_live=d.alive)
        if d.stuck:  # 이미 전달됐지만 처리 안 된 요청도 새 디스패처로 (전달 기록은 세션별이라 새 세션에 다시 전달됨)
            conn.execute(f"UPDATE message SET to_type = 'session', to_value = ? WHERE id IN ({','.join('?' * len(d.stuck))})",
                         (new, *d.stuck))
        reasons = "; ".join(d.reasons)
        if d.sid:  # 깨우지 않는 알림 (역할을 뗀 세션은 깨울 대상이 아님). 돌아오면 다음 hook 에서 받음
            mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=d.sid, now=now,
                         body=t("[stoner failover] 디스패처 역할이 {new} 로 넘어감 (이유: {reasons}). 옮긴 요청 {ids} 은 "
                                "새 디스패처가 처리하므로 답하지 말 것. 새 요청도 받지 말 것.",
                                new=new, reasons=reasons, ids=_ids(d.stuck)))
        store.set_setting(conn, REPLACED_KEY, repr(now))
        store.set_setting(conn, LAST_KEY, json.dumps({"at": now, "old": d.sid, "new": new, "reasons": d.reasons,
                                                       "moved": d.stuck}, ensure_ascii=False))
        conn.execute("DELETE FROM watchdog WHERE kind = ?", (KIND,))
        if own:
            conn.commit()
    except BaseException:
        if own:
            conn.rollback()
        raise
    return new


AUTO_DENY_ROWS = 10


def auto_deny(conn: sqlite3.Connection, ch, now: float, log=None) -> bool:
    """디스패처의 권한 확인 창이 deny_sec 넘게 열려 있으면 거부(Esc, 새 단축키 줄 카드는 ctrl+x d 후 창이 사라졌는지 확인).
    기록한 그 창이 화면에 떠 있고 그 뒤 활동이 없을 때만 (remote._deny_on_screen). 거부하면 채널과 디스패처에 알림. 했으면 True."""
    from stoner import ingress, remote
    deny_sec = setting(conn, "failover_deny_sec")
    role = ingress.get_role(conn)
    if deny_sec <= 0 or not role:
        return False
    rows = remote._rows(conn, f"session_id = ? AND kind = 'permission' AND {OPEN_ASK_SQL} "
                              "AND answer IS NOT 'n' "  # 가릴 수 없는 창을 거부한 요청 (아래에서 답한 때를 비움). 다시 고르면 짝의 창에 또 씀
                              "AND mode IS NOT ? AND created_at <= ? AND created_at > ? ORDER BY created_at DESC",
                        (role.session_id, remote.CODEX_WORKER, now - deny_sec, now - watchdog.WINDOW))
    # 함께 부른 도구의 창은 앞 창에 답해야 뜸 → 요청한 때가 아니라 이 세션의 마지막 요청·답·끝남부터 셈 (방금 뜬 창을 거부하지 않게)
    latest = conn.execute("SELECT MAX(MAX(COALESCE(origin_at, created_at), COALESCE(answered_at, 0), COALESCE(closed_at, 0))) "
                          "FROM remote_ask WHERE session_id = ?", (role.session_id,)).fetchone()[0]
    if latest and latest > now - deny_sec:
        return False
    # 함께 부른 도구는 창이 하나씩 떠서 마지막 요청의 창이 아닐 수 있음 → 화면과 맞는 것. 어느 요청의 창인지 가릴 수 없어도
    # (같은 파일을 고치는 둘) 맞는 것이 있으면 거부함: 안 그러면 디스패처가 계속 멈춤
    for shared, row in [(shared, row) for shared in (False, True) for row in rows[:AUTO_DENY_ROWS]]:
        if not remote._deny_on_screen(conn, row, shared):
            continue
        what = f"{row.get('tool_name') or ''} {next(iter((row.get('summary') or '').splitlines()), '')[:80]}".strip()
        ago = watchdog._ago(now - row["created_at"])
        with conn:
            conn.execute("UPDATE remote_ask SET state = 'done', answered_at = ?, answer = 'n' WHERE token = ? "
                         "AND NOT (state = 'done' AND answered_at IS NOT NULL)",
                         # 가릴 수 없으면 답한 때를 비움: 이 요청의 창이 남아 있을 수 있어 _rivals 가 계속 셈
                         (None if shared else now, row["token"]))
            remote._ledger(conn, now, row["token"])
            ingress.tell(conn, role.session_id, t("[stoner failover] 확인 창이 {ago} 동안 열려 있어 자동 거부함 ({what}). "
                                                  "확인이 필요한 일은 직접 하지 말고 채널로 사용자 확인을 받은 뒤 작업 세션에 "
                                                  "넘길 것.", ago=ago, what=what), now)
        _notify(conn, ch, None, t("🚫 디스패처 확인 창을 {ago} 동안 아무도 안 눌러 자동 거부함: {what}", ago=ago, what=what),
                log or _log)
        return True
    return False


def close_old(conn: sqlite3.Connection, ch, now: float, live=None, log=None) -> list[str]:
    """역할이 없는 옛 디스패처 가운데 쉬고 있는 세션의 터미널 탭(cmux 탭·herdr pane)을 닫음. 닫은 세션 ID.
    stoner 가 디스패처로 띄운 기록(spawned_session)이 있는 세션만 — 사용자가 직접 연 세션은 건드리지 않음.
    지금 디스패처가 살아 있고 이상 사건이 없고 역할을 맡은 지 close_sec 이 지난 뒤부터 (그 전에는 /dispatcher back 으로
    되돌릴 수 있게 둠). 옛 세션이 close_sec 넘게 쉬었고, 프로세스 목록으로 확인한 그 세션의 터미널 화면에 작업 중·확인 창
    표시가 없을 때만. 닫기 전에 그 세션이 아직 못 받은 메시지를 지금 디스패처로 옮김. 조건이 안 맞으면 두고 다음 회차에 다시 봄.
    한 번 닫은 세션(closed_at)은 다시 닫지 않음 — 사용자가 claude --resume 으로 다시 열었으면 사용자 탭."""
    from stoner import agents, ingress, remote, tabs
    wait = setting(conn, "failover_close_sec")
    role = ingress.get_role(conn)
    if wait <= 0 or not role or now - role.assigned_at < wait \
            or conn.execute("SELECT 1 FROM watchdog WHERE kind = ?", (KIND,)).fetchone():
        return []
    live = agents.live_sessions() if live is None else live
    if role.session_id not in store.live_ids(conn, live):
        return []
    idle_sec = max(wait, watchdog.setting(conn, "watchdog_busy_sec"))
    closed = []
    for (sid,) in conn.execute("SELECT session_id FROM spawned_session WHERE closed_at IS NULL ORDER BY spawned_at").fetchall():
        # 띄운 기록·지금 디스패처 아님·프로세스·쉬는 화면 확인, 못 받은 메시지 옮기기, 닫은 기록은 tabs.close (stoner close 와 같은 판정)
        if tabs.close(conn, sid, now, live, idle_sec, automatic=True)[0]:
            closed.append(sid)
    if closed:
        _notify(conn, ch, None, t("🧹 쉬고 있는 옛 디스패처 탭 닫음") + "\n" + "\n".join(
            f"· {remote._name(conn, sid)} — " + t("다시 열기: {cmd}", cmd=tabs.reopen(conn, sid)) for sid in closed), log or _log)
    return closed


def close_done(conn: sqlite3.Connection, ch, now: float, live=None, log=None) -> list[str]:
    """--to new 로 띄운 작업 세션 가운데 일을 끝내고 work_close_sec 넘게 쉬는 세션의 탭을 닫음 (tabs.close_done). 닫은 세션 ID.
    처음 한 번은 spawned_work 가 없던 버전에서 띄운 세션 기록을 채워 넣음 (tabs.backfill_work).
    닫은 세션은 dispatcher 정기 보고 요청에 실림 (autonomy.remind). 정기 보고를 받을 dispatcher 가 없으면 채널로 바로 알림."""
    from stoner import agents, autonomy, ingress, tabs
    tabs.check_due_pr(conn, now)
    wait = setting(conn, "work_close_sec")
    closed = []
    if wait > 0:
        tabs.backfill_work(conn, now)
        closed = tabs.close_done(conn, now, wait, live)
    log = log or _log
    if closed:
        for sid in closed:
            log(f"worker-close {sid}")
        with conn:
            conn.executemany("INSERT OR REPLACE INTO watchdog (kind, ref, since) VALUES (?, ?, ?)",
                             [(CLOSED_TAB, sid, now) for sid in closed])
    untold = untold_tabs(conn, now)
    if untold:
        live = agents.live_sessions() if live is None else live
        untold = _drop_reopened(conn, untold, now, live)
    if untold:
        reporter = autonomy.reporting_dispatcher(conn)
        if not reporter or not ingress.is_alive(conn, reporter, live):
            _tell_closed(conn, ch, untold, now, log)
    return closed


def _tell_closed(conn: sqlite3.Connection, ch, untold: list[str], now: float, log) -> None:
    """닫은 탭을 채널로 알리고 기록을 지움. 실패하면 기록을 남기고 간격을 늘려 다시 보냄. TELL_TRIES 번 실패하면 채널로는 그만 보냄
    (기록은 남아 정기 보고를 받는 dispatcher 가 생기면 거기에 실림)."""
    tried = {sid: (n, at) for sid, n, at in conn.execute("SELECT ref, attempts, attempt_at FROM watchdog WHERE kind = ?", (CLOSED_TAB,))}
    due = [sid for sid in untold if (n := tried[sid][0]) < TELL_TRIES
           and (not n or now - tried[sid][1] >= TELL_RETRY_SEC * 2 ** (n - 1))]
    if not due:
        return
    sent = _notify(conn, ch, None, t("🧹 끝난 작업 세션 탭 닫음") + "\n" + tab_lines(conn, due), log)
    with conn:
        if sent:
            conn.executemany("DELETE FROM watchdog WHERE kind = ? AND ref = ?", [(CLOSED_TAB, sid) for sid in due])
        else:
            conn.executemany("UPDATE watchdog SET attempts = attempts + 1, attempt_at = ? WHERE kind = ? AND ref = ?",
                             [(now, CLOSED_TAB, sid) for sid in due])


def _drop_reopened(conn: sqlite3.Connection, untold: list[str], now: float, live) -> list[str]:
    """사용자가 다시 연 세션은 닫은 탭으로 알리지 않음. 남은 세션.
    Codex 는 탭을 닫아도 공용 데몬이 대화를 열고 있을 수 있어, 그 대화를 보여 주는 탭이 확인될 때만 다시 연 것으로 봄."""
    from stoner import codextab
    running = store.live_ids(conn, live)
    reopened = [sid for (sid,) in conn.execute("SELECT ref FROM watchdog WHERE kind = ? AND since <= ?",
                                               (CLOSED_TAB, now - REOPENED_SEC)) if sid in running and sid in untold]
    if reopened:
        codex = {sid for (sid,) in conn.execute("SELECT session_id FROM agent_session WHERE agent = 'codex'")}
        looks = codextab.Looks()
        reopened = [sid for sid in reopened if sid not in codex or codextab.look(conn, sid, looks).state == codextab.OPEN]
    if reopened:
        with conn:
            conn.executemany("DELETE FROM watchdog WHERE kind = ? AND ref = ?", [(CLOSED_TAB, sid) for sid in reopened])
    return [sid for sid in untold if sid not in reopened]


def untold_tabs(conn: sqlite3.Connection, now: float) -> list[str]:
    """닫았지만 아직 알리지 않은 작업 세션. 정기 보고 요청(tried)에 실었어도 dispatcher 가 못 받고 만료됐으면 다시 포함."""
    return [sid for (sid,) in conn.execute(
        "SELECT ref FROM watchdog w WHERE kind = ? AND (tried IS NULL OR EXISTS (SELECT 1 FROM message m WHERE m.id = w.tried "
        "AND m.expires_at <= ? AND NOT EXISTS (SELECT 1 FROM delivery d WHERE d.message_id = m.id))) ORDER BY since, ref",
        (CLOSED_TAB, now))]


def tab_lines(conn: sqlite3.Connection, sids: list[str]) -> str:
    from stoner import remote, tabs
    return "\n".join(f"· {remote._name(conn, sid)} — " + t("다시 열기: {cmd}", cmd=tabs.reopen(conn, sid)) for sid in sids)


# ---------- 알림 버튼 (누름은 listen 이 처리 — LLM 안 거침) ----------

def _incident(ref: str, since: float) -> str:
    return f"{ref} {since!r}"


def _replaced(d: Diagnosis, old: str, new: str) -> str:
    text = t("🔁 디스패처 교체함: {old} → {new}\n이유: {reasons}\n옮긴 요청: {ids}\n기존 세션은 끄지 않고 역할만 뗌",
             old=old, new=new[:8], reasons="; ".join(d.reasons), ids=_ids(d.stuck))
    if d.launch_report:  # 기동 요청한 엔진·모델 (replace 가 채움)
        text += f"\n{d.launch_report}"
    return f"{text}\n⚠️ {d.warning}" if d.warning else text


def is_button(data: str) -> bool:
    return data.partition(":")[0] in (REPLACE, WAIT, FORCE)


def alert_buttons(ref: str) -> list[list[tuple[str, str]]]:
    """이상 알림에 달 버튼 줄. ref: 그 알림의 디스패처 세션 ID (없으면 "-")."""
    return [[(t("🔁 새 디스패처로 교체"), f"{REPLACE}:{ref}"), (t("⏳ 그대로 기다림"), f"{WAIT}:{ref}")]]


def answer_button(conn: sqlite3.Connection, data: str, now: float) -> tuple[str, str | None, str | None, list]:
    """알림 버튼 누름 → (누른 사람에게 보일 짧은 글, 버튼 글을 바꿀 본문 또는 None — None 이면 버튼이 남음,
    대화에 새로 보낼 글 또는 None, 그 글에 달 버튼).
    그 알림의 디스패처가 지금도 역할을 맡고 있고 지금도 이상일 때만 따름 (지난 알림의 버튼으로 멀쩡한 디스패처를 바꾸지 않게).
    교체 전 통신 확인: 알림 때 깨워 본 뒤 다시 움직였거나 깨운 지 ping_sec 이 안 됐으면 바로 바꾸지 않고 그 사실과
    [그래도 교체] 버튼을 보냄 — 통신은 되는데 일을 못 하는 디스패처도 있으므로 판단은 사용자가 함 (막지는 않음).
    누른 사람이 허용 사용자인지·stoner 가 올린 버튼인지는 ingress.route 가 먼저 판정함. 쿨다운은 보지 않음 (/dispatcher new 와 같음)."""
    from stoner import ingress
    kind, _, ref = data.partition(":")
    role = ingress.get_role(conn)
    gone = t("이미 다른 디스패처로 바뀜")
    if ref != (role.session_id if role else "-"):
        return gone, gone, None, []
    d = diagnose(conn, now)
    if d is None or not d.abnormal:
        left = setting(conn, "failover_alert_sec") - (now - resumed_at(conn))
        text = t("맥이 방금 자다 깨서 {min}분 뒤부터 다시 판정함 → 교체 안 함 (그래도 바꾸려면 /dispatcher new)",
                 min=int(left // 60) + 1) if d is None and 0 < left <= setting(conn, "failover_alert_sec") \
            else t("지금은 디스패처 이상으로 보지 않음 → 교체 안 함 (그래도 바꾸려면 /dispatcher new)")
        return text, text, None, []
    ids = _ids(d.stuck)
    if kind == WAIT:
        row = conn.execute("SELECT since FROM watchdog WHERE kind = ? AND ref = ?", (KIND, ref)).fetchone()
        if row:  # 자동 교체(grace_sec)를 켠 경우에도 이 사건은 교체하지 않음
            store.set_setting(conn, HOLD_KEY, _incident(ref, row[0]))
        return t("그대로 둠"), t("⏳ 디스패처 그대로 둠: {name}\n이유: {reasons}\n밀린 요청: {ids}\n"
                              "교체 안 함. 계속 이상이면 다시 알림 — 바꾸려면 /dispatcher new",
                              name=d.name, reasons="; ".join(d.reasons), ids=ids), None, []
    if why := unusable(conn):
        return t("교체 못 함: {why}", why=why), None, None, []
    wait = setting(conn, "failover_ping_sec")
    row = conn.execute("SELECT attempt_at FROM watchdog WHERE kind = ? AND ref = ?", (KIND, ref)).fetchone()
    pinged = row[0] if row else None
    if kind == REPLACE and wait > 0 and d.idle and pinged:
        sign = t("깨운 뒤 다시 움직임 (마지막 활동 {ago} 전)", ago=watchdog._ago(now - d.last_seen_at)) if responded(d, pinged) \
            else t("{ago} 전에 깨워 봄 — 곧 응답할 수 있음", ago=watchdog._ago(now - pinged)) if now - pinged < wait else None
        if sign:
            return (t("아래 글에서 한 번 더 확인"), None,
                    t("🔎 디스패처 {name}: {sign}\n밀린 요청: {ids}\n그래도 새 디스패처로 바꾸려면 아래 버튼 (또는 /dispatcher new)",
                      name=d.name, sign=sign, ids=ids),
                    [[(t("🔁 그래도 교체"), f"{FORCE}:{ref}"), (t("⏳ 그대로 기다림"), f"{WAIT}:{ref}")]])
    old = d.name
    try:
        new = replace(conn, d, now, store.work_root())
    except ValueError:  # 판정한 뒤 역할이 바뀜 (자동 교체·다른 누름과 겹침)
        return gone, gone, None, []
    except OSError as e:
        text = t("새 디스패처 띄우기 실패: {err}", err=e)
        if ingress.dispatcher_launch_profile(conn, d.sid).engine == "codex":  # listen 의 기동 실패 알림과 같은 안내
            text += "\n" + ingress.t("Claude 디스패처로 띄우기: /dispatcher new claude")
        return text, None, None, []
    return t("교체함: {new}", new=new[:8]), _replaced(d, old, new) + "\n" + t("되돌리기: /dispatcher back"), None, []


# ---------- 채널 고정 명령 (/dispatcher, listen 이 처리 — LLM 안 거침) ----------

def command(conn: sqlite3.Connection, rest: str, now: float) -> str:
    args = rest.split()
    arg = args[0].lower() if args else ""
    if arg in ("", "status"):
        return status_text(conn, now)
    if arg in ("new", "promote") and len(args) <= 3:
        from stoner import ingress
        try:
            profile = ingress.LaunchProfile(*args[1:]) if len(args) > 1 else None
        except ValueError as e:
            return str(e)
        return promote(conn, now, profile)
    if arg in ("back", "revert", "undo"):
        return revert(conn, now)
    return t("사용법: /dispatcher (상태) · /dispatcher new (새 디스패처로 교체) · /dispatcher back (직전 디스패처로 되돌림)")


def status_text(conn: sqlite3.Connection, now: float) -> str:
    from stoner import ingress
    role = ingress.get_role(conn)
    d = diagnose(conn, now)
    hook_review = role and ingress.dispatcher_hook_review_waiting(conn, role.session_id, now)
    lines = []
    if role:
        s = watchdog.load_session(conn, role.session_id)
        alive = ingress.is_alive(conn, role.session_id)
        state = "Hooks need review" if hook_review else t("살아 있음") if alive else t("종료됨")
        lines.append(t("디스패처: {name} ({state})", name=s.name if s else role.session_id[:8], state=state))
    else:
        lines.append(t("디스패처 세션 없음"))
    if not hook_review:
        lines.append(t("판정: {verdict}", verdict="; ".join(d.reasons) if d and d.abnormal else t("정상")))
    pending = pending_external(conn, role.session_id if role else None, now, deliverable_only=True)
    if pending:
        lines.append(t("확인 안 된 요청: {ids}", ids=_ids([m for m, _ in pending])))
    try:
        last = json.loads(store.get_setting(conn, LAST_KEY, "") or "{}")
    except ValueError:
        last = {}
    if last.get("new"):
        lines.append(t("마지막 교체: {ago} 전 {old} → {new} ({why})", ago=watchdog._ago(now - last.get("at", now)),
                       old=(last.get("old") or "-")[:8], new=last["new"][:8], why="; ".join(last.get("reasons") or [])))
    checked = float(store.get_setting(conn, CHECKED_KEY, "0") or 0)
    lines.append(t("감시기: 마지막 실행 {ago} 전", ago=watchdog._ago(now - checked)) if checked
                 else t("감시기: 실행 기록 없음 (등록: stoner install-watchdog)"))
    lines.append(t("사용법: /dispatcher (상태) · /dispatcher new (새 디스패처로 교체) · /dispatcher back (직전 디스패처로 되돌림)"))
    return "\n".join(lines)


def promote(conn: sqlite3.Connection, now: float, profile: "LaunchProfile | None" = None) -> str:
    """사용자가 직접 교체 (쿨다운 무시, 명령 승인은 그대로 확인)."""
    from stoner import ingress
    role = ingress.get_role(conn)
    sid = role.session_id if role else None
    if role and role.spawned_at and now - role.spawned_at < ingress.SPAWN_GRACE and not store.session_exists(conn, sid):
        return t("새 디스패처를 이미 띄우는 중: {sid}", sid=sid[:8])
    if why := unusable(conn):
        return t("교체 못 함: {why}", why=why)
    s = watchdog.load_session(conn, sid) if sid else None
    d = Diagnosis(sid, s.name if s else (sid[:8] if sid else "-"), bool(s) and ingress.is_alive(conn, sid),
                  [t("사용자 요청 (/dispatcher new)")], [m for m, _ in pending_external(conn, sid, now)],
                  role.spawned_at if role else None)
    try:
        new = replace(conn, d, now, store.work_root(), profile)
    except (OSError, ValueError) as e:
        return t("새 디스패처 띄우기 실패: {err}", err=e)
    text = t("🔁 새 디스패처 띄움: {new} (이전 {old}, 옮긴 요청 {ids}). 되돌리기: /dispatcher back",
             new=new[:8], old=d.name, ids=_ids(d.stuck))
    text += f"\n{d.launch_report}"
    return f"{text}\n⚠️ {d.warning}" if d.warning else text


def revert(conn: sqlite3.Connection, now: float) -> str:
    """마지막 교체를 되돌림: 직전 디스패처가 살아 있으면 역할과 확인 안 된 요청을 돌려줌. 지금 세션은 끄지 않음."""
    from stoner import ingress
    try:
        last = json.loads(store.get_setting(conn, LAST_KEY, "") or "{}")
    except ValueError:
        last = {}
    old = last.get("old")
    if not old:
        return t("되돌릴 교체 기록 없음")
    role = ingress.get_role(conn)
    cur = role.session_id if role else None
    if cur == old:
        return t("이미 {sid} 가 디스패처", sid=old[:8])
    if not ingress.is_alive(conn, old):
        return t("직전 디스패처 {sid} 가 살아 있지 않음 → /dispatcher new", sid=old[:8])
    moved = [m for m, _ in pending_external(conn, cur, now)]
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN IMMEDIATE")
    try:
        ingress.assign(conn, old, now, old_live=True)
        if moved:
            conn.execute(f"UPDATE message SET to_type = 'session', to_value = ? WHERE id IN ({','.join('?' * len(moved))})",
                         (old, *moved))
        if cur:
            mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=cur, now=now,
                         body=t("[stoner failover] 사용자가 디스패처를 {old} 로 되돌림. 옮긴 요청 {ids} 은 답하지 말 것. "
                                "새 요청도 받지 말 것.", old=old, ids=_ids(moved)))
        ingress.tell(conn, old, t("[stoner failover] 디스패처 역할이 다시 너에게 돌아옴. stoner inbox 로 대기 요청을 확인할 것."),
                     now)
        store.set_setting(conn, LAST_KEY, json.dumps({"at": now, "old": cur, "new": old, "reasons": [t("되돌림")],
                                                       "moved": moved}, ensure_ascii=False))
        conn.execute("DELETE FROM watchdog WHERE kind = ?", (KIND,))
        if own:
            conn.commit()
    except BaseException:
        if own:
            conn.rollback()
        raise
    return t("↩️ 디스패처를 {old} 로 되돌림 (옮긴 요청 {ids}). {new} 는 끄지 않고 역할만 뗌",
             old=old[:8], ids=_ids(moved), new=(cur or "-")[:8])


def _log(msg: str) -> None:
    from stoner import ingress
    ingress._log(msg)


def check(conn: sqlite3.Connection, ch, now: float, live=None, log=_log, root: str | None = None) -> str:
    """한 회차. 한 일: ok | skip | alert | wait | replaced | failed."""
    from stoner import ingress

    role = ingress.get_role(conn)
    if role and role.spawned_at and not store.session_exists(conn, role.session_id):
        template, approved = ingress.dispatcher_template(conn)
        from stoner import launchcheck
        if approved and (template == ingress.DISPATCHER_TEMPLATES["cmux"] or launchcheck.reason(conn, role.session_id)):
            pending = pending_external(conn, role.session_id, now, deliverable_only=True)
            if ingress.check_dispatcher_hook_review(conn, role, now, ch, pending[0][0] if pending else None, log):
                return "wait"
    d = diagnose(conn, now, live)
    if d is None:
        return "skip"
    ref = d.sid or "-"
    rows = conn.execute("SELECT ref, since, attempts, alerted_at, tried, attempt_at FROM watchdog WHERE kind = ?",
                        (KIND,)).fetchall()
    if not d.abnormal:
        if rows:
            with conn:
                conn.execute("DELETE FROM watchdog WHERE kind = ?", (KIND,))
            if any(r[3] for r in rows):
                _notify(conn, ch, None, t("✅ 디스패처 정상으로 돌아옴: {name}", name=d.name), log)
        return "ok"
    row = next((r for r in rows if r[0] == ref), None)
    woken = []
    with conn:  # 다른 디스패처의 지난 사건은 닫음 (새 사건으로 다시 알림)
        conn.execute("DELETE FROM watchdog WHERE kind = ? AND ref != ?", (KIND, ref))
        if row is None:
            conn.execute("INSERT INTO watchdog (kind, ref, since, attempts) VALUES (?, ?, ?, 0)", (KIND, ref, now))
            row = (ref, now, 0, None, None, None)
            woken = rewake(conn, d)  # 사건 첫 회차에 한 번: 못 본 요청이면 다시 깨워 보고 유예 동안 기다림
    _, since, alerts, alerted_at, told, pinged = row
    grace = setting(conn, "failover_grace_sec")
    held = store.get_setting(conn, HOLD_KEY, "") == _incident(ref, since)
    # 자동 교체: grace_sec 를 켰고 사용자가 이 사건에 [그대로 기다림] 을 누르지 않았을 때만. 기본은 버튼을 눌러야 교체
    # 확인 창 멈춤은 dialog_replace_sec 가 지나면 grace_sec 와 상관없이 교체 (그 창을 답할 사람이 없으면 모든 요청이 밀림)
    dialog_wait = setting(conn, "failover_dialog_replace_sec")
    dialog_auto = bool(d.dialog_since is not None and dialog_wait > 0 and not held)
    dialog_left = dialog_wait - (now - max(d.dialog_since or now, resumed_at(conn)))
    auto = (grace > 0 or dialog_auto) and not held
    cannot = unusable(conn)
    why = cannot or (blocker(conn, d, now, pinged) if auto else None)
    reasons = "; ".join(d.reasons)
    failed = False
    waited = now - max(since, resumed_at(conn))  # 맥이 자던 시간은 유예로 세지 않음
    due = (grace > 0 and waited >= grace) or (dialog_auto and dialog_left <= 0)
    if auto and due and why is None:
        old = d.name
        try:
            new = replace(conn, d, now, root or store.work_root())
        except ValueError:
            return "skip"  # 역할이 그새 바뀜 → 다음 회차에 다시 판정
        except OSError as e:
            why, failed = t("새 디스패처 띄우기 실패: {err}", err=e), True
            with conn:
                store.set_setting(conn, FAILED_KEY, repr(now))
        else:
            _notify(conn, ch, d, _replaced(d, old, new), log)
            return "replaced"
    # 같은 사건은 realert_sec 마다. 띄우기가 (새 이유로) 실패하면 바로 알림
    if alerted_at and now - alerted_at < setting(conn, "failover_realert_sec") and not (failed and why != told):
        return "wait"
    if cannot:
        nxt = t("교체 못 함: {why}", why=cannot)
    elif why:
        nxt = t("자동 교체 안 함: {why}", why=why)
    elif dialog_auto and (grace <= 0 or dialog_left <= grace - waited):
        nxt = t("확인 창이 {min}분 뒤에도 그대로면 새 디스패처로 교체", min=max(1, int(dialog_left // 60)))
    elif auto:
        nxt = t("{min}분 뒤에도 그대로면 새 디스패처로 교체", min=max(1, int((grace - waited) // 60)))
    else:
        nxt = t("자동 교체 안 함 — 버튼을 누르거나 /dispatcher new 를 보내야 교체")
    if woken:
        nxt = t("못 본 채 쉬는 요청을 다시 깨워 보냄: {ids}", ids=_ids(woken)) + "\n" + nxt
    if d.idle and d.sid and setting(conn, "failover_ping_sec") > 0:
        # 교체 전 통신 확인: 알릴 때마다 고정 문구로 깨워 봄. 그 뒤 hook 활동이 생기면 교체하지 않음 (responded)
        if ingress.nudge(conn, d.sid, max(1, len(d.stuck))) in ("cmux", "cmux-input", "herdr"):
            pinged = now
            nxt = t("디스패처를 깨워 봄 — 다시 움직이면 [교체] 를 눌러도 한 번 더 물음") + "\n" + nxt
        elif woken:  # 재촉할 수단은 없어도 못 본 요청을 다시 보냈으면 깨운 것
            pinged = now
    if alerted_at:
        text = t("⚠️ 디스패처 이상 계속 ({ago}째): {name}\n이유: {reasons}\n밀린 요청: {ids}\n{next}",
                 ago=watchdog._ago(now - since), name=d.name, reasons=reasons, ids=_ids(d.stuck), next=nxt)
    else:
        text = t("⚠️ 디스패처 이상: {name}\n이유: {reasons}\n밀린 요청: {ids}\n{next}",
                 name=d.name, reasons=reasons, ids=_ids(d.stuck), next=nxt)
    with conn:
        conn.execute("UPDATE watchdog SET alerted_at = ?, attempts = ?, tried = ?, attempt_at = ? WHERE kind = ? AND ref = ?",
                     (now, alerts + 1, why, pinged, KIND, ref))
    _notify(conn, ch, d, text, log, None if cannot else alert_buttons(ref))
    return "failed" if failed else "alert"


def run(channel: str, dry_run: bool = False, log=_log) -> int:
    """stoner watchdog: 한 회차 (launchd 가 1분마다). dry_run 이면 판정만 보여 줌."""
    conn = store.connect()
    now = time.time()
    if dry_run:
        d = diagnose(conn, now)
        state = "skip" if d is None else "; ".join(d.reasons) if d.abnormal else t("정상")
        print(t("디스패처 {name}: {state}", name=d.name if d else "-", state=state))
        if d and d.stuck:
            print(_ids(d.stuck))
        return 0
    token = uuid.uuid4().hex
    if not acquire(conn, token, now):
        log(t("다른 감시기가 실행 중 → 건너뜀"))
        return 0
    try:
        from stoner import channels
        try:
            ch = channels.get(channel, conn)
        except Exception as e:  # 토큰이 없어도 교체는 함
            log(t("채널 열기 실패 ({channel}): {err} → 알림 없이 판정만", channel=channel, err=e))
            ch = None
        mark_run(conn, now)
        from stoner import listen_stall, waittab
        waittab._safe(lambda: listen_stall.check(conn, now, resumed_at(conn),
                                                 lambda text: _notify(conn, ch, None, text, log)))
        auto_deny(conn, ch, now, log)
        check(conn, ch, now, log=log)
        close_old(conn, ch, now, log=log)
        from stoner import lanes, tasks
        waittab._safe(lambda: tasks.add_direct(conn, now))  # 직접 연 세션이 작업을 시작함 → 할 일 한 줄
        waittab._safe(lambda: tasks.settle_direct_round(conn, now))  # 그 세션이 끝났거나 다른 할 일을 맡음 → 그 줄 닫기
        waittab._safe(lambda: lanes.ask_replies(conn, now))  # 질문으로 끝난 handoff 회신 → 선택 대기 (레인 설정과 상관없이)
        waittab._safe(lambda: lanes.closed_with_question(conn, now))  # 닫은 턴이 질문으로 끝남 → 보낸 세션에 알림 (#236)
        waittab._safe(lambda: lanes.reconcile(conn, now))  # 작업 세션 탭을 상태 레인으로 (lanes.py). 실패해도 닫기는 계속
        close_done(conn, ch, now, log=log)
    finally:
        release(conn, token)
    return 0
