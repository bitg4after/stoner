"""A yes or a no written as a message neither answers a permission prompt nor reaches the agent as a consent."""
import json
import time
import unicodedata

import pytest

from stoner import mailbox, store, top, top_message, top_web_write
from tests.test_ingress import FakeChannel, ingest, msg
from tests.test_top_codex import command, owner, start  # noqa: F401  (fixture)
from tests.test_top_web import browser_api, dispatcher_page, seeded  # noqa: F401  (fixtures)

# ruff: noqa: F811  (fixtures)


def prompt(conn, sid="web-sid", token="p1", now=None, danger="rm -rf"):
    now = now or time.time() - 5
    with conn:
        conn.execute("INSERT INTO session_wait(session_id, reason, since, tool_use_id) VALUES(?, 'permission', ?, ?) ON CONFLICT(session_id) "
                     "DO UPDATE SET reason='permission', since=excluded.since, tool_use_id=excluded.tool_use_id, cleared_at=NULL", (sid, now, token))
        conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,danger,state,created_at,thread_ref,external_id,wait_key) "
                     "VALUES (?, ?, 'permission', 'Bash', 'rm -rf build', ?, 'sent', ?, '55', ?, ?)", (token, sid, danger, now, "ask-" + token, token))


def close(conn, sid="web-sid", token="p1", answer="n"):
    with conn:
        conn.execute("UPDATE session_wait SET cleared_at=? WHERE session_id=?", (time.time(), sid))
        conn.execute("UPDATE remote_ask SET state='done', answer=?, answered_at=? WHERE token=?", (answer, time.time(), token))


def mail(conn, sid="web-sid"):
    return [body for body, in conn.execute("SELECT body FROM message WHERE to_value=? AND (sender='user' OR sender LIKE 'external:%') "
                                           "AND id!='msg' ORDER BY rowid", (sid,))]


@pytest.mark.parametrize("text", ["허용", "거부", "응", "네", "ㅇㅇ", "ok", "OK!", "yes", "y", "n", "1", "2", " 네, 허용해 주세요. ", "승인합니다",
                                  "진행해줘", "한 번만 허용", "allow once", "go ahead", "아니요", "안 돼요", "Yes please",
                                  "그래", "좋아요", "네네", "응응", "ㄱㄱ", "진행하세요", "허용해도 돼", "허용한다", "1번", "하지마", "yeah", "do it", "allow it", "👍",
                                  "네。", "허용！", "\"허용\"", "네^^", unicodedata.normalize("NFD", "허용")])
def test_words_that_read_as_a_decision(text):
    assert top_message.decides(text)


@pytest.mark.parametrize("text", ["지우지 말고 build 폴더만 옮겨 줘", "네 그런데 dist 는 왜 지우나요?", "ok 다음은 문서도 고쳐줘", "1번 파일만", "왜?", "잠깐",
                                  "yes, but keep the dist folder", "no idea what this does", "허용 목록에 pytest 를 넣어 줘", "12", "do it tomorrow", "좋아요 그런데 하나만 더", "그래도 되나요?", "", "y" * 4000, "네 " * 2000, "네?", "응?", "1, 2, 3", "1.2", "취소?"])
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
    with conn:  # an older page marks what is written beside any question
        conn.execute("UPDATE remote_ask SET created_at=1, answered_at=1")
        conn.execute("UPDATE session_wait SET cleared_at=1")
    assert post(browser_api, "web-sid", "네", prompted=True)[0] == 200
    with conn:
        conn.execute("DELETE FROM message WHERE body='네'")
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
    expect(field).to_be_focused()
    close(conn)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(page.locator(".task-ask-allow")).to_have_count(0)
    field.press("Enter")
    expect(status).to_contain_text("the prompt has closed")
    expect(field).to_have_value("허용")
    field.press("Enter")  # a double press is not a second thought
    assert mail(conn) == []
    page.wait_for_timeout(1600)
    field.press("Enter")  # after that notice it is a message
    expect(field).to_have_value("")
    assert mail(conn) == ["허용"]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_the_list_says_the_answer_and_not_what_was_written_before_it(browser_api, seeded, dispatcher_page, monkeypatch):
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
        monkeypatch.setattr(top_message, "check_decision", lambda *a: None)  # what an earlier version sent
        top_message.send(conn, "web-sid", "Yes", now - 1, reply_to=root)
    close(conn)
    page.reload()
    snippet = page.locator(f'#rows [data-id="{task}"] .task-snippet')
    expect(snippet).to_contain_text("Denied")
    expect(snippet).not_to_contain_text("Yes")
    with conn:
        conn.execute("UPDATE message SET created_at = created_at - 3 WHERE sender = 'user'")
        conn.execute("UPDATE event_log SET ts = ts - 3 WHERE kind = 'top_message'")
        top_message.send(conn, "web-sid", "Yes, but keep dist", now - 2, reply_to=root)
    page.reload()
    expect(snippet).to_contain_text("Yes, but keep dist")  # a sentence says more than the answer to some prompt


def test_an_answered_prompt_does_not_hold_a_message_back(seeded):
    """The wait stays open while the allowed command runs, and there is no prompt to point at."""
    conn, _ = seeded
    prompt(conn)
    with conn:
        conn.execute("UPDATE remote_ask SET state='done', answer='y', answered_at=? WHERE token='p1'", (time.time(),))
        assert top_message.send(conn, "web-sid", "ok", time.time())
        conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,state,created_at) "
                     "VALUES ('p2','web-sid','permission','Bash','ls','sent',?)", (time.time(),))
        with pytest.raises(top_message.DecideInPrompt):
            top_message.send(conn, "web-sid", "ok", time.time())


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_the_chat_of_the_board_sends_no_decision_either(browser_api, seeded, dispatcher_page):
    from tests.test_top_board_answers import _ask, _close
    from tests.test_top_board_page import _card, _open, _refresh
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "web-sid", "b-1", 5, summary="ls")
    _open(page)
    _card(page, "session:web-sid").locator(".open").click()
    message = page.locator("#reply-body")
    message.fill("no")
    message.press("Enter")
    expect(page.locator("#reply-status")).to_contain_text("Allow or deny in the prompt")
    expect(message).to_be_focused()
    _close(conn, "b-1")
    _refresh(page)
    expect(page.locator("#board-pane .request")).to_have_count(0)
    message.press("Enter")
    expect(page.locator("#reply-status")).to_contain_text("the prompt has closed")
    expect(message).to_have_value("no")
    assert mail(conn) == []
    message.fill("no, use the other folder")
    message.press("Enter")
    expect(message).to_have_value("")
    assert mail(conn) == ["no, use the other folder"]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_a_yes_beside_a_question_that_is_no_prompt_is_a_message(browser_api, seeded, dispatcher_page):
    from tests.test_top_board_answers import _ask, _close
    from tests.test_top_board_page import _card, _open, _refresh
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "web-sid", "b-1", 30, summary="ls")  # a prompt a moment ago, which has nothing to do with it
    _close(conn, "b-1")
    _ask(conn, "web-sid", "c-1", 5, kind="choice", summary="Which folder?", options=["build", "dist"])
    _open(page)
    _card(page, "session:web-sid").locator(".open").click()
    message = page.locator("#reply-body")
    message.fill("yes")
    _close(conn, "c-1")
    _refresh(page)
    expect(page.locator("#board-pane .request")).to_have_count(0)
    message.press("Enter")
    expect(message).to_have_value("")
    assert mail(conn) == ["yes"]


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
    assert "이미 거부한 확인임" in channel.sent[-1][1]
    assert [text.splitlines()[-1] for text in mail(conn)] == ["dist 는 남겨 줘"]
    ingest(conn, channel, msg(4, say("응"), author="42"), now=time.time())
    assert mail(conn)[-1] == "응"


def test_telegram_checks_every_address_that_reaches_the_session(telegram):
    conn, channel = telegram
    prompt(conn)
    for n, to in enumerate(("ticket:WEB-1", "worktree:/r/web", "agent:codex")):
        ingest(conn, channel, msg(n, f"/to {to} 허용", author="42"), now=time.time())
        assert "/pending" in channel.sent[-1][1], to
    (_, routed), = ingest(conn, channel, msg(9, "/to role:dispatcher 응", author="42"), now=time.time())
    assert routed.message_id
    assert conn.execute("SELECT to_type FROM message WHERE sender LIKE 'external:%' AND id != 'msg'").fetchall() == [("role",)]


def test_telegram_resolves_short_and_continued_sessions_and_roles(telegram):
    conn, channel = telegram
    full, old = "0a1b2c3d-1111-4000-8000-000000000001", "0a1b2c3d-2222-4000-8000-000000000002"
    old = old.replace("0a1b2c3d", "9f8e7d6c")
    with conn:
        for sid, continued in ((full, None), (old, full)):
            conn.execute("INSERT INTO agent_session(session_id,agent,started_at,last_seen_at,continued_in) VALUES(?,'claude',1,1,?)", (sid, continued))
        conn.execute("INSERT INTO session_role(role, session_id, assigned_at) VALUES('reviewer', ?, 1)", (full,))
    prompt(conn, sid=full)
    for n, to in enumerate((f"session:{full}", "session:0a1b2c3d", f"session:{old}", "role:reviewer")):
        ingest(conn, channel, msg(n, f"/to {to} 허용", author="42"), now=time.time())
        assert "/pending" in channel.sent[-1][1], to
    assert mail(conn, full) == mail(conn, "0a1b2c3d") == []


def test_a_reply_to_the_prompt_of_another_session_goes_nowhere(telegram):
    from stoner import direct
    conn, channel = telegram
    with conn:
        direct.link(conn, "telegram", "55", "web-sid", time.time())
    prompt(conn, sid="other-sid", token="p2")
    ingest(conn, channel, msg(1, "허용", author="42", reply_to="ask-p2"), now=time.time())
    assert "버튼이나 컴퓨터에서" in channel.sent[-1][1] and mail(conn) == []


@pytest.mark.parametrize("text", ["허용", "응", "ok"])
def test_a_reply_of_yes_to_a_prompt_is_not_received_as_if_it_had_worked(telegram, text):
    """The usual chat, not linked to a session. It said "received → dispatcher", and the user believed that it was allowed."""
    conn, channel = telegram
    prompt(conn)
    (_, routed), = ingest(conn, channel, msg(1, text, author="42", reply_to="ask-p1"), now=time.time())
    assert routed.status == "command" and not routed.react
    assert "허용·거부되지 않으니" in channel.sent[-1][1] and "/pending" in channel.sent[-1][1]
    assert conn.execute("SELECT COUNT(*) FROM message WHERE body LIKE ?", (f"%{text}",)).fetchone()[0] == 0


@pytest.mark.parametrize("answer, said", [("y", "이미 허용한 확인임"), ("n", "이미 거부한 확인임"), (None, "이 답장으로는 허용·거부되지 않음 (열린")])
def test_a_reply_of_yes_to_a_prompt_that_is_over(telegram, answer, said):
    """In a Slack thread every message is a reply to the prompt, also the answer to what the dispatcher asks there later."""
    conn, channel = telegram
    prompt(conn)
    close(conn, answer=answer)
    if answer is None:
        with conn:
            conn.execute("UPDATE remote_ask SET state='stale', answered_at=NULL")
    (_, routed), = ingest(conn, channel, msg(1, "네", author="42", reply_to="ask-p1"), now=time.time())
    assert routed.status == "routed" and "접수" in channel.sent[-1][1] and said in channel.sent[-1][1]
    (_, routed), = ingest(conn, channel, msg(2, "그 결과도 정리해 줘", author="42", reply_to="ask-p1"), now=time.time())
    assert routed.react and said not in routed.reply


def test_yes_in_reply_to_the_dispatcher_has_no_note(telegram):
    conn, channel = telegram
    prompt(conn)
    (_, routed), = ingest(conn, channel, msg(1, "네", author="42", reply_to="a question of the dispatcher"), now=time.time())
    assert routed.react and "확인창" not in routed.reply


def test_a_sentence_in_reply_to_a_prompt_arrives_and_says_that_the_prompt_waits(telegram):
    conn, channel = telegram
    prompt(conn)
    (_, routed), = ingest(conn, channel, msg(1, "좋습니다 그렇게 진행해 주시면 됩니다", author="42", reply_to="ask-p1"), now=time.time())
    assert routed.status == "routed" and not routed.react
    assert "접수" in channel.sent[-1][1] and "이 답장으로는 허용·거부되지 않으니" in channel.sent[-1][1]
    ingest(conn, channel, msg(2, "내일 할 일도 정리해 줘", author="42"), now=time.time())
    assert "허용" not in channel.sent[-1][1] and "확인창" not in channel.sent[-1][1]


def test_yes_to_the_dispatcher_arrives_and_says_that_the_prompt_waits(telegram):
    conn, channel = telegram
    prompt(conn)
    (_, routed), = ingest(conn, channel, msg(1, "네", author="42"), now=time.time())
    assert routed.status == "routed" and "확인창 1개는 그대로임" in channel.sent[-1][1]
    close(conn)
    (_, routed), = ingest(conn, channel, msg(2, "네", author="42"), now=time.time())
    assert routed.react and "확인창" not in routed.reply


@pytest.mark.parametrize("browser_api", [True], indirect=True)
@pytest.mark.parametrize("danger", [None, "rm -rf"])
def test_enter_after_a_typed_no_never_allows(browser_api, seeded, dispatcher_page, danger):
    """The focus must not go to the buttons of the prompt: the first of them is Allow."""
    page, expect = dispatcher_page
    conn, tid = seeded
    prompt(conn, danger=danger)
    page.reload()
    answers = []
    page.on("request", lambda request: answers.append(request.url) if request.url.endswith("/answer") else None)
    page.locator(f'#rows [data-id="{tid}"] .row-title').click()
    field = page.locator("#reply-body")
    field.fill("거부")
    page.keyboard.press("Enter")
    expect(page.locator("#reply-status")).to_contain_text("Allow or deny in the prompt")
    for _ in range(3):
        page.keyboard.press("Enter")
    page.wait_for_timeout(1600)
    page.keyboard.press("Enter")
    page.keyboard.press("Space")
    page.wait_for_timeout(300)
    expect(field).to_be_focused()
    assert not answers and mail(conn) == []


@pytest.fixture
def terminal(seeded, monkeypatch):
    conn, _ = seeded
    typed = []
    monkeypatch.setattr(top.adapters, "deliver_later", lambda sid=None: None)
    monkeypatch.setattr(top.adapters, "herdr_agents", lambda: typed.append(1) or {})
    return conn, top.App("/r", 5), typed


def test_the_terminal_dashboard_keeps_the_draft(terminal):
    conn, app, _ = terminal
    prompt(conn)
    app.message_session("web-sid")
    app.compose_key("y")
    app.compose_key("\n")
    assert app.compose["text"] == "y" and "prompt" in app.message and not mail(conn)
    close(conn)
    app.compose_key("\n")
    assert app.compose["text"] == "y" and "closed" in app.message and not mail(conn)
    app.compose_key("\n")  # a double press is not a second thought
    assert not mail(conn)
    app.told_closed = (app.told_closed[0], time.time() - 2)
    app.compose_key("\n")
    assert mail(conn) == ["y"]


def test_the_notice_of_one_prompt_does_not_cover_the_next(terminal):
    conn, app, _ = terminal
    prompt(conn)
    app.message_session("web-sid")
    app.compose_key("y")
    close(conn)
    app.compose_key("\n")
    assert "closed" in app.message
    app.told_closed = ("y", time.time() - 2)
    prompt(conn, token="p2", now=time.time() - 1)
    close(conn, token="p2")
    app.compose_key("\n")
    assert "closed" in app.message and not mail(conn)
    for _ in range(3):  # a key that is held
        app.told_closed = ("y", time.time() - .9)
        app.compose_key("\n")
        assert time.time() - app.told_closed[1] < .5
    assert not mail(conn)


def test_the_terminal_dashboard_sends_ok_while_the_allowed_command_runs(terminal):
    conn, app, _ = terminal
    prompt(conn)
    with conn:
        conn.execute("UPDATE remote_ask SET state='done', answer='y', answered_at=?", (time.time() - 1,))
    app.message_session("web-sid")
    for key in "ok":
        app.compose_key(key)
    app.compose_key("\n")
    app.told_closed = (app.told_closed[0], time.time() - 2)
    app.compose_key("\n")
    assert mail(conn) == ["ok"]


@pytest.mark.parametrize("how", ["opened later", "kept draft", "direct input", "asks something else"])
def test_the_terminal_dashboard_remembers_the_prompt(terminal, how):
    conn, app, typed = terminal
    if how == "opened later":
        app.message_session("web-sid")
        prompt(conn, now=time.time())
    else:
        prompt(conn)
        app.message_session("web-sid")
    app.compose_key("y")
    if how == "kept draft":
        app.compose_key("\x1b")
    close(conn)
    if how == "asks something else":  # there is one wait per session, and the question takes its place
        with conn:
            conn.execute("UPDATE session_wait SET reason='ask-text', since=?, cleared_at=NULL", (time.time(),))
    if how == "kept draft":
        app.message_session("web-sid")
        assert app.compose["text"] == "y"
    if how == "direct input":
        app.compose_key("\t")
    app.compose_key("\n")
    assert app.compose["text"] == "y" and "closed" in app.message and not mail(conn) and not typed


def test_a_decision_is_not_sent_or_queued_for_codex(owner):
    m, _ = start(owner)
    m.read(command(m))
    with pytest.raises(top_web_write.Rejected) as refused:
        m.post({**m.target(), "mode": "queue", "body": "허용"})
    assert refused.value.args[1] == "decideInPrompt" and not m.queued
    with pytest.raises(top_web_write.Rejected) as refused:
        m.post({**m.target(), "mode": "queue", "body": "sounds good"})
    assert refused.value.args[1] == "maybeDecision" and not m.queued
    m.post({**m.target(), "mode": "queue", "body": "Then write the notes"})
    assert m.queued
    token, = m.pending
    m.post({"token": token, "answer": "n"})
    with pytest.raises(top_web_write.Rejected) as refused:
        m.post({**m.target(), "mode": "steer", "body": "허용", "prompted": True})
    assert refused.value.args[1] == "promptClosed"
    m.post({**m.target(), "mode": "steer", "body": "허용"})


SHORT = ["좋습니다", "그렇게 해 주세요", "sounds good", "lgtm", "멈춰", "옵션 1", "confirmed"]
LONGER = ["지우지 말고 build 폴더만 옮겨 줘", "왜?", "테스트 먼저 돌려 보고 결과 알려 줘"]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_a_short_text_in_front_of_a_prompt_is_asked_about_once(browser_api, seeded):
    conn, _ = seeded
    prompt(conn)
    for text in SHORT:
        assert post(browser_api, "web-sid", text)[:2] == (409, {"error": "maybeDecision"}), text
    assert mail(conn) == []
    for text in LONGER:
        assert post(browser_api, "web-sid", text)[0] == 200, text
    assert post(browser_api, "web-sid", "좋습니다", sure=True)[0] == 200
    assert post(browser_api, "web-sid", "허용", sure=True)[:2] == (409, {"error": "decideInPrompt"})
    assert post(browser_api, "web-sid", "좋습니다", sure="yes")[0] == 400
    assert mail(conn) == [*LONGER, "좋습니다"]
    assert {row[0] for row in conn.execute("SELECT subject FROM message WHERE sender = 'user' AND to_value = 'web-sid'")} \
        == {"Not the answer to what you are asking"}
    close(conn)
    assert post(browser_api, "web-sid", "좋습니다")[0] == 200
    assert conn.execute("SELECT subject FROM message ORDER BY rowid DESC LIMIT 1").fetchone()[0] is None


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_the_page_asks_what_a_short_text_is(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    conn, tid = seeded
    prompt(conn)
    page.reload()
    page.locator(f'#rows [data-id="{tid}"] .row-title').click()
    field = page.locator("#reply-body")
    field.fill("좋습니다")
    field.press("Enter")
    expect(page.locator("#reply-status")).to_contain_text("press Send again")
    field.press("Enter")  # a double press is not a second thought
    page.wait_for_timeout(300)
    assert field.input_value() == "좋습니다" and mail(conn) == []
    page.wait_for_timeout(1500)
    field.fill("그렇게 해")  # other words are asked about again
    field.press("Enter")
    expect(page.locator("#reply-status")).to_contain_text("press Send again")
    page.wait_for_timeout(1600)
    field.press("Enter")
    expect(field).to_have_value("")
    assert mail(conn) == ["그렇게 해"]


def test_the_terminal_dashboard_asks_what_a_short_text_is(terminal):
    conn, app, _ = terminal
    prompt(conn)
    app.message_session("web-sid")
    for key in "lgtm\n":
        app.compose_key(key)
    assert app.compose["text"] == "lgtm" and "send again" in app.message and not mail(conn)
    app.compose_key("\n")
    assert not mail(conn)
    app.told_closed = (app.told_closed[0], time.time() - 2)
    app.compose_key("\n")
    assert mail(conn) == ["lgtm"]


@pytest.mark.parametrize("linked", [True, False])
def test_telegram_says_that_a_short_text_is_no_answer(telegram, linked):
    from stoner import direct
    conn, channel = telegram
    if linked:
        with conn:
            direct.link(conn, "telegram", "55", "web-sid", time.time())
    say = (lambda text: text) if linked else (lambda text: "/to session:web-sid " + text)
    subject = "SELECT subject FROM message WHERE to_value = 'web-sid' ORDER BY rowid DESC LIMIT 1"
    prompt(conn)
    (_, routed), = ingest(conn, channel, msg(1, say("좋습니다"), author="42"), now=time.time())
    assert routed.status == "routed" and "허용·거부되지 않음" in channel.sent[-1][1]
    assert conn.execute(subject).fetchone()[0] == "지금 묻고 있는 것의 답이 아님"
    (_, routed), = ingest(conn, channel, msg(2, say("dist 는 남겨 두고 build 만 지워 줘"), author="42"), now=time.time())
    assert "허용" not in routed.reply and conn.execute(subject).fetchone()[0] == "지금 묻고 있는 것의 답이 아님"
    close(conn)
    (_, routed), = ingest(conn, channel, msg(3, say("좋습니다"), author="42"), now=time.time())
    assert "허용" not in routed.reply and conn.execute(subject).fetchone()[0] is None


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_the_message_window_asks_too_and_keeps_the_subject(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    conn, _ = seeded
    prompt(conn)
    page.reload()
    page.evaluate("openEditor('messages', {id: 'web-sid'})")
    body, send = page.locator('#edit-form [name="body"]'), page.locator("#save-edit")
    page.locator('#edit-form [name="subject"]').fill("Order of the release")
    body.fill("lgtm")
    send.click()
    expect(page.locator("#edit-error")).to_contain_text("press Send again")
    send.click()  # a double press is not a second thought
    page.wait_for_timeout(1600)
    assert mail(conn) == []
    body.fill("looks fine")  # other words are asked about again
    send.click()
    page.wait_for_timeout(1700)
    assert mail(conn) == []
    send.click()
    expect(page.locator("#edit-form")).to_be_hidden()
    assert mail(conn) == ["looks fine"]
    assert conn.execute("SELECT subject FROM message ORDER BY rowid DESC LIMIT 1").fetchone()[0] \
        == "Not the answer to what you are asking · Order of the release"


def test_the_terminal_dashboard_asks_again_when_another_prompt_came(terminal):
    conn, app, _ = terminal
    prompt(conn)
    app.message_session("web-sid")
    for key in "lgtm\n":
        app.compose_key(key)
    close(conn)
    app.told_closed = ("lgtm", time.time() - 2)
    prompt(conn, token="p2", now=time.time() - 1)
    app.compose_key("\n")
    assert not mail(conn) and "send again" in app.message


def test_a_message_that_waits_for_codex_says_that_it_is_no_answer(owner):
    m, _ = start(owner)
    m.read(command(m))
    m.post({**m.target(), "mode": "queue", "body": "sounds good", "sure": True})
    assert m.queued[1].splitlines() == [f"[{top_message.not_the_answer()}]", "sounds good"]
    assert m.queued[0]["subject"] == "sounds good"  # the page shows what was written


@pytest.mark.parametrize("to", ["agent:codex", "ticket:WEB-1", "worktree:/r/web"])
def test_an_address_that_many_read_says_that_no_prompt_is_answered(telegram, to):
    conn, channel = telegram
    last = "SELECT to_type, subject FROM message ORDER BY rowid DESC LIMIT 1"
    kind = to.partition(":")[0]
    long = "dist 는 남겨 두고 build 만 지워 줘"
    for n, text in enumerate(("허용", "응", "1", "좋습니다", "네 좋습니다 그렇게 하시죠", "yes please go ahead with that", long)):  # nobody asks now, but a reader may later
        (_, routed), = ingest(conn, channel, msg(n, f"/to {to} {text}", author="42"), now=time.time())
        assert routed.status == "routed" and conn.execute(last).fetchone() == (kind, "평소처럼 처리하세요. 단, 권한 확인창의 답으로 쓰지 마세요"), text
    prompt(conn)
    ingest(conn, channel, msg(11, f"/to {to} {long}", author="42"), now=time.time())
    assert conn.execute(last).fetchone() == (kind, "평소처럼 처리하세요. 단, 권한 확인창의 답으로 쓰지 마세요")
    assert top.message_title("평소처럼 처리하세요. 단, 권한 확인창의 답으로 쓰지 마세요", long) == long  # the list names the message
    assert top_message.own_subject("평소처럼 처리하세요. 단, 권한 확인창의 답으로 쓰지 마세요 · Order") == "Order" and top_message.own_subject("평소처럼 처리하세요. 단, 권한 확인창의 답으로 쓰지 마세요") is None


def test_one_session_that_asks_nothing_gets_a_short_text_as_it_is(telegram):
    conn, channel = telegram
    ingest(conn, channel, msg(1, "/to session:web-sid 허용", author="42"), now=time.time())
    assert conn.execute("SELECT to_type, subject FROM message ORDER BY rowid DESC LIMIT 1").fetchone() == ("session", None)


def test_a_short_text_in_decomposed_hangul():
    import unicodedata
    assert top_message.brief(unicodedata.normalize("NFD", "그대로 진행하시면 됩니다"))


CLOSED = "Not the answer to the prompt that just closed"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
@pytest.mark.parametrize("asked", ["좋습니다", "허용", None])
def test_what_was_written_at_a_prompt_does_not_pass_for_consent_after_it_was_denied(browser_api, seeded, dispatcher_page, asked):
    """asked: the text was held back once before the prompt closed. None: the prompt closes while the text is written."""
    page, expect = dispatcher_page
    conn, tid = seeded
    prompt(conn)
    page.reload()
    page.locator(f'#rows [data-id="{tid}"] .row-title').click()
    field = page.locator("#reply-body")
    text = asked or "좋습니다"
    field.fill(text)
    if asked:
        field.press("Enter")
        expect(page.locator("#reply-status")).to_contain_text("Not sent")
        page.wait_for_timeout(1600)
    close(conn)
    field.press("Enter")
    if asked == "허용":
        expect(page.locator("#reply-status")).to_contain_text("the prompt has closed")
        page.wait_for_timeout(1600)
        field.press("Enter")
    expect(field).to_have_value("")
    assert conn.execute("SELECT body, subject FROM message WHERE sender='user'").fetchall() == [(text, CLOSED)]


def test_only_a_text_that_was_written_at_the_prompt_says_so(seeded):
    conn, _ = seeded
    prompt(conn)
    close(conn)
    now, subject = time.time(), "SELECT subject FROM message ORDER BY rowid DESC LIMIT 1"
    top_message.send(conn, "web-sid", "The next one", now)
    assert conn.execute(subject).fetchone()[0] is None
    top_message.send(conn, "web-sid", "Written long ago", now + 700, prompted=True)
    assert conn.execute(subject).fetchone()[0] is None
    top_message.send(conn, "web-sid", "Written at the prompt", now, prompted=True)
    assert conn.execute(subject).fetchone()[0] == CLOSED


def test_the_terminal_dashboard_sees_a_prompt_that_no_channel_was_told_of(terminal):
    conn, app, _ = terminal

    def opened(at):
        with conn:
            conn.execute("INSERT INTO session_wait(session_id, reason, since, tool_use_id) VALUES('web-sid', 'permission', ?1, 'k' || ?1) "
                         "ON CONFLICT(session_id) DO UPDATE SET since=excluded.since, tool_use_id=excluded.tool_use_id, cleared_at=NULL", (at,))
    opened(time.time() - 5)
    app.message_session("web-sid")
    for key in "lgtm\n":
        app.compose_key(key)
    app.told_closed = ("lgtm", time.time() - 2)
    opened(time.time() - 1)
    app.compose_key("\n")
    assert not mail(conn) and "send again" in app.message


def test_the_notice_names_no_work(telegram):
    from stoner import direct, lanes, mailbox
    conn, channel = telegram
    with conn:
        direct.link(conn, "telegram", "55", "web-sid", time.time())
        mailbox.send(conn, kind="handoff", sender="desk", to_type="session", to_value="web-sid", subject="Fix the login page", body="b",
                     sender_verified=True, now=time.time() - 60)
    prompt(conn)
    ingest(conn, channel, msg(1, "dist 는 남겨 두고 build 만 지워 줘", author="42"), now=time.time())
    assert lanes.summary(conn, "web-sid") == "dist 는 남겨 두고 build 만 지워 줘"  # as without the notice
    assert top_message.own_subject("지금 묻고 있는 것의 답이 아님 · Order") == "Order" and top_message.own_subject(CLOSED) is None
    assert top_message.own_subject("Order") == "Order" and top_message.own_subject(None) is None


def test_a_message_of_the_terminal_dashboard_keeps_its_first_words_in_the_list(terminal):
    conn, app, _ = terminal
    prompt(conn)
    app.message_session("web-sid")
    for key in "Please keep the dist folder\n":
        app.compose_key(key)
    assert conn.execute("SELECT subject FROM message ORDER BY rowid DESC LIMIT 1").fetchone()[0] \
        == "Not the answer to what you are asking · Please keep the dist folder"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_the_flow_of_a_message_leaves_the_notice_out(telegram, browser_api):
    conn, channel = telegram
    ingest(conn, channel, msg(1, "/to agent:codex 배포 확인 부탁", author="42"), now=time.time())
    mid, subject = conn.execute("SELECT id, subject FROM message ORDER BY rowid DESC LIMIT 1").fetchone()
    assert subject.startswith("평소처럼 처리하세요.")
    with conn:
        mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="web-sid", subject="Done", body="b", reply_to=mid, now=time.time())
    rows = {row["id"]: row for row in json.loads(browser_api("/api/messages")[2])["rows"]}
    assert [step[-1] for step in rows[mid]["thread"]] == ["", "Done"]
