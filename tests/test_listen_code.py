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


def test_pythonpath_in_plist_points_to_other_code(env):
    other = "/Users/x/Library/Application Support/Stoner Local Releases/codex-telegram-q6vwgg59/src"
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


def test_listen_records_its_code_on_start(env):
    from stoner import ingress
    install.record_listen_code()
    record = json.loads(install.listen_code_path().read_text())
    assert record["pid"] == os.getpid() and record["module"] == install.code_identity()["module"]
    assert oct(install.listen_code_path().stat().st_mode & 0o777) == "0o600"
    assert hasattr(ingress, "acquire_lock")
