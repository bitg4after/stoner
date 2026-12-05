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
    DISP, NOW, OTHER, WORK, active, board, channel_request, conn, replies_from, run,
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
