"""S9 one-time approvals: implementation details not covered by the contract tests (tests/test_operation_request.py)."""
import json
import os

from stoner import ingress, mailbox, mcp_server, oprequest, store
from tests.test_operation_request import (  # noqa: F401  (fixtures)
    T0, TTL, _fresh_listen, card, code_of, cycle, delivered, env, launcher, only, refuse_attach, send_fails, type_in)
from tests.test_userrun import group


def test_mcp_out_of_root_launch_becomes_a_request(env, launcher):  # noqa: F811
    res = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "send", "arguments": {
        "to": f"new:{env.outside}", "kind": "handoff", "body": "밖에서 할 일", "session": "disp"}}})["result"]
    text = res["content"][0]["text"]
    req = only(env)
    assert res["isError"] is True and "작업 폴더" in text and req["id"] in text
    assert req["kind"] == "launch" and req["requester"] == "disp" and launcher == []


def _approved_launch_handoff(env, monkeypatch, *argv) -> str:  # noqa: F811
    """작업 폴더 밖 `--to new` 거부 → 일회 승인 → 띄운 세션에 간 handoff ID."""
    send_fails(monkeypatch, "밖에서 할 일", "--kind", "handoff", "--to", f"new:{env.outside}", *argv)
    cycle(env, T0 + 1)
    type_in(env, group(1, code_of(env)), T0 + 30)
    (mid,) = env.conn.execute("SELECT id FROM message WHERE kind = 'handoff' AND sender = 'disp'").fetchone()
    return mid


def test_approved_launch_from_verified_dispatcher_keeps_assignment_mark(env, launcher, monkeypatch):  # noqa: F811
    """리뷰 #137 권장 1: 보낸 쪽 확인은 요청 시점 결과를 저장해 승인 뒤 전달에 씀. 진짜 dispatcher 면 표시 유지."""
    with env.conn:
        store.revive_session(env.conn, "disp", os.getpid())
    mid = _approved_launch_handoff(env, monkeypatch)
    assert only(env)["state"] == "approved" and len(launcher) == 1
    assert mailbox.assignment_mark(env.conn, "handoff", "disp", mid) == "dispatcher 작업 배정"


def test_approved_launch_impersonating_dispatcher_gets_no_mark(env, launcher, monkeypatch):  # noqa: F811
    """다른 세션이 --from 으로 dispatcher 를 적어 만든 요청은 사용자가 승인해도 확인 안 된 송신 그대로 (표시 없음).
    승인 시점의 호출 환경(listen)으로 다시 판정하지 않음."""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "agent-1")
    mid = _approved_launch_handoff(env, monkeypatch, "--from", "disp")
    assert only(env)["state"] == "approved" and len(launcher) == 1
    assert mailbox.assignment_mark(env.conn, "handoff", "disp", mid) is None


def test_approved_launch_with_an_old_environment_check_gets_no_mark(env, launcher):  # noqa: F811
    rid = oprequest.request_launch(env.conn, "disp", str(env.outside), "옛 요청", T0)
    with env.conn:
        payload = json.loads(env.conn.execute("SELECT payload FROM operation_request WHERE id = ?", (rid,)).fetchone()[0])
        del payload["sender_process_verified"]
        payload["sender_verified"] = True
        env.conn.execute("UPDATE operation_request SET payload = ?, payload_digest = ? WHERE id = ?",
                         (json.dumps(payload), oprequest._launch_digest(payload), rid))
    cycle(env, T0 + 1)
    type_in(env, group(1, code_of(env)), T0 + 30)
    (mid,) = env.conn.execute("SELECT id FROM message WHERE kind = 'handoff' AND sender = 'disp'").fetchone()
    assert only(env)["state"] == "approved" and len(launcher) == 1
    assert mailbox.assignment_mark(env.conn, "handoff", "disp", mid) is None


def test_request_without_stored_check_result_is_unverified(env, launcher, monkeypatch):  # noqa: F811
    """확인 결과가 없는 요청(이 기능 전에 만든 행)은 확인 안 됨으로 다룸 (모르면 표시 없음)."""
    rid = oprequest.request_launch(env.conn, "disp", str(env.outside), "옛 요청", T0)
    payload = json.loads(env.conn.execute("SELECT payload FROM operation_request WHERE id = ?", (rid,)).fetchone()[0])
    assert payload.get("sender_process_verified") is False  # 기본값도 False: 넘기지 않은 호출은 확인 안 됨

def test_run_no_declines_and_the_code_is_void(env, monkeypatch):  # noqa: F811
    refuse_attach(env, monkeypatch)
    cycle(env, T0 + 1)
    code = code_of(env).split()[-1]
    type_in(env, group(1, f"/run no {code}"), T0 + 10)
    assert only(env)["state"] == "declined" and only(env)["decided_by"]
    type_in(env, group(2, f"/run {code}"), T0 + 20)
    assert delivered(env) == [] and only(env)["state"] == "declined"
    assert env.ch.edits and all(code not in text for _, _, text in env.ch.edits)  # card rewritten without the code


def test_used_card_is_rewritten_and_listed_nowhere(env, monkeypatch):  # noqa: F811
    refuse_attach(env, monkeypatch)
    cycle(env, T0 + 1)
    assert oprequest.open_lines(env.conn)
    code = code_of(env)
    type_in(env, group(1, code), T0 + 30)
    assert len(delivered(env)) == 1 and oprequest.open_lines(env.conn) == []
    assert env.ch.edits and all(code.split()[-1] not in text for _, _, text in env.ch.edits)
    assert "보냄" in card(env)


def test_expired_request_is_never_presented(env, monkeypatch):  # noqa: F811
    refuse_attach(env, monkeypatch)
    cycle(env, T0 + TTL + 1)
    assert only(env)["state"] == "expired"
    assert not [t for t, _, _ in env.ch.sent]


def test_approved_launch_without_a_tab_is_not_called_launched(env, launcher, monkeypatch):  # noqa: F811
    """전에는 탭을 못 만들어도 "🚀 새 작업 세션 띄움" 이라고 해서, 승인한 사람도 dispatcher 도 일이 시작된 줄 알았음."""
    monkeypatch.setattr(ingress, "launch_error", lambda sid, wait=0, keep=False: "no herdr server is running")
    with env.conn:
        store.revive_session(env.conn, "disp", os.getpid())  # 확인된 dispatcher 라야 할 일이 생김
    mid = _approved_launch_handoff(env, monkeypatch)
    row = only(env)
    assert row["state"] == "approved" and row["result_ref"] == mid  # 넘긴 기록은 남음
    said = [str(x) for x in env.ch.sent if "no herdr server is running" in str(x)]
    (told,), = env.conn.execute("SELECT body FROM message WHERE sender = 'stoner' AND to_value = 'disp'").fetchall()
    assert len(said) == 1 and "띄움" not in said[0] and "stoner " not in said[0]
    task, = env.conn.execute("SELECT id FROM task WHERE handoff_id = ?", (mid,)).fetchone()
    assert "띄움" not in told and "no herdr server is running" in told
    # 작업 폴더 밖에서는 --supersedes 가 거절되므로 그렇게 하라고 하지 않음
    assert f"stoner task set {task} --state declined" in told and "--supersedes" not in told
