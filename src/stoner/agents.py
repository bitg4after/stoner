import json
import os
import re
from dataclasses import dataclass, field
from functools import cache, cached_property
from pathlib import Path

from stoner.proc import run

AGENT_TYPES = ("claude", "codex", "gemini")
VERSION_RE = re.compile(r"\d+\.\d+\.\d+")


@dataclass
class AgentProc:
    pid: int
    agent: str
    version: str | None
    env_stack: list[str]
    cwd: Path | None


def env_stack(env: dict[str, str]) -> list[str]:
    """바깥 → 안쪽 순. cmux 는 내부에 ghostty 를 포함해서 cmux 안에서도 GHOSTTY_* 가 잡히므로 cmux 를 먼저 판정."""
    stack = []
    if env.get("CMUX_WORKSPACE_ID"):
        stack.append("cmux")
    elif env.get("GHOSTTY_SURFACE_ID") or env.get("TERM_PROGRAM") == "ghostty":
        stack.append("ghostty")
    if env.get("HERDR_ENV") == "1":
        stack.append("herdr")
    if not stack and env.get("TERM_PROGRAM"):
        stack.append(env["TERM_PROGRAM"].lower())
    return stack


def _proc_env(pid: int) -> dict[str, str]:
    out = run(["ps", "eww", "-o", "command=", "-p", str(pid)]) or ""
    env = {}
    for token in out.split():
        key, sep, value = token.partition("=")
        if sep and key.isupper():
            env[key] = value
    return env


def _proc_cwd(pid: int) -> Path | None:
    out = run(["lsof", "-a", "-d", "cwd", "-p", str(pid), "-Fn"]) or ""
    for line in out.splitlines():
        if line.startswith("n"):
            return Path(line[1:])
    return None


@cache
def _version(exe: str) -> str | None:
    # "2.1.316 (Claude Code)", "codex-cli 0.164.0" 처럼 형식이 달라서 버전 모양 토큰을 찾음
    m = VERSION_RE.search(run([exe, "--version"], timeout=10) or "")
    return m.group(0) if m else None


def running_agents() -> list[AgentProc]:
    """tty 에 붙은 에이전트만 세션으로 봄. 데몬·앱 내장 프로세스(tty 없음)와 에이전트의 자식 프로세스는 제외."""
    out = run(["ps", "-axo", "pid=,ppid=,tty=,comm="]) or ""
    procs = {}
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4:
            continue
        pid, ppid, tty, comm = int(parts[0]), int(parts[1]), parts[2], parts[3]
        name = Path(comm).name
        if name in AGENT_TYPES and tty != "??":
            procs[pid] = (ppid, name, comm)
    agents = []
    for pid, (ppid, name, comm) in procs.items():
        if ppid in procs:
            continue
        exe = comm if os.path.isabs(comm) else name
        agents.append(AgentProc(pid, name, _version(exe), env_stack(_proc_env(pid)), _proc_cwd(pid)))
    return agents


@dataclass
class LiveSessions:
    """지금 실행 중인 에이전트 프로세스가 붙잡고 있는 세션 (세션 ID → pid).
    agents 에 든 에이전트만 이 목록으로 생존을 판정함. 목록을 못 만든 에이전트는 기존 pid 판정으로 폴백.
    partial: 목록은 만들었지만 일부를 못 읽은 에이전트 (쓰는 도중인 등록 파일을 건너뜀). 그 에이전트의 '목록에 없음'은
    종료의 근거가 못 됨 (lease_failover 는 알 수 없음으로 봄)."""
    pids: dict[str, int]
    agents: set[str]
    partial: set[str] = field(default_factory=set)


ROLLOUT_RE = re.compile(r"rollout-.+-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$")


def _lstart(text: str) -> float | None:
    """`ps -o lstart` 모양("Wed Nov  4 02:30:38 2026")의 UTC 시각."""
    import calendar
    import time
    try:
        return calendar.timegm(time.strptime(" ".join(text.split()), "%a %b %d %H:%M:%S %Y"))
    except ValueError:
        return None


def _sysctl_starts(pids: list[int]) -> dict[int, float] | None:
    """macOS: ps 없이 sysctl(KERN_PROC_PID) 로 읽은 pid → 시작 시각 (ps lstart 처럼 초 단위로 버림).
    listen 관리 흐름이 3초마다 부름: 살아 있는 Claude 세션이 수십 개면 `ps -p <pid…>` 한 번이 CPU 를 0.2초 가까이 씀.
    자기 pid 도 못 읽으면 sysctl 을 못 쓰는 것으로 보고 None (ps 로 폴백)."""
    import sys
    from stoner import proc
    if sys.platform != "darwin":
        return None
    if not (own := proc._darwin_probe(os.getpid())) or not own[0]:
        return None
    starts = {}
    for pid in pids:
        if (found := proc._darwin_probe(pid)) and found[0]:
            starts[pid] = float(found[0].partition(".")[0])
    return starts


def _start_times(pids: list[int]) -> dict[int, float] | None:
    """pid → 프로세스 시작 시각. ps 를 못 띄우면 None. 이미 끝난 pid 는 결과에 없음."""
    if (starts := _sysctl_starts(pids)) is not None:
        return starts
    out = run(["ps", "-o", "pid=,lstart=", "-p", ",".join(map(str, pids))],
              env={**os.environ, "TZ": "UTC", "LC_ALL": "C"}, check=False)
    if out is None:
        return None
    starts = {}
    for line in out.splitlines():
        pid, _, rest = line.strip().partition(" ")
        if pid.isdigit() and (start := _lstart(rest)) is not None:
            starts[int(pid)] = start
    return starts


def _claude_live(skipped: list | None = None, *, require_starts: bool = False) -> dict[str, int] | None:
    """~/.claude/sessions/<pid>.json (Claude Code 가 실행 중에 남기는 파일. 문서화 안 된 내부 형식).
    pid 가 살아 있고 procStart 가 그 pid 의 시작 시각과 같아야 살아 있는 세션 (pid 재사용 구분).
    폴더가 없거나 비었거나 pid·sessionId 가 없는 파일이 있으면 형식이 바뀐 것으로 보고 None (폴백).
    skipped: 주면 못 읽고 건너뛴 파일(쓰는 도중)을 담음 → 목록이 일부일 수 있음 (LiveSessions.partial)."""
    from stoner import store
    entries = []
    try:
        files = list((Path.home() / ".claude" / "sessions").glob("*.json"))
        for f in files:
            try:
                data = json.loads(f.read_text())
            except ValueError:
                if skipped is not None:
                    skipped.append(f.name)
                continue  # 쓰는 도중인 파일
            pid, sid = (data.get("pid"), data.get("sessionId")) if isinstance(data, dict) else (None, None)
            if not isinstance(pid, int) or not isinstance(sid, str):
                return None
            entries.append((pid, sid, data.get("procStart")))
    except OSError:
        return None
    if not entries:
        return None
    entries = [e for e in entries if store._alive(e[0])]
    starts = _start_times([pid for pid, _, _ in entries]) if entries else {}
    live = {}
    for pid, sid, recorded in entries:
        # An omitted sysctl/ps result is not proof of PID reuse or exit.
        if require_starts and (starts is None or pid not in starts):
            if skipped is not None:
                skipped.append(f"{pid}.json")
            return None
        expected = _lstart(recorded) if isinstance(recorded, str) else None
        if starts is not None and expected is not None:
            # procStart 는 UTC 의 `ps -o lstart` 모양 (macOS 실측). 형식을 못 읽으면 kill -0 결과만 믿음
            if pid not in starts or abs(starts[pid] - expected) > 1:
                continue
        live[sid] = pid
    return live


PROCS_HEADER = "stoner-procs 1"


def _native_procs(*args: str) -> list[tuple[int, str]] | None:
    """Rust stoner-procs 의 `<pid>\t<값>` 줄 — ps·lsof 를 띄우지 않고 libproc 으로 읽음. macOS 이고 설치된 바이너리가
    약속한 첫 줄을 낼 때만. 못 쓰면 None (부르는 쪽이 ps·lsof 로 폴백)."""
    import sys
    from stoner import scanner
    if sys.platform != "darwin":
        return None
    exe = scanner.installed_path(scanner.NATIVE, "stoner-procs")
    if not os.access(exe, os.X_OK):
        return None
    out = run([str(exe), *args], timeout=10)
    head, _, rest = (out or "").partition("\n")
    if head != PROCS_HEADER:
        return None
    found = []
    for line in rest.splitlines():
        pid, sep, value = line.partition("\t")
        if not sep or not pid.isdigit():
            return None
        found.append((int(pid), value))
    return found


def _native_codex_files(sessions: str) -> list[tuple[int, str]] | None:
    """(codex pid, 연 파일 경로) — ps·lsof(합쳐 CPU 70~80ms) 대신 stoner-procs."""
    return _native_procs("codex-files", sessions)


def ttys(pids) -> dict[int, str] | None:
    """pid → 제어 터미널 이름(ps -o tty 와 같음, 없는 pid 는 빠짐) — stoner-procs 로. 못 쓰면 None.
    `ps -p <pid…>` 는 pid 가 수십 개면 CPU 를 0.2초 가까이 씀."""
    pids = [int(p) for p in pids]
    if not pids:
        return {}
    found = _native_procs("ttys", ",".join(map(str, pids)))
    return None if found is None else dict(found)


def _codex_live() -> dict[str, int] | None:
    """실행 중인 codex 프로세스가 열어 둔 ~/.codex/sessions/**/rollout-*-<세션 ID>.jsonl.
    Codex 는 대화들이 app-server 데몬 pid 하나를 같이 써서 pid 만으로는 어느 대화가 열려 있는지 모름.
    ps·lsof 를 못 띄우면 None (폴백)."""
    sessions = str(Path.home() / ".codex" / "sessions") + "/"
    if (files := _native_codex_files(sessions.rstrip("/"))) is not None:
        return {m.group(1): pid for pid, path in files
                if path.startswith(sessions) and (m := ROLLOUT_RE.search(path))}
    out = run(["ps", "-axo", "pid=,comm="])
    if out is None:
        return None
    pids = [parts[0] for parts in (line.split(None, 1) for line in out.splitlines())
            if len(parts) == 2 and Path(parts[1].strip()).name == "codex"]
    if not pids:
        return {}
    out = run(["lsof", "-p", ",".join(pids), "-Fpn"], timeout=10, check=False)
    if not out or not out.startswith("p"):
        return None
    live, pid = {}, 0
    for line in out.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("n") and line[1:].startswith(sessions) and (m := ROLLOUT_RE.search(line)):
            live[m.group(1)] = pid
    return live


def live_sessions() -> LiveSessions:
    pids: dict[str, int] = {}
    known, partial = set(), set()
    skipped: list = []
    for agent, found in (("claude", _claude_live(skipped)), ("codex", _codex_live())):
        if found is not None:
            pids.update(found)
            known.add(agent)
    if skipped and "claude" in known:
        partial.add("claude")
    return LiveSessions(pids, known, partial)


class LiveSessionSnapshot:
    """Collect process state on first use and reuse it within one listener round."""

    @cached_property
    def _live(self) -> LiveSessions:
        return live_sessions()

    @property
    def pids(self) -> dict[str, int]:
        return self._live.pids

    @property
    def agents(self) -> set[str]:
        return self._live.agents

    @property
    def partial(self) -> set[str]:
        return getattr(self._live, "partial", set())

    def invalidate(self) -> None:
        self.__dict__.pop("_live", None)


def _first_cwd(path: Path, max_lines: int = 20) -> str | None:
    try:
        with path.open() as f:
            for _, line in zip(range(max_lines), f):
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                cwd = rec.get("cwd") or (rec.get("payload") or {}).get("cwd")
                if cwd:
                    return cwd
    except OSError:
        pass
    return None


def last_activity() -> dict[Path, tuple[float, str]]:
    """세션 기록 파일의 cwd → (마지막 수정 시각, 에이전트). 기록 파일 mtime 을 마지막 프롬프트 시각 근사치로 씀."""
    sources = [
        ("claude", Path.home() / ".claude" / "projects", "*/*.jsonl"),
        ("codex", Path.home() / ".codex" / "sessions", "**/*.jsonl"),
    ]
    result: dict[Path, tuple[float, str]] = {}
    for agent, base, pattern in sources:
        if not base.exists():
            continue
        for f in base.glob(pattern):
            cwd = _first_cwd(f)
            if not cwd:
                continue
            mtime = f.stat().st_mtime
            key = Path(cwd)
            if key not in result or result[key][0] < mtime:
                result[key] = (mtime, agent)
    return result
