"""A reply to a permission message allows nothing. What the user reads must fit the prompt as it is, not only its buttons."""
import time

import pytest

from stoner import direct, hook, ingress, mailbox, remote, store, waittab
from stoner.channels import Inbound
from tests.test_remote import CHAT, OWNER, SUBAGENT_BASH, ButtonChannel, _request, ch_ext, env, notify, perm, press  # noqa: F401  (fixture)

# ruff: noqa: F811  (fixtures)

WAITS, NOTHING = "버튼이나 컴퓨터에서 답해 주세요", "이 답장으로는 허용·거부되지 않음"


@pytest.fixture
def chat(env, monkeypatch):
    monkeypatch.setattr(remote, "from_channel", lambda conn, sid: True)
    conn, calls = env
    with conn:
        store.set_setting(conn, "lang", "ko")
        store.set_setting(conn, "slack_allowed_users", OWNER)
    return conn, calls, ButtonChannel(), time.time() - 20000


def say(conn, text, now, reply_to=None, channel="telegram", chat=CHAT):
    (_, routed), = ingress.ingest(conn, [Inbound(channel, f"{chat}:in{now}", chat, OWNER, "me", text, reply_to, False, True)], "1", channel, now)
    return routed


def posted(chat, where=CHAT, **kw):
    conn, _, ch, t0 = chat
    token = perm(conn, t0, **kw)
    notify(t0 + 6)
    remote.flush(conn, ch, t0 + 7, where)
    return token, conn.execute("SELECT external_id FROM remote_ask WHERE token = ?", (token,)).fetchone()[0]


def next_turn(calls, now):
    calls["screen"] = "❯ \n"
    hook.handle("claude", {"session_id": "s1", "cwd": "/tmp", "hook_event_name": "UserPromptSubmit", "prompt": "다른 일"}, now)


def test_the_buttons_expired_twice_and_the_prompt_is_open(chat):
    conn, _, ch, now = chat
    posted(chat)
    for _ in range(2):
        now += remote.ttl(conn) + 20
        remote.flush(conn, ch, now, CHAT)
    routed = say(conn, "허용", now + 5, ch.edits[-1][0])
    assert routed.status == "command" and WAITS in routed.reply
    assert "새 버튼" in say(conn, "/pending", now + 6).reply


def test_the_old_message_of_a_prompt_that_got_new_buttons(chat):
    conn, calls, ch, t0 = chat
    _, old = posted(chat)
    now = t0 + remote.ttl(conn) + 20
    remote.flush(conn, ch, now, CHAT)
    assert WAITS in say(conn, "응", now + 1, old).reply
    new, = conn.execute("SELECT token FROM remote_ask WHERE state = 'sent'").fetchone()
    press(conn, ch, f"ra:{new}:y", ch_ext(ch), now + 10)
    assert "이미 허용한 확인임" in say(conn, "응", now + 15, old).reply


def test_a_risky_command_that_was_only_announced(chat):
    conn, calls, _, t0 = chat
    _, card = posted(chat, data={"command": "git push origin main --force"})
    assert WAITS in say(conn, "네", t0 + 20, card).reply
    next_turn(calls, t0 + 60)
    routed = say(conn, "네", t0 + 3000, card)
    assert routed.status == "routed" and NOTHING in routed.reply
    assert "허용" not in say(conn, "그건 됐고 문서부터 고쳐 줘", t0 + 3001, card).reply


def test_away_mode_was_turned_off_and_the_prompt_is_open(chat):
    conn, _, ch, t0 = chat
    token, card = posted(chat)
    with conn:
        conn.execute("UPDATE remote_ask SET state = 'cancelled', mode = 'away' WHERE token = ?", (token,))
    remote.flush(conn, ch, t0 + 30, CHAT)
    assert WAITS in say(conn, "허용", t0 + 40, card).reply


@pytest.mark.parametrize("how", ["reissued", "danger"])
def test_a_thread_whose_prompt_is_over_takes_a_yes(chat, how):
    """In a Slack thread every message is a reply to the first one, also the answer to what the dispatcher asks there later."""
    conn, calls, ch, now = chat
    ch.name = "slack"
    _, card = posted(chat, "D1", **({"data": {"command": "git push origin main --force"}} if how == "danger" else {}))
    if how == "reissued":
        now += remote.ttl(conn) + 20
        remote.flush(conn, ch, now, "D1")
        remote._answer(conn, remote._rows(conn, "state = 'sent'")[0], "y", now + 5)
    next_turn(calls, now + 60)
    assert say(conn, "네", now + 900, card, "slack", card).status == "routed"


@pytest.mark.parametrize("channel", ["telegram", "slack"])
def test_a_reply_to_the_dispatcher_who_put_the_prompt_up(chat, channel):
    """The dispatcher asks "shall I allow it?" in its own words, and the buttons are in the next message."""
    conn, calls, ch, t0 = chat
    token = perm(conn, t0)
    notify(t0 + 6)
    where = CHAT if channel == "telegram" else "D1:100.1"
    with conn:
        conn.execute("UPDATE remote_ask SET state = 'forwarded', forwarded_at = ? WHERE token = ?", (t0 + 7, token))
        mid = mailbox.send(conn, kind="event", sender="desk", to_type="channel", to_value=channel, body="s1 이 pytest 를 돌리려 함. 허용할까요?", now=t0 + 8)
        remote.attach_asks(conn, mid, [token], "channel", t0 + 8)
        conn.execute("INSERT INTO outbound(message_id, channel, thread_ref, external_id, status, attempts, updated_at) VALUES(?, ?, ?, ?, 'sent', 1, ?)",
                     (mid, channel, where, where.split(":")[0] + ":100.2", t0 + 8))
    ch.name = channel
    ch._ext = lambda ref: ref.split(":")[0] + ":100.3"
    remote.post_asks(conn, ch, mid, where, t0 + 9)
    parent = CHAT + ":100.2" if channel == "telegram" else "D1:100.1"
    routed = say(conn, "허용", t0 + 20, parent, channel, where)
    assert routed.status == "routed" and WAITS in routed.reply and not routed.react
    next_turn(calls, t0 + 60)
    routed = say(conn, "네", t0 + 900, parent, channel, where)
    assert routed.react and "허용" not in routed.reply


def test_the_linked_session_has_ended(chat, monkeypatch):
    conn, _, _, t0 = chat
    _, card = posted(chat)
    monkeypatch.setattr(direct, "alive", lambda *a: False)
    with conn:
        direct.link(conn, "telegram", CHAT, "s1", t0)
    said = say(conn, "응", t0 + 20, card).reply
    assert "연결을 풂" in said and "보내지 않음" in said and "로 보냄" not in said


def test_the_prompt_of_a_session_that_ended_is_not_counted(chat):
    conn, *_, t0 = chat
    posted(chat)
    assert "확인창 1개는 그대로임" in say(conn, "네", t0 + 20).reply
    with conn:
        conn.execute("UPDATE agent_session SET ended_at = ? WHERE session_id = 's1'", (t0 + 30,))
    assert "확인창" not in say(conn, "네", t0 + 40).reply


def test_a_reply_to_an_answered_prompt_names_the_one_that_waits_now(chat):
    conn, _, ch, t0 = chat
    token, card = posted(chat)
    press(conn, ch, f"ra:{token}:y", ch_ext(ch), t0 + 10)
    assert "열려 있는" not in say(conn, "응", t0 + 12, card).reply
    with conn:
        conn.execute("INSERT INTO agent_session(session_id, agent, started_at, last_seen_at) VALUES('s2', 'claude', 1, ?)", (t0 + 20,))
        conn.execute("INSERT INTO session_wait(session_id, reason, since) VALUES('s2', 'permission', ?)", (t0 + 20,))
    said = say(conn, "허용", t0 + 30, card).reply
    assert "이미 허용한 확인임" in said and "확인창 1개는 그대로임" in said


@pytest.mark.parametrize("mode", ["away", "away-key"])
def test_stoner_denied_it_because_nobody_answered(chat, mode):
    conn, calls, ch, t0 = chat
    token, card = posted(chat)
    with conn:
        conn.execute("UPDATE remote_ask SET mode = ?, state = ? WHERE token = ?", (mode, "timeout" if mode == "away" else "sent", token))
    now = t0 + remote.ttl(conn) + 200
    remote.flush(conn, ch, now, CHAT)
    assert "답이 없어 거부함" in ch.edits[-1][1]
    calls["screen"] = "❯ \n"
    routed = say(conn, "허용", now + 20, card)
    assert routed.status == "routed" and NOTHING in routed.reply and WAITS not in routed.reply and "열려 있는" not in routed.reply
    assert "확인창" not in say(conn, "네", now + 30).reply


def test_away_mode_could_not_deny_it(chat, monkeypatch):
    conn, _, ch, t0 = chat
    token, card = posted(chat)
    with conn:
        conn.execute("UPDATE remote_ask SET mode = 'away-key' WHERE token = ?", (token,))
    monkeypatch.setattr(remote, "_deny_on_screen", lambda *a: False)
    now = t0 + remote.ttl(conn) + 200
    remote.flush(conn, ch, now, CHAT)
    assert WAITS in say(conn, "허용", now + 20, card).reply


def test_the_thread_is_linked_to_another_session(chat, monkeypatch):
    """The buttons of s1 are in a thread that now talks to s2. A yes to s2 goes to s2."""
    conn, _, ch, t0 = chat
    ch.name = "slack"
    _, card = posted(chat, "D1")
    with conn:
        conn.execute("UPDATE remote_ask SET thread_ref = ?", (card,))
        conn.execute("INSERT INTO agent_session(session_id, agent, started_at, last_seen_at) VALUES('s2', 'claude', 1, ?)", (t0,))
        direct.link(conn, "slack", card, "s2", t0 + 10)
    monkeypatch.setattr(direct, "alive", lambda *a: True)
    assert say(conn, "네", t0 + 20, "D1:1.1", "slack", card).status == "routed"
    assert conn.execute("SELECT to_value FROM message WHERE sender = 'external:slack'").fetchall() == [("s2",)]


def test_a_subagent_that_stoner_denied_needs_nobody(chat):
    conn, calls, ch, t0 = chat
    token = _request(t0, "Bash", {"command": "touch one.txt"}, agent="a1")
    calls["screen"] = SUBAGENT_BASH
    with conn:
        conn.execute("UPDATE remote_ask SET state = 'queued', mode = 'away-key' WHERE token = ?", (token,))
    remote.flush(conn, ch, t0 + 1, CHAT)
    now = t0 + remote.ttl(conn) + 200
    remote.flush(conn, ch, now, CHAT)
    assert "답이 없어 거부함" in ch.edits[-1][1]
    calls["screen"] = "❯ \n"
    for minute in range(1, 4):
        remote.flush(conn, ch, now + minute * 60, CHAT)
    assert not waittab.waiting(conn, "s1")
