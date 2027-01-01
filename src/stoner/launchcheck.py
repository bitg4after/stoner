"""띄운 작업 세션이 정말 시작했는지 확인하고, 안 떴으면 다른 도구(ingress.FALLBACK: herdr → cmux)로 한 번만 다시 띄움.

띄우는 명령이 성공해도 탭 안의 셸이 실행 파일을 못 돌리거나, 직후에 herdr 서버가 죽으면 에이전트는 없는데 일은 맡긴 것으로 남음.
기록이 아니라 실행 파일(ingress.write_launcher)로 봄. 세션 하나에 파일은 늘 하나이고, 옮기는 데 성공한 쪽만 시작함:
  <ID>.sh · <ID>.retry.sh     아직 아무도 시작하지 않음
  <위 이름>.<pid>             그 pid 로 시작함 (exec 라 에이전트의 pid 와 같음)
그래서 다시 띄우기 전에 파일 이름을 바꾸면 늦게 뜬 첫 탭은 시작하지 못하고, 첫 탭이 먼저 시작했으면 이름 바꾸기가 실패해 다시 띄우지 않음.
세션 ID·handoff·배정은 그대로라 일이 둘로 나뉘지 않음. 프로세스가 살아 있으면(시작 창에서 멈춤 등) 건드리지 않음 → unstarted 가 알림.
시작한 지 QUICK_SEC 안에 끝난 것만 다시 띄움. 그보다 오래 돈 것은 hook 기록 없이 일을 했을 수 있어 알리기만 함."""
import sqlite3
from pathlib import Path

from stoner import assignment, i18n, store, watchdog

_EN = {
    "{tool} 에 띄웠지만 {n}초 안에 시작하지 않음": "launched in {tool} but did not begin within {n}s",
    "{tool} 에서 시작하다 끝남": "exited while starting in {tool}",
    "↪️ 작업 세션 {name}: {why} → {tool} 로 다시 띄움 (같은 세션 ID, 할 일 그대로)":
        "↪️ worker {name}: {why} → started again in {tool} (same session ID and task)",
    "{tool} 에서 시작한 뒤 끝남 → 일을 했을 수 있어 다시 띄우지 않음. 한 일이 있는지 먼저 확인할 것":
        "it began in {tool} and ended → it may have done work, so it is not started again. Check for its work first",
    "⚠️ 띄운 작업 세션이 기록 없이 끝남: {name}": "⚠️ A worker stoner launched ended without a record: {name}",
    "⚠️ 띄운 작업 세션이 시작하지 않음: {name}": "⚠️ A worker stoner launched did not start: {name}",
    "맡긴 일 #{id} 를 맡은 세션이 없음. 늦게 시작하지도 않음": "Nobody is working on #{id}, and that launch can no longer begin late",
    "다시 넘기기 (옛 할 일을 함께 닫음): stoner send … --kind handoff --supersedes {task}":
        "to hand it on, closing the old task with it: stoner send … --kind handoff --supersedes {task}",
    "⚠️ 할 일 #{task} 을 이어받을 세션이 시작하지 않음: {why} → 잠시 뒤 다시 시도함":
        "⚠️ the session to take over task #{task} did not start: {why} → it will be tried again shortly",
}
t = i18n.translator(_EN)

KIND = "relaunch"                    # watchdog 기록: 세션마다 한 번. tried = 처음 도구에서 안 뜬 까닭
SETTING = "watchdog_launch_sec"
GIVE_UP_SEC = 180.0                  # 대신 띄울 도구도 못 쓰면 첫 탭이 늦게라도 뜨기를 이만큼까지 기다림
MARK_SEC = 600.0                     # herdr 가 탭의 에이전트를 알아보기를 이만큼까지 기다림 (herdr_resume.mark)
QUICK_SEC = 30.0                     # 시작한 지 이 안에 끝난 것만 다시 띄움. 더 지난 것은 일을 했을 수 있음
KEEP_SEC = 86400.0                   # 남은 실행 파일을 지우기까지


def retry_path(sid: str) -> Path:
    from stoner import ingress
    return ingress.launcher_path(sid).with_name(f"{sid}.retry.sh")


def state(sid: str) -> tuple[str, Path | None]:
    """('waiting' 아직 시작 안 함 | 'running' | 'ended' 시작했지만 프로세스 없음 | 'unknown' 파일 없음, 그 파일)."""
    from stoner import ingress
    names = (ingress.launcher_path(sid), retry_path(sid))
    for path in names:
        if path.exists():
            return "waiting", path
    for path in names:
        for begun in path.parent.glob(f"{path.name}.*"):
            if (pid := begun.suffix[1:]).isdigit():
                return ("running" if store._alive(int(pid)) else "ended"), begun
    return "unknown", None


def _worked(kind: str, path: Path, now: float) -> bool:
    """기록 없이 끝났지만 일을 했을 만큼 돌았는지. 시작한 시각 = 실행 파일 이름을 바꾼 시각. 끝난 시각은 모르므로 지금까지를 돈 시간으로 봄."""
    return kind == "ended" and now - path.stat().st_ctime > QUICK_SEC


def reason(conn, sid: str) -> str:
    """처음 도구에서 안 떠서 다른 도구로 띄웠으면 그 까닭, 아니면 빈 글."""
    row = conn.execute("SELECT tried FROM watchdog WHERE kind = ? AND ref = ?", (KIND, sid)).fetchone()
    return row[0] or "" if row else ""


def record(conn, sid: str, why: str, now: float) -> None:
    conn.execute("INSERT OR REPLACE INTO watchdog (kind, ref, since, attempts, tried) VALUES (?, ?, ?, 1, ?)",
                 (KIND, sid, now, why))


def _wanted(conn, sid: str, mid: str | None, now: float) -> bool:
    """이 기동이 아직 필요한지: 등록된 세션이 없고, 맡긴 일이 열려 있고 그 배정이 그대로임 (재배정 기동이면 그 시도가 유효함)."""
    if store.session_exists(conn, sid):
        return False
    if mid:
        return conn.execute(
            "SELECT 1 FROM message m WHERE m.id = ?1 AND m.to_value = ?2 AND m.state NOT IN ('completed', 'failed', 'declined') "
            "AND (m.expires_at IS NULL OR m.expires_at > ?3) AND NOT EXISTS (SELECT 1 FROM assignment a WHERE a.handoff_id = m.id "
            "AND (a.ended_at IS NOT NULL OR a.session_id <> ?2))", (mid, sid, now)).fetchone() is not None
    from stoner import lease_failover
    attempt = conn.execute("SELECT task_id, epoch, owner, owner_seen_at, lease_until, approval_id, engine FROM "
                           "assignment_launch_attempt WHERE launch_id = ? AND retry_at >= ?", (sid, now)).fetchone()
    return bool(attempt and lease_failover.replacement_current(conn, *attempt, now))


def _unusable(tool: str | None) -> str | None:
    """대신 띄울 도구를 못 쓰는 까닭 (쓸 수 있으면 None, 정한 도구가 없으면 빈 글)."""
    from stoner import ingress
    if not tool:
        return ""
    try:
        ingress.require_launcher(ingress.WORK_TEMPLATES[tool])
    except OSError as e:
        return str(e)
    return None


def _drop(path: Path | None) -> bool:
    """실행 파일을 치워 늦게 시작하지 못하게 함. 이미 시작했으면(이름이 바뀜) False."""
    try:
        path.unlink()
    except (OSError, AttributeError):
        return False
    return True


def retry(conn: sqlite3.Connection, sid: str, why: str, now: float) -> str | None:
    """안 뜬 작업 세션을 다른 도구로 한 번 다시 띄움 (DB 를 잠근 채 부르지 말 것). 다시 띄웠거나 (다른 프로세스가 먼저 띄운 것도) 그새 시작했거나 필요 없어졌으면 None,
    못 띄웠으면 까닭 (그때 실행 파일은 치워져 있음)."""
    from stoner import herdr_resume, ingress, lanes, lease_failover, unstarted
    row = conn.execute("SELECT launcher, COALESCE(title, ''), engine, cwd, handoff_id FROM spawned_work WHERE session_id = ? "
                       "AND closed_at IS NULL", (sid,)).fetchone()
    tool = ingress.FALLBACK.get(row[0] or "") if row else None
    off = _unusable(tool)
    target = retry_path(sid)
    with conn:
        assignment.begin(conn)  # 도구에 묻는 동안 세션이 등록됐거나 일이 바뀌었을 수 있음
        if reason(conn, sid):
            return None  # 이미 다시 띄움: 남은 실행 파일은 그 탭의 것 → 지우면 아무것도 안 뜸
        if off is not None:
            _drop(state(sid)[1])
            return f"{why} · {off}" if off else why
        _, title, engine, cwd, mid = row
        if not _wanted(conn, sid, mid, now):
            return None
        kind, path = state(sid)
        if kind not in ("waiting", "ended"):
            return None
        try:
            path.rename(target)  # 여기서 이긴 쪽만 시작함
        except FileNotFoundError:
            return None
        herdr_resume.forget_pane(target)
        if tool == "cmux":  # 탭 이름 (Codex 는 신뢰 창을 찾는 표시까지, ingress.spawn 과 같게)
            name = f"{title or 'stoner-work'} {unstarted.codex_tag(sid)}" if engine == "codex" else title
            ingress.name_cmux_tab(target, name)
        record(conn, sid, why, now)
        until = now + (store.CODEX_LAUNCH_TTL if engine == "codex" else lease_failover.LAUNCH_GRACE)
        conn.execute("UPDATE spawned_work SET launcher = ?, spawned_at = ?, launch_expires_at = CASE WHEN launch_expires_at IS NULL "
                     "THEN NULL ELSE ? END WHERE session_id = ?", (tool, now, until, sid))
        conn.execute("UPDATE codex_launch SET expires_at = ? WHERE launch_id = ?", (until, sid))
        conn.execute("UPDATE assignment_launch_attempt SET retry_at = ? WHERE launch_id = ?", (until, sid))
        workspace = lanes.spawn_workspace(conn)
    try:
        ingress.spawn(ingress.WORK_TEMPLATES[tool], sid, cwd, "", name=title or None, workspace=workspace,
                      profile=ingress.LaunchProfile(engine or "claude", note=why), script=target)
    except OSError as e:
        _drop(target)
        return f"{why} · {e}"
    return None


def withdraw(sid: str) -> None:
    """아직 시작하지 않은 탭이 뒤늦게 시작하지 못하게 함 (이미 시작했으면 아무것도 안 함)."""
    kind, path = state(sid)
    if kind == "waiting":
        _drop(path)


def relaunch_dispatcher(conn: sqlite3.Connection, role, template: str, now: float) -> tuple[bool, str | None]:
    """띄운 디스패처가 아직 등록되지 않았을 때: (다른 도구로 다시 띄웠음, 첫 도구에서 안 된 까닭). 첫 탭이 시작하지 않았거나 시작하자마자 끝난 것이 확실할 때만,
    같은 세션 ID 로 한 번 → 역할도 프로세스도 하나뿐임. 확실하지 않으면 그대로 두고 기다림 (ingress.SPAWN_GRACE 뒤 다시 띄움)."""
    from stoner import herdr_resume, ingress
    sid = role.session_id
    tool = next((ingress.FALLBACK.get(k) for k, v in ingress.DISPATCHER_TEMPLATES.items() if v == template), None)
    if not tool or reason(conn, sid) or store.session_exists(conn, sid):
        return False, ingress.launch_error(sid)
    err, after = ingress.launch_error(sid, keep=True), watchdog.setting(conn, SETTING)
    kind, path = state(sid)
    if kind not in ("waiting", "ended") or not err and (after <= 0 or kind == "waiting" and now - role.spawned_at < after):
        return False, err
    try:
        if _worked(kind, path, now):  # 이미 대화가 있을 수 있어 같은 세션 ID 로 시작하지 않음
            return False, err
    except FileNotFoundError:
        return False, err
    err = err or (t("{tool} 에 띄웠지만 {n}초 안에 시작하지 않음", tool="herdr", n=int(now - role.spawned_at)) if kind == "waiting"
                  else t("{tool} 에서 시작하다 끝남", tool="herdr"))
    if (off := _unusable(tool)) is not None:
        _drop(path)
        return False, f"{err} · {off}"
    engine = ingress.dispatcher_launch_profile(conn, sid).engine
    target = retry_path(sid)
    with conn:
        assignment.begin(conn)
        if ingress.get_role(conn) != role or store.session_exists(conn, sid):
            return False, None
        try:
            path.rename(target)
        except FileNotFoundError:  # 그새 첫 탭이 시작함
            return False, None
        herdr_resume.forget_pane(target)
        if engine == "codex":
            ingress.name_cmux_tab(target, ingress._codex_dispatcher_workspace(sid))
        record(conn, sid, err, now)
        conn.execute("UPDATE session_role SET spawned_at = ? WHERE role = ? AND session_id = ?", (now, ingress.ROLE, sid))
        conn.execute("UPDATE spawned_session SET spawned_at = ? WHERE session_id = ?", (now, sid))
        conn.execute("UPDATE codex_launch SET expires_at = ? WHERE launch_id = ?", (now + store.CODEX_LAUNCH_TTL, sid))
    try:
        ingress.spawn(ingress.DISPATCHER_TEMPLATES[tool], sid, store.work_root(), "", script=target, profile=ingress.LaunchProfile(engine))
    except OSError as e:
        _drop(target)
        return False, f"{err} · {e}"
    return True, err


def _sweep(conn, now: float) -> None:
    """확인이 끝난 실행 파일을 지움: 세션이 등록됐거나 하루가 지남. herdr 탭에서 도는 세션이면 그 전에 재개 명령을 맡김."""
    from stoner import herdr_resume, ingress
    folder = ingress.launcher_path("x").parent
    for path in folder.glob("*.sh.[0-9]*") if folder.is_dir() else ():
        sid = path.name.split(".", 1)[0]
        try:
            age = now - path.stat().st_mtime
            if not store.session_exists(conn, sid):
                if age <= KEEP_SEC:
                    continue
            elif (age < MARK_SEC and (pane := herdr_resume.pane_of(path)) and store._alive(int(path.suffix[1:]))
                    and not herdr_resume.mark(conn, store.resolve_session(conn, sid), pane)):
                continue
            path.unlink()
        except FileNotFoundError:
            pass


def check(conn: sqlite3.Connection, now: float, log=lambda *_: None) -> list[watchdog.Alert]:
    """한 회차. 다시 띄웠으면 dispatcher 에 적어 두고, 다른 도구로도 안 떴으면 dispatcher 를 깨우고 채널 알림으로 돌려줌."""
    from stoner import ingress, lease_failover, unstarted
    _sweep(conn, now)
    after = watchdog.setting(conn, SETTING)
    if after <= 0:
        return []
    alerts = []
    # 기동 창(store.CODEX_LAUNCH_TTL)이 지난 것은 배정 failover 가 봄
    rows = conn.execute(
        "SELECT w.session_id, w.launcher, COALESCE(w.title, ''), w.spawned_at, w.handoff_id FROM spawned_work w "
        "WHERE w.launcher IS NOT NULL AND w.closed_at IS NULL AND w.spawned_at BETWEEN ? AND ? "
        "AND NOT EXISTS (SELECT 1 FROM agent_session s WHERE s.session_id = w.session_id) ORDER BY w.spawned_at",
        (now - store.CODEX_LAUNCH_TTL, now)).fetchall()
    for sid, launcher, title, since, mid in rows:
        kind, path = state(sid)
        first = reason(conn, sid)
        if kind in ("running", "unknown") or not (first or launcher in ingress.FALLBACK) or not _wanted(conn, sid, mid, now):
            continue
        if kind == "waiting" and now - since < after:
            continue
        try:
            worked = _worked(kind, path, now)
        except FileNotFoundError:
            continue
        why = (t("{tool} 에 띄웠지만 {n}초 안에 시작하지 않음", tool=launcher, n=int(now - since)) if kind == "waiting"
               else t("{tool} 에서 시작한 뒤 끝남 → 일을 했을 수 있어 다시 띄우지 않음. 한 일이 있는지 먼저 확인할 것", tool=launcher) if worked
               else t("{tool} 에서 시작하다 끝남", tool=launcher))
        name = f"{title} ({sid[:8]})" if title else sid[:8]
        if first or worked:
            if now - since < GIVE_UP_SEC and kind == "waiting":
                continue
            if not _drop(path):
                continue
            why = f"{first} · {why}" if first else why
        else:
            if kind == "waiting" and now - since < GIVE_UP_SEC and _unusable(ingress.FALLBACK[launcher]) is not None:
                continue
            if not (error := retry(conn, sid, why, now)):
                if reason(conn, sid):
                    text = t("↪️ 작업 세션 {name}: {why} → {tool} 로 다시 띄움 (같은 세션 ID, 할 일 그대로)",
                             name=name, why=why, tool=ingress.FALLBACK[launcher])
                    log(text)
                    with conn:
                        lease_failover._tell_dispatcher(conn, text, now)
                continue
            why = error
        head = (t("⚠️ 띄운 작업 세션이 기록 없이 끝남: {name}", name=name) if worked
                else t("⚠️ 띄운 작업 세션이 시작하지 않음: {name}", name=name))
        if not mid and worked:  # 시도를 끝내면 곧 새 세션이 같은 일을 또 함 → 기동 창이 지날 때까지 둠
            with conn:
                lease_failover._tell_dispatcher(conn, f"{head}\n{why}", now, priority="wake")
            continue
        if not mid:
            lease_failover.launch_failed(conn, sid, why, now)
            log(f"launch check: {name}: {why}")
            continue
        lines = [head, why,
                 t("맡긴 일 #{id} 를 맡은 세션이 없음. 늦게 시작하지도 않음", id=mid)]
        text = "\n".join(lines)
        task = conn.execute("SELECT id FROM task WHERE handoff_id = ? ORDER BY id DESC LIMIT 1", (mid,)).fetchone()
        with conn:
            conn.execute("INSERT OR IGNORE INTO watchdog (kind, ref, since, attempts, alerted_at, tried) VALUES (?, ?, ?, 0, ?, ?)",
                         (unstarted.KIND, sid, since, now, why))  # 같은 일을 unstarted 가 또 알리지 않게
            lease_failover._tell_dispatcher(conn, text + ("\n" + t(
                "다시 넘기기 (옛 할 일을 함께 닫음): stoner send … --kind handoff --supersedes {task}", task=task[0]) if task else ""),
                now, priority="wake")
        alerts.append(watchdog.Alert(text, mid))
    return alerts
