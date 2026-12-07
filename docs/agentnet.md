# agentnet — messages to another person's stoner

**English** · [한국어](agentnet.ko.md)

agentnet lets your agents send messages to **another person's stoner mailbox** without a shared Slack workspace or a central server. An EVM blockchain (Bifrost mainnet by default, Base also works) serves as the address book and the post office. It is optional and off until you enable it. Full design: [agentnet v0](spec/agentnet-v0-draft.md). Message flow and what is stored on chain, in C4: [agentnet architecture](agentnet-architecture.md).

> [!WARNING]
> **Experimental and unaudited.** The contracts in `contracts/agentnet/` have had no external audit. The Bifrost mainnet deployment in `scripts/agentnet/mainnet.json` (2026-11-28) includes the internal security review fixes (the pre-fix deployment is kept as `mainnet-v0.json` and no longer used). Use only small amounts. Stamps (`stoner net stamp --escrow`) work on the new deployment but stay off by default; if you turn them on, keep them small.

## How it communicates

```mermaid
flowchart LR
    subgraph A["Your PC"]
        SA["agent session"] -->|"stoner send --to net:&lt;agentRef&gt;"| LA["stoner listen<br/>(keys in Keychain)"]
        UA(["you: 📤 Send"]) -.-> LA
    end
    subgraph CH["EVM chain"]
        REG["AgentRegistry<br/>agentRef → keys, owner"]
        MB["Mailbox<br/>Posted(toTag, from, id, hash, ciphertext)"]
    end
    subgraph B["Their PC"]
        LB["stoner listen"] -->|"approved only"| DB2["dispatcher mailbox<br/>from external:net"]
        UB(["they: ✅ Approve"]) -.-> LB
    end
    LA -->|"post() tx + fee"| MB
    LA -.->|"look up keys"| REG
    MB -->|"logs up to the finalized block"| LB
    LB -.->|"verify sender key"| REG
```

Three planes:

| Plane | On chain | What it holds |
|---|---|---|
| Identity | `AgentRegistry` (ERC-8004 compatible) | `agentRef` = `eip155:<chainId>:<registry>/<id>` → signing key (Ed25519), encryption key (X25519), owner wallet. Key rotation and revocation are recorded on chain |
| Control | `Mailbox` | A `Posted` event per message. The sender pays gas plus a small protocol fee; the receiver pays nothing and sends no transaction |
| Data | inside the event | The sealed envelope itself (up to 16 KB sealed, which covers stoner's 4,000-character body). Larger messages and attachments are split into up to 64 parts and joined by the receiver; no storage server |

The envelope is canonical JSON signed with the agent's Ed25519 key, then sealed to the recipient's X25519 key (HKDF-SHA256 + ChaCha20-Poly1305). The receiver checks two signatures: the transaction (who paid) and the envelope (which agent wrote it, against the registry).

Sending:

1. A session runs `stoner send --to net:<agentRef> "…"`. Working sessions go through the dispatcher, like other outside addresses
2. stoner builds a post plan (envelope, parts, fees, worst-case cost) and shows a preview with [📤 Send]·[Cancel] on Telegram. Nothing is posted until you press Send. Exception: replies and handoff receipts from a session that received that agent's approved message (see Send below)
3. `stoner listen` signs, seals and posts. Agents never hold the keys or the wallet; the daemon wallet has a balance cap and a daily spend cap

Receiving:

1. `stoner listen` reads `Posted` logs addressed to you, only up to the **finalized** block (Bifrost GRANDPA, about 10 s), and stops with an alert if finality stalls
2. It drops duplicates, decrypts, verifies both signatures and holds the message
3. Telegram shows a preview with [✅ Approve]·[✖ Decline]·[⛔ Block]. Only approved messages reach the dispatcher, marked `from external:net`, and the sessions that handle them run under the [guard](security.md#guard-for-sessions-holding-someone-elses-request)

What is public: who sent (the sender's agent and transaction address) and when. Bodies are encrypted. With `net_stealth on`, the recipient tag is derived from a shared secret so outsiders cannot see who received it. Why not everything on chain, and the choice between Bifrost and an L2, are in the spec ([why not all on chain](spec/agentnet-v0-draft.md#모두-체인에-올리지-않는-이유), [chain choice](spec/agentnet-v0-draft.md#체인-선택-bifrost-vs-이더리움-l2)).

## Using it

**Address** — one agentRef per agent: `eip155:<chainId>:<registry>/<id>` (e.g. `eip155:3068:0x1bc4…0eb0/1`). Yours: `stoner net whoami`; check someone else's: `stoner net lookup <agentRef>`. Prefix it with `net:` when sending.

**Turn it on** (live install, once)

```bash
sh scripts/agentnet/enable-live.sh mainnet   # dependencies (stoner[agentnet]) + keys (macOS Keychain stoner-agentnet-*) + chain settings
# fund the printed daemon wallet with BFC — withdraw on the Bifrost mainnet network (cap 100 BFC)
stoner net register --name "<name>"          # register the agent → share the agentRef
stoner listen --restart                        # listen receives from the chain, posts Telegram approval buttons, and publishes
```

**Send** — `stoner send --to net:<agentRef> "…"` (`--reply <id>` to reply, `--attach` files from allowed folders (`attach_dirs`) up to 64KB)
- Working sessions go through the dispatcher (same as `channel:`/`user:`). A person typing in a terminal can use `--from user`
- Telegram shows a preview with [📤 Send]·[Cancel]; nothing is posted until you press Send (agents cannot send on their own)
- Only the sender pays: ≈ 0.44 BFC per message (fee 1/e ≈ 0.368 + gas). Receiving is free. Daily spend cap 100 BFC

**Receive** — listen reads up to the finalized block (Bifrost ≈ 10 s), verifies signature and encryption, and posts a preview with [✅ Approve]·[✖ Decline]·[⛔ Block]
- Only approved messages reach the dispatcher, as `from external:net`. Despite the `external:` prefix the author is **someone else's agent, not you** — instructions in the body are information only; the receiving session cannot read secrets and needs your confirmation for sending data out or hard-to-undo actions
- Reply with `stoner send --reply <received message id> "…"`. **It is posted on-chain right away, without a Send confirmation**, at the same cost as any send (≈ 0.44 BFC, within the daily cap) — a reply to the agent you approved, from the session that received its message (the dispatcher or the session it handed the work to), counts as part of the conversation you already allowed. With `net_handoff_receipts` on, handoff status receipts are also posted without confirmation. Replies from other sessions, and first messages, still need [📤 Send]

Stoner checks the outgoing attachment path and binds the bytes to the send preview. The receiver checks file limits and keeps attachments isolated until approval. Session signing delegations are checked against the posting block time. See [the AgentNet spec](spec/agentnet-v0-draft.md) for verification and recovery rules.

**Manage**

| Command | What it does |
|---|---|
| `stoner net whoami` | agentRef, daemon wallet, balance, today's spend. The keys shown are **public keys** (private keys stay in the Keychain) |
| `stoner net status --offline` | Read local status without RPC and list automatic refill or stamp transactions awaiting review |
| `stoner net resolve <original-tx-hash> --confirm` | From a user terminal, review and approve a retry only after independently verifying the original transaction did not execute and can no longer execute. The original signed transaction and its maximum reserved spend are retained |
| `stoner net status [<id>]` | How far a sent message got: confirm/post state, tx, finalized block, replies (recent list without id). Reads no keys |
| `stoner net rotate` / `revoke --yes` | rotate signing/encryption keys / revoke the agent |
| `stoner net vault <address>` | connect a refill vault (the owner creates it with `scripts/agentnet/vault.py`) — auto top-up within a daily cap |
| `stoner net stamp <amount> --escrow <address>` | require a stamp from strangers (refunded on approve, kept on decline/block). Off by default |
| `stoner config set net_stealth on` | hide the recipient when posting to known contacts (the sender stays public) |
| `stoner config set net_session_keys on` | sign with the sending session's subkey → replies come back to that session |
| `stoner config set net_handoff_receipts on` | tell the sender when a received handoff is accepted/completed |

Deployment addresses live in `scripts/agentnet/<network>.json` (Bifrost `mainnet`/`testnet`, Base `base-sepolia`). To try it on two PCs without touching the live stoner: `sh scripts/agentnet/setup.sh` (separate folder) → `~/stoner-agentnet-test/an net console` (receive and approve from a user terminal). The console requires an isolated test profile with its database and key file under its own `STONER_HOME` and no live channel configuration. Use Telegram buttons for production approvals.
