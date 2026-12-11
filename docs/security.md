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

## Remote answers (permission buttons)

When a session waits at a permission prompt or a question, stoner can post it to your channel ([remote-answer v1](spec/remote-answer-v1.md)). A button press types into the session only after all of these pass:

- The presser is an allowed user in the one-to-one chat; the button belongs to the same chat and message; the token is one-time and not expired (10 minutes by default)
- The session has had no hook activity since (otherwise you already answered at the computer), the prompt is visible on screen, and the screen shows the same command that was recorded
- The session's terminal (cmux tab or herdr pane) is known; otherwise there are no buttons, only "answer at the computer"

Risky commands — delete, push/merge, force, privilege/system, secrets, remote execution, kill — get **no buttons** and their details are hidden. Long commands are posted in full before the buttons, so you never approve text you could not see. With a live dispatcher, the dispatcher may summarize a prompt, but only your button press approves; the dispatcher itself is denied (not asked) at prompts so it never stalls, and a prompt left open is pressed Esc on after confirming it on screen.

The web dashboard (`stoner top`, write mode) can also allow or deny permissions from **Needs you**, through the same path. The web is guarded by loopback, Host and Origin checks and a token, but the token file is readable by agents running as the same user — so an agent could approve its own prompt; this is an accepted trade-off (user decision). For risky commands the web, being this computer's screen, shows the command (secrets masked) and needs you to type "allow". Web permission answers are logged as `web_approval` events. If this causes trouble, a native OS confirmation step will be added. To turn web actions off, use `stoner top --read-only`.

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

`stoner clean` is a dry run until `--apply`. It removes only worktrees with no local changes and no unshipped commits, uses `git worktree remove` without `--force`, keeps branches, re-checks with git just before deleting, and skips worktrees that have open approved or pending memos. `--ai` adds opinions; deleting still needs you. The open agent tabs `--ai --apply` closes are only those the AI marked safe to close; tabs that are working, at a permission prompt or question, the dispatcher, this tab, or running another program are kept without asking the AI, and the screen is re-read right before closing. Screen text is masked for secrets before it goes to the summarizer.
