import contextlib
import http.client
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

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

    def get(path, *, token=True, method="GET", payload=None, same_origin=False, operator=True, **headers):
        """operator=False: 운영자 키가 없는 브라우저 (제어 파일의 token 만 아는 쪽)."""
        if operator and token is True and server.operator:
            headers.setdefault("X-Stoner-Operator", server.operator)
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

    get.server = server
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
    # The list shows why the row waits right under the title; the question only when it may be shown.
    assert row["reason"] and row["quiet"] is False
    assert ("Where next?" in row["reason"]) is bool(show_on_web)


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
    from stoner import digest
    # 돌 파비콘: 기본 색으로 시작하고 JS 가 팔레트 색으로 다시 칠함 (data: SVG 라 img-src data: 필요)
    assert f'id="favicon" rel="icon" type="image/svg+xml" href="{digest.FAVICON}"'.encode() in html
    assert "img-src data:" in headers["Content-Security-Policy"]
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
    assert len(task["cells"]) == len(views["tasks"]["columns"]) == 5
    assert "Last activity" in dict(task["facts"])
    assert views["work"]["rows"][0]["cells"][0] == terminal[3].items[0].cells[0][0] == "●"
    assert views["events"]["rows"][0]["links"][0][:2] == ["work", "WEB-1"]
    message = views["messages"]["rows"][0]
    assert message["cells"][1] == "User message" and message["audience"] == "user"
    assert message["filters"] == [message["cells"][0]]
    status, _, raw = browser_api("/api/report")
    assert status == 200 and b"PRIVATE_" not in raw
    assert [p["title"] for p in json.loads(raw)["periods"]] == ["Today", "This week"]
    assert any("Visible memo" in r["cells"][1] for r in views["memos"]["rows"])
    settings = views["settings"]["rows"]
    from stoner import cli, top_config
    ids = [row["id"] for row in settings]
    assert ids[:2] == ["language", "palette"] and len(ids) == len(set(ids))
    assert set(ids[2:]) == set(cli.CONFIG_KEYS) - {*top_config.HIDDEN, "report_palette"}
    assert all(len(row["cells"]) == len(views["settings"]["columns"]) == 3 for row in settings)
    # 핵심 설정(표시 언어·리포트 색상·root)은 위에 섹션 없이, 나머지는 주제 섹션으로
    assert [row["id"] for row in settings if not row.get("section")] == ["language", "palette", *top_config.CORE]
    assert all(row.get("section") for row in settings[2 + len(top_config.CORE):])
    assert all("edit" not in row for row in settings)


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


def test_report_counts_day_and_week_on_readonly_db(monkeypatch):
    now = datetime(2026, 12, 9, 12).timestamp()
    monkeypatch.setattr(top_web.time, "time", lambda: now)
    conn = store.connect()
    try:
        with conn:
            conn.executemany(
                "INSERT INTO event_log(ts,kind,summary,source) VALUES(?,'pr_merged','Preview',?)",
                [(now - 3600, "sync"), (now - 86400, "sync"), (now - 3600, "backfill"), (now - 7 * 86400, "sync")],
            )
            conn.executemany("INSERT INTO agent_session(session_id,agent,started_at,last_seen_at) VALUES(?,'claude',?,?)",
                             [("today", now - 9 * 86400, now - 60), ("monday", now - 2 * 86400, now - 2 * 86400), ("before", now - 9 * 86400, now - 8 * 86400)])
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
        seen = top_web_data.t("움직인 세션")
        assert (dict(daily["metrics"])[seen], dict(weekly["metrics"])[seen]) == (1, 2)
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
    monkeypatch.setattr(sys, "argv", ["stoner", "top", "--read-only"])
    cli.main()
    assert calls == [(None, 9, True), (None, 5, True), (None, 5, True), (None, 5, False)]
    assert not store.db_path().exists()
    stop_calls = []
    monkeypatch.setattr(top_web, "stop", lambda: stop_calls.append(True))
    monkeypatch.setattr(sys, "argv", ["stoner", "top", "--web-stop"])
    cli.main()
    assert stop_calls == [True]
    for invalid in (("--web", "--tui"), ("--web", "--once"), ("--web", "--keys"), ("--web", "-n0"),
                    ("--write", "--read-only"), ("--read-only", "--tui"), ("--write", "--tui"),
                    ("--web-stop", "--write"), ("--web-stop", "--read-only")):
        monkeypatch.setattr(sys, "argv", ["stoner", "top", *invalid])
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
    conn, task_id = seeded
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
    for view in ("sessions", "work"):
        status, _, raw = browser_api(f"/api/{view}")
        assert status == 200, raw
        row = json.loads(raw)["rows"][0]
        assert ["WEB-1", "https://team.atlassian.net/browse/WEB-1"] in row["references"]
        assert ["PR #7", url] in row["references"]
        if view == "sessions":
            # The session's open task leads; the work unit is already in the references.
            assert row["links"] == [["tasks", str(task_id), f"#{task_id} Visible task"]]
            assert row["cells"][3] == f"#{task_id} Visible task"
        else:
            assert row["links"][0][:2] == ["sessions", "web-sid"]
    with conn:
        store.set_setting(conn, "jira_url", "")
    status, _, raw = browser_api("/api/sessions")
    assert status == 200, raw
    assert json.loads(raw)["rows"][0]["links"][1:] == [["work", "WEB-1", "WEB-1"]]


def test_goal_session_groups_are_read_only_and_keep_private_goal_text_out(browser_api, seeded, monkeypatch):
    from stoner import goals
    conn, tid = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "lead", now, "Untitled")
        for name in ("handbook", "collect", "remove"):
            goals.add(conn, name, "PRIVATE_OBJECTIVE", "2099-06-09", ["PRIVATE_RESULT", "PRIVATE_PLAN"], now)
        goals.check(conn, "handbook", 1, "PRIVATE_PROOF", now)
        goals.register_orchestrator(conn, "handbook", "lead", now)
        goals.register_orchestrator(conn, "collect", "PRIVATE_OLD_OWNER", now)
        goals.close(conn, "remove", "dropped", now)
        tags.add_task(conn, tid, ["handbook"], now, "manual")
        _open_wait(conn, "lead", now)
    live = agents.LiveSessions({"lead": os.getpid(), "web-sid": os.getpid()}, {"claude", "codex"})
    monkeypatch.setattr(agents, "live_sessions", lambda: live)
    status, _, raw = browser_api("/api/sessions")
    assert status == 200 and b"PRIVATE_" not in raw
    data = json.loads(raw)
    assert [r["id"] for r in data["rows"]] == ["lead", "web-sid"]
    assert [g["name"] for g in data["goals"]] == ["collect", "handbook"]
    absent, active = data["goals"]
    assert absent["status"] == "offline" and not absent["owner"]
    assert active == {"name": "handbook", "owner": "lead", "status": "live", "workers": ["web-sid"],
                      "done": 1, "total": 2, "due": "2099-06-09", "open_tasks": 1, "working_tasks": 1}
    leader, worker = data["rows"]
    assert "Goal lead" in leader["filters"] and leader["tone"] == "warn" and leader["session"]["role"] == "goal:handbook"
    assert "Goal worker" in worker["filters"] and worker["session"]["role"] == ""
    assert leader["cells"][2] == "Untitled" and worker["cells"][2] == "Web task"
    assert "message" not in leader and "message" not in worker
    assert "goals" not in json.loads(browser_api("/api/work")[2])


@pytest.mark.parametrize("browser_api", [False, True], indirect=True)
def test_task_list_keeps_goal_badge_while_lead_is_idle(browser_api, seeded):
    from stoner import goals
    conn, tid = seeded
    now = time.time()
    with conn:
        goals.add(conn, "launch", "Ship", "2099-06-09", ["Ready"], now)
        goals.register_orchestrator(conn, "launch", "web-sid", now)
        conn.execute("UPDATE agent_session SET last_prompt_at=?, turn_ended_at=? WHERE session_id='web-sid'",
                     (now - 900, now - 800))
        done = tasks.add(conn, "Previous work", now, owner="web-sid", state="done")
    rows = {row["id"]: row for row in _rows(browser_api)}
    assert rows[str(tid)]["state"] == tasks.IDLE
    assert rows[str(tid)]["goalLead"] == "launch"
    assert "goalLead" not in rows[str(done)]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_goal_shortcut_groups_and_filters_sessions_without_changing_recipient(browser_api, seeded, dispatcher_page):
    from stoner import goals, tasks
    page, expect = dispatcher_page
    conn, tid = seeded
    now = time.time()
    find = page.locator
    with conn:
        _claude_session(conn, "guide", now, "Untitled")
        _claude_session(conn, "plain", now, "Ordinary session")
        for name in ("handbook", "paused", "vacant"):
            goals.add(conn, name, "Private description", "2099-12-01", ["One", "Two"], now)
        goals.register_orchestrator(conn, "handbook", "guide", now)
        goals.register_orchestrator(conn, "paused", "gone", now)
        goals.check(conn, "handbook", 1, "Proof", now)
        tags.add_task(conn, tid, ["handbook"], now, "manual")
        lead_task = tasks.add(conn, "Plan handbook", now, owner="guide")
        conn.execute("UPDATE agent_session SET last_prompt_at=?, turn_ended_at=? WHERE session_id='guide'",
                     (now - 900, now - 800))
        tasks.add(conn, "Done", now, owner="guide", state="done")
    page.reload()
    expect(find("#show-goals")).to_contain_text("3")
    expect(find("#rows .goal-lead")).to_have_count(1)
    badge = find(f'#rows [data-id="{lead_task}"] .goal-lead')
    expect(badge).to_contain_text("#handbook")
    for width in (390, 560, 561, 1000, 1001):
        page.set_viewport_size({"width": width, "height": 760})
        expect(badge).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    server = browser_api.server
    with closing(page.context.browser.new_page(viewport={"width": 320, "height": 760})) as shared:
        shared.goto(f"{server.origin}/#{server.token}")
        row = shared.locator(f'#rows [data-id="{lead_task}"]')
        expect(row.locator(".goal-lead")).to_be_visible()
        expect(row.locator(".row-title")).to_be_visible()
        assert shared.evaluate("document.documentElement.scrollWidth <= innerWidth")
    find("#show-goals").click()
    groups = find("#rows [data-goal]")
    expect(groups).to_have_count(3)
    expect(groups.first).to_contain_text("#handbook")
    expect(groups.first).to_contain_text("1/2")
    expect(groups.first).to_contain_text("2099-12-01")
    expect(groups.first).to_contain_text("Open tasks 1 · Working 1 · Online workers 1")
    expect(groups.nth(1)).to_contain_text("Goal lead offline")
    expect(groups.nth(2)).to_contain_text("Goal lead unassigned")
    expect(find("#rows .row-title")).to_have_count(3)
    expect(find('#rows [data-id="guide"] .goal-role')).to_have_text("Goal lead")
    expect(find('#rows [data-id="web-sid"] .goal-role')).to_contain_text("Worker")
    find("#filter").select_option(label="Goal lead")
    expect(find("#rows .row-title")).to_have_text("Untitled")
    find("#filter").select_option("")
    find("#search").fill("#vacant")
    expect(groups).to_have_count(1)
    expect(find("#rows .row-title")).to_have_count(0)
    expect(find("#empty")).to_be_hidden()
    expect(find("#count")).to_be_hidden()
    find("#search").fill("#handbook")
    expect(find("#rows .row-title")).to_have_count(2)
    for width in (320, 390, 1000, 1001, 1080):
        page.set_viewport_size({"width": width, "height": 760})
        expect(groups.first).to_be_visible()
        summary = find('#rows [data-id="guide"] .session-subtitle')
        expect(summary).to_contain_text(f"#{lead_task} Plan handbook")
        if width <= 1000:
            expect(summary).to_be_visible()
        else:
            expect(summary).to_be_hidden()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert find("#rows .row-title").first.evaluate("n => n.clientWidth >= 60 && n.scrollWidth <= n.clientWidth + 1")
        page.wait_for_function("""() => {
            const cell = document.querySelector('#rows .goal-heading > td');
            return cell.clientWidth >= cell.closest('table').clientWidth - 2;
        }""")
    find('#rows [data-id="guide"] .row-title').click()
    expect(find("#detail-title")).to_contain_text("#handbook")
    find("#reply-body").fill("Lead draft")
    find('#rows [data-id="web-sid"] .row-title').click()
    expect(find("#reply-body")).to_have_value("")
    find('#rows [data-id="guide"] .row-title').click()
    expect(find("#reply-body")).to_have_value("Lead draft")


def test_session_detail_separates_title_tags_and_worktrees(browser_api, seeded):
    conn, _ = seeded
    now = time.time()
    home_worktree = str(Path.home() / "projects/web-feature")
    with conn:
        store.set_setting(conn, "lang", "ko")
        conn.execute("INSERT INTO session_role(role,session_id,assigned_at) VALUES('dispatcher','web-sid',?)", (now,))
        conn.execute("INSERT INTO worktree(path,repo,work_unit_id,tier,last_active_at,first_seen_at,last_seen_at) "
                     "VALUES(?,'web','WEB-1','active',?,?,?)", (home_worktree, now, now, now))
        conn.execute("INSERT INTO session_worktree(session_id,worktree_path,first_seen_at,last_seen_at) "
                     "VALUES('web-sid',?,?,?)", (home_worktree, now, now))
        conn.execute("UPDATE worktree SET repo = 'web' WHERE path = '/r/web'")
        tags.add(conn, "WEB-1", ["release-check", "pr-42", "web"], now)
    code, _, raw = browser_api("/api/linked/sessions/web-sid")
    assert code == 200, raw
    row = json.loads(raw)
    assert row["cells"][2] == "Web task" and row["cells"][6] == ""
    assert row["session"] == {
        "role": "dispatcher",
        "tags": [["pr-42", True], ["release-check", False], ["web", True]],
        "worktrees": {"worked": [["web", "/r/web"]], "looked": [["web", "~/projects/web-feature"]]},
    }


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


def test_event_rows_say_what_changed_without_free_text(browser_api, seeded):
    conn, task_id = seeded
    now = time.time()
    rows = [
        (now - 50, "operation_request", "operation #op1 approved PRIVATE_WHY", {"id": "op1"}, "listen"),
        (now - 40, "user_run", "run #r9 failed: /PRIVATE/path.sh", {"id": "r9", "task_id": task_id}, "listen"),
        (now - 30, "web_approval", "웹에서 권한 허용: Bash PRIVATE_COMMAND", {"answer": "y"}, "web"),
        (now - 20, "pr_merged", "PR #12 → main OPEN → MERGED", {"url": "https://github.com/o/r/pull/12"}, "sync"),
        (now - 10, "custom_kind", "PRIVATE_NOTE", {}, "listen"),
    ]
    with conn:
        for ts, kind, summary, payload, source in rows:
            conn.execute("INSERT INTO event_log(ts,kind,summary,payload,source) VALUES(?,?,?,?,?)",
                         (ts, kind, summary, json.dumps(payload), source))
    status, _, raw = browser_api("/api/events")
    assert status == 200 and b"PRIVATE" not in raw
    data = json.loads(raw)
    assert data["columns"] == ["Class", "What changed", "Work", "Related", "Time"]
    assert [row["cells"][1] for row in data["rows"][1:6]] == [
        "custom kind", "PR #12 → main OPEN → MERGED", "Permission allowed on the web", "Run request #r9 · Failed",
        "Operation request #op1 · approved",
    ]
    run = data["rows"][4]
    assert run["cells"][3] == f"#{task_id} Visible task" and run["cells"][4] == "just now"
    assert {"Exact time", "Source", "Raw kind"} <= set(dict(run["facts"]))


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
    def denied(_path, _payload, *, request_id=None):
        with sqlite3.connect(":memory:") as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("CREATE TABLE probe (id INTEGER)")

    monkeypatch.setattr(top_web.top_web_write, "save", denied)
    code, _, body = browser_api("/api/messages", method="POST", same_origin=True, payload={"body": "test"})
    assert code == 403
    assert json.loads(body) == {"error": "writeDenied"}


@pytest.mark.parametrize("browser_api", [False, True], indirect=True, ids=["default", "write"])
def test_weekly_html_publishes_in_background_and_survives_a_restart(browser_api, seeded, monkeypatch):
    from stoner import top_web_report

    conn, _ = seeded
    with conn:
        store.set_setting(conn, "jira_url", "https://jira.example.com/browse")
    started, release = threading.Event(), threading.Event()
    build = top_web_report._build

    def blocked_build(summarize, day=None):
        started.set()
        assert release.wait(3)
        return build(summarize, day)

    monkeypatch.setattr(top_web_report, "_build", blocked_build)
    path = "/api/report/weekly"

    def post(**kwargs):
        status, _, body = browser_api(path + "/publish", method="POST", payload={"summarize": False}, **kwargs)
        return status, json.loads(body)

    assert post(same_origin=True, token=False)[0] == 401
    assert post(same_origin=True, Host="example.invalid")[0] == 403
    assert post(Origin="https://example.invalid")[0] == 403
    try:
        assert post(same_origin=True) == (200, {"state": "generating"})
        assert started.wait(1)
        assert post(same_origin=True) == (409, {"error": "reportBusy"})
        assert browser_api("/api/tasks")[0] == 200
        assert json.loads(browser_api(path)[2]) == {"job": {"state": "generating"}, "reports": []}
    finally:
        release.set()

    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        summary = json.loads(browser_api(path)[2])
        if summary["job"]["state"] != "generating":
            break
        time.sleep(0.02)
    assert summary["job"]["state"] == "published", summary
    report = summary["reports"][0]
    report_id = report["id"]
    assert report_id == summary["job"]["id"]
    reopened = top_web_report.WeeklyReport(store.data_dir() / "reports" / "web-weekly")
    assert reopened.status() is None and reopened.history() == [report]
    doc = path + f"/{report_id}.html"
    assert browser_api(doc, token=False)[0] == 401
    assert browser_api(doc, Host="example.invalid")[0] == 403
    code, headers, body = browser_api(doc)
    assert code == 200 and headers["Content-Type"].startswith("text/plain")
    assert body == reopened.document(report_id)
    assert b"<!doctype html>" in body and b"fonts.googleapis.com" not in body
    assert b"https://jira.example.com/browse/WEB-1" in body
    assert all(value not in body for value in (
        b"PRIVATE_APPROVAL", b"PRIVATE_CHANNEL_MEMO", b"PRIVATE_MESSAGE", b"PRIVATE_INBOUND", b"PRIVATE_REPLY",
        b"abc_credential_that_must_be_masked",
    ))
    code, headers, _ = browser_api(f"/reports/{report_id}", token=False)
    assert code == 200 and "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    # 리포트의 'stoner' 글자 → 뷰어가 대시보드로. 리포트 문서에는 웹 주소·토큰이 없음
    assert b"postMessage('stoner:home', '*')" in body and b"127.0.0.1" not in body and b"stoner-top-token" not in body
    _, _, viewer = browser_api("/weekly-viewer.js")
    assert b'event.source === frame.contentWindow && event.data === "stoner:home"' in viewer


def _write_transcript(home: Path, rows):
    path = home / ".claude/projects/-w/receipt.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps({
        "sessionId": "rc", "type": "user", "cwd": "/w", "message": {"content": text},
        "timestamp": datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
    }, ensure_ascii=False, separators=(",", ":")) + "\n" for text, ts in rows))


@pytest.mark.parametrize("browser_api", [False, True], indirect=True, ids=["default", "write"])
def test_receipt_card_publishes_in_background_and_keeps_history(browser_api, seeded):
    from stoner import top_web_report

    now = time.time()
    _write_transcript(Path(os.environ["HOME"]), [("응", now - 3600 - i * 7) for i in range(6)]
                      + [("PRIVATE_PROMPT_TEXT 길게 쓴 지시", now - 7200), ("hunter2!", now - 7300)]
                      + [("hunter2!", now - 7400 - i * 7) for i in range(6)])
    path = "/api/report/receipt"

    def post(payload, **kwargs):
        status, _, body = browser_api(path + "/publish", method="POST", payload=payload, **kwargs)
        return status, json.loads(body)

    def wait():
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            summary = json.loads(browser_api(path)[2])
            if summary["job"]["state"] != "generating":
                return summary
            time.sleep(0.02)
        raise AssertionError(summary)

    recent = {"summarize": False, "shortPrompts": False}
    assert post(recent, same_origin=True, token=False)[0] == 401
    assert post(recent, Origin="https://example.invalid")[0] == 403
    assert post(recent, same_origin=True, Host="example.invalid")[0] == 403
    for bad in ({"summarize": False}, {**recent, "extra": 1}, {**recent, "summarize": "yes"},
                {**recent, "from": "2026-11-01"}, {**recent, "from": "11/01/2026", "to": "2026-11-02"}):
        assert post(bad, same_origin=True) == (400, {"error": "invalid"}), bad
    assert post({**recent, "from": "2026-11-05", "to": "2026-11-01"}, same_origin=True) == (400, {"error": "receiptPeriod"})
    assert post({**recent, "from": "2025-01-01", "to": "2026-11-01"}, same_origin=True) == (400, {"error": "receiptPeriod"})
    assert json.loads(browser_api(path)[2]) == {"job": None, "reports": []}

    assert post(recent, same_origin=True) == (200, {"state": "generating"})
    summary = wait()
    assert summary["job"]["state"] == "published", summary
    first = summary["reports"][0]
    assert first["id"] == summary["job"]["id"] and first["end"] == datetime.now().date().isoformat()
    doc = path + f"/{first['id']}.html"
    assert browser_api(doc, token=False)[0] == 401
    code, headers, body = browser_api(doc)
    assert code == 200 and headers["Content-Type"].startswith("text/plain")
    assert b"<!doctype html>" in body and b"<script" not in body and b"Content-Security-Policy" in body
    # 기본은 프롬프트 원문·OS 사용자명 없음
    assert b"PRIVATE_PROMPT_TEXT" not in body and b">\xec\x9d\x91<" not in body and b"hunter2" not in body
    assert "손님".encode() not in body and b"Customer" not in body

    assert post({"summarize": False, "shortPrompts": True}, same_origin=True)[0] == 200
    summary = wait()
    shown = browser_api(path + f"/{summary['job']['id']}.html")[2]
    assert ">응<".encode() in shown and b"hunter2" not in shown and b"PRIVATE_PROMPT_TEXT" not in shown
    assert len(summary["reports"]) == 2

    custom = {**recent, "from": "2026-11-01", "to": "2026-11-10"}
    assert post(custom, same_origin=True)[0] == 200
    summary = wait()
    assert summary["job"]["state"] == "published"
    assert {"start": "2026-11-01", "end": "2026-11-10"}.items() <= summary["reports"][-1].items()
    reopened = top_web_report.ReceiptReport(store.data_dir() / "reports" / "web-receipt")
    assert reopened.status() is None and reopened.history() == summary["reports"]
    code, headers, _ = browser_api(f"/reports/{first['id']}", token=False)
    assert code == 200 and "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    _, _, viewer = browser_api("/weekly-viewer.js")
    assert b'id.startsWith("receipt-")' in viewer
    # 주간 리포트 이력과 섞이지 않음
    assert json.loads(browser_api("/api/report/weekly")[2])["reports"] == []


def test_receipt_card_summary_needs_an_approved_command(seeded, monkeypatch):
    from stoner import top_web_report

    conn, _ = seeded
    monkeypatch.delenv("STONER_SUMMARIZER", raising=False)
    store.init_approvals(conn)
    with conn:
        store.set_setting(conn, "summarizer", "fake-summary")
    with pytest.raises(top_web_report.Rejected) as exc:
        top_web_report._build_receipt(None, None, True, False)
    assert exc.value.code == "reportSummaryUnapproved"


def test_default_web_with_report_publishing_still_rejects_database_writes(browser_api, seeded):
    _, task_id = seeded
    for path in (f"/api/tasks/{task_id}/state", f"/api/tasks/{task_id}", "/api/memos", "/api/messages", "/api/settings"):
        status, _, raw = browser_api(path, method="POST", payload={}, same_origin=True)
        assert status == 405
        assert json.loads(raw) == {"error": "readonly"}


def test_weekly_report_picks_the_week_of_a_chosen_day(seeded, tmp_path):
    from datetime import date, timedelta

    from stoner import top_web_report

    reports = top_web_report.WeeklyReport(tmp_path)
    today = date.today()
    last = today - timedelta(days=7)
    assert reports._options({"summarize": False}) == (False, None)
    assert reports._options({"summarize": False, "week": last.isoformat()}) == (False, last)
    for far in (today + timedelta(days=1), today - timedelta(days=400)):
        with pytest.raises(top_web_report.Rejected) as exc:
            reports._options({"summarize": False, "week": far.isoformat()})
        assert exc.value.code == "weeklyPeriod"
    for bad in ({"summarize": False, "week": "2026/12/01"}, {"summarize": False, "week": 1},
                {"summarize": False, "extra": 1}):
        with pytest.raises(ValueError):
            reports._options(bad)
    week, document, _ = reports._build(False, last)
    assert week == (last - timedelta(days=last.weekday())).isoformat() and "<!doctype html>" in document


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
    _period, document, warning = top_web_report._build(True)
    assert "<!doctype html>" in document and warning == "reportSummaryFailed"
    assert called == [("weekly", "fake-summary")]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_finished_work_goes_back_without_an_owner_or_a_lease(browser_api, seeded):
    """Reopened with its old owner, the work would get a new assignment that runs out and may be started again by itself."""
    conn, _ = seeded
    now = time.time()
    with conn:
        conn.execute("INSERT INTO agent_session(session_id, agent, started_at, last_seen_at, ended_at) VALUES ('gone', 'claude', ?, ?, ?)",
                     (now - 90, now - 60, now - 50))
        conn.execute("INSERT INTO message(id, kind, sender, to_type, to_value, body, state, created_at) "
                     "VALUES ('h-gone', 'handoff', 'disp', 'session', 'gone', 'work', 'accepted', ?)", (now - 80,))
        task = tasks.add(conn, "Handed out before", now - 90, owner="gone")
        task_id = getattr(task, "id", task)
        tasks.update(conn, task_id, now - 80, handoff="h-gone")
    path = f"/api/tasks/{task_id}/state"
    version = lambda: tasks.get(conn, task_id).updated_at
    rows = lambda: conn.execute("SELECT epoch, ended_at IS NULL FROM assignment WHERE task_id = ?", (task_id,)).fetchall()
    release = {"state": "working", "release": True}
    write = lambda payload: browser_api(path, method="POST", payload={"version": version(), **payload}, same_origin=True)[0]
    assert write(release) == 409  # still open: an agent has it
    assert write({"state": "done"}) == 200
    for wrong in ({"state": "done", "release": True}, {"state": "working", "release": False}, {"state": "working", "release": "yes"}):
        assert write(wrong) == 400
    assert write({**release, "version": version() - 1}) == 409
    assert write(release) == 200
    task = tasks.get(conn, task_id)
    assert (task.state, task.owner) == ("working", None)
    assert [tuple(row) for row in rows()] == [(1, 0)]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_task_state_edit_records_waiting_details_and_completion(browser_api, seeded):
    conn, task_id = seeded
    path = f"/api/tasks/{task_id}/state"

    def load():
        status, _, raw = browser_api("/api/tasks")
        assert status == 200
        return json.loads(raw)["rows"][0]

    def post(payload, **kwargs):
        status, _, raw = browser_api(path, method="POST", payload=payload, **kwargs)
        return status, json.loads(raw)

    original = load()
    assert original["stateEdit"]["state"] == "working" and "waitingNote" not in original
    assert "PRIVATE_NEXT" not in json.dumps(original)
    version = original["stateEdit"]["version"]
    waiting = {"version": version, "state": "waiting-session", "waitingNote": "Waiting for the release session"}
    assert post(waiting, same_origin=True, token=False)[0] == 401
    assert post(waiting, Origin="https://example.invalid")[0] == 403
    assert post({**waiting, "state": "idle"}, same_origin=True)[0] == 400
    assert post({**waiting, "state": "done"}, same_origin=True)[0] == 400
    assert post({"version": version, "state": "waiting-session"}, same_origin=True)[0] == 200
    assert load()["waitingNote"] == "PRIVATE_NEXT"
    assert post(waiting, same_origin=True) == (409, {"error": "conflict"})
    waiting["version"] = load()["stateEdit"]["version"]
    assert post(waiting, same_origin=True)[0] == 200

    shown = load()
    assert shown["state"] == "waiting-session"
    assert "release session" not in shown["cells"][0]
    assert ["Waiting details", "Waiting for the release session"] in shown["facts"]
    assert shown["waitingNote"] == "Waiting for the release session"

    assert post({"version": shown["stateEdit"]["version"], "state": "done"}, same_origin=True)[0] == 200
    task = tasks.get(conn, task_id)
    assert task.state == "done" and task.done_at is not None
    assert task.next_step == "Waiting for the release session"
    assert "waitingNote" not in load()


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_new_task_tags_are_defined_with_their_attachment(browser_api, seeded):
    conn, task_id = seeded
    path = f"/api/tasks/{task_id}"
    name = "dashboard-controls"
    new = {"name": "#Dashboard-Controls", "description": "Browser dashboard controls"}

    def post(payload):
        status, _, raw = browser_api(path, method="POST", payload=payload, same_origin=True)
        return status, json.loads(raw)

    attempt = {"version": [], "tags": [name], "newTags": [new]}
    assert post({**attempt, "tags": [name, "undefined-extra"]})[0] == 400
    assert name not in tags.definitions(conn) and tags.task_tags(conn, task_id) == []
    assert post({**attempt, "tags": []})[0] == 400
    assert post({**attempt, "newTags": [{**new, "description": "  "}]})[0] == 400
    assert post(attempt) == (200, {"id": str(task_id)})
    assert tags.definitions(conn)[name] == new["description"]
    assert tags.task_tags(conn, task_id) == [name]
    assert post(attempt) == (409, {"error": "conflict"})

    # Another editor can attach the tag after definition without overwriting its description.
    assert post({"version": [name], "tags": []})[0] == 200
    assert post({**attempt, "newTags": [{**new, "description": "Do not overwrite"}]})[0] == 200
    assert tags.definitions(conn)[name] == new["description"]

    with conn:
        tags.define(conn, "old-dashboard-theme", "Retired", time.time())
        tags.retire(conn, "old-dashboard-theme", time.time())
    rejected = {"version": [name], "tags": [name, "old-dashboard-theme"],
                "newTags": [{"name": "old-dashboard-theme", "description": "Do not revive"}]}
    code, error = post(rejected)
    assert code == 400 and error["error"] == "tagDefinition"
    assert "old-dashboard-theme" in tags.definitions(conn, retired=True)


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_web_stoner_config_settings(browser_api, seeded):
    from stoner import guard, guard_exception

    conn, _ = seeded
    with conn:
        store.set_setting(conn, "slack_webhook", "PRIVATE_WEBHOOK")
        store.set_setting(conn, "dispatcher_command", "PRIVATE_COMMAND")
        store.set_setting(conn, "guard_evaluator", "table")
        store.approve_setting(conn, "guard_evaluator")
        store.set_setting(conn, "guard_evaluator_approval_pending", "PRIVATE_PENDING")
        store.set_setting(conn, "guard_exceptions", "PRIVATE_INVALID_OPTION")

    def rows():
        status, _, raw = browser_api("/api/settings")
        assert status == 200 and b"PRIVATE_" not in raw
        return {row["id"]: row for row in json.loads(raw)["rows"]}

    def post(key, value, version, **extra):
        status, _, _ = browser_api("/api/settings", method="POST", same_origin=True,
                                   payload={"key": key, "value": value, "version": version, **extra})
        return status

    initial = rows()
    for key, value in (("attach_dirs", "/first:/한국"), ("fast_read", "quiet"), ("guard_evaluator", "legacy")):
        edit = initial[key]["edit"]
        assert post(key, value, edit["version"]) == 200
        assert post(key, value, edit["version"]) == 409
        assert store.get_setting(conn, key, "") == value

    assert store.get_setting(conn, "guard_evaluator_approval_pending", "") == ""
    version = rows()["guard_evaluator"]["edit"]["version"]
    assert post("guard_evaluator", "table", version, number="1234") == 400
    assert post("guard_evaluator", "bogus", version) == 400
    assert post("guard_evaluator", "table", version) == 200
    assert guard.evaluator(conn) == "legacy"
    assert "stoner config approve guard_evaluator" in rows()["guard_evaluator"]["cells"][1]
    assert not store.command_approved_view(conn, "guard_evaluator", guard_exception.ENABLING["guard_evaluator"])
    attach_version = rows()["attach_dirs"]["edit"]["version"]
    assert post("attach_dirs", "/first\n/second", attach_version) == 400
    assert post("attach_dirs", "token=abc_credential_that_must_be_masked", attach_version) == 400
    assert post("slack_webhook", "replace", version) == 400
    assert post("guard_evaluator_approved", "replace", version) == 400
    exceptions = rows()["guard_exceptions"]
    assert post("guard_exceptions", "on", exceptions["edit"]["version"]) == 200
    assert not guard_exception.enabled(conn)
    with conn:
        store.approve_setting(conn, "guard_evaluator")
    assert "stoner config approve guard_evaluator" not in rows()["guard_evaluator"]["cells"][1]
    assert "stoner config approve guard_exceptions" in rows()["guard_exceptions"]["cells"][1]

    # 주제별로 넓힌 설정: 숫자 키는 숫자만, 읽기만 하는 키는 편집 칸 없이 터미널 안내
    current = rows()
    lane = current["lane_move_max"]["edit"]
    assert post("lane_move_max", "many", lane["version"]) == 400
    assert post("lane_move_max", "12", lane["version"]) == 200
    assert store.get_setting(conn, "lane_move_max", "") == "12"
    # 셸 명령·승인 키·비밀값은 읽기만. 일반 설정은 쓰기 모드 웹에서 고침 (웹 = 터미널을 잡은 사용자, #027bc299)
    assert "edit" not in current["dispatcher_command"] and "edit" not in current["worker_engine"]
    assert "🔒 A shell command" in current["dispatcher_command"]["cells"][2]  # 못 바꾸는 이유를 그 자리에
    away = current["remote_away_policy"]["edit"]
    root = current["root"]["edit"]
    assert post("root", "relative/path", root["version"]) == 400 and post("root", "/no/such/dir", root["version"]) == 400
    assert post("root", "/tmp", root["version"]) == 200 and store.get_setting(conn, "root", "") == "/tmp"
    assert post("remote_away_policy", "legacy", away["version"]) == 200
    assert store.get_setting(conn, "remote_away_policy", "") == "legacy"
    assert post("dispatcher_command", "sh -c x", version) == 400
    assert post("slack_webhook", "https://hooks.example/x", version) == 400


def test_web_docs_view_groups_and_renders(browser_api, seeded, tmp_path, monkeypatch):
    from stoner import distribution

    (tmp_path / "docs/spec").mkdir(parents=True)
    (tmp_path / "README.md").write_text(
        "# stoner\nintro <script>x</script>\n## Use <b>\ntoken=abc_credential_that_must_be_masked\n\n"
        "| a | b |\n|---|---|\n| `x` | [spec](docs/spec/relay-v1.md#auth) |\n\n```\n<i>code</i>\n```\n"
        "- [bad](javascript:alert(1))\n- [web](https://example.com/x?a=1&b=2)\n")
    (tmp_path / "docs/spec/relay-v1.md").write_text("# relay v1\n## Auth\n[back](../../README.md#use-b)\n")
    monkeypatch.setattr(distribution, "source_tree", lambda: tmp_path)
    monkeypatch.setenv("STONER_LANG", "en")
    status, _, raw = browser_api("/api/docs")
    assert status == 200 and b"abc_credential_that_must_be_masked" not in raw
    rows = {row["id"]: row for row in json.loads(raw)["rows"]}
    assert [(row["section"], row["cells"][0]) for row in rows.values()] == [
        ("Getting started", "README"), ("Specs", "relay v1")]
    page = rows["README"]["html"]
    assert "<script>" not in page and "&lt;script&gt;" in page and "&lt;i&gt;code&lt;/i&gt;" in page
    assert '<td><a href="#" data-doc="docs/spec/relay-v1" data-anchor="auth">spec</a></td>' in page
    assert 'href="javascript' not in page and "<li>bad" in page  # http(s)·문서 링크가 아니면 글자만
    assert 'href="https://example.com/x?a=1&amp;b=2" target="_blank"' in page and '<h2 id="use-b">' in page
    assert 'data-doc="README" data-anchor="use-b"' in rows["docs/spec/relay-v1"]["html"]
    assert rows["README"]["facts"] == [["Contents", "(intro) · Use <b>"]]


def test_mermaid_blocks_are_marked_and_the_bundle_is_served(browser_api):
    from stoner import top_docs

    page = top_docs.render("```mermaid\nflowchart LR\n  a --> b<script>\n```\n```python\nx\n```", "README")
    assert '<pre data-mermaid=""><code>flowchart LR\n  a --&gt; b&lt;script&gt;</code></pre>' in page
    assert "<pre><code>x</code></pre>" in page
    status, headers, body = browser_api("/vendor/mermaid.min.js", token=False)
    assert status == 200 and headers["Content-Type"].startswith("application/javascript") and len(body) > 1_000_000
    assert "script-src 'self';" in headers["Content-Security-Policy"]
    version = (Path(top_web.__file__).parent / "top_web_assets/vendor/mermaid.VERSION").read_text()
    assert "sha512-" in version and "MIT" in version


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_web_needs_you_shows_the_ask_and_answers_choices(browser_api, seeded, monkeypatch):
    from stoner import remote

    conn, task_id = seeded
    now = time.time()
    with conn:
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, options, state, created_at) "
                     "VALUES ('perm1', 'web-sid', 'permission', 'Bash', 'rm -rf build token=abc_credential_that_must_be_masked', "
                     "NULL, 'sent', ?)", (now - 60,))

    def task_row():
        status, _, raw = browser_api("/api/tasks")
        assert b"abc_credential_that_must_be_masked" not in raw
        return next(row for row in json.loads(raw)["rows"] if row["id"] == str(task_id))

    ask = task_row()["ask"]
    assert ask["kind"] == "permission" and ask["token"] == "perm1" and ask["summary"].startswith("rm -rf build")

    def answer(token, value, **extra):
        status, _, raw = browser_api(f"/api/tasks/{task_id}/answer", method="POST", same_origin=True,
                                     payload={"token": token, "answer": value, **extra})
        return status, json.loads(raw)

    picked = []
    monkeypatch.setattr(remote, "_answer", lambda conn, row, choice, now, **_: (picked.append((row["token"], choice)) or "✅ 허용함", None))
    # 권한: 웹에서 y·n. 답은 event_log 에 남음 (비밀값 가림)
    assert answer("perm1", "maybe")[0] == 400
    assert answer("perm1", "y") == (400, {"error": "confirmDanger"}) and picked == []  # a part of it is hidden
    assert answer("perm1", "y", confirm="허용") == (200, {"id": str(task_id), "result": "✅ 허용함", "answered": False}) and picked == [("perm1", "y")]
    logged = conn.execute("SELECT summary, source FROM event_log WHERE kind = 'web_approval'").fetchone()
    assert logged[1] == "web" and "허용" in logged[0] and "abc_credential_that_must_be_masked" not in logged[0]
    # 위험 확인: 웹엔 명령 원문(비밀값 가림), 허용은 '허용' 입력이 있어야 (쓰기 웹 토큰은 작업 세션도 읽을 수 있음)
    with conn:
        conn.execute("UPDATE remote_ask SET state = 'done' WHERE token = 'perm1'")
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, danger, command, state, created_at) "
                     "VALUES ('risk1', 'web-sid', 'permission', 'Bash', '가림', 'secret_read', "
                     "'cat ~/.ssh/id_rsa token=abc_credential_that_must_be_masked', 'sent', ?)", (now - 30,))
    ask = task_row()["ask"]
    assert ask["danger"] == "secret_read" and ask["summary"].startswith("cat ~/.ssh/id_rsa")
    assert answer("risk1", "y") == (400, {"error": "confirmDanger"}) and len(picked) == 1
    assert answer("risk1", "y", confirm="아무거나") == (400, {"error": "confirmDanger"}) and len(picked) == 1
    assert answer("risk1", "y", confirm="허용")[0] == 200 and picked[-1] == ("risk1", "y")
    assert answer("risk1", "n")[0] == 200  # 거부는 확인 없이
    # 위험 작업의 보기 답은 웹에서 받지 않음
    with conn:
        conn.execute("UPDATE remote_ask SET state = 'done' WHERE token = 'risk1'")
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, summary, options, danger, state, created_at) "
                     "VALUES ('riskc', 'web-sid', 'choice', '어느 쪽?', '[\"A\"]', 'secret_read', 'sent', ?)", (now - 20,))
    assert answer("riskc", "1") == (403, {"error": "permissionAtTerminal"})
    with conn:
        conn.execute("UPDATE remote_ask SET state = 'done' WHERE token = 'riskc'")
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, summary, options, state, created_at) "
                     "VALUES ('choice1', 'web-sid', 'choice', '어느 쪽?', '[\"A\", \"B\"]', 'sent', ?)", (now,))
    ask = task_row()["ask"]
    assert ask == {"kind": "choice", "tool": "", "summary": "어느 쪽?", "options": ["A", "B"], "token": "choice1",
                   "screen": "/api/sessions/web-sid/screen", "keys": "/api/sessions/web-sid/keys"}
    assert "어느 쪽?" in task_row()["reason"]
    picked.clear()
    monkeypatch.setattr(remote, "_answer", lambda conn, row, choice, now, **_: (picked.append((row["token"], choice)) or "✅ 보냄: B", None))
    assert answer("choice1", "3")[0] == 400 and answer("other", "1")[0] == 404
    assert answer("choice1", "2") == (200, {"id": str(task_id), "result": "✅ 보냄: B", "answered": False}) and picked == [("choice1", "2")]


class _NoticeChannel:
    """remote.post 가 쓰는 만큼만: 버튼 글·글 보내기."""
    name = "telegram"

    def reply(self, thread_ref, text, reply_to):
        return "m-reply"

    def send_buttons(self, thread_ref, text, buttons):
        return "m-buttons"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_web_answers_risky_permission_after_channel_notice(browser_api, seeded, monkeypatch):
    """실제 흐름: hook 기록 → 채널에 버튼 없이 알림 → done(답 없음). 그 창이 열려 있는 동안 웹에 명령과 '허용' 입력 확인."""
    from stoner import remote

    conn, task_id = seeded
    now = time.time()
    payload = {"tool_name": "Bash", "tool_input": {"command": "cat ~/.ssh/id_rsa token=abc_credential_that_must_be_masked"}}
    with conn:
        token = remote.record_permission(conn, "web-sid", payload, now)
        conn.execute("UPDATE remote_ask SET state = 'queued' WHERE token = ?", (token,))
    remote.post(conn, _NoticeChannel(), remote._rows(conn, "token = ?", (token,))[0], "chat", now)
    row = remote._rows(conn, "token = ?", (token,))[0]
    assert row["danger"] and row["state"] == "done" and row["answered_at"] is None

    def task_ask():
        status, _, raw = browser_api("/api/tasks")
        assert b"abc_credential_that_must_be_masked" not in raw
        return next(r for r in json.loads(raw)["rows"] if r["id"] == str(task_id)).get("ask")

    def answer(value, **extra):
        status, _, raw = browser_api(f"/api/tasks/{task_id}/answer", method="POST", same_origin=True,
                                     payload={"token": token, "answer": value, **extra})
        return status, json.loads(raw)

    ask = task_ask()
    assert ask["token"] == token and ask["danger"] == remote.t(row["danger"]) and ask["summary"].startswith("cat ~/.ssh/id_rsa")
    picked = []

    def fake_answer(conn, row, choice, now, **_):
        picked.append(choice)
        conn.execute("UPDATE remote_ask SET answered_at = ?, answer = ? WHERE token = ?", (now, choice, row["token"]))
        return "✅ 허용함", None

    monkeypatch.setattr(remote, "_answer", fake_answer)
    assert answer("y") == (400, {"error": "confirmDanger"}) and picked == []
    assert answer("y", confirm="허용")[0] == 200 and picked == ["y"]
    # 답한 뒤엔 다시 받지 않고 화면에서도 빠짐
    assert answer("n")[0] == 409 and (task_ask() or {}).get("token") != token
    # 버튼 시간이 지난 위험 알림은 보이지 않음
    with conn:
        conn.execute("UPDATE remote_ask SET answered_at = NULL, created_at = ? WHERE token = ?",
                     (now - remote.ttl(conn) - 1, token))
    assert (task_ask() or {}).get("token") != token


@pytest.mark.parametrize("command, shown, runs", [
    ("echo auth=x|make production|cat", "echo auth=[가림]|make production|cat", True),
    ("mysql -u root --password hunter2 shop", "mysql -u root --password [가림] shop", True),
    ("PASSWORD=$(cat /tmp/p) ./check.sh", "PASSWORD=$(cat /tmp/p) ./check.sh", False),
])
@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_a_command_with_a_hidden_part_reads_as_in_the_channels_and_takes_two_steps(browser_api, seeded, monkeypatch, command, shown, runs):
    """Only the secret is hidden, not what runs behind it. The server asks for the second step too, whatever the page did."""
    from stoner import remote
    conn, task_id = seeded
    now, allowed = time.time(), []
    monkeypatch.setattr(remote, "_answer", lambda conn, row, choice, now, **_: (allowed.append(choice) or "✅ 허용함", None))
    with conn:
        conn.execute("INSERT INTO remote_ask(token, session_id, kind, tool_name, summary, command, state, created_at) VALUES ('hidden1', 'web-sid', 'permission', 'Bash', ?, ?, 'sent', ?)",
                     (command, command, now))
    row, = [row for row in _rows(browser_api, "responses") if row.get("ask", {}).get("token") == "hidden1"]
    assert row["ask"]["summary"] == shown and bool(row["ask"].get("masked")) == runs
    assert remote.shown(remote._rows(conn, "token = 'hidden1'")[0]) == shown

    def answer(value, **extra):
        status, _, raw = browser_api(f"/api/tasks/{task_id}/answer", method="POST", same_origin=True, payload={"token": "hidden1", "answer": value, **extra})
        return status, json.loads(raw).get("error")

    if runs:
        assert answer("y") == (400, "confirmDanger") and answer("y", confirm="yes") == (400, "confirmDanger") and allowed == []
        assert answer("n")[0] == 200 and allowed == ["n"]  # a refusal is always taken at once
        assert answer("y", confirm="allow")[0] == 200 and allowed == ["n", "y"]
    else:
        assert answer("y")[0] == 200 and allowed == ["y"]


@pytest.mark.parametrize("command", ["vault login hunter2value", "sqlcmd -S db -P hunter2value", "gh auth login --with-token <<< hunter2value",
                                     "SSHPASS=hunter2value sshpass -e ssh host"])
@pytest.mark.parametrize("answer", ["y", "n"])
@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_the_record_of_a_web_approval_keeps_no_secret(browser_api, seeded, monkeypatch, command, answer):
    """The record hides what the page hid. It used an older rule, which knew fewer programs."""
    from stoner import remote
    conn, task_id = seeded
    monkeypatch.setattr(remote, "_answer", lambda conn, row, choice, now, **_: ("✅ 허용함", None))
    with conn:
        conn.execute("INSERT INTO remote_ask(token, session_id, kind, tool_name, summary, command, state, created_at) VALUES ('t1', 'web-sid', 'permission', 'Bash', ?, ?, 'sent', ?)",
                     (command, command, time.time()))
    status, _, raw = browser_api(f"/api/tasks/{task_id}/answer", method="POST", same_origin=True, payload={"token": "t1", "answer": answer, "confirm": "allow"})
    assert status == 200, raw
    (summary, payload), = conn.execute("SELECT summary, payload FROM event_log WHERE kind = 'web_approval'").fetchall()
    assert "hunter2value" not in summary + payload and "[가림]" in summary
    assert command.split()[0].partition("=")[0] in summary  # which command it was can still be read


@pytest.mark.parametrize("field", ["command", "summary", "full_summary"])
@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_a_request_too_long_to_show_is_never_allowed(browser_api, seeded, monkeypatch, field):
    """No hook leaves such a row, but any session can write one. The page shows "…" for it."""
    from stoner import remote
    conn, task_id = seeded
    allowed = []
    monkeypatch.setattr(remote, "_answer", lambda conn, row, choice, now, **_: (allowed.append(choice) or "✅ 허용함", None))
    row = {"token": "t1", "session_id": "web-sid", "kind": "permission", "tool_name": "Bash", "summary": "make", "state": "sent", "created_at": time.time()}
    row[field] = "make " + "x" * (remote.FULL_MAX + 11)
    with conn:
        conn.execute(f"INSERT INTO remote_ask({','.join(row)}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))

    def answer(value):
        status, _, raw = browser_api(f"/api/tasks/{task_id}/answer", method="POST", same_origin=True, payload={"token": "t1", "answer": value, "confirm": "allow"})
        return status, json.loads(raw).get("error")

    assert answer("y") == (403, "permissionAtTerminal") and allowed == []
    ask, = [row["ask"] for row in _rows(browser_api, "responses") if row.get("ask", {}).get("kind") == "permission"]
    assert ask["note"] == "cut" and ask["summary"] == "…"
    assert answer("n")[0] == 200 and allowed == ["n"]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_web_ask_names_the_tokens_it_replaced(browser_api, seeded):
    conn, task_id = seeded
    first = time.time() - 700
    with conn:
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at) "
                     "VALUES ('old1', 'web-sid', 'permission', 'Bash', 'ls', 'reissued', ?)", (first,))
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at, origin_at) "
                     "VALUES ('new1', 'web-sid', 'permission', 'Bash', 'ls', 'sent', ?, ?)", (first + 600, first))
    rows = json.loads(browser_api("/api/tasks")[2])["rows"]
    ask = next(r for r in rows if r["id"] == str(task_id))["ask"]
    old, = conn.execute("SELECT rowid FROM remote_ask WHERE token = 'old1'").fetchone()
    assert [r["id"] for r in _rows(browser_api, "responses")] == [f"request:{old}"]  # the open page stays on the same request
    assert ask["token"] == "new1" and ask["reissued"] == {"since": first, "tokens": ["old1"]}


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_web_task_message_goes_to_owner_as_reply(browser_api, seeded):
    conn, task_id = seeded
    with conn:
        conn.execute("UPDATE task SET handoff_id = 'h-1' WHERE id = ?", (task_id,))
        other = tasks.add(conn, "Ownerless", time.time())

    def task_rows():
        return {row["id"]: row for row in json.loads(browser_api("/api/tasks")[2])["rows"]}

    rows = task_rows()
    assert rows[str(task_id)]["message"] == {"to": "web-sid", "replyTo": "h-1"}
    assert rows[str(other)]["message"] == {"reason": "noOwner"}

    def post(**payload):
        return browser_api("/api/messages", method="POST", same_origin=True,
                           payload={"to": "web-sid", "subject": "", "body": "hi", **payload})[0]

    assert post(replyTo="h-other") == 404 and post(replyTo=3) == 400
    assert post(replyTo="h-1") == 200
    assert conn.execute("SELECT reply_to FROM message WHERE body = 'hi' AND sender = 'user'").fetchone() == ("h-1",)
    with conn:
        conn.execute("UPDATE agent_session SET ended_at = 1 WHERE session_id = 'web-sid'")
    assert task_rows()[str(task_id)]["message"] == {"reason": "ownerEnded", "past": {"session": "web-sid", "task": task_id}}  # its chat stays to read


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_web_settings_json_saves_all_or_nothing(browser_api, seeded):
    conn, _ = seeded

    def edits():
        status, _, raw = browser_api("/api/settings")
        assert status == 200
        return {row["id"]: row["edit"] for row in json.loads(raw)["rows"] if "value" in row.get("edit", {})}

    def post(values, versions):
        status, _, raw = browser_api("/api/settings", method="POST", same_origin=True,
                                     payload={"values": values, "versions": versions})
        return status, json.loads(raw)

    current = edits()
    assert "lane_move_max" in current and "dispatcher_command" not in current and "lang" not in current
    versions = {key: current[key]["version"] for key in ("lane_move_max", "wait_workspace")}
    # 한 키라도 틀리면 다른 키도 저장 안 함
    assert post({"lane_move_max": "many", "wait_workspace": "w"}, versions) == (
        400, {"error": "invalidSetting", "detail": "lane_move_max"})
    assert post({"dispatcher_command": "sh"}, {"dispatcher_command": ""})[1]["error"] == "readOnlySetting"
    assert post({"lane_move_max": "3"}, {"lane_move_max": "stale"}) == (409, {"error": "conflict", "detail": "lane_move_max"})
    assert post({"lane_move_max": 3}, {"lane_move_max": versions["lane_move_max"]})[0] == 400
    assert post({"lane_move_max": "3"}, {})[0] == 400
    assert store.get_setting(conn, "wait_workspace", "") == ""
    assert post({"lane_move_max": "3", "wait_workspace": "w"}, versions) == (
        200, {"id": "settings", "saved": ["lane_move_max", "wait_workspace"]})
    assert (store.get_setting(conn, "lane_move_max", ""), store.get_setting(conn, "wait_workspace", "")) == ("3", "w")


def _no_agent_markers(monkeypatch):
    from stoner import guard_exception
    for name in guard_exception.agent_markers():
        monkeypatch.delenv(name)


def test_web_background_launch_reuse_and_stop(monkeypatch, capsys):
    from concurrent.futures import ThreadPoolExecutor
    from urllib.parse import urlsplit

    _no_agent_markers(monkeypatch)

    opened = []

    def open_browser(url):
        opened.append(url)
        return True

    monkeypatch.setattr(top_web, "open_browser", open_browser)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            launches = [pool.submit(top_web.run, None, 5) for _ in range(2)]
            for launch in launches:
                launch.result(timeout=10)
        assert len(opened) == 2 and opened[0] == opened[1]
        parsed = urlsplit(opened[0])
        assert parsed.hostname == "127.0.0.1" and parsed.fragment
        assert opened[0] in capsys.readouterr().out

        top_web.run("/other", 9)
        assert opened[-1] == opened[0]
        assert "stoner top --web-stop" in capsys.readouterr().out

        top_web.run(None, 5, writable=True)
        writer = urlsplit(opened[-1])
        assert writer.port != parsed.port
        assert not store.db_path().exists()
        for address, writable in ((parsed, False), (writer, True)):
            with closing(http.client.HTTPConnection(address.netloc, timeout=3)) as conn:
                conn.request("GET", "/")
                response = conn.getresponse()
                assert response.status == 200
                assert (b'data-writable="true"' in response.read()) == writable
                conn.request("POST", "/api/dashboard-instance", headers={
                    "Origin": f"http://{address.netloc}", "X-Stoner-Token": "wrong",
                })
                response = conn.getresponse()
                assert response.status == 401
                response.read()

        # Simulate the child stopping without the launcher clearing its saved address.
        with closing(http.client.HTTPConnection(parsed.netloc, timeout=3)) as conn:
            conn.request("POST", "/api/dashboard-instance", headers={
                "Origin": f"http://{parsed.netloc}", "X-Stoner-Token": parsed.fragment,
            })
            response = conn.getresponse()
            assert response.status == 204
            response.read()
        top_web.run(None, 5)
        restarted = urlsplit(opened[-1])
        assert restarted.fragment != parsed.fragment
        assert all(file.stat().st_mode & 0o777 == 0o600 for file in (store.data_dir() / "top-web").iterdir())

        top_web.stop()
        for address in (restarted, writer):
            with closing(http.client.HTTPConnection(address.netloc, timeout=3)) as conn:
                with pytest.raises(ConnectionRefusedError):
                    conn.request("GET", "/")
        top_web.run(None, 5)
        assert opened[-1] != opened[0]
    finally:
        top_web.stop()


def test_message_rows_carry_the_request_assignment_reply_flow(browser_api, seeded):
    conn, _ = seeded
    now = time.time()
    with conn:
        request = mailbox.send(conn, kind="event", sender="external:telegram", to_type="role", to_value="dispatcher",
                               body="PRIVATE_REQUEST", now=now - 30, subject="Fix the API", external_ok=True)
        handoff = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="web-sid",
                               body="PRIVATE_HANDOFF", now=now - 20, subject="API fix", refs=[f"#{request}"])
        conn.execute("UPDATE message SET state = 'accepted' WHERE id = ?", (handoff,))
        reply = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="disp",
                             reply_to=handoff, body="PRIVATE_REPLY", now=now - 10, subject="Draft ready")
    status, _, raw = browser_api("/api/messages")
    assert status == 200 and b"PRIVATE_" not in raw
    data = json.loads(raw)
    assert data["columns"][3] == "Stage"
    rows = {row["id"]: row for row in data["rows"]}
    assert rows[handoff]["cells"][3] == "Accepted · replies 1"
    assert rows[reply]["reply"] is True and rows[handoff]["reply"] is False
    # Every message in the flow shows the same ordered thread, rooted at the channel request.
    for mid in (request, handoff, reply):
        steps = rows[mid]["thread"]
        assert [step[:2] for step in steps] == [[request, 0], [handoff, 1], [reply, 2]]
    assert steps[1][3] == "Assignment · Accepted" and steps[2][5] == "Draft ready"


def test_session_row_says_what_it_does_now(browser_api, seeded, monkeypatch):
    conn, task_id = seeded
    monkeypatch.setattr(agents, "live_sessions", lambda: agents.LiveSessions({"web-sid": os.getpid()}, {"codex"}))
    waittab.mark(conn, "web-sid", "permission", time.time() - 600, move=False)
    data = json.loads(browser_api("/api/sessions")[2])
    assert data["columns"][3:5] == ["Assigned task", "Now"]
    row = data["rows"][0]
    assert row["cells"][3] == f"#{task_id} Visible task"
    assert row["cells"][4].startswith("permission wait") and row["tone"] == "warn"
    assert "Needs you" in row["filters"]
    assert {"Version", "Env"} <= set(dict(row["facts"]))


def test_web_dashboards_are_kept_apart_per_code_checkout(monkeypatch):
    from stoner import top_web_daemon
    from urllib.parse import urlsplit

    monkeypatch.setattr(top_web, "open_browser", lambda url: True)
    try:
        installed, _ = top_web_daemon.start(None, 5, False)
        assert top_web_daemon.start(None, 5, False)[0] == installed
        monkeypatch.setattr(top_web_daemon, "_checkout_key", lambda: "0123456789abcdef")
        branch, _ = top_web_daemon.start(None, 5, False)
        assert urlsplit(branch).port != urlsplit(installed).port
        # A record from before checkout keys existed is still found and stopped.
        legacy = store.data_dir() / "top-web" / f"{top_web_daemon._db_key()}-read"
        legacy.write_text("")
        legacy.chmod(0o600)
        assert top_web_daemon.stop()
        # Starting after an upgrade stops the dashboard that the older code left running.
        old, _ = top_web_daemon.start(None, 5, False)
        current = store.data_dir() / "top-web" / top_web_daemon._name(False)
        current.rename(legacy)
        new, _ = top_web_daemon.start(None, 5, False)
        assert new != old and legacy.read_bytes() == b""
        with closing(http.client.HTTPConnection(urlsplit(old).netloc, timeout=3)) as conn:
            with pytest.raises(ConnectionRefusedError):
                conn.request("GET", "/")
        assert top_web_daemon.stop()
        for url in (installed, branch):
            with closing(http.client.HTTPConnection(urlsplit(url).netloc, timeout=3)) as conn:
                with pytest.raises(ConnectionRefusedError):
                    conn.request("GET", "/")
    finally:
        top_web_daemon.stop()


def test_message_flow_follows_refs_below_the_root_and_keeps_the_message_itself(browser_api, seeded):
    conn, _ = seeded
    now = time.time()
    with conn:
        root = mailbox.send(conn, kind="event", sender="external:telegram", to_type="role", to_value="dispatcher",
                            body="PRIVATE_ROOT", now=now - 40, subject="Request", external_ok=True)
        first = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="web-sid",
                             body="PRIVATE_H1", now=now - 30, subject="First", refs=[f"#{root}"])
        second = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="web-sid",
                              body="PRIVATE_H2", now=now - 20, subject="Second", refs=[f"#{first}"])
        # A root older than the lineage window: refs from it are not scanned, but the message keeps its place.
        old = mailbox.send(conn, kind="event", sender="external:telegram", to_type="role", to_value="dispatcher",
                           body="PRIVATE_OLD", now=now - 30 * 86400, subject="Old request", external_ok=True)
        late = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="web-sid",
                            body="PRIVATE_LATE", now=now - 10, subject="Late", refs=[f"#{old}"])
    status, _, raw = browser_api("/api/messages")
    assert status == 200 and b"PRIVATE_" not in raw
    rows = {row["id"]: row for row in json.loads(raw)["rows"]}
    for mid in (root, first, second):
        assert [step[:2] for step in rows[mid]["thread"]] == [[root, 0], [first, 1], [second, 2]]
    assert [step[:2] for step in rows[late]["thread"]] == [[old, 0], [late, 1]]


def test_work_row_leads_with_title_cleanup_and_pr_numbers(browser_api, seeded, monkeypatch):
    from stoner import classify

    conn, _ = seeded
    monkeypatch.setattr(agents, "live_sessions", lambda: agents.LiveSessions({}, set()))
    now = time.time()
    with conn:
        for path, tier in (("/r/web-old", classify.AUTO), ("/r/web-odd", classify.ASK)):
            conn.execute("INSERT INTO worktree(path,repo,work_unit_id,tier,last_active_at,first_seen_at,last_seen_at) "
                         "VALUES(?,'/r','WEB-1',?,?,?,?)", (path, tier, now, now, now))
        conn.execute("INSERT INTO pull_request(url,repo,number,head,base,state,work_unit_id,first_seen_at,updated_at) "
                     "VALUES('https://github.com/example/web/pull/7','/r',7,'feature/web','main','OPEN','WEB-1',?,?)", (now, now))
        conn.execute("UPDATE agent_session SET ended_at = ? WHERE session_id = 'web-sid'", (now,))  # not live → cleanup tone
    data = json.loads(browser_api("/api/work")[2])
    assert data["columns"][1:] == ["Ticket", "Title", "Status", "Cleanup", "PR", "Last"]
    row = next(r for r in data["rows"] if r["id"] == "WEB-1")
    assert row["cells"][1:3] == ["WEB-1", "Web"]
    assert row["cells"][4] == "can clean 1 · check 1" and row["tone"] == "warn"
    assert row["cells"][5] == "#7"
    assert {"can clean", "check"} <= set(row["filters"])
    worktrees = dict(row["facts"])["Worktrees"].splitlines()
    assert any(line.startswith("web-old · ") for line in worktrees)


def _claude_session(conn, sid, now, title="Tab task"):
    conn.execute("INSERT INTO agent_session(session_id,agent,pid,started_at,last_seen_at,title) VALUES(?,'claude',?,?,?,?)",
                 (sid, os.getpid(), now - 120, now - 120, title))


def _open_wait(conn, sid, since, reason="permission", tool_use_id=None):
    conn.execute("INSERT INTO session_wait(session_id,since,reason,tool_use_id) VALUES(?,?,?,?)", (sid, since, reason, tool_use_id))


def _rows(browser_api, view="tasks", **options):
    status, _, raw = browser_api(f"/api/{view}", **options)
    assert status == 200, raw
    assert b"abc_credential_that_must_be_masked" not in raw
    return json.loads(raw)["rows"]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_web_needs_you_shows_tab_prompts_that_were_not_sent(browser_api, seeded, monkeypatch):
    """컴퓨터에서 연 Claude 탭의 확인창은 remote_ask 에 recorded 로만 남음 → 웹에도 내용과 허용·거부가 보여야 함."""
    from stoner import remote

    conn, _ = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "tab-sid", now)
        task_id = tasks.add(conn, "Tab task", now, owner="tab-sid")
        _open_wait(conn, "tab-sid", now - 30, tool_use_id="tool-1")
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at, wait_key) "
                     "VALUES ('rec1', 'tab-sid', 'permission', 'Bash', 'git push token=abc_credential_that_must_be_masked', "
                     "'recorded', ?, 'tool-1')", (now - 30,))

    def task_row():
        return next(row for row in _rows(browser_api) if row["id"] == str(task_id))

    row = task_row()
    assert row["state"] == "waiting-user"
    assert row["ask"]["token"] == "rec1" and row["ask"]["summary"].startswith("git push") and "note" not in row["ask"]
    assert "git push" in row["reason"]
    picked = []
    monkeypatch.setattr(remote, "_answer", lambda conn, row, choice, now, **_: (picked.append((row["token"], choice)) or "✅ 허용함", None))
    status, _, raw = browser_api(f"/api/tasks/{task_id}/answer", method="POST", same_origin=True,
                                 payload={"token": "rec1", "answer": "y", "confirm": "allow"})  # a part of it is hidden
    assert status == 200 and picked == [("rec1", "y")]

    # 채널 버튼이 만료될 때가 지나도 창이 떠 있으면 그대로
    with conn:
        conn.execute("UPDATE remote_ask SET created_at = ? WHERE token = 'rec1'", (now - remote.ttl(conn) - 60,))
        conn.execute("UPDATE session_wait SET since = ? WHERE session_id = 'tab-sid'", (now - remote.ttl(conn) - 60,))
    ask = task_row()["ask"]
    assert ask["token"] == "rec1" and "note" not in ask and ask["summary"].startswith("git push")

    # 보기 질문은 보낸(sent) 것만 웹 답이 되므로 보기를 글로 보이고 탭에서
    with conn:
        conn.execute("UPDATE remote_ask SET state = 'done' WHERE token = 'rec1'")
        conn.execute("UPDATE session_wait SET reason = 'question', since = ?, tool_use_id = NULL WHERE session_id = 'tab-sid'", (now - 10,))
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, options, state, created_at) "
                     "VALUES ('rec2', 'tab-sid', 'choice', 'AskUserQuestion', '어느 쪽?', '[\"A\", \"B\"]', 'recorded', ?)", (now - 5,))
    ask = task_row()["ask"]
    assert ask == {"kind": "choice", "tool": "AskUserQuestion", "summary": "어느 쪽?", "options": ["A", "B"], "note": "tab",
                   "screen": "/api/sessions/tab-sid/screen", "keys": "/api/sessions/tab-sid/keys"}

    # 기록이 없으면 (원격 해소 꺼짐 등) 무엇인지 몰라도 어디서 답하는지
    with conn:
        conn.execute("UPDATE remote_ask SET state = 'done' WHERE token = 'rec2'")
        conn.execute("UPDATE session_wait SET reason = 'permission' WHERE session_id = 'tab-sid'")
    row = task_row()
    assert row["ask"] == {"kind": "permission", "tool": "", "summary": "", "options": [], "note": "tab",
                          "screen": "/api/sessions/tab-sid/screen", "keys": "/api/sessions/tab-sid/keys"}
    assert "Answer in the tab" in row["reason"]


def _closed_prompt(conn, now, **changes):
    """10분이 지나 채널 버튼으로 답할 수 없는데 아직 열려 있는 Bash 확인창."""
    asked = now - 660
    row = {"token": "old1", "session_id": "tab-sid", "kind": "permission", "tool_name": "Bash", "summary": "clean",
           "danger": "삭제", "command": "rm -rf build/ && make", "state": "done", "created_at": asked, "wait_key": "key-1", **changes}
    conn.execute(f"INSERT INTO remote_ask({','.join(row)}) VALUES({','.join('?' * len(row))})", tuple(row.values()))


@pytest.fixture
def closed_prompt(browser_api, seeded):
    conn, _ = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "tab-sid", now)
        conn.execute("UPDATE agent_session SET last_seen_at = ? WHERE session_id = 'tab-sid'", (now - 660,))
        task_id = tasks.add(conn, "Tab task", now, owner="tab-sid")
        _open_wait(conn, "tab-sid", now - 660, tool_use_id="key-1")

    def row():
        return next(row for row in _rows(browser_api) if row["id"] == str(task_id))
    return conn, now, row


@pytest.mark.parametrize("browser_api", [True, False], indirect=True)
@pytest.mark.parametrize("state", ["sent", "expired", "done", "skipped"])
def test_risky_command_stays_visible_after_its_channel_button_expires(browser_api, closed_prompt, state):
    """무엇을 허락하는지와 위험 표시가 웹에서 사라지면 안 됨."""
    conn, now, row = closed_prompt
    with conn:
        _closed_prompt(conn, now, state=state)
    ask = row()["ask"]
    assert (ask["summary"], ask["danger"]) == ("rm -rf build/ && make", "delete") and "secret" not in ask
    answerable = browser_api.server.dashboard.writable and state != "skipped"
    assert ("token" in ask) == answerable and ("note" in ask) == (state == "skipped")
    assert "Risky (delete)" in row()["reason"] and "rm -rf build/" in row()["reason"]
    with conn:  # 같은 명령을 전에도 물었음
        _closed_prompt(conn, now, token="old0", created_at=now - 7200)
    assert row()["ask"]["summary"] == "rm -rf build/ && make"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_the_web_answers_a_prompt_for_as_long_as_it_is_open(browser_api, closed_prompt, monkeypatch):
    """채널 버튼은 10분 뒤 만료되지만 창은 떠 있음: 웹의 버튼과 요청 이름은 그대로. 새 눈은 rm -rf 를 살피는 사이 버튼이 사라져,
    허용한 것인지 몰랐음."""
    from stoner import adapters, remote
    conn, now, row = closed_prompt
    keys, screen = [], ["rm -rf build/ && make"]
    monkeypatch.setattr(remote, "_surface", lambda *a: adapters.Term("cmux", "SURF"))
    monkeypatch.setattr(remote, "_screen", lambda *a, **k: (
        f"╭────╮\n│ Bash command │\n│   {screen[0]} │\n│ Do you want to proceed? │\n│ ❯ 1. Yes │\n│   2. No │\n╰────╯"))
    monkeypatch.setattr(remote, "_cmux", lambda *a: keys.append(a[-1]) or True)
    with conn:
        _closed_prompt(conn, now, state="recorded", created_at=now - 5)
    names = set()
    for state, asked in (("recorded", now - 5), ("sent", now - 60), ("done", now - 60), ("done", now - 660), ("expired", now - 660),
                         ("expired", now - 7200)):
        with conn:
            conn.execute("UPDATE remote_ask SET state = ?, created_at = ?", (state, asked))
            conn.execute("UPDATE session_wait SET since = ?", (asked,))
        shown, = _rows(browser_api, "responses")
        names.add(shown["id"])
        assert shown["ask"]["token"] == "old1" and "note" not in shown["ask"], (state, asked)
    assert len(names) == 1 and not names.pop().startswith("tab:")
    with conn:  # 작업 세션의 hook 이 답을 기다리다 그만두면 같은 명령의 보통 창이 뜸 → 보던 화면이 닫히지 않게
        conn.execute("UPDATE session_wait SET since = ?", (now - 95,))
        _closed_prompt(conn, now, token="hook1", mode="hook", state="queued", created_at=now - 95)
        conn.execute("UPDATE remote_ask SET state = 'stale' WHERE token = 'old1'")
    waiting, = _rows(browser_api, "responses")
    with conn:
        conn.execute("UPDATE remote_ask SET state = 'timeout' WHERE token = 'hook1'")
    between, = _rows(browser_api, "responses")
    with conn:
        conn.execute("UPDATE remote_ask SET state = 'recorded', created_at = ? WHERE token = 'old1'", (now - 4,))
    after, = _rows(browser_api, "responses")
    assert waiting["id"] == between["id"] == after["id"] and after["ask"]["token"] == "old1" and waiting["ask"]["token"] == "hook1"

    def answer(**payload):
        status, _, raw = browser_api("/api/sessions/tab-sid/answer", method="POST", same_origin=True, payload={"token": "old1", **payload})
        return status, json.loads(raw)

    assert answer(answer="y") == (400, {"error": "confirmDanger"})
    screen[0] = "rm -rf /"  # 화면의 창이 이 요청이 아니면 여전히 안 됨
    assert "result" in answer(answer="y", confirm="allow")[1] and keys == []
    channel = remote._rows(conn, "token = 'old1'")[0]
    with conn:
        assert "/pending" in remote._answer(conn, channel, "y", now)[0] and keys == []  # 채널의 옛 버튼은 그대로 만료
        conn.execute("UPDATE remote_ask SET answered_at = NULL, answer = NULL")
    screen[0] = "rm -rf build/ && make"
    said = answer(answer="y", confirm="allow")[1]
    assert said["answered"] is True and keys == ["1"], said
    assert answer(answer="y", confirm="allow")[0] == 409 and keys == ["1"]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_the_web_answers_a_choice_after_its_channel_button_expired(browser_api, closed_prompt, monkeypatch):
    from stoner import adapters, remote
    conn, now, _ = closed_prompt
    keys = []
    monkeypatch.setattr(remote, "_surface", lambda *a: adapters.Term("cmux", "SURF"))
    monkeypatch.setattr(remote, "_screen", lambda *a, **k: "Which way?\n\n❯ 1. A\n  2. B\n")
    monkeypatch.setattr(remote, "_cmux", lambda *a: keys.append(a[-1]) or True)
    with conn:
        conn.execute("UPDATE session_wait SET reason = 'question'")
        _closed_prompt(conn, now, kind="choice", tool_name="AskUserQuestion", summary="Which way?", options='["A", "B"]', danger=None,
                       command=None, state="expired")
    ask = _rows(browser_api, "responses")[0]["ask"]
    assert ask["token"] == "old1" and ask["options"] == ["A", "B"]
    status, _, raw = browser_api(ask["path"], method="POST", same_origin=True, payload={"token": "old1", "answer": "2"})
    assert status == 200 and json.loads(raw)["answered"] is True and keys[0] == "2"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
@pytest.mark.parametrize("newer", ["skipped", "stale", "queued", "failed", "done"])
@pytest.mark.parametrize(("kind", "older"), [("permission", "expired"), ("choice", "expired"), ("permission", "recorded")])
def test_closed_prompt_never_shows_the_command_of_another_prompt(closed_prompt, newer, kind, older):
    conn, now, row = closed_prompt
    with conn:
        _closed_prompt(conn, now, kind=kind, state=older)
        _closed_prompt(conn, now, token="new1", danger=None, command=None, summary="mv dist /tmp/old", state=newer,
                       created_at=now - 640, wait_key="key-2")
        conn.execute("UPDATE session_wait SET tool_use_id = 'key-2'")
    assert row()["ask"]["summary"] == "mv dist /tmp/old" and "danger" not in row()["ask"]
    assert row()["ask"]["note"] == "tabMany" and "token" not in row()["ask"]  # 화면에는 앞의 창이 있을 수도
    with conn:  # 지금 창의 기록이 없음
        conn.execute("UPDATE session_wait SET tool_use_id = 'key-3'")
    assert row()["ask"]["summary"] == "" and row()["ask"]["note"] == "tab"
    with conn:  # 어느 창의 대기인지 모르고 기록이 둘
        conn.execute("UPDATE session_wait SET tool_use_id = NULL")
        conn.execute("UPDATE remote_ask SET state = 'expired'")
    assert row()["ask"]["summary"] == ""


@pytest.mark.parametrize("browser_api", [True], indirect=True)
@pytest.mark.parametrize("changes", [{"answered_at": 1.0}, {"mode": "away"}, {"created_at": 5.0, "wait_key": None}])
def test_closed_prompt_ignores_records_that_are_not_the_open_prompt(closed_prompt, changes):
    conn, now, row = closed_prompt
    with conn:
        _closed_prompt(conn, now, **changes)
        if changes.get("wait_key", "") is None:
            conn.execute("UPDATE session_wait SET tool_use_id = NULL")
    assert row()["ask"]["summary"] == ""


@pytest.mark.parametrize("browser_api", [True, False], indirect=True)
def test_closed_prompt_is_gone_once_the_session_moved_on(closed_prompt):
    conn, now, row = closed_prompt
    with conn:
        _closed_prompt(conn, now, wait_key=None)
        conn.execute("UPDATE session_wait SET tool_use_id = NULL")
    assert row()["ask"]["summary"]
    with conn:
        conn.execute("UPDATE agent_session SET last_seen_at = ? WHERE session_id = 'tab-sid'", (now,))
    assert row()["ask"]["summary"] == ""


@pytest.mark.parametrize("browser_api", [True, False], indirect=True)
@pytest.mark.parametrize("command", ["source .env; ./db-shell hunter2", "rm -rf dist && source .env && ./db-shell hunter2 shop"])
def test_commands_with_secrets_reach_only_the_prompt_that_can_answer_them(browser_api, closed_prompt, command):
    """가림 규칙이 못 잡는 비밀값: 답할 수 있는 창에는 보이고(채널 버튼이 만료된 뒤에도), 목록·읽기 전용·탭에서만 답하는 창에는 안 보임."""
    from stoner import remote

    conn, now, row = closed_prompt
    writable = browser_api.server.dashboard.writable
    with conn:
        _closed_prompt(conn, now, command=command, danger=remote.dangers(command, command)[0], state="sent", created_at=now - 60)
        conn.execute("UPDATE session_wait SET since = ?", (now - 60,))
        conn.execute("UPDATE agent_session SET last_seen_at = ? WHERE session_id = 'tab-sid'", (now - 60,))
    live = row()
    assert "hunter2" not in live["reason"] and "may contain a secret" in live["reason"]
    assert ("hunter2" in json.dumps(live)) == writable == ("token" in live["ask"])
    for state, age in (("done", 700), ("expired", 700), ("recorded", 700)):
        with conn:
            conn.execute("UPDATE remote_ask SET state = ?, created_at = ?", (state, now - age))
            conn.execute("UPDATE session_wait SET since = ?", (now - age,))
            conn.execute("UPDATE agent_session SET last_seen_at = ? WHERE session_id = 'tab-sid'", (now - age,))
        assert "hunter2" not in row()["reason"] and row()["ask"]["danger"], state
        assert ("hunter2" in json.dumps(row())) == writable, state
    with conn:
        conn.execute("UPDATE remote_ask SET state = 'skipped'")
    assert "hunter2" not in json.dumps(row()) and row()["ask"]["note"] == "tab"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_an_old_text_question_does_not_hide_the_open_prompt(closed_prompt):
    conn, now, row = closed_prompt
    with conn:
        conn.execute("INSERT INTO remote_ask(token, session_id, kind, summary, state, created_at) "
                     "VALUES('ask1', 'tab-sid', 'question', 'Shall I go on?', 'sent', ?)", (now - 1500,))
        _closed_prompt(conn, now)
    assert row()["ask"]["summary"] == "rm -rf build/ && make" and row()["pending"] == 2


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_the_question_that_opened_the_wait_is_still_answerable(closed_prompt):
    """MCP 입력 요청: 대기와 질문 기록이 함께 생김. 그 질문이 곧 지금 창."""
    conn, now, row = closed_prompt
    with conn:
        conn.execute("UPDATE session_wait SET reason = 'question', since = ?, tool_use_id = NULL", (now - 60,))
        conn.execute("INSERT INTO remote_ask(token, session_id, kind, summary, state, created_at) "
                     "VALUES('ask1', 'tab-sid', 'question', 'Which environment?', 'sent', ?)", (now - 60,))
    assert row()["ask"]["token"] == "ask1" and row()["pending"] == 1


@pytest.mark.parametrize("browser_api", [True], indirect=True)
@pytest.mark.parametrize("other", ["recorded", "sent", "expired", "done"])
def test_web_cannot_allow_a_command_while_another_prompt_may_be_on_screen(browser_api, closed_prompt, other):
    """병렬 도구가 창을 둘 띄우면 대기는 뒤의 것을 가리키지만 화면에는 앞의 것이 있을 수 있음."""
    conn, now, row = closed_prompt
    with conn:
        conn.execute("UPDATE session_wait SET since=?, tool_use_id='key-2'", (now - 60,))
        conn.execute("UPDATE agent_session SET last_seen_at=? WHERE session_id='tab-sid'", (now - 60,))
        _closed_prompt(conn, now, state=other, created_at=now - 60)
        _closed_prompt(conn, now, token="new1", danger=None, command=None, summary="make lint", state="recorded",
                       created_at=now - 30, wait_key="key-2")
    asks = [row()["ask"]] + [item["ask"] for item in _rows(browser_api, "responses") if item["cells"][1] == "Tab task"]
    lint = [ask for ask in asks if ask["summary"] == "make lint"]
    if other in ("sent", "done"):  # 앞의 요청이 아직 열려 있어 그것이 보임 (위험 명령은 done 이어도 탭 확인이 남음)
        assert not lint and asks[0]["summary"] == "rm -rf build/ && make"
    else:
        assert lint and all("token" not in ask and ask["note"] == "tabMany" for ask in lint)
    with conn:  # 앞의 창이 처리됨
        conn.execute("UPDATE remote_ask SET state='stale' WHERE token='old1'")
    assert row()["ask"]["token"] == "new1" and "note" not in row()["ask"]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_the_same_command_asked_again_uses_its_newest_record(closed_prompt):
    conn, now, row = closed_prompt
    with conn:
        _closed_prompt(conn, now, token="old0", state="recorded", created_at=now - 1500)
        _closed_prompt(conn, now, state="expired")
    assert row()["ask"]["summary"] == "rm -rf build/ && make" and row()["ask"]["token"] == "old1"
    with conn:
        conn.execute("UPDATE remote_ask SET state='recorded', created_at=? WHERE token='old1'", (now - 60,))
        conn.execute("UPDATE session_wait SET since=?", (now - 60,))
        conn.execute("UPDATE agent_session SET last_seen_at=? WHERE session_id='tab-sid'", (now - 60,))
    assert row()["ask"]["token"] == "old1"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_a_risky_prompt_that_takes_over_a_question_is_shown_first(closed_prompt):
    conn, now, row = closed_prompt
    with conn:
        conn.execute("INSERT INTO remote_ask(token, session_id, kind, summary, state, created_at) "
                     "VALUES('ask1', 'tab-sid', 'question', 'Which environment?', 'sent', ?)", (now - 660,))
        conn.execute("UPDATE session_wait SET reason='question'")
        _closed_prompt(conn, now, created_at=now - 650)
    assert row()["ask"]["summary"] == "rm -rf build/ && make"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_a_secret_word_in_the_description_does_not_hide_the_command(closed_prompt):
    conn, now, row = closed_prompt
    with conn:
        _closed_prompt(conn, now, summary="Clean build; no token or password is touched")
    assert row()["ask"]["summary"] == "rm -rf build/ && make"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_answer_panel_warns_about_a_closed_risky_prompt(closed_prompt, dispatcher_page):
    conn, now, _ = closed_prompt
    with conn:
        _closed_prompt(conn, now, state="skipped")
    page, expect = dispatcher_page
    page.goto(page.url.split("#")[0] + "?view=responses")
    page.locator("#rows tr[data-id]", has_text="Tab task").locator(".row-title").click()
    expect(page.locator(".task-ask-danger")).to_contain_text("⚠ Risky action (delete)")
    expect(page.locator(".task-ask-danger")).not_to_contain_text("type 'allow'")  # it cannot be allowed here
    expect(page.locator(".task-ask")).to_contain_text("rm -rf build/ && make")


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_an_answer_that_did_not_arrive_says_so(browser_api, closed_prompt, dispatcher_page, monkeypatch):
    """새 눈 둘 다 작은 회색 '세션 터미널을 모름' 을 보고 거부한 줄 알았음. 켜진 허용이 거부 옆에 남아 한 번 더 누르면 허용됐음."""
    from stoner import adapters, remote, top_history
    conn, now, _ = closed_prompt
    with conn:
        _closed_prompt(conn, now, state="sent", created_at=now - 20, cwd=str(Path.home() / "shop"))
        conn.execute("UPDATE session_wait SET since = ?", (now - 20,))
    monkeypatch.setattr(remote, "_surface", lambda *a: None)
    monkeypatch.setattr(top_history, "_before_asking", lambda *a: "The old build is in the way.")
    page, expect = dispatcher_page
    page.goto(page.url.split("#")[0] + "?view=responses")
    page.locator("#rows tr[data-id]", has_text="Tab task").locator(".row-title").click()
    ask = page.locator(".task-ask")
    expect(ask.locator("blockquote")).to_have_text("The old build is in the way.")
    expect(ask).to_contain_text("Runs in ~/shop")
    allow = ask.get_by_role("button", name="Allow")
    ask.locator("input").first.fill("allow")
    expect(allow).to_be_enabled()
    ask.get_by_role("button", name="Deny").click()
    said = ask.locator('[role="status"][data-missed="true"]')
    expect(said).to_contain_text("Not delivered. The worker is still waiting.")
    expect(ask.locator("input").first).to_have_value("")
    expect(allow).to_be_disabled()
    assert page.locator("#response-notice div").count() == 0 and page.locator("#answered").is_hidden()
    events = browser_api("/api/events")[2].decode()
    assert "⚠ Permission denied on the web · not delivered" in events and "Runs in" not in events
    assert "The old build is in the way." not in browser_api("/api/responses", operator=False)[2].decode()

    keys = []
    monkeypatch.setattr(remote, "_surface", lambda *a: adapters.Term("cmux", "SURF"))
    monkeypatch.setattr(remote, "_screen", lambda *a, **k: "❯ " if keys else (
        "╭────╮\n│ Bash command │\n│   rm -rf build/ && make │\n│ Do you want to proceed? │\n│ ❯ 1. Yes │\n│   2. No │\n╰────╯"))
    monkeypatch.setattr(remote, "_cmux", lambda *a: keys.append(a[-1]) or True)
    ask.get_by_role("button", name="Deny").click()
    row = page.locator("#answered button")
    expect(row).to_contain_text("Denied. The worker stopped and waits for your next word")
    expect(row.locator("q")).to_have_text("rm -rf build/ && make")
    assert keys == ["escape"] and "rm -rf" not in json.dumps(json.loads(browser_api("/api/responses", operator=False)[2])["answered"])


@pytest.mark.parametrize("browser_api", [True], indirect=True)
@pytest.mark.parametrize("view", ["tasks", "responses"])
def test_opening_a_choice_puts_the_cursor_on_the_question(closed_prompt, dispatcher_page, monkeypatch, view):
    """새 눈은 커서가 간 답장 칸에 보기 번호를 쳤고, 답은 메시지로만 가서 질문은 그대로였음."""
    from stoner import adapters, remote
    conn, now, _ = closed_prompt
    keys = []
    monkeypatch.setattr(remote, "_surface", lambda *a: adapters.Term("cmux", "SURF"))
    monkeypatch.setattr(remote, "_screen", lambda *a, **k: "Which way?\n\n❯ 1. Left\n  2. Right\n")
    monkeypatch.setattr(remote, "_cmux", lambda *a: keys.append(a[-1]) or True)
    with conn:
        conn.execute("UPDATE session_wait SET reason = 'question'")
        _closed_prompt(conn, now, kind="choice", tool_name="AskUserQuestion", summary="Which way?", options='["Left", "Right"]', danger=None,
                       command=None, state="sent")
    page, expect = dispatcher_page
    page.goto(page.url.split("#")[0] + f"?view={view}")
    title = page.locator("#rows tr[data-id]", has_text="Tab task").locator(".row-title")
    title.focus()
    page.keyboard.press("Enter")
    ask = page.locator("#reply-requests .task-ask")
    expect(ask).to_be_focused()
    if view == "tasks":
        expect(page.locator("#reply-help")).to_have_text("Text here goes as a message. Pick the answer above.")
    page.keyboard.press("Enter")  # a held or repeated Enter must not answer
    assert keys == []
    page.keyboard.press("Tab")
    page.keyboard.press("Tab")
    expect(ask.get_by_role("button", name="2. Right")).to_be_focused()
    page.keyboard.press("Enter")
    expect(ask.get_by_role("button", name="2. Right")).to_have_count(0)
    assert keys[0] == "2"
    page.wait_for_function("document.activeElement !== document.body")


def test_web_needs_you_explains_codex_prompts_and_plain_waits(browser_api, seeded):
    conn, task_id = seeded
    now = time.time()
    with conn:
        _open_wait(conn, "web-sid", now - 60)  # 'web-sid' 는 Codex 세션
    row = next(row for row in _rows(browser_api) if row["id"] == str(task_id))
    assert row["ask"] == {"kind": "permission", "tool": "Codex", "summary": "", "options": [], "note": "codex"}
    assert "Answer in the Codex tab" in row["reason"]

    # 확인창·질문 없이 손으로 둔 사용자 대기: 답할 질문이 없어 '해야 할 일'(next)을 보이고 상태 칸도 '내 액션 필요'
    with conn:
        conn.execute("UPDATE session_wait SET cleared_at = ? WHERE session_id = 'web-sid'", (now,))
        tasks.update(conn, task_id, now, state="waiting-user")
    row = next(row for row in _rows(browser_api) if row["id"] == str(task_id))
    assert row["ask"] == {"kind": "action", "tool": "", "summary": "PRIVATE_NEXT", "options": [], "note": "action"}
    assert row["state"] == "waiting-user" and row["cells"][0] == "Needs your action" and "PRIVATE_NEXT" in row["reason"]
    with conn:
        conn.execute("UPDATE task SET next_step = NULL WHERE id = ?", (task_id,))
    row = next(row for row in _rows(browser_api) if row["id"] == str(task_id))
    assert row["ask"]["note"] == "actionMissing" and "Action not recorded" in row["reason"]
    # 턴 끝 질문으로 세션이 기다리면 그대로 회신 대기
    with conn:
        conn.execute("UPDATE session_wait SET cleared_at = NULL, reason = ?, since = ? WHERE session_id = 'web-sid'",
                     (lanes.REPLY_REASON, now - 30))
    row = next(row for row in _rows(browser_api) if row["id"] == str(task_id))
    assert row["ask"]["kind"] == "reply" and row["cells"][0] != "Needs your action"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_web_needs_you_reply_choices_become_buttons(browser_api, seeded):
    conn, task_id = seeded
    now = time.time()
    with conn:
        handoff = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="web-sid",
                               body="work", now=now - 100)
        conn.execute("UPDATE task SET handoff_id = ? WHERE id = ?", (handoff, task_id))
        reply = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="disp", body="어느 쪽?",
                             now=now - 50, reply_to=handoff,
                             choices={"question": "어느 쪽?", "options": [{"label": "A"}, {"label": "B"}],
                                      "show_on_web": True})
    waittab.mark(conn, "web-sid", lanes.REPLY_REASON, now - 40, move=False, reply_id=reply)
    row = next(row for row in _rows(browser_api) if row["id"] == str(task_id))
    assert row["ask"] == {"kind": "reply", "tool": "", "summary": "", "options": ["A", "B"], "note": "reply"}
    assert row["message"] == {"to": "web-sid", "replyTo": handoff}  # 보기 버튼은 이 회신 경로로 보냄
    assert row["reason"].count("어느 쪽?") == 1


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_web_allow_never_reaches_another_prompt_on_screen(browser_api, seeded, monkeypatch):
    from stoner import adapters, remote
    from tests.test_claude_dialog import SCREENS

    conn, _ = seeded
    now = time.time()
    screen, keys = [SCREENS["parallel"]], []
    monkeypatch.setattr(remote, "_surface", lambda conn, sid, ask=None: adapters.Term("cmux", "s:1"))
    monkeypatch.setattr(remote, "_screen", lambda term, lines=40: screen[0])
    monkeypatch.setattr(remote, "_cmux", lambda *args: keys.append(args[-1]) or True)
    with conn:
        _claude_session(conn, "lone-sid", now, title="Two commands")
        _open_wait(conn, "lone-sid", now - 5, tool_use_id="k2")
        for n, name in enumerate(("one", "two"), 1):
            conn.execute("INSERT INTO remote_ask(token, session_id, kind, tool_name, summary, command, state, created_at, wait_key) "
                         "VALUES(?, 'lone-sid', 'permission', 'Bash', ?1, ?1, 'recorded', ?, ?)".replace("?1", f"'touch {name}.txt'"),
                         (f"par{n}", now - 5, f"k{n}"))

    def allow(token):
        status, _, raw = browser_api("/api/sessions/lone-sid/answer", method="POST", same_origin=True, payload={"token": token, "answer": "y"})
        assert status == 200
        return json.loads(raw)["result"]
    assert "could not confirm" in allow("par2") and keys == []
    assert allow("par1") == "✅ Allowed" and keys == ["1"]
    screen[0] = SCREENS["parallel-second"]
    assert allow("par2") == "✅ Allowed" and keys == ["1", "1"]


@pytest.mark.parametrize("browser_api", [False, True], indirect=True)
def test_web_needs_you_lists_prompts_of_sessions_without_tasks(browser_api, seeded, monkeypatch):
    """할 일이 declined 등으로 닫힌 세션의 확인창도 '내 답 필요' 와 세션 탭에 '할 일 없음' 으로 보임."""
    from stoner import remote

    conn, _ = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "lone-sid", now, title="PR review tab")
        declined = tasks.add(conn, "Old review", now - 500, owner="lone-sid")
        tasks.update(conn, declined, now - 400, state="declined")
        _open_wait(conn, "lone-sid", now - 90, tool_use_id="tool-9")
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at, wait_key) "
                     "VALUES ('lone1', 'lone-sid', 'permission', 'Bash', 'gh pr view 230', 'recorded', ?, 'tool-9')", (now - 90,))
        # 끝난 세션의 남은 대기는 안 보임
        conn.execute("INSERT INTO agent_session(session_id,agent,pid,started_at,last_seen_at,ended_at,title) "
                     "VALUES('gone-sid','claude',?,?,?,?,'Gone')", (os.getpid(), now - 300, now - 300, now - 200))
        _open_wait(conn, "gone-sid", now - 250)
    rows = _rows(browser_api)
    lone = next(row for row in rows if row["id"] == "session:lone-sid")
    assert not any(row["id"] == "session:gone-sid" for row in rows)
    assert not any(row["id"] == "session:web-sid" for row in rows)  # 열린 할 일이 있으면 그 할 일 줄로
    assert lone["state"] == "waiting-user" and lone["tone"] == "warn"
    assert lone["reason"].startswith("No task") and "Close the tab if not needed" in lone["reason"]
    assert lone["ask"]["path"] == "/api/sessions/lone-sid/answer" and lone["ask"]["summary"] == "gh pr view 230"
    assert lone["links"][0][:2] == ["sessions", "lone-sid"]
    sessions = _rows(browser_api, "sessions")
    assert any(row["id"] == "lone-sid" and row["cells"][4].startswith("No task") for row in sessions)

    picked = []
    monkeypatch.setattr(remote, "_answer", lambda conn, row, choice, now, **_: (picked.append((row["token"], choice)) or "✅ 허용함", None))
    status, _, raw = browser_api("/api/sessions/lone-sid/answer", method="POST", same_origin=True,
                                 payload={"token": "lone1", "answer": "y"})
    if "token" not in lone["ask"]:  # 보기 전용 화면: 답할 token 을 주지 않고 쓰기도 막음
        assert status == 405 and picked == []
        return
    assert status == 200, raw
    assert json.loads(raw) == {"id": "session:lone-sid", "result": "✅ 허용함", "answered": False} and picked == [("lone1", "y")]
    # 다른 세션의 token 이나 끝난 세션은 거절
    status, _, _ = browser_api("/api/sessions/web-sid/answer", method="POST", same_origin=True,
                               payload={"token": "lone1", "answer": "y"})
    assert status == 404
    status, _, _ = browser_api("/api/sessions/gone-sid/answer", method="POST", same_origin=True,
                               payload={"token": "lone1", "answer": "y"})
    assert status == 404


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_web_tab_prompt_token_only_when_the_screen_check_can_tell_it_apart(browser_api, seeded, monkeypatch):
    """화면 확인(remote._shows)이 창을 가려낼 수 없으면 웹 답 token 을 주지 않음: 같은 대기에 기록된 창이 여럿이거나,
    Bash 명령·파일 이름이 없는 도구(MCP·WebFetch 등). 이미 처리된 창에 보낸 답은 409."""
    from stoner import remote

    conn, _ = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "tab-sid", now)
        task_id = tasks.add(conn, "Tab task", now, owner="tab-sid")
        _open_wait(conn, "tab-sid", now - 30)
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at) "
                     "VALUES ('mcp1', 'tab-sid', 'permission', 'mcp__slack__send', 'post to #general', 'recorded', ?)", (now - 20,))

    def ask():
        return next(row for row in _rows(browser_api) if row["id"] == str(task_id))["ask"]

    assert ask()["note"] == "tab" and "token" not in ask() and ask()["summary"] == "post to #general"
    with conn:
        conn.execute("UPDATE remote_ask SET state = 'done' WHERE token = 'mcp1'")
        for token, at in (("bash1", now - 20), ("bash2", now - 10)):
            conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at) "
                         "VALUES (?, 'tab-sid', 'permission', 'Bash', 'ls', 'recorded', ?)", (token, at))
    assert ask()["note"] == "tab" and "token" not in ask()  # 같은 대기에 창 기록이 둘
    with conn:
        conn.execute("UPDATE remote_ask SET state = 'stale' WHERE token = 'bash1'")
    assert ask()["token"] == "bash2" and "note" not in ask()

    picked = []
    monkeypatch.setattr(remote, "_answer", lambda conn, row, choice, now, **_: (picked.append(row["token"]) or "✅ 허용함", None))

    def answer(token):
        status, _, raw = browser_api(f"/api/tasks/{task_id}/answer", method="POST", same_origin=True,
                                     payload={"token": token, "answer": "y"})
        return status, json.loads(raw)

    for token in ("bash1", "mcp1"):  # stale·done 창: 키를 다시 넣지 않음
        assert answer(token) == (409, {"error": "conflict"})
    assert picked == []
    assert answer("bash2")[0] == 200 and picked == ["bash2"]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_web_tab_screen_shows_the_tab_and_types_only_into_the_same_screen(browser_api, seeded, monkeypatch):
    """기록 없는 창도 웹에서: 탭 화면을 그대로(비밀값 가림) 보여 주고, 키는 넣기 직전 화면 해시가 같을 때만."""
    from stoner import adapters, remote, tabscreen

    conn, _ = seeded
    term = adapters.Term("cmux", "surface:9")
    screen = ["Do you want to proceed?\n❯ 1. Yes\n  2. No   \n  token=abc_credential_that_must_be_masked\n"]
    sent = []
    monkeypatch.setattr(remote, "_surface", lambda conn, sid, ask=None: term if sid == "web-sid" else None)
    monkeypatch.setattr(remote, "_screen", lambda t, lines=40: screen[0])
    monkeypatch.setattr(remote, "_cmux", lambda *args: sent.append(args) or True)

    status, _, raw = browser_api("/api/sessions/web-sid/screen")
    view = json.loads(raw)
    assert status == 200 and "1. Yes" in view["screen"] and view["terminal"] == "cmux"
    assert b"abc_credential_that_must_be_masked" not in raw
    assert view["hash"] == tabscreen.fingerprint(screen[0]) == tabscreen.fingerprint(screen[0].replace("No   ", "No"))
    assert browser_api("/api/sessions/nobody/screen")[0] == 404

    def press(**payload):
        status, _, raw = browser_api("/api/sessions/web-sid/keys", method="POST", same_origin=True, payload=payload)
        return status, json.loads(raw)

    # 넣기 직전 화면이 바뀌었으면 넣지 않고 새 화면을 돌려줌
    old = view["hash"]
    screen[0] = "Do you want to proceed?\n❯ 1. Yes\n  2. Yes, and don't ask again\n  3. No\n"
    status, result = press(hash=old, key="1")
    assert status == 200 and result["sent"] is False and result["error"] == "screenChanged" and sent == []
    assert result["hash"] == tabscreen.fingerprint(screen[0]) and "don't ask again" in result["screen"]
    # 같은 화면이면 넣음: 글자 키는 send --force, 특수 키는 send-key --force. 무엇을 묻는지 읽을 수 없는 창이라 '허용' 이 필요
    assert result["danger"] and press(hash=result["hash"], key="1")[1]["error"] == "confirmDanger" and sent == []
    assert press(hash=result["hash"], key="1", confirm="allow")[1]["sent"] is True
    assert press(hash=result["hash"], key="down")[1]["sent"] is True
    assert press(hash=result["hash"], key="enter", confirm="allow")[1]["sent"] is True
    assert sent == [("send", "--force", "--surface", "surface:9", "1"),
                    ("send-key", "--force", "--surface", "surface:9", "down"),
                    ("send-key", "--force", "--surface", "surface:9", "enter")]
    # 확인창 답 키만: 자유 글·Esc·Tab·모르는 키·모양이 틀린 해시는 거절
    for bad in ({"key": "text", "text": "rm -rf ~"}, {"key": "esc"}, {"key": "tab"}, {"key": "ctrl+c"},
                {"key": "1", "text": "x"}, {"key": "yes"}, {"key": "0"}):
        assert press(hash=result["hash"], **bad)[0] == 400, bad
    assert press(hash="xyz", key="1")[0] == 400
    assert len(sent) == 3
    # 기록·알림: 그 세션에 결과 event
    assert conn.execute("SELECT COUNT(*) FROM event_log WHERE kind = 'web_screen_key'").fetchone()[0] == 3
    notices = conn.execute("SELECT body FROM message WHERE sender = 'stoner' AND to_value = 'web-sid' "
                           "AND kind = 'event'").fetchall()
    assert len(notices) == 2 and "web tab screen" in notices[0][0]
    assert not any("down" in body for body, in notices)  # Navigation is logged but does not wake a session.
    # dispatcher·보호 중인 세션 탭에는 넣지 않음
    with conn:
        conn.execute("INSERT INTO session_guard (session_id, peer, since) VALUES ('web-sid', 'someone', ?)", (time.time(),))
    assert press(hash=result["hash"], key="1") == (403, {"error": "protectedSession"})
    with conn:
        conn.execute("DELETE FROM session_guard")
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', 'web-sid', ?)",
                     (time.time(),))
    assert press(hash=result["hash"], key="1") == (403, {"error": "protectedSession"})
    assert len(sent) == 3


@pytest.mark.parametrize("browser_api", [False], indirect=True)
def test_web_tab_screen_needs_write_mode(browser_api, seeded):
    assert browser_api("/api/sessions/web-sid/screen")[0] == 405


def test_answer_result_is_announced_to_the_session_and_dispatcher(monkeypatch):
    """remote._answer 가 창을 닫는 결과(허용·만료·화면에 없음 등)마다 그 세션과 dispatcher 에 event."""
    from stoner import adapters, remote

    conn = store.connect()
    now = time.time()
    with conn:
        for sid in ("worker", "disp"):
            conn.execute("INSERT INTO agent_session(session_id, agent, pid, started_at, last_seen_at, title) "
                         "VALUES (?, 'claude', ?, ?, ?, ?)", (sid, os.getpid(), now, now, sid))
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at) "
                     "VALUES ('a1', 'worker', 'permission', 'Bash', 'make test', 'sent', ?)", (now,))
    monkeypatch.setattr(remote, "live_dispatcher", lambda conn, live=None: "disp")
    monkeypatch.setattr(remote, "_moved_on", lambda conn, row: False)
    monkeypatch.setattr(remote, "_surface", lambda conn, sid, ask=None: adapters.Term("cmux", "s:1"))
    monkeypatch.setattr(remote, "_screen", lambda term, lines=40: "╭────╮\n│ Bash command │\n│ make test │\n│ Do you want to proceed? │\n│ ❯ 1. Yes │\n╰────╯")
    monkeypatch.setattr(remote, "press", lambda term, kind, choice: True)
    with conn:
        row = remote._rows(conn, "token = 'a1'")[0]
        assert remote._answer(conn, row, "y", now, source="web")[0] == remote.t("✅ 허용함")
    got = conn.execute("SELECT to_value, body FROM message WHERE sender = 'stoner' AND kind = 'event' "
                       "ORDER BY to_value").fetchall()
    assert [to for to, _ in got] == ["disp", "worker"]
    assert all("make test" in body and "→" in body for _, body in got)
    # dispatcher 가 답한 것은 dispatcher 에게 되돌려 알리지 않음
    with conn:
        conn.execute("DELETE FROM message")
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at) "
                     "VALUES ('a2', 'worker', 'permission', 'Bash', 'make lint', 'sent', ?)", (now - 10_000,))
        row = remote._rows(conn, "token = 'a2'")[0]
        remote._answer(conn, row, "n", now, source="dispatcher")  # 만료: 답이 안 들어감
    assert conn.execute("SELECT 1 FROM message WHERE sender = 'stoner'").fetchone() is None
    # 들어가지 않은 '허용' 은 작업 세션이 허락으로 읽을 수 있어 그 세션에는 안 보냄. dispatcher 에는 허락이 아니라고 적음
    monkeypatch.setattr(remote, "_surface", lambda conn, sid, ask=None: None)
    with conn:
        conn.execute("UPDATE remote_ask SET state = 'sent', created_at = ?, answered_at = NULL, answer = NULL WHERE token = 'a2'", (now,))
        remote._answer(conn, remote._rows(conn, "token = 'a2'")[0], "y", now, source="web")
    (to, subject, body), = conn.execute("SELECT to_value, subject, body FROM message WHERE sender = 'stoner'").fetchall()
    assert to == "disp" and subject == "확인창 답 실패" and "허락이나 거부가 아님" in body and "make lint" in body
    conn.close()


def test_write_mode_web_refuses_agent_sessions(monkeypatch):
    """쓰기 모드 웹 주소(토큰)는 확인창에 답할 수 있으니 에이전트 세션 셸에서는 내주지 않음 (보기 전용은 됨)."""
    started = []
    monkeypatch.setattr(top_web, "open_browser", lambda url: True)
    from stoner import top_web_daemon
    monkeypatch.setattr(top_web_daemon, "start", lambda root, interval, writable: started.append(writable) or ("u", False))
    _no_agent_markers(monkeypatch)
    monkeypatch.setenv("CLAUDECODE", "1")
    with pytest.raises(SystemExit, match="CLAUDECODE"):
        top_web.run(None, 5, writable=True)
    assert started == []
    top_web.run(None, 5, writable=False)
    monkeypatch.delenv("CLAUDECODE")
    top_web.run(None, 5, writable=True)
    assert started == [False, True]


def _send_top(api, data, **headers):
    status, _, raw = api("/api/messages", method="POST", same_origin=True,
                         payload={"subject": "", "body": "확인해 줘", **data}, **headers)
    return status, json.loads(raw)


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_top_replies_wake_only_target_after_commit_and_retry_once(browser_api, seeded, monkeypatch):
    from stoner import adapters

    conn, task_id = seeded
    calls = []

    def after_commit(sid):
        with closing(store.connect_readonly(timeout=0.5)) as reader:
            calls.append((sid, reader.execute("SELECT priority FROM message WHERE sender='user'").fetchall()))

    monkeypatch.setattr(adapters, "deliver_later", after_commit)
    row = _rows(browser_api)[0]
    assert row["binding"] == {"task": task_id, "epoch": None}
    draft = {**row["message"], "binding": row["binding"]}
    req = {"X-Stoner-Request": "12345678-1234-4321-8273-123456789abc"}
    status, result = _send_top(browser_api, draft, **req)
    assert status == 200 and calls == [("web-sid", [("wake",)])]
    assert _send_top(browser_api, draft, **req) == (status, result)
    assert _send_top(browser_api, {**draft, "body": "다른 답장"}, **req)[0] == 409
    assert _send_top(browser_api, {**draft, "mode": "note"})[0] == 200
    assert len(calls) == 1 and conn.execute("SELECT COUNT(*) FROM message WHERE sender='user' AND priority='normal'").fetchone()[0] == 1
    assert _send_top(browser_api, {**draft, "mode": "allow"})[0] == 400
    with conn:
        conn.execute("UPDATE task SET owner=NULL WHERE id=?", (task_id,))
    assert _send_top(browser_api, draft)[0] == 409
    assert len(calls) == 1


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_top_stale_epoch_question_or_session_keeps_mail_unsent(browser_api, seeded, monkeypatch):
    from stoner import assignment

    conn, tid = seeded
    now = time.time()
    with conn:
        hid = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="web-sid", body="PRIVATE", now=now-30)
        conn.execute("UPDATE task SET handoff_id=? WHERE id=?", (hid, tid))
        assignment.sync(conn, tid, now-20, handoff_id=hid)
        question = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="disp",
                                body="PRIVATE?", reply_to=hid, now=now-10)
    waittab.mark(conn, "web-sid", lanes.REPLY_REASON, now, move=False, reply_id=question)
    row = _rows(browser_api)[0]
    assert row["binding"] == {"task": tid, "epoch": 1, "question": question}
    draft = {**row["message"], "binding": row["binding"]}
    assert _send_top(browser_api, draft)[0] == 200
    assert conn.execute("SELECT reply_to, refs FROM message WHERE sender='user'").fetchone() == (hid, json.dumps(["#"+question]))
    with conn:
        conn.execute("UPDATE session_wait SET cleared_at=? WHERE session_id='web-sid'", (now,))
    assert _send_top(browser_api, draft)[0] == 409
    draft["binding"] = _rows(browser_api)[0]["binding"]
    with conn:
        conn.execute("UPDATE assignment SET epoch=2 WHERE task_id=?", (tid,))
    assert _send_top(browser_api, draft)[0] == 409
    with conn:
        conn.execute("UPDATE agent_session SET continued_in='other' WHERE session_id='web-sid'")
    assert _send_top(browser_api, {"to": "web-sid"})[0] == 404
    assert conn.execute("SELECT COUNT(*) FROM message WHERE sender='user'").fetchone()[0] == 1


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_top_quote_reply_only_to_an_internal_participant(browser_api, seeded):
    conn, _ = seeded
    with conn:
        mid = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="disp",
                           subject="Review", body="PRIVATE", now=time.time(), reply_to="first")
        _claude_session(conn, "unrelated", time.time())
    messages = {row["id"]: row for row in _rows(browser_api, "messages")}
    assert "message" not in messages["msg"]  # original came from an external channel
    assert messages[mid]["message"] == {"to": "web-sid", "quote": mid}
    assert _send_top(browser_api, {"to": "unrelated", "quote": mid})[0] == 404
    assert _send_top(browser_api, {"to": "web-sid", "quote": "msg"})[0] == 404
    assert _send_top(browser_api, messages[mid]["message"])[0] == 200
    assert conn.execute("SELECT to_type,to_value,reply_to FROM message WHERE sender='user'").fetchone() == ("session", "web-sid", mid)


@pytest.mark.parametrize(("session_title", "role", "task_title", "summary", "expected"), [
    ("Session title", "dispatcher", "Assigned task", "Review the release?", "dispatcher"),
    ("  Session   title  ", None, "Assigned task", "Review the release?", "Assigned task"),
    ("  Session   title  ", None, None, "Review the release?", "Session title"),
    (" ", None, "Assigned task", "Review the release?", "Assigned task"),
    (None, None, None, "Review the release? More details.", "Review the release?"),
    (None, None, None, "\n  배포를 확인할까요？세부 사항입니다.", "배포를 확인할까요？"),
])
def test_response_title_uses_readable_context(browser_api, seeded, monkeypatch, tmp_path,
                                             session_title, role, task_title, summary, expected):
    monkeypatch.setenv("STONER_HOME", str(tmp_path / "stoner-home"))
    conn, tid = seeded
    now = time.time()
    with conn:
        conn.execute("UPDATE agent_session SET title=? WHERE session_id='web-sid'", (session_title,))
        if role:
            conn.execute("INSERT INTO session_role(role,session_id,assigned_at) VALUES(?,'web-sid',?)", (role, now))
        if task_title:
            conn.execute("UPDATE task SET title=? WHERE id=?", (task_title, tid))
        else:
            conn.execute("DELETE FROM task WHERE id=?", (tid,))
        conn.execute("INSERT INTO remote_ask(token,session_id,kind,summary,state,created_at) "
                     "VALUES('private-token','web-sid','question',?,'sent',?)", (summary, now))

    row, = _rows(browser_api, "responses")
    assert row["cells"][1] == expected
    assert row["sessionIdShort"] == "web-sid"
    assert row["cells"][2] == (role or ("Session title" if session_title and session_title.strip() else ""))
    assert row["ask"]["summary"] == summary


def _ask_reply(conn, body, *, title="Partitions", verified=True, **extra):
    """A worker's reply question on a dispatcher assignment, waiting for the user."""
    if not conn.execute("SELECT 1 FROM agent_session WHERE session_id='desk'").fetchone():
        _dispatcher(conn)
    now = time.time() - 60
    with conn:
        root = mailbox.send(conn, kind="handoff", sender="desk", to_type="session", to_value="web-sid",
                            subject=title, body="PRIVATE_ASSIGNMENT", sender_verified=True, now=now)
        mailbox.mark_delivered(conn, [root], "web-sid", "hook-inject", now)
        mailbox.ack(conn, root, "web-sid", now + 1, "accepted")
        question = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="desk",
                                reply_to=root, body=body, sender_verified=verified, now=now + 2, **extra)
    waittab.mark(conn, "web-sid", lanes.REPLY_REASON, now + 3, move=False, reply_id=question)
    return root, question


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_the_shared_token_alone_cannot_act_as_the_user(browser_api, closed_prompt, monkeypatch):
    """token 은 제어 파일에 있어 작업 세션도 읽을 수 있음: 자기 확인창에 답하거나 사용자 이름으로 쓰지 못하게."""
    from stoner import adapters, remote
    conn, now, _ = closed_prompt
    keys = []
    monkeypatch.setattr(remote, "_surface", lambda *a: adapters.Term("cmux", "SURF"))
    monkeypatch.setattr(remote, "_screen", lambda *a, **k: "│ Bash command │\n│   source .env; ./db-shell hunter2 shop │\n│ Do you want to proceed? │\n│ ❯ 1. Yes │\n│   2. No │")
    monkeypatch.setattr(remote, "_cmux", lambda *a: keys.append(a) or True)
    with conn:
        _closed_prompt(conn, now, created_at=now - 5, summary="source .env; ./db-shell hunter2 shop", command="source .env; ./db-shell hunter2 shop",
                       danger=remote.SECRET)
    ours, = [row["ask"] for row in _rows(browser_api, "responses") if row.get("ask", {}).get("token")]
    assert "hunter2" in ours["summary"] and ours["keys"]
    shown = [row["ask"] for row in _rows(browser_api, "responses", operator=False)]
    assert [ask["note"] for ask in shown] == ["connect"] and not shown[0].keys() & {"token", "keys", "screen", "listed"}
    for path in ("/api/responses", "/api/tasks", "/api/sessions", "/api/board", "/api/linked/sessions/tab-sid"):
        raw = browser_api(path, operator=False)[2]
        assert b"hunter2" not in raw and b"old1" not in raw and b"/keys" not in raw, path
    assert b"hunter2" in browser_api(ours["screen"])[2]
    status, _, raw = browser_api(ours["screen"], operator=False)
    assert (status, json.loads(raw)) == (403, {"error": "operatorRequired"})
    answer = {"token": "old1", "answer": "n"}
    for path, payload in ((ours["path"], answer), ("/api/sessions/tab-sid/answer", answer), ("/api/tasks/1/answer", answer),
                          (ours["keys"], {"hash": "0" * 64, "key": "1"}), ("/api/sessions/tab-sid/review", {"since": 1.0}), ("/api/clean/apply", {"ids": ["x"], "confirm": True}),
                          ("/api/messages", {"to": "tab-sid", "subject": "", "body": "go"}),
                          ("/api/settings", {"key": "lang", "value": "en", "version": "ko"}), ("/api/anything-new", {})):
        status, _, raw = browser_api(path, method="POST", same_origin=True, operator=False, payload=payload)
        assert (status, json.loads(raw)) == (403, {"error": "operatorRequired"}), path
    assert keys == [] and conn.execute("SELECT answer FROM remote_ask").fetchone() == (None,)
    status, _, _ = browser_api("/api/memos", method="POST", same_origin=True, operator=False,
                               payload={"title": "note", "body": "", "kind": "note", "priority": "normal"})
    assert status != 403


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_reply_question_is_readable_only_in_the_operator_browser(browser_api, seeded):
    conn, other = seeded
    _ask_reply(conn, "Two options.\n\n1. Start with 24?\n2. Keep 7 days? token=abc_credential_that_must_be_masked ok?")
    tid, = conn.execute("SELECT id FROM task WHERE title='Partitions'").fetchone()
    shared, = _rows(browser_api, "responses", operator=False)
    # The session also owns another open task. The question decides which one is named.
    assert shared["cells"][1:3] == ["Partitions", "Web task"] and shared["taskNumber"] == tid != other
    assert "question" not in shared and "Start with 24" not in json.dumps(_rows(browser_api, operator=False))
    row, = _personal(browser_api, "/api/responses")[1]["rows"]
    assert row["question"].startswith("Two options.") and row["reason"] == "Start with 24?"
    assert "abc_credential" not in json.dumps(row)
    task = next(r for r in _personal(browser_api, "/api/tasks")[1]["rows"] if r["id"] == str(tid))
    assert task["reason"].endswith(" · Start with 24?")
    # The copy for the operator never reaches the cached rows.
    assert "question" not in _rows(browser_api, "responses", operator=False)[0]
    with conn:
        conn.execute("INSERT INTO session_guard(session_id,peer,since) VALUES('web-sid','other',0)")
    assert "question" not in _personal(browser_api, "/api/responses")[1]["rows"][0]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_reply_question_never_replaces_another_request(browser_api, seeded, dispatcher_page):
    conn, other = seeded
    with conn:
        conn.execute("DELETE FROM task WHERE id=?", (other,))
    _ask_reply(conn, "Questions\n1. Start with 24?\n2. Keep 7 days?")
    with conn:
        for token, kind, tool, summary in (("p", "permission", "Bash", "git push origin main"),
                                           ("q", "question", None, "Delete the old cluster?")):
            conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,state,created_at) "
                         "VALUES(?,'web-sid',?,?,?,'sent',?)", (token, kind, tool, summary, time.time()))
    rows = {row["ask"]["kind"]: row for row in _personal(browser_api, "/api/responses")[1]["rows"]}
    assert rows["reply"]["decisions"] == ["Start with 24?", "Keep 7 days?"]
    for kind, said in (("permission", "git push origin main"), ("question", "Delete the old cluster?")):
        assert said in rows[kind]["reason"] and "Start with 24" not in json.dumps(rows[kind])
    task, = (r for r in _personal(browser_api, "/api/tasks")[1]["rows"] if r["cells"][2] == "Partitions")
    assert "Start with 24" not in task["reason"]

    page, expect = dispatcher_page
    page.goto(page.url.split("#")[0] + "?view=responses")
    page.locator("#rows tr[data-id]").filter(has_text="git push").locator(".row-title").click()
    expect(page.locator(".task-ask .approval-summary")).to_have_text("Command to rungit push origin main")
    expect(page.locator(".task-ask")).not_to_contain_text("Start with 24?")


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_shared_choice_keeps_its_question_above_its_buttons(browser_api, seeded, dispatcher_page):
    conn, _ = seeded
    _ask_reply(conn, "Compared both.\n\nQuestions\n1. Start with 24?", choices={
        "question": "Which database?", "show_on_web": True, "options": [{"label": "Postgres"}, {"label": "MySQL"}]})
    row, = _personal(browser_api, "/api/responses")[1]["rows"]
    assert "Which database?" in row["reason"] and "decisions" not in row
    page, expect = dispatcher_page
    page.goto(page.url.split("#")[0] + "?view=responses")
    page.locator("#rows .row-title").click()
    expect(page.locator(".task-ask > p").first).to_have_text("Which database?")
    expect(page.locator(".response-original p")).to_contain_text("Compared both.")
    expect(page.locator(".task-ask > button").first).to_have_text("1. Postgres")


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_long_report_keeps_the_closing_question(browser_api, seeded):
    body = "Why is it slow?\n" + "Detail line\n" * 500 + "token=abc_credential_that_must_be_masked\nShall I drop the old table?"
    _ask_reply(seeded[0], body, body_limit=None)
    row, = _personal(browser_api, "/api/responses")[1]["rows"]
    assert row["reason"] == "Shall I drop the old table?"
    assert row["question"].startswith("Why is it slow?") and row["question"].endswith("Shall I drop the old table?")
    assert "[…]" in row["question"] and len(row["question"]) < 4000 and "abc_credential" not in json.dumps(row)


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_unverified_question_stays_hidden_and_unmatched_wait_names_the_session(browser_api, seeded):
    conn, _ = seeded
    _ask_reply(conn, "PRIVATE_UNVERIFIED?", verified=False)
    row, = _personal(browser_api, "/api/responses")[1]["rows"]
    assert "question" not in row and "PRIVATE_UNVERIFIED" not in json.dumps(row)
    with conn:
        conn.execute("UPDATE session_wait SET reply_id='gone' WHERE session_id='web-sid'")
    row, = _rows(browser_api, "responses")
    assert row["cells"][1] == "Web task" and "taskNumber" not in row


@pytest.mark.parametrize(("body", "items", "expected"), [
    ("Done.\n\n1. Start?\n2. Keep?", [], "Start?"),
    ("Why now?\nBecause.\n**Merge it?**", [], "Merge it?"),
    ("Done.\nWaiting for you.", [], "Done."),
    ("Report", ["First decision"], "First decision"),
    ("## 결과\n\n테스트 40건 통과.\n\npush 승인이 필요합니다.", [], "push 승인이 필요합니다."),
    ("비교를 마쳤습니다.\n\n24개로 진행할까요.", [], "24개로 진행할까요."),
    ("정리했습니다.\n\n24개로 할까요?!", [], "24개로 할까요?!"),
    ("Work is done.\n\nOnce you approve, I will push the branch.", [], "Once you approve, I will push the branch."),
    ("왜 느렸을까?\n원인은 잠금입니다.\n\n운영 배포 승인 부탁드립니다.", [], "운영 배포 승인 부탁드립니다."),
    ("처리량을 비교했습니다. " * 10 + "24개로 할까요?", [], "24개로 할까요?"),
    ("x" * 120 + "?", [], "x" * 100 + "…"),
    ("", [], ""),
])
def test_question_line_picks_what_is_asked(body, items, expected):
    assert top_web_data.question_line(body, items) == expected


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_response_detail_shows_the_question_next_to_the_answer_box(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    find = page.locator
    _ask_reply(seeded[0], "Compared both.\n\nQuestions\n1. Start with 24?\n2. Keep 7 days?")
    page.goto(page.url.split("#")[0] + "?view=responses")
    row = find("#rows tr[data-id]")
    expect(row).to_contain_text("Start with 24?")
    row.locator(".row-title").click()
    expect(find("#detail-title")).to_have_text("Partitions")
    expect(find(".response-questions li")).to_have_text(["Start with 24?", "Keep 7 days?"])
    expect(find(".response-original p")).to_contain_text("Compared both.")
    expect(find("#reply-target")).to_contain_text("Web task")
    expect(find("#reply-body")).to_be_visible()


@pytest.mark.parametrize("browser_api", [True, False], indirect=True)
def test_response_leads_with_numbered_decisions_and_keeps_context(browser_api, seeded):
    conn, _ = seeded
    now = time.time()
    question = ("긴 현황 보고입니다.\n1. 작업 요약\n2. 참고 사항\n\n**결정해 주실 것**\n"
                "1. 검토를 맡길까요?\n2. PR을 만들까요?\n3. token=abc_credential_that_must_be_masked 확인?")
    with conn:
        conn.execute("INSERT INTO remote_ask(token,session_id,kind,summary,state,created_at) "
                     "VALUES('q-detail','web-sid','question',?,'sent',?)", (question, now))
    row, = _rows(browser_api, "responses")
    assert row["openedAt"] == now and row["cells"][1:3] == ["Visible task", "Web task"]
    assert row["decisions"][:2] == ["검토를 맡길까요?", "PR을 만들까요?"]
    assert len(row["decisions"]) == 3 and row["reason"] == "검토를 맡길까요?"
    assert row["ask"]["summary"].startswith("긴 현황") and "abc_credential" not in json.dumps(row)
    assert ("token" in row["ask"]) == ("message" in row)


@pytest.mark.parametrize(("summary", "expected"), [
    ("Report\n## Questions\n1) Pick a date?\n2) Which file?", ["Pick a date?", "Which file?"]),
    ("요약\n**결정해 주실 사항**:\n1. 지금 시작할까요?", ["지금 시작할까요?"]),
    ("### 결정이 필요한 사항\n1. 진행?\n2. 보류?", ["진행?", "보류?"]),
    ("결정할 것\n1. A와 B 중 어느 쪽인가요?", ["A와 B 중 어느 쪽인가요?"]),
    ("결정 필요:\n1. 다음 단계로 갈까요?", ["다음 단계로 갈까요?"]),
    ("확인해주실 것：\n1) 어느 브랜치인가요?", ["어느 브랜치인가요?"]),
    ("**Decision   required**\n1. Start now?", ["Start now?"]),
    ("Decisions required:\n1. Which worker?", ["Which worker?"]),
    ("이미 결정한 사항\n1. 기존 일정 유지", []),
    ("결정이 필요한 사항 없음\n1. 작업 결과", []),
    ("결정 필요 여부 검토\n1. 다음 단계", []),
    ("No decisions required\n1. Finished", []),
    ("결정이 필요한 사항\n2. 둘째?", []),
    ("질문\n1. 첫째?\n3. 셋째?", []),
    ("참고\n1. 첫째\n2. 둘째", []),
    ("결정할 사항\n1. 진행하나요?\n중요한 전제 조건입니다.", []),
    ("결정할 사항\n1. 첫째?\n2. 둘째?\n이후 설명", []),
    ("결정해 주실 것\n1. 검토할까요?\n2. 잘린 항목…", []),
    ("전체 내용을 그대로 보여 주세요.", []),
])
def test_response_decisions_only_for_explicit_lists(summary, expected):
    assert top_web_data._decisions(summary) == expected


@pytest.mark.parametrize("browser_api", [True, False], indirect=True)
def test_responses_missing_reply_details_do_not_break_other_questions(browser_api, seeded, monkeypatch):
    conn, _ = seeded
    now = time.time()
    waittab.mark(conn, "web-sid", lanes.REPLY_REASON, now - 10, move=False)
    with conn:
        conn.execute("INSERT INTO remote_ask(token,session_id,kind,summary,state,created_at) "
                     "VALUES('other','web-sid','question','Still open?','sent',?)", (now,))
    monkeypatch.setattr(top_web_data, "_attach_reply", lambda *_: None)
    missing, question = _rows(browser_api, "responses")
    assert missing["cells"][1] == "Web task" and "waitSince" not in missing.get("message", {})
    assert question["ask"]["summary"] == "Still open?"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_response_short_id_and_answer_path_use_the_same_full_session(browser_api, seeded, monkeypatch):
    from stoner import remote

    conn, _ = seeded
    now = time.time()
    sid = "a1111111-2222-4333-8444-5555bbbbbbbb"
    with conn:
        _claude_session(conn, sid, now)
        conn.execute("INSERT INTO session_role(role,session_id,assigned_at) VALUES('dispatcher',?,?)", (sid, now))
        conn.execute("INSERT INTO remote_ask(token,session_id,kind,summary,state,created_at) "
                     "VALUES('which',?,'question','Proceed?','sent',?)", (sid, now))
    row, = _rows(browser_api, "responses")
    assert row["dispatcher"] and row["sessionIdShort"] == "a1111111" == row["message"]["to"][:8]
    assert row["message"]["to"] == sid and row["ask"]["path"] == f"/api/sessions/{sid}/answer"
    monkeypatch.setattr(remote, "_type_answer", lambda *_: pytest.fail("answer sent to a different session"))
    for recipient in ("web-sid", sid[:8], sid[-8:]):
        status, _, _ = browser_api(f"/api/sessions/{recipient}/answer", method="POST", same_origin=True,
                                   payload={"token": row["ask"]["token"], "answer": "ok"})
        assert status == 404


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_response_text_records_success_only_on_delivery(browser_api, seeded, monkeypatch):
    from stoner import remote

    conn, _ = seeded
    now = time.time()
    with conn:
        for token in ("first", "other"):
            conn.execute("INSERT INTO remote_ask(token,session_id,kind,summary,state,created_at) "
                         "VALUES(?,'web-sid','question',?,'sent',?)", (token, token, now))
    ask = next(row["ask"] for row in _rows(browser_api, "responses") if row["ask"]["summary"] == "first")
    pasted = []
    monkeypatch.setattr(remote, "_surface", lambda *_: type("Term", (), {"kind": "cmux"})())
    monkeypatch.setattr(remote, "type_in", lambda _, body: pasted.append(body) or len(pasted) > 1)
    body = "1. 먼저 검토\n2. 다음 주 결정"

    def reply():
        status, _, data = browser_api(ask["path"], method="POST", same_origin=True,
                                      payload={"token": ask["token"], "answer": body})
        return status, json.loads(data)

    assert reply()[1]["answered"] is False
    assert len(_rows(browser_api, "responses")) == 2
    assert reply()[1]["answered"] is True
    assert reply()[0] == 409 and pasted == [body, body]
    remaining, = _rows(browser_api, "responses")
    assert remaining["ask"]["token"] == "other"
    assert not conn.execute("SELECT 1 FROM message WHERE sender='user'").fetchone()


@pytest.mark.parametrize("browser_api", [True, False], indirect=True)
def test_response_title_keeps_private_reply_body_out_of_web(browser_api, seeded):
    conn, tid = seeded
    now = time.time()
    with conn:
        conn.execute("UPDATE agent_session SET title=NULL WHERE session_id='web-sid'")
        conn.execute("DELETE FROM task WHERE id=?", (tid,))
        reply = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="disp",
                             body="PRIVATE_REPLY_BODY?", reply_to="original", now=now)
    waittab.mark(conn, "web-sid", lanes.REPLY_REASON, now, move=False, reply_id=reply)

    row, = _rows(browser_api, "responses")
    assert row["cells"][1] == "Waiting for your reply"
    assert row["sessionIdShort"] == "web-sid"
    assert "PRIVATE_REPLY_BODY" not in json.dumps(row)
    assert "waitSince" not in row.get("message", {})
    if "message" in row:
        assert row["ask"]["note"] == "replyMissing"


def _waiting_reply(conn, tid, now):
    from stoner import assignment

    with conn:
        hid = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="web-sid",
                           body="original", now=now - 20)
        conn.execute("UPDATE task SET handoff_id=? WHERE id=?", (hid, tid))
        assignment.sync(conn, tid, now - 18, handoff_id=hid)
        qid = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="disp",
                           reply_to=hid, body="PRIVATE_TEXT?", now=now - 10)
        tasks.add(conn, "Unrelated", now - 2, owner="web-sid")
    waittab.mark(conn, "web-sid", lanes.REPLY_REASON, now, move=False, reply_id=qid)
    return hid, qid


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_needs_you_replies_to_the_waiting_message_and_rejects_stale_targets(browser_api, seeded, monkeypatch):
    from stoner import adapters

    conn, tid = seeded
    now = time.time()
    monkeypatch.setattr(adapters, "deliver_later", lambda *_: None)
    hid, qid = _waiting_reply(conn, tid, now)
    row, = _rows(browser_api, "responses")
    assert "PRIVATE_TEXT" not in json.dumps(row)
    assert row["message"]["waitSince"] == now and row["binding"]["question"] == qid
    draft = {**row["message"], "binding": row["binding"]}
    for wrong in [{"waitSince": now - 1}, {"binding": None}, {"quote": qid}, {"mode": "note"},
                  {"binding": {**row["binding"], "epoch": 0}}, {"replyTo": qid}]:
        assert _send_top(browser_api, {**draft, **wrong})[0] in (400, 409)
    with conn:
        conn.execute("UPDATE session_wait SET reply_id=NULL WHERE session_id='web-sid'")
    assert _send_top(browser_api, draft)[0] == 409
    with conn:
        conn.execute("UPDATE session_wait SET reply_id=? WHERE session_id='web-sid'", (qid,))
    assert not conn.execute("SELECT 1 FROM message WHERE sender='user'").fetchone()
    first = {"X-Stoner-Request": "11111111-1234-4321-8273-123456789abc"}
    second = {"X-Stoner-Request": "22222222-1234-4321-8273-123456789abc"}
    status, result = _send_top(browser_api, draft, **first)
    assert status == 200
    assert conn.execute("SELECT kind,to_type,to_value,reply_to FROM message WHERE id=?",
                        (result["id"],)).fetchone() == ("event", "session", "web-sid", qid)
    assert not conn.execute("SELECT 1 FROM outbound").fetchone()
    # Retry with the same request ID still returns its receipt. Another tab cannot answer again.
    assert _send_top(browser_api, draft, **first) == (status, result)
    assert _send_top(browser_api, {**draft, "body": "다른 탭의 답"}, **second) == (409, {"error": "targetChanged"})
    assert _send_top(browser_api, draft)[0] == 409
    assert _rows(browser_api, "responses") == []
    assert conn.execute("SELECT count(*) FROM message WHERE sender='user'").fetchone() == (1,)

    # The direct parent is the question. Its assignment still owns both sides of the conversation.
    mid = result["id"]
    with conn:
        mailbox.mark_delivered(conn, [mid], "web-sid", "hook-inject", now + 1)
        follow = mailbox.send(conn, kind="reply", sender="web-sid", to_type="top", to_value=mid,
                              reply_to=mid, body="I have the answer", now=now + 2)
    status, _, raw = browser_api("/api/sessions/web-sid/conversation")
    assert status == 200 and b"PRIVATE_TEXT" not in raw
    history = {m["id"]: m for m in json.loads(raw)["rows"]}
    assert history[mid]["parent"] == qid and history[follow]["parent"] == mid
    assert history[mid]["root"] == history[follow]["root"] == hid
    context = {"to": "web-sid", "replyTo": hid, "binding": {"task": tid, "epoch": 1}}
    assert _send_top(browser_api, {**context, "quote": follow})[0] == 200
    assert not conn.execute("SELECT 1 FROM outbound").fetchone()


@pytest.fixture
def answered(browser_api, seeded, monkeypatch):
    """40분 기다린 회신 질문에 웹에서 답한 뒤. (질문한 일, 답 ID, 내 응답의 진행 목록, 할 일 줄)"""
    from stoner import adapters

    conn, tid = seeded
    monkeypatch.setattr(adapters, "deliver_later", lambda *_: None)
    now = time.time()
    _waiting_reply(conn, tid, now - 2400)
    _turn_state(conn, prompted=now - 2500, ended=now - 2400)
    row, = _rows(browser_api, "responses")
    status, result = _send_top(browser_api, {**row["message"], "binding": row["binding"], "body": "PRIVATE_ANSWER"})
    assert status == 200

    def progress():
        shared, raw = browser_api("/api/responses", operator=False)[2], browser_api("/api/responses")[2]
        assert b"PRIVATE_ANSWER" not in shared and b"PRIVATE_REPLY" not in shared + raw
        items = json.loads(raw)["answered"]
        assert all(item.pop("said") == "PRIVATE_ANSWER" for item in items)  # 답한 사람의 브라우저에만
        return items

    def task_row(ref=tid):
        return next(row for row in _rows(browser_api) if row["id"] == str(ref))
    return conn, tid, result["id"], progress, task_row


def _turn_state(conn, *, prompted, ended=None):
    with conn:
        conn.execute("UPDATE agent_session SET last_prompt_at=?, last_seen_at=?, turn_ended_at=? WHERE session_id='web-sid'",
                     (prompted, max(prompted, ended or 0), ended))


def _deliver(conn, mid, adapter="hook-inject", at=None):
    with conn:
        mailbox.mark_delivered(conn, [mid], "web-sid", adapter, at or time.time())


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_needs_you_follows_an_answer_until_the_worker_moves_again(answered):
    conn, tid, mid, progress, task_row = answered
    item, = progress()
    assert (item["stage"], item["title"], item["task"], item["stopped"]) == ("sent", "Visible task", str(tid), "40m")
    assert task_row()["answered"] == "ok" and "not read yet" in task_row()["reason"] and not task_row()["quiet"]
    _deliver(conn, mid)
    assert progress()[0]["stage"] == "read" and "working again" not in task_row()["reason"]
    _turn_state(conn, prompted=time.time())
    assert progress()[0]["stage"] == "working" and "working again" in task_row()["reason"]
    with conn:
        hid, = conn.execute("SELECT handoff_id FROM task WHERE id=?", (tid,)).fetchone()
        mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="disp", reply_to=hid,
                     body="PRIVATE_REPLY", now=time.time())
    assert progress()[0]["stage"] == "replied"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
@pytest.mark.parametrize("adapter", ["codex-queue", "cmux-message", "herdr-prompt"])
def test_a_queued_answer_is_not_read_until_a_new_turn_starts(answered, adapter):
    conn, _, mid, progress, task_row = answered
    _deliver(conn, mid, adapter)
    assert progress()[0]["stage"] == "sent" and "not read yet" in task_row()["reason"]
    _turn_state(conn, prompted=time.time() + 1)
    assert progress()[0]["stage"] == "working"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_a_woken_claude_worker_counts_as_working_after_its_first_tool(answered):
    """쉬던 Claude 를 깨운 턴에는 UserPromptSubmit 이 없음: last_prompt_at 이 그대로."""
    conn, _, mid, progress, task_row = answered
    now = time.time()
    _deliver(conn, mid, "claude-rewake", at=now - 120)
    assert progress()[0]["stage"] == "read"
    with conn:
        conn.execute("UPDATE agent_session SET last_seen_at=? WHERE session_id='web-sid'", (now - 100,))
    assert progress()[0]["stage"] == "working" and "working again" in task_row()["reason"]
    with conn:
        conn.execute("UPDATE agent_session SET turn_ended_at=? WHERE session_id='web-sid'", (now - 90,))
    assert progress()[0]["stage"] == "read"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_a_later_prompt_does_not_bring_an_old_answer_back(answered):
    conn, _, mid, progress, task_row = answered
    _age_answer(conn, mid, 2400)
    _deliver(conn, mid, "codex-queue", at=time.time() - 2390)
    _turn_state(conn, prompted=time.time(), ended=time.time() - 2000)  # 답을 읽은 턴은 이미 끝남
    assert progress() == [] and "answered" not in task_row()


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_a_queued_answer_read_late_is_shown_from_then(answered):
    conn, _, mid, progress, task_row = answered
    _age_answer(conn, mid, 2400)
    _deliver(conn, mid, "codex-queue", at=time.time() - 2390)
    assert progress()[0]["stage"] == "late"
    _turn_state(conn, prompted=time.time() - 60, ended=time.time() - 4000)
    assert progress()[0]["stage"] == "working" and "working again" in task_row()["reason"]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_an_answer_read_hours_later_still_says_so(answered):
    conn, _, mid, progress, _ = answered
    _age_answer(conn, mid, 2 * 3600)
    assert progress()[0]["stage"] == "late"
    _deliver(conn, mid)
    assert progress()[0]["stage"] == "read"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_news_hours_later_does_not_bring_an_old_answer_back(answered):
    """중단된 턴은 끝난 기록이 없어 다음 프롬프트가 답을 읽은 턴처럼 보임. 몇 시간 뒤의 회신도 새 소식이 아님."""
    conn, _, mid, progress, task_row = answered
    _age_answer(conn, mid, 6 * 3600)
    _deliver(conn, mid, "codex-queue", at=time.time() - 6 * 3600 + 10)
    _turn_state(conn, prompted=time.time(), ended=time.time() - 7 * 3600)
    assert progress() == [] and "answered" not in task_row()
    with conn:
        mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="disp", reply_to=mid,
                     body="PRIVATE_REPLY", now=time.time())
    assert progress() == []


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_a_long_woken_turn_stays_working_in_the_task_list(answered):
    conn, _, mid, progress, task_row = answered
    _age_answer(conn, mid, 1200)
    _deliver(conn, mid, "claude-rewake", at=time.time() - 1190)
    with conn:
        conn.execute("UPDATE agent_session SET last_seen_at=? WHERE session_id='web-sid'", (time.time() - 2,))
    assert progress() == [] and task_row()["state"] == "working" and "answered" not in task_row()
    with conn:
        mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="disp", reply_to=mid,
                     body="PRIVATE_REPLY", now=time.time() - 10)
    assert progress()[0]["stage"] == "replied" and task_row()["state"] == "working"  # 중간 회신 뒤에도 일하는 중


@pytest.mark.parametrize("browser_api", [True], indirect=True)
@pytest.mark.parametrize("end", ["UPDATE agent_session SET ended_at=:now WHERE session_id='web-sid'",
                                 "UPDATE task SET state='failed', done_at=:now"])
def test_a_reply_after_the_answer_is_kept_when_the_work_ends(answered, end):
    conn, _, mid, progress, _ = answered
    _deliver(conn, mid)
    with conn:
        mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="disp", reply_to=mid,
                     body="PRIVATE_REPLY", now=time.time() + 1)
        conn.execute(end, {"now": time.time() + 2})
    assert progress()[0]["stage"] == "replied"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_an_answer_to_finished_work_says_so(answered):
    conn, tid, mid, progress, _ = answered
    _deliver(conn, mid)
    with conn:
        conn.execute("UPDATE task SET state='done', done_at=? WHERE id=?", (time.time() + 1, tid))
    assert progress()[0]["stage"] == "done"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_the_waited_time_uses_the_page_language(answered, monkeypatch):
    from stoner import i18n

    _, _, _, progress, _ = answered
    monkeypatch.setattr(i18n, "_cache", dict.fromkeys(i18n._cache, "ko") | {str(store.db_path()): "ko"})  # 서버가 뜬 뒤 언어를 바꿈
    monkeypatch.delenv("STONER_LANG", raising=False)
    assert i18n.lang() == "ko"
    assert progress()[0]["stopped"] == "40m"


@pytest.mark.parametrize("quoted", [False, True])
def test_answers_from_the_terminal_are_followed(seeded, quoted):
    from stoner import answers, top_message

    conn, tid = seeded
    now = time.time()
    if quoted:  # 물은 회신을 인용해 답함
        hid, qid = _waiting_reply(conn, tid, now - 120)
        extra = {"quote": qid, "reply_to": hid}
    else:  # 글로 물은 대기. 이 세션의 열린 일은 하나
        waittab.mark(conn, "web-sid", lanes.ASK_REASON, now - 120, move=False)
        extra = {}
    bound = top_message.binding(conn, tasks.get(conn, tid))
    with conn:
        mid, _ = top_message.send(conn, "web-sid", "24", now, bound=bound, **extra)
    answer, = answers.recent(conn, now)
    assert (answer.id, answer.task, round(answer.stopped)) == (mid, tid, 120)
    open_wait = conn.execute("SELECT 1 FROM session_wait WHERE session_id='web-sid' AND cleared_at IS NULL").fetchone()
    assert open_wait is None  # 글 질문도 첫 답이 닫음: 다른 창에서 한 번 더 답할 수 없게


def test_a_plain_question_is_not_tied_to_one_of_several_tasks(seeded):
    from stoner import answers, top_message

    conn, tid = seeded
    now = time.time()
    with conn:
        tasks.add(conn, "Another", now, owner="web-sid")
    waittab.mark(conn, "web-sid", lanes.ASK_REASON, now - 120, move=False)
    with conn:
        top_message.send(conn, "web-sid", "24", now, bound=top_message.binding(conn, tasks.get(conn, tid)))
    assert answers.recent(conn, now) == []


def _age_answer(conn, mid, seconds):
    with conn:
        conn.execute("UPDATE event_log SET ts=ts-? WHERE kind='top_message' AND json_extract(payload, '$.id')=?", (seconds, mid))
        conn.execute("UPDATE message SET created_at=(SELECT ts FROM event_log WHERE json_extract(payload, '$.id')=message.id) WHERE id=?", (mid,))


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_an_unread_answer_warns_and_a_late_reading_still_shows(answered):
    conn, _, mid, progress, task_row = answered
    _age_answer(conn, mid, 1200)
    assert progress()[0]["stage"] == "late" and task_row()["answered"] == "late" and "unread for 20m" in task_row()["reason"]
    _deliver(conn, mid)
    _turn_state(conn, prompted=time.time())
    assert progress()[0]["stage"] == "working"
    with conn:
        conn.execute("UPDATE delivery SET delivered_at=delivered_at-1000 WHERE message_id=?", (mid,))
    assert progress() == [] and "answered" not in task_row()


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_answer_progress_stops_when_the_work_moves_on(answered):
    conn, tid, mid, progress, _ = answered
    with conn:
        conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id='web-sid'", (time.time(),))
    assert progress()[0]["stage"] == "ended"
    with conn:
        conn.execute("UPDATE agent_session SET ended_at=NULL, agent='claude', pid=999999 WHERE session_id='web-sid'")
    assert progress()[0]["stage"] == "ended"
    _age_answer(conn, mid, 1200)  # 종료 기록 없이 죽은 세션도 계속 남지 않음
    assert progress() == []
    _age_answer(conn, mid, -1200)
    with conn:
        conn.execute("UPDATE task SET owner='other-sid' WHERE id=?", (tid,))
    assert progress() == []
    with conn:
        conn.execute("UPDATE task SET owner='web-sid', state='done' WHERE id=?", (tid,))
    assert progress() == []


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_only_the_answered_question_counts_as_stopped_work(answered, browser_api):
    """같은 세션의 다른 일에 보낸 지시는 답이 아님: '멈춰 있던 일' 로도, '답 보냄' 으로도 보이지 않음."""
    from stoner import assignment

    conn, tid, _, progress, task_row = answered
    now = time.time()
    with conn:
        hid = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="web-sid", body="x", now=now - 30)
        other = tasks.add(conn, "Never asked", now - 30, owner="web-sid", handoff_id=hid)
        assignment.sync(conn, other, now - 29, handoff_id=hid)
    context = {"to": "web-sid", "replyTo": hid, "binding": {"task": other, "epoch": 1}, "body": "Also add a test"}
    assert _send_top(browser_api, context)[0] == 200
    assert [item["task"] for item in progress()] == [str(tid)]
    assert "answered" not in task_row(other)


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_an_answer_from_the_task_page_ends_the_wait_too(browser_api, seeded, monkeypatch):
    from stoner import adapters

    conn, tid = seeded
    monkeypatch.setattr(adapters, "deliver_later", lambda *_: None)
    _waiting_reply(conn, tid, time.time() - 20)
    row = next(row for row in _rows(browser_api) if row["id"] == str(tid))
    assert _send_top(browser_api, {**row["message"], "binding": row["binding"]})[0] == 200
    item, = json.loads(browser_api("/api/responses")[2])["answered"]
    assert item["task"] == str(tid) and "stopped" not in item  # twenty seconds is not stopped work
    assert _rows(browser_api, "responses") == []


@pytest.mark.parametrize("target", [("role", "dispatcher"), ("session", "disp")])
def test_terminal_answer_still_reaches_a_question_addressed_to_a_role(seeded, target):
    from stoner import top_message

    conn, tid = seeded
    now = time.time()
    hid, qid = _waiting_reply(conn, tid, now)
    with conn:
        conn.execute("UPDATE message SET to_type=?, to_value=? WHERE id=?", (*target, qid))
        mid, _ = top_message.send(conn, "web-sid", "24", now + 1, reply_to=hid, bound=top_message.binding(conn, tasks.get(conn, tid)))
    assert conn.execute("SELECT reply_to FROM message WHERE id=?", (mid,)).fetchone()[0] in (hid, qid)


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_answer_page_shows_the_stopped_work_moving_again(browser_api, seeded, dispatcher_page, monkeypatch):
    from stoner import adapters

    page, expect = dispatcher_page
    conn, tid = seeded
    monkeypatch.setattr(adapters, "deliver_later", lambda *_: None)
    now = time.time()
    _waiting_reply(conn, tid, now - 2400)
    _turn_state(conn, prompted=now - 2500, ended=now - 2400)
    page.goto(page.url.split("#")[0] + "?view=responses")
    page.locator("#rows tr[data-id] .row-title").click()
    page.locator("#reply-body").fill("Yes, start with 24")
    page.locator("#reply-body").press("Enter")
    row = page.locator("#answered button")
    expect(page.locator("#answered-news")).to_contain_text("Waiting to be read")
    expect(row).to_have_attribute("data-stage", "sent")
    expect(row).to_contain_text("Visible task")
    expect(row.locator("q")).to_have_text("Yes, start with 24")
    page.reload()  # it does not depend on this page's memory
    expect(row).to_have_attribute("data-stage", "sent")
    expect(row.locator("q")).to_have_text("Yes, start with 24")
    expect(page.locator("#answered-news")).to_be_empty()  # already there when the page opened
    row.focus()
    mid, = conn.execute("SELECT id FROM message WHERE sender='user' AND to_value='web-sid' ORDER BY created_at DESC").fetchone()
    _deliver(conn, mid)
    _turn_state(conn, prompted=time.time())
    expect(row).to_contain_text("Moving again after waiting 40m")
    expect(row).to_have_attribute("data-stage", "working")
    expect(row).to_be_focused()
    expect(page.locator("#answered-news")).to_have_text("Visible task. Moving again after waiting 40m")
    row.click()
    expect(page.locator("body")).to_have_attribute("data-page", "tasks")
    assert page.locator("#answered").is_hidden()
    expect(page.locator("#answered-news")).to_be_empty()
    page.go_back()
    expect(row).to_have_attribute("data-stage", "working")
    expect(page.locator("#answered-news")).to_be_empty()  # not read out again


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_needs_you_commits_reply_and_wait_together(browser_api, seeded, monkeypatch):
    from stoner import adapters, top_web_write

    conn, tid = seeded
    now = time.time()
    hid, _ = _waiting_reply(conn, tid, now)
    with conn:
        conn.execute("UPDATE session_wait SET mode='cmux-move', target='surface:1' WHERE session_id='web-sid'")
    row, = _rows(browser_api, "responses")
    draft = {**row["message"], "binding": row["binding"], "subject": "", "body": "첫 답"}
    wakes = []
    monkeypatch.setattr(adapters, "deliver_later", wakes.append)

    def fail_save(*args, **kwargs):
        raise sqlite3.OperationalError

    with monkeypatch.context() as patch:
        patch.setattr(mailbox, "send", fail_save)
        assert _send_top(browser_api, draft)[0] == 503
    assert waittab.waiting(conn, "web-sid") and not wakes
    saved = top_web_write.save("/api/messages", draft, request_id="first")
    assert not waittab.waiting(conn, "web-sid")
    # The next hook must still restore a moved tab. A retry after restart only reads the receipt.
    restored = []
    monkeypatch.setattr(waittab, "_restore", lambda _, sid, mode, target, *a, **kw: restored.append((sid, mode, target)))
    assert waittab.clear(conn, "web-sid", event="UserPromptSubmit")
    assert restored == [("web-sid", "cmux-move", "surface:1")]
    assert top_web_write.save("/api/messages", draft, request_id="first") == saved
    assert wakes == ["web-sid"]
    with conn:
        next_id = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="disp",
                               reply_to=hid, body="Another question?", now=now + 1)
    waittab.mark(conn, "web-sid", lanes.REPLY_REASON, now + 2, move=False, reply_id=next_id)
    assert _send_top(browser_api, draft)[0] == 409
    row, = _rows(browser_api, "responses")
    assert _send_top(browser_api, {**row["message"], "binding": row["binding"]})[0] == 200
    assert wakes == ["web-sid", "web-sid"]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_terminal_text_response_never_carries_over_to_a_later_wait(browser_api, seeded):
    conn, _ = seeded
    now = time.time()
    waittab.mark(conn, "web-sid", lanes.ASK_REASON, now, move=False)
    row, = _rows(browser_api, "responses")
    assert row["message"]["waitSince"] == now
    with conn:
        conn.execute("UPDATE session_wait SET since=? WHERE session_id='web-sid'", (now + 1,))
    assert _send_top(browser_api, {**row["message"], "binding": row["binding"]})[0] == 409
    assert not conn.execute("SELECT 1 FROM message WHERE sender='user'").fetchone()


@pytest.mark.parametrize("browser_api", [True, False], indirect=True)
def test_task_last_activity_matches_the_quiet_reason(browser_api, seeded):
    conn, tid = seeded
    now = time.time()
    with conn:
        conn.execute("UPDATE task SET created_at=?, updated_at=? WHERE id=?", (now - 9000, now - 7200, tid))
        conn.execute("UPDATE agent_session SET last_seen_at=? WHERE session_id='web-sid'", (now - 3300,))
        store.set_setting(conn, "stale_sec", "1800")
    row = next(r for r in _rows(browser_api) if r["id"] == str(tid))
    assert row["quiet"] and "55m" in row["reason"]
    assert row["cells"][4].startswith("55m")
    assert row.get("stateEdit", {"version": now - 7200})["version"] == pytest.approx(now - 7200)  # 편집 충돌 검사는 그대로
    with conn:  # 맡은 세션보다 할 일이 나중에 바뀌면 그 시각
        conn.execute("UPDATE task SET updated_at=? WHERE id=?", (now - 600, tid))
    row = next(r for r in _rows(browser_api) if r["id"] == str(tid))
    assert row["cells"][4].startswith("10m") and not row["quiet"]


def test_memo_list_uses_relative_time_and_keeps_the_exact_time_in_details(browser_api, seeded):
    conn, _ = seeded
    created = time.time() - 7200
    with conn:
        mid = memo.add(conn, "Relative memo", now=created)
    row = next(r for r in _rows(browser_api, "memos") if r["id"] == str(mid))
    assert row["cells"][3].startswith("2h")
    assert any(time.strftime("%Y-%m-%d %H:%M", time.localtime(created)) in value for _, value in row["facts"])


def test_open_tasks_are_ordered_by_the_time_they_show(browser_api, seeded):
    conn, tid = seeded
    now = time.time()
    with conn:
        conn.execute("UPDATE task SET updated_at=? WHERE id=?", (now - 60, tid))
        ids = {}
        for sid, edited, seen in (("late-seen", 7200, 120), ("early-seen", 600, 3300)):
            conn.execute("INSERT INTO agent_session(session_id,agent,pid,started_at,last_seen_at,title) VALUES(?,'claude',?,?,?,?)",
                         (sid, os.getpid(), now - 9000, now - seen, sid))
            ids[sid] = tasks.add(conn, sid, now - edited, owner=sid)
    opened, _ = tasks.board(conn, now)
    for state in {row.shown_state for row in opened}:
        times = [row.active_at for row in opened if row.shown_state == state]
        assert times == sorted(times, reverse=True)
    shown = {row["id"]: row["cells"][4] for row in _rows(browser_api)}
    assert shown[str(ids["late-seen"])].startswith("2m") and shown[str(ids["early-seen"])].startswith("10m")


def test_own_action_shows_its_wait_and_survives_a_closed_tab(browser_api, seeded):
    conn, tid = seeded
    now = time.time()
    with conn:
        conn.execute("UPDATE task SET state='waiting-user', manual_state_at=?, updated_at=? WHERE id=?", (now - 7200, now - 7200, tid))
    row = next(r for r in _rows(browser_api) if r["id"] == str(tid))
    assert "your action" in row["reason"] and "2h" in row["reason"] and row["ask"]["kind"] == "action"
    with conn:
        conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id='web-sid'", (now,))
    row = next(r for r in _rows(browser_api) if r["id"] == str(tid))
    assert row["state"] == tasks.OWNER_ENDED and "PRIVATE_NEXT" in row["reason"]


def test_responses_count_only_tasks_without_a_prompt(browser_api, seeded):
    conn, tid = seeded
    now = time.time()

    def own():
        for view in ("sessions", "tasks"):  # 이 화면들을 먼저 열면 내 응답도 함께 만들어짐
            assert browser_api(f"/api/{view}")[0] == 200
        return json.loads(browser_api("/api/responses")[2])["ownActions"]

    assert own() == 0
    direct = json.loads(browser_api("/api/responses")[2])
    assert direct["ownActions"] == 0 and direct["rows"] == []
    with conn:
        tasks.add(conn, "Share the numbers", now, state="waiting-user")
        tasks.add(conn, "Waits for a release", now, owner="web-sid", state="waiting-session")
        conn.execute("UPDATE task SET state='waiting-user', manual_state_at=? WHERE id=?", (now, tid))
    assert own() == 2 and not _rows(browser_api, "responses")
    with conn:  # 맡은 세션이 무엇이든 묻는 동안에는 할 일 줄이 그 대기를 보여 주므로 빼고 셈
        _open_wait(conn, "web-sid", now - 30)
    assert own() == 1 and len(_rows(browser_api, "responses")) == 1


def test_response_list_and_session_share_unique_open_requests(browser_api, seeded, monkeypatch):
    conn, tid = seeded
    now = time.time()
    monkeypatch.setattr(agents, "live_sessions", lambda: agents.LiveSessions({"web-sid": os.getpid()}, {"codex"}))
    with conn:
        _open_wait(conn, "web-sid", now - 30)
        other = tasks.add(conn, "Same screen", now, owner="web-sid")
    session = _rows(browser_api, "sessions")[0]
    writable = "message" in _rows(browser_api)[0]
    assert session["ask"]["note"] == "codex"
    if writable:
        assert session["ask"]["screen"] == "/api/sessions/web-sid/screen"
        assert session["message"] == {"to": "web-sid"} and "binding" not in session
    else:
        assert not {"message", "binding"} & session.keys() and "screen" not in session["ask"]
    pending = _rows(browser_api, "responses")
    assert len(pending) == 1 and pending[0]["ask"]["note"] == "codex"
    assert {link[1] for link in pending[0]["links"] if link[0] == "tasks"} == {str(tid), str(other)}
    with conn:
        for token, state, ago in (("token-A", "sent", 40), ("token-B", "forwarded", 50),
                                  ("token-C", "reissued", 100), ("token-D", "sent", 7500), ("token-E", "done", 20)):
            conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,state,created_at) "
                         "VALUES(?,'web-sid','permission','Bash',?,?,?)", (token, "step " + token[-1], state, now - ago))
    pending = _rows(browser_api, "responses")
    assert {r["ask"]["summary"] for r in pending} == {"step A", "step B"}
    assert len({r["id"] for r in pending}) == 2
    if writable:
        assert {r["ask"]["token"] for r in pending} == {"token-A", "token-B"}
        assert all(r["ask"]["path"] == "/api/sessions/web-sid/answer" for r in pending)
    else:
        assert "token-" not in json.dumps(pending)
        assert all("screen" not in r["ask"] and "keys" not in r["ask"] for r in pending)
    with conn:
        conn.execute("UPDATE remote_ask SET state='done'")
        conn.execute("UPDATE session_wait SET cleared_at=?", (now,))
    assert _rows(browser_api, "responses") == []


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_session_includes_old_wait_and_does_not_rescan_on_each_write(browser_api, seeded, monkeypatch):
    conn, tid = seeded
    now = time.time()
    alive = {"web-sid": os.getpid(), **{f"newer-{i}": os.getpid() for i in range(34)}}
    calls = []
    monkeypatch.setattr(agents, "live_sessions", lambda: calls.append(1) or agents.LiveSessions(alive, {"codex"}))
    with conn:
        for i in range(34):
            conn.execute("INSERT INTO agent_session(session_id,agent,pid,started_at,last_seen_at,title) VALUES(?,'codex',?,?,?,?)",
                         (f"newer-{i}", os.getpid(), now, now + i, f"Test {i}"))
        _open_wait(conn, "web-sid", now - 400)
    rows = _rows(browser_api, "sessions")
    assert len(rows) == len(alive)
    row = next(row for row in rows if row["id"] == "web-sid")
    assert row["ask"]["note"] == "codex" and row["binding"] == {"task": tid, "epoch": None}
    assert row["message"] == _rows(browser_api)[0]["message"]
    with conn:
        conn.execute("UPDATE task SET title='Changed title' WHERE id=?", (tid,))
    assert any("Changed title" in row["cells"][3] for row in _rows(browser_api, "sessions"))
    assert calls == [1]
    with conn:
        conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id='web-sid'", (now,))
    linked = json.loads(browser_api("/api/linked/sessions/web-sid")[2])
    assert "ask" not in linked and "to" not in linked.get("message", {})


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_top_receipt_survives_cache_eviction_and_shows_real_delivery(browser_api, seeded, _no_detached_deliver):
    from stoner import top_web_write

    conn, _ = seeded
    draft = {"to": "web-sid", "subject": "", "body": "PRIVATE_LOCAL"}
    rid = "bef563d7-6ce1-4c38-88ed-496721347aed"
    status, saved = _send_top(browser_api, draft, **{"X-Stoner-Request": rid})
    assert status == 200 and top_web_write.save("/api/messages", draft, request_id=rid) == saved
    assert _no_detached_deliver == ["web-sid"]
    assert len(conn.execute("SELECT 1 FROM message WHERE body='PRIVATE_LOCAL'").fetchall()) == 1
    path = "/api/sessions/web-sid/conversation"
    def latest():
        status, _, raw = browser_api(path)
        assert status == 200 and b"PRIVATE" not in raw
        return json.loads(raw)["rows"][-1]
    assert latest()["stage"] == "pending"
    with conn:
        mailbox.mark_delivered(conn, [saved["id"]], "web-sid", "codex-queue", time.time())
    assert latest()["stage"] == "delivered"
    with conn:
        conn.execute("UPDATE delivery SET acked_at=? WHERE message_id=?", (time.time(), saved["id"]))
    assert latest()["stage"] == "acknowledged"
    assert browser_api(path, token=False)[0] == 401


def test_readonly_web_has_no_conversation_route(browser_api, seeded):
    assert browser_api("/api/sessions/web-sid/conversation")[0] == 405


@pytest.mark.parametrize("browser_api", [True, False], indirect=True)
def test_review_shown_codex_wait_never_grants_or_resets_it(browser_api, seeded, monkeypatch):
    from stoner import tabscreen
    conn, _ = seeded
    since = time.time() - 4
    with conn:
        _open_wait(conn, "web-sid", since)
    monkeypatch.setattr(tabscreen, "view", lambda *args: {"screen": "confirm", "hash": "a"*64, "terminal": "cmux"})
    path = "/api/sessions/web-sid"
    writable = "message" in _rows(browser_api)[0]
    def mark(ts):
        return browser_api(path + "/review", method="POST", same_origin=True, payload={"since": ts})[0]
    if not writable:
        assert mark(since) == 405
        return
    result = json.loads(browser_api(path + "/screen")[2])
    assert result["waitSince"] == since
    assert mark(since - 1) == 409
    assert mark(since) == 200
    assert conn.execute("SELECT COUNT(*) FROM event_log WHERE kind='top_review'").fetchone() == (1,)
    assert conn.execute("SELECT cleared_at FROM session_wait WHERE session_id='web-sid'").fetchone() == (None,)
    assert conn.execute("SELECT COUNT(*) FROM remote_ask").fetchone() == (0,)


def test_web_queued_delivery_does_not_wake_other_sessions(seeded, monkeypatch):
    from stoner import adapters
    conn, _ = seeded
    with conn:
        conn.execute("INSERT INTO agent_session(session_id,agent,pid,started_at,last_seen_at) VALUES('another','codex',?,1,1)", (os.getpid(),))
    def routes(conn, rows, *args):
        return [row[0] for row in rows]
    monkeypatch.setattr(adapters, "_push_routes", routes)
    assert adapters.push(conn, time.time(), session="web-sid") == ["web-sid"]
    assert sorted(adapters.push(conn, time.time())) == ["another", "web-sid"]


@pytest.mark.parametrize("browser_api", [True, False], indirect=True)
def test_temporary_codex_projection_uses_only_writable_owned_connection(browser_api, seeded):
    from stoner.top_codex import Thread
    from uuid import uuid4
    web = browser_api.server
    frames = []
    payload = {"to": "fixture", "turn": None, "generation": 0, "body": "test request", "mode": "start"}

    def post(**kwargs):
        return browser_api("/api/codex", method="POST", payload=payload, **kwargs)[0]

    assert post(same_origin=True) in (404, 405)
    web.codex = Thread("/r", frames.append)
    web.codex.thread = "fixture"
    snapshot = json.loads(browser_api("/api/tasks")[2])
    assert post() == 403
    assert post(same_origin=True, token=False) == 401
    if not web.dashboard.writable:
        assert post(same_origin=True) == 405
        assert not any(r.get("managed") for r in snapshot["rows"])
        return
    assert snapshot["rows"][0]["message"] == web.codex.target()
    # That window has only its own token, which is never written to a file. It still answers.
    assert browser_api("/api/codex", method="POST", payload={"token": "none", "answer": "y"}, same_origin=True, operator=False)[0] == 409
    assert web.codex.pending == {} and browser_api("/api/sessions/none/screen", operator=False)[0] == 404
    assert browser_api("/api/tasks?since=" + snapshot["revision"])[0] == 204
    request_id = {"X-Stoner-Request": str(uuid4())}
    assert post(same_origin=True, **request_id) == post(same_origin=True, **request_id) == 200
    assert post(same_origin=True) == 409
    assert len(frames) == 1 and frames[0]["method"] == "turn/start"
    updated = json.loads(browser_api("/api/tasks?since=" + snapshot["revision"])[2])
    assert updated["rows"][0]["managed"]["busy"]
    web.codex.read({"id":frames[0]["id"], "result":{"turn":{"id":"a"}}})
    latest = json.loads(browser_api("/api/tasks?since=" + updated["revision"])[2])
    assert latest["rows"][0]["message"]["turn"] == "a"
    assert all(not r.get("managed") for r in web.dashboard.cache["tasks"][1]["rows"])


def test_codex_dashboard_cli_is_explicit(monkeypatch):
    from stoner import top_codex
    calls = []
    monkeypatch.setattr(top_codex, "run", lambda root, interval: calls.append((root, interval)))
    for flag in ["--read-only", "--once", "--keys", "--web", "--web-stop", "--tui"]:
        monkeypatch.setattr(sys, "argv", ["stoner", "top", "--codex", flag])
        with pytest.raises(SystemExit) as err:
            cli.main()
        assert err.value.code == 2
    monkeypatch.setattr(sys, "argv", ["stoner", "top", "--codex", "--root", "/r", "-n", "1"])
    cli.main()
    assert calls == [("/r", 1)]


def test_responses_once_in_agent_is_metadata_only(monkeypatch, seeded, capsys):
    conn, _ = seeded
    with conn:
        conn.execute("UPDATE agent_session SET title='Live agent' WHERE session_id='web-sid'")
        _open_wait(conn, "web-sid", time.time() - 12)
        _claude_session(conn, "unnamed", time.time(), title=None)
        conn.execute("INSERT INTO remote_ask(token,session_id,kind,summary,state,created_at) "
                     "VALUES('QUESTION_TOKEN','unnamed','question','PRIVATE_QUESTION?','sent',?)", (time.time(),))
        conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,state,created_at,mode) "
                     "VALUES('PRIVATE_TOKEN','web-sid','permission','Bash','PRIVATE_COMMAND','sent',?,'away')", (time.time(),))
    monkeypatch.setenv("CODEX_THREAD_ID", "web-sid")
    monkeypatch.setattr(top_web, "open_browser", lambda url: pytest.fail("browser opened"))
    monkeypatch.setattr(store, "connect", lambda: pytest.fail("attempted write"))
    monkeypatch.setattr(sys, "argv", ["stoner", "top", "--responses", "--once", "--cols", "55"])
    cli.main()
    out = capsys.readouterr().out
    assert "Live agent" in out and "PRIVATE" not in out and all(top.width(line) <= 55 for line in out.splitlines())
    assert not conn.execute("SELECT 1 FROM event_log WHERE kind='top_review'").fetchall()


def test_responses_web_reuses_dashboard_with_initial_view(monkeypatch):
    from stoner import top_web_daemon
    opened = []
    monkeypatch.setattr(top_web_daemon, "start", lambda root, interval, writable: ("http://127.0.0.1:1234/#test", False))
    monkeypatch.setattr(top_web, "open_browser", lambda url: opened.append(url) or True)
    monkeypatch.setattr(sys, "argv", ["stoner", "top", "--responses", "--read-only"])
    cli.main()
    assert opened == ["http://127.0.0.1:1234/?view=responses#test"]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_stale_codex_wait_rejects_keys_even_on_an_identical_screen(browser_api, seeded, monkeypatch):
    from stoner import tabscreen
    conn, _ = seeded
    now = time.time()
    with conn:
        _open_wait(conn, "web-sid", now)
    monkeypatch.setattr(tabscreen, "press", lambda *a: pytest.fail("stale wait reached the terminal"))
    path = "/api/sessions/web-sid/keys"
    data = {"hash":"a"*64, "key":"y", "waitSince":now-1}
    assert browser_api(path, method="POST", same_origin=True, payload=data)[0] == 409
    with conn:
        conn.execute("UPDATE session_wait SET cleared_at=? WHERE session_id='web-sid'", (now+1,))
    assert browser_api(path, method="POST", same_origin=True, payload={**data,"waitSince":now})[0] == 409


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_local_top_round_trip_never_relays_and_keeps_other_bodies_private(browser_api, seeded, monkeypatch):
    from stoner import adapters, mcp_server

    conn, tid = seeded
    now = time.time()
    with conn:
        _claude_session(conn, "disp", now)
        conn.execute("INSERT INTO session_role(role,session_id,assigned_at) VALUES('dispatcher','disp',?)", (now,))
        handoff = mailbox.send(conn, kind="handoff", to_type="session", to_value="web-sid", sender="stranger",
                               body="PRIVATE_TASK", now=now - 1)
        conn.execute("UPDATE task SET handoff_id=? WHERE id=?", (handoff, tid))
        ordinary = mailbox.send(conn, kind="event", sender="user", to_type="session", to_value="web-sid",
                                body="PRIVATE_EVENT", now=now)
        mailbox.mark_delivered(conn, [ordinary], "web-sid", "hook-inject", now)
    row = _rows(browser_api)[0]
    draft = {**row["message"], "binding": row["binding"]}
    status, result = _send_top(browser_api, {**draft, "body": "PRIVATE_DRAFT"})
    mid = result["id"]
    assert status == 200
    assert not mailbox.reply_target(conn, ordinary, "web-sid")
    assert not mailbox.reply_target(conn, mid, "web-sid")  # never delivered
    with conn:
        mailbox.mark_delivered(conn, [mid], "web-sid", "hook-inject", now)
    assert not mailbox.reply_target(conn, mid, "disp")
    assert mailbox.reply_target(conn, mid, "web-sid") == ("top", mid, None)
    monkeypatch.setattr(adapters, "push", lambda *_: pytest.fail("a local reply cannot wake another session"))
    args = {"session": "web-sid", "operation": "send", "arguments": {
        "reply_to": mid, "body": "정렬을 바꿨습니다.\ntoken=abc_credential_that_must_be_masked",
    }}
    mcp_server.call("routine", args)
    reply, = conn.execute("SELECT id FROM message WHERE to_type='top' AND to_value=? AND reply_to=? AND sender='web-sid'",
                          (mid, mid)).fetchone()
    assert not conn.execute("SELECT 1 FROM outbound WHERE message_id=?", (reply,)).fetchone()
    assert not mailbox.pending_for(conn, "disp", time.time())
    path = "/api/sessions/web-sid/conversation"
    status, _, raw = browser_api(path)
    assert status == 200 and b"PRIVATE" not in raw and b"abc_credential" not in raw
    rows = {r["id"]: r for r in json.loads(raw)["rows"]}
    assert rows[mid]["stage"] == "answered"
    assert rows[reply]["canQuote"] and rows[reply]["root"] == handoff
    assert rows[reply]["text"].startswith("정렬을 바꿨습니다.") and rows[reply]["unverified"]
    assert not any(r.get("text") for r in rows.values() if r["id"] != reply)
    assert not any(r.get("text") for r in json.loads(browser_api("/api/sessions/disp/conversation")[2])["rows"])
    assert "정렬을" not in json.dumps(_rows(browser_api, "messages"), ensure_ascii=False)
    assert _send_top(browser_api, {**draft, "quote": reply})[0] == 200
    assert _send_top(browser_api, {"to": "disp", "quote": reply})[0] == 404
    with pytest.raises(ValueError):
        mcp_server.call("routine", {**args, "session": "disp"})
    for op in ("send", "routine"):
        with pytest.raises(ValueError):
            payload = {"to": f"top:{mid}", "body": "blocked"}
            mcp_server.call(op, {**args, "arguments": payload} if op == "routine" else {**payload, "session": "web-sid"})
    assert not conn.execute("SELECT 1 FROM message WHERE body='blocked'").fetchone()
    with conn:
        conn.execute("UPDATE agent_session SET continued_in='elsewhere' WHERE session_id='web-sid'")
    assert not mailbox.reply_target(conn, mid, "web-sid")


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_session_question_finds_the_task_beyond_recent_links(browser_api, seeded, monkeypatch):
    conn, tid = seeded
    now = time.time()
    monkeypatch.setattr(agents, "live_sessions", lambda: agents.LiveSessions({"web-sid": os.getpid()}, {"codex"}))
    with conn:
        conn.execute("UPDATE agent_session SET title=NULL WHERE session_id='web-sid'")
        hid = mailbox.send(conn, kind="handoff", sender="d", to_type="session", to_value="web-sid", body="original", now=now-40)
        conn.execute("UPDATE task SET handoff_id=? WHERE id=?", (hid, tid))
        question = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="d",
                                body="PRIVATE?", reply_to=hid, now=now-30)
        for i in range(7):
            tasks.add(conn, f"Newer {i}", now+i+5, owner="web-sid")
    waittab.mark(conn, "web-sid", lanes.REPLY_REASON, now, move=False, reply_id=question)
    for view in ("responses", "sessions"):
        row = _rows(browser_api, view)[0]
        if view == "responses":
            assert row["cells"][1] == "Visible task"
        assert row["binding"]["question"] == question and row["binding"]["task"] == tid
        assert row["message"]["replyTo"] == hid


# The launch credential is separate from the saved dashboard control token.
def _personal(api, path="/api/dispatcher", data=None, request=None):
    headers = {"X-Stoner-Operator": api.server.operator}
    if data is not None:
        headers["X-Stoner-Request"] = request or "01234567-0000-0000-0000-000000000000"
    status, _, raw = api(path, same_origin=True, method="POST" if data is not None else "GET", payload=data, **headers)
    return status, json.loads(raw) if raw else {}


def _dispatcher(conn, sid="desk"):
    from stoner import ingress

    now = time.time()
    with conn:
        _claude_session(conn, sid, now, title="Dispatcher")
        ingress.assign(conn, sid, now)


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_a_workers_reply_can_be_read_where_it_is_listed(browser_api, seeded, dispatcher_page):
    """메시지에서 회신을 누르면 받는 세션의 대화가 열려, 정작 그 회신은 어디서도 못 읽었음. 글은 연결된 브라우저에만."""
    conn, _ = seeded
    now = time.time()
    with conn:
        order = mailbox.send(conn, kind="handoff", sender="desk", to_type="session", to_value="web-sid", subject="Retry limit",
                             body="PRIVATE_ORDER", sender_verified=True, now=now - 90)
        reply = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="desk", reply_to=order,
                             body="Moved the limit.\n\ntoken=abc_credential_that_must_be_masked\n\nShould it be 5?", sender_verified=True, now=now - 60)
        doubtful = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="desk", reply_to=order,
                                body="DOUBTFUL_REPLY", sender_verified=False, now=now - 50)
        aside = mailbox.send(conn, kind="event", sender="web-sid", to_type="session", to_value="desk", subject="Aside", body="ASIDE_BODY", now=now - 40)
    status, _, raw = browser_api("/api/messages")
    assert status == 200 and b"abc_credential" not in raw and b"DOUBTFUL_REPLY" not in raw and b"PRIVATE_ORDER" not in raw
    listed = {row["id"]: row for row in json.loads(raw)["rows"]}
    assert listed[reply]["preview"] == "Should it be 5?" and "preview" not in listed[doubtful] and "preview" not in listed[order]
    said = json.loads(browser_api(f"/api/messages/{reply}")[2])
    assert said["text"].startswith("Moved the limit.") and "abc_credential" not in said["text"]
    assert json.loads(browser_api(f"/api/messages/{order}")[2])["text"] == "PRIVATE_ORDER"
    assert json.loads(browser_api(f"/api/messages/{aside}")[2])["text"] == "ASIDE_BODY"  # between two sessions of this computer
    assert b"ASIDE_BODY" not in raw  # only where the message is opened
    with conn:
        # What its sender did not open to the web, and what came from a channel or belongs to a guarded assignment
        choices = {"question": "Which?", "options": [{"label": "A"}, {"label": "B"}]}
        closed, opened = (mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="desk", reply_to=order, body="CHOICE_BODY",
                                       sender_verified=True, now=now - 39, choices={**choices, "show_on_web": shown}) for shown in (False, True))
        guarded, inbound = (mailbox.send(conn, kind="event", sender="web-sid", to_type="session", to_value="desk", body="KEPT", now=now - 38) for _ in "ab")
        conn.execute("INSERT INTO message_guard VALUES(?, 'p')", (guarded,))
        conn.execute("INSERT INTO inbound(channel, external_id, thread_ref, author_id, text, message_id, status, received_at) VALUES('telegram', 'x1', '1', '1', 'KEPT', ?, 'routed', ?)", (inbound, now))
    assert json.loads(browser_api(f"/api/messages/{opened}")[2])["text"] == "CHOICE_BODY"
    for hidden in (doubtful, closed, guarded, inbound):
        assert json.loads(browser_api(f"/api/messages/{hidden}")[2]) == {"id": hidden, "text": None}
    assert browser_api("/api/messages/missing")[0] == 404
    # 내가 보낸 말, 그 회신, 확인창에 답한 결과도 여기서 읽음. 발신을 확인하지 못한 회신은 빼고
    from stoner import answered, top_message
    with conn:
        asked, _ = top_message.send(conn, "web-sid", "MY_QUESTION", now - 30)
        mailbox.mark_delivered(conn, [asked], "web-sid", "hook-inject", now - 29)
        told, faked = (mailbox.send(conn, kind="reply", sender="web-sid", to_type="top", to_value=asked, reply_to=asked, body=body,
                                    sender_verified=sure, now=now - 20) for body, sure in (("MY_ANSWER", True), ("FAKED_ANSWER", False)))
        notice, *_ = answered.announce(conn, "web-sid", "web", "허용", "허용함", now - 10, "make test")
        lone = mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value="web-sid", subject="Other", body="OTHER_NOTICE", now=now - 9)
    for mid, text in ((asked, "MY_QUESTION"), (told, "MY_ANSWER"), (notice, "make test")):
        assert text in json.loads(browser_api(f"/api/messages/{mid}")[2])["text"]
    for hidden in (faked, lone):
        assert json.loads(browser_api(f"/api/messages/{hidden}")[2])["text"] is None
    previews = {row["id"]: row.get("preview") for row in json.loads(browser_api("/api/messages")[2])["rows"]}
    assert previews[told] == "MY_ANSWER" and "make test" in previews[notice] and not previews[faked]
    public = browser_api("/api/messages", operator=False)[2]
    assert not any(text in public for text in (b"MY_QUESTION", b"MY_ANSWER", b"make test"))
    # The token alone is readable by every session of this account.
    assert b"Should it be 5?" not in browser_api("/api/messages", operator=False)[2]
    assert browser_api(f"/api/messages/{reply}", operator=False)[0] == 403

    page, expect = dispatcher_page
    page.set_viewport_size({"width": 1440, "height": 800})  # the pane is beside the list
    page.goto(page.url.split("#")[0] + "?view=messages")
    row = page.locator(f'#rows tr[data-id="{reply}"]')
    expect(row.locator(".message-preview")).to_have_text("Should it be 5?")
    row.locator(".row-title").click()
    expect(page.locator("#message-text")).to_contain_text("Moved the limit.")
    page.locator(f'#rows tr[data-id="{aside}"] .row-title').click()
    expect(page.locator("#message-text")).to_contain_text("ASIDE_BODY")
    page.locator(f'#rows tr[data-id="{doubtful}"] .row-title').click()
    expect(page.locator("#message-text")).to_contain_text("The text of this message is not available here.")
    with conn:
        conn.execute("INSERT INTO session_guard VALUES ('web-sid','other',?)", (now,))
    for hidden in (reply, aside):
        assert json.loads(browser_api(f"/api/messages/{hidden}")[2])["text"] is None
    assert b"Should it be 5?" not in browser_api("/api/messages")[2]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_dispatcher_personal_roundtrip_and_two_related_workers(browser_api, seeded, _no_detached_deliver):
    conn, tid = seeded
    _dispatcher(conn)
    assert browser_api("/api/dispatcher", operator=False)[0] == 403
    status, snapshot = _personal(browser_api)
    assert status == 200 and snapshot["target"]["to"] == "desk"
    assert "PRIVATE" not in json.dumps(snapshot)
    draft = {"target": snapshot["target"], "topic": None, "focus": None, "body": "대화와 아이콘을 개선해 줘"}
    assert browser_api("/api/dispatcher", method="POST", same_origin=True, operator=False, payload=draft)[0] == 403
    status, saved = _personal(browser_api, data=draft)
    assert status == 200
    mid = saved["id"]
    assert saved == _personal(browser_api, data=draft)[1]
    assert (
        browser_api(
            "/api/dispatcher",
            method="POST",
            same_origin=True,
            operator=False,
            payload=draft,
            **{"X-Stoner-Request": "01234567-0000-0000-0000-000000000000"},
        )[0]
        == 403
    )
    assert _personal(browser_api, data={**draft, "body": "different"})[0] == 409
    assert conn.execute("SELECT count(*) FROM message WHERE sender='user'").fetchone()[0] == 1
    (msg,) = mailbox.pending_for(conn, "desk", time.time())
    assert msg.id == mid and msg.priority == "wake"
    assert "Top" in mailbox.head_marks(conn, msg)[0] and "--reply" in mailbox.render([msg], conn)
    assert not mailbox.reply_target(conn, mid, "desk")
    assert _personal(browser_api)[1]["messages"][-1]["stage"] == "pending"
    now = time.time()
    with conn:
        _claude_session(conn, "other", now)
        mailbox.mark_delivered(conn, [mid], "desk", "hook-inject", now)
        assert mailbox.reply_target(conn, mid, "desk")[:2] == ("top", mid)
        for sid in ("other", "web-sid"):
            mailbox.send(
                conn,
                kind="handoff",
                sender="desk",
                to_type="session",
                to_value=sid,
                subject="UI " + sid,
                body="PRIVATE_HANDOFF",
                refs=["#" + mid],
                sender_verified=True,
                now=now,
            )
        mailbox.send(conn, kind="reply", sender="desk", to_type="top", to_value=mid, reply_to=mid, body="두 곳에 전달했어요.", now=now)
    view = _personal(browser_api)[1]
    assert [r["text"] for r in view["messages"]] == [draft["body"], "두 곳에 전달했어요."]
    ordinary = json.loads(browser_api("/api/sessions/desk/conversation")[2])
    assert "두 곳에 전달했어요." not in str(ordinary) and draft["body"] not in str(ordinary)
    assert view["messages"][0]["stage"] == "answered"
    assert "PRIVATE" not in json.dumps(view)
    assert not conn.execute("SELECT 1 FROM outbound").fetchone()
    (topic,) = [r for r in view["topics"] if r["id"] == saved["topic"]]
    assert {w["owner"] for w in topic["workers"]} == {"other", "web-sid"}
    assert all(w["state"] == "submitted" for w in topic["workers"])
    focus = topic["workers"][0]["focus"]
    followup = {**draft, "topic": topic["id"], "focus": focus, "body": "이 작업 먼저"}
    status, again = _personal(browser_api, data=followup, request="11111111-0000-0000-0000-000000000000")
    assert status == 200 and again["topic"] == topic["id"]
    latest = _personal(browser_api)[1]["messages"][-1]
    assert latest["focus"] == focus and latest["text"] == followup["body"]
    (follow,) = mailbox.pending_for(conn, "desk", time.time())
    assert f"request #{mid}" in follow.subject and f"task #{focus['task']}" in follow.subject
    assert len(_personal(browser_api)[1]["topics"]) == len(view["topics"])
    assert not conn.execute("SELECT 1 FROM task WHERE owner='desk'").fetchone()


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_dispatcher_refuses_stale_owner_and_role_and_forged_requests(browser_api, seeded):
    from stoner import ingress

    conn, tid = seeded
    assert _personal(browser_api)[1]["target"] is None
    _dispatcher(conn)
    view = _personal(browser_api)[1]
    topic = view["topics"][0]
    draft = {"target": view["target"], "topic": topic["id"], "focus": topic["workers"][0]["focus"], "body": "먼저 해줘"}
    with conn:
        conn.execute("UPDATE task SET owner=NULL WHERE id=?", (tid,))
    assert _personal(browser_api, data=draft)[0] == 409
    assert _personal(browser_api, data={**draft, "topic": "d:invented", "focus": None})[0] == 409
    with conn:
        ingress.assign(conn, "desk", time.time() + 2)
    assert _personal(browser_api, data={**draft, "topic": None, "focus": None})[0] == 409
    _dispatcher(conn, "successor")
    assert _personal(browser_api, data=draft)[0] == 409
    assert not conn.execute("SELECT 1 FROM message WHERE sender='user'").fetchone()
    assert _send_top(browser_api, {"to": "successor", "body": "ordinary", "subject": "Top 사용자 직접 요청"})[0] == 200
    event = mailbox.pending_for(conn, "successor", time.time())[0]
    assert mailbox.head_marks(conn, event)[0] == ""
    assert "ordinary" not in json.dumps(_personal(browser_api)[1])
    assert _send_top(browser_api, {"to": "successor", "dispatch": True})[0] == 400


def test_readonly_has_neither_dispatcher_nor_worker_timeline(browser_api, seeded):
    for path in ("/api/dispatcher", "/api/sessions/web-sid/timeline"):
        assert browser_api(path)[0] == 405
        assert browser_api(path, token=False)[0] == 401


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_worker_timeline_is_bound_to_one_session_and_never_copied_into_dispatcher(browser_api, seeded):
    conn, tid = seeded
    _dispatcher(conn)
    path = "/api/sessions/web-sid/timeline"
    assert browser_api(path, operator=False)[0] == 403
    assert _personal(browser_api, "/api/sessions/desk/timeline")[0] == 403
    assert _personal(browser_api, "/api/sessions/unknown/timeline")[0] == 404
    folder = Path(os.environ["HOME"]) / ".codex/sessions/2026/12/17"
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / "rollout-date-web-sid.jsonl"

    def write_transcript(sid):
        rows = [{"type": "session_meta", "payload": {"id": sid}}]
        for role, body in [
            ("system", "PRIVATE_SYSTEM"),
            ("user", "# AGENTS.md PRIVATE_RULES"),
            ("user", "진행해 줘"),
            ("assistant", "완료했습니다. token=abc_credential_that_must_be_masked"),
        ]:
            rows.append(
                {
                    "type": "response_item",
                    "timestamp": "2026-12-17T00:00:00Z",
                    "payload": {
                        "type": "message",
                        "role": role,
                        "content": [{"type": "output_text" if role == "assistant" else "input_text", "text": body}],
                    },
                }
            )
        for extra in ({"channel": "analysis"}, {"channel": "internal"}, {"phase": "analysis"}, {"recipient": "functions.exec"}):
            rows.append(
                {
                    "type": "response_item",
                    "timestamp": "2026-12-17T00:00:00Z",
                    "payload": {"type": "message", "role": "assistant", "content": "PRIVATE_INTERNAL", **extra},
                }
            )
        rows.append({"type": "response_item", "payload": {"type": "function_call_output", "output": "PRIVATE_TOOL"}})
        file.write_text("".join(json.dumps(row, separators=(",", ":")) + "\n" for row in rows))

    write_transcript("other-sid")
    assert "완료했습니다" not in str(_personal(browser_api, path))
    write_transcript("web-sid")
    status, history = _personal(browser_api, path)
    assert status == 200 and "PRIVATE" not in str(history) and "abc_credential" not in str(history)
    assert [r["mine"] for r in history["rows"] if r.get("source") == "terminal"] == [True, False]
    assert "진행해 줘" in str(history) and "완료했습니다" in str(history)
    assert "진행해 줘" not in str(_personal(browser_api))
    assert "완료했습니다" not in str(json.loads(browser_api("/api/sessions/web-sid/conversation")[2]))


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_dispatcher_handoff_does_not_retarget_queued_private_text(browser_api, seeded):
    conn, _ = seeded
    _dispatcher(conn)
    view = _personal(browser_api)[1]
    draft = {"target": view["target"], "topic": None, "focus": None, "body": "not for another dispatcher"}
    status, result = _personal(browser_api, data=draft)
    assert status == 200
    _dispatcher(conn, "next-desk")
    assert not mailbox.pending_for(conn, "next-desk", time.time())
    assert not mailbox.pending_for(conn, "desk", time.time())
    refreshed = _personal(browser_api)[1]
    assert refreshed["messages"][-1]["stage"] == "expired" and refreshed["messages"][-1]["id"] == result["id"]
    assert refreshed["target"]["to"] == "next-desk"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_dispatcher_worker_progress_is_summarized_not_copied(browser_api, seeded):
    conn, _ = seeded
    _dispatcher(conn)
    view = _personal(browser_api)[1]
    draft = {"target": view["target"], "topic": None, "focus": None, "body": "two changes"}
    _, result = _personal(browser_api, data=draft)
    now = time.time()
    with conn:
        mailbox.mark_delivered(conn, [result["id"]], "desk", "hook-inject", now)
        h = mailbox.send(
            conn,
            kind="handoff",
            sender="desk",
            to_type="session",
            to_value="web-sid",
            subject="Test",
            body="ASSIGNMENT_TEXT",
            refs=["#" + result["id"]],
            sender_verified=True,
            now=now,
        )
        mailbox.mark_delivered(conn, [h], "web-sid", "hook-inject", now)
        mailbox.ack(conn, h, "web-sid", now, "accepted")
        mailbox.send(
            conn,
            kind="reply",
            sender="web-sid",
            to_type="session",
            to_value="desk",
            reply_to=h,
            body="WORKER_TEXT",
            sender_verified=True,
            now=now,
        )
    view = _personal(browser_api)[1]
    group = next(group for group in view["topics"] if group["id"] == result["topic"])
    assert group["workers"][0]["state"] == "accepted"
    assert group["workers"][0]["replies"] == 1
    assert "ASSIGNMENT_TEXT" not in str(view) and "WORKER_TEXT" not in str(view)
    # A private one-line excerpt must never enter the shared list, even from the same cache.
    tasks_view = _personal(browser_api, "/api/tasks")[1]
    task_id = str(group["workers"][0]["task"])
    assert tasks_view["previews"][task_id]["text"] == "WORKER_TEXT"
    assert "ASSIGNMENT_TEXT" not in str(tasks_view)
    assert b"WORKER_TEXT" not in browser_api("/api/tasks", operator=False)[2]
    assert b"WORKER_TEXT" not in browser_api("/api/tasks", **{"X-Stoner-Operator": "unpaired"})[2]
    timeline = _personal(browser_api, "/api/sessions/web-sid/timeline")[1]
    assert "ASSIGNMENT_TEXT" in str(timeline) and "WORKER_TEXT" in str(timeline)
    assert "PRIVATE" not in str(timeline)
    assert b"WORKER_TEXT" not in browser_api("/api/sessions/web-sid/conversation")[2]
    with conn:
        # The fake worker and the dispatcher must not share a process identity.
        conn.execute("UPDATE agent_session SET pid=? WHERE session_id='web-sid'", (os.getppid(),))
        followup = mailbox.send(
            conn,
            kind="handoff",
            sender="desk",
            to_type="session",
            to_value="web-sid",
            subject="Check again",
            body="FOLLOW_UP",
            sender_verified=True,
            now=now,
            follow_up=group["workers"][0]["task"],
            lineage={os.getpid(): None},
        )
        mailbox.mark_delivered(conn, [followup], "web-sid", "hook-inject", now)
        mailbox.send(
            conn,
            kind="reply",
            sender="web-sid",
            to_type="session",
            to_value="desk",
            reply_to=followup,
            body="FOLLOW_UP_REPLY",
            sender_verified=True,
            now=now,
        )
    view = _personal(browser_api)[1]
    (worker,) = next(g["workers"] for g in view["topics"] if g["id"] == result["topic"])
    assert worker["replies"] == 2 and "FOLLOW_UP_REPLY" not in str(view)
    assert "FOLLOW_UP_REPLY" in str(_personal(browser_api, "/api/sessions/web-sid/timeline")[1])
    preview = _personal(browser_api, "/api/tasks")[1]["previews"][task_id]
    assert preview["text"] == "FOLLOW_UP_REPLY"
    scoped = _personal(browser_api, "/api/sessions/web-sid/timeline?task=" + task_id)
    assert scoped[0] == 200 and "FOLLOW_UP_REPLY" in str(scoped[1])
    assert _personal(browser_api, "/api/sessions/web-sid/timeline?task=999999")[0] == 404
    assert _personal(browser_api, "/api/sessions/web-sid/timeline?task=1&task=2")[0] == 400
    assert browser_api("/api/sessions/web-sid/timeline?task=" + task_id, operator=False)[0] == 403
    with conn:
        conn.execute("INSERT INTO session_guard VALUES ('web-sid','other',?)", (now,))
    assert _personal(browser_api, "/api/sessions/web-sid/timeline")[0] == 403
    assert _personal(browser_api, "/api/tasks")[1]["previews"] == {}


@pytest.fixture
def upgraded(monkeypatch, tmp_path):
    """Dashboards opened from different code folders, seen by a Homebrew install at version 2."""
    from stoner import distribution, top_web_daemon
    _no_agent_markers(monkeypatch)
    monkeypatch.setattr(top_web, "open_browser", lambda url: True)
    cellar = tmp_path.resolve() / "Cellar/stoner"
    (cellar / "2").mkdir(parents=True)
    (tmp_path / "opt").symlink_to(cellar / "2")
    monkeypatch.setattr(distribution, "brew_prefix", lambda: tmp_path / "opt")
    servers = []

    def opened(code, writable=True):
        """A dashboard in this process, with the record that _serve would write."""
        server = top_web.Server(None, 5, writable=writable)
        server.managed = True
        servers.append(server)
        monkeypatch.setattr(top_web_daemon, "_code", lambda: Path(code or "/unknown"))
        with top_web_daemon._state(top_web_daemon._name(writable), create=True) as fd:
            os.pwrite(fd, json.dumps({"port": server.server_port, "token": server.token, "root": None, "interval": 5,
                                      **({"code": str(code)} if code else {})}).encode(), 0)

        def serve():
            with server:  # closes its database connection in the thread that opened it
                while not server.finished():
                    server.handle_request()

        server.thread = threading.Thread(target=serve, daemon=True)
        server.thread.start()
        return server

    yield cellar, opened, lambda: monkeypatch.setattr(top_web_daemon, "_code", lambda: cellar / "2/stoner")
    for server in servers:
        server.stopping = True
        with contextlib.suppress(OSError), closing(socket.create_connection((top_web.LOOPBACK, server.server_port), timeout=1)):
            pass
        server.thread.join(5)


def _retire(server, value="1"):
    """As the new version asks: a request also wakes the server, which waits for one without a timeout."""
    from stoner import top_web_daemon
    method = "POST" if value == "1" else "GET"
    assert top_web_daemon._request({"port": server.server_port, "token": server.token}, method, **{"X-Stoner-Retire": value})


def test_upgrade_retires_only_older_versions_of_the_same_install(upgraded, tmp_path, capsys):
    from stoner import top_web_daemon
    cellar, opened, now_current = upgraded
    old, worktree, unknown, reader = (opened(cellar / "1/stoner"), opened(tmp_path / "worktree/src/stoner"), opened(None),
                                      opened(cellar / "1/stoner", writable=False))
    current = opened(cellar / "2/stoner")
    now_current()
    assert top_web_daemon.retire_replaced(True) == (1, 1)
    assert [s.retiring for s in (old, worktree, unknown, reader, current)] == [True, False, False, False, False]
    top_web.run(None, 5, writable=True)
    out = capsys.readouterr().out
    assert "업데이트 전 대시보드 1개" in out and "알 수 없는 대시보드 1개" in out


def test_source_checkout_never_retires_a_dashboard(upgraded, monkeypatch):
    from stoner import distribution, top_web_daemon
    cellar, opened, now_current = upgraded
    old = opened(cellar / "1/stoner")
    now_current()
    monkeypatch.setattr(distribution, "brew_prefix", lambda: None)
    assert top_web_daemon.retire_replaced(True) == (0, 0) and not old.retiring


def test_reused_port_or_wrong_token_is_left_alone(upgraded):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from stoner import top_web_daemon
    cellar, opened, now_current = upgraded
    seen = []

    class Other(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(self.path)
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):
            pass

    old = opened(cellar / "1/stoner")
    record = store.data_dir() / "top-web" / top_web_daemon._name(True)
    now_current()
    with HTTPServer((top_web.LOOPBACK, 0), Other) as other:
        threading.Thread(target=other.serve_forever, daemon=True).start()
        state = json.loads(record.read_text())
        record.write_text(json.dumps({**state, "port": other.server_port}))
        assert top_web_daemon.retire_replaced(True) == (0, 0) and seen  # answered, but not as a stoner dashboard
        other.shutdown()
    record.write_text(json.dumps({**state, "port": other.server_port}))
    assert top_web_daemon.retire_replaced(True) == (0, 0) and record.read_bytes() == b""  # nothing listens: forgotten
    record.write_text(json.dumps({**state, "token": "x" * 43}))
    assert top_web_daemon.retire_replaced(True) == (0, 0) and not old.retiring


def test_dashboard_keeps_working_after_an_upgrade_deletes_its_code(tmp_path):
    import shutil
    code = tmp_path / "Cellar/stoner/1"
    shutil.copytree(Path(top_web.__file__).parent, code / "stoner", ignore=shutil.ignore_patterns("__pycache__"))
    script = ("import shutil, sys\nfrom stoner import top_web_daemon\ntop_web_daemon._preload()\nshutil.rmtree(sys.argv[1])\n"
              "from stoner import answered, guard, incident, remote, tabscreen, top_dispatch, top_history\n"
              "from stoner.channels import telegram\nprint(remote.__file__)")
    env = {**os.environ, "PYTHONPATH": str(code), "PYTHONDONTWRITEBYTECODE": "1"}
    done = subprocess.run([sys.executable, "-c", script, str(code)], capture_output=True, text=True, env=env, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert str(code) in done.stdout and not code.exists()


@pytest.fixture
def replaced_page(upgraded, seeded, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    monkeypatch.setattr(top_web, "PAGE_KEEP", 2.0)
    monkeypatch.setattr(top_web, "RETIRE_CHECK", 0.2)
    _dispatcher(seeded[0])
    cellar, opened, _ = upgraded
    server = opened(cellar / "1/stoner")
    server.page_keep = 2.0
    with playwright.sync_playwright() as driver:
        if not Path(driver.chromium.executable_path).exists():
            pytest.skip("Install Playwright Chromium and set PLAYWRIGHT_BROWSERS_PATH")
        browser = driver.chromium.launch()
        page = browser.new_page()
        page.set_default_timeout(8000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{server.origin}/#{server.token}.{server.operator}")
        page.locator("#desk-connection[data-online=true]").wait_for(state="attached")
        yield server, page, playwright.expect
        browser.close()
        assert not errors


def _hide(page, hidden=True):
    page.evaluate("hidden => { Object.defineProperty(document, 'hidden', {value: hidden, configurable: true});"
                  "document.dispatchEvent(new Event('visibilitychange')); }", hidden)


def test_replaced_page_sends_the_unsent_question_then_lets_the_server_stop(replaced_page, seeded):
    server, page, expect = replaced_page
    notice = page.locator("#server-notice")
    assert notice.is_hidden()
    page.locator("#desk-input").fill("unsent question")
    _hide(page)  # before the next refresh
    page.wait_for_timeout(300)
    _retire(server)
    server.thread.join(4)
    assert server.thread.is_alive()
    _hide(page, False)
    expect(notice).to_contain_text("You can still send")
    page.locator("#desk-input").press("Enter")
    expect(notice).to_contain_text("no longer refreshes")
    assert seeded[0].execute("SELECT COUNT(*) FROM message WHERE body LIKE '%unsent question%'").fetchone()[0] == 1
    server.thread.join(6)
    assert not server.thread.is_alive()
    page.locator("#desk-input").fill("late text")
    expect(notice).to_contain_text("can no longer send")
    assert page.locator("#desk-input").input_value() == "late text"


def test_replaced_page_without_unsent_text_does_not_hold_the_server(replaced_page):
    server, page, _ = replaced_page
    page.locator("#desk-input").fill("typed")
    page.locator("#desk-input").fill("")
    _hide(page)
    page.wait_for_timeout(300)
    _retire(server)
    server.thread.join(6)
    assert not server.thread.is_alive()


def test_reloading_a_replaced_page_keeps_its_unsent_text(replaced_page):
    server, page, expect = replaced_page
    page.locator("#desk-input").fill("keep me")
    _retire(server)
    server.thread.join(4)  # only the unsent text holds the server now
    page.reload()
    expect(page.locator("#desk-input")).to_have_value("keep me")
    expect(page.locator("#server-notice")).to_contain_text("You can still send", timeout=8000)
    assert server.thread.is_alive()


def test_closing_a_visible_tab_with_unsent_text_releases_the_server(replaced_page):
    server, page, _ = replaced_page
    page.locator("#desk-input").fill("abandoned")
    _retire(server)
    page.wait_for_timeout(300)
    page.goto("about:blank")
    server.thread.join(6)
    assert not server.thread.is_alive()


def test_replaced_page_says_when_a_new_schema_refuses_its_text(replaced_page, seeded, monkeypatch):
    server, page, expect = replaced_page
    page.locator("#desk-input").fill("cannot be saved")
    monkeypatch.setattr(top_web.store, "SCHEMA_VERSION", 1)
    with seeded[0] as conn:  # a migration also writes to the database
        store.set_setting(conn, "note", "migrated")
    _retire(server)
    expect(page.locator("#server-notice")).to_contain_text("can no longer send", timeout=8000)
    page.reload()  # the editor cannot load it any more, so the notice shows it
    expect(page.locator("#server-notice pre")).to_have_text("cannot be saved", timeout=8000)


def test_typing_without_a_server_does_not_multiply_refreshes(replaced_page):
    server, page, _ = replaced_page
    server.stopping = True
    server.thread.join(8)
    requests = []
    page.on("request", lambda request: requests.append(request.url))
    for text in ("a", "", "b", "", "c", ""):
        # The question field locks once the connection is lost; other fields still send input events.
        page.locator("#desk-input").evaluate("(field, text) => { field.value = text; field.dispatchEvent(new Event('input', {bubbles: true})); }", text)
        page.wait_for_timeout(150)
    requests.clear()
    page.wait_for_timeout(6000)  # one refresh every five seconds
    assert 1 <= sum("/api/tasks" in url for url in requests) <= 2


def test_reload_retries_until_the_unsent_text_is_back(replaced_page):
    server, page, expect = replaced_page
    page.locator("#desk-input").fill("still here")
    _retire(server)
    page.wait_for_timeout(300)
    page.route("**/api/dispatcher?*", lambda route: route.fulfill(status=503, body="{}"), times=1)
    page.reload()
    expect(page.locator("#desk-input")).to_have_value("still here", timeout=8000)


def test_hung_port_does_not_hold_up_opening(upgraded, monkeypatch):
    from stoner import top_web_daemon
    cellar, opened, now_current = upgraded
    opened(cellar / "1/stoner")
    record = store.data_dir() / "top-web" / top_web_daemon._name(True)
    old = opened(cellar / "0/stoner")
    now_current()
    monkeypatch.setattr(top_web_daemon, "RETIRE_WAIT", 1)
    with closing(socket.create_server((top_web.LOOPBACK, 0))) as silent:  # accepts, never answers
        record.write_text(json.dumps({**json.loads(record.read_text()), "port": silent.getsockname()[1]}))
        started = time.monotonic()
        assert top_web_daemon.retire_replaced(True) == (1, 0) and old.retiring
        assert time.monotonic() - started < 1.8  # not the two seconds that the silent port takes
        deadline = time.monotonic() + 5
        while any(t.name.endswith("(_retire)") for t in threading.enumerate()) and time.monotonic() < deadline:
            time.sleep(0.05)


def test_reopened_version_keeps_its_dashboard(upgraded):
    from stoner import top_web_daemon
    cellar, opened, _ = upgraded
    server = opened(cellar / "1/stoner")
    _retire(server)
    assert server.retiring
    url, _ = top_web_daemon.start(None, 5, True)  # downgraded: the same code opens again
    assert f":{server.server_port}/" in url and not server.retiring and server.timeout is None


def test_served_dashboard_loads_its_modules_at_startup(monkeypatch, tmp_path):
    from stoner import top_web_daemon
    loaded = threading.Event()
    monkeypatch.setattr(top_web_daemon, "_preload", loaded.set)
    record = tmp_path / "record"
    fd = os.open(record, os.O_RDWR | os.O_CREAT, 0o600)
    thread = threading.Thread(target=top_web_daemon._serve, args=(fd, None, 5, False), daemon=True)
    thread.start()
    assert loaded.wait(5)
    state = json.loads(record.read_text())
    assert state["code"] == str(Path(top_web.__file__).resolve().parent)
    assert top_web_daemon._request(state, "POST")
    thread.join(5)
    assert not thread.is_alive()


def test_processes_started_after_an_upgrade_use_the_current_interpreter(monkeypatch, tmp_path):
    from stoner import distribution
    monkeypatch.setattr(distribution, "_after_upgrade", None)
    monkeypatch.setattr(distribution, "brew_prefix", lambda: tmp_path / "opt")
    assert distribution.python() == sys.executable
    distribution.remember_python()
    assert distribution.python() == sys.executable
    monkeypatch.setattr(sys, "executable", str(tmp_path / "Cellar/stoner/1/libexec/bin/python"))
    assert distribution.python() == str(tmp_path / "opt/libexec/bin/python")


def test_retired_dashboard_waits_for_open_pages_unsent_text_and_reports(upgraded, monkeypatch):
    from concurrent.futures import Future
    cellar, opened, _ = upgraded
    clock = [1000.0]
    monkeypatch.setattr(top_web.time, "monotonic", lambda: clock[0])
    server = top_web.Server(None, 5, writable=True)
    try:
        server.seen("page;draft")
        assert not server.finished()  # not asked to retire
        server.retire()
        clock[0] += top_web.PAGE_KEEP + 1
        assert not server.finished()  # a hidden page still holds text
        server.seen("page")
        assert not server.finished()
        clock[0] += top_web.PAGE_KEEP + 1
        server.weekly_report.future = Future()
        assert not server.finished()  # a report is being written
        server.weekly_report.future.set_result({})
        assert server.finished()
        server.seen("page;draft")
        server.seen("page;closed")
        assert not server.finished()  # a reload closes the page first and needs the server to come back
        clock[0] += top_web.PAGE_KEEP + 1
        assert server.finished()
        server.seen("other;draft")
        clock[0] += top_web.DRAFT_KEEP + 1
        assert server.finished()  # a tab that vanished cannot keep it forever
        server.seen("bad page\n;draft")
        assert not server.pages.keys() & {"bad page"}
    finally:
        server.server_close()
    slow = top_web.Server(None, 300, writable=True)
    try:
        slow.seen("page")
        slow.retire()
        clock[0] += 301
        assert not slow.finished()  # the page asks only every 300 seconds
        clock[0] += top_web.PAGE_KEEP
        assert slow.finished()
    finally:
        slow.server_close()


def test_operator_access_not_in_control_file_or_plain_reopened_url(monkeypatch, seeded):
    from urllib.parse import urlsplit
    from stoner import top_web_daemon

    _no_agent_markers(monkeypatch)
    try:
        launched, _ = top_web_daemon.start(None, 5, True)
        control, operator = urlsplit(launched).fragment.split(".")
        reopened, _ = top_web_daemon.start(None, 5, True)
        assert urlsplit(reopened).fragment == control
        assert operator not in (store.data_dir() / "top-web" / top_web_daemon._name(True)).read_text()
        assert operator != control

        def access(key):
            with closing(http.client.HTTPConnection(urlsplit(reopened).netloc, timeout=3)) as client:
                client.request("GET", "/api/dispatcher", headers={"X-Stoner-Token": control, "X-Stoner-Operator": key})
                return client.getresponse().status

        assert access(control) == 403
        assert access(operator) == 200
    finally:
        top_web_daemon.stop()


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_worker_claude_timeline_ignores_injected_or_unrelated_rows(browser_api, seeded):
    conn, _ = seeded
    with conn:
        _claude_session(conn, "claude-one", time.time())
    folder = Path(os.environ["HOME"]) / ".claude/projects/unit"
    folder.mkdir(parents=True)
    path = folder / "claude-one.jsonl"

    def message(role, body, **extra):
        return json.dumps(
            {
                "sessionId": "claude-one",
                "timestamp": "2026-12-10T05:03:00Z",
                "type": role,
                "message": {"role": role, "content": body},
                **extra,
            }
        )

    path.write_text(
        "\n".join(
            [
                message("user", "첫 번째 질문"),
                message("user", "PRIVATE", sessionId="claude-two"),
                message("assistant", "PRIVATE", isSidechain=True),
                message("user", "<system-reminder>PRIVATE"),
                message("assistant", [{"type": "thinking", "thinking": "PRIVATE"}, {"type": "text", "text": "실제 응답"}]),
                message("assistant", [{"type": "tool_use", "name": "Read", "input": {"path": "PRIVATE"}}]),
                message("user", [{"type": "tool_result", "content": "PRIVATE"}]),
                "invalid tail",
            ]
        )
    )
    url = "/api/sessions/claude-one/timeline"
    status, result = _personal(browser_api, url)
    assert status == 200 and "PRIVATE" not in str(result)
    assert [r["text"] for r in result["rows"]] == ["첫 번째 질문", "실제 응답", "Read"]
    original = path.rename(folder / "source")
    path.symlink_to(original)
    assert _personal(browser_api, url)[1]["rows"] == []


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_dispatcher_long_thread_keeps_latest_twenty_replies(browser_api, seeded):
    conn, _ = seeded
    _dispatcher(conn)
    draft = {"target": _personal(browser_api)[1]["target"], "topic": None, "focus": None, "body": "상태 확인"}
    _, result = _personal(browser_api, data=draft)
    mid = result["id"]
    now = time.time()
    with conn:
        mailbox.mark_delivered(conn, [mid], "desk", "hook-inject", now)
        for n in range(22):
            mailbox.send(conn, kind="reply", sender="desk", to_type="top", to_value=mid, reply_to=mid, body=f"답장 {n}", now=now + n)
    view = _personal(browser_api)[1]
    assert [row["text"] for row in view["messages"]] == ["상태 확인", *(f"답장 {n}" for n in range(2, 22))]


def test_dispatcher_bar_and_archive_controls_have_distinct_targets(browser_api):
    from html.parser import HTMLParser

    class Controls(HTMLParser):
        def handle_starttag(self, tag, attrs):
            fields = dict(attrs)
            if key := fields.get("id"):
                controls[key] = tag, fields

    controls = {}
    Controls().feed(browser_api("/", token=False)[2].decode())
    assert not {"desk-all", "desk-overview", "desk-group", "desk-list"} & controls.keys()
    assert controls["desk-toggle"][1]["aria-controls"] == "desk-recent"
    assert controls["desk-input"][1]["rows"] == "1"
    for key in ("desk-history", "desk-pending", "desk-inbox", "desk-later", "desk-first"):
        assert controls[key][1]["aria-haspopup"] == "dialog"
        assert controls[key][1]["aria-controls"] == "desk-archive"


@pytest.fixture
def dispatcher_page(browser_api, seeded, request):
    """Opt in with Playwright and Chromium. A layout engine is needed to test offscreen replies."""
    playwright = pytest.importorskip("playwright.sync_api")
    server = browser_api.server
    _dispatcher(seeded[0])
    with playwright.sync_playwright() as driver:
        if not Path(driver.chromium.executable_path).exists():
            pytest.skip("Install Playwright Chromium and set PLAYWRIGHT_BROWSERS_PATH")
        browser = driver.chromium.launch()
        page = browser.new_page(viewport={"width": 1080, "height": 680}, **getattr(request, "param", {}))
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{server.origin}/#{server.token}.{server.operator}")
        find, expect = page.locator, playwright.expect
        find("#desk-connection[data-online=true]").wait_for(state="attached")
        yield page, expect
        browser.close()
        assert not errors


def test_task_previews_mask_only_the_latest_visible_message_per_task(seeded):
    from stoner import top_history, top_message

    conn, _ = seeded
    _dispatcher(conn)
    now = time.time() - 60
    with conn:
        for title in ("Worker", "Operator", "Answer"):
            root = mailbox.send(conn, kind="handoff", sender="desk", to_type="session", to_value="web-sid",
                                subject=title, body="Brief", sender_verified=True, now=now)
            mailbox.mark_delivered(conn, [root], "web-sid", "hook-inject", now)
            mailbox.ack(conn, root, "web-sid", now, "accepted")
            # Equal timestamps use insertion order. A newer private reply must not hide the visible one.
            for body in ("Earlier", title, "Private"):
                mid = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="desk",
                                   reply_to=root, body=body, sender_verified=True, now=now + 1)
            conn.execute("INSERT INTO message_guard(message_id,peer) VALUES(?, 'private')", (mid,))
            if title != "Worker":
                question, _ = top_message.send(conn, "web-sid", "My " + title, now + 2, reply_to=root)
                mailbox.mark_delivered(conn, [question], "web-sid", "hook-inject", now + 2)
                if title == "Answer":
                    mailbox.send(conn, kind="reply", sender="web-sid", to_type="top", to_value=question, reply_to=question,
                                 body="Final answer", sender_verified=True, now=now + 3)

    masked = []

    def mask(body):
        masked.append(body)
        return top_web_data._text(body)

    with closing(top_web.Dashboard("/r", 5, writable=True)) as dashboard:
        rows = dashboard.get("tasks", "")["rows"]
        reader = dashboard._connection()
        reader.create_function("top_web_reply_text", 1, mask, deterministic=True)
        previews = top_history.task_previews(reader, rows)
    assert sorted((p["text"], p["mine"]) for p in previews.values()) == [
        ("Final answer", False), ("My Operator", True), ("Worker", False)]
    assert sorted(masked) == ["Final answer", "My Operator", "Worker"]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_task_preview_follows_verified_top_replies_only(browser_api, seeded):
    from stoner import top_message

    conn, _ = seeded
    _dispatcher(conn)
    now = time.time() - 30
    with conn:
        root = mailbox.send(conn, kind="handoff", sender="desk", to_type="session", to_value="web-sid",
                            subject="Preview", body="PRIVATE_ASSIGNMENT", sender_verified=True, now=now)
        mailbox.mark_delivered(conn, [root], "web-sid", "hook-inject", now)
        mailbox.ack(conn, root, "web-sid", now + 1, "accepted")
    row = next(r for r in _personal(browser_api, "/api/tasks")[1]["rows"] if r.get("message", {}).get("replyTo") == root)
    with conn:
        mid, _ = top_message.send(conn, "web-sid", "Local\nquestion", now + 2, reply_to=root, bound=row["binding"])
        mailbox.mark_delivered(conn, [mid], "web-sid", "hook-inject", now + 3)
    previews = _personal(browser_api, "/api/tasks")[1]["previews"]
    assert previews == {row["id"]: {"id": mid, "time": now + 2, "mine": True, "text": "Local question"}}
    with conn:
        for offset, verified in enumerate((True, False)):
            body = "First\nanswer token=abc_credential_that_must_be_masked " + "x" * 140 if verified else "PRIVATE_UNVERIFIED"
            mailbox.send(conn, kind="reply", sender="web-sid", to_type="top", to_value=mid, reply_to=mid,
                         body=body, sender_verified=verified, now=now + 4 + offset)
    preview = _personal(browser_api, "/api/tasks")[1]["previews"][row["id"]]
    assert not preview["mine"] and preview["text"].startswith("First answer")
    assert len(preview["text"]) == 121 and preview["text"].endswith("…") and "abc_credential" not in preview["text"]
    assert b"First answer" not in browser_api("/api/tasks", operator=False)[2]
    # A reply to a worker's question goes through that question, one hop
    # farther than an ordinary message sent directly to the assignment.
    with conn:
        qid = mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="desk",
                           reply_to=root, body="Ready?", sender_verified=True, now=now + 6)
    waittab.mark(conn, "web-sid", lanes.REPLY_REASON, now + 7, move=False, reply_id=qid)
    with conn:
        mid, _ = top_message.send(conn, "web-sid", "Continue", now + 8, reply_to=root,
                                  bound={**row["binding"], "question": qid}, wait_since=now + 7)
        mailbox.mark_delivered(conn, [mid], "web-sid", "hook-inject", now + 9)
        mailbox.send(conn, kind="reply", sender="web-sid", to_type="top", to_value=mid,
                     reply_to=mid, body="Resumed", sender_verified=True, now=now + 10)
    assert _personal(browser_api, "/api/tasks")[1]["previews"][row["id"]]["text"] == "Resumed"
    timeline = _personal(browser_api, "/api/sessions/web-sid/timeline?task=" + row["id"])[1]
    assert [item.get("text") for item in timeline["rows"]][-2:] == ["Continue", "Resumed"]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_task_worker_arrival_is_read_only_in_its_visible_thread(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    find = page.locator
    conn, _ = seeded
    now = time.time() - 30
    with conn:
        root = mailbox.send(conn, kind="handoff", sender="desk", to_type="session", to_value="web-sid",
                            subject="Current assignment", body="Brief", sender_verified=True, now=now)
        mailbox.ack(conn, root, "web-sid", now + 1, "accepted")
    page.reload()
    row = find("#rows tr[data-id]").filter(has_text="Current assignment")
    expect(row).to_be_visible()
    with conn:
        mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="desk", reply_to=root,
                     body="Worker update", sender_verified=True, now=now + 2)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(row.locator(".task-snippet")).to_contain_text("Worker update")
    expect(row.locator(".task-unread")).to_be_visible()
    row.locator(".row-title").click()
    find("#desk-quick").click()
    expect(find("#task-direct.new-reply")).to_be_visible()
    expect(find("#desk-feed")).not_to_contain_text("Worker update")
    find("#task-direct").click()
    expect(find("#reply-history")).to_contain_text("Worker update")
    expect(find("#task-direct.new-reply")).to_have_count(0)
    find("#close").click()
    expect(row.locator(".task-unread")).to_have_count(0)


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_task_dispatcher_snippet_opens_its_own_thread(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    find = page.locator
    conn, tid = seeded
    task = find(f'#rows [data-id="{tid}"]')
    now = time.time() - 20
    topic = next(t for t in _personal(browser_api)[1]["topics"] if any(w["task"] == tid for w in t["workers"]))
    focus = next(w["focus"] for w in topic["workers"] if w["task"] == tid)
    with conn:
        question = _desk_question(conn, "What changed?", now, focus, topic["id"])
        _desk_answer(conn, question, "Task answer", now + 1)
        other = _desk_question(conn, "Unrelated", now + 2)
        _desk_answer(conn, other, "Other answer", now + 3)
    page.reload()
    expect(task.locator(".task-snippet")).to_contain_text("Task answer")
    expect(task.locator(".task-unread")).to_be_visible()
    task.locator(".task-unread").click()
    expect(find("#detail.side-pane #desk-input")).to_be_visible(timeout=1200)
    expect(find("#desk-feed")).to_contain_text("Task answer")
    expect(find("#desk-feed")).not_to_contain_text("Other answer")
    expect(find("#desk-quote")).to_contain_text(f"#{tid}")
    expect(find("#desk-inbox .desk-unread")).to_have_text("1")
    find("#close").click()
    expect(task.locator(".task-unread")).to_be_hidden()
    expect(find("#desk-inbox .desk-unread")).to_have_text("1")
    assert "Task answer" not in page.url
    task.locator(".task-snippet").focus()
    with conn:
        tasks.add(conn, "New arrival", time.time(), owner="web-sid")
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(find("#rows .row-title")).to_have_count(2)
    expect(task.locator(".task-snippet")).to_be_focused(timeout=1000)
    page.keyboard.press("Enter")
    expect(find("#detail.side-pane #desk-input")).to_be_focused()
    find("#desk-input").fill("Current task draft")
    find("#desk-first").click()
    expect(find("#desk-archive")).to_contain_text("Other answer")
    find("#desk-archive .qa-follow").first.click()
    expect(find("#desk-quote")).to_contain_text("Unrelated")
    expect(find("#desk-input")).to_have_value("")
    expect(find("#detail")).to_be_hidden()
    task.locator(".task-snippet").click()
    expect(find("#desk-input")).to_have_value("Current task draft")
    find("#desk-feed button").last.click()
    find("#desk-archive .qa-follow").first.click()
    expect(find("#desk-quote")).to_contain_text("What changed?")
    find("#desk-input").fill("Quoted draft")
    find("#task-direct").click()
    find("#desk-quick").click()
    expect(find("#desk-input")).to_have_value("Quoted draft", timeout=1200)
    find("#close").click()
    expect(task.locator(".task-draft")).to_be_visible()
    task.locator(".task-draft").click()
    expect(find("#detail.side-pane #desk-input")).to_have_value("Quoted draft", timeout=1200)
    expect(find("#desk-quote")).to_contain_text("What changed?")
    find("#desk-quote button").last.click()
    expect(find("#desk-quote")).to_contain_text(f"#{tid}")
    expect(find("#desk-input")).to_have_value("Current task draft")
    find("#desk-quote button").last.click()
    expect(find("#desk-quote")).to_be_hidden()
    expect(find("#detail")).to_be_hidden()


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_inline_dispatcher_recovers_task_after_other_questions_push_it_out(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    find = page.locator
    conn, tid = seeded
    now = time.time() - 400
    topic = next(t for t in _personal(browser_api)[1]["topics"] if any(w["task"] == tid for w in t["workers"]))
    focus = next(w["focus"] for w in topic["workers"] if w["task"] == tid)
    with conn:
        for n in range(6):
            mid = _desk_question(conn, f"Task question {n}", now + 2 * n, focus, topic["id"])
            _desk_answer(conn, mid, f"Task answer {n}", now + 2 * n + 1)
        for n in range(125):
            _desk_question(conn, f"Unrelated {n}", now + 20 + n)
    reads = []
    page.on("request", lambda req: reads.append(req.post_data_json) if req.url.endswith("/api/dispatcher/history") else None)
    page.reload()
    find("#desk-connection[data-online=true]").wait_for(state="attached")
    find(f'#rows [data-id="{tid}"] .row-title').click()
    find("#reply-body").fill("Worker draft")
    assert not reads
    find("#desk-quick").click()
    feed = find("#desk-feed")
    expect(feed).to_contain_text("Task answer 5")
    expect(feed.locator("button")).to_have_count(10)
    expect(feed).not_to_contain_text("Unrelated")
    expect(feed).not_to_contain_text("Task answer 0")
    find("#desk-input").fill("Dispatcher draft")
    with conn:
        _desk_answer(conn, mid, "Late answer", now + 300)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(feed).to_contain_text("Late answer")
    expect(feed).to_contain_text("Task answer 4")
    expect(feed.get_by_text("Task answer 5", exact=True)).to_have_count(1)
    expect(find("#desk-input")).to_have_value("Dispatcher draft")
    expect(find("#desk-input")).to_be_focused()
    assert reads == [{"task": tid}]
    feed.get_by_text("Task answer 4", exact=True).click()
    find("#desk-archive .qa-follow").click()
    expect(find("#desk-quote")).to_contain_text("Task question 4")
    find("#task-direct").click()
    expect(find("#reply-body")).to_have_value("Worker draft")


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_task_table_uses_the_full_width_with_a_completed_group(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    find = page.locator
    conn, tid = seeded
    now = time.time() - 30
    with conn:
        root = mailbox.send(conn, kind="handoff", sender="desk", to_type="session", to_value="web-sid",
                            subject="Earlier job", body="Brief", sender_verified=True, now=now)
        mailbox.ack(conn, root, "web-sid", now + 1, "accepted")
        mailbox.ack(conn, root, "web-sid", now + 2, "completed")
    page.reload()
    expect(find(".task-section")).to_be_visible()
    find(f'#rows [data-id="{tid}"] .row-title').click()
    for width in (561, 560, 760, 1080):
        page.set_viewport_size({"width": width, "height": 680})
        page.wait_for_function("""() => {
            const rows = document.querySelector('#rows').offsetWidth;
            return document.querySelector('.task-section td').offsetWidth >= rows - 2;
        }""")
        expect(find("#reply-send")).to_be_in_viewport(ratio=1)
    hits = []

    def screen(route):
        hits.append(route.request.method)
        route.fulfill(json={"screen": "Screen preview", "terminal": "test"})

    page.route("**/api/sessions/web-sid/screen", screen)
    find("#task-more summary").click()
    assert not hits
    find("#task-screen").click()
    expect(find("#reply-preview pre")).to_have_text("Screen preview")
    assert hits == ["GET"]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_task_recipient_switch_keeps_one_editor_and_drafts(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    page.set_viewport_size({"width": 1440, "height": 800})  # the pane is beside the list
    find = page.locator
    conn, tid = seeded
    task = find(f'#rows [data-id="{tid}"]')
    title = task.locator(".row-title")
    title.click()
    expect(find("#desk-input")).to_be_hidden(timeout=1000)
    expect(find("#task-direct")).to_have_attribute("aria-pressed", "true")
    expect(find("#desk-pin")).to_be_hidden()
    expect(find("#session-info")).to_be_hidden()
    find("#reply-body").fill("워커 쪽 초안")
    find("#desk-quick").click()
    expect(find("#conversation")).to_be_hidden()
    expect(find("#detail.side-pane #desk-input")).to_be_focused()
    expect(find("#desk-quick")).to_have_attribute("aria-pressed", "true")
    expect(find("#desk-quote")).to_contain_text(f"#{tid}")
    find("#desk-input").fill("디스패처 쪽 초안")
    find("#task-direct").click()
    expect(find("#desk-input")).to_be_hidden()
    expect(find("#reply-body")).to_have_value("워커 쪽 초안")
    title.click()
    expect(task.locator(".task-draft")).to_contain_text("Draft")
    expect(task).not_to_contain_text("쪽 초안")
    expect(find("#desk-input")).to_be_visible()
    expect(find("#desk-input")).to_have_value("")
    title.click()
    find("#reply-body").fill("")
    find("#reply-body").press("Control+j")
    expect(find("#desk-input")).to_have_value("디스패처 쪽 초안")
    find("#desk-input").fill("")
    find("#desk-input").press("Escape")
    expect(find("#reply-body")).to_be_focused()
    find("#task-more summary").click()
    expect(find("#desk-pin")).to_be_visible()
    page.keyboard.press("Escape")
    expect(find("#desk-pin")).to_be_hidden()
    expect(find("#reply-body")).to_be_visible()
    title.click()
    expect(task.locator(".task-draft")).to_be_hidden()
    assert conn.execute("SELECT count(*) FROM message WHERE sender='user'").fetchone()[0] == 0


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_task_home_worker_chat_and_browser_history(browser_api, seeded, dispatcher_page, monkeypatch):
    from stoner import top_history

    page, expect = dispatcher_page
    find = page.locator
    conn, tid = seeded
    monkeypatch.setattr(top_history, "_terminal", lambda agent, sid: [
        {"mine": False, "text": f"진행 중 {sid}", "time": time.time(), "source": "terminal", "kind": "message"}
    ])
    expect(find("body")).to_have_attribute("data-page", "tasks")
    expect(find('#views [data-view="dispatcher"]')).to_have_count(0)
    expect(find("#desk-recent")).to_be_hidden()
    expect(find("#desk-input")).to_be_visible()
    find('[data-task-state="working"]').click()
    assert "status=working" in page.url
    task = find(f'#rows [data-id="{tid}"] .row-title')
    columns = find("#headers th").evaluate_all("cells => cells.map(c => c.offsetWidth)")
    task.click()
    expect(find("#reply-history")).to_contain_text("진행 중 web-sid")
    expect(find(f'#detail[data-worker-task="{tid}"] #conversation')).to_be_visible()
    expect(task).to_have_attribute("aria-expanded", "true")
    assert find("#headers th").evaluate_all("cells => cells.map(c => c.offsetWidth)") == columns
    assert find("#reply-status").inner_text() == ""
    assert find("#reply-history").bounding_box()["height"] > 200  # the room of the pane, however short the conversation
    expect(find("#reply-send")).to_be_in_viewport(ratio=1)
    expect(find("#reply-body")).to_be_focused()
    assert f"id={tid}" in page.url and "view=tasks" in page.url
    assert browser_api.server.operator not in page.url and browser_api.server.token not in page.url
    assert "PRIVATE_" not in find("#conversation").inner_text()
    find("#task-source").select_option("terminal")
    assert "source=terminal" in page.url
    find("#task-more summary").click()
    find("#session-info").click()
    expect(find("#conversation")).to_be_hidden()
    expect(find(f'#detail[data-worker-task="{tid}"] #facts')).to_be_visible()
    page.go_back()
    expect(find("#conversation")).to_be_visible()
    expect(find("#task-source")).to_have_value("terminal")
    find("#close").click()
    expect(find("#detail")).to_be_hidden()
    expect(task).to_be_focused()
    expect(task).to_have_attribute("aria-expanded", "false")
    page.go_back()
    page.reload()
    expect(find("#reply-history")).to_contain_text("진행 중 web-sid")
    expect(find("#task-source")).to_have_value("terminal")
    expect(find('[data-task-state="working"]')).to_have_attribute("aria-pressed", "true")
    find("#reply-body").fill("이 작업에 이어서")
    with page.expect_response("**/api/messages") as sent:
        find("#reply-send").click()
    assert sent.value.ok
    assert sent.value.request.post_data_json["binding"]["task"] == tid
    assert conn.execute("SELECT to_value FROM message WHERE body='이 작업에 이어서'").fetchall() == [("web-sid",)]
    page.reload()
    expect(find("#reply-body")).to_have_value("")
    assert conn.execute("SELECT count(*) FROM message WHERE body='이 작업에 이어서'").fetchone()[0] == 1


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_task_expands_one_row_and_keeps_the_editor_during_refresh(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    page.set_viewport_size({"width": 1440, "height": 800})  # the pane is beside the list
    find = page.locator
    conn, tid = seeded
    with conn:
        other = tasks.add(conn, "Second task", time.time(), owner="web-sid")
    page.reload()
    first = find(f'#rows [data-id="{tid}"] .row-title')
    second = find(f'#rows [data-id="{other}"] .row-title')
    second.click()
    expect(find(f'#detail[data-worker-task="{other}"] #reply-compose')).to_be_visible()
    expect(first).to_be_visible()
    editor = find("#reply-body")
    editor.fill("입력 중")
    editor.evaluate("el => el.addEventListener('blur', () => el.dataset.blurred = 'true')")
    with conn:
        tasks.add(conn, "New arrival", time.time(), owner="web-sid")
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(find("#rows .row-title")).to_have_count(3)
    expect(editor).to_be_focused()
    assert not editor.get_attribute("data-blurred")
    first.click()
    expect(find("#detail.side-pane")).to_have_count(1)
    expect(find(f'#detail[data-worker-task="{tid}"] #reply-compose')).to_be_visible()
    expect(editor).to_have_value("")
    second.click()
    expect(editor).to_have_value("입력 중")
    second.click()
    expect(find("#detail")).to_be_hidden()
    expect(second).to_be_focused()
    first.click()
    find("#search").fill("Second")
    expect(find("#detail")).to_be_hidden()
    expect(second).to_be_visible()
    page.go_back()
    expect(find(f'#detail[data-worker-task="{tid}"] #reply-compose')).to_be_visible()
    editor.press("Escape")
    expect(find("#detail")).to_be_hidden()


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_goal_past_its_due_date_is_marked(browser_api, seeded, dispatcher_page):
    from stoner import goals
    page, expect = dispatcher_page
    conn, _ = seeded
    now = time.time()
    day = lambda n: time.strftime("%Y-%m-%d", time.localtime(now + n * 86400))  # noqa: E731
    with conn:
        for name, due in (("late", day(-1)), ("today", day(0)), ("ahead", day(3))):
            goals.add(conn, name, "Ship", due, ["Ready"], now - 9 * 86400)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.locator("#show-goals").click()
    late = page.locator('.goal-heading[data-goal="late"] time')
    expect(late).to_have_text(f"Due {day(-1)} · 1 day overdue")
    expect(late).to_have_class("goal-overdue")
    for name in ("today", "ahead"):
        expect(page.locator(f'.goal-heading[data-goal="{name}"] time')).not_to_contain_text("overdue")


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_goal_opens_to_show_what_is_left(browser_api, seeded, dispatcher_page):
    from stoner import goals
    page, expect = dispatcher_page
    conn, _ = seeded
    now = time.time()
    day = lambda n: time.strftime("%Y-%m-%d", time.localtime(now + n * 86400))  # noqa: E731
    with conn:
        goals.add(conn, "late", "Ship the page", day(-2), ["Phone check", "Screenshots", "token=abc_credential_that_must_be_masked"], now - 9 * 86400)
        goals.add(conn, "ahead", "Later", day(9), ["First step"], now - 9 * 86400)
        goals.check(conn, "late", 1, "PR #7", now)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.locator("#show-goals").click()
    late, ahead = (page.locator(f'.goal-heading[data-goal="{name}"]') for name in ("late", "ahead"))
    expect(late.locator(".goal-toggle")).to_have_attribute("aria-expanded", "true")  # overdue: what is left, without a click
    expect(late.locator(".goal-plan p")).to_have_text("Ship the page")
    expect(late.locator("li").first).to_have_text("LeftScreenshots")
    expect(late.locator("li").last).to_have_text("DonePhone checkPR #7")
    expect(late).not_to_contain_text("abc_credential")
    expect(ahead.locator(".goal-plan")).to_have_count(0)
    ahead.locator(".goal-toggle").click()
    expect(ahead.locator(".goal-plan")).to_contain_text("LeftFirst step")
    expect(ahead.locator(".goal-toggle")).to_be_focused()
    late.locator(".goal-toggle").press("Enter")
    expect(late.locator(".goal-plan")).to_have_count(0)
    with conn:
        goals.check(conn, "late", 2, "PR #8", now)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(late).to_contain_text("2/3")  # a refresh keeps the choice and the focus
    expect(late.locator(".goal-plan")).to_have_count(0)
    expect(late.locator(".goal-toggle")).to_be_focused()


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_goal_headings_without_the_operator_key(browser_api, seeded, dispatcher_page):
    """운영자 키 없이 토큰만 있는 화면(읽기 전용 화면과 같은 코드): 목표 줄과 세션은 그대로 보이고 목표의 글과 여는 버튼은 없음."""
    from stoner import goals
    page, expect = dispatcher_page
    server = browser_api.server
    with seeded[0] as conn:
        goals.add(conn, "constructor", "PRIVATE_AIM", "2020-01-01", ["PRIVATE_RESULT"], time.time())
    with closing(page.context.browser.new_context()) as context:
        shared = context.new_page()
        shared.goto(f"{server.origin}/#{server.token}")
        shared.locator('[data-view="sessions"]').click()
        expect(shared.locator('.goal-heading[data-goal="constructor"]')).to_contain_text("#constructor")
        expect(shared.locator("#rows tr[data-id]").first).to_be_visible()
        expect(shared.locator(".goal-toggle")).to_have_count(0)
        assert "PRIVATE_" not in shared.content()


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_long_goal_results_keep_their_evidence_readable_on_a_phone(browser_api, seeded, dispatcher_page):
    from stoner import goals
    page, expect = dispatcher_page
    with seeded[0] as conn:
        goals.add(conn, "late", "Aim", "2020-01-01", ["Check on a real phone that the keyboard does not hide the message box " * 2], time.time())
        goals.check(conn, "late", 1, "https://github.com/example/repository/pull/12345 checked on a phone", time.time())
    page.set_viewport_size({"width": 390, "height": 800})
    page.goto(page.url.split("#")[0] + "?view=sessions")
    note = page.locator(".goal-plan small")
    expect(note).to_be_visible()
    box = note.bounding_box()
    assert box["width"] > 200 and box["height"] < 80


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_empty_lists_say_what_belongs_there_or_clear_the_filter(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    with seeded[0] as conn:
        conn.execute("DELETE FROM memo")
    empty = page.locator("#empty")
    page.goto(page.url.split("#")[0] + "?view=memos")
    expect(empty).to_contain_text("No memos")
    expect(empty.locator("button")).to_have_count(0)
    page.goto(page.url.split("?")[0] + "?view=tasks")
    expect(page.locator("#rows tr[data-id]").first).to_be_visible()
    page.locator("#search").fill("nothing has this name")
    expect(empty).to_contain_text("Nothing matches")
    expect(page.locator("#empty-news")).to_have_text("Nothing matches")  # 화면 읽기 프로그램에 알림
    empty.locator("button").click()
    expect(page.locator("#empty-news")).to_be_empty()
    expect(page.locator("#rows tr[data-id]").first).to_be_visible()
    expect(empty).to_be_hidden()
    expect(page.locator("#search")).to_have_value("")
    expect(page.locator("#search")).to_be_focused()
    with seeded[0] as conn:  # 디스패처만 켜져 있으면 목록에는 없지만 켜진 세션이 없는 것은 아님
        conn.execute("UPDATE agent_session SET ended_at = 1 WHERE session_id NOT IN (SELECT session_id FROM session_role WHERE role = 'dispatcher')")
    page.goto(page.url.split("?")[0] + "?view=sessions")
    expect(empty).to_contain_text("Only the dispatcher is running")
    page.goto(page.url.split("?")[0] + "?view=tasks&qa=all&question=nosuchid")
    expect(page.get_by_text("This question was not found.")).to_be_visible()


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_message_titles_keep_their_width_next_to_details(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    page.set_viewport_size({"width": 1200, "height": 800})
    page.locator('#views [data-view="messages"]').click()
    title = page.locator("#rows tr[data-id] .row-title").first
    route = page.locator("#rows tr[data-id] > td:nth-child(3)").first
    expect(route).to_be_visible()
    wide = route.bounding_box()["width"]
    title.click()
    expect(page.locator("#detail")).to_be_visible()
    assert route.bounding_box()["width"] < wide * .7
    assert page.locator("#rows tr[data-id] > td:nth-child(2)").first.bounding_box()["width"] > 150


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_own_actions_link_opens_the_matching_tasks(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    conn, _ = seeded
    with conn:
        tasks.add(conn, "Share the numbers", time.time(), state="waiting-user")
        tasks.add(conn, "Waits for a release", time.time(), state="waiting-session")
    page.locator('#views [data-view="responses"]').click()
    link = page.locator("#own-actions")
    expect(link).to_have_text("1 to do yourself, with no prompt to answer. View in Tasks ›")
    link.click()
    expect(link).to_be_hidden()
    expect(page.locator("#heading")).to_be_focused()
    rows = page.locator("#rows tr[data-id]")
    expect(rows).to_have_count(1)  # 다른 세션을 기다리는 일은 내 답 필요가 아님
    expect(rows).to_contain_text("Share the numbers")
    expect(rows.locator(".task-status-note")).to_have_text("Needs your action")


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_task_reading_position_survives_updates_and_viewport_changes(browser_api, seeded, dispatcher_page, monkeypatch):
    from stoner import top_history

    page, expect = dispatcher_page
    find = page.locator
    conn, tid = seeded
    now = time.time()
    turns = [{"mine": False, "text": f"Step {i}", "time": now - 25 + i, "source": "terminal", "kind": "message"}
             for i in range(20)]
    monkeypatch.setattr(top_history, "_terminal", lambda agent, sid: turns.copy())
    task = find(f'#rows [data-id="{tid}"] .row-title')
    task.click()
    history = find("#reply-history")
    expect(history.locator("article").last).to_contain_text("Step 19")
    expect(history.locator("article").last).to_be_in_viewport()
    assert history.evaluate("el => el.scrollTop > 0")
    history.evaluate("el => el.scrollTop = 0")
    page.wait_for_function("document.querySelector('#reply-history').scrollTop === 0")
    turns.append({**turns[-1], "time": now, "text": "Latest update"})
    with conn:
        for index in range(24):
            tasks.add(conn, f"Other work {index}", now - 100 - index, owner="web-sid")
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(history).to_contain_text("Latest update")
    expect(find("#reply-latest")).to_be_visible()
    assert history.evaluate("el => el.scrollTop") == 0
    find("#reply-latest").click()
    expect(history.locator("article").last).to_be_in_viewport()
    find("#reply-body").fill("워커 초안")
    page.set_viewport_size({"width": 390, "height": 512})
    expect(find("#reply-send")).to_be_in_viewport(ratio=1)
    expect(find("#reply-body")).to_be_focused()
    page.set_viewport_size({"width": 1120, "height": 800})
    expect(find("#reply-body")).to_have_value("워커 초안")
    # The list scrolls beside the pane. The message box and the keyboard focus stay.
    page.set_viewport_size({"width": 1440, "height": 800})
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    expect(find("#reply-send")).to_be_in_viewport(ratio=1)
    expect(find("#reply-body")).to_be_focused()
    turns.append({**turns[-1], "time": now + 1, "text": "Background update"})
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(history).to_contain_text("Background update")
    expect(find("#reply-send")).to_be_in_viewport(ratio=1)
    assert page.evaluate("scrollY") > 0


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_task_historical_link_also_opens_in_the_list(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    page.set_viewport_size({"width": 1440, "height": 800})  # the pane is beside the list
    conn, tid = seeded
    with conn:
        old = tasks.add(conn, "History only", time.time() - 3 * 86400, state="done")
    page.goto(f"{browser_api.server.origin}/?view=tasks&id={old}")
    expect(page.locator(f'#detail[data-worker-task="{old}"] #facts')).to_be_visible()
    expect(page.locator('[data-task-state="done"]')).to_be_visible()
    expect(page.locator('[data-task-state="done"] span')).to_have_text("1")
    expect(page.locator("#reply-compose")).to_be_hidden()
    expect(page.locator(f'#rows [data-id="{tid}"] .row-title')).to_be_visible()
    page.locator('#rows [data-section="done"]').click()
    expect(page.locator("#detail")).to_be_hidden()
    expect(page.locator("#detail")).to_be_hidden()


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_task_history_scopes_mail_to_the_assignment_and_pin_survives_reload(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    page.set_viewport_size({"width": 1440, "height": 800})  # the pane is beside the list
    find = page.locator
    conn, _ = seeded
    now = time.time() - 90
    with conn:
        for offset, title in enumerate(("Review docs", "Review tasks")):
            assignment = mailbox.send(conn, kind="handoff", sender="desk", to_type="session", to_value="web-sid",
                                      subject=title, body="Assignment for " + title, sender_verified=True, now=now + offset)
            mailbox.mark_delivered(conn, [assignment], "web-sid", "hook-inject", now + offset)
            mailbox.ack(conn, assignment, "web-sid", now + offset, "accepted")
            mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="desk", reply_to=assignment,
                         body="Update for " + title, sender_verified=True, now=now + offset + .1)
        # More than a session page of updates for the second task must not
        # displace the first task's visible excerpt from its expanded history.
        for i in range(32):
            mailbox.send(conn, kind="reply", sender="web-sid", to_type="session", to_value="desk", reply_to=assignment,
                         body=f"Review tasks update {i}", sender_verified=True, now=now + 2 + i)
    assert "Update for Review docs" not in str(_personal(browser_api, "/api/sessions/web-sid/timeline")[1])
    page.reload()
    docs = find("#rows tr[data-id]").filter(has_text="Review docs")
    expect(docs.locator(".task-snippet")).to_contain_text("Update for Review docs", timeout=1500)
    expect(docs).not_to_contain_text("Update for Review tasks")
    docs.locator(".row-title").click()
    history = find("#reply-history")
    expect(history).to_contain_text("Update for Review docs")
    expect(history).not_to_contain_text("Review tasks")
    expect(history).not_to_contain_text("Assignment for")
    find("#task-source").select_option("mail")
    expect(history).to_contain_text("Assignment for Review docs")
    expect(history).not_to_contain_text("Review tasks")
    find("#task-more summary").click()
    find("#desk-pin").click()
    page.reload()
    expect(find("#rows .row-title").first).to_have_text("Review docs")
    expect(find("#desk-pin")).to_have_attribute("aria-pressed", "true")
    expect(history).to_contain_text("Assignment for Review docs")
    find("#reply-body").fill("문서에 관해")
    find("#desk-quick").click()
    expect(find("#desk-quote")).to_contain_text("Review docs")
    find("#desk-input").fill("문서 요약도 알려줘")
    find("#rows .row-title").filter(has_text="Review tasks").click()
    expect(find("#reply-body")).to_have_value("")
    expect(find("#desk-input")).to_have_value("")
    expect(find("#desk-quote")).to_be_hidden()
    page.go_back()
    expect(find("#desk-input")).to_have_value("문서 요약도 알려줘")
    expect(find("#reply-body")).to_have_value("문서에 관해")
    expect(find("#desk-quote")).to_contain_text("Review docs")
    page.go_forward()
    page.reload()
    expect(find("#detail-title")).to_have_text("Review tasks")
    expect(find("#desk-connection")).to_have_attribute("data-online", "true")
    page.go_back()
    expect(find("#desk-quote")).to_contain_text("Review docs")
    expect(find("#desk-input")).to_have_value("문서 요약도 알려줘")
    # An address without the original history entry must not select a recipient or draft.
    address = page.url
    page.goto(browser_api.server.origin)
    page.goto(address)
    expect(find("#detail-title")).to_have_text("Review docs")
    expect(find("#desk-connection")).to_have_attribute("data-online", "true")
    expect(find("#desk-quote")).to_be_hidden()
    expect(find("#desk-input")).to_have_value("")
    expect(find("#reply-body")).to_be_visible()
    expect(find("#desk-feed")).to_be_hidden()
    find("#desk-quick").click()
    expect(find("#desk-input")).to_have_value("문서 요약도 알려줘")


@pytest.mark.parametrize("browser_api", [True], indirect=True)
@pytest.mark.parametrize("dispatcher_page", [{"has_touch": True}], indirect=True)
def test_task_mobile_keeps_one_recipient_and_restores_the_list(browser_api, seeded, dispatcher_page, _no_detached_deliver):
    page, expect = dispatcher_page
    find = page.locator
    conn, tid = seeded
    page.set_viewport_size({"width": 360, "height": 700})
    task = find(f'#rows [data-id="{tid}"] .row-title')
    expect(task).to_be_visible()
    assert task.locator("..").bounding_box()["width"] >= 250
    assert find("#views").evaluate("el => el.scrollWidth <= el.clientWidth")
    find("#more-views summary").click()
    find('#views [data-view="sessions"]').click()
    expect(find('body')).to_have_attribute("data-page", "sessions")
    expect(find('#rows [data-id="desk"]')).to_have_count(0)
    page.go_back()
    task.tap()
    expect(find(f'#detail[data-worker-task="{tid}"] #reply-compose')).to_be_visible()
    assert find("#detail").bounding_box() == {"x": 0, "y": 0, "width": 360, "height": 700}
    assert find("#list").evaluate("el => el.scrollWidth <= el.clientWidth")
    expect(find("#desk-input")).to_be_hidden()
    expect(find("#reply-body")).not_to_be_focused()
    find("#task-more summary").tap()
    find("#task-source").select_option("terminal")
    expect(find("#task-source")).to_be_hidden()
    find("#task-more summary").tap()
    find("#task-source").select_option("all")
    find("#reply-body").tap()
    expect(find("#reply-body")).to_be_focused()
    find("#reply-body").fill("워커 초안")
    find("#desk-quick").tap()
    expect(find("#reply-body")).to_be_hidden()
    expect(find("#desk-input")).to_be_enabled()
    expect(find("#desk-input")).to_be_focused()
    expect(find("#desk-quote")).to_contain_text(f"#{tid}")
    find("#desk-input").fill("이 할 일 진행 상황은?")
    assert "desk=1" in page.url
    page.go_back()
    expect(find("#reply-body")).to_have_value("워커 초안")
    expect(find("#desk-input")).to_be_hidden()
    page.go_forward()
    expect(find("#desk-input")).to_have_value("이 할 일 진행 상황은?")
    with page.expect_response("**/api/dispatcher") as sent:
        find("#desk-input").press("Enter")
    assert sent.value.ok
    context = sent.value.request.post_data_json
    assert context["focus"]["owner"] == "web-sid" and context["focus"]["task"] == tid
    expect(find("#desk-input")).to_have_value("")
    find("#task-direct").click()
    expect(find("#reply-body")).to_have_value("워커 초안")
    find("#close").click()
    expect(find("#list")).to_be_visible()
    assert "id=" not in page.url and "desk=" not in page.url
    assert conn.execute("SELECT to_value FROM message WHERE sender='user'").fetchall() == [("desk",)]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_task_mobile_keeps_both_permission_actions_in_view(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    find = page.locator
    conn, tid = seeded
    with conn:
        conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,danger,state,created_at) "
                     "VALUES ('mobile', 'web-sid', 'permission', 'Bash', 'Review this command', '위험한 변경', 'sent', ?)",
                     (time.time() - 5,))
    page.set_viewport_size({"width": 320, "height": 569})
    page.reload()
    find(f'#rows [data-id="{tid}"] .row-title').click()
    allow = find(".task-ask-allow")
    deny = find(".task-ask-actions button").last
    expect(allow).to_be_disabled()
    expect(deny).to_be_enabled()
    expect(allow).to_be_in_viewport(ratio=1)
    expect(deny).to_be_in_viewport(ratio=1)
    expect(find("#reply-requests .approval-head button").first).to_be_in_viewport(ratio=1)
    expect(find("#reply-send")).to_be_in_viewport(ratio=1)
    confirmation = find(".task-ask-actions input:not(.deny-why)")
    confirmation.focus()
    page.set_viewport_size({"width": 320, "height": 245})
    expect(confirmation).to_be_in_viewport(ratio=1)
    expect(allow).to_be_in_viewport(ratio=1)
    expect(deny).to_be_in_viewport(ratio=1)
    expect(allow).to_be_disabled()
    confirmation.fill("허용")
    expect(allow).to_be_enabled()
    expect(deny).to_be_in_viewport(ratio=1)
    assert conn.execute("SELECT answered_at FROM remote_ask WHERE token='mobile'").fetchone()[0] is None


@pytest.mark.parametrize("browser_api", [True], indirect=True)
@pytest.mark.parametrize("dispatcher_page", [{"has_touch": True, "is_mobile": True}], indirect=True)
def test_phone_shows_a_dangerous_request_to_its_buttons(browser_api, seeded, dispatcher_page):
    """The words before the request pushed the buttons below the edge of a box that scrolls by itself."""
    page, expect = dispatcher_page
    page.set_viewport_size({"width": 390, "height": 844})
    conn, tid = seeded
    with conn:
        conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,danger,state,created_at,cwd) "
                     "VALUES ('phone', 'web-sid', 'permission', 'Bash', 'rm -rf build dist " + "&& python -m build --outdir dist " * 6 + "', "
                     "'rm -rf', 'sent', ?, '/tmp/shop-api')", (time.time() - 5,))
    page.reload()
    page.locator(f'#rows [data-id="{tid}"] .row-title').tap()
    requests = page.locator("#reply-requests")
    expect(requests.locator(".task-ask-allow")).to_be_visible()
    assert requests.evaluate("el => el.scrollHeight <= el.clientHeight + 1")


@pytest.mark.parametrize("browser_api", [True], indirect=True)
@pytest.mark.parametrize("dispatcher_page", [{"has_touch": True, "is_mobile": True}], indirect=True)
def test_a_resize_before_the_page_is_ready_is_not_an_error(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page  # the fixture fails on any page error
    page.set_viewport_size({"width": 390, "height": 844})

    def late(route):
        time.sleep(.4)
        route.continue_()
    page.route("**/dashboard.js*", late)
    page.add_init_script("setInterval(() => visualViewport.dispatchEvent(new Event('resize')), 20)")
    page.reload()
    expect(page.locator("#rows .row-title").first).to_be_visible()


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_a_memo_can_be_edited_after_a_message(browser_api, seeded, dispatcher_page):
    """The button went into the closed details of the message and stayed there."""
    page, expect = dispatcher_page
    conn, _ = seeded
    with conn:
        memo.add(conn, "Note\nText of the note", time.time(), notify=False)
        mailbox.send(conn, kind="event", sender="web-sid", to_type="session", to_value="desk", subject="Subject", body="B", now=time.time())
    page.evaluate("openView('messages')")
    page.locator("#rows .row-title").first.click()
    expect(page.locator("#more-facts")).to_be_visible()
    page.evaluate("openView('memos')")
    page.locator("#rows .row-title").first.click()
    expect(page.locator("#message-text")).to_contain_text("Text of the note")
    expect(page.locator("#edit-item")).to_be_visible()


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_task_history_filters_restore_without_pushing_each_keystroke(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    page.set_viewport_size({"width": 1440, "height": 900})  # the list filter must remain beside the open conversation
    find = page.locator
    conn, tid = seeded
    with conn:
        other = tasks.add(conn, "Another assignment", time.time(), owner="web-sid")
        tags.add_task(conn, tid, ["first"], time.time(), "test")
        tags.add_task(conn, other, ["second"], time.time(), "test")
    page.reload()
    find(f'#rows [data-id="{tid}"] .row-title').click()
    find("#filter").select_option("#second")
    expect(find("#detail")).to_be_hidden()
    expect(find("#rows .row-title")).to_have_text("Another assignment")
    assert "filter=%23second" in page.url
    page.reload()
    expect(find("#filter")).to_have_value("#second")
    expect(find("#rows .row-title")).to_have_text("Another assignment")
    page.go_back()
    expect(find("#detail-title")).to_have_text("Visible task")
    expect(find("#filter")).to_have_value("")
    find("#close").click()
    find("#search").press_sequentially("Another")
    expect(find("#rows .row-title")).to_have_text("Another assignment")
    assert "Another" not in page.url
    page.go_back()
    expect(find("#search")).to_have_value("")
    expect(find("#rows .row-title")).to_have_count(2)
    page.go_forward()
    expect(find("#search")).to_have_value("Another")
    page.reload()
    expect(find("#search")).to_have_value("Another")
    expect(find("#rows .row-title")).to_have_text("Another assignment")


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_task_history_restores_private_searches_only_in_the_paired_tab(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    find = page.locator
    conn, _ = seeded
    with conn:
        _desk_question(conn, "Private query", time.time() - 1)
        _desk_question(conn, "Unrelated", time.time())
    find("#search").fill("Visible")
    find("#desk-toggle").click()
    find("#desk-history").click()
    find("#qa-search").fill("Private")
    expect(find(".qa-question")).to_have_text(["Private query"])
    assert "Visible" not in page.url and "Private" not in page.url
    assert "Visible" not in page.evaluate("JSON.stringify(history.state)")
    assert "Private" not in page.evaluate("JSON.stringify(history.state)")
    page.reload()
    expect(find("#qa-search")).to_have_value("Private")
    expect(find(".qa-question")).to_have_text(["Private query"])
    expect(find("#search")).to_have_value("Visible")
    page.go_back()
    expect(find("#qa-search")).to_have_value("")
    expect(find(".qa-question")).to_have_count(2)
    page.go_forward()
    expect(find("#qa-search")).to_have_value("Private")
    # A copied address, even with access to this browser's storage, carries no search terms.
    address = page.url
    page.goto(browser_api.server.origin)
    page.goto(address)
    expect(find("#desk-archive")).to_be_visible()
    expect(find("#qa-search")).to_have_value("")
    expect(find("#search")).to_have_value("")
    expect(find(".qa-question")).to_have_count(2)


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_task_history_keeps_a_distant_task_in_view(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    find = page.locator
    conn, tid = seeded
    now = time.time()
    with conn:
        for index in range(30):
            tasks.add(conn, f"Another task {index}", now + index, owner="web-sid")
    page.reload()
    task = find(f'#rows [data-id="{tid}"] .row-title')
    find("#desk-toggle").click()
    task.scroll_into_view_if_needed()
    task.click()
    expect(task).to_be_in_viewport()
    find("#close").click()
    expect(task).to_be_in_viewport()
    assert task.bounding_box()["y"] < find("#desk").bounding_box()["y"]
    page.go_back()
    expect(find("#detail-title")).to_have_text("Visible task")
    expect(task).to_be_in_viewport()


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_task_history_archive_back_deep_link_and_shared_browser(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    find = page.locator
    conn, tid = seeded
    now = time.time() - 10
    with conn:
        mid = _desk_question(conn, "Question from Top", now)
        answer = _desk_answer(conn, mid, "Answer from dispatcher", now + 1)
    server = browser_api.server
    page.goto(f"{server.origin}/?view=dispatcher")
    expect(find("body")).to_have_attribute("data-page", "tasks")
    expect(find("#desk-recent")).to_be_visible()
    find("#desk-feed button").last.click()
    expect(find(".qa-hit p")).to_have_text("Answer from dispatcher")
    assert f"question={answer}" in page.url
    page.reload()
    expect(find(".qa-hit p")).to_have_text("Answer from dispatcher")
    find("#qa-back").click()
    find('#qa-filters button[data-filter="answered"]').click()
    expect(find(".qa-question")).to_have_text("Question from Top")
    assert "qa=answered" in page.url
    page.go_back()
    expect(find('#qa-filters button[data-filter="all"]')).to_have_attribute("aria-pressed", "true")
    page.go_back()
    expect(find(".qa-hit p")).to_have_text("Answer from dispatcher")
    find("#qa-close").click()
    expect(find("#desk-archive")).to_be_hidden()
    page.wait_for_url(lambda url: "qa=" not in url)
    page.go_back()
    expect(find(".qa-hit p")).to_have_text("Answer from dispatcher")
    # Pasting a URL into a browser without the operator key never enables private views.
    shared = page.context.browser.new_page()
    try:
        private = []
        shared.on("request", lambda r: private.append(r.url) if "/api/dispatcher" in r.url or "/timeline" in r.url else None)
        shared.goto(f"{server.origin}/?view=tasks&id={tid}&desk=1&qa=all&question={answer}#{server.token}")
        expect(shared.locator("#detail")).to_be_visible()
        expect(shared.locator("#desk")).to_be_hidden()
        expect(shared.locator("#desk-archive")).to_be_hidden()
        expect(shared.locator("#reply-filters")).to_be_hidden()
        assert not private
    finally:
        shared.close()


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_task_history_keeps_only_an_unsent_quote_on_reload(browser_api, seeded, dispatcher_page, _no_detached_deliver):
    page, expect = dispatcher_page
    find = page.locator
    conn, _ = seeded
    now = time.time() - 10
    with conn:
        question = _desk_question(conn, "Original inquiry", now)
        _desk_answer(conn, question, "Original response", now + 1)
    page.reload()
    find("#desk-toggle").click()
    find("#desk-feed button").last.click()
    find(".qa-follow").click()
    find("#desk-input").fill("Next step?")
    stored = page.evaluate("JSON.stringify([history.state, sessionStorage])")
    assert "Original inquiry" not in stored and "Original response" not in stored
    page.reload()
    expect(find("#desk-quote")).to_contain_text("Original inquiry")
    expect(find("#desk-input")).to_have_value("Next step?")
    with page.expect_response("**/api/dispatcher") as sent:
        find("#desk-send").click()
    assert sent.value.ok and sent.value.request.post_data_json["quote"] == question
    expect(find("#desk-quote")).to_be_hidden()
    page.reload()
    expect(find("#desk-connection")).to_have_attribute("data-online", "true")
    expect(find("#desk-quote")).to_be_hidden()
    expect(find("#desk-input")).to_have_value("")
    assert conn.execute("SELECT count(*) FROM message WHERE body='Next step?'").fetchone()[0] == 1


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_dispatcher_visible_replies_and_tab_drafts(browser_api, seeded, dispatcher_page, _no_detached_deliver):
    page, expect = dispatcher_page
    find = page.locator
    conn, _ = seeded
    draft = {"target": _personal(browser_api)[1]["target"], "topic": None, "focus": None, "body": "어디까지 됐어?"}
    status, question = _personal(browser_api, data=draft)
    assert status == 200
    mid = question["id"]
    now = time.time()
    with conn:
        mailbox.mark_delivered(conn, [mid], "desk", "hook-inject", now)
        ids = [mailbox.send(conn, kind="reply", sender="desk", to_type="top", to_value=mid, reply_to=mid,
                            sender_verified=True, body=f"답변 {n}\n" + "긴 본문\n" * 24, now=now + n) for n in range(12)]
    page.reload()
    badge = find("#desk-inbox .desk-unread")
    expect(badge).to_have_text("12")
    find("#desk-toggle").click()
    expect(find("#desk-feed button")).to_have_count(3)
    expect(badge).to_have_text("12")
    find("#desk-first").click()
    expect(find(f'[data-reply="{ids[0]}"] p')).to_be_in_viewport()
    expect(badge).to_have_text("11")
    find("#qa-close").click()
    find("#desk-inbox").click()
    find(f'[data-answer="{ids[4]}"]').click()
    answer = find(f'[data-reply="{ids[4]}"]')
    expect(answer).to_be_in_viewport()
    answer.locator(".qa-later").click()
    find("#qa-close").click()
    find("#desk-input").fill("나중에 보낼 초안")
    page.reload()
    expect(find("#desk-later-count")).to_have_text("1")
    expect(find("#desk-input")).to_have_value("나중에 보낼 초안")
    expect(find("#desk-send")).to_be_enabled()
    _dispatcher(conn, "successor")
    page.reload()
    expect(find("#desk-move")).to_be_visible()
    expect(find("#desk-input")).to_have_value("나중에 보낼 초안")
    expect(find("#desk-send")).to_be_disabled()
    assert conn.execute("SELECT count(*) FROM message WHERE sender='user'").fetchone()[0] == 1


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_dispatcher_post_completes_in_another_view(browser_api, seeded, dispatcher_page, _no_detached_deliver):
    page, expect = dispatcher_page
    held = []
    page.route("**/api/dispatcher", lambda route: held.append(route))
    field = page.locator("#desk-input")
    field.fill("이 글은 한 번만 전송")
    with page.expect_request("**/api/dispatcher"):
        page.locator("#desk-send").click()
    page.locator('#views [data-view="messages"]').click()
    route, = held
    route.fulfill(response=route.fetch())
    expect(field).to_have_value("")
    page.locator('#views [data-view="tasks"]').click()
    expect(field).to_have_value("")
    expect(page.locator("#desk-send")).to_be_disabled()
    assert seeded[0].execute("SELECT count(*) FROM message WHERE sender='user'").fetchone()[0] == 1


def test_browser_can_queue_dashboard_assets_for_two_tabs():
    """Two tabs can each open a pool of connections before the serial HTTP handler finishes the previous request."""
    from contextlib import ExitStack

    paths = ["/", "/dashboard.css", "/dispatcher.css", "/dispatcher.js", "/dispatch-inbox.js",
             "/dispatch-history.js", "/conversation.js", "/clean.js", "/side-pane.js", "/side-pane.css", "/board-answer.js", "/board-move.js", "/board-words.js", "/board-find.js",
             "/board-glide.js", "/board-log.js", "/board-about.js", "/board.js", "/board-keys.js", "/board.css"]
    with top_web.Server("/test", 2, writable=True) as server, ExitStack() as pending:
        clients = []
        for path in paths * 2:
            client = pending.enter_context(closing(http.client.HTTPConnection(server.host, timeout=2)))
            client.request("GET", path)
            clients.append(client)
        server.timeout = 1
        for client in clients:
            server.handle_request()
            response = client.getresponse()
            assert response.status == 200 and response.read()


def _desk_history(api, **filters):
    # A read-only POST keeps search terms out of URLs. It never uses the write replay cache.
    return _personal(api, "/api/dispatcher/history", filters)


def _desk_question(conn, body, now, focus=None, topic=None):
    from stoner import top_dispatch

    mid, _ = top_dispatch.send(conn, {"target": top_dispatch.target(conn), "body": body, "focus": focus, "topic": topic},
                               now, (body, "test"))
    mailbox.mark_delivered(conn, [mid], "desk", "hook-inject", now)
    return mid


def _desk_answer(conn, mid, body, now, verified=True):
    return mailbox.send(conn, kind="reply", sender="desk", to_type="top", to_value=mid, reply_to=mid,
                        body=body, now=now, sender_verified=verified)


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_dispatcher_searches_unread_replies_beyond_first_page(browser_api, seeded, dispatcher_page):
    page, expect = dispatcher_page
    find = page.locator
    conn, _ = seeded
    start = time.time() - 200
    with conn:
        for n in range(6):
            stamp = start + 20 * n
            mid = _desk_question(conn, f"질문 {n}", stamp)
            for i in range(18):
                _desk_answer(conn, mid, f"회신 {n}-{i:02}", stamp + i + 1)
    page.reload()
    find("#desk-toggle").click()
    find("#desk-inbox").click()
    rows = find(".qa-preview")
    expect(rows).to_have_count(100)
    find("#qa-next").click()
    expect(rows).to_have_count(108)
    expect(find("#qa-next")).to_be_hidden()
    find("#qa-close").click()
    find("#desk-inbox").click()
    expect(rows).to_have_count(100)
    find("#qa-search").fill("회신 0-00")
    expect(rows).to_have_count(1)
    expect(find("#desk-inbox .desk-unread")).to_have_text("108")
    find(".qa-reveal").click()
    expect(find(".qa-answer.qa-hit p")).to_have_text("회신 0-00")
    page.go_back()
    expect(find("#qa-search")).to_have_value("회신 0-00")
    expect(rows).to_have_count(1)


@pytest.mark.parametrize("browser_api", [True], indirect=True)
@pytest.mark.parametrize("handed", [True, False])
def test_what_came_of_a_word_to_the_dispatcher_is_named(browser_api, seeded, dispatcher_page, _no_detached_deliver, handed):
    """The dispatcher said that it had passed the work on, and nothing told which task that was, or that there was none."""
    conn, _ = seeded
    page, expect = dispatcher_page
    page.locator("#desk-input").fill("Lock the login after five failures")
    with page.expect_response("**/api/dispatcher") as sent:
        page.locator("#desk-send").click()
    question, now = sent.value.json()["id"], time.time()
    with conn:
        mailbox.mark_delivered(conn, [question], "desk", "hook-inject", now)
        if handed:
            mailbox.send(conn, kind="handoff", sender="desk", to_type="session", to_value="web-sid", subject="Lock", body="Do it",
                         refs=["#" + question], sender_verified=True, now=now)
        _desk_answer(conn, question, "Passed on", now + 1)
    if handed:
        task = next(t for t in _personal(browser_api)[1]["topics"] if t["id"] == "d:" + question)["workers"][0]["task"]
    expect(page.locator("#desk-notice")).to_have_text(f"Answered · Task #{task}" if handed else "Answered · no task came of it", timeout=15000)


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_dispatcher_history_groups_interleaved_workers_and_binds_followup(browser_api, seeded):
    conn, _ = seeded
    _dispatcher(conn)
    now = time.time() - 60
    with conn:
        _claude_session(conn, "second", now)
        root = _desk_question(conn, "Check both", now)
        for sid in ("web-sid", "second"):
            mailbox.send(conn, kind="handoff", sender="desk", to_type="session", to_value=sid, subject=sid,
                         body="PRIVATE WORKER TEXT", refs=["#" + root], sender_verified=True, now=now + 1)
    snapshot = _personal(browser_api)[1]
    topic = "d:" + root
    focus = {w["owner"]: w["focus"] for t in snapshot["topics"] if t["id"] == topic for w in t["workers"]}
    a, b = focus["web-sid"], focus["second"]
    with conn:
        qa = _desk_question(conn, "When is A due?", now + 2, a, topic)
        qb = _desk_question(conn, "How about B?", now + 3, b, topic)
        _desk_answer(conn, qb, "B is testing", now + 4)
        ra = _desk_answer(conn, qa, "A on Monday", now + 5)
        qc = _desk_question(conn, "Check C", now + 6, a, topic)
    status, view = _desk_history(browser_api)
    assert status == 200 and "PRIVATE" not in str(view)
    rows = {r["id"]: r for r in view["rows"]}
    assert {r["id"] for r in _desk_history(browser_api, topic=topic)[1]["rows"]} == {root, qa, qb, qc}
    assert _desk_history(browser_api, topic="d:other")[1]["rows"] == []
    assert _desk_history(browser_api, topic="bad value")[0] == 400
    assert rows[qa]["answers"][0]["id"] == ra and rows[qb]["answers"][0]["text"] == "B is testing"
    assert rows[qa]["focus"] == a and rows[qc]["stage"] == "delivered"
    assert [r["id"] for r in _desk_history(browser_api, task=a["task"], status="waiting")[1]["rows"]] == [qc]
    assert [r["id"] for r in _desk_history(browser_api, owner="second")[1]["rows"]] == [qb]
    with conn:
        conn.execute("UPDATE agent_session SET title='Planner' WHERE session_id='second'")
        conn.execute("UPDATE task SET title='Newest layout' WHERE id=?", (a["task"],))
    assert _desk_history(browser_api, query="planner")[1]["rows"][0]["workerName"] == "Planner"
    assert [r["id"] for r in _desk_history(browser_api, query="Newest")[1]["rows"]] == [qc, qa]
    assert _desk_history(browser_api, id=qc)[1]["rows"][0]["taskTitle"] == "Newest layout"
    assert [r["id"] for r in _desk_history(browser_api, query="MONDAY")[1]["rows"]] == [qa]
    assert _desk_history(browser_api, id=ra)[1]["rows"][0]["id"] == qa
    assert _desk_history(browser_api, query="PRIVATE")[1]["rows"] == []
    msg = next(m for m in _personal(browser_api)[1]["messages"] if m["id"] == ra)
    assert msg["parent"] == qa and msg["focus"] == a
    request = {"target": snapshot["target"], "topic": topic, "focus": a, "quote": qa, "body": "How early?"}
    for override in [{"focus": b}, {"focus": None}, {"quote": qb}, {"quote": "msg"}, {"quote": ra}]:
        assert _personal(browser_api, data={**request, **override})[0] == 409
    status, receipt = _personal(browser_api, data=request)
    assert status == 200
    sent = conn.execute("SELECT to_value,reply_to,subject FROM message WHERE id=?", (receipt["id"],)).fetchone()
    assert sent[:2] == ("desk", qa) and qa in sent[2] and f"#{a['task']}" in sent[2]
    assert _desk_history(browser_api, id=receipt["id"])[1]["rows"][0]["quote"] == qa
    from stoner import ingress
    with conn:
        ingress.assign(conn, "desk", time.time() + 1)
    renewed = _personal(browser_api)[1]["target"]
    assert renewed["to"] == request["target"]["to"] and renewed != request["target"]
    assert _personal(browser_api, data={**request, "target": renewed}, request="71111111-0000-0000-0000-000000000000")[0] == 409
    assert conn.execute("SELECT count(*) FROM outbound").fetchone()[0] == 0


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_dispatcher_history_finds_old_receipts_and_early_answers_without_public_access(browser_api, seeded):
    conn, _ = seeded
    _dispatcher(conn)
    stamp = time.time() - 4000
    with conn:
        old = _desk_question(conn, "the first question", stamp)
        first = _desk_answer(conn, old, "original-item token=abc_credential_that_must_be_masked", stamp + 1)
        for n in range(24):
            _desk_answer(conn, old, "next" + str(n), stamp + n + 2)
        for n in range(125):
            _desk_question(conn, f"newer {n}", stamp + n + 30)
        backfilled = _desk_question(conn, "imported last, asked first", stamp - 10)
    live = _personal(browser_api)[1]
    assert not any(m["id"] == old for m in live["messages"])
    assert live["awaitingCount"] == 126
    assert browser_api("/api/dispatcher/history", method="POST", same_origin=True, operator=False, payload={})[0] == 403
    assert browser_api("/api/dispatcher/history", method="POST", token=False, same_origin=True, payload={})[0] == 401
    status, found = _desk_history(browser_api, query="original-item")
    assert status == 200 and len(found["rows"]) == 1
    row = found["rows"][0]
    assert row["id"] == old and row["hit"]["id"] == first and "abc_credential" not in str(found)
    assert _desk_history(browser_api, query="abc_credential")[1]["rows"] == []
    status, previews = _desk_history(browser_api, replyIds=[first, old, "msg", first])
    assert status == 200 and [m["id"] for m in previews["rows"]] == [first]
    assert previews["rows"][0]["question"] == "the first question"
    assert previews["rows"][0]["text"] == row["hit"]["text"] and "abc_credential" not in str(previews)
    assert browser_api("/api/dispatcher/history", method="POST", same_origin=True, operator=False, payload={"replyIds": [first]})[0] == 403
    assert not browser_api.server.saved_writes
    assert row["moreAnswers"] and row["answers"][-1]["text"] == "next23"
    older = _desk_history(browser_api, id=old, beforeAnswer=row["answers"][0]["id"])[1]["rows"][0]
    assert older["answers"][0]["id"] == first and not older["moreAnswers"]
    before, ids = None, []
    while True:
        page = _desk_history(browser_api, **({"before": before} if before else {}))[1]
        ids += [r["id"] for r in page["rows"]]
        before = page["next"]
        if not before or len(ids) > 130:
            break
    assert len(set(ids)) == len(ids) == 127 and ids[-2:] == [old, backfilled]
    with conn:
        late = _desk_answer(conn, old, "only now", time.time())
    assert any(m["id"] == late for m in _personal(browser_api)[1]["messages"])
    assert _desk_history(browser_api, id=first)[1]["rows"][0]["hit"]["id"] == first
    path = "/api/dispatcher/memo"
    data = {"question": old, "answer": first, "title": "First", "body": "Summary"}
    assert _personal(browser_api, path, data)[0] == 200
    assert _desk_history(browser_api, status="saved")[1]["rows"][0]["hit"]["id"] == first
    assert _desk_history(browser_api, status="saved", query="next23")[1]["rows"] == []
    for invalid in ({"bogus": True}, {"query": "x" * 201}, {"task": True}, {"beforeAnswer": first},
                    {"before": -1}, {"status": "invalid"}, {"replyIds": []}, {"replyIds": [first] * 26},
                    {"replyIds": first}, {"replyIds": [None]}, {"replyIds": ["?"]}, {"replyIds": [first], "query": "a"}):
        assert _desk_history(browser_api, **invalid)[0] == 400


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_dispatcher_history_memo_is_explicit_normal_note_and_never_a_permission(browser_api, seeded):
    conn, _ = seeded
    _dispatcher(conn)
    now = time.time() - 30
    with conn:
        q = _desk_question(conn, "review this", now)
        other = _desk_question(conn, "other", now + 1)
        a = _desk_answer(conn, q, "review done", now + 2)
        fake = _desk_answer(conn, q, "unverified", now + 3, verified=False)
    path = "/api/dispatcher/memo"
    data = {"question": q, "answer": a, "title": "Decision", "body": "Only share this excerpt."}
    before = conn.execute("SELECT count(*) FROM memo").fetchone()
    assert _desk_history(browser_api, status="saved")[1]["rows"] == []
    assert browser_api(path, method="POST", same_origin=True, operator=False, payload=data)[0] == 403
    for change in ({"question": other}, {"answer": fake}, {"answer": "msg"}):
        assert _personal(browser_api, path, {**data, **change})[0] == 409
    assert _personal(browser_api, path, {**data, "kind": "approved"})[0] == 400
    assert conn.execute("SELECT count(*) FROM memo").fetchone() == before
    status, saved = _personal(browser_api, path, data)
    assert status == 200
    mid = int(saved["id"])
    assert _personal(browser_api, path, data, request="55555555-0000-0000-0000-000000000000")[1] == saved
    assert _personal(browser_api, path, {**data, "title": "conflicting"}, request="66666666-0000-0000-0000-000000000000")[0] == 409
    note = memo.get(conn, mid)
    assert note.kind == "note" and note.for_user and mid not in memo.human_ids(conn, [mid])
    assert note.body == "Decision\n\nOnly share this excerpt."
    assert _desk_history(browser_api, status="saved")[1]["rows"][0]["answers"][0]["memo"] == str(mid)
    for key, item in (("messages", a), ("memos", str(mid))):
        raw = browser_api("/api/" + key)[2]
        row = next(r for r in json.loads(raw)["rows"] if r["id"] == item)
        assert row["dispatchQuestion"] == q
        # 글은 운영자 키가 있는 메시지 목록에만. 메모 목록에는 가리키는 번호만
        public = browser_api("/api/" + key, operator=False)[2]
        assert not any(text in public for text in (b"review this", b"review done"))
        assert (b"review this" in raw) == (key == "messages")
    with conn:
        for n in range(52):
            memo.add(conn, f"newer {n}", now=time.time() + n)
    url = f"/api/linked/memos/{mid}"
    assert browser_api(url, operator=False)[0] == 403
    assert _personal(browser_api, f"/api/linked/memos/{mid + 1}")[0] == 404
    linked = _personal(browser_api, url)[1]
    assert linked["edit"]["title"] == "Decision" and linked["dispatchAnswer"] == a
    assert not conn.execute("SELECT 1 FROM outbound").fetchone()


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_only_verified_replies_clear_dispatcher_waiting(browser_api, seeded):
    conn, _ = seeded
    _dispatcher(conn)
    now = time.time() - 90
    with conn:
        q = _desk_question(conn, "Any news?", now)
        _desk_answer(conn, q, "unverified", now + 1, verified=False)
    assert _desk_history(browser_api, status="answered")[1]["rows"] == []
    row = _desk_history(browser_api, status="waiting")[1]["rows"][0]
    assert row["stage"] == "delivered" and row["answers"][0]["unverified"]
    assert _personal(browser_api)[1]["messages"][0]["stage"] == "delivered"
    assert _personal(browser_api)[1]["awaitingCount"] == 1
    with conn:
        _desk_answer(conn, q, "confirmed", now + 2)
        for n in range(20):
            _desk_answer(conn, q, str(n), now + 3 + n, verified=False)
    assert _desk_history(browser_api, status="waiting")[1]["rows"] == []
    assert _desk_history(browser_api, status="answered")[1]["rows"][0]["stage"] == "answered"
    assert _personal(browser_api)[1]["awaitingCount"] == 0


def test_readonly_dispatcher_history_and_memo_denied(browser_api, seeded):
    assert browser_api("/api/linked/memos/1")[0] == 405
    for path in ("/api/dispatcher/history", "/api/dispatcher/memo"):
        assert browser_api(path, method="POST", same_origin=True, payload={})[0] == 405


def _wrapped_prompt():
    return ("Would you like to run the following command?\n\n  Reason: Use a local test server to\n"
            "  check the reply view\n\n  $ env HOME=/tmp/web STONER_HOME=/tmp/isolated\n"
            "  python -m pytest tests/test_top.py\n\n› 1. Yes, proceed (y)\n"
            "  2. Yes, and don't ask again for commands that start with " + chr(96) + "env HOME=/tmp/web\n"
            "     STONER_HOME=/tmp/isolated python -m\n     pytest tests/test_top.py" + chr(96) + " (p)\n"
            "  3. No, and tell Codex what to do differently (esc)\n\n  Press enter to confirm or esc to cancel")


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_web_codex_prompt_keeps_full_wrapped_prefix_only_for_current_permission(browser_api, seeded, monkeypatch):
    from stoner import adapters, tabscreen

    conn, _ = seeded
    stamp = time.time()
    with conn:
        conn.execute("UPDATE agent_session SET agent='codex' WHERE session_id='web-sid'")
        conn.execute("INSERT INTO session_wait(session_id,since,reason) VALUES('web-sid',?,'permission')", (stamp,))
    term = adapters.Term("cmux", "sandbox")
    screen = [_wrapped_prompt()]
    monkeypatch.setattr(tabscreen, "_capture", lambda *_: (term, screen[0]))
    monkeypatch.setattr(tabscreen, "_deliver", lambda *_: pytest.fail("reading cannot type"))
    def get():
        return json.loads(browser_api("/api/sessions/web-sid/screen")[2])
    result = get()
    assert result["waitSince"] == stamp
    detail = result["approval"]
    assert "local test server" in detail["reason"] and "reply view" in detail["reason"]
    assert detail["command"].endswith("tests/test_top.py") and detail["prefix"].endswith("tests/test_top.py")
    assert "STONER_HOME=/tmp/isolated" in detail["prefix"]
    assert detail["deny"] == "3" and "approval" not in json.loads(browser_api("/api/tasks")[2])["rows"][0]["ask"]
    screen[0] = _wrapped_prompt().replace("again for commands", "again for\n     commands")
    assert get()["approval"]["prefix"] == detail["prefix"]
    screen[0] = _wrapped_prompt().replace("› 1.", "  1.").replace("  2.", "› 2.")
    assert get()["approval"]["deny"] == "3"  # numbers, never an Enter on the current selection
    screen[0] = _wrapped_prompt().split("  2.")[0] + "  2. No, continue without running it (esc)\n\n  Press enter to confirm or esc to cancel"
    assert get()["approval"]["deny"] == "2" and "prefix" not in get()["approval"]
    for invalid in ("", "irrelevant\n1. Yes, proceed (y)", _wrapped_prompt().replace(" (p)", ""),
                    _wrapped_prompt().replace("HOME=/tmp/web\n     STONER", "HOME=/tmp/web\n  4. a\n     STONER"),
                    _wrapped_prompt().replace("$ env", "$ token=abc_credential_that_must_be_masked env"),
                    _wrapped_prompt().replace("$ env", "$ harmless\n  2. spoof\n  env"),
                    _wrapped_prompt().replace("1. Yes, proceed", "1. Yes, always"),
                    _wrapped_prompt().replace("env HOME", "env \u202eHOME"),
                    _wrapped_prompt().replace("$ env", "$ env\x1b[0m"),
                    _wrapped_prompt().replace("env HOME", "env … HOME"),
                    _wrapped_prompt().replace("again for commands", "again for\n     other commands"),
                    _wrapped_prompt() + "\nUnrelated text", _wrapped_prompt() + "\n" + _wrapped_prompt()):
        screen[0] = invalid
        assert "approval" not in get() and "abc_credential" not in str(get())
    screen[0] = _wrapped_prompt()
    with conn:
        conn.execute("UPDATE session_wait SET reason='question'")
    assert "approval" not in get()
    with conn:
        conn.execute("UPDATE session_wait SET cleared_at=?", (stamp+1,))
    assert "approval" not in get() and "waitSince" not in get()


@pytest.mark.parametrize("browser_api", [True], indirect=True)
@pytest.mark.parametrize("key,decision,label", [("1", "y", "Allow"), ("2", "y", "Allow"), ("3", "n", "Deny"), ("down", None, None)])
def test_a_codex_answer_is_followed_like_any_other(browser_api, seeded, monkeypatch, key, decision, label):
    """Codex 확인창은 답하면 말없이 사라져 답이 들어갔는지 알 수 없었음. 받은 것을 확인하기 전에는 '보냄' 까지만 말함."""
    from stoner import adapters, remote, tabscreen

    conn, _ = seeded
    stamp = time.time() - 30
    with conn:
        conn.execute("UPDATE agent_session SET agent='codex' WHERE session_id='web-sid'")
        conn.execute("INSERT INTO session_wait(session_id,since,reason) VALUES('web-sid',?,'permission')", (stamp,))
        conn.execute("INSERT INTO codex_pending_command(session_id,tool_key,command,created_at) VALUES('web-sid','k',?,?)",
                     ("env HOME=/tmp/web STONER_HOME=/tmp/isolated python -m pytest tests/test_top.py", stamp + 1))
    monkeypatch.setattr(tabscreen, "_capture", lambda *_: (adapters.Term("cmux", "sandbox"), _wrapped_prompt()))
    monkeypatch.setattr(tabscreen, "_deliver", lambda *_: True)
    monkeypatch.setattr(remote, "after_key", lambda *_: ("closed", ""))
    path = "/api/sessions/web-sid/screen"
    view = json.loads(browser_api(path)[2])
    status, _, raw = browser_api("/api/sessions/web-sid/keys", method="POST", same_origin=True, payload={"hash": view["hash"], "key": key, "waitSince": stamp})
    assert status == 200 and json.loads(raw)["sent"]
    def followed():
        return json.loads(browser_api("/api/responses")[2]).get("answered") or []
    if not decision:
        assert followed() == [] and conn.execute("SELECT 1 FROM message WHERE sender='stoner'").fetchone() is None
        return
    item, = followed()
    assert (item["stage"], item["decision"], item["session"]) == ("read", decision, "web-sid") and "STONER_HOME=/tmp/isolated" in item["said"]
    assert conn.execute("SELECT body FROM message WHERE sender='stoner'").fetchone()[0].startswith(label + " → ")
    for path in ("/api/responses", "/api/events", "/api/board"):  # what it ran is on record, for the paired browser only
        assert b"STONER_HOME" not in browser_api(path, operator=False)[2], path
    with conn:
        conn.execute("UPDATE session_wait SET cleared_at=?", (time.time(),))
    assert followed()[0]["stage"] in ("working", "done")


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_personal_pr_digest(browser_api, monkeypatch):
    from stoner import pr_digest

    path = "/api/pr-digest"
    data = {"repos": ["org/repo"]}
    assert browser_api(path, same_origin=True, operator=False, method="POST", payload=data)[0] == 403
    assert _personal(browser_api, path, {"repos": ["evil.example/org/repo"]})[0] == 400
    ready = threading.Event()

    def fetch(repos):
        assert repos == data["repos"]
        assert ready.wait(3)
        row = dict(number=3, title="Title", author={"login": "dev"}, updatedAt="2026-01-01T00:00:00Z",
                   additions=1, deletions=2, comments=["private"])
        return [[], [], [], [], [("org/repo", row, row["updatedAt"])]]

    monkeypatch.setattr(pr_digest, "fetch", fetch)
    assert _personal(browser_api, path, data) == (200, {"pending": True})
    assert _personal(browser_api, path, {**data, "poll": True}) == (200, {"pending": True})
    ready.set()
    for _ in range(100):
        _, result = _personal(browser_api, path, {**data, "poll": True})
        if not result.get("pending"):
            break
        time.sleep(.01)
    row = result["groups"][4][0]
    assert row["title"] == "Title" and row["last"] == row["days"]
    assert "comments" not in row


# 다른 브라우저 연결: 운영자만 1회용 코드를 받고, 코드는 60초 안에 한 번만 운영자 키로 바뀜
def _post(api, path, data, operator=None, **headers):
    if operator:
        headers["X-Stoner-Operator"] = operator
    status, _, raw = api(path, same_origin=True, operator=False, method="POST", payload=data, **headers)
    return status, json.loads(raw) if raw else {}


def _post_input(api, path, data, operator, **key):
    for _ in range(40):
        status, result = _post(api, path, data, operator, **key)
        if status != 202:
            return status, result
        assert result == {"input": "pending"}
        time.sleep(0.05)
    pytest.fail("No receipt for the submitted prompt")


@pytest.mark.parametrize("browser_api", [True], indirect=True)
@pytest.mark.parametrize("outcome", ["ok", "unknown", "not_run"])
def test_task_input_targets_the_existing_thread_once(browser_api, seeded, monkeypatch, outcome):
    from stoner import adapters

    conn, tid = seeded
    sid = "01955555-2222-7777-9888-123456789000"
    with conn:
        store.insert_session(conn, sid, "codex", None, [], "/work", None, time.time())
        tasks.update(conn, tid, time.time(), owner=sid)
    calls = []
    monkeypatch.setattr(adapters, "codex_queue_outcome", lambda *args: calls.append(args) or outcome)
    task = json.loads(browser_api(f"/api/linked/tasks/{tid}")[2])
    path = f"/api/sessions/{sid}/input"
    assert task["input"] == path
    data = {"binding": task["binding"], "replyTo": None, "body": "Explain the last result"}
    key = {"X-Stoner-Request": "a0011111-2222-4333-9555-000000000004"}
    operator = browser_api.server.operator
    assert _post(browser_api, path, data, **key)[0] == 403
    assert _post(browser_api, path, data, operator)[0] == 400
    assert _post(browser_api, path, {**data, "body": "token=abc_private_test_token"}, operator, **key)[0] == 400
    assert "input" not in json.loads(browser_api(f"/api/linked/tasks/{tid}", operator=False)[2])
    assert _post(browser_api, path, {**data, "binding": {**data["binding"], "epoch": 91}}, operator, **key)[0] == 409
    assert not calls
    status, result = _post_input(browser_api, path, data, operator, **key)
    assert status == 200 and result["input"] == outcome
    browser_api.server.saved_writes.clear()  # a restart must not submit the same text again
    assert _post_input(browser_api, path, data, operator, **key) == (status, result)
    assert _post(browser_api, path, {**data, "body": "Something else"}, operator, **key)[0] == 409
    assert calls == [(sid, data["body"], "/work")]
    assert not conn.execute("SELECT 1 FROM message WHERE to_value=?", (sid,)).fetchone()
    assert not conn.execute("SELECT 1 FROM event_log WHERE payload LIKE '%Explain the last result%'").fetchone()


@pytest.mark.parametrize("browser_api", [True], indirect=True)
@pytest.mark.parametrize("case", ["exact", "blocked", "missing", "other", "ambiguous", "new-prompt", "different-agent"])
def test_input_to_claude_uses_only_its_verified_herdr_agent(browser_api, seeded, monkeypatch, tmp_path, case):
    from stoner import adapters

    conn, tid = seeded
    sid = "01955555-2222-7777-9888-123456789000"
    with conn:
        store.insert_session(conn, sid, "claude", None, ["cmux", "herdr"], "/work", os.getpid(), time.time())
        tasks.update(conn, tid, time.time(), owner=sid)
    # A stub is the only executable on this path. Capture each argument, including newlines in the prompt.
    stub, output = tmp_path / "herdr", tmp_path / "prompt"
    stub.write_text('#!/bin/sh\nprintf "%s\\0" "$@" >> "$TEST_PROMPT"\n')
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("TEST_PROMPT", str(output))

    def agents():
        if case == "new-prompt":
            with closing(store.connect()) as other, other:
                _open_wait(other, sid, time.time())
        info = {"agent_session": {"value": "old-session" if case == "other" else sid}, "pane_id": "w7B:pX",
                "agent_status": "blocked" if case == "blocked" else "idle", "agent": "codex" if case == "different-agent" else "claude"}
        return [] if case == "missing" else [info, {**info, "pane_id": "w1:p2"}] if case == "ambiguous" else [info]

    monkeypatch.setattr(adapters, "herdr_agent_rows", agents)
    row = json.loads(browser_api(f"/api/linked/tasks/{tid}")[2])
    text = "이 결과도 확인\n'quoted' $HOME"
    payload = {"binding": row["binding"], "replyTo": None, "body": text}
    key = {"X-Stoner-Request": "a0011111-2222-4333-9555-000000000006"}
    status, result = _post_input(browser_api, row["input"], payload, browser_api.server.operator, **key)
    assert status == 200 and result["agent"] == "claude"
    if case == "exact":
        assert result["input"] == "ok"
        assert output.read_bytes().decode().split("\0") == ["agent", "prompt", "w7B:pX", text, ""]
    else:
        assert result["input"] == "not_run" and not output.exists()
    assert not conn.execute("SELECT 1 FROM message WHERE to_value=?", (sid,)).fetchone()


@pytest.mark.parametrize("browser_api", [True], indirect=True)
@pytest.mark.parametrize("change", ["approval", "guard", "reassigned", "ended", "ambiguous", "dispatcher"])
def test_task_input_refuses_a_changed_destination(browser_api, seeded, monkeypatch, change):
    from stoner import adapters

    conn, tid = seeded
    sid = "01955555-2222-7777-9888-123456789000"
    with conn:
        store.insert_session(conn, sid, "codex", None, [], "/work", None, time.time())
        tasks.update(conn, tid, time.time(), owner=sid)
    monkeypatch.setattr(adapters, "codex_queue_outcome", lambda *a: pytest.fail("must not send"))
    row = json.loads(browser_api(f"/api/linked/tasks/{tid}")[2])
    with conn:
        if change == "approval":
            _open_wait(conn, sid, time.time())
        elif change == "guard":
            monkeypatch.setattr("stoner.guard.guarded", lambda *_: True)
        elif change == "reassigned":
            tasks.update(conn, tid, time.time(), owner="web-sid")
        elif change == "ended":
            conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id=?", (time.time(), sid))
        elif change == "ambiguous":
            tasks.add(conn, "Second task", time.time(), owner=sid)
        else:
            conn.execute("INSERT INTO session_role(role,session_id,assigned_at) VALUES('dispatcher',?,?)", (sid, time.time()))
    payload = {"binding": row["binding"], "replyTo": None, "body": "Continue with tests"}
    key = {"X-Stoner-Request": "a0011111-2222-4333-9555-000000000005"}
    assert _post(browser_api, row["input"], payload, browser_api.server.operator, **key)[0] == 409
    assert "input" not in json.loads(browser_api(f"/api/linked/tasks/{tid}")[2])


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_pair_browser_only_operator_can_issue_and_code_is_single_use(browser_api, seeded):
    _dispatcher(seeded[0])
    launch = browser_api.server.operator
    assert _post(browser_api, "/api/operator/pair", {})[0] == 403
    assert _post(browser_api, "/api/operator/pair", {}, operator="wrong")[0] == 403
    status, issued = _post(browser_api, "/api/operator/pair", {}, operator=launch)
    assert status == 200 and issued["expiresIn"] == top_web.PAIR_TTL and issued["code"] not in (launch, browser_api.server.token)

    assert _post(browser_api, "/api/operator/claim", {"code": "nope"})[0] == 403
    assert browser_api("/api/operator/claim", token=False, same_origin=True, method="POST",
                       payload={"code": issued["code"]})[0] == 401  # 대시보드 token 도 필요
    status, claimed = _post(browser_api, "/api/operator/claim", {"code": issued["code"]}, **{"User-Agent": "cmux"})
    second = claimed["operator"]
    assert status == 200 and second != launch
    assert _post(browser_api, "/api/operator/claim", {"code": issued["code"]})[0] == 403  # 재사용 불가

    # 두 브라우저 모두 운영자 API 를 씀
    scopes = []
    for key in (launch, second, launch):
        status, _, raw = browser_api("/api/dispatcher", **{"X-Stoner-Operator": key})
        assert status == 200
        scopes.append(json.loads(raw)["browserId"])
        assert key.encode() not in raw
    assert scopes[0] == scopes[2] != scopes[1]
    assert browser_api("/api/dispatcher", **{"X-Stoner-Operator": scopes[0]})[0] == 403
    assert "browserId" not in browser_api.server.dashboard.cache["dispatcher"][1]
    status, listed = _post(browser_api, "/api/operator/browsers", {}, operator=second)
    assert scopes[:2] == [b["id"] for b in listed["browsers"]]
    assert [(b["label"], b["current"]) for b in listed["browsers"]] == [("launch", False), ("cmux", True)]
    assert second not in json.dumps(listed) and launch not in json.dumps(listed)


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_pair_code_expires_and_revoked_browser_loses_access(browser_api, seeded, monkeypatch):
    _dispatcher(seeded[0])
    launch = browser_api.server.operator
    clock = [1000.0]
    monkeypatch.setattr(top_web.time, "time", lambda: clock[0])
    _, issued = _post(browser_api, "/api/operator/pair", {}, operator=launch)
    clock[0] += top_web.PAIR_TTL + 1
    assert _post(browser_api, "/api/operator/claim", {"code": issued["code"]}) == (403, {"error": "pairingInvalid"})
    assert browser_api.server.pairings == {}

    _, issued = _post(browser_api, "/api/operator/pair", {}, operator=launch)
    _, claimed = _post(browser_api, "/api/operator/claim", {"code": issued["code"]})
    _, listed = _post(browser_api, "/api/operator/browsers", {}, operator=launch)
    other = next(b["id"] for b in listed["browsers"] if not b["current"])
    assert _post(browser_api, "/api/operator/revoke", {"id": other}, operator=launch) == (200, {"revoked": other, "self": False})
    assert browser_api("/api/dispatcher", **{"X-Stoner-Operator": claimed["operator"]})[0] == 403
    assert _post(browser_api, "/api/operator/pair", {}, operator=claimed["operator"])[0] == 403
    assert browser_api("/api/dispatcher", **{"X-Stoner-Operator": launch})[0] == 200


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_pair_codes_are_capped(browser_api):
    launch = browser_api.server.operator
    for _ in range(top_web.PAIR_MAX):
        assert _post(browser_api, "/api/operator/pair", {}, operator=launch)[0] == 200
    assert _post(browser_api, "/api/operator/pair", {}, operator=launch)[0] == 429


def test_pair_needs_writable_dashboard(browser_api):
    assert _post(browser_api, "/api/operator/claim", {"code": "x"})[0] == 405
    assert _post(browser_api, "/api/operator/pair", {})[0] == 405


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_finished_tabs_need_operator_and_confirm(browser_api, monkeypatch):
    from stoner import tabs
    closed = []
    row = {"session": "s1", "name": "일", "ok": True, "manual": True, "reason": None}
    monkeypatch.setattr(tabs, "done_tabs", lambda conn, now, live=None: [row])
    monkeypatch.setattr(tabs, "close_finished", lambda conn, sid, now, live=None: (closed.append(sid) or (True, "닫음")))
    assert browser_api("/api/tabs/done", operator=False)[0] == 403  # token 만으로는 안 됨
    status, data = _personal(browser_api, "/api/tabs/done")
    assert status == 200 and data["tabs"] == [row]
    status, _, _ = browser_api("/api/tabs/close", same_origin=True, operator=False, method="POST", payload={"session": "s1", "confirm": True})
    assert status == 403 and closed == []
    for bad in ({"session": "s1"}, {"session": "s1", "all": True, "confirm": True}, {"confirm": True},
                {"session": "../x", "confirm": True}):
        assert _personal(browser_api, "/api/tabs/close", bad)[0] == 400
    status, data = _personal(browser_api, "/api/tabs/close", {"all": True, "confirm": True})
    assert status == 200 and closed == []  # 전부 닫기는 stoner 가 띄우지 않은 탭을 빼고
    status, data = _personal(browser_api, "/api/tabs/close", {"session": "s1", "confirm": True},
                             request="01234567-0000-0000-0000-000000000001")
    assert status == 200 and closed == ["s1"] and data["results"] == [{"session": "s1", "ok": True, "text": "닫음"}]


def test_finished_tabs_refused_on_readonly_dashboard(browser_api):
    assert browser_api("/api/tabs/done", **{"X-Stoner-Operator": "x"})[0] == 405


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_focus_moves_to_the_session_tab_like_tui_g(browser_api, seeded, monkeypatch):
    from stoner import adapters, top
    ran = []
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {"web-sid": {"pane_id": "w1:p2"}})
    monkeypatch.setattr(top.subprocess, "run",
                        lambda cmd, **kw: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""))
    status, _, raw = browser_api("/api/sessions/web-sid/focus", method="POST", same_origin=True, payload={})
    assert status == 200 and "w1:p2" in json.loads(raw)["message"]
    assert ran == [["herdr", "agent", "focus", "w1:p2"]]
    assert browser_api("/api/sessions/nobody/focus", method="POST", same_origin=True, payload={})[0] == 404
    assert browser_api("/api/sessions/web-sid/focus", method="POST", same_origin=True, payload={"x": 1})[0] == 400
    assert len(ran) == 1


def test_text_colors_are_readable_in_every_palette():
    """밝은 테마의 주황 12px 글자는 2:1 안팎이라 안 읽혔음. 바탕·고른 줄 어디에서도 4.5 이상이고, 충분한 색은 그대로 둠."""
    from stoner import palettes
    rgb = lambda color: tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))  # noqa: E731
    for name, _, dark, colors in palettes.PALETTES:
        named, inks = dict(zip(palettes.KEYS, colors.split())), palettes.inks(colors, dark)
        for key, ink in inks.items():
            for back in ("bg", "surface", "sunken"):
                assert palettes.contrast(rgb(ink), rgb(named[back])) >= palettes.READABLE, (name, key, back)
    assert palettes.inks(palettes.PALETTES[1][3], True)["wait-ink"] == "#fab387"
    css = top_web._assets(5, "en", True)["/dashboard.css"][1].decode()
    assert css.count("--wait-ink:") == len(palettes.PALETTES) + 1


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_cleanup_says_what_it_does_before_the_ai_starts(dispatcher_page):
    """처음 쓰는 사람: 무엇인지 궁금해 눌렀는데 AI 가 바로 돌기 시작했음."""
    page, expect = dispatcher_page
    started = []

    def start(route):
        started.append(1)
        route.fulfill(status=200, content_type="application/json", body='{"ok": true}')

    page.route("**/api/clean/start", start)
    page.route("**/api/clean", lambda route: route.fulfill(
        status=200, content_type="application/json", body='{"state": "running", "started_at": 1}' if started else "{}"))
    page.reload()
    page.locator("#clean-open").click()
    dialog = page.locator("#clean-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#clean-status")).to_contain_text("Nothing is removed until you apply what you pick")
    expect(dialog.locator("#clean-apply")).to_be_hidden()
    assert started == []
    dialog.get_by_role("button", name="Start looking").click()
    expect(dialog.locator("#clean-status")).to_contain_text("Judging")
    assert started == [1]
