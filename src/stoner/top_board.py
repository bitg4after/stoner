"""Agent board: one card per agent and the work it holds, in the column its recorded state puts it in.

Read only. A card never moves because someone dragged it; it moves when the ledger says something changed.
Spec: docs/spec/agent-board.md. The questions are the rows of the "Needs you" page (top_web_data._responses), so both
pages always count the same requests and answer them through the same routes.

Cards carry codes and times, not sentences: the page writes the words. Nothing here is more private than what the task,
session and response lists already show. The operator-only question text is added later (top_history.with_board_questions).
"""
import re
from dataclasses import dataclass

from stoner import goals, lanes, mailbox, store, sync, tags, tasks, top_web_data as web

BACKLOG, WORK, MINE, REVIEW, DONE = COLUMNS = ("backlog", "work", "mine", "review", "done")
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


def place(f: Facts) -> tuple[str, str] | None:
    """(column, status) of a live agent, or None when it holds nothing. The first rule that matches wins."""
    if f.asks:
        return MINE, "ask"
    if f.chores:
        return MINE, "chore"
    if not (f.states or f.lead or f.prs):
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
    """Open pull requests by the session that created them, oldest first. sync only refreshes the state of the PRs of
    closed sessions for SESSION_PR_DAYS, so an older one that still says OPEN proves nothing."""
    found = {}
    for sid, url, created in conn.execute(
        "SELECT sp.session_id, sp.url, sp.created_at FROM session_pr sp JOIN pull_request p ON p.url = sp.url "
        "WHERE p.state = 'OPEN' ORDER BY sp.created_at, sp.url"
    ):
        sid = store.resolve_session(conn, sid)
        if sid in live or created >= now - sync.SESSION_PR_DAYS * 86400:
            found.setdefault(sid, []).append((url, created))
    return found


def _repo(conn, sid) -> str:
    row = conn.execute(
        "SELECT w.repo FROM session_worktree sw JOIN worktree w ON w.path = sw.worktree_path "
        "WHERE sw.session_id = ? AND sw.worked_at IS NOT NULL ORDER BY sw.worked_at DESC LIMIT 1", (sid,)).fetchone()
    return web._text((row[0] or "").rstrip("/").rsplit("/", 1)[-1]) if row else ""


def _asked_by(row) -> str | None:
    return next((target for view, target, _ in row["links"] if view == "sessions"), None)


def snapshot(conn, now, responses) -> dict:
    """Every card, oldest question first and otherwise most recent first. responses: web._responses of the same read."""
    live = _sessions(conn)
    dispatchers = {store.resolve_session(conn, sid) for (sid,) in conn.execute(mailbox.DISPATCHERS)}
    opened, finished = tasks.board(conn, now, include_reply=False, recent=None)
    own = {row.task.id for row in web.own_actions(conn, now, opened)}
    groups = goals.session_groups(conn, live, now)
    named = {group["name"] for group in groups}
    leads = {group["owner"]: group["name"] for group in groups if group["owner"]}
    member = {sid: {group["name"] for group in groups if sid in (group["owner"], *group["workers"])} for sid in live}
    task_tags = tags.by_task(conn)
    prs = _open_prs(conn, now, live)

    asks, loose = {}, []
    for row in responses:
        sid = _asked_by(row)
        if sid:
            asks.setdefault(sid, []).append(row)
        else:
            loose.append(row)
    held, vacant = {}, []
    for row in opened:
        sid = row.task.owner
        if sid and not row.owner_ended and sid not in dispatchers:
            held.setdefault(sid, []).append(row)
        else:
            vacant.append(row)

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
        rows, info, waits = held.get(sid, []), live.get(sid, {}), asks.get(sid, [])
        chores = [chore(row) for row in rows if row.task.id in own]
        links = prs.get(sid, [])
        placed = place(Facts(asks=bool(waits), chores=bool(chores), states=tuple(row.task.state for row in rows),
                             lane=lanes.view_state(conn, sid, now), crew=crew["total"] if crew else 0, prs=len(links),
                             lead=sid in leads))
        if not placed:
            return None
        column, status = placed
        asked = next((row["taskNumber"] for row in waits if row.get("taskNumber")), None)
        first = chores[0]["task"] if chores and not waits else asked
        rows.sort(key=lambda row: (row.task.id != first, -row.task.updated_at, -row.task.id))
        past = _past_task(conn, sid, links) if not rows and links and sid not in leads else ()
        since = {"ask": min((row["openedAt"] or now for row in waits), default=now),
                 "chore": min((item["since"] for item in chores), default=now),
                 "running": info.get("prompt"), "review": links[-1][1] if links else info.get("turn_ended")}.get(status)
        made = card(f"session:{sid}", column, status, since or info.get("turn_ended") or info.get("seen") or
                    (rows[0].task.updated_at if rows else now), session=sid, agent=web._text(info.get("agent")),
                    repo=_repo(conn, sid), goals=goals_of([row.task.id for row in rows] if rows else past[:1], sid))
        if sid in dispatchers:
            made["dispatcher"] = True
        if rows:
            made.update(task=rows[0].task.id, title=title(rows[0].task.title))
        elif past:
            made.update(task=past[0], title=title(past[1]))
        else:
            made["title"] = web._text(leads.get(sid) or info.get("title") or sid[:8])
        if len(rows) > 1:
            made["more"] = [{"task": row.task.id, "title": title(row.task.title)} for row in rows[1:]]
        if sid in leads:
            made["lead"] = web._text(leads[sid])
        if waits:
            made["requests"] = waits
        if chores:
            made["chores"] = chores
        if links:
            made["prs"] = web._related_urls([url for url, _ in links], [], "")
        if crew and crew["total"]:
            made["crew"] = crew
        if status == "waiting":
            made["note"] = next((web._text(row.task.next_step) for row in rows if row.task.state == "waiting-session"), "")
        return made

    cards = {}
    agents = dict.fromkeys((*held, *asks, *leads, *(sid for sid in prs if sid not in dispatchers)))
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
    for row in vacant:
        task, key = row.task, f"task:{row.task.id}"
        fields = {"task": task.id, "title": title(task.title), "goals": goals_of([task.id])}
        if task.id in own:
            item = chore(row)
            cards[key] = card(key, MINE, "chore", item["since"], chores=[item], **fields)
            continue
        status = "ended" if row.owner_ended else "dispatcher" if task.owner else "unassigned"
        covered.update(name for name in fields["goals"] if task.owner and former.get(f"goal:{name}") and
                       store.resolve_session(conn, former[f"goal:{name}"]) == task.owner)
        cards[key] = card(key, BACKLOG, status, row.active_at or task.updated_at, **fields,
                          note=web._text(task.next_step) if task.state in ("waiting-user", "waiting-session") else "")
    for group in groups:
        name = group["name"]
        if not group["owner"] and name not in covered:  # its lead's own work is already here to hand out again
            key = f"goal:{name}"
            cards[key] = card(key, BACKLOG, "goal", None, title=web._text(name), goals=[name], due=group["due"],
                              results=[group["done"], group["total"]], workers=len(group["workers"]))

    shown = {made.get("task") for made in cards.values() if made["column"] != DONE}
    for row in finished:
        task, key = row.task, f"task:{row.task.id}"
        if task.id not in shown:
            repo = _repo(conn, task.owner) if task.owner else ""
            agent = conn.execute("SELECT agent FROM agent_session WHERE session_id = ?", (task.owner,)).fetchone()
            cards[key] = card(key, DONE, task.state, row.latest_completion, task=task.id, title=title(task.title),
                              goals=goals_of([task.id]), repo=repo, session=task.owner, agent=web._text(agent[0]) if agent else "")
    for made in cards.values():
        made["goals"] = [web._text(name) for name in made["goals"]]
    resting = [sid for sid in live if f"session:{sid}" not in cards and sid not in dispatchers]
    return {
        "cards": sorted(cards.values(), key=lambda made: (
            COLUMNS.index(made["column"]), (made["since"] or 0) * (1 if made["column"] == MINE else -1), made["id"])),
        "goals": [web._text(group["name"]) for group in groups],
        "ownActions": len(own), "resting": len(resting),
    }


def _past_task(conn, sid, links):
    """The finished task a pull request came from: the last one the session had taken by then."""
    return conn.execute("SELECT id, title FROM task WHERE owner = ? ORDER BY created_at > ?, created_at DESC, id DESC LIMIT 1",
                        (sid, links[-1][1])).fetchone() or ()


def managed(rows, session) -> dict:
    """Card of the temporary Codex thread this dashboard runs itself (top_codex). Its requests are not in the ledger."""
    column = MINE if rows else WORK
    return {"id": session["id"], "column": column, "status": "ask" if rows else
            {"working": "running"}.get(session["state"], "stopped"), "since": None, "title": session["cells"][2], "goals": [],
            "repo": "", "session": None, "agent": "codex", "managed": True, **({"requests": rows} if rows else {})}
