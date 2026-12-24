"""What a new user stumbled over in the pane of the lists."""
import time

import pytest

from stoner import ingress, tasks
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
    done.click()
    expect(pane.locator(".task-ask-done")).to_have_count(0)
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
    expect(pane.locator(".message-route")).to_contain_text(time.strftime("%H:%M", time.localtime(time.time() - 3)))


def test_what_was_just_answered_is_not_called_stopped(filled, seeded):
    from stoner import top_message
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
