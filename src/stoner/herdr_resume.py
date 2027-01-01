"""herdr 서버가 다시 켜졌을 때 stoner 가 띄운 세션(작업 세션·디스패처)을 처음 띄운 옵션으로 되살림 (`stoner resume-tab`).

herdr 가 스스로 하는 재개는 `claude --resume <ID>` 뿐이라 모델·추론 강도·권한 모드가 빠지고, Codex 는 공유 데몬의 hook 이 데몬을 처음 띄운
탭의 환경으로 돌아 모든 대화가 그 탭 것으로 보고됨 (마지막 하나만, 엉뚱한 탭에서 살아남). 그래서 세션이 등록되면 listen 이 그 세션이 실제로 도는
탭에 재개 명령을 맡김. 맡긴 명령은 herdr 자신의 재개보다 먼저 쓰이고, 에이전트가 끝나면 herdr 가 지움 (0.9.5 에서 확인).

권한: herdr 에는 세션 ID 만 맡기고 옵션은 재개할 때 stoner 가 정함. 권한 확인 생략은 처음에 생략으로 띄웠고(spawned_work.options) **지금도** 그 폴더가
승인된 권한 생략 폴더이고 보호 표시가 없을 때만. 기록을 못 읽으면 생략 없이 기본 옵션으로, 기록이 아예 없으면 되살리지 않음.
Codex 는 대화에 저장된 승인 정책을 재개 때 이어받으므로 생략하지 않을 때는 확인하는 정책을 명시함. 데몬이 이미 쥔 대화는 턴이 돌거나 다른 화면이
붙어 있으면 명시한 값을 무시함(codex 0.180.0 소스 thread_processor.rs: resume_running_thread) → 그때는 되살리지 않고 알림.
한 대화를 둘이 열지 않게: 되살리는 프로세스가 차례를 적어 두고(claim), 옛 프로세스·다른 탭·사람이 띄운 데몬이 쥐고 있으면 되살리지 않음.
디스패처는 아직 역할을 맡고 있을 때만 되살림 → 그새 새 디스패처가 떴으면 옛 디스패처가 함께 돌지 않음.
- 세션이 이 명령을 불러 넓힐 수 있나: 에이전트의 셸에서는 거절함 (guard_exception.blocker: 표지 변수·터미널 아님)
- 기록만 고쳐 넓힐 수 있나: 승인된 폴더 밖에서는 안 됨. 승인된 폴더 안에서는 기록을 고치면 생략으로 되살아날 수 있음. DB 를 쓸 수 있으면 폴더 승인
  기록도 고칠 수 있어(store.approve_setting 은 같은 DB) 새 작업 세션을 띄울 때와 같은 한계이고, 세션의 DB 접근은 guard 가 막음"""
import json
import os
import re
import sqlite3
import time
from pathlib import Path

from stoner import agents, guard_exception, i18n, proc, store
from stoner.proc import run as run_tool

_EN = {
    "herdr 탭에서만 씀 (herdr 가 다시 켜질 때 부름)": "only for herdr tabs (herdr calls it after a restart)",
    "stoner 가 띄운 세션이 아님: {sid}": "not a session stoner launched: {sid}",
    "다른 세션이 디스패처를 맡아 되살리지 않음": "another session is the dispatcher now, so it is not resumed",
    "stoner 가 닫은 세션이라 되살리지 않음": "stoner closed this session, so it is not resumed",
    "다른 세션이 일을 이어받아 되살리지 않음": "another session took over its work, so it is not resumed",
    "맡은 일이 모두 끝난 세션이라 되살리지 않음": "all of its work is finished, so it is not resumed",
    "다른 탭이 이 세션을 되살리고 있거나 이미 되살림": "another tab is resuming this session or already did",
    "이미 실행 중이거나 확인할 수 없어 되살리지 않음": "it is running already or that cannot be checked, so it is not resumed",
    "stoner 가 띄우지 않은 Codex 데몬이 이 대화를 열고 있어 되살리지 않음":
        "a Codex daemon that stoner did not start has this conversation open, so it is not resumed",
    "권한 확인 없이 돌던 대화를 Codex 데몬이 아직 열고 있어, 확인을 다시 켤 수 있는지 몰라 되살리지 않음":
        "a Codex daemon still has this conversation open without permission prompts and may ignore turning them back on, so it is not resumed",
    "⚠️ herdr 가 다시 켜졌지만 세션 {name} 을 되살리지 않음: {why}": "⚠️ herdr restarted but session {name} was not resumed: {why}",
    "이어서 쓰려면: {cmd}": "To continue it: {cmd}",
    "Codex 데몬이 이 대화를 놓은 뒤에 쓸 것 (다른 화면을 모두 닫고 1분쯤 뒤). 그 전에는 확인 없이 돌 수 있음":
        "Use it after the Codex daemon lets go of this conversation (about a minute after every other view is closed). Before that it may run without prompts",
    "작업 폴더가 없어 되살리지 않음: {cwd}": "its folder is missing, so it is not resumed: {cwd}",
}
t = i18n.translator(_EN)

SOURCE = "stoner"
CLAIM_KIND = "herdr-resume"  # watchdog 기록: ref=세션, tried=되살린 프로세스의 "pid 시작시각" (exec 라 에이전트와 같음)
WAIT_SEC = 10.0              # 옛 프로세스가 마저 끝나기를 기다림
_CODEX = re.compile(r"(?:^|[\s/])codex(?=\s)")
_DAEMON = re.compile(r"^\S*codex\s+(?:-\S+\s+\S+\s+)*app-server(?:\s|$)")  # 지시문에 든 글자와 헷갈리지 않게 첫 명령만
_OURS = re.compile(r"(?:^|\s)STONER_LAUNCH_ID=")


class NotResumed(ValueError):
    """되살리지 않았고 이어서 쓸 사람이 있을 수 있음 → dispatcher 에 까닭과 여는 명령을 알림."""


class StillOpen(NotResumed):
    """대화가 다른 곳에 열려 있거나 그럴 수 있음 → 여는 명령을 알리면 같은 대화가 둘이 되므로 까닭만 알림."""

_PANE = re.compile(r"(?:\A|\n)# pane (\S+)\n\Z")  # 늘 맨 끝에 덧붙음 (할 일 본문에 든 같은 모양의 줄은 아님)


def options(profile) -> str:
    """spawned_work.options 에 남길 기동 옵션."""
    return json.dumps({"engine": profile.engine, "model": profile.model, "effort": profile.effort, "bypass": profile.bypass})


def pane_of(script: Path) -> str | None:
    """시작된 실행 파일(ingress.write_launcher)에 적힌 herdr pane. herdr 밖이면 None."""
    try:
        found = _PANE.search(script.read_text(errors="replace"))
    except OSError:
        return None
    return found and found[1]


def forget_pane(script: Path) -> None:
    """다른 도구로 옮겨 다시 쓸 실행 파일에서 첫 탭의 번호를 지움. 남으면 그 탭에 재개 명령을 맡겨, 그새 뜬 다른 에이전트와 엮일 수 있음."""
    text = script.read_text()
    if (clean := _PANE.sub("", text)) != text:
        script.write_text(clean)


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
    """(기동 옵션, 권한 생략으로 돌았을 수 있는데 지금은 안 되는지)."""
    from stoner import ingress
    try:
        kept = json.loads(raw or "")
        if kept["engine"] != engine:
            raise ValueError
        profile = ingress.LaunchProfile(engine, kept["model"], effort=kept["effort"])
    except (ValueError, KeyError, TypeError):
        return ingress.LaunchProfile(engine), True
    bypass = (kept.get("bypass") is True and ingress.worker_bypass(conn, cwd, requested=True)
              and not conn.execute("SELECT 1 FROM session_guard WHERE session_id = ?", (sid,)).fetchone())
    return ingress.LaunchProfile(engine, profile.model, effort=profile.effort, bypass=bypass), not bypass and kept.get("bypass") is not False


def _same(pid: int | None, started: str | None) -> bool:
    """기록된 그 프로세스가 아직 도는지 (pid 를 다른 프로그램이 물려받았으면 아님). 시작 시각을 모르면 도는 것으로 봄."""
    if not store._alive(pid) or proc.zombie(pid):
        return False
    now = proc.start_id(pid)
    return not (started and now and started != now)


def _command(pid: int) -> str:
    return run_tool(["ps", "-ww", "-o", "command=", "-p", str(pid)], timeout=5) or ""


def _by_stoner(pid: int) -> bool:
    """stoner 가 띄운 Codex 에서 나온 프로세스인지 (환경 변수 이름만 봄. 값은 남기지 않음)."""
    return bool(_OURS.search(run_tool(["ps", "-Eww", "-o", "command=", "-p", str(pid)], timeout=5) or ""))


def _commands() -> list[tuple[int, str]] | None:
    out = run_tool(["ps", "-axww", "-o", "pid=,command="], timeout=5)
    if out is None:
        return None
    return [(int(pid), command) for pid, _, command in (line.strip().partition(" ") for line in out.splitlines()) if pid.isdigit()]


def _claude_running(sid: str, pid: int | None, started: str | None) -> bool:
    skipped: list = []
    live = agents._claude_live(skipped)
    return _same(pid, started) or bool(skipped) or sid in (live or {})


def _codex_running(sid: str, must_ask: bool) -> bool:
    """다른 화면이 이 대화를 열고 있는지. 데몬만 쥐고 있으면 `codex resume` 이 거기에 다시 붙음 → 그래도 되는 때만 False."""
    live, commands = agents._codex_live(), _commands()
    if live is None or commands is None:
        raise StillOpen(t("이미 실행 중이거나 확인할 수 없어 되살리지 않음"))
    if any(sid in command and _CODEX.search(command) for pid, command in commands if pid != os.getpid()):
        return True
    if not (holder := live.get(sid)):
        return False
    if not _DAEMON.match(_command(holder).strip()):
        return True
    if not _by_stoner(holder):
        raise NotResumed(t("stoner 가 띄우지 않은 Codex 데몬이 이 대화를 열고 있어 되살리지 않음"))
    if must_ask:
        raise NotResumed(t("권한 확인 없이 돌던 대화를 Codex 데몬이 아직 열고 있어, 확인을 다시 켤 수 있는지 몰라 되살리지 않음"))
    return False


def _wait(running, why: str) -> None:
    """running() 이 거짓이 될 때까지. herdr 가 곧바로 다시 켜지면 옛 프로세스가 아직 끝나는 중일 수 있음."""
    until = time.monotonic() + WAIT_SEC
    while running():
        if time.monotonic() >= until:
            raise StillOpen(why)
        time.sleep(0.5)


def _claimed(conn: sqlite3.Connection, sid: str, pid: int) -> bool:
    """차례를 가졌는지. 앞서 가진 프로세스가 끝났으면 넘겨받음. 기다리는 동안 DB 를 잠그지 않게 한 번에 한 번만 봄."""
    from stoner import assignment
    with conn:
        assignment.begin(conn)
        row = conn.execute("SELECT tried FROM watchdog WHERE kind = ? AND ref = ?", (CLAIM_KIND, sid)).fetchone()
        held, _, started = (row[0] if row else "").partition(" ")
        if held.isdigit() and int(held) != pid and _same(int(held), started):
            return False
        conn.execute("INSERT OR REPLACE INTO watchdog (kind, ref, since, tried) VALUES (?, ?, ?, ?)",
                     (CLAIM_KIND, sid, time.time(), f"{pid} {proc.start_id(pid) or ''}"))
    return True


def claim(conn: sqlite3.Connection, sid: str, pid: int) -> None:
    """이 프로세스가 그 세션을 되살릴 차례를 가짐. 앞서 되살린 프로세스가 끝나는 중이면 기다리고, 계속 살아 있으면 StillOpen."""
    _wait(lambda: not _claimed(conn, sid, pid), t("다른 탭이 이 세션을 되살리고 있거나 이미 되살림"))


def _finished(conn, sid: str) -> bool:
    """맡은 일이 있었고 모두 끝남 (완료·거절·실패). 탭이 남아 있어도 되살릴 까닭이 없음. 디스패처·goal 역할을 맡고 있으면 아님."""
    from stoner import tasks
    if any(store.resolve_session(conn, holder) == sid for (holder,) in conn.execute("SELECT session_id FROM session_role")):
        return False
    if conn.execute("SELECT 1 FROM assignment WHERE session_id = ? AND ended_at IS NULL", (sid,)).fetchone() \
            or tasks.unfinished(conn, sid, time.time()):
        return False
    return conn.execute("SELECT 1 FROM assignment WHERE session_id = ?1 UNION ALL SELECT 1 FROM message "
                        "WHERE kind = 'handoff' AND to_type = 'session' AND to_value = ?1 "
                        # 디스패처였다가 역할을 넘기면 끝난 handoff 의 주소가 새 디스패처로 바뀜
                        "UNION ALL SELECT 1 FROM spawned_work w JOIN message m ON m.id = w.handoff_id WHERE w.session_id = ?1 "
                        "AND m.state IN ('completed', 'failed', 'declined')", (sid,)).fetchone() is not None


def plan(conn: sqlite3.Connection, key: str) -> tuple[str, Path, list[str]]:
    """(세션 ID, 작업 폴더, 실행할 명령). 되살리면 안 되면 ValueError.
    옛 프로세스를 기다리는 사이에 역할·닫힘·폴더 승인이 바뀔 수 있음 → 열려 있지 않은 것을 본 뒤에 다시 검사해, 그대로일 때만 정함."""
    found = None

    def unsettled() -> bool:
        nonlocal found
        found, (sid, agent, must_ask, pid, started) = _check(conn, key)
        if _codex_running(sid, must_ask) if agent == "codex" else _claude_running(sid, pid, started):
            return True
        before, found = found, _check(conn, key)[0]
        return found != before
    _wait(unsettled, t("이미 실행 중이거나 확인할 수 없어 되살리지 않음"))
    return found


def _check(conn: sqlite3.Connection, key: str) -> tuple[tuple[str, Path, list[str]], tuple]:
    """지금 기록으로 본 (plan 의 결과, 실행 중인지 볼 때 쓸 값). 되살리면 안 되면 ValueError."""
    from stoner import ingress
    sid = store.resolve_session(conn, key)
    worker = True
    row = conn.execute("SELECT w.options, w.cwd, w.closed_at, w.title, s.agent, s.pid, s.pid_start_id FROM spawned_work w "
                       "JOIN agent_session s USING (session_id) WHERE w.session_id = ?", (sid,)).fetchone()
    if not row:
        worker = False
        row = conn.execute("SELECT NULL, s.start_cwd, d.closed_at, NULL, s.agent, s.pid, s.pid_start_id FROM spawned_session d "
                           "JOIN agent_session s USING (session_id) WHERE d.session_id = ?", (sid,)).fetchone()
    if not row or row[4] not in ("claude", "codex"):
        raise ValueError(t("stoner 가 띄운 세션이 아님: {sid}", sid=key[:36]))
    role = ingress.get_role(conn)
    if not worker and (not role or store.resolve_session(conn, role.session_id) != sid):
        raise ValueError(t("다른 세션이 디스패처를 맡아 되살리지 않음"))
    raw, cwd, closed_at, title, agent, pid, started = row
    if closed_at is not None:
        raise ValueError(t("stoner 가 닫은 세션이라 되살리지 않음"))
    if conn.execute("SELECT 1 FROM assignment mine JOIN assignment later ON later.task_id = mine.task_id AND later.epoch > mine.epoch "
                    "AND later.session_id <> mine.session_id WHERE mine.session_id = ?1 AND NOT EXISTS (SELECT 1 FROM assignment a "
                    "WHERE a.session_id = ?1 AND a.ended_at IS NULL)", (sid,)).fetchone():
        raise ValueError(t("다른 세션이 일을 이어받아 되살리지 않음"))
    if worker and _finished(conn, sid):
        raise NotResumed(t("맡은 일이 모두 끝난 세션이라 되살리지 않음"))
    path = Path(cwd or "")
    if not cwd or not path.is_dir():
        raise ValueError(t("작업 폴더가 없어 되살리지 않음: {cwd}", cwd=cwd or "-"))
    # 디스패처는 늘 엔진의 기본 옵션으로 띄움 (ingress.dispatcher_launch_profile)
    profile, must_ask = _profile(conn, sid, agent, raw, path) if worker else (ingress.LaunchProfile(agent), False)
    argv = profile.argv(sid, "", title, absolute=True, worker=worker, resume=True, ask=must_ask)
    return (sid, path, argv), (sid, agent, must_ask, pid, started)


def _tell(conn, sid: str, refused: NotResumed) -> None:
    from stoner import ingress, lease_failover, tabs
    row = conn.execute("SELECT w.title, w.options, w.cwd, s.agent FROM spawned_work w JOIN agent_session s USING (session_id) "
                       "WHERE w.session_id = ?", (sid,)).fetchone()
    title, raw, cwd, agent = row or (None,) * 4
    cmd = tabs.reopen(conn, sid)
    if agent == "codex" and _profile(conn, sid, agent, raw, Path(cwd or ""))[1]:  # 그냥 열면 저장된 정책대로 확인 없이 돎
        cmd = (f"codex resume {' '.join(ingress.CODEX_ASK_ARGS)} {sid}\n"
               + t("Codex 데몬이 이 대화를 놓은 뒤에 쓸 것 (다른 화면을 모두 닫고 1분쯤 뒤). 그 전에는 확인 없이 돌 수 있음"))
    text = t("⚠️ herdr 가 다시 켜졌지만 세션 {name} 을 되살리지 않음: {why}", name=f"{title} ({sid[:8]})" if title else sid[:8], why=refused)
    if not isinstance(refused, StillOpen):
        text += "\n" + t("이어서 쓰려면: {cmd}", cmd=cmd)
    with conn:
        lease_failover._tell_dispatcher(conn, text, time.time())


def run(conn: sqlite3.Connection, key: str) -> None:
    """이 탭에서 그 세션을 되살림 (성공하면 돌아오지 않음)."""
    from stoner import ingress
    if why := guard_exception.blocker():
        raise ValueError(why)
    pane = os.environ.get("HERDR_PANE_ID")
    if os.environ.get("HERDR_ENV") != "1" or not pane:
        raise ValueError(t("herdr 탭에서만 씀 (herdr 가 다시 켜질 때 부름)"))
    try:
        claim(conn, store.resolve_session(conn, key), os.getpid())
        sid, cwd, argv = plan(conn, key)
    except NotResumed as e:
        _tell(conn, store.resolve_session(conn, key), e)
        raise
    conn.close()
    begun = ingress.launcher_path(sid)
    begun = begun.with_name(f"{begun.name}.{os.getpid()}")  # listen 이 이 탭에 재개 명령을 다시 맡기게 (launchcheck)
    begun.parent.mkdir(parents=True, exist_ok=True)
    begun.write_text(f"# pane {pane}\n")
    os.chdir(cwd)
    os.execvp(argv[0], argv)
