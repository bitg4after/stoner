"""stoner update 뒤에도 옛 코드로 떠 있는 프로세스 찾기 (규격: docs/spec/stale-v1.md).

- Python 프로세스: 시작 시각이 지금 패키지 코드(*.py)의 마지막 수정보다 이르면 옛 코드
- Rust 바이너리(stoner-wait·stoner-mcp·stoner-hook): 시작 시각이 그 바이너리 파일 수정보다 이르면 옛 코드
- 지금 설치(~/.stoner)가 아닌 곳에서 도는 stoner(예전 uv tool 설치 등)는 '옛 설치'
죽이지는 않음: mcp·wait 는 세션의 자식이라 죽이면 그 세션의 MCP 연결·깨우기가 끊김. top 은 스스로 다시 실행함 (top.py)."""
import os
import shlex
from dataclasses import dataclass
from pathlib import Path

from stoner import i18n, proc, store

PKG = Path(__file__).resolve().parent
RUST = ("stoner-wait", "stoner-mcp", "stoner-hook")

_EN = {
    "옛 코드로 떠 있는 stoner 프로세스 {n}개:": "{n} stoner processes still running old code:",
    "옛 설치": "old install",
    "스스로 다시 실행함 (안 되면 q 후 다시 실행)": "restarts itself (if not, quit with q and start it again)",
    "그 세션을 다시 시작하면 정리됨": "cleared when that session restarts",
    "그 세션이 다음에 멈출 때 새것으로 바뀜": "replaced the next time that session stops",
    "stoner listen --restart": "stoner listen --restart",
    "끝나면 정리됨": "cleared when it finishes",
    "세션 {sid}": "session {sid}",
    "옛 코드 프로세스 {n}개 (stoner update 결과 참고)": "{n} processes on old code (see stoner update output)",
}
t = i18n.translator(_EN)


def code_mtime(pkg: Path = PKG) -> float:
    """패키지 Python 코드의 마지막 수정 시각. git pull 이 바꾼 파일은 mtime 이 그때로 바뀜."""
    return max((p.stat().st_mtime for p in pkg.rglob("*.py")), default=0.0)


@dataclass
class Proc:
    pid: int
    ppid: int
    start: float
    kind: str          # top | mcp | wait | listen | hook | other
    command: str
    old_install: bool  # 지금 설치가 아닌 곳의 stoner
    session: str | None = None


def _kind(argv: list[str]) -> tuple[str, str] | None:
    """stoner 프로세스면 (kind, 실행 파일). 아니면 None."""
    if not argv:
        return None
    name = Path(argv[0]).name
    if name in RUST:
        return {"stoner-wait": "wait", "stoner-mcp": "mcp", "stoner-hook": "hook"}[name], argv[0]
    for i, a in enumerate(argv[:3]):  # python <…/stoner> <sub> 또는 stoner <sub> 또는 python -m stoner <sub>
        if Path(a).name == "stoner" or (a == "stoner" and i and argv[i - 1] == "-m"):
            sub = argv[i + 1] if i + 1 < len(argv) else ""
            kind = {"top": "top", "mcp": "mcp", "listen": "listen", "hook-wait": "wait",
                    "hook": "hook", "hook-notify": "hook"}.get(sub, "other")
            return kind, argv[0]
    return None


def _under(path: str, folder: Path | str) -> bool:
    return os.path.abspath(path).startswith(os.path.abspath(folder) + os.sep)


def _old_install(exe: str, home: Path, brew: Path | None = None) -> bool:
    """실행 파일이 지금 설치(~/.stoner) 밖의 절대 경로면 옛 설치. venv python 은 심볼릭 링크라 resolve 하지 않음.
    brew: Homebrew 설치의 버전 없는 opt 경로 (…/opt/stoner). 그 아래나 그것이 가리키는 지금 버전 폴더(Cellar/stoner/<버전>)는
    지금 설치, 다른 버전 폴더(업그레이드 전 Cellar)는 옛 설치 (#234)."""
    if not os.path.isabs(exe) or exe == str(Path.home() / ".local/bin/stoner"):
        return False
    if brew is not None and (_under(exe, brew) or _under(exe, brew.resolve())):
        return False
    return not _under(exe, home)


def _native_rows() -> list[tuple[int, int, float, list[str]]] | None:
    """Rust stoner-procs stoner: (pid, ppid, 시작 시각, 인자) — ps 를 띄우고 줄마다 shlex 하는 것(약 0.3초) 대신.
    못 쓰면 None (ps 로 폴백)."""
    from stoner import agents
    found = agents._native_procs("stoner")
    if found is None:
        return None
    rows = []
    for pid, value in found:
        ppid, start, args = (value.split("\t", 2) + ["", ""])[:3]
        if not ppid.isdigit() or not start.isdigit() or not args:
            return None
        rows.append((pid, int(ppid), float(start), args.split("\x1f")))
    return rows


def _ps_rows(ps_out: str) -> list[tuple[int, int, float | None, list[str], str]]:
    from stoner import agents
    rows = []
    for line in ps_out.splitlines():
        parts = line.split(None, 7)
        if len(parts) < 8 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        if "stoner" not in parts[7]:  # _kind 는 stoner 이름이 든 인자만 봄 → shlex(줄마다 수백 µs) 전에 거름
            continue
        try:
            argv = shlex.split(parts[7])
        except ValueError:
            argv = parts[7].split()
        rows.append((int(parts[0]), int(parts[1]), agents._lstart(" ".join(parts[2:7])), argv, parts[7]))
    return rows


def scan(ps_out: str | None = None) -> list[Proc]:
    """지금 떠 있는 stoner 프로세스 (자기 자신·부모는 뺌). macOS 는 Rust stoner-procs, 못 쓰면 ps."""
    rows = None
    if ps_out is None and (native := _native_rows()) is not None:
        rows = [(pid, ppid, start, argv, " ".join(argv)) for pid, ppid, start, argv in native]
    if rows is None:
        if ps_out is None:
            ps_out = proc.run(["ps", "-axo", "pid=,ppid=,lstart=,command="],
                              env={**os.environ, "TZ": "UTC", "LC_ALL": "C"}, check=False) or ""
        rows = _ps_rows(ps_out)
    from stoner import distribution
    me = {os.getpid(), os.getppid()}
    home = store.stoner_home()
    brew = distribution.brew_prefix()
    found = []
    for pid, ppid, start, argv, command in rows:
        if pid in me or start is None or not (k := _kind(argv)):
            continue
        kind, exe = k
        found.append(Proc(pid, ppid, start, kind, command, _old_install(exe, home, brew)))
    return found


def stale(procs: list[Proc], py_mtime: float | None = None) -> list[Proc]:
    """옛 코드로 도는 것만. Rust 는 실행 중인 그 바이너리 파일, Python 은 패키지 코드와 비교 (다시 빌드·pull 하면 mtime 이 바뀜)."""
    py_mtime = code_mtime() if py_mtime is None else py_mtime
    out = []
    for p in procs:
        exe = p.command.split()[0] if p.command else ""
        if p.old_install:
            out.append(p)
        elif Path(exe).name in RUST:
            try:
                if p.start < Path(exe).stat().st_mtime - 1:
                    out.append(p)
            except OSError:  # 바이너리를 지웠으면 (Rust 없이 Python 으로 바뀜) 옛 것
                out.append(p)
        elif p.start < py_mtime - 1:
            out.append(p)
    return out


def attach_sessions(conn, procs: list[Proc]) -> None:
    """mcp·wait 는 에이전트 프로세스의 자식 → 부모 pid 로 세션 ID 를 찾음 (Claude·Codex 기록)."""
    rows = conn.execute("SELECT session_id, pid FROM agent_session WHERE pid IS NOT NULL AND ended_at IS NULL").fetchall()
    by_pid = {pid: sid for sid, pid in rows}
    for p in procs:
        p.session = by_pid.get(p.ppid)


ADVICE = {"top": "스스로 다시 실행함 (안 되면 q 후 다시 실행)", "mcp": "그 세션을 다시 시작하면 정리됨",
          "wait": "그 세션이 다음에 멈출 때 새것으로 바뀜", "listen": "stoner listen --restart",
          "hook": "끝나면 정리됨", "other": "끝나면 정리됨"}


def report(conn=None) -> list[str]:
    """stoner update 끝에 보여 줄 줄들. 없으면 빈 목록."""
    procs = stale(scan())
    if not procs:
        return []
    if conn is not None:
        try:
            attach_sessions(conn, procs)
        except Exception:  # noqa: BLE001 — 표시용이라 세션 이름이 없어도 됨
            pass
    lines = [t("옛 코드로 떠 있는 stoner 프로세스 {n}개:", n=len(procs))]
    for p in sorted(procs, key=lambda p: (p.kind, p.start)):
        who = t("세션 {sid}", sid=p.session[:8]) if p.session else ""
        tag = f" [{t('옛 설치')}]" if p.old_install else ""
        lines.append(f"  {p.kind:<6} pid {p.pid}{tag}  {who}  → {t(ADVICE[p.kind])}".rstrip())
    return lines


def mcp_servers(conn=None) -> list[str]:
    """doctor: 옛 코드로 떠 있는 MCP 서버 (#234). 세션을 알면 '세션 <앞 8자리>', 모르면 'pid <n>'."""
    procs = [p for p in stale(scan()) if p.kind == "mcp"]
    if conn is not None:
        try:
            attach_sessions(conn, procs)
        except Exception:  # noqa: BLE001 — 표시용
            pass
    return [t("세션 {sid}", sid=p.session[:8]) if p.session else f"pid {p.pid}" for p in procs]


def status_line() -> str | None:
    """stoner status 끝 한 줄 (있을 때만)."""
    n = len(stale(scan()))
    return t("옛 코드 프로세스 {n}개 (stoner update 결과 참고)", n=n) if n else None
