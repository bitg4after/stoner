"""PR #154 review (.brief/stoner-review-154-20261205.md): the four required fixes, reproduced first.

1. A worker stoner launched (`send --to new`) holds its task live before its first SessionStart: the launch record
   and the lease protect it. Only a failed launch (an expired Codex reservation), a closed tab or an expired lease
   frees it.
2. `reassign` is checked where the ledger changes (mailbox.send, shared by CLI and MCP): the sender must be the
   current dispatcher, and the calling process must run under that dispatcher's agent process. When this cannot
   be confirmed, the send is refused and the old owner keeps the task.
3. `reassign` needs one recipient session. Any other address is refused with no message and no ownership change.
4. `--to new` outside the work root (an S9 approval card) together with `--reassign` is refused before a card exists.
"""
import os

import pytest

from stoner import assignment, ingress, mailbox, store
from tests.test_assignment_lease_cli import (  # noqa: F401
    DISP, NOW, OTHER, WORK, channel_request, conn, handoff, run,
)
from tests.test_assignment_parallel_handoff import task_of


def trust(conn, pid=None):  # noqa: F811
    """Make DISP the current dispatcher, its agent process this test process (or `pid`)."""
    with conn:
        ingress.assign(conn, DISP, NOW - 900)
        conn.execute("UPDATE agent_session SET pid = ? WHERE session_id = ?", (pid or os.getpid(), DISP))


def owned(conn, hid):  # noqa: F811
    task = task_of(conn, hid)
    return task and [(s, h) for _, s, h, ended in conn.execute(
        "SELECT epoch, session_id, handoff_id, ended_at FROM assignment WHERE task_id = ?", (task.id,)) if not ended]


def messages(conn):  # noqa: F811
    return conn.execute("SELECT COUNT(*) FROM message").fetchone()[0]


# ---------------------------------------------------------------- 1. before the first SessionStart

def launch(conn, monkeypatch, tmp_path, engine):  # noqa: F811
    with conn:
        ingress.assign(conn, DISP, NOW - 90)
        store.set_setting(conn, "dispatcher_command", "preset:tmux")
    monkeypatch.setenv("STONER_ROOT", str(tmp_path))
    monkeypatch.setattr(ingress, "spawn", lambda *args, **kwargs: None)
    src = channel_request(conn)
    mid, _ = ingress.handoff_new(conn, DISP, str(tmp_path), "first independent task", NOW, refs=[src], engine=engine)
    return src, mid


@pytest.mark.parametrize("engine", ["claude", "codex"])
def test_fresh_launch_keeps_its_task_before_the_first_hook(conn, monkeypatch, tmp_path, engine):  # noqa: F811
    src, mid = launch(conn, monkeypatch, tmp_path, engine)
    sid = task_of(conn, mid).owner
    assert not store.session_exists(conn, sid)  # no SessionStart yet
    other = handoff(conn, src, to=OTHER, now=NOW + 1)
    assert owned(conn, mid) == [(sid, mid)], "launched worker lost its handoff before SessionStart"
    assert task_of(conn, other).owner == OTHER


def test_failed_codex_launch_frees_the_task(conn, monkeypatch, tmp_path):  # noqa: F811
    src, mid = launch(conn, monkeypatch, tmp_path, "codex")
    with conn:  # the reservation ran out and no Codex session ever claimed it
        conn.execute("UPDATE codex_launch SET expires_at = ?", (NOW - 1,))
    other = handoff(conn, src, to=OTHER, now=NOW + 1)
    assert task_of(conn, mid) is None and owned(conn, other) == [(OTHER, other)]


def test_closed_launch_tab_frees_the_task(conn, monkeypatch, tmp_path):  # noqa: F811
    src, mid = launch(conn, monkeypatch, tmp_path, "claude")
    with conn:
        conn.execute("UPDATE spawned_work SET closed_at = ?", (NOW,))
    other = handoff(conn, src, to=OTHER, now=NOW + 1)
    assert task_of(conn, mid) is None and owned(conn, other) == [(OTHER, other)]


# ---------------------------------------------------------------- 2. who may reassign

def started(conn, monkeypatch, capsys):  # noqa: F811
    src = channel_request(conn)
    first = handoff(conn, src)
    assert run(monkeypatch, capsys, WORK, "ack", first, "--state", "accepted")[0] == 0
    return src, first


def test_worker_posing_as_dispatcher_cannot_reassign(conn, monkeypatch, capsys):  # noqa: F811
    src, first = started(conn, monkeypatch, capsys)
    trust(conn, pid=1)  # the dispatcher's agent process is not an ancestor of this caller
    before = messages(conn)
    code, out = run(monkeypatch, capsys, DISP, "send", "--to", f"session:{OTHER}", "--kind", "handoff",
                    "--ref", f"#{src}", "--from", DISP, "--reassign", "take it")
    assert code != 0 and "--reassign" in out, out
    assert messages(conn) == before and owned(conn, first) == [(WORK, first)]


def test_replaced_dispatcher_cannot_reassign(conn, monkeypatch, capsys):  # noqa: F811
    src, first = started(conn, monkeypatch, capsys)
    trust(conn)
    with conn:
        ingress.assign(conn, OTHER, NOW - 10)  # a newer dispatcher took the role
    with pytest.raises(ValueError, match="--reassign"):
        with conn:
            mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=OTHER, body="x", now=NOW,
                         refs=[f"#{src}"], reassign=True)
    assert owned(conn, first) == [(WORK, first)]


def test_codex_dispatcher_cannot_be_confirmed_so_reassign_is_refused(conn, monkeypatch, capsys):  # noqa: F811
    src, first = started(conn, monkeypatch, capsys)
    trust(conn)
    with conn:  # Codex sessions share the app-server process: its pid says nothing about the caller
        conn.execute("UPDATE agent_session SET agent = 'codex' WHERE session_id = ?", (DISP,))
    with pytest.raises(ValueError, match="--reassign"):
        with conn:
            mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=OTHER, body="x", now=NOW,
                         refs=[f"#{src}"], reassign=True)
    assert owned(conn, first) == [(WORK, first)]


def test_trusted_dispatcher_reassigns(conn, monkeypatch, capsys):  # noqa: F811
    src, first = started(conn, monkeypatch, capsys)
    trust(conn)
    code, out = run(monkeypatch, capsys, DISP, "send", "--to", f"session:{OTHER}", "--kind", "handoff",
                    "--ref", f"#{src}", "--reassign", "take it")
    assert code == 0, out
    second = out.split()[0]
    assert task_of(conn, first) is None and owned(conn, second) == [(OTHER, second)]


# ---------------------------------------------------------------- 3. one recipient session

@pytest.mark.parametrize("to", ["worktree:/tmp", "agent:claude", "broadcast"])
def test_reassign_to_anything_but_one_known_session_is_refused(conn, monkeypatch, capsys, to):  # noqa: F811
    src, first = started(conn, monkeypatch, capsys)
    trust(conn)
    before = messages(conn)
    code, out = run(monkeypatch, capsys, DISP, "send", "--to", to, "--kind", "handoff", "--ref", f"#{src}",
                    "--reassign", "take it")
    assert code != 0 and "--reassign" in out, out
    assert messages(conn) == before and owned(conn, first) == [(WORK, first)]
    assert assignment.latest(conn, task_of(conn, first).id)[0] == 1
