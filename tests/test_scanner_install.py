import dataclasses
import os
import re
import sys

import pytest

from stoner import scanner, store


@pytest.fixture
def env(tmp_path, monkeypatch):
    """가짜 HOME·Rust 소스 두 개(스캐너·hook·MCP)·cargo. cargo 는 부를 때마다 calls 에 한 줄 남기고 실행 파일을 만듦."""
    home, bin_dir = tmp_path / "home", tmp_path / "bin"
    srcs = {"scan": tmp_path / "scanner", "native": tmp_path / "native"}
    for d in (home, bin_dir, *(s / "src" for s in srcs.values())):
        d.mkdir(parents=True)
    for src in srcs.values():
        (src / "Cargo.toml").write_text("[package]\nname='x'\n")
        (src / "Cargo.lock").write_text("lock\n")
        (src / "src" / "main.rs").write_text("fn main() {}\n")
    shared = tmp_path / "strings.json"
    shared.write_text("{}\n")
    calls = tmp_path / "calls"
    cargo = bin_dir / "cargo"
    cargo.write_text(f"""#!{sys.executable}
import os, pathlib, sys
manifest = sys.argv[sys.argv.index("--manifest-path") + 1]
open({str(calls)!r}, "a").write(" ".join(sys.argv[1:]) + " schema=" + os.environ.get("STONER_SCHEMA_VERSION", "-") + "\\n")
if os.environ.get("FAIL_BUILD") and os.environ["FAIL_BUILD"] in manifest:
    sys.stderr.write("error: boom\\n"); sys.exit(101)
for name in ("stoner-scan", "stoner-hook", "stoner-wait", "stoner-mcp", "stoner-procs", "stoner-decide"):
    out = pathlib.Path(os.environ["CARGO_TARGET_DIR"]) / "release" / name
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("#!/bin/sh\\necho '[]'\\n"); out.chmod(0o755)
""")
    cargo.chmod(0o755)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "venv"))  # stoner 설치 환경
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setattr(scanner, "SCANNER", dataclasses.replace(scanner.SCANNER, src=srcs["scan"]))
    monkeypatch.setattr(scanner, "NATIVE", dataclasses.replace(scanner.NATIVE, src=srcs["native"], extra=(shared,)))
    monkeypatch.setattr(scanner, "_has_cc", lambda: True)
    return srcs, calls, shared


def builds(calls, which=""):
    lines = calls.read_text().splitlines() if calls.exists() else []
    return sum(1 for line in lines if line.startswith("build ") and which in line)


def test_install_builds_copies_and_stamps(env, tmp_path, capsys):
    srcs, calls, _ = env
    assert scanner.install(ask_rust=False)
    assert re.search(r"설치 \(\d+초\): ", capsys.readouterr().out)  # 빌드에 걸린 시간
    exe = scanner.installed_path()
    assert exe == tmp_path / "venv/bin/stoner-scan"
    for name in ("stoner-hook", "stoner-wait", "stoner-mcp", "stoner-procs", "stoner-decide"):
        assert os.access(tmp_path / "venv/bin" / name, os.X_OK)
    assert not any((s / "target").exists() for s in srcs.values())  # 빌드 결과를 소스 폴더에 남기지 않음
    assert os.access(exe, os.X_OK) and scanner.current() and scanner.native_ready()
    assert "--release --locked" in calls.read_text()
    # 스키마 버전은 hook·MCP 빌드에만 넣음 (DB 스키마가 다르면 Python 에 넘기려고)
    assert f"schema={store.SCHEMA_VERSION}" in [l for l in calls.read_text().splitlines() if "native" in l][0]
    assert "schema=-" in [l for l in calls.read_text().splitlines() if "scanner" in l][0]
    assert scanner.install(ask_rust=False) and builds(calls) == 2  # 소스가 그대로면 다시 빌드 안 함


def test_source_change_makes_it_stale_and_rebuilds(env):
    srcs, calls, _ = env
    scanner.install(ask_rust=False)
    (srcs["scan"] / "src" / "main.rs").write_text("fn main() { println!(); }\n")
    assert not scanner.current() and scanner.native_ready()
    assert scanner.install(ask_rust=False) and scanner.current() and builds(calls, "scanner") == 2
    assert builds(calls, "native") == 1  # 바뀐 쪽만 다시 빌드


def test_native_fingerprint_covers_shared_text_and_schema(env, monkeypatch):
    """바이너리에 넣는 문구 JSON·스키마 버전이 바뀌어도 hook·MCP 를 다시 빌드해야 함."""
    srcs, calls, shared = env
    scanner.install(ask_rust=False)
    shared.write_text('{"x": {"ko": "y"}}\n')
    assert not scanner.native_ready()
    scanner.install(ask_rust=False)
    assert scanner.native_ready()
    monkeypatch.setattr(store, "SCHEMA_VERSION", store.SCHEMA_VERSION + 1)
    assert not scanner.native_ready() and scanner.current()


def test_no_cargo_falls_back_without_asking(env, monkeypatch, capsys):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(scanner, "_ask", lambda q: pytest.fail("물으면 안 됨"))
    assert not scanner.install(ask_rust=False)
    assert not scanner.installed_path().exists() and "rustup.rs" in capsys.readouterr().out


def test_declined_rust_install_does_not_run_rustup(env, monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(scanner, "_ask", lambda q: False)
    monkeypatch.setattr(scanner, "_install_rust", lambda: pytest.fail("설치하면 안 됨"))
    assert not scanner.install(ask_rust=True)


def test_build_failure_keeps_previous_scanner_but_drops_stale_native(env, monkeypatch, capsys):
    """스캐너는 실행할 때 지문을 확인해서 옛 파일을 둬도 됨. hook·MCP 는 에이전트 설정이 파일 유무만 보므로
    다시 빌드 못 한 옛 바이너리를 지워 Python 으로 동작하게 함."""
    srcs, calls, _ = env
    scanner.install(ask_rust=False)
    before = scanner.installed_path().read_text()
    for s in srcs.values():
        (s / "src" / "main.rs").write_text("changed\n")
    monkeypatch.setenv("FAIL_BUILD", str(srcs["scan"].parent))
    assert not scanner.install(ask_rust=False)
    assert scanner.installed_path().read_text() == before and not scanner.current()
    hook = scanner.installed_path(scanner.NATIVE, "stoner-hook")
    assert not hook.exists() and not scanner.stamp_path(scanner.NATIVE).exists()
    out = capsys.readouterr().out
    assert "boom" in out and "Python" in out


def test_dry_run_writes_nothing(env):
    srcs, calls, _ = env
    assert not scanner.install(ask_rust=False, dry_run=True)
    assert not scanner.installed_path().exists() and builds(calls) == 0


def test_uninstall_removes_binaries_and_stamps(env):
    scanner.install(ask_rust=False)
    assert scanner.uninstall(dry_run=True) and scanner.installed_path().exists()
    assert len(scanner.uninstall(dry_run=False)) == 8  # 바이너리 6개 + 지문 2개
    assert not scanner.installed_path().exists() and not scanner.stamp_path().exists()
    assert not scanner.native_ready()
