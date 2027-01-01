"""닫힌 Codex 탭: /pending 의 답할 수 없는 줄, 보이지 않게 깨우기 (codextab.py)."""
import sqlite3
import time
from contextlib import closing

import pytest

from stoner import (adapters, agents, codextab, hook, mailbox, remote, store, tasks, top_board, top_message, top_web_data, top_web_write,
                    waittab, watchdog)

SID = "01a2ca67-131f-7250-bd3c-af397b476d4b"
OTHER = "01a232f2-ac6c-7fd2-bdc3-80b9c1671110"
DAEMON, TUI = 4205, 43913
CODEX = "/opt/homebrew/bin/codex"


def tree(*tabs, workspace="stoner-wait"):
    return [{"id": "W", "title": workspace, "panes": [{"surfaces": [{"id": i, "title": title} for i, title in tabs]}]}]


@pytest.fixture
def world(monkeypatch):
    """stoner 가 탭을 닫은 뒤 공유 데몬이 이어 연 Codex 세션 (2026-12-31 의 실제 상태)."""
    now = time.time()
    w = {"tree": tree(("OTHER", "다른 탭")), "live": {SID: DAEMON}, "agents": {"claude", "codex"}, "surface": {}, "queued": [],
         "ps": [(DAEMON, 1, "??", f"{CODEX} app-server --listen unix://"), (95736, 95729, "ttys050", f"{CODEX} resume {OTHER}")]}
    monkeypatch.setattr(hook, "agent_pid", lambda agent: DAEMON)
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "/cmux")
    monkeypatch.setattr(waittab, "_tree", lambda exe: w["tree"])
    monkeypatch.setattr(codextab, "_processes", lambda: w["ps"])
    monkeypatch.setattr(agents, "live_sessions", lambda: agents.LiveSessions(w["live"], w["agents"]))
    monkeypatch.setattr(adapters, "cmux_surface_of", lambda pid, surfaces=None: w["surface"].get(pid))
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {})
    monkeypatch.setattr(adapters, "codex_queue", lambda *a: w["queued"].append(a) or True)
    monkeypatch.setattr(adapters, "codex_queue_outcome", lambda *a: w["queued"].append(a) or "ok")
    codextab.reset()
    for sid, agent in ((SID, "codex"), ("disp", "claude")):
        hook.handle(agent, {"session_id": sid, "hook_event_name": "SessionStart", "cwd": "/tmp"}, now - 600)
    conn = store.connect()
    with conn:
        conn.execute("UPDATE agent_session SET title = 'PR #42 독립 리뷰' WHERE session_id = ?", (SID,))
        conn.execute("INSERT INTO spawned_work (session_id, spawned_at, closed_at) VALUES (?, ?, ?)", (SID, now - 600, now - 300))
    w.update(conn=conn, now=now)
    yield w
    codextab.reset()


def handoff(w, state=None, to=SID):
    with w["conn"] as conn:
        mid = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value=to, body="리뷰", now=w["now"] - 200)
        if state:
            conn.execute("UPDATE message SET state = ? WHERE id = ?", (state, mid))
    return mid


def wait(w):
    waittab.mark(w["conn"], SID, "permission", w["now"] - 100, move=False)
    return remote.pending(w["conn"], w["now"])


def test_finished_session_without_a_tab_is_not_listed(world):
    handoff(world, "completed")
    assert wait(world) == "열린 확인 창 없음"


def test_unfinished_session_without_a_tab_asks_for_reassignment(world):
    mid = handoff(world, "accepted")
    line = wait(world)
    assert "열린 탭 없음" in line and f"#{mid}" in line and "컴퓨터에서 확인" not in line


def test_work_closed_on_the_board_does_not_keep_the_line(world):
    """dispatcher 가 할 일표에서 닫은 일은 handoff 상태가 accepted 로 남아도 끝난 일임."""
    mid = handoff(world, "accepted")
    with world["conn"] as conn:
        conn.execute("DELETE FROM task WHERE handoff_id = ?", (mid,))
        conn.execute("INSERT INTO task (handoff_id, title, owner, state, created_at, updated_at) VALUES (?, 'x', ?, 'declined', 1, 1)",
                     (mid, SID))
    assert wait(world) == "열린 확인 창 없음"


@pytest.mark.parametrize("change", [
    {"tree": []},                                                       # cmux 조회 실패
    {"ps": None},                                                       # 프로세스 조회 실패
    {"agents": {"claude"}},                                             # 열린 대화 조회 실패
    {"tree": tree(("T", "리뷰 · 01a2ca67"))},                             # 탭 제목에 세션 ID
    {"ps": [(DAEMON, 1, "??", f"{CODEX} app-server"), (7, 6, "ttys009", f"{CODEX} resume --last")]},  # 어느 대화인지 모르는 화면
])
def test_unconfirmed_tab_keeps_the_line(world, change):
    handoff(world, "completed")
    world.update(change)
    assert "Codex 승인 대기 — 컴퓨터에서 확인" in wait(world)


def test_a_tab_that_stoner_did_not_close_keeps_the_line(world):
    with world["conn"] as conn:
        conn.execute("UPDATE spawned_work SET closed_at = NULL")
    assert "컴퓨터에서 확인" in wait(world)


@pytest.mark.parametrize("command", [f"{CODEX} resume {OTHER}", f"{CODEX} fork {OTHER}"])
def test_new_conversation_in_a_daemon_screen_keeps_the_line(world, monkeypatch, command):
    """데몬에 붙은 화면에서 /new·fork 로 연 대화: 명령에는 앞 대화의 ID 만 있고, hook 은 데몬을 띄운 (이미 닫힌) 탭을 기록함."""
    new = "01a2ffff-0000-7000-8000-000000000001"
    world["ps"][1] = (95736, 95729, "ttys050", command)
    monkeypatch.setenv("CMUX_SURFACE_ID", "DAEMON-START-TAB")
    hook.handle("codex", {"session_id": new, "hook_event_name": "SessionStart", "cwd": "/tmp"}, world["now"] - 60)
    world["live"][new] = DAEMON
    waittab.mark(world["conn"], new, "permission", world["now"] - 10, move=False)
    assert "Codex 승인 대기 — 컴퓨터에서 확인" in remote.pending(world["conn"], world["now"])


@pytest.mark.parametrize("held", [True, False])
def test_tab_recorded_by_the_daemon_is_no_evidence(world, held):
    """데몬이 연 대화에 기록된 탭은 데몬을 띄운 탭. 데몬이 연 대화가 아니면 쉬는(프로세스 없는) 탭일 수 있음."""
    with world["conn"] as conn:
        conn.execute("UPDATE agent_session SET cmux_surface = 'DAEMON-TAB' WHERE session_id = ?", (SID,))
    world["tree"] = tree(("DAEMON-TAB", "다른 대화"))
    if not held:
        world["live"].clear()
    assert ("컴퓨터에서 확인" in wait(world)) is not held


def test_open_tab_is_named(world):
    world["live"][SID] = TUI
    world["ps"].append((TUI, 1, "ttys008", CODEX))
    world["surface"][TUI] = "MINE"
    world["tree"] = tree(("MINE", "🔐 명령 승인 · #money"))
    line = wait(world)
    assert "컴퓨터에서 확인" in line and "stoner-wait › 🔐 명령 승인 · #money" in line


def test_tab_reopened_by_the_user_is_found_by_its_arguments(world):
    """데몬에 붙은 화면(codex resume <ID>)은 대화 파일을 열지 않음 → 명령 인자로 찾음."""
    world["ps"].append((777, 1, "ttys010", f"{CODEX} resume {SID}"))
    world["surface"][777] = "MINE"
    world["tree"] = tree(("MINE", "다시 연 탭"))
    assert "다시 연 탭" in wait(world)


def rest(w):
    with w["conn"] as conn:
        adapters.codex_wait(conn, SID, w["now"] - 250)


@pytest.mark.parametrize("env", [["cmux"], ["cmux", "herdr"]])
def test_handoff_does_not_wake_a_closed_tab_unseen(world, monkeypatch, env):
    conn = world["conn"]
    rest(world)
    with conn:
        store.set_terminal_env(conn, SID, env, None)
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {SID: {"pane_id": "w31:p2", "agent_status": "idle"}} if len(env) > 1 else {})
    mid = handoff(world)
    with conn:
        results = adapters.push(conn, world["now"])
    assert world["queued"] == [] and "닫힌 Codex 탭" in dict(results)[SID]
    why = []
    s = watchdog.load_session(conn, SID)
    assert watchdog.wake(conn, s, [mid], True, now=world["now"], why=why) == [] and why == ["codex_tab_closed"]
    assert world["queued"] == []
    assert [m.id for m in mailbox.pending_for(conn, SID, world["now"])] == [mid]  # 다시 연 탭의 hook 이 받을 수 있게 남음


@pytest.mark.parametrize("change", ["reopened", "unknown", "never closed"])
def test_handoff_still_wakes_when_the_tab_is_not_known_to_be_closed(world, change):
    conn = world["conn"]
    rest(world)
    if change == "reopened":
        world["ps"].append((777, 1, "ttys010", f"{CODEX} resume {SID}"))
    elif change == "unknown":
        world["tree"] = []
    else:
        with conn:
            conn.execute("UPDATE spawned_work SET closed_at = NULL")
    handoff(world)
    with conn:
        adapters.push(conn, world["now"])
    assert len(world["queued"]) == 1


@pytest.mark.parametrize("state", ["closed", "reopened", "never closed"])
def test_top_input_needs_a_tab_that_stoner_did_not_close(world, monkeypatch, state):
    """Top 에서 입력해도 codex queue --resume 으로 이어지므로, 닫힌 탭이면 보이지 않게 돎."""
    conn, now = world["conn"], world["now"]
    monkeypatch.setattr(adapters, "codex_cli", lambda: CODEX)
    if state == "reopened":
        world["ps"].append((777, 1, "ttys010", f"{CODEX} resume {SID}"))
    with conn:
        if state == "never closed":
            conn.execute("UPDATE spawned_work SET closed_at = NULL")
        tid = conn.execute("INSERT INTO task (title, owner, state, created_at, updated_at) VALUES ('x', ?, 'working', 1, 1)", (SID,)).lastrowid
    bound = top_message.binding(conn, tasks.get(conn, tid))
    payload = {"binding": {"task": tid, "epoch": bound["epoch"]}, "replyTo": None, "body": "계속"}
    if state == "closed":
        with pytest.raises(top_web_write.Rejected):
            top_web_write._input(conn, SID, payload, now, "request")
        assert world["queued"] == []
    else:
        assert top_web_write._input(conn, SID, payload, now, "request")["input"] == "ok"
        assert [(sid, body) for sid, body, _ in world["queued"]] == [(SID, "계속")]


def test_sender_is_told_that_the_tab_is_closed(world):
    assert "--to new" in codextab.send_notice(world["conn"], "handoff", "session", SID)
    assert codextab.send_notice(world["conn"], "handoff", "session", "disp") is None
    world["tree"] = []
    codextab.reset()
    assert codextab.send_notice(world["conn"], "handoff", "session", SID) is None


@pytest.mark.parametrize("waiting", [True, False])
def test_watchdog_says_why_the_message_is_not_picked_up(world, waiting):
    conn = world["conn"]
    rest(world)
    mid = handoff(world)
    if waiting:
        waittab.mark(conn, SID, "permission", world["now"] - 100, move=False)
    alerts = []
    for later in (2000, 4000, 6000, 8000):
        alerts += watchdog.check(conn, world["now"] + later)
    texts = [a.text for a in alerts if a.message_id == mid]
    assert texts and all("stoner 가 닫은 Codex 탭" in x and "/pending" not in x for x in texts)
    assert world["queued"] == []


def test_nudge_does_not_wake_a_closed_tab_unseen(world, monkeypatch):
    """lease 가 만료된 일의 담당을 깨우는 길 (lease_failover._default_wake)."""
    from stoner import lease_failover
    rest(world)
    handoff(world)
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {SID: {"pane_id": "w31:p2", "agent_status": "idle"}})
    assert lease_failover._default_wake(world["conn"])(SID) is False
    assert world["queued"] == []


def work(w, state="working", owner=SID):
    with w["conn"] as conn:
        return tasks.add(conn, "리뷰", w["now"] - 200, owner=owner, state=state)


def type_in(w, tid, body="이어서 확인해 줘"):
    task = tasks.get(w["conn"], tid)
    return top_web_write.save(f"/api/sessions/{SID}/input", {"binding": top_message.binding(w["conn"], task), "replyTo": task.handoff_id, "body": body},
                              request_id="a0011111-2222-4333-9555-000000000004")


def test_direct_input_does_not_resume_a_closed_tab(world, monkeypatch):
    monkeypatch.setattr(adapters, "codex_cli", lambda: CODEX)
    tid = work(world)
    assert not top_web_data.can_input(world["conn"], SID, world["now"])
    with pytest.raises(top_web_write.Rejected) as refused:
        type_in(world, tid)
    assert refused.value.code == "targetChanged" and not world["queued"]


def test_direct_input_reaches_a_tab_that_is_open_again(world, monkeypatch):
    monkeypatch.setattr(adapters, "codex_cli", lambda: CODEX)
    tid = work(world)
    world["ps"].append((TUI, 1, "ttys009", f"{CODEX} resume {SID}"))
    assert type_in(world, tid)["input"] == "ok" and len(world["queued"]) == 1


def test_direct_input_looks_for_the_tab_before_it_takes_the_write_lock(world, monkeypatch):
    monkeypatch.setattr(adapters, "codex_cli", lambda: CODEX)
    tid, free = work(world), []

    def tree_read(exe):
        with closing(sqlite3.connect(store.db_path(), timeout=0)) as other:
            try:
                other.execute("BEGIN IMMEDIATE")
                free.append(True)
            except sqlite3.OperationalError:
                free.append(False)
        return world["tree"]

    monkeypatch.setattr(waittab, "_tree", tree_read)
    with pytest.raises(top_web_write.Rejected):
        type_in(world, tid)
    assert free and all(free)


def shown_waits(w):
    rows = top_web_data._responses(w["conn"], w["now"], None)[1]
    board = top_board.snapshot(w["conn"], w["now"], rows)
    return len(rows), [card["id"] for card in board["cards"] if card["column"] == "mine"]


def test_web_leaves_out_the_ghost_wait_that_pending_leaves_out(world):
    handoff(world, "completed")
    assert wait(world) == "열린 확인 창 없음"
    assert shown_waits(world) == (0, [])


def test_web_keeps_the_wait_of_a_closed_tab_with_unfinished_work(world):
    handoff(world, "accepted")
    assert "열린 탭 없음" in wait(world)
    assert shown_waits(world)[0] == 1


def test_web_keeps_the_wait_of_a_tab_that_may_be_open(world):
    handoff(world, "completed")
    with world["conn"] as conn:
        conn.execute("UPDATE spawned_work SET closed_at = NULL")
    wait(world)
    assert shown_waits(world)[0] == 1


def beside(w, body="뭐해", **more):
    """보드의 대화 칸에서, 세션이 묻고 있는 동안 질문과 별개로 보낸 말 ('지금 묻고 있는 것의 답이 아님')."""
    return top_web_write.save("/api/messages", {"to": SID, "subject": "", "body": body, "mode": "send", "aside": True, "sure": True, **more},
                              request_id="a0011111-2222-4333-9555-000000000005")


def resting(w):
    """탭을 stoner 가 닫지 않아 codextab.closed 로는 막히지 않는, 쉬는 Codex."""
    hook.handle("codex", {"session_id": SID, "hook_event_name": "Stop", "cwd": "/tmp"}, w["now"] - 50)
    with w["conn"] as conn:
        conn.execute("UPDATE spawned_work SET closed_at = NULL")
    waittab.mark(w["conn"], SID, "permission", w["now"] - 40, move=False)


def pushed(w):
    with w["conn"] as conn:
        adapters.push(conn, time.time(), {})
    return w["queued"]


def test_words_beside_an_old_question_do_not_wake_a_finished_worker(world):
    with world["conn"] as conn:  # 일을 받아 끝냄
        mailbox.mark_delivered(conn, [handoff(world, "completed")], SID, "hook-inject", world["now"] - 190)
    resting(world)
    sent = beside(world)
    assert sent["resting"] is True
    assert [m.id for m in mailbox.pending_for(world["conn"], SID, time.time())] == [sent["id"]]
    assert world["conn"].execute("SELECT subject, body, priority FROM message WHERE id = ?", (sent["id"],)).fetchone() == \
        ("지금 묻고 있는 것의 답이 아님", "뭐해", "normal")
    assert not pushed(world)
    assert beside(world) == sent  # 응답을 잃고 다시 보내도 같은 답


@pytest.mark.parametrize("case", ["unfinished", "not-a-worker", "dispatcher"])
def test_words_beside_a_question_still_wake_the_others(world, case):
    handoff(world, "accepted" if case == "unfinished" else "completed")
    resting(world)
    with world["conn"] as conn:
        if case == "not-a-worker":
            conn.execute("DELETE FROM spawned_work")
        elif case == "dispatcher":
            conn.execute("INSERT INTO session_role(role, session_id, assigned_at) VALUES ('dispatcher', ?, 1)", (SID,))
    sent = beside(world)
    assert "resting" not in sent
    assert world["conn"].execute("SELECT priority FROM message WHERE id = ?", (sent["id"],)).fetchone() == ("wake",)


def test_words_beside_a_question_reach_an_unfinished_worker(world):
    """위 시험의 대조군: 같은 조건에서 일이 남아 있으면 깨움."""
    with world["conn"] as conn:
        mailbox.mark_delivered(conn, [handoff(world, "accepted")], SID, "hook-inject", world["now"] - 190)
    resting(world)
    beside(world)
    assert len(pushed(world)) == 1


def test_a_plain_message_still_wakes_a_finished_worker(world):
    """묻고 있지 않은 세션에 보낸 말은 그 세션에 시키는 일임."""
    handoff(world, "completed")
    resting(world)
    waittab.clear(world["conn"], SID, world["now"] - 30)
    sent = beside(world, "이어서 README 도 봐 줘")
    assert "resting" not in sent
    assert world["conn"].execute("SELECT priority FROM message WHERE id = ?", (sent["id"],)).fetchone() == ("wake",)
