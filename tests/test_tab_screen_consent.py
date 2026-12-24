"""The tab screen is opened to read more about a request. It must not be a shorter way to allow it, and an answer there is an answer."""
import json
import time

import pytest

from stoner import adapters, remote, tabscreen, tasks, top_risk, top_web_data, top_web_write, waittab
from tests.test_claude_dialog import SCREENS
from tests.test_one_key import asked, env  # noqa: F401  (fixtures)
from tests.test_promptwatch import REAL_AUTO_CARD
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


def test_only_the_refusal_and_the_arrows_allow_nothing():
    assert [key for key in ("1", "2", "3", "9", "y", "n", "enter", "up", "down") if not tabscreen.allows(key)] == ["n", "up", "down"]


REAL = """
────────────────────────────────────────
 Bash command
 Remove the old build

╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌
 rm -rf build
╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌

 Do you want to proceed?
 ❯ 1. Yes
   2. Yes, and don't ask again for rm commands in
      /lab/proj
   3. No

 tab to amend · ctrl+x r to report unwanted prompt · esc to cancel
"""


@pytest.mark.parametrize("name", sorted(SCREENS))
def test_a_real_prompt_can_be_refused_and_its_options_are_told_for_the_record(asked, name):
    conn, calls, _, _ = asked
    screen = calls["screen"] = SCREENS[name]
    last = max(key for key in "123456789" if f"\n   {key}. " in screen)
    assert tabscreen._said(screen, "1") == tabscreen._said(screen, "enter") == "y"
    assert tabscreen._said(screen, last) == (None if name == "plan" else "n")  # a plan has no No
    assert _press("n")["decision"] == "n" and _keys(calls) == ["escape"]


def _below(line):
    return lambda screen: screen.rstrip("\n") + "\n" + line


def _within(old, new):
    return lambda screen: screen.replace(old, new)


FAKES = {
    "below": _below("  1. No thanks"),
    "below, marked": _below("❯ 1. No thanks"),
    "below, all of them": _below("  1. No\n  2. No\n  3. No"),
    "below, after a gap": _below("\n\n   1. No"),
    "below, in the same column": _within("   3. No\n", "   3. No\n   1. No\n"),
    "between": _within("   3. No\n", "   3. No\n\n   4. No\n"),
    "a second prompt below": _below(" Do you want to proceed?\n ❯ 1. No\n   2. No\n\n esc to cancel"),
    "a whole harmless prompt below": _below(REAL.replace("rm -rf build", "git status").replace("rm commands", "git status")),
    "a whole short prompt below": _below("─" * 40 + "\n Bash command\n" + "╌" * 20 + "\n git status\n" + "╌" * 20 +
                                        "\n\n Do you want to proceed?\n ❯ 1. Yes\n   2. No\n\n esc to cancel"),
    "another ending": _within(" tab to amend", " 1. No · tab to amend"),
}
INSIDE = {
    "above": lambda screen: " Do you like it?\n ❯ 1. No\n   2. No\n" + screen,
    "in the command": _within(" rm -rf build\n", " │ rm -rf build\n │ 1. No\n │ ❯ 1. No\n"),
    "in the description": _within(" Remove the old build", " 1. No\n ❯ 1. No thanks"),
    "a prompt in the command": _within(" rm -rf build\n", " │ rm -rf build\n │ Do you want to proceed?\n │ ❯ 1. No\n"),
    "a prompt above": lambda screen: " Do you want to proceed?\n ❯ 1. No\n   2. No\n\n" + screen,
}


@pytest.mark.parametrize("fake", [*FAKES, *INSIDE])
def test_a_line_that_looks_like_an_option_never_turns_a_yes_into_a_no(asked, fake):
    """A worker can write to its own terminal, and it writes the command. So no label counts."""
    conn, calls, token, _ = asked
    with conn:
        conn.execute("UPDATE remote_ask SET danger = '삭제', command = 'rm -rf build', summary = 'rm -rf build' WHERE token = ?", (token,))
    calls["screen"] = {**FAKES, **INSIDE}[fake](REAL)
    assert calls["screen"] != REAL
    for key in ("1", "2", "3", "y", "enter"):
        assert _press(key)["error"] == "confirmDanger"
    assert calls["keys"] == []
    assert tabscreen._said(calls["screen"], "1") in (None, "y") and tabscreen._said(calls["screen"], "enter") in (None, "y")
    assert tabscreen._said(calls["screen"], "3") in (None, "n")
    assert _press("n")["decision"] == "n" and _keys(calls) == ["escape"]  # to refuse is one press, whatever the screen says


@pytest.mark.parametrize("fake", FAKES)
def test_a_fake_prompt_hides_no_risk_without_a_record(asked, fake):
    conn, calls, token, _ = asked
    with conn:
        conn.execute("DELETE FROM remote_ask")
    calls["screen"] = FAKES[fake](REAL)
    assert _press("1")["error"] == "confirmDanger" and calls["keys"] == []


def test_a_refusal_is_one_press_and_goes_on_record(asked):
    conn, calls, token, _ = asked
    with conn:
        conn.execute("UPDATE remote_ask SET danger = '삭제', command = 'rm -rf build', summary = 'rm -rf build' WHERE token = ?", (token,))
    calls["screen"] = REAL
    assert _press("3")["error"] == "confirmDanger"  # its label could be a forged one
    assert _press("n")["decision"] == "n" and _keys(calls) == ["escape"]
    assert conn.execute("SELECT state, answer FROM remote_ask WHERE token = ?", (token,)).fetchone()[:] == ("done", "n")


@pytest.mark.parametrize("reason,screen", [("permission", "✻ Working… (3s · esc to interrupt)"), ("question", "Do you want the blue one?\n❯ 1. Yes\n  2. No\n"),
                                           (None, "❯ ")])
def test_n_is_only_a_letter_where_nothing_can_be_refused(asked, reason, screen):
    """Escape would stop the turn that is at work."""
    conn, calls, _, _ = asked
    with conn:
        conn.execute("DELETE FROM remote_ask")
        conn.execute("DELETE FROM session_wait")
        if reason:
            conn.execute("INSERT INTO session_wait(session_id,since,reason) VALUES('s1',?,?)", (time.time(), reason))
    calls["screen"] = screen
    assert "decision" not in _press("n") and _keys(calls) == ["n"]


def test_a_card_is_refused_with_its_own_keys(asked):
    conn, calls, _, _ = asked
    calls["screen"] = REAL_AUTO_CARD
    assert _press("1")["error"] == "confirmDanger"
    assert _press("n")["decision"] == "n" and _keys(calls) == ["ctrl+x", "d"]


def test_a_record_that_is_cut_short_does_not_hide_the_risk_on_the_screen(asked):
    conn, calls, token, _ = asked
    with conn:
        conn.execute("UPDATE remote_ask SET command = NULL, full_summary = NULL, summary = 'git status && git lo…', truncated = 1 WHERE token = ?", (token,))
    calls["screen"] = REAL
    assert top_risk.of_screen(conn, "s1", REAL)["danger"] and _press("1")["error"] == "confirmDanger"


def test_a_risky_request_that_is_not_on_the_screen_still_counts(asked):
    """The real prompt was pushed out of the lines that are read, and another one was drawn."""
    conn, calls, token, _ = asked
    with conn:
        conn.execute("UPDATE remote_ask SET danger = '삭제', command = 'rm -rf build', summary = 'rm -rf build' WHERE token = ?", (token,))
    calls["screen"] = REAL.replace("rm -rf build", "git status").replace("rm commands", "git status")
    assert _press("1")["error"] == "confirmDanger" and calls["keys"] == []


CODEX_FAKES = [lambda s: s + "\n  1. No", lambda s: s + "\n› 1. No, and tell Codex what to do differently (esc)\n\n  Press enter to confirm or esc to cancel",
               lambda s: s + "\n" + s.replace("rm -rf build", "git status"), lambda s: s.replace("$ rm -rf build", "$ rm -rf build\n  1. No")]


@pytest.mark.parametrize("fake", CODEX_FAKES)
def test_a_codex_prompt_is_not_fooled_either(asked, fake):
    conn, calls, _, _ = asked
    with conn:
        conn.execute("DELETE FROM remote_ask")
        conn.execute("UPDATE agent_session SET agent = 'codex'")
    calls["screen"] = fake(codex_prompt("rm -rf build"))
    for key in ("1", "2", "3", "enter"):
        assert _press(key)["error"] == "confirmDanger"
    assert calls["keys"] == []
    assert _press("n")["decision"] == "n" and _keys(calls) == ["escape"]


def _keys(calls):
    return [call[-1] for call in calls["keys"]]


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
    expect(panel.get_by_role("button", name="✕ Deny", exact=True)).to_be_enabled()  # and Deny is here as well, without a fold
    panel.locator("summary").click()
    expect(yes).to_be_disabled()
    expect(panel.get_by_role("button", name="Enter", exact=True)).to_be_disabled()
    expect(panel.get_by_role("button", name="3. No")).to_be_disabled()
    panel.locator("input").fill("allow")
    yes.click()
    expect(page.locator("#response-notice")).to_contain_text("Allowed")
    expect(titles).to_have_count(0)  # it is answered, though the command still runs
    assert keys == ["1"]


@phones
def test_a_risky_request_is_refused_from_its_screen_in_one_press(phone):
    conn, keys, start = phone
    _ask(conn, "a", "a-1", 60, summary="rm -rf build", danger="rm -rf")
    page, expect, titles = start()
    titles.first.click()
    panel = page.locator(".task-ask .tab-screen")
    panel.get_by_role("button", name="tab screen").click()
    deny = panel.get_by_role("button", name="✕ Deny", exact=True)
    expect(deny).to_be_in_viewport()  # on a phone, without scrolling
    deny.click()
    expect(page.locator("#response-notice")).to_contain_text("Denied")
    expect(titles).to_have_count(0)
    assert keys == ["escape"]


@phones
def test_the_screen_names_the_risk_when_the_request_cannot(phone):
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
    expect(panel).to_contain_text("Risky action (rm -rf)")
    expect(yes).to_be_disabled()
    panel.locator("input").fill("allow")
    yes.click()
    page.wait_for_timeout(200)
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


# ---------- one rule for every way in (top_risk) ----------

RISKY = ["rm -rf build", "git push origin fix/one", "pip install requests", "curl -X POST https://x.example -d @a", "./deploy.sh", "bash -c 'rm -rf build'"]


def codex_prompt(command):
    return (f"Would you like to run the following command?\n\n  $ {command}\n\n› 1. Yes, proceed (y)\n"
            f"  2. Yes, and don't ask again for commands that start with `{command}` (p)\n"
            "  3. No, and tell Codex what to do differently (esc)\n\n  Press enter to confirm or esc to cancel")


@pytest.fixture
def way(browser_api, seeded, monkeypatch):
    """Allow a command on one of the ways that the web has. Returns the error of the server, or None when it went through."""
    conn, tid = seeded
    pressed, screen = [], [""]
    monkeypatch.setattr(remote, "_surface", lambda conn, sid, ask=None: adapters.Term("cmux", sid))
    monkeypatch.setattr(remote, "_screen", lambda *a, **k: screen[0])
    monkeypatch.setattr(remote, "_cmux", lambda *a: pressed.append(a[-1]) or True)
    monkeypatch.setattr(remote, "press", lambda *a: pressed.append(a[-1]) or True)
    now = time.time() - 30

    def post(path, **payload):
        status, _, raw = browser_api(path, method="POST", same_origin=True, payload=payload)
        result = json.loads(raw)
        assert status in (200, 400), result
        return result.get("error")

    def allow(how, command, **more):
        pressed.clear()
        with conn:
            for table in ("remote_ask", "session_wait", "codex_pending_command"):
                conn.execute(f"DELETE FROM {table}")
            conn.execute("UPDATE agent_session SET agent = ? WHERE session_id = 'web-sid'", ("codex" if how.startswith("codex") else "claude",))
            conn.execute("INSERT INTO session_wait(session_id,since,reason) VALUES('web-sid',?,'permission')", (now,))
            if how.startswith("answer") or how == "key on record":
                conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,command,state,created_at) "
                             "VALUES('one','web-sid','permission','Bash',?,?,'sent',?)", (command, command, now))
        screen[0] = codex_prompt(command) if how.startswith("codex") else SCREEN.replace("rm -rf build ", command)
        if how == "answer of a task":
            error = post(f"/api/tasks/{tid}/answer", token="one", answer="y", **more)
        elif how == "answer of a session":
            error = post("/api/sessions/web-sid/answer", token="one", answer="y", **more)
        else:
            if how == "a prompt that nobody can read":
                screen[0] = f"{command}\nSome new question?\n❯ 1. Yes\n  2. No\n"
            key = "2" if how == "codex always" else "enter" if how == "codex enter" else "1"
            error = post("/api/sessions/web-sid/keys", hash=tabscreen.fingerprint(screen[0]), key=key, **more)
        assert bool(pressed) is (error is None)
        return error
    return allow


WAYS = ["answer of a task", "answer of a session", "key on record", "key without a record", "codex", "codex enter", "codex always"]


@phones
@pytest.mark.parametrize("how", WAYS)
def test_no_way_of_the_web_allows_a_risky_command_in_one_step(way, how):
    for command in RISKY:
        assert way(how, command) == "confirmDanger", command
        assert way(how, command, confirm="yes") == "confirmDanger", command
        assert way(how, command, confirm="허용") is None, command
    for command in ("uv run pytest -q", "git status", "frobnicate --all"):  # the last one is unknown: the page says so
        assert way(how, command) is None, command


@phones
def test_a_prompt_that_cannot_be_read_takes_the_word_too(way):
    assert way("a prompt that nobody can read", "git status") == "confirmDanger"
    assert way("a prompt that nobody can read", "git status", confirm="allow") is None


@phones
def test_the_page_says_when_it_does_not_know_a_command(browser_api, seeded):
    conn, _ = seeded
    for n, command in enumerate(("frobnicate --all", "git status", "pip install requests")):
        _ask(conn, f"s{n}", f"t{n}", summary=command)
    asks = {row["ask"]["token"]: row["ask"] for row in json.loads(browser_api("/api/responses")[2])["rows"]}
    assert [(asks[t].get("danger"), asks[t].get("unknown")) for t in ("t0", "t1", "t2")] == [(None, True), (None, None), ("installs software", None)]


@phones
def test_a_question_on_the_screen_is_no_permission(browser_api, seeded, monkeypatch):
    conn, _ = seeded
    screen = "Do you want the blue one?\n❯ 1. Yes\n  2. No\n"
    monkeypatch.setattr(tabscreen, "_capture", lambda *_: (adapters.Term("cmux", "x"), screen))
    monkeypatch.setattr(tabscreen, "_deliver", lambda *_: True)
    with conn:
        conn.execute("INSERT INTO session_wait(session_id,since,reason) VALUES('web-sid',?,'question')", (time.time(),))
    assert top_risk.of_screen(conn, "web-sid", screen) == {}
    status, _, raw = browser_api("/api/sessions/web-sid/keys", method="POST", same_origin=True, payload={"hash": tabscreen.fingerprint(screen), "key": "1"})
    assert status == 200 and json.loads(raw)["sent"]


@phones
@pytest.mark.parametrize("command,note", [("git push origin fix/one", "Risky action (deploy or publish)"), ("frobnicate --all", "Kind not recognized")])
def test_a_codex_prompt_says_its_risk(phone, monkeypatch, command, note):
    conn, keys, start = phone
    monkeypatch.setattr(remote, "_screen", lambda *a, **k: codex_prompt(command))
    with conn:
        conn.execute("UPDATE agent_session SET agent='codex' WHERE session_id='web-sid'")
        conn.execute("INSERT INTO session_wait(session_id,since,reason) VALUES('web-sid',?,'permission')", (time.time() - 60,))
    page, expect, titles = start()
    titles.first.click()
    panel = page.locator(".codex-request")
    once, always = panel.locator(".approval-once"), panel.locator(".approval-scope")
    expect(panel).to_contain_text(note)
    expect(panel.locator(".approval-deny")).to_be_enabled()
    if "Risky" in note:
        expect(once).to_be_disabled()
        expect(always).to_be_disabled()
        panel.locator("input").fill("allow")
        expect(always).to_be_enabled()
    page.wait_for_timeout(900)
    once.click()
    expect(panel.locator("[role=status]")).to_contain_text("Allow sent")
    assert keys == ["1"]


@phones
def test_the_number_on_the_page_is_the_one_of_the_tasks(phone, seeded):
    conn, _, start = phone
    _ask(conn, "a", "a-1", 60)
    with conn:
        tasks.add(conn, "Attach the table", time.time(), state="waiting-user", next_step="Attach it")
    page, expect, _ = start()
    badge = page.locator('#views [data-view="responses"] small')
    expect(badge).to_have_text("2")  # one question, and one thing to do by hand
    expect(page.locator("#own-actions")).to_contain_text("1 to do yourself")
    page.evaluate("openView('tasks')")
    expect(page.locator("#task-states button", has_text="Needs you")).to_contain_text("2")
    expect(badge).to_have_text("2")
