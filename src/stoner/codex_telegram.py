"""Run one Codex App Server turn with Telegram approvals and choice questions.

M2b (docs/design/m2.md): `Approvals` also produces redacted approval events (`publish`) for the display-only ledger
in approval.py. `self.pending` stays the only authority; an event is published after the source acted (card posted,
answer sent to the App Server, refusal sent) and before the card shows a decision. Questions and requests declined
without a card publish nothing. A failing publisher never blocks the answer to Codex.
"""

from dataclasses import dataclass, replace
import getpass
import json
from pathlib import Path
from queue import Empty, Queue
import re
import secrets
import shutil
import subprocess
import sys
from threading import Event, Thread
from time import monotonic, time as wall_time
from unicodedata import normalize
import warnings

from stoner import approval, guard, remote, runask, userrun
from stoner.channels import ChannelError, TokenConflict, redact
from stoner.channels.telegram import bot

APPROVAL = "item/commandExecution/requestApproval"
QUESTION = "item/tool/requestUserInput"
TTL = 120
# While a card is open the wait wakes at least this often, so a wall-clock deadline that passed during Mac sleep
# (the monotonic clock stops) closes the card within seconds of waking (#143 review).
WALL_POLL = 5
MAX_CARDS = 5
# Ledger events kept for retry after a failed write (a turn shows at most a few cards; this only bounds memory)
MAX_BACKLOG = 200
# The client cannot show or grant these request types as ordinary shell commands.
OTHER_APPROVAL = {
    "item/fileChange/requestApproval": {"decision": "decline"},
    "item/permissions/requestApproval": {"permissions": {}},
}


class ApprovalError(OSError):
    """An operator-facing error with no raw service text or credentials."""


def check_telegram_chat(channel, user):
    try:
        private = channel.is_private_chat(user)
    except ChannelError as exc:
        status = re.match(r"telegram getChat: HTTP (\d{3})(?: |$)", str(exc))
        status = status[1] if status else None
        if status in ("401", "404"):
            raise ApprovalError("Telegram rejected this bot token. Check the dedicated bot token in BotFather.") from None
        if status in ("400", "403"):
            raise ApprovalError("Telegram could not reach this user ID. Open the dedicated bot's private chat and press Start.") from None
        raise ApprovalError("Telegram chat check failed. Check the network and dedicated bot setup.") from None
    if not private:
        raise ApprovalError("This user ID does not identify the bot's private chat.")


def operator_note(message):
    print(message, file=sys.stderr, flush=True)


@dataclass(frozen=True)
class Card:
    request_id: str | int
    message_id: str
    text: str
    buttons: str
    deadline: float
    negative: str | None
    item_id: str
    question_id: str | None = None
    labels: tuple[str, ...] = ()
    # M2b ledger event base (approval cards only): IDs, redacted subject/scope and wall-clock times. Never the token.
    ledger: dict | None = None
    decision: str | None = None  # the answer sent to the App Server, once responded
    # Wall-clock deadline, the ledger's expires_at. The card closes at whichever deadline comes first.
    wall_deadline: float | None = None


COMMAND_RESULTS = {
    "completed": "✅ Command completed",
    "failed": "❌ Command failed",
    "declined": "🚫 Command declined",
}


def negative_decision(choices):
    if choices is None or (isinstance(choices, list) and "decline" in choices):
        return "decline"
    if isinstance(choices, list) and "cancel" in choices:
        return "cancel"
    return None


def _question_stop(reason):
    # A server-request error can be interpreted as an empty answer by Codex.
    return ApprovalError(
        f"{reason} Stopped this turn. Review the prompt and start a new turn in interactive Codex."
    )


def question_text(value, limit, *, optional=False):
    return (
        isinstance(value, str) and len(value) <= limit
        and (optional or bool(value.strip()))
        and all(char.isprintable() for char in value)
        and not runask.has_secret(value) and redact(value) == value
    )


def question_preview(params, thread, turn):
    if not isinstance(params, dict) or not turn or (params.get("threadId"), params.get("turnId")) != (thread, turn):
        return None
    if params.get("isBlocking") is not True or params.get("autoResolutionMs") is not None:
        return None
    if not isinstance(params.get("itemId"), str) or not params["itemId"]:
        return None
    questions = params.get("questions")
    if not isinstance(questions, list) or len(questions) != 1 or not isinstance(questions[0], dict):
        return None
    question = questions[0]
    header, text, question_id = (question.get(key) for key in ("header", "question", "id"))
    other = question.get("isOther", False)
    if question.get("isSecret", False) is not False or type(other) is not bool:
        return None
    if not isinstance(question_id, str) or not question_id or len(question_id) > 128:
        return None
    if not question_text(header, 80) or not question_text(text, 700):
        return None
    options = question.get("options")
    if not isinstance(options, list) or not 2 <= len(options) <= 3:
        return None
    lines = [f"Codex question (expires in {TTL // 60} min)", header, text, ""]
    labels = []
    for index, option in enumerate(options, start=1):
        if not isinstance(option, dict):
            return None
        label, description = option.get("label"), option.get("description")
        if not question_text(label, 64) or not question_text(description, 300, optional=True):
            return None
        lines.append(f"{index}. {label}" + (f" — {description}" if description else ""))
        labels.append(label)
    if len({normalize("NFKC", label).strip().casefold() for label in labels}) != len(labels):
        return None
    if other:
        lines.extend(("", "Free-text answers are available in interactive Codex."))
    return question_id, "\n".join(lines), tuple(labels)


def checked_thread(result, cwd):
    """Both clients require a sandbox, user review, and the exact requested folder."""
    thread, sandbox = result.get("thread"), result.get("sandbox")
    tid = thread.get("id") if isinstance(thread, dict) else None
    if (not isinstance(tid, str) or not tid or result.get("cwd") != cwd
            or not isinstance(sandbox, dict) or sandbox.get("type") not in ("workspaceWrite", "readOnly")
            or not result.get("approvalPolicy") or result["approvalPolicy"] == "never"
            or result.get("approvalsReviewer") != "user"):
        raise ApprovalError("App Server requires a sandboxed thread with user approvals.")
    return tid


def command_preview(request, thread, turn, cwd):
    params = request.get("params")
    if request.get("method") != APPROVAL or not isinstance(params, dict):
        return None
    if not turn or (params.get("threadId"), params.get("turnId")) != (thread, turn):
        return None
    if params.get("kind") != "command" or not isinstance(params.get("itemId"), str) or not params["itemId"]:
        return None
    if params.get("environmentId") != "local" or params.get("cwd") != cwd:
        return None
    if any(params.get(key) is not None for key in (
        "approvalId", "networkApprovalContext", "additionalPermissions", "proposedNetworkPolicyAmendments",
    )):
        return None
    command = params.get("command")
    if not isinstance(command, str) or not command.strip() or len(command) > bot.CHUNK:
        return None
    data = {"command": command}
    if (runask.has_secret(command) or redact(cwd) != cwd
            or remote.classify("Bash", data, cwd, ()) or guard.self_protect("Bash", data, cwd)):
        return None
    # JSON quoting preserves spaces and exposes newlines, bidi controls, and invisible characters.
    text = f"Codex command approval (expires in {TTL // 60} min)\nDirectory: {json.dumps(cwd)}\nCommand: {json.dumps(command)}"
    return text if len(text) <= bot.CHUNK else None


class Approvals:
    """Route authenticated callbacks on one private App Server connection."""

    def __init__(self, channel, user, cwd, send, clock=monotonic, note=lambda _: None, publish=None, scope_key=None,
                 publish_final=None, wall=wall_time):
        self.channel = channel
        self.user = user
        self.cwd = cwd
        self.send = send
        self.clock = clock
        self.wall = wall
        self.note = note
        self.publish = publish
        # close() drains what is still queued with this one (a longer lock wait: the turn is over), else publish
        self.publish_final = publish_final
        # Key for the ledger's target digest (approval.scope_key: per install). Without one, a key for this
        # connection only: still unguessable, not comparable across runs, and marked ephemeral so nothing groups it.
        self.scope_ephemeral = scope_key is None
        self.scope_key = scope_key or secrets.token_bytes(32)
        # Producer instance: a replacement connection reuses App Server request IDs, so ledger items key on it too.
        self.instance = secrets.token_hex(8)
        self._publish_failed = False
        # Events a failed write left behind, oldest first. Retried in order before the next event and at close(),
        # so a skipped decision is not lost (sync would otherwise show an answered card as expired).
        self.backlog: list[dict] = []
        # events: published; deferred: not written on their own call (queued); failed_writes: failed attempts;
        # dropped: never written (queue overflow or still queued at close). Written late = deferred - dropped.
        self.ledger_stats = {"events": 0, "deferred": 0, "failed_writes": 0, "dropped": 0}
        self.pending: dict[str, Card] = {}
        self.responded: dict[str | int, Card] = {}
        self.seen: set[str | int] = set()

    def _ledger_base(self, request_id, thread, turn, command, wall_deadline):
        # wall clock: the ledger is compared with time.time(); the card closes at this same wall deadline too
        shown = wall_deadline - TTL
        return {"source_kind": "codex", "source_id": f"{self.instance}:{thread}:{turn}:{request_id}",
                "subject": "command",
                "scope": approval.scope_digest(self.scope_key, self.cwd, command, ephemeral=self.scope_ephemeral),
                "risk": None, "requested_by": thread, "created_at": shown, "shown_at": shown,
                "expires_at": wall_deadline}

    def _expired(self, card) -> bool:
        """Past either deadline. The monotonic one stops during Mac sleep; the wall one (the ledger's) does not."""
        return self.clock() >= card.deadline or (card.wall_deadline is not None and self.wall() >= card.wall_deadline)

    def _publish(self, card, state, *, decided=False):
        """Shadow write of one transition. Display only: any failure is swallowed and never blocks the source."""
        if self.publish is None or card.ledger is None:
            return
        at = wall_time()
        event = {**card.ledger, "event_id": f"{card.ledger['source_id']}#{state}", "state": state, "at": at,
                 "decided_at": at if decided else None,
                 "actor_ref": f"telegram:{self.user}" if decided else None,
                 "receipt_ref": card.message_id if decided else None}
        self.ledger_stats["events"] += 1
        if len(self.backlog) >= MAX_BACKLOG:
            self.backlog.pop(0)
            self.ledger_stats["dropped"] += 1
        self.backlog.append(event)
        self._drain(self.publish)
        if self.backlog:  # this event (and any queued before it) waits for the next chance
            self.ledger_stats["deferred"] += 1

    def _drain(self, publish):
        """Write queued events in order; stop at the first failure and keep the rest for the next chance."""
        while self.backlog:
            event = self.backlog[0]
            try:
                publish(event)
            except Exception:  # noqa: BLE001 — the ledger is a shadow; the answer to Codex already went out
                self.ledger_stats["failed_writes"] += 1
                if not self._publish_failed:
                    self._publish_failed = True
                    self.note("Approval ledger write failed. Telegram approvals continue; `stoner approval` may lag.")
                return
            self.backlog.pop(0)

    def flush_ledger(self):
        """End of the turn: one last drain with publish_final. Whatever is still queued counts as dropped."""
        if self.publish is not None and self.backlog:
            self._drain(self.publish_final or self.publish)
        self.ledger_stats["dropped"] += len(self.backlog)
        self.backlog.clear()

    def offer(self, request, thread, turn):
        request_id = request["id"]
        if type(request_id) not in (int, str) or request_id in self.seen:
            return
        self.seen.add(request_id)
        text = self._preview(request, thread, turn)
        params = request.get("params")
        choices = params.get("availableDecisions") if isinstance(params, dict) else None
        negative = negative_decision(choices)
        can_accept = choices is None or (isinstance(choices, list) and "accept" in choices)
        if text is None or negative is None or not can_accept or len(self.pending) >= MAX_CARDS:
            self.note("Codex approval request declined without a Telegram card. The request was out of scope or the queue is full.")
            self._decline(request)
            return
        token = secrets.token_urlsafe(18)
        buttons = [[("Allow once", f"cas:{token}:accept"), (negative.capitalize(), f"cas:{token}:{negative}")]]
        posted = self._post(text, buttons)
        if posted is None:
            self.note("Telegram could not deliver the approval card. Codex was sent a refusal.")
            self._answer(request_id, negative)
            return
        message_id, deadline, wall_deadline = posted
        card = Card(request_id, message_id, text, userrun.markup_of(buttons), deadline, negative, params["itemId"],
                    ledger=self._ledger_base(request_id, thread, turn, params["command"], wall_deadline),
                    wall_deadline=wall_deadline)
        self.pending[token] = card
        self._publish(card, "presented")
        self.note("Telegram approval card sent. Check the dedicated bot chat.")

    def _post(self, text, buttons):
        deadline, wall_deadline = self.clock() + TTL, self.wall() + TTL
        try:
            message_id = self.channel.send_buttons(self.user, text, buttons, plain_text=True)
        except ChannelError:
            return None
        if message_id and re.fullmatch(rf"{self.user}:\d+", message_id):
            return message_id, deadline, wall_deadline
        return None

    def offer_question(self, request, thread, turn):
        request_id = request["id"]
        if type(request_id) not in (int, str) or request_id in self.seen:
            return
        self.seen.add(request_id)
        params = request.get("params")
        preview = question_preview(params, thread, turn) if request.get("method") == QUESTION else None
        if preview is None:
            raise _question_stop("Telegram does not support this Codex question.")
        if len(self.pending) >= MAX_CARDS:
            raise _question_stop("The Telegram card queue is full.")
        question_id, text, labels = preview
        token = secrets.token_urlsafe(18)
        buttons = [[(str(index + 1), f"cqi:{token}:{index}") for index, _ in enumerate(labels)]]
        posted = self._post(text, buttons)
        if posted is None:
            raise _question_stop("Telegram could not deliver the question card.")
        message_id, deadline, wall_deadline = posted
        self.pending[token] = Card(
            request_id, message_id, text, userrun.markup_of(buttons), deadline,
            None, params["itemId"], question_id, labels, wall_deadline=wall_deadline,
        )
        self.note("Telegram question card sent. Check the dedicated bot chat.")

    def _preview(self, request, thread, turn):
        return command_preview(request, thread, turn, self.cwd)

    def _decline(self, request):
        params = request.get("params")
        choices = params.get("availableDecisions") if isinstance(params, dict) else None
        if negative := negative_decision(choices):
            self._answer(request["id"], negative)
        else:
            self.send({"id": request["id"], "error": {"code": -32602, "message": "No supported negative decision"}})

    def _answer(self, request_id, decision):
        self.send({"id": request_id, "result": {"decision": decision}})

    def click(self, inbound):
        parts = inbound.text.split(":")
        if len(parts) != 3:
            return False
        prefix, token, decision = parts
        card = self.pending.get(token)
        if not card or self._expired(card):
            return False
        if prefix != ("cqi" if card.question_id is not None else "cas"):
            return False
        if (inbound.channel != bot.NAME or not inbound.callback_id or not inbound.private or not inbound.reply_by_bot
                or inbound.author_id != self.user or inbound.thread_ref != self.user
                or inbound.reply_to_ext != card.message_id or inbound.reply_text != card.text
                or not userrun.markup_ok(inbound, card.buttons, inbound.text)):
            return False
        if card.question_id is not None:
            if decision not in ("0", "1", "2") or int(decision) >= len(card.labels):
                return False
            del self.pending[token]
            self.responded[card.request_id] = card
            answers = {card.question_id: {"answers": [card.labels[int(decision)]]}}
            self.send({"id": card.request_id, "result": {"answers": answers}})
            self._edit(card, "Answer sent · awaiting Codex")
            return True
        if decision not in ("accept", card.negative):
            return False
        del self.pending[token]
        card = replace(card, decision=decision)
        self.responded[card.request_id] = card
        self._answer(card.request_id, decision)
        # recorded after the App Server has the answer, before the card shows it
        self._publish(card, "approved" if decision == "accept" else "declined", decided=True)
        verb = {"accept": "Approval", "cancel": "Cancellation", "decline": "Decline"}[decision]
        self._edit(card, f"{verb} sent · awaiting command result")
        return True

    def _edit(self, card, status):
        details = card.text.replace(f" (expires in {TTL // 60} min)", "", 1)
        try:
            self.channel.edit_message(self.user, card.message_id, f"{status}\n\n{details}", plain_text=True)
        except ChannelError:
            self.note("Telegram could not update the approval card.")

    def resolved(self, request_id):
        for token, card in list(self.pending.items()):
            if card.request_id == request_id:
                del self.pending[token]
                self._publish(card, "execution-unknown")  # decided elsewhere; neither decision nor outcome observed
                self._edit(card, "Request closed in Codex")
        card = self.responded.get(request_id)
        if card is not None and card.question_id is not None:
            del self.responded[request_id]
            self._edit(card, "Question closed in Codex")

    def command_finished(self, item_id, status):
        label = COMMAND_RESULTS.get(status, "Command result unavailable")
        for request_id, card in list(self.responded.items()):
            if card.question_id is None and card.item_id == item_id:
                del self.responded[request_id]
                self._edit(card, label)

    def close(self):
        # Reconcile by evidence: an open card was never answered (expired); an approval with no command result is
        # execution-unknown; a decline ran nothing and stays declined.
        for card in self.pending.values():
            self._publish(card, "expired")
            self._edit(card, "Request closed")
        self.pending.clear()
        for card in self.responded.values():
            if card.decision == "accept":
                self._publish(card, "execution-unknown")
            self._edit(card, "Question closed" if card.question_id is not None else "Final command result unavailable")
        self.responded.clear()
        self.flush_ledger()

    def next_deadline(self):
        """On the monotonic clock the turn loop waits with: the nearest card deadline, either one, and no later than
        WALL_POLL from now while any card is open (a wall deadline can pass during sleep without the wait noticing)."""
        if not self.pending:
            return None
        now, wall = self.clock(), self.wall()
        nearest = min(min(card.deadline, now + max(0.0, card.wall_deadline - wall))
                      if card.wall_deadline is not None else card.deadline for card in self.pending.values())
        return min(nearest, now + WALL_POLL)

    def expire(self):
        for token, card in list(self.pending.items()):
            if self._expired(card):
                del self.pending[token]
                if card.question_id is not None:
                    self._edit(card, "⌛ Question expired · turn stopped")
                    raise _question_stop("The Telegram question card expired.")
                else:
                    self.responded[card.request_id] = card
                    self._answer(card.request_id, card.negative)
                    del self.responded[card.request_id]
                    self._publish(card, "expired")
                    self._edit(card, "⌛ Approval expired")
                    self.note("Telegram approval expired. Codex was sent a refusal.")


def run_turn(approvals, prompt, read, output, *, plan=False):
    try:
        return _run_turn(approvals, prompt, read, output, plan=plan)
    finally:
        approvals.close()


def _run_turn(approvals, prompt, read, output, *, plan):
    def ask(method, request_id, params):
        approvals.send({"method": method, "id": request_id, "params": params})

    thread = turn = None
    ask("initialize", "initialize", {
        "clientInfo": {"name": "stoner", "title": "Stoner Telegram", "version": "1"},
        "capabilities": {"experimentalApi": True},  # expose requested additional permissions so we can decline them
    })
    stage = "initialize"
    stage_deadline = approvals.clock() + 30
    while True:
        approvals.expire()
        deadline = approvals.next_deadline()
        if stage:
            if approvals.clock() >= stage_deadline:
                raise ApprovalError(f"App Server timed out during {stage}.")
            deadline = min(deadline, stage_deadline) if deadline is not None else stage_deadline
        kind, message = read(None if deadline is None else max(0, deadline - approvals.clock()))
        if kind == "timeout":
            continue
        if kind == "closed":
            raise ApprovalError(message)
        if kind == "click":
            if approvals.click(message):
                try:
                    label = "Answer" if message.text.startswith("cqi:") else "Decision"
                    approvals.channel.answer_callback(message.callback_id, f"{label} sent to Codex")
                except ChannelError:
                    pass  # App Server already received the response
            continue
        method = message.get("method")
        request_id = message.get("id")
        if method and request_id is not None:
            if method == APPROVAL:
                approvals.offer(message, thread, turn)
            elif method == QUESTION:
                approvals.offer_question(message, thread, turn)
            elif method in OTHER_APPROVAL:
                approvals.send({"id": request_id, "result": OTHER_APPROVAL[method]})
            else:
                approvals.send({"id": request_id, "error": {"code": -32601, "message": "Unsupported approval request"}})
            continue
        if stage and request_id == stage:
            result = message.get("result")
            if not isinstance(result, dict):
                raise ApprovalError(f"App Server rejected {stage}. Check Codex login and configuration.")
            if stage == "initialize":
                approvals.send({"method": "initialized", "params": {}})
                ask("thread/start", "thread", {"cwd": approvals.cwd, "ephemeral": True})
                stage = "thread"
                stage_deadline = approvals.clock() + 30
            elif stage == "thread":
                thread = checked_thread(result, approvals.cwd)
                params = {"threadId": thread, "input": [{"type": "text", "text": prompt}]}
                if plan:
                    model = result.get("model")
                    if not isinstance(model, str) or not model:
                        raise ApprovalError("App Server did not return a model for Plan mode.")
                    params["collaborationMode"] = {"mode": "plan", "settings": {"model": model}}
                ask("turn/start", "turn", params)
                stage = "turn"
                stage_deadline = approvals.clock() + 30
            else:
                turn = result.get("turn", {}).get("id")
                if not isinstance(turn, str) or not turn:
                    raise ApprovalError("App Server did not return a turn ID.")
                stage = None
            continue
        params = message.get("params", {})
        if not turn or not isinstance(params, dict) or params.get("threadId") != thread:
            continue
        if method == "serverRequest/resolved":
            approvals.resolved(params.get("requestId"))
        elif method == "item/completed" and params.get("turnId") == turn:
            item = params.get("item", {})
            if item.get("type") == "commandExecution":
                approvals.command_finished(item.get("id"), item.get("status"))
            elif item.get("type") == "agentMessage" and isinstance(item.get("text"), str):
                rendered = json.dumps(item["text"], ensure_ascii=False)
                output("".join(char if char.isprintable() else json.dumps(char)[1:-1] for char in rendered))
        elif method == "turn/completed" and params.get("turn", {}).get("id") == turn:
            status = params["turn"].get("status")
            if not approvals.seen:
                approvals.note("Codex did not emit an approval request or selection question. "
                               "No Telegram card was sent.")
            if status != "completed":
                status = status if status in ("failed", "interrupted") else "unknown"
                raise ApprovalError(f"Codex ended the turn with status: {status}.")
            return 0


# Lock wait cap for ledger writes. They run on the bridge's event loop after the answer to Codex, so a busy DB
# must cost a skipped shadow row, not seconds of delay before the card edit and the next App Server frame.
LEDGER_TIMEOUT = 0.25
# At close() the turn is over: queued events get the store's usual lock wait once
LEDGER_FINAL_TIMEOUT = 3


def record_event(event, timeout=LEDGER_TIMEOUT):
    """M2b publisher: write one producer event into the display-only approval ledger (its own short transaction).
    Gives up after `timeout` on a locked DB; the bridge queues the event and retries it."""
    from stoner import store
    conn = store.connect(timeout=timeout)
    try:
        with conn:
            approval.record(conn, event)
    finally:
        conn.close()


def record_event_final(event):
    record_event(event, LEDGER_FINAL_TIMEOUT)


def record_ledger_health(approvals):
    """M6 observation for one managed turn's ledger writes: events, deferred (queued after a failed write),
    failed write attempts and events given up. Counts only, no IDs beyond the producer instance. Never raises."""
    stats = approvals.ledger_stats
    if not stats["events"]:
        return
    from stoner import health, store
    try:
        conn = store.connect(timeout=LEDGER_FINAL_TIMEOUT)
        try:
            with conn:
                health.observe(conn, health.APPROVAL_LEDGER_WRITE,
                               {"id": approvals.instance, "producer": "codex", **stats}, wall_time())
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 — measurement must never fail the turn
        pass


def mark_producer(approvals, running: bool) -> None:
    """Register this bridge (instance → pid) so listen's catch-up leaves its open cards to it, or remove it after
    close(). Listen stamps the process start time on first sight (approval.live_producers), so the bridge spawns
    nothing besides the App Server. A failure only means listen may close a card the bridge still holds: shadow
    data, never raises."""
    import os
    from stoner import store
    try:
        conn = store.connect(timeout=LEDGER_FINAL_TIMEOUT)
        try:
            with conn:
                if running:
                    # registered_at: a later process reusing this pid started after it, so it is not taken for us
                    approval.register_producer(conn, approvals.instance, os.getpid(), registered_at=wall_time())
                else:
                    approval.unregister_producer(conn, approvals.instance)
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 — shadow data must never stop the bridge
        pass


def ledger_scope_key():
    """This install's scope key, or None (the bridge then uses a per-connection key) if the DB is busy or broken."""
    from stoner import store
    try:
        conn = store.connect(timeout=LEDGER_TIMEOUT)
        try:
            with conn:
                return approval.scope_key(conn)
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 — shadow data must never stop the bridge
        return None


def _run_process(executable, channel, user, cwd, prompt, *, plan=False):
    events = Queue()
    stopped = Event()

    def rpc_frames(stream):
        try:
            for line in stream:
                message = json.loads(line)
                if not isinstance(message, dict):
                    break
                events.put(("rpc", message))
        except (OSError, ValueError):
            pass
        events.put(("closed", "App Server connection closed"))

    def callbacks():
        cursor = None
        try:
            while not stopped.is_set():
                messages, cursor = channel.receive(cursor, 1)
                for message in messages:
                    if message.callback_id and message.author_id == user and message.thread_ref == user:
                        events.put(("click", message))
        except TokenConflict:
            events.put(("closed", "Telegram polling conflict. Stop any other listener or webhook using this bot."))
        except ChannelError:
            events.put(("closed", "Telegram polling failed. Check the dedicated bot and network."))

    with subprocess.Popen([executable, "app-server", "--listen", "stdio://"], cwd=cwd, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True, encoding="utf-8", start_new_session=True) as server:
        def read(timeout):
            try:
                return events.get(timeout=timeout)
            except Empty:
                return "timeout", None

        def send(frame):
            server.stdin.write(json.dumps(frame) + "\n")
            server.stdin.flush()

        Thread(target=rpc_frames, args=(server.stdout,), daemon=True).start()
        Thread(target=callbacks, daemon=True).start()
        approvals = Approvals(channel, user, cwd, send, note=operator_note, publish=record_event,
                              scope_key=ledger_scope_key(), publish_final=record_event_final)
        mark_producer(approvals, True)
        try:
            return run_turn(approvals, prompt, read, print, plan=plan)  # close()s its cards before returning
        finally:
            mark_producer(approvals, False)
            record_ledger_health(approvals)
            stopped.set()
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    server.kill()


def main(args):
    if not sys.stdin.isatty() or not re.fullmatch(r"[1-9][0-9]{0,19}", args.telegram_user):
        raise SystemExit("Run from a trusted terminal with a positive Telegram user ID.")
    if userrun.env_override() or not bot.system_ca():
        raise SystemExit("Telegram approval requires the official API and a system CA without environment overrides.")
    cwd = Path.cwd().resolve()
    executable = shutil.which("codex")
    if not executable or not Path(executable).is_absolute() or Path(executable).resolve().is_relative_to(cwd):
        raise SystemExit("Use an installed Codex executable outside this workspace.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            token = getpass.getpass("Dedicated Telegram approval bot token: ")
        except (EOFError, getpass.GetPassWarning):
            raise SystemExit("Could not read the approval bot token securely.") from None
    if not bot.TOKEN_RE.fullmatch(token):
        raise SystemExit("Invalid Telegram bot token.")
    channel = bot.Telegram(token)
    try:
        check_telegram_chat(channel, args.telegram_user)
        operator_note("Telegram private chat verified. Starting Codex App Server.")
        _run_process(executable, channel, args.telegram_user, str(cwd), args.prompt, plan=args.plan)
    except ApprovalError as exc:
        raise SystemExit(str(exc)) from None
    except OSError:
        raise SystemExit("App Server transport failed. Check that the installed Codex process can start.") from None
