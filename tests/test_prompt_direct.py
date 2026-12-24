"""권한 확인 버튼을 바로·대신 보내기, 다시 보내기, listen 재시작 뒤 되살리기 (remote.flush·attach_asks·restore)."""
import threading
import time

import pytest
from tests.test_remote import (  # noqa: F401
    CHAT, LONG, ButtonChannel, _all_sessions_from_channel, ch_ext, command, dialog, disp, disp_cli, env, forwarded, notify, perm, press, sent_token, state,
)

from stoner import hiddenask, hook, ingress, mailbox, quicksend, remote, store


def quiet(*_):
    pass


@pytest.fixture(autouse=True)
def _fresh_listen():
    hiddenask.reset()
    remote._LOOKED.clear()
    yield
    hiddenask.reset()
    remote._LOOKED.clear()


def ask(conn, ch, now=100.0, **kw):
    token = perm(conn, now, **kw)
    notify(now + 6)
    remote.flush(conn, ch, now + 7, CHAT)
    return token


def restart():
    """listen 메모리가 비는 것."""
    hiddenask.reset()
    remote._LOOKED.clear()


def test_buttons_go_out_at_once_and_the_dispatcher_only_hears_of_it(disp):  # noqa: F811
    conn, calls = disp
    ch = ButtonChannel()
    token = ask(conn, ch)
    assert state(conn, token) == "sent" and len(ch.sent) == 1 and "uv run pytest -q" in ch.sent[0]
    (body,) = forwarded(conn)
    assert "이미 보냄" in body and f"token {token}" in body and "실패" not in body
    assert not [m for m in mailbox.pending_for(conn, "disp", 108.0) if mailbox.wake_eligible(m)]  # 깨우지 않음
    assert ingress._undelivered(conn, "disp", 108.0) == []                                       # 안 가져갔다고 재촉하지도 않음
    for now in (110.0, 300.0):
        remote.flush(conn, ch, now, CHAT)
    assert len(ch.sent) == 1 and len(forwarded(conn)) == 1
    press(conn, ch, f"ra:{token}:y", ch_ext(ch), 310.0)
    assert ch.answers == ["✅ 허용함"] and calls["keys"] == [("send", "--force", "--surface", "SURF", "1")]


def test_a_prompt_answered_before_the_post_gets_no_buttons(disp):  # noqa: F811
    conn, _ = disp
    ch = ButtonChannel()
    token = perm(conn, 100.0)
    notify(106.0)
    hook.handle("claude", {"session_id": "s1", "hook_event_name": "UserPromptSubmit", "cwd": "/tmp", "prompt": "x"}, 106.5)
    remote.flush(conn, ch, 107.0, CHAT)
    assert ch.sent == [] and forwarded(conn) == [] and state(conn, token) == "stale"


@pytest.mark.parametrize("data", [{"command": "git push origin main"}])
def test_a_risky_prompt_still_goes_to_the_dispatcher(disp, data):  # noqa: F811
    conn, _ = disp
    ch = ButtonChannel()
    token = ask(conn, ch, data=data)
    assert state(conn, token) == "forwarded" and ch.buttons == [] and "이미 보냄" not in forwarded(conn)[0]


def test_a_failed_post_goes_to_the_dispatcher_who_can_send_it_again(disp, monkeypatch, capsys):  # noqa: F811
    conn, _ = disp
    ch = ButtonChannel()
    send, ch.send_buttons = ch.send_buttons, lambda *_a, **_k: (_ for _ in ()).throw(OSError("reset"))
    now = time.time()
    token = ask(conn, ch, now - 10)
    assert state(conn, token) == "failed" and ch.sent == []
    (body,) = forwarded(conn)
    assert "실패" in body and [m for m in mailbox.pending_for(conn, "disp", now) if mailbox.wake_eligible(m)]
    ch.send_buttons = send
    disp_cli(monkeypatch, "send", "버튼", "--to", "channel:telegram", "--ask", token)
    capsys.readouterr()
    ingress.flush_outbound(conn, ch, time.time(), log=quiet)
    assert state(conn, token) == "reissued" and sent_token(conn) != token and len(ch.buttons) == 1


def test_a_post_that_failed_without_a_dispatcher_comes_back_with_pending(env):  # noqa: F811
    conn, _ = env
    ch = ButtonChannel()
    send, ch.send_buttons = ch.send_buttons, lambda *_a, **_k: (_ for _ in ()).throw(OSError("reset"))
    token = ask(conn, ch)
    assert state(conn, token) == "failed"
    ch.send_buttons = send
    assert "🔁" in command(conn, 1, "/pending", 120.0)
    remote.flush(conn, ch, 121.0, CHAT)
    assert len(ch.buttons) == 1 and sent_token(conn) != token


def test_the_dispatcher_can_send_buttons_that_did_not_expire_again_and_again(disp, monkeypatch, capsys):  # noqa: F811
    conn, calls = disp
    ch = ButtonChannel()
    first = ask(conn, ch, time.time() - 20)
    posts = [ch_ext(ch)]
    for n in range(1, 4):                                                # 늘 처음 받은 token 으로
        disp_cli(monkeypatch, "send", f"다시 {n}", "--to", "channel:telegram", "--ask", first)
        ingress.flush_outbound(conn, ch, time.time(), log=quiet)
        remote.flush(conn, ch, time.time(), CHAT)
        posts.append(ch_ext(ch))
        assert len(ch.buttons) == n + 1 and ch.edits[-1][0] == posts[-2] and "새 확인 버튼" in ch.edits[-1][1]
    capsys.readouterr()
    assert conn.execute("SELECT COUNT(*) FROM remote_ask WHERE state = 'sent'").fetchone()[0] == 1
    press(conn, ch, f"ra:{first}:y", posts[0], time.time())              # 앞의 버튼은 안 됨
    assert calls["keys"] == []
    new = sent_token(conn)
    press(conn, ch, f"ra:{new}:y", posts[-1], time.time())
    assert ch.answers[-1] == "✅ 허용함"
    with pytest.raises(SystemExit):                                      # 답한 뒤에는 안 됨
        disp_cli(monkeypatch, "send", "또", "--to", "channel:telegram", "--ask", first)


def test_buttons_are_not_sent_again_when_another_prompt_is_on_the_screen(disp, monkeypatch):  # noqa: F811
    conn, calls = disp
    ch = ButtonChannel()
    token = ask(conn, ch, time.time() - 20)
    calls["screen"] = dialog("git commit -m x")
    with pytest.raises(SystemExit):
        disp_cli(monkeypatch, "send", "다시", "--to", "channel:telegram", "--ask", token)
    restart()
    remote.restore(conn, ch, time.time(), quiet)
    remote.flush(conn, ch, time.time(), CHAT)
    assert len(ch.buttons) == 1 and state(conn, token) == "sent"


def test_after_a_restart_an_open_prompt_gets_new_buttons_once(disp):  # noqa: F811
    conn, calls = disp
    ch = ButtonChannel()
    old = ask(conn, ch)
    old_post = ch_ext(ch)
    remote.restore(conn, ch, 110.0, quiet)                               # 같은 listen 이 보낸 것은 그대로
    remote.flush(conn, ch, 110.0, CHAT)
    assert len(ch.buttons) == 1
    restart()
    for now in (120.0, 123.0, 200.0):
        remote.restore(conn, ch, now, quiet)
        remote.flush(conn, ch, now, CHAT)
    new = sent_token(conn)
    assert new != old and len(ch.buttons) == 2 and state(conn, old) == "reissued"
    assert [e[0] for e in ch.edits] == [old_post] and "새 확인 버튼" in ch.edits[0][1]
    assert len(forwarded(conn)) == 1                                     # dispatcher 에 또 알리지 않음
    press(conn, ch, f"ra:{old}:y", old_post, 210.0)
    assert calls["keys"] == []
    press(conn, ch, f"ra:{new}:y", ch_ext(ch), 211.0)
    assert ch.answers[-1] == "✅ 허용함"


def test_a_long_command_also_comes_back_after_a_restart_with_its_full_text(env):  # noqa: F811
    conn, calls = env
    ch = ButtonChannel()
    ask(conn, ch, data={"command": LONG})
    assert len(ch.buttons) == 1
    calls["screen"] = dialog(LONG)
    restart()
    ch.sent.clear()
    remote.restore(conn, ch, 120.0, quiet)
    remote.flush(conn, ch, 120.0, CHAT)
    assert len(ch.buttons) == 2 and "evil.py" in "".join(ch.sent[:-1])


def test_a_prompt_that_closed_during_the_restart_gets_no_new_buttons(env):  # noqa: F811
    conn, calls = env
    ch = ButtonChannel()
    token = ask(conn, ch)
    restart()
    calls["screen"] = "$ "
    remote.restore(conn, ch, 120.0, quiet)
    assert len(ch.buttons) == 1 and state(conn, token) == "sent"
    calls["screen"] = dialog("uv run pytest -q")                         # 화면을 잠깐 못 읽었던 것이면 조금 뒤에 다시 봄
    remote.restore(conn, ch, 121.0, quiet)
    assert state(conn, token) == "sent"
    remote.restore(conn, ch, 120.0 + remote.LOOK_SEC, quiet)
    assert state(conn, token) == "reissued"


def test_a_new_prompt_does_not_wait_for_the_round(disp):  # noqa: F811
    conn, _ = disp
    ch = ButtonChannel()
    quick = quicksend.QuickSend(conn, ch, quiet)
    quick.rest(threading.Event(), 0.01)
    at = []
    send = ch.send_buttons
    ch.send_buttons = lambda *a, **k: (at.append(time.monotonic()), send(*a, **k))[1]
    start, now = time.monotonic(), time.time()

    def hooks():
        time.sleep(0.1)
        perm(store.connect(), now - 6)
        notify(now)
    th = threading.Thread(target=hooks)
    th.start()
    quick.rest(threading.Event(), 1.5)
    th.join()
    assert len(at) == 1 and at[0] - start < 1.0


def test_the_quick_path_looks_at_a_prompt_that_stays_queued_only_once(env, monkeypatch):  # noqa: F811
    conn, _ = env
    calls = []
    monkeypatch.setattr(ingress, "remote_flush", lambda *_a, **_k: calls.append(1))
    perm(conn, time.time() - 6)
    notify(time.time())
    quick = quicksend.QuickSend(conn, ButtonChannel(), quiet)
    for _ in range(3):
        quick.rest(threading.Event(), 0.3)
    assert calls == [1]


def relayed(conn, ch, now, wait="20"):
    """옛 설정: dispatcher 에 넘어간 권한 확인."""
    with conn:
        store.set_setting(conn, remote.VIA_DISPATCHER, "on")
        store.set_setting(conn, remote.RELAY_MAX, wait)
    token = ask(conn, ch, now)
    assert state(conn, token) == "forwarded" and ch.sent == []
    return token


def picked_up(conn, token, now):
    mid = conn.execute("SELECT forward_msg FROM remote_ask WHERE token = ?", (token,)).fetchone()[0]
    with conn:
        mailbox.mark_delivered(conn, [mid], "disp", "hook-inject", now)


def test_with_the_old_setting_the_dispatcher_keeps_a_prompt_as_long_as_it_wants(disp):  # noqa: F811
    conn, _ = disp
    ch = ButtonChannel()
    with conn:
        store.set_setting(conn, remote.VIA_DISPATCHER, "on")
    token = ask(conn, ch)
    picked_up(conn, token, 110.0)
    remote.flush(conn, ch, 400.0, CHAT)
    assert ch.sent == [] and state(conn, token) == "forwarded"


@pytest.mark.parametrize("picked", [False, True])
def test_a_prompt_the_dispatcher_does_not_send_in_time_goes_out_by_itself(disp, picked):  # noqa: F811
    conn, _ = disp
    ch = ButtonChannel()
    token = relayed(conn, ch, 100.0)
    if picked:
        picked_up(conn, token, 110.0)
    remote.flush(conn, ch, 126.0, CHAT)
    assert ch.sent == []
    for now in (127.0, 130.0, 200.0):
        remote.flush(conn, ch, now, CHAT)
    assert len(ch.sent) == 1 and state(conn, token) == "sent" and "이미 보냄" in forwarded(conn)[-1]


def test_late_buttons_are_not_sent_for_a_prompt_that_was_answered_or_is_risky(disp):  # noqa: F811
    conn, _ = disp
    ch = ButtonChannel()
    token = relayed(conn, ch, 100.0)
    hook.handle("claude", {"session_id": "s1", "hook_event_name": "UserPromptSubmit", "cwd": "/tmp", "prompt": "x"}, 115.0)
    remote.flush(conn, ch, 130.0, CHAT)
    assert ch.sent == [] and state(conn, token) == "stale"
    risky = ask(conn, ch, 200.0, data={"command": "git push origin main"})
    picked_up(conn, risky, 210.0)
    remote.flush(conn, ch, 240.0, CHAT)
    assert ch.sent == [] and state(conn, risky) == "forwarded"


def test_an_ask_that_crosses_the_late_buttons_sends_only_its_text(disp, monkeypatch, capsys):  # noqa: F811
    conn, _ = disp
    ch = ButtonChannel()
    now = time.time()
    token = relayed(conn, ch, now - 40)
    remote.flush(conn, ch, now - 5, CHAT)
    assert len(ch.buttons) == 1
    disp_cli(monkeypatch, "send", "설명", "--to", "channel:telegram", "--ask", token)
    assert "이미 보냈거나" in capsys.readouterr().err
    ingress.flush_outbound(conn, ch, time.time(), log=quiet)
    remote.flush(conn, ch, time.time(), CHAT)
    assert ch.sent[-1] == "설명" and len(ch.buttons) == 1 and state(conn, token) == "sent"
    disp_cli(monkeypatch, "send", "못 받았대서 다시", "--to", "channel:telegram", "--ask", token)
    capsys.readouterr()
    ingress.flush_outbound(conn, ch, time.time(), log=quiet)
    assert len(ch.buttons) == 2 and state(conn, token) == "reissued"


def test_the_dispatcher_is_woken_soon_and_others_as_before(disp, monkeypatch, capsys):  # noqa: F811
    from stoner import adapters
    conn, _ = disp
    for sid, soon in (("disp", True), ("s1", False)):
        with conn:
            conn.execute("UPDATE agent_session SET claude_stop_pending = 1 WHERE session_id = ?", (sid,))
        sent = []

        def later():
            time.sleep(0.2)
            c = store.connect()
            with c:
                ingress.tell(c, sid, "깨움", time.time())
            sent.append(time.monotonic())
        th = threading.Thread(target=later)
        th.start()
        assert adapters.wait_and_wake(sid, 300, poll=2.0) == 2
        th.join()
        assert (time.monotonic() - sent[0] < 1.0) is soon


def test_late_buttons_that_keep_failing_are_not_posted_over_and_over(disp):  # noqa: F811
    conn, _ = disp
    ch = ButtonChannel()
    tries = []

    def down(*_a, **_k):
        tries.append(1)
        raise OSError("reset")
    ch.send_buttons = down
    token = relayed(conn, ch, 100.0)
    for now in range(127, 400, 10):
        remote.flush(conn, ch, float(now), CHAT)
    assert len(tries) == 1 and "실패" in forwarded(conn)[-1] and len(forwarded(conn)) == 2
    assert state(conn, token) == "failed"


@pytest.mark.parametrize("setting", ["on", "buttons"])
def test_after_a_restart_buttons_come_straight_with_any_setting(disp, setting):  # noqa: F811
    conn, _ = disp
    ch = ButtonChannel()
    ask(conn, ch)
    with conn:
        store.set_setting(conn, remote.VIA_DISPATCHER, setting)
    before = len(forwarded(conn))
    restart()
    remote.restore(conn, ch, 120.0, quiet)
    remote.flush(conn, ch, 120.0, CHAT)
    assert len(ch.buttons) == 2 and len(forwarded(conn)) == before


def test_with_default_settings_one_prompt_gives_one_button_post(disp, monkeypatch, capsys):  # noqa: F811
    """설정을 하나도 안 바꾼 채: dispatcher 가 알림을 읽고도 버릇대로 --ask 를 붙여도 쓸 수 있는 버튼은 하나."""
    conn, calls = disp
    assert conn.execute("SELECT COUNT(*) FROM setting WHERE key IN (?, ?)", (remote.VIA_DISPATCHER, remote.RELAY_MAX)).fetchone()[0] == 0
    ch = ButtonChannel()
    now = time.time()
    token = ask(conn, ch, now - 200)
    for later in (-190.0, -60.0, 0.0):                                   # 여러 회차·FORWARD_WAIT 가 지나도
        remote.restore(conn, ch, now + later, quiet)
        remote.flush(conn, ch, now + later, CHAT)
        ingress.flush_outbound(conn, ch, now + later, log=quiet)
    assert len(ch.sent) == len(ch.buttons) == 1 and len(forwarded(conn)) == 1
    disp_cli(monkeypatch, "send", "설명", "--to", "channel:telegram", "--ask", token)
    capsys.readouterr()
    ingress.flush_outbound(conn, ch, time.time(), log=quiet)
    live = conn.execute("SELECT COUNT(*) FROM remote_ask WHERE state = 'sent'").fetchone()[0]
    assert live == 1 and len(ch.buttons) - len(ch.edits) == 1
    press(conn, ch, f"ra:{sent_token(conn)}:y", ch_ext(ch), time.time())
    assert ch.answers[-1] == "✅ 허용함" and len(calls["keys"]) == 1
