import json
import os
import subprocess
import sys

import pytest

from stoner import hook, mcp_server, store


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    monkeypatch.setattr(hook, "agent_pid", lambda agent: os.getpid())
    d = tmp_path / "DP-1-x"
    d.mkdir()
    (d / ".git").write_text("gitdir: /x")
    for sid, agent in (("c1", "claude"), ("c2", "claude")):
        hook.handle(agent, {"session_id": sid, "hook_event_name": "SessionStart", "cwd": str(d)}, 10.0)
    return d


def call(name, **args):
    resp = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                              "params": {"name": name, "arguments": args}})
    return resp["result"]["content"][0]["text"]


def test_initialize_and_list():
    init = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init["result"]["serverInfo"]["name"] == "stoner"
    names = {t["name"] for t in mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]}
    assert names == {"status", "who", "tag", "goal", "send", "inbox", "ack", "report", "memo", "memos", "memo_done", "memo_edit",
                     "search", "task", "bug_draft"}
    assert mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_handoff_roundtrip(db):
    assert "c1" in call("who") and "c2" in call("who")
    sent = call("send", body="리뷰 부탁", to="session:c2", kind="handoff", session="c1")
    msg_id = sent.split("#")[1].split()[0]
    conn = store.connect()
    from stoner import mailbox
    with conn:
        mailbox.mark_delivered(conn, [msg_id], "c2", "hook-inject", 20.0)
    assert "리뷰 부탁" in call("inbox", session="c2")
    assert "accepted" in call("ack", id=msg_id, state="accepted", session="c2")
    reply = call("send", body="LGTM", to="broadcast", reply_to=msg_id, session="c2")
    assert reply.startswith("보냄")
    row = conn.execute("SELECT kind, to_type, to_value FROM message WHERE reply_to = ?", (msg_id,)).fetchone()
    assert row == ("reply", "session", "c1")


def test_unknown_tool_is_error():
    resp = mcp_server.handle({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "nope"}})
    assert resp["error"]["code"] == -32602


def test_stdio_process(tmp_path):
    env = {**os.environ, "STONER_DB": str(tmp_path / "db.sqlite"), "PYTHONPATH": "src"}
    lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
             {"jsonrpc": "2.0", "method": "notifications/initialized"},
             {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
    r = subprocess.run([sys.executable, "-c", "from stoner.cli import main; main()", "mcp"],
                       input="\n".join(json.dumps(x) for x in lines) + "\n", capture_output=True, text=True, env=env)
    out = [json.loads(x) for x in r.stdout.splitlines()]
    assert [o["id"] for o in out] == [1, 2]


def test_report_tool_returns_template_html_path(tmp_path, monkeypatch):
    from stoner import mcp_server
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    monkeypatch.setenv("HOME", str(tmp_path))
    names = [x["name"] for x in mcp_server.tools()]
    assert "report" in names
    out = mcp_server.call("report", {"kind": "weekly"})
    path = out.splitlines()[0].split(": ", 1)[1]
    assert path.endswith(".html") and open(path).read().startswith("<!doctype html>") and "# " in out


def test_memo_roundtrip(db, monkeypatch):
    conn = store.connect()
    with conn:  # 지금 위치가 DP-1 worktree 안이면 메모가 DP-1 에 붙음
        conn.execute("INSERT INTO worktree (path, repo, branch, work_unit_id, first_seen_at, last_seen_at) "
                     "VALUES (?, 'r', 'feature/DP-1', 'DP-1', 0, 0)", (str(db),))
    monkeypatch.chdir(db)
    saved = call("memo", body="배포 후 lag 다시 확인\n대시보드 기준", session="c1")
    assert saved.startswith("메모 남김") and "[DP-1] 배포 후 lag 다시 확인" in saved
    call("memo", body="ADR 링크 고치기", ticket="DP-7")
    listed = call("memos")
    assert "배포 후 lag" in listed and "대시보드 기준" in listed and "[DP-7]" in listed
    assert "ADR" not in call("memos", ticket="DP-1") and "ADR" in call("memos", query="ADR")
    memo_id = int(saved.split("#")[1].split()[0])
    assert "메모 고침" in call("memo_edit", id=memo_id, body="배포 후 lag·에러율 확인\n대시보드 기준")
    assert "에러율" in call("memos", ticket="DP-1")
    assert call("memo_done", id=memo_id).startswith("✓")
    assert "배포 후 lag" not in call("memos") and "배포 후 lag" in call("memos", include_done=True)
    row = conn.execute("SELECT author, worktree_path FROM memo WHERE id = ?", (memo_id,)).fetchone()
    assert row == ("c1", str(db))
