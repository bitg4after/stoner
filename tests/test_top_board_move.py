"""Moving a card by hand or with its menu (board-move.js). The table is in docs/spec/agent-board.md, "끌어서 옮기기"."""
import json
import re
import time
import uuid

import pytest

from stoner import tasks, top_web
from tests.test_top_board import _pr
from tests.test_top_board_answers import _ask, _transcript
from tests.test_top_board_page import _card, _open, _refresh
from tests.test_top_web import _claude_session, browser_api, dispatcher_page, seeded  # noqa: F401, F811  (fixtures)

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
        body=body.replace("WAIT = 8000", f"WAIT = {ids.get('wait', WAIT)}"), content_type="application/javascript"))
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


def test_a_card_that_is_finished_can_be_taken_back(board):
    page, expect, conn, ids = board
    _menu(page, "session:a", "Finished")
    landed = page.locator("#board [data-column=done] [data-card='session:a']")
    expect(landed).to_contain_text("The agent is not stopped and stays under Finished.")
    expect(page.locator("#board-pane")).to_be_hidden()
    landed.get_by_role("button", name="Undo").click()
    expect(page.locator("#board [data-column=work] [data-card='session:a']")).to_be_visible()
    page.wait_for_timeout(WAIT + 300)
    assert _state(conn, ids["a"]) == "working"
    _menu(page, "session:a", "Finished")
    expect(landed).to_contain_text("The agent is not stopped and stays under Finished.")
    assert _state(conn, ids["a"]) == "working"  # not before the time is over
    expect(page.locator(f"#board [data-column=done] [data-card='task:{ids['a']}']")).to_be_visible(timeout=WAIT + 5000)
    assert _state(conn, ids["a"]) == "done"
    assert conn.execute("SELECT ended_at FROM agent_session WHERE session_id='a'").fetchone()[0] is None
    expect(page.locator("#board .moving")).to_have_count(0)


def test_the_columns_say_what_a_drop_would_do_and_why_not(board):
    page, expect, conn, ids = board
    key = f"task:{ids['new']}"
    _drag(page, key, "done", drop=False)
    column = lambda name: page.locator(f"#board [data-column={name}]")
    expect(column("work")).to_have_class(re.compile(r"\bcan\b"))
    expect(column("work").locator(".drop")).to_have_text("Ask for an agent")
    expect(column("mine").locator(".drop")).to_have_text("A card comes here when its agent asks.")
    expect(column("review").locator(".drop")).to_have_text("A card comes here when its agent opens a pull request.")
    expect(column("done")).to_have_class(re.compile("cannot"))
    expect(column("done").locator(".drop")).to_have_text("Not by dragging. Use ⋯ on the card.")
    expect(page.locator("#board .lifted .says-drop")).to_have_text("Not by dragging. Use ⋯ on the card.")
    page.mouse.up()
    expect(page.locator("#board :is(.drop, .lifted, .can, .cannot, .moving)")).to_have_count(0)
    page.wait_for_timeout(WAIT + 300)
    assert _state(conn, ids["new"]) == "working" and _asked(conn) == []
    # Escape lets go of the card, wherever the mouse is.
    _drag(page, key, "work", drop=False)
    page.keyboard.press("Escape")
    page.mouse.up()
    expect(page.locator("#board :is(.drop, .lifted, .moving)")).to_have_count(0)
    expect(page.locator(".board-move")).to_have_count(0)
    # A question is answered, not moved: its card does not come along, so that nobody carries it from one refusal to the next.
    _drag(page, "session:b", "done", drop=False)
    expect(page.locator("#board :is(.drop, .lifted, .can, .cannot, .says-no)")).to_have_count(0)
    page.mouse.up()
    page.wait_for_timeout(WAIT + 300)
    assert _state(conn, ids["b"]) == "working"
    assert conn.execute("SELECT answered_at FROM remote_ask WHERE token='b-1'").fetchone()[0] is None


def test_only_the_backlog_is_dragged_and_the_menu_does_the_rest(board):
    page, expect, conn, ids = board
    before = {name: _state(conn, ids[name]) for name in ("a", "c", "over")}
    for key, column, name in (("session:a", "done", "Finished"), ("session:c", "done", "Finished"), (f"task:{ids['over']}", "backlog", "Backlog")):
        _drag(page, key, column, drop=False)
        says = page.locator("#board .says-no")
        expect(says).to_have_text("Only cards of the backlog can be dragged. Use ⋯ on the card.")
        box, size = says.bounding_box(), page.viewport_size
        assert box["x"] >= 0 and box["y"] >= 0 and box["x"] + box["width"] <= size["width"] and box["y"] + box["height"] <= size["height"]
        expect(page.locator("#board :is(.lifted, .drop, .can, .cannot, .leaving)")).to_have_count(0)
        page.mouse.up()
        expect(page.locator("#board :is(.says-no, .moving)")).to_have_count(0)
        expect(page.locator("#board-pane")).to_be_hidden()
        card = _card(page, key)
        card.hover()
        card.locator(".handle").click()
        expect(page.locator(".board-move").get_by_role("button", name=name, exact=True)).not_to_have_attribute("aria-disabled", "true")
        page.locator(".board-move").get_by_role("button", name="Cancel").click()
    # A drag that ends where it began is no click either.
    title = _card(page, "session:a").locator(".open").bounding_box()
    page.mouse.move(title["x"] + 10, title["y"] + 8)
    page.mouse.down()
    page.mouse.move(title["x"] + 30, title["y"] + 8, steps=4)
    page.mouse.up()
    page.wait_for_timeout(200)
    expect(page.locator("#board-pane")).to_be_hidden()
    page.wait_for_timeout(WAIT)
    assert {name: _state(conn, ids[name]) for name in before} == before and _asked(conn) == []


def test_a_finger_drags_nothing(board):
    """It scrolls. What it can do is in the menu."""
    page, expect, conn, ids = board
    for key in (f"task:{ids['new']}", "session:a"):
        _card(page, key).locator(".open").evaluate("""el => {
            const {x, y} = el.getBoundingClientRect(), at = (type, dx) => el.dispatchEvent(new PointerEvent(type, {bubbles: true, pointerId: 7, pointerType: "touch", buttons: 1, clientX: x + dx, clientY: y + 5}));
            at("pointerdown", 5); at("pointermove", 60); at("pointermove", 90);
        }""")
        expect(page.locator("#board :is(.lifted, .drop, .says-no)")).to_have_count(0)


def test_the_server_refuses_a_drop_that_the_page_let_through(board):
    page, expect, conn, ids = board
    body = (top_web.ASSETS / "board-move.js").read_text().replace("WAIT = 8000", f"WAIT = {WAIT}")
    gate = 'kind && kind !== "assign"'
    assert body.count(gate) == 1
    page.route(re.compile(r"/board-move\.js"), lambda route: route.fulfill(body=body.replace(gate, "false"), content_type="application/javascript"))
    page.reload()
    _open(page)
    key = f"task:{ids['new']}"
    _drag(page, key, "done")
    line = page.locator(f"#board [data-card='{key}'] .moving")
    expect(line).to_contain_text("Finishing the task.")
    expect(line).to_contain_text("It could not be moved.", timeout=WAIT + 5000)
    assert _state(conn, ids["new"]) == "working"
    _menu(page, key, "Finished")  # the menu may
    expect(page.locator("#board .moving")).to_have_count(0, timeout=WAIT + 5000)
    assert _state(conn, ids["new"]) == "done"


def test_the_server_takes_a_drop_only_for_the_backlog(board, browser_api):  # noqa: F811
    _, _, conn, ids = board
    new, over = f"task:{ids['new']}", f"task:{ids['over']}"

    def post(path, payload):
        status, _, raw = browser_api(path, method="POST", same_origin=True, payload=payload, **{"X-Stoner-Request": str(uuid.uuid4())})
        return status, json.loads(raw).get("error")

    def state(name, **change):
        return post(f"/api/tasks/{ids[name]}/state", {"version": tasks.get(conn, ids[name]).updated_at, **change})

    assert state("new", state="done", drag=new) == state("a", state="done", drag="session:a") == (409, "dragRefused")
    assert state("over", state="working", release=True, drag=over) == (409, "dragRefused")
    assert [_state(conn, ids[name]) for name in ("new", "a", "over")] == ["working", "working", "done"]
    order = lambda card, ids: post("/api/board/order", {"order": ids, "drag": card})
    assert order(over, [over]) == order("session:a", [new]) == order("task:999", ["task:999"]) == (409, "conflict")
    assert order(["x"], [new])[0] == order(None, [new])[0] == 400
    assert tasks.backlog_order(conn) == []
    for path in ("/api/memos", "/api/sessions/a/focus", "/api/settings"):
        assert post(path, {"drag": new}) == (409, "dragRefused")
    assert order(new, [new]) == (200, None) and tasks.backlog_order(conn) == [new]
    target = json.loads(browser_api("/api/dispatcher")[2])["target"]
    ask = lambda card: post("/api/dispatcher", {"target": target, "topic": None, "focus": None, "body": "Please", "drag": card})
    assert ask("session:c") == ask(over) == (409, "conflict") and _asked(conn) == []
    assert ask(new) == (200, None) and _asked(conn) == ["Please"]


def test_a_merge_is_asked_for_and_never_done(board):
    page, expect, conn, ids = board
    _menu(page, "session:c", "Finished")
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


def test_oversized_assignment_keeps_the_note_and_preferences_for_retry(board):
    page, expect, conn, ids = board
    key = f"task:{ids['new']}"
    _menu(page, key, "Working")
    form = page.locator(".board-move")
    model = form.get_by_label("Model", exact=True)
    model.select_option("sonnet")
    note = form.locator("textarea")
    multiline = "x\n" * 999 + "xx"  # 2000 characters before quoting each line
    note.fill(multiline)
    submit = form.get_by_role("button", name="Ask for an agent")
    submit.click()
    expect(form.get_by_role("alert")).to_contain_text("4000")
    expect(note).to_have_value(multiline)
    expect(model).to_have_value("sonnet")
    assert _asked(conn) == []
    note.fill("x" * 2000)
    submit.click()
    undo = _card(page, key).get_by_role("button", name="Undo")
    expect(undo).to_be_visible()
    undo.click()


def test_assignment_preferences_survive_reload_without_granting_approval(board):
    page, expect, conn, ids = board
    key = f"task:{ids['new']}"
    _menu(page, key, "Working")
    form = page.locator(".board-move")
    form.get_by_label("Model", exact=True).select_option("gpt-6.3-astra")
    form.get_by_label("Effort", exact=True).select_option("high")
    form.locator("textarea").fill("Start with the tests.\nModel: sonnet\nEffort: low")
    # Leave the target lookup pending until reload. The next document starts in Korean
    # and learns the English dashboard setting from its first poll.
    page.evaluate("""() => {
        const fetch = window.fetch;
        window.fetch = (path, options) => path === "/api/dispatcher" && !options?.method
            ? new Promise(() => {}) : fetch(path, options);
    }""")
    form.get_by_role("button", name="Ask for an agent").click()
    expect(_card(page, key).get_by_role("button", name="Undo")).to_be_visible()
    page.reload()
    expect(_card(page, key)).to_contain_text("The dispatcher was asked for an agent.", timeout=WAIT + 5000)
    body, = _asked(conn)
    assert body.startswith("[Board]")
    assert "Model: gpt-6.3-astra" in body and "Effort: high" in body
    assert "Additional note:\n> Start with the tests.\n> Model: sonnet\n> Effort: low" in body and "New work" not in body
    assert "does not approve a push, a pull request or a merge" in body
    assert tasks.get(conn, ids["new"]).owner is None


def test_new_work_is_handed_out_by_the_dispatcher(board):
    page, expect, conn, ids = board
    key = f"task:{ids['new']}"
    _drag(page, key, "work")
    form = page.locator(".board-move")
    form.get_by_label("Model", exact=True).select_option("sonnet")
    form.get_by_label("Effort", exact=True).select_option("xhigh")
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
    assert "sonnet" not in body and "xhigh" not in body and "Additional note:" not in body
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
    _menu(page, key, "Backlog")
    expect(_card(page, key, "backlog")).to_contain_text("Going back to the backlog without an agent.")
    page.wait_for_timeout(WAIT + 500)
    expect(_card(page, key, "backlog").locator(".moving")).to_have_count(0)
    task = tasks.get(conn, ids["over"])
    assert (task.state, task.owner) == ("working", None)
    assert conn.execute("SELECT COUNT(*) FROM assignment WHERE task_id=? AND ended_at IS NULL", (ids["over"],)).fetchone()[0] == 0


def test_a_question_that_comes_meanwhile_goes_first(board):
    page, expect, conn, ids = board
    _menu(page, "session:a", "Finished")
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
    _menu(page, "session:a", "Finished")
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


def test_a_reload_sends_nothing_and_keeps_undo(board):
    """Whoever is startled reloads the page. That is no yes."""
    page, expect, conn, ids = board
    card = page.locator("#board [data-column=done] [data-card='session:a']")
    _menu(page, "session:a", "Finished")
    expect(card).to_be_visible()
    page.wait_for_timeout(300)
    page.reload()
    expect(card).to_contain_text("The agent is not stopped and stays under Finished.")
    assert _state(conn, ids["a"]) == "working"
    card.get_by_role("button", name="Undo").click()
    expect(_card(page, "session:a", "work")).to_be_visible()
    page.wait_for_timeout(WAIT + 500)
    assert _state(conn, ids["a"]) == "working"
    # Left alone, it goes on.
    _menu(page, "session:a", "Finished")
    expect(card).to_be_visible()
    page.reload()
    expect(page.locator(f"#board [data-column=done] [data-card='task:{ids['a']}']")).to_be_visible(timeout=WAIT + 8000)
    assert _state(conn, ids["a"]) == "done"


def test_a_tab_that_closes_moves_nothing_and_the_next_page_says_so(board):
    page, expect, conn, ids = board
    address = page.url.partition("#")[0] + page.evaluate("`#${token}.${operator}`")
    _menu(page, "session:a", "Finished")
    expect(page.locator("#board .moving")).to_have_count(1)
    page.wait_for_timeout(300)
    page.goto(address.partition("?")[0] + "board.css")  # another page of the same origin, so that the storage can be emptied
    page.wait_for_timeout(WAIT + 500)
    assert _state(conn, ids["a"]) == "working"
    page.evaluate("sessionStorage.clear()")  # another tab knows nothing of the drafts of the first
    page.goto(address)
    _open(page)
    line = _card(page, "session:a", "work").locator(".moving")
    expect(line).to_contain_text("The page was closed first, so it was not moved.")
    assert page.evaluate("localStorage.getItem('stoner-board-moves')") is None  # said once
    line.get_by_role("button", name="Try again").click()
    expect(page.locator(f"#board [data-column=done] [data-card='task:{ids['a']}']")).to_be_visible(timeout=8000)
    assert _state(conn, ids["a"]) == "done"


def _sleep(page, seconds):
    """The time of day goes on while the timers of the page stand still."""
    page.evaluate("ms => { const now = Date.now; Date.now = () => now() + ms; }", seconds * 1000)


@pytest.mark.parametrize("menu", [False, True])
def test_a_computer_that_slept_moves_nothing(board, menu):
    """The lid was closed right after the move: nobody had the time to take it back."""
    page, expect, conn, ids = board
    _menu(page, "session:a", "Finished")
    landed = page.locator("#board [data-column=done] [data-card='session:a']")
    expect(landed).to_be_visible()
    if menu:  # open all the time, which holds the move back as well
        landed.hover()
        landed.locator(".handle").click()
    _sleep(page, 15 * 60)
    line = _card(page, "session:a", "work").locator(".moving")
    expect(line).to_contain_text("The page was asleep meanwhile, so it was not moved.")
    if menu:
        page.locator(".board-move").get_by_role("button", name="Working").click()  # it still says "Undo"
        expect(page.locator(".board-move")).to_contain_text("This card changed while you were looking at it. Nothing was done.")
        page.locator(".board-move").get_by_role("button", name="Close").click()
    page.wait_for_timeout(WAIT + 500)
    assert _state(conn, ids["a"]) == "working"
    page.reload()  # it is still said to whoever reloads first
    expect(line).to_contain_text("The page was asleep meanwhile, so it was not moved.")
    line.get_by_role("button", name="Try again").click()
    expect(page.locator(f"#board [data-column=done] [data-card='task:{ids['a']}']")).to_be_visible(timeout=8000)
    assert _state(conn, ids["a"]) == "done"


def _reaches_down(page, rail, before):
    at, grid = rail.bounding_box(), page.locator("#board .columns").bounding_box()
    assert abs(at["y"] + at["height"] - grid["y"] - grid["height"]) <= 1 and at["y"] == before["y"]
    page.mouse.move(at["x"] + at["width"] / 2, at["y"] + at["height"] - 6, steps=4)


@pytest.mark.parametrize("height", [900, 500])
def test_a_folded_column_says_down_to_its_lower_edge_why_it_takes_no_card(board, height):
    page, expect, conn, ids = board
    page.set_viewport_size({"width": 1000, "height": height})
    page.locator("#board [data-key='rail:backlog']").click()
    rail = page.locator("#board [data-key='rail:done']")
    expect(rail).to_be_visible()
    before = rail.bounding_box()
    _drag(page, f"task:{ids['new']}", "done", drop=False)
    _reaches_down(page, rail, before)
    expect(rail).to_have_class(re.compile("cannot"))
    expect(page.locator("#board .lifted .says-drop")).to_have_text("Not by dragging. Use ⋯ on the card.")
    page.mouse.up()
    expect(page.locator("#board :is(.lifted, .moving)")).to_have_count(0)


def test_a_folded_column_takes_a_card_down_to_its_lower_edge(board):
    page, expect, conn, ids = board
    _card(page, f"task:{ids['over']}").locator(".open").click()  # beside its pane three columns stay open: its own, "needs you" and the one that was opened
    page.locator("#board [data-key='rail:backlog']").click()
    rail, key = page.locator("#board [data-key='rail:work']"), f"task:{ids['new']}"
    expect(rail).to_be_visible()
    before = rail.bounding_box()
    _drag(page, key, "work", drop=False)
    _reaches_down(page, rail, before)
    expect(rail).to_have_class(re.compile("aim"))
    page.mouse.up()
    page.locator(".board-move").get_by_role("button", name="Ask for an agent").click()
    expect(_card(page, key, "backlog")).to_contain_text("Asking the dispatcher for an agent.")
    _card(page, key).get_by_role("button", name="Undo").click()
    expect(page.locator("#board .moving")).to_have_count(0)


def test_a_short_stall_does_not_stop_a_move(board):
    page, expect, conn, ids = board
    _menu(page, "session:a", "Finished")
    expect(page.locator("#board [data-column=done] [data-card='session:a']")).to_be_visible()
    _sleep(page, 3)
    expect(page.locator(f"#board [data-column=done] [data-card='task:{ids['a']}']")).to_be_visible(timeout=8000)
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
    _menu(page, "session:a", "Finished")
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
    _menu(page, "session:a", "Finished")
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


def test_a_request_that_was_on_its_way_when_the_page_went_is_made_once(board):
    page, expect, conn, ids = board
    sent = []

    def hold(route):
        if route.request.method == "POST":
            sent.append(route.request.headers["x-stoner-request"])
            if len(sent) == 1:
                return route.fetch()  # it arrived, and the page is gone before it hears of it
        return route.fallback()

    page.route(re.compile(r"/api/dispatcher$"), hold)
    key = f"task:{ids['new']}"
    _menu(page, key, "Working")
    page.locator(".board-move").get_by_role("button", name="Ask for an agent").click()
    card = _card(page, key, "backlog")
    expect(card).to_contain_text("Sending", timeout=WAIT + 5000)
    page.wait_for_timeout(500)
    page.reload()
    expect(card).to_contain_text("The dispatcher was asked for an agent.", timeout=8000)
    assert len(sent) == 2 and len(set(sent)) == 1 and len(_asked(conn)) == 1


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
    _menu(page, "session:a", "Finished")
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


def test_a_card_that_waits_to_be_sent_is_not_dragged_back(board):
    """It has "Undo", on the card and in the menu."""
    page, expect, conn, ids = board
    over = f"task:{ids['over']}"
    _menu(page, over, "Backlog")
    expect(_card(page, over, "backlog")).to_contain_text("Going back to the backlog without an agent.")
    _drag(page, over, "done", drop=False)
    expect(page.locator("#board :is(.lifted, .drop)")).to_have_count(0)
    page.mouse.up()
    _menu(page, over, "Finished")
    expect(_card(page, over, "done")).to_be_visible()
    page.wait_for_timeout(WAIT + 300)
    assert _state(conn, ids["over"]) == "done"


def test_the_columns_go_on_explaining_when_an_earlier_move_is_sent(board):
    page, expect, conn, ids = board
    _menu(page, f"task:{ids['over']}", "Backlog")
    _drag(page, f"task:{ids['new']}", "work", drop=False)
    page.wait_for_timeout(WAIT + 800)
    assert _state(conn, ids["over"]) == "working"
    expect(page.locator("#board [data-column=work] .drop")).to_have_text("Ask for an agent")
    page.mouse.up()
    expect(page.locator(".board-move textarea")).to_be_visible()


def test_when_one_of_two_tasks_changed_the_other_can_be_tried_again(board):
    page, expect, conn, ids = board
    with conn:
        other = tasks.add(conn, "Second work of a", time.time(), owner="a")
        other = getattr(other, "id", other)
    _refresh(page)
    expect(_card(page, "session:a")).to_contain_text("1 other task")
    _menu(page, "session:a", "Finished")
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


def test_an_agent_whose_work_was_finished_stays_on_the_board(board):
    page, expect, conn, ids = board
    _transcript("a", [("assistant", "All of it is ready")])
    count = page.locator("#board [data-column=done] .name span").first
    was = int(count.inner_text())
    _menu(page, "session:a", "Finished")
    expect(page.locator(f"#board [data-column=done] [data-card='task:{ids['a']}']")).to_be_visible(timeout=WAIT + 5000)
    agent = page.locator("#board [data-column=done] [data-card='session:a']")
    expect(agent).to_contain_text("Resting")
    expect(page.locator("#board [data-column=done] .group")).to_contain_text(re.compile(r"Open agents without work \d"))
    expect(count).to_have_text(str(was + 1))  # the task is finished; the agent is not something that is finished
    agent.locator(".open").click()
    expect(page.locator("#board-pane")).to_contain_text("All of it is ready")
    expect(page.locator("#reply-body")).to_be_visible()  # and more can be written to it
    page.keyboard.press("Escape")
    # It has nothing to move, so it stays where it is.
    expect(agent.locator(".handle")).to_have_count(0)
    _drag(page, "session:a", "backlog", drop=False)
    expect(page.locator("#board :is(.drop, .lifted)")).to_have_count(0)
    page.mouse.up()
    expect(page.locator("#board .moving")).to_have_count(0)


def test_a_card_moves_beside_an_open_pane_and_after_the_pane_of_the_list(board):
    """The pane of the board, the pane of the lists and the moves share the page: none of them takes the presses or the text of another."""
    page, expect, conn, ids = board
    _transcript("a", [("assistant", "All of it is ready")])
    pane, detail, message = page.locator("#board-pane"), page.locator("#detail"), page.locator("#reply-body")
    _card(page, "session:a").locator(".open").click()
    expect(pane).to_contain_text("All of it is ready")
    message.fill("Half a sentence")
    _menu(page, "session:a", "Finished")
    expect(page.locator("#board [data-column=done] [data-card='session:a']").get_by_role("button", name="Undo")).to_be_visible()
    expect(pane.get_by_role("button", name="Undo")).to_be_visible()
    expect(message).to_have_value("Half a sentence")
    page.wait_for_timeout(WAIT + 300)
    _refresh(page)
    assert _state(conn, ids["a"]) == "done"
    expect(pane).to_be_visible()  # the agent is still open, and so is its chat
    expect(message).to_have_value("Half a sentence")
    message.fill("")
    page.keyboard.press("Escape")
    expect(pane).to_be_hidden()
    # The list opens the same work in its own pane, and the board does not.
    page.locator('#task-layout [data-layout="tasks"]').click()
    page.locator("#rows .row-title", has_text="Work of c").click()
    expect(detail).to_be_visible()
    expect(detail.locator("#detail-title")).to_contain_text("Work of c")
    expect(pane).to_be_hidden()
    # Back on the board the pane of the list is gone, and a card can be moved and taken back again.
    _open(page)
    expect(detail).to_be_hidden()
    over = f"task:{ids['over']}"
    _menu(page, over, "Backlog")
    moved = page.locator(f"#board [data-column=backlog] [data-card='{over}']")
    moved.get_by_role("button", name="Undo").click()
    expect(page.locator(f"#board [data-column=done] [data-card='{over}']")).to_be_visible()
    page.wait_for_timeout(WAIT + 300)
    assert _state(conn, ids["over"]) == "done"
    expect(page.locator("#board .moving")).to_have_count(0)


def test_the_agent_whose_work_was_just_finished_is_the_first_of_the_open_ones(board):
    page, expect, conn, ids = board
    now = time.time()
    with conn:
        for i in range(6):  # all of them were busy later than a
            _claude_session(conn, f"idle{i}", now, f"idle{i}")
            conn.execute("UPDATE agent_session SET last_prompt_at=?, turn_ended_at=? WHERE session_id=?", (now - 60, now - 50 + i, f"idle{i}"))
    _refresh(page)
    done = page.locator("#board [data-column=done]")
    expect(done.locator("[data-card='session:idle5']")).to_be_visible()
    _menu(page, "session:a", "Finished")
    expect(done.locator(f"[data-card='task:{ids['a']}']")).to_be_visible(timeout=WAIT + 5000)
    expect(done.locator("[data-card^='session:']").first).to_have_attribute("data-card", "session:a")


def test_the_words_of_a_column_are_not_mixed_with_its_cards(board):
    page, expect, conn, ids = board
    _drag(page, f"task:{ids['new']}", "work", drop=False)
    column, words = (page.locator("#board [data-column=work]" + part).bounding_box() for part in ("", " .drop"))
    assert words["width"] >= column["width"] - 1 and words["y"] + words["height"] >= column["y"] + column["height"] - 1
    alpha = """el => { const c = document.createElement("canvas").getContext("2d"); c.fillStyle = getComputedStyle(el).backgroundColor; c.fillRect(0, 0, 1, 1); return c.getImageData(0, 0, 1, 1).data[3]; }"""
    for name in ("work", "review", "done"):
        assert page.locator(f"#board [data-column={name}] .drop").evaluate(alpha) == 255
    # The card in the hand stays in the window, also at its right and lower edge.
    page.mouse.move(1439, 899, steps=4)
    size, card = page.viewport_size, page.locator("#board .lifted").bounding_box()
    assert card["x"] >= 0 and card["x"] + card["width"] <= size["width"] and card["y"] + card["height"] <= size["height"]
    page.keyboard.press("Escape")
    page.mouse.up()


@pytest.mark.parametrize("motion", ["no-preference", "reduce"])
def test_the_card_shows_how_long_it_can_be_taken_back(board, motion):
    page, expect, conn, ids = board
    page.emulate_media(reduced_motion=motion)
    _menu(page, "session:a", "Finished")
    left = page.locator("#board .moving.wait i")
    first = left.bounding_box()["width"]
    page.wait_for_timeout(500)
    _refresh(page)  # drawn again, or not: the line goes on
    second = left.bounding_box()["width"]
    assert 0 < second < first
    assert left.evaluate("el => el.getAnimations()[0].effect.getTiming().easing") == ("linear" if motion == "no-preference" else "steps(8)")
    page.get_by_role("button", name="Undo").click()
    expect(left).to_have_count(0)


def test_the_menu_can_take_a_move_back_as_long_as_it_says_so(board):
    page, expect, conn, ids = board
    _menu(page, "session:a", "Finished")
    card = page.locator("#board [data-column=done] [data-card='session:a']")
    card.hover()
    card.locator(".handle").click()
    page.wait_for_timeout(WAIT + 500)
    assert _state(conn, ids["a"]) == "working"
    page.locator(".board-move").get_by_role("button", name="Working").click()
    expect(_card(page, "session:a", "work")).to_be_visible()
    page.wait_for_timeout(WAIT + 300)
    assert _state(conn, ids["a"]) == "working"


@pytest.mark.parametrize("form", [False, True])
def test_back_closes_the_menu_with_the_board(board, form):
    page, expect, conn, ids = board
    page.locator("[data-view-link=sessions], a[href*='view=sessions'], [data-view=sessions]").first.evaluate("el => el.click()")
    page.go_back()
    expect(page.locator("#board")).to_be_visible()
    card = _card(page, f"task:{ids['new']}")
    card.hover()
    card.locator(".handle").click()
    if form:
        page.locator(".board-move").get_by_role("button", name="Working").click()
        expect(page.locator(".board-move textarea")).to_be_visible()
    page.go_back()
    expect(page.locator(".board-move")).to_have_count(0)
    page.go_forward()
    card.locator(".open").click(trial=True)  # nothing invisible lies over the page
    assert _asked(conn) == []


@pytest.mark.parametrize("stays", [False, True])
def test_a_request_that_the_leaving_page_broke_off_is_asked_again(board, stays):
    """WebKit does that itself, before "pagehide"."""
    page, expect, conn, ids = board
    sent = []

    def lose(route):
        if route.request.method != "POST":
            return route.fallback()
        sent.append(route.request.headers["x-stoner-request"])
        if len(sent) > 1:
            return route.fallback()
        route.fetch()
        return route.abort()

    page.route(re.compile(r"/api/dispatcher$"), lose)
    page.evaluate("setInterval(() => dispatchEvent(new Event('beforeunload')), 300)")
    key = f"task:{ids['new']}"
    _menu(page, key, "Working")
    page.locator(".board-move").get_by_role("button", name="Ask for an agent").click()
    until = time.time() + WAIT / 1000 + 8
    while not sent and time.time() < until:
        page.wait_for_timeout(50)
    page.wait_for_timeout(500)
    card = _card(page, key, "backlog")
    expect(card).to_contain_text("Sending")
    if stays:  # nobody left after all
        expect(card).to_contain_text("It is unknown whether this arrived.", timeout=15000)
        card.get_by_role("button", name="Try again").click()
    else:
        page.reload()
    expect(card).to_contain_text("The dispatcher was asked for an agent.", timeout=8000)
    assert len(sent) == 2 and len(set(sent)) == 1 and len(_asked(conn)) == 1


def test_a_button_that_is_held_down_stays_when_another_move_is_sent(board):
    page, expect, conn, ids = board
    ids["wait"] = 4000  # a busy machine needs more than a second to get from the drop to "Undo"
    page.reload()
    _menu(page, f"task:{ids['new']}", "Finished")  # the same column
    page.wait_for_timeout(700)
    _menu(page, "session:a", "Finished")
    undo = page.locator("#board [data-card='session:a']").get_by_role("button", name="Undo")
    page.wait_for_timeout(300)
    at = undo.bounding_box()
    page.mouse.move(at["x"] + 8, at["y"] + 8)
    page.mouse.down()
    until = time.time() + 10
    while _state(conn, ids["new"]) != "done" and time.time() < until:
        page.wait_for_timeout(50)
    page.wait_for_timeout(2500)  # past the time of the second one as well
    page.mouse.up()
    expect(_card(page, "session:a", "work")).to_be_visible()
    page.wait_for_timeout(ids["wait"] + 300)
    assert (_state(conn, ids["new"]), _state(conn, ids["a"])) == ("done", "working")


def test_a_request_that_may_not_have_arrived_says_so_after_a_reload(board):
    page, expect, conn, ids = board
    page.route(re.compile(r"/api/dispatcher$"), lambda route: route.abort() if route.request.method == "POST" else route.fallback())
    key = f"task:{ids['new']}"
    _menu(page, key, "Working")
    page.locator(".board-move").get_by_role("button", name="Ask for an agent").click()
    line = _card(page, key, "backlog").locator(".moving")
    expect(line).to_contain_text("It is unknown whether this arrived.", timeout=WAIT + 5000)
    page.reload()
    expect(line).to_contain_text("It is unknown whether this arrived.")
    page.unroute_all(behavior="ignoreErrors")
    line.get_by_role("button", name="Try again").click()
    expect(line).to_contain_text("The dispatcher was asked for an agent.")
    assert len(_asked(conn)) == 1


def test_the_rest_of_a_move_goes_on_after_a_reload(board):
    page, expect, conn, ids = board
    with conn:
        other = tasks.add(conn, "Second work of a", time.time(), owner="a")
        other = getattr(other, "id", other)
    _refresh(page)
    expect(_card(page, "session:a")).to_contain_text("1 other task")
    held = []
    page.route(re.compile(rf"/api/tasks/{ids['a']}/state$"), lambda route: route.fallback() if held else held.append(route))  # no answer comes
    _menu(page, "session:a", "Finished")
    form = page.locator(".board-move")
    for box in form.get_by_role("checkbox").all():
        box.check()
    form.get_by_role("button", name="Finish the task").click()
    until = time.time() + WAIT / 1000 + 5
    while not held and time.time() < until:
        page.wait_for_timeout(50)
    assert (_state(conn, ids["a"]), _state(conn, other)) == ("working", "done")
    page.reload()
    until = time.time() + 8
    while _state(conn, ids["a"]) != "done" and time.time() < until:
        page.wait_for_timeout(100)
    assert (_state(conn, ids["a"]), _state(conn, other)) == ("done", "done")


def test_a_move_that_was_done_in_part_says_so(board):
    page, expect, conn, ids = board
    with conn:
        other = tasks.add(conn, "Second work of a", time.time(), owner="a")
        other = getattr(other, "id", other)
    _refresh(page)
    expect(_card(page, "session:a")).to_contain_text("1 other task")
    page.route(re.compile(rf"/api/tasks/{ids['a']}/state$"), lambda route: route.fulfill(status=403, json={"error": "protected"}))
    _menu(page, "session:a", "Finished")
    form = page.locator(".board-move")
    for box in form.get_by_role("checkbox").all():
        box.check()
    form.get_by_role("button", name="Finish the task").click()
    line = page.locator("#board [data-card='session:a'] .moving")
    expect(line).to_contain_text("1 task was finished. It could not be moved.", timeout=WAIT + 5000)
    assert (_state(conn, ids["a"]), _state(conn, other)) == ("working", "done")


def test_the_key_works_with_a_korean_keyboard(board):
    page, expect, conn, ids = board
    _card(page, "session:a").locator(".open").focus()
    page.evaluate("""() => document.activeElement.dispatchEvent(new KeyboardEvent("keydown", {key: "ㅡ", code: "KeyM", bubbles: true, cancelable: true}))""")
    expect(page.locator(".board-move")).to_contain_text("Move Work of a")


def test_a_browser_that_is_not_connected_moves_nothing(board, browser_api):  # noqa: F811
    page, expect, conn, ids = board
    bare = page.context.browser.new_context()
    other = bare.new_page()
    url = page.url.partition("#")[0]
    token = page.evaluate("token")
    other.goto(f"{url}#{token}")
    _open(other)
    assert other.evaluate("personal") is False
    for column in ("work", "done"):
        _drag(other, f"task:{ids['new']}", column, drop=False)
        expect(other.locator(f"#board [data-column={column}] .drop")).to_have_text("Only in a connected browser.")
        other.mouse.up()
    for key, column in (("session:a", "done"), (f"task:{ids['over']}", "backlog"), ("session:c", "done")):
        _drag(other, key, column, drop=False)
        expect(other.locator("#board .says-no")).to_be_visible()
        other.mouse.up()
    expect(other.locator("#board .moving")).to_have_count(0)
    bare.close()
    # The server does not take the work from its agent for it either.
    path, version = f"/api/tasks/{ids['over']}/state", tasks.get(conn, ids["over"]).updated_at
    payload = {"version": version, "state": "working", "release": True}
    status, _, raw = browser_api(path, method="POST", same_origin=True, operator=False, payload=payload)
    assert status == 403 and b"operatorRequired" in raw and _state(conn, ids["over"]) == "done"
    assert browser_api(path, method="POST", same_origin=True, payload=payload)[0] == 200
