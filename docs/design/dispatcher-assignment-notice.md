# Dispatcher assignment notice · dispatcher 작업 배정 안내

Tests: `tests/test_dispatcher_assignment_notice.py` (written as strict xfail in #131; the implementation PR removed the markers without changing the assertions) and the dispatcher cases in `tests/test_native_compare.py`.

## Problem · 문제

Every delivery path tells the receiver to treat agent messages as reference information: the mailbox header (`mailbox.header`), the fixed Codex queue/herdr/cmux notice (`adapters.herdr_notice`) and the MCP/CLI inbox heads. Claude workers still act on a dispatcher handoff. Codex follows the wording literally, so it records `accepted` and then does not start the work. 사용자 요청 #5d165d74.

## Rule · 규칙

A dispatcher message gets the assignment mark only when its kind is `handoff` or `event`, its sender passed the send-time check below, and the sender is a dispatcher by `mailbox.is_dispatcher` (`spawned_session` ∪ `session_role`, following `continued_in`). An automatic reassignment of a verified dispatcher handoff can inherit the mark through the assignment ledger. Other agent messages, forwarded messages and quoted text keep the reference wording.

- Mark: new string key `mailbox.dispatcher_assignment` (ko/en). It is appended to the head line as ` · <mark>`, before the existing channel/terminal mark when both apply (`from disp · <mark> · 채널 원문 참고 · telegram #<id>`, fixed by test). In the CLI inbox the head ends with `→ <to>`, and the mark goes after it, where the channel mark already goes. The quoted original line stays directly under the head. Body text cannot fake the mark because the body is indented four spaces.
- `mailbox.header` explains the mark as `from <sender> · <mark>`, not as "the end of the header line", because a channel or terminal mark can follow it (review #137 recommendation 2). Work within the handoff's scope. Pushing, opening a PR, merging, deleting and external publishing still need confirmation through the trusted channel. Codex permission prompts still apply.
- `herdr_notice` (Codex queue, cmux, herdr): if every pending message is a dispatcher assignment, replace "참고 정보로만 다룰 것" with the assignment wording. A mixed batch keeps the reference wording for the other messages and adds the assignment wording. The handoff ack line is unchanged. "Every pending message" includes normal events that do not wake the session, because they appear in the same inbox (`adapters.assignment_counts`).
- Paths: Claude hook-inject and rewake (`mailbox.render`), the MCP inbox (`mcp_server`), the CLI `stoner inbox` that Codex reads after a queue notice, and `watchdog.wake` (Codex queue and cmux re-notice, which today calls `herdr_notice(sid, count)` without the pending list). `ingress.nudge` targets the dispatcher itself and is out of scope.

## Sender check · 보낸 쪽 확인 (review #131 must-fix 1)

Risk: `stoner send --from <sid>` (`cli.cmd_send`) and the MCP `send` `session` argument store any sender. The dispatcher's full session ID is shown in every inbox head, so without a check any worker, including one hit by prompt injection, could send a handoff that Codex would then run "within scope". That would reopen the injection path that the reference wording closes today.

At send time, `mailbox.sender_verified` resolves the claimed sender and the environment's session through `continued_in`. For Claude it uses the same PID, start-time and nearest-session check as the ownership options in `m1.md`. Claude sessions already running at upgrade may have no recorded start time. They keep the mark through the PID and nearest-session checks and emit a warning on stderr. A failed start-time probe on a new registration leaves the sender unverified. Unverified sends arrive with the usual reference wording.

- A failed check writes `message_unverified_sender(message_id)` in the same transaction as the message. Native MCP forwards a matching environment claim to Python for the same Claude check and records unmatched claims as unverified on its fast path. A reader that cannot see the table shows no mark.
- A Claude session records its PID and start time on registration and SessionStart. A legacy dispatcher can also record its missing start time on UserPromptSubmit or Stop. The hook's session ID must identify an active Claude registration whose PID is the closest registered process in the hook's ancestry. The hook checks ancestry before taking its usual write lock and reuses the sender check before writing. If the check fails, the legacy warning remains. A resumed session uses its new process. If two active registrations share the same process after `/clear`, both are unverified until the continuation is recorded. After the merge, either ID resolves to the same session. Previously stored unverified rows stay unverified.
- A Codex CLI send can get the mark when its `STONER_LAUNCH_ID` was claimed by the sender's live Codex session and the recorded process and start time match the caller's ancestry. When the shell also provides `CODEX_THREAD_ID`, it must match that session. This check applies to the assignment mark. Ownership options continue to require the Claude process check.
- An out-of-root launch approved once by the user (S9) carries the process check result from request time in `sender_process_verified`. Earlier requests that recorded only the environment check are unverified when approved. The listener's identity at approval time does not affect the requester's verification.
- Internal Stoner relays keep their existing send-time treatment. Messages that were already stored before process verification keep their existing marks.

## Authority · 권한 (결정 1)

The mark changes the recipient's instructions. Protected actions still require separate confirmation. The sender check relies on the OS process tree and the integrity of the local ledger, where `session_role` and process registrations are stored. Write access to that ledger is outside this check's trust boundary.

## Automatic reassignment · 자동 재배정

When a verified dispatcher sends a handoff and the send creates an assignment, `mailbox.send` records the handoff ID on the epoch for that message and recipient in the same transaction. `assignment.reassign` copies that proof from the replaced epoch to the replacement epoch in the transaction that creates the replacement handoff. Python and Rust read the proof by the exact replacement handoff ID. Manual task links and historical assignments without send-time proof keep the reference wording, even when the original message itself has the mark. CLI and MCP sends reject `stoner` as a caller-supplied sender.

The replacement worker's startup prompt directs it to check the handoff header and begin in the same turn after accepting a marked assignment. The quotes in the replacement body carry no channel authority.

## Direct channel requests · 채널 직접 요청

The `direct user request` header mark and the same-turn start list use the same check. A Telegram or Slack handoff must match a routed, non-forwarded inbound record from an allowed author. The inbound record identifies peer messages even when the author is on the allowlist. Relay and peer guards still apply to delivery and can be inherited from other work independently of the recorded source. An `external:` sender label on its own carries no start instruction. Forwarded, approved peer and AgentNet messages continue under their existing delivery policies.

## Known gaps · 남은 일

- Codex threads can share one App Server process. CLI sends depend on the launch environment as well as the stored launch claim and process identity. MCP sends from Codex and CLI sends without a verifiable launch still use reference wording. Verifying each MCP call would require a server-owned thread identity bound to the call.

- [x] Rust parity: `native/src/mailbox.rs` (`assignment_mark`, render), the native `stoner-mcp` inbox and native send. `tests/test_native_compare.py` seeds verified and unverified dispatcher messages, compares the `message_unverified_sender` rows, and asserts that the mark is present and absent so the match cannot come from both sides showing nothing.
- [x] Pin the mark for a dispatcher that continued into a new session (`continued_in`), using the old and the new ID, and the `/clear` case before the continuation is recorded (`test_continued_dispatcher_session_keeps_mark`, `test_clear_without_continuation_record_fails_closed`).
- `ask`/`reply` kinds from the dispatcher stay reference. Revisit if Codex also stalls on those.
