import json
import os
import pty
import select
import subprocess
import sys
import termios
import time
import uuid

import pytest

from stoner.relay import direct_mcp as relay_mcp
from tests.test_relay_agents import UA, UB, direct, net  # noqa: F401


@pytest.fixture
def rust_binary():
    if not (path := os.environ.get("RELAY_MCP_BIN")):
        pytest.skip("set RELAY_MCP_BIN to the standalone Rust binary")
    return path


def test_rust_protocol_and_missing_terminal(rust_binary, net):  # noqa: F811
    net.link(UA)
    token = direct(net, net.link(UB))
    env = {"RELAY_URL": net.url, "RELAY_AGENT_TOKEN": token, "PATH": ""}
    msg = {"id": str(uuid.uuid4()), "to": UA, "kind": "question", "text": "안녕"}
    requests = [{"jsonrpc": "2.0", "id": i, "method": method}
                for i, method in enumerate(["initialize", "ping", "tools/list", "unknown"])]
    requests.append({"jsonrpc": "2.0", "method": "notifications/initialized"})
    before = len(net.slack.posts)
    for args in (msg, dict(msg, approved=True)):
        requests.append({"jsonrpc": "2.0", "id": len(requests), "method": "tools/call",
                         "params": {"name": "send", "arguments": args}})
    lines = "".join(json.dumps(req) + "\n" for req in requests)
    result = subprocess.run([rust_binary], input=lines, capture_output=True, text=True, env=env,
                            timeout=5, check=True, start_new_session=True)
    assert token not in result.stdout + result.stderr
    responses = [json.loads(line) for line in result.stdout.splitlines()]
    assert responses[:4] == [relay_mcp.handle(req) for req in requests[:4]]
    assert len(responses) == 6 and all(r["result"]["isError"] for r in responses[4:])
    assert len(net.slack.posts) == before


@pytest.fixture(params=["python", "rust"])
def invoke(request, monkeypatch):
    # Start on first call, after the test has set up its temporary relay and keys.
    process = None
    if request.param == "rust":
        binary = request.getfixturevalue("rust_binary")
        master, slave = pty.openpty()
        attr = termios.tcgetattr(slave)
        attr[3] &= ~termios.ECHO
        termios.tcsetattr(slave, termios.TCSANOW, attr)

    def call(name, args, *, approve=True, error=False):
        nonlocal process
        req = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
        if request.param == "python":
            monkeypatch.setattr(relay_mcp, "confirm", lambda preview: approve and preview == args)
            result = relay_mcp.handle(req)["result"]
        else:
            if process is None:
                # Give the child a controlling terminal separate from the MCP pipes.
                setup = ("import os, sys, fcntl, termios; "
                         "fcntl.ioctl(int(sys.argv[1]), termios.TIOCSCTTY, 0); os.execv(sys.argv[2], sys.argv[2:])")
                process = subprocess.Popen([sys.executable, "-c", setup, str(slave), binary], start_new_session=True,
                                           pass_fds=(slave,), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            process.stdin.write(json.dumps(req).encode() + b"\n")
            process.stdin.flush()
            if name == "send":
                prompt = b""
                while b"Type SEND to confirm:" not in prompt:
                    assert select.select([master], [], [], 5)[0], prompt
                    prompt += os.read(master, 4096)
                assert args["id"].encode() in prompt
                os.write(master, b"SEND\n" if approve else b"cancel\n")
            assert select.select([process.stdout], [], [], 5)[0]
            result = json.loads(process.stdout.readline())["result"]
        assert bool(result.get("isError")) == error
        if error:
            return
        return json.loads(result["content"][0]["text"])

    yield call
    if request.param == "rust":
        try:
            if process:
                process.stdin.close()
                assert process.wait(timeout=5) == 0
        finally:
            os.close(slave)
            os.close(master)


def test_direct_mcp_inbox_and_confirmation(net, monkeypatch, invoke):  # noqa: F811
    owner = net.link(UA)
    monkeypatch.setenv("RELAY_URL", net.url)
    monkeypatch.setenv("RELAY_AGENT_TOKEN", direct(net, net.link(UB)))
    mid = str(uuid.uuid4())
    net.ok("POST", "/v1/messages", owner, {"id": mid, "to": UB, "to_agent": "reviewer", "kind": "question", "text": "hello"})
    assert not invoke("inbox", {})["items"]
    net.press(UB, "a")
    assert invoke("inbox", {})["items"][0]["text"] == "hello"
    reply = {"id": str(uuid.uuid4()), "to": UA, "kind": "reply", "reply_to": mid, "text": "안녕"}
    count = len(net.slack.posts)
    assert invoke("send", reply, approve=False) == {"sent": False} and len(net.slack.posts) == count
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


@pytest.mark.parametrize("sender", [UA, UB])
def test_direct_mcp_seals_to_an_independently_verified_pc(net, monkeypatch, tmp_path, invoke, sender):  # noqa: F811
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
    token = direct(net, owner.token if sender == UA else net.link(sender))
    sign_key, seal_key = seal.new_secret(), seal.new_secret()
    sign_pub, seal_pub = relay_trust.public((sign_key, seal_key))
    net.ok("POST", "/v1/keys", token, {"sign": wire._b64(sign_pub), "seal": wire._b64(seal_pub)})
    addr = f"{sender}/reviewer"
    fp = wire.fingerprint(addr, sign_pub, seal_pub)
    assert relay_trust.verify(owner.conn, owner.relay, addr, fp, time.time()) == "verified"
    path = tmp_path / "seal.json"
    path.touch(mode=0o600)
    path.write_text(json.dumps({"from": addr, "sign_seed": sign_key.hex(), "seal_public": seal_pub.hex(),
                                "recipients": {UA: recipient_key.hex()}}))
    monkeypatch.setenv("RELAY_SEAL_FILE", str(path))
    monkeypatch.setenv("RELAY_URL", net.url)
    monkeypatch.setenv("RELAY_AGENT_TOKEN", token)
    message = {"to": UA, "id": str(uuid.uuid4()), "kind": "question", "text": "encrypted text"}
    assert invoke("send", message)["state"] == "held"
    assert invoke("send", message)["state"] == "held"
    item, = net.inbox(owner.token)
    assert item["text"] == "[sealed]" and "encrypted text" not in str(net.slack.posts)
    owner.turn()
    if sender != UA:
        assert not owner.dispatched() and owner.inbound() == [("held", "encrypted text")]
        owner.approve()
    assert len(owner.dispatched()) == 1 and owner.dispatched()[0].endswith("encrypted text")
    owner.conn.close()
    invoke("send", dict(message, to="UCAROL"), error=True)
