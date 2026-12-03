from dataclasses import replace
from queue import Queue
from types import SimpleNamespace
import sys

import pytest

from stoner import adapters, agents, codex_telegram, ingress, store
from stoner.channels import Inbound
from stoner.codex_telegram import Approvals

from .test_codex_telegram import Bot, CWD, approval
from .test_ingress import FakeChannel
from .test_ingress import conn as conn


class SharedBot(Bot, FakeChannel):
    def __init__(self):
        Bot.__init__(self)
        FakeChannel.__init__(self)
        self.polls = 0

    def receive(self, cursor, timeout):
        self.polls += 1
        return super().receive(cursor, timeout)


def test_ingress_sends_only_bound_clicks_and_keeps_dispatcher_input(conn):
    ch = SharedBot()
    approvals = Approvals(ch, "11", CWD, lambda _: pytest.fail("unexpected response"))
    relay = codex_telegram.ListenerCallbacks("11")
    with conn:
        store.set_setting(conn, "telegram_allowed_users", "11")
        store.set_setting(conn, "telegram_chat", "11")
    approvals.offer(approval(), "thread", "turn")
    card = ch.callback()
    events = Queue()
    question = Inbound("telegram", "11:52", "11", "11", "Owner",
                       "Check the worker status", None, False, True)
    ch.queue = [question, replace(card, thread_ref="99"), replace(card, author_id="99"),
                replace(card, forwarded=True), replace(card, peer=True),
                replace(card, reply_by_bot=False), card]
    with relay.register(events) as cards:
        cards.bind(card.text.split(':')[1])
        (_, routed), = ingress.step(conn, ch, 0, codex_callbacks=relay)
    assert events.get_nowait() == ("click", card)
    assert events.empty()
    assert ch.polls == 1
    assert conn.execute(
        "SELECT to_type, to_value FROM message WHERE id=?", (routed.message_id,),
    ).fetchone() == ("role", "dispatcher")
    assert ingress.get_cursor(conn, "telegram") == "7"
    assert conn.execute("SELECT COUNT(*) FROM inbound").fetchone() == (1,)


def test_listener_routes_by_card_owner_and_forgets_closed_connections():
    ch = SharedBot()
    approvals = Approvals(ch, "11", CWD, lambda _: None)
    relay = codex_telegram.ListenerCallbacks("11")
    approvals.offer(approval(), "thread", "turn")
    approvals.offer(approval(1), "thread", "turn")
    first, second = ch.callback(card=0), ch.callback(card=1)
    first_token = first.text.split(":")[1]
    second_token = second.text.split(":")[1]
    left, right = Queue(), Queue()
    with relay.register(left, resume_thread="existing") as left_cards:
        left_cards.bind(first_token)
        with pytest.raises(codex_telegram.ApprovalError, match="already owned"):
            with relay.register(Queue(), resume_thread="existing"):
                pytest.fail("duplicate thread ownership")
        with relay.register(right) as right_cards:
            right_cards.bind(second_token)
            assert relay.route(second)
            assert right.get_nowait() == ("click", second)
            assert left.empty()
            assert relay.route(first)
            assert left.get_nowait() == ("click", first)
        assert relay.route(second)
        assert right.empty()
        relay.close()
        assert relay.route(first)
    assert left.get_nowait()[0] == "closed"
    assert left.empty()


@pytest.mark.parametrize("same_bot", [True, False])
def test_opt_in_cli_uses_only_the_configured_shared_bot(monkeypatch, same_bot):
    calls = []
    token = "1234:" + "A" * 34
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(codex_telegram.userrun, "env_override", lambda: None)
    monkeypatch.setattr(codex_telegram.bot, "system_ca", lambda: True)
    monkeypatch.setattr(adapters, "codex_cli", lambda: "/installed/bin/codex")
    monkeypatch.setattr(codex_telegram.getpass, "getpass", lambda _: token)
    monkeypatch.setattr(codex_telegram.bot, "token", lambda: token if same_bot else "1234:" + "B" * 34)
    monkeypatch.setattr(codex_telegram, "check_telegram_chat", lambda _channel, user: calls.append(user))

    def listen(channel, *, channel_client, codex_callbacks, start_codex_worker):
        assert channel == channel_client.name == "telegram"
        assert isinstance(codex_callbacks, codex_telegram.ListenerCallbacks)
        start_codex_worker()

    monkeypatch.setattr(ingress, "run", listen)
    monkeypatch.setattr(codex_telegram, "_run_process",
                        lambda *_args, **kwargs: calls.append(kwargs["listener_callbacks"]))
    args = SimpleNamespace(telegram_user="11", prompt="Task", plan=False, shared_listen=True)
    if same_bot:
        codex_telegram.main(args)
        assert calls[0] == "11"
        assert isinstance(calls[1], codex_telegram.ListenerCallbacks)
    else:
        with pytest.raises(SystemExit, match="existing Stoner Telegram bot token"):
            codex_telegram.main(args)
        assert calls == []


@pytest.mark.parametrize("allowed, configured_chat", [("99", "11"), ("11,99", "99")])
def test_revoked_listener_user_cannot_deliver_pending_callback(conn, allowed, configured_chat):
    ch = SharedBot()
    relay = codex_telegram.ListenerCallbacks("11")
    approvals = Approvals(ch, "11", CWD, lambda _: pytest.fail("unexpected response"))
    approvals.offer(approval(), "thread", "turn")
    card = ch.callback()
    ch.queue = [card]
    with conn:
        store.set_setting(conn, "telegram_allowed_users", allowed)
        store.set_setting(conn, "telegram_chat", configured_chat)
    events = Queue()
    with relay.register(events) as cards:
        cards.bind(card.text.split(":")[1])
        assert ingress.step(conn, ch, 0, codex_callbacks=relay) == []
    assert events.get_nowait()[0] == "closed"
    assert events.empty()


def test_shared_listener_rejects_a_different_configured_dm(conn):
    ch = SharedBot()
    with conn:
        store.set_setting(conn, "telegram_allowed_users", "11,22")
        store.set_setting(conn, "telegram_chat", "22")
    with pytest.raises(SystemExit, match="configured Telegram private chat"):
        ingress.run("telegram", channel_client=ch,
                    codex_callbacks=codex_telegram.ListenerCallbacks("11"),
                    start_codex_worker=lambda: pytest.fail("unexpected launch"))
    assert ch.polls == 0


def test_one_poller_routes_same_rpc_id_to_new_and_resumed_workers(tmp_path, conn, monkeypatch):
    import threading

    script = tmp_path / "fake-codex"
    script.write_text(f"#!{sys.executable}\n" + """
import json
from pathlib import Path
import sys

def read():
    return json.loads(sys.stdin.readline())

def send(**frame):
    print(json.dumps(frame), flush=True)

send(id=read()["id"], result={})
read()
cwd = str(Path.cwd())
request = read()
existing = Path.cwd().name == "saved"
thread = "existing" if existing else "new-thread"
if existing:
    assert request["method"] == "thread/resume"
    assert request["params"] == {"threadId": thread}
else:
    assert request["method"] == "thread/start"
    assert request["params"] == {"cwd": cwd, "ephemeral": False}
send(id=request["id"], result={"thread": {"id": thread, "status": {"type": "idle"}}, "cwd": cwd,
                              "sandbox": {"type": "readOnly"}, "approvalPolicy": "on-request",
                              "approvalsReviewer": "user"})
turn = read()
assert turn["params"]["threadId"] == thread
Path("handoff").write_text(turn["params"]["input"][0]["text"])
send(id=turn["id"], result={"turn": {"id": "turn"}})
send(id=42, method="item/commandExecution/requestApproval",
     params={"kind": "command", "threadId": thread, "turnId": "turn", "itemId": "item",
             "environmentId": "local", "cwd": cwd, "command": "/usr/bin/true"})
decision = read()
Path("response").write_text(json.dumps(decision))
send(method="item/completed", params={"threadId": thread, "turnId": "turn",
     "item": {"id": "item", "type": "commandExecution", "status": "declined" if existing else "completed"}})
send(method="turn/completed", params={"threadId": thread, "turn": {"id": "turn", "status": "completed"}})
""")
    script.chmod(0o700)
    fresh, saved = tmp_path / "fresh", tmp_path / "saved"
    fresh.mkdir()
    saved.mkdir()
    both_posted = threading.Event()
    worker_done = threading.Event()
    failures = []
    listener_thread = threading.get_ident()

    class OnePoller(SharedBot):
        card_lock = threading.Lock()

        def send_buttons(self, *args, **kwargs):
            with self.card_lock:
                result = super().send_buttons(*args, **kwargs)
                if len(self.cards) == 2:
                    both_posted.set()
                return result

        def receive(self, cursor, timeout):
            assert threading.get_ident() == listener_thread
            if self.polls:
                assert worker_done.wait(3)
                raise KeyboardInterrupt
            assert both_posted.wait(3)
            saved_index = next(i for i, (_, text, _) in enumerate(self.cards) if str(saved) in text)
            accept = self.callback(card=1 - saved_index)
            decline = self.callback(card=saved_index, choice=1)
            self.queue.extend([
                Inbound("telegram", "11:52", "11", "11", "Owner", "Dispatcher text", None, False, True),
                replace(accept, author_id="99"), replace(accept, reply_to_ext=decline.reply_to_ext),
                decline, accept, decline, accept,
            ])
            return super().receive(cursor, timeout)

    ch = OnePoller()
    relay = codex_telegram.ListenerCallbacks("11")
    with conn:
        store.set_setting(conn, "telegram_allowed_users", "11")
        store.set_setting(conn, "telegram_chat", "11")
    monkeypatch.setattr(ingress, "keep_awake", lambda: None)
    monkeypatch.setattr(ingress, "_manage_loop", lambda *_: None)
    monkeypatch.setattr(agents, "live_sessions", lambda: agents.LiveSessions({}, {"codex"}))

    def run(cwd, prompt, resume_thread=None):
        try:
            codex_telegram._run_process(
                str(script), ch, "11", str(cwd.resolve()), prompt,
                listener_callbacks=relay, resume_thread=resume_thread,
            )
        except Exception as exc:
            failures.append(exc)

    def start():
        peer = threading.Thread(target=run, args=(saved, "Existing handoff", "existing"))
        peer.start()
        try:
            run(fresh, "New handoff")
        finally:
            peer.join()
            worker_done.set()

    ingress.run("telegram", channel_client=ch, codex_callbacks=relay, start_codex_worker=start)
    assert failures == []
    assert ch.polls == 1
    assert relay.closed
    assert (fresh / "response").read_text() == '{"id": 42, "result": {"decision": "accept"}}'
    assert (saved / "response").read_text() == '{"id": 42, "result": {"decision": "decline"}}'
    assert (fresh / "handoff").read_text() == "New handoff"
    assert (saved / "handoff").read_text() == "Existing handoff"
    assert conn.execute(
        "SELECT to_type, to_value FROM message WHERE body='Dispatcher text'",
    ).fetchone() == ("role", "dispatcher")



def test_shared_cli_keeps_existing_resume_route_if_restore_fails(tmp_path, monkeypatch, capsys):
    token = "1234:" + "A" * 34
    saved = "11111111-2222-3333-4444-555555555555"
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(codex_telegram.userrun, "env_override", lambda: None)
    monkeypatch.setattr(codex_telegram.bot, "system_ca", lambda: True)
    monkeypatch.setattr(adapters, "codex_cli", lambda: "/installed/bin/codex")
    monkeypatch.setattr(codex_telegram.getpass, "getpass", lambda _: token)
    monkeypatch.setattr(codex_telegram.bot, "token", lambda: token)
    monkeypatch.setattr(codex_telegram, "check_telegram_chat", lambda *_: None)
    monkeypatch.setattr(ingress, "run", lambda *_, **kw: kw["start_codex_worker"]())
    calls = {}

    def run_process(_exe, _channel, _user, cwd, prompt, *, resume_thread, listener_callbacks, plan):
        calls[cwd] = prompt, resume_thread, listener_callbacks
        if resume_thread is not None:
            raise codex_telegram.ResumeUnavailable("Saved thread missing")

    monkeypatch.setattr(codex_telegram, "_run_process", run_process)
    monkeypatch.setattr(codex_telegram.subprocess, "Popen", lambda *_: pytest.fail("unexpected native launch"))
    codex_telegram.main(SimpleNamespace(
        telegram_user="11", prompt="Existing handoff", plan=False, shared_listen=True,
        resume_thread=saved, peer=(str(tmp_path), "new", "New handoff"),
    ))
    assert calls[str(tmp_path.resolve())][:2] == ("New handoff", None)
    assert len(calls) == 2
    relay = calls.pop(str(tmp_path.resolve()))[2]
    assert next(iter(calls.values())) == ("Existing handoff", saved, relay)
    assert f"No new turn was submitted. To return to the local UI, run codex resume {saved}" in capsys.readouterr().err
