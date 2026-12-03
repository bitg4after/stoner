from contextlib import closing
from types import SimpleNamespace

import pytest

from stoner import agents, codex_telegram, ingress, mailbox, store, tabs

SID = "11111111-2222-3333-4444-555555555555"
DISPATCHER = "22222222-3333-4444-5555-666666666666"
NOW = 100


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_HOME", str(tmp_path / "stoner"))
    monkeypatch.delenv("STONER_DB", raising=False)
    monkeypatch.setattr(store, "work_root", lambda: str(tmp_path))
    from stoner import mcp_server

    monkeypatch.setattr(mcp_server.time, "time", lambda: NOW)
    monkeypatch.setattr(ingress, "spawn", lambda *_a, **_kw: pytest.fail("native launch"))
    with closing(store.connect()) as conn:
        with conn:
            store.insert_session(conn, DISPATCHER, "codex", "test", [], str(tmp_path), None, NOW)
            conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', ?, ?)",
                         (DISPATCHER, NOW))
        yield conn


def publish(to, text="Perform isolated work"):
    from stoner import mcp_server

    return mcp_server.call("send", {"session": DISPATCHER, "to": to, "kind": "handoff", "body": text})


def test_new_worker_claims_real_dispatched_handoff(db, tmp_path):
    from stoner.codex_worker import MailboxHandoff

    publish(f"new-app-server:{tmp_path}")
    mid, placeholder = db.execute("SELECT id, to_value FROM message WHERE kind = 'handoff'").fetchone()
    assert placeholder.startswith("app-server-")
    work = MailboxHandoff(mid, str(tmp_path), None, clock=lambda: NOW)
    work.preflight()
    prompt = work.prepare(SID, 123)
    assert mid in prompt and "Perform isolated work" in prompt
    assert store.session_exists(db, SID)
    assert db.execute("SELECT to_value, state FROM message WHERE id=?", (mid,)).fetchone() == (SID, "submitted")
    assert db.execute("SELECT status FROM delivery WHERE message_id=?", (mid,)).fetchone() == ("dispatching",)
    work.accept()
    assert db.execute("SELECT status, acked_at FROM delivery WHERE message_id=?", (mid,)).fetchone() == ("delivered", NOW)
    assert db.execute("SELECT state FROM message WHERE id=?", (mid,)).fetchone() == ("accepted",)
    work.reply("Work result")
    assert db.execute("SELECT sender, to_value, body FROM message WHERE reply_to=?", (mid,)).fetchone() == (
        SID, DISPATCHER, "Work result",
    )
    work.close()
    assert db.execute("SELECT ended_at, app_server_pid FROM agent_session WHERE session_id=?", (SID,)).fetchone() == (NOW, None)
    with pytest.raises(codex_telegram.ApprovalError):
        work.preflight()


@pytest.mark.parametrize("reason", [None, "live", "unknown", "busy", "wait", "unclosed", "cwd", "guarded"])
def test_resume_only_claims_unowned_idle_stoner_worker(db, tmp_path, monkeypatch, reason):
    from stoner.codex_worker import MailboxHandoff

    with db:
        store.insert_session(db, SID, "codex", "test", [], str(tmp_path), None, NOW - 5)
        tabs.record_work(db, SID, NOW - 5)
        if reason != "unclosed":
            store.touch_session(db, SID, NOW - 1, ended=True, turn_end=True)
        if reason == "busy":
            db.execute("UPDATE agent_session SET last_prompt_at=? WHERE session_id=?", (NOW, SID))
        if reason == "wait":
            db.execute("INSERT INTO session_wait (session_id, since, reason) VALUES (?, ?, 'permission')", (SID, NOW))
    publish(f"session:{SID}")
    mid = db.execute("SELECT id FROM message WHERE kind='handoff'").fetchone()[0]
    if reason == "guarded":
        with db:
            db.execute("INSERT INTO message_guard (message_id, peer) VALUES (?, ?)", (mid, "peer"))
    cwd = tmp_path / "elsewhere" if reason == "cwd" else tmp_path
    live = SimpleNamespace(pids={SID: 777} if reason == "live" else {},
                           agents=set() if reason == "unknown" else {"codex"})
    monkeypatch.setattr(agents, "live_sessions", lambda: live)
    work = MailboxHandoff(mid, str(cwd), SID, clock=lambda: NOW)
    if reason:
        with pytest.raises(codex_telegram.ApprovalError):
            work.preflight()
        assert db.execute("SELECT COUNT(*) FROM delivery").fetchone()[0] == 0
    else:
        work.preflight()
        work.claim_resume(123)
        work.prepare(SID, 123)
        work.close()
        # An ambiguous RPC transport failure must not silently retry through either runtime.
        assert mailbox.pending_for(db, SID, NOW) == []
        with pytest.raises(codex_telegram.ApprovalError):
            work.preflight()


@pytest.mark.parametrize("resume", [False, True, "mismatch"])
def test_mcp_handoff_reaches_real_stdio_worker_with_same_stoner_identity(db, tmp_path, monkeypatch, resume):
    from queue import Queue
    import sys

    from stoner.codex_worker import MailboxHandoff
    from .test_codex_telegram import Bot

    if resume:
        with db:
            store.insert_session(db, SID, "codex", "test", [], str(tmp_path), None, NOW - 5)
            tabs.record_work(db, SID, NOW - 5)
            store.touch_session(db, SID, NOW - 1, ended=True, turn_end=True)
        monkeypatch.setattr(agents, "live_sessions", lambda: SimpleNamespace(pids={}, agents={"codex"}))
        publish(f"session:{SID}", "Handle existing worker message")
    else:
        publish(f"new-app-server:{tmp_path}", "Handle new worker message")
    mid = db.execute("SELECT id FROM message WHERE kind='handoff'").fetchone()[0]
    relay = codex_telegram.ListenerCallbacks("11")
    received = Queue()

    class Telegram(Bot):
        name = "telegram"

        def send_buttons(self, *args, **kwargs):
            # By card publication, the original turn/start response has confirmed this delivery.
            state = db.execute("SELECT state FROM message WHERE id=?", (mid,)).fetchone()[0]
            assert state == "accepted"
            result = super().send_buttons(*args, **kwargs)
            click = self.callback()
            assert relay.route(click)
            assert relay.route(click)
            return result

        def answer_callback(self, callback_id, text):
            super().answer_callback(callback_id, text)
            received.put(text)

    script = tmp_path / "codex"
    script.write_text(f"#!{sys.executable}\n" + f"""
import json
from pathlib import Path
import sys

def read():
    return json.loads(sys.stdin.readline())

def send(**frame):
    print(json.dumps(frame), flush=True)

send(id=read()["id"], result={{}})
read()
cwd = str(Path.cwd())
request = read()
thread = {SID!r} if {resume!r} != "mismatch" else "different"
assert request["method"] == ("thread/resume" if {bool(resume)!r} else "thread/start")
send(id=request["id"], result={{"thread": {{"id": thread, "status": {{"type": "idle"}}}}, "cwd": cwd,
                               "sandbox": {{"type": "readOnly"}}, "approvalPolicy": "on-request",
                               "approvalsReviewer": "user"}})
if {resume!r} == "mismatch":
    assert not sys.stdin.readline()
    sys.exit(0)
turn = read()
assert turn["params"]["threadId"] == thread
Path("prompt").write_text(turn["params"]["input"][0]["text"])
send(id=turn["id"], result={{"turn": {{"id": "original-turn"}}}})
send(id=42, method="item/commandExecution/requestApproval",
     params={{"kind": "command", "threadId": thread, "turnId": "original-turn", "itemId": "item",
             "environmentId": "local", "cwd": cwd, "command": "/usr/bin/true"}})
decision = read()
assert decision == {{"id": 42, "result": {{"decision": "accept"}}}}
send(method="item/completed", params={{"threadId": thread, "turnId": "original-turn",
     "item": {{"id": "item", "type": "commandExecution", "status": "completed"}}}})
send(method="item/completed", params={{"threadId": thread, "turnId": "original-turn",
     "item": {{"id": "reply", "type": "agentMessage", "text": "Verified work result"}}}})
send(method="turn/completed", params={{"threadId": thread, "turn": {{"id": "original-turn", "status": "completed"}}}})
""")
    script.chmod(0o700)
    work = MailboxHandoff(mid, str(tmp_path), SID if resume else None, clock=lambda: NOW)
    ch = Telegram()

    def run():
        return codex_telegram._run_process(
            str(script), ch, "11", str(tmp_path), None, listener_callbacks=relay,
            resume_thread=work.resume_thread, handoff=work,
        )

    if resume == "mismatch":
        with pytest.raises(codex_telegram.ResumeUnavailable):
            run()
        assert not (tmp_path / "prompt").exists()
        assert [m.id for m in mailbox.pending_for(db, SID, NOW)] == [mid]
        assert db.execute("SELECT ended_at, app_server_pid FROM agent_session WHERE session_id=?", (SID,)).fetchone() == (NOW - 1, None)
        return
    assert run() == 0
    prompt = (tmp_path / "prompt").read_text()
    assert SID in prompt and mid in prompt
    assert f"Handle {'existing' if resume else 'new'} worker message" in prompt
    assert received.get_nowait() == "Decision sent to Codex"
    assert received.empty()
    assert db.execute("SELECT to_value, state FROM message WHERE id=?", (mid,)).fetchone() == (SID, "accepted")
    assert db.execute("SELECT sender, to_value, body FROM message WHERE reply_to=?", (mid,)).fetchone() == (
        SID, DISPATCHER, "Verified work result",
    )
