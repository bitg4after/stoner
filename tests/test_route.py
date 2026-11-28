"""작업 세션 발신의 dispatcher 경유 (mailbox.via_dispatcher, CLI·MCP send)."""
import json
import sys

import pytest

from stoner import cli, hook, ingress, mailbox, mcp_server, store
from stoner.channels import Inbound

OWNER = "111"


class FakeChannel:
    name = "telegram"

    def __init__(self):
        self.queue: list[Inbound] = []

    def receive(self, cursor, timeout):
        items, self.queue = self.queue, []
        return items, str(int(cursor or 0) + len(items))

    def reply(self, thread_ref, text, reply_to_ext, footer=None, files=()):
        return f"{thread_ref}:999"


def msg(n, text) -> Inbound:
    return Inbound("telegram", f"55:{n}", "55", OWNER, "me", text, None, False, True)


def ingest(conn, ch, *items, now=100.0):
    ch.queue.extend(items)
    got, cursor = ch.receive(ingress.get_cursor(conn, ch.name), 0)
    return ingress.ingest(conn, got, cursor, ch.name, now)


def start_session(sid, now=10.0, cwd="/tmp"):
    hook.handle("claude", {"session_id": sid, "hook_event_name": "SessionStart", "cwd": cwd}, now)


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    c = store.connect()
    with c:
        store.set_setting(c, "telegram_allowed_users", OWNER)
    for sid in ("disp", "work", "other"):
        start_session(sid)
    with c:
        ingress.assign(c, "disp", 50.0)
    return c


def _row(conn, msg_id):
    return conn.execute("SELECT to_type, to_value, body, reply_to FROM message WHERE id = ?", (msg_id,)).fetchone()


def _cli(monkeypatch, capsys, sid, *argv):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sid)
    monkeypatch.setattr(sys, "argv", ["stoner", "send", *argv])
    cli.main()
    out = capsys.readouterr()
    return out.out.split()[0], out.err


def _to_session(conn, sid):
    """role:dispatcher 는 맡은 세션 주소로 바로 바뀜."""
    return ("session", store.resolve_session(conn, sid))


def test_work_session_to_channel_goes_to_dispatcher(conn, monkeypatch, capsys):
    mid, err = _cli(monkeypatch, capsys, "work", "끝났음", "--to", "channel:telegram")
    to_type, to_value, body, _ = _row(conn, mid)
    assert (to_type, to_value) == _to_session(conn, "disp")
    assert body.splitlines()[0] == "[경유 요청 → channel:telegram]" and body.endswith("끝났음")
    assert "dispatcher 경유" in err


def test_work_session_to_other_session_and_broadcast(conn, monkeypatch, capsys):
    for target in ("session:other", "broadcast", "agent:codex", "ticket:ABC-1"):
        mid, _ = _cli(monkeypatch, capsys, "work", "리뷰 부탁", "--to", target)
        to_type, to_value, body, _ = _row(conn, mid)
        assert (to_type, to_value) == _to_session(conn, "disp"), target
        assert target in body.splitlines()[0]


def test_reply_to_external_via_dispatcher_keeps_reply_to(conn, monkeypatch, capsys):
    ch = FakeChannel()
    (_, r), = ingest(conn, ch, msg(1, "할 일"))  # dispatcher 행
    mid, _ = _cli(monkeypatch, capsys, "work", "결과", "--reply", r.message_id)
    to_type, to_value, body, reply_to = _row(conn, mid)
    assert (to_type, to_value) == _to_session(conn, "disp")
    assert body.startswith(f"[경유 요청 → channel:telegram · 답장 #{r.message_id}]")
    assert reply_to == r.message_id


def test_exceptions_keep_address(conn, monkeypatch, capsys):
    ch = FakeChannel()
    # dispatcher 본인
    mid, err = _cli(monkeypatch, capsys, "disp", "안내", "--to", "channel:telegram")
    assert _row(conn, mid)[:2] == ("channel", "telegram") and err == ""
    # 작업 세션 → dispatcher (세션 주소·역할 주소), 자기 자신
    for target in ("session:disp", "role:dispatcher", "session:work"):
        mid, _ = _cli(monkeypatch, capsys, "work", "질문", "--to", target)
        assert not _row(conn, mid)[2].startswith("[경유 요청"), target
    # 사용자가 채널에서 이 세션으로 바로 보낸 말(/to·직접 대화)에 대한 답장은 채널로
    (_, r), = ingest(conn, ch, msg(2, "/to session:work 이거 봐줘"))
    assert _row(conn, r.message_id)[:2] == ("session", "work")
    mid, _ = _cli(monkeypatch, capsys, "work", "봤음", "--reply", r.message_id)
    assert _row(conn, mid)[:2] == ("channel", "telegram")
    # --from user (세션 아님)
    mid, _ = _cli(monkeypatch, capsys, "work", "메모", "--to", "session:other", "--from", "user")
    assert _row(conn, mid)[:2] == ("session", "other")


def test_setting_off_and_no_dispatcher(conn, monkeypatch, capsys):
    with conn:
        store.set_setting(conn, mailbox.ROUTE_SETTING, "off")
    mid, _ = _cli(monkeypatch, capsys, "work", "x", "--to", "session:other")
    assert _row(conn, mid)[:2] == ("session", "other")
    with conn:
        store.set_setting(conn, mailbox.ROUTE_SETTING, "on")
        ingress.unassign(conn)
    mid, _ = _cli(monkeypatch, capsys, "work", "x", "--to", "session:other")  # listen 을 안 쓰는 환경
    assert _row(conn, mid)[:2] == ("session", "other")


def test_attachments_become_paths_for_dispatcher(conn):
    r = mailbox.via_dispatcher(conn, "work", "channel", "telegram", "보고서", attach=["/tmp/a.html"])
    assert (r.to_type, r.to_value, r.attach) == ("role", "dispatcher", ())
    assert r.body.endswith("첨부: /tmp/a.html")


def test_long_body_warns_but_sends(conn, monkeypatch, capsys):
    mid, err = _cli(monkeypatch, capsys, "disp", "가" * 601, "--to", "channel:telegram")
    assert _row(conn, mid)[:2] == ("channel", "telegram")
    assert "길다: 601자 (> 600)" in err
    with conn:
        store.set_setting(conn, mailbox.WARN_SETTING, "0")
    _, err = _cli(monkeypatch, capsys, "disp", "가" * 601, "--to", "channel:telegram")
    assert err == ""


def test_mcp_send_redirects_and_reports(conn):
    out = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": "send", "arguments": {"to": "session:other", "body": "부탁",
                                                                      "session": "work"}}})
    assert out["result"]["isError"] is False
    text = json.dumps(out["result"], ensure_ascii=False)
    assert "dispatcher 경유: session:other" in text
    row = conn.execute("SELECT to_type, to_value, body FROM message WHERE sender = 'work'").fetchone()
    assert row[:2] == _to_session(conn, "disp") and row[2].startswith("[경유 요청 → session:other]")


def _send(conn, sender, to, refs=(), kind="event"):
    with conn:
        mid = mailbox.send(conn, kind=kind, sender=sender, to_type="session", to_value=to, body="b", now=60.0,
                           refs=refs)
    return conn.execute("SELECT kind, priority, state FROM message WHERE id = ?", (mid,)).fetchone(), mid


def test_event_to_dispatcher_wakes_it(conn):
    # #c5114a7e: dispatcher 에 바로 보낸 event 가 쉬는 dispatcher 를 못 깨워 묻힘
    (kind, priority, _), mid = _send(conn, "work", "disp")
    assert (kind, priority) == ("event", "wake")
    assert [m.id for m in mailbox.pending_for(conn, "disp", 70.0) if mailbox.wake_eligible(m)] == [mid]
    # 다른 세션으로 가는 event 는 그대로
    assert _send(conn, "work", "other")[0][:2] == ("event", "normal")


def test_dispatcher_relaying_handoff_without_kind_stays_handoff(conn):
    # #85f266a8: dispatcher 가 handoff(#cac472d2) 를 --kind 없이 중계해 event 가 되어 받는 세션이 안 깨어남
    (_, _, _), req = _send(conn, "work", "disp", kind="handoff")
    assert _send(conn, "disp", "other", refs=[f"#{req}"])[0] == ("handoff", "normal", "submitted")
    # handoff 가 아닌 ref, ref 없음, dispatcher 가 아닌 발신자는 그대로
    (_, _, _), note = _send(conn, "work", "disp")
    assert _send(conn, "disp", "other", refs=[note])[0][0] == "event"
    assert _send(conn, "disp", "other")[0][0] == "event"
    assert _send(conn, "work", "other", refs=[req])[0][0] == "event"


def test_prompt_tells_dispatcher_to_relay_as_handoff():
    for lang in ("ko", "en"):
        rule7 = next(l for l in ingress.DISPATCHER_PROMPT[lang].splitlines() if l.startswith("7."))
        assert "--kind handoff" in rule7
