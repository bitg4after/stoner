#!/usr/bin/env python3
"""Measure Claude hook events, Python against the Rust hook, on disposable fixtures (macOS/Linux).

The temporary root avoids the word "stoner": the native PreToolUse guard sends any call that mentions it to Python,
so a path containing it would measure the fallback instead of the native decision.
"""

import argparse
import json
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bench_runtime as bench  # noqa: E402

SESSION = "bench-claude"
SEED = """
import os, time
from stoner import store
with store.connect() as db:
    now = time.time()
    db.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at, pid) "
               "VALUES ('bench-claude', 'claude', ?, ?, ?)", (now, now, os.getppid()))
"""


def cases(work: Path) -> dict[str, dict]:
    def payload(event, tool="Bash", tool_input=None, **extra):
        return {"session_id": SESSION, "hook_event_name": event, "cwd": str(work), "tool_name": tool,
                "tool_input": tool_input or {"command": "pwd"}, "prompt": "fixture",
                "last_assistant_message": "done", **extra}
    bypass = {"permission_mode": "bypassPermissions"}
    return {
        "PreToolUse Bash": payload("PreToolUse"),
        "PreToolUse Read, bypass": payload("PreToolUse", "Read", {"file_path": str(work / "a.txt")}, **bypass),
        "PreToolUse Edit, bypass": payload("PreToolUse", "Edit", {"file_path": str(work / "a.txt"),
                                                                  "old_string": "a", "new_string": "b"}, **bypass),
        "PreToolUse mcp tool, bypass": payload("PreToolUse", "mcp__x__search", {"q": "x"}, **bypass),
        "PreToolUse Bash, bypass": payload("PreToolUse", **bypass),
        "PreToolUse git commit, bypass": payload("PreToolUse", tool_input={"command": "git add a.txt && git commit -m x"},
                                                 **bypass),
        "PreToolUse Read, path with stoner": payload("PreToolUse", "Read", {"file_path": "/src/stoner/a.py"}),
        "PreToolUse `stoner send`": payload("PreToolUse", tool_input={"command": "stoner send --reply ab12 done"}),
        "PreToolUse `stoner status` (fast read)": payload("PreToolUse", tool_input={"command": "stoner status"}),
        "PostToolUse": payload("PostToolUse"),
        "Stop": payload("Stop"),
        "UserPromptSubmit": payload("UserPromptSubmit"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=40)
    parser.add_argument("--native-dir", type=Path, required=True)
    args = parser.parse_args()
    hook = args.native_dir.resolve() / "stoner-hook"
    results = {"python_version": platform.python_version(), "system": platform.platform(), "rounds": args.rounds}
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="hookbench-") as temp:
        for implementation in ("python", "rust"):
            env = bench.fixture(Path(temp) / implementation)
            subprocess.run([sys.executable, "-c", SEED], env=env, cwd=env["HOME"], check=True)
            work = Path(env["HOME"]) / "work"
            work.mkdir()
            (work / "a.txt").write_text("a")
            command = bench.PYTHON + ["hook", "claude"] if implementation == "python" else [str(hook), "claude"]
            for name, payload in cases(work).items():
                result = bench.measure(command, env, args.rounds, payload)
                if implementation == "rust":
                    result["dispatch_probe"] = bench.execution_path(command, env, payload)
                results.setdefault(name, {})[implementation] = result
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
