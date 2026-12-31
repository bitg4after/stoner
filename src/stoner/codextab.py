"""Codex 세션을 보여 주는 탭이 있는지 (open · gone · unknown).

탭을 닫아도 Codex 대화는 끝나지 않음: 여러 대화가 같이 쓰는 데몬(`codex app-server`)이 `codex queue --resume` 로 다시 이어서,
권한 확인에 멈추면 사용자가 답할 화면이 없음. 데몬의 hook 은 데몬을 처음 띄운 pane 의 환경을 물려받아, 세션 위치도 그 pane 으로
잘못 기록됨 → 기록된 위치와 herdr 의 세션 표시는 탭이 있다는 근거로 쓰지 않음.

gone 은 모두 확인된 때만. 하나라도 못 읽거나 애매하면 unknown (부르는 쪽은 탭이 있는 것처럼 다룸):
- cmux 탭 목록·프로세스 목록·Codex 가 연 대화 목록을 읽음
- 그 대화를 연 Codex 화면(터미널에서 도는 codex)이 없고, 어느 대화를 보이는지 모르는 화면도 없음
- 대화를 연 프로세스가 없거나 데몬임 (데스크톱 앱이면 앱에 보일 수 있음)
- 세션 ID 가 제목에 든 탭이 없고, 데몬이 연 대화가 아니면 기록된 탭도 목록에 없음 (쉬는 탭은 프로세스가 없을 수 있음)
- stoner 가 그 탭을 닫았음 (spawned_work.closed_at). 기록된 탭이 사라진 것은 근거가 못 됨: 데몬에 붙은 화면에서 /new·fork 로
  연 대화에는 데몬을 처음 띄운 탭이 기록되고, 화면의 명령에는 앞 대화의 ID 만 남음"""
import re
import time
from functools import cached_property
from typing import NamedTuple

from stoner import adapters, i18n, store
from stoner.proc import run

_EN = {
    "받는 세션 {name} 은 stoner 가 탭을 닫은 Codex 세션이라 깨우지 않음 (깨우면 보이는 탭 없이 돌다 권한 확인에서 멈춤). "
    "새 세션에 넘기기: --to new · 탭 다시 열기: {cmd}":
        "The recipient {name} is a Codex session whose tab stoner closed, so it is not woken (it would run without a visible "
        "tab and stop at a permission prompt). Hand off to a new session: --to new · reopen the tab: {cmd}",
}
t = i18n.translator(_EN)

OPEN, GONE, UNKNOWN = "open", "gone", "unknown"
KEEP_SEC = 30.0  # 깨우기 판정(closed)을 다시 확인하기까지. 못 받은 메시지가 있으면 listen 이 몇 초마다 물음
_CODEX = re.compile(r"(?:^|/)codex(?:\s|$)")
_THREAD = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
_closed: dict[str, tuple[float, bool]] = {}


class Tab(NamedTuple):
    state: str
    place: str = ""  # 'workspace › 탭 제목' (모르면 빈 글자)


def reset() -> None:
    _closed.clear()


def _processes() -> list[tuple[int, int, str, str]] | None:
    """(pid, 부모 pid, tty, 명령). 못 읽으면 None."""
    out = run(["ps", "-axww", "-o", "pid=,ppid=,tty=,command="], timeout=5)
    rows = [line.split(None, 3) for line in (out or "").splitlines()]
    return [(int(r[0]), int(r[1]), r[2], r[3]) for r in rows if len(r) == 4 and r[0].isdigit() and r[1].isdigit()] or None


class Looks:
    """한 번의 판정에서 나눠 쓰는 조회 결과 (필요할 때 한 번만 읽음)."""

    @cached_property
    def tree(self) -> list[dict]:
        from stoner import waittab
        exe = adapters.cmux_cli()
        return waittab._tree(exe) if exe else []

    def surfaces(self) -> list[dict]:
        from stoner import waittab
        return [s for ws in self.tree for s in waittab._surfaces(ws)]

    @cached_property
    def processes(self) -> list[tuple[int, int, str, str]] | None:
        return _processes()

    @cached_property
    def live(self):
        from stoner import agents
        return agents.live_sessions()

    @cached_property
    def screens(self) -> dict[int, str]:
        """터미널에서 도는 codex 화면 (pid → 명령). codex 를 띄운 실행기(부모)는 뺌."""
        found = {pid: (parent, command) for pid, parent, tty, command in self.processes or ()
                 if not tty.startswith("?") and _CODEX.search(command)}
        parents = {parent for parent, _ in found.values()}
        return {pid: command for pid, (_, command) in found.items() if pid not in parents}

    def place(self, term: adapters.Term | None) -> str:
        """사용자가 그 탭을 찾을 이름. 모르면 빈 글자."""
        from stoner import waittab
        if term and term.kind == "cmux" and (found := waittab.locate(self.tree, term.id)):
            return " › ".join(x for x in (found[0].get("title"), found[1].get("title")) if x)
        if term and term.kind == "herdr":
            info = next((a for a in adapters.herdr_agents().values() if a.get("pane_id") == term.id), {})
            return " › ".join(["herdr", info.get("terminal_title_stripped") or info.get("name") or term.id])
        return ""


def look(conn, sid: str, looks: Looks | None = None) -> Tab:
    looks = looks or Looks()
    row = conn.execute("SELECT s.pid, s.cmux_surface, w.closed_at FROM agent_session s LEFT JOIN spawned_work w USING (session_id) "
                       "WHERE s.session_id = ? AND s.agent = 'codex'", (sid,)).fetchone()
    if not row or not looks.tree or not looks.processes or "codex" not in looks.live.agents:
        return Tab(UNKNOWN)
    pid, recorded, closed_at = row
    holder = looks.live.pids.get(sid)
    named = [p for p, command in looks.screens.items() if sid in command]
    shown = [p for p in dict.fromkeys((holder, *named, pid)) if p in looks.screens]
    if shown:
        surface = next(filter(None, (adapters.cmux_surface_of(p, looks.surfaces) for p in shown)), None)
        return Tab(OPEN, looks.place(adapters.Term("cmux", surface) if surface else None))
    holders = set(looks.live.pids.values())
    if any(p not in holders and not _THREAD.search(command) for p, command in looks.screens.items()):
        return Tab(UNKNOWN)  # 데몬에 붙은 화면인데 어느 대화인지 모름
    if holder is not None and not any(p == holder and " app-server" in command and "--listen" in command
                                      for p, _, _, command in looks.processes):
        return Tab(UNKNOWN)
    if holder is not None:
        recorded = None  # 데몬의 hook 이 물려받은 값
    if any(recorded and s.get("id") == recorded or sid[:8] in (s.get("title") or "") for s in looks.surfaces()):
        return Tab(UNKNOWN)
    return Tab(GONE if closed_at else UNKNOWN)


def closed(conn, sid: str) -> bool:
    """stoner 가 탭을 닫았고 다시 열리지 않은 Codex 작업 세션인지 (깨우면 보이지 않게 돎)."""
    if not conn.execute("SELECT 1 FROM spawned_work w JOIN agent_session s USING (session_id) WHERE w.session_id = ? "
                        "AND w.closed_at IS NOT NULL AND s.agent = 'codex'", (sid,)).fetchone():
        return False
    at, value = _closed.get(sid, (None, False))
    if at is None or time.monotonic() - at >= KEEP_SEC:
        value = look(conn, sid).state == GONE
        _closed[sid] = (time.monotonic(), value)
    return value


def send_notice(conn, kind: str, to_type: str, to_value: str | None) -> str | None:
    """handoff 를 보낸 쪽에 바로 알릴 글: 받는 세션을 깨우지 않음. 해당 없으면 None."""
    if kind != "handoff" or to_type != "session" or not to_value:
        return None
    sid = store.resolve_session(conn, store.expand_session(conn, to_value))
    if not closed(conn, sid):
        return None
    from stoner import remote, tabs
    return t("받는 세션 {name} 은 stoner 가 탭을 닫은 Codex 세션이라 깨우지 않음 (깨우면 보이는 탭 없이 돌다 권한 확인에서 멈춤). "
             "새 세션에 넘기기: --to new · 탭 다시 열기: {cmd}", name=remote._name(conn, sid), cmd=tabs.reopen(conn, sid))
