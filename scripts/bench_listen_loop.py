#!/usr/bin/env python3
"""Time the listener's own work: routing received messages and one management round, stage by stage.

Runs in a fresh temporary HOME/STONER_HOME/STONER_DB and never opens the real Stoner database. --scale fills the
database with as many rows as a long-running install has (about 10.6k messages, 1.1k sessions; the counts and the
state mix come from `stoner query`), because the management queries read the message table every 3 seconds.
Process checks use real processes; point --native-dir at a built stoner-procs to time what an install runs:

    python scripts/bench_listen_loop.py --scale --rounds 30 --native-dir native/target/release
"""

import argparse
import os
import random
import statistics
import sys
import tempfile
import time
import uuid
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="listenbench-")
os.environ.update(HOME=HOME, STONER_HOME=f"{HOME}/app", STONER_DB=f"{HOME}/app/data/db.sqlite", STONER_LANG="ko")

from stoner import agents, hook, ingress, scanner, store  # noqa: E402
from stoner.channels import Inbound  # noqa: E402

DISPATCHER = "d" * 8 + "-0000-4000-8000-" + "0" * 12
QUIET = lambda *_: None  # noqa: E731

# message rows by (kind, state, to_type), as `stoner query` reported them on a long-running install
MESSAGE_MIX = [("event", "open", "session", 2766), ("reply", "open", "session", 2428),
               ("handoff", "completed", "session", 2236), ("reply", "open", "channel", 1910),
               ("event", "open", "channel", 738), ("handoff", "accepted", "session", 231),
               ("handoff", "submitted", "session", 201), ("handoff", "declined", "session", 63),
               ("handoff", "working", "session", 39), ("handoff", "failed", "session", 26)]


class Channel:
    name = "telegram"

    def __init__(self):
        self.queue, self.sent, self._next = [], [], 900

    def receive(self, cursor, timeout):
        items, self.queue = self.queue, []
        return items, str(int(cursor or 0) + len(items))

    def reply(self, thread_ref, text, reply_to_ext, footer=None, files=()):
        self.sent.append(text)
        self._next += 1
        return f"{thread_ref}:{self._next}"


def fill(conn, now):
    rnd = random.Random(7)
    sids = [str(uuid.UUID(int=rnd.getrandbits(128))) for _ in range(1098)]
    conn.executemany(
        "INSERT INTO agent_session(session_id, agent, start_cwd, pid, started_at, last_seen_at, ended_at) "
        "VALUES (?,?,?,?,?,?,?)",
        [(s, "claude" if i % 3 else "codex", "/tmp/w", 0 if i < 78 else None, now - 40 * 86400,
          now - rnd.uniform(0, 86400), None if i < 78 else now - rnd.uniform(3600, 30 * 86400))
         for i, s in enumerate(sids)])
    msgs, dels, outs = [], [], []
    for kind, state, to_type, n in MESSAGE_MIX:
        for _ in range(n):
            mid = uuid.UUID(int=rnd.getrandbits(128)).hex[:8]
            to = "telegram" if to_type == "channel" else rnd.choice(sids)
            at = now - rnd.uniform(60, 30 * 86400)
            msgs.append((mid, kind, rnd.choice(sids), to_type, to, "s", "body " * 20, state, at))
            if to_type == "session":
                dels.append((mid, to, "hook", "delivered", at + 1))
            else:
                outs.append((mid, "telegram", "55", f"55:{len(outs)}", "sent", 1, at + 1))
    conn.executemany("INSERT OR IGNORE INTO message(id, kind, sender, to_type, to_value, subject, body, state, "
                     "created_at) VALUES (?,?,?,?,?,?,?,?,?)", msgs)
    conn.executemany("INSERT OR IGNORE INTO delivery(message_id, session_id, adapter, status, delivered_at) "
                     "VALUES (?,?,?,?,?)", dels)
    conn.executemany("INSERT OR IGNORE INTO outbound(message_id, channel, thread_ref, external_id, status, attempts, "
                     "updated_at) VALUES (?,?,?,?,?,?,?)", outs)
    conn.executemany("INSERT INTO spawned_work(session_id, spawned_at, closed_at, title, engine, cwd) "
                     "VALUES (?,?,?,?,?,?)",
                     [(s, now - 3600, None if i < 295 else now - 100, "w", "claude", "/tmp/w")
                      for i, s in enumerate(sids[:597])])
    conn.commit()


def ms(fn):
    start = time.perf_counter()
    fn()
    return (time.perf_counter() - start) * 1000


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=30)
    parser.add_argument("--scale", action="store_true", help="fill the database to a long-running install's size")
    parser.add_argument("--native-dir", help="folder with a built stoner-procs (default: the installed one)")
    args = parser.parse_args()
    if args.native_dir:
        native = Path(args.native_dir).resolve()
        scanner.bin_dir = lambda: native
    hook.agent_pid = lambda agent: None
    conn = store.connect()
    with conn:
        store.set_setting(conn, "telegram_allowed_users", "111")
    hook.handle("claude", {"session_id": DISPATCHER, "hook_event_name": "SessionStart", "cwd": HOME}, time.time())
    with conn:
        ingress.assign(conn, DISPATCHER, time.time())
    if args.scale:
        fill(conn, time.time())
    ch = Channel()
    counter = [0]

    def receive(text):
        counter[0] += 1
        ch.queue.append(Inbound("telegram", f"55:{counter[0]}", "55", "111", "me", text, None, False, True))
        ingress.step(conn, ch, 0, log=QUIET)

    print(f"database: {'long-running install size' if args.scale else 'empty'}; rounds: {args.rounds}")
    for text in ("배포 상태 확인해줘", "/memo 메모 하나"):
        times = [ms(lambda: receive(text)) for _ in range(args.rounds + 5)][5:]
        print(f"receive {text!r}: p50 {statistics.median(times):.2f} ms")
    state = ingress.ManageState()
    stages = [("manage", lambda now, live: ingress.manage(conn, ch, now, state, live=live, log=QUIET)),
              ("settings_watch", lambda now, live: ingress.settings_watch(conn, ch, state, log=QUIET))]
    for fn in (ingress.watch, ingress.account_watch, ingress.remote_flush):
        stages.append((fn.__name__, lambda now, live, fn=fn: fn(conn, ch, now, live=live, log=QUIET)))
    for fn in (ingress.run_flush, ingress.flush_outbound, ingress.flush_peer, ingress.flush_net,
               ingress.sync_reactions, ingress.rotate_token, ingress.bug_flush):
        stages.append((fn.__name__, lambda now, live, fn=fn: fn(conn, ch, now, log=QUIET)))
    times = {name: [] for name, _ in stages}
    totals = []
    for _ in range(args.rounds + 2):
        live = agents.LiveSessionSnapshot()
        start = time.perf_counter()
        for name, fn in stages:
            times[name].append(ms(lambda: fn(time.time(), live)))
        totals.append((time.perf_counter() - start) * 1000)
    for name, xs in times.items():
        print(f"  {name}: p50 {statistics.median(xs[2:]):.2f} ms")
    print(f"management round: p50 {statistics.median(totals[2:]):.2f} ms")
    return 0


if __name__ == "__main__":
    sys.exit(main())
