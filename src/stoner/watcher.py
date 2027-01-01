"""Usage-based, read-only polling for the dispatcher. Never route observations through ingress."""
from contextlib import closing
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time

from stoner import mailbox, news, store, tasks
from stoner.periodic_check import DAY, FAILED, _command

ALERT_AFTER = 3  # consecutive failures before the dispatcher hears about a source
MAX_BACKOFF = 3600
FAILING = "failing sources"  # watcher_state row: sources already reported as failing


def local(conn, now):
    items = {}
    # Rows added for directly opened sessions close themselves (tasks.settle_direct).
    for tid, in conn.execute(f"""
        SELECT t.id FROM task t JOIN agent_session s ON s.session_id=t.owner
        WHERE t.done_at IS NULL AND s.ended_at IS NOT NULL AND s.continued_in IS NULL AND NOT ({tasks.DIRECT_ROW})
    """):
        items[f"task #{tid}"] = "owner session ended"
    for tid, repo, number in conn.execute("""
        SELECT t.id,p.repo,p.number FROM task t JOIN session_pr sp ON sp.session_id=t.owner
        JOIN pull_request p ON p.url=sp.url WHERE p.state='MERGED' AND t.done_at IS NULL
        AND t.state IN ('review','waiting-session','waiting-user') AND sp.created_at>=t.created_at
    """):
        items[f"task #{tid} · {repo}#{number}"] = "merged, check pending task"
    for mid, in conn.execute("""
        SELECT id FROM memo WHERE done_at IS NULL AND COALESCE(kind,'') != 'done'
        AND (until_at IS NULL OR until_at>?) AND COALESCE(changed_at,created_at)<=?
    """, (now, now - 30 * DAY)):
        items[f"memo #{mid}"] = "unchanged for 30 days"
    return items


def pr_status(row, previous=""):
    parts = [row.get("reviewDecision") or "open"]
    reviews = row.get("latestReviews") or []
    if reviews:
        latest = max(reviews, key=lambda r: r.get("submittedAt") or "")
        parts.append(f"{latest['state']} {latest.get('submittedAt', '')}")
    mergeable = row["mergeable"]
    if mergeable == "CONFLICTING" or (mergeable == "UNKNOWN" and "conflict" in previous.split(" · ")):
        parts.append("conflict")
    if any((c.get("conclusion") or c.get("state")) in FAILED for c in row["statusCheckRollup"] or []):
        parts.append("CI failed")
    return " · ".join(parts)


def prs(repo, old):
    items, removed = {}, {}
    for query, role in (("author:@me", "mine"), ("review-requested:@me", "review requested")):
        rows = json.loads(_command(["gh", "pr", "list", "--repo", repo, "--state", "open",
                                    "--search", query, "--limit", "1000", "--json",
                                    "number,reviewDecision,latestReviews,mergeable,statusCheckRollup"]))
        if len(rows) >= 1000:
            raise ValueError("GitHub search limit")
        for row in rows:
            number = str(row["number"])
            items[number] = f"{role} · {pr_status(row, old.get(number, ''))}"
    for number in old.keys() - items.keys():
        try:
            state = json.loads(_command(["gh", "pr", "view", number, "--repo", repo, "--json", "state"]))["state"]
        except subprocess.TimeoutExpired:  # Each one can take 90 s. Leave the rest for the next round.
            items.update((n, old[n]) for n in old.keys() - items.keys() - removed.keys())
            break
        except (subprocess.SubprocessError, ValueError, KeyError):
            items[number] = old[number]  # Look this PR up again next round without holding back the others.
            continue
        removed[number] = "no longer listed" if state == "OPEN" else state
    return items, removed


def _jira(condition):
    rows = json.loads(_command(["acli", "jira", "workitem", "search", "--jql", f"assignee = currentUser() AND {condition}",
                                "--fields", "key,status", "--paginate", "--json"]) or "[]")
    return {r["key"]: r["fields"]["status"]["name"] for r in rows}


def jira(old):
    """Read open tickets only. Finished ones are read just when a known ticket leaves that list. That read has no
    date limit: snapshots from 0.2.20 hold every finished ticket, and each must compare equal to stay silent."""
    items = _jira("statusCategory != Done")
    gone = old.keys() - items.keys()
    done = _jira("statusCategory = Done") if gone else {}
    return items, {key: done.get(key, "no longer listed") for key in gone}


def collect(conn, source, old, now):
    if source == "slack":
        return slack(old, now, digest=news.enabled(conn),
                     capture=store.get_setting(conn, "slack_memos", "off") in ("on", "reminders"))
    removed = {}
    if source == "local":
        items = local(conn, now)
    elif source == "jira":
        items, removed = jira(old or {})
    else:
        items, removed = prs(source[3:], old or {})
    if old is None and source != "local":
        return items, []
    lines = []
    digest_pr = source.startswith("pr:") and news.enabled(conn)
    for key, value in (items | removed).items():
        before = (old or {}).get(key)
        if before != value:
            change = f"{before} → {value}" if before else value
            if digest_pr and not re.search(r"\b(APPROVED|CHANGES_REQUESTED|MERGED|CI failed)\b", value):
                url = f"https://github.com/{source[3:]}/pull/{key}"
                lines.append((f"{url}:{now}", url, f"PR #{key} · {change}"[:500], False))
            else:
                lines.append(f"{key} · {change}"[:180])
    return items, lines


def poll(conn, source, now, batch, *, automatic=False):
    row = conn.execute("SELECT snapshot FROM watcher_state WHERE source=?", (source,)).fetchone()
    previous = row[0] if row else None
    snapshot, lines = collect(conn, source, json.loads(previous) if previous else None, now)
    if automatic and previous is None and source != "local":
        lines.insert(0, f"Watching {source} automatically · set STONER_WATCH=local for local checks only")
    current = json.dumps(snapshot, sort_keys=True)
    if previous == current and not lines:
        return
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT snapshot FROM watcher_state WHERE source=?", (source,)).fetchone() != row:
            return  # Another listener already advanced the snapshot.
        queued = [(*item, now) for item in lines if isinstance(item, tuple)]
        if queued:
            conn.executemany("INSERT OR IGNORE INTO watch_news(event_key,url,content,is_dm,received) VALUES (?,?,?,?,?)", queued)
            lines = [item for item in lines if isinstance(item, str)]
        from stoner import slack_memo
        guide = slack_memo.guidance(conn) if source == "slack" else ""
        for i in range(0, len(lines), batch):
            body = "\n".join(lines[i:i + batch])
            if guide:
                body += "\n" + guide
            mailbox.send(conn, kind="event", sender="stoner", to_type="role", to_value="dispatcher",
                         subject=f"watch · {source} · {int(now)} · {i // batch + 1}", body=body, now=now)
        conn.execute("INSERT OR REPLACE INTO watcher_state VALUES (?,?)", (source, current))


def discover(conn, now):
    from stoner.channels import keychain

    sources = []
    if shutil.which("gh"):
        repos = os.getenv("STONER_WATCH_REPOS")
        rows = conn.execute("SELECT url FROM pull_request WHERE state='OPEN' OR updated_at>=?", (now - 30 * DAY,))
        for url, in rows:
            match = re.fullmatch(r"https://github[.]com/([\w.-]+/[\w.-]+)/pull/[0-9]+/?", url)
            if match and (repos is None or match[1] in repos.split(",")):
                sources.append(f"pr:{match[1]}")
    if shutil.which("acli") and conn.execute(
            "SELECT 1 FROM work_unit WHERE ticket_key IS NOT NULL AND jira_status IS NOT NULL AND closed_at IS NULL LIMIT 1"
    ).fetchone():
        sources.append("jira")
    if keychain.exists("stoner.slack.user"):
        sources.append("slack")
    return sorted(set(sources))


def _round(stop, sources, failures, now, seconds, batch, automatic, log, complete=True):
    """Poll each source that is due and retry a failing one less often, up to hourly.
    failures: {source: (count, next try, error)}. complete: sources is the full current list (discovery worked)."""
    healthy = set()
    for source in sources:
        if stop.is_set():
            return
        count, retry_at, _ = failures.get(source, (0, 0, ""))
        if now < retry_at:
            continue
        try:
            with closing(store.connect()) as conn:
                poll(conn, source, now, batch, automatic=automatic)
        except Exception as exc:
            log(f"watch {source}: {type(exc).__name__}")
            failures[source] = count + 1, now + min(seconds * 2 ** count, max(seconds, MAX_BACKOFF)), type(exc).__name__
        else:
            failures.pop(source, None)
            healthy.add(source)
    if complete:
        for source in failures.keys() - set(sources):
            del failures[source]
    _report(sources if complete else None, failures, healthy, now, seconds)


def _report(sources, failures, healthy, now, seconds=300):
    """Tell the dispatcher once when a source keeps failing and once when it works again. What was reported is saved
    with the notice, so a restart does not repeat it and a notice that could not be stored is sent next round."""
    down = {s for s, (count, _, _) in failures.items() if count >= ALERT_AFTER}
    with closing(store.connect()) as conn:
        if sources and healthy and ("slack" not in sources or "slack" in healthy) and news.enabled(conn):
            monitored = ["slack"] if "slack" in sources else sources
            with conn:
                conn.execute("INSERT OR REPLACE INTO watcher_state VALUES ('news poll',?)",
                             (json.dumps([now, max(news.STALL_SEC, 2 * seconds), monitored]),))
        row = conn.execute("SELECT snapshot FROM watcher_state WHERE source=?", (FAILING,)).fetchone()
        reported = set(json.loads(row[0])) if row else set()
        current = (reported | down) - healthy
        if sources is not None:
            current &= set(sources)
        if current == reported:
            return
        newly_down = current - reported
        if "slack" in newly_down and news.enabled(conn) and news.already_alerted(conn, "poll"):
            newly_down.remove("slack")
        lines = [f"{s} · failed {failures[s][0]} times in a row ({failures[s][2]})"
                 + ("" if s == "local" else " · check its login or network") for s in sorted(newly_down)]
        lines += [f"{s} · working again" for s in sorted(reported & healthy)]
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if lines:
                mailbox.send(conn, kind="event", sender="stoner", to_type="role", to_value="dispatcher",
                             subject=f"watch · sources · {int(now)}", body="\n".join(lines), now=now)
            conn.execute("INSERT OR REPLACE INTO watcher_state VALUES (?,?)", (FAILING, json.dumps(sorted(current))))


def start(stop, log):
    automatic = "STONER_WATCH" not in os.environ
    enabled = set(os.getenv("STONER_WATCH", "local").split(","))
    sources = ["local"] if "local" in enabled else []
    if "pr" in enabled:
        repos = dict.fromkeys(os.getenv("STONER_WATCH_REPOS", "").split(","))
        sources.extend(f"pr:{r}" for r in repos if re.fullmatch(r"[\w.-]+/[\w.-]+", r))
        if not any(s.startswith("pr:") for s in sources):
            log("watch: missing STONER_WATCH_REPOS")
    sources.extend(s for s in ("jira", "slack") if s in enabled)
    if not sources:
        return
    try:
        seconds = max(60, int(os.getenv("STONER_WATCH_SECONDS", "300")))
        batch = min(20, max(1, int(os.getenv("STONER_WATCH_BATCH", "10"))))
    except ValueError:
        log("watch: invalid interval or batch size")
        return

    def run():
        failures = {}
        while not stop.is_set():
            extra, complete = [], True
            if automatic:
                try:
                    with closing(store.connect()) as conn:
                        extra = discover(conn, time.time())
                except Exception as exc:
                    complete = False
                    log(f"watch discovery: {type(exc).__name__}")
            try:
                _round(stop, sources + extra, failures, time.time(), seconds, batch, automatic, log, complete)
                with closing(store.connect()) as conn:
                    news.refresh(conn, time.time(), log=log)
            except Exception as exc:  # the notice itself could not be stored
                log(f"watch notice: {type(exc).__name__}")
            stop.wait(seconds)

    threading.Thread(target=run, daemon=True, name="stoner-watch").start()


def _search(web, query):
    page = 1
    while True:
        result = web.call("search.messages", {"query": query, "sort": "timestamp", "count": 100, "page": page})["messages"]
        yield from result["matches"]
        if page >= result.get("paging", {}).get("pages", 1):
            return
        page += 1


def _mention_context(web, channel, ts, url, start, now):
    """Only link neighbours of a visible, standalone hit. Never forward their text."""
    from stoner.channels import ChannelError

    try:
        rows = web.call("conversations.history", {
            "channel": channel, "oldest": str(max(start, float(ts) - 300)),
            "latest": str(min(now, float(ts) + 300)), "limit": 15,
        }, timeout=5)["messages"]
        for i, item in enumerate(rows):  # newest first
            if item.get("ts") != ts:
                continue
            if item.get("reply_count") or item.get("thread_ts"):
                break
            links = []
            for label, idx in (("before", i + 1), ("after", i - 1)):
                if 0 <= idx < len(rows):
                    neighbour = rows[idx].get("ts", "")
                    if re.fullmatch(r"[0-9]+[.][0-9]+", neighbour) and start < float(neighbour) <= now:
                        links.append(f" · {label} {url.rsplit('/', 1)[0]}/p{neighbour.replace('.', '')}")
            return "".join(links)
    except (ChannelError, AttributeError, KeyError, TypeError, ValueError):
        pass  # a failed optional read must never suppress the mention
    return ""


def slack(old, now, *, digest=False, capture=False):
    from datetime import date
    from urllib.parse import parse_qs, urlsplit

    from stoner.channels import ChannelError, keychain
    from stoner.channels.slack.app import SlackWeb, bot_token

    web = SlackWeb(keychain.get("stoner.slack.user"), pattern=re.compile(r"xoxp-[\w-]+"), label="user")
    auth = web.call("auth.test")
    uid = auth["user_id"]
    account = f"{auth['team_id']}:{uid}"
    initial = not old or old["account"] != account
    if initial:
        old = {"account": account, "start": now, "until": now, "seen": {}, "threads": {}}
    since = max(old["start"], old["until"] - 600)
    after = date.fromtimestamp(since - DAY)
    seen = {k: ts for k, ts in old["seen"].items() if ts >= now - 7 * DAY}
    lines = []
    bot = None
    context = os.getenv("STONER_WATCH_SLACK_CONTEXT") == "on"

    # Bind later corrections to the actual Slack thread. Keep no message text or raw DM links here.
    proofs = {k: v for k, v in old.get("public_memo_threads", {}).items() if v[0] >= now - 7 * DAY} if capture else {}

    def remember(channel, msg, *, own=False, parent=None):
        if not capture:
            return
        info = msg.get("channel")
        # Replies may omit channel metadata. Never infer visibility from the ID or parent.
        if (not isinstance(info, dict) or info.get("id") != channel or not channel.startswith("C")
                or info.get("is_private") is not False
                # search.messages may omit is_channel but explicitly excludes group DMs.
                or info.get("is_channel", info.get("is_mpim") is False) is not True
                or any(info.get(flag, False) is not False for flag in ("is_im", "is_mpim", "is_group"))):
            return
        ts = msg["ts"]
        root = parent or msg.get("thread_ts") or parse_qs(urlsplit(msg.get("permalink", "")).query).get("thread_ts", [ts])[0]
        url = f"{auth['url'].rstrip('/')}/archives/{channel}/p{ts.replace('.', '')}"
        proofs[hashlib.sha256(url.encode()).hexdigest()] = [
            float(ts), hashlib.sha256(f"{account}:{channel}:{root}".encode()).hexdigest(), own]

    def own_bot(msg, info):
        """The direct chat with the connected app. listen already receives what the user writes there."""
        nonlocal bot
        if bot is None:
            try:
                token = bot_token()
                me = SlackWeb(token).call("auth.test") if token else {}
            except ChannelError:
                me = {}  # a broken bot token must not stop the watch of other DMs
            bot = {me.get("user_id"), me.get("bot_id")} - {None, ""}
        return not bot.isdisjoint((msg.get("user"), msg.get("bot_id"), info.get("user"), info.get("name")))

    def record(channel, msg, kind, cutoff, parent=None):
        nonlocal context
        ts = msg["ts"]
        key = f"{channel}:{ts}"
        if msg.get("user") == uid or key in seen or not cutoff < float(ts) <= now:
            return
        url = f"{auth['url'].rstrip('/')}/archives/{channel}/p{ts.replace('.', '')}"
        info = msg["channel"] if isinstance(msg.get("channel"), dict) else {}
        dm = kind == "DM" or channel.startswith("D") or info.get("is_im", False)
        if dm:
            marker = hashlib.sha256(key.encode()).hexdigest()
            if marker in seen or own_bot(msg, info):
                return
        if digest:
            text = msg.get("text") or ""
            if dm:
                key = marker
                kind = "DM"
                if msg.get("bot_id") or msg.get("subtype") == "bot_message":
                    return
            elif re.search(rf"<@{re.escape(uid)}(?:[|][^>]*)?>", text):
                kind = "mention"
        if not dm:
            remember(channel, msg, parent=parent)
        seen[key] = float(ts)
        if digest and kind != "mention":
            lines.append((key if dm else url, url, f"{kind} · {text[:2000]}", dm))
        else:
            suffix = ""
            # G identifiers may also refer to group DMs. Require explicit channel evidence there.
            mpim = info.get("is_mpim", not channel.startswith("C"))
            if (context and kind == "mention" and not dm and mpim is False and channel.startswith(("C", "G"))
                    and not msg.get("thread_ts") and not msg.get("reply_count")
                    and "thread_ts=" not in (msg.get("permalink") or "")):
                context = False  # at most one additional history request per poll
                suffix = _mention_context(web, channel, ts, url, old["start"], now)
            lines.append(f"{kind} · {url}{suffix}")

    for query, kind in (("to:me", "DM"), (f"<@{uid}>", "mention")):
        for msg in _search(web, f"{query} after:{after}"):
            record(msg["channel"]["id"], msg, kind, since)

    # Search hits can carry the parent timestamp only in the permalink.
    threads = old["threads"]
    history = date.fromtimestamp(now - 7 * DAY) if initial else after
    for msg in _search(web, f"from:me after:{history}"):
        parent = msg.get("thread_ts") or parse_qs(urlsplit(msg.get("permalink", "")).query).get("thread_ts", [msg["ts"]])[0]
        if msg["channel"]["id"].startswith("D"):  # Already covered by to:me.
            continue
        key = f"{msg['channel']['id']}:{parent}"
        last = float(msg["ts"])
        if not initial and since < last <= now and not msg.get("bot_id"):
            remember(msg["channel"]["id"], msg, own=True, parent=parent)
        thread = threads.setdefault(key, {"last": last, "cursor": max(last, old["start"]), "checked": 0})
        thread["last"] = max(last, thread["last"])
        if not thread["checked"]:
            thread["cursor"] = max(old["start"], min(last, thread["cursor"]))
    threads = {k: v for k, v in threads.items() if v["last"] >= now - 7 * DAY}
    # Round robin for apps limited to one conversations.replies call per minute.
    due = [key for key, thread in threads.items() if thread["cursor"] < now]
    if due:
        key = min(due, key=lambda k: threads[k]["checked"])
        channel, parent = key.split(":")
        threads[key]["checked"] = now
        cursor = threads[key]["cursor"]
        try:
            result = web.call("conversations.replies", {"channel": channel, "ts": parent, "oldest": cursor,
                                                        "latest": now, "limit": 15})
        except ChannelError as exc:
            if "thread_not_found" in str(exc):
                del threads[key]
            else:
                # Keep the cursor for retry without blocking DM and mention delivery.
                if not threads[key].get("error"):
                    lines.append("Slack thread lookup unavailable · check access and rate limits")
                threads[key]["error"] = True
        else:
            threads[key].pop("error", None)
            replies = result["messages"]
            for msg in replies:
                if msg["ts"] != parent:
                    record(channel, msg, "thread", cursor, parent)
            threads[key]["cursor"] = float(replies[-1]["ts"]) if result.get("has_more") else now
    snapshot = {**old, "until": now, "seen": seen, "threads": threads}
    snapshot.pop("memo_threads", None)  # Older snapshots did not verify channel visibility.
    if proofs:
        snapshot["public_memo_threads"] = proofs
    else:
        snapshot.pop("public_memo_threads", None)
    return snapshot, lines
