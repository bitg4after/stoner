"""Finding cards on the board (board-find.js). The rules are in docs/spec/agent-board.md, "카드 찾기"."""
import re
import time

import pytest

from stoner import remote, tasks
from tests.test_top_board_answers import _ask, _button, _close, delivered  # noqa: F401  (fixture)
from tests.test_top_board_move import WAIT, _drag, _menu, _state, board  # noqa: F401  (fixture)
from tests.test_top_board_order import _names, _pick, _saved, _until, backlog  # noqa: F401  (fixture)
from tests.test_top_board_page import _card, _open, _refresh
from tests.test_top_web import _claude_session, _closed_prompt, _open_wait, browser_api, dispatcher_page, seeded  # noqa: F401  (fixtures)

pytestmark = pytest.mark.parametrize("browser_api", [True], indirect=True)
QUIET = 800


NAMES = {"a": "Alpha work", "b": "Bravo work", "c": "Charlie work", "d": "Delta work"}


def _rename(conn):
    """Every word is looked for on its own, so the names need words of their own."""
    with conn:
        for sid, title in NAMES.items():
            conn.execute("UPDATE task SET title=? WHERE title=?", (title, f"Work of {sid}"))


@pytest.fixture
def named(board):  # noqa: F811
    page, expect, conn, ids = board
    _rename(conn)
    _refresh(page)
    expect(_card(page, "session:a")).to_contain_text("Alpha")
    return board


def _find(page, words):
    page.locator("#find-words").fill(words)


def _shown(page):
    return page.evaluate("[...document.querySelectorAll('#board [data-card]')].map(el => el.dataset.card).sort()")


def _marked(page):
    return page.evaluate("[...(CSS.highlights.get('board-found') || [])].map(range => range.toString())")


def _count(page, column):
    return page.locator(f"#board [data-column={column}] .name span").first.inner_text()


def _asked(conn, *sids):
    """Agents that ask, each with a command of its own: a asks first."""
    for n, sid in enumerate(sids):
        _ask(conn, sid, f"{sid}-1", 300 - n * 10, summary=f"make {NAMES[sid].split()[0].lower()}")
    _rename(conn)


def test_cards_are_found_by_what_is_on_them_and_behind_them(named):  # noqa: F811
    page, expect, conn, ids = named
    with conn:
        other = tasks.add(conn, "A quiet corner", time.time(), owner="a")
        conn.execute("UPDATE task SET updated_at=? WHERE id=?", (time.time() - 900, getattr(other, "id", other)))
    _refresh(page)
    everything = _shown(page)
    a, b, c = (f"session:{sid}" for sid in "abc")
    for words, found in (("alpha WORK", [a]), ("ls", [b]), ("PR #7", [c]), ("shop#8", []), ("7 charlie", [c]), ("new", [f"task:{ids['new']}"]),
                         (f"#{ids['b']}", [b]), ("quiet", [a]), (".*", []), ("<b>", []), ("repo", []), ("next", []), ("stopped work", [a])):
        _find(page, words)
        assert _shown(page) == sorted(found), words
    _find(page, "quiet")  # not on the card: it says what it was found by
    expect(_card(page, a).locator(".now").last).to_have_text(re.compile(r"Other task: #\d+ A quiet corner"))
    assert _marked(page) == ["quiet"]
    _find(page, "bravo")
    assert _count(page, "mine") == "1/1" and _count(page, "backlog") == "0/1"
    expect(_card(page, b)).not_to_contain_text("Task: #")
    expect(page.locator("#board [data-column=backlog] .none")).to_have_text("No card matches.")
    _find(page, "  ")
    assert _shown(page) == everything and _marked(page) == [] and _count(page, "mine") == "1"
    expect(page.locator("#board .veiled")).to_have_count(0)


KOREAN = [("카드 결제 화면", "ㅋ 카 칻 카드"), ("카드 결제 화면", "ㄱ 겨 결 결ㅈ 결제"), ("과일 값 고치기", "ㄱ 고 과 광 과이 과일"), ("과일 값 고치기", "ㄱ 가 갑 값")]


@pytest.fixture
def korean(named):
    """The field, with every write of the page to it counted: a write would break the syllable that is being typed."""
    page, expect, conn, ids = named
    with conn:
        for n, title in enumerate(("카드 결제 화면", "캐시 결과 정리", "과일 값 고치기")):
            tasks.add(conn, title, time.time() + n)
    _refresh(page)
    field = page.locator("#find-words")
    field.evaluate("""field => {
      const value = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value");
      window.disturbed = 0;
      Object.defineProperty(field, "value", {configurable: true, get() { return value.get.call(this); }, set(next) { window.disturbed++; value.set.call(this, next); }});
      field.addEventListener("blur", () => window.disturbed++);
      window.type = text => { value.set.call(field, text); field.dispatchEvent(new InputEvent("input", {bubbles: true})); };
    }""")
    field.focus()
    yield page, field, lambda: [text.strip() for text in page.locator("#board [data-column=backlog] h3").all_inner_texts()]
    assert page.evaluate("window.disturbed === 0 && document.activeElement === document.getElementById('find-words')")


def test_a_hidden_command_cannot_be_guessed(dispatcher_page, seeded):  # noqa: F811
    page, expect = dispatcher_page
    conn, _ = seeded
    now, command = time.time(), "source .env; ./db-shell hunter2 shop"
    with conn:
        _claude_session(conn, "tab-sid", now - 60, "Closed prompt")
        _open_wait(conn, "tab-sid", now - 60)
        conn.execute("UPDATE session_wait SET tool_use_id = 'key1' WHERE session_id = 'tab-sid'")
        _closed_prompt(conn, now, command=command, danger=remote.dangers(command, command)[0], state="sent", created_at=now - 60)
    _open(page)
    _find(page, "secret")  # what the card says instead
    assert _shown(page) == ["session:tab-sid"]
    for guess in ("hunt", "hunter2", "db-shell"):
        _find(page, f"closed {guess}")
        assert _shown(page) == [], guess


def test_a_korean_word_narrows_at_every_key(korean):
    """The word itself is found at each key, and is never gone for one of them. A phone and Safari report no composition: there each key
    takes the last syllable away and puts another in its place."""
    page, field, titles = korean
    for word, steps in KOREAN:
        before = titles()
        for step in steps.split():
            page.evaluate("step => { type(step.slice(0, -1)); type(step); }", step)
            here = titles()
            assert word in here and set(here) <= set(before), step
            _refresh(page)  # the board hears something at every key
            assert titles() == here and field.input_value() == step
            before = here
        assert before == [word] and _marked(page)
        page.evaluate("type('')")


def test_an_input_method_is_not_disturbed(korean):
    page, field, titles = korean
    if page.context.browser.browser_type.name != "chromium":
        pytest.skip("only Chromium lets a test compose")
    ime = page.context.new_cdp_session(page)
    for word, steps in KOREAN:
        last = ""
        for step in steps.split():
            if last and len(step) > len(last):  # the syllable before is finished, and the next one begins
                ime.send("Input.insertText", {"text": step[len(last) - 1:-1]})
            ime.send("Input.imeSetComposition", {"text": step[-1], "selectionStart": 1, "selectionEnd": 1})
            _refresh(page)
            assert field.input_value() == step and word in titles(), step
            last = step
        ime.send("Input.insertText", {"text": last[-1]})
        assert field.input_value() == last and titles() == [word]
        page.evaluate("type('')")


def test_a_finished_word_is_only_itself(named):
    page, expect, conn, ids = named
    spots = lambda says, word: page.evaluate("([says, word]) => boardFind.split(word).map(part => boardFind.spots(says, part))", [says, word])
    assert spots("하나 한 줄", "한") == [[[0, 2], [3, 4]]]
    assert spots("하나 한 줄", "한 ") == [[[3, 4]]]
    assert spots("카드\u1112\u1161\u11ab글", "한글") == [[[2, 6]]]  # a file name of macOS
    assert spots("İstanbul 값", "값") == [[[9, 10]]]
    assert spots("강아지", "ㅏ") == [[]] and spots("각목", "ㄱ") == [[[0, 1]]]


def test_a_hidden_question_is_counted_and_a_new_one_is_told(named, delivered):  # noqa: F811
    page, expect, conn, ids = named
    veiled, news = page.locator("#board .veiled"), page.locator("#board-new")
    _find(page, "bravo")
    expect(veiled).to_have_text("Your search hides no question.")
    _find(page, "alpha")
    expect(veiled).to_contain_text("Hidden by your search: 1 question")
    assert _count(page, "mine") == "0/1"
    expect(page.locator("#board .clear")).to_have_count(0)  # nothing is answered yet
    assert "All answered" not in page.locator("#board").inner_text() and "No agent is waiting" not in page.locator("#board").inner_text()
    _ask(conn, "d", "d-1", 5, summary="command of d")
    _refresh(page)
    expect(veiled).to_contain_text("2 questions")
    assert "session:d" not in _shown(page)
    expect(news).to_have_text("Show 1 new question")
    news.click()  # this one joins what was found
    assert _shown(page) == ["session:a", "session:d"]
    expect(_card(page, "session:d").locator(".ask")).to_be_focused()
    expect(news).to_be_hidden()
    veiled.get_by_role("button", name="Clear and show all").click()
    expect(page.locator("#find-words")).to_have_value("")
    expect(_card(page, "session:b", "mine")).to_be_visible()
    _find(page, "alpha")
    page.locator("#board-skip").focus()  # it names the number of all questions, so it leads to all of them
    page.keyboard.press("Enter")
    expect(page.locator("#find-words")).to_have_value("")
    expect(_card(page, "session:b").locator(".ask")).to_be_focused()


def test_the_numbers_add_up_with_what_only_the_user_can_do(named):
    page, expect, conn, ids = named
    with conn:
        _claude_session(conn, "e", time.time(), "e")
        conn.execute("UPDATE agent_session SET last_prompt_at=?, turn_ended_at=? WHERE session_id='e'", (time.time() - 90, time.time() - 80))
        own = tasks.add(conn, "Echo work", time.time(), owner="e")
        tasks.update(conn, getattr(own, "id", own), time.time(), state="waiting-user", next_step="Sign in for bravo")
    _refresh(page)
    assert _count(page, "mine") == "2"  # the same question and chore before and during a search
    _find(page, "bravo")  # a question, and work for the user: two cards
    assert _shown(page) == ["session:b", "session:e"] and _count(page, "mine") == "2/2"
    _find(page, "echo")
    assert _count(page, "mine") == "1/2"
    expect(page.locator("#board .veiled")).to_contain_text("Hidden by your search: 1 question ")
    _find(page, "alpha")
    assert _count(page, "mine") == "0/2"
    expect(page.locator("#board .veiled")).to_contain_text("Hidden by your search: 1 question, 1 to do")


def test_a_card_that_was_found_stays_until_the_words_change(named):  # noqa: F811
    page, expect, conn, ids = named
    _find(page, "stopped")
    assert _shown(page) == ["session:a"]
    with conn:
        conn.execute("UPDATE agent_session SET last_prompt_at=? WHERE session_id='a'", (time.time(),))
    _refresh(page)
    expect(_card(page, "session:a")).to_contain_text("Working")
    assert _shown(page) == ["session:a"]
    _find(page, "stopped ")
    assert _shown(page) == []


def test_an_answer_goes_to_the_card_that_was_read_while_cards_are_found(dispatcher_page, seeded, delivered):  # noqa: F811
    page, expect = dispatcher_page
    conn, _ = seeded
    _asked(conn, "a", "b", "c")
    _open(page)
    allow = _button(_card(page, "session:a"), "Allow").bounding_box()
    at = allow["x"] + allow["width"] / 2, allow["y"] + allow["height"] / 2
    page.locator("#find-words").focus()
    page.wait_for_timeout(QUIET)
    page.mouse.move(*at)
    page.keyboard.insert_text("charlie")  # the "Allow" of c is now about where the one of a was
    assert _shown(page) == ["session:c"]
    there = _button(_card(page, "session:c"), "Allow").bounding_box()
    at = there["x"] + there["width"] / 2, there["y"] + there["height"] / 2
    page.mouse.click(*at)
    page.wait_for_timeout(200)
    assert delivered == []
    page.wait_for_timeout(QUIET)
    page.mouse.click(*at)  # now it was there long enough to be read
    expect(_card(page, "session:c")).to_contain_text("You answered: Allow")
    assert delivered == [("c-1", "y")]
    # The answered card stays under the hand, also when the words change, and says what it said.
    _find(page, "bravo")
    assert _shown(page) == ["session:b", "session:c"]
    page.mouse.click(*at)
    page.wait_for_timeout(200)
    assert delivered == [("c-1", "y")]
    page.wait_for_timeout(QUIET)
    _button(_card(page, "session:b"), "Deny").click()
    expect(_card(page, "session:b")).to_contain_text("You answered: Deny")
    assert delivered == [("c-1", "y"), ("b-1", "n")]
    expect(page.locator("#board .veiled")).to_contain_text("1 question")
    assert "All answered" not in page.locator("#board").inner_text()  # a still asks


def test_text_that_is_being_written_is_kept_while_its_card_is_hidden(dispatcher_page, seeded, delivered):  # noqa: F811
    page, expect = dispatcher_page
    conn, _ = seeded
    _ask(conn, "a", "a-1", 90, kind="question", summary="Which colour?")
    _ask(conn, "b", "b-1", 30, kind="question", summary="Which size?")
    _open(page)
    field = _card(page, "session:a").locator("textarea")
    field.fill("dark blue")
    _find(page, "size")
    assert _shown(page) == ["session:b"]
    _refresh(page)
    _card(page, "session:b").locator("textarea").fill("large")
    page.locator("#find-words").press("Escape")
    expect(field).to_have_value("dark blue")
    expect(_card(page, "session:b").locator("textarea")).to_have_value("large")
    _find(page, "size")
    _close(conn, "a-1")  # it closes out of sight: what was written comes back into sight
    _refresh(page)
    left = _card(page, "session:a").locator(".answer.left")
    expect(left).to_contain_text("The question closed before you sent this")
    expect(left.locator("textarea")).to_have_value("dark blue")
    assert delivered == []


def test_a_move_can_be_taken_back_while_cards_are_found(named):  # noqa: F811
    page, expect, conn, ids = named
    _find(page, "work")
    _menu(page, "session:a", "Finished")
    landed = _card(page, "session:a", "done")
    expect(landed).to_contain_text("Finishing the task.")
    _find(page, "bravo")
    expect(landed).to_be_visible()  # with its "Undo"
    landed.get_by_role("button", name="Undo").click()
    expect(landed).to_have_count(0)
    page.wait_for_timeout(WAIT + 300)
    assert _state(conn, ids["a"]) == "working" and _shown(page) == ["session:b"]
    # What is in the hand is what is moved, whatever the board hears of meanwhile.
    _find(page, "new")
    key = f"task:{ids['new']}"
    _drag(page, key, "work", drop=False)
    with conn:
        tasks.add(conn, "New work of an earlier card", time.time() + 5)
    _refresh(page)
    page.mouse.up()
    page.locator(".board-move").get_by_role("button", name="Ask for an agent").click()
    expect(_card(page, key, "backlog")).to_contain_text("The dispatcher was asked for an agent.", timeout=WAIT + 5000)
    body, = [body for (body,) in conn.execute("SELECT body FROM message WHERE sender='user'")]
    assert f"task #{ids['new']} " in body and _state(conn, ids["b"]) == _state(conn, ids["c"]) == "working"


def test_the_order_is_changed_beside_the_cards_that_are_in_sight(backlog):  # noqa: F811
    page, expect, conn, ids = backlog
    key = {name: f"task:{task}" for name, task in ids.items()}
    assert _names(page) == "DCBA"
    with conn:
        for name in "DBA":
            conn.execute("UPDATE task SET title=? WHERE id=?", (f"Shop {name}", ids[name]))
    _refresh(page)
    _find(page, "shop")
    assert _names(page) == "DBA"  # C is between D and B
    _pick(page, key["A"], key["B"], drop=False)
    expect(page.locator("#board .lifted .says-drop")).to_have_text("Make it number 3")  # of all four
    page.mouse.up()
    expect(_card(page, key["A"]).locator(".moving")).to_contain_text("Now number 3 of 4.")
    assert _names(page) == "DAB"
    _card(page, key["A"]).locator(".open").focus()
    page.keyboard.press("Alt+ArrowUp")  # past D, and past C on the way
    expect(_card(page, key["A"]).locator(".moving")).to_contain_text("Now number 1 of 4.")
    assert _names(page) == "ADB"
    _find(page, "")
    _until(page, expect, conn, ids, "ADCB")


def test_keys_lead_to_the_field_to_the_cards_and_back(named):  # noqa: F811
    page, expect, conn, ids = named
    field, pane = page.locator("#find-words"), page.locator("#board-pane")
    _card(page, "session:a").locator(".open").focus()
    page.keyboard.press("/")
    expect(field).to_be_focused()
    page.keyboard.type("alpha/b")
    expect(field).to_have_value("alpha/b")
    _find(page, "alpha")
    page.keyboard.press("Enter")
    expect(_card(page, "session:a").locator(".open")).to_be_focused()  # the title, never an answer
    page.keyboard.press("Enter")
    expect(pane).to_be_visible()
    page.keyboard.press("Escape")  # the pane first, from the board and from the field
    expect(pane).to_be_hidden()
    expect(field).to_have_value("alpha")
    page.keyboard.press("Enter")
    expect(pane).to_be_visible()
    field.focus()
    page.keyboard.press("Escape")
    expect(pane).to_be_hidden()
    expect(field).to_be_focused()
    expect(field).to_have_value("alpha")
    page.keyboard.press("Escape")
    expect(field).to_have_value("")
    expect(field).to_be_focused()
    assert "session:b" in _shown(page)
    _find(page, "alpha")
    _card(page, "session:a").locator(".open").focus()
    page.keyboard.press("Escape")  # also from a card, which keeps the focus
    expect(field).to_have_value("")
    expect(_card(page, "session:a").locator(".open")).to_be_focused()
    _find(page, "new")
    _drag(page, f"task:{ids['new']}", "work", drop=False)
    expect(page.locator("#board .lifted")).to_be_visible()
    page.keyboard.press("Escape")  # it lets go of the card, and that is all
    page.mouse.up()
    expect(field).to_have_value("new")


def test_the_words_are_gone_after_a_reload_and_in_no_address(named):  # noqa: F811
    page, expect, conn, ids = named
    _find(page, "alpha")
    assert "work" not in page.url and "find" not in page.url
    stored = page.evaluate("JSON.stringify([{...localStorage}, {...sessionStorage}, history.state])")
    assert "alpha" not in stored
    page.reload()
    expect(_card(page, "session:b", "mine")).to_be_visible()
    expect(page.locator("#find-words")).to_have_value("")
    # A page that a card opened leads back to what was found; a visit to another page does not.
    _find(page, "new")
    page.locator('#task-layout [data-layout="tasks"]').click()
    page.locator('#task-layout [data-layout="board"]').click()
    expect(page.locator("#find-words")).to_have_value("")
    expect(_card(page, "session:b", "mine")).to_be_visible()
    _find(page, "new")
    page.wait_for_timeout(QUIET)
    _card(page, f"task:{ids['new']}").locator(".open").click()
    page.locator("#board-pane").get_by_role("button", name="Show in the task list").click()
    expect(page.locator("#board")).to_be_hidden()
    page.locator("#close").click()
    expect(page.locator("#find-words")).to_have_value("new")
    assert _shown(page) == [f"task:{ids['new']}"]


def test_folded_cards_are_found_as_well(dispatcher_page, seeded):  # noqa: F811
    page, expect = dispatcher_page
    conn, _ = seeded
    now = time.time()
    with conn:
        for n in range(12):
            tasks.add(conn, f"Crate {n}" if n < 10 else f"Barrel {n}", now + n)
        _claude_session(conn, "old", now, "old")
        conn.execute("UPDATE agent_session SET last_prompt_at=?, turn_ended_at=? WHERE session_id='old'", (now - 5 * 86400, now - 5 * 86400 + 9))
        tasks.add(conn, "Long forgotten", now - 5 * 86400, owner="old")
    _open(page)
    assert "session:old" not in _shown(page)  # behind "Show 1"
    _find(page, "forgotten")
    assert _shown(page) == ["session:old"]
    _find(page, "crate")  # ten: eight, and the rest on a press
    assert len(_shown(page)) == 8 and _count(page, "backlog").startswith("10/")
    page.locator("#board [data-column=backlog]").get_by_role("button", name="Show 2 more").click()
    assert len(_shown(page)) == 10
    page.set_viewport_size({"width": 1000, "height": 800})
    rail = page.locator("#board [data-key='rail:backlog']")
    expect(rail).to_have_attribute("aria-label", re.compile(r"Open Backlog, 10 of \d+"))
    expect(rail).to_have_class(re.compile("hit"))


@pytest.mark.parametrize("width", [390, 320])
def test_the_field_of_a_phone_takes_the_line_and_gives_it_back(named, width):  # noqa: F811
    page, expect, conn, ids = named
    page.set_viewport_size({"width": width, "height": 844})
    glass, field = page.locator("#find-open"), page.locator("#find-words")
    expect(field).to_be_hidden()
    top = page.locator("#board .tabs").bounding_box()["y"]
    glass.click()
    expect(field).to_be_focused()
    expect(glass).to_be_hidden()
    expect(page.locator("#task-layout")).to_be_hidden()
    page.keyboard.type("new work")
    expect(page.locator("#board .veiled")).to_contain_text("1 question")
    assert page.locator("#board .tabs .mine span").inner_text() == "0/1"
    _ask(conn, "d", "d-1", 5, summary="command of d")
    _refresh(page)
    expect(page.locator("#board-new")).to_be_visible()
    wide = page.evaluate("[document.documentElement.scrollWidth, innerWidth]")
    assert wide[0] <= wide[1]
    page.locator("#find-close").click()  # with the history, all that this line can hold
    page.evaluate("""() => { const log = document.getElementById("board-log"); log.hidden = false; if (!log.innerText.trim()) log.querySelector("summary").innerHTML = "<b>History</b>"; }""")
    assert page.evaluate("[...document.querySelectorAll('main > header > *')].every(el => el.getBoundingClientRect().right <= innerWidth)")
    glass.click()
    page.keyboard.type("new work")
    assert page.locator("#board .tabs").bounding_box()["y"] == top  # the cards below do not move
    page.get_by_role("button", name="1 in Backlog").click()
    assert _shown(page) == [f"task:{ids['new']}"]
    page.locator("#find-close").click()
    expect(field).to_be_hidden()
    expect(glass).to_be_focused()
    page.locator("#board .tabs .mine").click()
    expect(_card(page, "session:b", "mine")).to_be_visible()
    page.set_viewport_size({"width": 1440, "height": 844})
    _find(page, "bravo")
    page.set_viewport_size({"width": width, "height": 844})
    expect(field).to_be_visible()  # it hides cards: that must be in sight in every window
    expect(page.locator("#board .rail")).to_have_count(0)
    page.keyboard.press("Escape")
    page.set_viewport_size({"width": 1440, "height": 844})
    page.set_viewport_size({"width": width, "height": 844})
    expect(page.locator("#task-layout")).to_be_visible()
    wide = page.evaluate("[document.documentElement.scrollWidth, innerWidth]")
    assert wide[0] <= wide[1]


def test_the_next_question_goes_on_with_what_was_found(dispatcher_page, seeded, delivered):  # noqa: F811
    page, expect = dispatcher_page
    conn, _ = seeded
    _asked(conn, "a", "b", "c")
    _open(page)
    _find(page, "charlie")
    page.wait_for_timeout(QUIET)  # a press just after the cards have moved was meant for another one
    _card(page, "session:c").locator(".open").click()
    pane = page.locator("#board-pane")
    following = pane.get_by_role("button", name="Next question: Alpha work")
    expect(following).to_be_visible()  # none of the others was found: the first one, by its name
    page.wait_for_timeout(QUIET)
    following.click()
    expect(pane.locator("h2")).to_have_text("Alpha work")
    assert _shown(page) == ["session:a", "session:c"]  # its card is on the board, too
    page.keyboard.press("Escape")
    expect(_card(page, "session:a").locator(".open")).to_be_focused()


def test_what_was_found_is_not_in_the_lines_that_are_cut_off(named):
    page, expect, conn, ids = named
    with conn:
        conn.execute("UPDATE task SET title=? WHERE id=?", ("Every line of this title says something " * 6 + "needle", ids["new"]))
    _refresh(page)
    title = _card(page, f"task:{ids['new']}").locator(".open")
    cut = title.bounding_box()["height"]
    _find(page, "needle")
    assert title.bounding_box()["height"] > cut * 1.5
    mark, card = page.evaluate("""() => { const box = [...CSS.highlights.get("board-found")][0].getBoundingClientRect(), card = document.querySelector("#board .card").getBoundingClientRect();
      return [[box.top, box.bottom], [card.top, card.bottom]]; }""")
    assert card[0] < mark[0] < mark[1] < card[1]
    _find(page, "")
    assert title.bounding_box()["height"] == cut
