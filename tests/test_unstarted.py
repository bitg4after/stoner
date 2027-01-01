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
    unstarted._busy_until.clear()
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


def test_busy_session_is_looked_at_once_a_minute(env):
    env["screen"] = "✻ Baking… (3m)\n esc to interrupt"
    for now in (300.0, 303.0, 306.0, 359.0):
        assert texts(env, now) == []
    assert env["reads"] == 1
    texts(env, 361.0)
    assert env["reads"] == 2


def test_codex_session_is_not_said_to_have_no_process(env):
    """Codex 는 명령 인자에 세션 ID 가 없어 프로세스를 못 찾음 → 없다고 단정하면 같은 일을 둘이 하게 됨."""
    env["ps"] = "  777 codex\n"
    with env["conn"] as conn:
        conn.execute("UPDATE spawned_work SET engine = 'codex', launch_expires_at = 3700")
    (text,) = texts(env, 3701.0)
    assert "프로세스를 찾지 못함" in text and "프로세스 없음" not in text and "탭이 없으면 다른 세션에" in text


def test_unreadable_process_list_is_not_taken_as_no_process(env):
    env["ps"] = None
    assert texts(env, 300.0) == []
    assert "프로세스를 찾지 못함" in unstarted.listing(env["conn"], 301.0)[1]
    env["ps"] = "  501 /bin/zsh\n"
    assert "프로세스 없음" in texts(env, 303.0)[0]


def test_locked_database_does_not_drop_alerts_already_recorded(env, monkeypatch):
    import sqlite3
    conn, other = env["conn"], SID.replace("1111", "9999", 1)
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender="boss", to_type="session", to_value=other, body="일", now=101.0, new_session=True)
        tabs.record_work(conn, other, 101.0, "둘째", engine="claude", cwd="/tmp", handoff_id=mid)
    real = watchdog._tell_senders

    def tell(conn, mids, *a, **k):
        if mids == [mid]:
            raise sqlite3.OperationalError("database is locked")
        return real(conn, mids, *a, **k)
    monkeypatch.setattr(watchdog, "_tell_senders", tell)
    assert len(texts(env, 300.0)) == 1
    monkeypatch.setattr(watchdog, "_tell_senders", real)
    (text,) = texts(env, 303.0)
    assert "둘째" in text


def test_sender_is_told_how_to_hand_the_work_on_without_two_workers(env):
    from stoner import tasks
    with env["conn"] as conn:
        number = tasks.add(conn, "차익 점검", 100.0, handoff_id=env["mid"])
    (text,) = texts(env, 300.0)
    (body,), = env["conn"].execute("SELECT body FROM message WHERE to_value = 'boss' AND sender = 'stoner'").fetchall()
    assert body.startswith(text) and body.endswith(f"--supersedes {number}") and "--supersedes" not in text


def test_sender_is_told_about_the_other_work_of_the_session(env):
    """#1870: 둘을 맡긴 세션이 안 떴는데 하나만 알려서, 나머지가 한 시간 뒤 새 세션으로 재배정됨."""
    from stoner import tasks
    with env["conn"] as conn:
        first = tasks.add(conn, "차익 점검", 100.0, owner=SID, handoff_id=env["mid"])
        more = mailbox.send(conn, kind="handoff", sender="boss", to_type="session", to_value=SID, body="둘째 일", now=101.0, new_session=True)
        second = tasks.add(conn, "둘째 일", 101.0, owner=SID, handoff_id=more)
    texts(env, 300.0)
    (body,), = env["conn"].execute("SELECT body FROM message WHERE to_value = 'boss' AND sender = 'stoner'").fetchall()
    assert f"--supersedes {first}" in body and f"남은 다른 할 일: #{second}" in body


def test_each_line_says_what_to_do_and_close_explains(env):
    conn = env["conn"]
    line = unstarted.listing(conn, 300.0)[1]
    assert line.endswith("→ 그 탭에서 답하면 시작함")
    env["ps"] = "  501 /bin/zsh\n"
    assert unstarted.listing(conn, 300.0)[1].endswith(f"→ 맡긴 일 #{env['mid']} 를 다른 세션에 다시 넘기기")
    ok, name, text = tabs.close_ref(conn, SID[:8], 300.0)
    assert not ok and name == f"차익 점검 ({SID[:8]})" and "아직 시작하지 않은 세션" in text


def test_message_trail_says_the_session_has_not_begun(env):
    from stoner import trail
    texts(env, 300.0)
    out = trail.message(env["conn"], env["mid"], 400.0)
    assert f"차익 점검 ({SID[:8]}) — 띄웠지만 아직 시작 안 함 (5분째)" in out and "시작 못 함을 알림" in out and "이유: New MCP server found" in out
    assert "받는 이 0명" not in out and "기록 없는 세션" not in out and "디스패처" not in out


def test_session_that_never_got_a_process_says_so(env):
    env["ps"] = "  501 /bin/zsh\n"
    (text,) = texts(env, 300.0)
    assert "프로세스 없음" in text and "그 탭에서" not in text


@pytest.mark.parametrize("change", ["prompted", "worked", "done", "closed", "off", "busy", "old", "codex_launching"])
def test_not_reported(env, change):
    conn, now = env["conn"], 300.0
    with conn:
        if change == "prompted":
            hook.handle("claude", {"session_id": SID, "hook_event_name": "UserPromptSubmit", "cwd": "/tmp", "prompt": "x"}, 105.0)
        elif change == "worked":  # 첫 입력 기록만 빠진 세션
            store.insert_session(conn, SID, "claude", None, "cmux", "/tmp", 777, 110.0)
            conn.execute("UPDATE agent_session SET turn_ended_at = 200 WHERE session_id = ?", (SID,))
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
    assert any(x.startswith("시작 못 함 (1개)") for x in lines) and "New MCP server found in this project: demo" in lines[-1]


@pytest.mark.parametrize("mode", ["unrelated", "ambiguous", "ordinary", "revoked"])
def test_codex_trust_needs_unique_tab_and_live_reservation(env, monkeypatch, mode):
    conn = env["conn"]
    with conn:
        store.reserve_codex_launch(conn, SID, "/tmp", 100)
        conn.execute("UPDATE spawned_work SET engine='codex', launch_expires_at=3700")
        if mode == "revoked":
            conn.execute("UPDATE codex_launch SET expires_at=0")
    tab = {"type": "terminal", "id": "S", "title": "work [codex-11111111]"}
    other = {**tab, "id": "T", "title": "unrelated"}
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "cmux")
    monkeypatch.setattr(adapters, "cmux_surfaces", lambda: [other] if mode == "unrelated" else
                        [tab, {**tab, "id": "T"}] if mode == "ambiguous" else [tab])
    unstarted._trust_retry.clear()

    def read(args, **kwargs):
        assert mode == "ordinary"
        return "A discussion of Trust this folder? and Trust and continue"

    monkeypatch.setattr(unstarted, "run", read)
    assert not texts(env, 301)
    assert conn.execute("SELECT launch_expires_at FROM spawned_work").fetchone() == (3700,)


def test_codex_cmux_worker_gets_launch_tag(tmp_path, monkeypatch):
    monkeypatch.setattr(ingress.subprocess, "Popen", lambda *a, **kw: None)
    ingress.spawn(ingress.WORK_TEMPLATES["cmux"], SID, str(tmp_path), "work", name="title",
                  profile=ingress.LaunchProfile("codex"))
    assert "title [codex-11111111]" in ingress.launcher_path(SID).read_text()


@pytest.mark.parametrize("cursor", [1, 2, 3])
def test_codex_visible_menu_can_have_a_different_selection(cursor):
    labels = ["Trust and continue", "Open restricted", "Quit"]
    options = [("› " if i == cursor else "  ") + f"{i}. {label}" for i, label in enumerate(labels, 1)]
    screen = "\n".join(["Trust this folder?", "/tmp", *options, "", "Press enter to continue", ""])
    assert unstarted._trust_dialog(screen)
    assert not unstarted._trust_dialog(screen + "the next prompt")
