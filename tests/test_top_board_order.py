"""The order of the backlog (board-move.js, top_board.order): what the user put first is at the top."""
import json
import time

import pytest

from stoner import store, tasks
from tests.test_top_board import _board
from tests.test_top_board_move import board  # noqa: F401  (fixture)
from tests.test_top_board_page import _card, _refresh
from tests.test_top_web import _claude_session, _post, browser_api, dispatcher_page, seeded  # noqa: F401  (fixtures)

pytestmark = pytest.mark.parametrize("browser_api", [True], indirect=True)


@pytest.fixture
def backlog(board):  # noqa: F811
    """Four tasks that nobody has, the newest first: D, C, B, A."""
    page, expect, conn, ids = board
    now = time.time()
    with conn:
        conn.execute("DELETE FROM task WHERE id=?", (ids["new"],))
        ids = {name: getattr(tasks.add(conn, f"Task {name}", now + n), "id", None) for n, name in enumerate("ABCD")}
        ids = {name: key or conn.execute("SELECT id FROM task WHERE title=?", (f"Task {name}",)).fetchone()[0] for name, key in ids.items()}
    _refresh(page)
    expect(_card(page, f"task:{ids['A']}", "backlog")).to_be_visible()
    return page, expect, conn, ids


def _names(page):
    return "".join(text.strip()[-1] for text in page.locator("#board [data-column=backlog] ul").first.locator("h3").all_inner_texts())


def _saved(conn, ids):
    names = {f"task:{key}": name for name, key in ids.items()}
    return "".join(names.get(key, "") for key in json.loads(store.get_setting(conn, tasks.BACKLOG_ORDER, "[]")))


def _until(page, expect, conn, ids, order):
    deadline = time.time() + 6
    while (_names(page), _saved(conn, ids)) != (order, order) and time.time() < deadline:
        page.wait_for_timeout(50)
    assert (_names(page), _saved(conn, ids)) == (order, order)


def _pick(page, key, other, below=False, drop=True):
    start, to = _card(page, key).locator(".open").bounding_box(), _card(page, other).bounding_box()
    page.mouse.move(start["x"] + 20, start["y"] + 8)
    page.mouse.down()
    page.mouse.move(start["x"] + 40, start["y"] + 14, steps=3)
    page.mouse.move(to["x"] + 60, to["y"] + (to["height"] - 3 if below else 3), steps=6)
    if drop:
        page.mouse.up()


def test_a_card_is_dragged_to_its_place_and_back(backlog):
    page, expect, conn, ids = backlog
    assert _names(page) == "DCBA"
    _pick(page, f"task:{ids['A']}", f"task:{ids['C']}", drop=False)
    expect(page.locator("#board .before")).to_have_attribute("data-card", f"task:{ids['C']}")
    expect(page.locator("#board .lifted .says-drop")).to_have_text("Make it number 2")
    page.mouse.up()
    line = _card(page, f"task:{ids['A']}").locator(".moving")
    expect(line).to_contain_text("Now number 2 of 4.")
    expect(page.locator("#board :is(.before, .after, .lifted)")).to_have_count(0)
    expect(page.locator("#board-pane")).to_be_hidden()
    _until(page, expect, conn, ids, "DACB")
    page.reload()
    expect(_card(page, f"task:{ids['A']}")).to_be_visible()
    assert _names(page) == "DACB"
    _pick(page, f"task:{ids['D']}", f"task:{ids['B']}", below=True)
    _until(page, expect, conn, ids, "ACBD")
    _card(page, f"task:{ids['D']}").get_by_role("button", name="Undo").click()
    _until(page, expect, conn, ids, "DACB")
    expect(page.locator("#board .moving")).to_have_count(0)
    # Nothing but the order changed.
    assert {tasks.get(conn, key).state for key in ids.values()} == {"working"} and not conn.execute("SELECT 1 FROM message WHERE sender='user'").fetchone()


def test_the_keyboard_and_the_menu_put_a_card_in_order(backlog):
    page, expect, conn, ids = backlog
    card = _card(page, f"task:{ids['A']}")
    card.locator(".open").focus()
    page.keyboard.press("Alt+Shift+ArrowUp")  # it belongs to the browser or to the keyboard layout
    for _ in range(5):  # faster than the server answers, and further than it goes
        page.keyboard.press("Alt+ArrowUp")
    _until(page, expect, conn, ids, "ADCB")
    expect(card.locator(".open")).to_be_focused()
    card.get_by_role("button", name="Undo").click()  # all of the steps at once
    _until(page, expect, conn, ids, "DCBA")
    page.keyboard.press("m")
    menu = page.locator(".board-move")
    expect(menu).to_contain_text("It is number 4 of 4 in its group.")
    expect(menu.locator(".note")).to_have_text("The task list and the reports of the dispatcher follow this order. Nothing is handed out by itself.")
    menu.get_by_role("button", name="Down", exact=True).click(force=True)  # it is the last one
    expect(menu).to_be_visible()
    menu.get_by_role("button", name="Up", exact=True).click()
    expect(menu).to_have_count(0)
    _until(page, expect, conn, ids, "DCAB")


def test_new_work_comes_first_and_the_order_of_the_rest_stays(backlog):
    page, expect, conn, ids = backlog
    _pick(page, f"task:{ids['A']}", f"task:{ids['D']}")
    _until(page, expect, conn, ids, "ADCB")
    with conn:
        tasks.add(conn, "Task E", time.time())
        tasks.update(conn, ids["D"], time.time(), state="done")
    _refresh(page)
    expect(page.locator("#board [data-column=backlog] h3")).to_have_text(["Task E", "Task A", "Task C", "Task B"])


def test_a_card_that_is_put_out_of_sight_is_shown(backlog):
    page, expect, conn, ids = backlog
    with conn:
        for n in range(8):
            tasks.add(conn, f"More {n}", time.time() + 10 + n)
    _refresh(page)
    top = page.locator("#board [data-column=backlog] .card").first
    expect(top).to_contain_text("More 7")
    top.hover()
    top.locator(".handle").click()
    page.locator(".board-move").get_by_role("button", name="To the bottom").click()
    last = page.locator("#board [data-column=backlog] .card").last
    expect(last).to_contain_text("More 7")
    expect(last).to_contain_text("Now number 12 of 12.")
    expect(last).to_be_in_viewport()


def test_a_refused_order_says_so_and_goes_back(backlog):
    page, expect, conn, ids = backlog
    page.route("**/api/board/order", lambda route: route.fulfill(status=503, json={"error": "writeBusy"}))
    _pick(page, f"task:{ids['A']}", f"task:{ids['D']}")
    line = _card(page, f"task:{ids['A']}").locator(".moving")
    expect(line).to_contain_text("The order could not be changed.")
    assert _names(page) == "DCBA"
    line.get_by_role("button", name="Close").click()
    expect(page.locator("#board .moving")).to_have_count(0)


def test_only_a_connected_browser_puts_the_backlog_in_order(browser_api, seeded):  # noqa: F811
    conn, _ = seeded
    post = lambda order, key=browser_api.server.operator: _post(browser_api, "/api/board/order", {"order": order}, operator=key)[0]
    assert post(["task:1"], key=None) == 403
    for wrong in ([], ["task:0"], ["task:1", "task:1"], ["session:a"], [1], "task:1", ["goal:a b"], [f"task:{n}" for n in range(1, 2002)], [["task:1"]]):
        assert post(wrong) == 400, wrong
    assert post(["task:2", "goal:ship"]) == 200 and post(["task:3", "task:2"]) == 200
    assert tasks.backlog_order(conn) == ["task:3", "task:2", "goal:ship"]
    with conn:
        store.set_setting(conn, tasks.BACKLOG_ORDER, "{broken")
    assert tasks.backlog_order(conn) == [] and _board(browser_api)


def test_work_that_is_done_does_not_push_open_work_out_of_the_order(browser_api, seeded, monkeypatch):  # noqa: F811
    from stoner import top_web_write
    conn, now = seeded[0], time.time()
    with conn:
        ids = [tasks.add(conn, f"Task {n}", now + n) for n in range(4)]
    post = lambda order: _post(browser_api, "/api/board/order", {"order": [f"task:{key}" for key in order]}, operator=browser_api.server.operator)[0]
    monkeypatch.setattr(top_web_write, "ORDER_MAX", 3)
    assert post(ids[:3]) == 200
    with conn:
        conn.execute("UPDATE task SET state='done' WHERE id=?", (ids[1],))
    assert post([ids[3]]) == 200
    assert tasks.backlog_order(conn) == [f"task:{key}" for key in (ids[3], ids[0], ids[2])]


def test_the_task_list_and_the_summary_say_the_order_of_the_board(browser_api, seeded, monkeypatch):  # noqa: F811
    from stoner import periodic_check
    conn, _ = seeded
    now = time.time()
    with conn:
        conn.execute("DELETE FROM task")
        store.set_setting(conn, "lang", "en")
        _claude_session(conn, "gone", now - 900, "gone")
        conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id='gone'", (now - 600,))
        _claude_session(conn, "busy", now, "busy")
        ids = {}
        for n, (name, owner, state) in enumerate((("a", None, "working"), ("b", None, "working"), ("left", "gone", "working"), ("taken", "busy", "working"),
                                                  ("mine", None, "waiting-user"), ("new", None, "working"))):
            task = tasks.add(conn, name, now - 100 + n, owner=owner, state=state)
            ids[name] = getattr(task, "id", task)
    said = lambda: [line for line in tasks.render(conn, time.time()).splitlines() if "Hand out" in line]
    assert said() == [] and json.loads(tasks.as_json(conn, now))["backlog_order"] == []
    with conn:
        store.set_setting(conn, tasks.BACKLOG_ORDER, json.dumps([f"task:{ids[name]}" for name in ("left", "a", "taken", "b")]))
    order = [ids[name] for name in ("new", "a", "b", "left")]
    line = "Hand out in this order (set on the board): " + " → ".join(f"#{key}" for key in order)
    assert said() == [line] and json.loads(tasks.as_json(conn, now))["backlog_order"] == order
    assert line in periodic_check._progress(store.db_path(), now)
    backlog = [card["task"] for card in _board(browser_api)[0]["cards"] if card["column"] == "backlog" and card.get("task")]
    assert sorted(backlog) == sorted(order)
    assert [key for key in backlog if key != ids["left"]] == order[:3]  # the page puts what an agent left under its own heading
    with conn:
        for n in range(12):
            tasks.add(conn, f"more {n}", now + n)
    assert said()[0].count("→") == 9 and said()[0].endswith(" · 6 more")
