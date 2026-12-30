"""Resume the current dispatcher in person. Only Codex needs a separate CLI assignment check."""
import ctypes
import fcntl
import hashlib
import os
import pwd
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

from stoner import agents, assignment, guard_exception, i18n, ingress, mailbox, proc, store

ENV = "STONER_DISPATCH_RESUME"
BREW_PREFIXES = (Path("/opt/homebrew"), Path("/usr/local"))
UUID = re.compile("[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}")
t = i18n.translator({
    "직접 연 macOS 터미널과 기본 {agent} 홈 필요": "Use a personal macOS terminal and the default {agent} home.",
    "현재 dispatcher의 종료·역할·시작 폴더 확인 불가": "Cannot verify the stopped dispatcher, role or original directory.",
    "dispatcher를 시작한 폴더에서 실행 필요 ({cwd})": "Run this command in the dispatcher's original directory ({cwd}).",
    "{agent} 실행 파일을 찾지 못함. 독립 설치판, Homebrew 또는 npm 설치 경로 확인 필요":
        "No supported {agent} executable found. Check the native, Homebrew or npm installation.",
    "기존 Claude dispatcher 재개": "Resume Claude dispatcher",
    "Claude 세션이 이미 실행 중이거나 세션 목록을 확인할 수 없음":
        "The Claude session is running or its session registry could not be verified.",
    "기존 dispatcher 재개 (일반 CLI 배정만, Telegram 권한 승인 미지원)":
        "Resume dispatcher (ordinary CLI assignments only, no Telegram permissions)",
    "재개 세션을 확인할 수 없어 배정하지 않았습니다. 하위 작업이 끝난 뒤 다시 시도하세요.":
        "Cannot verify the resumed session. No assignment sent. Retry after any subagents finish.",
    "재개 취소": "Resume cancelled",
    "재개 인증 실패 — CLI 배정 표시가 비활성화됩니다.": "Resume verification failed. CLI assignments remain unverified.",
    "중복 실행 또는 writer 확인 실패": "Concurrent process or writer check failed",
})


def _home(agent):
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    expected = home / f".{agent}"
    variable = "CODEX_HOME" if agent == "codex" else "CLAUDE_CONFIG_DIR"
    if (sys.platform != "darwin" or os.getuid() != os.geteuid() or Path.home() != home
            or Path(os.environ.get(variable, expected)) != expected or expected.resolve() != expected):
        raise ValueError(t("직접 연 macOS 터미널과 기본 {agent} 홈 필요", agent=agent))
    return expected


def _installations(agent):
    # Match the resolved target too. Neither PATH nor a redirected launcher can nominate a program.
    if agent == "codex":
        root = Path.home() / ".codex/packages/standalone"
        yield root / "current/bin/codex", root / "releases/*/bin/codex"
        cask = "codex/*/bin/codex"
    else:
        yield Path.home() / ".local/bin/claude", Path.home() / ".local/share/claude/versions/*"
        cask = "claude-code/*/claude"
    for prefix in BREW_PREFIXES:
        yield prefix / "bin" / agent, prefix / "Caskroom" / cask
        modules = prefix / "lib/node_modules"
        if agent == "codex":
            vendor = modules / "@openai/codex/node_modules/@openai"
            for package, arch in (("arm64", "aarch64"), ("x64", "x86_64")):
                binary = vendor / f"codex-darwin-{package}/vendor/{arch}-apple-darwin/bin/codex"
                yield binary, binary
        else:
            # Claude's npm installer links the native macOS executable here after installation.
            binary = modules / "@anthropic-ai/claude-code/bin/claude.exe"
            yield binary, binary


def _binary(agent):
    for launcher, target in _installations(agent):
        try:
            binary = launcher.resolve(strict=True)
            if (not binary.match(target) or not str(binary).isprintable()
                    or not binary.is_file() or not os.access(binary, os.X_OK)):
                continue
            with binary.open("rb") as f:
                if f.read(4) in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"):  # Mach-O 64 or universal
                    return binary
        except (OSError, RuntimeError):
            continue
    raise ValueError(t("{agent} 실행 파일을 찾지 못함. 독립 설치판, Homebrew 또는 npm 설치 경로 확인 필요", agent=agent))


def _observed(sid, pid, binary):
    """Before exec: no open writer. After exec: only the reserved process holds the sole thread lock.
    A macOS lsof lock flag alone is unreliable. Also require a conflicting shared flock."""
    try:
        directory = _home("codex") / "thread-writer-locks"
        target = directory / f"{sid}.lock"
        if directory.resolve() != directory or not directory.is_dir():
            return False
        if pid:
            buf = ctypes.create_string_buffer(4096)
            if (ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidpath(pid, buf, len(buf)) <= 0
                    or os.fsdecode(buf.value) != str(binary)):
                return False
        # Include our own PID so no codex processes is distinguishable from a failed scan.
        result = subprocess.run(["/usr/sbin/lsof", "-nP", "-Fpun0", "-c", "codex", "-p", str(os.getpid())],
                                env=proc._SYSTEM_ENV, capture_output=True, timeout=2)
        if result.returncode or result.stderr:
            return False
        owners, threads = [], []
        current = uid = None
        seen = False
        for raw in result.stdout.split(b"\0"):
            field = os.fsdecode(raw.lstrip(b"\n"))
            if field.startswith("p"):
                current, uid = int(field[1:]), None
                seen |= current == os.getpid()
            elif field.startswith("u"):
                uid = int(field[1:])
            elif field.startswith("n") and (match := agents.ROLLOUT_RE.search(field[1:])):
                if (match[1] == sid and current != pid) or (current == pid and match[1] != sid):
                    return False
            elif field.startswith("n") and "/thread-writer-locks/" in field and field.endswith(".lock"):
                path = Path(field[1:])
                if path.name == target.name:
                    owners.append((current, uid, path))
                if current == pid and path.name != ".coordination.lock":
                    threads.append(path)
        if not seen or owners != ([(pid, os.getuid(), target)] if pid else []) or threads != ([target] if pid else []):
            return False
        try:
            target.lstat()
        except FileNotFoundError:
            return pid is None
        with os.fdopen(os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return pid is not None
            return pid is None
    except (ValueError, OSError, subprocess.TimeoutExpired, AttributeError):
        return False


def _stopped(conn):
    row = conn.execute(
        "SELECT s.session_id,r.assigned_at,s.start_cwd,s.pid,s.ended_at,s.started_at,s.agent "
        "FROM session_role r JOIN agent_session s USING(session_id) WHERE r.role='dispatcher' "
        "AND s.agent IN ('codex','claude') AND s.continued_in IS NULL AND s.ended_at IS NOT NULL AND s.owner=? AND s.host=?",
        (pwd.getpwuid(os.getuid()).pw_name, store._host())).fetchone()
    if (not row or not UUID.fullmatch(row[0]) or not row[2] or not row[2].isprintable()
            or not row[3] or row[3] <= 1):
        raise ValueError(t("현재 dispatcher의 종료·역할·시작 폴더 확인 불가"))
    if row[2] != os.getcwd():
        raise ValueError(t("dispatcher를 시작한 폴더에서 실행 필요 ({cwd})", cwd=row[2]))
    try:
        os.kill(row[3], 0)
    except ProcessLookupError:
        return row
    raise ValueError(t("중복 실행 또는 writer 확인 실패"))


def _claude_stopped(sid, home):
    registry = home / "sessions"
    if registry.is_symlink() or not registry.is_dir():
        return False
    skipped = []
    live = agents._claude_live(skipped, require_starts=True)
    if skipped:
        return False
    if live is None:
        # An empty registry is normal after the last Claude exits. An unreadable one is not.
        return not any(p.suffix == ".json" for p in registry.iterdir())
    return sid not in live


def run(conn):
    if why := guard_exception.blocker():
        raise ValueError(why)
    row = _stopped(conn)
    sid, assigned_at, cwd, *_, agent = row
    home = _home(agent)
    binary = _binary(agent)
    codex = agent == "codex"
    title = t("기존 dispatcher 재개 (일반 CLI 배정만, Telegram 권한 승인 미지원)") if codex else t("기존 Claude dispatcher 재개")
    if not guard_exception.confirm(title, f"{agent}\n{sid}\n{cwd}\n{binary}"):
        raise ValueError(t("재개 취소"))
    pid, nonce = os.getpid(), secrets.token_hex(32)
    started = proc.start_id(pid)
    env = ingress._launch_env()
    if codex:
        env.update({ENV: nonce, "CODEX_HOME": str(home)})
        # A shared daemon would own the writer lock instead of the reserved PID.
        args = [str(binary), "resume", "--no-daemon", sid]
    else:
        # Claude's native target is named after its version. hook.agent_pid matches argv[0].
        args = ["claude", "--resume", sid]
    with conn:
        assignment.begin(conn)
        old = conn.execute("SELECT pid FROM dispatcher_resume WHERE session_id=?", (sid,)).fetchone()
        if (not started or _stopped(conn) != row or (old and store._alive(old[0])) or _binary(agent) != binary
                or (codex and not _observed(sid, None, binary))):
            raise ValueError(t("중복 실행 또는 writer 확인 실패"))
        if not codex and not _claude_stopped(sid, home):
            raise ValueError(t("Claude 세션이 이미 실행 중이거나 세션 목록을 확인할 수 없음"))
        # Both engines reserve the launch window. Claude uses its normal SessionStart identity.
        conn.execute("INSERT OR REPLACE INTO dispatcher_resume "
                     "(session_id,assigned_at,cwd,pid,start_id,digest,expires_at) VALUES(?,?,?,?,?,?,?)",
                     (sid, assigned_at, cwd, pid, started, hashlib.sha256(nonce.encode()).hexdigest(),
                      time.time() + store.CODEX_LAUNCH_TTL))
    try:
        os.execve(binary, args, env)
    except OSError:
        with conn:
            conn.execute("DELETE FROM dispatcher_resume WHERE session_id=? AND pid=?", (sid, pid))
        raise


def _check(conn, sid, claimed):
    from stoner import hook
    row = conn.execute(
        "SELECT d.pid,d.start_id,d.cwd,d.expires_at FROM dispatcher_resume d "
        "JOIN session_role r USING(session_id, assigned_at) JOIN agent_session s USING(session_id,pid) "
        "WHERE r.role='dispatcher' AND d.session_id=? AND d.claimed=? AND d.digest=? "
        "AND s.agent='codex' AND s.pid_start_id=d.start_id AND s.start_cwd=d.cwd "
        "AND s.continued_in IS NULL AND s.ended_at IS NULL AND s.owner=? AND s.host=?",
        (sid, claimed, hashlib.sha256(os.environ.get(ENV, "").encode()).hexdigest(),
         pwd.getpwuid(os.getuid()).pw_name, store._host())).fetchone()
    if not row:
        return None
    pid, started = row[:2]
    chain = mailbox._ancestors(os.getpid())
    if chain.get(pid) != started or hook.agent_pid("codex") != pid:
        return None
    nearer = list(chain)[:list(chain).index(pid) + 1]
    if conn.execute(f"SELECT 1 FROM agent_session WHERE pid IN ({','.join('?' for _ in nearer)}) "
                    "AND session_id<>? AND continued_in IS NULL AND ended_at IS NULL", (*nearer, sid)).fetchone():
        return None
    try:
        if _observed(sid, pid, _binary("codex")) and proc.start_id(pid) == started:
            return row
    except (ValueError, OSError):
        pass
    return None


def claim(conn, sid, cwd, now):
    assignment.begin(conn)
    row = _check(conn, sid, False)
    if not row or row[2] != cwd or max(now, time.time()) >= row[3]:
        return False
    return bool(conn.execute("UPDATE dispatcher_resume SET claimed=1 WHERE session_id=? AND claimed=0", (sid,)).rowcount)


def verified(conn, sender, recipient):
    """Invoked only in the send transaction for a plain CLI handoff, never for scope or role checks."""
    if not os.environ.get(ENV) or os.environ.get("CODEX_THREAD_ID") != sender or sender == recipient:
        return False
    assignment.begin(conn)
    if not conn.execute("SELECT 1 FROM agent_session WHERE session_id=? AND continued_in IS NULL "
                        "AND ended_at IS NULL", (recipient,)).fetchone():
        return False
    return bool(_check(conn, sender, True))
