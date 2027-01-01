"""무응답 세션 감시 (docs/spec/watchdog-v1.md)."""
import json
import os
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path
from threading import Event, Thread

import pytest

from stoner import adapters, agents, health, hook, ingress, mailbox, store, watchdog


@pytest.fixture
def calls(monkeypatch):
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    calls = {"cmux": [], "paste": [], "unhibernate": [], "screen": None, "surface": None}
    monkeypatch.setattr(adapters, "cmux_message", lambda s, text: calls["cmux"].append((s, text)) or True)
    monkeypatch.setattr(adapters, "cmux_locate", lambda s: {"window": "w", "workspace": "ws", "title": ""})
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {})
    monkeypatch.setattr(watchdog, "cmux_paste", lambda s, text: calls["paste"].append(s) or True)
    monkeypatch.setattr(watchdog, "cmux_unhibernate", lambda s: calls["unhibernate"].append(s) or True)
    monkeypatch.setattr(watchdog, "screen", lambda s: calls["screen"])
    monkeypatch.setattr(watchdog, "locate_surface", lambda s, **_: calls["surface"])
    calls.update({"orca": None, "orca_screen": "", "orca_typed": []})
    monkeypatch.setattr(watchdog, "orca_term", lambda s: calls["orca"] and adapters.Term("orca", calls["orca"]))
    monkeypatch.setattr(watchdog, "orca_screen", lambda term: calls["orca_screen"])
    monkeypatch.setattr(watchdog, "orca_type", lambda term, text: calls["orca_typed"].append((term.id, text)) or True)
    return calls


@pytest.fixture
def conn(calls):
    return store.connect()


@pytest.mark.parametrize("change", ["completed", "failed", "unrelated", "parallel", "earlier", "other-thread", "guarded", "pending",
                                    "renewed", "protected-during-read", "long-run"])
def test_codex_wait_only_ends_with_matching_command_receipts(conn, change, monkeypatch):
    from stoner import tasks, top_history, waittab

    sid = "01955555-2222-7777-9888-123456789000"
    now = time.time()
    with conn:
        store.insert_session(conn, sid, "codex", None, [], "/work", None, now - 600)
        conn.execute("UPDATE agent_session SET last_prompt_at=?, last_seen_at=? WHERE session_id=?", (now - 300, now, sid))
        tasks.add(conn, "Verify release", now - 200, owner=sid)
        if change == "guarded":
            conn.execute("INSERT INTO session_guard(session_id,peer,since) VALUES(?, 'test',?)", (sid, now))
    for index, command in enumerate(("build", "check")):
        key, at = f"in:{index}", now - 100 + index
        waittab.mark(conn, sid, "permission", at, move=False, tool_use_id=key)
        with conn:
            conn.execute("INSERT INTO codex_pending_command VALUES(?,?,?,?)", (sid, key, command, at))
    path = Path.home() / f".codex/sessions/2026/12/30/rollout-demo-{sid}.jsonl"
    path.parent.mkdir(parents=True)
    with path.open("w") as output:
        print(json.dumps({"type": "session_meta", "payload": {"id": sid}}), file=output)
        for command in ("build", "check"):
            if change == "long-run" and command == "check":
                monkeypatch.setattr(top_history, "MAX_BYTES", 256)
                print(json.dumps({"type": "response_item", "output": "..." * 1024}), file=output)
            if command == "build" and change == "parallel":
                continue
            item = {"type": "CommandExecution", "command": ["/bin/zsh", "-lc", "another" if change == "unrelated" else command],
                    "status": change if change in ("failed", "pending") else "completed"}
            record = {"type": "item_completed", "thread_id": "other" if change == "other-thread" else sid, "item": item,
                      "started_at_ms": int((now - (120 if change == "earlier" else 90)) * 1000), "completed_at_ms": int((now - 10) * 1000)}
            print(json.dumps({"type": "event_msg", "payload": record}), file=output)
    assert json.loads(tasks.as_json(conn, now))["counts"]["waiting-user"] == 1
    if change in ("renewed", "protected-during-read"):
        read = top_history.commands_finished

        def concurrent(*args):
            assert read(*args)
            with conn:
                if change == "renewed":
                    conn.execute("UPDATE codex_pending_command SET created_at=? WHERE session_id=? AND tool_key='in:1'", (now, sid))
                else:
                    conn.execute("INSERT INTO session_guard(session_id,peer,since) VALUES(?, 'test',?)", (sid, now))
            return True

        monkeypatch.setattr(top_history, "commands_finished", concurrent)
    watchdog.check(conn, now, live={})
    ended = change in ("completed", "failed", "long-run")
    assert waittab.waiting(conn, sid) is not ended
    counts = json.loads(tasks.as_json(conn, now))["counts"]
    assert (counts["waiting-user"], counts["working"]) == (int(not ended), int(ended))
    assert not conn.execute("SELECT 1 FROM remote_ask WHERE answered_at IS NOT NULL").fetchone()


def session(conn, sid, now=10.0, alive=True, surface=None, title=None):
    hook.handle("claude", {"session_id": sid, "hook_event_name": "SessionStart", "cwd": "/tmp"}, now)
    with conn:
        conn.execute("UPDATE agent_session SET pid = ?, cmux_surface = ?, title = ?, last_seen_at = ? "
                     "WHERE session_id = ?", (os.getpid() if alive else None, surface, title, now, sid))
        if not alive:
            conn.execute("UPDATE agent_session SET ended_at = ? WHERE session_id = ?", (now, sid))


def send(conn, to, now, sender="disp", kind="handoff"):
    with conn:
        return mailbox.send(conn, kind=kind, sender=sender, to_type="session", to_value=to, body="일해 줘", now=now,
                            priority="wake")


def check(conn, now):
    return watchdog.check(conn, now)


def test_check_reuses_surface_lookups_only_within_one_round(monkeypatch):
    pids = {"s1": 101, "s2": 102}
    tree_calls, tty_calls, screen_calls, notices = [], [], [], []
    live = agents.LiveSessions(pids, {"claude"})

    def surfaces():
        tree_calls.append(True)
        return [{"tty": f"tty{pid}", "id": sid} for sid, pid in pids.items()]

    monkeypatch.setattr(watchdog, "cmux_surfaces", surfaces)
    monkeypatch.setattr(watchdog, "tty_of", lambda pid: tty_calls.append(pid) or f"tty{pid}")
    monkeypatch.setattr(watchdog, "screen", lambda surface: screen_calls.append(surface) or "❯ ")
    monkeypatch.setattr(adapters, "cmux_message", lambda surface, _: notices.append(surface) or True)
    monkeypatch.setattr(watchdog, "cmux_paste", lambda *_: True)
    conn = store.connect()
    for sid, pid in pids.items():
        with conn:
            store.insert_session(conn, sid, "claude", None, "cmux", "/tmp", pid, 10.0)
        send(conn, sid, 100.0)

    for now in (105.0, 110.0):
        assert watchdog.check(conn, now, live=live) == []

    assert len(tree_calls) == 2
    assert tty_calls == [101, 102, 101, 102]
    assert screen_calls == notices == ["s1", "s2", "s1", "s2"]


@pytest.mark.parametrize("scr, notified", [
    ("✻ Baking… (1h 3m 59s · ↓ 121k tokens)\n  esc to interrupt", []),
    ("✻ Baked for 5s · done\n❯ ", ["SURF"]),
])
def test_tab_started_by_command_has_no_tty_but_is_still_read_and_woken(monkeypatch, scr, notified):
    """stoner 가 띄운 탭은 cmux 목록에 tty 가 없음 (2026-12-24: 11개 세션 모두 못 찾아, 1분 넘게 도는 도구를 '쉬는 중' 으로
    세 번 잘못 알리고 정말 쉬는 세션은 못 깨웠음)."""
    notices = []
    monkeypatch.setattr(watchdog, "cmux_surfaces", lambda: [{"tty": None, "id": "SURF"}, {"tty": "ttys009", "id": "SHELL"}])
    monkeypatch.setattr(watchdog, "tty_of", lambda pid: "ttys001")
    monkeypatch.setattr(adapters, "_process_env", lambda pid: {"CMUX_SURFACE_ID": "SURF"})
    monkeypatch.setattr(adapters, "_started_by_cmux", lambda pid: True)
    monkeypatch.setattr(watchdog, "screen", lambda surface: scr if surface == "SURF" else None)
    monkeypatch.setattr(adapters, "cmux_message", lambda surface, _: notices.append(surface) or True)
    monkeypatch.setattr(watchdog, "cmux_paste", lambda *_: True)
    conn = store.connect()
    with conn:
        store.insert_session(conn, "s1", "claude", None, "cmux", "/tmp", 101, 10.0)
    send(conn, "s1", 100.0)
    watchdog.check(conn, 105.0, live=agents.LiveSessions({"s1": 101}, {"claude"}))
    assert notices == notified


@pytest.mark.parametrize("tabs, env, found", [
    ([{"tty": "ttys001", "id": "MINE"}, {"tty": None, "id": "ENV"}], "ENV", "MINE"),       # tty 가 먼저
    ([{"tty": "ttys009", "id": "ENV"}], "ENV", None),                                       # 물려받은 바깥 셸 탭
    ([{"tty": "ttys001", "id": "A"}, {"tty": "ttys001", "id": "B"}, {"tty": None, "id": "ENV"}], "ENV", None),  # 못 고르면 모름
    ([{"tty": None, "id": "OTHER"}], "ENV", None),                                          # 닫힌 탭
])
def test_tab_lookup_trusts_the_environment_only_without_a_tty_match(monkeypatch, tabs, env, found):
    monkeypatch.setattr(watchdog, "tty_of", lambda pid: "ttys001")
    monkeypatch.setattr(adapters, "_process_env", lambda pid: {"CMUX_SURFACE_ID": env})
    monkeypatch.setattr(adapters, "_started_by_cmux", lambda pid: True)
    s = watchdog.Session("s1", "claude", 101, None, "제목", 0.0, None, None, None, None)
    assert watchdog.locate_surface(s, surfaces=lambda: tabs) == found


CMUX_APP = "/Applications/cmux.app/Contents/MacOS/cmux"


@pytest.mark.parametrize("procs, found", [
    ({101: (90, "ttys001", "claude"), 90: (80, "ttys001", "-/bin/zsh"), 80: (70, "ttys001", "login"), 70: (1, "??", CMUX_APP)}, "ENV"),
    # 그 탭 안의 tmux 에서 뜬 다른 세션: 환경값은 물려받지만 터미널은 tmux 서버의 것
    ({101: (90, "ttys007", "claude"), 90: (60, "ttys007", "zsh"), 60: (1, "??", "tmux")}, None),
    # 그 탭 안에서 다른 pty 로 띄운 세션 (script 등): 조상에 바깥 탭의 tty 가 먼저 나옴
    ({101: (90, "ttys007", "claude"), 90: (80, "ttys001", "script"), 80: (70, "ttys001", "zsh"), 70: (1, "??", CMUX_APP)}, None),
    ({}, None),  # 확인하지 못하면 모름
])
def test_inherited_tab_id_is_not_used_to_type_into_another_sessions_tab(monkeypatch, procs, found):
    def ps(cmd, timeout=None, **_):
        assert cmd[0] == "ps"
        row = procs.get(int(cmd[-1]))
        return f"{row[0]:>5} {row[1]:<8} {row[2]}\n" if row else None
    monkeypatch.setattr(watchdog, "tty_of", lambda pid: "ttys007")
    monkeypatch.setattr(adapters, "_process_env", lambda pid: {"CMUX_SURFACE_ID": "ENV"})
    monkeypatch.setattr(adapters, "run", ps)
    s = watchdog.Session("s1", "claude", 101, None, "제목", 0.0, None, None, None, None)
    assert watchdog.locate_surface(s, surfaces=lambda: [{"tty": None, "id": "ENV"}]) == found


@pytest.mark.parametrize("status, attempts", [("idle", 1), ("working", None)])
def test_herdr_idle_is_believed_over_a_turn_without_an_end(conn, calls, monkeypatch, status, attempts):
    """Esc 로 멈춘 턴은 끝 기록이 없음. herdr 가 쉬는 중이라고 하면 10분을 기다리지 않음."""
    session(conn, "s1")
    with conn:
        conn.execute("UPDATE agent_session SET last_prompt_at = 90, turn_ended_at = 50, last_seen_at = 95 WHERE session_id = 's1'")
    monkeypatch.setattr(store, "session_in_herdr", lambda *_: True)
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {"s1": {"agent_status": status, "pane_id": "p"}})
    send(conn, "s1", 100.0)
    check(conn, 200.0)
    row = conn.execute("SELECT attempts FROM watchdog WHERE kind = 'wake' AND ref = 's1'").fetchone()
    assert (row[0] if row else None) == attempts


@pytest.mark.parametrize("status", ["idle", "done", "draft", "typing", "working", "blocked", None])
def test_claude_herdr_watchdog_never_submits_composer(conn, calls, monkeypatch, status):
    session(conn, "s1")
    with conn:
        store.set_terminal_env(conn, "s1", ["herdr"], None)
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {"s1": {"agent_status": status, "pane_id": "p"}})
    monkeypatch.setattr(watchdog, "run", lambda *a, **kw: pytest.fail("unexpected terminal input"))
    mid = send(conn, "s1", 100)
    check(conn, 105)
    assert not calls["paste"]
    assert [m.id for m in mailbox.pending_for(conn, "s1", 106)] == [mid]


@pytest.mark.parametrize("agent", ["claude", "codex"])
@pytest.mark.parametrize("state", ["draft", "typing", "dialog", "running", "unknown", None, "empty"])
def test_direct_cmux_nudge_only_submits_to_confirmed_empty_composer(monkeypatch, agent, state):
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "/cmux")
    monkeypatch.setattr(adapters, "cmux_message", lambda *_: True)
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {})
    monkeypatch.setattr(adapters, "cmux_surface_of", lambda pid: "surface" if pid == 44 else None)
    monkeypatch.setattr(ingress, "_viewer_pids", lambda *_: [44])
    monkeypatch.setattr(watchdog, "screen", lambda *_: "› ")
    writes = []

    def command(args, **kwargs):
        if args[1:3] == ["rpc", "surface.input_state"]:
            if state is None:
                return None
            return json.dumps({"surface_id": "surface", "terminal": True, "agent": True,
                               "state": "empty" if state == "running" else state, "blocks_typing": False,
                               "lifecycle": "running" if state == "running" else "idle"})
        writes.append(args)
        return "ok"

    monkeypatch.setattr(watchdog, "run", command)
    with closing(store.connect()) as db, db:
        store.insert_session(db, "test", agent, "1", "", "/tmp", 44 if agent == "codex" else None, 20.0)
        outcome = ingress.nudge(db, "test", 1)
    assert (outcome == "cmux-input") == (state == "empty")
    assert len(writes) == int(state == "empty")


def test_open_turn_with_an_unreadable_screen_is_working_until_the_stuck_limit(conn, calls):
    """화면을 못 읽는 세션(데스크톱 앱 등)의 긴 도구: 10분까지 기다리고, 그 뒤에도 '쉬는 중' 이라고 단정하지 않음."""
    session(conn, "disp")
    session(conn, "s1")
    ingress.assign(conn, "disp", 10.0)
    with conn:
        conn.execute("UPDATE agent_session SET last_prompt_at = 90, turn_ended_at = 50, last_seen_at = 95 WHERE session_id = 's1'")
    send(conn, "s1", 100.0)
    for now in (200.0, 400.0, 690.0):
        assert check(conn, now) == []
    assert conn.execute("SELECT COUNT(*) FROM watchdog").fetchone()[0] == 0
    texts = []
    for now in (700.0, 706.0, 720.0, 1100.0):
        texts += [a.text for a in check(conn, now)]
    texts += [r[0] for r in conn.execute("SELECT body FROM message WHERE sender = 'stoner'")]
    assert sum("턴이 끝났다는 기록 없음" in x for x in texts) >= 2  # dispatcher 에 깨워 달라는 글과 사용자 알림 모두
    assert not any("쉬는 중" in x for x in texts)


def test_ended_turn_with_an_unreadable_screen_is_still_idle(conn, calls):
    session(conn, "s1")
    with conn:
        conn.execute("UPDATE agent_session SET last_prompt_at = 50, turn_ended_at = 90, last_seen_at = 90 WHERE session_id = 's1'")
    send(conn, "s1", 100.0)
    check(conn, 200.0)
    assert conn.execute("SELECT attempts FROM watchdog WHERE kind = 'wake' AND ref = 's1'").fetchone() == (1,)


def test_waiter_clears_its_mark_when_time_runs_out(conn):
    session(conn, "s1")
    assert adapters.wait_and_wake("s1", timeout_sec=adapters.WAIT_MARGIN_SEC, poll=0.01) == 0
    assert conn.execute("SELECT waiter_token, waiter_until FROM agent_session WHERE session_id = 's1'").fetchone() \
        == (None, None)


def test_waiter_keeps_a_newer_waiters_mark(conn, monkeypatch):
    session(conn, "s1")
    sleeps = []

    def newer_waiter(_):  # 첫 확인 뒤 새 대기자가 표시를 바꿈 → 옛 대기자는 그 표시를 지우면 안 됨
        sleeps.append(1)
        with conn:
            conn.execute("UPDATE agent_session SET waiter_token = 'newer', waiter_until = 1e12 WHERE session_id = 's1'")

    monkeypatch.setattr(adapters.time, "sleep", newer_waiter)
    assert adapters.wait_and_wake("s1", timeout_sec=3600, poll=0.01) == 0
    assert sleeps == [1]
    assert conn.execute("SELECT waiter_token FROM agent_session WHERE session_id = 's1'").fetchone()[0] == "newer"


def test_idle_session_without_waiter_is_woken_twice_then_alerted_once(conn, calls):
    with conn:  # 터미널 입력을 끈 사용자: 알림에 다시 켜는 방법 안내
        store.set_setting(conn, watchdog.WAKE_TERMINAL, "off")
    session(conn, "disp")
    session(conn, "s1", surface="SURF", title="Airflow PR")
    calls["surface"] = "SURF"
    mid = send(conn, "s1", 100.0)
    assert check(conn, 104.0) == []                      # 5초 전: 대기자가 가져갈 시간
    assert check(conn, 105.0) == [] and len(calls["cmux"]) == 1
    assert calls["cmux"][0][0] == "SURF" and "stoner inbox" in calls["cmux"][0][1]
    assert "일해 줘" not in calls["cmux"][0][1]       # 본문은 넣지 않음
    assert check(conn, 108.0) == [] and len(calls["cmux"]) == 1
    assert check(conn, 110.0) == [] and len(calls["cmux"]) == 2
    assert check(conn, 119.0) == []
    (alert,) = check(conn, 120.0)
    assert alert.message_id == mid
    assert "Airflow PR (s1)" in alert.text and "쉬는 중이고 자동으로 못 깨움" in alert.text and f"#{mid}" in alert.text
    assert "wake_terminal on (꺼 둔 자동 입력 다시 켜기)" in alert.text and calls["paste"] == []
    told = conn.execute("SELECT kind, sender, priority, body FROM message WHERE to_value = 'disp'").fetchall()
    assert len(told) == 1 and told[0][:3] == ("event", "stoner", "normal") and "세션 무응답" in told[0][3]
    assert check(conn, 200.0) == [] and len(calls["cmux"]) == 2  # 한 번만
    with conn:
        mailbox.mark_delivered(conn, [mid], "s1", "hook-inject", 210.0)
    (back,) = check(conn, 211.0)
    assert "✅ Airflow PR (s1)" in back.text
    assert conn.execute("SELECT COUNT(*) FROM watchdog").fetchone()[0] == 0


def test_busy_session_is_not_judged(conn, calls, monkeypatch):
    session(conn, "s1", surface="SURF")
    calls["surface"] = "SURF"
    send(conn, "s1", 100.0)
    with conn:
        conn.execute("UPDATE agent_session SET last_seen_at = 98 WHERE session_id = 's1'")
    with monkeypatch.context() as mp:
        mp.setattr(watchdog, "locate_surface", lambda *a, **kw: pytest.fail("recent hook activity already indicates busy"))
        assert check(conn, 130.0) == [] and calls["cmux"] == []
    calls["screen"] = "✻ Thinking… (esc to interrupt)"
    assert check(conn, 300.0) == [] and calls["cmux"] == []  # 오래 생각 중이어도 화면이 작업 중
    calls["screen"] = "❯ "
    check(conn, 301.0)
    assert len(calls["cmux"]) == 1


@pytest.mark.parametrize("case", [
    "accepted", "draft", "dialog", "approval", "busy", "no_composer", "prompt_race", "disabled",
    "unsupported", "unknown", "screen_unavailable", "wrong_state_surface", "stale_pid", "foreground_unknown",
    "background", "other_uid", "owner_changed", "paste_failed",
    "surface_changed", "input_changed", "draft_race", "partial", "queued", "timeout", "contended_timeout",
    "next_message", "later_handoff",
])
def test_idle_codex_handoff_uses_guarded_cmux_wake(conn, calls, monkeypatch, case):
    from stoner import waittab

    now = 100.0
    sid = "codex-worker"
    with conn:
        store.insert_session(conn, sid, "codex", None, "cmux", "/tmp", os.getpid(), now - 2)
        adapters.codex_wait(conn, sid, now - 1)
    monkeypatch.setattr(watchdog, "tty_of", lambda _: "ttys001")
    pid = os.getpid()
    clock = [now]
    queue, legacy_pastes, pastes = [], [], []
    monkeypatch.setattr(watchdog, "cmux_surfaces", lambda: [
        {"id": "OTHER-CODEX" if case == "stale_pid" else "CHANGED" if case == "surface_changed"
         and input_checked else "VERIFIED", "tty": "ttys001"},
    ])
    monkeypatch.setattr(watchdog.time, "time", lambda: clock[0])
    monkeypatch.setattr(agents, "_codex_live", lambda: {sid: pid + (case == "owner_changed" and bool(input_checked))})
    monkeypatch.setattr(watchdog, "start_id", lambda _: "process-start", raising=False)
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "fake-cmux")
    monkeypatch.setattr(adapters, "codex_queue", lambda *args: queue.append(args) or True)
    calls["screen"] = {
        "busy": "› Give Codex a task\n  esc to interrupt",
        "no_composer": "shell $",
        "screen_unavailable": None,
    }.get(case, "› Give Codex a task\n  ? for shortcuts")
    if case == "approval":
        waittab.mark(conn, sid, "permission", now, move=False)
    if case == "disabled":
        with conn:
            store.set_setting(conn, watchdog.WAKE_TERMINAL, "off")
    if case == "prompt_race":
        def screen(_):
            with conn:
                adapters.stop_waiter(conn, sid)
            return calls["screen"]

        monkeypatch.setattr(watchdog, "screen", screen)
    monkeypatch.setattr(watchdog, "cmux_paste", lambda *args: legacy_pastes.append(args) or case in (
        "accepted", "partial", "queued", "stale_pid", "foreground_unknown", "owner_changed", "surface_changed",
        "unsupported", "unknown"))

    input_checked = []

    def command(args, **_):
        if args[0] == "/bin/ps":
            if case == "foreground_unknown":
                return None
            return f"{os.geteuid() + (case == 'other_uid')} 42 {42 + (case == 'background')} ttys001\n"
        assert args[1:3] == ["rpc", "surface.input_state"]
        target = json.loads(args[3])["surface_id"]
        input_checked.append(target)
        if case == "unsupported":
            return None
        draft = clock[0] <= 110 and (case == "draft" or case == "input_changed" and len(input_checked) % 2 == 0)
        state = "unknown" if case == "unknown" else "draft" if draft else "dialog" if case == "dialog" else "empty"
        return json.dumps({"surface_id": "OTHER" if case == "wrong_state_surface" else target,
                           "state": state, "terminal": True, "agent": True,
                           "blocks_typing": state == "draft"})

    def hold_write_lock():
        with closing(sqlite3.connect(store.db_path(), timeout=0)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            lock_acquired.set()
            if updating.wait(2):
                time.sleep(0.25)

    if case == "contended_timeout":
        health.record_wake(conn, "earlier", "codex", ["codex-queue"], "delivered", None, 1, source="fixture")
        health.record_wake(conn, "success", "codex", ["codex-queue"], "delivered", None, 90, source="fixture")
        lock_acquired, updating = Event(), Event()
        writer = Thread(target=hold_write_lock)

        def trace(statement):
            if statement.startswith("UPDATE watchdog SET attempts"):
                updating.set()

        conn.set_trace_callback(trace)

    def paste(args, **_):
        assert args[:6] == ["fake-cmux", "--json", "--id-format", "uuids", "paste", "--surface"]
        assert args[6] == "VERIFIED" and args[7:9] == ["--submit", "--"]
        pastes.append((clock[0], args[-1]))
        if case == "draft_race" and clock[0] <= 110:
            return subprocess.CompletedProcess(args, 1, "", "holds text someone is typing, so nothing was sent")
        if case == "contended_timeout":
            writer.start()
            assert lock_acquired.wait(2), "SQLite writer did not acquire the lock after paste reservation"
        if case in ("timeout", "contended_timeout"):
            raise subprocess.TimeoutExpired(args, 10)
        if case == "paste_failed":
            raise OSError("cmux disappeared")
        partial = case in ("partial", "later_handoff")
        payload = {"surface_id": args[6], "delivery": "queued" if case == "queued" else "delivered",
                   "submitted": not partial}
        return subprocess.CompletedProcess(args, 0, json.dumps(payload), "submit warning" if partial else "")

    monkeypatch.setattr(watchdog, "run", command)
    monkeypatch.setattr(watchdog, "subprocess", type("Process", (), {
        "run": staticmethod(paste), "TimeoutExpired": subprocess.TimeoutExpired,
    }), raising=False)
    mid = send(conn, sid, now)
    live = agents.LiveSessions({sid: pid + (case == "stale_pid")}, {"codex"})

    adapters.push(conn, now, {})
    if case == "disabled":
        assert len(queue) == 1 and not pastes
        assert not watchdog.undelivered(conn, now)
        return
    assert not queue
    assert watchdog.undelivered(conn, now) == {sid: [(mid, now)]}
    clock[0] = now + 5
    assert watchdog.check(conn, clock[0], live=live) == []
    assert not legacy_pastes
    assert watchdog.undelivered(conn, clock[0])
    if case == "contended_timeout":
        conn.set_trace_callback(None)
        writer.join(timeout=2)
        assert not writer.is_alive()
        assert watchdog.codex_cmux_write_pending(conn, sid, [mid])
        assert [alert.message_id for alert in watchdog.check(conn, 120, live=live)] == [mid]
        assert not watchdog.check(conn, 135, live=live)
        assert len(pastes) == 1 and not queue
        wake_health = health.build(conn, 50, 200, "fixture", 135)["wake"]
        assert wake_health["coverage"] == "full"
        assert (wake_health["failed"], wake_health["attempts"], wake_health["failure_rate"]) == (1, 2, 0.5)
        assert wake_health["failed_by_engine"] == {"codex": {"paste_timeout": 1}}
        ids = conn.execute("SELECT json_extract(payload, '$.id') FROM event_log WHERE kind = ? "
                           "AND json_extract(payload, '$.session') = ?", (health.WAKE_ATTEMPT, sid)).fetchall()
        assert ids == [(f"{sid}@105.0",)]
        return

    wake_health = health.build(conn, 0, 200, "fixture", 110)["wake"]
    if case in ("approval", "busy", "no_composer", "prompt_race", "unsupported", "unknown", "screen_unavailable",
                "wrong_state_surface", "stale_pid", "foreground_unknown", "background", "other_uid",
                "owner_changed", "surface_changed"):
        assert not pastes
        events = conn.execute("SELECT payload FROM event_log WHERE kind = ?", (health.WAKE_ATTEMPT,)).fetchall()
        event, = [json.loads(payload) for (payload,) in events]
        expected = {
            "approval": ("deferred", "dialog"),
            "busy": ("deferred", "busy"),
            "prompt_race": ("deferred", "session_changed"),
            "stale_pid": ("deferred", "pid_mismatch"),
            "foreground_unknown": ("deferred", "pid_mismatch"),
            "background": ("deferred", "pid_mismatch"),
            "other_uid": ("deferred", "pid_mismatch"),
            "owner_changed": ("deferred", "pid_mismatch"),
            "surface_changed": ("deferred", "pid_mismatch"),
        }
        assert (event["outcome"], event["reason"]) == expected.get(case, ("deferred", "state_unknown"))
        assert (wake_health["attempts"], wake_health["failed"], wake_health["deferred"]) == (0, 0, 1)
        assert wake_health["failure_rate"] is None
        if case not in ("approval", "busy", "prompt_race"):
            clock[0] = 120
            assert watchdog.check(conn, clock[0], live=live)
        return

    if case == "dialog":
        watchdog.check(conn, 110, live=live)
        events = conn.execute("SELECT payload FROM event_log WHERE kind = ?", (health.WAKE_ATTEMPT,)).fetchall()
        event, = [json.loads(payload) for (payload,) in events]
        assert (event["outcome"], event["reason"]) == ("deferred", "dialog")
        assert not pastes
        return

    if case in ("draft", "input_changed", "draft_race"):
        for tick in (110, 120, 160, 300):
            clock[0] = tick
            watchdog.check(conn, tick, live=live)
            if tick == 110:
                assert conn.execute("SELECT attempts FROM watchdog WHERE kind = 'wake' AND ref = ?",
                                    (sid,)).fetchone() == (0,)
        assert [tick for tick, _ in pastes] == ([105, 110, 120] if case == "draft_race" else [120])
        events = conn.execute("SELECT payload FROM event_log WHERE kind = ? ORDER BY id", (health.WAKE_ATTEMPT,)).fetchall()
        deferred, delivered = [json.loads(payload) for (payload,) in events]
        assert (deferred["outcome"], deferred["reason"]) == ("deferred", "draft")
        assert deferred["transport"] == (["cmux-input-state", "cmux-paste"] if case == "draft_race"
                                         else ["cmux-input-state"])
        assert delivered["outcome"] == "delivered"
        return

    assert len(pastes) == 1
    assert "stoner inbox" in pastes[0][1] and "일해 줘" not in pastes[0][1]
    payload, = conn.execute("SELECT payload FROM event_log WHERE kind = ?", (health.WAKE_ATTEMPT,)).fetchone()
    event = json.loads(payload)
    assert event["transport"] == ["cmux-input-state", "cmux-paste"]
    assert event["engine"] == "codex"
    assert event["outcome"] == ("delivered" if case in ("accepted", "next_message") else "failed")
    assert event["reason"] == {
        "partial": "paste_unconfirmed", "later_handoff": "paste_unconfirmed", "queued": "paste_unconfirmed",
        "timeout": "paste_timeout", "paste_failed": "paste_failed",
    }.get(case)
    assert (wake_health["attempts"], wake_health["deferred"]) == (1, 0)
    assert wake_health["failure_rate"] == (0.0 if case in ("accepted", "next_message") else 1.0)

    if case == "paste_failed":
        assert not watchdog.check(conn, 110, live=live)
        assert len(pastes) == 1
        return

    if case == "later_handoff":
        clock[0] = 110
        assert not watchdog.check(conn, clock[0], live=live)
        clock[0] = 120
        assert [alert.message_id for alert in watchdog.check(conn, clock[0], live=live)] == [mid]
        clock[0] = 160
        next_id = send(conn, sid, clock[0])
        alerts = []
        for tick in (160, 165, 175, 200, 300, 320):
            clock[0] = tick
            alerts.extend(watchdog.check(conn, tick, live=live))
        (alert,) = alerts
        assert alert.message_id == next_id and f"#{next_id}" in alert.text and f"#{mid}" not in alert.text
        assert "미확인" in alert.text
        assert len(pastes) == 1 and not queue
        assert watchdog.undelivered(conn, clock[0]) == {sid: [(mid, now), (next_id, 160)]}
    elif case not in ("accepted", "next_message"):
        with conn:
            store.set_setting(conn, watchdog.WAKE_TERMINAL, "off")
        next_id = send(conn, sid, 115)
        clock[0] = 120
        adapters.push(conn, clock[0], {})
        assert watchdog.check(conn, clock[0], live=live)
        clock[0] = 130
        assert [alert.message_id for alert in watchdog.check(conn, clock[0], live=live)] == [next_id]
        clock[0] = 300
        assert not watchdog.check(conn, clock[0], live=live)
        assert len(pastes) == 1 and not queue
    else:
        output = hook.handle("codex", {"session_id": sid, "hook_event_name": "UserPromptSubmit", "cwd": "/tmp"},
                             now + 6)
        assert mid in output
        if case == "next_message":
            with conn:
                adapters.codex_wait(conn, sid, now + 7)
            next_id = send(conn, sid, now + 8)
            clock[0] = now + 13
            assert watchdog.check(conn, clock[0], live=live) == []
            assert len(pastes) == 2
            assert watchdog.undelivered(conn, clock[0]) == {sid: [(next_id, now + 8)]}
            return
        assert watchdog.check(conn, now + 10, live=live) == []
        assert not watchdog.undelivered(conn, now + 10)
        assert len(pastes) == 1


@pytest.mark.parametrize("status", ["idle", "blocked", None])
def test_unclaimed_herdr_handoff_alerts_sender_once_and_stays_available(conn, calls, monkeypatch, status):
    session(conn, "disp")
    sid, pid = "codex-worker", os.getpid()
    with conn:
        store.insert_session(conn, sid, "codex", None, [], "/tmp", pid, 98)
        adapters.codex_wait(conn, sid, 99)
    queued = []
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {sid: {"agent_status": status, "pane_id": "p"}})
    monkeypatch.setattr(adapters, "codex_queue_outcome", lambda *_: queued.append(sid) or "ok")
    monkeypatch.setattr(watchdog, "codex_cmux_surface", lambda *_: "outer")
    monkeypatch.setattr(watchdog, "_wake_codex_cmux", lambda *_: pytest.fail("inherited surface"))
    mid = send(conn, sid, 100)
    live = agents.LiveSessions({sid: pid}, {"codex"})
    for tick in (105, 110, 160, 320):
        watchdog.check(conn, tick, live=live)
    assert queued == ([sid] if status == "idle" else [])
    assert [m.reply_to for m in mailbox.pending_for(conn, "disp", 321)] == [mid]
    assert [m.id for m in mailbox.claim_pending(conn, sid, 322, "hook-inject")] == [mid]
    assert not mailbox.claim_pending(conn, sid, 323, "mcp")


@pytest.mark.parametrize("transport", ["herdr", "orca", "cmux"])
def test_codex_watchdog_queue_failure_never_types_into_herdr(conn, calls, monkeypatch, transport):
    sid = "codex-worker"
    pid = os.getpid()
    with conn:
        store.insert_session(conn, sid, "codex", None, "terminal", "/tmp", pid, 98)
        adapters.codex_wait(conn, sid, 99)
    clock = [100]
    queued, prompted = [], []
    monkeypatch.setattr(watchdog.time, "time", lambda: clock[0])
    monkeypatch.setattr(adapters, "codex_queue", lambda *_: queued.append(clock[0]) or False)
    monkeypatch.setattr(watchdog, "tty_of", lambda _: None)
    if transport == "herdr":
        monkeypatch.setattr(adapters, "herdr_agents", lambda: {sid: {"agent_status": "idle", "pane_id": "pane"}})
        monkeypatch.setattr(adapters, "codex_queue_outcome", lambda *_: queued.append(clock[0]) or "not_run")
        monkeypatch.setattr(watchdog, "run", lambda args, **_: prompted.append((args[:4], clock[0])) or "OK")
    elif transport == "orca":
        calls["orca"] = "TERM"
    else:
        calls["surface"] = "CMUX"
    send(conn, sid, 100)
    for tick in (105, 110, 120, 160, 320):
        clock[0] = tick
        watchdog.check(conn, tick, live=agents.LiveSessions({sid: pid}, {"codex"}))
    assert queued == [105, 110]
    events = conn.execute("SELECT payload FROM event_log WHERE kind = ?", (health.WAKE_ATTEMPT,)).fetchall()
    expected = {"herdr": [], "orca": ["orca-input"], "cmux": ["cmux-message"]}
    assert [json.loads(payload)["transport"] for (payload,) in events] == [["codex-queue", *expected[transport]]] * 2
    assert not calls["paste"]
    if transport == "herdr":
        assert not prompted
        assert not conn.execute("SELECT 1 FROM delivery WHERE session_id=?", (sid,)).fetchone()
    elif transport == "orca":
        assert [terminal for terminal, _ in calls["orca_typed"]] == ["TERM", "TERM"]


@pytest.mark.parametrize("already_recorded", [True, False])
def test_approval_wait_observation_does_not_wait_for_database_writer(conn, already_recorded):
    from stoner import waittab

    live = agents.LiveSessions({"first": os.getpid(), "second": os.getpid()}, {"codex"})
    for sid in live.pids:
        with conn:
            store.insert_session(conn, sid, "codex", None, [], "/tmp", os.getpid(), 90)
            waittab.mark(conn, sid, "permission", 100, move=False)
        send(conn, sid, 100)
    if already_recorded:
        assert not watchdog.check(conn, 105, live=live)

    conn.execute("PRAGMA busy_timeout = 1000")
    statements = []
    with closing(sqlite3.connect(store.db_path(), timeout=0)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        conn.set_trace_callback(statements.append)
        start = time.perf_counter()
        try:
            assert not watchdog.check(conn, 106, live=live)
            elapsed = time.perf_counter() - start
        finally:
            conn.set_trace_callback(None)

    assert elapsed < 0.75, f"watchdog waited {elapsed:.3f}s for telemetry"
    assert conn.execute("PRAGMA busy_timeout").fetchone() == (1000,)
    if already_recorded:
        assert not any("INSERT INTO event_log" in sql for sql in statements)
    assert conn.execute("SELECT COUNT(*) FROM event_log WHERE kind = ?", (health.WAKE_ATTEMPT,)).fetchone() == (
        2 if already_recorded else 0,
    )
    assert not watchdog.check(conn, 107, live=live)
    assert conn.execute("SELECT COUNT(*) FROM event_log WHERE kind = ?", (health.WAKE_ATTEMPT,)).fetchone() == (2,)


@pytest.mark.parametrize("delivered", [False, True])
def test_codex_approval_wait_explains_watchdog_alert(conn, calls, delivered):
    from stoner import waittab

    session(conn, "s1", surface="SURF")
    calls["surface"] = "SURF"
    calls["screen"] = "Would you like to run the following command?\n$ make deploy\n› 1. Yes, proceed\nPress enter to confirm"
    mid = send(conn, "s1", 100.0)
    with conn:
        conn.execute("UPDATE agent_session SET agent = 'codex' WHERE session_id = 's1'")
        if delivered:
            mailbox.mark_delivered(conn, [mid], "s1", "hook-inject", 101.0)
    waittab.mark(conn, "s1", "permission", 105.0, move=False)
    (alert,) = check(conn, 2000.0)
    assert alert.message_id == mid and "Codex 승인 대기" in alert.text and "/pending" in alert.text
    assert calls["cmux"] == [] and calls["paste"] == []
    assert check(conn, 2001.0) == []

    if not delivered:
        waittab.clear(conn, "s1", 2002.0)
        calls["screen"] = "❯ "
        live = agents.LiveSessions({"s1": os.getpid()}, {"codex"})
        assert watchdog.check(conn, 2003.0, live=live) == []
        assert len(calls["cmux"]) == 1
        assert not calls["paste"]


@pytest.mark.parametrize("delivered", [False, True])
def test_codex_running_approved_command_is_not_reported_as_approval_wait(conn, calls, delivered):
    """승인한 긴 명령이 도는 동안 PermissionRequest 대기가 열려 있어도 확인 창이 없으면 '작업 중'으로 알림 (12-16 #13ea34dc)."""
    from stoner import waittab

    session(conn, "s1", surface="SURF")
    calls["surface"] = "SURF"
    calls["screen"] = "• Running make deploy-wait\n\n◦ Working (8m 02s • esc to interrupt)\n› "
    mid = send(conn, "s1", 100.0)
    with conn:
        conn.execute("UPDATE agent_session SET agent = 'codex' WHERE session_id = 's1'")
        if delivered:
            mailbox.mark_delivered(conn, [mid], "s1", "hook-inject", 101.0)
    waittab.mark(conn, "s1", "permission", 95.0, move=False)
    live = agents.LiveSessions({"s1": os.getpid()}, {"codex"})
    (alert,) = watchdog.check(conn, 2000.0, live=live)
    assert alert.message_id == mid and "승인 대기" not in alert.text and "작업 중" in alert.text
    assert not alert.managed_approval
    if not delivered:
        assert "다음 도구 호출 때 받음" in alert.text
    assert calls["cmux"] == [] and calls["paste"] == []
    assert watchdog.check(conn, 2001.0, live=live) == []


def test_live_waiter_gets_a_grace_and_ended_session_is_alerted_at_once(conn):
    session(conn, "s1")
    with conn:
        conn.execute("UPDATE agent_session SET waiter_token = 'abc', waiter_until = 1e12 WHERE session_id = 's1'")
    send(conn, "s1", 100.0)
    assert check(conn, 103.0) == []
    session(conn, "gone", alive=False)
    send(conn, "gone", 100.0)
    alerts = check(conn, 105.0)
    assert len(alerts) == 1 and "세션 종료됨" in alerts[0].text and "claude --resume gone" in alerts[0].text


def test_ended_session_in_cmux_tab_is_unhibernated_first(conn, calls):
    session(conn, "s1", alive=False, surface="SURF")
    send(conn, "s1", 100.0)
    assert check(conn, 105.0) == [] and calls["unhibernate"] == ["SURF"]
    assert calls["cmux"] == []


def test_missing_surface_is_found_by_tty_and_terminal_wake_is_on_by_default(conn, calls):
    session(conn, "s1")
    calls["surface"] = "FOUND"
    send(conn, "s1", 100.0)
    check(conn, 105.0)
    assert conn.execute("SELECT cmux_surface FROM agent_session WHERE session_id = 's1'").fetchone()[0] == "FOUND"
    assert calls["paste"] == ["FOUND"] and calls["cmux"][0][0] == "FOUND"


@pytest.mark.parametrize("value, on", [(None, True), ("", True), ("on", True), ("off", False), ("OFF", False),
                                       ("no", False), ("0", False)])
def test_terminal_wake_is_on_by_default_and_explicit_off_is_kept(conn, value, on):
    if value is not None:
        with conn:
            store.set_setting(conn, watchdog.WAKE_TERMINAL, value)
    assert watchdog.terminal_on(conn) is on


def test_alert_with_default_terminal_wake_does_not_suggest_turning_it_on(conn, calls):
    session(conn, "s1", surface="SURF")
    calls["surface"] = "SURF"
    send(conn, "s1", 100.0)
    for now in (105.0, 110.0):
        check(conn, now)
    assert calls["paste"] == ["SURF", "SURF"]
    (alert,) = check(conn, 120.0)
    assert "wake_terminal" not in alert.text and "다른 세션에 넘기기" in alert.text


def test_orca_session_is_typed_into_only_with_wake_terminal_and_busy_screen_waits(conn, calls):
    """Orca 세션: cmux 알림이 없어 wake_terminal 이 켜졌을 때만 그 터미널에 고정 문구 입력. 화면이 작업 중이면 판정 안 함."""
    with conn:
        store.set_setting(conn, watchdog.WAKE_TERMINAL, "off")
    session(conn, "s1")
    calls["orca"] = "term_a"
    calls["orca_screen"] = "✻ Thinking… (esc to interrupt)"
    send(conn, "s1", 100.0)
    check(conn, 105.0)
    assert calls["orca_typed"] == [] and conn.execute("SELECT COUNT(*) FROM watchdog").fetchone()[0] == 0
    calls["orca_screen"] = "❯ "
    check(conn, 106.0)
    assert calls["orca_typed"] == []                                     # wake_terminal 꺼짐
    with conn:
        store.set_setting(conn, watchdog.WAKE_TERMINAL, "on")
    check(conn, 111.0)
    assert [h for h, _ in calls["orca_typed"]] == ["term_a"] and "stoner inbox" in calls["orca_typed"][0][1]
    assert "Orca 입력" in conn.execute("SELECT tried FROM watchdog").fetchone()[0]


def test_live_session_is_woken_in_tty_tab_not_recorded_surface(conn, calls):
    session(conn, "s1", surface="INHERITED")  # herdr 안 세션 등은 바깥 탭 값을 물려받음
    calls["surface"] = "REAL"
    send(conn, "s1", 100.0)
    check(conn, 105.0)
    assert [s for s, _ in calls["cmux"]] == ["REAL"]
    assert conn.execute("SELECT cmux_surface FROM agent_session WHERE session_id = 's1'").fetchone()[0] == "INHERITED"


def test_settings_change_timing(conn, calls):
    session(conn, "s1", surface="SURF")
    calls["surface"] = "SURF"
    with conn:
        store.set_setting(conn, "watchdog_wake_sec", "1")
        store.set_setting(conn, "watchdog_alert_sec", "2")
    send(conn, "s1", 100.0)
    check(conn, 101.0)
    check(conn, 102.0)
    assert len(calls["cmux"]) == 2
    assert len(check(conn, 104.0)) == 1


def test_delivered_handoff_without_ack_or_reply_is_alerted_once(conn):
    session(conn, "disp")
    session(conn, "s1")
    a, b, c = (send(conn, "s1", 100.0) for _ in range(3))
    with conn:
        mailbox.mark_delivered(conn, [a, b, c], "s1", "hook-inject", 100.0)
        mailbox.ack(conn, b, "s1", 200.0)
        mailbox.send(conn, kind="reply", sender="s1", to_type="session", to_value="disp", body="ok", now=300.0,
                     reply_to=c)
    assert check(conn, 100.0 + 1799) == []
    (alert,) = check(conn, 100.0 + 1800)
    assert f"#{a}" in alert.text and "30분째" in alert.text
    assert check(conn, 5000.0) == []
    with conn:
        store.set_setting(conn, "watchdog_stall_sec", "0")


def _tracked(conn, agent):
    session(conn, "disp")
    with conn:
        ingress.assign(conn, "disp", 10.0)
        store.insert_session(conn, "worker", agent, "1", "", "/tmp", None, 20.0)
        mid = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="worker",
                           body="inspect", now=100.0, sender_verified=True)
        mailbox.mark_delivered(conn, [mid], "worker", "hook-inject", 100.0)
    return mid


def _notices(conn, mid):
    return conn.execute("SELECT to_value, body FROM message WHERE sender='stoner' AND kind='event' "
                        "AND reply_to=? ORDER BY to_value", (mid,)).fetchall()


@pytest.mark.parametrize("agent", ["claude", "codex"])
@pytest.mark.parametrize("state", ["accepted", "working"])
def test_stalled_assignment_notifies_each_side_once_per_gap(conn, agent, state):
    mid = _tracked(conn, agent)
    with conn:
        mailbox.ack(conn, mid, "worker", 200.0, state)
        mailbox.send(conn, kind="event", sender="worker", to_type="session", to_value="disp", body="other", now=1998.0)
        conn.execute("UPDATE agent_session SET last_seen_at=1999 WHERE session_id='worker'")
    assert check(conn, 1999.0) == [] and not _notices(conn, mid)
    for now in (2000.0, 2001.0):
        assert check(conn, now) == []  # internal only
    assert [sid for sid, _ in _notices(conn, mid)] == ["disp", "worker"]
    with conn:
        reply = mailbox.send(conn, kind="reply", sender="worker", to_type="session", to_value="disp",
                             reply_to=mid, body="[progress] tests", now=2100.0)
        mailbox.mark_delivered(conn, [reply], "disp", "hook-inject", 2101.0)
    check(conn, 3899.0)
    assert len(_notices(conn, mid)) == 2
    check(conn, 3900.0)
    assert len(_notices(conn, mid)) == 4
    with conn:
        final = mailbox.send(conn, kind="reply", sender="worker", to_type="session", to_value="disp",
                             reply_to=mid, body="result", now=4000.0)
        mailbox.mark_delivered(conn, [final], "disp", "hook-inject", 4001.0)
        mailbox.ack(conn, mid, "worker", 4002.0, "completed")
    check(conn, 7000.0)
    assert len(_notices(conn, mid)) == 4


@pytest.mark.parametrize("state", ["review", "waiting-user", "waiting-session", "done"])
def test_stall_reminder_leaves_closed_and_waiting_work_alone(conn, state):
    from stoner import tasks
    mid = _tracked(conn, "claude")
    with conn:
        mailbox.ack(conn, mid, "worker", 200.0, "working")
        tasks.update(conn, mid, 300.0, state=state)
    check(conn, 2500.0)
    assert not _notices(conn, mid)


@pytest.mark.parametrize("state", ["accepted", "working"])
def test_explicit_heartbeat_only_postpones_its_own_reminder(conn, monkeypatch, state):
    from stoner import assignment, tasks
    first = _tracked(conn, "codex")
    with conn:
        other = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="worker",
                             body="parallel", now=150.0, sender_verified=True)
        mailbox.mark_delivered(conn, [other], "worker", "hook-inject", 150.0)
        for mid in (first, other):
            mailbox.ack(conn, mid, "worker", 200.0, state)
    monkeypatch.setattr(assignment.time, "time", lambda: 1990.0)
    tasks.heartbeat(conn, first, 1, "worker")
    check(conn, 2001.0)
    assert not _notices(conn, first) and len(_notices(conn, other)) == 2
    check(conn, 3791.0)
    assert len(_notices(conn, first)) == 2


@pytest.mark.parametrize("agent", ["claude", "codex"])
@pytest.mark.parametrize("outcome", ["unrelated", "report", "replaced", "pending"])
def test_goal_report_reminder_requires_current_owner_and_delivery(conn, agent, outcome):
    from stoner import autonomy, goals
    mid = _tracked(conn, agent)
    with conn:
        goals.add(conn, "ship", "finish", "2099-12-31", ["review"], 90.0)
        goals.register_orchestrator(conn, "ship", "worker", 100.0)
        mailbox.ack(conn, mid, "worker", 101.0, "working")
        conn.execute("UPDATE agent_session SET turn_ended_at=110 WHERE session_id='worker'")
        request = mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value="worker",
                               body=autonomy._report_head("goal:ship") + "report", now=200.0)
        if outcome != "pending":
            mailbox.mark_delivered(conn, [request], "worker", "hook-inject", 300.0)
        reply = mailbox.send(conn, kind="reply", sender="worker", to_type="session", to_value="disp",
                             reply_to=mid, body="[정기 보고] done" if outcome == "report" else "other", now=350.0)
        mailbox.mark_delivered(conn, [reply], "disp", "hook-inject", 351.0)
        if outcome == "replaced":
            conn.execute("DELETE FROM session_role WHERE role='goal:ship'")
    for now in (2100.0, 2101.0):
        check(conn, now)
    assert len(_notices(conn, request)) == (2 if outcome == "unrelated" else 0)
    assert not _notices(conn, mid)


def test_listen_sends_one_channel_message_per_round_and_skips_dispatcher(conn, monkeypatch):
    session(conn, "disp")
    with conn:
        ingress.assign(conn, "disp", 50.0)
    session(conn, "gone1", alive=False)
    session(conn, "gone2", alive=False)
    send(conn, "gone1", 100.0)
    send(conn, "gone2", 100.0)
    send(conn, "disp", 100.0, sender="stoner")
    sent = []
    monkeypatch.setattr(ingress, "notify", lambda c, ch, mid, text, log: sent.append(text))
    ingress.watch(conn, None, 105.0, log=lambda *_: None)
    # 살아 있는 dispatcher 가 있으면 채널 대신 dispatcher 에 한 건 (사용자에게 요약해 전함)
    told = [r[0] for r in conn.execute("SELECT body FROM message WHERE sender = 'stoner' AND to_value = 'disp' "
                                       "AND body LIKE '[stoner 알림%'")]
    assert sent == [] and len(told) == 1 and "gone1" in told[0] and "gone2" in told[0] and "(disp)" not in told[0]
    with conn:
        store.set_setting(conn, "remote_via_dispatcher", "off")
        conn.execute("DELETE FROM watchdog")
    ingress.watch(conn, None, 105.0, log=lambda *_: None)
    assert len(sent) == 1 and "gone1" in sent[0] and "gone2" in sent[0] and "(disp)" not in sent[0]


def test_new_message_after_alert_starts_over(conn, calls):
    session(conn, "s1", surface="SURF")
    calls["surface"] = "SURF"
    send(conn, "s1", 100.0)
    for now in (105.0, 110.0):
        check(conn, now)
    assert len(check(conn, 120.0)) == 1 and len(calls["cmux"]) == 2
    assert check(conn, 300.0) == []                        # 같은 메시지로는 다시 안 알림
    send(conn, "s1", 400.0)                                # 옛 메시지가 남은 채로 새 메시지
    check(conn, 400.0)
    assert len(calls["cmux"]) == 3                         # 다시 깨움
    check(conn, 405.0)
    assert len(calls["cmux"]) == 4
    (alert,) = check(conn, 415.0)
    assert "메시지 2건" in alert.text


def check_nd(conn, now):
    """dispatcher(disp) 자신의 미전달 메시지는 판정에서 뺌 (테스트의 disp 는 메시지를 안 가져감)."""
    return watchdog.check(conn, now, exclude=frozenset({"disp"}))


def test_live_claude_session_asks_dispatcher_to_wake_via_app_before_alert(conn, calls):
    """#285: 살아 있는 Claude 세션이 안 가져가면 사용자에게 알리기 전에 dispatcher 에게 앱 세션 메시지로 깨워 달라고 함."""
    session(conn, "disp")
    with conn:
        ingress.assign(conn, "disp", 50.0)
    session(conn, "s1", title="Airflow PR")
    mid = send(conn, "s1", 100.0)
    for now in (105.0, 110.0):
        check_nd(conn, now)
    assert check_nd(conn, 120.0) == []                       # 알리지 않고 dispatcher 에게 부탁
    (ask,) = conn.execute("SELECT kind, priority, body, reply_to FROM message WHERE sender = 'stoner' "
                          "AND to_value = 'disp'").fetchall()
    assert ask[:2] == ("event", "wake") and ask[3] == mid
    assert "앱의 세션 메시지" in ask[2] and "세션 ID: s1" in ask[2] and f"#{mid}" in ask[2]
    assert check_nd(conn, 200.0) == []                       # 기다리는 중, 다시 부탁하지 않음
    assert conn.execute("SELECT COUNT(*) FROM message WHERE sender = 'stoner' AND to_value = 'disp'").fetchone()[0] == 1
    (alert,) = check_nd(conn, 420.0)                         # 300초 지나도 안 가져감 → 사용자에게
    assert "dispatcher 에 앱 깨우기 요청" in alert.text and "Claude 앱 세션 메시지로 깨워 달라고" in alert.text
    assert check_nd(conn, 500.0) == []
    with conn:
        mailbox.mark_delivered(conn, [mid], "s1", "hook-inject", 510.0)
    (back,) = check_nd(conn, 511.0)
    assert "✅" in back.text and conn.execute("SELECT COUNT(*) FROM watchdog WHERE ref = 's1'").fetchone()[0] == 0


def test_app_wake_taken_before_alert_never_alerts(conn, calls):
    session(conn, "disp")
    with conn:
        ingress.assign(conn, "disp", 50.0)
    session(conn, "s1")
    mid = send(conn, "s1", 100.0)
    for now in (105.0, 110.0, 120.0):
        assert check_nd(conn, now) == []
    with conn:
        mailbox.mark_delivered(conn, [mid], "s1", "hook-inject", 150.0)
    assert check_nd(conn, 151.0) == [] and check_nd(conn, 500.0) == []
    assert conn.execute("SELECT COUNT(*) FROM watchdog WHERE ref = 's1'").fetchone()[0] == 0


@pytest.mark.parametrize("case", ["no-dispatcher", "to-dispatcher", "off", "ended"])
def test_app_wake_skipped_cases_alert_as_before(conn, calls, case):
    session(conn, "disp")
    if case != "no-dispatcher":
        with conn:
            ingress.assign(conn, "disp", 50.0)
    if case == "off":
        with conn:
            store.set_setting(conn, "watchdog_app_wake_sec", "0")
    target = "disp" if case == "to-dispatcher" else "s1"
    if target == "s1":
        session(conn, "s1", alive=case != "ended")
    send(conn, target, 100.0, sender="other" if target == "disp" else "disp")
    alerts = []
    for now in (105.0, 110.0, 120.0):
        alerts += watchdog.check(conn, now, exclude=frozenset({"other"}))
    assert len(alerts) == 1 and "dispatcher 에 앱 깨우기 요청" not in alerts[0].text
    assert conn.execute("SELECT COUNT(*) FROM watchdog WHERE kind = 'app-wake'").fetchone()[0] == 0


def test_claude_dialog_wait_defers_instead_of_wake(conn, calls):
    """Claude 질문 창이 열리면 대기자가 내려감 → 깨우지 않고 '창 대기' 로 알림, 오경보 '무응답' 안 냄 (#ee1fa4ba)."""
    from stoner import waittab

    session(conn, "s1", surface="SURF")
    calls["surface"] = "SURF"
    mid = send(conn, "s1", 100.0)
    waittab.mark(conn, "s1", "question", 99.0, move=False)
    (alert,) = check(conn, 2000.0)
    assert alert.message_id == mid and "확인 창에서 멈춤" in alert.text and "무응답" not in alert.text
    assert calls["cmux"] == [] and calls["paste"] == [] and not alert.managed_approval
    assert check(conn, 2001.0) == []
    (payload,) = conn.execute("SELECT payload FROM event_log WHERE kind = ?", (health.WAKE_ATTEMPT,)).fetchone()
    assert json.loads(payload)["outcome"] == "deferred" and json.loads(payload)["reason"] == "dialog"

    waittab.clear(conn, "s1", 2002.0)  # 답함 → 다시 평소처럼 깨움
    assert check(conn, 2003.0) == []
    assert len(calls["cmux"]) == 1


@pytest.mark.parametrize("herdr, reason", [({}, "herdr_unmapped"),
                                           ({"s1": {"agent_status": "blocked", "pane_id": "p"}}, "herdr_status=blocked")])
def test_herdr_skip_reason_in_code_and_log(conn, calls, monkeypatch, herdr, reason):
    session(conn, "s1")
    with conn:
        store.set_terminal_env(conn, "s1", ["cmux", "herdr"], None)
    monkeypatch.setattr(adapters, "herdr_agents", lambda: herdr)
    send(conn, "s1", 100.0)
    logs = []
    watchdog.check(conn, 105.0, log=logs.append)
    assert logs == [f"watchdog: s1 깨우기 1회차 → - ({reason})"]
    (payload,) = conn.execute("SELECT payload FROM event_log WHERE kind = ?", (health.WAKE_ATTEMPT,)).fetchone()
    assert json.loads(payload)["reason"] == reason


QUESTION_SCREEN = "어떤 방식으로 할까요?\n\n❯ 1. A 안\n  2. B 안\n\nEnter to select · ↑/↓ to navigate · Esc to cancel\n"
PERMISSION_SCREEN = "Bash command\n  pytest -q\n\nDo you want to proceed?\n❯ 1. Yes\n  2. No\n"
IDLE_SCREEN = "⏺ Interrupted by user\n\n────────────\n❯ \n────────────\n  ? for shortcuts\n"


@pytest.mark.parametrize("reason, shown", [("question", QUESTION_SCREEN), ("permission", PERMISSION_SCREEN)])
def test_claude_dialog_on_screen_defers_wake(conn, calls, reason, shown):
    from stoner import waittab

    session(conn, "s1", surface="SURF")
    calls.update(surface="SURF", screen=shown)
    send(conn, "s1", 100.0)
    waittab.mark(conn, "s1", reason, 99.0, move=False)
    (alert,) = check(conn, 2000.0)
    assert "확인 창에서 멈춤" in alert.text and calls["cmux"] == [] and calls["paste"] == []


def test_claude_dialog_closed_without_hook_is_woken(conn, calls):
    """Esc 로 닫으면 대기를 푸는 hook 이 안 옴 → 화면에 창이 없으면 평소처럼 깨움 (PR #364 리뷰)."""
    from stoner import waittab

    session(conn, "s1", surface="SURF")
    calls.update(surface="SURF", screen=IDLE_SCREEN)
    waittab.mark(conn, "s1", "question", 99.0, move=False)
    send(conn, "s1", 100.0)
    assert check(conn, 105.0) == []
    assert len(calls["cmux"]) == 1 and calls["paste"] == ["SURF"]


def test_claude_dialog_record_before_turn_end_is_ignored(conn, calls):
    """대기 뒤 턴이 끝났으면 남은 기록 → 화면을 못 읽어도 깨움."""
    from stoner import waittab

    session(conn, "s1", surface="SURF")
    calls["surface"] = "SURF"
    waittab.mark(conn, "s1", "permission", 50.0, move=False)
    with conn:
        conn.execute("UPDATE agent_session SET turn_ended_at = 60 WHERE session_id = 's1'")
    send(conn, "s1", 100.0)
    assert check(conn, 105.0) == []
    assert len(calls["cmux"]) == 1


def test_claude_approved_long_tool_is_busy_not_dialog(conn, calls):
    """터미널에서 허용한 뒤 도구가 오래 돌면 기록은 열려 있지만 작업 중 → 알리지도 깨우지도 않음."""
    from stoner import waittab

    session(conn, "s1", surface="SURF")
    calls.update(surface="SURF", screen="⏺ Bash(pytest)\n  Running…\n\n✻ Working (esc to interrupt)\n")
    waittab.mark(conn, "s1", "permission", 99.0, move=False)
    send(conn, "s1", 100.0)
    assert check(conn, 2000.0) == [] and calls["cmux"] == [] and calls["paste"] == []


def test_claude_dialog_in_herdr_reads_its_pane(conn, calls, monkeypatch):
    from stoner import remote, waittab

    session(conn, "s1")
    with conn:
        store.set_terminal_env(conn, "s1", ["cmux", "herdr"], None)
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {"s1": {"agent_status": "blocked", "pane_id": "p"}})
    monkeypatch.setattr(remote, "_screen", lambda term, lines=40: QUESTION_SCREEN if term.id == "p" else "")
    waittab.mark(conn, "s1", "question", 99.0, move=False)
    send(conn, "s1", 100.0)
    (alert,) = check(conn, 2000.0)
    assert "확인 창에서 멈춤" in alert.text


def test_question_shown_ignores_past_question():
    from stoner import remote

    assert remote.question_shown(QUESTION_SCREEN)
    assert not remote.question_shown(QUESTION_SCREEN + IDLE_SCREEN)
    assert not remote.question_shown(IDLE_SCREEN) and not remote.question_shown(None)
