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
- `stoner send --kind handoff --scope push,pr --ref '#<id>'` records an approval scope: work-branch push and PR creation for the whole task. Stoner records it only for a verified dispatcher whose `--ref` matches a channel or terminal original request that is still open (channel request not finished or expired; terminal input within the message lifetime), and adds an `approval scope` line under that handoff only while it carries `dispatcher assignment`. There is no value for merge, release, default-branch or force push. A launch outside the work folder with a scope is refused instead of becoming a one-time approval card, which could not carry the scope. An automatic reassignment carries over the refs and the recorded scope of the original handoff, nothing more. The scope is left out, so the new session asks again, once a session that held the task has received anything since. Kind, sender and text do not matter: a handoff for other work counts, and so do channel answers and web input that stoner typed in. Only stoner's own notices and what the session itself sent are left out, and when stoner cannot tell, it counts as received. Text typed directly into the tab is not recorded, so it cannot be counted. The newest words of the dispatcher or the user about the task are quoted, the rest are listed by ID. The mark for another person's request carries over from every quoted message. Bypass-mode guards and Codex permission prompts are unchanged.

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
- The Codex `PreToolUse` hook does not apply these limits (it only delivers mail, denies the broad kills below, and denies typing into other tabs while Top approves with a button), so marked work cannot be handed to Codex sessions
- Only you can lift it: `stoner guard --off <session|all>`; a marked session cannot run that
- **Self-protection for every session**, marked or not: touching the stoner data folder or DB, writing to the install folder, and `stoner config set`/`role set`/`channel`/`guard --off` ask first. So do a command name taken from a variable or substitution (`$c -rf x`), and interpreter code (`python -c`, `node -e`, `ruby -e`, `perl -e`, `php -r`) that touches files or processes but builds its paths at run time; literal strings in such code are checked like shell commands (criterion: [M4 design](design/m4.md#follow-up-dynamic-command-names-and-interpreter-code-policy-m42))
- **No broad kills** (every Claude and Codex session, marked or not, in every permission mode): `pkill`, `killall`, `kill` with target -1 (`kill -9 -1`) and killing pgrep output directly (`kill $(pgrep …)`, `pgrep … | xargs kill`) can end other sessions and apps, so they are denied with advice to save the PID at launch and use `kill <PID>` (`guard_broadkill.py`). On macOS `pkill` reads options placed after the pattern as more patterns. `pkill [-SIGNAL] -P <PID>` without a pattern is allowed only when the PID is a number above 1, a plain variable (`$run`, `$!`, `$$`) or `$(cat <file>)`; `$PPID` and pgrep or ps output are denied. Scripts, interpreter code, ssh, names or PIDs held in variables (including `P=1; pkill -P $P`), and text typed into a shell Codex already started are not covered
- Limits: decisions are made on the command text that actually runs (`shellscan.py`), so commands hidden behind variables, globs or encodings are not caught (`| sh`, `eval`, `base64 -d` and interpreter one-liners ask). A script written now and run later, paths inside Bash commands outside the worktree, and other MCP tools that read files are not judged. There is no network or file sandbox yet

## Worker folders that skip permission prompts

A worker started with `stoner send --to new` skips permission prompts when its working folder is inside (or below) a folder in `worker_permission_bypass_dirs`. The default is an empty list: every session prompts as before.

```
stoner config set worker_permission_bypass_dirs '["~/stoner", "~/stoner-wt"]'   # or commas: ~/stoner,~/stoner-wt
```

- Inside the list: Claude gets `--permission-mode bypassPermissions`, Codex gets `--ask-for-approval never --sandbox workspace-write`. Folders outside the list and the dispatcher are unchanged
- The value is used only after you type the on-screen number in a terminal with no agent marker (`stoner config approve worker_permission_bypass_dirs`; the `stoner top` settings screen works the same way). Changing the value drops the earlier approval, so a worker cannot widen the list to grant itself bypass
- Entries must be absolute or `~` paths; the home folder and any folder above it (`/`, `/Users`) are refused. Both the working folder and the entries are resolved (symlinks, `..`) before comparing, and `~/stoner-wt2` does not match `~/stoner-wt`
- Workers relaunched by assignment failover follow the same rule

**Claude workers**: the stoner guard hook keeps running in bypass mode (Claude Code runs `PreToolUse` hooks in every permission mode and honors a hook `deny`). With no prompt to show, decisions the guard would turn into a prompt (sessions that received another person's request) become **deny**. A call the guard could not judge (time limit passed, database locked, an error inside the check, Python could not start) is also **denied** in this mode, with the reason, because no prompt would follow; other sessions get no answer and Claude Code decides. Not covered: the hook itself fails to start, or the time limit passes before it has read the call. Since 0.2.9, stoner data/settings protection gives no answer. Things Claude Code's own prompt would normally stop are denied by the guard too (`guard_bypass.py`; the native hook hands every bypass call to it): reading secrets (`~/.ssh`, `~/.aws`, `.env*`, …); writing or deleting outside the work folder (session worktree and cwd; temp folders allowed) through file tools, redirects, `rm`, `mv`/`cp` targets, `sed -i`, `tee`, `git -C <outside>`; writing agent instructions and settings (`~/.claude`, `~/.codex`, shell rc files, `.git/hooks`, `CLAUDE.md`, …) or the stoner install, even inside the work folder; `gh pr merge`, `gh release`, repository delete/rename; pushing to `main`, `master` or `origin/HEAD`, force push (`--force`, `-f`, `+ref`, `--force-with-lease`) and remote branch deletion. Also denied: remote writes through `gh api` (non-GET methods, fields, `--input`, graphql mutations); `git config --global`/`--system` and redirecting the config file with `GIT_CONFIG*`; git settings that run commands (`alias.*`, `core.hooksPath`, `core.fsmonitor`, `core.sshCommand`, `include.*`, `filter.*`, … — in any scope, since a worktree's local config is the shared `.git/config`, and through `git -c` too); `gh alias set`, `gh extension install` and unknown gh commands (alias or extension calls); `curl`, `wget`, `tar`, `unzip` writing outside the work folder (including long-option abbreviations like `--outp`/`--dir`, `curl -K`, `wget -e`, `tar -P`, `unzip -:`). Shapes the guard cannot read are denied (deny when unsure): commands it inspects receiving arguments from `xargs`/`parallel`, `env -S`, variables or substitutions in argument positions it judges (`gh api … $A`, `"${ARR[@]}"`, `git push origin "$B"`), and write targets set by a variable (only `$HOME`, `$TMPDIR`, `$PWD` are expanded). Inline interpreter code (`python -c`, `node -e`, …) that touches files or processes (`open`, `os.remove`, `shutil`, `fs`, `os.system`, …) is denied even with literal paths, and so are interpreter code fed through stdin or a heredoc (`python3 - <<EOF`, `… | node`), `osascript -e 'do shell script …'`, and awk programs that run commands or write files (`system()`, `print > f`). `gh pr close --delete-branch`, `gh workflow run` and `gh secret`/`variable set` are denied too. Pushing a work branch (`git push -u origin HEAD`) and `gh pr create` still go ahead. For denied work, reply to the dispatcher to get your confirmation, or hand it to a worker outside the list.

**Limits (Claude workers)**: decisions are made on the command text, so running a script file written earlier (`python x.py`, `bash x.sh`), commands built at run time inside interpreter code, and commands run by settings or aliases that already exist in the repository cannot be stopped in principle. This mode keeps a worker from overstepping by mistake; it is not a sandbox for a hostile worker — list only repositories you would leave autonomous up to a PR.

Known bypasses (fourth review, not blocked — this assumes the user controls the environment directly):
- Interpreters given stdin as a file name: `python3 /dev/stdin <<X`, `/dev/fd/0`, `node`/`perl`/`ruby /dev/stdin`, `awk -f /dev/stdin`, `awk -f -`, and `python3 -m code`, `pdb` or `-i` (run stdin as code)
- Through a runner: `uv run python - <<X`, `… | uv run python3`, `poetry run`, `npx`, `deno run -`, `bun run -` (only the first command name is judged)
- Inline code spelled around the name list: `__builtins__.__dict__['open'](…)`, `posix.replace(…)`
- `osascript -l JavaScript` `doShellScript` and Terminal `do script`, `gawk --source=…`, GNU `sed`'s `e` command

**Codex workers**: The stoner `PreToolUse` hook for Codex delivers mail and denies broad kills (`pkill`, `killall`, `kill -1`, killing pgrep output) and, while [Top approves with a button](#approving-runs-in-top), typing into other tabs; it makes no other guard decision. For everything else only the Codex sandbox (`workspace-write`: no writes outside the workspace, restricted network) stands in the way, and no prompt appears — commands beyond the sandbox fail instead of asking.

**Risk and scope**: workers inside the list edit and delete files, `git push` and `gh pr create` without asking. List only repositories you are comfortable leaving "autonomous up to a PR"; do not list folders with production servers, code that moves money, or secrets. For Claude workers the guard denies merge, release and pushes to the default branch; for Codex workers keep them with the brief and the repository's branch protection. Sessions holding someone else's request (marked) keep their limits.

## Extra work roots

`stoner send --to new:<folder>` launches a worker only inside the work folder (`root`); anything else becomes a one-time approval card. `trusted_roots` adds approved folders (and their subfolders) where workers can be launched without a card. The default is an empty list.

```
stoner config set trusted_roots '["~/stoner", "~/stoner-wt"]'   # or commas
```

- Same rules as `worker_permission_bypass_dirs`: absolute or `~` paths, the home folder, folders above it, and secret or protected folders (`~/.ssh`, agent settings, stoner data) are refused, the value is used only after the on-screen number is typed in a terminal with no agent marker, and changing it drops the approval
- On a one-time launch card, `/run always <code>` in the approval conversation launches the worker and adds that folder to the list. It passes the same checks as `/run <code>` (allowed user, approval conversation, typed directly, folder rechecked right before launch) and works only for launch cards
- This only allows launching. Skipping permission prompts still needs `worker_permission_bypass_dirs`

## Remote answers (permission buttons)

When a session waits at a permission prompt or a question, stoner can post it to your channel ([remote-answer v1](spec/remote-answer-v1.md)). A button press types into the session only after all of these pass:

- The presser is an allowed user in the one-to-one chat; the button belongs to the same chat and message; the token is one-time and not expired (10 minutes by default)
- The session has had no hook activity since (otherwise you already answered at the computer), the prompt is visible on screen, and the screen shows the same command that was recorded
- The session's terminal (cmux tab or herdr pane) is known; otherwise there are no buttons, only "answer at the computer"

Risky commands — delete, push/merge, force, privilege/system, secrets, remote execution, kill — get **no buttons** and their details are hidden. Long commands are posted in full before the buttons, so you never approve text you could not see. With a live dispatcher, the dispatcher may summarize a prompt, but only your button press approves; the dispatcher itself is denied (not asked) at prompts so it never stalls, and a prompt left open is pressed Esc on after confirming it on screen.

The web dashboard (`stoner top`, write mode) can also allow or deny permissions from **Needs you**, through the same path. The web is guarded by loopback, Host and Origin checks and a token, but the token file is readable by agents running as the same user — so an agent could approve its own prompt; this is an accepted trade-off (user decision). For risky commands the web, being this computer's screen, shows the command (secrets masked) and needs you to type "allow". The keys of the tab screen and the prompts of Codex ask for the same word, by the same kinds that channel posts name, and so does a prompt that cannot be read. This is a check against a hasty press, not a proof: a script or a renamed program can do more than its name says. Web permission answers are logged as `web_approval` events. If this causes trouble, a native OS confirmation step will be added. To turn web actions off, use `stoner top --read-only`.

Direct Top requests to the dispatcher and local worker transcripts need an additional browser key. The write server passes it to its first launcher through an anonymous pipe and omits it from the server control file. The browser stores the key for that origin. If the browser fails to open, the full URL is printed in the terminal. Keep the URL and browser profile private. This does not isolate processes running as the same OS user. Chat grants no permission to approve actions or send messages externally.

A browser with that key can also read the messages between sessions on this computer. The original text from a channel stays hidden, but what the dispatcher retells of it in a message to another session is shown. Secrets that stoner recognizes are hidden. A password written out in a sentence may not be.

Q&A search requires the same browser key. Search terms stay out of URLs and the write retry cache. Links in messages and memos identify a conversation. Anyone with access to ordinary memos can read the excerpt you choose to save, so remove sensitive details in the editor first. Saving a memo grants no permissions and does not verify a sender.

In Slack relay mode, permission buttons and typed replies are off by default (`slack_relay_remote`), because a compromised relay could forge them, and your own relayed messages get the guard mark too (`slack_relay_guard`). When the relay is used together with your own Slack app or Telegram (`relay_link`), your own messages, commands and permission buttons that arrive over the relay are not processed at all.

## Approving runs in Top

A script registered with `stoner run` is normally approved only in the run approval conversation. Setting `run_top_approve` to `button` adds an approve button to `stoner top`. It is off by default and can be turned on only in a terminal.

The convenience leaves a risk. **The button does not know who pressed it.** If an agent on this computer sends keys to the tab where Top is open, a script you never looked at can run with your permissions. Stoner refuses an approval that an agent sends from its own shell, and stops Claude sessions that skip permission prompts, a Claude dispatcher and Codex sessions from typing into other tabs. It cannot stop a **Codex session that does not run the stoner hook**, commands inside a script or interpreter code (`python -c`), programs that run a command for the agent (`git rebase --exec`, `ssh`), programs started in a new tab (`cmux new-split --command`), or tools that control the screen or a browser. This refusal guards against an agent's mistakes; it is not a security boundary. So every approval is announced in the run approval conversation, later if the channel is down. The same notice can arrive twice when the channel's answer times out or the record of it cannot be cleared. If you get one you did not press, stop the script with `/run stop` and turn the feature off with `/run off`. What has already run cannot be undone. That is why the setting is off by default. If you turn it on, `auth` is recommended: it asks through the Mac authentication window. [Full rules (Korean)](spec/user-run-v1.md#top-에서-승인-top_approvepy-run_top_approve-기본-off)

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
