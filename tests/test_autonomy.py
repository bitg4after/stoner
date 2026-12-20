# ruff: noqa: F811
import pytest

from stoner import autonomy, mailbox, store
from tests.test_goals import add
from tests.test_tags import conn, dispatcher  # noqa: F401


def test_goal_policy_and_inheritance(conn):
    add(conn)
    dispatcher(conn)
    assert autonomy.context(conn, "s1") == ""
    conn.execute("INSERT INTO session_role VALUES ('goal:rds','s1',1,NULL)")
    assert "high" in autonomy.context(conn, "s1")
    mailbox.send(conn, sender="s1", kind="handoff", to_type="session", to_value="disp",
                 body="review", now=10, sender_verified=True)
    # Explicit dispatcher role wins over inherited policy.
    assert "normal" in autonomy.context(conn, "disp")
    conn.execute("DELETE FROM session_role WHERE role='dispatcher'")
    assert "goal:rds = normal" in autonomy.context(conn, "disp")
    autonomy.configure(conn, "goal:rds", "low", None, None)
    rendered = mailbox.render(mailbox.pending_for(conn, "disp", 11), conn)
    assert "low" in rendered and "accept-exposure" in rendered
    for level in autonomy.LEVELS:
        for action in autonomy.PROTECTED:
            assert autonomy.rule(level, action) == "ask"
        assert autonomy.rule(level, "unknown") == "ask"


def test_report_once_and_decision_count(conn, monkeypatch):
    monkeypatch.setattr(autonomy.guard_exception, "person_at_terminal", lambda: True)
    dispatcher(conn)
    autonomy.configure(conn, "dispatcher", "high", 3, None)
    autonomy.remind(conn, 10)
    autonomy.record(conn, "dispatcher", "choose A", "cost", "restore B", "disp", 12)
    assert "restore B" in autonomy.decisions(conn, "dispatcher")
    autonomy.memo.add(conn, "[decision dispatcher] unrelated", now=13, author="s1", kind="note", notify=False)
    autonomy.remind(conn, 10809)
    assert not mailbox.pending_for(conn, "disp", 10809)
    autonomy.remind(conn, 10810)
    autonomy.remind(conn, 10811)
    messages = mailbox.pending_for(conn, "disp", 10811)
    assert len(messages) == 1 and "결정 1건" in messages[0].body
    autonomy.configure(conn, "dispatcher", "normal", None, None)
    autonomy.remind(conn, 21611)
    assert len(mailbox.pending_for(conn, "disp", 21611)) == 1


def test_config_guard(conn):
    with pytest.raises(ValueError):
        autonomy.configure(conn, "dispatcher", "high", None, "s1")
    assert not store.get_setting(conn, "autonomy.dispatcher", "")


def test_cli(conn, monkeypatch, capsys):
    from stoner import cli, guard_exception
    monkeypatch.setattr(guard_exception, "person_at_terminal", lambda: True)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("STONER_LAUNCH_ID", raising=False)
    add(conn)
    dispatcher(conn)

    def run(*args):
        monkeypatch.setattr("sys.argv", ["stoner", *args])
        cli.main()
        return capsys.readouterr().out

    assert "high" in run("role", "set", "dispatcher", "--autonomy", "high")
    assert "disp" in run("role", "show")
    assert "high" in run("role", "show", "goal-orchestrator")
    assert "normal" in run("role", "set", "goal-orchestrator", "--autonomy", "normal")
    assert conn.execute("SELECT session_id FROM session_role").fetchall() == [("disp",)]
    assert "low" in run("goal", "set", "rds", "--autonomy", "low", "--report-hours", "2")
    assert "report-hours=2" in run("goal", "show", "rds")
    run("decision", "add", "--goal", "rds", "A", "--why", "fast", "--undo", "B")
    assert "fast" in run("decision", "list", "--goal", "rds")


def test_mcp_decision_and_goal_override(conn):
    from stoner import mcp_server
    add(conn)
    conn.execute("INSERT INTO session_role VALUES ('goal:rds','s1',1,NULL)")
    autonomy.configure(conn, "goal-orchestrator", "low", 4, None)
    assert autonomy.policy(conn, "goal:rds") == ("low", 4)
    autonomy.configure(conn, "goal:rds", "high", None, None)
    assert autonomy.policy(conn, "goal:rds") == ("high", 4)
    mcp_server.call("routine", {"operation": "memo", "session": "s1",
                                "arguments": {"title": "[decision goal:rds] A", "body": "why and undo", "kind": "note"}})
    assert "why and undo" in autonomy.decisions(conn, "goal:rds")
    assert "why and undo" not in autonomy.decisions(conn, "dispatcher")


def test_unverified_handoff_does_not_inherit(conn):
    add(conn)
    conn.execute("INSERT INTO session_role VALUES ('goal:rds','lead',1,NULL)")
    mailbox.send(conn, sender="lead", kind="handoff", to_type="session", to_value="s1",
                 body="review", now=10, sender_verified=False)
    assert not autonomy.context(conn, "s1")


def test_legacy_lane_requires_dispatcher(conn, monkeypatch):
    from stoner import goals
    add(conn)
    dispatcher(conn)
    monkeypatch.setattr(goals, "orchestrator_goal", lambda c, sid: "rds" if sid == "s1" else None, raising=False)
    mailbox.send(conn, sender="disp", kind="handoff", to_type="session", to_value="s1",
                 body="goal rds orchestrator", tags=["rds"], now=10, sender_verified=True)
    assert autonomy.owner(conn, "s1") == "goal:rds"
    conn.execute("INSERT INTO message_unverified_sender(message_id) SELECT id FROM message")
    assert autonomy.owner(conn, "s1") is None


def test_policy_boundaries_and_digest(conn):
    dispatcher(conn)
    first = autonomy.start_context(conn, "disp", 1)
    for action in ("Jira 변경", "기본 브랜치 push", "승인 범위 없는 작업 브랜치 push·PR"):
        assert action in first and action in autonomy.PROTECTED
    assert "비용 드는 경우 제외" in first
    assert "실제 도구 사용은 기존 승인 절차를 따른다" in first
    assert not autonomy.start_context(conn, "disp", 2)
    store.set_setting(conn, "autonomy.dispatcher", "low")
    assert "dispatcher = low" in autonomy.start_context(conn, "disp", 3)


def test_dispatcher_cannot_raise_own_level(conn, monkeypatch):
    from stoner import guard_exception
    dispatcher(conn)
    for caller in ("disp", None):
        monkeypatch.setattr(guard_exception, "person_at_terminal", lambda: False)
        with pytest.raises(ValueError):
            autonomy.configure(conn, "dispatcher", "high", None, caller)


def test_decision_guard_and_watchdog_cleanup(conn):
    dispatcher(conn)
    with pytest.raises(ValueError):
        autonomy.record(conn, "dispatcher", "A", "B", "C", "s1", 2)
    with pytest.raises(ValueError):
        autonomy.decisions(conn, "dispatcher", "s1")
    store.set_setting(conn, "autonomy.dispatcher", "high")
    autonomy.remind(conn, 10)
    autonomy.start_context(conn, "disp", 10)
    conn.execute("UPDATE agent_session SET ended_at=11 WHERE session_id='disp'")
    autonomy.remind(conn, 12)
    assert not conn.execute("SELECT 1 FROM watchdog WHERE kind LIKE 'autonomy%'").fetchone()


def test_start_only_hook(conn, tmp_path):
    from stoner import hook
    dispatcher(conn)
    payload = {"session_id": "disp", "cwd": str(tmp_path), "hook_event_name": "SessionStart"}
    assert "dispatcher = normal" in hook.handle("claude", payload, 10)
    assert "dispatcher = normal" not in (hook.handle("claude", payload, 11) or "")
    payload["hook_event_name"] = "UserPromptSubmit"
    assert "dispatcher = normal" not in (hook.handle("claude", payload, 12) or "")


def test_decision_list_is_bounded_and_owner_scoped(conn):
    from stoner import memo
    dispatcher(conn)
    for i in range(51):
        autonomy.record(conn, "dispatcher", f"choice-{i:03d}", "reason", "rollback", "disp", 10 + i)
    memo.add(conn, "[decision dispatcher] unrelated", now=70, author="s1", kind="note", notify=False)
    listing = autonomy.decisions(conn, "dispatcher", "disp")
    assert "choice-000" not in listing and "choice-050" in listing
    assert "unrelated" not in listing and listing.count("choice-") == 50
