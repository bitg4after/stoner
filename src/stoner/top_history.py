"""Bounded, on-demand worker history for the local operator. Never index or copy the transcript into Stoner."""

import json
import os
import re
import stat
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from stoner import guard, mailbox, top_web_data as web, top_web_write

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 120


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
            or row.get("isMeta")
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
    if body := "\n".join(text).strip():
        yield role, web._text(body)
    for name in tools:
        yield "tool", name


@lru_cache(maxsize=6)
def _tail(path, agent, sid, inode, length, modified):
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
        offset = max(0, length - MAX_BYTES)
        stream.seek(offset)
        lines = stream.read(MAX_BYTES).splitlines()
    result = []
    # A partial JSON line on either boundary is harmless. Start at the latest complete entry.
    for index in range(len(lines) - 1, int(offset > 0) - 1, -1):
        try:
            raw = json.loads(lines[index])
            if not isinstance(raw, dict):
                continue
            stamp = _timestamp(raw)
            for n, (role, text) in reversed(list(enumerate(_parts(raw, agent, sid)))):
                result.append(
                    {
                        "id": f"log-{stamp}-{index}-{n}",
                        "time": stamp,
                        "source": "terminal",
                        "mine": role == "user",
                        "kind": role,
                        "text": text,
                    }
                )
        except (KeyError, TypeError, OverflowError, OSError, ValueError, RecursionError):
            continue
        if len(result) >= MAX_ROWS:
            break
    return tuple(reversed(result[:MAX_ROWS]))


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


def timeline(conn, sid, now):
    session = conn.execute("SELECT agent FROM agent_session WHERE session_id=?", (sid,)).fetchone()
    if not session:
        raise top_web_write.Rejected(404, "missingRow")
    if guard.guarded(conn, sid) or mailbox.is_dispatcher(conn, sid):
        raise top_web_write.Rejected(403, "protectedSession")
    history = web.conversation(conn, sid, now)["rows"]
    sent = dict(
        conn.execute(
            f"SELECT id,text FROM temp.{web.TOP_OPERATOR_VIEW} WHERE sid=? AND context IS NULL ORDER BY time DESC,seq DESC LIMIT 30", (sid,)
        )
    )
    mail = {}
    if history:
        marks = ",".join("?" for _ in history)
        mail = dict(
            conn.execute(f"SELECT id,text FROM temp.{web.WORKER_VIEW} WHERE sid=? AND id IN ({marks})", (sid, *(m["id"] for m in history)))
        )
    for item in history:
        if item["id"] in sent:
            item["text"] = sent[item["id"]]
        item["source"] = "top" if item.get("text") else "mail"
        if item["id"] in mail:
            item["text"] = mail[item["id"]]
    terminal = _terminal(session[0], sid)
    return {"rows": sorted([*history, *terminal], key=lambda row: row["time"]), "hasTerminal": bool(terminal)}
