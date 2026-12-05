"""테스트가 실제 사용자 DB 를 열지 못하게 하는 가드.

2026-12 사고: scratchpad 의 probe 테스트가 tests.conftest 를 `import *` 했는데 격리 fixture 가 밑줄 이름이라
들어오지 않아, 테스트가 실제 DB 에서 돌며 설정을 덮어씀. 그래서 (1) conftest 가 import * 로도 격리 fixture 를
내보내고 (2) 테스트 중에 실제 데이터 폴더의 DB 를 열면 store 가 예외로 막음.

실제 홈은 store.real_home() 을 가짜 폴더로 바꿔서 흉내 냄 — 가드가 깨져도 실제 DB 는 건드리지 않게.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from stoner import query, search_index, store

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def fake_real_home(tmp_path, monkeypatch):
    """격리가 빠진 상태 흉내: STONER_DB·STONER_HOME 없음, HOME 은 '실제 홈'(가짜)."""
    home = tmp_path / "real-home"
    home.mkdir()
    monkeypatch.setattr(store, "real_home", lambda: home)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("STONER_DB", raising=False)
    monkeypatch.delenv("STONER_HOME", raising=False)
    return home


def test_connect_refuses_default_db_under_pytest(fake_real_home):
    assert store.db_path() == fake_real_home / ".stoner/data/stoner.db"
    with pytest.raises(store.RealDBInTest):
        store.connect()
    assert not store.db_path().exists()  # 막을 때는 파일도 만들지 않음


def test_connect_refuses_legacy_data_dir(fake_real_home):
    (fake_real_home / ".local/share/stoner").mkdir(parents=True)
    assert store.db_path() == fake_real_home / ".local/share/stoner/stoner.db"
    with pytest.raises(store.RealDBInTest):
        store.connect()


def test_connect_refuses_explicit_stoner_db_inside_real_data(fake_real_home, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(fake_real_home / ".stoner/data/stoner.db"))
    with pytest.raises(store.RealDBInTest):
        store.connect()


def test_connect_refuses_symlink_into_real_data(fake_real_home, tmp_path, monkeypatch):
    real = fake_real_home / ".stoner/data"
    real.mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(real)
    monkeypatch.setenv("STONER_DB", str(link / "stoner.db"))
    with pytest.raises(store.RealDBInTest):
        store.connect()


def test_read_only_opens_are_guarded_too(fake_real_home):
    db = fake_real_home / ".stoner/data/stoner.db"
    db.parent.mkdir(parents=True)
    db.touch()
    with pytest.raises(store.RealDBInTest):
        query._open()
    with pytest.raises(store.RealDBInTest):
        search_index.connect()


def test_isolated_db_still_opens():
    """기본 격리(conftest 의 임시 STONER_DB)는 그대로 열림."""
    conn = store.connect()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION


def test_temp_home_is_not_the_real_home(tmp_path, monkeypatch):
    """테스트가 HOME 을 임시 폴더로 바꾸고 STONER_DB 를 비운 경우(설치 테스트 등)는 실제 홈이 아니므로 허용."""
    monkeypatch.delenv("STONER_DB", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "other-home"))
    monkeypatch.setattr(store, "real_home", lambda: tmp_path / "real-home")
    store.connect().close()


def test_outside_tests_the_default_db_opens(fake_real_home, monkeypatch):
    monkeypatch.setattr(store, "_in_test", lambda: False)
    store.connect().close()
    assert store.db_path().exists()


def test_in_test_detects_pytest_env(monkeypatch):
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "x")
    assert store._in_test()


def test_real_home_ignores_home_env(monkeypatch, tmp_path):
    import pwd
    monkeypatch.setenv("HOME", str(tmp_path))
    assert store.real_home() == Path(pwd.getpwuid(os.getuid()).pw_dir)


def test_star_import_of_conftest_isolates(tmp_path):
    """conftest 밖(scratchpad 등)의 테스트가 `from tests.conftest import *` 만 해도 격리 fixture 가 걸림."""
    probe_dir = tmp_path / "probe"
    probe_dir.mkdir()
    (probe_dir / "test_probe.py").write_text(
        "import os\n"
        "from pathlib import Path\n"
        "from tests.conftest import *  # noqa: F403\n"
        "from stoner import store\n"
        "\n"
        "def test_isolated(tmp_path):\n"
        "    assert os.environ.get('STONER_DB'), 'STONER_DB not isolated'\n"
        "    assert Path(os.environ['STONER_DB']).is_relative_to(tmp_path)\n"
        "    assert Path(os.environ['HOME']).is_relative_to(tmp_path)\n"
        "    assert store.db_path().is_relative_to(tmp_path)\n"
    )
    outer_home = tmp_path / "outer-home"
    outer_home.mkdir()
    env = {k: v for k, v in os.environ.items() if k not in ("STONER_DB", "STONER_HOME", "PYTEST_CURRENT_TEST")}
    env["HOME"] = str(outer_home)
    env["PYTHONPATH"] = os.pathsep.join([str(REPO), str(REPO / "src")])
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", str(probe_dir), str(probe_dir)],
        cwd=probe_dir, env=env, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
