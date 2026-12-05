"""M2c source-by-source inbox cutover (docs/design/m2.md).

The proposed terminal controls are "approval source KIND ledger|legacy" and the
read-only "approval inbox --json". The existing "approval --json" remains the raw
shadow report. All writes and card decisions below use temporary stores and fake channels.
"""
import json
import re
import sys
import time

import pytest

from stoner import approval, cli, remote, store, tasks, userrun
from tests.test_approval_read_model import NOW, WORKER, add_remote, add_run, transitions
from tests.test_codex_approval_producer import produced
from tests import test_operation_request as s9
from tests.test_operation_request import env as operation_env  # noqa: F401 (isolated S9 fixture)
from tests.test_userrun import (
    OTHER, T0, _fresh_listen, announce, batch_card, batch_flush, benv, env, members_checked,  # noqa: F401
    press, quiet, ran, register, row, script, type_code,
)


class MissingCutover(Exception):
    pass


m2c = pytest.mark.xfail(strict=True, raises=MissingCutover, reason="M2c approval inbox cutover is absent")


@pytest.fixture
def command(monkeypatch, capsys):
    def run(*args, ok=True):
        monkeypatch.setattr(sys, "argv", ["stoner", "approval", *args])
        try:
            cli.main()
            rc = 0
        except SystemExit as exc:
            rc = exc.code
        captured = capsys.readouterr()
        if rc == 2 and f"unrecognized arguments: {args[0]}" in captured.err:
            raise MissingCutover(f"approval {args[0]} is not implemented")
        if ok:
            assert rc == 0, (rc, captured)
        else:
            assert rc != 0, captured
        return captured.out
    return run


@pytest.fixture
def mixed(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: NOW)
    monkeypatch.setenv("STONER_LANG", "en")
    db = store.connect()
    with db:
        store.insert_session(db, WORKER, "claude", None, [], "/tmp", None, NOW - 500)
        # A native ID is only unique within its producer.
        add_run(db, "shared", "announced")
        add_remote(db, "shared", "queued")
        approval.follow(db, "run", ["shared"], NOW)
        approval.follow(db, "remote", ["shared"], NOW)
    yield db
    db.close()


def inbox(command):
    return json.loads(command("inbox", "--json"))


def switch(command, kind, mode="ledger", **kwargs):
    return command("source", kind, mode, **kwargs)


def source_rows(db):
    return tuple(db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                 for table in ("user_run", "remote_ask", "remote_grant"))


def test_default_legacy_views_use_source_even_when_the_shadow_disagrees(mixed):
    with mixed:
        mixed.execute("UPDATE approval SET state='approved', subject='shadow-only label'")
    before = source_rows(mixed)
    assert "#shared" in userrun.pending_text(mixed)
    assert "ask shared" in remote.pending(mixed, NOW)
    assert "shadow-only label" not in tasks.render(mixed, NOW)
    assert source_rows(mixed) == before
    assert {m["source_kind"] for m in approval.mismatches(mixed, NOW)} == {"run", "remote"}


@pytest.mark.parametrize("mode", ["legacy", pytest.param("ledger", marks=m2c)])
def test_run_still_dual_writes_and_checks_the_original_approver(env, command, mode, monkeypatch):  # noqa: F811
    monkeypatch.setattr(time, "time", lambda: T0)
    rid = register(env, script(env))
    if mode == "ledger":
        switch(command, "run")
    code = announce(env)
    assert approval_row(env.conn, "run", rid) == "presented"
    with env.conn:
        env.conn.execute("UPDATE approval SET state='approved' WHERE source_kind='run' AND source_id=?", (rid,))
    _, rejected = type_code(env, code, author=OTHER)
    assert rejected.run is None and row(env, rid)["state"] == "announced" and ran(env) == 0
    # A forged display decision neither creates a claim nor consumes the legitimate in-memory pin.
    _, verified = type_code(env, code, n=2)
    assert verified.run.id == rid
    assert row(env, rid)["approved_by"] is not None
    assert approval_row(env.conn, "run", rid) == "approved"


def approval_row(db, kind, ref):
    return db.execute("SELECT state FROM approval WHERE source_kind=? AND source_id=?", (kind, ref)).fetchone()[0]


@m2c
@pytest.mark.parametrize(("first", "second"), [("run", "remote"), ("remote", "run")])
def test_independent_cutover_and_rollback_preserve_rows_and_history(mixed, command, first, second):
    baseline = (source_rows(mixed), transitions(mixed))
    initial_modes = inbox(command)["sources"]
    assert (initial_modes[first], initial_modes[second]) == ("legacy", "legacy")
    for kind, mode, expected in [
        (first, "ledger", {first: "ledger", second: "legacy"}),
        (second, "ledger", {first: "ledger", second: "ledger"}),
        (first, "legacy", {first: "legacy", second: "ledger"}),
        (second, "legacy", {first: "legacy", second: "legacy"}),
    ]:
        switch(command, kind, mode)
        data = inbox(command)
        assert {k: data["sources"][k] for k in expected} == expected
        assert [(i["source_kind"], i["source_id"]) for i in data["items"]].count(("run", "shared")) == 1
        assert [(i["source_kind"], i["source_id"]) for i in data["items"]].count(("remote", "shared")) == 1
        assert (source_rows(mixed), transitions(mixed)) == baseline


SOURCES = ("run", "remote", "operation", "codex")


def add_operation(db, op_id, state="presented"):
    db.execute("INSERT INTO operation_request (id, kind, requester, canonical_subject, destination, payload_digest,"
               " created_at, expires_at, state) VALUES (?,'attachment',?,'report','telegram:test','abc',?,?,?)",
               (op_id, WORKER, NOW - 30, NOW + 570, state))


@m2c
def test_every_source_starts_legacy_and_bad_switches_change_nothing(mixed, command):
    assert {k: inbox(command)["sources"][k] for k in SOURCES} == dict.fromkeys(SOURCES, "legacy")
    switch(command, "run")
    evidence = (approval.items(mixed), transitions(mixed), source_rows(mixed))
    for bad in (("foo", "ledger"), ("run", "bogus"), ("remote", "bogus"), ("", "ledger")):
        command("source", *bad, ok=False)
    assert {k: inbox(command)["sources"][k] for k in SOURCES} == {**dict.fromkeys(SOURCES, "legacy"), "run": "ledger"}
    assert (approval.items(mixed), transitions(mixed), source_rows(mixed)) == evidence


@m2c
@pytest.mark.parametrize("defect", ["count", "state"])
def test_gate_compares_the_operation_source_on_its_own(mixed, command, defect):
    inbox(command)  # Verify the new interface before seeding the native S9 source.
    with mixed:
        add_operation(mixed, "op")
        if defect == "state":
            approval.follow(mixed, "operation", ["op"], NOW)
            mixed.execute("UPDATE approval SET state='expired' WHERE source_kind='operation'")
    evidence = (approval.items(mixed), transitions(mixed), source_rows(mixed))
    switch(command, "operation", ok=False)
    switch(command, "run")
    data = inbox(command)
    comparison = data["comparison"]["operation"]
    if defect == "state":
        assert comparison["state_mismatches"] == 1
    else:
        assert (comparison["source_count"], comparison["ledger_count"]) == (1, 0)
    assert (data["sources"]["operation"], data["sources"]["run"]) == ("legacy", "ledger")
    assert (approval.items(mixed), transitions(mixed), source_rows(mixed)) == evidence


@m2c
@pytest.mark.parametrize("defect", ["count", "state", "missed_event"])
def test_gate_refuses_dirty_source_without_repair_and_allows_clean_peer(mixed, command, defect):
    with mixed:
        if defect == "count":
            add_run(mixed, "unprojected", "requested")
        elif defect == "state":
            mixed.execute("UPDATE approval SET state='expired' WHERE source_kind='run'")
        else:
            # Equal counts and equal final states, but *every* run transition on the replacement item was missed.
            add_run(mixed, "missed", "requested")
            approval.catch_up(mixed, "run", ["missed"], NOW)
            mixed.execute("UPDATE user_run SET state='announced' WHERE id='missed'")
            approval.catch_up(mixed, "run", ["missed"], NOW)
            assert not approval.mismatches(mixed, NOW)
            assert len(approval.caught_by_sync(mixed)) == 2
    evidence = (approval.items(mixed), transitions(mixed), source_rows(mixed))
    switch(command, "run", ok=False)
    switch(command, "remote")
    data = inbox(command)
    modes = data["sources"]
    comparison = data["comparison"]["run"]
    if defect == "missed_event":
        assert comparison["missing_event_rate"] == pytest.approx(2 / 3)
    elif defect == "state":
        assert comparison["state_mismatches"] == 1
    else:
        assert (comparison["source_count"], comparison["ledger_count"]) == (2, 1)
    assert (modes["run"], modes["remote"]) == ("legacy", "ledger")
    assert (approval.items(mixed), transitions(mixed), source_rows(mixed)) == evidence


@m2c
def test_run_list_reads_selected_source_and_rollback_works_with_new_drift(mixed, command):
    original = userrun.pending_text(mixed)
    switch(command, "run")
    with mixed:
        mixed.execute("UPDATE approval SET subject='projected-name.sh' WHERE source_kind='run'")
        mixed.execute("UPDATE approval SET state='expired' WHERE source_kind='remote'")
    assert "projected-name.sh" in userrun.pending_text(mixed)
    assert "ask shared" in remote.pending(mixed, NOW)
    with mixed:
        mixed.execute("UPDATE approval SET state='revoked' WHERE source_kind='run'")
    assert "projected-name.sh" not in userrun.pending_text(mixed)
    switch(command, "run", "legacy")
    assert userrun.pending_text(mixed) == original
    assert approval_row(mixed, "run", "shared") == "revoked"


@m2c
def test_task_board_and_telegram_render_the_same_projected_risk_and_order(mixed, command):
    second = "bbbbbbbb-other-worker"
    with mixed:
        store.insert_session(mixed, second, "claude", None, [], "/tmp", None, NOW - 500)
        add_remote(mixed, "second", "queued", created=NOW - 50)
        mixed.execute("UPDATE remote_ask SET session_id=? WHERE token='second'", (second,))
        approval.follow(mixed, "remote", ["second"], NOW)
    switch(command, "remote")
    with mixed:
        for token, label, risk in [("shared", "first label", "high"), ("second", "second label", "low")]:
            mixed.execute("UPDATE approval SET subject=?, risk=? WHERE source_kind='remote' AND source_id=?",
                          (label, risk, token))
    ordered = [item for item in inbox(command)["items"] if item["source_kind"] == "remote"]
    assert {item["subject"] for item in ordered} == {"first label", "second label"}
    for view in (tasks.render(mixed, NOW), remote.pending(mixed, NOW)):
        lines = view.splitlines()
        positions = [next(i for i, line in enumerate(lines)
                          if item["subject"] in line and re.search(rf"\b{re.escape(item['risk'])}\b", line))
                     for item in ordered]
        assert positions[0] < positions[1]


@m2c
def test_batch_preview_preserves_each_deadline_and_rechecks_expired_member(benv, command, monkeypatch):  # noqa: F811
    monkeypatch.setattr(time, "time", lambda: T0)
    early = register(benv, script(benv, "first.sh"), ttl=60)
    later = register(benv, script(benv, "second.sh"), ttl=600)
    switch(command, "run")
    userrun.flush(benv.conn, benv.ch, T0, log=quiet)
    batch_flush(benv)
    ext, data = batch_card(benv)
    displayed = {i["source_id"]: i["expires_at"] for i in inbox(command)["items"] if i["source_kind"] == "run"}
    assert displayed == {early: T0 + 60, later: T0 + 600}
    members_checked(benv, T0 + 60)
    _, hit = press(benv, data, ext, now=T0 + 60)
    assert hit.run is None and ran(benv) == 0
    assert row(benv, early)["expires_at"] == displayed[early]
    assert row(benv, later)["expires_at"] == displayed[later] and row(benv, later)["state"] == "announced"


@m2c
@pytest.mark.parametrize("state", approval.STATES)
def test_s9_native_id_state_and_deadline_survive_repeated_projection(mixed, command, state):
    inbox(command)  # Verify the new interface before seeding the native S9 source.
    with mixed:
        mixed.execute("INSERT INTO operation_request (id, kind, requester, canonical_subject, destination, payload_digest,"
                      " created_at, expires_at, state) VALUES ('shared','attachment',?,'report','telegram:test','abc',?,?,?)",
                      (WORKER, NOW - 30, NOW + 570, state))
        if state in ("approved", "declined"):
            mixed.execute("UPDATE operation_request SET decided_at=?, decided_by='telegram:owner' WHERE id='shared'", (NOW,))
        approval.follow(mixed, "operation", ["shared"], NOW)
        approval.sync(mixed, NOW)
        approval.sync(mixed, NOW + 1)
    switch(command, "operation")
    open_ids = [(i["source_kind"], i["source_id"]) for i in inbox(command)["items"]]
    assert open_ids.count(("operation", "shared")) == int(state in ("requested", "presented"))
    matches = [i for i in approval.items(mixed) if i["source_kind"] == "operation" and i["source_id"] == "shared"]
    assert [(i["state"], i["expires_at"]) for i in matches] == [(state, NOW + 570)]
    assert approval_row(mixed, "run", "shared") == "presented"


@pytest.mark.parametrize("mode", ["legacy", pytest.param("ledger", marks=m2c)])
def test_cutover_rollback_keeps_codex_card_decisions_in_the_bridge(mixed, command, mode):
    bridge, events = produced(click=False)
    offer = events[0]
    with mixed:
        approval.record(mixed, offer)
    if mode == "ledger":
        switch(command, "codex")
        assert any((i["source_kind"], i["source_id"], i["state"]) == ("codex", offer["source_id"], "presented")
                   for i in inbox(command)["items"])
        switch(command, "codex", "legacy")
    assert bridge.sent == []
    assert approval_row(mixed, "codex", offer["source_id"]) == "presented"
    bridge.app.click(bridge.bot.callback())
    assert bridge.sent == [{"id": 0, "result": {"decision": "accept"}}]


@pytest.mark.parametrize("card", ["original", "different-card"])
@pytest.mark.parametrize("mode", ["legacy", pytest.param("ledger", marks=m2c)])
def test_only_the_original_card_decides_a_remote_item_or_issues_a_grant(mixed, command, mode, card, monkeypatch):
    # A grantable away-mode prompt: everything but the card check would let "g" answer it and issue a grant.
    monkeypatch.setattr(store, "approvals_trusted", lambda: True)
    with mixed:
        mixed.execute("UPDATE remote_ask SET state='sent', external_id='original', thread_ref='chat', mode='away', "
                      "grant_kind='Bash: git log', grant_root='/tmp' WHERE token='shared'")
        approval.follow(mixed, "remote", ["shared"], NOW)
    assert remote._grantable(mixed, remote._rows(mixed, "token = ?", ("shared",))[0])
    if mode == "ledger":
        switch(command, "remote")
    with mixed:
        # A forged display row claims the other card approved it; only the source card check may decide.
        mixed.execute("UPDATE approval SET state='approved', receipt_ref='different-card' WHERE source_kind='remote'")
        _, edited = remote.answer_button(mixed, "chat", card, "ask:shared:g", NOW, author="telegram:owner")
    asked = mixed.execute("SELECT state, answer FROM remote_ask WHERE token='shared'").fetchone()
    grants = mixed.execute("SELECT COUNT(*) FROM remote_grant").fetchone()[0]
    ledger = mixed.execute("SELECT state, decided_at, receipt_ref FROM approval "
                           "WHERE source_kind='remote' AND source_id='shared'").fetchone()
    if card == "original":
        # Legacy writes continue in either mode: the source row, the grant and the dual-written ledger row.
        assert edited is not None and asked == ("done", "y") and grants == 1
        assert ledger == ("approved", NOW, None)
    else:
        assert edited is None and asked == ("sent", None) and grants == 0
        assert ledger == ("approved", None, "different-card")


@pytest.mark.parametrize("mode", ["legacy", pytest.param("ledger", marks=m2c)])
def test_rollback_and_listener_restart_cannot_rearm_a_presented_run(env, command, monkeypatch, mode):  # noqa: F811
    monkeypatch.setattr(time, "time", lambda: T0)
    rid = register(env, script(env))
    code = announce(env)
    if mode == "ledger":
        switch(command, "run")
        assert any(i["source_id"] == rid for i in inbox(command)["items"])
        switch(command, "run", "legacy")
    userrun.reset()
    userrun.flush(env.conn, env.ch, T0 + 1, log=quiet)
    _, reply = type_code(env, code, now=T0 + 2)
    assert reply.run is None and ran(env) == 0
    assert row(env, rid)["state"] not in ("requested", "announced")


@pytest.mark.parametrize("mode", ["legacy", pytest.param("ledger", marks=m2c)])
def test_s9_display_cannot_extend_or_consume_a_live_source_card(operation_env, mode, command, monkeypatch):  # noqa: F811
    e = operation_env
    s9.refuse_attach(e, monkeypatch)
    source = s9.only(e)
    deadline = source["created_at"] + 600
    assert source["expires_at"] == deadline
    s9.cycle(e, source["created_at"] + 1)
    if mode == "ledger":
        # The inbox switch is an operator action after the worker has requested the attachment.
        monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
        switch(command, "operation")
        for _ in range(2):
            rows = [i for i in inbox(command)["items"]
                    if (i["source_kind"], i["source_id"]) == ("operation", source["id"])]
            assert [(i["state"], i["expires_at"]) for i in rows] == [("presented", deadline)]
    assert s9.only(e)["state"] == "presented" and s9.delivered(e) == []
    s9.type_in(e, s9.group(1, s9.code_of(e)), deadline)
    s9.cycle(e, deadline + 1)
    assert s9.only(e)["state"] == "expired" and s9.delivered(e) == []


@pytest.mark.parametrize("mode", ["legacy", pytest.param("ledger", marks=m2c)])
def test_s9_forged_ledger_approval_neither_delivers_nor_consumes_the_code(operation_env, mode, command, monkeypatch):  # noqa: F811
    e = operation_env
    s9.refuse_attach(e, monkeypatch)
    source = s9.only(e)
    s9.cycle(e, source["created_at"] + 1)
    code = s9.code_of(e)
    if mode == "ledger":
        monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
        switch(command, "operation")
    with e.conn:
        e.conn.execute("UPDATE approval SET state='approved', decided_at=?, actor_ref='telegram:owner' "
                       "WHERE source_kind='operation' AND source_id=?", (source["created_at"] + 2, source["id"]))
    s9.cycle(e, source["created_at"] + 3)
    assert s9.only(e)["state"] == "presented" and s9.delivered(e) == []
    # The legitimate code still works: the forged display row consumed nothing.
    s9.type_in(e, s9.group(1, code), source["created_at"] + 30)
    assert s9.only(e)["state"] == "approved" and len(s9.delivered(e)) == 1
