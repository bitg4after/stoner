"""stoner move --to orca <세션>…: cmux 탭·herdr pane 에서 도는 에이전트 세션을 Orca 터미널로 옮김.

입력을 기다리는 세션만 (작업 중·확인 창·백그라운드 셸·에이전트가 있으면 나중에): 옛 프로세스를 끝내고(SIGTERM) → 같은 폴더에서 Orca 터미널을 열어
`claude --resume <ID>`(Codex 는 `codex resume <ID>`) → 옛 탭을 닫음. 대화는 그대로 이어지고, 새 터미널 기록은
resume 때 hook 이 바꿈 (env_stack·cmux_surface).
"""
import os
import re
import shlex
import signal
import sqlite3
import time
from pathlib import Path

from stoner import adapters, agents, i18n, remote, store, tabs, watchdog
from stoner.proc import run

_EN = {
    "모르는 세션": "unknown session",
    "세션 ID 앞부분이 여러 세션과 맞음": "the ID prefix matches several sessions",
    "프로세스 없음 (이미 끝난 세션)": "no process (the session has already ended)",
    "터미널 세션이 아님": "not a terminal session",
    "옮길 터미널 없음 (cmux·herdr 밖이거나 이미 Orca)": "no terminal to move from (outside cmux/herdr, or already in Orca)",
    "작업 중이거나 확인 창이 열려 있음 — 쉴 때 다시": "working or at a prompt — try again when it is idle",
    "백그라운드 작업(셸·에이전트)이 돌고 있음 — 옮기면 끊김":
        "background work (shells or agents) is running — moving would cut it off",
    "Orca 에 등록된 worktree·폴더 없음: {cwd}": "no Orca worktree or folder contains {cwd}",
    "옮길 수 있음: {src} → Orca {wt} · {cmd}": "can move: {src} → Orca {wt} · {cmd}",
    "옛 프로세스가 안 끝남 (Orca 에 안 띄움)": "the old process did not exit (nothing opened in Orca)",
    "Orca 터미널 열기 실패 (대화는 {cmd} 로 다시 열기)": "opening the Orca terminal failed (reopen with {cmd})",
    "옮김: {src} → Orca {handle}": "moved: {src} → Orca {handle}",
    " (옛 탭 닫기 실패)": " (closing the old tab failed)",
}
t = i18n.translator(_EN)

NON_TERMINAL = ("app-server", "stream-json")  # 화면 없이 도는 세션 (백그라운드·SDK)
# Claude 하단 줄의 백그라운드 작업 표시 (예: "← 7 agents", "2 background tasks"). 프로세스를 끝내면 같이 끊김
BACKGROUND = re.compile(r"\b\d+ (?:agents?|background tasks?|shells?)\b")
KEEP_FLAGS = ("--dangerously-skip-permissions",)
KEEP_OPTS = ("--model", "--effort", "--permission-mode")


def resume_cmd(sid: str, agent: str, args: str) -> str:
    """같은 대화를 다시 여는 명령. Claude 는 원래 실행 인자 중 권한·모델 옵션을 이어받음."""
    if agent == "codex":
        return f"codex resume {sid}"
    extra = [f for f in KEEP_FLAGS if f in args.split()]
    for opt in KEEP_OPTS:
        m = re.search(rf"{opt}[ =](\S+)", args)
        if m:
            extra += [opt, m.group(1)]
    return shlex.join(["claude", *extra, "--resume", sid])


def orca_worktree(cwd: str) -> str | None:
    """cwd 를 담은 Orca worktree·폴더 선택자. 가장 가까운 상위 폴더부터 찾음."""
    for p in (Path(cwd), *Path(cwd).parents):
        if run(["orca", "worktree", "show", "--worktree", f"path:{p}"], timeout=10) is not None:
            return f"path:{p}"
    return None


def _ended(pid: int, wait: float = 10.0) -> bool:
    end = time.time() + wait
    while time.time() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.25)
    return False


def move(conn: sqlite3.Connection, ref: str, dry_run: bool = False, live=None) -> tuple[bool, str, str]:
    """(옮겼는지(dry-run 이면 옮길 수 있는지), 세션 이름, 결과 또는 못 옮긴 이유)."""
    sids = tabs.find(conn, ref)
    if len(sids) != 1:
        return False, ref, t("세션 ID 앞부분이 여러 세션과 맞음") if sids else t("모르는 세션")
    sid = sids[0]
    agent, cwd, title = conn.execute("SELECT agent, start_cwd, title FROM agent_session WHERE session_id = ?",
                                     (sid,)).fetchone()
    name = f"{sid[:8]} {title or ''}".strip()
    live = agents.live_sessions() if live is None else live
    pid = store.live_ids(conn, live).get(sid)
    args = run(["ps", "-o", "command=", "-p", str(pid)], timeout=5) if pid else None
    if not args:
        return False, name, t("프로세스 없음 (이미 끝난 세션)")
    if any(m in args for m in NON_TERMINAL):
        return False, name, t("터미널 세션이 아님")
    term = adapters.herdr_terminal(sid) if store.session_in_herdr(conn, sid) else adapters.terminal_of(pid, sid)
    if not term or term.kind == "orca":
        return False, name, t("옮길 터미널 없음 (cmux·herdr 밖이거나 이미 Orca)")
    scr = remote._screen(term)
    if not scr.strip() or any(m in scr for m in remote.DIALOG_MARKS) or any(m in scr.lower() for m in watchdog.BUSY_MARKS):
        return False, name, t("작업 중이거나 확인 창이 열려 있음 — 쉴 때 다시")
    if BACKGROUND.search(scr):
        return False, name, t("백그라운드 작업(셸·에이전트)이 돌고 있음 — 옮기면 끊김")
    wt = orca_worktree(cwd)
    if not wt:
        return False, name, t("Orca 에 등록된 worktree·폴더 없음: {cwd}", cwd=cwd)
    cmd = resume_cmd(sid, agent, args)
    src = f"{term.kind}:{term.id}"
    if dry_run:
        return True, name, t("옮길 수 있음: {src} → Orca {wt} · {cmd}", src=src, wt=wt, cmd=cmd)
    os.kill(pid, signal.SIGTERM)
    if not _ended(pid):
        return False, name, t("옛 프로세스가 안 끝남 (Orca 에 안 띄움)")
    out = run(["orca", "terminal", "create", "--worktree", wt, "--title", (title or sid[:8])[:40],
               "--command", f"cd {shlex.quote(cwd)} && {cmd}", "--json"], timeout=30)
    handle = re.search(r"term_[\w-]+", out or "")
    if not handle:
        return False, name, t("Orca 터미널 열기 실패 (대화는 {cmd} 로 다시 열기)", cmd=cmd)
    text = t("옮김: {src} → Orca {handle}", src=src, handle=handle.group(0))
    return True, name, text + ("" if remote.close(term) else t(" (옛 탭 닫기 실패)"))
