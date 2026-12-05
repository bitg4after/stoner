# Engine adapter contract v1 (`stoner-engine/1`)

Design: `docs/design/l4.md`. Code: `src/stoner/engine_contract.py`. Fixtures: `tests/fixtures/engine_contract_v1.json`. Conformance tests: `tests/test_engine_contract.py`.

Status: defined, in-process, **not wired into delivery**. `adapters.push`, the Claude hooks and `codex queue` are unchanged. The existing Claude/Codex paths are only shadowed by `shadow_wake`, which resolves the transport and renders the notice without waking, typing or marking anything delivered. Activation per target is the next step.

## Operations

| Operation | Direction | Required M8 capability | Ref |
|---|---|---|---|
| `wake` | core → adapter | `wake@idle` | `{"messages": [message IDs]}` |
| `ask` | core → adapter | `ask.present` | `{"request": request ID}` (already authorized prompt) |
| `resume` | core → adapter | `resume@exited` | `{"checkpoint": checkpoint ID}`; the receipt carries `resulting_session` |
| `report` | adapter → core | `observe.permission` / `observe.question` for those types; none for `progress`, `receipt` | event dict |

## Envelope

`contract`, `request_id`, `operation`, `session` (target session ID), `task` (task ID or null), `epoch` (that task's assignment epoch or null; an epoch without a task is `malformed`), `deadline` (epoch seconds or null), `ref`. No raw command and no credential.

## Receipt

`contract`, `adapter`, `operation`, `request_id`, `session`, `task`, `epoch`, `outcome`, `effect`, `error`, `evidence`, `resulting_session`, `late`, `at`.

- `outcome`: `accepted`, `delivered`, `acknowledged`, `unsupported`, `stale_target`, `timeout`, `retryable_failure`, `permanent_failure`.
- `effect`: `none`, `occurred`, `unknown`. Legacy fallback is allowed only for a failure with `effect=none` (`Core.may_fallback`).
- `error`: a fixed code only (`unknown_version`, `malformed`, `unauthenticated`, `undeclared_session`, `stale_target`, `unsupported_capability`, `deadline`, `disconnected`, `adapter_error`, `unknown_request`, `authority_not_accepted`, `not_recipient`, `out_of_order`). Adapter exception text is never kept. `evidence` is scrubbed (`incident.scrub`) and cut to 200 characters.

## Core rules

1. Unknown `contract` → `permanent_failure/unknown_version`, no call.
2. Session not declared by the adapter → `permanent_failure/undeclared_session`.
3. Dedupe key `(adapter identity, operation, request_id)`. Under the key's lock, core decides and registers the request as in flight. It then calls the adapter (the operation or `reconcile`) **outside** the lock. Concurrent sends of one request therefore reach the adapter once: the others wait for the first and get its receipt. A receipt reported for an in-flight request, even from inside the adapter's own callback, is recorded at once and wins over the callback's return value. A send of the same request from inside its own callback returns `timeout` with `effect=unknown` instead of waiting. A repeated key returns the recorded receipt and never calls the adapter again.
4. After an ambiguous `timeout` (`effect=unknown`), a repeat first uses a late receipt if one arrived, then asks `adapter.reconcile(operation, request_id)`. Only `none` retries. `occurred` records `delivered` only if the original request's session, task and epoch still pass the same check as a late receipt; otherwise the result is `stale_target` and the timeout stays recorded. `unknown` keeps the timeout. If `reconcile` raises, the result is `timeout/adapter_error` with `effect=unknown` and the adapter's text is dropped.
5. Target and epoch come from core (`targets(session, task)`). The epoch is checked per task, because one session can hold several tasks at different epochs. A session that continued elsewhere or ended, a task whose current assignment is closed or held by another session, or an epoch that is not the task's current one → `stale_target`, no call. A late receipt for an old epoch is not recorded.
6. A capability not declared `supported` → `unsupported`, no call. Presentation and observation are separate.
7. Expired `deadline` → `timeout` with `effect=none`, no call.
8. Adapter exceptions: `DeadlineExceeded` → `timeout/unknown`; `Disconnected("none")` → `retryable_failure`, `("occurred")` → `delivered`, `("unknown")` → `timeout`; anything else → `permanent_failure/adapter_error`.
9. `report` needs the token returned by `Core.register` and a declared, current session. An event with an authority field (`decision`, `approved`, `grant`, `allow`, …) is refused with `authority_not_accepted`: reported status and presented prompts never grant permission.
10. A confirmed wake is written to the mailbox once, with the message IDs of the original request. Confirmation can be an immediate `delivered`, a disconnect after the effect, a reconcile answer of `occurred`, or a receipt after `accepted` or a timeout. If the mailbox write fails, the receipt stays recorded. A repeat of the same request then retries only the write and never calls the adapter again (`Core.unreflected` lists pending writes).
11. A `receipt` report with `message_id` goes to the sink. It is deduplicated by `event_id` (default: message ID plus state), so a replayed event returns its recorded result and writes nothing. `MailboxSink` writes through `mailbox.mark_delivered` and `mailbox.ack`, so M1b epoch fencing and task updates apply. The state check and the ACK write run in one write transaction (`assignment.begin`), so no other connection can finish the handoff in between. It refuses a message addressed to another session (`not_recipient`) and any state change on a finished handoff (`completed`, `failed`, `declined`) with `out_of_order`.
12. `shadow_wake` uses the real renderers. For Claude rewake that is `mailbox.render`, the text `wait_and_wake` prints. For the other transports it is `adapters.pending_notice`.

## Writing an adapter

An adapter needs `identity`, `sessions()`, `declaration()` (M8 shape; `declaration_for` builds one) and one method per supported operation that takes an `Envelope` and returns `{"outcome": "accepted" | "delivered", "evidence": ..., "resulting_session": ...}`. `reconcile(operation, request_id)` is optional. `tests/test_engine_contract.py::MinimalAdapter` completes a handoff with only `wake` and no engine-specific change to core.
