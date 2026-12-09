import http.client
import json
import os
import sys
import threading
import time

import pytest

from stoner import agents, cli, lanes, mailbox, memo, store, tasks, top, top_web, waittab


@pytest.fixture
def browser_api():
    server = top_web.Server("/r", 5)

    def serve():
        with server:
            server.serve_forever(poll_interval=0.01)

    thread = threading.Thread(target=serve)
    thread.start()

    def get(path, *, token=True, method="GET", **headers):
        if token is not False:
            headers["X-Stoner-Token"] = server.token if token is True else token
        conn = http.client.HTTPConnection(server.host, timeout=3)
        try:
            conn.request(method, path, headers=headers)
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
    assert get("/api/tasks", method="POST")[0] == 501
    assert get("/../../stoner.db")[0] == 404
    status, headers, html = get("/", token=False)
    assert status == 200 and b"dashboard.js" in html
    assert headers["Cache-Control"] == "no-store"
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert "Access-Control-Allow-Origin" not in headers
    assert b"tokyonight" in get("/dashboard.css", token=False)[2]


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
    assert task["cells"][0] == tasks.t(tasks.LABELS[tasks.detail(conn, task_id, time.time()).shown_state])
    assert views["work"]["rows"][0]["cells"][0] == terminal[3].items[0].cells[0][0] == "●"
    assert views["events"]["rows"][0]["links"][0][:2] == ["work", "WEB-1"]
    assert views["messages"]["rows"][0]["cells"][1] == "Untitled"
    assert any("Visible memo" in r["cells"][1] for r in views["memos"]["rows"])
    assert len(views["settings"]["rows"]) == 2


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


@pytest.mark.parametrize("options", [[], ["--tui"]])
def test_terminal_default_and_explicit(monkeypatch, options):
    calls = []
    monkeypatch.setattr(sys, "argv", ["stoner", "top", "--root", "/r", *options])
    monkeypatch.setattr(top, "run", lambda root, interval: calls.append((root, interval)))
    cli.main()
    assert calls == [("/r", 5)]


def test_cli_web_never_opens_writer(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("top --web used a writable connection")

    calls = []
    monkeypatch.setattr(store, "connect", unexpected)
    monkeypatch.setattr(top_web, "run", lambda root, interval: calls.append((root, interval)))
    monkeypatch.setattr(sys, "argv", ["stoner", "top", "--web", "-n", "9"])
    cli.main()
    assert calls == [(None, 9)] and not store.db_path().exists()
    for invalid in ("--tui", "--once", "--keys", "-n0"):
        monkeypatch.setattr(sys, "argv", ["stoner", "top", "--web", invalid])
        with pytest.raises(SystemExit) as error:
            cli.main()
        assert error.value.code == 2
