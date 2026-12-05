"""M1b contract (docs/design/m1.md): dual-write assignments, fence task writes, hold late task-linked replies.

Regression tests pin the CLI and MCP behavior from before M1b; the tests under "M1b contract" pin M1b itself.
M1c (leases, heartbeats, launch intents) is out of scope here.

Names fixed by these tests for the implementation:
- `stoner task --json` key `held_replies`, items with `task_id`, `epoch`, `reply_to`, `session_id`, `body`.
- A stale write names the current epoch as "epoch <n>" in the CLI output, MCP result or MCP error. In the CLI a
  rejected ACK, a rejected `task set` and a held reply all exit non-zero.
- Delivery metadata of a task handoff names "task #<id>" and "epoch <n>" in `stoner inbox` and in both MCP inboxes.
"""
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing

import pytest

from stoner import cli, mailbox, mcp_server, store, tasks

DISP = "d" * 8 + "-0000-0000-0000-000000000001"
WORK = "w" * 8 + "-0000-0000-0000-000000000002"
OTHER = "o" * 8 + "-0000-0000-0000-000000000003"
THIRD = "t" * 8 + "-0000-0000-0000-000000000004"
NOW = 1_800_000_000.0


@pytest.fixture
def conn(monkeypatch):
    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setattr(time, "time", lambda: NOW)
    c = store.connect()
    with c:
        for sid in (DISP, WORK, OTHER, THIRD):
            store.insert_session(c, sid, "claude", "1", "", "/tmp", None, NOW - 1000)
        c.execute("INSERT INTO spawned_session (session_id, spawned_at) VALUES (?, 1.0)", (DISP,))
        store.set_setting(c, "telegram_allowed_users", "U1")
    yield c
    c.close()


def channel_request(conn, text="fix the release script", now=NOW - 600) -> str:
    """What stoner listen stores: external:telegram → dispatcher handoff plus its inbound record."""
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender="external:telegram", to_type="session", to_value=DISP,
                           body=text, now=now, external_ok=True)
        conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, status, message_id, "
                     "received_at) VALUES ('telegram', ?, 'T1', 'U1', ?, 'routed', ?, ?)", (f"T1:{mid}", text, mid, now))
    return mid


def trust_dispatcher(conn, sid=DISP) -> None:
    """`reassign` needs the current dispatcher calling from its own process tree (mailbox.check_reassign): make
    `sid` the dispatcher role holder and its agent process this test process."""
    from stoner import ingress
    row = conn.execute("SELECT pid FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    if ingress.is_active_dispatcher(conn, sid) and row and row[0] == os.getpid():
        return
    with conn:
        ingress.assign(conn, sid, NOW - 900)
        conn.execute("UPDATE agent_session SET pid = ? WHERE session_id = ?", (os.getpid(), sid))


def handoff(conn, source, to=WORK, now=NOW - 500, reassign=False) -> str:
    """reassign=True: the dispatcher takes the request away from a session that still holds it live (--reassign).
    Without it a second handoff of the same request to another live holder's task is a separate job."""
    if reassign:
        trust_dispatcher(conn)
    with conn:
        return mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=to, body="do it",
                            now=now, subject="release script", refs=[f"#{source}"], reassign=reassign)


def only(conn) -> tasks.Task:
    rows = conn.execute("SELECT id FROM task").fetchall()
    assert len(rows) == 1, rows
    return tasks.get(conn, rows[0][0])


def history(conn, task_id: int):
    """Every assignment row of a task: (epoch, session, handoff, ended?)."""
    return conn.execute("SELECT epoch, session_id, handoff_id, ended_at IS NOT NULL FROM assignment WHERE task_id = ? "
                        "ORDER BY epoch", (task_id,)).fetchall()


def active(conn, task_id: int):
    return [(e, s, h) for e, s, h, ended in history(conn, task_id) if not ended]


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
    """Python MCP tool result text, or the error text a tool failure returns."""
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


def handoff_state(conn, hid: str) -> str:
    return conn.execute("SELECT state FROM message WHERE id = ?", (hid,)).fetchone()[0]


def reassigned(conn, monkeypatch, capsys):
    """WORK accepts epoch 1, then the dispatcher hands the same request to OTHER: (task id, old, new handoff)."""
    src = channel_request(conn)
    hid = handoff(conn, src)
    code, out = run(monkeypatch, capsys, WORK, "ack", hid, "--state", "accepted")
    assert code == 0, out
    hid2 = handoff(conn, src, to=OTHER, now=NOW - 300, reassign=True)
    task = only(conn)
    assert (task.owner, task.handoff_id, task.state) == (OTHER, hid2, "working")
    return task.id, hid, hid2


# ---------------------------------------------------------------- regressions (current behavior)

def test_current_owner_accepts_replies_and_completes(conn, monkeypatch, capsys):
    src = channel_request(conn)
    hid = handoff(conn, src)
    assert run(monkeypatch, capsys, WORK, "ack", hid, "--state", "accepted")[0] == 0
    code, out = run(monkeypatch, capsys, WORK, "send", "--reply", hid, "PR opened\ndetails")
    assert code == 0, out
    assert only(conn).note == "PR opened"
    assert [r[1:] for r in replies_from(conn, WORK)] == [(DISP, hid)]
    assert run(monkeypatch, capsys, WORK, "ack", hid, "--state", "completed")[0] == 0
    task = only(conn)
    assert (task.state, task.done_at) == ("done", NOW)


def test_superseded_session_does_not_move_the_task_and_winner_still_completes(conn, monkeypatch, capsys):
    tid, hid, hid2 = reassigned(conn, monkeypatch, capsys)
    run(monkeypatch, capsys, WORK, "ack", hid, "--state", "completed")
    run(monkeypatch, capsys, WORK, "send", "--reply", hid, "late result")
    code, out = run(monkeypatch, capsys, WORK, "task", "set", str(tid), "--state", "done")
    assert code != 0, out
    task = tasks.get(conn, tid)
    assert (task.owner, task.handoff_id, task.state, task.note) == (OTHER, hid2, "working", None)
    # The current assignment keeps working after the stale attempts.
    assert run(monkeypatch, capsys, OTHER, "send", "--reply", hid2, "fixed in #12")[0] == 0
    assert tasks.get(conn, tid).note == "fixed in #12"
    assert run(monkeypatch, capsys, OTHER, "ack", hid2, "--state", "completed")[0] == 0
    assert tasks.get(conn, tid).state == "done"


def test_general_mail_keeps_its_contract(conn, monkeypatch, capsys):
    src = channel_request(conn)
    handoff(conn, src)
    with conn:
        note = mailbox.send(conn, kind="event", sender=DISP, to_type="session", to_value=WORK, body="fyi", now=NOW - 50)
    assert run(monkeypatch, capsys, WORK, "send", "--to", f"session:{DISP}", "status ping")[0] == 0
    assert run(monkeypatch, capsys, WORK, "send", "--reply", note, "thanks")[0] == 0
    assert [r[1:] for r in replies_from(conn, WORK)] == [(DISP, note)]
    bodies = {m.body for m in mailbox.pending_for(conn, DISP, NOW) if m.sender == WORK}
    assert {"status ping", "thanks"} <= bodies
    assert only(conn).note is None


def test_legacy_unique_handoff_ack_still_completes(conn, monkeypatch, capsys):
    """A task written before dual-write (no assignment row) with one current handoff: the ACK infers it."""
    with conn:
        hid = mailbox.send(conn, kind="handoff", sender="user", to_type="session", to_value=WORK, body="legacy",
                           now=NOW - 400)
        conn.execute("INSERT INTO task (handoff_id, title, owner, state, created_at, updated_at) "
                     "VALUES (?, 'legacy', ?, 'working', ?, ?)", (hid, WORK, NOW - 400, NOW - 400))
        conn.execute("DELETE FROM assignment")
    assert run(monkeypatch, capsys, WORK, "ack", hid, "--state", "completed")[0] == 0
    assert only(conn).state == "done"


# ---------------------------------------------------------------- M1b contract

def test_dispatcher_handoff_dual_writes_epoch_one(conn):
    src = channel_request(conn)
    hid = handoff(conn, src)
    task = only(conn)
    assert history(conn, task.id) == [(1, WORK, hid, 0)]
    assert task.owner == WORK


def test_rehandoff_ends_old_epoch_and_binds_the_next(conn, monkeypatch, capsys):
    tid, hid, hid2 = reassigned(conn, monkeypatch, capsys)
    assert history(conn, tid) == [(1, WORK, hid, 1), (2, OTHER, hid2, 0)]
    assert board(monkeypatch, capsys)["assignment_mismatches"] == []


def test_dispatcher_owner_change_moves_the_assignment(conn, monkeypatch, capsys):
    src = channel_request(conn)
    handoff(conn, src)
    tid = only(conn).id
    code, out = run(monkeypatch, capsys, DISP, "task", "set", str(tid), "--owner", OTHER)
    assert code == 0, out
    assert [(e, s) for e, s, _ in active(conn, tid)] == [(2, OTHER)]
    assert board(monkeypatch, capsys)["assignment_mismatches"] == []


def test_completion_ends_the_active_assignment(conn, monkeypatch, capsys):
    src = channel_request(conn)
    hid = handoff(conn, src)
    tid = only(conn).id
    assert run(monkeypatch, capsys, WORK, "ack", hid, "--state", "completed")[0] == 0
    assert history(conn, tid) == [(1, WORK, hid, 1)]


def test_superseded_ack_is_rejected_with_current_epoch(conn, monkeypatch, capsys):
    tid, hid, hid2 = reassigned(conn, monkeypatch, capsys)
    code, out = run(monkeypatch, capsys, WORK, "ack", hid, "--state", "completed")
    assert code != 0 and "epoch 2" in out, out
    assert handoff_state(conn, hid) == "accepted"
    assert (tasks.get(conn, tid).state, active(conn, tid)) == ("working", [(2, OTHER, hid2)])


def test_superseded_reaccept_and_task_set_name_current_epoch(conn, monkeypatch, capsys):
    tid, hid, hid2 = reassigned(conn, monkeypatch, capsys)
    code, out = run(monkeypatch, capsys, WORK, "ack", hid, "--state", "accepted")
    assert code != 0 and "epoch 2" in out, out
    code, out = run(monkeypatch, capsys, WORK, "task", "set", str(tid), "--next", "retry")
    assert code != 0 and "epoch 2" in out, out
    task = tasks.get(conn, tid)
    assert (task.owner, task.state, task.next_step) == (OTHER, "working", None)
    assert active(conn, tid) == [(2, OTHER, hid2)]


def test_superseded_ack_via_python_mcp_is_rejected(conn, monkeypatch, capsys):
    tid, hid, hid2 = reassigned(conn, monkeypatch, capsys)
    out = mcp("ack", id=hid, session=WORK, state="completed")
    assert "epoch 2" in out, out
    assert handoff_state(conn, hid) == "accepted"
    assert (tasks.get(conn, tid).state, active(conn, tid)) == ("working", [(2, OTHER, hid2)])


def test_late_reply_is_held_once_and_not_delivered(conn, monkeypatch, capsys):
    tid, hid, _ = reassigned(conn, monkeypatch, capsys)
    for _ in range(2):  # a retried late reply keeps one held copy
        code, out = run(monkeypatch, capsys, WORK, "send", "--reply", hid, "late result")
        # Held, not delivered: a zero exit would read as a delivered reply to scripts and hooks.
        assert code != 0 and "epoch 2" in out, out
    assert replies_from(conn, WORK) == []
    assert not [m for m in mailbox.pending_for(conn, DISP, NOW) + mailbox.pending_for(conn, OTHER, NOW)
                if m.sender == WORK]
    held = board(monkeypatch, capsys)["held_replies"]
    assert [(h["task_id"], h["epoch"], h["reply_to"], h["session_id"]) for h in held] == [(tid, 1, hid, WORK)]
    assert held[0]["body"] == "late result"  # the dispatcher reviews the held text itself
    assert tasks.get(conn, tid).note is None


def test_late_reply_via_python_mcp_is_held_once(conn, monkeypatch, capsys):
    tid, hid, _ = reassigned(conn, monkeypatch, capsys)
    for _ in range(2):
        out = mcp("send", to=f"session:{DISP}", reply_to=hid, body="late result", session=WORK)
        assert "epoch 2" in out, out
    assert replies_from(conn, WORK) == []
    held = board(monkeypatch, capsys)["held_replies"]
    assert [(h["task_id"], h["epoch"], h["reply_to"], h["session_id"]) for h in held] == [(tid, 1, hid, WORK)]


def native_mcp(native_dir, tmp_path, *calls: tuple[str, dict]) -> list[str]:
    """Run the Rust stoner-mcp on the ledger the test seeded: one result text per tools/call."""
    from tests.test_native_compare import base_env
    env = base_env(tmp_path, STONER_LANG="en", STONER_DB=os.environ["STONER_DB"])
    (tmp_path / "home/.stoner").mkdir(parents=True, exist_ok=True)
    reqs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"}]
    reqs += [{"jsonrpc": "2.0", "id": i + 2, "method": "tools/call", "params": {"name": name, "arguments": args}}
             for i, (name, args) in enumerate(calls)]
    r = subprocess.run([str(native_dir / "stoner-mcp")], input="".join(json.dumps(x) + "\n" for x in reqs),
                       capture_output=True, text=True, env=env, cwd=tmp_path, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    by_id = {}
    for line in r.stdout.splitlines():
        resp = json.loads(line)
        if resp.get("id", 1) != 1:
            body = resp.get("result") or resp.get("error") or {}
            by_id[resp["id"]] = "".join(c.get("text", "") for c in body.get("content", [])) or body.get("message", "")
    return [by_id.get(i + 2, "") for i in range(len(calls))]


def test_late_reply_via_native_mcp_is_held_once(conn, monkeypatch, capsys, native_dir, tmp_path):
    tid, hid, _ = reassigned(conn, monkeypatch, capsys)
    send = ("send", {"to": f"session:{DISP}", "reply_to": hid, "body": "late result", "session": WORK})
    outs = native_mcp(native_dir, tmp_path, send, send)
    assert all("epoch 2" in out for out in outs), outs
    assert replies_from(conn, WORK) == []
    held = board(monkeypatch, capsys)["held_replies"]
    assert [(h["task_id"], h["epoch"], h["reply_to"], h["session_id"]) for h in held] == [(tid, 1, hid, WORK)]


def test_delivery_metadata_names_task_and_epoch(conn, monkeypatch, capsys):
    src = channel_request(conn)
    hid = handoff(conn, src)
    tid = only(conn).id
    with conn:
        mailbox.mark_delivered(conn, [hid], WORK, "test", NOW - 400)
    code, out = run(monkeypatch, capsys, WORK, "inbox")
    assert code == 0 and f"task #{tid}" in out and "epoch 1" in out, out
    out = mcp("inbox", session=WORK)
    assert f"task #{tid}" in out and "epoch 1" in out, out


def test_native_mcp_inbox_names_task_and_epoch(conn, native_dir, tmp_path):
    """The Rust stoner-mcp answers inbox itself (no Python hand-off), so it must carry the metadata too."""
    src = channel_request(conn)
    hid = handoff(conn, src)
    tid = only(conn).id
    with conn:
        mailbox.mark_delivered(conn, [hid], WORK, "test", NOW - 400)
    [out] = native_mcp(native_dir, tmp_path, ("inbox", {"session": WORK}))
    assert hid in out, out  # the handoff itself is listed, so a miss below is the metadata
    assert f"task #{tid}" in out and "epoch 1" in out, out


def test_ambiguous_legacy_ack_is_refused(conn, monkeypatch, capsys):
    """Two legacy tasks (no assignment rows) share one handoff: the ACK cannot infer an epoch, so nothing moves."""
    with conn:
        hid = mailbox.send(conn, kind="handoff", sender="user", to_type="session", to_value=WORK, body="legacy",
                           now=NOW - 400)
        for title in ("first", "second"):
            conn.execute("INSERT INTO task (handoff_id, title, owner, state, created_at, updated_at) "
                         "VALUES (?, ?, ?, 'working', ?, ?)", (hid, title, WORK, NOW - 400, NOW - 400))
        conn.execute("DELETE FROM assignment")
    code, out = run(monkeypatch, capsys, WORK, "ack", hid, "--state", "completed")
    assert code != 0, out
    assert [r[0] for r in conn.execute("SELECT state FROM task ORDER BY id")] == ["working", "working"]


def test_racing_rehandoffs_leave_one_active_assignment(conn):
    src = channel_request(conn)
    handoff(conn, src)
    tid = only(conn).id
    trust_dispatcher(conn)  # once, before the race: the racing handoffs only read it
    gate = threading.Barrier(2)
    errors = []

    def race(to):
        try:
            with closing(store.connect()) as mine:
                gate.wait()
                handoff(mine, src, to=to, now=NOW - 300, reassign=True)
        except Exception as e:  # noqa: BLE001 - surfaced below
            errors.append(e)

    threads = [threading.Thread(target=race, args=(to,)) for to in (OTHER, THIRD)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(30)
    assert not errors, errors
    rows = history(conn, tid)
    assert [e for e, *_ in rows] == [1, 2, 3]
    task = only(conn)
    assert active(conn, tid) == [(3, task.owner, task.handoff_id)]
    with pytest.raises(sqlite3.IntegrityError):  # the store itself refuses a second active row
        with conn:
            conn.execute("INSERT INTO assignment (task_id, epoch, session_id, assigned_at) VALUES (?, 9, ?, ?)",
                         (tid, WORK, NOW))


# ---------------------------------------------------------------- ambiguously bound reply_to (assignment.py)

def followup(conn, to, *refs, now=NOW - 100) -> str:
    """A dispatcher event about a task: not a handoff, bound to the task only through its refs."""
    with conn:
        return mailbox.send(conn, kind="event", sender=DISP, to_type="session", to_value=to, body="any update?",
                            now=now, refs=[f"#{r}" for r in refs])


def test_late_reply_to_a_task_followup_is_held(conn, monkeypatch, capsys):
    tid, hid, _ = reassigned(conn, monkeypatch, capsys)
    note = followup(conn, WORK, hid)
    code, out = run(monkeypatch, capsys, WORK, "send", "--reply", note, "still on it")
    assert code != 0 and "epoch 2" in out, out
    assert replies_from(conn, WORK) == []
    held = board(monkeypatch, capsys)["held_replies"]
    assert [(h["task_id"], h["epoch"], h["reply_to"], h["body"]) for h in held] == [(tid, 1, note, "still on it")]


def test_followup_reply_from_current_or_unassigned_session_is_mail(conn, monkeypatch, capsys):
    tid, _, hid2 = reassigned(conn, monkeypatch, capsys)
    for who in (OTHER, THIRD):  # the current assignment, and a session that never held this task
        note = followup(conn, who, hid2)
        code, out = run(monkeypatch, capsys, who, "send", "--reply", note, "ack")
        assert code == 0, out
        assert [r[1:] for r in replies_from(conn, who)] == [(DISP, note)]
    assert board(monkeypatch, capsys)["held_replies"] == []
    assert tasks.get(conn, tid).note is None  # a follow-up reply is mail, not the task's reply


def test_reply_bound_to_two_tasks_is_mail_while_current_in_both(conn, monkeypatch, capsys):
    first = handoff(conn, channel_request(conn, "first job"))
    second = handoff(conn, channel_request(conn, "second job", now=NOW - 550))
    note = followup(conn, WORK, first, second)  # the dispatcher asks one worker about both of its tasks
    code, out = run(monkeypatch, capsys, WORK, "send", "--reply", note, "both on track")
    assert code == 0, out
    assert [r[1:] for r in replies_from(conn, WORK)] == [(DISP, note)]


def test_reply_bound_to_two_tasks_is_refused_once_one_moved_on(conn, monkeypatch, capsys):
    first = handoff(conn, channel_request(conn, "first job"))
    src2 = channel_request(conn, "second job", now=NOW - 550)
    second = handoff(conn, src2)
    note = followup(conn, WORK, first, second)
    handoff(conn, src2, to=OTHER, now=NOW - 50, reassign=True)  # task #2 moves to OTHER after the follow-up
    code, out = run(monkeypatch, capsys, WORK, "send", "--reply", note, "which one?")
    assert code != 0 and "#1" in out and "#2" in out, out
    assert replies_from(conn, WORK) == []
    assert board(monkeypatch, capsys)["held_replies"] == []


def test_late_replies_with_different_text_are_each_held(conn, monkeypatch, capsys):
    tid, hid, _ = reassigned(conn, monkeypatch, capsys)
    for body in ("progress 50%", "FINAL RESULT", "FINAL RESULT"):  # a resend of the same text adds nothing
        code, out = run(monkeypatch, capsys, WORK, "send", "--reply", hid, body)
        assert code != 0 and "epoch 2" in out, out
    held = board(monkeypatch, capsys)["held_replies"]
    assert [(h["task_id"], h["epoch"], h["reply_to"], h["body"]) for h in held] == [
        (tid, 1, hid, "progress 50%"), (tid, 1, hid, "FINAL RESULT")]


def test_two_hop_followup_reply_stays_mail(conn, monkeypatch, capsys):
    """Binding is one hop: a follow-up of a follow-up is not task-linked, even from a superseded session."""
    _, hid, _ = reassigned(conn, monkeypatch, capsys)
    first = followup(conn, WORK, hid)
    second = followup(conn, WORK, first, now=NOW - 50)
    code, out = run(monkeypatch, capsys, WORK, "send", "--reply", second, "fyi")
    assert code == 0, out
    assert [r[1:] for r in replies_from(conn, WORK)] == [(DISP, second)]
    assert board(monkeypatch, capsys)["held_replies"] == []


def test_followup_naming_no_task_handoff_stays_mail(conn, monkeypatch, capsys):
    reassigned(conn, monkeypatch, capsys)
    with conn:
        unrelated = mailbox.send(conn, kind="event", sender=DISP, to_type="session", to_value=WORK, body="note",
                                 now=NOW - 80)
    note = followup(conn, WORK, unrelated, now=NOW - 50)
    code, out = run(monkeypatch, capsys, WORK, "send", "--reply", note, "ok")
    assert code == 0, out
    assert [r[1:] for r in replies_from(conn, WORK)] == [(DISP, note)]
    assert board(monkeypatch, capsys)["held_replies"] == []


def test_legacy_handoff_shared_by_two_tasks_refuses_the_reply(conn, monkeypatch, capsys):
    with conn:
        # a session sender, so the reply has somewhere to go and only the binding can refuse it
        hid = mailbox.send(conn, kind="handoff", sender=THIRD, to_type="session", to_value=WORK, body="legacy",
                           now=NOW - 400)
        for title in ("first", "second"):
            conn.execute("INSERT INTO task (handoff_id, title, owner, state, created_at, updated_at) "
                         "VALUES (?, ?, ?, 'working', ?, ?)", (hid, title, WORK, NOW - 400, NOW - 400))
        conn.execute("DELETE FROM assignment")
    code, out = run(monkeypatch, capsys, WORK, "send", "--reply", hid, "done")
    assert code != 0 and "#1" in out and "#2" in out, out
    assert replies_from(conn, WORK) == []
    assert [r[0] for r in conn.execute("SELECT note FROM task ORDER BY id")] == [None, None]
