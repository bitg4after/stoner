"""The active dispatcher stays in place when Stoner redistributes workspaces."""
import os

import pytest

from stoner import hook, ingress, lanes, remote, store, waittab
from tests.test_lanes import use_cmux as use_lane_cmux
from tests.test_waittab import NOW, SID, FakeCmux, FakeHerdr, row, titles, use_cmux, use_herdr
from tests.test_waittab import conn as conn


@pytest.mark.parametrize("agent", ["claude", "codex"])
@pytest.mark.parametrize("reason", ["permission", "question"])
def test_dispatcher_hook_records_wait_without_moving_cmux_tab(conn, monkeypatch, agent, reason):
    with conn:
        conn.execute("UPDATE agent_session SET agent = ? WHERE session_id = ?", (agent, SID))
        ingress.assign(conn, SID, NOW - 1)
        store.set_setting(conn, "lane_tabs", "off")
    fake = FakeCmux({"W": ("stoner-dispatcher", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    remote.handle_hook(agent, {
        "session_id": SID,
        "hook_event_name": "PermissionRequest",
        "tool_name": "Bash" if reason == "permission" else "AskUserQuestion",
        "tool_use_id": "toolu_dispatcher",
    }, NOW)
    if agent == "claude":
        remote.handle_hook(agent, {
            "session_id": SID,
            "hook_event_name": "Notification",
            "notification_type": "permission_prompt" if reason == "permission" else "elicitation_dialog",
        }, NOW + 0.2)
        assert conn.execute("SELECT 1 FROM remote_ask WHERE session_id = ? AND state = 'queued'",
                            (SID,)).fetchone()

    assert waittab.waiting(conn, SID)
    assert row(conn)[0] == reason
    assert waittab.codex_approval_wait(conn, SID) == (agent == "codex" and reason == "permission")
    assert fake.calls == [] and titles(fake, "W") == ["S0", "S1"]

    hook.handle(agent, {"session_id": SID, "hook_event_name": "UserPromptSubmit", "prompt": "Continue"}, NOW + 1)
    assert not waittab.waiting(conn, SID)
    assert fake.calls == []


def test_dispatcher_input_notification_does_not_move_cmux_tab(conn, monkeypatch):
    with conn:
        ingress.assign(conn, SID, NOW - 1)
    fake = FakeCmux({"W": ("stoner-dispatcher", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    remote.handle_hook("claude", {
        "session_id": SID,
        "hook_event_name": "Notification",
        "notification_type": "agent_needs_input",
        "message": "Choose a workspace",
    }, NOW)
    assert conn.execute("SELECT summary FROM remote_ask WHERE session_id = ? AND state = 'queued'",
                        (SID,)).fetchone() == ("Choose a workspace",)
    assert fake.calls == [] and titles(fake, "W") == ["S0", "S1"]


def test_former_dispatcher_can_move_and_restore_during_same_wait(conn, monkeypatch):
    with conn:
        ingress.assign(conn, SID, NOW - 1)
        store.set_setting(conn, "lane_tabs", "off")
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S0"}, {"id": "S1"}]),
                     "WAIT": ("stoner-wait", [{"id": "X"}])})
    use_cmux(monkeypatch, fake)
    assert waittab.mark(conn, SID, "permission", NOW)
    assert fake.calls == []

    with conn:
        store.insert_session(conn, "new-dispatcher", "codex", "1", "", "/tmp", os.getpid(), NOW)
        ingress.assign(conn, "new-dispatcher", NOW + 1)
    assert waittab.mark(conn, SID, "permission", NOW + 2)
    assert titles(fake, "WAIT") == ["X", "S1"]
    assert waittab.clear(conn, SID, NOW + 3)
    assert titles(fake, "W") == ["S0", "S1"]


@pytest.mark.parametrize("agent", ["claude", "codex"])
@pytest.mark.parametrize("retry", [False, True])
def test_promoted_dispatcher_stays_in_wait_workspace_on_clear_or_retry(conn, monkeypatch, agent, retry):
    fake = FakeCmux({"W": ("stoner-idle", [{"id": "S0"}, {"id": "S1"}]),
                     "WAIT": ("stoner-wait", [{"id": "X"}])})
    use_cmux(monkeypatch, fake)
    assert waittab.mark(conn, SID, "permission", NOW)
    assert titles(fake, "WAIT") == ["X", "S1"]
    fake.calls.clear()
    with conn:
        conn.execute("UPDATE agent_session SET agent = ? WHERE session_id = ?", (agent, SID))
        ingress.assign(conn, SID, NOW + 1)
        if retry:
            conn.execute("UPDATE session_wait SET cleared_at = ?, restore_failures = 1 WHERE session_id = ?", (NOW, SID))

    assert waittab.clear(conn, SID, NOW + 2)
    assert not waittab.waiting(conn, SID)
    assert fake.calls == [] and titles(fake, "WAIT") == ["X", "S1"]
    assert not waittab.clear(conn, SID, NOW + 3)


def test_dispatcher_can_be_moved_manually_while_waiting(conn, monkeypatch):
    with conn:
        ingress.assign(conn, SID, NOW - 1)
    fake = FakeCmux({"W": ("work", [{"id": "S0"}, {"id": "S1"}]),
                     "WAIT": ("stoner-wait", [{"id": "X"}])})
    use_cmux(monkeypatch, fake)
    assert waittab.mark(conn, SID, "question", NOW)
    fake.run(["cmux", "move-surface", "--surface", "S1", "--workspace", "WAIT"])
    fake.calls.clear()
    assert waittab.clear(conn, SID, NOW + 1)
    assert fake.calls == [] and titles(fake, "WAIT") == ["X", "S1"]


@pytest.mark.parametrize("restoring", [False, True])
def test_wait_rechecks_role_after_preparing_cmux_lanes(conn, monkeypatch, restoring):
    fake = FakeCmux({"W": ("stoner-idle", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    if restoring:
        with conn:
            store.set_setting(conn, lanes.ENABLED, "off")
        assert waittab.mark(conn, SID, "permission", NOW - 1)
        assert titles(fake, "new1") == ["S1"]
        with conn:
            store.set_setting(conn, lanes.ENABLED, "on")
        fake.calls.clear()

    def promote_during_ensure(conn, exe, tree):
        with conn:
            ingress.assign(conn, SID, NOW)
        return tree

    monkeypatch.setattr(lanes, "ensure", promote_during_ensure)
    if restoring:
        assert waittab.clear(conn, SID, NOW)
        assert titles(fake, "new1") == ["S1"]
    else:
        assert waittab.mark(conn, SID, "permission", NOW)
        assert titles(fake, "W") == ["S0", "S1"]
    assert fake.calls == []


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_lane_move_rechecks_role_after_live_session_snapshot(conn, monkeypatch, agent):
    fake = FakeCmux({"W": ("stoner-idle", [{"id": "S0"}, {"id": "S1"}])})
    use_lane_cmux(monkeypatch, fake)
    live = type("Live", (), {"pids": {SID: os.getpid()}, "agents": {agent}})()
    with conn:
        conn.execute("UPDATE agent_session SET agent = ?, last_prompt_at = ? WHERE session_id = ?",
                     (agent, NOW - 60, SID))

    def promote_after_snapshot(conn, tree, ids):
        assert SID in ids
        with conn:
            ingress.assign(conn, SID, NOW)
        return {"S1": SID}

    monkeypatch.setattr(lanes, "surface_sessions", promote_after_snapshot)
    assert lanes.reconcile(conn, NOW, live=live) == []
    assert "S1" in titles(fake, "W")
    assert all(call[0] != "move-surface" for call in fake.calls)

    with conn:
        ingress.unassign(conn)
    monkeypatch.setattr(lanes, "surface_sessions", lambda conn, tree, ids: {"S1": SID})
    assert lanes.reconcile(conn, NOW + 1, live=live) == [(SID, lanes.RUNNING)]


def test_dispatcher_herdr_wait_and_restore_stay_in_current_workspace(conn, monkeypatch):
    fake = FakeHerdr({"W": ("stoner-running", [("shell", ["T0"]), ("worker", ["T1"])]),
                      "WAIT": ("stoner-wait", [("other", ["T2"])])})
    use_herdr(monkeypatch, fake)
    with conn:
        ingress.assign(conn, SID, NOW - 1)
    assert waittab.mark(conn, SID, "question", NOW)
    assert not fake.calls

    with conn:
        ingress.unassign(conn)
    assert waittab.mark(conn, SID, "question", NOW + 1)
    assert fake.calls[-1][:2] == ["pane", "move"]
    fake.calls.clear()

    with conn:
        ingress.assign(conn, SID, NOW + 2)
    assert waittab.clear(conn, SID, NOW + 3)
    assert not waittab.waiting(conn, SID)
    assert not fake.calls
