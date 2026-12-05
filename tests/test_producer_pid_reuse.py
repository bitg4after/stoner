"""#143 review follow-up: a codex producer is alive only if its pid runs *and* started when it registered.

Temporary stores only (conftest isolation). `ps` is read for this test process's own start time.
"""
import json
import os
import time

from stoner import agents, approval, codex_telegram, store
from tests.test_approval_gate_integrity import caught, codex_offer
from tests.test_approval_read_model import NOW


def my_start() -> float:
    return agents._start_times([os.getpid()])[os.getpid()]


def test_a_reused_pid_does_not_keep_a_dead_producers_card_open(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: NOW)
    conn = store.connect()
    try:
        with conn:
            # "reused": the registered pid now belongs to another process (this one) that started at another time
            approval.register_producer(conn, "reused", os.getpid(), start=my_start() - 86400)
            approval.register_producer(conn, "same", os.getpid(), start=my_start())
            approval.record(conn, codex_offer("reused:t:u:0", NOW - 3600))
            approval.record(conn, codex_offer("same:t:u:0", NOW - 3600))
            approval.reconcile(conn, NOW)
        states = {i["source_id"]: i["state"] for i in approval.items(conn)}
        assert states == {"reused:t:u:0": "expired", "same:t:u:0": "presented"}
        assert caught(conn, "codex") == [("reused:t:u:0", "expired")]
        assert approval.producer_alive(conn, "same") and not approval.producer_alive(conn, "reused")
        # reconcile pruned the dead registration
        assert conn.execute("SELECT COUNT(*) FROM setting WHERE key = ?",
                            (approval.PRODUCER_KEY + "reused",)).fetchone() == (0,)
    finally:
        conn.close()


def test_without_ps_or_a_recorded_start_liveness_falls_back_to_the_pid(monkeypatch):
    """No start time to compare (ps unavailable, or a registration from before this change): trust kill -0 rather
    than record a live producer's card as missed."""
    conn = store.connect()
    try:
        with conn:
            approval.register_producer(conn, "nops", os.getpid(), start=12345.0)
            conn.execute("INSERT INTO setting (key, value) VALUES (?, ?)",
                         (approval.PRODUCER_KEY + "legacy", str(os.getpid())))  # #143 format: the bare pid
        assert approval.producer_alive(conn, "legacy")
        monkeypatch.setattr(agents, "_start_times", lambda pids: None)
        assert approval.producer_alive(conn, "nops")
    finally:
        conn.close()


def test_listen_stamps_a_bridges_start_time_on_first_sight():
    """The bridge registers its pid only (it spawns nothing but the App Server); listen's reconcile adds the start
    time, after which a reused pid no longer passes for the bridge."""
    h = codex_telegram.Approvals(None, "1", "/tmp", lambda frame: None)
    codex_telegram.mark_producer(h, True)
    conn = store.connect()
    key = approval.PRODUCER_KEY + h.instance

    def value():
        return json.loads(conn.execute("SELECT value FROM setting WHERE key = ?", (key,)).fetchone()[0])

    try:
        assert (value()["pid"], value()["start"]) == (os.getpid(), None)
        assert approval.producer_alive(conn, h.instance)  # a read never writes
        assert value()["start"] is None
        with conn:
            approval.reconcile(conn, time.time())
        assert value()["pid"] == os.getpid() and abs(value()["start"] - my_start()) <= 1
        assert approval.producer_alive(conn, h.instance)
        assert value()["registered_at"] >= value()["start"] - 1  # the bridge registered after it started
    finally:
        conn.close()
    codex_telegram.mark_producer(h, False)


def test_a_pid_reused_before_listen_stamps_it_is_not_taken_for_the_bridge(monkeypatch):
    """#147 review: the bridge died and its pid was reused before listen's first pass (listen may be stopped for a
    long time). The process now behind the pid started after the registration, so it cannot be the bridge."""
    monkeypatch.setattr(time, "time", lambda: NOW)
    conn = store.connect()
    key = approval.PRODUCER_KEY + "early"
    try:
        with conn:
            # registered 100 s before this (stand-in) process started, with no start time stamped yet
            approval.register_producer(conn, "early", os.getpid(), registered_at=my_start() - 100)
            approval.record(conn, codex_offer("early:t:u:0", NOW - 3600))
            approval.reconcile(conn, NOW)
        assert {i["source_id"]: i["state"] for i in approval.items(conn)} == {"early:t:u:0": "expired"}
        assert caught(conn, "codex") == [("early:t:u:0", "expired")]
        assert conn.execute("SELECT COUNT(*) FROM setting WHERE key = ?", (key,)).fetchone() == (0,)
        assert not approval.producer_alive(conn, "early")
    finally:
        conn.close()
