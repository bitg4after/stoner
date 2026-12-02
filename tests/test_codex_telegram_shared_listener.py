from dataclasses import replace
from queue import Queue
from types import SimpleNamespace
import sys

import pytest

from stoner import adapters, codex_telegram, ingress, store
from stoner.channels import Inbound
from stoner.codex_telegram import Approvals

from .test_codex_telegram import Bot, CWD, approval
from .test_ingress import FakeChannel, conn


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
    approvals.offer(approval(), "thread", "turn")
    card = ch.callback()
    events = Queue()
    question = Inbound("telegram", "11:52", "11", "11", "Owner",
                       "Check the worker status", None, False, True)
    ch.queue = [question, replace(card, thread_ref="99"), replace(card, author_id="99"),
                replace(card, forwarded=True), replace(card, peer=True),
                replace(card, reply_by_bot=False), card]
    with relay.register(events):
        (_, routed), = ingress.step(conn, ch, 0, codex_callbacks=relay)
    assert events.get_nowait() == ("click", card)
    assert events.empty()
    assert ch.polls == 1
    assert conn.execute(
        "SELECT to_type, to_value FROM message WHERE id=?", (routed.message_id,),
    ).fetchone() == ("role", "dispatcher")
    assert ingress.get_cursor(conn, "telegram") == "7"
    assert conn.execute("SELECT COUNT(*) FROM inbound").fetchone() == (1,)


def test_listener_rejects_second_registration_and_discards_cards_on_close():
    ch = SharedBot()
    approvals = Approvals(ch, "11", CWD, lambda _: None)
    relay = codex_telegram.ListenerCallbacks("11")
    approvals.offer(approval(), "thread", "turn")
    card = ch.callback()
    events = Queue()
    with relay.register(events):
        with pytest.raises(codex_telegram.ApprovalError, match="already registered"):
            with relay.register(Queue()):
                pytest.fail("second worker registered")
        relay.close()
        assert relay.route(card)
    assert events.get_nowait()[0] == "closed"
    assert events.empty()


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


def test_revoked_listener_user_cannot_deliver_pending_callback(conn):
    ch = SharedBot()
    relay = codex_telegram.ListenerCallbacks("11")
    approvals = Approvals(ch, "11", CWD, lambda _: pytest.fail("unexpected response"))
    approvals.offer(approval(), "thread", "turn")
    ch.queue = [ch.callback()]
    events = Queue()
    with relay.register(events):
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


def test_shared_listener_runs_one_poller_and_routes_stdio_approval(tmp_path, conn, monkeypatch):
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
send(id=read()["id"], result={"thread": {"id": "thread"}, "cwd": cwd,
                             "sandbox": {"type": "readOnly"}, "approvalPolicy": "on-request",
                             "approvalsReviewer": "user"})
send(id=read()["id"], result={"turn": {"id": "turn"}})
send(id=42, method="item/commandExecution/requestApproval",
     params={"kind": "command", "threadId": "thread", "turnId": "turn", "itemId": "item",
             "environmentId": "local", "cwd": cwd, "command": "/usr/bin/true"})
Path("response").write_text(json.dumps(read()))
send(method="item/completed", params={"threadId": "thread", "turnId": "turn",
     "item": {"id": "item", "type": "commandExecution", "status": "completed"}})
send(method="turn/completed", params={"threadId": "thread", "turn": {"id": "turn", "status": "completed"}})
""")
    script.chmod(0o700)
    card_posted = threading.Event()
    worker_done = threading.Event()
    failures = []
    listener_thread = threading.get_ident()

    class OnePoller(SharedBot):
        def send_buttons(self, *args, **kwargs):
            result = super().send_buttons(*args, **kwargs)
            card_posted.set()
            return result

        def receive(self, cursor, timeout):
            assert threading.get_ident() == listener_thread
            if self.polls:
                assert worker_done.wait(3)
                raise KeyboardInterrupt
            assert card_posted.wait(3)
            card = self.callback()
            self.queue.extend([
                Inbound("telegram", "11:52", "11", "11", "Owner", "Dispatcher text", None, False, True),
                replace(card, author_id="99"), card, card,
            ])
            return super().receive(cursor, timeout)

    ch = OnePoller()
    relay = codex_telegram.ListenerCallbacks("11")
    with conn:
        store.set_setting(conn, "telegram_allowed_users", "11")
        store.set_setting(conn, "telegram_chat", "11")
    monkeypatch.setattr(ingress, "keep_awake", lambda: None)
    monkeypatch.setattr(ingress, "_manage_loop", lambda *_: None)

    def start():
        try:
            codex_telegram._run_process(
                str(script), ch, "11", str(tmp_path.resolve()), "Task", listener_callbacks=relay,
            )
        except Exception as exc:
            failures.append(exc)
        finally:
            worker_done.set()

    ingress.run("telegram", channel_client=ch, codex_callbacks=relay, start_codex_worker=start)
    assert failures == []
    assert ch.polls == 1
    assert relay.closed
    assert (tmp_path / "response").read_text() == '{"id": 42, "result": {"decision": "accept"}}'
    assert conn.execute(
        "SELECT to_type, to_value FROM message WHERE body='Dispatcher text'",
    ).fetchone() == ("role", "dispatcher")
