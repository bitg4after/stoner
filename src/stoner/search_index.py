"""stoner search 용 대화 색인. 대화 기록 파일마다 어디까지 읽었는지(pos, byte)를 저장해 두고 새로 붙은 부분만 읽음.

메인 DB 와 따로 둔 캐시(search.db)라 지워도 다음 검색 때 다시 만들어짐. 메인 DB 스키마가 그대로라 Rust hook·MCP 에 영향 없음.
대화 기록은 뒤에 붙기만 한다고 보고, inode·크기·pos 앞 4KB 해시 중 하나라도 어긋나면 그 파일만 처음부터 다시 읽음.
쓰다 만 마지막 줄은 줄바꿈이 붙은 뒤에 읽음.

담는 글 (도구 입출력·thinking·hook·skill 이 넣은 글은 뺌):
- Claude: type=user 의 글(tool_result 제외) · type=assistant 의 text 블록. isMeta·isCompactSummary·isSidechain 줄 제외
- Codex: response_item message 의 user·assistant 글. 하위 에이전트 세션(guardian 검토 등)은 통째로 뺌
- '<' 로 시작하는 사용자 글(slash 명령·system-reminder·environment_context)과 AGENTS.md 지침 주입은 뺌
- stoner 가 summarizer 로 부른 세션(report 요약·receipt 해석·clean --ai)도 통째로 뺌. 작업 기록 전체가 사용자 글로 들어 있어서
  흔한 낱말이면 거의 다 맞음 (실제 기록 492개 중 약 185개). 첫 사용자 글이 stoner 프롬프트로 시작하는지로 판정

분기 세션(이전 대화를 복사해 시작한 세션)은 처음 색인할 때 원래 세션에 이미 있는 앞부분 글을 inherited 로 표시함.
- Codex: session_meta.forked_from_id. 복사된 줄의 timestamp 는 새로 찍혀서 내용으로 비교
- Claude: 분기 표시 필드가 없어서, 첫 사용자 글의 (timestamp, 내용)이 같은 다른 세션을 원래 세션으로 봄.
  그 글을 물려받은 세션(같은 원래 세션의 다른 분기)과 이번에 처음 색인하는 파일 중 더 늦게 만든 파일은 원래 세션으로 보지 않음.
  어느 쪽이 먼저인지는 파일을 만든 시각으로 정함 (birthtime 이 없는 OS 는 수정 시각이라 뒤바뀔 수 있음)
분기 판정은 이번에 처음 색인한 파일을 다 읽은 뒤에 함.

파일을 읽고 파싱하는 동안에는 쓰기 잠금을 잡지 않음 (큰 기록을 읽는 동안 다른 검색이 기다리지 않게). 쓰기 직전에
잠금을 잡고 그사이 다른 프로세스가 같은 파일을 반영했으면 이번 결과는 버림.

구간: 세션 첫 사용자 글, 대화 압축(compact) 뒤 첫 사용자 글, 30분 넘게 쉬었다가 다시 쓴 사용자 글을 구간 머리(head)로 표시.
검색 결과에 맞은 글이 속한 구간의 머리 글을 같이 보여 줘서, 세션 첫 글과 주제가 달라진 뒤의 일도 무엇이었는지 알 수 있게 함."""
import datetime
import glob
import hashlib
import json
import os
import sqlite3
from pathlib import Path

from stoner import gcjudge, receipt, store, titles, worklog

VERSION = 3  # 아래 SCHEMA 나 담는 글의 규칙이 바뀌면 올림 → 색인을 버리고 다시 만듦
FINGERPRINT = 4096
SECTION_GAP = 30 * 60  # 이만큼 쉬었다가 다시 쓴 사용자 글은 새 구간
SCHEMA = """
CREATE TABLE source (
    path TEXT PRIMARY KEY, agent TEXT NOT NULL, sid TEXT, inode INTEGER, size INTEGER, mtime REAL,
    pos INTEGER NOT NULL DEFAULT 0, tail_hash TEXT, cwd TEXT, titles TEXT,
    skip INTEGER NOT NULL DEFAULT 0, forked_from TEXT, last_ts TEXT, next_head INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE utterance (
    path TEXT NOT NULL, seq INTEGER NOT NULL, role TEXT NOT NULL, ts TEXT, text TEXT NOT NULL,
    head INTEGER NOT NULL DEFAULT 0, inherited INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (path, seq)
);
CREATE INDEX utterance_user_ts ON utterance (ts) WHERE role = 'user';
"""
OWN_PROMPTS = tuple(p.split("{", 1)[0] for p in (worklog.PROMPT, gcjudge.PROMPT, receipt.PROMPT))  # 바뀌는 값 앞까지


def path() -> Path:
    return store.db_path().parent / "search.db"


def connect() -> sqlite3.Connection:
    p = path()
    store.refuse_real_db_in_tests(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, timeout=10)  # 여러 세션이 동시에 검색하면 파일 단위 트랜잭션을 기다림
    conn.execute("PRAGMA journal_mode=WAL")
    if conn.execute("PRAGMA user_version").fetchone()[0] != VERSION:
        with conn:  # 두 프로세스가 동시에 처음 만들 때 한쪽만 만들도록 잠금 안에서 다시 확인
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("PRAGMA user_version").fetchone()[0] != VERSION:
                for stmt in ["DROP TABLE IF EXISTS source", "DROP TABLE IF EXISTS utterance",
                             *SCHEMA.split(";"), f"PRAGMA user_version = {VERSION}"]:
                    if stmt.strip():
                        conn.execute(stmt)
    return conn


def claude_title(saved: str | None) -> str | None:
    found = json.loads(saved) if saved else {}
    return next((found[k] for k, _ in titles.CLAUDE_KEYS if found.get(k)), None)


def _files(agent: str | None) -> list[tuple[str, str]]:
    home = Path.home()
    out = []
    if agent in (None, "claude"):
        out += [(p, "claude") for p in glob.glob(str(home / ".claude/projects/*/*.jsonl"))]
    if agent in (None, "codex"):
        out += [(p, "codex") for p in glob.glob(str(home / ".codex/sessions/*/*/*/*.jsonl"))]
    return out


def refresh(conn: sqlite3.Connection, agent: str | None = None) -> int:
    """바뀐 파일만 이어 읽어 색인에 반영하고, 사라진 파일은 지움. 읽은 파일 수."""
    where, params = (" WHERE agent = ?", (agent,)) if agent else ("", ())
    known = {r[0]: r[1:] for r in conn.execute(f"SELECT path, inode, size, mtime FROM source{where}", params)}
    found = _files(agent)
    present = {p for p, _ in found}
    gone = [(p,) for p in known if p not in present]
    if gone:
        with conn:
            conn.executemany("DELETE FROM utterance WHERE path = ?", gone)
            conn.executemany("DELETE FROM source WHERE path = ?", gone)
    todo = []
    for p, a in found:
        try:
            st = os.stat(p)
        except FileNotFoundError:
            continue
        if known.get(p) != (st.st_ino, st.st_size, st.st_mtime):
            todo.append((getattr(st, "st_birthtime", st.st_mtime), p, a))
    fresh = [p for _, p, a in sorted(todo) if _update(conn, p, a)]
    for i, p in enumerate(fresh):
        _link_fork(conn, p, fresh[i + 1:])
    return len(todo)


def _hash(f, end: int) -> str:
    start = max(0, end - FINGERPRINT)
    f.seek(start)
    return hashlib.blake2b(f.read(end - start), digest_size=16).hexdigest()


def _injected(text: str) -> bool:
    s = text.lstrip()
    return not s or s.startswith("<") or s.startswith("# AGENTS.md")


def _json(line: bytes) -> dict | None:
    try:
        e = json.loads(line)
    except ValueError:
        return None
    return e if isinstance(e, dict) else None


def _claude_line(line: bytes, state: dict):
    """(role, ts, text) 또는 None. 제목 줄이면 state['titles'] 를 갱신."""
    if b'-title"' in line or b'"agent-name"' in line:
        e = _json(line) or {}
        for kind, field in titles.CLAUDE_KEYS:
            if e.get("type") == kind and e.get(field):
                state["titles"][kind] = e[field]
        return None
    if b'"subtype":"compact_boundary"' in line:
        state["next_head"] = 1
        return None
    # 따옴표가 붙은 키 모양은 글 안에서는 \" 로 escape 되므로 사용자가 친 글과 헷갈리지 않음
    if (b'"type":"user"' not in line and b'"type":"assistant"' not in line) or b'"tool_use_id"' in line \
            or b'"isMeta":true' in line or b'"isCompactSummary":true' in line or b'"isSidechain":true' in line:
        return None
    e = _json(line) or {}
    kind = e.get("type")
    if kind not in ("user", "assistant") or e.get("isMeta") or e.get("isCompactSummary") or e.get("isSidechain"):
        return None
    state["cwd"] = state["cwd"] or e.get("cwd")
    content = (e.get("message") or {}).get("content")
    parts = [content] if isinstance(content, str) else [
        c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text"]
    role = "user" if kind == "user" else "agent"
    text = "\n".join(p for p in parts if p and not (role == "user" and _injected(p)))
    return (role, e.get("timestamp"), text) if text.strip() else None


def _codex_line(line: bytes, state: dict):
    if b'"type":"session_meta"' in line:
        if state["sid"]:
            return None
        p = (_json(line) or {}).get("payload") or {}
        source = p.get("source")
        state["sid"] = p.get("id") or p.get("session_id")
        state["cwd"] = p.get("cwd")
        state["forked_from"] = p.get("forked_from_id")
        # 하위 에이전트(guardian 검토 등): 사용자 말 자리에 부모 대화 사본이 들어 있음
        state["skip"] = int(bool(p.get("parent_thread_id") or (isinstance(source, dict) and "subagent" in source)))
        return None
    if b'"type":"compacted"' in line:
        state["next_head"] = 1
        return None
    if b'"type":"response_item"' not in line or (b'"role":"user"' not in line and b'"role":"assistant"' not in line):
        return None
    e = _json(line) or {}
    p = e.get("payload") or {}
    if p.get("type") != "message" or p.get("role") not in ("user", "assistant"):
        return None
    role = "user" if p["role"] == "user" else "agent"
    texts = [c.get("text") or "" for c in p.get("content") or [] if isinstance(c, dict)]
    text = "\n".join(t for t in texts if t and not (role == "user" and _injected(t)))
    return (role, e.get("timestamp"), text) if text.strip() else None


def _parent(conn, path: str, later: list[str], agent: str, sid: str | None,
            forked_from: str | None) -> tuple[str, str] | None:
    """분기 세션이면 (원래 세션 경로, 원래 세션 ID). later 는 이 파일보다 늦게 만든, 이번에 처음 색인한 파일."""
    if agent == "codex":
        found = forked_from and conn.execute("SELECT path, sid FROM source WHERE agent = 'codex' AND sid = ?",
                                             (forked_from,)).fetchone()
        return tuple(found) if found else None
    first = conn.execute("SELECT ts, text FROM utterance WHERE path = ? AND role = 'user' ORDER BY seq LIMIT 1",
                         (path,)).fetchone()
    if not first or not first[0]:
        return None
    # inherited = 0: 같은 원래 세션에서 갈라진 다른 분기(그 글을 물려받음)는 원래 세션이 아님
    skip = [path, *later]
    found = conn.execute("SELECT u.path, s.sid FROM utterance u JOIN source s ON s.path = u.path "
                         "WHERE u.role = 'user' AND u.ts = ? AND u.text = ? AND u.inherited = 0 "
                         f"AND u.path NOT IN ({','.join('?' * len(skip))}) LIMIT 1",
                         (first[0], first[1], *skip)).fetchone()
    return tuple(found) if found else None


def _link_fork(conn: sqlite3.Connection, path: str, later: list[str]) -> None:
    """처음 색인한 파일이 분기 세션이면 원래 세션에 이미 있는 앞부분 글을 inherited 로 표시.
    원래 세션에 없는 사용자 글이 처음 나온 뒤로는 모두 이 세션의 글."""
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT agent, sid, forked_from FROM source WHERE path = ? AND skip = 0", (path,)).fetchone()
        parent = row and _parent(conn, path, later, *row)
        if not parent:
            return
        have = set(conn.execute("SELECT role, text FROM utterance WHERE path = ?", (parent[0],)))
        copied = []
        for seq, role, text in conn.execute("SELECT seq, role, text FROM utterance WHERE path = ? ORDER BY seq", (path,)):
            same = (role, text) in have
            if role == "user" and not same:
                break
            if same:
                copied.append((path, seq))
        conn.executemany("UPDATE utterance SET inherited = 1 WHERE path = ? AND seq = ?", copied)
        conn.execute("UPDATE source SET forked_from = ? WHERE path = ?", (parent[1], path))


def _gap(before: str | None, now: str | None) -> bool:
    try:
        a, b = (datetime.datetime.fromisoformat(x.replace("Z", "+00:00")) for x in (before, now))
    except (AttributeError, TypeError, ValueError):
        return False
    return (b - a).total_seconds() >= SECTION_GAP


def _update(conn: sqlite3.Connection, path: str, agent: str) -> bool:
    """파일 하나를 이어 읽어 반영. 처음부터 읽었으면 True (분기 판정 대상)."""
    cols = "inode, size, mtime, pos, tail_hash, sid, cwd, titles, skip, forked_from, last_ts, next_head"
    row = conn.execute(f"SELECT {cols} FROM source WHERE path = ?", (path,)).fetchone()
    try:
        st = os.stat(path)
        f = open(path, "rb")
    except FileNotFoundError:
        return False
    with f:
        if row and (row[0], row[1], row[2]) == (st.st_ino, st.st_size, st.st_mtime):
            return False
        reset = row is None or st.st_ino != row[0] or st.st_size < row[3] or _hash(f, row[3]) != row[4]
        keep = None if reset else row  # 파일이 교체·잘림·다시 쓰이면 처음부터
        pos = keep[3] if keep else 0
        state = {"sid": keep[5] if keep else (Path(path).stem if agent == "claude" else None),
                 "cwd": keep[6] if keep else None, "titles": json.loads(keep[7]) if keep and keep[7] else {},
                 "skip": keep[8] if keep else 0, "forked_from": keep[9] if keep else None,
                 "last_ts": keep[10] if keep else None, "next_head": keep[11] if keep else 1}
        had_user = bool(keep) and conn.execute(
            "SELECT 1 FROM utterance WHERE path = ? AND role = 'user' LIMIT 1", (path,)).fetchone() is not None
        read = _claude_line if agent == "claude" else _codex_line
        rows = []
        f.seek(pos)
        for line in f:
            if not line.endswith(b"\n"):
                break  # 쓰다 만 줄
            pos += len(line)
            if state["skip"]:
                continue
            got = read(line, state)
            if got:
                role, ts, text = got
                head = 0
                if role == "user":
                    head = int(bool(state["next_head"]) or _gap(state["last_ts"], ts))
                    state["next_head"] = 0
                state["last_ts"] = ts or state["last_ts"]
                rows.append((role, ts, text, head))
        first = next((r[2] for r in rows if r[0] == "user"), None)
        if first is not None and not had_user and first.startswith(OWN_PROMPTS):
            state["skip"] = 1  # 이번에 읽은 첫 사용자 글이 세션 전체의 첫 사용자 글
        if state["skip"]:
            rows = []
        tail = _hash(f, pos)
    with conn:  # 쓰기만 잠금 안에서. 글 추가와 pos 갱신이 같이 반영됨
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute(f"SELECT {cols} FROM source WHERE path = ?", (path,)).fetchone() != row:
            return False  # 읽는 사이 다른 검색이 먼저 반영함 (이번 결과는 버리고 다음 검색 때 다시 봄)
        if reset:
            conn.execute("DELETE FROM utterance WHERE path = ?", (path,))
        seq = conn.execute("SELECT COALESCE(MAX(seq) + 1, 0) FROM utterance WHERE path = ?", (path,)).fetchone()[0]
        conn.executemany("INSERT INTO utterance (path, seq, role, ts, text, head) VALUES (?, ?, ?, ?, ?, ?)",
                         [(path, seq + i, *r) for i, r in enumerate(rows)])
        conn.execute("INSERT OR REPLACE INTO source (path, agent, sid, inode, size, mtime, pos, tail_hash, cwd, titles, "
                     "skip, forked_from, last_ts, next_head) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (path, agent, state["sid"], st.st_ino, st.st_size, st.st_mtime, pos, tail, state["cwd"],
                      json.dumps(state["titles"], ensure_ascii=False) if state["titles"] else None,
                      state["skip"], state["forked_from"], state["last_ts"], state["next_head"]))
    return reset
