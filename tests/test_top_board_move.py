"""Moving a card by hand or with its menu (board-move.js). The table is in docs/spec/agent-board.md, "끌어서 옮기기"."""
import re
import time

import pytest

from stoner import tasks, top_web
from tests.test_top_board import _pr
from tests.test_top_board_answers import _ask
from tests.test_top_board_page import _card, _open, _refresh
from tests.test_top_web import _claude_session, browser_api, dispatcher_page, seeded  # noqa: F401  (fixtures)

pytestmark = pytest.mark.parametrize("browser_api", [True], indirect=True)
WAIT = 1500  # the time to take a move back; 8 seconds on the real page


@pytest.fixture
def board(dispatcher_page, seeded):  # noqa: F811
    """A stopped agent with one task (a), one that asks (b), one with a pull request (c), new work and finished work."""
    page, expect = dispatcher_page
    conn, _ = seeded
    now, ids = time.time(), {}
    with conn:
        conn.execute("DELETE FROM task")
        for sid in "abc":
            _claude_session(conn, sid, now, sid)
            conn.execute("UPDATE agent_session SET last_prompt_at=?, turn_ended_at=? WHERE session_id=?", (now - 300, now - 200, sid))
            ids[sid] = tasks.add(conn, f"Work of {sid}", now, owner=sid)
        _claude_session(conn, "old", now - 900, "old")
        conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id='old'", (now - 600,))
        ids["new"] = tasks.add(conn, "New work", now)
        ids["over"] = tasks.add(conn, "Work that is over", now - 900, owner="old")
        ids = {name: getattr(task, "id", task) for name, task in ids.items()}
        tasks.update(conn, ids["over"], now - 500, state="done")
        _pr(conn, "c", 7, now)
        _pr(conn, "c", 8, now)
    _ask(conn, "b", "b-1", 60)
    body = (top_web.ASSETS / "board-move.js").read_text()
    assert "WAIT = 8000" in body
    page.route(re.compile(r"/board-move\.js"), lambda route: route.fulfill(
        body=body.replace("WAIT = 8000", f"WAIT = {WAIT}"), content_type="application/javascript"))
    page.reload()
    _open(page)
    expect(_card(page, "session:a")).to_be_visible()
    return page, expect, conn, ids


def _state(conn, task):
    return tasks.get(conn, task).state


def _asked(conn):
    """What reached the dispatcher from the page."""
    return [body for (body,) in conn.execute("SELECT body FROM message WHERE sender='user' ORDER BY rowid")]


def _drag(page, key, column, drop=True):
    start = _card(page, key).locator(".open").bounding_box()
    page.mouse.move(start["x"] + 20, start["y"] + 8)
    page.mouse.down()
    page.mouse.move(start["x"] + 40, start["y"] + 14, steps=3)
    to = page.locator(f"#board [data-column={column}], #board [data-key='rail:{column}']").first.bounding_box()
    page.mouse.move(to["x"] + to["width"] / 2, to["y"] + 150, steps=6)
    if drop:
        page.mouse.up()


def _menu(page, key, name):
    card = _card(page, key)
    card.hover()
    card.locator(".handle").click()
    page.locator(".board-move").get_by_role("button", name=name, exact=True).click()


def test_a_card_that_is_dropped_on_finished_can_be_taken_back(board):
    page, expect, conn, ids = board
    _drag(page, "session:a", "done")
    landed = page.locator("#board [data-column=done] [data-card='session:a']")
    expect(landed).to_contain_text("The agent is not stopped, but leaves the board.")
    expect(page.locator("#board-pane")).to_be_hidden()  # the press began on the title, but it was no click
    landed.get_by_role("button", name="Undo").click()
    expect(page.locator("#board [data-column=work] [data-card='session:a']")).to_be_visible()
    page.wait_for_timeout(WAIT + 300)
    assert _state(conn, ids["a"]) == "working"
    _drag(page, "session:a", "done")
    expect(landed).to_contain_text("The agent is not stopped, but leaves the board.")
    assert _state(conn, ids["a"]) == "working"  # not before the time is over
    expect(page.locator(f"#board [data-column=done] [data-card='task:{ids['a']}']")).to_be_visible(timeout=WAIT + 5000)
    assert _state(conn, ids["a"]) == "done"
    assert conn.execute("SELECT ended_at FROM agent_session WHERE session_id='a'").fetchone()[0] is None
    expect(page.locator("#board .moving")).to_have_count(0)


def test_the_columns_say_what_a_drop_would_do_and_why_not(board):
    page, expect, conn, ids = board
    _drag(page, "session:a", "backlog", drop=False)
    column = lambda name: page.locator(f"#board [data-column={name}]")
    expect(column("backlog")).to_have_class(re.compile("cannot"))
    expect(column("backlog").locator(".drop")).to_have_text("Work that was handed out cannot be taken back. Tell the agent to stop in the chat.")
    expect(column("mine").locator(".drop")).to_have_text("A card comes here when its agent asks.")
    expect(column("review").locator(".drop")).to_have_text("A card comes here when its agent opens a pull request.")
    expect(column("done").locator(".drop")).to_have_text("Finish the task")
    expect(page.locator("#board .lifted .says-drop")).to_contain_text("cannot be taken back")
    page.mouse.up()
    expect(page.locator("#board :is(.drop, .lifted, .can, .cannot)")).to_have_count(0)
    page.wait_for_timeout(WAIT + 300)
    assert _state(conn, ids["a"]) == "working" and _asked(conn) == []
    # Escape lets go of the card, wherever the mouse is.
    _drag(page, "session:a", "done", drop=False)
    page.keyboard.press("Escape")
    page.mouse.up()
    expect(page.locator("#board :is(.drop, .lifted, .moving)")).to_have_count(0)
    # A question is answered, not moved.
    _drag(page, "session:b", "done", drop=False)
    expect(column("done").locator(".drop")).to_have_text("It moves when you answer.")
    page.mouse.up()
    page.wait_for_timeout(WAIT + 300)
    assert _state(conn, ids["b"]) == "working"
    assert conn.execute("SELECT answered_at FROM remote_ask WHERE token='b-1'").fetchone()[0] is None


def test_a_merge_is_asked_for_and_never_done(board):
    page, expect, conn, ids = board
    _drag(page, "session:c", "done")
    form = page.locator(".board-move")
    expect(form).to_contain_text("The merge is approved separately, as always.")
    go = form.get_by_role("button", name="Ask for the merge")
    expect(go).to_be_disabled()  # two pull requests: which one?
    form.get_by_role("checkbox").first.check()
    go.click()
    card = _card(page, "session:c", "review")  # it stays until it is merged
    expect(card).to_contain_text("Asking the dispatcher for the merge.")
    assert _asked(conn) == []
    expect(card).to_contain_text("The dispatcher was asked for the merge.", timeout=WAIT + 5000)
    body, = _asked(conn)
    assert len(re.findall(r"/pull/\d+", body)) == 1 and "This message does not approve the merge." in body
    assert _state(conn, ids["c"]) == "working"
    assert conn.execute("SELECT COUNT(*) FROM remote_ask WHERE session_id='c'").fetchone()[0] == 0


def test_new_work_is_handed_out_by_the_dispatcher(board):
    page, expect, conn, ids = board
    key = f"task:{ids['new']}"
    _drag(page, key, "work")
    form = page.locator(".board-move")
    form.locator("textarea").fill("Start with the tests.")
    form.get_by_role("button", name="Ask for an agent").click()
    card = _card(page, key, "backlog")
    card.get_by_role("button", name="Undo").click()
    page.wait_for_timeout(WAIT + 300)
    assert _asked(conn) == []  # taken back: the dispatcher never hears of it
    _menu(page, key, "Working")
    form.get_by_role("button", name="Ask for an agent").click()
    expect(card).to_contain_text("The dispatcher was asked for an agent.", timeout=WAIT + 5000)
    body, = _asked(conn)
    # The title is the word of an agent, and this message is the word of the user.
    assert f"task #{ids['new']} " in body and "New work" not in body and "Start with" not in body and "does not approve a push, a pull request or a merge" in body
    assert tasks.get(conn, ids["new"]).owner is None
    page.reload()  # the same wish is not made again because the page forgot it
    expect(card).to_contain_text("The dispatcher was asked for an agent.")
    page.wait_for_timeout(WAIT + 300)
    assert len(_asked(conn)) == 1
    card.get_by_role("button", name="Close").click()
    expect(card.locator(".moving")).to_have_count(0)


def test_finished_work_goes_back_to_the_backlog(board):
    page, expect, conn, ids = board
    key = f"task:{ids['over']}"
    _drag(page, key, "backlog")
    expect(_card(page, key, "backlog")).to_contain_text("Going back to the backlog without an agent.")
    page.wait_for_timeout(WAIT + 500)
    expect(_card(page, key, "backlog").locator(".moving")).to_have_count(0)
    task = tasks.get(conn, ids["over"])
    assert (task.state, task.owner) == ("working", None)
    assert conn.execute("SELECT COUNT(*) FROM assignment WHERE task_id=? AND ended_at IS NULL", (ids["over"],)).fetchone()[0] == 0


def test_a_question_that_comes_meanwhile_goes_first(board):
    page, expect, conn, ids = board
    _drag(page, "session:a", "done")
    expect(page.locator("#board [data-column=done] [data-card='session:a']")).to_be_visible()
    _ask(conn, "a", "a-1", 1)
    _refresh(page)
    card = _card(page, "session:a", "mine")
    expect(card.locator(".answer")).to_be_visible()
    expect(card.locator(".moving")).to_contain_text("The card changed meanwhile, so it was not moved.")
    page.wait_for_timeout(WAIT + 300)
    assert _state(conn, ids["a"]) == "working"
    expect(page.locator("#board-log")).to_contain_text("Work of a: the card changed meanwhile, so it was not moved")


def test_work_that_changed_meanwhile_is_not_finished(board):
    page, expect, conn, ids = board
    _drag(page, "session:a", "done")
    expect(page.locator("#board .moving")).to_have_count(1)
    page.wait_for_timeout(300)
    with conn:
        tasks.update(conn, ids["a"], time.time(), next_step="Something else first")
    line = _card(page, "session:a", "work").locator(".moving")
    expect(line).to_contain_text("The task changed meanwhile, so it was not moved.", timeout=WAIT + 5000)
    assert _state(conn, ids["a"]) == "working"
    line.get_by_role("button", name="Try again").click()
    expect(page.locator(f"#board [data-column=done] [data-card='task:{ids['a']}']")).to_be_visible()
    assert _state(conn, ids["a"]) == "done"


def test_a_page_that_closes_sends_what_its_card_announced(board):
    page, expect, conn, ids = board
    _drag(page, "session:a", "done")
    expect(page.locator("#board .moving")).to_have_count(1)
    page.wait_for_timeout(300)
    page.goto("about:blank")
    until = time.time() + 5
    while _state(conn, ids["a"]) != "done" and time.time() < until:
        time.sleep(.05)
    assert _state(conn, ids["a"]) == "done"


def test_a_lost_receipt_does_not_ask_the_dispatcher_twice(board):
    page, expect, conn, ids = board
    lost = []

    def lose(route):
        if route.request.method == "POST" and not lost:
            lost.append(route.fetch())  # it arrived, and nobody hears of it
            return route.abort()
        return route.fallback()

    page.route(re.compile(r"/api/dispatcher$"), lose)
    key = f"task:{ids['new']}"
    _menu(page, key, "Working")
    page.locator(".board-move").get_by_role("button", name="Ask for an agent").click()
    card = _card(page, key, "backlog")
    expect(card).to_contain_text("It is unknown whether this arrived.", timeout=WAIT + 5000)
    card.get_by_role("button", name="Try again").click()
    expect(card).to_contain_text("The dispatcher was asked for an agent.")
    assert len(lost) == 1 and len(_asked(conn)) == 1


def test_an_agent_with_several_tasks_keeps_the_rest(board):
    page, expect, conn, ids = board
    with conn:
        other = tasks.add(conn, "Second work of a", time.time(), owner="a")
        other = getattr(other, "id", other)
    _refresh(page)
    expect(_card(page, "session:a")).to_contain_text("1 other task")
    _drag(page, "session:a", "done")
    form = page.locator(".board-move")
    form.get_by_role("checkbox", name=re.compile("Second work of a")).check()
    form.get_by_role("button", name="Finish the task").click()
    expect(_card(page, "session:a", "work")).to_contain_text("Finishing the task.")
    expect(page.locator(f"#board [data-column=done] [data-card='task:{other}']")).to_be_visible(timeout=WAIT + 5000)
    assert (_state(conn, ids["a"]), _state(conn, other)) == ("working", "done")
    expect(_card(page, "session:a", "work")).to_be_visible()


def test_the_keyboard_moves_a_card_and_takes_it_back(board):
    page, expect, conn, ids = board
    _card(page, "session:a").locator(".open").focus()
    page.keyboard.press("m")
    menu = page.locator(".board-move")
    expect(menu).to_contain_text("Move Work of a")
    closed = menu.get_by_role("button", name="Backlog")
    expect(closed).to_have_attribute("aria-disabled", "true")
    expect(closed).to_have_accessible_description("Work that was handed out cannot be taken back. Tell the agent to stop in the chat.")
    closed.focus()
    page.keyboard.press("Enter")  # it can be read, and does nothing
    expect(menu).to_be_visible()
    menu.get_by_role("button", name="Finished").focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("button", name="Undo")).to_be_focused()
    page.keyboard.press("Enter")
    expect(_card(page, "session:a", "work").locator(".open")).to_be_focused()
    page.wait_for_timeout(WAIT + 300)
    assert _state(conn, ids["a"]) == "working"


def test_on_a_phone_the_menu_moves_and_the_card_stays_to_take_it_back(board):
    page, expect, conn, ids = board
    _open(page, 390, 844)
    page.locator("[data-key='tab:work']").click()
    _menu(page, "session:a", "Finished")
    card = _card(page, "session:a", "work")
    expect(card).to_contain_text("Finishing the task.")
    undo = card.get_by_role("button", name="Undo").bounding_box()
    assert undo["x"] >= 0 and undo["x"] + undo["width"] <= 390
    expect(card.locator(".moving")).to_have_count(0, timeout=WAIT + 5000)
    assert _state(conn, ids["a"]) == "done"


def test_a_question_that_the_page_has_not_heard_of_goes_first_too(board):
    page, expect, conn, ids = board
    page.route(re.compile(r"/api/board"), lambda route: route.fulfill(status=304) if "if-none-match" in route.request.headers else route.fallback())
    _drag(page, "session:a", "done")
    expect(page.locator("#board [data-column=done] [data-card='session:a']")).to_be_visible()
    _ask(conn, "a", "a-1", 1)  # the page polls, and hears nothing new
    expect(page.locator("#board [data-card='session:a'] .moving")).to_contain_text("The card changed meanwhile, so it was not moved.", timeout=WAIT + 5000)
    assert _state(conn, ids["a"]) == "working"


def test_the_menu_finishes_only_the_work_that_it_showed(board):
    """The agent ends its task while the menu is open, and goes on with the next one."""
    page, expect, conn, ids = board
    with conn:
        other = tasks.add(conn, "Second work of a", time.time(), owner="a")
        other = getattr(other, "id", other)
    _refresh(page)
    card = _card(page, "session:a")
    expect(card).to_contain_text("1 other task")
    card.hover()
    card.locator(".handle").click()
    menu = page.locator(".board-move")
    expect(menu).to_contain_text("Move Second work of a")
    with conn:
        tasks.update(conn, other, time.time(), state="done")
    _refresh(page)
    expect(card).to_contain_text("Work of a")
    expect(card).not_to_contain_text("Second work of a")
    menu.get_by_role("button", name="Finished").click()
    expect(menu).to_contain_text("This card changed while you were looking at it. Nothing was done.")
    menu.get_by_role("button", name="Close").click()
    page.wait_for_timeout(WAIT + 300)
    assert _state(conn, ids["a"]) == "working"
    expect(page.locator("#board .moving")).to_have_count(0)


def test_nobody_is_asked_for_work_that_was_handed_out_while_the_form_was_open(board):
    page, expect, conn, ids = board
    _menu(page, f"task:{ids['new']}", "Working")
    form = page.locator(".board-move")
    form.locator("textarea").fill("Start with the tests.")
    with conn:
        tasks.update(conn, ids["new"], time.time(), owner="a")
    _refresh(page)
    expect(_card(page, f"task:{ids['new']}")).to_have_count(0)
    form.get_by_role("button", name="Ask for an agent").click()
    expect(form).to_contain_text("Nothing was done.")
    page.wait_for_timeout(WAIT + 300)
    assert _asked(conn) == []


def test_a_request_that_was_lost_with_the_page_goes_out_when_it_is_back(board):
    page, expect, conn, ids = board
    lost = []

    def lose(route):
        if route.request.method == "POST" and not lost:
            lost.append(route.request.headers["x-stoner-request"])
            return route.abort()
        return route.fallback()

    page.route(re.compile(r"/api/dispatcher$"), lose)
    key = f"task:{ids['new']}"
    _menu(page, key, "Working")
    with page.expect_response(re.compile(r"/api/dispatcher$")):
        page.locator(".board-move").get_by_role("button", name="Ask for an agent").click()
    page.wait_for_timeout(200)
    page.reload()
    card = _card(page, key, "backlog")
    expect(card).to_contain_text("The dispatcher was asked for an agent.", timeout=8000)
    assert len(lost) == 1 and len(_asked(conn)) == 1  # and what the card says is true


def test_the_card_says_why_it_was_not_moved(board):
    page, expect, conn, ids = board
    refuse = {"status": 409, "json": {"error": "targetChanged"}}
    page.route(re.compile(r"/api/dispatcher$"), lambda route: route.fulfill(**refuse) if route.request.method == "POST" else route.fallback())
    key = f"task:{ids['new']}"
    _menu(page, key, "Working")
    page.locator(".board-move").get_by_role("button", name="Ask for an agent").click()
    line = _card(page, key, "backlog").locator(".moving")
    expect(line).to_contain_text("There is no dispatcher to ask.", timeout=WAIT + 5000)
    page.route(re.compile(r"/api/tasks/\d+/state$"), lambda route: route.fulfill(status=403, json={"error": "protected"}))
    _drag(page, "session:a", "done")
    back = _card(page, "session:a", "work").locator(".moving")  # it is in its column again
    expect(back).to_contain_text("It could not be moved. This item is protected from web edits.", timeout=WAIT + 5000)
    assert _state(conn, ids["a"]) == "working"


def test_without_a_dispatcher_the_card_says_so(board):
    page, expect, conn, ids = board
    page.route(re.compile(r"/api/dispatcher$"), lambda route: route.fulfill(json={"target": None}))
    key = f"task:{ids['new']}"
    _menu(page, key, "Working")
    page.locator(".board-move").get_by_role("button", name="Ask for an agent").click()
    expect(_card(page, key, "backlog").locator(".moving")).to_contain_text("There is no dispatcher to ask.", timeout=WAIT + 5000)
    assert _asked(conn) == []


def test_a_card_that_is_dragged_back_is_taken_back(board):
    page, expect, conn, ids = board
    _drag(page, "session:a", "done")
    expect(page.locator("#board [data-column=done] [data-card='session:a']")).to_be_visible()
    _drag(page, "session:a", "work", drop=False)
    expect(page.locator("#board [data-column=work] .drop")).to_have_text("Undo")
    page.mouse.up()
    expect(_card(page, "session:a", "work")).to_be_visible()
    page.wait_for_timeout(WAIT + 300)
    assert _state(conn, ids["a"]) == "working"


def test_the_columns_go_on_explaining_when_an_earlier_move_is_sent(board):
    page, expect, conn, ids = board
    _menu(page, f"task:{ids['over']}", "Backlog")
    _drag(page, "session:a", "done", drop=False)
    page.wait_for_timeout(WAIT + 800)
    assert _state(conn, ids["over"]) == "working"
    expect(page.locator("#board [data-column=done] .drop")).to_have_text("Finish the task")
    page.mouse.up()
    expect(page.locator("#board [data-column=done] [data-card='session:a']")).to_be_visible()


def test_when_one_of_two_tasks_changed_the_other_can_be_tried_again(board):
    page, expect, conn, ids = board
    with conn:
        other = tasks.add(conn, "Second work of a", time.time(), owner="a")
        other = getattr(other, "id", other)
    _refresh(page)
    expect(_card(page, "session:a")).to_contain_text("1 other task")
    _drag(page, "session:a", "done")
    form = page.locator(".board-move")
    for box in form.get_by_role("checkbox").all():
        box.check()
    form.get_by_role("button", name="Finish the task").click()
    page.wait_for_timeout(300)
    with conn:
        tasks.update(conn, other, time.time(), next_step="Something else first")
    line = page.locator("#board [data-card='session:a'] .moving")
    expect(line).to_contain_text("The task changed meanwhile", timeout=WAIT + 5000)
    line.get_by_role("button", name="Try again").click()
    expect(page.locator("#board .moving")).to_have_count(0, timeout=WAIT + 5000)
    assert (_state(conn, ids["a"]), _state(conn, other)) == ("done", "done")
