"""relay 저장소. SQLite(기본 — 로컬·테스트)와 MySQL(배포 — Pod 재시작에도 기기 토큰·대기열 유지).
Relay 는 SQLite 문법(? 자리표시자, INSERT OR IGNORE, ON CONFLICT … excluded.)으로만 쓰고 MySQL 이면 execute 가 바꿔 보냄.
연결 하나를 Relay.lock 안에서만 씀 (pymysql 연결은 스레드 안전하지 않음).
MySQL 드라이버(pymysql)는 relay 이미지에만 설치 — stoner CLI 의존성 0 유지 (pyproject extra `relay-mysql`)."""
import contextlib
import functools
import os
import re
import sqlite3
from pathlib import Path

SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS member (
    user_id TEXT PRIMARY KEY, name TEXT, dm_channel TEXT, linked_at REAL
);
CREATE TABLE IF NOT EXISTS device (
    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, name TEXT, created_at REAL NOT NULL, last_seen REAL,
    id TEXT, last_ip TEXT, old_hash TEXT, old_until REAL
);
CREATE TABLE IF NOT EXISTS link_code (
    code_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL, used_at REAL
);
CREATE TABLE IF NOT EXISTS item (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL, external_id TEXT NOT NULL, data TEXT NOT NULL,
    created_at REAL NOT NULL, UNIQUE (user_id, external_id)
);
CREATE TABLE IF NOT EXISTS conversation (user_id TEXT NOT NULL, channel_id TEXT NOT NULL, PRIMARY KEY (user_id, channel_id));
CREATE TABLE IF NOT EXISTS conversation_thread (
    user_id TEXT NOT NULL, channel_id TEXT NOT NULL, thread_ts TEXT NOT NULL, PRIMARY KEY (user_id, channel_id, thread_ts)
);
CREATE TABLE IF NOT EXISTS posted (external_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS allow (user_id TEXT NOT NULL, allowed_user TEXT NOT NULL, PRIMARY KEY (user_id, allowed_user));
CREATE TABLE IF NOT EXISTS deny (user_id TEXT NOT NULL, denied_user TEXT NOT NULL, PRIMARY KEY (user_id, denied_user));
CREATE TABLE IF NOT EXISTS peer_mode (user_id TEXT PRIMARY KEY, mode TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS hold (
    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, sender TEXT NOT NULL, data TEXT NOT NULL, button_ext TEXT,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS seen_event (event_id TEXT PRIMARY KEY, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS agent (
    address TEXT PRIMARY KEY, user_id TEXT NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL, description TEXT,
    created_at REAL NOT NULL, revoked_at REAL
);
CREATE TABLE IF NOT EXISTS agent_token (
    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, name TEXT NOT NULL, created_at REAL NOT NULL, last_seen REAL,
    old_hash TEXT, old_until REAL
);
CREATE TABLE IF NOT EXISTS agent_key (
    address TEXT PRIMARY KEY, sign_pub TEXT NOT NULL, seal_pub TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_item (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, address TEXT NOT NULL, message_id TEXT NOT NULL UNIQUE, data TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_message (
    id TEXT PRIMARY KEY, digest TEXT NOT NULL, from_user TEXT NOT NULL, from_agent TEXT, from_trust TEXT NOT NULL,
    to_user TEXT NOT NULL, to_agent TEXT, to_direct INTEGER NOT NULL, kind TEXT NOT NULL, context_id TEXT NOT NULL,
    reply_to TEXT, auto INTEGER NOT NULL, hops INTEGER NOT NULL, state TEXT NOT NULL, place TEXT NOT NULL,
    device TEXT, round INTEGER NOT NULL, hold_id TEXT NOT NULL, button_ext TEXT, data TEXT, created_at REAL NOT NULL, decided_at REAL, fetched_at REAL,
    expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_message_to ON agent_message (to_user, state);
CREATE INDEX IF NOT EXISTS idx_agent_message_hold ON agent_message (hold_id);
CREATE TABLE IF NOT EXISTS approval (user_id TEXT PRIMARY KEY, place TEXT NOT NULL, device TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, event TEXT NOT NULL, actor TEXT NOT NULL, message_id TEXT,
    from_addr TEXT, to_addr TEXT, kind TEXT, body_sha256 TEXT
);
"""

MYSQL_SCHEMA_FILE = Path(__file__).with_name("mysql_schema.sql")
TABLES = ("member", "device", "link_code", "item", "conversation", "conversation_thread", "posted", "allow", "deny",
          "peer_mode", "hold", "seen_event", "agent", "agent_token", "agent_key", "agent_item", "agent_message", "approval", "audit")
# 옛 DB 에 나중에 더한 열. SQLite 는 시작할 때 ALTER 로 더하고, MySQL 은 없으면 멈춤 (앱 계정은 DDL 권한 없음)
ADDED_COLUMNS = {"device": ("id TEXT", "last_ip TEXT", "old_hash TEXT", "old_until REAL")}


class Database:
    def execute(self, sql: str, params: tuple = ()):
        raise NotImplementedError

    def tx(self):
        """with 안의 쓰기를 한꺼번에 (예외면 모두 되돌림). 평소엔 문장마다 바로 커밋됨. Relay.lock 안에서만, 겹쳐 쓰지 않음."""
        raise NotImplementedError

    def top_seq(self, table: str = "item") -> int:
        """대기열 표(item·agent_item)에 지금까지 매긴 가장 큰 seq (지워진 것 포함). 커서가 이보다 크면 DB 를 새로 만든 것."""
        raise NotImplementedError


class SQLiteDatabase(Database):
    def __init__(self, path: str):
        if path != ":memory:" and not os.path.exists(path):  # 기기 토큰 해시·대기열 → 운영자만 (-wal·-shm 도 같은 권한)
            os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SQLITE_SCHEMA)
        for table, cols in ADDED_COLUMNS.items():
            have = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            for col in cols:
                if col.split()[0] not in have:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col}")

    def execute(self, sql: str, params: tuple = ()):
        return self.conn.execute(sql, params)

    @contextlib.contextmanager
    def tx(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.conn.execute("COMMIT")

    def top_seq(self, table: str = "item") -> int:
        row = self.conn.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)).fetchone()
        return row[0] if row else 0


@functools.lru_cache(maxsize=None)
def to_mysql(sql: str) -> str:
    sql = sql.replace("?", "%s").replace("INSERT OR IGNORE", "INSERT IGNORE")
    sql = re.sub(r"ON CONFLICT\(\w+\) DO UPDATE SET", "ON DUPLICATE KEY UPDATE", sql)
    return re.sub(r"excluded\.(\w+)", r"VALUES(\1)", sql)


class MySQLDatabase(Database):
    _in_tx = False

    def __init__(self, host: str, port: int, user: str, password: str, database: str):
        import pymysql  # relay 이미지에만 있음
        # information_schema 통계 캐시(MySQL 8 기본 1일)를 끔 — top_seq 가 AUTO_INCREMENT 를 바로 읽어야 함.
        # init_command 는 ping 재연결 때도 다시 실행됨
        self.conn = pymysql.connect(host=host, port=port, user=user, password=password, database=database,
                                    charset="utf8mb4", autocommit=True,
                                    init_command="SET SESSION information_schema_stats_expiry = 0")
        # 앱 계정은 DML 권한만 받으므로 스키마를 만들지 않음. 표는 mysql_schema.sql 로 미리 만듦
        found = {r[0] for r in self.execute("SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE()")}
        missing = sorted(set(TABLES) - found)
        if missing:
            raise RuntimeError(f"MySQL {database}: 표 없음 {', '.join(missing)} — {MYSQL_SCHEMA_FILE.name} 로 먼저 만들 것")
        for table, cols in ADDED_COLUMNS.items():
            have = {r[0] for r in self.execute("SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                                               "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ?", (table,))}
            if lack := [c.split()[0] for c in cols if c.split()[0] not in have]:
                raise RuntimeError(f"MySQL {database}: {table} 열 없음 {', '.join(lack)} — "
                                   f"{MYSQL_SCHEMA_FILE.name} 의 업그레이드 ALTER 를 먼저 실행할 것")

    def execute(self, sql: str, params: tuple = ()):
        if not self._in_tx:  # 묶어 쓰는 중에 다시 연결하면 앞의 쓰기만 사라짐 → 그때는 오류로 두고 모두 되돌림
            self.conn.ping(reconnect=True)  # 오래 쉬면 서버가 연결을 끊음 (wait_timeout)
        cur = self.conn.cursor()
        cur.execute(to_mysql(sql), params or None)
        return cur

    @contextlib.contextmanager
    def tx(self):
        self.conn.ping(reconnect=True)
        self.conn.begin()
        self._in_tx = True
        try:
            yield
            self.conn.commit()
        except BaseException:
            with contextlib.suppress(Exception):  # 연결이 끊겼으면 서버가 이미 되돌림
                self.conn.rollback()
            raise
        finally:
            self._in_tx = False

    def top_seq(self, table: str = "item") -> int:
        row = self.execute("SELECT AUTO_INCREMENT FROM information_schema.TABLES "
                           "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ?", (table,)).fetchone()
        return int(row[0]) - 1 if row and row[0] else 0
