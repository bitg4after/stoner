"""Agent board: an agent's tasks share a card when they are in the same state.

Read only. A card never moves because someone dragged it; it moves when the ledger says something changed.
Spec: docs/spec/agent-board.md. The questions are the rows of the "Needs you" page (top_web_data._responses), so both
pages always count the same requests and answer them through the same routes.

Cards carry codes and times, not sentences: the page writes the words. Nothing here is more private than what the task,
session and response lists already show. The operator-only question text is added later (top_history.with_board_questions).
"""
import re
from dataclasses import dataclass

from stoner import account, answers, assignment, goals, ingress, lanes, mailbox, store, sync, tags, tasks, top_web_data as web, waittab

BACKLOG, WORK, MINE, REVIEW, DONE = COLUMNS = ("backlog", "work", "mine", "review", "done")
UNREAD = 600  # a message that is not read for longer than this needs the user again
_GOAL_PREFIX = re.compile(r"^\s*\[(?:goal|목표)\s+#[^\]]*\]\s*", re.IGNORECASE)


@dataclass(frozen=True)
class Facts:
    """What place() may look at. Values only, so the rules can be read and tested without a database."""
    asks: bool = False  # an open request that waits for the user
    chores: bool = False  # something the user has to do, with nothing to answer
    states: tuple[str, ...] = ()  # stored states of the open tasks this agent holds
    lane: str | None = None  # lanes.view_state; None when no turn has been recorded
    crew: int = 0  # agents of its goal that still have work
    prs: int = 0  # open pull requests it created
    lead: bool = False  # leads an open goal
    member: bool = False  # works for an open goal, perhaps on a lead's direct request without a task of its own
    gone: bool = False  # it closed: only what it left open still counts


def place(f: Facts) -> tuple[str, str] | None:
    """(column, status) of an agent, or None when it holds nothing. The first rule that matches wins."""
    if f.asks:
        return MINE, "ask"
    if f.chores:
        return MINE, "chore"
    if f.gone:
        return (REVIEW, "review") if f.prs else None
    if not (f.states or f.lead or f.member or f.prs):
        return None
    if f.lane == lanes.RUNNING:
        return WORK, "running"
    if "waiting-session" in f.states:
        return WORK, "waiting"
    if f.crew:
        return WORK, "crew"
    if f.prs or "review" in f.states:
        return REVIEW, "review"
    return WORK, "starting" if f.lane is None else "stopped"


def title(text: str | None) -> str:
    """The work's own name: the goal is shown separately."""
    return web._text(_GOAL_PREFIX.sub("", text or "") or text)


def _sessions(conn) -> dict[str, dict]:
    """Sessions that are open by the rule the task list uses: no end record, and a live process unless it is Codex."""
    found = {}
    for sid, name, agent, pid, seen, prompt, ended in conn.execute(
        "SELECT session_id, title, agent, pid, last_seen_at, last_prompt_at, turn_ended_at FROM agent_session "
        "WHERE ended_at IS NULL AND continued_in IS NULL"
    ):
        if agent == "codex" or not pid or store._alive(pid):
            found[sid] = {"title": name, "agent": agent, "seen": seen or 0, "prompt": prompt, "turn_ended": ended}
    return found


def _open_prs(conn, now, live) -> dict[str, list[tuple[str, float]]]:
    """Open pull requests by session, oldest first, each under one session: a live one before a closed one, then the
    latest. sync refreshes the state for SESSION_PR_DAYS. After that, OPEN proves nothing without a recent check."""
    owner = {}
    for sid, url, created, checked in conn.execute(
        "SELECT sp.session_id, sp.url, sp.created_at, p.updated_at FROM session_pr sp JOIN pull_request p ON p.url = sp.url "
        "WHERE p.state = 'OPEN' ORDER BY sp.created_at, sp.url"
    ):
        sid = store.resolve_session(conn, sid)
        if created < now - sync.SESSION_PR_DAYS * 86400 and not (sid in live and checked >= now - 2 * 86400):
            continue
        if url not in owner or sid in live or owner[url][0] not in live:
            owner[url] = (sid, created)
    found = {}
    for url, (sid, created) in sorted(owner.items(), key=lambda item: (item[1][1], item[0])):
        found.setdefault(sid, []).append((url, created))
    return found


def _gone(conn, sid, live, now) -> bool:
    """It closed, or never started. A session that stoner has just launched is not in the ledger yet."""
    if sid in live:
        return False
    if conn.execute("SELECT 1 FROM agent_session WHERE session_id = ?", (sid,)).fetchone():
        return True
    launched = conn.execute("SELECT 1 FROM spawned_work WHERE session_id = ?", (sid,)).fetchone()
    return bool(launched) and not assignment._launching(conn, sid, now)


def _repo(conn, sid) -> str:
    row = conn.execute(
        "SELECT w.repo FROM session_worktree sw JOIN worktree w ON w.path = sw.worktree_path "
        "WHERE sw.session_id = ? AND sw.worked_at IS NOT NULL ORDER BY sw.worked_at DESC LIMIT 1", (sid,)).fetchone()
    return web._text((row[0] or "").rstrip("/").rsplit("/", 1)[-1]) if row else ""


def _asked_by(row) -> str | None:
    return next((target for view, target, _ in row["links"] if view == "sessions"), None)


def snapshot(conn, now, responses, *, task_rows=None) -> dict:
    """Every card, oldest question first and otherwise most recent first. responses: web._responses of the same read."""
    live = _sessions(conn)
    dispatchers = {store.resolve_session(conn, sid) for (sid,) in conn.execute(mailbox.DISPATCHERS)}
    opened, finished = task_rows or tasks.board(conn, now, include_reply=False, recent=None)
    own = {row.task.id for row in web.own_actions(conn, now, opened)}
    groups = goals.session_groups(conn, live, now)
    named = {group["name"] for group in groups}
    leads = {group["owner"]: group["name"] for group in groups if group["owner"]}
    members = {sid for group in groups for sid in group["workers"]}
    member = {sid: {group["name"] for group in groups if sid in (group["owner"], *group["workers"])} for sid in live}
    task_tags = tags.by_task(conn, [row.task.id for row in (*opened, *finished)])
    prs = _open_prs(conn, now, live)

    failing = {sid: (kind, since) for kind, sids, since in conn.execute("SELECT kind, sessions, since FROM account_issue WHERE kind IN ('login', 'limit') ORDER BY kind = 'login'")
               for sid in account._sessions(sids)}

    asks, loose = {}, []
    for row in responses:
        sid = _asked_by(row)
        if sid:
            asks.setdefault(sid, []).append(row)
        else:
            loose.append(row)
    gone = {sid: _gone(conn, sid, live, now) for sid in {row.task.owner for row in opened if row.task.owner} | {*asks, *prs}}
    # Work of a closed session goes back to the backlog, unless its card is still here for that work.
    kept = {row.get("taskNumber") for sid, rows in asks.items() if gone[sid] for row in rows}
    kept.update(task[0] for sid, links in prs.items() if gone[sid] for _, at in links if (task := _past_task(conn, sid, at)))
    held, vacant = {}, []
    for row in opened:
        sid = row.task.owner
        ended = bool(sid) and (row.owner_ended or gone[sid])
        if sid and sid not in dispatchers and (not ended or row.task.id in kept):
            held.setdefault(sid, []).append(row)
        else:
            vacant.append((row, ended))

    def goals_of(task_ids, sid=None):
        tagged = {tag for task_id in task_ids for tag in task_tags.get(task_id, ()) if tag in named}
        return sorted(tagged | member.get(sid, set()))

    def card(key, column, status, since, **fields):
        return {"id": key, "column": column, "status": status, "since": since, "title": "", "goals": [], "repo": "",
                "session": None, "agent": "", **fields}

    def chore(row):
        return {"task": row.task.id, "title": title(row.task.title), "text": web._text(row.task.next_step),
                "since": row.wait_since or row.task.created_at}

    def agent_card(sid, crew=None):
        rows, info, waits = held.get(sid, []), live.get(sid) or _named(conn, sid), asks.get(sid, [])
        chores = [chore(row) for row in rows if row.task.id in own]
        links = prs.get(sid, [])
        asked = [row["taskNumber"] for row in waits if row.get("taskNumber")]
        first = chores[0]["task"] if chores and not waits else asked[0] if asked else None
        rows.sort(key=lambda row: (row.task.id != first, row.task.state == "review", -row.task.updated_at, -row.task.id))
        # A session-wide approval stays on a single card. A targeted question, a chore
        # or an explicit review must not move unrelated tasks into the same column.
        def together(row):
            if waits:
                return not asked or row.task.id in asked or row.task.id in own
            if chores:
                return row.task.id in own
            return row.task.state == rows[0].task.state

        separate = [row for row in rows if not together(row)]
        if separate:
            rows = [row for row in rows if together(row)]
        # An answered prompt keeps its wait until the tool ends. An answer alone does not prove activity. Refused with Esc: the agent stopped there.
        done = None if waits else waittab.answered(conn, sid) or waittab.refused(conn, sid)
        answered, refused = (done["at"], done["refused"]) if done else (None, False)
        lane, began = lanes.view_state(conn, sid, now) if not done else lanes.IDLE if refused else lanes.RUNNING, answered or info.get("prompt")
        if not done and lane != lanes.RUNNING and answers.woken(conn, sid, now):  # a message woke it: no prompt hook, so the lane says idle
            lane = lanes.RUNNING
            began = conn.execute("SELECT MIN(delivered_at) FROM delivery WHERE session_id = ? AND adapter = 'claude-rewake' "
                                 "AND status = 'delivered' AND delivered_at > ?", (sid, info.get("turn_ended") or 0)).fetchone()[0]
        placed = place(Facts(asks=bool(waits), chores=bool(chores), states=tuple(row.task.state for row in rows),
                             lane=lane, crew=crew["total"] if crew else 0, prs=len(links),
                             lead=sid in leads, member=sid in members, gone=gone.get(sid, False)))
        if not placed:
            return None
        column, status = placed
        past = _past_task(conn, sid, links[-1][1]) if not rows and links and sid not in leads else ()
        if past:  # it can be older than the finished tasks read above
            task_tags.update(tags.by_task(conn, past[:1]))
        since = {"ask": min((row["openedAt"] or now for row in waits), default=now),
                 "chore": min((item["since"] for item in chores), default=now),
                 "running": began, "stopped": answered, "review": links[-1][1] if links else info.get("turn_ended")}.get(status)
        made = card(f"session:{sid}", column, status, since or info.get("turn_ended") or info.get("seen") or
                    (rows[0].task.updated_at if rows else now), session=sid, agent=web._text(info.get("agent")),
                    repo=_repo(conn, sid), goals=goals_of([row.task.id for row in rows] if rows else past[:1], sid))
        if sid in dispatchers:
            made["dispatcher"] = True
        if rows:
            made.update(task=rows[0].task.id, title=title(rows[0].task.title))
        elif past:
            made.update(task=past[0], title=title(past[1]), past=True)  # it is over: nothing is left to finish
        else:
            made["title"] = web._text(leads.get(sid) or info.get("title") or sid[:8])
        if len(rows) > 1:
            made["more"] = [{"task": row.task.id, "title": title(row.task.title)} for row in rows[1:]]
        if separate:
            made["shared"] = True
        for row in separate:
            task, key = row.task, f"task:{row.task.id}"
            # The session lane includes the primary task's wait. Look at the actual turn for other work.
            other_lane = lane
            if lane == lanes.WAIT:
                other_lane = lanes.RUNNING if (began or 0) > (info.get("turn_ended") or 0) else lanes.IDLE
            other, state = place(Facts(states=(task.state,), lane=other_lane if task.state == "working" else None))
            cards[key] = card(key, other, state, row.active_at or task.updated_at, task=task.id, title=title(task.title),
                              session=sid, shared=True, agent=made["agent"], repo=made["repo"], goals=goals_of([task.id], sid),
                              note=web._text(task.next_step) if state == "waiting" else "")
        if sid in leads:
            made["lead"] = web._text(leads[sid])
        if waits:
            made["requests"] = waits
            if via := next((_channel(conn, row["id"]) for row in waits if row["ask"]["kind"] == "run"), ""):
                made["via"] = via
        if chores:
            made["chores"] = chores
        if links:
            made["prs"] = web._related_urls([url for url, _ in links], [], "")
        if crew and crew["total"]:
            made["crew"] = crew
        if status in ("stopped", "chore", "running") and (sent := _sent(
                conn, sid, now, chores[0]["since"] if status == "chore" else max(answered or info.get("turn_ended") or 0, now - 3600 if status == "running" else 0))):
            made["sent"] = sent
            if status == "stopped" and not sent["read"] and now - sent["at"] < UNREAD:
                made.update(status="unread", since=sent["at"])
        if answered and status in ("running", "stopped"):
            seen = info.get("seen") or 0
            if refused:
                made["answered"] = "refused"
            elif now - answered >= UNREAD and seen <= answered + UNREAD / 10:
                made.update(status="waiting", answered="silent")
            elif seen <= answered:
                made.update(status="waiting", answered="pending")
            else:
                made["answered"] = "given"
        if made["status"] == "stopped" and rows and rows[0].stopped and rows[0].stopped.merged:
            made["merged"] = rows[0].stopped.merged  # its work looks finished, and only the mark is missing
        if made["status"] == "stopped" and refused:
            made["why"] = "refused"
        elif made["status"] == "stopped":
            # Why it stands still, as far as the ledger knows. The end of its record may say more (top_history._why_stopped).
            # A failed request leaves no end of its turn. One that ended after the limit began has gone on since, while the ledger
            # keeps the limit until the next look at it. Most turns of Codex end without a word, so their end alone does not tell
            # that it finished talking.
            ended, (kind, since) = info.get("turn_ended") or 0, failing.get(sid, (None, 0))
            over = 0 < ended >= (info.get("prompt") or 0)
            made["why"] = kind if kind and not (over and ended > since) else "said" if over and info.get("agent") != "codex" else "unknown"
        if status == "waiting":
            made["note"] = next((web._text(row.task.next_step) for row in rows if row.task.state == "waiting-session"), "")
        return made

    cards = {}
    agents = dict.fromkeys((*held, *asks, *leads, *members, *(sid for sid in prs if sid not in dispatchers)))
    for sid in agents:
        if sid not in leads and (made := agent_card(sid)):
            cards[made["id"]] = made
    for group in groups:  # after its workers, whose cards it sums up
        if sid := group["owner"]:
            crew = [made for worker in group["workers"] if (made := cards.get(f"session:{worker}"))]
            made = agent_card(sid, {"total": len(crew), "asking": sum(bool(one.get("requests")) for one in crew)})
            cards[made["id"]] = made
    for row in loose:  # asked by a session this ledger no longer knows
        key = f"request:{row['id']}"
        cards[key] = card(key, MINE, "ask", row["openedAt"] or now, title=row["cells"][1], requests=[row])

    former = dict(conn.execute("SELECT role, session_id FROM session_role WHERE role GLOB 'goal:?*'"))
    covered = set()
    for row, ended in vacant:
        task, key = row.task, f"task:{row.task.id}"
        fields = {"task": task.id, "title": title(task.title), "goals": goals_of([task.id])}
        if task.id in own:
            item = chore(row)
            cards[key] = card(key, MINE, "chore", item["since"], chores=[item], **fields)
            continue
        status = "ended" if ended else "dispatcher" if task.owner else "unassigned"
        covered.update(name for name in fields["goals"] if task.owner and former.get(f"goal:{name}") and
                       store.resolve_session(conn, former[f"goal:{name}"]) == task.owner)
        # The next step of a task is private except where the task list shows it as well.
        public = row.shown_state == "waiting-session" or (row.owner_ended and task.state == "waiting-user")
        # The dispatcher can be tracking a review without a worker to hand it to.
        column = REVIEW if status == "dispatcher" and task.state == "review" else BACKLOG
        cards[key] = card(key, column, "review" if column == REVIEW else status, row.active_at or task.updated_at, **fields,
                          note=web._text(task.next_step) if public else "")
    for group in groups:
        name = group["name"]
        lead = store.resolve_session(conn, former[f"goal:{name}"]) if former.get(f"goal:{name}") else None
        starting = cards.get(f"session:{lead}", {}).get("status") == "starting"
        if not group["owner"] and name not in covered and not starting:  # covered: its lead's own work is here to hand out again
            key = f"goal:{name}"
            cards[key] = card(key, BACKLOG, "goal", None, title=web._text(name), goals=[name], due=group["due"],
                              results=[group["done"], group["total"]], workers=len(group["workers"]),
                              halted=sum(cards.get(f"session:{sid}", {}).get("status") in HALTED for sid in group["workers"]))

    shown, ready = {made["task"]: made for made in cards.values() if made.get("task")}, {}
    for row in finished:
        task, key = row.task, f"task:{row.task.id}"
        ready[f"session:{task.owner}"] = max(row.latest_completion, ready.get(f"session:{task.owner}", 0))
        if task.id in shown:
            shown[task.id]["completed"] = task.state
        else:
            repo = _repo(conn, task.owner) if task.owner else ""
            cards[key] = card(key, DONE, task.state, row.latest_completion, task=task.id, title=title(task.title),
                              goals=goals_of([task.id]), repo=repo, session=task.owner,
                              agent=web._text(_named(conn, task.owner).get("agent")))
    for sid, info in live.items():  # open, but it holds nothing: it stays in sight, and more work can be given to it
        if f"session:{sid}" not in cards and sid not in dispatchers:
            cards[f"session:{sid}"] = card(
                f"session:{sid}", DONE, "free", info["turn_ended"] or info["seen"] or None, title=web._text(info["title"]) or title((_past_task(conn, sid, now) or (0, sid[:8]))[1]),
                session=sid, agent=web._text(info["agent"]), repo=_repo(conn, sid), busy=lanes.view_state(conn, sid, now) == lanes.RUNNING)
    for made in cards.values():
        made["goals"] = [web._text(name) for name in made["goals"]]
    ranks = {key: at for at, key in enumerate(tasks.backlog_order(conn))}
    states = task_states(cards.values())
    return {
        "counts": counts(states, len(finished)),
        # An agent whose work was finished just now is what the user looks for next, however long it has been silent.
        # Backlog cards that nobody has put in order yet come first: they are new.
        "cards": sorted(cards.values(), key=lambda made: (
            COLUMNS.index(made["column"]), ranks.get(made["id"], -1) if made["column"] == BACKLOG else 0, max(made["since"] or 0, ready.get(made["id"], 0) if made["status"] == "free" else 0) *
            (1 if made["column"] == MINE else -1), made["id"])),
        "goals": [web._text(group["name"]) for group in groups],
        "ownActions": len(own),
        "assignmentOptions": {"models": ingress.WORKER_MODELS, "efforts": ingress.LAUNCH_EFFORTS["codex"]},
    }


def in_backlog(conn, now, key) -> bool:
    """Whether the board shows the card in the backlog now, by the rules of the page."""
    return any(made["id"] == key and made["column"] == BACKLOG for made in snapshot(conn, now, web._responses(conn, now, None, writable=True)[1])["cards"])


HALTED = ("stopped", "unread")  # a message starts nothing until it is read


def task_states(cards):
    """One place per open task. Goals, unassigned sessions and PRs left after completion are context only."""
    states = {}
    for card in cards:
        if card["column"] == DONE or card.get("past") or not card.get("task"):
            continue
        state = {MINE: "waiting-user", REVIEW: "review", BACKLOG: "backlog"}.get(
            card["column"], tasks.IDLE if card["status"] in HALTED else "working")
        states[card["task"]] = state
        for item in card.get("more", ()):
            states[item["task"]] = state
    return states


def counts(states, done):
    return {"open": len(states), "done": done,
            **{name: sum(state == name for state in states.values()) for name in tasks.BOARD_STATES}}


def agree_sessions(conn, now, rows, responses) -> None:
    """The same for the page of sessions. It called one that stands still in the middle of its work "Idle", like one that has no work."""
    found = {card["session"]: card for card in snapshot(conn, now, responses)["cards"] if card["id"].startswith("session:") and card["column"] != DONE}
    stopped, working = web._text(tasks.t(tasks.LABELS[tasks.IDLE])), web.t("진행 중")
    for row in rows:
        card = found.get(row["id"])
        if not card or row["tone"] == "warn":  # it waits for the user, and the row says for what
            continue
        label, tone = {MINE: (web.t("내 답 필요"), "warn"), REVIEW: (web.t("검토·머지 대기"), "")}.get(
            card["column"], (stopped, "halt") if card["status"] in HALTED else (working, "ok"))
        others = [name for name in row["filters"] if name != row["cells"][4]]  # its agent, and its part in a goal
        row["cells"][4], row["tone"], row["filters"] = label, tone, [*others, label]


def agree(conn, now, rows, responses) -> dict:
    """Give the rows of the task list the state that their card has here, so that both pages count by one rule (place()).
    What only the user can do for one task says nothing about another task of the same agent, so that one keeps its own state."""
    board = snapshot(conn, now, responses)
    states = task_states(board["cards"])
    found = {}
    for card in board["cards"]:
        for task_id in (card.get("task"), *(more["task"] for more in card.get("more", []))):
            if task_id is not None:
                found[str(task_id)] = card
    for row in rows:
        halted = row.pop("halted", "")
        card = found.get(str(row["id"]))
        if not card or row["state"] in tasks.DONE_STATES or (card["column"] == MINE and not row.get("ask")):
            continue
        status = card["status"]
        state = states[int(row["id"])]
        row["place"] = "to-review" if state == "review" else state
        if row["state"] == tasks.IDLE and row["place"] == "working":
            row["cells"][0], row["tone"] = web._text(tasks.t(tasks.LABELS["working"])), "ok"
        if row["place"] == "backlog" and row["state"] == "working":  # nobody has it, so nobody works on it
            row["cells"][0], row["tone"] = web.t("백로그"), "muted"
        if halted and status in ("crew", "unread"):  # its own turn is over, and that is no reason to call it stopped
            says = web.t("맡긴 일 {n}개의 결과를 기다리는 중", n=card["crew"]["total"]) if status == "crew" else web.t("보낸 말을 읽기 전")
            row["reason"] = row["reason"].replace(halted, says, 1)
            row["quiet"] = row["quiet"] and status != "crew"
    return board["counts"]


def _channel(conn, request) -> str:
    """The channel that holds the approval of a registered run."""
    row = conn.execute("SELECT channel FROM user_run WHERE id = ?", (request.partition(":")[2],)).fetchone()
    return web._text(row[0]).capitalize() if row and row[0] else ""


def _sent(conn, sid, now, since):
    """The user's last message to the agent after that time, and whether it reached the agent. Without it, an agent
    that has just been answered or nudged looks as if nobody had done anything."""
    row = conn.execute(
        "SELECT m.created_at, d.delivered_at, m.expires_at, d.adapter, d.acked_at, (SELECT last_prompt_at FROM agent_session WHERE session_id = ?1) "
        "FROM message m LEFT JOIN delivery d ON d.message_id = m.id AND d.session_id = ?1 AND d.status = 'delivered' "
        "WHERE m.to_type || ':' || m.to_value = ?2 AND m.sender = 'user' AND m.created_at > ?3 ORDER BY m.created_at DESC LIMIT 1",
        (sid, "session:" + sid, since)).fetchone()
    return {"at": row[0], "read": answers.was_read(row[1], *row[3:])} if row and (row[1] or not row[2] or row[2] > now) else None


def _past_task(conn, sid, at):
    """The task a pull request came from: the last one the session had taken by then."""
    return conn.execute("SELECT id, title FROM task WHERE owner = ? ORDER BY created_at > ?, created_at DESC, id DESC LIMIT 1",
                        (sid, at)).fetchone() or ()


def _named(conn, sid) -> dict:
    """Name and agent of a session that may have closed. Its times say nothing about now."""
    row = conn.execute("SELECT title, agent FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    return {"title": row[0], "agent": row[1]} if row else {}


def managed(rows, session, known=None) -> dict:
    """Card of the temporary Codex thread this dashboard runs itself (top_codex). Its requests are not in the ledger.
    known: the card of the same thread when its hooks registered it there as well."""
    known = known or {}
    rows = rows + known.get("requests", [])
    column = MINE if rows else WORK
    return {"since": None, "title": session["cells"][2], "goals": [], "repo": "", **known,
            "id": session["id"], "column": column, "status": "ask" if rows else
            {"working": "running"}.get(session["state"], "stopped"), "session": None, "agent": "codex", "managed": True,
            **({"requests": rows} if rows else {})}
