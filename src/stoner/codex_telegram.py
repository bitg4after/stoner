"""Run one Codex App Server turn with Telegram approvals and choice questions."""

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import getpass
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import secrets
import shutil
import subprocess
import sys
from threading import Event, Lock, Thread
from time import monotonic
from unicodedata import normalize
import warnings

from stoner import guard, remote, runask, userrun
from stoner.channels import ChannelError, TokenConflict, redact
from stoner.channels.telegram import bot

APPROVAL = "item/commandExecution/requestApproval"
QUESTION = "item/tool/requestUserInput"
TTL = 120
MAX_CARDS = 5
# The client cannot show or grant these request types as ordinary shell commands.
OTHER_APPROVAL = {
    "item/fileChange/requestApproval": {"decision": "decline"},
    "item/permissions/requestApproval": {"permissions": {}},
}


class ApprovalError(OSError):
    """An operator-facing error with no raw service text or credentials."""


class ResumeUnavailable(ApprovalError):
    """Restoration failed before a new turn could be requested."""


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


class Approvals:
    """Route authenticated callbacks on one private App Server connection."""

    def __init__(self, channel, user, cwd, send, clock=monotonic, note=lambda _: None, *, cards=None):
        self.channel = channel
        self.user = user
        self.cwd = cwd
        self.send = send
        self.clock = clock
        self.note = note
        self.cards = cards
        self.pending: dict[str, Card] = {}
        self.responded: dict[str | int, Card] = {}
        self.seen: set[str | int] = set()
        self.approval_blocked = False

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
        posted = self._post(token, text, buttons)
        if posted is None:
            self.note("Telegram could not deliver the approval card. Codex was sent a refusal.")
            self._answer(request_id, negative)
            return
        message_id, deadline = posted
        card = Card(request_id, message_id, text, userrun.markup_of(buttons), deadline, negative, params["itemId"])
        self.pending[token] = card
        self.note("Telegram approval card sent. Check the dedicated bot chat.")
        return card

    def _post(self, token, text, buttons):
        deadline = self.clock() + TTL
        # Register before publishing so an immediate click enters the owning queue.
        if self.cards is not None:
            self.cards.bind(token)
        try:
            message_id = self.channel.send_buttons(self.user, text, buttons, plain_text=True)
            if message_id and re.fullmatch(rf"{self.user}:\d+", message_id):
                return message_id, deadline
        except ChannelError:
            pass
        if self.cards is not None:
            self.cards.unbind(token)
        return None

    def _drop(self, token):
        del self.pending[token]
        if self.cards is not None:
            self.cards.unbind(token)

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
        posted = self._post(token, text, buttons)
        if posted is None:
            raise _question_stop("Telegram could not deliver the question card.")
        message_id, deadline = posted
        self.pending[token] = Card(
            request_id, message_id, text, userrun.markup_of(buttons), deadline,
            None, params["itemId"], question_id, labels,
        )
        self.note("Telegram question card sent. Check the dedicated bot chat.")

    def _preview(self, request, thread, turn):
        params = request.get("params")
        if request.get("method") != APPROVAL or not isinstance(params, dict):
            return None
        if not turn or (params.get("threadId"), params.get("turnId")) != (thread, turn):
            return None
        if params.get("kind") != "command" or not isinstance(params.get("itemId"), str) or not params["itemId"]:
            return None
        if params.get("environmentId") != "local" or params.get("cwd") != self.cwd:
            return None
        if any(params.get(key) is not None for key in (
            "approvalId", "networkApprovalContext", "additionalPermissions", "proposedNetworkPolicyAmendments",
        )):
            return None
        command = params.get("command")
        if not isinstance(command, str) or not command.strip() or len(command) > bot.CHUNK:
            return None
        data = {"command": command}
        if (runask.has_secret(command) or redact(self.cwd) != self.cwd
                or remote.classify("Bash", data, self.cwd, ()) or guard.self_protect("Bash", data, self.cwd)):
            return None
        # JSON quoting preserves spaces and exposes newlines, bidi controls, and invisible characters.
        text = f"Codex command approval (expires in {TTL // 60} min)\nDirectory: {json.dumps(self.cwd)}\nCommand: {json.dumps(command)}"
        return text if len(text) <= bot.CHUNK else None

    def _decline(self, request):
        self.approval_blocked = True
        params = request.get("params")
        choices = params.get("availableDecisions") if isinstance(params, dict) else None
        if negative := negative_decision(choices):
            self._answer(request["id"], negative)
        else:
            self.send({"id": request["id"], "error": {"code": -32602, "message": "No supported negative decision"}})

    def _answer(self, request_id, decision):
        if decision != "accept":
            self.approval_blocked = True
        self.send({"id": request_id, "result": {"decision": decision}})

    def click(self, inbound):
        parts = inbound.text.split(":")
        if len(parts) != 3:
            return False
        prefix, token, decision = parts
        card = self.pending.get(token)
        if not card or self.clock() >= card.deadline:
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
            self._drop(token)
            self.responded[card.request_id] = card
            answers = {card.question_id: {"answers": [card.labels[int(decision)]]}}
            self.send({"id": card.request_id, "result": {"answers": answers}})
            self._edit(card, "Answer sent · awaiting Codex")
            return True
        if decision not in ("accept", card.negative):
            return False
        self._drop(token)
        self.responded[card.request_id] = card
        self._answer(card.request_id, decision)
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
                self._drop(token)
                self.approval_blocked = True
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
        for token, card in list(self.pending.items()):
            self._drop(token)
            self._edit(card, "Request closed")
        for card in self.responded.values():
            self._edit(card, "Question closed" if card.question_id is not None else "Final command result unavailable")
        self.responded.clear()

    def next_deadline(self):
        return min((card.deadline for card in self.pending.values()), default=None)

    def expire(self):
        for token, card in list(self.pending.items()):
            if self.clock() >= card.deadline:
                self._drop(token)
                if card.question_id is not None:
                    self._edit(card, "⌛ Question expired · turn stopped")
                    raise _question_stop("The Telegram question card expired.")
                else:
                    self.responded[card.request_id] = card
                    self._answer(card.request_id, card.negative)
                    del self.responded[card.request_id]
                    self._edit(card, "⌛ Approval expired")
                    self.note("Telegram approval expired. Codex was sent a refusal.")


@contextmanager
def worker_receipt(path, cwd):
    """Append a private, exclusive receipt. This client never reads it back."""
    requested = Path(path).expanduser()
    try:
        parent = requested.parent.resolve(strict=True)
        state_path = parent / requested.name
        if state_path.is_relative_to(Path(cwd).resolve()):
            raise ApprovalError("Keep the worker receipt outside the Codex workspace.")
        fd = os.open(state_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise ApprovalError("Worker receipt already exists. Review it before starting a new worker.") from None
    except ApprovalError:
        raise
    except OSError:
        raise ApprovalError("Could not create the private worker receipt.") from None

    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        def record(event, **details):
            stream.write(json.dumps({"event": event, **details}) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

        record("queued", slots=2)
        directory = os.open(parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        yield record


def run_turn(approvals, prompt, read, output, *, plan=False, follow_up=None, record=None,
             resume_thread=None, persistent=False, handoff=None, server_pid=None):
    if (follow_up is None) != (record is None):
        raise ApprovalError("The opt-in worker requires a follow-up prompt and a receipt.")
    try:
        return _run_turn(approvals, prompt, read, output, plan=plan, follow_up=follow_up, record=record,
                         resume_thread=resume_thread, persistent=persistent, handoff=handoff, server_pid=server_pid)
    except (OSError, KeyboardInterrupt):
        if record is not None:
            record("stopped")
        raise
    finally:
        approvals.close()


def _run_turn(approvals, prompt, read, output, *, plan, follow_up, record, resume_thread, persistent, handoff, server_pid):
    def ask(method, request_id, params):
        approvals.send({"method": method, "id": request_id, "params": params})

    thread = turn = model = None
    last_reply = None
    slot = 1

    def start_turn(text):
        request_id = "turn" if slot == 1 else f"turn:{slot}"
        params = {"threadId": thread, "input": [{"type": "text", "text": text}]}
        if plan:
            params["collaborationMode"] = {"mode": "plan", "settings": {"model": model}}
        if record is not None:
            record("dispatching", slot=slot, thread=thread)
        ask("turn/start", request_id, params)
        return request_id

    ask("initialize", "initialize", {
        "clientInfo": {"name": "stoner", "title": "Stoner Telegram", "version": "1"},
        "capabilities": {"experimentalApi": True},  # expose requested additional permissions so we can decline them
    })
    stage = "initialize"
    stage_deadline = approvals.clock() + 30
    while True:
        approvals.expire()
        deadline = approvals.next_deadline()
        setup_error = ResumeUnavailable if resume_thread is not None and stage in ("initialize", "thread") else ApprovalError
        if stage:
            if approvals.clock() >= stage_deadline:
                raise setup_error(f"App Server timed out during {stage}.")
            deadline = min(deadline, stage_deadline) if deadline is not None else stage_deadline
        kind, message = read(None if deadline is None else max(0, deadline - approvals.clock()))
        if kind == "timeout":
            continue
        if kind == "closed":
            raise setup_error(message)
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
                card = approvals.offer(message, thread, turn)
                if card is not None and record is not None:
                    record("card_posted", slot=slot, thread=thread, turn=turn,
                           request_id=card.request_id, message_id=card.message_id)
            elif method == QUESTION:
                approvals.offer_question(message, thread, turn)
            elif method in OTHER_APPROVAL:
                approvals.approval_blocked = True
                approvals.send({"id": request_id, "result": OTHER_APPROVAL[method]})
            else:
                approvals.approval_blocked = True
                approvals.send({"id": request_id, "error": {"code": -32601, "message": "Unsupported approval request"}})
            continue
        if stage and request_id == stage:
            result = message.get("result")
            if not isinstance(result, dict):
                if stage == "thread" and resume_thread is not None:
                    raise ResumeUnavailable("App Server could not load the saved thread.")
                raise setup_error(f"App Server rejected {stage}. Check Codex login and configuration.")
            if stage == "initialize":
                approvals.send({"method": "initialized", "params": {}})
                if resume_thread is None:
                    ask("thread/start", "thread", {"cwd": approvals.cwd, "ephemeral": not persistent})
                else:
                    # Keep the saved context and let the server apply its existing policy.
                    ask("thread/resume", "thread", {"threadId": resume_thread})
                stage = "thread"
                stage_deadline = approvals.clock() + 30
            elif stage == "thread":
                restored = result.get("thread", {})
                thread = restored.get("id") if isinstance(restored, dict) else None
                if resume_thread is not None and (
                    thread != resume_thread or restored.get("status") != {"type": "idle"}
                ):
                    raise ResumeUnavailable("App Server did not restore the requested idle thread.")
                sandbox = result.get("sandbox")
                if (not isinstance(thread, str) or not thread or result.get("cwd") != approvals.cwd
                        or not isinstance(sandbox, dict) or sandbox.get("type") not in ("workspaceWrite", "readOnly")
                        or result.get("approvalPolicy") == "never" or not result.get("approvalPolicy")
                        or result.get("approvalsReviewer") != "user"):
                    failure = ResumeUnavailable if resume_thread is not None else ApprovalError
                    raise failure("App Server requires the expected directory and a sandboxed thread with user approvals.")
                if approvals.cards is not None:
                    approvals.cards.claim_thread(thread)
                if plan:
                    model = result.get("model")
                    if not isinstance(model, str) or not model:
                        raise setup_error("App Server did not return a model for Plan mode.")
                if persistent:
                    approvals.note("Codex thread " + json.dumps(thread) + " is ready in "
                                   + json.dumps(approvals.cwd) + ".")
                if handoff is not None:
                    prompt = handoff.prepare(thread, server_pid)
                stage = start_turn(prompt)
                stage_deadline = approvals.clock() + 30
            else:
                turn = result.get("turn", {}).get("id")
                if not isinstance(turn, str) or not turn:
                    raise ApprovalError("App Server did not return a turn ID.")
                if handoff is not None:
                    handoff.accept()
                if record is not None:
                    record("started", slot=slot, thread=thread, turn=turn)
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
                last_reply = item["text"]
                rendered = json.dumps(last_reply, ensure_ascii=False)
                output("".join(char if char.isprintable() else json.dumps(char)[1:-1] for char in rendered))
        elif method == "turn/completed" and params.get("turn", {}).get("id") == turn:
            status = params["turn"].get("status")
            if not approvals.seen:
                approvals.note("Codex did not emit an approval request or selection question. "
                               "No Telegram card was sent.")
            if status != "completed":
                status = status if status in ("failed", "interrupted") else "unknown"
                raise ApprovalError(f"Codex ended the turn with status: {status}.")
            if record is not None and (approvals.approval_blocked or approvals.pending):
                raise ApprovalError("The worker stopped at an unanswered or declined approval. Review its receipt.")
            if handoff is not None:
                handoff.reply(redact(last_reply) if last_reply else None)
            if record is not None:
                record("completed", slot=slot, thread=thread, turn=turn)
            if slot == 1 and follow_up is not None:
                approvals.close()
                slot = 2
                turn = None
                stage = start_turn(follow_up)
                stage_deadline = approvals.clock() + 30
                continue
            return 0


class _ConnectionCards:
    def __init__(self, listener, events):
        self.listener = listener
        self.events = events

    def claim_thread(self, thread):
        with self.listener._lock:
            if self.listener.closed or self.events not in self.listener._workers:
                raise ApprovalError("Telegram listener is closed.")
            if any(owner is not self.events and saved == thread for owner, saved in self.listener._workers.items()):
                raise ResumeUnavailable("The saved thread is already owned by a worker in this listener.")
            self.listener._workers[self.events] = thread

    def bind(self, token):
        with self.listener._lock:
            if self.listener.closed or self.events not in self.listener._workers:
                raise ApprovalError("Telegram listener is closed.")
            if token in self.listener._cards:
                raise ApprovalError("Telegram card token is already registered.")
            self.listener._cards[token] = self.events

    def unbind(self, token):
        with self.listener._lock:
            if self.listener._cards.get(token) is self.events:
                del self.listener._cards[token]


class ListenerCallbacks:
    """Route a private Telegram card only to its owning App Server connection."""

    def __init__(self, user):
        self.user = user
        self._workers = {}
        self._cards = {}
        self._stopped = Event()
        self._lock = Lock()

    @property
    def closed(self):
        return self._stopped.is_set()

    @contextmanager
    def register(self, events, *, resume_thread=None):
        with self._lock:
            if self.closed:
                raise ApprovalError("Telegram listener is closed.")
            if resume_thread is not None and resume_thread in self._workers.values():
                raise ResumeUnavailable("The saved thread is already owned by a worker in this listener.")
            self._workers[events] = resume_thread
        try:
            yield _ConnectionCards(self, events)
        finally:
            with self._lock:
                self._workers.pop(events, None)
                self._cards = {token: queue for token, queue in self._cards.items() if queue is not events}

    def route(self, inbound):
        if inbound.channel != bot.NAME or not inbound.callback_id or not inbound.text.startswith(("cas:", "cqi:")):
            return False
        _, _, suffix = inbound.text.partition(":")
        token, _, decision = suffix.partition(":")
        if (decision and inbound.private and inbound.reply_by_bot and not inbound.peer and not inbound.forwarded
                and inbound.author_id == self.user and inbound.thread_ref == self.user):
            with self._lock:
                events = self._cards.get(token)
                if events is not None:
                    events.put(("click", inbound))
        return True

    def close(self):
        with self._lock:
            self._stopped.set()
            self._cards.clear()
            for events in self._workers:
                events.put(("closed", "Telegram listener closed"))
            self._workers.clear()


def _run_process(executable, channel, user, cwd, prompt, *, plan=False, follow_up=None, record=None,
                 listener_callbacks=None, resume_thread=None, handoff=None):
    if listener_callbacks is not None and (channel.name != bot.NAME or listener_callbacks.user != user):
        raise ApprovalError("App Server worker does not match the registered Telegram chat.")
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

    registration = (listener_callbacks.register(events, resume_thread=resume_thread)
                    if listener_callbacks is not None else nullcontext())
    if handoff is not None:
        handoff.preflight()
    elif resume_thread is not None:
        from stoner.codex_worker import require_unowned_thread

        require_unowned_thread(resume_thread)
    child_env = {"env": {k: v for k, v in os.environ.items() if k != "STONER_LAUNCH_ID"}} if handoff is not None else {}
    with registration as cards, subprocess.Popen(
        [executable, "app-server", "--listen", "stdio://"], cwd=cwd, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, text=True, encoding="utf-8", start_new_session=True, **child_env,
    ) as server:
        def read(timeout):
            try:
                event = events.get(timeout=timeout)
            except Empty:
                event = "timeout", None
            if listener_callbacks is not None and listener_callbacks.closed:
                return "closed", "Telegram listener closed"
            return event

        def send(frame):
            if listener_callbacks is not None and listener_callbacks.closed:
                raise BrokenPipeError("Telegram listener closed")
            server.stdin.write(json.dumps(frame) + "\n")
            server.stdin.flush()

        try:
            if handoff is not None:
                handoff.claim_resume(server.pid)
            Thread(target=rpc_frames, args=(server.stdout,), daemon=True).start()
            if listener_callbacks is None:
                Thread(target=callbacks, daemon=True).start()
            return run_turn(Approvals(channel, user, cwd, send, note=operator_note, cards=cards), prompt, read, print,
                            plan=plan, follow_up=follow_up, record=record, resume_thread=resume_thread,
                            persistent=listener_callbacks is not None, handoff=handoff, server_pid=server.pid)
        finally:
            stopped.set()
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=3)
            if handoff is not None:
                handoff.close()
                if handoff.prepared and not handoff.accepted:
                    operator_note("The handoff was dispatched without a confirmed turn. Check the saved thread before retrying.")


def _validate_thread_id(thread):
    if thread is not None and not re.fullmatch(
        r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", thread,
    ):
        raise SystemExit("Specify a Codex thread UUID.")


def main(args):
    if not sys.stdin.isatty() or not re.fullmatch(r"[1-9][0-9]{0,19}", args.telegram_user):
        raise SystemExit("Run from a trusted terminal with a positive Telegram user ID.")
    if userrun.env_override() or not bot.system_ca():
        raise SystemExit("Telegram approval requires the official API and a system CA without environment overrides.")
    follow_up = getattr(args, "follow_up", None)
    receipt = getattr(args, "worker_receipt", None)
    if (follow_up is None) != (receipt is None) or (follow_up is not None and not follow_up.strip()):
        raise SystemExit("Use --follow-up and --worker-receipt together for a new opt-in worker.")
    cwd = Path.cwd().resolve()
    shared = getattr(args, "shared_listen", False)
    resume_thread = getattr(args, "resume_thread", None)
    peer = getattr(args, "peer", None)
    if not shared and (resume_thread is not None or peer is not None):
        raise SystemExit("Use --shared-listen for resume or a second worker.")
    _validate_thread_id(resume_thread)
    handoff_id = getattr(args, "handoff_id", None)
    if handoff_id is not None:
        handoff_id = handoff_id.removeprefix("#")
        if not re.fullmatch(r"[0-9a-f]{8}", handoff_id) or not shared or args.prompt is not None or follow_up or peer:
            raise SystemExit("Select one Stoner handoff with --shared-listen and --handoff-id, without a manual prompt.")
        from stoner.codex_worker import MailboxHandoff

        handoff = MailboxHandoff(handoff_id, str(cwd), resume_thread)
        try:
            handoff.preflight()
        except ApprovalError as exc:
            raise SystemExit(str(exc)) from None
    elif args.prompt is None:
        raise SystemExit("Supply a prompt or select a Stoner handoff with --handoff-id.")
    else:
        handoff = None
    if peer is not None:
        peer_dir, peer_thread, peer_prompt = peer
        peer_cwd = Path(peer_dir).expanduser().resolve()
        peer_thread = None if peer_thread == "new" else peer_thread
        _validate_thread_id(peer_thread)
        if not peer_cwd.is_dir() or not peer_prompt.strip():
            raise SystemExit("The second worker requires an existing directory and a prompt.")
        if resume_thread is not None and peer_thread == resume_thread:
            raise SystemExit("Select different Codex threads for the two workers.")
    if shared:
        from stoner.adapters import codex_cli

        executable = codex_cli()
    else:
        executable = shutil.which("codex")
    workspaces = (cwd, peer_cwd) if peer is not None else (cwd,)
    if not executable or not Path(executable).is_absolute() or any(
        Path(executable).resolve().is_relative_to(path) for path in workspaces
    ):
        raise SystemExit("Use an installed Codex executable outside this workspace.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            token = getpass.getpass("Existing Stoner Telegram bot token: " if shared
                                    else "Dedicated Telegram approval bot token: ")
        except (EOFError, getpass.GetPassWarning):
            raise SystemExit("Could not read the approval bot token securely.") from None
    if not bot.TOKEN_RE.fullmatch(token):
        raise SystemExit("Invalid Telegram bot token.")
    if shared:
        configured_token = bot.token()
        if not configured_token or not secrets.compare_digest(configured_token, token):
            raise SystemExit("Use the existing Stoner Telegram bot token for shared listen.")
    channel = bot.Telegram(token)

    def run_worker(listener_callbacks=None):
        options = {"plan": args.plan}
        if listener_callbacks is not None:
            options.update(listener_callbacks=listener_callbacks, resume_thread=resume_thread)
        if handoff is not None:
            options["handoff"] = handoff
        if receipt is None:
            _run_process(executable, channel, args.telegram_user, str(cwd), args.prompt, **options)
        else:
            with worker_receipt(receipt, str(cwd)) as record:
                _run_process(executable, channel, args.telegram_user, str(cwd), args.prompt,
                             follow_up=follow_up, record=record, **options)

    try:
        check_telegram_chat(channel, args.telegram_user)
        operator_note("Telegram private chat verified. Starting Codex App Server.")
        if shared:
            from stoner import ingress

            listener = ListenerCallbacks(args.telegram_user)

            def report_worker_result(action, saved_thread):
                try:
                    action()
                except ResumeUnavailable as exc:
                    operator_note(str(exc))
                    if saved_thread is not None:
                        operator_note(f"No new turn was submitted. To return to the local UI, run codex resume {saved_thread} "
                                      "after verifying the saved worker is idle.")
                except ApprovalError as exc:
                    operator_note(str(exc))
                except OSError:
                    operator_note("App Server transport failed. Review the saved thread before retrying its work.")

            def start_codex_worker():
                other = None
                if peer is not None:
                    def run_peer():
                        _run_process(executable, channel, args.telegram_user, str(peer_cwd), peer_prompt,
                                     plan=args.plan, resume_thread=peer_thread, listener_callbacks=listener)

                    other = Thread(target=report_worker_result, args=(run_peer, peer_thread))
                    other.start()
                try:
                    report_worker_result(lambda: run_worker(listener), resume_thread)
                finally:
                    if other is not None:
                        other.join()

            ingress.run("telegram", channel_client=channel, codex_callbacks=listener,
                        start_codex_worker=start_codex_worker)
        else:
            run_worker()
    except ApprovalError as exc:
        raise SystemExit(str(exc)) from None
    except OSError:
        raise SystemExit("App Server transport failed. Check that the installed Codex process can start.") from None
