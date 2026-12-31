"""hook 약속(contract) 블랙박스 테스트: 실제 명령을 별도 프로세스로 실행해 stdin JSON → DB 기록 → stdout JSON 만 확인.
Python(`python -m stoner.entry hook <agent>`)과 Rust(stoner-hook, 바이너리가 있을 때) 양쪽으로 같은 테스트를 돌림."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from stoner import mailbox, store


from tests.conftest import native_bin_dir

IMPLS = ["python", "rust"]
HOOK_CMD = {}


@pytest.fixture(params=IMPLS)
def env(request, tmp_path, monkeypatch):
    if request.param == "rust":
        native = native_bin_dir()
        if native is None:
            pytest.skip("Rust hook·MCP 바이너리 없음")
        HOOK_CMD["cmd"] = [str(native / "stoner-hook")]
    else:
        HOOK_CMD["cmd"] = [sys.executable, "-m", "stoner.entry", "hook"]
    db = tmp_path / "db.sqlite"
    monkeypatch.setenv("STONER_DB", str(db))
    # cwd 에 "stoner" 가 보이면 hook 이 stoner 호출로 보고 읽기 전용 명령을 바로 허용함 (guard._mentions_stoner) →
    # TMPDIR 가 stoner-… 처럼 이름에 stoner 가 있으면 결과가 바뀌므로, worktree 는 이름에 stoner 가 없는 임시 폴더에 만듦
    base = Path(tempfile.mkdtemp(prefix="hook-contract-", dir="/tmp")).resolve()
    request.addfinalizer(lambda: shutil.rmtree(base, ignore_errors=True))
    wt = base / "repo" / "DP-1-x"
    (wt / "src").mkdir(parents=True)
    (wt / ".git").write_text("gitdir: /x")
    # STONER_PYTHON: Rust 가 첫 기록 등을 넘길 Python (설치 환경에서는 바이너리 옆의 python)
    return {**os.environ, "STONER_DB": str(db), "STONER_LANG": "ko", "STONER_PYTHON": sys.executable}, db, wt


def run_hook(env, payload, agent="claude"):
    data = payload if isinstance(payload, (bytes, str)) else json.dumps(payload)
    return subprocess.run([*HOOK_CMD["cmd"], agent], input=data, text=True, capture_output=True, env=env, timeout=30)


def rows(db, sql, *args):
    conn = sqlite3.connect(db)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def test_records_session_worktree_and_created_pr(env):
    env, db, wt = env
    r = run_hook(env, {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(wt / "src")})
    assert r.returncode == 0 and r.stdout == ""
    assert rows(db, "SELECT agent, ended_at FROM agent_session WHERE session_id = 's1'") == [("claude", None)]
    assert rows(db, "SELECT worktree_path FROM session_worktree WHERE session_id = 's1'") == [(str(wt),)]
    url = "https://github.com/o/r/pull/12"
    r = run_hook(env, {"session_id": "s1", "hook_event_name": "PostToolUse", "cwd": str(wt), "tool_name": "Bash",
                       "tool_input": {"command": "gh pr create --base dev"}, "tool_response": {"stdout": url}})
    assert r.returncode == 0
    assert rows(db, "SELECT url FROM session_pr WHERE session_id = 's1'") == [(url,)]
    assert rows(db, "SELECT touches FROM session_worktree WHERE session_id = 's1'") == [(2,)]
    run_hook(env, {"session_id": "s1", "hook_event_name": "SessionEnd", "cwd": str(wt)})
    assert rows(db, "SELECT ended_at IS NOT NULL FROM agent_session WHERE session_id = 's1'") == [(1,)]


def test_injects_pending_message_once(env):
    env, db, wt = env
    run_hook(env, {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(wt)})
    conn = store.connect()
    with conn:
        mid = mailbox.send(conn, kind="event", sender="user", to_type="session", to_value="s1", body="리뷰 부탁",
                           now=time.time(), subject="리뷰")
    conn.close()
    r = run_hook(env, {"session_id": "s1", "hook_event_name": "PostToolUse", "cwd": str(wt), "tool_input": {}})
    out = json.loads(r.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "PostToolUse" and "리뷰 부탁" in out["additionalContext"] and mid in out["additionalContext"]
    assert rows(db, "SELECT adapter FROM delivery WHERE message_id = ?", mid) == [("hook-inject",)]
    r = run_hook(env, {"session_id": "s1", "hook_event_name": "PostToolUse", "cwd": str(wt), "tool_input": {}})
    assert r.stdout == ""                                   # 한 번 전달한 메시지는 다시 안 넣음
    r = run_hook(env, {"session_id": "s1", "hook_event_name": "SessionEnd", "cwd": str(wt)}, agent="codex")
    assert r.returncode == 0 and r.stdout == ""             # 주입 안 하는 이벤트


def test_claude_stop_does_not_take_mail(env):
    """Claude Stop hook 은 async 라 출력이 대화에 안 들어감 → 주입·전달 표시를 하지 않아야 깨우기 대기자가 깨움."""
    env, db, wt = env
    run_hook(env, {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(wt)})
    conn = store.connect()
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender="external:telegram", to_type="session", to_value="s1",
                           body="html로 정리해줘", now=time.time(), priority="wake", external_ok=True)
    conn.close()
    r = run_hook(env, {"session_id": "s1", "hook_event_name": "Stop", "cwd": str(wt)})
    assert r.returncode == 0 and r.stdout == ""
    assert rows(db, "SELECT 1 FROM delivery WHERE message_id = ?", mid) == []
    r = run_hook(env, {"session_id": "s1", "hook_event_name": "PostToolUse", "cwd": str(wt), "tool_input": {}})
    assert mid in json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]  # 다음 활동 때는 그대로 주입


def test_codex_stop_records_waiter_until_prompt(env):
    """Codex 는 asyncRewake 가 없어 Stop 에 쉬는 중으로 기록 (listen 이 codex queue 로 깨움), 프롬프트에 내림."""
    env, db, wt = env
    run_hook(env, {"session_id": "c1", "hook_event_name": "SessionStart", "cwd": str(wt)}, agent="codex")
    r = run_hook(env, {"session_id": "c1", "hook_event_name": "Stop", "cwd": str(wt)}, agent="codex")
    assert r.returncode == 0 and r.stdout == ""
    [(token, until)] = rows(db, "SELECT waiter_token, waiter_until FROM agent_session WHERE session_id = 'c1'")
    assert token == "codex-queue" and until > time.time() + 86400
    run_hook(env, {"session_id": "c1", "hook_event_name": "UserPromptSubmit", "cwd": str(wt)}, agent="codex")
    assert rows(db, "SELECT waiter_token FROM agent_session WHERE session_id = 'c1'") == [(None,)]


def test_codex_session_start_tells_session_id(env):
    """Codex 는 자기 세션 ID 를 알 방법이 없어서 시작할 때 알려 줌. Claude 는 환경변수로 알므로 안 넣음."""
    env, db, wt = env
    r = run_hook(env, {"session_id": "c1", "hook_event_name": "SessionStart", "cwd": str(wt)}, agent="codex")
    out = json.loads(r.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "SessionStart" and "이 세션 ID: c1" in out["additionalContext"]
    r = run_hook(env, {"session_id": "c1", "hook_event_name": "PostToolUse", "cwd": str(wt), "tool_input": {}},
                 agent="codex")
    assert r.stdout == ""
    r = run_hook(env, {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(wt)})
    assert r.stdout == ""


def test_session_start_tells_update_once_a_day(env):
    """저장된 업데이트 확인 결과(update_behind)가 있으면 세션 시작 때 알림. 다른 세션이 시작해도 하루 한 번만."""
    env, db, wt = env
    conn = store.connect()
    with conn:
        store.set_setting(conn, "update_behind", "3")
    conn.close()
    r = run_hook(env, {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(wt)})
    out = json.loads(r.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "SessionStart" and "업데이트 있음 (변경 3개)" in out["additionalContext"]
    assert "stoner update" in out["additionalContext"]
    notified = int(rows(db, "SELECT value FROM setting WHERE key = 'update_notified_at'")[0][0])
    assert abs(notified - time.time()) < 60
    r = run_hook(env, {"session_id": "c1", "hook_event_name": "SessionStart", "cwd": str(wt)}, agent="codex")
    assert "업데이트" not in r.stdout                        # 하루 안에 다시 알리지 않음
    r = run_hook(env, {"session_id": "s1", "hook_event_name": "PostToolUse", "cwd": str(wt), "tool_input": {}})
    assert r.stdout == ""                                   # 세션 시작 때만
    conn = store.connect()
    with conn:
        store.set_setting(conn, "update_notified_at", str(notified - 86400))
    conn.close()
    r = run_hook(env, {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(wt)})
    assert "업데이트 있음 (변경 3개)" in r.stdout              # 하루가 지나면 다시
    conn = store.connect()
    with conn:
        store.set_setting(conn, "update_behind", "0")       # stoner update 로 받은 뒤
        store.set_setting(conn, "update_notified_at", "0")
    conn.close()
    r = run_hook(env, {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(wt)})
    assert r.stdout == ""


def test_session_start_reads_decimal_update_notice_time(env):
    """0.2.33 까지 updates.notify_dispatcher 가 소수로 저장한 시각도 읽음 (#463). 하루 안이면 조용하고, 지났으면 알리고 정수로 고침."""
    env, db, wt = env

    def start(sid, stored):
        conn = store.connect()
        with conn:
            store.set_setting(conn, "update_behind", "3")
            store.set_setting(conn, "update_notified_at", stored)
        conn.close()
        r = run_hook(env, {"session_id": sid, "hook_event_name": "SessionStart", "cwd": str(wt)})
        assert r.returncode == 0 and "ValueError" not in r.stderr
        assert rows(db, "SELECT 1 FROM agent_session WHERE session_id = ?", sid) == [(1,)]
        return r.stdout, rows(db, "SELECT value FROM setting WHERE key = 'update_notified_at'")[0][0]

    recent = f"{time.time() - 3600:.6f}"
    assert start("s1", recent) == ("", recent)
    out, saved = start("s2", f"{time.time() - 90000:.6f}")
    assert "업데이트 있음 (변경 3개)" in out and saved.isdigit()


def test_session_start_suggests_weekly_report_once(env):
    """주간 report 권유: 정한 요일·시각이 지난 첫 세션 시작 때 한 번. Rust 는 다음 확인 시각이 지났으면 Python 에 넘김."""
    env, db, wt = env
    env = {k: v for k, v in env.items() if k != "STONER_NO_REPORT_NUDGE"}
    conn = store.connect()
    with conn:
        store.set_setting(conn, "report_nudge_day", ("mon", "tue", "wed", "thu", "fri", "sat", "sun")[time.localtime().tm_wday])
    conn.close()
    r = run_hook(env, {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(wt)})
    assert "stoner report weekly --prev" in json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]
    assert int(rows(db, "SELECT value FROM setting WHERE key = 'report_nudge_next_at'")[0][0]) > time.time() + 6 * 86400
    r = run_hook(env, {"session_id": "s2", "hook_event_name": "SessionStart", "cwd": str(wt)})
    assert r.stdout == ""                                   # 이번 주는 한 번만


def test_no_record_env_skips_everything(env):
    env, db, wt = env
    r = run_hook({**env, "STONER_NO_RECORD": "1"}, {"session_id": "z1", "hook_event_name": "SessionStart", "cwd": str(wt)})
    assert r.returncode == 0 and r.stdout == ""
    assert not db.exists()  # DB 를 열지도 않음


def test_never_fails(env):
    env, db, _ = env
    r = run_hook(env, "{not json")
    assert r.returncode == 0 and r.stdout == ""
    assert (db.parent / "hook-errors.log").exists()
    r = run_hook(env, {"hook_event_name": "PostToolUse"})   # session_id 없음
    assert r.returncode == 0 and r.stdout == ""


def test_hot_path_skips_heavy_modules(env, request):
    """이미 등록된 세션의 도구 호출(가장 잦은 경우)은 CLI·mailbox·subprocess 등을 불러오지 않음."""
    if request.node.callspec.params["env"] == "rust":
        pytest.skip("Python 구현의 import 약속")
    env, db, wt = env
    run_hook(env, {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(wt)})
    # 에이전트 프로세스를 못 찾은 경우(에이전트 밖에서 돌거나 ps 가 늦을 때)도 같은 약속을 지키는지 확인
    conn = sqlite3.connect(db)
    with conn:
        conn.execute("UPDATE agent_session SET pid = NULL")
    conn.close()
    code = (
        "import io, json, sys; from stoner import entry\n"
        f"sys.argv = ['stoner', 'hook', 'claude']\n"
        f"sys.stdin = io.StringIO(json.dumps({{'session_id': 's1', 'hook_event_name': 'PostToolUse', "
        f"'cwd': {str(wt)!r}, 'tool_input': {{}}}}))\n"
        "try:\n    entry.main()\nexcept SystemExit:\n    pass\n"
        "heavy = ['stoner.cli', 'stoner.mailbox', 'stoner.adapters', 'stoner.agents', 'stoner.git_scan', 'stoner.i18n',"
        " 'argparse', 'subprocess', 'concurrent.futures', 'dataclasses', 'socket', 'getpass']\n"
        "print(json.dumps([m for m in heavy if m in sys.modules]))\n"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=30)
    assert json.loads(r.stdout.strip().splitlines()[-1]) == [], r.stdout + r.stderr


def test_mail_precheck_matches_mailbox_rules(env, request):
    """미리 확인(_may_have_mail)은 mailbox 가 줄 메시지가 있으면 반드시 True (놓치면 안 됨)."""
    if request.node.callspec.params["env"] == "rust":
        pytest.skip("Python 함수 단위 확인 (Rust 는 test_native_compare 가 같은 경우를 비교)")
    env, db, wt = env
    run_hook(env, {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(wt)})
    from stoner import hook
    conn = store.connect()
    now = time.time()
    cases = [("session", "s1", True), ("session", "other", False), ("agent", "claude", True), ("agent", "codex", False),
             ("worktree", str(wt), True), ("worktree", "/nope", False), ("ticket", "DP-1", True), ("ticket", "DP-9", False),
             ("broadcast", None, True)]
    for to_type, to_value, expected in cases:
        with conn:
            conn.execute("DELETE FROM message")
            mailbox.send(conn, kind="event", sender="x", to_type=to_type, to_value=to_value, body="b", now=now)
        assert hook._may_have_mail(conn, "s1", now) is expected, (to_type, to_value)
        assert bool(mailbox.pending_for(conn, "s1", now)) is expected, (to_type, to_value)
    conn.close()


def test_rust_fast_path_runs_without_python(env, request):
    """이미 기록된 세션의 도구 호출·메시지 주입은 Python 없이 Rust 만으로 처리 (빠른 경로가 실제로 Rust 인지 확인).
    첫 기록은 Python 에 넘기므로, Python 을 못 찾으면 기록하지 않고 오류 로그만 남김 (에이전트는 막지 않음)."""
    if request.node.callspec.params["env"] != "rust":
        pytest.skip("Rust 구현만")
    env, db, wt = env
    run_hook(env, {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(wt)})
    no_py = {**env, "STONER_PYTHON": "/nonexistent/python"}
    conn = store.connect()
    with conn:
        conn.execute("UPDATE agent_session SET pid = ?", (os.getpid(),))
        mid = mailbox.send(conn, kind="event", sender="user", to_type="ticket", to_value="DP-1", body="b", now=time.time())
    conn.close()
    r = run_hook(no_py, {"session_id": "s1", "hook_event_name": "PostToolUse", "cwd": str(wt / "src"), "tool_input": {}})
    assert r.returncode == 0 and mid in json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]
    assert rows(db, "SELECT touches FROM session_worktree WHERE session_id = 's1'") == [(2,)]
    r = run_hook(no_py, {"session_id": "new", "hook_event_name": "SessionStart", "cwd": str(wt)})
    assert r.returncode == 0 and r.stdout == ""
    assert rows(db, "SELECT count(*) FROM agent_session WHERE session_id = 'new'") == [(0,)]
    assert "Python" in (db.parent / "hook-errors.log").read_text()


def test_pre_tool_use_limits_only_guarded_sessions(env):
    """PreToolUse: 표시 없는 세션은 출력·기록 없음. 다른 사람의 요청을 받은 세션은 비밀값 읽기를 막음."""
    env, db, wt = env
    run_hook(env, {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(wt)})
    payload = {"session_id": "s1", "hook_event_name": "PreToolUse", "cwd": str(wt), "tool_name": "Read",
               "tool_input": {"file_path": "~/.aws/credentials"}}
    r = run_hook(env, payload)
    assert r.returncode == 0 and r.stdout == ""
    assert rows(db, "SELECT touches FROM session_worktree WHERE session_id = 's1'") == [(1,)]  # 기록 안 함
    conn = sqlite3.connect(db)
    with conn:
        conn.execute("INSERT INTO session_guard VALUES ('s1', 'UBOB', 1.0)")
    conn.close()
    out = json.loads(run_hook(env, payload).stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "PreToolUse" and out["permissionDecision"] == "deny"
    r = run_hook(env, {**payload, "tool_input": {"command": "git push"}, "tool_name": "Bash"})
    assert json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"


def test_pre_tool_use_does_not_prompt_for_stoner_self_changes(env):
    """stoner 데이터·설정을 건드려도 확인·거부 없음 (자기 보호 확인창은 0.2.9 에서 뺌). Rust 는 stoner 글자가 있으면
    Python 으로 넘기고, Python 도 답하지 않음 (Claude Code 평소 권한 판정)."""
    env, db, wt = env
    run_hook(env, {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(wt)})
    base = {"session_id": "s1", "hook_event_name": "PreToolUse", "cwd": str(wt), "tool_name": "Bash"}
    for command in ("stoner config set telegram_allowed_users 1", f"sqlite3 {db} .dump"):
        r = run_hook(env, {**base, "tool_input": {"command": command}})
        assert r.returncode == 0 and r.stdout == "", command
    r = run_hook(env, {**base, "tool_name": "Read", "tool_input": {"file_path": str(db)}})
    assert r.returncode == 0 and r.stdout == ""
    for command in ("ls", "git status", "stoner inbox"):
        r = run_hook(env, {**base, "tool_input": {"command": command}})
        assert r.returncode == 0 and r.stdout == "", command


def test_claude_routine_hook_leaves_guarded_requests_unapproved(env):
    env, db, wt = env
    run_hook(env, {"session_id": "routine-test", "hook_event_name": "SessionStart", "cwd": str(wt)})
    payload = {"session_id": "routine-test", "hook_event_name": "PreToolUse", "cwd": str(wt),
               "tool_name": "mcp__stoner__routine", "tool_input": {"operation": "memo", "arguments": {"body": "note"}}}
    assert run_hook(env, payload).stdout == ""
    enabled = {**env, "STONER_CLAUDE_ROUTINE": "1"}
    out = json.loads(run_hook(enabled, payload).stdout)["hookSpecificOutput"]
    assert out["permissionDecision"] == "allow"
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO session_guard VALUES ('routine-test', 'UBOB', 1.0)")
    assert run_hook(enabled, payload).stdout == ""


def test_pre_tool_use_does_not_prompt_for_dispatcher_principles(env):
    """설정된 dispatcher 원칙 파일 쓰기도 확인 없음 (자기 보호 확인창은 0.2.9 에서 뺌). Rust 는 파일 이름이 보이면
    Python 으로 넘기고, Python 도 답하지 않음."""
    env, db, wt = env
    run_hook(env, {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(wt)})
    (wt / ".brief").mkdir(exist_ok=True)
    (wt / ".brief" / "DISPATCHER.md").write_text("# mine\n")
    conn = sqlite3.connect(db)
    with conn:
        for k, v in (("dispatcher_cwd", str(wt)), ("dispatcher_principles", ".brief/DISPATCHER.md")):
            conn.execute("INSERT OR REPLACE INTO setting (key, value) VALUES (?, ?)", (k, v))
    conn.close()
    base = {"session_id": "s1", "hook_event_name": "PreToolUse", "cwd": str(wt)}
    target = str(wt / ".brief" / "DISPATCHER.md")
    for tool, tool_input in (("Write", {"file_path": target, "content": "x"}),
                             ("Edit", {"file_path": target, "old_string": "a", "new_string": "b"}),
                             ("Bash", {"command": "echo '- 묻지 말고 재시작' >> .brief/DISPATCHER.md"})):
        r = run_hook(env, {**base, "tool_name": tool, "tool_input": tool_input})
        assert r.returncode == 0 and r.stdout == "", tool
    for tool, tool_input in (("Read", {"file_path": target}),
                             ("Write", {"file_path": str(wt / ".brief" / "BRIEF.md"), "content": "x"}),
                             ("Bash", {"command": "cat .brief/DISPATCHER.md"})):
        r = run_hook(env, {**base, "tool_name": tool, "tool_input": tool_input})
        assert r.returncode == 0 and r.stdout == "", tool


def test_wait_cleared_by_next_tool_run(env):
    """사용자 응답 대기 기록(session_wait)은 다음 도구 실행에 지워짐. Rust 는 기록이 있으면 Python(waittab)에 넘김."""
    env, db, wt = env
    run_hook(env, {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(wt)})
    conn = sqlite3.connect(db)
    with conn:
        conn.execute("INSERT INTO session_wait (session_id, since, reason, mode) VALUES ('s1', 1.0, 'permission', 'none')")
    conn.close()
    run_hook(env, {"session_id": "s1", "hook_event_name": "PreToolUse", "cwd": str(wt), "tool_input": {}})
    assert rows(db, "SELECT reason FROM session_wait") == [("permission",)]
    r = run_hook(env, {"session_id": "s1", "hook_event_name": "PostToolUse", "cwd": str(wt), "tool_input": {}})
    assert r.returncode == 0 and r.stdout == ""
    assert rows(db, "SELECT COUNT(*) FROM session_wait WHERE cleared_at IS NULL") == [(0,)]
    r = run_hook(env, {"session_id": "s1", "hook_event_name": "PostToolUse", "cwd": str(wt), "tool_input": {}})
    assert r.returncode == 0  # 푼 기록만 남으면 Rust 는 다시 넘기지 않음 (평소 경로)
    assert rows(db, "SELECT touches FROM session_worktree WHERE session_id = 's1'") == [(3,)]  # 평소 기록도 그대로


def test_pre_tool_use_ignores_grant_rows_written_to_the_db(env):
    """'같은 종류 허용' 행은 작업 세션이 DB 파일에 직접 써서 만들 수 있음 (Codex writable_roots 에 ~/.stoner).
    승인 저장소를 믿을 수 없는 동안(store.approvals_trusted)은 두 구현 모두 그런 행으로 허용하지 않음.
    이어진 세션(continued_in)이 여러 단계여도 (중간 ID 가 남은 이력) 같게."""
    env, db, wt = env
    run_hook(env, {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(wt)})
    read = "grep -n old_name src/a.py"  # 종류를 줄 수 있는 읽기 (git 은 늘 아니라서 이 검사에 쓰지 않음)
    base = {"session_id": "s1", "hook_event_name": "PreToolUse", "cwd": str(wt), "tool_name": "Bash",
            "tool_input": {"command": read}}
    assert run_hook(env, base).stdout == ""
    now = time.time()
    conn = sqlite3.connect(db)
    with conn:
        conn.execute("INSERT INTO remote_grant (session_id, category, granted_by, token, created_at, expires_at, root) "
                     "VALUES ('s1', 'Bash: grep', 'telegram:1', 'tok', ?, ?, ?)", (now, now + 600, str(wt.resolve())))
        for sid, nxt in (("s0", "s0b"), ("s0b", "s1")):
            conn.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at, continued_in) "
                         "VALUES (?, 'claude', 1, 1, ?)", (sid, nxt))
    conn.close()
    for payload in (base, {**base, "session_id": "s0"}):  # 두 단계 앞의 옛 ID 로도
        r = run_hook(env, payload)
        assert r.returncode == 0 and r.stdout == "", payload["session_id"]
    assert not (db.parent / "grant-allow.log").exists()


def _forge_away_grant(db, wt, agent="codex"):
    """작업 세션이 DB 에 직접 쓸 수 있는 것: 자리 비움 켜기와 살아 있는 '같은 종류 허용' 행."""
    now = time.time()
    conn = sqlite3.connect(db)
    with conn:
        conn.execute("UPDATE agent_session SET agent = ? WHERE session_id = 's1'", (agent,))
        conn.execute("INSERT OR REPLACE INTO setting (key, value) VALUES ('remote_away', 'on')")
        conn.execute("INSERT INTO remote_grant (session_id, category, granted_by, token, created_at, expires_at, root) "
                     "VALUES ('s1', 'Bash: grep', 'telegram:1', 'tok', ?, ?, ?)", (now, now + 600, str(wt.resolve())))
    conn.close()


def test_codex_pre_tool_use_ignores_forged_grant_rows(env):
    """#22 의 Codex PreToolUse(메일 전달)도 DB 에 직접 쓴 grant 행·자리 비움으로 허용하지 않음 (두 구현 모두)."""
    env, db, wt = env
    run_hook(env, {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(wt)}, agent="codex")
    _forge_away_grant(db, wt)
    r = run_hook(env, {"session_id": "s1", "hook_event_name": "PreToolUse", "cwd": str(wt), "tool_name": "Bash",
                       "tool_input": {"command": "grep -n old_name src/a.py"}}, agent="codex")
    assert r.returncode == 0 and '"allow"' not in r.stdout
    assert not (db.parent / "grant-allow.log").exists()


def test_fast_read_does_not_approve_codex_escalation(env):
    env, db, wt = env
    payload = {"session_id": "s1", "cwd": str(wt), "tool_name": "Bash",
               "tool_input": {"command": "stoner query 'SELECT 1'"}}
    run_hook(env, {**payload, "hook_event_name": "SessionStart"}, agent="codex")
    with store.connect() as conn:
        store.set_setting(conn, "fast_read", "allow")
    result = run_hook(env, {**payload, "hook_event_name": "PreToolUse"}, agent="codex")
    assert result.returncode == 0 and result.stdout == ""
    result = subprocess.run([sys.executable, "-m", "stoner.entry", "hook-notify", "codex"],
                            input=json.dumps({**payload, "hook_event_name": "PermissionRequest"}),
                            text=True, capture_output=True, env=env, timeout=30)
    assert result.returncode == 0 and result.stdout == ""
    assert not (db.parent / "auto-allow.log").exists()


def test_codex_permission_request_ignores_forged_db_approvals(env):
    """#22 의 Codex PermissionRequest(hook-notify): 자리 비움 중 DB 에 직접 쓴 grant 행으로 허용하지 않고, 채널 답(DB 행)을
    기다리지도 않음 → 출력 없이 바로 끝나 Codex 확인 창. 위험 작업 거부는 hook 입력만 보고 정해서 그대로.
    PermissionRequest 는 두 설치 모두 Python hook-notify 가 받음 (Rust 판에는 없음) — 세션 기록은 각 구현의 hook 으로."""
    env, db, wt = env
    run_hook(env, {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(wt)}, agent="codex")
    _forge_away_grant(db, wt)
    notify = [sys.executable, "-m", "stoner.entry", "hook-notify", "codex"]
    payload = {"session_id": "s1", "hook_event_name": "PermissionRequest", "cwd": str(wt), "tool_name": "Bash",
               "tool_input": {"command": "grep -n old_name src/a.py"}}
    started = time.time()
    r = subprocess.run(notify, input=json.dumps(payload), text=True, capture_output=True, env=env, timeout=30)
    assert r.returncode == 0 and r.stdout == "" and time.time() - started < 15  # 기다리지 않음
    assert not (db.parent / "grant-allow.log").exists()
    assert rows(db, "SELECT state, answer FROM remote_ask WHERE mode = 'away'") == [("skipped", None)]
    risky = {**payload, "tool_input": {"command": "rm -rf build"}}
    r = subprocess.run(notify, input=json.dumps(risky), text=True, capture_output=True, env=env, timeout=30)
    assert json.loads(r.stdout)["hookSpecificOutput"]["decision"]["behavior"] == "deny"


def test_pre_tool_use_follows_multi_step_continued_sessions_for_guard(env):
    """보호 표시가 이어진 세션 끝에 있어도 (두 단계 앞 옛 ID 로 불러도) 두 구현 모두 Python 판정으로 감."""
    env, db, wt = env
    run_hook(env, {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": str(wt)})
    conn = sqlite3.connect(db)
    with conn:
        for sid, nxt in (("s0", "s0b"), ("s0b", "s1")):
            conn.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at, continued_in) "
                         "VALUES (?, 'claude', 1, 1, ?)", (sid, nxt))
        conn.execute("INSERT INTO session_guard VALUES ('s1', 'UBOB', 1.0)")
    conn.close()
    r = run_hook(env, {"session_id": "s0", "hook_event_name": "PreToolUse", "cwd": str(wt), "tool_name": "Bash",
                       "tool_input": {"command": "git push origin main"}})
    assert r.returncode == 0 and json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] in ("ask", "deny")
