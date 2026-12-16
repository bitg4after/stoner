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


# stale.scan: stoner update 뒤 옛 코드 프로세스 찾기 — ps + 줄마다 shlex(status 마다 약 0.3초) 대신 stoner-procs stoner

def test_stale_scan_reads_native_output(monkeypatch, tmp_path):
    from stoner import stale
    home = tmp_path / ".stoner"
    monkeypatch.setattr(store, "stoner_home", lambda: home)
    out = ("stoner-procs 1\n"
           f"605\t1\t1794448060\t{home}/venv/bin/python\x1f/x/.local/bin/stoner\x1flisten\x1f--channel\x1ftelegram\n"
           f"31941\t31773\t1794100000\t/old/uv/bin/python\x1f/x/.local/bin/stoner\x1fmcp\n"
           f"42813\t33741\t1794400000\t{home}/venv/bin/stoner-wait\x1fclaude\n"
           "70000\t69999\t1794400000\t/usr/bin/vim\x1fstoner.txt\n")
    calls = _fake_procs(monkeypatch, tmp_path, out)
    procs = {p.pid: p for p in stale.scan()}
    assert calls == [[str(tmp_path / "bin/stoner-procs"), "stoner"]]  # ps 안 띄움
    assert {p: (procs[p].kind, procs[p].old_install, procs[p].ppid, procs[p].start) for p in procs} == {
        605: ("listen", False, 1, 1794448060.0), 31941: ("mcp", True, 31773, 1794100000.0),
        42813: ("wait", False, 33741, 1794400000.0)}
    assert procs[42813].command == f"{home}/venv/bin/stoner-wait claude"  # stale() 가 첫 낱말로 바이너리를 찾음


@pytest.mark.parametrize("output", [None, "", "stoner-procs 2\n", "stoner-procs 1\n5\tx\t1\ta\n"])
def test_stale_scan_bad_native_output_falls_back_to_ps(monkeypatch, tmp_path, output):
    from stoner import proc, stale
    _fake_procs(monkeypatch, tmp_path, output)
    ps = []
    monkeypatch.setattr(proc, "run", lambda args, **kw: ps.append(args) or
                        f"  605     1 Thu Nov 12 01:47:40 2026 /x/python /x/.local/bin/stoner listen\n")
    assert [p.kind for p in stale.scan()] == ["listen"]
    assert ps[0][:2] == ["ps", "-axo"]


@darwin
def test_stoner_procs_stoner_matches_ps_scan(native_dir, monkeypatch, tmp_path):
    """실제 프로세스: stoner-procs 로 찾은 stoner 프로세스가 ps 판정과 pid·부모·시작 시각·종류·옛 설치·첫 낱말까지 같음."""
    import time
    from stoner import stale
    if not (native_dir / "stoner-procs").exists():
        pytest.skip("stoner-procs 없음")
    monkeypatch.setattr(agents, "_native_procs", REAL_NATIVE_PROCS)
    monkeypatch.setattr(scanner, "bin_dir", lambda: native_dir)
    # argv[0] 이 …/stoner-wait 인 실제 프로세스
    child = subprocess.Popen(["/bin/bash", "-c", f"exec -a {tmp_path}/stoner-wait /bin/sleep 30"])
    try:
        time.sleep(0.3)
        key = lambda p: (p.ppid, p.start, p.kind, p.old_install, p.command.split()[0])  # noqa: E731
        native = {p.pid: key(p) for p in stale.scan()}
        ps = subprocess.run(["ps", "-axo", "pid=,ppid=,lstart=,command="], capture_output=True, text=True,
                            env={**os.environ, "TZ": "UTC", "LC_ALL": "C"}).stdout
        by_ps = {p.pid: key(p) for p in stale.scan(ps)}
        assert native[child.pid][2] == "wait"
        both = set(native) & set(by_ps)  # 두 조회 사이에 뜨고 진 프로세스는 빼고 비교
        assert child.pid in both
        assert {p: native[p] for p in both} == {p: by_ps[p] for p in both}
    finally:
        child.kill()
        child.wait()
