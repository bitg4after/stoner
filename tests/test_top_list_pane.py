"""Tasks, messages and memos open what is picked in a pane at the right, and the list stays as it is."""
import os
import time

import pytest

from stoner import agents, lanes, mailbox, memo, store, tasks, waittab
from tests.test_top_board_answers import _ask, _close, _transcript, delivered  # noqa: F401  (fixture)
from tests.test_top_web import _open_wait, browser_api, dispatcher_page, seeded  # noqa: F401  (fixtures)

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
    from tests.test_top_board_answers import _transcript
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


SHARE_IN_VIEW = """el => {
  const box = el.getBoundingClientRect();
  let top = Math.max(0, box.top), bottom = Math.min(innerHeight, box.bottom);
  for (let up = el.parentElement; up && up !== document.body; up = up.parentElement) {
    const style = getComputedStyle(up);
    if (style.display === "contents" || !/auto|scroll|hidden/.test(style.overflowY)) continue;
    top = Math.max(top, up.getBoundingClientRect().top); bottom = Math.min(bottom, up.getBoundingClientRect().bottom);
  }
  for (const over of document.querySelectorAll("#detail > header, #reply-requests .ask-compact > .task-ask-actions")) {
    const part = over.getBoundingClientRect();
    if (over.contains(el) || getComputedStyle(over).position !== "sticky" || !part.height) continue;
    if (part.top <= top) top = Math.max(top, Math.min(bottom, part.bottom));
    else if (part.top < bottom) bottom = part.top;
  }
  return Math.max(0, bottom - top) / box.height;
}"""


@pytest.mark.parametrize("language", ["ko", "en"])
@pytest.mark.parametrize("touch", [False, True])
def test_a_codex_command_is_never_behind_the_button_that_allows_it(browser_api, dispatcher_page, seeded, monkeypatch, language, touch):
    """On a phone the reason took the room, and "Allow once" was next to a command that nobody could see."""
    first, _ = dispatcher_page
    conn, tid = seeded
    now, server = time.time(), browser_api.server
    monkeypatch.setattr(agents, "live_sessions", lambda: agents.LiveSessions({"web-sid": os.getpid()}, {"codex"}))
    with conn:
        _open_wait(conn, "web-sid", now - 30)
        store.set_setting(conn, "lang", language)
    page = first.context.browser.new_page(has_touch=touch, is_mobile=touch, viewport={"width": 390, "height": 664})
    page.route("**/api/sessions/web-sid/screen", lambda route: route.fulfill(json={
        "screen": "rm -rf ~/work/build\n1. Yes\n2. No", "hash": "h", "waitSince": now - 30, "terminal": "cmux",
        "approval": {"command": "rm -rf ~/work/build", "deny": "3", "prefix": "rm -rf",
                     "reason": "이전 결과가 남아 있어 시험이 옛 코드를 보고 있습니다. 이전 결과를 지우고 시험을 처음부터 다시 돌려야 합니다."}}))
    page.goto(f"{server.origin}/#{server.token}.{server.operator}")
    page.locator("#rows .row-title").first.wait_for()
    seen = {}
    for width, height in ((320, 646), (360, 646), (390, 664), (430, 700), (700, 646), (1000, 700), (1200, 700), (1440, 800), (1440, 900)):
        page.set_viewport_size({"width": width, "height": height})
        page.goto(f"{server.origin}/?view=tasks&id={tid}")
        page.locator("#detail .approval-once").wait_for()
        page.wait_for_timeout(250)
        seen[width, height] = round(page.locator("#detail .approval-summary pre").evaluate(SHARE_IN_VIEW), 2)
    assert all(share >= .95 for share in seen.values()), seen


@pytest.mark.parametrize("size", [(1440, 646), (1440, 700), (1200, 800), (1440, 870), (390, 700), (1440, 640), (390, 569)])
def test_the_session_is_named_while_a_message_is_written(filled, seeded, size):
    page, expect, pane, _ = filled("tasks", *size)
    conn, _ = seeded
    _ask(conn, "asks", "t2", 540, summary="rm -rf build/ && " + " && ".join(f"echo step-{n} >> /var/log/some/long/path/{n}.log" for n in range(12)), danger="rm -rf")
    page.reload()
    page.locator("#rows .row-title", has_text="Work of asks").first.click()
    page.locator("#reply-body").click()
    page.keyboard.type("hello")
    page.wait_for_timeout(200)
    shares = {part: pane.locator(part).evaluate(SHARE_IN_VIEW) if pane.locator(part).is_visible() else 0 for part in ("#detail-owner", "#reply-target")}
    assert max(shares.values()) > .95, shares
    if size[1] > 645:
        expect(page.locator("#close")).to_be_in_viewport(ratio=1)


PRESS_AS_IT_APPEARS = """([button, text]) => new Promise(done => {
  const timer = setInterval(() => {
    const press = document.querySelector("#reply-requests " + button);
    if (!press || !document.querySelector("#reply-requests").textContent.includes(text)) return;
    clearInterval(timer);
    press.click();
    done();
  }, 5);
  stopPolling(); poll();
})"""


@pytest.mark.parametrize("first", ["permission", "question"])
def test_a_new_request_takes_no_press_that_was_meant_for_the_last(filled, seeded, delivered, first):
    page, expect, pane, _ = filled("tasks")
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90, kind=first, summary="first command")
    page.reload()
    page.locator("#rows .row-title", has_text="Work of a").first.click()
    expect(pane.locator(".task-ask")).to_have_count(1)
    _close(conn, "a-1")
    _ask(conn, "a", "a-2", 1, summary="second command")
    page.evaluate(PRESS_AS_IT_APPEARS, [".task-ask-allow", "second command"])
    page.wait_for_timeout(1000)
    assert delivered == []
    pane.locator(".task-ask-allow").click()
    expect(pane.locator(".task-ask-allow")).to_have_count(0)
    assert delivered == [("a-2", "y")]


def test_a_codex_command_that_was_read_late_takes_no_press_at_once(dispatcher_page, seeded, monkeypatch):
    page, expect = dispatcher_page
    conn, tid = seeded
    now, reads, keys = time.time(), [], []
    monkeypatch.setattr(agents, "live_sessions", lambda: agents.LiveSessions({"web-sid": os.getpid()}, {"codex"}))
    with conn:
        _open_wait(conn, "web-sid", now - 30)

    def screen(route):
        reads.append(1)
        if len(reads) > 1:
            time.sleep(1.2)
        route.fulfill(json={"screen": f"command {len(reads)}\n1. Yes\n2. No", "hash": f"h{len(reads)}", "waitSince": now, "terminal": "cmux",
                            "approval": {"command": f"command {len(reads)}", "reason": "r", "deny": "3", "prefix": ""}})
    page.route("**/api/sessions/web-sid/screen", screen)
    page.route("**/api/sessions/web-sid/keys", lambda route: (keys.append(1), route.fulfill(json={"sent": True})))
    page.goto(page.url.split("?")[0].split("#")[0] + "?view=tasks")
    page.locator(f'#rows [data-id="{tid}"] .row-title').click()
    expect(page.locator("#detail .approval-summary")).to_contain_text("command 1")
    with conn:
        conn.execute("DELETE FROM session_wait WHERE session_id = 'web-sid'")
        _open_wait(conn, "web-sid", now - 2)
    page.evaluate(PRESS_AS_IT_APPEARS, [".approval-once", "command 2"])
    page.wait_for_timeout(1000)
    assert keys == []
    page.locator("#detail .approval-once").click()
    page.wait_for_timeout(200)
    assert keys == [1]


LOW = [(390, 664), (390, 700), (1000, 700), (1280, 650), (1280, 720), (1440, 700), (1440, 860)]


@pytest.mark.parametrize("steps", [16, 34])
def test_a_long_command_opens_at_its_first_line(filled, seeded, steps):
    """The head stays while the pane scrolls. It covered "git push --force", and Allow was in view below."""
    page, expect, pane, _ = filled("tasks")
    conn, _ = seeded
    _ask(conn, "a", "a-1", 60, summary="git push --force origin main && " + " && ".join(f"echo step-{n} >> /var/log/some/path/{n}.log" for n in range(steps)))
    hidden = {}
    for width, height in LOW:
        page.set_viewport_size({"width": width, "height": height})
        page.goto(page.url.split("?")[0].split("#")[0] + "?view=tasks")
        page.locator("#rows .row-title", has_text="Work of a").first.click()
        expect(pane.locator("#reply-requests code")).to_be_visible()
        page.wait_for_timeout(250)
        hidden[width, height] = page.evaluate("""() => document.querySelector("#detail > header").getBoundingClientRect().bottom
            - document.querySelector("#reply-requests code").getBoundingClientRect().top""")
    assert all(pixels <= 0 for pixels in hidden.values()), hidden


@pytest.mark.parametrize("size", [(390, 646), (390, 700), (1200, 646), (1440, 700)])
def test_what_has_the_focus_or_was_just_said_is_in_view(filled, seeded, size):
    page, expect, pane, _ = filled("tasks", *size)
    conn, _ = seeded
    _ask(conn, "a", "a-1", 540, summary="rm -rf build && " + " && ".join(f"echo {n} >> /var/log/some/long/path/{n}.log" for n in range(14)), danger="rm -rf")
    page.reload()
    page.locator("#rows .row-title", has_text="Work of a").first.click()
    page.locator("#reply-body").click()
    page.keyboard.type("yes")
    page.keyboard.press("Enter")
    status = page.locator("#reply-status")
    expect(status).to_contain_text("Not sent")
    assert status.evaluate(SHARE_IN_VIEW) > .95
    page.evaluate("document.querySelector('#detail').scrollTop = 1e6")
    page.locator("#reply-body").focus()
    for _ in range(6):
        page.keyboard.press("Shift+Tab")
        page.wait_for_timeout(50)
        name, share = page.evaluate(f"() => [document.activeElement.outerHTML.slice(0, 80), ({SHARE_IN_VIEW})(document.activeElement)]")
        assert share > .8, name


def test_the_question_stays_when_the_other_source_does_not_have_it(filled, seeded):
    page, expect, pane, _ = filled("tasks")
    conn, tid = seeded
    now = time.time()
    with conn:
        order = mailbox.send(conn, kind="handoff", sender="desk", to_type="session", to_value="web-sid", subject="Do it", body="Brief",
                             sender_verified=True, now=now - 60)
        mailbox.mark_delivered(conn, [order], "web-sid", "hook-inject", now - 59)
        mailbox.ack(conn, order, "web-sid", now - 58, "accepted")
        conn.execute("UPDATE task SET handoff_id=? WHERE id=?", (order, tid))
        asked = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="desk", reply_to=order,
                             body="Shall we start with 24 partitions?", sender_verified=True, now=now - 30)
    waittab.mark(conn, "web-sid", lanes.REPLY_REASON, now - 30, move=False, reply_id=asked)
    page.reload()
    page.locator(f'#rows [data-id="{tid}"] .row-title').click()
    expect(pane.locator("#reply-history")).to_contain_text("Shall we start with 24 partitions?")
    expect(pane.locator("#reply-requests .request")).to_have_count(0)  # once is enough
    pane.locator("#task-source").select_option("terminal")
    expect(pane.locator("#reply-requests .request")).to_be_visible()
    pane.locator("#task-source").select_option("mail")
    expect(pane.locator("#reply-requests .request")).to_have_count(0)


@pytest.mark.parametrize("width", [1000, 390])
def test_the_dispatcher_key_works_over_a_pane(filled, width):
    page, expect, pane, titles = filled("memos", width)
    titles.nth(1).click()
    page.keyboard.press("Meta+j")
    page.keyboard.type("hello")
    expect(page.locator("#desk-input")).to_have_value("hello")
    expect(page.locator("#desk-input")).to_be_in_viewport(ratio=1)


@pytest.mark.parametrize("width", [1440, 1000])
def test_back_gives_the_focus_to_the_row(filled, width):
    page, expect, pane, titles = filled("tasks", width)
    title = titles.filter(has_text="Other work 3").first
    title.click()
    page.go_back()
    expect(pane).to_be_hidden()
    expect(title).to_be_focused()


@pytest.mark.parametrize("size", [(390, 700), (1280, 650), (1440, 700)])
def test_the_field_stays_where_it_is_when_the_agent_says_more(filled, seeded, size):
    page, expect, pane, _ = filled("tasks", *size)
    conn, _ = seeded
    said = [("user", "x"), ("assistant", "one")]
    _transcript("a", said)
    _ask(conn, "a", "a-1", 60, summary="git push --force origin main && " + " && ".join(f"echo step-{n} >> /var/log/some/path/{n}.log" for n in range(16)))
    page.reload()
    page.locator("#rows .row-title", has_text="Work of a").first.click()
    expect(pane.locator("#reply-history")).to_contain_text("one")
    assert page.evaluate("document.querySelector('#detail').scrollTop") == 0  # the command first
    field = page.locator("#reply-body")
    field.click()
    page.keyboard.type("leave the dist folder and only push the tag")
    at = field.bounding_box()["y"]
    _transcript("a", [*said, ("assistant", "two")])
    page.evaluate("stopPolling(); poll()")
    expect(pane.locator("#reply-history")).to_contain_text("two")
    page.wait_for_timeout(200)
    assert abs(field.bounding_box()["y"] - at) < 2
    page.keyboard.press("Enter")
    expect(field).to_have_value("")
    page.wait_for_timeout(300)
    assert field.evaluate(SHARE_IN_VIEW) > .95 and page.locator("#reply-status").evaluate(SHARE_IN_VIEW) > .95
