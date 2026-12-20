import shutil
import subprocess
import time
from argparse import Namespace
from pathlib import Path

import pytest

from stoner import agents, cli, external, gc, gcjudge, git_scan, snapshot, store
from stoner.classify import ASK, AUTO, Verdict
from stoner.snapshot import Row


@pytest.mark.parametrize(("jira_cli", "jira_warning"), [
    (None, "Jira lookup skipped (twg is not installed)"),
    ("/bin/twg", "Jira lookup failed"),
])
def test_gc_lookup_warnings_keep_pr_only_cleanup(tmp_path, monkeypatch, capsys, jira_cli, jira_warning):
    monkeypatch.setenv("STONER_LANG", "en")
    now = time.time()
    worktrees = [
        git_scan.Worktree("public", tmp_path / "docs", "docs/update", "abc", last_commit_at=now - 4 * 86400),
        git_scan.Worktree("restricted", tmp_path / "ABC-1", "fix/ABC-1", "def", last_commit_at=now - 4 * 86400),
        git_scan.Worktree("local", tmp_path / "local", "docs/local", "ghi", last_commit_at=now - 4 * 86400),
    ]
    monkeypatch.setattr(git_scan, "scan", lambda root: worktrees)
    slugs = {worktrees[0].path: "org/public", worktrees[1].path: "org/restricted"}
    monkeypatch.setattr(git_scan, "github_slug", slugs.get)
    monkeypatch.setattr(shutil, "which", lambda name: jira_cli)
    jira_calls = []

    def query(jql, limit):
        jira_calls.append((jql, limit))
        return None

    monkeypatch.setattr(external, "_query_tickets", query)
    pr = external.PullRequest(1, "docs/update", "main", "MERGED", "abc", "https://example.com/pr/1")
    monkeypatch.setattr(external, "fetch_prs", lambda slug, branches: [pr] if slug == "org/public" else None)
    monkeypatch.setattr(agents, "running_agents", lambda: [])
    monkeypatch.setattr(agents, "last_activity", lambda: {})
    monkeypatch.setattr(agents, "live_sessions", lambda: None)
    monkeypatch.setattr(store, "worktree_usage", lambda **kwargs: ({}, {}))

    snap = snapshot.gather(tmp_path)
    assert jira_calls == ([("key in (ABC-1)", 1)] if jira_cli else [])
    assert snap.pr_failed == ["restricted"]
    assert [r.wt.repo for r in snap.rows if r.verdict.tier == AUTO] == ["public"]

    monkeypatch.setattr(snapshot, "gather", lambda *args: snap)
    monkeypatch.setattr(cli.sync_mod, "sync", lambda *args: None)
    cli.cmd_gc(Namespace(root=str(tmp_path), idle_days=14, apply=False, interactive=False, ai=False))
    output = capsys.readouterr().out
    assert output.count(jira_warning) == 1
    assert "PR lookup failed: restricted" in output
    assert "auto-clean] 1 (dry-run" in output


def test_gc_ai_without_summarizer_shows_normal_dry_run(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.delenv("STONER_SUMMARIZER", raising=False)
    real_which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name: None if name in {"claude", "codex"} else real_which(name))
    confirmed = Row(git_scan.Worktree("repo", tmp_path / "confirmed", "fix/confirmed", "abc"),
                    [], None, None, Verdict(AUTO, ["PR 머지됨"]))
    review = Row(git_scan.Worktree("repo", tmp_path / "review", "fix/review", "def"),
                 [], None, None, Verdict(ASK, ["20일간 활동 없음"]))
    snap = snapshot.Snapshot(tmp_path, [confirmed, review], [], {}, True, True, [], 0.0)
    monkeypatch.setattr(snapshot, "gather", lambda *args: snap)
    monkeypatch.setattr(cli.sync_mod, "sync", lambda *args: None)
    monkeypatch.setattr(gcjudge, "judge", lambda *args: pytest.fail("AI ran without a summarizer"))

    args = Namespace(root=str(tmp_path), idle_days=14, apply=False, interactive=False, ai=False)
    cli.cmd_gc(args)
    normal = capsys.readouterr().out
    assert "auto-clean] 1 (dry-run" in normal and "needs judgment] 1" in normal

    args.ai = True
    cli.cmd_gc(args)
    notice, output = capsys.readouterr().out.split("\n\n", 1)
    assert "stoner config set summarizer" in notice
    assert output == normal


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    monkeypatch.setattr(agents, "running_agents", lambda: [])
    main = tmp_path / "main"
    main.mkdir()
    git(main, "init", "-q", "-b", "main")
    git(main, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "init")
    wt = tmp_path / "DP-1-x"
    git(main, "worktree", "add", "-q", "-b", "feature/DP-1", str(wt))
    # push 된 상태 흉내: 원격 추적 ref 생성
    git(main, "update-ref", "refs/remotes/origin/feature/DP-1", "HEAD")
    return main, wt


def row_for(main: Path, path: Path) -> Row:
    common = Path(git(main, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
    wt = next(w for w in git_scan.list_worktrees(common, main) if w.path.resolve() == path.resolve())
    return Row(git_scan.inspect(wt), [], None, None, Verdict(AUTO, []))


def test_remove_clean_worktree_keeps_branch(repo):
    main, wt = repo
    ok, msg = gc.remove(row_for(main, wt))
    assert ok, msg
    assert not wt.exists()
    assert "feature/DP-1" in git(main, "branch", "--list", "feature/DP-1")


def test_skip_when_dirty_at_delete_time(repo):
    main, wt = repo
    row = row_for(main, wt)
    (wt / "new.txt").write_text("x")  # 판정 이후 변경 발생
    ok, msg = gc.remove(row)
    assert not ok and "로컬 변경" in msg
    assert wt.exists()


def test_skip_when_agent_in_use(repo, monkeypatch):
    main, wt = repo
    row = row_for(main, wt)
    proc = agents.AgentProc(1, "claude", "x", [], wt / "sub")
    monkeypatch.setattr(agents, "running_agents", lambda: [proc])
    ok, msg = gc.remove(row)
    assert not ok and "사용 중" in msg


def test_prune_missing_worktree(repo):
    main, wt = repo
    shutil.rmtree(wt)
    row = row_for(main, wt)
    assert row.wt.prunable
    ok, _ = gc.remove(row)
    assert ok
    assert str(wt) not in git(main, "worktree", "list")


def test_ticket_suggestion_needs_final_base_merge():
    from stoner.external import PullRequest, Ticket
    from stoner.snapshot import Snapshot

    def r(key, prs):
        wt = git_scan.Worktree("dp", Path(f"/r/{key}"), f"feature/{key}", "abc")
        return Row(wt, prs, Ticket(key, "s", "Backlog", "new"), None, Verdict(AUTO, []))

    pr = lambda base, state: PullRequest(1, "b", base, state, "abc", "u")  # noqa: E731
    snap = Snapshot(Path("/r"), [
        r("DP-1", [pr("dev", "MERGED")]),                       # dev 만 머지 → 제외
        r("DP-2", [pr("dev", "MERGED"), pr("prod", "MERGED")]),  # prod 머지 → 제안
        r("DP-3", [pr("main", "MERGED"), pr("main", "OPEN")]),   # 열린 PR 있음 → 제외
    ], [], {}, True, True, [], 0.0)
    assert [k for k, *_ in gc.ticket_suggestions(snap)] == ["DP-2"]


def test_interactive_by_group_skips_risky_rows(monkeypatch, capsys):
    from stoner.classify import ASK
    from stoner.snapshot import Snapshot
    removed = []
    monkeypatch.setattr(gc, "_git", lambda common, *args: removed.append(args[-1]) or (True, ""))
    monkeypatch.setattr(gc, "_record", lambda *a: None)
    answers = iter(["a", "e", "y"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    def r(name, reasons, **kw):
        wt = git_scan.Worktree("dp", Path(f"/r/{name}"), None if kw.get("detached") else f"b/{name}", "abc", Path("/c"))
        wt.detached, wt.unpushed = kw.get("detached", False), kw.get("unpushed", 0)
        wt.kept_ignored = kw.get("ignored", [])
        return Row(wt, [], None, None, Verdict(ASK, reasons))

    closed = ["20일간 활동 없음", "PR 이 머지 없이 닫힘"]
    snap = Snapshot(Path("/r"), [r("a1", closed), r("a2", closed), r("a3", closed, detached=True, unpushed=2),
                                 r("a5", closed, ignored=[".envrc.local"]), r("a4", ["20일간 활동 없음"])],
                    [], {}, True, True, [], 0.0)
    gc.run(snap, apply=False, interactive=True, root=Path("/r"))
    # 'PR 이 머지 없이 닫힘' 묶음 a(전부): a1·a2 삭제, detached+미푸시 a3·남은 ignored a5 는 제외
    # '오래 활동 없음' 묶음 e(하나씩) → a4 y
    assert removed == ["/r/a1", "/r/a2", "/r/a4"]
    out = capsys.readouterr().out
    assert out.index("PR 이 머지 없이 닫힘") < out.index("오래 활동 없음") and "묶음 삭제에서 제외" in out


def test_group_of_picks_most_decisive_reason():
    assert gc.group_of(["30일간 활동 없음", "PR 머지됨, 티켓은 검토"]) == "PR 머지됨, 티켓은 미완료"
    assert gc.group_of(["30일간 활동 없음"]) == "오래 활동 없음"


def test_inspect_detects_submodules(repo):
    main, wt = repo
    (wt / ".gitmodules").write_text('[submodule "x"]\n\tpath = x\n\turl = ../x\n')
    git(wt, "add", ".gitmodules")
    git(wt, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "submodule")
    assert row_for(main, wt).wt.has_submodules


def test_landed_unpushed_and_copied_ignored(repo):
    main, wt = repo
    c = ["-c", "user.email=t@t", "-c", "user.name=t"]
    (wt / ".gitignore").write_text(".envrc.local\n.terraform/\n")
    git(wt, "add", ".gitignore")
    git(wt, *c, "commit", "-q", "-m", "ignore")
    git(wt, "update-ref", "refs/remotes/origin/feature/DP-1", "HEAD")  # 여기까지 push 됨
    (wt / "a.txt").write_text("v1\n")
    git(wt, "add", "a.txt")
    git(wt, *c, "commit", "-q", "-m", "add a")  # 원격에 없는 커밋
    # 같은 내용이 다른 해시로 origin/main 에 들어감 (squash 머지 흉내)
    git(main, "merge", "-q", "--squash", "feature/DP-1")
    git(main, *c, "commit", "-q", "-m", "squash")
    git(main, "update-ref", "refs/remotes/origin/main", "HEAD")
    (main / ".envrc.local").write_text("SECRET=1\n")
    (wt / ".envrc.local").write_text("SECRET=1\n")  # 기준 checkout 복사본
    (wt / ".terraform").mkdir()
    (wt / ".terraform" / "cache").write_text("x")
    w = git_scan.inspect(row_for(main, wt).wt, ref=main)
    assert w.unpushed == 1 and w.unpushed_landed and w.kept_ignored == []
    (wt / ".envrc.local").write_text("SECRET=2\n")  # 내용이 달라지면 남김
    (wt / "a.txt").write_text("v2\n")
    git(wt, "add", "a.txt")
    git(wt, *c, "commit", "-q", "-m", "change a")
    w = git_scan.inspect(row_for(main, wt).wt, ref=main)
    assert not w.unpushed_landed and w.kept_ignored == [".envrc.local"]


def test_korean_paths_not_misjudged(repo):
    """git 기본 출력은 한글 경로를 따옴표 형태("\\355...")로 내서 diff 경로와 안 맞음 → 원격에 없는 커밋을 '반영됨'으로 오판했음."""
    main, wt = repo
    c = ["-c", "user.email=t@t", "-c", "user.name=t"]
    (wt / ".gitignore").write_text("메모.local\n")
    git(wt, "add", ".gitignore")
    git(wt, *c, "commit", "-q", "-m", "ignore")
    git(wt, "update-ref", "refs/remotes/origin/feature/DP-1", "HEAD")
    git(main, "update-ref", "refs/remotes/origin/main", "HEAD")
    (wt / "한글.txt").write_text("v1\n")
    git(wt, "add", "한글.txt")
    git(wt, *c, "commit", "-q", "-m", "한글 파일")  # 원격 어디에도 없는 커밋
    (wt / "메모.local").write_text("x\n")
    w = git_scan.inspect(row_for(main, wt).wt, ref=main)
    assert w.unpushed == 1 and not w.unpushed_landed
    assert w.kept_ignored == ["메모.local"] and not w.dirty


def test_protection_needs_recent_real_work(tmp_path, monkeypatch):
    import os
    import time
    from stoner import store
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    conn = store.connect()
    now = time.time()
    with conn:
        conn.execute("INSERT INTO agent_session (session_id, agent, pid, started_at, last_seen_at) "
                     "VALUES ('s1', 'codex', ?, 0, ?)", (os.getpid(), now))
        conn.executemany("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, worked_at) "
                         "VALUES ('s1', ?, 0, ?, ?)",
                         [("/r/worked", now, now - 3600), ("/r/looked", now, None), ("/r/old", now, now - 3 * 86400)])
    _, live = store.worktree_usage(now)
    assert set(live) == {"/r/worked"}  # 참고만 한 곳·오래전 작업한 곳은 보호 안 함


def test_ai_opinions_group_judgment_items(monkeypatch, capsys, tmp_path):
    import json
    from stoner import gcjudge
    from stoner.classify import ASK
    from stoner.snapshot import Snapshot
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))

    def r(name):
        wt = git_scan.Worktree("dp", Path(f"/r/{name}"), f"feature/{name}", "abc", Path("/c"), prunable=True)
        return Row(wt, [], None, None, Verdict(ASK, ["PR 이 머지 없이 닫힘"]))

    rows = [r("DP-1-a"), r("DP-2-b"), r("DP-3-c")]
    reply = {"/r/DP-1-a": {"decision": "delete", "reason": "다른 PR 로 반영됨"},
             "/r/DP-2-b": {"decision": "keep", "reason": "최근 작업"}, "/r/zzz": {"decision": "delete"}}
    script = tmp_path / "judge.sh"
    script.write_text(f"cat > /dev/null; echo '{json.dumps(reply, ensure_ascii=False)}'")
    opinions = gcjudge.judge(rows, f"sh {script}")
    assert set(opinions) == {"/r/DP-1-a", "/r/DP-2-b"}  # 모르는 경로는 버림
    gc.run(Snapshot(Path("/r"), rows, [], {}, True, True, [], 0.0), apply=False, interactive=False,
           root=Path("/r"), ai=opinions)
    out = capsys.readouterr().out
    assert out.index("AI: 지워도 됨") < out.index("AI: 남김") < out.index("PR 이 머지 없이 닫힘")  # 의견 없는 건 이유 묶음
    assert "다른 PR 로 반영됨" in out
    assert gcjudge.judge(rows, "exit 1") == {}


def test_take_likely_moves_ai_delete_and_lossless_rows(monkeypatch, capsys):
    from stoner.snapshot import Snapshot
    removed = []
    monkeypatch.setattr(gc, "remove", lambda row: removed.append(str(row.wt.path)) or (True, ""))
    monkeypatch.setattr(gc, "_record", lambda *a: None)

    def r(name, repo="dp", **kw):
        wt = git_scan.Worktree(repo, Path(f"/r/{name}"), f"feature/{name}", "abc", Path("/c"))
        wt.dirty, wt.kept_ignored = kw.get("dirty", False), kw.get("ignored", [])
        wt.has_submodules = kw.get("sub", False)
        return Row(wt, [], None, None, Verdict(ASK, ["PR 이 머지 없이 닫힘"]))

    rows = [r("ok"), r("dirty", dirty=True), r("ign", ignored=[".envrc.local"]), r("sub", sub=True),
            r("keep"), r("lookup-failed", repo="restricted")]
    ai = {f"/r/{n}": {"decision": "delete", "reason": "끝남"}
          for n in ("ok", "dirty", "ign", "sub", "lookup-failed")}
    ai["/r/keep"] = {"decision": "keep", "reason": "진행 중"}
    gc.run(Snapshot(Path("/r"), rows, [], {}, True, False, ["restricted"], 0.0),
           apply=True, interactive=False, root=Path("/r"),
           ai=ai, take_likely=True)
    assert removed == ["/r/ok"]
    picked, review = capsys.readouterr().out.split("[판단 필요]", 1)
    assert "AI 추천" in picked and "lookup-failed" not in picked
    assert "lookup-failed" in review


def test_force_only_for_clean_submodule_worktrees():
    w = git_scan.Worktree("dp", Path("/r/x"), "b", "abc", Path("/c"))
    assert gc._remove_args(w) == ["worktree", "remove", "/r/x"]
    w.has_submodules = True
    assert gc._remove_args(w) == ["worktree", "remove", "/r/x"]  # 안쪽 확인 안 됨 → --force 안 씀
    w.submodules_clean = True
    assert gc._remove_args(w) == ["worktree", "remove", "--force", "/r/x"]
    w.dirty = True
    assert gc._remove_args(w) == ["worktree", "remove", "/r/x"]


def test_inspect_checks_inside_submodules(tmp_path):
    c = ["-c", "user.email=t@t", "-c", "user.name=t", "-c", "protocol.file.allow=always"]
    sub = tmp_path / "sub"
    sub.mkdir()
    git(sub, "init", "-q", "-b", "main")
    git(sub, *c, "commit", "-q", "--allow-empty", "-m", "s")
    main = tmp_path / "main"
    main.mkdir()
    git(main, "init", "-q", "-b", "main")
    git(main, *c, "submodule", "add", "-q", str(sub), "lib")
    git(main, *c, "commit", "-q", "-m", "add sub")
    git(main / "lib", "update-ref", "refs/remotes/origin/main", "HEAD")  # submodule 커밋은 원격에 있음
    w = git_scan.inspect(git_scan.Worktree("m", main, "main", None, None))
    assert w.has_submodules and w.submodules_clean
    (main / "lib" / "new.txt").write_text("x")  # submodule 안에 변경
    assert not git_scan.inspect(git_scan.Worktree("m", main, "main", None, None)).submodules_clean


@pytest.mark.parametrize("dirty", [True, False])
def test_missing_git_link(repo, dirty):
    main, wt = repo
    (wt / ".git").unlink()
    if dirty:
        (wt / "notes").write_text("keep")
    ok, msg = gc.remove(row_for(main, wt))
    assert ok is not dirty, msg
    assert wt.exists() is dirty
    if dirty:
        assert (wt / "notes").read_text() == "keep"
        assert str(wt) in git(main, "worktree", "list")


def test_missing_git_link_preserves_ignored_and_sibling(repo):
    main, wt = repo
    sibling = wt.parent / "missing"
    git(main, "worktree", "add", "-b", "other", str(sibling))
    shutil.rmtree(sibling)
    (wt / ".git").unlink()
    (main / ".git/info/exclude").write_text("private\n")
    (wt / "private").write_text("keep")
    assert gc.remove(row_for(main, sibling))[0]
    assert not gc.remove(row_for(main, wt))[0]
    assert (wt / "private").read_text() == "keep"
    assert str(wt) in git(main, "worktree", "list")


def test_broken_link_with_live_agent_or_modified_tracked_file(repo, monkeypatch):
    main, wt = repo
    tracked = wt / "tracked"
    tracked.write_text("original")
    git(wt, "add", "tracked")
    git(wt, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "file")
    (wt / ".git").unlink()
    row = row_for(main, wt)
    monkeypatch.setattr(agents, "running_agents", lambda: [Namespace(cwd=wt)])
    assert not gc.remove(row)[0] and not (wt / ".git").exists()
    monkeypatch.setattr(agents, "running_agents", lambda: [])
    tracked.write_text("edited")
    assert not gc.remove(row)[0] and tracked.read_text() == "edited"
    tracked.write_text("original")
    assert gc.remove(row)[0] and not wt.exists()
