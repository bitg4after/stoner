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
    send(to_type="session", to_value="c1")  # 일반 이벤트 → 다음 활동 때 hook-inject
    assert adapters.wait_and_wake("c1", timeout_sec=1, poll=0.05) == 0


def test_waiter_exits_when_session_resumes(db):
    cwd = str(db)
    threading.Timer(0.2, lambda: hook.handle(
        "claude", {"session_id": "c1", "hook_event_name": "UserPromptSubmit", "cwd": cwd}, time.time())).start()
    start = time.time()
    assert adapters.wait_and_wake("c1", timeout_sec=5, poll=0.05) == 0
    assert time.time() - start < 2


def test_herdr_push_only_when_idle(db, monkeypatch):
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
    assert "stoner inbox --session x1" in prompt and "비밀 본문" not in prompt
    # 전달 후에는 다시 보내지 않음
    with conn:
        assert adapters.push(conn, time.time(), {"x1": {"agent_status": "idle", "pane_id": "w1:p1"}}) == []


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
    assert calls[0][:5] == ["/bin/codex", "queue", "--thread", "x1", "--message"]
    assert calls[0][6:] == ["--resume", "-C", str(db)]
    assert "stoner inbox --session x1" in calls[0][5] and "비밀 본문" not in calls[0][5]
    assert conn.execute("SELECT adapter FROM delivery WHERE session_id = 'x1'").fetchone() == ("codex-queue",)
    assert conn.execute("SELECT waiter_token FROM agent_session WHERE session_id = 'x1'").fetchone() == (None,)
    send(kind="handoff", sender="c1", to_type="session", to_value="x1")
    with conn:
        assert adapters.push(conn, time.time(), {}) == []  # 대기자를 내렸으니 다음 Stop 까지 안 보냄
    assert len(calls) == 1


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

def test_cmux_push_preferred_over_herdr(db, monkeypatch):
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


def test_cmux_failure_falls_back_to_herdr(db, monkeypatch):
    calls = []
    monkeypatch.setattr(adapters, "run", fake_cmux(calls, message_ok=False))
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "/bin/cmux")
    send(kind="handoff", sender="c1", to_type="session", to_value="x1")
    conn = store.connect()
    with conn:
        done = adapters.push(conn, time.time(), {"x1": {"agent_status": "idle", "pane_id": "w1:p1"}})
    assert done == [("x1", "알림 전달")] and calls[-1][:3] == ["herdr", "agent", "prompt"]


def test_session_outside_cmux_tabs_goes_to_herdr_not_recorded_surface(db, monkeypatch):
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
