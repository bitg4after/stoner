"""Start and address the local dashboard without holding the caller's terminal."""
import fcntl
import hashlib
import http.client
import json
import os
import re
import stat
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path

from stoner import store, top_web

START_TIMEOUT = 5
RECORD_LIMIT = 16 * 1024


@contextmanager
def _state(writable: bool, *, create: bool):
    db = store.db_path().resolve()
    folder = store.data_dir() / "top-web"
    name = hashlib.sha256(os.fsencode(db)).hexdigest() + ("-write" if writable else "-read")
    if create:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(folder / name, os.O_RDWR | os.O_NOFOLLOW | (os.O_CREAT if create else 0), 0o600)
    except FileNotFoundError:
        if create:
            raise
        yield None
        return
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
            raise PermissionError("dashboard state must be private")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    finally:
        os.close(fd)


def _read(fd: int) -> dict | None:
    try:
        state = json.loads(os.pread(fd, RECORD_LIMIT, 0))
        if (isinstance(state, dict) and type(state.get("port")) is int and 0 < state["port"] < 65536
                and isinstance(state.get("token"), str) and re.fullmatch(r"[A-Za-z0-9_-]{43}", state["token"])):
            return state
    except (UnicodeError, ValueError):
        pass
    return None


def _request(state: dict, method: str) -> bool:
    host, port = top_web.LOOPBACK, state["port"]
    try:
        with closing(http.client.HTTPConnection(host, port, timeout=2)) as conn:
            conn.request(method, top_web.INSTANCE, headers={"Origin": f"http://{host}:{port}", "X-Stoner-Token": state["token"]})
            response = conn.getresponse()
            return response.status == 204 and response.getheader("X-Stoner-Instance") == "1"
    except ConnectionRefusedError:
        return False


def start(root: str | None, interval: int, writable: bool) -> tuple[str, bool]:
    root = root or os.environ.get("STONER_ROOT")
    root = str(Path(root).expanduser().resolve()) if root else None
    with _state(writable, create=True) as fd:
        state = _read(fd)
        if state is None or not _request(state, "GET"):
            os.ftruncate(fd, 0)
            env = {**os.environ, "STONER_DB": str(store.db_path().resolve())}
            child = subprocess.Popen(
                [sys.executable, "-m", "stoner.top_web_daemon", str(fd), str(interval), str(int(writable)), root or ""],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, pass_fds=(fd,), env=env,
            )
            deadline = time.monotonic() + START_TIMEOUT
            try:
                while time.monotonic() < deadline and child.poll() is None:
                    state = _read(fd)
                    if state is not None and _request(state, "GET"):
                        break
                    time.sleep(0.05)
                else:
                    raise OSError("dashboard failed to start")
            except (Exception, KeyboardInterrupt):
                child.terminate()
                child.wait(timeout=START_TIMEOUT)
                os.ftruncate(fd, 0)
                raise
    options_changed = state.get("root") != root or state.get("interval") != interval
    return f"http://{top_web.LOOPBACK}:{state['port']}/#{state['token']}", options_changed


def stop() -> bool:
    stopped = False
    for writable in (False, True):
        with _state(writable, create=False) as fd:
            if fd is None:
                continue
            state = _read(fd)
            if state is not None and _request(state, "POST"):
                stopped = True
            os.ftruncate(fd, 0)
    return stopped


def _serve(fd: int, root: str | None, interval: int, writable: bool) -> None:
    with top_web.Server(root, interval, top_web.startup_language(), writable=writable) as server:
        server.managed = True
        try:
            state = {"port": server.server_port, "token": server.token, "root": root, "interval": interval}
            record = json.dumps(state).encode()
            if len(record) > RECORD_LIMIT or os.pwrite(fd, record, 0) != len(record):
                raise OSError("could not write dashboard state")
        finally:
            os.close(fd)
        while not server.stopping:
            server.handle_request()


if __name__ == "__main__":
    fd, interval, writable, root = sys.argv[1:]
    _serve(int(fd), root or None, int(interval), writable == "1")
