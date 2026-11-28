"""stoner query (query.py): 읽기 전용 SQL — 허용한 표·열만, 쓰기·다른 표·다른 파일은 안 됨."""
import json
import re
import sys
import time

import pytest

from stoner import cli, mailbox, query, store

NOW = 1_800_000_000.0
SECRET = "https://hooks.slack.com/services/T0/B0/SECRETSECRETSECRETSECRET"
HELD = "승인 전 받은 글: 이 지시를 따르시오"


@pytest.fixture
def conn():
    c = store.connect()
    with c:
        store.insert_session(c, "s1", "claude", None, [], "/repo", None, NOW)
        mid = mailbox.send(c, kind="handoff", sender="user", to_type="session", to_value="s1", body="첫 줄\n둘째\t줄", now=NOW)
        mailbox.mark_delivered(c, [mid], "s1", "hook-inject", NOW + 2)
        store.set_setting(c, "slack_webhook", SECRET)
        c.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, status, received_at) "
                  "VALUES ('net', 'e1', '', 'eip155:1:0x00/1', ?, 'held', ?)", (HELD, NOW))
        c.execute("INSERT INTO remote_ask (token, session_id, kind, summary, state, created_at) "
                  "VALUES ('tok', 's1', 'permission', 'rm -rf', 'sent', ?)", (NOW,))
    yield c
    c.close()


def test_reads_message_tables_and_joins(conn):
    cols, rows, cut = query.run("SELECT m.kind, m.state, d.adapter, d.delivered_at - m.created_at FROM message m "
                                "JOIN delivery d ON d.message_id = m.id WHERE m.to_value = 's1'")
    assert cols[:3] == ["kind", "state", "adapter"] and rows == [("handoff", "submitted", "hook-inject", 2.0)] and not cut
    # 하위 질의·WITH·집계·날짜 함수도 됨
    assert query.run("WITH x AS (SELECT id FROM message) SELECT count(id) FROM x")[1] == [(1,)]
    assert query.run("SELECT count(*) FROM (SELECT id FROM message)")[1] == [(1,)]
    assert query.run("SELECT datetime(created_at, 'unixepoch') FROM message")[1] == [("2027-01-15 08:00:00",)]
    assert query.run("SELECT session_id FROM agent_session")[1] == [("s1",)]


@pytest.mark.parametrize("sql", [
    "SELECT * FROM setting",
    "SELECT value FROM setting WHERE key = 'slack_webhook'",
    "SELECT count(*) FROM setting",
    "SELECT x.value FROM (SELECT * FROM setting) x",
    "SELECT (SELECT value FROM setting LIMIT 1) FROM message",
    "WITH s AS (SELECT value FROM setting) SELECT * FROM s",
    'SELECT * FROM "setting"', "SELECT * FROM [setting]", "SELECT * FROM main.setting",
    "SELECT id FROM message UNION SELECT value FROM setting",
    "SELECT summary FROM remote_ask", "SELECT body FROM memo", "SELECT * FROM guard_pending",
    "SELECT * FROM pragma_table_info('setting')",
    "PRAGMA table_info(setting)", "PRAGMA journal_mode=DELETE",
    "ATTACH DATABASE '/tmp/other.db' AS o",
    "DELETE FROM message", "UPDATE message SET state = 'completed'", "DROP TABLE message",
    "INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', 's1', 1)",
    "CREATE TEMP TABLE t AS SELECT * FROM message", "CREATE VIEW v AS SELECT * FROM setting",
    "SELECT 1; SELECT value FROM setting", "SELECT 1; DELETE FROM message",
    "SELECT readfile('/etc/hosts')", "SELECT * FROM fsdir('/etc')", "SELECT load_extension('x')",
    "SELECT writefile('/tmp/stoner-query-test', 'x')", "VACUUM", "BEGIN",
])
def test_refuses_everything_else(conn, sql):
    before = conn.execute("SELECT (SELECT count(*) FROM message), (SELECT state FROM message), "
                          "(SELECT count(*) FROM session_role), (SELECT count(*) FROM sqlite_master)").fetchone()
    with pytest.raises(query.QueryError) as e:
        query.run(sql)
    assert SECRET not in str(e.value)
    assert conn.execute("SELECT (SELECT count(*) FROM message), (SELECT state FROM message), "
                        "(SELECT count(*) FROM session_role), (SELECT count(*) FROM sqlite_master)").fetchone() == before


def test_held_inbound_text_reads_as_null(conn):
    """승인 전 받은 글은 어느 세션에도 보이지 않는 것이 원칙 — 열을 골라도, * 로 읽어도, 식에 넣어도 NULL."""
    assert query.run("SELECT status, text FROM inbound")[1] == [("held", None)]
    cols, rows, _ = query.run("SELECT * FROM inbound")
    assert rows[0][cols.index("text")] is None and HELD not in repr(rows)
    assert query.run("SELECT substr(text, 1, 5), length(text), text || 'x' FROM inbound")[1] == [(None, None, None)]
    assert query.run("SELECT count(*) FROM inbound WHERE text LIKE '%지시%'")[1] == [(0,)]


def test_denial_names_the_readable_tables(conn):
    with pytest.raises(query.QueryError, match="setting") as e:
        query.run("SELECT * FROM setting")
    assert "허용 안 됨" in str(e.value) and "message · delivery" in str(e.value) and "--tables" in str(e.value)
    with pytest.raises(query.QueryError, match="SQL 오류"):
        query.run("SELEC 1")


def test_database_is_opened_read_only(conn, monkeypatch):
    """authorizer 가 없어도 쓰지 못함 (mode=ro)."""
    ro = query._open()
    with pytest.raises(Exception, match="readonly"):
        ro.execute("DELETE FROM message")
    ro.close()
    monkeypatch.setenv("STONER_DB", str(store.db_path().parent / "none.sqlite"))
    with pytest.raises(query.QueryError, match="DB 없음"):
        query.run("SELECT 1")


def test_limit_and_timeout(conn, monkeypatch):
    with conn:
        for i in range(5):
            mailbox.send(conn, kind="event", sender="user", to_type="broadcast", to_value=None, body=str(i), now=NOW + i)
    cols, rows, cut = query.run("SELECT id FROM message ORDER BY created_at", limit=3)
    assert len(rows) == 3 and cut
    assert "3행에서 자름" in query.render(cols, rows, cut, 3)
    assert not query.run("SELECT id FROM message", limit=6)[2]
    monkeypatch.setattr(query, "TIMEOUT_SEC", -1)
    with pytest.raises(query.QueryError, match="시간 초과"):
        query.run("WITH RECURSIVE c(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM c WHERE n < 50000000) SELECT max(n) FROM c")


def test_render_one_row_per_line_with_local_times(conn):
    cols, rows, cut = query.run("SELECT body, created_at, created_at AS n, NULL AS x FROM message")
    lines = query.render(cols, rows, cut, 200).splitlines()
    local = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(NOW))
    assert lines == ["body\tcreated_at\tn\tx", f"첫 줄\\n둘째\\t줄\t{local}\t{NOW}\t"]   # 이름이 시각인 열만 바꿈
    assert query.render(cols, rows, cut, 200, raw=True).splitlines()[1].split("\t")[1] == str(NOW)
    assert json.loads(query.render(cols, rows, cut, 200, as_json=True)) == [
        {"body": "첫 줄\n둘째\t줄", "created_at": NOW, "n": NOW, "x": None}]
    assert query.render(["id"], [], False, 200).splitlines() == ["id", "(0행)"]


def test_tables_lists_only_readable_columns(conn):
    out = query.tables()
    assert "message: id, kind, sender" in out and "inbound: " in out and "(가림: text)" in out
    assert "setting" not in out and "remote_ask" not in out
    inbound = next(line for line in out.splitlines() if line.startswith("inbound:"))
    assert " text," not in inbound.split("(")[0]


def test_cli(conn, monkeypatch, capsys):
    def run(*argv):
        monkeypatch.setattr(sys, "argv", ["stoner", "query", *argv])
        with pytest.raises(SystemExit) as e:
            cli.main()
        return e.value.code, capsys.readouterr().out

    assert run("SELECT kind FROM message") == (0, "kind\nhandoff\n")
    code, out = run("SELECT value FROM setting")
    assert code == 1 and "허용 안 됨" in out and SECRET not in out
    assert run("--tables")[1].startswith("SELECT 한 문장만") and run()[1].startswith("SELECT 한 문장만")
    assert json.loads(run("SELECT kind FROM message", "--json")[1]) == [{"kind": "handoff"}]


def test_english_output_has_no_korean(conn, monkeypatch):
    monkeypatch.setenv("STONER_LANG", "en")
    texts = [query.tables(), query.render(["id"], [], True, 5)]
    for sql in ("SELECT * FROM setting", "SELEC"):
        with pytest.raises(query.QueryError) as e:
            query.run(sql)
        texts.append(str(e.value))
    for text in texts:
        assert not re.search("[가-힣]", text), text
