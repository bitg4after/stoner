"""Dispatcher caller checks for task mutations and the assignment mark."""
import os

import pytest

from stoner import hook, ingress, mailbox, proc, store


@pytest.fixture
def registered(monkeypatch):
    pid = os.getpid()
    dispatcher_pid, worker_pid = pid + 10, pid + 20
    start_ids = {pid: "10", dispatcher_pid: "1", worker_pid: "2"}
    parents = {pid: dispatcher_pid, dispatcher_pid: 1, worker_pid: dispatcher_pid}
    monkeypatch.setattr(proc, "start_id", start_ids.get)
    monkeypatch.setattr(proc, "parent_of", lambda pid: (parents[pid], "test"))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "dispatcher")
    with store.connect() as conn:
        store.insert_session(conn, "dispatcher", "claude", None, [], "/tmp", dispatcher_pid, 1)
        store.insert_session(conn, "recipient", "claude", None, [], "/tmp", None, 1)
        ingress.assign(conn, "dispatcher", 1)
        tid = conn.execute("INSERT INTO task (title, state, created_at, updated_at) "
                           "VALUES ('old work', 'working', 1, 1) RETURNING id").fetchone()[0]
    yield conn, tid, start_ids, parents, dispatcher_pid, worker_pid
    conn.close()


@pytest.mark.parametrize("option", ["reassign", "supersedes"])
@pytest.mark.parametrize("caller", [
    "same_process", "different_start", "nested_session", "nested_ended", "legacy", "legacy_nested",
])
def test_task_mutation_checks_dispatcher_process(registered, capsys, option, caller):
    conn, tid, starts, parents, dispatcher_pid, worker_pid = registered
    with conn:
        if caller in ("legacy", "legacy_nested"):
            conn.execute("UPDATE agent_session SET pid_start_id = NULL WHERE session_id = 'dispatcher'")
        elif caller == "different_start":
            starts[dispatcher_pid] = "3"
        if caller in ("nested_session", "nested_ended", "legacy_nested"):
            parents[os.getpid()] = worker_pid
            store.insert_session(conn, "nested", "claude", None, [], "/tmp", worker_pid, 2)
            if caller == "nested_ended":
                conn.execute("UPDATE agent_session SET ended_at = 3 WHERE session_id = 'nested'")
    flags = {"reassign": {"reassign": True}, "supersedes": {"supersedes": [tid]}}[option]
    before = conn.execute("SELECT COUNT(*) FROM message").fetchone()
    if caller in ("same_process", "legacy"):
        with conn:
            assert mailbox.send(conn, kind="handoff", sender="dispatcher", to_type="session", to_value="recipient",
                                body="new work", now=3, **flags)
        assert ("dispatcher" in capsys.readouterr().err) == (caller == "legacy")
    else:
        if caller == "legacy_nested":
            assert not mailbox.sender_verified(conn, "dispatcher")
        with pytest.raises(ValueError, match=option), conn:
            mailbox.send(conn, kind="handoff", sender="dispatcher", to_type="session", to_value="recipient",
                         body="new work", now=3, **flags)
        assert conn.execute("SELECT COUNT(*) FROM message").fetchone() == before
        assert conn.execute("SELECT state FROM task WHERE id = ?", (tid,)).fetchone() == ("working",)


def test_assignment_mark_requires_the_registered_process(registered):
    conn, _, starts, _, dispatcher_pid, _ = registered
    assert mailbox.sender_verified(conn, "dispatcher")
    del starts[dispatcher_pid]
    assert not mailbox.sender_verified(conn, "dispatcher")


def test_session_start_refreshes_the_recorded_identity(registered, monkeypatch):
    conn, _, starts, _, dispatcher_pid, _ = registered
    monkeypatch.setattr(hook, "agent_pid", lambda agent: dispatcher_pid)
    monkeypatch.setattr(store, "_alive", lambda pid: True)
    starts[dispatcher_pid] = "3"
    assert not mailbox.sender_verified(conn, "dispatcher")
    hook.handle("claude", {"session_id": "dispatcher", "hook_event_name": "SessionStart", "cwd": "/tmp"}, 2)
    assert mailbox.sender_verified(conn, "dispatcher")


@pytest.mark.parametrize("current_start", ["1", "2", None])
def test_legacy_hook_rechecks_start_and_clears_warning(registered, monkeypatch, capsys, current_start):
    conn, _, starts, _, pid, _ = registered
    with conn:
        conn.execute("UPDATE agent_session SET pid_start_id = NULL WHERE session_id = 'dispatcher'")
    assert mailbox.sender_verified(conn, "dispatcher")
    assert "프로세스 시작 시각 기록이 없어" in capsys.readouterr().err

    def lineage(parent):
        # A changed or unreadable process identity between the ancestry
        # snapshot and the write must leave the legacy row alone.
        snapshot = {pid: starts[pid]}
        starts[pid] = current_start
        return snapshot

    monkeypatch.setattr(mailbox, "_ancestors", lineage)
    monkeypatch.setattr(store, "_alive", lambda pid: True)
    hook.handle("claude", {"session_id": "dispatcher", "hook_event_name": "Stop", "cwd": "/tmp"}, 2)
    assert capsys.readouterr().err == ""
    assert mailbox.sender_verified(conn, "dispatcher", {pid: "1"})
    assert ("프로세스 시작 시각 기록이 없어" in capsys.readouterr().err) == (current_start != "1")


def test_legacy_hook_keeps_null_when_parent_link_changes_during_lineage_read(registered, monkeypatch):
    conn, _, starts, parents, pid, _ = registered
    hook_parent = os.getpid()
    with conn:
        conn.execute("UPDATE agent_session SET pid_start_id = NULL WHERE session_id = 'dispatcher'")

    def parent_of(current_pid):
        parent = parents[current_pid]
        if current_pid == hook_parent and parent == pid:
            # The first parent observation is stale by the time its start ID is sampled.
            parents[hook_parent] = 1
            starts[pid] = "replacement"
        return parent, "test"

    monkeypatch.setattr(proc, "parent_of", parent_of)
    monkeypatch.setattr(hook.os, "getppid", lambda: hook_parent)
    monkeypatch.setattr(store, "_alive", lambda pid: True)
    hook.handle("claude", {"session_id": "dispatcher", "hook_event_name": "Stop", "cwd": "/tmp"}, 2)
    assert conn.execute("SELECT pid_start_id FROM agent_session WHERE session_id = 'dispatcher'").fetchone() == (None,)
