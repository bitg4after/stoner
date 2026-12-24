"""Arrow keys on the board (board-keys.js). The rules are in docs/spec/agent-board.md, "폭, 많은 카드, 휴대폰, 키보드"."""
import time

import pytest

from stoner import tasks
from tests.test_top_board_answers import _ask, _button, delivered  # noqa: F401  (fixture)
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


HINT = "↑↓←→ between cards · Enter opens · M moves · / finds · ? shows this"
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


def test_a_question_mark_names_the_keys_again(board):  # noqa: F811
    page, expect, conn, ids = board
    page.evaluate("localStorage.setItem('stoner-top-board-keys', '1')")
    page.reload()
    _open(page)
    expect(_card(page, "session:a")).to_be_visible()
    hint = page.locator("#board-keys")
    for text in (HINT, "", HINT):
        page.keyboard.press("?")
        expect(hint).to_have_text(text)
    page.keyboard.press("?")
    for width, rails in ((1440, 0), (900, 2), (760, 2)):  # it takes only the room that is free
        page.set_viewport_size({"width": width, "height": 800})
        expect(page.locator("#board .rail")).to_have_count(rails)
        was = page.evaluate(PLACES)
        page.keyboard.press("?")
        expect(hint).to_have_text(HINT)
        assert page.evaluate(PLACES) == was, width
        page.keyboard.press("?")
    page.locator("#find-words").focus()
    page.keyboard.press("?")
    expect(hint).to_have_text("")
    assert page.locator("#find-words").input_value() == "?"
    page.locator("#find-words").fill("")
    _title(page, "session:a")
    page.keyboard.press("?")
    expect(hint).to_have_text(HINT)
    page.locator('#task-layout [data-layout="tasks"]').click()
    expect(hint).to_be_hidden()
    page.keyboard.press("?")
    expect(hint).to_have_text("")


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
