"""stoner clean 이 지우는 worktree 에 붙은 터미널 탭(herdr pane·cmux surface) 찾기·닫기 (`stoner close` 의 tabs.py 와 별개).

붙은 탭 = 셸·프로세스 cwd 가 그 worktree 안이거나, 그 worktree 를 마지막으로 작업한 세션(session_worktree.worked_at)이
그 탭에서 돌고 있음. 닫지 않는 탭: 지금 이 명령을 실행한 탭, 셸·끝난 세션의 에이전트가 아닌 프로세스가 앞에서 도는 탭,
에이전트가 작업 중이거나 권한 요청·질문에 답을 기다리는 탭. (미커밋 변경이 있는 worktree 는 clean 이 지우지 않아 대상에 안 옴)
"""
import json
import os
from pathlib import Path
from typing import NamedTuple

from stoner import adapters, classify, i18n, store
from stoner.proc import run

_EN = {
    "실행 중: {name}": "running: {name}",
    "에이전트 작업 중": "agent working",
    "권한 요청·입력 대기 중": "waiting on a permission prompt or input",
    "지금 이 탭": "this tab",
}
t = i18n.translator(_EN)

SHELLS = {"zsh", "bash", "fish", "sh", "dash", "ksh", "tcsh", "nu", "login"}
# 답을 기다리는 확인 창 (remote.py 의 열린 상태)
OPEN_ASK_STATES = ("recorded", "queued", "forwarded", "sent")


class Tab(NamedTuple):
    kind: str            # 'herdr'(id = pane) | 'cmux'(id = surface)
    id: str
    title: str
    worktree: Path
    skip: str | None     # 닫지 않는 사유. None 이면 닫음


def _is_shell(name: str) -> bool:
    return Path(name.lstrip("-")).name in SHELLS


def _under_any(cwd: str | None, paths: list[Path]) -> Path | None:
    if not cwd:
        return None
    p = Path(cwd)
    return next((w for w in paths if classify.is_under(p, w)), None)


def _sessions(paths: list[Path]) -> tuple[dict[str, Path], dict[int, str], set[str]]:
    """(세션 → 마지막으로 작업한 worktree 가 paths 안이면 그 worktree, pid → 세션, 답을 기다리는 세션)."""
    if not store.db_path().exists():
        return {}, {}, set()
    conn = store.connect()
    rows = conn.execute(
        "SELECT w.session_id, w.worktree_path, s.pid FROM session_worktree w JOIN agent_session s USING (session_id) "
        "WHERE w.worked_at IS NOT NULL AND w.worked_at = "
        "(SELECT MAX(w2.worked_at) FROM session_worktree w2 WHERE w2.session_id = w.session_id)").fetchall()
    asking = {r[0] for r in conn.execute(
        f"SELECT DISTINCT session_id FROM remote_ask WHERE state IN ({','.join('?' * len(OPEN_ASK_STATES))})",
        OPEN_ASK_STATES)}
    conn.close()
    by_session, by_pid = {}, {}
    for sid, path, pid in rows:
        hit = _under_any(path, paths)
        if hit:
            by_session[sid] = hit
            if pid:
                by_pid[pid] = sid
    return by_session, by_pid, asking


# ---------- herdr ----------

def _herdr_json(*args: str) -> dict:
    out = run(["herdr", *args], timeout=5)
    try:
        return json.loads(out).get("result") or {} if out else {}
    except ValueError:
        return {}


def _herdr_tabs(paths: list[Path], sessions: dict[str, Path], asking: set[str]) -> list[Tab]:
    panes = _herdr_json("pane", "list").get("panes") or []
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
        tabs.append(Tab("herdr", p["pane_id"], title, wt, _herdr_skip(p, sid, me, sessions, asking)))
    return tabs


def _herdr_skip(p: dict, sid: str | None, me: str | None, sessions: dict[str, Path], asking: set[str]) -> str | None:
    if p["pane_id"] == me:
        return t("지금 이 탭")
    if sid in asking or p.get("agent_status") == "blocked":
        return t("권한 요청·입력 대기 중")
    if p.get("agent_status") == "working":
        return t("에이전트 작업 중")
    info = _herdr_json("pane", "process-info", "--pane", p["pane_id"]).get("process_info") or {}
    # 끝난 세션의 에이전트(idle/done)는 닫아도 됨. 그 밖에 앞에서 도는 프로세스가 있으면 남김
    agent_ok = sid in sessions and p.get("agent_status") in ("idle", "done")
    agent_names = {p.get("agent"), "claude", "codex", "node"}
    for proc in info.get("foreground_processes") or []:
        name = proc.get("name") or proc.get("argv0") or "?"
        if _is_shell(name) or (agent_ok and Path(name).name in agent_names):
            continue
        return t("실행 중: {name}", name=name)
    return None


# ---------- cmux ----------

def _tty_procs(tty: str) -> list[tuple[int, str, str]]:
    """tty 의 프로세스 (pid, stat, 이름). stat 에 '+' 가 있으면 앞(foreground) 프로세스 그룹."""
    out = run(["ps", "-t", tty, "-o", "pid=,stat=,comm="], timeout=5, check=False) or ""
    procs = []
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit():
            procs.append((int(parts[0]), parts[1], parts[2].strip()))
    return procs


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


def _cmux_tabs(paths: list[Path], by_pid: dict[int, str], sessions: dict[str, Path], asking: set[str]) -> list[Tab]:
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
    for win in data.get("windows") or []:
        for ws in win.get("workspaces") or []:
            for pane in ws.get("panes") or []:
                for s in pane.get("surfaces") or []:
                    tty = s.get("tty")
                    if not tty or not s.get("id"):  # tty 없는 탭(--command 로 띄운 것 등)은 무엇이 도는지 몰라 건드리지 않음
                        continue
                    procs = _tty_procs(tty)
                    sid = next((by_pid[pid] for pid, _, _ in procs if pid in by_pid), None)
                    cwds = _cwds([pid for pid, _, _ in procs])
                    wt = sessions.get(sid) or next(filter(None, (_under_any(c, paths) for c in cwds.values())), None)
                    if not wt:
                        continue
                    tabs.append(Tab("cmux", s["id"], s.get("title") or "", wt,
                                    _cmux_skip(s["id"], tty, procs, sid, me_tty, me_surface, asking, by_pid)))
    return tabs


def _cmux_skip(surface: str, tty: str, procs: list[tuple[int, str, str]], sid: str | None, me_tty: str,
               me_surface: str | None, asking: set[str], by_pid: dict[int, str]) -> str | None:
    if surface == me_surface or (me_tty and tty == me_tty):
        return t("지금 이 탭")
    if sid in asking:
        return t("권한 요청·입력 대기 중")
    for pid, stat, name in procs:
        if "+" not in stat or _is_shell(name) or pid in by_pid:  # 끝난 세션의 에이전트 프로세스는 닫아도 됨
            continue
        return t("실행 중: {name}", name=Path(name).name)
    return None


# ---------- 공개 ----------

def find(paths: list[Path]) -> list[Tab]:
    """paths(지우는 worktree)에 붙은 탭. herdr·cmux 가 없으면 빈 목록."""
    if not paths:
        return []
    sessions, by_pid, asking = _sessions(paths)
    return _herdr_tabs(paths, sessions, asking) + _cmux_tabs(paths, by_pid, sessions, asking)


def close(tab: Tab) -> tuple[bool, str]:
    if tab.kind == "herdr":
        ok = run(["herdr", "pane", "close", tab.id], timeout=10) is not None
    else:
        exe = adapters.cmux_cli()
        ok = bool(exe) and run([exe, "close-surface", "--surface", tab.id], timeout=10,
                               env=adapters._cmux_env()) is not None
    return ok, "" if ok else f"{tab.kind} close failed"
