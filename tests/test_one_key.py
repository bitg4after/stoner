"""One request takes one key, however many places answer it at once. A second key could allow the prompt that comes next."""
import threading
import time
from types import SimpleNamespace

import pytest

from stoner import hook, ingress, remote, runask, store, tabscreen, top_web_write
from stoner.channels import Inbound
from tests.test_remote import (  # noqa: F401  (fixture)
    CHAT, ONE, OWNER, SUBAGENT_BASH, ButtonChannel, _request, ch_ext, env, notify, perm, state)

# ruff: noqa: F811  (fixtures)


@pytest.fixture
def asked(env, monkeypatch):
    """A request that was posted with buttons. Reading the screen and pressing take a moment, as they do in a terminal."""
    conn, calls = env
    monkeypatch.setattr(remote, "from_channel", lambda conn, sid: True)
    token = perm(conn, 100.0)
    notify(101.0)
    ch = ButtonChannel()
    remote.flush(conn, ch, 102.0, CHAT)
    with conn:  # the web answers by the real clock
        conn.execute("UPDATE remote_ask SET created_at = ?, sent_at = ? WHERE token = ?", (time.time() - 3, time.time() - 2, token))
        conn.execute("UPDATE session_wait SET since = ?", (time.time() - 3,))
    assert state(conn, token) == "sent"
    screen, cmux = remote._screen, remote._cmux
    monkeypatch.setattr(remote, "_screen", lambda *a, **kw: (time.sleep(.02), screen(*a, **kw))[1])


    def key(*a):
        time.sleep(.08)
        if a[-1] == "escape" or a[-1] == "d" and calls["keys"] and calls["keys"][-1][-1] == "ctrl+x":  # a denial closes the prompt
            calls["screen"] = calls.get("after", "⎿  Interrupted\n❯ ")
        return cmux(*a)
    monkeypatch.setattr(remote, "_cmux", key)
    return conn, calls, token, ch_ext(ch)


def web(token, ext, answer="y"):
    return top_web_write.save("/api/sessions/s1/answer", {"token": token, "answer": answer, "confirm": "허용"})["result"]


def telegram(token, ext, answer="y"):
    conn = store.connect()
    try:
        m = Inbound("telegram", f"cb:{threading.get_ident()}:{time.time()}", CHAT, OWNER, "me", f"ra:{token}:{answer}", ext, False, True,
                    callback_id="cb")
        return ingress.ingest(conn, [m], "1", "telegram", time.time())[0][1].callback
    finally:
        conn.close()


def code(token, ext, answer="y"):
    """The button or the code of a risky command. It is answered before listen has written anything, so nothing is locked yet."""
    conn = store.connect()
    try:
        with conn:
            ask = SimpleNamespace(token=token, channel="telegram", thread_ref=CHAT, expires_at=time.time() + 60)
            return runask.answer(ingress._OneTx(conn), "telegram", CHAT, ask, answer == "n", time.time(), edit_code=False)
    finally:
        conn.close()


def auto_deny(token, ext):
    """What listen does by itself when nobody answers."""
    conn = store.connect()
    try:
        return "🚫" if remote._deny_on_screen(conn, remote._rows(conn, "token = ?", (token,))[0]) else "-"
    finally:
        conn.close()


@pytest.mark.parametrize("gap", [0, .02, .05, .1])
@pytest.mark.parametrize("pair", [(web, telegram), (telegram, web), (web, code), (code, web), (web, auto_deny), (auto_deny, web)],
                         ids=lambda pair: "+".join(f.__name__ for f in pair))
def test_two_answers_send_one_key(asked, pair, gap):
    answer_together(asked, pair, gap)


def answer_together(asked, pair, gap):
    conn, calls, token, ext = asked
    if code in pair:
        with conn:
            conn.execute("UPDATE remote_ask SET danger = '삭제' WHERE token = ?", (token,))
    said, gate = {}, threading.Barrier(2)

    def run(n):
        gate.wait()
        time.sleep(n * gap)
        try:
            said[n] = pair[n](token, ext)
        except Exception as e:
            said[n] = repr(e)
    threads = [threading.Thread(target=run, args=(n,)) for n in (0, 1)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    print("SAID", len(calls["keys"]), said)
    assert len(calls["keys"]) == 1, said
    if auto_deny not in pair and screen_key not in pair:
        assert conn.execute("SELECT state, answer FROM remote_ask WHERE token = ?", (token,)).fetchone() == ("done", "y")
    assert sum("✅" in text or "🚫" in text for text in said.values()) == 1, said


def claimed(conn, token):
    return conn.execute("SELECT state, answer FROM remote_ask WHERE token = ?", (token,)).fetchone()


def test_a_key_that_did_not_go_in_can_be_sent_again(asked):
    conn, calls, token, ext = asked
    calls["ok"] = False
    assert "키 입력 실패" in web(token, ext)
    assert claimed(conn, token) == ("sent", None)
    calls["ok"] = True
    assert "✅" in telegram(token, ext)
    assert claimed(conn, token) == ("done", "y")


def test_an_error_while_pressing_gives_the_turn_back(asked, monkeypatch):
    conn, calls, token, ext = asked
    monkeypatch.setattr(remote, "press", lambda *a: 1 / 0)
    with conn:
        conn.execute("UPDATE remote_ask SET danger = '삭제' WHERE token = ?", (token,))
    with pytest.raises(ZeroDivisionError):
        code(token, ext)
    assert claimed(conn, token) == ("sent", None)


def test_a_process_that_died_while_pressing_blocks_for_a_minute_only(asked):
    conn, calls, token, ext = asked
    with conn:
        conn.execute("UPDATE remote_ask SET answer = ? WHERE token = ?", (f"claim:{time.time() - 5}:x", token))
    assert "이미 답함" in web(token, ext) and not calls["keys"]
    with conn:
        conn.execute("UPDATE remote_ask SET answer = ? WHERE token = ?", (f"claim:{time.time() - remote.CLAIM_SEC - 1}:x", token))
    assert "✅" in web(token, ext) and len(calls["keys"]) == 1


def test_the_result_is_kept_when_the_database_is_busy_after_the_key(asked, monkeypatch):
    """The web waits .4 s for the database. A key that went in without a record would leave the request open."""
    conn, calls, token, ext = asked
    pressed, holding = remote.press, threading.Event()

    def hold():
        other = store.connect()
        other.execute("BEGIN IMMEDIATE")
        holding.set()
        time.sleep(1.2)
        other.rollback()
        other.close()

    def press(*a):
        threading.Thread(target=hold).start()
        holding.wait(5)
        return pressed(*a)
    monkeypatch.setattr(remote, "press", press)
    assert "✅" in web(token, ext)
    assert claimed(conn, token) == ("done", "y")


def test_a_request_that_is_being_answered_is_not_closed_as_unanswered(asked):
    """While away nobody answered in time, but the answer is on its way."""
    conn, calls, token, ext = asked
    old = time.time() - remote.ttl(conn) - 5
    with conn:
        conn.execute("UPDATE remote_ask SET mode = 'away-key', created_at = ?, answer = ? WHERE token = ?", (old, f"claim:{time.time()}:x", token))
        conn.execute("UPDATE session_wait SET since = ?", (old,))
    remote.flush(conn, ButtonChannel(), time.time(), CHAT)
    assert claimed(conn, token)[0] == "sent" and not calls["keys"]


def test_no_escape_into_a_cut_prompt_that_may_be_of_the_main_conversation(env):
    """Escape stops the main conversation. Only the head of a prompt says that it is of a subagent."""
    conn, calls = env
    token = _request(time.time() - 5, "Bash", ONE, agent="a1")
    with conn:
        conn.execute("UPDATE remote_ask SET state = 'sent' WHERE token = ?", (token,))
    calls["screen"] = " Do you want to proceed?\n ❯ 1. Yes\n   2. No\n\n Esc to cancel"
    said = remote._answer(conn, remote._rows(conn, "token = ?", (token,))[0], "n", time.time())[0]
    assert "확인하지 못해 보내지 않음" in said and not calls["keys"] and claimed(conn, token) == ("sent", None)
    calls["screen"] = SUBAGENT_BASH
    assert "거부함" in remote._answer(conn, remote._rows(conn, "token = ?", (token,))[0], "n", time.time())[0]
    assert len(calls["keys"]) == 1


FINISHED = {"session_id": "s1", "cwd": "/tmp", "hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_use_id": "t",
            "tool_input": {"command": "uv run pytest -q", "description": "테스트"}, "tool_response": {}}


@pytest.mark.parametrize("meanwhile", ["finished", "notified"])
def test_the_answer_is_kept_when_the_state_changes_while_the_key_is_sent(asked, monkeypatch, meanwhile):
    """A hook or the listener may write the row between the key and its record."""
    conn, calls, token, ext = asked
    pressed = remote.press
    if meanwhile == "notified":
        with conn:
            conn.execute("UPDATE remote_ask SET state = 'recorded', external_id = NULL, sent_at = NULL WHERE token = ?", (token,))

    def press(*a):
        sent = pressed(*a)
        if meanwhile == "finished":
            hook.handle("claude", FINISHED, time.time())
            remote.flush(store.connect(), ButtonChannel(), time.time(), CHAT)
        else:
            with conn:
                conn.execute("UPDATE remote_ask SET state = 'queued' WHERE token = ?", (token,))
        return sent
    monkeypatch.setattr(remote, "press", press)
    assert "✅" in web(token, ext)
    assert claimed(conn, token) == ("done", "y")
    ch = ButtonChannel()
    remote.flush(conn, ch, time.time(), CHAT)
    assert not ch.buttons  # no buttons for what was allowed


def screen_key(token, ext, key="1"):
    shown = tabscreen.fingerprint(remote._screen(None))
    result = top_web_write.save("/api/sessions/s1/keys", {"hash": shown, "key": key})
    return "✅" if result["sent"] else result["result"]


@pytest.mark.parametrize("gap", [0, .05, .15])
@pytest.mark.parametrize("pair", [(screen_key, telegram), (telegram, screen_key), (screen_key, auto_deny), (auto_deny, screen_key)],
                         ids=lambda pair: "+".join(f.__name__ for f in pair))
def test_a_key_of_the_screen_view_takes_its_turn_too(asked, pair, gap):
    answer_together(asked, pair, gap)


@pytest.mark.parametrize("gap", [0, .12, .3])
def test_a_second_screen_key_waits_until_the_screen_had_time_to_change(asked, gap):
    """Two windows of the dashboard, or a quick double press, while the terminal still shows the prompt that was answered."""
    answer_together(asked, (screen_key, screen_key), gap)


def test_keys_of_the_screen_view_follow_each_other(asked):
    conn, calls, token, ext = asked
    for key in ("down", "up", "y"):  # what "y" does here is not certain, so it is no answer on record
        assert screen_key(token, ext, key) == "✅"
        assert (claimed(conn, token)[1] is None) == (key != "y")  # an arrow closes no prompt: a code of the channel works at once
    assert len(calls["keys"]) == 3
    assert "이미 답함" in telegram(token, ext)  # the screen may not have changed yet
    time.sleep(remote.LINGER_SEC + .1)
    assert "✅" in telegram(token, ext)


def test_a_turn_that_ran_out_does_not_press(asked, monkeypatch):
    """The Mac slept, or reading the screen took a minute: somebody else may have taken the turn."""
    conn, calls, token, ext = asked
    confirmed = remote._confirmed

    def slow(*a, **kw):
        with conn:
            conn.execute("UPDATE remote_ask SET answer = 'claim:9999999999:other:' WHERE token = ?", (token,))
        return confirmed(*a, **kw)
    monkeypatch.setattr(remote, "_confirmed", slow)
    assert "이미 답함" in web(token, ext) and not calls["keys"]


def test_other_processes_can_write_while_the_key_is_sent(asked, monkeypatch):
    conn, calls, token, ext = asked
    pressed, free = remote.press, []

    def press(*a):
        other = store.connect(timeout=.1)
        other.execute("BEGIN IMMEDIATE")
        other.rollback()
        other.close()
        free.append(1)
        return pressed(*a)
    monkeypatch.setattr(remote, "press", press)
    assert "✅" in telegram(token, ext) and free


def test_a_long_wait_for_the_database_stays_long(asked):
    conn, calls, token, ext = asked
    waiting = store.connect(timeout=15)
    remote._deny_on_screen(waiting, remote._rows(waiting, "token = ?", (token,))[0])
    assert waiting.execute("PRAGMA busy_timeout").fetchone()[0] == 15000


def test_the_automatic_denial_keeps_its_turn_until_it_is_recorded(asked):
    conn, calls, token, ext = asked
    assert auto_deny(token, ext) == "🚫"
    assert "이미 답함" in web(token, ext) and len(calls["keys"]) == 1


def test_a_kind_is_not_allowed_after_the_web_denied(asked, monkeypatch):
    conn, calls, token, ext = asked
    with conn:
        conn.execute("UPDATE remote_ask SET grant_kind = 'Bash: uv run', grant_root = '/tmp' WHERE token = ?", (token,))

    def deny_first(*a):
        assert "거부" in web(token, ext, "n")
        return True
    monkeypatch.setattr(remote, "_grantable", deny_first)
    remote.answer_button(conn, CHAT, ext, f"ra:{token}:g", time.time(), author=f"telegram:{OWNER}")
    assert conn.execute("SELECT COUNT(*) FROM remote_grant").fetchone()[0] == 0 and len(calls["keys"]) == 1


@pytest.mark.parametrize("pair", [(web, web), (web, auto_deny), (auto_deny, web)], ids=lambda pair: "+".join(f.__name__ for f in pair))
def test_a_web_answer_after_the_channel_buttons_expired_is_one_key_too(asked, pair):
    conn, _, token, _ = asked
    with conn:  # the prompt is still on the screen, only the buttons in the channel are too old
        conn.execute("UPDATE remote_ask SET state = 'expired', created_at = created_at - 7200, sent_at = sent_at - 7200 WHERE token = ?", (token,))
        conn.execute("UPDATE session_wait SET since = since - 7200")
    answer_together(asked, pair, .02)


@pytest.mark.parametrize("entered", [True, False])
def test_the_notice_of_an_answer_hides_a_secret_in_the_session_title(asked, monkeypatch, entered):
    from stoner import answered
    conn, *_ = asked
    secret = "ghp_" + "a1B2" * 9
    with conn:
        conn.execute("UPDATE agent_session SET title = ? WHERE session_id = 's1'", (f"deploy with {secret}",))
        conn.execute("INSERT OR REPLACE INTO agent_session (session_id, agent, title, started_at, last_seen_at) VALUES ('d1', 'claude', 'dispatcher', 1, ?)",
                     (time.time(),))
    monkeypatch.setattr(remote, "live_dispatcher", lambda conn: "d1")
    with conn:
        sent = answered.announce(conn, "s1", "web", "허용", "✅ 허용함", time.time(), entered=entered)
    bodies = [conn.execute("SELECT body FROM message WHERE id = ?", (i,)).fetchone()[0] for i in sent]
    assert len(bodies) == (2 if entered else 1)
    assert all("deploy with" in body and secret not in body for body in bodies), bodies
