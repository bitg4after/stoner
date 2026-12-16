"""Request threads in Top. A thread is a view of receipts and assignments, never a second task board."""

import json
import re

from stoner import assignment, guard, incident, ingress, mailbox, store, tasks, top_message


def target(conn):
    """Use the incumbent, not the list of all past dispatchers or a guessed session title."""
    role = ingress.get_role(conn)
    if not role or not top_message.live(conn, role.session_id) or guard.guarded(conn, role.session_id):
        return None
    agent, pid = conn.execute("SELECT agent,pid FROM agent_session WHERE session_id=?", (role.session_id,)).fetchone()
    if agent != "codex" and pid and not store._alive(pid):
        return None
    return {"to": role.session_id, "assignedAt": role.assigned_at}


def _focus(conn, task):
    latest = assignment.latest(conn, task.id)
    return {"task": task.id, "owner": task.owner, "epoch": latest[0] if latest else None, "handoff": task.handoff_id}


def _thread(conn, task):
    """Group only on a recorded request, never on similar words, timestamps or a shared worker."""
    fallback = "t:" + str(task.id)
    if task.source_id:
        return "r:" + task.source_id
    if not task.handoff_id:
        return fallback
    row = conn.execute(
        "SELECT sender,refs FROM message m WHERE id=? AND kind='handoff' AND to_type='session' "
        "AND NOT EXISTS (SELECT 1 FROM message_unverified_sender u WHERE u.message_id=m.id)",
        (task.handoff_id,),
    ).fetchone()
    if not row or not row[1] or row[1] == "[]":
        return fallback
    sender, raw = row
    try:
        refs = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return fallback
    if not isinstance(refs, list) or not all(isinstance(ref, str) for ref in refs):
        return fallback
    if topic := top_message.referenced_dispatch(conn, sender, refs):
        return topic
    # Parallel handoffs for a channel / terminal request may have no task.source_id.
    # Only query source IDs (the web DB explicitly denies the prompt and inbound text).
    if mailbox.is_dispatcher(conn, sender):
        for ref in refs:
            mid = ref.removeprefix("#")
            record = conn.execute(
                "SELECT session_id FROM terminal_prompt WHERE id=? UNION ALL "
                "SELECT m.to_value FROM inbound i JOIN message m ON m.id=i.message_id "
                "WHERE m.id=? AND m.sender='external:'||i.channel AND m.to_type='session' "
                "AND i.forwarded=0 AND i.peer=0 AND i.status='routed'",
                (mid, mid),
            ).fetchone()
            if record and store.resolve_session(conn, record[0]) == store.resolve_session(conn, sender):
                return "r:" + mid
    return fallback


def _context(conn, topic, focus, now):
    if focus is not None:
        if not isinstance(focus, dict):
            raise ValueError
        task_id = focus.get("task")
        if task_id is None:
            sid = focus.get("owner")
            if (
                not isinstance(sid, str)
                or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", sid)
                or set(focus) != {"owner"}
                or topic != "s:" + sid
                or not top_message.live(conn, sid)
                or mailbox.is_dispatcher(conn, sid)
                or guard.guarded(conn, sid)
            ):
                raise top_message.StaleTarget
            return "session " + sid
        if type(task_id) is not int or not 0 < task_id < 2**63:
            raise ValueError
        task = tasks.get(conn, task_id)
        if (
            not task
            or not task.owner
            or _focus(conn, task) != focus
            or _thread(conn, task) != topic
            or task.state not in tasks.OPEN_STATES
            or not top_message.live(conn, task.owner)
        ):
            raise top_message.StaleTarget
        return f"task #{task_id} · {task.owner} · epoch {focus['epoch']}"
    if topic is None:
        return ""
    if not isinstance(topic, str) or not re.fullmatch(r"[drts]:[a-zA-Z0-9_-]{1,128}", topic):
        raise ValueError
    if topic.startswith("d:"):
        receipt = top_message.dispatch_receipt(conn, topic[2:])
        if receipt and receipt["topic"] == topic:
            return "request #" + topic[2:]
    elif topic.startswith("s:"):
        return _context(conn, topic, {"owner": topic[2:]}, now)
    else:
        opened, recent = tasks.board(conn, now, include_reply=False)
        if any(_thread(conn, row.task) == topic for row in opened + recent):
            return ("task #" if topic.startswith("t:") else "request #") + topic[2:]
    raise top_message.StaleTarget


def send(conn, payload, now, receipt):
    if (
        set(payload) != {"target", "topic", "focus", "body"}
        or not isinstance(payload["body"], str)
        or not isinstance(payload["target"], dict)
        or not receipt
    ):
        raise ValueError
    current = target(conn)
    if not current or current != payload["target"]:
        raise top_message.StaleTarget
    topic, focus = payload["topic"], payload["focus"]
    context = _context(conn, topic, focus, now)
    metadata = {"topic": topic, "focus": focus, "assignedAt": current["assignedAt"]}
    if focus and topic.startswith(("d:", "r:")):
        context = f"request #{topic[2:]} · {context}"
    subject = "Top" + (" · " + context if context else "")
    return top_message.send(conn, current["to"], payload["body"], now, subject=subject, receipt=receipt, dispatch=metadata)


def _worker(conn, row):
    task = row.task
    status = row.shown_state
    if task.handoff_id and status not in ("waiting-user", "waiting-session", tasks.OWNER_ENDED, "review"):
        handoff = conn.execute("SELECT state FROM message WHERE id=? AND kind='handoff'", (task.handoff_id,)).fetchone()
        if handoff and (handoff[0] in ("failed", "declined", "completed") or task.state in tasks.OPEN_STATES):
            status = handoff[0]
    live = bool(task.owner and not row.owner_ended and top_message.live(conn, task.owner))
    replies = (
        conn.execute(
            "SELECT COUNT(*) FROM message r WHERE r.kind='reply' AND r.sender=? AND "
            "r.reply_to IN (SELECT ? UNION ALL SELECT message_id FROM task_followup WHERE task_id=? "
            "UNION ALL SELECT id FROM message WHERE reply_to=? AND sender='user' AND to_value=?) "
            "AND NOT EXISTS (SELECT 1 FROM message_guard g WHERE g.message_id=r.id) "
            "AND NOT EXISTS (SELECT 1 FROM message_unverified_sender u WHERE u.message_id=r.id)",
            (task.owner, task.handoff_id, task.id, task.handoff_id, task.owner),
        ).fetchone()[0]
        if task.handoff_id
        else 0
    )
    return {
        "task": task.id,
        "title": incident.scrub_credentials(task.title),
        "owner": task.owner,
        "name": incident.scrub_credentials(row.owner_title or (task.owner or "")[:8]),
        "state": status,
        "replies": replies,
        "wait": row.wait_reason,
        "live": live,
        "focus": _focus(conn, task) if live and task.state in tasks.OPEN_STATES else None,
    }


def snapshot(conn, now):
    from stoner import top_web_data as web

    topics = {}
    messages = []
    current = target(conn)

    def group(key, ts, title):
        entry = topics.setdefault(key, {"id": key, "title": title, "updated": ts, "workers": []})
        entry["updated"] = max(entry["updated"], ts)
        return entry

    # Project only operator requests and the replies returned to those exact receipts.
    rows = conn.execute(
        f"SELECT id, time, text, context, delivered, acked, expires FROM temp.{web.TOP_OPERATOR_VIEW} "
        "WHERE context IS NOT NULL ORDER BY time DESC, seq DESC LIMIT 120"
    ).fetchall()
    for mid, ts, body, raw, delivered, acked, expires in reversed(rows):
        context = json.loads(raw)
        key = context["topic"]
        thread = group(key, ts, body.splitlines()[0][:80] if body else "Top")
        replies = conn.execute(
            f"SELECT r.id, m.created_at, r.text, r.unverified FROM temp.{web.TOP_REPLIES_VIEW} r JOIN message m ON m.id=r.id "
            "WHERE r.reply_to=? ORDER BY m.created_at DESC,m.rowid DESC LIMIT 20",
            (mid,),
        ).fetchall()
        stage = web.receipt_stage(now, expires, delivered, acked, bool(replies))
        messages.append(
            {
                "id": mid,
                "topic": key,
                "time": ts,
                "mine": True,
                "text": body,
                "focus": context.get("focus"),
                "stage": stage,
                "to": context["to"],
            }
        )
        for rid, stamp, text, unverified in reversed(replies):
            thread["updated"] = max(stamp, thread["updated"])
            messages.append(
                {
                    "id": rid,
                    "topic": key,
                    "time": stamp,
                    "mine": False,
                    "text": text,
                    "parent": mid,
                    "unverified": bool(unverified),
                    "to": context["to"],
                }
            )
    opened, recent = tasks.board(conn, now, include_reply=False)
    for row in (opened + recent)[:100]:
        task = row.task
        topic = _thread(conn, task)
        thread = group(topic, task.updated_at, incident.scrub_credentials(task.title))
        if not thread["workers"] and topic.startswith(("t:", "r:")):
            thread["title"] = incident.scrub_credentials(task.title)
        thread["workers"].append(_worker(conn, row))
    return {
        "target": current,
        "messages": sorted(messages, key=lambda item: item["time"]),
        "topics": sorted(topics.values(), key=lambda item: -item["updated"]),
    }
