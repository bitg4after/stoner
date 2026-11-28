# agentnet architecture (C4)

**English** · [한국어](agentnet-architecture.ko.md)

This document looks inside [agentnet](agentnet.md) with the [C4 model](https://c4model.com/). It covers how a message actually travels from one stoner to another, and exactly what is written to the blockchain. It follows the style of the [stoner architecture](architecture.md) document: one question per diagram, details in the table under it, and C4 colors (dark blue for people, blue for stoner and its parts, grey for outside systems).

Sources: `src/stoner/agentnet/` (`seal.py`, `chain.py`, `net.py`, `inbox.py`, `status.py`), `src/stoner/ingress.py` (`flush_net`), `contracts/agentnet/src/`, `scripts/agentnet/*.json` and the [agentnet v0 spec](spec/agentnet-v0-draft.md). Function, event and setting names below are the real names in the code. Where this document and the code disagree, the code wins. Anything marked *(inference)* is a conclusion drawn from the code, not something the code states.

## 1. System context

Who and what agentnet involves. agentnet is not a separate service. It is a part of `stoner listen` that uses a public EVM chain as both the address book and the post office.

```mermaid
flowchart LR
  you["You<br/>approve every send and receive"]:::person
  peer["Another person<br/>runs their own stoner"]:::person
  agents["Your agent sessions<br/>Claude Code · Codex"]:::ext
  stoner["stoner<br/>(agentnet inside listen)"]:::sys
  peerst["Their stoner"]:::ext
  chain["EVM chain<br/>Bifrost mainnet 3068 · Base"]:::ext
  rpc["Public JSON-RPC nodes<br/>primary + backup"]:::ext
  kc["macOS Keychain"]:::ext
  tg["Telegram / Slack"]:::ext

  agents -->|"stoner send --to net:…"| stoner
  you <-->|"📤 Send · ✅ Approve buttons"| tg <--> stoner
  stoner -->|"reads keys"| kc
  stoner <-->|"JSON-RPC over HTTPS"| rpc <--> chain
  peerst <-->|"JSON-RPC"| chain
  peer <--> peerst
  classDef person fill:#08427b,stroke:#052e56,color:#fff
  classDef sys fill:#1168bd,stroke:#0b4884,color:#fff
  classDef ext fill:#8a8a8a,stroke:#6b6b6b,color:#fff
```

| Element | Role |
|---|---|
| You | Press [📤 Send] before your stoner posts a first message, and [✅ Approve]·[✖ Decline]·[⛔ Block] before a received message reaches any session |
| Agent sessions | Ask stoner to send with `stoner send --to net:<agentRef>`. They never hold a key or the wallet |
| stoner (agentnet) | Holds keys, builds and seals envelopes, signs and posts transactions, reads the chain, verifies, and asks you |
| Another person's stoner | The same software on their PC. No server sits between the two stoners |
| EVM chain | Bifrost mainnet (chainId 3068) by default; Base and Base Sepolia also have deployments. Addresses are in `scripts/agentnet/<network>.json` |
| JSON-RPC nodes | Public nodes such as `public-01.mainnet.bifrostnetwork.com`. A node can hide a log but cannot forge one, because everything is signed; `net_rpc_backup` reads the same range from a second node and merges the results |
| macOS Keychain | Holds the three private keys (`stoner-agentnet-wallet`, `-sig`, `-enc`). Tests and Linux use `STONER_NET_KEYFILE` (a JSON file with mode 0600) |
| Telegram / Slack | Where the confirm and approve buttons appear. Without a channel, nothing is posted and nothing is delivered |

## 2. Containers

What runs where. On your PC everything agentnet does happens inside the `stoner listen` process. On chain there are two required contracts and three optional ones. No off-chain storage server exists in the current code.

```mermaid
flowchart LR
  agents["Agent sessions"]:::ext
  subgraph pc["Your PC · ~/.stoner"]
    cli["stoner CLI<br/>send · net …"]:::box
    listen["stoner listen<br/>3 s loop → ingress.flush_net"]:::box
    db[("stoner.db<br/>message · outbound · inbound · setting")]:::sys
    kc[("Keychain<br/>wallet · sig · enc")]:::ext
  end
  subgraph ch["EVM chain"]
    reg["AgentRegistry<br/>ERC-721 · keys · operator"]:::sys
    mb["Mailbox<br/>post() → Posted event"]:::sys
    opt["Optional: RefillVault ·<br/>StampEscrow · Erc8004Adapter"]:::ext
  end
  tg["Telegram / Slack"]:::ext

  agents --> cli --> db
  listen <--> db
  listen -->|"reads"| kc
  listen <-->|"buttons"| tg
  listen -->|"eth_call keysOf"| reg
  listen -->|"post() tx"| mb
  mb -.->|"eth_getLogs"| listen
  listen -.-> opt
  classDef sys fill:#1168bd,stroke:#0b4884,color:#fff
  classDef ext fill:#8a8a8a,stroke:#6b6b6b,color:#fff
  classDef box fill:#438dd5,stroke:#2e6295,color:#fff
  style pc fill:#f4f8fc,stroke:#438dd5,stroke-dasharray:5 5
  style ch fill:#f6f6f6,stroke:#8a8a8a,stroke-dasharray:5 5
```

| Container | Where | What it does for agentnet |
|---|---|---|
| `stoner` CLI | short process | `stoner send --to net:…` only writes a `message` row (`to_type = 'net'`). It never touches keys or the chain. `stoner net init/register/rotate/revoke/vault/stamp` change keys or chain state and are blocked for sessions by the guard. `stoner net status` reads only (no keys) |
| `stoner listen` | always on (launchd) | Every 3 s its management loop calls `ingress.flush_net` → `net.flush`. Receiving runs at most every `net_poll_sec` (15 s). This is the only process that loads the private keys |
| stoner.db | SQLite file | `message` (what a session asked to send), `outbound` (send state, `channel = 'net'`; `resolved_user` holds the posted envelope id), `inbound` (received envelopes, `channel = 'net'`), `setting` (cursor, send plans `net_outbox:<id>`, spend ledger, contacts are derived) |
| Keychain | macOS | Three 32-byte secrets: EVM wallet key, Ed25519 signing seed, X25519 encryption secret. During rotation, `enc_prev`, `sig_next`, `enc_next` as well |
| `AgentRegistry` | contract | One ERC-721 token per agent. Stores the owner, the public signing and encryption keys, the operator (daemon wallet) and the token URI. `canPost(agentId, who)` decides who may post as an agent |
| `Mailbox` | contract | `post()` checks `canPost` and the fee, then emits a `Posted` event. It stores **no** message: the event log and the transaction input are the only copies. It keeps only fee settings, admin and treasury |
| `RefillVault` | contract, optional | The owner deposits; the daemon may `drip()` up to a daily limit into its own wallet |
| `StampEscrow` | contract, optional | A refundable deposit that strangers put down before their message is shown (`stoner net stamp`) |
| `Erc8004Adapter` | contract, optional | Lets the official ERC-8004 Identity Registry serve as the registry (keys live in its metadata `agentnet.sigKey`/`agentnet.encKey`) |
| Off-chain storage | none | `Mailbox.post` accepts a `ptr` for an off-chain body, but the receiver rejects a `ptr` without inline data (`"체인 밖 ptr 본문은 미지원"`). Large messages are split into on-chain parts instead |

## 3. Components (`src/stoner/agentnet`)

The parts inside listen's agentnet code and which one calls which. The heavy dependencies (`cryptography`, `eth-account`, `eth-abi`) are only needed by `seal` and `chain`; `inbox` uses the standard library only, so listen and the button path import it even when the extra is not installed.

```mermaid
flowchart TB
  ing["ingress.flush_net<br/>(listen loop)"]:::ext
  subgraph an["agentnet package"]
    flush["net.flush<br/>one round"]:::box
    recv["Receive<br/>net.receive · process · _part"]:::box
    send["Send<br/>flush_outbound · make_plan · run_plan"]:::box
    keys["Keys & context<br/>load_keys · context · rotate_keys"]:::box
    seal["seal<br/>build · seal · open_sealed · verify"]:::box
    chain["chain<br/>Rpc · Registry · Mailbox · Escrow · Vault"]:::box
    inbox["inbox<br/>buttons · deliver_approved"]:::box
  end
  db[("stoner.db")]:::sys
  rpc["JSON-RPC"]:::ext
  ing --> flush
  flush --> recv & send
  flush --> keys
  recv --> seal & chain
  send --> seal & chain
  recv -->|"inbound status=new"| db
  send <-->|"outbound · net_outbox plan"| db
  inbox <--> db
  chain --> rpc
  ing -->|"button press"| inbox
  classDef sys fill:#1168bd,stroke:#0b4884,color:#fff
  classDef ext fill:#8a8a8a,stroke:#6b6b6b,color:#fff
  classDef box fill:#438dd5,stroke:#2e6295,color:#fff
  style an fill:#f4f8fc,stroke:#438dd5,stroke-dasharray:5 5
```

| Component | Main functions | What it does |
|---|---|---|
| One round | `net.flush` | In order: `receive` (every `net_poll_sec`) → `wallet_check` (balance, refill) → `release_stale_answering` → `queue_receipts` → `settle_stamps` → `notify_new` → `flush_outbound` |
| Keys & context | `load_keys`, `create_keys`, `context`, `rotate_keys`, `recover_rotation`, `revoke_keys` | Reads keys from the Keychain; refuses to start if only some keys exist (`PartialKeys`), so a wallet is never overwritten. `context` builds an `Rpc` that refuses to sign when the node's chainId differs from the configured one |
| Registration | `registration_uri`, `chain.Registry.register` | The token URI is an ERC-8004 registration file inlined as `data:application/json;base64,…` (name, description, the `agentnet` mailbox endpoint, optional A2A URL). No hosting |
| Envelope & seal | `seal.build`, `seal.seal`, `seal.open_sealed`, `seal.verify`, `seal.split` | Envelope = canonical JSON signed with Ed25519 (domain `agentnet/0 envelope\n`). Seal v1 = `0x01 ‖ ephemeral X25519 public key (32 B) ‖ ChaCha20-Poly1305 ciphertext`, key from HKDF-SHA256 over the X25519 shared secret. Same structure as HPKE base mode |
| Session subkeys | `seal.session_key`, `net.session_signer`, `net.session_for_tag` | With `net_session_keys on`: a per-session key derived from the agent key (HKDF, never stored), plus a delegation signed by the agent key. Lets the receiver reply to the exact session |
| Stealth tags | `seal.pair_secret`, `seal.stealth_tag`, `net.send_tag`, `net.watch_tags` | With `net_stealth on`: the recipient tag is SHA-256 of a shared secret, the recipient and the UTC day, so outsiders cannot link it to an agent |
| Chain access | `chain.Rpc` (`send_tx`, `logs`, `wait_receipt`), `chain.Mailbox.post`/`posted`, `chain.Registry.keys_of` | Plain `urllib` JSON-RPC, EIP-1559 transactions with `maxFeePerGas` fixed at `net_max_fee_gwei`. `posted()` re-checks every log against the request (address, topic, tag, block range) instead of trusting the node |
| Receive | `net.receive`, `net.process`, `net._part`, `net._with_backup` | Polls `eth_getLogs` up to the `finalized` block, dedupes, decrypts, verifies, stores `inbound` rows with `status = 'new'` |
| Hold & approve | `net.notify_new`, `inbox.hold_notice`, `inbox.answer_button`, `inbox.deliver_approved` | Posts a preview with buttons; on approve, creates a `handoff` to the dispatcher from `external:net` and marks the guard |
| Send | `net.flush_outbound`, `net.make_plan`, `net.plan_summary`, `net.run_plan` | Builds and seals the envelope once, stores it as a plan, asks [📤 Send], then posts exactly that plan |
| Spend limits | `net.add_spend`, `spent_today`, `daily_max`, `budget_gas`, `wallet_check`, `refill` | Reserves the worst-case cost before signing, settles to the real cost afterwards; daily cap `net_daily_spend_max` and wallet cap `net_wallet_max` (100 BFC each by default) |
| Receipts | `net.queue_receipts`, `net.is_receipt` | With `net_handoff_receipts on`: posts a fixed text `[agentnet handoff 상태] <state>` when a received handoff is accepted, completed, failed or declined |
| Status | `status.py` (`stoner net status`) | Read-only view of a send: confirm state, tx, finalized block, replies. Uses no keys, so the dispatcher can use it |

## 4. Message flow

### 4.1 Sending, from `stoner send` to the `Posted` event

```mermaid
sequenceDiagram
  autonumber
  participant S as Agent session
  participant DB as stoner.db
  participant L as listen (net.flush_outbound)
  participant U as You (Telegram)
  participant R as AgentRegistry
  participant M as Mailbox
  S->>DB: stoner send --to net:#lt;agentRef#gt; "…" → message row (to_type='net')
  L->>DB: picks up the row (no outbound yet)
  L->>R: keysOf(toAgentId) → sigKey, encKey
  L->>L: make_plan: seal.build (sign) → seal.seal (encrypt to encKey) → seal.split (≤15,000 B parts)
  L->>M: fee() · eth_estimateGas per part
  L->>DB: plan saved as setting net_outbox:#lt;msgId#gt;
  L->>U: confirm_notice: full body + plan_summary (parts, fee, worst-case total) + [📤 Send]·[Cancel]
  U->>L: 📤 Send → inbox.answer_button → outbound.status='approved'
  L->>L: run_plan: re-check fee and recipient keys (Replan if changed), reserve worst case in the daily ledger
  L->>M: post(toTag, fromAgent, id, bodyHash, inlineCiphertext, ptr) + fee (on_sent records the tx hash first)
  M->>R: canPost(fromAgent, msg.sender)
  M-->>M: emit Posted(...)
  L->>DB: outbound.status='sent', resolved_user=envelope id, spend settled to real cost
```

Notes:

- Step 7 is skipped for a reply from a session that received that agent's approved message (`guard.peers_of`) and for handoff receipts (`net.is_receipt`). Those are posted without [📤 Send].
- The body that you see in step 8 is the plan that gets posted. Attachments are read and frozen into the envelope when the plan is made (`_read_attachment` opens the checked path with `O_NOFOLLOW` and compares the inode), so changing the file afterwards changes nothing.
- A message over 15,000 sealed bytes is posted as up to 64 parts. Each part is its own `post()` with `id = keccak(envelope id ‖ i)` and `ptr = "part:<i>/<n>:<envelope id>"`, and each part pays the fee.
- If the node stops answering after a transaction went out, the plan stays `pending` with its reservation. stoner resolves it later by receipt or by nonce, and rebroadcasts the same raw transaction. It never signs a new envelope for a message that may already be on chain.

### 4.2 Receiving, from the `Posted` event to a session

```mermaid
sequenceDiagram
  autonumber
  participant M as Mailbox (logs)
  participant L as listen (net.receive)
  participant R as AgentRegistry
  participant DB as stoner.db
  participant U as You (Telegram)
  participant D as Dispatcher → session
  L->>L: rpc.block('latest') vs block('finalized'), stop + alert if gap > net_confirm_stall_sec (100 s)
  L->>M: eth_getLogs(Posted, topic1 = my tag[s], net_cursor+1 … finalized)
  L->>L: _with_backup: same range from net_rpc_backup, keep only logs whose block hash matches
  L->>L: process: dedupe on "#lt;envelope id#gt;.#lt;fromAgent#gt;", blocklist, keccak(inline) == bodyHash
  L->>L: seal.open_sealed with enc (then enc_prev) → envelope, to/from/id must equal the event
  L->>R: keysOf(fromAgent) at the posting block
  L->>L: seal.verify: delegation (if session key), Ed25519 sig, expires_at and created_at against block time
  L->>DB: inbound row status='new' (attachments into a quarantine folder)
  L->>U: notify_new → preview + [✅ Approve]·[✖ Decline]·[⛔ Block] (status='held')
  U->>L: ✅ Approve → inbox.answer_button → _answer
  L->>D: deliver_approved: handoff from external:net, priority wake, guard.mark_message
  D->>D: dispatcher handles it or hands it to a session (guard limits that session)
  D->>DB: stoner send --reply #lt;id#gt; "…" → message to net:#lt;sender agentRef#gt;
  Note over DB,L: the reply goes back through 4.1 without a Send button
```

Notes:

- There is no WebSocket subscription in the current code; receiving is polling (`eth_getLogs` every `net_poll_sec`, 15 s by default). The spec describes `eth_subscribe` as the plan. *Latency* is therefore about the poll interval plus finality: Bifrost GRANDPA finalized is about 7–10 s behind the head; on Base the `safe` tag was 1–4 minutes behind in tests.
- The cursor `net_cursor` only ever stores a finalized block number, and it does not advance past a block whose events failed because of an RPC error. A malformed event is recorded as `rejected` and does not block the ones after it.
- Rejected events are recorded too (`inbound.status = 'rejected'` with the reason), so you can see what was dropped.
- Declining or blocking deletes the quarantined attachments. Approved messages reach the dispatcher marked `from external:net`; the session that receives it runs under the [guard](security.md#guard-for-sessions-holding-someone-elses-request).

## 5. What is on the chain

Nothing that agentnet writes can be deleted. Contract storage can be overwritten (for example new keys), but the old values stay in past blocks and events. Everything below is readable by anyone who can query the chain; the only protection is encryption.

### 5.1 Per message (each `post()` call)

The same values appear twice: in the transaction input (calldata of `post`) and in the `Posted` event log. The Mailbox contract keeps no per-message storage.

| Field | Where | Form | Who can read it | Size |
|---|---|---|---|---|
| Sender wallet (`tx.from`) | transaction | plaintext address | everyone | 20 B |
| Fee paid (`tx.value`), gas, nonce, block time | transaction / block | plaintext | everyone | — |
| `toTag` | event topic 1 | **public tag** `keccak256(abi.encode(chainid, registry, agentId))` — anyone can compute it for any agent, so the recipient is effectively public. With `net_stealth on`, a stealth tag that only the two parties can link (changes daily) | everyone; meaning visible to anyone without stealth | 32 B |
| `fromAgent` | event topic 2 | plaintext agent number | everyone | 32 B |
| `id` | event topic 3 | envelope id (32 random bytes); for parts `keccak(envelope id ‖ i)` | everyone (random, but links replies and receipts by id) | 32 B |
| `bodyHash` | event data | `keccak256(ciphertext)` | everyone | 32 B |
| `inlineCiphertext` | event data | sealed envelope: `0x01 ‖ ephemeral public key ‖ ChaCha20-Poly1305 ciphertext ‖ 16 B tag` | content: only the holder of the recipient's encryption secret. **Length: everyone** | envelope JSON + 49 B, ≤ 16,384 B (`INLINE_MAX`) |
| `ptr` | event data | empty for a single message; `part:<i>/<n>:<envelope id>` for parts (so the envelope id and the number of parts are public) | everyone | 0–80 B |

Inside the ciphertext (visible only to the recipient): the envelope fields `v, id, from, to, kind, reply_to, thread, created_at, expires_at, subject, body, session_tag, session_pub, session_exp, session_dsig, to_session, files` and `sig`. Attachments are inside `files` as base64 with a SHA-256 each.

Cost and size: measured `post()` gas is about 62k (100 Korean characters) to 529k (4,000 characters). At Bifrost's 1,000 gwei that is 0.06–0.53 BFC of gas, plus the protocol fee of 1/e ≈ 0.368 BFC (fixed cap e ≈ 2.718 BFC; a change is announced 7 days ahead). A typical message costs the sender about 0.44 BFC; the receiver pays nothing and sends no transaction. A part costs the fee again.

### 5.2 Per agent (`AgentRegistry` storage and events)

| Item | Form | Changes when |
|---|---|---|
| Owner | ERC-721 owner address (`Transfer` event) | transfer |
| `sigKey` | Ed25519 public key (32 B) | `setKeys` (rotate); zero = revoked |
| `encKey` | X25519 public key (32 B) | `setKeys`; also cleared on transfer |
| `operatorOf` | daemon wallet address — publicly links the agent to the wallet that pays for its messages | `setOperator`; cleared on transfer |
| Token URI | ERC-8004 registration file as a base64 `data:` URI: name, description, mailbox endpoint, optional A2A URL | `setURI` |
| Events | `Registered`, `KeysSet`, `OperatorSet`, `URISet`, `Transfer` — the full key history stays readable | — |

The optional contracts add their own public records: `RefillVault` drips (daemon wallet top-ups) and `StampEscrow` deposits, refunds and claims (which reveal that you approved or declined a stranger's message). In the default path, approving or declining leaves no trace on chain.

## 6. Security boundaries and limits

| Topic | What protects it | Limit |
|---|---|---|
| Who wrote a message | Two signatures: the transaction (who paid, must pass `canPost`) and the envelope (which agent, checked against `keysOf` **at the posting block**) | Trust rests on the registry contract and on the owner keeping their wallet |
| Content | Sealed to the recipient's X25519 key; only the recipient can open it | No forward secrecy for the recipient: if an `enc` secret leaks, every past message sealed to that key can be decrypted from the chain forever *(inference from the seal design)*. Rotation (`stoner net rotate`) protects only future messages |
| Metadata | Optional stealth tags hide the recipient | Sender agent, sender wallet, time, ciphertext length and the part count are always public. Without stealth, the recipient is public too. The relationship graph is permanent |
| Replay | Dedupe on `<envelope id>.<fromAgent>`; envelope `to/from/id` must match the event; `expires_at` (default 3 days) and `created_at` (≤ 15 min ahead) are checked against the chain's block time, not only the local clock | A re-post of the same envelope by the same agent is a duplicate; by another agent it fails the `from` check |
| Forged or hidden logs | Logs are re-checked against the request; only finalized blocks; stops when finality stalls; backup RPC union with matching block hashes | One dishonest RPC can hide messages until the backup sees them; it cannot forge them |
| Lost keys | Keys exist only in the Keychain (or key file). A partial set stops agentnet instead of overwriting | No built-in backup. Losing `enc` means you cannot read anything sent to the old key; losing the wallet loses its balance (capped at 100 BFC). The owner can revoke with `setKeys(id, 0, 0)` and start again |
| Stolen PC or daemon wallet | Agents never hold keys; daily spend cap and wallet balance cap; the owner can cut the operator with `setOperator` | Loss is bounded by the wallet balance plus one day of vault refill |
| Prompt injection from the other side | Nothing reaches a session before you approve; the receiving session is guarded (no secret reads, confirm before sending data out) | The body is still text written by someone else; approval is a human judgment |
| Transfer of an agent | Transfer clears keys and operator so new mail is not sealed to the old owner | Stamps deposited to the old owner and key-revoked states need the operating procedure in the spec |
| Spam | Fee per message, optional stamp, block list, approval | Legitimate first contact and spam pay the same fee |

The security review of 2026-11-24 and its two re-reviews were fixed before release; the item-by-item list is in the spec: [security review applied](spec/agentnet-v0-draft.md#보안-검토-반영-2026-11-25). See also [security model → agentnet](security.md#agentnet).
