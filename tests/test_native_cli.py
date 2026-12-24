"""Compare the experimental Rust CLI with the Python CLI and inspect its DB changes."""
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time

import pytest

from stoner import store


@pytest.fixture
def cli_pair(native_dir, tmp_path):
    binary = native_dir / "stoner-cli"
    if not binary.is_file() and not os.environ.get("STONER_NATIVE_DIR"):
        pytest.skip("experimental stoner-cli was not built")
    python = [sys.executable, "-I", "-m", "stoner.entry"]
    environments = []
    for label in ("python", "rust"):
        home = tmp_path / label
        home.mkdir()
        env = {
            "HOME": str(home),
            "STONER_HOME": str(home / "stoner"),
            "STONER_DB": str(home / "db.sqlite"),
            "STONER_PYTHON": sys.executable,
            "STONER_NO_UPDATE_CHECK": "1",
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "TZ": "UTC",
        }
        old = os.environ["STONER_DB"]
        os.environ["STONER_DB"] = env["STONER_DB"]
        try:
            with store.connect() as conn:
                for id_, kind, state, acked, sender, subject, body in (
                    ("a0000001", "event", "open", None, "sender-long", "same", "[header]\nbody\nextra"),
                    ("a0000002", "event", "open", None, "sender-long", "same", "folded"),
                    ("a0000003", "event", "open", 0.0, "external:slack", None, "channel"),
                    ("a0000004", "event", "open", 5.0, "한글 sender", None, ""),
                    ("a0000005", "handoff", "completed", 9.0, "sender", None, "done"),
                ):
                    conn.execute(
                        "INSERT INTO message (id,kind,sender,to_type,to_value,body,state,created_at,subject,ticket_key,tags)"
                        " VALUES (?,?,?,'session','test',?,?,1700000000,?,'T-42','[\"one\"]')",
                        (id_, kind, sender, body, state, subject),
                    )
                    conn.execute(
                        "INSERT INTO delivery (message_id,session_id,adapter,status,delivered_at,acked_at)"
                        " VALUES (?,'test','hook-inject','delivered',1,?)",
                        (id_, acked),
                    )
                store.set_setting(conn, "lang", "en")
            conn.close()
        finally:
            os.environ["STONER_DB"] = old
        environments.append(env)

    def compare(args, *, native=True, language="", normalize=lambda value: value, session=None):
        runs = []
        for command, env in zip((python, [str(binary)]), environments, strict=True):
            child_env = {**env, "STONER_LANG": language}
            if session:
                child_env["CLAUDE_CODE_SESSION_ID"] = session
            if native and command[0] == str(binary):
                child_env["STONER_PYTHON"] = "/no-python-for-this-test"
            runs.append(subprocess.run([*command, *args], env=child_env, cwd=env["HOME"], capture_output=True,
                                       timeout=10))
        expected, actual = runs
        assert (actual.returncode, normalize(actual.stdout), actual.stderr) == (
            expected.returncode, normalize(expected.stdout), expected.stderr,
        )
        return expected.stdout.decode()

    return compare, [Path(env["STONER_DB"]) for env in environments]


@pytest.mark.parametrize("language", ["", "ko"])
@pytest.mark.parametrize("scope", [["--session", "test"], ["--all"], ["--session", "absent"]])
def test_inbox_matches_python_without_fallback(cli_pair, scope, language):
    compare, _ = cli_pair
    compare(["inbox", *scope], language=language)


def test_ack_matches_python_and_preserves_completed_timestamp(cli_pair):
    compare, databases = cli_pair
    start = time.time()
    for mid in ("a0000001", "a0000005", "missing"):
        compare(["ack", mid, "--session", "test"])
    for db in databases:
        with sqlite3.connect(db) as conn:
            rows = dict(conn.execute("SELECT message_id, acked_at FROM delivery"))
            assert rows["a0000001"] >= start
            assert rows["a0000005"] == 9.0
            assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_cli_delegates_stateful_ack_and_unknown_flags(cli_pair):
    compare, _ = cli_pair
    compare(["ack", "a0000005", "--session", "test", "--state", "completed"], native=False)
    compare(["inbox", "--session", "test", "--bogus"], native=False)
    compare(["inbox", "--session", "test", "--since", "1h"], native=False)


def test_cli_delegates_send_bypass_to_python(cli_pair):
    """`send --bypass` (#301) is Python-only: the native parser must fall back rather than drop the flag."""
    compare, databases = cli_pair
    out = compare(["send", "body", "--to", "session:test", "--bypass"], native=False)
    assert out == ""
    compare(["send", "body", "--to", "new", "--bypass"], native=False)
    for db in databases:
        with sqlite3.connect(db) as conn:
            assert conn.execute("SELECT count(*) FROM message WHERE body = 'body'").fetchone() == (0,)


def test_cli_delegates_schema_migration(cli_pair):
    compare, databases = cli_pair
    for db in databases:
        with sqlite3.connect(db) as conn:
            conn.execute("PRAGMA user_version = 1")
    compare(["inbox", "--session", "test"], native=False)
    for db in databases:
        with sqlite3.connect(db) as conn:
            assert conn.execute("PRAGMA user_version").fetchone() == (store.SCHEMA_VERSION,)


def test_native_regular_memo_creation_and_listing(cli_pair):
    compare, databases = cli_pair
    written = compare(["memo", "--title", "새 메모", "fixture body"], language="en")
    assert "새 메모" in written
    listing = compare(["memo"], language="en")
    assert "새 메모" in listing
    for database in databases:
        with sqlite3.connect(database) as conn:
            assert conn.execute(
                "SELECT body, author, kind, origin, for_user FROM memo"
            ).fetchall() == [("새 메모\nfixture body", None, None, None, 0)]


def test_native_untracked_handoff_state_ack(cli_pair):
    compare, databases = cli_pair
    for database in databases:
        with sqlite3.connect(database) as conn:
            conn.execute("UPDATE message SET state='submitted' WHERE id='a0000005'")
    compare(["ack", "a0000005", "--session", "test", "--state", "accepted"])
    for database in databases:
        with sqlite3.connect(database) as conn:
            assert conn.execute("SELECT state,state_ack_at > 9 FROM message WHERE id='a0000005'").fetchone() == ("accepted", 1)
            assert conn.execute(
                "SELECT count(*) FROM event_log WHERE kind='health.v1.first_acceptance' "
                "AND json_extract(payload,'$.id')='a0000005'"
            ).fetchone() == (1,)
    compare(["ack", "a0000005", "--session", "test", "--state", "completed"])
    for database in databases:
        with sqlite3.connect(database) as conn:
            assert conn.execute("SELECT state FROM message WHERE id='a0000005'").fetchone() == ("completed",)


def test_native_state_ack_with_session_from_environment(cli_pair):
    """Workers run `stoner ack <id> --state …` without --session; both read CLAUDE_CODE_SESSION_ID."""
    compare, databases = cli_pair
    for database in databases:
        with sqlite3.connect(database) as conn:
            conn.execute("UPDATE message SET state='submitted' WHERE id='a0000005'")
    compare(["ack", "a0000005", "--state", "accepted"], session="test")
    compare(["ack", "a0000005", "--state", "completed"], session="test")
    compare(["ack", "a0000005", "--state", "completed"], native=False)  # no session: Python's error
    for database in databases:
        with sqlite3.connect(database) as conn:
            assert conn.execute("SELECT state FROM message WHERE id='a0000005'").fetchone() == ("completed",)


@pytest.mark.parametrize("language", ["en", "ko"])
def test_native_empty_status_board(cli_pair, language):
    compare, _ = cli_pair
    compare(["status", "--board"], language=language)


def test_native_direct_event_send(cli_pair):
    compare, databases = cli_pair
    for database in databases:
        with sqlite3.connect(database) as conn:
            conn.execute("INSERT INTO agent_session (session_id,agent,started_at,last_seen_at)"
                         " VALUES ('test','claude',10,10)")
    start = time.time()
    output = compare(["send", "fixture 새 글", "--to", "session:test"],
                     normalize=lambda value: re.sub(rb"^[0-9a-f]{8}\n$", b"ID\n", value))
    assert re.fullmatch(r"[0-9a-f]{8}\n", output)
    for database in databases:
        with sqlite3.connect(database) as conn:
            row = conn.execute("SELECT m.kind,m.sender,m.to_type,m.to_value,m.body,m.refs,m.priority,m.state,"
                               " m.expires_at-m.created_at,m.created_at FROM message m"
                               " JOIN message_unverified_sender u ON u.message_id=m.id"
                               " WHERE m.body='fixture 새 글'").fetchone()
            assert row[:9] == ("event", "user", "session", "test", "fixture 새 글", "[]", "normal", "open", 259200)
            assert row[9] >= start


def test_native_manual_status_board(cli_pair):
    compare, databases = cli_pair
    for database in databases:
        with sqlite3.connect(database) as conn:
            now = time.time()
            conn.execute("INSERT INTO task (title,state,created_at,updated_at,next_step)"
                         " VALUES ('수동 할 일','working',?,?,'다음')", (now, now))
            conn.execute("INSERT INTO task (title,state,created_at,updated_at,done_at)"
                         " VALUES ('끝난 할 일','done',?,?,?)", (now - 30, now, now))
            conn.execute("INSERT INTO assignment (task_id,epoch,session_id,assigned_at,ended_at)"
                         " VALUES (last_insert_rowid(),1,'previous-owner',?,?)", (now - 30, now))
    output = compare(["status", "--board"], language="ko")
    assert "수동 할 일" in output and "끝난 할 일" in output
    for database in databases:  # put in order on the web board: Python writes that line
        with sqlite3.connect(database) as conn:
            store.set_setting(conn, "board_backlog_order", '["task:1"]')
    assert "맡길 순서 (보드에서 정함): #1" in compare(["status", "--board"], language="ko", native=False)


@pytest.mark.parametrize("address", ["session:recipient", "channel:telegram", "channel:sender"])
def test_native_dispatcher_relay_event(cli_pair, address):
    compare, databases = cli_pair
    for database in databases:
        with sqlite3.connect(database) as conn:
            for sid in ("sender", "recipient", "dispatcher"):
                conn.execute(
                    "INSERT INTO agent_session (session_id,agent,started_at,last_seen_at)"
                    " VALUES (?,'claude',10,10)", (sid,),
                )
            conn.execute("INSERT INTO session_role (role,session_id,assigned_at) VALUES ('dispatcher','dispatcher',10)")
    compare(["send", "fixture relay", "--to", address, "--from", "sender"], language="en",
            normalize=lambda value: re.sub(rb"^[0-9a-f]{8}\n$", b"ID\n", value))
    for database in databases:
        with sqlite3.connect(database) as conn:
            assert conn.execute(
                "SELECT sender,to_type,to_value,body,priority FROM message WHERE body LIKE '%fixture relay'"
            ).fetchone() == ("sender", "session", "dispatcher", f"[relay request → {address}]\nfixture relay", "wake")


def test_native_current_assignment_renewal_and_completion(cli_pair):
    compare, databases = cli_pair
    for database in databases:
        with sqlite3.connect(database) as conn:
            conn.execute("UPDATE message SET state='submitted' WHERE id='a0000005'")
            conn.execute("INSERT INTO task (id,title,owner,state,handoff_id,created_at,updated_at)"
                         " VALUES (42,'fixture','test','working','a0000005',1,1)")
            conn.execute("INSERT INTO assignment (task_id,epoch,session_id,handoff_id,assigned_at,lease_until_active_tick)"
                         " VALUES (42,1,'test','a0000005',1,30)")
            conn.execute("INSERT INTO active_clock (id,active,sampled_at) VALUES (1,10,1)")
    compare(["ack", "a0000005", "--session", "test", "--state", "accepted"])
    for database in databases:
        with sqlite3.connect(database) as conn:
            assert conn.execute("SELECT lease_until_active_tick FROM assignment WHERE task_id=42").fetchone() == (7210.0,)
            conn.execute("UPDATE active_clock SET active=7300")
    compare(["ack", "a0000005", "--session", "test", "--state", "working"], native=False)
    compare(["ack", "a0000005", "--session", "test", "--state", "completed"])
    for database in databases:
        with sqlite3.connect(database) as conn:
            assert conn.execute("SELECT state,done_at=updated_at FROM task WHERE id=42").fetchone() == ("done", 1)
            assert conn.execute("SELECT reason, ended_at IS NOT NULL,lease_until_active_tick"
                                " FROM assignment WHERE task_id=42").fetchone() == ("done", 1, 7210.0)


def test_native_ordinary_memo_with_reminders_enabled(cli_pair):
    compare, databases = cli_pair
    for database in databases:
        with sqlite3.connect(database) as conn:
            store.set_setting(conn, "reminders_enabled", "1")
    compare(["memo", "--title", "ordinary", "not human-attested"])
    for database in databases:
        with sqlite3.connect(database) as conn:
            assert conn.execute("SELECT origin,origin_hash FROM memo").fetchall() == [(None, None)]
        assert not (database.parent / "stoner/data/reminders.dirty").exists()


@pytest.fixture
def installed_layout(native_dir, tmp_path):
    """The Homebrew layout: bin/stoner → libexec/bin/stoner-cli beside the venv python and pip's console script.
    The console script here only reports how it was started."""
    binary = native_dir / "stoner-cli"
    if not binary.is_file():
        pytest.skip("stoner-cli was not built")
    libexec = tmp_path / "libexec/bin"
    libexec.mkdir(parents=True)
    shutil.copy2(binary, libexec / "stoner-cli")
    (libexec / "python").symlink_to(sys.executable)
    (libexec / "stoner").write_text("#!/usr/bin/false\nimport json, sys\nprint(json.dumps(sys.argv))\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "stoner").symlink_to(libexec / "stoner-cli")
    # A python beside the link belongs to another environment and must not be used.
    (bindir / "python").symlink_to("/usr/bin/false")
    database = tmp_path / "db.sqlite"
    old = os.environ["STONER_DB"]
    os.environ["STONER_DB"] = str(database)
    try:
        with store.connect() as conn:
            conn.execute("INSERT INTO message (id,kind,sender,to_type,to_value,body,state,created_at)"
                         " VALUES ('b0000001','event','sender','session','test','hi','open',1700000000)")
            conn.execute("INSERT INTO delivery (message_id,session_id,adapter,status,delivered_at)"
                         " VALUES ('b0000001','test','hook-inject','delivered',1)")
            store.set_setting(conn, "lang", "en")
        conn.close()
    finally:
        os.environ["STONER_DB"] = old
    env = {"HOME": str(tmp_path), "STONER_HOME": str(tmp_path / "stoner"), "STONER_DB": str(database),
           "STONER_NO_UPDATE_CHECK": "1", "PATH": "/usr/bin:/bin", "TZ": "UTC"}

    def run(*args):
        return subprocess.run([str(bindir / "stoner"), *args], env=env, cwd=tmp_path, capture_output=True,
                              text=True, timeout=10)

    return run, Path(os.path.realpath(libexec)), database


def test_installed_link_runs_console_script_for_unported_commands(installed_layout):
    run, libexec, _ = installed_layout
    result = run("listen", "--restart")
    assert result.returncode == 0, result.stderr
    # sys.argv[0] stays the executable console script (listener upgrade check, periodic check).
    assert json.loads(result.stdout) == [str(libexec / "stoner"), "listen", "--restart"]
    assert json.loads(run("ack", "b0000001", "--bogus").stdout)[1:] == ["ack", "b0000001", "--bogus"]


def test_installed_link_answers_ported_commands_natively(installed_layout):
    run, _, database = installed_layout
    result = run("ack", "b0000001", "--session", "test")
    assert (result.returncode, result.stderr) == (0, "")
    assert "b0000001" in result.stdout and not result.stdout.startswith("[")
    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT acked_at IS NOT NULL FROM delivery").fetchone() == (1,)
    assert "b0000001" in run("inbox", "--session", "test").stdout
