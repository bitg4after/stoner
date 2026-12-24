"""A human-launched Top owns exactly one App Server thread. All RPC frames are in-memory."""

import time

import pytest

from stoner import codex_telegram, top_codex, top_web_write


@pytest.fixture
def owner(tmp_path):
    sent = []
    managed = top_codex.Thread(str(tmp_path), sent.append)
    managed.initialize()
    assert sent[-1]["method"] == "initialize"
    managed.read({"id": sent[-1]["id"], "result": {}})
    assert sent[-1]["method"] == "thread/start"
    managed.read(
        {
            "id": sent[-1]["id"],
            "result": {
                "thread": {"id": "th"},
                "cwd": str(tmp_path),
                "approvalPolicy": "on-request",
                "approvalsReviewer": "user",
                "sandbox": {"type": "workspaceWrite"},
            },
        }
    )
    return managed, sent


def start(owner):
    m, sent = owner
    m.post({**m.target(), "mode": "start", "body": "begin"})
    m.read({"id": sent[-1]["id"], "result": {"turn": {"id": "t1"}}})
    return m, sent


def event(method, **kwargs):
    return {"method": method, "params": {"threadId": "th", "turnId": "t1", **kwargs}}


def command(m, number=1, cmd="pwd", **kw):
    return {
        "id": number,
        **event(
            codex_telegram.APPROVAL,
            kind="command",
            itemId=f"cmd-{number}",
            cwd=m.cwd,
            environmentId="local",
            command=cmd,
            availableDecisions=["accept", "decline"],
            **kw,
        ),
    }


def test_only_owner_can_steer_and_queue_after_success(owner):
    m, sent = start(owner)
    target = m.target()
    with pytest.raises(top_web_write.Rejected):
        m.post({**target, "mode": "steer", "turn": "another", "body": "wrong"})
    m.post({**target, "mode": "steer", "body": "현재 작업"})
    assert sent[-1]["params"] == {"expectedTurnId": "t1", "threadId": "th", "input": [{"type": "text", "text": "현재 작업"}]}
    m.read({"id": sent[-1]["id"], "result": {"turnId": "t1"}})
    m.post({**m.target(), "mode": "queue", "body": "다음 작업"})
    assert sent[-1]["method"] == "turn/steer"
    m.read(event("item/completed", item={"type": "agentMessage", "text": "완료", "id": "item1"}))
    assert m.history[-1]["subject"] == "완료"
    m.read(event("turn/completed", turn={"id": "t1", "status": "completed"}))
    assert sent[-1]["method"] == "turn/start" and sent[-1]["params"]["input"][0]["text"] == "다음 작업"
    with pytest.raises(top_web_write.Rejected):
        m.post({**target, "mode": "steer", "body": "late"})
    m.close()
    with pytest.raises(top_web_write.Rejected):
        m.post({**target, "mode": "start", "body": "reconnect"})


def test_failed_turn_never_implicitly_starts_next(owner):
    m, sent = start(owner)
    m.post({**m.target(), "mode": "queue", "body": "hold for review"})
    count = len(sent)
    m.read(event("turn/completed", turn={"id": "t1", "status": "failed"}))
    assert len(sent) == count and m.turn is None
    assert any(row["subject"] == "hold for review" and row["stage"] == "held" for row in m.history)


def test_human_decision_is_separate_from_text_and_result(owner):
    m, sent = start(owner)
    m.read(command(m))
    (token,) = m.pending
    assert m.overlay("responses", "ko")[0]["ask"]["token"] == token
    with pytest.raises(top_web_write.Rejected):
        m.post({"token": "other", "answer": "y"})
    m.post({"token": token, "answer": "y"})
    assert sent[-1] == {"id": 1, "result": {"decision": "accept"}}
    assert not m.pending
    with pytest.raises(top_web_write.Rejected):
        m.post({"token": token, "answer": "y"})
    m.read(event("serverRequest/resolved", requestId=1))
    assert all(row["stage"] != "completed" for row in m.history)
    m.read(event("item/completed", item={"id": "cmd-1", "type": "commandExecution", "status": "failed"}))
    assert m.history[-1]["stage"] == "failed"


def test_read_scope_is_exact_revocable_bounded_and_not_a_session_grant(owner):
    m, sent = start(owner)
    m.read(command(m))
    (token,) = m.pending
    m.post({"token": token, "answer": "scope"})
    assert sent[-1]["result"] == {"decision": "accept"}
    assert m.scope["left"] == 2
    m.read(command(m, 2, "ls"))
    (other,) = m.pending
    m.post({"token": other, "answer": "n"})
    assert sent[-1]["result"]["decision"] == "decline"
    for i in (3, 4):
        m.read(command(m, i))
        assert sent[-1] == {"id": i, "result": {"decision": "accept"}}
    assert not m.scope
    m.read(command(m, 5))
    (token,) = m.pending
    m.post({"token": token, "answer": "scope"})
    m.post({"revoke": m.scope["id"]})
    m.read(command(m, 6))
    assert len(m.pending) == 1 and not m.scope
    (token,) = m.pending
    m.post({"token": token, "answer": "scope"})
    m.expire(time.time() + 16 * 60)
    assert not m.scope
    m.read(command(m, 7, "python -m pytest"))
    (token,) = m.pending
    with pytest.raises(top_web_write.Rejected):
        m.post({"token": token, "answer": "scope"})
    m.read(event("serverRequest/resolved", requestId=7))
    assert not m.pending


def test_managed_rejects_extra_permissions_and_stale_question(owner):
    m, sent = start(owner)
    m.read(command(m, 1, additionalPermissions={"network": {"enabled": True}}))
    assert not m.pending and sent[-1]["result"]["decision"] == "decline"
    m.read(command(m, 2, networkApprovalContext={"host": "example.org"}))
    assert not m.pending
    m.read(
        {
            "id": 3,
            **event(
                codex_telegram.QUESTION,
                isBlocking=True,
                itemId="q1",
                questions=[
                    {
                        "id": "question",
                        "header": "Test",
                        "question": "Choose",
                        "options": [{"label": "Yes", "description": "A"}, {"label": "No", "description": "B"}],
                    }
                ],
            ),
        }
    )
    (token,) = m.pending
    m.post({"token": token, "answer": "2"})
    assert sent[-1] == {"id": 3, "result": {"answers": {"question": {"answers": ["No"]}}}}
    m.read(command(m, 4))
    (token,) = m.pending
    m.expire(time.time() + 150)
    assert not m.pending and sent[-1]["result"]["decision"] == "decline"
    with pytest.raises(top_web_write.Rejected):
        m.post({"token": token, "answer": "y"})


def test_no_operator_no_weak_sandbox_no_request(monkeypatch, tmp_path):
    sent = []
    m = top_codex.Thread(str(tmp_path), sent.append)
    m.initialize()
    m.read({"id": sent[-1]["id"], "result": {}})
    m.read(
        {
            "id": sent[-1]["id"],
            "result": {
                "thread": {"id": "bad"},
                "sandbox": {"type": "dangerFullAccess"},
                "cwd": str(tmp_path),
                "approvalPolicy": "never",
                "approvalsReviewer": "user",
            },
        }
    )
    assert m.closed and not m.thread
    monkeypatch.setenv("CODEX_THREAD_ID", "test-agent")
    with pytest.raises(SystemExit):
        top_codex.run(str(tmp_path), 1)


def test_real_shell_wrapper_retains_exact_scope_and_cancel_semantics(owner):
    m, sent = start(owner)
    wrapper = "/bin/zsh -lc pwd"
    frame = command(m, 1, wrapper)
    frame["params"]["availableDecisions"] = ["accept", {"acceptWithExecpolicyAmendment": {"execpolicy_amendment": ["pwd"]}}, "cancel"]
    m.read(frame)
    ask = m.overlay("tasks", "en")[0]["ask"]
    assert ask["repeatable"] and ask["cancelsTurn"]
    with pytest.raises(ValueError):
        m.post({"token": ask["token"], "answer": "scoped"})
    m.post({"token": ask["token"], "answer": "scope"})
    assert sent[-1]["result"] == {"decision": "accept"}
    m.read(command(m, 2, "pwd"))
    (token,) = m.pending
    m.post({"token": token, "answer": "n"})
    m.read(command(m, 3, wrapper))
    assert sent[-1] == {"id": 3, "result": {"decision": "accept"}}
    assert m.scope["left"] == 1
    m.read(event("turn/completed", turn={"id": "t1", "status": "interrupted"}))
    assert not m.scope and not m.pending


@pytest.mark.parametrize(
    "text",
    [
        "/bin/zsh -lc 'pwd; pwd'",
        "/usr/local/bin/zsh -lc pwd",
        "/bin/sh -c $(pwd)",
        "pwd\nls",
        "/bin/zsh -lc 'pwd' ls",
        "/bin/zsh -lc 'wc -l ../secret'",
        "ls .env",
        "ls -la .git",
    ],
)
def test_repeat_scope_does_not_parse_arbitrary_shell(text, tmp_path):
    assert not top_codex.repeatable(text, str(tmp_path))


def test_plan_mode_pins_the_model_and_normal_start_switches_back(owner):
    m, sent = owner
    m.model = "mock"
    m.post({**m.target(), "mode": "plan", "body": "ask me first"})
    assert sent[-1]["params"]["collaborationMode"] == {"mode": "plan", "settings": {"model": "mock"}}
    m.read({"id": sent[-1]["id"], "result": {"turn": {"id": "t1"}}})
    m.read(event("turn/completed", turn={"id": "t1", "status": "completed"}))
    m.post({**m.target(), "mode": "start", "body": "go ahead"})
    assert sent[-1]["params"]["collaborationMode"]["mode"] == "default"


def test_decision_resolved_and_command_status_are_separate(owner):
    m, sent = start(owner)
    m.read(command(m))
    (token,) = m.pending
    m.post({"token": token, "answer": "y"})
    assert [i["stage"] for i in m.history][-1] == "decided"
    m.read(event("serverRequest/resolved", requestId=1))
    assert [i["stage"] for i in m.history][-1] == "resolved"
    m.read(event("item/completed", item={"id": "cmd-1", "type": "commandExecution", "status": "completed"}))
    assert m.history[-1]["stage"] == "completed" and "pwd" in m.history[-1]["subject"]
    assert not m.pending and sent[-1] == {"id": 1, "result": {"decision": "accept"}}


def test_confirmation_change_disconnect_and_request_timeout_do_not_replay(owner, monkeypatch):
    m, sent = start(owner)
    m.read(command(m))
    (first,) = m.pending
    m.read(event("serverRequest/resolved", requestId=1))
    assert not m.pending
    with pytest.raises(top_web_write.Rejected):
        m.post({"token": first, "answer": "y"})
    m.post({**m.target(), "mode": "queue", "body": "queued"})
    m.post({**m.target(), "mode": "steer", "body": "steer"})
    length = len(sent)
    now = time.monotonic()
    monkeypatch.setattr(top_codex.time, "monotonic", lambda: now + 60)
    m.expire(time.time())
    assert m.closed and not m.pending and not m.queued
    assert [i["stage"] for i in m.history][-2:] == ["held", "held"]
    m.read(event("turn/completed", turn={"id": "t1", "status": "completed"}))
    assert len(sent) == length


def test_app_server_stdio_connects_before_showing_ui_and_holds_on_eof(monkeypatch, tmp_path):
    """The child only speaks the fixture protocol. No browser, login, model, or Stoner DB."""
    import subprocess
    import sys

    child = """
import json, sys
def respond(f, result):
    print(json.dumps({"id":f["id"],"result":result}),flush=True)
for line in sys.stdin:
    frame=json.loads(line)
    method=frame["method"]
    if method=="initialize":
        respond(frame,{})
    elif method=="thread/start":
        assert frame["params"]["ephemeral"] is True
        respond(frame,{"thread":{"id":"fixture"},"cwd":frame["params"]["cwd"],"sandbox":{"type":"readOnly"},
                       "approvalsReviewer":"user","approvalPolicy":"on-request"})
    elif method=="turn/start":
        assert frame["params"]["threadId"]=="fixture"
        break
"""

    class Web:
        stopping = False
        token = "only-for-test"
        origin = "http://127.0.0.1:1"
        sent = False

        def handle_request(self):
            assert self.codex.thread == "fixture"
            if self.codex.closed:
                self.stopping = True
            elif not self.sent:
                self.sent = True
                self.codex.post({**self.codex.target(), "mode": "start", "body": "test"})
            assert time.monotonic() < deadline
            time.sleep(0.01)

    web = Web()
    opened = []
    monkeypatch.setattr(top_codex.top_web, "open_browser", lambda url: opened.append(url) or True)
    deadline = time.monotonic() + 5
    with subprocess.Popen([sys.executable, "-c", child], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
        try:
            top_codex._serve(web, proc, str(tmp_path))
        finally:
            if proc.poll() is None:
                proc.terminate()
    assert opened == [f"{web.origin}/#{web.token}"]
    assert web.codex.closed and web.codex.history[-1]["stage"] == "held"
    assert not web.codex.pending and not web.codex.requests


@pytest.mark.parametrize("other", [True, False])
def test_text_answer_requires_explicit_other_on_the_current_non_secret_question(owner, other):
    m, sent = start(owner)
    question = {
        "id": "where",
        "header": "Pick one",
        "question": "어디까지 할까요?",
        "isOther": other,
        "options": [{"label": "A", "description": "one"}, {"label": "B", "description": "two"}],
    }
    m.read({"id": 14, **event(codex_telegram.QUESTION, isBlocking=True, itemId="q", questions=[question])})
    (token,) = m.pending
    assert m.overlay("responses", "ko")[0]["ask"]["other"] is other
    with pytest.raises(ValueError):
        m.post({"token": token, "text": ""})
    if not other:
        with pytest.raises(ValueError):
            m.post({"token": token, "text": "something else"})
        assert m.pending
        return
    m.post({"token": token, "text": "세 번째\n선택"})
    assert sent[-1] == {"id": 14, "result": {"answers": {"where": {"answers": ["세 번째\n선택"]}}}}
    with pytest.raises(top_web_write.Rejected):
        m.post({"token": token, "text": "duplicate"})
    m.read(command(m))
    (permission,) = m.pending
    with pytest.raises(ValueError):
        m.post({"token": permission, "text": "y"})
    assert permission in m.pending and not m.scope


def test_a_risky_command_takes_the_word_here_too(owner):
    m, sent = start(owner)
    m.read(command(m, 1, "/bin/zsh -lc 'pip install requests'"))
    (token,) = m.pending
    assert m.overlay("responses", "en")[0]["ask"]["danger"]
    before = len(sent)
    for more in ({}, {"confirm": "yes"}):
        for answer in ("y", "scope"):
            with pytest.raises(top_web_write.Rejected):
                m.post({"token": token, "answer": answer, **more})
    assert len(sent) == before and token in m.pending
    m.post({"token": token, "answer": "y", "confirm": "allow"})
    assert sent[-1] == {"id": 1, "result": {"decision": "accept"}}
    m.read(command(m, 2, "/bin/zsh -lc 'pip install requests'"))
    (token,) = m.pending
    m.post({"token": token, "answer": "n"})  # a refusal is taken at once
    m.read(command(m, 3, "frobnicate --all"))
    ask = m.overlay("responses", "en")[0]["ask"]
    assert ask["unknown"] and "danger" not in ask
