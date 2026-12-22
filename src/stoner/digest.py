"""daily·weekly report: 기간 안의 PR·Jira 변경, 작업한 세션, 메시지를 모아 text·Markdown·HTML·JSON·Slack 으로 냄.
DB 만 읽음. 최신 PR·Jira 상태가 필요하면 먼저 stoner sync."""
import html
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

from stoner import i18n, memo, report, store

_EN = {
    "관련 링크": "Related links",
    "상태별": "by status", "티켓별": "by ticket", "점검": "checks", "완료한 일": "Done", "진행 중인 일": "In progress",
    "시작해야 할 일": "to start", "손댄 티켓의 남은 일": "left on tickets in progress",
    "새로 시작할 티켓 (Jira 할 일)": "new tickets to start (Jira to do)", "완료": "done", "진행 중": "in progress",
    "해야 할 것": "to do", "완료된 것": "done", "진행 중인 것": "in progress", "이번 주 전체": "whole week",
    "기간": "period", "이 기간 활동 없음": "no activity in this period",
    "{n}개 더 보기": "{n} more",
    "이번 주 한 일": "This week", "오늘 한 일": "Today", "주 전체": "week", "작업": "Work",
    "해야 할 일": "To do", "다음 할 일": "next step", " · 색 {name}": " · palette {name}", "열린 메모": "open memos", "진행 중인 티켓의 다음 할 일": "next steps on tickets in progress",
    "Jira 백로그": "Jira backlog", "작업한 세션": "sessions that worked",
    "대화만 한 세션": "conversation-only sessions", "펼쳐 보기": "show", "대화만 한 세션 {n}개": "{n} conversation-only sessions",
    "Jira 상태가 실제와 다름 {n}": "Jira status differs {n}", "세션별": "by session", "세션 {n}": "sessions {n}", "(제목 없음)": "(untitled)",
    "보낸 메시지 {n}": "{n} messages sent", "받은 handoff {n}": "{n} handoffs received", "이 기간의 세션": "sessions in this period",
    "티켓": "tickets", "메모": "memos",
    "일간 report": "Daily report", "주간 report": "Weekly report",
    "목표": "Goals", "할 일": "Requests", "이전부터 열린 PR {n}건": "{n} previously long-open PRs",
    "완료 티켓에 열린 PR {n}건": "{n} open PRs on closed tickets",
    "그 밖의 완료 요청 {n}건": "{n} other completed requests", "요약": "Summary", "작업별 진행": "Progress by work", "세션": "Sessions", "메시지": "Messages",
    "남은 일": "Open items",
    "PR 머지 {n}": "PRs merged {n}", "PR 새로 염 {n}": "PRs opened {n}", "Jira 상태 변경 {n}": "Jira changes {n}",
    "작업한 세션 {n}": "Sessions worked {n}", "정리한 worktree {n}": "Worktrees cleaned {n}", "작업한 티켓 {n}": "Tickets worked {n}",
    "주고받은 메시지 {n} (handoff {h})": "Messages {n} (handoff {h})",
    "기간 안의 기록 없음": "no records in this period",
    "리뷰·머지 대기 PR {n}": "PRs waiting for review/merge {n}",
    "티켓은 끝났는데 worktree 남음 {n} → stoner clean": "ticket closed but worktree left {n} → stoner clean",
    "세션 작업: {titles}": "session work: {titles}",
    "(티켓 없음)": "(no ticket)", "제목 없음": "untitled",
    "webhook 없음 → stoner config set slack_webhook <URL> 또는 STONER_SLACK_WEBHOOK":
        "no webhook → stoner config set slack_webhook <URL> or STONER_SLACK_WEBHOOK",
    "Slack 전송 실패: {err}": "Slack send failed: {err}",
    "Slack 으로 보냄": "sent to Slack",
    "저장: {path}": "saved: {path}",
    "커밋 {c} · PR 머지 {m} · 티켓 {n}": "{c} commits · {m} PRs merged · {n} tickets",
    " (최근 {n}개)": " (latest {n})", "커밋 {n}개": "commits {n}", "커밋 안 한 변경 파일 {n}개": "uncommitted files {n}", "외 {n}개": "and {n} more", "머지": "merged", "열린 PR": "open PRs",
    "이어서 할 일": "next up", "조사·검토": "research and reviews",
    "코드 변경 없이 세션에서 살펴본 일 (세션 제목 기준)": "looked into in sessions without code changes (by session title)",
    "PR 머지": "PRs merged", "진행한 티켓": "tickets worked", "세션 간 메시지": "messages between sessions",
    "정리한 worktree": "worktrees cleaned", "Jira 상태가 실제와 다름": "Jira status differs from reality",
    "오래 열린 PR {n}건": "{n} long-open PRs", "티켓은 끝났는데 worktree 남음 {n}개": "{n} closed tickets with worktrees left",
    "확인이 필요한 상태": "needs attention", "없음": "none", "어떤 일": "What", "상태·변화": "State",
    "한 일, 하고 있는 일": "Done and in progress",
    "요일별 커밋·머지 수": "commits and merges per day", "머지한 PR": "PRs merged", "내 커밋": "my commits",
    "티켓 {n}": "{n} tickets", "리뷰·머지를 기다리는 PR": "PRs waiting for review or merge",
    "{gen} 생성 · 커밋 {c} · PR 머지 {m} · 티켓 {n}": "generated {gen} · {c} commits · {m} PRs merged · {n} tickets",
    " · 요약 문장은 summarizer 가 작성": " · summary sentences written by the summarizer",
    "열려 있는 PR": "open PRs", "조사·검토 (코드 변경 없는 세션)": "research and reviews (sessions without code changes)",
    "이어서 할 일 (열린 PR)": "next up (open PRs)",
    "summarizer 없음 → stoner config set summarizer '<명령>' (예: claude -p)":
        "no summarizer → stoner config set summarizer '<command>' (e.g. claude -p)",
    "요약 실패 → 요약 없이 냄": "summary failed → report sent without it",
    "건강 지표": "health",
}
t = i18n.translator(_EN)
CLEANUP = {"worktree_gc", "worktree_removed"}


def period(kind: str, day: date, prev: bool) -> tuple[float, float, str]:
    """(시작, 끝, 표시용 이름). daily 는 그날 0시~다음날 0시, weekly 는 그 주 월요일~다음 월요일.
    prev 면 바로 앞 기간 (아침에 자동으로 돌릴 때 어제·지난주)."""
    if kind == "daily":
        start = day - timedelta(days=1 if prev else 0)
        end, label = start + timedelta(days=1), start.isoformat()
    else:
        start = day - timedelta(days=day.weekday()) - timedelta(weeks=1 if prev else 0)
        end = start + timedelta(weeks=1)
        label = f"{start.isoformat()} ~ {(end - timedelta(days=1)).isoformat()}"
    to_ts = lambda d: datetime(d.year, d.month, d.day).timestamp()
    return to_ts(start), to_ts(end), label


def build(conn, kind: str, start: float, end: float, label: str, now: float) -> dict:
    units, wts, prs, sessions = report._load(conn)
    events = conn.execute(
        "SELECT ts, work_unit_id, kind, summary, payload FROM event_log "
        "WHERE source != 'backfill' AND kind NOT LIKE 'health.v1.%' AND ts >= ? AND ts < ? ORDER BY ts", (start, end)).fetchall()
    by_unit: dict[str, list] = defaultdict(list)
    for ts, uid, ekind, summary, payload in events:
        if ekind in CLEANUP:  # 정리는 진행이 아니라서 요약 숫자로만 셈
            continue
        url = (json.loads(payload) if payload else {}).get("url")
        by_unit[uid or "-"].append({"ts": ts, "kind": ekind, "summary": i18n.tr(summary), "url": url})

    # 기간 안에 그 worktree 에서 실제로 작업한(worked_at) 세션. 참고만 한 worktree 는 빼서 진행 상황을 부풀리지 않음
    worked = conn.execute(
        "SELECT s.session_id, s.agent, s.title, w.work_unit_id, sw.worked_at FROM session_worktree sw "
        "JOIN agent_session s USING (session_id) LEFT JOIN worktree w ON w.path = sw.worktree_path "
        "WHERE sw.worked_at >= ? AND sw.worked_at < ? AND COALESCE(w.is_base, 0) = 0", (start, end)).fetchall()
    session_rows: dict[str, dict] = {}
    unit_sessions: dict[str, set] = defaultdict(set)
    for sid, agent, title, uid, at in worked:
        s = session_rows.setdefault(sid, {"id": sid, "agent": agent, "title": title, "units": set(), "last": 0})
        s["last"] = max(s["last"], at)
        if uid:
            s["units"].add(uid)
            unit_sessions[uid].add(title or sid[:8])

    work = []
    last_ts = lambda u: max([e["ts"] for e in by_unit.get(u, [])] + [
        s["last"] for s in session_rows.values() if u in s["units"]] + [0])
    for uid in sorted(set(by_unit) | set(unit_sessions), key=lambda u: (u == "-", -last_ts(u))):
        unit = units.get(uid, {})
        work.append({
            "id": uid, "ticket": unit.get("ticket_key"), "title": unit.get("title"),
            "jira_status": unit.get("jira_status"), "events": by_unit.get(uid, []),
            "sessions": sorted(unit_sessions.get(uid, ())),
        })

    msgs = conn.execute("SELECT kind, COUNT(*) FROM message WHERE created_at >= ? AND created_at < ? GROUP BY kind",
                        (start, end)).fetchall()
    msg_counts = dict(msgs)
    open_prs = [{"url": url, "number": n, "base": base, "title": title, "unit": uid}
                for url, n, base, title, uid in conn.execute(
                    "SELECT url, number, base, title, work_unit_id FROM pull_request WHERE state = 'OPEN' "
                    "ORDER BY first_seen_at")]
    closed_left = [u for u in units if report.is_closed(units[u]) and wts[u] and not all(w["is_base"] for w in wts[u])]
    count = lambda k: sum(1 for e in events if e[2] == k)
    return {
        "kind": kind, "label": label, "start": start, "end": end, "generated_at": now,
        "summary": {
            "pr_merged": count("pr_merged"), "pr_opened": count("pr_opened"),
            "jira_changed": count("jira_status_changed"), "sessions": len(session_rows),
            "cleaned": sum(1 for e in events if e[2] in CLEANUP),
            "tickets": sum(1 for w in work if w["ticket"]),
            "messages": sum(msg_counts.values()), "handoffs": msg_counts.get("handoff", 0),
        },
        "work": work,
        "sessions": [{**s, "units": sorted(s["units"])} for s in sorted(session_rows.values(), key=lambda s: -s["last"])],
        "open_prs": open_prs, "closed_with_worktree": sorted(closed_left),
    }


def brief(conn, day: date) -> dict:
    """그날 status report 의 요약 숫자 일부 (build 와 같은 기준). 화면을 갱신할 때마다 불러도 되게 인덱스로만 셈."""
    start, end, _ = period("daily", day, False)
    events = dict(conn.execute(
        "SELECT kind, COUNT(*) FROM event_log WHERE source != 'backfill' AND kind IN ('pr_merged', 'pr_opened') "
        "AND ts >= ? AND ts < ? GROUP BY kind", (start, end)))
    sessions = conn.execute(
        "SELECT COUNT(DISTINCT sw.session_id) FROM session_worktree sw JOIN agent_session s USING (session_id) "
        "LEFT JOIN worktree w ON w.path = sw.worktree_path "
        "WHERE sw.worked_at >= ? AND sw.worked_at < ? AND COALESCE(w.is_base, 0) = 0", (start, end)).fetchone()[0]
    handoffs = conn.execute("SELECT COUNT(*) FROM message WHERE kind = 'handoff' AND created_at >= ? AND created_at < ?",
                            (start, end)).fetchone()[0]
    return {"pr_merged": events.get("pr_merged", 0), "pr_opened": events.get("pr_opened", 0),
            "sessions": sessions, "handoffs": handoffs}


def _title(data: dict) -> str:
    return f"{t('일간 report') if data['kind'] == 'daily' else t('주간 report')} · {data['label']}"


def _summary_items(s: dict) -> list[str]:
    return [t("PR 머지 {n}", n=s["pr_merged"]), t("PR 새로 염 {n}", n=s["pr_opened"]),
            t("Jira 상태 변경 {n}", n=s["jira_changed"]), t("작업한 티켓 {n}", n=s["tickets"]),
            t("작업한 세션 {n}", n=s["sessions"]), t("정리한 worktree {n}", n=s["cleaned"]),
            t("주고받은 메시지 {n} (handoff {h})", n=s["messages"], h=s["handoffs"])]


def _unit_head(w: dict) -> str:
    head = w["ticket"] or t("(티켓 없음)") + " " + w["id"].removeprefix("untracked:")
    return f"{head} [{w['jira_status'] or '-'}] {w['title'] or ''}".rstrip()


def _when(ts: float, kind: str) -> str:
    return time.strftime("%H:%M" if kind == "daily" else "%m-%d %H:%M", time.localtime(ts))


def render_markdown(data: dict) -> str:
    out = [f"# {_title(data)}", "", *data.get("overdue_decisions", []), f"## {t('요약')}"] + [f"- {x}" for x in _summary_items(data["summary"])]
    out += ["", f"## {t('작업별 진행')}"]
    if not data["work"]:
        out.append(f"- {t('기간 안의 기록 없음')}")
    for w in data["work"]:
        out.append(f"- **{_unit_head(w)}**")
        for e in w["events"]:
            text = f"[{e['summary']}]({e['url']})" if e["url"] else e["summary"]
            out.append(f"  - {_when(e['ts'], data['kind'])} {text}")
        if w["sessions"]:
            out.append(f"  - {t('세션 작업: {titles}', titles=', '.join(w['sessions']))}")
    out += ["", f"## {t('세션')}"]
    for s in data["sessions"]:
        out.append(f"- `{s['id'][:8]}` {s['agent']} · {s['title'] or t('제목 없음')} · {', '.join(s['units']) or '-'}")
    if not data["sessions"]:
        out.append(f"- {t('기간 안의 기록 없음')}")
    out += ["", f"## {t('남은 일')}", f"- {t('리뷰·머지 대기 PR {n}', n=len(data['open_prs']))}"]
    out += [f"  - [#{p['number']} → {p['base']}]({p['url']}) {p['unit']} {p['title'] or ''}".rstrip()
            for p in data["open_prs"]]
    out.append(f"- {t('티켓은 끝났는데 worktree 남음 {n} → stoner clean', n=len(data['closed_with_worktree']))}")
    return "\n".join(out) + "\n"


def render_text(data: dict) -> str:
    """터미널용: Markdown 에서 링크·강조만 걷어냄."""
    import re
    text = render_markdown(data)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text).replace("**", "").replace("`", "")
    return re.sub(r"^#+ ", "", text, flags=re.M)


def render_slack(data: dict) -> str:
    """Slack mrkdwn: 제목은 *굵게*, 링크는 <url|text>."""
    import re
    text = render_markdown(data)
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"<\2|\1>", text).replace("**", "*")
    return re.sub(r"^#+ (.*)$", r"*\1*", text, flags=re.M)


def render_html(data: dict) -> str:
    e = html.escape
    s = data["summary"]
    cards = "".join(f'<div class="card"><b>{e(v.rsplit(" ", 1)[-1])}</b><span>{e(v.rsplit(" ", 1)[0])}</span></div>'
                    for v in _summary_items(s)[:6])
    rows = []
    for w in data["work"]:
        items = "".join(
            f'<li><time>{_when(x["ts"], data["kind"])}</time> '
            + (f'<a href="{e(x["url"])}">{e(x["summary"])}</a>' if x["url"] else e(x["summary"])) + "</li>"
            for x in w["events"])
        if w["sessions"]:
            items += f'<li class="muted">{e(t("세션 작업: {titles}", titles=", ".join(w["sessions"])))}</li>'
        rows.append(f"<section><h3>{e(_unit_head(w))}</h3><ul>{items}</ul></section>")
    sess = "".join(f"<tr><td><code>{e(x['id'][:8])}</code></td><td>{e(x['agent'])}</td>"
                   f"<td>{e(x['title'] or t('제목 없음'))}</td><td>{e(', '.join(x['units']) or '-')}</td></tr>"
                   for x in data["sessions"])
    prs = "".join(f'<li><a href="{e(p["url"])}">#{p["number"]} → {e(p["base"])}</a> {e(p["unit"])} '
                  f'{e(p["title"] or "")}</li>' for p in data["open_prs"])
    empty = f'<p class="muted">{e(t("기간 안의 기록 없음"))}</p>'
    return f"""<!doctype html>
<html lang="{i18n.lang()}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(_title(data))}</title>
<style>
:root {{ --bg:#fff; --fg:#1f2328; --muted:#656d76; --line:#d0d7de; --card:#f6f8fa; --accent:#0969da; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#0d1117; --fg:#e6edf3; --muted:#8d96a0; --line:#30363d;
  --card:#161b22; --accent:#4493f8; }} }}
body {{ margin:0; padding:24px 16px; background:var(--bg); color:var(--fg);
  font:15px/1.6 -apple-system, BlinkMacSystemFont, "Apple SD Gothic Neo", sans-serif; }}
main {{ max-width:880px; margin:0 auto; }} a {{ color:var(--accent); }} .muted, time {{ color:var(--muted); }}
.cards {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(130px, 1fr)); gap:8px; }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:8px; padding:10px 12px; }}
.card b {{ display:block; font-size:22px; }} .card span {{ color:var(--muted); font-size:13px; }}
section {{ border-top:1px solid var(--line); padding:4px 0; }} h3 {{ font-size:15px; margin:10px 0 4px; }}
ul {{ margin:0; padding-left:18px; }} table {{ border-collapse:collapse; width:100%; }}
td {{ border-top:1px solid var(--line); padding:6px 8px 6px 0; vertical-align:top; }}
</style></head><body><main>
<h1>{e(_title(data))}</h1>
{"".join(f"<p>{e(line)}</p>" for line in data.get("overdue_decisions", []))}
<div class="cards">{cards}</div>
<h2>{e(t("작업별 진행"))}</h2>{"".join(rows) or empty}
<h2>{e(t("세션"))}</h2>{f"<table>{sess}</table>" if sess else empty}
<h2>{e(t("남은 일"))}</h2>
<p>{e(t("리뷰·머지 대기 PR {n}", n=len(data["open_prs"])))}</p><ul>{prs}</ul>
<p>{e(t("티켓은 끝났는데 worktree 남음 {n} → stoner clean", n=len(data["closed_with_worktree"])))}</p>
</main></body></html>
"""


RENDER = {"text": render_text, "md": render_markdown, "html": render_html, "slack": render_slack,
          "json": lambda d: json.dumps(d, ensure_ascii=False, indent=2) + "\n"}


def post_slack(conn, data: dict, text: str | None = None) -> str:
    url = os.environ.get("STONER_SLACK_WEBHOOK") or store.get_setting(conn, "slack_webhook", "")
    if not url:
        raise SystemExit(t("webhook 없음 → stoner config set slack_webhook <URL> 또는 STONER_SLACK_WEBHOOK"))
    req = urllib.request.Request(url, data=json.dumps({"text": text or render_slack(data)}).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=15).read()
    except OSError as err:
        raise SystemExit(t("Slack 전송 실패: {err}", err=err))
    return t("Slack 으로 보냄")


def _md_day(ts: float) -> str:
    lt = time.localtime(ts)
    return f"{lt.tm_mon}/{lt.tm_mday}"


def _pr(p: dict, date: bool = False) -> str:
    when = f" ({_md_day(p['ts'])})" if date and p.get("ts") else ""
    return f"[{p['base']} #{p['number']}]({p['url']}){when}"


def _commit_lines(w: dict) -> list[str]:
    texts = list(dict.fromkeys(c["text"] for c in w["commits"]))
    return texts[-MAX_COMMITS:]


def _summary_lines(data: dict) -> list[str]:
    summary = data.get("summary") or []
    return [summary] if isinstance(summary, str) else list(summary)


def buckets(data: dict) -> dict:
    """작업 상태와 해야 할 일 목록."""
    items = [w for g in data["groups"] for w in g["items"]]
    active = [w for w in items if w["now"] in ("ask", "doing", "review", "waiting")]
    return {"done": [w for w in items if w["now"] == "done"], "doing": active,
            "memos": data.get("memos") or [], "next": [w for w in active if w.get("todo")],
            "todo_tickets": data.get("todo_tickets") or []}


def _unit_key(unit: str | None) -> str:
    return (unit or "").removeprefix("untracked:").split("/")[-1].removeprefix("repo:")


def _name(w: dict) -> str:
    return f"`{w['ticket']}` {w['title'] or ''}" if w["ticket"] else (w["title"] or "")


def _delivery(w: dict) -> str:
    return f" · {w['stage']}" if w["stage_kind"] != "doing" or w["stage"] != t("진행 중") else ""


def _task_text(w: dict) -> str:
    return " · ".join(f"#{k['id']} {k['title']}" for k in w["tasks"])


def _md_ticket(w: dict, group: dict) -> list[str]:
    out = [f"### {_name(w)} — {w['now_label']}{_delivery(w)}"]
    other_tags = [f"#{tag}" for tag in w["tags"] if f"#{tag}" != group["name"]]
    if other_tags:
        out.append(" ".join(other_tags))
    if w["tasks"]:
        out.append(f"- {t('할 일')}: {_task_text(w)}")
    if w.get("what"):
        out.append(w["what"])
    for label, k in ((t("완료"), "done"), (t("진행 중"), "doing"), (t("해야 할 것"), "todo")):
        if w.get(k) and not (k == "todo" and w["now"] == "done"):
            out.append(f"- {label}: " + "; ".join(w[k]))
    prs = w["merged"] + w["open_now"]
    if prs:
        out.append("- PR: " + " · ".join(_pr(p, p in w["merged"]) for p in prs))
    if w.get("session_list"):
        out.append(f"- {t('세션')}: " + ", ".join(f"[{x['agent']}] {x['title'] or t('(제목 없음)')}" for x in w["session_list"]))
    if w.get("files"):
        more = len(w["files"]) - MAX_FILES
        out.append(f"- {t('커밋 안 한 변경 파일 {n}개', n=len(w['files']))}: " + ", ".join(f"`{x}`" for x in w["files"][:MAX_FILES])
                   + (f" {t('외 {n}개', n=more)}" if more > 0 else ""))
    return out + [""]


def render_work_markdown(data: dict) -> str:
    """요약, 목표·태그별 작업, 해야 할 일, 세션."""
    out = [f"# {_title(data)}", "", *data.get("overdue_decisions", [])]
    if data.get("summary"):
        out += [f"- {x}" for x in _summary_lines(data)] + [""]
    b = buckets(data)
    for g in data["groups"]:
        out += [f"## {g['name']} {len(g['items'])}", ""]
        if g["head"]:
            out += [*g["head"], ""]
        for w in g["items"]:
            out += _md_ticket(w, g)
    if requests := data["completed_requests"]:
        out += [f"## {t('그 밖의 완료 요청 {n}건', n=len(requests))}", "",
                *[f"- #{k['id']} {k['title']}" for k in requests], ""]
    out += [f"## {t('해야 할 일')}", "", f"### {t('열린 메모')} {len(b['memos'])}"]
    out += [f"- #{m['id']} " + (f"`{_unit_key(m['unit'])}` " if m["unit"] else "") + memo.summary(m["body"])
            for m in b["memos"]] or [f"- {t('없음')}"]
    out += ["", f"### {t('진행 중인 티켓의 다음 할 일')} {len(b['next'])}"]
    out += [f"- {_name(w)}: " + "; ".join(w["todo"]) for w in b["next"]] or [f"- {t('없음')}"]
    out += ["", f"### {t('Jira 백로그')} {len(b['todo_tickets'])}"]
    out += [f"- `{x['ticket']}` {x['title'] or ''}" for x in b["todo_tickets"]] or [f"- {t('없음')}"]
    out.append("")
    worked = [x for x in data.get("sessions") or [] if _worked(x)]
    if data.get("sessions"):
        out += [f"## {t('세션')} {len(data['sessions'])}", ""]
        for x in worked:
            parts = [", ".join(k["ticket"] or k["title"] or "" for k in x["tickets"])] if x["tickets"] else []
            if x["prs"]:
                parts.append("PR " + " · ".join(_pr(p) for p in x["prs"]))
            out.append(f"- [{x['agent']}] {x['title'] or t('(제목 없음)')}" + (" — " + " / ".join(parts) if parts else ""))
        talk = len(data["sessions"]) - len(worked)
        if talk:
            out.append(f"- {t('대화만 한 세션 {n}개', n=talk)}")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def render_work_slack(data: dict) -> str:
    """Slack 용 요약과 묶음별 작업 한 줄."""
    b = buckets(data)
    out = [f"*{_title(data)}*", "", *data.get("overdue_decisions", [])]
    out += [f"• {x}" for x in _summary_lines(data)]
    for g in data["groups"]:
        out += ["", f"*{g['name']} {len(g['items'])}*"]
        if g["head"]:
            out.append(g["head"][0])
        out += [f"• [{w['now_label']}] {_name(w)}" +
                (f" — {w['stage']}" if _delivery(w) else "") for w in g["items"]]
    if requests := data["completed_requests"]:
        out += ["", t("그 밖의 완료 요청 {n}건", n=len(requests))]
    out += ["", f"*{t('해야 할 일')}*", f"_{t('열린 메모')} {len(b['memos'])}_"]
    out += [f"• #{m['id']} " + (f"`{_unit_key(m['unit'])}` " if m["unit"] else "") + memo.summary(m["body"])
            for m in b["memos"]] or [f"• {t('없음')}"]
    out.append(f"_{t('진행 중인 티켓의 다음 할 일')} {len(b['next'])}_")
    out += [f"• {_name(w)}: " + "; ".join(w["todo"]) for w in b["next"]] or [f"• {t('없음')}"]
    out.append(f"_{t('Jira 백로그')} {len(b['todo_tickets'])}_")
    return "\n".join(out) + "\n"


def _to_text(md: str) -> str:
    md = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", md).replace("**", "").replace("`", "")
    return re.sub(r"^#+ ", "", md, flags=re.M)



WORK_CSS = """
/* 한 화면에 한 가지: 머리(기간·요약·숫자) → 요일 고르기 → [작업 | 세션] → 상태별 티켓 목록(줄을 누르면 펼침) */
:root {
  --bg:#f4f5f2; --surface:#ffffff; --sunken:#f0f2ee; --fg:#1a1e1c; --muted:#5f6864; --faint:#98a19d; --line:#e2e6e2;
  --accent:#2f6b57; --accent-soft:#e4f0ea; --merged:#6a4fc0; --open:#2d7d46; --wait:#a86a00; --wait-soft:#fbf1dc;
  --claude:#c2410c; --codex:#0f766e; --gemini:#1d4ed8;
  --body:"IBM Plex Sans KR", -apple-system, "Apple SD Gothic Neo", "Malgun Gothic", sans-serif;
  --mono:"IBM Plex Mono", ui-monospace, Menlo, monospace;
}
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) {
  --bg:#111513; --surface:#181d1b; --sunken:#141917; --fg:#e4ebe8; --muted:#97a39e; --faint:#5f6b66; --line:#28302d;
  --accent:#6cc7a5; --accent-soft:#1c2b25; --merged:#ab95f2; --open:#6bcf8a; --wait:#e6ad55; --wait-soft:#2c2416;
  --claude:#fb923c; --codex:#2dd4bf; --gemini:#60a5fa; color-scheme:dark; } }
:root[data-theme="dark"] {
  --bg:#111513; --surface:#181d1b; --sunken:#141917; --fg:#e4ebe8; --muted:#97a39e; --faint:#5f6b66; --line:#28302d;
  --accent:#6cc7a5; --accent-soft:#1c2b25; --merged:#ab95f2; --open:#6bcf8a; --wait:#e6ad55; --wait-soft:#2c2416;
  --claude:#fb923c; --codex:#2dd4bf; --gemini:#60a5fa; color-scheme:dark; }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--fg); font:15px/1.6 var(--body); word-break:keep-all; overflow-wrap:break-word;
  padding:36px max(16px, env(safe-area-inset-right, 0px)) 56px max(16px, env(safe-area-inset-left, 0px)); }
main { max-width:920px; margin:0 auto; display:grid; gap:24px; }
a { color:var(--accent); text-decoration:none; } a:hover { text-decoration:underline; }
a:focus-visible, button:focus-visible, summary:focus-visible { outline:2px solid var(--accent); outline-offset:2px; border-radius:6px; }
code, .key, .chip, .num, time { font-family:var(--mono); }
[hidden] { display:none !important; }

.brand { display:flex; align-items:center; gap:10px; color:var(--fg); }
.brand svg { width:30px; height:27px; flex:none; }
.stone { position:relative; display:inline-flex; padding:0; border:0; background:none; cursor:pointer; border-radius:8px; }
.stone svg { display:block; overflow:visible; transform-origin:50% 80%; }
.stone .rock { transition:fill .25s; }
.stone .eyes { transform-box:fill-box; transform-origin:center; transition:transform .15s; }
.stone .brow, .stone .mouth.flat, .stone .mouth.frown, .stone .vein { display:none; }
.stone .vein { position:absolute; top:-10px; right:-8px; font-size:14px; }
.stone[data-mood="2"] .eyes { transform:scaleY(.45); }
.stone[data-mood="2"] .mouth.smile, .stone[data-mood="3"] .mouth.smile, .stone[data-mood="4"] .mouth.smile,
.stone[data-mood="5"] .mouth.smile { display:none; }
.stone[data-mood="2"] .mouth.flat, .stone[data-mood="5"] .mouth.flat { display:inline; }
.stone[data-mood="3"] .brow, .stone[data-mood="4"] .brow { display:inline; }
.stone[data-mood="3"] .mouth.frown, .stone[data-mood="4"] .mouth.frown { display:inline; }
.stone[data-mood="3"] .rock { fill:#e8590c; }
.stone[data-mood="4"] .rock { fill:#e03131; }
.stone[data-mood="4"] .vein { display:block; }
.stone[data-mood="5"] .rock { fill:#868e96; }
.stone[data-mood="5"] .eyes { transform:scaleY(.25); }
.brand { position:relative; }
.say { position:absolute; left:-4px; top:calc(100% + 8px); z-index:5; font:600 12px var(--body); color:var(--fg);
  white-space:nowrap; background:var(--surface); border:1px solid var(--line); border-radius:10px; padding:4px 9px;
  box-shadow:0 4px 14px rgb(0 0 0 / .12); pointer-events:none; }
.say::before { content:""; position:absolute; left:14px; top:-5px; width:8px; height:8px; background:var(--surface);
  border-left:1px solid var(--line); border-top:1px solid var(--line); transform:rotate(45deg); }
.say:empty { display:none; }
/* 돌 비 (STORM_AT 번 넘게 누르면) */
.rockfall { position:fixed; inset:0; z-index:100; pointer-events:none; overflow:hidden;
  background:radial-gradient(circle at 50% 45%, rgb(224 49 49 / .18), transparent 60%); transition:opacity .5s; }
.rockfall.out { opacity:0; }
.rockfall i { position:absolute; top:-60px; font-style:normal; animation:rockfall linear forwards; }
.bigstone { position:absolute; inset:0; display:grid; place-items:center; align-content:center; gap:14px; }
.bigstone .stone { pointer-events:none; }
.bigstone .stone svg { width:min(42vw, 260px); height:auto; }
.bigstone .stone .vein { font-size:min(10vw, 64px); top:-6%; right:-6%; }
.bigstone b { font:900 clamp(26px, 6vw, 56px)/1.1 var(--body); color:#e03131; letter-spacing:-.02em;
  text-shadow:0 3px 0 var(--surface), 0 8px 24px rgb(0 0 0 / .25); }
@keyframes rockfall { to { transform:translateY(calc(100vh + 120px)) rotate(var(--spin)); } }
@media (prefers-reduced-motion:no-preference) {
  .bigstone { animation:pop .45s cubic-bezier(.2, 1.6, .4, 1) both; }
  .bigstone .stone svg { animation:shake .16s ease infinite; }
  body.quake main { animation:quake .12s linear infinite; }
  @keyframes pop { from { transform:scale(.2); opacity:0; } }
  @keyframes quake { 25% { transform:translate(-6px, 3px) rotate(-.4deg); } 50% { transform:translate(5px, -4px); }
    75% { transform:translate(-4px, -2px) rotate(.4deg); } }
}
@media (prefers-reduced-motion:no-preference) {
  .stone.hit[data-mood="1"] svg { animation:hop .35s ease; }
  .stone.hit[data-mood="2"] svg { animation:hop .3s ease; }
  .stone.hit[data-mood="3"] svg { animation:shake .3s ease; }
  .stone.hit[data-mood="4"] svg { animation:shake .18s ease 3; }
  @keyframes hop { 40% { transform:translateY(-5px) scale(1.06, .95); } }
  @keyframes shake { 25% { transform:translateX(-3px) rotate(-6deg); } 75% { transform:translateX(3px) rotate(6deg); } }
}
.brand .word { font:700 17px/1 var(--mono); letter-spacing:-.02em; }
.brand .sep { width:1px; height:16px; background:var(--line); }
.brand .period-label { font:500 12px/1 var(--mono); letter-spacing:.06em; color:var(--muted); }
h1 { font-size:clamp(26px, 4vw, 34px); line-height:1.2; letter-spacing:-.01em; margin:16px 0 12px; }
.lead { margin:0; padding:0; list-style:none; display:grid; gap:6px; font-size:15px; max-width:70ch; }
.lead li { position:relative; padding-left:18px; }
.lead li::before { content:""; position:absolute; left:2px; top:.62em; width:7px; height:7px; border-radius:2px;
  background:var(--accent); transform:rotate(45deg); }
.stats { display:flex; flex-wrap:wrap; gap:8px 28px; margin-top:18px; color:var(--muted); font-size:13.5px; }
.stats b { display:block; font:600 22px/1.1 var(--mono); color:var(--fg); }

/* 요일 고르기: 막대 높이 = 그날 커밋·머지 수. 누르면 그날만, 다시 누르면 주 전체 */
.days { display:grid; grid-template-columns:repeat(8, minmax(0, 1fr)); gap:6px; background:var(--surface);
  border:1px solid var(--line); border-radius:14px; padding:8px; }
.days button { display:grid; grid-template-rows:40px auto; gap:4px; align-items:end; justify-items:center; padding:6px 4px;
  background:none; border:1px solid transparent; border-radius:10px; cursor:pointer; color:var(--muted); font:inherit; }
.days button:hover:not(:disabled) { background:var(--sunken); }
.days button[aria-pressed="true"] { background:var(--accent-soft); border-color:color-mix(in srgb, var(--accent) 35%, transparent); color:var(--fg); }
.days button:disabled { cursor:default; opacity:.45; }
.days i { width:100%; max-width:34px; border-radius:4px 4px 2px 2px; background:var(--accent); min-height:2px; }
.days button:disabled i { background:var(--line); }
.days .all i { background:none; border:1px dashed var(--line); height:40px !important; }
.days span { font:500 12px/1.3 var(--mono); text-align:center; }
.days small { display:block; color:var(--faint); font-size:11px; }

.alert { display:flex; flex-wrap:wrap; gap:6px 16px; align-items:baseline; padding:10px 14px; border-radius:12px;
  background:var(--wait-soft); border:1px solid color-mix(in srgb, var(--wait) 30%, transparent); font-size:13.5px; }
.alert b { color:var(--wait); font-weight:600; }
.alert details summary { cursor:pointer; list-style:none; color:var(--fg); }
.alert details summary::-webkit-details-marker { display:none; }
.alert details[open] { flex-basis:100%; }
.alert details ul { margin:6px 0 0; padding-left:18px; color:var(--muted); }

.views { display:inline-flex; gap:2px; padding:3px; background:var(--sunken); border:1px solid var(--line); border-radius:10px; }
.views button { font:500 14px var(--body); color:var(--muted); background:none; border:0; border-radius:8px; padding:6px 14px; cursor:pointer; }
.views button[aria-selected="true"] { background:var(--surface); color:var(--fg); box-shadow:0 1px 2px rgb(0 0 0 / .08); }
.views .n { font:12px var(--mono); color:var(--faint); margin-left:4px; }
.day-lead { padding:12px 16px; background:var(--surface); border:1px solid var(--line); border-radius:12px; }

.group { display:grid; gap:8px; }
.group > h2 { margin:6px 0 0; font-size:15px; display:flex; align-items:center; gap:8px; }
.group > h2::before { content:""; width:8px; height:8px; border-radius:50%; background:var(--line); }
.group.doing > h2::before { background:var(--open); }
.group.next > h2::before { background:var(--wait); }
.group > h2 .n { font:500 12px var(--mono); color:var(--faint); }
.list { margin:0; padding:0; list-style:none; background:var(--surface); border:1px solid var(--line); border-radius:12px; overflow:hidden; }
.list > li + li { border-top:1px solid var(--line); }
.none { padding:12px 16px; color:var(--faint); font-size:13.5px; }

/* 티켓 한 줄: 키 · 제목 · 단계 / 다음 할 일 · PR·세션 수. 누르면 자세히 */
.t > summary { list-style:none; cursor:pointer; display:grid; grid-template-columns:78px minmax(0, 1fr) auto; column-gap:12px;
  row-gap:2px; padding:11px 16px; align-items:baseline; }
.t > summary::-webkit-details-marker { display:none; }
.t > summary:hover { background:var(--sunken); }
.t[open] > summary { background:var(--sunken); }
.key { font-size:12px; color:var(--muted); }
.title { font-weight:500; min-width:0; }
.title .theme { display:inline-block; margin-left:8px; font-size:12px; font-weight:400; color:var(--faint); }
.group-notes { white-space:pre-wrap; overflow-wrap:anywhere; margin:0 0 10px; font:13px/1.6 var(--mono); }
.badges { display:flex; flex-wrap:wrap; justify-content:flex-end; gap:4px; }
.now { font-size:12px; font-weight:600; color:var(--muted); }
.now.doing { color:var(--open); }
.now.ask, .now.review { color:var(--wait); }
.now.done { color:var(--accent); }
.stage { justify-self:end; font-size:12px; padding:1px 9px; border-radius:999px; white-space:nowrap;
  background:var(--sunken); color:var(--muted); border:1px solid var(--line); }
.stage.done { color:var(--accent); background:var(--accent-soft); border-color:transparent; }
.stage.wait { color:var(--wait); background:var(--wait-soft); border-color:transparent; }
.sub { grid-column:2 / -1; display:flex; flex-wrap:wrap; gap:4px 14px; font-size:12.5px; color:var(--muted); }
.sub .next { color:var(--fg); }
.sub .next::before { content:"↳ "; color:var(--faint); }
.num { font-size:12px; }
.num .m { color:var(--merged); } .num .o { color:var(--open); }
.body { padding:4px 16px 16px 106px; display:grid; gap:12px; font-size:14px; }
.body p { margin:0; max-width:68ch; }
.cols { display:grid; grid-template-columns:repeat(3, minmax(0, 1fr)); gap:12px; }
.cols section { background:var(--sunken); border-radius:10px; padding:10px 12px; }
.cols h4 { margin:0 0 4px; font-size:12px; font-weight:600; color:var(--muted); display:flex; align-items:center; gap:6px; }
.cols h4::before { content:""; width:7px; height:7px; border-radius:50%; background:var(--line); }
.cols .done h4::before { background:var(--accent); } .cols .doing h4::before { background:var(--open); }
.cols .todo h4::before { background:var(--wait); }
.cols ul { margin:0; padding-left:16px; display:grid; gap:2px; font-size:13px; }
.row { display:flex; flex-wrap:wrap; gap:6px; align-items:center; }
.row > .label { font-size:12px; color:var(--faint); width:64px; flex:none; }
.chip { font-size:12px; padding:1px 8px; border-radius:6px; border:1px solid var(--line); background:var(--surface); color:var(--fg); white-space:nowrap; }
.chip.merged { border-color:color-mix(in srgb, var(--merged) 40%, transparent); color:var(--merged); }
.chip.open { border-color:color-mix(in srgb, var(--open) 40%, transparent); color:var(--open); }
.chip.more, .chip.tk { color:var(--muted); }
.agent { font:500 11.5px var(--mono); padding:1px 7px; border-radius:999px; border:1px solid var(--line); color:var(--muted); }
.agent.claude { color:var(--claude); border-color:color-mix(in srgb, var(--claude) 40%, transparent); }
.agent.codex { color:var(--codex); border-color:color-mix(in srgb, var(--codex) 40%, transparent); }
.agent.gemini { color:var(--gemini); border-color:color-mix(in srgb, var(--gemini) 40%, transparent); }
.sess { margin:0; padding:0; list-style:none; display:grid; gap:4px; }
.sess li { display:flex; flex-wrap:wrap; gap:6px; align-items:center; font-size:13px; }
details.commits summary { cursor:pointer; color:var(--muted); font-size:12.5px; list-style:none; }
details.commits summary::before { content:"▸ "; } details.commits[open] summary::before { content:"▾ "; }
details.commits ul { margin:4px 0 0; padding-left:18px; color:var(--muted); font-size:13px; }
.more-rows > summary { list-style:none; cursor:pointer; padding:10px 16px; color:var(--muted); font-size:13px; }
.more-rows > summary::-webkit-details-marker { display:none; }
.more-rows > summary::before { content:"▸ "; } .more-rows[open] > summary::before { content:"▾ "; }
.plain { display:grid; grid-template-columns:78px minmax(0, 1fr); column-gap:12px; padding:10px 16px; font-size:14px; }
.plain small { grid-column:2; color:var(--faint); font-size:12px; }
.plain small.todo { color:var(--fg); font-size:13px; }
.memo-detail summary { cursor:pointer; }
.memo-detail p { white-space:pre-wrap; overflow-wrap:anywhere; margin:6px 0 0; }
.subgroup, .fold { display:grid; gap:6px; }
.group h3 { margin:4px 0 0; font-size:13.5px; font-weight:600; color:var(--muted); display:flex; align-items:baseline; gap:6px; }
.group h3 .n { font:500 12px var(--mono); color:var(--faint); }
.fold > summary { list-style:none; cursor:pointer; display:flex; align-items:baseline; gap:10px; }
.fold > summary::-webkit-details-marker { display:none; }
.fold > summary h3::before { content:"▸"; color:var(--faint); font-size:11px; }
.fold[open] > summary h3::before { content:"▾"; }
.fold .hint { font-size:12px; color:var(--faint); }
.fold[open] .hint { display:none; }

/* 세션: 에이전트 · 제목 · 기간 / 다룬 티켓 · PR */
.s > summary { list-style:none; cursor:pointer; display:grid; grid-template-columns:64px minmax(0, 1fr) auto; column-gap:12px;
  row-gap:4px; padding:10px 16px; align-items:baseline; }
.s > summary::-webkit-details-marker { display:none; }
.s > summary:hover, .s[open] > summary { background:var(--sunken); }
.s .when { font:12px var(--mono); color:var(--faint); white-space:nowrap; }
.s .sub { grid-column:2 / -1; }
.s .body { padding-left:92px; }
.foot { color:var(--faint); font-size:12.5px; border-top:1px solid var(--line); padding-top:14px; margin:8px 0 0; }
@media (max-width:720px) {
  .days { grid-template-columns:repeat(4, minmax(0, 1fr)); }
  .t > summary, .plain { grid-template-columns:minmax(0, 1fr) auto; }
  .t .key, .plain .key { grid-column:1 / -1; }
  .sub, .plain small { grid-column:1 / -1; }
  .body, .s .body { padding-left:16px; }
  .cols { grid-template-columns:minmax(0, 1fr); }
  .s > summary { grid-template-columns:minmax(0, 1fr) auto; }
}
"""

WORK_JS = """
// 이스터에그: 돌을 자꾸 누르면 화남. 잠시 멈추면 (많이 화났으면 잠깐 토라졌다가) 원래대로
(() => {
  const stone = document.querySelector('.stone'), say = document.querySelector('.say');
  if (!stone) return;
  const ko = document.documentElement.lang === 'ko';
  const MSG = ko ? [[], ['헤헤', '간지러워', '안녕'], ['음…', '왜 자꾸 눌러', '그만~'], ['그만 눌러!', '화났음', '돌도 아픔'],
                    ['진짜 화났음!!', '돌 던진다?', '으아아']]
                 : [[], ['hehe', 'that tickles', 'hi'], ['hmm…', 'why again', 'stop~'], ['stop it!', 'angry now', 'rocks feel too'],
                    ['REALLY ANGRY!!', 'want a rock?', 'argh']];
  // 한 번 터지면(vented) 그 뒤로는 계속 눌러도 차분하게만 반응함 (페이지를 다시 열기 전까지)
  const CALM = ko ? ['…후.', '이제 괜찮아', '평온…', '돌은 원래 조용함'] : ['…phew.', "I'm fine now", 'calm…', 'rocks are quiet'];
  let n = 0, timer, storming = false, vented = false;
  const mood = m => { stone.dataset.mood = m; };
  const STORM_AT = 30;  // 이만큼 누르면 화면 전체에 돌 비
  function storm() {
    storming = true; vented = true; clearTimeout(timer);
    const calm = matchMedia('(prefers-reduced-motion: reduce)').matches;
    const layer = document.createElement('div');
    layer.className = 'rockfall'; layer.setAttribute('aria-hidden', 'true');
    if (!calm) {
      for (let i = 0; i < 48; i++) {
        const r = document.createElement('i');
        r.textContent = '🪨';
        r.style.cssText = `left:${Math.random() * 100}%;font-size:${16 + Math.random() * 30}px;` +
          `animation-delay:${Math.random() * 1.2}s;animation-duration:${1.1 + Math.random() * 1.1}s;` +
          `--spin:${(Math.random() * 720 - 360) | 0}deg`;
        layer.appendChild(r);
      }
      document.body.classList.add('quake');
    }
    const big = document.createElement('div');
    big.className = 'bigstone';
    const face = stone.cloneNode(true); face.removeAttribute('aria-label'); face.tabIndex = -1; face.dataset.mood = '4';
    face.querySelector('.say') && face.querySelector('.say').remove();
    big.appendChild(face);
    const shout = document.createElement('b');
    const SHOUTS = ko ? ['돌 던지지 마!!!', '그만 건드려!!!', '나도 돌이라고!!!', '돌 맞아 볼래?!!', '돌아버리겠네!!!', '이게 돌로 보여?!']
                      : ['STOP THROWING ROCKS!!!', 'STOP POKING ME!!!', "I'M A ROCK TOO!!!", 'WANT A ROCK?!!',
                         "I'M LOSING IT!!!", 'DO I LOOK LIKE A ROCK?!'];
    shout.textContent = SHOUTS[Math.floor(Math.random() * SHOUTS.length)];  // 터질 때마다 하나
    big.appendChild(shout);
    layer.appendChild(big);
    document.body.appendChild(layer);
    say.textContent = ko ? '💥' : '💥';
    setTimeout(() => {
      layer.classList.add('out'); document.body.classList.remove('quake');
      // 삐짐 → 한숨 → 원래 얼굴로 천천히 가라앉음
      setTimeout(() => { layer.remove(); storming = false; mood(5); say.textContent = ko ? '…삐짐.' : '…sulking.';
        timer = setTimeout(() => { mood(2); say.textContent = CALM[0];
          timer = setTimeout(reset, 1800); }, 2200); }, 500);
    }, 3000);
  }
  stone.addEventListener('click', () => {
    if (storming) return;
    clearTimeout(timer);
    if (vented) {
      mood(1); stone.classList.remove('hit'); void stone.offsetWidth; stone.classList.add('hit');
      say.textContent = CALM[(n = n + 1) % CALM.length];
      timer = setTimeout(reset, 2200);
      return;
    }
    n++;
    if (n >= STORM_AT) { mood(4); storm(); return; }
    const level = n < 5 ? 1 : n < 10 ? 2 : n < 16 ? 3 : 4;
    mood(level);
    stone.classList.remove('hit'); void stone.offsetWidth; stone.classList.add('hit');
    say.textContent = MSG[level][n % MSG[level].length];
    timer = setTimeout(() => {
      if (n >= 16) { mood(5); say.textContent = ko ? '…휴.' : '…phew.'; timer = setTimeout(reset, 1800); }
      else reset();
    }, 2200);
  });
  function reset() { n = 0; mood(0); say.textContent = ''; }
})();
// [작업 | 세션] × 기간(주 전체·요일). 요일을 다시 누르면 주 전체로
let view = 'work', period = 'all';
function show() {
  document.querySelectorAll('.period').forEach(p => p.hidden = p.dataset.period !== period);
  document.querySelectorAll('.period [data-view]').forEach(x => x.hidden = x.dataset.view !== view);
  document.querySelectorAll('.views button').forEach(x => x.setAttribute('aria-selected', x.dataset.view === view));
  document.querySelectorAll('.days button').forEach(x => x.setAttribute('aria-pressed', x.dataset.period === period));
}
document.querySelectorAll('.views button').forEach(x => x.addEventListener('click', () => { view = x.dataset.view; show(); }));
document.querySelectorAll('.days button').forEach(x => x.addEventListener('click', () => {
  period = period === x.dataset.period ? 'all' : x.dataset.period; show();
}));
// 'stoner' 글자: stoner top 웹에서 연 리포트면 누를 때 대시보드로. 웹 주소·토큰은 바깥 창(뷰어)만 알고
// 리포트에는 넣지 않음 (파일 리포트는 채널 첨부로 밖에 나감). 파일로 연 리포트는 여는 방법만 알려 줌
(() => {
  const word = document.querySelector('.brand .word');
  if (!word) return;
  const ko = document.documentElement.lang === 'ko';
  if (window.parent === window) {
    word.title = ko ? 'stoner top --web 으로 대시보드 열기' : 'Open the dashboard with stoner top --web';
    return;
  }
  const home = () => window.parent.postMessage('stoner:home', '*');
  word.title = ko ? 'stoner top 으로' : 'Back to stoner top';
  word.setAttribute('role', 'link');
  word.tabIndex = 0;
  word.style.cursor = 'pointer';
  word.addEventListener('click', home);
  word.addEventListener('keydown', ev => { if (ev.key === 'Enter') home(); });
})();
"""

DAYS_KO = "월화수목금토일"
# 돌멩이 로고 (TUI 마스코트 ( •ᴗ• ) 와 같은 얼굴). 색은 테마 토큰을 따름
LOGO = ('<svg viewBox="0 0 68 60" aria-label="stoner" role="img">'
        '<path d="M10 40C4 30 9 15 22 9c11-5 26-4 35 4 9 8 11 21 6 30-5 9-17 14-30 13C21 55 14 49 10 40z" '
        'fill="var(--accent)"/>'
        '<path d="M18 20c5-5 13-7 20-6" stroke="var(--surface)" stroke-opacity=".35" stroke-width="3" fill="none" '
        'stroke-linecap="round"/>'
        '<circle cx="26" cy="32" r="3.2" fill="var(--surface)"/><circle cx="44" cy="32" r="3.2" fill="var(--surface)"/>'
        '<path d="M30 39q5 5 10 0" stroke="var(--surface)" stroke-width="2.6" fill="none" stroke-linecap="round"/>'
        '</svg>')


def favicon(accent: str = "#2f6b57", surface: str = "#ffffff") -> str:
    """로고를 파비콘으로. 브라우저 탭에서는 CSS 변수를 못 써서 색을 직접 넣음 (팔레트마다 돌 색이 바뀜)."""
    from urllib.parse import quote
    svg = (LOGO.replace(' aria-label="stoner" role="img"', ' xmlns="http://www.w3.org/2000/svg"')
           .replace("var(--accent)", accent).replace("var(--surface)", surface))
    return "data:image/svg+xml," + quote(svg)


FAVICON = favicon()


def _report_favicon(data: dict) -> str:
    """리포트 팔레트의 강조색 돌. 팔레트가 없거나 Sage 면 기본 색."""
    from stoner import palettes
    name = (data.get("palette") or {}).get("name")
    colors = next((c.split() for n, _, _, c in palettes.PALETTES if n == name), None)
    if not colors:
        return FAVICON
    keys = dict(zip(palettes.KEYS, colors))
    return favicon(keys["accent"], keys["surface"])

# 머리의 돌멩이 (이스터에그): 누를수록 기분이 바뀜. 표정 부품은 CSS 로 켜고 끔 (파비콘은 LOGO 그대로)
STONE = ('<button type="button" class="stone" data-mood="0" aria-label="stoner">'
         '<svg viewBox="0 0 68 60" aria-hidden="true">'
         '<path class="rock" d="M10 40C4 30 9 15 22 9c11-5 26-4 35 4 9 8 11 21 6 30-5 9-17 14-30 13C21 55 14 49 10 40z" '
         'fill="var(--accent)"/>'
         '<path d="M18 20c5-5 13-7 20-6" stroke="var(--surface)" stroke-opacity=".35" stroke-width="3" fill="none" '
         'stroke-linecap="round"/>'
         '<g class="brow"><path d="M20 24l10 3M50 24l-10 3" stroke="var(--surface)" stroke-width="2.6" stroke-linecap="round"/></g>'
         '<g class="eyes"><circle cx="26" cy="32" r="3.2" fill="var(--surface)"/><circle cx="44" cy="32" r="3.2" fill="var(--surface)"/></g>'
         '<path class="mouth smile" d="M30 39q5 5 10 0" stroke="var(--surface)" stroke-width="2.6" fill="none" stroke-linecap="round"/>'
         '<path class="mouth flat" d="M30 41h10" stroke="var(--surface)" stroke-width="2.6" fill="none" stroke-linecap="round"/>'
         '<path class="mouth frown" d="M30 43q5-5 10 0" stroke="var(--surface)" stroke-width="2.6" fill="none" stroke-linecap="round"/>'
         '</svg><span class="vein" aria-hidden="true">💢</span></button><span class="say" aria-live="polite"></span>')



PR_CHIPS = 4  # 접힌 줄·세션 줄에 보이는 PR 수 (나머지는 +n)


def _pr_chips(prs: list, limit: int | None = None) -> str:
    """PR 칩: 운영 PR → 열린 PR → 나머지 순. 머지는 보라, 열림은 초록."""
    e = html.escape
    seen, ordered = set(), []
    for p in sorted(prs, key=lambda p: (not p.get("prod"), p["state"] != "OPEN", -(p.get("number") or 0))):
        if p["url"] not in seen:
            seen.add(p["url"])
            ordered.append(p)
    shown = ordered[:limit] if limit else ordered
    out = "".join(f'<a class="chip {"open" if p["state"] == "OPEN" else "merged"}" href="{e(p["url"])}" '
                  f'title="{e(p.get("text") or "")}">{e(p["base"])} #{p["number"]}</a>' for p in shown)
    if len(ordered) > len(shown):
        out += f'<span class="chip more">+{len(ordered) - len(shown)}</span>'
    return out


def _agents(sessions: list) -> str:
    counts: dict[str, int] = {}
    for x in sessions:
        counts[x["agent"]] = counts.get(x["agent"], 0) + 1
    return " · ".join(f"{a} {n}" for a, n in counts.items())


def _when_span(a: float, b: float) -> str:
    def one(ts):
        lt = time.localtime(ts)
        day = DAYS_KO[lt.tm_wday] if i18n.lang() == "ko" else "MTWTFSS"[lt.tm_wday]
        return f"{day} {lt.tm_hour:02d}:{lt.tm_min:02d}"
    return one(a) if abs(b - a) < 60 else f"{one(a)} → {one(b)}"


def _ticket(w: dict, group: dict) -> str:
    """티켓 한 줄 (접힘): 키 · 제목(주제) · 단계 / 다음 할 일 · PR 수 · 세션 수. 펼치면 한 일·완료·진행·할 것·PR·세션·커밋."""
    e = html.escape
    merged = len({p["url"] for p in w["merged"]})
    opened = len({p["url"] for p in w["open_now"]})
    sess = w.get("session_list") or []
    sub = []
    todo = w.get("todo") or []
    if todo:
        sub.append(f'<span class="next" title="{e(t("다음 할 일"))}">{e(todo[0])}</span>')
    if merged or opened:
        sub.append('<span class="num">PR ' + (f'<span class="m">✓{merged}</span> ' if merged else "")
                   + (f'<span class="o">○{opened}</span>' if opened else "") + "</span>")
    if sess:
        sub.append(f'<span>{e(t("세션 {n}", n=len(sess)))} · {e(_agents(sess))}</span>')
    other_tags = "".join(f'<span class="theme">#{e(tag)}</span>' for tag in w["tags"] if f"#{tag}" != group["name"])
    stage = f'<span class="stage {w["stage_kind"]}">{e(w["stage"])}</span>' if _delivery(w) else ""
    head = (f'<summary><span class="key">{e(w["ticket"] or "")}</span>'
            f'<span class="title">{e(w["title"] or "")}{other_tags}</span>'
            f'<span class="badges"><span class="now {w["now"]}">{e(w["now_label"])}</span>{stage}</span>'
            + (f'<span class="sub">{"".join(sub)}</span>' if sub else "") + "</summary>")
    body = [f"<p>{e(w['what'])}</p>"] if w.get("what") else []
    if w["tasks"]:
        body.append(f'<p><span class="label">{e(t("할 일"))}</span> {e(_task_text(w))}</p>')
    cols = [(t("완료"), "done", w.get("done") or []), (t("진행 중"), "doing", w.get("doing") or []),
            (t("해야 할 것"), "todo", todo)]
    if any(items for _, _, items in cols):
        body.append('<div class="cols">' + "".join(
            f'<section class="{k}"><h4>{e(label)}</h4><ul>' + ("".join(f"<li>{e(x)}</li>" for x in items)
                                                                 or f'<li class="none-li">{e(t("없음"))}</li>')
            + "</ul></section>" for label, k, items in cols) + "</div>")
    prs = w["merged"] + w["open_now"]
    if prs:
        body.append(f'<div class="row"><span class="label">PR</span>{_pr_chips(prs)}</div>')
    if sess:
        body.append(f'<div class="row"><span class="label">{e(t("세션"))}</span><ul class="sess">' + "".join(
            f'<li><span class="agent {e(x["agent"])}">{e(x["agent"])}</span>{e(x["title"] or t("(제목 없음)"))}'
            + _pr_chips(x["prs"], PR_CHIPS) + "</li>" for x in sess) + "</ul></div>")
    lines = _commit_lines(w)
    if lines:
        body.append(f'<details class="commits"><summary>{e(t("커밋 {n}개", n=len(w["commits"])))}</summary><ul>'
                    + "".join(f"<li>{e(x)}</li>" for x in lines) + "</ul></details>")
    if w.get("files"):
        body.append(f'<details class="commits"><summary>{e(t("커밋 안 한 변경 파일 {n}개", n=len(w["files"])))}</summary><ul>'
                    + "".join(f"<li><code>{e(x)}</code></li>" for x in w["files"][:MAX_FILES])
                    + (f'<li class="none-li">{e(t("외 {n}개", n=len(w["files"]) - MAX_FILES))}</li>'
                       if len(w["files"]) > MAX_FILES else "") + "</ul></details>")
    return f'<li><details class="t">{head}<div class="body">{"".join(body)}</div></details></li>'


def _work_html(data: dict) -> str:
    e = html.escape
    blocks = []
    for g in data["groups"]:
        notes = (f'<pre class="group-notes">{e(chr(10).join(g["head"]))}</pre>' if g["head"] else "")
        rows = "".join(_ticket(w, g) for w in g["items"])
        blocks.append(f'<section class="group"><h2>{e(g["name"])} <span class="n">{len(g["items"])}</span></h2>'
                      f'{notes}' + (f'<ul class="list">{rows}</ul>' if rows else "") + "</section>")
    if requests := data["completed_requests"]:
        rows = "".join(f'<li class="plain"><span class="key">#{k["id"]}</span>{e(k["title"])}</li>' for k in requests)
        label = e(t("그 밖의 완료 요청 {n}건", n=len(requests)))
        blocks.append(f'<section class="group"><details class="fold"><summary><h3>{label}</h3></summary>'
                      f'<ul class="list">{rows}</ul></details></section>')
    return "".join(blocks) + _todo_html(buckets(data))


def _todo_html(b: dict) -> str:
    """해야 할 일: 열린 메모 → 진행 중인 티켓의 다음 할 일 → Jira 백로그(접힘)."""
    e = html.escape
    none = f'<li class="none">{e(t("없음"))}</li>'

    def sub(title, n, rows, folded=False):
        head = f'<h3>{e(title)} <span class="n">{n}</span></h3>'
        if folded:
            return (f'<details class="fold"><summary>{head}<span class="hint">{e(t("펼쳐 보기"))}</span></summary>'
                    f'<ul class="list">{rows or none}</ul></details>')
        return f'<div class="subgroup">{head}<ul class="list">{rows or none}</ul></div>'

    memos = []
    for m in b["memos"]:
        raw = m["body"]
        lines = raw.splitlines()
        title = memo.title_preview(raw)
        preview = e(memo.summary(raw))
        if m["unit"]:
            preview += f' <span class="chip tk">{e(_unit_key(m["unit"]))}</span>'
        if len(lines) > 1 or (lines and lines[0] != title):
            full_title = f"<p><strong>{e(lines[0])}</strong></p>" if title != lines[0] else ""
            body_text = "\n".join(lines[1:])
            body = f"<p>{e(body_text)}</p>" if body_text else ""
            preview = f'<details class="memo-detail"><summary>{preview}</summary>{full_title}{body}</details>'
        else:
            preview = f"<span>{preview}</span>"
        memos.append(f'<li class="plain"><span class="key">#{m["id"]}</span>{preview}</li>')
    nexts = "".join(
        f'<li class="plain"><span class="key">{e(w["ticket"] or "")}</span><span>{e(w["title"] or "")}</span>'
        f'<small class="todo">{e(" · ".join(w["todo"]))}</small></li>' for w in b["next"])
    backlog = "".join(
        f'<li class="plain"><span class="key">{e(x["ticket"])}</span><span>{e(x["title"] or "")}</span>'
        + (f'<small>{e(x["epic_title"])}</small>' if x.get("epic_title") else "") + "</li>" for x in b["todo_tickets"])
    return (f'<section class="group next"><h2>{e(t("해야 할 일"))} <span class="n">{len(b["memos"]) + len(b["next"])}</span></h2>'
            + sub(t("열린 메모"), len(b["memos"]), "".join(memos))
            + sub(t("진행 중인 티켓의 다음 할 일"), len(b["next"]), nexts)
            + sub(t("Jira 백로그"), len(b["todo_tickets"]), backlog, folded=True) + "</section>")


def _session(x: dict) -> str:
    e = html.escape
    sub = [f'<span class="chip tk" title="{e(k["title"] or "")}">{e(k["ticket"] or k["title"] or "")}</span>'
           for k in x["tickets"]]
    if x["prs"]:
        sub.append(f'<span class="num">PR {len(x["prs"])}</span>')
    if x["handoffs"]:
        sub.append(f'<span>{e(t("받은 handoff {n}", n=x["handoffs"]))}</span>')
    head = (f'<summary><span class="agent {e(x["agent"])}">{e(x["agent"])}</span>'
            f'<span class="title">{e(x["title"] or t("(제목 없음)"))}</span>'
            f'<span class="when">{e(_when_span(x["started"], x["last"]))}</span>'
            + (f'<span class="sub row">{"".join(sub)}</span>' if sub else "") + "</summary>")
    body = []
    if x["prs"]:
        body.append(f'<div class="row"><span class="label">PR</span>{_pr_chips(x["prs"])}</div>')
    if x["memos"]:
        body.append(f'<div class="row"><span class="label">{e(t("메모"))}</span><ul class="sess">'
                    + "".join(f"<li>{e(m)}</li>" for m in x["memos"]) + "</ul></div>")
    if x["sent"]:
        body.append(f'<div class="row"><span class="label"></span>{e(t("보낸 메시지 {n}", n=x["sent"]))}</div>')
    body.append(f'<div class="row"><span class="label">ID</span><code>{e(x["id"])}</code></div>')
    return f'<li><details class="s">{head}<div class="body">{"".join(body)}</div></details></li>'


def _worked(x: dict) -> bool:
    """작업한 세션: 티켓 작업이나 PR 이 있음. 제목 없이 기준 checkout 에서만 움직인 세션(예비 세션 등)은 대화 쪽으로."""
    if x["prs"] or any(k["ticket"] for k in x["tickets"]):
        return True
    return bool(x["tickets"] and x["title"])


def _sessions_html(data: dict) -> str:
    """티켓 작업·PR 이 있는 세션을 위에, 대화만 한 세션은 접어 둠. 최근 순."""
    e = html.escape
    sessions = data.get("sessions") or []
    worked = [x for x in sessions if _worked(x)]
    talk = [x for x in sessions if not _worked(x)]
    none = f'<li class="none">{e(t("없음"))}</li>'
    out = (f'<section class="group doing"><h2>{e(t("작업한 세션"))} <span class="n">{len(worked)}</span>'
           f' <span class="n">{e(_agents(worked))}</span></h2><ul class="list">'
           + ("".join(_session(x) for x in worked) or none) + "</ul></section>")
    if talk:
        out += (f'<section class="group"><h2>{e(t("대화만 한 세션"))} <span class="n">{len(talk)}</span></h2>'
                f'<ul class="list"><li><details class="more-rows"><summary>{e(t("펼쳐 보기"))}</summary>'
                f'<ul class="list" style="border:0;border-radius:0">{"".join(_session(x) for x in talk)}</ul>'
                "</details></li></ul></section>")
    return out


def _checks(data: dict, items: list) -> str:
    """확인이 필요한 것만 한 줄 알림으로 (없으면 안 보임)."""
    e = html.escape
    st = data.get("status") or {}
    mismatch = [w for w in items if w["ticket"] and w["stage_kind"] == "done" and not w["closed"]]
    stale = data.get("stale_prs", [])
    new_stale = [p for p in stale if p["new"]]
    left = st.get("closed_with_worktree") or []
    parts = [f"<span>{e(line)}</span>" for line in data.get("overdue_decisions", [])]
    if mismatch:
        parts.append(f'<details><summary><b>{e(t("Jira 상태가 실제와 다름 {n}", n=len(mismatch)))}</b></summary><ul>'
                     + "".join(f"<li>{e(w['ticket'])} {e(w['title'] or '')} — {e(w['stage'])}, Jira {e(w['status'] or '-')}</li>"
                               for w in mismatch) + "</ul></details>")
    for label, rows in (("오래 열린 PR {n}건", new_stale),
                        ("완료 티켓에 열린 PR {n}건", data.get("closed_open_prs", []))):
        if rows:
            links = "".join(f'<li><a href="{e(p["url"])}">#{p["number"]}</a> {e(p.get("title") or "")}</li>'
                            for p in rows)
            parts.append(f'<details><summary><b>{e(t(label, n=len(rows)))}</b></summary><ul>{links}</ul></details>')
    if len(stale) > len(new_stale):
        parts.append(f'<span>{e(t("이전부터 열린 PR {n}건", n=len(stale) - len(new_stale)))}</span>')
    if left:
        parts.append(f'<span><b>{e(t("티켓은 끝났는데 worktree 남음 {n}개", n=len(left)))}</b> · <code>stoner clean</code></span>')
    return f'<div class="alert" role="note">{"".join(parts)}</div>' if parts else ""


def _health_html(data: dict) -> str:
    """주간 report 의 stoner health 결과 (같은 함수·같은 구간). 없으면 안 보임."""
    if not data.get("health"):
        return ""
    from stoner import health
    return (f'<details class="health"><summary><b>{html.escape(t("건강 지표"))}</b></summary>'
            f'<pre>{html.escape(health.render_text(data["health"]))}</pre></details>')


def render_work_html(data: dict, *, external_fonts: bool = True) -> str:
    """머리(요약·숫자) → 요일 고르기 → 확인 필요 알림 → [작업 | 세션]. 작업은 목표·태그별 목록으로 표시."""
    e = html.escape
    items = [w for g in data["groups"] for w in g["items"]]
    days = data.get("days") or []
    periods = [("all", data)] + [(f"d{i}", d) for i, d in enumerate(days)]

    day_strip = ""
    if data["kind"] == "weekly":
        per_day = [0] * 7
        for w in items:
            for x in w["commits"] + w["merged"]:
                if data["start"] <= x["ts"] < data["end"]:
                    per_day[time.localtime(x["ts"]).tm_wday] += 1
        peak = max(per_day) or 1
        ids = {time.localtime(d["start"]).tm_wday: f"d{i}" for i, d in enumerate(days)}
        labels = DAYS_KO if i18n.lang() == "ko" else "MTWTFSS"
        cells = [f'<button type="button" class="all" data-period="all" aria-pressed="true"><i></i>'
                 f'<span>{e(t("주 전체"))}<small>{sum(per_day)}</small></span></button>']
        for wd in range(7):
            n = per_day[wd]
            date_ = time.localtime(data["start"] + wd * 86400)
            cells.append('<button type="button"' + (f' data-period="{ids[wd]}"' if wd in ids else " disabled")
                         + f'><i style="height:{max(3, round(40 * n / peak)) if n else 2}px"></i>'
                         f'<span>{labels[wd]} {date_.tm_mon}/{date_.tm_mday}<small>{n}</small></span></button>')
        day_strip = f'<nav class="days" aria-label="{e(t("기간"))}">{"".join(cells)}</nav>'

    blocks = []
    for pid, d in periods:
        lead = ""
        if pid != "all" and d.get("summary"):
            lead = '<ul class="lead day-lead">' + "".join(f"<li>{e(x)}</li>" for x in _summary_lines(d)) + "</ul>"
        blocks.append(f'<section class="period" data-period="{pid}"{"" if pid == "all" else " hidden"}>'
                      f'<div data-view="work" style="display:grid;gap:22px">{lead}{_work_html(d)}</div>'
                      f'<div data-view="sessions" hidden style="display:grid;gap:22px">{_sessions_html(d)}</div></section>')
    n_items = len(items)
    n_sessions = len(data.get("sessions") or [])
    views = (f'<nav class="views" role="tablist">'
             f'<button role="tab" data-view="work" aria-selected="true">{e(t("작업"))}<span class="n">{n_items}</span></button>'
             f'<button role="tab" data-view="sessions" aria-selected="false">{e(t("세션"))}<span class="n">{n_sessions}</span></button></nav>')
    c = data["counts"]
    stats = [(c["merged"], t("머지한 PR")), (c["tickets"], t("진행한 티켓")), (c["commits"], t("내 커밋")),
             (n_sessions, t("세션"))]
    lead = ('<ul class="lead">' + "".join(f"<li>{e(x)}</li>" for x in _summary_lines(data)) + "</ul>") \
        if data.get("summary") else ""
    references = "".join(f'<li><a href="{e(url)}" target="_blank" rel="noopener noreferrer">{e(label)}</a></li>'
                         for label, url in (data.get("references") or []))
    if references:
        references = f'<details open><summary>{e(t("관련 링크"))}</summary><ul>{references}</ul></details>'
    heading = t("이번 주 한 일") if data["kind"] == "weekly" else t("오늘 한 일")
    gen = time.strftime("%Y-%m-%d %H:%M", time.localtime(data["generated_at"]))
    fonts = (
        '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?'
        'family=IBM+Plex+Sans+KR:wght@400;500;600;700&family=IBM+Plex+Mono:wght@400;500;600&display=swap">'
    ) if external_fonts else ""
    return f"""<!doctype html>
<html lang="{i18n.lang()}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(_title(data))}</title>
<link rel="icon" type="image/svg+xml" href="{_report_favicon(data)}">
{fonts}
<style>{WORK_CSS}</style>{f"<style>{(data.get('palette') or {}).get('css')}</style>" if (data.get("palette") or {}).get("css") else ""}</head><body><main>
<header><div class="brand">{STONE}<span class="word">stoner</span><span class="sep"></span>
<span class="period-label">{e(data["label"])}</span></div>
<h1>{e(heading)}</h1>{lead}
<div class="stats">{"".join(f'<div><b>{v}</b>{e(k)}</div>' for v, k in stats)}</div></header>
{day_strip}
{references}
{_checks(data, items)}
<div>{views}</div>
{"".join(blocks)}
{_health_html(data)}
<p class="foot">{e(t("{gen} 생성 · 커밋 {c} · PR 머지 {m} · 티켓 {n}", gen=gen, c=c["commits"], m=c["merged"], n=c["tickets"]))}
{e(t(" · 요약 문장은 summarizer 가 작성")) if data.get("summary") else ""}{e(t(" · 색 {name}", name=data["palette"]["name"])) if data.get("palette") else ""}</p>
</main><script>{WORK_JS}</script></body></html>
"""


RENDER_WORK = {"md": render_work_markdown, "html": render_work_html, "slack": render_work_slack,
               "text": lambda d: _to_text(render_work_markdown(d)),
               "json": lambda d: json.dumps(d, ensure_ascii=False, indent=2) + "\n"}
MAX_COMMITS = 8
MAX_FILES = 12


def run(kind: str, day: date, prev: bool, fmt: str, out: str | None, slack: bool, view: str = "work",
        summarize: bool = False, open_: bool = False) -> dict:
    if open_:  # 브라우저로 볼 것이라 HTML 로, 저장 위치를 안 주면 report 폴더에
        fmt = "html"
        out = out or str(store.data_dir() / "reports" / "{kind}-{date}.html")
    conn = store.connect()
    start, end, label = period(kind, day, prev)
    if kind == "weekly":  # 주간 report 권유(nudge)가 이번 주에 다시 권하지 않게
        from stoner import nudge
        nudge.mark_made(conn, start)
    if view == "work":
        from stoner import worklog
        now = time.time()
        data = worklog.build(conn, kind, start, end, label, now)
        # 주간은 요일별 보기도 같이 (HTML 에서 전환). 활동 있는 날만
        days = []
        if kind == "weekly" and fmt in ("html", "json"):
            for i in range(7):
                ds = start + i * 86400
                if ds >= min(end, now):
                    break
                d = worklog.build(conn, "daily", ds, ds + 86400, period("daily", date.fromtimestamp(ds), False)[2], now, empty_goals=False)
                if d["groups"] or d["talks"]:
                    days.append(d)
        data["days"] = days
        if summarize:
            command = worklog.summarizer(conn)
            if not command:
                raise SystemExit(t("summarizer 없음 → stoner config set summarizer '<명령>' (예: claude -p)"))
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=6) as pool:  # 주·요일 요약을 한꺼번에 (요일 수만큼 늘어나도 시간은 비슷)
                results = list(pool.map(lambda d: worklog.summarize(d, command), [data] + days))
            if not results[0]:
                print(t("요약 실패 → 요약 없이 냄"), file=sys.stderr)
        if fmt in ("html", "json"):  # 상태·변화 탭용
            data["status"] = build(conn, kind, start, end, label, time.time())
        if kind == "weekly" and fmt in ("html", "json"):  # stoner health 와 같은 함수·같은 구간
            from stoner import health
            data["health"] = health.build(conn, start, end, label, now)
        if fmt == "html":  # 색 팔레트 (설정 report_palette, 기본은 만들 때마다 무작위)
            from stoner import palettes
            name, css = palettes.pick(conn)
            data["palette"] = {"name": name, "css": css}
    else:
        data = build(conn, kind, start, end, label, time.time())
    now = time.time()
    if kind == "daily" and start <= now < end:
        from stoner import tasks
        data["overdue_decisions"] = tasks.overdue_decisions(conn, now)
    text = (RENDER_WORK if view == "work" else RENDER)[fmt](data)
    if out:
        path = Path(out.format(date=label.split(" ")[0], kind=kind)).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(t("저장: {path}", path=path))
        if open_:
            opener = "open" if sys.platform == "darwin" else "xdg-open"
            subprocess.run([opener, str(path)], capture_output=True)
    elif not slack:
        print(text, end="")
    if slack:
        print(post_slack(conn, data, render_work_slack(data) if view == "work" else None))
    conn.close()
    return data
