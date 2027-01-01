"""herdr 서버 launchd 등록 (install.install_herdr). 실제 launchctl·herdr 는 부르지 않음."""
import plistlib
import subprocess

import pytest

from stoner import install, lifecycle


@pytest.fixture
def launchd(monkeypatch, tmp_path):
    """가짜 launchctl. launchd.pid: 도는 서버 (None 이면 등록 안 됨, 0 이면 등록됐지만 안 돎)."""
    class Launchd:
        pid = None
        bootstrap = 0
        shown = None  # print 가 돌려줄 글 (None 이면 pid 대로)
        calls: list = []

    state = Launchd()
    state.calls = []

    def run(args, **_):
        assert args[0] == "launchctl", args
        state.calls.append(args[1])
        code, out = 0, ""
        if args[1] == "print":
            code = 113 if state.pid is None else 0
            out = f"{args[2]} = {{\n" + (f"\tstate = running\n\tpid = {state.pid}\n" if state.pid else "\tstate = not running\n") + "}\n"
            out = state.shown or out
        elif args[1] == "bootstrap":
            code = state.bootstrap
        return subprocess.CompletedProcess(args, code, out, "nope" if code else "")
    monkeypatch.setattr(install.subprocess, "run", run)
    exe = tmp_path / "bin dir" / "herdr"
    exe.parent.mkdir()
    exe.write_text("")
    monkeypatch.setattr(install.shutil, "which", lambda name, **_: str(exe) if name == "herdr" else None)
    state.exe = str(exe)
    return state


def test_plist_restarts_the_server_without_this_shells_environment(launchd, monkeypatch):
    monkeypatch.setenv("CMUX_SURFACE_ID", "x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")
    path, data = install.herdr_plist()
    assert path.name == "dev.stoner.herdr.plist" and data["ProgramArguments"] == [launchd.exe, "server"]
    assert data["KeepAlive"] is True and data["RunAtLoad"] is True and data["ProcessType"] == "Interactive"
    assert set(data["EnvironmentVariables"]) == {"PATH", "LANG"}
    assert str(install.Path(launchd.exe).parent) in data["EnvironmentVariables"]["PATH"].split(":")


def test_dry_run_and_missing_herdr_change_nothing(launchd, monkeypatch, capsys):
    assert install.install_herdr(dry_run=True, uninstall=False) and "dev.stoner.herdr" in capsys.readouterr().out
    monkeypatch.setattr(install.shutil, "which", lambda name, **_: None)
    assert not install.install_herdr(dry_run=False, uninstall=False)
    assert launchd.calls == [] and not install.herdr_plist_path().exists()


def test_install_registers_and_a_failure_leaves_nothing(launchd):
    launchd.bootstrap = 1
    assert not install.install_herdr(False, False) and not install.herdr_plist_path().exists()
    launchd.bootstrap, launchd.calls[:] = 0, []
    assert install.install_herdr(False, False) and launchd.calls == ["print", "bootstrap"]
    assert plistlib.loads(install.herdr_plist_path().read_bytes())["Label"] == install.HERDR_LABEL


def test_running_server_is_stopped_only_when_forced(launchd, capsys):
    """launchd 항목을 내리면 모든 탭의 에이전트가 함께 꺼짐."""
    install.install_herdr(False, False)
    launchd.pid, launchd.calls[:] = 77, []
    assert install.install_herdr(False, False) and launchd.calls == ["print"]           # 재설치: 도는 서버는 그대로
    assert not install.install_herdr(False, True) and launchd.calls == ["print"] * 2    # 해제: 거절
    assert "--force" in capsys.readouterr().err and install.herdr_plist_path().exists()
    assert install.install_herdr(False, True, force=True) and launchd.calls[-1] == "bootout"
    assert not install.herdr_plist_path().exists()


def test_stoner_update_and_uninstall_do_not_stop_the_server(launchd, tmp_path):
    install.install_herdr(False, False)
    launchd.pid, launchd.calls[:] = 77, []
    lifecycle._rewrite_plists(tmp_path / "old", tmp_path / "new")
    install.uninstall_schedules(dry_run=True)
    assert install.herdr_plist_path().exists()
    install.uninstall_schedules(dry_run=False)
    assert set(launchd.calls) <= {"print"} and not install.herdr_plist_path().exists()


@pytest.mark.parametrize("shown", ["\tstate = running\n\tprocess = 77\n", "\tsomething new\n"])
def test_server_that_may_be_running_is_not_stopped_without_force(launchd, capsys, shown):
    """launchctl print 의 형식은 바뀔 수 있음: pid 를 못 읽으면 안 도는 것으로 보고 --force 없이 내렸음."""
    install.install_herdr(False, False)
    launchd.pid, launchd.shown, launchd.calls[:] = 77, "x = {\n" + shown + "}\n", []
    assert install.install_herdr(False, False) and not install.install_herdr(False, True)
    assert install.herdr_plist_path().exists() and "--force" in capsys.readouterr().err
    install.uninstall_schedules(dry_run=False)
    assert set(launchd.calls) == {"print"}


def test_stoner_uninstall_removes_a_registration_that_runs_nothing(launchd, capsys):
    """파일만 지워서, 로그아웃할 때까지 launchd 가 30초마다 herdr 서버를 켜려 했음."""
    install.install_herdr(False, False)
    launchd.pid, launchd.calls[:] = 0, []
    install.uninstall_schedules(dry_run=True)
    assert "bootout" not in launchd.calls and install.herdr_plist_path().exists()
    install.uninstall_schedules(dry_run=False)
    assert launchd.calls[-1] == "bootout" and not install.herdr_plist_path().exists()
    assert "로그아웃" not in capsys.readouterr().out
