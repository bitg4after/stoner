# ruff: noqa: F811  (conn·env·launcher fixtures imported from the shared test modules)
"""12-12 failover chain, P2 root-cause fixes (.brief stoner-failover-rca-20261213 b·c·d).

b) waiting-user stops the assignment clock: the lease is paused (NULL + lease_paused_at), so lease_failover neither wakes
   nor reassigns the session; leaving waiting-user gives the same epoch a fresh lease.
c) a dispatcher handoff is a new task by default; only `send --follow-up <task>` (MCP follow_up) attaches it to a task
   the receiving session holds, as a follow-up with no task row, assignment or lease of its own (PR #281 review).
d) a one-time approved `--to new` launch is not run when the requester itself handed the same refs to a session after
   the request was made and that session still holds the work live; the requester can withdraw its own request
   (`stoner request cancel <id>`).
"""
import pytest

from stoner import assignment, lease_failover, mailbox, oprequest, shared, store, tasks, watchdog
from tests.test_assignment_failover import (  # noqa: F401  (conn fixture)
    DISP, LEASE, NOW, WORK, Clock, FakeAdapter, assigned, conn, enable, epochs, events_to, handoff_of, open_wait)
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

@pytest.mark.parametrize("state", ["waiting-user", "waiting-session"])
def test_waiting_pauses_the_lease_and_failover_leaves_the_session(conn, state):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    set_state(conn, tid, state, clock.wall)
    assert paused(conn, tid) == (None, clock.wall)
    clock.run(LEASE * 4)
    fake.check(conn, clock.wall)
    assert fake.woken == [] and fake.launched == []
    assert assignment.expired_assignments(conn) == []
    assert [e[:3] for e in epochs(conn, tid)] == [(1, WORK, False)]
    # a PostToolUse while paused renews nothing and does not bring the lease back
    assignment.renew_on_tool_use(conn, WORK)
    assert paused(conn, tid)[0] is None


def test_listener_pauses_existing_waiting_session_and_resumes(conn):
    tid, _ = assigned(conn)
    clock, fake = Clock(conn), FakeAdapter()
    with conn:  # already waiting when upgrading
        conn.execute("UPDATE task SET state='waiting-session' WHERE id=?", (tid,))
    clock.run(LEASE * 2)
    assert not assignment.expired_assignments(conn)
    fake.check(conn, clock.wall)
    assert paused(conn, tid) == (None, clock.wall)
    assert not conn.execute("SELECT 1 FROM message WHERE kind='event'").fetchone()
    set_state(conn, tid, "working", clock.wall)
    assert paused(conn, tid) == (assignment.active_clock(conn) + LEASE, None)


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


@pytest.mark.parametrize("wait", ["waiting-user", "waiting-session", "session_wait"])
@pytest.mark.parametrize("dead", [True, False])
def test_long_wait_still_gets_one_wake_or_exit_notice(conn, wait, dead):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    if wait == "session_wait":
        open_wait(conn, WORK, NOW)
    else:
        set_state(conn, tid, wait, NOW)
    fake.check(conn, NOW)
    clock.sleep(lease_failover.STALE_SEC + 1)
    if dead:
        fake.alive_set.discard(WORK)
    elif wait == "session_wait":
        with conn:
            conn.execute("UPDATE session_wait SET cleared_at=?", (clock.wall,))
    else:
        set_state(conn, tid, "working", clock.wall)
    fake.check(conn, clock.wall)
    clock.run(LEASE + 1)
    fake.check(conn, clock.wall)
    fake.check(conn, clock.wall + 1)
    assert not fake.launched
    assert fake.woken == ([] if dead else [WORK])
    assert len(events_to(conn, DISP)) == int(dead)
    assert all("candidate" not in text for text in events_to(conn, DISP))


@pytest.mark.parametrize("ack", [False, True])
def test_manual_wait_resumes_after_direct_answer_delivery(conn, ack):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    set_state(conn, tid, "waiting-session", NOW)
    with conn:
        question, = conn.execute("SELECT id FROM message WHERE reply_to=?", (handoff_of(conn, tid),)).fetchone()
        other = mailbox.send(conn, kind="reply", sender=DISP, to_type="session", to_value=WORK,
                             reply_to=handoff_of(conn, tid), body="Other", now=NOW + 1)
        mailbox.mark_delivered(conn, [other], WORK, "hook", NOW + 2)
        answer = mailbox.send(conn, kind="reply", sender=DISP, to_type="session", to_value=WORK,
                              reply_to=question, body="Yes", now=NOW + 3)
    fake.check(conn, NOW + 4)
    assert paused(conn, tid) == (None, NOW)
    with conn:
        mailbox.mark_delivered(conn, [answer], WORK, "hook", NOW + 5)
        if ack:
            mailbox.ack(conn, answer, WORK, NOW + 6)
    fake.check(conn, NOW + 7)
    assert tasks.get(conn, tid).state == "working"
    assert paused(conn, tid) == (LEASE, None)
    clock.run(LEASE + 10)
    fake.check(conn, clock.wall)
    assert fake.woken == [WORK]
    set_state(conn, tid, "waiting-session", clock.wall)
    fake.check(conn, clock.wall + 1)
    assert paused(conn, tid) == (None, clock.wall)


@pytest.mark.parametrize("adapter", ["hook", "cmux-message", "codex-queue"])
def test_manual_wait_ignores_pre_wait_answer_and_queue_until_ack(conn, adapter):
    tid, _ = assigned(conn)
    hid = handoff_of(conn, tid)
    enable(conn)
    fake = FakeAdapter()
    with conn:
        conn.execute("UPDATE agent_session SET agent='codex' WHERE session_id=?", (WORK,))
        old, = conn.execute("SELECT id FROM message WHERE reply_to=?", (hid,)).fetchone()
        current = mailbox.send(conn, kind="reply", sender=WORK, to_type="session", to_value=DISP,
                               reply_to=hid, body="Which branch?", now=NOW - 1)
    set_state(conn, tid, "waiting-session", NOW)
    with conn:
        answer = mailbox.send(conn, kind="reply", sender=DISP, to_type="session", to_value=WORK,
                              reply_to=old if adapter == "hook" else current, body="Answer", now=NOW - 1 if adapter == "hook" else NOW + 1)
        mailbox.mark_delivered(conn, [answer], WORK, adapter, NOW + 2)
    fake.check(conn, NOW + 3)
    assert paused(conn, tid) == (None, NOW)
    with conn:
        mailbox.ack(conn, answer, WORK, NOW + 4)
    if adapter == "hook":
        fake.check(conn, NOW + 5)
        assert paused(conn, tid) == (None, NOW)
        with conn:
            answer = mailbox.send(conn, kind="reply", sender=DISP, to_type="session", to_value=WORK,
                                  reply_to=current, body="main", now=NOW + 6)
            mailbox.mark_delivered(conn, [answer], WORK, "hook", NOW + 7)
    fake.check(conn, NOW + 8)
    assert paused(conn, tid) == (LEASE, None)


def test_manual_wait_without_question_id_resumes_despite_later_progress(conn):
    tid, _ = assigned(conn)
    hid = handoff_of(conn, tid)
    set_state(conn, tid, "waiting-session", NOW)
    with conn:
        question, = conn.execute("SELECT id FROM message WHERE reply_to=?", (hid,)).fetchone()
        mailbox.send(conn, kind="reply", sender=WORK, to_type="session", to_value=DISP,
                     reply_to=hid, body="[progress] Tests ran.", now=NOW + 1)
        answer = mailbox.send(conn, kind="reply", sender=DISP, to_type="session", to_value=WORK,
                              reply_to=question, body="Yes", now=NOW + 2)
        mailbox.mark_delivered(conn, [answer], WORK, "hook", NOW + 3)
    FakeAdapter().check(conn, NOW + 4)
    assert tasks.get(conn, tid).state == "working"
    assert paused(conn, tid) == (LEASE, None)


def test_manual_wait_uses_recorded_question_despite_later_progress(conn):
    tid, _ = assigned(conn)
    hid = handoff_of(conn, tid)
    set_state(conn, tid, "waiting-session", NOW)
    with conn:
        question, = conn.execute("SELECT id FROM message WHERE reply_to=?", (hid,)).fetchone()
        conn.execute("INSERT INTO session_wait(session_id,since,reason,reply_id) VALUES (?,?,'ask-reply',?)",
                     (WORK, NOW, question))
        progress = mailbox.send(conn, kind="reply", sender=WORK, to_type="session", to_value=DISP,
                                reply_to=hid, body="[progress] Tests ran.", now=NOW + 1)
    for target, state in [(progress, "waiting-session"), (question, "working")]:
        with conn:
            answer = mailbox.send(conn, kind="reply", sender=DISP, to_type="session", to_value=WORK,
                                  reply_to=target, body="OK", now=NOW + 2)
            mailbox.mark_delivered(conn, [answer], WORK, "hook", NOW + 3)
        FakeAdapter().check(conn, NOW + 4)
        assert tasks.get(conn, tid).state == state
        assert paused(conn, tid) == (None, NOW)  # The independent session prompt is still open.


def test_native_working_ack_after_long_wait(conn, native_dir):
    import json
    import os
    import subprocess

    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    set_state(conn, tid, "waiting-session", NOW)
    fake.check(conn, NOW)
    clock.sleep(lease_failover.STALE_SEC + 1)
    args = {"id": handoff_of(conn, tid), "session": WORK, "state": "working"}
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "ack", "arguments": args}}
    env = {k: os.environ[k] for k in ("HOME", "STONER_DB", "PATH")}
    env.update(STONER_HOME=env["HOME"] + "/.stoner", STONER_PYTHON="/no-python-for-this-test")
    result = subprocess.run([str(native_dir / "stoner-mcp")], input=json.dumps(rpc) + "\n", env=env,
                            capture_output=True, text=True, check=True, timeout=5)
    assert not json.loads(result.stdout)["result"]["isError"]
    assert paused(conn, tid) == (LEASE, None)
    clock.run(LEASE + 10)
    fake.check(conn, clock.wall)
    fake.check(conn, clock.wall + 1)
    assert fake.woken == [WORK]


def test_dead_waiter_replacement_starts_with_its_own_lease(conn):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    set_state(conn, tid, "waiting-session", NOW)
    fake.check(conn, NOW)
    fake.alive_set.discard(WORK)
    fake.check(conn, NOW + 1)
    assert len(fake.launched) == len(events_to(conn, DISP)) == 1
    assert paused(conn, tid)[0] is not None
    clock.run(2 * LEASE)
    fake.check(conn, clock.wall)
    assert fake.woken == fake.launched


@pytest.mark.parametrize("waiting", [True, False])
@pytest.mark.parametrize("already_reported", [True, False])
def test_old_confirmed_exit_is_reported_once_with_failover_off(conn, waiting, already_reported):
    tid, _ = assigned(conn)
    if waiting:
        set_state(conn, tid, "waiting-session", NOW)
    fake = FakeAdapter(alive=[DISP])
    if already_reported:
        fake.check(conn, NOW)
    for offset in (1, 2):
        assert not any(result == "candidate" for _, _, result in fake.check(conn, NOW + lease_failover.STALE_SEC + offset))
    assert not fake.launched and not fake.woken
    notice, = events_to(conn, DISP)
    assert ("candidate" in notice) == already_reported


def test_two_long_waits_each_get_a_fresh_wake(conn):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    for count in (1, 2):
        set_state(conn, tid, "waiting-session", clock.wall)
        clock.sleep(lease_failover.STALE_SEC + 1)
        fake.check(conn, clock.wall)
        set_state(conn, tid, "working", clock.wall)
        clock.sleep(3 * watchdog.WINDOW)
        watchdog.prune(conn, clock.wall)
        clock.run(LEASE + 1)
        fake.check(conn, clock.wall)
        assert len(fake.woken) == count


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


# ---------------------------------------------------------------- c) follow-up handoffs attach only when asked

def handoff(conn, to=WORK, at=NOW, **kw):
    with conn:
        return mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=to, now=at,
                            body="stop: the user will answer the permission prompt", subject=kw.pop("subject", "stop and wait"),
                            **kw)


def followups(conn, tid):
    return [m for (m,) in conn.execute("SELECT message_id FROM task_followup WHERE task_id = ? ORDER BY created_at", (tid,))]


def test_dispatcher_handoff_to_a_busy_session_is_a_new_task_by_default(conn):
    """Real new work sent to a busy session stays on the board and under failover (review: no guessing)."""
    tid, _ = assigned(conn)
    hid = handoff(conn, subject="another job")
    (new_tid,) = conn.execute("SELECT id FROM task WHERE handoff_id = ?", (hid,)).fetchone()
    assert new_tid != tid and [e[:3] for e in epochs(conn, new_tid)] == [(1, WORK, False)]
    assert followups(conn, tid) == [] and assignment.delivery_line(conn, hid) == f"    task #{new_tid} · epoch 1"


def test_follow_up_joins_the_held_task_without_a_row_or_lease(conn):
    from tests.test_assignment_failover import trust_dispatcher
    tid, _ = assigned(conn)
    trust_dispatcher(conn)
    before = conn.execute("SELECT COUNT(*) FROM task").fetchone()[0]
    hid = handoff(conn, follow_up=tid)
    assert conn.execute("SELECT COUNT(*) FROM task").fetchone()[0] == before
    assert conn.execute("SELECT 1 FROM assignment WHERE handoff_id = ?", (hid,)).fetchone() is None
    assert followups(conn, tid) == [hid]
    note = tasks.get(conn, tid).note
    assert f"#{hid}" in note and "stop and wait" in note
    assert assignment.delivery_line(conn, hid) == "    " + shared.text("mailbox.follow_up_line", id=tid)
    # still one holding: PostToolUse keeps renewing the real task
    clock = Clock(conn)
    clock.run(LEASE // 2)
    old = paused(conn, tid)[0]
    assignment.renew_on_tool_use(conn, WORK)
    assert paused(conn, tid)[0] == assignment.active_clock(conn) + LEASE > old


def test_follow_up_keeps_the_earlier_note_and_every_follow_up(conn):
    from tests.test_assignment_failover import trust_dispatcher
    tid, _ = assigned(conn)
    trust_dispatcher(conn)
    with conn:
        conn.execute("UPDATE task SET note = 'asked' WHERE id = ?", (tid,))
    first = handoff(conn, follow_up=tid, subject="wait")
    second = handoff(conn, follow_up=tid, at=NOW + 5, subject="go on")
    note = tasks.get(conn, tid).note
    assert note.index(f"#{second}") < note.index(f"#{first}") < note.index("asked")
    assert followups(conn, tid) == [first, second]


def test_follow_up_is_never_failed_over_on_its_own(conn):
    from tests.test_assignment_failover import trust_dispatcher
    tid, _ = assigned(conn)
    trust_dispatcher(conn)
    handoff(conn, follow_up=tid)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    set_state(conn, tid, "waiting-user", clock.wall)
    clock.run(LEASE * 4)
    fake.check(conn, clock.wall)
    assert fake.launched == [] and fake.woken == []
    assert conn.execute("SELECT COUNT(*) FROM assignment WHERE ended_at IS NULL").fetchone()[0] == 1


@pytest.mark.parametrize("case", ["other-session", "finished", "missing", "supersedes", "event", "untrusted"])
def test_follow_up_refusals_write_nothing(conn, case):
    from tests.test_assignment_failover import trust_dispatcher
    tid, _ = assigned(conn)
    if case != "untrusted":
        trust_dispatcher(conn)
    with conn:
        store.insert_session(conn, NEW, "claude", "1", "", "/tmp", None, NOW - 10)
    kw = {"follow_up": tid}
    if case == "other-session":
        kw["to"] = NEW
    elif case == "finished":
        with conn:
            mailbox.ack(conn, tasks.get(conn, tid).handoff_id, WORK, NOW, state="completed")
    elif case == "missing":
        kw["follow_up"] = tid + 99
    elif case == "supersedes":
        kw["supersedes"] = [tid]
    count = conn.execute("SELECT COUNT(*) FROM message").fetchone()[0]
    with pytest.raises(ValueError, match="--follow-up"):
        if case == "event":
            with conn:
                mailbox.send(conn, kind="event", sender=DISP, to_type="session", to_value=WORK, now=NOW, body="x",
                             follow_up=tid)
        else:
            handoff(conn, **kw)
    assert conn.execute("SELECT COUNT(*) FROM message").fetchone()[0] == count
    assert followups(conn, tid) == []


def test_dispatcher_handoff_to_an_idle_session_is_a_new_task(conn):
    with conn:
        store.insert_session(conn, NEW, "claude", "1", "", "/tmp", None, NOW - 10)
    hid = handoff(conn, to=NEW)
    (tid,) = conn.execute("SELECT id FROM task WHERE handoff_id = ?", (hid,)).fetchone()
    assert [e[:3] for e in epochs(conn, tid)] == [(1, NEW, False)]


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


def trust_disp(env):
    import os

    from stoner import ingress
    with env.conn:
        ingress.assign(env.conn, "disp", T0 - 900)
        store.revive_session(env.conn, "disp", os.getpid())


def test_approved_launch_is_not_run_when_the_same_ref_joined_a_busy_session_as_a_follow_up(env, launcher):  # noqa: F811
    """The requester sent the same work to agent-1 as a follow-up of the task it holds (c): task_followup names it."""
    trust_disp(env)
    with env.conn:
        first = mailbox.send(env.conn, kind="handoff", sender="disp", to_type="session", to_value="agent-1",
                             body="다른 일", now=T0 - 10)
    (tid,) = env.conn.execute("SELECT id FROM task WHERE handoff_id = ?", (first,)).fetchone()
    launch_card(env, ["#abcd1234"])
    with env.conn:
        mailbox.send(env.conn, kind="handoff", sender="disp", to_type="session", to_value="agent-1",
                     body="이것도", now=T0 + 10, refs=["#abcd1234"], follow_up=tid)
    type_in(env, group(1, code_of(env)), T0 + 30)
    row = only(env)
    assert launcher == [] and row["state"] == "revoked" and f"#{tid}" in row["error"]


def test_approved_launch_runs_when_the_ref_was_handed_off_before_the_request(env, launcher):  # noqa: F811
    """One user message, two jobs: job A went to agent-1 before the card for job B was made (review ③-a)."""
    src = channel_request(env)
    with env.conn:
        mailbox.send(env.conn, kind="handoff", sender="disp", to_type="session", to_value="agent-1",
                     body="A 작업", now=T0 - 10, refs=[f"#{src}"])
    launch_card(env, [f"#{src}"])
    type_in(env, group(1, code_of(env)), T0 + 30)
    assert len(launcher) == 1 and only(env)["state"] == "approved"


def test_approved_launch_runs_when_a_later_handoff_with_the_ref_is_other_work(env, launcher):  # noqa: F811
    """Same ref, after the card, but a different subject than the card's: other work from the same message."""
    src = channel_request(env)
    rid = oprequest.request_launch(env.conn, "disp", str(env.outside), "B 작업", T0, subject="B 작업", refs=[f"#{src}"])
    assert rid
    cycle(env, T0 + 1)
    with env.conn:
        mailbox.send(env.conn, kind="handoff", sender="disp", to_type="session", to_value="agent-1",
                     body="A 작업", subject="A 작업", now=T0 + 10, refs=[f"#{src}"])
    type_in(env, group(1, code_of(env)), T0 + 30)
    assert len(launcher) == 1 and only(env)["state"] == "approved"


def test_approved_launch_ignores_an_unrelated_busy_session(env, launcher):  # noqa: F811
    """agent-1 holds other work; no handoff of the requester after the card cites the ref (review ③-b)."""
    with env.conn:
        mailbox.send(env.conn, kind="handoff", sender="disp", to_type="session", to_value="agent-1",
                     body="다른 일", now=T0 - 10)
        mailbox.send(env.conn, kind="event", sender="disp", to_type="session", to_value="agent-1",
                     body="참고", now=T0 + 10, refs=["#abcd1234"])
    launch_card(env, ["#abcd1234"])
    type_in(env, group(1, code_of(env)), T0 + 30)
    assert len(launcher) == 1 and only(env)["state"] == "approved"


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
