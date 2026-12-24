"""After a denial: what the user says with it reaches the agent, and the pages keep saying why the agent stands still."""
import json
import time
from contextlib import closing

import pytest

from stoner import adapters, goals, mailbox, remote, store, tabscreen, tags, tasks, top_risk, waittab
from tests.test_tab_screen_consent import SCREEN, codex_prompt
from tests.test_top_board import _board, _pr, _turn
from tests.test_top_board_page import _card, _open
from tests.test_top_web import (_claude_session, _desk_answer, _desk_question, _dispatcher, _personal, browser_api,  # noqa: F401  (fixtures)
                                dispatcher_page, seeded)

# ruff: noqa: F811  (fixtures)
phones = pytest.mark.parametrize("browser_api", [True], indirect=True)
COMMAND = "git push origin fix/one"


@pytest.fixture
def prompt(browser_api, seeded, monkeypatch, _no_screen_follower):
    """One prompt of an agent. The screen after the key is `after`, and `at_key` holds how many messages there were at that moment."""
    conn, tid = seeded
    state = {"keys": [], "after": "❯ ", "screen": "", "at_key": None}

    def key(*a):  # in the thread of the server
        with closing(store.connect()) as other:
            state["at_key"] = other.execute("SELECT count(*) FROM message WHERE sender='user'").fetchone()[0]
        state["keys"].append(a[-1])
        return True
    monkeypatch.setattr(remote, "_surface", lambda conn, sid, ask=None: adapters.Term("cmux", sid))
    monkeypatch.setattr(remote, "_screen", lambda *a, **k: state["after"] if state["keys"] else state["screen"])
    monkeypatch.setattr(remote, "_cmux", key)
    monkeypatch.setattr(remote, "REFUSE_WAITS", (0, 0))
    monkeypatch.setattr(adapters, "deliver_later", lambda sid: state.setdefault("woken", []).append(sid))

    def open_(agent):
        now = time.time() - 60
        with conn:
            conn.execute("UPDATE agent_session SET agent=?, last_prompt_at=?, last_seen_at=? WHERE session_id='web-sid'", (agent, now - 60, now))
            conn.execute("INSERT INTO session_wait(session_id,since,reason,tool_use_id) VALUES('web-sid',?,'permission','key-a')", (now,))
            if agent == "codex":
                conn.execute("INSERT INTO codex_pending_command(session_id,tool_key,command,created_at) VALUES('web-sid','key-a',?,?)", (COMMAND, now))
            else:
                conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,command,state,created_at,wait_key) "
                             "VALUES('one','web-sid','permission','Bash',?,?,'sent',?,'key-a')", (COMMAND, COMMAND, now))
        state["screen"] = codex_prompt(COMMAND) if agent == "codex" else SCREEN.replace("rm -rf build ", COMMAND)
        return now

    def refuse(agent, since, **more):
        path, payload = ("/api/sessions/web-sid/keys", {"hash": tabscreen.fingerprint(state["screen"]), "key": "n", "waitSince": since}) if agent == "codex" \
            else (f"/api/tasks/{tid}/answer", {"token": "one", "answer": "n"})
        status, _, raw = browser_api(path, method="POST", same_origin=True, payload={**payload, **more})
        return status, json.loads(raw)
    state.update(open=open_, refuse=refuse, conn=conn, task=tid, said=lambda: [body for body, in conn.execute("SELECT body FROM message WHERE sender='user'")])
    return state


agents = pytest.mark.parametrize("agent", ["claude", "codex"])


@phones
@agents
def test_the_reason_goes_out_after_the_prompt_has_closed(prompt, agent):
    since = prompt["open"](agent)
    status, result = prompt["refuse"](agent, since, why=" no ")  # a bare "no" must not look like the answer to a prompt
    assert status == 200 and result["why"] == "sent" and "your reason was sent too" in result["result"] and "wake" not in result
    assert prompt["said"]() == ["Why it was denied: no"] and prompt["at_key"] == 0
    denied, = prompt["conn"].execute("SELECT max(ts) FROM event_log WHERE kind IN ('web_approval', 'web_screen_key')").fetchone()
    assert prompt["conn"].execute("SELECT created_at FROM message WHERE sender='user'").fetchone()[0] > denied
    assert prompt.get("woken", []) == (["web-sid"] if agent == "codex" else [])


@phones
@agents
def test_the_reason_stays_here_while_the_prompt_is_open(prompt, agent):
    since = prompt["open"](agent)
    prompt["after"] = prompt["screen"]
    status, result = prompt["refuse"](agent, since, why="Use another branch")
    assert "why" not in result and prompt["said"]() == [] and not prompt.get("woken")


@phones
@agents
def test_the_reason_stands_in_the_chat_of_the_task(prompt, browser_api, agent):
    conn = prompt["conn"]
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender="lead", to_type="session", to_value="web-sid", subject="Push", body="Push it", now=time.time() - 300)
        conn.execute("UPDATE task SET handoff_id=? WHERE id=?", (mid, prompt["task"]))
        conn.execute("DELETE FROM task WHERE id<>?", (prompt["task"],))
    prompt["refuse"](agent, prompt["open"](agent), why="Use another branch")
    rows = json.loads(browser_api(f"/api/sessions/web-sid/timeline?task={prompt['task']}")[2])["rows"]
    assert "Why it was denied: Use another branch" in [row.get("text") for row in rows]


@phones
def test_a_finished_task_shows_what_was_done(browser_api, seeded, dispatcher_page):
    """Its page had a number and two times. What came of it was only in the chat of its session, among other work."""
    conn, tid = seeded
    page, expect = dispatcher_page
    now = time.time()
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender="desk", sender_verified=True, to_type="session", to_value="web-sid", subject="Logs", body="Tidy the logs", now=now - 300)
        conn.execute("DELETE FROM task WHERE id<>?", (tid,))
        conn.execute("UPDATE task SET handoff_id=? WHERE id=?", (mid, tid))
        mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="desk", reply_to=mid, body="Packed the old logs. 12 GB are free.", sender_verified=True, now=now - 60)
        tasks.update(conn, tid, now, state="done")
    page.goto(page.url.split("?")[0].split("#")[0] + "?view=tasks")
    page.get_by_role("button", name="Done").first.click()
    page.locator("#rows .row-title").first.click()
    expect(page.locator("#conversation")).to_contain_text("Packed the old logs. 12 GB are free.")
    expect(page.locator("#reply-send")).to_be_disabled()


@phones
def test_a_reason_beside_a_yes_is_not_sent(prompt, browser_api):
    prompt["open"]("claude")
    browser_api(f"/api/tasks/{prompt['task']}/answer", method="POST", same_origin=True, payload={"token": "one", "answer": "y", "confirm": "allow", "why": "Use another branch"})
    assert prompt["keys"] and prompt["said"]() == []


@phones
@agents
@pytest.mark.parametrize("where", ["list", "board"])
def test_the_field_beside_deny_gives_the_reason(prompt, dispatcher_page, agent, where):
    page, expect = dispatcher_page
    prompt["open"](agent)
    if where == "list":
        page.goto(page.url.split("?")[0].split("#")[0] + "?view=responses")
        page.locator("#rows .row-title").first.click()
        box = page.locator(".permission-request")
    else:
        page.goto(page.url.split("?")[0].split("#")[0] + "?view=tasks")
        _open(page)
        _card(page, "session:web-sid").locator("h3 button, .title, h3").first.click()
        box = page.locator("#board-pane .request")
    why = box.get_by_label("Reason to deny")
    why.fill("Use another branch")
    allow, deny = box.get_by_role("button", name="Allow", exact=True), box.get_by_role("button", name="Deny", exact=True)
    expect(allow).to_be_disabled()  # the reason is not the word that allows
    expect(deny).to_be_in_viewport(ratio=1)  # the field had pushed it out of sight
    assert abs(why.bounding_box()["y"] - deny.bounding_box()["y"]) < 12
    page.wait_for_timeout(900)
    deny.click()
    for _ in range(50):
        if prompt["said"]():
            break
        page.wait_for_timeout(100)
    assert prompt["said"]() == ["Why it was denied: Use another branch"] and prompt["keys"] == ["escape"], page.locator("#board-pane").inner_text() + str(prompt["keys"])


@phones
@agents
def test_an_agent_that_was_refused_stays_so_until_it_goes_on(prompt, browser_api, agent):
    """The end of the turn cleared the wait. Then the card said "working", and later "stopped: reason unknown"."""
    conn, since = prompt["conn"], prompt["open"](agent)
    assert prompt["refuse"](agent, since)[0] == 200

    def seen():
        card = _board(browser_api)[1]["session:web-sid"]
        row = next(row for row in json.loads(browser_api("/api/tasks")[2])["rows"] if row["id"] == str(prompt["task"]))
        session = next(row for row in json.loads(browser_api("/api/sessions")[2])["rows"] if row["id"] == "web-sid")
        return card["status"], card.get("why"), row["place"], session["tone"]
    stands = ("stopped", "refused", "idle", "halt")
    assert seen() == stands
    waittab.clear(conn, "web-sid", time.time())
    with conn:
        conn.execute("UPDATE agent_session SET turn_ended_at=?, last_seen_at=? WHERE session_id='web-sid'", (time.time(), time.time()))
    assert seen() == stands
    with conn:  # much later nothing has changed
        for table, column in (("agent_session", "last_prompt_at"), ("agent_session", "turn_ended_at"), ("agent_session", "last_seen_at"),
                              ("session_wait", "since"), ("session_wait", "cleared_at"), ("remote_ask", "created_at"), ("remote_ask", "answered_at")):
            conn.execute(f"UPDATE {table} SET {column} = {column} - 1200 WHERE session_id='web-sid'")
        conn.execute("UPDATE event_log SET ts = ts - 1200, payload = json_set(payload, '$.wait', json_extract(payload, '$.wait') - 1200) WHERE kind='web_screen_key'")
    if agent == "claude":
        assert seen() == stands
    with conn:
        _turn(conn, "web-sid", time.time(), None)
    assert seen() == ("running", None, "working", "ok")


@phones
def test_a_turn_that_went_on_after_a_denial_is_not_called_refused(prompt):
    conn, since = prompt["conn"], prompt["open"]("claude")
    prompt["refuse"]("claude", since)
    waittab.clear(conn, "web-sid", time.time())
    assert waittab.refused(conn, "web-sid")
    with conn:
        conn.execute("UPDATE agent_session SET last_seen_at=?, turn_ended_at=? WHERE session_id='web-sid'", (time.time() + 300, time.time() + 300))
    assert waittab.refused(conn, "web-sid") is None


@phones
@agents
@pytest.mark.parametrize("cleared", [True, False])
def test_the_first_hook_after_a_denial_ends_it(prompt, browser_api, agent, cleared):
    """It goes on in another way, and its first command takes minutes without a word."""
    conn, since = prompt["conn"], prompt["open"](agent)
    assert prompt["refuse"](agent, since)[0] == 200
    if cleared:
        waittab.clear(conn, "web-sid", time.time())
    card = lambda: _board(browser_api)[1]["session:web-sid"]["status"]  # noqa: E731
    assert card() == "stopped"
    with conn:
        conn.execute("UPDATE agent_session SET last_seen_at=? WHERE session_id='web-sid'", (time.time() + 4,))
    assert card() == "running"


@phones
@pytest.mark.parametrize("closes", [True, False])
def test_the_number_of_a_no_sends_the_reason_only_after_the_prompt_has_closed(prompt, browser_api, closes):
    since = prompt["open"]("claude")
    if not closes:
        prompt["after"] = prompt["screen"]
    _, _, raw = browser_api("/api/sessions/web-sid/keys", method="POST", same_origin=True, payload={
        "hash": tabscreen.fingerprint(prompt["screen"]), "key": "3", "waitSince": since, "confirm": "allow", "why": "Use another branch"})
    result = json.loads(raw)
    assert result["sent"] is closes and prompt["said"]() == (["Why it was denied: Use another branch"] if closes else [])


@phones
def test_the_board_tells_merged_work_and_who_of_a_goal_stands_still(browser_api, seeded):
    conn, tid = seeded
    now = time.time()
    with conn:
        for sid in ("merged", "runs"):
            _claude_session(conn, sid, now, sid)
            _turn(conn, sid, now - 900, now - 800 if sid == "merged" else None)
        ids = {sid: tasks.add(conn, f"Work of {sid}", now - 1000, owner=sid) for sid in ("merged", "runs")}
        tasks.update(conn, tid, now, state="done")
        goals.add(conn, "ship", "Ship it", "2099-06-09", ["Ready"], now)
        for task in ids.values():
            tags.add_task(conn, task, ["ship"], now, "manual")
        _pr(conn, "merged", 7, now - 700)
        conn.execute("UPDATE pull_request SET state='MERGED'")
    cards = _board(browser_api)[1]
    assert cards["session:merged"]["merged"] == 7 and "merged" not in cards["session:runs"]
    assert (cards["goal:ship"]["workers"], cards["goal:ship"]["halted"]) == (2, 1)


@phones
def test_a_task_belongs_to_the_question_that_its_handoff_names(browser_api, seeded):
    """Two questions of one topic: the task of the first one was shown at the second one too."""
    conn, _ = seeded
    _dispatcher(conn)
    now = time.time() - 60
    with conn:
        first = _desk_question(conn, "Lock the login", now)
        mailbox.send(conn, kind="handoff", sender="desk", to_type="session", to_value="web-sid", subject="Lock", body="Do it",
                     refs=["#" + first], sender_verified=True, now=now + 1)
        second = _desk_question(conn, "How does it go?", now + 2, topic="d:" + first)
        _desk_answer(conn, second, "Well", now + 3)
    view = _personal(browser_api)[1]
    worker, = next(topic for topic in view["topics"] if topic["id"] == "d:" + first)["workers"]
    assert worker["question"] == first != second


@pytest.mark.parametrize("command,says", [
    ("git config --global user.name 'A B'", "It changes one git setting"), ("chmod +x run.sh", "It makes files executable"),
    ("kill 123", "It stops a running program"), ("git merge main", "It merges another branch"), ("git branch -d done", "It deletes the name of a branch")])
def test_an_everyday_command_is_told_without_alarm(monkeypatch, command, says):
    monkeypatch.setenv("STONER_LANG", "en")
    about, = top_risk.of_command("Bash", command)["about"]
    assert about.startswith(says) and top_risk.of_command("Bash", command)["danger"]  # it still takes the word


@pytest.mark.parametrize("command", [
    "git config core.hooksPath /tmp/x", "git config user.name $(curl x.test)", "git config alias.x '!rm -rf ~'", "chmod 777 a", "chmod -R +x /", "sudo chmod +x a",
    "git merge main && rm -rf a", "git merge main\nrm -rf a", "git branch -D a", "git branch -d -f a", "kill 1; rm a", "git config --file a user.name x"])
def test_only_the_plain_form_is_everyday(monkeypatch, command):
    monkeypatch.setenv("STONER_LANG", "en")
    calm = {says for _, _, says in top_risk._EVERYDAY}
    assert not calm & {*top_risk.of_command("Bash", command).get("about", [])}


