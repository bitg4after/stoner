"""Read-only projections for the browser. TUI details may contain private records."""
import os
from datetime import datetime

from stoner import i18n, incident, memo, palettes, reply_choices, store, tasks, top

t = i18n.translator({
    "내용": "Content", "종류": "Kind", "시각": "Time", "이름": "Name", "값": "Value",
    "표시 언어": "Display language", "리포트 색상": "Report palette", "맡은 세션": "Owner",
    "태그": "Tags", "열림": "Open", "완료": "Done", "승인": "Approval", "제목 없음": "Untitled",
    "출처": "Source", "상태": "Status", "작업": "Work", "전달 상태": "Delivery status",
})


def _when(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _text(value: str | None) -> str:
    return incident.scrub_credentials(value or "")[:4000]


def _row(ref, cells, *, tone="", filters=(), facts=(), links=()):
    return {"id": _text(str(ref)), "cells": [_text(v) for v in cells], "tone": tone,
            "filters": [_text(v) for v in filters], "facts": [[k, _text(v)] for k, v in facts],
            "links": [[tab, _text(str(target)), _text(label)] for tab, target, label in links if target]}


def _tasks(conn, now, _root):
    opened, recent = tasks.board(conn, now, include_reply=False)
    rows = []
    for r in (opened + recent)[:100]:
        task = r.task
        status = tasks.t(tasks.LABELS[r.shown_state])
        owner = r.owner_title or (task.owner or "")[:8]
        flag = tasks.t(tasks.WAIT_LABEL.get(r.wait_reason, r.wait_reason)) if r.wait_reason else ""
        if r.quiet_since is not None:
            flag = tasks.t("⚠ {when} 조용", when=tasks._dur(now - r.quiet_since))
        facts = [(t("시각"), _when(task.created_at)), (t("태그"), tasks._tag_label(r))]
        if r.choices:
            facts.insert(0, (reply_choices.heading(), reply_choices.display(r.choices)))
        rows.append(_row(task.id, [status, f"#{task.id}", task.title, owner, _when(task.updated_at), flag],
                         tone=top.TASK_ROLE.get(r.shown_state, "muted"),
                         filters=(status, *[f"#{tag}" for tag in r.tags]),
                         facts=facts,
                         links=[("sessions", task.owner, owner)]))
    return [top.t(s) for s in ("상태", "번호", "제목", "맡은 세션", "마지막", "표시")], rows


def _session_and_work(conn, now, root, processes):
    sessions, work, _, _, _, worktrees = top.session_work_sections(conn, now, root, 30, 40, read_only=True, processes=processes)
    session_items = [item for item in sessions.items if item.ref]
    work_items = [item for item in work.items if item.ref]
    visible_work = {item.ref for item in work_items}
    session_rows = []
    for item in session_items:
        cells = [value for value, _ in item.cells]
        related = conn.execute(
            "SELECT DISTINCT work_unit_id FROM session_worktree JOIN worktree ON path = worktree_path "
            "WHERE session_id = ? AND worked_at IS NOT NULL ORDER BY work_unit_id", (item.ref,)
        )
        session_rows.append(_row(item.ref, cells, filters=(cells[1],),
                                 links=[("work", uid, uid) for (uid,) in related if uid in visible_work]))
    work_rows = []
    for item in work_items:
        cells = [value for value, _ in item.cells]
        paths = [w["path"].removeprefix(root.rstrip("/") + "/") for w in worktrees[item.ref]]
        work_rows.append(_row(item.ref, cells, tone="ok" if item.bold else "", filters=(cells[2],),
                              facts=[("worktree", "\n".join(paths[:20]))]))
    return sessions.headers, session_rows, work.headers, work_rows


def _events(conn, _now, root):
    rows = []
    cases = " ".join(f"WHEN {top.event_audience_sql(a)} THEN '{a}'" for a in ("user", "agent", "change"))
    for eid, ts, uid, kind, source, summary, audience in conn.execute(
        "SELECT id, ts, work_unit_id, kind, source, "
        f"CASE WHEN kind IN {top._in(top.WORK_CHANGE_EVENTS)} AND source IN ('sync','clean','gc') THEN summary END, "
        f"CASE {cases} ELSE 'system' END FROM event_log "
        "WHERE source != 'backfill' AND kind NOT LIKE 'health.v1.%' ORDER BY ts DESC, id DESC LIMIT 50"
    ):
        label, tone = top.EVENT_CLASS_LABELS[audience]
        work = (uid or "").removeprefix("untracked:").removeprefix(root.rstrip("/") + "/")
        rows.append(_row(eid, [top.t(label), i18n.tr(summary) or kind, work, _when(ts)], tone=tone, filters=(top.t(label),),
                         facts=[(t("출처"), source), (t("종류"), kind)], links=[("work", uid, work)]))
    return [t("종류"), t("내용"), t("작업"), t("시각")], rows


def _messages(conn, now, _root):
    names = top.party_names(conn)
    rows = []
    for mid, ts, kind, sender, to_type, target, subject, expires, delivered, acked, sent in conn.execute(
        "SELECT m.id, m.created_at, m.kind, m.sender, m.to_type, m.to_value, m.subject, m.expires_at, "
        "(SELECT COUNT(*) FROM delivery d WHERE d.message_id = m.id), "
        "(SELECT COUNT(*) FROM delivery d WHERE d.message_id = m.id AND d.acked_at IS NOT NULL), "
        "(SELECT o.status FROM outbound o WHERE o.message_id = m.id) "
        "FROM message m ORDER BY m.created_at DESC, m.id DESC LIMIT 50"
    ):
        status, tone = top.message_status(now, expires, delivered, acked, sent)
        audience = top.t(top.AUDIENCE_LABELS[top.message_audience(sender, to_type)])
        route = f"{top.party(sender, names)} → {top.party(target, names, to_type)}"
        rows.append(_row(mid, [status, subject or t("제목 없음"), route, kind, _when(ts)], tone=tone,
                         filters=(audience, status),
                         facts=[(t("전달 상태"), f"{status} · {acked}/{delivered}")],
                         links=[("sessions", target, top.party(target, names, to_type))] if to_type == "session" else []))
    return [top.t("전달"), top.t("제목"), top.t("보낸 쪽 → 받는 쪽"), t("종류"), t("시각")], rows


def _memos(conn, now, root):
    rows = []
    user = top.memo_audience_sql("user")
    # Stored channel and approval bodies can preserve private source text.
    hidden = f"({memo.APPROVED_SQL} OR EXISTS (SELECT 1 FROM inbound i WHERE i.memo_id = memo.id))"
    for mid, body, created, done, uid, approved, until, audience in conn.execute(
        f"SELECT id, CASE WHEN NOT {hidden} THEN substr(body, 1, 4000) END, created_at, done_at, work_unit_id, "
        f"{memo.APPROVED_SQL}, until_at, CASE WHEN {user} THEN 'user' ELSE 'agent' END "
        "FROM memo ORDER BY created_at DESC, id DESC LIMIT 50"
    ):
        status = t("완료") if done is not None else top.t("만료") if until is not None and until <= now else t("열림")
        title = next(iter((body or "").strip().splitlines()), t("승인") if approved else t("제목 없음"))
        work = (uid or "").removeprefix("untracked:").removeprefix(root.rstrip("/") + "/")
        facts = [(t("내용"), body)] if body else []
        if until is not None:
            facts.append((top.t("만료"), _when(until)))
        rows.append(_row(mid, [status, title[:240], work, _when(created)], filters=(status, top.t(top.AUDIENCE_LABELS[audience])),
                         facts=facts, links=[("work", uid, work)]))
    return [t("상태"), t("내용"), t("작업"), t("시각")], rows


def _settings(lang, palette):
    return [t("이름"), t("값")], [
        _row("language", [t("표시 언어"), {"ko": "한국어", "en": "English"}[lang]]),
        _row("palette", [t("리포트 색상"), palette]),
    ]


LISTS = {"tasks": _tasks, "events": _events, "messages": _messages, "memos": _memos}
VIEWS = LISTS.keys() | {"sessions", "work", "settings"}


def language(conn) -> str:
    env = os.environ.get("STONER_LANG")
    if env in i18n.LANGS:
        return env
    value = store.get_setting(conn, "lang", "ko")
    return value if value in i18n.LANGS else "ko"


def palette_for(conn) -> tuple[str, str]:
    slug = palettes.slug(store.get_setting(conn, "report_palette", "sage") or "sage")
    return next(((slug, name) for name, *_ in palettes.PALETTES if palettes.slug(name) == slug), ("sage", "Sage"))


def views(conn, view, now, root, processes):
    lang = language(conn)
    palette, palette_name = palette_for(conn)
    results = {}
    with i18n.using_language(lang):
        if view in ("sessions", "work"):
            session_columns, sessions, work_columns, work = _session_and_work(conn, now, root, processes)
            results = {"sessions": (session_columns, sessions), "work": (work_columns, work)}
        elif view == "settings":
            results[view] = _settings(lang, palette_name)
        else:
            results[view] = LISTS[view](conn, now, root)
    return {key: {"lang": lang, "palette": palette, "columns": columns, "rows": rows}
            for key, (columns, rows) in results.items()}
