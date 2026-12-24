"""One request takes one key, however many places answer it at once. A second key could allow the prompt that comes next."""
import threading
import time
from types import SimpleNamespace

import pytest

from stoner import ingress, remote, runask, store, top_web_write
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
    monkeypatch.setattr(remote, "_cmux", lambda *a: (time.sleep(.08), cmux(*a))[1])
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
    if auto_deny not in pair:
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
