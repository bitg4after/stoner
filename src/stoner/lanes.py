"""작업 세션 상태 4가지와 탭 모으기 (lanes). 규격: docs/spec/session-lanes-v1.md

상태 (위가 이김):
  - 선택 대기 wait: 권한·질문 창이 떠 있거나 턴이 질문으로 끝난 글 (session_wait, waittab.py)
  - 진행 중 running: 턴 진행 중 (last_prompt_at > turn_ended_at). Esc 로 끊어 Stop 이 안 오면
    lane_stuck_sec 동안 hook 이 없고 화면도 작업 중이 아닐 때 끝난 턴으로 봄
  - 완료 done: 턴 끝남 + 넘겨받은 handoff 가 모두 끝남 (completed·failed·declined) 또는 맡은 일이 다른 세션으로 넘어감
    (넘겨짐: 그 할 일의 배정이 다른 세션으로 옮겨졌거나 대체됨). 넘겨졌거나 일이 끝난 세션의 질문 글·회신 질문은
    선택 대기로 보지 않음 (사용자가 답할 일이 아님) — 이미 기록된 것은 감시기 회차가 풀어 탭을 꺼냄
  - 유휴 idle: 그 밖 (handoff 없이 직접 연 세션은 완료를 몰라서 늘 여기)

탭 자리 (lane_tabs=on): 진행 중 → stoner-running, 유휴·완료 → stoner-idle,
선택 대기 → stoner-wait (waittab 이 hook 에서 바로 옮기고, 풀면 그때 상태 레인으로 되돌림).
목표 오케스트레이터는 선택 대기 중일 때만 stoner-goal 을 벗어나며 탭에 목표 이름을 표시함.
stoner-wait 안인데 기다리는 게 아닌 탭(손으로 넣음·되돌리기 실패)은 감시기 회차가 상태 레인으로 꺼냄.
running ↔ idle 는 감시기 회차(failover.run, 60초)에서 맞춤: 턴이 끝나고 lane_idle_after_sec 동안 새 턴이 없으면 유휴로,
유휴 탭의 턴이 lane_running_after_sec 넘게 이어지면 진행 중으로 (짧은 턴마다 출렁이지 않게).
cmux·herdr 대상은 진행 중·유휴·목표·대기 workspace 안 탭만 해당한다. 새 작업도 개인 workspace 에서는 옮기지 않는다.
레인 workspace 는 미리 만들어 고정(pin)하고 빈 셸 탭을 하나 두어 비어도 없어지지 않게 함.
보고 있는 탭은 옮기지 않음, 이동은 모두 포커스 없이. 실패는 무시 (다음 회차에 다시).

탭 이름 (tab_title): '<상태 표시> <할 일 한 줄> · <세션 8자리>'. 할 일 한 줄은 넘겨받은 handoff 의 제목·본문에서
지시 머리줄([dispatcher / …])을 뺀 첫 줄 (ingress.work_title). 상태 표시: 🔐 <무엇> 승인 (권한 대기, 예 'push 승인') ·
❓ 질문 대기 · ❓ 답 대기 (질문 글·회신 질문) · ▶ 작업 중 · ⏸ 쉼 · ✓ 끝남 · ✗ 실패 · ↪ 넘겨짐.

판단층은 따로 떼어 둠 (나중에 가벼운 plugin·외부 프로그램으로 바꿀 수 있게):
  신호 모으기 signals() — DB·화면을 읽어 값만 든 Signals (JSON 으로 바꿀 수 있음, 버전 v)
  판단 judge(Signals) → 상태 이름 — DB·터미널·시계를 안 보는 순수 함수. 쓰는 쪽은 모두 JUDGE 를 거침
  질문 글 판단 asks_question(글) → bool — 같은 이유로 ASKS 를 거침
"""
import json
import re
import sqlite3
from collections import defaultdict
from dataclasses import asdict, dataclass

from stoner import adapters, goals, i18n, ingress, store, waittab
from stoner.proc import run

CLOSED_QUESTION = ("⚠️ {name} 가 #{id} 를 {state} 로 닫았는데 터미널 마지막 글이 질문으로 끝남 — 회신에 없는 질문이면 "
                   "답을 기다리는 중일 수 있음:\n{text}")
_EN = {
    "선택 대기": "waiting", "진행 중": "running", "유휴": "idle", "완료": "done",
    "off 면 작업 세션 탭을 상태별 workspace 로 옮기지 않음 (기본 on)":
        "off: do not move working-session tabs into per-state workspaces (default on)",
    "진행 중 탭을 모을 workspace 이름 (기본 stoner-running)":
        "workspace that collects running tabs (default stoner-running)",
    "유휴·완료 탭을 모을 workspace 이름 (기본 stoner-idle)":
        "workspace that collects idle and done tabs (default stoner-idle)",
    "턴이 끝나고 이만큼 새 턴이 없으면 유휴로 옮김 (초, 기본 30)":
        "move to idle when no new turn starts this many seconds after a turn ends (default 30)",
    "유휴 탭의 턴이 이만큼 이어지면 진행 중으로 옮김 (초, 기본 10)":
        "move an idle tab to running once its turn lasts this many seconds (default 10)",
    "턴이 열린 채 hook 이 이만큼 없고 화면도 작업 중이 아니면 끝난 턴으로 봄 (초, 기본 600)":
        "treat an open turn as ended after this many seconds without hooks when the screen is not busy (default 600)",
    "off 면 질문으로 끝난 글을 선택 대기로 보지 않음 (기본 on)":
        "off: do not treat a turn that ends with a question as waiting (default on)",
    "한 회차에 옮기는 탭 최대 수 (기본 8)": "most tabs moved per round (default 8)",
}
_EN[CLOSED_QUESTION] = ("⚠️ {name} closed #{id} as {state}, but its last terminal message ends with a question — "
                        "if the reply does not carry it, the session may be waiting for an answer:\n{text}")
t = i18n.translator(_EN)

WAIT, RUNNING, IDLE, DONE = "wait", "running", "idle", "done"
GOAL = "goal"
LABELS = {WAIT: "선택 대기", RUNNING: "진행 중", IDLE: "유휴", DONE: "완료"}
ENABLED = "lane_tabs"
RUNNING_WS, IDLE_WS = "lane_running_workspace", "lane_idle_workspace"
SETTINGS = {
    ENABLED: ("on", "off 면 작업 세션 탭을 상태별 workspace 로 옮기지 않음 (기본 on)"),
    RUNNING_WS: ("stoner-running", "진행 중 탭을 모을 workspace 이름 (기본 stoner-running)"),
    IDLE_WS: ("stoner-idle", "유휴·완료 탭을 모을 workspace 이름 (기본 stoner-idle)"),
    "lane_idle_after_sec": ("30", "턴이 끝나고 이만큼 새 턴이 없으면 유휴로 옮김 (초, 기본 30)"),
    "lane_running_after_sec": ("10", "유휴 탭의 턴이 이만큼 이어지면 진행 중으로 옮김 (초, 기본 10)"),
    "lane_stuck_sec": ("600", "턴이 열린 채 hook 이 이만큼 없고 화면도 작업 중이 아니면 끝난 턴으로 봄 (초, 기본 600)"),
    "lane_ask_text": ("on", "off 면 질문으로 끝난 글을 선택 대기로 보지 않음 (기본 on)"),
    "lane_move_max": ("8", "한 회차에 옮기는 탭 최대 수 (기본 8)"),
}
LEGACY = "stoner-work"  # 예전 작업 세션 workspace
DONE_MARK, FAILED_MARK, RUNNING_MARK, HANDED_MARK, IDLE_MARK = "✓ ", "✗ ", "▶ ", "↪ ", "⏸ "
PERMISSION_MARK, QUESTION_MARK = "🔐 ", "❓ "
MARKS = (DONE_MARK, FAILED_MARK, RUNNING_MARK, HANDED_MARK, IDLE_MARK, PERMISSION_MARK, QUESTION_MARK, waittab.PREFIX)
OPEN_STATES = ("submitted", "accepted", "working")
HANDED = "handed"
CLOSED = ("completed", "failed", HANDED)  # Signals.handoff 가운데 맡은 일이 없는 값
ASK_REASON = "ask-text"
REPLY_REASON = "ask-reply"
ASK_REASONS = (ASK_REASON, REPLY_REASON)
REPLY_WINDOW = 86400  # 이보다 오래된 회신은 안 봄 (그 턴 안의 회신만 보므로 넉넉히)
QUESTION_END = re.compile(r"(\?|？|까요)[\s*_.)!]*$")  # tabs.QUESTION_END 와 같음
# 마지막 문단이 사용자 승인을 기다리는 글 ('허용해 주면 진행', 'push 승인 필요' 등). 틀려도 기다리는 쪽(안 닫는 쪽)으로만 틀림
APPROVAL_ASK = re.compile(r"(허용|승인)[^\n.]{0,12}?(주면|하면|되면|필요(?!\s*없)|기다|대기|후 (진행|구현|push|PR)|부탁)"
                          r"|\b(once|if|when) you (approve|allow)|\bneeds? (your )?(approval|permission)"
                          r"|\bwaiting for (your )?(approval|permission)", re.IGNORECASE)
TIMEOUT = 3


def _on(conn, key: str) -> bool:
    return store.get_setting(conn, key, SETTINGS[key][0]).strip().lower() not in ("off", "0", "false", "no")


def enabled(conn) -> bool:
    return _on(conn, ENABLED)


def _num(conn, key: str) -> float:
    raw = store.get_setting(conn, key, "")
    try:
        return max(0.0, float(raw)) if raw.strip() else float(SETTINGS[key][0])
    except ValueError:
        return float(SETTINGS[key][0])


def names(conn) -> dict[str, str]:
    """레인 → workspace 이름 (유휴·완료는 같은 곳)."""
    run_ws = store.get_setting(conn, RUNNING_WS, "").strip() or SETTINGS[RUNNING_WS][0]
    idle_ws = store.get_setting(conn, IDLE_WS, "").strip() or SETTINGS[IDLE_WS][0]
    return {RUNNING: run_ws, IDLE: idle_ws, DONE: idle_ws, GOAL: "stoner-goal"}


def managed_workspaces(conn) -> set[str]:
    return {*names(conn).values(), waittab.wait_workspace(conn)}


def spawn_workspace(conn) -> str:
    """--to new 작업 세션을 열 cmux workspace (ingress.WORK_TEMPLATES)."""
    return names(conn)[RUNNING] if enabled(conn) else LEGACY


# ---------- 판단층 (순수 함수: 입력은 Signals 값뿐) ----------

SIGNALS_VERSION = 3


@dataclass(frozen=True)
class Signals:
    """판단층 입력. 값만 담아 asdict → JSON 으로 외부 판단기에 넘길 수 있음 (시각은 epoch 초).
    필드를 바꾸면 SIGNALS_VERSION 을 올리고 docs/spec/session-lanes-v1.md 의 표도 고칠 것."""
    v: int
    now: float
    wait_reason: str | None        # session_wait 사유 또는 화면 permission·할 일 waiting-user
    turn_started_at: float | None  # 마지막 프롬프트 (띄운 작업 세션은 기록 전이면 세션 시작)
    turn_ended_at: float | None    # 마지막 Stop·SessionEnd
    last_seen_at: float            # 마지막 hook
    handoff: str | None            # 넘겨받은 handoff: open | completed(모두 끝, 하나라도 completed) | failed(모두 실패·거절)
                                   # | handed(맡은 일이 다른 세션으로 넘어감) | None(없음)
    current: str | None            # 지금 레인 (running·idle·done·wait), 모르거나 처음이면 None → 타이머 안 씀
    screen_busy: bool | None       # 턴이 열린 채 stuck_sec 넘게 조용할 때만 본 화면 (작업 중 표시), 그 밖 None
    idle_after_sec: float
    running_after_sec: float
    stuck_sec: float


def judge(s: Signals) -> str:
    """기본 판단: 선택 대기 > 진행 중 > 완료 > 유휴, 진행 중 ↔ 유휴는 타이머로 출렁임 막기.
    맡은 일이 끝났거나 넘겨진 세션의 질문 글·회신 질문은 선택 대기가 아님 (권한·질문 창은 화면을 막고 있어 그대로 대기)."""
    if s.wait_reason and not (s.wait_reason in ASK_REASONS and s.handoff in CLOSED):
        return WAIT
    start, end = s.turn_started_at, s.turn_ended_at
    if start and start > (end or 0) and (s.now - s.last_seen_at < s.stuck_sec or s.screen_busy):
        if s.current in (IDLE, DONE) and s.now - start < s.running_after_sec:
            return s.current
        return RUNNING
    if s.current == RUNNING:
        ended = end if end and start and end >= start else s.last_seen_at  # Stop 이 안 온 턴은 마지막 hook 부터 셈
        if s.now - ended < s.idle_after_sec:
            return RUNNING
    return DONE if s.handoff in CLOSED else IDLE


def asks_question(text: str) -> bool:
    """마지막 assistant 글이 사용자에게 묻는 글인지 (기본: ?·？·까요 로 끝나거나 마지막 문단이 승인 요청)."""
    return bool(QUESTION_END.search(text.strip())) or asks_approval(text)


def asks_approval(text: str) -> bool:
    """마지막 문단(빈 줄 뒤)이 사용자 승인을 기다리는 글인지."""
    last = re.split(r"\n\s*\n", text.strip())[-1]
    return bool(APPROVAL_ASK.search(last))


# 판단층 교체 자리: 같은 모양의 함수로 바꾸면 탭 옮기기·할 일표·stoner lanes 가 모두 그 판단을 씀
JUDGE = judge
ASKS = asks_question


# ---------- 신호 모으기 ----------

def _turn(conn, sid: str) -> tuple[float | None, float | None, float]:
    """(턴 시작, 턴 끝, 마지막 hook). 띄운 작업 세션의 첫 프롬프트가 기록 전이면 시작 시각을 턴 시작으로."""
    row = conn.execute(
        "SELECT COALESCE(s.last_prompt_at, CASE WHEN w.session_id IS NOT NULL THEN s.started_at END), "
        "s.turn_ended_at, s.last_seen_at FROM agent_session s LEFT JOIN spawned_work w USING (session_id) "
        "WHERE s.session_id = ?", (sid,)).fetchone()
    return (row[0], row[1], row[2] or 0.0) if row else (None, None, 0.0)


def handed_over(conn, sid: str) -> bool:
    """맡았던 할 일이 다른 세션으로 넘어갔고 (같은 할 일의 뒤 배정이 다른 세션이거나 대체됨) 지금 맡은 배정이 없음.
    넘어간 할 일과 상관없는 열린 handoff 가 남아 있으면 아직 일이 있는 것으로 봄."""
    mine = conn.execute("SELECT task_id, epoch, handoff_id, ended_at, reason FROM assignment WHERE session_id = ?",
                        (sid,)).fetchall()
    if not mine or any(ended is None for _, _, _, ended, _ in mine):
        return False
    moved = set()
    for task_id, epoch, handoff_id, _, reason in mine:
        later = conn.execute("SELECT session_id FROM assignment WHERE task_id = ? AND epoch > ?", (task_id, epoch)).fetchall()
        if reason == "superseded" or any(store.resolve_session(conn, other) != sid for (other,) in later):
            moved.add(handoff_id)
    if not moved:
        return False
    still_open = conn.execute(
        f"SELECT id FROM message WHERE to_type || ':' || to_value = ? AND kind = 'handoff' "
        f"AND state IN ({','.join('?' * len(OPEN_STATES))})", ("session:" + sid, *OPEN_STATES)).fetchall()
    return all(mid in moved for (mid,) in still_open)


def _handoff(conn, sid: str) -> str | None:
    states = [r[0] for r in conn.execute(
        "SELECT state FROM message WHERE to_type || ':' || to_value = ? AND kind = 'handoff'", ("session:" + sid,))]  # idx_message_addr
    if not states:
        return None
    if handed_over(conn, sid):
        return HANDED
    if any(s in OPEN_STATES for s in states):
        return "open"
    return "completed" if "completed" in states else "failed"


def handoff_end(conn, sid: str) -> str | None:
    """넘겨받은 handoff 가 모두 끝났으면 DONE_MARK(하나라도 completed)·FAILED_MARK·HANDED_MARK(넘겨짐), 아니면 None."""
    return {"completed": DONE_MARK, "failed": FAILED_MARK, HANDED: HANDED_MARK}.get(_handoff(conn, sid) or "")


def _waiting_task(conn, sid: str) -> bool:
    row = conn.execute("SELECT MAX(COALESCE(manual_state_at, created_at)) FROM task "
                       "WHERE owner = ? AND state = 'waiting-user'", (sid,)).fetchone()
    if row[0] is None:
        return False
    start, end, _ = _turn(conn, sid)
    return not (start and start > (end or 0) and start > row[0])


def _claude_screen(conn, sid, term):
    if not conn.execute("SELECT 1 FROM agent_session WHERE session_id = ? AND agent = 'claude'", (sid,)).fetchone():
        return None
    from stoner import remote
    return remote._screen(term).lower()


CARD_EVERY = 60.0  # 턴이 끝난 세션 화면(카드 확인)은 세션마다 이만큼에 한 번만 읽음
_cards: dict[str, tuple[float, float, bool]] = {}  # sid → (턴 끝 시각, 읽은 시각, 카드 보임)


def _card_after_turn(conn, sid: str, term, end: float, now: float) -> bool:
    """턴이 끝난 뒤에도 떠 있는 새 Claude 단축키 줄 창(auto mode 거부 카드, 12-20 실측)이 화면에 보임."""
    cached = _cards.get(sid)
    if cached and cached[0] == end and now - cached[1] < CARD_EVERY:
        return cached[2]
    from stoner import remote
    text = _claude_screen(conn, sid, term)
    shown = bool(text) and remote.card_shown(text)
    _cards[sid] = (end, now, shown)
    return shown


def signals(conn, sid: str, now: float, current: str | None = None, busy=None, term=None) -> Signals:
    """term 이 있으면 Claude 턴 중 권한 창을 확인. busy: 화면이 작업 중인지 보는 함수 — 턴이 열린 채 stuck_sec 넘게 조용할 때만 부름."""
    row = conn.execute("SELECT reason FROM session_wait WHERE session_id = ? AND cleared_at IS NULL", (sid,)).fetchone()
    start, end, seen = _turn(conn, sid)
    stuck = _num(conn, "lane_stuck_sec")
    reason = (row[0] or "wait") if row else None
    if (not reason or reason in ASK_REASONS) and _waiting_task(conn, sid):
        reason = "waiting-user"
    screen = None
    if start and start > (end or 0):
        if term and not reason and (text := _claude_screen(conn, sid, term)) is not None:
            from stoner import remote, watchdog
            if remote.dialog_shown(text):
                reason = "permission"
            if now - seen >= stuck:
                screen = any(mark in text for mark in watchdog.BUSY_MARKS)
        elif busy is not None and now - seen >= stuck:
            screen = bool(busy())
    elif term and not reason and end and _card_after_turn(conn, sid, term, end, now):
        reason = "permission"
    return Signals(v=SIGNALS_VERSION, now=now, wait_reason=reason,
                   turn_started_at=start, turn_ended_at=end, last_seen_at=seen, handoff=_handoff(conn, sid),
                   current=current, screen_busy=screen, idle_after_sec=_num(conn, "lane_idle_after_sec"),
                   running_after_sec=_num(conn, "lane_running_after_sec"), stuck_sec=stuck)


def lane_for(conn, sid: str, now: float, current: str | None = None, busy=None, term=None) -> str:
    """그 세션 탭이 있어야 할 상태 (signals → JUDGE). current(지금 레인)를 주면 출렁임 막기 타이머를 적용.
    판단기가 모르는 값을 내면 유휴로 봄 (탭을 엉뚱한 데로 옮기지 않게)."""
    return _state(signals(conn, sid, now, current, busy, term))


def _state(sig: Signals) -> str:
    state = JUDGE(sig)
    return state if state in LABELS else IDLE


def view_state(conn, sid: str | None, now: float) -> str | None:
    """할 일표·top 용 상태 (화면은 안 봄, 타이머는 진행 중에서 나가는 쪽만). 턴 기록이 없으면 None (모르면 그대로 둠)."""
    if not sid or not _turn(conn, sid)[0]:
        return None
    return lane_for(conn, sid, now, current=RUNNING)


def restore_workspace(conn, sid: str, origin_title: str | None, now: float) -> str | None:
    """선택 대기가 풀린 탭을 되돌릴 레인 workspace 이름. 원래 자리가 레인(옛 stoner-work 포함)이 아니면 None (원래 자리로)."""
    if not enabled(conn):
        return None
    lanes = names(conn)
    if origin_title not in (*lanes.values(), LEGACY):
        return None
    state = lane_for(conn, sid, now)
    return lanes[GOAL] if goals.orchestrator_goal(conn, sid) else lanes.get(state, lanes[IDLE])


# ---------- 탭 이름 표시 ----------

TITLE_SEP = " · "
# 권한 확인 명령 → 탭 이름에 보일 짧은 이름 (앞에서부터 처음 맞는 것)
PERMISSION_LABELS = (
    (re.compile(r"\bgit\s+push\b"), "push 승인"),
    (re.compile(r"\bgh\s+pr\s+create\b"), "PR 생성 승인"),
    (re.compile(r"\bgh\s+pr\s+merge\b|\bgit\s+merge\b"), "merge 승인"),
    (re.compile(r"\bgh\s+api\b"), "gh api 승인"),
    (re.compile(r"(^|[;&|]\s*)(sudo\s+)?rm\s"), "삭제 승인"),
)
TOOL_LABELS = {"Edit": "파일 수정 승인", "Write": "파일 쓰기 승인", "MultiEdit": "파일 수정 승인",
               "NotebookEdit": "파일 수정 승인", "WebFetch": "웹 읽기 승인", "WebSearch": "웹 검색 승인"}


def strip_mark(title: str) -> str:
    """앞 상태 표시(여러 겹이어도)와 tab_title 이 붙인 ' · 세션8' 을 뗌. 권한 대기 이름('🔐 push 승인 · ')도 같이."""
    stripped = True
    while stripped:
        stripped = False
        for mark in MARKS:
            if title.startswith(mark):
                title = title[len(mark):]
                if mark in (PERMISSION_MARK, QUESTION_MARK) and TITLE_SEP in title:
                    title = title.split(TITLE_SEP, 1)[1]  # '무엇 승인 · '·'답 대기 · '
                stripped = True
                break
    head, sep, tail = title.rpartition(TITLE_SEP)
    if sep and re.fullmatch(r"[0-9a-f]{8}", tail):
        title = head
    return title


def permission_label(command: str | None, tool: str | None, danger: str | None = None) -> str:
    """권한 대기 탭 이름 앞에 보일 '무엇 승인'. 탭 이름은 화면·녹화에 남으므로 명령 원문은 안 씀:
    위험 분류가 있으면 분류 이름까지만, 정해 둔 이름(push·PR 생성…)이 아니면 첫 낱말(실행 파일 이름)만,
    비밀값이 섞인 명령은 그것도 빼고 일반 이름."""
    if danger:
        return f"위험 작업 승인({danger})"[:30]
    text = command or ""
    for pattern, label in PERMISSION_LABELS:
        if pattern.search(text):
            return label
    if tool in TOOL_LABELS:
        return TOOL_LABELS[tool]
    shell = tool in (None, "Bash", "exec_command", "shell")
    if text.strip() and shell and not _secret(text):
        word = next((w for w in text.split() if "=" not in w), "")
        name = word.rsplit("/", 1)[-1]
        if re.fullmatch(r"[\w.+-]{1,20}", name):
            return f"{name} 승인"
    return "명령 승인" if shell else f"{tool} 승인"


def _secret(command: str) -> bool:
    from stoner import runask
    from stoner.channels import redact
    return runask.has_secret(command) or redact(command) != command


def _wait_label(conn, sid: str) -> str:
    row = conn.execute("SELECT reason, since FROM session_wait WHERE session_id = ? AND cleared_at IS NULL", (sid,)).fetchone()
    if not row:
        if _waiting_task(conn, sid):
            return QUESTION_MARK + "답 대기"
        return PERMISSION_MARK + permission_label(None, None)
    reason, since = row
    if reason == "permission":
        ask = conn.execute("SELECT command, tool_name, danger FROM remote_ask WHERE session_id = ? AND kind = 'permission' "
                           "AND created_at >= ? ORDER BY created_at DESC LIMIT 1", (sid, since - 5)).fetchone()
        return PERMISSION_MARK + permission_label(*(ask or (None, None, None)))
    return QUESTION_MARK + ("답 대기" if reason in ASK_REASONS else "질문 대기")


def summary(conn, sid: str) -> str:
    """탭 이름에 쓸 할 일 한 줄: 넘겨받은 handoff (열린 것 먼저, 그다음 최근), 없으면 띄울 때 제목·세션 제목."""
    row = conn.execute(
        f"SELECT subject, body FROM message WHERE kind = 'handoff' AND to_type = 'session' AND to_value = ? "
        f"ORDER BY state IN ({','.join('?' * len(OPEN_STATES))}) DESC, created_at DESC LIMIT 1", (sid, *OPEN_STATES)).fetchone()
    if row and (text := ingress.work_title(row[0], row[1] or "")):
        return text
    for query in ("SELECT title FROM spawned_work WHERE session_id = ?", "SELECT title FROM agent_session WHERE session_id = ?"):
        row = conn.execute(query, (sid,)).fetchone()
        if row and row[0] and (text := ingress.work_title(None, strip_mark(row[0]))):
            return text
    return ""


def tab_title(conn, sid: str, state: str, current: str = "") -> str:
    """'<상태 표시> <할 일 한 줄> · <세션 8자리>'. 할 일을 모르면 지금 탭 이름(표시를 뗀 것)을 씀."""
    if state == WAIT:
        mark = _wait_label(conn, sid) + TITLE_SEP
    elif state == RUNNING:
        mark = RUNNING_MARK
    elif state == DONE:
        mark = handoff_end(conn, sid) or DONE_MARK
    else:
        mark = IDLE_MARK
    goal = goals.orchestrator_goal(conn, sid)
    base = f"#{goal}" if goal else summary(conn, sid) or strip_mark(current)
    if base == sid[:8]:
        base = ""  # 할 일을 모르는 탭의 이름이 세션 8자리뿐이면 두 번 쓰지 않음
    return f"{mark}{base}{TITLE_SEP}{sid[:8]}" if base else f"{mark}{sid[:8]}"


def marked(conn, sid: str, title: str, state: str) -> str:
    """레인 workspace 안 탭 이름 (tab_title). 예전 이름과의 호환용."""
    return tab_title(conn, sid, state, title)


# ---------- 회차 ----------

def _managed(conn, sid: str) -> bool:
    """레인이 관리하는 세션: 이미 자리 잡은 적 있음 또는 아직 안 닫은 --to new 작업 세션."""
    return conn.execute("SELECT 1 FROM session_lane WHERE session_id = ? UNION ALL "
                        "SELECT 1 FROM spawned_work WHERE session_id = ? AND closed_at IS NULL", (sid, sid)).fetchone() is not None


def _note(conn, sid: str, lane: str, now: float) -> None:
    with conn:
        conn.execute("INSERT INTO session_lane (session_id, lane, at) VALUES (?, ?, ?) ON CONFLICT(session_id) "
                     "DO UPDATE SET lane = excluded.lane, at = CASE WHEN lane = excluded.lane THEN at ELSE excluded.at END",
                     (sid, lane, now))


def _last(conn, sid: str) -> str | None:
    row = conn.execute("SELECT lane FROM session_lane WHERE session_id = ?", (sid,)).fetchone()
    return row[0] if row else None


def reconcile(conn: sqlite3.Connection, now: float, live=None) -> list[tuple[str, str]]:
    """감시기 회차: 질문 글 기록, 탭을 상태 레인으로 옮기고 이름 표시. 옮긴 (세션 ID, 상태)."""
    if not enabled(conn):
        return []
    from stoner import agents
    live = agents.live_sessions() if live is None else live
    ids = {sid: pid for sid, pid in store.live_ids(conn, live).items() if pid}
    role = ingress.get_role(conn)
    workers = {sid: pid for sid, pid in ids.items() if not role or sid != role.session_id}
    for sid in workers:
        waittab._safe(lambda sid=sid: release_stale_ask(conn, sid, now))
    if _on(conn, "lane_ask_text"):
        for sid in workers:
            waittab._safe(lambda sid=sid: ask_text(conn, sid, now))
    moved: list[tuple[str, str]] = []
    done: set[str] = set()
    waittab._safe(lambda: _cmux(conn, now, ids, moved, done))
    for sid, pid in workers.items():
        if sid not in done and _managed(conn, sid):
            waittab._safe(lambda sid=sid, pid=pid: _other(conn, sid, pid, now, moved))
    waittab.retry_restores(conn, now, ids)
    return moved


def release_stale_ask(conn, sid: str, now: float) -> bool:
    """맡은 일이 끝났거나 다른 세션으로 넘어간 세션의 질문 글·회신 질문 대기를 풂 (탭은 waittab 이 상태 레인으로 되돌림).
    권한·질문 창 대기는 화면을 막고 있어 그대로 둠."""
    row = conn.execute("SELECT reason FROM session_wait WHERE session_id = ? AND cleared_at IS NULL", (sid,)).fetchone()
    if not row or row[0] not in ASK_REASONS or _handoff(conn, sid) not in CLOSED:
        return False
    waittab._log(f"release {sid[:8]} {row[0]} (handoff {_handoff(conn, sid)})")
    return waittab.clear(conn, sid, now)


def ask_text(conn, sid: str, now: float) -> bool:
    """턴이 질문으로 끝나고 lane_idle_after_sec 동안 새 턴이 없으면 선택 대기(ask-text)로 기록 (탭 옮기기는 waittab).
    레인이 관리하는 Claude 세션만, 같은 턴에 한 번만. 대화 기록을 못 읽으면 묻지 않은 것으로 봄 (탭이 옮겨지는 쪽만 틀리게)."""
    from stoner import account, remote
    start, end, _ = _turn(conn, sid)
    if not end or (start and start > end) or now - end < _num(conn, "lane_idle_after_sec") or not _managed(conn, sid):
        return False
    row = conn.execute("SELECT agent FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    if not row or row[0] != "claude" or _handoff(conn, sid) in CLOSED:
        return False  # 맡은 일이 끝났거나 넘겨진 세션의 질문 글은 사용자가 답할 일이 아님
    if conn.execute("SELECT 1 FROM session_wait WHERE session_id = ? AND (cleared_at IS NULL OR since >= ?)",
                    (sid, end)).fetchone():
        return False
    path = account.transcript_of(sid)
    if not path or not ASKS(remote.last_assistant_text(path)):
        return False
    return waittab.mark(conn, sid, ASK_REASON, now)


def ask_replies(conn, now: float) -> list[str]:
    """작업 세션이 받은 handoff 에 질문으로 끝나는 회신을 보내고 턴을 마친 채 lane_idle_after_sec 동안 새 턴이 없으면
    선택 대기(ask-reply)로 기록. Top 내 응답에서 원 질문에 답을 저장하거나 새 턴이 시작되면 풀림.
    레인 설정(lane_tabs·lane_ask_text)과 상관없이 늘 함. 같은 턴에 한 번만, dispatcher 는 뺌. 기록한 세션 ID 목록."""
    role = ingress.get_role(conn)
    latest: dict[str, tuple[str, float, str]] = {}
    for sender, recipient, body, at, reply_id in conn.execute(
            "SELECT r.sender, h.to_value, r.body, r.created_at, r.id FROM message r JOIN message h ON h.id = r.reply_to "
            "WHERE r.kind = 'reply' AND h.kind = 'handoff' AND h.to_type = 'session' "
            f"AND h.state IN ({','.join('?' * len(OPEN_STATES))}) AND r.created_at > ? ORDER BY r.created_at, r.rowid",
            (*OPEN_STATES, now - REPLY_WINDOW)):
        sid = store.resolve_session(conn, sender)
        if sid == store.resolve_session(conn, recipient):
            latest[sid] = (body, at, reply_id)
    marked = []
    for sid, (body, at, reply_id) in latest.items():
        if role and sid == role.session_id:
            continue
        start, end, _ = _turn(conn, sid)
        if not end or (start and (start > end or at < start)) or at > end or now - end < _num(conn, "lane_idle_after_sec"):
            continue
        if conn.execute("SELECT 1 FROM agent_session WHERE session_id = ? AND ended_at IS NULL AND continued_in IS NULL",
                        (sid,)).fetchone() is None:
            continue
        if conn.execute("SELECT 1 FROM session_wait WHERE session_id = ? AND (cleared_at IS NULL OR since >= ?)",
                        (sid, end)).fetchone():
            continue
        if handed_over(conn, sid):
            continue
        if ASKS(body) and waittab.mark(conn, sid, REPLY_REASON, now, reply_id=reply_id):
            marked.append(sid)
    return marked


CLOSED_KIND = "closed-question"  # watchdog 표: ref = 세션, since = 알린 턴의 끝 (턴마다 한 번)
CLOSED_EXCERPT = 400


def closed_with_question(conn, now: float) -> list[str]:
    """handoff 를 completed·failed 로 닫은 턴이 질문 글로 끝나면 그 handoff 를 보낸 세션(dispatcher)에 끝부분을 알림 (#236 ⑤:
    결정 요청을 터미널에만 쓰고 회신은 '완료' 만 보내 dispatcher 가 3일간 몰랐음). 닫은 세션은 대기 레인에 안 남으므로
    (ask_text 는 끝난 세션을 안 봄) 여기서 따로 봄. 레인 설정과 상관없이, Claude 작업 세션만, 그 턴에 한 번만. 알린 세션 ID 목록."""
    from stoner import account, channels, mailbox, remote
    role = ingress.get_role(conn)
    latest: dict[str, tuple[str, str, str, float]] = {}
    for hid, sender, recipient, state, at in conn.execute(
            "SELECT id, sender, to_value, state, state_ack_at FROM message WHERE kind = 'handoff' AND to_type = 'session' "
            "AND state IN ('completed', 'failed') AND state_ack_at > ? ORDER BY state_ack_at, rowid",
            (now - REPLY_WINDOW,)):
        latest[store.resolve_session(conn, recipient)] = (hid, sender, state, at)
    told = []
    for sid, (hid, sender, state, at) in latest.items():
        if (role and sid == role.session_id) or not store.session_exists(conn, sender):
            continue
        start, end, _ = _turn(conn, sid)
        if not end or (start and (start > end or at < start)) or at > end or now - end < _num(conn, "lane_idle_after_sec"):
            continue  # 닫은 그 턴이 끝나고 조금 지난 뒤에만 (그 사이 이어 쓰는 글이 있음)
        row = conn.execute("SELECT agent, title FROM agent_session WHERE session_id = ? AND ended_at IS NULL "
                           "AND continued_in IS NULL", (sid,)).fetchone()
        if not row or row[0] != "claude":
            continue
        prior = conn.execute("SELECT since FROM watchdog WHERE kind = ? AND ref = ?", (CLOSED_KIND, sid)).fetchone()
        if prior and prior[0] >= end:
            continue
        with conn:
            conn.execute("INSERT INTO watchdog (kind, ref, since, attempts) VALUES (?, ?, ?, 0) "
                         "ON CONFLICT(kind, ref) DO UPDATE SET since = excluded.since", (CLOSED_KIND, sid, end))
        text = remote.last_assistant_text(account.transcript_of(sid))
        if not text or not ASKS(text):
            continue
        excerpt = channels.redact(text.strip())[-CLOSED_EXCERPT:]
        name = f"{row[1]} ({sid[:8]})" if row[1] else sid[:8]
        with conn:
            mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=sender, now=now,
                         body=t(CLOSED_QUESTION, name=name, id=hid, state=state, text=excerpt), reply_to=hid)
        told.append(sid)
    return told


# ---------- cmux ----------

def _cmux_run(exe: str, *args: str) -> str | None:
    return run([exe, *args], timeout=TIMEOUT, env=adapters._cmux_env())


def ensure(conn, exe: str, tree: list[dict]) -> list[dict]:
    """레인·대기 workspace 를 미리 만들고 고정(pin).
    직접 만든 게 아닌 workspace 는 처음 고정할 때 빈 셸 탭을 하나 더함 (마지막 탭이 나가도 workspace 가 남게)."""
    lanes = names(conn)
    wanted = list(dict.fromkeys([lanes[RUNNING], waittab.wait_workspace(conn), lanes[IDLE], lanes[GOAL]]))
    titles = {w.get("title") for w in tree}
    created = set()
    changed = False
    for name in wanted:
        if name not in titles:
            _cmux_run(exe, "new-workspace", "--name", name, "--focus", "false")
            created.add(name)
            changed = True
    if changed:
        tree = waittab._tree(exe) or tree
    for name in wanted:
        ws = next((w for w in tree if w.get("title") == name), None)
        if ws and not ws.get("pinned"):
            _cmux_run(exe, "workspace-action", "--workspace", ws["id"], "--action", "pin")
            if name not in created:
                _cmux_run(exe, "new-surface", "--workspace", ws["id"], "--focus", "false")
            changed = True
    return (waittab._tree(exe) or tree) if changed else tree


def surface_sessions(conn, tree: list[dict], ids: dict[str, int]) -> dict[str, str]:
    """cmux surface ID → 세션 ID. 프로세스 tty 로 맞추고 (adapters.cmux_surface_of 와 같은 기준),
    tty 가 없는 탭(--command 로 띄운 탭)은 기록된 surface 가 그 탭인 세션만 프로세스 환경으로 확인.
    하나의 탭에 여러 세션이 맞으면 소유를 확정할 수 없다."""
    surfaces = [s for ws in tree for s in waittab._surfaces(ws)]
    by_pid = defaultdict(set)
    for sid, pid in ids.items():
        by_pid[pid].add(sid)
    in_herdr = {sid for sid in ids if store.session_in_herdr(conn, sid)}
    from stoner import agents
    by_tty = defaultdict(set)
    if (native := agents.ttys(by_pid)) is not None:
        for pid, tty in native.items():
            if pid in by_pid and not tty.startswith("?"):
                by_tty[tty].update(by_pid[pid])
    else:
        out = run(["ps", "-o", "pid=,tty=", "-p", ",".join(str(p) for p in by_pid)], timeout=5) if by_pid else ""
        for line in (out or "").splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0].isdigit() and int(parts[0]) in by_pid and not parts[1].startswith("?"):
                by_tty[parts[1]].update(by_pid[int(parts[0])])
    owners = {s["id"]: by_tty[s["tty"]] for s in surfaces if s.get("id") and s.get("tty") in by_tty}
    tty_owners = set().union(*owners.values())
    bare = {s["id"] for s in surfaces if s.get("id") and not s.get("tty")}
    for sid, pid in ids.items():
        if sid in in_herdr:
            continue
        row = conn.execute("SELECT cmux_surface FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
        surface = row[0] if row else None
        if surface in bare and sid not in tty_owners and adapters._process_env(pid).get("CMUX_SURFACE_ID") == surface:
            owners.setdefault(surface, set()).update(by_pid[pid])
    return {surface: next(iter(sids)) for surface, sids in owners.items() if len(sids) == 1 and not sids & in_herdr}


def _busy(surface: str):
    def check() -> bool:
        from stoner import remote, watchdog
        scr = remote._screen(adapters.Term("cmux", surface)).lower()
        return any(m in scr for m in watchdog.BUSY_MARKS)
    return check


def _wait_tab_state(conn, sid: str, surface: str, now: float) -> str | None:
    """stoner-wait 안 탭의 세션이 가야 할 상태 레인. 기다리는 중·waittab 이 되돌리는 중·곧 질문 글로 다시 기다릴 수
    있는 때·원격 승인이 남은 때는 None (그대로 둠). 손으로 넣은 탭·되돌리기가 끝났거나 포기된 탭도 여기서 맡음."""
    # A prior process scan can mark a session ended without a hook. A fresh owner
    # match can recover that session, but a SessionEnd updates last_seen_at as well.
    row = conn.execute(
        "SELECT 1 FROM agent_session s WHERE s.session_id = ? AND s.cmux_surface = ? AND s.continued_in IS NULL "
        "AND (s.ended_at IS NULL OR (s.ended_at > s.last_seen_at AND s.ended_at <= ?)) "
        f"AND NOT EXISTS (SELECT 1 FROM session_wait WHERE session_id = s.session_id AND ({waittab.PENDING_SQL}))",
        (sid, surface, now),
    ).fetchone()
    if not row or conn.execute("SELECT 1 FROM remote_ask WHERE session_id = ? "
                               "AND state IN ('recorded', 'queued', 'forwarded', 'sent')", (sid,)).fetchone():
        return None
    state = lane_for(conn, sid, now, busy=_busy(surface), term=adapters.Term("cmux", surface))
    if state == WAIT:
        return None
    _, end, _ = _turn(conn, sid)
    if state != RUNNING and end and now - end < _num(conn, "lane_idle_after_sec"):
        return None  # 질문 글 판단(ask_text) 전 — 꺼냈다가 바로 다시 들어오지 않게
    return state


def _wait_tab_screen_ok(surface: str, state: str) -> bool:
    """화면에 확인 창·선택지가 없고 (hook 이 놓친 대기), 유휴·완료로 보낼 탭은 작업 중 표시도 없음."""
    from stoner import remote, watchdog
    screen = remote._screen(adapters.Term("cmux", surface)).lower()
    marks = (*remote.DIALOG_MARKS, *(() if state == RUNNING else watchdog.BUSY_MARKS))
    return (bool(screen.strip()) and not remote.dialog_shown(screen) and not re.search(r"^\s*[❯›>]\s*\d+[.)]\s", screen, re.MULTILINE)
            and not any(mark.lower() in screen for mark in marks))


def _change_tab(conn, sid: str, state: str, change, surface=None) -> bool:
    # Never hold the hook lock while reading cmux. Discard the dialog if a hook
    # changes the turn between the screen read and the actual move or rename.
    dialog_turn = None
    if state == WAIT and surface and not waittab.waiting(conn, sid) and not _waiting_task(conn, sid):
        turn = _turn(conn, sid)
        start, end, _ = turn
        from stoner import remote
        if start and start > (end or 0):
            text = _claude_screen(conn, sid, adapters.Term("cmux", surface))
            if text and remote.dialog_shown(text):
                dialog_turn = turn
        elif end:  # 턴이 끝난 뒤 뜬 카드
            text = _claude_screen(conn, sid, adapters.Term("cmux", surface))
            if text and remote.card_shown(text):
                dialog_turn = turn

    # Tree and screen reads can take seconds. Recheck after acquiring the lock,
    # and leave a busy tab to the next sweep instead of queuing behind a hook.
    def apply():
        if ingress.is_active_dispatcher(conn, sid):
            return False
        if state == WAIT:
            if not waittab.waiting(conn, sid) and not _waiting_task(conn, sid) and dialog_turn != _turn(conn, sid):
                return False
        elif _waiting_task(conn, sid) or conn.execute(
                f"SELECT 1 FROM session_wait WHERE session_id = ? AND ({waittab.PENDING_SQL})", (sid,)).fetchone():
            return False
        return change()

    return bool(waittab._locked(apply, wait=0))


def _move_tab(conn, exe, sid, state, surface, source, target, guarded=False):
    def move():
        if guarded:
            return waittab.cmux_background_move(exe, surface, source, target)
        _cmux_run(exe, "move-surface", "--surface", surface, "--workspace", target, "--focus", "false")
        return True

    return _change_tab(conn, sid, state, move, surface)


def _rename_tab(conn, exe, sid, state, surface, name):
    want = tab_title(conn, sid, state, name)
    if want != name:
        _change_tab(conn, sid, state, lambda: _cmux_run(exe, "rename-tab", "--surface", surface, "--", want),
                    surface)


def _recover_cmux_tab(conn, exe: str, sid: str, ws: dict, surface: dict, target: str, state: str,
                      now: float, ids: dict[str, int]) -> bool:
    sid_surface = surface["id"]
    if not _wait_tab_screen_ok(sid_surface, state):
        return False
    tree = waittab._tree(exe)
    found = waittab.locate(tree, sid_surface)
    if not found or ws.get("title") != waittab.wait_workspace(conn) or not waittab.same_background_surface(ws, surface, found):
        return False
    here, _ = found
    if len(waittab._surfaces(here)) == 1:
        _change_tab(conn, sid, state, lambda: _cmux_run(
            exe, "new-surface", "--workspace", here["id"], "--focus", "false"))
    if surface_sessions(conn, tree, ids).get(sid_surface) != sid:
        return False
    fresh = waittab.locate(waittab._tree(exe), sid_surface)
    if not fresh or not waittab.same_background_surface(ws, surface, fresh) or len(waittab._surfaces(fresh[0])) <= 1:
        return False
    if ingress.is_active_dispatcher(conn, sid) or _wait_tab_state(conn, sid, sid_surface, now) != state:
        return False
    if not _move_tab(conn, exe, sid, state, sid_surface, ws["id"], target):
        return False
    after = waittab.locate(waittab._tree(exe), sid_surface)
    return bool(after and after[0]["id"] == target)


def _cmux(conn, now: float, ids: dict[str, int], moved: list, done: set) -> None:
    exe = adapters.cmux_cli()
    tree = waittab._tree(exe) if exe else []
    if not tree:
        return
    lanes = names(conn)

    # A hook can create a missing workspace between the scan and lock acquisition.
    # Re-read only when setup could mutate the workspace list.
    def prepare():
        wanted = {*lanes.values(), waittab.wait_workspace(conn)}
        if wanted <= {w.get("title") for w in tree if w.get("pinned")}:
            return tree
        fresh = waittab._tree(exe)
        return ensure(conn, exe, fresh) if fresh else []

    tree = waittab._locked(prepare, wait=0)
    if not tree:
        return
    owner = surface_sessions(conn, tree, ids)
    at_lane = {lanes[GOAL]: GOAL, lanes[RUNNING]: RUNNING, lanes[IDLE]: IDLE}
    ws_id = {w.get("title"): w["id"] for w in reversed(tree)}  # 같은 이름이 여럿이면 첫 것
    wait_ws = waittab.wait_workspace(conn)
    budget = int(_num(conn, "lane_move_max"))
    selected_moved = False
    guarded_move = None
    for ws in tree:
        title = ws.get("title")
        for s in waittab._surfaces(ws):
            sid = owner.get(s.get("id"))
            if not sid or ingress.is_active_dispatcher(conn, sid):
                continue
            done.add(sid)
            if waittab.waiting(conn, sid):
                if title == wait_ws and _managed(conn, sid):  # 옮기기·되돌리기는 waittab, 이름만 무엇을 기다리는지로
                    _rename_tab(conn, exe, sid, WAIT, s["id"], s.get("title") or "")
                continue
            current = at_lane.get(title)
            recovering = title == wait_ws
            if recovering:
                if title == lanes[DONE] or not (state := _wait_tab_state(conn, sid, s["id"], now)):
                    continue
            elif current is None:
                continue  # 사용자가 다른 데로 옮긴 탭·사용자 workspace 의 탭
            else:
                last = _last(conn, sid)
                state = lane_for(conn, sid, now, current=last if current == IDLE and last in (IDLE, DONE) else current,
                                 busy=_busy(s["id"]), term=adapters.Term("cmux", s["id"]))
            if state == WAIT and not waittab.enabled(conn):
                continue
            target = wait_ws if state == WAIT else lanes[GOAL if goals.orchestrator_goal(conn, sid) else state]
            if title != target:
                viewing = bool(ws.get("selected") and s.get("selected_in_pane"))
                if viewing or budget <= 0 or (ws.get("selected") and selected_moved) or target not in ws_id:
                    continue  # 보고 있는 탭은 그대로, 보고 있는 workspace 에서는 한 회차에 하나만
                source_selected = ws.get("selected")
                if recovering:
                    if not _recover_cmux_tab(conn, exe, sid, ws, s, ws_id[target], state, now, ids):
                        continue
                    with conn:
                        conn.execute(
                            "UPDATE session_wait SET mode = NULL, target = NULL, origin = NULL, origin_index = NULL, "
                            "old_title = NULL, restore_failures = 0 WHERE session_id = ? AND cleared_at IS NOT NULL "
                            "AND mode = 'cmux-move' AND target = ? AND restore_failures >= ?",
                            (sid, s["id"], waittab.RESTORE_TRIES),
                        )
                else:
                    if guarded_move is None:
                        guarded_move = waittab.supports_cmux_background_move(exe)
                    fresh = waittab.locate(waittab._tree(exe), s["id"])
                    if not fresh or not waittab.same_background_surface(ws, s, fresh):
                        continue
                    source_selected = fresh[0].get("selected")
                    if ingress.is_active_dispatcher(conn, sid) or (source_selected and selected_moved):
                        continue
                    if not _move_tab(conn, exe, sid, state, s["id"], ws["id"], ws_id[target], guarded_move):
                        continue
                budget -= 1
                selected_moved |= bool(source_selected)
                moved.append((sid, state))
                waittab._log(f"lane {sid[:8]} surface={s['id']} {title} -> {target} ({state})")
            _rename_tab(conn, exe, sid, state, s["id"], s.get("title") or "")
            _note(conn, sid, state, now)


# ---------- herdr · Orca · 그 밖 ----------

def _other(conn, sid: str, pid: int, now: float, moved: list) -> None:
    """cmux 밖 세션: herdr 는 workspace 로 옮기고, Orca·tty 는 옮길 수 없어 이름 앞 표시만 (▶ 진행 중 · ✓/✗ 완료)."""
    if waittab.waiting(conn, sid):
        return  # 이름 표시는 waittab 이 맡음
    in_herdr = store.session_in_herdr(conn, sid)
    term = adapters.herdr_terminal(sid) if in_herdr else adapters.terminal_of(pid, sid)
    if (term and term.kind == "cmux") or (in_herdr and term is None):
        return
    last = _last(conn, sid)
    state = lane_for(conn, sid, now, current=last if last in (RUNNING, IDLE, DONE) else None, term=term)
    if state == WAIT and not waittab.enabled(conn):
        return
    name = tab_title(conn, sid, state)
    if term and term.kind == "herdr":
        _herdr(conn, sid, term.id, state, name, now, moved)
        return
    if state == last:
        return
    if term and term.kind == "orca":
        run(["orca", "terminal", "rename", "--terminal", term.id, "--title", name], timeout=TIMEOUT)
    elif term is None and (tty := waittab._tty(pid)):
        waittab._write_title(tty, name)
    _note(conn, sid, state, now)


def _herdr(conn, sid: str, pane_id: str, state: str, name: str, now: float, moved: list) -> None:
    hstate = waittab._herdr_state()
    pane = next((x for x in hstate[2] if x.get("pane_id") == pane_id), None) if hstate else None
    if not pane:
        return
    workspaces, tabs, _ = hstate
    ws = next((w for w in workspaces if w.get("workspace_id") == pane.get("workspace_id")), None)
    tab = next((x for x in tabs if x.get("tab_id") == pane.get("tab_id")), None)
    lanes = names(conn)
    label = ws.get("label") if ws else None
    if not ws or not tab:
        return
    wait_ws = waittab.wait_workspace(conn)
    if label == wait_ws and _last(conn, sid) != WAIT:
        return
    if label != wait_ws and label not in lanes.values():
        return
    target = wait_ws if state == WAIT else lanes[GOAL if goals.orchestrator_goal(conn, sid) else state]
    if label != target:
        if tab.get("pane_count", 1) > 1 or waittab._herdr_viewing(ws, pane):
            return
        dest = next((w for w in workspaces if w.get("label") == target), None)
        args = ["--new-tab", "--workspace", dest["workspace_id"]] if dest else ["--new-workspace", "--label", target]
        if ingress.is_active_dispatcher(conn, sid):
            return
        run(["herdr", "pane", "move", pane_id, *args, "--no-focus"], timeout=TIMEOUT)
        moved.append((sid, state))
        waittab._log(f"lane {sid[:8]} herdr pane={pane_id} {label} -> {target} ({state})")
    if state != _last(conn, sid):
        # 옮기면 pane ID 가 바뀔 수 있어 terminal_id 로 다시 찾음
        fresh = waittab._herdr_state()
        now_pane = next((x for x in fresh[2] if x.get("terminal_id") == pane.get("terminal_id")), None) if fresh else None
        target_pane = (now_pane or pane)["pane_id"]
        run(["herdr", "pane", "rename", target_pane, name], timeout=TIMEOUT)
    _note(conn, sid, state, now)


# ---------- stoner lanes ----------

def _signal_rows(conn, now: float, live=None):
    """(세션 ID, 이름, 상태, 신호) — 살아 있는 세션 가운데 레인이 관리하는 것 (stoner lanes)."""
    from stoner import agents
    live = agents.live_sessions() if live is None else live
    out = []
    for sid in store.live_ids(conn, live):
        if _managed(conn, sid):
            title, surface = conn.execute("SELECT title, cmux_surface FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
            term = adapters.Term("cmux", surface) if surface else None
            sig = signals(conn, sid, now, current=_last(conn, sid), term=term)
            out.append((sid, title or "", _state(sig), sig))
    order = (WAIT, RUNNING, IDLE, DONE)
    return sorted(out, key=lambda r: (order.index(r[2]), r[1]))


def rows(conn, now: float, live=None) -> list[tuple[str, str, str]]:
    return [(sid, title, state) for sid, title, state, _ in _signal_rows(conn, now, live)]


def signals_json(conn, now: float, live=None) -> str:
    """stoner lanes --json: 관리하는 세션마다 판단층 입력(Signals)과 판단 결과 — 다른 판단기를 만들거나 견줄 때 씀."""
    out = []
    for sid, title, state, sig in _signal_rows(conn, now, live):
        out.append({"session_id": sid, "title": title, "state": state, "signals": asdict(sig)})
    return json.dumps(out, ensure_ascii=False, indent=1)


def render(conn, now: float, live=None) -> str:
    lines = [f"{t(LABELS[state]):<6} {sid[:8]}  {title}" for sid, title, state in rows(conn, now, live)]
    return "\n".join(lines) if lines else "-"
