#!/usr/bin/env python3
"""Time the process checks the listener's management loop runs every round, on this machine's real agent processes.

It reads ~/.claude/sessions and running processes only. It never opens a Stoner database: STONER_DB points at a
missing path. Compare the ps/lsof fallback with sysctl and the Rust stoner-procs binary:

    python scripts/bench_live_sessions.py --rounds 15 --native-dir native/target/release
"""

import argparse
import json
import os
import resource
import statistics
import subprocess
import sys
import time
from pathlib import Path

os.environ["STONER_DB"] = "/nonexistent/bench-live-sessions.sqlite"

from stoner import agents, scanner, store  # noqa: E402


def children_cpu_ms() -> float:
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return (usage.ru_utime + usage.ru_stime) * 1000


def sample(fn, rounds):
    wall, own, children, size = [], [], [], 0
    for _ in range(rounds):
        kids, cpu, started = children_cpu_ms(), time.process_time(), time.perf_counter()
        result = fn()
        wall.append((time.perf_counter() - started) * 1000)
        own.append((time.process_time() - cpu) * 1000)
        children.append(children_cpu_ms() - kids)
        size = len(result or {})
    return {"sessions": size, "wall_p50_ms": round(statistics.median(wall), 2),
            "own_cpu_p50_ms": round(statistics.median(own), 2),
            "child_cpu_p50_ms": round(statistics.median(children), 2)}


def claude_pids() -> list[int]:
    pids = []
    for path in (Path.home() / ".claude" / "sessions").glob("*.json"):
        try:
            pid = json.loads(path.read_text()).get("pid")
        except (OSError, ValueError):
            continue
        if isinstance(pid, int) and store._alive(pid):
            pids.append(pid)
    return pids


def ps_ttys(pids):
    out = subprocess.run(["ps", "-o", "pid=,tty=", "-p", ",".join(map(str, pids))], capture_output=True, text=True)
    return {int(p): t for p, t in (line.split() for line in out.stdout.splitlines()) if not t.startswith("?")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=15)
    parser.add_argument("--native-dir", type=Path, required=True)
    args = parser.parse_args()
    native = args.native_dir.resolve()
    real_starts, real_procs = agents._sysctl_starts, agents._native_procs
    pids = claude_pids()
    results = {"claude_pids": len(pids)}

    agents._sysctl_starts = lambda _: None
    agents._native_procs = lambda *_: None
    results["fallback"] = {"claude": sample(agents._claude_live, args.rounds),
                           "codex": sample(agents._codex_live, args.rounds),
                           "ttys": sample(lambda: ps_ttys(pids), args.rounds) if pids else None}

    agents._sysctl_starts, agents._native_procs = real_starts, real_procs
    scanner.bin_dir = lambda: native
    results["native"] = {"claude": sample(agents._claude_live, args.rounds),
                         "codex": sample(agents._codex_live, args.rounds),
                         "ttys": sample(lambda: agents.ttys(pids), args.rounds) if pids else None}
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    sys.exit(main())
