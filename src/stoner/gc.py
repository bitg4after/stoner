"""완료 작업 정리. 기본 dry-run. 삭제는 git worktree remove(--force 없음)만 쓰고 브랜치는 남김."""
import json
import os
import subprocess
import time
from collections import defaultdict
from pathlib import Path

from stoner import agents, classify, git_scan, i18n, store
from stoner.snapshot import Row, Snapshot, holding_memos


def _pad(text: str, n: int) -> str:
    """글자 폭(한글 두 칸) 기준으로 n 칸 맞춤. 넘치면 한 칸 띄움."""
    import unicodedata
    w = sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)
    return text + " " * max(1, n - w)

_EN = {
    "삭제 직전 확인: 로컬 변경/ignored 파일 생김": "pre-delete check: local changes / ignored files appeared",
    "삭제 직전 확인: 미푸시 커밋 생김": "pre-delete check: unpushed commits appeared",
    "삭제 직전 확인: 에이전트 사용 중": "pre-delete check: agent in use",
    "삭제 직전 확인: submodule 안에 변경·미반영 커밋 생김": "pre-delete check: changes or unpushed commits inside submodules",
    "{n}건 {mode}": "{n} {mode}",
    "→ 삭제 실행": "→ removing",
    "(dry-run, --apply 로 실행)": "(dry-run, use --apply to run)",
    "→ 묶음별로 확인": "→ reviewing by group",
    "확정": "confirmed", "판단 필요": "needs judgment", "AI 추천": "AI pick",
    "AI 지워도 됨 + 잃을 것 없음": "AI says remove + nothing to lose", "· --ai 로 AI 의견 받기": "· add --ai for AI opinions",
    "AI: 지워도 됨": "AI: safe to remove", "AI: 남김": "AI: keep", "AI: 직접 확인": "AI: check yourself",
    "AI 의견. 삭제는 묶음 승인으로": "AI opinion; approve removal by group",
    "이어서 할 작업으로 보임": "looks like ongoing work", "근거만으로 판단 어려움": "not enough evidence",
    "(--interactive 로 묶음별 확인)": "(use --interactive to review by group)",
    "({n}건)": "({n})",
    "    이 묶음을 [a]전부 삭제 / [e]하나씩 / [s]건너뜀 / [q]끝? ": "    this group: [a]remove all / [e]each / [s]skip / [q]quit? ",
    "삭제? [y/N/q] ": "remove? [y/N/q] ",
    "건너뜀: 잃을 수 있는 것이 있어 묶음 삭제에서 제외 (e 로 하나씩)": "skipped: may lose files or commits, excluded from group removal (use e)",
    "남은 변경을 확인한 뒤 지움": "check remaining changes first",
    "버린 작업이면 지워도 됨 (브랜치는 남음)": "safe to remove if abandoned (branch is kept)",
    "다른 PR 로 반영됐는지 확인": "check whether another PR shipped it",
    "dev 까지만 머지됐을 수 있음, Jira 상태도 확인": "may be merged to dev only; check Jira too",
    "submodule 안쪽을 정리한 뒤 다시 실행": "clean up inside the submodules, then run again",
    "브랜치 없는 커밋이 있으면 지울 때 사라짐": "commits without a branch are lost on removal",
    "PR·완료 티켓 없음, 이어서 할 작업인지 판단": "no PR or done ticket; decide whether you will continue",
    "완료": "done",
    "건너뜀: {msg}": "skipped: {msg}",
    "실패 (강제 삭제 안 함): {msg}": "failed (not forced): {msg}",
    "  결과: 삭제 {done} · 건너뜀 {failed} (브랜치는 남겨둠)": "  result: {done} removed · {failed} skipped (branches kept)",
    "[티켓 정리 제안] PR 머지됐는데 미완료 {n}건 → ticket-update 스킬로 상태 전환 검토":
        "[ticket cleanup suggestions] {n} with merged PR but not done → consider a status change with the ticket-update skill",
    "머지된 PR {prs}": "merged PR {prs}",
    "메모의 일이 끝났는지 확인 → stoner memo --done <ID> 뒤에 정리": "check the memo's work is finished → stoner memo --done <ID>, then clean",
    "메모 {n}개 모두 닫힘 — 끝난 작업일 수 있음 (참고)": "all {n} memos closed — the work may be finished (hint only)",
    "메모": "memo",
    "[터미널 탭] {n}건 {mode}": "[terminal tabs] {n} {mode}",
    "→ 닫기 실행": "→ closing",
    "남김: {msg}": "kept: {msg}",
    "실패: {msg}": "failed: {msg}",
    "  결과: 닫음 {done} · 남김 {kept}": "  result: {done} closed · {kept} kept",
    "[만료된 승인 메모] {n}건 → 사용자에게 다시 묻거나 stoner memo --done <ID>":
        "[expired approval memos] {n} → ask the user again or stoner memo --done <ID>",
}
t = i18n.translator(_EN)

# event_log.summary 는 한국어로 저장됨 → 표시할 때 i18n.tr() 이 영어로 바꿈
i18n.patterns([
    (r"자동정리 (.+)", r"auto-cleaned \1"),
    (r"확인 후 정리 (.+)", r"cleaned after review \1"),
    (r"AI 추천 정리 (.+)", r"cleaned on AI advice \1"),
])


def _git(common_dir: Path, *args: str) -> tuple[bool, str]:
    r = subprocess.run(["git", f"--git-dir={common_dir}", *args], capture_output=True, text=True, timeout=120)
    return r.returncode == 0, (r.stderr or r.stdout).strip()


def _still_safe(row: Row) -> str | None:
    """삭제 직전 재확인. 문제 있으면 사유 반환."""
    listed = git_scan.list_worktrees(row.wt.common_dir, row.wt.path) if row.wt.common_dir else []
    ref = git_scan.reference_checkout(listed)
    current = next((w for w in listed if w.path == row.wt.path), None)
    if not current or current.prunable or current.is_main or current.branch != row.wt.branch or current.head != row.wt.head:
        return "worktree registration or HEAD changed"
    wt = git_scan.inspect(current, ref)
    if wt.dirty or wt.kept_ignored:
        return t("삭제 직전 확인: 로컬 변경/ignored 파일 생김")
    if not classify._commits_safe(wt, row.prs):  # 브랜치 없는 커밋만 문제 (브랜치는 지우지 않음)
        return t("삭제 직전 확인: 미푸시 커밋 생김")
    if not classify.removable(wt):
        return t("삭제 직전 확인: submodule 안에 변경·미반영 커밋 생김")
    if _in_use(wt.path):
        return t("삭제 직전 확인: 에이전트 사용 중")
    return None


def _record(path: Path, summary: str, now: float) -> None:
    conn = store.connect()
    with conn:
        hit = conn.execute("SELECT work_unit_id FROM worktree WHERE path = ?", (str(path),)).fetchone()
        conn.execute("UPDATE worktree SET removed_at = ? WHERE path = ?", (now, str(path)))
        conn.execute("INSERT INTO event_log (ts, work_unit_id, kind, summary, payload, source) VALUES (?, ?, ?, ?, ?, ?)",
                     (now, hit[0] if hit else None, "worktree_gc", summary, json.dumps({"path": str(path)}), "gc"))
    conn.close()


def _in_use(path: Path) -> bool:
    _, live = store.worktree_usage()
    cwds = [a.cwd for a in agents.running_agents() if a.cwd] + [Path(p) for p in live]
    return any(classify.is_under(c, path) for c in cwds)


def _repair_link(wt: git_scan.Worktree) -> str | None:
    """Restore only an unambiguous missing gitfile. Never replace an existing entry."""
    if not wt.common_dir or not wt.head:
        return "missing worktree identity"
    common = wt.common_dir.resolve()
    link = wt.path / ".git"
    if wt.is_main or wt.branch in classify.BASE_BRANCHES or wt.path.resolve() != wt.path or not wt.path.is_dir():
        return "unsafe worktree path or protected branch"
    matches = []
    for entry in (common / "worktrees").glob("*/gitdir"):
        admin = entry.parent
        if entry.is_symlink() or admin.resolve() != admin or not entry.is_file():
            continue
        if entry.read_bytes().rstrip(b"\n") == os.fsencode(link):
            matches.append(admin)
    if len(matches) != 1:
        return "missing or ambiguous Git worktree registration"
    admin = matches[0]
    if (admin / "locked").exists() or (admin / "commondir").read_text().strip() != "../..":
        return "locked or invalid Git worktree registration"
    ok, head = _git(admin, "rev-parse", "--verify", "HEAD")
    if not ok or not head or head != wt.head:
        return "worktree HEAD changed or unavailable"
    # A surviving directory can contain ignored or untracked files even if Git marks it prunable.
    ok, status = _git(admin, f"--work-tree={wt.path}", "status", "--porcelain", "--ignored", "-uall")
    if not ok or status:
        return status[:200] if not ok else t("삭제 직전 확인: 로컬 변경/ignored 파일 생김")
    if wt.branch:
        ok, ref = _git(admin, "symbolic-ref", "-q", "HEAD")
        if not ok or ref != f"refs/heads/{wt.branch}":
            return "worktree branch changed"
    else:
        ok, refs = _git(common, "for-each-ref", "--contains", head, "--format=%(refname)", "refs/heads", "refs/remotes")
        if not ok or not refs:
            return t("삭제 직전 확인: 미푸시 커밋 생김")
    if _in_use(wt.path):
        return t("삭제 직전 확인: 에이전트 사용 중")
    with link.open("xb") as f:
        f.write(b"gitdir: " + os.fsencode(admin) + b"\n")
    return None


def remove(row: Row) -> tuple[bool, str]:
    wt = row.wt
    try:
        present = os.path.lexists(wt.path)
        if wt.prunable and present and os.path.lexists(wt.path / ".git"):
            return False, "worktree path occupied or Git link changed"
        if present and not os.path.lexists(wt.path / ".git"):
            reason = _repair_link(wt)
            if reason:
                return False, reason
        if present or not wt.prunable:
            reason = _still_safe(row)
            if reason:
                return False, reason
        # Target only this registration. Repository-wide prune could discard a sibling's repair data.
        ok, msg = _git(wt.common_dir, *_remove_args(wt))
        if not ok:
            return False, msg
        listed, rows = _git(wt.common_dir, "worktree", "list", "--porcelain", "-z")
        if not listed or os.path.lexists(wt.path) or f"worktree {wt.path}" in rows.split("\0"):
            return False, "could not verify removal of worktree and Git registration"
        return True, msg
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)


def _remove_args(wt) -> list[str]:
    """submodule 이 있으면 git 이 --force 를 요구함. 안쪽까지 깨끗한 것을 확인한 경우에만 --force (그 밖에는 절대 안 씀)."""
    force = ["--force"] if wt.has_submodules and wt.submodules_clean and not wt.dirty else []
    return ["worktree", "remove", *force, str(wt.path)]


def ticket_suggestions(snap: Snapshot) -> list[tuple[str, str, str]]:
    """최종 기준(prod/main 등)에 PR 이 머지됐는데 티켓이 미완료 → (티켓, 현재 상태, PR 목록).
    dev 머지만 된 건 dev → prod 흐름의 중간 단계라 제외. Jira 변경은 ticket-update 스킬로."""
    by_ticket: dict[str, set] = defaultdict(set)
    status = {}
    for r in snap.rows:
        final_merged = any(p.state == "MERGED" and p.base != "dev" for p in r.prs)
        if r.ticket and r.ticket.category != "done" and final_merged and all(p.state != "OPEN" for p in r.prs):
            by_ticket[r.ticket.key].update(f"#{p.number}" for p in r.prs if p.state == "MERGED")
            status[r.ticket.key] = r.ticket.status
    return [(k, status[k], " ".join(sorted(v))) for k, v in sorted(by_ticket.items())]


# 확인필요 묶음: 이유 여러 개 중 가장 결정적인 것 하나로 묶음 (앞일수록 결정적)
GROUP_ORDER = [
    "열린 승인·대기 메모",
    "티켓 완료인데 로컬 변경/미푸시 커밋/ignored 파일 남음",
    "PR 이 머지 없이 닫힘",
    "티켓 완료, 머지된 PR 없음",
    "PR 머지됨, 티켓은 미완료",
    "submodule 안에 변경·미반영 커밋 → --force 없이 삭제 불가",
    "detached HEAD",
    "Jira 에 없는 키",
    "오래 활동 없음",
]
GROUP_HINT = {
    "열린 승인·대기 메모": "메모의 일이 끝났는지 확인 → stoner memo --done <ID> 뒤에 정리",
    "티켓 완료인데 로컬 변경/미푸시 커밋/ignored 파일 남음": "남은 변경을 확인한 뒤 지움",
    "PR 이 머지 없이 닫힘": "버린 작업이면 지워도 됨 (브랜치는 남음)",
    "티켓 완료, 머지된 PR 없음": "다른 PR 로 반영됐는지 확인",
    "PR 머지됨, 티켓은 미완료": "dev 까지만 머지됐을 수 있음, Jira 상태도 확인",
    "submodule 안에 변경·미반영 커밋 → --force 없이 삭제 불가": "submodule 안쪽을 정리한 뒤 다시 실행",
    "detached HEAD": "브랜치 없는 커밋이 있으면 지울 때 사라짐",
    "오래 활동 없음": "PR·완료 티켓 없음, 이어서 할 작업인지 판단",
}


def group_of(reasons: list[str]) -> str:
    norm = []
    for r in reasons:
        if r.endswith("일간 활동 없음"):
            r = "오래 활동 없음"
        elif r.startswith("PR 머지됨, 티켓은"):
            r = "PR 머지됨, 티켓은 미완료"
        elif r.startswith("Jira 에 없는 키"):
            r = "Jira 에 없는 키"
        elif r.startswith("열린 메모 "):
            r = "열린 승인·대기 메모"
        norm.append(r)
    return min(norm, key=lambda r: GROUP_ORDER.index(r) if r in GROUP_ORDER else 99) if norm else "오래 활동 없음"


def _needs_eyes(row: Row) -> bool:
    """묶음 삭제에서 빼고 하나씩 봐야 하는 것: 지우면 사라질 수 있는 파일·커밋이 있음.
    (git worktree remove 는 ignored 파일을 말없이 지우고, detached HEAD 의 미푸시 커밋은 브랜치가 없어 사라짐)"""
    wt = row.wt
    return bool(wt.kept_ignored) or (wt.detached and wt.unpushed and not wt.unpushed_landed) \
        or bool(holding_memos(row))  # 열린 승인·대기 메모: 묶음으로 지우지 않고 메모를 본 뒤 하나씩


def memo_notes(row: Row, now: float) -> list[str]:
    """판단 필요 줄 아래에 붙일 메모 맥락. 열린 메모는 그 줄, 모두 닫혔으면 '끝났을 수 있음' 참고 (그것만으로 안 지움)."""
    from stoner import memo
    if not row.memos:
        return []
    opened = [m for m in row.memos if not m.done_at]
    if not opened:
        return [t("메모 {n}개 모두 닫힘 — 끝난 작업일 수 있음 (참고)", n=len(row.memos))]
    return [memo.line(m, now) for m in opened[:3]]


def expired_approvals(now: float) -> list[str]:
    """기한이 지났는데 열려 있는 승인 메모 줄 (다시 묻거나 닫을 것)."""
    from stoner import memo
    if not store.db_path().exists():
        return []
    conn = store.connect()
    rows = [m for m in memo.find(conn, kind="approved", limit=1000) if m.expired(now)]
    conn.close()
    return [memo.line(m, now) for m in rows]


def close_tabs(paths: list[Path], apply: bool, short) -> None:
    """지운(dry-run 이면 지울) worktree 에 붙은 herdr pane·cmux surface·Orca 터미널을 보여 주고 apply 면 닫음."""
    from stoner import worktree_tabs as tabs
    found = tabs.find(paths)
    if not found:
        return
    mode = t("→ 닫기 실행") if apply else t("(dry-run, --apply 로 실행)")
    print("\n" + t("[터미널 탭] {n}건 {mode}", n=len(found), mode=mode))
    done = kept = 0
    for tab in found:
        line = f"  {tab.kind:<6}{tab.id:<40} {short(tab.worktree):<40} {tab.title}"
        if tab.skip:
            kept += 1
            print(f"{line}\n      → {t('남김: {msg}', msg=tab.skip)}")
            continue
        if not apply:
            print(line)
            continue
        ok, msg = tabs.close(tab)
        done += ok
        kept += not ok
        print(f"{line}\n      → {t('완료') if ok else t('실패: {msg}', msg=msg)}")
    if apply:
        print(t("  결과: 닫음 {done} · 남김 {kept}", done=done, kept=kept))


AI_LABELS = {"delete": "AI: 지워도 됨", "keep": "AI: 남김", "check": "AI: 직접 확인"}
AI_HINTS = {"delete": "AI 의견. 삭제는 묶음 승인으로", "keep": "이어서 할 작업으로 보임", "check": "근거만으로 판단 어려움"}


def likely(row: Row, opinion: dict | None) -> bool:
    """AI 가 지워도 된다고 했고, 규칙으로도 잃을 게 없는 항목 (AI 추천). submodule 은 안쪽까지 깨끗할 때만."""
    return bool(opinion) and opinion["decision"] == "delete" and classify.lossless(row.wt, row.prs) \
        and classify.removable(row.wt) and not holding_memos(row)


def run(snap: Snapshot, apply: bool, interactive: bool, root: Path, ai: dict | None = None,
        take_likely: bool = False) -> None:
    """ai: 판단 필요 worktree 경로 → AI 의견 (gcjudge.judge). 있으면 판단 필요를 AI 의견별로 묶음.
    take_likely: AI 추천(likely)을 확정과 함께 처리 (--apply 면 삭제)."""
    ai = ai or {}
    auto = [r for r in snap.rows if r.verdict.tier == classify.AUTO]
    ask = [r for r in snap.rows if r.verdict.tier == classify.ASK]
    picked = [r for r in ask if take_likely and r.wt.repo not in snap.pr_failed
              and likely(r, ai.get(str(r.wt.path)))]
    ask = [r for r in ask if r not in picked]

    def short(p: Path) -> str:
        return str(p.relative_to(root)) if root in p.parents else str(p)

    mode = t("→ 삭제 실행") if apply else t("(dry-run, --apply 로 실행)")
    removed: list[Path] = []

    def process(rows: list[Row], title: str, why, summary: str) -> None:
        print(title + " " + t("{n}건 {mode}", n=len(rows), mode=mode))
        done = failed = 0
        for r in sorted(rows, key=lambda r: str(r.wt.path)):
            line = f"  {r.wt.ticket_key or '-':<12}{short(r.wt.path):<56} {why(r)}"
            if not apply:
                print(line)
                continue
            ok, msg = remove(r)
            if ok:
                done += 1
                removed.append(r.wt.path)
                _record(r.wt.path, f"{summary} {short(r.wt.path)}", time.time())
            else:
                failed += 1
            print(f"{line}\n      → {t('완료') if ok else t('건너뜀: {msg}', msg=msg)}")
        if apply:
            print(t("  결과: 삭제 {done} · 건너뜀 {failed} (브랜치는 남겨둠)", done=done, failed=failed))

    process(auto, f"[{t('확정')} · {classify.tier_label(classify.AUTO)}]",
            lambda r: i18n.tr("; ".join(r.verdict.reasons)), "자동정리")
    if take_likely:
        print()
        process(picked, f"[{t('AI 추천')} · {t('AI 지워도 됨 + 잃을 것 없음')}]",
                lambda r: ai[str(r.wt.path)]["reason"], "AI 추천 정리")

    groups: dict[str, list[Row]] = defaultdict(list)
    for r in ask:
        opinion = ai.get(str(r.wt.path))
        groups[AI_LABELS[opinion["decision"]] if opinion else group_of(r.verdict.reasons)].append(r)
    order = list(AI_LABELS.values()) + GROUP_ORDER
    hints = {**GROUP_HINT, **{AI_LABELS[k]: v for k, v in AI_HINTS.items()}}
    mode = t("→ 묶음별로 확인") if interactive else t("(--interactive 로 묶음별 확인)")
    print(f"\n[{t('판단 필요')}] " + t("{n}건 {mode}", n=len(ask), mode=mode)
          + ("" if ai or not ask else "  " + t("· --ai 로 AI 의견 받기")))
    stop = False
    for label in sorted(groups, key=lambda g: order.index(g) if g in order else 99):
        rows = sorted(groups[label], key=lambda r: (r.wt.ticket_key or "~", str(r.wt.path)))
        print(f"\n  ▸ {t(label) if label.startswith('AI:') else i18n.tr(label)} " + t("({n}건)", n=len(rows))
              + f"  {t(hints.get(label, ''))}")
        status_w = max([10] + [len(r.ticket.status) + 2 for r in rows if r.ticket])
        for r in rows:
            opinion = ai.get(str(r.wt.path))
            why = opinion["reason"] if opinion else i18n.tr('; '.join(r.verdict.reasons))
            print(f"    {r.wt.ticket_key or '-':<12}{_pad(r.ticket.status if r.ticket else '-', status_w)}"
                  f"{short(r.wt.path):<56} {git_scan.local_state(r.wt):<14} {why}")
            for note in memo_notes(r, snap.now):
                print(f"      {t('메모')}: {note}")
        if not interactive or stop:
            continue
        answer = input(t("    이 묶음을 [a]전부 삭제 / [e]하나씩 / [s]건너뜀 / [q]끝? ")).strip().lower()
        if answer == "q":
            stop = True
            continue
        if answer not in ("a", "e"):
            continue
        for r in rows:
            if answer == "a" and _needs_eyes(r):
                print(f"    {short(r.wt.path)}\n      → " + t("건너뜀: 잃을 수 있는 것이 있어 묶음 삭제에서 제외 (e 로 하나씩)"))
                continue
            if answer == "e":
                one = input(f"    {short(r.wt.path)}  " + t("삭제? [y/N/q] ")).strip().lower()
                if one == "q":
                    break
                if one != "y":
                    continue
            ok, msg = (_git(r.wt.common_dir, *_remove_args(r.wt)) if not r.wt.prunable
                       else remove(r))
            if ok:
                removed.append(r.wt.path)
                _record(r.wt.path, f"확인 후 정리 {short(r.wt.path)}", time.time())
            print(f"    {short(r.wt.path)}\n      → {t('완료') if ok else t('실패 (강제 삭제 안 함): {msg}', msg=msg)}")

    # 탭은 --apply 일 때만 닫음 (--interactive 만으로 지운 worktree 의 탭은 보여 주기만)
    targets = removed + ([] if apply else [r.wt.path for r in auto + picked if r.wt.path not in removed])
    close_tabs(targets, apply, short)

    expired = expired_approvals(snap.now)
    if expired:
        print("\n" + t("[만료된 승인 메모] {n}건 → 사용자에게 다시 묻거나 stoner memo --done <ID>", n=len(expired)))
        print("\n".join(f"  {x}" for x in expired))

    suggestions = ticket_suggestions(snap)
    if suggestions:
        print("\n" + t("[티켓 정리 제안] PR 머지됐는데 미완료 {n}건 → ticket-update 스킬로 상태 전환 검토", n=len(suggestions)))
        for key, st, prs in suggestions:
            print(f"  {key:<12}{_pad(st, 12)}{t('머지된 PR {prs}', prs=prs)}")
