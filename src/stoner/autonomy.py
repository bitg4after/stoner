"""Decision guidance only. Never issues a grant or changes an assignment."""
import hashlib
import math
import time

from stoner import goals, guard_exception, mailbox, memo, store, tasks

LEVELS = ("low", "normal", "high")
PROTECTED = ("주문", "비용 지출", "계좌", "merge", "삭제", "강제 push", "release", "외부 게시·제출",
             "Jira 변경", "기본 브랜치 push", "승인 범위 없는 작업 브랜치 push·PR",
             "키·설정 변경", "서버 재시작", "clear-halt", "accept-exposure")
RULES = {
    "되돌릴 수 있는 작업 진행": ("ask", "self", "self"),
    "방향 선택": ("ask", "ask", "record"),
    "범위·자원": ("ask", "ask", "notice"),
}
LABELS = {"ask": "물음", "self": "스스로", "record": "결정→기록→알림",
          "notice": "기록·알림 후 이의 없으면 30분 뒤 진행 (비용 드는 경우 제외)"}
EXAMPLES = ("워커 기동·엔진 선택·리뷰 반영", "추천안 분명한 A/B·다음 단계·우선순위", "조사 트랙 추가·일정·실험 범위")


def rule(level, action):
    if action in PROTECTED or level not in LEVELS or action not in RULES:
        return "ask"
    return RULES[action][LEVELS.index(level)]


def policy(conn, role):
    default, interval = ("high" if role == "goal-orchestrator" else "normal"), 3
    if role.startswith("goal:"):
        default, interval = policy(conn, "goal-orchestrator")
    level = store.get_setting(conn, "autonomy." + role, default)
    hours = store.get_setting(conn, "report_hours." + role, str(interval))
    return level if level in LEVELS else "normal", int(hours) if hours in map(str, range(1, 25)) else 3


def describe(conn, role):
    level, hours = policy(conn, role)
    return f"{role} autonomy={level} report-hours={hours}"


def configure(conn, role, level, hours, caller):
    if role == "dispatcher" and (caller is not None or not guard_exception.person_at_terminal()):
        raise ValueError("dispatcher 적극도 변경은 사용자 터미널에서만 가능")
    goals.may_change(conn, caller)
    if (level is not None and level not in LEVELS) or (hours is not None and hours not in range(1, 25)):
        raise ValueError("low|normal|high, 1–24h")
    with conn:
        before = {sid: (owned, policy(conn, owned)) for sid, owned in _owners(conn)
                  if owned == role or (role == "goal-orchestrator" and owned.startswith("goal:"))}
        workers = {sid: context(conn, sid) for sid in _workers(conn)}
        if level:
            store.set_setting(conn, "autonomy." + role, level)
        if hours:
            store.set_setting(conn, "report_hours." + role, str(hours))
        for sid, (owned, previous) in before.items():
            if policy(conn, owned) != previous:
                mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=sid,
                             body=describe(conn, owned) + "\n" + context(conn, sid), now=time.time())
        for sid, previous in workers.items():  # 상속은 normal 까지라 high↔normal 은 워커에게 바뀐 것이 없음
            if (current := context(conn, sid)) != previous:
                mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=sid,
                             body=current, now=time.time())
    return describe(conn, role)


def owner(conn, sid):
    row = conn.execute("SELECT role FROM session_role WHERE session_id=? ORDER BY role LIMIT 1", (sid,)).fetchone()
    if row and not row[0].startswith("goal:"):
        return row[0]
    if not conn.execute("SELECT 1 FROM goal WHERE state='open' LIMIT 1").fetchone():
        return None
    name = goals.orchestrator_goal(conn, sid)
    if not name:
        return None
    if not row:
        # A legacy lane label alone cannot change decision policy.
        first = conn.execute("SELECT sender,id FROM message WHERE kind='handoff' AND to_type='session' AND to_value=? "
                             "ORDER BY created_at,rowid LIMIT 1", (sid,)).fetchone()
        if not first or not mailbox.assignment_mark(conn, "handoff", *first):
            return None
    return "goal:" + name


def _parent_goal(conn, sid):
    if not conn.execute("SELECT 1 FROM goal WHERE state='open' LIMIT 1").fetchone():
        return None
    row = conn.execute(
        "SELECT sender FROM message m WHERE kind='handoff' AND to_type || ':' || to_value='session:' || ? "
        "AND state IN ('submitted','accepted','working') AND NOT EXISTS "
        "(SELECT 1 FROM message_unverified_sender u WHERE u.message_id=m.id) "
        "ORDER BY created_at DESC,rowid DESC LIMIT 1", (sid,)).fetchone()
    if row and (parent := owner(conn, row[0])) and parent.startswith("goal:"):
        return parent
    return None


def context(conn, sid):
    own = owner(conn, sid)
    if not (role := own or _parent_goal(conn, sid)):
        return ""
    level, hours = policy(conn, role)
    if not own and level == "high":
        level = "normal"
    lines = [f"[stoner] 적극도 {role} = {level} (권한 부여 아님)",
             "| 종류 | 예 | 낮음 low | 보통 normal | 높음 high |", "|---|---|---|---|---|"]
    for action, example in zip(RULES, EXAMPLES):
        cells = [LABELS[rule(level_name, action)] for level_name in LEVELS]
        lines.append(" | ".join(["", action, example, *cells, ""]))
    lines.append("항상 사용자 명시 승인 필요 (이의 시간 제외) — " + ", ".join(PROTECTED))
    lines.append("실제 도구 사용은 기존 승인 절차를 따른다.")
    if level == "high":
        lines.append(f"MCP routine memo(kind=note, title='[decision {role}] 결정', body='이유와 복구 방법')로 기록 후 사용자에게 알림. "
                     f"정기 보고는 {hours}시간 간격으로 요청이 올 때만 dispatcher/승인된 채널에 진행 요약과 결정 건수 보고.")
    return "\n".join(lines)


def start_context(conn, sid, now, *, source=None):
    """Suppress identical startup guidance on repeated SessionStart hooks."""
    policy_text = context(conn, sid)
    digest = hashlib.sha256(policy_text.encode()).hexdigest()
    row = conn.execute("SELECT tried FROM watchdog WHERE kind='autonomy-context' AND ref=?", (sid,)).fetchone()
    if not policy_text:
        if row:
            conn.execute("DELETE FROM watchdog WHERE kind='autonomy-context' AND ref=?", (sid,))
        return ""
    if row and row[0] == digest and source not in ("compact", "clear", "resume"):
        return ""
    conn.execute("INSERT INTO watchdog(kind,ref,since,tried) VALUES ('autonomy-context',?,?,?) "
                 "ON CONFLICT(kind,ref) DO UPDATE SET since=excluded.since,tried=excluded.tried", (sid, now, digest))
    return policy_text


def _check_access(conn, role, caller):
    if caller is not None and owner(conn, caller) != role:
        raise ValueError("해당 역할 담당자만 결정 기록·조회 가능")


def record(conn, role, text, why, undo, author, now):
    _check_access(conn, role, author)
    if not all(value and value.strip() for value in (text, why, undo)):
        raise ValueError("decision, --why, --undo required")
    return memo.add(conn, f"[decision {role}] {text}\nwhy: {why}\nundo: {undo}", now=now, author=author,
                    kind="note", notify=False)


def _entries(conn, role, since=0, limit=50):
    return conn.execute("SELECT id,body,author FROM memo WHERE kind='note' AND instr(body,?)=1 AND created_at>? "
                        "ORDER BY id DESC LIMIT ?",
                        (f"[decision {role}] ", since, limit))


def decisions(conn, role, caller=None):
    _check_access(conn, role, caller)
    return "\n".join(f"#{key} author={author or '-'} {body}"
                     for key, body, author in _entries(conn, role)) or "—"


def _owners(conn):
    candidates = conn.execute(
        "SELECT session_id FROM agent_session a WHERE ended_at IS NULL AND continued_in IS NULL AND "
        "(session_id IN (SELECT session_id FROM session_role) OR "
        "(EXISTS (SELECT 1 FROM goal WHERE state='open') AND EXISTS "
        "(SELECT 1 FROM message WHERE to_type || ':' || to_value='session:' || a.session_id "
        "AND kind='handoff' AND tags IS NOT NULL)))").fetchall()
    for (sid,) in candidates:
        if role := owner(conn, sid):
            yield sid, role


def reporting_dispatcher(conn):
    """정기 보고 요청을 받는 dispatcher 세션 (없으면 None)."""
    return next((sid for sid, role in _owners(conn) if role == "dispatcher" and policy(conn, role)[0] == "high"), None)


def _workers(conn):
    """진행 중 handoff 로 목표 정책을 상속받은, 역할 없는 활성 세션."""
    candidates = conn.execute(
        "SELECT session_id FROM agent_session a WHERE ended_at IS NULL AND continued_in IS NULL AND EXISTS "
        "(SELECT 1 FROM message WHERE to_type || ':' || to_value='session:' || a.session_id "
        "AND kind='handoff' AND state IN ('submitted','accepted','working'))").fetchall()
    return [sid for (sid,) in candidates if not owner(conn, sid) and _parent_goal(conn, sid)]


def _report_head(role):
    return f"{role} 정기 보고 — "


def close_reports(conn, role, sid, now):
    """담당자가 sid 로 바뀜: 다른 세션 앞으로 남은 미배달 정기 보고 요청을 만료시킴 (새 담당자는 자기 주기로 새로 받음)."""
    head = _report_head(role)
    conn.execute(
        "UPDATE message SET expires_at = ? WHERE sender = 'stoner' AND kind = 'event' AND to_type = 'session' "
        "AND to_value != ? AND substr(body, 1, ?) = ? AND (expires_at IS NULL OR expires_at > ?) "
        "AND NOT EXISTS (SELECT 1 FROM delivery d WHERE d.message_id = message.id AND d.session_id = message.to_value)",
        (now, sid, len(head), head, now))


def _changed(conn, sid, role, since, now):
    # task.updated_at also moves on a reply (including a report on the original handoff).
    # Count task results, not reactions to events, replies, or channel posts. The standing
    # role handoff doubles as a report thread. On later tasks batch_until identifies routine
    # progress from a lead. Choices and handoff state changes are counted separately.
    return conn.execute(
        "SELECT 1 FROM message m LEFT JOIN message p ON p.id=m.reply_to "
        "WHERE m.created_at>?1 AND m.created_at<=?6 AND (m.sender=?2 OR (m.to_type='session' AND m.to_value=?2)) AND "
        "(m.kind='handoff' OR (m.kind='event' AND m.sender='user' AND EXISTS ("
        "SELECT 1 FROM event_log e WHERE e.kind='top_message' AND e.ts=m.created_at AND json_valid(e.payload) "
        "AND json_extract(e.payload,'$.id')=m.id AND json_extract(e.payload,'$.answered.since') IS NOT NULL)) OR "
        "(m.kind='reply' AND m.to_type='session' AND m.sender!='stoner' AND p.kind='handoff' AND ("
        "m.reply_choices IS NOT NULL OR (NOT EXISTS (SELECT 1 FROM session_role r WHERE r.role GLOB 'goal:*' "
        "AND r.session_id=m.sender AND p.to_value=m.sender AND (p.created_at=r.assigned_at OR m.batch_until IS NOT NULL)) "
        "AND instr(m.body,'[progress] [정기 보고]')!=1 AND instr(m.body,'[정기 보고]')!=1)))) "
        "UNION ALL SELECT 1 FROM message WHERE kind='handoff' AND state_ack_at>?1 AND state_ack_at<=?6 "
        "AND (sender=?2 OR (to_type='session' AND to_value=?2)) "
        "UNION ALL SELECT 1 FROM task WHERE (owner=?2 OR (?3='dispatcher' AND owner IS NULL)) "
        "AND ((created_at>?1 AND created_at<=?6) OR (done_at>?1 AND done_at<=?6) OR (manual_state_at>?1 AND manual_state_at<=?6)) "
        "UNION ALL SELECT 1 FROM task t WHERE t.done_at>?1 AND t.done_at<=?6 AND (?3='dispatcher' OR EXISTS ("
        "SELECT 1 FROM task_tag g WHERE g.tag=?4 AND g.task_id=t.id AND g.removed_at IS NULL)) "
        "UNION ALL SELECT 1 FROM goal_key_result WHERE goal=?4 AND ((created_at>?1 AND created_at<=?6) "
        "OR (done_at>?1 AND done_at<=?6) OR (removed_at>?1 AND removed_at<=?6)) "
        "UNION ALL SELECT 1 FROM remote_ask WHERE session_id=?2 AND state='done' AND answered_at>?1 AND answered_at<=?6 "
        "UNION ALL SELECT 1 FROM terminal_prompt WHERE session_id=?2 AND at>?1 AND at<=?6 "
        "UNION ALL SELECT 1 FROM memo WHERE author=?2 AND kind='note' AND created_at>?1 AND created_at<=?6 AND instr(body,?5)=1 LIMIT 1",
        (since, sid, role, role.removeprefix("goal:") if role.startswith("goal:") else None,
         f"[decision {role}] ", now)).fetchone() is not None


def _failure(conn, since, now):
    # Independent of who is still in _owners: a dead session has already fallen out.
    return conn.execute(
        # watchdog.check records alerts after remind, so an alert at the previous tick is new.
        "SELECT 1 FROM watchdog WHERE kind IN ('wake','stall','unstarted','lease-candidate','ask-expired') "
        "AND alerted_at>=?1 AND alerted_at<?2 "
        "UNION ALL SELECT 1 FROM task WHERE state='failed' AND done_at>?1 AND done_at<=?2 "
        "UNION ALL SELECT 1 FROM message WHERE kind='handoff' AND state='failed' AND state_ack_at>?1 AND state_ack_at<=?2 "
        "UNION ALL SELECT 1 FROM outbound WHERE status='failed' AND updated_at>?1 AND updated_at<=?2 "
        "UNION ALL SELECT 1 FROM agent_session s JOIN task t ON t.owner=s.session_id "
        "WHERE s.ended_at>?1 AND s.ended_at<=?2 AND s.continued_in IS NULL AND t.done_at IS NULL LIMIT 1", (since, now)).fetchone() is not None


def _needs_report(conn, sid, role, since, now, interval, owners):
    from stoner import answers, lanes, lease_failover, remote
    if role == "dispatcher" and (_failure(conn, since, now) or any(
            _changed(conn, other, name, since, now) for other, name in owners if name.startswith("goal:"))):
        return True
    # Last scheduled opportunity before an unanswered question expires (remote and PENDING).
    asks = conn.execute(
        "SELECT created_at,kind,mode FROM remote_ask WHERE session_id=? AND state IN ('sent','forwarded') "
        "AND closed_at IS NULL AND answered_at IS NULL AND mode IS NOT ?", (sid, remote.CODEX_WORKER))
    for created, kind, mode in asks:
        ttl = remote.QUESTION_TTL if kind == "question" else remote.ttl(conn) + (2 * remote.AWAY_MARGIN if mode == "away" else 0)
        if now < created + ttl <= now + interval:
            return True
    if any(m.author == sid and not a.answered and a.expires_at and now < a.expires_at <= now + interval
           for m, asks in memo.waiting(conn, now) for a in asks):
        return True
    if sid in lease_failover._waits(conn, now) or lanes._waiting_task(conn, sid):
        return False
    if _changed(conn, sid, role, since, now):
        return True
    if lanes.view_state(conn, sid, now) != lanes.RUNNING and not answers.woken(conn, sid, now):
        return False
    return conn.execute(
        "SELECT 1 FROM task WHERE owner=?1 AND state='working' AND handoff_id IS NULL "
        "UNION ALL SELECT 1 FROM message WHERE to_type || ':' || to_value='session:' || ?1 AND kind='handoff' "
        "AND state IN ('accepted','working') LIMIT 1", (sid,)).fetchone() is not None


def remind(conn, now):
    from stoner import failover, news

    active = set()
    starts, resets, due = [], [], []
    owners = list(_owners(conn))
    for sid, role in owners:
        level, hours = policy(conn, role)
        ref = f"{role}/{sid}"
        if level != "high":
            continue
        active.add(ref)
        # since tracks the schedule, attempt_at the last report (initially the start of observation).
        row = conn.execute("SELECT since, COALESCE(attempt_at,since) FROM watchdog WHERE kind='autonomy' AND ref=?", (ref,)).fetchone()
        if not row:
            # Include requests between assignment and the first tick, at most one interval back.
            first, = conn.execute(
                "SELECT MIN(at) FROM (SELECT at FROM terminal_prompt WHERE session_id=?1 UNION ALL "
                "SELECT created_at FROM message WHERE kind='handoff' AND to_type || ':' || to_value='session:' || ?1) "
                "WHERE at BETWEEN MAX(?2,(SELECT assigned_at FROM session_role WHERE role=?3 AND session_id=?1)) AND ?4",
                (sid, now - hours * 3600, role, now)).fetchone()
            start = math.nextafter(first, -math.inf) if first is not None else now
            starts.append((ref, now, start))
        elif now < row[0]:
            # Rebase the schedule after a wall clock rollback. Ignore future records until their time.
            resets.append((now, min(now, row[1]), ref, row[0]))
        elif now - row[0] >= hours * 3600:
            # A quiet dispatcher still reports new work news. Classify before claiming a write lock.
            summary = news.work(conn, now, row[1]) if role == "dispatcher" else ""
            closed = failover.untold_tabs(conn, now) if role == "dispatcher" else []
            send = bool(summary or closed) or _needs_report(conn, sid, role, row[1], now, hours * 3600, owners)
            due.append((sid, role, ref, *row, send, summary, closed))

    # Inspect all owners before the first write. Claim each due interval once, even if another
    # listener ran during the read phase. Claim and enqueue remain in the same transaction.
    if starts:
        conn.executemany("INSERT OR IGNORE INTO watchdog(kind,ref,since,attempt_at) VALUES ('autonomy',?,?,?)", starts)
    if resets:
        conn.executemany("UPDATE watchdog SET since=?, attempt_at=? WHERE kind='autonomy' AND ref=? AND since=?", resets)
    for sid, role, ref, scheduled, since, send, summary, closed in due:
        claimed = conn.execute(
            "UPDATE watchdog SET since=?, tried=?, attempt_at=? WHERE kind='autonomy' AND ref=? AND since=?",
            (now, None if send else "idle", now if send else since, ref, scheduled)).rowcount
        if not claimed or not send:
            continue
        # A replacement may have closed the old owner's reports while we were reading.
        if owner(conn, sid) != role or policy(conn, role)[0] != "high":
            continue
        # MCP 메모는 아무 세션이나 남길 수 있으므로 담당자가 쓴 것만 셈
        count = conn.execute("SELECT COUNT(*) FROM memo WHERE author=? AND kind='note' AND instr(body,?)=1 "
                             "AND created_at>? AND created_at<=?", (sid, f"[decision {role}] ", since, now)).fetchone()[0]
        order = role == "dispatcher" and tasks.hand_out_line(conn, tasks.board(conn, now, include_reply=False)[0])
        tabs = (f"\n지난 보고 뒤 닫은 끝난 작업 세션 탭 {len(closed)}개. 보고에 제목과 다시 열기 명령을 그대로 넣으세요.\n"
                + failover.tab_lines(conn, closed)) if closed else ""
        mid = mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=sid, now=now, priority="wake",
                           body_limit=None if summary or closed else mailbox.BODY_LIMIT,
                           body=_report_head(role) + f"진행 요약 + 스스로 정한 결정 {count}건을 dispatcher/승인된 채널에 보고하세요. 보고 첫머리에 [정기 보고]를 붙이세요."
                           + (f"\n{order}\n맡길 일은 이 순서로 보고하세요. 자동 배정이 아니라 사용자가 보드에서 정한 순서입니다." if order else "")
                           + tabs + ("\n" + summary if summary else ""))
        if closed:
            conn.executemany("UPDATE watchdog SET tried=? WHERE kind=? AND ref=?",
                             [(mid, failover.CLOSED_TAB, tab) for tab in closed])
    # Avoid acquiring a write lock during an idle watchdog pass.
    stale = [(kind, ref) for kind, ref in conn.execute(
        "SELECT kind,ref FROM watchdog WHERE kind='autonomy' OR (kind='autonomy-context' AND NOT EXISTS "
        "(SELECT 1 FROM agent_session WHERE session_id=watchdog.ref AND ended_at IS NULL AND continued_in IS NULL))")
        if kind == "autonomy-context" or ref not in active]
    if stale:
        conn.executemany("DELETE FROM watchdog WHERE kind=? AND ref=?", stale)
