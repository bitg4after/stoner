"""A real user approves a new process, never the running app server."""
import fcntl
import os
import sys
from pathlib import Path

import pytest

from stoner import cli, guard_exception, hook, mailbox, proc, store
from stoner import dispatcher_resume as resume

SID = "018dc7ba-c0de-7000-b000-123456789abc"
OTHER = "018dc7ba-c0de-7000-b000-123456789abd"
PID = os.getpid()


@pytest.fixture
def db(monkeypatch):
    conn = store.connect()
    with conn:
        store.insert_session(conn, SID, "codex", None, [], os.getcwd(), 888888, 1)
        store.insert_session(conn, OTHER, "codex", None, [], os.getcwd(), None, 1)
        conn.execute("UPDATE agent_session SET ended_at=2 WHERE session_id=?", (SID,))
        conn.execute("INSERT INTO session_role VALUES ('dispatcher',?,3,NULL)", (SID,))
    monkeypatch.setattr(guard_exception, "blocker", lambda: None)
    monkeypatch.setattr(guard_exception, "confirm", lambda *_: True)
    monkeypatch.setattr(resume, "_binary", lambda: Path("/test/codex"))
    monkeypatch.setattr(resume, "_home", lambda: Path.home() / ".codex")
    monkeypatch.setattr(resume, "_observed", lambda *a: True)
    monkeypatch.setattr(proc, "start_id", lambda pid: "new" if pid == PID else None)
    monkeypatch.setattr(hook, "agent_pid", lambda agent: PID)
    monkeypatch.setattr(mailbox, "_ancestors", lambda pid: {PID: "new"})
    monkeypatch.setenv("CODEX_THREAD_ID", SID)
    monkeypatch.delenv("STONER_LAUNCH_ID", raising=False)
    return conn


def start(conn, monkeypatch):
    class Executed(Exception):
        pass

    def fake_exec(binary, args, env):
        assert args == [str(binary), "resume", SID]
        assert "STONER_LAUNCH_ID" not in env
        monkeypatch.setenv(resume.ENV, env[resume.ENV])
        raise Executed

    monkeypatch.setattr(os, "execve", fake_exec)
    with pytest.raises(Executed):
        resume.run(conn)


def claim(conn):
    with conn:
        store.revive_session(conn, SID, PID)
        return resume.claim(conn, SID, os.getcwd(), resume.time.time())


def test_only_ordinary_handoff(db, monkeypatch):
    start(db, monkeypatch)
    assert not resume.verified(db, SID, OTHER)
    assert claim(db)
    assert not claim(db)
    assert not mailbox.codex_cli_sender_verified(db, SID)
    assert not mailbox.sender_verified(db, SID)
    monkeypatch.setattr(sys, "argv", ["stoner", "send", "--from", SID, "--kind", "handoff",
                                    "--to", "session:" + OTHER, "check status"])
    cli.main()
    mid, = db.execute("SELECT id FROM message WHERE body='check status'").fetchone()
    assert mailbox.assignment_mark(db, "handoff", SID, mid)
    assert not db.execute("SELECT * FROM codex_launch").fetchall()
    assert not db.execute("SELECT * FROM handoff_scope").fetchall()
    with db:
        db.execute("UPDATE session_role SET assigned_at=4")
    assert not resume.verified(db, SID, OTHER)


@pytest.mark.parametrize("fail", ["terminal", "decline", "live", "unknown", "race"])
def test_closed_before_launch(db, monkeypatch, fail):
    def confirm(*args):
        if fail == "race":
            with db:
                db.execute("UPDATE session_role SET assigned_at=5")
        return fail != "decline"

    monkeypatch.setattr(guard_exception, "confirm", confirm)
    if fail == "terminal":
        monkeypatch.setattr(guard_exception, "blocker", lambda: "agent")
    if fail == "live":
        db.execute("UPDATE agent_session SET ended_at=NULL")
    if fail == "unknown":
        monkeypatch.setattr(resume, "_observed", lambda *a: False)
    monkeypatch.setattr(os, "execve", lambda *a: pytest.fail("executed"))
    with pytest.raises(ValueError):
        resume.run(db)
    assert not db.execute("SELECT * FROM dispatcher_resume").fetchall()


@pytest.mark.parametrize("fail", ["pid", "thread", "nonce", "role", "writer", "wrong_sid", "expired"])
def test_fail_closed(db, monkeypatch, fail):
    start(db, monkeypatch)
    if fail == "expired":
        db.execute("UPDATE dispatcher_resume SET expires_at=1")
        assert not claim(db)
        return
    assert claim(db)
    if fail == "pid":
        monkeypatch.setattr(proc, "start_id", lambda pid: "recycled")
    if fail == "thread":
        monkeypatch.setenv("CODEX_THREAD_ID", OTHER)
    if fail == "nonce":
        monkeypatch.setenv(resume.ENV, "replayed")
    if fail == "role":
        db.execute("DELETE FROM session_role")
    if fail == "writer":
        monkeypatch.setattr(resume, "_observed", lambda *a: False)
    assert not resume.verified(db, OTHER if fail == "wrong_sid" else SID, OTHER)


@pytest.mark.parametrize("source,accepted", [("resume", True), ("startup", False), ("clear", False)])
def test_only_explicit_resume_hook(db, monkeypatch, source, accepted):
    start(db, monkeypatch)
    hook.handle("codex", {"session_id": SID, "hook_event_name": "SessionStart",
                          "cwd": os.getcwd(), "source": source}, resume.time.time())
    assert resume.verified(db, SID, OTHER) == accepted


def test_launch_conflict_and_exec_failure(db, monkeypatch):
    start(db, monkeypatch)
    with pytest.raises(ValueError):
        resume.run(db)
    with db:
        db.execute("DELETE FROM dispatcher_resume")
    monkeypatch.setattr(os, "execve", lambda *a: (_ for _ in ()).throw(OSError("exec failed")))
    with pytest.raises(OSError):
        resume.run(db)
    assert not db.execute("SELECT * FROM dispatcher_resume").fetchall()
    assert db.execute("SELECT session_id FROM session_role").fetchone() == (SID,)


def test_lock_ownership_requires_exclusive_and_unambiguous_snapshot(tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(resume, "_home", lambda: tmp_path)
    monkeypatch.setattr(resume.ctypes, "CDLL", lambda *_: SimpleNamespace(proc_pidpath=path))
    binary = Path("/test/codex")

    def path(pid, buf, size):
        buf.value = os.fsencode(binary)
        return len(buf.value)

    lock = tmp_path / "thread-writer-locks" / f"{SID}.lock"
    lock.parent.mkdir()
    me = f"p{PID}\0u{os.getuid()}\0\nf3\0"
    record = f"n{lock}\0\n"
    scan = SimpleNamespace(returncode=0, stderr=b"", stdout=me.encode())
    monkeypatch.setattr(resume.subprocess, "run", lambda *a, **kw: scan)
    assert resume._observed(SID, None, binary)
    with lock.open("w") as f:
        scan.stdout = (me + record).encode()
        assert not resume._observed(SID, PID, binary)
        fcntl.flock(f, fcntl.LOCK_EX)
        assert resume._observed(SID, PID, binary)
        assert not resume._observed(SID, None, binary)
        assert not resume._observed(SID, PID, Path("/other"))
        scan.stdout = (me + record + record.replace(SID, OTHER)).encode()
        assert not resume._observed(SID, PID, binary)
        scan.stdout = (me + record + "p1122\0" + record).encode()
        assert not resume._observed(SID, PID, binary)
        scan.stdout = (me + record).encode()
        scan.stderr = b"incomplete scan"
        assert not resume._observed(SID, PID, binary)


def test_failed_observation_creates_no_assignment(db, monkeypatch):
    start(db, monkeypatch)
    assert claim(db)
    monkeypatch.setattr(resume, "_observed", lambda *a: False)
    monkeypatch.setattr(sys, "argv", ["stoner", "send", "--from", SID, "--kind", "handoff",
                                    "--to", "session:" + OTHER, "check status"])
    with pytest.raises(SystemExit):
        cli.main()
    assert not db.execute("SELECT * FROM task").fetchall()
    assert not db.execute("SELECT * FROM message").fetchall()


def test_nested_agent_cannot_use_parent_dispatch(db, monkeypatch):
    start(db, monkeypatch)
    assert claim(db)
    with db:
        db.execute("UPDATE agent_session SET pid=7, pid_start_id='worker' WHERE session_id=?", (OTHER,))
    monkeypatch.setattr(mailbox, "_ancestors", lambda pid: {7: "worker", PID: "new"})
    assert not resume.verified(db, SID, OTHER)


def test_session_end_and_role_change_revoke(db, monkeypatch):
    start(db, monkeypatch)
    assert claim(db)
    with db:
        db.execute("UPDATE agent_session SET ended_at=42 WHERE session_id=?", (SID,))
    assert not db.execute("SELECT 1 FROM dispatcher_resume").fetchall()


def test_native_hook_delegates_resume_binding(native_dir, tmp_path):
    import json
    import subprocess
    conn = store.connect()
    with conn:
        store.insert_session(conn, SID, "codex", None, [], str(tmp_path), PID, 1)
    conn.close()
    fallback = tmp_path / "python"
    fallback.write_text("#!/bin/sh\ncat >/dev/null\necho delegated\n")
    fallback.chmod(0o755)
    event = {"hook_event_name": "SessionStart", "session_id": SID, "cwd": str(tmp_path), "source": "resume"}
    env = dict(os.environ, STONER_PYTHON=str(fallback), STONER_DISPATCH_RESUME="only-test")
    env.pop("STONER_LAUNCH_ID", None)
    result = subprocess.run([native_dir / "stoner-hook", "codex"], input=json.dumps(event), text=True,
                            capture_output=True, env=env, timeout=8)
    assert "delegated" in result.stdout


def test_resume_detail_preserves_target_and_goal(db, monkeypatch):
    from stoner import goals, top

    monkeypatch.setenv("STONER_LANG", "en")
    with db:
        goals.add(db, "demo", "Keep me", "2030-01-01", ["first", "second"], 1)
        goals.check(db, "demo", 1, "already done", 2)
        db.execute("INSERT INTO session_role VALUES ('goal:demo',?,3,NULL)", (SID,))

    def snapshot():
        return [db.execute("SELECT * FROM " + table).fetchall() for table in ("goal", "goal_key_result", "session_role")]

    def detail():
        lines = top.detail(db, "session", SID, 10, "/r", cols=39)[1]
        return [line.text if isinstance(line, top.Item) else line for line in lines]

    original = snapshot()
    stopped = detail()
    assert SID in stopped and os.getcwd() in "".join(stopped)
    assert "stoner resume-dispatcher" in stopped
    start(db, monkeypatch)
    assert claim(db)
    assert "Resume recorded" in " ".join(detail())
    assert "stoner resume-dispatcher" not in detail()
    assert snapshot() == original
    assert resume.verified(db, SID, OTHER)
    with db:
        db.execute("DELETE FROM session_role WHERE role='dispatcher'")
    assert not resume.verified(db, SID, OTHER)
    assert "Codex · dispatcher" not in detail()


@pytest.mark.parametrize("cols", [29, 31, 35, 36])
def test_narrow_dispatcher_id_keeps_full_target(db, cols):
    from stoner import top

    _, lines = top.detail(db, "session", SID, 10, "/r", cols=cols)
    parts = lines[:(len(SID) + cols - 1) // cols]
    assert all(isinstance(item, top.Item) and item.kind == "session" and item.ref == SID for item in parts)
    assert all(top.width(item.text) <= cols for item in parts)
    assert "".join(item.text for item in parts) == SID
