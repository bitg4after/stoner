"""Why an agent stands still, and its last words (top_board, top_history._why_stopped)."""
import json
import os
import time
from pathlib import Path

import pytest

from stoner import account, tasks, top_history
from tests.test_top_board import _board
from tests.test_top_board_answers import _transcript
from tests.test_top_board_page import _card, _open
from tests.test_top_web import _claude_session, browser_api, dispatcher_page, seeded  # noqa: F401  (fixtures)

pytestmark = pytest.mark.parametrize("browser_api", [True], indirect=True)
FAILED = {"isApiErrorMessage": True}


@pytest.fixture
def halted(seeded):  # noqa: F811
    """An agent with a task whose turn ended some minutes ago."""
    conn, _ = seeded
    now = time.time()
    with conn:
        conn.execute("DELETE FROM task")
        _claude_session(conn, "a", now, "a")
        conn.execute("UPDATE agent_session SET last_prompt_at=?, turn_ended_at=? WHERE session_id='a'", (now - 900, now - 600))
        tasks.add(conn, "Work of a", now, owner="a")
    return conn


def _seen(api, operator=True):
    card = _board(api, operator=operator)[1]["session:a"]
    assert card["status"] == "stopped"
    return card.get("why"), card.get("says")


@pytest.mark.parametrize("rows,why,says", [
    ([("user", "Go on."), ("assistant", "All 31 tests pass. The page is ready.")], "said", "All 31 tests pass. The page is ready."),
    ([("assistant", "Now the tests."), ("assistant", "Claude usage limit reached. It resets at 10pm.", {**FAILED, "error": "rate_limit"})],
     "limit", "Claude usage limit reached. It resets at 10pm."),
    ([("assistant", "Please run /login", {**FAILED, "error": "authentication_failed"})], "login", "Please run /login"),
    ([("assistant", "API Error: 529 Overloaded", {**FAILED, "error": "overloaded"})], "error", "API Error: 529 Overloaded"),
    ([("assistant", "API Error: 500", FAILED)], "error", "API Error: 500"),
    ([("assistant", "I will delete the old folder."), ("user", "[Request interrupted by user]")], "cut", "I will delete the old folder."),
    ([("assistant", "API Error: 500", FAILED), ("user", "Go on."), ("assistant", "Done now.")], "said", "Done now."),  # it went on after that
    ([("assistant", "Done."), ("user", "<command-name>/cost</command-name>")], "said", "Done."),  # typed in the terminal afterwards
    ([("assistant", "Done."), ("user", "[Request interrupted by user] is what the log says. Why?")], "said", None),
    ([("assistant", "Done."), ("user", "And the other page?")], "said", None),  # those words answered something else
    ([("assistant", "I ran ./db-shell password hunter2 and it works.")], "said", "I ran ./db-shell password [redacted] and it works."),
])
def test_the_end_of_its_record_says_why(browser_api, halted, rows, why, says):  # noqa: F811
    _transcript("a", rows)
    got = _seen(browser_api)
    assert got[0] == why
    if says and "[redacted]" in says:
        before, _, after = says.partition("[redacted]")
        assert "hunter2" not in got[1] and got[1].startswith(before) and got[1].endswith(after)
    else:
        assert got[1] == says
    assert _seen(browser_api, operator=False) == ("said", None)  # its words are for a connected browser only


def test_the_ledger_knows_of_a_limit_and_admits_what_it_does_not_know(browser_api, halted):  # noqa: F811
    conn, now = halted, time.time()
    assert _seen(browser_api) == ("said", None)  # no record to read
    account.record_failure(conn, "a", {"error": "rate_limit"}, now)
    assert _seen(browser_api, operator=False) == ("limit", None)
    account.record_failure(conn, "a", {"error": "authentication_failed"}, now)
    assert _seen(browser_api, operator=False) == ("login", None)  # it needs the user; a limit ends by itself
    with conn:
        conn.execute("DELETE FROM account_issue")
        conn.execute("UPDATE agent_session SET last_prompt_at=?, last_seen_at=? WHERE session_id='a'", (now - 90000, now - 90000))
        conn.execute("UPDATE agent_session SET turn_ended_at=NULL WHERE session_id='a'")
    _transcript("a", [("user", "Go on."), ("assistant", "First I read the code.")])
    assert _seen(browser_api) == ("unknown", "First I read the code.")


@pytest.mark.parametrize("rows,why,says", [
    ([("message", "Both pages work now.")], "said", "Both pages work now."),
    ([("message", "Now the tests."), ("function_call", "shell")], "unknown", "Now the tests."),  # it ended without a word
    ([("function_call", "shell")], "unknown", None),
])
def test_codex_finished_talking_only_when_its_record_ends_with_words(browser_api, halted, rows, why, says):  # noqa: F811
    with halted:
        halted.execute("UPDATE agent_session SET agent='codex' WHERE session_id='a'")
    top_history._paths.clear()
    folder = Path(os.environ["HOME"]) / ".codex/sessions/2026/12/10"
    folder.mkdir(parents=True, exist_ok=True)
    items = [{"type": kind, "name": text} if kind == "function_call" else
             {"type": kind, "role": "assistant", "content": [{"type": "output_text", "text": text}]} for kind, text in rows]
    (folder / "rollout-1-a.jsonl").write_text("".join(json.dumps({"timestamp": "2026-12-10T05:03:00Z", **line}) + "\n" for line in (
        {"type": "session_meta", "payload": {"id": "a"}}, *({"type": "response_item", "payload": item} for item in items))))
    assert _seen(browser_api) == (why, says)
    assert _seen(browser_api, operator=False) == ("unknown", None)


def test_an_agent_that_went_on_after_a_limit_does_not_say_limit(browser_api, halted):  # noqa: F811
    """The ledger keeps a limit until it is looked at again. The card said "usage limit" above the words "everything is done"."""
    conn, now = halted, time.time()
    account.record_failure(conn, "a", {"error": "rate_limit"}, now - 700)  # its turn ended 600 seconds ago
    assert _seen(browser_api, operator=False) == ("said", None)
    _transcript("a", [("assistant", "Claude usage limit reached.", {**FAILED, "error": "rate_limit"}), ("user", "Go on."), ("assistant", "All is done.")])
    assert _seen(browser_api) == ("said", "All is done.")
    with conn:  # its last turn is still open: the ledger alone cannot tell, and its record shows no failure at the end
        conn.execute("UPDATE agent_session SET last_prompt_at=?, last_seen_at=? WHERE session_id='a'", (now - 90000, now - 90000))
        conn.execute("UPDATE agent_session SET turn_ended_at=NULL WHERE session_id='a'")
    assert _seen(browser_api, operator=False) == ("limit", None)
    assert _seen(browser_api) == ("unknown", "All is done.")
    _transcript("a", [("assistant", "All is done."), ("assistant", "Claude usage limit reached.", {**FAILED, "error": "rate_limit"})])
    assert _seen(browser_api) == ("limit", "Claude usage limit reached.")


def test_a_guarded_agent_says_nothing(browser_api, halted, monkeypatch):  # noqa: F811
    _transcript("a", [("assistant", "All is ready.")])
    monkeypatch.setattr(top_history.guard, "guarded", lambda conn, sid: True)
    assert _seen(browser_api) == ("said", None)


def test_the_card_and_its_chat_say_why(dispatcher_page, halted):  # noqa: F811
    page, expect = dispatcher_page
    _transcript("a", [("assistant", "API Error: 529 Overloaded", {**FAILED, "error": "overloaded"})])
    _open(page)
    card = _card(page, "session:a", "work")
    expect(card.locator(".halt")).to_have_text("Stopped: an error")
    expect(card.locator(".says")).to_have_text("API Error: 529 Overloaded")
    card.locator(".open").click()
    expect(page.locator("#board-pane header")).to_contain_text("Stopped: an error")
