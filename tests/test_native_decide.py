"""stoner-decide (Rust 앞단) 와 Python `stoner hook-decide` 가 같은 입력에 같은 결과를 내는지.

stoner-decide 는 hookdecide.handle 이 결정 없이 끝날 것이 입력만으로 확실한 호출만 직접 끝내고, 나머지는 Python 을
exec 함. 여기서는 두 길의 stdout·종료 코드·남긴 파일(DB·사건 기록)이 모두 같고, 직접 끝낸 경우에는 Python 이 뜨지
않았는지 봄."""
import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SID = "decide-golden"

PRE = {"session_id": SID, "hook_event_name": "PreToolUse"}
BASH = {"tool_name": "Bash", "tool_input": {"command": "git push origin HEAD"}}

# (이름, stdin 바이트, Rust 가 Python 없이 끝내야 하는지 — listen 키·소켓이 없을 때 / 있을 때)
CASES = [
    ("empty stdin", b"", True, True),
    ("not json", b"{", False, False),
    ("whitespace only", b"  \n", False, False),
    ("top-level list", b"[1, 2]", True, True),
    ("bypass Bash", {**PRE, "permission_mode": "bypassPermissions", **BASH}, True, True),
    ("auto Bash", {**PRE, "permission_mode": "auto", **BASH}, True, True),
    ("plan Edit", {**PRE, "permission_mode": "plan", "tool_name": "Edit", "tool_input": {}}, True, True),
    ("numeric mode", {**PRE, "permission_mode": 1, **BASH}, True, True),
    ("default Read", {**PRE, "permission_mode": "default", "tool_name": "Read", "tool_input": {}}, True, True),
    ("list tool name", {**PRE, "permission_mode": "default", "tool_name": ["Bash"]}, True, True),
    ("no tool name", {**PRE, "permission_mode": "default"}, True, True),
    ("other event", {**PRE, "hook_event_name": "PostToolUse", "permission_mode": "default", **BASH}, True, True),
    ("missing session", {"hook_event_name": "PreToolUse", "permission_mode": "default", **BASH}, True, True),
    ("empty session", {**PRE, "session_id": "", "permission_mode": "default", **BASH}, True, True),
    ("numeric session", {**PRE, "session_id": 7, "permission_mode": "default", **BASH}, True, True),
    ("default Bash", {**PRE, "permission_mode": "default", **BASH}, True, False),
    ("mode missing Bash", {**PRE, **BASH}, True, False),
    ("mode null Bash", {**PRE, "permission_mode": None, **BASH}, True, False),
    ("acceptEdits Write", {**PRE, "permission_mode": "acceptEdits", "tool_name": "Write",
                           "tool_input": {"file_path": "/elsewhere/x"}}, True, False),
    ("default WebFetch", {**PRE, "permission_mode": "default", "tool_name": "WebFetch", "tool_input": {}}, True, False),
    ("default mcp", {**PRE, "permission_mode": "default", "tool_name": "mcp__x__y", "tool_input": {}}, True, False),
    ("read-only Bash", {**PRE, "permission_mode": "default", "tool_name": "Bash",
                        "tool_input": {"command": "git status"}}, True, False),
    ("NaN value", b'{"session_id": "decide-golden", "hook_event_name": "PreToolUse", "x": NaN}', False, False),
]


def _bytes(payload):
    return payload if isinstance(payload, bytes) else json.dumps(payload).encode()


def _env(root: Path, python: str) -> dict:
    home = root / "home"
    home.mkdir(parents=True, exist_ok=True)
    return {
        "HOME": str(home),
        "STONER_HOME": str(root / "stoner"),
        "STONER_DB": str(root / "stoner" / "data" / "stoner.db"),
        "STONER_PYTHON": python,
        "STONER_HOOK_DECIDE": "1",
        "STONER_NO_UPDATE_CHECK": "1",
        "PATH": "/usr/bin:/bin",
        "TZ": "UTC",
    }


def _listener(root: Path) -> None:
    """hookdecide.available 이 참이 되는 키·소켓 자리 (소켓은 있는지만 봄)"""
    data = root / "stoner" / "data"
    data.mkdir(parents=True, exist_ok=True)
    key = data / "hook-decide.key"
    key.write_bytes(b"k" * 32)
    key.chmod(0o600)
    (data / "hook-decide.sock").write_text("")


def _files(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*")
                  if p.is_file() and p.name not in ("python-probe", "python-called"))


def _run(command, root: Path, payload: bytes, python: str):
    out = subprocess.run(command, input=payload, env=_env(root, python), cwd=root / "home",
                         capture_output=True, timeout=60)
    return out.returncode, out.stdout, _files(root)


def _probe(root: Path) -> str:
    """Python 이 떴는지 남기는 shim (STONER_PYTHON)"""
    shim = root / "python-probe"
    shim.write_text(f"#!/bin/sh\n: > {shlex.quote(str(root / 'python-called'))}\nexec {shlex.quote(sys.executable)} \"$@\"\n")
    shim.chmod(0o700)
    return str(shim)


@pytest.mark.parametrize("listening", [False, True], ids=["no-listener", "listener"])
@pytest.mark.parametrize("name,payload,native_off,native_on", CASES, ids=[c[0] for c in CASES])
def test_stoner_decide_matches_python(native_dir, tmp_path, listening, name, payload, native_off, native_on):
    exe = native_dir / "stoner-decide"
    if not exe.exists():
        pytest.skip("stoner-decide 없음")
    raw = _bytes(payload)
    results = {}
    for impl in ("python", "rust"):
        root = tmp_path / impl
        (root / "home").mkdir(parents=True)
        if listening:
            _listener(root)
        if impl == "python":
            command = [sys.executable, "-I", "-m", "stoner.entry", "hook-decide", "claude"]
            results[impl] = _run(command, root, raw, sys.executable)
        else:
            results[impl] = _run([str(exe), "claude"], root, raw, _probe(root))
            ran_python = (root / "python-called").exists()
            assert ran_python is not (native_on if listening else native_off), name
    assert results["rust"] == results["python"], name


def test_stoner_decide_needs_marker_and_respects_no_record(native_dir, tmp_path):
    exe = native_dir / "stoner-decide"
    if not exe.exists():
        pytest.skip("stoner-decide 없음")
    (tmp_path / "home").mkdir()
    raw = _bytes({**PRE, "permission_mode": "default", **BASH})
    shim = _probe(tmp_path)
    for extra in ({"STONER_HOOK_DECIDE": "0"}, {"STONER_NO_RECORD": "1"}):
        env = {**_env(tmp_path, shim), **extra}
        out = subprocess.run([str(exe), "claude"], input=raw, env=env, capture_output=True, timeout=30)
        assert (out.returncode, out.stdout) == (0, b"")
        assert not (tmp_path / "python-called").exists()


def test_stoner_decide_bad_arguments_go_to_python(native_dir, tmp_path):
    exe = native_dir / "stoner-decide"
    if not exe.exists():
        pytest.skip("stoner-decide 없음")
    (tmp_path / "home").mkdir()
    env = _env(tmp_path, sys.executable)
    rust = subprocess.run([str(exe), "nobody"], env=env, capture_output=True, timeout=30)
    py = subprocess.run([sys.executable, "-I", "-m", "stoner.entry", "hook-decide", "nobody"], env=env,
                        capture_output=True, timeout=30)
    assert (rust.returncode, rust.stdout) == (py.returncode, py.stdout) and rust.returncode != 0


def test_stoner_decide_hands_signals_to_python(native_dir, tmp_path):
    """Python 으로 넘길 때 exec 이라 같은 pid: Claude 가 hook 을 끊는 신호가 hookdecide 의 정리(finally)에 닿음"""
    exe = native_dir / "stoner-decide"
    if not exe.exists():
        pytest.skip("stoner-decide 없음")
    (tmp_path / "home").mkdir()
    _listener(tmp_path)
    script = tmp_path / "pid-python"
    script.write_text(f"#!/bin/sh\necho $$ > {shlex.quote(str(tmp_path / 'pid'))}\nexit 0\n")
    script.chmod(0o700)
    proc = subprocess.Popen([str(exe), "claude"], stdin=subprocess.PIPE, env=_env(tmp_path, str(script)))
    proc.communicate(_bytes({**PRE, "permission_mode": "default", **BASH}), timeout=30)
    assert int((tmp_path / "pid").read_text()) == proc.pid
