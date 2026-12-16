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

## First-stage comparison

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

Native stateless ack and inbox were **32.6×** and **20.4×** faster at the median. The existing Rust hook was 8.4× faster for PreToolUse, 13.7× faster for PostToolUse and 17.6× faster for a prompt from a registered session with a live PID. This build delegated Codex Stop and the Python fallback rows measure end-to-end wrapper latency.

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

## Native command-line entry point

The build produces `native/target/release/stoner-cli`. It accepts the same arguments as `stoner`. Native dispatch covers stateless ack, single-session and all-session inbox, and the second-stage CLI cases below. A stateful ack also stays native without `--session` when `CLAUDE_CODE_SESSION_ID` names the session, which is how workers close handoffs. Unsupported commands and options, absent or mismatched databases, databases that still need health initialization, and a terminal `status --board` (which prints the post-upgrade changelog note) use the Python entry point. In an isolated checkout or test, set `STONER_PYTHON` to the Python interpreter from the matching virtual environment.

It shares mailbox, memo and acknowledgement code with the MCP server. The schema version gate applies to both.

### Installed as `stoner`

The Homebrew formula builds `stoner-cli` with the other native binaries and links `bin/stoner` to it. Commands it does not answer run pip's `stoner` console script beside the venv interpreter with the same arguments, the way that script's own shebang line runs it. `sys.argv[0]` therefore stays an executable `stoner` path, which the listener's upgrade check (`ingress._launcher`) and the periodic check rely on. Without that script it runs `python -I -m stoner.entry`. The interpreter is looked up next to the resolved binary first, since macOS reports the link path that was run, and a `python` beside `/opt/homebrew/bin/stoner` or `~/.local/bin/stoner` may belong to another environment. If the Rust build fails, `bin/stoner` stays the Python console script.

`tests/test_native_cli.py` compares stdout, stderr and exit status with the Python CLI for every native case. It also checks the resulting SQLite rows and that native cases do not start Python (`STONER_PYTHON` points to a missing file). `installed_layout` builds the Homebrew layout with a link and a decoy `python` beside it. It checks that unported commands reach the console script with `sys.argv[0]` and arguments unchanged, and that ack and inbox stay native.

On the author's install-size database (0.2.11, macOS arm64, p50 of 7 fresh processes, warm cache), measured before and after the link:

| Command | 0.2.11 `stoner` (Python) | `stoner-cli` | Peak RSS MiB | Same output |
| --- | ---: | ---: | ---: | --- |
| `inbox` (session from environment) | 144.1 ms | 11.0 ms | 39 → 7 | yes |
| `ack <id>` | 126.9 ms | 4.8 ms | 37 → 4 | yes |
| `memo` (list) | 145.4 ms | 131.9 ms, delegated (special memos) | 37 → 37 | yes |
| `status --board` | 149.9 ms | 140.8 ms, delegated (live assignments) | 41 → 41 | yes |
| `status` | 1759.8 ms | 1773.8 ms, delegated | 47 → 46 | yes (only live process counts differ) |
| `--help` | 126.2 ms | 118.4 ms, delegated | 37 → 37 | yes |

Delegation adds no measurable time over the console script. On that database `memo` and `status --board` delegate because of special memos and live assignments, and `send` delegates in an agent session because the sender comes from the session environment. The fixture numbers below show their native cost. The full `status` report stays in Python (see "Final pass: every entry point that still starts Python").

## Second-stage comparison

The focused benchmarks use separate seeded databases for each implementation, with 60 measured calls per case. CLI and Stop measurements include subprocess startup. The prior MCP server is the Rust binary from `14efd46`. Both MCP versions stay resident for the full test and the prior server delegates these operations to Python per request.

```sh
python scripts/bench_runtime.py --cli-only --rounds 60 --native-dir native/target/release
python scripts/bench_runtime.py --stop-only --rounds 60 --native-dir native/target/release
python scripts/bench_runtime.py --mcp-against /path/to/prior/release --rounds 60 --native-dir native/target/release
python scripts/bench_runtime.py --listener-replay
```

| Path | p50 ms, Python → Rust | p95 ms | CPU p50 ms | Peak RSS p50 MiB |
| --- | ---: | ---: | ---: | ---: |
| CLI send to session | 112.26 → 3.50 | 119.05 → 4.23 | 109.19 → 2.63 | 34.39 → 3.91 |
| CLI simple board | 105.97 → 3.27 | 116.81 → 3.45 | 102.75 → 2.46 | 33.57 → 3.94 |
| CLI ordinary memo | 105.22 → 3.37 | 110.69 → 3.68 | 102.16 → 2.55 | 33.23 → 3.89 |
| CLI stateful ack, no task | 106.87 → 3.40 | 150.30 → 3.63 | 103.19 → 2.57 | 33.63 → 3.94 |
| CLI event via dispatcher | 113.18 → 3.57 | 123.16 → 3.88 | 110.04 → 2.69 | 34.72 → 3.91 |
| CLI stateful ack, current assignment | 102.21 → 3.48 | 108.43 → 3.74 | 99.34 → 2.64 | 32.69 → 3.97 |
| Codex Stop, quiet | 55.69 → 3.66 | 60.31 → 4.46 | 52.91 → 2.81 | 26.21 → 4.09 |
| Codex Stop, active handoff | 55.54 → 3.60 | 60.01 → 4.09 | 52.65 → 2.75 | 26.23 → 4.08 |
| Codex Stop, terminal question (Python follow-up) | 55.64 → 56.24 | 59.61 → 59.67 | 52.91 → 53.15 | 26.28 → 25.47 |

Peak RSS for one-shot commands is a per-invocation figure. The concurrency, process lifetime, and fraction of calls that take each path determine aggregate memory usage. The workload did not measure production path frequencies or peak memory across the installed process tree.

| Resident MCP tool | p50 ms, prior → current | p95 ms, prior → current |
| --- | ---: | ---: |
| Simple board | 73.874 → 0.731 | 81.395 → 1.107 |
| Ordinary routine memo | 66.630 → 0.857 | 71.633 → 1.062 |
| Stateful ack | 70.452 → 0.794 | 76.082 → 0.927 |

The current MCP run used an invalid Python path to verify that these calls stay in the server. CLI and hook dispatch probes separately check whether the wrapper starts a Python process. The Stop fixture requests a terminal question on an already delivered handoff. Its warm-up iterations consume the first forwarding opportunity, so that row measures the cost of invoking Python to check routing and deduplication. A separate parity test exercises first forwarding and pending wake delivery.

### Listener and remaining routes

The offline backlog replay processes 300 Telegram-style `/memo` messages in 88.2 ms using the real Python receive, cursor, database and reply paths with a fake transport. The next 300 events take 55.4 ms under cProfile, including 3.7 ms in direct SQLite execute calls (6.7%). This replay excludes network delays and transport retries. The 12.14-second long-poll fixture above measures startup, idle CPU and peak RSS. There is no native listener benchmark.

| Route | Decision and basis |
| --- | --- |
| Ordinary CLI messaging, memo creation and state ACK | Use Rust for the measured cases. Each avoids a Python startup. ACK renews the lease for the current assignment in the same transaction as the task update. Cases requiring refusal, owner verification or channel-task side effects delegate to the existing implementation. |
| Dispatcher relay | Use Rust for an ordinary CLI event that records a message to the local dispatcher. External delivery and the guarded/verified sender routes use the existing policy and transport implementation. |
| Status | Use Rust for a simple board without live assignment, wait or approval classification. The full status report and boards with those features use Python. |
| Codex Stop | Record the normal turn end and waiter in Rust. Queue delivery, question forwarding and the idle-acceptance notice continue through the existing handlers when the persisted state calls for them. |
| Listener, direct external replies and reminder synchronization | Keep Python. The listener is resident and idle CPU is low in the fixture. External transport retry, cursor recovery, approval handling and OS Reminders need their own runtime and parity measurements before replacing the handlers. The ordinary memo path already avoids starting Python when there are no reminder effects. |
| SQLite access | Reuse the native mailbox and hook SQL for the measured routes. The raw query and active replay suggest a small ceiling for speeding up only SQLite execution in these fixtures. |

## Initial migration estimates

The next implementation should preserve Python as the oracle for each port and keep schema creation and migration under a single owner until cross-version coexistence is verified. Verify output, exit status and SQLite changes before replacing any installed entry point.

| Area | Work needed before replacing Python | Planning estimate |
| --- | --- | ---: |
| CLI mailbox and board | Preserve routing and wake delivery in `send`, assignment fencing in stateful `ack`, board classification in `status`, and reminder synchronization in `memo`. Cover legacy rows and concurrent writers. | 2–4 engineer-weeks |
| Remaining hook fallbacks | Port Codex Stop and the early-session/dispatcher prompt paths. Exercise pending replies and queue transitions across restarts. | 1–3 engineer-weeks |
| Listener and channel adapters | Exercise receive/cursor atomicity, retry and duplicate delivery, competing listeners, channel adapters, socket contracts, and process wakeup. Compare a fake-channel backlog and idle operation. | 4–8 engineer-weeks |
| Remaining CLI, MCP and distribution | Inventory the remaining command and MCP surfaces. Port reporting, refresh, UI contracts and integrations. Build parity fixtures, then verify installer upgrades and rollback with old DBs. | 6–12 engineer-weeks |

The sum is **13–27 engineer-weeks for one engineer**, a rough planning range based on the contracts above. It excludes a live rollout and support. The CLI currently registers 61 top-level parsers and the Python package contains 134 modules, so the two-command prototype gives no reliable per-command rate for the entire port.

These estimates predate the second-stage implementation. The listener now has a replay test (`tests/test_listen_replay.py`) covering backlog and duplicate delivery; transport retry parity is still uncovered. The measurements above show the listener's remaining cost is in SQL and the process check, not in Python routing, so the listener loop stays in Python.

## Final pass: every entry point that still starts Python

This pass combines #302 (bounded CLI, MCP and Codex Stop) with #303 (Claude PreToolUse, listener process checks and query indexes), then lists every hook, CLI, MCP and periodic entry point that can still start Python.

```sh
python scripts/bench_runtime.py --remaining --rounds 40 --native-dir native/target/release
```

The fixture is one seeded temporary HOME/STONER_HOME/STONER_DB with no listener running. Timings include process startup. Frequencies are estimates from one week of the author's install, read through `stoner query`: 199 spawned workers (190 Claude), 252 agent sessions, 1,225 events, 431 handoffs, 280 inbound and 338 outbound channel messages. There is no per-hook invocation log, so tool-call rates are inferred from worker counts, at 50–200 tool calls per worker.

| Path | When it runs (estimated per day) | p50 ms before → after | Decision |
| --- | --- | ---: | --- |
| `hook-decide`: bypass or auto mode, a tool it never waits on, or no listener key or socket | Every Bash/Edit/Write/WebFetch/MCP call in a Stoner-launched Claude worker: about 1,400–5,400 | 109.3 → 2.4 (CPU 106.3 → 1.4) | **Ported**: new `stoner-decide` |
| `hook-decide`: default or acceptEdits mode with a listener running | The same calls, in workers outside `worker_permission_bypass_dirs` | 109.8 (exec to Python) | Keep. It reads Claude's settings rules, the DB and the remote approval. A call that reaches the wait loop will show a permission prompt anyway, so the person's answer dominates. Porting `would_prompt` (rule parsing, read-only segments) is the next candidate if default-mode workers become common. |
| `hook-notify Notification` (async) | Idle prompts and permission dialogs: about 100–300 | 60.0 | Keep. It runs async, so it adds no turn latency. It moves tabs (cmux, herdr) and records waits through `waittab`. |
| `hook-notify PermissionRequest` (sync) | Each permission dialog: about 35 (250 guard prompts a week) | 61.7 | Keep. It fires before a dialog that waits for a person. It writes `remote_ask` and uses the danger classifier. |
| `hook-notify StopFailure` | Turns that end in an API error: a few | 60.1 | Keep. Rare. |
| `hook` Claude SessionStart (delegated by `stoner-hook`) | Session start, resume, clear or compact: about 40–80 | 67.4 | Keep. Python records the agent PID with its start identity and claims lease-failover replacements. Low frequency. |
| `hook` dispatcher UserPromptSubmit (delegated) | Each dispatcher turn: about 100–200 | 71.1 | Keep. `guard.record_prompt` stores the terminal prompt after `runask.mask` secret redaction, and `guard.on_prompt` clears relay marks. A redaction mismatch would leak secrets into other sessions' context. The cost is under 1% of a dispatcher turn. |
| Codex Stop that ends with a question (Python follow-up) | Codex turns ending in a question: under 10 (44 Codex sessions a week) | 56.2 | Keep. Question forwarding and deduplication. The turn boundary is already recorded in Rust. |
| `status` (full report) | Dispatcher reports and user requests: about 20–50 | 360.0 | Keep. On demand, not per turn. It assembles the task board, assignments, waits and approvals. `status --board` without those features is already Rust (3.3 ms). |
| `who`, `lanes` | On demand: about 10–30 | 215.3, 198.0 | Keep. On demand. Both read live process and terminal state through the Python lane model, which already calls `stoner-procs`. |
| `task`, `log`, `query` | On demand: about 20–60 | 109.8, 107.2, 107.2 | Keep. About 100 ms is Python startup. They are not per turn. |
| MCP tools other than send, inbox, ack, memo, memos, memo_edit, memo_done and the simple board | On demand from agents | About 70 per call (one Python child per request, measured with `14efd46`) | Keep. They are on-demand reads and policy calls. The common messaging tools are already in the resident Rust server (under 1 ms). |
| Listener management round | Every 3 s, resident | 9.75 (install-size DB, after #303) | Keep. 4.3 ms is the Rust `stoner-procs` child. Routing is about 0.15 ms per message (see "Listener loop" above). |
| Watchdog round (launchd) | Every 60 s: 1,440 | Not timed. A round touches the channel and terminals, so the isolated fixture cannot run it without real credentials. | Keep. Once a minute is well below the per-turn bar. A round's work (cmux, herdr, channel alerts, dispatcher replacement) is Python policy. |
| Reminders sync (launchd) | Every 5 min and on memo changes | Not timed (osascript) | Keep. Dominated by AppleScript. |

Rows marked Keep miss the porting bar of roughly p50 above 10 ms on a path that runs every turn or every few seconds, or they put security parity at risk. Only `hook-decide` met the bar.

### `stoner-decide`

Claude workers that Stoner launches carry `STONER_HOOK_DECIDE=1`. That makes the PreToolUse `hook-decide` entry run for every Bash, Edit, Write, MultiEdit, NotebookEdit, WebFetch and MCP call. Until now that started Python each time, about 110 ms of wall and CPU time, and almost every call ended without a decision. `stoner-decide` checks the cases where `hookdecide.handle` must return no decision, using only the input and two file checks:

- The event is not PreToolUse, the session is missing or empty, the agent is not Claude, or the payload is not an object.
- `permission_mode` is set to something other than `default` or `acceptEdits`, matching Python's `payload.get("permission_mode") or "default"`.
- The tool name is not one it waits on (`str(tool_name or "")` semantics).
- `available()` is false: the listener's key is missing, not owned by the user, group- or world-readable, or shorter than 32 bytes, or the socket does not exist.

In all of these cases it exits without output. In every other case, including malformed JSON, which Python records as an incident, it writes the input to an unlinked temporary file on stdin and `exec`s `python -m stoner.entry hook-decide`. Because it uses `exec`, the PID stays the same, and Claude's SIGTERM or SIGHUP on Esc still reaches `hookdecide`'s cleanup. `STONER_HOOK_DECIDE` other than `1` and `STONER_NO_RECORD` exit before reading input, as in Python.

`hooks_install` points `hook-decide` at `stoner-decide` with the same `[ -x rust ] && exec rust || exec stoner …` fallback as the other hooks, so an install without the binary keeps working.

Equivalence: `tests/test_native_decide.py` runs 23 payloads, with and without a listener key and socket (46 cases). For each case it compares stdout, exit status and every file left in the data directory (DB, incident and hook-error logs). There are no differences. It also checks which cases reach Python. Separate tests cover the marker and `STONER_NO_RECORD` exits, argument errors, and the `exec` (same PID).

### Replaces #302 and #303

This branch contains every commit of #302 (`perf/rust-runtime-932`, 073966c) and of #303 (`perf/rust-runtime-listen`, 155e584), rebased onto it. The only conflict was the closing paragraph of this document. It adds `stoner-decide`, this survey and a test fix (`test_shared_text` did not count `cli.*` text IDs, which failed on both earlier branches). Both earlier PRs can be closed in favour of this one.

### Installed state at the time of measurement

`stoner doctor` on the author's machine reported the Rust hook, MCP and scanner binaries as missing (`brew reinstall bitg4after/tap/stoner`), and Claude's PreToolUse hook as unregistered. All installed hooks therefore ran the Python fallback. That install was not changed in this pass. None of the gains above apply until the binaries are installed and `stoner setup` re-registers the hooks.
