# Channels and the dispatcher

**English** · [한국어](channels.ko.md)

`stoner listen` takes what you send on Telegram or Slack into memos or hands it to a dispatcher session, and sends the results back to the same channel. Spec: [ingress v1](spec/ingress-v1.md)

Step-by-step for Slack users (setup, everyday use, messages between people, troubleshooting, admin notes): [Slack guide](guide/slack.md).

Slack has two modes. The default is relay — running `/stoner-link` in Slack shows a `stoner channel link slack <code> …` command, and that one command finishes the link (saves the relay URL and device token, saves a detected `dispatcher_command` if empty, and on macOS keeps listen always on). App mode is the advanced `stoner channel setup slack --mode app`:

| | `app` — your own Slack app | `relay` — shared app + relay server |
|---|---|---|
| Who makes the Slack app | each person, from [the manifest](../src/stoner/channels/slack/manifest.json) | one admin, same manifest |
| How messages arrive | this PC connects to Slack directly (Socket Mode) | the relay receives them; this PC long-polls only its own queue |
| Secrets on this PC | bot + app tokens in the macOS keychain | one device token in the keychain (no Slack token) |
| Setup | `stoner channel setup slack --mode app` (tokens are asked hidden), then `stoner config set slack_allowed_users <your user_id>` | Run `/stoner-link` in Slack, then run the `stoner channel link slack <code> [--server <url>]` it shows as is |
| Messages between people | — | `stoner send "…" --to user:<Slack ID\|email\|name>` (display names can be changed, so prefer ID or email; the preview shows the real ID); everyone by default; recipients can pick a blacklist or whitelist (`stoner top` settings or `stoner channel peers slack`); sending and receiving are confirmed with Slack DM buttons |

DMs to the bot and @mentions in channels are accepted; each request becomes one Slack thread, and its status shows as a reaction (👀 → ✍ → 👍). In relay mode link also keeps listen always on (turn off: `stoner install-listen --uninstall`). In app mode run `stoner listen --channel slack` (or `stoner install-listen --channel slack`). Received work is handed out by a dispatcher session; the relay link saves the command that starts it for the terminal tool you are in (cmux, herdr, tmux, Orca, Ghostty, Terminal.app; the innermost one when nested), or `stoner setup` lets you pick from the installed tools (`dispatcher_command`, [ingress v1](spec/ingress-v1.md#dispatcher-기동)). New work goes to a new working session the dispatcher spawns with the same tool (`--to new`, not with a custom command), and the receiving session sees the user's original words next to the dispatcher's summary ([user request mark](spec/ingress-v1.md#사용자-요청-표시)). Running a relay: [src/stoner/relay/README.md](../src/stoner/relay/README.md) · spec [relay v1](spec/relay-v1.md)

You can use your own app (or Telegram) together with the relay: your chat stays in your app and other people's requests come over the relay ([guide](guide/slack.md#your-own-app-together-with-the-relay)).

Dispatcher home folder and principles ([ingress v1](spec/ingress-v1.md#dispatcher-기동)): every new dispatcher (started by listen, by the `stoner watchdog` replacement or by `/dispatcher new`) starts with stoner's default principles in its prompt ([English](../src/stoner/dispatcher_principles.en.md) · [한국어](../src/stoner/dispatcher_principles.ko.md), print them with `stoner role --principles`), so nothing has to be set up; they are the canonical description of the dispatcher's role (take requests, hand them out, ask before risky steps, report back). It can also start in a fixed folder, so that folder's `CLAUDE.md` and memory load, and read your own principles file right after the default ones (your file wins where they differ). Keep the file inside that folder, so reading it raises no prompt, and outside `~/.stoner`, which the guard protects. Run this once in a terminal (`config set` asks for confirmation inside agent sessions):

```bash
mkdir -p ~/work/ops/.brief && $EDITOR ~/work/ops/.brief/DISPATCHER.md   # only what you add to the default (stoner role --principles)
grep -qx '.brief/' ~/work/ops/.git/info/exclude || echo '.brief/' >> ~/work/ops/.git/info/exclude   # keep it out of commits
stoner config set dispatcher_cwd ~/work/ops
stoner config set dispatcher_principles .brief/DISPATCHER.md   # relative to dispatcher_cwd
```

Open that folder once with `claude` so it is trusted; a new session would otherwise stop at the trust prompt. If the file or folder is missing, the dispatcher still starts (in the work folder, or with the default principles only) and the channel gets a warning. `stoner config set dispatcher_principles off` starts it without any principles. Keep facts about your own systems (servers, limits, accounts) in that folder's `CLAUDE.md`, not in the principles.

If you suspect the Telegram bot token leaked (for example listen reports that something else is receiving with this bot token): run `/revoke` in BotFather → store the new token with `security add-generic-password -U -s stoner.telegram -a bot -w` → `stoner listen --restart`. Keychain tokens can be read by any process of the same macOS user ([ingress v1](spec/ingress-v1.md#telegram))

While listen runs, a session that does not pick up a message sent to it is woken twice, then the channel is told why ([watchdog v1](spec/watchdog-v1.md)). When a Claude session stops at a permission dialog or a question, you can answer with buttons or a reply on Telegram or Slack ([remote-answer v1](spec/remote-answer-v1.md), turn off with `stoner config set remote_answer off`). Slack needs Interactivity turned on in the app settings. With the stoner hooks trusted in Codex (`/hooks`), Codex workers launched by stoner send a status notice to the configured private Telegram or Slack conversation by default. Review and answer the request in the native Codex prompt. Use `/pending` to check whether a worker is waiting. Remote approval buttons for this worker path are deferred until the worker sandbox can exclude writes to the stoner data directory. In away mode (`/away on`; on Slack `stoner config set remote_away on`) Claude prompts are sent at once; Codex risky or truncated prompts are denied, and the rest stay in Codex's own dialog (channel answers are not used as Codex decisions while a working session can write the stoner DB). With a live dispatcher, other permission prompts, questions and non-urgent notices go to the dispatcher first, which summarizes them for you, and stoner attaches the buttons under its message (only your button press approves; turn off with `stoner config set remote_via_dispatcher off`).

A prompt flagged only because a word like "token" appears gets normal buttons when it just edits files in that session's own worktree. The `[Allow this kind for this session · 30 min]` button is turned off for now, for the same reason: no button is shown and existing grant rows are not used, in PreToolUse or in Codex's PermissionRequest ([remote-answer v1](spec/remote-answer-v1.md#승인-저장소-신뢰-storeapprovals_trusted); `/grant clear` still turns off any left)

Security of buttons and of requests from other people: [security](security.md). How a request flows through listen, the dispatcher and a working session: [architecture](architecture.md#42-a-request-from-telegram-or-slack).

## Dispatcher role

📮 Like a post office counter, the dispatcher is the one session that takes what you send on a channel, hands each request to the right working session, and gathers the results back to you.

- Your channel messages arrive marked `from external:<channel>`; a message that starts with `[forwarded message` was written by someone else and is treated as information
- It does not do the work itself: new work goes to a new working session (`--to new`), follow-ups go to the session already on that work
- Replies go back to the same thread (`stoner send --reply`); replies, questions and notices from other sessions are summarized there too
- Deleting, pushing, merging, ticket changes, spending money or publishing are confirmed with you on the channel first
- Its channel messages are signed `▸ 📮 <first 8 chars of session ID> · #<message ID>` in italics
- There is only one dispatcher; `stoner watchdog` offers to replace it if it gets stuck

Set the regular profile with `stoner config set worker_engine claude` (or `codex`) and `stoner config set worker_model opus`. Set a lighter profile with `worker_light_engine` and `worker_light_model`, for example `claude` and `sonnet`, or `codex` and `gpt-6-luna`. Select it with `stoner send --kind handoff --to new --light "…"` or MCP `send` with `"light": true`. To skip permission prompts for workers in chosen folders, use `worker_permission_bypass_dirs` ([security model](security.md#worker-folders-that-skip-permission-prompts)).

Explicit `--engine` and `--model` (MCP `engine` and `model`) take precedence. An unset light engine inherits the regular engine, and an unset light model inherits the regular model when the engines match. With no model selection, Claude workers use `opus` and Codex workers follow their own Codex settings. **Use configured default** in a launch report means that Codex selects the model at startup. Clear a setting with `stoner config unset <key>`.

Workers start with `medium` reasoning effort by default on both engines, including when Codex selects the model. Pick another level for one handoff with `--effort low|medium|high|xhigh` (MCP `effort`); it also overrides the level chosen by `worker_model_policy`. A level the engine does not support is refused before launch, and the launch report shows the level in use. A worker relaunched by automatic reassignment goes back to the default model and effort. For example: `stoner send --kind handoff --to new --model claude-opus-5-6 --effort xhigh "…"`. To use Persistent mode, enable it in the worker's Codex session.

With `stoner config set worker_model_policy auto`, a new worker without an explicit `--model` gets its model and effort from the remaining usage (`stoner usage`): step down when little is left and the reset is far, step up when plenty is left and the reset is near, and use the light tier for `--light` work. The launch report shows the reason. The policy never picks `xhigh`. `suggest` only shows the suggestion. Rules are the terminal-only keys `usage_down_rules`, `usage_up_rules`, `usage_down_on_pace` and `usage_light_left_pct`.

You can select `gpt-6.3-astra` for a Codex worker. For a newer model missing from Stoner's list, set the corresponding engine to `codex` first. Stoner warns about unlisted Codex IDs. Availability depends on your provider and account. Malformed IDs and known models for the wrong engine still block launch. A one-off override outside the configured profiles and previously allowed models requires `model: <ID>` or `모델: <ID>` on the first line of the original channel request. The full ID of the default Claude model (`claude-opus-5-6`) counts as `opus` and needs no such line.

### Skipping permission prompts per folder (`worker_permission_bypass_dirs`)

A worker started with `stoner send --to new` skips permission prompts when its work folder is inside one of these folders (subfolders included). The default is an empty list, so every session prompts as before. Set `stoner config set worker_permission_mode explicit` to require `--bypass` for each launch. A verified dispatcher can then run `stoner send --kind handoff --to new:<cwd> --bypass "…"` in an approved folder. This option is restricted to unprotected requests within the configured work root. Set the mode back to `auto` to apply the approved folder list automatically.

```
stoner config set worker_permission_bypass_dirs '["~/stoner", "~/stoner-wt"]'   # commas also work
```

- Inside the list: Claude starts with `--permission-mode bypassPermissions`; Codex starts with `--ask-for-approval never --sandbox workspace-write`. The Codex sandbox stays on, so writes outside the work folder and `writable_roots` are still blocked, and a blocked command fails instead of asking.
- Outside the list (other repositories, server work, …) and the dispatcher are unchanged. Workers relaunched by failover follow the same folder rule.
- Folders are compared as real paths, with symlinks and `..` resolved. `~/stoner-wt2` is not inside `~/stoner-wt`. Relative paths, the home folder and any folder above it (`/`, `/Users`) are rejected.
- The value only takes effect after approval at a terminal without an agent marker, by typing the number shown (`stoner config approve worker_permission_bypass_dirs`). It is ignored before approval and after any change, so a worker cannot widen it to skip its own prompts. It is also editable from the `stoner top` settings view and the web dashboard; approval uses the same terminal step.

The stoner guard hook keeps running in these workers. Stoner data and settings checks that would prompt are denied instead (nobody is there to answer), and the guard also denies what Claude Code's own prompt used to stop beyond "up to a PR": secret reads, writes or deletes outside the work folder, writes to agent settings (`~/.claude`, `~/.codex`, shell rc), merge/release, and pushes to the default branch or force pushes ([security](security.md#worker-folders-that-skip-permission-prompts)). Restrictions on sessions working on someone else's request are unchanged.

Risk and scope: inside a listed folder, ordinary work such as editing files, running shell commands, pushing a work branch and opening a PR goes ahead without prompts. List only folders whose repository you are happy to leave "autonomous up to a PR". For Claude workers the guard blocks merge, release and pushes to the default branch; for Codex workers they must be held by the instructions, review and branch protection. Claude Code `permissions.deny` rules still apply in bypass mode, so put commands that must never run there. Claude Code may ask you to accept a warning the first time bypass mode is used; accept it once at the computer.

Its exact instructions are `dispatcher_prompt()` in `src/stoner/ingress.py` (summary: [ingress v1](spec/ingress-v1.md#dispatcher-안내문-요지)); your own principles file can add to them (dispatcher home folder and principles, above).

A Stoner-rendered `from <sender> · dispatcher assignment` identifies a verified handoff, including one issued by worker failover. Codex workers read it with MCP `inbox`, mark it accepted with `ack` and start in that same turn. Reply to the handoff before marking it completed. A channel or terminal reference quotes the original request for context. Confirm protected actions with the user through the trusted channel.

Replies carry no assignment mark. When the dispatcher uses `--reply` on a completed handoff or the worker’s direct response, only the sender sees a reminder. The recipient may treat a reply as information. Send a new handoff to request more work.

A task in `waiting-user` or `waiting-session` pauses its lease. The same assignment gets a fresh lease when the wait ends. With automatic failover enabled, Stoner wakes the worker once when that lease expires, even after a wait of over 48 hours. After 48 hours of inactivity, a confirmed exit triggers only an informational notice. Work that ended before failover approval stays on the cleanup list.

If a new Codex worker stops at **Trust this folder?**, check the cmux tab named in the notice. Verify the folder before selecting **Trust and continue** and pressing Enter. Stoner keeps the launch reservation while it can identify the prompt and never selects an option for you.

For an idle Codex worker in cmux, the watchdog can submit a fixed inbox notice once it verifies the process and an empty agent prompt. Draft text and approval prompts hold the wake. Queue acceptance and cmux submission are separate from the hook picking up the message and the worker accepting the handoff. See [watchdog v1](spec/watchdog-v1.md).

## Codex App Server approvals in Telegram

Use an installed Codex CLI (tested against 0.172.0) and a dedicated Telegram bot whose token only the operator controls. Open a private chat with that bot and press **Start** first. Stoner verifies the chat against the numeric Telegram user ID before starting Codex. From a trusted terminal in the project directory, start a single Codex turn.

```sh
stoner codex-telegram --telegram-user <your-numeric-user-id> 'Review this change'
```

Enter the bot token at the hidden prompt. Keep this process running and use one process per bot. The existing Stoner listener uses its own bot. The command uses the project's effective Codex sandbox and requires user approvals.

When Codex asks for a supported local shell command in this directory, the bot shows the full command with **Allow once** and either **Decline** or **Cancel**, according to the request. Pressing a button removes both buttons and marks the decision as sent. The card then shows the command result reported by Codex. The card expires after two minutes. The client declines requests it cannot present safely, including additional permissions, network and file approvals. A Telegram or App Server disconnect ends the turn. Existing terminal sessions continue using their own approval prompts.

On Codex CLI 0.172.0, start a Plan mode turn with `stoner codex-telegram --plan --telegram-user <your-numeric-user-id> 'Ask me to choose an option'`. Telegram supports one blocking question with two or three predefined choices. A free-text answer requires an interactive Codex session. An unsupported question, an expired card, or a delivery failure ends the dedicated turn without an answer. Review the prompt and start a new turn in interactive Codex.

To read the Codex Telegram approval ledger, run `stoner approval`. Make the decision in the Telegram card for this turn.

## Escalating a risky Codex prompt from a cmux tab

The dispatcher keeps handling safe Codex prompts in worker tabs itself. When a command prompt is risky (it changes the real home or DB, deletes, pushes, publishes or installs) and the user is away from the computer, the dispatcher can hand that one prompt to the user:

```bash
stoner remote escalate --surface <cmux-surface-uuid> --reason "force push to main"
```

Stoner reads that tab's screen, takes the Codex `Would you like to run the following command?` prompt and checks it against the pending command that the Codex `PermissionRequest` hook recorded for that session (the stoner hooks must be trusted in Codex). It escalates only when the two are the same command, ignoring only whitespace from line wrapping; with no record, or a different one, it refuses. It records that hook command with a hash of the prompt text. The listener posts the command and a one-time `/run` code (and **Run** / **Deny** buttons when they are on) to the user's approval conversation, the same place as risky Claude prompts ([user-run v1](spec/user-run-v1.md)). The main chat only gets a masked notice. The agent's own `Reason:` line is not shown; the dispatcher's `--reason` is shown as a dispatcher note.

- Only the user's code or button press answers. The dispatcher can escalate but cannot approve. The command refuses callers other than the dispatcher session; a record written to the DB some other way is not trusted either (see the next point).
- Before posting and again right before typing a key, the listener re-reads the same tab. Keys go in only when the prompt text hash and the command match the escalated prompt, the hook record is still the open request, and the session still runs in that tab. A command longer than the screen therefore cannot be escalated. Otherwise the request is closed as stale and nothing is typed.
- Allowing presses Enter only when the selection is on the one-time option (`Yes, proceed`). Denying presses Esc (`No, and tell Codex what to do differently`).
- Codes are one-time, expire with the remote-answer TTL, and are accepted only from the approved user in the approval conversation. The same prompt is escalated once.
- Commands with secret-like values or hidden characters, file edit prompts and other prompt kinds are refused. So is a prompt whose command text contains a line shaped like the prompt header or a numbered option (`1. …`), since such lines could hide part of the command or fake the selection. The options must be the last block on screen, starting with `Yes, proceed` and ending with a `No, …` option. Answer those on the computer.
