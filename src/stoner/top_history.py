"""Bounded, on-demand worker history for the local operator. Never index or copy the transcript into Stoner."""

import json
import os
import re
import stat
import time
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from stoner import guard, mailbox, store, top_message, top_web_data as web, top_web_write

MAX_BYTES = 2 * 1024 * 1024
COMMAND_BYTES = 32 * 1024 * 1024  # a long test run can outlive the visible conversation tail
MAX_ROWS = 120
LAST_WORDS = 300  # an agent that has more to do still says for a moment what came of the work that it just finished
WORDS_BYTES, WORDS = 64 * 1024, 140  # what an agent said just before it asked: read at most, show at most


def _path(agent, sid):
    # Match only known layouts; never follow a path from the browser, session DB or transcript.
    home = Path.home().resolve()
    if agent == "codex":
        root, pattern = home / ".codex/sessions", f"*/*/*/rollout-*-{sid}.jsonl"
    else:
        root, pattern = home / ".claude/projects", f"*/{sid}.jsonl"
    paths = [path for path in root.glob(pattern) if path.resolve() == path]
    return paths[0] if len(paths) == 1 else None


def _timestamp(row):
    return datetime.fromisoformat(row["timestamp"]).timestamp()


def _parts(row, agent, sid):
    """Allow-list ordinary visible utterances. Do not project tool arguments/results or model internals."""
    if agent == "codex":
        if row.get("type") != "response_item":
            return
        message = row.get("payload")
        if (
            not isinstance(message, dict)
            or message.get("channel") not in (None, "commentary", "final")
            or message.get("phase") not in (None, "commentary", "final_answer")
            or message.get("recipient") not in (None, "all")
        ):
            return
        if message.get("type") in ("function_call", "custom_tool_call"):
            name = message.get("name")
            if isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", name):
                yield "tool", name
            return
        if message.get("type") != "message":
            return
        role, content = message.get("role"), message.get("content")
    else:
        if (
            row.get("sessionId") != sid
            or row.get("isSidechain")
            or row.get("isCompactSummary")
            or not isinstance(row.get("message"), dict)
        ):
            return
        role, content = row.get("type"), row["message"].get("content")
        if role != row["message"].get("role", role):
            return
    if role not in ("user", "assistant"):
        return
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return
    text, tools = [], []
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") in ("tool_result", "tool_output"):
            return
        if part.get("type") == "tool_use" and role == "assistant":
            name = part.get("name")
            if isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", name):
                tools.append(name)
        value = part.get("text")
        if not isinstance(value, str) or part.get("type") not in ("text", "input_text" if role == "user" else "output_text"):
            continue
        if role == "user" and value.lstrip().startswith(("<", "# AGENTS.md", "[stoner ", "[Stoner ")):
            continue
        text.append(value)
    if row.get("isMeta"):
        text, tools = [], []
    if body := "\n".join(text).strip():
        yield role, web.incident.scrub_credentials(body)
    elif role == "user" and content:
        yield "hidden", ""  # a turn that no user wrote: an assignment, a notice or a command
    for name in tools:
        yield "tool", name


@lru_cache(maxsize=6)
def _tail(path, agent, sid, inode, length, modified):
    return _read(path, agent, sid, inode, length, modified, MAX_BYTES)


def _lines(path, agent, sid, inode, length, modified, limit):
    """Only a verified, local transcript. Preserve line numbers when the first line in the tail is incomplete."""
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or info.st_ino != inode
            or info.st_size != length
            or info.st_mtime_ns != modified
        ):
            return ()
        if agent == "codex":
            first = json.loads(stream.readline(MAX_BYTES))
            meta = first.get("payload") if isinstance(first, dict) else None
            if (
                not isinstance(meta, dict)
                or first.get("type") != "session_meta"
                or (meta.get("id") or meta.get("session_id")) != sid
                or meta.get("parent_thread_id")
                or meta.get("forked_from_id")
                or isinstance(meta.get("source"), dict)
                and "subagent" in meta["source"]
            ):
                return ()
        offset = max(0, length - limit)
        stream.seek(offset)
        lines = stream.read(limit).splitlines()
    if offset and lines:
        lines[0] = b""
    return lines


def _read(path, agent, sid, inode, length, modified, limit, turn=False):
    """turn: back to the last words of the agent and no further, with whole texts and where a turn began that no user wrote (_words, _end)."""
    lines = _lines(path, agent, sid, inode, length, modified, limit)
    result = []
    # A partial JSON line on either boundary is harmless. Start at the latest complete entry.
    for index in range(len(lines) - 1, -1, -1):
        try:
            raw = json.loads(lines[index])
            if not isinstance(raw, dict):
                continue
            stamp = _timestamp(raw)
            for n, (role, text) in reversed(list(enumerate(_parts(raw, agent, sid)))):
                if role == "hidden" and not turn:
                    continue
                result.append(
                    {
                        "id": f"log-{stamp}-{index}-{n}",
                        "time": stamp,
                        "source": "terminal",
                        "mine": role == "user",
                        "kind": role,
                        "text": text if turn else text[:4000],
                        **({"error": str(raw.get("error") or "error")} if turn and raw.get("isApiErrorMessage") else {}),
                    }
                )
        except (KeyError, TypeError, OverflowError, OSError, ValueError, RecursionError):
            continue
        if len(result) >= MAX_ROWS or turn and result and result[-1]["kind"] == "assistant":
            break
    return tuple(reversed(result[:MAX_ROWS]))


def commands_finished(sid, commands, now):
    """Completion evidence for the watchdog only. Never return the command or its output to a client."""
    if not re.fullmatch(r"[0-9a-f-]{36}", sid):
        return False
    remaining = dict(commands)
    if not remaining or len(remaining) != len(commands):
        return False
    try:
        path = _path("codex", sid)
        if not path:
            return False
        info = path.stat()
        for line in reversed(_lines(path, "codex", sid, info.st_ino, info.st_size, info.st_mtime_ns, COMMAND_BYTES)):
            if b'CommandExecution' not in line:
                continue
            row = json.loads(line)
            event = row.get("payload", {})
            item = event.get("item", {})
            if (row.get("type") != "event_msg" or event.get("type") != "item_completed" or event.get("thread_id") != sid
                    or item.get("type") != "CommandExecution" or item.get("status") not in ("completed", "failed")):
                continue
            argv = item.get("command")
            if not isinstance(argv, list) or len(argv) != 3 or argv[1] not in ("-c", "-lc") or argv[2] not in remaining:
                continue
            if remaining[argv[2]] * 1000 <= event["started_at_ms"] <= event["completed_at_ms"] <= now * 1000:
                del remaining[argv[2]]
                if not remaining:
                    return True
    except (AttributeError, KeyError, TypeError, OSError, ValueError, RecursionError, RuntimeError):
        pass
    return False


def _terminal(agent, sid):
    if agent not in ("claude", "codex") or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", sid):
        return ()
    try:
        if path := _path(agent, sid):
            info = path.stat()
            return _tail(path, agent, sid, info.st_ino, info.st_size, info.st_mtime_ns)
    except (OSError, RuntimeError, ValueError, RecursionError):
        pass
    return ()


_paths = {}


def _known_path(agent, sid, now):
    """A file that was found keeps its place. One that is missing is looked for once a minute: a new session may not have written yet."""
    path, again = _paths.get((agent, sid), (None, 0))
    if (path and path.exists()) or now < again:
        return path
    if len(_paths) >= 1000:
        _paths.clear()
    path = _path(agent, sid)
    _paths[agent, sid] = path, now + 60
    return path


@lru_cache(maxsize=512)
def _words(path, agent, sid, inode, length, modified):
    """The agent's own text in this turn, whoever began it. A session that waits does not write, so this is read once."""
    for row in reversed(_read(path, agent, sid, inode, length, modified, WORDS_BYTES, turn=True)):
        if row["kind"] in ("user", "hidden"):
            break
        if row["kind"] == "assistant":
            return row["text"]
    return ""


CUT = ("[Request interrupted by user]", "[Request interrupted by user for tool use]")  # what Claude Code writes after Esc, and nothing else


@lru_cache(maxsize=512)  # more than there are cards: a smaller one is emptied by every look at the board
def _end(path, agent, sid, inode, length, modified, ended):
    """How the record of an agent that stands still ends: (why, its last words of that turn). why: a kind of account.KINDS or "error"
    for a failed request, "cut" when the user stopped it, "said" when it ends with its words, else None. ended: its turn is over, so what follows is no new turn but a
    command that was typed in the terminal."""
    from stoner import account
    why, last = None, True
    for row in reversed(_read(path, agent, sid, inode, length, modified, WORDS_BYTES, turn=True)):
        if row["kind"] == "assistant":
            if last:
                why = account.KINDS.get(row["error"], "error") if "error" in row else "said"
            return why, row["text"]
        if row["mine"] and row["text"] in CUT:
            why = "cut"
        elif row["kind"] == "user" or row["kind"] == "hidden" and not (ended and last):
            break
        last = last and row["kind"] == "hidden"
    return why, ""


def _shorten(text):
    """The end of a text, from the start of a sentence: a warning usually comes last. Screened like the log of what was allowed
    (web._shown), which knows more ways to write a password than the general rule that _parts has applied."""
    text = web._shown({"kind": "permission", "tool_name": "Bash", "summary": text[-1000:], "full_summary": text[-1000:], "command": text[-1000:], "truncated": 0})[0]
    text = " ".join(re.sub(r"\*\*|`|^\s*#+\s*", "", text, flags=re.MULTILINE).split())
    if len(text) <= WORDS:
        return text
    kept = text[-WORDS:]
    start = re.search(r"(?<=[.!?。])\s+", kept[:-1])
    return "… " + (kept[start.end():] if start and start.end() < WORDS // 2 else kept.lstrip())


def _before_asking(conn, card, row):
    """What the answer depends on. A question on its own can mislead: "What shall we call the highest level?" needs the
    names that were chosen for the others. For the operator's browser only, like the rest of this module."""
    ask, sid = row.get("ask") or {}, card.get("session")
    if question := row.get("question"):
        lines = question.splitlines()
        if items := row.get("decisions"):  # all of them are shown. What came before may be needed to answer, unless it is only a heading
            at = next((i for i, text in enumerate(lines) if items[0] in " ".join(text.strip("#*_ ").split())), 0)
            before = [text for text in lines[:at] if text.strip()]
            return "" if not before or web.decision_heading(before[-1]) else _shorten("\n".join(before))
        line = (row.get("questionLine") or ask.get("summary") or "").rstrip("…")
        at = next((i for i, text in enumerate(lines) if line and line in " ".join(text.strip("#*_ ").split())), None)
        if at is None:
            return _shorten(question)
        first = " ".join(lines[at].strip("#*_ ").split())
        return _shorten("\n".join([*lines[:at], first[:first.index(line)]]) if at or not first.startswith(line) else "\n".join(lines[1:]))
    if not sid or ask.get("kind") not in ("permission", "choice", "question") or not ask.get("token"):
        return ""
    return _shorten(_of_record(conn, card, _words) or "")


def _of_record(conn, card, read, *more):
    """read() of the record of the agent of a card, or None. Not of the dispatcher, nor of a session that is guarded."""
    sid = card.get("session")
    if not sid or guard.guarded(conn, sid) or mailbox.is_dispatcher(conn, sid) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", sid):
        return None
    try:
        if path := _known_path(card["agent"], sid, time.time()):
            info = path.stat()
            return read(path, card["agent"], sid, info.st_ino, info.st_size, info.st_mtime_ns, *more)
    except (KeyError, OSError, RuntimeError, ValueError, RecursionError):
        pass
    return None


def _why_stopped(conn, card):
    """Its last words, and the reason when its record knows more than the ledger. For the operator's browser only, too."""
    ended = bool(conn.execute("SELECT 1 FROM agent_session WHERE session_id=? AND turn_ended_at>=COALESCE(last_prompt_at,0)", (card.get("session"),)).fetchone())
    why, text = _of_record(conn, card, _end, ended) or (None, "")
    if why == "said" and not ended:
        why = "unknown"  # no limit either, whatever the ledger still keeps: a failed request would be the last thing here
    says = _shorten(text) if text else ""
    return {**card, **({"why": why} if why and card.get("why") not in (None, "refused") else {}), **({"says": says} if says else {})}


def task_previews(conn, rows):
    """One screened line per current assignment. Never open session transcripts for a list."""
    targets = [(row["id"], row["message"]["to"], row["message"]["replyTo"]) for row in rows
               if row.get("canNote") and row.get("message", {}).get("replyTo")]
    return _previews(conn, targets)


def _previews(conn, targets):
    if not targets:
        return {}
    # Use the same three private projections as timeline. An owner alone cannot
    # distinguish simultaneous tasks. Recheck the binding and guard in this read.
    values = ",".join("(?,?,?)" for _ in targets)
    messages = conn.execute(f"""
        WITH selected(task, sid, root) AS (VALUES {values}),
        bound AS (
            SELECT s.* FROM selected s JOIN task t ON t.id=s.task AND t.owner=s.sid AND t.handoff_id=s.root
            WHERE NOT EXISTS (SELECT 1 FROM session_guard WHERE session_id=s.sid)
        ), roots AS (
            SELECT * FROM bound
            UNION ALL
            SELECT b.task, b.sid, f.message_id FROM bound b JOIN task_followup f ON f.task_id=b.task
        ), worker AS (
            SELECT b.task, b.sid, m.id, m.created_at AS time, m.rowid AS seq
            FROM roots b JOIN message m ON m.reply_to=b.root AND m.kind='reply'
            JOIN temp.{web.WORKER_VIEW} w ON w.id=m.id AND w.sid=b.sid
        ), parents AS (
            SELECT * FROM bound
            UNION ALL
            SELECT task, sid, id FROM worker
        ), sent AS (
            -- Start with the assignment's messages, then look up receipts by
            -- indexed timestamp. Scanning all Top receipts per task is costly.
            SELECT b.task, q.id, q.time, q.seq
            FROM parents b JOIN message p ON p.reply_to=b.root AND p.to_value=b.sid
            CROSS JOIN temp.{web.TOP_OPERATOR_VIEW} q
            WHERE q.time=p.created_at AND q.id=p.id AND q.context IS NULL
        ), chat AS (
            SELECT task, id, time, seq, 'worker' AS source FROM worker
            UNION ALL
            SELECT task, id, time, seq, 'operator' FROM sent
            UNION ALL
            -- Look up replies by their parent first. Otherwise SQLite 3.45
            -- can scan every Top reply for each possible parent.
            SELECT s.task, m.id, m.created_at, m.rowid, 'reply'
            FROM sent s CROSS JOIN temp.{web.TOP_REPLIES_VIEW} r
            JOIN message m ON m.id=r.id
            WHERE r.reply_to=s.id AND NOT r.unverified
        ), ranked AS (
            SELECT *, row_number() OVER (PARTITION BY task ORDER BY time DESC, seq DESC) AS pos FROM chat
        )
        -- Rank only visible IDs. Reading text from the same projection here
        -- keeps credential masking out of the sort and off older messages.
        SELECT task, id, time, CASE source
            WHEN 'worker' THEN (SELECT text FROM temp.{web.WORKER_VIEW} WHERE id=c.id)
            WHEN 'operator' THEN (SELECT text FROM temp.{web.TOP_OPERATOR_VIEW}
                                  WHERE id=c.id AND time=c.time AND context IS NULL)
            WHEN 'reply' THEN (SELECT text FROM temp.{web.TOP_REPLIES_VIEW} WHERE id=c.id AND NOT unverified)
        END, source='operator' FROM ranked c WHERE pos=1
    """, [value for target in targets for value in target])
    previews = {}
    answers = set()
    for task, mid, ts, body, mine in messages:
        if mine and top_message.decides(body):
            answers.add(task)
        line = " ".join(body.split())
        if line:
            previews[task] = {"id": mid, "time": ts, "mine": bool(mine), "text": line[:120] + ("…" if len(line) > 120 else "")}
    # A bare yes that was written in front of a permission prompt is not its answer. Say the answer that followed.
    owners = {task: sid for task, sid, _ in targets}
    for task in answers & previews.keys():
        item = previews[task]
        decided = conn.execute(
            "SELECT answer FROM remote_ask WHERE session_id=? AND kind='permission' AND state='done' AND answer IN ('y','n') "
            "AND created_at<=? AND answered_at>=? ORDER BY answered_at DESC LIMIT 1", (owners[task], item["time"], item["time"])).fetchone()
        if decided:
            item["decision"] = "allow" if decided[0] == "y" else "deny"
    return previews


def _bodies(conn, ids):
    """Text of verified assignments and of their workers' replies, for the operator's browser only (the rules of timeline)."""
    marks = ",".join("?" for _ in ids)
    return dict(conn.execute(f"SELECT id,question FROM temp.{web.WORKER_VIEW} WHERE id IN ({marks}) "
                             "AND NOT EXISTS (SELECT 1 FROM session_guard WHERE session_id=sid)", tuple(ids))) if ids else {}


def message_text(conn, mid):
    if conn.execute("SELECT 1 FROM message WHERE id=?", (mid,)).fetchone() is None:
        raise top_web_write.Rejected(404, "missingRow")
    return {"id": mid, "text": _bodies(conn, [mid]).get(mid) or _own(conn, [mid]).get(mid) or _between_sessions(conn, mid)}


def _between_sessions(conn, mid):
    """Text of any other message between two sessions of this computer. Only where the user opens it, never in a list."""
    row = conn.execute(f"SELECT text FROM temp.{web.SESSIONS_VIEW} WHERE id=? AND NOT EXISTS "
                       "(SELECT 1 FROM session_guard WHERE session_id IN (sender, receiver))", (mid,)).fetchone()
    return row[0] if row else None


def _own(conn, ids):
    """Text of what the user sent from here, the verified replies to it, and what became of the user's answers to prompts."""
    marks = ",".join("?" for _ in ids)
    return dict(conn.execute(
        f"SELECT id,text FROM temp.{web.TOP_OPERATOR_VIEW} WHERE id IN ({marks}) UNION ALL "
        f"SELECT id,text FROM temp.{web.TOP_REPLIES_VIEW} WHERE id IN ({marks}) AND NOT unverified UNION ALL "
        f"SELECT id,text FROM temp.{web.NOTICE_VIEW} WHERE id IN ({marks})", tuple(ids) * 3)) if ids else {}


def with_message_previews(conn, rows):
    """Copies of the message rows with the line that matters. Without it, four replies in the list all read "Reply"."""
    texts = _bodies(conn, [row["id"] for row in rows if row["reply"]])
    own = {mid: " ".join(text.split())[:160] for mid, text in _own(conn, [row["id"] for row in rows]).items()}
    lines = {**own, **{mid: web.question_line(text) for mid, text in texts.items() if text}}
    return [{**row, "preview": lines[row["id"]]} if lines.get(row["id"]) else row for row in rows]


def with_said(conn, answered):
    """Copies of the just-answered items with what the user wrote, for the operator's browser only."""
    from stoner import remote
    marks = ",".join("?" for _ in answered)
    said = dict(conn.execute(f"SELECT id,text FROM temp.{web.TOP_OPERATOR_VIEW} WHERE id IN ({marks})", [item["id"] for item in answered]))
    for item in answered:
        if item["id"].startswith("request:key-"):  # a prompt of Codex has no record but the one of its key
            said[item["id"]] = conn.execute("SELECT json_extract(payload, '$.asked') FROM event_log WHERE id = ?", (item["id"][12:],)).fetchone()[0]
        elif item.get("decision"):
            row, = remote._rows(conn, "rowid = ?", (int(item["id"].split(":")[1]),))
            ask = web._request(row)
            said[item["id"]] = web.t("비밀값이 있을 수 있어 명령을 가림") if ask.get("secret") else ask["summary"]
    return [{**item, "said": " ".join(said[item["id"]].split())[:200]} if said.get(item["id"]) else item for item in answered]


def with_reasons(conn, rows):
    """Copies of the permission rows with what the agent said just before it asked, and the folder where it would run.
    A command without them ("rm -rf build/") leaves only a guess. For the operator's browser only."""
    result = []
    for row in rows:
        ask, sid = row.get("ask") or {}, (row.get("message") or {}).get("to")
        if ask.get("kind") == "permission" and ask.get("token") and sid:
            agent, cwd = conn.execute("SELECT s.agent, a.cwd FROM remote_ask a JOIN agent_session s USING (session_id) "
                                      "WHERE a.token = ? AND s.session_id = ?", (ask["token"], sid)).fetchone() or ("", "")
            says = _before_asking(conn, {"session": sid, "agent": agent}, row)
            folder = web._text(cwd).replace(str(Path.home()), "~", 1) if cwd else ""
            row = {**row, **({"says": says} if says else {}), **({"folder": folder} if folder else {})}
        result.append(row)
    return result


def with_questions(conn, view, rows):
    """Copies of rows that wait for a reply, with the worker's question. For the operator's browser only: the text
    comes from the same screened projection as timeline, so rows shared with other clients stay unchanged.
    The binding belongs to the session, so its permission and terminal-question rows carry it too. Skip those:
    the text above an answer must be the request that the answer goes to."""
    asked = {row["id"]: (row["message"]["to"], row["binding"]["question"]) for row in rows
             if row.get("ask", {}).get("kind") == "reply" and row.get("canNote")
             and row.get("binding", {}).get("question") and row.get("message", {}).get("to")}
    if not asked:
        return rows
    marks = ",".join("(?,?)" for _ in asked)
    texts = {(sid, mid): text for sid, mid, text in conn.execute(
        f"SELECT sid,id,question FROM temp.{web.WORKER_VIEW} WHERE (sid,id) IN (VALUES {marks}) "
        "AND NOT EXISTS (SELECT 1 FROM session_guard WHERE session_id=sid)", [v for pair in asked.values() for v in pair])}
    result = []
    for row in rows:
        text = texts.get(asked.get(row["id"]), "")
        if text and row["ask"]["summary"]:
            row = {**row, "question": text}  # A shared choice already states its question. The reply is background.
        elif text:
            items = web._decisions(text) or web.questions(text)
            line = web.question_line(text, items)
            row = {**row, "question": text, "questionLine": line}
            if view == "responses":
                row["reason"] = line
                if items:
                    row["decisions"] = items
            elif line not in row["reason"]:
                row["reason"] = " · ".join(filter(None, (row["reason"], line)))
        result.append(row)
    return result


def with_board_questions(conn, cards):
    """The same for the board: its cards carry the rows of the response list."""
    rows = [row for card in cards for row in card.get("requests", ())]
    shown = dict(zip((row["id"] for row in rows), with_questions(conn, "responses", rows)))
    owners = {card["task"]: card["session"] for card in cards if card.get("task") and card.get("session")
              and not card.get("dispatcher") and card["column"] in ("work", "review", "done")}
    targets = [(tid, sid, root) for tid, sid, root in conn.execute(
        "SELECT id,owner,handoff_id FROM task WHERE id IN (SELECT value FROM json_each(?)) AND handoff_id IS NOT NULL",
        (json.dumps(list(owners)),)) if sid == owners[tid] and not mailbox.is_dispatcher(conn, sid)]
    previews = _previews(conn, targets)
    def request(card, row):
        says = _before_asking(conn, card, row)
        return {**row, "says": says} if says else row

    def annotate(card):
        if card.get("requests"):
            return {**card, "requests": [request(card, shown[row["id"]]) for row in card["requests"]]}
        if card["status"] == "stopped" and not (card.get("managed") or card.get("shared") or card.get("more")):
            card = _why_stopped(conn, card)
        if not card.get("says") and (preview := previews.get(card.get("task"))) and not preview["mine"]:
            return {**card, "preview": preview["text"]}
        return card

    return [annotate(card) for card in cards]


def given(conn, now, sid=None):
    """What the user answered and wrote to agents on the web in the last day, newest first (kind "said": a message, for example one
    that takes an answer back). The page shows it again after a reload.
    sid: all of it to one session, also before it went on under this ID."""
    from stoner import remote, top_board
    found = []
    # A press that the terminal refused is logged too, and the request may have been answered elsewhere since: only what was taken here counts.
    ids = [row[0] for row in conn.execute("WITH RECURSIVE same(id) AS (SELECT ? UNION SELECT session_id FROM agent_session JOIN same ON continued_in = id) "
                                          "SELECT id FROM same", (sid,))] if sid else []
    mine = f"AND COALESCE(m.to_value, json_extract(e.payload, '$.session')) IN ({','.join('?' * len(ids))}) " if ids else ""
    events = conn.execute(
        "SELECT e.ts, e.payload, m.to_value FROM event_log e LEFT JOIN message m ON e.kind = 'top_message' AND m.id = json_extract(e.payload, '$.id') "
        "WHERE e.ts > ? AND (e.kind = 'web_answer' OR e.kind = 'web_screen_key' AND json_extract(e.payload, '$.decision') IN ('y','n') OR e.kind = 'web_approval' AND json_extract(e.payload, '$.answered') "
        "OR e.kind = 'top_message' AND m.to_type = 'session') " + mine + "ORDER BY e.ts DESC LIMIT 100",
        (now - 86400, *ids)).fetchall()
    whole = bool(sid)
    for at, payload, sid in events:
        payload = json.loads(payload)
        token, mid, answered = payload.get("token"), payload.get("id"), payload.get("answered")
        task = payload.get("work")
        asked, kind = "", "" if token or answered and answered.get("since") is not None else "said"
        if token:
            row = next(iter(remote._rows(conn, "token = ?", (token,))), None)
            if not row:
                continue
            ask, sid, kind, said = web._request(row), row["session_id"], row["kind"], payload.get("answer") or row["answer"] or ""
            asked = web.t("비밀값이 있을 수 있어 명령을 가림") if ask.get("secret") else ask["summary"]
            if kind == "choice" and said.isdigit() and 0 < int(said) <= len(ask["options"]):
                said = ask["options"][int(said) - 1]
        elif payload.get("decision"):
            asked, sid, kind, said = payload.get("asked") or "", payload["session"], "permission", payload["decision"]
        else:
            row = conn.execute(f"SELECT text FROM temp.{web.TOP_OPERATOR_VIEW} WHERE sid = ? AND id = ?", (sid, mid)).fetchone()
            if not row or kind == "said" and mailbox.is_dispatcher(conn, sid):
                continue
            said = row[0]
        name = conn.execute("SELECT COALESCE((SELECT title FROM task WHERE id = ?), (SELECT title FROM agent_session WHERE session_id = ?))",
                            (task, sid)).fetchone()[0]
        said = web._text(said)
        found.append({"card": "session:" + store.resolve_session(conn, sid), "task": task, "at": at, "title": top_board.title(name or sid[:8]), "kind": kind,
                      "asked": web._text(asked)[:300], "said": said if whole or len(said) <= 200 else said[:200] + "…"})
    return found


def work_span(conn, sid, task):
    """When a session was at a task that is over: (from, to, whether it had other work at the same time). None while it is still at it.
    A terminal record does not say which work its words belong to, so only the times tell. It ends when the next work comes: the user may
    finish a task while its agent is still busy with it, and what the agent says then is about this task. If the next work was there already,
    the agent went on with that one soon after. An agent that ended left no time at which it was done."""
    row = conn.execute("SELECT m.created_at, t.done_at, t.handoff_id FROM task t JOIN message m ON m.id=t.handoff_id WHERE t.id=? AND t.owner=?",
                       (task, sid)).fetchone()
    if not row or (row[1] is None and top_message.live(conn, sid)):
        return None
    began, done, root = row
    given = conn.execute(
        "SELECT m.id, COALESCE((SELECT MIN(d.delivered_at) FROM delivery d WHERE d.message_id=m.id AND d.session_id=?1 AND d.status='delivered'), m.created_at) AS at "
        "FROM message m WHERE m.kind='handoff' AND m.to_type || ':' || m.to_value='session:' || ?1 "
        "AND m.id<>?2 AND NOT EXISTS (SELECT 1 FROM task_followup f WHERE f.message_id=m.id AND f.task_id=?3) ORDER BY at", (sid, root, task)).fetchall()
    held = dict(conn.execute("SELECT handoff_id, done_at FROM task WHERE owner=? AND handoff_id IS NOT NULL", (sid,)))
    others = [(at, mid in held, held.get(mid)) for mid, at in given]
    ends = done if done is not None else float("inf")
    beside = [until for at, other, until in others if other and at <= ends and (until is None or until > began)]
    after = next((at for at, *_ in others if at > ends), float("inf"))
    if done is not None and any(until is None or until > done for until in beside):
        after = min(after, done + LAST_WORDS)
    return began - 60, after, bool(beside)


def timeline(conn, sid, now, *, task=None):
    session = conn.execute("SELECT agent FROM agent_session WHERE session_id=?", (sid,)).fetchone()
    if not session:
        raise top_web_write.Rejected(404, "missingRow")
    if guard.guarded(conn, sid) or mailbox.is_dispatcher(conn, sid):
        raise top_web_write.Rejected(403, "protectedSession")
    roots, during = [], None
    if task is not None:
        row = conn.execute("SELECT handoff_id FROM task WHERE id=? AND owner=?", (task, sid)).fetchone()
        if not row or not row[0]:
            raise top_web_write.Rejected(404, "missingRow")
        roots.append(row[0])
        during = work_span(conn, sid, task)
        roots.extend(mid for mid, in conn.execute(
            "SELECT f.message_id FROM task_followup f JOIN message h ON h.id=f.message_id "
            "WHERE f.task_id=? AND h.to_type='session' AND h.to_value=?", (task, sid)
        ))
    history = web.conversation(conn, sid, now, roots=roots)["rows"]
    sent, mail = {}, {}
    if history:
        marks = ",".join("?" for _ in history)
        args = (sid, *(m["id"] for m in history))
        sent = dict(conn.execute(
            f"SELECT id,text FROM temp.{web.TOP_OPERATOR_VIEW} WHERE sid=? AND context IS NULL AND id IN ({marks})", args
        ))
        mail = dict(conn.execute(f"SELECT id,text FROM temp.{web.WORKER_VIEW} WHERE sid=? AND id IN ({marks})", args))
    for item in history:
        if item["id"] in sent:
            item["text"] = sent[item["id"]]
        item["source"] = "top" if item.get("text") else "mail"
        if item["id"] in mail:
            item["text"] = mail[item["id"]]
        if roots and (item.get("root") or item["parent"] or item["id"]) in roots[1:]:
            # Follow-ups belong in the history. Only the current assignment is a reply target.
            item.update(root=roots[0], canQuote=False)
    terminal = _terminal(session[0], sid)
    if during:
        terminal = [item for item in terminal if during[0] <= item["time"] < during[1]]
    # The answers to its questions. One that was typed into the terminal stands there as the user's own words.
    for item in given(conn, now, sid):
        if task is not None and item["task"] not in (None, task):
            continue
        if item["kind"] not in ("", "said") and not any(
                row["mine"] and row.get("text", "").split() == item["said"].split() and abs(row["time"] - item["at"]) < 120 for row in terminal):
            history.append({"id": f"answer-{item['at']}", "time": item["at"], "mine": True, "kind": "answer", "source": "top", "stage": "", "parent": None,
                            "canQuote": False, "text": item["said"], "asked": item["asked"], "ask": item["kind"],
                            **({"root": roots[0]} if roots and item["task"] == task else {})})
    return {"rows": sorted([*history, *terminal], key=lambda row: row["time"]), "hasTerminal": bool(terminal)}
