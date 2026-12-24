"""사용자가 작업 세션의 질문에 답한 뒤 그 일이 어디까지 갔는지 (웹 내 응답·할 일표·stoner status 가 같이 씀).

답인지는 보낼 때 정함: 세션이 묻고 기다리던 대기(session_wait)에 보낸 메시지만 top_message.send 가 기록에 answered 를 남김.
그냥 보낸 지시·디스패처와의 대화는 답이 아님. 화면에 실제로 일어난 일만 말하도록, 확인되지 않으면 앞 단계에 머묾."""

import json
import time
from dataclasses import dataclass

from stoner import lanes, store

LATE = 5 * 60      # 이만큼 안 읽으면 알림
SHOWN = 15 * 60    # 마지막으로 달라진 뒤(읽음·회신·끝남·세션 종료) 이만큼만 보임
KEPT = 86400       # 안 읽은 답은 하루까지만
FOLLOW = 3600      # 읽은 뒤 이만큼까지 생긴 변화만 새 소식 (몇 시간 뒤의 회신·새 프롬프트로 옛 답이 다시 나오지 않게)
STOPPED_MIN = 60   # 이보다 짧게 기다린 것은 '멈춰 있던 일' 이 아님
# 메시지 본문을 세션에 직접 보여 준 전달. 나머지(codex-queue·cmux·herdr)는 대기열·알림까지라 그 뒤 새 턴이 시작돼야 읽은 것
SHOWS_BODY = ("hook-inject", "claude-rewake")


def was_read(delivered, adapter, acked, prompted) -> bool:
    """전달된 메시지를 세션이 읽었는지."""
    return delivered is not None and bool(adapter in SHOWS_BODY or acked or (prompted or 0) >= delivered)


@dataclass
class Answer:
    id: str
    session: str
    task: int | None
    sent: float
    read: float | None
    stage: str              # sent → read → working → replied·done, 안 읽으면 late, 읽기 전에 세션이 끝나면 ended
    stopped: float | None   # 답하기 전까지 기다린 시간(초)


def woken(conn, sid: str, now: float) -> bool:
    """쉬던 Claude 를 메시지로 깨운 턴이 돌고 있는지. 이 턴에는 UserPromptSubmit 이 없어 lanes.view_state 는 쉬는 중으로 봄
    → 전달 뒤에 온 hook 으로 봄."""
    seen, ended = conn.execute("SELECT COALESCE(last_seen_at, 0), COALESCE(turn_ended_at, 0) FROM agent_session "
                               "WHERE session_id = ? AND ended_at IS NULL", (sid,)).fetchone() or (0, 0)
    if seen <= ended or now - seen >= lanes._num(conn, "lane_stuck_sec"):  # 턴이 끝난 뒤 hook 이 없으면 쉬는 중
        return False
    return conn.execute("SELECT 1 FROM delivery WHERE session_id = ? AND adapter = 'claude-rewake' AND status = 'delivered' "
                        "AND delivered_at > ? AND delivered_at < ? LIMIT 1", (sid, ended, seen)).fetchone() is not None \
        and not conn.execute("SELECT 1 FROM session_wait WHERE session_id = ? AND cleared_at IS NULL", (sid,)).fetchone()


def recent(conn, now: float | None = None, task_id: int | None = None) -> list[Answer]:
    """최근 답 (새것부터, 같은 세션의 같은 일은 마지막 답만). 다른 세션으로 넘어갔거나, 답을 읽고 마친 것이 아닌데 닫힌 일은 뺌.
    task_id: 이 할 일의 답만."""
    from stoner import tasks
    now = time.time() if now is None else now
    found, seen = [], set()
    for payload, mid, sid, sent, parent, adapter, delivered, acked, prompted, turn_ended, last_seen, ended, pid, agent in conn.execute(
        "SELECT e.payload, m.id, m.to_value, m.created_at, m.reply_to, d.adapter, d.delivered_at, "
        "d.acked_at, s.last_prompt_at, s.turn_ended_at, COALESCE(s.last_seen_at, 0), "
        "COALESCE(s.ended_at, CASE WHEN s.continued_in IS NOT NULL THEN s.last_seen_at END), s.pid, s.agent "
        "FROM event_log e JOIN message m ON m.id = json_extract(e.payload, '$.id') AND m.created_at = e.ts "
        "JOIN agent_session s ON s.session_id = m.to_value "
        "LEFT JOIN delivery d ON d.message_id = m.id AND d.session_id = m.to_value AND d.status = 'delivered' "
        "WHERE e.ts >= ?1 AND e.kind = 'top_message' AND json_extract(e.payload, '$.answered.since') IS NOT NULL "
        "AND m.sender = 'user' AND m.to_type = 'session' AND (?2 IS NULL OR json_extract(e.payload, '$.answered.task') = ?2) "
        "ORDER BY e.ts DESC, e.rowid DESC", (now - KEPT, task_id)):
        answered = json.loads(payload)["answered"]
        task = answered.get("task")
        if (sid, task) in seen:
            continue
        seen.add((sid, task))
        if task is not None:
            row = conn.execute("SELECT state, owner, handoff_id, done_at FROM task WHERE id = ?", (task,)).fetchone()
            if not row or row[1] != sid:
                continue
        # last_prompt_at 은 프롬프트마다 바뀌므로 읽었는지만 보고, 시각은 움직이지 않는 전달 시각으로
        read = delivered if was_read(delivered, adapter, acked, prompted) else None
        gone = ended is not None or (agent != "codex" and pid and not store._alive(pid))
        finished = task is not None and row[0] == "done"
        closed = task is not None and row[0] not in tasks.OPEN_STATES
        if closed and (read is None or finished and (row[3] or 0) < read):
            continue
        if read is not None and now - read > FOLLOW + SHOWN:
            continue
        if read is None:
            if gone and now - (ended or max(last_seen, sent)) > SHOWN:
                continue
            stage = "ended" if gone else "late" if now - sent >= LATE else "sent"
        else:
            handoff = row[2] if task is not None else None
            replied = conn.execute("SELECT MIN(created_at) FROM message WHERE kind = 'reply' AND sender = ? AND created_at >= ? "
                                   "AND reply_to IN (?, ?, ?)", (sid, read, mid, parent, handoff)).fetchone()[0]
            if not (finished or replied) and (gone or closed):
                continue
            # 대기열에 있다가 늦게 시작할 수 있음: 전달 뒤 아직 끝난 턴이 없으면 마지막 프롬프트가 답을 읽은 턴의 시작
            started = prompted if adapter not in SHOWS_BODY and (turn_ended or 0) < delivered else None
            changes = [at for at in (started, replied, row[3] if finished else None) if at and at <= read + FOLLOW]
            if now - max([read, *changes]) > SHOWN:
                continue
            stage = "done" if finished else "replied" if replied else \
                "working" if lanes.view_state(conn, sid, now) == lanes.RUNNING or woken(conn, sid, now) else "read"
        stopped = sent - answered["since"]
        found.append(Answer(mid, sid, task, sent, read, stage, stopped if stopped >= STOPPED_MIN else None))
    return found
