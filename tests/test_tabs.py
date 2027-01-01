"""stoner close (tabs.py): stoner 가 띄운 세션 가운데 끝났고 쉬는 세션의 탭만 닫음."""
import pytest

from stoner import adapters, agents, cli, failover, hook, ingress, mailbox, remote, store, tabs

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
    monkeypatch.setattr(remote, "close", lambda term, **kwargs: state["closed"].append(term.id) or state["ok"])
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


def test_stale_preview_checks_idle_work_without_closing(env, said, monkeypatch, capsys):
    import sys
    from stoner import waittab
    conn = env["conn"]
    _, live = work(conn)
    monkeypatch.setattr(agents, "live_sessions", lambda: live)
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "cmux")
    monkeypatch.setattr(remote, "_cmux_close_args", lambda sid, allowed: ["close-surface"])
    surface = {"id": "surf-7", "selected_in_pane": False}
    monkeypatch.setattr(waittab, "_tree", lambda _: [{"selected": True, "panes": [{"surfaces": [surface]}]}])
    monkeypatch.setattr(sys, "argv", ["stoner", "close", "--stale"])
    cli.main()
    assert f"stoner close {WORK[:8]}" in capsys.readouterr().out and env["closed"] == []
    surface["selected_in_pane"] = True
    cli.main()
    assert WORK not in capsys.readouterr().out and env["closed"] == []
    assert tabs.kind_of(conn, WORK) == ("work", False)


def test_finished_idle_work_session_tab_is_closed(env):
    conn = env["conn"]
    _, live = work(conn)
    ok, text = tabs.close(conn, WORK, T0 + 5 * MIN, live)
    assert ok and env["closed"] == ["surf-7"] and f"claude --resume {WORK}" in text


def test_close_resumed_worker_targets_herdr_and_requires_pane(env, monkeypatch):
    conn = env["conn"]
    _, live = work(conn)
    with conn:
        store.set_terminal_env(conn, WORK, ["herdr"], None)

    assert not tabs.close(conn, WORK, T0 + 5 * MIN, live)[0]
    assert env["closed"] == []

    monkeypatch.setattr(adapters, "herdr_agents", lambda: {WORK: {"pane_id": "w31:p1"}})
    assert tabs.close(conn, WORK, T0 + 5 * MIN, live)[0]
    assert env["closed"] == ["w31:p1"]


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
    for screen, why in (("✻ Thinking… (esc to interrupt)", "작업 중"), ("Do you want to proceed?\n❯ 1. Yes", "그 탭에서 답해야 함"),
                        ("\n  ", "화면을 확인하지 못함")):
        env["screens"]["surf-7"] = screen
        ok, text = tabs.close(conn, WORK, now, live)
        assert not ok and why in text
    del env["screens"]["surf-7"]
    with conn:  # 방금 hook 활동 (watchdog_busy_sec 60초 안)
        conn.execute("UPDATE agent_session SET last_seen_at = ? WHERE session_id = ?", (now - 30, WORK))
    ok, text = tabs.close(conn, WORK, now, live)
    assert not ok and "방금까지 활동함" in text and env["closed"] == []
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


# ---------- 끝난 작업 세션 자동 닫기 (close_done, failover.close_done) ----------

WAIT = 30 * MIN


@pytest.fixture
def said(env, monkeypatch, tmp_path):
    """작업 세션의 마지막 assistant 글 (Claude 대화 기록). None 이면 기록을 못 찾음."""
    import json
    from stoner import account
    path = tmp_path / "t.jsonl"
    text = {"value": "회신·completed 끝."}

    def transcript_of(sid):
        if text["value"] is None:
            return None
        path.write_text(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text["value"]}]}}))
        return str(path)
    monkeypatch.setattr(account, "transcript_of", transcript_of)
    return text


def test_finished_work_session_closes_after_work_close_sec(env, said):
    conn = env["conn"]
    _, live = work(conn)
    assert tabs.close_done(conn, T0 + WAIT - MIN, WAIT, live) == [] and env["closed"] == []
    assert tabs.close_done(conn, T0 + WAIT, WAIT, live) == [WORK] and env["closed"] == ["surf-7"]
    assert tabs.close_done(conn, T0 + 2 * WAIT, WAIT, live) == []  # 한 번만


PR_URL = "https://github.com/example/project/pull/56"


@pytest.mark.parametrize("state, protected", [(None, True), ("OPEN", True), ("CLOSED", False), ("MERGED", False)])
def test_pr_creator_is_protected_until_pr_is_closed(env, said, monkeypatch, state, protected):
    _gh(monkeypatch, {PR_URL: state})
    conn = env["conn"]
    _, live = work(conn)
    with conn:
        conn.execute("INSERT INTO session_pr VALUES (?, ?, ?)", (WORK, PR_URL, T0))
        if state:
            conn.execute(
                "INSERT INTO pull_request (url, repo, number, head, base, state, work_unit_id, first_seen_at, updated_at) "
                "VALUES (?, 'project', 56, 'feature', 'main', ?, 'u', ?, ?)", (PR_URL, state, T0, T0))

    assert tabs.close_done(conn, T0 + WAIT, WAIT, live) == ([] if protected else [WORK])
    if protected:
        assert env["closed"] == []


@pytest.mark.parametrize("current", ["OPEN", None])
def test_cached_closed_pr_requires_confirmation_before_auto_close(env, said, monkeypatch, current):
    conn = env["conn"]
    _, live = work(conn)
    with conn:
        conn.execute("INSERT INTO session_pr VALUES (?, ?, ?)", (WORK, PR_URL, T0))
        conn.execute("INSERT INTO pull_request (url, repo, number, head, base, state, work_unit_id, first_seen_at, updated_at) "
                     "VALUES (?, 'project', 56, 'feature', 'main', 'CLOSED', 'u', ?, ?)", (PR_URL, T0, T0))
    _gh(monkeypatch, {PR_URL: current})

    assert tabs.close_done(conn, T0 + WAIT, WAIT, live) == []
    assert env["closed"] == []


def _pr_row(conn, sid, url, state=None, seen=T0):
    with conn:
        conn.execute("INSERT INTO session_pr VALUES (?, ?, ?)", (sid, url, T0))
        if state:
            conn.execute("INSERT INTO pull_request (url, repo, number, head, base, state, work_unit_id, first_seen_at, updated_at) "
                         "VALUES (?, 'project', ?, 'feature', 'main', ?, 'wt:gone', ?, ?)",
                         (url, int(url.rsplit("/", 1)[1]), state, seen, seen))


def _gh(monkeypatch, states):
    from stoner import sync
    asked = []

    def gh_pr(url, **_):
        asked.append(url)
        number = int(url.rsplit("/", 1)[1])
        return states.get(url) and {"number": number, "title": "t", "state": states[url], "baseRefName": "main",
                                    "headRefName": "feature"}
    monkeypatch.setattr(sync, "gh_pr", gh_pr)
    return asked


def test_stale_reads_pr_states_now_instead_of_trusting_the_last_sync(env, said, monkeypatch):
    """주기 sync 가 없는 기기에서 일주일 전 머지된 PR 이 계속 '열림' 이라 닫을 수 있는 탭이 0개였음 (2026-12-24)."""
    conn = env["conn"]
    _, live = work(conn)
    monkeypatch.setattr(agents, "live_sessions", lambda: live)
    monkeypatch.setattr(remote, "_cmux_close_args", lambda sid, allowed: ["close-surface"])
    monkeypatch.setattr(tabs, "_background", lambda term: True)
    old, new = PR_URL, PR_URL.replace("56", "57")
    _pr_row(conn, WORK, old, "OPEN")
    _pr_row(conn, WORK, new)
    states = {old: "MERGED", new: "MERGED"}
    asked = _gh(monkeypatch, states)
    assert "열려 있음" in tabs.done_tabs(conn, T0 + WAIT, live)[0]["reason"] and asked == []  # 웹 목록은 기록만 봄
    lines = tabs.stale_lines(conn, T0 + WAIT)
    assert lines[0].startswith("닫을 수 있음 (1개)") and WORK[:8] in lines[1] and lines[2] == f"닫기: stoner close {WORK[:8]}"
    assert sorted(asked) == [old, new]
    assert env["closed"] == []


@pytest.mark.parametrize("state, reason", [("OPEN", "작성 PR 이 열려 있음"), (None, "gh 로 읽지 못함")])
def test_stale_says_whether_the_pr_is_open_or_could_not_be_read(env, said, monkeypatch, state, reason):
    conn = env["conn"]
    _, live = work(conn)
    monkeypatch.setattr(agents, "live_sessions", lambda: live)
    _pr_row(conn, WORK, PR_URL, "OPEN")
    _gh(monkeypatch, {PR_URL: state})
    lines = tabs.stale_lines(conn, T0 + WAIT)
    assert lines[0] == "닫을 수 있음 (0개)" and reason in lines[2] and PR_URL in lines[2]


def test_watch_round_checks_one_blocking_pr_and_then_closes_the_tab(env, said, monkeypatch):
    conn = env["conn"]
    _, live = work(conn)
    monkeypatch.setattr(agents, "live_sessions", lambda: live)
    urls = [PR_URL.replace("56", n) for n in ("56", "57")]
    for url in urls:
        _pr_row(conn, WORK, url, "OPEN")
    states = {urls[0]: None, urls[1]: "MERGED"}
    asked = _gh(monkeypatch, states)
    monkeypatch.setattr(failover, "_notify", lambda *a, **k: None)
    now = T0 + WAIT
    rounds = [failover.close_done(conn, None, now + n * 3, live) for n in range(4)]
    assert sorted(asked) == urls and rounds == [[]] * 4  # 회차마다 하나, 못 읽은 PR 도 한 시간 안에는 다시 안 물음
    states[urls[0]] = "MERGED"
    assert failover.close_done(conn, None, now + tabs.PR_CHECK_SEC + 10, live) == [WORK]
    assert asked.count(urls[0]) == 2 and asked.count(urls[1]) == 1  # 머지된 PR 은 다시 안 물음


def test_watch_round_does_not_ask_about_ended_sessions(env, said, monkeypatch):
    conn = env["conn"]
    work(conn)
    _pr_row(conn, WORK, PR_URL, "OPEN")
    with conn:
        conn.execute("UPDATE agent_session SET ended_at = ? WHERE session_id = ?", (T0, WORK))
    asked = _gh(monkeypatch, {PR_URL: "MERGED"})
    tabs.check_due_pr(conn, T0 + WAIT)
    assert asked == []


def test_closed_pr_is_not_asked_again_while_the_tab_is_busy(env, said, monkeypatch):
    conn = env["conn"]
    _, live = work(conn)
    _pr_row(conn, WORK, PR_URL, "CLOSED")
    env["screens"]["surf-7"] = "✻ Thinking… (esc to interrupt)"
    asked = _gh(monkeypatch, {PR_URL: "CLOSED"})
    assert tabs.close_done(conn, T0 + WAIT, WAIT, live) == [] and asked == []


@pytest.mark.parametrize("what", ["handoff", "typed", "nothing"])
def test_work_that_arrives_while_github_is_asked_keeps_the_tab(env, said, monkeypatch, what):
    """닫힌 PR 을 다시 읽는 몇 초 사이에 새 일이 오거나 사용자가 입력하면 닫지 않음."""
    from stoner import sync
    conn = env["conn"]
    _, live = work(conn)
    _pr_row(conn, WORK, PR_URL, "CLOSED")

    def gh_pr(url, **_):
        other = store.connect()  # 다른 스레드에서 돎
        with other:
            if what == "handoff":
                mailbox.send(other, kind="handoff", sender="disp", to_type="session", to_value=WORK, body="새 일", now=T0 + WAIT)
            elif what == "typed":
                other.execute("UPDATE agent_session SET last_seen_at = ? WHERE session_id = ?", (T0 + WAIT, WORK))
        other.close()
        return {"number": 56, "title": "t", "state": "CLOSED", "baseRefName": "main", "headRefName": "feature"}
    monkeypatch.setattr(sync, "gh_pr", gh_pr)
    tabs.close_done(conn, T0 + WAIT, WAIT, live)
    assert env["closed"] == ([] if what != "nothing" else ["surf-7"])


def test_reopened_or_unreadable_pr_keeps_the_tab(env, said, monkeypatch):
    conn = env["conn"]
    _, live = work(conn)
    _pr_row(conn, WORK, PR_URL, "CLOSED")
    states = {}
    asked = _gh(monkeypatch, states)
    for n in range(2):  # 못 읽은 것을 '방금 확인함' 으로 여기지 않음
        assert tabs.close_done(conn, T0 + WAIT + n, WAIT, live) == []
    states[PR_URL] = "OPEN"
    for n in range(3):  # 다시 열린 것은 기록해서 회차마다 묻지 않음
        assert tabs.close_done(conn, T0 + WAIT + 5 + n, WAIT, live) == []
    assert len(asked) == 3 and env["closed"] == []


def test_printed_close_command_names_one_session(env):
    """Codex 세션 ID 는 앞 8자가 시각이라 1분 안에 뜬 둘이 같음 → 안내한 명령이 '여러 세션과 맞음' 으로 거부됐음."""
    conn = env["conn"]
    a, b = "01a2a558-1111-7000-8000-000000000001", "01a2a558-2222-7000-8000-000000000002"
    session(conn, a)
    session(conn, b)
    assert tabs.find(conn, tabs._short(conn, a)) == [a] and tabs.find(conn, tabs._short(conn, b)) == [b]
    assert tabs._short(conn, WORK) in (WORK[:8], WORK)


def test_web_list_never_asks_github(env, said, monkeypatch):
    """웹 목록은 몇 초마다 새로 읽힘 → 닫힌 PR 도 기록만 보고, 실제로 닫을 때 다시 확인."""
    conn = env["conn"]
    _, live = work(conn)
    _pr_row(conn, WORK, PR_URL, "CLOSED")
    asked = _gh(monkeypatch, {PR_URL: "OPEN"})
    monkeypatch.setattr(agents, "live_sessions", lambda: live)
    for _ in range(3):
        tabs.done_tabs(conn, T0 + WAIT, live)
    assert asked == []
    assert not tabs.close_finished(conn, WORK, T0 + WAIT, live)[0] and asked == [PR_URL] and env["closed"] == []


@pytest.mark.parametrize("state, kept", [("announced", True), ("running", True), ("expired", False)])
def test_tab_waiting_for_a_run_result_is_kept(env, said, state, kept):
    conn = env["conn"]
    _, live = work(conn)
    with conn:
        conn.execute("INSERT INTO user_run (id, path, sha256, size, summary, requester, state, created_at, expires_at) "
                     "VALUES ('abc123', '/x.sh', 'f', 1, 's', ?, ?, ?, ?)", (WORK, state, T0, T0 + 10 * WAIT))
    assert tabs.close_done(conn, T0 + WAIT, WAIT, live) == ([] if kept else [WORK])
    if kept:
        assert "#abc123" in tabs.ready(conn, WORK, T0 + WAIT, WAIT)


def test_auto_close_rechecks_assignment_after_reading_terminal(env, said, monkeypatch):
    from stoner import tasks

    conn = env["conn"]
    _, live = work(conn)

    def screen(term):
        with conn:
            tasks.add(conn, "New assignment", T0 + WAIT, state="working", owner=WORK)
        return IDLE_SCREEN

    monkeypatch.setattr(remote, "_screen", screen)
    assert tabs.close_done(conn, T0 + WAIT, WAIT, live) == []
    assert env["closed"] == []


def test_unassigned_worker_can_close_after_reporting_an_open_pr(env, said):
    from stoner import tasks
    conn = env["conn"]
    mid, live = work(conn)
    with conn:
        conn.execute(
            "INSERT INTO pull_request (url, repo, number, head, base, state, work_unit_id, first_seen_at, updated_at) "
            "VALUES (?, 'project', 56, 'feature', 'main', 'OPEN', 'u', ?, ?)", (PR_URL, T0, T0))
        conn.execute("INSERT INTO session_pr VALUES ('author', ?, ?)", (PR_URL, T0))
        conn.execute("INSERT INTO worktree (path, repo, branch, work_unit_id, first_seen_at, last_seen_at) "
                     "VALUES ('/report-only', 'project', 'feature', 'u', ?, ?)", (T0, T0))
        store.touch_worktrees(conn, WORK, ["/report-only"], T0, worked=["/report-only"])
        tasks.add(conn, f"리뷰: {PR_URL}", T0, state="review", owner="author")
        mailbox.send(conn, kind="reply", sender=WORK, to_type="session", to_value="disp",
                     body=f"조회 결과: {PR_URL} OPEN", reply_to=mid, now=T0)

    assert tabs.close_done(conn, T0 + WAIT, WAIT, live) == [WORK]


@pytest.mark.parametrize("state", ["working", "review", "waiting-user", "waiting-session"])
def test_unresolved_request_keeps_completed_handoff_worker_open(env, said, state):
    from stoner import tasks
    conn = env["conn"]
    mid, live = work(conn)
    with conn:
        tasks.update(conn, mid, T0 + 1, state=state)
    assert tabs.close_done(conn, T0 + WAIT, WAIT, live) == [] and env["closed"] == []
    with conn:
        tasks.update(conn, mid, T0 + WAIT, state="done")
    assert tabs.close_done(conn, T0 + WAIT, WAIT, live) == [WORK]


def test_legacy_request_with_completed_handoff_does_not_keep_worker_open(env, said):
    conn = env["conn"]
    mid, live = work(conn)
    with conn:
        conn.execute("UPDATE task SET state = 'working', done_at = NULL WHERE handoff_id = ?", (mid,))
    assert tabs.close_done(conn, T0 + WAIT, WAIT, live) == [WORK]


def test_activity_after_finishing_restarts_the_wait(env, said):
    conn = env["conn"]
    _, live = work(conn)
    with conn:  # 끝난 뒤 사용자가 이어서 씀
        conn.execute("UPDATE agent_session SET last_seen_at = ? WHERE session_id = ?", (T0 + 20 * MIN, WORK))
    assert tabs.ready(conn, WORK, T0 + WAIT, WAIT) and tabs.close_done(conn, T0 + WAIT, WAIT, live) == []
    assert tabs.close_done(conn, T0 + 20 * MIN + WAIT, WAIT, live) == [WORK]


@pytest.mark.parametrize("state", ["submitted", "accepted", "working"])
def test_unfinished_work_is_never_auto_closed(env, said, state):
    conn = env["conn"]
    _, live = work(conn, state=state)
    assert tabs.close_done(conn, T0 + 10 * WAIT, WAIT, live) == [] and env["closed"] == []


def test_waiting_session_is_not_auto_closed(env, said):
    from stoner import waittab
    conn = env["conn"]
    _, live = work(conn)
    waittab.mark(conn, WORK, "permission", T0, move=False)
    assert "응답 대기" in tabs.ready(conn, WORK, T0 + WAIT, WAIT)
    assert tabs.close_done(conn, T0 + WAIT, WAIT, live) == [] and env["closed"] == []


@pytest.mark.parametrize("last", ["다음으로 DP-1 도 정리할까요?", "어느 쪽으로 할지 알려 주세요?**", "Shall I push it?", None])
def test_session_that_ended_with_a_question_is_not_auto_closed(env, said, last):
    conn = env["conn"]
    _, live = work(conn)
    said["value"] = last  # None: 대화 기록을 못 찾음 → 물었는지 모르므로 안 닫음
    assert ("질문" if last else "마지막 글을 읽지 못함") in tabs.ready(conn, WORK, T0 + WAIT, WAIT)
    assert tabs.close_done(conn, T0 + WAIT, WAIT, live) == []
    said["value"] = "제안은 회신에 적음. 끝."
    assert tabs.close_done(conn, T0 + WAIT, WAIT, live) == [WORK]


def test_uncommitted_changes_keep_the_tab(env, said, tmp_path):
    import subprocess
    conn = env["conn"]
    _, live = work(conn)
    repo = tmp_path / "wt"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "a.py").write_text("x = 1\n")
    with conn:
        conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at) "
                     "VALUES (?, ?, ?, ?)", (WORK, str(repo), T0, T0))
    assert tabs.ready(conn, WORK, T0 + WAIT, WAIT) is None  # 읽기만 한 worktree 는 안 봄
    with conn:
        conn.execute("UPDATE session_worktree SET worked_at = ? WHERE session_id = ?", (T0, WORK))
    assert str(repo) in tabs.ready(conn, WORK, T0 + WAIT, WAIT)
    assert tabs.close_done(conn, T0 + WAIT, WAIT, live) == []
    with conn:  # 기준 checkout 이면 추적 안 하는 파일은 안 봄
        conn.execute("INSERT INTO worktree (path, repo, work_unit_id, first_seen_at, last_seen_at, is_base) "
                     "VALUES (?, 'r', 'u', ?, ?, 1)", (str(repo), T0, T0))
    assert tabs.ready(conn, WORK, T0 + WAIT, WAIT) is None
    subprocess.run(["git", "-C", str(repo), "add", "a.py"], check=True)  # 추적 파일 변경은 기준 checkout 에서도 막음
    assert str(repo) in tabs.ready(conn, WORK, T0 + WAIT, WAIT)
    subprocess.run(["git", "-C", str(repo), "rm", "-q", "--cached", "a.py"], check=True)
    bare = tmp_path / "bare"  # bare 저장소 루트(작업 폴더 아님)는 건너뜀
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    with conn:
        conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, worked_at) "
                     "VALUES (?, ?, ?, ?, ?)", (WORK, str(bare), T0, T0, T0))
    (repo / "a.py").unlink()  # 변경이 없어지면 닫음 (git 저장소가 아닌 시작 폴더 /tmp 는 건너뜀)
    assert tabs.close_done(conn, T0 + WAIT, WAIT, live) == [WORK]


def test_backfill_records_old_spawned_work_sessions_once(env):
    conn = env["conn"]
    session(conn, "disp")
    session(conn, "mine", T0 - MIN)  # 사용자가 먼저 연 세션에 넘긴 일
    with conn:
        ingress.assign(conn, "disp", T0)
        for sid in ("old-work", "mine", "late"):
            mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value=sid, body="일", now=T0)
        mailbox.send(conn, kind="handoff", sender="other", to_type="session", to_value="other-work", body="일", now=T0)
    session(conn, "old-work", T0 + 3)
    session(conn, "late", T0 + 2 * MIN)
    session(conn, "other-work", T0 + 3)  # dispatcher 가 보낸 것이 아님
    assert tabs.backfill_work(conn, T0 + MIN) == 1
    assert tabs.kind_of(conn, "old-work") == ("work", False)
    assert [tabs.kind_of(conn, s)[0] for s in ("mine", "late", "other-work")] == [None, None, None]
    with conn:
        conn.execute("DELETE FROM spawned_work")
    assert tabs.backfill_work(conn, T0 + 2 * MIN) == 0 and tabs.kind_of(conn, "old-work")[0] is None  # 한 번만


def test_spawn_record_follows_a_continued_session(env):
    conn = env["conn"]
    _, live = work(conn)
    new = "bbbbbbbb-2222-4222-8222-222222222222"
    session(conn, new, T0)
    with conn:
        assert store.merge_session(conn, WORK, new, T0)
    assert tabs.kind_of(conn, new) == ("work", False) and tabs.kind_of(conn, WORK) == (None, False)
    live.pids[new] = 8
    ok, _ = tabs.close(conn, new, T0 + 5 * MIN, live)
    assert ok and env["closed"] == ["surf-8"]


def test_failover_close_done_notifies_and_can_be_turned_off(env, said):
    from stoner import failover
    conn = env["conn"]
    _, live = work(conn)
    logs = []
    with conn:
        store.set_setting(conn, "work_close_sec", "0")
    assert failover.close_done(conn, None, T0 + 10 * WAIT, live, log=logs.append) == [] and env["closed"] == []
    with conn:
        conn.execute("DELETE FROM setting WHERE key = 'work_close_sec'")  # 기본 1800초
    assert failover.close_done(conn, None, T0 + WAIT - MIN, live, log=logs.append) == []
    assert failover.close_done(conn, None, T0 + WAIT, live, log=logs.append) == [WORK]
    assert logs and "끝난 작업 세션 탭 닫음" in logs[-1]


def _close_with_reports(env, monkeypatch, level="high"):
    """정기 보고를 받는 dispatcher 가 있을 때 작업 세션 탭을 닫음. (연결, 프로세스 목록, 채널로 간 글, 닫은 시각)"""
    from stoner import autonomy
    conn = env["conn"]
    _, live = work(conn)
    with conn:
        store.set_setting(conn, "autonomy.dispatcher", level)
        conn.execute("UPDATE agent_session SET title = '로그인 수정' WHERE session_id = ?", (WORK,))
        autonomy.remind(conn, T0)
    sent = []
    monkeypatch.setattr(ingress, "notify", lambda conn, ch, mid, text, *_: sent.append(text))
    assert failover.close_done(conn, object(), T0 + WAIT, live, log=lambda *_: None) == [WORK]
    return conn, live, sent


def _report_requests(conn):
    return conn.execute("SELECT id, body FROM message WHERE sender = 'stoner' AND body LIKE 'dispatcher 정기 보고 — %' "
                        "ORDER BY created_at").fetchall()


def test_closed_tab_goes_into_the_next_periodic_report_once(env, said, monkeypatch):
    from stoner import autonomy
    conn, live, sent = _close_with_reports(env, monkeypatch)
    assert sent == [] and _report_requests(conn) == []
    with conn:
        autonomy.remind(conn, T0 + 3 * 3600)
    (mid, body), = _report_requests(conn)
    assert f"로그인 수정 ({WORK[:8]})" in body and f"claude --resume {WORK}" in body
    with conn:
        mailbox.mark_delivered(conn, [mid], "disp", "hook-inject", T0 + 3 * 3600)
        autonomy.remind(conn, T0 + 6 * 3600)
    assert all(WORK not in body for _, body in _report_requests(conn)[1:])
    failover.close_done(conn, object(), T0 + 6 * 3600, live, log=lambda *_: None)
    assert sent == []


def test_closed_tab_is_told_right_away_without_periodic_reports(env, said, monkeypatch):
    conn, live, sent = _close_with_reports(env, monkeypatch, level="normal")
    assert len(sent) == 1 and "끝난 작업 세션 탭 닫음" in sent[0] and f"claude --resume {WORK}" in sent[0]
    failover.close_done(conn, object(), T0 + WAIT + MIN, live, log=lambda *_: None)
    assert len(sent) == 1


@pytest.mark.parametrize("gone", ["setting", "process", "role"])
def test_closed_tab_waiting_for_a_report_is_told_when_reports_stop(env, said, monkeypatch, gone):
    conn, live, sent = _close_with_reports(env, monkeypatch)
    assert sent == []
    with conn:
        if gone == "setting":
            store.set_setting(conn, "autonomy.dispatcher", "normal")
        elif gone == "role":
            conn.execute("DELETE FROM session_role WHERE role = 'dispatcher'")
        else:
            del live.pids["disp"]
    failover.close_done(conn, object(), T0 + WAIT + MIN, live, log=lambda *_: None)
    assert len(sent) == 1 and WORK in sent[0]


def test_closed_tab_is_reported_again_when_the_request_expired_undelivered(env, said, monkeypatch):
    from stoner import autonomy
    conn, _, sent = _close_with_reports(env, monkeypatch)
    with conn:
        autonomy.remind(conn, T0 + 3 * 3600)
        assert failover.untold_tabs(conn, T0 + 3 * 3600) == []
        conn.execute("UPDATE message SET expires_at = ? WHERE id = ?", (T0 + 3 * 3600 + 1, _report_requests(conn)[0][0]))
        autonomy.remind(conn, T0 + 6 * 3600)
    assert WORK in _report_requests(conn)[1][1] and sent == []


def test_closed_tab_is_kept_until_it_is_told(env, said, monkeypatch):
    """보고 요청은 3일 뒤 만료되고 감시 기록은 2일 뒤 지움 → 아직 못 알린 기록은 남아 다음 보고에 다시 실리고, 알린 뒤에는 지워짐."""
    from stoner import autonomy, watchdog
    conn, _, sent = _close_with_reports(env, monkeypatch)
    day = 86400
    watchdog.prune(conn, T0 + 4 * day)
    assert failover.untold_tabs(conn, T0 + 4 * day) == [WORK]       # 아직 어느 요청에도 안 실림
    told = []
    for now in (T0 + 4 * day, T0 + 6 * day, T0 + 8 * day):          # 첫 요청은 7일째에 배달되지 않은 채 만료
        watchdog.prune(conn, now)
        with conn:
            autonomy.remind(conn, now)
        told.append([mid for mid, body in _report_requests(conn) if WORK in body])
    assert [len(t) for t in told] == [1, 1, 2] and sent == []
    with conn:
        mailbox.mark_delivered(conn, [next(m for m in told[2] if m not in told[1])], "disp", "hook-inject", T0 + 8 * day)
    watchdog.prune(conn, T0 + 8 * day)
    assert not conn.execute("SELECT 1 FROM watchdog WHERE kind = ?", (failover.CLOSED_TAB,)).fetchone()


def test_reopened_tab_is_not_reported_as_closed(env, said, monkeypatch):
    from stoner import autonomy
    conn, live, sent = _close_with_reports(env, monkeypatch)
    closed = T0 + WAIT
    failover.close_done(conn, object(), closed + MIN, live, log=lambda *_: None)     # 닫은 직후에는 아직 끝나는 중일 수 있음
    assert failover.untold_tabs(conn, closed + MIN) == [WORK]
    del live.pids[WORK]
    failover.close_done(conn, object(), closed + 10 * MIN, live, log=lambda *_: None)
    assert failover.untold_tabs(conn, closed + 10 * MIN) == [WORK]
    live.pids[WORK] = 8                                                              # claude --resume
    failover.close_done(conn, object(), closed + 11 * MIN, live, log=lambda *_: None)
    with conn:
        autonomy.remind(conn, T0 + 3 * 3600)
    assert all(WORK not in body for _, body in _report_requests(conn)) and sent == []


@pytest.mark.parametrize("state, told", [("gone", True), ("unknown", True), ("open", False)])
def test_closed_codex_tab_held_by_the_shared_daemon_is_not_taken_as_reopened(env, said, monkeypatch, state, told):
    """공용 데몬은 탭을 닫은 뒤에도 대화를 열고 있음: 프로세스만 보면 다시 연 탭으로 보여, 알리지 않은 채 기록을 지움."""
    from stoner import codextab
    conn, live, sent = _close_with_reports(env, monkeypatch)
    with conn:
        conn.execute("UPDATE agent_session SET agent = 'codex' WHERE session_id = ?", (WORK,))
    live.agents.add("codex")
    monkeypatch.setattr(codextab, "look", lambda conn, sid, looks=None: codextab.Tab(state))
    now = T0 + WAIT + 10 * MIN
    failover.close_done(conn, object(), now, live, log=lambda *_: None)
    assert failover.untold_tabs(conn, now) == ([WORK] if told else []) and sent == []


@pytest.mark.parametrize("outage", ["ends", "permanent"])
def test_closed_tab_is_kept_when_the_channel_fails(env, said, monkeypatch, outage):
    """채널로 보내기가 실패하면 기록을 남겨 간격을 두고 다시 알림. 계속 실패하면 그만 보냄."""
    from stoner.channels import ChannelError
    real = ingress.notify
    conn, live, _ = _close_with_reports(env, monkeypatch)
    monkeypatch.setattr(ingress, "notify", real)
    monkeypatch.setattr(ingress, "default_thread", lambda conn, name: "T1")
    with conn:
        store.set_setting(conn, "autonomy.dispatcher", "normal")
    sent, broken, tries = [], [True], []

    class Channel:
        name = "telegram"

        def reply(self, thread, text, reply_to=None):
            if broken[0]:
                tries.append(1)
                raise ChannelError("down")
            sent.append(text)

    del live.pids[WORK]  # 탭을 닫아 끝난 세션

    def rounds(first, last):
        for n in range(first, last):
            failover.close_done(conn, Channel(), T0 + WAIT + n * MIN, live, log=lambda *_: None)
    if outage == "ends":
        rounds(1, 4)
        assert failover.untold_tabs(conn, T0 + WAIT + 4 * MIN) == [WORK] and tries == [1]
        broken[0] = False
        rounds(4, 10)
        assert len(sent) == 1 and WORK in sent[0] and failover.untold_tabs(conn, T0 + WAIT + 10 * MIN) == []
    else:
        rounds(1, 2000)
        assert len(tries) == failover.TELL_TRIES and sent == []
        assert failover.untold_tabs(conn, T0 + WAIT + 2000 * MIN) == [WORK]  # 정기 보고를 받는 dispatcher 가 생기면 거기에 실림


def test_watchdog_closes_worker_after_idle_threshold_and_logs_its_id(env, said, monkeypatch):
    from types import SimpleNamespace

    from stoner import channels, failover
    conn = env["conn"]
    _, live = work(conn)
    monkeypatch.setattr(agents, "live_sessions", lambda: live)
    monkeypatch.setattr(channels, "get", lambda *_: None)
    clock = SimpleNamespace(time=lambda: T0 + WAIT - MIN)
    monkeypatch.setattr(failover, "time", clock)
    logs = []

    assert failover.run("telegram", log=logs.append) == 0
    assert env["closed"] == [] and tabs.kind_of(conn, WORK) == ("work", False)
    clock.time = lambda: T0 + WAIT
    assert failover.run("telegram", log=logs.append) == 0
    assert env["closed"] == ["surf-7"] and tabs.kind_of(conn, WORK) == ("work", True)
    assert f"worker-close {WORK}" in logs
    clock.time = lambda: T0 + WAIT + MIN
    assert failover.run("telegram", log=logs.append) == 0
    assert env["closed"] == ["surf-7"] and logs.count(f"worker-close {WORK}") == 1


def test_watchdog_restricts_cmux_but_explicit_close_still_works(env, said, monkeypatch):
    conn = env["conn"]
    _, live = work(conn)
    calls = []

    def close(term, *, workspaces=None):
        calls.append(workspaces)
        return workspaces is None

    monkeypatch.setattr(remote, "close", close)
    assert tabs.close_done(conn, T0 + WAIT, WAIT, live) == []
    assert calls == [{"stoner-running", "stoner-idle", "stoner-wait", "stoner-goal"}]
    assert tabs.close(conn, WORK, T0 + WAIT, live)[0]
    assert calls[-1] is None


# ---------- 끝난 탭 판정 (close --stale · top 웹 '끝난 탭') ----------

def _handed(conn, sid, pid, live, state="completed"):
    """사용자가 연 세션(stoner 가 띄운 기록 없음)에 dispatcher 가 일을 넘기고 그 일이 끝남."""
    session(conn, sid)
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value=sid, body="일", now=T0)
        mailbox.mark_delivered(conn, [mid], sid, "hook-inject", T0)
        mailbox.ack(conn, mid, sid, T0, state)
    live.pids[sid] = pid


def test_done_tabs_reports_each_finished_tab_without_closing(env, said, monkeypatch, capsys):
    import sys
    from stoner import waittab
    conn = env["conn"]
    _, live = work(conn)
    _handed(conn, "mine-0001", 9, live)  # 사용자가 연 세션: 기준은 통과해도 자동으로는 안 닫음
    _handed(conn, "busy-0001", 11, live)  # 작업 중 화면
    env["screens"]["surf-11"] = "✻ Thinking… (esc to interrupt)"
    _handed(conn, "wait-0001", 12, live)  # 확인 창 대기: 완료 레인이 아니라 목록에 안 나옴
    waittab.mark(conn, "wait-0001", "permission", T0, move=False)
    monkeypatch.setattr(agents, "live_sessions", lambda: live)
    monkeypatch.setattr(remote, "_cmux_close_args", lambda sid, allowed: None if sid == "surf-13" else ["close-surface"])
    _handed(conn, "home-0001", 13, live)  # 개인 작업 공간 탭: 레인 밖이라 안 닫음
    monkeypatch.setattr(tabs, "_background", lambda term: term.id != "surf-9" or env.get("mine_hidden", True))
    now = T0 + WAIT
    found = {x["session"]: x for x in tabs.done_tabs(conn, now, live)}
    assert set(found) == {WORK, "mine-0001", "busy-0001", "home-0001"}
    assert not found["home-0001"]["ok"] and "작업 공간 밖" in found["home-0001"]["reason"]
    assert found[WORK]["ok"] and not found[WORK]["manual"] and found[WORK]["reason"] is None
    assert found["mine-0001"]["ok"] and found["mine-0001"]["manual"]
    assert not found["busy-0001"]["ok"] and found["busy-0001"]["reason"] == "작업 중"
    env["mine_hidden"] = False  # 지금 보고 있는 탭은 닫을 수 있음으로 안 셈
    mine = next(x for x in tabs.done_tabs(conn, now, live) if x["session"] == "mine-0001")
    assert not mine["ok"] and "보고 있는" in mine["reason"]
    monkeypatch.setattr(sys, "argv", ["stoner", "close", "--stale"])
    monkeypatch.setattr(tabs, "done_tabs", lambda conn, now, **_: list(found.values()))
    cli.main()
    out = capsys.readouterr().out
    assert f"닫기: stoner close {WORK[:8]}" in out and "아직 안 닫음" in out and "busy-000" in out and "작업 중" in out and "top 웹" in out
    assert env["closed"] == []


def test_close_finished_closes_a_user_tab_only_when_finished(env, said):
    from stoner import waittab
    conn = env["conn"]
    _, live = work(conn)
    _handed(conn, "mine-0001", 9, live)
    now = T0 + WAIT
    assert tabs.close_done(conn, now, WAIT, live) == [WORK]  # 자동 닫기는 띄운 세션만
    assert env["closed"] == ["surf-7"]
    waittab.mark(conn, "mine-0001", "permission", now, move=False)
    ok, text = tabs.close_finished(conn, "mine-0001", now, live)
    assert not ok and "끝난 탭이 아님" in text
    waittab.clear(conn, "mine-0001", now)
    said["value"] = "push·PR 은 허용해 주면 진행"
    ok, text = tabs.close_finished(conn, "mine-0001", now + WAIT, live)
    assert not ok and "질문" in text
    said["value"] = "끝."
    ok, text = tabs.close_finished(conn, "mine-0001", now + WAIT, live)
    assert ok and env["closed"] == ["surf-7", "surf-9"]


def test_unfinished_user_tab_is_never_closed_explicitly(env, said):
    conn = env["conn"]
    _, live = work(conn)
    _handed(conn, "mine-0001", 9, live, state="accepted")
    ok, text = tabs.close_finished(conn, "mine-0001", T0 + WAIT, live)
    assert not ok and env["closed"] == []


def test_herdr_private_watchdog(env, said, monkeypatch):
    conn = env["conn"]
    _, live = work(conn)
    monkeypatch.setattr(adapters, "terminal_of", lambda *a: adapters.Term("herdr", "p"))
    monkeypatch.setattr(remote, "close", lambda term, *, workspaces=None: workspaces is None)
    assert not tabs.close_done(conn, T0 + WAIT, WAIT, live)
    assert tabs.close(conn, WORK, T0 + WAIT, live)[0]
