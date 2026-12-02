"""The App Server and Telegram boundaries are mocked without executing an approved command."""
from dataclasses import replace
import json

import pytest

from stoner import codex_telegram
from stoner.channels import ChannelError
from stoner.channels.telegram.bot import parse_callback


CWD = "/work/repo"


class Bot:
    def __init__(self):
        self.cards = []
        self.edits = []
        self.fail = False

    def send_buttons(self, chat, text, buttons, *, plain_text):
        assert plain_text
        if self.fail:
            raise ChannelError("send failed")
        self.cards.append((chat, text, buttons))
        return f"{chat}:{len(self.cards)}"

    def edit_message(self, chat, message_id, text, *, plain_text):
        assert plain_text
        self.edits.append((chat, message_id, text))

    def answer_callback(self, callback_id, text):
        assert callback_id == 'callback'
        assert text in ('Decision sent to Codex', 'Answer sent to Codex')

    def callback(self, *, card=0, choice=0):
        chat, text, buttons = self.cards[card]
        return parse_callback({
            "id": "callback", "from": {"id": 11}, "data": buttons[0][choice][1],
            "message": {"message_id": card + 1, "chat": {"id": int(chat), "type": "private"},
                        "from": {"is_bot": True}, "text": text,
                        "reply_markup": {"inline_keyboard": [[{"text": label, "callback_data": data}
                                                             for label, data in buttons[0]]]}},
        })


def approval(request_id=0, **extra):
    return {
        "id": request_id, "method": "item/commandExecution/requestApproval",
        "params": {"kind": "command", "threadId": "thread", "turnId": "turn",
                   "itemId": "item", "command": "/usr/bin/true", "cwd": CWD,
                   "environmentId": "local", "availableDecisions": ["accept", "decline", "acceptForSession"],
                   **extra},
    }


@pytest.fixture
def bridge():
    bot, sent, clock = Bot(), [], [0]
    return codex_telegram.Approvals(bot, "11", CWD, sent.append, lambda: clock[0]), bot, sent, clock


def test_one_click_answers_only_its_app_server_request(bridge):
    app, bot, sent, _ = bridge
    app.offer(approval(0), "thread", "turn")
    app.offer(approval(1), "thread", "turn")
    second = bot.callback(card=1)
    assert app.click(second)
    assert not app.click(second)
    assert app.click(bot.callback(card=0, choice=1))
    assert sent == [{"id": 1, "result": {"decision": "accept"}}, {"id": 0, "result": {"decision": "decline"}}]


@pytest.mark.parametrize("change", [
    {"private": False}, {"author_id": "90"}, {"thread_ref": "90"},
    {"reply_to_ext": "11:90"}, {"reply_text": "changed"}, {"markup": "[]"},
    {"reply_by_bot": False}, {"callback_id": None},
])
def test_click_requires_original_telegram_card_and_user(bridge, change):
    app, bot, sent, _ = bridge
    app.offer(approval(), "thread", "turn")
    assert not app.click(replace(bot.callback(), **change))
    assert sent == []


@pytest.mark.parametrize("extra", [
    {"kind": "humanCommand"}, {"kind": "stdin"}, {"networkApprovalContext": {}},
    {"additionalPermissions": {}}, {"environmentId": "remote"}, {"approvalId": "separate"},
    {"cwd": "/other"}, {"command": "a" * 4000}, {"command": "printf 'secret token=abcd'"},
    {"turnId": "other"}, {"command": None}, {"environmentId": None},
])
def test_unreviewable_requests_do_not_make_cards(bridge, extra):
    app, bot, sent, _ = bridge
    app.offer(approval(**extra), "thread", "turn")
    assert bot.cards == []
    assert sent == [{"id": 0, "result": {"decision": "decline"}}]


def test_server_resolution_and_expiry_invalidate_pending(bridge):
    app, bot, sent, clock = bridge
    app.offer(approval(0), "thread", "turn")
    app.resolved(0)
    assert not app.click(bot.callback(card=0))
    assert app.next_deadline() is None
    app.offer(approval(1), "thread", "turn")
    clock[0] = 1000
    app.expire()
    assert not app.click(bot.callback(card=1))
    assert sent == [{"id": 1, "result": {"decision": "decline"}}]


def test_failed_send_declines_and_duplicate_request_is_ignored(bridge):
    app, bot, sent, _ = bridge
    bot.fail = True
    app.offer(approval(), "thread", "turn")
    app.offer(approval(), "thread", "turn")
    assert sent == [{"id": 0, "result": {"decision": "decline"}}]


@pytest.mark.parametrize("flags,plan", [([], False), (["--plan"], True)])
def test_cli_entrypoint_uses_executable_session_path(monkeypatch, flags, plan):
    import sys

    from stoner import cli

    calls = []
    monkeypatch.setattr(codex_telegram, "main", lambda args: calls.append((args.telegram_user, args.prompt, args.plan)))
    monkeypatch.setattr(sys, "argv", ["stoner", "codex-telegram", *flags, "--telegram-user", "11", "Show status"])
    cli.main()
    assert calls == [("11", "Show status", plan)]


def test_turn_waits_for_authoritative_completion(bridge):
    app, bot, sent, _ = bridge
    output = []
    messages = iter([
        ("rpc", {"id": "initialize", "result": {}}),
        ("rpc", {"id": "thread", "result": {"thread": {"id": "thread"}, "cwd": CWD,
                                             "sandbox": {"type": "readOnly"}, "approvalPolicy": "on-request",
                                             "approvalsReviewer": "user"}}),
        ("rpc", {"id": "turn", "result": {"turn": {"id": "turn"}}}),
        ("rpc", approval()),
        ("click", lambda: bot.callback()),
        ("rpc", {"method": "serverRequest/resolved", "params": {"threadId": "thread", "requestId": 0}}),
        ("rpc", {"method": "item/completed", "params": {"threadId": "thread", "turnId": "turn",
                 "item": {"id": "item", "type": "commandExecution", "status": "completed"}}}),
        ("rpc", {"method": "item/completed", "params": {"threadId": "thread", "turnId": "turn",
                 "item": {"type": "agentMessage", "text": "Finished."}}}),
        ("rpc", {"method": "turn/completed", "params": {"threadId": "thread", "turn": {"id": "turn",
                                                                                   "status": "completed"}}}),
    ])

    def read(_timeout):
        kind, payload = next(messages)
        return kind, payload() if callable(payload) else payload

    assert codex_telegram.run_turn(app, "Check the repo", read, output.append) == 0
    assert [frame.get("method", "decision") for frame in sent] == [
        "initialize", "initialized", "thread/start", "turn/start", "decision",
    ]
    assert json.loads(output[0]) == "Finished."
    assert [edit[2].splitlines()[0] for edit in bot.edits] == [
        "Approval sent · awaiting command result", "✅ Command completed",
    ]
    assert all(edit[:2] == ("11", "11:1") for edit in bot.edits)


@pytest.mark.parametrize("choices, expected", [
    (["cancel"], {"result": {"decision": "cancel"}}),
    (["acceptForSession"], {"error": {"code": -32602, "message": "No supported negative decision"}}),
])
def test_cannot_use_an_unavailable_negative_decision(bridge, choices, expected):
    app, bot, sent, _ = bridge
    app.offer(approval(availableDecisions=choices), "thread", "turn")
    assert not bot.cards
    assert sent == [{"id": 0, **expected}]


def test_connection_failure_invalidates_unanswered_cards(bridge):
    app, bot, _, _ = bridge
    app.offer(approval(), "thread", "turn")
    with pytest.raises(OSError, match="Connection lost"):
        codex_telegram.run_turn(app, "Task", lambda _: ("closed", "Connection lost"), print)
    assert not app.click(bot.callback())


def test_card_preview_is_sent_without_markup_transform(monkeypatch):
    from stoner.channels.telegram.bot import Telegram

    bot = Telegram("mock")
    requests = []
    monkeypatch.setattr(bot, "_call", lambda method, payload, timeout:
                        requests.append((method, payload)) or {"message_id": 2})
    text = 'Command: "<tag> `ls` **text**"'
    assert bot.send_buttons("11", text, [[("Allow once", "abc")]], plain_text=True) == "11:2"
    assert requests[0][1]["text"] == text
    assert "parse_mode" not in requests[0][1]


def test_private_stdio_process_routes_a_mock_telegram_click(tmp_path, capsys):
    from queue import Empty, Queue
    import sys

    script = tmp_path / "fake-codex"
    script.write_text(f"#!{sys.executable}\n" + """
import json
import os
import sys

def read(method):
    packet = json.loads(sys.stdin.readline())
    assert packet["method"] == method
    return packet

def send(**packet):
    print(json.dumps(packet), flush=True)

send(id=read("initialize")["id"], result={})
read("initialized")
cwd = os.getcwd()
send(id=read("thread/start")["id"],
     result={"thread": {"id": "thread"}, "cwd": cwd, "sandbox": {"type": "readOnly"},
             "approvalPolicy": "on-request", "approvalsReviewer": "user"})
send(id=read("turn/start")["id"], result={"turn": {"id": "turn"}})
send(id=42, method="item/commandExecution/requestApproval",
     params={"kind": "command", "threadId": "thread", "turnId": "turn", "itemId": "item",
             "environmentId": "local", "cwd": cwd, "command": "/usr/bin/true"})
assert json.loads(sys.stdin.readline()) == {"id": 42, "result": {"decision": "decline"}}
send(method="serverRequest/resolved", params={"threadId": "thread", "requestId": 42})
send(method="item/completed", params={"threadId": "thread", "turnId": "turn",
     "item": {"id": "item", "type": "commandExecution", "status": "declined"}})
send(method="item/completed", params={"threadId": "thread", "turnId": "turn",
     "item": {"type": "agentMessage", "text": "Declined."}})
send(method="turn/completed", params={"threadId": "thread", "turn": {"id": "turn", "status": "completed"}})
""")
    script.chmod(0o700)

    class MockPollingBot(Bot):
        events = Queue()

        def send_buttons(self, chat, text, buttons, *, plain_text):
            message_id = super().send_buttons(chat, text, buttons, plain_text=plain_text)
            self.events.put(self.callback(choice=1))
            return message_id

        def receive(self, cursor, timeout):
            try:
                return [self.events.get(timeout=timeout)], "update"
            except Empty:
                return [], cursor

    telegram = MockPollingBot()
    assert codex_telegram._run_process(str(script), telegram, "11", str(tmp_path.resolve()), "Task") == 0
    assert json.loads(capsys.readouterr().out) == "Declined."
    assert [edit[2].splitlines()[0] for edit in telegram.edits] == [
        "Decline sent · awaiting command result", "🚫 Command declined",
    ]


def test_operator_cli_does_not_pass_bot_token_to_codex(monkeypatch, capsys):
    import sys
    from types import SimpleNamespace

    token = "1234:" + "A" * 34
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(codex_telegram.userrun, "env_override", lambda: None)
    monkeypatch.setattr(codex_telegram.bot, "system_ca", lambda: "/etc/ssl/cert.pem")
    monkeypatch.setattr(codex_telegram.shutil, "which", lambda name: "/installed/bin/codex")
    monkeypatch.setattr(codex_telegram.getpass, "getpass", lambda prompt: token)
    calls = []

    def run(executable, channel, user, cwd, prompt, *, plan):
        assert not plan
        assert channel._token == token
        calls.append((executable, user, cwd, prompt))

    monkeypatch.setattr(codex_telegram, "_run_process", run)
    monkeypatch.setattr(codex_telegram, "check_telegram_chat", lambda channel, user: None)
    codex_telegram.main(SimpleNamespace(telegram_user="11", prompt="Task", plan=False))
    assert calls[0][0:2] == ("/installed/bin/codex", "11")
    assert calls[0][-1] == "Task"
    assert not any(token in field for field in calls[0])
    assert token not in capsys.readouterr().out


def test_operator_cli_rejects_channel_override_before_reading_token(monkeypatch):
    import sys
    from types import SimpleNamespace

    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(codex_telegram.userrun, "env_override", lambda: "STONER_TELEGRAM_API")
    monkeypatch.setattr(codex_telegram.getpass, "getpass", lambda prompt: pytest.fail("token was requested"))
    with pytest.raises(SystemExit, match="official API"):
        codex_telegram.main(SimpleNamespace(telegram_user="11", prompt="Task", plan=False))


def test_operator_can_read_korean_without_terminal_control_codes(bridge):
    app, _, _, _ = bridge
    frames = iter([
        {"id": "initialize", "result": {}},
        {"id": "thread", "result": {"thread": {"id": "thread"}, "cwd": CWD,
                                    "sandbox": {"type": "readOnly"}, "approvalPolicy": "on-request",
                                    "approvalsReviewer": "user"}},
        {"id": "turn", "result": {"turn": {"id": "turn"}}},
        {"method": "item/completed", "params": {"threadId": "thread", "turnId": "turn",
         "item": {"type": "agentMessage", "text": "승인 대기\x1b[31m\u202e"}}},
        {"method": "turn/completed", "params": {"threadId": "thread", "turn": {"id": "turn",
                                                                             "status": "completed"}}},
    ])
    output = []
    assert codex_telegram.run_turn(app, "Task", lambda _: ("rpc", next(frames)), output.append) == 0
    assert "승인 대기" in output[0]
    assert "\x1b" not in output[0]
    assert "\u202e" not in output[0]


@pytest.mark.parametrize("error, message", [
    (ChannelError("telegram getChat: HTTP 401 unauthorized"), "token"),
    (ChannelError("telegram getChat: HTTP 400 chat not found"), "Start"),
    (ChannelError("telegram getChat: other error"), "network"),
])
def test_telegram_startup_error_has_a_safe_actionable_message(error, message):
    from stoner.channels.telegram.bot import Telegram

    channel = Telegram("mock")

    def fail(*args):
        raise error

    channel._call = fail
    with pytest.raises(codex_telegram.ApprovalError, match=message):
        codex_telegram.check_telegram_chat(channel, "11")


def test_telegram_chat_must_be_the_selected_private_chat():
    from stoner.channels.telegram.bot import Telegram

    channel = Telegram("mock")
    channel._call = lambda *args: {"id": 11, "type": "group"}
    with pytest.raises(codex_telegram.ApprovalError, match="private chat"):
        codex_telegram.check_telegram_chat(channel, "11")

    channel._call = lambda *args: {"id": 11, "type": "private"}
    codex_telegram.check_telegram_chat(channel, "11")


def test_app_server_cancel_is_a_supported_one_shot_negative_decision(bridge):
    app, bot, sent, clock = bridge
    choices = ["accept", {"acceptWithExecpolicyAmendment": {"execpolicy_amendment": ["/usr/bin/true"]}}, "cancel"]
    app.offer(approval(0, availableDecisions=choices), "thread", "turn")
    assert [button[0] for button in bot.cards[0][2][0]] == ["Allow once", "Cancel"]
    assert app.click(bot.callback(choice=1))
    assert sent == [{"id": 0, "result": {"decision": "cancel"}}]
    app.offer(approval(1, availableDecisions=choices), "thread", "turn")
    clock[0] = 1000
    app.expire()
    assert sent[-1] == {"id": 1, "result": {"decision": "cancel"}}


def test_closed_card_buttons_are_explicitly_removed(monkeypatch):
    from stoner.channels.telegram.bot import Telegram

    bot = Telegram("mock")
    requests = []
    monkeypatch.setattr(bot, "_call", lambda method, payload, timeout: requests.append((method, payload)))
    bot.edit_message("11", "11:2", "✅ Command completed\nCommand: `true`", plain_text=True)
    assert requests[0][0] == "editMessageText"
    payload = requests[0][1]
    assert payload["text"] == "✅ Command completed\nCommand: `true`"
    assert payload["reply_markup"] == {"inline_keyboard": []}
    assert "parse_mode" not in payload


def test_click_is_not_replayed_if_telegram_cannot_edit_card(bridge, monkeypatch):
    app, bot, sent, _ = bridge
    app.offer(approval(), "thread", "turn")

    def fail(*args, **kwargs):
        raise ChannelError("edit failed")

    monkeypatch.setattr(bot, "edit_message", fail)
    assert app.click(bot.callback())
    assert not app.click(bot.callback())
    assert sent == [{"id": 0, "result": {"decision": "accept"}}]


def question(request_id=42, **params):
    return {
        "id": request_id, "method": "item/tool/requestUserInput",
        "params": {"threadId": "thread", "turnId": "turn", "itemId": "question-item",
                   "isBlocking": True, "questions": [{
                       "id": "color", "header": "Color", "question": "Which color?",
                       "isOther": True, "isSecret": False,
                       "options": [{"label": "Blue", "description": "First color"},
                                   {"label": "초록", "description": "Second color"}],
                   }], **params},
    }


def test_question_and_approval_have_distinct_responses(bridge):
    app, bot, sent, _ = bridge
    app.offer(approval(), "thread", "turn")
    app.offer_question(question(), "thread", "turn")
    assert "Which color?" in bot.cards[1][1]
    assert "초록" in bot.cards[1][1]
    assert "Free-text" in bot.cards[1][1]
    click = bot.callback(card=1, choice=1)
    _, token, _ = click.text.split(":")
    assert not app.click(replace(click, text=f"cas:{token}:accept"))
    assert not app.click(replace(click, author_id="22"))
    assert not app.click(replace(click, reply_to_ext="11:1"))
    assert not app.click(replace(click, reply_text="lookalike"))
    assert app.click(click)
    assert not app.click(click)
    assert app.click(bot.callback())
    assert sent == [
        {"id": 42, "result": {"answers": {"color": {"answers": ["초록"]}}}},
        {"id": 0, "result": {"decision": "accept"}},
    ]
    app.resolved(42)
    assert bot.edits[0][2].startswith("Answer sent")
    assert bot.edits[-1][2].startswith("Question closed in Codex")


@pytest.mark.parametrize("event", ["expired", "resolved", "closed", "failed_delivery"])
def test_question_lifecycle_never_supplies_an_answer(bridge, event):
    app, bot, sent, clock = bridge
    bot.fail = event == "failed_delivery"
    if event == "failed_delivery":
        with pytest.raises(codex_telegram.ApprovalError, match="start a new turn in interactive Codex"):
            app.offer_question(question(), "thread", "turn")
    else:
        app.offer_question(question(), "thread", "turn")
    if event == "resolved":
        app.resolved(42)
    elif event == "closed":
        app.close()
    elif event == "expired":
        clock[0] = 1000
        with pytest.raises(codex_telegram.ApprovalError, match="start a new turn in interactive Codex"):
            app.expire()
    if bot.cards:
        assert not app.click(bot.callback())
    assert app.next_deadline() is None
    assert sent == []


@pytest.mark.parametrize("params, details", [
    ({"turnId": "other"}, {}),
    ({"isBlocking": False}, {}),
    ({"autoResolutionMs": 10}, {}),
    ({"questions": []}, {}),
    ({}, {"isSecret": True}),
    ({}, {"options": None}),
    ({}, {"question": "Enter password=hunter2"}),
    ({}, {"header": "hidden\u202e"}),
    ({}, {"options": [{"label": "A", "description": ""}, {"label": "Ａ", "description": ""}]}),
])
def test_unsupported_question_is_not_exposed(bridge, params, details):
    app, bot, sent, _ = bridge
    req = question(**params)
    if details:
        req["params"]["questions"][0].update(details)
    with pytest.raises(codex_telegram.ApprovalError, match="start a new turn in interactive Codex"):
        app.offer_question(req, "thread", "turn")
    assert bot.cards == []
    assert sent == []


def test_replacement_connection_does_not_accept_previous_card(bridge):
    app, bot, sent, clock = bridge
    app.offer_question(question(), "thread", "turn")
    old = bot.callback()
    app.close()
    replacement = codex_telegram.Approvals(bot, "11", CWD, sent.append, lambda: clock[0])
    replacement.offer_question(question(), "thread", "turn")
    assert not replacement.click(old)
    assert sent == []


def test_plan_turn_routes_user_input(bridge):
    app, bot, sent, _ = bridge
    frames = iter([
        ("rpc", {"id": "initialize", "result": {}}),
        ("rpc", {"id": "thread", "result": {"thread": {"id": "thread"}, "cwd": CWD, "model": "model",
         "sandbox": {"type": "readOnly"}, "approvalPolicy": "on-request", "approvalsReviewer": "user"}}),
        ("rpc", {"id": "turn", "result": {"turn": {"id": "turn"}}}),
        ("rpc", question()),
        ("click", lambda: bot.callback(choice=1)),
        ("rpc", {"method": "serverRequest/resolved", "params": {"threadId": "thread", "requestId": 42}}),
        ("rpc", {"method": "turn/completed", "params": {"threadId": "thread",
                                                       "turn": {"id": "turn", "status": "completed"}}}),
    ])

    def read(_):
        kind, message = next(frames)
        return kind, message() if callable(message) else message

    assert codex_telegram.run_turn(app, "Ask a question", read, print, plan=True) == 0
    assert sent[3]["params"]["collaborationMode"] == {"mode": "plan", "settings": {"model": "model"}}
    assert sent[4] == {"id": 42, "result": {"answers": {"color": {"answers": ["초록"]}}}}


@pytest.mark.parametrize("event", ["unsupported", "expired", "failed_delivery"])
def test_turn_failure_does_not_send_a_question_response_or_restart(bridge, event):
    app, bot, sent, clock = bridge
    request = question()
    if event == "unsupported":
        request["params"]["questions"][0]["isSecret"] = True
    if event == "failed_delivery":
        bot.fail = True
    frames = iter([
        {"id": "initialize", "result": {}},
        {"id": "thread", "result": {"thread": {"id": "thread"}, "cwd": CWD,
                                    "sandbox": {"type": "readOnly"}, "approvalPolicy": "on-request",
                                    "approvalsReviewer": "user"}},
        {"id": "turn", "result": {"turn": {"id": "turn"}}},
        request,
    ])

    def read(_):
        frame = next(frames, None)
        if frame is not None:
            return "rpc", frame
        if event == "expired" and clock[0] == 0:
            clock[0] = 1000
            return "timeout", None
        pytest.fail("client continued reading after the question failure")

    with pytest.raises(codex_telegram.ApprovalError, match="start a new turn in interactive Codex"):
        codex_telegram.run_turn(app, "Ask a question", read, print)

    assert [frame["method"] for frame in sent] == ["initialize", "initialized", "thread/start", "turn/start"]
    assert app.next_deadline() is None


def test_private_stdio_terminates_without_answering_unsupported_question(tmp_path, monkeypatch):
    import subprocess
    import sys
    from threading import Event

    script = tmp_path / "fake-codex"
    script.write_text(f"#!{sys.executable}\n" + """
import json
from pathlib import Path
import sys

def read_id():
    return json.loads(sys.stdin.readline())["id"]

def send(**frame):
    print(json.dumps(frame), flush=True)

send(id=read_id(), result={})
sys.stdin.readline()
send(id=read_id(), result={"thread": {"id": "thread"}, "cwd": str(Path.cwd()),
                          "sandbox": {"type": "readOnly"}, "approvalPolicy": "on-request",
                          "approvalsReviewer": "user"})
send(id=read_id(), result={"turn": {"id": "turn"}})
send(id=42, method="item/tool/requestUserInput", params={
    "threadId": "thread", "turnId": "turn", "itemId": "question", "isBlocking": True,
    "questions": [{"id": "secret", "isSecret": True}],
})
if reply := sys.stdin.readline():
    Path("continued").write_text(reply)
    send(method="turn/completed", params={"threadId": "thread",
                                         "turn": {"id": "turn", "status": "completed"}})
""")
    script.chmod(0o700)
    children = []
    popen = subprocess.Popen

    def spawn(*args, **kwargs):
        process = popen(*args, **kwargs)
        children.append(process)
        return process

    monkeypatch.setattr(codex_telegram.subprocess, "Popen", spawn)

    class MockPollingBot(Bot):
        def receive(self, cursor, timeout):
            Event().wait(timeout)
            return [], cursor

    bot = MockPollingBot()
    with pytest.raises(codex_telegram.ApprovalError, match="start a new turn in interactive Codex"):
        codex_telegram._run_process(str(script), bot, "11", str(tmp_path.resolve()), "Task")

    assert len(children) == 1
    assert children[0].returncode is not None
    assert not (tmp_path / "continued").exists()
    assert bot.cards == []
