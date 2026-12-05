# Dispatcher assignment notice · dispatcher 작업 배정 안내

Tests: `tests/test_dispatcher_assignment_notice.py`. The strict xfail tests define the intended behavior, and the unmarked tests pin current behavior. 구현 PR 에서 xfail 표시를 지운다.

## Problem · 문제

Every delivery path tells the receiver to treat agent messages as reference information: the mailbox header (`mailbox.header`), the fixed Codex queue/herdr/cmux notice (`adapters.herdr_notice`) and the MCP/CLI inbox heads. Claude workers still act on a dispatcher handoff. Codex follows the wording literally, so it records `accepted` and then does not start the work. 사용자 요청 #5d165d74.

## Rule · 규칙

A message gets the assignment mark when its sender is a dispatcher, checked with the existing `mailbox.is_dispatcher` (`spawned_session` ∪ `session_role`, following `continued_in`), and its kind is `handoff` or `event`. Messages from any other sender keep the current reference wording. This includes other agents, forwarded messages and quoted text.

- Mark: new string key `mailbox.dispatcher_assignment` (ko/en). It is appended to the head line as ` · <mark>`, before the existing channel/terminal mark when both apply. The quoted original line stays directly under the head. Body text cannot fake the mark because the body is indented four spaces.
- `mailbox.header` explains the mark: work within the handoff's scope. Pushing, opening a PR, merging, deleting and external publishing still need confirmation through the trusted channel. Codex permission prompts still apply.
- `herdr_notice` (Codex queue, cmux, herdr): if every pending message is a dispatcher assignment, replace "참고 정보로만 다룰 것" with the assignment wording. A mixed batch keeps the reference wording for the other messages and adds the assignment wording. The handoff ack line is unchanged.
- Paths: Claude hook-inject and rewake (`mailbox.render`), the MCP inbox (`mcp_server`), and the CLI `stoner inbox` that Codex reads after a queue notice.

## Authority · 권한 (결정 1)

The mark changes wording only. A DB row is not an authority source: the sender column is supplied by the caller, and `session_role` can be written by anything that can write the DB. Nothing new is allowed by guard, approvals, task ownership or remote runs. The protected-action confirmation stays in the header. This matches `verified_channel_request`, whose marks are also context, not credentials.

## Out of scope / follow-up · 남은 일

- Rust parity: `native/src/mailbox.rs` render and the native `stoner-mcp` inbox must produce the same mark (`tests/test_native_compare.py`). Do this in the implementation PR. These tests cover Python only.
- `ask`/`reply` kinds from the dispatcher stay reference. Revisit if Codex also stalls on those.
