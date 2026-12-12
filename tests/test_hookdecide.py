"""PreToolUse long-poll (hookdecide.py): 확인 창 예측, listen 메모리 답의 서명, hook 의 허용·거부·시간 초과, 설치·실행 표지."""
import json

import pytest

from stoner import hookdecide, hooks_install, ingress, remote, store

SID = "worker-1"
NO_RULES = {"allow": [], "deny": [], "ask": []}


def bash(command, mode="default", cwd="/repo"):
    return {"session_id": SID, "hook_event_name": "PreToolUse", "cwd": cwd, "tool_name": "Bash",
            "tool_input": {"command": command}, "permission_mode": mode}


# ---------- 확인 창 예측 ----------

@pytest.mark.parametrize("command, prompt", [
    ("make build", True),
    ("git status", False),
    ("ls -la && git diff", False),
    ("grep x a.txt | head -3", False),
    ("ls && make build", True),
    ("echo $(whoami)", True),          # 치환은 Claude 가 물음
    ("cat a > b", True),               # 리다이렉트
    ("FOO=1 ls", True),                # 환경 변수 접두사
    ("", False),
])
def test_bash_prediction_without_rules(command, prompt):
    assert hookdecide.would_prompt(bash(command), NO_RULES) is prompt


def test_rules_and_modes():
    rules = {"allow": ["Bash(make build:*)", "Bash(npm test)", "mcp__stoner", "WebFetch(domain:example.com)"],
             "deny": ["Bash(rm:*)"], "ask": ["Bash(git push:*)"]}
    assert not hookdecide.would_prompt(bash("make build -j4"), rules)
    assert not hookdecide.would_prompt(bash("npm test"), rules)
    assert hookdecide.would_prompt(bash("npm test --watch"), rules)
    assert not hookdecide.would_prompt(bash("rm -rf x"), rules)          # deny: Claude 가 막음
    assert not hookdecide.would_prompt(bash("git push origin x"), rules)  # ask: hook allow 로 못 넘김
    assert not hookdecide.would_prompt(bash("ls && git push origin x"), rules)
    for mode in ("bypassPermissions", "plan", "auto"):
        assert not hookdecide.would_prompt(bash("make deploy", mode), rules)
    mcp = {"session_id": SID, "hook_event_name": "PreToolUse", "tool_name": "mcp__stoner__send", "tool_input": {},
           "permission_mode": "default"}
    assert not hookdecide.would_prompt(mcp, rules)
    assert hookdecide.would_prompt({**mcp, "tool_name": "mcp__other__x"}, rules)
    fetch = {**mcp, "tool_name": "WebFetch", "tool_input": {"url": "https://example.com/a"}}
    assert not hookdecide.would_prompt(fetch, rules)
    assert hookdecide.would_prompt({**fetch, "tool_input": {"url": "https://evil.test/"}}, rules)
    read = {**mcp, "tool_name": "Read", "tool_input": {"file_path": "/etc/hosts"}}
    assert not hookdecide.would_prompt(read, rules)  # 모르는 도구는 기다리지 않음


def test_edits_follow_accept_edits(tmp_path):
    edit = {"session_id": SID, "hook_event_name": "PreToolUse", "cwd": str(tmp_path), "tool_name": "Edit",
            "tool_input": {"file_path": str(tmp_path / "a.py")}, "permission_mode": "default"}
    assert hookdecide.would_prompt(edit, NO_RULES)
    assert not hookdecide.would_prompt({**edit, "permission_mode": "acceptEdits"}, NO_RULES)
    outside = {**edit, "permission_mode": "acceptEdits", "tool_input": {"file_path": "/etc/hosts"}}
    assert hookdecide.would_prompt(outside, NO_RULES)
    assert not hookdecide.would_prompt(edit, {**NO_RULES, "allow": ["Edit"]})


def test_rules_read_from_project_settings(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.local.json").write_text(json.dumps({"permissions": {"allow": ["Bash(make:*)"]}}))
    sub = tmp_path / "pkg"
    sub.mkdir()
    assert not hookdecide.would_prompt(bash("make build", cwd=str(sub)))
    assert hookdecide.would_prompt(bash("cargo build", cwd=str(sub)))


# ---------- listen 메모리 · 서명 ----------

@pytest.fixture
def listen(monkeypatch):
    """소켓 대신 같은 프로세스에서 listen 쪽 answer 를 부름 (키·서명 검증은 그대로)."""
    hookdecide._answers.clear()
    key = hookdecide._write_key()
    state = {"tamper": False, "down": False}

    def call(msg):
        if state["down"]:
            raise OSError("no listen")
        out = hookdecide.answer(json.loads(json.dumps(msg)), key, 1000.0)
        if state["tamper"] and out.get("mac"):
            out["mac"] = "0" * 64
        return out
    monkeypatch.setattr(hookdecide, "_call", call)
    monkeypatch.setattr(hookdecide, "available", lambda: not state["down"])
    yield state
    hookdecide._answers.clear()


def test_put_get_signed_first_answer_wins(listen):
    token = "0123456789abcdef"
    assert hookdecide.get(token) is None
    assert hookdecide.put(token, "y")
    assert not hookdecide.put(token, "n")  # 처음 받은 답만
    assert hookdecide.get(token) == "y"
    listen["tamper"] = True
    assert hookdecide.get(token) is None   # 지금 listen 의 키로 서명되지 않은 답은 믿지 않음
    assert not hookdecide.put("not-a-token", "y") and not hookdecide.put(token, "maybe")


def test_put_needs_key_mac(listen):
    out = hookdecide.answer({"op": "put", "token": "0123456789abcdef", "answer": "y", "nonce": "n", "mac": "0" * 64},
                            b"k" * 32, 1000.0)
    assert out == {"ok": False} and hookdecide.get("0123456789abcdef") is None


# ---------- hook ----------

@pytest.fixture
def worker(listen, monkeypatch, tmp_path):
    conn = store.connect()
    with conn:
        store.insert_session(conn, SID, "claude", None, [], str(tmp_path), None, 900.0)
        conn.execute("INSERT INTO spawned_work (session_id, spawned_at) VALUES (?, 900)", (SID,))
        store.set_setting(conn, remote.ENABLED, "on")
    monkeypatch.setattr(hookdecide, "rules", lambda cwd: NO_RULES)
    yield conn
    conn.close()


def _clock(start=1000.0):
    now = {"t": start}
    return now, (lambda: now["t"])


def _answer_on_sleep(conn, choice, now):
    def sleep(_):
        row = remote._rows(conn, "session_id = ? AND mode = 'hook'", (SID,))[0]
        with conn:
            conn.execute("UPDATE remote_ask SET state = 'sent' WHERE token = ?", (row["token"],))
        row["state"] = "sent"
        with conn:
            remote._answer(conn, row, choice, now["t"], source="web")
        now["t"] += 1
    return sleep


@pytest.mark.parametrize("choice, behavior", [("y", "allow"), ("n", "deny")])
def test_hook_returns_remote_answer(worker, choice, behavior, tmp_path):
    now, clock = _clock()
    out = hookdecide.handle("claude", bash("make build", cwd=str(tmp_path)), now["t"],
                            sleep=_answer_on_sleep(worker, choice, now), clock=clock)
    spec = json.loads(out)["hookSpecificOutput"]
    assert spec["hookEventName"] == "PreToolUse" and spec["permissionDecision"] == behavior
    assert worker.execute("SELECT state, answer, mode FROM remote_ask").fetchone() == ("done", choice, "hook")


def test_hook_times_out_to_normal_prompt(worker, tmp_path):
    now, clock = _clock()

    def sleep(_):
        now["t"] += 30
    assert hookdecide.handle("claude", bash("make build", cwd=str(tmp_path)), now["t"], sleep=sleep, clock=clock) is None
    assert worker.execute("SELECT state FROM remote_ask").fetchone() == ("timeout",)


def test_hook_skips_when_not_a_worker_or_listen_down(worker, listen, tmp_path):
    now, clock = _clock()
    boom = lambda _: pytest.fail("must not wait")  # noqa: E731
    assert hookdecide.handle("claude", bash("git status", cwd=str(tmp_path)), now["t"], sleep=boom, clock=clock) is None
    assert hookdecide.handle("codex", bash("make build", cwd=str(tmp_path)), now["t"], sleep=boom, clock=clock) is None
    with worker:
        store.set_setting(worker, hookdecide.SETTING, "0")
    assert hookdecide.handle("claude", bash("make build", cwd=str(tmp_path)), now["t"], sleep=boom, clock=clock) is None
    with worker:
        store.set_setting(worker, hookdecide.SETTING, "90")
        worker.execute("UPDATE spawned_work SET closed_at = 950")
    assert hookdecide.handle("claude", bash("make build", cwd=str(tmp_path)), now["t"], sleep=boom, clock=clock) is None
    with worker:
        worker.execute("UPDATE spawned_work SET closed_at = NULL")
    listen["down"] = True
    assert hookdecide.handle("claude", bash("make build", cwd=str(tmp_path)), now["t"], sleep=boom, clock=clock) is None
    assert worker.execute("SELECT COUNT(*) FROM remote_ask").fetchone() == (0,)


def test_answer_fails_visibly_when_listen_lost(worker, listen, tmp_path):
    now, clock = _clock()
    with worker:
        token = remote.record_permission(worker, SID, bash("make build", cwd=str(tmp_path)), now["t"], mode="hook")
        worker.execute("UPDATE remote_ask SET state = 'sent' WHERE token = ?", (token,))
    listen["down"] = True
    row = remote._rows(worker, "token = ?", (token,))[0]
    text, _ = remote._answer(worker, row, "y", now["t"], source="web")
    assert "listen" in text
    assert worker.execute("SELECT state FROM remote_ask WHERE token = ?", (token,)).fetchone() == ("sent",)


class Buttons:
    name = "telegram"

    def __init__(self):
        self.posts = []

    def send_buttons(self, thread_ref, text, buttons):
        self.posts.append((text, buttons))
        return f"{thread_ref}:{len(self.posts)}"

    def reply(self, thread_ref, text, reply_to_ext, footer=None, files=()):
        self.posts.append((text, None))
        return f"{thread_ref}:{len(self.posts)}"


def test_channel_buttons_go_straight_and_answer_reaches_listen(worker, tmp_path, monkeypatch):
    """탭(터미널)을 몰라도, 살아 있는 dispatcher 가 있어도 채널 버튼으로 바로. 버튼 답은 키 입력 없이 listen 메모리로."""
    monkeypatch.setattr(remote, "live_dispatcher", lambda conn, live=None: "disp")
    monkeypatch.setattr(remote, "press", lambda *a: pytest.fail("no keys for hook rows"))
    with worker:
        store.set_setting(worker, "telegram_allowed_users", "42")
        store.set_setting(worker, "telegram_chat", "42")
        token = remote.record_permission(worker, SID, bash("make build", cwd=str(tmp_path)), 1000.0, mode="hook")
    ch = Buttons()
    ingress.remote_flush(worker, ch, 1001.0, log=lambda *_: None)
    (text, buttons), = ch.posts
    assert buttons and ("초" in text or "seconds" in text)
    row = remote._rows(worker, "token = ?", (token,))[0]
    assert row["state"] == "sent" and row["forward_msg"] is None
    toast, _ = remote.answer_button(worker, row["thread_ref"], row["external_id"], f"ra:{token}:y", 1002.0)
    assert hookdecide.get(token) == "y"
    assert worker.execute("SELECT state FROM remote_ask WHERE token = ?", (token,)).fetchone() == ("done",)


def test_hook_rows_skip_away_policy(worker, tmp_path):
    with worker:
        token = remote.record_permission(worker, SID, bash("make build", cwd=str(tmp_path)), 1000.0, mode="hook")
    assert worker.execute("SELECT state, danger FROM remote_ask WHERE token = ?", (token,)).fetchone() == ("queued", None)


# ---------- 설치 · 실행 표지 ----------

def test_install_adds_gated_pre_tool_use_entry():
    config: dict = {}
    changed = hooks_install.merge(config, "claude", ["PreToolUse"], True)
    assert "PreToolUse(hook-decide)" in changed
    entries = [e for e in config["hooks"]["PreToolUse"] if e.get("matcher") == hooks_install.DECIDE_MATCHER]
    assert len(entries) == 1
    hook = entries[0]["hooks"][0]
    assert hook["timeout"] == hookdecide.HOOK_TIMEOUT and "async" not in hook
    assert hook["command"].startswith('[ "$STONER_HOOK_DECIDE" = 1 ] || exit 0; ')
    assert hook["command"].endswith("hook-decide claude")
    assert hooks_install.DECIDE_ENV == hookdecide.ENV and hooks_install.DECIDE_TIMEOUT == hookdecide.HOOK_TIMEOUT
    assert "PreToolUse(hook-decide)" not in hooks_install.merge(config, "claude", ["PreToolUse"], True)
    assert "PreToolUse(hook-decide)" in hooks_install.present(config, "claude")
    assert not hooks_install.merge(config, "codex", ["PreToolUse"], False) or \
        "PreToolUse(hook-decide)" not in hooks_install.merge(config, "codex", ["PreToolUse"], False)
    hooks_install.remove(config, "claude")
    assert not any(hooks_install._is(h, "hook-decide", "claude")
                   for e in config.get("hooks", {}).get("PreToolUse", []) for h in e["hooks"])


def test_worker_launch_carries_marker():
    worker = ingress.LaunchProfile("claude").argv("sid", "go", "n", worker=True)
    assert worker[:2] == ["env", f"{hookdecide.ENV}=1"] and worker[-1] == "go"
    assert f"{hookdecide.ENV}=1" not in ingress.LaunchProfile("claude").argv("sid", "go", "n")
    assert f"{hookdecide.ENV}=1" not in ingress.LaunchProfile("codex").argv("sid", "go", "n", worker=True)
    cmd = ingress.spawn_command(ingress.WORK_TEMPLATES["tmux"], "sid", "/repo", "go", "n")
    assert f"{hookdecide.ENV}=1" in cmd
    disp = ingress.spawn_command(ingress.DISPATCHER_TEMPLATES["tmux"], "sid", "/repo", "go")
    assert f"{hookdecide.ENV}=1" not in disp
