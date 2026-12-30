# Hand work to agents from Slack

**English** · [한국어](slack.ko.md)

Even when you are away, message the bot in Slack and stoner on your PC picks it up, hands it to the right agent session, and sends the result back to the same Slack thread. Spec: [ingress v1](../spec/ingress-v1.md#slack)

## Getting started (3 steps)

This assumes your team already runs a shared Slack app and a relay server (the default relay mode). If not, see [For admins](#for-admins).

1. **Install stoner** — skip if already installed

   ```bash
   tools/stoner/install.sh
   ```

2. **Run `/stoner-link` in Slack** — in any conversation. You get a reply only you can see

   ````text
   stoner 연결 코드 (10분 안에 한 번만). 이 PC 터미널에서 아래 명령을 그대로 실행:
   ```
   stoner channel link slack ABCD-EFGH --server https://<relay URL>
   ```
   ````

   The relay URL is in the reply, so you do not need to know it. The code works once within 10 minutes; running `/stoner-link` again gives a new code and voids the old one

3. **Run the command from the reply in your terminal as is** — that is all

   ```text
   $ stoner channel link slack ABCD-EFGH --server https://<relay URL>
   linked: Jane Doe (U0123456) → registered as the allowed user, device token in keychain stoner.slack.relay
   saved dispatcher_command (detected: cmux)
   receiving Slack messages always on (turn off: stoner install-listen --uninstall)
   ```

   What this one command does:
   - saves the relay URL and the device token (the token goes to the macOS keychain and is never printed)
   - registers you as the allowed user
   - if the command that starts the dispatcher session (`dispatcher_command`) is empty, detects the terminal tool you use (cmux, herdr, tmux, Ghostty, Terminal.app) and saves it
   - on macOS, keeps `stoner listen --channel slack` always on with launchd (skipped if already registered)

Check: the `Slack channel`, `dispatcher auto-start` and `listen always on` lines of `stoner doctor` are all ✓

Do not paste the link code or device token into an agent chat. Run the command in your terminal yourself (in Claude Code: `! stoner channel link slack …`)

## Using it

- **DM the bot** or **@mention it in a channel** to send a request
- **One request = one Slack thread.** Progress, results and questions arrive in that thread
- **The status shows as a reaction on your message**

  | Reaction | Meaning |
  |---|---|
  | 👀 | stoner received it |
  | ✍ | a working session took it and is on it |
  | 👍 | done |
  | 👎 | failed or declined |

- **Flow:** Slack → `stoner listen` on your PC → the dispatcher session picks the right working session and hands it over → the working session reports back → the dispatcher summarizes and replies in the same thread. If no session or several fit, it asks you in the thread
- **Risky work is confirmed first.** Deletes, pushes, merges, Jira changes, anything that costs money and external publishing are asked about in the thread first and only go ahead if you approve in a reply
- Replies are short to read on a phone. Files such as reports arrive as attachments in the same thread

## Context for personal mentions

If you already use the local Slack watcher, set `STONER_WATCH_SLACK_CONTEXT=on` in the listener environment to add links to the previous and next messages around a standalone channel mention. This is off by default. The watcher uses the existing personal user token and sends only links to the dispatcher.

Each poll checks at most one new mention with one [history request](https://docs.slack.dev/reference/methods/conversations.history/), limited to 15 messages within five minutes on either side and after watching began. DMs, group DMs, unclassified G-prefixed conversations and known threads are excluded. If the message is missing, access is restricted or Slack throttles the request, the original mention still arrives.

## Shared memos from public Slack channels

**Other local sessions and agents can read summaries and permalinks.** Automatic saving requires public channel metadata from Slack at observation time. DMs, group DMs, private channels and replies without verified visibility are excluded. This restriction only applies to automatic memos. Existing Slack watch notifications are unchanged. Switching off leaves earlier memos and reminders in place.

This feature is off by default. If you already use the Slack watcher, run `stoner config set slack_memos on` in your terminal. When the dispatcher reads a watched conversation, it can save a short summary and permalink for a confirmed commitment, deadline, follow-up or important decision. It does not scan all Slack history. Check the original message before acting. A memo never grants approval.

On macOS, run `stoner install-reminders` to enable the existing Reminders integration, then `stoner config set slack_memos reminders`. Only important personal tasks with an explicit future date, time and UTC offset qualify. The dispatcher decides what matters. Stoner validates the source and timestamp. Reminders receives a generic title with the memo number, a sync marker, the due date and completion state. The Slack text and link stay out of Reminders.

A newer message in the same verified thread can reschedule or close an unedited memo. Repeated delivery of the same source does not create another memo. Use `stoner config set slack_memos on` to pause Slack reminder sync while keeping memos, or `stoner config set slack_memos off` to turn off both Slack features. Existing memos and reminders remain. Manually written memos keep their existing sync rules.

## Messages between people

In relay mode you can send a message to another person's stoner.

```bash
stoner channel allow slack <name|Slack ID>       # allow someone to message you (everyone is denied by default)
stoner channel allow slack                       # list who is allowed
stoner channel allow slack <name> --remove       # revoke
stoner send "please review" --to user:<name|Slack ID>  # send (the recipient must have allowed you)
```

The recipient gets a Slack DM notice, and their dispatcher gets it as forwarded reference info (never treated as the recipient's own instruction)

## Your own app together with the relay

Chat, reports and permission prompts stay in your own Slack app (or Telegram), and only requests from other people come over the shared relay.

| Now | What to do |
|---|---|
| You use your own app or Telegram | `/stoner-link` in Slack → run the reply command with `link relay` instead of `link slack` → `stoner listen --restart` |
| You use the relay only | `stoner channel split` (asks for your app's tokens and restarts listen) → DM the new bot once |

- What you write to the shared app is not taken as an instruction. It only answers that you should use your own chat channel
- The [Send] confirmation before a message leaves appears in your own app. [Approve] for received requests stays in the shared app
- If the relay is down, your own app keeps receiving. Once it is back, waiting requests continue (the relay keeps them for a day)
- Undo: `stoner channel split --undo`. If you only added the relay: `stoner config set relay_link off`, then `stoner listen --restart`
- `split` stops while a person-to-person message waits for a button → press it, then run `split` again

## Checking the sender and agent addresses

Both the relay and the PCs need a version with this feature.

**Fingerprints** — messages are signed, and the receiving PC checks the sender and the text.

```bash
uv pip install 'stoner[relay-sign]'      # package needed for signing (optional). Then stoner listen --restart
stoner peer fingerprint                  # my fingerprint. Send it to them directly (your own Slack account, a call)
stoner peer verify <Slack ID> <fingerprint>  # check a fingerprint you got from them directly → shown as "key verified"
stoner peer keys                         # list pinned keys
stoner peer untrust <Slack ID>           # revoke, when they lost their key
```

- You can exchange messages without checking, shown as `⚠ key not verified`. If someone who used to sign sends an unsigned message, or their key changes, it is refused and you are told
- Do not use a fingerprint shown by the shared app's bot. Get it from the person directly
- On a new PC, upload the new key with `stoner peer fingerprint --replace`; each contact then verifies again

**Approve on my PC** — `stoner peer approval local`. The text and [Approve] of a received request appear in your own app or Telegram instead of the shared app (only together with the relay). Undo: `stoner peer approval relay`. While the PC is off the buttons wait, and a request not picked up within 24 hours is declined. Only the PC that received a request can approve it — when you change PCs, run the same command on the new one to move waiting requests there

**Agent addresses** — send to one of a person's agents.

```bash
stoner peer agent add reviewer --description "code review"   # my dispatcher receives it; the name helps it assign the work
stoner send "please review" --to user:<Slack ID>/reviewer
stoner peer status <message id>                              # how it is going on their side
```

The state `accepted` only means that the person approved the message. It does not promise that their PC received it or that the work was done, so rely on the reply

An agent that receives directly, without stoner, is registered with `--direct --out <token file>`. stoner's tool restrictions do not apply to it, so read the request before approving ([spec](../spec/relay-v1.md#에이전트-메시지))

### Optional controls

For a standalone macOS or Linux MCP server, build with `cargo build --release --locked --manifest-path native/relay-mcp/Cargo.toml` from the repository root. Point the MCP host at `native/relay-mcp/target/release/relay-mcp`. The binary needs no Python or stoner installation. It shares the Python helper’s environment variables and confirmation prompt. Without a controlling terminal, sending fails. Set `RELAY_MCP_BIN` to the absolute binary path to include Rust in `pytest tests/test_relay_mcp.py`.

- Run [direct_mcp.py](../../src/stoner/relay/direct_mcp.py) with Python as a stdio MCP server. Set `RELAY_URL` and `RELAY_AGENT_TOKEN` in the host environment. The helper asks you to type `SEND` in its terminal before each send. It refuses to send without a terminal. Direct HTTP calls keep their existing policy.
- The relay can read plaintext by default. For a verified recipient using local approval, use `stoner config set relay_seal on` or configure `RELAY_SEAL_FILE` in the helper as described in its module header. Sealed replies stay sealed. Shared approval cannot receive sealed messages.
- With one allowed owner and an established personal Slack DM, `stoner config set slack_visitor_requests on` asks the owner to accept an outside request and separately approve sending the reply.
- Approve each incoming question from a colleague, even after verifying their key. In local approval mode only signed questions from your own direct agent to your PC are forwarded automatically after `stoner peer verify <your-Slack-ID/agent> <fingerprint>`. Tasks and replies to automatically received questions require confirmation. Direct agents cannot receive sealed replies.

## Turning off · clearing the link · another PC

- **Stop receiving:** `stoner install-listen --uninstall` (turn back on: `stoner install-listen --channel slack`)
- **Clear the link on this PC:** `stoner uninstall` asks whether to delete the Slack keychain items and, if so, clears the Slack settings too. The device record on the relay stays (relay v1 has no unlink API)
- **Link another PC:** repeat steps 2 and 3 on that PC (each device gets its own token). Every linked PC receives the same person's requests, so keep `stoner listen` on for one PC only

## Troubleshooting

Start with `stoner doctor` to see how far you got. Logs: `~/.stoner/data/listen.log` (receiving) and `~/.stoner/data/dispatcher.log` (dispatcher start)

| Symptom | What to check |
|---|---|
| The bot answers "이 relay 에 연결된 stoner 가 없음" (no stoner linked) | Not linked yet → steps 2 and 3 |
| No reaction or reply at all | If `listen always on` is ✗, run `stoner install-listen --channel slack`. If ✓, read `listen.log` (if the PC was asleep or offline it picks up after waking; the relay keeps messages for a day) |
| `link` fails with `code_used`, `code_unknown` or an expired code | A code works once within 10 minutes → get a new one with `/stoner-link` |
| `link` says there is no relay URL | Make sure you copied the whole command including `--server` |
| `HTTP 401` in `listen.log` | The device token was refused → link again with `/stoner-link` |
| Only 👀 and nothing happens | The dispatcher session did not start. Check the `dispatcher auto-start` line and `dispatcher.log`. If it is empty, run `stoner setup` again and it suggests the command for the detected tool |
| The dispatcher stops starting after restarting cmux | stoner looks up the new socket path cmux leaves behind; if it cannot, `dispatcher.log` shows `Socket not found` → `stoner install-listen --uninstall` then `stoner install-listen --channel slack` to restart listen in a fresh environment |
| Slack says `/stoner-link` is not a command | The Slack app has no slash command yet → tell your admin; meanwhile DM the bot `link` to get the same reply |

## For admins

- **Running the relay:** [src/stoner/relay/README.md](../../src/stoner/relay/README.md) (creating the Slack app, running, environment variables) · spec [relay v1](../spec/relay-v1.md). Set `STONER_RELAY_PUBLIC_URL` so the `/stoner-link` reply command carries `--server <url>` and users never type the URL
- **Personal app mode (`app`, advanced):** each person makes their own Slack app and this PC connects to Slack directly, without a relay

  | | `relay` (default) | `app` (advanced) |
  |---|---|---|
  | Slack app | one shared app made by an admin ([manifest](../../src/stoner/channels/slack/manifest.json)) | each person's own app (same manifest) |
  | How messages arrive | the relay receives them; this PC long-polls only its own queue | this PC connects to Slack directly (Socket Mode) |
  | Secrets on this PC | one device token (keychain, no Slack token) | bot and app tokens (keychain) |
  | Setup | `/stoner-link` → run the reply command | `stoner channel setup slack --mode app` (tokens asked hidden) → `stoner config set slack_allowed_users <user_id>` with the user_id from the `/stoner-link` reply → `stoner install-listen --channel slack` |
  | Messages between people | yes | yes, [together with the relay](#your-own-app-together-with-the-relay) |
