"""listen 관리 흐름의 프로세스 확인을 ps·lsof 없이: Claude 세션 시작 시각은 sysctl, Codex 가 연 rollout 파일은
Rust stoner-procs(libproc). 둘 다 못 쓰면 ps·lsof 로 폴백 (tests/test_liveness.py)."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from stoner import agents, lanes, scanner, store

REAL_NATIVE_PROCS = agents._native_procs  # conftest 가 테스트마다 끄는 것을 여기서 되살림
UUID = "01a1afbc-73e4-7c51-a02b-99df9ddd39f1"
darwin = pytest.mark.skipif(sys.platform != "darwin", reason="macOS 전용 (sysctl·libproc)")


def _ps_starts(pids):
    """sysctl 경로를 끈 원래 ps 판정"""
    real = agents._sysctl_starts
    try:
        agents._sysctl_starts = lambda pids: None
        return agents._start_times(pids)
    finally:
        agents._sysctl_starts = real


@darwin
def test_sysctl_start_times_match_ps():
    gone = subprocess.Popen(["/usr/bin/true"])
    gone.wait()  # 끝나고 회수된 pid (ps 는 범위 밖 pid 가 섞이면 아무것도 안 내서 실제 pid 를 씀)
    child = subprocess.Popen(["/bin/sleep", "5"])
    try:
        pids = [os.getpid(), child.pid, gone.pid]
        assert agents._sysctl_starts(pids) == _ps_starts(pids)
        assert set(agents._start_times(pids)) == {os.getpid(), child.pid}
    finally:
        child.kill()
        child.wait()


@darwin
def test_sysctl_unusable_falls_back_to_ps(monkeypatch):
    from stoner import proc
    monkeypatch.setattr(proc, "_darwin_probe", lambda pid: None)
    assert agents._sysctl_starts([os.getpid()]) is None
    assert os.getpid() in agents._start_times([os.getpid()])  # ps 로


def _fake_procs(monkeypatch, tmp_path, output):
    exe = tmp_path / "bin/stoner-procs"
    exe.parent.mkdir()
    exe.write_text("")
    exe.chmod(0o755)
    monkeypatch.setattr(scanner, "bin_dir", lambda: exe.parent)
    calls = []

    def run(args, timeout=60, env=None, check=True):
        calls.append(args)
        if args[0] == str(exe):
            return output
        if args[:2] == ["ps", "-axo"]:
            return "  300 /x/codex\n"
        if args[0] == "lsof":
            return f"p300\nn{tmp_path}/.codex/sessions/rollout-a-{UUID.replace('01a1', '0ccc')}.jsonl\n"
        raise AssertionError(args)
    monkeypatch.setattr(agents, "run", run)
    monkeypatch.setattr(agents, "_native_procs", REAL_NATIVE_PROCS)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(tmp_path))
    return calls


def test_codex_live_reads_native_output(monkeypatch, tmp_path):
    sessions = tmp_path / ".codex/sessions"
    calls = _fake_procs(monkeypatch, tmp_path, f"stoner-procs 1\n300\t{sessions}/2026/rollout-x-{UUID}.jsonl\n"
                                               f"300\t{sessions}/notes.txt\n400\t/elsewhere/rollout-x-{UUID}.jsonl\n")
    assert agents._codex_live() == {UUID: 300}
    assert calls == [[str(tmp_path / "bin/stoner-procs"), "codex-files", str(sessions)]]  # ps·lsof 안 띄움


def test_codex_live_native_empty_is_authoritative(monkeypatch, tmp_path):
    _fake_procs(monkeypatch, tmp_path, "stoner-procs 1\n")
    assert agents._codex_live() == {}


@pytest.mark.parametrize("output", [None, "", "stoner-procs 2\n", "stoner-procs 1\nbad line\n"])
def test_codex_live_bad_native_output_falls_back(monkeypatch, tmp_path, output):
    calls = _fake_procs(monkeypatch, tmp_path, output)
    assert agents._codex_live() == {UUID.replace("01a1", "0ccc"): 300}
    assert any(c[0] == "lsof" for c in calls)


def test_codex_live_without_binary_uses_ps(monkeypatch, tmp_path):
    calls = _fake_procs(monkeypatch, tmp_path, "stoner-procs 1\n")
    (tmp_path / "bin/stoner-procs").unlink()
    assert agents._codex_live() == {UUID.replace("01a1", "0ccc"): 300}
    assert calls[0][:2] == ["ps", "-axo"]


@darwin
def test_stoner_procs_finds_open_rollout_like_lsof(native_dir, tmp_path):
    """이름이 codex 인 실제 프로세스가 연 파일을 lsof 와 같은 경로로 찾음 (시스템 바이너리 복사본은 서명 때문에 못 띄워 cc 로 만듦)."""
    if not (native_dir / "stoner-procs").exists():
        pytest.skip("stoner-procs 없음")
    if not shutil.which("cc"):
        pytest.skip("cc 없음")
    sessions = tmp_path / "sessions"
    rollout = sessions / "2026" / f"rollout-x-{UUID}.jsonl"
    rollout.parent.mkdir(parents=True)
    rollout.write_text("")
    src = tmp_path / "c.c"
    src.write_text("#include <fcntl.h>\n#include <unistd.h>\n"
                   "int main(int c, char **v) { open(v[1], O_RDONLY); write(1, \"r\", 1); sleep(30); return 0; }\n")
    subprocess.run(["cc", "-o", str(tmp_path / "codex"), str(src)], check=True)
    child = subprocess.Popen([str(tmp_path / "codex"), str(rollout)], stdout=subprocess.PIPE)
    try:
        assert child.stdout.read(1) == b"r"
        real = Path(os.path.realpath(sessions))
        out = subprocess.run([str(native_dir / "stoner-procs"), "codex-files", str(real)],
                             capture_output=True, text=True, check=True).stdout
        lines = out.splitlines()
        assert lines[0] == agents.PROCS_HEADER
        assert f"{child.pid}\t{os.path.realpath(rollout)}" in lines[1:]
        lsof = subprocess.run(["lsof", "-p", str(child.pid), "-Fn"], capture_output=True, text=True).stdout
        assert f"n{os.path.realpath(rollout)}" in lsof.splitlines()
    finally:
        child.kill()
        child.wait()


@pytest.fixture
def conn():
    c = store.connect()
    yield c
    c.close()


def test_ttys_reads_native_output(monkeypatch, tmp_path):
    calls = _fake_procs(monkeypatch, tmp_path, "stoner-procs 1\n7\tttys001\n")
    assert agents.ttys([7, 8]) == {7: "ttys001"}
    assert calls == [[str(tmp_path / "bin/stoner-procs"), "ttys", "7,8"]]
    assert agents.ttys([]) == {}


def test_lane_surface_owner_from_native_ttys(conn, monkeypatch, tmp_path):
    surface = {"id": "s1", "tty": "ttys001"}
    tree = [{"panes": [{"surfaces": [surface]}]}]
    monkeypatch.setattr(agents, "ttys", lambda pids: {7: "ttys001"})
    monkeypatch.setattr(lanes, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("ps 를 띄움")))
    assert lanes.surface_sessions(conn, tree, {"S": 7}) == {"s1": "S"}


def test_lane_surface_owner_falls_back_to_ps(conn, monkeypatch):
    surface = {"id": "s1", "tty": "ttys001"}
    tree = [{"panes": [{"surfaces": [surface]}]}]
    monkeypatch.setattr(agents, "ttys", lambda pids: None)
    monkeypatch.setattr(lanes, "run", lambda *a, **k: "7 ttys001")
    assert lanes.surface_sessions(conn, tree, {"S": 7}) == {"s1": "S"}


@darwin
def test_stoner_procs_ttys_match_ps(native_dir):
    if not (native_dir / "stoner-procs").exists():
        pytest.skip("stoner-procs 없음")
    gone = subprocess.Popen(["/usr/bin/true"])
    gone.wait()
    pids = [os.getpid(), os.getppid(), 1, gone.pid]
    out = subprocess.run([str(native_dir / "stoner-procs"), "ttys", ",".join(map(str, pids))],
                         capture_output=True, text=True, check=True).stdout.splitlines()
    assert out[0] == agents.PROCS_HEADER
    native = dict(line.split("\t") for line in out[1:])
    ps = subprocess.run(["ps", "-o", "pid=,tty=", "-p", ",".join(map(str, pids))], capture_output=True, text=True).stdout
    expected = {p: t for p, t in (line.split() for line in ps.splitlines()) if not t.startswith("?")}
    assert native == expected
