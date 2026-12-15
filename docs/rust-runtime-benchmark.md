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
| PreToolUse Bash | 55.93 → 4.11 | 59.60 → 4.48 | 52.92 → 3.12 | 23.50 → 4.08 | Native |
| PreToolUse Read, permission bypass | 52.13 → 4.17 | 57.14 → 4.94 | 49.20 → 3.16 | 22.84 → 5.45 | Native |
| PreToolUse Edit, permission bypass | 52.65 → 4.25 | 57.07 → 4.48 | 49.57 → 3.26 | 22.84 → 5.76 | Native |
| PreToolUse MCP tool, permission bypass | 52.61 → 3.46 | 56.77 → 3.77 | 49.54 → 2.48 | 22.89 → 3.97 | Native |
| PreToolUse Bash `pwd`, permission bypass | 56.98 → 4.79 | 60.58 → 5.24 | 54.22 → 3.76 | 23.57 → 6.53 | Native |
| PreToolUse `git add … && git commit`, permission bypass | 57.87 → 4.81 | 61.29 → 5.02 | 54.88 → 3.81 | 23.55 → 6.55 | Native |
| PreToolUse Read, path containing `stoner` | 48.27 → 3.46 | 50.97 → 4.01 | 45.62 → 2.51 | 22.08 → 3.91 | Native |
| PreToolUse `stoner send` | 58.61 → 3.56 | 62.65 → 4.07 | 55.80 → 2.55 | 23.48 → 3.95 | Native |
| PreToolUse `stoner status` (possible fast read) | 63.25 → 62.89 | 65.94 → 65.55 | 60.70 → 59.85 | 23.90 → 23.86 | Python fallback |
| PostToolUse | 47.98 → 3.58 | 50.60 → 3.80 | 44.08 → 2.60 | 22.30 → 3.98 | Native |
| Stop | 41.82 → 3.61 | 45.08 → 3.79 | 38.05 → 2.60 | 21.78 → 3.94 | Native |
| UserPromptSubmit | 61.14 → 3.62 | 63.98 → 3.98 | 57.26 → 2.67 | 24.50 → 4.06 | Native |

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

Bash in a session without permission bypass used to delegate whenever the command or cwd contained `stoner`. In that situation the only answer `guard.check` can give is the fast-read `allow`, which skips the permission prompt. The Rust hook now ends the call itself when that allow is impossible: the command parses as a plain command line and at least one segment cannot be read-only. That covers these segments:
- a command outside `readonly._check`'s allow list
- a `stoner` subcommand that `readonly._stoner` rejects, such as `send`, `ack`, `inbox` or `memo` with text
- a `git` subcommand outside `_GIT_SAFE`, or one with a leading option other than `-C` or `--no-pager`
- a redirect to anything but `/dev/null`

It also ends calls when `fast_read` is off. Commands that might be allowed still go to Python, which writes the allow decision and its `auto-allow.log` audit line. `tests/test_native_fast_read.py` compares both hooks on explicit lists and on 200 two-segment combinations that include real allows.

### Claude hook paths that still use Python, and why

| Path | Reason it stays in Python |
| --- | --- |
| Bash that may get the fast-read `allow` (`stoner query/log/status/who/search`, read-only commands in a Stoner checkout, `git status/diff/log`) | An allow skips the permission prompt, so a mismatch weakens security. Matching Python requires `readonly.command` in full: path rules, per-command flag rules (`sed`, `awk`, `jq`, `sqlite3`, `find`, `sort`), and the git repository config, hook and nested-repository scan. It also requires `self_protect`, translated reason text, and the redacted audit log. |
| Bypass-mode Bash with complex syntax: variables, substitutions, globs, heredocs, shells, interpreters, `sed`/`curl`/`tar`/`gh`, `find -exec`, `git push`/`config`/`-c` | `guard_bypass` uses the full shell lexer, nested-script and inline-code extraction, and Python `ast` checks on interpreter code |
| Guard-marked sessions, remote grants, routine MCP calls, one-time exceptions and the policy-table evaluator | Rare, policy-heavy decisions that write `guard_pending` and audit rows |
| Push candidates (`git push`/`tag`, `gh … merge`/`release`), before and after the tool | Scope and work approvals ask the running listener over its socket |
| Claude SessionStart, the first prompt of spawned work, dispatcher prompts, sessions waiting on a user answer, relay-marked prompts, continued or dead sessions | Record the agent PID and start time, the terminal prompt log and tab moves (cmux/herdr). Some of these share code with #302 (Codex). |
| PostToolUse of an MCP `create_pull_request` | Decodes MCP results (uncommon) |


Two test files compare both hooks for permission bypass:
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

### Listener loop: receive, route and manage

`scripts/bench_listen_loop.py` times the listener's own Python work in a fresh temporary HOME/STONER_HOME/STONER_DB, with real processes and the built `stoner-procs`. With `--scale`, it fills the database to the size of a long-running install (10.6k messages, 1.1k sessions, 2.6k channel sends, 600 spawned workers, with the state mix reported by `stoner query`). Results are p50 over 30 rounds:

| Step | Empty DB ms | Install-size DB, before ms | Install-size DB, after ms |
| --- | ---: | ---: | ---: |
| Receive and route one message (`step`: ingest, write, reply) | 0.14 | 0.15 | 0.17 |
| Receive with nothing new (between long polls) | 0.02 | 0.02 | 0.02 |
| `manage` (dispatcher check, waiting role messages, undelivered wakes) | 4.34 | 11.80 | 6.18 |
| `flush_outbound` (channel-addressed messages) | 0.01 | 3.75 | 1.67 |
| `flush_peer` (user-addressed messages) | 0.01 | 2.47 | 0.07 |
| `watch` and the other eight stages | 0.9 | 1.88 | 1.83 |
| **Management round, every 3 s** | **5.2** | **19.97** | **9.75** |

Routing costs about 0.15 ms per received message, and the rest of the receive loop is waiting on the channel's long poll. A Rust port of receive and routing would save a fraction of a millisecond per message. To do that, it would have to reproduce about 2.5k lines of `ingress.py`, both channel adapters, and the four request servers that hooks call inside the listener process (scope, guard exception, work approval, hook decision). This pass therefore leaves the loop in Python.

About 4.3 ms of `manage` is the call to `stoner-procs`, which is already Rust; most of that is the child process's wall time. The remaining cost grew with the database. Four queries scanned the whole message table on every round: waiting role messages, a session's undelivered wakes, channel sends and user sends. Two indexes now cover them:

- `idx_message_addr ON message(to_type || ':' || to_value, created_at)`. It is an expression index, so SQLite uses it only for queries that spell out that exact expression. Three listener queries add the expression next to their existing `to_type = … AND to_value = …` terms, which mean the same thing.
- `idx_message_user ON message(created_at) WHERE to_type = 'user'`.

A plain `(to_type, to_value, created_at)` index was tried first. Queries change plan only when SQLite chooses an index for them, and with the plain index 110 query shapes across the codebase, Rust included, would have switched plans. Some of those return rows with the same `created_at` in a different order, for example `ORDER BY created_at DESC` and queries without `ORDER BY`. The replay test caught this through the watchdog's alert order.

The full test suite was run with every SQL statement on `message` recorded, 9,099 statements in all. Each was explained against install-size copies with and without the two indexes. Only two statements change plan, both `to_type = 'user'`. The `flush_peer` query returns the same order (`created_at`, then rowid). The expired-preview query pins its previous outbound order with `ORDER BY o.rowid`. Rust code never spells out the expression and has no `to_type = 'user'` query, so the Rust binaries' plans do not change. The schema version changes, so installed Rust binaries pick it up through the existing build-time schema gate. Existing databases get both indexes on first connect, in about 60 ms on an install-size copy.

Equivalence checks:

- `tests/test_listen_replay.py` replays a fixed listener scenario: received messages, memos, rejected senders, duplicates, session, role and channel messages at tied timestamps, a reply to a channel message, a dispatcher dying, the watchdog and its alerts. It compares the replies the channel received, the log, and the message, delivery, outbound, inbound, memo and role rows against `tests/golden/listen_replay.json`. That file was generated from the code before this change, and the new code matches it exactly.
- The same file runs the old and new query text side by side on 4,000 messages with heavily tied timestamps (3 seeds, 5 clock values, 30 sessions). It requires identical rows in identical order. A deliberately reordered query fails all three seeds.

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

Continue with the bounded CLI paths. The listener now has a replay test (`tests/test_listen_replay.py`). The measurements above show its remaining cost is in SQL and the process check, not in Python routing, so the listener loop stays in Python. The measured idle listener spends little CPU in the short offline window, so idle RSS alone does not justify moving routing and wakeup ahead of the CLI hot paths.
