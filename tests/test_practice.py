"""연습용 환경: 진짜 데이터·설정과 섞이지 않고, 지우는 기능도 그 안에서만 동작."""
import shutil

import pytest

from stoner import practice, store


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_HOME", str(tmp_path / "stoner-home"))
    (tmp_path / "stoner-home" / "data").mkdir(parents=True)
    return tmp_path / "stoner-home"


def test_start_run_and_end_stay_inside_practice(home, capsys, tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "git").symlink_to(shutil.which("git"))
    monkeypatch.setenv("PATH", str(bin_dir))
    real_db = store.db_path()
    assert practice.main(["start"]) == 0
    base = practice.home()
    assert base == home / "data" / "practice" and (base / "stoner.db").exists()
    assert (base / "code" / "shop-api-ACME-106").exists()
    capsys.readouterr()
    assert practice.main(["clean", "--apply"]) == 0  # 끝난 일(ACME-106)만 실제로 정리됨
    assert not (base / "code" / "shop-api-ACME-106").exists() and (base / "code" / "shop-api-ACME-101").exists()
    assert practice.main(["memo", "--title", "연습 메모"]) == 0
    assert not real_db.exists() or "연습 메모" not in real_db.read_bytes().decode(errors="ignore")
    assert practice.main(["end"]) == 0 and not base.exists()


@pytest.mark.parametrize("cmd", ["uninstall", "setup", "update", "install-hooks", "import", "doctor"])
def test_commands_touching_real_setup_are_blocked(home, cmd, capsys):
    (practice.home()).mkdir(parents=True)
    (practice.home() / "stoner.db").write_text("")
    assert practice.main([cmd]) == 1 and "쓸 수 없음" in capsys.readouterr().out


def test_needs_start_first(home, capsys):
    assert practice.main(["status"]) == 1 and "practice start" in capsys.readouterr().out
    assert practice.main([]) == 1
