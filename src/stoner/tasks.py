"""사용자 요청 할 일표 (`stoner status` 맨 위 · `stoner task`).

채널로 온 사용자 요청 한 건 = 한 줄. "지금 하고 있는 거 뭐뭐 있어?" 에 dispatcher 가 자기 대화를 뒤지지 않고 답하게 함
(대화가 줄어들어도 남음). LLM 판단 없이 이미 있는 신호로만 만들고 고침:
  - 생김: dispatcher 가 채널 요청을 handoff 로 넘길 때 (`send --kind handoff --ref '#<id>'`, mailbox.verified_channel_request 로
    확인한 사용자 요청만) · dispatcher 가 받은 채널 요청을 accepted·working 으로 ack 할 때 ·
    dispatcher 가 refs 없이 넘긴 handoff (터미널 등 채널 밖에서 받은 요청, 넘긴 dispatcher 를 근거로 함)
  - 생김 (직접 연 세션): 사용자가 터미널에서 직접 연 세션이 실제 작업을 시작했는데 맡은 줄이 없을 때 (add_direct, 감시기 회차).
    이 줄은 세션이 살아 있고 그 세션에 다른 열린 줄이 없는 동안만 열려 있음 (settle_direct). 사람이 고친 줄은 그대로 둠
  - 바뀜: 넘겨받은 세션의 ack (accepted·working → working, completed → done, failed, declined) · 그 handoff 에 대한 답장(note) ·
    `stoner task set` (MCP task) 으로 상태·다음 할 일 직접 지정
  - 선택 대기: 주인 세션에 권한 확인·질문 창이 떠 있거나 질문으로 끝난 글·회신이면 (session_wait, waittab.py) 보일 때 waiting-user 로 바꿔 보임.
    답이 들어가 주인 세션의 새 턴이 시작되면 풀려서 다시 진행 중 (lanes.ask_replies, 감시기 회차가 기록)
  - 멈춤: 진행 중(working)인데 주인 세션의 턴이 끝나고 조용하면 (lanes.view_state) 보일 때 idle 로 바꿔 보임 — 일은 안 끝났는데 멈춘 세션
  - 세션 끝남 · 확인 필요: 주인 세션이 끝났는데 안 닫힌 줄 (저장 상태와 따로 묶어 보임)
  - 오래 조용함: 할 일표도 주인 세션 hook 활동도 N분(task_stale_min) 없으면 표시 (권한·질문 창이 떠 있을 때만 빼고)
  - 보충: 업데이트 뒤 한 번, 줄이 안 생긴 최근 dispatcher handoff 를 채움 (backfill_handoffs)
"""
import json
import sqlite3
from dataclasses import asdict, dataclass, field

from stoner import i18n, lanes, reply_choices, store, waittab

_EN = {
    "진행 중": "running", "리뷰": "review", "내 답 필요": "needs you", "멈춤": "stopped", "다른 세션 대기": "waiting for session",
    "완료": "done", "실패": "failed", "거절됨": "declined",
    "요청 할 일 {open}건 미완료 · 최근 완료 {done}건": "{open} requests open · {done} recently finished",
    "백로그": "backlog",
    "맡길 순서 (보드에서 정함)": "Hand out in this order (set on the board)", "외 {n}건": "{n} more",
    "{days}일째 대기": "waiting for {days} days",
    "메모": "memo", "할 일": "task", "직접 실행": "direct",
    "같은 티켓의 후속 할 일 #{new} 완료 · #{old}도 이어받은 일인지 확인 후 정리":
        "Later task #{new} on the same ticket completed · check if it covered #{old} before closing",
    "승인 대기": "awaiting approval",
    "lease 만료 (재인계 필요)": "lease expired (hand off again)",
    "정리 필요 (failover 켜기 전에 끝난 배정 — 자동 재배정 안 함: 닫거나 새 handoff 에 --supersedes)":
        "needs cleanup (assignments that ended before failover was turned on — not reassigned automatically: close "
        "them, or hand off again with --supersedes)",
    "대체됨 → 할 일 #{new}": "superseded by task #{new}",
    "[stoner] 할 일 #{id} 는 다른 handoff 로 대체됨 ({note}, 새 handoff #{msg}). 이 일을 멈출 것 — "
    "옛 handoff 에 대한 착수·완료 회신은 반영되지 않음.":
        "[stoner] task #{id} was superseded by another handoff ({note}, new handoff #{msg}). Stop working on it — "
        "starting or completing the old handoff is no longer recorded.",
    "대체됨 → handoff {msg}": "superseded by handoff {msg}",
    "후속 지시 #{msg}: {text}": "follow-up #{msg}: {text}",
    "--follow-up 은 handoff 에만": "--follow-up works only with a handoff",
    "--follow-up 은 --supersedes·--reassign 과 같이 못 씀": "--follow-up cannot be combined with --supersedes or --reassign",
    "--follow-up 은 지금 dispatcher 세션에서만 (호출이 그 세션에서 왔는지 확인됨)":
        "--follow-up works only from the current dispatcher session (verified to come from that session)",
    "--follow-up 은 session:<id> 하나에만 (그 세션이 맡은 할 일에 붙임)":
        "--follow-up works only with one session:<id> (it attaches to a task that session holds)",
    "--follow-up: 할 일 #{id} 없음": "--follow-up: no task #{id}",
    "--follow-up: 할 일 #{id} 는 이미 끝남 ({state})": "--follow-up: task #{id} is already finished ({state})",
    "--follow-up: 할 일 #{id} 는 받는 세션이 맡고 있지 않음 (맡은 세션: {owner})":
        "--follow-up: task #{id} is not held by the receiving session (held by: {owner})",
    "--supersedes 는 handoff 에만": "--supersedes works only with a handoff",
    "--supersedes 는 지금 dispatcher 세션에서만 (호출이 그 세션에서 왔는지 확인됨)":
        "--supersedes works only from the current dispatcher session (verified to come from that session)",    "--supersedes: 할 일 #{id} 없음": "--supersedes: no task #{id}",
    "--supersedes: 할 일 #{id} 는 이미 끝남 ({state})": "--supersedes: task #{id} is already finished ({state})",
    "--supersedes: 새 handoff 가 할 일 #{id} 자신을 이어받음 (대체가 아님)":
        "--supersedes: the new handoff continues task #{id} itself (that is not superseding it)",
    "요청 할 일 없음": "no open requests",
    "최근 완료": "recently finished",
    "다음: {text}": "next: {text}", "회신: {text}": "reply: {text}",
    "답 보냄 · 읽기를 기다리는 중": "answer sent · not read yet", "⚠ 답을 {when}째 안 읽음": "⚠ answer unread for {when}",
    "답 읽음": "answer read", "답 읽음 · 다시 시작함": "answer read · working again",
    "{when}째 소식 없음": "no news for {when}", "턴을 안 끝낸 채 {when}째 소식 없음 (오래 도는 명령일 수 있음)":
        "no news for {when} with its turn still open (a command may take long)",
    "거부한 뒤 {when}째 멈춤": "stopped {when} ago, after you denied it", "거부해서 멈춤": "stopped after you denied it", "턴을 끝내고 {when}째 멈춤": "finished its turn {when} ago",
    "{when} 전에 회신함 · 완료 표시 없음": "it replied {when} ago · not marked done", "회신 없음": "no reply yet", "PR #{number} 검토·머지 대기": "PR #{number} in review", "PR #{number} 머지됨 · 완료 표시 없음": "PR #{number} merged · not marked done", "⚠ 세션 끝남": "⚠ session ended",
    "세션 끝남 · 확인 필요": "session ended · check",
    "handoff {id} 없음": "handoff {id} not found",
    "이미 할 일 #{id} 가 그 handoff({handoff})를 맡고 있음": "task #{id} already tracks that handoff ({handoff})",
    "{reason} 대기 {when}": "{reason} wait {when}",
    "권한 확인": "permission", "질문": "question", "질문 글": "question text", "회신 질문": "question in reply", "실행 승인": "run approval", "방금": "just now",
    "{when}까지": "by {when}",
    "할 일 #{id} 없음": "task #{id} not found",
    "세션을 알 수 없음 → --session": "unknown session → use --session",
    "--epoch 필요 (inbox 의 'task #<id> · epoch <n>')": "--epoch required (inbox line 'task #<id> · epoch <n>')",
    "모르는 상태: {state} ({states})": "unknown state: {state} ({states})",
    "바꿀 값 없음 (--state·--next·--owner·--title·--handoff)": "nothing to change (--state, --next, --owner, --title, --handoff)",
    "제목 필요": "title required",
    "이미 할 일 #{id} 가 그 원 메시지({source})를 맡고 있음": "task #{id} already tracks that source message ({source})",
    "할 일 #{id} 는 맡은 세션·dispatcher·터미널에서만 고칠 수 있음": "task #{id} can only be changed by its owner session, the dispatcher, or the terminal",
    "세션이 끝나 자동으로 닫음": "closed automatically: session ended",
    "이 세션의 다른 할 일로 합침": "folded into this session's other task",
    "할 일표에서 아무 변화 없이 이 분 동안 조용하면 표시 (기본 30)":
        "mark a task when it and its session have been quiet this many minutes (default 30)",
}
t = i18n.translator(_EN)

OPEN_STATES = ("waiting-user", "working", "review", "waiting-session")
OWNER_ENDED = "owner-ended"  # 보기 전용: 주인 세션이 끝났는데 안 닫힌 줄 (저장하지 않음)
IDLE = "idle"  # 보기 전용: working 인데 주인 세션이 턴을 끝내고 쉼 (저장하지 않음, lanes.view_state)
VIEW_STATES = ("waiting-user", OWNER_ENDED, IDLE, "working", "review", "waiting-session")
BOARD_STATES = ("waiting-user", IDLE, "working", "review", "backlog")
DONE_STATES = ("done", "failed", "declined")
STATES = OPEN_STATES + DONE_STATES
# 작업 세션 상태 이름(lanes.LABELS)과 맞춤. 사용자가 답할 일은 웹과 같은 말로 (탭 레인 이름은 선택 대기)
LABELS = {"working": "진행 중", "review": "리뷰", "waiting-user": "내 답 필요", IDLE: "멈춤", "waiting-session": "다른 세션 대기",
          OWNER_ENDED: "세션 끝남 · 확인 필요", "backlog": "백로그",
          "done": "완료", "failed": "실패", "declined": "거절됨"}
DONE_MARK = {"done": "✓", "failed": "✗", "declined": "–"}
# handoff ack 상태 → 할 일 상태
ACK_STATE = {"accepted": "working", "working": "working", "completed": "done", "failed": "failed", "declined": "declined"}
TITLE_MAX = 48
NOTE_MAX = 80
RECENT_DONE_SEC = 24 * 3600
RECENT_DONE_MAX = 5
BACKFILL_HOURS = 72
BACKFILL_SETTING = "task_handoff_backfill"  # 보충을 끝낸 표시 (한 번만)
STALE_SETTING = "task_stale_min"
SETTINGS = {STALE_SETTING: ("30", "할 일표에서 아무 변화 없이 이 분 동안 조용하면 표시 (기본 30)")}
COLUMNS = ("id", "source_id", "handoff_id", "channel", "title", "owner", "state", "next_step", "note",
           "created_at", "updated_at", "done_at")


@dataclass
class Task:
    id: int
    source_id: str | None
    handoff_id: str | None
    channel: str | None
    title: str
    owner: str | None
    state: str
    next_step: str | None
    note: str | None
    created_at: float
    updated_at: float
    done_at: float | None


def _one_line(text: str | None, limit: int) -> str:
    line = next((x.strip() for x in (text or "").splitlines() if x.strip()), "")
    return line if len(line) <= limit else line[:limit - 1] + "…"


def _request_title(text: str | None) -> str:
    question = next((line for line in (text or "").splitlines() if line.rstrip().endswith(("?", "？"))), None)
    return _one_line(question or text, TITLE_MAX)


def _row(conn, r) -> Task:
    task = Task(*r)
    if task.owner:
        task.owner = store.resolve_session(conn, task.owner)
    return task


def get(conn: sqlite3.Connection, ref: str | int) -> Task | None:
    """할 일 번호 · 원 채널 메시지 ID(#…) · handoff 메시지 ID 로 찾음."""
    cols = ", ".join(COLUMNS)
    text = str(ref).strip().lstrip("#")
    if text.isdigit():
        r = conn.execute(f"SELECT {cols} FROM task WHERE id = ?", (int(text),)).fetchone()
        if r:
            return _row(conn, r)
    r = conn.execute(f"SELECT {cols} FROM task WHERE source_id = ? OR handoff_id = ? ORDER BY id DESC LIMIT 1",
                     (text, text)).fetchone()
    return _row(conn, r) if r else None


def _finish_fields(state: str, now: float) -> float | None:
    return now if state in DONE_STATES else None


def add(conn: sqlite3.Connection, title: str, now: float, *, owner: str | None = None, state: str = "working",
        source_id: str | None = None, handoff_id: str | None = None, channel: str | None = None,
        next_step: str | None = None, title_origin: str = "manual") -> int:
    """handoff_id 를 주면 그 handoff 의 ack·답장을 따라감 (owner 를 안 주면 handoff 받은 세션)."""
    title = _one_line(title, TITLE_MAX)
    if not title:
        raise ValueError(t("제목 필요"))
    if state not in STATES:
        raise ValueError(t("모르는 상태: {state} ({states})", state=state, states=" · ".join(STATES)))
    if handoff_id:
        handoff_id, to = _check_handoff(conn, handoff_id)
        owner = owner or to
    if owner:
        owner = store.resolve_session(conn, store.expand_session(conn, owner))
    if source_id and (dup := conn.execute("SELECT id FROM task WHERE source_id = ?", (source_id,)).fetchone()):
        raise ValueError(t("이미 할 일 #{id} 가 그 원 메시지({source})를 맡고 있음", id=dup[0], source=source_id))
    cur = conn.execute(
        "INSERT INTO task (source_id, handoff_id, channel, title, owner, state, next_step, created_at, updated_at, "
        "done_at, title_origin) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (source_id, handoff_id, channel, title, owner, state, next_step, now, now, _finish_fields(state, now), title_origin))
    from stoner import assignment
    assignment.sync(conn, cur.lastrowid, now, handoff_id=handoff_id)  # M1b dual-write: handoff 가 있으면 epoch 1
    return cur.lastrowid


def _check_handoff(conn, ref: str, task_id: int | None = None) -> tuple[str, str]:
    """연결할 handoff → (ID, 받은 세션). 세션 앞 handoff 만, 다른 할 일이 이미 맡은 handoff 는 안 됨."""
    mid = ref.strip().lstrip("#")
    row = conn.execute("SELECT id, to_value FROM message WHERE id = ? AND kind = 'handoff' AND to_type = 'session'",
                       (mid,)).fetchone()
    if not row:
        raise ValueError(t("handoff {id} 없음", id=mid))
    dup = conn.execute("SELECT id FROM task WHERE handoff_id = ? AND id IS NOT ?", (mid, task_id)).fetchone()
    if dup:
        raise ValueError(t("이미 할 일 #{id} 가 그 handoff({handoff})를 맡고 있음", id=dup[0], handoff=mid))
    return row[0], row[1]


def _is_dispatcher(conn, sid: str) -> bool:
    from stoner import mailbox
    return mailbox.is_dispatcher(conn, sid)


def update(conn: sqlite3.Connection, ref: str | int, now: float, *, state: str | None = None,
           next_step: str | None = None, owner: str | None = None, title: str | None = None,
           caller: str | None = None, handoff: str | None = None) -> Task:
    """`stoner task set`. next_step 빈 글자("")는 지움. handoff: 이 handoff 의 ack·답장을 따라가게 연결.
    caller: 고치는 세션 (없으면 터미널의 사용자). 세션이면 맡은 세션이나 dispatcher 만 (남의 할 일을 닫지 않게).
    M1b: 배정 기록이 있는 할 일은 마지막 epoch 의 세션만 (지난 배정 세션이면 지금 epoch 를 알리고 거부, assignment.Stale)."""
    from stoner import assignment
    assignment.begin(conn)  # 확인과 쓰기 사이에 다른 프로세스가 배정을 바꾸지 않게
    task = get(conn, ref)
    if not task:
        raise KeyError(t("할 일 #{id} 없음", id=str(ref).lstrip("#")))
    if caller and not _is_dispatcher(conn, caller):
        assignment.fence_task_write(conn, task.id, caller)
        if task.owner and store.resolve_session(conn, caller) != task.owner:
            raise ValueError(t("할 일 #{id} 는 맡은 세션·dispatcher·터미널에서만 고칠 수 있음", id=task.id))
    if state is None and next_step is None and owner is None and title is None and not handoff:
        raise ValueError(t("바꿀 값 없음 (--state·--next·--owner·--title·--handoff)"))
    if state is not None and state not in STATES:
        raise ValueError(t("모르는 상태: {state} ({states})", state=state, states=" · ".join(STATES)))
    if owner:
        owner = store.resolve_session(conn, store.expand_session(conn, owner))
    sets, vals = ["updated_at = ?"], [now]
    if handoff:
        handoff_id, to = _check_handoff(conn, handoff, task.id)
        sets.append("handoff_id = ?")
        vals.append(handoff_id)
        if not owner and not task.owner:
            owner = store.resolve_session(conn, to)
    if state is not None:
        sets += ["state = ?", "done_at = ?", "manual_state_at = ?"]
        vals += [state, _finish_fields(state, now), now]
    if next_step is not None:
        sets.append("next_step = ?")
        vals.append(_one_line(next_step, NOTE_MAX) or None)
    if owner is not None:
        sets.append("owner = ?")
        vals.append(owner or None)
        if title is None and owner != task.owner and not (task.source_id or task.handoff_id):
            sets.append("title_origin = 'manual'")  # 다른 세션에 맡긴 줄은 더는 자동 줄이 아님 (DIRECT_ROW)
    if title is not None and _one_line(title, TITLE_MAX):
        sets.extend(["title = ?", "title_origin = 'manual'"])
        vals.append(_one_line(title, TITLE_MAX))
    conn.execute(f"UPDATE task SET {', '.join(sets)} WHERE id = ?", (*vals, task.id))
    moved = bool(owner and task.owner and owner != store.resolve_session(conn, task.owner))
    if moved:
        _owner_changed(conn, task.id, task.owner, owner, now)
    assignment.sync(conn, task.id, now, handoff_id=handoff_id if handoff else None,
                    reason="owner-changed" if moved else "reassigned")
    return get(conn, task.id)


def heartbeat(conn: sqlite3.Connection, ref: str | int, epoch: int | None, caller: str | None) -> str:
    """`stoner task heartbeat <id> --epoch <n>` (CLI·MCP): the caller's lease on that task/epoch (M1c,
    assignment.heartbeat). Commits on its own; raises Stale·Expired·ValueError·KeyError."""
    from stoner import assignment
    if not caller:
        raise ValueError(t("세션을 알 수 없음 → --session"))
    if epoch is None or str(epoch).strip() == "":
        raise ValueError(t("--epoch 필요 (inbox 의 'task #<id> · epoch <n>')"))
    task = get(conn, ref)
    if not task:
        raise KeyError(t("할 일 #{id} 없음", id=str(ref).lstrip("#")))
    epoch = int(epoch)
    until = assignment.heartbeat(conn, task.id, epoch, caller)
    if until is None and assignment.lease_sec(conn) <= 0:
        return assignment.t("할 일 #{id} epoch {epoch}: lease 꺼져 있음 (assignment_lease_sec=0)", id=task.id, epoch=epoch)
    if until is None:  # backfilled or issued while leases were off: never expires
        return assignment.t("할 일 #{id} epoch {epoch}: lease 없음 (만료 안 됨)", id=task.id, epoch=epoch)
    return assignment.t("할 일 #{id} epoch {epoch}: lease 갱신", id=task.id, epoch=epoch)


def _owner_changed(conn, task_id: int, before: str, after: str, now: float) -> None:
    """M6: 이미 맡은 세션이 있는 할 일의 담당이 다른 세션으로 바뀜 (처음 배정·같은 담당 재지정은 아님)."""
    from stoner import health
    health.observe(conn, health.OWNER_TRANSITION,
                   {"id": f"task:{task_id}@{now!r}", "task": task_id, "from": before, "to": after}, now)


def check_supersedes(conn, kind: str, sender: str, task_ids, lineage: dict[int, str | None] | None) -> list[int]:
    """#265 ②: send --supersedes 의 문 (메시지를 기록하기 전). handoff 만, 지금 dispatcher 가 자기 프로세스 트리에서 부른
    것만 (--reassign 과 같은 확인: ingress.is_active_dispatcher + mailbox.runs_under_session — 발신자 글자·옛 dispatcher
    기록은 근거가 아님, PR #181 리뷰 1). 터미널 사용자는 stoner task set 으로 닫을 수 있어 여기서는 받지 않음.
    쓰기 잠금을 먼저 잡고(assignment.begin) 열린 할 일인지 봄 → 확인과 닫기 사이에 다른 연결이 끝낼 수 없음 (리뷰 6).
    lineage: 부른 쪽이 첫 쓰기 전에 읽어 둔 이 프로세스 계보. 아니면 ValueError → 메시지도 할 일도 그대로."""
    from stoner import assignment, ingress, mailbox
    ids = list(dict.fromkeys(int(str(i).lstrip("#")) for i in task_ids))
    if not ids:
        return []
    if kind != "handoff":
        raise ValueError(t("--supersedes 는 handoff 에만"))
    assignment.begin(conn)
    if not (ingress.is_active_dispatcher(conn, sender)
            and mailbox.runs_under_session(conn, sender, lineage, allow_legacy=True)):
        raise ValueError(t("--supersedes 는 지금 dispatcher 세션에서만 (호출이 그 세션에서 왔는지 확인됨)"))
    for tid in ids:
        row = conn.execute("SELECT state FROM task WHERE id = ?", (tid,)).fetchone()
        if not row:
            raise ValueError(t("--supersedes: 할 일 #{id} 없음", id=tid))
        if row[0] not in OPEN_STATES:
            raise ValueError(t("--supersedes: 할 일 #{id} 는 이미 끝남 ({state})", id=tid, state=row[0]))
    return ids


def _superseded(conn, task_id: int) -> bool:
    """마지막 epoch 가 --supersedes 로 끝난 할 일."""
    return conn.execute("SELECT 1 FROM assignment WHERE task_id = ? AND reason = 'superseded' AND epoch = "
                        "(SELECT MAX(epoch) FROM assignment WHERE task_id = ?)", (task_id, task_id)).fetchone() is not None


def supersede(conn, task_ids: list[int], msg_id: str, now: float) -> None:
    """새 handoff(msg_id)가 옛 할 일을 대체: 옛 할 일은 declined(–, 실패 아님)로 닫고 메모에 대체한 쪽을 남기고, 열린 배정은
    reason 'superseded' 로 끝냄 → lease failover 가 다시 띄우지 않음. 메시지 기록과 같은 트랜잭션."""
    from stoner import assignment
    new = conn.execute("SELECT id FROM task WHERE handoff_id = ?", (msg_id,)).fetchone()
    for tid in task_ids:
        if new and new[0] == tid:
            raise ValueError(t("--supersedes: 새 handoff 가 할 일 #{id} 자신을 이어받음 (대체가 아님)", id=tid))
        note = t("대체됨 → 할 일 #{new}", new=new[0]) if new else t("대체됨 → handoff {msg}", msg=msg_id)
        marks = ",".join("?" * len(OPEN_STATES))
        cur = conn.execute("UPDATE task SET state = 'declined', done_at = ?, manual_state_at = ?, note = ?, updated_at = ? "
                           f"WHERE id = ? AND state IN ({marks})", (now, now, note, now, tid, *OPEN_STATES))
        if cur.rowcount != 1:  # 확인 뒤 끝남: 남의 완료를 덮지 않고 전송 전체를 되돌림 (리뷰 6)
            raise ValueError(t("--supersedes: 할 일 #{id} 는 이미 끝남 ({state})", id=tid, state=conn.execute(
                "SELECT state FROM task WHERE id = ?", (tid,)).fetchone()[0]))
        handoffs = [h for (h,) in conn.execute(
            "SELECT handoff_id FROM assignment WHERE task_id = ? AND ended_at IS NULL AND handoff_id IS NOT NULL "
            "UNION SELECT handoff_id FROM task WHERE id = ? AND handoff_id IS NOT NULL", (tid, tid))]
        owners = {store.resolve_session(conn, s) for (s,) in conn.execute(
            "SELECT session_id FROM assignment WHERE task_id = ? AND ended_at IS NULL", (tid,))}
        assignment._end(conn, tid, now, "superseded")
        _close_superseded_handoffs(conn, tid, handoffs, owners, note, msg_id, now)


def _close_superseded_handoffs(conn, tid: int, handoffs: list[str], owners: set[str], note: str, msg_id: str,
                               now: float) -> None:
    """대체된 할 일의 옛 handoff 를 닫음 (declined) → 수신 hook·inbox 가 더 이상 착수·ack 안내를 하지 않음, 그리고 옛 담당에
    '대체됨, 멈출 것' 알림 (#181 2차 리뷰 2). 같은 트랜잭션."""
    from stoner import mailbox
    if handoffs:
        marks, open_marks = ",".join("?" * len(handoffs)), ",".join("?" * len(mailbox.HANDOFF_OPEN_STATES))
        conn.execute(f"UPDATE message SET state = 'declined' WHERE id IN ({marks}) AND kind = 'handoff' "
                     f"AND state IN ({open_marks})", (*handoffs, *mailbox.HANDOFF_OPEN_STATES))
    for owner in sorted(o for o in owners if o):
        mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=owner, now=now,
                     body=t("[stoner] 할 일 #{id} 는 다른 handoff 로 대체됨 ({note}, 새 handoff #{msg}). 이 일을 멈출 것 — "
                            "옛 handoff 에 대한 착수·완료 회신은 반영되지 않음.", id=tid, note=note, msg=msg_id))


# ---------- 자동 기록 (mailbox.send·ack 에서 부름) ----------

def _channel_request(conn, message_id: str) -> tuple[str, str, str] | None:
    """사용자가 채널로 보낸 요청 메시지 → (채널, 받은 세션, 원문). stoner listen 이 넣은 것만 (inbound 기록이 있음)."""
    row = conn.execute(
        "SELECT i.channel, o.to_value, i.text FROM message o JOIN inbound i ON i.message_id = o.id "
        "WHERE o.id = ? AND o.sender = 'external:' || i.channel AND o.to_type = 'session' AND i.forwarded = 0",
        (message_id,)).fetchone()
    return (row[0], row[1], row[2] or "") if row else None


def check_follow_up(conn, kind: str, sender: str, to_type: str, to_value: str | None, task_id,
                    lineage: dict[int, str | None] | None, *, combined: bool = False) -> int | None:
    """send --follow-up <task> (MCP follow_up): the gate, before the message is written. A dispatcher handoff that is
    a follow-up instruction (stop, a pointer, more detail) for a task the receiving session already holds. Only from
    the current dispatcher in its own process tree (same check as --supersedes), only to the one session that holds
    the open task through its active assignment. Without --follow-up a dispatcher handoff is a new task as before
    (PR #281 review: guessing 'follow-up' from the recipient being busy hid real new work from the board and failover).
    combined: --supersedes or --reassign was also given. Returns the task id; ValueError writes nothing."""
    from stoner import assignment, ingress, mailbox
    if task_id is None:
        return None
    tid = int(str(task_id).lstrip("#"))
    if kind != "handoff":
        raise ValueError(t("--follow-up 은 handoff 에만"))
    if combined:
        raise ValueError(t("--follow-up 은 --supersedes·--reassign 과 같이 못 씀"))
    if to_type != "session" or not to_value:
        raise ValueError(t("--follow-up 은 session:<id> 하나에만 (그 세션이 맡은 할 일에 붙임)"))
    assignment.begin(conn)
    if not (ingress.is_active_dispatcher(conn, sender)
            and mailbox.runs_under_session(conn, sender, lineage, allow_legacy=True)):
        raise ValueError(t("--follow-up 은 지금 dispatcher 세션에서만 (호출이 그 세션에서 왔는지 확인됨)"))
    row = conn.execute("SELECT state FROM task WHERE id = ?", (tid,)).fetchone()
    if not row:
        raise ValueError(t("--follow-up: 할 일 #{id} 없음", id=tid))
    if row[0] not in OPEN_STATES:
        raise ValueError(t("--follow-up: 할 일 #{id} 는 이미 끝남 ({state})", id=tid, state=row[0]))
    held = conn.execute("SELECT session_id FROM assignment WHERE task_id = ? AND ended_at IS NULL", (tid,)).fetchone()
    me = store.resolve_session(conn, to_value)
    if not held or store.resolve_session(conn, held[0]) != me:
        raise ValueError(t("--follow-up: 할 일 #{id} 는 받는 세션이 맡고 있지 않음 (맡은 세션: {owner})",
                           id=tid, owner=held[0][:8] if held else "-"))
    return tid


def attach_follow_up(conn, task_id: int, msg_id: str, subject: str | None, body: str, now: float) -> None:
    """A checked follow-up handoff (check_follow_up) joins its task: no task row, no assignment, no lease of its own,
    so failover never launches a session for it (12-12: a 'stop' handoff became task #845 and launched a new session)
    and the holder's PostToolUse renewal keeps working (holdings == 1). task_followup keeps every follow-up (history,
    and what oprequest._taken reads); the note gets the newest in front of the earlier ones (not overwritten)."""
    conn.execute("INSERT OR IGNORE INTO task_followup (message_id, task_id, created_at) VALUES (?, ?, ?)",
                 (msg_id, task_id, now))
    prev = conn.execute("SELECT note FROM task WHERE id = ?", (task_id,)).fetchone()
    new = _one_line(t("후속 지시 #{msg}: {text}", msg=msg_id, text=subject or body), NOTE_MAX)
    note = _one_line(f"{new} · {prev[0]}", NOTE_MAX) if prev and prev[0] else new
    conn.execute("UPDATE task SET note = ?, updated_at = ? WHERE id = ?", (note, now, task_id))


def follow_up_of(conn, message_id: str) -> int | None:
    """The task a follow-up handoff joined (attach_follow_up), or None."""
    try:
        row = conn.execute("SELECT task_id FROM task_followup WHERE message_id = ?", (message_id,)).fetchone()
    except sqlite3.OperationalError:  # ledger not upgraded yet
        return None
    return row[0] if row else None


def on_send(conn: sqlite3.Connection, msg_id: str, *, kind: str, sender: str, to_type: str, to_value: str | None,
            refs, reply_to: str | None, subject: str | None, body: str, now: float, reassign: bool = False,
            follow_up: int | None = None) -> None:
    """reassign: a handoff citing a channel request whose task another session still holds live takes that task
    over only with it; otherwise the handoff is a separate job and gets its own task row (no source_id).
    follow_up: the task a checked --follow-up handoff joins (check_follow_up): no task row of its own."""
    if follow_up is not None and kind == "handoff":
        attach_follow_up(conn, follow_up, msg_id, subject, body, now)
        return
    if kind == "handoff" and refs:
        from stoner import mailbox
        req = mailbox.verified_channel_request(conn, kind, sender, list(refs))
        if not req:
            from stoner import top_message
            if (to_type == "session" and mailbox.is_dispatcher(conn, sender)
                    and not conn.execute("SELECT 1 FROM message_unverified_sender WHERE message_id=?", (msg_id,)).fetchone()
                    and top_message.referenced_dispatch(conn, sender, refs)):
                # One request can have several concurrent owners. Each handoff has its own task/lease.
                add(conn, subject or body, now, owner=to_value, handoff_id=msg_id, title_origin="subject" if subject else "auto")
            elif to_type == "session" and mailbox.verified_terminal_request(conn, kind, sender, list(refs)):
                # dispatcher 터미널 입력을 근거로 단 handoff: refs 없이 넘긴 것과 같이 새 줄
                add(conn, subject or body, now, owner=to_value, handoff_id=msg_id,
                    title_origin="subject" if subject else "auto")
            return
        channel, source_id, text = req
        owner = to_value if to_type == "session" else None
        title = subject or _request_title(text) or _one_line(body, TITLE_MAX)
        title_origin = "subject" if subject else "auto"
        row = conn.execute("SELECT id, title, title_origin, owner FROM task WHERE source_id = ?", (source_id,)).fetchone()
        from stoner import assignment
        # reassign 은 mailbox.check_reassign 을 지난 것 (현재 dispatcher·받는 세션 하나). 받는 세션이 없으면 넘겨받지 않음
        if row and not (reassign and owner) and assignment.held_live_by_other(conn, row[0], owner, now):
            # 같은 사용자 원문(승인)을 근거로 단 다른 일: 살아 있는 배정을 뺏지 않고 따로 한 줄 (넘겨받기는 --reassign)
            add(conn, subject or _one_line(body, TITLE_MAX), now, owner=owner, handoff_id=msg_id, channel=channel,
                title_origin="subject" if subject else "auto")
        elif row:
            task_id, saved_title, saved_origin, saved_owner = row
            if saved_origin in (None, "manual") or (saved_origin == "subject" and not subject):
                title, title_origin = saved_title, saved_origin
            conn.execute("UPDATE task SET handoff_id = ?, owner = ?, state = 'working', done_at = NULL, "
                         "manual_state_at = NULL, title = ?, title_origin = ?, note = NULL, updated_at = ? WHERE id = ?",
                         (msg_id, owner, _one_line(title, TITLE_MAX), title_origin, now, task_id))
            if owner and saved_owner and store.resolve_session(conn, owner) != store.resolve_session(conn, saved_owner):
                _owner_changed(conn, task_id, saved_owner, owner, now)
            # M1b dual-write: 다시 넘긴 handoff → 지난 epoch 끝내고 다음 epoch
            assignment.sync(conn, task_id, now, handoff_id=msg_id)
        else:
            add(conn, title, now, owner=owner, source_id=source_id, handoff_id=msg_id, channel=channel,
                title_origin=title_origin)
    elif kind == "handoff" and to_type == "session" and _is_dispatcher(conn, sender):
        # 터미널 등 채널 밖에서 받은 요청: dispatcher 가 넘긴 handoff 만 (다른 세션은 사용자 요청을 만들 수 없게)
        add(conn, subject or body, now, owner=to_value, handoff_id=msg_id, title_origin="subject" if subject else "auto")
    elif kind == "reply" and reply_to:
        note = _one_line(body, NOTE_MAX)
        me = store.resolve_session(conn, sender)
        row = conn.execute("SELECT id, owner FROM task WHERE handoff_id = ?", (reply_to,)).fetchone()
        if row and _superseded(conn, row[0]):
            return  # 대체된 할 일: 옛 담당의 회신이 '대체됨 → 할 일 #N' 메모를 덮지 않음 (#181 2차 리뷰 2)
        if row and row[1] and store.resolve_session(conn, row[1]) == me:
            conn.execute("UPDATE task SET note = ?, updated_at = ? WHERE id = ?", (note, now, row[0]))
        elif _is_dispatcher(conn, sender):
            conn.execute("UPDATE task SET note = ?, updated_at = ? WHERE source_id = ? AND handoff_id IS NULL",
                         (note, now, reply_to))


def on_ack(conn: sqlite3.Connection, message_id: str, session_id: str, state: str | None, now: float) -> None:
    mapped = ACK_STATE.get(state or "")
    if not mapped:
        return
    from stoner import assignment
    me = store.resolve_session(conn, session_id)
    done_at = _finish_fields(mapped, now)
    row = conn.execute("SELECT id, owner FROM task WHERE handoff_id = ?", (message_id,)).fetchone()
    if row:
        if _superseded(conn, row[0]):
            return  # --supersedes 로 닫힌 할 일: 옛 담당의 늦은 accepted·completed 가 다시 열거나 덮지 않음 (#181 리뷰 5)
        if row[1] is None or store.resolve_session(conn, row[1]) == me:
            conn.execute("UPDATE task SET state = ?, done_at = ?, updated_at = ? WHERE id = ?",
                         (mapped, done_at, now, row[0]))
            assignment.sync(conn, row[0], now)  # 완료·실패·거절 → 배정 끝냄, 끝난 일을 다시 받으면 새 epoch
        return
    req = _channel_request(conn, message_id)
    if not req or store.resolve_session(conn, req[1]) != me:
        return
    task = get(conn, message_id)
    if task and task.source_id == message_id:
        # 다른 세션에 넘긴 요청은 넘겨받은 세션의 ack 로만 끝남 (dispatcher 가 받은 메시지를 completed 로 닫아도 그대로)
        if task.handoff_id is None:
            conn.execute("UPDATE task SET state = ?, done_at = ?, updated_at = ? WHERE id = ?",
                         (mapped, done_at, now, task.id))
    elif mapped == "working":
        add(conn, _request_title(req[2]), now, owner=me, source_id=message_id, channel=req[0], title_origin="auto")


# add_direct 가 만든 뒤 사람이나 dispatcher 가 손대지 않은 줄 (t = task). 제목·상태·담당·다음 할 일을 고치면 빠짐
DIRECT_ROW = ("t.source_id IS NULL AND t.handoff_id IS NULL AND t.title_origin IS 'auto' AND t.manual_state_at IS NULL "
              "AND t.next_step IS NULL AND NOT EXISTS (SELECT 1 FROM assignment a WHERE a.task_id = t.id)")


def _direct_changes(conn, owner: str | None = None) -> list[tuple[int, str | None]]:
    """상태를 바꿀 자동 줄 (번호, 닫는 이유 또는 다시 열면 None). 세션이 살아 있고 그 세션에 다른 열린 줄이 없을 때만 열림."""
    marks = ",".join("?" * len(OPEN_STATES))
    rows = conn.execute(
        f"SELECT t.id, t.done_at, s.agent, s.pid, s.ended_at, EXISTS (SELECT 1 FROM task o WHERE o.owner = t.owner "
        f"AND o.id != t.id AND o.state IN ({marks}) AND (o.id > t.id OR NOT (o.source_id IS NULL AND o.handoff_id IS NULL "
        "AND o.title_origin IS 'auto'))) FROM task t JOIN agent_session s ON s.session_id = t.owner "
        f"WHERE {DIRECT_ROW} AND s.continued_in IS NULL AND (t.done_at IS NULL OR s.ended_at IS NULL) "
        "AND (? IS NULL OR t.owner = ?) ORDER BY t.id DESC", (*OPEN_STATES, owner, owner)).fetchall()
    out = []
    for tid, done_at, agent, pid, ended_at, other in rows:
        # Codex 는 데몬 pid 를 같이 써서 종료 기록만 봄 (_view_row 와 같음)
        ended = ended_at is not None or (agent != "codex" and bool(pid) and not store._alive(pid))
        why = t("세션이 끝나 자동으로 닫음") if ended else t("이 세션의 다른 할 일로 합침") if other else None
        if (why is None) == (done_at is not None):
            out.append((tid, why))
    return out


def settle_direct(conn: sqlite3.Connection, now: float, owner: str | None = None) -> int:
    """자동 줄을 규칙에 맞게 닫거나 다시 엶 (부른 쪽 트랜잭션). 바꾼 수.
    handoff 가 없어 ack 로 닫힐 수 없는 줄이라 그대로 두면 '세션 끝남' 으로 쌓이고, handoff 를 받으면 한 세션에 두 줄이 됨."""
    owner = store.resolve_session(conn, owner) if owner else None
    changes = _direct_changes(conn, owner)
    for tid, why in changes:
        conn.execute("UPDATE task SET state = ?, done_at = ?, note = ?, updated_at = ? WHERE id = ?",
                     ("done" if why else "working", now if why else None, why, now, tid))
    return len(changes)


def settle_direct_round(conn: sqlite3.Connection, now: float) -> int:
    """감시기 회차. 바꿀 줄이 있을 때만 쓰기 잠금을 잡고 다시 봄."""
    from stoner import assignment
    if not _direct_changes(conn):
        return 0
    with conn:
        assignment.begin(conn)
        return settle_direct(conn, now)


def _direct_candidates(conn) -> list[tuple[str, str]]:
    """할 일 줄을 새로 만들 직접 연 세션 (ID, 에이전트)."""
    rows = conn.execute(
        "SELECT session_id, agent, pid FROM agent_session s WHERE work_at IS NOT NULL AND last_prompt_at IS NOT NULL "
        "AND ended_at IS NULL AND continued_in IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM spawned_work w WHERE w.session_id = s.session_id) ORDER BY work_at").fetchall()
    # Codex 대화들은 데몬 pid 하나를 같이 씀 → pid 로는 못 봄 (_view_row 와 같음)
    rows = [(sid, agent) for sid, agent, pid in rows if agent == "codex" or not pid or store._alive(pid)]
    if not rows:
        return []
    # 끝난 줄·다른 세션에 넘긴 줄도 셈: 닫은 일이 다시 올라오지 않게
    held = {store.resolve_session(conn, sid) for (sid,) in conn.execute(
        "SELECT owner FROM task WHERE owner IS NOT NULL UNION SELECT session_id FROM assignment")}
    rows = [(sid, agent) for sid, agent in rows if sid not in held and not _is_dispatcher(conn, sid)]
    if not rows:
        return []
    from stoner import ingress
    former = ingress.former_dispatchers(conn)
    return [(sid, agent) for sid, agent in rows if sid not in former]


def _direct_title(sid: str, agent: str) -> str | None:
    """대화 기록에서 읽은 줄 제목 (비밀값 가림). 아직 없거나 못 읽으면 None → 다음 회차에 다시 봄."""
    from stoner import runask, titles
    try:
        title = titles.meta_for(sid, agent)[0] or titles.first_prompt(sid, agent)
        return runask.mask(title) if title and title.strip() else None
    except Exception:  # 읽을 수 없거나 깨진 기록 하나가 다른 세션의 줄까지 막지 않게
        return None


def add_direct(conn: sqlite3.Connection, now: float) -> int:
    """사용자가 직접 연 세션이 실제 작업(도구 사용 또는 확인된 dispatcher 대상 보고)을 시작하면 할 일 한 줄 (감시기 회차). 만든 수.
    한 세션에 한 번만: 상태와 상관없이 그 세션의 줄이 있으면 안 만듦. 제목을 아직 모르면 다음 회차에."""
    from stoner import assignment
    found = [(sid, _direct_title(sid, agent)) for sid, agent in _direct_candidates(conn)]  # 대화 기록은 쓰기 잠금 밖에서 읽음
    found = [(sid, title) for sid, title in found if title]
    if not found:
        return 0
    with conn:
        assignment.begin(conn)
        still = {sid for sid, _ in _direct_candidates(conn)}  # 읽는 동안 다른 프로세스가 줄을 만들었을 수 있음
        found = [f for f in found if f[0] in still]
        for sid, title in found:
            add(conn, title, now, owner=sid, title_origin="auto")
    return len(found)


def backfill_handoffs(conn: sqlite3.Connection, now: float) -> int:
    """업데이트 뒤 한 번: 최근 BACKFILL_HOURS 동안 dispatcher 가 넘겼는데 할 일 줄에 안 이어진 handoff 를 채움 (채운 수).
    dispatcher 판정이 이어진 세션을 못 알아보던 동안(#30·#33 이전) on_send 가 건너뛴 것.
      - 채널 요청 refs 가 있으면 on_send 와 같이 원 요청 줄에 이음 (그 줄에 아직 handoff 가 없을 때만)
      - 손으로 넣은 줄(handoff·원 메시지 없음)이 같은 세션 앞이면 그 줄보다 먼저 넘긴 가장 늦은 handoff 를 그 줄에 이음
      - 나머지는 새 줄 (ack 상태를 따름)
    판정은 지금 기록 기준 (그 사이 dispatcher 가 바뀌었으면 지금 dispatcher 로 이어진 세션만)."""
    if store.get_setting(conn, BACKFILL_SETTING, ""):
        return 0
    from stoner import mailbox
    rows = conn.execute(
        "SELECT m.id, m.sender, m.to_value, m.refs, m.subject, m.body, m.created_at, m.state, m.state_ack_at "
        "FROM message m WHERE m.kind = 'handoff' AND m.to_type = 'session' AND m.created_at >= ? "
        "AND NOT EXISTS (SELECT 1 FROM task t WHERE t.handoff_id = m.id) ORDER BY m.created_at, m.rowid",
        (now - BACKFILL_HOURS * 3600,)).fetchall()
    manual = conn.execute("SELECT id, owner, created_at FROM task WHERE handoff_id IS NULL AND source_id IS NULL "
                          "AND owner IS NOT NULL").fetchall()
    filled = 0
    pending = []
    for mid, sender, to, refs, subject, body, created, state, ack_at in rows:
        if not _is_dispatcher(conn, sender):
            continue
        refs = json.loads(refs or "[]")
        if refs:
            req = mailbox.verified_channel_request(conn, "handoff", sender, refs)
            if req:
                cur = conn.execute("UPDATE task SET handoff_id = ?, owner = ?, updated_at = MAX(updated_at, ?) "
                                   "WHERE source_id = ? AND handoff_id IS NULL", (mid, to, created, req[1]))
                filled += cur.rowcount
            continue  # 원 요청이 없거나 다른 handoff 를 잇는 후속 지시: 새 줄을 안 만듦 (on_send 와 같음)
        pending.append((mid, store.resolve_session(conn, to), subject, body, created, state, ack_at))
    linked = set()
    for tid, owner, task_at in manual:
        owner = store.resolve_session(conn, owner)
        before = [p for p in pending if p[1] == owner and p[4] <= task_at and p[0] not in linked]
        if before:
            mid = before[-1][0]
            conn.execute("UPDATE task SET handoff_id = ? WHERE id = ?", (mid, tid))
            linked.add(mid)
            filled += 1
    for mid, owner, subject, body, created, state, ack_at in pending:
        if mid in linked:
            continue
        mapped = ACK_STATE.get(state or "", "working")
        tid = add(conn, subject or body, created, owner=owner, handoff_id=mid,
                  title_origin="subject" if subject else "auto")
        if mapped != "working":
            at = ack_at or created
            conn.execute("UPDATE task SET state = ?, done_at = ?, updated_at = ? WHERE id = ?",
                         (mapped, _finish_fields(mapped, at), at, tid))
            from stoner import assignment
            assignment.sync(conn, tid, at)
        filled += 1
    store.set_setting(conn, BACKFILL_SETTING, str(now))
    return filled


# ---------- 보기 ----------

@dataclass
class Stop:
    """왜 멈춰 보이는지. 목록에 '멈춤' 만 있으면 끝난 일인지 막힌 일인지 하나씩 열어 봐야 했음."""
    ended: float | None = None    # 턴을 끝낸 시각 (None 이면 턴을 안 끝냄. 오래 조용하면 그래도 '멈춤' 으로 봄, lanes.judge)
    refused: bool = False         # 사용자가 권한 확인을 거부해서 멈춤
    asked: bool = False           # 누가 맡긴 일이라 회신이 있을 일
    replied: float | None = None  # 그 요청에 마지막으로 회신한 시각
    merged: int | None = None     # 이 일을 맡은 뒤 연 PR 이 모두 끝났고 머지됐으면 그 번호


@dataclass
class Row:
    task: Task
    shown_state: str          # 주인 세션이 사용자 응답을 기다리면 waiting-user, 끝났으면 owner-ended
    wait_reason: str | None
    wait_since: float | None
    quiet_since: float | None  # 오래 조용하면 마지막 활동 시각
    owner_ended: bool
    owner_title: str | None
    reply: str | None
    done_by: float | None = None
    tags: list[str] = field(default_factory=list)  # 할 일 태그 (task_tag)
    choices: dict | None = None
    answer: object | None = None  # 이 일의 질문에 사용자가 마지막으로 보낸 답 (answers.Answer)
    stopped: "Stop | None" = None  # shown_state 가 IDLE 일 때, 또는 턴이 도는데 조용할 때
    open_pr: int | None = None  # 끝난 일을 하는 동안 연 PR 이 아직 열려 있으면 그 번호 (보드의 '검토·머지 대기')
    active_at: float | None = None  # 열린 할 일의 마지막 활동 (할 일 변경·맡은 세션 활동 중 늦은 쪽). 조용 판정과 같은 시각

    @property
    def latest_completion(self) -> float | None:
        return self.done_by if self.done_by is not None else self.task.done_at


def stale_sec(conn) -> float:
    try:
        return max(1.0, float(store.get_setting(conn, STALE_SETTING, SETTINGS[STALE_SETTING][0]))) * 60
    except ValueError:
        return float(SETTINGS[STALE_SETTING][0]) * 60


_VIEW_SQL = (
    "SELECT " + ", ".join("t." + c for c in COLUMNS) +
    ", h.state, h.to_value, h.state_ack_at, h.created_at, t.manual_state_at FROM task t "
    "LEFT JOIN message h ON h.id = t.handoff_id AND h.kind = 'handoff' AND h.to_type = 'session' "
)


# 배정과 그 후속 지시에 맡은 세션이 보낸 회신. 사용자가 그 질문에 답한 글에 온 회신까지: 빼면 답한 뒤에도 옛 질문이 '마지막 회신' 이었음.
# CROSS JOIN·+ 는 답장 색인(idx_message_reply_to)으로 찾게 함: 없으면 SQLite 가 할 일마다 message 전체를 두세 번 훑어 top 갱신이 3초였음
_REPLIES = ("WITH root(id) AS (SELECT ?1 UNION SELECT f.message_id FROM task t CROSS JOIN task_followup f ON f.task_id = t.id WHERE t.handoff_id = ?1), "
            "asked(id) AS (SELECT id FROM root UNION SELECT m.id FROM root CROSS JOIN message m ON m.reply_to = root.id WHERE +m.kind = 'reply' AND +m.sender = ?2), "
            "told(id) AS (SELECT id FROM root UNION SELECT m.id FROM asked CROSS JOIN message m ON m.reply_to = asked.id WHERE +m.sender = 'user' AND m.to_value = ?2) "
            "SELECT {column} FROM told CROSS JOIN message m ON m.reply_to = told.id WHERE +m.kind = 'reply' AND +m.sender = ?2 "
            "ORDER BY m.created_at DESC, m.rowid DESC LIMIT 1")


def _reply(conn, task: Task) -> str | None:
    # A delegated request can share its source thread with unrelated dispatcher updates.
    if task.handoff_id:
        reply = conn.execute(_REPLIES.format(column="m.body"), (task.handoff_id, task.owner)).fetchone()
        return reply[0] if reply else None
    if task.source_id:
        from stoner import mailbox
        reply = conn.execute(
            f"SELECT body FROM message WHERE kind = 'reply' AND reply_to = ? "
            f"AND (sender = ? OR sender IN ({mailbox.DISPATCHERS})) "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1", (task.source_id, task.owner),
        ).fetchone()
        if reply:
            return reply[0]
    return task.note


def _legacy_done_by(conn, task: Task, handoff_at: float) -> float | None:
    # A legacy edit after assignment could be a manual reopen. Recover only
    # untouched assignments. A read ACK can put an upper bound on completion.
    if task.state != "working" or task.updated_at != handoff_at:
        return None
    row = conn.execute(
        "SELECT acked_at FROM delivery WHERE message_id = ? AND session_id = ? "
        "AND delivered_at >= ? AND acked_at >= delivered_at",
        (task.handoff_id, task.owner, handoff_at),
    ).fetchone()
    return row[0] if row else None


def _effective_task(conn, record) -> tuple[Task, float | None]:
    values = record[:len(COLUMNS)]
    task = Task(*values)
    saved_owner = task.owner
    if saved_owner:
        task.owner = store.resolve_session(conn, saved_owner)
    handoff_state, recipient, ack_at, handoff_at, manual_state_at = record[len(COLUMNS):]
    mapped = ACK_STATE.get(handoff_state)
    done_by = None
    if (task.state in OPEN_STATES and mapped in DONE_STATES and task.owner and recipient
            and store.resolve_session(conn, recipient) == task.owner):
        if ack_at is not None and (manual_state_at is None or ack_at > manual_state_at):
            task.state = mapped
            task.done_at = ack_at
            task.updated_at = max(task.updated_at, ack_at)
        elif ack_at is None and manual_state_at is None and saved_owner != task.owner:
            done_by = _legacy_done_by(conn, task, handoff_at)
            if done_by is not None:
                task.state = mapped
    return task, done_by


def open_for_session(conn: sqlite3.Connection, sid: str) -> list[Task]:
    """Assigned requests that are still open, with the same ACK and manual-state rules as the board."""
    marks = ",".join("?" * len(OPEN_STATES))
    rows = conn.execute(_VIEW_SQL + f"WHERE t.owner = ? AND t.state IN ({marks})", (sid, *OPEN_STATES)).fetchall()
    return [task for task, _ in (_effective_task(conn, record) for record in rows) if task.state in OPEN_STATES]


def has_open_for_session(conn: sqlite3.Connection, sid: str) -> bool:
    return bool(open_for_session(conn, sid))


def unfinished(conn: sqlite3.Connection, sid: str, now: float) -> list[str]:
    """What the session has not finished: open requests on the board, and open handoffs that the board never tracked.
    A tracked handoff follows the board, because its message stays 'accepted' after the work is closed or reassigned there."""
    ids = [task.handoff_id or str(task.id) for task in open_for_session(conn, sid)]
    ids += [r[0] for r in conn.execute(
        "SELECT id FROM message m WHERE to_type = 'session' AND to_value = ? AND kind = 'handoff' "
        "AND state IN ('submitted', 'accepted', 'working') AND (expires_at IS NULL OR expires_at > ?) "
        "AND NOT EXISTS (SELECT 1 FROM task WHERE handoff_id = m.id) "
        "AND NOT EXISTS (SELECT 1 FROM assignment WHERE handoff_id = m.id) "
        "AND NOT EXISTS (SELECT 1 FROM task_followup WHERE message_id = m.id) ORDER BY created_at", (sid, now))]
    return list(dict.fromkeys(ids))


def _waiting_choices(conn, task, reason, reply_id, tool_id, prompt_at, *, web):
    from_reply = reason == lanes.REPLY_REASON and reply_id
    from_tool = reason == "question" and tool_id and not web
    if not task.handoff_id or not (from_reply or from_tool):
        return None
    assigned_at = conn.execute("SELECT max(assigned_at) FROM assignment WHERE task_id = ?", (task.id,)).fetchone()[0]
    since = max(assigned_at or 0, prompt_at or 0)
    if from_reply:
        row = conn.execute(
            "SELECT id, sender, reply_choices FROM message WHERE kind = 'reply' AND reply_to = ? "
            "AND created_at >= ? AND sender IN (?, (SELECT sender FROM message WHERE id = ?)) "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1", (task.handoff_id, since, task.owner, reply_id),
        ).fetchone()
        if row and row[0] == reply_id and store.resolve_session(conn, row[1]) == task.owner:
            choices = reply_choices.load(row[2])
            if choices and (not web or choices["show_on_web"]):
                return choices
    else:
        from stoner import remote
        rows = remote._rows(conn, "session_id = ? AND wait_key = ? AND kind = 'choice' "
                            "ORDER BY created_at DESC, rowid DESC LIMIT 1", (task.owner, tool_id))
        if rows:
            ask = rows[0]
            if (ask["choice_request"] == task.handoff_id and ask["options"] and not ask["truncated"]
                    and (ask["origin_at"] or ask["created_at"]) >= since
                    and not ask["danger"] and ask["state"] in ("recorded", "queued", "forwarded", "posting", "sent")
                    and not remote._moved_on(conn, ask)):
                return {"question": ask["summary"],
                        "options": [{"label": label} for label in json.loads(ask["options"])]}
    return None


def _answers(conn, now: float, task_id: int | None = None) -> dict:
    from stoner import answers
    return {answer.task: answer for answer in answers.recent(conn, now, task_id) if answer.task is not None}


def answer_label(row: "Row", now: float) -> str:
    """답한 뒤 그 일이 어떻게 되는지 한 줄 (answers.recent). 다른 대기가 떠 있거나 보일 것이 없으면 빈 글."""
    if not row.answer or row.wait_reason or row.owner_ended:
        return ""
    return {"sent": t("답 보냄 · 읽기를 기다리는 중"), "late": t("⚠ 답을 {when}째 안 읽음", when=_dur(now - row.answer.sent)),
            "read": t("답 읽음"), "working": t("답 읽음 · 다시 시작함")}.get(row.answer.stage, "")


RUN_WAIT = "run"  # wait_reason: 이 세션이 낸 실행·작업 요청이 사용자 승인을 기다림


def current(conn, sid: str) -> int | None:
    """세션이 지금 하는 일: 마지막에 바뀐 열린 할 일 (웹에서 보낸 답·말의 기록에 적는 이름)."""
    return next(iter(conn.execute(
        f"SELECT id FROM task WHERE owner = ? AND state IN ({','.join('?' * len(OPEN_STATES))}) ORDER BY updated_at DESC, id DESC LIMIT 1",
        (sid, *OPEN_STATES)).fetchone() or ()), None)


def question_since(conn, sid, now: float) -> float | None:
    """채널에 올린 글 질문이 아직 답을 기다리면 그 시각 (웹 '내 응답' 과 같은 조건, top_web_data._open_asks).
    디스패처의 질문은 어느 할 일의 것인지 모름 → approval_since 처럼 할 일에는 표시하지 않음."""
    from stoner import mailbox, remote
    return next((at for token, at in conn.execute(
        "SELECT token, created_at FROM remote_ask WHERE session_id = ? AND state IN ('sent', 'forwarded') AND kind = 'question' "
        "AND answered_at IS NULL AND created_at >= ? ORDER BY created_at", (sid, now - remote.QUESTION_TTL))
        if not remote.went_on(conn, sid, at) and not mailbox.is_dispatcher(conn, sid)), None)


def approval_since(conn, sid, now: float) -> float | None:
    """세션(이어지기 전 세션 포함)이 낸 요청 중 승인을 가장 오래 기다린 것의 시각 (웹 '내 응답' 의 _run_requests 와 같은 조건).
    디스패처는 여러 일을 들고 있어 어느 일의 요청인지 모름 → 보드처럼 할 일에는 표시하지 않음."""
    waiting = conn.execute(
        "SELECT COALESCE(announced_at, created_at), requester FROM user_run WHERE state = 'announced' AND expires_at > ?1 "
        "UNION ALL SELECT created_at, requester FROM operation_request WHERE state = 'presented' AND expires_at > ?1", (now,)).fetchall()
    from stoner import mailbox
    found = [at for at, requester in waiting if sid in (requester, store.resolve_session(conn, requester))]
    return min(found) if found and not mailbox.is_dispatcher(conn, sid) else None


def quiet_label(row: "Row", now: float) -> str:
    """멈췄거나 오래 소식이 없는 까닭, 끝난 일이면 남은 PR 한 줄. 아는 것만 적음: 끝난 일인지는 완료 표시가 없으면 모름."""
    if row.open_pr:
        return t("PR #{number} 검토·머지 대기", number=row.open_pr)
    stop, mark = row.stopped, "⚠ " if row.quiet_since is not None else ""
    if row.shown_state == IDLE and stop and stop.ended:
        said = [t(("거부한 뒤 {when}째 멈춤" if now - stop.ended >= 60 else "거부해서 멈춤") if stop.refused else "턴을 끝내고 {when}째 멈춤", when=_dur(now - stop.ended))]
        if stop.merged:
            said.append(t("PR #{number} 머지됨 · 완료 표시 없음", number=stop.merged))
        elif stop.replied:
            said.append(t("{when} 전에 회신함 · 완료 표시 없음", when=_dur(now - stop.replied)))
        elif stop.asked and not stop.refused:
            said.append(t("회신 없음"))
        return mark + " · ".join(said)
    if stop and row.active_at and (mark or row.shown_state == IDLE):
        return mark + t("턴을 안 끝낸 채 {when}째 소식 없음 (오래 도는 명령일 수 있음)", when=_dur(now - row.active_at))
    return mark and mark + t("{when}째 소식 없음", when=_dur(now - row.quiet_since))


def _stop(conn, task: Task, state: str, given, now: float) -> Stop | None:
    if state not in ("working", IDLE):
        return None
    refused = bool(given and given["refused"])
    began, ended, _ = lanes._turn(conn, task.owner)
    if not refused and (not began or began > (ended or 0)):  # 턴 기록이 없는 세션은 도는지 모름
        return Stop() if began else None
    asked = task.handoff_id or task.source_id
    replied = conn.execute(_REPLIES.format(column="m.created_at"), (asked, task.owner)).fetchone() if asked else None
    # 맡은 세션이 다른 열린 일도 들고 있으면 어느 일의 PR 인지 모름
    prs = conn.execute("SELECT p.state, p.number FROM session_pr sp JOIN pull_request p ON p.url = sp.url WHERE sp.session_id = ? AND sp.created_at >= ? "
                       "AND 1 = (SELECT COUNT(*) FROM task WHERE owner = sp.session_id AND done_at IS NULL) ORDER BY sp.created_at DESC",
                       (task.owner, task.created_at)).fetchall()
    merged = next((number for pr, number in prs if pr == "MERGED"), None) if not any(pr == "OPEN" for pr, _ in prs) else None
    return Stop(given["at"] if refused else ended, refused, bool(asked), replied and replied[0], merged)


def _noted(conn, task: Task) -> str | None:
    """마지막 회신. 할 일의 메모 자리에도 한 줄로 넣음."""
    reply = _reply(conn, task)
    task.note = _one_line(reply, NOTE_MAX) or None
    return reply


def _with_reply(conn, row: Row) -> Row:
    """끝난 일의 마지막 회신. 하루에 수백 건이 끝나는데 목록은 몇 건만 보여, 보일 줄을 고른 뒤에 찾음."""
    if row.task.state in DONE_STATES:
        row.reply = _noted(conn, row.task)
    return row


def _view_row(conn, record, now: float, quiet_after: float, *, include_reply: bool = True, answer=None) -> Row:
    task, done_by = _effective_task(conn, record)
    reply = _noted(conn, task) if include_reply and task.state not in DONE_STATES else None  # 끝난 일은 보일 것만 (_with_reply)
    session = conn.execute(
        "SELECT w.reason, w.since, s.last_seen_at, s.ended_at, s.title, s.pid, s.agent, "
        "w.reply_id, w.tool_use_id, s.last_prompt_at FROM agent_session s "
        "LEFT JOIN session_wait w ON w.session_id = s.session_id AND w.cleared_at IS NULL "
        "WHERE s.session_id = ?", (task.owner,),
    ).fetchone()
    reason, since, seen, ended, otitle, pid, agent, reply_id, tool_id, prompt_at = session or (None,) * 10
    if task.state in DONE_STATES:
        return Row(task, task.state, None, None, None, False, otitle, reply, done_by)
    # A reply to a specific handoff does not put the worker's other assignments on hold.
    if reason == lanes.REPLY_REASON and reply_id and conn.execute(
            "SELECT 1 FROM message m JOIN task t ON t.handoff_id=m.reply_to "
            "WHERE m.id=? AND m.kind='reply' AND m.sender=? AND t.owner=m.sender AND m.reply_to IS NOT ? AND t.done_at IS NULL",
            (reply_id, task.owner, task.handoff_id)).fetchone():
        reason = since = None
    # Codex 대화들은 app-server 데몬 pid 하나를 같이 씀 → pid 로는 못 봄. sync 가 열린 rollout 파일로 남긴 종료 기록만
    pid_dead = agent != "codex" and pid is not None and pid != 0 and not store._alive(pid)
    ended = ended is not None or pid_dead
    if ended:
        reason = since = None
        shown, given = OWNER_ENDED, None
    else:
        # An answered prompt keeps its wait until the tool ends. Refused with Esc: the agent stopped there.
        # The end of its turn clears the wait, and the denial is still why it stands still.
        given = waittab.answered(conn, task.owner) if reason in ("permission", "question") else None if reason else waittab.refused(conn, task.owner)
        if given:
            reason = since = None
        shown = "waiting-user" if reason else IDLE if given and given["refused"] and task.state == "working" else task.state
        if not reason and shown == "waiting-user":
            since = record[-1] or task.created_at  # manual_state_at
        from stoner import answers
        if shown == "working" and lanes.view_state(conn, task.owner, now) in (lanes.IDLE, lanes.DONE) \
                and not answers.woken(conn, task.owner, now):
            shown = IDLE
        if shown != "waiting-user":  # a question that only a channel holds, or a request that waits for an approval
            for waits, asked in (("question", question_since(conn, task.owner, now)), (RUN_WAIT, approval_since(conn, task.owner, now))):
                if asked and shown != "waiting-user":
                    shown, reason, since = "waiting-user", waits, asked
    # 권한·질문 창이 떠 있는 동안만 빼고 조용 판정 (손으로 waiting-user 로 둔 줄도 오래 그대로면 표시)
    last = max(task.updated_at, seen or 0, answer.read or 0 if answer else 0)
    # 안 읽은 답이 있으면 조용한 시간 대신 답이 어디까지 갔는지 보임 (answer_label)
    unread = answer is not None and answer.read is None
    quiet = last if not reason and not ended and not unread and now - last >= quiet_after else None
    stopped = _stop(conn, task, shown, given, now) if shown == IDLE or quiet else None
    choices = None
    if shown == "waiting-user" and record[len(COLUMNS)] in lanes.OPEN_STATES:
        choices = _waiting_choices(conn, task, reason, reply_id, tool_id, prompt_at, web=not include_reply)
    return Row(task, shown, reason, since, quiet, ended, otitle, reply, choices=choices, answer=answer, stopped=stopped, active_at=last)


def goal_rows(conn, now: float):
    """Yield the same effective states as the board, for open goal-linked tasks only."""
    marks = ",".join("?" for _ in OPEN_STATES)
    rows = conn.execute(
        _VIEW_SQL + f"WHERE t.state IN ({marks}) AND EXISTS ("
        "SELECT 1 FROM task_tag tt JOIN goal g ON g.name=tt.tag "
        "WHERE tt.task_id=t.id AND tt.removed_at IS NULL AND g.state='open')", OPEN_STATES)
    quiet_after = stale_sec(conn)
    for record in rows:
        yield _view_row(conn, record, now, quiet_after, include_reply=False)


def detail(conn: sqlite3.Connection, task_id: int, now: float, *, include_reply: bool = True) -> Row | None:
    from stoner import tags as tag_mod
    record = conn.execute(_VIEW_SQL + "WHERE t.id = ?", (task_id,)).fetchone()
    if not record:
        return None
    row = _view_row(conn, record, now, stale_sec(conn), include_reply=include_reply, answer=_answers(conn, now, task_id).get(task_id))
    if include_reply:
        _with_reply(conn, row)
    row.tags = tag_mod.by_task(conn, [task_id]).get(task_id, [])
    return row


def board(conn: sqlite3.Connection, now: float, tag: str | None = None, *, include_reply: bool = True,
          recent: int | None = RECENT_DONE_MAX, done_replies: bool = True) -> tuple[list[Row], list[Row]]:
    """Return open and recently finished requests. tag: 이 태그가 붙은 할 일만. recent: 최근 완료를 몇 건까지 (None 이면 하루 치 모두).
    done_replies: 끝난 일의 회신도 찾음 (안 보여 줄 때는 False, 하루에 수백 건)."""
    from stoner import tags as tag_mod
    name = tag_mod.clean(tag) if tag else None
    marks = ",".join("?" * len(OPEN_STATES))
    cutoff = now - RECENT_DONE_SEC
    rows = conn.execute(
        _VIEW_SQL + f"WHERE t.state IN ({marks}) OR t.done_at >= ?", (*OPEN_STATES, cutoff),
    ).fetchall()
    task_tags = tag_mod.by_task(conn, [record[0] for record in rows])
    quiet_after = stale_sec(conn)
    open_rows, done_rows = [], []
    answered = _answers(conn, now)
    for record in rows:
        row = _view_row(conn, record, now, quiet_after, include_reply=include_reply, answer=answered.get(record[0]))
        row.tags = task_tags.get(row.task.id, [])
        if name and name not in row.tags:
            continue
        if row.task.state in OPEN_STATES:
            open_rows.append(row)
        elif row.latest_completion is not None and row.latest_completion >= cutoff:
            done_rows.append(row)
    open_rows.sort(key=lambda x: (VIEW_STATES.index(x.shown_state), -(x.active_at or x.task.updated_at),
                                  -x.task.updated_at, -x.task.id))  # 같은 세션이 맡은 일은 활동 시각이 같음
    done_rows.sort(key=lambda x: (-(x.done_by if x.done_by is not None else x.task.updated_at), -x.task.id))
    done_rows = done_rows[:recent]
    for row in done_rows:
        row.open_pr = _open_pr(conn, row.task)
        if include_reply and done_replies:
            _with_reply(conn, row)
    return open_rows, done_rows


def _open_pr(conn, task: Task) -> int | None:
    """맡은 세션이 이 일을 하는 동안 연 PR. 같은 때 다른 일도 들고 있었으면 어느 일의 것인지 몰라 뺌."""
    if not task.owner or task.done_at is None:
        return None
    found = conn.execute(
        "SELECT p.number FROM session_pr sp JOIN pull_request p ON p.url = sp.url WHERE sp.session_id = ?1 AND p.state = 'OPEN' "
        "AND sp.created_at BETWEEN ?2 AND ?3 + 60 AND 1 = (SELECT COUNT(*) FROM task t WHERE t.owner = ?1 AND t.created_at <= sp.created_at "
        "AND COALESCE(t.done_at, sp.created_at) + 60 >= sp.created_at) ORDER BY sp.created_at DESC LIMIT 1",
        (task.owner, task.created_at, task.done_at)).fetchone()
    return found and found[0]


BACKLOG_ORDER = "board_backlog_order"  # setting: ids of the backlog cards of the web board, what to do first at the top


def backlog_order(conn: sqlite3.Connection) -> list[str]:
    """What the user put in order on the web board (top_web_write._board_order): "task:12", "goal:name"."""
    try:
        ids = json.loads(store.get_setting(conn, BACKLOG_ORDER, "[]"))
    except ValueError:
        return []
    return ids if isinstance(ids, list) and all(isinstance(key, str) for key in ids) else []


def to_hand_out(conn: sqlite3.Connection, open_rows: list[Row]) -> list[int]:
    """Tasks that wait for an agent, in the order of the board: new work before what the user put in order, and work that an
    agent left after both. Empty until the user has put something in order."""
    from stoner import mailbox
    ranks = {key: at for at, key in enumerate(backlog_order(conn))}
    if not any(f"task:{row.task.id}" in ranks for row in open_rows):
        return []
    dispatchers = {store.resolve_session(conn, sid) for (sid,) in conn.execute(mailbox.DISPATCHERS)}
    waiting = [row for row in open_rows if row.shown_state != "waiting-user"
               and (not row.task.owner or row.owner_ended or row.task.owner in dispatchers and row.task.state != "review")]
    waiting.sort(key=lambda row: (row.owner_ended, ranks.get(f"task:{row.task.id}", -1), -(row.active_at or row.task.updated_at), row.task.id))
    return [row.task.id for row in waiting]


def hand_out_line(conn: sqlite3.Connection, open_rows: list[Row]) -> str:
    ids = to_hand_out(conn, open_rows)
    return ids and t("맡길 순서 (보드에서 정함)") + ": " + " → ".join(f"#{key}" for key in ids[:10]) + (
        " · " + t("외 {n}건", n=len(ids) - 10) if len(ids) > 10 else "") or ""


def _dur(sec: float) -> str:
    """'3분'·'2시간'·'1일' (얼마 동안). report.ago 는 '… 전' 이라 '대기 3분 전' 처럼 읽혀서 따로."""
    for ko, en, size in (("{n}일", "{n}d", 86400), ("{n}시간", "{n}h", 3600), ("{n}분", "{n}m", 60)):
        if sec >= size:
            return (en if i18n.lang() == "en" else ko).format(n=int(sec // size))
    return t("방금")


def _tag_label(row: Row) -> str:
    from stoner import tags as tag_mod
    return tag_mod.label(row.tags)


def _line(row: Row, now: float) -> str:
    from stoner import report
    task = row.task
    parts = [f"#{task.id} {task.title}"]
    if task.owner:
        parts[0] += f" ({task.owner[:8]})"
    if row.tags:
        parts[0] += " " + _tag_label(row)
    if row.wait_reason:
        parts.append(t("{reason} 대기 {when}", reason=t(WAIT_LABEL.get(row.wait_reason, row.wait_reason)),
                       when=_dur(now - (row.wait_since or now))))
    elif row.quiet_since is None:
        parts.append(report.ago(row.active_at or task.updated_at, now))
    if said := answer_label(row, now):
        parts.append(said)
    if (why := quiet_label(row, now)) and not (said and row.quiet_since is None):
        parts.append(why)
    if row.choices:
        labels = " / ".join(reply_choices.option_lines(row.choices, compact=True))
        parts.append(f"{reply_choices.heading()} {labels}")
    if task.next_step:
        parts.append(t("다음: {text}", text=task.next_step))
    elif task.note:
        parts.append(t("회신: {text}", text=task.note))
    return " · ".join(parts)


WAIT_LABEL = {"permission": "권한 확인", "question": "질문", lanes.ASK_REASON: "질문 글", lanes.REPLY_REASON: "회신 질문", RUN_WAIT: "실행 승인"}


def completion_label(row: Row, now: float) -> str:
    from stoner import report

    if row.done_by is not None:
        return t("{when}까지", when=report.ago(row.done_by, now))
    return report.ago(row.task.done_at, now) if row.task.done_at is not None else "-"


def overdue_decisions(conn, now: float, rows=None, *, include_memos=True) -> list[str]:
    from stoner import memo
    day = 86400
    if rows is None:
        rows, _ = board(conn, now)
    waits = [(r.wait_since, t("할 일"), r.task.id, r.task.title) for r in rows
             if r.shown_state == "waiting-user" and r.wait_since is not None and now - r.wait_since > 3 * day]
    if include_memos:
        waits.extend((m.changed_at or m.created_at, t("메모"), m.id, _one_line(m.body, TITLE_MAX))
                     for m in memo.stale(conn, now, days=3))
    return [f"⏳ {t('{days}일째 대기', days=int((now - since) // day))} · {kind} #{ref} {title}"
            for since, kind, ref, title in sorted(waits)]


def _follow_up_hints(conn, shown, now):
    """같은 티켓 안의 별개 작업일 수 있으므로 정리 후보만 안내하고 상태는 건드리지 않는다."""
    return [t("같은 티켓의 후속 할 일 #{new} 완료 · #{old}도 이어받은 일인지 확인 후 정리", new=new, old=old)
            for old, new in conn.execute(
                "SELECT t.id, MAX(n.id) FROM task t JOIN message h ON h.id = t.handoff_id "
                "JOIN task n ON n.owner = t.owner AND n.state = 'done' AND n.done_at >= ? AND n.done_at >= t.updated_at "
                "JOIN message m ON m.id = n.handoff_id AND m.state = 'completed' AND m.created_at > h.created_at "
                "WHERE t.id IN (SELECT value FROM json_each(?)) AND t.done_at IS NULL "
                "AND h.kind = 'handoff' AND m.kind = 'handoff' AND h.to_type = 'session' AND m.to_type = 'session' "
                "AND h.ticket_key != '' AND h.ticket_key = m.ticket_key AND h.sender = m.sender "
                "AND h.to_value = t.owner AND m.to_value = t.owner "
                "AND NOT EXISTS (SELECT 1 FROM message_unverified_sender WHERE message_id IN (h.id, m.id)) "
                "GROUP BY t.id", (now - 86400, json.dumps(list(shown))))]


def workspace(conn, now, tag=None, *, include_reply=True, done_replies=True):
    """Classify before filtering. A tag must not hide the other work that determines a session's state."""
    from stoner import tags, top_board, top_web_data
    opened, finished = board(conn, now, include_reply=include_reply, recent=None, done_replies=done_replies)
    responses = top_web_data._responses(conn, now, None)[1]
    cards = top_board.snapshot(conn, now, responses, task_rows=(opened, finished))["cards"]
    states = top_board.task_states(cards)
    if tag and (name := tags.clean(tag)):
        opened = [row for row in opened if name in row.tags]
        finished = [row for row in finished if name in row.tags]
        states = {row.task.id: states[row.task.id] for row in opened}
    return opened, finished, states, top_board.counts(states, len(finished))


def render(conn: sqlite3.Connection, now: float, tag: str | None = None) -> str:
    open_rows, done_rows, states, counts = workspace(conn, now, tag, done_replies=False)
    out = overdue_decisions(conn, now, open_rows, include_memos=not tag)
    from stoner import approval
    selected = {} if tag else approval.modes(conn)
    approvals = [] if tag or selected[approval.REMOTE] == approval.LEDGER else conn.execute(
        "SELECT DISTINCT session_id FROM remote_ask WHERE state = 'sent' AND kind = 'permission' ORDER BY session_id"
    ).fetchall()
    if approvals:
        out.append(f"[{t('승인 대기')}] " + ", ".join(sid[:8] for sid, in approvals))
    # M2c: a source shown from the ledger lists its open items here in inbox order (the same as /pending)
    shown = [i for k, m in selected.items() if m == approval.LEDGER for i in approval.open_items(conn, k, m)]
    if shown:
        shown.sort(key=approval.sort_key)
        out.append(f"[{t('승인 대기')}] {len(shown)}")
        out += [f"  {approval.line(i, (i.get('requested_by') or '')[:8] or None)}" for i in shown]
    # M1c: nothing reassigns an expired assignment yet, so the dispatcher re-hands it off from here
    from stoner import assignment
    shown = {r.task.id for r in open_rows}
    expired = [e for e in assignment.expired_assignments(conn) if not tag or e["task_id"] in shown]
    if expired:
        out.append(f"[{t('lease 만료 (재인계 필요)')}] "
                   + ", ".join(f"#{e['task_id']} epoch {e['epoch']} ({e['session_id'][:8]})" for e in expired))
    from stoner import lease_failover
    legacy = [e for e in lease_failover.cleanup_assignments(conn) if not tag or e["task_id"] in shown]
    if legacy:  # #265: failover 를 켤 때 이미 주인이 끝난 배정 — 자동으로 살리지 않음
        out.append(f"[{t('정리 필요 (failover 켜기 전에 끝난 배정 — 자동 재배정 안 함: 닫거나 새 handoff 에 --supersedes)')}] "
                   + ", ".join(f"#{e['task_id']} epoch {e['epoch']} ({e['session_id'][:8]})" for e in legacy))
    if not open_rows and not done_rows:
        return "\n".join(out + [t("요청 할 일 없음")])
    out.append(t("요청 할 일 {open}건 미완료 · 최근 완료 {done}건", open=counts["open"], done=counts["done"]))
    direct = {tid for tid, in conn.execute(f"SELECT t.id FROM task t WHERE t.done_at IS NULL AND {DIRECT_ROW}")}
    out.extend(_follow_up_hints(conn, shown, now))
    if line := not tag and hand_out_line(conn, open_rows):
        out.append(line)
    for state in BOARD_STATES:
        group = [r for r in open_rows if states[r.task.id] == state]
        if group:
            out.append(f"[{t(LABELS[state])}] {len(group)}")
            for r in group:
                detail = t(LABELS[r.shown_state]) if r.shown_state in (OWNER_ENDED, "waiting-session") else ""
                out.append(f"  {_line(r, now)}" + (f" · {detail}" if detail else "") + (f" · {t('직접 실행')}" if r.task.id in direct else ""))
    if done_rows:
        out.append(f"[{t('최근 완료')}]")
        out += [f"  {DONE_MARK[r.task.state]} #{r.task.id} {r.task.title}"
                + (f" {_tag_label(r)}" if r.tags else "") + f" · {completion_label(r, now)}"
                for r in done_rows[:RECENT_DONE_MAX]]
        if len(done_rows) > RECENT_DONE_MAX:
            out.append("  " + t("외 {n}건", n=len(done_rows) - RECENT_DONE_MAX))
    return "\n".join(out)


def as_json(conn: sqlite3.Connection, now: float, tag: str | None = None) -> str:
    open_rows, done_rows, states, counts = workspace(conn, now, tag)

    def item(r: Row) -> dict:
        data = {**asdict(r.task), "shown_state": states.get(r.task.id, r.shown_state), "wait_reason": r.wait_reason,
                "wait_since": r.wait_since, "quiet_since": r.quiet_since, "owner_ended": r.owner_ended,
                "tags": r.tags}
        if r.done_by is not None:
            data["done_by"] = r.done_by
        return data
    from stoner import assignment, lease_failover
    # M1a 그림자 비교: 검증 못 한 handoff 연결과 배정·주인 차이. 보기만 하고 고치지 않음 (docs/design/m1.md)
    # M1b: 지난 배정 세션의 늦은 회신 (전달 안 함, dispatcher 검토용)
    return json.dumps({"open": [item(r) for r in open_rows], "recent_done": [item(r) for r in done_rows], "counts": counts,
                       "backlog_order": to_hand_out(conn, open_rows),
                       "stale_min": stale_sec(conn) / 60, "now": now,
                       "assignment_conflicts": assignment.conflicts(conn),
                       "assignment_mismatches": assignment.mismatches(conn),
                       "held_replies": assignment.held(conn),
                       # M1c: expired, not yet handed off again (no automatic reassignment)
                       "expired_assignments": assignment.expired_assignments(conn),
                       # #265: ended before failover was turned on, left for the dispatcher to close
                       "cleanup_assignments": lease_failover.cleanup_assignments(conn),
                       "launch_intents": assignment.launch_intents(conn, now)}, ensure_ascii=False, indent=1)
