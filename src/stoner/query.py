"""stoner query: 메시지·배달 기록을 읽기 전용 SQL 로 조회 (dispatcher 용 보조 수단, 규격: docs/spec/message-v1.md#기록-조회).

sqlite3 CLI 로 DB 를 직접 열게 하지 않는 이유: 같은 파일에 설정(setting: webhook·RPC 주소 등)과 승인 전 받은 글(inbound.text)이 있고,
sqlite3 CLI 는 -readonly 여도 readfile()·fsdir()·.shell 로 다른 파일을 읽거나 명령을 실행함 — 명령에 적힌 글자로는 못 가림.
여기서는 SQLite authorizer 로 SELECT 와 허용한 표·열 읽기만 통과시킴. SQLite 가 구문을 분석한 결과로 판정하므로
따옴표·별칭·하위 질의·가상 표(sqlite_dbpage 등)로 돌아가지 못함. DB 는 읽기 전용(mode=ro)으로 열고 한 문장만 실행함.
"""
import json
import sqlite3
import time
from urllib.parse import quote

from stoner import i18n, store

_EN = {
    "DB 없음: {path}": "no database: {path}",
    "허용 안 됨: {err}\n읽을 수 있는 표: {tables} (열은 stoner query --tables)":
        "not allowed: {err}\nreadable tables: {tables} (columns: stoner query --tables)",
    "SQL 오류: {err}": "SQL error: {err}",
    "시간 초과 ({sec}초) — 조건을 좁힐 것": "timed out ({sec}s) — narrow the query",
    "… {n}행에서 자름 (--limit 로 조정)": "… cut at {n} rows (adjust with --limit)",
    "(0행)": "(0 rows)",
    "SELECT 한 문장만 (읽기 전용). 시각 열은 unix 초 — 예: WHERE created_at > unixepoch() - 3600":
        "one SELECT statement only (read-only). Time columns are unix seconds — e.g. WHERE created_at > unixepoch() - 3600",
    "가림: {cols}": "hidden: {cols}",
}
t = i18n.translator(_EN)

# 읽을 수 있는 표 → 값을 가릴 열 (NULL 로 읽힘). 여기 없는 표(setting·remote_ask·memo 등)는 읽지 못함.
# inbound.text: 승인 전 받은 글(보류)은 어느 세션에도 보이지 않는 것이 원칙 — 승인한 글은 message.body 에 있음
TABLES: dict[str, tuple[str, ...]] = {
    "message": (), "delivery": (), "outbound": (), "message_attachment": (), "inbound": ("text",),
    "message_guard": (), "message_unverified_sender": (), "handoff_scope": (), "session_guard": (), "agent_session": (), "session_role": (), "spawned_session": (),
    "spawned_work": (), "watchdog": (), "event_log": (),
}
_SCHEMA_TABLES = ("sqlite_master", "sqlite_schema")  # 표·열 이름만 (값 없음)
_BLOCKED_FUNCTIONS = ("load_extension", "fts3_tokenizer")
_RECURSIVE = getattr(sqlite3, "SQLITE_RECURSIVE", 33)
_TIME_COLUMN = ("_at", "_until")
_TIME_NAMES = ("ts", "since", "at")
DEFAULT_LIMIT = 200
TIMEOUT_SEC = 5


class QueryError(Exception):
    pass


def _authorize(action, arg1, arg2, _db, _source) -> int:
    if action in (sqlite3.SQLITE_SELECT, _RECURSIVE):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION:
        return sqlite3.SQLITE_DENY if (arg2 or "").lower() in _BLOCKED_FUNCTIONS else sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ:
        table = (arg1 or "").lower()
        if table in _SCHEMA_TABLES:
            return sqlite3.SQLITE_OK
        hidden = TABLES.get(table)
        if hidden is None:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_IGNORE if (arg2 or "").lower() in hidden else sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY  # 쓰기·ATTACH·PRAGMA·트랜잭션 등 나머지 전부


def _open() -> sqlite3.Connection:
    path = store.db_path()
    store.refuse_real_db_in_tests(path)
    if not path.exists():
        raise QueryError(t("DB 없음: {path}", path=path))
    return sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=3)


def run(sql: str, limit: int = DEFAULT_LIMIT) -> tuple[list[str], list[tuple], bool]:
    """(열 이름, 행, 잘렸는지). 허용 밖이거나 SQL 이 틀리면 QueryError."""
    conn = _open()
    deadline = time.monotonic() + TIMEOUT_SEC
    try:
        conn.set_authorizer(_authorize)
        conn.set_progress_handler(lambda: time.monotonic() > deadline, 10000)
        cur = conn.execute(sql)
        columns = [d[0] for d in cur.description or []]
        rows = cur.fetchmany(max(1, limit) + 1)
    except (sqlite3.Error, sqlite3.Warning) as e:
        msg = str(e)
        if "interrupted" in msg:
            raise QueryError(t("시간 초과 ({sec}초) — 조건을 좁힐 것", sec=TIMEOUT_SEC))
        if "prohibited" in msg or "not authorized" in msg:
            raise QueryError(t("허용 안 됨: {err}\n읽을 수 있는 표: {tables} (열은 stoner query --tables)",
                               err=msg, tables=" · ".join(TABLES)))
        raise QueryError(t("SQL 오류: {err}", err=msg))
    finally:
        conn.close()
    return columns, rows[:max(1, limit)], len(rows) > max(1, limit)


def tables() -> str:
    """읽을 수 있는 표와 열."""
    conn = _open()
    try:
        lines = [t("SELECT 한 문장만 (읽기 전용). 시각 열은 unix 초 — 예: WHERE created_at > unixepoch() - 3600")]
        for name, hidden in TABLES.items():
            cols = [r[1] for r in conn.execute(f"PRAGMA table_info({name})")]
            if cols:
                lines.append(f"{name}: " + ", ".join(c for c in cols if c not in hidden)
                             + ("  (" + t("가림: {cols}", cols=", ".join(hidden)) + ")" if hidden else ""))
    finally:
        conn.close()
    return "\n".join(lines)


def _is_time(name: str, value) -> bool:
    name = name.lower()
    return isinstance(value, (int, float)) and value > 1e9 and (name.endswith(_TIME_COLUMN) or name in _TIME_NAMES)


def _cell(name: str, value, raw: bool) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.hex()
    if not raw and _is_time(name, value):
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(value))
    return str(value).replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "")


def render(columns: list[str], rows: list[tuple], cut: bool, limit: int, as_json: bool = False, raw: bool = False) -> str:
    """탭으로 나눈 표 (첫 줄은 열 이름, 줄바꿈·탭은 \\n·\\t). 이름이 시각인 열(…_at 등)은 현지 시각으로 (raw 면 숫자 그대로)."""
    if as_json:
        return json.dumps([{c: (v.hex() if isinstance(v, bytes) else v) for c, v in zip(columns, row)} for row in rows],
                          ensure_ascii=False, indent=1)
    lines = ["\t".join(columns)] + ["\t".join(_cell(c, v, raw) for c, v in zip(columns, row)) for row in rows]
    if not rows:
        lines.append(t("(0행)"))
    if cut:
        lines.append(t("… {n}행에서 자름 (--limit 로 조정)", n=limit))
    return "\n".join(lines)


def main(sql: str | None, show_tables: bool, limit: int, as_json: bool, raw: bool) -> int:
    try:
        if show_tables or not sql:
            print(tables())
            return 0
        columns, rows, cut = run(sql, limit)
    except QueryError as e:
        print(e)
        return 1
    print(render(columns, rows, cut, limit, as_json, raw))
    return 0
