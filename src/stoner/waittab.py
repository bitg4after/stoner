"""사용자 응답을 기다리는 탭을 눈에 띄게 옮김 (권한 확인·질문 창).

기록: hook-notify(PermissionRequest · Notification permission_prompt·elicitation_dialog)가 session_wait 에 남김.
지움: 그 세션의 다음 프롬프트·도구 실행·Stop·세션 끝 (hook.py, Rust stoner-hook 은 기록이 있으면 Python 에 넘김).
할 일표(tasks.py)는 session_wait 를 보고 그 세션의 할 일을 '사용자 응답 대기' 로 보임.

탭 옮기기 (wait_tab=on, 기본):
  - cmux: 그 탭(surface)을 'stoner-wait' workspace(wait_workspace)로 옮기고 원래 workspace·순서를 기억해 두었다가 되돌림.
    탭이 그 workspace 에 하나뿐이면 옮기지 않고 탭 제목 앞에 ⏳ (옮기면 빈 workspace 가 남음).
    사용자가 지금 보고 있는 탭(선택된 workspace 의 보이는 탭)은 건드리지 않음
  - herdr: pane 이름 앞에 ⏳ (지울 때 이름을 지움)
  - 그 밖의 터미널: 그 세션 tty 에 창 제목(OSC 2)을 ⏳ 붙여 씀, 지울 때 세션 제목으로 되돌림
어디서든 실패는 무시함 (hook 을 막거나 세션을 실패시키지 않음). cmux 가 없으면 다른 방법으로 넘어감.
"""
import json
import os
import re
import sqlite3
import time

from stoner import adapters, i18n, store
from stoner.proc import run

_EN = {
    "off 면 사용자 응답을 기다리는 탭을 옮기거나 제목에 ⏳ 를 붙이지 않음 (기본 on)":
        "off: do not move tabs waiting for the user or prefix their title with ⏳ (default on)",
    "사용자 응답을 기다리는 cmux 탭을 모을 workspace 이름 (기본 stoner-wait)":
        "name of the cmux workspace that collects tabs waiting for the user (default stoner-wait)",
}
t = i18n.translator(_EN)

ENABLED = "wait_tab"
WORKSPACE = "wait_workspace"
DEFAULT_WORKSPACE = "stoner-wait"
SETTINGS = {ENABLED: ("on", "off 면 사용자 응답을 기다리는 탭을 옮기거나 제목에 ⏳ 를 붙이지 않음 (기본 on)"),
            WORKSPACE: (DEFAULT_WORKSPACE, "사용자 응답을 기다리는 cmux 탭을 모을 workspace 이름 (기본 stoner-wait)")}
PREFIX = "⏳ "
CLEAR_EVENTS = ("UserPromptSubmit", "PostToolUse", "PostToolUseFailure", "Stop", "SessionEnd")
TIMEOUT = 3


def enabled(conn) -> bool:
    return store.get_setting(conn, ENABLED, "on").strip().lower() not in ("off", "0", "false", "no")


def waiting(conn, session_id: str) -> bool:
    return conn.execute("SELECT 1 FROM session_wait WHERE session_id = ?", (session_id,)).fetchone() is not None


# ---------- 기록·지움 ----------

def mark(conn: sqlite3.Connection, session_id: str, reason: str, now: float) -> bool:
    """기다림 기록 + 탭 옮기기. 이미 기록돼 있으면 아무것도 안 함 (False)."""
    with conn:
        cur = conn.execute("INSERT OR IGNORE INTO session_wait (session_id, since, reason) VALUES (?, ?, ?)",
                           (session_id, now, reason))
    if not cur.rowcount:
        return False
    if enabled(conn):
        _safe(lambda: _move(conn, session_id))
    return True


def clear(conn: sqlite3.Connection, session_id: str) -> bool:
    """기록을 지우고 옮긴 탭을 되돌림. 기록이 없으면 False."""
    row = conn.execute("SELECT mode, target, origin, origin_index, old_title FROM session_wait WHERE session_id = ?",
                       (session_id,)).fetchone()
    if not row:
        return False
    with conn:
        conn.execute("DELETE FROM session_wait WHERE session_id = ?", (session_id,))
    mode, target, origin, index, old_title = row
    if mode and target:
        _safe(lambda: _restore(conn, session_id, mode, target, origin, index, old_title))
    return True


def _safe(fn) -> None:
    try:
        fn()
    except Exception:
        import traceback
        from stoner.channels import redact
        try:
            log = store.db_path().parent / "hook-errors.log"
            with log.open("a") as f:
                f.write(redact(f"{time.strftime('%F %T')} waittab\n{traceback.format_exc()}\n"))
        except OSError:
            pass


def _record(conn, session_id: str, mode: str, target: str | None, origin: str | None = None,
            index: int | None = None, old_title: str | None = None) -> None:
    """옮기기 전에 되돌릴 정보를 먼저 남김 (옮기는 중에 hook 이 끊겨도 되돌릴 수 있게)."""
    with conn:
        conn.execute("UPDATE session_wait SET mode = ?, target = ?, origin = ?, origin_index = ?, old_title = ? "
                     "WHERE session_id = ?", (mode, target, origin, index, old_title, session_id))


def _session(conn, session_id: str) -> tuple[int | None, str | None]:
    row = conn.execute("SELECT pid, title FROM agent_session WHERE session_id = ?", (session_id,)).fetchone()
    return (row[0], row[1]) if row else (None, None)


def _move(conn, session_id: str) -> None:
    pid, title = _session(conn, session_id)
    term = adapters.terminal_of(pid, session_id)
    if term and term.kind == "cmux":
        _cmux_move(conn, session_id, term.id)
    elif term and term.kind == "herdr":
        label = PREFIX + (title or session_id[:8])
        _record(conn, session_id, "herdr-title", term.id)
        run(["herdr", "pane", "rename", term.id, label], timeout=TIMEOUT)
    elif term is None and (tty := _tty(pid)):
        _record(conn, session_id, "tty-title", tty, old_title=title or "")
        _write_title(tty, PREFIX + (title or session_id[:8]))
    else:
        _record(conn, session_id, "none", None)


def _restore(conn, session_id: str, mode: str, target: str, origin: str | None, index: int | None,
             old_title: str | None) -> None:
    if mode == "cmux-move":
        _cmux_back(conn, target, origin, index, old_title)
    elif mode == "cmux-title":
        exe = adapters.cmux_cli()
        if exe:
            args = ["rename-tab", "--surface", target, "--", old_title] if old_title else \
                ["tab-action", "--tab", target, "--action", "clear-name"]
            run([exe, *args], timeout=TIMEOUT, env=adapters._cmux_env())
    elif mode == "herdr-title":
        run(["herdr", "pane", "rename", target, "--clear"], timeout=TIMEOUT)
    elif mode == "tty-title":
        _write_title(target, old_title or "")


# ---------- cmux ----------

def _cmux(exe: str, *args: str) -> str | None:
    return run([exe, *args], timeout=TIMEOUT, env=adapters._cmux_env())


def _tree(exe: str) -> list[dict]:
    """[{workspace dict + window}] (cmux tree --json)."""
    out = _cmux(exe, "--json", "--id-format", "both", "tree", "--all")
    try:
        data = json.loads(out) if out else {}
    except ValueError:
        return []
    return [{**ws, "window": win.get("id")} for win in data.get("windows") or [] for ws in win.get("workspaces") or []]


def _surfaces(ws: dict) -> list[dict]:
    return [s for pane in ws.get("panes") or [] for s in pane.get("surfaces") or []]


def locate(workspaces: list[dict], surface: str) -> tuple[dict, dict] | None:
    for ws in workspaces:
        for s in _surfaces(ws):
            if s.get("id") == surface:
                return ws, s
    return None


def wait_workspace(conn) -> str:
    return store.get_setting(conn, WORKSPACE, DEFAULT_WORKSPACE).strip() or DEFAULT_WORKSPACE


def _cmux_move(conn, session_id: str, surface: str) -> None:
    exe = adapters.cmux_cli()
    workspaces = _tree(exe) if exe else []
    found = locate(workspaces, surface)
    if not found:
        _record(conn, session_id, "none", None)
        return
    ws, s = found
    name = wait_workspace(conn)
    if ws.get("title") == name or (ws.get("selected") and s.get("selected_in_pane")):
        _record(conn, session_id, "none", None)  # 이미 모아 둔 곳이거나 사용자가 보고 있는 탭
        return
    if len(_surfaces(ws)) <= 1:
        old = s.get("title") or ""
        _record(conn, session_id, "cmux-title", surface, old_title=old)
        _cmux(exe, "rename-tab", "--surface", surface, "--", PREFIX + (old or session_id[:8]))
        return
    index = s.get("index_in_pane", s.get("index"))
    _record(conn, session_id, "cmux-move", surface, origin=ws.get("id"), index=index, old_title=ws.get("title"))
    target = next((w for w in workspaces if w.get("title") == name), None)
    if target:
        _cmux(exe, "move-surface", "--surface", surface, "--workspace", target["id"], "--focus", "false")
    else:
        _cmux(exe, "move-tab-to-new-workspace", "--surface", surface, "--title", name, "--focus", "false")


def _cmux_back(conn, surface: str, origin: str | None, index: int | None, origin_title: str | None) -> None:
    exe = adapters.cmux_cli()
    if not exe:
        return
    workspaces = _tree(exe)
    found = locate(workspaces, surface)
    if not found:
        return  # 탭이 닫힘
    here, _ = found
    name = wait_workspace(conn)
    if here.get("title") != name:
        return  # 사용자가 이미 다른 데로 옮김
    if origin and any(w.get("id") == origin for w in workspaces):
        args = ["move-surface", "--surface", surface, "--workspace", origin, "--focus", "false"]
        if index is not None:
            args += ["--index", str(index)]
        _cmux(exe, *args)
    else:  # 원래 workspace 가 없어짐 → 같은 이름으로 새로
        _cmux(exe, "move-tab-to-new-workspace", "--surface", surface, "--title", origin_title or "stoner", "--focus", "false")
    now_tree = _tree(exe)
    after = locate(now_tree, surface)
    left = next((w for w in now_tree if w.get("id") == here.get("id")), None)
    if after and after[0].get("id") != here.get("id") and left is not None and not _surfaces(left):
        _cmux(exe, "close-workspace", "--workspace", here["id"])  # 비었으면 정리 (실행 중 프로세스가 있으면 cmux 가 거부)


# ---------- 그 밖의 터미널: 창 제목 ----------

TTY_RE = re.compile(r"/dev/(ttys\d+|pts/\d+)")


def _tty(pid: int | None) -> str | None:
    if not pid:
        return None
    tty = (run(["ps", "-o", "tty=", "-p", str(pid)], timeout=TIMEOUT) or "").strip()
    path = f"/dev/{tty}"
    return path if TTY_RE.fullmatch(path) else None


def _write_title(tty: str, title: str) -> None:
    if not TTY_RE.fullmatch(tty):  # DB 값이라 터미널 장치 경로만 (다른 파일에 쓰지 않게)
        return
    clean = "".join(ch for ch in title if ch >= " " and ch != "\x7f")[:120]
    fd = os.open(tty, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        os.write(fd, f"\x1b]2;{clean}\x07".encode())
    finally:
        os.close(fd)
