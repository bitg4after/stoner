"""Every card of the board opens beside it (board-about.js, side-pane.js). Before, work without an agent to talk with led to the task list,
and a goal to the page of sessions. "보드의 오른쪽 창" in docs/spec/agent-board.md."""
import json
import re
import threading
import time
from contextlib import closing

import pytest

from stoner import goals, mailbox, store, tags, tasks, top_history, top_web_data
from tests.test_top_board_answers import QUIET, _ask, _button, _transcript
from tests.test_top_board_move import WAIT, _asked, _drag, _menu, _state, board  # noqa: F401  (fixture)
from tests.test_top_board_page import _card, _open, _refresh
from tests.test_top_web import _claude_session, browser_api, dispatcher_page, seeded  # noqa: F401  (fixtures)

# ruff: noqa: F811  (fixtures)
pytestmark = pytest.mark.parametrize("browser_api", [True], indirect=True)


def _handoff(conn, task, sid, body, at):
    mid = mailbox.send(conn, kind="handoff", sender="desk", sender_verified=True, to_type="session", to_value=sid, subject=body, body=body, now=at)
    conn.execute("DELETE FROM task WHERE handoff_id=?", (mid,))  # the one that comes with every handoff: the test has its own
    conn.execute("UPDATE task SET handoff_id=? WHERE id=?", (mid, task))
    return mid


def _said(sid, *lines):
    """Words of an agent in its terminal, with their times."""
    _transcript(sid, [("assistant", text) for text, _ in lines])
    path = next(top_history.Path.home().glob(f".claude/projects/*/{sid}.jsonl"))
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    for row, (_, at) in zip(rows, lines, strict=True):
        row["timestamp"] = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(at))
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


def _spoken(sid, task):
    with closing(store.connect()) as conn:
        top_web_data.install_reply_projection(conn)
        return [row["text"] for row in top_history.timeline(conn, sid, time.time(), task=task)["rows"] if row["source"] == "terminal"]


@pytest.mark.parametrize("layout", ["board", "tasks"])
def test_continue_the_same_thread_and_see_the_result(dispatcher_page, seeded, monkeypatch, layout):
    from datetime import datetime, timezone
    from stoner import adapters

    page, expect = dispatcher_page
    conn, tid = seeded
    sid = "01955555-2222-7777-9888-123456789000"
    with conn:
        store.insert_session(conn, sid, "codex", None, [], "/work", None, time.time())
        tasks.update(conn, tid, time.time(), owner=sid)
    path = top_history.Path.home() / f".codex/sessions/2026/12/30/rollout-today-{sid}.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"type": "session_meta", "payload": {"id": sid}}) + "\n")

    def add(role, text):
        with path.open("a") as output:
            print(json.dumps({"type": "response_item", "timestamp": datetime.now(timezone.utc).isoformat(),
                              "payload": {"type": "message", "role": role, "content": text}}), file=output)

    add("user", "Check the build")
    add("assistant", "Tests passed")
    calls = []
    monkeypatch.setattr(adapters, "codex_queue_outcome", lambda *args: calls.append(args) or "ok")
    if layout == "board":
        _open(page)
        _card(page, "session:" + sid).locator(".open").click()
    else:
        _refresh(page)
        page.evaluate("id => openView('tasks', id)", str(tid))
    history, field = page.locator("#reply-history"), page.locator("#reply-body")
    expect(history).to_contain_text("Check the build")
    expect(history).to_contain_text("Tests passed")
    expect(page.locator(".task-total")).to_have_text("1 open")
    expect(page.locator("#reply-mode")).to_have_value("input")
    field.fill("Explain the result")
    field.press("Enter")
    expect(history).to_contain_text("Queued in Codex")
    expect(field).to_have_value("")
    assert calls == [(sid, "Explain the result", "/work")]
    field.fill("Also check retries")
    field.press("Enter")
    expect(field).to_have_value("")
    expect(history.get_by_text("Explain the result", exact=True)).to_have_count(1)
    expect(history.get_by_text("Also check retries", exact=True)).to_have_count(1)
    add("user", "Explain the result")
    add("user", "Also check retries")
    add("assistant", "All three checks passed")
    _refresh(page)
    expect(history).to_contain_text("All three checks passed")
    expect(history.get_by_text("Explain the result", exact=True)).to_have_count(1)
    expect(history).not_to_contain_text("Queued in Codex")
    assert conn.execute("SELECT count(*) FROM message WHERE sender='user'").fetchone()[0] == 0


def test_a_slow_agent_does_not_block_another_chat(dispatcher_page, seeded, monkeypatch):
    page, expect = dispatcher_page
    conn, tid = seeded
    a, b = ("01955555-2222-7777-9888-12345678900" + n for n in "12")
    with conn:
        for sid in (a, b):
            store.insert_session(conn, sid, "codex", None, [], "/work", None, time.time())
        tasks.update(conn, tid, time.time(), owner=a)
        tasks.add(conn, "Second job", time.time(), owner=b)
    busy, release, calls = threading.Event(), threading.Event(), []

    def queue(sid, text, cwd):
        calls.append((sid, text))
        if sid == a:
            busy.set()
            if not release.wait(10):
                return "unknown"
        return "ok"

    monkeypatch.setattr("stoner.adapters.codex_queue_outcome", queue)
    _open(page)
    _card(page, "session:" + a).locator(".open").click()
    field, switch = page.locator("#reply-body"), page.locator("#board-pane .chat-switch")
    field.fill("Run the long check")
    field.press("Enter")
    try:
        assert busy.wait(2)
        switch.select_option("session:" + b)
        expect(field).to_be_editable()
        field.fill("Review the short one")
        field.press("Enter")
        expect(page.locator("#reply-history")).to_contain_text("Review the short one")
        expect(page.locator("#reply-history")).not_to_contain_text("Run the long check")
    finally:
        release.set()
    switch.select_option("session:" + a)
    expect(page.locator("#reply-history")).to_contain_text("Run the long check")
    expect(field).to_have_value("")
    assert calls == [(a, "Run the long check"), (b, "Review the short one")]


def test_direct_draft_cannot_silently_follow_a_thread_to_another_task(dispatcher_page, seeded, monkeypatch):
    page, expect = dispatcher_page
    conn, tid = seeded
    sid = "01955555-2222-7777-9888-123456789000"
    with conn:
        store.insert_session(conn, sid, "codex", None, [], "/work", None, time.time())
        tasks.update(conn, tid, time.time(), owner=sid)
    calls = []
    monkeypatch.setattr("stoner.adapters.codex_queue_outcome", lambda *args: calls.append(args) or "ok")
    _open(page)
    _card(page, "session:" + sid).locator(".open").click()
    field = page.locator("#reply-body")
    expect(page.locator("#reply-mode")).to_have_value("input")
    field.fill("Review this one")
    with conn:
        tasks.update(conn, tid, time.time(), state="done")
        next_id = tasks.add(conn, "Next job", time.time(), owner=sid)
    _refresh(page)
    expect(page.locator("#reply-target")).to_contain_text(f"#{next_id}")
    expect(field).to_have_value("Review this one")
    expect(page.locator("#reply-send")).to_be_disabled()
    field.press("Enter")
    assert not calls
    page.locator("#reply-move").click()
    expect(field).to_be_editable()
    field.press("Enter")
    expect(field).to_have_value("")
    assert calls == [(sid, "Review this one", "/work")]


def test_switch_agents_from_the_chat_and_keep_their_drafts(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, tid = seeded
    with conn:
        _claude_session(conn, "other", time.time(), "Worker")
        other = tasks.add(conn, "Another task", time.time(), owner="other")
    _open(page, 390, 844)
    page.locator('[data-key="tab:work"]').click()
    _card(page, "session:web-sid").locator(".open").click()
    field, switch = page.locator("#reply-body"), page.locator("#board-pane .chat-switch")
    field.fill("First draft")
    switch.select_option("session:other")
    expect(page.locator("#board-pane-title")).to_have_text("Another task")
    expect(switch).to_contain_text(f"Draft · #{tid} Visible task")
    expect(field).to_have_value("")
    field.fill("Second draft")
    switch.select_option("session:web-sid")
    expect(switch).to_contain_text(f"Draft · #{other} Another task")
    expect(field).to_have_value("First draft")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_open_a_dispatcher_task_with_its_own_context(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    with conn:
        task = tasks.add(conn, "Waiting for review", time.time(), owner="desk", state="review")
    _open(page)
    _card(page, f"task:{task}").locator(".open").click()
    page.locator('#board-pane [data-key="desk"]').click()
    expect(page.locator("#desk-recent")).to_be_visible()
    expect(page.locator("#desk-input")).to_be_editable()
    page.locator("#desk-input").fill("What is left to review?")
    page.locator("#desk-send").click()
    expect(page.locator("#desk-input")).to_have_value("")
    assert conn.execute("SELECT to_value FROM message WHERE sender='user'").fetchall() == [("desk",)]
    assert conn.execute("SELECT json_extract(payload,'$.dispatch.focus.task') FROM event_log WHERE kind='top_message'").fetchone() == (task,)


def test_switch_tasks_in_one_session_without_crossing_drafts_or_replies(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "shared", now - 600, "Worker")
        jobs = [tasks.add(conn, name, now - 300 + i, owner="shared") for i, name in enumerate(("First", "Second"))]
        roots = [_handoff(conn, tid, "shared", f"Request {tid}", now - 200) for tid in jobs]
        for i, root in enumerate(roots):
            mailbox.mark_delivered(conn, [root], "shared", "hook-inject", now - 100)
            mailbox.send(conn, kind="reply", sender="shared", to_type="session", to_value="desk", reply_to=root,
                         body=f"Update on {jobs[i]}", sender_verified=True, now=now - 20)
    _open(page)
    _card(page, "session:shared").locator(".open").click()
    pane, field = page.locator("#board-pane"), page.locator("#reply-body")
    for step, i in enumerate((0, 1, 0)):
        pane.locator(f'[data-key="job:{jobs[i]}"]').click()
        expect(pane.locator("#reply-history")).to_contain_text(f"Update on {jobs[i]}")
        expect(pane.locator("#reply-history")).not_to_contain_text(f"Update on {jobs[1-i]}")
        if i == 1:
            expect(field).to_have_value("")
            field.fill("Finish the second")
            field.press("Enter")
            expect(field).to_have_value("")
            assert conn.execute("SELECT reply_to FROM message WHERE sender='user'").fetchall() == [(roots[1],)]
        elif not step:
            field.fill("Stay with the first")
    expect(field).to_have_value("Stay with the first")


def _over(conn, name, sid, began, done=None):
    """Work that was handed out and, unless done is None, finished. Times are seconds ago."""
    now = time.time()
    with conn:
        task = tasks.add(conn, name, now - began, owner=sid)
        _handoff(conn, task, sid, name, now - began)
        if done is not None:
            tasks.update(conn, task, now - done, state="done")
            conn.execute("UPDATE task SET done_at=? WHERE id=?", (now - done, task))
    return task


def _here(page):
    assert page.evaluate("document.body.dataset.page") == "board" and page.locator("#board").is_visible()


def test_work_that_nobody_has_opens_beside_the_board(board):
    page, expect, conn, ids = board
    pane, key = page.locator("#board-pane"), f"task:{ids['new']}"
    with conn:
        tags.add_task(conn, ids["new"], ["shop"], time.time(), "manual")
    _card(page, key).locator(".open").click()
    expect(pane.locator("h2")).to_have_text("New work")
    expect(pane.locator(".about")).to_contain_text("No agent has this yet, so there is no chat.")
    expect(pane.locator(".about dl")).to_contain_text("#shop")
    expect(pane.locator("#reply-compose")).to_be_hidden()
    _here(page)
    expect(_card(page, key)).to_have_class(re.compile(r"\bon\b"))
    # What a drop on "Working" does is a button here.
    page.wait_for_timeout(QUIET)
    _button(pane, "Ask for an agent").click()
    page.locator(".board-move").get_by_role("button", name="Ask for an agent").click()
    expect(pane).to_contain_text("The dispatcher was asked for an agent.", timeout=WAIT + 5000)
    assert len(_asked(conn)) == 1
    # The list is one press further, and closing the task there leads back to the card.
    _button(pane, "Show in the task list").click()
    expect(page.locator("#detail-title")).to_contain_text("New work")
    page.locator("#close").click()
    expect(page.locator("#board")).to_be_visible()
    expect(_card(page, key).locator(".open")).to_be_focused()


def test_unassigned_work_shows_its_group_position_and_related_cards_once(board):
    page, expect, conn, ids = board
    now = time.time()
    with conn:
        for goal in ("shop", "orders"):
            goals.add(conn, goal, "Private outcome", "2099-01-31", ["Private result"], now)
            for task in ("new", "a"):
                tags.add_task(conn, ids[task], [goal], now, "manual")
    _refresh(page)
    _card(page, f"task:{ids['new']}").locator(".open").click()
    about = page.locator("#board-pane .about")
    expect(about.locator("dd")).to_contain_text(["1 of 1"])
    expect(about.get_by_role("button", name="New work")).to_have_count(0)
    expect(about.get_by_role("button", name="Work of b")).to_have_count(0)
    about.get_by_role("button", name="Work of a").click()
    expect(_card(page, "session:a")).to_have_class(re.compile(r"\bon\b"))
    _here(page)


def test_finished_work_shows_the_chat_of_that_work_and_takes_no_message(board):
    page, expect, conn, ids = board
    pane, now = page.locator("#board-pane"), time.time()
    with conn:
        mid = _handoff(conn, ids["over"], "old", "Tidy the logs", now - 900)
        mailbox.send(conn, kind="reply", sender="old", to_type="session", to_value="desk", reply_to=mid, body="12 GB are free.", sender_verified=True, now=now - 520)
    _over(conn, "The next work", "old", 120, 30)
    _said("old", ("Work before it", now - 5000), ("Packed the old logs", now - 700), ("That was all", now - 480), ("Work after it", now - 60))
    _refresh(page)
    page.wait_for_timeout(QUIET)  # another finished card came, and what has just moved takes no press
    _card(page, f"task:{ids['over']}").locator(".open").click()
    chat = pane.locator("#reply-history")
    for text in ("Tidy the logs", "Packed the old logs", "That was all", "12 GB are free."):
        expect(chat).to_contain_text(text)
    expect(chat).not_to_contain_text("Work before it")
    expect(chat).not_to_contain_text("Work after it")
    expect(pane.locator("#reply-compose")).to_be_hidden()
    expect(pane.locator(".about")).to_be_hidden()
    expect(pane.locator("header .line")).to_contain_text(re.compile(r"Done.*\d+m ago"))
    assert pane.get_attribute("data-to") == ""
    _here(page)
    _refresh(page)
    expect(chat).to_contain_text("Packed the old logs")
    _button(pane, f"About task #{ids['over']}").click()
    expect(pane.locator(".about")).to_contain_text("Added")
    expect(chat).to_be_visible()
    page.wait_for_timeout(QUIET)
    _button(pane, "Hand out again later").click()
    expect(page.locator(f"#board [data-column=backlog] [data-card='task:{ids['over']}']")).to_be_visible()
    page.wait_for_timeout(WAIT + 300)
    assert _state(conn, ids["over"]) == "working"


def test_the_last_report_of_finished_work_is_shown_and_the_next_work_is_not(board):
    """The user finishes a task on the board while its agent is still at it. What it says until the next work comes is about this task."""
    page, expect, conn, ids = board
    now = time.time()
    first, second = _over(conn, "First", "old", 5000, 4000), _over(conn, "Second", "old", 2000, 1000)
    _said("old", ("Before", now - 6000), ("First begins", now - 4900), ("First goes on", now - 3000), ("First is ready", now - 2100),
          ("Second begins", now - 1950), ("Second is ready", now - 100))
    assert _spoken("old", first) == ["First begins", "First goes on", "First is ready"]
    assert _spoken("old", second) == ["Second begins", "Second is ready"]
    assert top_history.work_span(conn, "old", first)[2] is False


def test_work_that_waited_already_ends_the_chat_soon_after(board, browser_api):
    page, expect, conn, ids = board
    pane, now = page.locator("#board-pane"), time.time()
    first, second = _over(conn, "First", "old", 5000, 3000), _over(conn, "Second", "old", 4000, 500)
    _said("old", ("First begins", now - 4900), ("First is ready", now - 3050), ("That was all", now - 2900), ("Second begins", now - 2500), ("Second is ready", now - 520))
    assert _spoken("old", first) == ["First begins", "First is ready", "That was all"]
    assert _spoken("old", second)[-2:] == ["Second begins", "Second is ready"]
    _refresh(page)
    page.wait_for_timeout(QUIET)
    _card(page, f"task:{first}").locator(".open").click()
    expect(pane.locator("#reply-history")).to_contain_text("That was all")
    expect(pane).to_contain_text("This agent had other work at the same time")


def test_work_whose_agent_ended_begins_where_it_was_handed_out(board, browser_api):
    page, expect, conn, ids = board
    now = time.time()
    _over(conn, "First", "old", 5000, 4000)
    left = _over(conn, "Left behind", "old", 3000)
    _said("old", ("First is ready", now - 4100), ("Half of it is done", now - 2500))
    assert _spoken("old", left) == ["Half of it is done"]

    def past():
        return json.loads(browser_api(f"/api/linked/tasks/{left}")[2])["message"]["past"]
    assert past() == {"session": "old", "task": left}
    _over(conn, "Beside it", "old", 2000)
    assert past() == {"session": "old", "task": left, "mixed": True}
    # Work that goes on is not cut, whatever came to its agent before.
    with conn:
        _claude_session(conn, "busy", now, "busy")
    live = _over(conn, "Goes on", "busy", 1000)
    _said("busy", ("Long before", now - 9000), ("Just now", now - 5))
    assert _spoken("busy", live) == ["Long before", "Just now"]


def test_the_agent_of_finished_work_can_be_written_to_on_its_own_card(board):
    page, expect, conn, ids = board
    pane, now = page.locator("#board-pane"), time.time()
    with conn:
        tasks.update(conn, ids["a"], now, state="done")
    _said("a", ("All of it is ready", now - 100))
    _refresh(page)
    _card(page, f"task:{ids['a']}").locator(".open").click()
    expect(pane.locator("#reply-history")).to_contain_text("All of it is ready")
    expect(pane).to_contain_text("This work has no chat of its own.")  # it was never handed out with a message
    _button(pane, "Write to this agent").click()
    expect(_card(page, "session:a")).to_have_class(re.compile(r"\bon\b"))
    expect(pane.locator("#reply-compose")).to_be_visible()
    assert pane.get_attribute("data-to") == "a"


def test_work_whose_agent_ended_shows_what_was_said(board, browser_api):
    page, expect, conn, ids = board
    pane, now = page.locator("#board-pane"), time.time()
    with conn:
        ids["left"] = tasks.add(conn, "Half done", now - 800, owner="old")
        _handoff(conn, ids["left"], "old", "Move the files", now - 800)
    _said("old", ("Two of five are moved", now - 650))
    _refresh(page)
    row = json.loads(browser_api(f"/api/linked/tasks/{ids['left']}")[2])
    assert row["message"] == {"reason": "ownerEnded", "past": {"session": "old", "task": ids["left"]}}
    _card(page, f"task:{ids['left']}", "backlog").locator(".open").click()
    expect(pane.locator("#reply-history")).to_contain_text("Two of five are moved")
    expect(pane.locator("#reply-compose")).to_be_hidden()
    expect(_button(pane, "Ask for an agent")).to_be_visible()
    _here(page)


def test_a_goal_lists_its_cards_and_opens_them_in_the_same_place(board):
    page, expect, conn, ids = board
    pane, now = page.locator("#board-pane"), time.time()
    with conn:
        goals.add(conn, "shop", "Private outcome", "2099-01-31", ["Private result", "Another"], now)
        tags.add_task(conn, ids["a"], ["shop"], now, "manual")
    _refresh(page)
    _card(page, "goal:shop").locator(".open").click()
    about = pane.locator(".about")
    expect(about).to_contain_text("No agent leads this goal yet.")
    expect(about).to_contain_text("0 of 2")
    _here(page)
    about.get_by_role("button", name="Work of a").click()
    expect(_card(page, "session:a")).to_have_class(re.compile(r"\bon\b"))
    expect(pane.locator("#reply-compose")).to_be_visible()
    page.keyboard.press("Escape")
    page.wait_for_timeout(QUIET)  # the cards moved when the pane closed, and take no press at once
    _card(page, "goal:shop").locator(".open").click()
    _button(pane, "Show all goals").click()
    assert "view=sessions" in page.url


def test_what_only_the_user_can_do_is_finished_where_it_stands(board):
    """Its agent is gone, so there is nobody to tell. Only the task list had a button for it."""
    page, expect, conn, ids = board
    pane, now = page.locator("#board-pane"), time.time()
    with conn:
        for name in ("post", "sign"):
            ids[name] = tasks.add(conn, f"To {name}", now)
            conn.execute("UPDATE task SET state='waiting-user', next_step=? WHERE id=?", (f"Please {name} the letter", ids[name]))
    _refresh(page)
    _card(page, f"task:{ids['post']}", "mine").locator(".open").click()
    expect(pane).to_contain_text("Please post the letter")
    page.wait_for_timeout(QUIET)
    _button(pane, "Finish the task").click()
    expect(page.locator(f"#board [data-column=done] [data-card='task:{ids['post']}'], #board [data-key='rail:done']").first).to_be_visible()
    page.keyboard.press("Escape")
    _menu(page, f"task:{ids['sign']}", "Finished")
    page.wait_for_timeout(WAIT + 600)
    assert (_state(conn, ids["post"]), _state(conn, ids["sign"])) == ("done", "done")


def test_the_facts_of_a_task_unfold_above_its_chat(board):
    page, expect, conn, ids = board
    pane, message = page.locator("#board-pane"), page.locator("#reply-body")
    with conn:
        ids["more"] = tasks.add(conn, "Second work of a", time.time() - 50, owner="a")
    _refresh(page)
    _card(page, "session:a").locator(".open").click()
    message.fill("Half a sentence")
    toggle = pane.get_by_role("button", name=re.compile("About task"))
    expect(toggle).to_have_attribute("aria-expanded", "false")
    toggle.click()
    expect(pane.locator(".about")).to_contain_text("Other tasks of this agent")
    expect(pane.locator(".about")).to_contain_text("Work of a" if "Second" in pane.locator("h2").inner_text() else "Second work of a")
    expect(message).to_have_value("Half a sentence")
    _refresh(page)
    expect(pane.locator(".about")).to_be_visible()
    toggle.click()
    expect(pane.locator(".about")).to_be_hidden()
    expect(message).to_have_value("Half a sentence")
    message.fill("")


def test_the_pane_follows_work_that_was_handed_out(board):
    page, expect, conn, ids = board
    pane = page.locator("#board-pane")
    _card(page, f"task:{ids['new']}").locator(".open").click()
    expect(pane.locator(".about")).to_be_visible()
    with conn:
        _claude_session(conn, "fresh", time.time(), "fresh")
        conn.execute("UPDATE task SET owner='fresh' WHERE id=?", (ids["new"],))
    _refresh(page)
    expect(pane).to_contain_text("This work is now in Working.")
    _button(pane, "Open that card").click()
    expect(_card(page, "session:fresh")).to_have_class(re.compile(r"\bon\b"))
    expect(pane.locator("#reply-compose")).to_be_visible()


@pytest.mark.parametrize("width", [1440, 1200, 1100])
def test_the_card_that_is_open_stays_in_sight(board, width):
    """Beside the pane there is room for three columns. The one with the card that was pressed folded, and the card was gone."""
    page, expect, conn, ids = board
    _open(page, width, 900)
    for key, column in ((f"task:{ids['new']}", "backlog"), (f"task:{ids['over']}", "done"), ("session:c", "review"), ("session:a", "work")):
        if not _card(page, key).count():
            page.locator(f"#board [data-key='rail:{column}']").click()
        page.wait_for_timeout(QUIET)  # what has just moved takes no press
        _card(page, key).locator(".open").click()
        expect(page.locator("#board-pane")).to_be_visible()
        expect(_card(page, key)).to_have_class(re.compile(r"\bon\b"))
        expect(_card(page, key)).to_be_in_viewport()
        expect(page.locator("#board [data-column=mine]")).to_be_visible()  # what waits for an answer never folds first
        page.keyboard.press("Escape")
        expect(page.locator("#board-pane")).to_be_hidden()


def test_on_a_phone_back_closes_it(board):
    page, expect, conn, ids = board
    _open(page, 390, 844)
    page.locator("#board .tabs .done").click()
    page.wait_for_timeout(QUIET)
    card = _card(page, f"task:{ids['over']}").locator(".open")
    card.click()
    pane = page.locator("#board-pane")
    expect(pane).to_be_visible()
    assert pane.bounding_box()["width"] == 390
    page.go_back()
    expect(pane).to_be_hidden()
    expect(card).to_be_visible()
    _here(page)


def test_a_question_is_not_carried_around(board):
    """Every column refused it: "It moves when you answer." So it stays, and a press still opens it."""
    page, expect, conn, ids = board
    _ask(conn, "d", "d-1", 50)
    _refresh(page)
    for key in ("session:b", "session:d"):
        _drag(page, key, "done", drop=False)
        expect(page.locator("#board :is(.lifted, .drop, .can, .cannot)")).to_have_count(0)
        page.mouse.up()
    expect(page.locator("#board-pane")).to_be_hidden()
    page.wait_for_timeout(QUIET)
    _card(page, "session:b").locator(".open").click()
    expect(page.locator("#board-pane .request")).to_be_visible()


@pytest.mark.parametrize("touch", [True, False])
def test_a_double_press_on_a_card_starts_nothing_in_its_pane(board, touch):
    """On a phone the pane covers the card, and a long text brings its buttons down to where the card was."""
    page, expect, conn, ids = board
    with conn:
        for n in range(9):
            ids[n] = tasks.add(conn, f"Letter {n}", time.time() + n)
            conn.execute("UPDATE task SET state='waiting-user', next_step=? WHERE id=?", ("Please sign this letter and post it before the end of the week. " * 5, ids[n]))
    context = page.context.browser.new_context(viewport={"width": 390, "height": 844}, has_touch=touch)
    try:
        phone = context.new_page()
        phone.goto(page.evaluate("location.origin + '/?view=board#' + token + '.' + operator"))
        key = f"task:{ids[4]}"
        card, step = _card(phone, key).locator(".open"), phone.locator("#board-pane [data-key^='next:']")
        card.click()
        box = step.bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        phone.keyboard.press("Escape")
        phone.evaluate("""([key, y]) => { const el = document.querySelector(`#board [data-card="${key}"]`), box = el.getBoundingClientRect();
            el.closest('.body').scrollTop += box.top + box.height / 2 - y; }""", [key, y])
        phone.wait_for_timeout(QUIET + 300)
        assert phone.evaluate("([x, y]) => document.elementFromPoint(x, y).closest('[data-card]')?.dataset.card", [x, y]) == key
        if touch:
            phone.touchscreen.tap(x, y)
            expect(step).to_be_visible()
            phone.touchscreen.tap(x, y)
        else:
            phone.mouse.dblclick(x, y)
        expect(step).to_be_visible()
        expect(phone.locator("#board-stage .moving")).to_have_count(0)
        phone.wait_for_timeout(QUIET)
        phone.mouse.click(x, y)  # meant for the button
        expect(phone.locator("#board-pane .moving")).to_contain_text("Finishing the task.")
    finally:
        context.close()


def test_words_to_a_finished_worker_say_that_it_was_not_woken(dispatcher_page, seeded):
    page, expect = dispatcher_page
    conn, _ = seeded
    sid = "01955555-2222-7777-9888-123456789000"
    with conn:
        store.insert_session(conn, sid, "codex", None, [], "/work", None, time.time())
        conn.execute("INSERT INTO spawned_work(session_id, spawned_at) VALUES(?, ?)", (sid, time.time() - 600))
        conn.execute("INSERT INTO session_wait(session_id, since, reason) VALUES(?, ?, 'permission')", (sid, time.time() - 300))
    _open(page)
    _card(page, "session:" + sid).locator(".open").click()
    field = page.locator("#reply-body")
    field.fill("지난번 작업은 어디까지 했는지 알려 주세요, 급하지 않습니다")
    field.press("Enter")
    expect(page.locator("#reply-status")).to_contain_text(re.compile("깨우지 않았습니다|was not woken"))
    expect(field).to_have_value("")
    assert conn.execute("SELECT priority FROM message WHERE to_value=? AND sender='user'", (sid,)).fetchone() == ("normal",)
