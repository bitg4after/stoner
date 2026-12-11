"""판단 필요 worktree 에 AI 의견 붙이기 (stoner clean --ai). 의견만 내고 지우지는 않음 — 삭제는 사람이 승인.

근거로 넘기는 것: 브랜치·티켓 상태·이 브랜치 PR·같은 티켓의 다른 PR·남은 커밋 제목·바뀐 파일 이름·남은 무시 파일 이름·
손대지 않은 기간·붙은 메모(종류와 첫 줄). 파일 내용(특히 .envrc.local 같은 비밀값)은 넘기지 않음.
명령은 report summarizer 와 같음 (stoner config set summarizer 'claude -p' 등)."""
import json
import os
import re
import subprocess
import time

from stoner import i18n, store
from stoner.memo import TAGS
from stoner.proc import command_args, run

DECISIONS = ("delete", "keep", "check")
PROMPT = """아래는 개발자 한 사람의 git worktree 중 자동으로 정리하지 못한 것들의 근거임.
worktree 마다 지워도 되는지 판단할 것. worktree 를 지워도 브랜치와 원격 기록은 남고, 로컬 작업 폴더만 사라짐.

- delete: 할 일이 끝났거나 버린 작업이라 로컬 폴더가 필요 없음 (예: 같은 티켓이 다른 PR 로 반영됨, 닫힌 PR 을 다시 올림)
- keep: 이어서 할 작업으로 보임 (예: 최근 커밋, 열린 PR, 진행 중 티켓의 미반영 커밋)
- check: 근거만으로 판단이 어려움 (예: 반영 안 된 로컬 변경이 있는데 무엇인지 알 수 없음)
로컬 변경·미반영 커밋이 있으면 그 내용이 다른 곳에 반영됐다는 근거가 없는 한 delete 로 하지 말 것.

다음 형식의 JSON 하나만 출력 (코드 블록·설명 없이):
{{"<id>": {{"decision": "delete|keep|check", "reason": "{style}"}}}}

{data}

memos 는 그 작업에 남긴 메모임. 열린 [APPROVED]·[PENDING] 메모가 있으면 delete 로 하지 말 것.
열린 [DONE] 메모나 (closed) 만 있는 메모는 끝났을 수 있다는 참고일 뿐, 그것만으로 delete 하지 말 것.
"""
STYLE = {"ko": "한국어 한 줄, 명사형 종결", "en": "one short English line"}


def evidence(conn, row, now: float) -> dict:
    wt = row.wt
    p = str(wt.path)
    commits = [] if wt.prunable else (run(["git", "-C", p, "log", "--format=%s", "-10", "HEAD", "--not", "--remotes"]) or "").splitlines()
    changed = [] if wt.prunable else [line[3:] for line in (run(["git", "-C", p, "status", "--porcelain"]) or "").splitlines()][:20]
    others = []
    if wt.ticket_key:
        others = [f"#{n} {head}→{base} {state} {title or ''}".strip() for n, head, base, state, title in conn.execute(
            "SELECT number, head, base, state, title FROM pull_request WHERE work_unit_id = ? ORDER BY number",
            (wt.ticket_key,)) if head != wt.branch][:15]
    idle = int((now - row.last_active_at) // 86400) if row.last_active_at else None
    return {
        "branch": wt.branch or "(detached)", "ticket": wt.ticket_key,
        "ticket_status": row.ticket.status if row.ticket else None,
        "this_branch_prs": [f"#{x.number} →{x.base} {x.state} {x.title}" for x in row.prs],
        "same_ticket_other_prs": others, "unpushed_commits": commits,
        "unpushed_landed": wt.unpushed_landed, "changed_files": changed, "kept_ignored": wt.kept_ignored,
        "idle_days": idle, "stoner_reasons": row.verdict.reasons,
        "memos": [f"{TAGS[m.kind]} {(m.body.splitlines() or [''])[0][:120]}" + (" (closed)" if m.done_at else "")
                  for m in getattr(row, "memos", [])[:5]],
    }


def judge(rows, command: str, now: float | None = None, timeout: int = 600) -> dict[str, dict]:
    """경로 → {"decision", "reason"}. 실패하면 빈 dict (gc 는 의견 없이 그대로 동작)."""
    if not rows:
        return {}
    now = now or time.time()
    conn = store.connect()
    data = {str(r.wt.path): evidence(conn, r, now) for r in rows}
    conn.close()
    prompt = PROMPT.format(style=STYLE.get(i18n.lang(), STYLE["en"]),
                           data=json.dumps(data, ensure_ascii=False, indent=1))
    return ask(prompt, set(data), DECISIONS, command, timeout)


def ask(prompt: str, keys: set[str], decisions: tuple[str, ...], command: str, timeout: int) -> dict[str, dict]:
    """summarizer 에 prompt 를 주고 {key: {"decision", "reason"}} JSON 을 받음. keys·decisions 밖의 값은 버림. 실패하면 빈 dict."""
    try:
        env = {**os.environ, "STONER_NO_RECORD": "1"}  # 판단용 에이전트 실행은 세션으로 기록하지 않음
        args, shell = command_args(command, command)
        r = subprocess.run(args, shell=shell, input=prompt, capture_output=True, text=True, timeout=timeout, env=env)
    except (subprocess.TimeoutExpired, OSError):
        return {}
    match = re.search(r"\{.*\}", r.stdout, re.S) if r.returncode == 0 else None
    try:
        result = json.loads(match.group(0)) if match else {}
    except ValueError:
        return {}
    out = {}
    for key, v in result.items() if isinstance(result, dict) else []:
        if key in keys and isinstance(v, dict) and v.get("decision") in decisions:
            out[key] = {"decision": v["decision"], "reason": str(v.get("reason") or "")}
    return out
