"""Compare the experimental Rust CLI with the Python CLI and inspect its DB changes."""
import os
import shlex
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import pytest

from stoner import store, tasks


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
                tasks.add(conn, "한글 작업 Ａ 🧪", time.time(), next_step="다음 단계 café")
                conn.execute(
                    "INSERT INTO memo (body, created_at) VALUES ('메모 첫 줄\n두 번째 줄', ?)",
                    (time.time(),),
                )
            conn.close()
        finally:
            os.environ["STONER_DB"] = old
        environments.append(env)

    projector = tmp_path / "only-project-frame"
    projector.write_text(
        '#!/bin/sh\n[ "$2" = -m ] && [ "$3" = stoner.top_snapshot ] || exit 93\n'
        f'exec {shlex.quote(sys.executable)} "$@"\n'
    )
    projector.chmod(0o700)

    def compare(args, *, native=True, language="", top_frame=False, reference=None):
        runs = []
        for command, env in zip((python, [str(binary)]), environments, strict=True):
            child_env = {**env, "STONER_LANG": language}
            if command[0] == str(binary):
                if top_frame:
                    child_env["STONER_PYTHON"] = str(projector)
                elif native:
                    child_env["STONER_PYTHON"] = "/no-python-for-this-test"
            argv = reference if reference is not None and command == python else [*command, *args]
            runs.append(subprocess.run(argv, env=child_env, cwd=env["HOME"], capture_output=True,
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

@pytest.mark.parametrize("language", ["en", "ko"])
@pytest.mark.parametrize("width", [48, 90, 160])
def test_top_once_matches_python_through_frame_provider(cli_pair, language, width):
    compare, _ = cli_pair
    output = compare(["top", "--once", "--cols", str(width)], language=language, top_frame=True)
    assert "한글 작업 Ａ 🧪" in output
    assert "다음 단계 café" in output


def test_top_once_preserves_cli_errors(cli_pair):
    compare, _ = cli_pair
    compare(["top", "--web", "--once"], native=False)
    compare(["top", "--once", "--cols", "wide"], native=False)

@pytest.mark.parametrize("language", ["en", "ko"])
@pytest.mark.parametrize("width", ["48", "90", "160"])
def test_native_top_core_matches_python_without_python_child(cli_pair, language, width):
    compare, databases = cli_pair
    for db in databases:
        with sqlite3.connect(db) as conn:
            conn.execute("INSERT INTO agent_session (session_id,agent,pid,started_at,last_seen_at,last_prompt_at)"
                         " VALUES ('gemini-fixture','gemini',?,10,1700000100,10)", (os.getpid(),))
            conn.execute("INSERT INTO work_unit (id,ticket_key,title,origin,created_at,updated_at)"
                         " VALUES ('DEMO-1','DEMO-1','일감 Ａ','ticket',10,10)")
            conn.execute("INSERT INTO worktree (path,repo,work_unit_id,tier,last_active_at,first_seen_at,last_seen_at)"
                         " VALUES ('/sample/worktree','demo','DEMO-1','진행중',?,10,10)", (time.time(),))
            conn.execute("INSERT INTO session_worktree (session_id,worktree_path,first_seen_at,last_seen_at,worked_at)"
                         " VALUES ('gemini-fixture','/sample/worktree',10,1700000100,10)")
            conn.execute("INSERT INTO event_log (ts,kind,summary,source)"
                         " VALUES (1700000000,'pr_opened','PR opened','sync')")
            tasks.add(conn, "유휴 세션", time.time(), owner="gemini-fixture")
            ack = time.time() - 335
            conn.execute(
                "INSERT INTO message (id,kind,sender,to_type,to_value,body,state,created_at,state_ack_at)"
                " VALUES ('abc00001','handoff','dispatcher','session','gemini-fixture','요청','completed',?,?)",
                (ack - 180, ack),
            )
            conn.execute(
                "INSERT INTO message (id,kind,sender,to_type,to_value,body,state,created_at,reply_to)"
                " VALUES ('abc00002','reply','gemini-fixture','session','dispatcher','완료 회신','open',?,'abc00001')",
                (ack,),
            )
            tasks.add(conn, "완료 인계", ack - 100, owner="gemini-fixture", handoff_id="abc00001")
    command = [sys.executable, "-I", "-m", "stoner.top_snapshot", "--core", width, "/sample"]
    output = compare(["top", "--once", "--native-core", "--cols", width, "--root", "/sample"],
                     reference=command, language=language)
    assert "gemini-f" in output
    assert "DEMO-1" in output
    assert "PR opened" in output
    assert "완료 회신" in output
    assert "✓ #" in output


def test_native_top_core_refuses_unported_live_identity_without_python_fallback(cli_pair, native_dir):
    _, databases = cli_pair
    db = databases[1]
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO agent_session (session_id,agent,started_at,last_seen_at)"
                     " VALUES ('live-codex','codex',10,20)")
    result = subprocess.run(
        [str(native_dir / "stoner-cli"), "top", "--once", "--native-core"],
        env={
            "HOME": str(db.parent),
            "STONER_DB": str(db),
            "STONER_PYTHON": "/no-python-for-this-test",
            "PATH": "/usr/bin:/bin",
        },
        capture_output=True,
        timeout=10,
        text=True,
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == "stoner-cli top: native core does not resolve live Claude/Codex session identities\n"
