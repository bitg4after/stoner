"""Request threads in Top. A thread is a view of receipts and assignments, never a second task board."""

import json
import re

from stoner import assignment, goals, guard, incident, ingress, mailbox, store, tasks, top_message

_RECENT_QUESTIONS = 120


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
    return _origin(conn, task)[0]


def _origin(conn, task):
    """(topic, the question in it that the handoff named, or None). Group only on a recorded request, never on similar words, timestamps or a shared worker."""
    fallback = "t:" + str(task.id)
    if task.source_id:
        return "r:" + task.source_id, None
    if not task.handoff_id:
        return fallback, None
    row = conn.execute(
        "SELECT sender,refs FROM message m WHERE id=? AND kind='handoff' AND to_type='session' "
        "AND NOT EXISTS (SELECT 1 FROM message_unverified_sender u WHERE u.message_id=m.id)",
        (task.handoff_id,),
    ).fetchone()
    if not row or not row[1] or row[1] == "[]":
        return fallback, None
    sender, raw = row
    try:
        refs = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return fallback, None
    if not isinstance(refs, list) or not all(isinstance(ref, str) for ref in refs):
        return fallback, None
    if found := top_message.referenced_dispatch(conn, sender, refs):
        return found[1], found[0]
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
                return "r:" + mid, None
    return fallback, None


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
        set(payload) - {"quote"} != {"target", "topic", "focus", "body"}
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
    quote = payload.get("quote")
    if quote is not None:
        if not isinstance(quote, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", quote):
            raise ValueError
        # The original question pins the dispatcher generation AND the exact assignment.
        prior = top_message.dispatch_receipt(conn, quote)
        if not prior or prior["to"] != current["to"] or any(prior.get(k) != v for k, v in metadata.items()):
            raise top_message.StaleTarget
        metadata["quote"] = quote
        context += f" · follow-up #{quote}"
    subject = "Top" + (" · " + context if context else "")
    return top_message.send(conn, current["to"], payload["body"], now, subject=subject, quote=quote, receipt=receipt, dispatch=metadata)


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


# A saved note is an explicit, editable excerpt. Its source is only a bookmark;
# never use a memo to establish who wrote, received or approved anything.
NOTE_PREFIX = "top-dispatch:"
NOTE_SOURCE = re.compile(r"top-dispatch:([a-zA-Z0-9_-]{1,128}):([a-zA-Z0-9_-]{1,128})")
NOTE_WHERE = ("kind='note' AND for_user=1 AND author IS NULL AND source GLOB 'top-dispatch:*' "
              "AND NOT EXISTS (SELECT 1 FROM inbound WHERE memo_id=memo.id)")


_SAVED_REPLY = (f"NOT r.unverified AND EXISTS (SELECT 1 FROM memo WHERE {NOTE_WHERE} "
                f"AND source='{NOTE_PREFIX}'||r.reply_to||':'||r.id)")


def _notes(conn):
    return {(match[1], match[2]): str(mid)
            for mid, source in conn.execute(f"SELECT id,source FROM memo WHERE {NOTE_WHERE} ORDER BY id")
            if (match := NOTE_SOURCE.fullmatch(source))}


def memo_source(conn, question, answer):
    """Validate the local receipt and the selected reply again at the time of saving."""
    if not all(isinstance(x, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", x) for x in (question, answer)):
        raise ValueError
    receipt = top_message.dispatch_receipt(conn, question)
    if not receipt or not conn.execute(
        "SELECT 1 FROM message r WHERE r.id=? AND r.kind='reply' AND r.reply_to=? AND r.to_type='top' "
        "AND r.to_value=r.reply_to AND r.sender=? AND NOT EXISTS (SELECT 1 FROM message_guard WHERE message_id=r.id) "
        "AND NOT EXISTS (SELECT 1 FROM message_unverified_sender WHERE message_id=r.id) "
        f"AND EXISTS (SELECT 1 {top_message.RECEIVED} AND p.id=r.reply_to AND p.to_value=r.sender)",
        (answer, question, receipt["to"]),
    ).fetchone():
        raise top_message.StaleTarget
    return NOTE_PREFIX + question + ":" + answer


def _exchange(conn, row, now, notes, *, older=None, query="", saved=False, selected=None):
    from stoner import top_web_data as web

    mid, stamp, text, raw, delivered, acked, expires = row[:7]
    context = json.loads(raw)
    common = {"topic": context["topic"], "focus": context.get("focus"), "to": context["to"]}
    columns = (f"SELECT r.id,m.created_at,r.text,r.unverified FROM temp.{web.TOP_REPLIES_VIEW} r "
               "JOIN message m ON m.id=r.id WHERE r.reply_to=? ")
    order = " ORDER BY m.created_at DESC,m.rowid DESC"
    limit = ""
    args = [mid]
    if older:
        limit = "AND (m.created_at,m.rowid)<(SELECT created_at,rowid FROM message WHERE id=? AND reply_to=?)"
        args.extend((older, mid))
    replies = conn.execute(columns + limit + order + " LIMIT 21", args).fetchall()

    def reply(record):
        rid, ts, body, unverified = record
        result = {**common, "id": rid, "time": ts, "text": body, "mine": False, "parent": mid, "unverified": bool(unverified)}
        if not unverified and (note := notes.get((mid, rid))):
            result["memo"] = note
        return result

    answered = any(not r[3] for r in replies)
    if not answered and (older or len(replies) > 20):
        answered = conn.execute(columns + "AND NOT r.unverified LIMIT 1", (mid,)).fetchone() is not None
    stage = web.receipt_stage(now, expires, delivered, acked, answered)
    question = {**common, "id": mid, "time": stamp, "text": text, "mine": True, "stage": stage,
                "assignedAt": context.get("assignedAt"), "answers": [reply(r) for r in reversed(replies[:20])], "moreAnswers": len(replies) > 20}
    if context.get("quote"):
        question["quote"] = context["quote"]
    # A search, a saved note or a message link can refer to a reply older than the current page.
    if query or saved or (selected and selected != mid):
        match = columns + ("AND " + _SAVED_REPLY if saved else "")
        params = [mid]
        if selected and selected != mid:
            match += " AND r.id=?"
            params.append(selected)
        if query:
            match += " ORDER BY instr(lower(r.text),lower(?))>0 DESC,m.created_at DESC,m.rowid DESC"
            params.append(query)
        else:
            match += order
        hit = conn.execute(match + " LIMIT 1", params).fetchone()
        if hit:
            question["hit"] = reply(hit)
    return question


_SELECT = "q.id,q.time,q.text,q.context,q.delivered,q.acked,q.expires"


def _waiting(replies):
    return f"NOT EXISTS ({replies} AND NOT r.unverified) AND (q.delivered IS NOT NULL OR q.expires IS NULL OR q.expires>?)"


def history(conn, now, filters):
    """Page by the original question, independent of the dashboard's rolling window."""
    from stoner import top_web_data as web

    if isinstance(filters, dict) and filters.keys() == {"replyIds"}:
        # Resolve the tab's bookmarks in one bounded read. IDs alone confer no visibility.
        ids = filters["replyIds"]
        if not isinstance(ids, list) or not 1 <= len(ids) <= 25 or not all(
            isinstance(mid, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", mid) for mid in ids
        ):
            raise ValueError
        rows = conn.execute(
            "SELECT r.id,r.text,r.unverified,m.created_at,q.text,q.context,top_web_reply_text(s.title),top_web_reply_text(t.title) "
            f"FROM temp.{web.TOP_REPLIES_VIEW} r JOIN temp.{web.TOP_OPERATOR_VIEW} q ON q.id=r.reply_to "
            "JOIN message m ON m.id=r.id "
            "LEFT JOIN agent_session s ON s.session_id=json_extract(q.context,'$.focus.owner') "
            "LEFT JOIN task t ON t.id=json_extract(q.context,'$.focus.task') "
            f"WHERE q.context IS NOT NULL AND r.id IN ({','.join('?' for _ in ids)})", ids)
        return {"rows": [{"id": mid, "text": text, "unverified": bool(unverified), "time": stamp, "question": question,
                          "focus": json.loads(raw).get("focus"), "workerName": name, "taskTitle": title}
                         for mid, text, unverified, stamp, question, raw, name, title in rows]}

    if not isinstance(filters, dict) or filters.keys() - {"query", "status", "owner", "task", "topic", "id", "before", "beforeAnswer"}:
        raise ValueError
    query, status = filters.get("query", ""), filters.get("status", "all")
    if not isinstance(query, str) or len(query) > 200 or status not in ("all", "waiting", "answered", "saved"):
        raise ValueError
    if "topic" in filters and (not isinstance(filters["topic"], str) or not re.fullmatch(r"[drts]:[a-zA-Z0-9_-]{1,128}", filters["topic"])):
        raise ValueError
    if "task" in filters and (type(filters["task"]) is not int or not 0 < filters["task"] < 2**63):
        raise ValueError
    for key in ("id", "owner", "beforeAnswer"):
        if key in filters and (not isinstance(filters[key], str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", filters[key])):
            raise ValueError
    if "before" in filters and (type(filters["before"]) is not int or not 0 < filters["before"] < 2**63):
        raise ValueError
    if "beforeAnswer" in filters and "id" not in filters:
        raise ValueError

    query = query.strip()
    replies = f"SELECT 1 FROM temp.{web.TOP_REPLIES_VIEW} r WHERE r.reply_to=q.id"
    sql = (f"SELECT {_SELECT},q.seq,top_web_reply_text(s.title),top_web_reply_text(t.title) "
           f"FROM temp.{web.TOP_OPERATOR_VIEW} q "
           "LEFT JOIN agent_session s ON s.session_id=json_extract(q.context,'$.focus.owner') "
           "LEFT JOIN task t ON t.id=json_extract(q.context,'$.focus.task') WHERE q.context IS NOT NULL")
    args = []
    if mid := filters.get("id"):
        sql += f" AND (q.id=? OR EXISTS ({replies} AND r.id=?))"
        args.extend([mid, mid])
    if "before" in filters:
        sql += (f" AND (q.time,q.seq)<(SELECT time,seq FROM temp.{web.TOP_OPERATOR_VIEW} "
                "WHERE context IS NOT NULL AND seq=?)")
        args.append(filters["before"])
    if "topic" in filters:
        sql += " AND json_extract(q.context,'$.topic')=?"
        args.append(filters["topic"])
    for key in ("owner", "task"):
        if key in filters:
            sql += f" AND json_extract(q.context,'$.focus.{key}')=?"
            args.append(filters[key])
    if status == "waiting":
        sql += " AND " + _waiting(replies)
        args.append(now)
    if status == "answered":
        sql += f" AND EXISTS ({replies} AND NOT r.unverified)"
    if status == "saved":
        replies += " AND " + _SAVED_REPLY
        sql += f" AND EXISTS ({replies})"
    if query:
        sql += (f" AND (instr(lower(q.text),lower(?)) OR EXISTS ({replies} AND instr(lower(r.text),lower(?))) "
                "OR instr(lower(json_extract(q.context,'$.focus.owner')),lower(?)) "
                "OR instr(lower(top_web_reply_text(s.title)),lower(?)) OR instr(lower(top_web_reply_text(t.title)),lower(?)) "
                "OR '#'||json_extract(q.context,'$.focus.task')=?)")
        args.extend([query] * 6)
    page = conn.execute(sql + " ORDER BY q.time DESC,q.seq DESC LIMIT 26", args).fetchall()
    notes = _notes(conn)
    rows = []
    for row in page[:25]:
        question = _exchange(conn, row, now, notes, older=filters.get("beforeAnswer"), query=query,
                             saved=status == "saved", selected=filters.get("id"))
        rows.append({**question, "workerName": row[8], "taskTitle": row[9]})
    return {"rows": rows, "next": page[24][7] if len(page) > 25 else None}


def _goal_plan(conn, name):
    """What a goal is for and its key results, what is left first. Goal text goes to the operator's browser only."""
    from stoner import top_web_data as web

    goal = goals.get(conn, name)
    results = [{"text": web._text(kr["text"]), "done": kr["done_at"] is not None, "evidence": web._text(kr["evidence"])} for kr in goal["krs"]]
    return {"aim": web._text(goal["desired_state"]), "results": sorted(results, key=lambda result: result["done"])}


def snapshot(conn, now):
    from stoner import top_web_data as web

    topics = {}
    messages = []
    current = target(conn)

    def group(key, ts, title):
        entry = topics.setdefault(key, {"id": key, "title": title, "updated": ts, "workers": []})
        entry["updated"] = max(entry["updated"], ts)
        return entry

    # A late reply brings an old question back into the live window. Row IDs, never
    # arrival adjacency, pair a question with answers in both this view and history.
    rows = conn.execute(
        f"SELECT {_SELECT}, (SELECT max(m.created_at) FROM temp.{web.TOP_REPLIES_VIEW} r "
        "JOIN message m ON m.id=r.id WHERE r.reply_to=q.id) AS last_reply "
        f"FROM temp.{web.TOP_OPERATOR_VIEW} q WHERE q.context IS NOT NULL "
        "ORDER BY COALESCE(last_reply,q.time) DESC,q.seq DESC LIMIT ?", (_RECENT_QUESTIONS + 1,)
    ).fetchall()
    notes = _notes(conn)
    for row in reversed(rows[:_RECENT_QUESTIONS]):
        question = _exchange(conn, row, now, notes)
        answers = question.pop("answers")
        title = question["text"].splitlines()[0][:80] if question["text"] else "Top"
        group(question["topic"], row[7] or question["time"], title)
        messages.extend([question, *answers])
    opened, recent = tasks.board(conn, now, include_reply=False)
    for row in (opened + recent)[:100]:
        task = row.task
        topic, question = _origin(conn, task)
        thread = group(topic, task.updated_at, incident.scrub_credentials(task.title))
        if not thread["workers"] and topic.startswith(("t:", "r:")):
            thread["title"] = incident.scrub_credentials(task.title)
        thread["workers"].append({**_worker(conn, row), "question": question})
    # Questions outside the live window still need an answer.
    replies = f"SELECT 1 FROM temp.{web.TOP_REPLIES_VIEW} r WHERE r.reply_to=q.id"
    awaiting = conn.execute(
        f"SELECT count(*) FROM temp.{web.TOP_OPERATOR_VIEW} q WHERE q.context IS NOT NULL AND " + _waiting(replies),
        (now,),
    ).fetchone()[0]
    return {
        "target": current,
        "awaitingCount": awaiting,
        "goals": {name: _goal_plan(conn, name) for name in goals.names(conn)},
        "hasEarlier": len(rows) > _RECENT_QUESTIONS,
        "messages": sorted(messages, key=lambda item: item["time"]),
        "topics": sorted(topics.values(), key=lambda item: -item["updated"]),
    }
