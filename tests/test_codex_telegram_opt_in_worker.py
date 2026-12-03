from dataclasses import replace
import json
import stat

import pytest

from stoner import codex_telegram
from .test_codex_telegram import Bot, CWD, approval


def initial_frames():
    return [
        ("rpc", {"id": "initialize", "result": {}}),
        ("rpc", {"id": "thread", "result": {
            "thread": {"id": "worker-thread"}, "cwd": CWD, "sandbox": {"type": "readOnly"},
            "approvalPolicy": "on-request", "approvalsReviewer": "user",
        }}),
        ("rpc", {"id": "turn", "result": {"turn": {"id": "turn-one"}}}),
    ]


def finish(turn, status="completed"):
    return ("rpc", {"method": "turn/completed", "params": {
        "threadId": "worker-thread", "turn": {"id": turn, "status": status},
    }})


def run(frames, tmp_path, bot, *, clock=None):
    sent = []
    frames = iter(frames)

    def read(_):
        kind, payload = next(frames)
        return kind, payload() if callable(payload) else payload

    with codex_telegram.worker_receipt(
        tmp_path / "worker.jsonl", CWD,
    ) as record:
        app = codex_telegram.Approvals(bot, "11", CWD, sent.append, clock or (lambda: 0))
        try:
            status = codex_telegram.run_turn(
                app, "First work", read, print, follow_up="Follow-up work", record=record,
            )
        except codex_telegram.ApprovalError as exc:
            status = str(exc)
    events = [json.loads(line) for line in (tmp_path / "worker.jsonl").read_text().splitlines()]
    return status, sent, events


def test_opt_in_two_turns_reuse_binding_and_record_only_posted_cards(tmp_path):
    bot = Bot()
    item_one = approval(7, threadId="worker-thread", turnId="turn-one")
    item_two = approval(8, threadId="worker-thread", turnId="turn-two")
    frames = [
        *initial_frames(), ("rpc", item_one),
        ("click", lambda: replace(bot.callback(), author_id="99")),
        ("click", lambda: bot.callback()),
        ("click", lambda: bot.callback()),
        finish("turn-one"),
        ("rpc", {"id": "turn:2", "result": {"turn": {"id": "turn-two"}}}),
        ("rpc", item_two), ("click", lambda: bot.callback()),
        ("click", lambda: bot.callback(card=1)), finish("turn-two"),
    ]

    status, sent, events = run(frames, tmp_path, bot)
    assert status == 0
    starts = [frame for frame in sent if frame.get("method") == "turn/start"]
    assert [(f["id"], f["params"]["threadId"], f["params"]["input"][0]["text"]) for f in starts] == [
        ("turn", "worker-thread", "First work"), ("turn:2", "worker-thread", "Follow-up work"),
    ]
    assert [frame for frame in sent if "result" in frame] == [
        {"id": 7, "result": {"decision": "accept"}}, {"id": 8, "result": {"decision": "accept"}},
    ]
    assert [(e["request_id"], e["message_id"]) for e in events if e["event"] == "card_posted"] == [
        (7, "11:1"), (8, "11:2"),
    ]
    assert [e["turn"] for e in events if e["event"] == "completed"] == ["turn-one", "turn-two"]


@pytest.mark.parametrize("outcome", ["closed", "delivery", "decline", "expired", "resolved"])
def test_failed_first_turn_leaves_followup_unstarted(tmp_path, outcome):
    bot = Bot()
    clock = [0]
    mark = approval(7, threadId="worker-thread", turnId="turn-one")
    frames = initial_frames()
    if outcome == "closed":
        frames += [("closed", "App Server connection closed")]
    elif outcome == "delivery":
        bot.fail = True
        frames += [("rpc", mark), finish("turn-one")]
    elif outcome == "decline":
        frames += [("rpc", mark), ("click", lambda: bot.callback(choice=1)), finish("turn-one")]
    elif outcome == "resolved":
        frames += [
            ("rpc", mark),
            ("rpc", {"method": "serverRequest/resolved",
                     "params": {"threadId": "worker-thread", "requestId": 7}}),
            ("click", lambda: bot.callback()),
            finish("turn-one"),
        ]
    else:
        def advance():
            clock[0] = 1000
            return None
        frames += [("rpc", mark), ("timeout", advance), finish("turn-one")]

    status, sent, events = run(frames, tmp_path, bot, clock=lambda: clock[0])
    assert isinstance(status, str)
    assert sum(frame.get("method") == "turn/start" for frame in sent) == 1
    assert events[0] == {"event": "queued", "slots": 2}
    assert "First work" not in json.dumps(events)
    assert "Follow-up work" not in json.dumps(events)
    assert not any(event.get("slot") == 2 for event in events)
    assert any(event["event"] == "card_posted" for event in events) == (outcome in ("decline", "expired", "resolved"))
    assert events[-1]["event"] == "stopped"


def test_receipt_is_private_and_cannot_be_reopened_for_replay(tmp_path):
    state = tmp_path / "worker.jsonl"
    with codex_telegram.worker_receipt(state, CWD):
        assert stat.S_IMODE(state.stat().st_mode) == 0o600
    before = state.read_bytes()
    with pytest.raises(codex_telegram.ApprovalError):
        with codex_telegram.worker_receipt(state, CWD):
            pytest.fail("existing receipt should never be reused")
    assert state.read_bytes() == before


def test_receipt_is_kept_outside_the_workspace(tmp_path):
    state = tmp_path / "worker.jsonl"
    with pytest.raises(codex_telegram.ApprovalError):
        with codex_telegram.worker_receipt(state, str(tmp_path)):
            pytest.fail("receipt may not be written inside the workspace")
    assert not state.exists()


def test_cli_requires_both_worker_options_before_requesting_bot_token(monkeypatch):
    import sys
    from types import SimpleNamespace

    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(codex_telegram.userrun, "env_override", lambda: None)
    monkeypatch.setattr(codex_telegram.bot, "system_ca", lambda: True)
    monkeypatch.setattr(codex_telegram.getpass, "getpass", lambda *_: pytest.fail("token requested"))
    args = SimpleNamespace(telegram_user="11", prompt="First", plan=False, follow_up="Second")
    with pytest.raises(SystemExit, match="Use --follow-up and --worker-receipt together"):
        codex_telegram.main(args)


@pytest.mark.parametrize("issue", [None, "missing", "different", "active", "cwd", "policy", "closed", "timeout"])
def test_resume_verifies_saved_identity_before_sending_the_prompt(issue):
    frames = initial_frames()
    result = frames[1][1]["result"]
    result["thread"]["status"] = {"type": "idle"}
    clock = [0]
    if issue == "closed":
        frames[1] = ("closed", "App Server connection closed")
    if issue == "timeout":
        frames[1] = ("timeout", None)
    if issue == "missing":
        frames[1] = ("rpc", {"id": "thread", "error": {"code": -32602}})
    if issue == "different":
        result["thread"]["id"] = "different-thread"
    if issue == "active":
        result["thread"]["status"] = {"type": "active"}
    if issue == "cwd":
        result["cwd"] = "/other"
    if issue == "policy":
        result["approvalsReviewer"] = "guardian"
    frames += [finish("turn-one")]
    sent = []
    app = codex_telegram.Approvals(Bot(), "11", CWD, sent.append, clock=lambda: clock[0])
    stream = iter(frames)

    def read(_):
        frame = next(stream)
        if frame[0] == "timeout":
            clock[0] += 31
        return frame

    kwargs = {"resume_thread": "worker-thread"}
    if issue is None:
        assert codex_telegram.run_turn(app, "Fresh work", read, print, **kwargs) == 0
    else:
        with pytest.raises(codex_telegram.ResumeUnavailable):
            codex_telegram.run_turn(app, "Fresh work", read, print, **kwargs)
    assert [request["params"] for request in sent if request["method"] == "thread/resume"] == [
        {"threadId": "worker-thread"},
    ]
    assert not any(request["method"] == "thread/start" for request in sent)
    assert any(request["method"] == "turn/start" for request in sent) is (issue is None)
