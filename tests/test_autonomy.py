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
    assert "high" in autonomy.context(conn, "disp")
    autonomy.configure(conn, "goal:rds", "low", None, None)
    rendered = mailbox.render(mailbox.pending_for(conn, "disp", 11), conn)
    assert "low" in rendered and "accept-exposure" in rendered
    for level in autonomy.LEVELS:
        for action in autonomy.PROTECTED:
            assert autonomy.rule(level, action) == "ask"
        assert autonomy.rule(level, "unknown") == "ask"


def test_report_once_and_decision_count(conn):
    dispatcher(conn)
    autonomy.configure(conn, "dispatcher", "high", 3, None)
    autonomy.remind(conn, 10)
    autonomy.record(conn, "dispatcher", "choose A", "cost", "restore B", "disp", 12)
    assert "restore B" in autonomy.decisions(conn, "dispatcher")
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
    from stoner import cli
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
