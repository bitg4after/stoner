"""M2b: managed Codex approval producer and offer/answer/expiry ordering (docs/design/m2.md).

Regression tests pin what the managed Codex bridge (`stoner codex-telegram`, codex_telegram.Approvals) does today:
which answer reaches the App Server, in which order the Telegram card is edited, and that nothing it does reads the
store. Strict xfail tests record the M2b contract: a redacted event producer in codex_telegram. On offer (card
posted), verified answer, expiry, Codex-side resolution and disconnect, `Approvals` calls `publish(event)` with one
transition of source kind `codex`, keyed to producer instance + thread + turn + request ID. `approval.record(conn,
event)` writes it into the M2a ledger, idempotent per `event_id`. `_run_process` wires the publisher to the store.
(Implemented in the M2b PR; the former strict xfail tests now pass with their assertions unchanged.)

Decisions these tests fix (recommended options from the design):
- `self.pending` stays authoritative. The producer publishes after the source acted: a decision is published only
  after the answer reached the App Server and before the card shows it. Expiry is published after the refusal.
- Out-of-scope or undeliverable requests (auto-declined, no card) and Codex questions are not approvals and publish
  nothing (M2a leaves AskUserQuestion choices out the same way). This is stoner's own refusal, not a runtime
  classifier denial (decision 2: advisory display); adding auto-declines as advisory items later means changing
  test_requests_without_a_card_and_questions_publish_nothing.
- Event times (shown_at, expires_at, decided_at) are wall-clock, independent of the bridge's monotonic deadline.
- Orphaned presentations reconcile by evidence: open card at disconnect → expired (no answer was ever sent);
  approved but no command result at disconnect → execution-unknown; declined stays declined; resolved in Codex while still open (decided
  elsewhere) → execution-unknown; a presented row past its deadline (producer killed) → expired by `approval.sync`,
  marked as a sync catch-up.
- The ledger never holds the callback nonce or the command text, and no ledger row authorizes anything.
- Publishing is a shadow write: a failing publisher never blocks the answer to Codex.

M2c (inbox switch-over per source) is out of scope; /pending, the run list and the task board stay as they are.
Unmanaged Codex sessions (remote codex-worker status notices) stay out of the ledger (pinned by M2a).
"""
import json
import time

import pytest

from stoner import approval as approval_model
from stoner import codex_telegram, store
from tests.test_codex_telegram import CWD, Bot, approval, question

COMMAND = "ls -la m2b-marker-dir"
USER = "11"


class LoggingBot(Bot):
    """The Telegram fake from test_codex_telegram, recording card posts and edits into a shared log."""

    def __init__(self, log):
        super().__init__()
        self.log = log

    def send_buttons(self, chat, text, buttons, *, plain_text):
        message_id = super().send_buttons(chat, text, buttons, plain_text=plain_text)
        self.log.append(("card", message_id))
        return message_id

    def edit_message(self, chat, message_id, text, *, plain_text):
        super().edit_message(chat, message_id, text, plain_text=plain_text)
        self.log.append(("edit", text.splitlines()[0]))


class Harness:
    """One Approvals bridge with a shared log of App Server frames, card posts/edits and published events."""

    def __init__(self, *, publish=True, failing_publish=False, clock=None):
        self.log, self.sent, self.events = [], [], []
        self.clock = clock if clock is not None else [0]
        self.bot = LoggingBot(self.log)
        kwargs = {}
        if publish:
            kwargs["publish"] = self._fail if failing_publish else self._publish
        self.app = codex_telegram.Approvals(self.bot, USER, CWD, self._send, lambda: self.clock[0], **kwargs)

    def _send(self, frame):
        self.sent.append(frame)
        self.log.append(("send", frame))

    def _publish(self, event):
        self.events.append(event)
        self.log.append(("publish", event["state"]))

    def _fail(self, event):
        raise RuntimeError("ledger unavailable")

    def offer(self, request_id=0, **extra):
        self.app.offer(approval(request_id, **{"command": COMMAND, **extra}), "thread", "turn")

    def states(self):
        return [e["state"] for e in self.events]

    def kinds(self):
        return [entry[0] if entry[0] != "publish" else f"publish:{entry[1]}" for entry in self.log]


def token_of(bot, card=0):
    return bot.cards[card][2][0][0][1].split(":")[1]


def ledger_rows(conn, kind="codex"):
    cur = conn.execute("SELECT * FROM approval WHERE source_kind = ?", (kind,))
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def ledger_states(conn, source_id):
    return [r[0] for r in conn.execute(
        "SELECT t.state FROM approval_transition t JOIN approval a ON a.id = t.approval_id "
        "WHERE a.source_kind = 'codex' AND a.source_id = ? ORDER BY t.rowid", (source_id,))]


# ---------- regression: what the managed bridge does today ----------

def test_click_sends_decision_before_the_card_shows_it():
    h = Harness(publish=False)
    h.offer()
    assert h.app.click(h.bot.callback())
    assert h.kinds() == ["card", "send", "edit"]
    assert h.sent == [{"id": 0, "result": {"decision": "accept"}}]
    assert h.log[-1] == ("edit", "Approval sent · awaiting command result")


def test_expiry_sends_refusal_before_the_card_shows_it():
    h = Harness(publish=False)
    h.offer()
    h.clock[0] = codex_telegram.TTL
    assert not h.app.click(h.bot.callback())  # at the deadline the click is already too late
    h.app.expire()
    assert h.kinds() == ["card", "send", "edit"]
    assert h.sent == [{"id": 0, "result": {"decision": "decline"}}]
    assert h.log[-1] == ("edit", "⌛ Approval expired")
    assert not h.app.click(h.bot.callback())


def test_disconnect_answers_nothing_and_closes_open_cards():
    h = Harness(publish=False)
    h.offer(0, itemId="item-0")
    h.offer(1, itemId="item-1")
    assert h.app.click(h.bot.callback(card=0))
    h.app.close()
    assert h.sent == [{"id": 0, "result": {"decision": "accept"}}]
    assert [e for e in h.log if e[0] == "edit"][-2:] == [
        ("edit", "Request closed"), ("edit", "Final command result unavailable")]


def test_forged_codex_ledger_row_neither_answers_nor_blocks_a_request():
    """The bridge never reads the store: a forged 'approved' codex row does not let a wrong click through, does not
    answer the request and does not stop the refusal at expiry."""
    conn = store.connect()
    with conn:
        conn.execute("INSERT INTO approval (source_kind, source_id, subject, state, decided_at, actor_ref) "
                     "VALUES ('codex', 'forged:thread:turn:0', 'command', 'approved', 1, 'telegram:11')")
    h = Harness(publish=False)
    h.offer()
    from dataclasses import replace
    assert not h.app.click(replace(h.bot.callback(), author_id="90"))
    assert h.sent == []
    h.clock[0] = codex_telegram.TTL + 1
    h.app.expire()
    assert h.sent == [{"id": 0, "result": {"decision": "decline"}}]
    conn.close()


# ---------- M2b: offer / answer / expiry ordering ----------

def test_offer_publishes_presented_after_the_card_is_posted():
    h = Harness()
    h.offer()
    assert h.kinds() == ["card", "publish:presented"]
    (event,) = h.events
    assert event["source_kind"] == "codex" and event["state"] == "presented"
    # keyed to producer instance + thread + turn + request; never the callback nonce
    assert isinstance(h.app.instance, str) and h.app.instance
    for part in (h.app.instance, "thread", "turn", "0"):
        assert part in event["source_id"]
    assert token_of(h.bot) not in json.dumps(event)
    assert COMMAND not in json.dumps(event)  # redacted subject and a target digest only
    assert event["event_id"]
    assert event["subject"] and event["scope"]  # a short redacted subject and a target digest
    assert event["expires_at"] - event["shown_at"] == pytest.approx(codex_telegram.TTL, abs=1)


def test_event_times_are_wall_clock_and_a_fresh_card_survives_sync():
    """The card deadline runs on the bridge's monotonic clock (here 0), but the ledger is compared with wall time:
    shown_at/expires_at must be wall-clock, or a production sync would expire a card that can still be clicked."""
    h = Harness()
    h.offer()
    (event,) = h.events
    now = time.time()
    assert event["shown_at"] == pytest.approx(now, abs=60)
    assert event["expires_at"] == pytest.approx(now + codex_telegram.TTL, abs=60)
    conn = store.connect()
    with conn:
        approval_model.record(conn, event)
        approval_model.sync(conn, time.time())
    assert ledger_rows(conn)[0]["state"] == "presented"
    assert approval_model.caught_by_sync(conn) == []
    assert approval_model.mismatches(conn) == []  # an open codex item is not drift either
    assert h.app.click(h.bot.callback())  # and the card is still live at the source
    conn.close()


@pytest.mark.parametrize("choice, decision, state", [(0, "accept", "approved"), (1, "decline", "declined")])
def test_verified_click_publishes_decision_after_the_answer_and_before_the_card_shows_it(choice, decision, state):
    h = Harness()
    h.offer()
    assert h.app.click(h.bot.callback(choice=choice))
    assert h.kinds() == ["card", "publish:presented", "send", f"publish:{state}", "edit"]
    assert h.sent == [{"id": 0, "result": {"decision": decision}}]
    decided = h.events[-1]
    assert decided["source_id"] == h.events[0]["source_id"]
    assert decided["actor_ref"] == f"telegram:{USER}"
    assert decided["receipt_ref"] == h.bot.cards[0][0] + ":1"  # the verified card's message ID
    assert decided["decided_at"] is not None
    assert decided["event_id"] != h.events[0]["event_id"]


@pytest.mark.parametrize("change", [
    {"private": False}, {"author_id": "90"}, {"thread_ref": "90"}, {"reply_to_ext": "11:90"},
    {"reply_text": "changed"}, {"markup": "[]"}, {"reply_by_bot": False}, {"callback_id": None},
])
def test_rejected_clicks_publish_nothing_beyond_the_offer(change):
    from dataclasses import replace
    h = Harness()
    h.offer()
    assert not h.app.click(replace(h.bot.callback(), **change))
    assert h.states() == ["presented"] and h.sent == []


def test_replayed_click_publishes_one_decision():
    h = Harness()
    h.offer()
    click = h.bot.callback()
    assert h.app.click(click)
    assert not h.app.click(click)
    assert h.states() == ["presented", "approved"]


def test_expiry_publishes_expired_after_the_refusal_and_a_late_click_adds_nothing():
    h = Harness()
    h.offer()
    h.clock[0] = codex_telegram.TTL
    assert not h.app.click(h.bot.callback())  # click/expiry race at the deadline: expiry wins
    h.app.expire()
    assert h.kinds() == ["card", "publish:presented", "send", "publish:expired", "edit"]
    assert not h.app.click(h.bot.callback())
    h.app.expire()
    assert h.states() == ["presented", "expired"]
    assert h.events[-1]["actor_ref"] is None  # nobody decided


def test_codex_side_resolution_of_an_open_card_is_execution_unknown():
    """Resolved in Codex while the card is still open: decided elsewhere, outcome not observed. A resolution after
    our own answer adds nothing."""
    h = Harness()
    h.offer(0, itemId="item-0")
    h.offer(1, itemId="item-1")
    h.app.resolved(0)
    assert h.app.click(h.bot.callback(card=1))
    h.app.resolved(1)
    by_id = {}
    for e in h.events:
        by_id.setdefault(e["source_id"], []).append(e["state"])
    assert sorted(by_id.values()) == [["presented", "approved"], ["presented", "execution-unknown"]]
    assert not h.app.click(h.bot.callback(card=0))


def test_disconnect_reconciles_each_card_by_evidence():
    """Open card → expired (no answer was sent). Approved, command finished → stays approved (the receipt is not an
    approval state). Approved, no command result → execution-unknown. Declined, no command result → stays declined
    (nothing ran, so there is no execution to be unknown about)."""
    h = Harness()
    for request_id in range(4):
        h.offer(request_id, itemId=f"item-{request_id}")
    assert h.app.click(h.bot.callback(card=0))
    assert h.app.click(h.bot.callback(card=1))
    assert h.app.click(h.bot.callback(card=3, choice=1))
    h.app.command_finished("item-0", "completed")
    h.app.close()
    final = {}
    for e in h.events:
        final[e["source_id"]] = e["state"]
    ids = [e["source_id"] for e in h.events if e["state"] == "presented"]
    assert [final[i] for i in ids] == ["approved", "execution-unknown", "expired", "declined"]
    assert h.sent == [{"id": 0, "result": {"decision": "accept"}}, {"id": 1, "result": {"decision": "accept"}},
                      {"id": 3, "result": {"decision": "decline"}}]


def test_requests_without_a_card_and_questions_publish_nothing():
    h = Harness()
    h.offer(0, environmentId="remote")  # out of scope: auto-declined, no card
    h.bot.fail = True
    h.offer(1)  # undeliverable: auto-declined
    h.bot.fail = False
    h.offer(1)  # duplicate request ID: ignored
    h.app.offer_question(question(), "thread", "turn")
    assert h.app.click(h.bot.callback(card=0))
    assert h.app.instance  # the producer exists; it just has nothing to publish
    assert h.events == []
    assert [f["id"] for f in h.sent] == [0, 1, 42]


def test_source_ids_are_unique_per_producer_instance():
    """A replacement connection reuses App Server request IDs; its items must not merge with the previous one's."""
    first, second = Harness(), Harness()
    first.offer(0)
    second.offer(0)
    assert first.app.instance != second.app.instance
    assert first.events[0]["source_id"] != second.events[0]["source_id"]
    assert not second.app.click(first.bot.callback())


def test_failing_publisher_never_blocks_the_answer_to_codex():
    h = Harness(failing_publish=True)
    h.offer(0)
    h.offer(1)
    assert h.app.click(h.bot.callback(card=0))
    h.clock[0] = codex_telegram.TTL + 1
    h.app.expire()
    h.app.close()
    assert h.sent == [{"id": 0, "result": {"decision": "accept"}}, {"id": 1, "result": {"decision": "decline"}}]
    assert h.app.instance


# ---------- M2b: the ledger side ----------

def produced(click=True):
    """Events the producer emits for one offered card, optionally approved."""
    h = Harness()
    h.offer()
    if click:
        h.app.click(h.bot.callback())
    return h, h.events


def test_record_writes_codex_items_idempotently_without_secrets():
    h, events = produced()
    conn = store.connect()
    with conn:
        assert [approval_model.record(conn, e) for e in events] == [True, True]
        assert [approval_model.record(conn, e) for e in events] == [False, False]  # duplicate events
    (row,) = ledger_rows(conn)
    assert row["source_id"] == events[0]["source_id"] and row["state"] == "approved"
    assert row["actor_ref"] == f"telegram:{USER}" and row["receipt_ref"] == events[-1]["receipt_ref"]
    assert ledger_states(conn, row["source_id"]) == ["presented", "approved"]
    dump = "\n".join(conn.iterdump())
    assert COMMAND not in dump and token_of(h.bot) not in dump
    assert approval_model.CODEX == "codex"
    conn.close()


def test_late_presented_event_does_not_reopen_a_decided_item():
    _, events = produced()
    conn = store.connect()
    with conn:
        approval_model.record(conn, events[1])  # the decision arrives first
        approval_model.record(conn, events[0])
    (row,) = ledger_rows(conn)
    assert row["state"] == "approved"
    conn.close()


def test_shadow_comparison_and_sync_leave_decided_codex_items_alone():
    """Codex items have no legacy table to compare with: they are not drift, and sync never rewrites them."""
    _, events = produced()
    conn = store.connect()
    with conn:
        for e in events:
            approval_model.record(conn, e)
    before = ledger_rows(conn)
    assert approval_model.mismatches(conn) == []
    with conn:
        approval_model.sync(conn, time.time() + 3600)
    assert ledger_rows(conn) == before and approval_model.caught_by_sync(conn) == []
    conn.close()


def test_sync_expires_orphaned_presentations_only_after_their_deadline():
    """A producer killed without close() leaves a presented row. Past its deadline no answer can arrive: sync marks
    it expired as a visible catch-up. Before the deadline it stays presented."""
    _, events = produced(click=False)
    (offer,) = events
    conn = store.connect()
    with conn:
        approval_model.record(conn, offer)
        approval_model.sync(conn, offer["expires_at"] - 1)
    assert ledger_rows(conn)[0]["state"] == "presented"
    with conn:
        approval_model.sync(conn, offer["expires_at"] + 1)
    assert ledger_rows(conn)[0]["state"] == "expired"
    assert [(c["source_kind"], c["source_id"], c["state"]) for c in approval_model.caught_by_sync(conn)] == [
        ("codex", offer["source_id"], "expired")]
    conn.close()


def test_managed_turn_records_its_decision_in_the_ledger(tmp_path, monkeypatch, capsys):
    """End to end: `_run_process` wires the producer to the store; `stoner approval --json` then lists the item."""
    import sys

    from stoner import cli
    from tests.test_codex_telegram import test_private_stdio_process_routes_a_mock_telegram_click as stdio

    stdio(tmp_path, capsys)  # the existing mock App Server + Telegram decline flow
    conn = store.connect()
    (row,) = ledger_rows(conn)
    assert row["state"] == "declined" and row["actor_ref"] == f"telegram:{USER}"
    assert ledger_states(conn, row["source_id"]) == ["presented", "declined"]
    conn.close()
    monkeypatch.setattr(sys, "argv", ["stoner", "approval", "--json"])
    cli.main()
    out = json.loads(capsys.readouterr().out)
    assert [(i["source_kind"], i["state"]) for i in out["items"]] == [("codex", "declined")]
    assert out["mismatches"] == []


# ---------- M2b follow-up: ledger hardening ----------

LEDGER_NOTE = "Approval ledger write failed"


def bridge(publish, *, note=None, scope_key=None, clock=None):
    bot, sent, clock = Bot(), [], clock if clock is not None else [0]
    app = codex_telegram.Approvals(bot, USER, CWD, sent.append, lambda: clock[0],
                                   note=note or (lambda _: None), publish=publish, scope_key=scope_key)
    return app, bot, sent, clock


def test_ledger_failures_note_once_per_bridge():
    """Every publish fails (offer ×2, click, expiry, disconnect): the operator is told once, Codex gets every answer."""
    notes = []

    def fail(event):
        raise RuntimeError("ledger unavailable")

    app, bot, sent, clock = bridge(fail, note=notes.append)
    app.offer(approval(0, command=COMMAND, itemId="item-0"), "thread", "turn")
    app.offer(approval(1, command=COMMAND, itemId="item-1"), "thread", "turn")
    assert app.click(bot.callback(card=0))
    clock[0] = codex_telegram.TTL + 1
    app.expire()
    app.close()
    assert sent == [{"id": 0, "result": {"decision": "accept"}}, {"id": 1, "result": {"decision": "decline"}}]
    assert sum(LEDGER_NOTE in n for n in notes) == 1
    # a new bridge (next managed turn) tells the operator again
    later = []
    app2, *_ = bridge(fail, note=later.append)
    app2.offer(approval(0, command=COMMAND), "thread", "turn")
    assert sum(LEDGER_NOTE in n for n in later) == 1


def test_scope_digest_is_keyed_and_never_the_plain_hash():
    """A plain sha256 of a short command is recoverable by hashing guesses; the scope is an HMAC under a key."""
    import hashlib

    def scope(key):
        events = []
        app, *_ = bridge(events.append, scope_key=key)
        app.offer(approval(0, command="ls build"), "thread", "turn")
        return events[0]["scope"]

    key = b"k" * 32
    assert scope(key) == scope(key)  # the same target groups under one install's key
    assert scope(key) != scope(b"j" * 32)
    assert scope(None) != scope(None)  # no install key: a per-connection key, still unguessable
    assert scope(None).startswith("hmac-sha256-ephemeral:")  # and marked so nothing groups it with install digests
    plain = hashlib.sha256(f"{CWD}\0ls build".encode()).hexdigest()
    assert plain not in scope(key) and scope(key).startswith("hmac-sha256:")
    assert scope(key) == approval_model.scope_digest(key, CWD, "ls build")


def test_install_scope_key_is_created_once_and_kept_out_of_the_ledger(tmp_path, capsys):
    conn = store.connect()
    with conn:
        key = approval_model.scope_key(conn)
    conn.close()
    conn = store.connect()
    with conn:
        assert approval_model.scope_key(conn) == key and len(key) == 32
    conn.close()
    from tests.test_codex_telegram import test_private_stdio_process_routes_a_mock_telegram_click as stdio
    stdio(tmp_path, capsys)  # _run_process loads the install key for its bridge
    conn = store.connect()
    (row,) = ledger_rows(conn)
    assert row["scope"] == approval_model.scope_digest(key, str(tmp_path.resolve()), "/usr/bin/true")
    ledger = "\n".join(line for line in conn.iterdump() if line.startswith('INSERT INTO "approval'))
    assert ledger
    assert key.hex() not in ledger
    conn.close()


def test_locked_store_skips_the_ledger_write_quickly():
    """Another writer holds the DB: each ledger write gives up after LEDGER_TIMEOUT instead of the 3 s default,
    the answer and card edit go ahead, and the operator is told once."""
    holder = store.connect()
    holder.execute("BEGIN IMMEDIATE")
    notes = []
    try:
        app, bot, sent, _ = bridge(codex_telegram.record_event, note=notes.append)
        started = time.monotonic()
        app.offer(approval(0, command=COMMAND), "thread", "turn")
        assert app.click(bot.callback())
        elapsed = time.monotonic() - started
    finally:
        holder.rollback()
        holder.close()
    assert sent == [{"id": 0, "result": {"decision": "accept"}}]
    assert bot.edits and bot.edits[-1][2].startswith("Approval sent")
    assert elapsed < 4 * codex_telegram.LEDGER_TIMEOUT + 0.5  # two writes; the default timeout would take ≥ 6 s
    assert sum(LEDGER_NOTE in n for n in notes) == 1
    assert [e["state"] for e in app.backlog] == ["presented", "approved"]  # queued for the next chance, in order


@pytest.mark.parametrize("choice, state", [(0, "approved"), (1, "declined")])
def test_decision_made_while_locked_is_written_at_the_next_event_and_never_expires(choice, state):
    """The DB is locked while the card is shown and decided. The next event (another card) writes the queue in
    order, so the item ends as the decision, and a later sync past the deadline does not turn it into expired."""
    holder = store.connect()
    holder.execute("BEGIN IMMEDIATE")
    try:
        app, bot, sent, _ = bridge(codex_telegram.record_event)
        app.offer(approval(0, command=COMMAND, itemId="item-0"), "thread", "turn")
        assert app.click(bot.callback(choice=choice))
    finally:
        holder.rollback()
        holder.close()
    app.offer(approval(1, command=COMMAND, itemId="item-1"), "thread", "turn")
    assert app.backlog == []
    conn = store.connect()
    first = f"{app.instance}:thread:turn:0"
    assert ledger_states(conn, first) == ["presented", state]
    with conn:
        approval_model.sync(conn, time.time() + codex_telegram.TTL + 60)
    assert {r["source_id"]: r["state"] for r in ledger_rows(conn)}[first] == state
    assert [c["source_id"] for c in approval_model.caught_by_sync(conn)] == [f"{app.instance}:thread:turn:1"]
    conn.close()
    assert app.ledger_stats == {"events": 3, "deferred": 2, "failed_writes": 2, "dropped": 0}


def test_close_drains_the_queue_and_records_the_counts_for_health():
    """Still queued at the end of the turn: close() writes it with the longer final wait, and the turn's
    counts go to an M6 observation (the codex missing-event rate for M2c)."""
    from stoner import health

    calls = []

    def flaky(event):  # the short-wait publisher stays locked out for the whole turn
        calls.append(event["state"])
        raise RuntimeError("database is locked")

    app, bot, sent, _ = bridge(flaky)
    app.publish_final = codex_telegram.record_event_final
    app.offer(approval(0, command=COMMAND, itemId="item-0"), "thread", "turn")
    assert app.click(bot.callback())
    assert [e["state"] for e in app.backlog] == ["presented", "approved"]
    app.close()  # approved without a command result → execution-unknown, then the final drain
    assert app.backlog == [] and calls == ["presented", "presented", "presented"]
    conn = store.connect()
    assert ledger_states(conn, f"{app.instance}:thread:turn:0") == ["presented", "approved", "execution-unknown"]
    conn.close()
    codex_telegram.record_ledger_health(app)
    conn = store.connect()
    rows = [json.loads(p) for (p,) in conn.execute("SELECT payload FROM event_log WHERE kind = ?",
                                                   (health.APPROVAL_LEDGER_WRITE,))]
    conn.close()
    assert rows == [{"id": app.instance, "producer": "codex", "events": 3, "deferred": 3, "failed_writes": 3,
                     "dropped": 0}]


def test_events_still_queued_at_close_count_as_dropped():
    def fail(event):
        raise RuntimeError("database is locked")

    app, bot, *_ = bridge(fail)
    app.offer(approval(0, command=COMMAND), "thread", "turn")
    app.close()  # open card → expired, both events fail
    assert app.backlog == []
    assert app.ledger_stats == {"events": 2, "deferred": 2, "failed_writes": 3, "dropped": 2}
