"""Top composes local mailbox events, never terminal keystrokes or permission answers."""

import json
import re
import time
import unicodedata

from stoner import assignment, i18n, lanes, mailbox, shared, tasks, waittab

_NOTICES = {"지금 묻고 있는 것의 답이 아님": "Not the answer to what you are asking",
            "방금 닫힌 확인창의 답이 아님": "Not the answer to the prompt that just closed",
            "평소처럼 처리하세요. 단, 권한 확인창의 답으로 쓰지 마세요":
                "Handle this as usual, but do not use it as the answer to a permission prompt"}
t = i18n.translator(_NOTICES)
DISPATCH_SQL = (shared.DIR / "top_dispatch.sql").read_text(encoding="utf-8")


# Words that only make sense as an answer to a permission prompt. A message cannot give that answer, and an agent that is
# refused afterwards would still read "allow" from the user.
_DECISION = re.compile(
    r"(?:(?:네|넵|넹|예|응|어|ㅇ|ㅇㅇ|ㅇㅋ|ㄱㄱ|ㄴㄴ|오케이|그래요?|좋아요?|아니(?:요|오)?|안\s?돼(?:요)?|괜찮아(?:요)?|하지\s?마(?:요|세요)?|취소|한\s?번만?|항상"
    r"|(?:허용|허락|승인|거부|거절|진행|실행|계속)(?:하세요|하시죠|해도\s?돼요?|한다|해|함|합니다|할게요?)?(?:\s?(?:줘|줘요|요|주세요))?|해\s?(?:줘|줘요|주세요)"
    r"|ok|okay|yes|yep|yeah|sure|y|no|nope|n|please|it|do|once|always|allow(?:ed)?|approved?|deny|denied|reject(?:ed)?|proceed|go|ahead|stop"
    r"|[123]번?|[👍👌✅❌])(?:\s+|$))+", re.I)
_REPEATED = re.compile(r"\b(네|예|응|넵|ㅇㅋ)\1+\b")


# What a request says of its writer, not of the message (check_decision). A retry may differ in it.
WRITER = ("prompted", "sure")
JUST_CLOSED = 600  # seconds in which a message that was written at a prompt is told apart from its answer


class DecideInPrompt(Exception):
    """The session waits at a permission prompt and the text is only a yes or a no: it belongs in the prompt."""


class MaybeDecision(DecideInPrompt):
    """The session waits at a permission prompt and the text is so short that it may be meant as the answer. Ask once."""


class PromptClosed(DecideInPrompt):
    """It was written in front of a prompt that has closed since. Another prompt, or none, is what it would meet now."""


def decides(text):
    if len(text) > 40 or "?" in text or "\uff1f" in text or len(re.findall(r"\d", text)) > 1:  # "네?", "1, 2"
        return False
    words = re.sub(r"[^\w\s👍👌✅❌]", " ", unicodedata.normalize("NFC", text)).strip()  # "네!", "허용。", "「ok」"
    return _DECISION.fullmatch(_REPEATED.sub(r"\1", words)) is not None


def brief(text):
    """Short enough to be a yes or a no in words that no list has ("좋습니다", "sounds good"). A question is not."""
    text = unicodedata.normalize("NFC", text)
    return len(text) <= 20 and len(text.split()) <= 3 and not re.search(r"[?\uff1f\n]", text)


def not_the_answer():
    """The subject of a message that arrives while the agent asks something else. It would take "yes, looks good" for the answer."""
    return t("지금 묻고 있는 것의 답이 아님")


def not_for_a_prompt():
    """The same for an address that many sessions read. Some ask nothing, and one may be at a prompt only when it reads the message.
    It says first that the message counts, so that nobody takes it for somebody else's. Who wrote it stands in the head line,
    which only stoner writes: a subject can say anything."""
    return t("평소처럼 처리하세요. 단, 권한 확인창의 답으로 쓰지 마세요")


def own_subject(subject):
    """A subject without that notice: it is for the agent that reads the message, and no name for the work."""
    for notice in (text for pair in _NOTICES.items() for text in pair):
        if subject and (subject + " · ").startswith(notice + " · "):
            return subject[len(notice) + 3:] or None
    return subject


def prompt_after(conn, sid, at):
    """Whether a permission prompt opened after that. A prompt that no channel was told of has only its wait."""
    return conn.execute("SELECT 1 FROM remote_ask WHERE session_id=?1 AND kind='permission' AND created_at>?2 UNION ALL "
                        "SELECT 1 FROM session_wait WHERE session_id=?1 AND reason='permission' AND since>?2", (sid, at)).fetchone() is not None


def at_prompt(conn, sid):
    """Whether the session waits at a permission prompt. The wait of a prompt that was answered stays open until its command ends:
    only when its own request was answered, or denied by stoner itself, and no other is open there is no prompt."""
    wait = conn.execute("SELECT since, tool_use_id FROM session_wait WHERE session_id=? AND reason='permission' AND cleared_at IS NULL",
                        (sid,)).fetchone()
    if not wait:
        return False
    asked = conn.execute(
        "SELECT wait_key, closed_at IS NOT NULL OR state='done' AND answered_at IS NOT NULL FROM remote_ask WHERE session_id=? "
        "AND kind='permission' AND state NOT IN ('reissued','skipped') AND COALESCE(origin_at, created_at)>=?", (sid, wait[0] - 5)).fetchall()
    return not wait[1] or (wait[1], 1) not in asked or not all(done for _, done in asked)


def prompted_since(conn, sid, since):
    """Whether a permission prompt was open at any time since then. A later question takes the place of its wait, so look at the requests too."""
    return conn.execute("SELECT 1 FROM session_wait WHERE session_id=?1 AND reason='permission' AND (cleared_at IS NULL OR cleared_at>=?2) "
                        "UNION ALL SELECT 1 FROM remote_ask WHERE session_id=?1 AND kind='permission' "
                        "AND MAX(created_at, COALESCE(answered_at, 0), COALESCE(closed_at, 0))>=?2", (sid, since)).fetchone() is not None


def check_decision(conn, sid, text, prompted=False, sure=False):
    """Refuse a bare yes or no while the session waits for a permission. prompted: the writer had a prompt in view.
    sure: the writer was asked about this short text and said that it is a message."""
    text = text.strip()
    if not decides(text):
        if not sure and brief(text) and at_prompt(conn, sid):
            raise MaybeDecision
        return
    if at_prompt(conn, sid):
        raise DecideInPrompt
    if prompted and prompted_since(conn, sid, time.time() - 6 * 3600):  # a page that was opened before an upgrade says it of every question
        raise PromptClosed


class StaleTarget(Exception):
    """The recipient or the assignment changed while the operator was typing."""


def binding(conn, task):
    """Pin even a task without a handoff. A reply question belongs to just one handoff."""
    latest = assignment.latest(conn, task.id)
    bound = {"task": task.id, "epoch": latest[0] if latest else None}
    if task.handoff_id:
        question = conn.execute(
            "SELECT w.reply_id FROM session_wait w JOIN message m ON m.id=w.reply_id "
            "JOIN agent_session s ON s.session_id=w.session_id "
            "WHERE w.session_id=? AND w.cleared_at IS NULL AND w.reason=? AND m.kind='reply' "
            "AND m.reply_to=? AND m.sender=w.session_id AND m.created_at>=COALESCE(s.last_prompt_at,0) "
            "AND m.id=(SELECT id FROM message WHERE reply_to=m.reply_to AND sender=m.sender AND kind='reply' "
            "ORDER BY created_at DESC,rowid DESC LIMIT 1)",
            (task.owner, lanes.REPLY_REASON, task.handoff_id),
        ).fetchone()
        if question:
            bound["question"] = question[0]
    return bound


def asked_since(conn, sid, bound):
    """When the question that this answer is bound to started waiting. None when the answer cannot reach it.
    A question asked in plain text names no task, so it counts only when the session has that one open task."""
    if not bound:
        return None
    question = bound.get("question")
    if not question:
        marks = ",".join("?" * len(tasks.OPEN_STATES))
        row = conn.execute(
            "SELECT since FROM session_wait WHERE session_id=? AND cleared_at IS NULL AND reason=? "
            f"AND (SELECT group_concat(id) FROM task WHERE owner=? AND state IN ({marks})) = CAST(? AS TEXT)",
            (sid, lanes.ASK_REASON, sid, *tasks.OPEN_STATES, bound["task"])).fetchone()
        return row[0] if row else None
    row = question and quote_target(conn, question) == sid and conn.execute(
        "SELECT since FROM session_wait WHERE session_id=? AND cleared_at IS NULL AND reason=? AND reply_id=?",
        (sid, lanes.REPLY_REASON, question)).fetchone()
    return row[0] if row else None


def live(conn, sid):
    return conn.execute(
        "SELECT agent FROM agent_session WHERE session_id=? AND ended_at IS NULL AND continued_in IS NULL", (sid,)
    ).fetchone()


# A reply to Top is local. Neither a forged user sender nor a bare top: address
# can create the return path. Match the send receipt and the exact original delivery.
RECEIVED = """
    FROM message p JOIN delivery d ON d.message_id=p.id AND d.session_id=p.to_value
    WHERE p.kind='event' AND p.sender='user' AND p.to_type='session' AND d.status='delivered'
      AND EXISTS (SELECT 1 FROM event_log e WHERE e.kind='top_message' AND e.ts=p.created_at
                  AND e.source IN ('web','top') AND json_valid(e.payload) AND json_extract(e.payload,'$.id')=p.id)
      AND NOT EXISTS (SELECT 1 FROM message_guard g WHERE g.message_id=p.id)
"""


def dispatch_receipt(conn, mid):
    """Only the operator route records this metadata. Never infer provenance from message text."""
    row = conn.execute(DISPATCH_SQL, (mid,)).fetchone()
    return json.loads(row[0])["dispatch"] if row else None


def referenced_dispatch(conn, sender, refs):
    """(request, its topic): link a handoff to a delivered Top request without granting channel/approval authority."""
    for ref in refs:
        mid = ref.removeprefix("#")
        receipt = dispatch_receipt(conn, mid)
        if (receipt and receipt["to"] == sender
                and conn.execute("SELECT 1 " + RECEIVED + " AND p.id=? AND p.to_value=?", (mid, sender)).fetchone()):
            return mid, receipt["topic"]
    return None


def expire_pending(conn, sid, now):
    """A private request was addressed to the operator's on-screen dispatcher, not a future successor."""
    for (mid,) in conn.execute(
        "SELECT id FROM message m WHERE (to_type||':'||to_value)='session:'||? AND kind='event' AND sender='user' "
        "AND (expires_at IS NULL OR expires_at>?) AND NOT EXISTS "
        "(SELECT 1 FROM delivery d WHERE d.message_id=m.id AND d.session_id=m.to_value)", (sid, now)
    ).fetchall():
        if dispatch_receipt(conn, mid):
            conn.execute("UPDATE message SET expires_at=? WHERE id=?", (now, mid))


def can_reply(conn, mid, sender, now=None):
    return bool(sender and live(conn, sender) and conn.execute(
        "SELECT 1 " + RECEIVED + " AND p.id=? AND p.to_value=? AND (? IS NULL OR p.expires_at IS NULL OR p.expires_at>?)",
        (mid, sender, now, now),
    ).fetchone())


def quote_target(conn, mid):
    """Messages can quote a local participant, never reply out to a channel or a group."""
    row = conn.execute("SELECT sender,to_type,to_value,kind FROM message WHERE id=?", (mid,)).fetchone()
    if not row:
        return None
    sender, kind, target, message_kind = row
    if kind == "top" and message_kind == "reply":
        return sender if can_reply(conn, target, sender) else None
    if kind != "session" or sender.startswith("external:") or sender == "stoner":
        return None
    sid = target if sender == "user" or message_kind == "handoff" else sender
    return sid if live(conn, sid) else None


def question_handoff(conn, sid, question):
    """Resolve the extra question hop when following a Top answer back to its task."""
    if not question:
        return None
    row = conn.execute(
        "SELECT q.reply_to FROM message q JOIN message h ON h.id=q.reply_to "
        "WHERE q.id=? AND q.kind='reply' AND q.sender=? AND q.to_type='session' "
        "AND h.kind='handoff' AND h.to_type='session' AND h.to_value=?", (question, sid, sid),
    ).fetchone()
    return row[0] if row else None


def check(conn, sid, reply_to=None, bound=None, quote=None, aside=False):
    agent = live(conn, sid)
    if not agent:
        raise StaleTarget
    if quote is not None:
        if quote_target(conn, quote) != sid or (reply_to is not None and bound is None):
            raise StaleTarget
        # A local reply links to the operator's message, which links to the assignment.
        previous = conn.execute(
            "SELECT CASE WHEN m.to_type='top' THEN COALESCE(p.reply_to,p.id) ELSE COALESCE(m.reply_to,m.id) END "
            "FROM message m LEFT JOIN message p ON p.id=m.reply_to WHERE m.id=?", (quote,),
        ).fetchone()[0]
        previous = question_handoff(conn, sid, previous) or previous
        if bound and (not reply_to or reply_to not in (quote, previous)):
            raise StaleTarget
        # Don't revive a task's old assignment from message history.
        if conn.execute("SELECT 1 FROM assignment WHERE handoff_id=? AND ended_at IS NOT NULL", (previous,)).fetchone():
            raise StaleTarget
    if bound is not None:
        task = tasks.get(conn, bound["task"])
        if (
            not task
            or task.id != bound["task"]
            or task.state not in tasks.OPEN_STATES
            or task.owner != sid
            or task.handoff_id != reply_to
            # A question that comes or goes changes nothing for words that do not answer it.
            or binding(conn, task) | ({"question": None} if aside else {}) != bound | ({"question": None} if aside else {})
        ):
            raise StaleTarget
    elif reply_to is not None:
        # Compatibility with an already open task editor from an earlier dashboard.
        row = conn.execute("SELECT state FROM task WHERE handoff_id=? AND owner=?", (reply_to, sid)).fetchone()
        if not row or row[0] not in tasks.OPEN_STATES:
            raise StaleTarget
    return agent[0]


def rests(conn, sid, agent, now):
    """A Codex worker that stoner started and that has nothing left to do. Woken, it may go on where no tab shows it."""
    return (agent == "codex" and not mailbox.is_dispatcher(conn, sid) and not tasks.unfinished(conn, sid, now)
            and conn.execute("SELECT 1 FROM spawned_work WHERE session_id=?", (sid,)).fetchone() is not None)


def send(conn, sid, body, now, *, subject=None, reply_to=None, bound=None, quote=None, note=False, receipt=None,
         dispatch=None, wait_since=None, aside=False, prompted=False, sure=False):
    """Validate and enqueue in the same write transaction. Notify only after commit."""
    assignment.begin(conn)
    # Beside a question (the board), a quote only names a message: it is no thread, so it may be from work that has ended.
    if aside and quote is not None and quote_target(conn, quote) != sid:
        raise StaleTarget
    agent = check(conn, sid, reply_to, bound, None if aside else quote, aside)
    if not body.strip() or len(body) > mailbox.BODY_LIMIT:
        raise ValueError
    if note and mailbox.is_dispatcher(conn, sid):  # the dispatcher always wakes on events
        raise StaleTarget
    # The dispatcher asks its own yes/no questions in chat, so what is sent through its panel stays a message.
    if dispatch is None:
        check_decision(conn, sid, body, prompted, sure)
        # Read after a denial, it must not pass for a permission. The prompt may have closed while it was written.
        said = not_the_answer() if at_prompt(conn, sid) else \
            t("방금 닫힌 확인창의 답이 아님") if (prompted or sure) and prompted_since(conn, sid, now - JUST_CLOSED) else None
        if said:
            own = own_subject(subject)
            subject = f"{said} · {own}" if own else said
    # Words beside an old question are kept for the next time it runs. They start no turn of their own.
    quiet = note or dispatch is None and (subject or "").startswith(not_the_answer()) and rests(conn, sid, agent, now)
    question = (quote or bound.get("question")) if bound else None
    # The terminal and the task page bind the question without naming the wait. Their thread stays under the handoff.
    # aside: the board shows the question in its own box, and says that this text is not the answer.
    implied = wait_since is None and not note and not aside and (not quote or quote == (bound or {}).get("question"))
    if implied:
        wait_since = asked_since(conn, sid, bound)
    parent = reply_to or (None if aside else quote)
    reference = quote if aside else question  # a message that the user chose to reply to stays named
    if wait_since is not None:
        wait = conn.execute("SELECT reason,reply_id FROM session_wait WHERE session_id=? AND since=? AND cleared_at IS NULL",
                            (sid, wait_since)).fetchone()
        if not wait or wait[0] not in lanes.ASK_REASONS or quote and not implied or note:
            raise StaleTarget
        if wait[0] == lanes.REPLY_REASON:
            # The assignment was checked above. Thread this response under the question itself,
            # retaining the handoff as context. Never route to an external sender.
            if not question or question != wait[1] or quote_target(conn, question) != sid:
                raise StaleTarget
            if not implied:
                parent, reference = question, reply_to
        # Consume this wait atomically with the message: a second window, or this one after a reload, must not answer again.
        # waittab.clear would commit early.
        if not conn.execute(waittab.DEFER_RESTORE_SQL + " AND since=? AND reason=? AND reply_id IS ?",
                            (now, sid, wait_since, *wait)).rowcount:
            raise StaleTarget
    mid = mailbox.send(
        conn,
        kind="event",
        sender="user",
        to_type="session",
        to_value=sid,
        subject=subject,
        body=body.strip(),
        now=now,
        reply_to=parent,
        refs=["#" + reference] if reference and reference != parent else [],
        priority="normal" if quiet else "wake",
    )
    request, digest = receipt or (mid, None)
    payload = {"id": mid, "digest": digest}
    if wait_since is not None:  # what this message answered (answers.recent)
        payload["answered"] = {"since": wait_since, "task": bound["task"] if bound else None}
    payload["work"] = bound["task"] if bound else tasks.current(conn, sid)  # its name in the record (top_history.given)
    if dispatch is not None:
        payload["dispatch"] = {**dispatch, "to": sid, "topic": dispatch["topic"] or "d:" + mid}
    conn.execute(
        "INSERT INTO event_log(ts,kind,summary,payload,source) VALUES (?,'top_message',?,?,?)",
        (now, request, json.dumps(payload), "web" if receipt else "top"),
    )
    return mid, not quiet and agent != "claude"
