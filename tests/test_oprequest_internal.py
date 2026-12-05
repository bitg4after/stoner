"""S9 one-time approvals: implementation details not covered by the contract tests (tests/test_operation_request.py)."""
from stoner import mcp_server, oprequest
from tests.test_operation_request import (  # noqa: F401  (fixtures)
    T0, TTL, _fresh_listen, card, code_of, cycle, delivered, env, launcher, only, refuse_attach, type_in)
from tests.test_userrun import group


def test_mcp_out_of_root_launch_becomes_a_request(env, launcher):  # noqa: F811
    res = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "send", "arguments": {
        "to": f"new:{env.outside}", "kind": "handoff", "body": "밖에서 할 일", "session": "disp"}}})["result"]
    text = res["content"][0]["text"]
    req = only(env)
    assert res["isError"] is True and "작업 폴더" in text and req["id"] in text
    assert req["kind"] == "launch" and req["requester"] == "disp" and launcher == []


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
