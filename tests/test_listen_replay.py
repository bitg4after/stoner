"""listen 본체(받기·라우팅·관리·채널 발송) 재생 기록.

정해진 시나리오를 FakeChannel 로 돌려 채널에 보낸 글, 로그, DB 상태(메시지·전달·발송·받은 말·메모·역할)를
golden 파일과 비교함. 메시지 ID 같은 무작위 값은 처음 나온 순서대로 #1, #2 … 로 바꿔서 비교함.
listen 경로의 성능 변경(인덱스·Rust 이식 등)이 동작을 바꾸지 않았는지 확인하는 용도.
golden 다시 만들기: STONER_REGEN_GOLDEN=1 pytest tests/test_listen_replay.py
"""
import json
import os
import random
import re
from pathlib import Path

import pytest

from stoner import agents, hook, ingress, mailbox, store
from stoner.channels import Inbound

GOLDEN = Path(__file__).parent / "golden" / "listen_replay.json"
OWNER = "111"
DISP = "d0000000-0000-4000-8000-000000000001"
WORKER = "w0000000-0000-4000-8000-000000000002"
IDLE = "i0000000-0000-4000-8000-000000000003"



class Channel:
    name = "telegram"

    def __init__(self):
        self.queue: list[Inbound] = []
        self.sent: list[list] = []
        self._next = 900

    def receive(self, cursor, timeout):
        items, self.queue = self.queue, []
        return items, str(int(cursor or 0) + len(items))

    def reply(self, thread_ref, text, reply_to_ext, footer=None, files=()):
        self.sent.append(["reply", thread_ref, text, reply_to_ext, footer, list(files)])
        self._next += 1
        return f"{thread_ref}:{self._next}"


def _live(pids):
    return agents.LiveSessions(pids=dict(pids), agents={"claude", "codex"})


def _msg(n, text, author=OWNER, private=True, reply_to=None):
    return Inbound("telegram", f"55:{n}", "55", author, "me", text, reply_to, False, private)


class Normalizer:
    """DB 의 메시지 ID(무작위)를 만든 순서대로 #1, #2 … 로 바꿈. 숫자뿐인 ID 도 빠짐없이 바뀌게 실제 ID 목록으로 찾음."""

    def __init__(self, ids: list[str]):
        self.ids = {mid: f"#{n}" for n, mid in enumerate(ids, 1)}
        self.re = re.compile(r"(?<![0-9a-f])(" + "|".join(map(re.escape, ids)) + r")(?![0-9a-f])") if ids else None

    def __call__(self, value):
        if isinstance(value, str):
            return self.re.sub(lambda m: self.ids[m.group(1)], value) if self.re else value
        if isinstance(value, (list, tuple)):
            return [self(v) for v in value]
        if isinstance(value, float):
            return round(value, 3)
        return value


TABLES = {
    "message": "SELECT id, kind, sender, to_type, to_value, subject, body, reply_to, priority, state, created_at, "
               "expires_at FROM message ORDER BY rowid",
    "delivery": "SELECT message_id, session_id, adapter, status, delivered_at, acked_at FROM delivery ORDER BY rowid",
    "outbound": "SELECT message_id, channel, thread_ref, external_id, status, attempts, error, updated_at "
                "FROM outbound ORDER BY rowid",
    "inbound": "SELECT channel, external_id, thread_ref, author_id, reply_to_ext, status, message_id, memo_id, "
               "received_at, text FROM inbound ORDER BY rowid",
    "memo": "SELECT id, body, author, work_unit_id, kind, source, done_at FROM memo ORDER BY rowid",
    "session_role": "SELECT role, session_id, assigned_at FROM session_role ORDER BY rowid",
}


def replay(monkeypatch) -> dict:
    """시나리오를 돌리고 정규화한 기록을 돌려줌."""
    rnd = random.Random(1)
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    monkeypatch.setattr(ingress, "spawn", lambda *a, **k: None)
    live = {"pids": {DISP: 101, WORKER: 102}}
    monkeypatch.setattr(agents, "live_sessions", lambda: _live(live["pids"]))
    conn = store.connect()
    with conn:
        store.set_setting(conn, "telegram_allowed_users", OWNER)
    for sid, now in ((DISP, 10.0), (WORKER, 11.0), (IDLE, 12.0)):
        hook.handle("claude", {"session_id": sid, "hook_event_name": "SessionStart", "cwd": "/tmp"}, now)
    with conn:
        ingress.assign(conn, DISP, 20.0)
    ch = Channel()
    logs: list[str] = []
    log = logs.append
    steps: list = []

    def step(*items, now):
        ch.queue.extend(items)
        cursor = ingress.get_cursor(conn, ch.name)
        got, new_cursor = ch.receive(cursor, 0)
        done = ingress.ingest(conn, got, new_cursor, ch.name, now)
        ingress._reply_direct(ch, done, log=log, conn=conn)
        steps.append([[m.external_id, r.status, r.message_id, r.memo_id] for m, r in done])

    state = ingress.ManageState()

    def manage(now):
        snap = agents.LiveSessionSnapshot()
        ingress.manage(conn, ch, now, state, live=snap, log=log)
        ingress.settings_watch(conn, ch, state, log=log)
        ingress.watch(conn, ch, now, live=snap, log=log)
        ingress.flush_outbound(conn, ch, now, log=log)
        ingress.flush_peer(conn, ch, now, log=log)
        ingress.sync_reactions(conn, ch, now, log=log)

    # 1) 받은 말: 일반·메모·메모 목록·낯선 사람·그룹·중복
    step(_msg(1, "배포 상태 확인해줘"), _msg(2, "/memo ABC-12 입금 한도"), now=100.0)
    step(_msg(3, "/memos"), _msg(4, "hi", author="999"), _msg(5, "group", private=False), now=101.0)
    step(_msg(1, "배포 상태 확인해줘"), now=102.0)
    # 2) 세션·역할·채널 주소 메시지 (같은 시각 묶음 포함: ORDER BY created_at 동률 순서 확인)
    with conn:
        for i in range(6):
            mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=WORKER,
                         body=f"작업 {i}", now=110.0 + (i // 3))
            mailbox.send(conn, kind="event", sender=WORKER, to_type="session", to_value=IDLE,
                         body=f"알림 {i}", now=110.0, priority="wake")
            mailbox.send(conn, kind="handoff", sender="user", to_type="role", to_value="dispatcher",
                         body=f"역할 {i}", now=112.0 + (i % 2))
            mailbox.send(conn, kind="event", sender=DISP, to_type="channel", to_value="telegram",
                         body=f"채널 {i} " + "x" * rnd.randint(0, 40), now=113.0 + (i % 2))
    manage(120.0)
    # 3) 채널 회신에 답장 (reply_to_ext 로 대화 찾기)
    ext = ch.sent[-1][1] + ":" + str(ch._next)
    step(_msg(6, "확인했어", reply_to=ext), now=130.0)
    manage(131.0)
    # 4) dispatcher 가 죽음 → 관리 회차가 알림·재지정 판단
    live["pids"] = {WORKER: 102}
    for now in (200.0, 210.0, 200.0 + ingress.SPAWN_GRACE + 1):
        manage(now)
    step(_msg(7, "아직 처리 중?"), now=400.0)
    manage(401.0)

    norm = Normalizer([r[0] for r in conn.execute("SELECT id FROM message ORDER BY rowid")])
    dump = {name: [norm(list(r)) for r in conn.execute(sql)] for name, sql in TABLES.items()}
    conn.close()
    return {"steps": norm(steps), "sent": norm(ch.sent), "log": norm(logs), "db": dump}


def test_listen_replay_matches_golden(monkeypatch):
    got = json.loads(json.dumps(replay(monkeypatch), ensure_ascii=False))
    if os.environ.get("STONER_REGEN_GOLDEN"):
        GOLDEN.parent.mkdir(exist_ok=True)
        GOLDEN.write_text(json.dumps(got, ensure_ascii=False, indent=1) + "\n")
        pytest.skip("golden 다시 만듦")
    want = json.loads(GOLDEN.read_text())
    for key in want:
        assert got[key] == want[key], key
    assert got.keys() == want.keys()


# ---------- 관리 회차 질의: 인덱스 전후 같은 결과 ----------
# 바꾸기 전 질의 원문 (idx_message_addr·idx_message_user 를 넣기 전). 같은 데이터에서 새 질의와 행·순서가 같아야 함
OLD_OUTBOUND = (
    "SELECT m.id, m.sender, m.body, m.reply_to, COALESCE(o.attempts, 0) FROM message m "
    "LEFT JOIN outbound o ON o.message_id = m.id WHERE m.to_type = 'channel' AND m.to_value = ? "
    "AND (m.expires_at IS NULL OR m.expires_at > ?) "
    "AND (o.message_id IS NULL OR (o.status = 'failed' AND o.attempts < ?)) ORDER BY m.created_at")
OLD_PEER_EXPIRED = (
    "SELECT m.id, m.to_value, o.resolved_user, o.resolved_name, o.thread_ref, o.external_id FROM message m "
    "JOIN outbound o ON o.message_id = m.id WHERE m.to_type = 'user' AND o.status = ? "
    "AND m.expires_at IS NOT NULL AND m.expires_at <= ?")
OLD_WAITING = ("SELECT id, created_at FROM message WHERE to_type = 'role' AND to_value = ? "
               "AND (expires_at IS NULL OR expires_at > ?) ORDER BY created_at")
NEW_INDEXES = ("idx_message_addr", "idx_message_user")


def _old_undelivered(conn, sid, now):
    agent = "COALESCE((SELECT agent FROM agent_session WHERE session_id = ?1), 'claude')"
    return conn.execute(
        "SELECT id, created_at FROM message m WHERE to_type = 'session' AND to_value = ?1 AND sender != ?1 "
        "AND (expires_at IS NULL OR expires_at > ?2) AND (priority = 'wake' OR kind IN ('handoff', 'reply')) "
        f"AND {mailbox.GUARD_DELIVERY_SQL.format(agent=agent)} "
        "AND NOT EXISTS (SELECT 1 FROM delivery d WHERE d.message_id = m.id AND d.session_id = ?1) "
        "ORDER BY created_at", (sid, now)).fetchall()


def _fill(conn, rnd, n=4000):
    """주소·시각이 겹치는(같은 created_at 이 많은) 메시지와 발송·전달 기록. 행 삽입 순서와 시각 순서도 섞음."""
    sids = [f"s{i:07d}-0000-4000-8000-000000000000" for i in range(30)]
    conn.executemany("INSERT INTO agent_session(session_id, agent, start_cwd, started_at, last_seen_at) "
                     "VALUES (?, ?, '/tmp', 1, 1)", [(s, "codex" if i % 4 == 0 else "claude") for i, s in enumerate(sids)])
    msgs, outs, dels, guards = [], [], [], []
    for i in range(n):
        mid = f"{i:08x}"
        to_type = rnd.choice(["session", "session", "role", "channel", "user", "broadcast"])
        to_value = {"session": rnd.choice(sids), "role": rnd.choice(["dispatcher", "reviewer"]),
                    "channel": rnd.choice(["telegram", "slack"]), "user": rnd.choice(["alice", "bob"]),
                    "broadcast": "all"}[to_type]
        created = float(rnd.randint(0, 60))  # 동률 많음
        expires = rnd.choice([None, created + 30, created + 1000])
        msgs.append((mid, rnd.choice(["handoff", "reply", "event"]), rnd.choice(sids + ["user"]), to_type, to_value,
                     "body", rnd.choice(["normal", "wake"]), "open", created, expires))
        if to_type in ("channel", "user") and rnd.random() < 0.6:
            outs.append((mid, "telegram", "55", f"55:{i}", rnd.choice(["sent", "failed", "confirm", "approved",
                                                                        "unconfirmed"]), rnd.randint(0, 6), created))
        if to_type == "session" and rnd.random() < 0.3:
            dels.append((mid, to_value if rnd.random() < 0.8 else rnd.choice(sids), "hook", "delivered", created))
        if rnd.random() < 0.1:
            guards.append((mid, "peer"))
    rnd.shuffle(outs)  # outbound 삽입 순서 ≠ message 순서 (만료 질의의 순서 확인)
    conn.executemany("INSERT INTO message(id, kind, sender, to_type, to_value, body, priority, state, created_at, "
                     "expires_at) VALUES (?,?,?,?,?,?,?,?,?,?)", msgs)
    conn.executemany("INSERT INTO outbound(message_id, channel, thread_ref, external_id, status, attempts, updated_at) "
                     "VALUES (?,?,?,?,?,?,?)", outs)
    conn.executemany("INSERT OR IGNORE INTO delivery(message_id, session_id, adapter, status, delivered_at) "
                     "VALUES (?,?,?,?,?)", dels)
    conn.executemany("INSERT OR IGNORE INTO message_guard(message_id, peer) VALUES (?,?)", guards)
    conn.commit()
    return sids


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_manage_queries_return_same_rows_as_before_indexes(tmp_path, seed):
    import sqlite3

    conn = store.connect()
    sids = _fill(conn, random.Random(seed))
    conn.execute("ANALYZE")
    conn.commit()
    old = sqlite3.connect(tmp_path / "old.sqlite")
    conn.backup(old)  # WAL 내용까지 (파일 복사는 체크포인트 전 내용을 놓침)
    for ix in NEW_INDEXES:
        old.execute(f"DROP INDEX {ix}")
    old.commit()
    from stoner import peer
    for now in (0.0, 25.0, 45.0, 70.0, 2000.0):
        for name in ("telegram", "slack"):
            assert conn.execute(ingress.OUTBOUND_DUE_SQL, (f"channel:{name}", name, now, 5)).fetchall() == \
                old.execute(OLD_OUTBOUND, (name, now, 5)).fetchall()
        assert conn.execute(ingress.PEER_EXPIRED_SQL, (peer.CONFIRM, now)).fetchall() == \
            old.execute(OLD_PEER_EXPIRED, (peer.CONFIRM, now)).fetchall()
        for role in ("dispatcher", "reviewer", "none"):
            assert ingress._waiting(conn, now, role) == old.execute(OLD_WAITING, (role, now)).fetchall()
        for sid in sids:
            assert ingress._undelivered(conn, sid, now) == _old_undelivered(old, sid, now)
        # flush_peer 본 질의는 원문 그대로, 계획만 idx_message_user 로 바뀜
        peer_due = ("SELECT m.id, m.sender, m.body, m.to_value, o.status FROM message m LEFT JOIN outbound o "
                    "ON o.message_id = m.id WHERE m.to_type = 'user' AND (m.expires_at IS NULL OR m.expires_at > ?) "
                    "ORDER BY m.created_at")
        assert conn.execute(peer_due, (now,)).fetchall() == old.execute(peer_due, (now,)).fetchall()
    old.close()


def test_manage_queries_use_address_indexes():
    conn = store.connect()

    def plan(sql, params):
        return " | ".join(r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + sql, params))

    assert "idx_message_addr" in plan(ingress.OUTBOUND_DUE_SQL, ("channel:telegram", "telegram", 0, 5))
    seen: list[str] = []
    conn.set_trace_callback(seen.append)
    ingress._waiting(conn, 0.0)
    ingress._undelivered(conn, DISP, 0.0)
    conn.set_trace_callback(None)
    for sql in seen:
        assert "idx_message_addr" in plan(sql, ()), sql
