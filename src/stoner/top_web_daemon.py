"""Start and address the local dashboard without holding the caller's terminal."""
import fcntl
import hashlib
import http.client
import importlib
import json
import os
import pkgutil
import re
import socket
import stat
import subprocess
import sys
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path

from stoner import distribution, store, top_web

START_TIMEOUT = 5
RETIRE_WAIT = 3
RECORD_LIMIT = 16 * 1024


def _db_key() -> str:
    return hashlib.sha256(os.fsencode(store.db_path().resolve())).hexdigest()


def _checkout_key() -> str:
    """Code location: a branch worktree and the installed copy each get their own dashboard for the same DB."""
    return hashlib.sha256(os.fsencode(_code())).hexdigest()[:16]


def _code() -> Path:
    return Path(top_web.__file__).resolve().parent


def _replaced(code: object) -> bool:
    """Whether code belongs to another version of the Homebrew install that runs now. A source worktree never does."""
    prefix = distribution.brew_prefix()
    if prefix is None or not isinstance(code, str):
        return False
    current = prefix.resolve()
    return Path(code).is_relative_to(current.parent) and not Path(code).is_relative_to(current)


def _name(writable: bool) -> str:
    return f"{_db_key()}-{_checkout_key()}-{'write' if writable else 'read'}"


@contextmanager
def _state(name: str, *, create: bool):
    folder = store.data_dir() / "top-web"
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


def _request(state: dict, method: str, **headers: str) -> bool:
    host, port = top_web.LOOPBACK, state["port"]
    try:
        with closing(http.client.HTTPConnection(host, port, timeout=2)) as conn:
            conn.request(method, top_web.INSTANCE, headers={"Origin": f"http://{host}:{port}", "X-Stoner-Token": state["token"], **headers})
            response = conn.getresponse()
            return response.status == 204 and response.getheader("X-Stoner-Instance") == "1"
    except ConnectionRefusedError:
        return False


def start(root: str | None, interval: int, writable: bool) -> tuple[str, bool]:
    root = root or os.environ.get("STONER_ROOT")
    root = str(Path(root).expanduser().resolve()) if root else None
    _stop_legacy(writable)
    operator = ""
    with _state(_name(writable), create=True) as fd:
        state = _read(fd)
        # Reopening a version that was asked to finish keeps it running. Code before this header ignores it.
        if state is None or not _request(state, "GET", **{"X-Stoner-Retire": "0"}):
            os.ftruncate(fd, 0)
            env = {**os.environ, "STONER_DB": str(store.db_path().resolve())}
            child = subprocess.Popen(
                [sys.executable, "-m", "stoner.top_web_daemon", str(fd), str(interval), str(int(writable)), root or ""],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if writable else subprocess.DEVNULL, stderr=subprocess.DEVNULL,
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
                # Only the original launcher receives the extra key, over an anonymous
                # pipe. Reopening uses the existing browser's server-scoped credential.
                if writable:
                    with child.stdout:
                        key = child.stdout.read(43).decode("ascii")
                    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", key):
                        raise OSError("dashboard operator key missing")
                    operator = "." + key
            except (Exception, KeyboardInterrupt):
                child.terminate()
                child.wait(timeout=START_TIMEOUT)
                os.ftruncate(fd, 0)
                raise
    options_changed = state.get("root") != root or state.get("interval") != interval
    return f"http://{top_web.LOOPBACK}:{state['port']}/#{state['token']}{operator}", options_changed


def retire_replaced(writable: bool) -> tuple[int, int]:
    """Ask dashboards that an upgrade left behind to finish: (asked, running ones that never recorded their code).
    Only the private record and the token that the process answers to identify a dashboard, never a PID.
    A dashboard whose code is unknown may belong to a worktree, so it is only counted.
    A port that hangs costs at most RETIRE_WAIT and does not keep the others from being asked."""
    folder = store.data_dir() / "top-web"
    if distribution.brew_prefix() is None or not folder.is_dir():
        return 0, 0
    mode, own = "write" if writable else "read", _name(writable)
    names = [path.name for path in folder.glob(f"{_db_key()}-*-{mode}")
             if path.name != own and re.fullmatch(r"[0-9a-f]{64}-[0-9a-f]{16}-(read|write)", path.name)]
    found: list[str] = []
    workers = [threading.Thread(target=_retire, args=(name, found), daemon=True) for name in names]
    for worker in workers:
        worker.start()
    deadline = time.monotonic() + RETIRE_WAIT
    for worker in workers:
        worker.join(max(0, deadline - time.monotonic()))
    return found.count("asked"), found.count("unknown")


def _retire(name: str, found: list[str]) -> None:
    try:
        with _state(name, create=False) as fd:
            state = _read(fd) if fd is not None else None
            if state is None:
                return
            if not _listening(state["port"]):
                os.ftruncate(fd, 0)  # That dashboard is gone.
            elif "code" not in state:
                if _request(state, "GET"):
                    found.append("unknown")
            elif _replaced(state["code"]) and _request(state, "POST", **{"X-Stoner-Retire": "1"}):
                found.append("asked")
    except (OSError, http.client.HTTPException):
        pass  # Another program may own the port now. The new dashboard is open either way.


def _listening(port: int) -> bool:
    try:
        with closing(socket.create_connection((top_web.LOOPBACK, port), timeout=1)):
            return True
    except ConnectionRefusedError:
        return False


def _stop_legacy(writable: bool) -> None:
    """A dashboard started before checkout keys runs older code: stop it instead of serving next to it."""
    name = f"{_db_key()}-{'write' if writable else 'read'}"
    with _state(name, create=False) as fd:
        if fd is not None:
            if (state := _read(fd)) is not None:
                _request(state, "POST")
            os.ftruncate(fd, 0)


def stop() -> bool:
    """Stop every dashboard for this DB, whichever checkout started it (older records have no checkout part)."""
    stopped = False
    folder = store.data_dir() / "top-web"
    names = sorted(path.name for path in folder.glob(f"{_db_key()}-*")) if folder.is_dir() else []
    for name in names:
        if not re.fullmatch(r"[0-9a-f]{64}(-[0-9a-f]{16})?-(read|write)", name):
            continue
        with _state(name, create=False) as fd:
            if fd is None:
                continue
            state = _read(fd)
            if state is not None and _request(state, "POST"):
                stopped = True
            os.ftruncate(fd, 0)
    return stopped


def _preload() -> None:
    """Load the modules that requests import on first use: an upgrade deletes this version's folder while its pages are open."""
    import stoner
    distribution.remember_python()
    for module in pkgutil.walk_packages(stoner.__path__, "stoner.", onerror=lambda name: None):
        if not module.name.endswith("__main__"):
            try:
                importlib.import_module(module.name)
            except Exception:  # A module this platform cannot load fails the same way when a request needs it.
                continue


def _serve(fd: int, root: str | None, interval: int, writable: bool) -> None:
    with top_web.Server(root, interval, top_web.startup_language(), writable=writable) as server:
        server.managed = True
        if writable:
            os.write(sys.stdout.fileno(), server.operator.encode("ascii"))
        try:
            state = {"port": server.server_port, "token": server.token, "root": root, "interval": interval,
                     "code": str(_code())}
            record = json.dumps(state).encode()
            if len(record) > RECORD_LIMIT or os.pwrite(fd, record, 0) != len(record):
                raise OSError("could not write dashboard state")
        finally:
            os.close(fd)
        threading.Thread(target=_preload, daemon=True).start()  # The first page does not wait for it.
        while not server.finished():
            server.handle_request()


if __name__ == "__main__":
    fd, interval, writable, root = sys.argv[1:]
    _serve(int(fd), root or None, int(interval), writable == "1")
