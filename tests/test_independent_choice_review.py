from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from stoner import hook, ingress, mailbox, remote, store
from tests.test_remote import _all_sessions_from_channel as _all_sessions_from_channel  # autouse fixture
from tests.test_remote import disp as disp, env as env  # pytest fixtures
from tests.test_remote import (
    ButtonChannel, CHAT, ch_ext, choice_token, disp_cli, press,
    state, user_says, command,
)


def posted_choice(conn, monkeypatch, reply_to):
    channel = ButtonChannel()
    token = choice_token(conn)
    remote.flush(conn, channel, 107.0, CHAT)
    with monkeypatch.context() as context:
        context.setattr(remote.time, "time", lambda: 108.0)
        disp_cli(monkeypatch, "send", "Choose", "--reply", reply_to, "--ask", token)
    assert ingress.flush_outbound(conn, channel, 109.0, log=lambda *_: None) == 1
    return token, channel


@pytest.mark.parametrize("screen", [
    "어느 쪽으로 할까요?\n❯ 1. Vue\n  2. React",
    "어느 쪽으로 할까요?\n❯ 1. React\n  3. Vue",
    "어느 쪽으로 할까요?\n❯ 1. React\n  2. Vue\n  3. Svelte",
    "이전 대화: 어느 쪽으로 할까요?\n- React\n\n현재 질문\n❯ 1. Red\n  2. Blue",
])
def test_changed_options_do_not_send_keys(env, screen):
    conn, calls = env
    channel = ButtonChannel()
    token = choice_token(conn)
    remote.flush(conn, channel, 107.0, CHAT)
    calls["screen"] = screen
    press(conn, channel, f"ra:{token}:2", ch_ext(channel), 110.0)
    assert (calls["keys"], state(conn, token)) == ([], "stale")


@pytest.mark.parametrize("method", ["button", "text"])
def test_other_allowlisted_user_is_not_original_requester(disp, monkeypatch, method):
    conn, calls = disp
    with conn:
        store.set_setting(conn, "telegram_allowed_users", "111,222")
    request = user_says(conn, 1, "original request", 95.0, chat="56")
    token, channel = posted_choice(conn, monkeypatch, request)
    calls["screen"] = "어느 쪽으로 할까요?\n❯ 1. React\n  2. Vue"
    question = f"56:{channel._next}"
    if method == "button":
        press(conn, channel, f"ra:{token}:2", question, 110.0, author="222", chat="56")
    else:
        ref = user_says(conn, 2, "2", 110.0, author="222", chat="56", reply_to=question)
        try:
            with conn:
                remote.answer_forwarded(conn, token, "2", ref, 111.0)
        except ValueError:
            pass
    assert (calls["keys"], state(conn, token)) == ([], "sent")


def test_button_and_text_race_on_two_connections(disp, monkeypatch):
    conn, calls = disp
    request = user_says(conn, 1, "original request", 95.0, chat="56")
    token, channel = posted_choice(conn, monkeypatch, request)
    calls["screen"] = "어느 쪽으로 할까요?\n❯ 1. React\n  2. Vue"
    question = f"56:{channel._next}"
    ref = user_says(conn, 2, "Vue", 110.0, chat="56", reply_to=question)
    barrier = Barrier(2, timeout=5)
    check = remote._away_deferred

    def wait_for_both(row):
        barrier.wait()
        return check(row)

    monkeypatch.setattr(remote, "_away_deferred", wait_for_both)

    def answer(method):
        worker = store.connect()
        try:
            with worker:
                if method == "button":
                    return remote.answer_button(worker, "56", question, f"ra:{token}:1", 111.0, "telegram:111")[0]
                return remote.answer_forwarded(worker, token, "Vue", ref, 111.0)
        finally:
            worker.close()

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(answer, ["button", "text"]))
    assert sum("✅" in result for result in results) == 1
    assert len(calls["keys"]) == 1 and state(conn, token) == "done"


def test_failed_key_releases_lock_then_known_no_delivery_can_retry(env, monkeypatch):
    conn, calls = env
    channel = ButtonChannel()
    token = choice_token(conn)
    remote.flush(conn, channel, 107.0, CHAT)
    calls["screen"] = "어느 쪽으로 할까요?\n❯ 1. React\n  2. Vue"
    with monkeypatch.context() as context:
        context.setattr(remote, "press", lambda *args: False)
        press(conn, channel, f"ra:{token}:2", ch_ext(channel), 110.0)
    second = store.connect()
    try:
        with second:
            assert state(second, token) == "sent"
            toast, _ = remote.answer_button(second, CHAT, ch_ext(channel), f"ra:{token}:2", 111.0, "telegram:111")
    finally:
        second.close()
    assert "✅" in toast
    assert len(calls["keys"]) == 1 and state(conn, token) == "done"


def test_summary_retry_does_not_post_the_question_twice(disp, monkeypatch):
    from stoner.channels import ChannelError

    conn, calls = disp

    class FirstReplyFails(ButtonChannel):
        calls = 0

        def reply(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise ChannelError("temporary synthetic failure")
            return super().reply(*args, **kwargs)

    channel = FirstReplyFails()
    request = user_says(conn, 1, "original request", 95.0, chat="56")
    token = choice_token(conn)
    remote.flush(conn, channel, 107.0, CHAT)
    with monkeypatch.context() as context:
        context.setattr(remote.time, "time", lambda: 108.0)
        disp_cli(monkeypatch, "send", "Choose", "--reply", request, "--ask", token)
    assert ingress.flush_outbound(conn, channel, 109.0, log=lambda *_: None) == 0
    assert not channel.buttons and state(conn, token) == "forwarded"
    assert ingress.flush_outbound(conn, channel, 110.0, log=lambda *_: None) == 1
    assert ingress.flush_outbound(conn, channel, 111.0, log=lambda *_: None) == 0
    assert len(channel.buttons) == 1 and state(conn, token) == "sent"


def test_failed_button_post_keeps_question_recoverable(disp, monkeypatch):
    conn, calls = disp

    class ButtonPostFails(ButtonChannel):
        def send_buttons(self, *args, **kwargs):
            raise RuntimeError("synthetic unconfirmed post")

    channel = ButtonPostFails()
    request = user_says(conn, 1, "original request", 95.0, chat="56")
    token = choice_token(conn)
    remote.flush(conn, channel, 107.0, CHAT)
    with monkeypatch.context() as context:
        context.setattr(remote.time, "time", lambda: 108.0)
        disp_cli(monkeypatch, "send", "Choose", "--reply", request, "--ask", token)
    assert ingress.flush_outbound(conn, channel, 109.0, log=lambda *_: None) == 1
    assert state(conn, token) == "failed"
    calls["screen"] = "어느 쪽으로 할까요?\n❯ 1. React\n  2. Vue"
    assert "새 버튼 보냄" in command(conn, 2, "/pending", 110.0, chat="56")
    assert state(conn, token) == "reissued"
    recovered = ButtonChannel()
    remote.flush(conn, recovered, 111.0, None)
    assert conn.execute("SELECT thread_ref, state FROM remote_ask WHERE token != ?", (token,)).fetchone() == ("56", "sent")
    assert "새 버튼 보냄" not in command(conn, 3, "/pending", 112.0, chat="56")
    remote.flush(conn, recovered, 113.0, "57")
    assert len(recovered.buttons) == 1


def test_expired_question_reissues_once_on_healthy_screen(env):
    conn, calls = env
    with conn:  # Only the /pending reissue path. The automatic reminder would reissue at expiry.
        store.set_setting(conn, "remote_remind_sec", "0")
    channel = ButtonChannel()
    token = choice_token(conn)
    remote.flush(conn, channel, 107.0, CHAT)
    old_message = ch_ext(channel)
    calls["screen"] = "어느 쪽으로 할까요?\n❯ 1. React\n  2. Vue"
    now = 107.0 + remote.ttl(conn)
    remote.flush(conn, channel, now, CHAT)
    assert state(conn, token) == "expired"
    with conn:
        remote.pending(conn, now + 1)
    remote.flush(conn, channel, now + 2, CHAT)
    remote.flush(conn, channel, now + 3, CHAT)
    assert len(channel.buttons) == 2
    press(conn, channel, f"ra:{token}:2", old_message, now + 4)
    assert not calls["keys"] and state(conn, token) == "reissued"


def test_result_rollback_after_key_does_not_allow_another_key(env):
    conn, calls = env
    channel = ButtonChannel()
    token = choice_token(conn)
    remote.flush(conn, channel, 107.0, CHAT)
    calls["screen"] = "어느 쪽으로 할까요?\n❯ 1. React\n  2. Vue"
    toast, _ = remote.answer_button(conn, CHAT, ch_ext(channel), f"ra:{token}:2", 110.0, "telegram:111")
    assert "✅" in toast and len(calls["keys"]) == 1
    conn.rollback()
    second = store.connect()
    try:
        with second:
            remote.answer_button(second, CHAT, ch_ext(channel), f"ra:{token}:2", 111.0, "telegram:111")
    finally:
        second.close()
    assert len(calls["keys"]) == 1


def test_launched_worker_attachment_uses_actual_request_chat(disp, monkeypatch, tmp_path):
    conn, calls = disp
    original = user_says(conn, 1, "original request", 80.0, chat="56")
    unrelated = user_says(conn, 2, "unrelated request", 81.0, chat="57")
    with conn:
        store.set_setting(conn, "dispatcher_command", "preset:tmux")
    monkeypatch.setenv("STONER_ROOT", str(tmp_path))
    spawned = []
    monkeypatch.setattr(ingress, "spawn", lambda _, sid, cwd, prompt, **opts: spawned.append((sid, cwd, prompt)))
    handoff, _ = ingress.handoff_new(conn, "disp", "", "do the original request", 82.0, refs=(f"#{original}",))
    (sid, cwd, prompt), = spawned
    assert handoff in hook.handle("claude", {"session_id": sid, "hook_event_name": "SessionStart", "cwd": cwd}, 83.0)
    hook.handle("claude", {"session_id": sid, "hook_event_name": "UserPromptSubmit", "prompt": prompt, "cwd": cwd}, 84.0)
    with conn:
        conn.execute("UPDATE agent_session SET cmux_surface = 'SURF' WHERE session_id = ?", (sid,))
        later = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value=sid,
                             body="update a separate request", now=85.0, refs=(f"#{unrelated}",))
    assert later in hook.handle("claude", {"session_id": sid, "hook_event_name": "PostToolUse", "cwd": cwd}, 86.0)

    token = choice_token(conn, session_id=sid)
    channel = ButtonChannel()
    remote.flush(conn, channel, 107.0, CHAT)
    with monkeypatch.context() as context:
        context.setattr(remote.time, "time", lambda: 108.0)
        disp_cli(monkeypatch, "send", "Choose", "--reply", unrelated, "--ask", token)
    assert ingress.flush_outbound(conn, channel, 109.0) == 2  # launch report and dispatcher reply
    chat, ext = conn.execute("SELECT thread_ref, external_id FROM remote_ask WHERE token = ?", (token,)).fetchone()
    assert chat == "56" and ext == f"56:{channel._next}"
    assert channel.buttons
    calls["screen"] = "어느 쪽으로 할까요?\n❯ 1. React\n  2. Vue"
    toast, _ = remote.answer_button(conn, chat, ext, f"ra:{token}:1", 110.0, "slack:111")
    assert toast == "다른 대화의 버튼" and not calls["keys"]
    press(conn, channel, f"ra:{token}:1", ext, 111.0, chat=chat)
    assert state(conn, token) == "done" and len(calls["keys"]) == 1


@pytest.mark.parametrize("question_count, multi_select", [(2, False), (1, True)])
def test_unsupported_claude_selection_has_no_buttons(env, question_count, multi_select):
    from tests.test_remote import notify, perm

    conn, calls = env
    channel = ButtonChannel()
    question = {"question": "Choose", "multiSelect": multi_select, "options": [{"label": "A"}, {"label": "B"}]}
    token = perm(conn, 100.0, tool="AskUserQuestion", data={"questions": [question] * question_count})
    notify(106.0, ntype="elicitation_dialog")
    remote.flush(conn, channel, 107.0, CHAT)
    assert not channel.buttons and not calls["keys"] and state(conn, token) == "done"


def test_pending_only_reissues_in_original_conversation(disp, monkeypatch):
    conn, calls = disp
    with conn:
        store.set_setting(conn, "telegram_allowed_users", "111,222")
    request = user_says(conn, 1, "original request", 95.0, chat="56")
    token, channel = posted_choice(conn, monkeypatch, request)
    calls["screen"] = "어느 쪽으로 할까요?\n❯ 1. React\n  2. Vue"
    now = 107.0 + remote.ttl(conn)
    remote.flush(conn, channel, now, "57")
    assert "새 버튼 보냄" not in command(conn, 2, "/pending", now + 1, chat="56", author="222")
    assert "새 버튼 보냄" not in command(conn, 3, "/pending", now + 2, chat="57")
    assert state(conn, token) == "expired"
    assert "새 버튼 보냄" in command(conn, 4, "/pending", now + 3, chat="56")


def test_unconfirmed_key_delivery_cannot_be_retried(env, monkeypatch):
    conn, calls = env
    channel = ButtonChannel()
    token = choice_token(conn)
    remote.flush(conn, channel, 107.0, CHAT)
    calls["screen"] = "어느 쪽으로 할까요?\n❯ 1. React\n  2. Vue"
    calls["ok"] = False  # A terminal command timeout may follow delivery.
    press(conn, channel, f"ra:{token}:2", ch_ext(channel), 110.0)
    calls["ok"] = True
    press(conn, channel, f"ra:{token}:2", ch_ext(channel), 111.0)
    assert len(calls["keys"]) == 1 and state(conn, token) == "sending"
    assert "새 버튼 보냄" not in command(conn, 1, "/pending", 112.0)
    expires = conn.execute("SELECT created_at FROM remote_ask WHERE token = ?", (token,)).fetchone()[0] + remote.ttl(conn)
    remote.flush(conn, channel, expires - 1, CHAT)
    assert state(conn, token) == "sending"
    remote.flush(conn, channel, expires, CHAT)
    assert state(conn, token) == "stale" and len(calls["keys"]) == 1
    press(conn, channel, f"ra:{token}:2", ch_ext(channel), expires + 1)
    assert len(calls["keys"]) == 1


def test_button_post_result_write_failure_does_not_repeat_post(disp, monkeypatch):
    import sqlite3

    conn, calls = disp
    channel = ButtonChannel()
    request = user_says(conn, 1, "original request", 95.0, chat="56")
    token = choice_token(conn)
    remote.flush(conn, channel, 107.0, CHAT)
    with monkeypatch.context() as context:
        context.setattr(remote.time, "time", lambda: 108.0)
        disp_cli(monkeypatch, "send", "Choose", "--reply", request, "--ask", token)
    with conn:
        conn.execute("CREATE TRIGGER fail_post_result BEFORE UPDATE OF state ON remote_ask "
                     "WHEN NEW.state = 'sent' BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END")
    with pytest.raises(sqlite3.IntegrityError, match="synthetic failure"):
        ingress.flush_outbound(conn, channel, 109.0)
    with conn:
        conn.execute("DROP TRIGGER fail_post_result")
    assert ingress.flush_outbound(conn, channel, 110.0) == 0
    remote.flush(conn, channel, 111.0, CHAT)
    assert len(channel.sent) == 2 and len(channel.buttons) == 1
    assert state(conn, token) == "posting"


def test_every_remote_message_has_an_english_translation():
    """Every literal passed to remote.t() needs an _EN entry, or English users see Korean."""
    import ast
    import re
    from pathlib import Path

    tree = ast.parse(Path(remote.__file__).read_text())
    missing = sorted({
        node.args[0].value for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "t" and node.args
        and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
        and re.search("[가-힣]", node.args[0].value) and node.args[0].value not in remote._EN
    })
    assert missing == []
