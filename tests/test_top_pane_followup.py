"""What a new user stumbled over in the pane of the lists."""
import re
import time

import pytest

from stoner import ingress, mailbox, memo, tasks, top_message
from tests.test_top_list_pane import filled  # noqa: F401  (fixture)
from tests.test_top_web import browser_api, dispatcher_page, seeded  # noqa: F401  (fixtures)

# ruff: noqa: F811  (fixtures)

pytestmark = pytest.mark.parametrize("browser_api", [True], indirect=True)


@pytest.mark.parametrize("width", [1440, 390])
def test_own_work_is_finished_where_it_is_opened(filled, seeded, width):
    """The button was behind "•••" and "Task info", as if there were a conversation to read first."""
    conn, _ = seeded
    with conn:
        tid = tasks.add(conn, "Attach the table to the review", time.time() - 9000, state="waiting-user", next_step="Attach the CSV table")
    page, expect, pane, _ = filled("tasks", width)
    page.locator(f'#rows [data-id="{tid}"] .row-title').click()
    done = pane.get_by_role("button", name="Mark as done").and_(pane.locator(".task-ask-done"))
    expect(done).to_be_in_viewport(ratio=1)
    expect(pane.locator("#facts")).to_be_visible()  # nobody to talk to, so what is known about it
    expect(pane.locator(".task-ask")).not_to_contain_text("tell the session")
    done.focus()
    page.keyboard.press("Enter")
    expect(pane.locator(".task-ask-done")).to_have_count(0)
    expect(page.locator("#close")).to_be_focused()
    assert tasks.get(conn, tid).state == "done"


def test_own_work_that_could_not_be_finished_says_so(filled, seeded):
    conn, _ = seeded
    with conn:
        tid = tasks.add(conn, "Attach the table to the review", time.time() - 9000, state="waiting-user", next_step="Attach the CSV table")
    page, expect, pane, _ = filled("tasks")
    page.locator(f'#rows [data-id="{tid}"] .row-title').click()
    page.route("**/api/tasks/*/state", lambda route: route.abort())
    pane.locator(".task-ask-done").click()
    expect(pane.locator(".task-ask [role=status]")).to_contain_text("Cannot reach the local server")
    expect(pane.locator(".task-ask-done")).to_be_enabled()
    assert tasks.get(conn, tid).state == "waiting-user"


def test_escape_keeps_the_text_of_a_memo(filled, seeded):
    conn, _ = seeded
    page, expect, pane, titles = filled("memos")
    titles.filter(has_text="Note 3").first.click()
    edit, body = pane.locator("#edit-item"), page.locator('#edit-fields [name="body"]')
    edit.click()
    body.press("End")
    body.fill("A long thought")
    page.keyboard.press("Escape")
    expect(page.locator("#editor")).to_be_hidden()
    edit.click()
    expect(body).to_have_value("A long thought")
    expect(page.locator(".unsaved-note")).to_contain_text("Your unsaved text is back.")
    expect(body).to_be_focused()  # Enter must not press "Discard"
    page.locator(".unsaved-note button").click()
    expect(body).to_have_value("Text of note 3")
    page.keyboard.press("Escape")
    edit.click()
    expect(page.locator(".unsaved-note")).to_have_count(0)
    body.fill("Saved text")
    page.keyboard.press("Escape")
    edit.click()
    page.locator("#save-edit").click()
    expect(page.locator("#editor")).to_be_hidden()
    assert conn.execute("SELECT COUNT(*) FROM memo WHERE body LIKE '%Saved text'").fetchone()[0] == 1
    expect(pane.locator("#message-text")).to_contain_text("Saved text")
    edit.click()
    expect(page.locator(".unsaved-note")).to_have_count(0)
    body.fill("Not this")
    page.locator("#cancel-edit").click()  # a choice, not a slip
    edit.click()
    expect(body).to_have_value("Saved text")


@pytest.mark.parametrize("reloaded", [False, True])
def test_kept_text_does_not_go_over_a_memo_that_changed(filled, seeded, reloaded):
    conn, _ = seeded
    page, expect, pane, titles = filled("memos")
    titles.filter(has_text="Note 3").first.click()
    edit, body, note = pane.locator("#edit-item"), page.locator('#edit-fields [name="body"]'), page.locator(".unsaved-note")
    edit.click()
    body.fill("My old draft")
    page.keyboard.press("Escape")
    with conn:
        mid, = conn.execute("SELECT id FROM memo WHERE body LIKE 'Note 3\n%'").fetchone()
        memo.edit(conn, mid, "Note 3\nNewer text", now=time.time() + 1, notify=False)
    page.reload() if reloaded else page.evaluate("stopPolling(); poll()")
    expect(pane.locator("#message-text")).to_contain_text("Newer text")
    for _ in range(2):  # to look at it and to leave again does not lose the draft
        edit.click()
        expect(note).to_contain_text("This memo has changed since.")
        expect(body).to_have_value("Newer text")
        page.keyboard.press("Escape")
        expect(page.locator("#editor")).to_be_hidden()
    edit.click()
    page.locator("#save-edit").click()  # nothing typed, nothing saved
    expect(page.locator("#editor")).to_be_hidden()
    assert conn.execute("SELECT COUNT(*) FROM memo WHERE body LIKE '%Newer text'").fetchone()[0] == 1
    edit.click()
    note.get_by_role("button", name="Replace with my text").click()
    expect(body).to_have_value("My old draft")
    page.locator("#save-edit").click()
    expect(page.locator("#editor")).to_be_hidden()
    assert conn.execute("SELECT COUNT(*) FROM memo WHERE body LIKE '%My old draft'").fetchone()[0] == 1


def test_kept_text_that_was_typed_back_does_not_return(filled):
    page, expect, pane, titles = filled("memos")
    titles.filter(has_text="Note 3").first.click()
    edit, body = pane.locator("#edit-item"), page.locator('#edit-fields [name="body"]')
    edit.click()
    body.fill("A draft")
    page.keyboard.press("Escape")
    edit.click()
    body.fill("Text of note 3")
    page.locator("#save-edit").click()
    expect(page.locator("#editor")).to_be_hidden()
    edit.click()
    expect(page.locator(".unsaved-note")).to_have_count(0)


def _pick(page, name):
    recipient = page.locator('#edit-fields [name="recipient_query"]')
    recipient.fill(name)
    page.locator("#recipient-list [role=option]").first.click()
    return recipient.input_value()


def test_kept_text_comes_back_with_the_recipient_it_was_written_for(filled):
    page, expect, _, _ = filled("messages")
    body, recipient, send = page.locator('#edit-fields [name="body"]'), page.locator('#edit-fields [name="recipient_query"]'), page.locator("#save-edit")
    start = "openEditor('messages', {id: 'web-sid'})"
    page.evaluate(start)
    expect(recipient).to_have_value("Web task")
    recipient.fill("Disp")  # no one is picked yet
    body.fill("For the other one")
    page.keyboard.press("Escape")
    page.evaluate(start)
    expect(body).to_have_value("For the other one")
    page.wait_for_timeout(300)  # the list of recipients has come
    expect(recipient).to_have_value("")
    expect(send).to_be_disabled()
    other = _pick(page, "Disp")
    assert other != "Web task"
    body.press("Escape")
    page.evaluate(start)
    expect(recipient).to_have_value(other)
    expect(body).to_have_value("For the other one")
    page.locator(".unsaved-note button").click()  # and from here on it is a message to whom the window was opened for
    expect(recipient).to_have_value("Web task")
    expect(body).to_have_value("")


@pytest.mark.parametrize("end", ["Escape", "save"])
def test_a_draft_that_was_not_used_waits_on(filled, seeded, end):
    conn, _ = seeded
    page, expect, pane, titles = filled("memos")
    titles.filter(has_text="Note 3").first.click()
    edit, body, note = pane.locator("#edit-item"), page.locator('#edit-fields [name="body"]'), page.locator(".unsaved-note")
    edit.click()
    body.fill("My old draft")
    page.keyboard.press("Escape")
    with conn:
        mid, = conn.execute("SELECT id FROM memo WHERE body LIKE 'Note 3\n%'").fetchone()
        memo.edit(conn, mid, "Note 3\nNewer text", now=time.time() + 1, notify=False)
    page.evaluate("stopPolling(); poll()")
    expect(pane.locator("#message-text")).to_contain_text("Newer text")
    edit.click()
    body.fill("Newer text and more")
    if end == "save":
        page.locator("#save-edit").click()
        expect(pane.locator("#message-text")).to_contain_text("and more")
    else:
        page.keyboard.press("Escape")
        edit.click()
        expect(body).to_have_value("Newer text and more")
        note.get_by_role("button", name="Discard").click()
        page.keyboard.press("Escape")
    edit.click()
    note.get_by_role("button", name="Replace with my text").click()
    expect(body).to_have_value("My old draft")
    page.locator("#cancel-edit").click()
    edit.click()
    expect(note).to_have_count(0)


def test_a_new_message_comes_back_with_its_recipient(filled):
    page, expect, _, _ = filled("messages")
    body, recipient = page.locator('#edit-fields [name="body"]'), page.locator('#edit-fields [name="recipient_query"]')
    page.locator("#new-item").click()
    name = _pick(page, "Disp")
    body.fill("Half a message")
    page.keyboard.press("Escape")
    page.reload()
    page.locator("#new-item").click()
    expect(body).to_have_value("Half a message")
    expect(recipient).to_have_value(name)
    expect(page.locator("#save-edit")).to_be_enabled()


def test_text_for_one_memo_never_appears_in_another(filled):
    page, expect, pane, titles = filled("memos")
    body = page.locator('#edit-fields [name="body"]')
    titles.filter(has_text="Note 3").first.click()
    pane.locator("#edit-item").click()
    body.fill("For note 3")
    page.keyboard.press("Escape")
    titles.filter(has_text="Note 4").first.click()
    pane.locator("#edit-item").click()
    expect(body).to_have_value("Text of note 4")
    page.keyboard.press("Escape")
    page.locator("#new-item").click()
    expect(body).to_have_value("")


def test_a_question_for_the_dispatcher_opens_where_it_was_left(filled, seeded):
    conn, tid = seeded
    with conn:
        ingress.assign(conn, "desk", time.time())
    page, expect, pane, titles = filled("tasks")
    row = page.locator(f'#rows [data-id="{tid}"] .row-title')
    row.click()
    page.locator("#desk-quick").click()
    page.locator("#desk-input").fill("How much does")
    titles.filter(has_text="Other work 5").first.click()
    expect(page.locator("#reply-body")).to_be_visible()
    expect(page.locator("#desk-input")).to_be_hidden()
    row.click()
    expect(page.locator("#desk-input")).to_have_value("How much does")
    expect(page.locator("#desk-input")).to_be_visible()


@pytest.mark.parametrize("width", [1440, 390])
def test_a_memo_shows_when_it_was_written(filled, width):
    page, expect, pane, titles = filled("memos", width)
    titles.filter(has_text="Note 3").first.click()
    minutes = {time.strftime("%H:%M", time.localtime(time.time() - ago)) for ago in (0, 30, 60)}  # the clock may turn during the test
    expect(pane.locator(".message-route")).to_contain_text(re.compile("|".join(minutes)))


def test_what_was_just_answered_is_not_called_stopped(filled, seeded):
    conn, tid = seeded
    now = time.time()
    with conn:
        conn.execute("UPDATE agent_session SET turn_ended_at=?, last_prompt_at=? WHERE session_id='web-sid'", (now - 60, now - 90))
        conn.execute("INSERT OR REPLACE INTO session_wait(session_id,since,reason) VALUES('web-sid',?,'ask-text')", (now - 60,))
    page, expect, pane, _ = filled("tasks")
    status = page.locator(f'#rows tr[data-id="{tid}"] td').first
    expect(status).to_contain_text("Needs you")
    with conn:
        top_message.send(conn, "web-sid", "Use 24 of them", time.time(), bound={"task": tid, "epoch": None}, wait_since=now - 60)
    page.reload()
    expect(status).to_have_text("Answered")
    page.locator(f'#rows [data-id="{tid}"] .row-title').click()
    expect(pane.locator("#detail-line")).to_contain_text("Answered")


def test_an_agent_that_read_the_answer_and_stands_still_is_stopped(filled, seeded):
    conn, tid = seeded
    now = time.time()
    with conn:
        conn.execute("INSERT OR REPLACE INTO session_wait(session_id,since,reason) VALUES('web-sid',?,'ask-text')", (now - 900,))
        mid, *_ = top_message.send(conn, "web-sid", "Use 24 of them", now - 800, bound={"task": tid, "epoch": None}, wait_since=now - 900)
        mailbox.mark_delivered(conn, [mid], "web-sid", "hook-inject", now - 799)
        conn.execute("UPDATE session_wait SET cleared_at=? WHERE session_id='web-sid'", (now - 799,))
        conn.execute("UPDATE agent_session SET last_prompt_at=?, turn_ended_at=?, last_seen_at=? WHERE session_id='web-sid'", (now - 798, now - 700, now - 700))
    page, expect, _, _ = filled("tasks")
    row = page.locator(f'#rows tr[data-id="{tid}"]')
    expect(row).to_contain_text("answer read")
    expect(row.locator("td").first).to_have_text("Stopped")


def test_a_kept_message_says_that_its_session_has_ended(filled, seeded):
    conn, _ = seeded
    page, expect, _, _ = filled("messages")
    body, recipient, note = page.locator('#edit-fields [name="body"]'), page.locator('#edit-fields [name="recipient_query"]'), page.locator(".unsaved-note")
    page.locator("#new-item").click()
    _pick(page, "Web task")
    body.fill("Half a message")
    page.keyboard.press("Escape")
    page.locator("#new-item").click()
    expect(page.locator("#save-edit")).to_be_enabled()
    expect(note).not_to_contain_text("has ended")
    body.press("Escape")
    with conn:
        conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id='web-sid'", (time.time(),))
    page.locator("#new-item").click()
    expect(note).to_contain_text("The session it was for has ended or goes on as another one. Pick a session.")
    expect(body).to_have_value("Half a message")
    expect(recipient).to_have_value("")
    expect(page.locator("#save-edit")).to_be_disabled()
    _pick(page, "Disp")
    expect(page.locator("#save-edit")).to_be_enabled()


def test_kept_text_asks_until_the_user_leaves_in_spite_of_it(filled):
    page, expect, pane, titles = filled("memos")
    asked, stay = [], []
    page.on("dialog", lambda dialog: (asked.append(dialog.type), dialog.dismiss() if stay else dialog.accept()))
    edit, body = pane.locator("#edit-item"), page.locator('#edit-fields [name="body"]')

    def start(title):
        if title not in page.locator("#detail-title").inner_text():  # a reload keeps what is open
            titles.filter(has_text=title).first.click()
        edit.click()

    def write(title, text, close=True):
        start(title)
        body.fill(text)
        if close:
            page.keyboard.press("Escape")
            expect(page.locator("#editor")).to_be_hidden()

    def leave():
        before = len(asked)
        page.evaluate("setTimeout(() => location.reload())")
        page.wait_for_timeout(700)
        expect(titles.nth(20)).to_be_attached()
        page.locator("body").press("Shift")  # the browser asks nothing for a page that nobody touched
        return len(asked) - before

    write("Note 3", "A long thought")
    stay.append(True)
    assert leave() == 1 and leave() == 1  # who stays wants to keep it
    stay.clear()
    page.keyboard.press("Escape")
    assert leave() == 1
    page.mouse.click(5, 5)
    assert leave() == 0
    page.mouse.click(5, 5)
    write("Note 5", "Another one")  # nobody was asked about this text yet
    assert leave() == 1
    page.mouse.click(5, 5)
    write("Note 3", "A long thought and more", close=False)  # what was added is kept nowhere
    assert leave() == 1
    page.mouse.click(5, 5)
    start("Note 3")
    expect(body).to_have_value("A long thought")
    assert leave() == 0  # open, but as it was kept


@pytest.mark.parametrize("touched", [False, True])
def test_a_page_that_is_hidden_after_the_user_stayed_was_not_left(filled, touched):
    page, expect, pane, titles = filled("memos")
    asked = []
    page.on("dialog", lambda dialog: (asked.append(dialog.type), dialog.dismiss()))
    titles.filter(has_text="Note 3").first.click()
    pane.locator("#edit-item").click()
    page.locator('#edit-fields [name="body"]').fill("A long thought")
    page.keyboard.press("Escape")
    page.evaluate("setTimeout(() => location.reload())")
    page.wait_for_timeout(300 if touched else 1500)
    if touched:
        page.keyboard.press("Shift")
    page.evaluate("dispatchEvent(new Event('pagehide'))")
    page.evaluate("setTimeout(() => location.reload())")
    page.wait_for_timeout(300)
    assert asked == ["beforeunload"] * 2


def test_who_reads_the_question_before_leaving_is_not_asked_again(filled):
    page, expect, pane, titles = filled("memos")
    asked = []

    def slowly(dialog):
        asked.append(dialog.type)
        time.sleep(1.5)
        dialog.accept()

    page.on("dialog", slowly)
    titles.filter(has_text="Note 3").first.click()
    pane.locator("#edit-item").click()
    page.locator('#edit-fields [name="body"]').fill("A long thought")
    page.keyboard.press("Escape")
    for _ in range(2):
        with page.expect_navigation():
            page.evaluate("setTimeout(() => location.reload())")
        expect(titles.first).to_be_visible()
        page.mouse.click(5, 5)
    assert asked == ["beforeunload"]
    pane.locator("#edit-item").click()  # the row is still open
    expect(page.locator('#edit-fields [name="body"]')).to_have_value("A long thought")


def test_an_empty_list_of_sessions_does_not_say_that_one_has_ended(filled):
    page, expect, _, _ = filled("messages")
    page.locator("#new-item").click()
    _pick(page, "Web task")
    page.locator('#edit-fields [name="body"]').fill("Half a message")
    page.keyboard.press("Escape")
    page.route("**/api/recipients", lambda route: route.fulfill(json={"rows": []}))
    page.locator("#new-item").click()
    expect(page.locator("#edit-error")).to_be_visible()
    expect(page.locator(".unsaved-note")).not_to_contain_text("ended")


@pytest.mark.parametrize("view", ["messages", "memos"])
def test_a_press_on_the_dispatcher_line_opens_no_row_below_it(filled, view):
    page, expect, pane, titles = filled(view, 1000)
    page.evaluate("scrollTo(0, 400)")
    titles.nth(12).click()
    expect(page.locator(".side-scrim").first).to_be_visible()
    box = page.locator("#desk").bounding_box()
    column = titles.nth(14).bounding_box()["x"] + 6
    for y in range(int(box["y"]) + 2, int(box["y"] + box["height"]), 8):
        page.mouse.click(column, y)
        expect(pane).to_be_hidden()
        titles.nth(12).click()
        expect(pane).to_be_visible()


@pytest.mark.parametrize("view", ["tasks", "messages", "memos"])
def test_one_press_shows_another_row_beside_a_pane_that_covers(filled, view):
    page, expect, pane, titles = filled(view, 1000)
    row = page.locator("#rows tr[data-id]")

    def press(n):
        box = titles.nth(n).bounding_box()
        page.mouse.click(box["x"] + 6, box["y"] + box["height"] / 2)

    titles.nth(2).click()
    expect(page.locator(".side-scrim").first).to_be_visible()
    press(4)
    expect(row.nth(4)).to_have_attribute("data-selected", "true")
    expect(pane).to_be_visible()
    expect(pane.locator("#detail-title")).to_contain_text(titles.nth(4).inner_text().removeprefix("↳ ").split("\n")[0])
    expect(page.locator(".side-scrim").first).to_be_visible()
    assert page.evaluate("document.getElementById('list').inert && document.getElementById('detail').contains(document.activeElement)")
    page.go_back()  # as when the pane stands beside the list
    expect(row.nth(2)).to_have_attribute("data-selected", "true")
    press(2)  # the open row closes, as beside the list
    expect(pane).to_be_hidden()
    titles.nth(4).click()
    page.mouse.click(5, page.locator("#list").bounding_box()["y"] + 2)  # no row
    expect(pane).to_be_hidden()
    assert not page.evaluate("[...document.querySelectorAll('*')].some(el => el.inert)")


def test_the_tools_follow_the_language(filled):
    page, expect, _, _ = filled("tasks")
    tools = page.locator("#clean-open, #finished-open")
    expect(tools).to_have_text(["Cleanup (AI)", "Finished tabs"])
    page.evaluate("document.documentElement.lang = 'ko'")
    expect(tools).to_have_text(["정리(AI)", "끝난 탭"])
