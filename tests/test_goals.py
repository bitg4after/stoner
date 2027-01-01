import time
from datetime import datetime

import pytest

from stoner import cli, goals, mcp_server, report, store, tags
from tests.test_tags import conn, defined, dispatcher  # noqa: F401  (같은 작업 단위·worktree 준비를 씀)

DUE = "2099-12-31"


def add(conn, name="rds", desired="운영 RDS 8.0", krs=("리허설", "운영 반영"), **kw):
    with conn:
        return goals.add(conn, name, desired, kw.pop("due", DUE), krs, kw.pop("now", 10.0), **kw)


def test_add_creates_the_tag_too_and_needs_due_and_key_results(conn):
    out = add(conn)
    assert out.startswith("목표 #rds 만듦\n새 태그 #rds 만듦")
    assert tags.definitions(conn)["rds"] == "운영 RDS 8.0"  # 바라는 상태가 태그 설명
    g = goals.get(conn, "rds")
    assert (g["state"], [k["text"] for k in g["krs"]], g["epic_key"]) == ("open", ["리허설", "운영 반영"], None)
    for kw in ({"due": ""}, {"due": "12/31"}, {"krs": ()}, {"krs": [str(i) for i in range(6)]}, {"desired": " "}):
        with pytest.raises(ValueError):
            add(conn, name="other", **kw)
    with pytest.raises(ValueError):  # 이미 열린 목표
        add(conn)


def test_add_promotes_an_existing_tag_and_its_work_comes_along(conn):
    from stoner import tasks
    defined(conn, "mwaa")
    tags.add(conn, "APP-1", ["mwaa"])
    with conn:
        tid = tasks.add(conn, "dag 옮기기", 1.0, owner="s1")
        tags.add_task(conn, tid, ["mwaa"], 1.0, "cli")
    out = add(conn, name="mwaa", desired="DAG 가 모두 MWAA 에서 돎", krs=["dev 이전"])
    assert "기존 태그를 목표로 올림 — 작업 1 · 할 일 1 가 따라옴" in out
    assert tags.definitions(conn)["mwaa"] == "mwaa 설명"  # 태그 설명은 그대로
    assert "작업 1" in "\n".join(goals.block(conn, time.time()))


def test_check_needs_evidence_and_flags_a_done_candidate(conn):
    add(conn)
    with pytest.raises(ValueError):
        goals.command(conn, "check", "rds", 11.0, caller="s1", root="/w", seq="1", evidence="")
    with pytest.raises(ValueError):
        goals.command(conn, "check", "rds", 11.0, caller="s1", root="/w", seq="9", evidence="PR #1")
    out = goals.command(conn, "check", "rds", 11.0, caller="s1", root="/w", seq="1", evidence="PR #1311")
    assert out == "목표 #rds · 핵심 결과 1 체크"  # 작업 세션도 체크는 됨
    out = goals.command(conn, "check", "#rds", 12.0, caller="s1", root="/w", seq=2, evidence="https://x/pull/2")
    assert "달성 후보" in out and "stoner goal done rds" in out
    assert goals.get(conn, "rds")["state"] == "open"  # 자동으로 안 닫음
    k = goals.get(conn, "rds")["krs"][0]
    assert (k["evidence"], k["by_session"]) == ("PR #1311", "s1")


def test_only_terminal_or_dispatcher_changes_goals(conn):
    with pytest.raises(ValueError):
        goals.command(conn, "add", "rds", 1.0, caller="s1", root="/w", desired="x", due=DUE, krs=["a"])
    disp = dispatcher(conn)
    goals.command(conn, "add", "rds", 1.0, caller=disp, root="/w", desired="x", due=DUE, krs=["a"])
    assert conn.execute("SELECT created_by, decided_via FROM goal").fetchone() == (disp, "dispatcher")
    for action in ("set", "done", "drop"):
        with pytest.raises(ValueError):
            goals.command(conn, action, "rds", 2.0, caller="s1", root="/w", due=DUE)


def test_drop_keeps_the_tag_and_the_goal_can_be_added_again(conn):
    add(conn)
    goals.command(conn, "check", "rds", 11.0, caller=None, root="/w", seq=1, evidence="PR #1")
    with conn:
        assert goals.close(conn, "rds", "dropped", 12.0) == "목표 #rds 내림 (태그 #rds 는 남음)"
    assert "rds" in tags.definitions(conn)
    with pytest.raises(ValueError):  # 닫힌 목표는 체크 안 됨
        goals.command(conn, "check", "rds", 13.0, caller=None, root="/w", seq=1, evidence="x")
    assert "#rds  내림" in goals.listing(conn, 13.0)
    add(conn, krs=["새 기준"], now=14.0)  # 다시 올리면 핵심 결과는 새로 1번부터
    g = goals.get(conn, "rds")
    assert (g["state"], [(k["seq"], k["text"], k["done_at"]) for k in g["krs"]]) == ("open", [(1, "새 기준", None)])


def test_set_changes_key_results_due_and_epic(conn):
    add(conn, epic="dp-12")
    assert goals.get(conn, "rds")["epic_key"] == "DP-12"
    with conn:
        goals.update(conn, "rds", 11.0, kr_add=["롤백 문서"], kr_rm=["1"], due="2099-01-01", epic="")
    g = goals.get(conn, "rds")
    assert [(k["seq"], k["text"]) for k in g["krs"]] == [(2, "운영 반영"), (3, "롤백 문서")]
    assert g["epic_key"] is None and datetime.fromtimestamp(g["due_at"]).date().isoformat() == "2099-01-01"
    for kw in ({}, {"kr_rm": ["7"]}, {"kr_rm": ["2", "3"]}, {"kr_add": [str(i) for i in range(4)]}):
        with pytest.raises(ValueError), conn:
            goals.update(conn, "rds", 12.0, **kw)


def test_tag_rename_follows_and_merge_retire_guard_open_goals(conn):
    add(conn)
    defined(conn, "db")
    with conn:
        tags.rename_tag(conn, "rds", "rds-upgrade", 11.0)
    assert goals.names(conn) == ["rds-upgrade"] and len(goals.get(conn, "rds")["krs"]) == 2  # 옛 이름으로도 찾음
    with conn:
        tags.merge_tag(conn, "db", "rds-upgrade", 12.0)  # 목표 아닌 태그는 목표로 합쳐짐
    add(conn, name="other")
    with pytest.raises(ValueError, match="둘 다 목표"), conn:
        tags.merge_tag(conn, "other", "rds-upgrade", 13.0)
    with pytest.raises(ValueError, match="열린 목표"), conn:
        tags.retire(conn, "rds-upgrade", 13.0)
    with conn:
        goals.close(conn, "other", "done", 14.0)
        tags.retire(conn, "other", 14.0)


def test_block_shows_key_results_and_tag_only_work_without_a_ratio(conn):
    now = time.time()
    add(conn, epic="DP-1200", now=now)
    goals.command(conn, "check", "rds", now, caller=None, root="/w", seq=1, evidence="PR #1311\n자세한 로그")
    defined(conn, "side", "idle")
    tags.add(conn, "APP-2", ["side"])
    with conn:
        conn.execute("INSERT INTO pull_request (url, repo, number, head, base, state, work_unit_id, first_seen_at, "
                     "updated_at, merged_at) VALUES ('u', 'r', 5, 'h', 'main', 'MERGED', 'APP-2', ?, ?, ?)", (now, now, now))
    lines = goals.block(conn, now)
    assert lines[0] == "목표 #rds · 핵심 결과 1/2 · D-" + str(
        (datetime(2099, 12, 31).date() - datetime.fromtimestamp(now).date()).days)
    assert "  ✓ 1. 리허설    근거: PR #1311" in lines and "  · 2. 운영 반영" in lines
    assert lines[4].startswith("  보조: 작업 0 · 활동 없음 · 에픽 DP-1200") or "에픽 DP-1200" in lines[4]
    tag_part = "\n".join(lines[lines.index("태그 (목표 없음)"):])
    assert "#side" in tag_part and "작업 1 · PR 1(머지 1)" in tag_part and "/" not in tag_part
    assert "#idle" not in tag_part  # 활동 없는 태그는 안 보임
    # 기간을 주면(report) 그 기간 안에 활동한 것만
    assert "#side" not in "\n".join(goals.block(conn, now, now + 10, now + 20))


def test_status_and_mcp_show_goals(conn, monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    add(conn)
    assert "목표 #rds · 핵심 결과 0/2" in report.status(conn, time.time(), "/w")
    assert "목표 #rds" not in report.status(conn, time.time(), "/w", tag="rds")  # 태그로 거를 때는 작업만
    monkeypatch.setattr(mcp_server, "ROOT", "/w")
    out = mcp_server.call("goal", {"action": "check", "name": "rds", "key_result": 1, "evidence": "PR #9"})
    assert "핵심 결과 1 체크" in out
    assert "✓ 1. 리허설" in mcp_server.call("goal", {})
    with pytest.raises(ValueError, match="핵심 결과 1~5개"):  # 도구 실패로 돌아감
        mcp_server.call("goal", {"action": "add", "name": "x", "desired_state": "s", "due": DUE, "key_results": []})


def test_cli_goal(conn, capsys, monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setattr(store, "work_root", lambda: "/w")
    def run(*argv):
        monkeypatch.setattr("sys.argv", ["stoner", *argv])
        cli.main()
    run("goal", "add", "rds", "운영", "RDS", "8.0", "--due", DUE, "--kr", "리허설", "--kr", "운영 반영")
    run("goal", "check", "rds", "2", "--evidence", "PR #3")
    run("goal", "show", "rds")
    out = capsys.readouterr().out
    assert "목표 #rds 만듦" in out and "바라는 상태: 운영 RDS 8.0" in out and "✓ 2. 운영 반영" in out
    with pytest.raises(SystemExit, match="근거 필요"):
        run("goal", "check", "rds", "1")


def test_status_settles_work_tags_once(conn, monkeypatch):
    settle = tags.settle
    calls = []

    def record_settlement(connection, *args):
        calls.append(connection)
        settle(connection, *args)

    monkeypatch.setattr(tags, "settle", record_settlement)
    report.status(conn, time.time(), "/w")
    assert calls == [conn]


def test_registered_orchestrator_follows_rename_and_is_released_when_goal_closes(conn):
    add(conn)
    with conn:
        goals.register_orchestrator(conn, "rds", "owner", 11)
        tags.rename_tag(conn, "rds", "upgrade", 12)
    assert goals.orchestrator_goal(conn, "owner") == "upgrade"
    with conn:
        goals.close(conn, "upgrade", "done", 13)
    assert goals.orchestrator_goal(conn, "owner") is None
    assert not conn.execute("SELECT role FROM session_role WHERE session_id = 'owner'").fetchone()


@pytest.mark.parametrize("lead,label", [(None, "목표 담당 미배정"), ("old", "담당 미접속 old"), ("lead", "목표 담당 접속 lead")])
def test_goal_ownership_is_read_only_in_top_and_mcp(conn, monkeypatch, lead, label):
    from stoner import agents, tasks, top

    now = time.time()
    add(conn)
    with conn:
        conn.execute("INSERT INTO agent_session(session_id,agent,started_at,last_seen_at) VALUES ('lead','claude',1,1)")
        if lead:
            goals.register_orchestrator(conn, "rds", lead, now)
        for state in ("working", "working", "review", "waiting-user", "done"):
            tid = tasks.add(conn, "test", now, owner="s1", state=state)
            tags.add_task(conn, tid, ["rds"], now, "manual")
    monkeypatch.setattr(agents, "live_sessions", lambda: agents.LiveSessions({"s1": 1, "lead": 2}, {"claude"}))
    monkeypatch.setattr(mcp_server, "ROOT", "/w")
    before = conn.execute("PRAGMA data_version").fetchone()
    conn.execute("PRAGMA query_only=ON")
    for text in (mcp_server.call("goal", {}), mcp_server.call("goal", {"action": "show", "name": "rds"}),
                 "\n".join(top.detail(conn, "goal", "rds", now, "/w")[1])):
        assert label in text
        assert "열린 할 일 4 · 진행 중 2 · 접속 작업자 1" in text
        assert ("담당 후보 s1" in text) == (lead != "lead")
    assert before == conn.execute("PRAGMA data_version").fetchone()

@pytest.mark.parametrize("action", ["list", "show"])
def test_goal_lookup_does_not_claim_first_codex_launch(conn, monkeypatch, action):
    import os

    add(conn)
    with conn:
        conn.execute("INSERT INTO codex_launch VALUES ('reserved', ?, ?)", (os.getcwd(), time.time() + 60))
        goals.register_orchestrator(conn, "rds", "reserved", time.time())
    monkeypatch.setenv("STONER_LAUNCH_ID", "reserved")
    text = mcp_server.call("goal", {"action": action, "name": "rds", "session": "fresh"})
    assert "담당 미접속 reserved" in text
    assert not store.session_exists(conn, "fresh")
    assert conn.execute("SELECT launch_id FROM codex_launch").fetchall() == [("reserved",)]
    assert conn.execute("SELECT session_id FROM session_role WHERE role='goal:rds'").fetchone() == ("reserved",)


@pytest.mark.parametrize("case", ["idle", "ended", "waiting", "completed", "continued"])
def test_goal_counts_follow_board_and_suggest_only_working_owners(conn, monkeypatch, case):
    from stoner import agents, tasks

    now = time.time()
    add(conn)
    with conn:
        tid = tasks.add(conn, "Work", now - 200, owner="s1")
        tags.add_task(conn, tid, ["rds"], now - 200, "manual")
        if case == "idle":
            conn.execute("UPDATE agent_session SET last_prompt_at=?,turn_ended_at=?", (now - 300, now - 100))
        if case == "ended":
            conn.execute("UPDATE agent_session SET ended_at=?", (now - 100,))
        if case == "waiting":
            conn.execute("INSERT INTO session_wait(session_id,since,reason) VALUES('s1',?,'permission')", (now - 100,))
        if case == "completed":
            conn.execute("INSERT INTO message(id,kind,sender,to_type,to_value,body,state,created_at,state_ack_at) "
                         "VALUES('msg','handoff','user','session','s1','Work','completed',?,?)", (now - 200, now - 100))
            conn.execute("UPDATE task SET handoff_id='msg' WHERE id=?", (tid,))
        if case == "continued":
            conn.execute("UPDATE agent_session SET continued_in='s2'")
            conn.execute("INSERT INTO agent_session(session_id,agent,started_at,last_seen_at) VALUES ('s2','claude',1,1)")
    live = agents.LiveSessions({} if case == "ended" else {"s1": 1}, {"claude"})
    monkeypatch.setattr(agents, "live_sessions", lambda: live)
    conn.execute("PRAGMA query_only=ON")
    text = goals.show(conn, "rds", "/w", now)
    assert f"열린 할 일 {int(case != 'completed')} · 진행 중 {int(case == 'continued')}" in text
    assert ("담당 후보 s2" in text) == (case == "continued")
    assert "담당 후보 s1" not in text
    assert f"Work ({tasks.detail(conn, tid, now).shown_state})" in text
