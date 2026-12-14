"""umask 0o177 이 굳어 있던 동안 0600 으로 만든 데이터 폴더를 listen 시작 때 0700 으로 (#273 후속)."""
import os
import stat

from stoner import dirperm, store


def mode(p):
    return stat.S_IMODE(os.lstat(p).st_mode)


def test_repairs_nested_0600_folders_only(tmp_path):
    root = tmp_path / "data"
    (root / "runs" / "abc" / "inner").mkdir(parents=True)
    (root / "reports").mkdir()
    (root / "open").mkdir(mode=0o755)
    (root / "file").write_text("x")
    os.chmod(root / "file", 0o600)
    os.chmod(root / "runs" / "abc" / "inner", 0o600)
    os.chmod(root / "runs" / "abc", 0o600)  # 바깥이 막혀 있어도 먼저 고치고 들어감
    os.chmod(root / "reports", 0o600)
    fixed = dirperm.repair([root])
    assert sorted(fixed) == sorted([root / "runs" / "abc", root / "runs" / "abc" / "inner", root / "reports"])
    assert mode(root / "runs" / "abc") == mode(root / "runs" / "abc" / "inner") == mode(root / "reports") == 0o700
    assert mode(root / "open") == 0o755 and mode(root / "file") == 0o600  # 다른 모양·파일은 그대로
    assert dirperm.repair([root]) == []


def test_does_not_follow_links_out_of_the_data_folder(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    os.chmod(outside, 0o600)
    root = tmp_path / "data"
    root.mkdir()
    (root / "link").symlink_to(outside)
    try:
        assert dirperm.repair([root]) == [] and mode(outside) == 0o600
    finally:
        os.chmod(outside, 0o700)


def test_repair_data_dirs_covers_the_db_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db" / "stoner.sqlite"))
    runs = tmp_path / "db" / "runs" / "x"
    runs.mkdir(parents=True)
    os.chmod(runs, 0o600)
    assert runs in dirperm.repair_data_dirs() and mode(runs) == 0o700
    assert store.db_path().parent == tmp_path / "db"
