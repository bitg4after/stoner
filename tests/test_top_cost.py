"""top 갱신이 기록 양에 비례해 무거워지지 않는지. 시간은 바쁜 컴퓨터에서 흔들려 SQLite 가 한 일의 양(VM 단계)으로 봄."""
import random

import pytest

from stoner import store, tasks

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
