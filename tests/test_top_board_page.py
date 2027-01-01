import re
import time
from pathlib import Path

import pytest

from stoner import goals, store, tasks
from tests.test_top_board import _pr, _turn
from tests.test_top_web import _claude_session, _closed_prompt, _open_wait, browser_api, dispatcher_page, seeded  # noqa: F401  (fixtures)

personal = pytest.mark.parametrize("browser_api", [True], indirect=True)  # the personal, writable dashboard


def _open(page, width=1440, height=900):
    page.set_viewport_size({"width": width, "height": height})
    page.locator('#task-layout [data-layout="board"]').click()
    page.locator("#board h2").first.wait_for(state="attached")


def _refresh(page):
    page.evaluate("async () => { while (inFlight) await new Promise(done => setTimeout(done, 20)); await poll(); }")


def _card(page, key, column=None):
    within = f'[data-column="{column}"] ' if column else ""
    return page.locator(f'#board {within}[data-card="{key}"]')


def _agents(conn, count, now, state="working", idle=600):
    for i in range(count):
        sid = f"agent-{i:03}"
        _claude_session(conn, sid, now, sid)
        _turn(conn, sid, now - idle - 60, now - idle - i)
        tasks.add(conn, f"Job {i}", now - idle, owner=sid, state=state)


@personal
def test_the_board_is_a_layout_of_the_task_page_and_is_remembered(dispatcher_page, seeded):
    page, expect = dispatcher_page
    choice = page.locator("#task-layout button")
    expect(choice.nth(0)).to_have_attribute("aria-pressed", "true")  # the list stays the default
    _open(page)
    expect(choice.nth(1)).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#results")).to_be_hidden()
    expect(page.locator('#views [data-view="tasks"]')).to_have_attribute("aria-current", "true")
    assert page.locator('#views [data-view="board"]').count() == 0 and "view=board" in page.url
    page.locator('#views [data-view="responses"]').click()
    expect(page.locator("#board")).to_be_hidden()
    expect(page.locator("#task-layout")).to_be_hidden()
    page.locator('#views [data-view="tasks"]').click()
    expect(page.locator("#board")).to_be_visible()
    page.evaluate(f"openView('tasks', '{seeded[1]}')")  # a link to one task needs the list
    expect(page.locator("#results")).to_be_visible()
    page.locator('#task-layout [data-layout="tasks"]').click()
    page.locator('#views [data-view="responses"]').click()
    page.locator('#views [data-view="tasks"]').click()
    expect(page.locator("#results")).to_be_visible()
    expect(page.locator("#board")).to_be_hidden()


@personal
def test_a_card_moves_to_the_column_that_the_ledger_gives_it(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, tid = seeded
    now = time.time()
    with conn:
        _turn(conn, "web-sid", now - 60)
        conn.execute("UPDATE task SET title='<b>Visible</b> task' WHERE id=?", (tid,))
    _open(page)
    card = _card(page, "session:web-sid")
    expect(_card(page, "session:web-sid", "work")).to_be_visible()
    expect(card.locator("h3")).to_have_text("<b>Visible</b> task")  # text, never markup
    with conn:
        _open_wait(conn, "web-sid", now - 30)
    _refresh(page)
    expect(_card(page, "session:web-sid", "mine")).to_be_visible()
    expect(page.locator('[data-column="mine"] .name span')).to_have_text("1")
    with conn:
        conn.execute("UPDATE session_wait SET cleared_at=?", (now,))
        _turn(conn, "web-sid", now - 600, now - 300)
        _pr(conn, "web-sid", 7, now)
    _refresh(page)
    expect(_card(page, "session:web-sid", "review")).to_be_visible()
    link = card.locator("a")
    expect(link).to_have_attribute("href", "https://github.com/o/shop/pull/7")
    expect(link).to_have_attribute("rel", "noopener noreferrer")


@personal
def test_opening_a_card_never_leaves_the_board(browser_api, dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, tid = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "asks", now, "Asks")
        _open_wait(conn, "asks", now - 70, reason="question")
        goals.add(conn, "no-lead", "Private outcome", "2099-01-31", ["Private result"], now)
    _open(page)
    for key in ("session:asks", "session:web-sid"):
        _card(page, key).locator(".open").press("Enter")
        expect(_card(page, key)).to_have_class(re.compile(r"\bon\b"))
        expect(page.locator("#board-pane #reply-compose")).to_be_visible()
        assert "view=board" in page.url
    server, page = browser_api.server, page.context.browser.new_page(viewport={"width": 1440, "height": 900})
    page.goto(f"{server.origin}/#{server.token}")  # a browser that is not paired cannot read a chat, and sees what is known
    _open(page)
    pane = page.locator("#board-pane")
    for key in ("session:asks", "session:web-sid", "goal:no-lead"):
        _card(page, key).locator(".open").click()
        expect(_card(page, key)).to_have_class(re.compile(r"\bon\b"))
        expect(pane.locator(".about")).to_be_visible()
        expect(pane.locator("#reply-history, #reply-compose").locator("visible=true")).to_have_count(0)
        assert "view=board" in page.url and "Private" not in page.locator("#board-stage").inner_text()
        page.keyboard.press("Escape")
        page.wait_for_timeout(700)  # the cards moved when the pane closed, and what has just moved takes no press


@pytest.mark.parametrize("width,height,columns,rails", [
    (1440, 900, 5, 0), (1100, 700, 3, 2), (720, 700, 3, 2), (390, 844, 1, 0), (320, 568, 1, 0), (844, 390, 3, 2)])
@personal
def test_every_column_is_reachable_without_scrolling_sideways(dispatcher_page, seeded, width, height, columns, rails):
    page, expect = dispatcher_page
    with seeded[0] as conn:
        _agents(conn, 12, time.time())
        _open_wait(conn, "web-sid", time.time() - 30)
    _open(page, width, height)
    expect(page.locator("#board [data-column]")).to_have_count(columns)
    expect(page.locator("#board .rail")).to_have_count(rails)
    expect(page.locator('[data-column="mine"]')).to_be_visible()  # never folds first
    if columns == 1:
        page.locator("#board .tabs .work").click()
        expect(page.locator('[data-column="work"] .card')).to_have_count(6)
        expect(page.locator("#board .tabs .work")).to_be_focused()
    elif rails:
        page.locator("#board .rail").first.click()
        expect(page.locator('[data-column="backlog"] h2')).to_be_focused()
        expect(page.locator("#board [data-column]")).to_have_count(columns)
        expect(page.locator('[data-column="mine"]')).to_be_visible()
    wide = page.evaluate("[document.documentElement.scrollWidth - innerWidth, ...[...document.querySelectorAll('#board .body, #board .tabs')].map(el => el.scrollWidth - el.clientWidth)]")
    assert max(wide) <= 0
    # Every tab, fold and heading lies inside the window, side by side.
    boxes = [el.bounding_box() for el in page.locator("#board .tabs button, #board .rail, #board .column").all() if el.is_visible()]
    assert all(box["x"] >= 0 and box["x"] + box["width"] <= width + .5 for box in boxes)
    if columns > 1:
        assert len({round(box["y"]) for box in boxes[1:-1]}) <= 2 and len({round(box["x"]) for box in boxes}) == 5
        page.set_viewport_size({"width": 390, "height": 844})  # the layout follows the window
        expect(page.locator("#board .tabs button")).to_have_count(5)


@personal
def test_a_refresh_keeps_the_focus_the_scroll_position_and_a_press(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    now = time.time()
    with conn:
        _agents(conn, 60, now)
    _open(page)
    work = page.locator('[data-column="work"]')
    more = work.locator(".link")
    more.click()
    expect(more).to_have_attribute("aria-expanded", "true")
    expect(more).to_be_focused()
    third = work.locator(".open").nth(40)
    third.focus()
    key, following = third.get_attribute("data-key"), work.locator(".open").nth(41).get_attribute("data-key")
    top = work.locator(".body").evaluate("el => el.scrollTop")
    assert top > 0
    page.evaluate("window.kept = document.querySelector('[data-column=\"review\"]')")
    with conn:
        tasks.add(conn, "Unassigned", now)
    _refresh(page)
    expect(page.locator('[data-column="backlog"]')).to_contain_text("Unassigned")
    assert page.evaluate("document.activeElement.dataset.key") == key
    assert work.locator(".body").evaluate("el => el.scrollTop") == top
    assert page.evaluate("window.kept.isConnected")  # a column without a change is not drawn again
    sid = key.removeprefix("card:session:")
    with conn:  # the focused card leaves: the focus stays in the column
        _pr(conn, sid, 9, now)
    _refresh(page)
    expect(_card(page, "session:" + sid, "review")).to_be_visible()
    assert page.evaluate("document.activeElement.dataset.key") == following
    # A card under a press does not move away from the pointer.
    first = page.locator('[data-column="review"] .open')
    first.hover()
    page.mouse.down()
    with conn:
        conn.execute("UPDATE pull_request SET state='MERGED'")
    _refresh(page)
    expect(first).to_be_attached()
    page.mouse.move(5, 5)
    page.mouse.up()
    expect(first).to_have_count(0)


@personal
def test_a_column_keeps_its_scroll_position_when_it_is_drawn_again(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    now = time.time()
    with conn:
        for i in range(12):
            _claude_session(conn, f"asks-{i:02}", now, f"Asks {i}")
            conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,state,created_at) "
                         "VALUES(?,?,'permission','Bash',?,'sent',?)", (f"t{i}", f"asks-{i:02}", "\n".join(["echo line"] * 40), now - 90 + i))
    _open(page)
    body, command = page.locator('[data-column="mine"] .body'), _card(page, "session:asks-00").locator("code")
    command.evaluate("el => { el.scrollTop = 120; }")
    body.evaluate("el => { el.scrollTop = 40; }")
    with conn:
        _open_wait(conn, "web-sid", now)
    _refresh(page)
    expect(_card(page, "session:web-sid", "mine")).to_be_attached()
    assert (body.evaluate("el => el.scrollTop"), command.evaluate("el => el.scrollTop")) == (40, 120)


@personal
def test_text_being_copied_holds_only_its_own_column_and_not_for_long(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    now = time.time()
    page.clock.install(time=now)
    page.reload()
    with conn:
        _claude_session(conn, "asks", now, "Asks")
        conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,state,created_at) "
                     "VALUES('t','asks','permission','Bash','git push','sent',?)", (now - 90,))
    _open(page)
    command = _card(page, "session:asks").locator("code")
    command.click(click_count=3)
    assert page.evaluate("getSelection().toString().trim()") == "git push"
    with conn:
        conn.execute("UPDATE remote_ask SET state='stale'")
        tasks.add(conn, "Unassigned", now)
    _refresh(page)
    expect(page.locator('[data-column="backlog"]')).to_contain_text("Unassigned")
    expect(command).to_be_attached()  # still under the selection
    page.clock.run_for(11_000)
    expect(command).to_have_count(0)


@personal
def test_coming_back_to_the_board_shows_the_present_and_the_card_that_was_opened(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    with conn:
        free = tasks.add(conn, "Nobody has this", time.time())
    bare = page.url
    _open(page)
    page.go_back()  # the first address says nothing about the layout; it was the list
    assert page.url == bare
    expect(page.locator("#results")).to_be_visible()
    page.go_forward()
    card = _card(page, f"task:{free}").locator(".open")
    card.press("Enter")
    page.locator("#board-pane").get_by_role("button", name="Show in the task list").click()
    expect(page.locator("#board")).to_be_hidden()
    page.go_back()
    expect(card).to_be_focused()


@personal
def test_a_card_that_left_during_the_press_opens_nothing(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    with conn:
        free = tasks.add(conn, "Soon taken", time.time())
    _open(page)
    card = _card(page, f"task:{free}")
    card.locator(".open").hover()
    page.mouse.down()
    with conn:
        conn.execute("DELETE FROM task WHERE id=?", (free,))
    _refresh(page)
    expect(card).to_be_attached()
    page.mouse.up()
    expect(card).to_have_count(0)
    expect(page.locator("#board")).to_be_visible()  # and the fixture fails on any script error


@personal
def test_a_command_that_may_hold_a_secret_is_shown_only_where_it_is_answered(dispatcher_page, seeded):
    """The card is a list like My responses: the masking misses some shapes, so the command waits for the answer window."""
    from stoner import remote
    page, expect = dispatcher_page
    conn, _ = seeded
    now, command = time.time(), "source .env; ./db-shell hunter2 shop"
    with conn:
        _claude_session(conn, "tab-sid", now - 60, "Closed prompt")
        _open_wait(conn, "tab-sid", now - 60)
        conn.execute("UPDATE session_wait SET tool_use_id = 'key1' WHERE session_id = 'tab-sid'")
        _closed_prompt(conn, now, command=command, danger=remote.dangers(command, command)[0], state="sent", created_at=now - 60)
    _open(page)
    card = _card(page, "session:tab-sid", "mine")
    expect(card).to_contain_text("may contain a secret")
    expect(page.locator("#board")).not_to_contain_text("hunter2")
    card.get_by_role("button", name="See it and answer in the chat").click()
    expect(page.locator("#board-pane .request")).to_contain_text("hunter2")
    expect(page.locator("#board-pane .request").get_by_role("button", name="Deny", exact=True)).to_be_visible()
    expect(page.locator("#board")).not_to_contain_text("hunter2")


@personal
def test_a_browser_that_is_not_connected_reads_how_to_connect_and_gets_no_buttons(dispatcher_page, browser_api, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    now = time.time()
    with conn:
        for n, command in enumerate(("ls", "rm -rf build")):
            _claude_session(conn, f"s{n}", now - 60, f"Work {n}")
            _open_wait(conn, f"s{n}", now - 60)
            conn.execute("UPDATE session_wait SET tool_use_id = ? WHERE session_id = ?", (f"key{n}", f"s{n}"))
            conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,danger,state,created_at,wait_key) VALUES(?,?,'permission','Bash',?,?,'sent',?,?)",
                         (f"t{n}", f"s{n}", command, "rm -rf" if n else None, now - 60, f"key{n}"))
    other = page.context.browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
    other.goto(f"{browser_api.server.origin}/?view=board#{browser_api.server.token}")
    mine = other.locator('#board [data-column="mine"]')
    expect(mine.locator(".card")).to_have_count(2)
    expect(mine.locator(".connect")).to_have_count(1)
    expect(mine.locator(".connect")).to_contain_text("Connect another browser")
    expect(mine.locator(".answer")).to_have_count(0)
    _open(page)  # the connected one answers as before
    expect(_card(page, "session:s0", "mine").get_by_role("button", name="Allow", exact=True)).to_be_visible()
    expect(page.locator("#board .connect")).to_have_count(0)


@personal
def test_requests_the_page_cannot_answer_and_chores_come_after_the_questions(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, tid = seeded
    now = time.time()
    with conn:
        conn.execute("INSERT INTO user_run(id,path,sha256,size,summary,requester,state,created_at,expires_at,announced_at) "
                     "VALUES('run1','/p','x',1,'s','web-sid','announced',?,?,?)", (now - 900, now + 600, now - 900))
        _claude_session(conn, "asks", now, "Asks")
        _open_wait(conn, "asks", now - 70, reason="question")
        tasks.add(conn, "Log in once", now, state="waiting-user", next_step="Save the key")
        for n, sid in enumerate(("older", "newer")):
            _claude_session(conn, sid, now, sid)
            _pr(conn, sid, 20 + n, now - 500 + 100 * n)
    _open(page)
    mine = page.locator('[data-column="mine"]')
    expect(mine.locator(".group")).to_have_text(["Answer elsewhere 1", "For you to do 1"])
    assert [el.get_attribute("data-card") for el in mine.locator(".card").all()][:2] == ["session:asks", "session:web-sid"]
    review = page.locator('[data-column="review"] .card')
    assert [el.get_attribute("data-card") for el in review.all()] == ["session:older", "session:newer"]  # the longest wait first
    expect(page.locator('[data-column="done"] .none')).to_have_text("Nothing finished in the last day.")
    page.set_viewport_size({"width": 390, "height": 844})
    expect(page.locator("#board .tabs .mine span")).to_have_text("3")
    expect(page.locator("#board .tabs .mine small")).to_have_text("Incl. 1 to do")


@pytest.mark.parametrize("browser_api", [False], indirect=True)
def test_the_read_only_board_shows_what_is_asked_beside_it(browser_api, seeded):
    playwright = pytest.importorskip("playwright.sync_api")
    server = browser_api.server
    conn, _ = seeded
    with conn:
        _open_wait(conn, "web-sid", time.time() - 90)
        store.set_setting(conn, "lang", "ko")
    with playwright.sync_playwright() as driver:
        if not Path(driver.chromium.executable_path).exists():
            pytest.skip("Install Playwright Chromium and set PLAYWRIGHT_BROWSERS_PATH")
        browser = driver.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{server.origin}/#{server.token}")
        _open(page)
        playwright.expect(page.locator('[data-column="mine"] h2')).to_have_text("내 답 필요")
        card = _card(page, "session:web-sid", "mine")
        playwright.expect(card.locator("time")).to_contain_text("째")
        card.locator(".open").click()
        playwright.expect(page.locator("#board-pane .request")).to_be_visible()
        playwright.expect(page.locator("#board-pane .request button")).to_have_count(0)
        assert "view=board" in page.url
        browser.close()
        assert not errors


@personal
def test_a_card_without_a_time_is_not_an_old_stop(dispatcher_page):
    page, expect = dispatcher_page
    _open(page)
    page.evaluate("""() => { const data = {...states.board.data}; data.cards = [{id: 'codex:t', column: 'work', status: 'stopped', since: null,
        title: 'Temporary', goals: [], repo: '', session: null, agent: 'codex', managed: true}]; board.render(data); }""")
    expect(page.locator('[data-column="work"] .card')).to_have_count(1)


@personal
def test_shared_stopped_tasks_have_the_same_count_on_phone_and_desktop(dispatcher_page, seeded):
    page, expect = dispatcher_page
    now = time.time()
    with seeded[0] as conn:
        _turn(conn, "web-sid", now - 600, now - 300)
        tasks.add(conn, "Another stopped task", now - 500, owner="web-sid")
    _open(page, 390, 844)
    tab = page.locator("#board .tabs .work")
    expect(tab.locator("small")).to_have_text("2 stopped")
    tab.click()
    work = page.locator('[data-column="work"]')
    for width in (390, 1440):
        page.set_viewport_size({"width": width, "height": 844})
        expect(work.locator(".name small")).to_have_text("2 stopped")
        expect(work.locator(".group")).to_have_text("Stopped 2")
        expect(work.locator(".card")).to_have_count(1)


@personal
def test_long_columns_start_short_and_old_stops_are_folded(dispatcher_page, seeded):
    page, expect = dispatcher_page
    with seeded[0] as conn:
        _agents(conn, 10, time.time(), idle=5 * 86400)
    _open(page)
    work = page.locator('[data-column="work"]')
    stopped = page.evaluate("states.board.data.cards.filter(card => card.status === 'stopped').length")
    expect(work.locator(".name span")).to_have_text(str(page.evaluate("states.board.data.cards.filter(card => card.column === 'work').length") - stopped))
    expect(work.locator(".name")).to_contain_text(f"{stopped} stopped")  # beside the number of those that work, as in the list
    before = work.locator(".card").count()
    work.locator(".link").last.click()
    expect(work.locator(".card")).to_have_count(before + 10)


@personal
def test_times_stay_current_without_a_change(dispatcher_page, seeded):
    page, expect = dispatcher_page
    now = time.time()
    with seeded[0] as conn:
        _turn(conn, "web-sid", now - 300, now - 130)
    page.clock.install(time=now)
    page.reload()
    _open(page)
    label = _card(page, "session:web-sid").locator("time")
    expect(label).to_have_text("for 2m")
    page.clock.run_for(180_000)
    expect(label).to_have_text("for 5m")
