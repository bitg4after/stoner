"""작업 세션 상태 4가지와 탭 모으기 (lanes.py) · 선택 대기에서 풀린 탭을 레인으로 되돌리기 (waittab.py)."""
import os

import pytest

from stoner import adapters, agents, hook, lanes, mailbox, remote, store, tabs, tasks, top, waittab
from tests.test_waittab import FakeCmux, FakeHerdr, _viewing

SID = "a" * 8 + "-0000-0000-0000-000000000001"
NOW = 1_800_000_000.0


@pytest.fixture
def conn():
    lanes._cards.clear()
    c = store.connect()
    with c:
        store.insert_session(c, SID, "claude", "1", "", "/tmp", os.getpid(), NOW - 1000)
        c.execute("UPDATE agent_session SET title = '레인 작업' WHERE session_id = ?", (SID,))
    yield c
    c.close()


def turn(conn, start=None, end=None, seen=None):
    with conn:
        conn.execute("UPDATE agent_session SET last_prompt_at = ?, turn_ended_at = ?, last_seen_at = ? WHERE session_id = ?",
                     (start, end, seen if seen is not None else max(x for x in (start, end, NOW - 1000) if x), SID))


def handoff(conn, state: str) -> str:
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value=SID, body="일", now=NOW - 900)
        conn.execute("UPDATE message SET state = ? WHERE id = ?", (state, mid))
    return mid


def use_cmux(monkeypatch, fake: FakeCmux, surface="S1"):
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "cmux")
    monkeypatch.setattr(adapters, "terminal_of", lambda pid, sid, pick=None: adapters.Term("cmux", surface))
    monkeypatch.setattr(waittab, "run", fake.run)
    monkeypatch.setattr(lanes, "run", fake.run)
    monkeypatch.setattr(lanes, "surface_sessions", lambda conn, tree, ids: {surface: SID})
    monkeypatch.setattr(lanes, "_busy", lambda surface: lambda: False)


def where(fake, surface="S1") -> str:
    return next(w["title"] for w in fake.ws.values() if any(s["id"] == surface for s in w["surfaces"]))


def reconcile(conn, now):
    return lanes.reconcile(conn, now, live=type("L", (), {"pids": {SID: os.getpid()}, "agents": {"claude"}})())


# ---------- 상태 ----------

@pytest.mark.parametrize("start, end, wait, ho, want", [
    (NOW - 5, None, False, None, lanes.RUNNING),               # 턴 진행 중
    (NOW - 100, NOW - 50, False, None, lanes.IDLE),            # 턴 끝, handoff 없음 (직접 연 세션)
    (NOW - 100, NOW - 50, False, "working", lanes.IDLE),       # 넘겨받은 일이 안 끝남
    (NOW - 100, NOW - 50, False, "completed", lanes.DONE),
    (NOW - 5, None, False, "completed", lanes.RUNNING),        # 완료 뒤 다시 지시 → 진행 중
    (NOW - 5, None, True, None, lanes.WAIT),                   # 권한 창은 턴 안에서 떠도 대기가 이김
])
def test_state_priority(conn, start, end, wait, ho, want):
    turn(conn, start, end)
    if ho:
        handoff(conn, ho)
    if wait:
        with conn:
            conn.execute("INSERT INTO session_wait (session_id, since, reason) VALUES (?, ?, 'permission')", (SID, NOW))
    assert lanes.lane_for(conn, SID, NOW) == want


def test_open_turn_without_stop_ends_after_stuck_sec_unless_screen_busy(conn):
    turn(conn, NOW - 700, None, seen=NOW - 650)  # Esc 로 끊어 Stop 이 안 옴
    assert lanes.lane_for(conn, SID, NOW) == lanes.IDLE
    assert lanes.lane_for(conn, SID, NOW, busy=lambda: True) == lanes.RUNNING  # 오래 도는 도구
    turn(conn, NOW - 700, None, seen=NOW - 100)
    assert lanes.lane_for(conn, SID, NOW) == lanes.RUNNING


def test_timers_damp_running_idle_flapping(conn):
    turn(conn, NOW - 100, NOW - 29)
    assert lanes.lane_for(conn, SID, NOW, current=lanes.RUNNING) == lanes.RUNNING  # 끝난 지 29초 → 그대로
    turn(conn, NOW - 100, NOW - 31)
    assert lanes.lane_for(conn, SID, NOW, current=lanes.RUNNING) == lanes.IDLE
    turn(conn, NOW - 9, NOW - 31)
    assert lanes.lane_for(conn, SID, NOW, current=lanes.IDLE) == lanes.IDLE        # 짧은 턴은 안 옮김
    turn(conn, NOW - 11, NOW - 31)
    assert lanes.lane_for(conn, SID, NOW, current=lanes.IDLE) == lanes.RUNNING
    with conn:
        store.set_setting(conn, "lane_idle_after_sec", "0")
    turn(conn, NOW - 100, NOW - 1)
    assert lanes.lane_for(conn, SID, NOW, current=lanes.RUNNING) == lanes.IDLE


def test_hook_records_turn_end_on_stop(conn):
    hook.handle("claude", {"session_id": SID, "hook_event_name": "UserPromptSubmit", "prompt": "x"}, NOW)
    assert lanes.lane_for(conn, SID, NOW + 1) == lanes.RUNNING
    hook.handle("claude", {"session_id": SID, "hook_event_name": "Stop"}, NOW + 2)
    assert conn.execute("SELECT turn_ended_at FROM agent_session WHERE session_id = ?", (SID,)).fetchone()[0] == NOW + 2
    assert lanes.lane_for(conn, SID, NOW + 3) == lanes.IDLE


# ---------- 오늘 문제: 답한 뒤 원래 자리(stoner-work)로 돌아가 섞임 ----------

@pytest.mark.parametrize("origin", ["stoner-idle"])
def test_answered_tab_goes_to_running_lane_not_back_to_origin(conn, monkeypatch, origin):
    fake = FakeCmux({"W": (origin, [{"id": "S0"}, {"id": "S1", "title": "레인 작업"}, {"id": "S2"}])})
    use_cmux(monkeypatch, fake)
    turn(conn, NOW - 5, None)
    waittab.mark(conn, SID, "permission", NOW)
    assert where(fake) == "stoner-wait"
    waittab.clear(conn, SID, NOW + 1, event="PostToolUse")  # 답함 → 턴은 계속
    assert where(fake) == "stoner-running"
    assert any(w["title"] == "stoner-wait" for w in fake.ws.values())  # 빈 대기 workspace 도 남김 (고정)


def test_answered_after_turn_end_goes_to_idle_lane(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    turn(conn, NOW - 50, NOW - 40)
    waittab.mark(conn, SID, "question", NOW)
    waittab.clear(conn, SID, NOW + 1, event="Stop")
    assert where(fake) == "stoner-idle"


def test_user_workspace_tab_still_goes_back_to_origin(conn, monkeypatch):
    fake = FakeCmux({"W": ("내 작업", [{"id": "S0"}, {"id": "S1"}, {"id": "S2"}])})
    use_cmux(monkeypatch, fake)
    turn(conn, NOW - 5, None)
    waittab.mark(conn, SID, "permission", NOW)
    waittab.clear(conn, SID, NOW + 1, event="PostToolUse")
    assert [s["id"] for s in fake.ws["W"]["surfaces"]] == ["S0", "S1", "S2"]


def test_lane_tabs_off_keeps_origin_restore(conn, monkeypatch):
    with conn:
        store.set_setting(conn, "lane_tabs", "off")
    fake = FakeCmux({"W": ("stoner-work", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    waittab.clear(conn, SID, NOW + 1)
    assert where(fake) == "stoner-work"
    assert lanes.reconcile(conn, NOW + 2) == []


def test_herdr_answered_tab_goes_to_lane_workspace(conn, monkeypatch):
    fake = FakeHerdr({"w1": ("stoner-idle", [("a", ["T0"]), ("레인 작업", ["T1"])])}, focused="w9")
    monkeypatch.setattr(adapters, "terminal_of", lambda pid, sid, pick=None: adapters.Term("herdr", fake.pane_of("T1")))
    monkeypatch.setattr(waittab, "run", fake.run)
    turn(conn, NOW - 5, None)
    waittab.mark(conn, SID, "permission", NOW)
    waittab.clear(conn, SID, NOW + 1, event="PostToolUse")
    assert [w["label"] for w in fake.ws.values() if any("T1" in t["terms"] for t in w["tabs"])] == ["stoner-running"]
    assert any(w["label"] == "stoner-wait" for w in fake.ws.values())  # 빈 대기 workspace 를 안 닫음


# ---------- 감시기 회차 ----------

def test_resumed_herdr_worker_is_not_owned_by_old_cmux_tty(conn, monkeypatch):
    surface = {"id": "old-surface", "tty": "ttys001"}
    tree = [{"panes": [{"surfaces": [surface]}]}]
    monkeypatch.setattr(lanes, "run", lambda *args, **kwargs: "7 ttys001")
    assert lanes.surface_sessions(conn, tree, {SID: 7}) == {"old-surface": SID}

    with conn:
        store.set_terminal_env(conn, SID, ["cmux", "herdr"], None)
    assert lanes.surface_sessions(conn, tree, {SID: 7}) == {}


def test_reconcile_pins_and_moves(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-idle", [{"id": "S0"}, {"id": "S1", "title": "레인 작업"}])})
    use_cmux(monkeypatch, fake)
    turn(conn, NOW - 60, None)
    assert reconcile(conn, NOW) == [(SID, lanes.RUNNING)]
    titles = {w["title"]: w for w in fake.ws.values()}
    assert set(titles) == {"stoner-idle", "stoner-running", "stoner-wait", "stoner-goal"}
    assert all(w["pinned"] for w in titles.values())
    assert [s["id"] for s in titles["stoner-idle"]["surfaces"]][0] == "S0"  # 남은 탭 + 빈 셸
    assert len(titles["stoner-idle"]["surfaces"]) == 2
    assert where(fake) == "stoner-running"
    assert all(c[-2:] == ["--focus", "false"] for c in fake.calls if c[0] in ("move-surface", "new-workspace", "new-surface"))
    # 턴 끝 → 30초 지나야 유휴로, 완료면 ✓
    with conn:
        conn.execute("UPDATE agent_session SET turn_ended_at = ? WHERE session_id = ?", (NOW + 10, SID))
    handoff(conn, "completed")
    assert reconcile(conn, NOW + 20) == []
    assert reconcile(conn, NOW + 41) == [(SID, lanes.DONE)]
    s1 = next(s for w in fake.ws.values() for s in w["surfaces"] if s["id"] == "S1")
    # 탭 이름 = 상태 표시 + 넘겨받은 일 한 줄 + 세션 8자리
    assert where(fake) == "stoner-idle" and s1["title"] == "✓ 일 · aaaaaaaa"
    # 다시 지시 → 10초 넘게 이어지면 진행 중, ✓ 대신 ▶
    with conn:
        conn.execute("UPDATE agent_session SET last_prompt_at = ?, last_seen_at = ? WHERE session_id = ?",
                     (NOW + 100, NOW + 100, SID))
    assert reconcile(conn, NOW + 105) == []
    assert reconcile(conn, NOW + 111) == [(SID, lanes.RUNNING)]
    assert where(fake) == "stoner-running" and s1["title"] == "▶ 일 · aaaaaaaa"


def test_reconcile_skips_tab_user_is_viewing_and_user_workspaces(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-idle", [{"id": "S1", "selected_in_pane": True}, {"id": "S0"}])}, selected="W")
    use_cmux(monkeypatch, fake)
    turn(conn, NOW - 60, None)
    assert reconcile(conn, NOW) == [] and where(fake) == "stoner-idle"
    fake2 = FakeCmux({"M": ("내 작업", [{"id": "S1"}, {"id": "S0"}])})
    use_cmux(monkeypatch, fake2)
    assert reconcile(conn, NOW) == [] and where(fake2) == "내 작업"


def test_reconcile_rechecks_selection_before_moving_unselected_tab(conn, monkeypatch):
    fake = FakeCmux({
        "W": ("stoner-idle", [{"id": "A"}, {"id": "S1"}, {"id": "C"}]),
        "RUN": ("stoner-running", [{"id": "R"}]),
        "WAIT": ("stoner-wait", [{"id": "X"}]),
    })
    for workspace in fake.ws.values():
        workspace["pinned"] = True
    use_cmux(monkeypatch, fake)
    _viewing(fake, "W", "A")
    turn(conn, NOW - 60, None)
    read_tree = fake.tree

    def tree():
        snapshot = read_tree()
        if fake.tree_reads == 1:
            _viewing(fake, "W", "S1")
        return snapshot

    monkeypatch.setattr(fake, "tree", tree)
    assert reconcile(conn, NOW) == []
    assert where(fake) == "stoner-idle"
    _viewing(fake, "W", "A")
    assert reconcile(conn, NOW + 1) == [(SID, lanes.RUNNING)]
    assert where(fake) == "stoner-running"
    assert fake.selected == "W" and fake.ws["W"]["surfaces"][0]["selected_in_pane"]


@pytest.mark.parametrize("workspace", ["어딘가", "stoner-work"])
def test_reconcile_leaves_new_spawned_work_in_personal_workspace(conn, monkeypatch, workspace):
    from stoner import tabs
    with conn:
        tabs.record_work(conn, SID, NOW - 100, "레인 작업")
    fake = FakeCmux({"M": (workspace, [{"id": "S1"}, {"id": "S0"}])})
    use_cmux(monkeypatch, fake)
    turn(conn, NOW - 60, None)
    assert reconcile(conn, NOW + 1) == [] and where(fake) == workspace


def test_reconcile_respects_move_max(conn, monkeypatch):
    with conn:
        store.set_setting(conn, "lane_move_max", "0")
    fake = FakeCmux({"W": ("stoner-idle", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    turn(conn, NOW - 60, None)
    assert reconcile(conn, NOW) == [] and where(fake) == "stoner-idle"


@pytest.fixture
def orphan(conn, monkeypatch):
    pid = os.getpid()
    fake = FakeCmux({"WAIT": ("stoner-wait", [{"id": "S1", "tty": "ttys002", "title": "작업"},
                                            {"id": "S0", "title": "일반 탭"}])})
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "cmux")
    monkeypatch.setattr(waittab, "run", fake.run)
    monkeypatch.setattr(lanes, "run", lambda args, **kw: f"{pid} ttys002\n" if args[0] == "ps" else fake.run(args, **kw))
    monkeypatch.setattr(remote, "_screen", lambda term: "❯ \n  ? for shortcuts")
    with conn:
        tabs.record_work(conn, SID, NOW - 1000)
        conn.execute("UPDATE agent_session SET cmux_surface = 'S1' WHERE session_id = ?", (SID,))
        mid = handoff(conn, "accepted")
        mailbox.mark_delivered(conn, [mid], SID, "hook", NOW - 900)
        mailbox.ack(conn, mid, SID, NOW - 30, "completed")
    turn(conn, NOW - 100, NOW)
    return fake


def test_reconcile_recovers_completed_tab_without_wait_record(conn, orphan):
    assert reconcile(conn, NOW + 29) == []  # 질문 글 판단(lane_idle_after_sec) 전에는 안 꺼냄
    assert where(orphan) == "stoner-wait"
    missing = agents.LiveSessions({}, {"claude"})
    with conn:
        assert store.reconcile_sessions(conn, missing, NOW + 1800) == {"session_ended": 1}
    assert lanes.reconcile(conn, NOW + 1800, live=missing) == []
    assert reconcile(conn, NOW + 1800) == [(SID, lanes.DONE)]
    assert where(orphan) == "stoner-idle" and where(orphan, "S0") == "stoner-wait"
    assert [c for c in orphan.calls if c[0] == "move-surface"] == [
        ["move-surface", "--surface", "S1", "--workspace",
         next(wid for wid, ws in orphan.ws.items() if ws["title"] == "stoner-idle"), "--focus", "false"]]
    assert reconcile(conn, NOW + 1801) == []


def test_reconcile_retries_failed_move_and_keeps_wait_workspace(conn, monkeypatch, orphan):
    orphan.ws["WAIT"]["pinned"] = True
    orphan.ws["WAIT"]["surfaces"].pop()
    run = lanes.run
    monkeypatch.setattr(lanes, "run", lambda args, **kw: None if args[1:2] == ["move-surface"] else run(args, **kw))
    assert reconcile(conn, NOW + 1800) == []
    assert where(orphan) == "stoner-wait" and lanes._last(conn, SID) is None
    monkeypatch.setattr(lanes, "run", run)
    assert reconcile(conn, NOW + 1801) == [(SID, lanes.DONE)]
    assert where(orphan) == "stoner-idle" and len(orphan.ws["WAIT"]["surfaces"]) == 1
    assert all(call[-2:] == ["--focus", "false"] for call in orphan.calls if call[0] in ("new-surface", "move-surface"))


def test_watchdog_recovers_pinned_last_worker_after_exhausted_restore(conn, orphan, monkeypatch):
    orphan.ws["WAIT"]["pinned"] = True
    orphan.ws["WAIT"]["surfaces"].pop()
    with conn:
        conn.execute("INSERT INTO session_wait (session_id, since, reason, mode, target, origin, old_title) "
                     "VALUES (?, ?, 'permission', 'cmux-move', 'S1', 'ORIGIN', 'stoner-running')", (SID, NOW - 50))
    with monkeypatch.context() as cmux_unavailable:
        cmux_unavailable.setattr(waittab, "_tree", lambda exe: [])
        for n in range(waittab.RESTORE_TRIES):
            hook.handle("claude", {"session_id": SID, "hook_event_name": "Stop"}, NOW + n)
    assert conn.execute("SELECT restore_failures FROM session_wait WHERE session_id = ?", (SID,)).fetchone() == (3,)
    monkeypatch.setattr(remote, "run", orphan.run)
    assert remote._cmux_close_args("S1") is None  # Normal cleanup preserves the pinned workspace.
    end = lanes._turn(conn, SID)[1]
    assert reconcile(conn, end + 29) == []
    assert where(orphan) == "stoner-wait"
    assert reconcile(conn, end + 30) == [(SID, lanes.DONE)]
    assert where(orphan) == "stoner-idle"
    assert conn.execute("SELECT mode, target, restore_failures FROM session_wait").fetchone() == (None, None, 0)
    assert orphan.ws["WAIT"]["pinned"] and len(orphan.ws["WAIT"]["surfaces"]) == 1
    assert reconcile(conn, NOW + 1803) == []


@pytest.mark.parametrize("pid_known", [True, False])
def test_sync_keeps_moved_approval_on_temporary_process_miss(conn, orphan, monkeypatch, pid_known):
    with conn:
        if not pid_known:
            conn.execute("UPDATE agent_session SET pid = NULL WHERE session_id = ?", (SID,))
        conn.execute("INSERT INTO session_wait (session_id, since, reason, mode, target, origin, old_title, tool_use_id) "
                     "VALUES (?, ?, 'permission', 'cmux-move', 'S1', 'ORIGIN', 'my work', 'tool_A')", (SID, NOW))
        store.reconcile_sessions(conn, agents.LiveSessions({}, {"claude"}), NOW + 1800)
    assert waittab.waiting(conn, SID)
    assert lanes.reconcile(conn, NOW + 1800, live=agents.LiveSessions({}, {"claude"})) == []
    with conn:
        store.reconcile_sessions(conn, agents.LiveSessions({SID: os.getpid()}, {"claude"}), NOW + 1801)
    assert reconcile(conn, NOW + 1801) == []
    assert waittab.waiting(conn, SID) and where(orphan) == "stoner-wait"
    use_cmux(monkeypatch, orphan)
    hook.handle("claude", {"session_id": SID, "hook_event_name": "PostToolUse", "tool_use_id": "tool_A"}, NOW + 1802)
    assert where(orphan) == "my work"


@pytest.mark.parametrize("changed", ["selection", "tty", "title"])
def test_recovery_checks_latest_source_after_spare_creation(conn, orphan, monkeypatch, changed):
    wait = orphan.ws["WAIT"]
    wait["pinned"] = True
    wait["surfaces"].pop()
    run = lanes.run

    def change_source(args, **kwargs):
        result = run(args, **kwargs)
        if args[1:4] == ["new-surface", "--workspace", "WAIT"]:
            if changed == "selection":
                orphan.selected = "WAIT"
                wait["surfaces"][0]["selected_in_pane"] = True
            elif changed == "tty":
                wait["surfaces"][0]["tty"] = "ttys003"
            else:
                wait["title"] = "my workspace"
        return result

    monkeypatch.setattr(lanes, "run", change_source)
    assert reconcile(conn, NOW + 1800) == []
    assert wait["surfaces"][0]["id"] == "S1"
    assert not any(call[0] == "move-surface" for call in orphan.calls)


@pytest.mark.parametrize("change", ["new_turn", "session_end", "new_approval", "surface_changed",
                                    "owner_lost", "selected_during_owner_check"])
def test_recovery_rechecks_worker_and_selection_before_moving(conn, orphan, monkeypatch, change):
    wait = orphan.ws["WAIT"]
    wait["pinned"] = True
    wait["surfaces"].pop()
    run = lanes.run
    spare_created = False

    def change_worker_during_spare_creation(args, **kwargs):
        nonlocal spare_created
        if args[0] == "ps" and spare_created:
            if change == "owner_lost":
                return ""
            if change == "selected_during_owner_check":
                orphan.selected = "WAIT"
                wait["surfaces"][0]["selected_in_pane"] = True
        result = run(args, **kwargs)
        if args[1:4] == ["new-surface", "--workspace", "WAIT"]:
            spare_created = True
            if change in ("new_turn", "session_end"):
                event = "UserPromptSubmit" if change == "new_turn" else "SessionEnd"
                hook.handle("claude", {"session_id": SID, "hook_event_name": event}, NOW + 1801)
            elif change == "new_approval":
                waittab.mark(conn, SID, "permission", NOW + 1801, move=False)
            elif change == "surface_changed":
                with conn:
                    conn.execute("UPDATE agent_session SET cmux_surface = 'S0' WHERE session_id = ?", (SID,))
        return result

    monkeypatch.setattr(lanes, "run", change_worker_during_spare_creation)
    assert reconcile(conn, NOW + 1800) == []
    assert where(orphan) == "stoner-wait"
    assert not any(call[0] == "move-surface" for call in orphan.calls)
    if change == "session_end":
        assert reconcile(conn, NOW + 3601) == []


@pytest.mark.parametrize(("mode", "target", "cleared", "failures", "moves"), [
    ("none", None, True, 0, True),
    ("none", None, False, 0, False),
    ("cmux-move", "S1", True, 0, True),                             # 되돌리기 끝난 뒤 다시 들어온 탭
    ("cmux-move", "S1", True, 1, False),                            # waittab 이 되돌리는 중
    ("cmux-move", "S1", True, waittab.RESTORE_TRIES - 1, False),
    ("cmux-move", "S1", False, waittab.RESTORE_TRIES, False),
    ("cmux-move", "S0", True, waittab.RESTORE_TRIES, True),         # 되돌리기 포기
])
def test_recovery_respects_active_approval_and_restore_target(conn, orphan, mode, target, cleared, failures, moves):
    with conn:
        conn.execute("INSERT INTO session_wait (session_id, since, reason, mode, target, cleared_at, restore_failures) "
                     "VALUES (?, ?, 'permission', ?, ?, ?, ?)",
                     (SID, NOW - 40, mode, target, NOW - 30 if cleared else None, failures))
    if cleared and 0 < failures < waittab.RESTORE_TRIES:
        assert lanes._wait_tab_state(conn, SID, "S1", NOW + 30) is None
        assert reconcile(conn, NOW + 30) == []
        assert where(orphan) != "stoner-wait"
        assert conn.execute("SELECT restore_failures FROM session_wait").fetchone() == (0,)
        return
    assert reconcile(conn, NOW + 29) == []
    assert reconcile(conn, NOW + 30) == ([(SID, lanes.DONE)] if moves else [])
    assert where(orphan) == ("stoner-idle" if moves else "stoner-wait")


@pytest.mark.parametrize("blocked", ["screen", "choice", "unreadable", "busy", "remote-ask", "unknown", "dispatcher",
                                     "ambiguous", "missing", "viewing"])
def test_reconcile_leaves_unsafe_wait_tab(conn, monkeypatch, orphan, blocked):
    pids = {SID: os.getpid()}
    with conn:
        if blocked in ("screen", "choice", "unreadable"):
            screen = {"screen": "Would you like to run the following command?",
                      "choice": "Choose an option\n  › 1. Allow\n    2. Deny", "unreadable": ""}[blocked]
            monkeypatch.setattr(remote, "_screen", lambda term: screen)
        elif blocked == "busy":  # 판단은 완료인데 화면은 작업 중
            screen = "✻ Working… (esc to interrupt)"
            monkeypatch.setattr(remote, "_screen", lambda term: screen)
        elif blocked == "remote-ask":
            conn.execute("INSERT INTO remote_ask (token, session_id, kind, summary, state, created_at) "
                         "VALUES ('approval', ?, 'permission', '', 'sent', ?)", (SID, NOW + 1))
        elif blocked == "unknown":
            conn.execute("UPDATE agent_session SET cmux_surface = 'S0' WHERE session_id = ?", (SID,))
        elif blocked == "dispatcher":
            conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', ?, ?)", (SID, NOW))
        elif blocked == "ambiguous":
            pids["another-live-session"] = os.getpid()
        elif blocked == "missing":
            pids.clear()
        elif blocked == "viewing":
            orphan.selected = "WAIT"
            orphan.ws["WAIT"]["surfaces"][0]["selected_in_pane"] = True
    assert lanes.reconcile(conn, NOW + 2000, live=agents.LiveSessions(pids, {"claude"})) == []
    assert where(orphan) == "stoner-wait"


def test_ask_text_marks_wait_once_per_turn(conn, monkeypatch, tmp_path):
    from stoner import account, remote
    fake = FakeCmux({"W": ("stoner-idle", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    with conn:
        conn.execute("INSERT INTO session_lane (session_id, lane, at) VALUES (?, 'idle', ?)", (SID, NOW - 100))
    text = {"v": "이렇게 진행할까요?"}
    monkeypatch.setattr(account, "transcript_of", lambda sid: str(tmp_path / "t.jsonl"))
    monkeypatch.setattr(remote, "last_assistant_text", lambda path: text["v"])
    turn(conn, NOW - 100, NOW - 10)
    assert not lanes.ask_text(conn, SID, NOW)          # 턴 끝난 지 30초 전
    assert lanes.ask_text(conn, SID, NOW + 25)
    assert waittab.waiting(conn, SID) and where(fake) == "stoner-wait"
    assert tasks.WAIT_LABEL[lanes.ASK_REASON] == "질문 글"
    waittab.clear(conn, SID, NOW + 30, event="UserPromptSubmit")
    assert not lanes.ask_text(conn, SID, NOW + 60)     # 같은 턴은 다시 안 찍음
    text["v"] = "끝냈음."
    turn(conn, NOW + 100, NOW + 110)
    assert not lanes.ask_text(conn, SID, NOW + 200)


def test_ask_text_ignores_unmanaged_and_unreadable(conn, monkeypatch):
    from stoner import account
    turn(conn, NOW - 100, NOW - 50)
    assert not lanes.ask_text(conn, SID, NOW)  # 레인이 관리하지 않는 세션
    with conn:
        conn.execute("INSERT INTO session_lane (session_id, lane, at) VALUES (?, 'idle', ?)", (SID, NOW - 100))
    monkeypatch.setattr(account, "transcript_of", lambda sid: None)
    assert not lanes.ask_text(conn, SID, NOW)  # 대화 기록을 못 읽으면 안 물은 것으로


def test_task_board_shows_idle_when_owner_stopped(conn):
    with conn:
        tid = tasks.add(conn, "멈춘 일", NOW - 500, owner=SID)
    turn(conn, NOW - 100, NOW - 60)
    assert tasks.detail(conn, tid, NOW).shown_state == tasks.IDLE
    assert "[유휴] 1" in tasks.render(conn, NOW)
    turn(conn, NOW - 5, NOW - 60)
    assert tasks.detail(conn, tid, NOW).shown_state == "working"


def ask_reply(conn, body: str, at: float, state: str = "accepted") -> str:
    """dispatcher 가 SID 에 넘긴 handoff 와 SID 의 회신."""
    hid = handoff(conn, state)
    with conn:
        mailbox.send(conn, kind="reply", sender=SID, to_type="session", to_value="disp", body=body, now=at, reply_to=hid)
    return hid


def test_ask_reply_shows_task_waiting_until_answer(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-idle", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    with conn:
        store.set_setting(conn, lanes.ENABLED, "off")  # 레인을 꺼도 할 일 상태 전환은 함
        tid = tasks.add(conn, "결정 필요한 일", NOW - 500, owner=SID)
    ask_reply(conn, "A·B 둘 중 어느 쪽으로 할까요?", NOW - 20)
    turn(conn, NOW - 100, NOW - 10)
    assert lanes.ask_replies(conn, NOW) == []            # 턴 끝난 지 lane_idle_after_sec 전
    assert lanes.ask_replies(conn, NOW + 25) == [SID]
    row = tasks.detail(conn, tid, NOW + 25)
    assert (row.shown_state, row.wait_reason) == ("waiting-user", lanes.REPLY_REASON)
    assert where(fake) == "stoner-wait" and "회신 질문 대기" in tasks.render(conn, NOW + 25)
    assert lanes.ask_replies(conn, NOW + 40) == []       # 이미 기록함
    hook.handle("claude", {"session_id": SID, "hook_event_name": "UserPromptSubmit", "prompt": "A 로"}, NOW + 50)
    assert tasks.detail(conn, tid, NOW + 51).shown_state == "working" and where(fake) == "stoner-idle"
    turn(conn, NOW + 50, NOW + 60)
    assert lanes.ask_replies(conn, NOW + 200) == []      # 새 턴엔 질문 회신이 없음


@pytest.mark.parametrize("invalidate", ["new_reply", "reassign"])
def test_reply_choices_are_bound_to_one_task_and_active_reply(conn, invalidate):
    original = handoff(conn, "accepted")
    other = handoff(conn, "accepted")
    with conn:
        first = tasks.add(conn, "First task", NOW - 500, owner=SID, handoff_id=original)
        second = tasks.add(conn, "Second task", NOW - 500, owner=SID, handoff_id=other)
        mailbox.send(conn, kind="reply", sender=SID, to_type="session", to_value="disp",
                     body="Which route?", now=NOW - 20, reply_to=original,
                     choices={"question": "Which route?", "options": [
                         {"label": "Keep", "recommended": True, "impact": "No rollout"},
                         {"label": "Switch"},
                     ]})
    turn(conn, NOW - 100, NOW - 10)
    assert lanes.ask_replies(conn, NOW + 25) == [SID]
    assert tasks.detail(conn, first, NOW + 25).choices["options"][0]["label"] == "Keep"
    assert tasks.detail(conn, second, NOW + 25).choices is None
    assert "1) Keep (권장) / 2) Switch" in tasks.render(conn, NOW + 25)
    _, lines = top._task_detail(conn, str(first), NOW + 25)
    lines = "\n".join(line.text if isinstance(line, top.Item) else line for line in lines)
    assert lines.index("선택지") < lines.index("원 요청") < lines.index("마지막 회신")
    assert "1. Keep (권장) — No rollout" in lines
    with conn:
        if invalidate == "new_reply":
            mailbox.send(conn, kind="reply", sender=SID, to_type="session", to_value="disp",
                         body="Resolved", now=NOW + 26, reply_to=original)
        else:
            tasks.update(conn, first, NOW + 26, owner="disp")
            tasks.update(conn, first, NOW + 26.5, owner=SID)
    assert tasks.detail(conn, first, NOW + 27).choices is None
    assert waittab.clear(conn, SID, NOW + 28, event="UserPromptSubmit")
    assert tasks.detail(conn, first, NOW + 29).choices is None


def test_live_tool_choices_match_active_handoff_and_tool_key(conn, monkeypatch):
    original = handoff(conn, "accepted")
    other = handoff(conn, "accepted")
    monkeypatch.setattr(remote, "_choice_origin", lambda *_: ("slack", "thread", "author"))
    payload = {"tool_name": "AskUserQuestion", "tool_use_id": "tool-1", "tool_input": {
        "questions": [{"question": "Which route?", "options": [{"label": "Keep"}, {"label": "Switch"}]}],
    }}
    tool_key = waittab.tool_key(payload)
    with conn:
        first = tasks.add(conn, "First task", NOW - 500, owner=SID, handoff_id=original)
        second = tasks.add(conn, "Second task", NOW - 500, owner=SID, handoff_id=other)
        mailbox.mark_delivered(conn, [original], SID, "hook-inject", NOW - 20)
        conn.execute("UPDATE agent_session SET choice_turn_request = ? WHERE session_id = ?", (original, SID))
    assert waittab.mark(conn, SID, "question", NOW - 5, move=False, tool_use_id=tool_key)
    with conn:
        token = remote.record_permission(conn, SID, payload, NOW - 5)
    assert [opt["label"] for opt in tasks.detail(conn, first, NOW).choices["options"]] == ["Keep", "Switch"]
    assert tasks.detail(conn, second, NOW).choices is None
    assert tasks.board(conn, NOW, include_reply=False)[0][0].choices is None
    with conn:
        conn.execute("UPDATE remote_ask SET state = 'done' WHERE token = ?", (token,))
    assert tasks.detail(conn, first, NOW).choices is None


def test_reply_choice_schema_upgrades_existing_messages_and_waits(conn):
    mid = handoff(conn, "accepted")
    assert waittab.mark(conn, SID, lanes.REPLY_REASON, NOW, move=False)
    with conn:
        conn.execute("ALTER TABLE message DROP COLUMN reply_choices")
        conn.execute("ALTER TABLE session_wait DROP COLUMN reply_id")
        conn.execute("PRAGMA user_version = 0")
    db = store.connect(own_schema=True)
    try:
        assert db.execute("SELECT body, reply_choices FROM message WHERE id = ?", (mid,)).fetchone() == ("일", None)
        assert db.execute("SELECT reason, reply_id FROM session_wait WHERE session_id = ?", (SID,)).fetchone() == (
            lanes.REPLY_REASON, None)
    finally:
        db.close()


@pytest.mark.parametrize("case", ["statement", "done-handoff", "open-turn", "dispatcher", "later-statement"])
def test_ask_reply_skips(conn, case):
    body, state = ("끝냈음." if case == "statement" else "이대로 갈까요?"), ("completed" if case == "done-handoff" else "accepted")
    ask_reply(conn, body, NOW - 20, state)
    turn(conn, NOW - 100, NOW - 10)
    if case == "open-turn":
        turn(conn, NOW - 5, NOW - 10)
    elif case == "dispatcher":
        with conn:
            conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', ?, ?)", (SID, NOW))
    elif case == "later-statement":  # 같은 턴에 질문 뒤 결과 회신을 또 보냄 → 마지막 회신 기준
        ask_reply(conn, "정리해서 진행함.", NOW - 15)
    assert lanes.ask_replies(conn, NOW + 100) == []
    assert not waittab.waiting(conn, SID)


# ---------- 판단층 (순수 함수 · 교체 자리) ----------

def sig(**kw) -> lanes.Signals:
    base = dict(v=lanes.SIGNALS_VERSION, now=NOW, wait_reason=None, turn_started_at=NOW - 100, turn_ended_at=NOW - 50,
                last_seen_at=NOW - 50, handoff=None, current=None, screen_busy=None,
                idle_after_sec=30.0, running_after_sec=10.0, stuck_sec=600.0)
    return lanes.Signals(**{**base, **kw})


@pytest.mark.parametrize("kw, want", [
    ({}, lanes.IDLE),
    ({"handoff": "open"}, lanes.IDLE),
    ({"handoff": "completed"}, lanes.DONE),
    ({"handoff": "failed"}, lanes.DONE),
    ({"turn_started_at": NOW - 5, "last_seen_at": NOW - 5}, lanes.RUNNING),
    ({"turn_started_at": NOW - 5, "wait_reason": "permission"}, lanes.WAIT),
    ({"turn_started_at": NOW - 700, "turn_ended_at": None, "last_seen_at": NOW - 650}, lanes.IDLE),
    ({"turn_started_at": NOW - 700, "turn_ended_at": None, "last_seen_at": NOW - 650, "screen_busy": True}, lanes.RUNNING),
    ({"turn_ended_at": NOW - 20, "current": lanes.RUNNING}, lanes.RUNNING),
    ({"turn_started_at": NOW - 5, "last_seen_at": NOW - 5, "current": lanes.DONE}, lanes.DONE),
])
def test_judge_is_pure_table(kw, want):
    assert lanes.judge(sig(**kw)) == want


def test_signals_are_json_and_judge_can_be_swapped(conn, monkeypatch):
    import dataclasses
    import json
    turn(conn, NOW - 5, None)
    s = lanes.signals(conn, SID, NOW)
    assert lanes.judge(lanes.Signals(**json.loads(json.dumps(dataclasses.asdict(s))))) == lanes.RUNNING
    seen = []
    monkeypatch.setattr(lanes, "JUDGE", lambda s: seen.append(s) or lanes.DONE)
    assert lanes.lane_for(conn, SID, NOW) == lanes.DONE and seen[0].v == lanes.SIGNALS_VERSION
    monkeypatch.setattr(lanes, "JUDGE", lambda s: "모르는 값")
    assert lanes.lane_for(conn, SID, NOW) == lanes.IDLE  # 모르는 결과는 유휴로


def test_busy_screen_is_read_only_for_long_quiet_open_turn(conn):
    calls = []
    busy = lambda: calls.append(1) or True  # noqa: E731
    turn(conn, NOW - 5, None)
    assert lanes.signals(conn, SID, NOW, busy=busy).screen_busy is None and calls == []
    turn(conn, NOW - 700, None, seen=NOW - 650)
    assert lanes.signals(conn, SID, NOW, busy=busy).screen_busy is True and calls == [1]


def test_question_judge_can_be_swapped(conn, monkeypatch, tmp_path):
    from stoner import account, remote
    assert lanes.asks_question("이렇게 할까요? ") and not lanes.asks_question("끝냈음.")
    fake = FakeCmux({"W": ("stoner-idle", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    with conn:
        conn.execute("INSERT INTO session_lane (session_id, lane, at) VALUES (?, 'idle', ?)", (SID, NOW - 100))
    monkeypatch.setattr(account, "transcript_of", lambda sid: str(tmp_path / "t.jsonl"))
    monkeypatch.setattr(remote, "last_assistant_text", lambda path: "확인 부탁")
    monkeypatch.setattr(lanes, "ASKS", lambda text: text.endswith("부탁"))
    turn(conn, NOW - 100, NOW - 60)
    assert lanes.ask_text(conn, SID, NOW)


@pytest.mark.parametrize(("case", "lane", "label"), [
    ("done", lanes.DONE, "stoner-idle"),
    ("open-handoff", lanes.IDLE, "stoner-idle"),
    ("direct", lanes.IDLE, "stoner-idle"),        # handoff·작업 세션 기록 없이 손으로 넣은 탭
    ("running", lanes.RUNNING, "stoner-running"),  # 기다림이 풀려 다시 진행 중인 탭 (화면 작업 중 표시 있어도)
])
def test_reconcile_moves_any_wait_tab_to_state_lane(conn, monkeypatch, orphan, case, lane, label):
    """stoner-wait 안 탭은 완료만이 아니라 기다리는 게 아니면 모두 상태 레인으로 꺼냄."""
    now = NOW + 100
    with conn:
        if case == "open-handoff":
            handoff(conn, "working")
        elif case == "direct":
            conn.execute("DELETE FROM spawned_work WHERE session_id = ?", (SID,))
            conn.execute("DELETE FROM message")
        elif case == "running":
            turn(conn, now - 20, NOW, seen=now - 1)
            monkeypatch.setattr(remote, "_screen", lambda term: "✻ Working… (esc to interrupt)")
    assert reconcile(conn, now) == [(SID, lane)]
    assert where(orphan) == label and where(orphan, "S0") == "stoner-wait"
    title = next(s["title"] for w in orphan.ws.values() for s in w["surfaces"] if s["id"] == "S1")
    assert title == {"done": "✓ 일", "open-handoff": "⏸ 일", "direct": "⏸ 레인 작업", "running": "▶ 일"}[case] + " · aaaaaaaa"
    assert lanes._last(conn, SID) == lane
    assert reconcile(conn, now + 1) == []


def closed(conn, state="completed", at=NOW - 20):
    """dispatcher(disp) 가 SID 에 넘긴 handoff 를 SID 가 state 로 닫음."""
    with conn:
        store.insert_session(conn, "disp", "claude", "1", "", "/tmp", os.getpid(), NOW - 1000)
    hid = handoff(conn, state)
    with conn:
        conn.execute("UPDATE message SET state_ack_at = ? WHERE id = ?", (at, hid))
    return hid


def test_closed_with_question_tells_the_sender_once(conn, monkeypatch, tmp_path):
    """#236 ⑤: '완료' 로 닫았는데 터미널 마지막 글이 질문이면 handoff 를 보낸 세션에 그 끝부분을 알림 (턴마다 한 번)."""
    from stoner import account
    text = {"v": "PR 올림. 그런데 force-push 해도 될까요?"}
    monkeypatch.setattr(account, "transcript_of", lambda sid: str(tmp_path / "t.jsonl"))
    monkeypatch.setattr(remote, "last_assistant_text", lambda path: text["v"])
    hid = closed(conn)
    turn(conn, NOW - 100, NOW - 10)
    assert lanes.closed_with_question(conn, NOW) == []          # 턴 끝난 지 얼마 안 됨
    assert lanes.closed_with_question(conn, NOW + 25) == [SID]
    (body, reply_to), = conn.execute("SELECT body, reply_to FROM message WHERE sender = 'stoner' AND to_value = 'disp'")
    assert reply_to == hid and "force-push 해도 될까요?" in body and "completed" in body and "레인 작업" in body
    assert lanes.closed_with_question(conn, NOW + 60) == []     # 같은 턴은 한 번만
    turn(conn, NOW + 100, NOW + 110)                            # 새 턴이 질문으로 끝나도 닫은 턴이 아님
    assert lanes.closed_with_question(conn, NOW + 200) == []


@pytest.mark.parametrize("case", ["no-question", "open-handoff", "closed-later-turn", "codex"])
def test_closed_with_question_skips(conn, monkeypatch, tmp_path, case):
    from stoner import account
    monkeypatch.setattr(account, "transcript_of", lambda sid: str(tmp_path / "t.jsonl"))
    monkeypatch.setattr(remote, "last_assistant_text",
                        lambda path: "끝냈음." if case == "no-question" else "이대로 둘까요?")
    if case == "open-handoff":
        with conn:
            store.insert_session(conn, "disp", "claude", "1", "", "/tmp", os.getpid(), NOW - 1000)
        handoff(conn, "accepted")
    else:
        closed(conn, at=NOW + 5 if case == "closed-later-turn" else NOW - 20)
    if case == "codex":
        with conn:
            conn.execute("UPDATE agent_session SET agent = 'codex' WHERE session_id = ?", (SID,))
    turn(conn, NOW - 100, NOW - 10)
    assert lanes.closed_with_question(conn, NOW + 25) == []


# ---------- 탭 이름: 할 일 한 줄 · 무엇을 기다리는지 · 넘겨짐 ----------

def test_work_title_skips_dispatcher_header_and_labels():
    from stoner import ingress
    body = '[dispatcher / 사용자 터미널 #86baf078 "274랑 묶어서"]\n문제: 탭 제목이 안 보임\n할 일: 고치기'
    assert ingress.work_title(None, body) == "탭 제목이 안 보임"
    assert ingress.work_title(None, '[dispatcher / 채널 #1] 리뷰 반영') == "리뷰 반영"
    assert ingress.work_title("PR #211 탭 제목", body) == "PR #211 탭 제목"
    assert ingress.work_title(None, "[dispatcher / 터미널 #1]") is None


@pytest.mark.parametrize("command, tool, want", [
    ("cd ~/stoner && git push -u origin feat/x", "Bash", "push 승인"),
    ("gh pr create --title x", "Bash", "PR 생성 승인"),
    ("gh pr merge 211 --squash", "Bash", "merge 승인"),
    ("uv run pytest -q", "Bash", "uv 승인"),
    ("FOO=1 /usr/bin/make test", "Bash", "make 승인"),
    (None, "Edit", "파일 수정 승인"),
    (None, "mcp__x__y", "mcp__x__y 승인"),
    (None, None, "명령 승인"),
])
def test_permission_label(command, tool, want):
    assert lanes.permission_label(command, tool) == want


@pytest.mark.parametrize("command", [
    "psql postgres://admin:hunter2@db.example.com/app",
    "echo sk-ant-api03-" + "x" * 40,
    "curl -H 'Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123456789' https://api.example.com",
])
def test_permission_label_hides_secret_commands(command):
    label = lanes.permission_label(command, "Bash")
    assert label == "명령 승인"
    assert not any(part in label for part in ("hunter2", "sk-ant", "Bearer", "psql", "echo", "curl"))


def test_permission_label_shows_only_danger_class():
    label = lanes.permission_label("chmod -R 777 /etc", "Bash", danger="권한 변경")
    assert label == "위험 작업 승인(권한 변경)" and "chmod" not in label and "/etc" not in label


def test_strip_mark_round_trips_tab_title():
    for title in ("✓ 일 · aaaaaaaa", "🔐 push 승인 · 일 · aaaaaaaa", "❓ 답 대기 · 일 · aaaaaaaa", "⏳ 일", "일"):
        assert lanes.strip_mark(title) == "일"
    assert lanes.strip_mark("a · b") == "a · b"  # 세션 8자리가 아니면 그대로
    assert lanes.strip_mark("⏳ ▶ 일 · aaaaaaaa") == "일"  # 표시가 두 겹이어도


def test_tab_title_without_task_does_not_repeat_session_id(conn):
    with conn:
        conn.execute("UPDATE agent_session SET title = NULL WHERE session_id = ?", (SID,))
    assert lanes.tab_title(conn, SID, lanes.RUNNING, "▶ aaaaaaaa") == "▶ aaaaaaaa"
    assert lanes.tab_title(conn, SID, lanes.RUNNING, "⏳ ▶ aaaaaaaa · aaaaaaaa") == "▶ aaaaaaaa"


def assign(conn, task_id: int, epoch: int, sid: str, hid: str | None, ended: float | None, reason: str | None = None):
    with conn:
        conn.execute("INSERT INTO assignment (task_id, epoch, session_id, handoff_id, assigned_at, ended_at, reason) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)", (task_id, epoch, sid, hid, NOW - 900, ended, reason))


OTHER = "b" * 8 + "-0000-0000-0000-000000000002"


@pytest.mark.parametrize("case, want", [
    ("moved", True),             # 같은 할 일의 다음 배정이 다른 세션
    ("superseded", True),        # 다른 handoff 로 대체됨
    ("still-mine", False),       # 지금 맡은 배정이 있음
    ("other-open", False),       # 넘어간 일과 상관없는 열린 handoff 가 남음
    ("no-assignment", False),
])
def test_handed_over(conn, case, want):
    hid = handoff(conn, "accepted")
    if case == "moved":
        assign(conn, 1, 1, SID, hid, NOW - 100, "reassigned")
        assign(conn, 1, 2, OTHER, None, None)
    elif case == "superseded":
        assign(conn, 1, 1, SID, hid, NOW - 100, "superseded")
    elif case == "still-mine":
        assign(conn, 1, 1, SID, hid, None)
    elif case == "other-open":
        assign(conn, 1, 1, SID, hid, NOW - 100, "reassigned")
        assign(conn, 1, 2, OTHER, None, None)
        handoff(conn, "working")
    assert lanes.handed_over(conn, SID) is want
    turn(conn, NOW - 100, NOW - 50)
    assert lanes.lane_for(conn, SID, NOW) == (lanes.DONE if want else lanes.IDLE)
    assert lanes.tab_title(conn, SID, lanes.lane_for(conn, SID, NOW)).startswith("↪ " if want else "⏸ ")


@pytest.mark.parametrize("kw, want", [
    ({"wait_reason": "ask-text", "handoff": "completed"}, lanes.DONE),   # 일 끝난 뒤 질문 글은 대기 아님
    ({"wait_reason": "ask-reply", "handoff": "handed"}, lanes.DONE),     # 넘겨진 뒤 회신 질문도
    ({"wait_reason": "ask-reply", "handoff": "open"}, lanes.WAIT),
    ({"wait_reason": "permission", "handoff": "handed"}, lanes.WAIT),    # 권한 창은 화면을 막고 있어 대기
])
def test_judge_ask_wait_needs_open_work(kw, want):
    assert lanes.judge(sig(**kw)) == want


def test_reconcile_releases_ask_wait_of_handed_over_session(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-idle", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    hid = ask_reply(conn, "이대로 갈까요?", NOW - 20)
    turn(conn, NOW - 100, NOW - 10)
    assert lanes.ask_replies(conn, NOW + 100) == [SID] and waittab.waiting(conn, SID)
    assign(conn, 1, 1, SID, hid, NOW + 101, "reassigned")
    assign(conn, 1, 2, OTHER, None, None)
    reconcile(conn, NOW + 110)
    assert not waittab.waiting(conn, SID)
    assert where(fake) == "stoner-idle"
    title = next(s["title"] for w in fake.ws.values() for s in w["surfaces"] if s["id"] == "S1")
    assert title == "↪ 일 · aaaaaaaa"
    assert lanes.ask_replies(conn, NOW + 200) == []  # 넘겨진 세션은 다시 기록하지 않음


def test_wait_tab_title_says_what_it_waits_for(conn, monkeypatch):
    fake = FakeCmux({"WAIT": ("stoner-wait", [{"id": "S0"}, {"id": "S1", "title": "[dispatcher / 사용자 터미널 #1 \"…"}])})
    use_cmux(monkeypatch, fake)
    with conn:
        tabs.record_work(conn, SID, NOW - 1000, '[dispatcher / 사용자 터미널 #1 "…')
        mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value=SID, now=NOW - 900,
                     body='[dispatcher / 사용자 터미널 #1 "탭 좀"]\n문제: 탭 제목 개선')
        conn.execute("INSERT INTO session_wait (session_id, since, reason, mode, target) "
                      "VALUES (?, ?, 'permission', 'cmux-move', 'S1')", (SID, NOW - 10))
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at, command) "
                     "VALUES ('t1', ?, 'permission', 'Bash', 'push', 'recorded', ?, 'git push -u origin x')", (SID, NOW - 9))
    reconcile(conn, NOW)
    s1 = next(s for w in fake.ws.values() for s in w["surfaces"] if s["id"] == "S1")
    assert where(fake) == "stoner-wait" and s1["title"] == "🔐 push 승인 · 탭 제목 개선 · aaaaaaaa"


@pytest.mark.parametrize("role,body,expected", [
    (True, "일", "stoner-goal"),
    (False, "goal demo 오케스트레이터", "stoner-goal"),
    (False, "goal #demo 전용 오케스트레이터 (stoner goal show demo)", "stoner-goal"),
    (False, "당신은 goal #demo 전용 오케스트레이터 세션입니다", "stoner-goal"),
    (False, "#demo 오케스트레이터 레인 구현", "stoner-running"),
    (False, "오케스트레이터 레인 구현", "stoner-running"),
])
def test_goal_workspace(conn, monkeypatch, role, body, expected):
    from stoner import goals, ingress

    with conn:
        goals.add(conn, "demo", "목표", "2099-12-31", ["검증"], NOW - 1000)
        if role:
            ingress.assign(conn, SID, NOW, role="goal:demo")
        mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value=SID,
                     body=body, tags=[] if role else ["demo"], now=NOW - 900)
    fake = FakeCmux({"W": ("stoner-idle", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    turn(conn, NOW - 60)
    reconcile(conn, NOW)
    assert where(fake) == expected
    if expected == "stoner-running":
        return
    turn(conn, NOW - 60, NOW)
    assert reconcile(conn, NOW + 40) == []
    assert where(fake) == "stoner-goal"
    assert any(s.get("title", "").startswith("⏸ #demo") for w in fake.ws.values() for s in w["surfaces"])
    waittab.mark(conn, SID, "permission", NOW + 41)
    assert where(fake) == "stoner-wait"
    waittab.clear(conn, SID, NOW + 42, event="PostToolUse")
    assert where(fake) == "stoner-goal"
    waittab.mark(conn, SID, "question", NOW + 43, tool_use_id="q")
    assert where(fake) == "stoner-wait"
    waittab.clear(conn, SID, NOW + 44, event="PostToolUse", tool_use_id="q")
    assert where(fake) == "stoner-goal"
    with conn:
        goals.close(conn, "demo", "done", NOW + 50)
    reconcile(conn, NOW + 100)
    assert where(fake) == "stoner-idle"


def test_goal_role_supersedes_legacy_handoff(conn):
    from stoner import goals, ingress

    with conn:
        goals.add(conn, "demo", "목표", "2099-12-31", ["검증"], NOW - 1000)
        mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value=SID,
                     subject="goal demo 오케스트레이터", body="일", tags=["demo"], now=NOW - 900)
    assert lanes.restore_workspace(conn, SID, "stoner-running", NOW) == "stoner-goal"
    with conn:
        ingress.assign(conn, "other", NOW, role="goal:demo")
    assert lanes.restore_workspace(conn, SID, "stoner-goal", NOW) == "stoner-idle"


def test_existing_pinned_lanes_still_create_goal_workspace(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-idle", [{"id": "S0"}, {"id": "S1"}]),
                     "R": ("stoner-running", [{"id": "R0"}]), "A": ("stoner-wait", [{"id": "A0"}])})
    for ws in fake.ws.values():
        ws["pinned"] = True
    use_cmux(monkeypatch, fake)
    reconcile(conn, NOW)
    assert any(ws["title"] == "stoner-goal" and ws["pinned"] for ws in fake.ws.values())


@pytest.mark.parametrize("source", ["task", "dialog"])
@pytest.mark.parametrize("goal_owner", [False, True])
def test_missing_wait_hook_routes_decision_and_releases(conn, monkeypatch, source, goal_owner):
    if goal_owner:
        from stoner import goals
        with conn:
            goals.add(conn, "demo", "목표", "2099-12-31", ["검증"], NOW - 1000)
            goals.register_orchestrator(conn, "demo", SID, NOW - 900)
    import json
    fake = FakeCmux({"W": ("stoner-idle", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    screen = "❯ "
    monkeypatch.setattr(remote, "_screen", lambda term: screen)
    agent = "codex" if source == "task" else "claude"
    live = agents.LiveSessions({SID: os.getpid()}, {agent})
    with conn:
        conn.execute("UPDATE agent_session SET agent = ?, cmux_surface = 'S1'", (agent,))
        tabs.record_work(conn, SID, NOW - 900)
        if source == "task":
            handoff(conn, "completed")
            tid = tasks.add(conn, "PR을 열까요?", NOW - 50, owner=SID, state="waiting-user")
        else:
            screen = "Auto mode denied\n ctrl+x y this session · ctrl+x o once ·\n ctrl+x d deny"
    turn(conn, NOW - 800, NOW - 100 if source == "task" else None)
    lanes.reconcile(conn, NOW, live)
    row, = json.loads(lanes.signals_json(conn, NOW, live))
    assert row["state"] == lanes.WAIT
    assert row["signals"]["wait_reason"] == ("waiting-user" if source == "task" else "permission")
    assert where(fake) == "stoner-wait"
    title = next(s["title"] for w in fake.ws.values() for s in w["surfaces"] if s["id"] == "S1")
    assert title.startswith(lanes.QUESTION_MARK if source == "task" else lanes.PERMISSION_MARK)
    lanes.reconcile(conn, NOW + 20, live)
    assert where(fake) == "stoner-wait"
    with conn:
        if source == "task":
            conn.execute("UPDATE task SET state = 'working' WHERE id = ?", (tid,))
        else:
            screen += "\n❯ ready"
    lanes.reconcile(conn, NOW + 60, live)
    assert where(fake) == ("stoner-goal" if goal_owner else "stoner-idle")


def test_herdr_task_wait_returns_after_viewing(conn, monkeypatch):
    fake = FakeHerdr({"w1": ("stoner-idle", [("a", ["T0"]), ("worker", ["T1"])])})
    monkeypatch.setattr(adapters, "terminal_of", lambda pid, sid: adapters.Term("herdr", fake.pane_of("T1")))
    monkeypatch.setattr(waittab, "run", fake.run)
    monkeypatch.setattr(lanes, "run", fake.run)
    turn(conn, NOW - 300, NOW - 200)
    lanes._note(conn, SID, lanes.IDLE, NOW - 100)
    with conn:
        tid = tasks.add(conn, "결정", NOW, owner=SID, state="waiting-user")
    moved = []
    lanes._other(conn, SID, 1, NOW, moved)
    assert moved == [(SID, lanes.WAIT)]
    wid, tab, _ = fake._find(fake.pane_of("T1"))
    assert fake.ws[wid]["label"] == "stoner-wait"
    fake.focused, fake.active = wid, tab["id"]
    with conn:
        conn.execute("UPDATE task SET state = 'working' WHERE id = ?", (tid,))
    lanes._other(conn, SID, 1, NOW + 10, moved)
    assert len(moved) == 1
    fake.focused = None
    lanes._other(conn, SID, 1, NOW + 20, moved)
    assert moved[-1] == (SID, lanes.IDLE)


def test_reconcile_rechecks_wait_after_unlocked_tree_read(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-idle", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    turn(conn, NOW - 60, None)
    lock = waittab._locked

    prepared = False

    def interrupt(fn, wait=5):
        nonlocal prepared
        assert fake.tree_reads and wait == 0
        if prepared:
            waittab.mark(conn, SID, "permission", NOW, move=False)
        prepared = True
        return lock(fn, wait)

    monkeypatch.setattr(waittab, "_locked", interrupt)
    assert reconcile(conn, NOW) == []
    assert waittab.waiting(conn, SID) and where(fake) == "stoner-idle"


def test_watchdog_restores_after_last_stop_misses_lock(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-idle", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    with monkeypatch.context() as busy:
        busy.setattr(waittab, "_locked", lambda fn, wait: None)
        hook.handle("claude", {"session_id": SID, "hook_event_name": "Stop"}, NOW + 1)
        reconcile(conn, NOW + 2)
    assert where(fake) == "stoner-wait"
    assert conn.execute("SELECT restore_failures FROM session_wait").fetchone() == (1,)
    reconcile(conn, NOW + 3)
    assert where(fake) == "stoner-idle"
    assert conn.execute("SELECT restore_failures FROM session_wait").fetchone() == (0,)


def test_workspace_setup_skips_busy_lock(conn, monkeypatch):
    fake = FakeCmux({"W": ("original", [{"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    monkeypatch.setattr(waittab, "_locked", lambda fn, wait: None)
    reconcile(conn, NOW)
    assert list(fake.ws) == ["W"]


@pytest.mark.parametrize("text, asks", [
    ("남은 일: push 와 PR 생성. 허용해 주면 진행", True),
    ("결과 정리.\n\npush 승인 필요", True),
    ("설계안 회신. 승인 후 구현", True),
    ("Ready. Waiting for your approval to push", True),
    ("승인 필요 없음. 끝.", False),
    ("A안 승인됨, 구현 끝.", False),
    ("push 승인 필요했던 건 해결.\n\n끝.", False),  # 마지막 문단만 봄
])
def test_approval_request_counts_as_asking(text, asks):
    assert lanes.asks_question(text) is asks


def test_herdr_private_first_placement(conn, monkeypatch):
    from stoner import tabs
    with conn:
        tabs.record_work(conn, SID, NOW - 30)
    fake = FakeHerdr({"w": ("personal", [("a", ["T1"])])})
    monkeypatch.setattr(waittab, "run", fake.run)
    monkeypatch.setattr(lanes, "run", fake.run)
    lanes._herdr(conn, SID, fake.pane_of("T1"), lanes.RUNNING, "test", NOW, [])
    assert not fake.calls and lanes._last(conn, SID) is None


def test_new_turn_supersedes_manual_task_wait_but_not_live_dialog(conn, monkeypatch):
    with conn:
        tid = tasks.add(conn, "결정", NOW - 100, owner=SID)
        tasks.update(conn, tid, NOW - 30, state="waiting-user")
    turn(conn, NOW - 60)
    assert lanes.lane_for(conn, SID, NOW) == lanes.WAIT
    turn(conn, NOW - 5)
    assert lanes.lane_for(conn, SID, NOW) == lanes.RUNNING
    monkeypatch.setattr(remote, "_screen", lambda term: "Allow Bash?\nctrl+x y this session · ctrl+x o once · ctrl+x d deny")
    assert lanes.lane_for(conn, SID, NOW, term=adapters.Term("cmux", "S1")) == lanes.WAIT


@pytest.mark.parametrize("screen", [
    "⏺ Bash(ls)\n\n Do you want to proceed?\n ❯ 1. Yes\n   2. No\n\n esc to cancel",  # 예전 Claude 창
    "Would you like to run the following command?\n  $ make test\n› 1. Yes, proceed\n  2. No",  # Codex 창
    "╭ Run anyway? Auto mode blocked it\n╰ ctrl+x y always · ctrl+x o once · ctrl+x d deny · Learn more\n"
    + "─" * 40 + "\n❯ \n" + "─" * 40 + "\n  Opus 5.5 · 5h 10%",  # v2.1.353 auto mode 카드 + 입력창·상태줄
])
def test_signals_sees_screen_prompt_formats_as_permission(conn, monkeypatch, screen):
    turn(conn, NOW - 5)
    monkeypatch.setattr(remote, "_screen", lambda term: screen)
    assert lanes.signals(conn, SID, NOW, term=adapters.Term("cmux", "S1")).wait_reason == "permission"
    assert lanes.lane_for(conn, SID, NOW, term=adapters.Term("cmux", "S1")) == lanes.WAIT


@pytest.mark.parametrize("screen", [
    "⏺ Would you like me to:\n  1. Open a PR\n  2. Keep testing\n" + "─" * 40 + "\n❯ \n" + "─" * 40 + "\n  Opus 5.5",
    "⏺ Would you like me to:\n  1. Open a PR\n  2. Keep testing\n╭──────────╮\n│ >        │\n╰──────────╯\n  ? for shortcuts",
])
def test_signals_numbered_answer_above_input_is_not_permission(conn, monkeypatch, screen):
    turn(conn, NOW - 5)
    monkeypatch.setattr(remote, "_screen", lambda term: screen)
    assert lanes.signals(conn, SID, NOW, term=adapters.Term("cmux", "S1")).wait_reason is None


CARD = ("╭ Run anyway? Auto mode blocked it\n╰ ctrl+x y always · ctrl+x o once · ctrl+x d deny · Learn more\n"
        + "─" * 40 + "\n❯ \n" + "─" * 40 + "\n  Opus 5.5 · 5h 10%")


def test_card_after_turn_end_is_permission_and_read_once_a_minute(conn, monkeypatch):
    """auto mode 거부 카드는 턴이 끝난 뒤(Stop)에도 떠 있음 (12-20 실측)."""
    turn(conn, NOW - 300, NOW - 200)
    reads = []
    monkeypatch.setattr(remote, "_screen", lambda term: reads.append(term.id) or CARD)
    term = adapters.Term("cmux", "S1")
    assert lanes.signals(conn, SID, NOW, term=term).wait_reason == "permission"
    assert lanes.lane_for(conn, SID, NOW + 10, term=term) == lanes.WAIT
    assert reads == ["S1"]
    lanes.lane_for(conn, SID, NOW + lanes.CARD_EVERY, term=term)
    assert reads == ["S1", "S1"]


@pytest.mark.parametrize("screen", [
    "⏺ Bash(ls)\n\n Do you want to proceed?\n ❯ 1. Yes\n   2. No\n\n esc to cancel",  # 턴 끝 뒤 예전 창 글은 남은 글
    "⏺ 끝났습니다.\n" + "─" * 40 + "\n❯ \n" + "─" * 40 + "\n  Opus 5.5",
])
def test_no_card_after_turn_end_is_not_permission(conn, monkeypatch, screen):
    turn(conn, NOW - 300, NOW - 200)
    monkeypatch.setattr(remote, "_screen", lambda term: screen)
    assert lanes.signals(conn, SID, NOW, term=adapters.Term("cmux", "S1")).wait_reason is None


def test_change_tab_moves_card_tab_after_turn_end(conn, monkeypatch):
    turn(conn, NOW - 300, NOW - 200)
    monkeypatch.setattr(remote, "_screen", lambda term: CARD)
    monkeypatch.setattr(lanes.waittab, "_locked", lambda fn, wait=0: fn())
    moved = []
    assert lanes._change_tab(conn, SID, lanes.WAIT, lambda: moved.append(1) or True, "S1")
    assert moved == [1]
    monkeypatch.setattr(remote, "_screen", lambda term: "⏺ 끝났습니다.\n❯ ")
    assert not lanes._change_tab(conn, SID, lanes.WAIT, lambda: moved.append(2) or True, "S1")


@pytest.mark.parametrize("screen", [
    "Example: ctrl+x y this session · ctrl+x o once · ctrl+x d deny",
    "Output\nctrl+x d deny",
    "ctrl+x y this session · ctrl+x o once · ctrl+x d deny\n❯",
])
def test_permission_hint_in_output_is_not_a_live_footer(conn, monkeypatch, screen):
    turn(conn, NOW - 700)
    monkeypatch.setattr(remote, "_screen", lambda term: screen)
    assert lanes.lane_for(conn, SID, NOW, term=adapters.Term("cmux", "S1")) == lanes.IDLE


@pytest.mark.parametrize("source", ["task", "dialog"])
def test_change_tab_drops_stale_wait_at_lock(conn, monkeypatch, source):
    turn(conn, NOW - 700)
    if source == "task":
        with conn:
            tid = tasks.add(conn, "결정", NOW - 50, owner=SID, state="waiting-user")
    reads = []

    def screen(term):
        reads.append(term.id)
        return "Allow Bash?\nctrl+x y this session · ctrl+x o once · ctrl+x d deny"

    def interrupt(fn, wait):
        if source == "task":
            with conn:
                tasks.update(conn, tid, NOW, state="working")
        else:
            assert reads == ["S1"]
            turn(conn, NOW - 700, NOW)
        return fn()

    monkeypatch.setattr(remote, "_screen", screen)
    monkeypatch.setattr(waittab, "_locked", interrupt)
    monkeypatch.setattr(lanes, "_cmux_run", lambda *args: pytest.fail("stale wait moved"))
    assert not lanes._move_tab(conn, "cmux", SID, lanes.WAIT, "S1", "src", "dest")
