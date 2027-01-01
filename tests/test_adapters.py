import os
import threading
import time

import pytest

from stoner import adapters, hook, mailbox, store


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    monkeypatch.setattr(hook, "agent_pid", lambda agent: os.getpid())
    monkeypatch.setattr(adapters, "WAIT_MARGIN_SEC", 0)
    d = tmp_path / "DP-1-x"
    d.mkdir()
    (d / ".git").write_text("gitdir: /x")
    hook.handle("claude", {"session_id": "c1", "hook_event_name": "SessionStart", "cwd": str(d)}, time.time())
    hook.handle("codex", {"session_id": "x1", "hook_event_name": "SessionStart", "cwd": str(d)}, time.time())
    return d


def send(**kw):
    conn = store.connect()
    with conn:
        return mailbox.send(conn, **{**dict(kind="event", sender="stoner", body="b", now=time.time()), **kw})


def test_waiter_wakes_on_handoff(db, capsys):
    hook.handle("claude", {"session_id": "c1", "hook_event_name": "Stop", "cwd": str(db)}, time.time())
    threading.Timer(0.2, lambda: send(kind="handoff", sender="x1", to_type="session", to_value="c1")).start()
    assert adapters.wait_and_wake("c1", timeout_sec=3, poll=0.05) == 2
    assert "[handoff/submitted]" in capsys.readouterr().err
    conn = store.connect()
    assert conn.execute("SELECT adapter FROM delivery WHERE session_id = 'c1'").fetchone() == ("claude-rewake",)


def test_message_arriving_at_turn_end_still_wakes(db, capsys):
    """턴 끝 무렵 온 요청: Stop hook(async — 출력이 대화에 안 들어감)이 '전달됨' 으로 가져가면 대기자가 못 깨움 (11-23 사례).
    Stop 은 주입하지 않고 대기자가 깨워 전달해야 함."""
    mid = send(kind="handoff", sender="external:telegram", to_type="session", to_value="c1", priority="wake",
               external_ok=True)
    assert hook.handle("claude", {"session_id": "c1", "hook_event_name": "Stop", "cwd": str(db)}, time.time()) is None
    assert adapters.wait_and_wake("c1", timeout_sec=3, poll=0.05) == 2
    assert f"#{mid}" in capsys.readouterr().err
    conn = store.connect()
    assert conn.execute("SELECT adapter FROM delivery WHERE message_id = ?", (mid,)).fetchall() == [("claude-rewake",)]


def test_waiter_ignores_normal_event(db):
    hook.handle("claude", {"session_id": "c1", "hook_event_name": "Stop", "cwd": str(db)}, time.time())
    send(to_type="session", to_value="c1")  # 일반 이벤트 → 다음 활동 때 hook-inject
    assert adapters.wait_and_wake("c1", timeout_sec=1, poll=0.05) == 0


def test_waiter_exits_when_session_resumes(db):
    cwd = str(db)
    threading.Timer(0.2, lambda: hook.handle(
        "claude", {"session_id": "c1", "hook_event_name": "UserPromptSubmit", "cwd": cwd}, time.time())).start()
    start = time.time()
    assert adapters.wait_and_wake("c1", timeout_sec=5, poll=0.05) == 0
    assert time.time() - start < 2


@pytest.fixture
def generic_db(db):
    with store.connect() as conn:
        conn.execute("UPDATE agent_session SET agent='gemini' WHERE session_id='x1'")


def test_herdr_push_only_when_idle(generic_db, monkeypatch):
    calls = []
    monkeypatch.setattr(adapters, "run", lambda args, timeout=0, **kw: calls.append(args) or "ok")
    send(kind="handoff", sender="c1", to_type="session", to_value="x1", body="비밀 본문")
    conn = store.connect()
    with conn:
        busy = adapters.push(conn, time.time(), {"x1": {"agent_status": "working", "pane_id": "w1:p1"}})
    assert busy == [("x1", "working 상태 → 대기")] and calls == []
    with conn:
        done = adapters.push(conn, time.time(), {"x1": {"agent_status": "idle", "pane_id": "w1:p1"}})
    assert done == [("x1", "알림 전달")]
    prompt = calls[0][-1]
    assert calls[0][:4] == ["herdr", "agent", "prompt", "w1:p1"]
    assert "stoner inbox --session x1" in prompt and "비밀 본문" not in prompt and "handoff 1건" in prompt
    # 전달 후에는 다시 보내지 않음
    with conn:
        assert adapters.push(conn, time.time(), {"x1": {"agent_status": "idle", "pane_id": "w1:p1"}}) == []


@pytest.mark.parametrize("status", ["idle", "done", "draft", "typing", "working", "blocked", None])
@pytest.mark.parametrize("recorded", [True, False])
def test_herdr_codex_does_not_type_and_only_hook_claims_mail(db, monkeypatch, status, recorded):
    from stoner import ingress, watchdog
    now = time.time()
    payload = {"session_id": "x1", "cwd": str(db)}
    hook.handle("codex", dict(payload, hook_event_name="Stop"), now)
    conn = store.connect()
    if recorded:
        with conn:
            store.set_terminal_env(conn, "x1", ["herdr"], None)
    mid = send(kind="handoff", sender="c1", to_type="session", to_value="x1", body="private handoff")
    info = {"x1": {"agent_status": status, "pane_id": "w31:p1"}}
    queued = []
    monkeypatch.setattr(adapters, "herdr_agents", lambda: info)
    monkeypatch.setattr(adapters, "codex_queue_outcome", lambda *args: queued.append(args) or "ok")
    reads = (["herdr", "agent", "list"], ["herdr", "pane", "process-info"])
    monkeypatch.setattr(adapters, "run", lambda args, **kw: None if args[:3] in reads else pytest.fail("must not type into Herdr"))
    monkeypatch.setattr(adapters, "cmux_surface_of", lambda pid: pytest.fail("must not use an inherited tab"))
    adapters.push(conn, now + 1)
    ingress.nudge(conn, "x1", 1)
    s = watchdog.Session("x1", "codex", 123, None, "", now, None, None, None, None)
    watchdog.wake(conn, s, [mid], True, now=now + 2)
    adapters.push(conn, now + 3)
    assert len(queued) == int(status in ("idle", "done"))
    assert all("private handoff" not in text for _, text, _ in queued)
    assert [m.id for m in mailbox.pending_for(conn, "x1", now + 3)] == [mid]
    first = hook.handle("codex", dict(payload, hook_event_name="UserPromptSubmit", prompt="draft"), now + 4)
    second = hook.handle("codex", dict(payload, hook_event_name="PostToolUse"), now + 5)
    assert "private handoff" in first and "private handoff" not in (second or "")
    assert conn.execute("SELECT adapter FROM delivery WHERE message_id=?", (mid,)).fetchall() == [("hook-inject",)]


@pytest.mark.parametrize("outcome, attempts", [("not_run", 2), ("unknown", 1), ("ok", 1)])
def test_herdr_queue_retries_only_proven_nonstart_before_hook(db, monkeypatch, outcome, attempts):
    now = time.time()
    conn = store.connect()
    with conn:
        store.set_terminal_env(conn, "x1", ["herdr"], None)
        adapters.codex_wait(conn, "x1", now)
    send(kind="handoff", sender="c1", to_type="session", to_value="x1")
    calls = []
    monkeypatch.setattr(adapters, "codex_queue_outcome", lambda *args: calls.append(args) or outcome)
    for tick in (1, 2):
        adapters.push(conn, now + tick, {"x1": {"agent_status": "idle", "pane_id": "pane"}})
    assert len(calls) == attempts
    assert len(mailbox.claim_pending(conn, "x1", now + 3, "hook-inject")) == 1
    assert not mailbox.claim_pending(conn, "x1", now + 4, "hook-inject")


@pytest.mark.parametrize("outcome", ["ok", "unknown", "not_run"])
def test_herdr_dispatcher_racing_wake_and_user_prompt(db, monkeypatch, outcome):
    from stoner import ingress

    now = time.time()
    conn = store.connect()
    with conn:
        ingress.assign(conn, "x1", now)
        adapters.codex_wait(conn, "x1", now)
    mid = send(kind="handoff", sender="c1", to_type="session", to_value="x1", body="handoff payload")
    info = {"x1": {"agent_status": "done", "pane_id": "current"}}
    monkeypatch.setattr(adapters, "herdr_agents", lambda: info)
    monkeypatch.setattr(adapters, "cmux_surface_of", lambda _: pytest.fail("not the inherited cmux"))
    calls = []

    def queue(*args):
        calls.append(args)
        assert len(calls) == 1
        other = store.connect()
        try:
            # 목록으로만 발견한 dispatcher도 선점 중 재촉과 프롬프트 입력이 경합할 수 있음.
            assert ingress.nudge(other, "x1", 1) == "none"
            adapters.push(other, now + 1, info)
            prompt = {"session_id": "x1", "hook_event_name": "UserPromptSubmit", "cwd": str(db), "prompt": "초안"}
            assert "handoff payload" in hook.handle("codex", prompt, now + 2)
        finally:
            other.close()
        return outcome

    monkeypatch.setattr(adapters, "codex_queue_outcome", queue)
    adapters.push(conn, now + 1, info)
    assert len(calls) == 1
    assert conn.execute("SELECT waiter_token FROM agent_session WHERE session_id='x1'").fetchone() == (None,)
    assert conn.execute("SELECT adapter FROM delivery WHERE message_id=?", (mid,)).fetchall() == [("hook-inject",)]
    assert not mailbox.claim_pending(conn, "x1", now + 3, "mcp")


def test_herdr_unclaimed_message_can_wake_after_next_stop(db, monkeypatch):
    now = time.time()
    conn = store.connect()
    with conn:
        store.set_terminal_env(conn, "x1", ["herdr"], None)
    send(kind="handoff", sender="c1", to_type="session", to_value="x1")
    calls = []
    monkeypatch.setattr(adapters, "codex_queue_outcome", lambda *args: calls.append(args) or "ok")
    for tick in (1, 2):
        with conn:
            adapters.codex_wait(conn, "x1", now + tick)
        adapters.push(conn, now + tick, {"x1": {"agent_status": "idle", "pane_id": "pane"}})
    assert len(calls) == 2
    assert len(mailbox.claim_pending(conn, "x1", now + 3, "mcp")) == 1
    assert not mailbox.claim_pending(conn, "x1", now + 4, "hook-inject")


def test_resting_codex_gets_codex_queue(db, monkeypatch):
    """Codex Stop → 쉬는 중 기록. 메시지가 오면 pid·터미널을 안 보고 codex queue --resume 로 고정 문구만 넣음."""
    calls = []
    monkeypatch.setattr(adapters, "codex_cli", lambda: "/bin/codex")
    monkeypatch.setattr(adapters, "run", lambda args, timeout=0, **kw: calls.append(args) or "Queued")
    monkeypatch.setattr(store, "_alive", lambda pid: False)  # 데몬 pid 가 죽어 있어도
    now = time.time()
    hook.handle("codex", {"session_id": "x1", "hook_event_name": "Stop", "cwd": str(db)}, now)
    send(kind="handoff", sender="c1", to_type="session", to_value="x1", body="비밀 본문")
    conn = store.connect()
    with conn:
        assert adapters.push(conn, time.time(), {}) == [("x1", "codex queue 로 전달")]
    assert calls[0][:4] == ["/bin/codex", "queue", "--thread", "x1"] and calls[0][4].startswith("--message=")
    assert calls[0][5:] == ["--resume", "-C", str(db)]
    assert "stoner inbox --session x1" in calls[0][4] and "비밀 본문" not in calls[0][4]
    assert "handoff 1건은 맡을지 정해 ack 상태 accepted 또는 declined" in calls[0][4]  # 읽고 수락·거절 없이 끝내지 않게
    assert conn.execute("SELECT adapter FROM delivery WHERE session_id = 'x1'").fetchone() == ("codex-queue",)
    assert conn.execute("SELECT waiter_token FROM agent_session WHERE session_id = 'x1'").fetchone() == (None,)
    send(kind="handoff", sender="c1", to_type="session", to_value="x1")
    with conn:
        assert adapters.push(conn, time.time(), {}) == []  # 대기자를 내렸으니 다음 Stop 까지 안 보냄
    assert len(calls) == 1


@pytest.mark.parametrize("text", ["- 첫째 확인\n- 둘째 확인", "--help 출력도 봐 줘", "보통 글"])
def test_codex_queue_sends_text_that_starts_with_a_dash(tmp_path, monkeypatch, text):
    """codex 0.180 은 `--message "- …"` 를 모르는 옵션으로 보고 끝냄 (exit 2). `--message=…` 는 받음."""
    stub, log = tmp_path / "codex", tmp_path / "log"
    stub.write_text('#!/bin/sh\nwhile [ $# -gt 0 ]; do case "$1" in\n'
                    '--message) case "$2" in -*) exit 2;; esac; printf %s "$2" >> "$LOG"; shift;;\n'
                    '--message=*) printf %s "${1#--message=}" >> "$LOG";;\nesac; shift; done\n')
    stub.chmod(0o755)
    monkeypatch.setenv("LOG", str(log))
    monkeypatch.setattr(adapters, "codex_cli", lambda: str(stub))
    assert adapters.codex_queue_outcome("x1", text) == "ok" and adapters.codex_queue("x1", text)
    assert log.read_text() == text * 2


def test_codex_waiter_dropped_on_prompt(db):
    hook.handle("codex", {"session_id": "x1", "hook_event_name": "Stop", "cwd": str(db)}, time.time())
    conn = store.connect()
    assert conn.execute("SELECT waiter_token FROM agent_session WHERE session_id = 'x1'").fetchone() == ("codex-queue",)
    hook.handle("codex", {"session_id": "x1", "hook_event_name": "UserPromptSubmit", "cwd": str(db)}, time.time())
    assert conn.execute("SELECT waiter_token FROM agent_session WHERE session_id = 'x1'").fetchone() == (None,)


def test_codex_cli_skips_cmux_shim(tmp_path, monkeypatch):
    shim, real = tmp_path / "cmux-cli-shims" / "S1", tmp_path / "bin"
    for d in (shim, real):
        d.mkdir(parents=True)
        (d / "codex").write_text("#!/bin/sh\n")
        (d / "codex").chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim}{os.pathsep}{real}")
    assert adapters.codex_cli() == str(real / "codex")


def test_push_skips_claude_sessions(db, monkeypatch):
    monkeypatch.setattr(adapters, "run", lambda *a, **k: pytest.fail("claude 는 herdr 로 보내지 않음"))
    send(kind="handoff", sender="x1", to_type="session", to_value="c1")
    conn = store.connect()
    with conn:
        assert adapters.push(conn, time.time(), {}) == []


def test_hook_records_cmux_surface(db, monkeypatch):
    monkeypatch.setenv("CMUX_SURFACE_ID", "SURF-1")
    hook.handle("codex", {"session_id": "x1", "hook_event_name": "PostToolUse", "cwd": str(db)}, time.time())
    monkeypatch.delenv("CMUX_SURFACE_ID")
    hook.handle("codex", {"session_id": "x1", "hook_event_name": "PostToolUse", "cwd": str(db)}, time.time())
    conn = store.connect()
    assert conn.execute("SELECT cmux_surface FROM agent_session WHERE session_id = 'x1'").fetchone() == ("SURF-1",)


def cmux_tree(*surfaces) -> str:
    """cmux tree --json 모양. surfaces = (id, tty) 목록."""
    import json
    return json.dumps({"windows": [{"workspaces": [{"panes": [{"surfaces": [{"id": i, "tty": t} for i, t in surfaces]}]}]}]})


def fake_cmux(calls, tty="ttys009", tree=None, message_ok=True):
    """ps 는 tty, cmux tree 는 surface 목록, cmux agent message 는 message_ok, 그 밖(herdr)은 성공."""
    def run(args, timeout=0, **kw):
        calls.append(args)
        if args[0] == "ps":
            return f"{tty}\n"
        if args[:2] == ["/bin/cmux", "--json"]:
            return tree if tree is not None else cmux_tree(("SURF-REAL", "ttys009"), ("SURF-OTHER", "ttys000"))
        if args[0] == "/bin/cmux":
            return "ok" if message_ok else None
        return "ok"
    return run


def test_cmux_surface_of_matches_process_tty(monkeypatch):
    calls = []
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "/bin/cmux")
    monkeypatch.setattr(adapters, "run", fake_cmux(calls))
    assert adapters.cmux_surface_of(123) == "SURF-REAL"
    assert calls[0] == ["ps", "-o", "tty=", "-p", "123"]
    monkeypatch.setattr(adapters, "run", fake_cmux([], tty="ttys777"))  # herdr pane 등 cmux 탭이 아닌 tty
    assert adapters.cmux_surface_of(123) is None
    monkeypatch.setattr(adapters, "run", fake_cmux([], tty="??"))
    assert adapters.cmux_surface_of(123) is None
    assert adapters.cmux_surface_of(None) is None


def test_cmux_surface_of_uses_env_when_tab_has_no_tty(monkeypatch):
    """`cmux new-workspace --command` 로 띄운 탭은 cmux tree 에 tty 가 없음 → 프로세스 환경의 CMUX_SURFACE_ID.
    그 탭에 tty 가 있으면(셸 탭: herdr 안 세션이 물려받은 값) 쓰지 않음. herdr pane 안이면 쓰지 않음."""
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "/bin/cmux")

    def fake(tree, env):
        def run(args, timeout=0, **kw):
            if args[:2] == ["ps", "eww"]:
                return f"claude --session-id x CMUX_SURFACE_ID=SURF-ARG {env}\n"
            if args[:3] == ["ps", "-o", "ppid=,tty=,comm="]:  # 조상: claude ← cmux 앱
                return {"123": "50 ttys007 claude\n", "50": "1 ?? /Applications/cmux.app/Contents/MacOS/cmux\n"}[args[-1]]
            if args[0] == "ps":
                return "ttys007\n"
            return tree
        return run
    no_tty = cmux_tree(("SURF-DISP", None), ("SURF-OTHER", "ttys000"))
    monkeypatch.setattr(adapters, "run", fake(no_tty, "HOME=/x CMUX_SURFACE_ID=SURF-DISP"))
    assert adapters.cmux_surface_of(123) == "SURF-DISP"  # 인자 속 값이 아니라 마지막(환경변수) 값
    monkeypatch.setattr(adapters, "run", fake(no_tty, "CMUX_SURFACE_ID=SURF-OTHER"))
    assert adapters.cmux_surface_of(123) is None  # tty 있는 탭
    monkeypatch.setattr(adapters, "run", fake(no_tty, "CMUX_SURFACE_ID=SURF-GONE"))
    assert adapters.cmux_surface_of(123) is None  # 없는 탭
    monkeypatch.setattr(adapters, "run", fake(no_tty, "HERDR_ENV=1 CMUX_SURFACE_ID=SURF-DISP"))
    assert adapters.cmux_surface_of(123) is None  # herdr pane 안

def test_cmux_push_preferred_over_herdr(generic_db, monkeypatch):
    calls = []
    monkeypatch.setattr(adapters, "run", fake_cmux(calls))
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "/bin/cmux")
    conn = store.connect()
    with conn:
        # 물려받은 다른 탭 값이 기록돼 있어도 프로세스 tty 로 찾은 탭에 보냄
        conn.execute("UPDATE agent_session SET cmux_surface = 'SURF-OTHER' WHERE session_id = 'x1'")
    send(kind="handoff", sender="c1", to_type="session", to_value="x1", body="비밀 본문")
    with conn:
        # cmux 는 바쁜 에이전트에도 hook 으로 넘기므로 herdr 상태와 상관없이 보냄
        done = adapters.push(conn, time.time(), {"x1": {"agent_status": "working", "pane_id": "w1:p1"}})
    assert done == [("x1", "cmux 로 알림 전달")]
    msg = next(c for c in calls if c[1:3] == ["agent", "message"])
    assert msg[:7] == ["/bin/cmux", "agent", "message", "SURF-REAL", "--from", "stoner", "--"]
    assert "stoner inbox --session x1" in msg[-1] and "비밀 본문" not in msg[-1]
    assert conn.execute("SELECT adapter FROM delivery WHERE session_id = 'x1'").fetchone() == ("cmux-message",)
    with conn:
        assert adapters.push(conn, time.time(), {}) == []


def test_cmux_failure_falls_back_to_herdr(generic_db, monkeypatch):
    calls = []
    monkeypatch.setattr(adapters, "run", fake_cmux(calls, message_ok=False))
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "/bin/cmux")
    send(kind="handoff", sender="c1", to_type="session", to_value="x1")
    conn = store.connect()
    with conn:
        done = adapters.push(conn, time.time(), {"x1": {"agent_status": "idle", "pane_id": "w1:p1"}})
    assert done == [("x1", "알림 전달")] and calls[-1][:3] == ["herdr", "agent", "prompt"]


def test_session_outside_cmux_tabs_goes_to_herdr_not_recorded_surface(generic_db, monkeypatch):
    """herdr 안 세션: 기록된 surface 는 바깥 cmux 탭(herdr 를 띄운 탭) → cmux 로 보내지 않고 herdr 로."""
    calls = []
    monkeypatch.setattr(adapters, "run", fake_cmux(calls, tty="ttys777"))
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "/bin/cmux")
    conn = store.connect()
    with conn:
        conn.execute("UPDATE agent_session SET cmux_surface = 'SURF-OTHER' WHERE session_id = 'x1'")
    send(kind="handoff", sender="c1", to_type="session", to_value="x1")
    with conn:
        done = adapters.push(conn, time.time(), {"x1": {"agent_status": "idle", "pane_id": "w1:p1"}})
    assert done == [("x1", "알림 전달")]
    assert not any(c[1:3] == ["agent", "message"] for c in calls)


def test_cmux_calls_use_current_socket_when_inherited_one_is_gone(tmp_path, monkeypatch):
    """top·listen 이 cmux 재시작 전 CMUX_SOCKET_PATH 를 물려받았어도 last-socket-path 의 지금 소켓으로 부름."""
    live = tmp_path / "cmux.sock"
    live.touch()
    (tmp_path / "last").write_text(f"{live}\n")
    monkeypatch.setattr(adapters, "CMUX_LAST_SOCKET", str(tmp_path / "last"))
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "/bin/cmux")
    envs = []
    monkeypatch.setattr(adapters, "run", lambda args, timeout=0, env=None: envs.append(env) or "{}")
    monkeypatch.setattr(adapters.subprocess, "run", lambda args, **kw: envs.append(kw.get("env")) or
                        type("R", (), {"returncode": 0, "stderr": ""})())
    monkeypatch.setenv("CMUX_SOCKET_PATH", str(tmp_path / "cmux-501.sock"))
    adapters.cmux_message("S", "hi")
    adapters.cmux_locate("S")
    adapters.cmux_focus("S", {"window": "w", "workspace": "ws", "title": "t"})
    assert len(envs) == 5 and all(e["CMUX_SOCKET_PATH"] == str(live) for e in envs)
    envs.clear()
    monkeypatch.setenv("CMUX_SOCKET_PATH", str(live))  # 살아 있으면 환경을 바꾸지 않음
    adapters.cmux_message("S", "hi")
    adapters.cmux_focus("S", {"window": "w", "workspace": "ws", "title": "t"})
    assert envs == [None] * 4


def test_busy_codex_keeps_message_for_turn_end_instead_of_cmux(db, monkeypatch, _no_detached_deliver):
    """턴 중인 Codex 에 온 답장을 cmux 알림으로 '전달됨' 처리하면 턴 끝의 codex queue 도 PostToolUse 주입도 건너뜀 (#193c4550).
    그대로 두고, Stop 에서 바로 deliver 를 띄워 codex queue 로 보냄."""
    calls = []
    monkeypatch.setattr(adapters, "run", fake_cmux(calls))
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "/bin/cmux")
    cwd = str(db)
    hook.handle("codex", {"session_id": "x1", "hook_event_name": "UserPromptSubmit", "cwd": cwd}, time.time())
    mid = send(kind="reply", sender="c1", to_type="session", to_value="x1", body="답")
    conn = store.connect()
    with conn:
        assert adapters.push(conn, time.time(), {}) == [("x1", "작업 중 → 턴 끝에 codex queue 로 전달")]
    assert not [c for c in calls if c[1:3] == ["agent", "message"]]
    assert conn.execute("SELECT 1 FROM delivery WHERE message_id = ?", (mid,)).fetchone() is None
    hook.handle("codex", {"session_id": "x1", "hook_event_name": "Stop", "cwd": cwd}, time.time())
    assert _no_detached_deliver == [True]
    queued = []
    monkeypatch.setattr(adapters, "codex_cli", lambda: "/bin/codex")
    monkeypatch.setattr(adapters, "run", lambda args, timeout=0, **kw: queued.append(args) or "Queued")
    with conn:
        assert adapters.push(conn, time.time(), {}) == [("x1", "codex queue 로 전달")]
    assert conn.execute("SELECT adapter FROM delivery WHERE message_id = ?", (mid,)).fetchone() == ("codex-queue",)


def test_codex_without_hook_prompts_still_gets_cmux(db, monkeypatch):
    """프롬프트 hook 기록이 없는 Codex(예: hook 미설치)는 예전처럼 cmux 알림."""
    calls = []
    monkeypatch.setattr(adapters, "run", fake_cmux(calls))
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "/bin/cmux")
    send(kind="handoff", sender="c1", to_type="session", to_value="x1")
    conn = store.connect()
    with conn:
        assert adapters.push(conn, time.time(), {}) == [("x1", "cmux 로 알림 전달")]


def test_codex_stop_without_pending_does_not_spawn_deliver(db, _no_detached_deliver):
    hook.handle("codex", {"session_id": "x1", "hook_event_name": "Stop", "cwd": str(db)}, time.time())
    assert _no_detached_deliver == []


def _handoff_to_x1(db, state="accepted"):
    mid = send(kind="handoff", sender="c1", to_type="session", to_value="x1", body="일")
    conn = store.connect()
    with conn:
        conn.execute("UPDATE message SET state = ? WHERE id = ?", (state, mid))
    hook.handle("codex", {"session_id": "x1", "hook_event_name": "UserPromptSubmit", "cwd": str(db)}, time.time())
    return conn, mid


def _forwarded(conn):
    return conn.execute("SELECT to_value, reply_to, kind, body FROM message WHERE sender = 'x1'").fetchall()


def test_codex_question_left_in_terminal_is_forwarded_to_handoff_sender(db):
    conn, mid = _handoff_to_x1(db)
    text = "PR 을 머지해야 하나요? 앞서 머지 금지 지시가 있어서 확인이 필요합니다. 진행해도 될까요?"
    hook.handle("codex", {"session_id": "x1", "hook_event_name": "Stop", "cwd": str(db),
                          "last_assistant_message": text}, time.time())
    (to, reply_to, kind, body), = _forwarded(conn)
    assert (to, reply_to, kind) == ("c1", mid, "reply") and body.endswith(text) and "자동 전달" in body


@pytest.mark.parametrize("text, state, replied", [
    ("PR #38 머지 준비 완료. head abc123.", "accepted", False),  # 질문 아님
    ("진행해도 될까요?", "completed", False),                      # 이미 끝낸 일
    ("진행해도 될까요?", "accepted", True),                        # 이번 턴에 회신으로 이미 물음
])
def test_codex_turn_end_does_not_forward(db, text, state, replied):
    conn, mid = _handoff_to_x1(db, state)
    if replied:
        send(kind="reply", sender="x1", to_type="session", to_value="c1", reply_to=mid, body="질문")
    before = len(_forwarded(conn))
    hook.handle("codex", {"session_id": "x1", "hook_event_name": "Stop", "cwd": str(db),
                          "last_assistant_message": text}, time.time())
    assert len(_forwarded(conn)) == before


def test_long_question_is_trimmed_to_its_end(db):
    conn, _ = _handoff_to_x1(db)
    text = "가" * 1000 + " 진행할까요?"
    hook.handle("codex", {"session_id": "x1", "hook_event_name": "Stop", "cwd": str(db),
                          "last_assistant_message": text}, time.time())
    body = _forwarded(conn)[0][3]
    assert body.endswith("진행할까요?") and len(body) < 600 and "…" in body


IDLE = "accepted 로 맡은 뒤 회신·완료 없이 턴을 끝냄"


def _accept_this_turn(db):
    """x1 이 이번 턴에 handoff 를 accepted 로 맡음 (#244)."""
    mid = send(kind="handoff", sender="c1", to_type="session", to_value="x1", body="일")
    hook.handle("codex", {"session_id": "x1", "hook_event_name": "UserPromptSubmit", "cwd": str(db)}, time.time())
    conn = store.connect()
    with conn:
        mailbox.ack(conn, mid, "x1", time.time(), state="accepted")
    return conn, mid


def test_idle_accept_checks_each_handoff_even_after_unrelated_reply(db):
    conn, first = _accept_this_turn(db)
    second, third = [send(kind="handoff", sender="c1", to_type="session", to_value="x1") for _ in range(2)]
    with conn:
        for mid in (second, third):
            mailbox.ack(conn, mid, "x1", time.time(), state="accepted")
    send(kind="reply", sender="x1", to_type="session", to_value="c1", reply_to=third, body="progress")
    for _ in range(2):
        adapters.notify_idle_accept(conn, "x1", time.time())
    assert sorted(mid for _, mid, _, text in _forwarded(conn) if IDLE in text) == sorted([first, second])


def test_codex_accept_then_idle_turn_end_notifies_sender(db):
    """handoff 를 accepted 로 맡고 작업 없이 턴을 끝냄 → 넘긴 쪽(dispatcher)에 회신으로 알림 (#244)."""
    conn, mid = _accept_this_turn(db)
    hook.handle("codex", {"session_id": "x1", "hook_event_name": "Stop", "cwd": str(db),
                          "last_assistant_message": "맡았습니다."}, time.time())
    (to, reply_to, kind, body), = _forwarded(conn)
    assert (to, reply_to, kind) == ("c1", mid, "reply") and IDLE in body
    # 다음 턴에도 그대로 쉬면 같은 handoff 로 다시 알리지 않음
    hook.handle("codex", {"session_id": "x1", "hook_event_name": "UserPromptSubmit", "cwd": str(db)}, time.time())
    hook.handle("codex", {"session_id": "x1", "hook_event_name": "Stop", "cwd": str(db)}, time.time())
    assert len(_forwarded(conn)) == 1


@pytest.mark.parametrize("case", ["working", "completed", "replied", "earlier_turn", "question"])
def test_codex_accept_turn_end_no_idle_notice(db, case):
    conn, mid = _accept_this_turn(db)
    if case in ("working", "completed"):  # 이번 턴에 진행·완료를 남김
        with conn:
            mailbox.ack(conn, mid, "x1", time.time(), state=case)
    elif case == "replied":
        send(kind="reply", sender="x1", to_type="session", to_value="c1", reply_to=mid, body="시작합니다")
    elif case == "earlier_turn":  # 지난 턴에 맡고 이번 턴은 다른 일
        hook.handle("codex", {"session_id": "x1", "hook_event_name": "UserPromptSubmit", "cwd": str(db)},
                    time.time() + 1)
    before = len(_forwarded(conn))
    text = "진행해도 될까요?" if case == "question" else "끝."
    hook.handle("codex", {"session_id": "x1", "hook_event_name": "Stop", "cwd": str(db),
                          "last_assistant_message": text}, time.time() + 2)
    bodies = [b for *_, b in _forwarded(conn)[before:]]
    assert not any(IDLE in b for b in bodies)
    if case == "question":  # 질문은 기존 자동 전달 하나만
        assert len(bodies) == 1 and "자동 전달" in bodies[0]
    else:
        assert bodies == []


def test_handoff_notice_says_start_work_after_accepting(monkeypatch):
    """착수 안내는 착수할 수 있는 handoff(확인된 dispatcher 배정·사용자 채널 요청)가 있을 때만 (#151 리뷰 필수 1)."""
    monkeypatch.setenv("STONER_LANG", "ko")
    ko = adapters.herdr_notice("x1", 1, 1, start_ids=["abc12345"])
    assert "accepted 로 맡았으면 이번 턴에서 바로 작업을 시작" in ko and "#abc12345" in ko  # 재리뷰: ID 를 밝힘
    assert "이번 턴에서 바로 작업을 시작" not in adapters.herdr_notice("x1", 1, 1)
    monkeypatch.setenv("STONER_LANG", "en")
    en = adapters.herdr_notice("x1", 1, 1, start_ids=["abc12345"])
    assert "start the work in this same turn" in en and "#abc12345" in en
    assert "start the work in this same turn" not in adapters.herdr_notice("x1", 1, 1)


def _dispatcher_worker(conn):
    with conn:
        conn.execute("INSERT INTO session_role(role, session_id, assigned_at) VALUES ('dispatcher','c1',1)")
        conn.execute("INSERT INTO assignment(task_id,epoch,session_id,handoff_id,assigned_at) VALUES (1,1,'x1','req',1)")
        conn.execute("UPDATE agent_session SET claude_stop_pending=1 WHERE session_id='c1'")


def _progress(**overrides):
    return send(**dict(dict(kind="event", sender="x1", sender_verified=True, to_type="session", to_value="c1",
                            body="[progress] tests running"), **overrides))


def test_dispatcher_burst(db, monkeypatch, capsys):
    conn = store.connect()
    _dispatcher_worker(conn)
    seen = []

    def next_message(_):
        assert not conn.execute("SELECT 1 FROM delivery WHERE session_id='c1' AND message_id=?", (seen[-1],)).fetchone()
        seen.append(_progress(kind="reply", reply_to="req"))

    monkeypatch.setattr(adapters.time, "sleep", next_message)
    for _ in range(2):
        with conn:
            conn.execute("UPDATE agent_session SET claude_stop_pending=1 WHERE session_id='c1'")
        seen.append(_progress())
        assert adapters.wait_and_wake("c1", timeout_sec=65) == 2
        err = capsys.readouterr().err
        assert all(err.count(f"#{mid}") == 1 for mid in seen[-5:])
    assert len(seen) == 10
    assert sorted(seen) == sorted(r[0] for r in conn.execute("SELECT message_id FROM delivery WHERE adapter='claude-rewake'"))


@pytest.mark.parametrize("extra", [
    {"priority": "wake"}, {"subject": "URGENT"}, {"body": "[progress] 승인 필요"}, {"body": "unknown"}, {"kind": "handoff"},
    {"sender": "external:telegram", "external_ok": True}, {"sender_verified": False},
    {"kind": "reply", "reply_to": "req", "body": "[progress] proceed?"},
    {"kind": "reply", "reply_to": "req", "choices": {"question": "Pick", "options": [{"label": "A"}, {"label": "B"}]}},
])
def test_dispatcher_urgent_interrupts_batch(db, monkeypatch, capsys, extra):
    conn = store.connect()
    _dispatcher_worker(conn)
    ids = [_progress()]

    def interrupt(_):
        assert len(ids) == 1
        ids.append(_progress(**extra))

    monkeypatch.setattr(adapters.time, "sleep", interrupt)
    assert adapters.wait_and_wake("c1", timeout_sec=65) == 2
    assert len(ids) == 2
    output = capsys.readouterr().err
    assert all(output.count(f"#{mid}") == 1 for mid in ids)


def test_dispatcher_prompt_cancels_batch(db, monkeypatch):
    conn = store.connect()
    _dispatcher_worker(conn)
    mid = _progress()
    monkeypatch.setattr(adapters.time, "sleep", lambda _: hook.handle(
        "claude", {"session_id": "c1", "hook_event_name": "UserPromptSubmit", "cwd": str(db)}, time.time()))
    assert adapters.wait_and_wake("c1", timeout_sec=65) == 0
    assert conn.execute("SELECT adapter FROM delivery WHERE message_id=?", (mid,)).fetchall() == [("hook-inject",)]


def test_dispatcher_deadline(db, monkeypatch):
    conn = store.connect()
    _dispatcher_worker(conn)
    clock = [time.time()]
    monkeypatch.setattr(adapters.time, "time", lambda: clock[0])
    monkeypatch.setattr(adapters.time, "sleep", lambda sec: clock.__setitem__(0, clock[0] + sec))
    _progress(now=clock[0] - 28)
    start = clock[0]
    assert adapters.wait_and_wake("c1", timeout_sec=65) == 2
    assert clock[0] - start == 2


def test_native_fallback_does_not_replace_newer_waiter(db):
    conn = store.connect()
    _dispatcher_worker(conn)
    _progress(priority="wake")
    with conn:
        conn.execute("UPDATE agent_session SET waiter_token='other', waiter_until=? WHERE session_id='c1'", (time.time() + 60,))
    assert adapters.wait_and_wake("c1", timeout_sec=65, token="old") == 0
    assert conn.execute("SELECT waiter_token FROM agent_session WHERE session_id='c1'").fetchone() == ("other",)
    assert not conn.execute("SELECT 1 FROM delivery WHERE session_id='c1'").fetchone()


def test_progress_requires_active_assignment_and_dispatcher(db):
    conn = store.connect()
    _dispatcher_worker(conn)
    with conn:
        conn.execute("UPDATE assignment SET ended_at=2")
    unassigned = _progress()
    with conn:
        conn.execute("UPDATE assignment SET ended_at=NULL")
        conn.execute("DELETE FROM session_role")
    ordinary = _progress()
    assert conn.execute("SELECT id, priority, batch_until FROM message WHERE id IN (?,?) ORDER BY rowid",
                        (unassigned, ordinary)).fetchall() == [(unassigned, "wake", None), (ordinary, "normal", None)]


def test_recheck_batch_after_urgent_item_consumed(db, monkeypatch):
    conn = store.connect()
    _dispatcher_worker(conn)
    progress = _progress()
    urgent = _progress(priority="wake")
    original = mailbox.pending_for
    reads = []

    def pending(c, sid, now):
        messages = original(c, sid, now)
        reads.append(len(messages))
        if len(reads) == 1:
            with conn:
                mailbox.mark_delivered(conn, [urgent], sid, "hook-inject", now)
        return messages

    monkeypatch.setattr(mailbox, "pending_for", pending)
    monkeypatch.setattr(adapters.time, "sleep", lambda _: _cancel(conn))
    assert adapters.wait_and_wake("c1", timeout_sec=65) == 0
    assert reads == [2, 1, 1]
    assert not conn.execute("SELECT 1 FROM delivery WHERE message_id=?", (progress,)).fetchone()


def _cancel(conn):
    with conn:
        adapters.stop_waiter(conn, "c1")


def test_herdr_agents_maps_resumed_pane_by_process(db, monkeypatch):
    """`codex resume <id>` pane 은 herdr 가 세션 ID 를 모름 → foreground pid·인자로 찾음 (#ee1fa4ba)."""
    import json

    conn = store.connect()
    with conn:
        conn.execute("UPDATE agent_session SET pid = 4242 WHERE session_id = 'c1'")
        conn.execute("UPDATE agent_session SET pid = NULL WHERE session_id = 'x1'")
    listing = {"result": {"agents": [
        {"agent": "claude", "agent_status": "idle", "pane_id": "w1:p1"},
        {"agent": "codex", "agent_status": "idle", "pane_id": "w1:p2"},
        {"agent": "codex", "agent_status": "idle", "pane_id": "w1:p3"},
    ]}}
    procs = {"w1:p1": [{"pid": 4242, "argv": ["claude"]}], "w1:p2": [{"pid": 7, "argv": ["codex", "resume", "x1"]}],
             "w1:p3": [{"pid": 8, "argv": ["codex"]}]}

    def run(args, **_):
        if args[1:3] == ["agent", "list"]:
            return json.dumps(listing)
        return json.dumps({"result": {"process_info": {"foreground_processes": procs[args[-1]]}}})

    monkeypatch.setattr(adapters, "run", run)
    found = adapters.herdr_agents()
    assert found["c1"]["pane_id"] == "w1:p1" and found["x1"]["pane_id"] == "w1:p2" and len(found) == 2


@pytest.mark.parametrize("argv, expected", [(["codex", "resume", "x1"], "x1"), (["codex"], "sub")])
def test_herdr_agents_prefers_resumed_session_over_newer_one_with_same_pid(db, monkeypatch, argv, expected):
    """하위 에이전트 세션은 본 세션과 같은 pid 를 씀 → 인자에 적힌 세션이 먼저, 인자에 없으면 최근 세션 (PR #364 리뷰)."""
    import json

    hook.handle("codex", {"session_id": "sub", "hook_event_name": "SessionStart", "cwd": str(db)}, time.time())
    conn = store.connect()
    with conn:
        conn.execute("UPDATE agent_session SET pid = NULL")
        conn.execute("UPDATE agent_session SET pid = 77, last_seen_at = 100 WHERE session_id = 'x1'")
        conn.execute("UPDATE agent_session SET pid = 77, last_seen_at = 200 WHERE session_id = 'sub'")

    def run(args, **_):
        if args[1:3] == ["agent", "list"]:
            return json.dumps({"result": {"agents": [{"agent": "codex", "agent_status": "idle", "pane_id": "p"}]}})
        return json.dumps({"result": {"process_info": {"foreground_processes": [{"pid": 77, "argv": argv}]}}})

    monkeypatch.setattr(adapters, "run", run)
    assert list(adapters.herdr_agents()) == [expected]
