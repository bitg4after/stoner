import http.client
import json
import os
import sqlite3
import sys
import threading
import time
from datetime import datetime

import pytest

from stoner import agents, cli, lanes, mailbox, memo, store, tags, tasks, top, top_web, top_web_data, waittab


@pytest.fixture
def browser_api(request):
    server = top_web.Server("/r", 5, writable=getattr(request, "param", False))

    def serve():
        with server:
            server.serve_forever(poll_interval=0.01)

    thread = threading.Thread(target=serve)
    thread.start()

    def get(path, *, token=True, method="GET", payload=None, same_origin=False, **headers):
        if token is not False:
            headers["X-Stoner-Token"] = server.token if token is True else token
        if same_origin:
            headers["Origin"] = server.origin
        if payload is not None:
            headers.setdefault("Content-Type", "application/json")
        conn = http.client.HTTPConnection(server.host, timeout=3)
        try:
            conn.request(method, path, headers=headers, body=json.dumps(payload) if payload is not None else None)
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    try:
        yield get
    finally:
        server.shutdown()
        thread.join(timeout=3)


@pytest.fixture
def seeded():
    now = time.time()
    conn = store.connect()
    with conn:
        conn.execute(
            "INSERT INTO agent_session(session_id,agent,pid,started_at,last_seen_at,title) VALUES('web-sid','codex',?,?,?,'Web task')",
            (os.getpid(), now, now),
        )
        conn.execute("INSERT INTO work_unit(id,ticket_key,title,origin,created_at,updated_at) VALUES('WEB-1','WEB-1','Web','ticket',?,?)",
                     (now, now))
        conn.execute("INSERT INTO worktree(path,repo,work_unit_id,tier,last_active_at,first_seen_at,last_seen_at) "
                     "VALUES('/r/web','/r','WEB-1','active',?,?,?)", (now, now, now))
        conn.execute("INSERT INTO session_worktree(session_id,worktree_path,first_seen_at,last_seen_at,worked_at) "
                     "VALUES('web-sid','/r/web',?,?,?)", (now, now, now))
        task_id = tasks.add(conn, "Visible task", now, owner="web-sid", next_step="PRIVATE_NEXT")
        conn.execute("UPDATE task SET note='PRIVATE_REPLY' WHERE id=?", (task_id,))
        conn.execute("INSERT INTO message(id,kind,sender,to_type,to_value,body,state,created_at) "
                     "VALUES('msg','event','external:channel','session','web-sid','PRIVATE_MESSAGE','submitted',?)", (now,))
        conn.execute("INSERT INTO event_log(ts,kind,summary,payload,source,work_unit_id) "
                     """VALUES(?,'notice','PRIVATE_EVENT','{"hidden":"PRIVATE_PAYLOAD"}','listen','WEB-1')""", (now,))
        conn.execute("INSERT INTO memo(body,kind,created_at) VALUES('PRIVATE_APPROVAL','approved',?)", (now,))
        channel_memo = memo.add(conn, "PRIVATE_CHANNEL_MEMO", now=now)
        memo.add(conn, "Visible memo. token=abc_credential_that_must_be_masked", now=now)
        conn.execute("INSERT INTO inbound(channel,external_id,thread_ref,author_id,text,status,message_id,memo_id,received_at) "
                     "VALUES('channel','external','thread','person','PRIVATE_INBOUND','memo','msg',?,?)", (channel_memo, now))
        store.set_setting(conn, "webhook_url", "PRIVATE_CONFIG")
        store.set_setting(conn, "report_palette", "tokyonight")
        store.set_setting(conn, "lang", "en")
    try:
        yield conn, task_id
    finally:
        conn.close()


@pytest.mark.parametrize("show_on_web", [False, True])
def test_web_task_choices_are_opt_in_and_scrubbed(browser_api, seeded, show_on_web):
    conn, task_id = seeded
    now = time.time()
    with conn:
        handoff = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="web-sid",
                               body="PRIVATE_ORIGINAL", now=now - 20)
        conn.execute("UPDATE task SET handoff_id = ? WHERE id = ?", (handoff, task_id))
        reply = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="disp",
                             reply_to=handoff, body="PRIVATE_REPLY?", now=now - 10,
                             choices={"question": "Where next?", "show_on_web": show_on_web, "options": [
                                 {"label": "Keep", "recommended": True, "impact": "token=test_token_to_redact"},
                                 {"label": "Switch"},
                             ]})
    waittab.mark(conn, "web-sid", lanes.REPLY_REASON, now, move=False, reply_id=reply)
    status, _, body = browser_api("/api/tasks")
    assert status == 200, body
    assert b"PRIVATE_" not in body and b"test_token_to_redact" not in body
    row = next(row for row in json.loads(body)["rows"] if row["id"] == str(task_id))
    facts = dict(row["facts"])
    if show_on_web:
        assert facts["Choices"].startswith("Where next?\n1. Keep (recommended)")
        assert facts["Choices"].endswith("\n2. Switch")
    else:
        assert "Choices" not in facts and b"Where next?" not in body


def test_routes_require_token_and_loopback_host(browser_api):
    get = browser_api
    assert get("/api/tasks", token=False)[0] == 401
    assert get("/api/tasks", token="wrong")[0] == 401
    assert get("/api/tasks", Host="other.local")[0] == 403
    assert get("/api/tasks", Origin="http://other.local")[0] == 403
    assert get("/api/tasks", **{"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert get("/", token=False, **{"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"})[0] == 200
    assert get("/api/tasks/1", method="POST")[0] == 403
    assert get("/api/tasks/1", method="POST", same_origin=True, payload={})[0] == 405
    assert get("/../../stoner.db")[0] == 404
    status, headers, html = get("/", token=False)
    assert status == 200 and b"dashboard.js" in html
    assert headers["Cache-Control"] == "no-store"
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert "Access-Control-Allow-Origin" not in headers
    assert b"tokyonight" in get("/dashboard.css", token=False)[2]
    assert b'id="stone"' in html and b'<svg' in html and b'@STONE@' not in html
    assert get("/api/report", token=False)[0] == 401


def test_view_payloads_and_terminal_parity(browser_api, seeded, monkeypatch):
    conn, task_id = seeded
    monkeypatch.setattr(agents, "live_sessions", lambda: agents.LiveSessions({"web-sid": os.getpid()}, {"codex"}))

    def get_view(view):
        status, _, body = browser_api(f"/api/{view}")
        assert status == 200, body
        assert b"PRIVATE_" not in body
        assert b"abc_credential_that_must_be_masked" not in body
        return json.loads(body)

    views = {view: get_view(view) for view in ("tasks", "sessions", "work", "events", "messages", "memos", "settings")}
    assert all(v["lang"] == "en" and v["palette"] == "tokyonight" for v in views.values())
    terminal = top.frame(conn, time.time(), "/r")
    for web_tab, terminal_index in (("sessions", 2), ("work", 3)):
        assert [r["id"] for r in views[web_tab]["rows"]] == [item.ref for item in terminal[terminal_index].items]
    task = next(r for r in views["tasks"]["rows"] if r["id"] == str(task_id))
    assert task["state"] == tasks.detail(conn, task_id, time.time()).shown_state
    assert task["cells"][0] == tasks.t(tasks.LABELS[task["state"]])
    assert task["cells"][0] not in task["filters"]
    assert views["work"]["rows"][0]["cells"][0] == terminal[3].items[0].cells[0][0] == "●"
    assert views["events"]["rows"][0]["links"][0][:2] == ["work", "WEB-1"]
    message = views["messages"]["rows"][0]
    assert message["cells"][1] == "User message" and message["audience"] == "user"
    assert message["filters"] == [message["cells"][0]]
    status, _, raw = browser_api("/api/report")
    assert status == 200 and b"PRIVATE_" not in raw
    assert [p["title"] for p in json.loads(raw)["periods"]] == ["Today", "This week"]
    assert any("Visible memo" in r["cells"][1] for r in views["memos"]["rows"])
    assert len(views["settings"]["rows"]) == 2


def test_task_related_links_use_structured_references(browser_api, seeded):
    conn, task_id = seeded
    with conn:
        conn.execute("UPDATE task SET source_id = 'msg' WHERE id = ?", (task_id,))
        conn.execute("UPDATE message SET ticket_key='WEB-1', refs=? WHERE id='msg'", (json.dumps([
            "https://github.com/example/web/issues/5",
            "javascript:alert(1)",
            "https://github.com/example/web/pull/2?token=PRIVATE_REF",
        ]),))
        conn.execute("INSERT INTO pull_request(url,repo,number,head,base,state,work_unit_id,first_seen_at,updated_at) "
                     "VALUES('https://github.com/example/web/pull/7','/r',7,'feature/web','main','OPEN','WEB-1',?,?)",
                     (time.time(), time.time()))
        store.set_setting(conn, "jira_url", "https://team.atlassian.net/browse/")
    status, _, body = browser_api("/api/tasks")
    assert status == 200 and b"PRIVATE_REF" not in body
    links = json.loads(body)["rows"][0]["references"]
    assert links == [
        ["Issue #5", "https://github.com/example/web/issues/5"],
        ["WEB-1", "https://team.atlassian.net/browse/WEB-1"],
        ["PR #7", "https://github.com/example/web/pull/7"],
    ]


def test_task_ticket_from_exact_pr_url(browser_api, seeded):
    conn, task_id = seeded
    pr_url = "https://github.com/example/web/pull/909"
    now = time.time()
    with conn:
        conn.execute("UPDATE task SET title='#909 review', next_step=? WHERE id=?", (pr_url, task_id))
        conn.executemany(
            "INSERT INTO pull_request(url,repo,number,head,base,state,work_unit_id,first_seen_at,updated_at) "
            "VALUES(?,?,909,'feature/web','main','OPEN',?,?,?)",
            [(pr_url, "/r", "WEB-1", now, now),
             ("https://github.com/example/other/pull/909", "/other", "OTHER-1", now, now)],
        )
        store.set_setting(conn, "jira_url", "https://team.atlassian.net/browse")
    status, _, body = browser_api("/api/tasks")
    assert status == 200
    assert json.loads(body)["rows"][0]["references"] == [
        ["PR #909", pr_url], ["WEB-1", "https://team.atlassian.net/browse/WEB-1"],
    ]


def test_task_prompt_links_hide_text_and_reject_unrelated_prompts(browser_api, seeded):
    conn, task_id = seeded
    slack = "https://team.slack.com/archives/C1234/p1234567890123456"
    doc = "https://docs.google.com/document/d/document-id/edit"
    unlinked = "https://team.slack.com/archives/C1234/p9999999999012345"
    now = time.time()
    with conn:
        conn.execute("INSERT INTO session_role(role,session_id,assigned_at) VALUES('dispatcher','web-sid',?)", (now,))
        conn.executemany("INSERT INTO terminal_prompt(id,session_id,text,at) VALUES(?,?,?,?)", [
            ("prompt", "web-sid", f"PRIVATE_TERMINAL {doc}?token=PRIVATE_DOC#heading", now),
            ("other", "other-sid", f"PRIVATE_OTHER {unlinked}", now),
        ])
        conn.execute("UPDATE inbound SET status='routed' WHERE message_id='msg'")
        conn.execute("UPDATE message SET body=? WHERE id='msg'", (
            f"PRIVATE_PROMPT <{slack}?thread_ts=1234567890.000001&cid=C1234&token=PRIVATE_QUERY|context>",
        ))
        conn.execute(
            "INSERT INTO message(id,kind,sender,to_type,to_value,body,refs,state,created_at) "
            "VALUES('job','handoff','web-sid','session','web-sid','PRIVATE_HANDOFF',?,'accepted',?)",
            (json.dumps(["#prompt", "#other"]), now),
        )
        conn.execute("UPDATE task SET source_id='msg', handoff_id='job' WHERE id=?", (task_id,))
    status, _, body = browser_api("/api/tasks")
    assert status == 200 and b"PRIVATE_" not in body and unlinked.encode() not in body
    assert json.loads(body)["rows"][0]["references"] == [
        ["Slack message", slack + "?thread_ts=1234567890.000001&cid=C1234"],
        ["Google document", doc],
    ]
    dashboard = top_web.Dashboard("/r", 5)
    try:
        dashboard.get("tasks", "")
        for sql in ("SELECT text FROM inbound", "SELECT body FROM message", "SELECT text FROM terminal_prompt"):
            with pytest.raises(sqlite3.DatabaseError, match="prohibited"):
                dashboard.conn.execute(sql)
    finally:
        dashboard.close()


def test_report_counts_day_and_week_on_readonly_db():
    now = datetime(2026, 12, 9, 12).timestamp()
    conn = store.connect()
    try:
        with conn:
            conn.executemany(
                "INSERT INTO event_log(ts,kind,summary,source) VALUES(?,'pr_merged','Preview',?)",
                [(now - 3600, "sync"), (now - 86400, "sync"), (now - 3600, "backfill"), (now - 7 * 86400, "sync")],
            )
    finally:
        conn.close()
    dashboard = top_web.Dashboard("/r", 5)
    try:
        daily, weekly = dashboard.get("report", "")["periods"]
        assert daily["dates"] == "2026-12-09"
        assert weekly["dates"] == "2026-12-07 ~ 2026-12-13"
        label = top_web_data.t("PR 머지")
        assert (dict(daily["metrics"])[label], dict(weekly["metrics"])[label]) == (1, 2)
        assert dashboard.conn.execute("PRAGMA query_only").fetchone()[0] == 1
    finally:
        dashboard.close()


def test_shared_cache_and_database_writes(browser_api, seeded):
    conn, task_id = seeded
    get = browser_api
    first = json.loads(get("/api/tasks")[2])
    assert json.loads(get("/api/tasks")[2]) == first
    assert get(f'/api/tasks?since={first["revision"]}')[0] == 204
    with conn:
        conn.execute("UPDATE task SET title='New title' WHERE id=?", (task_id,))
    status, _, body = get(f'/api/tasks?since={first["revision"]}')
    assert status == 200
    changed = json.loads(body)
    assert changed["revision"] != first["revision"]
    assert changed["rows"][0]["cells"][2] == "New title"


def test_reevaluates_without_a_sqlite_commit(seeded, monkeypatch):
    conn, _ = seeded
    clock = [100.0]
    monkeypatch.setattr(top_web.time, "monotonic", lambda: clock[0])
    alive = {"web-sid": os.getpid()}
    monkeypatch.setattr(agents, "live_sessions", lambda: agents.LiveSessions(alive, {"codex"}))
    dashboard = top_web.Dashboard("/r", 5)
    try:
        first = dashboard.get("sessions", "")
        assert first["rows"]
        alive.clear()
        clock[0] += 5
        assert dashboard.get("sessions", first["revision"]) is None
        clock[0] += 10
        assert not dashboard.get("sessions", first["revision"])["rows"]
        assert not dashboard.conn.in_transaction
    finally:
        dashboard.close()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION


@pytest.mark.parametrize("schema_offset", [-1, 1])
def test_missing_and_old_db_stay_untouched(browser_api, schema_offset):
    path = store.db_path()
    assert json.loads(browser_api("/api/tasks")[2]) == {"error": "missing"}
    assert not path.exists()
    conn = store.connect()
    try:
        old_schema = store.SCHEMA_VERSION + schema_offset
        conn.execute(f"PRAGMA user_version={old_schema}")
        assert json.loads(browser_api("/api/tasks")[2]) == {"error": "schema"}
        assert conn.execute("PRAGMA user_version").fetchone()[0] == old_schema
    finally:
        conn.close()


def test_terminal_explicit(monkeypatch):
    calls = []
    monkeypatch.setattr(sys, "argv", ["stoner", "top", "--root", "/r", "--tui"])
    monkeypatch.setattr(top, "run", lambda root, interval: calls.append((root, interval)))
    cli.main()
    assert calls == [("/r", 5)]
    monkeypatch.setattr(top, "once", lambda root, cols: calls.append((root, cols)))
    monkeypatch.setattr(sys, "argv", ["stoner", "top", "--root", "/r", "--once", "--cols", "90"])
    cli.main()
    assert calls[-1] == ("/r", 90)


def test_cli_web_never_opens_writer(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("top --web used a writable connection")

    calls = []
    monkeypatch.setattr(store, "connect", unexpected)
    monkeypatch.setattr(top_web, "run", lambda root, interval, *, writable=False: calls.append((root, interval, writable)))
    monkeypatch.setattr(sys, "argv", ["stoner", "top", "--web", "-n", "9"])
    cli.main()
    monkeypatch.setattr(sys, "argv", ["stoner", "top"])
    cli.main()
    monkeypatch.setattr(sys, "argv", ["stoner", "top", "--write"])
    cli.main()
    assert calls == [(None, 9, False), (None, 5, False), (None, 5, True)] and not store.db_path().exists()
    for invalid in ("--tui", "--once", "--keys", "-n0"):
        monkeypatch.setattr(sys, "argv", ["stoner", "top", "--web", invalid])
        with pytest.raises(SystemExit) as error:
            cli.main()
        assert error.value.code == 2


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_web_write_routes_and_stale_edits(browser_api, seeded):
    conn, task_id = seeded

    def get(view):
        status, _, raw = browser_api(f"/api/{view}")
        assert status == 200, raw
        return json.loads(raw)["rows"]

    def post(path, body, **kwargs):
        status, _, raw = browser_api(f"/api/{path}", method="POST", same_origin=True, payload=body, **kwargs)
        return status, json.loads(raw)

    now = time.time()
    with conn:
        tags.define(conn, "before", "Tag before editing", now, by=None)
        tags.define(conn, "after", "Tag after editing", now, by=None)
        tags.add_task(conn, task_id, ["before"], now, "test")
    task_path = f"tasks/{task_id}"
    row = get("tasks")[0]
    version = row["edit"]["version"]
    change = {"version": version, "tags": ["after"]}
    assert post(task_path, change, token=False)[0] == 401
    assert browser_api(f"/api/{task_path}", method="POST", payload=change, Origin="http://other.test")[0] == 403
    assert post(task_path, {"version": version, "state": "done"})[0] == 400
    assert post(task_path, {"version": version, "tags": ["not-defined"]})[0] == 400
    assert post(task_path, change)[0] == 200
    assert tasks.get(conn, task_id).state == "working"
    assert post(task_path, change) == (409, {"error": "conflict"})
    assert get("tasks")[0]["filters"] == ["#after"]
    assert post(task_path, {"version": ["after"], "tags": []})[0] == 200

    status, new_memo = post("memos", {"title": "A clear title", "body": "Longer memo text"})
    assert status == 200
    row = next(row for row in get("memos") if row["id"] == new_memo["id"])
    assert row["cells"][1] == "A clear title"
    assert row["edit"]["body"] == "Longer memo text"
    assert row["facts"][0][1] == "Longer memo text"
    assert post(f'memos/{new_memo["id"]}', {"title": "New title", "body": "Changed", "version": row["edit"]["version"]})[0] == 200
    assert memo.get(conn, int(new_memo["id"])).body == "New title\n\nChanged"
    for mid, version in conn.execute("SELECT id, created_at FROM memo WHERE body LIKE 'PRIVATE_%'"):
        assert post(f"memos/{mid}", {"title": "Overwrite", "body": "Overwrite", "version": version})[0] == 403

    payload = {"to": "web-sid", "subject": "Review", "body": "Please review"}
    assert post("messages", {**payload, "to": "channel:slack"})[0] == 404
    request = {"X-Stoner-Request": "11111111-1111-4111-8111-111111111111"}
    status, sent = post("messages", payload, **request)
    assert status == 200
    assert post("messages", payload, **request) == (200, sent)
    assert post("messages", {**payload, "body": "Different"}, **request)[0] == 409
    assert conn.execute("SELECT sender,to_type,to_value,subject,body FROM message WHERE id=?", (sent["id"],)).fetchone() == (
        "user", "session", "web-sid", "Review", "Please review"
    )

    palette = {"key": "report_palette", "value": "sage", "version": "tokyonight"}
    assert post("settings", {**palette, "key": "webhook_url"})[0] == 400
    assert post("settings", palette)[0] == 200
    assert post("settings", palette)[0] == 409
    assert store.get_setting(conn, "report_palette", "") == "sage"


def test_session_and_work_control_navigation(browser_api, seeded, monkeypatch):
    conn, _ = seeded
    monkeypatch.setattr(agents, "live_sessions", lambda: agents.LiveSessions({"web-sid": os.getpid()}, {"codex"}))
    url = "https://github.com/example/web/pull/7"
    now = time.time()
    with conn:
        store.set_setting(conn, "jira_url", "https://team.atlassian.net/browse")
        conn.execute(
            "INSERT INTO pull_request(url,repo,number,head,base,state,work_unit_id,first_seen_at,updated_at) "
            "VALUES(?,'/r',7,'feature/web','main','OPEN','WEB-1',?,?)", (url, now, now),
        )
        conn.execute("INSERT INTO session_pr VALUES('web-sid',?,?)", (url, now))
    for view, other, key in (("sessions", "work", "WEB-1"), ("work", "sessions", "web-sid")):
        status, _, raw = browser_api(f"/api/{view}")
        assert status == 200, raw
        row = json.loads(raw)["rows"][0]
        assert ["WEB-1", "https://team.atlassian.net/browse/WEB-1"] in row["references"]
        assert ["PR #7", url] in row["references"]
        assert row["links"][0][:2] == [other, key]


def test_event_links_to_historical_task_session_and_work(browser_api, seeded):
    conn, _ = seeded
    now = time.time()
    with conn:
        old_task = tasks.add(conn, "Historical task", now - 3 * 86400, owner="web-sid", state="done")
        conn.execute("UPDATE agent_session SET ended_at = ? WHERE session_id = 'web-sid'", (now,))
        conn.execute(
            "INSERT INTO event_log(ts,kind,summary,work_unit_id,payload,source) "
            "VALUES(?,'notice','PRIVATE_CONTEXT','WEB-1',?,'listen')",
            (now, json.dumps({"task_id": old_task, "other": "PRIVATE_CONTEXT"})),
        )
    status, _, raw = browser_api("/api/events")
    assert status == 200 and b"PRIVATE_CONTEXT" not in raw
    event = json.loads(raw)["rows"][0]
    assert [link[:2] for link in event["links"]] == [["work", "WEB-1"], ["tasks", str(old_task)], ["sessions", "web-sid"]]
    assert str(old_task) not in {row["id"] for row in json.loads(browser_api("/api/tasks")[2])["rows"]}
    assert browser_api(f"/api/linked/tasks/{old_task}", token=False)[0] == 401
    for path, ref in ((f"/api/linked/tasks/{old_task}", str(old_task)), ("/api/linked/sessions/web-sid", "web-sid"),
                      ("/api/linked/work/WEB-1", "WEB-1")):
        status, _, raw = browser_api(path)
        assert status == 200
        assert json.loads(raw)["id"] == ref


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_recipient_picker_gets_full_live_session_title(browser_api, seeded, monkeypatch):
    conn, _ = seeded
    full = "A long session title with a distinctive search term at the end"
    monkeypatch.setattr(agents, "live_sessions", lambda: agents.LiveSessions({"web-sid": os.getpid()}, {"codex"}))
    with conn:
        conn.execute("UPDATE agent_session SET title = ? WHERE session_id = 'web-sid'", (full,))
        conn.execute("INSERT INTO session_role(role,session_id,assigned_at) VALUES('dispatcher','web-sid',?)", (time.time(),))
    assert browser_api("/api/recipients", token=False)[0] == 401
    status, _, raw = browser_api("/api/recipients")
    assert status == 200
    assert json.loads(raw)["rows"] == [{"id": "web-sid", "title": full, "agent": "codex", "role": "dispatcher"}]


def test_message_reply_inherits_the_explicit_topic(browser_api, seeded):
    conn, _ = seeded
    with conn:
        conn.execute("UPDATE message SET subject='Review the query' WHERE id='msg'")
        conn.execute(
            "INSERT INTO message(id,kind,sender,to_type,to_value,body,reply_to,state,created_at) "
            "VALUES('web-reply','reply','web-sid','session','web-sid','PRIVATE_BODY','msg','open',?)", (time.time(),),
        )
    status, _, body = browser_api("/api/messages")
    assert status == 200 and b"PRIVATE_BODY" not in body
    row = next(row for row in json.loads(body)["rows"] if row["id"] == "web-reply")
    assert row["cells"][1] == "Reply · Review the query"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_readonly_database_error_is_specific_in_write_mode(browser_api, monkeypatch):
    def denied(_path, _payload):
        with sqlite3.connect(":memory:") as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("CREATE TABLE probe (id INTEGER)")

    monkeypatch.setattr(top_web.top_web_write, "save", denied)
    code, _, body = browser_api("/api/messages", method="POST", same_origin=True, payload={"body": "test"})
    assert code == 403
    assert json.loads(body) == {"error": "writeDenied"}


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_weekly_report_requires_confirmation_and_sends_the_preview_once(browser_api, seeded, monkeypatch):
    from stoner import digest

    sent = []
    monkeypatch.setenv("STONER_SLACK_WEBHOOK", "https://example.invalid/slack")
    monkeypatch.setattr(digest, "post_slack", lambda _conn, _data, text: sent.append(text))

    def post(path, payload, **kwargs):
        status, _, body = browser_api(path, method="POST", payload=payload, **kwargs)
        return status, json.loads(body)

    def wait_for(path, pending):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            status, _, body = browser_api(path)
            assert status == 200, body
            result = json.loads(body)
            if result["state"] != pending:
                return result
            time.sleep(0.02)
        pytest.fail(f"Report still {pending}")

    preview_path = "/api/report/weekly/preview"
    assert post(preview_path, {"summarize": False}, same_origin=True, token=False)[0] == 401
    assert post(preview_path, {"summarize": False}, same_origin=True, Host="example.invalid")[0] == 403
    assert post(preview_path, {"summarize": False}, Origin="https://example.invalid")[0] == 403
    assert post(preview_path, {"summarize": False})[0] == 403
    status, draft = post(preview_path, {"summarize": False}, same_origin=True)
    assert status == 200, draft
    path = "/api/report/weekly/" + draft["id"]
    ready = wait_for(path, "generating")
    assert ready["state"] == "ready", ready
    assert ready["text"]
    assert all(value not in ready["text"] for value in (
        "PRIVATE_APPROVAL", "PRIVATE_CHANNEL_MEMO", "PRIVATE_MESSAGE", "PRIVATE_INBOUND", "PRIVATE_REPLY",
    ))
    assert "abc_credential_that_must_be_masked" not in ready["text"]
    assert not sent
    for payload in ({}, {"confirm": False}, {"confirm": 1}):
        assert post(path + "/publish", payload, same_origin=True)[0] == 400
    assert post(path + "/publish", {"confirm": True}, same_origin=True, token=False)[0] == 401
    assert post(path + "/publish", {"confirm": True}, same_origin=True, Host="example.invalid")[0] == 403
    assert not sent
    for _ in range(2):
        assert post(path + "/publish", {"confirm": True}, same_origin=True)[0] == 200
    assert wait_for(path, "sending")["state"] == "published"
    assert sent == [ready["text"]]

    def fail(_conn, _data, _text):
        raise SystemExit("PRIVATE_WEBHOOK")

    monkeypatch.setattr(digest, "post_slack", fail)
    status, draft = post(preview_path, {"summarize": False}, same_origin=True)
    assert status == 200, draft
    path = "/api/report/weekly/" + draft["id"]
    assert wait_for(path, "generating")["state"] == "ready"
    assert post(path + "/publish", {"confirm": True}, same_origin=True)[0] == 200
    failed = wait_for(path, "sending")
    assert failed["state"] == "failed"
    assert failed["error"] == "reportSlackFailed"


def test_weekly_report_preview_is_readonly_without_opt_in(browser_api, seeded):
    status, _, _ = browser_api("/api/report/weekly/preview", method="POST",
                               payload={"summarize": False}, same_origin=True)
    assert status == 405


def test_weekly_report_summary_uses_an_approved_command(seeded, monkeypatch):
    from stoner import top_web_report, worklog

    conn, _ = seeded
    monkeypatch.delenv("STONER_SUMMARIZER", raising=False)
    store.init_approvals(conn)
    with conn:
        store.set_setting(conn, "summarizer", "fake-summary")
    with pytest.raises(top_web_report.Rejected) as exc:
        top_web_report._build(True)
    assert exc.value.code == "reportSummaryUnapproved"

    with conn:
        store.approve_setting(conn, "summarizer")
    called = []

    def summarize(data, command):
        called.append((data["kind"], command))
        return False

    monkeypatch.setattr(worklog, "summarize", summarize)
    text, warning = top_web_report._build(True)
    assert (text, warning) == (top_web_report._build(False)[0], "reportSummaryFailed")
    assert called == [("weekly", "fake-summary")]
