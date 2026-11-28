# stoner architecture (C4)

**English** · [한국어](architecture.ko.md)

This document describes stoner with the [C4 model](https://c4model.com/): system context, containers, components, and a few code-level notes. Each diagram answers one question and keeps to about nine boxes; everything else is in the table under it, so the text stands on its own. Diagrams are Mermaid flowcharts and sequence diagrams (GitHub renders them) colored the C4 way: dark blue for people, blue for stoner and its parts, grey for outside systems. Diagram sources live once in [docs/diagrams/](diagrams/); `scripts/sync_diagrams.py` copies them into this page and the README (run it after editing a source).

Sources: the code in `src/stoner`, `native/`, `scanner/`, `contracts/agentnet/` and the specs in [docs/spec](spec/). Where this document and a spec disagree, the spec and the code win.

## 1. System context

Who uses stoner and what it talks to. stoner is one box here; what is inside it is the next diagram.

<!-- diagram:context -->
```mermaid
flowchart LR
  dev["Developer<br/>[person]"]:::person
  agents["Coding agents<br/>Claude Code · Codex"]:::ext
  stoner["<b>stoner</b><br/>local SSOT of agent work"]:::sys
  code["git · GitHub · Jira"]:::ext
  chat["Telegram · Slack"]:::ext
  term["Terminal tools<br/>cmux · herdr · tmux …"]:::ext
  chain["EVM chain<br/>agentnet, optional"]:::ext

  dev -->|"CLI · TUI"| stoner
  dev -.->|"uses directly, as usual"| agents
  dev -->|chats| chat
  agents <-->|"hooks · MCP"| stoner
  chat <-->|"requests · replies"| stoner
  stoner -->|"reads state"| code
  stoner -->|"opens sessions"| term
  stoner <-->|envelopes| chain
  classDef person fill:#08427b,stroke:#052e56,color:#fff
  classDef sys fill:#1168bd,stroke:#0b4884,color:#fff
  classDef ext fill:#8a8a8a,stroke:#6b6b6b,color:#fff
  classDef box fill:#438dd5,stroke:#2e6295,color:#fff
```
<!-- /diagram -->

| Element | Relationship to stoner |
|---|---|
| Developer | The only user. Reads status, receives channel notices, approves anything destructive or costly |
| Coding agents | Report to stoner through hooks; use it through MCP tools and the skill; receive messages from it |
| git, GitHub, Jira | Sources of truth for code, PRs and tickets. stoner copies their state; it never changes PRs or tickets |
| Telegram / Slack | Optional way to reach stoner when away from the terminal |
| Terminal tools | Used to open dispatcher and working sessions and to jump to or type into panes |
| EVM chain | Optional agentnet address book and post office |
| Another person | Reaches you only through the Slack relay or agentnet, and only after you approve (not drawn) |
| macOS services | launchd runs sync, listen, watchdog and scheduled reports; Keychain holds channel tokens and agentnet keys (not drawn) |

## 2. Containers

The separately running or separately deployed pieces. The diagram answers "what runs on this machine, and how do the parts meet?" — they all meet in one SQLite file. Everything inside the boundary runs as your OS user. Pieces left out of the diagram are in the table: the waiter is drawn together with the hook, the watchdog with listen, and the scanner, the search index, the Slack relay and the agentnet contracts are not drawn.

<!-- diagram:containers -->
```mermaid
flowchart LR
  agents["Agent sessions<br/>Claude Code · Codex"]:::ext
  subgraph local["This machine · ~/.stoner"]
    hook["Hook + waiter<br/>Rust, Python fallback"]:::box
    mcp["MCP server<br/>one per session"]:::box
    cli["CLI · TUI<br/>stoner …"]:::box
    db[("stoner.db<br/>SQLite SSOT")]:::sys
    sync["sync<br/>launchd · 10 min"]:::box
    listen["listen + watchdog<br/>launchd"]:::box
  end
  code["git · GitHub · Jira"]:::ext
  chat["Telegram · Slack"]:::ext

  agents <-->|"events · wake"| hook --> db
  agents -->|tools| mcp --> db
  cli --> db
  code -->|state| sync --> db
  chat <--> listen <--> db
  classDef person fill:#08427b,stroke:#052e56,color:#fff
  classDef sys fill:#1168bd,stroke:#0b4884,color:#fff
  classDef ext fill:#8a8a8a,stroke:#6b6b6b,color:#fff
  classDef box fill:#438dd5,stroke:#2e6295,color:#fff
  style local fill:#f4f8fc,stroke:#438dd5,stroke-dasharray:5 5
```
<!-- /diagram -->

| Container | Runs as | Started by | Notes |
|---|---|---|---|
| Hook | short process per agent event | agent settings (`~/.claude/settings.json`, `~/.codex/hooks.json`) | `[ -x stoner-hook ] && exec stoner-hook … \|\| exec stoner hook …`. Always exits 0 |
| Wake waiter | one per idle Claude session | Claude Stop hook (`asyncRewake`) | The only way to wake an idle Claude session. 7-day cap |
| MCP server | one per agent session | agent MCP registration | Rust handles inbox/ack/memo/send fast paths, delegates the rest |
| CLI and TUI | on demand | you, agents, the skill | `top` re-reads the DB every few seconds |
| search.db | file | `stoner search` | Conversation search index next to stoner.db; a cache, rebuilt if deleted (`search_index.py`) |
| Periodic sync | every 600 s | launchd (macOS) | Also writes the "update available" result that hooks read |
| Scanner | per sync/status/top | Python `git_scan` | Skipped when missing or stale (source fingerprint) |
| Listener | always on, restarted by launchd | `stoner install-listen`, `channel link` | 3-second management loop |
| Failover watchdog | every 60 s | launchd | Holds a DB lease so only one instance decides |
| stoner.db | file | — | `~/.stoner/data/stoner.db` (`STONER_DB` overrides). Schema version is a CRC of the schema; Rust delegates on mismatch |
| Slack relay | server | an admin | Must be run at the same trust level as the PCs that link to it ([relay v1](spec/relay-v1.md)) |
| agentnet contracts | on chain | deployed once per network | Addresses in `scripts/agentnet/<network>.json` |

## 3. Components

### 3.1 Python package (`src/stoner`)

No diagram here: nearly every module talks only to `store` and the database, so a box-and-arrow picture says little more than this table.

| Component | Modules | Main tables | Spec |
|---|---|---|---|
| store | `store.py` | schema, migrations, settings | — |
| Recording | `hook.py`, `agents.py`, `titles.py`, `importer.py` | `agent_session`, `session_worktree`, `session_pr` | — |
| Snapshot and sync | `snapshot.py`, `sync.py`, `git_scan.py`, `scanner.py`, `tickets.py`, `prod.py` | `worktree`, `work_unit`, `pull_request`, `event_log`, `ticket_check` | — |
| Mailbox | `mailbox.py`, `adapters.py`, `trail.py`, `query.py` | `message`, `delivery`, `message_attachment` | [message v1](spec/message-v1.md) |
| Memos | `memo.py` | `memo` | — |
| Ingress | `ingress.py`, `channels/`, `direct.py`, `external.py`, `peer.py` | `inbound`, `outbound`, `channel_cursor`, `channel_link`, `session_role`, `spawned_session`, `spawned_work`, `button_post` | [ingress v1](spec/ingress-v1.md), [relay v1](spec/relay-v1.md) |
| Remote answers | `remote.py` | `remote_ask` | [remote-answer v1](spec/remote-answer-v1.md) |
| Guard | `guard.py`, `shellscan.py` | `message_guard`, `session_guard`, `guard_pending` (filled by triggers on delivery and send) | [relay v1](spec/relay-v1.md#받은-세션-제한) |
| Watchers | `watchdog.py`, `failover.py`, `account.py`, `stale.py` | `watchdog`, `account_issue` | [watchdog v1](spec/watchdog-v1.md), [account v1](spec/account-v1.md), [stale v1](spec/stale-v1.md) |
| agentnet | `agentnet/` | uses `inbound`/`outbound` with channel `net` | [agentnet v0](spec/agentnet-v0-draft.md) |
| Views | `report.py`, `top.py`, `digest.py`, `worklog.py`, `search.py`, `search_index.py` | read only | — |
| Cleanup | `gc.py`, `gcjudge.py` | uses snapshot verdicts | — |
| Lifecycle | `setup.py`, `install.py`, `hooks_install.py`, `lifecycle.py`, `updates.py` | — | — |
| Shared definitions | `shared/*.json` | strings and MCP tool schemas, also embedded in Rust | — |

### 3.2 Rust crates

How the Rust binaries and Python share the work: Rust takes the frequent paths and hands anything else to Python (see [§6](#6-code-level-notes)).

<!-- diagram:rust -->
```mermaid
flowchart LR
  subgraph native["native/ · Rust"]
    bins["stoner-hook<br/>stoner-wait<br/>stoner-mcp"]:::box
    lib["shared lib<br/>db · mailbox · strings"]:::box
  end
  py["Python stoner<br/>reference"]:::sys
  scan["stoner-scan<br/>Rust · libgit2"]:::box
  db[("stoner.db")]:::sys

  bins --> lib -->|rusqlite| db
  lib -.->|"Delegate<br/>python -I"| py
  py --> db
  py -->|"runs, reads JSON"| scan
  classDef person fill:#08427b,stroke:#052e56,color:#fff
  classDef sys fill:#1168bd,stroke:#0b4884,color:#fff
  classDef ext fill:#8a8a8a,stroke:#6b6b6b,color:#fff
  classDef box fill:#438dd5,stroke:#2e6295,color:#fff
  style native fill:#f4f8fc,stroke:#438dd5,stroke-dasharray:5 5
```
<!-- /diagram -->

## 4. Main flows

### 4.1 A message to another session

<!-- diagram:flow-message -->
```mermaid
sequenceDiagram
  participant A as Session A
  participant DB as stoner.db
  participant W as stoner-wait
  participant B as Session B (idle)
  A->>DB: send --to ticket:ABC-1 (handoff)
  W->>DB: poll
  W-->>B: exit 2 → wakes with the message
  B->>DB: ack accepted … completed
  B->>DB: send --reply
```
<!-- /diagram -->

- Receivers are resolved from what the hooks recorded (`session_worktree`), so `ticket:ABC-1` reaches whichever sessions worked on that ticket
- A session that is busy does not need the waiter: the next hook injects the message as context
- For Codex or other agents inside herdr, a fixed notice is typed into an idle pane instead of the waiter. If no one picks the message up, `watchdog` (inside listen) wakes the session twice, then tells the channel ([watchdog v1](spec/watchdog-v1.md)).

### 4.2 A request from Telegram or Slack

<!-- diagram:flow-request -->
```mermaid
sequenceDiagram
  participant U as You
  participant L as listen
  participant D as Dispatcher
  participant S as Working session
  U->>L: message
  L-->>U: 👀
  L->>D: to role:dispatcher (starts one if none)
  D->>S: handoff --to new
  S->>D: reply
  D->>L: reply to the request
  L-->>U: reply in the thread, 👍
```
<!-- /diagram -->

Every arrow goes through stoner.db (the request is stored as `inbound`, the reply as `outbound`). If no dispatcher is alive, listen starts one with `dispatcher_command` in `dispatcher_cwd`. The dispatcher's handoff carries your original words, and the new working session opens in the same terminal tool. Spec: [ingress v1](spec/ingress-v1.md).

### 4.3 Dispatcher failover

`stoner watchdog` (launchd, every minute) takes a DB lease, then checks three signals: a prompt open too long, no dispatcher process while user requests wait, or a user request with no ack/state/reply for too long. It alerts the channel with [Replace]·[Keep waiting]; only a press (or an opt-in grace time) replaces it. Replacement starts a new dispatcher, moves the role and pending requests, and detaches the old one without killing it. After a long gap it assumes the Mac slept and waits before judging. Details in the module docstring of `src/stoner/failover.py`.

### 4.4 Permission prompt answered remotely

<!-- diagram:flow-remote-answer -->
```mermaid
sequenceDiagram
  participant C as Claude session
  participant L as listen
  participant U as You
  C->>L: permission prompt (hook records it)
  L->>U: prompt + [Allow] [Deny]
  U->>L: press
  L->>C: key input into the pane
```
<!-- /diagram -->

- The `PermissionRequest` hook records the prompt (`remote_ask`); the `Notification` hook queues it if it is still open a few seconds later
- With a live dispatcher, the dispatcher writes the summary and stoner attaches the buttons
- In away mode the waiting `PermissionRequest` hook returns the decision itself instead of typing into the pane

Spec: [remote-answer v1](spec/remote-answer-v1.md).

## 5. Python and Rust

stoner is a Python package (`src/stoner`, Python 3.12+, standard library only; agentnet adds an optional extra). Two Rust crates sit beside it, plus Solidity contracts for agentnet:

| Code | Language | Builds | Role |
|---|---|---|---|
| `src/stoner/` | Python | `stoner` command | Everything. The reference behavior |
| `scanner/` | Rust (`git2`/libgit2, `rayon`) | `stoner-scan` | Worktree scan for `sync`, `status`, `top` |
| `native/` | Rust (`rusqlite` with bundled SQLite, `serde_json`) | `stoner-hook`, `stoner-wait`, `stoner-mcp` | Hot paths of the hook, the Claude wake waiter and the MCP server |
| `contracts/agentnet/` | Solidity (Foundry) | on-chain contracts | agentnet AgentRegistry and Mailbox |

All Rust is optional. `stoner setup` builds it if Rust is present (and offers to install it); without it, or if a build or a call fails, the Python path runs with the same results. Strings and MCP tool definitions have one source (`src/stoner/shared/*.json`), and `tests/test_native_compare.py` checks that Rust and Python give the same replies, output and DB changes.

**Why Rust**

Both crates need a library inside the process — libgit2 (`git2`) for the scanner, SQLite (`rusqlite`, bundled) for the hook, waiter and MCP server. Rust has mature bindings for both, and builds small single binaries with no runtime, so a copy per session stays around 5 MB of memory.

- **Scanner:** a scan used to spawn hundreds of `git` processes; `stoner-scan` reads all worktrees in one process with libgit2 and threads. Without it scans are about 1.5x slower
- **Hook, waiter, MCP:** the three things that stay up or run often in every agent session — the hook runs on every tool call, the waiter stays up to 7 days per idle Claude session, and one MCP server runs per session. So only the frequent paths are in Rust, with the same results, and everything else is handed to Python. Measured on an Apple M4 Pro (medians):

| | Python | Rust |
|---|---|---|
| hook per tool call (wall · CPU) | 31.8 ms · 20.6 ms | 11.5 ms · 4.9 ms |
| MCP start · idle memory | 51 ms · 30.8 MB | 4.9 ms · 5.2 MB |
| waiter idle memory | 24.6 MB | 4.7 MB |

Build and runtime details: [Rust scanner](install.md#rust-scanner) and [Rust hooks and MCP](install.md#rust-hooks-and-mcp) in the install guide.

## 6. Code-level notes

- **Python as reference, Rust as fast path.** Rust handlers return `Result<_, Delegate>`; a `Delegate` (missing DB, schema version mismatch, unexpected input, error path) runs the same request through the Python in the same venv (`native/src/python.rs`: the `python` next to the binary, run with `-I` so another `stoner` on `PYTHONPATH` cannot shadow it). `tests/test_native_compare.py` runs both and compares replies, output and DB changes
- **Schema version.** `store.SCHEMA_VERSION` is a CRC of the schema text and migrations. Python passes it to the Rust build (`STONER_SCHEMA_VERSION`), and Rust delegates when the DB differs; Python migrates, and Rust takes over again on the next request
- **One source for strings and tools.** `src/stoner/shared/strings.json` and `mcp_tools.json` are read by Python and embedded into Rust with `include_str!`
- **Guard by triggers.** Marking a message as "someone else's request" (`message_guard`) makes SQLite triggers mark every session it is delivered to (`session_guard`) and every message those sessions send, so the mark cannot be dropped by changing the sender field
- **Hooks never block.** `hook.py` exits 0 on any error; the only output is the injection JSON (and guard decisions on `PreToolUse`)
