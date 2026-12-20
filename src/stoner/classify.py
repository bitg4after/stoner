from dataclasses import dataclass
from pathlib import Path

from stoner import i18n
from stoner.external import PullRequest, Ticket
from stoner import prod
from stoner.git_scan import Worktree

BASE_BRANCHES = {"main", "master", "prod", "dev"}
FINAL_BASES = {"prod", "main", "master"}  # 여기로 머지되면 작업이 끝까지 간 것 (dev 는 중간 단계)
AUTO_IDLE_DAYS = 3  # Jira 미완료라도 최종 머지 후 이만큼 손대지 않았으면 자동정리

PROTECT = "보호"
AUTO = "자동정리"
ASK = "확인필요"
ACTIVE = "진행중"

# tier·reasons 는 한국어 그대로 DB 에 저장됨 → 표시할 때 i18n.tr() 이 영어로 바꿈
i18n.patterns([
    (r"보호", "protected"),
    (r"자동정리", "auto-clean"),
    (r"확인필요", "needs review"),
    (r"진행중", "active"),
    (r"디렉터리 없음 \(git worktree prune 대상\)", "directory missing (git worktree prune target)"),
    (r"에이전트 실행 중", "agent running"),
    (r"기준 브랜치/원본 checkout", "base branch / main checkout"),
    (r"티켓 (.+) \+ PR 머지 \+ 로컬 변경 없음", r"ticket \1 + PR merged + no local changes"),
    (r"submodule 안에 변경·미반영 커밋 → --force 없이 삭제 불가",
     "changes or unpushed commits inside submodules → cannot remove without --force"),
    (r"(\d+)일간 활동 없음", r"no activity for \1d"),
    (r"티켓 완료인데 로컬 변경/미푸시 커밋/ignored 파일 남음",
     "ticket done but local changes / unpushed commits / ignored files remain"),
    (r"티켓 완료, 머지된 PR 없음", "ticket done, no merged PR"),
    (r"PR 머지됨, 티켓은 미완료", "PR merged, ticket not done"),
    (r"PR 머지됨, 티켓은 (.+)", r"PR merged, ticket is \1"),
    (r"PR 이 머지 없이 닫힘", "PR closed without merge"),
    (r"Jira 에 없는 키 (.+)", r"key \1 not in Jira"),
    (r"^Jira 에 없는 키$", "key not in Jira"),
    (r"같은 티켓 최종 머지\((.+)\) \+ 로컬 변경 없음 \+ (\d+)일간 활동 없음",
     r"same ticket shipped (\1) + no local changes + idle \2d"),
    (r"오래 활동 없음", "idle for a long time"),
    (r"열린 승인·대기 메모", "open approved/pending memos"),
    (r"열린 메모 (.+)", r"open memo \1"),
    (r"PR 머지\((.+)\) \+ 로컬 변경 없음 \+ (\d+)일간 활동 없음 · Jira (.+)",
     r"PR merged (\1) + no local changes + idle \2d · Jira \3"),
])


def tier_label(tier: str) -> str:
    return i18n.tr(tier)


@dataclass
class Verdict:
    tier: str
    reasons: list[str]


def lossless(wt: Worktree, prs: list[PullRequest]) -> bool:
    """지워도 잃는 게 없는지: 로컬 변경 없음 + (원격에 다 있음 | 머지된 PR head 와 같음 | 내용이 기준 브랜치에 있음)
    + 남겨 둘 무시 파일 없음."""
    return not wt.dirty and _commits_safe(wt, prs) and not wt.kept_ignored


def _commits_safe(wt: Worktree, prs: list[PullRequest]) -> bool:
    """worktree 를 지워도 커밋이 남는지. gc 는 브랜치를 지우지 않으므로 브랜치에 있는 커밋은 원격에 없어도 남음.
    브랜치 없는 detached HEAD 의 커밋만, 원격에 있거나 내용이 기준 브랜치에 들어가 있어야 안전."""
    if not wt.detached or wt.unpushed == 0 or wt.unpushed_landed:
        return True
    return any(p.state == "MERGED" and p.head_oid == wt.head for p in prs)


def removable(wt: Worktree) -> bool:
    """git worktree remove 로 지울 수 있는지. submodule 이 있으면 --force 가 필요해서, 안쪽까지 깨끗할 때만 됨."""
    return not wt.has_submodules or wt.submodules_clean


def ticket_shipped(wt: Worktree, prs: list[PullRequest], ticket_final: dict[str, list[str]], last_active_at: float | None,
                   now: float) -> Verdict | None:
    """같은 티켓의 다른 브랜치 PR 이 prod·main 에 머지됐으면, dev 용·동기화용 브랜치는 할 일을 다 한 것.
    ticket_final: 티켓 키 → 최종 브랜치에 머지된 PR 번호들 (모든 worktree·DB 기록 기준). 자동정리면 Verdict."""
    key = wt.ticket_key
    shipped = ticket_final.get(key or "")
    if not shipped or any(p.state == "OPEN" for p in prs) or not removable(wt) or not lossless(wt, prs):
        return None
    idle = int((now - last_active_at) // 86400) if last_active_at is not None else None
    if idle is None or idle < AUTO_IDLE_DAYS:
        return None
    return Verdict(AUTO, [f"같은 티켓 최종 머지({' '.join(shipped[:3])}) + 로컬 변경 없음 + {idle}일간 활동 없음"])


def is_under(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def classify(
    wt: Worktree,
    prs: list[PullRequest],
    ticket: Ticket | None,
    jira_ok: bool,
    last_active_at: float | None,
    agent_cwds: list[Path],
    now: float,
    idle_days: int = 14,
    pr_ok: bool | None = None,
    prod_rule: str | None = None,
) -> Verdict:
    """prs 는 이 worktree 브랜치를 head 로 하는 PR 만. jira_ok·pr_ok: 조회 성공 여부 (실패면 그 정보로 자동정리 안 함).
    pr_ok 를 안 주면 jira_ok 와 같게 봄 (예전 호출 호환)."""
    pr_ok = jira_ok if pr_ok is None else pr_ok
    if wt.prunable and not wt.path.exists():
        return Verdict(AUTO, ["디렉터리 없음 (git worktree prune 대상)"])
    if any(is_under(c, wt.path) for c in agent_cwds):
        return Verdict(PROTECT, ["에이전트 실행 중"])
    if wt.is_main or wt.branch in BASE_BRANCHES:
        return Verdict(PROTECT, ["기준 브랜치/원본 checkout"])

    if wt.prunable:
        return Verdict(ASK, ["Git 연결 손상 · 폴더 남음"])

    merged = [p for p in prs if p.state == "MERGED"]
    has_open = any(p.state == "OPEN" for p in prs)
    # squash merge 후 원격 브랜치가 지워지면 unpushed 로 잡히지만, HEAD 가 머지된 PR head 와 같으면 GitHub 에 보존됨
    # 미푸시 커밋이 있어도 내용이 이미 원격 기준 브랜치에 있으면(rebase·squash 머지) 잃는 게 없음
    pushed = _commits_safe(wt, prs)
    lossless = not wt.dirty and pushed and not wt.kept_ignored
    ticket_done = ticket is not None and ticket.category == "done"

    # submodule 이 있으면 git worktree remove 가 --force 를 요구함 → 안쪽까지 깨끗할 때만 자동정리 (gc 가 --force 로 지움)
    if jira_ok and pr_ok and lossless and ticket_done and merged and not has_open and removable(wt):
        return Verdict(AUTO, [f"티켓 {ticket.status} + PR 머지 + 로컬 변경 없음"])
    # Jira 를 안 옮겨도 최종 브랜치(prod·main)에 머지되고 며칠 손대지 않았으면 끝난 작업으로 봄
    idle = int((now - last_active_at) // 86400) if last_active_at is not None else None
    final = sorted({p.base for p in merged if prod.is_prod(prod_rule, p.base, p.title)})
    if pr_ok and lossless and final and not has_open and removable(wt) and idle is not None \
            and idle >= AUTO_IDLE_DAYS:
        status = ticket.status if ticket else "-"
        return Verdict(AUTO, [f"PR 머지({','.join(final)}) + 로컬 변경 없음 + {idle}일간 활동 없음 · Jira {status}"])

    reasons = []
    if not removable(wt) and lossless and ticket_done:
        reasons.append("submodule 안에 변경·미반영 커밋 → --force 없이 삭제 불가")
    if last_active_at is not None:
        idle = int((now - last_active_at) // 86400)
        if idle >= idle_days:
            reasons.append(f"{idle}일간 활동 없음")
    if wt.detached:
        reasons.append("detached HEAD")
    if ticket_done:
        if not lossless:
            reasons.append("티켓 완료인데 로컬 변경/미푸시 커밋/ignored 파일 남음")
        elif not merged:
            reasons.append("티켓 완료, 머지된 PR 없음")
    elif merged and not has_open and lossless and jira_ok and ticket is not None:
        reasons.append(f"PR 머지됨, 티켓은 {ticket.status}")
    if prs and all(p.state == "CLOSED" for p in prs):
        reasons.append("PR 이 머지 없이 닫힘")
    key = wt.ticket_key
    if key and jira_ok and ticket is None:
        reasons.append(f"Jira 에 없는 키 {key}")

    return Verdict(ASK, reasons) if reasons else Verdict(ACTIVE, [])
