# Rust runtime benchmark

The baseline uses bitg4after/stoner at `b19a0a6`. The repository already provides Rust hook, wait and MCP binaries. This benchmark compares fresh Python processes with the corresponding native entry point where available.

## Reproduce

From the repository root, use a Python 3.12+ virtual environment containing an editable install of this checkout. The native fallback uses Python isolated mode, so pointing `PYTHONPATH` at the source tree alone is insufficient.

```sh
python -m pip install -e .
STONER_SCHEMA_VERSION="$(python -c 'from stoner.store import SCHEMA_VERSION; print(SCHEMA_VERSION)')" \
  cargo build --release --locked --manifest-path native/Cargo.toml
python scripts/bench_runtime.py --rounds 60 --native-dir native/target/release \
  --profile-dir /tmp/stoner-runtime-profiles
python -m pstats /tmp/stoner-runtime-profiles/ack.prof
```

The driver starts each timed call as a fresh process, drops three warm-up calls, and reports nearest-rank p95. The OS page cache is warm. Each implementation gets its own temporary HOME, STONER_HOME and SQLite database seeded with 50 deliveries. The native dispatch probe runs outside the timings. The offline listener exercises the real loop with a sleeping fake channel and no system sleep assertion. RSS is the median of per-process peak RSS, with the listener sampled over one process lifetime. Use a build for the exact schema under test. A synthetic inbox of 50 rows cannot establish the effect of SQLite scans or concurrent writers on a production-sized database.

## Baseline

macOS arm64, Python 3.12.6, 60 measured calls per case, one 12-second offline listener window. Times and CPU are in ms, RSS in MiB. The Python process floor was 14.45 ms p50.

| Python path | p50 | p95 | CPU p50 | RSS |
| --- | ---: | ---: | ---: | ---: |
| Codex PreToolUse | 32.75 | 35.10 | 30.19 | 19.67 |
| Codex PostToolUse | 46.34 | 49.16 | 43.62 | 23.38 |
| Codex Stop | 57.56 | 62.99 | 54.40 | 26.38 |
| Codex UserPromptSubmit | 60.97 | 65.11 | 58.24 | 25.29 |
| send to a session | 113.05 | 117.02 | 110.22 | 34.57 |
| ack without state | 102.39 | 112.67 | 99.51 | 33.31 |
| status | 107.16 | 113.23 | 103.92 | 33.35 |
| inbox for one session | 101.17 | 163.65 | 98.32 | 32.72 |
| memo creation | 107.67 | 198.00 | 103.86 | 33.86 |

The offline listener consumed 216 ms CPU over 12.42 seconds and peaked at 45.77 MiB RSS. The raw inbox join over a persistent SQLite connection took 0.029 ms p50 and 0.196 ms p95. SQLite scanned the 50-row delivery fixture, looked up messages by primary key and used a temporary B-tree for ordering.

Separate `-X importtime` runs put cumulative `stoner.cli` imports at 72–89 ms for ack/send/status. With cProfile attached, the ack run spent 119 ms in the CLI module import, 13 ms in the CLI main function including parser setup, and about 1 ms in `store.connect`. CLI startup dominates this fixture. Profile real row counts and writer contention before changing SQLite indexes.

## Side-by-side comparison

Each case ran 60 times on the same host and driver. The second run seeds a known live PID for one Codex prompt case and measures the PID-unknown case separately. It uses the existing Rust hook from the same source and the new CLI executable. Numbers in each pair are Python → Rust entry point.

| Path | p50 ms | p95 ms | CPU p50 ms | RSS MiB | Rust dispatch probe |
| --- | ---: | ---: | ---: | ---: | --- |
| Codex PreToolUse | 35.07 → 4.18 | 38.17 → 9.38 | 32.16 → 3.11 | 19.67 → 3.81 | Native |
| Codex PostToolUse | 48.84 → 3.57 | 53.82 → 4.26 | 45.51 → 2.71 | 23.40 → 4.06 | Native |
| Codex Stop | 59.13 → 58.16 | 65.68 → 65.46 | 56.14 → 54.82 | 26.38 → 26.39 | Python fallback |
| Codex UserPromptSubmit, known live PID | 66.54 → 3.78 | 73.37 → 4.66 | 62.42 → 2.81 | 25.24 → 4.08 | Native |
| Codex UserPromptSubmit, unknown PID | 62.70 → 67.13 | 69.53 → 76.82 | 59.63 → 63.03 | 25.16 → 25.38 | Python fallback |
| send to a session | 112.74 → 114.74 | 141.35 → 126.47 | 109.40 → 110.89 | 33.94 → 34.58 | Python fallback |
| ack without state | 113.55 → 3.48 | 166.61 → 3.94 | 108.96 → 2.57 | 34.45 → 3.77 | Native |
| status | 128.80 → 113.58 | 171.94 → 133.57 | 122.57 → 109.75 | 34.87 → 33.69 | Python fallback |
| inbox for one session | 106.29 → 5.21 | 130.84 → 7.55 | 102.21 → 3.82 | 33.91 → 4.06 | Native |
| memo creation | 102.87 → 117.77 | 111.51 → 158.46 | 99.28 → 111.57 | 32.71 → 34.53 | Python fallback |

Native stateless ack and inbox were **32.6×** and **20.4×** faster at the median. The existing Rust hook was 8.4× faster for PreToolUse, 13.7× faster for PostToolUse and 17.6× faster for a prompt from a registered session with a live PID. Codex Stop still delegates queue and turn-end work. The separately probed Python fallback rows show end-to-end latency through the wrapper and give no evidence of a native implementation.

The refined offline listener waited for a simulated 25-second long poll and ran the management loop for a 12.14-second measurement window, including startup and shutdown. It used 138.93 ms CPU (about 1.14% of one core) and peaked at 40.47 MiB RSS. There is no Rust listener measurement. The matching inbox query with its creation-time filter took 0.036 ms p50 and 0.040 ms p95. SQLite used the message creation index and delivery primary key, with a temporary sort for ties on creation time.

| Release binary | Size (bytes) |
| --- | ---: |
| `stoner-cli` | 2,348,800 |
| `stoner-hook` | 3,586,736 |
| `stoner-mcp` | 2,467,488 |
| `stoner-wait` | 3,351,104 |

The binaries are stripped arm64 release builds with bundled SQLite where linked. Python package footprint is not comparable to a single executable, since it also uses an installed interpreter and standard library.

## Claude hooks and listener process checks

`scripts/bench_claude_hook.py` measures Claude hook events with the same driver: fresh processes, three warm-up calls dropped, 60 measured calls, and a temporary root without the word `stoner` (otherwise the native guard would send every call to Python). Numbers are Python → Rust entry point.

| Claude path | p50 ms | p95 ms | CPU p50 ms | RSS MiB | Rust dispatch probe |
| --- | ---: | ---: | ---: | ---: | --- |
| PreToolUse Bash | 56.37 → 3.47 | 59.18 → 3.64 | 53.51 → 2.50 | 23.52 → 4.03 | Native |
| PreToolUse Read, permission bypass | 52.31 → 4.04 | 55.34 → 4.21 | 49.44 → 3.04 | 22.84 → 5.55 | Native |
| PreToolUse Edit, permission bypass | 52.52 → 4.25 | 54.82 → 4.57 | 49.69 → 3.27 | 22.88 → 5.91 | Native |
| PreToolUse MCP tool, permission bypass | 52.33 → 3.46 | 54.44 → 3.83 | 49.54 → 2.49 | 22.81 → 4.02 | Native |
| PreToolUse Bash `pwd`, permission bypass | 59.44 → 4.72 | 63.04 → 4.87 | 56.90 → 3.72 | 23.52 → 6.56 | Native |
| PreToolUse `git add … && git commit`, permission bypass | 60.08 → 4.75 | 63.26 → 5.06 | 57.48 → 3.73 | 23.56 → 6.59 | Native |
| PreToolUse Read, path containing `stoner` | 50.95 → 3.61 | 59.91 → 4.55 | 47.86 → 2.55 | 22.02 → 4.03 | Native |
| PostToolUse | 47.59 → 3.71 | 51.85 → 4.06 | 43.71 → 2.68 | 22.36 → 4.05 | Native |
| Stop | 42.30 → 3.63 | 45.14 → 3.78 | 38.34 → 2.60 | 21.84 → 4.00 | Native |
| UserPromptSubmit | 61.49 → 3.67 | 64.34 → 4.08 | 57.68 → 2.65 | 24.45 → 4.06 | Native |

Claude Stop and UserPromptSubmit from a registered session with a live PID were already native. The 58–61 ms rows in the side-by-side table above are Codex Stop and the Codex prompt with an unknown PID.

Before this change, workers started with permission bypass sent every PreToolUse to Python `guard_bypass`. The Rust hook now ends the call itself only when `guard_bypass`, and the secret check in `guard.decide`, would certainly let it pass.

For non-Bash tools, it still hands these to Python:
- secret-looking paths: protected home folders matched by prefix, and the secret-name pattern without its `.env.example` exception
- agent instruction and settings files
- writes outside the session's own worktree rows, cwd or temp folders

For Bash, it reads only plain command lines: words, quotes, `|`, `||`, `&&`, `;`, `&`, `<` and `>`/`>>` redirections, and fd duplication. It checks every word against secret names and protected folders, and runs the secret-command pattern unchanged. It checks write targets with the same rules as `guard_bypass`:
- arguments of `rm`, `mkdir`, `touch`, `tee`, `chmod` and the rest of `_ALL_ARGS`
- `cp`, `mv`, `ln`, `install` and `rsync`
- redirections
- `git -C` with a non-read subcommand
- `cd` and `pushd` change the folder that later targets are resolved against

Python still judges these:
- variables, substitutions, globs, brace and subshell syntax, backslashes, heredocs, and newlines outside quotes
- shells and interpreters
- wrappers such as `env`, `sudo` and `xargs`
- commands that `guard_bypass` inspects in other ways: `sed`, `perl`, `dd`, `curl`, `wget`, `tar`, `unzip`, `gh`, `find -exec`/`-delete`, `git push`, `git config` and `git -c`
- assignments and shell keywords

A second change covers sessions without permission bypass. For a non-Bash tool there, `guard.check` only acts on guard marks and remote grants, because self-protection, fast read approval, the policy table and scope approvals are Bash-only. Such calls therefore no longer go to Python when their path or cwd contains `stoner` or a data folder.

Bash in an unbypassed session still delegates on `stoner`. Python's fast-read path can return an `allow` for read-only commands that mention it, and that path has not been ported.

Two test files compare both hooks:
- `tests/test_native_bypass_guard.py`
- `tests/test_native_bypass_bash.py`, which includes golden cases with no differences: 900 write combinations (5 leading `cd` forms × 12 write forms × 15 targets) and 120 read/secret combinations

Python denies a share of these cases, so the comparison covers denials as well as allows.

The 12-second offline listener spent about 155 ms of its CPU on startup imports. In steady state it used about 1.6 ms per second, because that fixture runs no agents. On a real machine, every 3-second management round calls `agents.live_sessions()`, which used to start `ps -o pid=,lstart= -p <pid…>` for Claude and `ps -axo` plus `lsof` for Codex. macOS `ps -p` cost grows with the number of PIDs. The watchdog lane pass also starts `ps -o pid=,tty= -p <pid…>`. `scripts/bench_live_sessions.py` times these on the host's real processes (64 live Claude sessions, 10 open Codex rollouts, 15 rounds) and never opens a Stoner database:

| Check, per call | Before | Wall p50 ms | CPU ms (own + children) | After |
| --- | --- | ---: | ---: | --- |
| Claude session start times | `ps -p` (64 PIDs) | 193.11 → 2.59 | 192.59 → 2.60 | in-process `sysctl(KERN_PROC_PID)`, `proc._darwin_probe` |
| Codex open rollout files | `ps -axo` + `lsof` | 85.50 → 4.44 | 79.62 → 3.94 | `stoner-procs codex-files` (libproc) |
| Lane terminal owners | `ps -o tty -p` (64 PIDs) | 233.38 → 2.57 | 232.96 → 2.17 | `stoner-procs ttys` (libproc) |

Each management round now spends about 6.5 ms instead of about 272 ms, which drops its share of one core at the 3-second interval from about 9% to about 0.2%. The new `stoner-procs` binary prints a version line that Python checks. If the binary is missing or stale, its output is malformed, or the host is not macOS, Python falls back to `ps` and `lsof`. The sysctl path also falls back to `ps` when it cannot read its own PID. Results were checked against `ps` and `lsof` on the host (64 of 64 TTYs and 10 of 10 rollout files identical) and in `tests/test_native_procs.py`.

## Experimental entry point

The build produces an opt-in `native/target/release/stoner-cli` binary. In an isolated checkout or test, set `STONER_PYTHON` to the Python interpreter from the matching virtual environment. It accepts the same arguments as `stoner`. Native dispatch currently covers `ack ID --session SESSION` without a state change, `inbox --session SESSION`, and `inbox --all`. It also accepts session IDs from the same Claude environment variable as Python. Flags outside those forms, absent or mismatched databases, and databases that still need health initialization use the Python entry point.

The prototype reuses Rust mailbox rendering and acknowledgement code already used by the MCP server. It uses the existing schema version gate and does not register the experimental binary with the installer.

## Migration cost and decision

The next implementation should preserve Python as the oracle for each port and keep schema creation and migration under a single owner until cross-version coexistence is verified. Verify output, exit status and SQLite changes before replacing any installed entry point.

| Area | Work needed before replacing Python | Planning estimate |
| --- | --- | ---: |
| CLI mailbox and board | Preserve routing and wake delivery in `send`, assignment fencing in stateful `ack`, board classification in `status`, and reminder synchronization in `memo`. Cover legacy rows and concurrent writers. | 2–4 engineer-weeks |
| Remaining hook fallbacks | Port Codex Stop and the early-session/dispatcher prompt paths. Exercise pending replies and queue transitions across restarts. | 1–3 engineer-weeks |
| Listener and channel adapters | Exercise receive/cursor atomicity, retry and duplicate delivery, competing listeners, channel adapters, socket contracts, and process wakeup. Compare a fake-channel backlog and idle operation. | 4–8 engineer-weeks |
| Remaining CLI, MCP and distribution | Inventory the remaining command and MCP surfaces. Port reporting, refresh, UI contracts and integrations. Build parity fixtures, then verify installer upgrades and rollback with old DBs. | 6–12 engineer-weeks |

The sum is **13–27 engineer-weeks for one engineer**, a rough planning range based on the contracts above. It excludes a live rollout and support. The CLI currently registers 61 top-level parsers and the Python package contains 134 modules, so the two-command prototype gives no reliable per-command rate for the entire port.

Continue with the bounded CLI paths. Keep the listener behind the existing Python implementation until a replay test covers backlog, retry and duplicate delivery. The measured idle listener spends little CPU in the short offline window, so idle RSS alone does not justify moving routing and wakeup ahead of the CLI hot paths.
