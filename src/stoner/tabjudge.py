"""열린 에이전트 탭 판정·정리 (stoner clean --ai). herdr·cmux·Orca 상관없이 에이전트 세션이 도는 탭 전부를 봄.

보호 (AI 에 묻지도 않고 절대 안 닫음): 지금 이 탭, 작업 중, 권한 확인·질문 창, 사용자 답을 기다리는 할 일,
dispatcher, 앞에서 다른 프로그램이 도는 탭, 보내지 않은 입력. 세션이 없는 탭(사람용 셸·stoner top·herdr 등 TUI)은 대상에 안 넣음.
나머지는 근거(세션 상태·할 일·handoff·PR·티켓·마지막 턴 종료 시각·화면 마지막 줄)를 summarizer 에 넘겨
닫아도 됨/남김/직접 확인 의견을 받음. 화면 글은 비밀값을 가린 뒤 넘김.
기본 dry-run. --apply 면 '닫아도 됨'만, 닫기 직전 화면·기록을 다시 보고 그 사이 일을 시작했으면 건너뜀.
탭을 닫아도 대화는 남아서 결과의 resume 명령으로 다시 열 수 있음."""
import json
import time

from stoner import adapters, gcjudge, i18n, store, waittab
from stoner import worktree_tabs as wtabs

_EN = {
    "[열린 탭 · AI 판정] {n}건 {mode}": "[open tabs · AI opinion] {n} {mode}",
    "→ '닫아도 됨'만 닫기": "→ closing 'safe to close' only",
    "(dry-run, --apply 로 '닫아도 됨'만 닫음)": "(dry-run, --apply closes 'safe to close' only)",
    "AI: 닫아도 됨": "AI: safe to close", "AI: 남김": "AI: keep", "AI: 직접 확인": "AI: check yourself",
    "보호 (안 닫음)": "protected (never closed)", "AI 의견 없음": "no AI opinion",
    "({n}건)": "({n})",
    "dispatcher": "dispatcher",
    "에이전트 작업 중": "agent working",
    "권한 확인·질문 창": "permission prompt or question on screen",
    "사용자 답 기다림": "waiting for the user",
    "사용자 답을 기다리는 할 일 #{id}": "task #{id} is waiting for the user",
    "판정 뒤 새 작업 시작": "new work started after the check",
    "기록 없는 세션": "session not recorded",
    "다시 열기: {cmd}": "reopen: {cmd}",
    "닫음": "closed", "건너뜀: {msg}": "skipped: {msg}", "실패: {msg}": "failed: {msg}",
    "  결과: 닫음 {done} · 건너뜀 {kept}": "  result: {done} closed · {kept} skipped",
    "AI 판단 실패 → 탭은 닫지 않음": "AI opinion failed → no tabs closed",
}
t = i18n.translator(_EN)

DECISIONS = ("close", "keep", "check")
LABELS = {"close": "AI: 닫아도 됨", "keep": "AI: 남김", "check": "AI: 직접 확인"}
SCREEN_LINES = 15
WORKING_MARKS = ("esc to interrupt",)
# 사용자 답을 기다리는 창: Claude 확인 창·AskUserQuestion, Codex 승인 창
ASK_MARKS = ("Do you want", "Would you like", "proceed?", "Enter to select", "Allow command", "Press enter to confirm")

PROMPT = """아래는 개발자 한 사람의 터미널에 열린 에이전트 세션 탭들의 근거임.
탭을 닫으면 에이전트 프로세스가 끝나지만 대화 기록은 남아서 resume 으로 다시 열 수 있음.
탭마다 닫아도 되는지 판단할 것.

- close: 맡은 일이 끝나서(할 일·handoff 완료, PR 머지·닫힘 등) 쉬고 있고, 화면에 사용자가 아직 볼 내용이 없음
- keep: 이어서 할 일이 남았거나 사용자가 보고 있을 탭 (열린 할 일·진행 중 handoff·열린 PR, 최근 활동, 화면의 새 결과)
- check: 근거만으로 판단이 어려움
열린 할 일(working·review·waiting-session)이나 accepted·submitted 상태 handoff 가 있으면 close 로 하지 말 것.
screen 은 탭 화면의 마지막 줄들임 (비밀값 가림). 화면에 사용자에게 묻는 질문·선택지가 있으면 close 로 하지 말 것.

다음 형식의 JSON 하나만 출력 (코드 블록·설명 없이):
{{"<id>": {{"decision": "close|keep|check", "reason": "{style}"}}}}

{data}
"""


def key(tab: wtabs.Tab) -> str:
    return f"{tab.kind}:{tab.id}"


def screen(tab: wtabs.Tab) -> str:
    from stoner import remote
    return remote._screen(adapters.Term(tab.kind, tab.id), SCREEN_LINES)


def _dispatchers(conn) -> set[str]:
    """dispatcher 역할 세션과 그 뒤로 이어진 ID 전부."""
    out = set()
    for (sid,) in conn.execute("SELECT session_id FROM session_role WHERE role = 'dispatcher'"):
        out.add(sid)
        out.add(store.resolve_session(conn, sid))
    return out


def _session(conn, sid: str) -> dict | None:
    row = conn.execute("SELECT agent, title, start_cwd, started_at, last_prompt_at, turn_ended_at, ended_at, last_seen_at "
                       "FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    if not row:
        return None
    return dict(zip(("agent", "title", "start_cwd", "started_at", "last_prompt_at", "turn_ended_at", "ended_at",
                     "last_seen_at"), row))


def guard(conn, tab: wtabs.Tab, text: str) -> str | None:
    """닫지 않는 사유 (보호). None 이면 AI 판정 대상."""
    if tab.skip:
        return tab.skip
    sid = store.resolve_session(conn, tab.session)
    if sid in _dispatchers(conn) or tab.session in _dispatchers(conn):
        return t("dispatcher")
    if any(m in text for m in WORKING_MARKS):
        return t("에이전트 작업 중")
    if any(m in text for m in ASK_MARKS):
        return t("권한 확인·질문 창")
    if waittab.waiting(conn, sid):
        return t("사용자 답 기다림")
    row = conn.execute("SELECT id FROM task WHERE owner = ? AND state = 'waiting-user' LIMIT 1", (sid,)).fetchone()
    if row:
        return t("사용자 답을 기다리는 할 일 #{id}", id=row[0])
    return None


def _ago(now: float, ts: float | None) -> int | None:
    return int((now - ts) // 60) if ts else None


def evidence(conn, tab: wtabs.Tab, info: dict, text: str, now: float) -> dict:
    from stoner.incident import scrub_credentials
    sid = store.resolve_session(conn, tab.session)
    owned = [f"#{i} {state} {title}" for i, state, title in conn.execute(
        "SELECT id, state, title FROM task WHERE owner = ? ORDER BY updated_at DESC LIMIT 5", (sid,))]
    handoffs = [f"{state} {subject or ''}".strip() for state, subject in conn.execute(
        "SELECT state, subject FROM message WHERE kind = 'handoff' AND to_value IN (?, ?) "
        "ORDER BY created_at DESC LIMIT 5", (sid, tab.session))]
    unit = conn.execute("SELECT w.work_unit_id, u.jira_status FROM worktree w LEFT JOIN work_unit u "
                        "ON u.id = w.work_unit_id WHERE w.path = ?", (str(tab.worktree),)).fetchone()
    prs = [f"#{n} →{base} {state}" for n, base, state in conn.execute(
        "SELECT number, base, state FROM pull_request WHERE work_unit_id = ? ORDER BY number", (unit[0],))] if unit else []
    return {
        "terminal": tab.kind, "title": tab.title, "agent": info["agent"], "session_title": info["title"],
        "session_ended": info["ended_at"] is not None,
        "minutes_since_turn_end": _ago(now, info["turn_ended_at"]),
        "minutes_since_last_prompt": _ago(now, info["last_prompt_at"]),
        "tasks": owned, "handoffs_received": handoffs,
        "worktree": str(tab.worktree), "ticket": unit[0] if unit and not unit[0].startswith("untracked:") else None,
        "ticket_status": unit[1] if unit else None, "prs": prs,
        "screen": scrub_credentials(text)[-2000:],
    }


def judge(entries: dict[str, dict], command: str, timeout: int = 600) -> dict[str, dict]:
    if not entries:
        return {}
    prompt = PROMPT.format(style=gcjudge.STYLE.get(i18n.lang(), gcjudge.STYLE["en"]),
                           data=json.dumps(entries, ensure_ascii=False, indent=1))
    return gcjudge.ask(prompt, set(entries), DECISIONS, command, timeout)


def resume(info: dict, sid: str) -> str:
    import shlex

    from stoner.move import resume_cmd
    cmd = resume_cmd(sid, info["agent"], "")
    return f"cd {shlex.quote(info['start_cwd'])} && {cmd}" if info.get("start_cwd") else cmd


def recheck(conn, tab: wtabs.Tab, info: dict) -> str | None:
    """닫기 직전: 화면·기록을 다시 봄. 그 사이 일을 시작했거나 답을 기다리면 사유."""
    reason = guard(conn, tab, screen(tab))
    if reason:
        return reason
    now = _session(conn, store.resolve_session(conn, tab.session)) or {}
    if (now.get("last_prompt_at") or 0) > (info.get("last_prompt_at") or 0):
        return t("판정 뒤 새 작업 시작")
    return None


def collect(conn, command: str, now: float | None = None):
    """열린 탭 전부 → (탭, 보호 [(탭, 사유)], 키 → 세션 정보, 키 → 근거, 키 → AI 의견). stoner top 정리 화면도 씀."""
    now = now or time.time()
    found = wtabs.find_all()
    protected, infos, entries = [], {}, {}
    for tab in found:
        text = screen(tab) if not tab.skip else ""
        reason = guard(conn, tab, text)
        info = _session(conn, store.resolve_session(conn, tab.session))
        if reason or not info:
            protected.append((tab, reason or t("기록 없는 세션")))
            continue
        infos[key(tab)] = info
        entries[key(tab)] = evidence(conn, tab, info, text, now)
    return found, protected, infos, entries, judge(entries, command)


def close_checked(conn, tab: wtabs.Tab, info: dict) -> tuple[bool, str]:
    """닫기 직전 재확인 뒤 닫음 → (닫았는지, 사유·실패 문구)."""
    reason = recheck(conn, tab, info)
    if reason:
        return False, t("건너뜀: {msg}", msg=reason)
    ok, msg = wtabs.close(tab)
    return ok, t("닫음") if ok else t("실패: {msg}", msg=msg)


def run(apply: bool, command: str) -> None:
    conn = store.connect()
    found, protected, infos, entries, opinions = collect(conn, command)
    mode = t("→ '닫아도 됨'만 닫기") if apply else t("(dry-run, --apply 로 '닫아도 됨'만 닫음)")
    print("\n" + t("[열린 탭 · AI 판정] {n}건 {mode}", n=len(found), mode=mode))
    if entries and not opinions:
        print("  " + t("AI 판단 실패 → 탭은 닫지 않음"))
    by_label: dict[str, list] = {}
    for tab in found:
        if key(tab) in entries:
            op = opinions.get(key(tab))
            by_label.setdefault(LABELS[op["decision"]] if op else "AI 의견 없음", []).append(tab)
    done = kept = 0
    for label in [*LABELS.values(), "AI 의견 없음"]:
        tabs_ = by_label.get(label) or []
        if not tabs_:
            continue
        print(f"\n  ▸ {t(label)} " + t("({n}건)", n=len(tabs_)))
        for tab in tabs_:
            op = opinions.get(key(tab)) or {}
            print(f"    {tab.kind:<6}{tab.id:<40} {tab.title[:40]:<40} {op.get('reason', '')}")
            if label != LABELS["close"]:
                continue
            info, sid = infos[key(tab)], store.resolve_session(conn, tab.session)
            if apply:
                ok, msg = close_checked(conn, tab, info)
                done += ok
                kept += not ok
                print("      → " + msg)
            print("      " + t("다시 열기: {cmd}", cmd=resume(info, sid)))
    if protected:
        print(f"\n  ▸ {t('보호 (안 닫음)')} " + t("({n}건)", n=len(protected)))
        for tab, reason in protected:
            print(f"    {tab.kind:<6}{tab.id:<40} {tab.title[:40]:<40} {reason}")
    if apply:
        print(t("  결과: 닫음 {done} · 건너뜀 {kept}", done=done, kept=kept))
    conn.close()
