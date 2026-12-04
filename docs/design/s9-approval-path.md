# S9 · One-time approvals for refused operations

## Problem · 문제

A denied attachment, out-of-root worker launch or stale tab currently sends the operator looking for another execution path. Let the operator approve one concrete operation in the configured approval conversation. Phase ① supplies the read-only stale preview. 이 문서는 ② 공통 확인 경로를 제안한다. ③에서만 세 동작을 연결한다.

## Data model · 저장 모델

Add `operation_request(id, kind, requester, canonical_subject, destination, payload_digest, created_at, expires_at, state, source_message, result_ref)`. Use a versioned, typed payload per operation. Freeze the file bytes and SHA-256 for an attachment, resolved directory identity and handoff digest for a launch, or the exact session IDs and terminal identities for a close. Show the entire target and scope in the card. Reject requests that exceed the card’s display limit. Agent-visible status exposes the request ID, state and timestamps.

## Authority and execution · 승인과 실행

Reuse the run_chat account, chat membership, settings integrity and original-card checks in `userrun.py`. Generate the one-time code and button nonce in listener memory and bind them to the immutable operation, exact destination, authorized human and original card. Use a 10-minute deadline checked on press and immediately before execution. The code is visible only in the dedicated human approval chat. A DB status row or a forwarded message cannot authorize execution. Atomically consume the in-memory pin and claim the pending row. A second click receives its existing result.

## Migration and restart · 이전 및 복구

Create an empty additive table on upgrade. Existing refusals keep their current behavior. On listener restart expire every announced unclaimed request. Mark interrupted executions as outcome unknown and reconcile receipts before an operator can retry. Never replay an ambiguous attachment send or close. Roll back by disabling request creation, expiring outstanding pins and returning to the existing denial. Keep audit rows readable.

## Risks and M2 alignment · 위험 및 승인 원장

Recheck confidentiality, file identity, byte digest, destination and authorization at execution time. Directory replacements, sensitive files, active or focused tabs, incomplete tasks, and open or unknown PRs fail closed. Limit close to the previewed set and recheck every member. Record per-target results. M2 can import the operation ID as a unique source reference and render state alongside other approvals. M2 cannot mint a code, extend the TTL or authorize a wildcard. 승인 원장에는 비밀값을 저장하지 않는다.

## Test plan · 테스트 계획

Use isolated storage and fake channels for wrong account/chat/card, tampered markup, concurrent presses, expiration at the deadline, restart before/after claim, source replacement, changed destination and close eligibility drift. Prove withheld approval performs zero side effects. Verify that status, query and logs never include codes or sensitive payloads. Approve the design before wiring operations.
