"""스냅샷을 DB(SSOT)에 반영하고, 이전 상태와 달라진 점을 event_log 로 남김.
PR 머지·닫힘, Jira 상태 변경은 해당 티켓으로 stoner 메시지도 보냄 (외부 이벤트 알림)."""
import getpass
import json
import sqlite3

from stoner import i18n, mailbox, store, tags
from stoner.classify import BASE_BRANCHES
from stoner.git_scan import local_state
from stoner.snapshot import Row, Snapshot

# event_log.summary 는 한국어로 저장됨 → 표시할 때 i18n.tr() 이 영어로 바꿈 (Jira·PR 이벤트 요약은 한글이 없어 변환 불필요)
i18n.patterns([
    (r"작업 단위 등록 \(티켓 없음\)", "work unit registered (no ticket)"),
    (r"작업 단위 등록 \((.+)\)", r"work unit registered (\1)"),
    (r"worktree 생성 (.+)", r"worktree created \1"),
    (r"worktree 사라짐 (.+)", r"worktree gone \1"),
])


def unit_id(row: Row) -> str:
    return row.wt.ticket_key or f"untracked:{row.wt.path}"


def _event(conn, now, unit, kind, summary, source, payload=None) -> None:
    conn.execute(
        "INSERT INTO event_log (ts, work_unit_id, kind, summary, payload, source) VALUES (?, ?, ?, ?, ?, ?)",
        (now, unit, kind, summary, json.dumps(payload, ensure_ascii=False) if payload else None, source),
    )


def _notify(conn, now, ticket_key, subject, body, refs=()) -> None:
    if ticket_key:
        mailbox.send(conn, kind="event", sender="stoner", to_type="ticket", to_value=ticket_key,
                     subject=subject, body=body, now=now, refs=refs)


def sync(conn: sqlite3.Connection, snap: Snapshot) -> dict[str, int]:
    """반영 결과 이벤트 종류별 개수 반환. 첫 실행(빈 DB)은 backfill 로 기록하고 알림은 보내지 않음."""
    now = snap.now
    initial = conn.execute("SELECT COUNT(*) FROM worktree").fetchone()[0] == 0
    source = "backfill" if initial else "sync"
    counts: dict[str, int] = {}

    def event(unit, kind, summary, payload=None):
        _event(conn, now, unit, kind, summary, source, payload)
        counts[kind] = counts.get(kind, 0) + 1

    if snap.live is not None:
        counts.update(store.reconcile_sessions(conn, snap.live, now))
    prev_units = {r[0]: r[1:] for r in conn.execute("SELECT id, jira_status, jira_category FROM work_unit")}
    prev_wts = {r[0] for r in conn.execute("SELECT path FROM worktree WHERE removed_at IS NULL")}
    prev_prs = {r[0]: r[1] for r in conn.execute("SELECT url, state FROM pull_request")}
    seen_wts = set()

    for row in snap.rows:
        wt, t, uid = row.wt, row.ticket, unit_id(row)
        if uid not in prev_units:
            conn.execute(
                "INSERT INTO work_unit (id, ticket_key, origin, owner, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (uid, wt.ticket_key, "ticket" if wt.ticket_key else "untracked", getpass.getuser(), now, now),
            )
            prev_units[uid] = (None, None)
            event(uid, "unit_created", f"작업 단위 등록 ({'티켓 없음' if not wt.ticket_key else wt.ticket_key})")
        if t and snap.jira_ok:
            old_status, _ = prev_units[uid]
            conn.execute(
                "UPDATE work_unit SET title = ?, jira_status = ?, jira_category = ?, parent_key = ?, parent_type = ?, "
                "parent_title = ?, updated_at = ?, closed_at = CASE WHEN ? = 'done' THEN COALESCE(closed_at, ?) ELSE NULL END WHERE id = ?",
                (t.summary, t.status, t.category, t.parent_key, t.parent_type, t.parent_title, now, t.category, now, uid),
            )
            if old_status is not None and old_status != t.status:
                event(uid, "jira_status_changed", f"Jira {old_status} → {t.status}")
                if not initial:
                    _notify(conn, now, t.key, f"Jira {old_status} → {t.status}", f"{t.key} {t.summary}")
            prev_units[uid] = (t.status, t.category)

        path = str(wt.path)
        seen_wts.add(path)
        is_base = int(wt.is_main or wt.branch in BASE_BRANCHES)
        values = (wt.repo, wt.branch, uid, local_state(wt), row.verdict.tier,
                  json.dumps(row.verdict.reasons, ensure_ascii=False), row.last_active_at, now, is_base)
        if path in prev_wts:
            conn.execute(
                "UPDATE worktree SET repo = ?, branch = ?, work_unit_id = ?, local_state = ?, tier = ?, reasons = ?, "
                "last_active_at = ?, last_seen_at = ?, is_base = ? WHERE path = ?", (*values, path))
        else:
            conn.execute(
                "INSERT INTO worktree (repo, branch, work_unit_id, local_state, tier, reasons, last_active_at, "
                "last_seen_at, is_base, path, first_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(path) DO UPDATE SET repo = excluded.repo, branch = excluded.branch, "
                "work_unit_id = excluded.work_unit_id, local_state = excluded.local_state, tier = excluded.tier, "
                "reasons = excluded.reasons, last_active_at = excluded.last_active_at, "
                "last_seen_at = excluded.last_seen_at, is_base = excluded.is_base, removed_at = NULL",
                (*values, path, now))
            event(uid, "worktree_added", f"worktree 생성 {wt.repo}:{wt.branch or wt.path.name}", {"path": path})
        if not is_base:  # 자동 태그: 레포·브랜치 종류·주제·PR 번호. 없을 때만 붙고 뗀 태그는 다시 안 붙음
            tags.add_auto(conn, uid, tags.for_branch(wt.repo, wt.branch, wt.ticket_key)
                          + tags.for_prs(pr.number for pr in row.prs), now, "branch")

        for pr in row.prs:
            old = prev_prs.get(pr.url)
            conn.execute(
                "INSERT INTO pull_request (url, repo, number, head, base, state, work_unit_id, first_seen_at, updated_at, "
                "title, created_at, merged_at, github_updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(url) DO UPDATE SET "
                "state = excluded.state, base = excluded.base, work_unit_id = excluded.work_unit_id, "
                "updated_at = excluded.updated_at, title = excluded.title, "
                "created_at = COALESCE(excluded.created_at, created_at), merged_at = COALESCE(excluded.merged_at, merged_at), "
                "github_updated_at = COALESCE(excluded.github_updated_at, github_updated_at)",
                (pr.url, wt.repo, pr.number, pr.head, pr.base, pr.state, uid, now, now, pr.title, pr.created_at,
                 pr.merged_at, pr.github_updated_at))
            prev_prs[pr.url] = pr.state
            if old is None:
                event(uid, "pr_opened", f"PR #{pr.number} → {pr.base} ({pr.state})", {"url": pr.url})
            elif old != pr.state:
                kind = {"MERGED": "pr_merged", "CLOSED": "pr_closed"}.get(pr.state, "pr_state_changed")
                summary = f"PR #{pr.number} → {pr.base} {old} → {pr.state}"
                event(uid, kind, summary, {"url": pr.url})
                if not initial:
                    _notify(conn, now, wt.ticket_key, summary, f"{wt.repo} {pr.head} → {pr.base}", [pr.url])

    for path in prev_wts - seen_wts:
        (uid,) = conn.execute("SELECT work_unit_id FROM worktree WHERE path = ?", (path,)).fetchone()
        conn.execute("UPDATE worktree SET removed_at = ? WHERE path = ?", (now, path))
        event(uid, "worktree_removed", f"worktree 사라짐 {path}", {"path": path})
    return counts


SESSION_PR_DAYS = 14  # 일반 세션 PR 조회 기간. 자동 종료를 막는 PR 은 계속 확인한다.


def gh_pr(url: str, *, timeout: float = 30) -> dict | None:
    from stoner.proc import run
    out = run(["gh", "pr", "view", url, "--json", "number,title,state,baseRefName,headRefName,createdAt,mergedAt,updatedAt"],
              timeout=timeout)
    try:
        value = json.loads(out) if out else None
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _ts(iso: str | None) -> float | None:
    from datetime import datetime
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() if iso else None


def session_prs(conn: sqlite3.Connection, now: float, fetch=gh_pr) -> dict[str, int]:
    """세션이 만들거나 본 PR(session_pr) 중 worktree 스캔에 안 잡힌 것을 pull_request 에 채움.
    기준 checkout·작업 폴더 밖에서 브랜치를 바꿔 만든 PR 은 worktree 의 브랜치로 찾을 수 없어서 report 에서 빠졌음.
    처음 보는 것과, 이렇게 채운 것(작업 단위 repo:<이름>) 중 아직 열린 것을 다시 조회한다. 자동 종료를 막는
    워커 PR은 기간이 지나도 확인하고, worktree 스캔에서 하루 안에 확인한 PR은 다시 조회하지 않는다."""
    rows = conn.execute(
        "SELECT DISTINCT sp.url FROM session_pr sp LEFT JOIN pull_request p ON p.url = sp.url "
        "WHERE (sp.created_at >= ? AND (p.url IS NULL OR (p.state = 'OPEN' AND p.work_unit_id LIKE 'repo:%'))) "
        "OR ((p.url IS NULL OR (p.state = 'OPEN' AND (p.work_unit_id LIKE 'repo:%' OR p.updated_at < ?))) "
        "AND EXISTS (SELECT 1 FROM spawned_work sw "
        "WHERE sw.session_id = sp.session_id AND sw.closed_at IS NULL))",
        (now - SESSION_PR_DAYS * 86400, now - 86400)).fetchall()
    # gh 조회(네트워크)를 먼저 다 하고 씀: 호출하는 쪽이 `with conn:` 으로 감싸므로 첫 INSERT 뒤에 조회하면 PR 수만큼
    # 쓰기 잠금을 쥔 채 기다려 다른 프로세스가 'database is locked' 로 실패함 (2026-12-06)
    return record_prs(conn, now, [(url, fetch(url)) for url, in rows])


def record_prs(conn: sqlite3.Connection, now: float, fetched: list[tuple[str, dict | None]]) -> dict[str, int]:
    """gh 로 읽은 PR 상태(gh_pr)를 pull_request 에 적고 바뀐 것만 이벤트로 남김. 못 읽은 것(None)은 건너뜀."""
    branch_unit = {(repo, branch): uid for repo, branch, uid in conn.execute(
        "SELECT repo, branch, work_unit_id FROM worktree WHERE branch IS NOT NULL AND is_base = 0")}
    counts: dict[str, int] = {}
    if any(pr for _, pr in fetched) and not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")  # 아래 재확인과 쓰기를 한 잠금 안에서 (호출하는 쪽 `with conn:` 이 커밋)
    for url, pr in fetched:
        if not pr:
            continue
        repo = url.rstrip("/").split("/")[-3]
        uid = branch_unit.get((repo, pr["headRefName"])) or f"repo:{repo}"
        # 조회하는 동안 다른 sync 가 같은 PR 을 더 새 결과로 썼을 수 있음 → 쓰기 직전 행을 다시 읽어, 더 오래된 결과는
        # 버리고(MERGED 를 OPEN 으로 되돌리지 않게) 이벤트는 실제 삽입·상태 변경에만 붙임 (생성 이벤트 중복 방지)
        cur = conn.execute("SELECT state, github_updated_at FROM pull_request WHERE url = ?", (url,)).fetchone()
        fetched_at = _ts(pr.get("updatedAt"))
        if cur and ((cur[1] and fetched_at and fetched_at < cur[1]) or (cur[0] == "MERGED" and pr["state"] != "MERGED")):
            continue
        old = cur[0] if cur else None
        conn.execute(
            "INSERT INTO pull_request (url, repo, number, head, base, state, work_unit_id, first_seen_at, updated_at, "
            "title, created_at, merged_at, github_updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(url) DO UPDATE SET "
            "state = excluded.state, base = excluded.base, title = excluded.title, updated_at = excluded.updated_at, "
            "merged_at = COALESCE(excluded.merged_at, merged_at), "
            "github_updated_at = COALESCE(excluded.github_updated_at, github_updated_at)",
            (url, repo, pr["number"], pr["headRefName"], pr["baseRefName"], pr["state"], uid, now, now, pr["title"],
             _ts(pr.get("createdAt")), _ts(pr.get("mergedAt")), _ts(pr.get("updatedAt"))))
        if old is None:
            _event(conn, now, uid, "pr_opened", f"PR #{pr['number']} → {pr['baseRefName']} ({pr['state']})", "sync",
                   {"url": url})
            counts["session_pr"] = counts.get("session_pr", 0) + 1
        elif old != pr["state"]:
            kind = {"MERGED": "pr_merged", "CLOSED": "pr_closed"}.get(pr["state"], "pr_state_changed")
            _event(conn, now, uid, kind, f"PR #{pr['number']} → {pr['baseRefName']} {old} → {pr['state']}", "sync",
                   {"url": url})
            counts[kind] = counts.get(kind, 0) + 1
    return counts
