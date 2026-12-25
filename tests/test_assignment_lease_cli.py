"""M1c contract (docs/design/m1.md): active-time leases, task/epoch heartbeats, reassignment and launch intents.

Regression tests pin the M1b behavior that must survive M1c; the tests under "M1c contract" pin M1c itself.
M1a (schema, backfill) and M1b (dual-write, fencing, held replies) are covered by
tests/test_assignment_migration_cli.py and tests/test_assignment_fencing_cli.py and are not repeated here.

Activation decision recorded by these tests (design "M1c activation decision"):
- Heartbeats come from two places: an explicit `stoner task heartbeat <id> --epoch <n>` (CLI, and the MCP `task` tool
  with action "heartbeat"), and the PostToolUse hook (Python and native), which renews only when the session has
  exactly one active assignment. With two or more, only the explicit signal renews.
- The default lease covers a long build with no tool calls: at least one hour of listener-active time. The exact
  default is the implementation's choice from observed idle intervals; setting it to 0 turns lease issuance off,
  which is also the rollback switch ("disable new lease issuance").

Names fixed by these tests for the implementation:
- Setting `assignment_lease_sec`: lease length in listener-active seconds. "0" issues no lease (M1b behavior) and,
  as the rollback switch, also stops expiring leases already issued, so the current owner is never locked out.
- `assignment.tick(conn, now) -> float`: the listener's heartbeat checkpoint; returns the accumulated active seconds.
  It advances by `now - previous sample` only when that gap is positive and at most `failover_sleep_gap_sec` (the
  existing failover sleep classification; when that setting is 0, i.e. failover's sleep check is off, the clock
  uses the setting's default instead of never advancing). The first sample, a sleep-sized gap or a wall clock that
  went backwards resumes from the last checkpoint without advancing. The value is persisted, so a restarted listener
  continues it.
- `assignment.active_clock(conn) -> float`: the last persisted value, without sampling.
- A new assignment row gets `lease_until_active_tick = active_clock + lease`. It is expired once
  `lease_until_active_tick <= active_clock` (the exact boundary is expired), before and after any reassignment.
- An expired session is read-only: ACK and `task set` exit non-zero naming "expired" and "epoch <n>" (the current epoch)
  and the heartbeat that keeps the task; a task-linked reply is held (M1b `held_replies`) and exits non-zero. Nothing revives an
  expired lease by itself: not a PostToolUse hook (Python or native), not a held reply. An explicit heartbeat of the
  newest epoch's owner does, as long as nobody took the task over.
- `assignment.Stale.epoch` is the task's current (latest) epoch, as in M1b.
- `assignment.heartbeat(conn, task_id, epoch, session_id) -> float`: renews the named current, unexpired assignment
  to `active_clock + lease` and returns the new `lease_until_active_tick`; otherwise raises `assignment.Stale`.
  An accepted task-linked operation of the current session (ACK accepted, a reply to the task's handoff) renews too.
  Session activity (last_seen, prompts, a PostToolUse with several assignments) renews nothing.
- `assignment.reassign(conn, task_id, expected_epoch, session_id, now) -> (epoch, handoff_id)`: compare-and-swap on
  the old epoch; raises `assignment.Stale` when `expected_epoch` is no longer the latest. It ends the old row and
  sends the new session a handoff bound to the new epoch that carries the original request, the latest task-linked
  reply and the source message ID. The quoted request is data: the handoff's sender is never `external:*`, so the
  new session does not inherit the channel user's request authority.
- `assignment.intend_launch(conn, task_id, epoch, now) -> (intent_id, created)`: the durable launch intent for
  `(task_id, epoch)`, recorded before spawning. A second call for the same pair returns the same ID with
  `created=False` (reconcile instead of launching twice); a non-current epoch raises `assignment.Stale`.
  `stoner task --json` lists them under `launch_intents` (items `task_id`, `epoch`, `state`; new ones are "pending").
"""
import json
import os
import subprocess
import sys
import threading
import time
from contextlib import closing

import pytest

from stoner import assignment, cli, hook, mailbox, mcp_server, store, tasks

DISP = "d" * 8 + "-0000-0000-0000-000000000001"
WORK = "w" * 8 + "-0000-0000-0000-000000000002"
OTHER = "o" * 8 + "-0000-0000-0000-000000000003"
THIRD = "t" * 8 + "-0000-0000-0000-000000000004"
ALIAS = "a" * 8 + "-0000-0000-0000-000000000005"
NOW = 1_800_000_000.0
LEASE = 600

@pytest.fixture
def conn(monkeypatch):
    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setattr(time, "time", lambda: NOW)
    c = store.connect()
    with c:
        for sid in (DISP, WORK, OTHER, THIRD, ALIAS):
            store.insert_session(c, sid, "claude", "1", "", "/tmp", None, NOW - 1000)
        c.execute("INSERT INTO spawned_session (session_id, spawned_at) VALUES (?, 1.0)", (DISP,))
        store.set_setting(c, "telegram_allowed_users", "U1")
    yield c
    c.close()


def lease(conn, seconds=LEASE) -> None:
    with conn:
        store.set_setting(conn, "assignment_lease_sec", str(seconds))


class Listener:
    """The listener's heartbeat checkpoints, driven by wall-clock samples the test chooses."""

    def __init__(self, conn, start=NOW):
        self.conn, self.wall = conn, start
        assignment.tick(conn, start)

    def run(self, seconds, step=60):
        """Healthy samples `step` apart (well under failover_sleep_gap_sec): the active clock advances `seconds`."""
        while seconds > 0:
            s = min(step, seconds)
            self.wall += s
            seconds -= s
            assignment.tick(self.conn, self.wall)

    def sleep(self, seconds):
        """One sample after a sleep-sized gap: the Mac slept, so no active time passes."""
        self.wall += seconds
        assignment.tick(self.conn, self.wall)


def channel_request(conn, text="fix the release script", now=NOW - 600) -> str:
    """What stoner listen stores: external:telegram → dispatcher handoff plus its inbound record."""
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender="external:telegram", to_type="session", to_value=DISP,
                           body=text, now=now, external_ok=True)
        conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, status, message_id, "
                     "received_at) VALUES ('telegram', ?, 'T1', 'U1', ?, 'routed', ?, ?)", (f"T1:{mid}", text, mid, now))
    return mid


def handoff(conn, source, to=WORK, now=NOW - 500, reassign=False) -> str:
    if reassign:
        from tests.test_assignment_fencing_cli import trust_dispatcher
        trust_dispatcher(conn, DISP)
    with conn:
        return mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=to, body="do it",
                            now=now, subject="release script", refs=[f"#{source}"], reassign=reassign)


def task_of(conn, hid: str) -> tasks.Task:
    (tid,) = conn.execute("SELECT id FROM task WHERE handoff_id = ?", (hid,)).fetchone()
    return tasks.get(conn, tid)


def history(conn, task_id: int):
    return conn.execute("SELECT epoch, session_id, handoff_id, ended_at IS NOT NULL FROM assignment WHERE task_id = ? "
                        "ORDER BY epoch", (task_id,)).fetchall()


def active(conn, task_id: int):
    return [(e, s, h) for e, s, h, ended in history(conn, task_id) if not ended]


def lease_until(conn, task_id: int, epoch: int):
    return conn.execute("SELECT lease_until_active_tick FROM assignment WHERE task_id = ? AND epoch = ?",
                        (task_id, epoch)).fetchone()[0]


def run(monkeypatch, capsys, session: str | None, *argv: str) -> tuple[int, str]:
    """In-process `stoner <argv>` as `session`: (exit code, stdout + stderr)."""
    if session:
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", session)
    else:
        monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setattr(sys, "argv", ["stoner", *argv])
    code = 0
    try:
        cli.main()
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 1
        if e.code and not isinstance(e.code, int):
            print(e.code, file=sys.stderr)
    out = capsys.readouterr()
    return code, out.out + out.err


def mcp(name: str, **args) -> str:
    try:
        return mcp_server.call(name, args)
    except (ValueError, KeyError) as e:
        return str(e.args[0] if e.args else e)


def board(monkeypatch, capsys) -> dict:
    code, out = run(monkeypatch, capsys, None, "task", "--json")
    assert code == 0, out
    return json.loads(out)


def replies_from(conn, sender: str):
    return conn.execute("SELECT id, to_value, reply_to FROM message WHERE kind = 'reply' AND sender = ?",
                        (sender,)).fetchall()


def accepted(conn, monkeypatch, capsys, to=WORK, text="fix the release script", now=NOW - 600) -> tuple[int, str]:
    """A channel request handed to `to`, who accepts it: (task id, handoff id)."""
    hid = handoff(conn, channel_request(conn, text, now=now), to=to, now=now + 100)
    code, out = run(monkeypatch, capsys, to, "ack", hid, "--state", "accepted")
    assert code == 0, out
    return task_of(conn, hid).id, hid


def post_tool_use(session: str) -> None:
    hook.handle("claude", {"session_id": session, "hook_event_name": "PostToolUse", "tool_name": "Bash",
                           "cwd": "/tmp"}, NOW)


def native_mcp(native_dir, tmp_path, *calls: tuple[str, dict]) -> list[str]:
    from tests.test_assignment_fencing_cli import native_mcp as fencing_native_mcp
    return fencing_native_mcp(native_dir, tmp_path, *calls)


# ---------------------------------------------------------------- regressions (M1b behavior M1c keeps)

def test_lease_off_keeps_the_m1b_contract(conn, monkeypatch, capsys):
    """assignment_lease_sec=0 (also the rollback switch): no lease, and active time never stops the owner."""
    lease(conn, 0)
    tid, hid = accepted(conn, monkeypatch, capsys)
    if hasattr(assignment, "tick"):  # the listener's clock, once there is one, must not matter here
        Listener(conn).run(24 * 3600, step=120)
    assert lease_until(conn, tid, 1) is None
    code, out = run(monkeypatch, capsys, WORK, "send", "--reply", hid, "PR opened")
    assert code == 0, out
    assert run(monkeypatch, capsys, WORK, "ack", hid, "--state", "completed")[0] == 0
    assert tasks.get(conn, tid).state == "done"


def test_superseded_session_activity_moves_no_assignment(conn, monkeypatch, capsys):
    tid, hid = accepted(conn, monkeypatch, capsys)
    src = conn.execute("SELECT refs FROM message WHERE id = ?", (hid,)).fetchone()[0]
    hid2 = handoff(conn, json.loads(src)[0].removeprefix("#"), to=OTHER, now=NOW - 300, reassign=True)
    before = history(conn, tid)
    post_tool_use(WORK)  # the old session keeps working (tool calls, prompts) after the re-handoff
    hook.handle("claude", {"session_id": WORK, "hook_event_name": "UserPromptSubmit", "prompt": "go on"}, NOW)
    assert history(conn, tid) == before
    assert active(conn, tid) == [(2, OTHER, hid2)]


def test_task_json_keeps_the_m1a_m1b_keys(conn, monkeypatch, capsys):
    accepted(conn, monkeypatch, capsys)
    data = board(monkeypatch, capsys)
    assert {"assignment_conflicts", "assignment_mismatches", "held_replies"} <= set(data)


def test_dispatcher_rehandoff_still_reassigns_without_a_lease_check(conn, monkeypatch, capsys):
    """The dispatcher's own re-handoff (M1b) stays available; M1c adds reassign() beside it, not instead of it."""
    tid, hid = accepted(conn, monkeypatch, capsys)
    src = json.loads(conn.execute("SELECT refs FROM message WHERE id = ?", (hid,)).fetchone()[0])[0].removeprefix("#")
    hid2 = handoff(conn, src, to=OTHER, now=NOW - 300, reassign=True)
    assert active(conn, tid) == [(2, OTHER, hid2)]
    assert run(monkeypatch, capsys, OTHER, "ack", hid2, "--state", "completed")[0] == 0
    assert tasks.get(conn, tid).state == "done"


# ---------------------------------------------------------------- M1c contract: the active-time clock

def test_new_assignment_gets_a_lease_from_the_active_clock(conn, monkeypatch, capsys):
    lease(conn)
    Listener(conn).run(120)
    tid, _ = accepted(conn, monkeypatch, capsys)
    assert assignment.active_clock(conn) == 120
    assert lease_until(conn, tid, 1) == 120 + LEASE


def test_default_lease_covers_a_long_build_without_tool_calls(conn, monkeypatch, capsys):
    Listener(conn)
    tid, _ = accepted(conn, monkeypatch, capsys)
    issued = lease_until(conn, tid, 1)
    assert issued is not None and issued - assignment.active_clock(conn) >= 3600


def test_clock_advances_only_between_healthy_samples(conn):
    with conn:
        store.set_setting(conn, "failover_sleep_gap_sec", "180")
    assert assignment.tick(conn, NOW) == 0  # first sample: a checkpoint, no elapsed time yet
    assert assignment.tick(conn, NOW + 60) == 60
    assert assignment.tick(conn, NOW + 240) == 240  # 180 s gap: still healthy
    assert assignment.tick(conn, NOW + 4000) == 240  # sleep-sized gap: resume from the checkpoint
    assert assignment.tick(conn, NOW + 4060) == 300
    assert assignment.tick(conn, NOW + 1000) == 300  # wall clock jumped back: never goes backwards
    assert assignment.tick(conn, NOW + 1030) == 330  # and counts again from the new sample
    assert assignment.active_clock(conn) == 330


def test_clock_runs_when_failover_sleep_check_is_off(conn):
    """failover_sleep_gap_sec=0 turns failover's sleep check off; the clock keeps the default gap, not a frozen clock."""
    with conn:
        store.set_setting(conn, "failover_sleep_gap_sec", "0")
    assignment.tick(conn, NOW)
    assert assignment.tick(conn, NOW + 60) == 60
    assert assignment.tick(conn, NOW + 60 + 8 * 3600) == 60  # a night's sleep still does not count


def test_turning_leases_off_unlocks_already_issued_ones(conn, monkeypatch, capsys):
    """Rollback rehearsal: leases issued, one expired, then assignment_lease_sec=0. The current owner keeps writing."""
    lease(conn)
    clock = Listener(conn)
    tid, hid = accepted(conn, monkeypatch, capsys)
    clock.run(LEASE)
    code, out = run(monkeypatch, capsys, WORK, "ack", hid, "--state", "accepted")
    assert code != 0 and "expired" in out, out  # leases are really on before the switch
    lease(conn, 0)
    code, out = run(monkeypatch, capsys, WORK, "send", "--reply", hid, "PR opened")
    assert code == 0, out
    assert run(monkeypatch, capsys, WORK, "ack", hid, "--state", "completed")[0] == 0
    assert tasks.get(conn, tid).state == "done"


def test_clock_survives_a_listener_restart(conn):
    Listener(conn).run(300)
    with closing(store.connect()) as restarted:  # a new listener process
        assert assignment.active_clock(restarted) == 300
        assignment.tick(restarted, NOW + 300 + 3600)  # it was down for an hour: that is not active time
        assert assignment.active_clock(restarted) == 300
        assert assignment.tick(restarted, NOW + 300 + 3660) == 360


def test_waking_from_sleep_expires_no_lease(conn, monkeypatch, capsys):
    """One sleeping host with many live leases: the wake alone expires none of them."""
    lease(conn)
    clock = Listener(conn)
    owned = [accepted(conn, monkeypatch, capsys, to=who, text=f"job {i}", now=NOW - 600 + i)
             for i, who in enumerate((WORK, OTHER, THIRD))]
    clock.run(LEASE - 60)
    clock.sleep(8 * 3600)
    assert assignment.active_clock(conn) == LEASE - 60
    assert [lease_until(conn, tid, 1) for tid, _ in owned] == [LEASE] * 3  # issued, and none renewed by the wake
    for who, (tid, hid) in zip((WORK, OTHER, THIRD), owned):
        code, out = run(monkeypatch, capsys, who, "ack", hid, "--state", "completed")
        assert code == 0, out
        assert tasks.get(conn, tid).state == "done"


# ---------------------------------------------------------------- M1c contract: expiry makes the old session read-only

def test_exact_expiry_makes_the_old_session_read_only(conn, monkeypatch, capsys):
    lease(conn)
    clock = Listener(conn)
    tid, hid = accepted(conn, monkeypatch, capsys)
    clock.run(LEASE)  # lease_until == active clock: expired, and nobody has reassigned yet
    for argv in (("ack", hid, "--state", "accepted"), ("task", "set", str(tid), "--next", "retry")):
        code, out = run(monkeypatch, capsys, WORK, *argv)
        assert code != 0 and "expired" in out and f"stoner task heartbeat {tid} --epoch 1" in out, (argv, out)
    task = tasks.get(conn, tid)
    assert (task.state, task.next_step) == ("working", None)
    assert lease_until(conn, tid, 1) == LEASE  # a refused renewal leaves the lease as it was
    assert [(e, s) for e, s, _ in active(conn, tid)] == [(1, WORK)]  # expired, retained, not yet reassigned
    # The only active assignment of the session, but expired: a tool call must not bring it back (decision 6).
    post_tool_use(WORK)
    assert lease_until(conn, tid, 1) == LEASE
    # #236: finishing is the exception — nobody took the task over, so the owner may still close it
    code, out = run(monkeypatch, capsys, WORK, "ack", hid, "--state", "completed")
    assert code == 0, out
    assert tasks.get(conn, tid).state == "done"
    assert lease_until(conn, tid, 1) == LEASE  # closing renews nothing


def test_owner_keeps_an_expired_task_with_a_heartbeat(conn, monkeypatch, capsys):
    """It was refused although nobody else had the task, so a session that had only rested needed a new handoff."""
    lease(conn)
    clock = Listener(conn)
    tid, hid = accepted(conn, monkeypatch, capsys)
    clock.run(LEASE + 60)
    assert run(monkeypatch, capsys, WORK, "send", "--reply", hid, "PR is up")[0] != 0  # held
    for who, epoch in ((OTHER, "1"), (WORK, "2")):
        code, out = run(monkeypatch, capsys, who, "task", "heartbeat", str(tid), "--epoch", epoch)
        assert code != 0 and "epoch 1" in out, out
    assert lease_until(conn, tid, 1) == LEASE
    code, out = run(monkeypatch, capsys, WORK, "task", "heartbeat", str(tid), "--epoch", "1")
    assert code == 0, out
    assert lease_until(conn, tid, 1) == assignment.active_clock(conn) + LEASE
    assert board(monkeypatch, capsys)["expired_assignments"] == []
    code, out = run(monkeypatch, capsys, WORK, "send", "--reply", hid, "PR is up")  # the same text now arrives
    assert code == 0 and [r[0] for r in replies_from(conn, WORK)], out


def test_heartbeat_does_not_reopen_a_finished_or_reassigned_task(conn, monkeypatch, capsys):
    lease(conn)
    clock = Listener(conn)
    done, hid = accepted(conn, monkeypatch, capsys)
    moved, _ = accepted(conn, monkeypatch, capsys, text="job 2")
    clock.run(LEASE)
    assert run(monkeypatch, capsys, WORK, "ack", hid, "--state", "completed")[0] == 0
    assignment.reassign(conn, moved, 1, OTHER, NOW)
    for tid in (done, moved):
        assert run(monkeypatch, capsys, WORK, "task", "heartbeat", str(tid), "--epoch", "1")[0] != 0
    assert active(conn, done) == [] and [(e, s) for e, s, _ in active(conn, moved)] == [(2, OTHER)]


def test_expired_assignment_shows_on_the_board_until_handed_off_again(conn, monkeypatch, capsys):
    """Nothing reassigns an expired assignment yet (failover is not wired), so the dispatcher must see it on the
    board and the worker is told to ask for a new handoff instead of waiting for one."""
    lease(conn)
    clock = Listener(conn)
    tid, hid = accepted(conn, monkeypatch, capsys)
    assert board(monkeypatch, capsys)["expired_assignments"] == []
    clock.run(LEASE)
    code, out = run(monkeypatch, capsys, WORK, "ack", hid, "--state", "accepted")
    assert code != 0 and "role:dispatcher" in out and "reassigns the task" not in out, out
    expired = board(monkeypatch, capsys)["expired_assignments"]
    assert [(e["task_id"], e["epoch"], e["session_id"], e["lease_until_active_tick"], e["active_clock"])
            for e in expired] == [(tid, 1, WORK, LEASE, LEASE)]
    code, out = run(monkeypatch, capsys, None, "task")
    assert code == 0 and "lease expired" in out and f"#{tid} epoch 1 ({WORK[:8]})" in out, out
    src = json.loads(conn.execute("SELECT refs FROM message WHERE id = ?", (hid,)).fetchone()[0])[0].removeprefix("#")
    handoff(conn, src, to=OTHER, now=NOW - 300)  # the dispatcher hands it off again
    assert board(monkeypatch, capsys)["expired_assignments"] == []
    code, out = run(monkeypatch, capsys, None, "task")
    assert code == 0 and "lease expired" not in out, out


def test_long_job_completion_after_expiry_is_held_once(conn, monkeypatch, capsys):
    """A long-running job outlives its lease without a heartbeat: its completion lands in the holding inbox."""
    lease(conn)
    clock = Listener(conn)
    tid, hid = accepted(conn, monkeypatch, capsys)
    clock.run(LEASE + 300)
    for _ in range(2):  # a retried late reply keeps one held copy
        code, out = run(monkeypatch, capsys, WORK, "send", "--reply", hid, "build finished: PR #12")
        assert code != 0 and "epoch 1" in out, out
    assert replies_from(conn, WORK) == []
    held = board(monkeypatch, capsys)["held_replies"]
    assert [(h["task_id"], h["epoch"], h["reply_to"], h["session_id"], h["body"]) for h in held] == [
        (tid, 1, hid, WORK, "build finished: PR #12")]
    task = tasks.get(conn, tid)
    assert (task.state, task.note) == ("working", None)
    assert lease_until(conn, tid, 1) == LEASE  # a held reply renews nothing
    # #236: the completion ACK itself lands (nobody took the task over); the held reply stays for review
    code, out = run(monkeypatch, capsys, WORK, "ack", hid, "--state", "completed")
    assert code == 0, out
    assert tasks.get(conn, tid).state == "done"


def test_expired_reply_via_python_mcp_is_held_once(conn, monkeypatch, capsys):
    lease(conn)
    clock = Listener(conn)
    tid, hid = accepted(conn, monkeypatch, capsys)
    clock.run(LEASE)
    for _ in range(2):
        out = mcp("send", to=f"session:{DISP}", reply_to=hid, body="late result", session=WORK)
        assert "epoch 1" in out, out
    out = mcp("ack", id=hid, session=WORK, state="accepted")
    assert "expired" in out, out
    assert replies_from(conn, WORK) == []
    held = board(monkeypatch, capsys)["held_replies"]
    assert [(h["task_id"], h["epoch"], h["reply_to"], h["session_id"]) for h in held] == [(tid, 1, hid, WORK)]


def test_expired_reply_via_native_mcp_is_held_once(conn, monkeypatch, capsys, native_dir, tmp_path):
    lease(conn)
    clock = Listener(conn)
    tid, hid = accepted(conn, monkeypatch, capsys)
    clock.run(LEASE)
    send = ("send", {"to": f"session:{DISP}", "reply_to": hid, "body": "late result", "session": WORK})
    outs = native_mcp(native_dir, tmp_path, send, send)
    assert all("epoch 1" in out for out in outs), outs
    assert replies_from(conn, WORK) == []
    held = board(monkeypatch, capsys)["held_replies"]
    assert [(h["task_id"], h["epoch"], h["reply_to"], h["session_id"]) for h in held] == [(tid, 1, hid, WORK)]


# ---------------------------------------------------------------- M1c contract: renewal

def test_heartbeat_renews_only_the_named_assignment(conn, monkeypatch, capsys):
    """One session with two tasks: a task heartbeat renews only that task's assignment."""
    lease(conn)
    clock = Listener(conn)
    first, _ = accepted(conn, monkeypatch, capsys, text="first job")
    second, hid2 = accepted(conn, monkeypatch, capsys, text="second job", now=NOW - 550)
    clock.run(LEASE - 100)
    code, out = run(monkeypatch, capsys, WORK, "task", "heartbeat", str(first), "--epoch", "1")
    assert code == 0, out
    assert lease_until(conn, first, 1) == LEASE - 100 + LEASE
    assert lease_until(conn, second, 1) == LEASE
    clock.run(100)
    code, out = run(monkeypatch, capsys, WORK, "ack", hid2, "--state", "accepted")
    assert code != 0 and "expired" in out, out
    assert tasks.get(conn, first).state == "working"
    assert run(monkeypatch, capsys, WORK, "task", "set", str(first), "--next", "still going")[0] == 0


def test_heartbeat_via_python_mcp_renews(conn, monkeypatch, capsys):
    lease(conn)
    clock = Listener(conn)
    tid, _ = accepted(conn, monkeypatch, capsys)
    clock.run(200)
    out = mcp("task", action="heartbeat", id=str(tid), epoch=1, session=WORK)
    assert "epoch 1" in out, out
    assert lease_until(conn, tid, 1) == 200 + LEASE


def test_heartbeat_for_a_superseded_epoch_names_the_current_one(conn, monkeypatch, capsys):
    lease(conn)
    clock = Listener(conn)
    tid, hid = accepted(conn, monkeypatch, capsys)
    clock.run(60)
    assignment.reassign(conn, tid, 1, OTHER, NOW)
    code, out = run(monkeypatch, capsys, WORK, "task", "heartbeat", str(tid), "--epoch", "1")
    assert code != 0 and "epoch 2" in out, out
    code, out = run(monkeypatch, capsys, OTHER, "task", "heartbeat", str(tid), "--epoch", "1")  # right session, old epoch
    assert code != 0 and "epoch 2" in out, out
    code, out = run(monkeypatch, capsys, THIRD, "task", "heartbeat", str(tid), "--epoch", "2")  # right epoch, wrong session
    assert code != 0 and "epoch 2" in out, out
    assert lease_until(conn, tid, 2) == 60 + LEASE


def test_resumed_alias_renews_its_assignment(conn, monkeypatch, capsys):
    """The worker's session was resumed under a new ID: the alias holds the same assignment."""
    lease(conn)
    clock = Listener(conn)
    tid, hid = accepted(conn, monkeypatch, capsys)
    with conn:
        conn.execute("UPDATE agent_session SET continued_in = ? WHERE session_id = ?", (ALIAS, WORK))
    clock.run(300)
    code, out = run(monkeypatch, capsys, ALIAS, "task", "heartbeat", str(tid), "--epoch", "1")
    assert code == 0, out
    assert lease_until(conn, tid, 1) == 300 + LEASE


def test_accepted_task_reply_renews_the_lease(conn, monkeypatch, capsys):
    lease(conn)
    clock = Listener(conn)
    tid, hid = accepted(conn, monkeypatch, capsys)
    clock.run(500)
    code, out = run(monkeypatch, capsys, WORK, "send", "--reply", hid, "PR opened")
    assert code == 0, out
    assert lease_until(conn, tid, 1) == 500 + LEASE


def test_post_tool_use_renews_the_only_active_assignment(conn, monkeypatch, capsys):
    lease(conn)
    clock = Listener(conn)
    tid, _ = accepted(conn, monkeypatch, capsys)
    clock.run(400)
    post_tool_use(WORK)
    assert lease_until(conn, tid, 1) == 400 + LEASE


def test_session_activity_without_a_task_signal_renews_nothing(conn, monkeypatch, capsys):
    """Two active assignments: a tool call cannot say which task it served, and prompts or last_seen never renew."""
    lease(conn)
    clock = Listener(conn)
    first, _ = accepted(conn, monkeypatch, capsys, text="first job")
    second, _ = accepted(conn, monkeypatch, capsys, text="second job", now=NOW - 550)
    clock.run(400)
    post_tool_use(WORK)
    hook.handle("claude", {"session_id": WORK, "hook_event_name": "UserPromptSubmit", "prompt": "go on"}, NOW)
    with conn:
        store.touch_session(conn, WORK, NOW + 10)
    assert (lease_until(conn, first, 1), lease_until(conn, second, 1)) == (LEASE, LEASE)
    # The explicit signal still works with several assignments.
    assert run(monkeypatch, capsys, WORK, "task", "heartbeat", str(second), "--epoch", "1")[0] == 0
    assert (lease_until(conn, first, 1), lease_until(conn, second, 1)) == (LEASE, 400 + LEASE)


def test_native_post_tool_use_renews_the_only_active_assignment(conn, monkeypatch, capsys, native_dir, tmp_path):
    from tests.test_native_compare import base_env
    lease(conn)
    clock = Listener(conn)
    tid, _ = accepted(conn, monkeypatch, capsys)
    clock.run(400)
    (tmp_path / "home/.stoner").mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"session_id": WORK, "hook_event_name": "PostToolUse", "tool_name": "Bash",
                          "cwd": str(tmp_path)})
    r = subprocess.run([str(native_dir / "stoner-hook"), "claude"], input=payload, capture_output=True, text=True,
                       env=base_env(tmp_path, STONER_LANG="en", STONER_DB=os.environ["STONER_DB"]), timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert lease_until(conn, tid, 1) == 400 + LEASE
    # Once expired, the native hook must not revive it either (decision 6).
    clock.run(LEASE)
    r = subprocess.run([str(native_dir / "stoner-hook"), "claude"], input=payload, capture_output=True, text=True,
                       env=base_env(tmp_path, STONER_LANG="en", STONER_DB=os.environ["STONER_DB"]), timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert lease_until(conn, tid, 1) == 400 + LEASE


# ---------------------------------------------------------------- M1c contract: reassignment and launch intents

def test_reassignment_is_a_compare_and_swap_on_the_old_epoch(conn, monkeypatch, capsys):
    """Two connections race to replace the same epoch: one wins, the other gets Stale, one row stays active."""
    lease(conn)
    Listener(conn).run(LEASE)
    tid, _ = accepted(conn, monkeypatch, capsys)
    gate = threading.Barrier(2)
    won, stale, errors = [], [], []

    def race(to):
        try:
            with closing(store.connect()) as mine:
                gate.wait()
                won.append((to, assignment.reassign(mine, tid, 1, to, NOW)))
        except assignment.Stale as e:
            stale.append(e.epoch)
        except Exception as e:  # noqa: BLE001 - surfaced below
            errors.append(e)

    threads = [threading.Thread(target=race, args=(to,)) for to in (OTHER, THIRD)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(30)
    assert not errors, errors
    assert len(won) == 1 and stale == [2], (won, stale)
    winner, (epoch, hid) = won[0]
    assert epoch == 2
    assert active(conn, tid) == [(2, winner, hid)]
    assert [e for e, *_ in history(conn, tid)] == [1, 2]


def test_renewal_racing_reassignment_leaves_one_active_assignment(conn, monkeypatch, capsys):
    lease(conn)
    clock = Listener(conn)
    tid, _ = accepted(conn, monkeypatch, capsys)
    clock.run(LEASE - 1)
    gate = threading.Barrier(2)
    errors = []

    def renew():
        try:
            with closing(store.connect()) as mine:
                gate.wait()
                assignment.heartbeat(mine, tid, 1, WORK)
        except assignment.Stale:
            pass  # lost to the reassignment: correct
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    def replace():
        try:
            with closing(store.connect()) as mine:
                gate.wait()
                assignment.reassign(mine, tid, 1, OTHER, NOW)
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=f) for f in (renew, replace)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(30)
    assert not errors, errors
    assert [(e, s) for e, s, _ in active(conn, tid)] == [(2, OTHER)]
    code, out = run(monkeypatch, capsys, WORK, "task", "heartbeat", str(tid), "--epoch", "1")
    assert code != 0 and "epoch 2" in out, out


def test_after_expiry_reassignment_the_winner_completes_and_late_reply_stays_epoch_one(conn, monkeypatch, capsys):
    lease(conn)
    clock = Listener(conn)
    tid, hid = accepted(conn, monkeypatch, capsys)
    clock.run(LEASE)
    epoch, hid2 = assignment.reassign(conn, tid, 1, OTHER, NOW)
    assert epoch == 2
    assert lease_until(conn, tid, 2) == LEASE + LEASE  # the replacement gets a fresh lease from the active clock
    code, out = run(monkeypatch, capsys, WORK, "send", "--reply", hid, "late result")
    assert code != 0 and "epoch 2" in out, out
    held = board(monkeypatch, capsys)["held_replies"]
    assert [(h["epoch"], h["session_id"]) for h in held] == [(1, WORK)]  # never attributed to the replacement
    assert run(monkeypatch, capsys, OTHER, "send", "--reply", hid2, "fixed in #12")[0] == 0
    assert run(monkeypatch, capsys, OTHER, "ack", hid2, "--state", "completed")[0] == 0
    task = tasks.get(conn, tid)
    assert (task.owner, task.state, task.note) == (OTHER, "done", "fixed in #12")


def test_replacement_handoff_carries_request_replies_and_sources(conn, monkeypatch, capsys):
    lease(conn)
    clock = Listener(conn)
    src = channel_request(conn, "fix the release script for arm64")
    hid = handoff(conn, src)
    assert run(monkeypatch, capsys, WORK, "ack", hid, "--state", "accepted")[0] == 0
    assert run(monkeypatch, capsys, WORK, "send", "--reply", hid, "found the bug in build.sh")[0] == 0
    tid = task_of(conn, hid).id
    clock.run(LEASE)
    _, hid2 = assignment.reassign(conn, tid, 1, OTHER, NOW)
    (sender, to_value, body, refs) = conn.execute(
        "SELECT sender, to_value, body, refs FROM message WHERE id = ? AND kind = 'handoff'", (hid2,)).fetchone()
    assert to_value == OTHER
    assert not sender.startswith("external:"), sender  # quoted request is data; no inherited channel authority
    text = body + (refs or "")
    assert "fix the release script for arm64" in text and "found the bug in build.sh" in text, text
    assert src in text, text
    with conn:
        mailbox.mark_delivered(conn, [hid2], OTHER, "test", NOW)
    code, out = run(monkeypatch, capsys, OTHER, "inbox")
    assert code == 0 and f"task #{tid}" in out and "epoch 2" in out, out
    assert "from external:" not in out, out


def test_launch_intent_is_bound_once_per_task_epoch(conn, monkeypatch, capsys):
    """Crash after the intent and before the spawn receipt: the retry finds the intent instead of launching twice."""
    lease(conn)
    Listener(conn).run(LEASE)
    tid, _ = accepted(conn, monkeypatch, capsys)
    epoch, _ = assignment.reassign(conn, tid, 1, OTHER, NOW)
    intent, created = assignment.intend_launch(conn, tid, epoch, NOW)
    assert created
    again, created = assignment.intend_launch(conn, tid, epoch, NOW + 30)
    assert (again, created) == (intent, False)
    with pytest.raises(assignment.Stale):
        assignment.intend_launch(conn, tid, 1, NOW)
    assert [(i["task_id"], i["epoch"], i["state"]) for i in board(monkeypatch, capsys)["launch_intents"]] == [
        (tid, epoch, "pending")]


def test_finishing_ack_after_expiry_still_refused_once_reassigned(conn, monkeypatch, capsys):
    """#236 exception is only for the newest epoch: once the task was handed to another session, the old
    owner's completed/failed ACK stays refused (Stale) and the new owner's assignment is untouched."""
    lease(conn)
    clock = Listener(conn)
    tid, hid = accepted(conn, monkeypatch, capsys)
    clock.run(LEASE)
    src = json.loads(conn.execute("SELECT refs FROM message WHERE id = ?", (hid,)).fetchone()[0])[0].removeprefix("#")
    handoff(conn, src, to=OTHER, now=NOW - 300)
    for state in ("completed", "failed"):
        code, out = run(monkeypatch, capsys, WORK, "ack", hid, "--state", state)
        assert code != 0, out
    assert tasks.get(conn, tid).state != "done"
    assert [(e, s) for e, s, _ in active(conn, tid)][-1][1] == OTHER


def test_failed_ack_after_expiry_lands(conn, monkeypatch, capsys):
    lease(conn)
    clock = Listener(conn)
    tid, hid = accepted(conn, monkeypatch, capsys)
    clock.run(LEASE + 60)
    code, out = run(monkeypatch, capsys, WORK, "ack", hid, "--state", "failed")
    assert code == 0, out
    assert tasks.get(conn, tid).state == "failed"
