"""Decision guidance only. Never issues a grant or changes an assignment."""
from stoner import goals, mailbox, memo, store

LEVELS = ("low", "normal", "high")
PROTECTED = ("주문", "비용 지출", "계좌", "merge", "삭제", "강제 push", "release", "외부 게시·제출",
             "키·설정 변경", "서버 재시작", "clear-halt", "accept-exposure")
RULES = {
    "되돌릴 수 있는 작업 진행": ("ask", "self", "self"),
    "방향 선택": ("ask", "ask", "record"),
    "범위·자원": ("ask", "ask", "notice"),
}
LABELS = {"ask": "물음", "self": "스스로", "record": "결정→기록→알림",
          "notice": "기록·알림 후 이의 없으면 30분 뒤 진행"}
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
    goals.may_change(conn, caller)
    if (level is not None and level not in LEVELS) or (hours is not None and hours not in range(1, 25)):
        raise ValueError("low|normal|high, 1–24h")
    with conn:
        if level:
            store.set_setting(conn, "autonomy." + role, level)
        if hours:
            store.set_setting(conn, "report_hours." + role, str(hours))
    return describe(conn, role)


def owner(conn, sid):
    row = conn.execute("SELECT role FROM session_role WHERE session_id=? ORDER BY role LIMIT 1", (sid,)).fetchone()
    if row and not row[0].startswith("goal:"):
        return row[0]
    if not conn.execute("SELECT 1 FROM goal WHERE state='open' LIMIT 1").fetchone():
        return None
    # Until #338 is available, only use explicitly assigned roles.
    if not hasattr(goals, "orchestrator_goal"):
        return row[0] if row and conn.execute(
            "SELECT 1 FROM goal WHERE 'goal:'||name=? AND state='open'", row).fetchone() else None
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


def effective(conn, sid):
    if role := owner(conn, sid):
        return role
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
    if not (role := effective(conn, sid)):
        return ""
    level, hours = policy(conn, role)
    lines = [f"[stoner] 적극도 {role} = {level} (권한 부여 아님)",
             "| 종류 | 예 | 낮음 low | 보통 normal | 높음 high |", "|---|---|---|---|---|"]
    for action, example in zip(RULES, EXAMPLES):
        cells = [LABELS[rule(level_name, action)] for level_name in LEVELS]
        lines.append(" | ".join(["", action, example, *cells, ""]))
    lines.append("항상 사용자 명시 승인 필요 (이의 시간 제외) — " + ", ".join(PROTECTED))
    if level == "high":
        lines.append(f"MCP routine memo(kind=note, title='[decision {role}] 결정', body='이유와 복구 방법')로 기록 후 사용자에게 알림. "
                     f"역할 담당자는 {hours}시간마다 dispatcher/승인된 채널에 진행 요약과 결정 건수 보고.")
    return "\n".join(lines)


def record(conn, role, text, why, undo, author, now):
    if not all(value and value.strip() for value in (text, why, undo)):
        raise ValueError("decision, --why, --undo required")
    return memo.add(conn, f"[decision {role}] {text}\nwhy: {why}\nundo: {undo}", now=now, author=author,
                    kind="note", notify=False)


def _entries(conn, role, since=0):
    return conn.execute("SELECT id,body FROM memo WHERE kind='note' AND instr(body,?)=1 AND created_at>? "
                        "ORDER BY id DESC", (f"[decision {role}] ", since))


def decisions(conn, role):
    return "\n".join(f"#{key} {body}" for key, body in _entries(conn, role)) or "—"


def remind(conn, now):
    candidates = conn.execute(
        "SELECT session_id FROM agent_session a WHERE ended_at IS NULL AND continued_in IS NULL AND "
        "(session_id IN (SELECT session_id FROM session_role) OR "
        "(EXISTS (SELECT 1 FROM goal WHERE state='open') AND EXISTS "
        "(SELECT 1 FROM message WHERE to_type || ':' || to_value='session:' || a.session_id "
        "AND kind='handoff' AND tags IS NOT NULL)))").fetchall()
    for (sid,) in candidates:
        role = owner(conn, sid)
        if not role:
            continue
        level, hours = policy(conn, role)
        ref = f"{role}/{sid}"
        row = conn.execute("SELECT since FROM watchdog WHERE kind='autonomy' AND ref=?", (ref,)).fetchone()
        if level != "high":
            if row:
                conn.execute("DELETE FROM watchdog WHERE kind='autonomy' AND ref=?", (ref,))
        elif not row:
            conn.execute("INSERT OR IGNORE INTO watchdog(kind,ref,since) VALUES ('autonomy',?,?)", (ref, now))
        elif now - row[0] >= hours * 3600 and conn.execute(
                "UPDATE watchdog SET since=? WHERE kind='autonomy' AND ref=? AND since=?", (now, ref, row[0])).rowcount:
            count = sum(1 for _ in _entries(conn, role, row[0]))
            mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=sid, now=now, priority="wake",
                         body=f"{role} 정기 보고 — 진행 요약 + 스스로 정한 결정 {count}건을 dispatcher/승인된 채널에 보고하세요.")
