"""Explicit dashboard writes against an existing Stoner database."""
import hashlib
import json
import re
import sqlite3
import threading
import time
import uuid
from contextlib import closing

from stoner import adapters, i18n, incident, mailbox, memo, palettes, store, tags, tasks, top_config, top_message

t = i18n.translator({
    "거부한 까닭: {why}": "Why it was denied: {why}",
    "까닭도 보냄": "your reason was sent too",
    "까닭은 보내지 못함. 대화에 써 주세요": "your reason was not sent. Write it in the chat",
})

MEMO_LIMIT = 4000
MEMO_TITLE_LIMIT = 240
DISPLAY_SETTINGS = {"lang": ("ko", i18n.LANGS), "report_palette": ("sage", ("random", *palettes.NAMES))}


class Rejected(Exception):
    def __init__(self, status: int, code: str, detail: str | None = None):
        self.status = status
        self.code = code
        self.detail = detail


def memo_editable(body: str | None, length: int) -> bool:
    return bool(body and length <= MEMO_LIMIT and body == incident.scrub_credentials(body))


def memo_parts(body: str | None) -> tuple[str, str]:
    title, _, description = (body or "").strip().partition("\n")
    return title.strip(), description.lstrip("\r\n")


def _task(conn, ref: int, payload: dict, now: float) -> int:
    if not {"version", "tags"} <= payload.keys() <= {"version", "tags", "newTags"} or not isinstance(payload["tags"], list):
        raise ValueError
    desired = payload["tags"]
    if len(desired) > 100 or not all(isinstance(name, str) and len(name) <= 80 for name in desired):
        raise ValueError
    if tasks.get(conn, ref) is None:
        raise Rejected(404, "missingRow")
    current = tags.task_tags(conn, ref)
    if payload["version"] != current:
        raise Rejected(409, "conflict")
    selected = set(tags.clean_all(desired))
    added = sorted(selected - set(current))
    removed = sorted(set(current) - selected)
    new_tags = payload.get("newTags", [])
    if not isinstance(new_tags, list) or len(new_tags) > len(added):
        raise ValueError
    if new_tags:
        tags.seed(conn)
        existing = tags.definitions(conn)
        inactive = tags.definitions(conn, retired=True).keys() | tags.aliases(conn).keys()
        seen = set()
        for entry in new_tags:
            if not isinstance(entry, dict) or entry.keys() != {"name", "description"}:
                raise ValueError
            name, description = entry["name"], entry["description"]
            if not isinstance(name, str) or not isinstance(description, str) or not 0 < len(description.strip()) <= 240:
                raise ValueError
            name = tags.clean(name)
            if name in seen or name not in added:
                raise ValueError
            seen.add(name)
            if name in existing:
                continue  # It was defined after the editor opened. Keep the existing description.
            try:
                if name in inactive:
                    tags.require_defined(conn, [name])
                else:
                    tags.define(conn, name, description, now)
            except ValueError as exc:
                raise Rejected(400, "tagDefinition", incident.scrub_credentials(str(exc))) from None
    tags.require_defined(conn, added)
    tags.add_task(conn, ref, added, now, "web")
    tags.remove_task(conn, ref, removed, now)
    return ref


def _task_state(conn, ref: int, payload: dict, now: float) -> int:
    if payload.keys() - {"version", "state", "waitingNote", "release"} or not {"version", "state"} <= payload.keys():
        raise ValueError
    state = payload["state"]
    if state not in tasks.STATES:
        raise ValueError
    # Back to the work that nobody has. With its old owner it would get a new assignment and a lease, and lease failover
    # could start a session for it by itself (assignment.sync).
    release = "release" in payload
    if release and (payload["release"] is not True or state != "working"):
        raise ValueError
    note = payload.get("waitingNote")
    if "waitingNote" in payload and (
        state != "waiting-session" or not isinstance(note, str) or len(note) > tasks.NOTE_MAX
        or len(note.splitlines()) > 1
    ):
        raise ValueError
    current = tasks.detail(conn, ref, now, include_reply=False)
    if current is None:
        raise Rejected(404, "missingRow")
    if current.task.updated_at != payload["version"] or (release and current.task.state not in tasks.DONE_STATES):
        raise Rejected(409, "conflict")
    tasks.update(conn, ref, now, state=state, next_step=note, owner="" if release else None)
    return ref


ORDER_MAX = 2000  # cards of the backlog that keep the place that the user gave them


# A card that was dropped with the mouse is sent with its id as "drag" (board-move.js). A drop only puts the backlog in order or asks
# for an agent. What else can be done with a card is a choice in its menu, which sends no "drag".
DROPS = ("/api/board/order", "/api/dispatcher")


def _dropped(conn, card, now: float) -> None:
    if not isinstance(card, str):
        raise ValueError
    from stoner import top_board
    if not top_board.in_backlog(conn, now, card):
        raise Rejected(409, "conflict")


def _board_order(conn, payload: dict) -> dict:
    """What to do first, as the user put it. An order only: nothing is handed out and no task changes."""
    ids = payload.get("order")
    if set(payload) != {"order"} or not isinstance(ids, list) or not 0 < len(ids) <= ORDER_MAX or len({str(key) for key in ids}) != len(ids) or not all(
            isinstance(key, str) and re.fullmatch(r"(?:task:[1-9][0-9]{0,18}|goal:\S{1,64})", key) for key in ids):
        raise ValueError
    # The page sends one group of the column. The others keep their order behind it. What is done gives its place up: a list that
    # only grows would push open work out at its end, and that would come back at the top as new.
    gone = {f"task:{tid}" for (tid,) in conn.execute(f"SELECT id FROM task WHERE state IN ({','.join('?' * len(tasks.DONE_STATES))})", tasks.DONE_STATES)}
    rest = [key for key in tasks.backlog_order(conn) if key not in {*ids, *gone}]
    store.set_setting(conn, tasks.BACKLOG_ORDER, json.dumps([*ids, *rest][:ORDER_MAX], ensure_ascii=False))
    return {"order": len(ids)}


def _task_answer(conn, ref: int, payload: dict, now: float) -> dict:
    """내 답 필요: 할 일을 맡은 세션이 기다리는 확인에 답함 (채널 버튼·답과 같은 remote 경로·검사).
    권한은 y(허용)·n(거부). 위험 확인을 허용하려면 confirm 에 '허용' 을 한 번 더 받음. 권한 답은 event_log 에 남김.
    (쓰기 웹 토큰은 같은 계정 작업 세션도 읽을 수 있어 위험 확인을 웹 한 번으로 넘기지 않음)"""
    task = tasks.get(conn, ref)
    return _answer_ask(conn, task.owner if task else None, ref, payload, now)


def _session_answer(conn, sid: str, payload: dict, now: float) -> dict:
    """열린 할 일이 없는 세션의 확인창에 답함 (top_web_data._taskless_waits). 검사는 할 일 답과 같음."""
    if conn.execute("SELECT 1 FROM agent_session WHERE session_id = ? AND ended_at IS NULL AND continued_in IS NULL", (sid,)).fetchone() is None:
        raise Rejected(404, "missingRow")
    return _answer_ask(conn, sid, f"session:{sid}", payload, now)


def _answer_ask(conn, owner: str | None, ref: int | str, payload: dict, now: float) -> dict:
    from stoner import remote

    def report(result):
        # The terminal can decline input while returning a normal, localized status message.
        answered = conn.execute("SELECT 1 FROM remote_ask WHERE token=? AND state='done' AND answered_at IS NOT NULL",
                                (payload["token"],)).fetchone()
        # A key or a text that was reported as failed may still have arrived: the terminal can answer too late (remote.press, type_in).
        late = result in (remote.t("키 입력 실패"), remote.t("입력 못 함 (쓰던 글이나 확인 창이 있음)"))
        return {"id": str(ref), "result": incident.scrub_credentials(result), "answered": bool(answered),
                **({"unsure": True} if late and not answered else {})}

    if not {"token", "answer"} <= payload.keys() <= {"token", "answer", "confirm", "why"} \
            or not all(isinstance(payload[key], str) for key in payload):
        raise ValueError
    answer = payload["answer"].strip()
    if not answer or len(answer) > 2000:
        raise ValueError
    rows = remote._rows(conn, "token = ?", (payload["token"],))
    if owner is None or not rows or rows[0]["session_id"] != owner:
        raise Rejected(404, "missingRow")
    row = rows[0]
    # 아직 열린 창만: remote._answer 는 받은 state 를 그대로 조건으로 닫아서, 이미 처리된(done 등) 창에도 키를 다시 넣음.
    # 다른 호출(runask 의 queued·done 등)은 각자 state 를 거른 뒤 부르므로 _answer 가 아니라 웹 길에서 거름
    # 위험 권한은 채널에 알린 뒤 답 없이 done 으로 남음 (remote.post) → 답이 없는 동안만 웹에서 받음
    open_danger = row["state"] == "done" and row["danger"] and row["answered_at"] is None \
        and not row.get("mode") and row["kind"] == "permission"
    hook_wait = row["state"] in ("queued", "posting") and row.get("mode") == "hook"  # PreToolUse hook 이 답을 기다림 (#276)
    late = row["state"] == "expired" and remote.lasting(row) and row["answered_at"] is None and row["closed_at"] is None  # 창은 아직 떠 있음
    if row["state"] not in ("sent", "forwarded", "recorded") and not open_danger and not hook_wait and not late:
        raise Rejected(409, "conflict")
    # The page of a session names no task. The record says which work it was for (top_history.given).
    work = ref if isinstance(ref, int) else tasks.current(conn, owner)
    if row["kind"] == "permission":
        if answer not in ("y", "n"):
            raise ValueError
        from stoner import top_risk, top_web_data
        if answer == "y" and top_web_data.unread(row):
            raise Rejected(403, "permissionAtTerminal")
        # A risky command, or one with a hidden part, takes two steps, as in the channels (hiddenask).
        if answer == "y" and top_risk.needs_word(top_web_data._request(row)) and not top_risk.given(payload):
            raise Rejected(400, "confirmDanger")
        result = report(remote._answer(conn, row, answer, now, source="web")[0])
        _log_permission(conn, row, answer, result, now, ref, work)
        if answer == "n" and result["answered"]:
            _say_why(conn, owner, payload, now, result, work)
        return result
    if row["danger"]:
        raise Rejected(403, "permissionAtTerminal")
    if row["kind"] == "choice":
        options = json.loads(row["options"]) if row["options"] else []
        if not (answer.isdigit() and 1 <= int(answer) <= len(options)):
            raise ValueError
        result = report(remote._answer(conn, row, answer, now, source="web")[0])
    else:
        result = report(remote._type_answer(conn, row, answer, now))
    if result["answered"]:  # top_history.given
        conn.execute("INSERT INTO event_log (ts, kind, summary, payload, source) VALUES (?, 'web_answer', '', ?, 'web')",
                     (now, json.dumps({"token": row["token"], "session": row["session_id"], "work": work})))
    return result


def _say_why(conn, sid: str, payload: dict, now: float, result: dict, work: int | None) -> None:
    """What the user wrote beside a denial. It goes out as a message, and only after the prompt has closed: typed into the terminal
    it could answer the next one. It is a moment later than the denial, which stands before it in the chat. Its first words say what it is, so that no bare "no" is taken for an answer (check_decision)."""
    why = payload.get("why", "").strip()
    if not why:
        return
    task = tasks.get(conn, work) if work else None  # under its assignment, so that the chat of the task shows it as well
    under = {"reply_to": task.handoff_id, "bound": top_message.binding(conn, task), "aside": True} if task and task.handoff_id and task.owner == sid else {}
    try:
        _, wake = top_message.send(conn, sid, t("거부한 까닭: {why}", why=why), now + .01, receipt=(str(uuid.uuid4()), None), sure=True, **under)
    except (top_message.StaleTarget, top_message.DecideInPrompt, ValueError):
        result.update(why="missed", result=f"{result['result']} · {t('까닭은 보내지 못함. 대화에 써 주세요')}")
        return
    result.update(why="sent", result=f"{result['result']} · {t('까닭도 보냄')}")
    if wake:
        result["wake"] = sid


def _log_permission(conn, row, answer: str, result: dict, now: float, ref, work) -> None:
    from stoner import top_web_data
    what = top_web_data._shown(row)[0][:200]  # as the person who allowed it read it
    conn.execute(
        "INSERT INTO event_log (ts, work_unit_id, kind, summary, payload, source) VALUES (?, NULL, 'web_approval', ?, ?, 'web')",
        (now, f"웹에서 권한 {'허용' if answer == 'y' else '거부'}: {row['tool_name'] or ''} {what}".strip(),
         json.dumps({"token": row["token"], "session": row["session_id"], "task": ref, "work": work, "answer": answer,
                     "danger": row["danger"], "result": result["result"], "answered": result["answered"]}, ensure_ascii=False)))


def _memo(conn, ref: int | None, payload: dict, now: float, *, source=None) -> int:
    title, description = payload.get("title"), payload.get("body")
    if not isinstance(title, str) or not isinstance(description, str):
        raise ValueError
    title = title.strip()
    if not title or len(title) > MEMO_TITLE_LIMIT or len(title.splitlines()) != 1:
        raise ValueError
    # Existing readers already use the memo's first line as its title.
    body = title + ("\n\n" + description.strip() if description.strip() else "")
    if len(body) > MEMO_LIMIT:
        raise ValueError
    if ref is None:
        if payload.keys() != {"title", "body"}:
            raise ValueError
        if source:
            from stoner import top_dispatch
            existing = conn.execute(f"SELECT id,body FROM memo WHERE {top_dispatch.NOTE_WHERE} AND source=?", (source,)).fetchone()
            if existing:
                if existing[1] != body:
                    raise Rejected(409, "conflict")
                return existing[0]
        return memo.add(conn, body, now, kind="note", notify=False, source=source, for_user=bool(source))
    if payload.keys() != {"title", "body", "version"}:
        raise ValueError
    current = memo.get(conn, ref)
    if current is None:
        raise Rejected(404, "missingRow")
    if current.kind == "approved" or not memo_editable(current.body, len(current.body)) or conn.execute(
        "SELECT 1 FROM inbound WHERE memo_id = ? LIMIT 1", (ref,),
    ).fetchone():
        raise Rejected(403, "protected")
    if payload["version"] != max(current.created_at, current.changed_at or 0):
        raise Rejected(409, "conflict")
    return memo.edit(conn, ref, body, now=now, notify=False).id


def _claude_input(conn, sid, parent, bound, body):
    """A prompt needs one explicitly identified agent. A guessed pane, alias or shell is never a target."""
    from stoner import top_web_data
    matches = [row for row in adapters.herdr_agent_rows() if isinstance(row, dict)
               and isinstance(row.get("agent_session"), dict) and row["agent_session"].get("value") == sid]
    if len(matches) != 1 or matches[0].get("agent") != "claude" or matches[0].get("agent_status") not in ("idle", "done", "working"):
        return "not_run"
    pane = matches[0].get("pane_id")
    if not isinstance(pane, str) or not re.fullmatch(r"w[a-zA-Z0-9]+:p[a-zA-Z0-9]+", pane):
        return "not_run"
    # Herdr was queried outside the write lock. The assignment or prompt may have changed in the meantime.
    try:
        if top_message.check(conn, sid, parent, bound) != "claude" or not top_web_data.can_input(conn, sid, time.time()):
            return "not_run"
    except top_message.StaleTarget:
        return "not_run"
    return adapters.herdr_prompt_outcome(pane, body)


def _input(conn, sid, payload, now, request_id):
    """Send the operator's own prompt to an existing agent, outside the Stoner mailbox."""
    from stoner import top_web_data
    if not request_id or set(payload) - {"prompted"} != {"binding", "replyTo", "body"} or payload.get("prompted", True) is not True:
        raise ValueError
    body, bound, parent = payload["body"], payload["binding"], payload["replyTo"]
    if (not isinstance(body, str) or not body.strip() or len(body) > 4000 or re.search(r"[\x00-\x08\x0b-\x1f\x7f]", body)
            or not isinstance(bound, dict) or set(bound) != {"task", "epoch"}
            or type(bound["task"]) is not int or not 0 < bound["task"] < 2**63
            or bound["epoch"] is not None and type(bound["epoch"]) is not int or not isinstance(parent, str | None)):
        raise ValueError
    digest = hashlib.sha256(json.dumps([sid, payload], sort_keys=True).encode()).hexdigest()
    saved = conn.execute("SELECT payload FROM event_log WHERE kind='top_input' AND source='web' AND summary=? "
                         "AND ts>=? ORDER BY ts DESC LIMIT 1", (request_id, now - 86400)).fetchone()
    if saved:
        receipt = json.loads(saved[0])
        if receipt["digest"] != digest:
            raise Rejected(409, "conflict")
        return {"id": request_id, "input": receipt["input"], "agent": receipt["agent"]}
    try:
        agent = top_message.check(conn, sid, parent, bound)
        top_message.check_decision(conn, sid, body, payload.get("prompted", False))
    except top_message.PromptClosed:
        raise Rejected(409, "promptClosed") from None
    except top_message.DecideInPrompt:
        raise Rejected(409, "decideInPrompt") from None
    except top_message.StaleTarget:
        raise Rejected(409, "targetChanged") from None
    if not top_web_data.can_input(conn, sid, now):
        raise Rejected(409, "targetChanged")
    # The native CLI takes an argument. Keep credentials out of process listings.
    if incident.scrub_credentials(body) != body:
        raise Rejected(400, "protected")
    cwd = conn.execute("SELECT start_cwd FROM agent_session WHERE session_id=?", (sid,)).fetchone()[0]
    # Reserve before leaving the transaction. A timeout or restart must never cause a second submit.
    receipt = {"digest": digest, "input": "unknown", "agent": agent, "to": sid}  # to: assignment._scope_stands
    event = conn.execute("INSERT INTO event_log(ts,kind,summary,payload,source) VALUES(?,'top_input',?,?,'web')",
                         (now, request_id, json.dumps(receipt))).lastrowid
    conn.commit()
    receipt["input"] = (adapters.codex_queue_outcome(sid, body.strip(), cwd) if agent == "codex"
                        else _claude_input(conn, sid, parent, bound, body.strip()))
    conn.execute("UPDATE event_log SET payload=? WHERE rowid=? AND kind='top_input' AND summary=?",
                 (json.dumps(receipt), event, request_id))
    return {"id": request_id, "input": receipt["input"], "agent": agent}


def _message(conn, payload: dict, now: float, request_id=None):
    if payload.keys() - {"replyTo", "binding", "quote", "mode", "waitSince", "aside", *top_message.WRITER} != {"to", "subject", "body"} \
            or any(payload.get(key, True) is not True for key in top_message.WRITER):
        raise ValueError
    recipient, subject, body = (payload[key] for key in ("to", "subject", "body"))
    reply_to, bound, quote = payload.get("replyTo"), payload.get("binding"), payload.get("quote")
    if not all(isinstance(value, str) for value in (recipient, subject, body)) or not isinstance(reply_to, str | None):
        raise ValueError
    if not body.strip() or len(body) > mailbox.BODY_LIMIT or len(subject) > 160 or not 0 < len(recipient) <= 128:
        raise ValueError
    if payload.get("mode", "send") not in ("send", "note") or quote is not None and (not isinstance(quote, str) or not quote):
        raise ValueError
    since = payload.get("waitSince")
    if payload.get("aside", True) is not True or "aside" in payload and since is not None:
        raise ValueError
    if "waitSince" in payload and (type(since) not in (int, float) or not 0 < since < 2**63
                                   or payload.get("mode", "send") != "send" or quote is not None):
        raise ValueError
    if bound is not None and (not isinstance(bound, dict) or bound.keys() - {"question"} != {"task", "epoch"}
                              or type(bound["task"]) is not int or not 0 < bound["task"] < 2**63
                              or bound["epoch"] is not None and type(bound["epoch"]) is not int):
        raise ValueError

    def send(receipt):
        from stoner import top_web_data
        aside = "aside" in payload
        # The agent would take "yes, looks good" for the answer to what it is asking.
        title = subject.strip() or (top_message.not_the_answer() if aside and top_web_data.asking(conn, recipient, now) else None)
        return top_message.send(conn, recipient, body, now, subject=title, reply_to=reply_to, bound=bound, quote=quote,
                                note=payload.get("mode") == "note", receipt=receipt, wait_since=since, aside=aside,
                                prompted="prompted" in payload, sure="sure" in payload)
    return _enqueue(conn, payload, now, request_id, send, bound is not None or since is not None)


def _enqueue(conn, payload, now, request_id, send, pinned):
    # The HTTP server's short cache can be evicted or restarted. Keep the receipt with the message,
    # without copying its contents to the event stream. BEGIN IMMEDIATE serializes competing retries.
    if request_id:
        digest = hashlib.sha256(json.dumps({k: v for k, v in payload.items() if k not in top_message.WRITER}, sort_keys=True).encode()).hexdigest()
        saved = conn.execute("SELECT payload FROM event_log WHERE ts>=? AND kind='top_message' AND source='web' "
                             "AND summary=? ORDER BY ts DESC LIMIT 1", (now - 86400, request_id)).fetchone()
        if saved:
            previous = json.loads(saved[0])
            if previous["digest"] != digest:
                raise Rejected(409, "conflict")
            return previous["id"], False
    try:
        mid, wake = send((request_id, digest) if request_id else None)
    except top_message.PromptClosed:
        raise Rejected(409, "promptClosed") from None
    except top_message.MaybeDecision:
        raise Rejected(409, "maybeDecision") from None
    except top_message.DecideInPrompt:
        raise Rejected(409, "decideInPrompt") from None
    except top_message.StaleTarget:
        if pinned:
            raise Rejected(409, "targetChanged") from None
        raise Rejected(404, "missingRow") from None
    return mid, wake


def _settings_json(conn, payload: dict) -> dict:
    """JSON 편집: 하나라도 틀리면 아무것도 저장 안 함. Rejected.detail 에 문제 키."""
    values, versions = payload["values"], payload["versions"]
    if not isinstance(values, dict) or not isinstance(versions, dict) or values.keys() != versions.keys() or len(values) > 200:
        raise ValueError
    for key, value in values.items():
        if not top_config.editable(key) or key in DISPLAY_SETTINGS or not top_config.shown(conn, key)[1]:
            raise Rejected(400, "readOnlySetting", key[:80])
        if not isinstance(value, str) or not top_config.valid(key, value):
            raise Rejected(400, "invalidSetting", key)
        raw, _ = top_config.current(conn, key)
        if versions[key] != top_config.version(raw):
            raise Rejected(409, "conflict", key)
    for key, value in values.items():
        if value != top_config.current(conn, key)[0]:
            top_config.stage(conn, key, value)
    return {"id": "settings", "saved": sorted(values)}


def _setting(conn, payload: dict) -> dict:
    if payload.keys() == {"values", "versions"}:
        return _settings_json(conn, payload)
    if payload.keys() != {"key", "value", "version"}:
        raise ValueError
    key, value = payload["key"], payload["value"]
    if not isinstance(key, str) or not isinstance(value, str):
        raise ValueError
    if top_config.editable(key) and key not in DISPLAY_SETTINGS:  # report_palette 는 위 '리포트 색상' 줄의 버전으로
        if not top_config.valid(key, value):
            raise ValueError
        raw, _ = top_config.current(conn, key)
        if payload["version"] != top_config.version(raw):
            raise Rejected(409, "conflict")
        if value != raw:
            top_config.stage(conn, key, value)
        return {"id": key, "version": top_config.version(value)}
    if key not in DISPLAY_SETTINGS:
        raise ValueError
    default, choices = DISPLAY_SETTINGS[key]
    if value not in choices:
        raise ValueError
    if payload["version"] != store.get_setting(conn, key, default):
        raise Rejected(409, "conflict")
    store.set_setting(conn, key, value)
    return {"id": "language" if key == "lang" else "palette"}


def _screen_keys(sid: str, payload: dict) -> dict:
    """웹 탭 화면에서 누른 키 (tabscreen). 화면 읽기·키 입력(외부 명령, 몇 초)은 DB 쓰기 잠금 밖에서 하고,
    기록(event_log)·알림만 짧은 트랜잭션으로 남김.
    쓰기 웹 토큰은 같은 계정 작업 세션도 읽을 수 있음 → 확인창 답에 필요한 키(y·n·숫자·방향키·Enter)만, 자유 글 없음.
    dispatcher·보호 중인 세션 탭에는 넣지 않음."""
    from stoner import answered, guard, remote, tabscreen, top_risk, top_web_data
    if payload.keys() - {"waitSince", "confirm", "why"} != {"hash", "key"} or not all(isinstance(payload[k], str) for k in payload.keys() - {"waitSince"}):
        raise ValueError
    if "waitSince" in payload and type(payload["waitSince"]) not in (float, int):
        raise ValueError
    key = payload["key"]
    if not re.fullmatch(r"[0-9a-f]{64}", payload["hash"]) or not tabscreen.valid_key(key):
        raise ValueError
    db = store.db_path().absolute()
    store.refuse_real_db_in_tests(db)
    with closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=0.4)) as conn:
        if conn.execute("PRAGMA user_version").fetchone()[0] != store.SCHEMA_VERSION:
            raise Rejected(503, "schema")
        if conn.execute("SELECT 1 FROM agent_session WHERE session_id = ? AND ended_at IS NULL AND continued_in IS NULL", (sid,)).fetchone() is None:
            raise Rejected(404, "missingRow")
        ids = (sid, store.resolve_session(conn, sid))
        if guard.is_dispatcher(conn, *ids) or any(guard.guarded(conn, i) for i in ids):
            raise Rejected(403, "protectedSession")
        if "waitSince" in payload and not conn.execute(
            "SELECT 1 FROM session_wait WHERE session_id=? AND cleared_at IS NULL "
            "AND reason IN ('permission','question') AND since=?", (sid, payload["waitSince"]),
        ).fetchone():
            raise Rejected(409, "targetChanged")
        result = tabscreen.press(conn, sid, payload["hash"], key, top_risk.given(payload))
        row, prompt = result.pop("row", None), result.pop("prompt", None)
        asked = (top_web_data.command_text if result.pop("recorded", False) else top_web_data.screen_text)(result.pop("asked", ""))
        now = time.time()
        if tried := result.pop("tried", None):  # on record as an answer that did not go in, and the dispatcher hears of it
            with conn:
                conn.execute("INSERT INTO event_log (ts, kind, summary, payload, source) VALUES (?, 'web_screen_key', ?, ?, 'web')",
                             (now, "웹 탭 화면의 답: 전하지 못함", json.dumps({"session": sid, "key": key, "answer": tried, "answered": False,
                                                                    "result": result["result"]}, ensure_ascii=False)))
                answered.announce(conn, sid, "screen", remote._answer_label({"kind": "permission"}, tried), result["result"], now, what=asked, entered=False)
        if not result["sent"]:
            return result
        label = key
        with conn:
            event = conn.execute(
                "INSERT INTO event_log (ts, work_unit_id, kind, summary, payload, source) "
                "VALUES (?, NULL, 'web_screen_key', ?, ?, 'web')",
                (now, f"웹 탭 화면에서 키: {label}", json.dumps({
                    "session": sid, "key": label,
                    # The answer to a prompt that has no record of its own (top_history.given).
                    **({"decision": result["decision"], "answer": result["decision"], "wait": payload.get("waitSince"), "asked": asked[:500],
                        "work": tasks.current(conn, sid)} if "decision" in result and not row else {}),
                    **({"prompt": prompt, "until": now + tabscreen.CLEAR_FOR} if prompt else {}),
                }, ensure_ascii=False))).lastrowid
            if key not in ("up", "down"):  # Keep an audit row for navigation without waking anyone.
                said = remote._answer_label({"kind": "permission"}, result["decision"]) if "decision" in result else label
                answered.announce(conn, sid, "screen", said, result["result"], now,
                                  what=" ".join(filter(None, (row["tool_name"], remote.shown(row)))) if row else asked)
            if row:
                _log_permission(conn, row, result["decision"], {**result, "answered": True}, now, None, tasks.current(conn, sid))
        if result.get("decision") == "n":
            with conn, i18n.using_language(top_web_data.language(conn)):
                _say_why(conn, sid, payload, now, result, tasks.current(conn, sid))
    if prompt:
        _follow(db, event, sid)
    return _woken(result)


def _woken(result: dict) -> dict:
    """After the commit: the message must be there when the agent looks."""
    if sid := result.pop("wake", None):
        adapters.deliver_later(sid)
    return result


def _follow(db, event: int, sid: str) -> None:
    from stoner import tabscreen
    threading.Thread(target=tabscreen.follow, args=(db, event, sid), daemon=True).start()


def _focus(sid: str, payload: dict) -> dict:
    """TUI 의 g 와 같은 세션 탭 이동 (herdr → Orca → cmux). 웹 서버가 도는 이 컴퓨터의 터미널 포커스만 바꾸고 DB 는 쓰지 않음."""
    from stoner import top, top_web_data
    if payload:
        raise ValueError
    with closing(store.connect_readonly(timeout=0.4)) as conn:
        if conn.execute("SELECT 1 FROM agent_session WHERE session_id = ? AND ended_at IS NULL AND continued_in IS NULL",
                        (sid,)).fetchone() is None:
            raise Rejected(404, "missingRow")
        lang = top_web_data.language(conn)
    herdr = adapters.herdr_agents()
    with i18n.using_language(lang):
        return {"message": top.focus_session(sid, herdr, top.session_surface(sid),
                                             None if sid in herdr else top.session_orca(sid))}


def save(path: str, payload: object, *, request_id: str | None = None) -> dict:
    if not isinstance(payload, dict):
        raise ValueError
    dragged, card = "drag" in payload, payload.get("drag")
    if dragged and path not in DROPS:
        raise Rejected(409, "dragRefused")
    payload = {key: value for key, value in payload.items() if key != "drag"}
    keys = re.fullmatch(r"/api/sessions/([A-Za-z0-9_-]{1,128})/keys", path)
    if keys:
        return _screen_keys(keys.group(1), payload)
    focus = re.fullmatch(r"/api/sessions/([A-Za-z0-9_-]{1,128})/focus", path)
    if focus:
        return _focus(focus.group(1), payload)
    session = re.fullmatch(r"/api/sessions/([A-Za-z0-9_-]{1,128})/(answer|review|input)", path)
    dispatch_note = path == "/api/dispatcher/memo"
    if dispatch_note:
        path = "/api/memos"
    match = re.fullmatch(r"/api/(tasks|memos|messages|settings|dispatcher)(?:/([1-9][0-9]{0,18})(/state|/answer)?)?", path)
    board = path == "/api/board/order"
    run = re.fullmatch(r"/api/runs/([0-9a-f]{6})/(deny|approve)", path)
    if not match and not session and not board and not run:
        raise Rejected(404, "missingRow")
    view, row_id, state_route = match.groups() if match else ("sessions", None, None)
    if (view == "tasks" and row_id is None) or (view in ("messages", "settings", "dispatcher") and row_id) or (state_route and view != "tasks"):
        raise Rejected(404, "missingRow")
    ref = int(row_id) if row_id else None
    if run and run[2] == "approve":  # listen 이 판정하고 실행함 (top_approve). DB 쓰기 잠금 밖에서
        from stoner import top_approve, top_web_data
        if payload.keys() != {"sha256"} or not isinstance(payload["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", payload["sha256"]):
            raise ValueError
        with closing(store.connect_readonly(timeout=0.4)) as conn, i18n.using_language(top_web_data.language(conn)):
            asked, said = top_approve.request(run[1], payload["sha256"], "web")
        return {"id": run[1], "asked": asked, "result": said}
    db = store.db_path().absolute()
    store.refuse_real_db_in_tests(db)
    with closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=0.4)) as conn, conn:
        if session and session[2] == "input" and conn.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION:
            from stoner import codextab
            codextab.closed(conn, session[1])  # it reads tabs and processes: remembered here, outside the write lock
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("PRAGMA user_version").fetchone()[0] != store.SCHEMA_VERSION:
            raise Rejected(503, "schema")
        now, resting = time.time(), False
        if run:  # 거부 (top_run)
            from stoner import top_run, top_web_data
            if payload:
                raise ValueError
            with i18n.using_language(top_web_data.language(conn)):
                if not top_run.deny(conn, run[1], now, "web"):
                    raise Rejected(409, "conflict")
                return {"id": run[1], "result": top_run.t("#{id} 거부함 · 등록한 세션에 알림", id=run[1])}
        if board:
            if dragged:
                _dropped(conn, card, now)
            return _board_order(conn, payload)
        if session and session[2] == "input":
            return _input(conn, session[1], payload, now, request_id)
        if session and session[2] == "review":
            from stoner import remote
            if set(payload) != {"since"} or type(payload["since"]) not in (float, int):
                raise ValueError
            if not remote.review_wait(conn, session[1], payload["since"], now):
                raise Rejected(409, "conflict")
            return {"seconds": remote.REVIEW_GRACE}
        answers = session or state_route == "/answer"
        if answers:
            saved = _session_answer(conn, session.group(1), payload, now) if session else _task_answer(conn, ref, payload, now)
        elif view == "tasks":
            saved = _task_state(conn, ref, payload, now) if state_route else _task(conn, ref, payload, now)
        elif dispatch_note:
            from stoner import top_dispatch
            if set(payload) != {"question", "answer", "title", "body"}:
                raise ValueError
            try:
                source = top_dispatch.memo_source(conn, payload["question"], payload["answer"])
            except top_message.StaleTarget:
                raise Rejected(409, "targetChanged") from None
            saved = _memo(conn, None, {"title": payload["title"], "body": payload["body"]}, now, source=source)
        elif view == "memos":
            saved = _memo(conn, ref, payload, now)
        elif view == "dispatcher":
            from stoner import top_dispatch

            def send(receipt):  # not for a message that has arrived before: its card may have left the backlog since
                if dragged:
                    _dropped(conn, card, now)
                return top_dispatch.send(conn, payload, now, receipt)

            saved, wake = _enqueue(conn, payload, now, request_id, send, True)
        elif view == "messages":
            saved, wake = _message(conn, payload, now, request_id)
            # Kept without waking a finished worker (top_message.rests). Read from the message, so that a retry says the same.
            resting = payload.get("mode", "send") == "send" and conn.execute(
                "SELECT priority FROM message WHERE id=?", (saved,)).fetchone()[0] == "normal"
        else:
            return _setting(conn, payload)
    if answers:
        return _woken(saved)
    if view == "dispatcher":
        if wake:
            adapters.deliver_later(payload["target"]["to"])
        return {"id": saved, "topic": payload["topic"] or "d:" + saved}
    if view == "messages" and wake:
        adapters.deliver_later(payload["to"])
    return {"id": str(saved), **({"resting": True} if resting else {})}
