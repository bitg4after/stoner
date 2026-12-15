"""Compare the experimental Rust CLI with the Python CLI and inspect its DB changes."""
import os
from pathlib import Path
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

    def compare(args, *, native=True, language=""):
        runs = []
        for command, env in zip((python, [str(binary)]), environments, strict=True):
            child_env = {**env, "STONER_LANG": language}
            if native and command[0] == str(binary):
                child_env["STONER_PYTHON"] = "/no-python-for-this-test"
            runs.append(subprocess.run([*command, *args], env=child_env, cwd=env["HOME"], capture_output=True,
                                       timeout=10))
        expected, actual = runs
        assert (actual.returncode, actual.stdout, actual.stderr) == (
            expected.returncode, expected.stdout, expected.stderr,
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


def test_cli_delegates_schema_migration(cli_pair):
    compare, databases = cli_pair
    for db in databases:
        with sqlite3.connect(db) as conn:
            conn.execute("PRAGMA user_version = 1")
    compare(["inbox", "--session", "test"], native=False)
    for db in databases:
        with sqlite3.connect(db) as conn:
            assert conn.execute("PRAGMA user_version").fetchone() == (store.SCHEMA_VERSION,)
