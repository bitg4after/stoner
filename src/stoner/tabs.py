"""stoner 가 띄운 세션의 터미널 탭 닫기 (`stoner close`, failover.close_old).

에이전트 세션은 터미널 탭을 직접 닫지 못함 (cmux 탭 닫기는 Claude 권한 확인에 걸림) → stoner 가 대신 닫되, 닫아도 되는지는
stoner 가 기록으로 확인함 (부르는 세션의 말을 믿지 않음):
  - stoner 가 띄운 기록이 있는 세션만: `--to new` 작업 세션(spawned_work) · 디스패처로 띄운 세션(spawned_session).
    사용자가 직접 연 탭은 닫지 않음
  - 지금 디스패처는 닫지 않음
  - 작업 세션은 끝났을 때만: 그 세션 앞으로 온 handoff 가 모두 끝난 상태(completed·failed·declined)이고 못 받은 메시지가 없음.
    옛 디스패처는 못 받은 메시지를 지금 디스패처로 옮긴 뒤 닫음
  - 쉬고 있을 때만: 프로세스 목록으로 확인한 그 세션의 터미널 화면에 작업 중·확인 창 표시가 없고 최근 hook 활동이 없음
닫으면 그 탭의 에이전트 프로세스도 끝남. 대화는 남아서 `claude --resume <ID>` (Codex 는 `codex resume <ID>`) 로 다시 열 수 있음.
끝난 작업 세션은 감시기가 자동으로도 닫음 (close_done, work_close_sec): 위 조건에 더해 끝난 뒤 그만큼 활동이 없고
응답 대기·마지막 글의 질문·커밋 안 한 변경·미해결 담당 요청·닫힘을 확인하지 못한 작성 PR 이 없을 때만."""
import os
import re
import sqlite3
import subprocess
import time

from stoner import adapters, i18n, store, watchdog

_EN = {
    "모르는 세션": "unknown session",
    "세션 ID 앞부분이 여러 세션과 맞음": "the ID prefix matches several sessions",
    "stoner 가 띄운 세션이 아님 (사용자가 연 탭은 닫지 않음)": "not a session stoner spawned (tabs the user opened are never closed)",
    "stoner 가 이미 한 번 닫은 세션 (다시 연 탭은 닫지 않음)":
        "stoner already closed this session once (a reopened tab is never closed)",
    "지금 dispatcher 는 닫지 않음": "the current dispatcher is never closed",
    "프로세스 없음 (이미 끝난 세션)": "no process (the session has already ended)",
    "끝나지 않은 일 있음: {ids} (그 세션이 stoner ack <id> --state completed 한 뒤에)":
        "unfinished work: {ids} (after that session runs stoner ack <id> --state completed)",
    "아직 못 받은 메시지 {n}건": "{n} undelivered messages",
    "못 받은 메시지를 넘겨받을 dispatcher 없음": "no dispatcher to take over its undelivered messages",
    "방금까지 활동함 (최근 {sec}초 안)": "active within the last {sec}s",
    "화면을 확인하지 못함": "its screen could not be read",
    "확인 창이 떠 있음 — 그 탭에서 답해야 함": "stopped at a prompt — answer it in that tab",
    "작업 중": "working",
    "마지막 글을 읽지 못함 (대화 기록 없음)": "its last message could not be read (no transcript)",
    "터미널 닫기 실패": "closing the terminal failed",
    "닫음 (다시 열기: {cmd})": "closed (reopen: {cmd})",
    "끝난 일 없음": "no finished work",
    "끝난 뒤 {sec}초가 안 지남": "less than {sec}s since it finished",
    "응답 대기 중": "waiting for a response",
    "마지막 글이 질문으로 끝남": "its last message ends with a question",
    "커밋 안 한 변경 있음: {path}": "uncommitted changes: {path}",
    "맡은 요청이 아직 열려 있음": "an assigned request is still open",
    "실행 요청 #{id} 의 결과를 기다리는 중": "waiting for the result of run request #{id}",
    "작성 PR 이 열려 있음: {url}": "the PR it created is open: {url}",
    "작성 PR 상태를 확인하지 못함 (gh 로 읽지 못함): {url}": "could not read the PR it created with gh: {url}",
    "작성 PR 상태를 아직 확인하지 않음: {url}": "the PR it created has not been checked yet: {url}",
    "지금 보고 있는 탭": "the tab is in view",
    "아직 시작하지 않은 세션이라 탭을 확인할 수 없음 — 그 탭에서 직접 닫기":
        "this session has not begun, so its tab cannot be verified — close it in the tab itself",
    "stoner 작업 공간 밖 탭 (개인 작업 공간은 닫지 않음)": "tab outside stoner workspaces (personal workspaces are not closed)",
    "끝난 탭이 아님": "not a finished tab",
    "stoner 가 띄우지 않은 세션 — top 웹 '끝난 탭'에서 하나씩 닫기":
        "not a session stoner spawned — close it one at a time from 'Finished tabs' in top web",
    "닫을 수 있음 ({n}개) — 아직 안 닫음": "can close ({n}) — not closed yet",
    "닫을 수 있음 (0개)": "can close (0)",
    "닫기: stoner close {ids}": "to close: stoner close {ids}",
    "자동으로는 안 닫음 ({n}개) — stoner 가 띄운 탭은 확인한 뒤 닫기: stoner close <ID>": "not closed automatically ({n}) — for a tab stoner started, check, then: stoner close <ID>",
}
t = i18n.translator(_EN)

OPEN_STATES = ("submitted", "accepted", "working")
WORK_KEEP_SEC = 30 * 86400  # 작업 세션을 띄운 기록을 이만큼 남김


def record_work(conn: sqlite3.Connection, session_id: str, now: float, title: str | None = None,
                launch_expires_at: float | None = None, *, engine: str | None = None, cwd: str | None = None,
                handoff_id: str | None = None, launcher: str | None = None,
                options: str | None = None) -> None:
    """`--to new` 로 띄운 작업 세션 기록 (ingress.handoff_new). title 은 넘긴 일의 제목(work_title). 커밋은 부른 쪽.
    launch_expires_at: Codex 기동 예약 만료 시각 (그때까지 SessionStart 가 없으면 기동 실패, assignment._launching).
    launcher: 띄운 도구 (cmux·herdr …). launchcheck 가 떴는지 확인함. options: 기동 옵션 (herdr_resume.options)."""
    conn.execute("DELETE FROM spawned_work WHERE spawned_at < ?", (now - WORK_KEEP_SEC,))
    conn.execute("INSERT OR REPLACE INTO spawned_work (session_id, spawned_at, title, launch_expires_at, engine, cwd, "
                 "handoff_id, launcher, options) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (session_id, now, title, launch_expires_at, engine, cwd, handoff_id, launcher, options))


BACKFILL_KEY = "spawned_work_backfilled"
BACKFILL_SEC = 30.0  # handoff 를 만든 뒤 이 안에 시작한 세션만 --to new 로 띄운 것으로 봄


def backfill_work(conn: sqlite3.Connection, now: float) -> int:
    """spawned_work 가 없던 버전에서 --to new 로 띄운 세션을 한 번만 채워 넣음. 넣은 수.
    dispatcher 가 보낸 handoff 가 그 세션이 시작하기 전에 만들어졌고 BACKFILL_SEC 안에 세션이 시작된 경우만 —
    아직 없는 세션 주소로 보내는 것은 --to new 뿐이라 사용자가 연 세션은 들어가지 않음."""
    if store.get_setting(conn, BACKFILL_KEY, ""):
        return 0
    from stoner import mailbox
    # 디스패처 기록은 띄울 때 ID 로 남고 메시지 발신자는 이어진 세션 ID 로 바뀌므로 둘 다 봄
    ids = {r[0] for r in conn.execute(mailbox.DISPATCHERS)}
    ids |= {store.resolve_session(conn, sid) for sid in ids}
    with conn:
        n = conn.execute(
            "INSERT OR IGNORE INTO spawned_work (session_id, spawned_at) "
            "SELECT m.to_value, MIN(m.created_at) FROM message m JOIN agent_session a ON a.session_id = m.to_value "
            f"WHERE m.kind = 'handoff' AND m.to_type = 'session' AND m.sender IN ({','.join('?' * len(ids))}) "
            "AND a.started_at >= m.created_at AND a.started_at <= m.created_at + ? AND m.created_at >= ? "
            "GROUP BY m.to_value", (*ids, BACKFILL_SEC, now - WORK_KEEP_SEC)).rowcount
        store.set_setting(conn, BACKFILL_KEY, repr(now))
    return n


TABLES = {"work": "spawned_work", "dispatcher": "spawned_session"}


def kind_of(conn: sqlite3.Connection, sid: str) -> tuple[str | None, bool]:
    """stoner 가 띄운 기록: ('work' | 'dispatcher' | None(기록 없음 → 닫지 않음), stoner 가 이미 한 번 닫았는지)."""
    for kind, table in TABLES.items():
        row = conn.execute(f"SELECT closed_at FROM {table} WHERE session_id = ?", (sid,)).fetchone()
        if row:
            return kind, row[0] is not None
    return None, False


def find(conn: sqlite3.Connection, ref: str) -> list[str]:
    """세션 ID 또는 그 앞부분(8자 이상)과 맞는 세션 ID 들."""
    if len(ref) < 8:
        return []
    return [r[0] for r in conn.execute("SELECT session_id FROM agent_session WHERE substr(session_id, 1, ?) = ? LIMIT 2",
                                       (len(ref), ref))]


def reopen(conn: sqlite3.Connection, sid: str) -> str:
    """닫은 세션을 다시 여는 명령 (그 세션의 에이전트에 맞게)."""
    row = conn.execute("SELECT agent FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    return f"codex resume {sid}" if row and row[0] == "codex" else f"claude --resume {sid}"


def idle_terminal(s: watchdog.Session, pid: int, now: float, idle_sec: float, *,
                  in_herdr=False) -> tuple[adapters.Term | None, str]:
    """그 세션이 도는 터미널 — 분명히 쉬고 있을 때만 (아니면 None 과 이유). pid 는 프로세스 목록으로 확인한 값이어야 함
    (기록된 pid 는 다른 프로세스가 물려받았을 수 있음). 화면을 못 읽으면 쉬는지 알 수 없으므로 None."""
    from stoner import remote
    if now - s.last_seen_at < idle_sec:
        return None, t("방금까지 활동함 (최근 {sec}초 안)", sec=int(idle_sec))
    term = adapters.herdr_terminal(s.session_id) if in_herdr else adapters.terminal_of(pid, s.session_id)
    scr = remote._screen(term) if term else ""
    # 작업 중 표시는 대소문자를 가리지 않고 봄 (ingress.nudge 가 Codex 화면을 볼 때와 같음)
    if not scr.strip():
        return None, t("화면을 확인하지 못함")
    if any(m in scr for m in remote.DIALOG_MARKS):
        return None, t("확인 창이 떠 있음 — 그 탭에서 답해야 함")
    if any(m in scr.lower() for m in watchdog.BUSY_MARKS):
        return None, t("작업 중")
    return term, ""


def _background(term: adapters.Term) -> bool:
    from stoner import waittab
    if term.kind == "cmux" and (exe := adapters.cmux_cli()):
        pair = waittab.locate(waittab._tree(exe), term.id)
        if pair:
            ws, surface = pair
            return ws.get("selected") is False or surface.get("selected_in_pane") is False
    if term.kind == "herdr" and (state := waittab._herdr_state()):
        pane = next((p for p in state[2] if p.get("pane_id") == term.id), None)
        ws = next((w for w in state[0] if pane and w.get("workspace_id") == pane.get("workspace_id")), None)
        if ws and "focused" in ws and ws.get("active_tab_id"):
            return not waittab._herdr_viewing(ws, pane)
    return False


def close(conn: sqlite3.Connection, sid: str, now: float, live=None, idle_sec: float | None = None, *,
          preview=False, automatic=False, explicit=False, _prs_read=False) -> tuple[bool, str]:
    """그 세션의 터미널 탭을 닫음. (닫았는지, 결과 또는 닫지 않은 이유). idle_sec: 이만큼 hook 활동이 없어야 쉬는 것으로 봄
    (기본 watchdog_busy_sec). explicit: 운영자가 top 웹에서 그 탭 하나를 골라 닫음 — stoner 가 띄우지 않은 세션도
    작업 세션과 같은 조건으로 닫음 (닫은 기록은 띄운 기록 표에만 남으므로 이때는 안 남음)."""
    from stoner import agents, ingress, remote
    kind, closed = kind_of(conn, sid)
    if not kind and not explicit:
        return False, t("stoner 가 띄운 세션이 아님 (사용자가 연 탭은 닫지 않음)")
    if closed:  # 그 뒤에 살아 있다면 사용자가 claude --resume 으로 다시 연 것 (같은 세션 ID) → 사용자 탭
        return False, t("stoner 가 이미 한 번 닫은 세션 (다시 연 탭은 닫지 않음)")
    role = ingress.get_role(conn)
    if role and role.session_id == store.resolve_session(conn, sid):
        return False, t("지금 dispatcher 는 닫지 않음")
    live = agents.live_sessions() if live is None else live
    pid = store.live_ids(conn, live).get(sid)
    s = watchdog.load_session(conn, sid)
    if not pid or not s or s.continued_in:
        return False, t("프로세스 없음 (이미 끝난 세션)")
    unread = [m for m, _ in watchdog.undelivered(conn, now).get(sid, [])]
    if kind in ("work", None):
        left = [r[0] for r in conn.execute(
            f"SELECT id FROM message WHERE to_type = 'session' AND to_value = ? AND kind = 'handoff' "
            f"AND state IN ({','.join('?' * len(OPEN_STATES))}) AND (expires_at IS NULL OR expires_at > ?) "
            "ORDER BY created_at", (sid, *OPEN_STATES, now))]
        if left:
            return False, t("끝나지 않은 일 있음: {ids} (그 세션이 stoner ack <id> --state completed 한 뒤에)",
                            ids=" ".join(f"#{m}" for m in left[:5]))
        if unread:
            return False, t("아직 못 받은 메시지 {n}건", n=len(unread))
    elif unread and not role:
        return False, t("못 받은 메시지를 넘겨받을 dispatcher 없음")
    idle_sec = watchdog.setting(conn, "watchdog_busy_sec") if idle_sec is None else idle_sec
    term, busy = idle_terminal(s, pid, now, idle_sec, in_herdr=store.session_in_herdr(conn, sid))
    if not term:
        return False, busy
    if automatic:
        from stoner import tasks
        if tasks.has_open_for_session(conn, sid):
            return False, t("맡은 요청이 아직 열려 있음")
    workspaces = None
    if automatic and term.kind in ("cmux", "herdr"):
        from stoner import lanes
        workspaces = lanes.managed_workspaces(conn)
        if preview or kind == "dispatcher":
            from stoner import worktree_tabs
            allowed = (worktree_tabs.herdr_managed(term.id, workspaces) if term.kind == "herdr"
                       else remote._cmux_close_args(term.id, workspaces))
            if not allowed:
                return False, t("stoner 작업 공간 밖 탭 (개인 작업 공간은 닫지 않음)") if preview else sid
    closed_prs = [r[0] for r in conn.execute(
        "SELECT sp.url FROM session_pr sp JOIN pull_request p ON p.url = sp.url WHERE sp.session_id = ? AND p.state = 'CLOSED' "
        "AND NOT EXISTS (SELECT 1 FROM watchdog w WHERE w.kind = ? AND w.ref = sp.url AND w.since > ? AND w.attempts = 0)",
        (sid, PR_KIND, now - PR_FRESH_SEC))] if automatic and not _prs_read else []
    if closed_prs:
        # CLOSED can reopen after the last check. MERGED is terminal. The network call comes after the local checks:
        # the watch round repeats this for a tab that stays open for another reason.
        began = time.monotonic()
        unread = check_prs(conn, now, closed_prs)
        for url in closed_prs:
            if url in unread:
                return False, t("작성 PR 상태를 확인하지 못함 (gh 로 읽지 못함): {url}", url=url)
            if conn.execute("SELECT state FROM pull_request WHERE url = ?", (url,)).fetchone()[0] == "OPEN":
                return False, t("작성 PR 이 열려 있음: {url}", url=url)
        # 읽는 몇 초 사이에 새 일이 오거나 사용자가 입력했을 수 있음 → 위 검사를 처음부터 다시
        return close(conn, sid, now + time.monotonic() - began, live, idle_sec, preview=preview, automatic=True,
                     explicit=explicit, _prs_read=True)
    if preview:
        return _background(term), sid
    if kind == "dispatcher" and role:
        with conn:
            ingress.readdress(conn, role.session_id, now, old_sid=sid)
    if not (remote.close(term, workspaces=workspaces) if workspaces else remote.close(term)):
        return False, t("터미널 닫기 실패")
    if kind:
        with conn:  # 한 번만 닫음: 닫은 기록은 띄운 기록과 같이 남음 (사용자가 다시 연 뒤에 또 닫지 않게)
            conn.execute(f"UPDATE {TABLES[kind]} SET closed_at = ? WHERE session_id = ?", (now, sid))
    return True, t("닫음 (다시 열기: {cmd})", cmd=reopen(conn, sid))


def close_ref(conn: sqlite3.Connection, ref: str, now: float, live=None) -> tuple[bool, str, str]:
    """`stoner close <세션 ID 또는 앞부분>`: (닫았는지, 세션 이름, 결과 또는 이유)."""
    from stoner import remote
    found = find(conn, ref)
    if len(found) != 1:
        started = not found and len(ref) >= 8 and conn.execute(
            "SELECT COALESCE(title, session_id) FROM spawned_work WHERE substr(session_id, 1, ?) = ?", (len(ref), ref)).fetchone()
        if started:
            return False, f"{started[0]} ({ref[:8]})", t("아직 시작하지 않은 세션이라 탭을 확인할 수 없음 — 그 탭에서 직접 닫기")
        return False, ref, t("세션 ID 앞부분이 여러 세션과 맞음") if found else t("모르는 세션")
    ok, text = close(conn, found[0], now, live)
    return ok, remote._name(conn, found[0]), text


FINISHED_STATES = ("completed", "failed", "declined")
# 마지막 글이 이렇게 끝나면 사용자에게 물은 것으로 봄 (틀려도 안 닫는 쪽으로만 틀림)
QUESTION_END = re.compile(r"(\?|？|까요)[\s*_.)!]*$")


def _done_at(conn: sqlite3.Connection, sid: str) -> float | None:
    """그 세션에 넘긴 일이 마지막으로 끝난(ack) 시각. 끝난 일이 없으면 None."""
    row = conn.execute(
        "SELECT MAX(d.acked_at) FROM message m JOIN delivery d ON d.message_id = m.id AND d.session_id = ?1 "
        f"WHERE m.kind = 'handoff' AND m.to_type = 'session' AND m.to_value = ?1 "
        f"AND m.state IN ({','.join('?' * len(FINISHED_STATES))})", (sid, *FINISHED_STATES)).fetchone()
    return row[0] if row else None


def _asks(conn: sqlite3.Connection, sid: str) -> bool | None:
    """마지막 assistant 글이 질문 또는 승인 요청으로 끝나는지. Claude 대화 기록을 못 찾으면 None (물었는지 모름).
    Codex 는 기록 형식이 달라 안 봄."""
    from stoner import account, lanes, remote
    row = conn.execute("SELECT agent FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    if row and row[0] == "codex":
        return False
    path = account.transcript_of(sid)
    if not path:
        return None
    text = remote.last_assistant_text(path).strip()
    return bool(QUESTION_END.search(text)) or lanes.asks_approval(text)


def _git(path: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", path, *args], capture_output=True, text=True, timeout=10, check=False)


def _dirty(conn: sqlite3.Connection, sid: str) -> str | None:
    """그 세션이 작업한 worktree·시작 폴더 가운데 커밋 안 한 변경이 있는 곳 (확인 실패도 변경으로 봄). 없으면 None.
    읽기만 한 worktree(worked_at 없음)·없어진 폴더·작업 폴더가 아닌 곳(bare 저장소 루트 등)은 건너뜀.
    기준 checkout(worktree.is_base — prod·main 등 여러 세션이 같이 씀)은 추적 안 하는 파일은 안 보고 수정된 추적 파일만 봄."""
    paths = [r[0] for r in conn.execute(
        "SELECT worktree_path FROM session_worktree WHERE session_id = ? AND worked_at IS NOT NULL", (sid,))]
    row = conn.execute("SELECT start_cwd FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    paths += [row[0]] if row and row[0] else []
    for path in dict.fromkeys(paths):
        if not os.path.isdir(path):
            continue
        try:
            if _git(path, "rev-parse", "--is-inside-work-tree").stdout.strip() != "true":  # bare 루트는 0 + false
                continue
            base = conn.execute("SELECT is_base FROM worktree WHERE path = ?", (path,)).fetchone()
            r = _git(path, "status", "--porcelain", *(["--untracked-files=no"] if base and base[0] else []))
        except (OSError, subprocess.SubprocessError):
            return path
        if r.returncode != 0 or r.stdout.strip():
            return path
    return None


# session_pr records observed creation. Links in messages and worktree visits do not assign ownership.
_BLOCKING_PR = ("FROM session_pr sp LEFT JOIN pull_request p ON p.url = sp.url "
                "WHERE (p.state IS NULL OR p.state NOT IN ('CLOSED', 'MERGED'))")
PR_KIND = "pr-check"        # watchdog 기록 종류: 탭 닫기를 막는 PR 을 마지막으로 확인한 시각 (ref = PR 주소)
PR_FRESH_SEC = 60.0         # 이 안에 읽은 닫힌 PR 은 탭을 닫기 직전에 또 읽지 않음
PR_CHECK_SEC = 3600.0       # 같은 PR 은 이만큼 지나야 다시 확인
PR_SEEN_DAYS = 14           # 이보다 오래 조용한 세션의 PR 은 감시기가 확인하지 않음


def check_prs(conn: sqlite3.Connection, now: float, urls: list[str]) -> set[str]:
    """이 PR 들을 지금 GitHub 에서 읽어 기록. 못 읽은 주소를 돌려줌. 탭 정리가 `stoner sync` 에 기대지 않게 함: 주기 sync 가
    없는 기기에서는 머지된 PR 이 계속 '열림' 으로 남아 끝난 탭이 하나도 안 닫혔음 (2026-12-24)."""
    from concurrent.futures import ThreadPoolExecutor

    from stoner import sync
    if not urls:
        return set()
    with ThreadPoolExecutor(min(8, len(urls))) as pool:
        fetched = list(zip(urls, pool.map(lambda url: sync.gh_pr(url, timeout=5), urls)))
    with conn:  # attempts 1 = 못 읽음
        sync.record_prs(conn, now, fetched)
        conn.executemany("INSERT INTO watchdog (kind, ref, since, attempts) VALUES (?, ?, ?, ?) ON CONFLICT(kind, ref) "
                         "DO UPDATE SET since = excluded.since, attempts = excluded.attempts",
                         [(PR_KIND, url, now, int(not pr)) for url, pr in fetched])
    return {url for url, pr in fetched if not pr}


def check_due_pr(conn: sqlite3.Connection, now: float) -> None:
    """감시기 회차마다 하나씩: 살아 있는 세션이 만든 PR 가운데 확인한 지 가장 오래된 것 (회차가 네트워크로 길어지지 않게 하나만)."""
    row = conn.execute(
        f"SELECT sp.url {_BLOCKING_PR} AND EXISTS (SELECT 1 FROM agent_session s WHERE s.session_id = sp.session_id "
        "AND s.ended_at IS NULL AND s.last_seen_at > ?1) "
        "AND COALESCE((SELECT since FROM watchdog w WHERE w.kind = ?2 AND w.ref = sp.url), 0) <= ?3 "
        "ORDER BY COALESCE((SELECT since FROM watchdog w WHERE w.kind = ?2 AND w.ref = sp.url), 0), sp.created_at LIMIT 1",
        (now - PR_SEEN_DAYS * 86400, PR_KIND, now - PR_CHECK_SEC)).fetchone()
    if row:
        check_prs(conn, now, [row[0]])


def ready(conn: sqlite3.Connection, sid: str, now: float, wait: float, unread_prs=frozenset()) -> str | None:
    """끝난 작업 세션을 자동으로 닫아도 되는지 (close 의 판정 앞에 더 보는 것). 안 되면 이유, 되면 None.
    unread_prs: 방금 확인하려다 못 읽은 PR 주소 (check_prs)."""
    done = _done_at(conn, sid)
    if done is None:
        return t("끝난 일 없음")
    row = conn.execute("SELECT last_seen_at FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    if now - max(done, row[0] if row else 0) < wait:  # 끝난 뒤에 사용자가 이어 쓰면 그때부터 다시 셈
        return t("끝난 뒤 {sec}초가 안 지남", sec=int(wait))
    from stoner import tasks, waittab
    if waittab.waiting(conn, sid):
        return t("응답 대기 중")
    if (asks := _asks(conn, sid)) is None:
        return t("마지막 글을 읽지 못함 (대화 기록 없음)")
    if asks:
        return t("마지막 글이 질문으로 끝남")
    if tasks.has_open_for_session(conn, sid):
        return t("맡은 요청이 아직 열려 있음")
    if run := conn.execute("SELECT id FROM user_run WHERE requester = ? AND (state = 'running' OR state IN ('requested', 'announced') "
                           "AND expires_at > ?) LIMIT 1", (sid, now)).fetchone():
        return t("실행 요청 #{id} 의 결과를 기다리는 중", id=run[0])
    pr = conn.execute(f"SELECT sp.url, p.state {_BLOCKING_PR} AND sp.session_id = ? LIMIT 1", (sid,)).fetchone()
    if pr:
        url, state = pr
        if url in unread_prs:
            return t("작성 PR 상태를 확인하지 못함 (gh 로 읽지 못함): {url}", url=url)
        return t("작성 PR 이 열려 있음: {url}", url=url) if state else t("작성 PR 상태를 아직 확인하지 않음: {url}", url=url)
    path = _dirty(conn, sid)
    if path:
        return t("커밋 안 한 변경 있음: {path}", path=path)
    return None


def done_tabs(conn, now: float, live=None, fresh=False) -> list[dict]:
    """완료 레인(✓·✗·↪) 세션마다 닫기 판정 — 닫지는 않음 (stoner close --stale · top 웹 '끝난 탭').
    {session, name, ok, reason, manual}: ok 는 자동 닫기와 같은 기준(ready·close)을 통과하고 지금 보고 있지 않음.
    manual 은 stoner 가 띄우지 않은 세션 — 자동으로는 안 닫고 운영자가 하나씩 고를 때만 닫음. 지금 dispatcher 는 뺌.
    fresh: 닫기를 막는 PR 의 상태를 지금 GitHub 에서 읽고 판정."""
    from stoner import agents, failover, ingress, lanes, remote
    wait = failover.setting(conn, "work_close_sec")
    live = agents.live_sessions() if live is None else live
    role = ingress.get_role(conn)
    out = []
    done = [sid for sid, pid in store.live_ids(conn, live).items()
            if pid and not (role and sid == role.session_id) and lanes.lane_for(conn, sid, now) == lanes.DONE]
    unread_prs = _check_blocking(conn, now, done) if fresh else frozenset()
    for sid in done:
        kind, _ = kind_of(conn, sid)
        reason = ready(conn, sid, now, wait, unread_prs)
        ok = False
        if reason is None:
            seen, text = close(conn, sid, now, live, preview=True, automatic=True, explicit=not kind, _prs_read=not fresh)
            ok, reason = (seen, None if seen else t("지금 보고 있는 탭")) if text == sid else (False, text)
        out.append({"session": sid, "name": remote._name(conn, sid), "ok": ok, "reason": reason, "manual": not kind})
    return sorted(out, key=lambda x: (not x["ok"], x["manual"], x["name"]))


def _check_blocking(conn, now: float, sids: list[str]) -> set[str]:
    return check_prs(conn, now, list(dict.fromkeys(
        url for sid in sids for url, in conn.execute(f"SELECT sp.url {_BLOCKING_PR} AND sp.session_id = ?", (sid,)))))


def _short(conn, sid: str) -> str:
    """`stoner close` 가 한 세션으로 알아듣는 가장 짧은 앞부분 (8자 이상). Codex ID 는 앞자리가 시각이라 비슷한 때 뜬 것끼리 겹침."""
    return next((sid[:n] for n in range(8, len(sid)) if len(find(conn, sid[:n])) == 1), sid)


def stale_lines(conn, now: float) -> list[str]:
    """stoner close --stale: 닫을 수 있는 세션 ID 와 안 닫는 완료 탭의 이유."""
    tabs = done_tabs(conn, now, fresh=True)
    ready_ids = [x["session"] for x in tabs if x["ok"] and not x["manual"]]
    kept = [x for x in tabs if x["session"] not in ready_ids]
    names = {x["session"]: x["name"] for x in tabs}
    lines = ([t("닫을 수 있음 ({n}개) — 아직 안 닫음", n=len(ready_ids)), *(f"  {names[sid]}" for sid in ready_ids),
              t("닫기: stoner close {ids}", ids=" ".join(_short(conn, sid) for sid in ready_ids))]
             if ready_ids else [t("닫을 수 있음 (0개)")])
    if kept:
        lines.append(t("자동으로는 안 닫음 ({n}개) — stoner 가 띄운 탭은 확인한 뒤 닫기: stoner close <ID>", n=len(kept)))
        for x in kept:
            why = t("stoner 가 띄우지 않은 세션 — top 웹 '끝난 탭'에서 하나씩 닫기") if x["ok"] else x["reason"]
            lines.append(f"  {x['name']} — {why}")
    from stoner import unstarted
    return lines + unstarted.listing(conn, now)


def close_finished(conn, sid: str, now: float, live=None) -> tuple[bool, str]:
    """top 웹 '끝난 탭'에서 운영자가 고른 탭 하나를 닫음. 닫기 직전에 완료 레인·자동 닫기 기준을 다시 확인."""
    from stoner import agents, failover, lanes
    live = agents.live_sessions() if live is None else live
    if lanes.lane_for(conn, sid, now) != lanes.DONE:
        return False, t("끝난 탭이 아님")
    reason = ready(conn, sid, now, failover.setting(conn, "work_close_sec"), _check_blocking(conn, now, [sid]))
    if reason:
        return False, reason
    return close(conn, sid, now, live, automatic=True, explicit=True)


def close_done(conn: sqlite3.Connection, now: float, wait: float, live=None) -> list[str]:
    """끝난 작업 세션(spawned_work) 가운데 wait 초 넘게 쉬고 있는 세션의 탭을 닫음 (감시기 회차, failover.close_done).
    ready 를 통과한 세션만 close 로 넘김 — 띄운 기록·끝나지 않은 일·못 받은 메시지·쉬는 화면은 close 가 봄. 닫은 세션 ID."""
    from stoner import agents
    closed = []
    for (sid,) in conn.execute("SELECT session_id FROM spawned_work WHERE closed_at IS NULL ORDER BY spawned_at").fetchall():
        if ready(conn, sid, now, wait) is not None:
            continue
        live = agents.live_sessions() if live is None else live
        if close(conn, sid, now, live, automatic=True)[0]:
            closed.append(sid)
    return closed
