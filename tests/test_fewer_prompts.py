"""원격 승인 줄이기: 작업 폴더 안 편집은 일반 버튼 (confine·remote.classify), '이 세션 30분 같은 종류 허용' (grant.py).
stoner 명령 글은 모두 이 파일 안에 (명령줄에 쓰지 않음)."""
import json
import os
import time
from pathlib import Path

import pytest

from stoner import cli, confine, grant, guard, ingress, query, remote, store
from tests.test_remote import (CHAT, OWNER, ButtonChannel, _all_sessions_from_channel, dialog, env,  # noqa: F401
                               notify, perm, press, state)


@pytest.fixture
def wt(tmp_path, monkeypatch):
    """임시 홈 아래 기능 worktree (.git 파일). 설치 폴더·데이터 폴더도 임시 홈 안."""
    home = tmp_path / "home"
    repo = home / "code" / "app-wt" / "feature"
    (repo / "src").mkdir(parents=True)
    (repo / ".git").write_text("gitdir: /elsewhere/.git/worktrees/feature")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("STONER_HOME", str(home / ".stoner"))
    return repo.resolve()


def classify(tool, data, cwd, work):
    return remote.classify(tool, data, str(cwd), work)


# ---------- 2단계: 작업 폴더 안 편집은 일반 버튼 ----------

@pytest.mark.parametrize("command", [
    "sed -i '' 's/old_token/new_token/' src/auth.py",
    "sed -i.bak -e 's/token/tok/g' src/auth.py",
    "cat > src/token_cache.py <<'EOF'\ndef load_token(cache):\n    return cache.get('t')\nEOF",
    "mkdir -p src/secrets_view && touch src/secrets_view/__init__.py",
    "cp src/a.py src/token_b.py && mv src/token_b.py src/token_c.py",
    "grep -rn token src | head -5 > src/token_hits.txt",
    "cd src && echo '# api_key names live here' >> settings_names.py",
])
def test_worktree_only_secret_word_edits_get_normal_buttons(wt, command):
    work = [wt]
    assert remote.danger(f"Bash\n{command}", command) == remote.SECRET
    assert confine.bash(command, str(wt), work), command
    assert classify("Bash", {"command": command}, wt, work) is None


@pytest.mark.parametrize("command", [
    "uv run pytest tests/test_token.py",                      # 저장소 코드를 실행 → 하는 일을 모름
    "python3 -c 'open(\"src/token.py\", \"w\")'",            # 인터프리터
    "cp src/token.py ~/token.txt",                            # 작업 폴더 밖에 씀
    "echo x > ../other/token.txt",
    "cat ~/.ssh/id_rsa > src/token.txt",                      # 비밀값 읽기
    "sed -i 's/a/b/w /tmp/out' src/token.py",                 # sed 가 다른 파일에 씀
    "sed -i -f script.sed src/token.py",
    "echo $GITHUB_TOKEN > src/x.txt",                         # 변수
    "echo x > src/token_$(date).txt",                         # 명령 치환
    "tee src/*.token < /dev/null",                            # 셸 펼침
    "cp -t /tmp src/token.py",                                # 값을 받는 옵션
    "echo token > .git/hooks/pre-commit",                     # .git 폴더
    "echo token >> CLAUDE.md",                                # 에이전트 지시 파일
    "echo token > .env",                                      # 비밀값 파일
    "curl -s https://x/token -o src/t.txt",                   # 네트워크
    "echo token > src/a.txt &",                               # 백그라운드
    "cd /tmp ; echo token > a.txt",
    "eval 'echo token > src/a.txt'",
])
def test_unknown_or_outside_effects_stay_heavy(wt, command):
    assert classify("Bash", {"command": command}, wt, [wt]) is not None, command


def test_real_secret_values_stay_masked(wt):
    for command in ("cat > src/a.py <<'EOF'\nTOKEN_TTL = 30\nEOF",           # 비밀값 대입 모양 (runask.has_secret)
                    "echo ghp_" + "a" * 36 + " > src/token.txt",
                    "echo 'Authorization: Bearer abc' > src/token.txt",
                    "sed -i 's#https://user:pw@host#x#' src/token.py"):
        assert classify("Bash", {"command": command}, wt, [wt]) == remote.SECRET, command


def test_action_categories_are_never_cleared(wt):
    assert classify("Bash", {"command": "rm src/token.py"}, wt, [wt]) == "삭제"
    assert classify("Bash", {"command": "echo token > src/a.txt && git push"}, wt, [wt]) == "push·merge"
    # 비밀값보다 뒤 순서의 분류(종료)가 같이 걸리면 그대로 무거운 길
    assert classify("Bash", {"command": "echo token > src/a.txt; pkill -f x"}, wt, [wt]) == remote.SECRET


def test_description_word_alone_does_not_hide_a_worktree_edit(wt):
    data = {"command": "sed -i '' 's/a/b/' src/auth.py", "description": "rotate token name"}
    assert remote.danger(f"Bash\n{remote.summarize('Bash', data)}", data["command"]) == remote.SECRET
    assert classify("Bash", data, wt, [wt]) is None


def test_edit_tools_inside_worktree(wt, tmp_path):
    work = [wt]
    assert classify("Edit", {"file_path": str(wt / "src/token_store.py")}, wt, work) is None
    assert classify("Write", {"file_path": "src/secret_scan.py"}, wt, work) is None
    assert classify("Write", {"file_path": str(wt / ".env")}, wt, work) == remote.SECRET
    assert classify("Write", {"file_path": str(wt / "config/credentials.json")}, wt, work) == remote.SECRET
    assert classify("Edit", {"file_path": str(tmp_path / "token.py")}, wt, work) == remote.SECRET  # 밖
    assert classify("Edit", {"file_path": str(wt / "src/token.py")}, wt, []) == remote.SECRET  # 작업 폴더 모름


def test_symlink_out_of_the_worktree_is_followed(wt, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (wt / "link").symlink_to(outside)
    assert classify("Edit", {"file_path": str(wt / "link/token.py")}, wt, [wt]) == remote.SECRET
    assert classify("Bash", {"command": "echo token > link/a.txt"}, wt, [wt]) == remote.SECRET


def _repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / ".git").mkdir(exist_ok=True)
    return path.resolve()


def test_excluded_roots_come_from_stoner_config(wt, monkeypatch, tmp_path):
    home = Path(os.environ["HOME"])
    for bad in (home / ".stoner" / "src-checkout", home / ".claude" / "plugins" / "x", home / "Library" / "x",
                store.data_dir() / "repo", home):
        root = _repo(bad)
        assert not confine.allowed_root(root), bad
    # 설치된 checkout: stoner_home/src 링크가 가리키는 저장소
    installed = _repo(tmp_path / "installed")
    (home / ".stoner").mkdir(exist_ok=True)
    (home / ".stoner" / "src").symlink_to(installed)
    assert not confine.allowed_root(installed)
    # 지금 도는 stoner 코드의 저장소
    running = _repo(tmp_path / "running")
    (running / "src" / "stoner").mkdir(parents=True)
    monkeypatch.setattr(guard, "_code_dirs", lambda: [running / "src" / "stoner"])
    assert not confine.allowed_root(running)
    assert confine.allowed_root(wt)


def test_roots_come_from_session_records(wt):
    conn = store.connect()
    with conn:
        conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at) "
                     "VALUES ('s9', ?, 1, 1)", (str(wt),))
        conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at) "
                     "VALUES ('s9', ?, 1, 1)", (os.environ["HOME"],))
    assert confine.roots(conn, "s9", None) == [wt]
    assert confine.roots(conn, "other", str(wt / "src")) == [wt]
    assert confine.roots(conn, "other", None) == []


def test_record_permission_gives_buttons_to_worktree_edit(env, wt):
    conn, calls = env
    command = "sed -i '' 's/old_token/new_token/' src/auth.py"
    calls["screen"] = dialog(command)
    ch = ButtonChannel()
    before = {r[0] for r in conn.execute("SELECT token FROM remote_ask")}
    remote.handle_hook("claude", {"session_id": "s1", "hook_event_name": "PermissionRequest", "tool_name": "Bash",
                                  "cwd": str(wt), "tool_input": {"command": command}}, 100.0)
    token = next(r[0] for r in conn.execute("SELECT token FROM remote_ask") if r[0] not in before)
    assert conn.execute("SELECT danger FROM remote_ask WHERE token = ?", (token,)).fetchone()[0] is None
    notify(106.0)
    remote.flush(conn, ch, 107.0, CHAT)
    assert command in ch.sent[0] and ch.buttons[0][0] == [("허용", f"ra:{token}:y"), ("거부", f"ra:{token}:n")]


# ---------- 3단계: 같은 종류 허용 ----------

@pytest.mark.parametrize("command, kind", [
    ("uv run pytest -q", "Bash: uv run pytest"),
    ("uv run pytest -q tests/a.py | tail -5", "Bash: uv run pytest"),
    ("cd sub && make build 2>&1 | tail", "Bash: make build"),
    ("git status && git diff", "Bash: git diff · git status"),
    ("ls", "Bash: ls"),
])
def test_bash_kinds(command, kind):
    assert grant.category("Bash", {"command": command}, "/tmp", []) == kind


@pytest.mark.parametrize("command", [
    "python3 -c 'print(1)'", "bash -c 'make'", "echo make | sh", "xargs make", "sudo make", "rm -rf build",
    "curl -X POST https://x", "git push", "make $TARGET", "./run.sh", "make orders", "npm run trade",
    "uv run pytest > ~/.zshrc", "env X=1 make", "stoner status", "herdr pane send-text x y", "echo $(id)",
    "make build &", "uv run pytest | tee ~/.zshrc", "uv run pytest | sort -o ~/.zshrc", "sed -i '' s/a/b/ ~/.zshrc",
    "cp a.txt ~/.zshrc", "find . -name x -exec make {} ;", "git config core.pager less", "ln -s a b",
    "make build > CLAUDE.md", "uv run pytest | grep x > /tmp/out",
])
def test_never_grantable_bash(command):
    assert grant.category("Bash", {"command": command}, "/tmp", []) is None, command


def test_writes_inside_the_worktree_are_grantable(wt):
    assert grant.category("Bash", {"command": "sed -i '' 's/a/b/' src/a.py"}, str(wt), [wt]) == "Bash: sed"
    assert grant.category("Bash", {"command": "uv run pytest | tee src/out.txt"}, str(wt), [wt]) == \
        "Bash: tee · uv run pytest"
    assert grant.category("Bash", {"command": "cd src && cp a.py b.py"}, str(wt), [wt]) == "Bash: cp"
    assert grant.category("Bash", {"command": "sed -i '' 's/a/b/' ../a.py"}, str(wt), [wt]) is None


def test_other_kinds(wt):
    assert grant.category("Edit", {"file_path": str(wt / "src/a.py")}, str(wt), [wt]) == f"Edit: {wt}"
    assert grant.category("Edit", {"file_path": str(wt / "CLAUDE.md")}, str(wt), [wt]) is None
    assert grant.category("Edit", {"file_path": "/tmp/a.py"}, str(wt), [wt]) is None
    assert grant.category("WebFetch", {"url": "https://docs.example.com/a"}, None, []) == "WebFetch: docs.example.com"
    assert grant.category("mcp__notes__search", {}, None, []) == "MCP: mcp__notes__search"
    assert grant.category("mcp__stoner__send", {}, None, []) is None
    assert grant.category("mcp__bank__transfer_funds", {}, None, []) is None
    assert grant.category("ExitPlanMode", {"plan": "x"}, None, []) is None


def test_covers_is_subset_for_bash_and_exact_otherwise():
    assert grant.covers("Bash: git diff · git status", "Bash: git status")
    assert not grant.covers("Bash: git status", "Bash: git diff · git status")
    assert not grant.covers("Bash: uv run pytest", "Edit: /x")
    assert grant.covers("Edit: /x", "Edit: /x") and not grant.covers("Edit: /x", "Edit: /y")


def _pre(command, sid="s1", cwd="/tmp", tool="Bash", data=None):
    out = guard.check({"session_id": sid, "hook_event_name": "PreToolUse", "tool_name": tool, "cwd": cwd,
                       "tool_input": data if data is not None else {"command": command}})
    return json.loads(out)["hookSpecificOutput"] if out else None


def _granted(conn, calls, now=100.0):
    ch = ButtonChannel()
    token = perm(conn, now)
    notify(now + 6)
    remote.flush(conn, ch, now + 7, CHAT)
    r = press(conn, ch, f"ra:{token}:g", f"{CHAT}:901", now + 20)
    return token, ch, r


def test_grant_button_allows_and_auto_allows_same_kind(env):
    conn, calls = env
    token, ch, r = _granted(conn, calls, now=time.time())
    assert r.status == "command" and "자동 허용" in ch.answers[0] and "Bash: uv run pytest" in ch.answers[0]
    assert calls["keys"] == [("send", "--force", "--surface", "SURF", "1")]  # 이 확인은 허용 (키 1)
    assert state(conn, token) == "done"
    row = conn.execute("SELECT session_id, category, granted_by, token, expires_at - created_at FROM remote_grant").fetchone()
    assert row == ("s1", "Bash: uv run pytest", f"telegram:{OWNER}", token, 1800.0)
    out = _pre("uv run pytest -q tests/test_x.py | tail -3")
    assert out["permissionDecision"] == "allow" and "Bash: uv run pytest" in out["permissionDecisionReason"]
    assert _pre("make build") is None                                         # 다른 종류
    assert _pre("uv run pytest -q; rm -rf /tmp/x") is None                   # 위험 분류
    assert _pre("uv run pytest -q", sid="s2") is None                        # 다른 세션
    log = (store.db_path().parent / grant.LOG).read_text()
    assert "grant#1" in log and f"by telegram:{OWNER}" in log and "uv run pytest -q tests/test_x.py" in log
    assert log.count("\n") == 1


def test_grant_expires_and_can_be_cleared(env, capsys, monkeypatch):
    conn, calls = env
    now = time.time()
    _granted(conn, calls, now=now)
    assert _pre("uv run pytest -q")["permissionDecision"] == "allow"
    assert "자동 허용 중" in remote.pending(conn, now + 30)
    monkeypatch.setattr("sys.argv", ["stoner", "grant", "--clear"])
    cli.main()
    assert "1" in capsys.readouterr().out
    assert _pre("uv run pytest -q") is None
    assert "자동 허용 중" not in remote.pending(conn, now + 30)
    with conn:
        conn.execute("UPDATE remote_grant SET revoked_at = NULL, expires_at = ?", (now - 1,))
    assert _pre("uv run pytest -q") is None


def test_channel_grant_command_lists_and_clears(env):
    conn, calls = env
    now = time.time()
    _granted(conn, calls, now=now)
    m = lambda text: ingress.Inbound("telegram", f"m{text}", CHAT, OWNER, "me", text, None, False, True)  # noqa: E731
    done = ingress.ingest(conn, [m("/grant")], "1", "telegram", now + 30)
    assert "Bash: uv run pytest" in done[0][1].reply
    done = ingress.ingest(conn, [m("/grant clear")], "2", "telegram", now + 31)
    assert "1" in done[0][1].reply and _pre("uv run pytest -q") is None


def test_no_grant_button_for_dispatcher_or_guarded_or_off(env):
    conn, calls = env
    with conn:
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', 's1', 1)")
    ch = ButtonChannel()
    token = perm(conn, 100.0)
    notify(106.0)
    remote.flush(conn, ch, 107.0, CHAT)
    assert len(ch.buttons[0]) == 1                                           # 허용·거부만
    press(conn, ch, f"ra:{token}:g", f"{CHAT}:901", 110.0)                  # 만든 버튼 데이터도 거절
    assert ch.answers == ["이미 처리됐거나 만료됨"] and calls["keys"] == []
    assert conn.execute("SELECT count(*) FROM remote_grant").fetchone() == (0,)
    with conn:
        conn.execute("DELETE FROM session_role")
        conn.execute("INSERT INTO session_guard VALUES ('s1', 'UBOB', 1.0)")
    row = remote._rows(conn, "token = ?", (token,))[0]
    assert not remote._grantable(conn, row)
    with conn:
        conn.execute("DELETE FROM session_guard")
        store.set_setting(conn, grant.ENABLED, "off")
    assert not remote._grantable(conn, row)


def test_guarded_or_dispatcher_session_ignores_live_grant(env):
    conn, calls = env
    _granted(conn, calls, now=time.time())
    with conn:
        conn.execute("INSERT INTO session_guard VALUES ('s1', 'UBOB', 1.0)")
    assert _pre("uv run pytest -q") is None
    with conn:
        conn.execute("DELETE FROM session_guard")
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', 's1', 1)")
    assert _pre("uv run pytest -q") is None


def test_grant_button_from_other_chat_or_after_screen_changed_makes_no_grant(env):
    conn, calls = env
    ch = ButtonChannel()
    token = perm(conn, 100.0)
    notify(106.0)
    remote.flush(conn, ch, 107.0, CHAT)
    press(conn, ch, f"ra:{token}:g", "999:1", 110.0, chat="999")             # 다른 대화
    calls["screen"] = dialog("make build")                                    # 화면의 창이 다름
    press(conn, ch, f"ra:{token}:g", f"{CHAT}:901", 111.0)
    assert calls["keys"] == [] and conn.execute("SELECT count(*) FROM remote_grant").fetchone() == (0,)


def test_risky_prompt_has_no_grant_button(env):
    conn, calls = env
    ch = ButtonChannel()
    token = perm(conn, 100.0, data={"command": "rm -rf build"})
    notify(106.0)
    remote.flush(conn, ch, 107.0, CHAT)
    assert ch.buttons == [] and conn.execute("SELECT grant_kind FROM remote_ask WHERE token = ?",
                                             (token,)).fetchone() == (None,)


def test_away_mode_grant_answers_allow(env):
    conn, calls = env
    from tests.test_remote import away_hook
    with conn:
        store.set_setting(conn, remote.AWAY, "on")
    d, ch, _ = away_hook(conn, time.time(), answer="g")
    assert d == {"behavior": "allow"}
    assert conn.execute("SELECT category FROM remote_grant").fetchone() == ("Bash: uv run pytest",)


def test_grants_are_not_readable_with_stoner_query():
    assert "remote_grant" not in query.TABLES and "remote_ask" not in query.TABLES


def test_grant_minutes_setting_is_capped(env):
    conn, _ = env
    with conn:
        store.set_setting(conn, grant.MINUTES, "999")
    assert grant.seconds(conn) == 1800 and grant.label(conn) == "이 세션 30분 같은 종류 허용"
    with conn:
        store.set_setting(conn, grant.MINUTES, "10")
    assert grant.seconds(conn) == 600 and "10분" in grant.label(conn)
