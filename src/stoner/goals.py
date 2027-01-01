"""목표(goal): 태그 하나에 바라는 상태·핵심 결과(1~5)·기한을 붙인 것. 개념은 목표와 태그 둘뿐.

목표 이름 = 정의된 태그 이름(tag_def.name). 작업 묶기는 태그 경로 그대로(send --tag → task_tag·work_tag) — 목표 전용 묶기 없음.
`goal add` 는 이미 있는 태그면 그 태그를 목표로 올리고(이미 묶인 작업이 그대로 따라옴), 없으면 태그도 같이 만들고 알림.
`goal drop` 은 목표 정보만 내리고 태그·작업은 남김. 에픽 키는 선택 (비어 있는 게 기본, 묶는 단위로 안 씀).

진척: 목표는 핵심 결과 체크 n/m (체크할 때 근거 필수), 작업량은 보조. 목표 없는 태그는 작업량만 (비율 없음).
만들기·고치기·닫기는 터미널이나 dispatcher 만 (사용자 확인 후), 체크는 어느 세션이나. LLM 판단 없음 — 기록만으로 셈."""
import json
import re
from datetime import datetime

from stoner import i18n, tags

t = i18n.translator({
    "진행 중 {working} · 접속 작업자 {workers}": "Working {working} · Online workers {workers}",
    "목표 담당 미배정": "Goal lead unassigned",
    "목표 담당 미접속": "Goal lead offline",
    "목표 담당 접속": "Goal lead online",
    "담당 후보 {sid}": "Possible lead {sid}",
    "열린 할 일 {n} · 진행 중 {working} · 접속 작업자 {workers}":
        "Open tasks {n} · Working {working} · Online workers {workers}",
    "stoner role show로 dispatcher를 확인한 후 해당 세션에서 다시 요청하세요.":
        "Check the dispatcher with stoner role show and retry from that session.",
    "발신 세션을 검증하지 못했습니다.": "Sender session could not be verified.",
    "현재 dispatcher가 아닙니다.": "The sender is not the current dispatcher.",
    "{n}일 지남": "{n}d overdue",
    "목표 이름 필요": "goal name required",
    "바라는 상태 필요": "desired state required",
    "기한 필요 (--due 2026-12-31)": "due date required (--due 2026-12-31)",
    "기한 형식: YYYY-MM-DD": "due date format: YYYY-MM-DD",
    "핵심 결과 1~{max}개 필요 (--kr, 3~5개 권장)": "1–{max} key results required (--kr, 3–5 recommended)",
    "#{name} 는 이미 열린 목표": "#{name} is already an open goal",
    "#{name} 는 목표 아님": "#{name} is not a goal",
    "#{name} 는 열린 목표 아님 ({state})": "#{name} is not an open goal ({state})",
    "#{name} 는 그만 쓰는 태그 — 다시 쓰려면 stoner tag def": "#{name} is a retired tag — define it again with stoner tag def",
    "핵심 결과 {n} 없음": "key result {n} not found",
    "근거 필요 (--evidence PR URL·명령 결과·메모)": "evidence required (--evidence PR URL, command output or note)",
    "목표 만들기·고치기·닫기는 터미널이나 dispatcher 만 (사용자 확인 후)": (
        "only the terminal or the dispatcher can create, change or close goals (after the user confirms)"),
    "바꿀 것 없음": "nothing to change",
    "목표 #{name} 만듦": "goal #{name} created",
    "기존 태그를 목표로 올림 — 작업 {units} · 할 일 {tasks} 가 따라옴": (
        "promoted the existing tag — {units} work and {tasks} requests come along"),
    "목표 #{name} 고침": "goal #{name} updated",
    "목표 #{name} 달성": "goal #{name} done",
    "목표 #{name} 내림 (태그 #{name} 는 남음)": "goal #{name} dropped (tag #{name} stays)",
    "목표 #{name} · 핵심 결과 {n} 체크": "goal #{name} · key result {n} checked",
    "모든 핵심 결과 체크됨 → 달성 후보 (사용자 확인 후 stoner goal done {name})": (
        "all key results checked → done candidate (after the user confirms: stoner goal done {name})"),
    "목표 #{name} · 핵심 결과 {done}/{total} · {due}": "goal #{name} · key results {done}/{total} · {due}",
    "바라는 상태: {text}": "desired state: {text}",
    "근거: {text}": "evidence: {text}",
    "보조: {text}": "also: {text}",
    "에픽 {key}": "epic {key}",
    "작업 {n}": "work {n}",
    "PR {n}(머지 {merged})": "PR {n} ({merged} merged)",
    "끝난 할 일 {n}": "done requests {n}",
    "마지막 활동 {when}": "last activity {when}",
    "활동 없음": "no activity",
    "보고 쉬는 중(변화 없음, 마지막 보고 {when})": "Reports paused (no changes, last report {when})",
    "없음": "none",
    "태그 (목표 없음)": "tags (no goal)",
    "목표 없음 — stoner goal add 이름 \"바라는 상태\" --due 날짜 --kr …": (
        "no goals — stoner goal add name \"desired state\" --due date --kr …"),
    "[목표] 열린 것 {n}": "[goals] {n} open",
    "#{old} 와 #{new} 둘 다 목표 — 하나를 stoner goal drop 한 뒤 합침": (
        "#{old} and #{new} are both goals — stoner goal drop one before merging"),
    "#{name} 는 열린 목표의 태그 — stoner goal done·drop 뒤에 그만 씀": (
        "#{name} is an open goal's tag — retire it after stoner goal done or drop"),
    "열림": "open",
    "달성": "done",
    "내림": "dropped",
    "{role} 담당이 세션 {sid} 로 바뀜 — 이 세션은 더는 이 목표의 담당이 아님": (
        "{role} is now led by session {sid} — this session no longer leads the goal"),
    "할 일": "requests",
    "작업": "work",
})
MAX_KR = 5
STATES = ("open", "done", "dropped")
STATE_LABEL = {"open": "열림", "done": "달성", "dropped": "내림"}


# ---------- 읽기 ----------

def _resolve(conn, name: str) -> str:
    """합친 옛 이름이면 지금 이름으로"""
    name = tags.clean(name)
    return tags.aliases(conn).get(name, name)


def orchestrator_goal(conn, sid: str) -> str | None:
    """열린 목표 담당 세션을 찾는다. 권한 확인에는 쓰지 않는다. 역할이 없던 세션은 최초 인계의 목표 태그와 오케스트레이터 지시를 함께 확인."""
    from stoner import ingress
    role = conn.execute("SELECT role FROM session_role WHERE session_id = ? AND role GLOB 'goal:?*' LIMIT 1",
                        (sid,)).fetchone()
    if role:
        name = role[0].removeprefix("goal:")
    else:
        row = conn.execute(
            "SELECT subject, body, tags FROM message WHERE kind = 'handoff' AND to_type = 'session' AND to_value = ? "
            "ORDER BY created_at, rowid LIMIT 1", (sid,)).fetchone()
        if not row or not row[2]:
            return None
        # 하위 워커도 같은 목표 태그를 받는다. 역할을 지시한 첫 줄만 이전 형식으로 인정한다.
        labels = (row[0] or "", ingress.work_title(None, row[1]) or "")
        candidates = {match[1].lower() for label in labels if (match := re.match(
            r"^(?:당신은\s+)?(?:goal|목표)\s+#?([^\s,]+)\s+(?:전용\s+)?(?:오케스트레이터|orchestrator)\b",
            label.strip(), re.I))}
        if len(candidates) != 1:
            return None
        name = candidates.pop()
        if name not in json.loads(row[2]):
            return None
    name = tags.aliases(conn).get(name, name)
    if not role and ingress.get_role(conn, f"goal:{name}"):
        return None
    return name if conn.execute("SELECT 1 FROM goal WHERE name = ? AND state = 'open'", (name,)).fetchone() else None


def resting_lead(conn, sid: str, task_id: int) -> bool:
    """턴을 끝내고 쉬는, 열린 목표의 담당 세션이고 task_id 가 그 역할을 준 할 일인지 (등록과 같은 시각에 기록된 인계. 나중에 다시 넘겨도 같은 할 일)."""
    return conn.execute(
        "SELECT 1 FROM session_role r JOIN goal g ON r.role = 'goal:' || g.name AND g.state = 'open' "
        "JOIN agent_session s ON s.session_id = r.session_id AND s.turn_ended_at >= COALESCE(s.last_prompt_at, 0) "
        "JOIN assignment a ON a.task_id = ? JOIN message m ON m.id = a.handoff_id AND m.kind = 'handoff' AND m.created_at = r.assigned_at "
        "WHERE r.session_id = ? LIMIT 1", (task_id, sid)).fetchone() is not None


def dispatcher_hint(verified: bool) -> str:
    why = t("발신 세션을 검증하지 못했습니다.") if not verified else t("현재 dispatcher가 아닙니다.")
    return why + " " + t("stoner role show로 dispatcher를 확인한 후 해당 세션에서 다시 요청하세요.")


def orchestrator_target(conn, sender: str, kind: str, to_type: str, to_value: str | None, verified: bool) -> str:
    """이미 떠 있는 세션을 담당자로 지정할 때의 확인. 받는 세션의 지금 전체 ID. 프로세스 목록을 읽으므로 쓰기 잠금 밖에서 부른다."""
    from stoner import ingress, mailbox, store
    if kind != "handoff" or to_type != "session":
        raise ValueError("goal_orchestrator requires a handoff to new or session:<id>")
    if not verified or not ingress.is_active_dispatcher(conn, sender):
        raise ValueError("goal_orchestrator requires a verified dispatcher · " + dispatcher_hint(verified))
    sid = store.resolve_session(conn, mailbox.session_target(conn, to_value or ""))
    if ingress.is_active_dispatcher(conn, sid):
        raise ValueError("the dispatcher cannot be a goal orchestrator")
    if not ingress.is_alive(conn, sid):
        raise ValueError(f"session {sid} is not running")
    return sid


def register_orchestrator(conn, name: str, sid: str, now: float, *, replace: bool = False) -> str:
    """담당자를 등록하고 옛 담당자가 못 받은 정기 보고 요청을 닫는다 (메시지 기록과 같은 쓰기 트랜잭션).
    기본은 종료가 확인된 담당자만 교체한다. replace: dispatcher 가 살아 있는 세션을 직접 지정한 경우 (orchestrator_target).
    기존 담당자의 생존 여부와 관계없이 교체하고, 종료 기록이 없는 옛 담당자에게 알린다."""
    from stoner import assignment, autonomy, ingress, lease_failover, mailbox
    if not isinstance(name, str):
        raise ValueError("goal_orchestrator must be a goal name")
    assignment.begin(conn)
    name = _require_open(conn, name)["name"]
    role = f"goal:{name}"
    old = ingress.get_role(conn, role)
    previous = []
    if replace:
        other = orchestrator_goal(conn, sid)
        if other and other != name:
            raise ValueError(f"session {sid} already leads goal:{other}")
        # 역할 등록 없이 첫 인계 제목으로만 판정되던 담당자도 포함 (등록하면 더는 담당자로 보지 않음)
        previous = [s for s, owned in autonomy._owners(conn) if owned == role and s != sid]
    elif old and not lease_failover.confirmed_ended(conn, old.session_id, now):
        raise ValueError(f"{role} already assigned")
    conn.execute("INSERT INTO session_role(role, session_id, assigned_at) VALUES (?, ?, ?) "
                 "ON CONFLICT(role) DO UPDATE SET session_id = excluded.session_id, assigned_at = excluded.assigned_at, "
                 "spawned_at = NULL", (role, sid, now))
    autonomy.close_reports(conn, role, sid, now)
    for s in previous:  # 깨우지 않는 event: 꺼진 세션이어도 무응답 경보를 만들지 않음
        mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=s, now=now,
                     body=t("{role} 담당이 세션 {sid} 로 바뀜 — 이 세션은 더는 이 목표의 담당이 아님", role=role, sid=sid[:8]))
    return name


def inherit_orchestrator(conn, owner: str, new: str, handoff: str | None, now: float) -> None:
    """역할을 준 인계가 승계됐을 때만 역할도 이동. 같은 세션의 다른 일은 제외.
    역할을 준 인계는 등록과 같은 시각에 기록된 것 (이미 다른 일을 하던 세션을 지정한 경우). 없으면 최초 인계."""
    from stoner import autonomy, mailbox
    first = conn.execute(
        "SELECT id, sender FROM message WHERE kind = 'handoff' AND to_type = 'session' AND to_value = ?1 "
        "ORDER BY created_at IN (SELECT assigned_at FROM session_role WHERE session_id = ?1 AND role GLOB 'goal:?*') DESC, "
        "created_at, rowid LIMIT 1", (owner,)).fetchone()
    if not first or first[0] != handoff or not (name := orchestrator_goal(conn, owner)):
        return
    role = f"goal:{name}"
    moved = conn.execute("UPDATE session_role SET session_id = ?, assigned_at = ? WHERE role = ? AND session_id = ?",
                         (new, now, role, owner))
    if not moved.rowcount:
        if not mailbox.assignment_mark(conn, "handoff", first[1], first[0]):
            return
        # 기존 형식도 확인된 dispatcher 배정만 영구 역할로 승계한다.
        conn.execute("INSERT INTO session_role(role, session_id, assigned_at) VALUES (?, ?, ?) "
                     "ON CONFLICT(role) DO NOTHING", (role, new, now))
    autonomy.close_reports(conn, role, new, now)


def get(conn, name: str) -> dict | None:
    row = conn.execute("SELECT name, desired_state, due_at, epic_key, state, created_at, closed_at FROM goal WHERE name = ?",
                       (_resolve(conn, name),)).fetchone()
    if not row:
        return None
    keys = ("name", "desired_state", "due_at", "epic_key", "state", "created_at", "closed_at")
    goal = dict(zip(keys, row))
    goal["krs"] = [dict(zip(("seq", "text", "done_at", "evidence", "by_session"), r)) for r in conn.execute(
        "SELECT seq, text, done_at, evidence, by_session FROM goal_key_result WHERE goal = ? AND removed_at IS NULL "
        "ORDER BY seq", (goal["name"],))]
    return goal


def names(conn, state: str | None = "open") -> list[str]:
    q, args = "SELECT name FROM goal", ()
    if state:
        q, args = q + " WHERE state = ?", (state,)
    return [r[0] for r in conn.execute(q + " ORDER BY due_at, name", args)]


def role_summary(conn) -> tuple[int, dict[str, str]]:
    """Open goal count and explicit lead labels for task lists. Never infer roles from titles."""
    rows = conn.execute(
        "SELECT g.name, s.session_id FROM goal g LEFT JOIN session_role r ON r.role='goal:' || g.name "
        "LEFT JOIN agent_session s ON s.session_id=r.session_id AND s.ended_at IS NULL "
        "WHERE g.state='open' ORDER BY g.name"
    ).fetchall()
    return len(rows), {sid: name for name, sid in rows if sid}


def session_groups(conn, live, now: float, *, include_registered=False) -> list[dict]:
    """Open goals for Top. Only an explicit role identifies a lead, even on a pathless session."""
    from stoner import tasks
    groups = {}
    for name, due, owner, done, total in conn.execute(
        "SELECT g.name, g.due_at, r.session_id, count(k.done_at), count(k.seq) FROM goal g "
        "LEFT JOIN session_role r ON r.role='goal:' || g.name "
        "LEFT JOIN goal_key_result k ON k.goal=g.name AND k.removed_at IS NULL "
        "WHERE g.state='open' GROUP BY g.name ORDER BY g.due_at, g.name"
    ):
        groups[name] = {
            "name": name, "due": datetime.fromtimestamp(due).date().isoformat(), "done": done, "total": total,
            **({"registered": owner, "task_states": {}, "working_owners": set()} if include_registered else {}),
            "owner": owner if owner in live else None,
            "status": "live" if owner in live else "offline" if owner else "unassigned",
            "workers": [], "open_tasks": 0, "working_tasks": 0,
        }
    if not groups:
        return list(groups.values())

    # A removed task tag or an old assignment must not come back via the original handoff.
    linked = set()
    goal_rows = list(tasks.goal_rows(conn, now))
    task_tags = tags.by_task(conn, [row.task.id for row in goal_rows])
    for row in goal_rows:
        for name in task_tags.get(row.task.id, ()):
            group = groups.get(name)
            if not group:
                continue
            if include_registered:
                group["task_states"][row.task.id] = row.shown_state
                if row.shown_state == "working":
                    group["working_owners"].add(row.task.owner)
            if row.task.state in tasks.OPEN_STATES:
                group["open_tasks"] += 1
                group["working_tasks"] += int(row.shown_state == "working")
                linked.add((name, row.task.owner))
    if not live:
        return list(groups.values())
    # A lead can delegate directly without creating a dispatcher task. Use the
    # current role and a matching handoff tag together, never the message title.
    # Match idx_message_addr for live recipients without scanning the full mailbox.
    aliases = tags.aliases(conn)
    for name, sid, tag in conn.execute(
        "SELECT g.name, m.to_value, j.value FROM goal g JOIN session_role r ON r.role='goal:' || g.name "
        "JOIN message m ON m.sender=r.session_id JOIN json_each(CASE WHEN json_valid(m.tags) THEN m.tags END) j "
        "WHERE g.state='open' AND m.kind='handoff' AND m.to_type='session' AND m.tags IS NOT NULL "
        "AND m.to_type || ':' || m.to_value IN (SELECT 'session:' || value FROM json_each(?)) "
        "AND m.state IN ('submitted','accepted','working') "
        "AND (m.state!='submitted' OR m.expires_at IS NULL OR m.expires_at>?) "
        "AND NOT EXISTS (SELECT 1 FROM task WHERE handoff_id=m.id) "
        "AND NOT EXISTS (SELECT 1 FROM message_unverified_sender WHERE message_id=m.id)", (json.dumps(list(live)), now)
    ):
        if aliases.get(tag, tag) == name:
            linked.add((name, sid))
    roles = {sid for sid, in conn.execute("SELECT session_id FROM session_role")}
    for name, sid in linked:
        if name in groups and sid in live and sid not in roles:
            groups[name]["workers"].append(sid)
    for group in groups.values():
        group["workers"].sort(key=lambda sid: (-live[sid]["seen"], sid))
    return list(groups.values())


def ownership(conn, now: float) -> dict[str, dict]:
    """Use the same process snapshot rules as Top, without syncing session records."""
    from stoner import agents, store
    processes = agents.live_sessions()
    ids = store.live_ids(conn, processes)
    live = {sid: {"seen": seen} for sid, agent, ended, pid, seen in conn.execute(
        "SELECT session_id, agent, ended_at, pid, last_seen_at FROM agent_session WHERE continued_in IS NULL"
    ) if store.is_live(processes, ids, agent, sid, ended, pid)}
    return {group["name"]: group for group in session_groups(conn, live, now, include_registered=True)}


def task_counts(group: dict, *, compact=False) -> str:
    if compact:
        return t("진행 중 {working} · 접속 작업자 {workers}", working=group["working_tasks"], workers=len(group["workers"]))
    return t("열린 할 일 {n} · 진행 중 {working} · 접속 작업자 {workers}",
             n=group["open_tasks"], working=group["working_tasks"], workers=len(group["workers"]))


def ownership_line(conn, group: dict) -> str:
    """Only suggest live, unassigned workers on a current working task. Never change a role."""
    status = {"live": "목표 담당 접속", "offline": "목표 담당 미접속", "unassigned": "목표 담당 미배정"}
    label = t(status[group["status"]])
    if group["status"] != "unassigned":
        label += " " + group["registered"]
    parts = [label, task_counts(group)]
    if not group["owner"] and group["workers"] and group["working_tasks"]:
        for sid in group["workers"]:
            if (sid in group["working_owners"]
                    and not conn.execute("SELECT 1 FROM session_guard WHERE session_id=?", (sid,)).fetchone()
                    and orchestrator_goal(conn, sid) in (None, group["name"])):
                parts.append(t("담당 후보 {sid}", sid=sid))
                break
    return " · ".join(parts)


def workload(conn, name: str, units: list[str], since: float | None = None, until: float | None = None) -> dict:
    """태그가 붙은 작업량: 작업 수 · PR 수(머지) · 끝난 할 일 수 · 마지막 활동. since 를 주면 그 기간 안 것만 셈."""
    lo, hi = since or 0, until or 1e18
    q = ",".join("?" * len(units))
    last_by_unit = dict(conn.execute(
        f"SELECT w.work_unit_id, MAX(COALESCE(sw.worked_at, 0), COALESCE(w.last_active_at, 0)) FROM worktree w "
        f"LEFT JOIN session_worktree sw ON sw.worktree_path = w.path WHERE w.work_unit_id IN ({q}) "
        f"GROUP BY w.work_unit_id", units).fetchall()) if units else {}
    prs = conn.execute(f"SELECT state, COALESCE(created_at, first_seen_at), merged_at FROM pull_request "
                       f"WHERE work_unit_id IN ({q})", units).fetchall() if units else []
    task_rows = conn.execute(
        "SELECT k.state, k.done_at, k.updated_at FROM task_tag g JOIN task k ON k.id = g.task_id "
        "WHERE g.tag = ? AND g.removed_at IS NULL", (name,)).fetchall()
    in_range = lambda ts: ts is not None and lo <= ts < hi  # noqa: E731
    active_units = [u for u in units if since is None or in_range(last_by_unit.get(u))]
    pr_rows = [p for p in prs if since is None or in_range(p[1]) or in_range(p[2])]
    done_tasks = [k for k in task_rows if k[0] == "done" and (since is None or in_range(k[1]))]
    stamps = [v for v in last_by_unit.values() if v] + [p[2] or p[1] for p in prs if p[2] or p[1]] + [
        k[2] for k in task_rows if k[2]]
    return {"units": len(active_units), "prs": len(pr_rows),
            "merged": sum(1 for p in pr_rows if (p[0] == "MERGED" if since is None else in_range(p[2]))),
            "done_tasks": len(done_tasks), "last": max(stamps, default=None)}


def _units_by_tag(conn, unit_tags: dict[str, list[str]] | None = None) -> dict[str, list[str]]:
    if unit_tags is None:
        unit_tags = tags.by_unit(conn)
    out: dict[str, list[str]] = {}
    for unit, names_ in unit_tags.items():
        for n in names_:
            out.setdefault(n, []).append(unit)
    return out


def _work_text(w: dict, now: float) -> str:
    from stoner import report
    parts = [t("작업 {n}", n=w["units"])]
    if w["prs"]:
        parts.append(t("PR {n}(머지 {merged})", n=w["prs"], merged=w["merged"]))
    if w["done_tasks"]:
        parts.append(t("끝난 할 일 {n}", n=w["done_tasks"]))
    parts.append(t("마지막 활동 {when}", when=report.ago(w["last"], now)) if w["last"] else t("활동 없음"))
    return " · ".join(parts)


def _due_text(due_at: float | None, now: float) -> str:
    if not due_at:
        return "-"
    days = (datetime.fromtimestamp(due_at).date() - datetime.fromtimestamp(now).date()).days
    return f"D-{days}" if days > 0 else ("D-day" if days == 0 else t("{n}일 지남", n=-days))


def render(conn, goal: dict, now: float, work: dict | None = None, *, group=None) -> list[str]:
    done = sum(1 for k in goal["krs"] if k["done_at"])
    head = t("목표 #{name} · 핵심 결과 {done}/{total} · {due}", name=goal["name"], done=done, total=len(goal["krs"]),
             due=_due_text(goal["due_at"], now))
    if goal["state"] != "open":
        head += f" · {t(STATE_LABEL[goal['state']])}"
    out = [head, "  " + t("바라는 상태: {text}", text=goal["desired_state"])]
    if group:
        out.insert(1, "  " + ownership_line(conn, group))
    for k in goal["krs"]:
        mark = "✓" if k["done_at"] else "·"
        line = f"  {mark} {k['seq']}. {k['text']}"
        if k["done_at"]:
            line += "    " + t("근거: {text}", text=_first_line(k["evidence"]))
        out.append(line)
    extra = [_work_text(work, now)] if work else []
    if goal["epic_key"]:
        extra.append(t("에픽 {key}", key=goal["epic_key"]))
    if extra:
        out.append("  " + t("보조: {text}", text=" · ".join(extra)))
    return out


def _first_line(text: str | None) -> str:
    return next((x.strip() for x in (text or "").splitlines() if x.strip()), "")


def block(conn, now: float, since: float | None = None, until: float | None = None, *,
          unit_tags: dict[str, list[str]] | None = None) -> list[str]:
    """status·report 의 목표 블록: 열린 목표마다 핵심 결과 n/m + 작업량(보조), 그 아래 목표 없는 정의된 태그의 작업량.
    since 가 없으면(status) 작업량은 누적, 태그 줄은 최근 7일 안에 활동한 것만. since 가 있으면(report) 그 기간 것만."""
    tags.seed(conn)
    by_tag = _units_by_tag(conn, unit_tags)
    out: list[str] = []
    for name in names(conn):
        goal = get(conn, name)
        out += render(conn, goal, now, workload(conn, name, by_tag.get(name, []), since, until))
    goal_names = set(names(conn, None))
    lo = since if since is not None else now - 7 * 86400
    rows = []
    for name in tags.definitions(conn):
        if name in goal_names:
            continue
        units = by_tag.get(name, [])
        w = workload(conn, name, units, since, until)
        if not w["last"] or w["last"] < lo or (since is not None and not (w["units"] or w["prs"] or w["done_tasks"])):
            continue
        rows.append((w["last"], name, w))
    if rows:
        if out:
            out.append("")
        out.append(t("태그 (목표 없음)"))
        width = max(len(n) for _, n, _ in rows) + 1
        out += [f"  #{name:<{width}}  {_work_text(w, now)}" for _, name, w in sorted(rows, key=lambda r: -r[0])]
    return out


def listing(conn, now: float) -> str:
    """`stoner goal`: 열린 목표 전체 + 닫힌 목표 이름 한 줄씩"""
    by_tag = _units_by_tag(conn, tags.read_by_unit(conn))
    groups = ownership(conn, now)
    out: list[str] = []
    for name in names(conn):
        if out:
            out.append("")
        out += render(conn, get(conn, name), now, workload(conn, name, by_tag.get(name, [])), group=groups.get(name))
    closed = [g for g in (get(conn, n) for n in names(conn, None)) if g["state"] != "open"]
    if closed:
        out += [""] * bool(out) + [f"#{g['name']}  {t(STATE_LABEL[g['state']])} · {g['desired_state']}" for g in closed]
    return "\n".join(out) or t("목표 없음 — stoner goal add 이름 \"바라는 상태\" --due 날짜 --kr …")


def show(conn, name: str, root: str, now: float) -> str:
    """목표 하나: 블록 + 핵심 결과 근거 전체 + 묶인 할 일·작업 (태그 show 와 같은 목록)"""
    from stoner import autonomy
    goal = _require(conn, name)
    by_tag = _units_by_tag(conn, tags.read_by_unit(conn))
    group = ownership(conn, now).get(goal["name"])
    out = render(conn, goal, now, workload(conn, goal["name"], by_tag.get(goal["name"], [])), group=group)
    role = "goal:" + goal["name"]
    for sid, owned in autonomy._owners(conn):
        if owned == role and autonomy.policy(conn, role)[0] == "high" and conn.execute(
                "SELECT 1 FROM watchdog WHERE kind='autonomy' AND ref=? AND tried='idle'", (f"{role}/{sid}",)).fetchone():
            last, = conn.execute("SELECT MAX(created_at) FROM message WHERE to_type || ':' || to_value='session:' || ? "
                                 "AND sender='stoner' AND kind='event' AND instr(body,?)=1", (sid, autonomy._report_head(role))).fetchone()
            when = datetime.fromtimestamp(last).strftime("%Y-%m-%d %H:%M") if last is not None else t("없음")
            out.append("  " + t("보고 쉬는 중(변화 없음, 마지막 보고 {when})", when=when))
            break
    for k in goal["krs"]:
        if k["done_at"] and "\n" in (k["evidence"] or ""):
            out.append(f"  {k['seq']}. " + t("근거: {text}", text=k["evidence"].strip()))
    tag_lines = tags.show(conn, goal["name"], root, now, task_states=group["task_states"] if group else {})
    tag_lines = tag_lines.splitlines()[2:]  # 첫 두 줄(정의·설명)은 빼고 할 일·작업만
    return "\n".join(out + tag_lines)


# ---------- 쓰기 ----------

def _require(conn, name: str) -> dict:
    goal = get(conn, name)
    if not goal:
        raise ValueError(t("#{name} 는 목표 아님", name=tags.clean(name)))
    return goal


def _require_open(conn, name: str) -> dict:
    goal = _require(conn, name)
    if goal["state"] != "open":
        raise ValueError(t("#{name} 는 열린 목표 아님 ({state})", name=goal["name"], state=t(STATE_LABEL[goal["state"]])))
    return goal


def may_change(conn, caller: str | None) -> None:
    """만들기·고치기·닫기는 터미널(세션 아님)이나 dispatcher 만."""
    if caller is None:
        return
    from stoner import tasks
    if not tasks._is_dispatcher(conn, caller):
        raise ValueError(t("목표 만들기·고치기·닫기는 터미널이나 dispatcher 만 (사용자 확인 후)"))


def parse_due(text: str | None) -> float:
    if not (text or "").strip():
        raise ValueError(t("기한 필요 (--due 2026-12-31)"))
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text.strip()):
        raise ValueError(t("기한 형식: YYYY-MM-DD"))
    try:  # 그날 끝까지
        return datetime.strptime(text.strip(), "%Y-%m-%d").replace(hour=23, minute=59, second=59).timestamp()
    except ValueError:
        raise ValueError(t("기한 형식: YYYY-MM-DD")) from None


def _clean_krs(krs) -> list[str]:
    return [k.strip() for k in krs or () if k and k.strip()]


def add(conn, name: str, desired: str, due: str | None, krs, now: float, *, epic: str | None = None,
        by: str | None = None) -> str:
    """목표 만들기. 정의된 태그면 그 태그를 올림, 없으면 바라는 상태를 설명으로 태그도 같이 만듦. commit 은 부르는 쪽."""
    if not (name or "").strip():
        raise ValueError(t("목표 이름 필요"))
    name = _resolve(conn, name)
    desired = (desired or "").strip()
    if not desired:
        raise ValueError(t("바라는 상태 필요"))
    due_at = parse_due(due)
    krs = _clean_krs(krs)
    if not 1 <= len(krs) <= MAX_KR:
        raise ValueError(t("핵심 결과 1~{max}개 필요 (--kr, 3~5개 권장)", max=MAX_KR))
    old = conn.execute("SELECT state FROM goal WHERE name = ?", (name,)).fetchone()
    if old and old[0] == "open":
        raise ValueError(t("#{name} 는 이미 열린 목표", name=name))
    tags.seed(conn)
    row = conn.execute("SELECT retired_at FROM tag_def WHERE name = ?", (name,)).fetchone()
    notes = []
    if row and row[0]:
        raise ValueError(t("#{name} 는 그만 쓰는 태그 — 다시 쓰려면 stoner tag def", name=name))
    if row:
        units = sum(1 for names_ in tags.by_unit(conn).values() if name in names_)
        n_tasks = conn.execute("SELECT COUNT(*) FROM task_tag WHERE tag = ? AND removed_at IS NULL", (name,)).fetchone()[0]
        notes.append(t("기존 태그를 목표로 올림 — 작업 {units} · 할 일 {tasks} 가 따라옴", units=units, tasks=n_tasks))
    else:
        tags.define(conn, name, desired, now, by=by)
        notes.append(tags.new_notice(conn, name))
    conn.execute(
        "INSERT INTO goal (name, desired_state, due_at, epic_key, state, created_by, decided_via, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, 'open', ?, ?, ?, ?) ON CONFLICT (name) DO UPDATE SET desired_state = excluded.desired_state, "
        "due_at = excluded.due_at, epic_key = excluded.epic_key, state = 'open', created_by = excluded.created_by, "
        "decided_via = excluded.decided_via, updated_at = excluded.updated_at, closed_at = NULL",
        (name, desired, due_at, _epic(epic), by, "dispatcher" if by else "terminal", now, now))
    conn.execute("UPDATE goal_key_result SET removed_at = ? WHERE goal = ? AND removed_at IS NULL", (now, name))
    start = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM goal_key_result WHERE goal = ?", (name,)).fetchone()[0]
    # 다시 만든 목표는 번호를 1부터 새로 (옛 줄은 removed_at 으로 남기고 seq 만 뒤로 밀어 둠)
    conn.execute("UPDATE goal_key_result SET seq = seq + ? WHERE goal = ? AND removed_at IS NOT NULL",
                 (start + len(krs), name))
    conn.executemany("INSERT INTO goal_key_result (goal, seq, text, created_at) VALUES (?, ?, ?, ?)",
                     [(name, i, k, now) for i, k in enumerate(krs, 1)])
    return "\n".join([t("목표 #{name} 만듦", name=name)] + notes)


def _epic(epic: str | None) -> str | None:
    return (epic or "").strip().upper() or None


def update(conn, name: str, now: float, *, desired: str | None = None, due: str | None = None,
           epic: str | None = None, kr_add=(), kr_rm=()) -> str:
    """목표 고치기. epic 빈 글자("")는 뗌. kr_rm: 핵심 결과 번호 (지우지 않고 removed_at). commit 은 부르는 쪽."""
    goal = _require_open(conn, name)
    name = goal["name"]
    kr_add = _clean_krs(kr_add)
    if desired is None and due is None and epic is None and not kr_add and not kr_rm:
        raise ValueError(t("바꿀 것 없음"))
    live = {k["seq"] for k in goal["krs"]}
    rm = set()
    for n in kr_rm:
        try:
            seq = int(str(n).strip().lstrip("#"))
        except ValueError:
            raise ValueError(t("핵심 결과 {n} 없음", n=n)) from None
        if seq not in live:
            raise ValueError(t("핵심 결과 {n} 없음", n=n))
        rm.add(seq)
    if not 1 <= len(live - rm) + len(kr_add) <= MAX_KR:
        raise ValueError(t("핵심 결과 1~{max}개 필요 (--kr, 3~5개 권장)", max=MAX_KR))
    sets, args = ["updated_at = ?"], [now]
    if desired is not None:
        if not desired.strip():
            raise ValueError(t("바라는 상태 필요"))
        sets.append("desired_state = ?")
        args.append(desired.strip())
    if due is not None:
        sets.append("due_at = ?")
        args.append(parse_due(due))
    if epic is not None:
        sets.append("epic_key = ?")
        args.append(_epic(epic))
    conn.execute(f"UPDATE goal SET {', '.join(sets)} WHERE name = ?", (*args, name))
    conn.executemany("UPDATE goal_key_result SET removed_at = ? WHERE goal = ? AND seq = ?", [(now, name, s) for s in rm])
    top = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM goal_key_result WHERE goal = ?", (name,)).fetchone()[0]
    conn.executemany("INSERT INTO goal_key_result (goal, seq, text, created_at) VALUES (?, ?, ?, ?)",
                     [(name, top + i, k, now) for i, k in enumerate(kr_add, 1)])
    return t("목표 #{name} 고침", name=name)


def check(conn, name: str, seq, evidence: str | None, now: float, session: str | None = None) -> str:
    """핵심 결과 체크 (어느 세션이나, 근거 필수). 전부 체크되면 달성 후보 안내 — 닫기는 사용자 확인 후 goal done."""
    goal = _require_open(conn, name)
    if not (evidence or "").strip():
        raise ValueError(t("근거 필요 (--evidence PR URL·명령 결과·메모)"))
    try:
        seq = int(str(seq).strip().lstrip("#"))
    except ValueError:
        raise ValueError(t("핵심 결과 {n} 없음", n=seq)) from None
    if seq not in {k["seq"] for k in goal["krs"]}:
        raise ValueError(t("핵심 결과 {n} 없음", n=seq))
    conn.execute("UPDATE goal_key_result SET done_at = ?, evidence = ?, by_session = ? WHERE goal = ? AND seq = ? "
                 "AND removed_at IS NULL", (now, evidence.strip(), session, goal["name"], seq))
    conn.execute("UPDATE goal SET updated_at = ? WHERE name = ?", (now, goal["name"]))
    out = t("목표 #{name} · 핵심 결과 {n} 체크", name=goal["name"], n=seq)
    if all(k["done_at"] or k["seq"] == seq for k in goal["krs"]):
        out += "\n" + t("모든 핵심 결과 체크됨 → 달성 후보 (사용자 확인 후 stoner goal done {name})", name=goal["name"])
    return out


def close(conn, name: str, state: str, now: float) -> str:
    """done·dropped. 태그·작업은 그대로 남음. commit 은 부르는 쪽."""
    goal = _require_open(conn, name)
    conn.execute("UPDATE goal SET state = ?, closed_at = ?, updated_at = ? WHERE name = ?", (state, now, now, goal["name"]))
    conn.execute("DELETE FROM session_role WHERE role = ?", (f"goal:{goal['name']}",))
    return (t("목표 #{name} 달성", name=goal["name"]) if state == "done"
            else t("목표 #{name} 내림 (태그 #{name} 는 남음)", name=goal["name"]))


# ---------- 태그 조작과 맞추기 (tags.merge_tag·retire 가 부름) ----------

def before_merge(conn, old: str, new: str) -> None:
    """old → new 합치기 전: 둘 다 목표면 거부 (핵심 결과를 기계적으로 못 합침)."""
    both = conn.execute("SELECT COUNT(*) FROM goal WHERE name IN (?, ?)", (old, new)).fetchone()[0]
    if both == 2:
        raise ValueError(t("#{old} 와 #{new} 둘 다 목표 — 하나를 stoner goal drop 한 뒤 합침", old=old, new=new))


def after_merge(conn, old: str, new: str) -> None:
    """old 만 목표였으면 목표가 새 이름을 따라감 (rename)"""
    conn.execute("UPDATE session_role SET role = ? WHERE role = ?", (f"goal:{new}", f"goal:{old}"))
    conn.execute("UPDATE goal SET name = ? WHERE name = ?", (new, old))
    conn.execute("UPDATE goal_key_result SET goal = ? WHERE goal = ?", (new, old))


def before_retire(conn, name: str) -> None:
    if conn.execute("SELECT 1 FROM goal WHERE name = ? AND state = 'open'", (name,)).fetchone():
        raise ValueError(t("#{name} 는 열린 목표의 태그 — stoner goal done·drop 뒤에 그만 씀", name=name))


# ---------- 명령 (CLI `stoner goal`·MCP goal 도구 공통) ----------

def command(conn, action: str | None, name: str | None, now: float, *, caller: str | None, root: str,
            desired: str | None = None, due: str | None = None, krs=(), epic: str | None = None, kr_rm=(),
            seq=None, evidence: str | None = None) -> str:
    """잘못된 입력은 ValueError. add·set·done·drop 은 터미널·dispatcher 만, check 는 어느 세션이나."""
    if not action or action == "list":
        return listing(conn, now)
    if not (name or "").strip():
        raise ValueError(t("목표 이름 필요"))
    if action == "show":
        return show(conn, name, root, now)
    with conn:
        if action == "check":
            return check(conn, name, seq, evidence, now, caller)
        may_change(conn, caller)
        if action == "add":
            return add(conn, name, desired, due, krs, now, epic=epic, by=caller)
        if action == "set":
            return update(conn, name, now, desired=desired, due=due, epic=epic, kr_add=krs, kr_rm=kr_rm)
        if action in ("done", "drop"):
            return close(conn, name, "done" if action == "done" else "dropped", now)
    raise ValueError(action)
