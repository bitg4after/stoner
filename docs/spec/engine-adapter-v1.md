# Engine adapter contract v1 (`stoner-engine/1`)

Design: `docs/design/l4.md`. Code: `src/stoner/engine_contract.py`. Fixtures: `tests/fixtures/engine_contract_v1.json`. Conformance tests: `tests/test_engine_contract.py`.

Status: in-process. Wired into `adapters.push` per transport (`codex-queue`, `cmux-message`, `herdr-prompt`) only when that transport's setting is an approved `on`. All are off by default, and off leaves the legacy path unchanged (`docs/design/l4.md` "Activation"). The Claude hooks are only shadowed by `shadow_wake`, which resolves the transport and renders the notice without waking, typing or marking anything delivered.

## Operations

| Operation | Direction | Required M8 capability | Ref |
|---|---|---|---|
| `wake` | core → adapter | `wake@idle` | `{"messages": [message IDs]}` |
| `ask` | core → adapter | `ask.present` | `{"request": request ID}` (already authorized prompt) |
| `resume` | core → adapter | `resume@exited` | `{"checkpoint": checkpoint ID}`; the receipt carries `resulting_session` |
| `report` | adapter → core | `observe.permission` / `observe.question` for those types; none for `progress`, `receipt` | event dict |

## Envelope

`contract`, `request_id`, `operation`, `session` (target session ID), `task` (task ID or null), `epoch` (that task's assignment epoch or null; an epoch without a task is `malformed`), `deadline` (epoch seconds or null), `ref`. No raw command and no credential.

Fields are checked before anything is turned into a string. `request_id` and `session` must be non-empty strings, and `task` and `epoch` integers or null. `deadline` must be a number or null. `ref` must carry the operation's field: a non-empty list of message ID strings for `wake`, or a string for `ask` and `resume`. Anything else is `malformed`, with no call.

## Receipt

`contract`, `adapter`, `operation`, `request_id`, `session`, `task`, `epoch`, `outcome`, `effect`, `error`, `evidence`, `resulting_session`, `late`, `at`.

- `outcome`: `accepted`, `delivered`, `acknowledged`, `unsupported`, `stale_target`, `timeout`, `retryable_failure`, `permanent_failure`.
- `effect`: `none`, `occurred`, `unknown`. Legacy fallback is allowed only for `effect=none` with an allowed reason (`FALLBACK`). These are `unsupported/unsupported_capability`, `retryable_failure/disconnected`, `retryable_failure/adapter_error`, `permanent_failure/adapter_error` and `permanent_failure/route_mismatch`. Contract rejections never fall back: version, format, authentication, session, target or conflict. One caller per request takes the legacy send (`Core.claim_fallback`, recorded in the ledger), across retries and restarts.
- `error`: a fixed code only (`unknown_version`, `malformed`, `unauthenticated`, `undeclared_session`, `stale_target`, `unsupported_capability`, `deadline`, `disconnected`, `adapter_error`, `unknown_request`, `authority_not_accepted`, `not_recipient`, `out_of_order`, `in_flight`, `request_conflict`, `route_mismatch`). Adapter exception text is never kept. `evidence` is scrubbed (`incident.scrub`) and cut to 200 characters.
- `resulting_session`: for `resume`, the session it continued in. If it is not known, it stays null and the outcome is `accepted`.

## Receipt states

| State (`engine_contract.phase`) | Records | Repeat of the same request | Request receipt |
|---|---|---|---|
| none | nothing (including a pre-call rejection or expired deadline) | decide again | `unknown_request` |
| in_flight | reservation `timeout/unknown/in_flight` written before the call | wait (same process) or reconcile | → `acknowledged` |
| unknown | `timeout`, or an error after the call started, with `effect=unknown` | reconcile | → `acknowledged` (`late`) |
| no_effect | `effect=none` | `timeout/none` (reconciled none) retries, others return the record | `out_of_order` |
| occurred | `accepted`, `delivered` | return the record | → `acknowledged` |
| stale | `stale_target` with `effect=occurred` | return the record | `stale_target` |
| acknowledged | final | return the record | return the record |

## Core rules

1. Unknown `contract` → `permanent_failure/unknown_version`, no call.
2. Session not declared by the adapter → `permanent_failure/undeclared_session`. `sessions()` and `declaration()` are read outside every lock. If they raise or return the wrong shape, the result is `permanent_failure/adapter_error` with `effect=none`, and nothing is called.
3. Dedupe key `(adapter identity, operation, request_id)`. Under the key's lock, core decides, writes an `in_flight` reservation to the ledger (`claim`) and registers the request as in flight. It then calls the adapter (the operation or `reconcile`) **outside** the lock. Concurrent sends of one request therefore reach the adapter once. The same holds across connections and restarts with the database ledger, because a second claim fails while the reservation stands. Waiters in the same process wait until their own deadline (or `wait_limit`, 30 s) and then return `timeout/unknown` without recording it. Every exit path wakes them. A receipt reported for an in-flight request, even from inside the adapter's own callback, is recorded at once and wins over the callback's return value. A send of the same request from inside its own callback returns `timeout` with `effect=unknown` instead of waiting. A repeated key returns the recorded receipt and never calls the adapter again. The same key with a different envelope (operation, session, task, epoch or ref) is `permanent_failure/request_conflict`.
4. After an ambiguous record (`effect=unknown`, or a reservation left by a process that stopped), a repeat first uses a late receipt if one arrived, then asks `adapter.reconcile(operation, request_id)`. It may answer a string or `{"effect", "resulting_session"}`. Only `none` retries. `occurred` records `delivered` (`accepted` for a resume whose session is unknown) if the original session, task and epoch are still current. Otherwise it records `stale_target` with `effect=occurred`: the effect is kept, but nothing is retried and nothing falls back. `unknown` keeps the record. If `reconcile` raises, the result is `timeout/adapter_error` with `effect=unknown` and the adapter's text is dropped.
5. Target and epoch come from core (`targets(session, task)`; `targets.for_resume` for `resume`, which also accepts an exited session). The epoch is checked per task, because one session can hold several tasks at different epochs. A session that continued elsewhere or ended, a task whose current assignment is closed or held by another session, or an epoch that is not the task's current one → `stale_target`, no call. A direct result is checked again after the callback, and a confirmed effect on a target that changed meanwhile is recorded as `stale_target` with `effect=occurred`. A late receipt for an old epoch is not recorded.
6. A capability not declared `supported` → `unsupported`, no call. Presentation and observation are separate.
7. Expired `deadline` → `timeout` with `effect=none`, no call, not recorded.
8. Adapter exceptions: `DeadlineExceeded` → `timeout/unknown`; `Disconnected("none")` → `retryable_failure`, `("occurred")` → `delivered`, `("unknown")` → `timeout`; anything else → `permanent_failure/adapter_error` with `effect=unknown`. A return value that is not a dict with a valid outcome is `permanent_failure/malformed` with `effect=unknown`, because the call already started.
8a. `Core.send(..., route={"adapter", "adapter_version"})` names the adapter and version M8 evaluated. If the adapter's declaration at execution differs, the result is `permanent_failure/route_mismatch` and nothing is called. `route["required"]` lists the capabilities approved at submission. Every one must still be `supported`, or the result is `unsupported` and nothing is called. The route is stored with the request.
9. `report` needs the token returned by `Core.register` and a declared, current session. An event with an authority field (`decision`, `approved`, `grant`, `allow`, …) is refused with `authority_not_accepted`: reported status and presented prompts never grant permission.
10. A confirmed wake is written to the mailbox once, with the message IDs of the original request. Confirmation can be an immediate `delivered`, a disconnect after the effect, a reconcile answer of `occurred`, or a receipt after `accepted` or a timeout. If the mailbox write fails, the receipt stays recorded. A repeat of the same request then retries only the write and never calls the adapter again (`Core.unreflected` lists pending writes). The sink re-checks the target inside its write transaction. If the target changed, it writes nothing and the record becomes `stale_target` with `effect=occurred`.
11. A `receipt` report with `message_id` goes to the sink. It is deduplicated by `event_id` (default: session, message ID and state). An event ID is bound to its session, message and state, so a replay returns the recorded result and writes nothing, and the same ID with other content is `request_conflict`. `MailboxSink` writes through `mailbox.mark_delivered` and `mailbox.ack`, so M1b epoch fencing and task updates apply. The event check, the state check, the ACK write and the event record run in one write transaction (`assignment.begin`). If any step fails, nothing is kept. If another connection records the same event first, the result is that recorded receipt and nothing is written. A session is a recipient when the message names it, or for a group address when it has a delivery row. Otherwise the result is `not_recipient`. Handoff state only moves forward (`submitted` → `accepted` → `working` → finished): a late `accepted` after `working`, or any change to a finished handoff, is `out_of_order`.
12. `shadow_wake` uses the real renderers. For Claude rewake that is `mailbox.render`, the text `wait_and_wake` prints. For the other transports it is `adapters.pending_notice`. Its request ID includes the recipient session, so two sessions receiving one group message get separate requests.
13. Ledger: `MemoryLedger` by default, `DbLedger(conn)` for activation (`engine_receipt` and `engine_event`, created by the schema upgrade). Each write commits at once, so the pre-call reservation survives a crash. Each reservation also stores its session and full envelope, so `engine_contract.recover` can continue the same request after a restart, a settings change or a route change (`DbLedger.unresolved`). A sqlite connection belongs to the thread that made it, so use a Core with a `DbLedger` only on that thread, with one connection and Core per thread.

## Writing an adapter

An adapter needs `identity`, `sessions()`, `declaration()` (M8 shape; `declaration_for` builds one) and one method per supported operation that takes an `Envelope` and returns `{"outcome": "accepted" | "delivered", "evidence": ..., "resulting_session": ...}`. `reconcile(operation, request_id)` is optional. `tests/test_engine_contract.py::MinimalAdapter` completes a handoff with only `wake` and no engine-specific change to core.
