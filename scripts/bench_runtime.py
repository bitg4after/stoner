#!/usr/bin/env python3
"""Measure Stoner subprocesses against disposable SQLite fixtures (macOS/Linux)."""

import argparse
import json
import math
import os
from contextlib import closing
from pathlib import Path
import platform
import shlex
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
PYTHON = [sys.executable, "-m", "stoner.entry"]
SESSION = "bench-session"
MESSAGE = "feed0123"
SEED = """
import os
import time
from stoner import store
with store.connect() as db:
    now = time.time()
    for sid in ('bench-session', 'bench-send', 'bench-hook'):
        db.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at) "
                   "VALUES (?, 'codex', ?, ?)", (sid, now, now))
    db.execute("UPDATE agent_session SET pid=? WHERE session_id='bench-hook'", (os.getppid(),))
    for index in range(50):
        mid = 'feed0123' if index == 0 else f'{index:08x}'
        db.execute("INSERT INTO message (id, kind, sender, to_type, to_value, body, state, created_at) "
                   "VALUES (?, 'event', 'bench-author', 'session', 'bench-session', 'fixture', 'open', ?)",
                   (mid, now - index))
        db.execute("INSERT INTO delivery (message_id, session_id, adapter, status, delivered_at) "
                   "VALUES (?, 'bench-session', 'hook-inject', 'delivered', ?)", (mid, now))
"""
TOP_SEED = """
import time
from stoner import store, tasks
with store.connect() as db:
    now = time.time()
    for index in range(12):
        tasks.add(db, f'검토 요청 {index} Wide Ａ 🧪', now - index, next_step='다음 단계 café')
    db.executemany("INSERT INTO memo (body, created_at) VALUES (?,?)",
                   [(f'메모 {index}', now - index) for index in range(10)])
    db.executemany("INSERT INTO event_log (ts, kind, summary, source) VALUES (?, 'note', ?, 'bench')",
                   [(now - index, f'이벤트 {index}') for index in range(15)])
"""
TOP_CORE_SEED = """
import os
import time
from stoner import store, tasks

with store.connect() as db:
    now = time.time()
    db.execute("DELETE FROM agent_session")
    for index in range(8):
        sid = f'gemini-fixture-{index}'
        path = f'/fixture/worktree-{index}'
        unit = f'DEMO-{index}'
        db.execute(
            "INSERT INTO agent_session (session_id,agent,pid,started_at,last_seen_at,last_prompt_at,turn_ended_at,ended_at)"
            " VALUES (?,'gemini',?,?,?,?,?,?)",
            (sid, os.getppid(), now-1000, now-index, now-45, now-42 if index % 2 else None,
             now-350 if index == 7 else None),
        )
        db.execute("INSERT INTO work_unit (id,ticket_key,title,origin,created_at,updated_at,jira_category)"
                   " VALUES (?,?,?,'ticket',?,?,?)",
                   (unit, unit, f'작업 Ａ {index}', now-1000, now-index, "done" if index == 6 else "progress"))
        db.execute("INSERT INTO worktree (path,repo,work_unit_id,tier,last_active_at,first_seen_at,last_seen_at)"
                   " VALUES (?,'bench',?,'진행중',?,?,?)", (path, unit, now-index, now-1000, now-index))
        db.execute("INSERT INTO session_worktree (session_id,worktree_path,first_seen_at,last_seen_at,worked_at)"
                   " VALUES (?,?,?,?,?)", (sid, path, now-1000, now-index, now-45 if index % 2 else None))
        db.execute("INSERT INTO pull_request (url,repo,number,head,base,state,work_unit_id,first_seen_at,updated_at)"
                   " VALUES (?,'bench',?,'fixture','main','OPEN',?,?,?)",
                   (f'https://example.invalid/pull/{index}', index, unit, now-900, now-index))
        if index == 2:
            db.execute("INSERT INTO session_wait (session_id,since,reason) VALUES (?,?,'question')",
                       (sid, now-35))
        tasks.add(db, f'할 일 {index}', now-index, owner=sid, next_step='다음 단계 café')
    db.execute("INSERT INTO message (id,kind,sender,to_type,to_value,body,state,created_at,state_ack_at)"
               " VALUES ('bc000003','handoff','dispatcher','session','gemini-fixture-0','fixture','completed',?,?)",
               (now-700, now-395))
    db.execute("INSERT INTO message (id,kind,sender,to_type,to_value,body,state,created_at,reply_to)"
               " VALUES ('bc000004','reply','gemini-fixture-0','session','dispatcher','완료 회신','open',?,'bc000003')",
               (now-395,))
    tasks.add(db, '완료 인계', now-700, owner='gemini-fixture-0', handoff_id='bc000003')
    for index in range(18):
        tasks.add(db, f'검토 {index}', now-345-index, state=("done" if index % 3 == 0 else "review"))
    db.executemany("INSERT INTO event_log (ts,kind,summary,source) VALUES (?,?,?,?)",
                   [(now-index, 'pr_opened' if index % 2 else 'note', f'이벤트 {index}',
                     'listen' if index % 4 == 0 else 'sync') for index in range(15)])
"""
LISTENER = """
import time
from stoner import channels, ingress
from stoner.channels import keychain
class OfflineChannel:
    name = 'telegram'
    ready = False
    def receive(self, cursor, timeout):
        if not self.ready:
            print('bench-listener-ready', flush=True)
            self.ready = True
        time.sleep(timeout)
        return [], cursor
channels.get = lambda *_: OfflineChannel()
keychain.get = lambda *_: None
keychain.exists = lambda *_: False
ingress.keep_awake = lambda: None
ingress.run('telegram')
"""


def fixture(root):
    root.mkdir()
    env = {
        "HOME": str(root),
        "STONER_HOME": str(root / "stoner"),
        "STONER_DB": str(root / "db.sqlite"),
        "STONER_ROOT": str(root),
        "STONER_LANG": "en",
        "STONER_NO_UPDATE_CHECK": "1",
        "STONER_NO_REPORT_NUDGE": "1",
        "STONER_PYTHON": sys.executable,
        "PYTHONPATH": str(ROOT / "src"),
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "TZ": "UTC",
    }
    subprocess.run([sys.executable, "-c", SEED], env=env, cwd=root, check=True)
    return env


def measure(command, env, rounds, payload=None):
    times, cpu, rss = [], [], []
    with tempfile.TemporaryFile() as stdin:
        if payload is not None:
            stdin.write(json.dumps(payload).encode())
        for index in range(rounds + 3):
            stdin.seek(0)
            with tempfile.TemporaryFile() as errors:
                started = time.perf_counter()
                with subprocess.Popen(
                    command, env=env, cwd=env["HOME"], stdin=stdin,
                    stdout=subprocess.DEVNULL, stderr=errors,
                ) as process:
                    _, status, usage = os.wait4(process.pid, 0)
                    process.returncode = os.waitstatus_to_exitcode(status)
                    elapsed = time.perf_counter() - started
                    errors.seek(0)
                    stderr = errors.read().decode(errors="replace")
                    if process.returncode:
                        raise RuntimeError(f"{command}: exit {process.returncode}: {stderr}")
            if index >= 3:
                times.append(elapsed * 1000)
                cpu.append((usage.ru_utime + usage.ru_stime) * 1000)
                rss.append(usage.ru_maxrss / (1048576 if sys.platform == "darwin" else 1024))
    return {
        "p50_ms": round(statistics.median(times), 3),
        "p95_ms": round(sorted(times)[math.ceil(.95 * len(times)) - 1], 3),
        "cpu_p50_ms": round(statistics.median(cpu), 3),
        "peak_rss_p50_mib": round(statistics.median(rss), 3),
    }


def execution_path(command, env, payload=None):
    """Probe dispatch separately so tracing adds no overhead to the timed samples."""
    marker = Path(env["HOME"]) / "fallback-called"
    shim = marker.with_name("python-probe")
    marker.unlink(missing_ok=True)
    shim.write_text(f"#!/bin/sh\n: > {shlex.quote(str(marker))}\n"
                    f"exec {shlex.quote(sys.executable)} \"$@\"\n")
    shim.chmod(0o700)
    child_env = {**env, "STONER_PYTHON": str(shim)}
    subprocess.run(command, env=child_env, cwd=env["HOME"], check=True, stdout=subprocess.DEVNULL,
                   input=json.dumps(payload).encode() if payload is not None else b"")
    return "python fallback" if marker.exists() else "native"


def profile(command, env, destination):
    with destination.with_suffix(".imports").open("w") as imports:
        subprocess.run([sys.executable, "-X", "importtime", "-m", "stoner.entry", *command],
                       env=env, cwd=env["HOME"], stdout=subprocess.DEVNULL, stderr=imports, check=True)
    code = ("import cProfile, sys; from stoner import entry; "
            "destination = sys.argv.pop(1); cProfile.run('entry.main()', destination)")
    subprocess.run([sys.executable, "-c", code, str(destination), *command],
                   env=env, cwd=env["HOME"], stdout=subprocess.DEVNULL, check=True)


def listener(env, seconds):
    import signal

    with tempfile.TemporaryFile() as output:
        started = time.monotonic()
        with subprocess.Popen(
            [sys.executable, "-c", LISTENER], env=env, cwd=env["HOME"],
            stdout=output, stderr=output,
        ) as process:
            deadline = started + 5
            while b"bench-listener-ready" not in os.pread(output.fileno(), 65536, 0):
                if process.poll() is not None or time.monotonic() >= deadline:
                    process.kill()
                    raise RuntimeError(os.pread(output.fileno(), 65536, 0).decode(errors="replace"))
                time.sleep(.025)
            time.sleep(seconds)
            process.send_signal(signal.SIGTERM)
            _, status, usage = os.wait4(process.pid, 0)
            process.returncode = os.waitstatus_to_exitcode(status)
            if process.returncode:
                raise RuntimeError("offline listen failed to shut down")
        return {
            "duration_s": round(time.monotonic() - started, 3),
            "cpu_ms": round((usage.ru_utime + usage.ru_stime) * 1000, 3),
            "peak_rss_mib": round(usage.ru_maxrss / (1048576 if sys.platform == "darwin" else 1024), 3),
        }


def db_probe(env, rounds):
    import sqlite3

    sql = ("SELECT m.id, m.body, d.acked_at FROM delivery d JOIN message m ON m.id=d.message_id "
           "WHERE d.session_id=? AND m.created_at>0 ORDER BY m.created_at DESC, m.rowid LIMIT 50")
    with closing(sqlite3.connect(env["STONER_DB"])) as db:
        plan = [row[-1] for row in db.execute("EXPLAIN QUERY PLAN " + sql, (SESSION,))]
        samples = []
        for index in range(rounds + 3):
            started = time.perf_counter()
            rows = db.execute(sql, (SESSION,)).fetchall()
            elapsed = time.perf_counter() - started
            if len(rows) != 50:
                raise RuntimeError("unexpected inbox fixture result")
            if index >= 3:
                samples.append(elapsed * 1000)
    return {
        "sqlite": sqlite3.sqlite_version,
        "p50_ms": round(statistics.median(samples), 3),
        "p95_ms": round(sorted(samples)[math.ceil(.95 * len(samples)) - 1], 3),
        "plan": plan,
    }


def top_comparison(args, env):
    subprocess.run([sys.executable, "-c", TOP_SEED], env=env, cwd=env["HOME"], check=True)
    command = ["top", "--once", "--cols", "90"]
    direct = ("from stoner.top import render_text; from stoner.top_snapshot import collect; "
              "print(render_text(collect(''), 90))")
    results = {
        "python": measure([sys.executable, "-I", "-m", "stoner.entry", *command], env, args.rounds),
        "python_direct": measure([sys.executable, "-I", "-c", direct], env, args.rounds),
    }
    if args.native_dir:
        results["python_frame_only"] = measure(
            [sys.executable, "-I", "-m", "stoner.top_snapshot", ""], env, args.rounds)
        results["rust_renderer_python_frame"] = measure(
            [str(args.native_dir.resolve() / "stoner-cli"), *command], env, args.rounds)
    if args.profile_dir:
        directory = args.profile_dir.resolve()
        directory.mkdir(parents=True, exist_ok=True)
        profile(command, env, directory / "top-once.prof")
    return results


def top_core_comparison(args, env):
    subprocess.run([sys.executable, "-c", TOP_CORE_SEED], env=env, cwd=env["HOME"], check=True)
    baseline = [sys.executable, "-I", "-m", "stoner.top_snapshot", "--core", "90", "/fixture"]
    native = [str(args.native_dir.resolve() / "stoner-cli"),
              "top", "--once", "--native-core", "--cols", "90", "--root", "/fixture"]
    rust_env = {**env, "STONER_PYTHON": "/no-python-for-native-top"}
    expected = subprocess.check_output(baseline, env=env, cwd=env["HOME"])
    actual = subprocess.check_output(native, env=rust_env, cwd=env["HOME"])
    if expected != actual:
        import difflib
        difference = difflib.unified_diff(expected.decode().splitlines(), actual.decode().splitlines(),
                                          fromfile="python", tofile="rust", lineterm="")
        raise RuntimeError("native core output differs from Python:\n" + "\n".join(difference))
    return {
        "python_core": measure(baseline, env, args.rounds),
        "rust_native_core": measure(native, rust_env, args.rounds),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=50)
    parser.add_argument("--listen-seconds", type=int, default=12)
    parser.add_argument("--native-dir", type=Path)
    parser.add_argument("--profile-dir", type=Path)
    top_mode = parser.add_mutually_exclusive_group()
    top_mode.add_argument("--top-only", action="store_true", help="compare one-shot dashboard output")
    top_mode.add_argument("--top-core", action="store_true", help="compare the same four core panels end to end")
    args = parser.parse_args()
    if args.top_core and not args.native_dir:
        parser.error("--top-core requires --native-dir")
    if args.rounds < 1 or args.listen_seconds < 1:
        parser.error("rounds and listen-seconds must be positive")
    results = {
        "python_version": platform.python_version(),
        "system": platform.platform(),
        "rounds": args.rounds,
    }
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="stoner-bench-") as temp:
        root = Path(temp)
        if args.top_core:
            results["top_core"] = top_core_comparison(args, fixture(root / "top"))
            print(json.dumps(results, indent=2))
            return
        if args.top_only:
            results["top_once"] = top_comparison(args, fixture(root / "top"))
            print(json.dumps(results, indent=2))
            return
        bin_dir = args.native_dir.resolve() if args.native_dir else None
        results.update(python={}, rust={})
        for implementation in ("python", "rust") if bin_dir else ("python",):
            env = fixture(root / implementation)
            if implementation == "python":
                results[implementation]["launch_floor"] = measure([sys.executable, "-c", "pass"], env, args.rounds)
            for name in ("PreToolUse", "PostToolUse", "Stop", "UserPromptSubmit", "UserPromptSubmit (PID unknown)"):
                command = (PYTHON + ["hook", "codex"] if implementation == "python"
                           else [str(bin_dir / "stoner-hook"), "codex"])
                session = "bench-prompt-unregistered" if name.endswith("(PID unknown)") else "bench-hook"
                payload = {"session_id": session, "hook_event_name": name.split()[0], "cwd": env["HOME"],
                           "tool_name": "Bash", "tool_input": {"command": "pwd"}, "prompt": "fixture"}
                result = measure(command, env, args.rounds, payload)
                if implementation == "rust":
                    result["dispatch_probe"] = execution_path(command, env, payload)
                results[implementation][name] = result
            commands = {
                "send": ["send", "fixture", "--to", "session:bench-send"],
                "ack": ["ack", MESSAGE, "--session", SESSION],
                "status": ["status"],
                "inbox": ["inbox", "--session", SESSION],
                "memo": ["memo", "--title", "fixture", "benchmark"],
            }
            if implementation == "python":
                for name, command in commands.items():
                    results[implementation][name] = measure(PYTHON + command, env, args.rounds)
                results["offline_listen"] = listener(env, args.listen_seconds)
                results["inbox_sql"] = db_probe(env, args.rounds)
                if args.profile_dir:
                    directory = args.profile_dir.resolve()
                    directory.mkdir(parents=True, exist_ok=True)
                    for name in ("ack", "send", "status"):
                        profile(commands[name], env, directory / f"{name}.prof")
            elif (native_cli := bin_dir / "stoner-cli").is_file():
                for name, arguments in commands.items():
                    command = [str(native_cli), *arguments]
                    result = measure(command, env, args.rounds)
                    result["dispatch_probe"] = execution_path(command, env)
                    results[implementation][name] = result
        if bin_dir:
            results["native_binary_bytes"] = {
                path.name: path.stat().st_size for path in sorted(bin_dir.glob("stoner-*")) if path.is_file()
                and path.suffix != ".d"
            }
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
