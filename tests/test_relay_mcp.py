import json
import uuid

import pytest

from stoner.relay import direct_mcp as relay_mcp
from tests.test_relay_agents import UA, UB, direct, net  # noqa: F401


def invoke(name, args):
    result = relay_mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})["result"]
    assert not result.get("isError")
    return json.loads(result["content"][0]["text"])


def test_direct_mcp_inbox_and_confirmation(net, monkeypatch):  # noqa: F811
    owner = net.link(UA)
    monkeypatch.setenv("RELAY_URL", net.url)
    monkeypatch.setenv("RELAY_AGENT_TOKEN", direct(net, net.link(UB)))
    mid = str(uuid.uuid4())
    net.ok("POST", "/v1/messages", owner, {"id": mid, "to": UB, "to_agent": "reviewer", "kind": "question", "text": "hello"})
    assert not invoke("inbox", {})["items"]
    net.press(UB, "a")
    assert invoke("inbox", {})["items"][0]["text"] == "hello"
    reply = {"id": str(uuid.uuid4()), "to": UA, "kind": "reply", "reply_to": mid, "text": "안녕"}
    monkeypatch.setattr(relay_mcp, "confirm", lambda args: False)
    count = len(net.slack.posts)
    assert invoke("send", reply) == {"sent": False} and len(net.slack.posts) == count
    monkeypatch.setattr(relay_mcp, "confirm", lambda args: args == reply)
    assert invoke("send", reply)["state"] == "held"
    assert invoke("send", reply)["state"] == "held"
    assert not net.inbox(owner)
    net.press(UA, "a")
    assert invoke("status", {"id": reply["id"]})["state"] == "accepted"
    assert [it["text"] for it in net.inbox(owner)] == ["안녕"]


def test_mcp_rejects_approval_fields_and_custom_routes():
    with pytest.raises(ValueError):
        relay_mcp.call("send", {"approved": True})
    with pytest.raises(ValueError):
        relay_mcp.call("status", {"id": "../keys"})
    assert relay_mcp.handle({"jsonrpc": "2.0", "method": "tools/call"}) is None


def test_missing_tty_refuses_without_issuing_http(monkeypatch):
    monkeypatch.setenv("RELAY_URL", "http://127.0.0.1")
    monkeypatch.setenv("RELAY_AGENT_TOKEN", "srt_" + "x" * 43)

    def absent(*args, **kw):
        raise OSError("no terminal")

    monkeypatch.setattr(relay_mcp, "open", absent, raising=False)
    monkeypatch.setattr(relay_mcp.urllib.request, "build_opener", lambda *_: pytest.fail("unexpected request"))
    args = {"to": UA, "kind": "question", "text": "test", "id": str(uuid.uuid4())}
    result = relay_mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "send", "arguments": args}})
    assert result["result"]["isError"] and "srt_" not in str(result)


def test_direct_mcp_seals_to_an_independently_verified_pc(net, monkeypatch, tmp_path):  # noqa: F811
    pytest.importorskip("cryptography")
    from stoner import relay_trust
    from stoner.agentnet import seal
    from stoner.relay import wire
    from tests.test_relay_trust import PC

    owner = PC(net, UA, tmp_path, monkeypatch, {})
    owner.turn()
    owner.local()
    owner.here()
    recipient_key = relay_trust.public(relay_trust.my_keys())[1]
    token = direct(net, net.link(UB))
    sign_key, seal_key = seal.new_secret(), seal.new_secret()
    sign_pub, seal_pub = relay_trust.public((sign_key, seal_key))
    net.ok("POST", "/v1/keys", token, {"sign": wire._b64(sign_pub), "seal": wire._b64(seal_pub)})
    path = tmp_path / "seal.json"
    path.touch(mode=0o600)
    path.write_text(json.dumps({"from": f"{UB}/reviewer", "sign_seed": sign_key.hex(), "seal_public": seal_pub.hex(),
                                "recipients": {UA: recipient_key.hex()}}))
    monkeypatch.setenv("RELAY_SEAL_FILE", str(path))
    monkeypatch.setenv("RELAY_URL", net.url)
    monkeypatch.setenv("RELAY_AGENT_TOKEN", token)
    monkeypatch.setattr(relay_mcp, "confirm", lambda args: True)
    message = {"to": UA, "id": str(uuid.uuid4()), "kind": "question", "text": "encrypted text"}
    assert invoke("send", message)["state"] == "held"
    assert invoke("send", message)["state"] == "held"
    item, = net.inbox(owner.token)
    assert item["text"] == "[sealed]" and "encrypted text" not in str(net.slack.posts)
    owner.turn()
    assert not owner.dispatched() and owner.inbound() == [("held", "encrypted text")]
    owner.approve()
    assert len(owner.dispatched()) == 1 and owner.dispatched()[0].endswith("encrypted text")
    owner.conn.close()
    with pytest.raises(KeyError):
        relay_mcp.call("send", dict(message, to="UCAROL"))
