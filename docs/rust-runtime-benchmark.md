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

## One-shot dashboard renderer

The opt-in `stoner-cli top --once` gets the existing dashboard frame from Python and renders it in Rust. Python still reads SQLite, classifies tasks and sessions, and supplies localized titles and rows. Rust draws the section dividers and continuation rows and clips lines to the requested terminal width. The frame identifies wide characters using the running Python Unicode database, so Rust uses the same width rules for Korean, fullwidth and combining characters. The default web dashboard and interactive `top --tui` still use Python.

```sh
python scripts/bench_runtime.py --top-only --rounds 60 --native-dir native/target/release \
  --profile-dir /tmp/stoner-top-profiles
```

macOS arm64, Python 3.12.6, 60 fresh processes per path, 90 columns. The temporary fixture held 12 tasks, 10 memos, 15 events and 50 messages. All three visible dashboard paths used the same database and frame builder.

| Path | p50 ms | p95 ms | CPU p50 ms | Peak RSS MiB |
| --- | ---: | ---: | ---: | ---: |
| Normal Python CLI | 113.47 | 119.07 | 110.59 | 37.86 |
| Direct Python frame and render | 89.05 | 93.76 | 86.05 | 33.33 |
| Python frame and JSON output only | 90.57 | 97.77 | 87.54 | 33.55 |
| Python frame and Rust render | 94.80 | 98.94 | 91.84 | 33.38 |

The experimental command returns a screen 18.67 ms sooner at p50 than the normal CLI. Calling the same Python frame and renderer directly is another 5.75 ms faster than the experiment. Under cProfile the normal CLI spent about 119 ms importing `stoner.cli` and 1 ms rendering text. These measurements put most of the startup cost before terminal rendering. For a fully native dashboard comparison, the next useful milestone is a Rust data projection for tasks, sessions, worktrees and the event feed, before porting the interactive terminal or web surfaces.

## Native core dashboard comparison

`stoner-cli top --once --native-core` opens the initialized Stoner SQLite database read-only, classifies and renders four sections in Rust, and exits. It displays the task board, live sessions by recorded PID, worktrees and recent events. It covers regular task states, ended and idle sessions, pending questions, linked replies and task completion recovered from a handoff ACK. This prototype excludes Claude/Codex live-session discovery, the other dashboard sections, the interactive TUI, and the web interface. It exits with an error for live Claude/Codex rows that would require their engine-specific identity checks. Display-width parity was tested with Python 3.12 and Unicode 15 data.

```sh
python scripts/bench_runtime.py --top-core --rounds 100 --native-dir native/target/release
```

The comparison uses the same initialized database, four sections, 90-column viewport, and recorded-PID liveness model in both programs. The fixture has 27 tasks, 8 sessions and worktrees, 8 pull requests, and 15 events. It includes running, waiting, idle, ended and completed cases. The script first compares the complete rendered output byte for byte. It points `STONER_PYTHON` at a nonexistent path for the Rust invocation and measures each path 100 times as a fresh process. The Python reference calls the existing section builders directly without the general CLI parser. Engine-specific process discovery is excluded from both paths, and these timings apply to the four sections measured.

macOS arm64, Python 3.12.6, 100 invocations per implementation after three warm-ups.

| Four core sections | Startup p50 ms | Startup p95 ms | CPU p50 ms | Peak RSS MiB |
| --- | ---: | ---: | ---: | ---: |
| Python direct projection and render | 82.87 | 86.02 | 79.89 | 30.63 |
| Native Rust projection and render | 4.04 | 4.56 | 3.15 | 4.19 |

Median startup was 20.5× faster with Rust for this matched scope. The earlier comparison kept Python in the Rust path for database reads and classification. This measurement includes those steps in Rust and excludes the Python process entirely.
