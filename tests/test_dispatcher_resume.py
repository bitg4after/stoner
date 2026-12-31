"""A real user approves a new process, never the running app server."""
import fcntl
import json
import os
import sys
from pathlib import Path

import pytest

from stoner import cli, guard_exception, hook, mailbox, proc, store
from stoner import dispatcher_resume as resume

SID = "018dc7ba-c0de-7000-b000-123456789abc"
OTHER = "018dc7ba-c0de-7000-b000-123456789abd"
PID = os.getpid()


def native_file(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xcf\xfa\xed\xfe")
    path.chmod(0o755)
    return path


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_standalone_and_homebrew_binaries(monkeypatch, tmp_path, agent):
    home = Path.home()
    brew = tmp_path / "brew"
    monkeypatch.setattr(resume, "BREW_PREFIXES", (brew,))
    (brew / "bin").mkdir(parents=True)
    if agent == "codex":
        root = home / ".codex/packages/standalone"
        native = native_file(root / "releases/0.180.0-aarch64-apple-darwin/bin/codex")
        (root / "current").symlink_to(native.parents[1])
        cask = native_file(brew / "Caskroom/codex/0.180.0/bin/codex")
    else:
        native = native_file(home / ".local/share/claude/versions/2.1.358")
        (home / ".local/bin").mkdir(parents=True)
        (home / ".local/bin/claude").symlink_to(native)
        cask = native_file(brew / "Caskroom/claude-code/2.1.358/claude")
    (brew / "bin" / agent).symlink_to(cask)
    assert resume._binary(agent) == native
    native.unlink()
    assert resume._binary(agent) == cask


@pytest.mark.parametrize("agent,relative", [
    ("codex", "@openai/codex/node_modules/@openai/codex-darwin-arm64/vendor/aarch64-apple-darwin/bin/codex"),
    ("claude", "@anthropic-ai/claude-code/bin/claude.exe"),
])
def test_npm_native_binary(monkeypatch, tmp_path, agent, relative):
    monkeypatch.setattr(resume, "BREW_PREFIXES", (tmp_path,))
    binary = native_file(tmp_path / "lib/node_modules" / relative)
    assert resume._binary(agent) == binary
    binary.write_text("#!/usr/bin/env node\n")
    with pytest.raises(ValueError, match=agent):
        resume._binary(agent)


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_no_path_shim_script_or_redirect(monkeypatch, tmp_path, agent):
    brew = tmp_path / "brew"
    monkeypatch.setattr(resume, "BREW_PREFIXES", (brew,))
    other = native_file(tmp_path / "untrusted" / agent)
    monkeypatch.setenv("PATH", str(other.parent))
    (brew / "bin").mkdir(parents=True)
    (brew / "bin" / agent).symlink_to(other)
    if agent == "codex":
        script = native_file(Path.home() / ".codex/packages/standalone/releases/1/bin/codex")
        (script.parents[3] / "current").symlink_to(script.parents[1])
    else:
        script = native_file(Path.home() / ".local/share/claude/versions/1")
        (Path.home() / ".local/bin").mkdir(parents=True)
        (Path.home() / ".local/bin/claude").symlink_to(script)
    script.write_text("#!/bin/sh\nexit 1\n")
    with pytest.raises(ValueError, match=agent):
        resume._binary(agent)


@pytest.mark.parametrize("agent,variable", [("codex", "CODEX_HOME"), ("claude", "CLAUDE_CONFIG_DIR")])
def test_only_the_default_home(monkeypatch, tmp_path, agent, variable):
    from types import SimpleNamespace

    monkeypatch.setattr(resume.pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(Path.home())))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.delenv(variable, raising=False)
    assert resume._home(agent) == Path.home() / f".{agent}"
    monkeypatch.setenv(variable, str(tmp_path / "custom"))
    with pytest.raises(ValueError, match=agent):
        resume._home(agent)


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
    monkeypatch.setattr(resume, "_binary", lambda agent: Path("/test") / agent)
    monkeypatch.setattr(resume, "_home", lambda agent: Path.home() / f".{agent}")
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
        assert binary == Path("/test/codex")
        assert args == [str(binary), "resume", "--no-daemon", SID]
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


def check_handoff(db, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["stoner", "send", "--from", SID, "--kind", "handoff",
                                     "--to", "session:" + OTHER, "check status"])
    cli.main()
    mid, = db.execute("SELECT id FROM message WHERE body='check status'").fetchone()
    assert mailbox.assignment_mark(db, "handoff", SID, mid)
    assert not db.execute("SELECT * FROM codex_launch").fetchall()
    assert not db.execute("SELECT * FROM handoff_scope").fetchall()


def test_claude_resume_uses_its_own_session_hook(db, monkeypatch):
    with db:
        db.execute("UPDATE agent_session SET agent='claude' WHERE session_id=?", (SID,))
    (Path.home() / ".claude/sessions").mkdir(parents=True)
    monkeypatch.setattr(resume, "_observed", lambda *a: pytest.fail("checked a Codex lock"))
    monkeypatch.setattr(guard_exception, "confirm", lambda key, value: SID in value and "/test/claude" in value)

    def execute(binary, args, env):
        assert binary == Path("/test/claude")
        assert args == ["claude", "--resume", SID]
        assert not {resume.ENV, "CODEX_HOME", "STONER_LAUNCH_ID", "CLAUDE_CODE_SESSION_ID"} & env.keys()
        raise SystemExit(0)

    monkeypatch.setattr(os, "execve", execute)
    with pytest.raises(SystemExit) as exc:
        resume.run(db)
    assert exc.value.code == 0
    with pytest.raises(ValueError):  # A second terminal arrived before SessionStart.
        resume.run(db)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    hook.handle("claude", {"session_id": SID, "hook_event_name": "SessionStart",
                           "cwd": os.getcwd(), "source": "resume"}, resume.time.time())
    assert mailbox.sender_verified(db, SID)
    assert not resume.verified(db, SID, OTHER)
    check_handoff(db, monkeypatch)
    assert db.execute("SELECT session_id, assigned_at FROM session_role").fetchall() == [(SID, 3)]


@pytest.mark.parametrize("state", ["running", "missing", "incomplete"])
def test_claude_registry_must_exclude_live_session(db, monkeypatch, state):
    with db:
        db.execute("UPDATE agent_session SET agent='claude' WHERE session_id=?", (SID,))
    sessions = Path.home() / ".claude/sessions"
    if state != "missing":
        sessions.mkdir(parents=True)
        sid = SID if state == "running" else OTHER
        (sessions / f"{PID}.json").write_text(json.dumps({"sessionId": sid, "pid": PID}))
        if state == "incomplete":
            (sessions / "other.json").write_text("{")
    monkeypatch.setattr(os, "execve", lambda *a: pytest.fail("duplicate launch"))
    with pytest.raises(ValueError, match="Claude"):
        resume.run(db)
    assert not db.execute("SELECT * FROM dispatcher_resume").fetchall()


@pytest.mark.parametrize("starts", [{}, {PID + 1: 1.0}, None])
def test_claude_registry_partial_process_probe_cannot_authorize_resume(db, monkeypatch, starts):
    with db:
        db.execute("UPDATE agent_session SET agent='claude' WHERE session_id=?", (SID,))
    sessions = Path.home() / ".claude/sessions"
    sessions.mkdir(parents=True)
    (sessions / f"{PID}.json").write_text(json.dumps({
        "sessionId": SID, "pid": PID, "procStart": "Wed Nov  4 02:30:38 2026",
    }))
    monkeypatch.setattr(resume.agents, "_start_times", lambda pids: starts)
    monkeypatch.setattr(os, "execve", lambda *a: pytest.fail("duplicate launch"))
    with pytest.raises(ValueError, match="Claude"):
        resume.run(db)
    assert not db.execute("SELECT * FROM dispatcher_resume").fetchall()


def test_incomplete_probe_is_not_an_empty_registry_if_file_disappears(monkeypatch):
    home = Path.home() / ".claude"
    (home / "sessions").mkdir(parents=True)
    record = home / f"sessions/{PID}.json"
    record.write_text(json.dumps({
        "sessionId": SID, "pid": PID, "procStart": "Wed Nov  4 02:30:38 2026",
    }))

    def partial(pids):
        record.unlink()
        return {}

    monkeypatch.setattr(resume.agents, "_start_times", partial)
    assert not resume._claude_stopped(SID, home)


def test_claude_registry_proven_pid_reuse_is_not_a_live_session(monkeypatch):
    home = Path.home() / ".claude"
    (home / "sessions").mkdir(parents=True)
    (home / f"sessions/{PID}.json").write_text(json.dumps({
        "sessionId": SID, "pid": PID, "procStart": "Wed Nov  4 02:30:38 2026",
    }))
    monkeypatch.setattr(resume.agents, "_start_times", lambda pids: {PID: 1.0})
    assert resume._claude_stopped(SID, home)


def test_only_ordinary_handoff(db, monkeypatch):
    start(db, monkeypatch)
    assert not resume.verified(db, SID, OTHER)
    assert claim(db)
    assert not claim(db)
    assert not mailbox.codex_cli_sender_verified(db, SID)
    assert not mailbox.sender_verified(db, SID)
    check_handoff(db, monkeypatch)
    with db:
        db.execute("UPDATE session_role SET assigned_at=4")
    assert not resume.verified(db, SID, OTHER)


@pytest.mark.parametrize("agent", ["codex", "claude"])
@pytest.mark.parametrize("fail", ["terminal", "decline", "live", "pid", "unknown", "race", "cwd", "continued", "binary"])
def test_closed_before_launch(db, monkeypatch, agent, fail):
    with db:
        db.execute("UPDATE agent_session SET agent=? WHERE session_id=?", (agent, SID))
    (Path.home() / ".claude/sessions").mkdir(parents=True)

    def confirm(*args):
        if fail == "race":
            with db:
                db.execute("UPDATE session_role SET assigned_at=5")
        if fail == "binary":
            monkeypatch.setattr(resume, "_binary", lambda agent: Path("/replaced") / agent)
        return fail != "decline"

    monkeypatch.setattr(guard_exception, "confirm", confirm)
    if fail == "terminal":
        monkeypatch.setattr(guard_exception, "blocker", lambda: "agent")
    if fail == "live":
        db.execute("UPDATE agent_session SET ended_at=NULL")
    if fail == "pid":
        db.execute("UPDATE agent_session SET pid=? WHERE session_id=?", (PID, SID))
    if fail == "unknown":
        monkeypatch.setattr(resume, "_observed", lambda *a: False)
        (Path.home() / ".claude/sessions/123.json").write_text("{")
    if fail == "cwd":
        db.execute("UPDATE agent_session SET start_cwd='/other'")
    if fail == "continued":
        db.execute("UPDATE agent_session SET continued_in=? WHERE session_id=?", (OTHER, SID))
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
    monkeypatch.setattr(resume, "_home", lambda agent: tmp_path)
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


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_native_hook_delegates_resume_binding(native_dir, tmp_path, agent):
    import subprocess
    conn = store.connect()
    with conn:
        store.insert_session(conn, SID, agent, None, [], str(tmp_path), PID, 1)
    conn.close()
    fallback = tmp_path / "python"
    fallback.write_text("#!/bin/sh\ncat >/dev/null\necho delegated\n")
    fallback.chmod(0o755)
    event = {"hook_event_name": "SessionStart", "session_id": SID, "cwd": str(tmp_path), "source": "resume"}
    env = dict(os.environ, STONER_PYTHON=str(fallback))
    if agent == "codex":
        env[resume.ENV] = "only-test"
    env.pop("STONER_LAUNCH_ID", None)
    result = subprocess.run([native_dir / "stoner-hook", agent], input=json.dumps(event), text=True,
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
