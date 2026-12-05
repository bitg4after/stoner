"""doctor: launchd 로 도는 listen 이 설치본과 다른 코드로 돌면 경고 (install.listen_code_problems).

근거: 2026-12-06 동작 테스트에서 listen plist 에 손으로 넣은 PYTHONPATH(실험 release 폴더)와 지금 cli 에 없는 인자가 있어,
hook·CLI 는 최신 코드인데 listen 만 12-02 코드로 돌았음. doctor 는 plist 가 있다는 것만 보고 ✓ 를 냈음."""
import json
import os
import plistlib

import pytest

from stoner import distribution, install, setup, store

EXE = "/opt/stoner/bin/stoner"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_LANG", "ko")
    monkeypatch.setattr(install, "LAUNCH_AGENTS", tmp_path / "LaunchAgents")
    monkeypatch.setattr(distribution, "command", lambda: EXE)
    alive = {os.getpid()}
    monkeypatch.setattr(store, "_alive", lambda pid: pid in alive)
    return alive


def _plist(args=None, env_vars=None):
    path = install.listen_plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"Label": install.LISTEN_LABEL, "ProgramArguments": args or [EXE, "listen", "--channel", "telegram"],
            "EnvironmentVariables": {"PATH": "/usr/bin", "HOME": "/Users/x", **(env_vars or {})}}
    path.write_bytes(plistlib.dumps(data))


def _running(pid, **over):
    lock = store.db_path().parent / "listen.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(str(pid))
    record = {"pid": pid, "started": 1.0, **install.code_identity(), **over}
    install.listen_code_path().write_text(json.dumps(record))


def _row():
    return {c.name: c for c in setup.checks()}["listen 상시 실행 (launchd)"]


def test_installed_plist_and_matching_listen_are_ok(env):
    _plist()
    _running(os.getpid())
    assert install.listen_code_problems() == []
    assert _row().ok


def test_pythonpath_in_plist_points_to_other_code(env, tmp_path):
    other = str(tmp_path / "Library/Application Support/Stoner Local Releases/codex-telegram-q6vwgg59/src")
    (tmp_path / other / "stoner").mkdir(parents=True)
    (tmp_path / other / "stoner/__init__.py").write_text("")
    _plist(env_vars={"PYTHONPATH": other})
    problems = install.listen_code_problems()
    assert any(other in p and "PYTHONPATH" in p for p in problems)
    row = _row()
    assert not row.ok and other in row.missing_effect
    assert "stoner install-listen --channel telegram" in row.missing_effect


def test_arguments_the_installed_cli_does_not_write(env):
    _plist(args=["/venv/bin/python", "-m", "stoner", "listen", "--channel", "telegram",
                 "--codex-telegram-user", "1269964504", "--codex-workspace", "/w"])
    problems = " ".join(install.listen_code_problems())
    assert "/venv/bin/python" in problems and "--codex-telegram-user" in problems
    assert not _row().ok


def test_running_listen_from_other_module_path(env):
    _plist()
    _running(os.getpid(), module="/tmp/experiment/src/stoner")
    problems = " ".join(install.listen_code_problems())
    assert "/tmp/experiment/src/stoner" in problems and str(os.getpid()) in problems
    assert not _row().ok


def test_running_listen_with_other_version(env):
    _plist()
    _running(os.getpid(), version="0.0.1-old")
    assert "0.0.1-old" in " ".join(install.listen_code_problems())


def test_running_listen_that_left_no_record(env):
    """이 기능 전 코드로 뜬 listen 은 코드 기록을 남기지 않음 → 어떤 코드인지 모른다고 알림."""
    _plist()
    lock = store.db_path().parent / "listen.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(str(os.getpid()))
    assert str(os.getpid()) in " ".join(install.listen_code_problems())


def test_stale_record_or_dead_listen_is_not_judged(env):
    _plist()
    _running(99999999, module="/tmp/experiment/src/stoner")  # 죽은 pid
    assert install.listen_code_problems() == []


def test_no_plist_or_unreadable_plist_keeps_old_behaviour(env):
    assert install.listen_code_problems() == []
    row = _row()
    assert not row.ok and "stoner install-listen --channel <채널>" in row.missing_effect
    install.listen_plist_path().parent.mkdir(parents=True)
    install.listen_plist_path().write_text("x")
    assert install.listen_code_problems() == [] and _row().ok


# ---------- #176 리뷰 4: 재정의 사실과 다른 코드를 나누고, 실행 명령 전체를 봄 ----------

def test_pythonpath_to_the_installed_package_is_not_other_code(env):
    installed_parent = str(__import__("pathlib").Path(install.code_identity()["module"]).parent)
    _plist(env_vars={"PYTHONPATH": installed_parent})
    assert install.listen_code_problems() == []


def test_pythonpath_without_a_stoner_package_does_not_change_stoner_code(env, tmp_path):
    (tmp_path / "libs").mkdir()
    _plist(env_vars={"PYTHONPATH": str(tmp_path / "libs")})
    assert install.listen_code_problems() == []


def test_pythonpath_with_another_stoner_package_is_other_code(env, tmp_path):
    (tmp_path / "rel/src/stoner").mkdir(parents=True)
    (tmp_path / "rel/src/stoner/__init__.py").write_text("")
    _plist(env_vars={"PYTHONPATH": f"/nowhere:{tmp_path / 'rel/src'}"})
    problems = " ".join(install.listen_code_problems())
    assert "PYTHONPATH" in problems and str(tmp_path / "rel/src") in problems


@pytest.mark.parametrize("args", [
    [EXE, "doctor"],                                          # listen 이 아닌 하위 명령
    [EXE, "listen", "--channel", "telegram", "extra"],        # 불필요한 위치 인자
    [EXE, "listen", "--channel", "nosuch"],                   # 없는 채널
    [EXE, "listen"],                                          # install-listen 이 쓰지 않는 모양
    [EXE, "--channel", "telegram", "listen"],
])
def test_command_line_must_be_what_install_listen_writes(env, args):
    _plist(args=args)
    problems = " ".join(install.listen_code_problems())
    assert "listen plist" in problems and "listen --channel telegram|slack" in problems
    for word in ("doctor", "extra", "nosuch"):  # 모르는 낱말(값)은 보이지 않음 — 자리만
        assert word not in problems


def _plist_with_program(program, args=None):
    _plist(args=args)
    path = install.listen_plist_path()
    data = plistlib.loads(path.read_bytes())
    data["Program"] = program
    path.write_bytes(plistlib.dumps(data))


def test_program_key_is_the_executable(env):
    """#176 2차 리뷰 ②: launchd 는 Program 이 있으면 그것을 실행함 → 인자 배열 첫 값이 맞아도 Program 을 먼저 검사."""
    old = "/Users/x/old-install/bin/stoner"
    _plist_with_program(old)
    problems = " ".join(install.listen_code_problems())
    assert old in problems and "Program" in problems
    assert not _row().ok


def test_program_key_matching_the_install_is_fine_but_args_are_still_checked(env):
    _plist_with_program(EXE)
    assert install.listen_code_problems() == []
    _plist_with_program(EXE, args=["stoner", "doctor"])  # Program 이 있으면 첫 값은 argv[0] — 나머지는 따로 검증
    problems = " ".join(install.listen_code_problems())
    assert "install-listen 이 쓰는 모양과 다름" in problems and "실행 파일" not in problems


def test_warning_shows_option_names_and_positions_not_values(env):
    """#176 2차 리뷰 ③: 수동 설치 plist 의 옵션 값·위치 인자(토큰 등)를 doctor 출력에 내지 않음."""
    secret = "SECRET-MARKER-9f3a"
    _plist(args=[EXE, "listen", "--channel", "telegram", "--codex-telegram-user", secret,
                 f"--token={secret}", secret])
    problems = " ".join(install.listen_code_problems())
    assert secret not in problems
    assert "--codex-telegram-user" in problems and "--token" in problems
    assert "4번째 인자부터" in problems  # 처음 다른 자리 (실행 파일 다음부터 센 번호)


# ---------- #176 리뷰 5: wheel 설치의 버전, 모르면 미확인 ----------

def test_wheel_install_version_comes_from_package_metadata(tmp_path, monkeypatch):
    import importlib.metadata as md
    pkg = tmp_path / "venv/lib/python3.12/site-packages/stoner"
    pkg.mkdir(parents=True)
    monkeypatch.setattr(md, "version", lambda name: "0.1.2" if name == "stoner" else md.PackageNotFoundError(name))
    assert install._version_of(pkg) == "0.1.2"


def test_source_tree_version_comes_from_pyproject(tmp_path, monkeypatch):
    import importlib.metadata as md
    (tmp_path / "repo/src/stoner").mkdir(parents=True)
    (tmp_path / "repo/pyproject.toml").write_text('[project]\nname = "stoner"\nversion = "9.9.9"\n')
    monkeypatch.setattr(md, "version", lambda name: "0.0.1")
    assert install._version_of(tmp_path / "repo/src/stoner") == "9.9.9"


def test_unknown_version_is_reported_not_skipped(env, monkeypatch):
    _plist()
    _running(os.getpid(), version=None)
    assert "버전을 확인할 수 없음" in " ".join(install.listen_code_problems())
    _running(os.getpid())
    monkeypatch.setattr(install, "code_identity", lambda: {"module": json.loads(
        install.listen_code_path().read_text())["module"], "version": None})
    assert "버전을 확인할 수 없음" in " ".join(install.listen_code_problems())


# ---------- #176 리뷰 7: 기록 파일은 새 일반 파일로 만들어 원자적으로 바꿈 ----------

def test_record_does_not_write_through_a_symlink(env, tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    path = install.listen_code_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(victim)
    install.record_listen_code()
    assert victim.read_text() == "keep"
    assert not path.is_symlink() and json.loads(path.read_text())["pid"] == os.getpid()


def test_interrupted_record_keeps_the_last_good_one(env, monkeypatch):
    install.record_listen_code()
    good = install.listen_code_path().read_text()

    def broken(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(install.json, "dump", broken)
    install.record_listen_code()  # 실패해도 예외 없이 (listen 은 계속)
    assert install.listen_code_path().read_text() == good
    assert sorted(p.name for p in install.listen_code_path().parent.iterdir()
                  if p.name.startswith("listen-code")) == ["listen-code.json"]


def test_listen_records_its_code_on_start(env):
    from stoner import ingress
    install.record_listen_code()
    record = json.loads(install.listen_code_path().read_text())
    assert record["pid"] == os.getpid() and record["module"] == install.code_identity()["module"]
    assert oct(install.listen_code_path().stat().st_mode & 0o777) == "0o600"
    assert hasattr(ingress, "acquire_lock")
