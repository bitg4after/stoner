"""Arrow keys on the board (board-keys.js). The rules are in docs/spec/agent-board.md, "폭, 많은 카드, 휴대폰, 키보드"."""
import re
import time

import pytest

from stoner import tasks, top_web
from tests.test_top_board_answers import _ask, _button, delivered, dialog, terminal  # noqa: F401  (fixtures)
from tests.test_top_board_move import _state, board  # noqa: F401  (fixture)
from tests.test_top_board_order import _until, backlog  # noqa: F401  (fixture)
from tests.test_top_board_page import _agents, _card, _open, _refresh
from tests.test_top_web import browser_api, dispatcher_page, seeded  # noqa: F401  (fixtures)

pytestmark = pytest.mark.parametrize("browser_api", [True], indirect=True)


def _at(page):
    """What has the focus: the key of the card that it is the title of, or its own."""
    return page.evaluate("""() => {
        const at = document.activeElement, card = at.closest('[data-card]');
        return card && at.matches('.open') ? card.dataset.card : at.dataset.key || at.id || at.tagName;
    }""")


def _press(page, *keys):
    for key in keys:
        page.keyboard.press(key)
    return _at(page)


def _title(page, key):
    page.locator(f'#board [data-card="{key}"] .open').focus()


def _in_view(page):
    """Whether the title with the focus can be seen, and its card with the line around it, if that fits."""
    return page.evaluate("""() => {
        const at = document.activeElement, card = at.closest('.card'), body = at.closest('.body').getBoundingClientRect();
        const top = Math.max(body.top, 0) - 1, bottom = Math.min(body.bottom, innerHeight) + 1;
        const [a, b] = [at, card].map(el => el.getBoundingClientRect());
        return a.top >= top && a.bottom <= bottom && (b.height > bottom - top || b.top - 3 >= top && b.bottom + 3 <= bottom);
    }""")


def test_up_and_down_go_from_card_to_card_and_stop_at_the_ends(backlog):  # noqa: F811
    page, expect, conn, ids = backlog
    d, c, b, a = (f"task:{ids[name]}" for name in "DCBA")
    _title(page, d)
    assert [_press(page, "ArrowDown") for _ in range(4)] == [c, b, a, a]
    assert [_press(page, "ArrowUp") for _ in range(4)] == [b, c, d, d]
    page.locator("#board-name-backlog").focus()  # the name of the column, where a folded one puts the focus when it opens
    assert _press(page, "ArrowUp") == "board-name-backlog"
    assert _press(page, "ArrowDown") == d
    for keys in ("Shift+ArrowDown", "Control+ArrowDown", "Meta+ArrowDown", "Alt+ArrowRight"):
        page.evaluate("addEventListener('keydown', event => { window.taken = event.defaultPrevented; event.preventDefault(); }, {once: true})")
        assert (_press(page, keys), page.evaluate("taken")) == (d, False), keys
    _press(page, "Alt+ArrowDown")  # moves the card, and the focus stays on it
    _until(page, expect, conn, ids, "CDBA")
    assert _at(page) in (d, "undo:" + d)
    assert _press(page, "ArrowDown") == b


def test_down_goes_on_to_the_button_that_shows_more(dispatcher_page, seeded):  # noqa: F811
    page, expect = dispatcher_page
    conn, _ = seeded
    with conn:
        conn.execute("DELETE FROM task")
        for n in range(11):
            tasks.add(conn, f"Task {n}", time.time() + n)
    _open(page)
    page.locator("#board [data-column=backlog] .open").nth(7).focus()
    fold = _press(page, "ArrowDown")
    assert fold.startswith("fold:backlog")
    page.keyboard.press("Enter")
    expect(page.locator("#board [data-column=backlog] .card")).to_have_count(11)
    assert _at(page) == fold
    last = page.locator("#board [data-column=backlog] .card").last.get_attribute("data-card")
    assert _press(page, "ArrowUp") == last and _in_view(page)


def test_left_and_right_go_to_the_card_at_the_same_height_and_pass_empty_columns(board):  # noqa: F811
    page, expect, conn, ids = board
    a, b, c, new, over = "session:a", "session:b", "session:c", f"task:{ids['new']}", f"task:{ids['over']}"
    _title(page, new)
    assert [_press(page, "ArrowRight") for _ in range(5)] == [a, b, c, over, over]
    assert [_press(page, "ArrowLeft") for _ in range(5)] == [c, b, a, new, new]
    with conn:
        tasks.update(conn, ids["a"], time.time(), state="done")
        conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id='a'", (time.time(),))
    _refresh(page)
    expect(page.locator("#board [data-column=work] .card")).to_have_count(0)
    _title(page, new)
    assert _press(page, "ArrowRight") == b
    with conn:
        for n in range(6):
            tasks.add(conn, f"Task {n}", time.time() + n)
    _refresh(page)
    expect(page.locator("#board [data-column=backlog] .card")).to_have_count(7)
    page.locator("#board [data-column=backlog] .open").nth(6).focus()
    assert _press(page, "ArrowRight") == b  # the only one, though it is higher


def test_the_card_at_the_same_height_is_the_one_beside_it(dispatcher_page, seeded):  # noqa: F811
    page, expect = dispatcher_page
    conn, _ = seeded
    now = time.time()
    with conn:
        conn.execute("DELETE FROM task")
        for n in range(8):
            tasks.add(conn, f"Task {n}", now + n)
    _agents(conn, 3, now)
    for n in range(3):
        _ask(conn, f"agent-{n:03}", f"ask-{n}", 100 - n)
    _open(page)
    expect(page.locator("#board [data-column=mine] .card")).to_have_count(3)
    beside = []
    for card in page.locator("#board [data-column=mine] .open").all():
        card.focus()
        box = card.bounding_box()
        middle = box["y"] + box["height"] / 2
        beside.append(_press(page, "ArrowLeft"))
        to = _card(page, beside[-1], "backlog").bounding_box()
        assert to["y"] - 10 <= middle <= to["y"] + to["height"] + 10  # 10: the space between two cards
    assert len(set(beside)) == 3


def test_an_arrow_never_lands_on_an_answer_and_belongs_to_the_text_in_a_field(board, delivered):  # noqa: F811
    page, expect, conn, ids = board
    b, a = "session:b", "session:a"
    _ask(conn, "a", "a-1", 50, kind="question", summary="Which color?")
    _refresh(page)
    expect(_card(page, a, "mine")).to_be_visible()
    order = [el.get_attribute("data-card") for el in page.locator("#board [data-column=mine] .card").all()]
    assert order == [b, a]
    _button(_card(page, b), "Allow").focus()
    assert _press(page, "ArrowDown") == a  # from anywhere in the card
    field = _card(page, a).locator("textarea")
    field.fill("one two")
    for key in ("End", "ArrowLeft", "ArrowUp", "ArrowDown", "ArrowRight"):
        page.keyboard.press(key)
        assert field.evaluate("el => el === document.activeElement"), key
    _title(page, a)
    _press(page, *["ArrowUp", "ArrowDown", "ArrowRight", "ArrowLeft"] * 5)
    assert page.evaluate("document.activeElement.matches('.open')")
    assert not delivered and field.input_value() == "one two"


def test_a_refresh_keeps_the_place_and_enter_opens_the_chat(board):  # noqa: F811
    page, expect, conn, ids = board
    _title(page, f"task:{ids['new']}")
    assert _press(page, "ArrowRight", "ArrowRight") == "session:b"
    with conn:
        tasks.add(conn, "Another", time.time())
    _refresh(page)
    assert _at(page) == "session:b"
    page.keyboard.press("Enter")
    expect(page.locator("#board-pane-title")).to_have_text("Work of b")
    page.keyboard.press("Escape")
    assert _at(page) == "session:b"
    assert _press(page, "ArrowRight") == "session:c"


@pytest.mark.parametrize("width", [1440, 900])
def test_the_card_that_an_arrow_goes_to_is_in_sight(dispatcher_page, seeded, width):  # noqa: F811
    page, expect = dispatcher_page
    conn, _ = seeded
    now = time.time()
    with conn:
        conn.execute("DELETE FROM task")
    _agents(conn, 12, now)
    for n in range(9):
        _ask(conn, f"agent-{n:03}", f"ask-{n}", 100 - n, summary="make " + "long " * (60 if n == 4 else 3))
    _open(page, width, 620)
    expect(page.locator("#board [data-column=mine] .card")).to_have_count(9)
    page.locator("#board [data-column=mine] .open").first.focus()
    for key in ["ArrowDown"] * 8 + ["ArrowUp"] * 8:
        before = _at(page)
        assert _press(page, key) != before
        assert _in_view(page), (key, _at(page))
    page.add_style_tag(content="#board .mine .card:nth-child(2) { min-height: 900px }")  # taller than its column
    page.locator("#board [data-column=mine] .open").nth(2).focus()
    _press(page, "ArrowUp")
    assert _in_view(page)


def test_a_folded_column_is_a_stop_that_opens(board):  # noqa: F811
    page, expect, conn, ids = board
    page.set_viewport_size({"width": 900, "height": 800})
    expect(page.locator("#board .rail")).to_have_count(2)
    _title(page, "session:a")
    assert _press(page, "ArrowLeft") == "rail:backlog"
    assert _press(page, "ArrowLeft") == "rail:backlog"
    assert _press(page, "ArrowRight") == "session:a"
    assert _press(page, "ArrowLeft", "Enter") == "board-name-backlog"
    assert _press(page, "ArrowDown") == f"task:{ids['new']}"


def test_one_column_at_a_time_left_and_right_turn_to_the_next(board):  # noqa: F811
    page, expect, conn, ids = board
    page.set_viewport_size({"width": 600, "height": 800})
    expect(page.locator("#board .tabs")).to_be_visible()
    _title(page, "session:b")
    assert _press(page, "ArrowLeft") == "session:b"  # the first one
    assert [_press(page, "ArrowRight") for _ in range(4)] == ["session:a", "session:c", f"task:{ids['new']}", f"task:{ids['over']}"]
    with conn:
        conn.execute("DELETE FROM task WHERE id=?", (ids["new"],))
    _refresh(page)
    assert _press(page, "ArrowLeft") == "tab:backlog"  # nothing is in it
    assert _press(page, "ArrowLeft") == "session:c"


def test_only_what_was_found_is_a_stop(backlog):  # noqa: F811
    page, expect, conn, ids = backlog
    page.locator("#find-words").fill("task b")
    expect(page.locator("#board [data-column=backlog] .card")).to_have_count(1)
    page.locator("#find-words").press("ArrowDown")
    b = f"task:{ids['B']}"
    assert _at(page) == b
    assert (_press(page, "ArrowDown"), _press(page, "ArrowUp")) == (b, b)  # C and A are hidden


HINT = "Arrows move · ? help"
PLACES = """() => [...document.querySelectorAll('#board [data-card], main > header > *:not(#board-keys, #board-log)')].map(el => {
    const {x, y, width, height} = el.getBoundingClientRect();
    return [el.dataset.card || el.id, ...[x, y, width, height].map(Math.round)].join();
})"""


def test_the_keys_are_named_until_one_was_used(board):  # noqa: F811
    page, expect, conn, ids = board
    hint, was = page.locator("#board-keys"), page.evaluate(PLACES)
    _card(page, "session:b").locator(".open").click()  # with the mouse
    page.locator("#board-pane .x").click()
    expect(page.locator("#board-pane")).to_be_hidden()
    expect(hint).to_have_text("")
    page.locator("#board-skip").focus()
    page.keyboard.press("Enter")  # to the first question
    expect(hint).to_have_text(HINT)
    assert page.evaluate(PLACES) == was  # nothing moves for it
    page.locator("#find-words").focus()
    expect(hint).to_have_text("")
    page.keyboard.press("ArrowDown")
    expect(hint).to_have_text(HINT)
    was = _at(page)
    assert _press(page, "ArrowRight") != was
    ring = "document.activeElement.matches('.open:focus-visible')"  # also in Safari, where the mouse was used before
    assert page.evaluate(ring)
    with conn:
        conn.execute("UPDATE task SET title='Another name'")
    _refresh(page)
    expect(page.locator("#board .open").first).to_have_text("Another name")
    assert page.evaluate(ring)
    expect(hint).to_have_text(HINT)  # it can be read to the end
    page.mouse.click(5, 300)
    expect(hint).to_have_text("")
    page.reload()
    _open(page)
    _title(page, "session:a")
    page.keyboard.press("ArrowRight")
    assert _at(page) == "session:b"
    expect(hint).to_have_text("")  # known by now


def test_the_line_about_the_keys_fits_or_keeps_its_question_mark(board):  # noqa: F811
    page, expect, conn, ids = board
    hint = page.locator("#board-keys")
    with conn:  # with the history, the line has the least room
        conn.execute("UPDATE task SET title='A name that is long enough to fill the line of the history'")
        tasks.update(conn, ids["a"], time.time(), state="review")
    _refresh(page)
    for width, rails in ((1440, 0), (1100, 2), (900, 2), (760, 2)):  # it takes only the room that is free
        page.set_viewport_size({"width": width, "height": 800})
        expect(page.locator("#board .rail")).to_have_count(rails)
        page.locator("#find-words").focus()
        was = page.evaluate(PLACES)
        page.keyboard.press("ArrowDown")
        expect(hint).to_have_text(HINT)
        assert page.evaluate(PLACES) == was, width
        assert hint.locator("span").evaluate("""el => {
            const all = document.createRange();
            all.selectNodeContents(el);  // scrollWidth is a whole number, and less than a pixel is enough to cut the text
            return all.getBoundingClientRect().width <= el.getBoundingClientRect().width + .01;
        }"""), width
    page.add_style_tag(content="#board-keys { max-width: 6rem }")
    line, mark = hint.bounding_box(), hint.locator("b").bounding_box()
    assert mark["x"] >= line["x"] and mark["x"] + mark["width"] <= line["x"] + line["width"] + .5


def test_a_question_mark_lists_the_keys_until_the_next_one(board):  # noqa: F811
    page, expect, conn, ids = board
    rows, was = page.locator("#board-help dt"), page.evaluate(PLACES)
    for count in (8, 0, 8):
        page.keyboard.press("?")
        expect(rows).to_have_count(count)
        assert (page.evaluate(PLACES) == was) is (count == 0)  # it pushes the board down, and everything comes back
    page.mouse.click(5, 300)
    expect(rows).to_have_count(0)
    page.locator("#find-words").fill("work")
    page.locator("#find-words").press("?")
    expect(rows).to_have_count(0)
    assert page.locator("#find-words").input_value() == "work?"
    page.locator("#find-words").fill("work")
    _title(page, "session:a")
    page.keyboard.press("?")
    expect(rows).to_have_count(8)
    page.keyboard.press("Escape")  # closes the list and nothing else
    expect(rows).to_have_count(0)
    assert page.locator("#find-words").input_value() == "work"
    page.keyboard.press("?")
    assert _press(page, "ArrowRight") == "session:b"  # does what it does, and closes the list
    expect(rows).to_have_count(0)
    page.locator('#task-layout [data-layout="tasks"]').click()
    page.keyboard.press("?")
    expect(rows).to_have_count(0)


TWICE = pytest.mark.parametrize("dispatcher_page", [{"has_touch": True}, {}], indirect=True, ids=["finger", "mouse"])


def _twice(page, x, y):
    if page.evaluate("navigator.maxTouchPoints"):
        page.touchscreen.tap(x, y)
        page.touchscreen.tap(x, y)
    else:
        page.mouse.dblclick(x, y)


def _list(page, expect, open_=True):
    if open_:
        page.keyboard.press("?")
    expect(page.locator("#board-help dt")).to_have_count(8 if open_ else 0)
    return page.locator("#board-help > *").bounding_box() if open_ else None


@TWICE
def test_two_quick_presses_on_the_list_of_keys_answer_nothing(board, delivered):  # noqa: F811
    page, expect, conn, ids = board
    allow = _button(_card(page, "session:b"), "Allow")
    for width in (320, 390, 600, 700, 768, 900, 1440):
        page.set_viewport_size({"width": width, "height": 844})
        for part in (.02, .5, .98):  # of its height
            expect(allow).to_be_visible()
            page.wait_for_timeout(900)
            box = _list(page, expect)
            button = allow.bounding_box()
            assert box["y"] + box["height"] <= button["y"] or box["x"] + box["width"] <= button["x"] or button["x"] + button["width"] <= box["x"], width
            page.wait_for_timeout(1000)  # the button could be pressed by now
            x = min(max(button["x"] + button["width"] / 2, box["x"] + 5), box["x"] + box["width"] - 5)
            _twice(page, x, box["y"] + box["height"] * part)
            _list(page, expect, open_=False)
            page.wait_for_timeout(200)
            assert not delivered, (width, part)


@TWICE
def test_what_the_list_of_keys_uncovers_waits_before_it_answers(board, delivered):  # noqa: F811
    page, expect, conn, ids = board
    page.add_style_tag(content="#board-help:not(:empty) { position: fixed; inset: 0; z-index: 9; background: gray }")  # as if it lay over the button
    allow = _button(_card(page, "session:b"), "Allow").bounding_box()
    at = allow["x"] + allow["width"] / 2, allow["y"] + allow["height"] / 2
    page.wait_for_timeout(800)
    _list(page, expect)
    page.wait_for_timeout(1000)
    _twice(page, *at)
    _list(page, expect, open_=False)
    page.wait_for_timeout(1000)
    assert not delivered
    (page.touchscreen.tap if page.evaluate("navigator.maxTouchPoints") else page.mouse.click)(*at)  # the button is there, and takes the next press
    expect(_card(page, "session:b")).to_contain_text("You answered: Allow")
    assert [answer for _, answer in delivered] == ["y"]


def test_enter_closes_the_list_of_keys_and_answers_nothing(board, delivered):  # noqa: F811
    page, expect, conn, ids = board
    allow = _button(_card(page, "session:b"), "Allow")
    page.wait_for_timeout(800)
    allow.focus()
    for key in ("Enter", "Space"):
        _list(page, expect)
        page.wait_for_timeout(1000)
        page.keyboard.press(key)
        _list(page, expect, open_=False)
        page.wait_for_timeout(1000)
        assert not delivered, key
    page.keyboard.press("Enter")
    expect(_card(page, "session:b")).to_contain_text("You answered: Allow")
    assert [answer for _, answer in delivered] == ["y"]


def test_the_list_of_keys_opens_under_a_press_that_was_meant_for_another_card(board, delivered):  # noqa: F811
    page, expect, conn, ids = board
    body = (top_web.ASSETS / "board-answer.js").read_text()
    assert "AFTER = 800" in body
    page.route(re.compile(r"/board-answer\.js"), lambda route: route.fulfill(  # longer, so that a slow machine is not too late
        body=body.replace("AFTER = 800", "AFTER = 3000"), content_type="application/javascript"))
    _ask(conn, "a", "a-1", 50, summary="make other")
    page.reload()
    _open(page)
    first, second = (_button(_card(page, key), "Allow") for key in ("session:b", "session:a"))
    expect(second).to_be_visible()
    page.wait_for_timeout(800)
    above, old = first.bounding_box(), second.bounding_box()
    # The board goes down by as much as the two are apart.
    page.add_style_tag(content=f"#board-help dl {{ box-sizing: border-box; height: {old['y'] - above['y']}px; margin: 0 }}")
    _list(page, expect)
    now = first.bounding_box()
    assert abs(now["y"] - old["y"]) < 2 and abs(now["x"] - old["x"]) < 2
    at = old["x"] + old["width"] / 2, old["y"] + old["height"] / 2
    page.wait_for_timeout(700)
    page.mouse.click(*at)
    page.wait_for_timeout(300)
    assert not delivered


def test_a_button_beside_the_list_of_keys_answers_as_always(board, delivered):  # noqa: F811
    page, expect, conn, ids = board
    page.wait_for_timeout(800)
    _list(page, expect)
    page.wait_for_timeout(1000)
    _button(_card(page, "session:b"), "Allow").click()
    expect(_card(page, "session:b")).to_contain_text("You answered: Allow")
    _list(page, expect, open_=False)
    assert [answer for _, answer in delivered] == ["y"]


def test_a_key_that_moves_nothing_is_left_to_the_page(board):  # noqa: F811
    page, expect, conn, ids = board
    _title(page, "session:b")
    page.evaluate("""() => {
        document.querySelector('#board [data-card="session:c"] .open').focus = () => {};  // as if it could not take the focus
        addEventListener('keydown', event => { window.taken = event.defaultPrevented; });
    }""")
    assert _press(page, "ArrowRight") == "session:b"
    assert page.evaluate("taken") is False


@pytest.mark.parametrize("width,rails", [(1440, 0), (1080, 2), (900, 2), (600, 0)])
def test_the_button_that_moves_a_card_covers_neither_the_time_nor_the_state(board, width, rails):  # noqa: F811
    page, expect, conn, ids = board
    page.set_viewport_size({"width": width, "height": 800})
    expect(page.locator("#board .rail")).to_have_count(rails)
    for key in ("session:a", "session:c"):
        if width == 600:
            page.locator("#board .tabs ." + {"a": "work", "c": "review"}[key[-1]]).click()
        _title(page, key)
        page.keyboard.press("Shift")
        card = _card(page, key)
        assert card.locator(".handle").evaluate("el => getComputedStyle(el).opacity") == "1"
        handle, clock, state = (card.locator(part).bounding_box() for part in (".handle", ".line time", ".line > span"))
        assert clock["x"] + clock["width"] <= handle["x"] + .5 and state["x"] + state["width"] <= clock["x"]
        assert handle["width"] >= 24 and handle["height"] >= 24


@pytest.mark.parametrize("command,risky", [("touch a.txt", False), ("git push origin main", True)])
def test_the_list_of_keys_also_moves_the_keys_of_the_tab_screen(dispatcher_page, terminal, command, risky):  # noqa: F811
    page, expect = dispatcher_page
    terminal["screen"] = dialog(command)
    body = (top_web.ASSETS / "board-answer.js").read_text()
    assert "AFTER = 800" in body
    page.route(re.compile(r"/board-answer\.js"), lambda route: route.fulfill(  # longer, so that a slow machine is not too late
        body=body.replace("AFTER = 800", "AFTER = 3000"), content_type="application/javascript"))
    page.reload()
    _open(page, height=1600)  # all of it is in sight: nothing scrolls
    _button(_card(page, "session:tab"), "Read the screen and answer").click()
    pane = page.locator("#board-pane .request")
    yes = _button(pane, "1. Yes")
    expect(yes).to_be_visible()
    if risky:
        expect(yes).to_be_disabled()
        pane.locator("input").fill("allow")
    expect(yes).to_be_enabled()
    page.locator("#board-pane-title").focus()
    page.wait_for_timeout(1000)
    _list(page, expect)
    page.wait_for_timeout(900)  # it stands still by now, and only the list of keys holds the press back
    yes.click()
    page.wait_for_timeout(300)
    assert not terminal["keys"]
    page.wait_for_timeout(3200)
    if risky:
        expect(yes).to_be_enabled()  # the word is still there
    yes.click()
    page.wait_for_timeout(300)
    assert terminal["keys"] == [command]


@pytest.mark.parametrize("width", [390, 1440])
def test_keyboard_among_sixty_agents_after_refresh(dispatcher_page, seeded, width):  # noqa: F811
    page, expect = dispatcher_page
    conn, _ = seeded
    with conn:
        _agents(conn, 60, time.time())
    _open(page, width, 844)
    if width == 390:
        page.locator("#board .tabs .work").click()
    work = page.locator('#board [data-column="work"]')
    work.locator(".link").click()
    agents = work.locator('[data-card^="session:agent-"] .open')
    expect(agents).to_have_count(60)
    agents.nth(50).focus()
    target = agents.nth(51).evaluate("el => el.closest('[data-card]').dataset.card")
    assert _press(page, "ArrowDown") == target and _in_view(page)
    _refresh(page)
    assert _at(page) == target and _in_view(page)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.keyboard.press("Enter")
    expect(page.locator("#board-pane")).to_be_visible()
    page.keyboard.press("Escape")
    assert _at(page) == target
