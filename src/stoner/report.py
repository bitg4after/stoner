"""DB(SSOT)만 읽어 현황을 보여줌. 네트워크·git 호출 없음 → 즉시 응답."""
import json
import sqlite3
import time
from collections import defaultdict

from stoner import agents, classify, i18n, shared, store, tags

PR_MARK = {"MERGED": "✓", "OPEN": "○", "CLOSED": "✗"}

_EN = {
    "[메모] 열린 것 {n}개 → stoner memo 로 전체 보기": "[memos] {n} open → stoner memo for all",
    "(티켓 없음) ": "(no ticket) ",
    "(상위 {key} {type})": "(parent {key} {type})",
    "· 마지막 {when}": "· last {when}",
    "마지막 {when}": "last activity {when}",
    "활성": "active",
    "종료": "ended",
    "세션": "session",
    "--json 은 할 일표만 (티켓·--untracked 와 같이 못 씀)": "--json prints only the request board (not with a ticket or --untracked)",
    "기록 없음 → stoner sync 먼저 실행": "no records → run stoner sync first",
    "{ticket} 기록 없음": "no records for {ticket}",
    "[티켓 없는 작업] {n}건 → ticket-create 스킬로 티켓화 후 브랜치/worktree 이름에 키 반영":
        "[work without ticket] {n} → create a ticket with the ticket-create skill, then put the key in the "
        "branch/worktree name",
    "작업 단위 {units}개 (티켓 없음 {untracked}) · 활성 세션 {live}개 · 정리 대상 자동 {auto} / 확인 {ask} · 마지막 sync {when}":
        "{units} work units ({untracked} without ticket) · {live} active sessions · "
        "cleanup: {auto} auto / {ask} review · last sync {when}",
    "지금 작업 중 (활성 세션 있음)": "working now (active session)",
    "참고만": "looked only",
    "[티켓 끝남 · worktree 남음] {n}  → stoner clean 로 정리 후보 확인":
        "[ticket closed · worktree left] {n}  → see cleanup candidates with stoner clean",
    "활성 세션 {n}": "{n} active sessions",
    "worktree {n}개 · 마지막 {when}": "{n} worktrees · last {when}",
    "최근 {days}일 활동": "active in last {days}d",
    "그 외": "other",
    "[기준 checkout 에서 시작한 활성 세션] {paths}": "[active sessions started in base checkout] {paths}",
    "{path} (활성 {n})": "{path} (active {n})",
    "  → 이 세션들의 worktree 는 위 작업 단위에 표시됨": "  → worktrees touched by these sessions are listed under the work units above",
    "그 외 {n}개는 --all 로 확인": "{n} others: use --all",
    "정리: stoner clean (자동 {auto}건 dry-run) · 티켓화 필요 {n}건": "cleanup: stoner clean ({auto} auto, dry-run) · {n} need a ticket",
    "이벤트 없음 (첫 sync 는 backfill 이라 표시 안 함)": "no events (the first sync is a backfill and is not shown)",
}
t = i18n.translator(_EN)


def ago(ts: float | None, now: float) -> str:
    if ts is None:
        return "-"
    sec = max(0, now - ts)
    for key, size in (("ago.days", 86400), ("ago.hours", 3600), ("ago.minutes", 60)):
        if sec >= size:
            return shared.text(key, n=int(sec // size))
    return shared.text("ago.now")


# store.is_live 가 참일 수 있는 세션: 프로세스 목록에 있거나 종료 기록이 없음
_MAYBE_LIVE = "SELECT session_id FROM agent_session WHERE ended_at IS NULL UNION SELECT value FROM json_each(?)"


def _load(conn: sqlite3.Connection, live=None, *, live_only: bool = False):
    """live: agents.live_sessions() 결과를 이미 구했으면 넘김 (프로세스 조회를 두 번 하지 않게).
    live_only: 살아 있는 세션만 (top 처럼 끝난 세션의 worktree 기록을 안 쓰는 화면)."""
    units = {r[0]: dict(zip(("id", "ticket_key", "parent_key", "parent_type", "title", "jira_status", "origin",
                             "jira_category"), r))
             for r in conn.execute("SELECT id, ticket_key, parent_key, parent_type, title, jira_status, origin, "
                                   "jira_category FROM work_unit")}
    wts = defaultdict(list)
    for path, repo, branch, uid, local, tier, reasons, last, is_base in conn.execute(
            "SELECT path, repo, branch, work_unit_id, local_state, tier, reasons, last_active_at, is_base "
            "FROM worktree WHERE removed_at IS NULL"):
        wts[uid].append(dict(path=path, repo=repo, branch=branch, local=local, tier=tier,
                             reasons=json.loads(reasons or "[]"), last=last, is_base=bool(is_base)))
    prs = defaultdict(list)
    for uid, number, base, state in conn.execute(
            "SELECT work_unit_id, number, base, state FROM pull_request ORDER BY number"):
        prs[uid].append(f"#{number}{PR_MARK.get(state, '?')}{base}")
    sessions = defaultdict(dict)
    live = agents.live_sessions() if live is None else live
    ids = store.live_ids(conn, live)
    for path, sid, agent, version, env, pid, ended, seen, worked in conn.execute(
            "SELECT w.worktree_path, s.session_id, s.agent, s.agent_version, s.env_stack, s.pid, s.ended_at, "
            "w.last_seen_at, w.worked_at FROM " + (
                f"({_MAYBE_LIVE}) c CROSS JOIN session_worktree w ON w.session_id = c.session_id JOIN agent_session s ON s.session_id = c.session_id "
                # 모든 세션을 읽을 때와 같은 순서 (경로가 처음 기록된 차례)
                "ORDER BY (SELECT MIN(o.rowid) FROM session_worktree o WHERE o.worktree_path = w.worktree_path), w.rowid"
                if live_only else "session_worktree w JOIN agent_session s USING (session_id)"),
            (json.dumps(list(ids)),) if live_only else ()):
        alive = store.is_live(live, ids, agent, sid, ended, pid)
        if alive or not live_only:
            sessions[path][sid] = dict(agent=agent, version=version, env=env, live=alive, seen=seen, worked=worked is not None)
    return units, wts, prs, sessions


def pathless_live(conn: sqlite3.Connection, live) -> dict[str, dict]:
    """worktree 기록이 하나도 없는 살아 있는 세션 (git 저장소 밖에서 뜬 세션. 예: stoner listen 이 띄운 dispatcher).
    _load 의 sessions 는 worktree 기준이라 여기 든 세션은 빠져 있음."""
    ids = store.live_ids(conn, live)
    out = {}
    for sid, agent, version, env, pid, ended, seen in conn.execute(
            "SELECT session_id, agent, agent_version, env_stack, pid, ended_at, last_seen_at FROM agent_session s "
            f"WHERE s.session_id IN ({_MAYBE_LIVE}) AND continued_in IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM session_worktree w WHERE w.session_id = s.session_id) ORDER BY s.rowid", (json.dumps(list(ids)),)):
        if store.is_live(live, ids, agent, sid, ended, pid):
            out[sid] = dict(agent=agent, version=version, env=env, live=True, seen=seen, worked=False)
    return out


def _unit_sessions(unit_wts, sessions) -> dict[str, dict]:
    merged: dict[str, dict] = {}
    for w in unit_wts:
        for sid, s in sessions.get(w["path"], {}).items():
            if sid not in merged:
                merged[sid] = dict(s)
            else:
                merged[sid]["seen"] = max(merged[sid]["seen"], s["seen"])
                merged[sid]["worked"] = merged[sid]["worked"] or s["worked"]
    return merged


def working_live(unit_sessions) -> bool:
    """살아 있는 세션 중 이 작업 단위 worktree 에서 실제로 작업한 세션이 있는지. 참고로만 본 세션은 안 셈."""
    return any(s["live"] and s["worked"] for s in unit_sessions.values())


def is_closed(unit) -> bool:
    """Jira 에서 끝난 티켓 (완료·취소 등 done 범주)."""
    return unit.get("jira_category") == "done"


def _recent_events(conn, uid, limit):
    return conn.execute("SELECT ts, summary FROM event_log WHERE work_unit_id = ? AND source != 'backfill' "
                        "ORDER BY ts DESC LIMIT ?", (uid, limit)).fetchall()


def _render_unit(conn, unit, unit_wts, unit_prs, unit_sessions, now, root, events=2) -> list[str]:
    last = max((w["last"] for w in unit_wts if w["last"]), default=None)
    label = unit["ticket_key"] or t("(티켓 없음) ") + unit["id"].removeprefix("untracked:").removeprefix(root)
    head = f"{label:<10}{unit['jira_status'] or '-':<10} {(unit['title'] or '')[:50]}"  # 상태가 10자를 넘어도 제목과 붙지 않게
    if unit["parent_key"]:
        head += "  " + t("(상위 {key} {type})", key=unit["parent_key"], type=unit["parent_type"] or "")
    if unit.get("tags"):
        head += "  " + tags.label(unit["tags"])
    lines = [f"{head}  " + t("· 마지막 {when}", when=ago(last, now))]
    for w in unit_wts:
        path = w["path"].removeprefix(root)
        lines.append(f"    worktree {path}  {w['local']}  [{classify.tier_label(w['tier'])}]")
    if unit_prs:
        lines.append(f"    PR {' '.join(unit_prs)}")
    for s in sorted(unit_sessions.values(), key=lambda s: -s["seen"]):
        state = t("활성") if s["live"] else t("종료")
        note = "" if s["worked"] else " · " + t("참고만")
        lines.append(f"    {t('세션')} {s['agent']} {s['version'] or '?'} ({s['env'] or '-'}) · {state} · "
                     f"{ago(s['seen'], now)}{note}")
    for ts, summary in _recent_events(conn, unit["id"], events):
        lines.append(f"    · {time.strftime('%m-%d %H:%M', time.localtime(ts))} {i18n.tr(summary)}")
    return lines


def status(conn: sqlite3.Connection, now: float, root: str, ticket: str | None = None,
           show_all: bool = False, recent_days: int = 7, untracked_only: bool = False, tag: str | None = None) -> str:
    # Resolve the language once, including the Homebrew DB path lookup.
    with i18n.using_language(i18n.lang()):
        return _status(conn, now, root, ticket, show_all, recent_days, untracked_only, tag)


def _status(conn, now, root, ticket, show_all, recent_days, untracked_only, tag) -> str:
    units, wts, prs, sessions = _load(conn)
    if not units:
        from stoner import updates
        return t("기록 없음 → stoner sync 먼저 실행") + (f"\n↑ {notice}" if (notice := updates.notice(conn)) else "")
    unit_tags = tags.by_unit(conn)
    for u, unit in units.items():
        unit["tags"] = unit_tags.get(u, [])
    if tag:
        name = tags.clean(tag)
        units = {u: unit for u, unit in units.items() if name in unit["tags"]}
    root = root.rstrip("/") + "/"
    out: list[str] = []

    if ticket:
        unit = units.get(ticket)
        if not unit:
            return t("{ticket} 기록 없음", ticket=ticket)
        out += _render_unit(conn, unit, wts[ticket], prs[ticket], _unit_sessions(wts[ticket], sessions), now, root,
                            events=50)
        return "\n".join(out)

    def is_base(uid):
        return wts[uid] and all(w["is_base"] for w in wts[uid])

    active_units = [u for u in units if wts[u] and not is_base(u)]
    live_sessions = {sid for path in sessions for sid, s in sessions[path].items() if s["live"]}
    tiers = defaultdict(int)
    for u in active_units:
        for w in wts[u]:
            tiers[w["tier"]] += 1
    untracked = [u for u in active_units if units[u]["origin"] == "untracked"]
    last_sync = conn.execute("SELECT MAX(last_seen_at) FROM worktree").fetchone()[0]

    if untracked_only:
        out.append(t("[티켓 없는 작업] {n}건 → ticket-create 스킬로 티켓화 후 브랜치/worktree 이름에 키 반영", n=len(untracked)))
        for u in sorted(untracked, key=lambda u: -max((w["last"] or 0) for w in wts[u])):
            w = wts[u][0]
            out.append(f"  {w['path'].removeprefix(root):<56} {w['branch'] or '(detached)':<36} "
                       f"{w['local']:<14} [{classify.tier_label(w['tier'])}] {t('마지막 {when}', when=ago(w['last'], now))}")
        return "\n".join(out)

    out.append(t("작업 단위 {units}개 (티켓 없음 {untracked}) · 활성 세션 {live}개 · 정리 대상 자동 {auto} / 확인 {ask} · 마지막 sync {when}",
                 units=len(active_units), untracked=len(untracked), live=len(live_sessions),
                 auto=tiers[classify.AUTO], ask=tiers[classify.ASK], when=ago(last_sync, now)))
    from stoner import updates
    if (notice := updates.notice(conn)):
        out.append("↑ " + notice)
    out.append("")
    if not tag:  # 목표 n/m + 목표 없는 태그의 최근 7일 작업량
        from stoner import goals
        if lines := goals.block(conn, now, unit_tags=unit_tags):
            out += lines + [""]

    def last_of(u):
        return max((w["last"] for w in wts[u] if w["last"]), default=0)

    open_units = [u for u in active_units if not is_closed(units[u])]
    working = [u for u in open_units if working_live(_unit_sessions(wts[u], sessions))]
    recent = [u for u in open_units if u not in working and last_of(u) >= now - recent_days * 86400]
    sections = [(t("지금 작업 중 (활성 세션 있음)"), working), (t("최근 {days}일 활동", days=recent_days), recent)]
    if show_all:
        sections.append((t("그 외"), [u for u in open_units if u not in working and u not in recent]))
    for title, group in sections:
        out.append(f"[{title}] {len(group)}")
        for u in sorted(group, key=last_of, reverse=True):
            out += _render_unit(conn, units[u], wts[u], prs[u], _unit_sessions(wts[u], sessions), now, root)
        out.append("")
    # 끝난 티켓은 작업 목록 대신 한 줄씩 모음. 기본은 최근 활동이 있거나 세션이 붙어 있는 것만 (전체는 --all)
    closed = [u for u in active_units if is_closed(units[u]) and (
        show_all or last_of(u) >= now - recent_days * 86400
        or any(s["live"] for s in _unit_sessions(wts[u], sessions).values()))]
    if closed:
        out.append(t("[티켓 끝남 · worktree 남음] {n}  → stoner clean 로 정리 후보 확인", n=len(closed)))
        for u in sorted(closed, key=last_of, reverse=True):
            unit = units[u]
            live = sum(s["live"] for s in _unit_sessions(wts[u], sessions).values())
            extra = "  " + t("활성 세션 {n}", n=live) if live else ""
            out.append(f"  {unit['ticket_key'] or u:<10}{unit['jira_status'] or '-':<6}{(unit['title'] or '')[:40]}  "
                       + t("worktree {n}개 · 마지막 {when}", n=len(wts[u]), when=ago(last_of(u), now)) + extra)
        out.append("")
    base_live = []
    for u in units:
        if is_base(u):
            live = [s for s in _unit_sessions(wts[u], sessions).values() if s["live"]]
            if live:
                path = wts[u][0]["path"].removeprefix(root)
                base_live.append(t("{path} (활성 {n})", path=path, n=len(live)))
    if base_live:
        out.append(t("[기준 checkout 에서 시작한 활성 세션] {paths}", paths=", ".join(base_live)))
        out.append(t("  → 이 세션들의 worktree 는 위 작업 단위에 표시됨"))
        out.append("")
    if not show_all:
        out.append(t("그 외 {n}개는 --all 로 확인", n=len(active_units) - len(working) - len(recent)))
    out.append(t("정리: stoner clean (자동 {auto}건 dry-run) · 티켓화 필요 {n}건", auto=tiers[classify.AUTO], n=len(untracked)))
    from stoner import memo
    memos = memo.find(conn, limit=10)
    if memos:
        out += ["", t("[메모] 열린 것 {n}개 → stoner memo 로 전체 보기", n=len(memo.find(conn, limit=1000)))]
        out += [f"  {memo.line(m, now, root)}" for m in memos]
    return "\n".join(out)


def cli_status(*, root: str | None = None, ticket: str | None = None, untracked: bool = False,
               json_output: bool = False, tag: str | None = None, board: bool = False, show_all: bool = False) -> None:
    import sys
    from pathlib import Path

    from stoner import memo, tasks, updates

    root = root or store.work_root()
    conn = store.connect()
    try:
        if sys.stdout.isatty():
            from stoner import changelog
            if note := changelog.whats_new(conn):
                print(note + "\n", file=sys.stderr)
        now = time.time()
        plain = not (ticket or untracked)
        if json_output:
            if not plain:
                raise SystemExit(t("--json 은 할 일표만 (티켓·--untracked 와 같이 못 씀)"))
            print(tasks.as_json(conn, now, tag))
            return
        if plain:
            print(tasks.render(conn, now, tag))
            if not tag and (waits := memo.waiting_section(conn, now)):
                print("\n" + waits)
            if board:
                from stoner import news
                if summary := news.board(conn, now):
                    print("\n" + summary)
                return
            print()
        print(status(conn, now, str(Path(root).expanduser()), ticket, show_all, untracked_only=untracked, tag=tag))
        from stoner import stale
        if line := stale.status_line():
            print(f"\n⚠ {line}")
        updates.check_in_background(conn, now)
    finally:
        conn.close()


def log(conn: sqlite3.Connection, limit: int, ticket: str | None = None) -> str:
    query = "SELECT ts, work_unit_id, kind, summary FROM event_log WHERE source != 'backfill' AND kind NOT LIKE 'health.v1.%'"
    params: list = []
    if ticket:
        query += " AND work_unit_id = ?"
        params.append(ticket)
    rows = conn.execute(query + " ORDER BY ts DESC LIMIT ?", (*params, limit)).fetchall()
    if not rows:
        return t("이벤트 없음 (첫 sync 는 backfill 이라 표시 안 함)")
    return "\n".join(f"{time.strftime('%m-%d %H:%M', time.localtime(ts))}  {(uid or '-')[:40]:<40}  {kind:<20} {i18n.tr(summary)}"
                     for ts, uid, kind, summary in rows)
