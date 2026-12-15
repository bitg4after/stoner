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
