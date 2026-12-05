"""M2a: run/remote approval read model and shadow comparison (docs/design/m2.md).

Regression tests pin what the legacy run and remote-ask records show today. Strict xfail tests record the M2a
contract: an `approval` ledger plus an append-only `approval_transition` log, imported once per native source ID
at upgrade, written alongside each legacy run/remote transition (dual-write), reconciled by `approval.sync`,
compared by `approval.mismatches` and shown by `stoner approval [--json]`, which never syncs or writes. Only
permission asks are approvals: AskUserQuestion choices/questions and Codex status-only notices stay out. Every ledger row is a display and audit projection: authority stays with the source
process (listen memory for run codes, the button check for remote asks). M2b (managed Codex producer) and M2c
(inbox switch-over) are out of scope; the user-facing /pending, run list and task board stay as they are.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

from stoner import cli, remote, store, tasks, userrun
from tests.test_userrun import (  # noqa: F401  (env and _fresh_listen are fixtures)
    OWNER, RUN_CHAT, _fresh_listen, announce, env, execute, quiet, ran, register, row, script, type_code,
)

NOW = 1_800_000_000.0
SECRET = "sk-live-M2A-SECRET-0042"
WORKER = "aaaaaaaa-1111-2222-3333-444444444444"
CODEX = "bbbbbbbb-1111-2222-3333-444444444444"

# (id, state, approved_by, approved_at) of legacy user_run rows
RUNS = [
    ("run-req", "requested", None, None),
    ("run-ann", "announced", None, None),
    ("run-done", "done", f"telegram:{OWNER}", NOW - 30),
    ("run-fail", "failed", f"telegram:{OWNER}", NOW - 35),
    ("run-noactor", "done", None, None),
    ("run-exp", "expired", None, None),
    ("run-cancel", "canceled", None, None),
    ("run-lost", "lost", f"telegram:{OWNER}", NOW - 40),
]
# (token, state, answer, danger) of legacy remote_ask permission rows
REMOTES = [
    ("tok-queued", "queued", None, None),
    ("tok-sent", "sent", None, None),
    ("tok-yes", "done", "y", None),
    ("tok-no", "done", "n", None),
    ("tok-danger", "done", None, "rm"),
    ("tok-exp", "expired", None, None),
    ("tok-grant", "done", "y", None),  # 'same kind' button: stored as y (remote.answer_button) plus a remote_grant row
]
RUN_STATES = {"run-req": "requested", "run-ann": "presented", "run-done": "approved", "run-fail": "approved",
              "run-exp": "expired", "run-cancel": "revoked", "run-lost": "execution-unknown"}
REMOTE_STATES = {"tok-queued": "requested", "tok-sent": "presented", "tok-yes": "approved", "tok-no": "declined",
                 "tok-exp": "expired", "tok-grant": "approved",
                 # a button-less danger notice closed with no answer: nothing observed, so neither approved nor declined
                 "tok-danger": "execution-unknown"}
# remote_ask rows that are not approvals: AskUserQuestion choices/questions and Codex status-only notices (M2b)
NOT_APPROVALS = ["tok-choice", "tok-question", "tok-codex"]
STATE_VOCABULARY = {"requested", "presented", "approved", "declined", "expired", "revoked", "execution-unknown"}


def add_run(conn, run_id, state, approved_by=None, approved_at=None, created=NOW - 100):
    conn.execute(
        "INSERT INTO user_run (id, path, sha256, size, summary, requester, state, created_at, expires_at, announced_at, "
        "channel, thread_ref, external_id, approved_by, approved_at, approved_ext, started_at, finished_at, exit_code) "
        "VALUES (?, ?, ?, 12, ?, ?, ?, ?, ?, ?, 'telegram', ?, ?, ?, ?, ?, ?, ?, ?)",
        (run_id, f"/scripts/{run_id}.sh", "ab" * 32, f"job {run_id}", WORKER, state, created, created + 1800,
         None if state == "requested" else created + 5, RUN_CHAT, f"{RUN_CHAT}:{run_id}", approved_by, approved_at,
         f"{RUN_CHAT}:9" if approved_by else None, approved_at, NOW - 10 if state in ("done", "failed") else None,
         0 if state == "done" else 1 if state == "failed" else None))


def add_remote(conn, token, state, answer=None, danger=None, created=NOW - 100):
    conn.execute(
        "INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at, sent_at, answered_at, "
        "answer, danger, command, full_summary, sent_text) VALUES (?, ?, 'permission', 'Bash', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (token, WORKER, f"ask {token}", state, created, None if state == "queued" else created + 2,
         NOW - 20 if answer else None, answer, danger, f"deploy --token {SECRET}", f"Bash: deploy --token {SECRET}",
         f"permission card {SECRET}"))


@pytest.fixture
def ledger(monkeypatch):
    """A ledger with legacy run and remote rows, written as the current code writes them."""
    monkeypatch.setattr(time, "time", lambda: NOW)
    conn = store.connect()
    with conn:
        for sid, agent in ((WORKER, "claude"), (CODEX, "codex")):
            conn.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at) VALUES (?, ?, ?, ?)",
                         (sid, agent, NOW - 500, NOW - 1))
        for run in RUNS:
            add_run(conn, *run)
        for token, state, answer, danger in REMOTES:
            add_remote(conn, token, state, answer, danger)
        conn.execute("INSERT INTO remote_grant (session_id, category, granted_by, token, created_at, expires_at, root) "
                     "VALUES (?, 'Bash: uv run pytest', ?, 'tok-grant', ?, ?, '/repo')",
                     (WORKER, f"telegram:{OWNER}", NOW - 20, NOW + 1780))
    yield conn
    conn.close()


def add_non_approvals(conn):
    """remote_ask rows the read model must leave out: AskUserQuestion answers and Codex status-only notices."""
    add_remote(conn, "tok-choice", "done", "2")
    add_remote(conn, "tok-question", "sent")
    add_remote(conn, "tok-codex", "sent")
    conn.execute("UPDATE remote_ask SET kind = 'choice', options = '[\"a\", \"b\"]' WHERE token = 'tok-choice'")
    conn.execute("UPDATE remote_ask SET kind = 'question', tool_name = NULL WHERE token = 'tok-question'")
    conn.execute("UPDATE remote_ask SET session_id = ?, mode = ?, tool_name = NULL WHERE token = 'tok-codex'",
                 (CODEX, remote.CODEX_WORKER))


APPROVAL_KEYS = {("run", r[0]) for r in RUNS} | {("remote", r[0]) for r in REMOTES}


def sources(conn):
    """Snapshot of the legacy source rows: the ledger must never change these."""
    return (conn.execute("SELECT * FROM user_run ORDER BY id").fetchall(),
            conn.execute("SELECT * FROM remote_ask ORDER BY token").fetchall(),
            conn.execute("SELECT * FROM remote_grant ORDER BY id").fetchall())


def has_table(conn, name) -> bool:
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone())


def approvals(conn) -> dict:
    """(source_kind, source_id) → approval row, every column."""
    assert has_table(conn, "approval"), "M2a approval ledger is missing"
    cur = conn.execute("SELECT * FROM approval")
    names = [d[0] for d in cur.description]
    return {(r["source_kind"], r["source_id"]): r for r in (dict(zip(names, v)) for v in cur.fetchall())}


def transitions(conn) -> list[tuple]:
    assert has_table(conn, "approval_transition"), "M2a transition log is missing"
    return conn.execute("SELECT * FROM approval_transition ORDER BY rowid").fetchall()


def rerun_migration(conn):
    """Make the next connect take the migration path again, as an upgrade or a crash before the version stamp."""
    with conn:
        conn.execute("PRAGMA user_version = 1")
    return store.connect()


def all_text(conn) -> str:
    rows = [*conn.execute("SELECT * FROM approval").fetchall(), *transitions(conn)]
    return json.dumps(rows, default=str)


def approval_cli(monkeypatch, capsys, *args) -> str:
    """`stoner approval` (singular, lists with no arguments, like task/memo/tag/goal)."""
    monkeypatch.setattr(sys, "argv", ["stoner", "approval", *args])
    cli.main()
    return capsys.readouterr().out


def approvals_cli(monkeypatch, capsys) -> dict:
    return json.loads(approval_cli(monkeypatch, capsys, "--json"))


def ledger_counts(conn) -> tuple[int, int]:
    return (conn.execute("SELECT COUNT(*) FROM approval").fetchone()[0], len(transitions(conn)))


def views(conn) -> tuple[str, str]:
    """What the user sees today: the run list (/run list) and the task board's approval line."""
    return userrun.pending_text(conn), tasks.render(conn, NOW)


# ---------- regression: what the legacy records show today ----------

def test_run_list_shows_open_requests_by_id_and_state(ledger, monkeypatch):
    monkeypatch.setenv("STONER_LANG", "en")
    text = userrun.pending_text(ledger)
    lines = text.splitlines()
    assert [line.split()[0] for line in lines] == ["#run-req", "#run-ann"]
    assert "being announced" in lines[0] and "waiting for approval" in lines[1]
    assert "/scripts/run-ann.sh" in lines[1]


def test_task_board_lists_sessions_with_sent_permission_buttons(ledger, monkeypatch):
    monkeypatch.setenv("STONER_LANG", "en")
    first = tasks.render(ledger, NOW).splitlines()[0]
    assert first == f"[awaiting approval] {WORKER[:8]}"


def test_pending_lists_queued_and_dangerous_asks_without_command_text(ledger, monkeypatch):
    monkeypatch.setenv("STONER_LANG", "en")
    other = "cccccccc-1111-2222-3333-444444444444"
    with ledger:
        # One open window per session: a queued ask for the worker, a dangerous notice for another session.
        ledger.execute("DELETE FROM remote_ask WHERE token NOT IN ('tok-queued', 'tok-danger')")
        ledger.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at) VALUES (?, 'claude', ?, ?)",
                       (other, NOW - 500, NOW - 200))
        ledger.execute("UPDATE agent_session SET last_seen_at = ?", (NOW - 200,))  # no hook activity since
        ledger.execute("UPDATE remote_ask SET session_id = ? WHERE token = 'tok-danger'", (other,))
        before = sources(ledger)
        text = remote.pending(ledger, NOW)
    lines = text.splitlines()
    assert len(lines) == 3 and SECRET not in text and "deploy" not in text
    assert lines[0].startswith("⏳") and "Bash · ask tok-queued" in lines[0]
    assert lines[1].startswith("⚠️")
    assert lines[2].startswith("🔓") and "'Bash: uv run pytest'" in lines[2]  # the active grant from tok-grant
    assert sources(ledger) == before


def test_reading_views_leaves_source_rows_and_columns_untouched(ledger):
    before = sources(ledger)
    columns = {t: [r[1] for r in ledger.execute(f"PRAGMA table_info({t})")] for t in ("user_run", "remote_ask")}
    views(ledger)
    again = store.connect()
    assert sources(again) == before
    assert {t: [r[1] for r in again.execute(f"PRAGMA table_info({t})")] for t in columns} == columns


# ---------- M2a: storage and migration ----------

def test_fresh_install_has_empty_ledger_with_unique_source_and_event_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "fresh.sqlite"))
    conn = store.connect()
    assert approvals(conn) == {} and transitions(conn) == []
    cols = {r[1] for r in conn.execute("PRAGMA table_info(approval)")}
    assert {"id", "source_kind", "source_id", "subject", "scope", "risk", "requested_by", "created_at", "shown_at",
            "expires_at", "state", "decided_at", "actor_ref", "receipt_ref"} <= cols
    uniques = [[r[2] for r in conn.execute(f"PRAGMA index_info('{name}')")]
               for _, name, unique, *_ in conn.execute("PRAGMA index_list(approval)") if unique]
    assert ["source_kind", "source_id"] in uniques
    t_uniques = [[r[2] for r in conn.execute(f"PRAGMA index_info('{name}')")]
                 for _, name, unique, *_ in conn.execute("PRAGMA index_list(approval_transition)") if unique]
    assert ["approval_id", "source_event_id"] in t_uniques


def test_upgrade_imports_each_run_and_remote_once_with_native_source_id(ledger):
    with ledger:
        add_non_approvals(ledger)
    conn = rerun_migration(ledger)
    rows = approvals(conn)
    assert set(rows) == APPROVAL_KEYS  # choices, questions and Codex notices are not approvals
    count = len(transitions(conn))
    assert count >= len(rows)  # every imported item has at least its current state recorded
    conn = rerun_migration(conn)
    assert set(approvals(conn)) == set(rows) and len(transitions(conn)) == count


def test_upgrade_leaves_legacy_rows_and_presentation_unchanged(ledger):
    before, shown = sources(ledger), views(ledger)
    conn = rerun_migration(ledger)
    approvals(conn)
    assert sources(conn) == before
    assert views(conn) == shown


# ---------- M2a: state vocabulary and evidence ----------

def test_run_states_map_to_shared_vocabulary(ledger):
    rows = approvals(rerun_migration(ledger))
    assert {sid: rows[("run", sid)]["state"] for sid in RUN_STATES} == RUN_STATES
    assert {r["state"] for r in rows.values()} <= STATE_VOCABULARY


def test_remote_states_map_to_shared_vocabulary(ledger):
    rows = approvals(rerun_migration(ledger))
    assert {tok: rows[("remote", tok)]["state"] for tok in REMOTE_STATES} == REMOTE_STATES
    assert rows[("remote", "tok-yes")]["decided_at"] == NOW - 20
    # remote_ask records no presser, so the actor stays unknown even for a pressed button (the grant row's
    # granted_by is the grant's record, not evidence the ledger copies)
    assert {tok: rows[("remote", tok)]["actor_ref"] for tok in REMOTE_STATES} == dict.fromkeys(REMOTE_STATES)


def test_consent_is_never_inferred_from_execution_or_closed_status(ledger):
    rows = approvals(rerun_migration(ledger))
    for key in (("run", "run-noactor"), ("remote", "tok-danger")):
        assert rows[key]["state"] in STATE_VOCABULARY - {"approved"}, key
        assert rows[key]["actor_ref"] is None and rows[key]["decided_at"] is None, key


def test_actor_and_deadlines_come_from_the_source_row(ledger):
    rows = approvals(rerun_migration(ledger))
    done = rows[("run", "run-done")]
    assert (done["actor_ref"], done["decided_at"]) == (f"telegram:{OWNER}", NOW - 30)
    lost = rows[("run", "run-lost")]  # approved, only the outcome is unknown
    assert (lost["state"], lost["actor_ref"], lost["decided_at"]) == ("execution-unknown", f"telegram:{OWNER}", NOW - 40)
    for run_id, *_ in RUNS:  # display never extends a member deadline
        src = ledger.execute("SELECT created_at, expires_at, requester FROM user_run WHERE id = ?", (run_id,)).fetchone()
        item = rows[("run", run_id)]
        assert (item["created_at"], item["expires_at"], item["requested_by"]) == src


def test_ledger_keeps_no_codes_commands_or_card_text(ledger):
    conn = rerun_migration(ledger)
    approvals(conn)
    text = all_text(conn)
    assert SECRET not in text and "deploy --token" not in text


def test_codex_notices_and_question_answers_are_not_projected(ledger):
    """Codex status-only remote_ask rows (mode codex-worker, M2b) and AskUserQuestion choice/question rows are not
    approvals; neither import nor sync puts them in the ledger, whatever their state or answer."""
    from stoner import approval
    with ledger:
        add_non_approvals(ledger)
        ledger.execute("INSERT INTO session_wait (session_id, since, reason) VALUES (?, ?, 'permission')",
                       (CODEX, NOW - 60))
        approval.sync(ledger, NOW)
        ledger.execute("UPDATE remote_ask SET state = 'done', answer = 'y', answered_at = ? "
                       "WHERE token IN ('tok-question', 'tok-codex')", (NOW,))
        approval.sync(ledger, NOW + 1)
    rows = approvals(ledger)
    assert set(rows) == APPROVAL_KEYS
    assert not {tok for _, tok in rows} & set(NOT_APPROVALS)
    assert approval.mismatches(ledger) == []  # left out on purpose, so not reported as missing either


# ---------- M2a: projection and append-only history ----------

def test_sync_is_idempotent_and_appends_one_transition_per_source_change(ledger):
    from stoner import approval
    with ledger:
        approval.sync(ledger, NOW)
        approval.sync(ledger, NOW)
    first = transitions(ledger)
    assert set(approvals(ledger)) == APPROVAL_KEYS
    with ledger:
        ledger.execute("UPDATE user_run SET state = 'expired' WHERE id = 'run-ann'")
        approval.sync(ledger, NOW + 5)
        approval.sync(ledger, NOW + 6)
    after = transitions(ledger)
    assert after[:len(first)] == first  # history is append-only
    assert len(after) == len(first) + 1
    assert approvals(ledger)[("run", "run-ann")]["state"] == "expired"


def test_new_source_rows_are_projected_once(ledger):
    from stoner import approval
    with ledger:
        approval.sync(ledger, NOW)
        add_run(ledger, "run-new", "requested", created=NOW)
        add_remote(ledger, "tok-new", "sent", created=NOW)
        approval.sync(ledger, NOW + 1)
        approval.sync(ledger, NOW + 2)
    rows = approvals(ledger)
    assert rows[("run", "run-new")]["state"] == "requested" and rows[("remote", "tok-new")]["state"] == "presented"
    assert ledger.execute("SELECT COUNT(*) FROM approval WHERE source_id IN ('run-new', 'tok-new')").fetchone()[0] == 2


# ---------- M2a: shadow comparison ----------

def test_shadow_comparison_is_clean_after_sync(ledger):
    from stoner import approval
    with ledger:
        approval.sync(ledger, NOW)
    assert approval.mismatches(ledger) == []


def test_shadow_comparison_reports_drift_and_fixes_nothing(ledger):
    from stoner import approval
    with ledger:
        approval.sync(ledger, NOW)
        ledger.execute("UPDATE approval SET state = 'approved' WHERE source_kind = 'run' AND source_id = 'run-ann'")
        ledger.execute("DELETE FROM remote_ask WHERE token = 'tok-exp'")
        add_run(ledger, "run-unsynced", "requested", created=NOW)
    before, ledger_before = sources(ledger), approvals(ledger)
    found = {(m["source_kind"], m["source_id"]): (m["ledger_state"], m["source_state"])
             for m in approval.mismatches(ledger)}
    assert found == {("run", "run-ann"): ("approved", "presented"),
                     ("remote", "tok-exp"): ("expired", None),
                     ("run", "run-unsynced"): (None, "requested")}
    assert sources(ledger) == before and approvals(ledger) == ledger_before


def test_approval_cli_reports_without_syncing_and_writes_nothing(ledger, monkeypatch, capsys):
    """`stoner approval --json` shows the ledger and the current shadow differences as they are. It never syncs:
    a CLI that re-projected first would always report an empty comparison, leaving M2c nothing to compare."""
    conn = rerun_migration(ledger)  # the upgrade imports the existing rows
    before, shown, counts = sources(conn), views(conn), ledger_counts(conn)
    out = approvals_cli(monkeypatch, capsys)
    assert {"items", "mismatches"} <= out.keys() and out["mismatches"] == []
    assert {(i["source_kind"], i["source_id"]) for i in out["items"]} == APPROVAL_KEYS
    assert SECRET not in json.dumps(out)
    # A legacy write the ledger missed (no dual-write ran): the CLI reports it and leaves both sides alone.
    with conn:
        conn.execute("UPDATE user_run SET state = 'expired' WHERE id = 'run-ann'")
    drifted = sources(conn)
    out = approvals_cli(monkeypatch, capsys)
    assert [(m["source_kind"], m["source_id"], m["ledger_state"], m["source_state"]) for m in out["mismatches"]] == [
        ("run", "run-ann", "presented", "expired")]
    assert ledger_counts(conn) == counts and approvals(conn)[("run", "run-ann")]["state"] == "presented"
    assert sources(conn) == drifted
    listing = approval_cli(monkeypatch, capsys)  # no arguments: a readable list, same redaction
    assert "run-ann" in listing and SECRET not in listing
    assert ledger_counts(conn) == counts
    with conn:
        conn.execute("UPDATE user_run SET state = 'announced' WHERE id = 'run-ann'")
    assert views(conn) == shown and sources(conn) == before


# ---------- M2a: the ledger follows the real source paths (dual-write, no explicit sync) ----------

def ledger_states(conn, kind, source_id) -> list[str]:
    """States the transition log recorded for one item, oldest first."""
    item = approvals(conn)[(kind, source_id)]
    cols = [r[1] for r in conn.execute("PRAGMA table_info(approval_transition)")]
    return [dict(zip(cols, r))["state"] for r in conn.execute(
        "SELECT * FROM approval_transition WHERE approval_id = ? ORDER BY rowid", (item["id"],))]


def test_run_path_writes_ledger_at_each_legacy_transition(env):  # noqa: F811 (fixture)
    run_id = register(env, script(env))
    assert approvals(env.conn)[("run", run_id)]["state"] == "requested"
    code = announce(env)
    assert approvals(env.conn)[("run", run_id)]["state"] == "presented"
    m, r = type_code(env, code)
    assert execute(env, m, r) == "done"
    item = approvals(env.conn)[("run", run_id)]
    assert (item["state"], item["actor_ref"]) == ("approved", f"telegram:{OWNER}")
    assert ledger_states(env.conn, "run", run_id) == ["requested", "presented", "approved"]
    from stoner import approval
    assert approval.mismatches(env.conn) == []
    assert code not in all_text(env.conn)


class _ButtonChannel:
    name = "telegram"

    def __init__(self):
        self.sent, self.answers, self._next = [], [], 900

    def _ext(self, thread_ref):
        self._next += 1
        return f"{thread_ref}:{self._next}"

    def reply(self, thread_ref, text, reply_to_ext, footer=None, files=()):
        self.sent.append(text)
        return self._ext(thread_ref)

    def send_buttons(self, thread_ref, text, buttons):
        self.sent.append(text)
        return self._ext(thread_ref)

    def answer_callback(self, callback_id, text):
        self.answers.append(text)

    def edit_message(self, thread_ref, external_id, text):
        pass


def test_remote_path_writes_ledger_when_recorded_sent_and_answered(monkeypatch):
    """Same flow as test_remote's allow button: PermissionRequest → notification → buttons → press."""
    from stoner import adapters, approval, hook, ingress
    from stoner.channels import Inbound
    chat = "55"
    monkeypatch.setattr(remote, "from_channel", lambda conn, sid: True)
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    from tests.test_remote import dialog
    monkeypatch.setattr(remote, "_screen", lambda s: dialog("uv run pytest -q"))
    monkeypatch.setattr(adapters, "cmux_surface_of", lambda pid: "SURF")
    monkeypatch.setattr(remote, "_cmux", lambda *a: True)
    conn = store.connect()
    with conn:
        store.set_setting(conn, "telegram_allowed_users", OWNER)
        store.set_setting(conn, "telegram_chat", chat)
    hook.handle("claude", {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": "/tmp"}, 10.0)
    with conn:
        conn.execute("UPDATE agent_session SET cmux_surface = 'SURF' WHERE session_id = 's1'")
    remote.handle_hook("claude", {"session_id": "s1", "hook_event_name": "PermissionRequest", "tool_name": "Bash",
                                  "tool_input": {"command": "uv run pytest -q", "description": "test"}}, 100.0)
    token, = [r[0] for r in conn.execute("SELECT token FROM remote_ask")]
    assert approvals(conn)[("remote", token)]["state"] == "requested"
    remote.handle_hook("claude", {"session_id": "s1", "hook_event_name": "Notification",
                                  "notification_type": "permission_prompt", "message": "needs permission"}, 106.0)
    ch = _ButtonChannel()
    remote.flush(conn, ch, 107.0, chat)
    assert approvals(conn)[("remote", token)]["state"] == "presented"
    m = Inbound("telegram", "cb:120", chat, OWNER, "me", f"ra:{token}:y", f"{chat}:901", False, True, callback_id="1")
    ingress._reply_direct(ch, ingress.ingest(conn, [m], "1", "telegram", 120.0), log=lambda *_: None, conn=conn)
    assert conn.execute("SELECT state FROM remote_ask WHERE token = ?", (token,)).fetchone()[0] == "done"
    item = approvals(conn)[("remote", token)]
    # Live press: the actor may be recorded from the verified press (unlike imported rows), never anyone else.
    assert (item["state"], item["decided_at"]) == ("approved", 120.0) and item["actor_ref"] in (None, f"telegram:{OWNER}")
    assert ledger_states(conn, "remote", token) == ["requested", "presented", "approved"]
    assert approval.mismatches(conn) == []


# ---------- M2a: a ledger row grants nothing ----------

def test_forged_or_deleted_ledger_rows_neither_run_nor_block_a_run(env):  # noqa: F811 (fixture)
    from stoner import approval
    run_id = register(env, script(env))
    code = announce(env)
    with env.conn:
        approval.sync(env.conn, 1000.0)
        env.conn.execute("UPDATE approval SET state = 'approved', actor_ref = ?, decided_at = 1000 "
                         "WHERE source_kind = 'run' AND source_id = ?", (f"telegram:{OWNER}", run_id))
    userrun.flush(env.conn, env.ch, 1001.0, log=quiet)
    assert row(env, run_id)["state"] == "announced" and ran(env) == 0
    with env.conn:
        env.conn.execute("DELETE FROM approval")
        env.conn.execute("DELETE FROM approval_transition")
    m, r = type_code(env, code, now=1002.0)
    assert execute(env, m, r) == "done" and ran(env) == 1
    with env.conn:
        approval.sync(env.conn, 1003.0)
    item = approvals(env.conn)[("run", run_id)]
    assert (item["state"], item["actor_ref"]) == ("approved", f"telegram:{OWNER}")
    assert code not in all_text(env.conn)


def test_forged_ledger_row_does_not_answer_a_remote_ask_or_grant(ledger, monkeypatch, capsys):
    from stoner import approval
    with ledger:
        approval.sync(ledger, NOW)
        ledger.execute("UPDATE approval SET state = 'approved', actor_ref = 'telegram:1', decided_at = ? "
                       "WHERE source_kind = 'remote' AND source_id = 'tok-sent'", (NOW,))
        ledger.execute("INSERT INTO approval_transition (approval_id, source_event_id, state, at) "
                       "SELECT id, 'forged', 'approved', ? FROM approval WHERE source_id = 'tok-sent'", (NOW,))
    before = sources(ledger)
    with ledger:
        approval.sync(ledger, NOW + 1)
    approvals_cli(monkeypatch, capsys)
    assert sources(store.connect()) == before
    asked = ledger.execute("SELECT state, answer, answered_at FROM remote_ask WHERE token = 'tok-sent'").fetchone()
    assert asked == ("sent", None, None)


# ---------- M2a: the shadow never blocks the source path, and misses stay visible ----------

def test_failing_shadow_write_does_not_stop_flush_or_its_clean_up(ledger, monkeypatch):
    """A ledger failure (any exception) rolls back only the shadow write: flush still applies its legacy writes,
    deletes rows past retention and returns, so the rest of the listen pass runs."""
    from stoner import approval

    def broken(*a, **k):
        raise RuntimeError("shadow broke")
    monkeypatch.setattr(approval, "_apply", broken)
    with ledger:
        add_remote(ledger, "tok-old", "done", "y", created=NOW - 9 * 86400)
        ledger.execute("UPDATE remote_ask SET state = 'cancelled' WHERE token = 'tok-sent'")
    remote.flush(ledger, _ButtonChannel(), NOW, None)
    assert ledger.execute("SELECT 1 FROM remote_ask WHERE token = 'tok-old'").fetchone() is None
    assert ledger.execute("SELECT state FROM remote_ask WHERE token = 'tok-sent'").fetchone()[0] == "stale"


def test_missed_dual_write_stays_visible_after_flush(ledger, monkeypatch, capsys):
    """flush catches up every kept permission row and marks what it had to fill as 'sync': a write the dual-write
    missed is reported (caught_by_sync), never silently absorbed, whether flush made it (tok-sent) or a decision
    path outside the pass did (tok-yes, M2c: such a miss must raise the missing-event rate, not linger as drift)."""
    from stoner import approval
    with ledger:
        approval.sync(ledger, NOW, origin="import")
    monkeypatch.setattr(remote, "_ledger", lambda *a, **k: None)  # a legacy write path without its dual-write
    with ledger:
        ledger.execute("UPDATE remote_ask SET state = 'cancelled' WHERE token = 'tok-sent'")  # flush turns it stale
        ledger.execute("UPDATE remote_ask SET answer = 'n' WHERE token = 'tok-yes'")  # a decision outside flush
    remote.flush(ledger, _ButtonChannel(), NOW, None)
    out = approvals_cli(monkeypatch, capsys)
    assert sorted((c["source_kind"], c["source_id"], c["state"]) for c in out["caught_by_sync"]) == [
        ("remote", "tok-sent", "execution-unknown"), ("remote", "tok-yes", "declined")]
    assert out["mismatches"] == []


def test_retention_exception_covers_only_closed_items(ledger):
    """A remote source the 7-day clean-up deleted is history when its item was closed, drift when still open."""
    from stoner import approval
    with ledger:
        approval.sync(ledger, NOW)
        ledger.execute("UPDATE approval SET created_at = ? WHERE source_id IN ('tok-sent', 'tok-exp')",
                       (NOW - 8 * 86400,))
        ledger.execute("DELETE FROM remote_ask WHERE token IN ('tok-sent', 'tok-exp')")
    found = {m["source_id"]: (m["ledger_state"], m["source_state"]) for m in approval.mismatches(ledger, NOW)}
    assert found == {"tok-sent": ("presented", None)}


# ---------- M2a: mixed-version readers and rollback ----------

# Last main commit before M2a. Its src is what an operator rolls back to.
OLD_REF = "70f9fa8"
_OLD_VIEWS = """
import json, time
time.time = lambda: {now}
from stoner import store, tasks, userrun
conn = store.connect()
print(json.dumps([userrun.pending_text(conn), tasks.render(conn, {now})]))
"""


@pytest.fixture(scope="module")
def old_src(tmp_path_factory):
    repo = Path(__file__).resolve().parents[1]
    if not shutil.which("git") or subprocess.run(["git", "-C", str(repo), "cat-file", "-e", f"{OLD_REF}^{{commit}}"],
                                                 capture_output=True).returncode:
        pytest.skip(f"pre-M2a commit {OLD_REF} is not available")
    dest = tmp_path_factory.mktemp("pre-m2a")
    archive = subprocess.run(["git", "-C", str(repo), "archive", OLD_REF, "src"], capture_output=True, check=True)
    subprocess.run(["tar", "-x", "-C", str(dest)], input=archive.stdout, check=True)
    src = dest / "src"
    assert not (src / "stoner" / "approval.py").exists()
    os.utime(src / "stoner" / "store.py", (0, 0))  # older than the code under test, like a pre-update process
    return src


def old_views(src: Path) -> list[str]:
    old_env = {**os.environ, "PYTHONPATH": str(src)}
    out = subprocess.run([sys.executable, "-c", _OLD_VIEWS.format(now=NOW)], env=old_env, capture_output=True, text=True,
                         check=True).stdout
    return json.loads(out)


def test_old_code_reads_upgraded_ledger_and_restored_backup_alike(ledger, old_src, tmp_path):
    from stoner import approval
    backup = tmp_path / "backup.sqlite"
    with closing(sqlite3.connect(backup)) as dst:
        ledger.backup(dst)
    before, shown = sources(ledger), list(views(ledger))
    conn = rerun_migration(ledger)
    with conn:
        approval.sync(conn, NOW)
    upgraded = approvals(conn)
    # The pre-M2a code reads the upgraded ledger as-is and shows exactly what it showed before.
    assert old_views(old_src) == shown
    assert sources(conn) == before and approvals(conn) == upgraded
    # Operator rollback: restore the backup, run the old code, then upgrade again.
    with closing(sqlite3.connect(backup)) as src:
        src.backup(conn)
    assert old_views(old_src) == shown
    again = rerun_migration(conn)
    assert set(approvals(again)) == set(upgraded) and sources(again) == before
