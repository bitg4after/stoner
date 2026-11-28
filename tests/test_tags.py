import time

import pytest

from stoner import mailbox, mcp_server, report, store, tags


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    monkeypatch.delenv("STONER_LANG", raising=False)
    c = store.connect()
    now = time.time()
    with c:
        for uid, key, origin in (("APP-1", "APP-1", "ticket"), ("APP-2", "APP-2", "ticket"),
                                 ("untracked:/w/scratch", None, "untracked"), ("repo:base", None, "untracked")):
            c.execute("INSERT INTO work_unit (id, ticket_key, title, origin, created_at, updated_at) VALUES (?,?,?,?,1,1)",
                      (uid, key, f"title {uid}", origin))
        for path, uid, base in (("/w/APP-1-a", "APP-1", 0), ("/w/APP-2-b", "APP-2", 0), ("/w/scratch", "untracked:/w/scratch", 0),
                                ("/w/base", "repo:base", 1)):
            c.execute("INSERT INTO worktree (path, repo, branch, work_unit_id, last_active_at, first_seen_at, last_seen_at, "
                      "is_base) VALUES (?, 'r', 'b', ?, ?, 0, ?, ?)", (path, uid, now, now, base))
        c.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at) VALUES ('s1', 'claude', 1, 1)")
    yield c
    c.close()


def worked(conn, sid, path, at):
    with conn:
        conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, worked_at) "
                     "VALUES (?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET worked_at = excluded.worked_at", (sid, path, at, at, at))


def test_clean_accepts_any_name_but_no_spaces():
    assert tags.clean(" #Sidestream-Experiment ") == "sidestream-experiment"
    assert tags.clean("실험") == "실험"
    for bad in ("", "#", "a b", "a,b", "x" * 65):
        with pytest.raises(ValueError):
            tags.clean(bad)


def test_add_remove_and_listing(conn):
    assert tags.add(conn, "APP-1", ["exp", "#EXP", "infra"]) == ["exp", "infra"]
    tags.add(conn, "APP-2", ["exp"])
    assert tags.by_unit(conn) == {"APP-1": ["exp", "infra"], "APP-2": ["exp"]}
    assert tags.listing(conn, "/w") == "#exp  2  APP-1, APP-2\n#infra  1  APP-1"
    tags.remove(conn, "APP-1", ["exp"])
    assert tags.by_unit(conn) == {"APP-1": ["infra"], "APP-2": ["exp"]}
    tags.add(conn, "APP-1", ["exp"])
    assert tags.by_unit(conn)["APP-1"] == ["exp", "infra"]


def test_unit_for_cwd_and_ticket(conn):
    assert tags.unit_for(conn, None, "/w/APP-1-a/src") == "APP-1"
    assert tags.unit_for(conn, "APP-9", "/w/APP-1-a") == "APP-9"
    with pytest.raises(ValueError):
        tags.unit_for(conn, None, "/w/base")  # 기준 checkout 은 작업 단위가 아님
    with pytest.raises(ValueError):
        tags.unit_for(conn, None, "/elsewhere")


def test_untracked_tag_moves_when_worktree_gets_ticket(conn):
    tags.add(conn, "untracked:/w/scratch", ["exp"])
    with conn:
        conn.execute("UPDATE worktree SET work_unit_id = 'APP-3' WHERE path = '/w/scratch'")
    assert tags.by_unit(conn)["APP-3"] == ["exp"]


def test_handoff_with_ticket_tags_at_once(conn):
    with conn:
        mailbox.send(conn, kind="handoff", sender="d", to_type="session", to_value="s1", body="x", now=10.0,
                     ticket_key="APP-7", tags=["Exp"])
    assert tags.by_unit(conn) == {"APP-7": ["exp"]}


def test_handoff_tags_land_on_work_done_after_it(conn):
    worked(conn, "s1", "/w/APP-1-a", 5.0)  # 메시지 전에 한 작업
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender="d", to_type="session", to_value="s1", body="x", now=10.0,
                           tags=["exp", "infra"])
    assert tags.by_unit(conn) == {}
    worked(conn, "s1", "/w/APP-2-b", 20.0)
    worked(conn, "s1", "/w/base", 20.0)
    assert tags.by_unit(conn) == {"APP-2": ["exp", "infra"]}
    assert conn.execute("SELECT DISTINCT source FROM work_tag").fetchall() == [(f"msg:{mid}",)]
    tags.remove(conn, "APP-2", ["infra"])  # 뗀 태그는 다시 안 붙음
    assert tags.by_unit(conn) == {"APP-2": ["exp"]}


def test_tags_only_with_handoff(conn):
    with pytest.raises(ValueError):
        mailbox.send(conn, kind="event", sender="d", to_type="session", to_value="s1", body="x", now=1.0, tags=["exp"])


def test_status_shows_and_filters_by_tag(conn):
    tags.add(conn, "APP-1", ["exp"])
    out = report.status(conn, time.time(), "/w")
    assert "APP-1" in out and "#exp" in out and "APP-2" in out
    out = report.status(conn, time.time(), "/w", tag="#EXP")
    assert "APP-1" in out and "APP-2" not in out


def test_mcp_tag_tool_and_who_filter(conn, monkeypatch):
    monkeypatch.setattr(mcp_server, "ROOT", "/w")
    monkeypatch.chdir("/")

    def call(name, **args):
        resp = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                  "params": {"name": name, "arguments": args}})
        return resp["result"]["content"][0]["text"]

    assert call("tag") == "태그 없음"
    assert call("tag", action="add", tags=["exp"], ticket="APP-2") == "APP-2  + #exp"
    assert call("tag") == "#exp  1  APP-2"
    worked(conn, "s1", "/w/APP-2-b", 1.0)
    monkeypatch.setattr(mcp_server.agents, "live_sessions", lambda: {})
    monkeypatch.setattr(mcp_server.store, "live_ids", lambda *a: set())
    monkeypatch.setattr(mcp_server.store, "is_live", lambda *a: True)
    assert call("who", tag="exp").endswith("APP-2-b  #exp")
    assert call("who", tag="other") == "살아 있는 세션 없음"
    assert call("tag", action="remove", tags=["exp"], ticket="APP-2") == "APP-2  - #exp"


def test_cli_tag_add_and_list(conn, monkeypatch, capsys):
    from stoner import cli
    monkeypatch.chdir("/")
    monkeypatch.setattr("sys.argv", ["stoner", "tag", "add", "Exp", "--ticket", "APP-1"])
    cli.main()
    monkeypatch.setattr("sys.argv", ["stoner", "tag"])
    cli.main()
    assert capsys.readouterr().out.splitlines() == ["APP-1  + #exp", "#exp  1  APP-1"]
    monkeypatch.setattr("sys.argv", ["stoner", "tag", "add", "x"])
    with pytest.raises(SystemExit):  # worktree 밖 + --ticket 없음
        cli.main()
