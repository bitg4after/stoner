# ruff: noqa: F811  (conn·env·launcher fixtures imported from the shared test modules)
"""12-12 failover chain, P2 root-cause fixes (.brief stoner-failover-rca-20261213 b·c·d).

b) waiting-user stops the assignment clock: the lease is paused (NULL + lease_paused_at), so lease_failover neither wakes
   nor reassigns the session; leaving waiting-user gives the same epoch a fresh lease.
c) a dispatcher handoff to a session that already holds an open task is a follow-up instruction for that task (a note),
   not a new task with its own epoch-1 assignment and lease — unless it supersedes the held task.
d) a one-time approved `--to new` launch is not run when the same refs are already held live by another session, and
   the requester can withdraw its own request (`stoner request cancel <id>`).
"""
import pytest

from stoner import assignment, mailbox, oprequest, store, tasks
from tests.test_assignment_failover import (  # noqa: F401  (conn fixture)
    DISP, LEASE, NOW, WORK, Clock, FakeAdapter, assigned, conn, enable, epochs)
from tests.test_operation_request import (  # noqa: F401  (fixtures)
    T0, _fresh_listen, code_of, cycle, env, launcher, only, type_in)
from tests.test_userrun import OWNER, group

NEW = "n" * 8 + "-0000-0000-0000-000000000009"


def paused(conn, tid):
    return conn.execute("SELECT lease_until_active_tick, lease_paused_at FROM assignment "
                        "WHERE task_id = ? AND ended_at IS NULL", (tid,)).fetchone()


def set_state(conn, tid, state, at):
    with conn:
        tasks.update(conn, tid, at, state=state, caller=DISP)


# ---------------------------------------------------------------- b) waiting-user pauses the lease

def test_waiting_user_pauses_the_lease_and_failover_leaves_the_session(conn):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    set_state(conn, tid, "waiting-user", clock.wall)
    assert paused(conn, tid) == (None, clock.wall)
    clock.run(LEASE * 4)
    fake.check(conn, clock.wall)
    assert fake.woken == [] and fake.launched == []
    assert assignment.expired_assignments(conn) == []
    assert [e[:3] for e in epochs(conn, tid)] == [(1, WORK, False)]
    # a PostToolUse while paused renews nothing and does not bring the lease back
    assignment.renew_on_tool_use(conn, WORK)
    assert paused(conn, tid)[0] is None


def test_answer_resumes_the_same_epoch_with_a_fresh_lease(conn):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    set_state(conn, tid, "waiting-user", clock.wall)
    clock.run(LEASE * 3)
    set_state(conn, tid, "working", clock.wall)
    assert paused(conn, tid) == (assignment.active_clock(conn) + LEASE, None)
    clock.run(LEASE - 60)
    fake.check(conn, clock.wall)
    assert fake.woken == []
    clock.run(120)  # the resumed lease runs out like any other
    fake.check(conn, clock.wall)
    assert fake.woken == [WORK]
    assert [e[:3] for e in epochs(conn, tid)] == [(1, WORK, False)]


def test_waiting_user_pauses_an_already_expired_lease(conn):
    """The dispatcher sets waiting-user exactly when it finds a session stuck on a question — often after expiry."""
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    clock.run(LEASE + 60)
    assert assignment.expired_assignments(conn)
    set_state(conn, tid, "waiting-user", clock.wall)
    clock.run(LEASE * 2)
    fake.check(conn, clock.wall)
    assert fake.woken == [] and fake.launched == []
    with conn:  # the session itself may write again (not Expired) while it waits
        tasks.update(conn, tid, clock.wall, next_step="asked the user", caller=WORK)


def test_ack_accepted_after_waiting_resumes_the_lease(conn):
    tid, _ = assigned(conn)
    clock = Clock(conn)
    set_state(conn, tid, "waiting-user", clock.wall)
    hid = tasks.get(conn, tid).handoff_id
    with conn:
        mailbox.ack(conn, hid, WORK, clock.wall, state="accepted")
    assert tasks.get(conn, tid).state == "working"
    assert paused(conn, tid) == (assignment.active_clock(conn) + LEASE, None)


def test_waiting_user_leaves_a_row_without_lease_alone(conn):
    """Leases off (or an M1a backfilled row): nothing to pause, and leaving waiting-user issues none."""
    with conn:
        store.set_setting(conn, "assignment_lease_sec", "0")
    tid, _ = assigned(conn)
    clock = Clock(conn)
    set_state(conn, tid, "waiting-user", clock.wall)
    assert paused(conn, tid) == (None, None)
    with conn:
        store.set_setting(conn, "assignment_lease_sec", str(LEASE))
    set_state(conn, tid, "working", clock.wall)
    assert paused(conn, tid) == (None, None)


# ---------------------------------------------------------------- c) follow-up handoffs attach to the held task

def follow_up(conn, to=WORK, at=NOW, **kw):
    with conn:
        return mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=to, now=at,
                            body="stop: the user will answer the permission prompt", subject="stop and wait", **kw)


def test_follow_up_handoff_to_a_busy_session_is_a_note_not_a_task(conn):
    tid, _ = assigned(conn)
    before = conn.execute("SELECT COUNT(*) FROM task").fetchone()[0]
    hid = follow_up(conn)
    assert conn.execute("SELECT COUNT(*) FROM task").fetchone()[0] == before
    assert conn.execute("SELECT 1 FROM assignment WHERE handoff_id = ?", (hid,)).fetchone() is None
    note = tasks.get(conn, tid).note
    assert f"#{hid}" in note and "stop and wait" in note
    # still one holding: PostToolUse keeps renewing the real task
    clock = Clock(conn)
    clock.run(LEASE // 2)
    old = paused(conn, tid)[0]
    assignment.renew_on_tool_use(conn, WORK)
    assert paused(conn, tid)[0] == assignment.active_clock(conn) + LEASE > old


def test_follow_up_is_never_failed_over_on_its_own(conn):
    tid, _ = assigned(conn)
    follow_up(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    set_state(conn, tid, "waiting-user", clock.wall)
    clock.run(LEASE * 4)
    fake.check(conn, clock.wall)
    assert fake.launched == [] and fake.woken == []
    assert conn.execute("SELECT COUNT(*) FROM assignment WHERE ended_at IS NULL").fetchone()[0] == 1


def test_dispatcher_handoff_to_an_idle_session_is_still_a_new_task(conn):
    with conn:
        store.insert_session(conn, NEW, "claude", "1", "", "/tmp", None, NOW - 10)
    hid = follow_up(conn, to=NEW)
    (tid,) = conn.execute("SELECT id FROM task WHERE handoff_id = ?", (hid,)).fetchone()
    assert [e[:3] for e in epochs(conn, tid)] == [(1, NEW, False)]


def test_after_the_held_task_finishes_a_handoff_is_a_new_task(conn):
    tid, _ = assigned(conn)
    hid0 = tasks.get(conn, tid).handoff_id
    with conn:
        mailbox.ack(conn, hid0, WORK, NOW, state="completed")
    hid = follow_up(conn)
    assert conn.execute("SELECT 1 FROM task WHERE handoff_id = ?", (hid,)).fetchone()


def test_superseding_handoff_to_the_same_session_is_the_new_task(conn):
    from tests.test_assignment_failover import trust_dispatcher
    tid, _ = assigned(conn)
    trust_dispatcher(conn)
    hid = follow_up(conn, supersedes=[tid])
    (new_tid,) = conn.execute("SELECT id FROM task WHERE handoff_id = ?", (hid,)).fetchone()
    assert new_tid != tid and tasks.get(conn, tid).state == "declined"
    assert [e[:3] for e in epochs(conn, new_tid)] == [(1, WORK, False)]


# ---------------------------------------------------------------- d) one-time approved launch: duplicates and cancel

def channel_request(env, text="임계값 낮추기") -> str:
    with env.conn:
        src = mailbox.send(env.conn, kind="handoff", sender="external:telegram", to_type="session", to_value="disp",
                           body=text, now=T0 - 20, external_ok=True)
        env.conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, status, message_id, "
                         "received_at) VALUES ('telegram', ?, 'T1', ?, ?, 'routed', ?, ?)",
                         (f"T1:{src}", OWNER, text, src, T0 - 20))
    return src


def launch_card(env, refs) -> str:
    rid = oprequest.request_launch(env.conn, "disp", str(env.outside), "임계값 낮추기", T0, refs=refs)
    assert rid
    cycle(env, T0 + 1)
    return rid


def test_approved_launch_is_not_run_when_another_session_took_the_same_request(env, launcher):  # noqa: F811
    src = channel_request(env)
    launch_card(env, [f"#{src}"])
    with env.conn:  # 10 s later the dispatcher hands the same request to a live session another way
        mailbox.send(env.conn, kind="handoff", sender="disp", to_type="session", to_value="agent-1",
                     body="임계값 낮추기", now=T0 + 10, refs=[f"#{src}"])
    type_in(env, group(1, code_of(env)), T0 + 30)
    row = only(env)
    assert launcher == [] and row["state"] == "revoked"
    assert "agent-1"[:8] in row["error"] and f"#{src}" in row["error"]
    told = [b for (b,) in env.conn.execute("SELECT body FROM message WHERE kind = 'event' AND to_value = 'disp'")]
    assert any(row["id"] in b and "중복" in b for b in told)


def test_approved_launch_is_not_run_when_the_same_ref_went_to_a_busy_session(env, launcher):  # noqa: F811
    """The re-sent handoff became a follow-up note of the recipient's held task (c): still the same work."""
    with env.conn:
        mailbox.send(env.conn, kind="handoff", sender="disp", to_type="session", to_value="agent-1",
                     body="다른 일", now=T0 - 10)
        mailbox.send(env.conn, kind="handoff", sender="disp", to_type="session", to_value="agent-1",
                     body="이것도", now=T0 + 10, refs=["#abcd1234"])
    launch_card(env, ["#abcd1234"])
    type_in(env, group(1, code_of(env)), T0 + 30)
    assert launcher == [] and only(env)["state"] == "revoked"


def test_approved_launch_runs_when_the_other_holder_is_gone(env, launcher):  # noqa: F811
    src = channel_request(env)
    launch_card(env, [f"#{src}"])
    with env.conn:
        mailbox.send(env.conn, kind="handoff", sender="disp", to_type="session", to_value="agent-1",
                     body="임계값 낮추기", now=T0 + 10, refs=[f"#{src}"])
        env.conn.execute("UPDATE agent_session SET ended_at = ? WHERE session_id = 'agent-1'", (T0 + 20,))
    type_in(env, group(1, code_of(env)), T0 + 30)
    assert len(launcher) == 1 and only(env)["state"] == "approved"


def test_requester_cancels_an_open_card(env, launcher):  # noqa: F811
    rid = launch_card(env, [])
    code = code_of(env)
    with pytest.raises(ValueError):
        oprequest.cancel(env.conn, rid, "agent-1", T0 + 5)  # not the requester
    oprequest.cancel(env.conn, f"#{rid}", "disp", T0 + 5)
    assert only(env)["state"] == "revoked"
    cycle(env, T0 + 6)  # listen retires the card
    type_in(env, group(1, code), T0 + 30)
    assert launcher == [] and only(env)["state"] == "revoked"
    with pytest.raises(ValueError):
        oprequest.cancel(env.conn, rid, "disp", T0 + 40)  # already handled


def test_cancel_after_approval_before_execution_stops_the_launch(env, launcher, monkeypatch):  # noqa: F811
    rid = launch_card(env, [])
    real = oprequest._execute

    def cancel_first(conn, ch, pin, who, now, log):
        oprequest.cancel(conn, rid, "disp", now)  # the requester withdrew between approval and the next round
        return real(conn, ch, pin, who, now, log)

    monkeypatch.setattr(oprequest, "_execute", cancel_first)
    type_in(env, group(1, code_of(env)), T0 + 30)
    assert launcher == [] and only(env)["state"] == "revoked"


def test_refusal_note_names_the_cancel_command():
    assert "stoner request cancel abc123" in oprequest.refusal_note("abc123")
