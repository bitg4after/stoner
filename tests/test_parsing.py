from pathlib import Path

from stoner.agents import env_stack
from stoner.git_scan import Worktree, parse_worktree_porcelain, repo_name

PORCELAIN = """worktree /r/.bare
bare

worktree /r/DP-1-x
HEAD abc
branch refs/heads/feature/DP-1

worktree /r/DP-2
HEAD def
detached
"""


def test_parse_worktree_porcelain():
    entries = parse_worktree_porcelain(PORCELAIN)
    assert len(entries) == 3
    assert "bare" in entries[0]
    assert entries[1]["branch"] == "refs/heads/feature/DP-1"
    assert "detached" in entries[2]


def test_ticket_key_from_branch_then_dir():
    assert Worktree("r", Path("/r/x"), "hotfix/DP-37-sync", None).ticket_key == "DP-37"
    assert Worktree("r", Path("/r/DP-48"), None, None, detached=True).ticket_key == "DP-48"
    assert Worktree("r", Path("/r/tmp"), "tmp/foo", None).ticket_key is None


def test_repo_name():
    assert repo_name(Path("/p/app/.bare")) == "app"
    assert repo_name(Path("/p/infra/.git")) == "infra"


def test_env_stack():
    assert env_stack({"CMUX_WORKSPACE_ID": "x", "GHOSTTY_SURFACE_ID": "y", "HERDR_ENV": "1"}) == ["cmux", "herdr"]
    assert env_stack({"GHOSTTY_SURFACE_ID": "y"}) == ["ghostty"]
    assert env_stack({"TERM_PROGRAM": "iTerm.app"}) == ["iterm.app"]


def test_discover_repos_finds_bare_container_layout(tmp_path):
    import subprocess
    from stoner.git_scan import discover_repos

    def git(*args, cwd):
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)

    plain = tmp_path / "plain"
    plain.mkdir()
    git("init", "-q", cwd=plain)
    # airflow/.bare + airflow/main, airflow/alice 처럼 상위 폴더에 .git 이 없는 묶음
    box = tmp_path / "box"
    box.mkdir()
    git("init", "-q", "--bare", ".bare", cwd=box)
    git("-c", "user.name=t", "-c", "user.email=t@t", "--git-dir=.bare", "worktree", "add", "-q", "--orphan",
        "-b", "main", "main", cwd=box)
    git("--git-dir=.bare", "worktree", "add", "-q", "--orphan", "-b", "alice", "alice", cwd=box)
    (tmp_path / "notrepo").mkdir()
    repos = discover_repos(tmp_path)
    assert {p.name for p in repos} == {".git", ".bare"}
    assert repos[(box / ".bare").resolve()].parent == box.resolve() or repos[(box / ".bare").resolve()].parent == box
