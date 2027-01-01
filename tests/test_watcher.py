import json
import subprocess
import threading

import pytest

from stoner import store, watcher
from stoner.channels import keychain
from stoner.channels.slack.app import SlackWeb

NOW = 100 * watcher.DAY


def messages(conn):
    return [body for body, in conn.execute("SELECT body FROM message WHERE kind='event' AND to_value='dispatcher'")]


def test_local_restart_and_resolved():
    with store.connect() as conn:
        store.insert_session(conn, "s", "codex", None, [], "/", 1, 1)
        conn.execute("UPDATE agent_session SET ended_at=4")
        conn.execute("INSERT INTO task(title,owner,state,created_at,updated_at) VALUES ('secret','s','review',1,2)")
        conn.execute("INSERT INTO session_pr VALUES ('s','url',2)")
        conn.execute("INSERT INTO pull_request(url,repo,number,head,base,state,work_unit_id,first_seen_at,updated_at) VALUES ('url','a/b',1,'x','y','MERGED','x',1,3)")
        conn.execute("INSERT INTO memo(body,created_at) VALUES ('secret',1)")
    watcher.poll(conn, "local", NOW, 2)
    assert len(messages(conn)) == 2
    assert "secret" not in str(messages(conn))
    with store.connect() as conn:
        watcher.poll(conn, "local", NOW + 1, 2)
        assert len(messages(conn)) == 2
    with conn:
        conn.execute("UPDATE agent_session SET continued_in='next'")
        conn.execute("UPDATE task SET state='working'")
        conn.execute("UPDATE memo SET changed_at=?", (NOW,))
    assert not watcher.local(conn, NOW + 2)


def test_pr_unknown_keeps_conflict(monkeypatch):
    row = dict(number=3, statusCheckRollup=[])
    monkeypatch.setattr(watcher, "_command", lambda args: json.dumps([row] if "author:@me" in args else []))
    conn = store.connect()
    for i, state in enumerate(["MERGEABLE", "CONFLICTING", "UNKNOWN", "CONFLICTING"]):
        row["mergeable"] = state
        watcher.poll(conn, "pr:a/b", NOW + i, 10)
    assert len(messages(conn)) == 1 and "conflict" in messages(conn)[0]
    row["mergeable"] = "MERGEABLE"
    watcher.poll(conn, "pr:a/b", NOW + 4, 10)
    assert len(messages(conn)) == 2


def test_pr_review_ci_merge(monkeypatch):
    row = dict(number=3, mergeable="MERGEABLE", statusCheckRollup=[], reviewDecision="")
    rows = [row]

    def gh(args):
        if "view" in args:
            return '{"state":"MERGED"}'
        return json.dumps(rows if "review-requested:@me" in args else [])

    monkeypatch.setattr(watcher, "_command", gh)
    conn = store.connect()
    watcher.poll(conn, "pr:a/b", NOW, 10)
    assert not messages(conn)
    row.update(mergeable="CONFLICTING", statusCheckRollup=[{"conclusion": "FAILURE"}], reviewDecision="APPROVED")
    watcher.poll(conn, "pr:a/b", NOW + 1, 10)
    assert all(word in messages(conn)[0] for word in ["conflict", "CI failed", "APPROVED"])
    rows.clear()
    watcher.poll(conn, "pr:a/b", NOW + 2, 10)
    watcher.poll(conn, "pr:a/b", NOW + 3, 10)
    assert len(messages(conn)) == 2 and "MERGED" in messages(conn)[1]


def test_jira_rollback(monkeypatch):
    conn = store.connect()
    status = {"name": "Open"}
    monkeypatch.setattr(watcher, "_command", lambda argv: json.dumps(
        [{"key": "A-1", "fields": {"status": status}}] if ("!=" in argv[5]) == (status["name"] != "Done") else []))
    watcher.poll(conn, "jira", NOW, 10)
    status["name"] = "Done"
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise RuntimeError
        patch.setattr(watcher.mailbox, "send", fail)
        with pytest.raises(RuntimeError):
            watcher.poll(conn, "jira", NOW + 1, 10)
    watcher.poll(conn, "jira", NOW + 2, 10)
    assert messages(conn) == ["A-1 · Open → Done"]


def test_slack_overlap_and_own_messages(monkeypatch):
    monkeypatch.setattr(keychain, "get", lambda service: None)
    mine = {"user": "U", "ts": str(NOW - 5), "channel": {"id": "C"}, "thread_ts": "123"}
    dm = {"user": "A", "ts": str(NOW + 1), "channel": {"id": "D"}, "text": "secret"}
    reply = {**dm, "channel": {"id": "C"}, "ts": str(NOW + 2)}

    def call(self, method, params=None):
        if method == "auth.test":
            return {"user_id": "U", "team_id": "T", "url": "https://example.slack.com/"}
        if method == "conversations.replies":
            assert params["ts"] == "123"
            return {"messages": [reply, mine]}
        query = params["query"].split()[0]
        return {"messages": {"matches": {"from:me": [mine], "to:me": [dm], "<@U>": [dm, mine]}[query]}}

    monkeypatch.setattr(SlackWeb, "call", call)
    conn = store.connect()
    for n in (0, 3, 4):
        watcher.poll(conn, "slack", NOW + n, 10)
    body, = messages(conn)
    assert body.count("DM") == body.count("thread") == 1
    assert "secret" not in body and "mention" not in body


@pytest.mark.parametrize("bot_auth", ["ok", "no-token", "error"])
def test_slack_skips_only_the_dm_with_the_connected_app(monkeypatch, bot_auth):
    from stoner.channels import ChannelError
    from stoner.channels.slack import app
    monkeypatch.setattr(keychain, "get", lambda service: None)
    monkeypatch.setattr(app, "bot_token", lambda: None if bot_auth == "no-token" else "bot")

    def dm(n, channel, **msg):
        return {"ts": str(NOW + n), "channel": {"id": channel, "is_im": True}, **msg}
    hits = [dm(1, "DOWN1", user="UBOT", bot_id="BOWN", username="stoner"),
            dm(2, "DOWN2", bot_id="BOWN", subtype="bot_message"),
            {**dm(3, "DOWN3"), "channel": {"id": "DOWN3", "is_im": True, "name": "UBOT"}},
            dm(4, "DPERSON", user="A"),
            dm(5, "DOTHER", user="UOTHER", bot_id="BOTHER", username="stoner")]

    def call(self, method, params=None):
        if method == "auth.test":
            if self._label == "user":
                return {"user_id": "U", "team_id": "T", "url": "https://example.slack.com/"}
            if bot_auth == "error":
                raise ChannelError("invalid_auth")
            return {"user_id": "UBOT", "bot_id": "BOWN"}
        return {"messages": {"matches": hits if params["query"].startswith("to:me") else []}}

    monkeypatch.setattr(SlackWeb, "call", call)
    old = {"account": "T:U", "start": NOW, "until": NOW, "seen": {}, "threads": {}}
    lines = "\n".join(watcher.slack(old, NOW + 10)[1])
    assert "/DPERSON/" in lines and "/DOTHER/" in lines
    assert ("/DOWN" in lines) is (bot_auth != "ok")


def test_disabled(monkeypatch):
    monkeypatch.setenv("STONER_WATCH", "")
    monkeypatch.setattr(watcher.threading, "Thread", lambda **kwargs: pytest.fail())
    watcher.start(None, pytest.fail)


def test_listener_isolates_failures_and_routes_to_dispatcher(monkeypatch):
    with store.connect() as conn:
        store.insert_session(conn, "dispatcher-session", "codex", None, [], "/", 1, 1)
        conn.execute("INSERT INTO session_role(role,session_id,assigned_at) VALUES ('dispatcher','dispatcher-session',1)")
    monkeypatch.setenv("STONER_WATCH", "pr,jira")
    monkeypatch.setenv("STONER_WATCH_REPOS", "a/b")
    monkeypatch.setenv("STONER_WATCH_SECONDS", "1")
    monkeypatch.setenv("STONER_WATCH_BATCH", "1")
    calls, logs = [], []

    def collect(conn, source, old, now):
        calls.append(source)
        if source == "pr:a/b":
            raise ValueError("secret")
        return {"key": "status"}, ["one", "two"]

    class Stop:
        done = False

        def is_set(self):
            return self.done

        def wait(self, seconds):
            assert seconds == 60
            self.done = True

    monkeypatch.setattr(watcher, "collect", collect)
    monkeypatch.setattr(watcher.threading.Thread, "start", lambda thread: thread.run())
    watcher.start(Stop(), logs.append)
    assert calls == ["pr:a/b", "jira"]
    assert logs == ["watch pr:a/b: ValueError"]
    assert conn.execute("SELECT count(DISTINCT subject) FROM message WHERE to_type='session' "
                        "AND to_value='dispatcher-session' AND kind='event'").fetchone() == (2,)


def test_slack_thread_failure_preserves_cursor_and_delivers_dm(monkeypatch):
    from stoner.channels import ChannelError

    monkeypatch.setattr(keychain, "get", lambda service: None)
    old = {"account": "T:U", "start": NOW, "until": NOW, "seen": {},
           "threads": {"C:123": {"cursor": NOW, "last": NOW, "checked": 0}}}

    def call(self, method, params=None):
        if method == "auth.test":
            return {"team_id": "T", "user_id": "U", "url": "https://example.slack.com/"}
        if method == "conversations.replies":
            raise ChannelError("missing_scope")
        dm = {"channel": {"id": "D"}, "user": "other", "ts": str(NOW + 1)}
        return {"messages": {"matches": [dm] if params["query"].startswith("to:me") else []}}

    monkeypatch.setattr(SlackWeb, "call", call)
    state, lines = watcher.slack(old, NOW + 2)
    assert len(lines) == 2 and lines[0].startswith("DM")
    assert state["threads"]["C:123"]["cursor"] == NOW
    assert watcher.slack(state, NOW + 3)[1] == []


def test_discover_from_usage(monkeypatch):
    monkeypatch.delenv("STONER_WATCH_REPOS", raising=False)
    monkeypatch.setattr(watcher.shutil, "which", lambda tool: tool)
    monkeypatch.setattr(keychain, "exists", lambda name: False)
    conn = store.connect()
    assert watcher.discover(conn, NOW) == []
    with conn:
        conn.execute("INSERT INTO work_unit(id,ticket_key,jira_status,origin,created_at,updated_at) "
                     "VALUES ('A-1','A-1','Open','ticket',1,1)")
        for n in (1, 2):
            conn.execute("INSERT INTO pull_request(url,repo,number,head,base,state,work_unit_id,first_seen_at,updated_at) "
                         "VALUES (?,'b',?,'x','y','OPEN','A-1',1,1)", (f"https://github.com/a/b/pull/{n}", n))
    monkeypatch.setattr(keychain, "exists", lambda name: name == "stoner.slack.user")
    assert watcher.discover(conn, NOW) == ["jira", "pr:a/b", "slack"]
    monkeypatch.setenv("STONER_WATCH_REPOS", "other/repo")
    assert watcher.discover(conn, NOW) == ["jira", "slack"]
    with conn:
        conn.execute("UPDATE work_unit SET closed_at=2")
        conn.execute("UPDATE pull_request SET state='MERGED'")
    monkeypatch.delenv("STONER_WATCH_REPOS")
    assert watcher.discover(conn, NOW) == ["slack"]


def test_auto_add_after_start_and_notify_once(monkeypatch):
    monkeypatch.delenv("STONER_WATCH", raising=False)
    calls = []

    class Stop:
        rounds = 0

        def is_set(self):
            return self.rounds == 3

        def wait(self, seconds):
            self.rounds += 1

    stop = Stop()
    monkeypatch.setattr(watcher, "discover", lambda conn, now: ["jira"] if stop.rounds else [])
    monkeypatch.setattr(watcher, "collect", lambda conn, source, old, now: (calls.append(source) or {}, []))
    monkeypatch.setattr(watcher.threading.Thread, "start", lambda thread: thread.run())
    watcher.start(stop, pytest.fail)
    assert calls == ["local", "local", "jira", "local", "jira"]
    notice, = messages(store.connect())
    assert "Watching jira automatically" in notice
    monkeypatch.setenv("STONER_WATCH", "local")
    watcher.start(Stop(), pytest.fail)
    assert calls[-3:] == ["local"] * 3


def test_jira_reads_finished_tickets_only_when_one_leaves(monkeypatch):
    tickets = {"A-1": "Open", "A-2": "Open"}
    finished, queries = {}, []

    def acli(argv):
        jql = argv[argv.index("--jql") + 1]
        queries.append(jql)
        rows = tickets if "statusCategory != Done" in jql else finished
        return json.dumps([{"key": k, "fields": {"status": {"name": v}}} for k, v in rows.items()])

    monkeypatch.setattr(watcher, "_command", acli)
    conn = store.connect()
    for n in range(2):
        watcher.poll(conn, "jira", NOW + n, 10)
    assert len(queries) == 2 and all(q.startswith("assignee = currentUser() AND statusCategory != Done") for q in queries)
    tickets.clear()  # one finished, one reassigned
    finished["A-1"] = "Closed"
    for n in range(2, 4):
        watcher.poll(conn, "jira", NOW + n, 10)
    body, = messages(conn)
    assert set(body.splitlines()) == {"A-1 · Open → Closed", "A-2 · Open → no longer listed"}
    assert len(queries) == 5


def test_failed_lookup_of_one_pr_does_not_hold_back_the_rest(monkeypatch):
    row = dict(mergeable="MERGEABLE", statusCheckRollup=[], reviewDecision="")
    rows = [{**row, "number": n} for n in (1, 2, 3)]
    broken = [True]

    def gh(args):
        if "view" not in args:
            return json.dumps(rows if "author:@me" in args else [])
        if args[3] == "1" and broken[0]:
            raise subprocess.CalledProcessError(1, args)
        return '{"state":"MERGED"}'

    monkeypatch.setattr(watcher, "_command", gh)
    conn = store.connect()
    watcher.poll(conn, "pr:a/b", NOW, 10)
    del rows[:2]
    watcher.poll(conn, "pr:a/b", NOW + 1, 10)
    assert messages(conn) == ["2 · mine · open → MERGED"]
    broken[0] = False
    watcher.poll(conn, "pr:a/b", NOW + 2, 10)
    assert messages(conn)[1:] == ["1 · mine · open → MERGED"]


def test_repeated_failure_backs_off_and_notifies_once(monkeypatch):
    calls, down = [], [True]

    def collect(conn, source, old, now):
        calls.append((source, now - NOW))
        if down[0] and source != "local":
            raise ValueError("secret")
        return {}, []

    monkeypatch.setattr(watcher, "collect", collect)
    stop, failures, logs = threading.Event(), {}, []

    def run(start, end):
        for at in range(start, end, 300):
            watcher._round(stop, ["local", "jira", "slack"], failures, NOW + at, 300, 10, False, logs.append)

    run(0, 12000)
    conn = store.connect()
    body, = messages(conn)  # both sources in one notice
    assert body.splitlines() == [f"{s} · failed 3 times in a row (ValueError) · check its login or network" for s in ("jira", "slack")]
    assert [at for source, at in calls if source == "jira"] == [0, 300, 900, 2100, 4500, 8100, 11700]
    assert len([1 for source, _ in calls if source == "local"]) == 40
    down[0] = False
    run(12000, 16000)
    assert messages(conn)[1:] == ["jira · working again\nslack · working again"]
    assert "secret" not in str(logs)


def test_short_failure_is_not_reported(monkeypatch):
    answers = iter([ValueError, ValueError, None])

    def collect(conn, source, old, now):
        if error := next(answers):
            raise error
        return {}, []

    monkeypatch.setattr(watcher, "collect", collect)
    failures = {}
    for at in (0, 300, 900):
        watcher._round(threading.Event(), ["jira"], failures, NOW + at, 300, 10, False, lambda line: None)
    assert not messages(store.connect()) and not failures


def test_jira_snapshot_with_finished_tickets_stays_silent(monkeypatch):
    conn = store.connect()
    everything = {f"A-{n}": "Done" for n in range(50)} | {"A-99": "Open"}
    with conn:  # 0.2.20 stored finished tickets too
        conn.execute("INSERT INTO watcher_state VALUES ('jira', ?)", (json.dumps(everything),))

    def acli(argv):
        done = "statusCategory = Done" in argv[argv.index("--jql") + 1]
        return json.dumps([{"key": k, "fields": {"status": {"name": v}}} for k, v in everything.items() if (v == "Done") == done])

    monkeypatch.setattr(watcher, "_command", acli)
    watcher.poll(conn, "jira", NOW, 10)
    assert not messages(conn)
    assert json.loads(conn.execute("SELECT snapshot FROM watcher_state WHERE source='jira'").fetchone()[0]) == {"A-99": "Open"}


def test_jira_empty_output_means_no_tickets(monkeypatch):
    monkeypatch.setattr(watcher, "_command", lambda argv: "")
    assert watcher.jira({"A-1": "Open"}) == ({}, {"A-1": "no longer listed"})


def test_pr_lookup_timeout_leaves_the_rest_for_the_next_round(monkeypatch):
    lookups = []

    def gh(args):
        if "view" not in args:
            return "[]"
        lookups.append(args[3])
        raise subprocess.TimeoutExpired(args, 90)

    monkeypatch.setattr(watcher, "_command", gh)
    old = {str(n): "mine · open" for n in range(5)}
    assert watcher.prs("a/b", old) == (old, {}) and len(lookups) == 1


def _rounds(failures, start, count, sources=("jira",), **kw):
    for n in range(count):
        watcher._round(threading.Event(), list(sources), failures, NOW + start + n * 4000, 300, 10, False, lambda line: None, **kw)


def test_failure_notice_survives_restart_and_a_failed_send(monkeypatch):
    down = [True]

    def collect(conn, source, old, now):
        if down[0]:
            raise ValueError
        return {}, []

    monkeypatch.setattr(watcher, "collect", collect)
    conn = store.connect()
    with monkeypatch.context() as patch:
        def locked(*args, **kwargs):
            raise RuntimeError("locked")
        patch.setattr(watcher.mailbox, "send", locked)
        failures = {}
        _rounds(failures, 0, 2)
        with pytest.raises(RuntimeError):
            _rounds(failures, 8000, 1)
    _rounds(failures, 12000, 1)  # sent in the next round
    assert len(messages(conn)) == 1 and "failed 4 times" in messages(conn)[0]
    _rounds({}, 20000, 5)  # restarted, still failing
    assert len(messages(conn)) == 1
    down[0] = False
    _rounds({}, 60000, 2)  # restarted again, fixed
    assert messages(conn)[1:] == ["jira · working again"]


def test_source_that_left_discovery_starts_over(monkeypatch):
    def collect(conn, source, old, now):
        if source == "jira":
            raise ValueError
        return {}, []

    monkeypatch.setattr(watcher, "collect", collect)
    failures = {}
    _rounds(failures, 0, 2, ("local", "jira"))
    _rounds(failures, 8000, 1, ("local",), complete=False)  # discovery failed: keep what is known
    assert failures["jira"][0] == 2
    _rounds(failures, 12000, 1, ("local",))
    _rounds(failures, 16000, 1, ("local", "jira"))
    assert failures["jira"][0] == 1 and not messages(store.connect())


@pytest.mark.parametrize("case", ["on", "off", "thread", "dm", "error", "missing", "parent", "default", "many",
                                  "mpim", "unknown_group", "group_channel", "flagged_mpim"])
def test_slack_mention_context_is_local_links_only(monkeypatch, case):
    from stoner.channels import ChannelError

    if case == "default":
        monkeypatch.delenv("STONER_WATCH_SLACK_CONTEXT", raising=False)
    else:
        monkeypatch.setenv("STONER_WATCH_SLACK_CONTEXT", "off" if case == "off" else "on")
    monkeypatch.setattr(keychain, "get", lambda _: None)
    old = {"account": "T:U", "start": NOW, "until": NOW, "seen": {}, "threads": {}}
    channel = "D1" if case == "dm" else "G1" if case in ("mpim", "unknown_group", "group_channel") else "C1"
    mention = {"channel": {"id": channel}, "user": "A", "ts": f"{NOW+2}.000001", "text": "<@U> secret"}
    if case in ("mpim", "flagged_mpim", "group_channel"):
        mention["channel"]["is_mpim"] = case != "group_channel"
    if case == "thread":
        mention["permalink"] = "https://example.org/?thread_ts=123"
    history = []

    def call(self, method, params=None, **kwargs):
        if method == "auth.test":
            return {"user_id": "U", "team_id": "T", "url": "https://example.slack.com/"}
        if method == "search.messages":
            matches = [mention]
            if case == "many":
                matches.append({**mention, "ts": f"{NOW+4}.000001"})
            return {"messages": {"matches": matches if params["query"].startswith("<@U>") else []}}
        assert method == "conversations.history"
        history.append(params)
        assert params["channel"] == channel and params["limit"] <= 15
        assert NOW <= float(params["oldest"]) and float(params["latest"]) <= NOW + 5
        if case == "error":
            raise ChannelError("secret")
        return {"messages": [{"ts": f"{NOW+i}.000001", "text": "secret", "reply_count": int(case == "parent")}
                             for i in (3, 2, 1)
                             if i != 2 or case != "missing"]}

    monkeypatch.setattr(SlackWeb, "call", call)
    state, lines = watcher.slack(old, NOW + 5)
    assert len(lines) == (2 if case == "many" else 1) and "secret" not in repr((lines, state))
    prefix = f"https://example.slack.com/archives/{channel}/p"
    assert f"{prefix}{NOW+2}000001" in lines[0]
    assert all((f"{prefix}{NOW+i}000001" in lines[0]) == (case in ("on", "many", "group_channel")) for i in (1, 3))
    assert watcher.slack(state, NOW + 6)[1] == []
    assert len(history) == int(case in ("on", "error", "missing", "parent", "many", "group_channel"))
