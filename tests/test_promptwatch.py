"""확인 창에 오래 멈춘 세션 알림 (promptwatch.py) · 화면 확인 창 감지 (remote.dialog_shown)."""
import os

import pytest

from stoner import adapters, agents, hook, ingress, promptwatch, remote, store

T0 = 1_000_000.0
MIN = 60.0
FOOTER = "ctrl+x y this session · ctrl+x o once · ctrl+x d deny"


@pytest.fixture
def conn(monkeypatch):
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {})
    promptwatch._screens.clear()
    return store.connect()


def session(conn, sid, now=T0, worker=True):
    hook.handle("claude", {"session_id": sid, "hook_event_name": "SessionStart", "cwd": "/tmp"}, now)
    hook.handle("claude", {"session_id": sid, "hook_event_name": "UserPromptSubmit", "cwd": "/tmp", "prompt": "x"}, now)
    with conn:
        conn.execute("UPDATE agent_session SET pid = ?, title = ? WHERE session_id = ?", (os.getpid(), f"t-{sid}", sid))
        if worker:
            conn.execute("INSERT INTO spawned_work (session_id, spawned_at) VALUES (?, ?)", (sid, now))


def wait(conn, sid, since, reason="permission"):
    with conn:
        conn.execute("INSERT INTO session_wait (session_id, since, reason) VALUES (?, ?, ?) "
                     "ON CONFLICT(session_id) DO UPDATE SET since = excluded.since, cleared_at = NULL", (sid, since, reason))


def live(*sids):
    return agents.LiveSessions({sid: os.getpid() for sid in sids}, {"claude"})


def check(conn, now, *sids, screens=None):
    return promptwatch.check(conn, now, live(*sids), screens=screens or {})


def test_dialog_shown_formats():
    assert remote.dialog_shown("Bash(ls)\nDo you want to proceed?\n❯ 1. Yes\n  2. No")
    assert remote.dialog_shown(f"Bash(gh api x)\n\n{FOOTER}\n\n")
    assert remote.dialog_shown("Run command?\nPress enter to confirm or esc to cancel")  # Codex
    assert not remote.dialog_shown("✻ Working… (esc to interrupt)")
    assert not remote.dialog_shown(None)
    assert remote.dialog_shown("Bash(x)\nctrl+x y this session · ctrl+x o once ·\nctrl+x d deny")  # 좁은 화면 줄바꿈
    assert not remote.dialog_shown("Do you want to proceed?\n✻ Working… (esc to interrupt)")  # 작업 중 표시
    # 위쪽 대화 기록에 인용된 문구는 무시 (맨 아래만 봄)
    assert not remote.dialog_shown("Do you want to proceed?\n" + "\n".join(f"line {i}" for i in range(30)))


def test_hook_wait_alerts_once_per_wait(conn):
    session(conn, "w1")
    wait(conn, "w1", T0 + MIN)
    assert check(conn, T0 + 5 * MIN, "w1") == []  # 아직 5분 안 됨
    out = check(conn, T0 + 6 * MIN + 1, "w1")
    assert len(out) == 1 and "t-w1" in out[0] and "5분" in out[0] and "권한 확인" in out[0]
    assert check(conn, T0 + 30 * MIN, "w1") == []  # 같은 대기는 한 번만
    with conn:
        conn.execute("UPDATE session_wait SET cleared_at = ? WHERE session_id = 'w1'", (T0 + 31 * MIN,))
    assert check(conn, T0 + 32 * MIN, "w1") == []
    assert not conn.execute("SELECT 1 FROM watchdog WHERE kind = ?", (promptwatch.KIND,)).fetchone()
    wait(conn, "w1", T0 + 40 * MIN)  # 새 대기 → 다시 한 번
    assert len(check(conn, T0 + 46 * MIN, "w1")) == 1


def test_wait_already_posted_to_channel_is_not_repeated(conn):
    session(conn, "w1")
    wait(conn, "w1", T0 + MIN)
    with conn:
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at, sent_at, "
                     "external_id) VALUES ('a', 'w1', 'permission', 'Bash', 'ls', 'sent', ?, ?, '9')", (T0 + MIN, T0 + MIN))
    assert check(conn, T0 + 10 * MIN, "w1") == []
    assert check(conn, T0 + 20 * MIN, "w1") == []


def test_dispatcher_prompt_goes_out_even_if_posted(conn):
    session(conn, "disp", worker=False)
    with conn:
        ingress.assign(conn, "disp", T0)
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, danger, state, created_at, "
                     "sent_at, external_id) VALUES ('a', 'disp', 'permission', 'Bash', 'gh api x', 'push·merge', 'done', "
                     "?, ?, '9')", (T0 + MIN, T0 + MIN))
    wait(conn, "disp", T0 + MIN)
    out = check(conn, T0 + 7 * MIN, "disp")
    assert len(out) == 1 and out[0].startswith("🛑") and "Bash" in out[0] and "push·merge" in out[0]


def test_dispatcher_prompt_already_told_by_failover(conn):
    from stoner import failover
    session(conn, "disp", worker=False)
    with conn:
        ingress.assign(conn, "disp", T0)
        conn.execute("INSERT INTO watchdog (kind, ref, since, attempts, alerted_at) VALUES (?, 'disp', ?, 0, ?)",
                     (failover.KIND, T0 + 6 * MIN, T0 + 6 * MIN))
    wait(conn, "disp", T0 + MIN)
    assert check(conn, T0 + 7 * MIN, "disp") == []


def test_screen_only_prompt_new_claude_format(conn):
    """hook 기록 없이 화면에만 보이는 확인 창 (새 Claude 형식): 조용한 지 5분이면 알림, '화면에서 감지' 표시."""
    session(conn, "w1")
    screens = {"w1": f"Bash(gh api x)\n{FOOTER}"}
    assert check(conn, T0 + 4 * MIN, "w1", screens=screens) == []
    out = check(conn, T0 + 5 * MIN + 1, "w1", screens=screens)
    assert len(out) == 1 and "화면에서 감지" in out[0]


def test_screen_not_read_for_idle_or_busy_sessions(conn):
    session(conn, "w1")
    with conn:  # 턴이 끝남 (Stop) → 쉬는 중
        store.touch_session(conn, "w1", T0 + MIN, turn_end=True)
    assert check(conn, T0 + 20 * MIN, "w1", screens={"w1": FOOTER}) == []
    session(conn, "w2", now=T0 + 19.5 * MIN)  # 방금 활동 → 작업 중
    assert check(conn, T0 + 20 * MIN, "w2", screens={"w2": FOOTER}) == []


def test_screen_prompt_gone_clears_record(conn):
    session(conn, "w1")
    assert len(check(conn, T0 + 6 * MIN, "w1", screens={"w1": FOOTER})) == 1
    for i in range(promptwatch.SCREEN_MISSES):
        promptwatch._screens.clear()
        assert check(conn, T0 + (8 + i) * MIN, "w1", screens={"w1": "❯ "}) == []
    assert not conn.execute("SELECT 1 FROM watchdog WHERE kind = ?", (promptwatch.KIND,)).fetchone()


def test_user_session_not_from_channel_is_ignored(conn):
    session(conn, "mine", worker=False)
    wait(conn, "mine", T0 + MIN)
    assert check(conn, T0 + 20 * MIN, "mine") == []


def test_stale_wait_after_turn_end_is_ignored(conn):
    session(conn, "w1")
    wait(conn, "w1", T0 + MIN)
    with conn:
        store.touch_session(conn, "w1", T0 + 2 * MIN, turn_end=True)
    assert check(conn, T0 + 20 * MIN, "w1") == []


def test_off_setting(conn):
    session(conn, "w1")
    wait(conn, "w1", T0 + MIN)
    with conn:
        store.set_setting(conn, promptwatch.SETTING, "0")
    assert check(conn, T0 + 20 * MIN, "w1") == []


def test_notification_after_timed_out_hook_wait_still_queues(conn):
    """PreToolUse 기다림(mode=hook)이 결정 없이 끝난 뒤 뜬 평소 확인 창의 Notification 이 그 행에 묻히지 않음."""
    session(conn, "disp", worker=False)
    with conn:
        ingress.assign(conn, "disp", T0)
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at, mode) "
                     "VALUES ('h', 'disp', 'permission', 'Bash', 'ls', 'expired', ?, 'hook')", (T0 + MIN,))
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at) "
                     "VALUES ('r', 'disp', 'permission', 'Bash', 'ls', 'recorded', ?)", (T0 + 2.5 * MIN,))
        token = remote.on_notification(conn, "disp", {"notification_type": "permission_prompt"}, T0 + 2.6 * MIN)
    assert token == "r"


def test_dispatcher_prompt_left_to_running_failover_first(conn):
    from stoner import failover
    session(conn, "disp", worker=False)
    with conn:
        ingress.assign(conn, "disp", T0)
        store.set_setting(conn, failover.CHECKED_KEY, repr(T0 + 6.5 * MIN))
    wait(conn, "disp", T0 + MIN)
    assert check(conn, T0 + 7 * MIN, "disp") == []  # failover 기준(300초)+여유(180초) 전
    with conn:
        store.set_setting(conn, failover.CHECKED_KEY, repr(T0 + 10 * MIN))
    assert len(check(conn, T0 + 10 * MIN, "disp")) == 1  # failover 가 못 알린 창은 그 뒤에


def test_hook_wait_while_tool_runs_after_terminal_approval(conn):
    """터미널에서 허용한 뒤 도구가 오래 돌면 대기 기록이 PostToolUse 전까지 열려 있음 → 화면이 작업 중이면 알리지 않음."""
    session(conn, "w1")
    wait(conn, "w1", T0 + MIN)
    assert check(conn, T0 + 10 * MIN, "w1", screens={"w1": "Bash(make test)\n✻ Running… (esc to interrupt)"}) == []
    promptwatch._screens.clear()
    assert len(check(conn, T0 + 11 * MIN, "w1", screens={"w1": f"Bash(make test)\n{FOOTER}"})) == 1


def test_screen_only_record_survives_one_failed_read(conn):
    session(conn, "w1")
    assert len(check(conn, T0 + 6 * MIN, "w1", screens={"w1": FOOTER})) == 1
    for i in range(promptwatch.SCREEN_MISSES - 1):  # 새로 읽은 화면에서 안 보임 (읽기 실패·갱신 중)
        promptwatch._screens.clear()
        assert check(conn, T0 + (7 + i) * MIN, "w1", screens={"w1": ""}) == []
        assert conn.execute("SELECT 1 FROM watchdog WHERE kind = ?", (promptwatch.KIND,)).fetchone()
    promptwatch._screens.clear()
    assert check(conn, T0 + 9 * MIN, "w1", screens={"w1": FOOTER}) == []  # 같은 창 → 다시 알리지 않음
    for i in range(promptwatch.SCREEN_MISSES):
        promptwatch._screens.clear()
        check(conn, T0 + (10 + i) * MIN, "w1", screens={"w1": "❯ "})
    assert not conn.execute("SELECT 1 FROM watchdog WHERE kind = ?", (promptwatch.KIND,)).fetchone()
