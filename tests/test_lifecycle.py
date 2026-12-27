import copy
import json
import os
import plistlib
import shlex
import shutil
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
    assert set(removed) == {"SessionStart", "PostToolUse", "Stop", "PermissionRequest", "Notification", "StopFailure",
                            "PreToolUse"}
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
    monkeypatch.setattr(lifecycle, "_brew_available", lambda _: False)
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


@pytest.fixture
def listen_clock(monkeypatch):
    import time
    from types import SimpleNamespace

    elapsed = [0.0]

    def sleep(seconds):
        elapsed[0] += seconds

    monkeypatch.setattr(install, "time", SimpleNamespace(time=time.time, monotonic=lambda: elapsed[0], sleep=sleep))
    monkeypatch.setattr(lifecycle, "time", install.time)
    monkeypatch.setattr(install.proc, "start_id", lambda pid: str(time.time()))


@pytest.fixture
def registered_listen(monkeypatch, listen_clock):
    import time

    path, data = install.listen_plist("telegram")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plistlib.dumps(data))
    calls = []

    def simulate(*, loaded=True, kick=0, pid=12, version=None):
        def run(args, **kw):
            calls.append(args)
            if args[1] == "print":
                if len(calls) == 1 and not loaded:
                    return subprocess.CompletedProcess(args, 113, "", "")
                current = 10 if len(calls) == 1 else pid
                record = {**install.code_identity(), "pid": current, "started": time.time()}
                if version is not None:
                    record["version"] = version
                install.listen_code_path().write_text(json.dumps(record))
                live = (f"{args[2]} = {{\n\targuments = {{\n\t\tstoner\n\t\tlisten\n"
                        f"\t\t--channel\n\t\ttelegram\n\t}}\n\tpid = {current}\n}}")
                return subprocess.CompletedProcess(args, 0, live, "")
            return subprocess.CompletedProcess(args, kick, "", "error" if kick else "")
        return run, calls
    return simulate


@pytest.mark.parametrize("bad", [{"kick": 1}, {"pid": 10}, {"version": "old"}])
def test_source_update_restart_failure(monkeypatch, registered_listen, bad, capsys):
    run, calls = registered_listen(**bad)
    monkeypatch.setattr(lifecycle.distribution, "brew_prefix", lambda: None)
    monkeypatch.setattr(lifecycle.distribution, "brew_command", lambda _: None)
    monkeypatch.setattr(lifecycle, "_git", lambda *a: "change")
    monkeypatch.setattr(lifecycle, "vendored_top", lambda: None)
    monkeypatch.setattr(lifecycle, "fetch_update", lambda c: ("old", None))
    monkeypatch.setattr(lifecycle, "in_home_venv", lambda: True)
    monkeypatch.setattr(lifecycle, "_stoner", lambda: ["fake"])
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: run(args, **kw) if args[0] == "launchctl"
                        else subprocess.CompletedProcess(args, 0, "", ""))
    assert lifecycle.update() != 0
    assert calls[1][1] == "kickstart"
    assert "stoner install-listen --channel telegram" in capsys.readouterr().err


@pytest.mark.parametrize("stale,bad", [(False, False), (True, False), (True, True)])
def test_current_source_restarts_only_stale_listener(monkeypatch, registered_listen, stale, bad):
    run, calls = registered_listen(version="old" if bad else None)
    monkeypatch.setattr(lifecycle.distribution, "brew_prefix", lambda: None)
    monkeypatch.setattr(lifecycle.distribution, "brew_command", lambda _: None)
    monkeypatch.setattr(lifecycle, "_git", lambda *a: "" if a[0] == "log" else "current")
    monkeypatch.setattr(lifecycle, "vendored_top", lambda: None)
    monkeypatch.setattr(lifecycle, "fetch_update", lambda c: ("current", None))
    monkeypatch.setattr(lifecycle, "in_home_venv", lambda: True)
    pid = os.getpid()
    install.listen_code_path().with_name("listen.lock").write_text(str(pid))
    record = {**install.code_identity(), "pid": pid}
    if stale:
        record["version"] = "old"
    install.listen_code_path().write_text(json.dumps(record))
    monkeypatch.setattr(subprocess, "run", run)
    assert lifecycle.update() == int(bad)
    assert sum(c[1] == "kickstart" for c in calls) == int(stale)


def test_update_restarts_registered_listen(tmp_path, monkeypatch, registered_listen):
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
    launchctl, _ = registered_listen()
    calls = []
    monkeypatch.setattr(lifecycle, "_brew_available", lambda _: False)
    monkeypatch.setattr(lifecycle, "SRC", installed)
    monkeypatch.setattr(lifecycle, "in_home_venv", lambda: True)
    monkeypatch.setattr(lifecycle, "_stoner", lambda: ["true"])
    real_run = subprocess.run

    def fake_run(args, **kw):
        calls.append(args)
        return launchctl(args, **kw) if args[0] == "launchctl" else real_run(args, **kw)
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert lifecycle.update() == 0
    kick = [c for c in calls if c[:3] == ["launchctl", "kickstart", "-k"]]
    assert len(kick) == 1 and kick[0][3].endswith("/dev.stoner.listen")
    # 새 코드로 스키마를 맞추는 일이 hook·MCP 재확인보다 먼저, 옛 코드 프로세스 목록은 listen 재시작 뒤 마지막에
    py = [i for i, c in enumerate(calls) if c[0] == sys.executable]
    assert "own_schema=True" in calls[py[0]][2] and calls.index(["true", "install-scanner", "--no-rust-install"]) > py[0]
    assert "stale.report" in calls[-2][2] and calls.index(kick[0]) < len(calls) - 2
    assert calls[-1] == ["true", "doctor", "--compact"]


def test_listen_restart_needs_registration(capsys):
    assert install.restart_listen() is False
    assert "install-listen" in capsys.readouterr().out


def test_update_without_upstream(tmp_path, monkeypatch):
    src = repo(tmp_path / "src")
    monkeypatch.setattr(lifecycle, "_brew_available", lambda _: False)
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
    monkeypatch.setattr(lifecycle, "_brew_available", lambda _: False)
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
    assert "brew upgrade bitg4after/tap/stoner" in capsys.readouterr().out
    with store.connect() as conn:
        store.set_setting(conn, "update_behind", "1")  # Homebrew 도 릴리스 태그로 확인해 알림 (stoner update 가 brew 로 받음)
        store.set_setting(conn, "update_version", "99.0.0")
        assert updates.notice(conn).endswith("→ 99.0.0 · stoner update")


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


@pytest.fixture
def fake_homebrew(tmp_path, monkeypatch, listen_clock):
    from stoner import distribution, guard_exception, store

    home = Path.home()
    config_dir = home / ".codex"
    config_dir.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(config_dir))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    monkeypatch.setenv("STONER_HOME", str(tmp_path / "custom-home"))
    monkeypatch.setenv("STONER_LANG", "en")
    for name in guard_exception.agent_markers():
        monkeypatch.delenv(name)
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, "isatty", lambda: True)
    monkeypatch.setattr(guard_exception.secrets, "randbelow", lambda _: 42)
    monkeypatch.setattr("builtins.input", lambda _: "0042")
    monkeypatch.setattr(lifecycle, "_ask", lambda *args: True)
    monkeypatch.setattr(lifecycle, "_git", lambda *args: ".git" if args == ("rev-parse", "--git-dir") else pytest.fail(args))

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ['PATH']}")
    brew_root = tmp_path / "brew"
    prefix = brew_root / "opt/stoner"
    public = brew_root / "bin/stoner"
    public_share = brew_root / "share/stoner"
    linked = brew_root / "var/homebrew/linked/stoner"
    public.parent.mkdir(parents=True)
    public_share.parent.mkdir()
    linked.parent.mkdir(parents=True)
    monkeypatch.setenv("PATH", f"{public.parent}{os.pathsep}{os.environ['PATH']}")
    keg = brew_root / "Cellar/stoner/0.2.2"
    next_keg = keg.with_name("0.2.3")
    (keg / "bin").mkdir(parents=True)
    prefix.parent.mkdir(parents=True)
    prefix.symlink_to(keg)
    exe = prefix / "bin/stoner"
    libexec = prefix / "libexec"
    (libexec / "bin").mkdir(parents=True)
    (libexec / ".stoner-homebrew").write_text(f"{prefix}\n")
    skill = prefix / "share/stoner/skills/stoner"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: stoner\n---\n")
    old_skill = tmp_path / "checkout/skills/stoner"
    old_skill.mkdir(parents=True)
    (old_skill / "SKILL.md").write_text("---\nname: stoner\n---\n")
    link = lifecycle.link_path()
    old = lifecycle.venv_dir() / "bin/stoner"
    old.parent.mkdir(parents=True)
    link.parent.mkdir(parents=True)
    link.symlink_to(old)

    def script(path, body):
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)

    calls = tmp_path / "brew.log"
    tap = tmp_path / "tap"
    (tap / "Formula").mkdir(parents=True)
    (tap / "Formula/stoner.rb").touch()
    script(public.parent / "brew", f"""
set -e
printf '%s\\n' "$*" >> {shlex.quote(str(calls))}
link_keg() {{
  ln -shf "$1" {shlex.quote(str(prefix))}
  ln -shf "$1/bin/stoner" {shlex.quote(str(public))}
  ln -shf "$1/share/stoner" {shlex.quote(str(public_share))}
  ln -shf "$1" {shlex.quote(str(linked))}
}}
case "$1" in
  --repository) echo {shlex.quote(str(tap))} ;;
  upgrade)
    if [ -d {shlex.quote(str(next_keg))} ]; then
      link_keg {shlex.quote(str(next_keg))}
    fi ;;
  install)
    link_keg {shlex.quote(str(keg))}
    exit "${{TEST_BREW_INSTALL_STATUS:-0}}" ;;
  --prefix)
    if [ "$#" = 1 ]; then
      echo {shlex.quote(str(brew_root))}
    else
      echo {shlex.quote(str(prefix))}
    fi ;;
  outdated) echo 'stoner (0.2.2) < 0.2.3'; exit 1 ;;
  *) exit 3 ;;
esac
""")
    script(fake_bin / "brew", "exit 99")
    script(fake_bin / "launchctl", f"""
printf '%s\\n' "$*" >> {shlex.quote(str(calls))}
if [ "$1" = print ] && [ "${{TEST_UNLOADED_LABEL:-}}" = "${{2##*/}}" ]; then
  exit 1
fi
if [ "$1" = bootstrap ] && grep -q '/brew/opt/' "$3" && [ "${{TEST_BOOTSTRAP_FAILURE:-}}" = "${{3##*/}}" ] &&
   [ "${{TEST_PREVIOUS_KEG:-}}" != "$(readlink {shlex.quote(str(prefix))})" ]; then
  exit 9
fi
""")
    real_run = subprocess.run
    bootstrap_log = []
    launchctl_commands = []
    listener = 10
    identity = {"version": "new", "module": str(libexec / "stoner")}

    def fake_run(argv, *args, **kwargs):
        nonlocal listener
        if argv[:3] == [str(libexec / "bin/python"), "-I", "-c"] and "code_identity" in argv[3]:
            return subprocess.CompletedProcess(argv, 0, json.dumps(identity), "")
        if argv == [str(exe), "doctor", "--compact"]:
            with calls.open("a") as log:
                log.write("doctor --compact\n")
        if argv[0] not in ("launchctl", "/bin/launchctl"):
            return real_run(argv, *args, **kwargs)
        launchctl_commands.append(argv[0])
        result = real_run([str(fake_bin / "launchctl"), *argv[1:]], *args, **kwargs)
        if argv[2].endswith("/" + install.LISTEN_LABEL):
            if argv[1] == "bootout":
                listener = None
            elif argv[1] == "print" and kwargs.get("text"):
                if listener is None or result.returncode:
                    return subprocess.CompletedProcess(argv, 113, "", "Could not find service")
                record = {**identity, "pid": listener, "started": install.time.time()}
                if os.environ.get("TEST_STALE_LISTEN"):
                    record["version"] = "old"
                install.listen_code_path().write_text(json.dumps(record))
                live = (f"{argv[2]} = {{\n\targuments = {{\n\t\t{exe}\n\t\tlisten\n"
                        f"\t\t--channel\n\t\ttelegram\n\t}}\n\tpid = {listener}\n}}")
                return subprocess.CompletedProcess(argv, 0, live, "")
        if argv[1] == "kickstart":
            listener += 1
        if argv[1] == "bootstrap" and result.returncode == 0:
            if Path(argv[3]).stem == install.LISTEN_LABEL:
                listener = 12
                if os.environ.get("TEST_UNLOADED_LABEL") == install.LISTEN_LABEL:
                    monkeypatch.delenv("TEST_UNLOADED_LABEL")
            plist = plistlib.loads(Path(argv[3]).read_bytes())
            target = Path(plist.get("Program") or plist["ProgramArguments"][0])
            bootstrap_log.append((Path(argv[3]), target.resolve()))
        return result

    monkeypatch.setattr(lifecycle.subprocess, "run", fake_run)
    script(fake_bin / "security", "exit 1")
    # Claude reads and writes a user MCP registration under the isolated home.
    claude_config = home / ".claude.json"
    claude_config.write_text(json.dumps({"mcpServers": {"stoner": {"command": str(old), "args": ["mcp"]}}}))
    claude = fake_bin / "claude"
    claude.write_text(f"""#!{sys.executable}
import json
import os
import sys
from pathlib import Path
p = Path.home() / ".claude.json"
state = json.loads(p.read_text())
servers = state["mcpServers"]
if sys.argv[2] == "get":
    if "stoner" not in servers:
        sys.exit(1)
    print('Command:', servers["stoner"]["command"])
    print('Args:', ' '.join(servers["stoner"]["args"]))
elif sys.argv[2] == "remove":
    servers.pop("stoner")
elif sys.argv[2] == "add":
    if os.environ.get("TEST_CLAUDE_ADD_FAILURE"):
        sys.exit(1)
    at = sys.argv.index("--") + 1
    servers["stoner"] = dict(command=sys.argv[at], args=sys.argv[at + 1:])
p.write_text(json.dumps(state))
""")
    claude.chmod(0o755)
    script(libexec / "bin/python", f'exec {shlex.quote(sys.executable)} "$@"')
    exe.write_text(f"""#!{sys.executable}
import sys
sys.prefix = {str(libexec)!r}
if sys.argv[1:] == ["test-db-path"]:
    from stoner import store
    print(store.db_path())
    raise SystemExit
from stoner.entry import main
main()
""")
    exe.chmod(0o755)

    claude_dir = home / ".claude"
    claude_dir.mkdir()
    claude_settings = claude_dir / "settings.json"
    claude_settings.write_text('{"unrelated": true}')
    codex_settings = config_dir / "config.toml"
    codex_settings.write_text(f'model = "keep"\n[mcp_servers.stoner]\ncommand = {json.dumps(str(old))}\nargs = ["mcp"]\n')
    skill_targets = [claude_dir / "skills/stoner", config_dir / "skills/stoner"]
    for target in skill_targets:
        target.parent.mkdir()
        target.symlink_to(old_skill)
    monkeypatch.setattr(install, "SKILL_TARGETS", skill_targets)
    monkeypatch.setattr(hooks_install, "TARGETS", {
        "claude": (claude_settings, *hooks_install.TARGETS["claude"][1:]),
        "codex": (config_dir / "hooks.json", *hooks_install.TARGETS["codex"][1:]),
    })
    with store.connect() as conn:
        store.set_setting(conn, "root", str(home))
        store.set_setting(conn, "test_migration_marker", "keep")

    launch_dir = home / "Library/LaunchAgents"
    launch_dir.mkdir(parents=True)
    monkeypatch.setattr(install, "LAUNCH_AGENTS", launch_dir)
    plists = []
    for label, args in (
        (install.LABEL, ["sync", "--quiet"]),
        (install.LISTEN_LABEL, ["listen", "--channel", "telegram"]),
        (install.WATCHDOG_LABEL, ["watchdog", "--channel", "slack"]),
        (install.REMINDERS_LABEL, ["reminders-sync"]),
        ("dev.stoner.report.daily", ["report", "daily"]),
        ("dev.stoner.report.weekly", ["report", "weekly"]),
    ):
        path = launch_dir / f"{label}.plist"
        path.write_bytes(plistlib.dumps({
            "Label": label, "Program": str(old), "ProgramArguments": [str(old), *args],
            "EnvironmentVariables": {"HOME": str(home), "CUSTOM": "keep"}, "StartInterval": 123,
        }))
        plists.append(path)
    return exe, link, calls, plists, [claude_config, claude_settings, codex_settings], skill_targets, distribution, bootstrap_log, launchctl_commands


@pytest.mark.skipif(sys.platform != "darwin", reason="exercises launchd re-registration")
@pytest.mark.parametrize("failure", [None, "install", "incompatible", "mcp", "launchd"])
def test_checkout_brew_migration(capfd, fake_homebrew, monkeypatch, failure):
    from stoner import store
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, "isatty", lambda: True)
    exe, link, calls, plists, configs, skills, distribution, _, launchctl_commands = fake_homebrew
    opt = exe.parents[1]
    public = opt.parents[1] / "bin/stoner"
    marker = distribution.brew_paths_file()
    before = {path: path.read_bytes() for path in plists + configs}
    before_skills = [path.readlink() for path in skills]
    db, home = store.db_path(), store.stoner_home()
    if failure == "install":
        opt.unlink()
        monkeypatch.setenv("TEST_BREW_INSTALL_STATUS", "9")
    if failure == "incompatible":
        python = opt / "libexec/bin/python"
        python.write_text("#!/bin/sh\nexit 1\n")
        marker.parent.mkdir(exist_ok=True)
        marker.write_text(json.dumps({"STONER_DB": str(db)}))
    marker_before = marker.read_bytes() if marker.exists() else None
    if failure == "mcp":
        monkeypatch.setenv("TEST_CLAUDE_ADD_FAILURE", "1")
    if failure == "launchd":
        monkeypatch.setenv("TEST_BOOTSTRAP_FAILURE", plists[1].name)
    if failure is None:
        monkeypatch.setenv("TEST_UNLOADED_LABEL", plists[2].stem)
        monkeypatch.chdir(db.parent)
        monkeypatch.setenv("STONER_DB", db.name)
    assert lifecycle.update() == int(bool(failure))
    log = calls.read_text()
    assert "install bitg4after/tap/stoner" in log
    if failure:
        assert link.is_symlink()
        assert all(path.read_bytes() == content for path, content in before.items())
        assert [path.readlink() for path in skills] == before_skills
        if failure in ("install", "incompatible"):
            assert not public.is_symlink()
            assert opt.is_symlink() == (failure == "incompatible")
            assert (marker.read_bytes() if marker.exists() else None) == marker_before
        else:
            assert shutil.which("stoner") == str(public)
            env = {key: value for key, value in os.environ.items() if key not in ("STONER_HOME", "STONER_DB")}
            assert subprocess.check_output(["stoner", "test-db-path"], text=True, env=env).strip() == str(db.resolve())
        if failure == "launchd":
            assert log.count(f"bootstrap gui/{os.getuid()} {plists[0]}") == 2
            assert log.count(f"bootstrap gui/{os.getuid()} {plists[1]}") == 2
        return
    output = capfd.readouterr().out
    assert "Switched to Homebrew" in output and "required items" in output
    assert not link.is_symlink()
    assert (db.parent / "backups").is_dir()
    assert all(str(exe) in path.read_text() for path in configs)
    assert all(path.readlink() == exe.parents[1] / "share/stoner/skills/stoner" for path in skills)
    for path in plists:
        old = plistlib.loads(before[path])
        new = plistlib.loads(path.read_bytes())
        assert new["Program"] == new["ProgramArguments"][0] == str(exe)
        assert new["ProgramArguments"][1:] == old["ProgramArguments"][1:]
        assert new["StartInterval"] == old["StartInterval"]
        assert new["EnvironmentVariables"]["CUSTOM"] == "keep"
        assert new["EnvironmentVariables"]["STONER_DB"] == str(db.resolve())
    assert f"bootstrap gui/{os.getuid()} {plists[2]}" not in log
    assert set(launchctl_commands) == {"/bin/launchctl"}
    monkeypatch.setattr(sys, "prefix", str(exe.parents[1] / "libexec"))
    monkeypatch.delenv("STONER_HOME")
    monkeypatch.delenv("STONER_DB")
    assert store.stoner_home() == home.resolve()
    assert store.db_path() == db.resolve()
    with store.connect() as conn:
        assert store.get_setting(conn, "test_migration_marker", "") == "keep"


@pytest.mark.parametrize("interactive", [False, True])
def test_checkout_uses_git_when_migration_is_not_started(fake_homebrew, monkeypatch, interactive):
    _, link, calls, *_ = fake_homebrew
    monkeypatch.setattr(sys.stdin, "isatty", lambda: interactive)
    monkeypatch.setattr(lifecycle, "_ask", lambda *args: False)
    git_calls = {
        ("rev-parse", "--git-dir"): ".git",
        ("rev-parse", "--abbrev-ref", "HEAD"): "main",
        ("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"): "origin/main",
        ("rev-parse", "--show-toplevel"): str(lifecycle.SRC),
        ("rev-parse", "HEAD"): "before",
        ("log", "--oneline", "before..before", "--", "."): "",
    }
    seen = []

    def fetch_update(_conn):
        seen.append("fetch")
        return "before", ""

    monkeypatch.setattr(lifecycle, "_git", lambda *args: git_calls[args])
    monkeypatch.setattr(lifecycle, "fetch_update", fetch_update)
    monkeypatch.setattr(lifecycle, "in_home_venv", lambda: True)

    assert lifecycle.update() == 0
    assert seen == ["fetch"]
    if calls.exists():
        assert calls.read_text().splitlines() == ["--repository bitg4after/tap"]
    assert link.is_symlink()


@pytest.mark.parametrize(("installed", "marker", "tty"), [
    (True, None, False),
    (True, "CODEX_THREAD_ID", True),
    (False, "STONER_LAUNCH_ID", True),
    (False, "CLAUDECODE", True),
])
def test_brew_changes_refused_outside_a_person_terminal(fake_homebrew, monkeypatch, installed, marker, tty):
    """에이전트 세션·터미널 아닌 곳의 update 는 숫자를 묻지 않고 바로 거부 (보호 수준은 그대로)."""
    exe, link, calls, plists, configs, *_ = fake_homebrew
    if installed:
        monkeypatch.setattr(sys, "prefix", str(exe.parents[1] / "libexec"))
    if marker:
        monkeypatch.setenv(marker, "agent")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: tty)
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("asked for a number"))
    before = {path: path.read_bytes() for path in plists + configs}

    assert lifecycle.update() == 1
    if calls.exists():
        assert all(line.startswith("--repository ") for line in calls.read_text().splitlines())
    assert link.is_symlink()
    assert all(path.read_bytes() == content for path, content in before.items())


def test_person_at_terminal_updates_without_number(fake_homebrew, monkeypatch):
    """사람이 자기 터미널에서 친 update 는 그 자체가 승인: 숫자 확인 없이 진행 (2026-12-09 사용자 요청)."""
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("asked for a number"))
    assert lifecycle.update() == 0


@pytest.mark.skipif(sys.platform != "darwin", reason="exercises launchd re-registration")
def test_brew_update_retries_bootstrap_eio_and_keeps_listen_up(fake_homebrew, monkeypatch):
    """2026-12-09: update 중 listen 재등록이 'Bootstrap failed: 5' 로 실패 → 복구도 실패 → listen 이 내려간 채 끝났음.
    EIO 는 잠깐 뒤 다시 해서 넘어가야 함."""
    from stoner import install
    exe, link, calls, plists, *_ = fake_homebrew
    monkeypatch.setattr(sys, "prefix", str(exe.parents[1] / "libexec"))
    monkeypatch.setattr(install, "BOOTSTRAP_RETRY_SEC", 0)
    real_run = lifecycle.subprocess.run
    failed = []

    def flaky(argv, *args, **kwargs):  # 각 plist 의 첫 bootstrap 은 EIO, print 는 '아직 안 올라옴'
        if argv[0] == "/bin/launchctl" and argv[1] == "bootstrap" and argv[3] not in failed:
            failed.append(argv[3])
            return subprocess.CompletedProcess(argv, 5, "", "Bootstrap failed: 5: Input/output error")
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(lifecycle.subprocess, "run", flaky)
    assert lifecycle.update() == 0
    assert failed  # 실제로 EIO 를 겪고도 성공


@pytest.mark.skipif(sys.platform != "darwin", reason="exercises launchd re-registration")
def test_brew_update_keeps_unchanged_launch_agents(fake_homebrew, monkeypatch):
    """plist 를 다시 쓰고 bootstrap 하면 macOS 가 항목마다 '백그라운드 항목이 추가됨' 알림을 띄움.
    내용이 같으면 그대로 두고 상시 실행인 listen 만 kickstart 로 다시 띄움."""
    exe, link, calls, plists, *_ = fake_homebrew
    monkeypatch.setattr(sys, "prefix", str(exe.parents[1] / "libexec"))
    assert lifecycle.update() == 0
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in plists}
    calls.write_text("")

    assert lifecycle.update() == 0
    launchctl = [line for line in calls.read_text().splitlines() if line.split()[0] in ("bootout", "bootstrap", "kickstart")]
    assert launchctl == [f"kickstart -k gui/{os.getuid()}/{plists[1].stem}"]
    assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in plists} == before


@pytest.mark.skipif(sys.platform != "darwin", reason="exercises launchd re-registration")
@pytest.mark.parametrize("unchanged", [False, True])
def test_brew_update_rejects_unverified_listener(fake_homebrew, monkeypatch, unchanged):
    exe, _, calls, *_ = fake_homebrew
    monkeypatch.setattr(sys, "prefix", str(exe.parents[1] / "libexec"))
    if unchanged:
        assert lifecycle.update() == 0
        calls.write_text("")
    monkeypatch.setenv("TEST_STALE_LISTEN", "1")
    assert lifecycle.update() != 0
    assert "doctor --compact" not in calls.read_text()


@pytest.mark.skipif(sys.platform != "darwin", reason="exercises launchd re-registration")
@pytest.mark.parametrize("loaded", [True, False])
@pytest.mark.parametrize("changed", [True, False])
@pytest.mark.parametrize("outcome", ["success", "timeout", "failure"])
def test_brew_listener_rollback(fake_homebrew, monkeypatch, capfd, loaded, changed, outcome):
    exe, _, _, plists, *_ = fake_homebrew
    prefix = exe.parents[1]
    old = prefix.resolve()
    new = old.with_name("0.2.3")
    monkeypatch.setattr(lifecycle, "_brew_registrations", lambda *_: None)
    monkeypatch.setattr(sys, "prefix", str(old / "libexec"))
    monkeypatch.setattr(install, "code_identity", lambda: {"version": "old", "module": str(prefix / "libexec/stoner")})
    brew = str(prefix.parents[1] / "bin/brew")
    if not changed:
        assert lifecycle._brew_update_locked(brew, prefix, False) == 0
    before = plists[1].read_bytes()
    if not loaded:
        monkeypatch.setenv("TEST_UNLOADED_LABEL", install.LISTEN_LABEL)
    shutil.copytree(old, new)
    starts = []
    run = subprocess.run

    def launch(argv, *args, **kwargs):
        if argv[0] == "/bin/launchctl" and argv[-1].endswith((install.LISTEN_LABEL, plists[1].name)):
            if argv[1] in ("kickstart", "bootstrap"):
                starts.append((prefix.resolve(), argv[1]))
                if prefix.resolve() == new and outcome == "failure":
                    raise OSError("start failed")
            if prefix.resolve() == old or outcome == "timeout":
                monkeypatch.setenv("TEST_STALE_LISTEN", "1")
        return run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", launch)
    capfd.readouterr()
    assert lifecycle._brew_update_locked(brew, prefix, False) == int(outcome != "success")
    output = capfd.readouterr()
    assert starts[0] == (new, "kickstart" if loaded and not changed else "bootstrap")
    if outcome == "success":
        assert len(starts) == 1 and "Homebrew update complete" in output.out
    else:
        assert prefix.resolve() == old and plists[1].read_bytes() == before
        assert starts[1:] == [(old, "kickstart" if loaded and not changed else "bootstrap")]
        assert "Homebrew update failed" in output.err and "Verified the previous listener restarted" in output.err
        assert "stoner install-listen" not in output.err
    assert install.time.monotonic() <= 90


@pytest.mark.skipif(sys.platform != "darwin", reason="exercises launchd re-registration")
def test_brew_missing_registration_during_rollback_and_failed_recovery(fake_homebrew, monkeypatch, capfd):
    exe, _, calls, plists, *_ = fake_homebrew
    prefix = exe.parents[1]
    brew = str(prefix.parents[1] / "bin/brew")
    monkeypatch.setattr(lifecycle, "_brew_registrations", lambda *_: None)
    assert lifecycle._brew_update_locked(brew, prefix, False) == 0
    old = prefix.resolve()
    shutil.copytree(old, old.with_name("0.2.3"))
    calls.write_text("")
    capfd.readouterr()
    monkeypatch.setenv("TEST_STALE_LISTEN", "1")
    run = subprocess.run

    def missing_on_rollback(argv, *args, **kwargs):
        if prefix.resolve() == old and argv[:2] == ["/bin/launchctl", "print"] and argv[2].endswith(install.LISTEN_LABEL):
            monkeypatch.setenv("TEST_UNLOADED_LABEL", install.LISTEN_LABEL)
            monkeypatch.setattr(subprocess, "run", run)
        return run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", missing_on_rollback)
    start = install.time.monotonic()
    assert lifecycle._brew_update_locked(brew, prefix, False) == 1
    assert f"bootstrap gui/{os.getuid()} {plists[1]}" in calls.read_text()
    assert "stoner install-listen --channel telegram" in capfd.readouterr().err
    assert install.time.monotonic() - start <= 90


@pytest.mark.skipif(sys.platform != "darwin", reason="exercises launchd re-registration")
@pytest.mark.parametrize("bad", ["missing", "empty", "malformed"])
def test_brew_skips_unreadable_listen_channel(fake_homebrew, monkeypatch, capfd, bad):
    exe, _, calls, plists, *_ = fake_homebrew
    prefix = exe.parents[1]
    monkeypatch.setattr(lifecycle, "_brew_registrations", lambda *_: None)
    data = plistlib.loads(plists[1].read_bytes())
    data["ProgramArguments"] = [str(exe), "listen"] + (["--channel", ""] if bad == "empty" else [])
    before = b"broken" if bad == "malformed" else plistlib.dumps(data)
    plists[1].write_bytes(before)
    assert lifecycle._brew_update_locked(str(prefix.parents[1] / "bin/brew"), prefix, False) == 0
    assert plists[1].read_bytes() == before
    assert install.LISTEN_LABEL not in calls.read_text()
    assert "Skipping listen" in capfd.readouterr().err


@pytest.mark.skipif(sys.platform != "darwin", reason="exercises launchd re-registration")
@pytest.mark.parametrize("chosen", [None, "Adaptive"])
def test_brew_update_gives_old_listen_registration_app_priority(fake_homebrew, monkeypatch, chosen):
    """예전 등록에는 ProcessType 이 없음 → listen 에만 넣고, 직접 고른 값은 바꾸지 않음."""
    exe, link, calls, plists, *_ = fake_homebrew
    monkeypatch.setattr(sys, "prefix", str(exe.parents[1] / "libexec"))
    if chosen:
        plists[1].write_bytes(plistlib.dumps({**plistlib.loads(plists[1].read_bytes()), "ProcessType": chosen}))
    assert lifecycle.update() == 0
    kinds = {path.stem: plistlib.loads(path.read_bytes()).get("ProcessType") for path in plists}
    assert kinds.pop("dev.stoner.listen") == (chosen or "Interactive")
    assert set(kinds.values()) == {None}


@pytest.mark.skipif(sys.platform != "darwin", reason="exercises launchd re-registration")
def test_brew_update_leaves_listen_up_even_if_it_was_down(fake_homebrew, monkeypatch):
    """update 끝에 listen 은 반드시 떠 있어야 함: update 전에 내려가 있던(print 실패) listen 도 끝에서 올림."""
    from stoner import install
    exe, link, calls, plists, *_ = fake_homebrew
    monkeypatch.setattr(sys, "prefix", str(exe.parents[1] / "libexec"))
    monkeypatch.setattr(install, "BOOTSTRAP_RETRY_SEC", 0)
    monkeypatch.setenv("TEST_UNLOADED_LABEL", install.LISTEN_LABEL)

    assert lifecycle.update() == 0
    log = calls.read_text().splitlines()
    assert log.index(f"bootstrap gui/{os.getuid()} {plists[1]}") < log.index("doctor --compact")


@pytest.mark.skipif(sys.platform != "darwin", reason="exercises launchd re-registration")
def test_brew_update_reports_when_listen_cannot_come_back(fake_homebrew, monkeypatch, capfd):
    """끝내 못 올리면 update 실패와 다시 등록하는 명령을 알려 줌."""
    from stoner import install
    for stream in (sys.stdin, sys.stdout, sys.stderr):  # capfd 가 바꾼 스트림도 터미널로
        monkeypatch.setattr(stream, "isatty", lambda: True)
    exe, link, calls, plists, *_ = fake_homebrew
    monkeypatch.setattr(sys, "prefix", str(exe.parents[1] / "libexec"))
    monkeypatch.setattr(install, "BOOTSTRAP_RETRY_SEC", 0)
    monkeypatch.setenv("TEST_UNLOADED_LABEL", install.LISTEN_LABEL)
    real_run = lifecycle.subprocess.run

    def eio_for_listen(argv, *args, **kwargs):
        if argv[0] == "/bin/launchctl" and argv[1] == "bootstrap" and argv[3] == str(plists[1]):
            return subprocess.CompletedProcess(argv, 5, "", "Bootstrap failed: 5: Input/output error")
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(lifecycle.subprocess, "run", eio_for_listen)
    assert lifecycle.update() != 0
    assert "stoner install-listen" in capfd.readouterr().err


@pytest.mark.skipif(sys.platform != "darwin", reason="exercises launchd re-registration")
def test_brew_upgrade_failure_restarts_previous_keg(fake_homebrew, monkeypatch):
    exe, link, calls, plists, configs, _, _, restarts, _ = fake_homebrew
    prefix = exe.parents[1]
    old_keg = prefix.resolve()
    brew_root = prefix.parents[1]
    public = brew_root / "bin/stoner"
    linked = brew_root / "var/homebrew/linked/stoner"
    public_share = brew_root / "share/stoner"
    public.symlink_to(os.path.relpath(old_keg / "bin/stoner", public.parent))
    linked.symlink_to(os.path.relpath(old_keg, linked.parent))
    public_share.symlink_to(os.path.relpath(old_keg / "share/stoner", public_share.parent))
    new_keg = old_keg.with_name("0.2.3")
    shutil.copytree(old_keg, new_keg)
    for path in plists:
        data = plistlib.loads(path.read_bytes())
        data["Program"] = data["ProgramArguments"][0] = str(exe)
        path.write_bytes(plistlib.dumps(data))
    before = {path: path.read_bytes() for path in plists + configs}
    monkeypatch.setattr(sys, "prefix", str(old_keg / "libexec"))
    monkeypatch.setenv("TEST_BOOTSTRAP_FAILURE", plists[1].name)
    monkeypatch.setenv("TEST_PREVIOUS_KEG", str(old_keg))

    assert lifecycle.update() == 1
    assert "upgrade bitg4after/tap/stoner" in calls.read_text()
    assert (plists[0], new_keg / "bin/stoner") in restarts
    assert dict(restarts)[plists[0]] == old_keg / "bin/stoner"
    assert dict(restarts)[plists[1]] == old_keg / "bin/stoner"
    assert prefix.resolve() == old_keg
    assert shutil.which("stoner") == str(public)
    assert public.resolve() == old_keg / "bin/stoner"
    assert linked.resolve() == old_keg
    assert public_share.resolve() == old_keg / "share/stoner"
    assert link.is_symlink()
    assert all(path.read_bytes() == content for path, content in before.items())


def test_brew_upgrade_and_read_only_check(capsys, fake_homebrew, monkeypatch):
    from stoner import updates

    for stream in (sys.stdin, sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, "isatty", lambda: True)
    exe, link, calls, _, configs, *_ = fake_homebrew
    # The failing PATH stub comes first, as it would in the formula smoke test.
    monkeypatch.setenv("PATH", f"{exe.parents[4] / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(sys, "prefix", str(exe.parents[1] / "libexec"))
    monkeypatch.setattr(lifecycle, "_git", lambda *_: pytest.fail("Homebrew must not use Git"))
    assert updates.run_check(quiet=False) == 0
    assert capsys.readouterr().out.strip() == "stoner (0.2.2) < 0.2.3"
    assert calls.read_text().splitlines() == ["outdated bitg4after/tap/stoner"]
    assert lifecycle.update() == 0
    brew_calls = [line for line in calls.read_text().splitlines() if not line.startswith("print ")]  # listen 확인
    assert brew_calls[1] == "upgrade bitg4after/tap/stoner"
    assert all(str(exe) in path.read_text() for path in configs)
    assert link.is_symlink()


@pytest.mark.parametrize("loaded", [True, False])
def test_listen_restart_verifies_new_process(monkeypatch, registered_listen, loaded):
    run, calls = registered_listen(loaded=loaded)
    monkeypatch.setattr(subprocess, "run", run)
    assert install.restart_listen() is True
    assert [c[1] for c in calls] == ["print", "kickstart" if loaded else "bootstrap", "print"]
    if not loaded:
        assert calls[1][3] == str(install.listen_plist_path())


def test_listen_restart_reports_bootstrap_failure(monkeypatch, capsys, registered_listen):
    monkeypatch.setattr(install, "BOOTSTRAP_RETRIES", 0)
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(
        args, 113 if args[1] == "print" else 5, "", "Bootstrap failed: 5: Input/output error"))
    assert install.restart_listen() is False
    assert "install-listen" in capsys.readouterr().err
