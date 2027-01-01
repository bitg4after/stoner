"""herdr 서버가 다시 켜졌을 때 stoner 가 띄운 세션(작업 세션·디스패처)을 처음 띄운 옵션으로 되살림 (`stoner resume-tab`).

herdr 가 스스로 하는 재개는 `claude --resume <ID>` 뿐이라 모델·추론 강도·권한 모드가 빠지고, Codex 는 공유 데몬의 hook 이 데몬을 처음 띄운
탭의 환경으로 돌아 모든 대화가 그 탭 것으로 보고됨 (마지막 하나만, 엉뚱한 탭에서 살아남). 그래서 세션이 등록되면 listen 이 그 세션이 실제로 도는
탭에 재개 명령을 맡김. 맡긴 명령은 herdr 자신의 재개보다 먼저 쓰이고, 에이전트가 끝나면 herdr 가 지움 (0.9.5 에서 확인).

권한: herdr 에는 세션 ID 만 맡기고 옵션은 재개할 때 stoner 가 정함. 권한 확인 생략은 처음에 생략으로 띄웠고(spawned_work.options) **지금도** 그 폴더가
승인된 권한 생략 폴더이고 보호 표시가 없을 때만. 기록을 못 읽으면 생략 없이 기본 옵션으로, 기록이 아예 없으면 되살리지 않음.
디스패처는 아직 역할을 맡고 있을 때만 되살림 → 그새 새 디스패처가 떴으면 옛 디스패처가 함께 돌지 않음.
- 세션이 이 명령을 불러 넓힐 수 있나: 에이전트의 셸에서는 거절함 (guard_exception.blocker: 표지 변수·터미널 아님)
- 기록만 고쳐 넓힐 수 있나: 승인된 폴더 밖에서는 안 됨. 승인된 폴더 안에서는 기록을 고치면 생략으로 되살아날 수 있음. DB 를 쓸 수 있으면 폴더 승인
  기록도 고칠 수 있어(store.approve_setting 은 같은 DB) 새 작업 세션을 띄울 때와 같은 한계이고, 세션의 DB 접근은 guard 가 막음"""
import json
import os
import re
import sqlite3
from pathlib import Path

from stoner import agents, guard_exception, i18n, store
from stoner.proc import run as run_tool

_EN = {
    "herdr 탭에서만 씀 (herdr 가 다시 켜질 때 부름)": "only for herdr tabs (herdr calls it after a restart)",
    "stoner 가 띄운 세션이 아님: {sid}": "not a session stoner launched: {sid}",
    "다른 세션이 디스패처를 맡아 되살리지 않음": "another session is the dispatcher now, so it is not resumed",
    "stoner 가 닫은 세션이라 되살리지 않음": "stoner closed this session, so it is not resumed",
    "다른 세션이 일을 이어받아 되살리지 않음": "another session took over its work, so it is not resumed",
    "이미 실행 중이거나 확인할 수 없어 되살리지 않음": "it is running already or that cannot be checked, so it is not resumed",
    "작업 폴더가 없어 되살리지 않음: {cwd}": "its folder is missing, so it is not resumed: {cwd}",
}
t = i18n.translator(_EN)

SOURCE = "stoner"
_PANE = re.compile(r"(?m)^# pane (\S+)$")


def options(profile) -> str:
    """spawned_work.options 에 남길 기동 옵션."""
    return json.dumps({"engine": profile.engine, "model": profile.model, "effort": profile.effort, "bypass": profile.bypass})


def pane_of(script: Path) -> str | None:
    """시작된 실행 파일(ingress.write_launcher)에 적힌 herdr pane. herdr 밖이면 None."""
    try:
        found = _PANE.findall(script.read_text(errors="replace"))
    except OSError:
        return None
    return found[-1] if found else None


def mark(conn: sqlite3.Connection, sid: str, pane: str) -> bool:
    """그 탭에 재개 명령을 맡김. herdr 가 아직 에이전트를 못 알아봤으면 거절함 → False (다음 회차에 다시)."""
    row = conn.execute("SELECT s.agent FROM agent_session s WHERE s.session_id = ?1 AND EXISTS (SELECT 1 FROM spawned_work w "
                       "WHERE w.session_id = ?1 AND w.closed_at IS NULL UNION ALL SELECT 1 FROM spawned_session d "
                       "WHERE d.session_id = ?1 AND d.closed_at IS NULL)", (sid,)).fetchone()
    if not row:
        return True  # 맡길 것이 없음
    return run_tool(["herdr", "pane", "report-agent-session", pane, "--source", SOURCE, "--agent", row[0], "--agent-session-id", sid,
                     "--", "stoner", "resume-tab", sid], timeout=5) is not None


def _profile(conn, sid: str, engine: str, raw: str | None, cwd: Path):
    from stoner import ingress
    try:
        kept = json.loads(raw or "")
        if kept["engine"] != engine:
            raise ValueError
        profile = ingress.LaunchProfile(engine, kept["model"], effort=kept["effort"])
    except (ValueError, KeyError, TypeError):
        return ingress.LaunchProfile(engine)
    bypass = (kept.get("bypass") is True and ingress.worker_bypass(conn, cwd, requested=True)
              and not conn.execute("SELECT 1 FROM session_guard WHERE session_id = ?", (sid,)).fetchone())
    return ingress.LaunchProfile(engine, profile.model, effort=profile.effort, bypass=bypass)


def _running(sid: str, agent: str, pid: int | None) -> bool:
    """Codex 는 데몬이 대화를 계속 쥐고 있을 수 있고 `codex resume` 이 거기에 다시 붙으므로 보지 않음."""
    if agent != "claude":
        return False
    skipped: list = []
    live = agents._claude_live(skipped)
    return store._alive(pid) or bool(skipped) or sid in (live or {})


def plan(conn: sqlite3.Connection, key: str) -> tuple[str, Path, list[str]]:
    """(세션 ID, 작업 폴더, 실행할 명령). 되살리면 안 되면 ValueError."""
    from stoner import ingress
    sid = store.resolve_session(conn, key)
    worker = True
    row = conn.execute("SELECT w.options, w.cwd, w.closed_at, w.title, s.agent, s.pid FROM spawned_work w "
                       "JOIN agent_session s USING (session_id) WHERE w.session_id = ?", (sid,)).fetchone()
    if not row:
        worker = False
        row = conn.execute("SELECT NULL, s.start_cwd, d.closed_at, NULL, s.agent, s.pid FROM spawned_session d "
                           "JOIN agent_session s USING (session_id) WHERE d.session_id = ?", (sid,)).fetchone()
    if not row or row[4] not in ("claude", "codex"):
        raise ValueError(t("stoner 가 띄운 세션이 아님: {sid}", sid=key[:36]))
    role = ingress.get_role(conn)
    if not worker and (not role or store.resolve_session(conn, role.session_id) != sid):
        raise ValueError(t("다른 세션이 디스패처를 맡아 되살리지 않음"))
    raw, cwd, closed_at, title, agent, pid = row
    if closed_at is not None:
        raise ValueError(t("stoner 가 닫은 세션이라 되살리지 않음"))
    if conn.execute("SELECT 1 FROM assignment mine JOIN assignment later ON later.task_id = mine.task_id AND later.epoch > mine.epoch "
                    "AND later.session_id <> mine.session_id WHERE mine.session_id = ?1 AND NOT EXISTS (SELECT 1 FROM assignment a "
                    "WHERE a.session_id = ?1 AND a.ended_at IS NULL)", (sid,)).fetchone():
        raise ValueError(t("다른 세션이 일을 이어받아 되살리지 않음"))
    if _running(sid, agent, pid):
        raise ValueError(t("이미 실행 중이거나 확인할 수 없어 되살리지 않음"))
    path = Path(cwd or "")
    if not cwd or not path.is_dir():
        raise ValueError(t("작업 폴더가 없어 되살리지 않음: {cwd}", cwd=cwd or "-"))
    # 디스패처는 늘 엔진의 기본 옵션으로 띄움 (ingress.dispatcher_launch_profile)
    profile = _profile(conn, sid, agent, raw, path) if worker else ingress.LaunchProfile(agent)
    return sid, path, profile.argv(sid, "", title, absolute=True, worker=worker, resume=True)


def run(conn: sqlite3.Connection, key: str) -> None:
    """이 탭에서 그 세션을 되살림 (성공하면 돌아오지 않음)."""
    from stoner import ingress
    if why := guard_exception.blocker():
        raise ValueError(why)
    pane = os.environ.get("HERDR_PANE_ID")
    if os.environ.get("HERDR_ENV") != "1" or not pane:
        raise ValueError(t("herdr 탭에서만 씀 (herdr 가 다시 켜질 때 부름)"))
    sid, cwd, argv = plan(conn, key)
    conn.close()
    begun = ingress.launcher_path(sid)
    begun = begun.with_name(f"{begun.name}.{os.getpid()}")  # listen 이 이 탭에 재개 명령을 다시 맡기게 (launchcheck)
    begun.parent.mkdir(parents=True, exist_ok=True)
    begun.write_text(f"# pane {pane}\n")
    os.chdir(cwd)
    os.execvp(argv[0], argv)
