"""stoner close (tabs.py): stoner 가 띄운 세션 가운데 끝났고 쉬는 세션의 탭만 닫음."""
import pytest

from stoner import adapters, agents, cli, hook, ingress, mailbox, remote, store, tabs

T0 = 1_000_000.0
MIN = 60.0
WORK = "aaaaaaaa-1111-4111-8111-111111111111"
IDLE_SCREEN = "❯ \n  ? for shortcuts"


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {})
    state = {"screens": {}, "closed": [], "ok": True}
    monkeypatch.setattr(adapters, "terminal_of", lambda pid, sid: adapters.Term("cmux", f"surf-{pid}"))
    monkeypatch.setattr(remote, "_screen", lambda term: state["screens"].get(term.id, IDLE_SCREEN))
    monkeypatch.setattr(remote, "close", lambda term: state["closed"].append(term.id) or state["ok"])
    state["conn"] = store.connect()
    return state


def session(conn, sid, now=T0):
    hook.handle("claude", {"session_id": sid, "hook_event_name": "SessionStart", "cwd": "/tmp"}, now)


def work(conn, sid=WORK, state="completed"):
    """dispatcher 가 --to new 로 띄운 작업 세션 (T0 부터 쉼) 과 그 세션에 넘긴 일. (handoff ID, 프로세스 목록)"""
    session(conn, "disp")
    session(conn, sid)
    with conn:
        ingress.assign(conn, "disp", T0)
        tabs.record_work(conn, sid, T0)
        mid = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value=sid, body="일", now=T0)
        mailbox.mark_delivered(conn, [mid], sid, "hook-inject", T0)
        if state != "submitted":
            mailbox.ack(conn, mid, sid, T0, state)
    return mid, agents.LiveSessions({"disp": 1, sid: 7}, {"claude"})


def test_finished_idle_work_session_tab_is_closed(env):
    conn = env["conn"]
    _, live = work(conn)
    ok, text = tabs.close(conn, WORK, T0 + 5 * MIN, live)
    assert ok and env["closed"] == ["surf-7"] and f"claude --resume {WORK}" in text


def test_codex_work_session_is_closed_under_its_real_session_id(env, monkeypatch):
    """Codex 는 SessionStart 때 예약 ID 를 실제 세션 ID 로 바꿈 → 띄운 기록도 따라가야 닫을 수 있음. 다시 열기는 codex resume."""
    conn = env["conn"]
    session(conn, "disp")
    with conn:
        ingress.assign(conn, "disp", T0)
        store.reserve_codex_launch(conn, "launch-id", "/tmp", T0)
        tabs.record_work(conn, "launch-id", T0)
        mid = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="launch-id", body="일", now=T0)
    monkeypatch.setenv("STONER_LAUNCH_ID", "launch-id")
    hook.handle("codex", {"session_id": "codex-thread", "hook_event_name": "SessionStart", "cwd": "/tmp",
                          "source": "startup"}, T0)
    monkeypatch.delenv("STONER_LAUNCH_ID")
    assert tabs.kind_of(conn, "codex-thread") == ("work", False) and tabs.kind_of(conn, "launch-id") == (None, False)
    with conn:
        mailbox.ack(conn, mid, "codex-thread", T0, "completed")
    live = agents.LiveSessions({"disp": 1, "codex-thread": 7}, {"claude", "codex"})
    env["screens"]["surf-7"] = "Working (3s • Esc to interrupt)"  # 작업 중 (대소문자를 가리지 않고 봄)
    assert not tabs.close(conn, "codex-thread", T0 + 5 * MIN, live)[0]
    del env["screens"]["surf-7"]
    ok, text = tabs.close(conn, "codex-thread", T0 + 5 * MIN, live)
    assert ok and env["closed"] == ["surf-7"] and "codex resume codex-thread" in text and "claude" not in text


def test_session_the_user_reopened_is_never_closed_again(env):
    """닫은 뒤 사용자가 claude --resume 으로 다시 열면 같은 세션 ID → 그때부터는 사용자가 연 탭."""
    conn = env["conn"]
    _, live = work(conn)
    assert tabs.close(conn, WORK, T0 + 5 * MIN, live)[0]
    for later in (T0 + 10 * MIN, T0 + 20 * 86400):  # 끝났고 쉬고 있어도
        ok, text = tabs.close(conn, WORK, later, live)
        assert not ok and "이미 한 번 닫은" in text
    assert env["closed"] == ["surf-7"]


def test_failed_close_can_be_tried_again(env):
    conn = env["conn"]
    _, live = work(conn)
    env["ok"] = False
    assert not tabs.close(conn, WORK, T0 + 5 * MIN, live)[0]
    env["ok"] = True
    assert tabs.close(conn, WORK, T0 + 6 * MIN, live)[0]


@pytest.mark.parametrize("state", ["submitted", "accepted", "working"])
def test_unfinished_work_session_is_not_closed(env, state):
    conn = env["conn"]
    mid, live = work(conn, state=state)
    ok, text = tabs.close(conn, WORK, T0 + 5 * MIN, live)
    assert not ok and f"#{mid}" in text and "끝나지 않은 일" in text and env["closed"] == []


def test_work_session_with_unread_mail_is_not_closed(env):
    conn = env["conn"]
    _, live = work(conn)
    with conn:
        mailbox.send(conn, kind="reply", sender="disp", to_type="session", to_value=WORK, body="추가", now=T0 + MIN)
    ok, text = tabs.close(conn, WORK, T0 + 5 * MIN, live)
    assert not ok and "못 받은 메시지 1건" in text and env["closed"] == []


def test_only_sessions_stoner_spawned_are_closed(env):
    conn = env["conn"]
    _, live = work(conn)
    session(conn, "mine")  # 사용자가 직접 연 세션: 끝났고 쉬어도 닫지 않음
    live.pids["mine"] = 9
    ok, text = tabs.close(conn, "mine", T0 + 5 * MIN, live)
    assert not ok and "stoner 가 띄운 세션이 아님" in text
    with conn:  # 지금 디스패처는 띄운 기록이 있어도 닫지 않음
        conn.execute("INSERT INTO spawned_session (session_id, spawned_at) VALUES ('disp', ?)", (T0,))
    ok, text = tabs.close(conn, "disp", T0 + 5 * MIN, live)
    assert not ok and "지금 dispatcher" in text and env["closed"] == []


def test_not_closed_unless_clearly_idle(env):
    conn = env["conn"]
    _, live = work(conn)
    now = T0 + 5 * MIN
    for screen in ("✻ Thinking… (esc to interrupt)", "Do you want to proceed?\n❯ 1. Yes", "\n  "):  # 작업 중 · 확인 창 · 못 읽음
        env["screens"]["surf-7"] = screen
        assert not tabs.close(conn, WORK, now, live)[0]
    del env["screens"]["surf-7"]
    with conn:  # 방금 hook 활동 (watchdog_busy_sec 60초 안)
        conn.execute("UPDATE agent_session SET last_seen_at = ? WHERE session_id = ?", (now - 30, WORK))
    ok, text = tabs.close(conn, WORK, now, live)
    assert not ok and "쉬는 중이 아니거나" in text and env["closed"] == []
    assert tabs.close(conn, WORK, now + MIN, live)[0]


def test_dead_session_and_terminal_failure(env):
    conn = env["conn"]
    _, live = work(conn)
    ok, text = tabs.close(conn, WORK, T0 + 5 * MIN, agents.LiveSessions({"disp": 1}, {"claude"}))
    assert not ok and "프로세스 없음" in text
    env["ok"] = False
    ok, text = tabs.close(conn, WORK, T0 + 5 * MIN, live)
    assert not ok and "닫기 실패" in text


def test_old_dispatcher_mail_moves_to_the_current_dispatcher_first(env):
    conn = env["conn"]
    session(conn, "old")
    session(conn, "disp")
    with conn:
        conn.execute("INSERT INTO spawned_session (session_id, spawned_at) VALUES ('old', ?)", (T0,))
        ingress.assign(conn, "disp", T0)
        mid = mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value="old", body="결과", now=T0,
                           priority="wake")
        done = mailbox.send(conn, kind="handoff", sender="external:telegram", to_type="session", to_value="old", body="옛 요청",
                            now=T0, external_ok=True)
        mailbox.mark_delivered(conn, [done], "old", "hook-inject", T0)
        mailbox.ack(conn, done, "old", T0, "accepted")  # 옛 디스패처가 받아 둔 요청은 닫기를 막지 않음
    live = agents.LiveSessions({"old": 3, "disp": 1}, {"claude"})
    assert tabs.close(conn, "old", T0 + 5 * MIN, live)[0] and env["closed"] == ["surf-3"]
    assert conn.execute("SELECT to_value FROM message WHERE id = ?", (mid,)).fetchone()[0] == "disp"


def test_close_command_prints_each_result_and_fails_if_any_stays_open(env, monkeypatch, capsys):
    conn = env["conn"]
    _, live = work(conn)
    session(conn, "mine-session")
    live.pids["mine-session"] = 9
    monkeypatch.setattr(agents, "live_sessions", lambda: live)
    monkeypatch.setattr(cli.time, "time", lambda: T0 + 5 * MIN)
    monkeypatch.setattr("sys.argv", ["stoner", "close", WORK[:8], "mine-session", "nope-nope"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    out = capsys.readouterr().out.splitlines()
    assert e.value.code == 1 and env["closed"] == ["surf-7"]
    assert out[0].startswith("닫음: ") and WORK[:8] in out[0] and "claude --resume" in out[0]
    assert out[1].startswith("안 닫음: ") and "stoner 가 띄운 세션이 아님" in out[1]
    assert out[2] == "안 닫음: nope-nope — 모르는 세션"


def test_short_or_ambiguous_prefix_is_refused(env):
    conn = env["conn"]
    _, live = work(conn)
    session(conn, WORK[:20] + "ffffffffffffffff")
    assert tabs.close_ref(conn, WORK[:7], T0, live)[2] == "모르는 세션"  # 8자 미만
    assert "여러 세션" in tabs.close_ref(conn, WORK[:8], T0, live)[2]
    assert env["closed"] == []
