"""Two dispatcher handoffs citing the same channel request are separate jobs, not a reassignment.

Incident 2026-12-05 12:55: the dispatcher cited one user approval (`refs=[#<telegram msg>]`) in two handoffs a few
seconds apart — a bug fix to one worker and an unrelated "restart the tabs" job to another. tasks.on_send folded both
into the task keyed by that source_id, so the second handoff opened epoch 2 for the second worker and the first
worker (still alive, mid-work) had its replies held and its completed ACK refused. Every later handoff citing the
same approval took the task again (epoch 3 went to a reviewer at 13:39).

These tests pin the wanted contract: a second handoff for the same source to a different session while the
current assignment is live (accepted, not finished, lease not expired) starts its own task. Taking the job away
from a live session needs an explicit dispatcher intent (see .brief/stoner-m1c-reassign-anomaly.md).
"""
from stoner import mailbox, tasks
from tests.test_assignment_fencing_cli import (  # noqa: F401
    DISP, NOW, OTHER, WORK, active, board, channel_request, conn, mcp, native_mcp, replies_from, run,
    trust_dispatcher,
)


def cite(conn, source, to, subject, now):  # noqa: F811
    with conn:
        return mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=to, body="do it",
                            now=now, subject=subject, refs=[f"#{source}"])


def task_of(conn, hid):  # noqa: F811
    row = conn.execute("SELECT id FROM task WHERE handoff_id = ?", (hid,)).fetchone()
    return tasks.get(conn, row[0]) if row else None


def parallel(conn, monkeypatch, capsys):  # noqa: F811
    src = channel_request(conn, text="1 진행")
    fix = cite(conn, src, WORK, "bug fix (approved by user)", NOW - 500)
    code, out = run(monkeypatch, capsys, WORK, "ack", fix, "--state", "accepted")
    assert code == 0, out
    restart = cite(conn, src, OTHER, "restart the tabs (approved by user)", NOW - 490)
    return src, fix, restart


def test_live_worker_keeps_its_task_when_the_same_approval_is_cited_again(conn, monkeypatch, capsys):  # noqa: F811
    _, fix, restart = parallel(conn, monkeypatch, capsys)
    mine = task_of(conn, fix)
    assert mine is not None and mine.owner == WORK, mine
    assert [(s, h) for _, s, h in active(conn, mine.id)] == [(WORK, fix)]
    theirs = task_of(conn, restart)
    assert theirs is not None and theirs.id != mine.id and theirs.owner == OTHER, theirs


def test_live_worker_reply_and_completion_are_not_held(conn, monkeypatch, capsys):  # noqa: F811
    _, fix, restart = parallel(conn, monkeypatch, capsys)
    code, out = run(monkeypatch, capsys, WORK, "send", "--reply", fix, "done, HEAD abc123")
    assert code == 0, out
    assert [r[1:] for r in replies_from(conn, WORK)] == [(DISP, fix)]
    code, out = run(monkeypatch, capsys, WORK, "ack", fix, "--state", "completed")
    assert code == 0, out
    assert board(monkeypatch, capsys)["held_replies"] == []
    assert task_of(conn, fix).state == "done"
    # The other job is untouched by the first one finishing.
    assert task_of(conn, restart).state == "working"


def test_explicit_reassign_takes_the_task_from_a_live_worker(conn, monkeypatch, capsys):  # noqa: F811
    src = channel_request(conn)
    first = cite(conn, src, WORK, "release script", NOW - 500)
    assert run(monkeypatch, capsys, WORK, "ack", first, "--state", "accepted")[0] == 0
    trust_dispatcher(conn)
    code, out = run(monkeypatch, capsys, DISP, "send", "--to", f"session:{OTHER}", "--kind", "handoff",
                    "--ref", f"#{src}", "--subject", "release script", "--reassign", "take over")
    assert code == 0, out
    second = out.split()[0]
    task = task_of(conn, second)
    assert task is not None and task.owner == OTHER and task_of(conn, first) is None
    assert [(s, h) for _, s, h in active(conn, task.id)] == [(OTHER, second)]


def test_mcp_reassign_takes_the_task_from_a_live_worker(conn, monkeypatch, capsys):  # noqa: F811
    from stoner import mcp_server
    src = channel_request(conn)
    first = cite(conn, src, WORK, "release script", NOW - 500)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", DISP)
    trust_dispatcher(conn)
    out = mcp_server.call("send", {"to": f"session:{OTHER}", "kind": "handoff", "body": "take over",
                                   "refs": [f"#{src}"], "reassign": True, "session": DISP})
    second = next(w for w in out.replace(":", " ").split() if conn.execute(
        "SELECT 1 FROM message WHERE id = ?", (w.strip("#"),)).fetchone()).strip("#")
    assert task_of(conn, first) is None and task_of(conn, second).owner == OTHER


def test_reassign_is_refused_outside_a_handoff(conn, monkeypatch, capsys):  # noqa: F811
    code, out = run(monkeypatch, capsys, DISP, "send", "--to", f"session:{OTHER}", "--reassign", "fyi")
    assert code != 0 and "--reassign" in out, out


def test_ended_worker_task_moves_without_reassign(conn, monkeypatch, capsys):  # noqa: F811
    src = channel_request(conn)
    first = cite(conn, src, WORK, "release script", NOW - 500)
    with conn:
        conn.execute("UPDATE agent_session SET ended_at = ? WHERE session_id = ?", (NOW - 400, WORK))
    second = cite(conn, src, OTHER, "release script", NOW - 300)
    task = task_of(conn, second)
    assert task is not None and task.owner == OTHER and task_of(conn, first) is None
    assert [(e, s) for e, s, _ in active(conn, task.id)] == [(2, OTHER)]


def test_same_worker_rehandoff_keeps_one_task(conn, monkeypatch, capsys):  # noqa: F811
    src = channel_request(conn)
    cite(conn, src, WORK, "release script", NOW - 500)
    again = cite(conn, src, WORK, "release script, part 2", NOW - 300)
    assert conn.execute("SELECT COUNT(*) FROM task").fetchone()[0] == 1
    assert task_of(conn, again).owner == WORK


def follow_up_via_cli(conn, monkeypatch, capsys):  # noqa: F811
    """PR #281 review ②: `send --follow-up <task>` attaches; the receiving inbox says it is a follow-up of task #N."""
    from stoner import shared
    src = channel_request(conn)
    first = cite(conn, src, WORK, "release script", NOW - 500)
    tid = task_of(conn, first).id
    trust_dispatcher(conn)
    code, out = run(monkeypatch, capsys, DISP, "send", "--to", f"session:{WORK}", "--kind", "handoff",
                    "--follow-up", str(tid), "stop and wait for the user")
    assert code == 0, out
    hid = out.split()[0]
    assert task_of(conn, hid) is None and conn.execute("SELECT COUNT(*) FROM task").fetchone()[0] == 1
    assert conn.execute("SELECT task_id FROM task_followup WHERE message_id = ?", (hid,)).fetchone() == (tid,)
    with conn:
        mailbox.mark_delivered(conn, [hid], WORK, "test", NOW - 400)
    line = shared.text("mailbox.follow_up_line", id=tid)
    code, out = run(monkeypatch, capsys, WORK, "inbox")
    assert code == 0 and line in out and "epoch" not in out.split(hid)[1], out
    assert line in mcp("inbox", session=WORK)
    return hid, line


def test_cli_follow_up_joins_the_held_task_and_the_holder_sees_it(conn, monkeypatch, capsys):  # noqa: F811
    follow_up_via_cli(conn, monkeypatch, capsys)


def test_native_mcp_inbox_shows_the_follow_up_line(conn, monkeypatch, capsys, native_dir, tmp_path):  # noqa: F811
    hid, line = follow_up_via_cli(conn, monkeypatch, capsys)
    [out] = native_mcp(native_dir, tmp_path, ("inbox", {"session": WORK}))
    assert hid in out and line in out, out


def test_mcp_follow_up_joins_the_held_task(conn, monkeypatch, capsys):  # noqa: F811
    from stoner import mcp_server
    src = channel_request(conn)
    first = cite(conn, src, WORK, "release script", NOW - 500)
    tid = task_of(conn, first).id
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", DISP)
    trust_dispatcher(conn)
    mcp_server.call("send", {"to": f"session:{WORK}", "kind": "handoff", "body": "stop", "follow_up": tid,
                             "session": DISP})
    assert conn.execute("SELECT COUNT(*) FROM task_followup WHERE task_id = ?", (tid,)).fetchone() == (1,)
    assert conn.execute("SELECT COUNT(*) FROM task").fetchone()[0] == 1


def test_follow_up_is_refused_with_to_new_or_outside_a_handoff(conn, monkeypatch, capsys):  # noqa: F811
    code, out = run(monkeypatch, capsys, DISP, "send", "--to", f"session:{OTHER}", "--follow-up", "1", "fyi")
    assert code != 0 and "--follow-up" in out, out
    code, out = run(monkeypatch, capsys, DISP, "send", "--to", "new", "--kind", "handoff", "--follow-up", "1", "x")
    assert code != 0 and "--follow-up" in out, out
