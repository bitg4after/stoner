"""M1c-2 · 배정 failover: resume 우선, 확정 실패 뒤에만 CAS 재배정. 설계: docs/design/m1.md "Lease, resume and reassignment".

stoner listen 관리 회차(ingress.watch)마다 한 번. 작업 세션이 맡은 할 일의 활성 배정(assignment)을 봄 — dispatcher 가 받은
채널 요청(발신 external:*)과 지금 dispatcher 세션의 배정은 dispatcher failover(failover.py)가 맡으므로 뺌.
원칙: 애매하면 재배정하지 않음. 확정 실패만 재배정 근거가 됨.

생존은 세 갈래 (_liveness): 프로세스 목록을 만든 에이전트는 목록에 있으면 살아 있음, 없으면 확정 종료. 목록을 못 만든
에이전트는 종료 기록이 있으면 확정 종료, 기록된 pid 가 죽었으면 확정 종료, pid 를 모르면 '알 수 없음'(Codex 는 pid 를 나눠
써서 종료 기록만 봄). 세션 기록이 없으면 stoner 가 띄운 세션의 기동 창이 지났을 때만 확정 종료, 그 밖은 알 수 없음.

- 살아 있거나 알 수 없고 lease 안 끝남 → 아무것도 안 함.
- 사용자·다른 세션 대기 중에는 lease 를 멈추고 만료 알림도 보내지 않음. 대기가 풀리면 같은 epoch 에 새 lease.
- lease 만료, 살아 있음, 턴을 끝내고 쉬는 목표 담당의 '담당을 준 할 일' → 깨우지 않고 같은 epoch 에 새 lease (goals.resting_lead).
  담당은 다음 일을 기다리는 것이 일이라 조용한 것이 실패가 아님. 턴 도중에 멈춘 담당과 담당의 다른 할 일은 아래 규칙 그대로.
- 확정 종료 → 바로 확정 실패: resume@exited 를 지원하는 어댑터가 없음 (engine_capabilities).
  예외: herdr 서버를 launchd 에 등록해 두면(install-herdr) herdr 안 세션은 RESTORE_SEC 동안 되살아나기를 기다림 (restoring).
- lease 만료, 확정 종료 아님 → resume 먼저: 같은 세션에 깨우는 알림 하나 + 어댑터 깨우기 한 번.
  · 응답 대기는 깨우기가 닿은 것을 확인한 때부터, listener 활성 시간(assignment.active_clock)으로 셈 — 맥이 자던 시간은 안 셈.
    닿음 = 어댑터가 턴을 일으킴(cmux 입력·herdr prompt) 또는 그 알림이 세션에 전달됨(delivery). cmux 메시지 전송 성공은
    닿음이 아님 (확인 창이 떠 있는 Claude 에는 inbox-wait hook 이 안 돎). 끝까지 안 닿으면 확정 실패로 보지 않음.
  · 응답: 그 세션이 맡은 활성 배정이 하나면 깨운 뒤 hook 활동, 여럿이면 그 할 일 handoff 에 대한 회신(보류된 회신 포함)만.
    응답이 있으면 같은 epoch 에 새 lease (assignment.revive).
  · 닿은 뒤 resume_sec 동안 응답 없음 → 확정 실패. 단 활성 배정이 여럿인 세션이 다른 일로 움직이고 있으면 애매함 →
    켜져 있어도 재배정하지 않고 후보 알림만.
- 지금 epoch 의 launch intent 가 pending (intent 뒤·기동 확인 전에 끊김 = 불확실한 launch) → 켜져 있을 때만 재조정: 세션이
  뜨면 launched, 기동 창이 지나도 없으면 failed. 같은 epoch 로 두 번 띄우지 않음. failed 는 그 epoch 의 확정 실패 (RETRY_SEC 뒤).
  꺼져 있으면 기록을 바꾸지 않음.

확정 실패일 때:
- 세션이 끝난 뒤 그 세션의 다른 할 일을 누가 직접 닫았으면 (_cleaned_up) 켜져 있어도 띄우지 않고 후보 알림만.
- assignment_failover 꺼짐(기본) 또는 켰지만 터미널 승인 없음 → 할 일표 표시(expired_assignments)만 + dispatcher 에
  '재배정 후보' 알림 (할 일·epoch 마다 한 번, 한 회차 것은 한 메시지로). 알린 기록은 그 배정이 끝날 때까지 남김.
- 켜짐·승인됨, 그 할 일의 자동 재배정이 MAX_REASSIGNS 번 미만 (epoch 을 넘어 셈) → 현재 epoch 에 기동 시도를 먼저 기록하고
  새 세션을 띄움. 상한에 닿았으면 띄우지 않고 dispatcher 에 '확인 필요' 후보로 알림 (사용자에게 전할 것). 기존 담당은 새 세션이 등록되어 CAS 를 통과할
  때까지 유지. 동기 오류 또는 기동 창 만료는 지수 간격으로 최대 MAX_ATTEMPTS 번만 시도하고 dispatcher 에 후보를 알림.
  회차마다 최대 MAX_LAUNCHES 개만 띄움. 오래된 배정은 새로 자동 기동하지 않으며 이미 확인 중이거나 기동이 막힌 배정은 계속 점검함.
  작업 폴더는 수동 배정 당시의 세션 또는 기동 기록에서 작업 루트 안의 경로를 찾음.
  이전 배정의 엔진을 유지함. 기동 전에 엔진을 확인할 수 없거나 실행 파일이 없으면 dispatcher 에 후보만 알림.
  인계 handoff (발신 stoner)는 원 요청·최근 실제 handoff·마지막 상태·메모·최근 회신·미답 질문을 자료로 인용함.

켜기 전에 끝난 배정 (#265 ①): 기준은 켠(승인한) 시각 APPROVED_AT (store.approve_setting 이 기록, 값이 바뀌면 forget 이
지움). 확정 실패(세션 종료·기동 실패)인데 그 배정의 흔적(배정·마지막 활동·종료 기록·launch intent·켜진 뒤 생존 관측
ALIVE_KIND)이 모두 그 시각 전이면 재배정도 후보 알림도 하지 않고 LEGACY_KIND 로 표시만 함 → 할 일표 '정리 필요'
(cleanup_assignments). 회차마다 다시 판정: 켠 뒤에 넘긴 일은 첫 회차 전에 끝나도 재배정 (PR #181 리뷰 2), 같은 세션이
돌아와 살아 있는 것이 보이면 표시를 지우고 그 뒤 종료는 재배정 (리뷰 3), 이전 승인 때 실패한 기동은 새 승인이 다시 띄우지
않음 (리뷰 4). 흔적에는 그 handoff 의 마지막 상태 ack 도 셈 (점검 사이의 수락, 2차 리뷰 3). 이 기록이 생기기 전에 승인된
설치는 기준이 없어 legacy 판정을 하지 않음 = main 과 같음 (2차 리뷰 4, 다시 승인하면 생김). 재배정 쓰기 트랜잭션 안에서 지금도
켜져 있고 같은 승인 세대인지 다시 확인 (2차 리뷰 5). 꺼져 있는 동안은 아무것도 기록하지 않음.
대체 (#265 ②): `stoner send --kind handoff --supersedes <할 일>` (지금 dispatcher 세션 프로세스에서만) 은 쓰기 잠금 안에서
열린 할 일인지 확인하고 declined('대체됨 → 할 일 #N')로 닫고 배정을 'superseded' 로 끝냄 (tasks.supersede) → 여기서 볼
열린 배정이 없음. 그 handoff 의 늦은 상태 회신은 대체된 할 일을 다시 열지 않음 (tasks.on_ack). `stoner close` 는 닫은 세션에 열린 배정이 남으면
무엇이 일어날지와 --supersedes 를 안내 (close_notice).

한 회차의 조회 수는 배정 수와 상관없이 거의 일정 (배정·세션·intent·감시 기록을 한 번에 읽고, 생존 목록도 한 번만 풂).
켜기 승인은 guard_exception.approve_at_terminal (에이전트 표지 없는 터미널에서 숫자 입력, 입력 뒤 값·대기 표지가 그대로일 때만).

범위 밖(후속): S9 승인 카드를 거치는 작업 폴더 밖 `--to new` 에 reassign 을 실어 나르기.
"""
import dataclasses
import json
import shutil
import sqlite3
import time
import uuid
from dataclasses import dataclass

from stoner import assignment, goals, i18n, mailbox, shared, store

_EN = {
    "작업 세션 배정이 확정 실패하면 새 세션을 띄워 재배정 (on/off, 기본 off. on 은 터미널 승인 필요: stoner config approve "
    "assignment_failover)":
        "reassign to a newly launched session when a worker's assignment definitively fails (on/off, default off; on "
        "needs terminal approval: stoner config approve assignment_failover)",
    "lease 가 끝난 세션에 깨우기가 닿은 뒤 응답을 기다리는 listener 활성 초. 지나면 확정 실패":
        "listener-active seconds to wait for an answer once a wake reached a session whose lease ran out; then it has "
        "failed",
    "🔁 재배정 후보 (자동 재배정 꺼짐 — 이어 맡기려면 stoner send --handoff --reassign, 자동: assignment_failover):":
        "🔁 reassignment candidates (automatic reassignment is off — to continue, stoner send --handoff --reassign; "
        "automatic: assignment_failover):",
    "🔁 재배정 후보 (확인 필요 — 이어 맡기려면 stoner send --handoff --reassign):":
        "🔁 reassignment candidates (needs a look — to continue, stoner send --handoff --reassign):",
    "  할 일 #{id} epoch {epoch} · {owner} · {why}": "  task #{id} epoch {epoch} · {owner} · {why}",
    "오래된 배정의 담당 세션 종료": "Worker sessions ended on old assignments",
    "세션 종료": "session ended", "lease 만료": "lease expired", "lease 만료 · 깨워도 응답 없음": "lease expired, no answer to a wake",
    "lease 만료 · 이 일에 응답 없음 (세션은 다른 일로 움직임)":
        "lease expired, no answer about this task (the session is busy with other work)",
    "기동 실패": "launch failed",
    "lease 만료 · 깨우기가 닿지 않음 (대기 기록 없음, 탭 확인 필요)":
        "lease expired, the wake never reached the session (no recorded wait; check its tab)",
    "자동 재배정 {n}회 도달 · 더 띄우지 않음 (사용자에게 알릴 것)":
        "reassigned automatically {n} times; no further launch (tell the user)",
    "기동 확인": "worker registered",
    "[stoner] 이 세션은 할 일 #{id} 을 맡지 않음 (앞 담당이 돌아왔거나 기다리는 시간이 지남). 그 일을 시작하지 말 것. "
    "다른 할 일도 없으니 탭을 닫아도 됨.":
        "[stoner] this session does not get task #{id} (its previous owner is back, or the waiting time ran out). Do not start "
        "that work. There is nothing else to do here, so the tab can be closed.",
    "할 일 #{id}: 이어받으려고 띄운 세션 {sid} 은 필요 없어짐 → 그 탭을 닫을 것":
        "task #{id}: the session {sid} that was started to take it over is no longer needed → close its tab",
    "승인 범위는 이어받지 않음. 이전 담당에게 범위가 바뀌었을 수 있음. 사용자 원문과 뒤에 온 말을 확인하고, 불확실하면 사용자에게 물을 것. 다시 주기: stoner send --kind handoff --to session:{sid} --follow-up {id} --scope <확인한 범위> --ref '#<사용자 원문>'":
        "its approval scope was not carried over. It may have been changed with the previous session. Check the user's message and what "
        "came after it, and ask the user if unsure. To give it again: stoner send --kind handoff --to session:{sid} --follow-up {id} "
        "--scope <the scope you confirmed> --ref '#<the user's message>'",
    "이전 배정의 엔진을 확인할 수 없음": "could not identify the previous assignment's engine",
    "{engine} 실행 파일을 찾을 수 없음": "{engine} executable was not found",
    "보호 중인 요청은 Claude 세션에만 넘길 수 있음": "guarded requests can only be handed off to a Claude session",
    "Stoner 가 할 일 #{id} 의 재배정을 위해 이 세션을 띄웠습니다. inbox 에서 이 할 일의 handoff 를 확인하세요. "
    "머리줄에 `{mark}` 표시가 붙은 handoff 를 수락하면 이번 턴에 바로 작업을 이어 가세요. "
    "표시가 없으면 참고 정보로 다루고, handoff 가 아직 없으면 전달될 때까지 기다리세요.":
        "Stoner launched this session for reassignment of task #{id}. Check the inbox for its handoff. "
        "If its header shows `{mark}`, accept it and continue the work in this turn. "
        "Treat an unmarked handoff as reference information. If it has not arrived, wait for delivery.",
    "assignment_failover 가 켜져 있어 새 세션으로 자동 재배정됨":
        "assignment_failover is on, so it will be reassigned to a new session automatically",
    "자동 재배정은 꺼짐: dispatcher 에 재배정 후보로 알림이 감":
        "automatic reassignment is off: the dispatcher gets a reassignment candidate notice",
    "켜기 전에 끝난 배정이라 재배정 안 함 — 할 일표 '정리 필요'에 남음":
        "it ended before failover was turned on, so it is not reassigned; it stays on the board under needs cleanup",
    "ℹ️ 이 세션에 열린 배정: {ids} — {what}. 같은 일을 새 handoff 로 넘길 거면 "
    "stoner send --kind handoff --supersedes {first} … 로 옛 할 일을 대체됨으로 닫을 것 (그러면 재배정 안 함)":
        "ℹ️ open assignments of this session: {ids} — {what}. If you hand the same work off again, add "
        "stoner send --kind handoff --supersedes {first} … to close the old task as superseded (then nothing reassigns "
        "it)",
    "🔁 할 일 #{id}: epoch {old} ({owner}, {why}) → epoch {epoch} 새 세션 {new}":
        "🔁 task #{id}: epoch {old} ({owner}, {why}) → epoch {epoch} new session {new}",
    "세션 종료 뒤 같은 세션의 다른 할 일을 닫음 · 이 일도 닫거나 다시 넘길 것":
        "another task of this ended session was closed by hand; close this one too or hand it on",
    "새 세션 기동 {attempts}회 실패 · 수동 재배정 필요":
        "worker launch failed {attempts} times; manual reassignment needed",
    "할 일 #{id} epoch {epoch} · 이전 담당 {owner} 의 보류 회신 (기록 인용)":
        "task #{id} epoch {epoch} · held reply from previous owner {owner} (recorded quote)",
    "[stoner] 할 일 #{id} epoch {epoch} 의 lease 가 만료됨. 계속 맡으려면 stoner task heartbeat {id} --epoch {epoch} 를 하고 이어 "
    "가면 됨. 못 이어 가면 dispatcher 에 알릴 것.":
        "[stoner] the lease of task #{id} epoch {epoch} ran out. To keep the task, run stoner task heartbeat {id} --epoch "
        "{epoch} and carry on. If you cannot continue, tell the dispatcher.",
}
t = i18n.translator(_EN)

SETTING = "assignment_failover"
RESUME_SETTING = "assignment_resume_sec"
RESUME_DEFAULT = 600.0
SETTINGS = {
    SETTING: ("off", "작업 세션 배정이 확정 실패하면 새 세션을 띄워 재배정 (on/off, 기본 off. on 은 터미널 승인 필요: "
                     "stoner config approve assignment_failover)"),
    RESUME_SETTING: (RESUME_DEFAULT, "lease 가 끝난 세션에 깨우기가 닿은 뒤 응답을 기다리는 listener 활성 초. 지나면 확정 실패"),
}
# watchdog 기록 (ref '할 일:epoch'). 둘 다 그 배정이 끝나면 이 모듈이 지움 (watchdog.prune 은 건드리지 않음)
RESUME_KIND = "lease-resume"        # since=깨운 시각, attempt_at=닿은 때의 활성 시계(안 닿았으면 NULL), tried=깨우는 알림 ID,
                                    # alerted_at=깨운 때의 활성 시계 (안 닿은 채 오래가면 확인 필요 알림, UNREACHED_ROUNDS)
CANDIDATE_KIND = "lease-candidate"  # dispatcher 에 후보로 알린 것
LEGACY_KIND = "lease-legacy"        # 켜기(승인) 전에 이미 주인이 끝난 배정: 재배정·후보 아님, 할 일표에 '정리 필요' (#265)
ALIVE_KIND = "lease-alive"          # 켜진 뒤 이 배정의 세션이 살아 있는 것을 처음 본 시각 (since). 켜기 뒤의 생존 근거
APPROVED_AT = f"{SETTING}_approved_at"  # 켠(승인한) 시각 (store.approve_setting). 그 전에 끝난 배정만 '정리 필요'
GONE_KIND = "herdr-gone"  # ref=세션: herdr 안 세션이 없어진 것을 처음 본 시각 (restoring)
RESTORE_SEC = 60.0        # herdr 서버가 다시 켜져 대화를 되살리기를 기다리는 시간 (launchd 재시작 최대 30초 + 세션 시작)
GONE_AGAIN_SEC = 600.0    # 기다리던 중 회차가 이만큼 끊겼으면(listen 정지·긴 절전) 처음부터 다시 셈
LAUNCH_GRACE = 600.0   # 기동 기록(spawned_work)도 없는 pending intent 를 failed 로 보기까지
NEVER_BEGAN_SEC = 180.0  # 띄운 Claude 가 이만큼 지나도 등록도 프로세스도 없으면 시작하지 못한 것
RETRY_SEC = 300.0      # 띄우기 실패 뒤 다시 재배정하기까지
MAX_ATTEMPTS = 3       # 같은 배정에서 시도할 수 있는 기동 횟수
MAX_LAUNCHES = 1       # 한 회차에 띄우는 새 세션 수
STALE_SEC = 2 * 86400  # 오래된 배정은 종료 알림과 대기 해제 후 첫 깨우기만 허용
UNREACHED_ROUNDS = 3   # 깨우기가 안 닿은 채 resume_sec × 이만큼 (활성 시간) 지나면 재배정 대신 '확인 필요' 알림
MAX_REASSIGNS = 2      # 할 일 하나를 자동으로 새 세션에 넘기는 횟수 (epoch 을 넘어 셈: launch_intent launched). 넘으면 알림만
REACHED = ("cmux-input", "herdr")  # ingress.nudge 가 바로 턴을 일으킨 전달 방식. cmux 메시지는 닿음이 아님 (_default_wake)


def enabled(conn: sqlite3.Connection) -> bool:
    """on 이고 그 값을 사람이 터미널에서 승인했을 때만 (guard_exception.approve_at_terminal)."""
    raw = store.get_setting(conn, SETTING, "")
    return raw.strip().lower() == "on" and store.command_approved(conn, SETTING, raw)


def _resume_sec(conn) -> float:
    return assignment._float_setting(conn, RESUME_SETTING, RESUME_DEFAULT)


@dataclass
class Row:
    task_id: int
    epoch: int
    sid: str
    assigned_at: float
    lease_until: float | None
    sender: str | None
    agent: str | None
    pid: int | None
    ended_at: float | None
    last_seen: float | None
    intent: tuple | None        # (id, state, created_at, updated_at)
    resume: tuple | None        # (since, attempt_at, tried, 깨운 때의 활성 시계)
    notice_keys: list[str]
    legacy: bool = False
    alive_seen: float | None = None  # ALIVE_KIND since
    acked_at: float | None = None    # 이 배정 handoff 의 마지막 상태 ack (수락 등, 점검 사이의 재개 근거 — 2차 리뷰 3)
    launch: tuple | None = None     # (attempts, launch_id, deadline or next retry)
    wait: bool = False
    paused: bool = False
    released: bool = False
    reassigns: int = 0              # 이 할 일의 자동 재배정 횟수 (epoch 합계)

    def quiet_since_before(self, activated: float) -> bool:
        """이 배정에 켜기(activated) 뒤의 흔적이 없음: 배정·활동·종료 기록·켜진 뒤 생존 관측이 모두 그 전.
        종료 시각을 모르는(프로세스 목록으로만 본) 세션은 마지막 활동으로 셈 — 켜진 뒤 한 번이라도 살아 있는 것을 보면
        ALIVE_KIND 가 남아 그 뒤 종료는 켜기 뒤의 실패가 됨."""
        marks = (self.assigned_at, self.last_seen or 0, self.ended_at or 0, self.alive_seen or 0,
                 self.intent[2] if self.intent else 0, self.acked_at or 0)
        return max(marks) < activated

    @property
    def ref(self) -> str:
        return f"{self.task_id}:{self.epoch}"


_ROWS_SQL = (
    "SELECT a.task_id, a.epoch, a.session_id, a.assigned_at, a.lease_until_active_tick, m.sender, s.agent, s.pid, "
    "s.ended_at, s.last_seen_at, s.continued_in, li.id, li.state, li.created_at, li.updated_at, "
    "wr.since, wr.attempt_at, wr.tried, wc.tried, wl.ref, wa.since, m.state_ack_at, "
    "att.attempts, att.launch_id, att.retry_at, "
    "(SELECT COUNT(*) FROM launch_intent x WHERE x.task_id = a.task_id AND x.state = 'launched'), wr.alerted_at, "
    "t.state, a.lease_paused_at, wu.attempt_at = a.lease_until_active_tick "
    "FROM assignment a JOIN task t ON t.id = a.task_id "
    "LEFT JOIN message m ON m.id = COALESCE(a.handoff_id, t.handoff_id) "
    "LEFT JOIN agent_session s ON s.session_id = a.session_id "
    "LEFT JOIN launch_intent li ON li.task_id = a.task_id AND li.epoch = a.epoch "
    "LEFT JOIN assignment_launch_attempt att ON att.task_id = a.task_id AND att.epoch = a.epoch "
    "LEFT JOIN watchdog wr ON wr.kind = ? AND wr.ref = a.task_id || ':' || a.epoch "
    "LEFT JOIN watchdog wc ON wc.kind = ? AND wc.ref = a.task_id || ':' || a.epoch "
    "LEFT JOIN watchdog wl ON wl.kind = ? AND wl.ref = a.task_id || ':' || a.epoch "
    "LEFT JOIN watchdog wa ON wa.kind = ? AND wa.ref = a.task_id || ':' || a.epoch "
    "LEFT JOIN watchdog wu ON wu.kind = ? AND wu.ref = a.task_id || ':' || a.epoch "
    "WHERE a.ended_at IS NULL AND t.done_at IS NULL ORDER BY a.task_id")


def _waits(conn, now: float) -> set[str]:
    """사용자 답을 기다리는 세션. 오래된 확인 창은 failover.open_dialog 와 같은 기한을 둠."""
    from stoner import failover, unstarted, watchdog
    waits = {sid for sid, in conn.execute("SELECT session_id FROM session_wait WHERE cleared_at IS NULL")}
    waits.update(sid for sid, in conn.execute(
        f"SELECT session_id FROM remote_ask r WHERE {failover.OPEN_ASK_SQL} AND created_at > ? "
        "AND COALESCE((SELECT last_seen_at FROM agent_session s WHERE s.session_id=r.session_id), 0) "
        "<= COALESCE(origin_at, created_at)", (now - watchdog.WINDOW,)))
    waits.update(sid for sid, in conn.execute(
        "SELECT l.launch_id FROM codex_launch l JOIN watchdog w ON w.ref=l.launch_id "
        "WHERE w.kind=? AND w.tried=? AND l.expires_at>=?", (unstarted.KIND, unstarted.TRUST_PROMPT, now)))
    # tasks.approval_since: 표시상 waiting-user가 되는 실행·기동 승인 대기도 포함.
    waits.update(store.resolve_session(conn, sid) for sid, in conn.execute(
        "SELECT requester FROM user_run WHERE state='announced' AND expires_at>?1 "
        "UNION SELECT requester FROM operation_request WHERE state='presented' AND expires_at>?1", (now,)))
    return waits


def _rows(conn, now: float | None = None) -> list[Row]:
    out = []
    waits = _waits(conn, time.time() if now is None else now)
    for r in conn.execute(_ROWS_SQL, (RESUME_KIND, CANDIDATE_KIND, LEGACY_KIND, ALIVE_KIND, assignment.RELEASE_KIND)):
        sid, agent, pid, ended, seen = r[2], r[6], r[7], r[8], r[9]
        if r[10]:  # 다른 세션으로 이어진 옛 ID (드묾): 이어받은 세션 기준
            sid = store.resolve_session(conn, sid)
            s = conn.execute("SELECT agent, pid, ended_at, last_seen_at FROM agent_session WHERE session_id = ?",
                             (sid,)).fetchone()
            agent, pid, ended, seen = s if s else (None, None, None, None)
        out.append(Row(r[0], r[1], sid, r[3], r[4], r[5], agent, pid, ended, seen,
                       r[11:15] if r[11] else None, (*r[15:18], r[26]) if r[15] is not None else None, json.loads(r[18] or "[]"),
                       r[19] is not None, r[20], r[21], r[22:25] if r[22] is not None else None,
                       sid in waits or r[27] in assignment.WAITING_STATES, r[28] is not None, bool(r[29]), r[25] or 0))
    return out


def _live_ids(conn, live) -> dict[str, int]:
    """store.live_ids 와 같은 결과를 조회 한 번으로 (이어진 옛 ID → 지금 ID)."""
    links = dict(conn.execute("SELECT session_id, continued_in FROM agent_session WHERE continued_in IS NOT NULL"))

    def resolve(sid: str) -> str:
        seen = {sid}
        while sid in links and links[sid] not in seen:
            sid = links[sid]
            seen.add(sid)
        return sid
    ids: dict[str, int] = {}
    for sid, pid in live.pids.items():
        current = resolve(sid)
        if current == sid or current not in ids:
            ids[current] = pid
    return ids


@dataclass
class _SessionState:
    agent: str
    pid: int | None
    ended_at: float | None


def confirmed_ended(conn, sid: str, now: float) -> bool:
    """역할 재등록도 자동 승계와 같은 생존 판정을 사용한다. 불확실하면 기존 담당자를 유지한다."""
    sid = store.resolve_session(conn, sid)
    row = conn.execute("SELECT agent, pid, ended_at FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    if not row:
        # SessionStart 전에는 기동 기록과 기동 기한이 있는 경우에만 실패를 확정할 수 있다.
        work = conn.execute("SELECT spawned_at, engine FROM spawned_work WHERE session_id = ?", (sid,)).fetchone()
        if not work or not assignment._launching(conn, sid, now):
            return bool(work)
        # 기동 창(1시간) 안이라도 Claude 는 프로세스가 없으면 시작하다 끝난 것 (unstarted 가 알리는 것과 같은 판정)
        from stoner import unstarted
        return work[1] == "claude" and now - work[0] >= NEVER_BEGAN_SEC and (pids := unstarted._pids()) is not None and sid not in pids
    return _default_alive(conn, None, {sid: _SessionState(*row)})(sid) is False


def _default_alive(conn, live, rows: dict[str, Row | _SessionState]):
    """세션 ID → True 살아 있음 · False 확정 종료 · None 알 수 없음."""
    if live is None:
        from stoner import agents
        live = agents.LiveSessionSnapshot()
    state: dict = {}

    def alive(sid: str) -> bool | None:
        r = rows.get(sid)
        if r is None or r.agent is None:
            return None
        if r.agent in live.agents:
            if "ids" not in state:
                state["ids"] = _live_ids(conn, live)
            if sid in state["ids"]:
                return True
            if r.agent in getattr(live, "partial", ()):
                return None  # 일부를 못 읽은 목록 (쓰는 도중인 등록 파일): 목록에 없음은 종료 근거가 못 됨 — pid 유무와 무관
            # 기록된 pid 가 살아 있으면 목록 부재와 충돌 → 알 수 없음으로 두고 소유권 유지.
            # Codex 는 대화들이 데몬 pid 하나를 같이 써서 pid 가 근거가 못 됨
            return None if r.agent != "codex" and r.pid and store._alive(r.pid) else False
        if r.ended_at is not None:
            if r.agent == "claude" and r.pid and store._alive(r.pid):
                from stoner import proc

                # A Claude end record can precede a restart within the same process.
                if proc.zombie(r.pid):
                    return False
                row = conn.execute("SELECT pid_start_id FROM agent_session WHERE session_id = ? AND pid = ?",
                                   (sid, r.pid)).fetchone()
                expected = row[0] if row else None
                observed = proc.start_id(r.pid)
                if not (expected and observed and expected != observed):
                    return None
            return False
        if r.agent == "codex" or not r.pid:
            return None
        return store._alive(r.pid)
    return alive


def _turn_started(agent: str | None, adapter: str) -> bool:
    """저장된 delivery 가 세션의 턴에 닿았다는 근거인지. hook·MCP 로 읽음, claude-rewake·codex-queue(--resume)·herdr prompt 는
    턴을 일으킴. cmux-message 는 Claude 에는 inbox-wait hook 이 깨워 턴이 되지만 Codex 에는 다음 턴에 읽을 대기열 접수일 뿐."""
    return not (adapter == "cmux-message" and agent == "codex")


def _default_wake(conn):
    """닿음 = 지금 세션에 턴을 일으킴: herdr prompt·cmux 입력창 입력. cmux 메시지는 보내기 성공일 뿐 닿음이 아님 —
    Codex 는 다음 턴에 읽는 대기열 접수이고, Claude 도 확인 창이 떠 있으면 inbox-wait hook 이 안 돌아 못 가져감
    (12-12: 보내기 성공을 닿음으로 보아 10분 뒤 '깨워도 응답 없음' 으로 재배정). 그때는 깨우는 알림의 delivery
    (세션이 실제로 가져감, _turn_started) 가 생긴 뒤부터 셈."""
    def wake(sid: str) -> bool:
        from stoner import ingress
        return ingress.nudge(conn, sid, 1) in REACHED
    return wake


class LaunchUnavailable(Exception):
    """A launch prerequisite failed before changing ownership."""


def _engine(conn, task_id: int) -> str | None:
    # The launch receipt still identifies Codex after its reservation expires. An existing-session
    # handoff has no launch receipt of its own. Ignore automatic handoffs: older Stoner versions
    # could already have replaced the intended engine with Claude.
    for sid in _original_sessions(conn, task_id):
        owner = store.resolve_session(conn, sid)
        work = conn.execute("SELECT COALESCE(engine, CASE WHEN launch_expires_at IS NOT NULL THEN 'codex' END) "
                            "FROM spawned_work WHERE session_id IN (?, ?) "
                            "AND (engine IS NOT NULL OR launch_expires_at IS NOT NULL) "
                            "ORDER BY session_id = ? DESC LIMIT 1", (sid, owner, sid)).fetchone()
        if work:
            return work[0]
        if conn.execute("SELECT 1 FROM codex_launch WHERE launch_id = ?", (sid,)).fetchone():
            return "codex"
        session = conn.execute("SELECT agent FROM agent_session WHERE session_id IN (?, ?) AND agent IS NOT NULL "
                               "ORDER BY session_id = ? DESC LIMIT 1", (owner, sid, owner)).fetchone()
        return session[0] if session else None
    return None


def _original_sessions(conn, task_id: int):
    for (sid,) in conn.execute("SELECT a.session_id FROM assignment a LEFT JOIN message m ON m.id = a.handoff_id "
                               "WHERE a.task_id = ? AND m.sender IS NOT 'stoner' ORDER BY a.epoch DESC", (task_id,)):
        yield sid


def _prepare_launch(conn, task_id: int, now: float):
    from stoner import ingress
    engine = _engine(conn, task_id)
    if engine not in ingress.DEFAULT_MODELS:
        raise LaunchUnavailable(t("이전 배정의 엔진을 확인할 수 없음"))
    if not shutil.which(engine):
        raise LaunchUnavailable(t("{engine} 실행 파일을 찾을 수 없음", engine=engine))
    if engine == "codex" and _guarded_task(conn, task_id, now):
        raise LaunchUnavailable(t("보호 중인 요청은 Claude 세션에만 넘길 수 있음"))
    try:
        return ingress.work_template(conn), ingress.LaunchProfile(engine)
    except ValueError as e:
        raise LaunchUnavailable(str(e)) from e


def _check_launcher(conn, task_id: int, epoch: int, now: float) -> tuple[str, str] | None:
    """터미널 도구가 꺼져 있으면 시도 횟수를 쓰지 않고 다음 회차에 다시 봄 (켜지면 바로 이어감). 트랜잭션 밖에서, 띄울 차례일 때만 물음.
    (띄울 틀, 정한 도구 대신 고른 까닭). 물을 때가 아니면 None."""
    from stoner import ingress
    attempt = conn.execute("SELECT attempts, launch_id, retry_at FROM assignment_launch_attempt WHERE task_id = ? AND epoch = ?",
                           (task_id, epoch)).fetchone()
    if attempt and (attempt[0] >= MAX_ATTEMPTS or attempt[1] or now < attempt[2]):
        return
    try:
        return ingress.usable_launcher(ingress.work_template(conn))
    except ValueError:  # 띄울 도구가 정해지지 않음: _prepare_launch 가 다른 이유와 함께 판단함
        return
    except OSError as e:
        raise LaunchUnavailable(str(e)) from e


def _guarded_task(conn, task_id: int, now: float) -> bool:
    quoted = assignment.quoted_messages(conn, task_id)
    guarded = any(conn.execute("SELECT 1 FROM message_guard WHERE message_id = ?", (mid,)).fetchone() for mid in quoted)
    return guarded or mailbox._guarded_send(conn, "stoner", now)


def _launch_worker(conn, sid, cwd, title, task_id, template, profile) -> None:
    from stoner import ingress, lanes
    engine = profile.engine
    prompt = ingress.work_prompt(title if engine == "codex" else None, engine) + "\n\n" + t(
        "Stoner 가 할 일 #{id} 의 재배정을 위해 이 세션을 띄웠습니다. inbox 에서 이 할 일의 handoff 를 확인하세요. "
        "머리줄에 `{mark}` 표시가 붙은 handoff 를 수락하면 이번 턴에 바로 작업을 이어 가세요. "
        "표시가 없으면 참고 정보로 다루고, handoff 가 아직 없으면 전달될 때까지 기다리세요.",
        id=task_id, mark=shared.text("mailbox.dispatcher_assignment"))
    profile = dataclasses.replace(profile, bypass=ingress.worker_bypass(conn, cwd))  # 띄우기 직전에 다시 봄 (replace 가 기록한 뒤 승인이 바뀌었을 수 있음)
    ingress.spawn(template, sid, cwd, prompt, name=title, workspace=lanes.spawn_workspace(conn), profile=profile)


def _launch_error(conn, launch_id: str, now: float) -> str | None:
    """탭을 만들지 못했고 다른 도구로도 다시 띄우지 못했으면 그 까닭."""
    from stoner import ingress, launchcheck
    if launchcheck.reason(conn, launch_id):  # 이미 다시 띄운 것: 그 도구도 실패했으면 끝
        return ingress.launch_error(launch_id)
    error = ingress.launch_error(launch_id, keep=True)
    return error and launchcheck.retry(conn, launch_id, error, now)


def _dispatcher(conn) -> str | None:
    row = conn.execute("SELECT session_id FROM session_role WHERE role = 'dispatcher'").fetchone()
    return store.resolve_session(conn, row[0]) if row else None


def _tell_dispatcher(conn, text: str, now: float, priority: str = "normal") -> bool:
    disp = _dispatcher(conn)
    if not disp:
        return False
    mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=disp, body=text, now=now, priority=priority)
    return True


def _cleanup(conn) -> None:
    """끝난 배정의 감시 기록을 지움. 지울 것이 있을 때만 쓰기.
    ref('task:epoch')를 나눠 task_id 로 열린 배정 부분 인덱스(idx_assignment_active)를 한 번씩만 찾음 — 이어 붙인 문자열로
    비교하면 후보마다 열린 배정 전체를 다시 훑음 (#164 r2 후속: 후보 300개에서 VM 명령 약 36만)."""
    sql = ("FROM watchdog WHERE kind IN (?, ?, ?, ?, ?) AND NOT EXISTS (SELECT 1 FROM assignment a WHERE a.ended_at IS NULL "
           "AND a.task_id = CAST(substr(watchdog.ref, 1, instr(watchdog.ref, ':') - 1) AS INTEGER) "
           "AND a.task_id || ':' || a.epoch = watchdog.ref)")
    kinds = (RESUME_KIND, CANDIDATE_KIND, LEGACY_KIND, ALIVE_KIND, assignment.RELEASE_KIND)
    if conn.execute(f"SELECT 1 {sql} LIMIT 1", kinds).fetchone():
        with conn:
            conn.execute(f"DELETE {sql}", kinds)
    stale = ("FROM assignment_launch_attempt AS att WHERE NOT EXISTS (SELECT 1 FROM assignment a "
             "WHERE a.task_id = att.task_id AND a.epoch = att.epoch AND a.ended_at IS NULL)")
    if conn.execute(f"SELECT 1 {stale} LIMIT 1").fetchone():
        with conn:
            assignment.begin(conn)
            conn.execute(f"UPDATE codex_launch SET expires_at = 0 WHERE launch_id IN (SELECT att.launch_id {stale})")
            conn.execute(f"DELETE {stale}")


def _activated_at(conn) -> float | None:
    """켠 시각 (승인 때 기록). 이 기록이 생기기 전에 승인된 설치는 None → legacy 판정 없음 (main 과 같은 동작, #181 2차
    리뷰 4: 점검 시각을 경계로 삼으면 업데이트 뒤 넘긴 새 일을 놓침). 다시 승인하면 생김."""
    try:
        return float(store.get_setting(conn, APPROVED_AT, ""))
    except ValueError:
        return None


def _gate(conn) -> tuple[bool, str]:
    """(켜짐·승인됨, 승인 세대). 회차 처음과 재배정 쓰기 트랜잭션 안에서 비교 (#181 2차 리뷰 5)."""
    return enabled(conn), store.get_setting(conn, f"{SETTING}_approval_id", "")


def cleanup_assignments(conn: sqlite3.Connection) -> list[dict]:
    """할 일표 '정리 필요': 켜기 전에 이미 주인이 끝나 자동 재배정하지 않는 열린 배정 (#265). 꺼져 있으면 빈 목록
    (꺼진 동안은 기존대로 재배정 후보 알림·lease 만료 표시)."""
    try:
        raw = store.get_setting(conn, SETTING, "")  # 읽기 경로: 쓰기 없는 승인 확인 (command_approved_view, #176 리뷰 2)
        if raw.strip().lower() != "on" or not store.command_approved_view(conn, SETTING, raw):
            return []
        rows = conn.execute("SELECT a.task_id, a.epoch, a.session_id FROM watchdog w JOIN assignment a "
                            "ON a.ended_at IS NULL AND a.task_id || ':' || a.epoch = w.ref "
                            "WHERE w.kind = ? ORDER BY a.task_id", (LEGACY_KIND,)).fetchall()
    except sqlite3.OperationalError:  # ledger not upgraded yet
        return []
    return [dict(zip(("task_id", "epoch", "session_id"), r)) for r in rows]


def open_assignments_of(conn: sqlite3.Connection, session_id: str) -> list[tuple[int, int]]:
    """그 세션(이어진 ID 포함)이 맡은 열린 배정 [(할 일, epoch)]: stoner close 안내용."""
    me = store.resolve_session(conn, session_id)
    return [(tid, ep) for tid, ep, sid in conn.execute(
        "SELECT task_id, epoch, session_id FROM assignment WHERE ended_at IS NULL ORDER BY task_id")
        if store.resolve_session(conn, sid) == me]


def close_notice(conn: sqlite3.Connection, session_id: str) -> str | None:
    """stoner close 로 닫은 세션에 열린 배정이 있으면: 무엇이 일어날지와 대체 표시 방법 (#265 ②)."""
    held = open_assignments_of(conn, session_id)
    if not held:
        return None
    ids = ", ".join(f"#{tid}" for tid, _ in held)
    marked = {r[0] for r in conn.execute("SELECT ref FROM watchdog WHERE kind = ?", (LEGACY_KIND,))}
    if not enabled(conn):
        what = t("자동 재배정은 꺼짐: dispatcher 에 재배정 후보로 알림이 감")
    elif all(f"{tid}:{ep}" in marked for tid, ep in held):  # 켜기 전에 끝난 것으로 본 배정 (실제로 건너뜀)
        what = t("켜기 전에 끝난 배정이라 재배정 안 함 — 할 일표 '정리 필요'에 남음")
    else:
        what = t("assignment_failover 가 켜져 있어 새 세션으로 자동 재배정됨")
    return t("ℹ️ 이 세션에 열린 배정: {ids} — {what}. 같은 일을 새 handoff 로 넘길 거면 "
             "stoner send --kind handoff --supersedes {first} … 로 옛 할 일을 대체됨으로 닫을 것 (그러면 재배정 안 함)",
             ids=ids, what=what, first=held[0][0])


def _reconcile(conn, intent: tuple, sid: str, now: float) -> str:
    """pending intent → 'launched' | 'failed' | 'pending' (아직 모름 — 기다림)."""
    intent_id, _state, created = intent[:3]
    if store.session_exists(conn, sid):
        assignment.settle_launch(conn, intent_id, "launched", now)
        return "launched"
    recorded = conn.execute("SELECT 1 FROM spawned_work WHERE session_id = ? AND closed_at IS NULL", (sid,)).fetchone()
    if assignment._launching(conn, sid, now) or (not recorded and now - created < LAUNCH_GRACE):
        return "pending"
    assignment.settle_launch(conn, intent_id, "failed", now)
    return "failed"


def _missing_session(conn, sid: str, now: float) -> bool | None:
    """세션 기록이 없는 배정: stoner 가 띄웠는데 기동 창이 지났으면 False(확정 실패), 아직 뜨는 중·모르는 세션은 None."""
    recorded = conn.execute("SELECT 1 FROM spawned_work WHERE session_id = ?", (sid,)).fetchone()
    if recorded and not assignment._launching(conn, sid, now):
        return False
    return None


def _task_answer(conn, row: Row, since: float) -> bool:
    """깨운 뒤 그 할 일의 handoff 에 대한 이 세션의 회신 (보류된 회신 포함)."""
    handoffs = [h for (h,) in conn.execute(
        "SELECT handoff_id FROM assignment WHERE task_id = ? AND handoff_id IS NOT NULL "
        "UNION SELECT handoff_id FROM task WHERE id = ? AND handoff_id IS NOT NULL", (row.task_id, row.task_id))]
    if conn.execute("SELECT 1 FROM held_reply WHERE task_id = ? AND epoch = ? AND held_at > ?",
                    (row.task_id, row.epoch, since)).fetchone():
        return True
    if not handoffs:
        return False
    marks = ",".join("?" * len(handoffs))
    for (sender,) in conn.execute(f"SELECT sender FROM message WHERE kind = 'reply' AND created_at > ? "
                                  f"AND reply_to IN ({marks})", (since, *handoffs)):
        if store.resolve_session(conn, sender) == row.sid:
            return True
    return False


def _cleaned_up(conn, row: Row) -> bool:
    """끝난 세션의 다른 할 일을 그 뒤에 누가 직접 닫았는지 (declined·superseded). 그 세션의 일을 손으로 정리하는 중이라, 남은 일을
    새 세션에 띄우면 이미 다른 세션에 넘긴 일을 또 함 (#1870). 살아 있을 때 스스로 거절한 것과, 정리한 뒤 새로 넘긴 일은 아님."""
    ended = (row.ended_at or row.last_seen or 0) if row.agent is not None else 0
    return conn.execute("SELECT 1 FROM assignment WHERE session_id = ? AND task_id != ? AND reason IN ('declined', 'superseded') "
                        "AND ended_at > ? AND ended_at >= ? LIMIT 1", (row.sid, row.task_id, ended, row.assigned_at)).fetchone() is not None


def _cwd(conn, task_id: int) -> str:
    """그 할 일의 지난 배정 세션 가운데 작업 루트 안에서 시작한 가장 최근 폴더, 없으면 작업 루트."""
    from pathlib import Path
    root = store.work_root()
    base = Path(root).expanduser().resolve()
    for sid in _original_sessions(conn, task_id):
        owner = store.resolve_session(conn, sid)
        paths = conn.execute("SELECT start_cwd FROM agent_session WHERE session_id = ? "
                             "UNION ALL SELECT cwd FROM spawned_work WHERE session_id IN (?, ?) "
                             "UNION ALL SELECT cwd FROM codex_launch WHERE launch_id = ?", (owner, sid, owner, sid))
        for (cwd,) in paths:
            if cwd:
                path = Path(cwd).expanduser().resolve()
                if path.is_dir() and path.is_relative_to(base):
                    return str(path)
    return str(base)


def _unchanged(conn, task_id: int, epoch: int, expect: tuple) -> bool:
    """Keep the fence for activity and lease changes, allowing a late SessionEnd."""
    sid, seen, lease_until = expect
    state = conn.execute("SELECT last_seen_at, ended_at FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    now_lease = conn.execute("SELECT lease_until_active_tick FROM assignment WHERE task_id = ? AND epoch = ? "
                             "AND ended_at IS NULL", (task_id, epoch)).fetchone()
    if now_lease is None or now_lease[0] != lease_until:
        return False
    last_seen, ended_at = state if state else (None, None)
    # Both hooks stamp the same instant into these columns on SessionEnd. A later
    # live hook clears ended_at or advances last_seen_at separately.
    return last_seen == seen or (ended_at is not None and last_seen == ended_at)


def _fail_attempt(conn, launch_id: str, now: float, *, rejected: bool = False) -> bool:
    """Close the launch window and schedule the next attempt without moving the assignment."""
    row = conn.execute("SELECT attempts FROM assignment_launch_attempt WHERE launch_id = ?", (launch_id,)).fetchone()
    if row:
        conn.execute("UPDATE assignment_launch_attempt SET launch_id = NULL, retry_at = ? WHERE launch_id = ?",
                     (now + RETRY_SEC * 2 ** (row[0] - 1), launch_id))
        if rejected:
            # Keep a revoked reservation until normal expiry cleanup, without binding the worker.
            conn.execute("UPDATE codex_launch SET expires_at = 0 WHERE launch_id = ?", (launch_id,))
        else:
            conn.execute("DELETE FROM codex_launch WHERE launch_id = ?", (launch_id,))
    return row is not None


def launch_failed(conn, launch_id: str, why: str | None, now: float) -> bool:
    """이어받을 세션의 기동 시도를 끝내고 다음 시도를 잡음. why: 시작하지 못한 것이 확실한 까닭 (기다리는 시간만 지났으면 None).
    다른 도구로도 안 떴으면(launchcheck) 첫 번에 dispatcher 를 깨워 말하고, 그 뒤는 MAX_ATTEMPTS 에 닿았을 때 후보 알림으로 말함."""
    from stoner import launchcheck
    with conn:
        assignment.begin(conn)
        row = conn.execute("SELECT task_id, attempts FROM assignment_launch_attempt WHERE launch_id = ?", (launch_id,)).fetchone()
        if not row or not _fail_attempt(conn, launch_id, now):
            return False
        if why is None:
            return True
        conn.execute("UPDATE spawned_work SET closed_at = ? WHERE session_id = ?", (now, launch_id))
        if row[1] == 1 and launchcheck.reason(conn, launch_id):
            _tell_dispatcher(conn, launchcheck.t("⚠️ 할 일 #{task} 을 이어받을 세션이 시작하지 않음: {why} → 잠시 뒤 다시 시도함",
                                                 task=row[0], why=why), now, priority="wake")
    return True


def _forward_held_results(conn, task_id: int, epoch: int, owner: str, now: float) -> None:
    for sender, body in conn.execute("SELECT session_id, body FROM held_reply WHERE task_id = ? AND epoch = ? "
                                     "ORDER BY held_at, rowid", (task_id, epoch)):
        if store.resolve_session(conn, sender) != owner:
            continue
        heading = t("할 일 #{id} epoch {epoch} · 이전 담당 {owner} 의 보류 회신 (기록 인용)",
                    id=task_id, epoch=epoch, owner=owner[:8])
        quoted = "\n".join(f"> {line}" for line in body.splitlines())
        mailbox.send(conn, kind="event", sender="stoner", to_type="role", to_value="dispatcher",
                     body=f"{heading}\n\n{quoted}", now=now, priority="wake", body_limit=None)


def _tell_refused(conn, task_id: int, sid: str, engine: str, now: float) -> None:
    """이어받으려고 뜬 세션이 거절됨 (앞 담당이 돌아옴 등): 빈 탭이 기다리거나 같은 일을 하지 않게 그 세션과 dispatcher 에 말함."""
    from stoner import ingress
    ingress.tell(conn, sid, t("[stoner] 이 세션은 할 일 #{id} 을 맡지 않음 (앞 담당이 돌아왔거나 기다리는 시간이 지남). 그 일을 시작하지 말 것. "
                              "다른 할 일도 없으니 탭을 닫아도 됨.", id=task_id), now)
    _tell_dispatcher(conn, t("할 일 #{id}: 이어받으려고 띄운 세션 {sid} 은 필요 없어짐 → 그 탭을 닫을 것", id=task_id, sid=sid[:8])
                     + (f" (stoner close {sid[:8]})" if engine == "claude" else ""), now)


def replacement_current(conn, task_id, epoch, owner, seen, lease, approval, engine, now):
    """Recheck the same ownership and approval fence for a launch extension and a claim."""
    latest = assignment.latest(conn, task_id)
    return (latest and latest[0] == epoch and latest[3] is None
            and store.resolve_session(conn, latest[1]) == owner
            and _unchanged(conn, task_id, epoch, (owner, seen, lease))
            and (approval is None or _gate(conn) == (True, approval))
            and (engine != "codex" or not _guarded_task(conn, task_id, now)))


def claim_replacement(conn, launch_id: str, session_id: str, cwd: str, engine: str, now: float) -> bool | None:
    """Transfer a staged task on registration. None means this is an ordinary launch."""
    from pathlib import Path
    attempt = conn.execute(
        "SELECT task_id, epoch, owner, owner_seen_at, lease_until, approval_id, cwd, engine, started_at, retry_at "
        "FROM assignment_launch_attempt WHERE launch_id = ?", (launch_id,),
    ).fetchone()
    if not attempt:
        return None
    task_id, epoch, owner, seen, lease, approval, expected_cwd, expected_engine, started_at, deadline = attempt
    if engine != expected_engine or str(Path(cwd).resolve()) != expected_cwd or now > deadline:
        _tell_refused(conn, task_id, session_id, engine, now)
        return False
    if session_id == owner or not replacement_current(conn, task_id, epoch, owner, seen, lease, approval, engine, now):
        _fail_attempt(conn, launch_id, now, rejected=True)
        _tell_refused(conn, task_id, session_id, engine, now)
        return False
    latest = assignment.latest(conn, task_id)
    _forward_held_results(conn, task_id, epoch, owner, now)
    new_epoch, _ = assignment._reassign(conn, task_id, epoch, session_id, now)
    goals.inherit_orchestrator(conn, owner, session_id, latest[2], now)
    conn.execute("INSERT INTO launch_intent (id, task_id, epoch, state, created_at, updated_at) "
                 "VALUES (?, ?, ?, 'launched', ?, ?)", (launch_id, task_id, new_epoch, started_at, now))
    conn.execute("DELETE FROM assignment_launch_attempt WHERE launch_id = ?", (launch_id,))
    text = t("🔁 할 일 #{id}: epoch {old} ({owner}, {why}) → epoch {epoch} 새 세션 {new}", id=task_id, old=epoch,
             owner=owner[:8], why=t("기동 확인"), epoch=new_epoch, new=session_id[:8])
    if assignment.scope_left_behind(conn, task_id):
        text += "\n" + t("승인 범위는 이어받지 않음. 이전 담당에게 범위가 바뀌었을 수 있음. 사용자 원문과 뒤에 온 말을 확인하고, 불확실하면 사용자에게 물을 것. 다시 주기: stoner send --kind handoff --to session:{sid} --follow-up {id} --scope <확인한 범위> --ref '#<사용자 원문>'",
                         sid=session_id, id=task_id)
    _tell_dispatcher(conn, text, now)
    return True


def replace(conn: sqlite3.Connection, task_id: int, epoch: int, now: float, *, launch, reason: str,
            log=lambda *_: None, expect: tuple | None = None, generation: str | None = None) -> str | None:
    """Reserve one attempt for the current epoch, leaving its owner in place until the worker registers."""
    from stoner import herdr_resume, ingress, launchcheck, tabs
    new = str(uuid.uuid4())
    chosen = _check_launcher(conn, task_id, epoch, now) if launch is None else None
    with conn:
        assignment.begin(conn)
        last = assignment.latest(conn, task_id)
        if not last or last[0] != epoch or last[3] is not None:
            return None
        if (expect is None or not _unchanged(conn, task_id, epoch, expect)
                or (generation is not None and _gate(conn) != (True, generation))):
            return None
        attempt = conn.execute("SELECT attempts, launch_id, retry_at FROM assignment_launch_attempt "
                               "WHERE task_id = ? AND epoch = ?", (task_id, epoch)).fetchone()
        if attempt and (attempt[0] >= MAX_ATTEMPTS or attempt[1] or now < attempt[2]):
            return None
        prepared = _prepare_launch(conn, task_id, now) if launch is None else None
        engine = prepared[1].engine if prepared else _engine(conn, task_id)
        if engine is None:
            raise LaunchUnavailable(t("이전 배정의 엔진을 확인할 수 없음"))
        cwd = _cwd(conn, task_id)
        if prepared:  # 재배정도 새 세션과 같은 폴더 기준으로 권한 확인을 생략함
            profile = dataclasses.replace(prepared[1], bypass=ingress.worker_bypass(conn, cwd))
            prepared = (chosen[0] if chosen else prepared[0], profile)
        title = conn.execute("SELECT title FROM task WHERE id = ?", (task_id,)).fetchone()[0]
        deadline = now + (store.CODEX_LAUNCH_TTL if engine == "codex" else LAUNCH_GRACE)
        conn.execute(
            "INSERT INTO assignment_launch_attempt (task_id, epoch, attempts, launch_id, started_at, retry_at, "
            "owner, owner_seen_at, lease_until, approval_id, engine, cwd) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(task_id, epoch) DO UPDATE SET attempts = excluded.attempts, launch_id = excluded.launch_id, "
            "started_at = excluded.started_at, retry_at = excluded.retry_at, owner = excluded.owner, "
            "owner_seen_at = excluded.owner_seen_at, lease_until = excluded.lease_until, "
            "approval_id = excluded.approval_id, engine = excluded.engine, cwd = excluded.cwd",
            (task_id, epoch, (attempt[0] if attempt else 0) + 1, new, now, deadline, *expect, generation, engine, cwd),
        )
        if engine == "codex":
            store.reserve_codex_launch(conn, new, cwd, now)
        tabs.record_work(conn, new, now, title, launch_expires_at=deadline if engine == "codex" else None,
                         engine=engine, cwd=cwd, launcher=ingress.work_tool(prepared[0]) if prepared else None,
                         options=herdr_resume.options(prepared[1]) if prepared else None)
        if chosen and chosen[1]:
            launchcheck.record(conn, new, chosen[1], now)
    try:
        if prepared is None:
            launch(conn, new, cwd, title)
        else:
            _launch_worker(conn, new, cwd, title, task_id, *prepared)
    except OSError as e:
        with conn:
            assignment.begin(conn)
            if _fail_attempt(conn, new, now):
                conn.execute("UPDATE spawned_work SET closed_at = ? WHERE session_id = ?", (now, new))
        log(f"lease failover: task #{task_id} epoch {epoch}: {e}")
        return "launch-failed"
    log(f"lease failover: task #{task_id} epoch {epoch}: {reason}; awaiting worker registration")
    return "launch-pending"


def _resume(conn, row: Row, clock: float, now: float, holdings: int, wake, log) -> tuple[str | None, str | None]:
    """lease 가 끝났고 확정 종료는 아닌 배정 (켜져 있을 때). (결과, 실패 이유): 결과 resume-tried·resumed·None(기다림),
    실패 이유는 확정 실패면 그 이유, 애매하면 'ambiguous:<이유>'."""
    if row.resume is None:
        from stoner import ingress
        with conn:
            event = ingress.tell(conn, row.sid, t(
                "[stoner] 할 일 #{id} epoch {epoch} 의 lease 가 만료됨. 계속 맡으려면 stoner task heartbeat {id} --epoch {epoch} 를 "
                "하고 이어 가면 됨. 못 이어 가면 dispatcher 에 알릴 것.", id=row.task_id, epoch=row.epoch), now)
        reached = wake(row.sid)
        with conn:
            conn.execute("INSERT OR REPLACE INTO watchdog (kind, ref, since, attempts, attempt_at, tried, alerted_at) "
                         "VALUES (?, ?, ?, 1, ?, ?, ?)", (RESUME_KIND, row.ref, now, clock if reached else None, event,
                                                          clock))
        return "resume-tried", None
    since, reached_at, event, woke_at = row.resume
    answered = (_task_answer(conn, row, since) if holdings > 1
                else (row.last_seen or 0) > since or _task_answer(conn, row, since))
    if answered:
        try:
            assignment.revive(conn, row.task_id, row.epoch, row.sid)
        except assignment.Stale:
            return None, None
        with conn:
            conn.execute("DELETE FROM watchdog WHERE kind = ? AND ref = ?", (RESUME_KIND, row.ref))
        log(f"lease failover: task #{row.task_id} epoch {row.epoch} resumed")
        return "resumed", None
    if reached_at is None:  # 깨우기가 닿았는지 아직 모름: 알림이 턴에 닿았으면 지금부터 셈, 아니면 계속 기다림 (실패 아님)
        how = conn.execute("SELECT adapter FROM delivery WHERE message_id = ? AND session_id = ?",
                           (event, row.sid)).fetchone() if event else None
        if how and _turn_started(row.agent, how[0]):
            with conn:
                conn.execute("UPDATE watchdog SET attempt_at = ? WHERE kind = ? AND ref = ?", (clock, RESUME_KIND, row.ref))
        elif woke_at is not None and clock - woke_at >= _resume_sec(conn) * UNREACHED_ROUNDS:
            # 살아 있는데 확인 창 기록도 없이 알림을 안 가져감 (멈춘 Claude 등): 확정 실패는 아니므로 새로 띄우지 않고 알림만
            return None, "ambiguous:" + t("lease 만료 · 깨우기가 닿지 않음 (대기 기록 없음, 탭 확인 필요)")
        return None, None
    if clock - reached_at < _resume_sec(conn):
        return None, None
    if holdings > 1 and (row.last_seen or 0) > since:
        return None, "ambiguous:" + t("lease 만료 · 이 일에 응답 없음 (세션은 다른 일로 움직임)")
    return None, t("lease 만료 · 깨워도 응답 없음")


def restoring(conn, sid: str, now: float) -> bool:
    """launchd 가 herdr 서버를 다시 켜면(stoner install-herdr) herdr 가 탭의 대화를 --resume 으로 되살림 → 그동안은 끝난 세션으로 보지 않음.
    바로 재배정하면 새 세션과 되살아난 세션이 같은 일을 두고 겹침. stoner 가 닫은 탭은 되살아나지 않으므로 기다리지 않음."""
    from stoner import install
    if not install.herdr_plist_path().exists() or not store.session_in_herdr(conn, sid) or conn.execute(
            "SELECT 1 FROM spawned_work WHERE session_id = ? AND closed_at IS NOT NULL", (sid,)).fetchone():
        return False
    # since: 기다리기 시작한 시각 (맥이 잔 만큼 뒤로 미룸). attempt_at: 지난 회차, 다 기다렸으면 비움. 돌아온 것을 보면 지움 (returned)
    seen = conn.execute("SELECT since, attempt_at FROM watchdog WHERE kind = ? AND ref = ?", (GONE_KIND, sid)).fetchone()
    if seen and seen[1] is None:
        return False
    step = now - seen[1] if seen else 0.0
    if not seen or not 0 <= step <= GONE_AGAIN_SEC:
        since = now
    else:  # 회차 사이가 이보다 벌어졌으면 잔 것 (assignment.tick 과 같은 기준)
        gap = assignment._float_setting(conn, assignment.GAP_SETTING, assignment.GAP_DEFAULT) or assignment.GAP_DEFAULT
        since = seen[0] + (step if step > gap else 0.0)
    waiting = now - since < RESTORE_SEC
    with conn:
        conn.execute("INSERT OR REPLACE INTO watchdog (kind, ref, since, attempts, attempt_at) VALUES (?, ?, ?, 0, ?)",
                     (GONE_KIND, sid, since, now if waiting else None))
    return waiting


def returned(conn, sid: str) -> None:
    """살아 있는 것을 봄: 다음에 또 없어지면 처음부터 기다리게 함."""
    if conn.execute("SELECT 1 FROM watchdog WHERE kind = ? AND ref = ?", (GONE_KIND, sid)).fetchone():
        with conn:
            conn.execute("DELETE FROM watchdog WHERE kind = ? AND ref = ?", (GONE_KIND, sid))


def _resume_answered(conn, now: float) -> None:
    """Only a delivered answer to this worker's reply on the current handoff ends a manual wait."""
    answered = (
        "SELECT t.id FROM assignment a JOIN task t ON t.id=a.task_id "
        "WHERE a.ended_at IS NULL AND t.done_at IS NULL AND t.state='waiting-session' "
        "AND t.owner=a.session_id AND t.handoff_id=a.handoff_id AND EXISTS ("
        "SELECT 1 FROM message q JOIN message r ON r.reply_to=q.id "
        "JOIN delivery d ON d.message_id=r.id AND d.session_id=a.session_id "
        "WHERE q.reply_to=a.handoff_id AND q.kind='reply' AND q.sender=a.session_id AND q.to_type='session' "
        "AND r.kind='reply' AND r.sender=q.to_value AND r.to_type='session' AND r.to_value=a.session_id "
        # Without a prompt ID, a later progress reply must not hide the question.
        "AND q.created_at>=a.assigned_at AND q.id=COALESCE("
        "(SELECT w.reply_id FROM session_wait w WHERE w.session_id=a.session_id AND w.cleared_at IS NULL), q.id) "
        "AND r.created_at>=MAX(t.manual_state_at,a.assigned_at,q.created_at) "
        "AND (d.acked_at IS NOT NULL OR (d.status='delivered' AND d.adapter!='codex-queue' "
        "AND NOT (d.adapter='cmux-message' AND EXISTS (SELECT 1 FROM agent_session s "
        "WHERE s.session_id=a.session_id AND s.agent='codex')))))")
    if conn.execute(answered + " LIMIT 1").fetchone():
        with conn:
            # Repeat under the write lock. The regular wait check below still honors other open prompts.
            conn.execute(f"UPDATE task SET state='working', updated_at=? WHERE id IN ({answered})", (now,))


def check(conn: sqlite3.Connection, now: float, *, live=None, alive=None, wake=None, launch=None,
          log=lambda *_: None) -> list[tuple[int, int, str]]:
    """한 회차. 한 일 [(할 일, epoch, 결과)]: resume-tried · resumed · reconciling · launched-ok · candidate · exit ·
    reassigned · launch-failed."""
    _cleanup(conn)
    _resume_answered(conn, now)
    on, generation = _gate(conn)
    activated = _activated_at(conn) if on else None
    legacy: list[Row] = []   # 켜기 전에 끝난 배정 (#265 ①·리뷰 4): 재배정·후보 아님
    seen: list[Row] = []     # 켜진 뒤 처음 살아 있는 것을 본 배정 → ALIVE_KIND (그 뒤 종료는 켜기 뒤의 실패, 리뷰 3)
    fresh: list[Row] = []    # 켜기 뒤 흔적이 있는 배정 (전에 legacy 였으면 표시를 지움)
    clock, lease = assignment.active_clock(conn), assignment.lease_sec(conn)
    disp = _dispatcher(conn)
    rows = _rows(conn, now)
    holdings: dict[str, int] = {}
    for r in rows:
        holdings[r.sid] = holdings.get(r.sid, 0) + 1
    alive = alive or _default_alive(conn, live, {r.sid: r for r in rows})
    wake = wake or _default_wake(conn)
    done: list[tuple[int, int, str]] = []
    exits: list[Row] = []
    candidates: list[tuple[Row, str]] = []
    unsure: list[tuple[Row, str]] = []
    blocked: list[tuple[Row, str]] = []
    launches = 0
    gone = {ref for (ref,) in conn.execute("SELECT ref FROM watchdog WHERE kind = ?", (GONE_KIND,))}
    for row in rows:
        if not row.sender or row.sender.startswith("external:") or row.sid == disp:
            continue  # 채널 요청 접수·dispatcher 자신의 일은 dispatcher failover 쪽
        # 기존 waiting-session 행과 화면에서 감지한 대기도 같은 규칙. 변경할 때만 잠금 안에서 다시 확인.
        if row.wait != row.paused and (row.lease_until is not None or row.paused):
            with conn:
                assignment.begin(conn)
                current = conn.execute("SELECT t.state FROM task t JOIN assignment a ON a.task_id=t.id "
                                       "WHERE t.id=? AND a.epoch=? AND a.ended_at IS NULL",
                                       (row.task_id, row.epoch)).fetchone()
                if not current:
                    continue
                row.wait = current[0] in assignment.WAITING_STATES or row.sid in _waits(conn, now)
                assignment.pause_lease(conn, row.task_id, row.epoch, row.wait, now)
                row.lease_until = assignment._lease_of(conn, row.task_id, row.epoch)
        if on and row.launch and (pending := row.launch[1]):
            if now <= row.launch[2] and not (error := _launch_error(conn, pending, now)):
                done.append((row.task_id, row.epoch, "launch-pending"))
                continue
            if not launch_failed(conn, pending, error if now <= row.launch[2] else None, now):
                continue
            if now <= row.launch[2]:
                log(f"lease failover: task #{row.task_id} epoch {row.epoch}: {error}")
            if row.launch[0] >= MAX_ATTEMPTS:
                unsure.append((row, t("새 세션 기동 {attempts}회 실패 · 수동 재배정 필요", attempts=MAX_ATTEMPTS)))
            done.append((row.task_id, row.epoch, "launch-failed"))
            continue
        tracked = row.launch or any(key.startswith("blocked:") for key in row.notice_keys)
        old = activated is not None and row.quiet_since_before(activated)
        if now - max(row.assigned_at, row.last_seen or 0) > STALE_SEC and not tracked:
            # Never auto-launch old work. A confirmed exit still warrants one notice.
            life = alive(row.sid) if row.agent is not None else _missing_session(conn, row.sid, now)
            if life is False:
                if old:
                    legacy.append(row)
                elif not row.legacy and not any(key.endswith(f":{t('세션 종료')}") for key in row.notice_keys):
                    exits.append(row)
            elif (on and row.released and not row.wait and not row.resume and lease > 0
                  and row.lease_until is not None and row.lease_until <= clock
                  and not goals.resting_lead(conn, row.sid, row.task_id)):
                result, _ = _resume(conn, row, clock, now, holdings[row.sid], wake, log)
                done.append((row.task_id, row.epoch, result))
            continue
        why, failed_at, life = None, None, None
        if row.intent and row.intent[1] == "pending":
            if not on:
                continue  # 꺼져 있으면 기동 기록을 바꾸지 않음
            state = _reconcile(conn, row.intent, row.sid, now)
            if state != "failed":
                done.append((row.task_id, row.epoch, "reconciling" if state == "pending" else "launched-ok"))
                continue
            why, failed_at = t("기동 실패"), now
        elif row.intent and row.intent[1] == "failed":
            why, failed_at = t("기동 실패"), row.intent[3]
        if why is None:
            life = alive(row.sid) if row.agent is not None else _missing_session(conn, row.sid, now)
            expired = lease > 0 and row.lease_until is not None and row.lease_until <= clock
            if life is True and old:
                seen.append(row)  # 켜진 뒤 살아 있음: 이제부터의 종료는 켜기 뒤의 실패
                old = False
            if life is True and row.sid in gone:
                gone.discard(row.sid)
                returned(conn, row.sid)
            if life is False and not old and restoring(conn, row.sid, now):
                done.append((row.task_id, row.epoch, "herdr-restore"))
                continue
            if on and not old:
                fresh.append(row)
            if life is False and old:
                legacy.append(row)  # 켜기 전에 끝났고 그 뒤 흔적 없음: 재배정·후보 아님 (#265 ①)
                continue
            if life is False:
                why = t("세션 종료")
            elif not expired or row.wait:
                if row.resume:  # 대기 중엔 깨우기 응답 시간을 세지 않음: 풀리면 resume 부터 다시
                    with conn:
                        conn.execute("DELETE FROM watchdog WHERE kind = ? AND ref = ?", (RESUME_KIND, row.ref))
                if row.wait:
                    done.append((row.task_id, row.epoch, "user-wait"))
                continue
            elif life is True and goals.resting_lead(conn, row.sid, row.task_id):
                try:  # 할 일이 없어 쉬는 목표 담당: 깨우지 않고 같은 배정을 이어 감
                    assignment.revive(conn, row.task_id, row.epoch, row.sid)
                    done.append((row.task_id, row.epoch, "goal-lead"))
                except assignment.Stale:  # 그새 다른 세션이 맡음
                    pass
                continue
            elif not on:
                why = t("lease 만료")
            else:
                result, why = _resume(conn, row, clock, now, holdings.get(row.sid, 0), wake, log)
                if result:
                    done.append((row.task_id, row.epoch, result))
                if why is None:
                    continue
                if why.startswith("ambiguous:"):
                    unsure.append((row, why.split(":", 1)[1]))
                    continue
        elif old:
            legacy.append(row)  # 켜기 전 승인 세대에서 실패한 기동: 새 승인이 다시 띄우지 않음 (리뷰 4)
            continue
        elif on:
            fresh.append(row)
        if not on:
            candidates.append((row, why))
            continue
        if row.launch and row.launch[0] >= MAX_ATTEMPTS:
            unsure.append((row, t("새 세션 기동 {attempts}회 실패 · 수동 재배정 필요", attempts=MAX_ATTEMPTS)))
            continue
        if row.reassigns >= MAX_REASSIGNS:  # 같은 일이 epoch 마다 새로 띄워지는 연쇄를 끊음 (attempts 는 epoch 마다 0)
            unsure.append((row, t("자동 재배정 {n}회 도달 · 더 띄우지 않음 (사용자에게 알릴 것)", n=row.reassigns)))
            continue
        if (failed_at is not None or life is False) and _cleaned_up(conn, row):
            unsure.append((row, t("세션 종료 뒤 같은 세션의 다른 할 일을 닫음 · 이 일도 닫거나 다시 넘길 것")))
            continue
        if row.launch and now < row.launch[2]:
            continue
        if failed_at is not None and now - failed_at < RETRY_SEC:
            continue  # 띄우기가 실패하는 동안 회차마다 새로 띄우지 않음
        if launches >= MAX_LAUNCHES:
            continue
        try:
            result = replace(conn, row.task_id, row.epoch, now, launch=launch, reason=why, log=log,
                             expect=(row.sid, row.last_seen, row.lease_until), generation=generation)
        except LaunchUnavailable as e:
            blocked.append((row, str(e)))
            continue
        if result:
            launches += 1
            done.append((row.task_id, row.epoch, result))
    new_marks = [r for r in legacy if not r.legacy]
    cleared = [r for r in fresh if r.legacy]
    if seen or new_marks or cleared:  # 바뀐 것이 있을 때만 쓰기
        with conn:
            conn.executemany("INSERT OR REPLACE INTO watchdog (kind, ref, since, attempts) VALUES (?, ?, ?, 0)",
                             [(ALIVE_KIND, r.ref, now) for r in seen] + [(LEGACY_KIND, r.ref, now) for r in new_marks])
            conn.executemany("DELETE FROM watchdog WHERE kind = ? AND ref = ?", [(LEGACY_KIND, r.ref) for r in cleared])
    done += [(r.task_id, r.epoch, "legacy") for r in new_marks]
    if new_marks:
        log(f"lease failover: {len(new_marks)} assignment(s) had ended before it was turned on — left for cleanup")
    for outcome, header, items in (
        ("exit", t("오래된 배정의 담당 세션 종료"), [(r, t("세션 종료"), "exit") for r in exits]),
        ("candidate", t("🔁 재배정 후보 (자동 재배정 꺼짐 — 이어 맡기려면 stoner send --handoff --reassign, 자동: assignment_failover):"),
         [(r, why, "off") for r, why in candidates]),
        ("candidate", t("🔁 재배정 후보 (확인 필요 — 이어 맡기려면 stoner send --handoff --reassign):"),
         [(r, why, "attention") for r, why in unsure] + [(r, why, "blocked") for r, why in blocked]),
    ):
        keys = {r.ref: f"{mode}:{why}" for r, why, mode in items}
        items = [(r, why) for r, why, _mode in items if keys[r.ref] not in r.notice_keys]
        if not items:
            continue
        for chunk in _chunks(header, [(r, t("  할 일 #{id} epoch {epoch} · {owner} · {why}", id=r.task_id,
                                             epoch=r.epoch, owner=r.sid[:8], why=why)) for r, why in items]):
            with conn:  # 저장된 메시지에 실제로 들어간 후보만 알린 것으로 기록
                if not _tell_dispatcher(conn, "\n".join([header, *(line for _, line in chunk)]), now):
                    break
                for r, _line in chunk:
                    conn.execute("INSERT OR REPLACE INTO watchdog (kind, ref, since, attempts, alerted_at, tried) "
                                 "VALUES (?, ?, ?, 0, ?, ?)",
                                 (CANDIDATE_KIND, r.ref, now, now, json.dumps([*r.notice_keys, keys[r.ref]])))
            done += [(r.task_id, r.epoch, outcome) for r, _line in chunk]
        log(header)
    return done


def _chunks(header: str, items: list[tuple[Row, str]]) -> list[list[tuple[Row, str]]]:
    """머리글 + 줄들을 mailbox.BODY_LIMIT 안에 들어가게 나눔 (넘치면 send 가 잘라서 뒤 후보가 안 보임)."""
    out: list[list[tuple[Row, str]]] = []
    size = len(header)
    for item in items:
        if not out or size + 1 + len(item[1]) > mailbox.BODY_LIMIT:
            out.append([])
            size = len(header)
        out[-1].append(item)
        size += 1 + len(item[1])
    return out
