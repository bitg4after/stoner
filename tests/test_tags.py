import json
import time

import pytest

from stoner import classify, external, mailbox, mcp_server, report, store, tags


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
    assert tags.clean(" #Big-Experiment ") == "big-experiment"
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
    assert "untracked:/w/scratch" not in tags.by_unit(conn)  # 옛 작업 이름으로 목록에 한 번 더 나오지 않음
    assert tags.listing(conn, "/w") == "#exp  1  APP-3"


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


def test_inbox_and_notice_show_handoff_tags(conn):
    with conn:
        mailbox.send(conn, kind="handoff", sender="d", to_type="session", to_value="s1", body="x", now=time.time(),
                     subject="일", tags=["exp", "infra"])
        mailbox.send(conn, kind="handoff", sender="d", to_type="session", to_value="s1", body="y", now=time.time())
    tagged, plain = sorted(mailbox.pending_for(conn, "s1", time.time()), key=lambda m: m.body)
    assert tagged.tags == ["exp", "infra"] and plain.tags == []
    out = mailbox.render([tagged, plain])
    assert "    subject: 일\n    tags: #exp #infra\n    x" in out
    assert out.count("tags:") == 1  # 태그 없는 메시지엔 줄 없음
    with conn:
        mailbox.mark_delivered(conn, [tagged.id], "s1", "test", time.time())
    assert "    tags: #exp #infra" in mcp_server.call("inbox", {"session": "s1"})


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


def test_for_branch_repo_kind_and_short_topic():
    assert tags.for_branch("stoner", "feat/auto-tagging") == ["stoner", "feat", "auto-tagging"]
    assert tags.for_branch("app", "fix/board-stale-items") == ["app", "fix", "board-stale"]
    assert tags.for_branch("app", "APP-12-login-page", "APP-12") == ["app", "login-page"]
    assert tags.for_branch("app", "codex/fix-login") == ["app", "fix", "login"]
    assert tags.for_branch("app", "feature/APP-9", "APP-9") == ["app", "feat"]
    assert tags.for_branch("My Repo", None) == []  # 태그로 못 쓰는 이름은 버림
    assert tags.for_prs([28, 3, 28, 31, 40]) == ["pr-40", "pr-31", "pr-28"]


def test_handoff_gets_repo_pr_and_ticket_tags_without_tag_flag(conn):
    with conn:
        conn.execute("UPDATE worktree SET repo = 'stoner' WHERE path = '/w/APP-1-a'")
        mid = mailbox.send(conn, kind="handoff", sender="d", to_type="session", to_value="s1", now=10.0,
                           subject="stoner PR #28 리뷰", body="https://github.com/o/crypto_arbitrage/pull/7 도 봐 줘",
                           refs=["#092c4d34"], tags=["Review"])
    stored = conn.execute("SELECT tags FROM message WHERE id = ?", (mid,)).fetchone()[0]
    assert json.loads(stored) == ["review", "crypto_arbitrage", "stoner", "pr-28", "pr-7"]  # 손으로 준 게 앞
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender="d", to_type="ticket", to_value="APP-2", body="x", now=11.0)
    assert json.loads(conn.execute("SELECT tags FROM message WHERE id = ?", (mid,)).fetchone()[0]) == ["r", "app-2"]
    assert "app-2" not in tags.by_unit(conn).get("APP-2", [])  # 자기 티켓 키는 그 작업에 안 붙임
    with conn:  # 태그로 쓸 게 없으면 NULL 그대로
        mid = mailbox.send(conn, kind="handoff", sender="d", to_type="session", to_value="s1", body="일반 요청", now=12.0)
    assert conn.execute("SELECT tags FROM message WHERE id = ?", (mid,)).fetchone()[0] is None


def test_handoff_to_worktree_tags_its_work_at_once(conn):
    with conn:
        conn.execute("UPDATE worktree SET repo = 'stoner' WHERE path = '/w/scratch'")
        mailbox.send(conn, kind="handoff", sender="d", to_type="worktree", to_value="/w/scratch", body="x", now=1.0)
        mailbox.send(conn, kind="handoff", sender="d", to_type="worktree", to_value="/w/base", body="x", now=2.0)
    assert tags.by_unit(conn) == {"untracked:/w/scratch": ["stoner"]}


def test_handoff_tags_stop_at_the_next_handoff(conn):
    with conn:
        mailbox.send(conn, kind="handoff", sender="d", to_type="session", to_value="s1", body="x", now=10.0,
                     tags=["first"])
        mailbox.send(conn, kind="handoff", sender="d", to_type="session", to_value="s1", body="y", now=30.0,
                     tags=["second"])
    worked(conn, "s1", "/w/APP-1-a", 20.0)  # 첫 일
    worked(conn, "s1", "/w/APP-2-b", 40.0)  # 두 번째 handoff 뒤에 처음 손댄 일
    assert tags.by_unit(conn) == {"APP-1": ["first"], "APP-2": ["second"]}


def test_manual_tags_kept_and_removed_auto_tags_stay_removed(conn):
    tags.add(conn, "APP-1", ["stoner"], source="cli")
    with conn:
        tags.add_auto(conn, "APP-1", ["stoner", "feat"], 5.0, "branch")
    assert conn.execute("SELECT source FROM work_tag WHERE tag = 'stoner'").fetchone()[0] == "cli"
    tags.remove(conn, "APP-1", ["feat"])
    with conn:
        tags.add_auto(conn, "APP-1", ["feat"], 6.0, "branch")
    assert tags.by_unit(conn) == {"APP-1": ["stoner"]}


def test_sync_tags_worktree_units_from_repo_branch_and_prs(conn, tmp_path):
    from stoner import sync
    from stoner.git_scan import Worktree
    from stoner.snapshot import Row, Snapshot
    keep = classify.Verdict(classify.PROTECT, [])
    pr = external.PullRequest(28, "feat/auto-tagging", "main", "OPEN", None, "u28")
    rows = [Row(Worktree("stoner", tmp_path / "auto", "feat/auto-tagging", "h"), [pr], None, 1.0, keep),
            Row(Worktree("stoner", tmp_path / "main", "main", "h", is_main=True), [], None, 1.0, keep)]
    with conn:
        sync.sync(conn, Snapshot(tmp_path, rows, [], {}, False, True, [], 100.0))
    got = tags.by_unit(conn)
    assert got[f"untracked:{tmp_path / 'auto'}"] == ["auto-tagging", "feat", "pr-28", "stoner"]
    assert f"untracked:{tmp_path / 'main'}" not in got  # 기준 checkout 은 작업 단위가 아님
    out = report.status(conn, 100.0, str(tmp_path), tag="stoner")
    assert "#auto-tagging #feat #pr-28 #stoner" in out and "APP-1" not in out
