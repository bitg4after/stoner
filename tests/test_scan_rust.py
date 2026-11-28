"""Rust 스캐너(stoner-scan) 연동. 바이너리가 있으면 Python 결과와 Worktree 필드 전체를 비교하고, 없으면 그 테스트만 skip.
폴백 테스트는 가짜 바이너리를 써서 바이너리 유무와 상관없이 돎."""
import dataclasses
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from stoner import git_scan, scanner

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}


def git(*args, cwd):
    subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "protocol.file.allow=always", *args], cwd=cwd,
                   check=True, capture_output=True, env={**os.environ, **GIT_ENV})


def make_origin(base: Path, name: str) -> Path:
    bare = base / "origins" / f"{name}.git"
    work = base / "origins" / f"w-{name}"
    git("init", "-q", "--bare", "--initial-branch=main", str(bare), cwd=base)
    git("clone", "-q", str(bare), str(work), cwd=base)
    (work / "sub").mkdir()
    for f, text in (("a.txt", "a"), ("f1", "1"), ("f2", "2"), ("sub/x", "x")):
        (work / f).write_text(text + "\n")
    (work / ".gitignore").write_text("*.log\ncache/\nemptydir/\nkeep.env\ndata/\n.venv/\nnode_modules/\n")
    git("checkout", "-q", "-b", "main", cwd=work)
    git("add", "-A", cwd=work)
    git("commit", "-qm", "init", cwd=work)
    git("push", "-q", "origin", "main", cwd=work)
    return bare


@pytest.fixture
def fixture_root(tmp_path):
    """git 이 판정을 가르는 경우를 모은 작업 폴더 (네트워크 없음)."""
    origin = make_origin(tmp_path, "A")
    root = tmp_path / "root"
    root.mkdir()
    git("clone", "-q", str(origin), "repoA", cwd=root)
    main = root / "repoA"

    def wt(name, *extra):
        git("worktree", "add", "-q", f"../{name}", *extra, cwd=main)
        return root / name

    landed = wt("A-landed", "-b", "feature/DP-1")  # 로컬 커밋 2개가 origin/main 과 같은 내용
    for f, text in (("f1", "landed"), ("f2", "landed2")):
        (landed / f).write_text(text + "\n")
        git("commit", "-qam", f"c-{f}", cwd=landed)
    origin_work = tmp_path / "origins" / "w-A"
    for f, text in (("f1", "landed"), ("f2", "landed2")):
        (origin_work / f).write_text(text + "\n")
    git("commit", "-qam", "squash", cwd=origin_work)
    git("push", "-q", "origin", "main", cwd=origin_work)
    git("fetch", "-q", "origin", cwd=main)

    unpushed = wt("A-unpushed", "-b", "feature/DP-2", "origin/main")
    (unpushed / "f1").write_text("other\n")
    git("commit", "-qam", "u1", cwd=unpushed)
    (wt("A-dirty", "-b", "feature/DP-3", "origin/main") / "a.txt").write_text("mod\n")
    (wt("A-untracked", "-b", "feature/DP-4", "origin/main") / "newfile").write_text("u\n")

    (main / "keep.env").write_text("secret\n")
    (main / "data").mkdir()
    (main / "data" / "a").write_text("d1\n")
    (main / "data" / "b").write_text("d2\n")
    ign = wt("A-ignored", "-b", "feature/DP-5", "origin/main")  # 복사본·다른 내용·다시 만들 수 있는 것·빈 폴더 섞기
    (ign / "keep.env").write_text("secret\n")
    (ign / "data").mkdir()
    (ign / "data" / "a").write_text("d1\n")
    (ign / "data" / "b").write_text("DIFF\n")
    for d in ("cache", "emptydir/inner", ".venv", "node_modules/x"):
        (ign / d).mkdir(parents=True)
    (ign / "cache" / "c").write_text("c\n")
    (ign / "x.log").write_text("l\n")
    (ign / ".venv" / "v").write_text("v\n")
    (ign / "k.pyc").write_text("")

    wt("A-gone", "-b", "feature/DP-7", "origin/main")
    subprocess.run(["rm", "-rf", str(root / "A-gone")], check=True)  # prunable
    wt("A-detached", "--detach", "origin/main")
    kor = wt("A-kor", "-b", "feature/DP-10", "origin/main")  # 비ASCII 파일명만 바꾼 미푸시 커밋
    (kor / "한글").mkdir()
    (kor / "한글" / "파일.txt").write_text("k\n")
    git("add", "-A", cwd=kor)
    git("commit", "-qm", "kor", cwd=kor)

    sub_origin = make_origin(tmp_path, "subS")
    s_origin = make_origin(tmp_path, "S")
    git("clone", "-q", str(s_origin), "S", cwd=root)
    git("submodule", "-q", "add", str(sub_origin), "vendor", cwd=root / "S")
    git("commit", "-qm", "addsub", cwd=root / "S")
    git("push", "-q", "origin", "main", cwd=root / "S")
    (root / "S" / "vendor" / "n").write_text("n\n")  # submodule 안쪽 미푸시 커밋
    git("add", "n", cwd=root / "S" / "vendor")
    git("commit", "-qm", "in-sub", cwd=root / "S" / "vendor")
    git("worktree", "add", "-q", "../S-wt", "-b", "feature/DP-9", cwd=root / "S")  # submodule 을 받지 않은 worktree

    bundle = root / "bundle"  # .bare + main/ 묶음 (상위 폴더에 .git 은 파일)
    bundle.mkdir()
    git("clone", "-q", "--bare", str(origin), ".bare", cwd=bundle)
    (bundle / ".git").write_text("gitdir: ./.bare\n")
    git("--git-dir=.bare", "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*", cwd=bundle)
    git("--git-dir=.bare", "fetch", "-q", "origin", cwd=bundle)
    git("--git-dir=.bare", "worktree", "add", "-q", "main", "-b", "local-main", "origin/main", cwd=bundle)
    (bundle / "main" / "zzz").write_text("m\n")

    (root / "org" / "team").mkdir(parents=True)
    git("clone", "-q", str(origin), "deep", cwd=root / "org" / "team")
    (root / "l1" / "l2" / "l3").mkdir(parents=True)  # 4단계는 탐색 대상 아님
    git("clone", "-q", str(origin), "toodeep", cwd=root / "l1" / "l2" / "l3")
    return root


def real_binary():
    """STONER_SCAN_BIN > 설치된 최신 스캐너 > 소스 안에서 빌드해 둔 것 (테스트에서만 씀)."""
    path = git_scan.scanner_binary() or str(scanner.SRC / "target/release/stoner-scan")
    if not os.access(path, os.X_OK):
        pytest.skip("Rust 스캐너 없음 (stoner install-scanner 또는 cargo build --release --manifest-path scanner/Cargo.toml)")
    return path


def fake_binary(tmp_path, body: str) -> str:
    path = tmp_path / "fake-scan"
    path.write_text(f"#!{sys.executable}\n{body}\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def as_dicts(wts):
    out = []
    for w in wts:
        d = dataclasses.asdict(w)
        d["kept_ignored"] = sorted(d["kept_ignored"])  # status 출력 순서는 의미 없음
        out.append(d)
    return out


def test_rust_matches_python_on_all_fields(fixture_root, monkeypatch):
    monkeypatch.setenv("STONER_SCAN_BIN", real_binary())
    rust = git_scan.scan(fixture_root)
    monkeypatch.setenv("STONER_SCAN", "python")
    python = git_scan.scan(fixture_root)
    assert len(python) >= 12  # fixture 가 비어 있어서 통과하는 일을 막음
    assert not any("toodeep" in str(w.path) for w in rust)
    by_path = {w["path"]: w for w in as_dicts(rust)}
    assert [w.path for w in rust] == [w.path for w in python]
    for w in as_dicts(python):
        assert by_path[w["path"]] == w, w["path"]


def test_non_ascii_path_is_not_landed_on_both_paths(fixture_root, monkeypatch):
    """한글 파일명만 바꾼 미푸시 커밋은 landed 가 아님 (Python 경로는 -z 로 받아 따옴표 경로 오판을 피함)."""
    monkeypatch.setenv("STONER_SCAN_BIN", real_binary())
    for mode in ("rust", "python"):
        monkeypatch.setenv("STONER_SCAN", mode)
        kor = next(w for w in git_scan.scan(fixture_root) if w.path.name == "A-kor")
        assert kor.unpushed == 1 and kor.unpushed_landed is False, mode


def test_rust_result_is_used_and_typed(tmp_path, fixture_root, monkeypatch):
    row = {"repo": "r", "path": "/x/r", "branch": "main", "head": "abc", "common_dir": "/x/r/.git", "detached": False,
           "prunable": False, "is_main": True, "dirty": True, "unpushed": 2, "kept_ignored": ["k.env"],
           "unpushed_landed": False, "has_submodules": True, "submodules_clean": False, "last_commit_at": 5}
    monkeypatch.setenv("STONER_SCAN_BIN", fake_binary(tmp_path, f"import json; print(json.dumps([{row!r}]))"))
    [w] = git_scan.scan(fixture_root)
    assert w == git_scan.Worktree(**{**row, "path": Path("/x/r"), "common_dir": Path("/x/r/.git")})
    assert isinstance(w.path, Path) and isinstance(w.common_dir, Path)


@pytest.mark.parametrize("body", [
    "import sys; sys.exit(3)",
    "print('not json')",
    "print('[{\"repo\": \"r\"}]')",  # 필드 누락 = 스캐너·Python 버전 불일치
    "import time; time.sleep(30)",
])
def test_scan_falls_back_to_python_when_scanner_fails(tmp_path, fixture_root, monkeypatch, body):
    monkeypatch.setenv("STONER_SCAN_BIN", fake_binary(tmp_path, body))
    monkeypatch.setattr(git_scan, "SCAN_TIMEOUT", 1)
    got = git_scan.scan(fixture_root)
    monkeypatch.setenv("STONER_SCAN", "python")
    assert as_dicts(got) == as_dicts(git_scan.scan(fixture_root)) and len(got) >= 12


def test_scan_falls_back_when_scanner_path_is_missing(tmp_path, fixture_root, monkeypatch):
    monkeypatch.setenv("STONER_SCAN_BIN", str(tmp_path / "nope"))
    assert len(git_scan.scan(fixture_root)) >= 12


def test_stoner_scan_python_never_runs_scanner(tmp_path, fixture_root, monkeypatch):
    marker = tmp_path / "ran"
    monkeypatch.setenv("STONER_SCAN_BIN", fake_binary(tmp_path, f"open({str(marker)!r}, 'w'); print('[]')"))
    monkeypatch.setenv("STONER_SCAN", "python")
    assert len(git_scan.scan(fixture_root)) >= 12
    assert not marker.exists()


def test_scanner_lookup_order(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.delenv("STONER_SCAN", raising=False)
    monkeypatch.delenv("STONER_SCAN_BIN", raising=False)
    exe = scanner.installed_path()
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    assert git_scan.scanner_binary() is None  # 지문 없음 = 어떤 소스로 빌드했는지 모름
    scanner.stamp_path().write_text("old\n")
    assert git_scan.scanner_binary() is None  # 소스보다 오래됨
    scanner.stamp_path().write_text(scanner.fingerprint() + "\n")
    assert git_scan.scanner_binary() == str(exe)
    monkeypatch.setenv("STONER_SCAN_BIN", "/explicit/stoner-scan")
    assert git_scan.scanner_binary() == "/explicit/stoner-scan"
    monkeypatch.setenv("STONER_SCAN", "python")
    assert git_scan.scanner_binary() is None


def test_doctor_lists_rust_scanner_as_optional(monkeypatch):
    from stoner import setup
    monkeypatch.setattr(setup, "_mcp_installed", lambda: [])
    monkeypatch.setenv("STONER_SCAN_BIN", "/x/stoner-scan")
    found = next(c for c in setup.checks() if "stoner-scan" in c.name)
    assert not found.required and found.ok and found.detail == "/x/stoner-scan"
    monkeypatch.setenv("STONER_SCAN", "python")
    assert not next(c for c in setup.checks() if "stoner-scan" in c.name).ok


@pytest.mark.parametrize("extra", [[], ["--json"]])
def test_stoner_scan_command_prints_without_crash(fixture_root, monkeypatch, capsys, extra):
    # 반복 변수가 번역 함수 t 를 가려 JSON 없는 출력이 UnboundLocalError 로 죽던 회귀
    from stoner import cli
    monkeypatch.setenv("STONER_SCAN", "python")
    monkeypatch.setattr("sys.argv", ["stoner", "scan", "--root", str(fixture_root), "--no-pr", "--no-jira", *extra])
    cli.main()
    out = capsys.readouterr().out
    if extra:
        assert any(r["branch"] == "feature/DP-1" for r in json.loads(out))
    else:
        assert "DP-1" in out
