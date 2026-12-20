"""stoner clean 이 지우는 worktree 에 붙은 터미널 탭(herdr pane·cmux surface·Orca 터미널) 찾기·닫기 (`stoner close` 의 tabs.py 와 별개).

붙은 탭 = 셸·프로세스 cwd 가 그 worktree 안이거나, 그 worktree 를 마지막으로 작업한 세션(session_worktree.worked_at)이
그 탭에서 돌고 있음. 닫지 않는 탭: 지금 이 명령을 실행한 탭, 셸·끝난 세션의 에이전트가 아닌 프로세스가 앞에서 도는 탭,
에이전트가 작업 중이거나 권한 요청·질문에 답을 기다리는 탭, 끝나지 않은 세션(쉬는 dispatcher 등)의 탭. (미커밋 변경이 있는 worktree 는 clean 이 지우지 않아 대상에 안 옴)
"""
import json
import os
import re
from pathlib import Path
from typing import NamedTuple

from stoner import adapters, classify, i18n, store
from stoner.proc import run

_EN = {
    "herdr 관리 대상 탭을 확인할 수 없음": "cannot verify managed herdr pane",
    "실행 중: {name}": "running: {name}",
    "에이전트 작업 중": "agent working",
    "권한 요청·입력 대기 중": "waiting on a permission prompt or input",
    "지금 이 탭": "this tab",
    "살아 있는 세션 (끝난 뒤 닫음)": "live session (closed once it ends)",
    "입력창에 보내지 않은 글": "unsent text in the prompt",
}
t = i18n.translator(_EN)

SHELLS = {"zsh", "bash", "fish", "sh", "dash", "ksh", "tcsh", "nu", "login"}
# 답을 기다리는 확인 창 (remote.py 의 열린 상태)
OPEN_ASK_STATES = ("recorded", "queued", "forwarded", "sent")


class Tab(NamedTuple):
    kind: str            # 'herdr'(id = pane) | 'cmux'(id = surface) | 'orca'(id = terminal handle)
    id: str
    title: str
    worktree: Path
    skip: str | None     # 닫지 않는 사유. None 이면 닫음
    session: str | None = None  # 탭에서 도는 에이전트 세션 (알 때만)


def _is_shell(name: str) -> bool:
    return Path(name.lstrip("-")).name in SHELLS


def _under_any(cwd: str | None, paths: list[Path]) -> Path | None:
    if not cwd:
        return None
    p = Path(cwd)
    return next((w for w in paths if classify.is_under(p, w)), None)


def _sessions(paths: list[Path] | None) -> tuple[dict[str, Path], dict[int, str], dict[str, int], set[str], set[str]]:
    """(세션 → 마지막으로 작업한 worktree 가 paths 안이면 그 worktree, pid → 세션, 기록된 cmux surface → pid,
    답을 기다리는 세션, 끝나지 않은 세션).
    끝나지 않은 세션(SessionEnd 기록 없음)은 쉬고 있어도(dispatcher 등) 그 탭을 닫지 않음 — 상위 폴더에서 떠서
    worktree 를 오가는 세션은 cwd 로 보호되지 않아서, 마지막 작업 worktree 가 지워져도 진행 중일 수 있음."""
    if not store.db_path().exists():
        return {}, {}, {}, set(), set()
    conn = store.connect()
    rows = conn.execute(
        "SELECT w.session_id, w.worktree_path, s.pid, s.cmux_surface FROM session_worktree w "
        "JOIN agent_session s USING (session_id) "
        "WHERE w.worked_at IS NOT NULL AND w.worked_at = "
        "(SELECT MAX(w2.worked_at) FROM session_worktree w2 WHERE w2.session_id = w.session_id)").fetchall()
    asking = {r[0] for r in conn.execute(
        f"SELECT DISTINCT session_id FROM remote_ask WHERE state IN ({','.join('?' * len(OPEN_ASK_STATES))})",
        OPEN_ASK_STATES)}
    # 이어진 세션(--fork-session 등)은 옛 ID 에 ended_at 이 찍히지만 herdr pane 은 옛 ID 를 기억할 수 있음
    # → continued_in 을 따라가 마지막 세션이 살아 있으면 옛 ID 도 살아 있는 것으로 봄
    rows_all = conn.execute("SELECT session_id, ended_at, continued_in FROM agent_session").fetchall()
    nxt = {sid: cont for sid, _, cont in rows_all if cont}
    open_ = {sid for sid, ended, _ in rows_all if ended is None}
    live = set()
    for sid, _, _ in rows_all:
        cur, seen = sid, set()
        while cur and cur not in seen:
            if cur in open_:
                live.add(sid)
                break
            seen.add(cur)
            cur = nxt.get(cur)
    if paths is None:  # find_all: 세션 전부 (worktree 기록이 없으면 시작 폴더)
        rows = [(sid, path or cwd, pid, surface) for sid, path, pid, surface, cwd in conn.execute(
            "SELECT s.session_id, (SELECT w.worktree_path FROM session_worktree w WHERE w.session_id = s.session_id "
            "ORDER BY w.worked_at DESC LIMIT 1), s.pid, s.cmux_surface, s.start_cwd FROM agent_session s")]
    conn.close()
    by_session, by_pid, by_surface = {}, {}, {}
    for sid, path, pid, surface in rows:
        hit = Path(path or "/") if paths is None else _under_any(path, paths)
        if hit:
            by_session[sid] = hit
            if pid:
                by_pid[pid] = sid
                if surface:
                    by_surface[surface] = pid
    return by_session, by_pid, by_surface, asking, live


# ---------- herdr ----------

def _herdr_json(*args: str) -> dict:
    out = run(["herdr", *args], timeout=5)
    try:
        return json.loads(out).get("result") or {} if out else {}
    except ValueError:
        return {}


def managed_herdr_panes(workspaces: set[str]) -> list[dict]:
    panes = _herdr_json("pane", "list").get("panes") or []
    if not panes:
        return []
    rows = _herdr_json("workspace", "list").get("workspaces") or []
    allowed = {ws["workspace_id"] for ws in rows if ws.get("workspace_id") and ws.get("label") in workspaces}
    return [p for p in panes if p.get("pane_id") and p.get("workspace_id") in allowed]


def herdr_managed(pane_id: str, workspaces: set[str]) -> bool:
    return any(p["pane_id"] == pane_id for p in managed_herdr_panes(workspaces))


def _herdr_tabs(paths: list[Path], sessions: dict[str, Path], asking: set[str], live: set[str]) -> list[Tab]:
    panes = managed_herdr_panes(_managed_workspaces())
    if not panes:
        return []
    me = (_herdr_json("pane", "current").get("pane") or {}).get("pane_id") if os.environ.get("HERDR_ENV") == "1" else None
    tabs = []
    for p in panes:
        sid = (p.get("agent_session") or {}).get("value")
        wt = sessions.get(sid) or _under_any(p.get("foreground_cwd"), paths) or _under_any(p.get("cwd"), paths)
        if not wt:
            continue
        title = p.get("terminal_title_stripped") or p.get("terminal_title") or ""
        tabs.append(Tab("herdr", p["pane_id"], title, wt, _herdr_skip(p, sid, me, sessions, asking, live), sid))
    return tabs


def _herdr_skip(p: dict, sid: str | None, me: str | None, sessions: dict[str, Path], asking: set[str],
                live: set[str]) -> str | None:
    if p["pane_id"] == me:
        return t("지금 이 탭")
    if sid in asking or p.get("agent_status") == "blocked":
        return t("권한 요청·입력 대기 중")
    if p.get("agent_status") == "working":
        return t("에이전트 작업 중")
    if sid in live:
        return t("살아 있는 세션 (끝난 뒤 닫음)")
    info = _herdr_json("pane", "process-info", "--pane", p["pane_id"]).get("process_info") or {}
    # 끝난 세션의 에이전트(idle/done)는 닫아도 됨. 그 밖에 앞에서 도는 프로세스가 있으면 남김
    agent_ok = sid in sessions and p.get("agent_status") in ("idle", "done")
    agent_names = {p.get("agent"), "claude", "codex", "node"}
    procs = info.get("foreground_processes") or []

    def is_agent(proc: dict) -> bool:  # claude 는 name 이 버전("2.1.323")이고 argv0 이 claude
        return bool({Path(proc.get("name") or "").name, Path(proc.get("argv0") or "").name} & agent_names)

    # 에이전트가 앞 프로세스 그룹을 이끌면 나머지는 그 자식(MCP 서버 등)이라 같이 닫혀도 됨
    group = info.get("foreground_process_group_id")
    if agent_ok and any(proc.get("pid") == group and is_agent(proc) for proc in procs):
        return None
    for proc in procs:
        name = proc.get("name") or proc.get("argv0") or "?"
        if _is_shell(name) or (agent_ok and is_agent(proc)):
            continue
        return t("실행 중: {name}", name=name)
    return None


# ---------- cmux ----------

def _tty_procs(tty: str) -> list[tuple[int, int, str, str]]:
    """tty 의 프로세스 (pid, pgid, stat, 이름). stat 에 '+' 가 있으면 앞(foreground) 프로세스 그룹."""
    out = run(["ps", "-t", tty, "-o", "pid=,pgid=,stat=,comm="], timeout=5, check=False) or ""
    procs = []
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4 and parts[0].isdigit() and parts[1].isdigit():
            procs.append((int(parts[0]), int(parts[1]), parts[2], parts[3].strip()))
    return procs


def _tty_of(pid: int) -> str | None:
    tty = (run(["ps", "-o", "tty=", "-p", str(pid)], timeout=5) or "").strip()
    return tty if tty and "?" not in tty else None


def _in_herdr(pid: int) -> bool:
    """herdr pane 안에서 도는 프로세스인지 (`ps eww`: 명령 인자 뒤에 환경변수가 붙음)."""
    return "HERDR_ENV=1" in (run(["ps", "eww", "-o", "command=", "-p", str(pid)], timeout=5) or "").split()


def _cwds(pids: list[int]) -> dict[int, str]:
    if not pids:
        return {}
    out = run(["lsof", "-a", "-d", "cwd", "-Fn", "-p", ",".join(map(str, pids))], timeout=10, check=False) or ""
    found, pid = {}, None
    for line in out.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("n") and pid is not None:
            found[pid] = line[1:]
    return found


def _managed_workspaces() -> set[str]:
    from stoner import lanes
    conn = store.connect()
    try:
        return lanes.managed_workspaces(conn)
    finally:
        conn.close()


def _cmux_tabs(paths: list[Path], by_pid: dict[int, str], by_surface: dict[str, int], sessions: dict[str, Path],
               asking: set[str], live: set[str]) -> list[Tab]:
    exe = adapters.cmux_cli()
    if not exe:
        return []
    out = run([exe, "--json", "--id-format", "both", "tree", "--all"], timeout=5, env=adapters._cmux_env())
    try:
        data = json.loads(out) if out else {}
    except ValueError:
        return []
    me_tty = (run(["ps", "-o", "tty=", "-p", str(os.getpid())], timeout=5) or "").strip()
    me_surface = os.environ.get("CMUX_SURFACE_ID")
    tabs = []
    managed = _managed_workspaces()
    for win in data.get("windows") or []:
        for ws in win.get("workspaces") or []:
            if ws.get("title") not in managed:
                continue
            for pane in ws.get("panes") or []:
                for s in pane.get("surfaces") or []:
                    tty = s.get("tty")
                    if not tty and s.get("id") in by_surface and not _in_herdr(by_surface[s["id"]]):
                        # --command 로 띄운 탭은 cmux tree 에 tty 가 없음 → hook 이 기록한 surface 의 세션 프로세스 tty 를 씀.
                        # herdr 안 세션과 tty 있는 탭에는 기록값을 안 씀: herdr 안 세션은 바깥 herdr 탭 surface 가
                        # 기록돼 있어 그 탭을 닫으면 herdr 전체가 닫힘. herdr 세션은 herdr pane 으로 닫음
                        tty = _tty_of(by_surface[s["id"]])
                    if not tty or not s.get("id"):  # tty 를 모르는 탭은 무엇이 도는지 몰라 건드리지 않음
                        continue
                    procs = _tty_procs(tty)
                    sid = next((by_pid[pid] for pid, _, _, _ in procs if pid in by_pid), None)
                    cwds = _cwds([pid for pid, _, _, _ in procs])
                    wt = sessions.get(sid) or next(filter(None, (_under_any(c, paths) for c in cwds.values())), None)
                    if not wt:
                        continue
                    tabs.append(Tab("cmux", s["id"], s.get("title") or "", wt,
                                    _cmux_skip(s["id"], tty, procs, sid, me_tty, me_surface, asking, by_pid, live, exe), sid))
    return tabs


def _cmux_skip(surface: str, tty: str, procs: list[tuple[int, int, str, str]], sid: str | None, me_tty: str,
               me_surface: str | None, asking: set[str], by_pid: dict[int, str], live: set[str] = frozenset(),
               exe: str | None = None) -> str | None:
    if surface == me_surface or (me_tty and tty == me_tty):
        return t("지금 이 탭")
    if sid in asking:
        return t("권한 요청·입력 대기 중")
    if sid in live:
        return t("살아 있는 세션 (끝난 뒤 닫음)")
    # 끝난 세션의 에이전트와, 같은 프로세스 그룹에 묶인 그 자식(MCP 서버 등)은 닫아도 됨 (아래 화면 확인 뒤)
    agent_groups = {pgid for pid, pgid, _, _ in procs if pid in by_pid}
    agent = False
    for pid, pgid, stat, name in procs:
        if "+" not in stat or _is_shell(name):
            continue
        if pgid in agent_groups:
            agent = True
            continue
        return t("실행 중: {name}", name=Path(name).name)
    if agent and exe:  # 기록이 늦을 수 있어 화면으로 한 번 더: 작업 중 표시·보내지 않은 입력
        screen = run([exe, "read-screen", "--surface", surface, "--lines", "15"], timeout=5, env=adapters._cmux_env()) or ""
        if "esc to interrupt" in screen:
            return t("에이전트 작업 중")
        if any(line.startswith("❯ ") and line[2:].strip() for line in screen.splitlines()):
            return t("입력창에 보내지 않은 글")
    return None


# ---------- Orca ----------

def _orca_ttys() -> dict[str, str]:
    """Orca 터미널 handle → 그 터미널 tty. Orca 는 tty 를 알려 주지 않아서 프로세스 환경의 ORCA_TERMINAL_HANDLE 로 찾음:
    같은 handle 을 가진 프로세스 중 부모가 그 handle 이 아닌 것(터미널이 처음 띄운 셸)의 tty."""
    out = run(["ps", "-A", "-E", "-ww", "-o", "pid=,ppid=,tty=,command="], timeout=10, check=False) or ""
    procs = []
    for line in out.splitlines():
        parts = line.split(None, 3)
        m = re.search(r"\bORCA_TERMINAL_HANDLE=(term_[\w-]+)", parts[3]) if len(parts) == 4 else None
        if m and parts[0].isdigit() and parts[1].isdigit() and "?" not in parts[2]:
            procs.append((int(parts[0]), int(parts[1]), parts[2], m.group(1)))
    holders = {(pid, handle) for pid, _, _, handle in procs}
    return {handle: tty for _, ppid, tty, handle in procs if (ppid, handle) not in holders}


def _orca_tabs(paths: list[Path], by_pid: dict[int, str], sessions: dict[str, Path], asking: set[str],
               live: set[str]) -> list[Tab]:
    out = run(["orca", "terminal", "list", "--json"], timeout=5)
    try:
        terms = json.loads(out)["result"]["terminals"] if out else []
    except (ValueError, KeyError, TypeError):
        return []
    if not terms:
        return []
    ttys = _orca_ttys()
    me_tty = (run(["ps", "-o", "tty=", "-p", str(os.getpid())], timeout=5) or "").strip()
    me = os.environ.get("ORCA_TERMINAL_HANDLE")
    tabs = []
    for x in terms:
        handle, tty = x.get("handle"), ttys.get(x.get("handle"))
        if not handle or not tty:  # tty 를 모르는 터미널은 무엇이 도는지 몰라 건드리지 않음
            continue
        procs = _tty_procs(tty)
        sid = next((by_pid[pid] for pid, _, _, _ in procs if pid in by_pid), None)
        wt = sessions.get(sid) or _under_any(x.get("worktreePath"), paths) \
            or next(filter(None, (_under_any(c, paths) for c in _cwds([p for p, _, _, _ in procs]).values())), None)
        if not wt:
            continue
        skip = _cmux_skip(handle, tty, procs, sid, me_tty, me, asking, by_pid, live)
        if skip is None and sid:  # 기록이 늦을 수 있어 화면으로 한 번 더 (cmux 와 같음)
            from stoner import remote
            screen = remote._screen(adapters.Term("orca", handle))
            if "esc to interrupt" in screen:
                skip = t("에이전트 작업 중")
            elif any(line.startswith("❯ ") and line[2:].strip() for line in screen.splitlines()):
                skip = t("입력창에 보내지 않은 글")
        tabs.append(Tab("orca", handle, x.get("title") or "", wt, skip, sid))
    return tabs


# ---------- 공개 ----------

def find(paths: list[Path]) -> list[Tab]:
    """paths(지우는 worktree)에 붙은 탭. herdr·cmux·Orca 가 없으면 빈 목록."""
    if not paths:
        return []
    sessions, by_pid, by_surface, asking, live = _sessions(paths)
    return (_herdr_tabs(paths, sessions, asking, live) + _cmux_tabs(paths, by_pid, by_surface, sessions, asking, live)
            + _orca_tabs(paths, by_pid, sessions, asking, live))


def find_all() -> list[Tab]:
    """에이전트 세션이 도는 열린 탭 전부 (stoner clean --ai). 세션이 없는 탭(사람용 셸·TUI)은 넣지 않음.
    살아 있는 세션도 skip 하지 않음 — 닫을지는 tabjudge 가 보호 규칙·AI 판정으로 정함."""
    sessions, by_pid, by_surface, asking, _ = _sessions(None)
    return (_herdr_tabs([], sessions, asking, set()) + _cmux_tabs([], by_pid, by_surface, sessions, asking, set())
            + _orca_tabs([], by_pid, sessions, asking, set()))


def _cmux_close_args(exe: str, surface: str) -> list[str] | None:
    from stoner import remote
    out = run([exe, "--json", "--id-format", "both", "tree", "--all"], timeout=5, env=adapters._cmux_env())
    try:
        data = json.loads(out) if out else {}
    except ValueError:
        return None
    return remote.cmux_close_args(data, surface, _managed_workspaces())


def close(tab: Tab) -> tuple[bool, str]:
    if tab.kind == "herdr":
        if not herdr_managed(tab.id, _managed_workspaces()):
            return False, t("herdr 관리 대상 탭을 확인할 수 없음")
        ok = run(["herdr", "pane", "close", tab.id], timeout=10) is not None
    elif tab.kind == "orca":
        from stoner import remote
        ok = remote.close(adapters.Term("orca", tab.id))
    else:
        exe = adapters.cmux_cli()
        args = _cmux_close_args(exe, tab.id) if exe else None
        if not args:
            return False, "cmux: no managed target or last tab in pinned workspace"
        errors = []
        ok = run([exe, *args], timeout=10, env=adapters._cmux_env(), errors=errors) is not None
        if not ok:
            from stoner.channels import redact
            detail = redact(" ".join(errors))[:240]
            return False, f"cmux {args[0]} failed ({tab.id}) {detail}".strip()
    return ok, "" if ok else f"{tab.kind} close failed"
