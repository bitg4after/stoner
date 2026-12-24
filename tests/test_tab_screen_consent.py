"""The tab screen is opened to read more about a request. It must not be a shorter way to allow it, and an answer there is an answer."""
import json
import time

import pytest

from stoner import adapters, remote, tabscreen, top_web_data, top_web_write, waittab
from tests.test_one_key import asked, env  # noqa: F401  (fixtures)
from tests.test_remote import perm
from tests.test_top_board_answers import _ask, _close
from tests.test_top_web import browser_api, dispatcher_page, seeded  # noqa: F401  (fixtures)

# ruff: noqa: F811  (fixtures)

SCREEN = """
╭──────────────────────────────────────────────────╮
│ Bash command                                     │
│                                                  │
│   rm -rf build                                   │
│                                                  │
│ Do you want to proceed?                          │
│ ❯ 1. Yes                                         │
│   2. Yes, and don't ask again for rm commands    │
│   3. No, and tell Claude what to do differently  │
╰──────────────────────────────────────────────────╯
"""


@pytest.mark.parametrize("key,allowed", [("1", True), ("2", True), ("3", False), ("9", True), ("y", True), ("n", False), ("enter", True),
                                         ("up", False), ("down", False)])
def test_which_keys_may_allow(key, allowed):
    assert tabscreen.allows(SCREEN, key) is allowed


def test_enter_on_the_marked_no_allows_nothing():
    moved = SCREEN.replace("❯ 1.", "  1.").replace("  3. No", "❯ 3. No")
    assert not tabscreen.allows(moved, "enter") and tabscreen.allows(moved, "1")
    assert tabscreen.allows(SCREEN.replace("rm -rf build ", "1. No thanks "), "1")  # the command cannot rename an option


def _press(key, **more):
    return top_web_write.save("/api/sessions/s1/keys", {"hash": tabscreen.fingerprint(remote._screen(None)), "key": key, **more})


@pytest.mark.parametrize("key", ["1", "y", "enter"])
def test_a_risky_request_is_not_allowed_by_one_key(asked, key):
    conn, calls, token, _ = asked
    with conn:
        conn.execute("UPDATE remote_ask SET danger = '삭제' WHERE token = ?", (token,))
    for more in ({}, {"confirm": ""}, {"confirm": "yes"}):
        result = _press(key, **more)
        assert (result["sent"], result["error"]) == (False, "confirmDanger")
    assert calls["keys"] == [] and conn.execute("SELECT COUNT(*) FROM event_log WHERE source = 'web'").fetchone()[0] == 0
    assert _press("down")["sent"]
    assert _press(key, confirm="허용")["sent"] and len(calls["keys"]) == 2


@pytest.mark.parametrize("shown,sent", [("uv run pytest -q", False), ("make test", True)])
def test_the_risky_one_of_several_prompts_is_found_on_the_screen(asked, shown, sent):
    """With two prompts the page cannot name the request, so it shows no risk. The harmless one takes its key as before."""
    conn, calls, token, _ = asked
    perm(conn, time.time(), data={"command": "make test"})
    with conn:
        conn.execute("UPDATE remote_ask SET danger = '삭제', state = 'expired' WHERE token = ?", (token,))
        conn.execute("UPDATE remote_ask SET state = 'expired' WHERE token <> ?", (token,))
        conn.execute("UPDATE session_wait SET tool_use_id = NULL")
    asks = [ask for _, ask, _ in top_web_data._open_asks(conn, "s1", time.time())]
    assert not any(ask.get("danger") for ask in asks)
    calls["screen"] = calls["screen"].replace("uv run pytest -q", shown)
    result = _press("1")
    assert result["sent"] is sent and result.get("error") == (None if sent else "confirmDanger")
    assert _press("1", confirm="allow")["sent"] if not sent else len(calls["keys"]) == 1


@pytest.mark.parametrize("key,answer", [("1", "y"), ("2", "n")])
def test_a_clear_key_is_recorded_as_the_answer(asked, key, answer):
    conn, calls, token, _ = asked
    result = _press(key)
    assert result["sent"] and result["decision"] == answer and "row" not in result
    assert conn.execute("SELECT state, answer FROM remote_ask WHERE token = ?", (token,)).fetchone()[:] == ("done", answer)
    assert waittab.answered(conn, "s1")["refused"] is (answer == "n")  # the command may run for long: it is no new question
    assert [ask for _, ask, _ in top_web_data._open_asks(conn, "s1", time.time())] == []
    item, = top_web_data._decided(conn, time.time())
    assert (item["session"], item["decision"]) == ("s1", answer)
    said, = [json.loads(p) for p, in conn.execute("SELECT payload FROM event_log WHERE kind = 'web_approval'")]
    assert said["answered"] and said["answer"] == answer


def test_a_key_into_another_prompt_answers_no_request(asked):
    conn, calls, token, _ = asked
    calls["screen"] = calls["screen"].replace("uv run pytest -q", "uv run pytest -x")
    result = _press("1")
    assert result["sent"] and "decision" not in result
    assert conn.execute("SELECT answered_at FROM remote_ask WHERE token = ?", (token,)).fetchone()[0] is None
    assert conn.execute("SELECT COUNT(*) FROM event_log WHERE kind = 'web_approval'").fetchone()[0] == 0


@pytest.fixture
def phone(dispatcher_page, seeded, monkeypatch):
    page, expect = dispatcher_page
    conn, _ = seeded
    keys = []
    monkeypatch.setattr(remote, "_surface", lambda conn, sid, ask=None: adapters.Term("cmux", sid))
    monkeypatch.setattr(remote, "_screen", lambda *a, **k: SCREEN)
    monkeypatch.setattr(remote, "_cmux", lambda *a: keys.append(a[-1]) or True)
    page.set_viewport_size({"width": 390, "height": 844})

    def start():
        page.goto(page.url.split("?")[0].split("#")[0] + "?view=responses")
        return page, expect, page.locator("#rows .row-title")
    return conn, keys, start


phones = pytest.mark.parametrize("browser_api", [True], indirect=True)


@phones
def test_the_screen_of_a_risky_request_asks_for_the_same_word(phone):
    conn, keys, start = phone
    _ask(conn, "a", "a-1", 60, summary="rm -rf build", danger="rm -rf")
    page, expect, titles = start()
    titles.first.click()
    panel = page.locator(".task-ask .tab-screen")
    panel.get_by_role("button", name="tab screen").click()
    expect(panel.locator("pre")).to_contain_text("rm -rf build")
    yes = panel.get_by_role("button", name="1. Yes", exact=True)
    expect(yes).to_be_hidden()  # Allow and Deny are above
    panel.locator("summary").click()
    expect(yes).to_be_disabled()
    expect(panel.get_by_role("button", name="Enter", exact=True)).to_be_disabled()
    expect(panel.get_by_role("button", name="3. No")).to_be_enabled()
    panel.locator("input").fill("allow")
    yes.click()
    expect(page.locator("#response-notice")).to_contain_text("Allowed")
    expect(titles).to_have_count(0)  # it is answered, though the command still runs
    assert keys == ["1"]


@phones
def test_the_word_is_asked_for_when_only_the_server_knows_the_risk(phone):
    conn, keys, start = phone
    _ask(conn, "a", "a-1", 60, summary="rm -rf build", danger="rm -rf")
    _ask(conn, "a", "a-2", 50, summary="ls")
    with conn:
        conn.execute("UPDATE remote_ask SET state = 'expired'")
        conn.execute("UPDATE session_wait SET tool_use_id = NULL, since = ?", (time.time() - 61,))
    page, expect, titles = start()
    titles.first.click()
    panel = page.locator(".task-ask .tab-screen")
    panel.get_by_role("button", name="tab screen").click()
    yes = panel.get_by_role("button", name="1. Yes", exact=True)
    yes.click()
    expect(panel.locator("[role=status]")).to_contain_text("Type 'allow' first")
    expect(yes).to_be_disabled()
    assert keys == []
    panel.locator("input").fill("allow")
    yes.click()
    expect(panel.locator("[role=status]")).not_to_contain_text("first")
    assert keys == ["1"]


@phones
def test_a_list_that_comes_back_by_itself_says_why_and_takes_no_press_at_once(phone):
    conn, _, start = phone
    _ask(conn, "a", "a-1", 90)
    _ask(conn, "b", "b-1", 60)
    page, expect, titles = start()
    titles.filter(has_text="Work of a").click()
    expect(page.locator(".task-ask-allow")).to_be_visible()
    _close(conn, "a-1")
    other = titles.filter(has_text="Work of b")
    page.evaluate("""() => {
      const look = () => {
        const row = [...document.querySelectorAll("#rows .row-title")].find(el => el.textContent.includes("Work of b") && el.checkVisibility());
        if (row && !document.querySelector(".task-ask-allow")?.checkVisibility()) row.click(); else requestAnimationFrame(look);
      };
      look();
      poll();
    }""")
    expect(page.locator("#response-notice")).to_contain_text("closed")
    page.wait_for_timeout(300)
    expect(page.locator(".task-ask-allow")).to_be_hidden()
    page.wait_for_timeout(700)
    other.click()
    expect(page.locator(".task-ask-allow")).to_be_visible()
