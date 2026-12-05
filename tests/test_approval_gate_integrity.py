"""M2c cutover gate integrity (#139 review): the missing-event rate must be real for every source it gates.

All writes use temporary stores and fake channels (conftest isolation plus the userrun/S9 fixtures).
"""
import os
import subprocess
import sys
import time

import pytest

from stoner import approval, codex_telegram, store, userrun
from tests.test_approval_read_model import NOW, WORKER, add_run, rerun_migration
from tests.test_codex_approval_producer import Harness
from tests import test_operation_request as s9
from tests.test_operation_request import env as operation_env  # noqa: F401 (isolated S9 fixture)
from tests.test_userrun import T0, env, quiet, register, script  # noqa: F401


def caught(conn, kind):
    return [(c["source_id"], c["state"]) for c in approval.caught_by_sync(conn) if c["source_kind"] == kind]


def test_a_later_import_counts_writes_it_fills_into_a_seeded_ledger_as_missed(monkeypatch):
    """Review 1: a schema change reruns the import. For a source already in the ledger, whatever it fills in is a
    write the dual-write missed and must keep the gate closed, not reopen it as a clean 'import'."""
    monkeypatch.setattr(time, "time", lambda: NOW)
    conn = store.connect()
    with conn:
        store.insert_session(conn, WORKER, "claude", None, [], "/tmp", None, NOW - 500)
        add_run(conn, "seen", "requested")
        approval.follow(conn, "run", ["seen"], NOW)
        conn.execute("UPDATE user_run SET state = 'announced', announced_at = ? WHERE id = 'seen'", (NOW - 90,))
    assert not approval.comparison(conn, NOW)["run"]["ready"]
    conn.close()
    conn = rerun_migration(store.connect())
    try:
        assert caught(conn, "run") == [("seen", "presented")]
        report = approval.comparison(conn, NOW)["run"]
        assert report["state_mismatches"] == 0 and report["missing_event_rate"] == pytest.approx(1 / 2)
        assert not report["ready"]
        with conn:
            assert approval.switch(conn, "run", "ledger", NOW)[0] is False
    finally:
        conn.close()


def test_run_listen_pass_catches_a_missed_run_write(env):  # noqa: F811
    """Review 2: without a catch-up a missed run write never shows in the rate."""
    rid = register(env, script(env))
    with env.conn:
        env.conn.execute("UPDATE user_run SET state = 'canceled', finished_at = ? WHERE id = ?", (T0, rid))
    userrun.flush(env.conn, env.ch, T0 + 1, log=quiet)
    assert caught(env.conn, "run") == [(rid, "revoked")]
    assert approval.comparison(env.conn, T0 + 1)["run"]["missing_event_rate"] > 0


def test_operation_listen_pass_catches_a_missed_s9_write(operation_env, monkeypatch):  # noqa: F811
    e = operation_env
    s9.refuse_attach(e, monkeypatch)
    source = s9.only(e)
    with e.conn:
        e.conn.execute("UPDATE operation_request SET state = 'revoked' WHERE id = ?", (source["id"],))
    s9.cycle(e, source["created_at"] + 1)
    assert caught(e.conn, "operation") == [(source["id"], "revoked")]
    assert approval.comparison(e.conn, source["created_at"] + 1)["operation"]["missing_event_rate"] > 0


def test_reconcile_expires_orphaned_codex_items_after_a_grace(monkeypatch):
    """A producer killed before close() leaves a presented codex item. Listen closes it as a visible catch-up, but
    only after a grace period so it never races the live producer's own expiry event."""
    monkeypatch.setattr(time, "time", lambda: NOW)
    conn = store.connect()
    try:
        with conn:
            for sid, expires in (("orphan", NOW - approval.CODEX_GRACE - 1), ("live", NOW - 1)):
                approval.record(conn, {"source_kind": "codex", "source_id": sid, "state": "presented",
                                       "event_id": f"{sid}#offer", "created_at": NOW - 900, "expires_at": expires,
                                       "subject": "Bash", "at": NOW - 900})
            approval.reconcile(conn, NOW)
        states = {i["source_id"]: i["state"] for i in approval.items(conn)}
        assert states == {"orphan": "expired", "live": "presented"}
        assert caught(conn, "codex") == [("orphan", "expired")]
    finally:
        conn.close()


def test_a_source_without_a_catch_up_is_not_measured_and_cannot_switch(monkeypatch):
    """A rate that cannot rise is not evidence: such a source reports 'not measured' and the switch is refused."""
    monkeypatch.setattr(time, "time", lambda: NOW)
    monkeypatch.setattr(approval, "CATCH_UP_KINDS", tuple(k for k in approval.CATCH_UP_KINDS if k != "run"))
    conn = store.connect()
    try:
        with conn:
            store.insert_session(conn, WORKER, "claude", None, [], "/tmp", None, NOW - 500)
            add_run(conn, "clean", "announced")
            approval.follow(conn, "run", ["clean"], NOW)
            ok, report = approval.switch(conn, "run", "ledger", NOW)
        assert not ok
        assert (report["measured"], report["missing_event_rate"], report["ready"]) == (False, None, False)
        assert approval.mode(conn, "run") == "legacy"
        assert approval.comparison(conn, NOW)["remote"]["measured"] is True
    finally:
        conn.close()


def test_every_gated_source_has_a_catch_up():
    assert set(approval.CATCH_UP_KINDS) == set(approval.KINDS)


def test_remote_listen_pass_catches_a_missed_decision_write(monkeypatch):
    """A remote decision (a y/n answer, a reissue) is written outside flush's open-state pass. A missed dual-write
    there must still raise remote's missing-event rate, not linger as a mismatch the rate never sees."""
    from stoner import remote
    from tests.test_approval_read_model import _ButtonChannel, add_remote
    monkeypatch.setattr(time, "time", lambda: NOW)
    conn = store.connect()
    try:
        with conn:
            store.insert_session(conn, WORKER, "claude", None, [], "/tmp", None, NOW - 500)
            for token in ("tok-answer", "tok-reissue"):
                add_remote(conn, token, "sent")
            approval.sync(conn, NOW, origin="import")
        monkeypatch.setattr(remote, "_ledger", lambda *a, **k: None)  # a decision path without its dual-write
        with conn:
            conn.execute("UPDATE remote_ask SET state = 'done', answer = 'n', answered_at = ? "
                         "WHERE token = 'tok-answer'", (NOW - 5,))
            conn.execute("UPDATE remote_ask SET state = 'reissued' WHERE token = 'tok-reissue'")
        remote.flush(conn, _ButtonChannel(), NOW, None)
        assert sorted(caught(conn, "remote")) == [("tok-answer", "declined"), ("tok-reissue", "revoked")]
        report = approval.comparison(conn, NOW)["remote"]
        assert report["state_mismatches"] == 0 and report["missing_event_rate"] > 0 and not report["ready"]
    finally:
        conn.close()


# ---------- #143 review: Mac sleep (monotonic stops, wall time runs on) ----------

def codex_offer(source_id, expires):
    return {"source_kind": "codex", "source_id": source_id, "state": "presented", "event_id": f"{source_id}#offer",
            "created_at": expires - codex_telegram.TTL, "expires_at": expires, "subject": "command",
            "at": expires - codex_telegram.TTL}


def dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def test_producer_expires_its_card_on_the_wall_deadline_after_sleep():
    """macOS stops the monotonic clock while asleep. The card must still close at the ledger's wall-clock deadline,
    from the producer itself (refusal to Codex + its own 'expired' event), and the wait must wake to notice."""
    h = Harness()
    wall = [10_000.0]
    h.app.wall = lambda: wall[0]
    h.offer()
    (offer,) = h.events
    assert offer["expires_at"] == wall[0] + codex_telegram.TTL  # the card and the ledger share one wall deadline
    assert h.app.next_deadline() <= h.clock[0] + codex_telegram.WALL_POLL
    wall[0] += codex_telegram.TTL + 3600  # an hour asleep; the monotonic clock (h.clock) did not move
    assert not h.app.click(h.bot.callback())
    h.app.expire()
    assert h.states() == ["presented", "expired"]
    assert h.sent[-1] == {"id": 0, "result": {"decision": "decline"}}
    assert h.app.pending == {}


def test_reconcile_never_closes_a_card_its_live_producer_still_holds(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: NOW)
    conn = store.connect()
    try:
        with conn:
            approval.register_producer(conn, "live1", os.getpid())
            approval.register_producer(conn, "gone1", dead_pid())
            approval.record(conn, codex_offer("live1:t:u:0", NOW - 3600))
            approval.record(conn, codex_offer("gone1:t:u:0", NOW - 3600))
            approval.reconcile(conn, NOW)
        states = {i["source_id"]: i["state"] for i in approval.items(conn)}
        assert states == {"live1:t:u:0": "presented", "gone1:t:u:0": "expired"}
        assert caught(conn, "codex") == [("gone1:t:u:0", "expired")]
        assert approval.producer_alive(conn, "live1") and not approval.producer_alive(conn, "gone1")
        with conn:
            approval.unregister_producer(conn, "live1")  # a producer that exits closes its own cards first
            approval.reconcile(conn, NOW)
        assert {i["source_id"]: i["state"] for i in approval.items(conn)}["live1:t:u:0"] == "expired"
    finally:
        conn.close()


def test_a_later_import_uses_the_same_grace_and_liveness_for_codex(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: NOW)
    conn = store.connect()
    with conn:
        approval.register_producer(conn, "live2", os.getpid())
        approval.record(conn, codex_offer("fresh:t:u:0", NOW - 10))  # just past its deadline: inside the grace
        approval.record(conn, codex_offer("live2:t:u:0", NOW - 3600))  # its producer is still running
        approval.record(conn, codex_offer("orphan:t:u:0", NOW - 3600))  # nobody holds it
    conn.close()
    conn = rerun_migration(store.connect())
    try:
        states = {i["source_id"]: i["state"] for i in approval.items(conn)}
        assert states == {"fresh:t:u:0": "presented", "live2:t:u:0": "presented", "orphan:t:u:0": "expired"}
        assert caught(conn, "codex") == [("orphan:t:u:0", "expired")]
    finally:
        conn.close()


def test_a_managed_turn_registers_while_running_and_leaves_nothing_behind(tmp_path, capsys, monkeypatch):
    from tests.test_codex_telegram import test_private_stdio_process_routes_a_mock_telegram_click as stdio

    seen = []
    real = codex_telegram.mark_producer

    def spy(approvals, running):
        real(approvals, running)
        conn = store.connect()
        try:
            seen.append((running, approval.producer_alive(conn, approvals.instance)))
        finally:
            conn.close()

    monkeypatch.setattr(codex_telegram, "mark_producer", spy)
    stdio(tmp_path, capsys)  # the existing mock App Server + Telegram flow
    assert seen == [(True, True), (False, False)]
    conn = store.connect()
    try:
        assert conn.execute("SELECT COUNT(*) FROM setting WHERE key LIKE 'codex_producer:%'").fetchone() == (0,)
    finally:
        conn.close()


# ---------- 누락률은 최근 창(기본 7일, 설정 approval_gate_window_days)으로 셈 ----------
# 2026-12-06 동작 테스트: listen 이 옛 코드로 돌던 기간의 누락이 전체 기간 누락률에 영구히 남아, 정식 listen 으로 되돌려도
# gate 가 열리지 않았음. 개수·상태 불일치 0 조건은 그대로.

DAY = 86400.0


def _codex_item(conn, sid, transitions):
    cur = conn.execute("INSERT INTO approval (source_kind, source_id, state, created_at) VALUES ('codex', ?, 'expired', ?)",
                       (sid, min(at for _, at in transitions)))
    for event, at in transitions:
        conn.execute("INSERT INTO approval_transition (approval_id, source_event_id, state, at) VALUES (?, ?, 'expired', ?)",
                     (cur.lastrowid, event, at))


def test_missing_event_rate_counts_only_the_recent_window():
    now = 1_800_000_000.0
    conn = store.connect()
    with conn:
        _codex_item(conn, "old", [("offer:old", now - 10 * DAY), ("sync:old", now - 8 * DAY)])
    report = approval.comparison(conn, now)["codex"]
    assert report["missing_event_rate"] == 0.0 and report["ready"] and report["window_days"] == 7
    assert caught(conn, "codex") == [("old", "expired")]  # 기록은 그대로 (창은 셈에만)
    with conn:
        _codex_item(conn, "new", [("offer:new", now - 1 * DAY), ("sync:new", now - 2 * DAY)])
    report = approval.comparison(conn, now)["codex"]
    assert report["missing_event_rate"] == pytest.approx(1 / 2) and not report["ready"]
    with conn:
        store.set_setting(conn, approval.GATE_WINDOW_KEY, "1.5")
    report = approval.comparison(conn, now)["codex"]
    assert report["missing_event_rate"] == 0.0 and report["ready"] and report["window_days"] == 1.5
    with conn:
        store.set_setting(conn, approval.GATE_WINDOW_KEY, "30")
    assert approval.comparison(conn, now)["codex"]["missing_event_rate"] == pytest.approx(2 / 4)
    for bad in ("", "abc", "0", "-3"):  # 잘못된 값은 기본 7일
        with conn:
            store.set_setting(conn, approval.GATE_WINDOW_KEY, bad)
        assert approval.comparison(conn, now)["codex"]["window_days"] == 7, bad
    from stoner import cli
    assert approval.GATE_WINDOW_KEY in cli.CONFIG_KEYS  # stoner config set approval_gate_window_days <일>


def test_window_does_not_relax_count_or_state_checks(monkeypatch):
    """창 밖의 오래된 항목이라도 상태 불일치는 그대로 gate 를 닫음."""
    monkeypatch.setattr(time, "time", lambda: NOW)
    conn = store.connect()
    with conn:
        store.insert_session(conn, WORKER, "claude", None, [], "/tmp", None, NOW - 500)
        add_run(conn, "seen", "requested")
        approval.follow(conn, "run", ["seen"], NOW)
        conn.execute("UPDATE user_run SET state = 'announced', announced_at = ? WHERE id = 'seen'", (NOW - 90,))
    report = approval.comparison(conn, NOW + 30 * DAY)["run"]
    assert report["state_mismatches"] + report["missing_in_ledger"] + report["missing_in_source"] > 0
    assert not report["ready"]


# ---------- #176 리뷰 6: 개수 비교 ----------

def test_old_closed_remote_still_in_source_counts_on_both_sides(monkeypatch):
    """보관 기간(7일)이 지난 닫힌 원격 항목이라도 원본이 아직 지워지지 않았으면 원장 개수에서 빼지 않음.
    (빼면 원본 1·원장 0 을 보고하면서도 전환이 성공했음)"""
    from tests.test_approval_read_model import add_remote
    monkeypatch.setattr(time, "time", lambda: NOW)
    conn = store.connect()
    with conn:
        store.insert_session(conn, WORKER, "claude", None, [], "/tmp", None, NOW - 500)
        add_remote(conn, "tok-old", "expired", created=NOW - 9 * DAY)
        approval.follow(conn, "remote", ["tok-old"], NOW - 9 * DAY)
    report = approval.comparison(conn, NOW)["remote"]
    assert (report["source_count"], report["ledger_count"]) == (1, 1)
    assert report["ready"]
    # 원본이 정리된 뒤에는 이력으로 보고 양쪽 모두 0
    with conn:
        conn.execute("DELETE FROM remote_ask WHERE token = 'tok-old'")
    report = approval.comparison(conn, NOW)["remote"]
    assert (report["source_count"], report["ledger_count"]) == (0, 0) and report["ready"]


def test_count_difference_alone_keeps_the_gate_closed(monkeypatch):
    """개수가 다르면 다른 조건이 깨끗해도 전환 거부 (보고한 값과 판정이 어긋나지 않게)."""
    monkeypatch.setattr(time, "time", lambda: NOW)
    conn = store.connect()
    real = approval.mismatches
    monkeypatch.setattr(approval, "mismatches", lambda c, now=None: [])  # 개수만 다른 상태를 만듦
    with conn:
        add_run(conn, "only-source", "requested")
    report = approval.comparison(conn, NOW)["run"]
    assert (report["source_count"], report["ledger_count"]) == (1, 0)
    assert not report["ready"]
    with conn:
        assert approval.switch(conn, "run", "ledger", NOW)[0] is False
    monkeypatch.setattr(approval, "mismatches", real)
