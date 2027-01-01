"""에이전트 세션 제목과 이어진 세션. 각 에이전트가 이미 남겨 둔 기록을 읽어 agent_session 에 저장.

- Claude 제목: 대화 기록(~/.claude/projects/*/<id>.jsonl)의 custom-title(/rename) > agent-name > ai-title(자동 요약)
- Claude 이어진 세션: 대화를 백그라운드로 옮기면 새 세션 ID 로 이어지고, 옛 대화 기록 끝에 continued-in 줄이 붙음.
  이때 옛 세션의 프로세스는 새 세션 화면을 보여 주는 창으로 남아서 종료 hook 이 오지 않음
- Codex 제목: stoner 가 --to new 로 띄운 작업 세션은 넘긴 일의 제목(spawned_work.title), 그 밖은
  ~/.codex/session_index.jsonl 의 thread_name (Codex 자동 제목은 작업 세션마다 같은 안내문에서 지어져 구분이 안 됨)
대화 기록은 수백 MB 까지 커지므로 파일이 바뀐 경우에만 끝부분을 읽음. 제목 줄은 계속 다시 붙으므로 대개 끝부분에 있음."""
import glob
import json
import os
import time
from datetime import datetime
from pathlib import Path

from stoner import store, tasks

CLAUDE_KEYS = (("custom-title", "customTitle"), ("agent-name", "agentName"), ("ai-title", "aiTitle"))
TAIL_BYTES = 2 << 20
_paths: dict[str, str | None] = {}           # 세션 ID → 대화 기록 경로
_seen: dict[str, tuple[float, str | None, tuple | None]] = {}  # 경로 → (mtime, 제목, (이어진 세션 ID, 시각))
_full: set[str] = set()                      # 처음부터 끝까지 한 번 읽은 경로
_codex: tuple[float, dict[str, str]] = (0.0, {})  # (session_index.jsonl mtime, 세션 ID → 제목)


def claude_title_from(lines) -> str | None:
    found = {}
    for line in lines:
        if '-title"' not in line and '"agent-name"' not in line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        for kind, field in CLAUDE_KEYS:
            if entry.get("type") == kind and entry.get(field):
                found[kind] = entry[field]
    return next((found[k] for k, _ in CLAUDE_KEYS if k in found), None)


def continued_in_from(lines) -> tuple[str, float] | None:
    """(이어진 세션 ID, 이어진 시각). 없으면 None.
    표시 뒤에 대화(user·assistant)가 더 있으면 옛 ID 를 다시 열어(resume) 이어 쓴 것이라 None."""
    found = None
    for line in lines:
        if not found and '"continued-in"' not in line:
            continue
        try:
            entry = json.loads(line)
            stamp = datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")).timestamp()
            if entry.get("type") == "continued-in":
                found = (entry["continuedInSessionId"], stamp)
            elif entry.get("type") in ("user", "assistant") and found and stamp > found[1]:
                found = None
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return found


def _claude_meta(path: str) -> tuple[str | None, tuple[str, float] | None]:
    """(제목, 이어진 세션). continued-in 은 대화가 끝날 때 붙으므로 끝부분만 봄."""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        f.seek(max(0, size - TAIL_BYTES))
        tail = f.read().decode("utf-8", "replace").splitlines()
    title, successor = claude_title_from(tail), continued_in_from(tail)
    if title or size <= TAIL_BYTES or path in _full:
        return title, successor
    _full.add(path)
    with open(path, encoding="utf-8", errors="replace") as f:
        return claude_title_from(f), successor


def _codex_titles() -> dict[str, str]:
    path = Path.home() / ".codex/session_index.jsonl"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    global _codex
    if _codex[0] == mtime:
        return _codex[1]
    names = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("id") and entry.get("thread_name"):
            names[entry["id"]] = entry["thread_name"]
    _codex = (mtime, names)
    return names


def meta_for(session_id: str, agent: str) -> tuple[str | None, tuple[str, float] | None]:
    """(제목, (이어진 세션 ID, 시각) 또는 None)."""
    if agent == "codex":
        return _codex_titles().get(session_id), None
    if agent != "claude":
        return None, None
    if session_id not in _paths:
        found = glob.glob(str(Path.home() / f".claude/projects/*/{session_id}.jsonl"))
        _paths[session_id] = found[0] if found else None
    path = _paths[session_id]
    if not path:
        return None, None
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None, None
    cached = _seen.get(path)
    if cached and cached[0] == mtime:
        return cached[1], cached[2]
    title, successor = _claude_meta(path)
    title = title or (cached[1] if cached else None)
    _seen[path] = (mtime, title, successor)
    return title, successor


def first_prompt(session_id: str, agent: str) -> str | None:
    """대화 기록의 첫 사용자 글 (에이전트가 아직 제목을 안 지은 세션용)."""
    from stoner import search_index
    pattern, parse = {"claude": (f".claude/projects/*/{session_id}.jsonl", search_index._claude_line),
                      "codex": (f".codex/sessions/*/*/*/*{session_id}.jsonl", search_index._codex_line)}.get(agent, (None, None))
    found = glob.glob(str(Path.home() / pattern)) if pattern else []
    if not found:
        return None
    state = {"sid": None, "cwd": None, "titles": {}}
    with open(found[0], "rb") as f:
        return next((r[2] for r in (parse(line, state) for line in f) if r and r[0] == "user"), None)


def _work_titles(conn, live_only: bool = False) -> dict[str, str]:
    """stoner 가 띄운 작업 세션 ID → 넘긴 일의 제목."""
    only = " AND session_id IN (SELECT session_id FROM agent_session WHERE ended_at IS NULL)" if live_only else ""
    return dict(conn.execute("SELECT session_id, title FROM spawned_work WHERE title IS NOT NULL AND title != ''" + only))


def _title_for(sid: str, agent: str, work: dict[str, str]) -> tuple[str | None, tuple[str, float] | None]:
    title, successor = meta_for(sid, agent)
    if agent == "codex" and sid in work:
        title = work[sid]
    return title, successor


def refresh(conn) -> None:
    """살아 있는 세션의 제목을 갱신하고, 다른 세션으로 이어진 세션은 새 세션으로 합침.
    바뀐 파일만 읽으므로 자주 불러도 됨."""
    rows = conn.execute("SELECT session_id, agent, title FROM agent_session WHERE ended_at IS NULL").fetchall()
    work = _work_titles(conn, live_only=True)
    # 대화 기록 읽기(glob·끝부분 2MB·때로 수백 MB 전체)는 쓰기 트랜잭션 밖에서 먼저 함. 첫 UPDATE 뒤에 읽으면 그동안
    # 쓰기 잠금을 쥐고 있어 다른 프로세스(listen·send·ack)가 busy_timeout 을 넘겨 'database is locked' 로 죽음 (2026-12-06)
    found = [(sid, old, *_title_for(sid, agent, work)) for sid, agent, old in rows]
    # 읽는 동안 다른 연결이 제목을 바꾸거나 세션을 합쳤을 수 있음 → 쓸 때 조회 당시 값 그대로인지 다시 확인 (덮어쓰지 않게)
    with conn:
        # 쓸 게 있을 때만 쓰기 잠금을 먼저 잡음 (할 일 없는 refresh 가 다른 프로세스의 쓰기와 다투지 않게)
        _lock_if(conn, any((title and title != old) or successor for _, old, title, successor in found))
        for sid, old, title, successor in found:
            if title and title != old:
                conn.execute("UPDATE agent_session SET title = ? WHERE session_id = ? AND title IS ? AND ended_at IS NULL",
                             (title, sid, old))
            if successor and _unmerged(conn, sid):
                store.merge_session(conn, sid, successor[0], successor[1])
        store.fix_continued_dispatcher_records(conn)  # 예전 merge 가 옛 ID 에 남긴 기록
        tasks.backfill_handoffs(conn, time.time())  # 그동안 dispatcher 를 못 알아봐 빠진 할 일 줄 (한 번만)


def refresh_all(conn) -> None:
    """종료된 세션까지 포함해 제목이 없는 세션의 제목을 채우고, 이어진 대화를 합침 (stoner import 용).
    살아 있는 세션만 보는 refresh 와 달리 한 번만 도는 작업이라 모든 Claude·Codex 세션을 봄."""
    rows = conn.execute("SELECT session_id, agent, title FROM agent_session WHERE continued_in IS NULL").fetchall()
    work = _work_titles(conn)
    found = [(sid, old, *_title_for(sid, agent, work)) for sid, agent, old in rows]  # 파일 읽기는 쓰기 전에 (refresh 와 같은 이유)
    # 이관 자격 재확인(_unmerged)과 관련 행 이동을 한 쓰기 잠금 안에서: SELECT 만으로는 잠금이 안 잡혀, 확인한 직후
    # 다른 연결이 같은 세션을 다른 곳으로 이관하면 continued_in 과 PR 등 관련 행의 소유자가 갈림 (리뷰 #177 r2 ②)
    _lock_if(conn, any((title and not old) or successor for _, old, title, successor in found))
    for sid, old, title, successor in found:
        if title and not old:  # 읽는 동안 다른 연결이 채운 제목은 덮어쓰지 않음 (쓸 때 여전히 비었는지 확인)
            conn.execute("UPDATE agent_session SET title = ? WHERE session_id = ? AND (title IS NULL OR title = '')",
                         (title, sid))
        if successor and _unmerged(conn, sid):
            store.merge_session(conn, sid, successor[0], successor[1])


def _lock_if(conn, needed: bool) -> None:
    """쓰기 전에 쓰기 잠금을 잡음 (재확인과 쓰기 사이에 다른 연결이 끼지 못하게). 이미 트랜잭션 안이면 그대로."""
    if needed and not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")


def _unmerged(conn, sid: str) -> bool:
    """아직 다른 세션으로 합쳐지지 않았음 (읽는 동안 다른 연결이 합쳤으면 다시 합치지 않음)."""
    row = conn.execute("SELECT continued_in FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    return bool(row) and row[0] is None
