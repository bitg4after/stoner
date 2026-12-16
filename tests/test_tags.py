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


def defined(conn, *names):
    """손 태그는 정의된 이름만 붙음 → 테스트에서 쓸 태그를 먼저 정의"""
    with conn:
        for n in names:
            tags.define(conn, n, f"{n} 설명", 1.0)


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
    assert tags.listing(conn, "/w") == "#exp  2  APP-1, APP-2  — (설명 필요)\n#infra  1  APP-1  — (설명 필요)"  # 처음 볼 때 기존 태그를 정의 목록에 옮김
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
    defined(conn, "exp")
    tags.add(conn, "untracked:/w/scratch", ["exp"])
    with conn:
        conn.execute("UPDATE worktree SET work_unit_id = 'APP-3' WHERE path = '/w/scratch'")
    assert tags.by_unit(conn)["APP-3"] == ["exp"]
    assert "untracked:/w/scratch" not in tags.by_unit(conn)  # 옛 작업 이름으로 목록에 한 번 더 나오지 않음
    assert tags.listing(conn, "/w") == "#exp  1  APP-3  — exp 설명"


def test_handoff_with_ticket_tags_at_once(conn):
    defined(conn, "exp")
    with conn:
        mailbox.send(conn, kind="handoff", sender="d", to_type="session", to_value="s1", body="x", now=10.0,
                     ticket_key="APP-7", tags=["Exp"])
    assert tags.by_unit(conn) == {"APP-7": ["exp"]}


def test_handoff_tags_land_on_work_done_after_it(conn):
    worked(conn, "s1", "/w/APP-1-a", 5.0)  # 메시지 전에 한 작업
    defined(conn, "exp", "infra")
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
    defined(conn, "exp", "infra")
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


def test_default_cli_status_translates_stored_events(conn, monkeypatch):
    import subprocess
    import sys

    monkeypatch.setenv("STONER_LANG", "en")
    with conn:
        conn.execute(
            "INSERT INTO event_log (ts, work_unit_id, kind, summary, source) VALUES (?, 'APP-1', 'worktree', ?, 'sync')",
            (time.time(), "worktree 생성 sample"),
        )
    result = subprocess.run(
        [sys.executable, "-m", "stoner.entry", "status"], capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "worktree created sample" in result.stdout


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
    defined(conn, "exp")
    assert call("tag", action="add", tags=["exp"], ticket="APP-2") == "APP-2 title APP-2  + #exp"
    assert call("tag") == "#exp  1  APP-2  — exp 설명"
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
    defined(conn, "exp")
    monkeypatch.setattr("sys.argv", ["stoner", "tag", "add", "Exp", "--ticket", "APP-1"])
    cli.main()
    monkeypatch.setattr("sys.argv", ["stoner", "tag"])
    cli.main()
    assert capsys.readouterr().out.splitlines() == ["APP-1 title APP-1  + #exp", "#exp  1  APP-1  — exp 설명"]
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
    with conn:  # review 는 브랜치 종류라 자동 태그 이름 → 정의 없이 붙음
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
    defined(conn, "first", "second")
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


# ---------- 정의된 태그·할 일 태그 ----------

def dispatcher(conn, sid="disp"):
    with conn:
        conn.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at) VALUES (?, 'claude', 1, 1)",
                     (sid,))
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', ?, 1.0)", (sid,))
    return sid


def test_seed_moves_hand_tags_once_and_skips_automatic_ones(conn):
    with conn:
        for unit, tag, src in (("APP-1", "exp", "msg:m1"), ("APP-1", "feat", "branch"), ("APP-1", "login-page", "branch"),
                               ("APP-1", "pr-3", "msg:m1"), ("APP-1", "r", "msg:m1"), ("APP-2", "app-9", "msg:m2")):
            conn.execute("INSERT INTO work_tag (work_unit_id, tag, source, created_at) VALUES (?, ?, ?, 1)", (unit, tag, src))
    tags.require_defined(conn, ["exp"])  # 옮긴 태그는 바로 통과
    assert conn.execute("SELECT name, description, decided_via FROM tag_def").fetchall() == [("exp", "", "seed")]
    tags.add(conn, "APP-2", ["later"])  # 한 번만: 옮긴 뒤에 붙은 손 태그는 정의 목록에 안 들어감
    with pytest.raises(ValueError):
        tags.require_defined(conn, ["later"])


def test_undefined_tag_is_refused_with_similar_names(conn):
    defined(conn, "pii-sweep")
    with pytest.raises(ValueError) as e:
        mailbox.send(conn, kind="handoff", sender="d", to_type="session", to_value="s1", body="x", now=1.0, tags=["pii"])
    assert "#pii" in str(e.value) and "#pii-sweep" in str(e.value) and "--tag-new" in str(e.value)
    with pytest.raises(ValueError):
        tags.command(conn, "add", ["sweep"], 1.0, caller=None, root="/w", cwd=None, ticket="APP-1")
    # 자동 태그 이름(레포·브랜치 종류·pr-N·티켓 키)은 정의 없이
    tags.require_defined(conn, ["r", "fix", "pr-12", "app-3"])


def test_new_tag_name_checks(conn):
    defined(conn, "mwaa")
    for name, desc in (("mwaaa", "오타"), ("feat", "브랜치 종류"), ("pr-1", "PR"), ("mwaa", "이미 있음"), ("new", "")):
        with pytest.raises(ValueError):
            tags.define(conn, name, desc, 2.0)
    with conn:
        tags.define(conn, "mwaa", "MWAA 이전", 2.0, edit=True)
    assert tags.definitions(conn)["mwaa"] == "MWAA 이전"


def test_only_terminal_or_dispatcher_defines(conn):
    disp = dispatcher(conn)
    assert tags.command(conn, "def", ["rds", "RDS", "업그레이드"], 1.0, caller=disp, root="/w", cwd=None).startswith(
        "새 태그 #rds 만듦")
    assert conn.execute("SELECT description, created_by, decided_via FROM tag_def WHERE name = 'rds'").fetchone() == (
        "RDS 업그레이드", disp, "dispatcher")
    with pytest.raises(ValueError):
        tags.command(conn, "def", ["other", "x"], 1.0, caller="s1", root="/w", cwd=None)
    with pytest.raises(ValueError):  # 작업 세션은 send --tag-new 도 못 씀
        mailbox.send(conn, kind="handoff", sender="s1", to_type="session", to_value="disp", body="x", now=1.0,
                     tag_new="other=x")


def test_handoff_tags_land_on_the_request_row_and_tag_new_creates_one(conn):
    from stoner import tasks
    disp = dispatcher(conn)
    defined(conn, "pii")
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender=disp, to_type="session", to_value="s1", body="RDS 올려 줘",
                           now=10.0, tags=["pii"], tag_new="rds-upgrade=RDS 버전 올리기")
    task = tasks.get(conn, mid)
    assert tags.by_task(conn) == {task.id: ["pii", "rds-upgrade"]}
    assert conn.execute("SELECT decided_via FROM tag_def WHERE name = 'rds-upgrade'").fetchone() == ("dispatcher",)
    assert "#pii #rds-upgrade" in tasks.render(conn, 20.0)
    assert "RDS 올려" not in tasks.render(conn, 20.0, tag="other")
    assert json.loads(tasks.as_json(conn, 20.0, tag="#PII"))["open"][0]["tags"] == ["pii", "rds-upgrade"]
    notice = tags.new_notice(conn, "rds-upgrade")
    assert notice.startswith("새 태그 #rds-upgrade 만듦") and "merge rds-upgrade" in notice
    worked(conn, "s1", "/w/APP-1-a", 20.0)  # 받은 세션이 그 뒤 만진 작업에도
    assert tags.by_unit(conn)["APP-1"] == ["pii", "rds-upgrade"]


def test_task_tag_added_later_reaches_the_work_done_for_it(conn):
    from stoner import tasks
    disp = dispatcher(conn)
    defined(conn, "exp")
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender=disp, to_type="session", to_value="s1", body="조사", now=10.0)
    tid = tasks.get(conn, mid).id
    worked(conn, "s1", "/w/APP-2-b", 20.0)
    assert "exp" not in tags.by_unit(conn).get("APP-2", [])
    assert tags.command(conn, "add", ["exp"], 30.0, caller=None, root="/w", cwd=None, task_refs=[str(tid)]) == \
        f"#{tid}  + #exp"
    assert "exp" in tags.by_unit(conn)["APP-2"]
    tags.command(conn, "rm", ["exp"], 31.0, caller=None, root="/w", cwd=None, task_refs=[str(tid)])
    assert tags.by_task(conn) == {}
    with pytest.raises(ValueError):
        tags.command(conn, "add", ["exp"], 32.0, caller=None, root="/w", cwd=None, task_refs=["999"])


def test_merge_and_rename_move_tags_and_keep_the_old_name_as_alias(conn):
    from stoner import tasks
    disp = dispatcher(conn)
    defined(conn, "rds", "aurora")
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender=disp, to_type="session", to_value="s1", body="x", now=10.0,
                           tags=["aurora"])
    tid = tasks.get(conn, mid).id
    worked(conn, "s1", "/w/APP-1-a", 20.0)
    assert tags.by_unit(conn)["APP-1"] == ["aurora"]
    assert tags.command(conn, "merge", ["aurora", "rds"], 30.0, caller=None, root="/w", cwd=None) == "#aurora  → #rds 로 합침"
    assert tags.by_unit(conn)["APP-1"] == ["rds"]  # handoff 메시지에 남은 옛 이름도 settle 이 새 이름으로
    assert tags.by_task(conn) == {tid: ["rds"]}
    with pytest.raises(ValueError) as e:
        tags.require_defined(conn, ["aurora"])
    assert "#aurora → #rds" in str(e.value)
    tags.command(conn, "rename", ["rds", "rds-upgrade"], 40.0, caller=None, root="/w", cwd=None)
    assert tags.by_unit(conn)["APP-1"] == ["rds-upgrade"] and tags.by_task(conn) == {tid: ["rds-upgrade"]}
    assert tags.aliases(conn) == {"aurora": "rds-upgrade", "rds": "rds-upgrade"}
    assert tags.definitions(conn) == {"rds-upgrade": "rds 설명"}
    assert tags.show(conn, "aurora", "/w", 50.0) == "#aurora  → #rds-upgrade 로 합침"
    with conn:
        tags.retire(conn, "rds-upgrade", 60.0)
    with pytest.raises(ValueError):
        tags.require_defined(conn, ["rds-upgrade"])


def test_ticket_checks(conn, monkeypatch):
    from stoner import tickets
    defined(conn, "exp")
    with conn:
        conn.execute("INSERT INTO ticket_check (key, found, checked_at) VALUES ('APP-404', 0, 1)")
    with pytest.raises(ValueError):  # Jira 에 없다고 확인된 키는 handoff 에서도 막음 (조회는 안 함)
        mailbox.send(conn, kind="handoff", sender="d", to_type="session", to_value="s1", body="x", now=1.0,
                     ticket_key="APP-404")
    asked = []

    def verify(c, keys, now):
        asked.extend(keys)
        c.execute("INSERT INTO ticket_check (key, found, checked_at) VALUES (?, 0, ?)", (next(iter(keys)), now))
    monkeypatch.setattr(tickets, "verify", verify)
    with pytest.raises(ValueError):  # tag add --ticket 은 모르는 키를 Jira 에 물어봄
        tags.command(conn, "add", ["exp"], 2.0, caller=None, root="/w", cwd=None, ticket="APP-500")
    assert asked == ["APP-500"]
    assert tags.command(conn, "add", ["exp"], 3.0, caller=None, root="/w", cwd=None, ticket="APP-1") == \
        "APP-1 title APP-1  + #exp"
    monkeypatch.setattr(tickets, "verify", lambda *a: None)  # 조회 실패: 붙이고 경고
    assert tags.command(conn, "add", ["exp"], 4.0, caller=None, root="/w", cwd=None, ticket="APP-600").endswith(
        "(stoner 가 모르는 티켓 — 키 확인)")


def test_listing_and_show_include_tasks_and_descriptions(conn):
    from stoner import tasks
    defined(conn, "exp", "idle")
    with conn:
        tid = tasks.add(conn, "요청", 1.0, owner="s1")
    tags.command(conn, "add", ["exp"], 2.0, caller=None, root="/w", cwd=None, task_refs=[str(tid)])
    tags.add(conn, "APP-1", ["exp"])
    assert tags.listing(conn, "/w").splitlines() == [
        f"#exp  1  APP-1  할 일 #{tid}  — exp 설명", "#idle  0  — idle 설명"]
    out = tags.show(conn, "exp", "/w", 10.0)
    assert out.splitlines()[1:] == ["exp 설명", f"할 일: #{tid} 요청 (working)", "작업: APP-1"]
