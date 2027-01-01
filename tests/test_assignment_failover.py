"""M1c-2 contract (docs/design/m1.md "Lease, resume and reassignment"): failover wired to `reassign`.

The listener's manage loop (ingress.watch) calls `lease_failover.check` once per round. It looks at every active
assignment of a worker task (not the dispatcher's own channel intake) and decides:

- live session, lease not expired → nothing.
- live session, lease expired → resume first: wake the same session once (fixed notice, the adapter's wake path).
  Hook activity after that attempt is a successful resume: the same epoch gets a fresh lease (`assignment.revive`),
  so a resumed session keeps its epoch. No activity for `assignment_resume_sec` after the attempt is a definitive
  failure.
- ended session (no process, or a launch that never reached SessionStart in its window) → definitive failure at once:
  no adapter declares resume@exited (engine_capabilities), so there is nothing to resume with.
- a pending launch intent for the current epoch (crash between intent and spawn receipt) → reconcile only: settle it
  `launched` once the session starts, `failed` once its launch window has passed, and never spawn a second time for
  the same epoch. A failed launch is a definitive failure of that epoch.

On a definitive failure:
- `assignment_failover` off (default), or on but not approved at the terminal → the board shows it as today
  (`expired_assignments`) and the dispatcher gets one "reassignment candidate" event per (task, epoch).
- on and approved → `assignment.reassign` (compare-and-swap on the failed epoch, epoch + 1) to a new session ID,
  `assignment.intend_launch` for the new epoch, then the launch adapter; a spawn error settles the intent `failed`.
  The handoff (sender `stoner`) quotes the original request with its ID, the task's last state and note, the latest
  task-linked reply and the unanswered questions. A concurrent handoff that moved the epoch first wins: nothing
  launches.

Out of scope (follow-up): carrying `--reassign` through the S9 approval card for `--to new` outside the work root.
Tests never spawn or end a real session: the adapter (alive · wake · launch) is a fake.
"""
import json
import sys
import time

import pytest

from stoner import assignment, cli, hook, ingress, install, lease_failover, mailbox, mcp_server, shared, store, tabs, tasks

DISP = "d" * 8 + "-0000-0000-0000-000000000001"
WORK = "w" * 8 + "-0000-0000-0000-000000000002"
NOW = 1_800_000_000.0
LEASE = 600
RESUME = 300


@pytest.fixture
def conn(monkeypatch):
    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setattr(time, "time", lambda: NOW)
    c = store.connect()
    with c:
        for sid in (DISP, WORK):
            store.insert_session(c, sid, "claude", "1", "", "/tmp", None, NOW - 1000)
        c.execute("INSERT INTO spawned_session (session_id, spawned_at) VALUES (?, 1.0)", (DISP,))
        c.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', ?, ?)", (DISP, NOW))
        store.set_setting(c, "telegram_allowed_users", "U1")
        store.set_setting(c, "assignment_lease_sec", str(LEASE))
        store.set_setting(c, "assignment_resume_sec", str(RESUME))
    yield c
    c.close()


class Clock:
    """Listener heartbeat samples; `wall` is what the failover round sees as now."""

    def __init__(self, conn, start=NOW):
        self.conn, self.wall = conn, start
        assignment.tick(conn, start)

    def run(self, seconds, step=60):
        while seconds > 0:
            s = min(step, seconds)
            self.wall += s
            seconds -= s
            assignment.tick(self.conn, self.wall)

    def sleep(self, seconds):
        """The Mac slept: one sample after a sleep-sized gap, no active time."""
        self.wall += seconds
        assignment.tick(self.conn, self.wall)


class FakeAdapter:
    """alive · wake · launch, recorded. Nothing real is spawned, woken or ended."""

    def __init__(self, alive=(WORK, DISP), unknown=()):
        self.alive_set, self.unknown, self.woken, self.launched, self.fail_launch = set(alive), set(unknown), [], [], False
        self.reach, self.cwds = True, []

    def alive(self, sid: str) -> bool | None:
        """True live · False confirmed ended · None liveness not observable."""
        if sid in self.unknown:
            return None
        return sid in self.alive_set

    def wake(self, sid: str) -> bool:
        self.woken.append(sid)
        return self.reach

    def launch(self, conn, sid: str, cwd: str, title: str | None) -> None:
        self.launched.append(sid)
        self.cwds.append(cwd)
        if self.fail_launch:
            raise OSError("spawn failed")
        started, engine = conn.execute("SELECT started_at, engine FROM assignment_launch_attempt WHERE launch_id = ?",
                                       (sid,)).fetchone()
        with conn:
            store.insert_session(conn, sid, engine, None, [], cwd, None, started)
            assert lease_failover.claim_replacement(conn, sid, sid, cwd, engine, started)
        self.alive_set.add(sid)

    def check(self, conn, now):
        return lease_failover.check(conn, now, alive=self.alive, wake=self.wake, launch=self.launch)


def enable(conn) -> None:
    with conn:
        store.set_setting(conn, "assignment_failover", "on")
        store.approve_setting(conn, "assignment_failover")


def seen_alive_when_turned_on(conn, fake, now) -> None:
    """#265: the first round after approval sees WORK alive, so a later end is a failure after it was turned on."""
    gone = WORK not in fake.alive_set
    fake.alive_set.add(WORK)
    fake.check(conn, now)
    if gone:
        fake.alive_set.discard(WORK)


def assigned(conn, text="fix the release script", *, sender_verified=True) -> tuple[int, str]:
    """A channel request the dispatcher handed to WORK, accepted and given progress: (task id, handoff id)."""
    with conn:
        src = mailbox.send(conn, kind="handoff", sender="external:telegram", to_type="session", to_value=DISP,
                           body=text, now=NOW - 600, external_ok=True)
        conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, status, message_id, "
                     "received_at) VALUES ('telegram', ?, 'T1', 'U1', ?, 'routed', ?, ?)", (f"T1:{src}", text, src,
                                                                                           NOW - 600))
        hid = mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=WORK, body="do it",
                           now=NOW - 500, subject="release script", refs=[f"#{src}"], sender_verified=sender_verified)
    (tid,) = conn.execute("SELECT id FROM task WHERE handoff_id = ?", (hid,)).fetchone()
    with conn:
        mailbox.send(conn, kind="reply", sender=WORK, to_type="session", to_value=DISP, reply_to=hid,
                     body="Patched build.sh. Should I also bump the version?", now=NOW - 100)
        conn.execute("UPDATE task SET state = 'working', note = 'tests pass, PR not opened' WHERE id = ?", (tid,))
    return tid, src


def epochs(conn, tid):
    return conn.execute("SELECT epoch, session_id, ended_at IS NOT NULL, reason FROM assignment WHERE task_id = ? "
                        "ORDER BY epoch", (tid,)).fetchall()


def events_to(conn, sid):
    return [b for (b,) in conn.execute("SELECT body FROM message WHERE kind = 'event' AND to_value = ? "
                                       "ORDER BY created_at, rowid", (sid,))]


def intents(conn, tid):
    return conn.execute("SELECT epoch, state FROM launch_intent WHERE task_id = ? ORDER BY epoch", (tid,)).fetchall()


def touch(conn, sid, at):
    with conn:
        conn.execute("UPDATE agent_session SET last_seen_at = ? WHERE session_id = ?", (at, sid))


def run_cli(monkeypatch, capsys, *argv) -> tuple[int, str]:
    monkeypatch.setattr(sys, "argv", ["stoner", *argv])
    code = 0
    try:
        cli.main()
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 1
    out = capsys.readouterr()
    return code, out.out + out.err


# ---------------------------------------------------------------- off by default: show and tell once

def test_off_by_default_only_tells_the_dispatcher_once(conn, monkeypatch, capsys):
    tid, _ = assigned(conn)
    clock, fake = Clock(conn), FakeAdapter()
    clock.run(LEASE + 60)
    assert not lease_failover.enabled(conn)
    fake.check(conn, clock.wall)
    fake.check(conn, clock.wall + 600)
    assert fake.woken == [] and fake.launched == []
    assert [e[:3] for e in epochs(conn, tid)] == [(1, WORK, False)]
    told = [b for b in events_to(conn, DISP) if f"#{tid}" in b]
    assert len(told) == 1 and "epoch 1" in told[0] and "candidate" in told[0]
    code, out = run_cli(monkeypatch, capsys, "task", "--json")
    assert code == 0 and [a["task_id"] for a in json.loads(out)["expired_assignments"]] == [tid]


def test_on_without_terminal_approval_stays_off(conn, monkeypatch, capsys):
    tid, _ = assigned(conn)
    code, out = run_cli(monkeypatch, capsys, "config", "set", "assignment_failover", "on")
    assert code == 0 and "approve" in out  # pytest's stdin is not a terminal: saved, not approved
    assert not lease_failover.enabled(conn)
    clock, fake = Clock(conn), FakeAdapter()
    clock.run(LEASE + 60)
    fake.check(conn, clock.wall)
    assert fake.launched == [] and len(epochs(conn, tid)) == 1


def test_candidate_notice_survives_the_watchdog_prune_window(conn):
    from stoner import watchdog
    tid, _ = assigned(conn)
    clock, fake = Clock(conn), FakeAdapter()
    clock.run(LEASE + 60)
    fake.check(conn, clock.wall)
    for days in (3, 15, 30):  # the assignment stays open and its session keeps showing activity
        later = clock.wall + days * 86400
        touch(conn, WORK, later - 60)
        watchdog.prune(conn, later)
        fake.check(conn, later)
    assert len([b for b in events_to(conn, DISP) if f"#{tid}" in b]) == 1


def test_candidate_record_goes_when_the_assignment_ends(conn):
    tid, _ = assigned(conn)
    clock, fake = Clock(conn), FakeAdapter()
    clock.run(LEASE + 60)
    fake.check(conn, clock.wall)
    with conn:
        conn.execute("UPDATE assignment SET ended_at = ? WHERE task_id = ?", (clock.wall, tid))
    fake.check(conn, clock.wall + 5)
    assert conn.execute("SELECT COUNT(*) FROM watchdog WHERE kind = 'lease-candidate'").fetchone()[0] == 0


def test_off_leaves_a_pending_launch_intent_untouched(conn):
    tid, _ = assigned(conn)
    clock, fake = Clock(conn), FakeAdapter(alive=(DISP,))
    new = "n" * 8 + "-0000-0000-0000-000000000009"
    epoch, _ = assignment.reassign(conn, tid, 1, new, clock.wall)
    assignment.intend_launch(conn, tid, epoch, clock.wall)
    fake.check(conn, clock.wall + lease_failover.LAUNCH_GRACE + 10)
    assert intents(conn, tid) == [(2, "pending")] and fake.launched == []


# ---------------------------------------------------------------- on: resume first

def test_live_unexpired_assignment_is_left_alone(conn):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    clock.run(LEASE - 120)
    fake.check(conn, clock.wall)
    assert fake.woken == [] and fake.launched == [] and len(epochs(conn, tid)) == 1


def test_expired_live_session_is_woken_first_and_a_resume_keeps_the_epoch(conn):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    clock.run(LEASE + 60)
    fake.check(conn, clock.wall)
    assert fake.woken == [WORK] and fake.launched == []
    fake.check(conn, clock.wall + 30)
    assert fake.woken == [WORK]  # one attempt per expiry, not one per round
    touch(conn, WORK, clock.wall + 60)  # the session answered the wake
    fake.check(conn, clock.wall + 90)
    assert [e[:3] for e in epochs(conn, tid)] == [(1, WORK, False)]
    assert assignment.heartbeat(conn, tid, 1, WORK) is not None  # fresh lease on the same epoch
    assert fake.launched == []


def test_revive_is_a_compare_and_swap_on_the_epoch(conn):
    tid, _ = assigned(conn)
    clock = Clock(conn)
    clock.run(LEASE + 60)
    with pytest.raises(assignment.Stale):
        assignment.revive(conn, tid, 2, WORK)
    with pytest.raises(assignment.Stale):
        assignment.revive(conn, tid, 1, DISP)
    until = assignment.revive(conn, tid, 1, WORK)
    assert until == assignment.active_clock(conn) + LEASE


def test_no_answer_within_resume_window_reassigns_under_cas(conn):
    tid, src = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    clock.run(LEASE + 60)
    fake.check(conn, clock.wall)
    clock.run(RESUME - 10)  # the answer window runs in listener-active time
    fake.check(conn, clock.wall)
    assert fake.launched == []
    clock.run(20)
    fake.check(conn, clock.wall)
    assert len(fake.launched) == 1
    new = fake.launched[0]
    rows = epochs(conn, tid)
    assert [r[:3] for r in rows] == [(1, WORK, True), (2, new, False)]
    assert intents(conn, tid) == [(2, "launched")]
    assert tasks.get(conn, tid).owner == new
    with pytest.raises(assignment.Stale):  # the old session is fenced out
        assignment.heartbeat(conn, tid, 1, WORK)
    (sender, body) = conn.execute("SELECT m.sender, m.body FROM message m JOIN task t ON t.handoff_id = m.id "
                                  "WHERE t.id = ?", (tid,)).fetchone()
    assert sender == "stoner"
    assert f"#{src}" in body and "fix the release script" in body
    assert "Should I also bump the version?" in body and "unanswered" in body.lower()
    assert "working" in body and "tests pass, PR not opened" in body
    assert any(f"#{tid}" in b and new[:8] in b for b in events_to(conn, DISP))


def test_ended_session_is_a_definitive_failure_without_a_wake(conn):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter(alive=(DISP,))
    seen_alive_when_turned_on(conn, fake, clock.wall)
    clock.run(60)  # lease still running: the session ended, that alone is definitive
    fake.check(conn, clock.wall)
    assert fake.woken == [] and len(fake.launched) == 1
    assert [r[:3] for r in epochs(conn, tid)] == [(1, WORK, True), (2, fake.launched[0], False)]


@pytest.mark.parametrize("case", ["returns", "stays gone", "closed", "not kept", "cmux"])
def test_herdr_session_gets_time_to_come_back_after_a_server_restart(conn, case):
    """launchd 가 herdr 서버를 다시 켜면 herdr 가 대화를 되살림: 그 전에 재배정하면 두 세션이 같은 일을 두고 겹침."""
    from stoner import install, tabs
    tid, _ = assigned(conn)
    enable(conn)
    if case != "not kept":  # stoner install-herdr 로 등록함
        install.herdr_plist_path().parent.mkdir(parents=True, exist_ok=True)
        install.herdr_plist_path().write_text("")
    with conn:
        conn.execute("UPDATE agent_session SET env_stack = ? WHERE session_id = ?", ("cmux" if case == "cmux" else "cmux>herdr", WORK))
        if case == "closed":
            tabs.record_work(conn, WORK, NOW)
            conn.execute("UPDATE spawned_work SET closed_at = ?", (NOW,))
    clock, fake = Clock(conn), FakeAdapter(alive=(DISP,))
    seen_alive_when_turned_on(conn, fake, clock.wall)
    fake.check(conn, clock.wall)
    if case in ("closed", "not kept", "cmux"):
        assert len(fake.launched) == 1
        return
    fake.check(conn, clock.wall + lease_failover.RESTORE_SEC - 1)
    assert fake.launched == []
    if case == "returns":
        fake.alive_set = {DISP, WORK}
        fake.check(conn, clock.wall + 90)
        fake.alive_set = {DISP}  # 한참 뒤 다시 없어지면 새로 기다림
        later = clock.wall + 90 + lease_failover.GONE_AGAIN_SEC
        fake.check(conn, later)
        assert fake.launched == [] and epochs(conn, tid)[-1][1] == WORK
    else:
        fake.check(conn, clock.wall + lease_failover.RESTORE_SEC)
        assert len(fake.launched) == 1


def kept_herdr(conn):
    """launchd 에 등록된 herdr 안에서 돌다가 방금 없어진 작업 세션."""
    tid, _ = assigned(conn)
    enable(conn)
    install.herdr_plist_path().parent.mkdir(parents=True, exist_ok=True)
    install.herdr_plist_path().write_text("")
    with conn:
        conn.execute("UPDATE agent_session SET env_stack = 'cmux>herdr' WHERE session_id = ?", (WORK,))
    clock, fake = Clock(conn), FakeAdapter(alive=(DISP,))
    seen_alive_when_turned_on(conn, fake, clock.wall)
    fake.check(conn, clock.wall)
    assert fake.launched == []
    return clock, fake


@pytest.mark.parametrize("gap", [120, 300, 590])
def test_second_herdr_crash_gets_its_own_wait(conn, gap):
    """돌아온 뒤 10분 안에 서버가 또 죽으면 지난 기록 때문에 기다리지 않고 재배정했음."""
    clock, fake = kept_herdr(conn)
    start = clock.wall
    clock.run(40)
    fake.alive_set = {DISP, WORK}
    fake.check(conn, clock.wall)
    clock.run(start + gap - clock.wall)
    fake.alive_set = {DISP}
    fake.check(conn, clock.wall)
    clock.run(lease_failover.RESTORE_SEC - 1)
    fake.check(conn, clock.wall)
    assert fake.launched == []
    clock.run(1)
    fake.check(conn, clock.wall)
    assert len(fake.launched) == 1


@pytest.mark.parametrize("slept", [300, 3600])
def test_time_asleep_does_not_count_as_waiting_for_herdr(conn, slept):
    clock, fake = kept_herdr(conn)
    clock.run(20)
    fake.check(conn, clock.wall)
    clock.sleep(slept)
    fake.check(conn, clock.wall)
    clock.run(39)
    fake.check(conn, clock.wall)
    assert fake.launched == []
    clock.run(60)
    fake.check(conn, clock.wall)
    assert len(fake.launched) == 1


def test_finished_wait_is_not_started_again(conn):
    """재배정이 꺼져 있으면 끝난 세션이 그대로 남음: 10분마다 다시 60초씩 기다리지 않음."""
    clock, fake = kept_herdr(conn)
    with conn:
        store.set_setting(conn, lease_failover.SETTING, "off")
    clock.run(60)
    fake.check(conn, clock.wall)
    clock.run(lease_failover.GONE_AGAIN_SEC + 60)
    assert "herdr-restore" not in [r[2] for r in fake.check(conn, clock.wall)]


def test_dispatcher_intake_tasks_are_not_failed_over(conn):
    with conn:
        mailbox.send(conn, kind="handoff", sender="external:telegram", to_type="session", to_value=DISP,
                     body="status?", now=NOW - 600, external_ok=True)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter(alive=())
    clock.run(LEASE + 60)
    fake.check(conn, clock.wall + RESUME + 10)
    assert fake.woken == [] and fake.launched == []


# ---------------------------------------------------------------- launch intents

def test_failed_spawn_backs_off_without_moving_the_owner(conn):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter(alive=(DISP,))
    seen_alive_when_turned_on(conn, fake, clock.wall)
    fake.fail_launch = True
    fake.check(conn, clock.wall)
    assert intents(conn, tid) == [] and tasks.get(conn, tid).owner == WORK
    fake.check(conn, clock.wall + 5)  # backoff: a failing spawn is not retried every round
    assert len(fake.launched) == 1
    retry = clock.wall + lease_failover.RETRY_SEC + 1
    fake.check(conn, retry)
    assert intents(conn, tid) == [] and tasks.get(conn, tid).owner == WORK
    assert len(fake.launched) == len(set(fake.launched)) == 2
    fake.fail_launch = False
    fake.check(conn, retry + lease_failover.RETRY_SEC + 1)
    assert len(fake.launched) == 2  # second failure doubles the backoff
    fake.check(conn, retry + 2 * lease_failover.RETRY_SEC + 1)
    assert intents(conn, tid) == [(2, "launched")]
    assert tasks.get(conn, tid).owner == fake.launched[-1]


def test_uncertain_launch_is_reconciled_not_relaunched(conn):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter(alive=(DISP,))
    # a round that crashed after the intent and before the spawn receipt
    new = "n" * 8 + "-0000-0000-0000-000000000009"
    epoch, _ = assignment.reassign(conn, tid, 1, new, clock.wall)
    assignment.intend_launch(conn, tid, epoch, clock.wall)
    fake.check(conn, clock.wall + 10)
    assert fake.launched == [] and intents(conn, tid) == [(2, "pending")]
    with conn:  # the launch did happen: the session starts
        store.insert_session(conn, new, "claude", "1", "", "/tmp", None, clock.wall + 20)
    fake.alive_set.add(new)
    fake.check(conn, clock.wall + 30)
    assert fake.launched == [] and intents(conn, tid) == [(2, "launched")]
    assert [r[:3] for r in epochs(conn, tid)][-1] == (2, new, False)


def test_uncertain_launch_past_its_window_fails_then_reassigns(conn):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter(alive=(DISP,))
    new = "n" * 8 + "-0000-0000-0000-000000000009"
    epoch, _ = assignment.reassign(conn, tid, 1, new, clock.wall)
    assignment.intend_launch(conn, tid, epoch, clock.wall)
    late = clock.wall + lease_failover.LAUNCH_GRACE + 10
    fake.check(conn, late)
    assert intents(conn, tid)[0] == (2, "failed")
    fake.check(conn, late + lease_failover.RETRY_SEC + 1)
    assert intents(conn, tid)[-1] == (3, "launched") and len(fake.launched) == 1


def test_concurrent_handoff_wins_the_cas_and_nothing_launches(conn):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter(alive=(DISP,))
    other = "o" * 8 + "-0000-0000-0000-000000000003"
    assignment.reassign(conn, tid, 1, other, clock.wall)  # the dispatcher moved it first
    assert lease_failover.replace(conn, tid, 1, clock.wall, launch=fake.launch, reason="ended") is None
    assert fake.launched == []


@pytest.mark.parametrize("explicit_launch, verified", [(False, True), (True, True), (False, False), (False, None)])
def test_ended_codex_assignment_relaunches_codex_with_latest_handoff(conn, monkeypatch, capsys, explicit_launch, verified):
    enable(conn)
    tid, src = assigned(conn, sender_verified=verified)
    brief = "/work/latest-brief.md"
    with conn:
        conn.execute("UPDATE agent_session SET agent = 'codex', ended_at = ? WHERE session_id = ?", (NOW + 1, WORK))
        hid = conn.execute("SELECT handoff_id FROM task WHERE id = ?", (tid,)).fetchone()[0]
        conn.execute("UPDATE message SET body = ? WHERE id = ?", (f"Read {brief} and run the tests.", hid))
        if explicit_launch:
            conn.execute("DELETE FROM agent_session WHERE session_id = ?", (WORK,))
            tabs.record_work(conn, WORK, NOW - store.CODEX_LAUNCH_TTL, launch_expires_at=NOW + 1)
            conn.execute("UPDATE message SET state_ack_at = ? WHERE id = ?", (NOW + 0.5, hid))
    launches = []
    monkeypatch.setattr(ingress, "work_template", lambda _conn: ingress.WORK_TEMPLATES["cmux"])
    monkeypatch.setattr(ingress, "spawn", lambda *args, **kwargs: launches.append((args, kwargs)))

    assert lease_failover.check(conn, NOW + 2, alive=lambda sid: False) == [(tid, 1, "launch-pending")]
    [(args, options)] = launches
    _, sid, cwd, prompt = args
    assert options["profile"].engine == "codex"
    assert prompt.startswith(ingress.work_prompt("release script", "codex") + "\n\n")
    expiry = NOW + 2 + store.CODEX_LAUNCH_TTL
    assert conn.execute("SELECT cwd, expires_at FROM codex_launch WHERE launch_id = ?", (sid,)).fetchone() == (cwd, expiry)
    assert conn.execute("SELECT launch_expires_at FROM spawned_work WHERE session_id = ?", (sid,)).fetchone() == (expiry,)
    mark = shared.text("mailbox.dispatcher_assignment")
    assert f"task #{tid}" in prompt
    launch_notice = prompt.removeprefix(ingress.work_prompt("release script", "codex") + "\n\n")
    assert tasks.get(conn, tid).owner == WORK
    monkeypatch.setenv("STONER_LAUNCH_ID", sid)
    native_sid = "actual-codex-thread"
    output = hook.handle("codex", {"session_id": native_sid, "hook_event_name": "SessionStart",
                                  "cwd": cwd, "source": "startup"}, NOW + 3)
    new_handoff, body = conn.execute("SELECT m.id, m.body FROM message m JOIN task t ON m.id = t.handoff_id "
                                     "WHERE t.id = ?", (tid,)).fetchone()
    assert f"original request (#{src})" in body
    assert f"previous handoff (#{hid})" in body
    assert f"> Read {brief} and run the tests." in body
    context = json.loads(output)["hookSpecificOutput"]["additionalContext"]
    assert f"#{new_handoff}" in context and brief in context
    mcp = mcp_server.call("inbox", {"session": native_sid})
    monkeypatch.setattr(sys, "argv", ["stoner", "inbox", "--session", native_sid])
    cli.main()
    cli_text = capsys.readouterr().out
    for text in (context, mcp, cli_text):
        head = next(line for line in text.splitlines() if line.lstrip("- ").startswith(f"#{new_handoff} "))
        assert (" · " + mark in head) is bool(verified)
        start = shared.text("mailbox.handoff_start", ids=f"#{new_handoff}")
        assert (start in text) is bool(verified)
    assert mark in launch_notice and "this turn" in launch_notice
    assert "reference" in launch_notice
    assert tasks.get(conn, tid).owner == native_sid
    assert assignment.heartbeat(conn, tid, 2, native_sid) is not None


@pytest.mark.parametrize("owner", [WORK, "manual-owner"])
def test_ended_owner_of_manually_linked_handoff_gets_reference(conn, owner):
    enable(conn)
    with conn:
        handoff = mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=WORK, body="Context",
                               refs=["context-only"], now=NOW - 50, sender_verified=True)
        assert mailbox.assignment_mark(conn, "handoff", DISP, handoff)
        assert conn.execute("SELECT 1 FROM task WHERE handoff_id = ?", (handoff,)).fetchone() is None
        if owner != WORK:
            store.insert_session(conn, owner, "claude", None, [], "/tmp", None, NOW - 100)
        task_id = tasks.add(conn, "Manually linked task", NOW, owner=owner, handoff_id=handoff)
        conn.execute("UPDATE agent_session SET ended_at = ? WHERE session_id = ?", (NOW + 1, owner))
    fake = FakeAdapter(alive=(DISP,))
    fake.check(conn, NOW + 2)
    epoch, target, replacement, *_ = assignment.latest(conn, task_id)
    assert epoch == 2 and target in fake.launched
    assert mailbox.assignment_mark(conn, "handoff", "stoner", replacement) is None


@pytest.mark.parametrize("later_peer_handoff", [False, True])
def test_repeated_automatic_reassignment_follows_latest_real_handoff(conn, later_peer_handoff):
    tid, _ = assigned(conn)
    _, first = assignment.reassign(conn, tid, 1, NEW, NOW + 1)
    assert mailbox.assignment_mark(conn, "handoff", "stoner", first)
    epoch, target = 2, WORK
    if later_peer_handoff:
        with conn:
            peer = mailbox.send(conn, kind="handoff", sender=WORK, to_type="session", to_value=NEW,
                                body="Reference", now=NOW + 2)
            conn.execute("UPDATE task SET handoff_id = ? WHERE id = ?", (peer, tid))
            assignment.sync(conn, tid, NOW + 2, handoff_id=peer)
        epoch = 3
    _, latest = assignment.reassign(conn, tid, epoch, target, NOW + 3)
    assert bool(mailbox.assignment_mark(conn, "handoff", "stoner", latest)) is not later_peer_handoff


def test_other_stoner_handoff_linked_to_assignment_stays_reference(conn):
    tid, _ = assigned(conn)
    with conn:
        unrelated = mailbox.send(conn, kind="handoff", sender="stoner", to_type="session", to_value=NEW,
                                 body="[stoner reassignment] dispatcher assignment", now=NOW + 1)
        conn.execute("UPDATE task SET handoff_id = ?, owner = ? WHERE id = ?", (unrelated, NEW, tid))
        assignment.sync(conn, tid, NOW + 1, handoff_id=unrelated)
    assert assignment.latest(conn, tid)[:3] == (2, NEW, unrelated)
    assert mailbox.assignment_mark(conn, "handoff", "stoner", unrelated) is None


def test_missing_codex_only_notifies_dispatcher_and_leaves_assignment(conn, monkeypatch):
    enable(conn)
    tid, _ = assigned(conn)
    with conn:
        conn.execute("UPDATE agent_session SET agent = 'codex', ended_at = ? WHERE session_id = ?", (NOW + 1, WORK))
    monkeypatch.setattr(ingress, "work_template", lambda _conn: ingress.WORK_TEMPLATES["cmux"])
    monkeypatch.setattr(ingress.shutil, "which", lambda engine: None if engine == "codex" else "/bin/claude")
    launches = []
    monkeypatch.setattr(ingress, "spawn", lambda *args, **kwargs: launches.append((args, kwargs)))

    assert lease_failover.check(conn, NOW + 2, alive=lambda sid: False) == [(tid, 1, "candidate")]
    assert lease_failover.check(conn, NOW + 3, alive=lambda sid: False) == []
    assert launches == [] and intents(conn, tid) == []
    assert [r[:3] for r in epochs(conn, tid)] == [(1, WORK, False)]
    [notice] = [body for body in events_to(conn, DISP) if f"#{tid}" in body]
    assert "codex" in notice and "candidate" in notice


def test_guarded_reply_from_previous_epoch_blocks_codex_reassignment(conn):
    enable(conn)
    tid, _ = assigned(conn)
    with conn:
        conn.execute("UPDATE agent_session SET agent = 'codex', ended_at = ? WHERE session_id = ?", (NOW + 1, WORK))
        conn.execute("INSERT INTO message_guard SELECT id, 'relay-peer' FROM message WHERE kind = 'reply'")
    assert lease_failover.check(conn, NOW + 2, alive=lambda sid: False) == [(tid, 1, "candidate")]
    assert [r[:3] for r in epochs(conn, tid)] == [(1, WORK, False)]
    assert intents(conn, tid) == []
    [notice] = [body for body in events_to(conn, DISP) if f"#{tid}" in body]
    assert "guarded requests" in notice


def test_codex_retry_reuses_engine_and_handoff_after_spawn_error(conn, monkeypatch):
    enable(conn)
    tid, _ = assigned(conn)
    with conn:
        conn.execute("UPDATE agent_session SET agent = 'codex', ended_at = ? WHERE session_id = ?", (NOW + 1, WORK))
    monkeypatch.setattr(ingress, "work_template", lambda _conn: ingress.WORK_TEMPLATES["cmux"])
    launches = []

    def spawn(_template, sid, _cwd, _prompt, *, profile, **_options):
        launches.append((sid, profile.engine))
        if len(launches) == 1:
            raise OSError("launcher failed before starting the worker")

    monkeypatch.setattr(ingress, "spawn", spawn)
    assert lease_failover.check(conn, NOW + 2, alive=lambda sid: False) == [(tid, 1, "launch-failed")]
    first_sid = launches[0][0]
    assert conn.execute("SELECT 1 FROM codex_launch WHERE launch_id = ?", (first_sid,)).fetchone() is None
    retry_at = NOW + 3 + lease_failover.RETRY_SEC
    assert lease_failover.check(conn, retry_at) == [(tid, 1, "launch-pending")]
    assert [engine for _, engine in launches] == ["codex", "codex"]
    assert intents(conn, tid) == []
    sid = launches[-1][0]
    monkeypatch.setenv("STONER_LAUNCH_ID", sid)
    cwd = conn.execute("SELECT cwd FROM codex_launch WHERE launch_id = ?", (sid,)).fetchone()[0]
    hook.handle("codex", {"session_id": NEW, "hook_event_name": "SessionStart", "cwd": cwd}, retry_at + 1)
    assert intents(conn, tid) == [(2, "launched")]
    body = conn.execute("SELECT m.body FROM message m JOIN task t ON m.id = t.handoff_id WHERE t.id = ?",
                        (tid,)).fetchone()[0]
    assert body.count("> do it") == 1


def test_failover_recovers_codex_after_an_older_automatic_replacement_used_claude(conn, monkeypatch):
    enable(conn)
    tid, _ = assigned(conn)
    with conn:
        conn.execute("UPDATE agent_session SET agent = 'codex' WHERE session_id = ?", (WORK,))
        tabs.record_work(conn, WORK, NOW - 500, launch_expires_at=NOW - 500 + store.CODEX_LAUNCH_TTL)
        store.insert_session(conn, NEW, "claude", "1", "", "/tmp", None, NOW + 1)
    assignment.reassign(conn, tid, 1, NEW, NOW + 1)
    launched = []
    monkeypatch.setattr(ingress, "work_template", lambda _conn: ingress.WORK_TEMPLATES["cmux"])
    monkeypatch.setattr(ingress, "spawn", lambda *args, **kwargs: launched.append(kwargs["profile"].engine))

    assert lease_failover.check(conn, NOW + 2, alive=lambda sid: False) == [(tid, 2, "launch-pending")]
    assert launched == ["codex"]


def test_legacy_launch_without_engine_evidence_only_notifies(conn, monkeypatch):
    enable(conn)
    tid, _ = assigned(conn)
    with conn:
        conn.execute("DELETE FROM agent_session WHERE session_id = ?", (WORK,))
        tabs.record_work(conn, WORK, NOW - store.CODEX_LAUNCH_TTL)
        conn.execute("UPDATE message SET state_ack_at = ? WHERE id = ?", (NOW + 1, handoff_of(conn, tid)))
    monkeypatch.setattr(ingress, "work_template", lambda _conn: ingress.WORK_TEMPLATES["cmux"])
    launches = []
    monkeypatch.setattr(ingress, "spawn", lambda *args, **kw: launches.append(args))

    assert lease_failover.check(conn, NOW + 2) == [(tid, 1, "candidate")]
    assert launches == []
    assert tasks.get(conn, tid).owner == WORK


@pytest.mark.parametrize("state", ["reserved", "registered", "reservation-purged"])
def test_codex_replacement_keeps_the_checkout(conn, monkeypatch, tmp_path, state):
    root = tmp_path / "root"
    checkout = root / "checkout"
    checkout.mkdir(parents=True)
    monkeypatch.setenv("STONER_ROOT", str(root))
    enable(conn)
    tid, _ = assigned(conn)
    created = NOW - store.CODEX_LAUNCH_TTL + 1
    with conn:
        conn.execute("DELETE FROM agent_session WHERE session_id = ?", (WORK,))
        store.reserve_codex_launch(conn, WORK, str(checkout), created)
        tabs.record_work(conn, WORK, created, launch_expires_at=NOW + 1)
        conn.execute("UPDATE message SET state_ack_at = ? WHERE id = ?", (NOW + 1, handoff_of(conn, tid)))
        if state == "registered":
            store.insert_session(conn, NEW, "codex", None, [], str(checkout), None, NOW)
            assert store.claim_codex_launch(conn, WORK, NEW, str(checkout), NOW)
        elif state == "reservation-purged":
            tabs.record_work(conn, WORK, created, launch_expires_at=NOW + 1, engine="codex", cwd=str(checkout))
            store.reserve_codex_launch(conn, NEW, str(root), NOW + 2)
    monkeypatch.setattr(ingress, "work_template", lambda _conn: ingress.WORK_TEMPLATES["cmux"])
    launches = []
    monkeypatch.setattr(ingress, "spawn", lambda template, sid, cwd, *args, **kw: launches.append(cwd))

    lease_failover.check(conn, NOW + 2, alive=lambda sid: False)
    assert launches == [str(checkout)]


@pytest.mark.parametrize("changed", ["manual-handoff", "owner-activity", "approval"])
def test_pending_codex_replacement_cannot_override_changes_before_startup(conn, monkeypatch, changed):
    enable(conn)
    tid, _ = assigned(conn)
    with conn:
        conn.execute("UPDATE agent_session SET agent = 'codex', ended_at = ? WHERE session_id = ?", (NOW + 1, WORK))
    monkeypatch.setattr(ingress, "work_template", lambda _conn: ingress.WORK_TEMPLATES["cmux"])
    monkeypatch.setattr(ingress, "spawn", lambda *args, **kwargs: None)
    lease_failover.check(conn, NOW + 2, alive=lambda sid: False)
    sid, cwd = conn.execute("SELECT launch_id, cwd FROM codex_launch").fetchone()
    orig = handoff_of(conn, tid)
    if changed == "manual-handoff":
        _, orig = assignment.reassign(conn, tid, 1, NEW, NOW + 3)
    elif changed == "owner-activity":
        touch(conn, WORK, NOW + 3)
    else:
        with conn:
            store.set_setting(conn, "assignment_failover", "off")
    monkeypatch.setenv("STONER_LAUNCH_ID", sid)
    hook.handle("codex", {"session_id": "late-codex", "hook_event_name": "SessionStart", "cwd": cwd}, NOW + 4)
    assert handoff_of(conn, tid) == orig
    assert tasks.get(conn, tid).owner == (NEW if changed == "manual-handoff" else WORK)
    assert conn.execute("SELECT 1 FROM message WHERE to_value = 'late-codex' AND kind = 'handoff'").fetchone() is None
    assert conn.execute("SELECT expires_at FROM codex_launch WHERE launch_id = ?", (sid,)).fetchone()[0] < NOW + 4
    assert not store.session_exists(conn, sid)  # the rejected reservation was not claimed
    assert conn.execute("SELECT launch_id, retry_at FROM assignment_launch_attempt WHERE task_id = ?", (tid,)).fetchone() == (
        None, NOW + 4 + lease_failover.RETRY_SEC)


def test_codex_registration_accepts_late_session_end_from_previous_owner(conn, monkeypatch):
    enable(conn)
    tid, _ = assigned(conn)
    with conn:
        conn.execute("UPDATE agent_session SET agent = 'codex', last_seen_at = ? WHERE session_id = ?", (NOW + 1, WORK))
    monkeypatch.setattr(ingress, "work_template", lambda _conn: ingress.WORK_TEMPLATES["cmux"])
    monkeypatch.setattr(ingress, "spawn", lambda *args, **kwargs: None)
    assert lease_failover.check(conn, NOW + 2, alive=lambda sid: False) == [(tid, 1, "launch-pending")]
    sid, cwd = conn.execute("SELECT launch_id, cwd FROM codex_launch").fetchone()
    hook.handle("codex", {"session_id": WORK, "hook_event_name": "SessionEnd", "cwd": cwd}, NOW + 3)
    monkeypatch.setenv("STONER_LAUNCH_ID", sid)
    output = hook.handle("codex", {"session_id": NEW, "hook_event_name": "SessionStart", "cwd": cwd}, NOW + 4)

    assert tasks.get(conn, tid).owner == NEW
    assert assignment.latest(conn, tid)[:2] == (2, NEW)
    assert f"#{handoff_of(conn, tid)}" in json.loads(output)["hookSpecificOutput"]["additionalContext"]


def test_codex_registration_from_wrong_checkout_keeps_the_reservation(conn, monkeypatch, tmp_path):
    enable(conn)
    tid, _ = assigned(conn)
    with conn:
        conn.execute("UPDATE agent_session SET agent = 'codex', ended_at = ? WHERE session_id = ?", (NOW + 1, WORK))
    monkeypatch.setattr(ingress, "work_template", lambda _conn: ingress.WORK_TEMPLATES["cmux"])
    monkeypatch.setattr(ingress, "spawn", lambda *args, **kwargs: None)
    lease_failover.check(conn, NOW + 2, alive=lambda sid: False)
    sid, cwd, expiry = conn.execute("SELECT launch_id, cwd, expires_at FROM codex_launch").fetchone()
    monkeypatch.setenv("STONER_LAUNCH_ID", sid)
    wrong = tmp_path / "wrong"
    wrong.mkdir()
    hook.handle("codex", {"session_id": "wrong-worker", "hook_event_name": "SessionStart", "cwd": str(wrong)}, NOW + 3)
    assert tasks.get(conn, tid).owner == WORK
    assert conn.execute("SELECT expires_at FROM codex_launch WHERE launch_id = ?", (sid,)).fetchone() == (expiry,)

    hook.handle("codex", {"session_id": NEW, "hook_event_name": "SessionStart", "cwd": cwd}, NOW + 4)
    assert assignment.latest(conn, tid)[:2] == (2, NEW)


def test_codex_registration_delivers_held_result_from_expired_owner_to_dispatcher(conn, monkeypatch):
    enable(conn)
    tid, _ = assigned(conn)
    hid = handoff_of(conn, tid)
    result = "The release is complete. Build artifact is ready."
    with conn:
        conn.execute("UPDATE agent_session SET agent = 'codex' WHERE session_id = ?", (WORK,))
    monkeypatch.setattr(ingress, "work_template", lambda _conn: ingress.WORK_TEMPLATES["cmux"])
    monkeypatch.setattr(ingress, "spawn", lambda *args, **kwargs: None)
    clock = Clock(conn)
    clock.run(LEASE + 60)
    alive, wake = lambda sid: sid == WORK, lambda sid: True
    assert lease_failover.check(conn, clock.wall, alive=alive, wake=wake) == [(tid, 1, "resume-tried")]
    clock.run(RESUME + 1)
    assert lease_failover.check(conn, clock.wall, alive=alive, wake=wake) == [(tid, 1, "launch-pending")]
    sid, cwd = conn.execute("SELECT launch_id, cwd FROM codex_launch").fetchone()
    with pytest.raises(assignment.Held):
        with conn:
            mailbox.send(conn, kind="reply", sender=WORK, to_type="session", to_value=DISP,
                         reply_to=hid, body=result, now=clock.wall + 1)
    monkeypatch.setenv("STONER_LAUNCH_ID", sid)
    payload = {"session_id": NEW, "hook_event_name": "SessionStart", "cwd": cwd}
    hook.handle("codex", payload, clock.wall + 2)
    hook.handle("codex", payload, clock.wall + 3)

    assert assignment.latest(conn, tid)[:2] == (2, NEW)
    notices = events_to(conn, DISP)
    [notice] = [body for body in notices if result in body]
    assert f"#{tid}" in notice and f"> {result}" in notice
    assert "worker registered" in notices[notices.index(notice) + 1]


@pytest.mark.parametrize("sync_error", [False, True])
def test_failed_replacements_keep_owner_and_stop_after_three_attempts(conn, monkeypatch, sync_error):
    enable(conn)
    tid, _ = assigned(conn)
    with conn:
        conn.execute("UPDATE agent_session SET agent = 'codex', ended_at = ? WHERE session_id = ?", (NOW + 1, WORK))
    monkeypatch.setattr(ingress, "work_template", lambda _conn: ingress.WORK_TEMPLATES["cmux"])
    launches = []

    def spawn(template, sid, cwd, *args, **kw):
        launches.append((sid, kw["profile"].engine))
        if sync_error:
            raise OSError("failed before startup")

    monkeypatch.setattr(ingress, "spawn", spawn)
    for offset in (2, 3700, 7400, 11100, 14800, 18500, 22200, 25900):
        lease_failover.check(conn, NOW + offset, alive=lambda sid: False)
        assert tasks.get(conn, tid).owner == WORK
        assert [r[:3] for r in epochs(conn, tid)] == [(1, WORK, False)]
    assert len(launches) == 3 and {engine for _, engine in launches} == {"codex"}
    assert any("reassignment candidates" in body and "3" in body for body in events_to(conn, DISP))


def test_terminal_tool_that_is_off_does_not_use_up_the_attempts(conn, monkeypatch):
    """꺼진 동안 세 번을 다 써 버려, 도구를 다시 켜도 아무 일도 이어지지 않았음. 이유도 dispatcher 에 안 갔음."""
    enable(conn)
    tid, _ = assigned(conn)
    with conn:
        conn.execute("UPDATE agent_session SET ended_at = ? WHERE session_id = ?", (NOW + 1, WORK))
    monkeypatch.setattr(ingress, "work_template", lambda _conn: ingress.WORK_TEMPLATES["herdr"])
    launches = []
    monkeypatch.setattr(ingress, "spawn", lambda *args, **kw: launches.append(args))
    asked = []

    def off(template):
        asked.append(conn.in_transaction)
        raise OSError("herdr is off")
    monkeypatch.setattr(ingress, "require_launcher", off)
    for offset in (2, 3700, 7400, 11100, 14800):
        lease_failover.check(conn, NOW + offset, alive=lambda sid: False)
    assert launches == [] and conn.execute("SELECT count(*) FROM assignment_launch_attempt").fetchone() == (0,)
    assert asked and not any(asked)                                # 묻는 동안 DB 를 잠그지 않음
    assert any("herdr is off" in body for body in events_to(conn, DISP))
    monkeypatch.setattr(ingress, "require_launcher", lambda template: None)
    lease_failover.check(conn, NOW + 18500, alive=lambda sid: False)
    assert len(launches) == 1


def test_cause_change_notifies_even_after_the_off_candidate(conn, monkeypatch):
    tid, _ = assigned(conn)
    with conn:
        conn.execute("UPDATE agent_session SET agent = 'codex', ended_at = ? WHERE session_id = ?", (NOW + 1, WORK))
    monkeypatch.setattr(lease_failover.shutil, "which", lambda engine: None)
    assert lease_failover.check(conn, NOW + 2, alive=lambda sid: False) == [(tid, 1, "candidate")]
    enable(conn)
    assert lease_failover.check(conn, NOW + 3, alive=lambda sid: False) == [(tid, 1, "candidate")]
    assert lease_failover.check(conn, NOW + 4, alive=lambda sid: False) == []
    assert sum("codex executable was not found" in body for body in events_to(conn, DISP)) == 1


def test_codex_availability_recovers_an_already_reported_assignment_after_the_stale_window(conn, monkeypatch):
    enable(conn)
    tid, _ = assigned(conn)
    with conn:
        conn.execute("UPDATE agent_session SET agent = 'codex', ended_at = ? WHERE session_id = ?", (NOW + 1, WORK))
    monkeypatch.setattr(lease_failover.shutil, "which", lambda engine: None)
    assert lease_failover.check(conn, NOW + 2, alive=lambda sid: False) == [(tid, 1, "candidate")]
    monkeypatch.setattr(lease_failover.shutil, "which", lambda engine: "/bin/codex")
    monkeypatch.setattr(ingress, "work_template", lambda _conn: ingress.WORK_TEMPLATES["cmux"])
    launches = []
    monkeypatch.setattr(ingress, "spawn", lambda *args, **kwargs: launches.append(args))
    later = NOW + lease_failover.STALE_SEC + 1
    assert lease_failover.check(conn, later, alive=lambda sid: False) == [(tid, 1, "launch-pending")]
    assert len(launches) == 1 and tasks.get(conn, tid).owner == WORK


# ---------------------------------------------------------------- review #164: when in doubt, do not reassign

class Snapshot:
    """agents.LiveSessionSnapshot stand-in: `agents` lists the agents whose process list was collected."""

    def __init__(self, pids=None, agents=("claude",), partial=()):
        self.pids, self.agents, self.partial = dict(pids or {}), set(agents), set(partial)


def handoff_of(conn, tid):
    return conn.execute("SELECT handoff_id FROM task WHERE id = ?", (tid,)).fetchone()[0]


def test_unreached_wake_is_never_a_definitive_failure(conn):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    fake.reach = False  # no transport reached the session; the wake event is only queued
    clock.run(LEASE + 60)
    fake.check(conn, clock.wall)
    clock.run(RESUME * 4)
    fake.check(conn, clock.wall)
    assert fake.launched == [] and len(epochs(conn, tid)) == 1
    (event,) = conn.execute("SELECT id FROM message WHERE kind = 'event' AND to_value = ? AND sender = 'stoner'",
                            (WORK,)).fetchone()
    with conn:  # the session picked the wake event up: the answer window starts now
        conn.execute("INSERT INTO delivery (message_id, session_id, delivered_at, adapter, status) "
                     "VALUES (?, ?, ?, 'hook', 'delivered')", (event, WORK, clock.wall))
    fake.check(conn, clock.wall)
    clock.run(RESUME - 10)
    fake.check(conn, clock.wall)
    assert fake.launched == []
    clock.run(20)
    fake.check(conn, clock.wall)
    assert len(fake.launched) == 1


def test_host_sleep_after_the_wake_is_not_counted_as_no_answer(conn):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    clock.run(LEASE + 60)
    fake.check(conn, clock.wall)
    clock.sleep(3600)  # an hour asleep: no listener-active time passed
    fake.check(conn, clock.wall)
    assert fake.launched == [] and len(epochs(conn, tid)) == 1


def test_unobservable_liveness_keeps_the_epoch(conn):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter(unknown=(WORK,))
    clock.run(60)
    fake.check(conn, clock.wall)
    assert fake.launched == [] and len(epochs(conn, tid)) == 1


def test_failed_process_list_and_unknown_pid_is_not_an_ended_session(conn):
    tid, _ = assigned(conn)
    enable(conn)
    clock = Clock(conn)
    clock.run(60)
    launched = []
    # the process list could not be collected (no agents), the session has no pid and no end record
    lease_failover.check(conn, clock.wall, live=Snapshot(agents=()), wake=lambda sid: True,
                         launch=lambda c, sid, cwd, title: launched.append(sid))
    assert launched == [] and len(epochs(conn, tid)) == 1


def test_activity_does_not_revive_every_task_of_a_session_with_several(conn):
    first, _ = assigned(conn, "fix the release script")
    second, _ = assigned(conn, "update the changelog")
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    clock.run(LEASE + 60)
    fake.check(conn, clock.wall)
    touch(conn, WORK, clock.wall + 10)  # session activity alone names neither task
    with pytest.raises(assignment.Held), conn:  # a reply on the first task's handoff names that task
        mailbox.send(conn, kind="reply", sender=WORK, to_type="session", to_value=DISP,
                     reply_to=handoff_of(conn, first), body="still on it", now=clock.wall + 20)
    fake.check(conn, clock.wall + 30)
    assert assignment.heartbeat(conn, first, 1, WORK) is not None
    with pytest.raises(assignment.Expired), conn:
        assignment.fence_task_write(conn, second, WORK)
    clock.run(RESUME + 10)
    fake.check(conn, clock.wall)
    # the second task stays watched; with a live, busy holder it is a candidate, not an automatic relaunch
    assert fake.launched == [] and [e[:3] for e in epochs(conn, second)] == [(1, WORK, False)]
    assert any(f"#{second}" in b for b in events_to(conn, DISP))


def test_relaunch_after_a_failed_spawn_keeps_the_project_folder(conn, monkeypatch, tmp_path):
    root, project = tmp_path / "code", tmp_path / "code" / "proj"
    project.mkdir(parents=True)
    monkeypatch.setenv("STONER_ROOT", str(root))
    tid, _ = assigned(conn)
    with conn:
        conn.execute("UPDATE agent_session SET start_cwd = ? WHERE session_id = ?", (str(project), WORK))
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter(alive=(DISP,))
    seen_alive_when_turned_on(conn, fake, clock.wall)
    fake.fail_launch = True
    fake.check(conn, clock.wall)
    fake.fail_launch = False
    fake.check(conn, clock.wall + lease_failover.RETRY_SEC + 1)
    assert fake.cwds == [str(project.resolve())] * 2


def test_round_queries_do_not_grow_with_healthy_assignments(conn):
    def build(n: int) -> tuple[Snapshot, list[str]]:
        sids = [f"{i:08x}-1111-0000-0000-000000000000" for i in range(n)]
        with conn:
            conn.execute("DELETE FROM assignment")
            for sid in sids:
                store.insert_session(conn, sid, "claude", "1", "", "/tmp", None, NOW - 100)
                mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=sid, body="do it",
                             now=NOW - 50, subject=f"job {sid[:8]}")
        return Snapshot({s: 1000 + i for i, s in enumerate(sids)}), sids

    def selects(snap) -> int:
        seen = []
        conn.set_trace_callback(lambda sql: seen.append(sql) if sql.lstrip().upper().startswith("SELECT") else None)
        try:
            lease_failover.check(conn, NOW, live=snap, wake=lambda sid: True, launch=lambda *a: None)
        finally:
            conn.set_trace_callback(None)
        return len(seen)

    Clock(conn)
    small, _ = build(10)
    assert conn.execute("SELECT COUNT(*) FROM assignment WHERE ended_at IS NULL").fetchone()[0] >= 10
    few = selects(small)
    big, _ = build(100)
    many = selects(big)
    assert many <= few + 5, (few, many)


def test_cleanup_cost_stays_near_linear_in_active_candidates(conn):
    """Watchdog cleanup used to rescan every active assignment per candidate (#164 r2 follow-up: about 600 · 41,600 ·
    364,500 VM steps at 10 · 100 · 300). Each candidate is now one indexed lookup; the query count is unchanged."""
    def steps(n: int) -> tuple[int, int]:
        with conn:
            conn.execute("DELETE FROM assignment")
            conn.execute("DELETE FROM watchdog")
            for i in range(n):
                conn.execute("INSERT INTO assignment (task_id, epoch, session_id, assigned_at) VALUES (?, 1, ?, ?)",
                             (10_000 + i, WORK, NOW))
                for kind in (lease_failover.RESUME_KIND, lease_failover.CANDIDATE_KIND):
                    conn.execute("INSERT INTO watchdog (kind, ref, since) VALUES (?, ?, ?)", (kind, f"{10_000 + i}:1", NOW))
        count, queries = [0], []

        def tick():
            count[0] += 1
            return 0

        conn.set_progress_handler(tick, 1)
        conn.set_trace_callback(queries.append)
        try:
            lease_failover._cleanup(conn)
        finally:
            conn.set_progress_handler(None, 1)
            conn.set_trace_callback(None)
        assert conn.execute("SELECT COUNT(*) FROM watchdog").fetchone()[0] == 2 * n  # all still active: nothing removed
        return count[0], len(queries)

    (s10, q10), (s100, q100), (s300, q300) = steps(10), steps(100), steps(300)
    assert q10 == q100 == q300, (q10, q100, q300)
    assert s300 < 4 * s100 and s100 < 15 * s10, (s10, s100, s300)  # quadratic would be ~9x and ~100x
    assert s300 < 60_000, s300


def test_cleanup_removes_only_rows_of_ended_assignments(conn):
    with conn:
        conn.execute("INSERT INTO assignment (task_id, epoch, session_id, assigned_at) VALUES (1, 1, ?, ?)", (WORK, NOW))
        conn.execute("INSERT INTO assignment (task_id, epoch, session_id, assigned_at, ended_at) VALUES (2, 1, ?, ?, ?)",
                     (WORK, NOW, NOW))
        conn.execute("INSERT INTO assignment (task_id, epoch, session_id, assigned_at) VALUES (2, 2, ?, ?)", (WORK, NOW))
        for ref in ("1:1", "2:1", "2:2", "3:1", "garbage"):
            conn.execute("INSERT INTO watchdog (kind, ref, since) VALUES (?, ?, ?)",
                         (lease_failover.CANDIDATE_KIND, ref, NOW))
        conn.execute("INSERT INTO watchdog (kind, ref, since) VALUES ('other-kind', '9:9', ?)", (NOW,))
    lease_failover._cleanup(conn)
    assert sorted(conn.execute("SELECT kind, ref FROM watchdog").fetchall()) == [
        (lease_failover.CANDIDATE_KIND, "1:1"), (lease_failover.CANDIDATE_KIND, "2:2"), ("other-kind", "9:9")]


# ---------------------------------------------------------------- review #164 round 2

def test_activity_arriving_during_the_round_keeps_the_epoch(conn, monkeypatch):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    clock.run(LEASE + 60)
    fake.check(conn, clock.wall)  # woken, reached
    clock.run(RESUME + 10)        # the answer window has passed
    original = lease_failover._rows

    def rows_then_hook(c, *args):
        out = original(c, *args)
        other = store.connect()
        with other:  # a hook on another connection, right after the round read its rows
            other.execute("UPDATE agent_session SET last_seen_at = ? WHERE session_id = ?", (clock.wall, WORK))
        other.close()
        return out
    monkeypatch.setattr(lease_failover, "_rows", rows_then_hook)
    fake.check(conn, clock.wall)
    assert fake.launched == [] and [e[:3] for e in epochs(conn, tid)] == [(1, WORK, False)]


def test_partial_process_list_with_a_live_pid_keeps_the_owner(conn):
    import os
    tid, _ = assigned(conn)
    enable(conn)
    with conn:  # the worker's recorded pid is alive, but its registry file was skipped (written mid-read)
        conn.execute("UPDATE agent_session SET pid = ? WHERE session_id = ?", (os.getpid(), WORK))
    clock = Clock(conn)
    clock.run(60)
    launched = []
    lease_failover.check(conn, clock.wall, live=Snapshot({DISP: 1}, agents=("claude",)), wake=lambda sid: True,
                         launch=lambda c, sid, cwd, title: launched.append(sid))
    assert launched == [] and len(epochs(conn, tid)) == 1


@pytest.mark.parametrize("process", ["same", "dead", "reused", "zombie"])
def test_claude_end_with_no_registry_requires_process_exit(conn, monkeypatch, process):
    from stoner import proc

    tid, _ = assigned(conn)
    enable(conn)
    clock = Clock(conn)
    clock.run(60)
    pid = 44009
    with conn:
        conn.execute("UPDATE agent_session SET pid = ?, pid_start_id = 'registered', "
                     "ended_at = ?, last_seen_at = ? WHERE session_id = ?",
                     (pid, clock.wall, clock.wall, WORK))
    monkeypatch.setattr(store, "_alive", lambda candidate: candidate == pid and process != "dead")
    monkeypatch.setattr(proc, "zombie", lambda candidate: candidate == pid and process == "zombie")
    monkeypatch.setattr(proc, "start_id", lambda candidate: "reused" if process == "reused" else "registered")
    fake = FakeAdapter()
    lease_failover.check(conn, clock.wall, live=Snapshot(agents=()), wake=lambda sid: True,
                         launch=fake.launch)
    if process == "same":
        assert not fake.launched
        assert tasks.get(conn, tid).owner == WORK
    else:
        assert len(fake.launched) == 1
        assert tasks.get(conn, tid).owner == fake.launched[0]


def test_codex_cmux_notice_read_next_turn_is_not_a_reached_wake(conn, monkeypatch):
    from stoner import ingress
    tid, _ = assigned(conn)
    enable(conn)
    with conn:
        conn.execute("UPDATE agent_session SET agent = 'codex' WHERE session_id = ?", (WORK,))
    monkeypatch.setattr(ingress, "nudge", lambda c, sid, count: "cmux")  # queued for Codex's next turn
    clock, launched = Clock(conn), []
    clock.run(LEASE + 60)

    def round_():
        lease_failover.check(conn, clock.wall, alive=lambda sid: True,
                             launch=lambda c, sid, cwd, title: launched.append(sid))
    round_()
    clock.run(RESUME * 3)
    round_()
    assert launched == [] and len(epochs(conn, tid)) == 1


def test_many_candidates_are_split_and_each_told_exactly_once(conn):
    sids = [f"{i:08x}-2222-0000-0000-000000000000" for i in range(160)]
    with conn:
        for sid in sids:
            store.insert_session(conn, sid, "claude", "1", "", "/tmp", None, NOW - 100)
            mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=sid, body="do it",
                         now=NOW - 50, subject=f"job {sid[:8]}")
    tids = [r[0] for r in conn.execute("SELECT task_id FROM assignment WHERE ended_at IS NULL")]
    assert len(tids) >= 160
    clock, fake = Clock(conn), FakeAdapter(alive=(DISP, *sids))
    clock.run(LEASE + 60)
    fake.check(conn, clock.wall)
    fake.check(conn, clock.wall + 5)
    bodies = events_to(conn, DISP)
    assert all(len(b) <= mailbox.BODY_LIMIT for b in bodies)
    text = "\n".join(bodies)
    for tid in tids:
        assert text.count(f"#{tid} epoch 1 ") == 1, tid


# ---------------------------------------------------------------- review #164 round 3

def test_codex_cmux_message_delivery_does_not_start_the_answer_window(conn, monkeypatch):
    from stoner import ingress
    tid, _ = assigned(conn)
    enable(conn)
    with conn:
        conn.execute("UPDATE agent_session SET agent = 'codex' WHERE session_id = ?", (WORK,))
    monkeypatch.setattr(ingress, "nudge", lambda c, sid, count: "cmux")
    clock, launched = Clock(conn), []
    clock.run(LEASE + 60)

    def round_():
        lease_failover.check(conn, clock.wall, alive=lambda sid: True,
                             launch=lambda c, sid, cwd, title: launched.append(sid))
    round_()
    (event,) = conn.execute("SELECT id FROM message WHERE kind = 'event' AND to_value = ? AND sender = 'stoner'",
                            (WORK,)).fetchone()
    with conn:  # the regular push also sent the event as a cmux message: Codex reads it on its next turn
        conn.execute("INSERT INTO delivery (message_id, session_id, delivered_at, adapter, status) "
                     "VALUES (?, ?, ?, 'cmux-message', 'delivered')", (event, WORK, clock.wall))
    round_()
    clock.run(RESUME * 3)
    round_()
    assert launched == [] and len(epochs(conn, tid)) == 1


def test_partial_claude_list_without_a_recorded_pid_keeps_the_owner(conn):
    tid, _ = assigned(conn)  # WORK has no recorded pid
    enable(conn)
    clock = Clock(conn)
    clock.run(60)
    launched = []
    lease_failover.check(conn, clock.wall, live=Snapshot({DISP: 1}, agents=("claude",), partial=("claude",)),
                         wake=lambda sid: True, launch=lambda c, sid, cwd, title: launched.append(sid))
    assert launched == [] and len(epochs(conn, tid)) == 1


def test_collector_reports_a_skipped_registry_file_as_partial(monkeypatch, tmp_path):
    import os

    from stoner import agents
    sessions = tmp_path / ".claude" / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "1.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": DISP}))
    (sessions / "2.json").write_text('{"pid": 12')  # written mid-read
    monkeypatch.setenv("HOME", str(tmp_path))
    skipped: list = []
    assert agents._claude_live(skipped) == {DISP: os.getpid()} and skipped  # conftest stubs live_sessions
    (sessions / "2.json").unlink()
    skipped = []
    assert agents._claude_live(skipped) == {DISP: os.getpid()} and not skipped
    assert agents.LiveSessions({}, set()).partial == set()  # existing two-argument callers keep working


def _person_at_terminal(monkeypatch):
    import os

    from stoner import userrun
    for key in list(os.environ):
        if key.startswith(("CLAUDECODE", "CLAUDE_CODE_", "CODEX_", "STONER_LAUNCH_ID")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(userrun, "at_terminal", lambda: True)


def _typed(rewrite=None):
    import re

    def answer(prompt=""):
        if rewrite:
            rewrite()
        return re.findall(r"\d{4}", prompt)[-1]
    return answer


def test_terminal_approval_turns_it_on(conn, monkeypatch, capsys):
    import builtins
    _person_at_terminal(monkeypatch)
    monkeypatch.setattr(builtins, "input", _typed())
    code, out = run_cli(monkeypatch, capsys, "config", "set", "assignment_failover", "on")
    assert code == 0 and lease_failover.enabled(conn), out


def test_agent_session_cannot_approve(conn, monkeypatch, capsys):
    import builtins
    _person_at_terminal(monkeypatch)
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(builtins, "input", _typed())
    run_cli(monkeypatch, capsys, "config", "set", "assignment_failover", "on")
    code, _ = run_cli(monkeypatch, capsys, "config", "approve", "assignment_failover")
    assert code != 0 and not lease_failover.enabled(conn)


def test_value_rewritten_while_waiting_for_the_number_is_not_approved(conn, monkeypatch, capsys):
    import builtins

    from stoner import guard_exception
    _person_at_terminal(monkeypatch)

    def rewrite():
        other = store.connect()
        with other:  # another `stoner config set assignment_failover on` while the prompt is open
            store.set_setting(other, "assignment_failover", "on")
            guard_exception.forget(other, "assignment_failover")
        other.close()
    monkeypatch.setattr(builtins, "input", _typed(rewrite))
    run_cli(monkeypatch, capsys, "config", "set", "assignment_failover", "on")
    assert not lease_failover.enabled(conn)


# ---------------------------------------------------------------- wiring

def test_listener_round_runs_the_failover_check(conn, monkeypatch):
    from stoner import ingress
    calls = []
    monkeypatch.setattr(lease_failover, "check", lambda c, now, **kw: calls.append(now) or [])
    ingress.watch(conn, None, NOW, live=None, log=lambda *_: None)
    assert calls == [NOW]


def test_setting_is_listed_with_its_help(conn, monkeypatch, capsys):
    code, out = run_cli(monkeypatch, capsys, "config")
    assert code == 0 and "assignment_failover" in out and "assignment_resume_sec" in out


# ---------------------------------------------------------------- #265: only failures after it was turned on

NEW = "n" * 8 + "-0000-0000-0000-000000000003"


@pytest.mark.parametrize("timing", ["recent", "early_check", "late_check"])
def test_assignment_already_ended_when_turned_on_is_not_reassigned(conn, monkeypatch, capsys, timing):
    """#265 ①: turning failover on must not wake up owner-ended tasks from days before."""
    tid, _ = assigned(conn)
    clock, fake = Clock(conn), FakeAdapter(alive=(DISP,))  # WORK ended before failover was approved
    clock.run(60)
    if timing != "recent":
        with conn:
            conn.execute("UPDATE agent_session SET ended_at=?, last_seen_at=? WHERE session_id=?", (NOW - 50, NOW - 50, WORK))
    enable(conn)
    if timing == "early_check":
        fake.check(conn, clock.wall)
        assert lease_failover.cleanup_assignments(conn)
    if timing != "recent":
        clock.sleep(lease_failover.STALE_SEC + 1)
    fake.check(conn, clock.wall)
    fake.check(conn, clock.wall + RETRY_PAD)
    assert fake.launched == [] and [e[:3] for e in epochs(conn, tid)] == [(1, WORK, False)]
    assert not [b for b in events_to(conn, DISP) if f"#{tid}" in b]  # not a candidate either
    code, out = run_cli(monkeypatch, capsys, "status", "--board")
    assert code == 0 and f"#{tid}" in out and "cleanup" in out.lower()  # shown as needing cleanup
    code, out = run_cli(monkeypatch, capsys, "task", "--json")
    assert [a["task_id"] for a in json.loads(out)["cleanup_assignments"]] == [tid]


def test_assignment_that_ends_after_turning_on_is_reassigned(conn):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    clock.run(60)
    fake.check(conn, clock.wall)  # first round after approval: WORK is alive
    assert fake.launched == []
    fake.alive_set.discard(WORK)
    clock.run(60)
    fake.check(conn, clock.wall)
    assert len(fake.launched) == 1
    assert [r[:3] for r in epochs(conn, tid)] == [(1, WORK, True), (2, fake.launched[0], False)]


def approved_at(conn, at: float) -> None:
    """The approval happened at `at` (the fixture freezes time.time, so tests place it explicitly)."""
    with conn:
        store.set_setting(conn, lease_failover.APPROVED_AT, repr(at))


def test_reapproval_is_a_new_activation(conn):
    """Turning it off and on again (a new approval) starts over: what ended while it was off is old again."""
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    fake.check(conn, clock.wall)
    with conn:
        store.set_setting(conn, "assignment_failover", "off")
    fake.alive_set.discard(WORK)
    clock.run(60)
    fake.check(conn, clock.wall)  # off: candidate notice only
    enable(conn)
    approved_at(conn, clock.wall + 30)
    clock.run(60)
    fake.check(conn, clock.wall)
    assert fake.launched == []


def test_off_path_is_unchanged_by_the_activation_marker(conn):
    tid, _ = assigned(conn)
    clock, fake = Clock(conn), FakeAdapter(alive=(DISP,))
    clock.run(60)
    fake.check(conn, clock.wall)
    told = [b for b in events_to(conn, DISP) if f"#{tid}" in b]
    assert len(told) == 1 and "candidate" in told[0]
    assert conn.execute("SELECT COUNT(*) FROM watchdog WHERE kind IN ('lease-legacy', 'lease-alive')").fetchone()[0] == 0
    assert store.get_setting(conn, lease_failover.APPROVED_AT, "") == ""  # nothing recorded while off


def test_approval_records_when_it_happened_and_a_value_change_forgets_it(conn):
    enable(conn)
    assert float(store.get_setting(conn, lease_failover.APPROVED_AT, "")) == NOW
    from stoner import guard_exception
    with conn:
        guard_exception.forget(conn, lease_failover.SETTING)
    assert store.get_setting(conn, lease_failover.APPROVED_AT, "") == ""


# review 2: new work handed off after the approval that ends before the first round is still failed over
def test_new_work_ending_before_the_first_round_is_reassigned_old_work_is_not(conn):
    old = "o" * 8 + "-0000-0000-0000-000000000004"
    with conn:
        store.insert_session(conn, old, "claude", "1", "", "/tmp", None, NOW - 3000)
        oh = mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=old, body="old job",
                          now=NOW - 2000, subject="old job")
    (old_tid,) = conn.execute("SELECT id FROM task WHERE handoff_id = ?", (oh,)).fetchone()
    enable(conn)
    approved_at(conn, NOW - 700)  # approved, then the dispatcher handed off new work (assigned() at NOW - 500)
    tid, _ = assigned(conn)
    clock, fake = Clock(conn), FakeAdapter(alive=(DISP,))  # both owners gone before the first round
    fake.check(conn, clock.wall)
    assert len(fake.launched) == 1
    assert [r[:3] for r in epochs(conn, tid)] == [(1, WORK, True), (2, fake.launched[0], False)]
    assert [e[:3] for e in epochs(conn, old_tid)] == [(1, old, False)]
    assert [a["task_id"] for a in lease_failover.cleanup_assignments(conn)] == [old_tid]


# review 3: an owner that comes back clears the old mark, and its later end fails over exactly once
def test_resumed_legacy_owner_is_failed_over_when_it_ends_again(conn):
    tid, _ = assigned(conn)
    clock, fake = Clock(conn), FakeAdapter(alive=(DISP,))
    enable(conn)
    fake.check(conn, clock.wall)
    assert fake.launched == [] and lease_failover.cleanup_assignments(conn)
    fake.alive_set.add(WORK)  # the same session is back and accepts its handoff
    clock.run(60)
    fake.check(conn, clock.wall)
    assert lease_failover.cleanup_assignments(conn) == []
    fake.alive_set.discard(WORK)
    clock.run(60)
    fake.check(conn, clock.wall)
    fake.check(conn, clock.wall + RETRY_PAD)
    assert len(fake.launched) == 1


# review 4: a launch that failed under an earlier approval is not retried by a new approval
def test_failed_launch_from_an_earlier_approval_is_not_retried(conn):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter(alive=(DISP,))
    seen_alive_when_turned_on(conn, fake, clock.wall)
    fake.fail_launch = True
    fake.check(conn, clock.wall)
    assert intents(conn, tid) == [] and tasks.get(conn, tid).owner == WORK
    with conn:
        store.set_setting(conn, "assignment_failover", "off")
    later = clock.wall + RETRY_PAD
    enable(conn)
    approved_at(conn, later - 10)
    fake.fail_launch = False
    fake.check(conn, later)
    assert intents(conn, tid) == [] and len(fake.launched) == 1


RETRY_PAD = lease_failover.RETRY_SEC + 60


# ---------------------------------------------------------------- #265 ②: a new handoff that supersedes the old task

def _turned_on_then_ended(conn) -> tuple[int, Clock, FakeAdapter]:
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    fake.check(conn, clock.wall)
    fake.alive_set.discard(WORK)  # the dispatcher closed the stuck worker's tab
    with conn:
        store.insert_session(conn, NEW, "claude", "1", "", "/tmp", None, NOW)
    fake.alive_set.add(NEW)  # the replacement worker is up
    return tid, clock, fake


def trust_dispatcher(conn) -> None:
    """--supersedes, like --reassign, needs the current dispatcher calling from its own process tree."""
    import os

    from stoner import ingress
    with conn:
        ingress.assign(conn, DISP, NOW - 900)
        store.revive_session(conn, DISP, os.getpid())


def test_supersedes_closes_the_old_task_and_failover_leaves_it(conn):
    tid, clock, fake = _turned_on_then_ended(conn)
    trust_dispatcher(conn)
    with conn:
        hid = mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=NEW, body="same worktree",
                           now=clock.wall, subject="release script again", supersedes=[tid])
    (new_tid,) = conn.execute("SELECT id FROM task WHERE handoff_id = ?", (hid,)).fetchone()
    assert new_tid != tid
    state, note = conn.execute("SELECT state, note FROM task WHERE id = ?", (tid,)).fetchone()
    assert state == "declined" and f"#{new_tid}" in note
    assert epochs(conn, tid)[-1][2:] == (True, "superseded")
    clock.run(60)
    fake.check(conn, clock.wall)
    assert fake.launched == []


def _no_x(conn) -> bool:
    return conn.execute("SELECT COUNT(*) FROM message WHERE to_value = ? AND body = 'x'", (NEW,)).fetchone()[0] == 0


# review 1: closing someone else's task needs the real current dispatcher, checked at call time
def test_supersedes_needs_the_current_dispatcher_from_its_own_process(conn):
    tid, clock, _fake = _turned_on_then_ended(conn)
    for sender in ("user", DISP):  # 'user' is just a string; DISP's recorded process is not this one
        with pytest.raises(ValueError), conn:
            mailbox.send(conn, kind="handoff", sender=sender, to_type="session", to_value=NEW, body="x",
                         now=clock.wall, supersedes=[tid])
    assert _no_x(conn)
    assert conn.execute("SELECT state FROM task WHERE id = ?", (tid,)).fetchone()[0] == "working"
    assert not epochs(conn, tid)[-1][2]  # the assignment is untouched
    trust_dispatcher(conn)
    with conn:
        mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=NEW, body="x", now=clock.wall,
                     supersedes=[tid])
    assert conn.execute("SELECT state FROM task WHERE id = ?", (tid,)).fetchone()[0] == "declined"


# review 5: a late state ACK of the superseded handoff does not reopen the old task
def test_late_ack_of_a_superseded_handoff_does_not_reopen_it(conn):
    tid, clock, _fake = _turned_on_then_ended(conn)
    trust_dispatcher(conn)
    old_hid = conn.execute("SELECT handoff_id FROM task WHERE id = ?", (tid,)).fetchone()[0]
    with conn:
        mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=NEW, body="again",
                     now=clock.wall, supersedes=[tid])
    for state in ("accepted", "completed"):
        try:
            with conn:
                mailbox.ack(conn, old_hid, WORK, clock.wall + 5, state=state)
        except (assignment.Stale, ValueError):
            pass  # refusing it is fine too
        assert conn.execute("SELECT state FROM task WHERE id = ?", (tid,)).fetchone()[0] == "declined"
        assert [e for e in epochs(conn, tid) if not e[2]] == []  # no open epoch on the old task


# review 6: the open-state check and the close are one decision under the write lock
def test_supersede_refuses_a_task_finished_between_check_and_write(conn, monkeypatch):
    tid, clock, _fake = _turned_on_then_ended(conn)
    trust_dispatcher(conn)
    real = tasks.check_supersedes

    def raced(c, *a, **kw):
        ids = real(c, *a, **kw)
        assert c.in_transaction  # the write lock is held from the check on
        c.execute("UPDATE task SET state = 'done' WHERE id = ?", (tid,))  # the owner's completion wins the race
        return ids
    monkeypatch.setattr(tasks, "check_supersedes", raced)
    with pytest.raises(ValueError), conn:
        mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=NEW, body="x", now=clock.wall,
                     supersedes=[tid])
    assert _no_x(conn)


# review 7: the outside-root approval card cannot carry --supersedes, so it is refused before any card
def test_supersedes_with_a_launch_outside_the_work_root_is_refused_before_a_card(conn, monkeypatch, capsys,
                                                                                 tmp_path):
    from stoner import ingress, oprequest
    cards = []
    monkeypatch.setattr(ingress, "handoff_new", lambda *a, **kw: (_ for _ in ()).throw(
        ingress.OutsideRoot("outside", tmp_path)))
    monkeypatch.setattr(oprequest, "request_launch", lambda *a, **kw: cards.append(a))
    monkeypatch.setattr(sys, "argv", ["stoner", "send", "--to", f"new:{tmp_path}", "--supersedes", "1", "go"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert cards == [] and "--supersedes" in str(e.value.code)


def test_supersedes_is_refused_for_a_non_dispatcher_and_for_closed_tasks(conn):
    tid, clock, _fake = _turned_on_then_ended(conn)
    trust_dispatcher(conn)
    with pytest.raises(ValueError), conn:
        mailbox.send(conn, kind="handoff", sender=WORK, to_type="session", to_value=NEW, body="x", now=clock.wall,
                     supersedes=[tid])
    with pytest.raises(ValueError), conn:
        mailbox.send(conn, kind="event", sender=DISP, to_type="session", to_value=NEW, body="x", now=clock.wall,
                     supersedes=[tid])
    with pytest.raises(ValueError), conn:
        mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=NEW, body="x", now=clock.wall,
                     supersedes=[9999])
    with conn:
        conn.execute("UPDATE task SET state = 'done' WHERE id = ?", (tid,))
    with pytest.raises(ValueError), conn:
        mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=NEW, body="x", now=clock.wall,
                     supersedes=[tid])
    assert conn.execute("SELECT COUNT(*) FROM message WHERE to_value = ? AND body = 'x'", (NEW,)).fetchone()[0] == 0


def test_send_cli_takes_supersedes(conn, monkeypatch, capsys):
    tid, clock, fake = _turned_on_then_ended(conn)
    code, out = run_cli(monkeypatch, capsys, "send", "--to", f"session:{NEW}", "--kind", "handoff",
                        "--supersedes", str(tid), "carry on")  # no session: not the dispatcher
    assert code != 0 and conn.execute("SELECT state FROM task WHERE id = ?", (tid,)).fetchone()[0] == "working"
    trust_dispatcher(conn)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", DISP)
    code, out = run_cli(monkeypatch, capsys, "send", "--to", f"session:{NEW}", "--kind", "handoff",
                        "--supersedes", str(tid), "carry on")
    assert code == 0, out
    assert conn.execute("SELECT state FROM task WHERE id = ?", (tid,)).fetchone()[0] == "declined"
    code, out = run_cli(monkeypatch, capsys, "send", "--to", f"session:{NEW}", "--supersedes", str(tid), "x")
    assert code != 0  # handoff only


def test_close_tells_what_happens_to_open_assignments(conn, monkeypatch, capsys):
    from stoner import tabs
    tid, _ = assigned(conn)
    monkeypatch.setattr(tabs, "close_ref", lambda c, ref, now, live=None: (True, "worker", "closed"))
    code, out = run_cli(monkeypatch, capsys, "close", WORK)
    assert code == 0 and f"#{tid}" in out and "--supersedes" in out and "candidate" in out  # off: a candidate
    enable(conn)
    code, out = run_cli(monkeypatch, capsys, "close", WORK)
    assert code == 0 and f"#{tid}" in out and "--supersedes" in out and "reassign" in out
    FakeAdapter(alive=(DISP,)).check(conn, NOW + 5)  # ended before it was turned on: left for cleanup
    code, out = run_cli(monkeypatch, capsys, "close", WORK)
    assert code == 0 and f"#{tid}" in out and "cleanup" in out and "automatically" not in out


# ---------------------------------------------------------------- #181 review round 2

# r2-2: the superseded handoff stops telling its recipient to start, and the old owner is told to stop
def test_superseded_handoff_is_no_longer_startable_and_its_owner_is_told(conn):
    tid, clock, _fake = _turned_on_then_ended(conn)
    trust_dispatcher(conn)
    old_hid = conn.execute("SELECT handoff_id FROM task WHERE id = ?", (tid,)).fetchone()[0]
    with conn:
        hid = mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=NEW, body="again",
                           now=clock.wall, supersedes=[tid])
    def load(mid):
        return mailbox._row(conn.execute(f"SELECT {mailbox.READ_COLUMNS} FROM message WHERE id = ?", (mid,)).fetchone())
    old, new = load(old_hid), load(hid)
    assert not mailbox.startable(conn, old) and not mailbox.open_handoff(old)
    assert mailbox.startable(conn, new)
    told = [b for b in events_to(conn, WORK) if f"#{tid}" in b]
    assert len(told) == 1 and "superseded" in told[0] and f"#{hid}" in told[0]


def test_late_reply_does_not_overwrite_the_superseded_note(conn):
    tid, clock, _fake = _turned_on_then_ended(conn)
    trust_dispatcher(conn)
    old_hid = conn.execute("SELECT handoff_id FROM task WHERE id = ?", (tid,)).fetchone()[0]
    with conn:
        mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=NEW, body="again",
                     now=clock.wall, supersedes=[tid])
    note = conn.execute("SELECT note FROM task WHERE id = ?", (tid,)).fetchone()[0]
    try:
        with conn:
            mailbox.send(conn, kind="reply", sender=WORK, to_type="session", to_value=DISP, reply_to=old_hid,
                         body="done with the old one", now=clock.wall + 5)
    except (assignment.Held, assignment.Stale, ValueError):
        pass
    assert conn.execute("SELECT note FROM task WHERE id = ?", (tid,)).fetchone()[0] == note


# r2-3: an accept recorded between rounds is a sign of life after the approval
def test_accept_between_rounds_counts_as_activity_after_approval(conn):
    tid, hid = assigned(conn)
    clock, fake = Clock(conn), FakeAdapter(alive=(DISP,))
    enable(conn)
    fake.check(conn, clock.wall)
    assert lease_failover.cleanup_assignments(conn)  # ended before approval
    handoff = conn.execute("SELECT handoff_id FROM task WHERE id = ?", (tid,)).fetchone()[0]
    with conn:  # the owner came back between rounds, accepted, and vanished without an end hook
        conn.execute("UPDATE message SET state = 'accepted', state_ack_at = ? WHERE id = ?", (NOW + 30, handoff))
    clock.run(60)
    fake.check(conn, clock.wall)
    fake.check(conn, clock.wall + RETRY_PAD)
    assert len(fake.launched) == 1 and lease_failover.cleanup_assignments(conn) == []


# r2-4: an install approved before the approval time existed keeps main's behaviour (no legacy at all)
def test_approval_without_a_recorded_time_reassigns_like_main(conn):
    tid, _ = assigned(conn)
    enable(conn)
    with conn:
        conn.execute("DELETE FROM setting WHERE key = ?", (lease_failover.APPROVED_AT,))
    clock, fake = Clock(conn), FakeAdapter(alive=(DISP,))
    fake.check(conn, clock.wall)
    assert len(fake.launched) == 1 and lease_failover.cleanup_assignments(conn) == []
    assert store.get_setting(conn, lease_failover.APPROVED_AT, "") == ""  # nothing invented from the round time


# r2-5: turning it off (or re-approving) during the round stops the ownership move
@pytest.mark.parametrize("change", ["off", "reapprove"])
def test_approval_change_during_the_round_moves_nothing(conn, change):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter(alive=(DISP,))
    seen_alive_when_turned_on(conn, fake, clock.wall)
    real = lease_failover._unchanged

    def flip(c, *a):
        other = store.connect()
        other.execute("PRAGMA busy_timeout = 0")
        try:
            with other:
                if change == "off":
                    store.set_setting(other, "assignment_failover", "off")
                    from stoner import guard_exception
                    guard_exception.forget(other, "assignment_failover")
                else:
                    store.approve_setting(other, "assignment_failover")
        except Exception:
            # the round holds the write lock: apply on the same connection, as if it had committed just before
            if change == "off":
                store.set_setting(c, "assignment_failover", "off")
            else:
                store.approve_setting(c, "assignment_failover")
        finally:
            other.close()
        return real(c, *a)
    import unittest.mock
    with unittest.mock.patch.object(lease_failover, "_unchanged", flip):
        fake.check(conn, clock.wall + 1)
    assert fake.launched == [] and [e[:3] for e in epochs(conn, tid)] == [(1, WORK, False)]


# ---------------------------------------------------------------- 12-12 failover chain: waiting for the user

def open_wait(conn, sid, since, reason="permission"):
    with conn:
        conn.execute("INSERT OR REPLACE INTO session_wait (session_id, since, reason) VALUES (?, ?, ?)",
                     (sid, since, reason))


def wait_notices(conn):
    return [b for b in events_to(conn, DISP) if "waiting for the user" in b]


@pytest.mark.parametrize("on", [True, False])
def test_open_permission_prompt_pauses_without_lease_notice(conn, on):
    """A session sitting on a permission prompt makes no tool calls, so its lease always runs out. That is the user's
    turn, not a dead session: no wake, no relaunch, no off-mode candidate — no expiry notice."""
    tid, _ = assigned(conn)
    if on:
        enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    open_wait(conn, WORK, clock.wall)
    clock.run(LEASE + 60)
    assert fake.check(conn, clock.wall) == [(tid, 1, "user-wait")]
    clock.run(RESUME * 10)
    fake.check(conn, clock.wall)
    assert fake.woken == [] and fake.launched == [] and len(epochs(conn, tid)) == 1
    assert not wait_notices(conn)
    assert not assignment.expired_assignments(conn)
    assert not any("candidates" in b for b in events_to(conn, DISP))


def test_resume_starts_over_after_the_wait_clears(conn):
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    clock.run(LEASE + 60)
    fake.check(conn, clock.wall)  # woken before the prompt opened
    assert fake.woken == [WORK]
    open_wait(conn, WORK, clock.wall)
    clock.run(RESUME * 4)  # the answer window does not run while the user is asked
    fake.check(conn, clock.wall)
    assert fake.launched == []
    with conn:
        conn.execute("UPDATE session_wait SET cleared_at = ? WHERE session_id = ?", (clock.wall, WORK))
    fake.check(conn, clock.wall)
    assert fake.woken == [WORK] and fake.launched == []
    clock.run(LEASE)
    fake.check(conn, clock.wall)
    assert fake.woken == [WORK, WORK]


def test_open_remote_ask_without_session_wait_counts_until_later_activity(conn):
    """guard ask recorded only in remote_ask (no session_wait): open while no hook activity followed it."""
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    touch(conn, WORK, clock.wall)
    with conn:
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, summary, state, created_at) "
                     "VALUES ('tok', ?, 'permission', 'git push', 'sent', ?)", (WORK, clock.wall))
    clock.run(LEASE + 60)
    assert fake.check(conn, clock.wall) == [(tid, 1, "user-wait")]
    assert fake.woken == []
    touch(conn, WORK, clock.wall + 1)  # answered in the tab: the tool ran afterwards
    fake.check(conn, clock.wall + 2)
    assert fake.woken == []
    clock.run(LEASE)
    fake.check(conn, clock.wall)
    assert fake.woken == [WORK]


def test_claude_cmux_message_is_not_a_reached_wake(conn, monkeypatch):
    """12-12: the cmux message to a Claude tab with an open prompt 'succeeded', yet nothing took it; 10 minutes later
    the task was relaunched as 'no answer to a wake'. Only a delivery starts the answer window."""
    tid, _ = assigned(conn)
    enable(conn)
    monkeypatch.setattr(ingress, "nudge", lambda c, sid, count: "cmux")
    clock, launched = Clock(conn), []
    clock.run(LEASE + 60)

    def round_():
        lease_failover.check(conn, clock.wall, alive=lambda sid: True,
                             launch=lambda c, sid, cwd, title: launched.append(sid))
    round_()
    clock.run(RESUME * 3)
    round_()
    assert launched == [] and len(epochs(conn, tid)) == 1
    (event,) = conn.execute("SELECT id FROM message WHERE kind = 'event' AND to_value = ? AND sender = 'stoner'",
                            (WORK,)).fetchone()
    with conn:  # the inbox-wait hook took it: now the window runs
        conn.execute("INSERT INTO delivery (message_id, session_id, delivered_at, adapter, status) "
                     "VALUES (?, ?, ?, 'hook', 'delivered')", (event, WORK, clock.wall))
    round_()
    clock.run(RESUME + 10)
    round_()
    assert len(launched) == 1


def test_reassignment_cap_spans_epochs(conn):
    """attempts reset with each epoch; the cap counts automatic launches of the task across epochs."""
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    seen_alive_when_turned_on(conn, fake, clock.wall)
    for _ in range(lease_failover.MAX_REASSIGNS):
        fake.alive_set.discard(tasks.get(conn, tid).owner)
        before = len(fake.launched)
        fake.check(conn, clock.wall)
        assert len(fake.launched) == before + 1
        clock.run(60)
    fake.alive_set.discard(tasks.get(conn, tid).owner)
    fake.check(conn, clock.wall)
    clock.run(RESUME)
    fake.check(conn, clock.wall)
    assert len(fake.launched) == lease_failover.MAX_REASSIGNS
    assert len(epochs(conn, tid)) == lease_failover.MAX_REASSIGNS + 1
    notes = [b for b in events_to(conn, DISP) if f"reassigned automatically {lease_failover.MAX_REASSIGNS} times; no further launch (tell the user)" in b]
    assert len(notes) == 1


def test_nudge_does_not_type_into_a_claude_permission_prompt(conn, monkeypatch):
    from stoner import adapters, remote, watchdog
    with conn:
        conn.execute("UPDATE agent_session SET pid = 4242 WHERE session_id = ?", (WORK,))
    pasted = []
    monkeypatch.setattr(store, "session_in_herdr", lambda c, sid: False)
    monkeypatch.setattr(watchdog, "terminal_on", lambda c: True)
    monkeypatch.setattr(adapters, "cmux_surface_of", lambda pid: "VIEW" if pid == 77 else None)
    monkeypatch.setattr(ingress, "_viewer_pids", lambda c, sid: [77])
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {})
    monkeypatch.setattr(watchdog, "cmux_paste", lambda surface, text: pasted.append(surface) or True)
    monkeypatch.setattr(watchdog, "screen", lambda surface: f"Bash(git push)\n {remote.DIALOG_MARKS[0]} proceed?\n")
    assert ingress.nudge(conn, WORK, 1) == "none" and pasted == []
    monkeypatch.setattr(watchdog, "screen", lambda surface: "> \n")
    assert ingress.nudge(conn, WORK, 1) == "cmux-input" and pasted == ["VIEW"]


def test_old_remote_ask_outside_the_window_is_not_a_wait(conn):
    """A prompt closed with Esc can leave its record open; only records inside watchdog.WINDOW count (as open_dialog)."""
    from stoner import watchdog
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    touch(conn, WORK, clock.wall - watchdog.WINDOW - 10)
    with conn:
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, summary, state, created_at) "
                     "VALUES ('old', ?, 'permission', 'git push', 'expired', ?)", (WORK, clock.wall - watchdog.WINDOW - 5))
    clock.run(LEASE + 60)
    assert fake.check(conn, clock.wall) == [(tid, 1, "resume-tried")]
    assert fake.woken == [WORK]


def test_live_session_that_never_takes_the_wake_is_flagged_not_relaunched(conn):
    """Alive, no recorded wait, the wake never delivered (a stuck Claude): after resume_sec × UNREACHED_ROUNDS of
    active time the dispatcher gets one 'needs a look' notice; nothing is launched."""
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    fake.reach = False
    clock.run(LEASE + 60)
    fake.check(conn, clock.wall)
    clock.run(RESUME * lease_failover.UNREACHED_ROUNDS - 60)
    fake.check(conn, clock.wall)
    assert not [b for b in events_to(conn, DISP) if "never reached" in b]
    clock.run(120)
    fake.check(conn, clock.wall)
    clock.run(RESUME * 5)
    fake.check(conn, clock.wall)
    assert fake.launched == [] and len(epochs(conn, tid)) == 1
    notes = [b for b in events_to(conn, DISP) if "never reached" in b and f"#{tid}" in b]
    assert len(notes) == 1


@pytest.mark.parametrize("legacy", [False, True])
def test_goal_orchestrator_follows_confirmed_replacement(conn, legacy):
    from stoner import goals

    tid, _ = assigned(conn)
    with conn:
        goals.add(conn, "demo", "goal", "2099-12-31", ["test"], NOW - 700)
        if legacy:
            conn.execute("UPDATE message SET subject = 'goal demo orchestrator', tags = ? WHERE id = ?",
                         (json.dumps(["demo"]), assignment.latest(conn, tid)[2]))
        else:
            ingress.assign(conn, WORK, NOW - 500, role="goal:demo")
        report, other = (mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=WORK,
                                      body=f"goal:{name} 정기 보고 — 진행 요약", now=NOW - 100, priority="wake")
                         for name in ("demo", "demo2"))
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter(alive=(DISP,))
    seen_alive_when_turned_on(conn, fake, clock.wall)
    clock.run(60)
    fake.check(conn, clock.wall)
    new, = fake.launched
    assert assignment.latest(conn, tid)[1] == new
    assert ingress.get_role(conn, "goal:demo").session_id == new
    assert goals.orchestrator_goal(conn, new) == "demo"
    assert goals.orchestrator_goal(conn, WORK) is None
    # 옛 세션 앞 미배달 정기 보고는 만료, 다른 목표 것은 그대로
    live = {r[0] for r in conn.execute("SELECT id FROM message WHERE to_value = ? AND expires_at > ?", (WORK, clock.wall))}
    assert report not in live and other in live


def test_goal_role_follows_the_handoff_that_granted_it(conn):
    """이미 다른 일을 맡은 세션을 담당자로 지정한 경우: 최초 인계가 아니라 역할을 준 인계를 따라감."""
    from stoner import goals

    assigned(conn)
    first, = conn.execute("SELECT id FROM message WHERE kind = 'handoff' AND to_value = ? ORDER BY created_at LIMIT 1",
                          (WORK,)).fetchone()
    with conn:
        goals.add(conn, "demo", "goal", "2099-12-31", ["test"], NOW - 700)
        goals.register_orchestrator(conn, "demo", WORK, NOW - 100, replace=True)
        grant = mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=WORK,
                             body="lead the goal", now=NOW - 100, sender_verified=True)
        goals.inherit_orchestrator(conn, WORK, "new", first, NOW)
        assert ingress.get_role(conn, "goal:demo").session_id == WORK
        goals.inherit_orchestrator(conn, WORK, "new", grant, NOW)
    assert ingress.get_role(conn, "goal:demo").session_id == "new"


def test_goal_role_stays_with_owner_when_another_task_moves(conn):
    from stoner import goals

    assigned(conn)
    with conn:
        goals.add(conn, "demo", "goal", "2099-12-31", ["test"], NOW - 700)
        ingress.assign(conn, WORK, NOW - 500, role="goal:demo")
        other = mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=WORK,
                             body="another task", now=NOW - 200, sender_verified=True)
        report = mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=WORK,
                              body="goal:demo 정기 보고 — 진행 요약", now=NOW - 100, priority="wake")
        goals.inherit_orchestrator(conn, WORK, "new", other, NOW)
    assert ingress.get_role(conn, "goal:demo").session_id == WORK
    assert conn.execute("SELECT expires_at > ? FROM message WHERE id = ?", (NOW, report)).fetchone()[0]


# ---------------------------------------------------------------- a heartbeat after expiry, and resting goal leads

def test_heartbeat_after_expiry_stops_the_replacement(conn):
    """The replacement is already starting when the owner says it is still there: the owner keeps the task."""
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    clock.run(LEASE + 60)
    fake.check(conn, clock.wall)
    clock.run(RESUME + 10)
    started = []
    lease_failover.check(conn, clock.wall, alive=fake.alive, wake=fake.wake, launch=lambda c, sid, cwd, title: started.append((sid, cwd)))
    (new, cwd), = started
    assert assignment.heartbeat(conn, tid, 1, WORK) == assignment.active_clock(conn) + LEASE
    with conn:
        store.insert_session(conn, new, "claude", None, [], cwd, None, clock.wall)
        assert lease_failover.claim_replacement(conn, new, new, cwd, "claude", clock.wall) is False
        assert lease_failover.claim_replacement(conn, new, new, cwd, "claude", clock.wall) is None
    assert ["does not get task" in b for b in events_to(conn, new)] == [True]  # the idle tab is told once, and so is the dispatcher
    assert len([b for b in events_to(conn, DISP) if f"stoner close {new[:8]}" in b]) == 1
    assert [e[:3] for e in epochs(conn, tid)] == [(1, WORK, False)]


def test_next_expiry_after_a_heartbeat_is_told_again(conn):
    tid, _ = assigned(conn)
    clock, fake = Clock(conn), FakeAdapter()
    told = lambda: len([b for b in events_to(conn, DISP) if f"#{tid}" in b])  # noqa: E731
    clock.run(LEASE + 60)
    fake.check(conn, clock.wall)
    fake.check(conn, clock.wall)
    assert told() == 1
    assignment.heartbeat(conn, tid, 1, WORK)
    clock.run(LEASE + 60)
    fake.check(conn, clock.wall)
    assert told() == 2


def lead(conn, tid, *, prompt=NOW, ended=NOW + 5, state="open"):
    with conn:
        conn.execute("INSERT INTO goal (name, desired_state, due_at, state, created_at, updated_at) VALUES ('ship', 'x', ?, ?, ?, ?)",
                     (NOW + 1e6, state, NOW, NOW))
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) SELECT 'goal:ship', ?, created_at FROM message WHERE id = ?",
                     (WORK, handoff_of(conn, tid)))
        conn.execute("UPDATE agent_session SET last_prompt_at = ?, turn_ended_at = ? WHERE session_id = ?", (prompt, ended, WORK))


@pytest.mark.parametrize("on", [True, False])
def test_resting_goal_lead_keeps_its_task_without_being_woken(conn, on):
    """A lead waits for the next work. It was woken every two hours and then offered for reassignment."""
    tid, _ = assigned(conn)
    lead(conn, tid)
    if on:
        enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    for _ in range(3):
        clock.run(LEASE + 60)
        assert fake.check(conn, clock.wall) == [(tid, 1, "goal-lead")]
    assert fake.woken == [] and fake.launched == [] and events_to(conn, DISP) == [] and events_to(conn, WORK) == []
    assert assignment.expired_assignments(conn) == []


@pytest.mark.parametrize("why", ["stuck in a turn", "goal closed", "another task", "gone", "unknown"])
def test_only_a_resting_live_lead_is_kept(conn, why):
    tid, _ = assigned(conn)
    lead(conn, tid, ended=NOW - 5 if why == "stuck in a turn" else NOW + 5, state="done" if why == "goal closed" else "open")
    other = assigned(conn, "update the changelog")[0] if why == "another task" else None
    if other:
        with conn:
            conn.execute("UPDATE message SET created_at = created_at + 1 WHERE id = ?", (handoff_of(conn, other),))
    clock = Clock(conn)
    fake = FakeAdapter(alive=(DISP,) if why in ("gone", "unknown") else (WORK, DISP), unknown=(WORK,) if why == "unknown" else ())
    clock.run(LEASE + 60)
    fake.check(conn, clock.wall)
    said = "\n".join(events_to(conn, DISP))
    assert f"#{other or tid}" in said and (not other or f"#{tid} " not in said)


def test_failed_tab_ends_the_launch_window_early(conn, monkeypatch):
    from stoner import ingress
    tid, _ = assigned(conn)
    enable(conn)
    clock, fake = Clock(conn), FakeAdapter()
    clock.run(60)
    seen_alive_when_turned_on(conn, fake, clock.wall)
    started = []
    launch = lambda c, sid, cwd, title: started.append(sid)  # noqa: E731
    fake.alive_set.discard(WORK)
    lease_failover.check(conn, clock.wall + 5, alive=fake.alive, wake=fake.wake, launch=launch)
    monkeypatch.setattr(ingress, "launch_error", lambda sid, wait=0, keep=False: "no server" if sid == started[0] else None)
    done = lease_failover.check(conn, clock.wall + 8, alive=fake.alive, wake=fake.wake, launch=launch)
    assert (tid, 1, "launch-failed") in done and len(started) == 1


@pytest.mark.parametrize("replacement", [False, True])
def test_codex_folder_trust_holds_one_tab_until_claim(conn, monkeypatch, replacement):
    from stoner import adapters, unstarted, watchdog

    enable(conn)
    tid, _ = assigned(conn)
    launches = []
    monkeypatch.setattr(ingress, "work_template", lambda _: ingress.WORK_TEMPLATES["cmux"])
    monkeypatch.setattr(ingress, "spawn", lambda _, sid, *args, **kw: launches.append(sid))
    with conn:
        store.set_setting(conn, lease_failover.APPROVED_AT, str(NOW - 2000))
        if replacement:
            conn.execute("UPDATE agent_session SET agent='codex', ended_at=? WHERE session_id=?", (NOW + 1, WORK))
        else:
            conn.execute("DELETE FROM agent_session WHERE session_id=?", (WORK,))
            store.reserve_codex_launch(conn, WORK, "/tmp", NOW)
            tabs.record_work(conn, WORK, NOW, "fix", NOW + store.CODEX_LAUNCH_TTL, engine="codex",
                             cwd="/tmp", handoff_id=handoff_of(conn, tid))
    if replacement:
        lease_failover.check(conn, NOW + 2, alive=lambda sid: False)
    sid, cwd, expiry = conn.execute("SELECT launch_id, cwd, expires_at FROM codex_launch").fetchone()
    monkeypatch.setattr(adapters, "cmux_surfaces", lambda: [
        {"id": "S", "ref": "surface:7", "type": "terminal", "title": f"fix [codex-{sid[:8]}]"}])
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "cmux")

    def screen(args, **kwargs):
        assert args == ["cmux", "read-screen", "--surface", "S"]
        return "Trust this folder?\nsecret path\n› 1. Trust and continue\n  2. Open restricted"

    monkeypatch.setattr(unstarted, "run", screen)
    monkeypatch.setattr(watchdog, "check", lambda *a: [])
    notices = []
    monkeypatch.setattr(ingress, "notice", lambda c, ch, mid, text, *a: notices.append(text))
    for at in (NOW + 200, expiry + 1, expiry + store.CODEX_LAUNCH_TTL + 2):
        if at > expiry + 1:  # A different launch reserves first after the Mac wakes up.
            with conn:
                store.reserve_codex_launch(conn, "other", "/tmp", at)
                assert not store.claim_codex_launch(conn, sid, NEW, cwd, at)
        ingress.watch(conn, None, at, log=lambda *_: None)
    assert len(launches) == int(replacement)
    assert len(notices) == 1 and "surface:7" in notices[0] and "Trust and continue" in notices[0]
    assert "secret" not in notices[0]
    with conn:
        store.insert_session(conn, NEW, "codex", None, [], cwd, None, at + 1)
        assert store.claim_codex_launch(conn, sid, NEW, cwd, at + 1)
    assert tasks.get(conn, tid).owner == NEW


def test_waiting_user_on_board_pauses_lease_for_pending_approval(conn):
    tid, _ = assigned(conn)
    clock, fake = Clock(conn), FakeAdapter()
    with conn:
        conn.execute("INSERT INTO user_run (id,path,sha256,size,summary,requester,state,created_at,expires_at) "
                     "VALUES ('ask','file','hash',1,'review',?,'announced',?,?)", (WORK, NOW, NOW + LEASE * 3))
    clock.run(LEASE)
    assert tasks.detail(conn, tid, clock.wall).shown_state == "waiting-user"
    fake.check(conn, clock.wall)
    assert not events_to(conn, DISP)
    assert not assignment.expired_assignments(conn)


@pytest.mark.parametrize("mode", ["reassigned", "superseded", "done", "race", "extended", "prose", "scrollback",
                                  "no-cursor", "duplicate"])
def test_trust_prompt_only_for_current_assignment_and_visible_choices(conn, monkeypatch, mode):
    from stoner import adapters, promptwatch, remote, unstarted, watchdog

    tid, _ = assigned(conn)
    hid = handoff_of(conn, tid)
    expiry = NOW + store.CODEX_LAUNCH_TTL
    with conn:
        conn.execute("DELETE FROM agent_session WHERE session_id=?", (WORK,))
        store.reserve_codex_launch(conn, WORK, "/tmp", NOW)
        tabs.record_work(conn, WORK, NOW, "fix", expiry, engine="codex", cwd="/tmp", handoff_id=hid)
    monkeypatch.setattr(unstarted, "_trust_retry", {})
    monkeypatch.setattr(unstarted, "_pids", lambda: {})
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "cmux")
    monkeypatch.setattr(adapters, "cmux_surfaces", lambda: [
        {"type": "terminal", "id": "S", "title": f"fix {unstarted.codex_tag(WORK)}"}])
    prompt = "Trust this folder?\n/tmp\n› 1. Trust and continue\n  2. Open restricted"

    def screen(*args, **kwargs):
        if mode == "race":
            assignment.reassign(conn, tid, 1, NEW, expiry + 1)
        return {"prose": "Docs about Trust this folder?\nTrust and continue\nMore text",
                "scrollback": prompt + "\n› New question", "no-cursor": prompt.replace("›", "")}.get(mode, prompt)

    monkeypatch.setattr(unstarted, "run", screen)
    if mode == "duplicate":
        monkeypatch.setattr(remote, "live_dispatcher", lambda *a: DISP)
        monkeypatch.setattr(watchdog, "check", lambda *a: [])
        monkeypatch.setattr(promptwatch, "check", lambda *a, **kw: [])
        for at in (NOW + 200, NOW + 210):
            ingress.watch(conn, None, at, log=lambda *_: None)
        assert len([m for m in events_to(conn, DISP) if "Trust and continue" in m]) == 1
        return
    if mode in ("prose", "scrollback", "no-cursor"):
        assert not unstarted.check(conn, NOW + 200)
        assert conn.execute("SELECT expires_at FROM codex_launch").fetchone() == (expiry,)
        return
    if mode == "extended":
        assert unstarted.check(conn, NOW + 200)
    if mode in ("reassigned", "extended"):
        assignment.reassign(conn, tid, 1, NEW, expiry + 1)
    elif mode == "superseded":
        with conn:
            tasks.supersede(conn, [tid], "replacement", expiry + 1)
    elif mode == "done":
        with conn:
            tasks.update(conn, tid, expiry + 1, state="done", caller=DISP)
    assert not unstarted.check(conn, expiry + 2)
    with conn:
        assert not store.claim_codex_launch(conn, WORK, "late", "/tmp", expiry + 3)
    assert not mailbox.pending_for(conn, "late", expiry + 4)


def test_staged_trust_never_extends_a_replaced_epoch(conn, monkeypatch):
    from stoner import adapters, unstarted

    enable(conn)
    tid, _ = assigned(conn)
    with conn:
        conn.execute("UPDATE agent_session SET agent='codex', ended_at=? WHERE session_id=?", (NOW + 1, WORK))
    lease_failover.check(conn, NOW + 2, alive=lambda sid: False, launch=lambda *a: None)
    sid, expiry = conn.execute("SELECT launch_id, expires_at FROM codex_launch").fetchone()
    assignment.reassign(conn, tid, 1, NEW, expiry + 1)
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "cmux")
    monkeypatch.setattr(adapters, "cmux_surfaces", lambda: [
        {"type": "terminal", "id": "S", "title": f"fix {unstarted.codex_tag(sid)}"}])
    monkeypatch.setattr(unstarted, "run", lambda *a, **kw:
                        "Trust this folder?\n/tmp\n› 1. Trust and continue\n  2. Open restricted")
    assert not unstarted.check(conn, expiry + 2)
    assert conn.execute("SELECT retry_at FROM assignment_launch_attempt").fetchone() == (expiry,)


# ---------------------------------------------------------------- approval scope and the user's original on a reassigned handoff

def _scoped(conn, scope, verified=True):
    """(task, original request, original handoff) handed over with an approval scope."""
    with conn:
        src = mailbox.send(conn, kind="handoff", sender="external:telegram", to_type="session", to_value=DISP,
                           body="push it", now=NOW - 600, external_ok=True)
        conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, status, message_id, "
                     "received_at) VALUES ('telegram', 'T1:9', 'T1', 'U1', 'push it', 'routed', ?, ?)", (src, NOW - 600))
        hid = mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=WORK, body="do it", now=NOW - 500,
                           refs=[f"#{src}"], sender_verified=verified, scope=scope)
    return conn.execute("SELECT id FROM task WHERE handoff_id = ?", (hid,)).fetchone()[0], src, hid


def _shown(conn, mid):
    m = mailbox._row(conn.execute(f"SELECT {mailbox.COLUMNS}, tags FROM message WHERE id = ?", (mid,)).fetchone())
    return m, mailbox.scope_line(conn, m)


@pytest.mark.parametrize("scope", [(), ("push",), ("push", "pr")])
def test_reassigned_handoff_keeps_exactly_the_original_scope_and_refs(conn, scope):
    tid, src, hid = _scoped(conn, scope)
    want = _shown(conn, hid)[1]
    assert bool(want) is bool(scope)
    for epoch, sid in ((1, "n" * 36), (2, "o" * 36)):  # a second replacement too
        _, new = assignment.reassign(conn, tid, epoch, sid, NOW)
        m, line = _shown(conn, new)
        assert m.refs == [f"#{src}"] and line == want
        assert (want in mailbox.render([m], conn).splitlines()) if want else True
    assert conn.execute("SELECT COUNT(*) FROM task").fetchone() == (1,)


def test_scope_of_another_handoff_is_not_carried(conn):
    """Only the handoff behind the replaced epoch counts: not a later task of the same session, nor an unverified sender."""
    tid, _, _ = _scoped(conn, ())
    with conn:
        conn.execute("INSERT INTO terminal_prompt (id, session_id, text, at) VALUES ('p1', ?, 'push it', ?)", (DISP, NOW - 60))
        mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=WORK, body="another", now=NOW - 50,
                     refs=["#p1"], sender_verified=True, scope=("push", "pr"))
    _, new = assignment.reassign(conn, tid, 1, "n" * 36, NOW)
    assert _shown(conn, new)[1] is None


@pytest.mark.parametrize("when", ["before", "after-first-replacement"])
def test_follow_up_drops_the_scope_and_is_quoted(conn, when):
    """A follow-up can narrow the scope ("report only"). Its worker answered and the note was overwritten, so the next
    session saw the scope line and nothing of the follow-up."""
    tid, src, _ = _scoped(conn, ("push", "pr"))
    epoch, owner = 1, WORK
    if when != "before":
        epoch, mid = assignment.reassign(conn, tid, 1, NEW, NOW)
        assert _shown(conn, mid)[1]
        owner = NEW
    trust_dispatcher(conn)
    with conn:
        note = mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=owner, now=NOW + 1, follow_up=tid,
                            body="Do not push or open a PR.\nReport only.", sender_verified=True)
        mailbox.send(conn, kind="reply", sender=owner, to_type="session", to_value=DISP, reply_to=note, body="ok", now=NOW + 2)
    for sid in ("n" * 36, "o" * 36):
        epoch, mid = assignment.reassign(conn, tid, epoch, sid, NOW + 3)
        m, line = _shown(conn, mid)
        assert line is None and m.refs == [f"#{src}"]
        assert f"follow-up instruction (#{note}):\n> Do not push or open a PR.\n> Report only." in m.body


def test_guarded_follow_up_keeps_its_guard_when_quoted(conn):
    """A follow-up carrying another person's request: its text goes only to a guarded Claude session."""
    tid, _, _ = _scoped(conn, ())
    trust_dispatcher(conn)
    with conn:
        note = mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=WORK, now=NOW + 1, follow_up=tid,
                            body="from Kim", sender_verified=True)
        assert not lease_failover._guarded_task(conn, tid, NOW + 2)
        conn.execute("INSERT INTO message_guard (message_id, peer) VALUES (?, 'U9')", (note,))
    assert lease_failover._guarded_task(conn, tid, NOW + 2)
    _, mid = assignment.reassign(conn, tid, 1, "n" * 36, NOW + 3)
    assert conn.execute("SELECT peer FROM message_guard WHERE message_id = ?", (mid,)).fetchall() == [("U9",)]


HEARD = ["event", "reply", "reply to its reply", "event to the first owner", "delivered by ticket", "user event", "event with a ref",
         "handoff as a reply", "plain handoff", "direct from a channel", "replaced dispatcher", "another worker", "unknown address",
         "sent before, delivered after"]


@pytest.mark.parametrize("how", HEARD)
def test_anything_the_holder_received_later_drops_the_scope(conn, how):
    """No list of the kinds that count: whatever reached the session may have narrowed the scope, and the new one can ask again."""
    tid, src, hid = _scoped(conn, ("push", "pr"))
    trust_dispatcher(conn)
    epoch, other = 1, "b" * 36
    kw = dict(kind="event", sender=DISP, to_type="session", to_value=WORK, body="Report only.\nNo PR.", now=NOW + 2)
    with conn:
        if how == "reply":
            kw.update(kind="reply", reply_to=hid)
        elif how == "reply to its reply":
            kw.update(kind="reply", reply_to=mailbox.send(conn, kind="reply", sender=WORK, to_type="session", to_value=DISP, reply_to=hid,
                                                          body="ready?", now=NOW + 1))
        elif how in ("delivered by ticket", "unknown address"):
            kw.update(to_type="ticket", to_value="AB-1")
        elif how == "user event":
            kw["sender"] = "user"
        elif how == "event with a ref":  # stored as a handoff (mailbox._dispatcher_wake)
            kw["refs"] = [f"#{hid}"]
        elif how == "handoff as a reply":
            kw.update(kind="handoff", reply_to=hid, refs=[f"#{hid}"])
        elif how == "plain handoff":
            kw["kind"] = "handoff"
        elif how == "direct from a channel":
            kw.update(kind="handoff", sender="external:telegram", external_ok=True)
        elif how == "replaced dispatcher":
            store.insert_session(conn, other, "claude", None, [], "/tmp", None, NOW)
            ingress.assign(conn, other, NOW)
            kw["sender"] = other
        elif how == "another worker":
            kw["sender"] = other
        elif how == "sent before, delivered after":
            kw["now"] = NOW - 700
    if how == "event to the first owner":
        epoch, mid = assignment.reassign(conn, tid, 1, NEW, NOW + 1)
        assert _shown(conn, mid)[1]
    with conn:
        said = mailbox.send(conn, **kw)
        if how == "direct from a channel":
            conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, status, message_id, received_at) "
                         "VALUES ('telegram', 'T1:10', 'T1', 'U1', 'x', 'routed', ?, ?)", (said, NOW + 2))
        elif how == "replaced dispatcher":
            store.insert_session(conn, "c" * 36, "claude", None, [], "/tmp", None, NOW)
            ingress.assign(conn, "c" * 36, NOW + 2)
        elif how in ("delivered by ticket", "sent before, delivered after"):
            mailbox.mark_delivered(conn, [said], WORK, "hook-inject", NOW + 2)
        elif how == "unknown address":  # the session record is gone: cannot tell whether the ticket was its own
            conn.execute("DELETE FROM agent_session WHERE session_id = ?", (WORK,))
    quoted = how not in ("plain handoff", "replaced dispatcher", "another worker")
    for sid in ("n" * 36, "o" * 36):
        epoch, mid = assignment.reassign(conn, tid, epoch, sid, NOW + 3)
        m, line = _shown(conn, mid)
        assert line is None and m.refs == [f"#{src}"]
        assert f"#{said}" in m.body and ("> Report only.\n> No PR." in m.body) is quoted  # others are only named


@pytest.mark.parametrize("case", ["before the handoff", "worker's own reply", "stoner notice", "other session", "other ticket"])
def test_what_the_holder_did_not_receive_keeps_the_scope(conn, case):
    tid, _, hid = _scoped(conn, ("push",))
    kw = dict(kind="event", sender=DISP, to_type="session", to_value=WORK, body="unrelated words", now=NOW + 2)
    kw.update({"before the handoff": {"now": NOW - 501}, "worker's own reply": {"sender": WORK, "to_value": DISP, "kind": "reply", "reply_to": hid},
               "stoner notice": {"sender": "stoner"}, "other session": {"to_value": NEW},
               "other ticket": {"to_type": "ticket", "to_value": "AB-1"}}[case])
    with conn:
        mailbox.send(conn, **kw)
    _, mid = assignment.reassign(conn, tid, 1, "n" * 36, NOW + 3)
    m, line = _shown(conn, mid)
    assert line and ("unrelated words" in m.body) is (case == "worker's own reply")


@pytest.mark.parametrize("how", ["channel answer", "web input", "old web input", "missing original"])
def test_words_outside_the_mailbox_drop_the_scope_too(conn, how):
    """Typed into the session by stoner for the user: an answer from the channel, or input from the web Top."""
    tid, _, hid = _scoped(conn, ("push",))
    with conn:
        if how == "channel answer":
            conn.execute("INSERT INTO remote_ask (token, session_id, kind, summary, state, created_at, answered_at, answer) "
                         "VALUES ('t1', ?, 'question', 'q', 'done', ?, ?, 'no PR')", (WORK, NOW, NOW + 1))
        elif how == "missing original":
            conn.execute("DELETE FROM message WHERE id = ?", (hid,))
        else:
            payload = {"digest": "d", "input": "ok", "agent": "claude"} | ({"to": WORK} if how == "web input" else {})
            conn.execute("INSERT INTO event_log (ts, kind, summary, payload, source) VALUES (?, 'top_input', 'r1', ?, 'web')",
                         (NOW + 1, json.dumps(payload)))
    _, mid = assignment.reassign(conn, tid, 1, "n" * 36, NOW + 3)
    assert _shown(conn, mid)[1] is None


def test_web_input_to_another_session_keeps_the_scope(conn):
    tid, _, _ = _scoped(conn, ("push",))
    with conn:
        conn.execute("INSERT INTO event_log (ts, kind, summary, payload, source) VALUES (?, 'top_input', 'r1', ?, 'web')",
                     (NOW + 1, json.dumps({"input": "ok", "to": NEW})))
    _, mid = assignment.reassign(conn, tid, 1, "n" * 36, NOW + 3)
    assert _shown(conn, mid)[1]


@pytest.mark.parametrize("follow_up", [False, True])
def test_many_later_messages_quote_the_newest_and_name_the_rest(conn, follow_up):
    tid, _, _ = _scoped(conn, ("push",))
    trust_dispatcher(conn)
    kw = {"kind": "handoff", "follow_up": tid, "sender_verified": True} if follow_up else {"kind": "event"}
    with conn:
        ids = [mailbox.send(conn, sender=DISP, to_type="session", to_value=WORK, body=f"word {n}.", now=NOW + n, **kw) for n in range(13)]
    _, mid = assignment.reassign(conn, tid, 1, "n" * 36, NOW + 20)
    body = _shown(conn, mid)[0].body
    assert all(f"#{i}" in body for i in ids) and "> word 12." in body and "> word 3." in body and "> word 2." not in body


def test_replacement_body_has_a_limit(conn):
    """Quoting makes short lines longer: 24 long messages once made a 185,000 character handoff."""
    tid, _, hid = _scoped(conn, ())
    trust_dispatcher(conn)
    with conn:
        for n in range(12):
            mailbox.send(conn, kind="event", sender=DISP, to_type="session", to_value=WORK, body="x" * 5000, now=NOW + 1)
            mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=WORK, now=NOW + 1, follow_up=tid, body="\n" * 4000 + "y",
                         sender_verified=True)
            mailbox.send(conn, kind="reply", sender=WORK, to_type="session", to_value=DISP, reply_to=hid, body="\n" * 3000 + "z?", now=NOW + 1)
        last = mailbox.send(conn, kind="event", sender=DISP, to_type="session", to_value=WORK, body="the newest", now=NOW + 2)
    _, mid = assignment.reassign(conn, tid, 1, "n" * 36, NOW + 3)
    body = _shown(conn, mid)[0].body
    assert len(body) < 40000 and f"(#{last}):\n> the newest" in body


@pytest.mark.parametrize("agent", ["claude", "codex"])
@pytest.mark.parametrize("marked", ["source", "handoff", "reply", "later event"])
def test_guard_mark_stays_on_the_reassigned_work(conn, agent, marked):
    """Another person's request is quoted in the new handoff: the new session gets the same limits (Claude), or cannot receive it at
    all (Codex, which has no hook to apply them)."""
    tid, src, hid = _scoped(conn, ())
    sid = "n" * 36
    with conn:
        store.insert_session(conn, sid, agent, None, [], "/tmp", None, NOW)
        reply = mailbox.send(conn, kind="reply", sender=WORK, to_type="session", to_value=DISP, reply_to=hid, body="so far", now=NOW + 1)
        event = mailbox.send(conn, kind="event", sender=DISP, to_type="session", to_value=WORK, body="Kim says", now=NOW + 1)
        conn.execute("UPDATE message SET refs = '[]' WHERE id = ?", (hid,))
        conn.execute("INSERT INTO message_guard (message_id, peer) VALUES (?, 'U9')",
                     ({"source": src, "handoff": hid, "reply": reply, "later event": event}[marked],))
    assert lease_failover._guarded_task(conn, tid, NOW + 2)
    epoch, mid = assignment.reassign(conn, tid, 1, sid, NOW + 3)
    assert conn.execute("SELECT peer FROM message_guard WHERE message_id = ?", (mid,)).fetchall() == [("U9",)]
    got = [m.id for m in mailbox.pending_for(conn, sid, NOW + 4)]
    assert (mid in got) is (agent == "claude")
    if agent == "claude":
        with conn:
            mailbox.mark_delivered(conn, [mid], sid, "hook-inject", NOW + 4)
        assert conn.execute("SELECT peer FROM session_guard WHERE session_id = ?", (sid,)).fetchall() == [("U9",)]
    _, again = assignment.reassign(conn, tid, epoch, "o" * 36, NOW + 5)  # and on the next one
    assert conn.execute("SELECT peer FROM message_guard WHERE message_id = ?", (again,)).fetchall() == [("U9",)]


def test_unverified_handoff_gives_no_scope_to_its_replacement(conn):
    tid, _, hid = _scoped(conn, (), verified=False)
    with conn:
        conn.execute("INSERT INTO handoff_scope (message_id, scope) VALUES (?, 'push,pr')", (hid,))
    _, new = assignment.reassign(conn, tid, 1, "n" * 36, NOW)
    m, line = _shown(conn, new)
    assert line is None and m.refs == []
    assert conn.execute("SELECT COUNT(*) FROM handoff_scope WHERE message_id = ?", (new,)).fetchone() == (0,)


# ---------------------------------------------------------------- work left on a dead session after its other task was closed by hand

def _two_tasks(conn, sid, started):
    """Two verified tasks handed to a session that is gone: (first task, second task)."""
    with conn:
        if not started:
            tabs.record_work(conn, sid, NOW - 200, engine="claude", launch_expires_at=NOW - 1)
        ids = []
        for n in (1, 2):
            hid = mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=sid, body=f"review {n}",
                               now=NOW - 100 + n, sender_verified=True)
            ids.append(conn.execute("SELECT id FROM task WHERE handoff_id = ?", (hid,)).fetchone()[0])
        if started:
            conn.execute("UPDATE agent_session SET last_seen_at = ?, ended_at = ? WHERE session_id = ?", (NOW - 50, NOW - 50, sid))
    return ids


def _close(conn, tid, now, state="declined"):
    with conn:
        tasks.update(conn, tid, now, state=state)


@pytest.mark.parametrize("started", [False, True])
def test_task_left_after_its_dead_session_was_cleaned_up_is_not_relaunched(conn, started):
    """#1870: the dispatcher gave the work of a session that never began to another one and closed one task. The other task
    must not start a new session an hour later; the dispatcher is told once that it is still there."""
    enable(conn)
    with conn:
        store.set_setting(conn, lease_failover.APPROVED_AT, repr(NOW - 5000))
    first, left = _two_tasks(conn, WORK if started else "g" * 36, started)
    _close(conn, first, NOW + 10)
    fake = FakeAdapter(alive=(DISP,))
    for n in range(3):
        fake.check(conn, NOW + 20 + n)
    assert fake.launched == [] and epochs(conn, left)[-1][0] == 1
    notes = [b for b in events_to(conn, DISP) if f"#{left} " in b and "another task" in b]
    assert len(notes) == 1


@pytest.mark.parametrize("case", ["done", "closed-before-death", "handed-over-later"])
def test_task_of_a_dead_session_is_still_relaunched(conn, case):
    """Finished by the worker, declined while it lived, or handed over after the clean-up: failover goes on as before."""
    enable(conn)
    with conn:
        store.set_setting(conn, lease_failover.APPROVED_AT, repr(NOW - 5000))
    first, left = _two_tasks(conn, WORK, True)
    if case == "done":
        _close(conn, first, NOW - 10, "done")
    elif case == "closed-before-death":
        _close(conn, first, NOW - 60)
    else:
        _close(conn, first, NOW - 10)
        _close(conn, left, NOW - 10)
        with conn:
            hid = mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=WORK, body="next", now=NOW,
                               sender_verified=True)
        left, = conn.execute("SELECT id FROM task WHERE handoff_id = ?", (hid,)).fetchone()
    fake = FakeAdapter(alive=(DISP,))
    fake.check(conn, NOW + 20)
    assert len(fake.launched) == 1 and assignment.latest(conn, left)[1] == fake.launched[0]
