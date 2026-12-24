"""사용자 응답을 기다리는 탭을 눈에 띄게 옮김 (권한 확인·질문 창).

기록: hook-notify(PermissionRequest · Notification permission_prompt·elicitation_dialog)가 session_wait 에 남김.
지움: 그 세션의 다음 프롬프트·도구 실행·Stop·세션 끝 (hook.py, Rust stoner-hook 은 기록이 있으면 Python 에 넘김).
할 일표(tasks.py)는 session_wait 를 보고 그 세션의 할 일을 '사용자 응답 대기' 로 보임.

탭 옮기기 (wait_tab=on, 기본):
  - cmux: 진행 중·유휴 workspace 안의 탭만 'stoner-wait' workspace(wait_workspace)로 옮기고 원래 workspace·순서를 기억해 두었다가 되돌림.
    관리 워커의 마지막 탭은 고정된 레인 workspace 에 빈 셸을 남기고 옮김. 나머지는 탭 제목 앞에 ⏳.
    보고 있는 탭은 대기 workspace 로 보내지 않음. 답한 탭은 되돌리되 cmux 에 포커스 전환을 요청하지 않음.
  - herdr: cmux 와 같이 그 pane(탭)을 'stoner-wait' workspace 로 옮기고 원래 workspace·탭 이름을 기억해 되돌림
    (옮기면 pane ID 가 바뀌어 terminal_id 로 찾음, 탭 순서는 되돌리지 못하고 원래 workspace 끝에 붙음).
    분할된 탭의 pane·workspace 에 하나뿐인 탭·사용자가 보고 있는 탭은 옮기지 않고 pane 이름 앞에 ⏳
  - Orca: 터미널을 옮길 수 없어 탭 제목 앞에 ⏳ (지울 때 자동 제목으로). 기본은 안 함 — wait_tab 을 on 으로 직접 켰을 때만
  - 그 밖의 터미널: 그 세션 tty 에 창 제목(OSC 2)을 ⏳ 붙여 씀, 지울 때 세션 제목으로 되돌림
레인(lanes.py, lane_tabs=on): 원래 자리가 레인 workspace(stoner-running·stoner-idle, 옛 stoner-work)면 원래 자리 대신
그때 상태의 레인으로 되돌림 (답한 뒤 진행 중 탭이 유휴 탭과 섞이지 않게). 대기 workspace 는 미리 만들어 고정하고 비어도 안 닫음.
질문으로 끝난 글(reason=ask-text)·질문으로 끝난 handoff 회신(reason=ask-reply)도 감시기 회차가 여기로 기록함
(lanes.ask_text·ask_replies).
어디서든 실패는 무시함 (hook 을 막거나 세션을 실패시키지 않음). cmux 가 없으면 다른 방법으로 넘어감.
"""
import json
import errno
import os
import re
import hashlib
import sqlite3
import time

from stoner import adapters, i18n, ingress, store, timing
from stoner.proc import run


def input_key(payload: dict) -> str | None:
    """도구 이름·입력으로 만든 키. Claude PermissionRequest 입력에는 tool_use_id 가 없어서
    (code.claude.com/docs/en/hooks#permissionrequest-input) 확인 창과 그 도구의 PostToolUse 를 이 키로 잇는다."""
    tool, data = payload.get("tool_name"), payload.get("tool_input")
    if not tool or not isinstance(data, dict):
        return None
    raw = json.dumps([tool, data], sort_keys=True, ensure_ascii=False, default=str)
    return "in:" + hashlib.sha256(raw.encode()).hexdigest()[:32]


def tool_key(payload: dict) -> str | None:
    """확인 창의 도구를 가리키는 대기 키: tool_use_id 가 있으면 그것, 없으면(Claude) input_key."""
    return payload.get("tool_use_id") or input_key(payload)

_EN = {
    "off 면 사용자 응답을 기다리는 탭을 옮기거나 제목에 ⏳ 를 붙이지 않음 (기본 on, Orca 는 on 으로 직접 켰을 때만)":
        "off: do not move tabs waiting for the user or prefix their title with ⏳ (default on; Orca only when set to on)",
    "사용자 응답을 기다리는 cmux 탭을 모을 workspace 이름 (기본 stoner-wait)":
        "name of the cmux workspace that collects tabs waiting for the user (default stoner-wait)",
    "herdr 에서 답한 뒤 화면: next = 대기 workspace 의 다음 대기 탭 (없으면 되돌린 탭), follow = 되돌린 탭을 따라감 (기본 next)":
        "herdr screen after answering: next = the next waiting tab in the wait workspace (else the restored tab), "
        "follow = follow the restored tab (default next)",
}
t = i18n.translator(_EN)

ENABLED = "wait_tab"
WORKSPACE = "wait_workspace"
DEFAULT_WORKSPACE = "stoner-wait"
AFTER = "wait_tab_after"
SETTINGS = {ENABLED: ("on", "off 면 사용자 응답을 기다리는 탭을 옮기거나 제목에 ⏳ 를 붙이지 않음 (기본 on, Orca 는 on 으로 직접 켰을 때만)"),
            WORKSPACE: (DEFAULT_WORKSPACE, "사용자 응답을 기다리는 cmux 탭을 모을 workspace 이름 (기본 stoner-wait)"),
            AFTER: ("next", "herdr 에서 답한 뒤 화면: next = 대기 workspace 의 다음 대기 탭 (없으면 되돌린 탭), "
                            "follow = 되돌린 탭을 따라감 (기본 next)")}
PREFIX = "⏳ "
TOGETHER_SEC = 5.0  # 한 응답에서 함께 부른 도구의 PermissionRequest 는 이 안에 모두 옴
CLEAR_EVENTS = ("UserPromptSubmit", "PostToolUse", "PostToolUseFailure", "Stop", "SessionEnd")
TIMEOUT = 3


def enabled(conn) -> bool:
    return store.get_setting(conn, ENABLED, "on").strip().lower() not in ("off", "0", "false", "no")


def _set_on(conn) -> bool:
    """wait_tab 을 직접 on 으로 둠 (Orca 처럼 기본은 안 하는 터미널도 함)."""
    return store.get_setting(conn, ENABLED, "").strip().lower() in ("on", "1", "true", "yes")


def waiting(conn, session_id: str) -> bool:
    return conn.execute("SELECT 1 FROM session_wait WHERE session_id = ? AND cleared_at IS NULL",
                        (session_id,)).fetchone() is not None


def codex_approval_wait(conn, session_id: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM session_wait w JOIN agent_session s USING (session_id) "
        "WHERE w.session_id = ? AND w.reason = 'permission' AND w.cleared_at IS NULL AND s.agent = 'codex'",
        (session_id,),
    ).fetchone() is not None


def answered(conn: sqlite3.Connection, session_id: str | None) -> dict | None:
    """The answer to the open wait (at, refused: the agent stopped there), when it came from outside its tab.
    The wait stays open until the tool ends, which can take long: without this, an allowed command looks like a new question.
    An answer to another prompt of the same turn does not count, and another prompt that may still be open keeps the wait. That includes
    one that was closed as stale: a press that came before its dialog was drawn closes the request, and the dialog appears afterwards."""
    from stoner import remote
    row = conn.execute(
        "SELECT r.answered_at, r.answer, r.mode, r.kind, w.reason FROM session_wait w JOIN remote_ask r ON r.session_id = w.session_id "
        "WHERE w.session_id = ? AND w.cleared_at IS NULL AND w.reason IN ('permission', 'question') AND r.state = 'done' "
        "AND r.kind IN ('permission', 'choice') AND r.answered_at >= w.since "
        "AND CASE WHEN w.tool_use_id IS NULL OR r.wait_key IS NULL THEN r.created_at >= w.since - ? ELSE r.wait_key = w.tool_use_id END "
        "AND NOT EXISTS (SELECT 1 FROM remote_ask o WHERE o.session_id = w.session_id AND o.kind IN ('permission', 'choice') "
        "AND o.closed_at IS NULL AND o.state NOT IN ('reissued', 'skipped') AND NOT (o.state = 'done' AND (o.answered_at IS NOT NULL OR o.danger IS NULL)) AND o.created_at >= w.since - ?) "
        "ORDER BY r.answered_at DESC LIMIT 1", (session_id, remote.STALE_SLACK, remote.STALE_SLACK)).fetchone()
    if not row:
        return _answered_by_key(conn, session_id)
    at, answer, mode, kind, reason = row
    # Esc ends the turn. A hook hands the decision to the agent, which goes on.
    return {"at": at, "reason": reason, "refused": kind == "permission" and answer == "n" and mode not in (remote.HOOK, "away") and not _went_on(conn, session_id, at)}


def _answered_by_key(conn: sqlite3.Connection, session_id: str | None) -> dict | None:
    """The same for a prompt of Codex, which has no request on record: the key from the web, after which the prompt was seen to close
    (tabscreen). It answers the one prompt that the wait is about, by the key of its hook, and only while its screen shows no other one
    (tabscreen.follow). A prompt that is not known for certain to be answered stays in sight."""
    row = conn.execute(
        "SELECT e.ts, json_extract(e.payload, '$.decision') FROM session_wait w JOIN agent_session s USING (session_id) "
        "JOIN event_log e ON e.ts >= w.since AND e.kind = 'web_screen_key' AND e.source = 'web' AND json_extract(e.payload, '$.session') = w.session_id "
        "AND json_extract(e.payload, '$.wait') = w.since AND json_extract(e.payload, '$.decision') IN ('y', 'n') "
        "AND json_extract(e.payload, '$.prompt') = w.tool_use_id AND json_extract(e.payload, '$.until') > ? "
        "WHERE w.session_id = ? AND w.cleared_at IS NULL AND w.reason = 'permission' AND s.agent = 'codex' "
        "AND (SELECT COUNT(*) FROM codex_pending_command c WHERE c.session_id = w.session_id AND c.created_at >= w.since) <= 1 "
        "AND NOT EXISTS (SELECT 1 FROM codex_pending_command c WHERE c.session_id = w.session_id AND c.created_at > e.ts) "
        "ORDER BY e.ts DESC LIMIT 1", (time.time(), session_id)).fetchone()
    return row and {"at": row[0], "reason": "permission", "refused": row[1] == "n" and not _went_on(conn, session_id, row[0])}


REFUSED_END = 30  # seconds in which a turn that a denial cancelled ends
REFUSED_HOOK = 2  # and in which the denied tool itself may still report


def _went_on(conn: sqlite3.Connection, session_id: str, at: float) -> bool:
    """Whether a hook came after the denial, other than the end of the turn: the agent does something else now. Its first command may take long,
    and no other hook comes until it ends. A notification is no such hook (hook-notify leaves last_seen_at alone)."""
    return conn.execute(
        "SELECT 1 FROM agent_session WHERE session_id = ?1 AND COALESCE(last_seen_at, 0) > ?2 + ?3 "
        "AND NOT (COALESCE(turn_ended_at, 0) BETWEEN ?2 - 1 AND ?2 + ?4 AND last_seen_at <= turn_ended_at)",
        (session_id, at, REFUSED_HOOK, REFUSED_END)).fetchone() is not None


def refused(conn: sqlite3.Connection, session_id: str | None) -> dict | None:
    """The same for a wait that is over: the denial, while it is still the last thing that happened in the session. The end of the turn clears
    the wait, and without this the agent looked busy for a moment, and later as if nobody knew why it had stopped."""
    from stoner import remote
    row = conn.execute(
        "SELECT s.at FROM (SELECT w.session_id, MAX(COALESCE((SELECT MAX(r.answered_at) FROM remote_ask r WHERE r.session_id = w.session_id "
        "AND r.kind = 'permission' AND r.state = 'done' AND r.answer = 'n' AND COALESCE(r.mode, '') NOT IN (?, 'away') "
        "AND r.answered_at BETWEEN w.since AND w.cleared_at), 0), "
        "COALESCE((SELECT MAX(e.ts) FROM event_log e WHERE e.ts BETWEEN w.since AND w.cleared_at + ? AND e.kind = 'web_screen_key' AND e.source = 'web' "
        "AND json_extract(e.payload, '$.session') = w.session_id AND json_extract(e.payload, '$.wait') = w.since "
        "AND json_extract(e.payload, '$.decision') = 'n'), 0)) AS at "
        "FROM session_wait w WHERE w.session_id = ? AND w.cleared_at IS NOT NULL AND w.reason = 'permission') s "
        "JOIN agent_session a USING (session_id) WHERE s.at > 0 AND a.ended_at IS NULL AND COALESCE(a.last_prompt_at, 0) <= s.at "
        "AND NOT EXISTS (SELECT 1 FROM delivery d WHERE d.session_id = a.session_id AND d.adapter = 'claude-rewake' AND d.status = 'delivered' "
        "AND d.delivered_at > s.at)", (remote.HOOK, LATE_SEC, session_id)).fetchone()
    return None if not row or _went_on(conn, session_id, row[0]) else {"at": row[0], "reason": "permission", "refused": True}


# ---------- 기록·풂 ----------

LATE_SEC = 10        # 푼 뒤 이 안에 온 Notification 은 이미 답한 창의 늦은 알림으로 봄 (async hook 순서 경쟁)
RESTORE_TRIES = 3    # 탭 되돌리기 시도 횟수 (실패하면 다음 hook 에서 다시)
# hook.py·native/src/bin/hook.rs 가 Python waittab.clear 로 넘길지 볼 때 쓰는 조건과 같음
PENDING_SQL = "cleared_at IS NULL OR restore_failures BETWEEN 1 AND 2"
# A caller that cannot move tabs inside its transaction leaves the restore for the mover or next hook.
DEFER_RESTORE_SQL = (
    "UPDATE session_wait SET cleared_at = ?, restore_failures = CASE WHEN target != '' THEN 1 ELSE 0 END "
    "WHERE session_id = ? AND cleared_at IS NULL"
)


def mark(conn: sqlite3.Connection, session_id: str, reason: str, now: float, *, move: bool = True,
         tool_use_id: str | None = None, dispatcher_key: str | None = None, reply_id: str | None = None) -> bool:
    """기다림 기록, move 면 탭 옮기기도. 기록만은 동기 PermissionRequest hook(창이 뜨기 전)에서,
    탭 옮기기는 async Notification hook 에서 (터미널 조회·이동이 권한 창을 늦추지 않게).
    방금 푼 기록에 늦게 온 Notification 이면 아무것도 안 함 (False)."""
    with conn:
        # 병렬 훅이 같은 대기를 열 때도 첫 기록만 쓰도록 INSERT 부터 실행.
        conn.execute("INSERT INTO session_wait (session_id, since, reason, tool_use_id, dispatcher_wait_key, reply_id) "
                     "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(session_id) DO NOTHING",
                     (session_id, now, reason, tool_use_id, dispatcher_key, reply_id))
        since, cleared_at, failures, waited_tool, prior_key, dispatcher_since = conn.execute(
            "SELECT since, cleared_at, restore_failures, tool_use_id, dispatcher_wait_key, dispatcher_wait_since "
            "FROM session_wait WHERE session_id = ?", (session_id,)).fetchone()
        if cleared_at is not None:
            if move and not tool_use_id and dispatcher_key is None and now - cleared_at < LATE_SEC:
                return False  # 늦게 온 Claude Notification
            if dispatcher_key is not None and dispatcher_key == prior_key and 0 <= now - cleared_at < LATE_SEC:
                # 같은 요청이 짧게 다시 열리면 이미 보낸 알림만 재사용. 지연은 새 since 부터 계산.
                dispatcher_since = since if dispatcher_since is None else dispatcher_since
            else:
                dispatcher_since = None
            conn.execute("UPDATE session_wait SET since = ?, reason = ?, tool_use_id = ?, reply_id = ?, cleared_at = NULL, "
                         "dispatcher_wait_key = ?, dispatcher_wait_since = ?, restore_failures = 0"
                         + ("" if failures else ", mode = NULL, target = NULL, origin = NULL, "
                            "origin_index = NULL, old_title = NULL") + " WHERE session_id = ?",
                         (now, reason, tool_use_id, reply_id, dispatcher_key, dispatcher_since, session_id))
        elif tool_use_id and tool_use_id != waited_tool:
            # 열린 대기에 새 확인 창(PermissionRequest, 다른 도구 키)이 옴: 앞 창의 대기가 정리 hook 누락으로 남은 것 →
            # 새 창이 대기를 이어받음 (since·탭 옮긴 기록은 그대로). Notification 은 tool_use_id 가 없어 여기에 안 옴
            conn.execute("UPDATE session_wait SET tool_use_id = ?, reason = ?, reply_id = NULL WHERE session_id = ? AND cleared_at IS NULL",
                         (tool_use_id, reason, session_id))
        elif move and not tool_use_id and dispatcher_key is None and (given := answered(conn, session_id)) \
                and (reason != given["reason"] or now - given["at"] >= LATE_SEC):
            # 답한 도구가 도는 동안 뜬 다른 창 (MCP 입력 요청 등). 답한 창의 늦은 알림이 아니면 새 대기
            conn.execute("UPDATE session_wait SET since = ?, reason = ?, tool_use_id = NULL, reply_id = NULL "
                         "WHERE session_id = ? AND cleared_at IS NULL", (now, reason, session_id))
        claimed = move and enabled(conn) and conn.execute(
            "UPDATE session_wait SET mode = 'pending' WHERE session_id = ? AND mode IS NULL AND cleared_at IS NULL",
            (session_id,)).rowcount
    if claimed:
        claimed_since = now if cleared_at is not None else since

        def move_claimed():
            try:
                _move(conn, session_id)
            finally:
                _clear(conn, session_id, now, None, None, retry_only=True)
            return True

        if not _safe(lambda: _locked(move_claimed) is not None):
            with conn:
                conn.execute("UPDATE session_wait SET mode = NULL WHERE session_id = ? AND since = ? "
                             "AND mode = 'pending' AND cleared_at IS NULL", (session_id, claimed_since))
    return True


def _finish(conn, session_id: str, now: float, keys: list[str], cwd: str | None) -> bool:
    """끝난 도구의 확인 창 기록에 표시 (remote._rivals·_moved_on). 함께 부른 다른 도구의 창이 아직 답을 기다리면
    대기를 그 창의 것으로 넘기고 True: hook 이 뒤바뀐 순서로 기록돼도 남은 창의 대기가 풀리지 않게.
    같은 명령이 여러 폴더에 있으면 그 폴더의 것. cd 한 명령은 끝난 뒤 cwd 가 달라 어느 것이 끝났는지 모름 → 표시하지 않음
    (남은 창에 다른 요청의 답이 들어가지 않게)."""
    answered = "(state = 'done' AND answered_at IS NOT NULL)"
    same = (f"FROM remote_ask WHERE session_id = ?2 AND wait_key IN (?3, ?4) AND closed_at IS NULL AND NOT ({answered} AND answer = 'n') "
            "AND state <> 'reissued' AND created_at >= COALESCE((SELECT last_prompt_at FROM agent_session WHERE session_id = ?2), 0) - 1")
    def pass_on(asked: float) -> bool:
        """대기를 함께 부른 다른 도구의, 아직 답을 기다리는 창으로 넘김."""
        return conn.execute(
            "UPDATE session_wait SET tool_use_id = r.wait_key FROM (SELECT wait_key FROM remote_ask WHERE session_id = ?1 "
            f"AND kind = 'permission' AND (mode IS NULL OR mode = 'away-key') AND wait_key NOT IN (?2, ?3) AND NOT {answered} "
            "AND closed_at IS NULL AND state <> 'reissued' AND ABS(COALESCE(origin_at, created_at) - ?4) < ?5 "
            "ORDER BY COALESCE(origin_at, created_at) LIMIT 1) r "
            "WHERE session_id = ?1 AND cleared_at IS NULL AND tool_use_id IN (?2, ?3)",
            (session_id, *keys, asked, TOGETHER_SEC)).rowcount > 0

    with conn:
        twins = conn.execute(f"SELECT cwd, command, MAX(COALESCE(origin_at, created_at)) {same} AND ?1 = ?1 GROUP BY cwd, command", (now, session_id, *keys)).fetchall()
        folders = {folder for folder, *_ in twins}
        if len(folders) > 1 and (cwd not in folders or any(re.search(r"\b(cd|pushd|popd)\b", command or "") for _, command, _ in twins)):
            return pass_on(max(at for *_, at in twins))  # 어느 쪽이 끝났는지 몰라도, 다른 창이 기다리면 '내 답 필요' 는 그대로
        ended = conn.execute(
            f"UPDATE remote_ask SET closed_at = ?1 WHERE token = (SELECT token {same} "
            f"ORDER BY cwd IS ?5 DESC, state = 'skipped', {answered} DESC, created_at LIMIT 1) "
            "RETURNING COALESCE(origin_at, created_at), cwd", (now, session_id, *keys, cwd)).fetchone()
        if ended is None:
            return False
        # 같은 요청을 guard 와 PermissionRequest 가 따로 남긴 것 (앞의 것은 skipped)
        conn.execute("UPDATE remote_ask SET closed_at = ? WHERE session_id = ? AND wait_key IN (?, ?) AND cwd IS ? AND closed_at IS NULL "
                     "AND state = 'skipped' AND ABS(created_at - ?) < ?", (now, session_id, *keys, ended[1], ended[0], TOGETHER_SEC))
        return pass_on(ended[0])


def clear(conn: sqlite3.Connection, session_id: str, now: float | None = None, *, event: str | None = None,
          tool_use_id: str | None = None, input_key: str | None = None, cwd: str | None = None) -> bool:
    """대기를 풀고 옮긴 탭을 되돌림. 풀 것도 되돌릴 것도 없으면 False.
    권한 확인한 도구가 기록돼 있으면 PostToolUse 는 그 도구 것만 풂 (병렬 도구 호출 중 다른 도구가 먼저 끝나도 그대로).
    그 도구는 tool_use_id 또는 (Claude 처럼 확인 창 입력에 ID 가 없으면) 도구 이름·입력 키(input_key)로 맞춤."""
    now = time.time() if now is None else now
    if event in ("PostToolUse", "PostToolUseFailure") and (done := [k for k in (tool_use_id, input_key) if k]):
        if _finish(conn, session_id, now, (done + done)[:2], cwd if isinstance(cwd, str) else None):
            return False
    # Read the restore record under the same lock as the asynchronous move.
    result = _locked(lambda: _clear(conn, session_id, now, event, tool_use_id, input_key=input_key),
                     wait=0.3 if event else 5.0)
    if result is not None:
        return result
    # A move may still be in flight. Clear the approval without racing its terminal command.
    post = event in ("PostToolUse", "PostToolUseFailure")
    keys = [k for k in (tool_use_id, input_key) if k] if post else []
    with conn:
        row = conn.execute(
            DEFER_RESTORE_SQL + " AND (? = 0 OR tool_use_id IS NULL OR tool_use_id = '' OR tool_use_id IN (?, ?)) "
            "RETURNING restore_failures",
            (now, session_id, int(bool(keys)), *(keys + [None, None])[:2]),
        ).fetchone()
    if row and row[0]:
        # The mover may have finished while the database update was being written.
        _locked(lambda: _clear(conn, session_id, now, event, tool_use_id, retry_only=True, input_key=input_key), wait=0)
    return row is not None


def reopen(conn, session_id: str, since: float, key: str, instead: str | None = None) -> bool:
    """본 대화의 활동으로 풀린 하위 에이전트 확인 창의 대기를 다시 엶 (remote.keep_subagent_waits). 그사이 다른 창의 대기가
    열렸거나 탭을 되돌리는 중이면 안 엶. 탭은 옮기지 않음: 본 대화가 계속 쓰는 탭임.
    이미 연 대기는 지금 앞에 떠 있는 다른 하위 에이전트의 창으로 바꿈 (instead: 지금 대기의 키)."""
    with conn:
        if instead:
            return conn.execute("UPDATE session_wait SET since = ?, tool_use_id = ? WHERE session_id = ? AND cleared_at IS NULL "
                                "AND tool_use_id = ?", (since, key, session_id, instead)).rowcount > 0
        return conn.execute(
            "UPDATE session_wait SET since = ?, reason = 'permission', tool_use_id = ?, reply_id = NULL, cleared_at = NULL, "
            "dispatcher_wait_key = NULL, dispatcher_wait_since = NULL, mode = NULL, target = NULL, origin = NULL, "
            "origin_index = NULL, old_title = NULL, restore_failures = 0 WHERE session_id = ? AND cleared_at IS NOT NULL AND restore_failures NOT BETWEEN 1 AND 2",
            (since, key, session_id)).rowcount > 0


def retry_restores(conn, now: float, live: dict[str, int]) -> None:
    """A final Stop may leave a restore pending with no subsequent hook."""
    pending = conn.execute(
        "SELECT session_id FROM session_wait WHERE cleared_at IS NOT NULL AND restore_failures BETWEEN 1 AND ?",
        (RESTORE_TRIES - 1,),
    ).fetchall()
    for (sid,) in pending:
        if sid in live:
            _locked(lambda sid=sid: _clear(conn, sid, now, None, None, retry_only=True), wait=0)


def _clear(conn, session_id: str, now: float, event: str | None, tool_use_id: str | None, *,
           retry_only: bool = False, input_key: str | None = None) -> bool:
    row = conn.execute("SELECT mode, target, origin, origin_index, old_title, cleared_at, restore_failures, tool_use_id, since "
                       "FROM session_wait WHERE session_id = ?", (session_id,)).fetchone()
    if not row:
        return False
    mode, target, origin, index, old_title, cleared_at, failures, waited_tool, since = row
    active = cleared_at is None
    if active and retry_only:
        return False
    if not active and not 1 <= failures < RESTORE_TRIES:
        return False
    keys = {k for k in (tool_use_id, input_key) if k}
    if active and event in ("PostToolUse", "PostToolUseFailure") and waited_tool and keys \
            and waited_tool not in keys:
        return False
    if active:
        with conn:
            released = conn.execute(
                "UPDATE session_wait SET cleared_at = ?, restore_failures = ? "
                "WHERE session_id = ? AND since = ? AND cleared_at IS NULL",
                (now, int(bool(mode and target)), session_id, since),
            ).rowcount
        if not released:
            return False
        cleared_at = now
    ok = True
    if mode and target:
        ok = _safe(lambda: _restore(conn, session_id, mode, target, origin, index, old_title, event=event))
    with conn:
        conn.execute("UPDATE session_wait SET restore_failures = ? WHERE session_id = ? AND since = ? AND cleared_at = ?",
                     (0 if ok else failures + 1, session_id, since, cleared_at))
    return True


def _safe(fn) -> bool:
    """fn 결과(None 이면 True). 예외는 hook-errors.log 에 남기고 False."""
    try:
        result = fn()
        return True if result is None else bool(result)
    except Exception:
        import traceback
        from stoner.channels import redact
        try:
            log = store.db_path().parent / "hook-errors.log"
            with log.open("a") as f:
                f.write(redact(f"{time.strftime('%F %T')} waittab\n{traceback.format_exc()}\n"))
        except OSError:
            pass
        return False


def _locked(fn, wait: float = 5.0):
    """탭 옮기기·되돌리기를 한 번에 하나씩. 잠금을 못 잡으면 콜백 없이 None."""
    import fcntl
    path = store.db_path().parent / "waittab.lock"
    try:
        f = open(path, "a")
    except OSError:
        return None
    try:
        with timing.measure("waittab_lock"):
            deadline = time.monotonic() + wait
            while True:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        return None
                    time.sleep(0.05)
        return fn()
    finally:
        f.close()


def _record(conn, session_id: str, mode: str | None, target: str | None, origin: str | None = None,
            index: int | None = None, old_title: str | None = None) -> bool:
    """옮기기 전에 되돌릴 정보를 먼저 남김 (옮기는 중에 hook 이 끊겨도 되돌릴 수 있게)."""
    with conn:
        return bool(conn.execute(
            "UPDATE session_wait SET mode = ?, target = ?, origin = ?, origin_index = ?, old_title = ? "
            "WHERE session_id = ? AND mode = 'pending' AND cleared_at IS NULL",
            (mode, target, origin, index, old_title, session_id),
        ).rowcount)


def _session(conn, session_id: str) -> tuple[int | None, str | None]:
    row = conn.execute("SELECT pid, title FROM agent_session WHERE session_id = ?", (session_id,)).fetchone()
    return (row[0], row[1]) if row else (None, None)


def _move(conn, session_id: str) -> None:
    if not conn.execute("SELECT 1 FROM session_wait WHERE session_id = ? AND mode = 'pending' AND cleared_at IS NULL",
                        (session_id,)).fetchone():
        return
    pid, title = _session(conn, session_id)
    term = adapters.terminal_of(pid, session_id)
    if term and term.kind == "cmux":
        _cmux_move(conn, session_id, term.id)
    elif term and term.kind == "herdr":
        _herdr_move(conn, session_id, term.id, title)
    elif term and term.kind == "orca" and not _set_on(conn):  # Orca 는 기본 안 함 (wait_tab 을 직접 on 으로 켜야 함)
        _record(conn, session_id, "none", None)
    elif term and term.kind == "orca":  # Orca 는 터미널을 다른 데로 옮길 수 없어 탭 제목만
        if _record(conn, session_id, "orca-title", term.id):
            run(["orca", "terminal", "rename", "--terminal", term.id, "--title", PREFIX + (title or session_id[:8])],
                timeout=TIMEOUT)
    elif term is None and (tty := _tty(pid)):
        if _record(conn, session_id, "tty-title", tty, old_title=title or ""):
            _write_title(tty, PREFIX + (title or session_id[:8]))
    else:
        _record(conn, session_id, "none", None)


def _restore(conn, session_id: str, mode: str, target: str, origin: str | None, index: int | None,
             old_title: str | None, *, event: str | None = None) -> bool:
    """되돌렸거나 되돌릴 게 없으면 True, 다시 시도해야 하면 False."""
    if mode in ("cmux-move", "herdr-move") and ingress.is_active_dispatcher(conn, session_id):
        return True  # 역할이 넘어오기 전에 옮긴 탭도 현재 workspace 에 둠
    if mode == "cmux-move":
        result = _cmux_back(conn, target, origin, index, old_title, session_id)
        _log(f"back {session_id[:8]} surface={target} origin={origin} event={event} -> {result}")
        return result
    elif mode == "cmux-title":
        exe = adapters.cmux_cli()
        if exe:
            args = ["rename-tab", "--surface", target, "--", old_title] if old_title else \
                ["tab-action", "--tab", target, "--action", "clear-name"]
            run([exe, *args], timeout=TIMEOUT, env=adapters._cmux_env())
    elif mode == "herdr-move":
        result = _herdr_back(conn, target, origin, old_title, session_id)
        _log(f"back {session_id[:8]} herdr terminal={target} origin={origin} event={event} -> {result}")
        return result
    elif mode == "herdr-title":
        run(["herdr", "pane", "rename", target, "--clear"], timeout=TIMEOUT)
    elif mode == "orca-title":  # 제목을 빼면 Orca 가 자동 제목으로 되돌림
        run(["orca", "terminal", "rename", "--terminal", target], timeout=TIMEOUT)
    elif mode == "tty-title":
        return _write_title(target, old_title or "")
    return True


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


def _cmux_spare_snapshot(exe: str, ws: dict, surface: str) -> tuple[dict, dict] | None:
    """Keep a managed workspace in place when moving out its last surface."""
    _cmux(exe, "new-surface", "--workspace", ws["id"], "--focus", "false")
    return locate(_tree(exe), surface)


def same_background_surface(ws: dict, surface: dict, found: tuple[dict, dict]) -> bool:
    here, tab = found
    return (here["id"] == ws["id"] and here.get("title") == ws.get("title")
            and tab.get("tty") == surface.get("tty") and not (here.get("selected") and tab.get("selected_in_pane")))


def supports_cmux_background_move(exe: str) -> bool:
    out = _cmux(exe, "capabilities")
    try:
        data = json.loads(out) if out else {}
    except ValueError:
        return False
    methods = data.get("methods") if isinstance(data, dict) else None
    return isinstance(methods, list) and "surface.move_background" in methods


def cmux_background_move(exe: str, surface: str, source: str, target: str) -> bool:
    params = {"surface_id": surface, "source_workspace_id": source, "workspace_id": target}
    return _cmux(exe, "rpc", "surface.move_background", json.dumps(params)) is not None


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
    from stoner import lanes
    if ws.get("title") not in lanes.names(conn).values():
        _record(conn, session_id, "none", None)
        return
    if (
        len(_surfaces(ws)) == 1 and ws.get("pinned") and lanes.enabled(conn)
        and not ingress.is_active_dispatcher(conn, session_id)
        and conn.execute("SELECT 1 FROM spawned_work WHERE session_id = ? AND closed_at IS NULL", (session_id,)).fetchone()
    ):
        fresh = _cmux_spare_snapshot(exe, ws, surface)
        if not fresh or not same_background_surface(ws, s, fresh):
            _record(conn, session_id, "none", None)
            return
        ws, s = fresh
    if len(_surfaces(ws)) <= 1:
        old = s.get("title") or ""
        if _record(conn, session_id, "cmux-title", surface, old_title=old):
            _cmux(exe, "rename-tab", "--surface", surface, "--", PREFIX + (old or session_id[:8]))
        return
    if ingress.is_active_dispatcher(conn, session_id):
        # 대기 기록은 유지하고 이동 예약만 해제. 역할이 넘어가면 다음 알림에서 옮길 수 있음.
        _record(conn, session_id, None, None)
        return
    if lanes.enabled(conn) and not any(w.get("title") == name for w in workspaces):
        prepared = lanes.ensure(conn, exe, workspaces)
        ws = next((w for w in prepared if w["id"] == ws["id"]), ws)
    guarded_move = supports_cmux_background_move(exe)
    workspaces = _tree(exe)
    fresh = locate(workspaces, surface)
    if (not fresh or not same_background_surface(ws, s, fresh)
            or fresh[0].get("title") == name or len(_surfaces(fresh[0])) <= 1):
        _record(conn, session_id, "none", None)
        return
    if ingress.is_active_dispatcher(conn, session_id):
        _record(conn, session_id, None, None)
        return
    ws, s = fresh
    index = s.get("index_in_pane", s.get("index"))
    if not _record(conn, session_id, "cmux-move", surface, origin=ws.get("id"), index=index, old_title=ws.get("title")):
        return
    _log(f"move {session_id[:8]} surface={surface} ({s.get('title') or ''}) from={ws.get('id')} ({ws.get('title') or ''})")
    target = next((w for w in workspaces if w.get("title") == name), None)
    if target and guarded_move:
        cmux_background_move(exe, surface, ws["id"], target["id"])
    elif target:
        _cmux(exe, "move-surface", "--surface", surface, "--workspace", target["id"], "--focus", "false")
    else:
        _cmux(exe, "move-tab-to-new-workspace", "--surface", surface, "--title", name, "--focus", "false")


def _cmux_back(conn, surface: str, origin: str | None, index: int | None, origin_title: str | None,
               session_id: str | None = None) -> bool:
    """원래 자리가 레인 workspace(옛 stoner-work 포함)면 원래 자리 대신 지금 상태의 레인으로 (lanes.restore_workspace)."""
    from stoner import lanes
    exe = adapters.cmux_cli()
    if not exe:
        return False
    workspaces = _tree(exe)
    found = locate(workspaces, surface)
    if not found:
        return False  # cmux 트리가 일부만 보일 수 있으므로 다음 hook 에서 다시 시도
    here, _ = found
    if here.get("title") != wait_workspace(conn):
        return True  # 사용자가 이미 다른 데로 옮김
    if session_id and ingress.is_active_dispatcher(conn, session_id):
        return True
    if here.get("pinned") and lanes.enabled(conn) and len(_surfaces(here)) == 1:
        fresh = _cmux_spare_snapshot(exe, here, surface)
        if not fresh or fresh[0]["id"] != here["id"] or len(_surfaces(fresh[0])) <= 1:
            return False
    lane = lanes.restore_workspace(conn, session_id, origin_title, time.time()) if session_id else None
    destination = None
    if lane:
        workspaces = lanes.ensure(conn, exe, workspaces)
        dest = next((w for w in workspaces if w.get("title") == lane), None)
        destination = dest["id"] if dest else None
        tries = [["move-surface", "--surface", surface, "--workspace", destination]] if destination else \
            [["move-tab-to-new-workspace", "--surface", surface, "--title", lane]]
    elif origin and any(w.get("id") == origin for w in workspaces):
        destination = origin
        base = ["move-surface", "--surface", surface, "--workspace", origin]
        tries = [base + ["--index", str(index)], base] if index is not None else [base]
    else:  # 원래 workspace 가 없어짐 → 같은 이름으로 새로
        tries = [["move-tab-to-new-workspace", "--surface", surface, "--title", origin_title or "stoner"]]
    # With lanes enabled, the wait workspace is kept even when the last tab leaves.
    confirm_from_reply = bool(destination and destination != here.get("id") and lanes.enabled(conn))
    output_flags = ("--json", "--id-format", "both") if confirm_from_reply else ()
    for args in tries:  # --index 가 그 사이 줄어든 탭 수보다 크면 실패할 수 있어 없이 한 번 더
        if session_id and ingress.is_active_dispatcher(conn, session_id):
            return True
        # The user may have switched tabs since the snapshot. Let cmux keep its current selection.
        reply = _cmux(exe, *output_flags, *args, "--focus", "false")
        if confirm_from_reply and reply:
            try:
                moved = json.loads(reply)
            except ValueError:
                moved = None
            if isinstance(moved, dict) and moved.get("surface_id") == surface and moved.get("workspace_id") == destination:
                return True
        now_tree = _tree(exe)
        after_move = locate(now_tree, surface)
        if after_move and after_move[0].get("id") != here.get("id"):
            left = next((w for w in now_tree if w.get("id") == here.get("id")), None)
            if left is not None and not _surfaces(left) and not lanes.enabled(conn):
                _cmux(exe, "close-workspace", "--workspace", here["id"])  # 비었으면 정리 (실행 중 프로세스가 있으면 cmux 가 거부)
            return True
    return False


def _log(line: str) -> None:
    """탭 옮기기·되돌리기 결정 한 줄 (화면이 엉뚱한 데로 튈 때 원인 확인용). 실패는 무시."""
    try:
        with (store.db_path().parent / "waittab.log").open("a") as f:
            f.write(f"{time.strftime('%F %T')} {line}\n")
    except OSError:
        pass


# ---------- herdr ----------

HERDR_AUTO_LABEL = re.compile(r"\d+( · |$)")


def _herdr(*args: str) -> dict | None:
    out = run(["herdr", *args], timeout=TIMEOUT)
    try:
        return json.loads(out)["result"] if out else None
    except (ValueError, KeyError, TypeError):
        return None


def _herdr_state() -> tuple[list[dict], list[dict], list[dict]] | None:
    """(workspaces, tabs, panes). 조회 실패면 None."""
    ws, tabs, panes = _herdr("workspace", "list"), _herdr("tab", "list"), _herdr("pane", "list")
    if not (ws and tabs and panes):
        return None
    return ws.get("workspaces") or [], tabs.get("tabs") or [], panes.get("panes") or []


def _herdr_viewing(ws: dict | None, pane: dict) -> bool:
    return bool(ws and ws.get("focused") and ws.get("active_tab_id") == pane.get("tab_id"))


def _herdr_move(conn, session_id: str, pane_id: str, title: str | None) -> None:
    from stoner import lanes
    state = _herdr_state()
    pane = next((x for x in state[2] if x.get("pane_id") == pane_id), None) if state else None
    if not pane:
        _record(conn, session_id, "none", None)
        return
    workspaces, tabs, _ = state
    ws = next((w for w in workspaces if w.get("workspace_id") == pane.get("workspace_id")), None)
    tab = next((x for x in tabs if x.get("tab_id") == pane.get("tab_id")), None)
    name = wait_workspace(conn)
    if (not ws or not tab or ws.get("label") not in lanes.names(conn).values()
            or ws.get("label") == name or _herdr_viewing(ws, pane)):
        _record(conn, session_id, "none", None)  # 이미 모아 둔 곳이거나 사용자가 보고 있는 탭
        return
    if tab.get("pane_count", 1) > 1 or ws.get("tab_count", 1) <= 1 or not pane.get("terminal_id"):
        # 분할을 깨거나 빈 workspace 를 남기지 않게 이름만
        if _record(conn, session_id, "herdr-title", pane_id):
            run(["herdr", "pane", "rename", pane_id, PREFIX + (title or session_id[:8])], timeout=TIMEOUT)
        return
    if ingress.is_active_dispatcher(conn, session_id):
        _record(conn, session_id, None, None)
        return
    label = tab.get("label") or ""
    if not _record(conn, session_id, "herdr-move", pane["terminal_id"], origin=ws["workspace_id"], old_title=label):
        return
    _log(f"move {session_id[:8]} herdr pane={pane_id} ({label}) from={ws['workspace_id']} ({ws.get('label') or ''})")
    target = next((w for w in workspaces if w.get("label") == name), None)
    tab_label = PREFIX + (label or title or session_id[:8])
    if target:
        run(["herdr", "pane", "move", pane_id, "--new-tab", "--workspace", target["workspace_id"], "--label", tab_label,
             "--no-focus"], timeout=TIMEOUT)
    else:
        run(["herdr", "pane", "move", pane_id, "--new-workspace", "--label", name, "--tab-label", tab_label,
             "--no-focus"], timeout=TIMEOUT)


def _herdr_back(conn, terminal: str, origin: str | None, label: str | None, session_id: str | None = None) -> bool:
    """원래 workspace 가 레인 workspace 면 원래 자리 대신 지금 상태의 레인으로 (lanes.restore_workspace)."""
    from stoner import lanes
    state = _herdr_state()
    if not state:
        return False
    workspaces, tabs, panes = state
    pane = next((x for x in panes if x.get("terminal_id") == terminal), None)
    if not pane:
        return True  # 닫힘
    here = next((w for w in workspaces if w.get("workspace_id") == pane.get("workspace_id")), None)
    if not here or here.get("label") != wait_workspace(conn):
        return True  # 사용자가 이미 다른 데로 옮김
    viewing = _herdr_viewing(here, pane)
    order = [x for x in tabs if x.get("workspace_id") == here["workspace_id"]]
    rest = [x for x in order if x.get("tab_id") != pane.get("tab_id")]
    nxt = None
    if viewing and store.get_setting(conn, AFTER, "next").strip().lower() != "follow" and rest:
        at = next((i for i, x in enumerate(order) if x.get("tab_id") == pane.get("tab_id")), 0)
        nxt = next((x for x in order[at + 1:]), rest[-1])
    focus = "--focus" if viewing and nxt is None else "--no-focus"
    # herdr 가 붙인 자동 이름("3 · prod › claude › …")은 되돌릴 때 고정하지 않음 (그대로 두면 자동으로 다시 붙음)
    keep = label if label and not HERDR_AUTO_LABEL.match(label) else None
    origin_label = next((w.get("label") for w in workspaces if w.get("workspace_id") == origin), None)
    lane = lanes.restore_workspace(conn, session_id, origin_label, time.time()) if session_id else None
    dest = next((w for w in workspaces if w.get("label") == lane), None) if lane else None
    if lane and dest:
        args = ["--new-tab", "--workspace", dest["workspace_id"], *(["--label", keep] if keep else [])]
    elif lane:
        args = ["--new-workspace", "--label", lane, *(["--tab-label", keep] if keep else [])]
    elif origin and any(w.get("workspace_id") == origin for w in workspaces):
        args = ["--new-tab", "--workspace", origin, *(["--label", keep] if keep else [])]
    else:  # 원래 workspace 가 없어짐 → 새로
        args = ["--new-workspace", "--label", "stoner", *(["--tab-label", keep] if keep else [])]
    if session_id and ingress.is_active_dispatcher(conn, session_id):
        return True
    if not _herdr("pane", "move", pane["pane_id"], *args, focus):
        return False
    if not rest and not lanes.enabled(conn):
        run(["herdr", "workspace", "close", here["workspace_id"]], timeout=TIMEOUT)  # 비었으면 정리
    elif nxt is not None:
        run(["herdr", "tab", "focus", nxt["tab_id"]], timeout=TIMEOUT)
    return True


# ---------- 그 밖의 터미널: 창 제목 ----------

TTY_RE = re.compile(r"/dev/(ttys\d+|pts/\d+)")


def _tty(pid: int | None) -> str | None:
    if not pid:
        return None
    tty = (run(["ps", "-o", "tty=", "-p", str(pid)], timeout=TIMEOUT) or "").strip()
    path = f"/dev/{tty}"
    return path if TTY_RE.fullmatch(path) else None


def _write_title(tty: str, title: str) -> bool:
    if not TTY_RE.fullmatch(tty):  # DB 값이라 터미널 장치 경로만 (다른 파일에 쓰지 않게)
        return False
    clean = "".join(ch for ch in title if ch >= " " and ch != "\x7f")[:120]
    fd = os.open(tty, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        data = f"\x1b]2;{clean}\x07".encode()
        return os.write(fd, data) == len(data)
    except BlockingIOError as exc:
        if exc.errno != errno.EAGAIN:
            raise
        return False
    finally:
        os.close(fd)
