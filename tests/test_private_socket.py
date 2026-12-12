"""listen 의 소켓 스레드들이 동시에 떠도 프로세스 umask 가 그대로여야 함.

예전엔 guard_exception·scope·workapprove 의 serve() 가 각자 os.umask(0o177) → bind → os.umask(old) 를 해서,
두 스레드가 겹치면 두 번째가 0o177 을 old 로 저장했다가 되돌려 umask 가 0o177 로 굳음 → 그 뒤
userrun 의 folder.mkdir(mode=0o700) 이 0o600 폴더를 만들어 run 사본 생성이 [Errno 13] 로 실패 (0.2.7 실측).
"""
import os
import shutil
import socket
import stat
import tempfile
import threading
from pathlib import Path

import pytest

from stoner import guard_exception, private_socket, scope, store, userrun, workapprove


def _umask() -> int:
    cur = os.umask(0o022)
    os.umask(cur)
    return cur


@pytest.fixture
def short_dir(monkeypatch):
    """AF_UNIX 경로는 짧아야 해서 DB(소켓 옆)를 /tmp 아래에 둠."""
    folder = Path(tempfile.mkdtemp(dir="/tmp"))
    monkeypatch.setenv("STONER_DB", str(folder / "db.sqlite"))
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture
def start_umask():
    before = os.umask(0o022)
    try:
        yield 0o022
    finally:
        os.umask(before)


def test_concurrent_serves_leave_umask_alone(monkeypatch, short_dir, start_umask):
    assert store.db_path().parent == short_dir
    servers = [guard_exception, scope, workapprove]
    calls = []
    real_umask = os.umask
    monkeypatch.setattr(os, "umask", lambda m: calls.append(m) or real_umask(m))
    # 세 bind 가 반드시 겹치게: 모두 bind 안에 들어올 때까지 기다림 (예전 코드면 umask 를 바꾼 채로 겹침)
    barrier = threading.Barrier(len(servers), timeout=5)
    real_bind = socket.socket.bind

    def bind(self, addr):
        try:
            barrier.wait()
        except threading.BrokenBarrierError:
            pass
        return real_bind(self, addr)

    monkeypatch.setattr(socket.socket, "bind", bind)
    stop = threading.Event()
    errors = []
    threads = [threading.Thread(target=m.serve, args=(stop, errors.append), daemon=True) for m in servers]
    for t in threads:
        t.start()
    paths = [m.socket_path() for m in servers]
    for _ in range(200):
        if all(p.exists() for p in paths):
            break
        threading.Event().wait(0.01)
    try:
        assert not errors
        for p in paths:
            st = os.lstat(p)
            assert stat.S_ISSOCK(st.st_mode)
            assert stat.S_IMODE(st.st_mode) == 0o600
        assert calls == []  # 프로세스 전체 값은 건드리지 않음
        assert real_umask(start_umask) == start_umask
    finally:
        stop.set()
        for t in threads:
            t.join(timeout=5)
    assert not [x for x in os.listdir(store.db_path().parent) if x.startswith(".s")]  # 임시 폴더를 남기지 않음


def test_bind_is_0600_even_under_a_loose_umask(short_dir, start_umask):
    os.umask(0)
    path = short_dir / "x.sock"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as srv:
        private_socket.bind(srv, path)
        srv.listen(1)
        assert stat.S_IMODE(os.lstat(path).st_mode) == 0o600
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
            c.connect(str(path))  # 옮긴 경로로 접속됨
    assert _umask() == 0
    assert [x for x in os.listdir(short_dir) if x.startswith(".s")] == []


@pytest.mark.parametrize("existing", [False, True])
def test_run_folder_is_0700_under_a_narrow_umask(tmp_path, start_umask, existing):
    folder = tmp_path / "runs"
    if existing:  # 예전 버그로 이미 0600 으로 만들어진 폴더도 고침
        folder.mkdir(mode=0o700)
        os.chmod(folder, 0o600)
    os.umask(0o177)
    fd, path = userrun._new_file(folder, "run.sh")
    os.close(fd)
    assert stat.S_IMODE(os.lstat(folder).st_mode) == 0o700
    assert Path(path).exists() and Path(path).parent == folder
