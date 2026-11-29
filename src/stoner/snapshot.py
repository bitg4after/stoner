"""git·GitHub·Jira·에이전트 상태를 한 번에 수집해 worktree 별 판정까지 만든 스냅샷. scan·sync·gc 공용."""
import shutil
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from stoner import agents, classify, external, git_scan, prod, store


@dataclass
class Row:
    wt: git_scan.Worktree
    prs: list[external.PullRequest]
    ticket: external.Ticket | None
    last_active_at: float | None
    verdict: classify.Verdict
    memos: list = field(default_factory=list)  # 이 worktree 에 붙은 메모 (닫힌 것 포함, memo.for_worktree)


HOLDING = ("approved", "pending")  # 열려 있으면 자동정리하지 않는 메모 종류


def holding_memos(row: Row) -> list:
    return [m for m in row.memos if not m.done_at and m.kind in HOLDING]


def _apply_memos(rows: list[Row]) -> None:
    """열린 approved·pending 메모가 붙은 worktree 는 자동정리하지 않음 → 판단 필요 (메모 번호를 이유 맨 앞에).
    done 메모·모두 닫힌 메모는 끝났다는 참고로만 붙여 둠 (그것만으로 지우지 않음, gc 가 보여 줌)."""
    if not store.db_path().exists():
        return
    from stoner import memo
    conn = store.connect()
    memos = memo.find(conn, include_done=True, limit=100000)
    units = dict(conn.execute("SELECT path, work_unit_id FROM worktree WHERE removed_at IS NULL"))
    conn.close()
    if not memos:
        return
    for row in rows:
        path = str(row.wt.path)
        row.memos = memo.for_worktree(memos, path, {u for u in (row.wt.ticket_key, units.get(path)) if u})
        held = holding_memos(row)
        if held and row.verdict.tier in (classify.AUTO, classify.ASK):
            reason = "열린 메모 " + " ".join(f"#{m.id} {memo.TAGS[m.kind]}" for m in held[:3])
            row.verdict = classify.Verdict(classify.ASK, [reason, *row.verdict.reasons])


@dataclass
class Snapshot:
    root: Path
    rows: list[Row]
    running: list[agents.AgentProc]
    session_live: dict[str, list[tuple]]
    jira_ok: bool
    pr_ok: bool
    pr_failed: list[str]
    now: float
    live: agents.LiveSessions | None = None  # sync 가 세션 종료 기록을 맞출 때 씀
    jira_cli_missing: bool = False


def _fetch_prs(worktrees: list[git_scan.Worktree]) -> tuple[dict[str, list[external.PullRequest]], list[str]]:
    slugs, branches = {}, defaultdict(set)
    for wt in worktrees:
        if wt.repo not in slugs and not wt.prunable:
            slugs[wt.repo] = git_scan.github_slug(wt.path)
        if wt.branch:
            branches[wt.repo].add(wt.branch)
    targets = {repo: slug for repo, slug in slugs.items() if slug}
    prs_by_repo, failed = {}, []
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = pool.map(lambda r: external.fetch_prs(targets[r], sorted(branches[r])), targets)
        for repo, prs in zip(targets, results):
            if prs is None:
                failed.append(repo)
            prs_by_repo[repo] = prs or []
    return prs_by_repo, failed


def _ticket_final(prs_by_repo: dict, rules: dict[str, str]) -> dict[str, list[str]]:
    """티켓 키 → prod·main 에 머지된 PR 번호. 지금 조회한 PR 과 DB 에 남은 PR(worktree 를 지운 브랜치 포함)을 합침."""
    found: dict[str, set[str]] = defaultdict(set)
    for repo, prs in prs_by_repo.items():
        for p in prs:
            key = git_scan.extract_ticket(p.head)
            if key and p.state == "MERGED" and prod.is_prod(rules.get(repo), p.base, p.title):
                found[key].add(f"#{p.number}")
    if store.db_path().exists():
        conn = store.connect()
        for uid, number, repo, base, title in conn.execute(
                "SELECT work_unit_id, number, repo, base, title FROM pull_request WHERE state = 'MERGED'"):
            if prod.is_prod(rules.get(repo), base, title):
                found[uid].add(f"#{number}")
        conn.close()
    return {k: sorted(v) for k, v in found.items()}


def gather(root: Path, idle_days: int = 14, with_pr: bool = True, with_jira: bool = True) -> Snapshot:
    worktrees = git_scan.scan(root)
    prs_by_repo, pr_failed = _fetch_prs(worktrees) if with_pr else ({}, [])

    keys = sorted({wt.ticket_key for wt in worktrees if wt.ticket_key})
    jira_cli_missing = with_jira and bool(keys) and shutil.which("twg") is None
    tickets = external.fetch_tickets(keys) if with_jira and not jira_cli_missing else None
    jira_ok = tickets is not None
    tickets = tickets or {}

    running = agents.running_agents()
    activity = agents.last_activity()
    live = agents.live_sessions()
    session_last, session_live = store.worktree_usage(live=live)
    rules: dict[str, str] = {}
    if store.db_path().exists():
        conn = store.connect()
        rules = prod.rules(conn)
        conn.close()
    # 프로세스 cwd + hook 기록상 살아 있는 세션이 만진 worktree 를 모두 사용 중으로 봄
    in_use = [a.cwd for a in running if a.cwd] + [Path(p) for p in session_live]
    # 수집 도중 갱신된 기록 파일이 미래 시각이 되지 않도록 수집이 끝난 뒤 기준 시각을 잡음
    now = time.time()

    rows = []
    for wt in worktrees:
        prs = [p for p in prs_by_repo.get(wt.repo, []) if wt.branch and p.head == wt.branch]
        # PR 조회가 실패한 레포는 "PR 없음"과 구분이 안 되므로 자동정리 판정을 막음
        repo_pr_ok = with_pr and wt.repo not in pr_failed
        ticket = tickets.get(wt.ticket_key) if wt.ticket_key else None
        acts = [t for cwd, (t, _) in activity.items() if classify.is_under(cwd, wt.path)]
        stamps = (wt.last_commit_at, max(acts, default=None), session_last.get(str(wt.path)))
        last = max((t for t in stamps if t is not None), default=None)
        verdict = classify.classify(wt, prs, ticket, jira_ok and repo_pr_ok, last, in_use, now, idle_days,
                                    pr_ok=repo_pr_ok, prod_rule=rules.get(wt.repo))
        rows.append(Row(wt, prs, ticket, last, verdict))
    # 같은 티켓의 다른 브랜치가 prod·main 에 머지됐으면 판단 필요 → 확정(자동정리)으로 (PR 조회가 된 레포만)
    final = _ticket_final(prs_by_repo, rules)
    for row in rows:
        if row.verdict.tier == classify.ASK and with_pr and row.wt.repo not in pr_failed:
            shipped = classify.ticket_shipped(row.wt, row.prs, final, row.last_active_at, now)
            if shipped:
                row.verdict = shipped
    _apply_memos(rows)
    return Snapshot(root, rows, running, session_live, jira_ok, with_pr and not pr_failed, pr_failed, now, live,
                    jira_cli_missing=jira_cli_missing)
