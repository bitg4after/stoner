import json
import os
import time
from pathlib import Path

import pytest

from stoner import goals, lanes, mailbox, tags, tasks, top_board, top_history, waittab
from stoner.top_board import BACKLOG, DONE, MINE, REVIEW, WORK, Facts, place
from tests.test_top_web import (_claude_session, _closed_prompt, _deliver, _open_wait, _rows, answered,  # noqa: F401  (fixtures)
                                browser_api, seeded)


@pytest.mark.parametrize("facts,expected", [
    (Facts(), None),
    (Facts(lane=lanes.RUNNING), None),  # talks, but holds no work
    (Facts(states=("working",), lane=lanes.RUNNING), (WORK, "running")),
    (Facts(states=("working",), lane=lanes.IDLE), (WORK, "stopped")),
    (Facts(states=("working",)), (WORK, "starting")),
    (Facts(states=("working",), lane=lanes.IDLE, prs=1), (REVIEW, "review")),
    (Facts(states=("working",), lane=lanes.RUNNING, prs=1), (WORK, "running")),
    (Facts(lane=lanes.DONE, prs=1), (REVIEW, "review")),  # its task is done, its pull request is not
    (Facts(states=("review",), lane=lanes.IDLE), (REVIEW, "review")),
    (Facts(states=("working", "waiting-session"), lane=lanes.IDLE, prs=1), (WORK, "waiting")),
    (Facts(states=("working",), lane=lanes.IDLE, crew=2, lead=True), (WORK, "crew")),
    (Facts(lane=lanes.IDLE, lead=True), (WORK, "stopped")),
    (Facts(chores=True, states=("waiting-user", "working"), lane=lanes.RUNNING), (MINE, "chore")),
    (Facts(asks=True, chores=True, states=("working",), lane=lanes.RUNNING, prs=1), (MINE, "ask")),
    (Facts(asks=True), (MINE, "ask")),  # a session without work can still ask
    (Facts(member=True, lane=lanes.RUNNING), (WORK, "running")),  # its lead asked it directly, without a task
    (Facts(gone=True, states=("working",), lane=lanes.RUNNING, prs=1), (REVIEW, "review")),  # its last turn never ended
    (Facts(gone=True, states=("waiting-session",), lead=True), None),
    (Facts(gone=True, asks=True), (MINE, "ask")),  # a run approval outlives the session that asked
])
def test_the_first_matching_rule_places_an_agent(facts, expected):
    assert place(facts) == expected


@pytest.mark.parametrize("text,expected", [
    ("[goal #agent-board] Lead the board", "Lead the board"), ("[목표 #a] 보드", "보드"),
    ("[goal #a]", "[goal #a]"), ("[WIP] Board", "[WIP] Board"),
])
def test_title_drops_only_the_goal_prefix(text, expected):
    assert top_board.title(text) == expected


def _board(browser_api, **headers):
    status, _, raw = browser_api("/api/board", **headers)
    assert status == 200, raw
    data = json.loads(raw)
    keys = [card["id"] for card in data["cards"]]
    assert len(keys) == len(set(keys))
    return data, {card["id"]: card for card in data["cards"]}


def _turn(conn, sid, started, ended=None):
    conn.execute("UPDATE agent_session SET last_prompt_at=?, turn_ended_at=?, last_seen_at=? WHERE session_id=?",
                 (started, ended, ended or time.time(), sid))


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_board_shows_only_the_current_workers_screened_reply_to_the_operator(browser_api, seeded):
    from tests.test_top_web import _dispatcher

    conn, tid = seeded
    now = time.time()
    _dispatcher(conn)
    with conn:
        _turn(conn, "web-sid", now - 90)
        root = mailbox.send(conn, kind="handoff", sender="desk", sender_verified=True, to_type="session",
                            to_value="web-sid", body="Run the build", now=now - 80)
        conn.execute("DELETE FROM task WHERE handoff_id=?", (root,))
        conn.execute("UPDATE task SET handoff_id=? WHERE id=?", (root, tid))
        mailbox.mark_delivered(conn, [root], "web-sid", "hook", now - 79)
        mailbox.send(conn, kind="reply", sender="web-sid", sender_verified=True, to_type="session",
                     to_value="desk", reply_to=root, body="Build passed token=abc_private_test_token", now=now - 20)
    card = _board(browser_api)[1]["session:web-sid"]
    assert "Build passed" in card["preview"] and "abc_private" not in card["preview"]
    assert b"Build passed" not in browser_api("/api/board", operator=False)[2]
    with conn:
        conn.execute("INSERT INTO session_guard(session_id,peer,since) VALUES('web-sid','test',?)", (now,))
    assert "preview" not in _board(browser_api)[1]["session:web-sid"]


def _pr(conn, sid, number, at, state="OPEN"):
    url = f"https://github.com/o/shop/pull/{number}"
    conn.execute("INSERT INTO session_pr VALUES(?,?,?)", (sid, url, at))
    conn.execute("INSERT INTO pull_request(url,repo,number,head,base,state,work_unit_id,first_seen_at,updated_at) "
                 "VALUES(?,'shop',?,'b','main',?,'WEB-1',?,?)", (url, number, state, at, at))


def test_a_card_moves_with_what_the_ledger_records(browser_api, seeded):
    conn, tid = seeded
    now = time.time()

    def where():
        return _board(browser_api)[1]["session:web-sid"]

    with conn:
        _turn(conn, "web-sid", now - 60)
    card = where()
    assert (card["column"], card["status"], card["title"], card["task"]) == (WORK, "running", "Visible task", tid)
    assert card["agent"] == "codex" and card["repo"] == "r" and card["since"] == pytest.approx(now - 60)
    with conn:
        _turn(conn, "web-sid", now - 600, now - 300)
    assert (where()["column"], where()["status"]) == (WORK, "stopped")
    with conn:
        _pr(conn, "web-sid", 7, now - 200)
    card = where()
    assert card["column"] == REVIEW and card["prs"] == [["PR #7", "https://github.com/o/shop/pull/7"]]
    with conn:
        _open_wait(conn, "web-sid", now - 30)
    card = where()
    assert card["column"] == MINE and len(card["requests"]) == 1
    with conn:  # answered and finished, but the pull request is still open
        conn.execute("UPDATE session_wait SET cleared_at=?", (now,))
        tasks.update(conn, tid, now, state="done")
    data, cards = _board(browser_api)
    assert cards["session:web-sid"]["column"] == REVIEW and cards["session:web-sid"]["title"] == "Visible task"
    assert f"task:{tid}" not in cards  # one card, not a finished copy next to it
    with conn:
        conn.execute("UPDATE pull_request SET state='MERGED'")
    data, cards = _board(browser_api)
    assert (cards[f"task:{tid}"]["column"], cards[f"task:{tid}"]["status"]) == (DONE, "done")
    free = cards["session:web-sid"]  # the agent is still open: it stays in sight, without the work
    assert (free["column"], free["status"], free["busy"]) == (DONE, "free", False) and "task" not in free and "prs" not in free
    with conn:  # written to without a task
        _turn(conn, "web-sid", now - 5)
    assert _board(browser_api)[1]["session:web-sid"]["busy"] is True
    with conn:
        conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id='web-sid'", (now,))
    assert "session:web-sid" not in _board(browser_api)[1]


@pytest.mark.parametrize("browser_api", [False, True], indirect=True)
def test_questions_match_the_response_list(browser_api, seeded):
    conn, tid = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "asks-twice", now, "Two questions")
        first = tasks.add(conn, "First job", now - 20, owner="asks-twice")
        tasks.add(conn, "Second job", now - 10, owner="asks-twice")
        for token, ago in (("t-1", 90), ("t-2", 40)):
            conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,state,created_at) "
                         "VALUES(?,'asks-twice','permission','Bash',?,'sent',?)", (token, "step " + token, now - ago))
        _claude_session(conn, "talks", now, "No task")
        _open_wait(conn, "talks", now - 70, reason="question")
        conn.execute("UPDATE task SET state='waiting-user', manual_state_at=? WHERE id=?", (now - 500, tid))
    listed = _rows(browser_api, "responses")
    data, cards = _board(browser_api)
    mine = [card for card in data["cards"] if card["column"] == MINE]
    assert sorted(row["id"] for card in mine for row in card.get("requests", ())) == sorted(row["id"] for row in listed)
    assert data["responseCount"] == len(listed) == sum(len(card.get("requests", ())) for card in mine) == 3
    # The oldest question first. A chore has nothing to answer, so it is counted apart, as on the response page.
    assert [card["id"] for card in mine] == ["session:web-sid", "session:asks-twice", "session:talks"]
    assert data["ownActions"] == json.loads(browser_api("/api/responses")[2])["ownActions"] == 1
    assert cards["session:web-sid"]["chores"] == [
        {"task": tid, "title": "Visible task", "text": "PRIVATE_NEXT", "since": pytest.approx(now - 500)}]
    assert {cards["session:asks-twice"]["task"], cards["session:asks-twice"]["more"][0]["task"]} == {first, first + 1}
    assert cards["session:talks"]["title"] == "No task" and "task" not in cards["session:talks"]
    raw = browser_api("/api/board")[2]
    assert (b'"token"' in raw) is browser_api.server.dashboard.writable


def test_run_approvals_wait_on_both_pages_but_never_show_their_text(browser_api, seeded):
    conn, tid = seeded
    now = time.time()
    with conn:
        for rid, who, state, expires in (("run1", "web-sid", "announced", now + 600), ("run2", "gone", "announced", now + 600),
                                         ("run3", "web-sid", "announced", now - 1), ("run4", "web-sid", "requested", now + 600)):
            conn.execute("INSERT INTO user_run(id,path,sha256,size,summary,requester,state,created_at,expires_at,announced_at) "
                         "VALUES(?,'/PRIVATE_PATH','PRIVATE_SHA',1,'PRIVATE_SUMMARY',?,?,?,?,?)",
                         (rid, who, state, now - 50, expires, now - 40))
        conn.execute("INSERT INTO operation_request(id,kind,requester,canonical_subject,destination,payload_digest,created_at,"
                     "expires_at,state) VALUES('op1','attachment','web-sid','/PRIVATE_FILE','x','d',?,?,'presented')",
                     (now - 30, now + 600))
    rows = _rows(browser_api, "responses")
    assert [row["id"] for row in rows] == ["run:run1", "run:run2", "operation:op1"]
    assert rows[0]["ask"] == {"kind": "run", "tool": "", "summary": "Approval request #run1", "options": [], "note": "run",
                              "until": pytest.approx(now + 600)}
    assert rows[0]["cells"][1] == "Visible task" and rows[0]["taskNumber"] == tid
    data, cards = _board(browser_api)
    assert data["responseCount"] == 3
    assert [row["id"] for row in cards["session:web-sid"]["requests"]] == ["run:run1", "operation:op1"]
    assert cards["request:run:run2"]["column"] == MINE and cards["request:run:run2"]["session"] is None
    for view in ("board", "responses"):
        assert b"PRIVATE_" not in browser_api(f"/api/{view}")[2]


def test_backlog_holds_only_work_without_an_agent(browser_api, seeded):
    conn, tid = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "disp", now, "Dispatcher")
        conn.execute("INSERT INTO session_role(role,session_id,assigned_at) VALUES('dispatcher','disp',?)", (now,))
        free = tasks.add(conn, "Nobody has this", now)
        queued = tasks.add(conn, "Still with the dispatcher", now, owner="disp")
        chore = tasks.add(conn, "Log in once", now, state="waiting-user", next_step="Save the key")
        goals.add(conn, "alone", "PRIVATE_OBJECTIVE", "2099-06-09", ["PRIVATE_RESULT"], now)
        conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id='web-sid'", (now,))
    data, cards = _board(browser_api)
    assert {key: card["status"] for key, card in cards.items() if card["column"] == BACKLOG} == {
        f"task:{tid}": "ended", f"task:{free}": "unassigned", f"task:{queued}": "dispatcher", "goal:alone": "goal"}
    assert cards["goal:alone"]["due"] == "2099-06-09" and cards["goal:alone"]["results"] == [0, 1]
    assert cards[f"task:{chore}"]["column"] == MINE and cards[f"task:{chore}"]["chores"][0]["text"] == "Save the key"
    assert "session:disp" not in cards and "session:web-sid" not in cards
    assert b"PRIVATE_" not in browser_api("/api/board")[2]  # the next step of the ended worker stays out as well
    with conn:
        _open_wait(conn, "disp", now)
    card = _board(browser_api)[1]["session:disp"]
    assert card["column"] == MINE and card["dispatcher"] is True


def test_the_list_counts_by_the_rule_of_the_board(browser_api, seeded):
    """The list said "stopped" of a lead whose agents were at work, "in progress" of work that nobody had, and the numbers of the two pages differed."""
    conn, tid = seeded
    now = time.time()
    with conn:
        for sid in ("lead", "runs", "stands", "reviews", "asks"):
            _claude_session(conn, sid, now, sid)
            _turn(conn, sid, now - 900, None if sid == "runs" else now - 800)
        ids = {sid: tasks.add(conn, f"Work of {sid}", now, owner=sid) for sid in ("lead", "runs", "stands", "reviews", "asks")}
        ids["second"] = tasks.add(conn, "More work of runs", now, owner="runs")
        ids["nobody"] = tasks.add(conn, "Work that nobody has", now)
        ids["chore"] = tasks.add(conn, "Save the key", now, state="waiting-user", next_step="Save it")
        tasks.update(conn, tid, now, state="done")
        goals.add(conn, "ship", "Ship it", "2099-06-09", ["Ready"], now)
        goals.register_orchestrator(conn, "ship", "lead", now)
        for name in ("lead", "runs"):
            tags.add_task(conn, ids[name], ["ship"], now, "manual")
        _pr(conn, "reviews", 7, now - 700)
        _open_wait(conn, "asks", now)
    rows = {row["id"]: row for row in json.loads(browser_api("/api/tasks")[2])["rows"]}
    _, cards = _board(browser_api)
    place = {name: rows[str(task)].get("place") for name, task in ids.items()}
    assert place == {"lead": "working", "runs": "working", "second": "working", "stands": "idle", "reviews": "to-review", "asks": "waiting-user",
                     "nobody": "backlog", "chore": "waiting-user"}
    names = {(MINE, "ask"): "waiting-user", (MINE, "chore"): "waiting-user", (WORK, "stopped"): "idle", (REVIEW, "review"): "to-review", (BACKLOG, "unassigned"): "backlog"}
    for card in cards.values():
        if card.get("task") and card["column"] != DONE:
            assert rows[str(card["task"])]["place"] == names.get((card["column"], card["status"]), "working")
    lead = rows[str(ids["lead"])]
    assert "stopped" not in lead["reason"].lower() and "Waiting for the results of 1" in lead["reason"] and lead["cells"][0] == rows[str(ids["runs"])]["cells"][0]
    assert not any("halted" in row for row in rows.values())
    # and the page of sessions
    def label_of(row):
        return row["filters"][-1]
    said = {row["id"]: (row["cells"][4], row["tone"], label_of(row)) for row in json.loads(browser_api("/api/sessions")[2])["rows"]}
    word = top_board.web._text(top_board.tasks.t("멈춤"))
    assert said["stands"] == (word, "halt", word)
    assert said["lead"] == said["runs"] and said["runs"][1] == "ok" and said["reviews"][0] == top_board.web.t("검토·머지 대기")
    assert said["asks"][1] == "warn"


def test_status_and_top_count_the_same_tasks_not_sessions_or_goals(browser_api, seeded):
    from stoner import top

    conn, tid = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "dispatch", now, "Dispatcher")
        conn.execute("INSERT INTO session_role(role,session_id,assigned_at) VALUES('dispatcher','dispatch',?)", (now,))
        review = tasks.add(conn, "Review the relay", now, owner="dispatch", state="review")
        queued = tasks.add(conn, "Wait for assignment", now, owner="dispatch")
        other = tasks.add(conn, "Second job", now - 1, owner="web-sid")
        _turn(conn, "web-sid", now - 400, now - 100)
        goals.add(conn, "unowned", "Later", "2099-06-09", ["Ready"], now)
        _claude_session(conn, "finished", now, "Previous job")
        _pr(conn, "finished", 17, now - 100)
        conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id='finished'", (now,))
    data, cards = _board(browser_api)
    assert cards[f"task:{review}"]["column"] == REVIEW
    assert cards[f"task:{queued}"]["column"] == BACKLOG
    assert cards["goal:unowned"]["column"] == BACKLOG and cards["session:finished"]["column"] == REVIEW
    expected = {tid: "idle", other: "idle", review: "review", queued: "backlog"}
    status = json.loads(tasks.as_json(conn, now))
    assert {row["id"]: row["shown_state"] for row in status["open"]} == expected
    assert status["counts"] == data["counts"] == {
        "open": 4, "working": 0, "idle": 2, "review": 1, "waiting-user": 0, "backlog": 1, "done": 0,
    }
    assert {int(r["id"]): r["place"] for r in _rows(browser_api, "tasks")} == {**expected, review: "to-review"}
    assert tasks.get(conn, queued).state == "working"  # display only
    text = tasks.render(conn, now)
    assert "4 requests open" in text and "[stopped] 2" in text and "[backlog] 1" in text and "[review] 1" in text
    section = top.task_section(conn, now)
    assert section.meta["idle"] == 2 and section.meta["open"] == 4
    assert {int(item.ref): item.group[0] for item in section.items if item.kind == "task"} == {
        tid: "stopped 2", other: "stopped 2", review: "review 1", queued: "backlog 1"}
    assert "backlog" in top._task_detail(conn, str(queued), now)[1][0]


def test_only_the_task_that_needs_me_waits_when_an_agent_has_more_work(browser_api, seeded):
    from tests.test_top_board_beside import _handoff

    conn, tid = seeded
    now = time.time()
    with conn:
        _turn(conn, "web-sid", now - 90, None)
        review = tasks.add(conn, "Review the first change", now, owner="web-sid", state="review")
        own = tasks.add(conn, "Collect a decision", now, owner="web-sid", state="waiting-user", next_step="Choose")
    data, cards = _board(browser_api)
    assert cards["session:web-sid"]["task"] == own
    assert cards["session:web-sid"]["shared"] and not cards["session:web-sid"].get("more")
    assert cards[f"task:{tid}"]["column"] == WORK
    assert cards[f"task:{review}"]["column"] == REVIEW
    status = json.loads(tasks.as_json(conn, now))
    assert {r["id"]: r["shown_state"] for r in status["open"]} == {tid: "working", review: "review", own: "waiting-user"}
    assert data["counts"] == status["counts"]
    assert {int(r["id"]): r["place"] for r in _rows(browser_api, "tasks")} == {
        tid: "working", review: "to-review", own: "waiting-user"}
    with conn:
        root = _handoff(conn, tid, "web-sid", "Check the build", now - 100)
        reply = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="desk",
                             reply_to=root, body="Start the next build?", now=now - 40)
    waittab.mark(conn, "web-sid", lanes.REPLY_REASON, now - 40, move=False, reply_id=reply)
    data, cards = _board(browser_api)
    assert cards["session:web-sid"]["task"] == tid
    assert cards["session:web-sid"]["chores"][0]["task"] == own
    assert data["counts"]["waiting-user"] == 2
    assert data["counts"] == json.loads(tasks.as_json(conn, now))["counts"]
    assert {int(r["id"]): r["place"] for r in _rows(browser_api, "tasks")} == {
        tid: "waiting-user", review: "to-review", own: "waiting-user"}


def test_web_and_cli_agree_on_review_after_a_turn_and_on_completion(browser_api, seeded):
    conn, tid = seeded
    now = time.time()
    with conn:
        _turn(conn, "web-sid", now - 600, now - 150)
        _pr(conn, "web-sid", 22, now - 20)
    status = json.loads(tasks.as_json(conn, now))
    assert status["open"][0]["shown_state"] == "review"
    assert status["counts"] == _board(browser_api)[0]["counts"]
    with conn:
        tasks.update(conn, tid, now, state="done")
    status = json.loads(tasks.as_json(conn, now))
    assert status["counts"] == _board(browser_api)[0]["counts"]
    assert status["counts"]["open"] == 0 and status["counts"]["done"] == 1
    assert _board(browser_api)[1]["session:web-sid"]["completed"] == "done"


def test_a_message_that_nobody_has_read_starts_no_work(browser_api, seeded):
    """A word to one that stood still for six hours turned it green at once, and the numbers of all pages with it."""
    conn, tid = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "stands", now, "stands")
        _turn(conn, "stands", now - 900, now - 800)
        task = tasks.add(conn, "Work", now, owner="stands")
        mid = mailbox.send(conn, kind="event", sender="user", to_type="session", to_value="stands", body="Go on", now=now - 5)

    def seen():
        row = next(row for row in json.loads(browser_api("/api/tasks")[2])["rows"] if row["id"] == str(task))
        session = next(row for row in json.loads(browser_api("/api/sessions")[2])["rows"] if row["id"] == "stands")
        return row["place"], session["tone"]
    assert seen() == ("idle", "halt")
    with conn:
        mailbox.mark_delivered(conn, [mid], "stands", "hook-inject", time.time())
        _turn(conn, "stands", time.time(), None)
    assert seen() == ("working", "ok")


def test_a_goal_lead_sums_up_its_agents(browser_api, seeded):
    conn, tid = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "lead", now, "Lead")
        _turn(conn, "lead", now - 900, now - 800)
        lead = tasks.add(conn, "[goal #ship] Lead the launch", now, owner="lead")
        goals.add(conn, "ship", "Ship it", "2099-06-09", ["Ready"], now)
        goals.register_orchestrator(conn, "ship", "lead", now)
        for task in (tid, lead):
            tags.add_task(conn, task, ["ship"], now, "manual")
        _open_wait(conn, "web-sid", now)
    data, cards = _board(browser_api)
    card = cards["session:lead"]
    assert (card["column"], card["status"], card["title"]) == (WORK, "crew", "Lead the launch")
    assert card["lead"] == "ship" and card["crew"] == {"total": 1, "asking": 1}
    assert cards["session:web-sid"]["goals"] == ["ship"] and "goal:ship" not in cards and data["goals"] == ["ship"]
    with conn:  # its worker finishes: the lead has stopped with its own work still open
        conn.execute("UPDATE session_wait SET cleared_at=?", (now,))
        tasks.update(conn, tid, now, state="done")
    card = _board(browser_api)[1]["session:lead"]
    assert card["status"] == "stopped" and "crew" not in card
    with conn:  # the lead ends: its own work can be handed out again, and says so once
        conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id='lead'", (now,))
    cards = _board(browser_api)[1]
    assert cards[f"task:{lead}"]["column"] == BACKLOG and "goal:ship" not in cards


def test_open_pull_requests_of_a_closed_session_stay_until_their_state_is_stale(browser_api, seeded):
    conn, tid = seeded
    now = time.time()
    with conn:
        early = tasks.add(conn, "Work that opened the pull request", now - 9000, owner="web-sid", state="done")
        tasks.update(conn, tid, now, state="done")
        conn.execute("UPDATE task SET created_at=? WHERE id=?", (now - 100, tid))
        conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id='web-sid'", (now,))
        _pr(conn, "web-sid", 8, now - 5000)
        _claude_session(conn, "old", now, "Old")
        conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id='old'", (now,))
        _pr(conn, "old", 9, now - 20 * 86400)
        goals.add(conn, "ship", "Ship it", "2099-06-09", ["Ready"], now)
        tags.add_task(conn, early, ["ship"], now, "manual")
    cards = _board(browser_api)[1]
    assert cards["session:web-sid"]["column"] == REVIEW and cards["session:web-sid"]["task"] == early
    assert cards["session:web-sid"]["goals"] == ["ship"]
    assert cards[f"task:{tid}"]["column"] == DONE and "session:old" not in cards


def test_done_keeps_a_whole_day(browser_api, seeded):
    conn, _ = seeded
    now = time.time()
    with conn:
        ids = [tasks.add(conn, f"Job {n}", now - n, state="failed" if n == 3 else "done") for n in range(9)]
        old = tasks.add(conn, "Yesterday", now - 90000, state="done")
    data, cards = _board(browser_api)
    done = [card for card in data["cards"] if card["column"] == DONE]
    assert [card["id"] for card in done] == [f"task:{n}" for n in ids] and f"task:{old}" not in cards
    assert done[3]["status"] == "failed"
    assert len(tasks.board(conn, now)[1]) == tasks.RECENT_DONE_MAX


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_question_text_reaches_only_the_operator_browser(browser_api, seeded):
    conn, tid = seeded
    now = time.time()
    with conn:
        handoff = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="web-sid", body="Do it", now=now - 20)
        conn.execute("UPDATE task SET handoff_id=? WHERE id=?", (handoff, tid))
        conn.execute("INSERT INTO assignment(task_id,epoch,session_id,handoff_id,assigned_at,verified_dispatcher_handoff_id) "
                     "VALUES(?,1,'web-sid',?,?,?) ON CONFLICT DO UPDATE SET handoff_id=excluded.handoff_id, "
                     "verified_dispatcher_handoff_id=excluded.verified_dispatcher_handoff_id", (tid, handoff, now - 20, handoff))
        reply = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="disp", reply_to=handoff,
                             body="SECRET_QUESTION shall I continue?", now=now - 10)
    waittab.mark(conn, "web-sid", lanes.REPLY_REASON, now, move=False, reply_id=reply)
    key = {"X-Stoner-Operator": browser_api.server.operator}
    personal = _board(browser_api, **key)[1]["session:web-sid"]["requests"][0]
    assert personal["question"] == "SECRET_QUESTION shall I continue?" and personal["reason"].startswith("SECRET_QUESTION")
    for _ in range(2):  # the shared cache never keeps the personal copy
        assert b"SECRET_QUESTION" not in browser_api("/api/board", operator=False)[2]
    with conn:
        other = tasks.add(conn, "Unrelated review", now, owner="web-sid", state="review")
    data, cards = _board(browser_api)
    assert cards["session:web-sid"]["task"] == tid and data["counts"]["waiting-user"] == 1
    assert cards[f"task:{other}"]["column"] == REVIEW
    row = next(row for row in _rows(browser_api, "tasks") if row["id"] == str(other))
    assert row["place"] == "to-review" and "ask" not in row


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_what_an_agent_said_before_it_asked_reaches_only_the_operator_browser(browser_api, seeded):
    conn, _ = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "asking", now)
        conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,state,created_at) "
                     "VALUES('t-1','asking','permission','Bash','git push','sent',?)", (now - 30,))
    folder = Path(os.environ["HOME"]) / ".claude/projects/unit"
    folder.mkdir(parents=True)
    top_history._paths.clear()

    def write(*rows):
        (folder / "asking.jsonl").write_text("".join(json.dumps({
            "sessionId": "asking", "timestamp": "2026-12-10T05:03:00Z", "type": role, "message": {"role": role, "content": text}}) + "\n"
            for role, text in rows))

    def says(**headers):
        return _board(browser_api, **headers)[1]["session:asking"]["requests"][0].get("says")

    key = {"X-Stoner-Operator": browser_api.server.operator}
    write(("user", "Fix it"), ("assistant", "SECRET_WORDS I fixed it."))
    assert says(**key) == "SECRET_WORDS I fixed it."
    assert says(operator=False) is None
    write(("assistant", "About the work before."), ("user", "Now something else"))
    assert says(**key) is None  # nothing said about this request yet
    write(("assistant", "First sentence. " + "word " * 40 + "end. It cannot be undone."))
    assert says(**key).startswith("… ") and says(**key).endswith("It cannot be undone.")  # the end is what matters
    write(("assistant", "SECRET_WORDS again"))
    with conn:
        conn.execute("INSERT INTO session_guard(session_id,peer,since) VALUES('asking','x',?)", (now,))
    assert says(**key) is None


def test_a_stopped_agent_shows_whether_it_read_the_last_message(browser_api, seeded):
    conn, _ = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "idle", now)
        tasks.add(conn, "Idle work", now, owner="idle")
        _turn(conn, "idle", now - 4000, now - 3600)

    def card():
        return _board(browser_api)[1]["session:idle"]

    def message(ago, read=None):
        with conn:
            mid = mailbox.send(conn, kind="event", sender="user", to_type="session", to_value="idle", body="Go on", now=now - ago)
            if read:
                conn.execute("INSERT INTO delivery(message_id,session_id,adapter,status,delivered_at) VALUES(?,'idle','hook-inject','delivered',?)", (mid, now))

    assert card()["status"] == "stopped" and "sent" not in card()
    message(5000)  # from before it stopped
    assert "sent" not in card()
    message(1200)
    assert card()["status"] == "stopped" and card()["sent"]["read"] is False  # too long: the user has to look
    message(60)
    assert card()["status"] == "unread" and card()["since"] == pytest.approx(now - 60)
    message(30, read=True)
    assert card()["status"] == "stopped" and card()["sent"]["read"] is True


def test_board_needs_the_token_and_changes_nothing(browser_api, seeded):
    conn, _ = seeded
    assert browser_api("/api/board", token=False)[0] == 401
    assert browser_api("/api/board", method="POST", same_origin=True, payload={})[0] == 405
    before = conn.total_changes, conn.execute("PRAGMA data_version").fetchone()
    data, _ = _board(browser_api)
    assert browser_api(f"/api/board?since={data['revision']}")[0] == 204
    assert (conn.total_changes, conn.execute("PRAGMA data_version").fetchone()) == before


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_temporary_codex_thread_has_one_card(browser_api, seeded):
    from stoner.top_codex import Thread
    owner = browser_api.server.codex = Thread("/r/web", lambda frame: None)
    owner.thread = "thread-1"
    assert _board(browser_api)[1]["codex:thread-1"]["column"] == WORK
    owner.pending["a"] = {"id": "a", "kind": "permission", "tool": "", "summary": "Command: ls", "options": []}
    owner.revision += 1
    data, cards = _board(browser_api)
    assert cards["codex:thread-1"]["column"] == MINE and len(cards["codex:thread-1"]["requests"]) == 1
    assert data["responseCount"] == json.loads(browser_api("/api/responses")[2])["responseCount"] == 1


def _end(conn, sid, now):
    conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id=?", (now, sid))


def _run(conn, rid, sid, now):
    conn.execute("INSERT INTO user_run(id,path,sha256,size,summary,requester,state,created_at,expires_at,announced_at) "
                 "VALUES(?,'/p','x',1,'s',?,'announced',?,?,?)", (rid, sid, now - 50, now + 600, now - 40))


def test_work_of_a_closed_session_has_one_card(browser_api, seeded):
    conn, tid = seeded
    now = time.time()
    with conn:
        _turn(conn, "web-sid", now - 300)  # closed in the middle of a turn
        _pr(conn, "web-sid", 7, now - 200)
        later = tasks.add(conn, "Taken after the pull request", now - 100, owner="web-sid")
        _end(conn, "web-sid", now)
        conn.execute("UPDATE task SET created_at=? WHERE id=?", (now - 900, tid))
        _claude_session(conn, "asked", now, "Asked")
        run = tasks.add(conn, "Deploy the site", now, owner="asked")
        _run(conn, "run1", "asked", now)
        _end(conn, "asked", now)
    cards = _board(browser_api)[1]
    card = cards["session:web-sid"]
    assert (card["column"], card["task"], card["title"], card["agent"]) == (REVIEW, tid, "Visible task", "codex")
    assert "more" not in card and f"task:{tid}" not in cards
    assert (cards[f"task:{later}"]["column"], cards[f"task:{later}"]["status"]) == (BACKLOG, "ended")
    assert (cards["session:asked"]["column"], cards["session:asked"]["title"]) == (MINE, "Deploy the site")
    assert f"task:{run}" not in cards


def test_a_lead_can_hand_out_work_without_a_task(browser_api, seeded):
    conn, _ = seeded
    now = time.time()
    with conn:
        for sid in ("lead", "helper"):
            _claude_session(conn, sid, now, sid)
        _turn(conn, "lead", now - 900, now - 800)
        _turn(conn, "helper", now - 60)
        goals.add(conn, "ship", "Ship it", "2099-06-09", ["Ready"], now)
        goals.register_orchestrator(conn, "ship", "lead", now)
        handoff = mailbox.send(conn, kind="handoff", sender="lead", to_type="session", to_value="helper", body="Part 1", now=now, tags=["ship"])
        conn.execute("UPDATE message SET state='working' WHERE id=?", (handoff,))
    data, cards = _board(browser_api)
    assert (cards["session:helper"]["column"], cards["session:helper"]["status"]) == (WORK, "running")
    assert cards["session:helper"]["goals"] == ["ship"] and cards["session:lead"]["status"] == "crew"
    assert not [card for card in cards.values() if card["status"] == "free"]


def test_a_starting_lead_is_shown_once_until_its_launch_fails(browser_api, seeded):
    conn, _ = seeded
    now = time.time()
    with conn:
        goals.add(conn, "ship", "Ship it", "2099-06-09", ["Ready"], now)
        goals.register_orchestrator(conn, "ship", "new-lead", now)
        lead = tasks.add(conn, "Lead the launch", now, owner="new-lead")
        tags.add_task(conn, lead, ["ship"], now, "manual")
        conn.execute("INSERT INTO spawned_work(session_id,spawned_at,launch_expires_at) VALUES('new-lead',?,?)", (now, now + 60))
    cards = _board(browser_api)[1]
    assert (cards["session:new-lead"]["column"], cards["session:new-lead"]["status"]) == (WORK, "starting")
    assert "goal:ship" not in cards
    with conn:
        conn.execute("UPDATE spawned_work SET launch_expires_at=?", (now - 1,))
    cards = _board(browser_api)[1]
    assert (cards[f"task:{lead}"]["column"], cards[f"task:{lead}"]["status"]) == (BACKLOG, "ended")
    assert "session:new-lead" not in cards and "goal:ship" not in cards


@pytest.mark.parametrize("browser_api", [False, True], indirect=True)
def test_a_waiting_note_is_shown_only_where_the_task_list_shows_it(browser_api, seeded):
    conn, tid = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "disp", now, "Dispatcher")
        conn.execute("INSERT INTO session_role(role,session_id,assigned_at) VALUES('dispatcher','disp',?)", (now,))
        for owner in ("web-sid", "disp"):
            for state in ("waiting-session", "waiting-user"):
                tasks.add(conn, "Job", now, owner=owner, state=state, next_step=f"NOTE_{owner}_{state}")
        _end(conn, "web-sid", now)
    for waiting in (False, True):
        if waiting:
            with conn:
                _open_wait(conn, "disp", now)
        listed, board = (browser_api(f"/api/{view}")[2].decode() for view in ("tasks", "board"))
        for owner in ("web-sid", "disp"):
            for state in ("waiting-session", "waiting-user"):
                note = f"NOTE_{owner}_{state}"
                assert note in listed or note not in board, (note, waiting)


def test_a_pull_request_is_shown_once_while_its_state_is_known(browser_api, seeded):
    conn, _ = seeded
    now = time.time()
    with conn:
        _pr(conn, "web-sid", 7, now - 500)
        _claude_session(conn, "closed", now, "Closed")
        conn.execute("INSERT INTO session_pr VALUES('closed','https://github.com/o/shop/pull/7',?)", (now - 100,))
        _end(conn, "closed", now)
        _claude_session(conn, "long", now, "Opened weeks ago")
        _pr(conn, "long", 9, now - 20 * 86400)
    cards = _board(browser_api)[1]
    assert cards["session:web-sid"]["prs"] and "session:closed" not in cards and cards["session:long"]["status"] == "free"
    with conn:
        conn.execute("UPDATE pull_request SET updated_at=? WHERE number=9", (now,))
    assert _board(browser_api)[1]["session:long"]["column"] == REVIEW


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_temporary_codex_thread_registered_by_its_hooks_keeps_its_work(browser_api, seeded):
    from stoner.top_codex import Thread
    conn, tid = seeded
    owner = browser_api.server.codex = Thread("/r/web", lambda frame: None)
    owner.thread = "web-sid"
    with conn:
        _open_wait(conn, "web-sid", time.time())
    data, cards = _board(browser_api)
    assert "session:web-sid" not in cards and cards[owner.overlay("sessions", "en")[0]["id"]]["task"] == tid
    assert sum(len(card.get("requests", ())) for card in cards.values()) == data["responseCount"] == 1


def test_one_line_status_has_no_empty_fields(browser_api, seeded, monkeypatch, capsys):
    from stoner import top_web
    with seeded[0] as conn:
        _run(conn, "run1", "unknown", time.time())
    dashboard = browser_api.server.dashboard
    monkeypatch.setattr(top_web, "Dashboard", lambda root, interval: dashboard)
    top_web.responses_once(None, 120)
    assert capsys.readouterr().out.splitlines()[-1] == "Run approval · just now"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_a_session_woken_by_an_answer_is_working_and_not_stopped(answered, browser_api):
    """A turn that a message starts has no prompt hook. The list said "working again" while the board said "Stopped"."""
    conn, _, mid, progress, task_row = answered
    assert _board(browser_api)[1]["session:web-sid"]["status"] == "unread"
    now = time.time()
    _deliver(conn, mid, "claude-rewake", at=now - 120)
    with conn:
        conn.execute("UPDATE agent_session SET last_seen_at = ? WHERE session_id = 'web-sid'", (now - 5,))
    card = _board(browser_api)[1]["session:web-sid"]
    assert (card["column"], card["status"]) == (WORK, "running") and abs(card["since"] - (now - 120)) < 1
    assert progress()[0]["stage"] == "working" and task_row()["state"] == "working"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_reading_the_board_keeps_what_was_just_answered(answered, browser_api):
    """Both pages share one cache entry for My responses."""
    *_, progress, _ = answered
    assert len(progress()) == 1
    browser_api.server.dashboard.cache.clear()
    _board(browser_api)
    assert len(progress()) == 1


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_a_prompt_that_is_over_does_not_count_as_another_open_one(browser_api, seeded):
    conn, _ = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "tab-sid", now)
        _open_wait(conn, "tab-sid", now - 50, tool_use_id="B")
        for key in "AB":
            _closed_prompt(conn, now, token=key, command=f"echo {key}", summary=f"echo {key}", danger=None, state="recorded",
                           created_at=now - 50, wait_key=key)
        conn.execute("UPDATE agent_session SET last_seen_at = ? WHERE session_id = 'tab-sid'", (now - 50,))
    note = lambda: next(row["ask"].get("note") for row in _rows(browser_api, "responses") if row["ask"].get("path", "").startswith("/api/sessions/tab-sid"))  # noqa: E731
    assert note() == "tabMany"
    with conn:
        conn.execute("UPDATE remote_ask SET closed_at = ? WHERE token = 'A'", (now,))
    assert note() != "tabMany"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_the_list_says_like_the_board_that_an_approval_waits(browser_api, seeded):
    conn, tid = seeded
    now = time.time()
    with conn:
        _turn(conn, "web-sid", now - 900, now - 600)
        _run(conn, "run1", "web-sid", now)
    card = _board(browser_api)[1]["session:web-sid"]
    assert card["column"] == MINE and card["requests"][0]["ask"]["kind"] == "run"
    row = next(row for row in _rows(browser_api) if row["id"] == str(tid))
    assert row["state"] == "waiting-user" and row["ask"]["note"] == "run" and "run1" in row["ask"]["summary"]
    assert "token" not in row["ask"] and "Run approval" in row["reason"] or "run approval" in row["reason"]
    assert tasks.board(conn, now)[0][0].wait_reason == tasks.RUN_WAIT
    with conn:
        conn.execute("UPDATE user_run SET expires_at=? WHERE id='run1'", (now - 1,))
    assert tasks.board(conn, now)[0][0].shown_state == tasks.IDLE


def test_an_approval_marks_the_work_of_the_session_that_asked(seeded):
    conn, tid = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "before", now)
        conn.execute("UPDATE agent_session SET continued_in='web-sid', ended_at=? WHERE session_id='before'", (now - 500,))
        _run(conn, "run1", "before", now)
    assert tasks.approval_since(conn, "web-sid", now) == pytest.approx(now - 40)
    with conn:  # which of its tasks a dispatcher asks for is not known
        conn.execute("INSERT INTO session_role(session_id, role, assigned_at) VALUES('web-sid', 'dispatcher', ?)", (now,))
    assert tasks.approval_since(conn, "web-sid", now) is None



def test_board_assignment_options_follow_worker_profiles(seeded):
    from stoner import ingress

    conn, _ = seeded
    options = top_board.snapshot(conn, time.time(), [])["assignmentOptions"]
    assert options["models"] == ingress.WORKER_MODELS
    assert all(set(options["efforts"]) == set(levels) for levels in ingress.LAUNCH_EFFORTS.values())

@pytest.mark.parametrize("age,offset,answer,status,result", [
    (1, -1, "y", "waiting", "pending"),
    (599, 0, "y", "waiting", "pending"),
    (600, 0, "y", "waiting", "silent"),
    (599, 1, "y", "running", "given"),
    (600, 60, "y", "waiting", "silent"),
    (600, 61, "y", "running", "given"),
    (1, 0, "n", "stopped", "refused"),
])
def test_answer_feedback_requires_later_activity(seeded, age, offset, answer, status, result):
    from tests.test_top_board_answers import _ask

    conn, _ = seeded
    now = time.time()
    at = now - age
    _ask(conn, "a", "a-1", 1000)
    with conn:
        conn.execute("UPDATE remote_ask SET state='done', answer=?, answered_at=? WHERE token='a-1'", (answer, at))
        conn.execute("UPDATE agent_session SET last_prompt_at=?, last_seen_at=? WHERE session_id='a'", (now - 1200, at + offset))
    card = next(c for c in top_board.snapshot(conn, now, [])["cards"] if c["id"] == "session:a")
    assert (card["column"], card["status"], card["answered"]) == (WORK, status, result)
    assert "requests" not in card
