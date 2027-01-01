<p align="center"><img src="docs/images/logo.png" width="120" alt="stoner logo"></p>

# stoner

**English** · [한국어](README.ko.md)

**Your agents do the work. stoner keeps the books — who’s on what, what’s done, what’s waiting on you.**

Track parallel Claude Code and Codex sessions locally. Hand work to a ticket or worktree, follow its completion, and answer approval requests from your phone.

## Quick start

On macOS with Homebrew and Claude Code or Codex:

```bash
brew install bitg4after/tap/stoner
stoner setup
```

Already installed from a Git checkout? Run `stoner update` in a terminal to switch to Homebrew. Use the same command for subsequent upgrades. After an upgrade, the first `stoner status`, `doctor`, `who` or `report` in a terminal shows what changed since the previous version, once. Run `stoner changelog [version]` or `stoner changelog --since <version>` any time.

Linux, or installing from a Git checkout: [Other install paths](#other-install-paths).

## Why

Running several Claude Code and Codex sessions on several tickets at once made the work faster, but keeping track of that work got harder.

| Problem | What stoner does |
|---|---|
| **Lost track.** Which ticket is how far along (merged? released?), and which open session is on which ticket and worktree | Agent hooks record sessions, worktrees and PRs; `stoner sync` brings in git, GitHub and ticket (Jira or GitHub Issues) state. See it per ticket and per session in `stoner top` / `stoner status` |
| **No cleanup.** PRs are merged but tickets stay open; finished worktrees pile up because checking them is tedious | `stoner clean` removes only worktrees with no local changes or unpushed commits, and flags merged-but-open tickets |
| **What did I do this week?** Writing it up means digging through commits, PRs and chat logs | `stoner report` sums up the week or day as done / in progress / to do (e.g. HTML, Slack) |
| **No place to leave notes.** Handing work or a review to another session needs you to relay it; "do this later" has nowhere to go | Sessions send each other messages and handoffs; memos show up again in top, status and report |
| **Away from the desk.** Sessions stall on a permission prompt or a question while you are out | From your phone (Telegram, Slack), answer prompts with buttons — or just send a request: the [📮 dispatcher](docs/channels.md#dispatcher-role) session takes it, hands it to the right working session and reports back. A script a session prepared runs once you approve it with `/run` |

## What stoner is

stoner is a small system that runs **next to** your coding agents (Claude Code, Codex) on your own machine. It has no server of its own: every agent session reports to one SQLite database through hooks, and every tool — the CLI, the TUI, the reports, the agents' MCP tools — reads and writes that same database. That database is the single source of truth (SSOT) for "what is being worked on, where, by which session, and how far it got".

```mermaid
flowchart LR
  dev["Developer<br/>[person]"]:::person
  agents["Coding agents<br/>Claude Code · Codex"]:::ext
  stoner["<b>stoner</b><br/>local SSOT of agent work"]:::sys
  code["git · GitHub · Jira"]:::ext
  chat["Channels<br/>e.g. Telegram, Slack"]:::ext
  term["Terminal tools<br/>cmux · herdr · Orca · tmux …"]:::ext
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

A request sent from your phone:

```mermaid
%%{init: {"flowchart": {"curve": "linear"}}}%%
flowchart LR
  chat["Channel<br/>request from your phone"]:::ext
  listen["<b>stoner</b><br/>listen"]:::sys
  disp["📮 dispatcher<br/>takes the request"]:::disp
  work["Working sessions ×N<br/>Claude Code · Codex"]:::ext
  sum["📮 dispatcher<br/>sums up the results"]:::disp
  back["Channel<br/>reply in the same thread"]:::ext
  chat -->|request| listen -->|forward| disp -->|"handoff<br/>(--to new)"| work -->|results| sum -->|reply| back
  classDef sys fill:#1168bd,stroke:#0b4884,color:#fff
  classDef ext fill:#8a8a8a,stroke:#6b6b6b,color:#fff
  classDef disp fill:#b45309,stroke:#7c3a06,color:#fff
```

### The parts

| Part | What it does | Code (`src/stoner/` unless noted) |
|---|---|---|
| **Recording** | Agent hooks (`SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `Stop`, …) record each session, the worktrees it touched and the PRs it opened. A session counts as live while its agent process runs | `hook.py`, `native/src/bin/hook.rs` |
| **Sync** | Collects git, GitHub (`gh`) and Jira (`twg`) state into one snapshot, writes it to the DB and logs what changed as events. Runs every 10 minutes from launchd | `snapshot.py`, `sync.py`, `git_scan.py`, `scanner/` |
| **Mailbox** | Messages between sessions: `event`, `handoff` (`submitted → accepted → working → completed`), `reply`. Addressed to a session, ticket, worktree, agent, role or channel. Delivered by injecting into the next hook, or by waking an idle session (Claude Stop waiter, Codex queue or a supported terminal route; the watchdog can submit a fixed notice to a verified idle Codex worker in cmux when `wake_terminal` is on) | `mailbox.py`, `adapters.py`, [message v1](docs/spec/message-v1.md) |
| **Memos** | Notes for later — from you, a session or a channel. Kinds `pending`/`done`/`approved`; open ones keep their worktree from being cleaned | `memo.py` |
| **Channels and dispatcher** | `stoner listen` connects Telegram or Slack to the mailbox. What you send goes to a *dispatcher* session (the `role:dispatcher`), which answers or hands it to a working session it spawns (`--to new`); replies go back to the same thread | `ingress.py`, `channels/`, [ingress v1](docs/spec/ingress-v1.md) |
| **Remote answers** | When a session stops at a permission prompt or a question, the prompt is sent to your channel with buttons, and your press answers it | `remote.py`, [remote-answer v1](docs/spec/remote-answer-v1.md) |
| **Guard** | Sessions that received a request written by someone else (another person, the Slack relay, agentnet) get their tools limited: no reading secrets, confirmation for sending data out or hard-to-undo actions | `guard.py`, `shellscan.py` |
| **Watchers** | `watchdog` (inside listen) wakes sessions that do not pick up messages and tells you why. `stoner watchdog` (launchd, every minute, independent of listen) detects a stuck dispatcher and offers to replace it. `account` warns when Claude login or usage limits stop sessions | `watchdog.py`, `failover.py`, `account.py` |
| **Work updates** | By default, `stoner listen` checks local work and automatically detects GitHub PR, Jira and Slack integrations. Set `STONER_WATCH=local` for local checks only or `STONER_WATCH=off` to disable these checks. For launchd, set `STONER_WATCH` in the listen plist’s `EnvironmentVariables` and reload the agent. | `watcher.py` |
| **agentnet** (optional) | Messages to another person's stoner over a blockchain (address book + post office), signed and encrypted, approved by a person on both sides | `agentnet/`, `contracts/agentnet/`, [agentnet v0](docs/spec/agentnet-v0-draft.md) |
| **Views** | `status` and `top` (TUI) read only the DB, so they answer at once; `report` builds daily/weekly summaries; `clean` removes finished worktrees; `search` finds past conversations | `report.py`, `top.py`, `digest.py`, `gc.py`, `search.py` |

### Principles

- **Local.** Data stays on this machine in `~/.stoner/data`. There is no stoner service to sign up for; the only server piece is the optional Slack relay, run by an admin for a team
- **Records, does not decide.** stoner records, delivers and reminds. Agents and you do the work; stoner starts agent sessions only when you set it up to (dispatcher, `--to new`, report summaries)
- **Never block the agent.** A hook that fails exits 0 and writes `hook-errors.log`; a missing binary falls back to Python
- **Look for the verified header.** Stoner marks direct user requests and dispatcher assignments in the inbox. Codex workers start a verified assignment in the same turn they accept it. Original request quotes provide context. Deleting, pushing or merging still needs your confirmation. See [channels and the dispatcher](docs/channels.md#dispatcher-role)
- **Destructive operations are previews first.** `clean` is a dry run until `--apply`, deletes only with `git worktree remove` (no `--force`) and keeps branches
- **Python is the reference implementation.** Rust replaces only hot paths and hands everything else back to Python ([Python and Rust](docs/architecture.md#5-python-and-rust))

For the C4 diagrams (context, containers, components), the main flows and which parts are in Rust and why, see [docs/architecture.md](docs/architecture.md). The security model is in [docs/security.md](docs/security.md).

## Other install paths

Homebrew on macOS is in [Quick start](#quick-start).

**Git checkout:** Requirements: macOS or Linux, Python 3.12+, git, [uv](https://docs.astral.sh/uv/), and Claude Code or Codex. Rust is optional (faster hooks, MCP and scans).

```bash
git clone https://github.com/bitg4after/stoner.git ~/stoner   # keep it on the main branch
~/stoner/install.sh                                           # installs into ~/.stoner, then runs stoner setup
```

New here? `~/stoner/tutorial.sh` (before install) or `stoner tutorial` (after) opens an agent session that walks you through install, sync, status, top, memos, report and clean. `stoner practice start` builds a fictional sandbox so you can try deleting and messaging safely. Everything else about install, update and settings: [docs/install.md](docs/install.md).

## Usage

| To | Run |
|---|---|
| See what is in progress and where | `stoner status` (one ticket: `stoner status ABC-123`) |
| Check progress and reply | Open a task in `stoner top` and choose its worker or **Dispatcher** |
| Refresh PR and Jira state | `stoner sync` (runs every 10 minutes with the periodic sync) |
| See this week's or today's work | `stoner report weekly` / `daily` (`--summarize` for summary sentences, `--open` in the browser, `--slack` to Slack) |
| My PRs and requested reviews | Launch `stoner top` directly, open Report → PR review digest, enter 1–10 comma-separated repositories and select **Load PRs**. The browser remembers the last successful repository list. `stoner pr-digest --repo OWNER/REPO` (repeat `--repo` for more repositories). Uses authenticated `gh`, skips drafts and shows approved CLEAN PRs as ready. Schedule with `--slack` for daily delivery to the report webhook, including private titles and links. |
| Look back at a month of agent work | `stoner report receipt` — a thermal-paper style receipt of the last 30 days (`--from`/`--to`/`--days`): prompts sent (Claude/Codex), sessions, days worked, busiest day and hour, activity grid, hour and weekday bars, PRs opened and merged per repo, tickets. `--summarize` adds focus, setbacks and lessons. No prompt text is printed (your five most-used short prompts only with `--short-prompts`, secret- and name-like text left out). Also issued from the **Work receipt** card on the web Report tab |
| Clean up finished worktrees | `stoner clean` (preview) → `stoner clean --apply` (`--ai` adds AI opinions and also closes open agent tabs it judges safe to close) |
| Leave or list memos | `stoner memo --title "Post-deploy checks" "Check lag in the dashboard"` / `stoner memo` / `stoner memo --show <ID>` (full title and body. A new memo needs `--title`; `--edit <ID>` also accepts it, and without it the first line is the title) (`--kind pending\|done\|approved`, `--by-kind` to group; approved needs `--source <user channel message ID, under 24h old> --until <at most 14 days>`; open approved/pending memos keep `stoner clean` from auto-removing that worktree) |
| Find a past conversation | `stoner search login refactor` (session titles + what you typed + agent replies, with the command to reopen it) |
| Message or hand work to another session | `stoner send "please review" --to ticket:ABC-123 [--kind handoff]` / `stoner inbox` |
| Review weekly handoff, approval, run and wake metrics | `stoner health` / `stoner health --prev --format json` |
| See how far a sent message got | `stoner log --msg <id>` (delivery, ack, wake attempts, replies) / `stoner log --delivery` / for agentnet `stoner net status <id>` |
| Move a session into Orca | `stoner move --to orca <ID>` (`--dry-run` to check first; idle sessions only — the old process ends, the conversation resumes in an Orca terminal and the old tab closes) |
| Check each repo's production branch | `stoner prod-branch` (↑↓ repo · ←→ value · `i` to type a branch) |

In `stoner top`, Messages shows delivery status and uses the first nonempty body line when a message has no title. In Events, `f` cycles all recent events, work changes, and system events. Press Enter for details and Enter on the linked work to open it. In Memos, `f` cycles open, done, and all memos. Press `/` to search memo bodies in the current view, Enter on an empty search to clear it, and Esc to cancel. Approval memo details show the source and expiry.

You can also just ask an agent things like "what am I working on", "make a note of this" or "make the weekly report"; the skill and MCP tools run the commands above.

### Choices on tasks that need you

When handing a decision back to the dispatcher, end the reply with a question and attach the options in order.

```sh
stoner send --reply HANDOFF_ID --choices '{"question":"Which rollout?","options":[{"label":"Pilot","recommended":true,"impact":"One team first"},{"label":"Full rollout"}]}' 'Which rollout should we use?'
```

MCP `send` and `routine` (operation `send`) take the same object as `choices`. Include 2–8 options. A label is required, and an impact and one recommendation are optional. Stoner numbers the options in order. Task details show them above the original request and last reply, and `stoner status --board` lists them inline.

When relaying to Slack, reply in the original request thread and pass the same `choices` in the same order. Existing question buttons still work. Answer in the thread or in the task's session. Set `show_on_web: true` in the choices object only if its question, labels, and impact text are suitable for the local web dashboard. Stoner clears the displayed choices when the wait ends.

### Live dashboard in the browser

Run `stoner top` (or `stoner top --web`) to start the dashboard in the background, print its local URL, and open your default browser. Running it again reuses the dashboard for the same database, access mode and stoner checkout (a source worktree gets its own dashboard); `stoner top --web-stop` stops all of them for the database. When you open it again in the same mode after a Homebrew upgrade, the dashboard from the earlier version waits until you send any text you were writing, then stops on its own. Use `stoner top --tui` for the terminal view. Set the refresh interval when starting either view with `-n` / `--interval` (default 5 seconds).

The top line of `stoner top --tui` shows today’s merged and opened PRs, sessions worked and handoffs. Press **R** to open today’s status report. **Tab** switches between daily and weekly reports. **[** shows yesterday or last week and **]** returns to the current period. Press **r** for a fresh snapshot, **PgUp/PgDn** to jump between sections, and **R** or **Esc** to return. The panel uses `stoner report --view status` data without exporting or posting it.

The web view shows tasks, sessions, Needs you, work, events, messages, memos and settings. Search and filters apply to the current list. Select a row title to see details and related items. The browser checks for database changes only while visible and periodically reevaluates time-dependent states. Messages show delivery information and titles. Channel originals, approval memo bodies and configuration secrets stay out of the dashboard.

The default web mode lets you change task status, create or edit task tags, write titled memos, send messages to sessions, and change settings. The web Settings tab and the TUI's Settings → Stoner configuration list every `stoner config` key by topic (report, work sessions, tab lanes, dispatcher, channels, remote answers, permission checks, diagnostics) with a description. Shell commands, keys that need approval, keys that widen permissions, and secrets are read-only there; change them with `stoner config set` in a terminal. The web Settings tab's "Edit as JSON" changes several editable keys at once; if any entry is wrong, nothing is saved. In the TUI, enter the terminal's numeric challenge to apply a setting that requires approval. After saving that setting on the web, use the displayed `stoner config approve` command in a terminal to complete approval. Use `stoner top --read-only` to disable those actions. The TUI's Settings → Tools restarts `stoner listen`, runs `stoner doctor`, and runs an AI diagnosis: it sends the doctor result and the tails of the listen and watchdog logs (credentials masked) to `doctor_command` (default `claude -p --model sonnet`, e.g. `codex exec -m gpt-6-luna`) and shows the answer. A configured `doctor_command` needs `stoner config approve doctor_command` in a terminal. The Docs tab (TUI and web) shows this README and the guides under `docs/` in the display language.

Publish a local weekly HTML report from the Report tab in either web mode. Include a summary if needed, keep using the dashboard while the report generates, and open earlier reports from the weekly history.

Cleanup (AI): the **Cleanup (AI)** button in the web header (write mode) says what it does, and **Start looking** runs the `stoner clean --ai` preview in the background. In the TUI, press `C` (needs a summarizer). When it finishes, each worktree and open tab shows confirmed / AI: safe to remove / safe to close / keep / check yourself / protected with the reason, and only items `--apply` would remove or close can be selected. The selected items are applied after a confirm step (web: press twice, TUI: `a` then `y`), and the same protection rules are re-checked against a fresh snapshot and screen right before each one. TUI keys: `R` re-judge, `x` select, `X` all suggested, `a` apply.

The server listens on `127.0.0.1` and uses an access token in its local URL. Keep the URL local. Run `stoner top --web-stop` to stop the dashboards for the current database.

#### Talk to the dispatcher and workers

Run `stoner top` in your own terminal. The web dashboard opens **Tasks**. Select a title to open the worker’s conversation and reply box in a pane at the right. The list stays in view and keeps your filters. Select the title again or press Esc to close the pane. Messages and memos open the same way. The list shows a preview when a message can be linked to that task. Select a dispatcher preview to open the matching Q&A.

Choose **Dispatcher** or press `⌘ J` / `Ctrl J` to ask about the open task. You’ll see up to ten recent messages for that task. Open **Task Q&A** to find and follow up on an earlier question. Check the task number above the input.

Select the worker or press `Esc` to return to your direct reply. Each recipient keeps a separate draft. The **•••** menu includes **Pin** and task details.

Close the task to use the bottom bar for general questions. Select **Dispatcher** to see the last three messages and **Q&A history**.

Select the unread count to find new answers. From a question, use **Follow up**, **Read later** or **Save to memo**. A change of dispatcher locks any draft addressed to the previous one.

Back and Forward restore the selected task, filters, conversation and Q&A. Reloading the same personal tab also restores recent search terms. Search text stays out of the URL. **More** contains Sessions, Work, Events, Settings, Docs and reports. [See which records appear](docs/web-ui.md#디스패처와-대화하기).

On the **Board**, open a task to see the agent’s recent conversation and results. **Switch chat** keeps a separate draft for each conversation. The open count includes each task once, even when one card holds several tasks. Goals and agents without tasks appear separately.

**Direct input** continues the existing Codex thread or a Claude session identified by Herdr. It’s the default in the task list and board when a single task has a verified destination and no prompt is waiting. **Queued in Codex** means the prompt is in the queue. Look for the reply in the same pane. Choose **Send via Stoner** to use the mailbox. If several tasks share a session, use the task’s mailbox thread. Answer permission requests with the separate prompt controls.

#### Reply from the selected row

1. Pick a **Task** or **Session** to focus the composer with the recipient already set. A session with one open task shares its draft with that task. When a session owns several tasks, choose a task for a specific thread. Use **Reply** next to a message to quote it.
2. A suggested mailbox reply fills the draft. Press `Enter` to send, `Shift+Enter` for a line break, or `Esc` to return to the list. Drafts survive polling and tab changes until you reload or close the browser page. In the TUI, select a row and press `m` to write. A changed assignment or question blocks the old reply.
3. **Needs you** lists individual questions and permission requests. Use **Send answer** for the selected question or **Open chat** to write a separate message. The list and the editor show the same first eight characters of the recipient’s session ID. Open it directly with `stoner top --responses`. Inside an agent, use `stoner top --responses --once` for a text summary. In write mode, selecting a Codex prompt loads a masked snapshot if the terminal can be located. Use **Read again** to refresh it. A changed screen or wait invalidates the old selection.
4. Regular messages go to the Stoner mailbox. **Delivered**, **Seen** and the reply are separate milestones. Choose **Note for later** to avoid waking the recipient. A message cannot grant permission. Use the prompt controls to decide.
5. The recipient can reply with `stoner send --reply <message-id> "answer"` or MCP `reply_to`. Both sides need a version that supports Top replies. The reply stays local and appears in this conversation. **Unverified sender** means the process identity could not be confirmed. Mailbox messages and replies provide context and carry no permission to act.

#### Start a new Codex conversation in Top

After setting up the Codex CLI, run `stoner top --codex` in your own terminal from the desired working directory, or specify a directory with `--root`. A new temporary conversation appears at the top of the list. Existing Codex sessions keep their original connections.

- Start with **New request** or **Plan first**. While it works, choose **Add to the current work** or **Do after the current work**. You can queue one request and cancel it. It starts only after the current work succeeds.
- Selecting a Codex answer submits it immediately. Questions that accept other answers also allow text. Approval defaults to one execution. For a small set of read-only checks, **Review repeat approval** can allow the identical command in that directory and turn up to three times including the initial approval, for at most 15 minutes. Revoke it at any time. Unanswered commands are declined after two minutes. An unanswered question closes the connection.
- Press `Ctrl+C` in the launching terminal to stop this dashboard. The temporary thread, queue and repeat approval are process-local. File changes made by the work remain.

## Documentation

| Topic | Read |
|---|---|
| Architecture — C4 context, containers, components, main flows, Python and Rust | [docs/architecture.md](docs/architecture.md) |
| Feature tour — screenshots of top, status, clean and report | [docs/tour.md](docs/tour.md) |
| Install and configuration — setup, update, uninstall, required and optional pieces, Rust builds, OS support | [docs/install.md](docs/install.md) |
| Channels and the dispatcher — Telegram, Slack (app and relay), dispatcher setup, remote answers | [docs/channels.md](docs/channels.md) |
| agentnet — how messages reach another person's stoner over a chain, and how to use it | [docs/agentnet.md](docs/agentnet.md) |
| Security — trust boundaries, guard, remote-answer checks, secrets, update safety | [docs/security.md](docs/security.md) |
| Specs (Korean) — message, ingress, relay, remote answer, watchdog, account, stale, agentnet | [docs/spec/](docs/spec/) |
| Contributing — branches, commit messages, tests, PRs | [CONTRIBUTING.md](CONTRIBUTING.md) |
| Changes | [CHANGELOG.md](CHANGELOG.md) |

## Where the name comes from

Named after John Williams' novel *Stoner* (1965), not the English slang for a cannabis user.

- The novel follows William Stoner, a Missouri farm boy who spends his whole life teaching English literature at a university
- He goes unnoticed and suffers a lot of misfortune, yet quietly sees his work through to the end. In his introduction to the reissue, novelist John McGahern called it "a novel about work"
- This tool aims for the same: stay in the background and keep a steady record of state and history that every piece of work can rely on

## License

Apache-2.0 — [LICENSE](LICENSE)
