"""M1c-2 · 배정 failover: resume 우선, 확정 실패 뒤에만 CAS 재배정. 설계: docs/design/m1.md "Lease, resume and reassignment".

stoner listen 관리 회차(ingress.watch)마다 한 번. 작업 세션이 맡은 할 일의 활성 배정(assignment)을 봄 — dispatcher 가 받은
채널 요청(발신 external:*)과 지금 dispatcher 세션의 배정은 dispatcher failover(failover.py)가 맡으므로 뺌.

- 살아 있고 lease 안 끝남 → 아무것도 안 함.
- 살아 있는데 lease 만료 → resume 먼저: 같은 세션을 한 번 깨움 (고정 문구 + 일반 알림, 어댑터의 깨우기 경로).
  깨운 뒤 hook 활동이 생기면 resume 성공 → 같은 epoch 에 새 lease (assignment.revive). resume_sec 동안 활동이 없으면 확정 실패.
- 세션 종료 (프로세스 없음, 띄운 세션이 기동 창 안에 SessionStart 못 함) → 바로 확정 실패: resume@exited 를 지원하는 어댑터가
  없음 (engine_capabilities).
- 지금 epoch 의 launch intent 가 pending (intent 뒤·기동 확인 전에 끊김 = 불확실한 launch) → 재조정만: 세션이 뜨면 launched,
  기동 창이 지나도 없으면 failed. 같은 epoch 로 두 번 띄우지 않음. failed 는 그 epoch 의 확정 실패 (RETRY_SEC 뒤 다시).

확정 실패일 때:
- assignment_failover 꺼짐(기본) 또는 켰지만 터미널 승인 없음 → 지금처럼 할 일표 표시(expired_assignments)만 + dispatcher 에
  '재배정 후보' 알림 (할 일·epoch 마다 한 번, 한 회차 것은 한 메시지로).
- 켜짐·승인됨 → assignment.reassign (실패한 epoch 에 대한 compare-and-swap, epoch+1) 으로 새 세션 ID 에 넘기고,
  assignment.intend_launch 로 새 epoch 의 launch intent 를 남긴 뒤 띄움. 띄우기 오류는 intent failed. 회차마다 최대
  MAX_LAUNCHES 개만 띄움. 마지막 활동이 STALE_SEC 넘게 지난 옛 배정은 손대지 않음 (켜는 순간 옛 일이 한꺼번에 뜨지 않게).
  인계 handoff (발신 stoner)는 원 요청과 그 ID·마지막 상태·메모·최근 회신·미답 질문을 자료로 인용함 (assignment._replacement_body).

범위 밖(후속): S9 승인 카드를 거치는 작업 폴더 밖 `--to new` 에 reassign 을 실어 나르기.
"""
import sqlite3
import uuid

from stoner import assignment, i18n, mailbox, store

_EN = {
    "작업 세션 배정이 확정 실패하면 새 세션을 띄워 재배정 (on/off, 기본 off. on 은 터미널 승인 필요: stoner config approve "
    "assignment_failover)":
        "reassign to a newly launched session when a worker's assignment definitively fails (on/off, default off; on "
        "needs terminal approval: stoner config approve assignment_failover)",
    "lease 가 끝난 세션을 깨운 뒤 응답(hook 활동)을 기다리는 초. 지나면 확정 실패":
        "seconds to wait for an answer (hook activity) after waking a session whose lease ran out; then it has failed",
    "🔁 재배정 후보 (자동 재배정 꺼짐 — 이어 맡기려면 stoner send --handoff --reassign, 자동: assignment_failover):":
        "🔁 reassignment candidates (automatic reassignment is off — to continue, stoner send --handoff --reassign; "
        "automatic: assignment_failover):",
    "  할 일 #{id} epoch {epoch} · {owner} · {why}": "  task #{id} epoch {epoch} · {owner} · {why}",
    "세션 종료": "session ended", "lease 만료": "lease expired", "lease 만료 · 깨워도 응답 없음": "lease expired, no answer to a wake",
    "기동 실패": "launch failed",
    "배정 failover(새 세션 자동 띄우기)를 켜려면 {number} 입력: ":
        "to turn on assignment failover (launches new sessions on its own), type {number}: ",
    "🔁 할 일 #{id}: epoch {old} ({owner}, {why}) → epoch {epoch} 새 세션 {new}":
        "🔁 task #{id}: epoch {old} ({owner}, {why}) → epoch {epoch} new session {new}",
    "⚠️ 할 일 #{id} epoch {epoch}: 새 세션 띄우기 실패 ({err}) — {retry} 뒤 다시 재배정":
        "⚠️ task #{id} epoch {epoch}: launching the new session failed ({err}); reassigning again in {retry}",
    "[stoner] 할 일 #{id} epoch {epoch} 의 lease 가 만료됨. 아직 진행 중이면 그대로 이어 가면 됨 (이 세션의 활동이 보이면 같은 "
    "배정으로 lease 를 다시 줌). 못 이어 가면 dispatcher 에 알릴 것.":
        "[stoner] the lease of task #{id} epoch {epoch} ran out. If you are still on it, just carry on (activity from "
        "this session renews the same assignment). If you cannot continue, tell the dispatcher.",
}
t = i18n.translator(_EN)

SETTING = "assignment_failover"
RESUME_SETTING = "assignment_resume_sec"
RESUME_DEFAULT = 600.0
SETTINGS = {
    SETTING: ("off", "작업 세션 배정이 확정 실패하면 새 세션을 띄워 재배정 (on/off, 기본 off. on 은 터미널 승인 필요: "
                     "stoner config approve assignment_failover)"),
    RESUME_SETTING: (RESUME_DEFAULT, "lease 가 끝난 세션을 깨운 뒤 응답(hook 활동)을 기다리는 초. 지나면 확정 실패"),
}
RESUME_KIND = "lease-resume"        # watchdog 기록: (할 일:epoch) 마다 깨운 시각
# watchdog 기록: (할 일:epoch) 마다 dispatcher 에 알린 것 (꺼져 있을 때). watchdog.prune 이 ASK_WINDOW 동안 남김
CANDIDATE_KIND = "lease-candidate"
LAUNCH_GRACE = 600.0   # 기동 기록(spawned_work)도 없는 pending intent 를 failed 로 보기까지
RETRY_SEC = 300.0      # 띄우기 실패 뒤 다시 재배정하기까지
MAX_LAUNCHES = 1       # 한 회차에 띄우는 새 세션 수
STALE_SEC = 2 * 86400  # 배정·마지막 활동이 이보다 오래면 손대지 않음 (할 일표에는 그대로 보임)


def confirm(value: str) -> bool:
    """`stoner config set|approve assignment_failover on`: 에이전트 표지 없는 터미널에서 화면의 숫자를 따라 칠 때만 승인
    (userrun.confirm 과 같은 방식·같은 한계). 새 세션을 저절로 띄우는 설정이라 TTY 만으로는 승인하지 않음."""
    import hmac
    import secrets

    from stoner import userrun
    if not userrun.at_terminal():
        return False
    number = f"{secrets.randbelow(10 ** 4):04d}"
    print(f"{SETTING} = {value or '-'}")
    try:
        typed = input(t("배정 failover(새 세션 자동 띄우기)를 켜려면 {number} 입력: ", number=number))
    except (EOFError, KeyboardInterrupt, OSError):
        return False
    return hmac.compare_digest(typed.strip().encode(), number.encode())


def enabled(conn: sqlite3.Connection) -> bool:
    """on 이고 그 값을 사람이 터미널에서 승인했을 때만 (config set 을 TTY 에서 치거나 config approve)."""
    raw = store.get_setting(conn, SETTING, "")
    return raw.strip().lower() == "on" and store.command_approved(conn, SETTING, raw)


def _resume_sec(conn) -> float:
    return assignment._float_setting(conn, RESUME_SETTING, RESUME_DEFAULT)


def _watch_row(conn, kind: str, ref: str):
    return conn.execute("SELECT since, tried FROM watchdog WHERE kind = ? AND ref = ?", (kind, ref)).fetchone()


def _dispatcher(conn) -> str | None:
    row = conn.execute("SELECT session_id FROM session_role WHERE role = 'dispatcher'").fetchone()
    return store.resolve_session(conn, row[0]) if row else None


def _tell_dispatcher(conn, text: str, now: float) -> bool:
    disp = _dispatcher(conn)
    if not disp:
        return False
    mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=disp, body=text, now=now)
    return True


def _rows(conn, now: float) -> list[tuple[int, int, str, float]]:
    """(task, epoch, session, assigned_at) of worker assignments still active, oldest task first."""
    disp = _dispatcher(conn)
    out = []
    for tid, epoch, sid, hid, at in conn.execute(
            "SELECT a.task_id, a.epoch, a.session_id, COALESCE(a.handoff_id, t.handoff_id), a.assigned_at "
            "FROM assignment a JOIN task t ON t.id = a.task_id WHERE a.ended_at IS NULL ORDER BY a.task_id"):
        sid = store.resolve_session(conn, sid)
        sender = conn.execute("SELECT sender FROM message WHERE id = ?", (hid,)).fetchone() if hid else None
        if not sender or sender[0].startswith("external:") or sid == disp:
            continue  # 채널 요청 접수·dispatcher 자신의 일은 dispatcher failover 쪽
        out.append((tid, epoch, sid, at))
    return out


def _last_seen(conn, sid: str) -> float | None:
    row = conn.execute("SELECT last_seen_at FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    return row[0] if row else None


def _reconcile(conn, intent: tuple, sid: str, now: float) -> str:
    """pending intent → 'launched' | 'failed' | 'pending' (아직 모름 — 기다림)."""
    intent_id, _state, created = intent
    if store.session_exists(conn, sid):
        assignment.settle_launch(conn, intent_id, "launched", now)
        return "launched"
    recorded = conn.execute("SELECT 1 FROM spawned_work WHERE session_id = ? AND closed_at IS NULL", (sid,)).fetchone()
    if assignment._launching(conn, sid, now) or (not recorded and now - created < LAUNCH_GRACE):
        return "pending"
    assignment.settle_launch(conn, intent_id, "failed", now)
    return "failed"


def _cwd(conn, sid: str) -> str:
    root = store.work_root()
    row = conn.execute("SELECT start_cwd FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    if row and row[0]:
        from pathlib import Path
        path, base = Path(row[0]).expanduser().resolve(), Path(root).expanduser().resolve()
        if path.is_dir() and path.is_relative_to(base):
            return str(path)
    return root


def _default_alive(conn, live):
    from stoner import ingress
    return lambda sid: ingress.is_alive(conn, sid, live)


def _default_wake(conn, now: float):
    def wake(sid: str) -> bool:
        from stoner import ingress
        return ingress.nudge(conn, sid, 1) in ("cmux", "cmux-input", "herdr")
    return wake


def default_launch(conn: sqlite3.Connection, sid: str, cwd: str, title: str | None) -> None:
    """새 작업 세션을 띄움 (ingress.handoff_new 와 같은 틀·프롬프트, Claude 기본 프로필). 안 되면 OSError."""
    from stoner import ingress, lanes
    try:
        template = ingress.work_template(conn)
    except ValueError as e:
        raise OSError(str(e)) from e
    ingress.spawn(template, sid, cwd, ingress.work_prompt(), name=title, workspace=lanes.spawn_workspace(conn))


def replace(conn: sqlite3.Connection, task_id: int, epoch: int, now: float, *, launch, reason: str,
            log=lambda *_: None) -> str | None:
    """확정 실패한 epoch 를 새 세션에 넘기고 띄움. 새 세션 ID, 아무것도 안 했으면 None (그새 epoch 가 바뀜 = 다른 쪽이 이김,
    이미 intent 가 있음, 띄우기 실패)."""
    from stoner import tabs
    last = assignment.latest(conn, task_id)
    if not last or last[0] != epoch or last[3] is not None:
        return None
    old = store.resolve_session(conn, last[1])
    cwd = _cwd(conn, old)
    new = str(uuid.uuid4())
    try:
        new_epoch, _hid = assignment.reassign(conn, task_id, epoch, new, now)
        intent, created = assignment.intend_launch(conn, task_id, new_epoch, now)
    except (assignment.Stale, ValueError):
        return None
    if not created:
        return None
    title = conn.execute("SELECT title FROM task WHERE id = ?", (task_id,)).fetchone()[0]
    try:
        launch(conn, new, cwd, title)
    except OSError as e:
        assignment.settle_launch(conn, intent, "failed", now)
        text = t("⚠️ 할 일 #{id} epoch {epoch}: 새 세션 띄우기 실패 ({err}) — {retry} 뒤 다시 재배정", id=task_id,
                 epoch=new_epoch, err=e, retry=f"{int(RETRY_SEC // 60)}m")
        log(text)
        with conn:
            _tell_dispatcher(conn, text, now)
        return None
    with conn:  # 기동 창 동안 '살아 있는 배정' (assignment._launching), 끝나면 stoner close 로 탭을 닫을 수 있게
        tabs.record_work(conn, new, now, title)
    assignment.settle_launch(conn, intent, "launched", now)
    text = t("🔁 할 일 #{id}: epoch {old} ({owner}, {why}) → epoch {epoch} 새 세션 {new}", id=task_id, old=epoch,
             owner=old[:8], why=reason, epoch=new_epoch, new=new[:8])
    log(text)
    with conn:
        _tell_dispatcher(conn, text, now)
    return new


def check(conn: sqlite3.Connection, now: float, *, live=None, alive=None, wake=None, launch=None,
          log=lambda *_: None) -> list[tuple[int, int, str]]:
    """한 회차. 한 일 [(할 일, epoch, 결과)]: resume-tried · resumed · reconciling · launched-ok · candidate ·
    reassigned · launch-failed."""
    alive = alive or _default_alive(conn, live)
    wake = wake or _default_wake(conn, now)
    launch = launch or default_launch
    on = enabled(conn)
    done: list[tuple[int, int, str]] = []
    candidates: list[tuple[int, int, str, str]] = []
    launches = 0
    for tid, epoch, sid, assigned_at in _rows(conn, now):
        ref = f"{tid}:{epoch}"
        if now - max(assigned_at, _last_seen(conn, sid) or 0) > STALE_SEC:
            continue
        why = None
        intent = conn.execute("SELECT id, state, created_at, updated_at FROM launch_intent WHERE task_id = ? AND "
                              "epoch = ?", (tid, epoch)).fetchone()
        if intent and intent[1] == "pending":
            state = _reconcile(conn, intent[:3], sid, now)
            if state != "failed":
                done.append((tid, epoch, "reconciling" if state == "pending" else "launched-ok"))
                continue
            why, failed_at = t("기동 실패"), now
        elif intent and intent[1] == "failed":
            why, failed_at = t("기동 실패"), intent[3]
        if why is None:
            failed_at = None
            if not store.session_exists(conn, sid):
                if assignment._launching(conn, sid, now):
                    continue
                why = t("세션 종료")
            elif not alive(sid):
                why = t("세션 종료")
            elif not assignment._expired(conn, tid, epoch):
                if _watch_row(conn, RESUME_KIND, ref):
                    with conn:
                        conn.execute("DELETE FROM watchdog WHERE kind = ? AND ref = ?", (RESUME_KIND, ref))
                continue
            elif not on:
                why = t("lease 만료")
            else:
                row = _watch_row(conn, RESUME_KIND, ref)
                if row is None:
                    from stoner import ingress
                    with conn:
                        ingress.tell(conn, sid, t("[stoner] 할 일 #{id} epoch {epoch} 의 lease 가 만료됨. 아직 진행 중이면 "
                                                  "그대로 이어 가면 됨 (이 세션의 활동이 보이면 같은 배정으로 lease 를 다시 "
                                                  "줌). 못 이어 가면 dispatcher 에 알릴 것.", id=tid, epoch=epoch), now)
                    woke = wake(sid)
                    with conn:
                        conn.execute("INSERT OR REPLACE INTO watchdog (kind, ref, since, attempts, attempt_at, tried) "
                                     "VALUES (?, ?, ?, 1, ?, ?)", (RESUME_KIND, ref, now, now,
                                                                   "woken" if woke else "queued"))
                    done.append((tid, epoch, "resume-tried"))
                    continue
                if (_last_seen(conn, sid) or 0) > row[0]:
                    try:
                        assignment.revive(conn, tid, epoch, sid)
                    except assignment.Stale:
                        continue
                    with conn:
                        conn.execute("DELETE FROM watchdog WHERE kind = ? AND ref = ?", (RESUME_KIND, ref))
                    log(f"lease failover: task #{tid} epoch {epoch} resumed")
                    done.append((tid, epoch, "resumed"))
                    continue
                if now - row[0] < _resume_sec(conn):
                    continue
                why = t("lease 만료 · 깨워도 응답 없음")
        if not on:
            if not _watch_row(conn, CANDIDATE_KIND, ref):
                candidates.append((tid, epoch, sid, why))
            continue
        if failed_at is not None and now - failed_at < RETRY_SEC:
            continue  # 띄우기가 실패하는 동안 회차마다 새로 띄우지 않음
        if launches >= MAX_LAUNCHES:
            continue
        launches += 1
        new = replace(conn, tid, epoch, now, launch=launch, reason=why, log=log)
        done.append((tid, epoch, "reassigned" if new else "launch-failed"))
        if new is None:
            continue
        with conn:
            conn.execute("DELETE FROM watchdog WHERE kind = ? AND ref = ?", (RESUME_KIND, ref))
    if candidates:
        lines = [t("🔁 재배정 후보 (자동 재배정 꺼짐 — 이어 맡기려면 stoner send --handoff --reassign, 자동: assignment_failover):")]
        lines += [t("  할 일 #{id} epoch {epoch} · {owner} · {why}", id=tid, epoch=epoch, owner=sid[:8], why=why)
                  for tid, epoch, sid, why in candidates]
        with conn:
            if _tell_dispatcher(conn, "\n".join(lines), now):
                for tid, epoch, _sid, _why in candidates:
                    conn.execute("INSERT OR REPLACE INTO watchdog (kind, ref, since, attempts, alerted_at) "
                                 "VALUES (?, ?, ?, 0, ?)", (CANDIDATE_KIND, f"{tid}:{epoch}", now, now))
                done += [(tid, epoch, "candidate") for tid, epoch, _sid, _why in candidates]
        log(lines[0])
    return done
