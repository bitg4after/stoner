"""Watcher → dispatcher MCP → personal memo, without a live Slack account."""
import time

import pytest

from stoner import ingress, mailbox, mcp_server, memo, slack_memo, store, watcher

URL = "https://example.slack.com/archives/C001/p1800000000000000"
NEXT = URL[:-1] + "1"
LATER = URL[:-1] + "2"


@pytest.fixture
def conn(monkeypatch):
    with store.connect() as c:
        store.insert_session(c, "d", "codex", None, [], "/", 1, 1)
        ingress.assign(c, "d", time.time())
    monkeypatch.setattr(mailbox, "sender_verified", lambda conn, sid: sid == "d")
    monkeypatch.setattr(mailbox, "codex_cli_sender_verified", lambda *a: False)
    yield c
    c.close()


def observe(c, url=URL, sender="stoner"):
    with c:
        mailbox.send(c, sender=sender, to_type="role", to_value="dispatcher", subject="watch · slack · 123 · 1",
                     kind="event", body="thread · " + url, now=time.time())


def save(url=URL, **kwargs):
    return mcp_server.call("memo", {"title": "Meeting", "body": "Confirmed date", "kind": "pending",
                                   "session": "d", "slack_url": url, **kwargs})


def test_opt_in_end_to_end_and_unchanged_plain_memos(conn, monkeypatch, tmp_path):
    import hashlib
    snapshot = {"public_memo_threads": {hashlib.sha256(URL.encode()).hexdigest(): [time.time(), "thread", False]}}
    monkeypatch.setattr(watcher, "collect", lambda *args: (snapshot, [f"mention · {URL} · before {NEXT}"]))
    assert not slack_memo.guidance(conn)
    with pytest.raises(ValueError):
        save()
    with conn:
        store.set_setting(conn, "slack_memos", "on")
    watcher.poll(conn, "slack", time.time(), 5)
    assert "slack_url" in conn.execute("SELECT body FROM message WHERE sender='stoner'").fetchone()[0]
    assert "slack_url" in ingress.dispatcher_start(conn, str(tmp_path))[1]
    assert "remind_at" not in slack_memo.guidance(conn)
    save()
    save()
    with pytest.raises(ValueError):
        save(title="Changed")
    item, = memo.find(conn)
    assert item.for_user and item.author == "d" and item.body == f"Meeting\nConfirmed date\n{URL}"
    assert not memo.human_ids(conn) and not slack_memo.reminder_ids(conn)
    with pytest.raises(ValueError):
        save(NEXT)
    mcp_server.call("memo", {"title": "Ordinary", "body": "Note"})
    assert len(memo.find(conn)) == 2


@pytest.mark.parametrize("bad", [{"kind": "approved"}, {"kind": "done"}, {"session": "worker"}, {"source": "claimed"},
                                {"slack_url": URL + "?next=1"}, {"until": "3h"}, {"slack_url": NEXT},
                                {"remind_at": "2030-12-30T16:00:00+09:00"}])
def test_untrusted_fields_and_sources(conn, bad, monkeypatch):
    monkeypatch.setattr(slack_memo, "_thread", lambda c, url: ("same", False))
    with conn:
        store.set_setting(conn, "slack_memos", "on")
    observe(conn)
    with pytest.raises(ValueError):
        save(**bad)
    assert not memo.find(conn)


def test_spoofed_watch_or_dispatcher_rejected(conn, monkeypatch):
    monkeypatch.setattr(slack_memo, "_thread", lambda c, url: ("same", False))
    with conn:
        store.set_setting(conn, "slack_memos", "on")
    observe(conn, sender="worker")
    with pytest.raises(ValueError):
        save()
    observe(conn)
    monkeypatch.setattr(mailbox, "sender_verified", lambda *args: False)
    with pytest.raises(ValueError):
        save()
    assert not memo.find(conn)


def test_update_cancel_replay_and_human_edit(conn, monkeypatch):
    monkeypatch.setattr(slack_memo, "_thread", lambda c, url: ("same", False))
    with conn:
        store.set_setting(conn, "slack_memos", "on")
    other = LATER.replace("C001", "C002")
    for link in (URL, NEXT, LATER, other):
        observe(conn, link)
    save()
    save(NEXT, previous_url=URL, title="Moved")
    save(URL)
    item, = memo.find(conn)
    assert item.body.startswith("Moved") and item.body.endswith(NEXT)
    with pytest.raises(ValueError):
        save(other, previous_url=NEXT)
    save(LATER, kind="done", previous_url=NEXT)
    save(URL)
    assert not memo.find(conn)
    assert len(memo.find(conn, include_done=True)) == 1
    save(other)
    mid = memo.find(conn)[0].id
    memo.edit(conn, mid, "Edited manually", origin="terminal")
    new = other[:-1] + "3"
    observe(conn, new)
    with pytest.raises(ValueError):
        save(new, previous_url=other)
    assert memo.get(conn, mid).body == "Edited manually"


@pytest.mark.parametrize("due", [
    "2030-01-01", "tomorrow", "2030-02-01T19:00", "2000-01-01T19:00Z",
    "2030-02-01T19:00+09:60", "2030-02-01T19:00:00-05:90", "2030-02-01T19:00+24:00",
])
def test_no_ambiguous_or_elapsed_reminder(conn, due, monkeypatch):
    monkeypatch.setattr(slack_memo, "_thread", lambda c, url: ("same", False))
    with conn:
        store.set_setting(conn, "slack_memos", "reminders")
        store.set_setting(conn, "reminders_enabled", "1")
    observe(conn)
    with pytest.raises(ValueError):
        save(remind_at=due)
    assert not memo.find(conn)


@pytest.mark.parametrize("local, utc", [
    ("2030-02-01T19:00+09:59", "2030-02-01T09:01Z"),
    ("2030-02-01T19:00:00-05:30", "2030-02-02T00:30Z"),
])
def test_valid_offset_preserves_deadline(conn, local, utc):
    with conn:
        store.set_setting(conn, "slack_memos", "reminders")
        store.set_setting(conn, "reminders_enabled", "1")
    assert slack_memo._deadline(conn, "pending", local, 0) == slack_memo._deadline(conn, "pending", utc, 0)


def test_digest_rejects_ignored_and_unclassified_items(conn, monkeypatch):
    monkeypatch.setattr(slack_memo, "_thread", lambda c, url: ("same", False))
    with conn:
        store.set_setting(conn, "slack_memos", "on")
        for link, kind in ((URL, "work"), (NEXT, "ignore"), (LATER, None)):
            conn.execute("INSERT INTO watch_news(event_key,url,content,received,category) VALUES (?,?,'',1,?)",
                         (link, link, kind))
    save(kind="note")
    for link in (NEXT, LATER):
        with pytest.raises(ValueError):
            save(link)
    assert len(memo.find(conn)) == 1


@pytest.mark.parametrize("reply_channel", [
    {"id": "C001", "is_private": False, "is_channel": True},
    {"id": "C002", "is_private": False, "is_channel": True},
    {"id": "C001", "is_private": True, "is_channel": True}, "C001", None,
])
def test_own_schedule_and_only_same_thread_can_change_it(conn, monkeypatch, reply_channel):
    import json
    from stoner.channels import keychain
    from stoner.channels.slack.app import SlackWeb

    monkeypatch.setattr(keychain, "get", lambda service: None)
    old = {"account": "T:U", "start": 1799999990, "until": 1799999999, "seen": {}, "threads": {}}
    with conn:
        store.set_setting(conn, "slack_memos", "on")
        conn.execute("INSERT INTO watcher_state VALUES ('slack',?)", (json.dumps(old),))

    def call(self, method, params=None):
        if method == "auth.test":
            return {"team_id": "T", "user_id": "U", "url": "https://example.slack.com/"}
        if method == "conversations.replies":
            return {"messages": [{"ts": "1800000000.000001", "user": "other",
                                  "channel": reply_channel}]}
        hits = []
        if params["query"].startswith("from:me"):
            hits = [{"channel": {"id": "C001", "is_private": False, "is_channel": True}, "user": "U", "ts": "1800000000.000000", "text": "private"}]
        if params["query"].startswith("<@U>"):
            hits = [{"channel": {"id": "C001", "is_private": False, "is_channel": True}, "user": "other", "ts": "1800000000.000002"}]
        return {"messages": {"matches": hits}}

    monkeypatch.setattr(SlackWeb, "call", call)
    watcher.poll(conn, "slack", 1800000001, 10)
    assert "private" not in conn.execute("SELECT snapshot FROM watcher_state WHERE source='slack'").fetchone()[0]
    save()
    with pytest.raises(ValueError):
        save(LATER, kind="done", previous_url=URL)
    if reply_channel != {"id": "C001", "is_private": False, "is_channel": True}:
        with pytest.raises(ValueError):
            save(NEXT, previous_url=URL, title="Moved")
        assert memo.find(conn)[0].body.startswith("Meeting")
        return
    save(NEXT, previous_url=URL, title="Moved")
    assert memo.find(conn)[0].body.startswith("Moved")


@pytest.mark.parametrize("query", ["<@U>", "from:me", "to:me"])
@pytest.mark.parametrize("attrs", [
    {"id": "D001"}, {"id": "G001"}, {"is_private": True}, {"is_private": 0},
    {"is_private": None}, {"is_im": True}, {"is_mpim": True}, {"is_group": True},
    {"is_channel": False}, {},
])
def test_public_channel_required(conn, monkeypatch, query, attrs):
    import json
    from stoner.channels import keychain
    from stoner.channels.slack.app import SlackWeb

    monkeypatch.setattr(keychain, "get", lambda service: None)
    # search.messages supplies is_mpim and is_private but may omit is_channel.
    channel = {"id": "C001", "is_private": False, "is_mpim": False, "name": "general", **attrs}
    old = {"account": "T:U", "start": 1799999990, "until": 1799999999, "seen": {}, "threads": {}}
    with conn:
        store.set_setting(conn, "slack_memos", "on")
        conn.execute("INSERT INTO watcher_state VALUES ('slack',?)", (json.dumps(old),))

    def call(self, method, params=None):
        if method == "auth.test":
            return {"team_id": "T", "user_id": "U", "url": "https://example.slack.com/"}
        if method == "conversations.replies":
            return {"messages": []}
        msg = {"channel": channel, "user": "U" if query == "from:me" else "other", "ts": "1800000000.000000"}
        return {"messages": {"matches": [msg] if params["query"].startswith(query) else []}}

    monkeypatch.setattr(SlackWeb, "call", call)
    watcher.poll(conn, "slack", 1800000001, 10)
    link = URL.replace("C001", channel["id"])
    if not attrs and query != "to:me":
        save(link)
        assert len(memo.find(conn)) == 1
    else:
        with pytest.raises(ValueError):
            save(link)
        assert not memo.find(conn)


def test_event_digest_and_legacy_proof_cannot_establish_visibility(conn):
    import hashlib
    import json
    observe(conn)
    with conn:
        store.set_setting(conn, "slack_memos", "on")
        conn.execute("INSERT INTO watch_news(event_key,url,content,received,category) VALUES (?,?,'',1,'work')", (URL, URL))
        old = {"memo_threads": {hashlib.sha256(URL.encode()).hexdigest(): [time.time(), "old", True]}}
        conn.execute("INSERT INTO watcher_state VALUES ('slack',?)", (json.dumps(old),))
    with pytest.raises(ValueError):
        save()
    assert not memo.find(conn)
