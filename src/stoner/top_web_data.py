"""Read-only projections for the browser. TUI details may contain private records."""
import functools
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from stoner import classify, digest, goals, i18n, incident, lanes, lineage, mailbox, memo, palettes, reply_choices, report, store, tags, tasks, top, top_config, top_docs, top_message, top_run, top_web_write, waittab

t = i18n.translator({
    "내용": "Content", "종류": "Kind", "시각": "Time", "이름": "Name", "값": "Value", "주제": "Topic", "설명": "Description", "문서": "Document", "파일": "File", "목차": "Contents",
    "표시 언어": "Display language", "리포트 색상": "Report palette", "맡은 세션": "Owner",
    "top·report·알림 글의 언어": "Language of top, reports and notices", "report HTML 의 색": "Colors of the HTML report",
    "태그": "Tags", "열림": "Open", "완료": "Done", "승인": "Approval", "제목 없음": "Untitled",
    "대기 설명": "Waiting details", "마지막 활동": "Last activity", "대기 대상 미기록": "Waiting session not recorded",
    "출처": "Source", "상태": "Status", "작업": "Work", "전달 상태": "Delivery status",
    "무작위": "Random", "오늘": "Today", "이번 주": "This week", "메시지": "Messages",
    "제목": "Title", "채널 메모": "Channel memo", "작업 배정": "Assignment", "회신": "Reply",
    "시스템 알림": "System notification", "사용자 메시지": "User message", "세션 메시지": "Session message",
    "Slack 메시지": "Slack message", "Google 문서": "Google document",
    "단계": "Stage", "보낸 시각": "Sent at", "흐름": "Flow", "배정됨": "Assigned", "수락": "Accepted", "진행": "Working",
    "거절": "Declined", "실패": "Failed", "회신 {n}": "replies {n}",
    "맡은 일": "Assigned task", "지금": "Now", "버전": "Version", "환경": "Env", "외 {n}건": "+{n} more",
    "권한": "Permission", "선택": "Choice", "질문": "Question", "답장": "Reply", "확인": "Action",
    "내 답 필요": "Needs you", "진행 중": "Working", "쉬는 중": "Idle", "맡은 일 끝남": "Work finished", "목표 작업자": "Goal worker",
    "정리": "Cleanup", "정리 가능 {n}": "can clean {n}", "확인 필요 {n}": "check {n}", "보호 {n}": "protected {n}",
    "작업 경로": "Worktrees", "티켓": "Ticket",
    "여기서 답할 수 있음": "You can answer here", "맡긴 일 {n}개의 결과를 기다리는 중": "Waiting for the results of {n} agents",
    "보낸 말을 읽기 전": "Has not read your message yet", "백로그": "backlog", "검토·머지 대기": "Review or merge", "움직인 세션": "Sessions seen", "worktree에서 일한 세션": "Sessions that worked in a worktree", "탭에서 답해야 함": "Answer in the tab", "Codex 탭에서 답해야 함": "Answer in the Codex tab",
    "탭에 확인창이 더 있을 수 있음": "the tab may have another prompt",
    "비밀값이 있을 수 있어 명령을 가림": "Command hidden: it may contain a secret",
    "사용자 답 대기": "Waiting for your reply", "할 일 없음": "No task",
    "실행 승인": "Run approval", "실행 승인 대기": "Waiting for run approval",
    "승인 요청 #{id}": "Approval request #{id}",
    "내 액션 필요": "Needs your action", "내 액션": "your action", "해야 할 일 미기록": "Action not recorded", "필요 없으면 탭 닫기": "Close the tab if not needed",
    "PR 열림": "PRs opened", "PR 머지": "PRs merged", "Jira 상태 변경": "Jira status changes",
    "분류": "Class", "무엇이 바뀌었나": "What changed", "관련": "Related", "원래 종류": "Raw kind", "정확한 시각": "Exact time",
    "작업 요청": "Operation request", "실행 요청": "Run request", "묶음 승인": "Batch approval",
    "가드 예외 사용": "Guard exception used", "웹 탭 화면에서 키": "Key from the web tab screen", "웹에서 확인창을 읽음": "Prompt read on the web", "웹 권한 답": "Web permission answer", "웹 질문 답": "Web answer", "메모 완료": "Memo done",
    "메모 완료 해제": "Memo reopened", "Jira 상태 바뀜": "Jira status changed", "PR 새로 열림": "PR opened", "PR 머지됨": "PR merged", "PR 닫힘": "PR closed",
    "PR 상태 바뀜": "PR state changed", "worktree 정리": "Worktree cleaned",
    "웹에서 권한 허용": "Permission allowed on the web", "웹에서 권한 거부": "Permission denied on the web", "전하지 못함": "not delivered", "디스패처 문답 · #{n}": "Dispatcher Q&A · #{n}",
    "요청됨": "requested", "승인 요청 보냄": "approval asked", "승인됨": "approved", "실행 중": "running",
    "끝남": "finished", "성공": "succeeded", "오류": "error", "취소": "canceled", "거부": "denied", "만료": "expired",
    "끊김": "lost", "사용됨": "used",
})


def _when(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _text(value: str | None) -> str:
    return incident.scrub_credentials(value or "")[:4000]


def _question_text(value: str | None) -> str:
    """Workers ask at the end of a report. Keep both ends of a long one, and mark the gap."""
    text = incident.scrub_credentials(value or "").strip()
    return text if len(text) < 4000 else text[:2300] + "\n\n[…]\n\n" + text[-1600:]


def _row(ref, cells, *, tone="", filters=(), facts=(), links=()):
    return {"id": _text(str(ref)), "cells": [_text(v) for v in cells], "tone": tone,
            "filters": [_text(v) for v in filters], "facts": [[k, _text(v)] for k, v in facts],
            "links": [[tab, _text(str(target)), _text(label)] for tab, target, label in links if target]}


_GITHUB_LINK = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/(pull|issues)/([1-9]\d*)/?")
_JIRA_LINK = re.compile(r"(https://[A-Za-z0-9.-]+(?::[0-9]+)?/(?:[A-Za-z0-9._-]+/)*)browse/([A-Z][A-Z0-9_]*-[0-9]+)/?")
_TICKET_KEY = re.compile(r"[A-Z][A-Z0-9_]*-[0-9]+")
_SLACK_MESSAGE = re.compile(r"/archives/([CDG][A-Z0-9]+)/p([0-9]{10,20})/?")
_DOC_LINK = re.compile(r"https://docs\.google\.com/(?:document|spreadsheets|presentation)/d/[A-Za-z0-9_-]+"
                       r"(?:/edit|/view|/preview)?/?")


def _links_in(text):
    return [url.rstrip(".,;!?") for url in re.findall(r"https://[^\s<>()\[\]`\"'|]+", text or "")]


def _resource_link(url, jira_base):
    if not isinstance(url, str):
        return None
    if match := _GITHUB_LINK.fullmatch(url):
        prefix = "PR" if match[1] == "pull" else "Issue"
        return f"{prefix} #{match[2]}", url.rstrip("/")
    if match := _JIRA_LINK.fullmatch(url):
        if match[1] + "browse" == jira_base or urlsplit(match[1]).hostname.endswith(".atlassian.net"):
            return match[2], url.rstrip("/")
    try:
        parts = urlsplit(url)
        document = parts._replace(query="", fragment="").geturl()
        if _DOC_LINK.fullmatch(document):
            return "Google 문서", document.rstrip("/")
        if parts.scheme == "https" and re.fullmatch(r"[a-z0-9-]+\.slack\.com", parts.netloc):
            if match := _SLACK_MESSAGE.fullmatch(parts.path):
                params = parse_qs(parts.query, max_num_fields=12)
                thread = params.get("thread_ts", [""])[0]
                query = urlencode({"thread_ts": thread, "cid": match[1]}) if re.fullmatch(r"[0-9]{10}\.[0-9]{6}", thread) else ""
                return "Slack 메시지", parts._replace(path=parts.path.rstrip("/"), query=query, fragment="").geturl()
    except ValueError:
        return None
    return None


PROMPT_LINKS_VIEW = "_top_web_prompt_links"
TOP_REPLIES_VIEW = "_top_web_local_replies"
TOP_OPERATOR_VIEW = "_top_web_operator_messages"
WORKER_VIEW = "_top_web_worker_messages"
NOTICE_VIEW = "_top_web_answer_notices"
SESSIONS_VIEW = "_top_web_session_messages"


def install_reply_projection(conn):
    """Keep each class of visible text behind a dedicated, redacted projection."""
    conn.create_function("top_web_reply_text", 1, _text, deterministic=True)
    conn.create_function("top_web_question_text", 1, _question_text, deterministic=True)
    conn.execute(f"""
        CREATE TEMP VIEW {TOP_REPLIES_VIEW} AS
        SELECT r.id, top_web_reply_text(r.body) AS text, r.reply_to,
               (SELECT reply_to FROM message WHERE id=r.reply_to) AS root,
               EXISTS(SELECT 1 FROM message_unverified_sender u WHERE u.message_id=r.id) AS unverified
          FROM message r
         WHERE r.kind='reply' AND r.to_type='top' AND r.to_value=r.reply_to
           AND EXISTS (SELECT 1 {top_message.RECEIVED} AND p.id=r.reply_to AND p.to_value=r.sender)
           AND NOT EXISTS (SELECT 1 FROM message_guard g WHERE g.message_id=r.id)
    """)

    # User messages with a Top send receipt only. This narrower view is consumed
    # exclusively by operator-authenticated routes, never by the general lists.
    conn.execute(f"""
        CREATE TEMP VIEW {TOP_OPERATOR_VIEW} AS
        SELECT p.id, p.to_value AS sid, p.rowid AS seq, p.created_at AS time, p.expires_at AS expires,
               top_web_reply_text(p.body) AS text, d.delivered_at AS delivered, d.acked_at AS acked,
               json_extract(e.payload, '$.dispatch') AS context
          FROM event_log e JOIN message p ON p.id=json_extract(e.payload,'$.id') AND p.created_at=e.ts
          LEFT JOIN delivery d ON d.message_id=p.id AND d.session_id=p.to_value AND d.status='delivered'
         WHERE e.kind='top_message' AND e.source IN ('web','top') AND json_valid(e.payload)
           AND p.kind='event' AND p.sender='user' AND p.to_type='session'
           AND COALESCE(json_extract(e.payload,'$.dispatch.to'), p.to_value)=p.to_value
           AND NOT EXISTS (SELECT 1 FROM message_guard g WHERE g.message_id=p.id)
           AND NOT EXISTS (SELECT 1 FROM message_unverified_sender u WHERE u.message_id=p.id)
    """)

    # Only a verified assignment and its worker's replies to the same dispatcher.
    # Public views, the general conversation route and dispatcher summaries never use these bodies.
    conn.execute(f"""
        CREATE TEMP VIEW {WORKER_VIEW} AS
        SELECT m.id, h.to_value AS sid, top_web_reply_text(m.body) AS text, top_web_question_text(m.body) AS question
          FROM message m JOIN message h ON h.id=CASE WHEN m.kind='reply' THEN m.reply_to ELSE m.id END
         WHERE h.kind='handoff' AND h.to_type='session' AND m.to_type='session'
           AND (m.kind='handoff' OR (m.kind='reply' AND m.sender=h.to_value AND m.to_value=h.sender
                AND (m.reply_choices IS NULL OR (json_valid(m.reply_choices) AND json_extract(m.reply_choices,'$.show_on_web')=1))))
           AND (EXISTS (SELECT 1 FROM assignment a WHERE a.handoff_id=h.id AND a.session_id=h.to_value
                        AND a.verified_dispatcher_handoff_id IS NOT NULL)
                OR EXISTS (SELECT 1 FROM task_followup f WHERE f.message_id=h.id))
           AND NOT EXISTS (SELECT 1 FROM message_guard g WHERE g.message_id IN (m.id,h.id))
           AND NOT EXISTS (SELECT 1 FROM message_unverified_sender u WHERE u.message_id IN (m.id,h.id))
    """)

    # What became of an answer to a prompt. Only stoner may send as "stoner" (mailbox.send), and it masks the command.
    from stoner import answered
    subjects = ",".join("'" + name.replace("'", "''") + "'" for name in answered.subjects())
    conn.execute(f"""
        CREATE TEMP VIEW {NOTICE_VIEW} AS
        SELECT m.id, top_web_reply_text(m.body) AS text FROM message m
         WHERE m.sender='stoner' AND m.kind='event' AND m.subject IN ({subjects})
           AND NOT EXISTS (SELECT 1 FROM message_guard g WHERE g.message_id=m.id)
    """)

    # Any other message from one session of this computer to another. Not from a channel or another computer, nor from an
    # unverified sender. For the operator's browser, and only for the one message that is open.
    conn.execute(f"""
        CREATE TEMP VIEW {SESSIONS_VIEW} AS
        SELECT m.id, m.sender, m.to_value AS receiver, top_web_reply_text(m.body) AS text FROM message m
         WHERE m.kind IN ('event','reply') AND m.to_type='session'
           AND (m.reply_choices IS NULL OR (json_valid(m.reply_choices) AND json_extract(m.reply_choices,'$.show_on_web')=1))
           AND EXISTS (SELECT 1 FROM agent_session s WHERE s.session_id=m.sender)
           AND NOT EXISTS (SELECT 1 FROM inbound i WHERE i.message_id=m.id)
           AND NOT EXISTS (SELECT 1 FROM message_guard g WHERE g.message_id=m.id)
           AND NOT EXISTS (SELECT 1 FROM message_unverified_sender u WHERE u.message_id=m.id)
    """)


def install_prompt_link_projection(conn):
    """Project approved request text to resource URLs before returning it to the list code."""
    def project(text):
        links = [link[1] for url in _links_in(text) if (link := _resource_link(url, ""))]
        return json.dumps(links[:20])

    conn.create_function("top_web_resource_urls", 1, project, deterministic=True)
    conn.execute(f"""
        CREATE TEMP VIEW {PROMPT_LINKS_VIEW} AS
            SELECT 'message' AS kind, m.id, top_web_resource_urls(m.body) AS urls
            FROM message m WHERE m.kind = 'handoff' OR EXISTS (
                SELECT 1 FROM inbound i WHERE i.message_id = m.id AND m.sender = 'external:' || i.channel
                AND i.forwarded = 0 AND i.peer = 0 AND i.status = 'routed'
            )
            UNION ALL
            SELECT 'terminal', id, top_web_resource_urls(text) FROM terminal_prompt
    """)


def _task_references(conn, task, tags, jira_base):
    links = {}

    def add(url):
        if link := _resource_link(url, jira_base):
            label, safe_url = link
            links[safe_url] = t(label)

    keys = {tag.upper() for tag in tags if _TICKET_KEY.fullmatch(tag.upper())}
    keys.update(re.findall(r"\b[A-Z][A-Z0-9_]*-[0-9]+\b", task.title))
    # Only resource URLs are copied from the already stored task fields.
    for value in (task.title, task.next_step, task.note):
        for url in _links_in(value):
            add(url)
    records = conn.execute(
        "SELECT ticket_key, refs, id, sender FROM message WHERE id IN (?, ?) "
        "OR (reply_to IN (?, ?) AND sender = ? AND kind = 'reply') ORDER BY created_at DESC LIMIT 20",
        (task.source_id, task.handoff_id, task.source_id, task.handoff_id, task.owner),
    )
    for (urls,) in conn.execute(
        f"SELECT urls FROM temp.{PROMPT_LINKS_VIEW} WHERE kind='message' AND id IN (?, ?)",
        (task.source_id, task.handoff_id),
    ):
        for url in json.loads(urls):
            add(url)
    for key, refs, message_id, sender in records:
        if key:
            keys.add(key)
        try:
            refs = json.loads(refs) if refs else []
        except (TypeError, ValueError):
            continue
        if not isinstance(refs, list):
            continue
        for url in refs[:20]:
            add(url)
        if message_id == task.handoff_id and mailbox.is_dispatcher(conn, sender):
            dispatcher = store.resolve_session(conn, sender)
            for ref in refs[:20]:
                if not isinstance(ref, str) or not ref.startswith("#"):
                    continue
                prompt = conn.execute("SELECT session_id FROM terminal_prompt WHERE id = ?", (ref[1:],)).fetchone()
                if prompt and store.resolve_session(conn, prompt[0]) == dispatcher:
                    (urls,) = conn.execute(
                        f"SELECT urls FROM temp.{PROMPT_LINKS_VIEW} WHERE kind='terminal' AND id=?",
                        (ref[1:],),
                    ).fetchone()
                    for url in json.loads(urls):
                        add(url)

    units = set(keys)
    for uid, key in conn.execute(
        "SELECT w.work_unit_id, u.ticket_key FROM spawned_work s JOIN worktree w ON w.path = s.cwd "
        "JOIN work_unit u ON u.id = w.work_unit_id WHERE s.handoff_id = ?", (task.handoff_id,),
    ):
        units.add(uid)
        if key:
            keys.add(key)
    for key in sorted(keys):
        if jira_base and _TICKET_KEY.fullmatch(key):
            add(f"{jira_base}/{key}")
    if units:
        marks = ", ".join("?" for _ in units)
        for (url,) in conn.execute(
            f"SELECT p.url FROM pull_request p LEFT JOIN work_unit u ON u.id = p.work_unit_id "
            f"WHERE p.work_unit_id IN ({marks}) OR u.ticket_key IN ({marks}) "
            "ORDER BY p.updated_at DESC LIMIT 8", (*units, *units),
        ):
            add(url)
    if task.owner:
        # Include hook-recorded PRs only while this was the session's sole active task.
        for (url,) in conn.execute(
            "SELECT sp.url FROM session_pr sp WHERE sp.session_id = ? AND sp.created_at >= ? "
            "AND (? IS NULL OR sp.created_at <= ?) AND NOT EXISTS ("
            "SELECT 1 FROM task other WHERE other.owner = sp.session_id AND other.id <> ? "
            "AND other.created_at <= sp.created_at AND (other.done_at IS NULL OR other.done_at >= sp.created_at)) "
            "ORDER BY sp.created_at DESC LIMIT 8",
            (task.owner, task.created_at, task.done_at, task.done_at, task.id),
        ):
            add(url)
    pr_urls = [url for url in links if (match := _GITHUB_LINK.fullmatch(url)) and match[1] == "pull"]
    if jira_base and pr_urls:
        marks = ", ".join("?" for _ in pr_urls)
        for (key,) in conn.execute(
            "SELECT DISTINCT COALESCE(u.ticket_key, p.work_unit_id) FROM pull_request p "
            f"LEFT JOIN work_unit u ON u.id = p.work_unit_id WHERE p.url IN ({marks}) ORDER BY 1",
            pr_urls,
        ):
            if _TICKET_KEY.fullmatch(key):
                add(f"{jira_base}/{key}")
    return [[label, url] for url, label in links.items()][:12]


# Marks that change the order of the text around them, or cannot be told from a space or nothing: a command must not look like another one.
_UNSEEN = re.compile("[\x00-\x08\x0b-\x1f\x7f-\xa0\xad\u061c\u115f\u1160\u1680\u180e\u034f\u17b4\u17b5\u180b-\u180d\u180f\u2800\u2000-\u200f\u2028-\u202f\u205f-\u206f\u3000\u3164\ufeff\uffa0\ufff0-\ufffb"
                     "\U0001d173-\U0001d17a\U000e0000-\U000e0fff]"
                     "|(?<![\u2190-\u2bff\U0001f000-\U0001faff])[\ufe00-\ufe0f]")  # after a symbol these only choose the picture


def _seen(text: str | None) -> str:
    return _UNSEEN.sub(lambda m: f"\\u{{{ord(m[0]):04x}}}", text or "")  # as in the channels (remote._shown_parts)


def _ask_fields(kind, tool, summary, options, danger, command, full=None):
    """full: the whole text when summary is only its beginning."""
    if kind == "permission":
        summary, command = _seen(full or summary), _seen(command)
    text = command or summary if danger else summary
    ask = {"kind": kind, "tool": _text(tool), "summary": _text(text),
           "options": [_text(str(option)) for option in (json.loads(options) if options else [])]}
    if danger:
        from stoner import remote
        ask["danger"] = _text(remote.t(danger) if danger != "?" else remote.t("내용 모름"))
        ask["secret"] = danger == remote.SECRET or remote.SECRET in remote.dangers(command or summary or "")  # 보이는 글만
    return ask


def _request(row) -> dict:
    ask = _ask_fields(row["kind"], row["tool_name"], row["summary"], row["options"], row["danger"], row["command"], row["full_summary"])
    if row["kind"] == "permission":
        core, rest, hidden, unsure = _shown(row)
        ask["summary"] = (core if row["danger"] else core + rest)[:4000]
        if hidden:
            ask["masked"] = "runs" if unsure else True  # not all of it can be read here, so one press does not allow it
        from stoner import top_risk
        whole = row if isinstance(row, dict) else dict(row)
        ask.update({"about": top_risk.about_row(whole)} if row["danger"] else top_risk.of_row(whole))
    return ask


def _shown(row) -> tuple[str, str, bool, bool]:
    """What a permission runs, the description after it, and whether something is hidden and may run. The rule of the channels
    (remote, shellmask): only the characters of a secret are hidden. The general rule takes the command behind them away as well."""
    keys = ("kind", "tool_name", "summary", "full_summary", "command", "truncated")
    return _hide(*(row.get(key) if isinstance(row, dict) else row[key] for key in keys))


@functools.lru_cache(maxsize=128)
def _hide(kind, tool, summary, full, command, truncated):
    from stoner import remote
    row = {"kind": kind, "tool_name": tool, "summary": summary, "full_summary": full, "command": command, "truncated": truncated}
    parts = remote.hidden(row)
    core, rest = remote._shown_parts(row)
    return _seen(core), _seen(rest), parts.hidden > 0, parts.unsure


def command_text(text: str) -> str:
    """A command that is on no record (a prompt of Codex), as _shown writes one."""
    return _hide("permission", "Bash", text, text, text, 0)[0] if text else ""


def screen_text(text: str) -> str:
    """A command as a terminal shows it, for the record. A line may break in the middle of a name or a value, where no rule sees a secret. So it is
    also read with its lines joined, and when any reading has something to hide, only the kind of the command is kept."""
    lines = text.split("\n")
    if len(lines) == 1:
        return command_text(text)
    joins = [[""] * (len(lines) - 1), *([("" if i == at else " ") for i in range(len(lines) - 1)] for at in range(len(lines) - 1))]
    if len(lines) <= 12:
        readings = [text, *("".join(part.strip() + mark for part, mark in zip(lines, [*marks, ""])) for marks in joins)]
        from stoner import remote
        if not any(_hide("permission", "Bash", one, one, one, 0)[2] or remote.SECRET in remote.dangers(one) for one in readings):
            return command_text(text)
    from stoner import top_risk
    return " · ".join(filter(None, (t("비밀값이 있을 수 있어 명령을 가림"), top_risk._wrapped(lines, None).get("danger"))))


def unread(row) -> bool:
    """A permission whose end the page cannot show (_text). Nobody can allow it here, because nobody has read it."""
    from stoner import remote
    # _oversize: longer than a hook can leave. Only "…" is shown of it.
    return row["kind"] == "permission" and (bool(row.get("truncated") and not row["full_summary"]) or remote._oversize(row)
                                            or len(_shown(row)[0]) > 4000)


_PENDING = ("(state IN ('sent','forwarded') OR (state IN ('queued','posting') AND mode='hook') "
            "OR (state='done' AND danger IS NOT NULL AND mode IS NULL AND kind='permission')) AND answered_at IS NULL")


def _open_asks(conn, sid, now):
    """One entry per request, never per task. A terminal wait is the fallback when no remote request is open."""
    from stoner import remote
    limit = remote.ttl(conn)
    rows = remote._rows(conn, f"session_id=? AND {_PENDING} AND created_at>=? ORDER BY created_at DESC,rowid DESC",
                        (sid, now - max(limit, remote.QUESTION_TTL)))
    found = []
    for row in rows:
        if now - row["created_at"] > (remote.QUESTION_TTL if row["kind"] == "question" else limit):
            continue
        if row["state"] == "done" and remote._moved_on(conn, row) or row["kind"] == "question" and remote.went_on(conn, sid, row["created_at"]):
            continue
        ask = _request(row)
        if unread(row):
            ask["note"] = "cut"
        else:
            ask["token"] = row["token"]
        if row.get("origin_at") and row["origin_at"] < row["created_at"]:
            ask["reissued"] = {"since": row["origin_at"], "tokens": [old for (old,) in conn.execute(
                "SELECT token FROM remote_ask WHERE session_id = ? AND state = 'reissued' "
                "AND COALESCE(origin_at, created_at) = ? ORDER BY created_at", (sid, row["origin_at"]))]}
        found.append((_request_ref(conn, row), ask, row["created_at"]))
    # 글 질문은 답이 와도 한동안 남음. 그것만 있으면 지금 떠 있는 확인창을 가리지 않게 앞에 둠
    wait = conn.execute("SELECT since, tool_use_id FROM session_wait WHERE session_id=? AND cleared_at IS NULL", (sid,)).fetchone()
    if wait and all(ask["kind"] == "question" and (wait[1] or at < wait[0] - remote.STALE_SLACK) for _, ask, at in found) \
            and (ask := _tab_ask(conn, sid, now)):
        found.insert(0, (ask.pop("ref", None) or f"tab:{sid}:{wait[0]}", ask, wait[0]))
    return found


def _request_ref(conn, row) -> str:
    """The page keeps a request open by this name, so it must not change while the prompt stays open: a prompt that is sent to a channel,
    or whose channel button expires, is still the same request. A reissued button keeps the name of the first one, and so does the prompt
    that opens when the hook of a worker stops waiting for an answer (hookdecide).
    A non-secret row identifier also works in read-only mode. Never put a decision token in an URL."""
    ref, = conn.execute("SELECT MIN(rowid) FROM remote_ask WHERE token=? OR session_id=? AND state='reissued' AND ? IS NOT NULL "
                        "AND COALESCE(origin_at, created_at)=?", (row["token"], row["session_id"], row["origin_at"], row["origin_at"])).fetchone()
    if row["wait_key"] and row["mode"] is None:
        from stoner import hookdecide
        asked = row["origin_at"] or row["created_at"]
        waited, = conn.execute("SELECT MAX(rowid) FROM remote_ask WHERE session_id=? AND wait_key=? AND mode='hook' AND state='timeout' "
                               "AND created_at BETWEEN ? AND ?", (row["session_id"], row["wait_key"],
                                                                  asked - hookdecide.wait_seconds(conn) - 30, asked)).fetchone()
        ref = waited or ref
    return f"request:{ref}"


def _first_ask(conn, row, sid, now):
    entries = _open_asks(conn, sid, now)
    if entries:
        row["pending"] = len(entries)
        row["requestRef"] = entries[0][0]
        return entries[0][1]
    return None


def _open_record(conn, session_id, reason, since, key) -> tuple[dict | None, bool]:
    """지금 열려 있는 창의 기록과, 같은 대기에 다른 창이 더 있을 수 있는지. 어느 것인지 모르면 (None, …).
    다른 창의 명령을 보이거나 허용하면 안 됨: 대기에 키(도구·입력)가 있으면 상태와 관계없이 그 키의 최근 기록만,
    없으면 처리되지 않은 기록이 하나일 때만. 병렬 도구가 띄운 창은 화면에 앞의 것이 있을 수 있음."""
    from stoner import remote
    base = "session_id = ? AND state <> 'reissued' AND kind IN ('permission', 'choice') AND "
    here = [row for row in remote._rows(conn, base + "created_at >= ? ORDER BY created_at DESC, rowid DESC",
                                        (session_id, (since or 0) - remote.STALE_SLACK))
            if row["answered_at"] is None and row["closed_at"] is None and row["state"] != "stale" and (row["state"] != "done" or row["danger"])]
    if key:
        same = remote._rows(conn, base + "wait_key = ? ORDER BY created_at DESC, rowid DESC LIMIT 1", (session_id, key))
        same = same or [row for row in here if row["wait_key"] is None][:1]
        others = any(row["wait_key"] != same[0]["wait_key"] for row in here) if same else bool(here)
    else:
        same, others = here[:1], len(here) > 1
    row = same[0] if same and (key or not others) else None
    if row and (row["mode"] not in (None, "hook") or row["answered_at"] is not None
                or not key and row["kind"] != ("permission" if reason == "permission" else "choice")
                or row["kind"] == "permission" and remote._moved_on(conn, row)):
        row = None
    return row, others


def _codex_asks(conn, session_id, since) -> dict:
    """What a prompt of Codex runs, by its hook, for the list and the card. The panel reads the screen itself before it answers.
    Nothing for a patch or a tool, or when more than one is open: which of them is on the screen is not known here."""
    from stoner import remote, top_risk
    rows = conn.execute("SELECT c.command, s.start_cwd, c.tool_key = w.tool_use_id FROM codex_pending_command c JOIN agent_session s USING (session_id) "
                        "JOIN session_wait w USING (session_id) WHERE c.session_id = ? AND c.created_at >= ? LIMIT 2", (session_id, since or 0)).fetchall()
    if len(rows) != 1 or not rows[0][2] or remote._oversize({"command": rows[0][0]}):
        return {}
    command, cwd, _ = rows[0]
    shown, _, hidden, unsure = _hide("permission", "Bash", command, command, command, 0)
    return {"summary": shown[:4000], "secret": remote.SECRET in remote.dangers(command), **top_risk.of_command("Bash", command, cwd),
            **({"masked": "runs" if unsure else True} if hidden else {})}


def _tab_ask(conn, session_id, now):
    """채널로 보내지 않은 확인창 (열린 권한·보기 대기). Claude 확인창은 PermissionRequest 때 remote_ask 에 recorded 로
    남고 Notification 이 채널 세션일 때만 queued→sent 로 넘어감 → 컴퓨터에서 연 탭의 창은 recorded 에 머묾.
    권한은 웹에서도 같은 _answer(화면에 같은 창이 보일 때만 키 입력) 로 답할 수 있어 token 을 붙임.
    보기 고르기는 _answer 가 보낸(sent) 질문만 받아서 내용만 보이고 탭에서 답하게 함 (note=tab).
    Codex 확인창은 remote_ask 에 내용이 남지 않고 화면 키로만 답함 (note=codex)."""
    from stoner import remote
    wait = conn.execute(
        "SELECT w.reason, w.since, w.tool_use_id, s.agent FROM session_wait w "
        "LEFT JOIN agent_session s ON s.session_id = w.session_id WHERE w.session_id = ? AND w.cleared_at IS NULL",
        (session_id,),
    ).fetchone()
    if not wait or wait[0] not in ("permission", "question"):
        return None  # 턴 끝 질문(ask-text·ask-reply)은 할 일 회신 보기·메시지로 답함
    if waittab.answered(conn, session_id):
        return None
    reason, since, tool_key, agent = wait
    blank = {"kind": "permission" if reason == "permission" else "choice", "tool": "", "summary": "", "options": []}
    if agent == "codex":
        return {**blank, "tool": "Codex", "note": "codex", **(_codex_asks(conn, session_id, since) if reason == "permission" else {})}
    row, others = _open_record(conn, session_id, reason, since, tool_key)
    if not row:
        return {**blank, "note": "tab"}
    ask = _request(row)
    note = "cut" if unread(row) else "tabMany" if others else "tab"
    # 화면 확인(remote._shows)이 그 창을 가려낼 수 있을 때만 웹 답: 같은 대기에 기록된 창이 하나이고 Bash 명령·파일 이름이
    # 있는 도구. 그 밖의 도구(MCP·WebFetch 등)는 확인 창 문구만 보므로 다른 창에 y 가 들어갈 수 있음 → 탭에서
    screenable = row["tool_name"] in ("Bash", *remote.SAFE_EDIT_TOOLS, "Read") and (row["summary"] or "").strip()
    # 채널 버튼이 만료돼도 창은 떠 있음 → 그대로 답함 (remote.lasting). 채널로 보낸 적이 없는 보기 질문은 _answer 가 안 받음
    open_states = ("recorded", "expired", "sent", "forwarded", "done") if row["kind"] == "permission" else ("expired", "sent")
    if note != "cut" and remote.lasting(row) and row["state"] in open_states and not others and (screenable or row["kind"] == "choice"):
        ask["token"] = row["token"]
    else:
        ask["note"] = note
    ask["ref"] = _request_ref(conn, row)
    return ask


def _own_action(r) -> bool:
    """세션이 묻는 것 없이 손으로 둔 대기: 답할 창이 없고 사용자가 직접 할 일."""
    return r.shown_state == "waiting-user" and not r.wait_reason and not (r.choices or {}).get("options")


def own_actions(conn, now, opened=None) -> list:
    """내 답 필요에는 있지만 내 응답에는 없는 할 일. opened: 이미 읽은 열린 할 일 (tasks.board)."""
    if opened is None:
        opened, _ = tasks.board(conn, now, include_reply=False)
    return [r for r in opened if _own_action(r) and not (r.task.owner and _open_asks(conn, r.task.owner, now))]


def _answered(conn, now) -> list[dict]:
    """방금 답한 일이 어디까지 갔는지 (내 응답 화면). 읽기 전용 화면에도 가는 자료라 답과 회신의 본문은 넣지 않음."""
    from stoner import answers
    found = []
    for answer in answers.recent(conn, now)[:3]:  # 답할 질문이 아래로 밀리지 않게
        title, role = conn.execute("SELECT title, (SELECT role FROM session_role WHERE session_id = s.session_id ORDER BY role LIMIT 1) "
                                   "FROM agent_session s WHERE session_id = ?", (answer.session,)).fetchone()
        task = answer.task and tasks.get(conn, answer.task)
        item = {"id": answer.id, "title": _text(" ".join(task.title.split()) if task else top.session_name(title, role) or answer.session[:8]),
                "task": str(answer.task) if task else None, "session": answer.session, "sentAt": answer.sent, "stage": answer.stage}
        if answer.stopped:
            item["stopped"] = tasks._dur(answer.stopped)
        found.append(item)
    return found


def _decided(conn, now) -> list[dict]:
    """방금 허용·거부한 권한이 어떻게 됐는지 (내 응답). 글로 한 답(_answered)처럼 이어서 보임. 명령은 top_history.with_said 가 연결된 브라우저에만."""
    from stoner import answers
    found, seen = [], set()
    for ts, event, token, work, codex, decision, wait in conn.execute(
            "SELECT ts, id, json_extract(payload, '$.token'), json_extract(payload, '$.work'), json_extract(payload, '$.session'), "
            "json_extract(payload, '$.decision'), json_extract(payload, '$.wait') FROM event_log WHERE ts > ? AND source = 'web' "
            "AND ((kind = 'web_approval' AND json_extract(payload, '$.answered')) OR (kind = 'web_screen_key' AND json_extract(payload, '$.decision') IN ('y','n'))) "
            "ORDER BY ts DESC LIMIT 20", (now - answers.SHOWN - answers.FOLLOW,)):
        if decision:  # Codex 확인창은 화면 키로 답해 remote_ask 가 없음. 그 대기가 풀렸으면 끝난 것
            row = conn.execute(
                "SELECT ?, s.session_id, ?, CASE WHEN EXISTS (SELECT 1 FROM session_wait w WHERE w.session_id = s.session_id AND w.cleared_at IS NULL "
                "AND w.reason = 'permission' AND w.since = ?) THEN NULL ELSE ? END, s.title, s.last_seen_at, s.ended_at FROM agent_session s "
                "WHERE s.session_id = ?", (f"key-{event}", decision, wait, ts, codex)).fetchone()
            held = conn.execute("SELECT id FROM task WHERE owner = ? AND done_at IS NULL", (codex,)).fetchall()
            work = held[0][0] if len(held) == 1 else None
        else:
            row = conn.execute("SELECT a.rowid, a.session_id, a.answer, a.closed_at, s.title, s.last_seen_at, s.ended_at FROM remote_ask a "
                               "JOIN agent_session s USING (session_id) WHERE a.token = ? AND a.state = 'done' AND a.answered_at IS NOT NULL", (token,)).fetchone()
        if not row or row[1] in seen:  # 같은 세션은 마지막 결정만
            continue
        ref, sid, answer, closed, name, active, ended = row
        seen.add(sid)
        if now - max(ts, closed or 0) > answers.SHOWN:
            continue
        going = lanes.view_state(conn, sid, now) == lanes.RUNNING
        # 거부는 Esc 라 작업자가 그 자리에서 멈춤. 그 뒤 활동이 있으면 다른 길로 이어 간 것
        moved = closed is not None and going if answer == "y" else going and (active or 0) > ts + 2
        task = work and tasks.get(conn, work)
        found.append({"id": f"request:{ref}", "title": _text(" ".join(task.title.split()) if task else name or sid[:8]), "task": str(work) if task else None,
                      "session": sid, "sentAt": ts, "stage": "ended" if ended else "working" if moved else "done" if closed else "read", "decision": answer})
        if len(found) == 3:
            break
    return found


def _just_answered(conn, now) -> list[dict]:
    return sorted(_answered(conn, now) + _decided(conn, now), key=lambda item: -item["sentAt"])[:4]


def _task_row(conn, r, now, jira_base, writable):
    task = r.task
    status = tasks.t(tasks.LABELS[r.shown_state])
    owner = r.owner_title or (task.owner or "")[:8]
    # One line under the title that says why this row needs a look.
    reasons = []
    if r.wait_reason:
        reasons.append(tasks.t("{reason} 대기 {when}", reason=tasks.t(tasks.WAIT_LABEL.get(r.wait_reason, r.wait_reason)),
                               when=tasks._dur(now - (r.wait_since or now))))
    if r.choices:
        reasons.append(r.choices.get("question") or reply_choices.heading())
    if answered := tasks.answer_label(r, now):
        reasons.append(answered)
    mine = _own_action(r) and r.wait_since  # 사용자가 할 일은 소식이 없는 것이 아니라 사용자를 기다린 것
    if not mine and (why := tasks.quiet_label(r, now)) and not (answered and r.quiet_since is None):
        reasons.append(why)
    active_at = r.active_at or task.updated_at
    if mine:  # 맡은 세션이 바빠도 얼마나 미뤄졌는지 보이게
        reasons.append(("⚠ " if r.quiet_since is not None else "") + tasks.t("{reason} 대기 {when}", reason=t("내 액션"), when=tasks._dur(now - r.wait_since)))
    if r.owner_ended and task.state == "waiting-user" and task.next_step:  # 탭이 닫혀도 사용자가 할 일은 남음
        reasons.append(_text(task.next_step))
    facts = [(t("시각"), _when(task.created_at)), (t("마지막 활동"), _when(active_at)), (t("태그"), tasks._tag_label(r))]
    if r.choices:
        facts.insert(0, (reply_choices.heading(), reply_choices.display(r.choices)))
    row = _row(task.id, [status, f"#{task.id}", task.title, owner, report.ago(active_at, now)],
               tone=top.TASK_ROLE.get(r.shown_state, "muted"), filters=[f"#{tag}" for tag in r.tags],
               facts=facts, links=[("sessions", task.owner, owner)])
    row.update(state=r.shown_state, references=_task_references(conn, task, r.tags, jira_base),
               reason=_text(" · ".join(reasons)), quiet=r.quiet_since is not None)
    if r.shown_state == tasks.IDLE and not mine and why and _text(why) in row["reason"]:
        row["halted"] = _text(why)  # for top_board.agree
    if answered:
        # An agent that read the answer and stands still has stopped again
        row["answered"] = "late" if answered.startswith("⚠") else "read" if r.answer.stage == "read" else "ok"
    if r.choices:
        _choice_hints(row, r.choices)
    if r.shown_state == "waiting-session":
        row["waitingNote"] = _text(task.next_step)
        row["facts"].append([t("대기 설명"), row["waitingNote"] or t("대기 대상 미기록")])
    ask = _first_ask(conn, row, task.owner, now) if task.owner and task.state in tasks.OPEN_STATES and not r.owner_ended else None
    if not ask and _own_action(r):
        # 세션 대기·질문 없이 손으로 둔 대기 (task set --state waiting-user): 답할 질문이 없어 '해야 할 일'(next)을 보임
        row["cells"][0] = t("내 액션 필요")
        ask = {"kind": "action", "tool": "", "summary": _text(task.next_step), "options": [],
               "note": "action" if task.next_step else "actionMissing"}
    elif not ask and r.wait_reason == tasks.RUN_WAIT:
        rid = next((request[1] for request in _run_requests(conn, now) if request[2] == task.owner), "")
        ask = {"kind": "run", "tool": "", "summary": t("승인 요청 #{id}", id=rid), "options": [], "note": "run"}
    elif not ask and r.shown_state == "waiting-user":
        # 확인창이 아니라 회신 질문: 회신 보기가 있으면 버튼(그 보기로 맡은 세션에 회신), 없으면 '사용자 답 대기'
        choices = r.choices or {}
        ask = {"kind": "reply", "tool": "", "summary": "", "note": "reply",
               "options": [_text(option["label"]) for option in choices.get("options", [])]}
    if ask:
        _attach_ask(row, ask, writable, task.owner)
    if writable:
        row["edit"] = {"version": r.tags}
        row["stateEdit"] = {"version": task.updated_at, "state": task.state}
        if task.state == "waiting-session":
            row["stateEdit"]["waitingNote"] = _text(task.next_step)
        # What was done stands in its conversation, which stays there to read: of a finished task, and of one whose agent ended.
        from stoner import guard
        readable = task.owner and task.handoff_id and not guard.guarded(conn, task.owner) and not mailbox.is_dispatcher(conn, task.owner)
        past = {}
        if readable and (task.state in tasks.DONE_STATES or not top_message.live(conn, task.owner)):
            from stoner import top_history
            span = top_history.work_span(conn, task.owner, task.id)
            past = {"past": {"session": task.owner, "task": task.id, **({"mixed": True} if span and span[2] else {})}}
        # 맡은 세션에 메시지 (원 handoff 에 이어서). 세션이 없거나 끝났으면 버튼을 끄고 이유를 보임
        if task.state in tasks.DONE_STATES:
            row["message"] = {"reason": "taskEnded", **past}
        elif task.owner and top_message.live(conn, task.owner):
            row["message"] = {"to": task.owner, "replyTo": task.handoff_id}
            row["binding"] = top_message.binding(conn, task)
            row["canNote"] = not mailbox.is_dispatcher(conn, task.owner)
            if not ask and can_input(conn, task.owner, now):
                row["input"] = f"/api/sessions/{task.owner}/input"
        else:
            row["message"] = {"reason": "ownerEnded" if task.owner else "noOwner", **past}
    return row


ASK_NOTES = {"tab": "탭에서 답해야 함", "tabMany": "탭에서 답해야 함", "codex": "Codex 탭에서 답해야 함", "reply": "사용자 답 대기",
             "actionMissing": "해야 할 일 미기록", "run": "실행 승인 대기"}


def _attach_ask(row, ask, writable, sid=None):
    """sid: 그 확인창을 띄운 세션. 쓰기 모드면 탭 화면을 그대로 보고 키를 넣는 길을 붙임 (tabscreen — 기록이 없거나
    여러 개인 창, Codex·MCP·여러 보기 질문도 화면으로 답함)."""
    if writable and sid and ask["kind"] not in ("action", "reply", "run"):
        ask["screen"] = f"/api/sessions/{sid}/screen"
        ask["keys"] = f"/api/sessions/{sid}/keys"
    row["ask"] = ask  # 제목 아래 이유 줄에도 무엇을 확인해야 하는지 (내용이 없으면 어디서 답하는지)
    if not writable:
        ask.pop("token", None)
        ask.pop("reissued", None)
    # 가림 규칙이 못 잡는 비밀값 모양이 있어, 그 명령은 답하는 창에만 보이고 목록과 답할 수 없는 화면에는 넣지 않음
    secret = ask.pop("secret", False)
    masked = t("비밀값이 있을 수 있어 명령을 가림")
    if secret and not ask.get("token"):
        ask["summary"] = masked
    elif secret:
        ask["listed"] = masked  # 보드 카드처럼 답하는 창이 아닌 곳에 명령 대신 보일 말
    said = masked if secret else ask["summary"][:100]
    note = ask.get("note")
    # 회신 대기는 이유 줄에 이미 대기·질문이 있으면 그대로 (없을 때만 '사용자 답 대기')
    if not said and note in ASK_NOTES and (note != "reply" or not row["reason"]):
        said = t("여기서 답할 수 있음") if writable and note == "codex" else t(ASK_NOTES[note])
    if note == "tabMany":
        said = " · ".join(filter(None, (said, t("탭에 확인창이 더 있을 수 있음"))))
    if ask.get("danger"):
        said = " · ".join(filter(None, (top.t("⚠ 위험 확인 ({name})", name=ask["danger"]), said)))
    row["reason"] = _text(" · ".join(filter(None, (row["reason"], said))))


def unanswerable(data):
    """운영자 키가 없는 브라우저에 보낼 사본: 확인창에 답할 수단과 탭 화면, 답하는 창에만 보이던 명령(비밀값이 있을 수 있음)을 뺌."""
    if isinstance(data, list):
        return [unanswerable(item) for item in data]
    if not isinstance(data, dict):
        return data
    data = {key: unanswerable(value) for key, value in data.items()}
    data.pop("input", None)
    ask = data.get("ask")
    if isinstance(ask, dict) and ask.keys() & {"token", "keys", "screen"}:
        data["ask"] = {**{k: v for k, v in ask.items() if k not in ("token", "keys", "screen", "reissued", "listed")},
                       "summary": ask.get("listed", ask["summary"]), "note": "connect"}
    elif isinstance(ask, dict) and "run" in ask:
        data["ask"] = {k: v for k, v in ask.items() if k != "run"}
    return data


def _taskless_waits(conn, now, writable):
    """열린 할 일이 없는 살아 있는 세션의 확인창 (권한·보기 대기). 할 일 목록에서 빠지면 어디에도 '내 답 필요' 로
    안 보여서 따로 줄을 만듦. 웹 답은 /api/sessions/<id>/answer (ask.path)."""
    found = []
    for sid, title, since, reason, agent, pid in conn.execute(
        "SELECT s.session_id, s.title, w.since, w.reason, s.agent, s.pid FROM session_wait w "
        "JOIN agent_session s ON s.session_id = w.session_id WHERE w.cleared_at IS NULL "
        "AND w.reason IN ('permission', 'question') AND s.ended_at IS NULL AND s.continued_in IS NULL "
        "ORDER BY w.since DESC, w.session_id",
    ):
        if agent != "codex" and pid and not store._alive(pid):  # tasks._view_row 과 같은 종료 판정
            continue
        if tasks.has_open_for_session(conn, sid) or waittab.answered(conn, sid):
            continue
        name = title or sid[:8]
        status = tasks.t(tasks.LABELS["waiting-user"])
        wait = tasks.t("{reason} 대기 {when}", reason=tasks.t(tasks.WAIT_LABEL.get(reason, reason)),
                       when=tasks._dur(now - (since or now)))
        row = _row(f"session:{sid}", [status, "", name, name, report.ago(since or now, now)], tone="warn",
                   facts=[(t("시각"), _when(since or now))], links=[("sessions", sid, name)])
        row.update(state="waiting-user", references=[], quiet=False,
                   reason=_text(" · ".join((t("할 일 없음"), wait, t("필요 없으면 탭 닫기")))))
        ask = _first_ask(conn, row, sid, now)
        if ask:
            ask["path"] = f"/api/sessions/{sid}/answer"
            _attach_ask(row, ask, writable, sid)
        if writable:
            _session_target(conn, row, sid, [])
        found.append(row)
    return found


def _tasks(conn, now, _root, *, writable=False):
    opened, recent = tasks.board(conn, now, include_reply=False, recent=None)
    jira_base = (os.environ.get("STONER_JIRA_URL") or store.get_setting(conn, "jira_url", "")).rstrip("/")
    return [top.t(s) for s in ("상태", "번호", "제목", "맡은 세션", "마지막")], (
        _taskless_waits(conn, now, writable) + [_task_row(conn, row, now, jira_base, writable) for row in (opened + recent)[:100]]
    )


def _related_urls(urls, keys, jira_base):
    candidates = [f"{jira_base}/{key}" for key in keys if key and jira_base and _TICKET_KEY.fullmatch(key)]
    links = dict.fromkeys(link for url in (*candidates, *urls) if (link := _resource_link(url, jira_base)))
    return [[t(label), href] for label, href in links]


SESSION_COLUMNS = ("ID", "에이전트", "제목", "맡은 일", "지금", "마지막", "worktree")


def _session_columns():
    return [top.t(name) if name in ("ID", "에이전트", "제목", "마지막", "worktree") else t(name) for name in SESSION_COLUMNS]


def _session_now(conn, sid, now):
    """What the session is doing right now: (label, tone, open tasks). A pending wait means the user must act."""
    wait = conn.execute(
        "SELECT reason, since FROM session_wait WHERE session_id = ? AND cleared_at IS NULL ORDER BY since DESC LIMIT 1", (sid,),
    ).fetchone()
    marks = ", ".join("?" for _ in tasks.OPEN_STATES)
    open_tasks = conn.execute(
        f"SELECT id, title FROM task WHERE owner = ? AND state IN ({marks}) ORDER BY updated_at DESC, id DESC",
        (sid, *tasks.OPEN_STATES),
    ).fetchall()
    if wait and (answer := waittab.answered(conn, sid)):
        return (t("쉬는 중"), "", open_tasks) if answer["refused"] else (t("진행 중"), "ok", open_tasks)
    if wait:
        reason, since = wait
        detail = tasks.t("{reason} 대기 {when}", reason=tasks.t(tasks.WAIT_LABEL.get(reason, reason)),
                         when=tasks._dur(now - (since or now)))
        if not open_tasks and reason in ("permission", "question"):  # 할 일 목록에 안 보이는 확인창
            detail = f"{t('할 일 없음')} · {detail}"
        return detail, "warn", open_tasks
    lane = lanes.view_state(conn, sid, now)
    label, tone = {lanes.RUNNING: ("진행 중", "ok"), lanes.IDLE: ("쉬는 중", ""), lanes.DONE: ("맡은 일 끝남", "")}.get(lane, ("", ""))
    return t(label) if label else "", tone, open_tasks


def _session_target(conn, row, sid, owned):
    """Keep a task draft across tabs only when the session has one unambiguous open task."""
    row["message"] = {"to": sid}
    row["canNote"] = not mailbox.is_dispatcher(conn, sid)
    if len(owned) == 1 and (task := tasks.get(conn, owned[0][0])) and task.owner == sid:
        row["message"]["replyTo"] = task.handoff_id
        row["binding"] = top_message.binding(conn, task)


def _session_row(conn, sid, cells, jira_base, unit_tags, visible_work=None, now=None, *, writable=False):
    """cells arrive in the terminal order (ID, agent, title, version, env, last, worktree)."""
    title, role = conn.execute(
        "SELECT title, (SELECT role FROM session_role WHERE session_id = s.session_id ORDER BY role LIMIT 1) "
        "FROM agent_session s WHERE session_id = ?", (sid,),
    ).fetchone()
    version, env = cells[3], cells[4]
    now = now if now is not None else datetime.now().timestamp()
    state, tone, open_tasks = _session_now(conn, sid, now)
    assigned = f"#{open_tasks[0][0]} {open_tasks[0][1]}" if open_tasks else ""
    if len(open_tasks) > 1:
        assigned += " · " + t("외 {n}건", n=len(open_tasks) - 1)
    cells = [cells[0], cells[1], title or sid[:8], assigned, state, cells[5], ""]
    names, related = set(), {}
    paths = {"worked": [], "looked": []}
    home = str(Path.home()) + "/"
    for path, repo, uid, key, is_base, worked in conn.execute(
        "SELECT sw.worktree_path, w.repo, w.work_unit_id, u.ticket_key, w.is_base, sw.worked_at "
        "FROM session_worktree sw LEFT JOIN worktree w ON w.path = sw.worktree_path "
        "LEFT JOIN work_unit u ON u.id = w.work_unit_id WHERE sw.session_id = ? "
        "ORDER BY sw.worked_at IS NULL, COALESCE(sw.worked_at, sw.last_seen_at) DESC, sw.worktree_path", (sid,),
    ):
        short = "~/" + path.removeprefix(home) if path.startswith(home) else path
        paths["worked" if worked is not None else "looked"].append([_text(repo), _text(short)])
        if worked is not None and uid:
            related[uid] = key
            if not is_base:
                names.update(unit_tags.get(uid, ()))
    prs = [url for (url,) in conn.execute(
        "SELECT url FROM session_pr WHERE session_id = ? ORDER BY created_at DESC LIMIT 8", (sid,),
    )]
    references = _related_urls(prs, list(dict.fromkeys(related.values()))[:8], jira_base)
    linked_keys = {label for label, _ in references}
    links = []
    for uid, key in related.items():
        label = key or uid
        if label not in linked_keys and (visible_work is None or uid in visible_work):
            linked_keys.add(label)
            links.append(("work", uid, label))
    links = [("tasks", task_id, f"#{task_id} {task_title}") for task_id, task_title in open_tasks] + links
    status = t("내 답 필요") if tone == "warn" else state
    row = _row(sid, cells, tone=tone, filters=tuple(filter(None, (cells[1], status))), links=links,
               facts=[(t("버전"), version), (t("환경"), env)])
    row["references"] = references
    row["session"] = {
        "role": _text(role),
        "tags": [[_text(name), tags.is_auto(conn, name)] for name in sorted(names)],
        "worktrees": paths,
    }
    if paths["worked"]:
        representative = paths["worked"][0][1].rstrip("/").rsplit("/", 1)[-1]
        row["worktree"] = {"name": representative, "more": len(paths["worked"]) - 1}
    if top_message.live(conn, sid):
        if writable:
            _session_target(conn, row, sid, open_tasks)
        row["reason"] = ""
        ask = _first_ask(conn, row, sid, now)
        if ask:
            ask["path"] = f"/api/sessions/{sid}/answer"
            _attach_ask(row, ask, writable, sid)
            row["tone"] = "warn"
            if t("내 답 필요") not in row["filters"]:
                row["filters"].append(t("내 답 필요"))
                row["cells"][4] = t("내 답 필요")
        elif tone == "warn":
            _attach_reply(conn, row, sid, open_tasks, now, writable)
        elif writable and row.get("binding") and can_input(conn, sid, now):
            row["input"] = f"/api/sessions/{sid}/input"
    elif writable:
        row["message"] = {"reason": "ownerEnded"}
    return row, related


def _choice_hints(row, choices):
    row["question"] = _text(choices.get("question"))
    row["hints"] = [{"recommended": bool(option.get("recommended")), "impact": _text(option.get("impact"))}
                    for option in choices.get("options", [])]


def _attach_reply(conn, row, sid, owned, now, writable):
    """A free-text question can be shown by reference. Only explicitly shared choices have public text."""
    wait = conn.execute("SELECT reason,reply_id FROM session_wait WHERE session_id=? AND cleared_at IS NULL", (sid,)).fetchone()
    if not wait or wait[0] not in lanes.ASK_REASONS:
        return
    choices = {}
    found = None
    if wait[1]:
        # The question can belong to an older task. Resolve its actual handoff before looking up choices.
        candidates = conn.execute(
            "SELECT t.id FROM task t JOIN message m ON m.reply_to=t.handoff_id "
            "WHERE t.owner=? AND m.sender=? AND m.id=? AND m.kind='reply'", (sid, sid, wait[1]),
        )
        ids = {tid for tid, in candidates}
        owned = [entry for entry in owned if entry[0] in ids]
    for task_id, _ in owned:
        item = tasks.detail(conn, task_id, now, include_reply=False)
        if item and (not wait[1] or top_message.binding(conn, item.task).get("question") == wait[1]):
            if writable and wait[1]:
                _session_target(conn, row, sid, [(task_id, item.task.title)])
            # Several open tasks and no recorded question: the first one is only a guess.
            found = (task_id, item.task.title) if wait[1] or len(owned) == 1 else None
            choices = item.choices or {}
            break
    if choices:
        _choice_hints(row, choices)
        row["facts"].insert(0, [reply_choices.heading(), _text(reply_choices.display(choices))])
    _attach_ask(row, {"kind": "reply", "tool": "", "summary": _text(choices.get("question")), "note": "reply",
                      "options": [_text(option["label"]) for option in choices.get("options", [])]}, writable, sid)
    return found


_DECISION_HEADING = re.compile(
    r"(?:결정|확인)(?:해 ?주실|할|이 필요한) (?:것|사항)|결정 (?:요청|필요)|질문"
    r"|decisions? (?:needed|required)|decisions|questions(?: for you)?"
)


def decision_heading(line: str) -> bool:
    return bool(_DECISION_HEADING.fullmatch(" ".join(line.strip("#* _:：").casefold().split())))


def _decisions(summary: str) -> list[str]:
    """Lift only an explicit, complete numbered section at the end of already screened text."""
    if len(summary) >= 4000 or summary.rstrip().endswith("…"):
        return []
    lines = [line.strip() for line in summary.splitlines() if line.strip()]
    items = []
    for line in reversed(lines):
        item = re.fullmatch(r"([1-9][0-9]?)[.)]\s+(.+)", line)
        if item:
            items.append((int(item[1]), item[2]))
            continue
        if decision_heading(line):
            items.reverse()
            if all(number == i for i, (number, _) in enumerate(items, 1)):
                return [text for _, text in items]
        break
    return []


def questions(text: str) -> list[str]:
    """The questions that stand line by line at the end of a text, when there are several. One answer goes to all of them, so a place that
    shows only the first would leave the others unanswered."""
    if len(text) >= 4000 or text.rstrip().endswith("…"):
        return []
    lines = [" ".join(line.strip("#*_ ").split()) for line in text.splitlines()]
    end = max((i for i, line in enumerate(lines) if lanes.QUESTION_END.search(line)), default=-1)
    found = []
    for line in reversed(lines[:end + 1]):
        if line and not lanes.QUESTION_END.search(line):
            break
        if line:
            found.insert(0, re.sub(r"^(?:[-•]|[1-9][0-9]?[.)])\s+", "", line))
    return found if len(found) > 1 else []


def asked_line(text, items=()):
    """One line that says what is being asked, by the same signs that open a reply wait (lanes.asks_question): the first
    decision, the approval the last paragraph asks for, or the first of the closing questions. Empty when none is found."""
    def asks(line):
        return bool(lanes.QUESTION_END.search(line))

    def clean(part):
        return [" ".join(line.strip("#*_ ").split()) for line in part.splitlines() if line.strip("#*_ ")]

    lines, closing = clean(text), clean(re.split(r"\n\s*\n", text.strip())[-1])
    if items:
        line = items[0]
    elif lanes.asks_approval(text) and not any(map(asks, closing)):
        line = next((x for x in closing if lanes.APPROVAL_ASK.search(x)), closing[-1])
    else:
        end = max((i for i, x in enumerate(lines) if asks(x)), default=-1)
        if end < 0:
            return ""
        start = end
        while start > 0 and asks(lines[start - 1]):
            start -= 1
        line = lines[start]
    line = re.sub(r"^(?:[-•]|[1-9][0-9]?[.)])\s+", "", line)
    if len(line) > 100 and not items:  # A long paragraph asks in one of its sentences, usually the last.
        said = [x for x in re.split(r"(?<=[.?!？。])\s+", line) if asks(x) or lanes.APPROVAL_ASK.search(x)]
        line = said[-1] if said else line
    return line[:100] + ("…" if len(line) > 100 else "")


def question_line(text, items=()):
    """asked_line, or the opening line when nothing in the text looks like a question."""
    opening = next((" ".join(line.strip("#*_ ").split()) for line in text.splitlines() if line.strip("#*_ ")), "")
    return asked_line(text, items) or opening[:100] + ("…" if len(opening) > 100 else "")


def _question_heading(ask):
    if ask["kind"] not in ("question", "choice", "reply"):
        return ""
    # Only summarize the question text already projected for the browser.
    line = next((line.strip() for line in ask["summary"].splitlines() if line.strip()), "")
    sentence = re.split(r"(?<=[.!?])\s+|(?<=[。！？])", line, maxsplit=1)[0]
    heading = " ".join(sentence.split())
    return top.fit(heading, 95).rstrip() + "…" if top.width(heading) > 96 else heading


def _run_requests(conn, now):
    """Approval cards that wait in the run conversation. The web cannot approve them: their file, summary and code stay
    out of the lists, because the ledger's copy of them is unverified text. A connected browser can open one and deny it (top_run)."""
    return conn.execute(
        "SELECT 'run', id, requester, COALESCE(announced_at, created_at), expires_at FROM user_run "
        "WHERE state = 'announced' AND approved_at IS NULL AND expires_at > ? UNION ALL "  # 승인하고 차례를 기다리는 것은 답할 일이 아님
        "SELECT 'operation', id, requester, created_at, expires_at FROM operation_request "
        "WHERE state = 'presented' AND expires_at > ? ORDER BY 4, 2", (now, now)).fetchall()


def _run_row(conn, now, request, writable):
    kind, rid, requester, opened, expires = request
    sid = store.resolve_session(conn, requester)
    session = conn.execute("SELECT title, (SELECT role FROM session_role WHERE session_id = s.session_id ORDER BY role LIMIT 1), "
                           "agent FROM agent_session s WHERE session_id = ?", (sid,)).fetchone()
    title, role, agent = session or (None, None, "")
    name = top.session_name(title, role)
    owned = _session_now(conn, sid, now)[2] if session else []
    task = owned[0] if len(owned) == 1 and role != "dispatcher" else None
    label = t("실행 승인")
    links = [("sessions", sid, name or agent)] * bool(session) + [("tasks", tid, f"#{tid} {text}") for tid, text in owned]
    row = _row(f"{kind}:{rid}", [label, " ".join(task[1].split()) if task else name or label, name, report.ago(opened, now)],
               tone="warn", filters=[value for value in (label, agent) if value], links=links, facts=[(t("시각"), _when(opened))])
    row.update(reason="", recipient=_text(name or agent), sessionIdShort=_text(sid[:8]) if session else "", openedAt=opened)
    if task:
        row["taskNumber"] = task[0]
    if role == "dispatcher":
        row["dispatcher"] = True
    if writable:
        if session and top_message.live(conn, sid):
            _session_target(conn, row, sid, owned)
        else:
            row["message"] = {"reason": "ownerEnded" if session else "noOwner"}
    ask = {"kind": "run", "tool": "", "summary": t("승인 요청 #{id}", id=rid), "options": [], "note": "run", "until": expires}
    if writable and kind == "run" and (path := top_run.web_path(rid)):
        ask["run"] = path  # its content is read on demand, by a connected browser only (top_web._run_request)
    _attach_ask(row, ask, writable)
    return row


def can_input(conn, sid, now):
    """An agent prompt belongs to a thread. Only an unambiguous, live task can use it."""
    from stoner import adapters, codextab, guard
    if not re.fullmatch(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", sid):
        return False
    if (conn.execute("SELECT count(*), min(state) FROM task WHERE owner=? AND done_at IS NULL", (sid,)).fetchone()
            not in ((1, "working"), (1, "review"), (1, "waiting-session")) or mailbox.is_dispatcher(conn, sid)
            or guard.guarded(conn, sid) or asking(conn, sid, now) or top_message.at_prompt(conn, sid)):
        return False
    agent = top_message.live(conn, sid)
    if agent == ("codex",):
        return bool(adapters.codex_cli()) and not codextab.closed(conn, sid)  # it would go on where no tab shows it
    return agent == ("claude",) and store.session_in_herdr(conn, sid) and bool(shutil.which("herdr"))


def asking(conn, sid, now) -> bool:
    """Whether the agent waits for the user, by the same requests as on its card and in "Needs you"."""
    wait = conn.execute("SELECT reason FROM session_wait WHERE session_id=? AND cleared_at IS NULL", (sid,)).fetchone()
    return bool(wait and wait[0] in lanes.ASK_REASONS or _open_asks(conn, sid, now)
                or any(store.resolve_session(conn, request[2]) == sid for request in _run_requests(conn, now)))


def _responses(conn, now, _root, *, writable=False):
    """Join by session, then count actual requests before any list limits. No approval authority here."""
    from stoner import codextab, remote
    labels = {"permission": "권한", "choice": "선택", "question": "질문", "reply": "답장"}
    rows = []
    for sid, title, role, agent, pid, since, reason in conn.execute(
        "SELECT s.session_id,s.title,(SELECT role FROM session_role WHERE session_id=s.session_id ORDER BY role LIMIT 1),"
        "s.agent,s.pid,w.since,w.reason FROM agent_session s "
        "LEFT JOIN session_wait w ON s.session_id=w.session_id AND w.cleared_at IS NULL "
        "WHERE s.ended_at IS NULL AND s.continued_in IS NULL AND (w.session_id IS NOT NULL OR "
        f"s.session_id IN (SELECT session_id FROM remote_ask WHERE {_PENDING} AND created_at>=?)) "
        "ORDER BY s.session_id",  # 시각이 같은 줄의 순서
        (now - max(remote.ttl(conn), remote.QUESTION_TTL),),
    ):
        if agent != "codex" and pid and not store._alive(pid):
            continue
        # Nobody can answer a finished session whose tab is closed. /pending leaves it out by the same rule.
        if (agent == "codex" and reason == "permission" and not remote.waits_on_channel(conn, sid, since)
                and not tasks.unfinished(conn, sid, now) and codextab.closed(conn, sid)):
            continue
        name = top.session_name(title, role)
        _, _, owned = _session_now(conn, sid, now)
        requests = _open_asks(conn, sid, now)
        if reason in lanes.ASK_REASONS:
            requests.append((f"reply:{sid}:{since}", None, since))
        for ref, ask, opened in requests:
            kind = t(labels.get(ask["kind"] if ask else "reply", "확인"))
            task = owned[0] if len(owned) == 1 else None
            links = [("sessions", sid, name or agent), *(("tasks", tid, f"#{tid} {label}") for tid, label in owned)]
            row = _row(ref, [kind, "", name, report.ago(opened or now, now)], tone="warn",
                       filters=[kind, agent], links=links, facts=[(t("시각"), _when(opened or now))])
            row.update(reason="", recipient=_text(name or agent), sessionIdShort=_text(sid[:8]), openedAt=opened)
            if role == "dispatcher":
                row["dispatcher"] = True
            if writable:
                _session_target(conn, row, sid, owned)
            if ask:
                ask["path"] = f"/api/sessions/{sid}/answer"
                _attach_ask(row, ask, writable, sid)
            else:
                task = _attach_reply(conn, row, sid, owned, now, writable)
            payload = row.get("ask", {})
            if payload.get("kind") == "question" and (items := _decisions(payload["summary"])):
                row["decisions"] = items
                row["reason"] = items[0][:100]
            # Lead with the task being decided. The session has its own column.
            task_title = " ".join(task[1].split()) if task and role != "dispatcher" else ""
            if task_title:
                row["taskNumber"] = task[0]
            heading = task_title or name
            if not heading:
                if payload and (heading := _question_heading(payload)):
                    row["titleFromQuestion"] = True
                else:
                    heading = t(ASK_NOTES[payload["note"]]) if payload.get("note") in ASK_NOTES else kind
            row["cells"][1] = _text(heading)
            if not ask and writable and payload:
                # A reply wait can outlive its original assignment. Never fall back to an unrelated task.
                if reason == lanes.REPLY_REASON and not row.get("binding", {}).get("question"):
                    payload["note"] = "replyMissing"
                else:
                    row["message"]["waitSince"] = since
            rows.append((opened or now, row))
    rows.extend((request[3], _run_row(conn, now, request, writable)) for request in _run_requests(conn, now))
    return [t("종류"), t("제목"), t("맡은 세션"), t("시각")], [row for _, row in sorted(rows, key=lambda pair: pair[0])]


def receipt_stage(now, expires, delivered, acked, replied):
    if replied:
        return "answered"
    if acked is not None:
        return "acknowledged"
    if delivered is not None:
        return "delivered"
    return "expired" if expires is not None and expires <= now else "pending"


def conversation(conn, sid, now, *, roots=()):
    """Public subjects, receipts, and screened text explicitly returned to this local dashboard."""
    rows = []
    # Select the assignment before the 30-message limit. A user answer may
    # have an extra hop through a worker's question (see question_handoff).
    prefix = scope = ""
    args = (sid, sid, sid, sid)
    if roots:
        prefix = """
            WITH roots(id) AS (SELECT value FROM json_each(?)),
            parents(id) AS (
                SELECT id FROM roots UNION ALL
                SELECT q.id FROM roots h JOIN message q ON q.reply_to=h.id
                WHERE q.kind='reply' AND q.sender=? AND q.to_type='session'
            )
        """
        scope = "AND (m.id IN roots OR m.reply_to IN parents OR v.root IN parents) "
        args = (json.dumps(roots), sid, *args)
    for mid, sender, kind, subject, parent, ts, expires, delivered, acked, replied, text, root, unverified in conn.execute(
        prefix + "SELECT m.id,m.sender,m.kind,m.subject,m.reply_to,m.created_at,m.expires_at,d.delivered_at,d.acked_at,"
        f"EXISTS(SELECT 1 FROM temp.{TOP_REPLIES_VIEW} r WHERE r.reply_to=m.id),v.text,v.root,v.unverified "
        "FROM message m LEFT JOIN delivery d ON d.message_id=m.id AND d.session_id=? "
        f"LEFT JOIN temp.{TOP_REPLIES_VIEW} v ON v.id=m.id "
        f"AND NOT EXISTS (SELECT 1 FROM temp.{TOP_OPERATOR_VIEW} o WHERE o.id=v.reply_to AND o.context IS NOT NULL) "
        "WHERE ((m.to_type='session' AND (m.sender=? OR (m.to_value=? AND (m.sender='user' OR m.kind='handoff')))) "
        "OR (m.sender=? AND v.id IS NOT NULL)) " + scope + "ORDER BY m.created_at DESC,m.rowid DESC LIMIT 30", args,
    ):
        if sender == sid:
            stage = "reply" if kind == "reply" else "activity"
        else:
            stage = receipt_stage(now, expires, delivered, acked, replied)
        rows.append({"id": mid, "parent": parent, "stage": stage, "subject": _text(subject),
                     "mine": sender == "user", "time": ts, "kind": kind, "canQuote": top_message.quote_target(conn, mid) == sid})
        if sender == "user" and (handoff := top_message.question_handoff(conn, sid, parent)):
            rows[-1]["root"] = handoff
        if text is not None:
            rows[-1].update(text=text, root=top_message.question_handoff(conn, sid, root) or root, unverified=bool(unverified))
    return {"rows": rows[::-1]}


def _session_and_work(conn, now, root, processes, *, writable=False):
    sessions, work, live, _, units, worktrees = top.session_work_sections(conn, now, root, None, 40, read_only=True, processes=processes)
    session_items = {item.ref: item for item in sessions.items if item.kind == "session"}
    groups = sessions.meta["goals"]
    leads = {g["owner"] for g in groups if g["owner"]}
    work_items = [item for item in work.items if item.ref]
    visible_work = {item.ref for item in work_items}
    jira_base = (os.environ.get("STONER_JIRA_URL") or store.get_setting(conn, "jira_url", "")).rstrip("/")
    session_rows = []
    sessions_by_unit = {}
    unit_tags = tags.read_by_unit(conn)
    for sid, item in session_items.items():
        cells = [value for value, _ in item.cells]
        row, related = _session_row(conn, sid, cells, jira_base, unit_tags, visible_work, now, writable=writable)
        if names := live[sid].get("goals"):
            row["session"]["goals"] = [_text(name) for name in names]
            row["filters"].append(top.t("목표 담당") if sid in leads else t("목표 작업자"))
        for uid in related:
            sessions_by_unit.setdefault(uid, []).append((sid, row["cells"][2]))
        session_rows.append(row)
    work_rows = []
    for item in work_items:
        uid = item.ref
        cells = [value for value, _ in item.cells]
        prs = [url for (url,) in conn.execute(
            "SELECT url FROM pull_request WHERE work_unit_id = ? ORDER BY updated_at DESC LIMIT 8", (uid,),
        )]
        cleanup, cleanup_tone = _cleanup([w["tier"] for w in worktrees[uid]])
        row = _row(uid, _work_cells(conn, cells, prs, cleanup), tone="ok" if item.bold else cleanup_tone,
                   filters=tuple(filter(None, (cells[2] if cells[2] != "-" else "", *(re.sub(r" \d+$", "", part)
                                                                                    for part in cleanup.split(" · ") if part)))),
                   facts=_work_facts(worktrees[uid], root),
                   links=[("sessions", sid, title) for sid, title in sessions_by_unit.get(uid, [])])
        row["references"] = _related_urls(prs, [units[uid]["ticket_key"]], jira_base)
        work_rows.append(row)
    summaries = [{**g, "name": _text(g["name"]), "owner": _text(g["owner"]) or None,
                  "workers": [_text(sid) for sid in g["workers"]]} for g in groups]
    return _session_columns(), session_rows, _work_columns(), work_rows, summaries


WORK_COLUMNS = ("", "티켓", "제목", "상태", "정리", "PR", "마지막")


def _work_columns():
    return [top.t(name) if name in ("티켓", "상태", "제목", "마지막") else t(name) for name in WORK_COLUMNS]


def _cleanup(tiers):
    """What cleaning would do: worktrees gc removes on its own, ones that need a look, protected ones."""
    counts = {tier: tiers.count(tier) for tier in (classify.AUTO, classify.ASK, classify.PROTECT)}
    parts = [t(label, n=counts[tier]) for tier, label in (
        (classify.AUTO, "정리 가능 {n}"), (classify.ASK, "확인 필요 {n}"), (classify.PROTECT, "보호 {n}")) if counts[tier]]
    tone = "warn" if counts[classify.ASK] else "accent" if counts[classify.AUTO] else ""
    return " · ".join(parts), tone


PR_MARKS = {"MERGED": "✓", "CLOSED": "✗"}


def _pr_labels(conn, urls):
    """'#38 #36✓': open PRs plain, merged ✓, closed ✗ (same marks as the terminal)."""
    labels = []
    for url in urls[:4]:
        if link := _resource_link(url, ""):
            state = conn.execute("SELECT state FROM pull_request WHERE url = ?", (url,)).fetchone()
            labels.append(link[0].removeprefix("PR ") + PR_MARKS.get(state[0] if state else "", ""))
    return " ".join(labels)


def _work_cells(conn, cells, prs, cleanup):
    """Terminal order (live, ticket, jira, last, wt, tier, title, PRs) → what the work view decides on first."""
    live, ticket, status, last, _wt, _tier, title, _prs = cells
    return [live, ticket, title, status if status != "-" else "", cleanup, _pr_labels(conn, prs), last]


def _work_facts(trees, root):
    prefix = root.rstrip("/") + "/"
    lines = [f"{w['path'].removeprefix(prefix)} · {classify.tier_label(w['tier'])}" for w in trees[:20]]
    return [(t("작업 경로"), "\n".join(lines))]


# Event summaries can quote commands or channel text, so the browser only gets summaries that stoner wrote itself
# from structured values (sync·clean·gc·reminders). Everything else is told from the kind and a few payload fields.
_SAFE_SUMMARY_SOURCES = ("sync", "clean", "gc", "reminders")
# "operation #<id> <state>" / "run #<id> <state>: <path>": only the id and the state word are kept.
_REQUEST_SUMMARY = re.compile(r"(?:operation|run) #([\w-]{1,40}) ([a-z_]{1,20})\b")
_REQUEST_STATES = {
    "requested": "요청됨", "announced": "승인 요청 보냄", "approved": "승인됨", "running": "실행 중", "done": "끝남",
    "succeeded": "성공", "failed": "실패", "error": "오류", "canceled": "취소", "cancelled": "취소", "rejected": "거부",
    "denied": "거부", "expired": "만료", "lost": "끊김", "consumed": "사용됨",
}
_EVENT_KINDS = {
    "operation_request": "작업 요청", "user_run": "실행 요청", "approval_batch": "묶음 승인", "guard_exception": "가드 예외 사용",
    "web_screen_key": "웹 탭 화면에서 키", "top_review": "웹에서 확인창을 읽음", "web_approval": "웹 권한 답", "web_answer": "웹 질문 답", "memo_done": "메모 완료", "memo_reopen": "메모 완료 해제",
    "jira_status_changed": "Jira 상태 바뀜", "pr_opened": "PR 새로 열림", "pr_merged": "PR 머지됨", "pr_closed": "PR 닫힘",
    "pr_state_changed": "PR 상태 바뀜", "worktree_removed": "worktree 정리", "worktree_gc": "worktree 정리",
}


def _event_text(kind, summary, request, ref, answer, memo_id, entered=None):
    """One line of what happened, without free text the browser may not see."""
    if summary:
        return i18n.tr(summary)
    label = t(_EVENT_KINDS[kind]) if kind in _EVENT_KINDS else kind.replace("_", " ")
    found = _REQUEST_SUMMARY.match(request or "")
    if found:
        state = found[2]
        return f"{label} #{found[1]} · {t(_REQUEST_STATES[state]) if state in _REQUEST_STATES else state}"
    if kind in ("web_approval", "web_screen_key") and answer in ("y", "n"):
        said = t("웹에서 권한 허용") if answer == "y" else t("웹에서 권한 거부")
        return said if entered in (1, None) else f"⚠ {said} · {t('전하지 못함')}"  # 옛 기록에는 결과가 없음
    ref = memo_id if kind in ("memo_done", "memo_reopen") else ref
    if isinstance(ref, (int, str)) and re.fullmatch(r"[\w-]{1,40}", str(ref)):
        return f"{label} #{ref}"
    return label


def _events(conn, now, root):
    rows = []
    cases = " ".join(f"WHEN {top.event_audience_sql(a)} THEN '{a}'" for a in ("user", "agent", "change"))
    keys = ", ".join(top.lineage._json_key(key) for key in ("id", "task_id", "session_id", "message_id", "work_unit_id", "url",
                                                             "answer", "memo", "answered"))
    for eid, ts, uid, kind, source, summary, request_line, audience, rid, tid, sid, mid, related_work, pr_url, answer, memo_id, entered in conn.execute(
        "SELECT id, ts, work_unit_id, kind, source, "
        f"CASE WHEN source IN {top._in(_SAFE_SUMMARY_SOURCES)} THEN summary END, "
        f"CASE WHEN kind IN {top._in(top.REQUEST_EVENTS)} THEN substr(summary, 1, 80) END, "
        f"CASE {cases} ELSE 'system' END, {keys} FROM event_log "
        "WHERE source != 'backfill' AND kind NOT LIKE 'health.v1.%' ORDER BY ts DESC, id DESC LIMIT 50"
    ):
        label, tone = top.EVENT_CLASS_LABELS[audience]
        uid = uid or (related_work if isinstance(related_work, str) else None)
        work = (uid or "").removeprefix("untracked:").removeprefix(root.rstrip("/") + "/")
        links = [("work", uid, work)] if uid else []
        if isinstance(rid, str) and kind == "operation_request":
            request = conn.execute("SELECT requester, source_message FROM operation_request WHERE id = ?", (rid,)).fetchone()
            if request:
                sid, mid = sid or request[0], mid or request[1]
        elif isinstance(rid, str) and kind == "user_run":
            request = conn.execute("SELECT requester FROM user_run WHERE id = ?", (rid,)).fetchone()
            if request:
                sid = sid or request[0]
        task_id = str(tid) if isinstance(tid, (int, str)) and re.fullmatch(r"[1-9][0-9]{0,18}", str(tid)) else None
        message_id = mid if isinstance(mid, str) else None
        session_ids = [sid] if isinstance(sid, str) else []
        if kind in top.WORK_CHANGE_EVENTS and isinstance(pr_url, str) and _GITHUB_LINK.fullmatch(pr_url):
            for creator, created in conn.execute(
                "SELECT session_id,created_at FROM session_pr WHERE url = ? LIMIT 3", (pr_url,),
            ):
                session_ids.append(creator)
                if not task_id and not message_id:
                    candidate = conn.execute(
                        "SELECT id FROM task WHERE owner = ? AND created_at <= ? AND (done_at IS NULL OR done_at >= ?) LIMIT 2",
                        (creator, created, created),
                    ).fetchall()
                    if len(candidate) == 1:
                        task_id = candidate[0][0]
        if task_id or message_id:
            tasks_ = conn.execute(
                "SELECT id,title,owner FROM task WHERE id = ? OR handoff_id = ? OR source_id = ? ORDER BY id LIMIT 3",
                (task_id, message_id, message_id),
            )
            for task_id, title, owner in tasks_:
                links.append(("tasks", task_id, f"#{task_id} {title}"))
                if owner:
                    session_ids.append(owner)
        for session_id in dict.fromkeys(store.resolve_session(conn, value) for value in session_ids):
            session = conn.execute("SELECT title FROM agent_session WHERE session_id = ?", (session_id,)).fetchone()
            if session:
                links.append(("sessions", session_id, session[0] or session_id[:8]))
        related = next((link[2] for view in ("tasks", "sessions") for link in links if link[0] == view), "")
        text = _event_text(kind, summary, request_line, rid, answer, memo_id, entered)
        rows.append(_row(eid, [top.t(label), text, work, related, report.ago(ts, now)], tone=tone, filters=(top.t(label),),
                         facts=[(t("정확한 시각"), _when(ts)), (t("출처"), source), (t("원래 종류"), kind)], links=links))
    return [t("분류"), t("무엇이 바뀌었나"), t("작업"), t("관련"), t("시각")], rows


def recipients(conn, live):
    active_ids = store.live_ids(conn, live)
    return [
        {"id": sid, "title": _text(title) or sid[:8], "agent": _text(agent), "role": _text(role)}
        for sid, title, agent, pid, ended, role in conn.execute(
            "SELECT s.session_id, s.title, s.agent, s.pid, s.ended_at, "
            "(SELECT r.role FROM session_role r WHERE r.session_id = s.session_id ORDER BY r.role LIMIT 1) "
            "FROM agent_session s WHERE s.ended_at IS NULL AND s.continued_in IS NULL ORDER BY s.last_seen_at DESC"
        )
        if store.is_live(live, active_ids, agent, sid, ended, pid)
    ]


def linked_row(conn, view, ref, now, writable):
    """Show a referenced record even when it is outside the current active list."""
    jira = (os.environ.get("STONER_JIRA_URL") or store.get_setting(conn, "jira_url", "")).rstrip("/")
    with i18n.using_language(language(conn)):
        if view == "tasks" and re.fullmatch(r"[1-9][0-9]{0,17}", ref):
            row = tasks.detail(conn, int(ref), now, include_reply=False)
            made = _task_row(conn, row, now, jira, writable) if row else None
            if made:
                made.pop("halted", None)
            return made
        if view == "memos" and writable and re.fullmatch(r"[1-9][0-9]{0,17}", ref):
            rows = _memos(conn, now, "", writable=writable, ref=int(ref))[1]
            return rows[0] if rows and rows[0].get("dispatchQuestion") else None
        if view == "sessions":
            row = conn.execute(
                "SELECT title,agent,agent_version,env_stack,last_seen_at FROM agent_session WHERE session_id = ?", (ref,),
            ).fetchone()
            if row:
                title, agent, version, env, seen = row
                cells = [ref[:8], agent, title, version, env, report.ago(seen, now), ""]
                data, _ = _session_row(conn, ref, cells, jira, tags.read_by_unit(conn), now=now, writable=writable)
                return data
        if view == "work":
            row = conn.execute("SELECT ticket_key,title,jira_status,updated_at FROM work_unit WHERE id = ?", (ref,)).fetchone()
            if row:
                key, title, status, updated = row
                prs = [url for (url,) in conn.execute("SELECT url FROM pull_request WHERE work_unit_id = ? ORDER BY updated_at DESC LIMIT 8",
                                                     (ref,))]
                sessions = conn.execute(
                    "SELECT DISTINCT s.session_id,s.title FROM session_worktree sw JOIN agent_session s USING (session_id) "
                    "JOIN worktree w ON w.path = sw.worktree_path WHERE w.work_unit_id = ? AND sw.worked_at IS NOT NULL LIMIT 12", (ref,),
                )
                data = _row(ref, ["", key, title or key or ref, status or "", "", _pr_labels(conn, prs), _when(updated)],
                            links=[("sessions", sid, label or sid[:8]) for sid, label in sessions])
                data["references"] = _related_urls(prs, [key], jira)
                return data
    return None


HANDOFF_STAGES = {"submitted": "배정됨", "accepted": "수락", "working": "진행", "completed": "완료",
                  "failed": "실패", "declined": "거절"}
THREAD_MAX = 30
_MESSAGE_FIELDS = "id, kind, state, sender, to_type, to_value, subject, created_at"


def _message_label(kind, sender, audience):
    label = {"handoff": "작업 배정", "reply": "회신"}.get(kind)
    return label or ("시스템 알림" if sender == "stoner" else "사용자 메시지" if audience == "user" else "세션 메시지")


def _thread_path(conn, mid):
    """mid and its ancestors up to the root, following reply_to and '#id' refs (never bodies: the web connection
    cannot read them). Returns [mid, parent, ..., root]."""
    path = [mid]
    for _ in range(lineage.MAX_DEPTH):
        row = conn.execute("SELECT reply_to, refs FROM message WHERE id = ?", (path[-1],)).fetchone()
        if not row:
            break
        up = next((candidate for candidate in (row[0], *lineage._ids(row[1])) if candidate and candidate not in path
                   and conn.execute("SELECT 1 FROM message WHERE id = ?", (candidate,)).fetchone()), None)
        if not up:
            break
        path.append(up)
    return path


def _thread(conn, root):
    """Request → assignment → replies under one root, breadth first with depth. Follows reply_to and '#id' refs at
    every level; refs only within the lineage window after the root (one scan per thread)."""
    base = conn.execute("SELECT created_at FROM message WHERE id = ?", (root,)).fetchone()
    if not base:
        return []
    referrers = {}
    for cid, raw, reply_to in conn.execute(
        "SELECT id, refs, reply_to FROM message WHERE created_at BETWEEN ? AND ? AND instr(refs, '\"#') > 0 "
        "ORDER BY created_at, id", (base[0], base[0] + lineage.WINDOW),
    ):
        for ref in dict.fromkeys(lineage._ids(raw)):
            if ref != reply_to:
                referrers.setdefault(ref, []).append(cid)
    order, seen, queue = [(root, 0)], {root}, [(root, 0)]
    while queue and len(order) < THREAD_MAX:
        mid, depth = queue.pop(0)
        replies = [cid for (cid,) in conn.execute(
            "SELECT id FROM message WHERE reply_to = ? AND id != ? ORDER BY created_at, id", (mid, mid))]
        for cid in replies + referrers.get(mid, []):
            if cid not in seen and len(order) < THREAD_MAX:
                seen.add(cid)
                order.append((cid, depth + 1))
                queue.append((cid, depth + 1))
    return order


def _with_path(order, path):
    """Make sure the message itself (and the ancestors leading to it) is in its flow, even past the size or time limit."""
    ids = [mid for mid, _ in order]
    if path[0] in ids:
        return order
    order = list(order)
    for ancestor in path[1:]:
        if ancestor in ids:
            at, depth = ids.index(ancestor), order[ids.index(ancestor)][1]
            break
    else:
        at, depth = 0, 0
    missing = path[:path.index(ancestor)] if ancestor in ids else path[:-1]
    insert = [(mid, depth + i + 1) for i, mid in enumerate(reversed(missing))]
    return order[:at + 1] + insert + order[at + 1:]


def _thread_rows(conn, order):
    marks = ", ".join("?" for _ in order)
    info = {row[0]: row for row in conn.execute(f"SELECT {_MESSAGE_FIELDS} FROM message WHERE id IN ({marks})",
                                                [mid for mid, _ in order])}
    return [(info[mid], depth) for mid, depth in order if mid in info]


def _stage(kind, state):
    return t(HANDOFF_STAGES.get(state, state)) if kind == "handoff" else ""


_FOCUS_SUBJECT = re.compile(r"^Top · task #(\d+) · \S+ · epoch \S+$")  # top_dispatch 가 붙인 제목. 세션 ID 는 사용자에게 뜻이 없음


def _messages(conn, now, _root, *, writable=False):
    names = top.party_names(conn)
    rows, threads = [], {}
    for mid, ts, kind, state, sender, to_type, target, subject, expires, delivered, acked, sent, topic, key in conn.execute(
        "SELECT m.id, m.created_at, m.kind, m.state, m.sender, m.to_type, m.to_value, m.subject, m.expires_at, "
        "(SELECT COUNT(*) FROM delivery d WHERE d.message_id = m.id), "
        "(SELECT COUNT(*) FROM delivery d WHERE d.message_id = m.id AND d.acked_at IS NOT NULL), "
        "(SELECT o.status FROM outbound o WHERE o.message_id = m.id), parent.subject, "
        "COALESCE(m.ticket_key, parent.ticket_key) FROM message m LEFT JOIN message parent ON parent.id = m.reply_to "
        "ORDER BY m.created_at DESC, m.id DESC LIMIT 50"
    ):
        status, tone = (top.t("도착"), "ok") if to_type == "top" else top.message_status(now, expires, delivered, acked, sent)
        audience = top.message_audience(sender, to_type)
        route = f"{top.party(sender, names)} → {top.party(target, names, to_type)}"
        label = _message_label(kind, sender, audience)
        subject, topic = (_FOCUS_SUBJECT.sub(lambda m: t("디스패처 문답 · #{n}", n=m[1]), (top_message.own_subject(text) or "").strip()) for text in (subject, topic))
        title = subject or " · ".join(filter(None, (t(label), topic or key)))
        path = _thread_path(conn, mid)
        if path[-1] not in threads:
            threads[path[-1]] = _thread(conn, path[-1])
        thread = _thread_rows(conn, _with_path(threads[path[-1]], path))
        (replies,) = conn.execute("SELECT COUNT(*) FROM message WHERE reply_to = ? AND kind = 'reply'", (mid,)).fetchone()
        stage = " · ".join(filter(None, (_stage(kind, state) or t(label), t("회신 {n}", n=replies) if replies else "")))
        row = _row(mid, [status, title, route, stage, report.ago(ts, now)], tone=tone, filters=(status,),
                   facts=[(t("전달 상태"), f"{status} · {acked}/{delivered}"), (t("보낸 시각"), _when(ts))],
                   links=[("sessions", target, top.party(target, names, to_type))] if to_type == "session" else [])
        row["reply"] = kind == "reply"
        # Only a pointer. Private question and answer text still requires operator access.
        if writable and (sender == "user" or to_type == "top"):
            parent = target if to_type == "top" else mid
            if top_message.dispatch_receipt(conn, parent) and (parent == mid or conn.execute(
                f"SELECT 1 FROM temp.{TOP_REPLIES_VIEW} WHERE id=? AND reply_to=?", (mid, parent)
            ).fetchone()):
                row["dispatchQuestion"] = parent
                if parent != mid:
                    row["dispatchAnswer"] = mid
        if writable and (sid := top_message.quote_target(conn, mid)):
            row["message"] = {"to": sid, "quote": mid}
            row["recipient"] = _text(top.party(sid, names, "session"))
            row["canNote"] = not mailbox.is_dispatcher(conn, sid)
        if len(thread) > 1:
            row["thread"] = [
                [_text(cid), depth, _when(cts),
                 _text(" · ".join(filter(None, (t(_message_label(ckind, csender, top.message_audience(csender, ctype))),
                                                 _stage(ckind, cstate))))),
                 _text(f"{top.party(csender, names)} → {top.party(ctarget, names, ctype)}"), _text((top_message.own_subject(csubject) or "").strip())]
                for (cid, ckind, cstate, csender, ctype, ctarget, csubject, cts), depth in thread
            ]
        rows.append({**row, "audience": audience})
    return [top.t("전달"), top.t("제목"), top.t("보낸 쪽 → 받는 쪽"), t("단계"), t("시각")], rows


def _memos(conn, now, root, *, writable=False, ref=None):
    from stoner import top_dispatch
    rows = []
    user = top.memo_audience_sql("user")
    # Stored channel and approval bodies can preserve private source text.
    hidden = f"({memo.APPROVED_SQL} OR EXISTS (SELECT 1 FROM inbound i WHERE i.memo_id = memo.id))"
    where = " WHERE id=?" if ref is not None else ""
    for mid, body, created, done, uid, approved, until, audience, length, changed, source in conn.execute(
        f"SELECT id, CASE WHEN NOT {hidden} THEN substr(body, 1, 4000) END, created_at, done_at, work_unit_id, "
        f"{memo.APPROVED_SQL}, until_at, CASE WHEN {user} THEN 'user' ELSE 'agent' END, length(body), changed_at "
        f", CASE WHEN {top_dispatch.NOTE_WHERE} THEN source END FROM memo{where} ORDER BY created_at DESC, id DESC LIMIT 50",
        (ref,) if ref is not None else (),
    ):
        status = t("완료") if done is not None else top.t("만료") if until is not None and until <= now else t("열림")
        title, description = top_web_write.memo_parts(body)
        work = (uid or "").removeprefix("untracked:").removeprefix(root.rstrip("/") + "/")
        facts = [(t("내용"), description)] if description else []
        facts.append((t("정확한 시각"), _when(created)))
        if until is not None:
            facts.append((top.t("만료"), _when(until)))
        row = _row(mid, [status, title[:240] or t("승인" if approved else "채널 메모"), work, report.ago(created, now)],
                   filters=(status, top.t(top.AUDIENCE_LABELS[audience])),
                   facts=facts, links=[("work", uid, work)])
        if writable and source and (match := top_dispatch.NOTE_SOURCE.fullmatch(source)):
            row["dispatchQuestion"] = match[1]
            row["dispatchAnswer"] = match[2]
        if writable and top_web_write.memo_editable(body, length):
            row["edit"] = {"version": max(created, changed or 0), "title": title, "body": description}
        rows.append(row)
    return [t("상태"), t("제목"), t("작업"), t("시각")], rows


def _report(conn, now):
    """Mirror report's calendar windows and count only displayable activity."""
    periods = []
    day = datetime.fromtimestamp(now).date()
    for kind, title in (("daily", "오늘"), ("weekly", "이번 주")):
        start, end, dates = digest.period(kind, day, False)
        events = dict(conn.execute(
            "SELECT kind, COUNT(*) FROM event_log WHERE source != 'backfill' AND ts >= ? AND ts < ? "
            "AND kind IN ('pr_opened', 'pr_merged', 'jira_status_changed') GROUP BY kind", (start, end)
        ))
        sessions = conn.execute(
            "SELECT COUNT(DISTINCT sw.session_id) FROM session_worktree sw "
            "JOIN agent_session s USING (session_id) LEFT JOIN worktree w ON w.path = sw.worktree_path "
            "WHERE sw.worked_at >= ? AND sw.worked_at < ? AND COALESCE(w.is_base, 0) = 0", (start, end)
        ).fetchone()[0]
        messages = conn.execute(
            "SELECT COUNT(*) FROM message WHERE created_at >= ? AND created_at < ?", (start, end)
        ).fetchone()[0]
        seen = conn.execute("SELECT COUNT(*) FROM agent_session WHERE last_seen_at >= ? AND started_at < ?", (start, end)).fetchone()[0]
        periods.append({"title": t(title), "dates": dates, "metrics": [
            [t("움직인 세션"), seen], [t("worktree에서 일한 세션"), sessions], [t("메시지"), messages],
            [t("PR 열림"), events.get("pr_opened", 0)], [t("PR 머지"), events.get("pr_merged", 0)],
            [t("Jira 상태 변경"), events.get("jira_status_changed", 0)],
        ]})
    return periods


def _settings(conn, lang, palette, writable):
    rows = [
        _row("language", [t("표시 언어"), {"ko": "한국어", "en": "English"}[lang]]),
        _row("palette", [t("리포트 색상"), palette]),
    ]
    if writable:
        for row, key, choices in zip(rows, ("lang", "report_palette"), (
            [("ko", "한국어"), ("en", "English")],
            [("sage", "Sage"), ("random", t("무작위")), *[(palettes.slug(name), name) for name, *_ in palettes.PALETTES]],
        )):
            default, _ = top_web_write.DISPLAY_SETTINGS[key]
            saved = store.get_setting(conn, key, default)
            row["edit"] = {"key": key, "version": saved, "options": choices}
    rows[0]["cells"].append(t("top·report·알림 글의 언어"))
    rows[1]["cells"].append(t("report HTML 의 색"))

    def config_row(key, section):
        shown, editable = top_config.shown(conn, key)
        description = top_config.describe(key)
        if not editable:  # 못 바꾸는 이유와 바꾸는 방법을 그 자리에 (화면은 lock 을 작은 보조 글로)
            lock = f"🔒 {top_config.read_only_reason(key)} · {top_config.read_only_note(key)}"
            return _row(key, [key, shown, f"{description} · {lock}"]) | {
                "section": section, "lock": _text(lock), "changed": bool(store.get_setting(conn, key, ""))}
        default, choices, _ = top_config.spec(key)
        raw, value = top_config.current(conn, key)
        note = top_config.approval_note(conn, key, value, raw)
        row = _row(key, [key, f"{shown} · {note}" if note else shown, description]) | {
            "section": section, "changed": raw != default}
        if writable:
            row["edit"] = {"key": key, "version": top_config.version(raw), "value": value or "",
                           "options": [(option, option) for option in choices], "limit": top_config.TEXT_LIMIT,
                           "description": description, "note": note}
        return row

    rows += [config_row(key, "") for key in top_config.CORE]
    for _, group, keys in top_config.groups():
        rows += [config_row(key, group) for key in keys if key not in top_config.CORE and key != "report_palette"]
    return [t("이름"), t("값"), t("설명")], rows


def _docs(conn, now, root):
    """문서: 주제(섹션)별 문서 한 줄씩. 상세는 서버에서 바꾼 HTML (top_docs.render, 모든 글 escape).
    목차(## 머리글)를 facts 에 넣어 검색이 머리글까지 닿게."""
    rows = []
    for _, topic, docs in top_docs.topics():
        for base, title, found in docs:
            text = incident.scrub_credentials(found.read_text(errors="replace"))
            row = _row(base, [title, str(Path(base).parent / found.name)], filters=(topic,),
                       facts=[(t("목차"), " · ".join(heading for heading, _ in top_docs.sections(text)))])
            row.update(section=topic, html=top_docs.render(text, base))
            rows.append(row)
    return [t("문서"), t("파일")], rows


LISTS = {"tasks": _tasks, "responses": _responses, "events": _events, "messages": _messages, "memos": _memos, "docs": _docs}
VIEWS = LISTS.keys() | {"sessions", "work", "settings", "report", "board"}


def language(conn) -> str:
    env = os.environ.get("STONER_LANG")
    if env in i18n.LANGS:
        return env
    value = store.get_setting(conn, "lang", "ko")
    return value if value in i18n.LANGS else "ko"


def palette_for(conn) -> tuple[str, str]:
    slug = palettes.slug(store.get_setting(conn, "report_palette", "sage") or "sage")
    return next(((slug, name) for name, *_ in palettes.PALETTES if palettes.slug(name) == slug), ("sage", "Sage"))


def views(conn, view, now, root, processes, *, writable=False):
    lang = language(conn)
    palette, palette_name = palette_for(conn)
    results = {}
    with i18n.using_language(lang):
        if view == "dispatcher" and writable:
            from stoner import top_dispatch
            own = {"ownActions": len(own_actions(conn, now))}
            return {view: {"lang": lang, "palette": palette, **top_dispatch.snapshot(conn, now),
                           "responseCount": len(_responses(conn, now, root, writable=True)[1]), **own}}
        if view == "report":
            return {view: {"lang": lang, "palette": palette, "periods": _report(conn, now)}}
        if view == "board":
            from stoner import top_board
            columns, rows = _responses(conn, now, root, writable=writable)
            board = top_board.snapshot(conn, now, rows)
            shared = {"lang": lang, "palette": palette, "responseCount": len(rows), "ownActions": board["ownActions"]}
            return {view: {**shared, **board},
                    "responses": {**shared, "columns": columns, "rows": rows,
                                  "answered": _just_answered(conn, now)}}
        if view in ("sessions", "work"):
            session_columns, sessions, work_columns, work, groups = _session_and_work(conn, now, root, processes, writable=writable)
            results = {"sessions": (session_columns, sessions), "work": (work_columns, work)}
        elif view == "settings":
            results[view] = _settings(conn, lang, palette_name, writable)
        elif view in ("tasks", "memos", "messages", "responses"):
            results[view] = LISTS[view](conn, now, root, writable=writable)
        else:
            results[view] = LISTS[view](conn, now, root)
        if view in ("tasks", "sessions", "work"):
            results["responses"] = _responses(conn, now, root, writable=writable)
        if view in ("tasks", "sessions", "work"):
            from stoner import top_board
            if view == "tasks":
                counts = top_board.agree(conn, now, results["tasks"][1], results["responses"][1])
            else:
                top_board.agree_sessions(conn, now, results["sessions"][1], results["responses"][1])
        answered = _just_answered(conn, now) if "responses" in results else []  # 걸린 시간의 말도 이 언어로
    badges = {"responseCount": len(results["responses"][1]), "ownActions": len(own_actions(conn, now))} if "responses" in results else {}
    extras = {}
    if "responses" in results:  # 다른 화면을 읽을 때도 내 응답이 함께 저장됨
        extras["responses"] = {"answered": answered}
    if view == "tasks":
        count, leads = goals.role_summary(conn)
        extras["tasks"] = {"goalCount": count, "counts": counts}
        # Both task rows and taskless waits link to the session. Keep its name
        # and the message recipient intact, even if a role changes mid-draft.
        for row in results["tasks"][1]:
            if row["state"] in tasks.OPEN_STATES or row["state"] == tasks.IDLE:
                for view_name, sid, _ in row["links"]:
                    if view_name == "sessions" and sid in leads:
                        row["goalLead"] = _text(leads[sid])
    elif view in ("sessions", "work"):
        extras["sessions"] = {"goals": groups}
    return {key: {"lang": lang, "palette": palette, "columns": columns, "rows": rows, **badges,
                  **extras.get(key, {}),
                  **({"tagOptions": list(tags.definitions(conn))} if key == "tasks" and writable else {})}
            for key, (columns, rows) in results.items()}
