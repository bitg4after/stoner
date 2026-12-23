"""띄웠지만 시작 창에 멈춘 작업 세션 (unstarted.py)."""
import pytest

from stoner import adapters, hook, ingress, mailbox, remote, store, tabs, unstarted, watchdog

SID = "11111111-2222-3333-4444-555555555555"
# 실제 Claude Code 2.1.357 화면 (2026-12-24, 새 MCP 서버가 있는 폴더에서 띄움)
MCP_SCREEN = """────────────────────────────────────────
 New MCP server found in this project: demo

 MCP servers may execute code or access system resources. All tool calls require approval.

   Use this MCP server
   Use this and all future MCP servers in this project
 ❯ Continue without using this MCP server

 enter to confirm · esc to reject
"""


@pytest.fixture
def env(monkeypatch):
    env = {"ps": f"  501 /bin/zsh -c claude\n  777 claude --effort high --session-id {SID} --name x hello\n", "screen": MCP_SCREEN,
           "reads": 0}
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    monkeypatch.setattr(unstarted, "run", lambda args, timeout=0, **_: env["ps"])
    monkeypatch.setattr(adapters, "terminal_of", lambda pid, sid, *a, **k: adapters.Term("cmux", "SURF") if pid == 777 else None)

    def screen(term, lines=40):
        env["reads"] += 1
        return env["screen"]
    monkeypatch.setattr(remote, "_screen", screen)
    env["conn"] = conn = store.connect()
    hook.handle("claude", {"session_id": "boss", "hook_event_name": "SessionStart", "cwd": "/tmp"}, 50.0)
    with conn:
        env["mid"] = mailbox.send(conn, kind="handoff", sender="boss", to_type="session", to_value=SID, body="일", now=100.0,
                                  new_session=True)
        tabs.record_work(conn, SID, 100.0, "차익 점검", engine="claude", cwd="/tmp", handoff_id=env["mid"])
    return env


def texts(env, now):
    return [a.text for a in unstarted.check(env["conn"], now)]


def test_session_stuck_at_a_startup_dialog_is_reported_once_with_its_screen(env):
    assert texts(env, 279.0) == [] and env["reads"] == 0  # 3분 전에는 보지 않음
    (text,) = texts(env, 281.0)
    assert "3분째 시작하지 않음: 차익 점검" in text and f"#{env['mid']}" in text
    assert "> New MCP server found in this project: demo" in text and "> enter to confirm · esc to reject" in text
    assert "─" not in text
    told = env["conn"].execute("SELECT body FROM message WHERE to_value = 'boss' AND sender = 'stoner'").fetchall()
    assert told == [(text,)]
    assert texts(env, 300.0) == [] and env["reads"] == 1  # 한 번만, 다시 읽지도 않음


def test_session_that_never_got_a_process_says_so(env):
    env["ps"] = "  501 /bin/zsh\n"
    (text,) = texts(env, 300.0)
    assert "프로세스 없음" in text and "그 탭에서" not in text


@pytest.mark.parametrize("change", ["prompted", "done", "closed", "off", "busy", "old", "codex_launching"])
def test_not_reported(env, change):
    conn, now = env["conn"], 300.0
    with conn:
        if change == "prompted":
            hook.handle("claude", {"session_id": SID, "hook_event_name": "UserPromptSubmit", "cwd": "/tmp", "prompt": "x"}, 105.0)
        elif change == "done":
            conn.execute("UPDATE message SET state = 'declined' WHERE id = ?", (env["mid"],))
        elif change == "closed":
            conn.execute("UPDATE spawned_work SET closed_at = 200")
        elif change == "off":
            store.set_setting(conn, unstarted.SETTING, "0")
        elif change == "codex_launching":
            conn.execute("UPDATE spawned_work SET engine = 'codex', launch_expires_at = 3700")
        elif change == "busy":
            env["screen"] = "✻ Baking… (3m)\n esc to interrupt"
        elif change == "old":
            now = 100.0 + watchdog.WINDOW + 1
    assert texts(env, now) == []


def test_registered_session_without_a_first_prompt_is_reported_too(env):
    hook.handle("claude", {"session_id": SID, "hook_event_name": "SessionStart", "cwd": "/tmp"}, 105.0)
    assert len(texts(env, 300.0)) == 1


def test_screen_secrets_are_masked(env):
    env["screen"] = "Trust this? TELEGRAM_TOKEN=123456:" + "a" * 35 + "\n"
    (text,) = texts(env, 300.0)
    assert "a" * 35 not in text


def test_watch_round_posts_it_and_stale_lists_it(env, monkeypatch):
    posted = []
    monkeypatch.setattr(ingress, "notice", lambda conn, ch, mid, text, *a: posted.append((mid, text)))
    monkeypatch.setattr(watchdog, "check", lambda *a, **k: [])
    ingress.watch(env["conn"], None, 300.0, live=None, log=lambda *_: None)
    assert [mid for mid, _ in posted] == [env["mid"]]
    monkeypatch.setattr(tabs, "done_tabs", lambda *a, **k: [])
    lines = tabs.stale_lines(env["conn"], 310.0)
    assert "시작 못 함 (1개)" in lines and "New MCP server found in this project: demo" in lines[-1]
