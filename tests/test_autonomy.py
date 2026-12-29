# ruff: noqa: F811
import pytest

from stoner import assignment, autonomy, goals, i18n, mailbox, store, tasks, watchdog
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


def test_the_report_of_the_dispatcher_follows_the_order_of_the_board(conn, monkeypatch):
    monkeypatch.setattr(autonomy.guard_exception, "person_at_terminal", lambda: True)
    dispatcher(conn)
    store.set_setting(conn, "autonomy.dispatcher", "high")
    autonomy.remind(conn, 1)
    keys = [tasks.add(conn, f"Task {n}", 5 + n) for n in range(2)]
    autonomy.remind(conn, 10810)
    assert "보드에서 정함" not in mailbox.pending_for(conn, "disp", 10810)[0].body  # nobody has put anything in order
    store.set_setting(conn, tasks.BACKLOG_ORDER, f'["task:{keys[1]}", "task:{keys[0]}"]')
    keys.append(tasks.add(conn, "Task 2", 11000))
    autonomy.remind(conn, 21611)
    body = mailbox.pending_for(conn, "disp", 21611)[-1].body
    assert f"맡길 순서 (보드에서 정함): #{keys[2]} → #{keys[1]} → #{keys[0]}\n" in body and "자동 배정이 아니라" in body


def test_report_once_and_decision_count(conn, monkeypatch):
    monkeypatch.setattr(autonomy.guard_exception, "person_at_terminal", lambda: True)
    dispatcher(conn)
    store.set_setting(conn, "autonomy.dispatcher", "high")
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
    store.set_setting(conn, "autonomy.dispatcher", "normal")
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


def test_decision_list_is_bounded_and_follows_role(conn):
    from stoner import memo
    dispatcher(conn)
    for i in range(51):
        autonomy.record(conn, "dispatcher", f"choice-{i:03d}", "reason", "rollback", "disp", 10 + i)
    memo.add(conn, "[decision dispatcher] unrelated", now=70, author="s1", kind="note", notify=False)
    conn.execute("UPDATE session_role SET session_id='s1' WHERE role='dispatcher'")
    with pytest.raises(ValueError):
        autonomy.decisions(conn, "dispatcher", "disp")
    listing = autonomy.decisions(conn, "dispatcher", "s1")
    assert "author=disp" in listing and "author=s1" in listing
    assert listing == autonomy.decisions(conn, "dispatcher")
    assert "choice-000" not in listing and "choice-050" in listing
    assert "unrelated" in listing and listing.count("choice-") == 49


@pytest.mark.parametrize("key", ["autonomy.dispatcher", "report_hours.goal:rds"])
def test_config_cannot_bypass_policy(conn, monkeypatch, key):
    from stoner import cli
    monkeypatch.setattr("sys.argv", ["stoner", "config", "set", key, "3"])
    with pytest.raises(SystemExit, match="role set"):
        cli.main()
    from argparse import Namespace
    with pytest.raises(SystemExit, match="role set"):
        cli.cmd_config(Namespace(action="set", key=key, value="3"))
    assert not store.get_setting(conn, key, "")


@pytest.mark.parametrize("source", ["compact", "clear", "resume"])
def test_restored_hook_gets_policy_again(conn, tmp_path, source):
    from stoner import hook
    dispatcher(conn)
    payload = {"session_id": "disp", "cwd": str(tmp_path), "hook_event_name": "SessionStart", "source": source}
    for now in (10, 11):
        assert "dispatcher = normal" in hook.handle("claude", payload, now)


def test_notify_policy_change_only(conn, monkeypatch):
    monkeypatch.setattr(autonomy.guard_exception, "person_at_terminal", lambda: True)
    dispatcher(conn)
    autonomy.configure(conn, "dispatcher", "low", None, None)
    autonomy.configure(conn, "dispatcher", "low", None, None)
    assert len(conn.execute("SELECT id FROM message WHERE kind='event' AND to_value='disp' AND body LIKE '%low%'").fetchall()) == 1


def test_role_change_respects_goal_override(conn):
    add(conn)
    conn.execute("INSERT INTO session_role VALUES ('goal:rds','s1',1,NULL)")
    autonomy.configure(conn, "goal-orchestrator", "low", None, None)
    autonomy.configure(conn, "goal:rds", "high", None, None)
    autonomy.configure(conn, "goal-orchestrator", "normal", None, None)
    events = [body for (body,) in conn.execute("SELECT body FROM message WHERE kind='event' AND to_value='s1' ORDER BY rowid")]
    assert len(events) == 2
    assert "goal:rds = low" in events[0] and "goal:rds = high" in events[1]


def test_policy_change_reaches_inheriting_workers(conn):
    add(conn)
    dispatcher(conn)
    conn.execute("DELETE FROM session_role WHERE role='dispatcher'")
    conn.execute("INSERT INTO session_role VALUES ('goal:rds','s1',1,NULL)")
    mid = mailbox.send(conn, sender="s1", kind="handoff", to_type="session", to_value="disp",
                       body="review", now=10, sender_verified=True)

    def events(sid):
        return [body for (body,) in conn.execute(
            "SELECT body FROM message WHERE kind='event' AND to_value=? ORDER BY rowid", (sid,))]

    autonomy.configure(conn, "goal:rds", "normal", None, None)  # high → normal: the worker was already capped at normal
    assert len(events("s1")) == 1 and events("disp") == []
    autonomy.configure(conn, "goal:rds", "low", None, None)
    assert len(events("disp")) == 1 and "goal:rds = low" in events("disp")[0]
    autonomy.configure(conn, "goal:rds", None, 5, None)  # report hours do not concern workers
    assert len(events("disp")) == 1
    conn.execute("UPDATE message SET state='completed' WHERE id=?", (mid,))
    autonomy.configure(conn, "goal:rds", "normal", None, None)
    assert len(events("disp")) == 1


def test_goal_default_change_reaches_inheriting_workers(conn):
    add(conn)
    dispatcher(conn)
    conn.execute("DELETE FROM session_role WHERE role='dispatcher'")
    conn.execute("INSERT INTO session_role VALUES ('goal:rds','s1',1,NULL)")
    mailbox.send(conn, sender="s1", kind="handoff", to_type="session", to_value="disp",
                 body="review", now=10, sender_verified=True)
    autonomy.configure(conn, "goal-orchestrator", "low", None, None)
    query = "SELECT COUNT(*) FROM message WHERE kind='event' AND to_value='disp'"
    assert conn.execute(query).fetchone()[0] == 1
    autonomy.configure(conn, "goal:rds", "low", None, None)
    autonomy.configure(conn, "goal-orchestrator", "normal", None, None)  # the goal's own setting wins
    assert conn.execute(query).fetchone()[0] == 1


START, PERIOD = 100, 3 * 3600


@pytest.fixture
def leads(conn):
    add(conn)
    dispatcher(conn)
    goals.register_orchestrator(conn, "rds", "s1", START)
    store.set_setting(conn, "autonomy.dispatcher", "high")
    autonomy.remind(conn, START)
    return conn


def reports(conn, n):
    now = START + n * PERIOD
    autonomy.remind(conn, now)
    return sorted(sid for sid, in conn.execute(
        "SELECT to_value FROM message WHERE sender='stoner' AND body LIKE '% 정기 보고 — %' AND created_at=?", (now,)))


def handoff(conn, now=101):
    return mailbox.send(conn, sender="disp", kind="handoff", to_type="session", to_value="s1",
                        body="do it", now=now, sender_verified=True)


def test_idle_resume_after_restart_and_reassignment(leads):
    assert reports(leads, 1) == []
    goals.check(leads, "rds", 1, "done", START + PERIOD + 1)
    assert reports(leads, 1.5) == []
    assert reports(leads, 2) == ["disp", "s1"]
    assert reports(leads, 3) == []
    leads.commit()
    other = store.connect()
    try:
        watchdog.prune(other, START + PERIOD * 24)
        assert "보고 쉬는 중(변화 없음, 마지막 보고 " in goals.show(other, "rds", "/w", START + PERIOD * 24)
        with i18n.using_language("en"):
            assert "Reports paused" in goals.show(other, "rds", "/w", START + PERIOD * 24)
        autonomy.record(other, "goal:rds", "A", "B", "C", "s1", START + PERIOD * 23)
        assert reports(other, 24) == ["disp", "s1"]
        assert reports(other, 24.01) == []
        assert "보고 쉬는 중" not in goals.show(other, "rds", "/w", START + PERIOD * 24)
        assert reports(other, 25) == []
        other.execute("INSERT INTO agent_session(session_id,agent,started_at,last_seen_at) VALUES('new','claude',1,1)")
        goals.register_orchestrator(other, "rds", "new", START + PERIOD * 25 + 1, replace=True)
        assert "보고 쉬는 중" not in goals.show(other, "rds", "/w", START + PERIOD * 25 + 2)
        assert reports(other, 26) == []
        goals.update(other, "rds", START + PERIOD * 26 + 1, kr_add=["more"])
        assert reports(other, 27) == ["disp", "new"]
    finally:
        other.close()


def test_reports_read_receipts_events_and_lease_do_not_feed_back(leads):
    mid = handoff(leads)
    assert reports(leads, 1) == ["disp", "s1"]
    now = START + PERIOD + 1
    report, = leads.execute("SELECT id FROM message WHERE sender='stoner' AND to_value='s1'").fetchone()
    mailbox.mark_delivered(leads, [mid, report], "s1", "test", now)
    mailbox.ack(leads, mid, "s1", now)
    assignment.tick(leads, now)
    assignment.tick(leads, now + 10)
    assignment.renew_on_tool_use(leads, "s1")
    assert leads.execute("SELECT lease_until_active_tick FROM assignment").fetchone() == (assignment.LEASE_DEFAULT + 10,)
    mailbox.send(leads, sender="stoner", kind="event", to_type="session", to_value="s1", body="notice", now=now)
    for ref, body in ((report, "nothing new"), (mid, "[정기 보고] 변화 없음"), (mid, "[progress] [정기 보고] done")):
        mailbox.send(leads, sender="s1", kind="reply", to_type="session", to_value="disp", reply_to=ref, body=body, now=now)
    assert reports(leads, 2) == []
    mailbox.send(leads, sender="s1", kind="reply", to_type="session", to_value="disp", reply_to=mid,
                 body="result", now=now + PERIOD)
    assert reports(leads, 3) == ["disp", "s1"]
    assert reports(leads, 4) == []


def test_running_waiting_and_expiring(leads):
    mid = handoff(leads)
    mailbox.ack(leads, mid, "s1", 102, state="accepted")
    assert reports(leads, 1) == ["disp", "s1"]
    now = START + 2 * PERIOD
    leads.execute("UPDATE agent_session SET last_prompt_at=?, last_seen_at=? WHERE session_id='s1'", (now - 50, now - 5))
    assert reports(leads, 2) == ["s1"]
    assert reports(leads, 3) == []  # stale turn
    leads.execute("INSERT INTO session_wait(session_id,since) VALUES('s1',?)", (now + PERIOD + 1,))
    leads.execute("UPDATE agent_session SET last_prompt_at=?, last_seen_at=? WHERE session_id='s1'", (now + 2 * PERIOD - 5, now + 2 * PERIOD - 5))
    assert reports(leads, 4) == []
    leads.execute("INSERT INTO remote_ask(token,session_id,kind,summary,state,created_at) "
                  "VALUES('a','s1','question','?','sent',?)", (now + 3 * PERIOD - 3500,))
    assert "s1" in reports(leads, 5)
    leads.execute("UPDATE remote_ask SET state='done', answered_at=?", (now + 3 * PERIOD + 1,))
    leads.execute("UPDATE session_wait SET cleared_at=?", (now + 3 * PERIOD + 1,))
    assert reports(leads, 6) == ["disp", "s1"]
    assert reports(leads, 7) == []


def test_waiting_task_and_pending_question(leads):
    tid = tasks.add(leads, "choose", 101, owner="s1", state="waiting-user")
    ask = mailbox.send(leads, sender="s1", kind="event", to_type="channel", to_value="telegram",
                       body="choose?", now=102, ttl=3 * PERIOD)
    autonomy.memo.add(leads, "choose", author="s1", kind="pending", source=ask, notify=False, now=103)
    assert "s1" not in reports(leads, 1)
    assert "s1" not in reports(leads, 2)
    assert "s1" in reports(leads, 3)
    tasks.update(leads, tid, START + 3 * PERIOD + 1, state="review")
    assert reports(leads, 4) == ["disp", "s1"]


@pytest.mark.parametrize("failure", ["wake", "stall", "lease-candidate", "failed"])
def test_dispatcher_sees_new_failure_even_when_waiting(leads, failure):
    leads.execute("INSERT INTO session_wait(session_id,since) VALUES('disp',101)")
    if failure == "failed":
        tasks.add(leads, "failure", 102, state="failed")
    else:
        leads.execute("INSERT INTO watchdog(kind,ref,since,alerted_at) VALUES(?,'other',1,102)", (failure,))
    assert reports(leads, 1) == ["disp"]
    assert reports(leads, 2) == []


def test_top_answer_not_a_notification_and_independent_report_clocks(leads):
    from stoner import lanes, top_message
    store.set_setting(leads, "report_hours.goal:rds", "1")
    tid = tasks.add(leads, "plan", START - 1, owner="s1")
    leads.execute("INSERT INTO session_wait(session_id,since,reason) VALUES('s1',101,?)", (lanes.ASK_REASON,))
    top_message.send(leads, "s1", "use plan B", 102, bound=top_message.binding(leads, tasks.get(leads, tid)))
    assert reports(leads, 1 / 3) == ["s1"]
    assert reports(leads, 2 / 3) == []
    assert reports(leads, 1) == ["disp"]
    mailbox.send(leads, kind="event", sender="user", to_type="session", to_value="s1",
                 priority="wake", body="notice", now=START + PERIOD + 1)
    assert reports(leads, 2) == []


def test_alert_after_report_in_same_watchdog_tick(leads):
    mid = handoff(leads)
    assert reports(leads, 1) == ["disp", "s1"]
    for sid in ("disp", "s1"):
        ids = [m.id for m in mailbox.pending_for(leads, sid, START + PERIOD)]
        mailbox.mark_delivered(leads, ids, sid, "test", START + PERIOD)
    # Idle reports are skipped, but _stalled runs later in this very same tick.
    alert, = watchdog.check(leads, START + 2 * PERIOD)
    assert mid in alert.text and "확인·답 없음" in alert.text
    assert reports(leads, 2) == []
    assert reports(leads, 3) == ["disp"]
    assert reports(leads, 4) == []


def test_dead_owner_with_open_task_is_reported_once(leads):
    handoff(leads)
    assert reports(leads, 1) == ["disp", "s1"]
    assert reports(leads, 2) == []
    leads.execute("UPDATE agent_session SET ended_at=? WHERE session_id='s1'", (START + 2 * PERIOD + 1,))
    assert reports(leads, 3) == ["disp"]
    assert reports(leads, 4) == []


@pytest.mark.parametrize("subject,body", [
    (None, "변화 없음"), (None, "[progress] goal:rds 정기 보고: 변화 없음"),
    ("rds 정기 보고", "지난번과 동일"), (None, "[#signal 정기 보고] 없음"),
])
def test_reports_on_role_handoff_and_reactions_do_not_restart_reports(leads, subject, body):
    mid = handoff(leads)
    goals.register_orchestrator(leads, "rds", "s1", 101, replace=True)
    assert reports(leads, 1) == ["disp", "s1"]
    now = START + PERIOD + 1
    report = mailbox.send(leads, sender="s1", kind="reply", to_type="session", to_value="disp",
                          reply_to=mid, subject=subject, body=body, now=now, sender_verified=True)
    assert reports(leads, 2) == []
    mailbox.send(leads, sender="disp", kind="reply", to_type="session", to_value="s1",
                 reply_to=report, body="읽었습니다", now=now + PERIOD)
    assert reports(leads, 3) == []
    mailbox.ack(leads, mid, "s1", now + 2 * PERIOD, state="completed")
    assert reports(leads, 4) == ["disp", "s1"]


def test_leads_reacting_to_each_others_reports(leads):
    add(leads, name="other")
    store.insert_session(leads, "second", "claude", None, "", "/w", None, 101)
    goals.register_orchestrator(leads, "other", "second", 102)
    assert reports(leads, 1) == []
    now = START + PERIOD + 1
    for sender, to in (("s1", "second"), ("second", "s1")):
        report = mailbox.send(leads, sender=sender, kind="event", to_type="session", to_value=to, body="소식", now=now)
        mailbox.send(leads, sender=to, kind="reply", to_type="session", to_value=sender,
                     reply_to=report, body="읽었습니다", now=now + 1)
    assert reports(leads, 2) == []


def test_direct_requests_and_terminal_input_but_not_dispatcher_channel_reply(leads):
    from stoner import guard
    from tests.test_ingress import FakeChannel, OWNER, ingest, msg

    assert guard.record_prompt(leads, "disp", "새 요청", 101)
    assert reports(leads, 1) == ["disp"]
    store.set_setting(leads, "telegram_allowed_users", OWNER)
    now = START + PERIOD + 1
    ingest(leads, FakeChannel(), msg(1, "새 일"), now=now)
    mid, = leads.execute("SELECT message_id FROM inbound WHERE status='routed'").fetchone()
    assert reports(leads, 2) == ["disp"]
    mailbox.send(leads, sender="disp", kind="reply", to_type="channel", to_value="telegram",
                 reply_to=mid, body="답변", now=now + PERIOD)
    assert reports(leads, 3) == []


def test_another_worker_finishing_a_tagged_task(leads):
    store.insert_session(leads, "worker", "claude", None, "", "/w", None, 1)
    tid = tasks.add(leads, "subtask", START - 1, owner="worker")
    leads.execute("INSERT INTO task_tag(task_id,tag,source,created_at) VALUES(?,'rds','cli',99)", (tid,))
    assert reports(leads, 1) == []
    tasks.update(leads, tid, START + PERIOD + 1, state="done")
    assert reports(leads, 2) == ["disp", "s1"]
    assert reports(leads, 3) == []


def test_legacy_cursor_and_interval_change(leads):
    leads.execute("UPDATE watchdog SET attempt_at=NULL WHERE kind='autonomy'")
    goals.check(leads, "rds", 1, "done", 101)
    store.set_setting(leads, "report_hours.goal:rds", "1")
    assert reports(leads, 1 / 3) == ["s1"]
    store.set_setting(leads, "report_hours.goal:rds", "6")
    goals.check(leads, "rds", 2, "done", START + PERIOD)
    assert reports(leads, 1) == ["disp"]
    assert reports(leads, 2) == []
    assert reports(leads, 2 + 1 / 3) == ["s1"]


def test_clock_rollback_restarts_schedule_without_repeating_future_changes(leads):
    goals.check(leads, "rds", 1, "old", START + 5 * PERIOD)
    assert reports(leads, 6) == ["disp", "s1"]
    assert reports(leads, 0) == []
    goals.check(leads, "rds", 2, "new", START + 1)
    assert reports(leads, 1) == ["disp", "s1"]
    assert reports(leads, 2) == []


def test_older_watchdog_without_attempt_column(leads):
    leads.executescript("ALTER TABLE watchdog DROP COLUMN attempt_at; PRAGMA user_version=0;")
    other = store.connect()
    try:
        assert reports(other, 1) == []
        handoff(other, START + PERIOD + 1)
        assert reports(other, 2) == ["disp", "s1"]
    finally:
        other.close()


def test_input_before_first_watchdog_tick(conn):
    from stoner import guard
    dispatcher(conn)
    store.set_setting(conn, "autonomy.dispatcher", "high")
    assert guard.record_prompt(conn, "disp", "new request", START - 1)
    autonomy.remind(conn, START)
    assert reports(conn, 1) == ["disp"]
    assert reports(conn, 2) == []


def test_ack_range_uses_an_index(leads):
    statements = []
    leads.set_trace_callback(statements.append)
    try:
        assert reports(leads, 1) == []
    finally:
        leads.set_trace_callback(None)
    checks = [q for q in statements if "state_ack_at" in q]
    assert checks
    for query in checks:
        plan = [row[-1] for row in leads.execute("EXPLAIN QUERY PLAN " + query)]
        assert not any(step.startswith("SCAN message") for step in plan), plan


def test_idle_checks_do_not_hold_the_writer_lock(leads, monkeypatch):
    leads.commit()
    other = store.connect(timeout=0)
    checked = []
    original = autonomy._needs_report

    def check(conn, sid, *args):
        with other:
            other.execute("BEGIN IMMEDIATE")
        checked.append(sid)
        return original(conn, sid, *args)

    try:
        monkeypatch.setattr(autonomy, "_needs_report", check)
        assert reports(leads, 1) == []
        assert sorted(checked) == ["disp", "s1"]
    finally:
        other.close()


def test_batched_lead_progress_on_later_handoff_does_not_loop(leads):
    mid = handoff(leads)
    assert reports(leads, 1) == ["disp", "s1"]
    mailbox.send(leads, sender="s1", sender_verified=True, kind="reply", to_type="session", to_value="disp",
                 reply_to=mid, body="[progress] goal:rds 정기 보고: 동일", now=START + PERIOD + 1)
    assert reports(leads, 2) == []


def test_concurrent_watchdog_wins_only_once(leads, monkeypatch):
    handoff(leads)
    leads.commit()
    other = store.connect(timeout=0)
    original = autonomy._needs_report

    def concurrent(conn, *args):
        monkeypatch.setattr(autonomy, "_needs_report", original)
        with other:
            autonomy.remind(other, START + PERIOD)
        return original(conn, *args)

    try:
        monkeypatch.setattr(autonomy, "_needs_report", concurrent)
        assert reports(leads, 1) == ["disp", "s1"]
    finally:
        other.close()
