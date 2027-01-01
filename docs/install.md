# Install and configuration

**English** · [한국어](install.ko.md)

For a **Git checkout**, requirements are macOS or Linux, Python 3.12+, git, [uv](https://docs.astral.sh/uv/), and at least one of Claude Code or Codex.
Optional: Rust and a C compiler, to build the Rust scanner, hooks and MCP server. If Rust is missing the installer offers to install it; if you decline, the Python versions are used.

## New here? Start with the tutorial

If you have Claude Code or Codex, the easiest start is a tutorial session where the agent walks you through everything, install included. It checks whether stoner is installed (and skips that step if so), then you try sync, status, top, memos, report and clean one step at a time. It also suggests ways of working based on what it sees, such as one git worktree per ticket.

```bash
~/stoner/tutorial.sh                  # before install (after cloning, see below); looks for claude, then codex
stoner tutorial                                                        # after install
```

The language follows the stoner setting (`stoner config set lang en`), `STONER_LANG` or your system language. The tutorial never runs deleting commands (`clean --apply`, `uninstall`); it only shows you how.

If you have little real history yet, or want to actually press clean or send messages, use the **practice environment** (the tutorial offers it when it helps). It builds a fictional company ACME's repos, worktrees, sessions and PRs under the data folder `practice/` and runs commands only there, so your real repos, data and settings are untouched.

```bash
stoner practice start                 # build the practice environment
stoner practice clean --apply         # run inside it (status, report weekly --open, memo, send, top, …)
stoner practice end                   # remove it
```

## Install with Homebrew

```bash
brew install bitg4after/tap/stoner
stoner setup                             # optionally: --root ~/code
```

Setup registers agent hooks, MCP and skills and asks before applying Codex integration changes. Run `stoner setup --dry-run` for a short preview or `stoner setup --dry-run --verbose` for the full diff and diagnostics. Setup's preview can initialize stoner's local database.

Homebrew uses Rust as a build dependency and compiles the hook, waiter, MCP server and worktree scanner from source during installation and upgrades. The Stoner build took about 30 seconds on the Apple Silicon test machine with the Rust toolchain already available. The first toolchain download and slower machines can add time. If a Cargo build fails, the affected component uses Python. Use the Git checkout install if you need the agentnet Python extras.

Run `stoner update` from a regular terminal to upgrade the Homebrew package and refresh hooks, MCP and skills. Stoner preserves existing launchd job arguments and environment, including scheduled reports and Reminders. It restarts loaded jobs with the new executable and starts a registered listener if it was down, then shows `stoner doctor --compact`. If registration fails, Stoner restores the previous Homebrew links and registrations before restarting affected jobs.

In an open Claude Code session, choose **stoner → Reconnect** from `/mcp` to reload the stdio server. If the MCP command changed, restart the session to load the new registration.

From a Git checkout, `stoner update` offers to migrate when you run it in a terminal and the Stoner formula is available. Accept the offer to install the package and refresh registrations. A successful Git checkout update that receives changes also runs `stoner doctor --compact` after restarting the registered listener. The checkout uses the Git update path for non-interactive runs, when Homebrew is unavailable, or when you decline the migration offer.

If a registration fails during migration, Stoner restores the previous registrations and leaves the checkout executable in place. Data and Keychain entries stay in place. A compatible Homebrew executable keeps using the recorded `STONER_HOME` and `STONER_DB` paths, including after a registration failure and without those environment variables. If your shell still finds another Stoner executable first, follow the printed PATH hint.

Use `stoner update --check` to check for a newer package with the current tap metadata. Run `brew update` to refresh tap metadata.

On an older checkout, run `stoner update` once to fetch the code that supports migration, then run it again. On an older Homebrew install, run `brew upgrade bitg4after/tap/stoner` once to get the built-in updater.

To remove the Homebrew installation, first run `stoner uninstall --keep-data` to remove agent integrations and launchd jobs. Then run `brew uninstall bitg4after/tap/stoner`.

## Install from a Git checkout

Clone this repo somewhere permanent and run `install.sh` from a checkout of the **main branch**. If you install from a work-branch worktree, stoner breaks when that worktree is removed (e.g. by `stoner clean`).

```bash
git clone https://github.com/bitg4after/stoner.git ~/stoner
~/stoner/install.sh                      # to pick the work folder yourself: ~/stoner/install.sh --root ~/code
```

What `install.sh` does (safe to run again):

1. Shows the install location — `~/.stoner` by default. Use `STONER_HOME=<folder> ~/stoner/install.sh` for another place (the source folder, a git repo or a temp folder is refused)
2. Creates the runtime in `~/.stoner/venv` and installs this source into it (`-e`, so pulling the source updates the code)
3. Runs `stoner setup`, in this order; press Enter to take the default at each question
   - Moves an old (uv tool) install if there is one (see "Moving from the old install" below)
   - Creates the command link `~/.local/bin/stoner`
   - **Work folder**: shows the folder holding most of the repos your recent Claude and Codex sessions worked in → press Enter or type another path. stoner looks for repos up to 3 levels under it (including bare-repo folders like `app/.bare` + `app/main`)
   - **Builds the Rust binaries** (scanner, hooks, MCP) — asks to install Rust with the official rustup script if it is missing
   - Registers hooks, the MCP server and the skill for Claude and Codex — asks separately before changing Codex hooks, linking the Codex skill, registering its MCP server. Setup shows the [routine MCP permissions](#codex-mcp-routine-tools) for both agents on first registration. Older Python-only hook and MCP commands are switched to the commands described in "Rust hooks and MCP" below
   - (when cmux is installed) asks whether Claude may auto-approve the agent's cmux read, tab-rename and notify/status commands (`permissions.allow` in `~/.claude/settings.json`; `stoner uninstall` removes only the rules it added). `send`/`send-key` (typing into other tabs), `agent`, `new-surface`/`new-workspace`/`new-split`/`new-pane` (can run any command via `--command`), `open` (any URL), `browser` (eval, cookies…), `close-*`, `rpc` etc. still ask
   - (when Codex is installed) previews workspace-write settings and confirmation rules for risky commands, and asks whether to apply each. See [Codex workspace-write sandbox](#codex-workspace-write-sandbox)
   - (macOS) asks whether to **register sync every 10 minutes**
   - Prints the check results (same as `stoner doctor`)
   - First `stoner sync` (worktrees, PRs, Jira) → imports the last 14 days of conversations (sessions, worktrees, PRs) → **opens the production-branch screen per repo**
4. Restart agent sessions that are already running (to pick up the hooks and MCP), then try `stoner status` or `stoner top`

Arguments passed on to setup: `--root <folder>`, `--schedule` (register the periodic sync without asking), `--apply-codex-sandbox` (approve the sandbox and confirmation rule changes), `--no-codex-sandbox` (skip those proposals), `--no-codex-approve` (omit routine approvals on first Codex MCP registration), `--no-claude-approve` (skip the routine approvals when registering the Claude hook), `--no-import` (skip the first sync and import), `--days N` (import window, default 14), `--relay <URL>` (Slack relay URL run by your company; skips the channel question).

Channel choice: when no channel is connected yet, an interactive setup asks where you will use stoner. **Personal**: Telegram personal bot (default) or a Slack personal app. **Company or team**: the Slack shared relay (default), a Slack personal app, or Telegram. The choice only fills the existing settings (`slack_mode`, `slack_relay_url`) and prints the next step; no separate mode value is stored. An already connected channel or a chosen `slack_mode` is left as it is. Companies can hand out `stoner setup --relay https://…` so people do not type the address. An invalid `--relay` address stops setup before it changes anything; an invalid typed address is asked for again.
If `~/.local/bin` is not on your PATH, the check shows "stoner command (PATH)" as ✗ → add it in your shell config.
A session is live while its agent process runs, even if it has been idle for days (imported sessions too). Claude Code: the pid and start time in `~/.claude/sessions/<pid>.json`. Codex: the conversation file (`~/.codex/sessions/**/rollout-*.jsonl`) a running `codex` process holds open. If those cannot be read, stoner falls back to the hook record (no end recorded and the recorded pid is alive). `stoner sync` writes the result to the DB.

## Codex MCP routine tools

The first MCP registration preview lists `status`, `inbox`, `who`, `search`, `memos`, `task`, `ack`, and `routine`. Confirming registration saves these per-tool approvals in the same edit. Run `stoner setup --no-codex-approve` to skip the defaults. Repeat setup preserves the approval settings of an already registered server. Restart Codex to load a new registration.

Use `routine` with the current session ID and an operation. It supports internal messages or replies to a session or the dispatcher (`send`), ordinary notes (`memo`, `memo_edit`, `memo_done`), tag reads or assignments (`tag`), and goal reads or evidence checks (`goal`). External messages, new session launches, approval memo changes, tag definitions and goal management stay on their dedicated tools. Normal registration previews leave those tool approval settings alone. An acknowledgment can update a handoff's state and the corresponding channel reaction.

For Codex CLI diagnostics, use `stoner log` or `stoner query` under the existing shell policy. Stoner writes and protected requests go through their existing approval checks.

## Claude MCP and CLI permissions

The first Claude `PreToolUse` hook registration offers the same eight routine MCP tools and lists them before asking for consent. Acceptance enables automatic approval through the hook only in unguarded sessions with `fast_read=allow`. `stoner setup --no-claude-approve` skips the offer. Existing Stoner hooks retain their choice, and Claude permission rules and managed ask/deny controls still apply.

Claude's `fast_read` also recognizes supported task, tag, goal and memo CLI lookups in addition to status, search, log and query. Use MCP for routine updates and internal replies. Protected CLI operations keep Claude's normal permissions.

## Codex workspace-write sandbox

The goal: routine work inside the work folder (edits, tests, git, gh and aws lookups) runs without approval prompts, while push, merge, delete and secret lookups still ask. This keeps remote Codex sessions from stalling on prompts.

Setup previews changes in `~/.codex/config.toml` (or `$CODEX_HOME/config.toml`). It adds top-level `sandbox_mode = "workspace-write"` and `approval_policy = "on-request"` when missing and proposes replacing `sandbox_mode = "read-only"`. Broader values you already chose (`danger-full-access`, `approval_policy = "never"`) and `approvals_reviewer` stay as they are. It offers to enable outbound networking and add the configured work folder and the install checkout’s shared Git directory when present. Setup preserves Codex’s temporary-directory exclusions. If your tests need a temporary directory, point `TMPDIR` at a dedicated subdirectory of your work folder. These user-level settings apply to sessions that use this configuration and run in `workspace-write` mode. Git reads and project tests can run in that sandbox subject to the session’s effective policy. Codex CLI 0.172.0 can protect `FETCH_HEAD` in linked worktrees even when the shared Git directory is writable. For a remote-tracking refresh, use `git fetch --no-write-fetch-head origin` in the worktree or `git -C <main-checkout> fetch origin`.

Choose a dedicated work folder with `stoner setup --root <folder>`. If you set `STONER_ROOT`, point it at that folder. Setup rejects proposed grants for the filesystem root, home, agent configuration directories, and both the default `~/.stoner` and active stoner installation, including aliases that resolve to those locations. If an existing `writable_roots` entry grants access to a protected location or is a relative path, `stoner doctor` identifies the entry and setup stops the sandbox update until you review the file.

The sandbox and rule confirmations default to Yes (Enter applies them after the diff). Pass `--no-codex-sandbox` to skip the proposals. Non-interactive runs do not ask and skip the change. For non-interactive installation, pass `--apply-codex-sandbox` to `install.sh` or `stoner setup` to approve that change. Use `stoner setup --dry-run` to preview. Setup backs up an existing config and preserves its access controls before applying an edit. If the file changes during setup or its access controls cannot be preserved, setup skips the edit. In scripts, invoke `stoner install-hooks`, `stoner install-skill`, or `stoner install-mcp` explicitly to register those integrations. With the Codex CLI on PATH, `stoner install-mcp` creates its config file when needed. Restart Codex after a change.

Setup then previews `rules/stoner-confirm.rules` separately and asks whether to add it. It sets `git push`, `git reset --hard`, `git clean`, `git branch -D`, `git worktree remove`, `gh pr merge|close`, `gh repo delete|archive`, `gh release create|delete`, `rm -r`, `aws s3 rm|rb`, `kubectl delete` and `security find-*-password` to `prompt`. Codex follows the strictest matching rule, so these keep asking even when another rules file allows all of `git` (checked with `codex execpolicy check` on Codex CLI 0.173.0). With `approvals_reviewer = "auto_review"`, prompts go through automatic review first. Rules match command prefixes only, so forms such as `git -C <path> push` are not caught. `stoner doctor` reports a hand-edited file, and setup backs it up before replacing it.

Run `gh pr` lookups within the sandbox. `stoner doctor` flags common risky literal allow prefixes in existing rules, including unqualified `gh pr` lookup rules, for manual review.

To disable the GitHub plugin for a worker launch, use `codex -c 'plugins."github@openai-curated".enabled=false'`. This is a per-launch override for that plugin ID. Use the ID shown by your installation if it differs.

## Moving from the old install (uv tool)

If you installed with `uv tool install -e …`, run `~/stoner/install.sh` once as above (`stoner update` does the same).

- Moves your data from `~/.local/share/stoner` to `~/.stoner/data` (a move, not a copy; asks first in a terminal)
- Points the periodic sync and scheduled reports at the new log paths
- Removes the old uv tool install and repoints `~/.local/bin/stoner` to the new one
- Settings such as the work folder and production branches live in the DB, so they carry over

## Moving from a vendored copy

If you installed from a copy of stoner kept inside another repo (for example a `tools/stoner` folder in a monorepo), `stoner update` cannot switch to this repo by itself: it only fast-forwards the branch that checkout follows, and the two histories are unrelated. `stoner update` prints a hint when it sees this. Move once with:

```bash
stoner update --source https://github.com/bitg4after/stoner.git   # clones into ~/stoner (--dir <folder> for another place)
stoner update --source ~/stoner                                   # or use a checkout you already have
```

- Runs only in a terminal (it executes another source's `install.sh`, so an agent can't run it for you; the guard also asks). Shows the old and new source and asks before fetching anything, then clones the repo (an existing folder is used only if it is a clean clone of the same URL, and is fast-forwarded first), shows the commit and runs the new source's `install.sh`
- Copies made before this command existed don't have `--source`: `git clone https://github.com/bitg4after/stoner.git ~/stoner && sh ~/stoner/install.sh` does the same
- Reinstalls `~/.stoner/venv` from the new source and repoints `~/.stoner/src` and the skill links (`~/.claude/skills/stoner`, `~/.codex/skills/stoner`) — a skill link to the old copy, even a broken one, is replaced
- Data (`~/.stoner/data`), settings, hooks, MCP, launchd jobs and keychain items stay as they are. The DB schema only adds tables and columns, so both versions can read it
- After the move, `stoner update` follows `origin/main` of the new checkout. Restart agent sessions to reload the MCP server
- Roll back: `sh <old source>/install.sh` (the old path is printed and kept in the `previous_source` setting)
- If you had set a custom `dispatcher_command`, switch it to a preset (`stoner config set dispatcher_command preset:<tool>`); managed sessions need a built-in launch template

## Minimal preset (core only)

`stoner setup --preset minimal` turns on only the core: the work ledger (tasks, sessions, worktrees), the mailbox (handoff, delivery, ACK) and permission approvals, answered with buttons in your verified Telegram chat. Extensions stay off: `report`, `goals`, `clean`, `search`, `agentnet`, `practice` (including `tutorial`).

- Hooks for the agents it finds, the MCP server and the skill are registered as usual. It does not ask to schedule the periodic sync, does not open the production-branch review, and installs no optional packages.
- Preview first: `stoner setup --preset minimal --dry-run` lists the hooks, services, prompts and optional packages involved.
- Telegram: store the bot token in the Keychain item `stoner.telegram`, then `stoner install-listen --channel telegram` ([channels](channels.md)). A dedicated run-approval chat (`run_chat`) is a separate, later step; a button in the default chat can never approve a registered run.
- Calling an extension that is off prints one line and exits with status 2, for example `the 'report' extension is off — enable it: stoner feature enable report`. MCP tools of an extension that is off (`report`, `goal`, `search`) are left out of the tool list (Python and Rust servers) and answer with the same line if called. Removing an existing report schedule (`stoner install-schedule --report … --uninstall`) still works while `report` is off, and the weekly report reminder stays quiet.
- `stoner feature` lists the extensions; `stoner feature enable <name>` / `disable <name>` toggles one. Turning an extension off keeps its records. `stoner setup --preset full` turns everything back on.
- Existing installs: omitting `--preset` preserves the current feature selection. When setup applies a preset that changes an install with existing user settings, it prepares the layout and opens the database, then saves a private snapshot before changing the preset-related settings. The snapshot at `data/backups/settings/settings-<time>.json` contains `setup_preset`, `setup_manifest`, `features`, `setup_progress` and `root`. Absent keys are recorded as `null`.
- The preset itself preserves existing schedules. The setup scheduling step registers periodic sync when you pass `--schedule`, including with `--preset minimal`. Without `--schedule`, an actual setup on macOS offers to register sync if no sync job is installed and you are running setup without a preset or with `--preset full`.
- If setup stops halfway, the next `stoner setup --preset …` names the unfinished step and finishes it.

On macOS, `install-listen` leaves the service and plist untouched if the status check fails or another channel is registered. After a bootstrap timeout it checks registration again. It retries up to five times with the same plist only when the service is missing. Installation and source updates verify the listener’s new PID, start time, code path and version. If verification fails, the command exits with status 1 and prints the recovery command for that channel. Check message delivery separately.

**Rolling back v0.2.31** — If you downgrade while an assignment is paused, the older listener may leave its deadline empty after the answer arrives. Have the worker ACK the original handoff as `working` to resume it. After you return to v0.2.31, the next listener check restores the deadline once the wait has ended.

### Engine delivery receipts (optional)

Engine delivery receipts are off by default. To enable a transport, run `stoner config set engine_contract_codex_queue on` from your own terminal and enter the number shown. The other transport keys are `engine_contract_cmux_message` and `engine_contract_herdr_prompt`. If `on` is already saved but pending, run `stoner config approve engine_contract_codex_queue` (or use the corresponding key) and enter the number. Set the same key to `off` to roll back. See [Engine adapter v1](spec/engine-adapter-v1.md).

## Changing things later

- Work folder: `stoner setup --root <folder>`
- Health check: `stoner doctor`
- Rebuild only the Rust binaries (scanner, hooks, MCP): `stoner install-scanner`

## Where things go

Everything stoner owns lives in `~/.stoner/` (set `STONER_HOME` to put it elsewhere).

```
~/.stoner/
├── venv/   runtime (the source installed with -e) + the Rust binaries bin/stoner-scan, stoner-hook, stoner-wait, stoner-mcp
├── data/   DB, reports, logs, summary cache, config backups (backups/)
└── src     link to the source folder
```

Only things whose location another program decides live outside `~/.stoner`.

| Location | What | On uninstall |
|---|---|---|
| `~/.local/bin/stoner` | One command link for PATH | Removed |
| `~/.claude/settings.json`, `~/.codex/hooks.json`, `~/.codex/config.toml` | Only stoner's hook and MCP entries (originals in `data/backups/`) | Only stoner's entries are taken out |
| `~/.claude/skills/stoner`, `~/.codex/skills/stoner` | Skill links | Removed |
| `~/Library/LaunchAgents/dev.stoner.*.plist` | Periodic sync and scheduled reports (if registered) | Removed |
| The source folder you cloned | Code. Keep it on a base-branch checkout — setup and doctor warn if it is a work branch or a temp folder | Kept |

The Rust build runs in a temp folder that is deleted afterwards. Rust itself (`~/.cargo`), if setup installed it, is left in place since other tools may use it.

## Update · remove

```bash
stoner update        # offer Homebrew migration or update the current installation
stoner update --check   # only check whether a new version exists, without pulling
stoner uninstall     # remove stoner's agent entries, launchd jobs, the command link and ~/.stoner; asks before deleting ~/.stoner/data
stoner uninstall --keep-data   # keep the data folder
stoner uninstall --dry-run     # show what would be removed
```

Update notice: once a day the periodic sync (or `top`/`status` without it) checks whether the source checkout's upstream (e.g. `origin/main`) has commits that change the stoner source, and if so shows `↑ update available 0.1.1 → 0.1.2 · stoner update` in the `top` header, the `status` summary and `doctor`. It never pulls on its own.

Update safety: the stoner hook runs on every tool call, so a tampered source would run on every installed PC right away.
- Before pulling, files that change executed code (hooks, install, `native/`, `scanner/`) are listed with `!`, and in a terminal you are asked `Update? [y/N]`
- `stoner config set update_channel release`: take only the newest `v*` tag instead of the upstream branch. The tag must carry an SSH signature by a signer in the **currently installed** `scripts/allowed_signers`
  (changing the list upstream does not help). Unsigned tags or unknown signers are refused with the reason. The default is `main` (the upstream branch, as before) — switch once signed release tags and `scripts/allowed_signers` exist
- Dependencies: no Python dependencies; Rust builds with `cargo build --locked` (pinned by Cargo.lock)

Hooks and the periodic sync pick up new code right away; restart running agent sessions to reload the MCP server. `uninstall` only removes stoner's own entries from your agent settings and leaves the source folder in place.

## Required and optional

Run `stoner doctor` at any time to check again.

| Kind | Item | Without it |
|---|---|---|
| Required | Python 3.12+, git, the stoner command, Claude Code or Codex, a work folder, hooks registered | No session records |
| Required (with Codex) | `[features] hooks = true` in `~/.codex/config.toml`, and trusting the stoner hook in Codex | No Codex session records |
| Optional | MCP server (`stoner install-mcp`; add `--codex-approve` to let Codex use the stoner tools (read-only tools plus send/ack for working sessions) without approval; it adds only missing tools, also when stoner is already registered) | Agents cannot use the message·memo·report tools (the CLI still works) |
| Optional | Skill link | Agents do not know how to use stoner |
| Optional | [gh](https://cli.github.com/) | No PR status, merge detection or cleanup decisions; reports cannot read PR bodies, reviews or changed files |
| Optional | twg (Atlassian CLI) | No Jira status or ticket titles; reports cannot read ticket descriptions, Jira comments or your Jira to-do list |
| Optional | herdr (terminal multiplexer for agents) | No Codex notices, pane jumps or direct input |
| Optional | Rust (cargo) + C compiler, for the scanner `stoner-scan` (see "Rust scanner" below) | Worktree scans are about 1.5x slower (the Python path is used) |
| Optional | The same Rust toolchain builds `stoner-hook`, `stoner-wait` and `stoner-mcp` (see "Rust hooks and MCP" below) | Hooks and MCP run on Python (each tool call's hook takes about 20 ms longer, and the MCP server and waiter that stay up per session use 25–30 MB each) |
| Optional | Periodic sync (`stoner setup --schedule`) | You must run `stoner sync` yourself for PR·Jira changes to show up |
| Optional | `stoner config set jira_url https://<site>.atlassian.net/browse/` | `top` cannot open tickets in the browser |
| Optional | `stoner config set slack_webhook <URL>` | No `report --slack` |
| Optional | `stoner config set summarizer 'claude -p --model sonnet'` (any CLI that reads stdin works, such as `codex exec` or `gemini -p`) | No summary paragraphs in `report --summarize` |

View settings with `stoner config` and change them with `stoner config set KEY VALUE` (`root`, `jira_url`, `slack_webhook`, `summarizer`, `lang`, `report_palette`).
The report HTML picks one of 20 color palettes at random each time; pin one with `stoner config set report_palette sage` (or `tokyonight`, `whitegithub`, …).
Weekly report reminder: on Mondays, the first agent session that starts gets one line suggesting `stoner report weekly --prev --open`, and the agent passes it on to you. It never makes the report itself. Nothing is shown if last week's report was already made, if `install-schedule --report weekly` is registered, or on any other day. Turn it off with `stoner config set report_nudge off`; change the day and time with `report_nudge_day` (`mon`–`sun`) and `report_nudge_at` (`HH:MM`, shown at the first session start after that time; default `00:00`).
Output is Korean by default; set `stoner config set lang en` (or `STONER_LANG=en`) for English.

## Keep the herdr server running

Every herdr tab is a child of one herdr server, so when it dies the agents in all tabs end with it. herdr has no automatic restart of its own. On macOS, `stoner install-herdr` registers `herdr server` with launchd, which starts it at login and again whenever it stops.

- A server you already started is left alone. launchd takes over within 30 seconds of it stopping
- `herdr server stop` restarts the server rather than turning it off. To turn it off: `stoner install-herdr --uninstall`. If the server launchd started is running, that needs `--force`, because every tab closes with it
- `stoner update` and `stoner uninstall` never stop a running server
- After a restart herdr restores workspaces, tabs and folders, and reopens the conversations it knows
- Workers and dispatchers that stoner launched come back through `stoner resume-tab`, each in its own tab with the model and effort it was launched with. Permission prompts are skipped only if the worker was launched that way and its folder is still approved in `worker_permission_bypass_dirs`. Without a readable record it returns with default options and prompts on. Codex saves its approval policy with the conversation, so stoner states the asking policy explicitly
- They do not come back if stoner closed the session, all of its work is finished, another session took over the work, or another session is the dispatcher by then. For finished work the dispatcher is told how to reopen the conversation
- A conversation is never opened twice. If another tab, the old process (after a 10-second wait) or a Codex daemon that stoner did not start still has it open, it stays closed and the dispatcher is told how to continue it. The same happens when a daemon still holds a Codex conversation that ran without prompts and its folder is no longer approved, because a loaded conversation may ignore the new policy
- Other conversations are reopened by herdr itself with `claude --resume` or `codex resume`. This needs the herdr integrations (`herdr integration install claude`, `herdr integration install codex`)
- While it is registered, a worker or dispatcher that disappeared from a herdr tab gets 60 seconds to come back before its task is reassigned or a new dispatcher is started

What a restart does not bring back (checked with herdr 0.9.5):

- Tabs opened in the last 5 seconds or so, because herdr saves its state with a delay
- The turn that was running. The conversation reopens idle and continues at its next message
- Launch options of conversations you opened yourself, because herdr runs plain `claude --resume <id>`
- Codex conversations you opened yourself that share one Codex daemon. They are all reported from the tab that first started the daemon, so only the last one returns, in that tab. Reopen the others with `codex resume <id>`
- Shells, servers and tests that were running in a tab

## cmux socket password (Keychain)

By default cmux (`automation.socketControlMode: "cmuxOnly"`) only accepts socket connections from processes started inside cmux. To let stoner, including the background `listen`, reach cmux with a password instead, keep the password in the macOS Keychain rather than in `cmux.json`, which is plain text.

stoner has no setting for this. It always calls the cmux CLI, and the CLI looks for the password in this order: `--password`, then `CMUX_SOCKET_PASSWORD`, then the password saved in cmux Settings.

1. Save the password in cmux Settings → Automation (recommended). Or from a shell, without the value appearing anywhere:
   ```bash
   security add-generic-password -U -s com.cmuxterm.app.socket-control -a local-socket-password -w "$(openssl rand -base64 24)"
   ```
   The service and account names come from strings in the cmux binary. Whether cmux reads an item created this way is not verified yet.
2. Back up `~/.config/cmux/cmux.json`, set `"automation": {"socketControlMode": "password"}`, then run `cmux reload-config`.
3. If macOS asks whether cmux may use the Keychain item, choose **Always Allow**. Otherwise background calls (listen, watchdog) block waiting for the prompt.
4. Check:
   - `cmux socket-status --json` shows `"effective_mode": "password"`
   - `cmux identify --json` returns without `CMUX_SOCKET_PASSWORD` set
   - the item exists, without printing its value: `security find-generic-password -s com.cmuxterm.app.socket-control -a local-socket-password`

To revert, restore the backup (or set `socketControlMode` back to `"cmuxOnly"`) and reload. If the CLI hangs, edit the file and restart cmux.

Notes:
- On the first try, after switching modes `cmux reload-config` and `cmux identify` hung with no output. The cause is not confirmed; a pending Keychain prompt is the likely one.
- Password mode widens access: any local process that has the password can control cmux.

## Rust scanner

`sync`, `status` and `top` scan worktrees with `stoner-scan`, a Rust (libgit2) executable, instead of spawning hundreds of git processes. Results are the same as the Python path; without it the Python path runs.

- `stoner setup` builds it into `~/.stoner/venv/bin/stoner-scan`. If Rust is missing it offers to install it with the official rustup script (`~/.cargo`); if you decline, the Python path is used
- `stoner update` rebuilds it only when the scanner source changed. `stoner install-scanner` does the same by hand
- A scanner built from an older source is not used (setup stores a fingerprint of the source and compares it)
- It is copied there instead of running from the source folder: the same file ran about 1.6x slower from the source folder on macOS (likely endpoint security software)
- If it fails (non-zero exit, over 120 seconds, bad JSON) only that call falls back to the Python path. `STONER_SCAN=python` turns it off, `STONER_SCAN_BIN=<path>` points at another build
- The last check before `stoner clean` deletes a worktree always uses git commands
- `stoner uninstall` removes `stoner-scan` and leaves Rust itself in place

## Rust hooks and MCP

Three things that stay up or run often in every agent session are handled in Rust. Results are the same as Python (comparison tests in `tests/test_native_compare.py`); anything Rust does not handle is passed as is to the Python of the same install (`~/.stoner/venv/bin/python`).

| Binary | Replaces | Handled in Rust | Passed to Python |
|---|---|---|---|
| `stoner-hook` | `stoner hook <agent>` (every tool call) | recording an already-known session, created PRs, dropping the waiter, injecting pending messages | first record (finds the agent pid and version with ps), reviving an ended session, the weekly report reminder check (only once its next check time has passed, about once a week), unexpected input |
| `stoner-wait` | `stoner hook-wait claude` (starts at Claude Stop and waits up to 7 days) | the whole wait and wake | unexpected arguments or environment values |
| `stoner-mcp` | `stoner mcp` (one per session) | initialize, tools/list, `inbox`, `ack`, `memo`, `memos`, `memo_edit`, `memo_done`, and `send` when no live non-Claude session exists | `who` (session liveness is decided in Python only), `status`, `report`, `search` (reads and updates the conversation search index), `bug_draft`, `send` that has to notify non-Claude sessions, error paths (missing memo, unknown tool, …) |

- All three pass the request to Python when the DB is missing or its schema version differs from the one they were built with → Python creates or migrates the DB, and Rust takes over from the next request
- Strings and MCP tool definitions have one source: `src/stoner/shared/*.json`. Python reads them; Rust embeds them at build time
- The hook command runs Rust when the binary exists and Python otherwise: `[ -x …/stoner-hook ] && exec …/stoner-hook claude || exec …/stoner hook claude`. Removing or rebuilding the binaries needs no change to the agent settings
- The MCP command is `~/.stoner/venv/bin/stoner-mcp` when the binary exists and `stoner mcp` otherwise. `stoner setup`, `update` and `install-scanner` switch an existing registration to match (Claude: remove and add again; Codex: only `command`/`args` in `config.toml`)
- The binaries are rebuilt when their source, the string JSON or the DB schema changes. If a rebuild is not possible (no Rust, build failure) the old binaries are removed so Python is used
- If Python cannot be found, the hook skips recording (`hook-errors.log`) without blocking the agent, and the MCP server answers the requests it would pass on with a JSON-RPC error

Measured (Apple M4 Pro macOS, medians):

| | Python | Rust |
|---|---|---|
| hook fast path (registered command, including sh) | 31.8 ms · CPU 20.6 ms | 11.5 ms · CPU 4.9 ms |
| hook with message injection | 41.4 ms · CPU 30.5 ms | 3.6 ms · CPU 2.8 ms |
| hook peak memory | 16.7 MB | 3.5 MB |
| MCP start (until the initialize reply) | 51 ms | 4.9 ms |
| MCP idle memory (RSS) | 30.8 MB | 5.2 MB |
| hook-wait idle memory (RSS) | 24.6 MB | 4.7 MB |
| hook-wait CPU (10 s of waiting) | 40–50 ms | 10 ms |

Paths passed to Python (hook first record and revival, MCP `who` and `status`) take 5–40 ms longer, the cost of starting the Rust process first.

## Reporting a problem

stoner records errors and slow paths as *incidents* in `incidents.jsonl` in the data folder (hooks, MCP tools, listen, uncaught CLI errors; slow = hook ≥ 800 ms, MCP tool ≥ 3 s, one listen message or manage round ≥ 5 s — change with `incident_slow_hook_ms`, `incident_slow_mcp_ms`, `incident_slow_listen_ms`, 0 = off). `stoner doctor` lists the recent ones.

- `stoner bug "what happened"` — builds a draft issue (version, commit, install kind, OS, Python, Rust native, agents, setting **names**, recent incidents, error lines from the logs), masks tokens, setting values, paths outside stoner, user/host names, emails, chat ids, wallets and ticket keys, also masks your own repo, folder and company names (worktree folders, `prod_guess` repos, your git email domain, plus `bug_mask_words`), saves it under `bug-drafts/` (last 30 kept) and prints the target repo and the full body. Press `y` to file it with `gh`, `e` to edit the draft first. Setting keys are listed only for known keys; dynamic ones are counted (`prod_guess.* (16)`). Agents running `stoner bug` (anything but `--dry-run`/`--list`/`--clear`) always get a permission prompt. If an issue for the same incident exists you are offered a comment instead. Without `gh` (or not logged in) a prefilled issue form opens in the browser.
- `stoner bug --incident <fingerprint>` — report one incident shown by `doctor`. `--dry-run` only writes the draft. Outside a terminal (agents, scripts) only the draft is written; filing always needs a person.
- `stoner bug --list [-v]` — incidents grouped by fingerprint; `stoner bug --clear <fingerprint>` marks one resolved.
- Telegram: `/bug <text>` sends the masked draft with the target repo and the body (up to 2,500 chars, `[Show body]` for the rest; an agent's own description is shown separately) and `[File issue] [Show body] [Cancel]` (filing only on the button; an existing issue for the same incident is offered as `[Comment there]` instead). Drafts and gh calls run in a background thread of listen, `/bug` alone offers recent incidents. Agents can call the MCP tool `bug_draft`; the user still files. `stoner config set incident_notify new` posts each new incident once with a `[Report]` button.
- Descriptions that look like a security problem are not filed; follow [SECURITY.md](../SECURITY.md). `bug_repo` changes the target repo (default `bitg4after/stoner`).

## Operating systems

- Core features (sync, status, top, report, clean, messages, memos, MCP) work on macOS and Linux
- macOS only: periodic sync and scheduled reports (launchd), and copying links (`pbcopy`) and opening the browser (`open`) from `top`. `report --open` uses `xdg-open` on Linux
- herdr and cmux integration applies only if you use those tools
