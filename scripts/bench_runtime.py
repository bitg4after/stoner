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


def cli_comparison(args, root):
    seed = """
from stoner import store
import time
with store.connect() as db:
    now = time.time()
    db.execute("UPDATE agent_session SET pid=NULL")
    db.execute("INSERT INTO task (title,state,created_at,updated_at,next_step) "
               "VALUES ('benchmark board','working',?,?,'check fixture')", (now, now))
    db.execute("INSERT INTO message (id,kind,sender,to_type,to_value,body,state,created_at) "
               "VALUES ('feed0124','handoff','fixture','session','bench-session','fixture','submitted',?)", (now,))
    db.execute("INSERT INTO delivery (message_id,session_id,adapter,status,delivered_at) "
               "VALUES ('feed0124','bench-session','hook-inject','delivered',?)", (now,))
"""
    commands = {
        "send": ["send", "fixture", "--to", "session:bench-send"],
        "status_board": ["status", "--board"],
        "memo": ["memo", "--title", "fixture", "benchmark"],
        "stateful_ack": ["ack", "feed0124", "--session", SESSION, "--state", "completed"],
    }
    follow_up = """
from stoner import store
import time
with store.connect() as db:
    now = time.time()
    db.execute("INSERT INTO task (id,title,state,owner,handoff_id,created_at,updated_at) "
               "VALUES (42,'assigned benchmark','working','bench-session','feed0125',?,?)", (now, now))
    db.execute("INSERT INTO message (id,kind,sender,to_type,to_value,body,state,created_at) "
               "VALUES ('feed0125','handoff','fixture','session','bench-session','fixture','submitted',?)", (now,))
    db.execute("INSERT INTO assignment (task_id,epoch,session_id,handoff_id,assigned_at,lease_until_active_tick) "
               "VALUES (42,1,'bench-session','feed0125',?,300)", (now,))
    db.execute("INSERT INTO agent_session (session_id,agent,started_at,last_seen_at) "
               "VALUES ('bench-dispatcher','claude',?,?)", (now, now))
    db.execute("INSERT INTO session_role (role,session_id,assigned_at) VALUES ('dispatcher','bench-dispatcher',?)", (now,))
"""
    follow_up_commands = {
        "dispatcher_relay": ["send", "fixture", "--to", "session:bench-send", "--from", SESSION],
        "tracked_ack": ["ack", "feed0125", "--session", SESSION, "--state", "working"],
    }
    results = {"python": {}, "rust": {}}
    for implementation in ("python", "rust") if args.native_dir else ("python",):
        env = fixture(root / implementation)
        prefix = PYTHON if implementation == "python" else [str(args.native_dir.resolve() / "stoner-cli")]
        for sql_fixture, cases in ((seed, commands), (follow_up, follow_up_commands)):
            subprocess.run([sys.executable, "-c", sql_fixture], env=env, cwd=env["HOME"], check=True)
            for name, argv in cases.items():
                command = prefix + argv
                result = measure(command, env, args.rounds)
                if implementation == "rust":
                    result["dispatch_probe"] = execution_path(command, env)
                results[implementation][name] = result
    return results


def stop_comparison(args, root):
    # Repeat on a delivered handoff, with and without a terminal question.
    seed = """
from stoner import store
import time
with store.connect() as db:
    t=time.time()
    db.execute("INSERT INTO message (id,kind,sender,to_type,to_value,body,state,created_at) "
               "VALUES ('feed0900','handoff','bench-sender','session','bench-hook','fixture','working',?)", (t,))
    db.execute("INSERT INTO delivery (message_id,session_id,adapter,status,delivered_at) "
               "VALUES ('feed0900','bench-hook','hook-inject','delivered',?)", (t,))
"""
    results = {"python": {}, "rust": {}}
    cases = {"quiet": "Finished", "active_handoff": "Finished", "terminal_question": "Should I continue?"}
    for implementation in ("python", "rust") if args.native_dir else ("python",):
        env = fixture(root / implementation)
        command = (PYTHON + ["hook", "codex"] if implementation == "python"
                   else [str(args.native_dir.resolve() / "stoner-hook"), "codex"])
        for name, message in cases.items():
            if name == "active_handoff":
                subprocess.run([sys.executable, "-c", seed], env=env, cwd=env["HOME"], check=True)
            payload = {"session_id": "bench-hook", "hook_event_name": "Stop", "cwd": env["HOME"],
                       "last_assistant_message": message}
            result = measure(command, env, args.rounds, payload)
            if implementation == "rust":
                result["dispatch_probe"] = execution_path(command, env, payload)
            results[implementation][name] = result
    return results


def listener_replay(env):
    # Exercise the real listener receive/commit/reply path through an entirely fake transport.
    code = r"""
import cProfile
import json
import pstats
import time
from stoner import ingress, store
from stoner.channels import Inbound

class Replay:
    name = 'telegram'

    def __init__(self):
        self.received = self.replied = 0

    def receive(self, cursor, timeout):
        start = self.received
        self.received += 20
        return [Inbound('telegram', str(i), 'fixture-chat', '42', 'Fixture',
                        f'/memo fixture {i}', None, False, True)
                for i in range(start, self.received)], str(self.received)

    def reply(self, thread, body, reply_to, *args, **kwargs):
        self.replied += 1
        return str(1000 + self.replied)

channel = Replay()
with store.connect() as db:
    store.set_setting(db, 'telegram_allowed_users', '42')
    def replay():
        for _ in range(15):
            ingress.step(db, channel, 0)
    started = time.perf_counter()
    replay()
    elapsed = time.perf_counter() - started
    count = db.execute('SELECT count(*) FROM memo').fetchone()[0]
    if count != 300 or channel.replied < 300:
        raise RuntimeError(f'unexpected replay totals: {count} memos, {channel.replied} replies')
    profile = cProfile.Profile()
    profile.runcall(replay)
stats = pstats.Stats(profile)
print(json.dumps({
    'events': count, 'seconds': round(elapsed, 4),
    'profile_s': round(stats.total_tt, 4),
    'sqlite_execute_s': round(sum(v[2] for k,v in stats.stats.items()
                                  if k[2] in ("<method 'execute' of 'sqlite3.Connection' objects>",
                                              "<method 'executemany' of 'sqlite3.Connection' objects>")), 4),
}))
"""
    out = subprocess.check_output([sys.executable, "-c", code], env=env, cwd=env["HOME"], text=True)
    return json.loads(out.strip().splitlines()[-1])


def mcp_comparison(args, root):
    import select

    seed = """
from stoner import store
import time
with store.connect() as db:
    now = time.time()
    db.execute("INSERT INTO message (id,kind,sender,to_type,to_value,body,state,created_at) "
               "VALUES ('feed0321','handoff','fixture','session','bench-session','fixture','submitted',?)", (now,))
"""
    cases = {
        "mcp_board": ("status", {"board": True}),
        "mcp_routine_memo": ("routine", {"operation": "memo", "session": SESSION,
                                       "arguments": {"title": "fixture", "body": "benchmark"}}),
        "mcp_state_ack": ("ack", {"id": "feed0321", "session": SESSION, "state": "working"}),
    }
    output = {}
    for label, directory in (("prior_mcp", args.mcp_against), ("rust_mcp", args.native_dir)):
        env = fixture(root / label)
        subprocess.run([sys.executable, "-c", seed], env=env, cwd=env["HOME"], check=True)
        if label == "rust_mcp":
            env["STONER_PYTHON"] = "/no-python-for-native-mcp-benchmark"
        binary = directory.resolve() / "stoner-mcp"
        with subprocess.Popen([binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              env=env, cwd=env["HOME"], text=True) as process:
            try:
                results = {}
                for name, (tool, arguments) in cases.items():
                    samples = []
                    for index in range(args.rounds + 3):
                        request = {"jsonrpc": "2.0", "id": index + 1, "method": "tools/call",
                                   "params": {"name": tool, "arguments": arguments}}
                        started = time.perf_counter()
                        process.stdin.write(json.dumps(request) + "\n")
                        process.stdin.flush()
                        if not select.select([process.stdout], [], [], 8)[0]:
                            raise RuntimeError(f"{label} {tool}: timed out")
                        reply = json.loads(process.stdout.readline())
                        elapsed = (time.perf_counter() - started) * 1000
                        if reply.get("id") != request["id"] or reply.get("result", {}).get("isError", True):
                            raise RuntimeError(f"{label} {tool}: {reply}")
                        if index >= 3:
                            samples.append(elapsed)
                    results[name] = {
                        "p50_ms": round(statistics.median(samples), 3),
                        "p95_ms": round(sorted(samples)[math.ceil(.95 * len(samples)) - 1], 3),
                    }
                output[label] = results
            finally:
                process.stdin.close()
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=8)
    return output


def remaining_survey(args, root):
    """Time the hook, CLI and periodic entry points that still start Python, in one seeded fixture."""
    seed = """
from stoner import store
import time
with store.connect() as db:
    now = time.time()
    db.execute("INSERT INTO agent_session (session_id,agent,started_at,last_seen_at) "
               "VALUES ('bench-claude','claude',?,?), ('bench-dispatcher','claude',?,?)", (now, now, now, now))
    db.execute("INSERT INTO session_role (role,session_id,assigned_at) VALUES ('dispatcher','bench-dispatcher',?)", (now,))
    db.execute("INSERT INTO spawned_work (session_id,spawned_at,title) VALUES ('bench-claude',?,'fixture')", (now,))
    db.execute("INSERT INTO task (title,state,created_at,updated_at,next_step) "
               "VALUES ('benchmark board','working',?,?,'check fixture')", (now, now))
"""
    env = fixture(root / "remaining")
    subprocess.run([sys.executable, "-c", seed], env=env, cwd=env["HOME"], check=True)
    decide_env = {**env, "STONER_HOOK_DECIDE": "1"}
    home = env["HOME"]

    def hook(event, session="bench-claude", **extra):
        return {"session_id": session, "hook_event_name": event, "cwd": home, **extra}

    bash = {"tool_name": "Bash", "tool_input": {"command": "git push origin HEAD"}}
    hooks = {
        "hook-decide, bypass mode": ("hook-decide", decide_env,
                                     hook("PreToolUse", permission_mode="bypassPermissions", **bash)),
        "hook-decide, auto mode": ("hook-decide", decide_env, hook("PreToolUse", permission_mode="auto", **bash)),
        "hook-decide, default mode, no listener": ("hook-decide", decide_env,
                                                   hook("PreToolUse", permission_mode="default", **bash)),
        "hook-decide, read-only Bash": ("hook-decide", decide_env,
                                        hook("PreToolUse", permission_mode="default",
                                             tool_name="Bash", tool_input={"command": "git status"})),
        "hook-notify Notification": ("hook-notify", env, hook("Notification", notification_type="idle_prompt",
                                                              message="Claude is waiting for your input")),
        "hook-notify PermissionRequest": ("hook-notify", env, hook("PermissionRequest", **bash)),
        "hook-notify StopFailure": ("hook-notify", env, hook("StopFailure", error="rate_limit")),
        "hook SessionStart (Claude, delegated)": ("hook", env, hook("SessionStart", source="startup")),
        "hook UserPromptSubmit (dispatcher, delegated)": ("hook", env,
                                                         hook("UserPromptSubmit", session="bench-dispatcher",
                                                              prompt="status")),
    }
    results = {}
    for name, (sub, case_env, payload) in hooks.items():
        command = PYTHON + [sub, "claude"]
        native = args.native_dir.resolve() / "stoner-hook" if args.native_dir else None
        if sub == "hook-decide" and args.native_dir and (args.native_dir.resolve() / "stoner-decide").is_file():
            rust = [str(args.native_dir.resolve() / "stoner-decide"), "claude"]
            results[name] = {"python": measure(command, case_env, args.rounds, payload),
                             "rust": measure(rust, case_env, args.rounds, payload)}
            results[name]["rust"]["dispatch_probe"] = execution_path(rust, case_env, payload)
            continue
        if sub == "hook" and native:
            command = [str(native), "claude"]
        results[name] = {"python": measure(command, case_env, args.rounds, payload)}
    commands = {
        "status (full)": ["status"],
        "who": ["who"],
        "task": ["task"],
        "lanes": ["lanes"],
        "log": ["log", "-n", "20"],
        "query": ["query", "SELECT count(*) FROM message"],
    }
    for name, argv in commands.items():
        results[name] = {"python": measure(PYTHON + argv, env, args.rounds)}
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=50)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--cli-only", action="store_true", help="measure the second-stage CLI paths")
    mode.add_argument("--stop-only", action="store_true", help="measure recorded-session Codex Stop paths")
    mode.add_argument("--listener-replay", action="store_true", help="profile Python receive/commit/reply with a fake channel")
    mode.add_argument("--remaining", action="store_true", help="time the entry points that still start Python")
    mode.add_argument("--mcp-against", type=Path, help="compare persistent MCP against an older native binary directory")
    parser.add_argument("--listen-seconds", type=int, default=12)
    parser.add_argument("--native-dir", type=Path)
    parser.add_argument("--profile-dir", type=Path)
    args = parser.parse_args()
    if args.mcp_against and not args.native_dir:
        parser.error("--mcp-against requires --native-dir")
    if args.rounds < 1 or args.listen_seconds < 1:
        parser.error("rounds and listen-seconds must be positive")
    results = {
        "python_version": platform.python_version(),
        "system": platform.platform(),
        "rounds": args.rounds,
        "python": {},
        "rust": {},
    }
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="stoner-bench-") as temp:
        root = Path(temp)
        if args.mcp_against:
            results.update(mcp_comparison(args, root))
            print(json.dumps(results, indent=2))
            return
        if args.remaining:
            results["remaining"] = remaining_survey(args, root)
            print(json.dumps(results, indent=2))
            return
        if args.listener_replay:
            results["listener_replay"] = listener_replay(fixture(root / "replay"))
            print(json.dumps(results, indent=2))
            return
        if args.cli_only or args.stop_only:
            compare = cli_comparison if args.cli_only else stop_comparison
            results.update(compare(args, root))
            print(json.dumps(results, indent=2))
            return
        bin_dir = args.native_dir.resolve() if args.native_dir else None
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
