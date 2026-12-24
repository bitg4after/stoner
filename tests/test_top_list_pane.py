"""Tasks, messages and memos open what is picked in a pane at the right, and the list stays as it is."""
import time

import pytest

from stoner import mailbox, memo, tasks
from tests.test_top_web import browser_api, dispatcher_page, seeded  # noqa: F401  (fixtures)

# ruff: noqa: F811  (fixtures)

pytestmark = pytest.mark.parametrize("browser_api", [True], indirect=True)


@pytest.fixture
def filled(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, tid = seeded
    now = time.time()
    with conn:
        for n in range(30):
            tasks.add(conn, f"Other work {n}", now - 100 - n, owner="web-sid")
            memo.add(conn, f"Note {n}\nText of note {n}", now - n, notify=False)
            mailbox.send(conn, kind="event", sender="web-sid", to_type="session", to_value="desk", subject=f"Subject {n}", body="B", now=now - n)

    def start(view, width=1440, height=900):
        page.set_viewport_size({"width": width, "height": height})
        page.goto(page.url.split("?")[0].split("#")[0] + "?view=" + view)
        expect(page.locator("#rows .row-title").nth(20)).to_be_attached()
        return page, expect, page.locator("#detail"), page.locator("#rows .row-title")
    return start


@pytest.mark.parametrize("view", ["tasks", "messages", "memos"])
def test_the_pane_stands_beside_the_list(filled, view):
    def still():
        now = pane.bounding_box()
        return all(abs(now[side] - box[side]) < 1 for side in box)

    page, expect, pane, titles = filled(view)
    row = page.locator("#rows tr[data-id]")
    titles.nth(12).scroll_into_view_if_needed()
    page.evaluate("scrollBy(0, 300)")
    before = (page.evaluate("scrollY"), row.nth(12).bounding_box()["y"])
    titles.nth(12).click()
    expect(pane).to_be_visible()
    expect(page.locator(".inline-detail")).to_have_count(0)
    picked = titles.nth(12).inner_text().removeprefix("↳ ")
    expect(pane.locator("#detail-title")).to_contain_text(picked.split("\n")[0])
    assert page.evaluate("scrollY") == before[0] > 0
    box, last = pane.bounding_box(), page.locator("#list").bounding_box()
    assert last["x"] + last["width"] <= box["x"] and box["x"] + box["width"] <= 1440
    # Its whole height is in the window, above the line of the dispatcher, and stays there while the list scrolls.
    bottom = page.locator("#desk").bounding_box()["y"] if view != "tasks" else 900
    assert box["y"] >= page.locator(".shell").bounding_box()["height"] and box["y"] + box["height"] <= bottom + 1
    page.evaluate("scrollTo(0, 600)")
    assert still() and page.locator(".shell").bounding_box()["y"] == 0
    # Another row only changes the content.
    titles.nth(14).click()
    expect(row.nth(14)).to_have_attribute("data-selected", "true")
    assert page.evaluate("scrollY") == 600 and still()
    page.evaluate("scrollTo(0, document.body.scrollHeight)")
    assert still()  # also at the end of the list
    page.keyboard.press("Escape")
    expect(pane).to_be_hidden()
    expect(titles.nth(14)).to_be_focused()


@pytest.mark.parametrize("width", [1000, 390])
@pytest.mark.parametrize("view", ["tasks", "messages", "memos"])
def test_the_pane_covers_a_narrow_window(filled, view, width):
    page, expect, pane, titles = filled(view, width)
    columns = page.locator("#rows tr[data-id]").first.locator("td").evaluate_all("cells => cells.map(cell => cell.offsetWidth)")
    entries = page.evaluate("history.length")
    titles.nth(2).click()
    expect(pane).to_be_visible()
    box = pane.bounding_box()
    assert box["y"] == 0 and box["height"] == 900 and box["x"] + box["width"] == width and (width > 400 or box["x"] == 0)
    assert page.locator("#list").evaluate("el => el.inert")
    # The list behind it keeps its shape, and Back closes the pane in one step.
    assert page.locator("#rows tr[data-id]").first.locator("td").evaluate_all("cells => cells.map(cell => cell.offsetWidth)") == columns
    assert page.evaluate("history.length") == entries + 1
    page.go_back()
    expect(pane).to_be_hidden()
    assert not page.locator("#list").evaluate("el => el.inert") and not page.locator(".shell").evaluate("el => el.inert")
    titles.nth(3).click()
    page.locator("#close").click()
    expect(pane).to_be_hidden()
    expect(titles.nth(3)).to_be_focused()


def test_the_head_says_the_state_the_number_and_the_wait(filled, seeded):
    page, expect, pane, titles = filled("tasks")
    conn, tid = seeded
    with conn:
        conn.execute("INSERT INTO session_wait(session_id, reason, since) VALUES('web-sid', 'permission', ?) "
                     "ON CONFLICT(session_id) DO UPDATE SET reason = 'permission', since = excluded.since, cleared_at = NULL", (time.time() - 38 * 60,))
        conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,danger,state,created_at) "
                     "VALUES ('t1', 'web-sid', 'permission', 'Bash', 'rm -rf build', 'rm -rf', 'sent', ?)", (time.time() - 5,))
    page.reload()
    page.locator(f'#rows [data-id="{tid}"] .row-title').click()
    line = pane.locator("#detail-line")
    expect(line).to_contain_text(f"Needs you #{tid}")
    expect(line.locator("time")).to_contain_text("38m")
    expect(pane.locator("#task-direct")).to_have_text("Session")
    # What is allowed can be read above the button that allows it, and all of it is above the message box.
    ask = pane.locator("#reply-requests")
    expect(ask).to_contain_text("rm -rf build")
    expect(ask.locator(".task-ask-danger")).to_be_visible()
    order = [pane.locator(part).first.bounding_box()["y"] for part in ("#detail-title", "#reply-requests code", ".task-ask-danger", ".task-ask-allow", "#reply-compose")]
    assert order == sorted(order)
    compose, box = pane.locator("#reply-compose").bounding_box(), pane.bounding_box()
    assert 0 <= box["y"] + box["height"] - compose["y"] - compose["height"] < 30


@pytest.mark.parametrize("width", [1440, 390])
def test_the_dispatcher_answers_inside_the_pane(filled, seeded, width):
    page, expect, pane, titles = filled("tasks", width)
    page.locator(f'#rows [data-id="{seeded[1]}"] .row-title').click()
    pane.locator("#desk-quick").click()
    field = pane.locator("#desk-input")
    expect(field).to_be_focused()
    page.keyboard.type("When is it done?")
    expect(field).to_have_value("When is it done?")
    expect(pane.locator("#desk-send")).to_be_in_viewport(ratio=1)
    expect(pane.locator("#reply-compose")).to_be_hidden()


def test_other_pages_take_the_detail_back(filled, seeded):
    """The pages of the sessions and of my responses keep their two columns, and nothing stays out of reach."""
    page, expect, pane, titles = filled("tasks", 1000)
    page.locator(f'#rows [data-id="{seeded[1]}"] .row-title').click()
    expect(pane).to_be_visible()
    page.set_viewport_size({"width": 1440, "height": 900})
    page.evaluate("openView('sessions')")
    page.locator('#rows [data-id="web-sid"] .row-title').click()
    expect(pane).to_be_visible()
    expect(page.locator("#detail.side-pane")).to_have_count(0)
    expect(page.locator(".side-scrim").first).to_be_hidden()
    assert not page.evaluate("[...document.querySelectorAll('*')].some(el => el.inert)")
    box = pane.bounding_box()
    assert box["y"] + box["height"] == 900 and page.locator("#list").bounding_box()["y"] < 300
    first = page.locator("#conversation").evaluate("el => el.firstElementChild.id")
    assert first == "reply-requests"


def test_the_pane_of_a_message_says_who_gets_the_answer(filled):
    """The title is that of the message. The answer goes to its sender or to its receiver."""
    page, expect, pane, titles = filled("messages")
    titles.filter(has_text="Subject 7").click()
    expect(pane.locator("#reply-body")).to_be_visible()
    expect(pane.locator("#reply-target")).to_be_visible()
    expect(pane.locator("#reply-target")).to_contain_text("web-sid"[:8])


def test_a_low_window_still_names_the_session(filled, seeded):
    page, expect, pane, titles = filled("tasks", 1300, 640)
    page.locator(f'#rows [data-id="{seeded[1]}"] .row-title').click()
    expect(pane.locator("#reply-target")).to_be_visible()
    expect(pane.locator("#reply-target")).to_contain_text("web-sid"[:8])


def test_the_reason_stays_with_the_request(filled, seeded):
    """The conversation may show another source, where the last words of the agent are not."""
    from tests.test_top_board_answers import _ask, _transcript
    page, expect, pane, titles = filled("tasks")
    conn, _ = seeded
    _transcript("asks", [("user", "Clean up"), ("assistant", "The old build is in the way.")])
    _ask(conn, "asks", "t2", 5, summary="rm -rf build", danger="rm -rf")
    page.reload()
    page.locator("#rows .row-title", has_text="Work of asks").first.click()
    reason = pane.locator("#reply-requests blockquote")
    expect(reason).to_have_text("The old build is in the way.")
    expect(pane.locator("#reply-history")).to_contain_text("The old build is in the way.")
    pane.locator("#task-source").select_option("mail")
    expect(pane.locator("#reply-history")).not_to_contain_text("The old build is in the way.")
    expect(reason).to_be_visible()


@pytest.mark.parametrize("width", [1010, 1190])
def test_a_browser_that_is_not_paired_keeps_the_title_readable(browser_api, filled, seeded, width):
    page, expect, pane, titles = filled("tasks", width)
    server = browser_api.server
    plain = page.context.browser.new_page(viewport={"width": width, "height": 800})
    plain.goto(f"{server.origin}/#{server.token}")
    title = plain.locator(f'#rows [data-id="{seeded[1]}"] .row-title')
    title.click()
    expect(plain.locator("#detail")).to_be_visible()
    expect(plain.locator("#detail.side-pane")).to_have_count(0)
    assert title.locator("xpath=ancestor::td").bounding_box()["width"] > 200


def test_the_focus_goes_into_a_pane_that_starts_to_cover_the_list(filled):
    page, expect, pane, titles = filled("memos")
    titles.nth(1).click()
    expect(titles.nth(1)).to_be_focused()
    page.set_viewport_size({"width": 1000, "height": 900})
    expect(page.locator("#close")).to_be_focused()
