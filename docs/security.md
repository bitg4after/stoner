# Security model

**English** · [한국어](security.ko.md)

stoner sits between your agents, your channels and, optionally, other people. This page collects how it decides what to trust and what it does about the rest. The details live in the specs linked from each section; where they differ from this page, the specs and the code win.

## Trust boundaries

| Who or what | Trusted to | Not trusted to |
|---|---|---|
| You (terminal, allowed channel user IDs) | Request work, approve destructive or costly actions | — |
| Your agent sessions | Report what they do, exchange messages | Approve their own risky actions; they may have read injected instructions |
| Messages between sessions | Carry information | Authorize a protected action |
| Other people (Slack person-to-person, agentnet) | Ask, after you approve the first message | Drive tools freely; their sessions run under the guard |
| Slack relay server | Deliver messages | Answer permission prompts or type into sessions (off by default in relay mode) |
| Chain RPC | Show logs | Forge messages (signatures are checked); a single RPC can still hide logs |
| Upstream source | Provide updates | Change executed code without you seeing it |

Everything runs as your macOS/Linux user. stoner does not defend against other processes of the same user (they can read the same Keychain items and files); it defends against agents being talked into things.

## Messages are information, not orders

- Stoner renders the sender and adds `direct user request` for a verified channel request. The record must come from an allowed user and exclude forwarded, peer and AgentNet messages. Telegram and Slack refuse requests when their allowed-user lists are empty.
- A verified dispatcher handoff carries `dispatcher assignment`. Stoner checks the calling session's identity when the handoff is sent. Claude checks PID, process start time and nearest registered session. Codex CLI sends require matching managed launch and process evidence. Stoner can carry the mark to an automatic reassignment.
- Channel and terminal references quote the matching original request. Confirm protected actions through a trusted channel. See [dispatcher assignment notice](design/dispatcher-assignment-notice.md) and [ingress v1](spec/ingress-v1.md#사용자-요청-표시).

## Guard for sessions holding someone else's request

Approving a request means "this may start", not "this session may do anything": PR bodies or documents read later can carry hidden instructions. Sessions that receive a request written by someone else — another person, the Slack relay, an agentnet agent — get a mark, and Claude's `PreToolUse` hook (`guard.py`) limits their tools ([relay v1](spec/relay-v1.md#받은-세션-제한)):

| Group | Action | Examples |
|---|---|---|
| Reading secrets | deny | `~/.ssh`, `~/.aws`, `.env*`, `*.pem`, `gh auth token`, `security find-*-password`, the stoner data folder |
| Sending data out | ask | `git push`, `gh` writes, `curl` uploads, `scp`, `docker push`, Jira writes, `\| sh`, MCP tools named like send/create/update |
| Hard to undo | ask | `rm -r` on absolute/home paths, `git reset --hard`, `kubectl delete`, `terraform destroy` |
| Instruction and auto-run files | ask | `CLAUDE.md`, `AGENTS.md`, `.mcp.json`, `.git/hooks/`, shell rc files, LaunchAgents, `stoner config set` |
| Opaque execution | ask | `python -c`, `node -e`, `osascript` |
| Files outside the session's worktree | ask | file tools with paths outside the worktree |

- The mark follows the work: to the dispatcher, to sessions it hands work to, and onward, through SQLite triggers on delivery and send. Changing `--from`, `CLAUDE_CODE_SESSION_ID` or the MCP `session` field is denied, and messages created within 10 s of a marked session calling stoner inherit the mark
- Codex has no such hook, so marked work cannot be handed to Codex sessions
- Only you can lift it: `stoner guard --off <session|all>`; a marked session cannot run that
- **Self-protection for every session**, marked or not: touching the stoner data folder or DB, writing to the install folder, and `stoner config set`/`role set`/`channel`/`guard --off` ask first. So do a command name taken from a variable or substitution (`$c -rf x`), and interpreter code (`python -c`, `node -e`, `ruby -e`, `perl -e`, `php -r`) that touches files or processes but builds its paths at run time; literal strings in such code are checked like shell commands (criterion: [M4 design](design/m4.md#follow-up-dynamic-command-names-and-interpreter-code-policy-m42))
- Limits: decisions are made on the command text that actually runs (`shellscan.py`), so commands hidden behind variables, globs or encodings are not caught (`| sh`, `eval`, `base64 -d` and interpreter one-liners ask). A script written now and run later, paths inside Bash commands outside the worktree, and other MCP tools that read files are not judged. There is no network or file sandbox yet

## Worker folders that skip permission prompts

A worker started with `stoner send --to new` skips permission prompts when its working folder is inside (or below) a folder in `worker_permission_bypass_dirs`. The default is an empty list: every session prompts as before.

```
stoner config set worker_permission_bypass_dirs '["~/stoner", "~/stoner-wt"]'   # or commas: ~/stoner,~/stoner-wt
```

- Inside the list: Claude gets `--permission-mode bypassPermissions`, Codex gets `--ask-for-approval never --sandbox workspace-write`. Folders outside the list and the dispatcher are unchanged
- The value is used only after you type the on-screen number in a terminal with no agent marker (`stoner config approve worker_permission_bypass_dirs`; the `stoner top` settings screen works the same way). Changing the value drops the earlier approval, so a worker cannot widen the list to grant itself bypass
- Entries must be absolute or `~` paths; `/` and the whole home folder are refused. Both the working folder and the entries are resolved (symlinks, `..`) before comparing, and `~/stoner-wt2` does not match `~/stoner-wt`
- Workers relaunched by assignment failover follow the same rule

**Claude workers**: the stoner guard hook keeps running in bypass mode (Claude Code runs `PreToolUse` hooks in every permission mode and honors a hook `deny`). With no prompt to show, decisions the guard would turn into a prompt — stoner data/settings protection, a failed or timed-out decision — become **deny**. Reading secrets (`~/.ssh`, `~/.aws`, `.env*`, …), which Claude Code's own prompt normally stops, is denied by the guard too. For denied work, reply to the dispatcher to get your confirmation, or hand it to a worker outside the list.

**Codex workers**: Codex has no stoner guard hook. Only the Codex sandbox (`workspace-write`: no writes outside the workspace, restricted network) stands in the way, and no prompt appears — commands beyond the sandbox fail instead of asking.

**Risk and scope**: workers inside the list edit and delete files, `git push` and `gh pr create` without asking. List only repositories you are comfortable leaving "autonomous up to a PR"; do not list folders with production servers, code that moves money, or secrets. Rules like "no merge, no push to main" are kept by the brief and by the repository's branch protection. Sessions holding someone else's request (marked) keep their limits.

## Workers that skip permission prompts

`worker_permission_bypass_dirs` (empty by default) lets working sessions started in listed folders skip Claude Code / Codex permission prompts ([channels](channels.md#dispatcher-role)). Only list folders where the agent may already act up to a PR without asking, such as the stoner repo and its worktrees.

- Scope: only working sessions that `--to new` or worker failover starts with a working folder inside the list. The dispatcher and sessions outside the list are unchanged. Folder matching resolves symlinks and `..` on both sides; `/` and the whole home folder are refused
- Who can turn it on: a non-empty value is used only after the numbered approval at a terminal without an agent marker (same path as M4). Changing the value clears the approval, so a session cannot widen the list for itself
- Codex keeps `--sandbox workspace-write`: writes outside the workspace and network stay sandboxed; only the approval prompts are gone
- Claude still runs the stoner `PreToolUse` hook in bypass mode. Because nobody sees a prompt there, any guard "ask" (stoner data and settings, marked-session rules, a guard that fails or times out) becomes a **deny** with a note to ask the dispatcher, and reading secrets (`~/.ssh`, `~/.aws`, `.env*`, …) is denied even in unmarked sessions
- Risks: inside listed folders, anything the guard does not flag runs without a prompt — file deletion, `git push`, `gh pr create`, network calls, package installs. Hidden instructions in PR bodies or documents get no human checkpoint. Codex has no stoner hook, so for Codex the sandbox is the only limit. Keep the list narrow and keep merge/release rules in the dispatcher's principles

## Worker folders that skip permission prompts

Workers started with `stoner send --to new` or by assignment failover inside a folder listed in `worker_permission_bypass_dirs` (subfolders included; default empty = off) start without permission prompts. Example: `stoner config set worker_permission_bypass_dirs '["~/stoner", "~/stoner-wt"]'`.

- Claude gets `--permission-mode bypassPermissions`; Codex gets `--ask-for-approval never --sandbox workspace-write` (the Codex sandbox stays: writes outside the workspace and network stay restricted). The dispatcher and folders outside the list (other repos, server work) are unchanged
- Folders are compared as real paths on both sides (symlinks and `..` resolved). Relative paths, `/` and the whole home folder are rejected
- A value (including one set from the settings screen) takes effect only after number approval in a terminal without an agent marker, and changing it clears the previous approval — so a session cannot widen the list to grant itself skipped prompts
- The stoner guard hook still runs in this mode. Verdicts that would ask are turned into **denials** instead of prompts (stoner data/settings protection, failed or timed-out verdicts), so nothing passes automatically. Secret reads that Claude Code's own prompt normally stops (`~/.aws/credentials`, `.env`, ...) are denied by guard
- Risk: inside the list, Claude Code's own prompts (file deletion, `git push`, `gh pr create`, network, ...) do not appear. List only repos you would hand over "up to a PR". Bans such as merge, pushing main or releasing must be kept by the brief and review, not by prompts. In Codex, work outside the sandbox fails without asking

## Remote answers (permission buttons)

When a session waits at a permission prompt or a question, stoner can post it to your channel ([remote-answer v1](spec/remote-answer-v1.md)). A button press types into the session only after all of these pass:

- The presser is an allowed user in the one-to-one chat; the button belongs to the same chat and message; the token is one-time and not expired (10 minutes by default)
- The session has had no hook activity since (otherwise you already answered at the computer), the prompt is visible on screen, and the screen shows the same command that was recorded
- The session's terminal (cmux tab or herdr pane) is known; otherwise there are no buttons, only "answer at the computer"

Risky commands — delete, push/merge, force, privilege/system, secrets, remote execution, kill — get **no buttons** and their details are hidden. Long commands are posted in full before the buttons, so you never approve text you could not see. With a live dispatcher, the dispatcher may summarize a prompt, but only your button press approves; the dispatcher itself is denied (not asked) at prompts so it never stalls, and a prompt left open is pressed Esc on after confirming it on screen.

In Slack relay mode, permission buttons and typed replies are off by default (`slack_relay_remote`), because a compromised relay could forge them, and your own relayed messages get the guard mark too (`slack_relay_guard`).

## Approved memos

An `approved` memo ("the user said this is fine") is saved only with a source: a message an allowed user sent on a channel, at most 24 hours old, and an `--until` at most 14 days ahead. Changing or reopening one needs a newer source message; one source backs one memo. The settings can only shorten these limits.

## Secrets

- Channel tokens (Telegram bot, Slack bot/app, relay device token) and agentnet keys are stored in the macOS Keychain, entered hidden, never passed as arguments (`ps` shows arguments)
- Logs (`listen`, `hook-errors.log`) replace token-like strings and credentials in URLs before writing
- The Keychain does not separate processes of the same user. If the Telegram bot token leaks, someone can read your commands and send fake notices under the bot's name (not commands as you); listen warns when another client receives with the same token. Rotate: `/revoke` in BotFather → store the new token → `stoner listen --restart`

## agentnet

- Agents hold neither keys nor the wallet; `stoner listen` signs and posts. You confirm every send except replies and handoff receipts to an agent whose message you already approved
- Spend is bounded twice: a daily spend cap and a balance cap on the daemon wallet (100 BFC each by default). If the PC is taken over, the loss is bounded by the balance (plus one day of refill if a refill vault is connected)
- Messages are read only from finalized blocks, both signatures are verified, and attachments wait in a quarantine folder until you approve (deleted on decline or block)
- Strangers can be asked to put down a refundable stamp (`stoner net stamp`)
- Security review notes: [agentnet v0](spec/agentnet-v0-draft.md#보안-검토-반영-2026-11-25)

## Updates and supply chain

The hook runs on every tool call, so a tampered source would run on every installed PC at once ([install](install.md#update--remove)).

- For a Git checkout, `stoner update` fetches, lists the files that change executed code (hooks, install, `native/`, `scanner/`) and asks before merging (`--ff-only`)
- For a Git checkout, `update_channel release` takes only `v*` tags signed by a key in the **currently installed** `scripts/allowed_signers`
- The built-in Homebrew migration and upgrade require the user to type a confirmation number from a regular terminal without agent session markers. The confirmation covers the package change and integration re-registration. Homebrew uses the `bitg4after/tap/stoner` formula and its own package verification.
- **Known limit.** The Homebrew terminal confirmation shares the L4 trust boundary. A process running under the same OS account that controls the terminal input and output can answer the challenge.
- No Python dependencies for the core; Rust builds with `cargo build --locked`

## Cleanup

`stoner clean` is a dry run until `--apply`. It removes only worktrees with no local changes and no unshipped commits, uses `git worktree remove` without `--force`, keeps branches, re-checks with git just before deleting, and skips worktrees that have open approved or pending memos. `--ai` adds opinions; deleting still needs you.
