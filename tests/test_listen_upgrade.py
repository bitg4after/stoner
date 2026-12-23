"""brew upgrade 뒤 listen 이 옛 코드로 계속 돌지 않게 스스로 끝냄 + install-listen 의 bootstrap 재시도 (2026-12-09)."""
import subprocess

import pytest

from stoner import ingress, install


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    old, new = tmp_path / "Cellar/0.2.3/stoner", tmp_path / "Cellar/0.2.4/stoner"
    for f in (old, new):
        f.parent.mkdir(parents=True)
        f.write_text("")
    link = tmp_path / "opt-stoner"
    link.symlink_to(old)
    monkeypatch.setattr(ingress.sys, "argv", [str(link), "listen"])
    monkeypatch.setattr(ingress, "_log", lambda *a: None)
    clock = [1000.0]
    monkeypatch.setattr(ingress.time, "monotonic", lambda: clock[0])
    return link, new, clock


def _relink(link, target):
    link.unlink()
    link.symlink_to(target)


def test_launchd_listen_exits_after_upgrade(launcher, monkeypatch):
    link, new, clock = launcher
    monkeypatch.setenv("XPC_SERVICE_NAME", install.LISTEN_LABEL)
    check = ingress._upgrade_watch()
    check()  # 바뀐 것 없음
    _relink(link, new)
    clock[0] += 1
    check()  # 간격 안: 아직 안 봄
    clock[0] += ingress.UPGRADE_CHECK_SEC
    with pytest.raises(SystemExit) as e:
        check()
    assert e.value.code == 0


def test_upgrade_waits_for_a_running_script(launcher, monkeypatch):
    from stoner import userrun
    link, new, clock = launcher
    monkeypatch.setenv("XPC_SERVICE_NAME", install.LISTEN_LABEL)
    check = ingress._upgrade_watch()
    _relink(link, new)
    clock[0] += ingress.UPGRADE_CHECK_SEC
    logged = []
    monkeypatch.setattr(ingress, "_log", logged.append)
    monkeypatch.setattr(userrun, "busy", lambda: "#abc123")
    for _ in range(3):  # 스크립트가 도는 동안은 그대로, 무엇을 기다리는지는 한 번만 적음
        check()
        clock[0] += ingress.UPGRADE_CHECK_SEC
    assert len(logged) == 1 and "#abc123" in logged[0]
    monkeypatch.setattr(userrun, "busy", lambda: "")
    clock[0] += ingress.UPGRADE_CHECK_SEC
    with pytest.raises(SystemExit):
        check()


def test_listen_remembers_the_python_an_upgrade_leaves(monkeypatch):
    """설치 폴더가 지워진 뒤에도 승인된 스크립트를 띄우려면 listen 이 뜰 때 새 Python 자리를 기억해 둬야 함."""
    from stoner import distribution
    called = []
    monkeypatch.setattr(distribution, "remember_python", lambda: called.append(1))
    monkeypatch.delenv("XPC_SERVICE_NAME", raising=False)
    assert ingress._upgrade_watch() is None and called


def test_missing_link_during_upgrade_is_not_a_change(launcher, monkeypatch):
    link, _, clock = launcher
    monkeypatch.setenv("XPC_SERVICE_NAME", install.LISTEN_LABEL)
    check = ingress._upgrade_watch()
    link.unlink()
    clock[0] += ingress.UPGRADE_CHECK_SEC
    check()


def test_hand_started_listen_is_left_alone(launcher, monkeypatch):
    monkeypatch.delenv("XPC_SERVICE_NAME", raising=False)
    assert ingress._upgrade_watch() is None


def _fake_launchctl(monkeypatch, bootstrap_rcs, loaded=False):
    calls = []
    rcs = iter(bootstrap_rcs)

    def run(argv, **kw):
        calls.append(argv[1])
        if argv[1] == "bootstrap":
            rc = next(rcs)
            return subprocess.CompletedProcess(argv, rc, "", "" if rc == 0 else "Bootstrap failed: 5: Input/output error")
        if argv[1] == "print":
            return subprocess.CompletedProcess(argv, 0 if loaded else 113, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(install.subprocess, "run", run)
    monkeypatch.setattr(install, "BOOTSTRAP_RETRY_SEC", 0)
    return calls


def test_bootstrap_retries_while_bootout_settles(monkeypatch, tmp_path):
    calls = _fake_launchctl(monkeypatch, [5, 5, 0])
    assert install.bootstrap_agent("gui/1", install.LISTEN_LABEL, tmp_path / "x.plist").returncode == 0
    assert calls.count("bootstrap") == 3


def test_bootstrap_error_on_already_loaded_service_is_success(monkeypatch, tmp_path):
    calls = _fake_launchctl(monkeypatch, [5], loaded=True)
    assert install.bootstrap_agent("gui/1", install.LISTEN_LABEL, tmp_path / "x.plist").returncode == 0
    assert calls == ["bootstrap", "print"]


def test_bootstrap_gives_up_with_last_error(monkeypatch, tmp_path):
    _fake_launchctl(monkeypatch, [5] * (install.BOOTSTRAP_RETRIES + 1))
    r = install.bootstrap_agent("gui/1", install.LISTEN_LABEL, tmp_path / "x.plist")
    assert r.returncode == 5 and "Input/output" in r.stderr
