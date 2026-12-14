import json
import subprocess
import sys
from pathlib import Path

from stoner import hook, store
from stoner.hooks_install import merge


def make_repo(tmp_path: Path, name: str) -> Path:
    d = tmp_path / name
    (d / "src").mkdir(parents=True)
    (d / ".git").write_text("gitdir: /x")  # worktree 는 .git 이 파일
    return d


def test_candidate_paths_from_claude_and_codex_inputs(tmp_path):
    a, b, c = (make_repo(tmp_path, n) for n in ("A", "B", "C"))
    payload = {
        "cwd": str(tmp_path / "A"),
        "tool_input": {
            "file_path": str(b / "src" / "new.py"),  # 아직 없는 파일
            "command": f"git -C {c} status && ls /Users/nowhere",
            "patch": "*** Begin Patch\n*** Update File: src/x.py\n*** End Patch",
        },
    }
    roots = {hook.worktree_root(p) for p in hook.candidate_paths(payload)} - {None}
    assert roots == {a, b, c}


def test_handle_records_session_and_worktrees(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    a, b = make_repo(tmp_path, "A"), make_repo(tmp_path, "B")
    hook.handle("claude", {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(a)}, 100.0)
    hook.handle("claude", {"session_id": "s1", "hook_event_name": "PostToolUse", "cwd": str(a),
                           "tool_input": {"file_path": str(b / "f.py")}}, 200.0)
    hook.handle("claude", {"session_id": "s1", "hook_event_name": "UserPromptSubmit", "cwd": str(a)}, 300.0)
    conn = store.connect()
    sess = conn.execute("SELECT agent, started_at, last_seen_at, last_prompt_at FROM agent_session").fetchone()
    assert sess == ("claude", 100.0, 300.0, 300.0)
    rows = dict(conn.execute("SELECT worktree_path, touches FROM session_worktree").fetchall())
    assert rows == {str(a): 3, str(b): 1}


def test_hook_never_fails_on_bad_input(tmp_path):
    env = {"STONER_DB": str(tmp_path / "db.sqlite"), "PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}
    r = subprocess.run([sys.executable, "-c", "from stoner.cli import main; main()", "hook", "claude"],
                       input="not json", capture_output=True, text=True, env={**env, "PYTHONPATH": "src"})
    assert r.returncode == 0 and r.stdout == ""


def test_merge_keeps_existing_and_is_idempotent():
    config = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}}
    assert merge(config, "claude", ["Stop", "PostToolUse"], True) == [
        "Stop", "PostToolUse", "PreToolUse(hook-decide)", "Stop(hook-wait)", "PermissionRequest(hook-notify)",
        "Notification(hook-notify)", "StopFailure(hook-notify)"]
    assert merge(config, "claude", ["Stop", "PostToolUse"], True) == []
    assert config["hooks"]["Stop"][0]["hooks"][0]["command"] == "echo hi"
    assert len(config["hooks"]["Stop"]) == 3
    waiter = config["hooks"]["Stop"][2]["hooks"][0]
    assert waiter["asyncRewake"] is True and waiter["command"].endswith("stoner hook-wait claude")
    # Claude Code 는 timeout 을 setTimeout(ms) 에 넘김 → 2³¹−1 ms 를 넘으면 1 ms 로 바뀌어 대기자가 바로 죽음
    assert waiter["timeout"] == 7 * 86400 and waiter["timeout"] * 1000 < 2 ** 31 - 1
    waiter["timeout"] = 8 * 3600  # 예전 설치 → update 때 timeout 만 고침
    assert merge(config, "claude", ["Stop", "PostToolUse"], True) == ["Stop(hook-wait)"]
    assert waiter["timeout"] == 7 * 86400
    # 권한 확인은 결정 없이 바로 끝나는 동기 hook, 알림은 async. Rust 없이 Python 명령
    perm = config["hooks"]["PermissionRequest"][0]["hooks"][0]
    assert "async" not in perm and perm["command"].endswith("stoner hook-notify claude") and "[ -x" not in perm["command"]
    assert perm["timeout"] == 660  # 자리 비움이면 채널 답을 기다림
    assert config["hooks"]["Notification"][0]["hooks"][0]["async"] is True
    # codex 에는 대기자 없음
    codex = {}
    assert merge(codex, "codex", ["Stop"], False) == ["Stop", "PermissionRequest(hook-notify)"]  # 자리 비움만
    assert codex["hooks"]["PermissionRequest"][0]["hooks"][0]["timeout"] == 660
    assert config["hooks"]["PostToolUse"][0]["matcher"] == "*"
    json.dumps(config)


def test_created_prs_from_gh_and_mcp():
    url = "https://github.com/example/app/pull/1234"
    gh = {"hook_event_name": "PostToolUse", "tool_name": "Bash",
          "tool_input": {"command": "gh pr create --base dev --title x"},
          "tool_response": {"stdout": f"Creating pull request...\n{url}\n", "stderr": ""}}
    assert hook.created_prs(gh) == [url]
    mcp = {"hook_event_name": "PostToolUse", "tool_name": "mcp__github__create_pull_request",
           "tool_input": {"title": "x"}, "tool_response": [{"type": "text", "text": json.dumps({"html_url": url})}]}
    assert hook.created_prs(mcp) == [url]
    mentioned = "https://github.com/example/app/pull/9999"
    result = {"html_url": url, "body": f"Related: {mentioned}"}
    assert hook.created_prs({**mcp, "tool_response": result}) == [url]
    assert hook.created_prs({**mcp, "tool_response": [{"type": "text", "text": json.dumps(result)}]}) == [url]
    assert hook.created_prs({**mcp, "tool_response": [{"type": "text", "text": f"Creation failed. See {mentioned}"}]}) == []
    view = {**gh, "tool_input": {"command": f"gh pr view {url}"}}  # 조회는 생성 아님
    assert hook.created_prs(view) == []
    write = {"hook_event_name": "PostToolUse", "tool_name": "Write",  # 파일 내용에 든 문자열은 생성 아님
             "tool_input": {"file_path": "t.py", "content": f"gh pr create\n{url}"}, "tool_response": {"content": url}}
    assert hook.created_prs(write) == []
    codex = {**gh, "tool_name": "shell", "tool_input": {"command": ["bash", "-lc", "gh pr create --base dev"]}}
    assert hook.created_prs(codex) == [url]
    for cmd in ("cd /w && gh pr create --base dev", "git push -q; GH_PAGER= gh pr create -f", "set -e\ngh pr create"):
        assert hook.created_prs({**gh, "tool_input": {"command": cmd}}) == [url], cmd
    for cmd in ("python3 - <<'PY'\nif 'gh pr create' in inp: print(1)\nPY", "grep -o 'gh pr create' x.jsonl"):
        assert hook.created_prs({**gh, "tool_input": {"command": cmd}}) == [], cmd   # 문자열로만 등장


def test_agent_pid_matches_background_claude(monkeypatch):
    """Claude 백그라운드 세션은 프로세스 이름이 'claude bg-spare' 라서, 그 위의 데몬(claude daemon)을 잡으면 안 됨."""
    from stoner import proc
    tree = {500: "400 /bin/sh", 400: "300 claude bg-spare", 300: "200 claude bg-pty-host", 200: "1 claude"}
    monkeypatch.setattr(hook.os, "getppid", lambda: 500)
    # 계보는 proc.parent_of 로 읽음 (/proc 또는 /bin/ps — PATH 의 ps 를 쓰지 않음): 그 결과만 흉내 냄
    monkeypatch.setattr(proc, "parent_of", lambda pid: (lambda r: (int(r.split(" ", 1)[0]), r.split(" ", 1)[1]))(tree[pid])
                        if pid in tree else None)
    assert hook.agent_pid("claude") == 400


def test_work_paths_separate_editing_from_looking(tmp_path):
    """작업 위치·파일 수정·patch 만 '작업' 으로 보고, 읽기·명령에 나온 경로는 참고로만 봄."""
    a, b, c, d = (make_repo(tmp_path, n) for n in ("A", "B", "C", "D"))

    def worked(payload):
        return {hook.worktree_root(p) for p in hook.work_paths({"cwd": str(a), **payload})} - {None}

    assert worked({"tool_name": "Read", "tool_input": {"file_path": str(b / "f.py")}}) == {a}
    assert worked({"tool_name": "Bash", "tool_input": {"command": f"git -C {c} log"}}) == {a}
    assert worked({"tool_name": "Edit", "tool_input": {"file_path": str(b / "f.py")}}) == {a, b}
    patch = f"*** Begin Patch\n*** Update File: {d}/src/x.py\n*** End Patch"
    assert worked({"tool_name": "apply_patch", "tool_input": {"input": patch}}) == {a, d}


def test_resumed_session_is_alive_again(tmp_path, monkeypatch):
    """끈 세션을 같은 ID 로 다시 열면 종료 기록을 지우고 새 pid 로 바꿈. 합쳐진 옛 세션은 되살리지 않음."""
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    pids = iter([111, 222])
    monkeypatch.setattr(hook, "agent_pid", lambda agent: next(pids))
    monkeypatch.setattr(hook, "agent_version", lambda agent, pid: None)
    a = make_repo(tmp_path, "A")
    hook.handle("claude", {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(a)}, 100.0)
    hook.handle("claude", {"session_id": "s1", "hook_event_name": "SessionEnd", "cwd": str(a)}, 200.0)
    conn = store.connect()
    assert conn.execute("SELECT ended_at, pid FROM agent_session").fetchone() == (200.0, 111)
    hook.handle("claude", {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(a)}, 300.0)
    assert conn.execute("SELECT ended_at, pid FROM agent_session").fetchone() == (None, 222)
    with conn:
        conn.execute("UPDATE agent_session SET ended_at = 400, continued_in = 's2'")
    hook.handle("claude", {"session_id": "s1", "hook_event_name": "PostToolUse", "cwd": str(a)}, 500.0)
    assert conn.execute("SELECT ended_at FROM agent_session").fetchone() == (400.0,)


def test_resumed_session_takes_the_new_terminal(tmp_path, monkeypatch):
    """cmux 에서 끈 세션을 Orca 에서 resume 하면 env_stack·cmux_surface 를 새 터미널 값으로 바꿈 (옛 cmux 값이 남으면
    who 가 cmux 로 보여 주고 top 이 옛 cmux 탭으로 이동하려 함)."""
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    monkeypatch.setattr(hook, "agent_version", lambda agent, pid: None)
    a = make_repo(tmp_path, "A")
    for k in ("HERDR_ENV", "GHOSTTY_SURFACE_ID"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "WS")
    monkeypatch.setenv("CMUX_SURFACE_ID", "S-1")
    hook.handle("claude", {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(a)}, 100.0)
    conn = store.connect()
    assert conn.execute("SELECT env_stack, cmux_surface FROM agent_session").fetchone() == ("cmux", "S-1")
    monkeypatch.delenv("CMUX_WORKSPACE_ID")
    monkeypatch.delenv("CMUX_SURFACE_ID")
    monkeypatch.setenv("TERM_PROGRAM", "Orca")
    hook.handle("claude", {"session_id": "s1", "hook_event_name": "PostToolUse", "cwd": str(a)}, 200.0)
    assert conn.execute("SELECT env_stack, cmux_surface FROM agent_session").fetchone() == ("cmux", "S-1")
    hook.handle("claude", {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(a)}, 300.0)
    assert conn.execute("SELECT env_stack, cmux_surface FROM agent_session").fetchone() == ("orca", None)


def test_codex_resumed_in_herdr_refreshes_location_without_session_start(tmp_path, monkeypatch):
    from stoner import agents, mcp_server

    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    monkeypatch.delenv("HERDR_ENV", raising=False)
    monkeypatch.delenv("GHOSTTY_SURFACE_ID", raising=False)
    monkeypatch.delenv("TERM_PROGRAM", raising=False)
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "old-workspace")
    monkeypatch.setenv("CMUX_SURFACE_ID", "old-surface")
    payload = {"session_id": "thread", "cwd": str(tmp_path)}
    hook.handle("codex", {**payload, "hook_event_name": "SessionStart"}, 100.0)
    monkeypatch.setattr(agents, "live_sessions", lambda: agents.LiveSessions({"thread": 7}, {"codex"}))

    monkeypatch.delenv("CMUX_WORKSPACE_ID")
    monkeypatch.delenv("CMUX_SURFACE_ID")
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_PANE_ID", "w31:p1")
    hook.handle("codex", {**payload, "hook_event_name": "Stop"}, 200.0)

    with store.connect() as conn:
        assert conn.execute("SELECT env_stack, cmux_surface FROM agent_session").fetchone() == ("herdr", None)
        assert "(herdr)" in mcp_server._who(conn, 201.0)


def test_unknown_pid_is_retried_only_on_prompts(tmp_path, monkeypatch):
    """에이전트 프로세스를 못 찾은 세션도 도구 호출마다 ps 로 다시 찾지 않음 (hook 이 가장 자주 도는 경로)."""
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    calls = []
    monkeypatch.setattr(hook, "agent_pid", lambda agent: calls.append(agent))
    monkeypatch.setattr(hook, "agent_version", lambda agent, pid: None)
    a = make_repo(tmp_path, "A")
    hook.handle("claude", {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(a)}, 100.0)
    for t in (110.0, 120.0, 130.0):
        hook.handle("claude", {"session_id": "s1", "hook_event_name": "PostToolUse", "cwd": str(a)}, t)
    assert len(calls) == 1  # 처음 기록할 때만
    hook.handle("claude", {"session_id": "s1", "hook_event_name": "UserPromptSubmit", "cwd": str(a)}, 140.0)
    assert len(calls) == 2


def test_touch_records_worked_only_for_work_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    a, b = make_repo(tmp_path, "A"), make_repo(tmp_path, "B")
    hook.handle("claude", {"session_id": "s1", "hook_event_name": "PostToolUse", "cwd": str(a), "tool_name": "Read",
                           "tool_input": {"file_path": str(b / "f.py")}}, 100.0)
    conn = store.connect()
    assert dict(conn.execute("SELECT worktree_path, worked_at FROM session_worktree")) == {str(a): 100.0, str(b): None}
    hook.handle("claude", {"session_id": "s1", "hook_event_name": "PostToolUse", "cwd": str(a), "tool_name": "Write",
                           "tool_input": {"file_path": str(b / "f.py")}}, 200.0)
    assert dict(conn.execute("SELECT worktree_path, worked_at FROM session_worktree")) == {str(a): 200.0, str(b): 200.0}


def test_hook_commands_prefer_rust_and_fall_back_to_python(tmp_path, monkeypatch):
    """등록 명령은 Rust 바이너리가 있으면 그것을, 없으면 Python stoner 를 실행 (셸이 파일 유무를 봄)."""
    from stoner import hooks_install
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "venv"))
    monkeypatch.setattr(hooks_install.distribution, "command", lambda: "/x/bin/stoner")
    config = {}
    merge(config, "claude", ["PostToolUse"], True)
    cmd = config["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
    rust = tmp_path / "venv/bin/stoner-hook"
    assert cmd == f"[ -x {rust} ] && exec {rust} claude || exec /x/bin/stoner hook claude"
    wait = config["hooks"]["Stop"][0]["hooks"][0]["command"]
    assert f"exec {tmp_path}/venv/bin/stoner-wait claude || exec /x/bin/stoner hook-wait claude" in wait
    # 실제 셸로 실행: 바이너리가 없으면 Python 쪽, 있으면 Rust 쪽
    fake_py = tmp_path / "py-stoner"
    fake_py.write_text("#!/bin/sh\necho python \"$@\"\n")
    fake_py.chmod(0o755)
    monkeypatch.setattr(hooks_install.distribution, "command", lambda: str(fake_py))
    cmd = hooks_install._command("claude")
    assert subprocess.run(["sh", "-c", cmd], capture_output=True, text=True).stdout == "python hook claude\n"
    rust.parent.mkdir(parents=True)
    rust.write_text("#!/bin/sh\necho rust \"$@\"\n")
    rust.chmod(0o755)
    assert subprocess.run(["sh", "-c", cmd], capture_output=True, text=True).stdout == "rust claude\n"


def test_merge_upgrades_old_python_commands_and_remove_knows_both(tmp_path, monkeypatch):
    """예전 Python 전용 명령으로 등록된 사람은 setup·update 때 명령만 선택형으로 바뀜 (timeout·async 등은 그대로).
    대기자 timeout 만 지금 값으로 맞춤 (예전 8시간)."""
    from stoner import hooks_install
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "venv"))
    old = {"hooks": {"PostToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "/old/stoner hook claude",
                                                                 "timeout": 9, "async": True}]}],
                     "Stop": [{"hooks": [{"type": "command", "command": "/old/stoner hook-wait claude", "asyncRewake": True,
                                          "timeout": 100}]},
                              {"hooks": [{"type": "command", "command": "say done"}]}]}}
    assert not hooks_install.installed(old, "claude", ["PostToolUse"])  # 권한 확인 hook 이 새로 생김 → setup·update 가 추가
    assert merge(old, "claude", ["PostToolUse"], True) == [
        "PostToolUse", "PreToolUse(hook-decide)", "Stop(hook-wait)", "PermissionRequest(hook-notify)",
        "Notification(hook-notify)", "StopFailure(hook-notify)"]
    assert hooks_install.installed(old, "claude", ["PostToolUse"])
    hook = old["hooks"]["PostToolUse"][0]["hooks"][0]
    assert hook["command"].startswith("[ -x ") and hook["timeout"] == 9 and len(old["hooks"]["PostToolUse"]) == 1
    assert old["hooks"]["Stop"][0]["hooks"][0]["timeout"] == hooks_install.WAIT_TIMEOUT == 7 * 86400
    assert merge(old, "claude", ["PostToolUse"], True) == []
    assert set(hooks_install.remove(old, "claude")) == {"PostToolUse", "Stop", "PermissionRequest", "Notification", "StopFailure",
                                                       "PreToolUse"}
    assert old == {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "say done"}]}]}}


def test_claude_turn_boundaries_upgrade_to_synchronous_hooks():
    from stoner import hooks_install

    events = ["SessionStart", "UserPromptSubmit", "PostToolUse", "Stop"]
    config = {}
    merge(config, "claude", events, use_async=True)
    for event in ("SessionStart", "UserPromptSubmit", "Stop"):
        registered, = hooks_install._find(config["hooks"][event], "hook", "claude")
        assert not registered.get("async")
        registered["async"] = True  # previous installation

    assert set(merge(config, "claude", events, use_async=True)) == {"SessionStart", "UserPromptSubmit", "Stop"}
    assert not merge(config, "claude", events, use_async=True)
    assert config["hooks"]["PostToolUse"][0]["hooks"][0]["async"] is True
    waiter, = hooks_install._find(config["hooks"]["Stop"], "hook-wait", "claude")
    assert waiter["asyncRewake"] is True
