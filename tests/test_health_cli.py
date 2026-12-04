"""Public CLI contract for M6. All source records and channel actions are local fixtures."""
import json
import re
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from stoner import adapters, cli, store

WORKER = "worker-12345678"
DATE = "2026-03-08"
NY = ZoneInfo("America/New_York")
START = datetime(2026, 3, 2, tzinfo=NY).timestamp()
END = datetime(2026, 3, 9, tzinfo=NY).timestamp()
PRIVATE = "fixture-private-body"
HEALTH = ("health", "--date", DATE, "--format", "json")
WEEKLY = ("report", "weekly", "--date", DATE, "--format", "json")


@pytest.fixture
def invoke(monkeypatch, capsys):
    # Use the spring DST transition: the local reporting week is 167 hours.
    with monkeypatch.context() as env:
        env.setenv("TZ", "America/New_York")
        env.setenv("STONER_LANG", "en")
        env.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
        time.tzset()
        env.setattr(adapters, "push", lambda *args: [])
        with store.connect() as conn:
            store.insert_session(conn, WORKER, "claude", None, [], "/fixture", None, START)

        def run(*args, at=END):
            env.setattr(time, "time", lambda: at)
            env.setattr(sys, "argv", ["stoner", *args])
            try:
                cli.main()
            except SystemExit as exc:
                err = capsys.readouterr().err
                if args[0] == "health" and exc.code == 2 and "invalid choice: 'health'" in err:
                    raise AssertionError("M6 health command is missing") from exc
                raise
            return capsys.readouterr().out

        try:
            yield run
        finally:
            env.undo()
            time.tzset()


def submit(invoke, at):
    out = invoke("send", "--kind", "handoff", "--to", f"session:{WORKER}", "--from", "user", PRIVATE, at=at)
    mid = out.splitlines()[0]
    assert re.fullmatch(r"[0-9a-f]{8}", mid)
    return mid


def ack(invoke, mid, at, state=None):
    args = ["ack", mid, "--session", WORKER]
    if state:
        args.extend(["--state", state])
    return invoke(*args, at=at)


def test_pickup_does_not_accept_handoff_and_explicit_ack_updates_trail(invoke):
    mid = submit(invoke, START)
    ack(invoke, mid, START + 1)
    assert "[handoff/submitted]" in invoke("log", "--msg", mid)
    ack(invoke, mid, START + 5, "accepted")
    assert "[handoff/accepted]" in invoke("log", "--msg", mid)
    ack(invoke, mid, START + 10, "completed")
    assert "[handoff/completed]" in invoke("log", "--msg", mid)


def test_weekly_report_still_exposes_work_days_and_status(invoke):
    mid = submit(invoke, START)
    ack(invoke, mid, START + 1, "accepted")
    weekly = json.loads(invoke(*WEEKLY))
    assert isinstance(weekly["days"], list)
    assert isinstance(weekly["status"], dict)


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="M6 first-acceptance observations and local week")
def test_health_counts_first_acceptance_once_in_local_week(invoke):
    submit(invoke, START - 1)
    first = submit(invoke, START)
    ack(invoke, first, START + 1)
    ack(invoke, first, START + 10, "accepted")
    ack(invoke, first, START + 12, "accepted")
    ack(invoke, first, START + 60, "completed")
    instant = submit(invoke, START + 20)
    ack(invoke, instant, START + 20, "accepted")
    pickup = submit(invoke, END - 2)
    ack(invoke, pickup, END - 1)
    submit(invoke, END)
    raw = invoke(*HEALTH)
    assert PRIVATE not in raw
    handoffs = json.loads(raw)["handoffs"]
    assert handoffs["submitted"] == 3
    assert handoffs["unaccepted"] == 1
    delay = handoffs["first_acceptance_seconds"]
    assert (delay["samples"], delay["median"], delay["max"]) == (2, 5, 10)


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="M6 separate run failure and expiry cohorts")
def test_run_rates_include_raw_counts_and_exclude_unstarted_failures(invoke):
    rows = [("expired", None, None), ("announced", None, None), ("failed", None, None),
            ("done", START + 10, 0), ("failed", START + 20, 1)]
    with store.connect() as conn:
        conn.executemany(
            "INSERT INTO user_run(id, path, sha256, size, summary, requester, state, created_at, "
            "expires_at, started_at, exit_code) VALUES (?, '/fixture', 'test', 1, ?, ?, ?, ?, ?, ?, ?)",
            [(str(i), PRIVATE, WORKER, state, START, START + 1800, started, code)
             for i, (state, started, code) in enumerate(rows)],
        )
    raw = invoke(*HEALTH)
    assert PRIVATE not in raw
    runs = json.loads(raw)["runs"]
    assert (runs["expired"], runs["registered"]) == (1, 5)
    assert (runs["execution_failures"], runs["started"]) == (1, 2)
    assert runs["expiry_rate"] == pytest.approx(1 / 5)
    assert runs["failure_rate"] == pytest.approx(1 / 2)


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="M6 separates decision latency and open age")
def test_open_permission_is_not_a_completed_decision(invoke):
    with store.connect() as conn:
        conn.executemany(
            "INSERT INTO remote_ask(token, session_id, kind, summary, state, created_at, sent_at, "
            "answered_at, answer) VALUES (?, ?, 'permission', ?, ?, ?, ?, ?, ?)",
            [(token, WORKER, PRIVATE, state, START, sent, answer, "allow" if answer else None)
             for token, state, sent, answer in [("a", "done", START + 5, START + 15),
                                                 ("b", "sent", START + 40, None)]],
        )
    raw = invoke(*HEALTH, at=START + 100)
    assert PRIVATE not in raw
    approvals = json.loads(raw)["approvals"]["remote_ask"]
    assert approvals["decision_seconds"]["samples"] == 1
    assert approvals["decision_seconds"]["median"] == approvals["decision_seconds"]["max"] == 10
    assert approvals["open_count"] == 1 and approvals["oldest_open_seconds"] == 60


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="M6 counts owner changes once")
def test_first_assignment_and_repeated_same_owner_are_not_reassignments(invoke):
    other = "second-worker-12345678"
    with store.connect() as conn:
        store.insert_session(conn, other, "claude", None, [], "/fixture", None, START)
    task = invoke("task", "add", "Sample", "task", "--owner", WORKER, at=START).strip()
    invoke("task", "set", task, "--owner", WORKER, at=START + 1)
    invoke("task", "set", task, "--owner", other, at=START + 2)
    invoke("task", "set", task, "--owner", other, at=START + 3)
    assert json.loads(invoke(*HEALTH))["reassignments"]["count"] == 1


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="M6 labels missing historical observations")
def test_legacy_snapshots_do_not_invent_health_history(invoke):
    with store.connect() as conn:
        conn.execute("INSERT INTO watchdog(kind, ref, since, attempts) VALUES ('wake', ?, ?, 5)", (WORKER, START))
        conn.execute("INSERT INTO message(id, kind, sender, to_type, to_value, body, state, created_at, "
                     "state_ack_at) VALUES ('old', 'handoff', 'user', 'session', ?, ?, 'completed', ?, ?)",
                     (WORKER, PRIVATE, START, START + 70))
    data = json.loads(invoke(*HEALTH))
    delay = data["handoffs"]["first_acceptance_seconds"]
    assert delay["samples"] == 0 and delay["median"] is None and delay["max"] is None
    assert data["wake"]["failure_rate"] is None
    assert data["runs"]["failure_rate"] is None and data["runs"]["expiry_rate"] is None
    for name in ("wake", "reassignments", "guard"):
        assert data[name]["coverage"] == "unmeasured"


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="M6 weekly report shares standalone health metrics")
def test_weekly_and_health_report_the_same_handoff_cohort(invoke):
    mid = submit(invoke, END - 5)
    ack(invoke, mid, END - 2, "accepted")
    weekly = json.loads(invoke(*WEEKLY))
    assert "health" in weekly
    standalone = json.loads(invoke(*HEALTH))
    assert weekly["health"] == standalone
    assert standalone["handoffs"]["first_acceptance_seconds"]["median"] == 3


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="M6 counts distinct observed wake outcomes and labels")
def test_health_reports_replayed_observations_once(invoke):
    # A synthetic, versioned history readable through stoner query. The consumer
    # must still handle duplicates from mixed-version producers during rollout.
    events = [
        ("wake_attempt", {"id": "w1", "adapter": "test", "outcome": "failed"}),
        ("wake_attempt", {"id": "w1", "adapter": "test", "outcome": "failed"}),
        ("wake_attempt", {"id": "w2", "adapter": "test", "outcome": "delivered"}),
        ("guard_prompt", {"id": "p1"}),
        ("guard_prompt", {"id": "p2"}),
        ("guard_label", {"id": "label1", "prompt_id": "p2", "label": "false_positive"}),
        ("guard_label", {"id": "label1", "prompt_id": "p2", "label": "false_positive"}),
    ]
    with store.connect() as conn:
        conn.executemany(
            "INSERT INTO event_log(ts, kind, summary, payload, source) VALUES (?, ?, ?, ?, 'fixture')",
            [(START + offset, f"health.v1.{kind}", PRIVATE, json.dumps(payload))
             for offset, (kind, payload) in enumerate(events)],
        )
    raw = invoke(*HEALTH)
    assert PRIVATE not in raw
    data = json.loads(raw)
    wake = data["wake"]
    assert (wake["failed"], wake["attempts"], wake["failure_rate"]) == (1, 2, 0.5)
    assert (data["guard"]["prompts"], data["guard"]["false_positives"]) == (2, 1)
