"""Proof that a single ingress poll can carry dispatcher text and App Server clicks."""

from dataclasses import replace

from stoner import ingress, store
from stoner.channels import Inbound
from stoner.codex_telegram import Approvals

from .test_codex_telegram import Bot, CWD, approval
from .test_ingress import FakeChannel
from .test_ingress import conn as conn  # use the regular isolated listener fixture


class SharedBotProbe(Bot, FakeChannel):
    """Mock the future handoff to a registered worker without adding a poller."""

    def __init__(self, send):
        Bot.__init__(self)
        FakeChannel.__init__(self)
        self.polls = 0
        self.worker = Approvals(self, "11", CWD, send)

    def receive(self, cursor, timeout):
        self.polls += 1
        updates, cursor = super().receive(cursor, timeout)
        regular = []
        for update in updates:
            if not update.callback_id or not update.text.startswith(("cas:", "cqi:")):
                regular.append(update)
            elif not update.peer and not update.forwarded:
                self.worker.click(update)
        return regular, cursor


def test_same_dm_keeps_dispatcher_inbox_and_routes_exact_app_server_callback(conn):
    sent = []
    channel = SharedBotProbe(sent.append)
    with conn:
        store.set_setting(conn, "telegram_allowed_users", "11")
    channel.worker.offer(approval(), "thread", "turn")
    card = channel.callback()
    question = Inbound("telegram", "11:52", "11", "11", "Owner",
                       "Check the worker status", None, False, True)
    channel.queue.extend([
        question,
        replace(card, author_id="99"),
        replace(card, thread_ref="99"),
        replace(card, reply_to_ext="11:99"),
        replace(card, forwarded=True),
        card,
        card,
    ])
    (_, routed), = ingress.step(conn, channel, 0)
    assert channel.polls == 1
    assert routed.status == "routed"
    assert conn.execute(
        "SELECT to_type, to_value, body FROM message WHERE id=?", (routed.message_id,),
    ).fetchone() == ("role", "dispatcher", "Check the worker status")
    assert channel.sent[0][0] == "11"
    assert sent == [{"id": 0, "result": {"decision": "accept"}}]
    assert conn.execute("SELECT COUNT(*) FROM inbound").fetchone() == (1,)
    assert ingress.get_cursor(conn, "telegram") == "7"

    channel.worker.close()
    channel.worker = Approvals(channel, "11", CWD, sent.append)
    channel.worker.offer(approval(), "thread", "turn")
    channel.queue.append(card)
    assert ingress.step(conn, channel, 0) == []
    assert sent == [{"id": 0, "result": {"decision": "accept"}}]
