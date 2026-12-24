"""A yes or a no written as a message neither answers a permission prompt nor reaches the agent as a consent."""
import json
import time

import pytest

from stoner import mailbox, store, top, top_message, top_web_write
from tests.test_ingress import FakeChannel, ingest, msg
from tests.test_top_codex import command, owner, start  # noqa: F401  (fixture)
from tests.test_top_web import browser_api, dispatcher_page, seeded  # noqa: F401  (fixtures)

# ruff: noqa: F811  (fixtures)


def prompt(conn, sid="web-sid", token="p1", now=None):
    now = now or time.time() - 5
    with conn:
        conn.execute("INSERT INTO session_wait(session_id, reason, since) VALUES(?, 'permission', ?) ON CONFLICT(session_id) DO UPDATE "
                     "SET reason='permission', since=excluded.since, cleared_at=NULL", (sid, now))
        conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,danger,state,created_at,thread_ref,external_id) "
                     "VALUES (?, ?, 'permission', 'Bash', 'rm -rf build', 'rm -rf', 'sent', ?, '55', ?)", (token, sid, now, "ask-" + token))


def close(conn, sid="web-sid", token="p1", answer="n"):
    with conn:
        conn.execute("UPDATE session_wait SET cleared_at=? WHERE session_id=?", (time.time(), sid))
        conn.execute("UPDATE remote_ask SET state='done', answer=?, answered_at=? WHERE token=?", (answer, time.time(), token))


def mail(conn, sid="web-sid"):
    return [body for body, in conn.execute("SELECT body FROM message WHERE to_value=? AND (sender='user' OR sender LIKE 'external:%') "
                                           "AND id!='msg' ORDER BY rowid", (sid,))]


@pytest.mark.parametrize("text", ["허용", "거부", "응", "네", "ㅇㅇ", "ok", "OK!", "yes", "y", "n", "1", "2", " 네, 허용해 주세요. ", "승인합니다",
                                  "진행해줘", "한 번만 허용", "allow once", "go ahead", "아니요", "안 돼요", "Yes please"])
def test_words_that_read_as_a_decision(text):
    assert top_message.decides(text)


@pytest.mark.parametrize("text", ["지우지 말고 build 폴더만 옮겨 줘", "네 그런데 dist 는 왜 지우나요?", "ok 다음은 문서도 고쳐줘", "1번 파일만", "왜?", "잠깐",
                                  "yes, but keep the dist folder", "no idea what this does", "허용 목록에 pytest 를 넣어 줘", "12", "y" * 4000, "네 " * 2000])
def test_ordinary_text_is_not_a_decision(text):
    started = time.perf_counter()
    assert not top_message.decides(text)
    assert time.perf_counter() - started < .5


def post(api, sid, body, **extra):
    status, _, raw = api("/api/messages", method="POST", same_origin=True, payload={"to": sid, "subject": "", "body": body, **extra})
    return status, json.loads(raw)


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_the_server_keeps_a_decision_out_of_the_mail(browser_api, seeded):
    conn, _ = seeded
    prompt(conn)
    status, said = post(browser_api, "web-sid", "허용")
    assert (status, said["error"]) == (409, "decideInPrompt")
    status, said = post(browser_api, "web-sid", "dist 는 남겨 줘")
    assert status == 200
    close(conn)
    status, said = post(browser_api, "web-sid", "네", prompted=True)
    assert (status, said["error"]) == (409, "promptClosed")
    assert mail(conn) == ["dist 는 남겨 줘"]
    assert post(browser_api, "web-sid", "네")[0] == 200  # with no prompt in view it is an ordinary message
    assert post(browser_api, "web-sid", "네", prompted="yes")[0] == 400


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_the_page_keeps_the_words_and_points_at_the_prompt(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    conn, tid = seeded
    prompt(conn)
    page.reload()
    page.locator(f'#rows [data-id="{tid}"] .row-title').click()
    field, status = page.locator("#reply-body"), page.locator("#reply-status")
    field.fill("허용")
    field.press("Enter")
    expect(status).to_contain_text("Allow or deny in the prompt")
    expect(field).to_have_value("허용")
    expect(page.locator(".task-ask-actions input")).to_be_focused()
    close(conn)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(page.locator(".task-ask-allow")).to_have_count(0)
    field.press("Enter")
    expect(status).to_contain_text("the prompt has closed")
    expect(field).to_have_value("허용")
    assert mail(conn) == []
    field.press("Enter")  # after that notice it is a message
    expect(field).to_have_value("")
    assert mail(conn) == ["허용"]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_the_list_says_the_answer_and_not_what_was_written_before_it(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    conn, _ = seeded
    now = time.time()
    with conn:
        root = mailbox.send(conn, kind="handoff", sender="desk", to_type="session", to_value="web-sid", subject="Clean", body="Brief",
                            sender_verified=True, now=now - 60)
        mailbox.mark_delivered(conn, [root], "web-sid", "hook-inject", now - 60)
        mailbox.ack(conn, root, "web-sid", now - 60, "accepted")
    task, = (row[0] for row in conn.execute("SELECT id FROM task WHERE handoff_id=?", (root,)))
    prompt(conn)
    with conn:
        top_message.send(conn, "web-sid", "Yes, but keep dist", now - 1, reply_to=root)
    close(conn)
    page.reload()
    snippet = page.locator(f'#rows [data-id="{task}"] .task-snippet')
    expect(snippet).to_contain_text("Denied")
    expect(snippet).not_to_contain_text("Yes")
    with conn:
        top_message.send(conn, "web-sid", "Try again later", time.time(), reply_to=root)
    page.reload()
    expect(snippet).to_contain_text("Try again later")


@pytest.fixture
def telegram(seeded, monkeypatch):
    from stoner import direct
    conn, _ = seeded
    monkeypatch.setattr(direct, "alive", lambda c, sid: True)
    with conn:
        store.set_setting(conn, "telegram_allowed_users", "42")
        store.set_setting(conn, "lang", "ko")
    return conn, FakeChannel()


@pytest.mark.parametrize("linked", [True, False])
def test_telegram_does_not_pass_a_decision_on_to_the_session(telegram, linked):
    from stoner import direct
    conn, channel = telegram
    if linked:
        with conn:
            direct.link(conn, "telegram", "55", "web-sid", time.time())
    say = (lambda text: text) if linked else (lambda text: "/to session:web-sid " + text)
    prompt(conn)
    (_, routed), = ingest(conn, channel, msg(1, say("허용"), author="42"), now=time.time())
    assert routed.status == "command" and "/pending" in channel.sent[-1][1]
    ingest(conn, channel, msg(2, say("dist 는 남겨 줘"), author="42"), now=time.time())
    close(conn)
    ingest(conn, channel, msg(3, say("응"), author="42", reply_to="ask-p1"), now=time.time())
    assert "닫혀" in channel.sent[-1][1]
    assert [text.splitlines()[-1] for text in mail(conn)] == ["dist 는 남겨 줘"]
    ingest(conn, channel, msg(4, say("응"), author="42"), now=time.time())
    assert mail(conn)[-1] == "응"


def test_the_terminal_dashboard_keeps_the_draft(seeded, monkeypatch):
    conn, _ = seeded
    monkeypatch.setattr(top.adapters, "deliver_later", lambda sid=None: None)
    prompt(conn)
    app = top.App("/r", 5)
    app.message_session("web-sid")
    app.compose_key("y")
    app.compose_key("\n")
    assert app.compose["text"] == "y" and "prompt" in app.message and not mail(conn)
    close(conn)
    app.compose_key("\n")
    assert app.compose["text"] == "y" and "closed" in app.message and not mail(conn)
    app.compose_key("\n")
    assert mail(conn) == ["y"]


def test_a_decision_is_not_queued_for_codex(owner):
    m, _ = start(owner)
    m.read(command(m))
    with pytest.raises(top_web_write.Rejected) as refused:
        m.post({**m.target(), "mode": "queue", "body": "허용"})
    assert refused.value.args[1] == "decideInPrompt" and not m.queued
    m.post({**m.target(), "mode": "queue", "body": "Then write the notes"})
    assert m.queued
