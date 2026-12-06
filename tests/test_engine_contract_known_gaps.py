"""docs/design/l4.md "Known gaps (to close before activation)". L4 path only; default off is unchanged.

1. Hook delivery after the notice is built: once a legacy next route moved its hold to `sending` and fixed its
   notice, hook delivery (and the MCP launch claim) leaves those messages alone until the route reports. The notice
   then names exactly the messages that route delivers.
2. Process identity: a hold's owner carries its process start time next to the pid, so a reused pid does not keep a
   dead process's hold alive until its lease runs out. An owner written by an older build (pid only) is still read.
"""
import os
import time

import pytest

from stoner import adapters, engine_contract as ec, hook, proc, store
from tests.test_engine_contract_activation import QUEUE, _handoff, _turn_on, legacy_world
from tests.test_engine_contract_claims_r1 import _per_command


@pytest.fixture
def legacy(monkeypatch, tmp_path):
    yield from legacy_world(monkeypatch, tmp_path)


# ---------- 1. hook delivery while the next route is sending ----------

def test_hook_does_not_deliver_messages_the_sending_route_announced(legacy, monkeypatch):
    conn, calls, _, surfaces = legacy
    _turn_on(conn, "codex-queue")
    surfaces["surface"] = "fixture-pane"
    a, b = _handoff(conn, QUEUE), _handoff(conn, QUEUE)
    notices, hooked = [], []
    notice = adapters.pending_notice

    def record(c, sid, pending):
        notices.append(sorted(m.id for m in pending))
        return notice(c, sid, pending)

    def cmux_running():  # the hook fires while cmux is starting, after the notice was built
        with store.connect() as other:
            hooked.append(hook._deliver_mail(other, QUEUE, time.time()))
        return "ok"

    monkeypatch.setattr(adapters, "pending_notice", record)
    _per_command(monkeypatch, calls, {"/fixture/codex": "not_run", "/fixture/cmux": cmux_running})
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert hooked == [None]  # nothing left for the hook: both are being announced by cmux
    assert notices[-1] == sorted([a, b])
    assert sorted(conn.execute("SELECT message_id, adapter FROM delivery").fetchall()) == sorted(
        [(a, "cmux-message"), (b, "cmux-message")])


def test_hook_still_delivers_other_mail_while_a_route_is_sending(legacy, monkeypatch):
    conn, calls, _, surfaces = legacy
    _turn_on(conn, "codex-queue")
    surfaces["surface"] = "fixture-pane"
    a = _handoff(conn, QUEUE)
    later = []

    def cmux_running():
        with store.connect() as other:
            later.append(_handoff(other, QUEUE))  # new mail after the notice was fixed
            later.append(hook._deliver_mail(other, QUEUE, time.time()))
        return "ok"

    _per_command(monkeypatch, calls, {"/fixture/codex": "not_run", "/fixture/cmux": cmux_running})
    with conn:
        adapters.push(conn, time.time(), herdr={})
    c, rendered = later
    assert rendered and c in rendered and a not in rendered
    assert sorted(conn.execute("SELECT message_id, adapter FROM delivery").fetchall()) == sorted(
        [(a, "cmux-message"), (c, "hook-inject")])


def test_hook_delivers_once_the_sending_route_lost_its_reply(legacy, monkeypatch):
    """A lost reply leaves the hold `unknown`; as before, a hook delivery is what closes it."""
    conn, calls, _, surfaces = legacy
    _turn_on(conn, "codex-queue")
    surfaces["surface"] = "fixture-pane"
    a = _handoff(conn, QUEUE)
    _per_command(monkeypatch, calls, {"/fixture/codex": "not_run", "/fixture/cmux": "unknown"})
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert conn.execute("SELECT fallback_state FROM engine_receipt WHERE fallback = 1").fetchall() == [("unknown",)]
    assert a in hook._deliver_mail(conn, QUEUE, time.time())


def test_off_hook_delivery_is_unchanged(legacy):
    conn, _, _, _ = legacy
    a = _handoff(conn, QUEUE)
    assert a in hook._deliver_mail(conn, QUEUE, time.time())
    assert conn.execute("SELECT message_id, adapter FROM delivery").fetchall() == [(a, "hook-inject")]
    assert conn.execute("SELECT COUNT(*) FROM engine_receipt").fetchone() == (0,)


# ---------- 2. process identity ----------

def _claim(conn, holder, *, until):
    mid = _handoff(conn, QUEUE)
    rid = ec.push_request_id(QUEUE, [mid])
    env = ec.Envelope(contract=ec.CONTRACT, request_id=rid, operation="wake", session=QUEUE, ref={"messages": [mid]})
    none = ec.Receipt(adapter="codex-queue", operation="wake", request_id=rid, session=QUEUE,
                      outcome="retryable_failure", effect="none", error="disconnected", at=time.time())
    ledger = ec.DbLedger(conn)
    assert ledger.claim_fallback(("codex-queue", "wake", rid), none, [mid], env.fingerprint(), holder=holder,
                                 until=until)
    return ledger, mid


def test_the_holder_names_this_process_with_its_start_time():
    pid, _, rest = ec.fallback_holder().partition(":")
    assert pid == str(os.getpid()) and rest.partition("@")[2] == proc.start_id(os.getpid())
    assert ec._holder_alive(ec.fallback_holder())


def test_a_reused_pid_does_not_keep_a_dead_claimed_hold(legacy):
    conn, _, _, _ = legacy
    now = time.time()
    reused = f"{os.getpid()}:gone@{proc.start_id(os.getpid())}0"  # same pid, another process start
    ledger, _ = _claim(conn, reused, until=now + ec.FALLBACK_LEASE)
    assert ledger.held(QUEUE, now) == set()
    assert conn.execute("SELECT fallback_state FROM engine_receipt").fetchall() == [("void",)]


def test_a_reused_pid_does_not_keep_a_dead_sending_hold(legacy):
    conn, _, _, _ = legacy
    now = time.time()
    reused = f"{os.getpid()}:gone@{proc.start_id(os.getpid())}0"
    ledger, mid = _claim(conn, reused, until=now + ec.FALLBACK_LEASE)
    assert ledger.begin_next(reused, QUEUE, now=now) == ([mid], None)
    assert ledger.held(QUEUE, now) == {mid}  # still held, but recorded as unconfirmed at once
    assert conn.execute("SELECT fallback_state FROM engine_receipt").fetchall() == [("unknown",)]


def test_a_live_holder_keeps_its_hold(legacy):
    conn, _, _, _ = legacy
    now = time.time()
    ledger, mid = _claim(conn, ec.fallback_holder(), until=now + ec.FALLBACK_LEASE)
    assert ledger.held(QUEUE, now) == {mid}
    assert conn.execute("SELECT fallback_state FROM engine_receipt").fetchall() == [("claimed",)]


def test_an_owner_from_an_older_build_is_read_by_pid(legacy):
    conn, _, _, _ = legacy
    now = time.time()
    ledger, mid = _claim(conn, f"{os.getpid()}:older", until=now + ec.FALLBACK_LEASE)
    assert ledger.held(QUEUE, now) == {mid}
    assert not ec._holder_alive("2147483646:older")


def _alive_cb2c169(owner: str) -> bool:
    """cb2c169 engine_contract._holder_alive, verbatim: the reader an older worker (or a rollback) runs."""
    try:
        pid = int(str(owner).split(":", 1)[0])
    except ValueError:
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def test_an_older_reader_sees_a_new_owner_as_alive():
    """#179 review ③: during an upgrade or after a rollback, cb2c169 must not read a live new owner as dead."""
    assert _alive_cb2c169(ec.fallback_holder())


def test_a_late_success_after_the_lease_is_not_shown_by_hook(legacy, monkeypatch):
    """#179 review ②: the lease runs out while the sender is still alive and its command then succeeds. Another
    push and the hook in between must leave the messages to the sender."""
    conn, calls, _, surfaces = legacy
    _turn_on(conn, "codex-queue")
    surfaces["surface"] = "fixture-pane"
    a = _handoff(conn, QUEUE)
    hooked = []

    def cmux_running():
        until = conn.execute("SELECT fallback_until FROM engine_receipt WHERE fallback_state = 'sending'").fetchone()[0]
        with store.connect() as other:
            ec.DbLedger(other).held(QUEUE, until)  # an overlapping push at the moment the lease ends
            hooked.append(hook._deliver_mail(other, QUEUE, until))
        return "ok"

    _per_command(monkeypatch, calls, {"/fixture/codex": "not_run", "/fixture/cmux": cmux_running})
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert hooked == [None]
    assert conn.execute("SELECT message_id, adapter FROM delivery").fetchall() == [(a, "cmux-message")]
    assert conn.execute("SELECT fallback_state FROM engine_receipt WHERE fallback = 1").fetchall() == [("done",)]


def test_the_rust_hook_leaves_a_sending_hold_to_its_route(legacy, monkeypatch, tmp_path):
    """#179 review ①: the Rust hook (installed in front of Python) must not show what a live sending route announced."""
    import json
    import subprocess
    import sys

    from tests.conftest import native_bin_dir
    native = native_bin_dir()
    if native is None:
        pytest.skip("Rust hook·MCP 바이너리 없음 (stoner install-scanner 또는 STONER_NATIVE_DIR)")
    conn, calls, _, surfaces = legacy
    _turn_on(conn, "codex-queue")
    surfaces["surface"] = "fixture-pane"
    a = _handoff(conn, QUEUE)
    outputs = []
    env = {**os.environ, "STONER_PYTHON": sys.executable}
    payload = json.dumps({"session_id": QUEUE, "hook_event_name": "PreToolUse", "cwd": str(tmp_path), "tool_name": "Bash", "tool_input": {"command": "ls"}})

    def rust_hook():
        r = subprocess.run([str(native / "stoner-hook"), "codex"], input=payload, text=True, capture_output=True,
                           env=env, timeout=60)
        outputs.append(r.stdout)

    def cmux_running():
        rust_hook()
        return "ok"

    _per_command(monkeypatch, calls, {"/fixture/codex": "not_run", "/fixture/cmux": cmux_running})
    with conn:
        adapters.push(conn, time.time(), herdr={})
    assert a not in outputs[0]
    assert conn.execute("SELECT message_id, adapter FROM delivery").fetchall() == [(a, "cmux-message")]
    c = _handoff(conn, QUEUE)  # control: with no hold the same call delivers
    rust_hook()
    assert c in outputs[1]


def test_unknown_start_time_falls_back_to_the_pid(monkeypatch):
    monkeypatch.setattr(proc, "start_id", lambda pid: None)
    assert ec.fallback_holder().partition(":")[0] == str(os.getpid())
    assert ec._holder_alive(f"{os.getpid()}:x@123")  # cannot tell → trust the pid, as before


# ---------- #179 review r2 ----------

def _sending(conn, owner, now):
    """A `sending` hold of owner whose lease ends at now + 1."""
    ledger, mid = _claim(conn, owner, until=now + 1)
    assert ledger.begin_next(owner, QUEUE, now=now) == ([mid], None)
    return ledger, mid


def _state(conn):
    return conn.execute("SELECT fallback_state FROM engine_receipt").fetchone()[0]


def test_a_zombie_sender_counts_as_dead(legacy):
    """r2 ①: a sender that exited but was not reaped yet (state Z) can no longer report."""
    import subprocess
    conn, _, _, _ = legacy
    child = subprocess.Popen(["/bin/sleep", "0.3"])
    owner = f"{child.pid}:z@{proc.start_id(child.pid)}"
    time.sleep(0.8)  # exited, not reaped (no poll/wait yet)
    try:
        assert proc.start_id(child.pid) is None
        now = time.time()
        ledger, mid = _sending(conn, owner, now)
        ledger.held(QUEUE, now)  # within the lease
        assert _state(conn) == "unknown"
        assert mid in hook._deliver_mail(conn, QUEUE, now)
    finally:
        child.wait()


def test_a_sender_whose_start_time_cannot_be_read_keeps_the_lease_rule(legacy, monkeypatch):
    """r2 ①: the recorded start time cannot be compared now → pid only, so the old lease rule applies."""
    conn, _, _, _ = legacy
    now = time.time()
    ledger, mid = _sending(conn, ec.fallback_holder(), now)
    monkeypatch.setattr(proc, "start_id", lambda pid: None)
    ledger.held(QUEUE, now)
    assert _state(conn) == "sending"
    ledger.held(QUEUE, now + 2)  # past the lease
    assert _state(conn) == "unknown"
    assert mid in hook._deliver_mail(conn, QUEUE, now + 2)


def test_a_live_sender_is_waited_for_only_up_to_a_cap(legacy):
    """r2 ①: alive and the same process, but no result long after the lease → unknown, hook delivers."""
    conn, _, _, _ = legacy
    now = time.time()
    ledger, mid = _sending(conn, ec.fallback_holder(), now)
    ledger.held(QUEUE, now + 2)  # past the lease, within the cap
    assert _state(conn) == "sending"
    assert hook._deliver_mail(conn, QUEUE, now + 2) is None
    late = now + 1 + ec.SENDING_CAP + 1
    assert mid in hook._deliver_mail(conn, QUEUE, late)


def test_the_hook_alerts_the_dispatcher_once_about_a_stalled_sender(legacy):
    """r2 ②: with only the receiving hook running, a sender past its lease is reported once."""
    from tests.test_engine_contract_pr170 import _dispatcher, _notices
    conn, _, _, _ = legacy
    _dispatcher(conn)
    now = time.time()
    _sending(conn, ec.fallback_holder(), now)
    assert hook._deliver_mail(conn, QUEUE, now) is None
    assert _notices(conn) == []  # within the lease: nothing to report
    assert hook._deliver_mail(conn, QUEUE, now + 2) is None
    assert hook._deliver_mail(conn, QUEUE, now + 3) is None
    notices = _notices(conn)
    assert len(notices) == 1 and "pid" in notices[0][0]
