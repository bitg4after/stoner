import pytest

from stoner import adapters, hook, ingress, mailbox, remote, store
from tests.test_remote import _all_sessions_from_channel as _all_sessions_from_channel
from tests.test_remote import disp as disp, env as env  # pytest fixtures
from tests.test_remote import (
    ButtonChannel, CHAT, ch_ext, choice_token, disp_cli, notify, perm, press, state, user_says,
)


def test_rewake_from_worktree_handoff_owns_the_current_question(disp, monkeypatch, tmp_path):
    conn, calls = disp
    (tmp_path / ".git").mkdir()
    cwd = str(tmp_path.resolve())
    with conn:
        store.set_setting(conn, "telegram_allowed_users", "111,222")
    old = user_says(conn, 1, "previous request", 80.0, chat="56")
    current = user_says(conn, 2, "current request", 90.0, chat="57", author="222")
    payload = {"session_id": "s1", "cwd": cwd}
    with conn:
        previous = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="s1",
                                body="previous work", now=81.0, refs=(f"#{old}",))
    assert previous in hook.handle("claude", {**payload, "hook_event_name": "UserPromptSubmit"}, 82.0)
    with conn:
        mailbox.ack(conn, previous, "s1", 85.0, state="completed")
        handoff = mailbox.send(conn, kind="handoff", sender="disp", to_type="worktree", to_value=cwd,
                               body="current work", now=91.0, reply_to=current)
    hook.handle("claude", {**payload, "hook_event_name": "Stop"}, 92.0)
    with monkeypatch.context() as wake:
        wake.setattr(adapters.time, "time", lambda: 93.0)
        assert adapters.wait_and_wake("s1", timeout_sec=120) == 2
    token = choice_token(conn)
    channel = ButtonChannel()
    remote.flush(conn, channel, 107.0, CHAT)
    with monkeypatch.context() as context:
        context.setattr(remote.time, "time", lambda: 108.0)
        disp_cli(monkeypatch, "send", "Choose", "--reply", current, "--ask", token)
    assert ingress.flush_outbound(conn, channel, 109.0, log=lambda *_: None) == 1
    assert conn.execute(
        "SELECT thread_ref, choice_author, choice_request FROM remote_ask WHERE token = ?", (token,),
    ).fetchone() == ("57", "telegram:222", handoff)
    calls["screen"] = "어느 쪽으로 할까요?\n❯ 1. React\n  2. Vue"
    press(conn, channel, f"ra:{token}:2", f"57:{channel._next}", 111.0, author="222", chat="57")
    assert state(conn, token) == "done" and len(calls["keys"]) == 1


@pytest.mark.parametrize("deliver", [False, True])
def test_ambiguous_handoff_cannot_use_channel_fallback(env, deliver):
    conn, _ = env
    with conn:
        for i, chat in enumerate(("56", "57"), 1):
            request = user_says(conn, i, "request", 90.0, chat=chat)
            handoff = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="s1",
                                   body="work", now=91.0, reply_to=request)
            if deliver:
                mailbox.mark_delivered(conn, [handoff], "s1", "fake", 92.0)
    choice_token(conn)
    channel = ButtonChannel()
    remote.flush(conn, channel, 107.0, CHAT)
    assert not channel.sent


def test_screen_with_old_menu_and_current_input_does_not_send_key(env):
    conn, calls = env
    channel = ButtonChannel()
    token = choice_token(conn)
    remote.flush(conn, channel, 107.0, CHAT)
    calls["screen"] = (
        "어느 쪽으로 할까요?\n"
        "❯ 1. React\n"
        "  2. Vue\n"
        "\n"
        "현재 입력할 내용을 적어주세요\n"
        "❯ "
    )
    press(conn, channel, f"ra:{token}:2", ch_ext(channel), 110.0)
    assert not calls["keys"] and state(conn, token) == "stale"


@pytest.mark.parametrize(("via", "new_at"), [("button", 100.5), ("button", 100.0), ("reattach", 100.5)])
def test_old_token_cannot_select_new_identical_question(env, via, new_at):
    conn, calls = env
    channel = ButtonChannel()
    q = {"questions": [{"question": "어느 쪽으로 할까요?", "multiSelect": False,
                        "options": [{"label": "React"}, {"label": "Vue"}]}]}
    old = perm(conn, 100.0, tool="AskUserQuestion", data=q)
    notify(100.1, ntype="elicitation_dialog")
    remote.flush(conn, channel, 100.2, CHAT)
    old_message = ch_ext(channel)
    new = perm(conn, new_at, tool="AskUserQuestion", data=q)
    assert new != old
    notify(100.6, ntype="elicitation_dialog")
    with conn:
        conn.execute("UPDATE agent_session SET last_seen_at = 100.6 WHERE session_id = 's1'")
    calls["screen"] = "어느 쪽으로 할까요?\n❯ 1. React\n  2. Vue"
    if via == "button":
        press(conn, channel, f"ra:{old}:2", old_message, 101.0)
        assert state(conn, old) == "stale"
    else:
        with pytest.raises(remote.Closed):
            remote.attach_asks(conn, "attachment", [old], "channel", 101.0)
    assert not calls["keys"]
    remote.flush(conn, channel, 101.0, CHAT)
    press(conn, channel, f"ra:{new}:2", ch_ext(channel), 101.1)
    assert len(calls["keys"]) == 1 and state(conn, new) == "done"


@pytest.mark.parametrize("via", ["on", None])
def test_open_permission_attachment_recovers_when_listener_stops_after_summary(disp, monkeypatch, via):
    conn, _ = disp
    if via:  # None: 기본값 — 첫 버튼은 바로 가고, --ask 는 새 token 으로 다시 붙임
        with conn:
            store.set_setting(conn, remote.VIA_DISPATCHER, via)
    request = user_says(conn, 1, "original request", 95.0)
    token = perm(conn, 100.0)
    notify(106.0)
    channel = ButtonChannel()
    remote.flush(conn, channel, 107.0, CHAT)
    with monkeypatch.context() as context:
        context.setattr(remote.time, "time", lambda: 108.0)
        disp_cli(monkeypatch, "send", "A permission prompt", "--reply", request, "--ask", token)

    def interruption(*args):
        raise RuntimeError("synthetic interruption before posting the attachment")

    with monkeypatch.context() as context:
        context.setattr(remote, "post_asks", interruption)
        with pytest.raises(RuntimeError, match="synthetic interruption"):
            ingress.flush_outbound(conn, channel, 109.0, log=lambda *_: None)
    restarted = store.connect()
    try:
        assert ingress.flush_outbound(restarted, channel, 110.0, log=lambda *_: None) == 0
        remote.flush(restarted, channel, 110.0, CHAT)
        remote.flush(restarted, channel, 111.0, CHAT)
        assert state(restarted, token) == ("sent" if via else "reissued")
        assert restarted.execute("SELECT COUNT(*) FROM remote_ask WHERE state = 'sent'").fetchone()[0] == 1
    finally:
        restarted.close()
    direct = 0 if via else 1
    assert len(channel.sent) == 2 + direct and len(channel.buttons) == 1 + direct and len(channel.edits) == direct
