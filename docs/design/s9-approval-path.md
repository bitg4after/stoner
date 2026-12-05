# S9 · One-time approvals for refused operations

## Problem · 문제

A denied attachment, out-of-root worker launch or stale tab currently sends the operator looking for another execution path. Let the operator approve one concrete operation in the configured approval conversation. Phase ① is the independent stale-preview PR #98. Merge it before wiring any close action in phase ③. 이 문서는 ② 공통 확인 경로를 제안한다. ③에서만 세 동작을 연결한다.

## Data model · 저장 모델

Add `operation_request(id, kind, requester, canonical_subject, destination, payload_digest, created_at, expires_at, state, source_message, result_ref)`. Use a versioned, typed payload per operation. Freeze the file bytes and SHA-256 for an attachment, resolved directory identity and handoff digest for a launch, or the exact session IDs and terminal identities for a close. For attachments, the full target descriptor is the resolved path, byte size, SHA-256, destination and a bounded preview (up to three redacted text lines, or a binary-file label). Show that descriptor, the exact scope and any truncation of preview content. Reject a request if its required descriptor or exact target list cannot fit. Never truncate the destination or digest. Agent-visible status exposes the request ID, state and timestamps.

## Authority and execution · 승인과 실행

Reuse the run_chat account, chat membership, settings integrity and original-card checks in `userrun.py`. Generate the one-time code and button nonce in listener memory and bind them to the immutable operation, exact destination, authorized human and original card. Use a 10-minute deadline checked on press and immediately before execution. These one-time exceptions bind a short-lived target snapshot. Registered runs retain a separate 30-minute default for operator review. The earlier two-hour run proposal is superseded. The code is visible only in the dedicated human approval chat. A DB status row or a forwarded message cannot authorize execution. Atomically consume the in-memory pin and claim the pending row. A second click receives its existing result.

## Migration and restart · 이전 및 복구

Create an empty additive table on upgrade. Existing refusals keep their current behavior. On listener restart expire every announced unclaimed request. Mark interrupted executions as `execution-unknown` and reconcile receipts before an operator can retry. Never replay an ambiguous attachment send or close. Roll back by disabling request creation, expiring outstanding pins and returning to the existing denial. Keep audit rows readable.

## Risks and M2 alignment · 위험 및 승인 원장

Recheck confidentiality, file identity, byte digest, destination and authorization at execution time. Directory replacements, sensitive files, active or focused tabs, incomplete tasks, and open or unknown PRs fail closed. Limit close to the previewed set and recheck every member. Record per-target results. Use M2 states requested, presented, approved, declined, expired, revoked and execution-unknown, tracking a completed operation by its separate result receipt. M2 imports the operation ID as a unique source reference. M3 repeat scopes cannot cover an attachment, launch or close. M2 cannot mint a code, extend the TTL or authorize a wildcard. 승인 원장에는 비밀값을 저장하지 않는다.

## Implementation notes · 구현 메모 (attachment·launch)

`stoner/oprequest.py` wires attachments and out-of-root launches; close stays a follow-up. A refusal creates a request only while run approvals are enabled and verified (`userrun.load`); otherwise the existing denial is unchanged. The original refusal line keeps its text and gains the request ID at its end. Sensitive files and protected folders, guarded sessions, `--reply`/`--ask`/`--tag-new` sends and multi-file attachments never create a request. The card is one post in the run chat with the full path, byte size, SHA-256, destination and up to three redacted preview lines or a binary label. A card that cannot fit `POST_MAX` closes the row as `revoked` and posts nothing. Approval is code-only (`/run <code>`, `/run no <code>` declines); buttons are a follow-up, so nonce and markup checks do not apply yet. A system withdrawal (recheck failure, setting off, oversize) is `revoked`; a human refusal is `declined`. A channel error during the send closes the row as `execution-unknown`, as does a restart after claim.

## Test plan · 테스트 계획

Use isolated storage and fake channels for wrong account/chat/card, tampered markup, concurrent presses, expiration at the deadline, restart before/after claim, source replacement, changed destination close eligibility drift, oversized target descriptors and bounded previews of large text and binary attachments. Prove withheld approval performs zero side effects. Verify that status, query and logs never include codes or sensitive payloads. Approve the design before wiring operations.
