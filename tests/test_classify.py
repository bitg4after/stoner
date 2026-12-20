from pathlib import Path

from stoner.classify import ACTIVE, ASK, AUTO, PROTECT, classify
from stoner.external import PullRequest, Ticket
from stoner.git_scan import Worktree

NOW = 1_800_000_000.0
DAY = 86400


def wt(**kw) -> Worktree:
    base = dict(repo="dp", path=Path("/r/DP-1-x"), branch="feature/DP-1", head="abc")
    return Worktree(**{**base, **kw})


def pr(state, base="prod", oid="abc") -> PullRequest:
    return PullRequest(1, "feature/DP-1", base, state, oid, "u")


DONE = Ticket("DP-1", "s", "완료", "done")
WIP = Ticket("DP-1", "s", "진행 중", "indeterminate")


def run(w, prs=(), ticket=DONE, jira_ok=True, last=NOW, agents=()):
    return classify(w, list(prs), ticket, jira_ok, last, list(agents), NOW)


def test_auto_when_done_merged_and_clean():
    assert run(wt(), [pr("MERGED")]).tier == AUTO


def test_auto_when_remote_branch_deleted_but_head_matches_merged_pr():
    assert run(wt(unpushed=3), [pr("MERGED", oid="abc")]).tier == AUTO


def test_unpushed_commits_block_auto_only_when_detached():
    # 브랜치가 있으면 worktree 를 지워도 커밋이 남음 (gc 는 브랜치를 안 지움)
    assert run(wt(unpushed=1, head="def"), [pr("MERGED", oid="abc")]).tier == AUTO
    v = run(wt(unpushed=1, head="def", branch=None, detached=True), [pr("MERGED", oid="abc")])
    assert v.tier == ASK and "로컬 변경" in " ".join(v.reasons)


def test_dirty_blocks_auto():
    assert run(wt(dirty=True), [pr("MERGED")]).tier == ASK


def test_kept_ignored_files_block_auto():
    assert run(wt(kept_ignored=["notes.txt"]), [pr("MERGED")]).tier == ASK


def test_open_pr_blocks_auto():
    assert run(wt(), [pr("MERGED", "dev"), pr("OPEN", "prod")]).tier == ACTIVE


def test_jira_failure_never_auto():
    assert run(wt(), [pr("MERGED")], jira_ok=False).tier != AUTO


def test_running_agent_protects():
    assert run(wt(), [pr("MERGED")], agents=[Path("/r/DP-1-x/sub")]).tier == PROTECT


def test_base_branch_protected():
    assert run(wt(branch="prod")).tier == PROTECT


def test_idle_asks():
    v = run(wt(), ticket=WIP, last=NOW - 20 * DAY)
    assert v.tier == ASK and v.reasons == ["20일간 활동 없음"]


def test_recent_wip_is_active():
    assert run(wt(), ticket=WIP).tier == ACTIVE


def test_prunable_is_auto():
    assert run(wt(prunable=True), ticket=None).tier == AUTO


def test_unknown_jira_key_asks():
    assert "Jira 에 없는 키 DP-1" in run(wt(), ticket=None).reasons


def test_submodule_worktree_auto_only_when_inside_is_clean():
    v = run(wt(has_submodules=True), [pr("MERGED")])
    assert v.tier == ASK and v.reasons == ["submodule 안에 변경·미반영 커밋 → --force 없이 삭제 불가"]
    assert run(wt(has_submodules=True, submodules_clean=True), [pr("MERGED")]).tier == AUTO


def test_auto_when_merged_to_final_branch_even_if_jira_not_done():
    old = NOW - 5 * DAY
    v = run(wt(), [pr("MERGED", base="prod")], ticket=WIP, last=old)
    assert v.tier == AUTO and "PR 머지(prod)" in v.reasons[0] and "Jira 진행 중" in v.reasons[0]
    assert run(wt(), [pr("MERGED", base="main")], ticket=None, last=old).tier == AUTO  # 티켓 없어도
    assert run(wt(), [pr("MERGED", base="dev")], ticket=WIP, last=old).tier == ASK  # dev 는 중간 단계
    assert run(wt(), [pr("MERGED", base="prod")], ticket=WIP, last=NOW - DAY).tier != AUTO  # 최근 손댐
    assert classify(wt(), [pr("MERGED", base="prod")], WIP, False, old, [], NOW, pr_ok=True).tier == AUTO  # Jira 실패 무관
    assert classify(wt(), [pr("MERGED", base="prod")], WIP, True, old, [], NOW, pr_ok=False).tier != AUTO  # PR 조회 실패


def test_unpushed_but_landed_counts_as_lossless():
    assert run(wt(unpushed=3, unpushed_landed=True, head="zzz"), [pr("MERGED")]).tier == AUTO
    assert run(wt(unpushed=3, head="zzz", branch=None, detached=True), [pr("MERGED")]).tier == ASK


def test_ticket_shipped_elsewhere_promotes_dev_branch():
    from stoner.classify import ticket_shipped
    old = NOW - 5 * DAY
    dev = wt(branch="feature/DP-1-dev")
    v = ticket_shipped(dev, [pr("MERGED", base="dev")], {"DP-1": ["#9"]}, old, NOW)
    assert v.tier == AUTO and "같은 티켓 최종 머지(#9)" in v.reasons[0]
    assert ticket_shipped(dev, [pr("MERGED", base="dev")], {}, old, NOW) is None  # 최종 머지 없음
    assert ticket_shipped(wt(branch="feature/DP-1-dev", dirty=True), [], {"DP-1": ["#9"]}, old, NOW) is None
    assert ticket_shipped(dev, [pr("OPEN", base="dev")], {"DP-1": ["#9"]}, old, NOW) is None  # 열린 PR
    assert ticket_shipped(dev, [], {"DP-1": ["#9"]}, NOW - DAY, NOW) is None  # 최근 손댐


def test_existing_prunable_requires_review(tmp_path):
    broken = wt(path=tmp_path, prunable=True)
    assert run(broken, [pr("MERGED")]).tier == ASK
    assert run(broken, agents=[tmp_path]).tier == PROTECT
