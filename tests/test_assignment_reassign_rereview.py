"""PR #154 re-review (.brief/stoner-review-154-20261205.md, 재리뷰 · a34d083), reproduced first.

1. A failed Codex launch stays failed after the next Codex launch purges its expired reservation row.
2. Process lineage (the proof behind --reassign, and the pid the hook records) never runs a `ps` found on the
   caller's PATH.
3. The current-dispatcher check runs inside the write transaction that stores the message and moves the task.
"""
import os
import stat

from stoner import assignment, hook, ingress, mailbox, store
from tests.test_assignment_lease_cli import DISP, NOW, OTHER, WORK, conn, handoff  # noqa: F401
from tests.test_assignment_parallel_handoff import task_of
from tests.test_assignment_reassign_review import launch, owned, started  # noqa: F401
from tests.test_assignment_fencing_cli import run, trust_dispatcher


def test_failed_codex_launch_stays_failed_after_the_reservation_is_purged(conn, monkeypatch, tmp_path):  # noqa: F811
    src, mid = launch(conn, monkeypatch, tmp_path, "codex")
    later = NOW + store.CODEX_LAUNCH_TTL + 1  # the reservation ran out unclaimed: the launch failed
    with conn:  # an unrelated Codex launch afterwards purges every expired reservation row
        store.reserve_codex_launch(conn, "unrelated-launch", str(tmp_path), later)
    assert conn.execute("SELECT COUNT(*) FROM codex_launch WHERE launch_id != 'unrelated-launch'").fetchone()[0] == 0
    other = handoff(conn, src, to=OTHER, now=later)
    assert task_of(conn, mid) is None and owned(conn, other) == [(OTHER, other)]


def fake_ps(tmp_path, monkeypatch, prints: str):  # noqa: F811
    """A `ps` first on PATH that records being run and prints `prints`."""
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    marker = tmp_path / "fake-ps-ran"
    script = bin_dir / "ps"
    script.write_text(f"#!/bin/sh\ntouch '{marker}'\necho '{prints}'\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ.get('PATH', '')}")
    return marker


def test_lineage_ignores_a_ps_on_the_callers_path(conn, monkeypatch, capsys, tmp_path):  # noqa: F811
    src, first = started(conn, monkeypatch, capsys)
    trust_dispatcher(conn)
    with conn:  # a dispatcher process that is not this process or any of its parents
        conn.execute("UPDATE agent_session SET pid = 424242 WHERE session_id = ?", (DISP,))
    marker = fake_ps(tmp_path, monkeypatch, "424242")  # a planted ps claims that process is our parent
    code, out = run(monkeypatch, capsys, DISP, "send", "--to", f"session:{OTHER}", "--kind", "handoff",
                    "--ref", f"#{src}", "--reassign", "take it")
    assert code != 0 and "--reassign" in out, out
    assert owned(conn, first) == [(WORK, first)]
    assert not marker.exists(), "the reassign check ran a ps from PATH"


def test_hook_agent_pid_ignores_a_ps_on_the_path(monkeypatch, tmp_path):
    marker = fake_ps(tmp_path, monkeypatch, "1 claude")
    hook.agent_pid("claude")
    assert not marker.exists(), "the hook ran a ps from PATH to record the agent pid"


def test_dispatcher_role_is_checked_inside_the_write_transaction(conn, monkeypatch, capsys):  # noqa: F811
    src, first = started(conn, monkeypatch, capsys)
    trust_dispatcher(conn)
    seen = []
    real = ingress.is_active_dispatcher

    def watched(c, sid, *a, **kw):
        seen.append(c.in_transaction)
        return real(c, sid, *a, **kw)

    monkeypatch.setattr(ingress, "is_active_dispatcher", watched)
    with conn:
        second = mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=OTHER, body="x",
                              now=NOW, refs=[f"#{src}"], reassign=True)
    assert seen and all(seen), f"role check outside the write transaction: {seen}"
    assert owned(conn, second) == [(OTHER, second)]
    assert assignment.latest(conn, task_of(conn, second).id)[0] == 2
