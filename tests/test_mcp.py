import json
import os
import subprocess
import sys

import pytest

from stoner import hook, mailbox, mcp_server, store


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
                     "search", "task", "bug_draft", "routine"}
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


@pytest.mark.parametrize(("args", "cli_args", "reason"), [
    ({"to": "session:deadbeefmissing"}, ["--to", "session:deadbeefmissing"], "missing"),
    ({"to": "session:c2", "kind": "handoff", "tags": ["undefined-tag"]},
     ["--to", "session:c2", "--kind", "handoff", "--tag", "undefined-tag"], "undefined-tag"),
    ({"to": "broadcast", "reply_to": "absent"}, ["--reply", "absent"], "absent"),
])
def test_send_failure_precedes_any_success_output(db, args, cli_args, reason):
    proc = subprocess.run([sys.executable, "-m", "stoner.entry", "send", *cli_args, "body"],
                          capture_output=True, text=True)
    assert proc.returncode == 1 and not proc.stdout
    assert proc.stderr.splitlines()[0].startswith("전송 실패")
    assert reason in proc.stderr.splitlines()[0]
    result = mcp_server.handle({"id": 1, "method": "tools/call", "params": {
        "name": "send", "arguments": {**args, "body": "body"},
    }})["result"]
    assert result["isError"] and reason in result["content"][0]["text"].splitlines()[0]
    with store.connect() as conn:
        assert not conn.execute("SELECT 1 FROM message WHERE body = 'body'").fetchone()


def test_unknown_tool_is_error():
    resp = mcp_server.handle({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "nope"}})
    assert resp["error"]["code"] == -32602


def routine(operation, **arguments):
    return mcp_server.handle({"id": 1, "method": "tools/call", "params": {
        "name": "routine", "arguments": {"operation": operation, "arguments": arguments, "session": "c1"},
    }})["result"]


def test_routine_internal_send_and_reply(db):
    sent = routine("send", to="session:c2", body="internal")
    assert not sent["isError"]
    message_id = sent["content"][0]["text"].split("#")[1].split()[0]
    response = mcp_server.call("routine", {"operation": "send", "session": "c2",
                                          "arguments": {"reply_to": message_id, "body": "internal reply"}})
    assert response.startswith("보냄")
    with store.connect() as conn:
        assert conn.execute("SELECT to_type, to_value, body FROM message WHERE reply_to = ?", (message_id,)).fetchone() == (
            "session", "c1", "internal reply")


@pytest.mark.parametrize("tool", ["send", "routine"])
def test_mcp_reply_choices_and_invalid_input(db, tool):
    request = call("send", to="session:c1", body="original", session="c2").split("#")[1].split()[0]
    options = [{"label": "Use existing"}, {"label": "Replace", "impact": "Rebuild"}]
    choices = {"question": "Which approach?", "options": options}
    args = {"reply_to": request, "body": "Choose an approach?", "choices": choices}
    if tool == "routine":
        result = routine("send", **args)
    else:
        result = mcp_server.handle({"id": 1, "method": "tools/call", "params": {
            "name": "send", "arguments": {**args, "session": "c1"},
        }})["result"]
    assert not result["isError"]
    msg_id = result["content"][0]["text"].split("#")[1].split()[0]
    with store.connect() as conn:
        mailbox.mark_delivered(conn, [msg_id], "c2", "hook-inject", 20.0)
    assert "1. Use existing\n    2. Replace — Rebuild" in call("inbox", session="c2")
    bad = routine("send", **{**args, "choices": {**choices, "options": [{"label": "Same"}, {"label": "same"}]}})
    assert bad["isError"] and "distinct labels" in bad["content"][0]["text"]
    with store.connect() as conn:
        assert conn.execute("SELECT count(*) FROM message WHERE reply_to = ?", (request,)).fetchone() == (1,)


def test_native_inbox_renders_reply_choices(db, native_dir, monkeypatch):
    request = call("send", to="session:c1", body="original", session="c2").split("#")[1].split()[0]
    choices = {"question": "Which approach?", "options": [
        {"label": "Keep", "recommended": True}, {"label": "Change", "impact": "New setup"},
    ]}
    sent = call("send", reply_to=request, body="Choose an approach?", choices=choices, session="c1")
    msg_id = sent.split("#")[1].split()[0]
    with store.connect() as conn:
        mailbox.mark_delivered(conn, [msg_id], "c2", "hook-inject", 20.0)
    monkeypatch.setenv("STONER_PYTHON", "/missing-python")
    request = {"id": 1, "method": "tools/call", "params": {"name": "inbox", "arguments": {"session": "c2"}}}
    proc = subprocess.run([str(native_dir / "stoner-mcp")], input=json.dumps(request) + "\n",
                          capture_output=True, text=True, check=True)
    assert json.loads(proc.stdout)["result"]["content"][0]["text"] == call("inbox", session="c2")


@pytest.mark.parametrize("to", ["channel:telegram", "user:someone", "net:external", "new", "broadcast"])
def test_routine_send_denies_noninternal_destinations(db, to):
    assert routine("send", to=to, body="blocked")["isError"]
    with store.connect() as conn:
        assert not conn.execute("SELECT 1 FROM message WHERE body = 'blocked'").fetchone()


def test_routine_send_denies_reply_to_external_channel(db):
    from stoner import mailbox

    with store.connect() as conn:
        external = mailbox.send(conn, kind="event", sender="external:telegram", to_type="session", to_value="c1",
                                body="request", now=10.0, external_ok=True)
    assert routine("send", to="session:c2", reply_to=external, body="blocked")["isError"]
    with store.connect() as conn:
        assert not conn.execute("SELECT 1 FROM message WHERE reply_to = ?", (external,)).fetchone()


def test_routine_reuses_tag_assignment_and_goal_check(db):
    from stoner import goals, tasks

    with store.connect() as conn:
        goals.add(conn, "rollout-checklist", "Ship the release", "2099-12-31", ["Verify tests"], 10.0)
        task = str(tasks.add(conn, "Release work", 10.0, owner="c1"))

    assert not routine("tag", action="list")["isError"]
    assert not routine("tag", action="show", name="rollout-checklist")["isError"]
    assert not routine("tag", action="add", tags=["rollout-checklist"], task=task)["isError"]
    assert not routine("tag", action="remove", tags=["rollout-checklist"], task=task)["isError"]
    assert not routine("goal", action="show", name="rollout-checklist")["isError"]
    assert not routine("goal", action="check", name="rollout-checklist", key_result=1, evidence="Test output")["isError"]
    with store.connect() as conn:
        goal = goals.get(conn, "rollout-checklist")
        assert goal["state"] == "open"
        assert goal["krs"][0]["evidence"] == "Test output"


def test_routine_memo_only_changes_ordinary_memos(db):
    saved = routine("memo", title="ordinary memo", body="", kind="pending")
    assert not saved["isError"]
    memo_id = int(saved["content"][0]["text"].split("#")[1].split()[0])
    assert not routine("memo_edit", id=memo_id, body="updated")["isError"]
    assert not routine("memo_done", id=memo_id)["isError"]
    assert not routine("memo_done", id=memo_id, undo=True)["isError"]
    with store.connect() as conn:
        conn.execute("UPDATE memo SET kind = 'approved' WHERE id = ?", (memo_id,))
    assert routine("memo", title="approval attempt", body="", kind="approved")["isError"]
    assert routine("memo_edit", id=memo_id, body="blocked", kind="note")["isError"]
    assert routine("memo_done", id=memo_id)["isError"]
    with store.connect() as conn:
        assert conn.execute("SELECT body, kind, done_at FROM memo WHERE id = ?", (memo_id,)).fetchone() == (
            "updated", "approved", None)


@pytest.mark.parametrize(("operation", "action"), [
    ("tag", "define"), ("tag", "merge"), ("tag", "retire"),
    ("goal", "add"), ("goal", "set"), ("goal", "done"), ("goal", "drop"),
    ("report", None), ("query", None),
])
def test_routine_rejects_protected_and_unknown_operations(db, operation, action):
    assert routine(operation, action=action)["isError"]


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
    saved = call("memo", title="배포 후 lag 다시 확인", body="대시보드 기준", session="c1")
    assert saved.startswith("메모 남김") and "[DP-1] 배포 후 lag 다시 확인" in saved
    call("memo", title="ADR 링크 고치기", body="", ticket="DP-7")
    listed = call("memos")
    assert "배포 후 lag 다시 확인  (+1줄)" in listed and "[DP-7]" in listed
    assert "대시보드 기준" not in listed
    assert "대시보드 기준" in call("memos", id=1)
    assert "ADR" not in call("memos", ticket="DP-1") and "ADR" in call("memos", query="ADR")
    memo_id = int(saved.split("#")[1].split()[0])
    assert "메모 고침" in call("memo_edit", id=memo_id, body="배포 후 lag·에러율 확인\n대시보드 기준")
    assert "에러율" in call("memos", ticket="DP-1")
    assert call("memo_done", id=memo_id).startswith("✓")
    assert "배포 후 lag" not in call("memos") and "배포 후 lag" in call("memos", include_done=True)
    row = conn.execute("SELECT author, worktree_path FROM memo WHERE id = ?", (memo_id,)).fetchone()
    assert row == ("c1", str(db))


def _fake_python(path, text):
    path.write_text("#!/bin/sh\ncat >/dev/null\n"
                    f"echo '{{\"jsonrpc\":\"2.0\",\"id\":1,\"result\":{{\"content\":[{{\"type\":\"text\",\"text\":\"{text}\"}}],"
                    "\"isError\":false}}'\n")
    path.chmod(0o755)


@pytest.mark.parametrize("launched_from", ["opt", "cellar"])
def test_native_mcp_after_brew_upgrade_uses_new_python_and_warns(tmp_path, native_dir, launched_from):
    """#234: 업그레이드(opt 링크가 새 Cellar 를 가리킴) 뒤에도 떠 있던 stoner-mcp 는 옛 Cellar 의 python 대신 지금 설치의
    python 으로 넘기고, 도구 결과에 옛 버전 안내를 붙임. 등록 명령이 opt 경로든 Cellar 경로든."""
    import shutil
    import time
    cellar = tmp_path / "Cellar/stoner"
    for version in ("0.2.3", "0.2.5"):
        bin_dir = cellar / version / "libexec/bin"
        bin_dir.mkdir(parents=True)
        shutil.copy2(native_dir / "stoner-mcp", bin_dir / "stoner-mcp")
        _fake_python(bin_dir / "python", "OLD" if version == "0.2.3" else "NEW")
        (bin_dir.parent / ".stoner-homebrew").write_text(f"{tmp_path}/opt/stoner\n")  # formula 가 적는 opt 경로
    (tmp_path / "opt").mkdir()
    opt = tmp_path / "opt/stoner"
    opt.symlink_to(cellar / "0.2.3")
    env = {k: v for k, v in os.environ.items() if k != "STONER_PYTHON"}
    env["STONER_LANG"] = "ko"
    request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                          "params": {"name": "who", "arguments": {}}}) + "\n"
    exe = opt / "libexec/bin/stoner-mcp" if launched_from == "opt" else cellar / "0.2.3/libexec/bin/stoner-mcp"
    proc = subprocess.Popen([str(exe)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            text=True, env=env)
    try:
        proc.stdin.write(request)
        proc.stdin.flush()
        first = json.loads(proc.stdout.readline())["result"]["content"]
        assert [c["text"] for c in first] == ["OLD"]  # 업그레이드 전: 안내 없음
        time.sleep(1.1)
        opt.unlink()
        opt.symlink_to(cellar / "0.2.5")  # brew upgrade
        proc.stdin.write(request)
        proc.stdin.flush()
        second = json.loads(proc.stdout.readline())["result"]["content"]
    finally:
        proc.stdin.close()
        proc.wait(timeout=10)
    assert second[0]["text"] == "NEW"
    assert "옛 버전" in second[1]["text"] and "0.2.5" in second[1]["text"] and "/mcp" in second[1]["text"]


def test_python_server_detects_code_from_other_install(tmp_path, monkeypatch):
    """#234: 오래 떠 있는 Python MCP 서버 — 옛 Cellar 코드·시작 뒤 바뀐 코드·지워진 코드면 설치 버전을 돌려줌."""
    import time
    cellar = tmp_path / "Cellar/stoner"
    old = cellar / "0.2.3/libexec/lib/stoner"
    new = cellar / "0.2.5/libexec/lib/stoner"
    for module in (old, new):
        module.mkdir(parents=True)
        (module / "x.py").write_text("")
    (tmp_path / "opt").mkdir()
    (tmp_path / "opt/stoner").symlink_to(cellar / "0.2.5")
    later = time.time() + 60
    assert mcp_server._installed_instead(new, later, tmp_path / "opt/stoner") is None
    assert mcp_server._installed_instead(old, later, tmp_path / "opt/stoner") == "0.2.5"
    assert mcp_server._installed_instead(old, later) is None  # brew 아님: 그 자리 코드가 그대로면 최신
    assert mcp_server._installed_instead(old, time.time() - 60) is not None  # 시작 뒤 바뀜
    assert mcp_server._installed_instead(tmp_path / "gone", later) == "?"


def test_python_server_appends_notice_only_to_tool_calls(monkeypatch, capsys):
    import io
    monkeypatch.setattr(mcp_server, "stale_notice", lambda now=None: "STALE")
    lines = [{"jsonrpc": "2.0", "id": 1, "method": "ping"},
             {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "nope", "arguments": {}}},
             {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "memos", "arguments": {}}}]
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(json.dumps(x) + "\n" for x in lines)))
    mcp_server.main()
    out = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert out[0] == {"jsonrpc": "2.0", "id": 1, "result": {}}
    assert out[1]["error"]["message"].endswith("\n\nSTALE")
    assert out[2]["result"]["content"][-1] == {"type": "text", "text": "STALE"}


def test_stale_notice_text(monkeypatch):
    monkeypatch.setattr(mcp_server, "_installed_instead", lambda *a: "0.2.5")
    mcp_server._stale_cache[:] = [0.0, None]
    try:
        notice = mcp_server.stale_notice()
    finally:
        mcp_server._stale_cache[:] = [0.0, None]
    assert "0.2.5" in notice and "/mcp" in notice
