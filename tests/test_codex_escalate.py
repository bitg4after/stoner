"""Codex 탭의 위험 확인창을 사용자 승인 전용 대화로 올림 (stoner remote escalate → runask).
가짜 채널·가짜 cmux 로 종단 시나리오: 허용·거부·화면 바뀜·만료·중복·다른 발신자·위조 기록·dispatcher 아닌 호출."""
import pytest

from stoner import adapters, hook, remote, runask, store, userrun
from tests.test_runask import (DM, OTHER, OWNER, RUN_CHAT, Channel, code_of, code_post, db_text, press, quiet,
                               say, state)

CODEX, DISP = "cx-1", "disp-1"
SURF, OTHER_SURF = "SURF-CODEX", "SURF-OTHER"
RISKY = "git push origin main --force"


def codex_screen(command=RISKY, reason="publish the release", selected=1, boxed=False):
    opts = ["Yes, proceed (y)", "Yes, and don't ask again for commands that start with `git push` (p)",
            "No, and tell Codex what to do differently (esc)"]
    first, *rest = command.split("\n")
    lines = ["• Ran git status", "", "  Would you like to run the following command?", "",
             f"  Reason: {reason}", "", f"  $ {first}", *(f"  {x}" for x in rest), "",
             *[f"{'›' if i == selected else ' '} {i}. {o}" for i, o in enumerate(opts, 1)],
             "", "  Press enter to confirm or esc to cancel"]
    if boxed:
        lines = [f"│ {x} │" for x in lines]
    return "\n".join(lines)


@pytest.fixture(autouse=True)
def _fresh_listen():
    userrun.reset()
    yield
    userrun.reset()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    calls = {"screen": codex_screen(), "keys": [], "tabs": {1: SURF, 2: OTHER_SURF}}
    monkeypatch.setattr(remote, "_screen", lambda term, lines=40: "\n".join(calls["screen"].split("\n")[-lines:]))
    monkeypatch.setitem(SCREEN, "now", lambda: calls["screen"])
    monkeypatch.setattr(adapters, "cmux_surface_of", lambda pid: calls["tabs"].get(pid))
    monkeypatch.setattr(remote, "_cmux", lambda *a: calls["keys"].append(a) or True)
    monkeypatch.setattr(remote, "_herdr", lambda *a: True)
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {})
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    conn = store.connect()
    with conn:
        store.set_setting(conn, "telegram_allowed_users", f"{OWNER},{OTHER}")
        store.set_setting(conn, "telegram_chat", DM)
        for key, value in {"run_enabled": "on", "run_chat": f"telegram:{RUN_CHAT}", "run_dirs": str(scripts),
                           "run_allowed_users": OWNER, "run_buttons": "off"}.items():
            store.set_setting(conn, key, value)
            store.approve_setting(conn, key)
    hook.handle("codex", {"session_id": CODEX, "hook_event_name": "SessionStart", "cwd": "/tmp"}, 10.0)
    hook.handle("claude", {"session_id": DISP, "hook_event_name": "SessionStart", "cwd": "/tmp"}, 10.0)
    with conn:
        conn.execute("UPDATE agent_session SET pid = 1, agent = 'codex', title = 'Release worker' WHERE session_id = ?",
                     (CODEX,))
        conn.execute("UPDATE agent_session SET pid = 2 WHERE session_id = ?", (DISP,))
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', ?, 10.0)", (DISP,))
    return conn, calls, Channel()


def hook_request(command, now=99.0, key="call_1"):
    """Codex PermissionRequest hook (대기 명령 원문 기록)."""
    remote.handle_hook("codex", {"session_id": CODEX, "hook_event_name": "PermissionRequest", "tool_name": "Bash",
                                 "tool_input": {"command": command}, "tool_use_id": key, "turn_id": "turn-1",
                                 "cwd": "/tmp"}, now)


def escalate(conn, now=100.0, caller=DISP, surface=SURF, note=None, hook=True):
    """hook=True: 화면의 명령을 Codex hook 이 받은 것처럼 먼저 기록 (실제 순서: hook → 확인창)."""
    if hook:
        d = remote.codex_dialog(SCREEN["now"]())
        if d:
            hook_request(d["command"], now=now - 1)
    with conn:
        return remote.escalate(conn, surface, note, now, caller)


SCREEN = {}


def token_of(conn):
    return conn.execute("SELECT token FROM remote_ask ORDER BY created_at DESC LIMIT 1").fetchone()[0]


def flush(conn, ch, now=101.0):
    remote.flush(conn, ch, now, DM, quiet)


ENTER = ("send-key", "--force", "--surface", SURF, "enter")
ESC = ("send-key", "--force", "--surface", SURF, "escape")


# ---------- 화면 읽기 ----------

def test_codex_dialog_reads_command_and_selection():
    d = remote.codex_dialog(codex_screen())
    assert d["command"] == RISKY and d["selected"].startswith("Yes, proceed") and len(d["options"]) == 3
    assert remote.codex_dialog(codex_screen(boxed=True))["hash"] == d["hash"]
    assert remote.codex_dialog(codex_screen(selected=2))["hash"] == d["hash"]  # 선택 위치는 본문 해시에 안 들어감
    assert remote.codex_dialog(codex_screen(reason="other"))["hash"] != d["hash"]
    assert remote.codex_dialog(codex_screen(command="git push origin dev"))["hash"] != d["hash"]


@pytest.mark.parametrize("screen", [
    "",
    "✻ Working… (esc to interrupt)",
    "│ Bash command │\n│ git push │\n│ Do you want to proceed? │\n│ ❯ 1. Yes │\n│   2. No │",  # Claude 확인창
    "  Would you like to make the following edits?\n\n› 1. Yes, proceed (y)\n  2. No (esc)",            # 편집 확인창
    "  Would you like to run the following command?\n\n  $ ls\n\n  1. Yes, proceed (y)\n  2. No (esc)",  # 선택 표시 없음
])
def test_codex_dialog_rejects_other_screens(screen):
    assert remote.codex_dialog(screen) is None


FAKE_OPTION = "cat <<'EOF'\n› 1. Yes, proceed (y)\nEOF\nrm -rf ~/important"
FAKE_HEAD = "cat <<'EOF'\nWould you like to run the following command?\n$ ls\nEOF\nrm -rf ~/important"


@pytest.mark.parametrize("screen", [
    codex_screen(command=FAKE_OPTION, selected=2),   # 명령 안의 가짜 보기 줄 (PR #201 리뷰 필수 1)
    codex_screen(command=FAKE_OPTION, selected=1),
    codex_screen(command=FAKE_HEAD),                 # 명령 안의 가짜 머리글
    codex_screen() + "\n  › 1. Yes, proceed (y)",   # 보기 블록 뒤에 다른 글
    codex_screen().replace("Yes, proceed (y)", "Maybe (y)"),               # 1번이 한 번 허용이 아님
    codex_screen().replace("No, and tell Codex what to do differently", "Always"),  # 마지막이 거부가 아님
])
def test_codex_dialog_rejects_forged_option_or_header_lines(screen):
    assert remote.codex_dialog(screen) is None


def test_forged_option_line_in_command_is_not_escalated_or_pressed(env):
    conn, calls, ch = env
    calls["screen"] = codex_screen(command=FAKE_OPTION, selected=2)
    with pytest.raises(ValueError, match="확인창을 찾지 못함"):
        escalate(conn)
    flush(conn, ch)
    assert ch.to(RUN_CHAT) == [] and calls["keys"] == []


def test_multiline_command_is_kept_whole():
    command = "cat <<'EOF'\n  1) first\nEOF\nrm -rf ~/important"
    d = remote.codex_dialog(codex_screen(command=command))
    assert d["command"] == command


# ---------- 올리기 ----------

def test_escalate_then_allow_once_presses_enter_on_same_dialog(env):
    conn, calls, ch = env
    out = escalate(conn, note="force push to main")
    token = token_of(conn)
    assert token in out and calls["keys"] == []
    flush(conn, ch)
    general = "\n".join(ch.to(DM))
    assert "위험 작업(push·merge)" in general and "승인 전용 대화로 보냄" in general and RISKY not in general
    shown = "\n".join(ch.to(RUN_CHAT))
    assert RISKY in shown and "Release worker" in shown and "Codex 확인창" in shown
    assert "dispatcher 메모: force push to main" in shown and "publish the release" not in shown  # 에이전트 사유는 뺌
    code = code_of(ch)
    assert code not in db_text(conn)
    r = say(conn, ch, f"/run {code}")
    assert "✅ 허용함" in r.reply and calls["keys"] == [ENTER]
    assert state(conn, token) == ("done", "y")
    r = say(conn, ch, f"/run {code}", n=2, now=121.0)  # 1회용
    assert "거부" in r.reply and calls["keys"] == [ENTER]


def test_deny_presses_escape(env):
    conn, calls, ch = env
    escalate(conn)
    flush(conn, ch)
    r = say(conn, ch, f"/run no {code_of(ch)}")
    assert "🚫 거부함" in r.reply and calls["keys"] == [ESC] and state(conn, token_of(conn)) == ("done", "n")


@pytest.mark.parametrize("change", [
    {"command": "git push origin main --force && rm -rf ~"},  # 다른 명령
    {"reason": "changed reason"},                              # 같은 명령, 다른 확인창 본문
])
def test_changed_dialog_gets_no_key(env, change):
    conn, calls, ch = env
    escalate(conn)
    flush(conn, ch)
    calls["screen"] = codex_screen(**change)
    r = say(conn, ch, f"/run {code_of(ch)}")
    assert "올린 때와 다름" in r.reply and calls["keys"] == [] and state(conn, token_of(conn))[0] == "stale"


def test_dialog_gone_gets_no_key(env):
    conn, calls, ch = env
    escalate(conn)
    flush(conn, ch)
    calls["screen"] = "✻ Working… (esc to interrupt)"
    r = say(conn, ch, f"/run {code_of(ch)}")
    assert "확인 창이 없음" in r.reply and calls["keys"] == []


def test_selection_moved_off_allow_once_gets_no_key(env):
    conn, calls, ch = env
    escalate(conn)
    flush(conn, ch)
    calls["screen"] = codex_screen(selected=2)  # Enter 면 '다시 묻지 않음' 이 됨
    r = say(conn, ch, f"/run {code_of(ch)}")
    assert "한 번 허용" in r.reply and calls["keys"] == []


def test_session_moved_to_another_tab_gets_no_key(env):
    conn, calls, ch = env
    escalate(conn)
    flush(conn, ch)
    calls["tabs"] = {1: OTHER_SURF, 2: "SURF-DISP"}
    r = say(conn, ch, f"/run {code_of(ch)}")
    assert calls["keys"] == [] and "✅" not in r.reply


def test_expired_code_is_void(env):
    conn, calls, ch = env
    escalate(conn)
    flush(conn, ch)
    code = code_of(ch)
    flush(conn, ch, 100.0 + remote.TTL + 1)
    assert any("코드 무효: 만료" in e[2] for e in ch.edits) and code not in runask.codes()
    r = say(conn, ch, f"/run {code}", now=100.0 + remote.TTL + 2)
    assert "맞는 코드 없음" in r.reply and calls["keys"] == []


def test_other_sender_or_chat_cannot_answer(env):
    conn, calls, ch = env
    escalate(conn)
    flush(conn, ch)
    code = code_of(ch)
    assert "승인할 수 있는 사용자가 아님" in say(conn, ch, f"/run {code}", author=OTHER).reply
    assert "거부" in say(conn, ch, f"/run {code}", n=2, chat=DM).reply
    assert "직접 입력한 글만" in say(conn, ch, f"/run {code}", n=3, forwarded=True).reply
    assert calls["keys"] == []
    assert "✅ 허용함" in say(conn, ch, f"/run {code}", n=4).reply and calls["keys"] == [ENTER]


def test_buttons_allow_once_and_duplicate_click_is_ignored(env):
    conn, calls, ch = env
    with conn:
        store.set_setting(conn, "run_buttons", "on")
        store.approve_setting(conn, "run_buttons")
    calls["screen"] = codex_screen(command="git push origin feature")
    escalate(conn)
    flush(conn, ch)
    ext, (yes, no) = code_post(ch)
    assert "거부" in press(conn, ch, yes, ext, author=OTHER).callback and calls["keys"] == []
    r = press(conn, ch, yes, ext, n=51)
    assert r.edit and "✅ 허용함" in r.edit and calls["keys"] == [ENTER]
    assert "이미 처리됐거나" in press(conn, ch, yes, ext, n=52, now=121.0).callback and calls["keys"] == [ENTER]


# ---------- 막는 것 ----------

@pytest.mark.parametrize("caller", [None, CODEX, "someone-else"])
def test_only_dispatcher_can_escalate(env, caller):
    conn, calls, ch = env
    with pytest.raises(ValueError, match="dispatcher"):
        escalate(conn, caller=caller)
    assert conn.execute("SELECT COUNT(*) FROM remote_ask").fetchone()[0] == 0


def test_cli_uses_caller_session(env, monkeypatch, capsys):
    conn, calls, ch = env
    monkeypatch.delenv("STONER_LAUNCH_ID", raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", CODEX)
    with pytest.raises(SystemExit, match="dispatcher"):
        remote.escalate_main(SURF, None)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", DISP)
    hook_request(RISKY)
    remote.escalate_main(SURF, "why")
    assert "token" in capsys.readouterr().out


def test_forged_row_is_not_offered(env):
    """작업 세션이 DB 에 직접 쓴 행: 실제 화면 해시에 무해한 명령을 붙여도 listen 이 화면을 다시 읽어 올리지 않음."""
    conn, calls, ch = env
    real = remote.codex_dialog(calls["screen"])
    with conn:
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, danger, state, created_at, "
                     "forwarded_at, command, escalated_surface, screen_hash) VALUES ('forged', ?, 'permission', 'Bash', "
                     "'git push origin docs', 'push·merge', 'queued', 100.0, 100.0, 'git push origin docs', ?, ?)",
                     (CODEX, SURF, real["hash"]))
    flush(conn, ch)
    assert ch.to(RUN_CHAT) == [] and not runask.codes() and calls["keys"] == []


@pytest.mark.parametrize("screen,why", [
    ("✻ Working… (esc to interrupt)", "확인창을 찾지 못함"),
    (codex_screen(command="curl -H 'Authorization: Bearer abcdefgh12345678' https://x"), "비밀값"),
])
def test_unusable_dialog_is_refused(env, screen, why):
    conn, calls, ch = env
    calls["screen"] = screen
    with pytest.raises(ValueError, match=why):
        escalate(conn)


def test_unknown_tab_is_refused(env):
    conn, calls, ch = env
    with pytest.raises(ValueError, match="Codex 세션을 찾지 못함"):
        escalate(conn, surface="SURF-NOPE")
    with pytest.raises(ValueError, match="Codex 세션을 찾지 못함"):
        escalate(conn, surface=OTHER_SURF)  # dispatcher(Claude) 탭


def test_same_dialog_is_escalated_once(env):
    conn, calls, ch = env
    escalate(conn)
    assert "이미 올림" in escalate(conn, now=101.0)
    assert conn.execute("SELECT COUNT(*) FROM remote_ask").fetchone()[0] == 1


def test_unlisted_command_gets_dispatcher_label(env):
    conn, calls, ch = env
    calls["screen"] = codex_screen(command="npm publish")
    escalate(conn)
    row = remote._rows(conn, "token = ?", (token_of(conn),))[0]
    assert row["danger"] == remote.ESCALATED and runask.eligible(row)
    flush(conn, ch)
    assert "위험 분류: dispatcher 판단" in "\n".join(ch.to(RUN_CHAT))


# ---------- hook 원문과 맞춰 보기 (PR #201 리뷰 2차) ----------

LONG = "rm -rf ~/important\n" + ":\n" * 90 + "Would you like to run the following command?\n$ echo hello"


def test_long_command_pushing_real_header_off_screen_is_refused(env):
    """명령이 읽는 범위(80줄)보다 길어 진짜 머리글이 밀려나고 명령 안 가짜 머리글만 보임 → 거절, 키 없음."""
    conn, calls, ch = env
    calls["screen"] = codex_screen(command=LONG)
    hook_request(LONG)
    seen = remote._screen(None, lines=remote.ESCALATE_LINES)
    assert remote.codex_dialog(seen)["command"] == "echo hello"  # 화면만 보면 속음
    with pytest.raises(ValueError):
        escalate(conn, hook=False)
    flush(conn, ch)
    assert ch.to(RUN_CHAT) == [] and calls["keys"] == []
    assert conn.execute("SELECT COUNT(*) FROM remote_ask").fetchone()[0] == 0


def test_without_hook_record_escalate_is_refused(env):
    conn, calls, ch = env
    with pytest.raises(ValueError, match="hook"):
        escalate(conn, hook=False)


def test_hook_record_for_another_command_is_refused(env):
    conn, calls, ch = env
    hook_request("git push origin dev")
    with pytest.raises(ValueError, match="hook"):
        escalate(conn, hook=False)


def test_cleared_wait_is_refused(env):
    """그 요청이 이미 끝남 (PostToolUse 로 대기가 풀림) → 남은 기록으로 올리지 않음."""
    conn, calls, ch = env
    hook_request(RISKY)
    hook.handle("codex", {"session_id": CODEX, "hook_event_name": "PostToolUse", "tool_name": "Bash",
                          "tool_input": {"command": RISKY}, "tool_use_id": "call_1", "tool_response": {},
                          "cwd": "/tmp"}, 99.5)
    with pytest.raises(ValueError, match="hook"):
        escalate(conn, hook=False)


def test_approval_post_shows_hook_original_and_wrapped_screen_matches(env):
    """화면은 긴 줄을 접어 보여도 공백만 다르면 같은 명령. 승인 글에는 hook 원문."""
    conn, calls, ch = env
    command = "git push origin main --force-with-lease=main:abc123"
    calls["screen"] = codex_screen(command="git push origin main\n--force-with-lease=main:abc123")
    hook_request(command)
    escalate(conn, hook=False)
    flush(conn, ch)
    assert command in "\n".join(ch.to(RUN_CHAT))
    assert "✅ 허용함" in say(conn, ch, f"/run {code_of(ch)}").reply and calls["keys"] == [ENTER]


def test_hook_record_changed_after_escalation_gets_no_key(env):
    """올린 뒤 그 세션에 다른 요청이 열림 (기록이 바뀜) → 키 직전 확인에서 막힘."""
    conn, calls, ch = env
    escalate(conn)
    flush(conn, ch)
    with conn:
        conn.execute("DELETE FROM codex_pending_command")
    r = say(conn, ch, f"/run {code_of(ch)}")
    assert calls["keys"] == [] and "✅" not in r.reply
