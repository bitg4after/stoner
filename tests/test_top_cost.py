"""top 갱신이 기록 양에 비례해 무거워지지 않는지. 시간은 바쁜 컴퓨터에서 흔들려 SQLite 가 한 일의 양(VM 단계)으로 봄."""
import json
import os
import random
import threading
import time

import pytest

from stoner import agents, goals, report, store, tags, tasks, top, top_board, top_clean, top_tools

NOW = 1_800_000_000.0
SIDS = [f"{i:08d}-0000-0000-0000-000000000000" for i in range(6)]
STEP = 10
# 색인을 쓰라는 표시가 없는 같은 질의. 결과가 이것과 같아야 함
PLAIN = ("WITH root(id) AS (SELECT ?1 UNION SELECT f.message_id FROM task_followup f JOIN task t ON t.id = f.task_id WHERE t.handoff_id = ?1), "
         "asked(id) AS (SELECT id FROM root UNION SELECT m.id FROM message m JOIN root ON m.reply_to = root.id WHERE m.kind = 'reply' AND m.sender = ?2), "
         "told(id) AS (SELECT id FROM root UNION SELECT m.id FROM message m JOIN asked ON m.reply_to = asked.id WHERE m.sender = 'user' AND m.to_value = ?2) "
         "SELECT m.body FROM message m JOIN told ON m.reply_to = told.id WHERE m.kind = 'reply' AND m.sender = ?2 "
         "ORDER BY m.created_at DESC, m.rowid DESC LIMIT 1")


@pytest.fixture
def conn():
    c = store.connect()
    yield c
    c.close()


def fill(conn, count: int, start: int = 0) -> None:
    """답장이 답장에 이어지는 메시지들. 같은 시각도 섞음."""
    rng = random.Random(start)
    rows = []
    for i in range(start, start + count):
        sender, kind = rng.choice([*SIDS, "user", "user"]), rng.choice(["reply", "reply", "event", "handoff"])
        parent = f"m{rng.randrange(max(0, i - 12), i)}" if i and rng.random() < .8 else None
        rows.append((f"m{i}", kind, sender, rng.choice(SIDS), f"body {i}", parent, "open", NOW + i // 3))
    conn.executemany("INSERT INTO message (id, kind, sender, to_type, to_value, body, reply_to, state, created_at) "
                     "VALUES (?, ?, ?, 'session', ?, ?, ?, ?, ?)", rows)
    conn.commit()


def steps(conn, run) -> int:
    count = [0]

    def tick():
        count[0] += 1

    conn.set_progress_handler(tick, STEP)
    try:
        run()
    finally:
        conn.set_progress_handler(None, 0)
    return count[0] * STEP


def test_the_last_reply_is_the_same_as_without_the_index_hints(conn):
    fill(conn, 600)
    for i in range(0, 600, 20):
        conn.execute("INSERT INTO task (id, handoff_id, title, owner, state, created_at, updated_at) VALUES (?, ?, 't', ?, 'working', ?, ?)",
                     (i + 1, f"m{i}", SIDS[i % 6], NOW, NOW))
        conn.execute("INSERT INTO task_followup (message_id, task_id, created_at) VALUES (?, ?, ?)", (f"m{i + 7}", i + 1, NOW))
    query, found = tasks._REPLIES.format(column="m.body"), 0
    direct, through = "SELECT body FROM message WHERE reply_to = ? AND kind = 'reply' AND sender = ? ORDER BY created_at DESC, rowid DESC LIMIT 1", 0
    for i in range(600):
        for sid in SIDS:
            expected = conn.execute(PLAIN, (f"m{i}", sid)).fetchone()
            assert conn.execute(query, (f"m{i}", sid)).fetchone() == expected, (i, sid)
            found += expected is not None
            through += expected != conn.execute(direct, (f"m{i}", sid)).fetchone()
    assert found > 100 and through > 10  # 바로 온 회신뿐 아니라 내 답·후속 지시를 거쳐 온 회신도


@pytest.mark.parametrize("column", ["m.body", "m.created_at"])
def test_finding_the_last_reply_does_not_read_the_whole_mailbox(conn, column):
    """답장 색인이 있는데도 할 일마다 message 를 통째로 훑어 top 갱신 한 번이 3초였음."""
    def look():
        for i in range(0, 300, 10):
            for sid in SIDS:
                conn.execute(tasks._REPLIES.format(column=column), (f"m{i}", sid)).fetchone()

    fill(conn, 400)
    small = steps(conn, look)
    fill(conn, 3600, start=400)
    assert small > 0
    assert steps(conn, look) < small * 1.2


def history(conn, start: int, stop: int, now: float) -> None:
    """지난 기록: 끝난 세션·할 일, 만료된 메시지, 태그 붙은 handoff, 그 뒤의 작업."""
    for i in range(start, stop):
        sid, at, path = f"old{i}", now - 9 * 86400 - i, f"/w/old{i}"
        conn.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at, ended_at, title) VALUES (?, 'claude', ?, ?, ?, ?)",
                     (sid, at - 60, at, at, f"old {i}"))
        conn.execute("INSERT INTO worktree (path, repo, work_unit_id, tier, reasons, last_active_at, first_seen_at, last_seen_at, removed_at, is_base) "
                     "VALUES (?, 'r', ?, 'x', '[]', ?, ?, ?, ?, 0)", (path, f"untracked:{path}", at, at, at, at))
        conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, worked_at) VALUES (?, ?, ?, ?, ?)",
                     (sid, path, at, at, at))
        conn.execute("INSERT INTO message (id, kind, sender, to_type, to_value, body, state, tags, created_at, expires_at) "
                     "VALUES (?, 'handoff', 'user', 'session', ?, 'b', 'completed', '[\"old\"]', ?, ?)", (f"h{i}", sid, at - 30, at + 60))
        conn.execute("INSERT INTO delivery (message_id, session_id, adapter, status, delivered_at) VALUES (?, ?, 'hook-inject', 'delivered', ?)",
                     (f"h{i}", sid, at - 29))
        conn.execute("INSERT INTO task (id, handoff_id, title, owner, state, created_at, updated_at, done_at) VALUES (?, ?, 't', ?, 'done', ?, ?, ?)",
                     (1000 + i, f"h{i}", sid, at, at, at))
        conn.execute("INSERT INTO task_tag (task_id, tag, created_at) VALUES (?, 'old', ?)", (1000 + i, at))
        conn.execute("INSERT INTO assignment (task_id, epoch, session_id, handoff_id, assigned_at, ended_at) VALUES (?, 1, ?, ?, ?, ?)",
                     (1000 + i, sid, f"h{i}", at, at))
        conn.execute("INSERT INTO event_log (ts, kind, summary, source) VALUES (?, 'unit_created', 's', 'sync')", (at,))
    conn.commit()


def working(conn, now: float) -> None:
    """지금 일하는 세션 셋과 그 할 일."""
    for i in range(3):
        sid, path = f"live{i}", f"/w/live{i}"
        conn.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at, last_prompt_at, title) VALUES (?, 'codex', ?, ?, ?, ?)",
                     (sid, now - 900, now - 5, now - 300, f"live {i}"))
        conn.execute("INSERT INTO worktree (path, repo, work_unit_id, tier, reasons, last_active_at, first_seen_at, last_seen_at, is_base) "
                     "VALUES (?, 'r', ?, 'x', '[]', ?, ?, ?, 0)", (path, f"untracked:{path}", now, now, now))
        conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, worked_at) VALUES (?, ?, ?, ?, ?)",
                     (sid, path, now - 500, now - 5, now - 5))
        conn.execute("INSERT INTO message (id, kind, sender, to_type, to_value, body, state, tags, created_at, expires_at) "
                     "VALUES (?, 'handoff', 'user', 'session', ?, 'b', 'accepted', '[\"new\"]', ?, ?)", (f"n{i}", sid, now - 800, now + 900))
        conn.execute("INSERT INTO task (id, handoff_id, title, owner, state, created_at, updated_at) VALUES (?, ?, 't', ?, 'working', ?, ?)",
                     (i + 1, f"n{i}", sid, now - 800, now - 800))
    conn.commit()


def test_settle_writes_only_what_is_missing(conn):
    now = time.time()
    working(conn, now)
    history(conn, 0, 20, now)
    tags.settle(conn, now - 86400)  # 최근에 작업한 세션만
    assert tags.read_by_unit(conn) == {f"untracked:/w/live{i}": ["new"] for i in range(3)}
    tags.settle(conn)
    assert len(tags.read_by_unit(conn)) == 23
    assert tags.read_by_unit(conn, ["untracked:/w/old3"]) == {"untracked:/w/old3": ["old"]}
    before = conn.total_changes
    other = store.connect()
    other.execute("BEGIN IMMEDIATE")  # 다른 프로세스가 쓰는 중이어도 붙일 것이 없으면 기다리지 않음
    try:
        conn.execute("PRAGMA busy_timeout = 0")
        tags.settle(conn)
    finally:
        other.rollback()
        other.close()
    assert conn.total_changes == before


def test_the_board_and_settle_do_not_grow_with_finished_work(conn):
    now = time.time()
    working(conn, now)

    def look():
        tasks.board(conn, now, recent=5)
        tags.settle(conn, now - 86400)

    history(conn, 0, 200, now)
    look()
    small = steps(conn, look)
    history(conn, 200, 2000, now)
    assert small > 0
    assert steps(conn, look) - small < 1800 * 20  # 지난 기록 한 건마다 다시 찾으면 수백 단계


def test_follow_ups_of_other_tasks_are_not_read(conn):
    fill(conn, 50)
    query = tasks._REPLIES.format(column="m.body")
    small = steps(conn, lambda: [conn.execute(query, ("m1", SIDS[0])).fetchone() for _ in range(20)])
    conn.executemany("INSERT INTO task_followup (message_id, task_id, created_at) VALUES (?, ?, 0)", [(f"f{i}", 5000 + i) for i in range(3000)])
    assert steps(conn, lambda: [conn.execute(query, ("m1", SIDS[0])).fetchone() for _ in range(20)]) < small * 1.2


@pytest.fixture
def app(conn, monkeypatch):
    monkeypatch.setattr(agents, "live_sessions", lambda: agents.LiveSessions({f"live{i}": 0 for i in range(3)}, {"claude", "codex"}))
    working(conn, time.time())
    return top.App("/w", 5)


def counted(monkeypatch, run) -> int:
    """run 이 여는 모든 연결의 VM 단계."""
    count, connect = [0], store.connect

    def tick():
        count[0] += 1

    def opened(*args, **kwargs):
        c = connect(*args, **kwargs)
        c.set_progress_handler(tick, STEP)
        return c

    with monkeypatch.context() as m:
        m.setattr(store, "connect", opened)
        run()
    return count[0] * STEP


def test_a_refresh_does_not_grow_with_finished_work(conn, app, monkeypatch):
    history(conn, 0, 200, time.time())
    app.reload()
    app.reload()  # 태그를 처음부터 맞추는 것은 여기서 끝남
    small = counted(monkeypatch, app.reload)
    history(conn, 200, 2000, time.time())
    grown = counted(monkeypatch, app.reload)
    # 지난 기록 한 건에 몇 단계(표를 한 번 지나가는 정도)까지만. 건마다 다시 찾거나 쓰면 수백 단계
    assert 0 < grown - small < 1800 * 40, (small, grown)


def test_nothing_is_read_again_until_the_database_changes(conn, app, monkeypatch):
    app.reload()
    app.reload()
    reads = []
    reload = app.reload
    monkeypatch.setattr(app, "reload", lambda: (reads.append(1), reload()))
    for _ in range(3):
        app.last = 0.0
        app.refresh()
        assert app.last > 0  # 아래 줄의 시각은 계속 감
    assert reads == []
    conn.execute("UPDATE task SET title = 'renamed' WHERE id = 1")
    conn.commit()
    app.refresh()
    assert len(reads) == 1 and any("renamed" in item.text for item in app.sections[1].items)
    app.refresh()
    assert len(reads) == 1
    app.read_at -= app.QUIET_RELOAD  # '3분 전'·기한·끝난 프로세스는 DB 가 그대로여도 달라짐
    app.refresh()
    assert len(reads) == 2


def test_a_replaced_database_file_is_read_again(conn, app, tmp_path):
    app.reload()
    app.reload()
    path = store.db_path()
    import sqlite3
    copy = sqlite3.connect(tmp_path / "copy.sqlite")
    conn.backup(copy)
    copy.execute("UPDATE task SET title = 'restored' WHERE id = 1")
    copy.commit()
    copy.close()
    for suffix in ("-wal", "-shm"):
        path.with_name(path.name + suffix).unlink(missing_ok=True)
    (tmp_path / "copy.sqlite").replace(path)
    app.refresh()
    assert any("restored" in item.text for item in app.sections[1].items)


def test_live_only_drops_just_the_finished_sessions(conn):
    now = time.time()
    working(conn, now)
    history(conn, 0, 20, now)
    conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at) VALUES ('live1', '/w/old4', ?, ?)", (now, now))
    live = agents.LiveSessions({"live0": 0, "live1": 0, "old7": 0}, {"claude", "codex"})  # old7: 종료 기록이 있어도 프로세스가 있음
    *rest, every = report._load(conn, live)
    *same, only = report._load(conn, live, live_only=True)
    assert same == rest
    assert json.dumps(only) == json.dumps({path: found for path, by_sid in every.items()
                                           if (found := {sid: s for sid, s in by_sid.items() if s["live"]})})
    assert sorted(only) == ["/w/live0", "/w/live1", "/w/old4", "/w/old7"]


def test_a_tag_added_later_to_an_old_handoff_shows_at_once(conn):
    now = time.time()
    working(conn, now)
    history(conn, 0, 5, now)
    tags.settle(conn, now - 86400)
    assert "untracked:/w/old3" not in tags.read_by_unit(conn)
    with conn:
        tags.add_task(conn, 1003, ["late"], now, None)  # 9일 전에 일한 세션이 받은 할 일
    tags.settle(conn, now - 86400)
    assert "late" in tags.read_by_unit(conn)["untracked:/w/old3"]
    conn.execute("DELETE FROM delivery WHERE message_id = 'h4'")  # 배달 기록이 없어도 받는 세션은 앎
    with conn:
        tags.add_task(conn, 1004, ["late"], now, None)
    tags.settle(conn, now - 86400)
    assert "late" in tags.read_by_unit(conn)["untracked:/w/old4"]


def test_sessions_seen_at_the_same_time_keep_one_order(conn, monkeypatch):
    now = time.time()
    monkeypatch.setattr(agents, "live_sessions", lambda: agents.LiveSessions({f"live{i}": 0 for i in range(3)}, {"claude", "codex"}))
    working(conn, now)
    conn.execute("UPDATE session_worktree SET rowid = 100 - rowid")  # 기록된 차례와 상관없이
    conn.commit()
    section = top.session_work_sections(conn, now, "/w", None, 40)[0]
    assert [item.ref for item in section.items if item.kind == "session"] == ["live0", "live1", "live2"]


def test_replies_of_finished_tasks_are_looked_up_only_where_they_show(conn, monkeypatch):
    now = time.time()
    working(conn, now)
    history(conn, 0, 8, now)
    with conn:
        conn.execute("UPDATE task SET done_at = ?, updated_at = ? WHERE id >= 1000", (now - 60, now - 60))
        conn.executemany("INSERT INTO message (id, kind, sender, to_type, to_value, body, reply_to, state, created_at) "
                         "VALUES (?, 'reply', ?, 'session', 'user', ?, ?, 'open', ?)", [(f"r{i}", f"old{i}", f"result {i}", f"h{i}", now - 90) for i in range(8)])
    looked, find = [], tasks._reply
    monkeypatch.setattr(tasks, "_reply", lambda c, task: (looked.append(task.id), find(c, task))[1])

    def finished(run):
        looked.clear()
        return run(), sum(task_id >= 1000 for task_id in looked)

    text, count = finished(lambda: tasks.render(conn, now))
    assert "#1007" in text and count == 0
    assert finished(lambda: top.task_tags(conn, now)) == (["old"], 0)
    assert finished(lambda: top.task_section(conn, now, "working"))[1] == 0
    section, count = finished(lambda: top.task_section(conn, now))
    assert count == 8 and {f"result {i}" for i in range(8)} <= {(item.sub or "").rpartition(": ")[2] for item in section.items}
    data = json.loads(tasks.as_json(conn, now))
    assert sorted(task["note"] for task in data["recent_done"]) == [f"result {i}" for i in range(8)]


def test_a_card_keeps_the_goal_of_a_task_finished_days_ago(conn, monkeypatch):
    """할 일 태그를 보이는 할 일 것만 읽음. PR 이 열린 세션의 카드는 더 오래된 할 일을 가리킴."""
    now = time.time()
    working(conn, now)
    with conn:
        goals.add(conn, "aim", "a goal", "2999-12-31", ("r",), now)
        conn.execute("UPDATE task SET state = 'done', done_at = ?, updated_at = ? WHERE id = 1", (now - 5 * 86400, now - 5 * 86400))
        tags.add_task(conn, 1, ["aim"], now, None)
    monkeypatch.setattr(top_board, "_open_prs", lambda *_: {"live0": [("https://github.com/o/r/pull/1", now - 60)]})
    card = next(card for card in top_board.snapshot(conn, now, [])["cards"] if card.get("session") == "live0")
    assert card["past"] and card["task"] == 1 and card["goals"] == ["aim"]


def shown(app) -> str:
    return "\n".join(line if isinstance(line, str) else line.text for line in app.detail[1])


def test_the_cleanup_screen_follows_its_judgment(app):
    """판정은 다른 프로세스가 파일에만 적음. DB 만 보면 '판정 중… N초' 에 최대 30초 멈춰 있었음."""
    started = time.time() - 7
    top_clean.save({"state": "running", "started_at": started, "pid": os.getpid(), "items": [], "selected": [], "results": []})
    app.reload()
    app.open_detail("clean", "")
    app.refresh()
    assert top_clean.t("판정 중… {n}초", n=7) in shown(app)
    top_clean.save({"state": "running", "started_at": started - 5, "pid": os.getpid(), "items": [], "selected": [], "results": []})
    app.refresh()
    assert top_clean.t("판정 중… {n}초", n=12) in shown(app)  # 초도 계속 감
    top_clean.save({"state": "failed", "started_at": started, "error": "boom", "items": [], "selected": [], "results": []})
    app.refresh()
    assert top_clean.t("실패: {msg}", msg="boom") in shown(app)


@pytest.mark.parametrize("name", ["doctor", "ai"])
def test_a_finished_tool_shows_at_the_next_refresh(app, monkeypatch, name):
    monkeypatch.setattr(top_tools, "RESULTS", {name: "old result"})
    monkeypatch.setattr(top_tools, "RUNNING", set())
    app.settings_page = "tools"
    app.reload()
    app.open_detail("tool", name)
    go = threading.Event()
    top_tools.start(name, lambda: (go.wait(5), "new result")[1])
    app.refresh()
    settings = next(section for section in app.sections if any(item.ref == name for item in section.items))
    assert "old result" in shown(app) and any(top.t("실행 중…") in item.text for item in settings.items)
    go.set()
    while name in top_tools.RUNNING:
        time.sleep(.01)
    app.refresh()
    assert "new result" in shown(app)
    settings = next(section for section in app.sections if any(item.ref == name for item in section.items))
    assert not any(top.t("실행 중…") in item.text for item in settings.items)  # 상세를 닫으면 보이는 목록도
    reads = []
    monkeypatch.setattr(app, "reload", lambda: reads.append(1))
    app.refresh()
    assert reads == []  # 결과를 펼쳐 둔 것만으로는 다시 읽지 않음
