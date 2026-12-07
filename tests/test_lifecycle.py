import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

from stoner import git_scan, hooks_install, install, lifecycle, setup


def git(*args, cwd):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True)


def repo(path: Path) -> Path:
    path.mkdir(parents=True)
    git("init", "-q", cwd=path)
    return path


def names(repos):
    return {p.name for p in repos.values()}


def test_discover_repos_walks_nested_folders(tmp_path):
    repo(tmp_path / "flat")
    repo(tmp_path / "org" / "nested")
    repo(tmp_path / "a" / "b" / "c" / "too-deep")
    repo(tmp_path / "web" / "node_modules" / "pkg")
    inner = repo(tmp_path / "outer")
    repo(inner / "vendor" / "inside")  # 레포 안은 내려가지 않음
    assert names(git_scan.discover_repos(tmp_path)) == {"flat", "nested", "outer"}


def test_discover_repos_root_is_repo(tmp_path):
    root = repo(tmp_path / "app")
    (root / "src").mkdir()
    assert list(git_scan.discover_repos(root).values()) == [root]


def test_guess_root_picks_folder_with_most_repos(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(setup, "_NOT_WORK", ("/tmp/x",))  # pytest 임시 폴더가 /var/folders 아래라 임시 폴더 제외를 좁힘
    a, b = repo(tmp_path / "work" / "a"), repo(tmp_path / "work" / "b")
    c = repo(tmp_path / "other" / "c")
    (a / "src").mkdir()
    plugin = repo(tmp_path / ".claude" / "plugins" / "p")
    cwds = [a, a / "src", b, c, plugin, Path("/tmp/x/y")]
    assert setup.guess_root(cwds) == (tmp_path / "work", 2)


def test_guess_root_counts_worktree_by_its_repo(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(setup, "_NOT_WORK", ())
    main = repo(tmp_path / "work" / "app")
    (main / "f").write_text("x")
    git("add", "f", cwd=main)
    git("commit", "-qm", "init", cwd=main)
    git("worktree", "add", "-q", str(tmp_path / "elsewhere" / "app-DP-1"), "-b", "DP-1", cwd=main)
    assert setup.guess_root([tmp_path / "elsewhere" / "app-DP-1"]) == (tmp_path / "work", 1)


def test_guess_root_falls_back(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "code").mkdir()
    assert setup.guess_root([]) == (tmp_path / "code", 0)


def test_hook_remove_undoes_merge_and_keeps_others():
    other = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "say done"}]}],
                       "PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "lint"}]}]}}
    config = copy.deepcopy(other)
    hooks_install.merge(config, "claude", ["SessionStart", "PostToolUse", "Stop"], True)
    assert config != other
    removed = hooks_install.remove(config, "claude")
    assert set(removed) == {"SessionStart", "PostToolUse", "Stop", "PermissionRequest", "Notification", "StopFailure"}
    assert config == other


def test_hook_remove_splits_shared_entry():
    config = {"hooks": {"Stop": [{"hooks": [{"command": "/x/stoner hook codex"}, {"command": "keep me"}]}]}}
    assert hooks_install.remove(config, "codex") == ["Stop"]
    assert config == {"hooks": {"Stop": [{"hooks": [{"command": "keep me"}]}]}}


def test_strip_codex_mcp():
    text = ('model = "x"\n\n[mcp_servers.other]\ncommand = "o"\n\n[mcp_servers.stoner]\ncommand = "/s"\nargs = ["mcp"]\n\n'
            '[mcp_servers.stoner.tools.status]\napproval_mode = "approve"\n\n[features]\nhooks = true\n')
    assert install.strip_codex_mcp(text) == ('model = "x"\n\n[mcp_servers.other]\ncommand = "o"\n\n'
                                             '[features]\nhooks = true\n')


def _fake_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))  # 스캐너 설치 경로(~/.local/bin) 등 실행 때 HOME 을 읽는 경로
    claude = tmp_path / ".claude" / "settings.json"
    codex_hooks = tmp_path / ".codex" / "hooks.json"
    codex_cfg = tmp_path / ".codex" / "config.toml"
    for path in (claude, codex_hooks):
        path.parent.mkdir(parents=True, exist_ok=True)
        config = {"hooks": {"Stop": [{"hooks": [{"command": "keep"}]}]}}
        hooks_install.merge(config, "claude" if path == claude else "codex", ["Stop", "PostToolUse"], False)
        path.write_text(json.dumps(config))
    codex_cfg.write_text('[mcp_servers.stoner]\ncommand = "/s"\n')
    skills = [tmp_path / ".claude/skills/stoner", tmp_path / ".codex/skills/stoner"]
    for s in skills:
        s.parent.mkdir(parents=True)
        s.symlink_to(install.SKILL_SRC)
    home = tmp_path / ".stoner"
    data = home / "data"
    data.mkdir(parents=True)
    monkeypatch.setattr(lifecycle.sys, "prefix", str(home / "venv"))  # ~/.stoner/venv 설치에서 도는 것처럼
    (home / "venv/bin").mkdir(parents=True)
    (home / "venv/bin/stoner-scan").write_text("")
    (home / "venv/bin/stoner").write_text("")
    (home / "src").symlink_to(lifecycle.SRC)
    (tmp_path / ".local/bin").mkdir(parents=True)
    (tmp_path / ".local/bin/stoner").symlink_to(home / "venv/bin/stoner")
    (data / "stoner.db").write_text("")
    monkeypatch.setattr(hooks_install, "TARGETS", {"claude": (claude, [], True), "codex": (codex_hooks, [], False)})
    monkeypatch.setenv("CODEX_HOME", str(codex_cfg.parent))
    monkeypatch.setattr(install, "SKILL_TARGETS", skills)
    monkeypatch.setattr(install, "LAUNCH_AGENTS", tmp_path / "LaunchAgents")
    monkeypatch.setattr(install, "PLIST", tmp_path / "LaunchAgents" / "dev.stoner.sync.plist")
    monkeypatch.setattr(install.shutil, "which", lambda name: None)  # claude·uv 없음 → 외부 명령 안 부름
    monkeypatch.delenv("STONER_DB", raising=False)
    return claude, codex_hooks, codex_cfg, skills, data


def test_uninstall_dry_run_changes_nothing(tmp_path, monkeypatch):
    claude, codex_hooks, codex_cfg, skills, data = _fake_home(tmp_path, monkeypatch)
    before = [claude.read_text(), codex_hooks.read_text(), codex_cfg.read_text()]
    assert lifecycle.uninstall(yes=False, keep_data=False, dry_run=True) == 0
    assert [claude.read_text(), codex_hooks.read_text(), codex_cfg.read_text()] == before
    assert all(s.is_symlink() for s in skills) and data.exists()


def test_uninstall_yes_removes_everything(tmp_path, monkeypatch):
    claude, codex_hooks, codex_cfg, skills, data = _fake_home(tmp_path, monkeypatch)
    assert lifecycle.uninstall(yes=True, keep_data=False, dry_run=False) == 0
    for path in (claude, codex_hooks):
        assert json.loads(path.read_text()) == {"hooks": {"Stop": [{"hooks": [{"command": "keep"}]}]}}
    assert "stoner" not in codex_cfg.read_text()
    assert not any(s.exists() or s.is_symlink() for s in skills) and not data.exists()
    assert not (tmp_path / ".stoner").exists() and not (tmp_path / ".local/bin/stoner").is_symlink()
    assert lifecycle.SRC.exists()  # 소스는 링크만 지우고 그대로


def test_uninstall_keep_data(tmp_path, monkeypatch):
    *_, data = _fake_home(tmp_path, monkeypatch)
    lifecycle.uninstall(yes=True, keep_data=True, dry_run=False)
    assert (data / "stoner.db").exists()


def test_uninstall_needs_yes_without_terminal(tmp_path, monkeypatch):
    claude, *_ = _fake_home(tmp_path, monkeypatch)
    before = claude.read_text()
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert lifecycle.uninstall(yes=False, keep_data=False, dry_run=False) == 1
    assert claude.read_text() == before


def test_update_pulls_and_reregisters(tmp_path, monkeypatch):
    origin = tmp_path / "origin.git"
    git("init", "-q", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    work = tmp_path / "work"
    git("clone", "-q", str(origin), str(work), cwd=tmp_path)
    (work / "tools" / "stoner").mkdir(parents=True)
    (work / "tools" / "stoner" / "a.py").write_text("1")
    git("add", ".", cwd=work)
    git("commit", "-qm", "first", cwd=work)
    git("push", "-q", "origin", "HEAD:main", cwd=work)
    installed = tmp_path / "installed"
    git("clone", "-q", str(origin), str(installed), cwd=tmp_path)
    (work / "tools" / "stoner" / "a.py").write_text("2")
    git("commit", "-qam", "change stoner", cwd=work)
    git("push", "-q", "origin", "HEAD:main", cwd=work)

    calls = []
    monkeypatch.setattr(lifecycle, "SRC", installed / "tools" / "stoner")
    monkeypatch.setattr(lifecycle, "in_home_venv", lambda: True)
    monkeypatch.setattr(lifecycle, "_stoner", lambda: ["true"])
    real_run = lifecycle.subprocess.run
    monkeypatch.setattr(lifecycle.subprocess, "run", lambda args, **kw: calls.append(args) or real_run(args, **kw))
    assert lifecycle.update() == 0
    assert (installed / "tools" / "stoner" / "a.py").read_text() == "2"
    assert ["true", "install-hooks"] in calls and not any(c[:2] == ["uv", "tool"] for c in calls)
    assert not any(c[:2] == ["launchctl", "kickstart"] for c in calls)  # listen 상시 실행 미등록이면 그대로
    calls.clear()
    assert lifecycle.update() == 0 and calls[-1][:3] == ["git", "-C", str(installed / "tools" / "stoner")]  # 이미 최신


def test_update_restarts_registered_listen(tmp_path, monkeypatch):
    """떠 있는 listen 은 예전 코드를 계속 쓰므로 update 가 변경을 받으면 다시 띄움."""
    origin = tmp_path / "origin.git"
    git("init", "-q", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    work = tmp_path / "work"
    git("clone", "-q", str(origin), str(work), cwd=tmp_path)
    (work / "a.py").write_text("1")
    git("add", ".", cwd=work)
    git("commit", "-qm", "first", cwd=work)
    git("push", "-q", "origin", "HEAD:main", cwd=work)
    installed = tmp_path / "installed"
    git("clone", "-q", str(origin), str(installed), cwd=tmp_path)
    (work / "a.py").write_text("2")
    git("commit", "-qam", "change", cwd=work)
    git("push", "-q", "origin", "HEAD:main", cwd=work)
    install.listen_plist_path().parent.mkdir(parents=True)
    install.listen_plist_path().write_text("x")

    calls = []
    monkeypatch.setattr(lifecycle, "SRC", installed)
    monkeypatch.setattr(lifecycle, "in_home_venv", lambda: True)
    monkeypatch.setattr(lifecycle, "_stoner", lambda: ["true"])
    real_run = subprocess.run

    def fake_run(args, **kw):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "") if args[0] == "launchctl" else real_run(args, **kw)
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert lifecycle.update() == 0
    kick = [c for c in calls if c[:3] == ["launchctl", "kickstart", "-k"]]
    assert len(kick) == 1 and kick[0][3].endswith("/dev.stoner.listen")
    # 새 코드로 스키마를 맞추는 일이 hook·MCP 재확인보다 먼저, 옛 코드 프로세스 목록은 listen 재시작 뒤 마지막에
    py = [i for i, c in enumerate(calls) if c[0] == sys.executable]
    assert "own_schema=True" in calls[py[0]][2] and calls.index(["true", "install-scanner", "--no-rust-install"]) > py[0]
    assert "stale.report" in calls[-1][2] and calls.index(kick[0]) < len(calls) - 1


def test_listen_restart_needs_registration(capsys):
    assert install.restart_listen() is False
    assert "install-listen" in capsys.readouterr().out


def test_update_without_upstream(tmp_path, monkeypatch):
    src = repo(tmp_path / "src")
    monkeypatch.setattr(lifecycle, "SRC", src)
    assert lifecycle.update() == 1


def test_uninstall_leaves_no_empty_configs_or_backups(tmp_path, monkeypatch):
    """stoner 가 만든 ~/.codex/hooks.json 은 지우고, 빈 "hooks" 키도 남기지 않음. 예전 .bak-stoner 백업도 지움."""
    claude, codex_hooks, codex_cfg, skills, data = _fake_home(tmp_path, monkeypatch)
    monkeypatch.setenv("STONER_DB", str(data / "stoner.db"))
    for path, agent in ((claude, "claude"), (codex_hooks, "codex")):
        config = {}
        hooks_install.merge(config, agent, ["Stop"], False)
        path.write_text(json.dumps(config))
        path.with_name(path.name + ".bak-stoner").write_text("{}")
    lifecycle.uninstall(yes=True, keep_data=True, dry_run=False)
    assert json.loads(claude.read_text()) == {} and not codex_hooks.exists()
    assert not list(tmp_path.rglob("*.bak-stoner"))
    assert (data / "backups" / ".claude__settings.json.orig").exists()  # 백업은 데이터 폴더에만


def test_install_backs_up_into_data_folder(tmp_path, monkeypatch):
    claude, *_, data = _fake_home(tmp_path, monkeypatch)
    monkeypatch.setenv("STONER_DB", str(data / "stoner.db"))
    claude.write_text("{}")
    hooks_install.install(dry_run=False)
    hooks_install.install(dry_run=False)  # 두 번째는 이미 설치됨 → 원본 백업은 그대로
    assert (data / "backups" / ".claude__settings.json.orig").read_text() == "{}"
    assert not claude.with_name("settings.json.bak-stoner").exists()


def test_source_warning_for_work_branch(tmp_path, monkeypatch):
    src = repo(tmp_path / "src")
    (src / "f").write_text("x")
    git("add", "f", cwd=src)
    git("commit", "-qm", "i", cwd=src)
    fake_module = src / "a" / "b" / "c.py"
    monkeypatch.setattr(setup, "__file__", str(fake_module))
    monkeypatch.setattr(setup, "_NOT_WORK", ())
    git("checkout", "-qB", "main", cwd=src)
    assert setup.source_warning() is None
    git("checkout", "-qb", "feature/DP-1", cwd=src)
    assert "feature/DP-1" in setup.source_warning()


def test_update_moves_old_install_with_install_sh(tmp_path, monkeypatch):
    """예전 uv tool 설치에서 update 하면 받은 뒤 install.sh 로 ~/.stoner 구조로 옮김."""
    origin = tmp_path / "origin.git"
    git("init", "-q", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    src = tmp_path / "src"
    git("clone", "-q", str(origin), str(src), cwd=tmp_path)
    (src / "install.sh").write_text("echo moved > moved.txt\n")
    git("add", ".", cwd=src)
    git("commit", "-qm", "i", cwd=src)
    git("push", "-q", "origin", "HEAD:main", cwd=src)
    monkeypatch.setattr(lifecycle, "SRC", src)
    monkeypatch.setattr(lifecycle, "in_home_venv", lambda: False)
    monkeypatch.chdir(tmp_path)
    assert lifecycle.update() == 0 and (tmp_path / "moved.txt").exists()


def test_data_dir_prefers_new_home_and_falls_back_to_old(tmp_path, monkeypatch):
    from stoner import store
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("STONER_HOME", raising=False)
    monkeypatch.setattr(store, "Path", store.Path)
    assert store.data_dir() == tmp_path / ".stoner/data"
    (tmp_path / ".local/share/stoner").mkdir(parents=True)
    assert store.data_dir() == tmp_path / ".local/share/stoner"  # 옮기기 전에는 예전 위치를 계속 씀
    (tmp_path / ".stoner/data").mkdir(parents=True)
    assert store.data_dir() == tmp_path / ".stoner/data"


def test_ensure_layout_moves_old_data_and_links(tmp_path, monkeypatch):
    from stoner import store
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("STONER_HOME", raising=False)
    monkeypatch.delenv("STONER_DB", raising=False)
    old = tmp_path / ".local/share/stoner"
    old.mkdir(parents=True)
    (old / "stoner.db").write_text("db")
    home = tmp_path / ".stoner"
    (home / "venv/bin").mkdir(parents=True)
    (home / "venv/bin/stoner").write_text("")
    monkeypatch.setattr(lifecycle.sys, "prefix", str(home / "venv"))
    monkeypatch.setattr(install, "LAUNCH_AGENTS", tmp_path / "LaunchAgents")
    monkeypatch.setattr(lifecycle, "_uv_tool_installed", lambda: False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    lifecycle.ensure_layout(dry_run=False)
    assert (home / "data/stoner.db").read_text() == "db" and not old.exists()
    assert (home / "src").resolve() == lifecycle.SRC and (home / store.HOME_MARKER).exists()
    assert (tmp_path / ".local/bin/stoner").resolve() == (home / "venv/bin/stoner").resolve()
    lifecycle.ensure_layout(dry_run=False)  # 다시 실행해도 같음
    assert store.data_dir() == home / "data"


def _source(path: Path, marker: str = "") -> Path:
    """install.sh·pyproject.toml·src/stoner 가 있는 가짜 stoner 소스 (install.sh 는 실행됐다는 표시만 남김)."""
    (path / "src/stoner").mkdir(parents=True)
    (path / "src/stoner/__init__.py").write_text("")
    (path / "pyproject.toml").write_text('[project]\nname = "stoner"\n')
    (path / "install.sh").write_text(f"echo {marker or path.name} > installed.txt\n")
    return path


@pytest.fixture
def tty_yes(monkeypatch):
    """터미널에서 y 로 답함 (--source 는 터미널에서만 진행)."""
    answers = []
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": answers.pop(0) if answers else "y")
    return answers


def test_switch_source_clones_url_and_runs_its_install(tmp_path, monkeypatch, tty_yes):
    """URL 을 주면 --dir 에 clone 하고 그 install.sh 를 실행, 옛 소스 경로를 previous_source 에 남김."""
    from stoner import store
    upstream = _source(repo(tmp_path / "upstream"), "new")
    git("add", ".", cwd=upstream)
    git("commit", "-qm", "i", cwd=upstream)
    old = _source(tmp_path / "mono" / "tools" / "stoner")
    monkeypatch.setattr(lifecycle, "SRC", old)
    monkeypatch.chdir(tmp_path)
    dest = tmp_path / "stoner"
    assert lifecycle.switch_source(str(upstream.as_uri()), str(dest)) == 0
    assert (dest / "install.sh").exists() and (tmp_path / "installed.txt").read_text().strip() == "new"
    assert store.get_setting(store.connect(), lifecycle.PREVIOUS_SOURCE, "") == str(old)


def test_switch_source_refuses_foreign_or_dirty_dest(tmp_path, monkeypatch, capsys, tty_yes):
    upstream = _source(repo(tmp_path / "upstream"))
    git("add", ".", cwd=upstream)
    git("commit", "-qm", "i", cwd=upstream)
    monkeypatch.setattr(lifecycle, "SRC", _source(tmp_path / "old"))
    monkeypatch.chdir(tmp_path)
    other = repo(tmp_path / "other")  # 다른 레포가 이미 그 자리에 있음
    assert lifecycle.switch_source(upstream.as_uri(), str(other)) == 1
    dest = tmp_path / "stoner"
    git("clone", "-q", upstream.as_uri(), str(dest), cwd=tmp_path)
    (dest / "local.txt").write_text("x")  # 같은 URL 의 clone 이지만 커밋 안 한 변경
    assert lifecycle.switch_source(upstream.as_uri() + "/", str(dest)) == 1
    assert not (tmp_path / "installed.txt").exists()
    (dest / "local.txt").unlink()  # 깨끗해지면 기존 clone 을 그대로 씀
    assert lifecycle.switch_source(upstream.as_uri(), str(dest)) == 0


def test_switch_source_local_folder_checks(tmp_path, monkeypatch, tty_yes):
    old = _source(tmp_path / "old")
    monkeypatch.setattr(lifecycle, "SRC", old)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "notstoner").mkdir()
    assert lifecycle.switch_source(str(tmp_path / "notstoner")) == 1
    assert lifecycle.switch_source(str(old)) == 0 and not (tmp_path / "installed.txt").exists()  # 이미 이 소스
    assert lifecycle.switch_source(str(_source(tmp_path / "new"))) == 0
    assert (tmp_path / "installed.txt").read_text().strip() == "new"


def test_switch_source_needs_a_terminal(tmp_path, monkeypatch, capsys):
    """에이전트 Bash 처럼 터미널이 아니면 받지도 실행하지도 않음 (다른 곳의 install.sh 를 실행하므로)."""
    monkeypatch.setattr(lifecycle, "SRC", _source(tmp_path / "old"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert lifecycle.switch_source(str(_source(tmp_path / "new"))) == 1
    assert not (tmp_path / "installed.txt").exists() and "터미널" in capsys.readouterr().out


def test_switch_source_asks_before_cloning(tmp_path, monkeypatch, tty_yes):
    upstream = _source(repo(tmp_path / "upstream"))
    git("add", ".", cwd=upstream)
    git("commit", "-qm", "i", cwd=upstream)
    monkeypatch.setattr(lifecycle, "SRC", _source(tmp_path / "old"))
    monkeypatch.chdir(tmp_path)
    tty_yes.append("n")
    assert lifecycle.switch_source(upstream.as_uri(), str(tmp_path / "stoner")) == 1
    assert not (tmp_path / "stoner").exists()  # n 이면 clone 도 안 함


def test_switch_source_updates_an_existing_clone(tmp_path, monkeypatch, tty_yes):
    upstream = _source(repo(tmp_path / "upstream"), "new")
    git("add", ".", cwd=upstream)
    git("commit", "-qm", "i", cwd=upstream)
    dest = tmp_path / "stoner"
    git("clone", "-q", upstream.as_uri(), str(dest), cwd=tmp_path)
    (upstream / "NEWER").write_text("x")
    git("add", ".", cwd=upstream)
    git("commit", "-qm", "newer", cwd=upstream)
    monkeypatch.setattr(lifecycle, "SRC", _source(tmp_path / "old"))
    monkeypatch.chdir(tmp_path)
    assert lifecycle.switch_source(upstream.as_uri(), str(dest)) == 0
    assert (dest / "NEWER").exists()  # 오래된 clone 을 그대로 설치하지 않고 받아서 씀


def test_switch_source_url_is_not_read_as_a_git_option(tmp_path, monkeypatch, tty_yes):
    monkeypatch.setattr(lifecycle, "SRC", _source(tmp_path / "old"))
    monkeypatch.chdir(tmp_path)
    pwn = tmp_path / "pwned"
    assert lifecycle.switch_source(f"--upload-pack=touch {pwn}", str(tmp_path / "stoner")) == 1
    assert not pwn.exists()


@pytest.mark.parametrize("command", ["stoner update --source https://example.com/x.git",
                                     "stoner update --dir ~/s --source /tmp/x"])
def test_guard_asks_for_update_source(command):
    from stoner import guard
    assert guard.decide("Bash", {"command": command}, "/repo")[0] == guard.ASK
    assert guard.self_protect("Bash", {"command": command}, "/repo")
    assert guard.self_protect("Bash", {"command": "stoner update"}, "/repo") is None


def test_vendored_top_detects_copy_inside_another_repo(tmp_path, monkeypatch):
    mono = repo(tmp_path / "mono")
    sub = mono / "tools" / "stoner"
    sub.mkdir(parents=True)
    monkeypatch.setattr(lifecycle, "SRC", sub)
    assert lifecycle.vendored_top().resolve() == mono.resolve()
    monkeypatch.setattr(lifecycle, "SRC", mono)
    assert lifecycle.vendored_top() is None


def test_install_skill_repoints_old_stoner_link(tmp_path, monkeypatch):
    """옮기기 전 소스의 스킬 링크(깨진 것 포함)는 지금 소스로 바꾸고, stoner 스킬이 아닌 링크·파일은 그대로."""
    old_skill = tmp_path / "mono/tools/stoner/skills/stoner"
    old_skill.mkdir(parents=True)
    (old_skill / "SKILL.md").write_text("---\nname: stoner\ndescription: x\n---\n")
    moved, broken, foreign, plain = (tmp_path / f"{n}/skills/stoner" for n in ("a", "b", "c", "d"))
    for p in (moved, broken, foreign, plain):
        p.parent.mkdir(parents=True)
    moved.symlink_to(old_skill)
    broken.symlink_to(tmp_path / "gone/skills/stoner")
    other = tmp_path / "x/skills/stoner"
    other.mkdir(parents=True)
    (other / "SKILL.md").write_text("---\nname: something-else\n---\n")
    foreign.symlink_to(other)
    plain.mkdir()
    monkeypatch.setattr(install, "SKILL_TARGETS", [moved, broken, foreign, plain])
    install.install_skill(dry_run=False)
    assert moved.resolve() == install.SKILL_SRC and broken.resolve() == install.SKILL_SRC
    assert foreign.resolve() == other.resolve() and plain.is_dir() and not plain.is_symlink()


def test_homebrew_update_setup_and_commands(tmp_path, monkeypatch, capsys):
    from stoner import cli, scanner, store, updates

    prefix = tmp_path / "Cellar/stoner/0.1.1/libexec"
    prefix.mkdir(parents=True)
    opt = tmp_path / "opt/stoner"
    (prefix / ".stoner-homebrew").write_text(f"{opt}\n")
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.setattr(lifecycle, "_git", lambda *_: pytest.fail("Homebrew must not run git to update"))
    monkeypatch.setattr(updates, "_git", lifecycle._git)
    monkeypatch.setattr(scanner, "cargo", lambda: pytest.fail("Homebrew must not build Rust at setup"))
    monkeypatch.setattr(lifecycle, "_uv_tool_installed", lambda: pytest.fail("Homebrew must not modify uv installs"))
    lifecycle.ensure_layout(False)
    assert not lifecycle.link_path().exists()
    assert setup.source_warning() is None
    assert not scanner.install(ask_rust=True)
    assert install.mcp_command() == [str(opt / "bin/stoner"), "mcp"]
    assert install.schedule_plist(600)["ProgramArguments"][0] == str(opt / "bin/stoner")
    assert hooks_install._command("codex").endswith(f" || exec {opt}/bin/stoner hook codex")
    with pytest.raises(SystemExit) as rejected:
        monkeypatch.setattr(sys, "argv", ["stoner", "update", "--source", "example"])
        cli.main()
    assert rejected.value.code == 1
    assert lifecycle.update() == updates.run_check(quiet=False) == 0
    assert capsys.readouterr().out.count("brew upgrade bitg4after/tap/stoner") == 3
    with store.connect() as conn:
        store.set_setting(conn, "update_behind", "2")
        assert updates.notice(conn) is None


def test_homebrew_native_binaries_use_stable_paths(tmp_path, monkeypatch):
    from stoner import distribution, git_scan, scanner

    keg = tmp_path / "Cellar/stoner/0.2.2"
    opt = tmp_path / "opt/stoner"
    opt.parent.mkdir()
    opt.symlink_to(keg)
    bin_dir = keg / "libexec/bin"
    bin_dir.mkdir(parents=True)
    monkeypatch.setattr(sys, "prefix", str(bin_dir.parent))
    monkeypatch.setattr(distribution, "brew_prefix", lambda: opt)
    monkeypatch.setattr(lifecycle, "in_home_venv", lambda: False)
    monkeypatch.delenv("STONER_SCAN", raising=False)
    monkeypatch.delenv("STONER_SCAN_BIN", raising=False)
    for crate in scanner.crates():
        for name in crate.bins:
            (bin_dir / name).touch(mode=0o755)

    stable_bin = opt / "libexec/bin"
    assert scanner.install(ask_rust=True)
    assert git_scan.scanner_binary() == str(stable_bin / "stoner-scan")
    assert install.mcp_command() == [str(stable_bin / "stoner-mcp")]
    assert hooks_install._command("claude") == (
        f"[ -x {stable_bin}/stoner-hook ] && exec {stable_bin}/stoner-hook claude "
        f"|| exec {opt}/bin/stoner hook claude"
    )
    assert hooks_install.rust_path("hook-wait") == stable_bin / "stoner-wait"
    assert scanner.uninstall(dry_run=False) == []
    (bin_dir / "stoner-mcp").chmod(0o644)
    assert install.mcp_command() == [str(opt / "bin/stoner"), "mcp"]


def test_homebrew_skill_link_replaces_versioned_link(tmp_path, monkeypatch):
    from stoner import distribution

    keg = tmp_path / "Cellar/stoner/0.1.1"
    source = keg / "share/stoner/skills/stoner"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text("---\nname: stoner\n---\n")
    opt = tmp_path / "opt"
    opt.symlink_to(keg)
    agent = tmp_path / ".claude/skills/stoner"
    agent.parent.mkdir(parents=True)
    agent.symlink_to(source)
    monkeypatch.setattr(distribution, "brew_prefix", lambda: opt)
    monkeypatch.setattr(install, "SKILL_SRC", opt / "share/stoner/skills/stoner")
    monkeypatch.setattr(install, "SKILL_TARGETS", [agent])
    install.install_skill(False)
    assert agent.readlink() == install.SKILL_SRC
