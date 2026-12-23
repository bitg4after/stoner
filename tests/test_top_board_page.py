import time

import pytest

from stoner import goals, tasks
from tests.test_top_board import _pr, _turn
from tests.test_top_web import _claude_session, _open_wait, browser_api, dispatcher_page, seeded  # noqa: F401  (fixtures)

pytestmark = pytest.mark.parametrize("browser_api", [True], indirect=True)  # the personal, writable dashboard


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


def test_opening_a_card_goes_to_the_page_that_has_it(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, tid = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "asks", now, "Asks")
        _open_wait(conn, "asks", now - 70, reason="question")
        goals.add(conn, "no-lead", "Private outcome", "2099-01-31", ["Private result"], now)
    _open(page)
    _card(page, "session:asks").locator(".open").click()
    expect(page.locator('#views [data-view="responses"]')).to_have_attribute("aria-current", "true")
    page.go_back()
    expect(page.locator("#board")).to_be_visible()
    _card(page, "session:web-sid").locator(".open").press("Enter")
    assert f"view=tasks&id={tid}" in page.url
    page.go_back()
    goal = page.locator('[data-column="backlog"] .card', has_text="no-lead")
    assert "Private" not in page.locator("#board").inner_text()
    goal.locator(".open").click()
    assert "view=sessions" in page.url


@pytest.mark.parametrize("width,height,columns,rails", [
    (1440, 900, 5, 0), (1100, 700, 3, 2), (720, 700, 3, 2), (390, 844, 1, 0), (320, 568, 1, 0), (844, 390, 3, 2)])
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
    wide = page.evaluate("[document.documentElement.scrollWidth, innerWidth, ...[...document.querySelectorAll('#board .body')].map(el => el.scrollWidth - el.clientWidth)]")
    assert wide[0] <= wide[1] and max(wide[2:]) <= 0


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


def test_long_columns_start_short_and_old_stops_are_folded(dispatcher_page, seeded):
    page, expect = dispatcher_page
    with seeded[0] as conn:
        _agents(conn, 10, time.time(), idle=5 * 86400)
    _open(page)
    work = page.locator('[data-column="work"]')
    expect(work.locator(".name span")).to_have_text(str(page.evaluate("states.board.data.cards.filter(card => card.column === 'work').length")))
    before = work.locator(".card").count()
    work.locator(".link").last.click()
    expect(work.locator(".card")).to_have_count(before + 10)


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
