"""작업 영수증 (stoner report receipt): 기간 안에 에이전트에게 보낸 프롬프트·세션·PR 을 80mm 감열지 영수증 모양으로 냄.

- 숫자는 모두 여기서 결정적으로 셈 (LLM 없음). 같은 기록이면 몇 번을 만들어도 같은 숫자
- 프롬프트는 stoner search 색인(search_index)이 이미 골라 둔 사람이 쓴 글을 씀: Claude 의 type=user 글(도구 결과·isMeta·
  isSidechain·'<' 로 시작하는 주입 글 제외), Codex 의 user 메시지(하위 에이전트 세션 제외), stoner summarizer 세션 제외,
  분기 세션이 물려받은 앞부분 제외. 여기서 자동 주입 글(스킬 본문·압축 이어가기·중단 표시·[stoner] 등)을 한 번 더 빼고
  (세션, 본문, 초) 가 같은 글은 하나로 셈
- PR·티켓은 stoner DB(pull_request·work_unit·event_log). 최신 PR 상태가 필요하면 먼저 stoner sync
- 해석(집중한 일·어려웠던 일·배운 것·한 줄 평)은 --summarize 일 때만 설정한 summarizer 가 고정 JSON 으로 채움.
  프롬프트 원문은 summarizer 입력으로만 쓰고 결과·화면에는 인용하지 않음
- 화면에 나오는 원문은 '자주 쓴 짧은 프롬프트' 상위 5개뿐이고 기본은 꺼짐 (--short-prompts 로 켬). 켜도 비밀값 가림
  (userrun.redact_output)에 걸리는 글·주소·경로·토큰·영문과 숫자가 섞인 낱말·기호 낀 낱말·비밀번호 같은 낱말·사람 이름 꼴은 뺌
- --summarize 때 summarizer 에 넘기는 프롬프트·제목은 reminders.mask 로 자격 증명 모양을 가린 뒤 넘김
- OS 사용자명은 기본으로 찍지 않음 (--show-user 로 켬)
- 결과는 로컬 파일(~/.stoner/data/reports)·stdout 으로만 냄. 외부 전송 없음
- HTML 은 외부 폰트·스크립트 없이 한 파일. 고정 템플릿이라 에이전트가 다시 꾸미지 않음"""
import getpass
import glob
import html
import json
import os
import re
import shutil
import sqlite3
import statistics
import subprocess
import sys
import time
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from stoner import i18n, store

_EN = {
    "작업 영수증": "Work receipt", "손님 {user}": "customer {user}", "기록 기간": "period", "발행": "issued",
    "보낸 프롬프트": "prompts sent", "{n}개": "{n}", "{n}회": "{n}×", "{n}일": "{n} days", "{a}일 / {b}일": "{a} / {b} days",
    "프롬프트를 보낸 세션": "sessions prompted", "stoner 가 기록한 세션": "sessions recorded by stoner",
    "일한 날": "days worked", "하루 평균 (일한 날)": "daily average (days worked)", "첫 프롬프트": "first prompt",
    "가장 많이 쓴 날": "busiest day", "가장 바빴던 1시간": "busiest hour", "동시에 굴린 세션 최대": "most sessions at once",
    "{n}개 (10분 안)": "{n} (within 10 min)", "가장 늦은 새벽": "latest night", "없음": "none",
    "잔디밭": "Activity", "하루 프롬프트": "prompts a day", "시간대별 프롬프트": "Prompts by hour",
    "가장 많이 쓴 시간대": "busiest hour of day", "{h}시": "{h}:00", "자정–새벽 3시 비중": "share 0–3 am",
    "요일별 프롬프트": "Prompts by weekday", "주말 비중": "weekend share",
    "주문 내역 · 집중한 일": "Order · focus", "연 PR": "PRs opened", "머지된 PR": "PRs merged", "티켓": "tickets",
    "합계": "TOTAL", "머지 {n}건": "{n} merged",
    "일하는 방식": "How you work", "프롬프트 길이 중앙값": "median prompt length", "{n}자": "{n} chars",
    "12자 이하 짧은 지시": "short prompts (≤12 chars)", "한글로 쓴 프롬프트": "prompts in Korean",
    "세션당 평균 프롬프트": "prompts per session", "가장 긴 세션": "longest session",
    "자주 쓴 짧은 프롬프트": "frequent short prompts", "반품 · 교환 내역": "Returns · exchanges",
    "적립 포인트 · 배운 것": "Points earned · learned", "인내심 지표": "Patience meter",
    "\"아니\"·no 로 시작한 프롬프트": "prompts starting with \"no\"", "\"왜\"·why 가 들어간 프롬프트": "prompts with \"why\"",
    "감사합니다": "thank you", "수고했어요": "well done",
    "로컬 대화 기록·stoner DB 기준 집계. 프롬프트 원문은 담지 않음":
        "counted from local transcripts and the stoner DB. No prompt text is included",
    "로컬 대화 기록·stoner DB 기준 집계. 자주 쓴 짧은 프롬프트 말고는 원문을 담지 않음":
        "counted from local transcripts and the stoner DB. No prompt text beyond the frequent short prompts",
    "주문·반품·적립 내역은 summarizer 가 프롬프트를 읽고 요약한 것": "orders, returns and points were summarised by the summarizer",
    "이 기간 프롬프트 없음": "no prompts in this period",
    "압축된 Codex 기록 {n}개는 못 읽음 (zstd 명령이 없음)": "could not read {n} compressed Codex logs (no zstd command)",
    "요약할 AI 명령을 못 찾음 (claude·codex 없음) → stoner config set summarizer '<명령>'":
        "no AI command found for the summary (no claude or codex) → stoner config set summarizer '<command>'",
    "--from·--to·--days 는 둘까지만 줄 수 있음": "give at most two of --from, --to and --days",
    "요약 실패 → 요약 없이 냄": "summary failed → receipt without it", "저장: {path}": "saved: {path}",
    "기간이 거꾸로임: {a} > {b}": "period is reversed: {a} > {b}",
    "영수증은 html·json·md 만 냄": "the receipt supports html, json and md only",
}
t = i18n.translator(_EN)

DAYS = {"ko": "월화수목금토일", "en": "MTWTFSS"}
DEFAULT_DAYS = 30
SHORT = 12  # 이 글자 수 이하를 '짧은 지시'로 셈
TOP_SHORT, MIN_SHORT = 5, 5  # 자주 쓴 짧은 프롬프트: 상위 몇 개, 최소 몇 번
CONCURRENT_BUCKET = 600  # 동시 세션: 10분 칸
DAWN_HOUR = 6  # 이 시각 전은 '새벽'
BURST_WIDTH, BURST_MIN = 2.0, 3  # 2초 안에 프롬프트 3개 이상이면 사람이 친 것이 아님 (옮겨 쓴 사본)
ARCHIVE_SLACK = 7  # 압축된 Codex 기록은 폴더 날짜(세션 시작일)가 기간 첫날보다 이만큼 앞선 것까지 읽음

# 사람이 친 것처럼 user 자리에 들어오지만 도구·앱이 넣은 글 (search 색인은 '<' 로 시작하는 것만 뺌)
AUTO_PREFIXES = (
    "[stoner]", "Base directory for this skill", "This session is being continued from a previous conversation",
    "[Request interrupted", "Your response above", "Caveat:", "Another Claude session", "Background (from the session",
    "[Image", "# AGENTS.md", "Continue from where you left off", "No response requested",
)
# 화면에 찍으면 안 되는 모양: 주소·경로·메일·토큰·긴 영숫자·숫자 4자리 이상
_UNSAFE = re.compile(
    r"https?://|www\.|://|[\w.-]+@[\w-]+\.|/|\\|sk-|ghp_|gho_|ghs_|github_pat_|xox[a-z]?-|eyJ|AKIA|"
    r"[A-Za-z0-9_\-]{16,}|\d{4,}", re.I)
# 짧은 프롬프트에서 빼는 것: 비밀번호·토큰을 가리키는 낱말, 기호 낀 낱말, 사람 이름 꼴 (한국 성씨 + 이름 + 한테·에게·님·씨,
# 대문자로 시작하는 영문 낱말). 넓게 걸러서 일반 지시가 빠지기도 하지만 켜는 옵션이라 그쪽이 안전함
_SECRET_WORD = re.compile(r"\b(?:pw|pwd|pass\w*|token\w*|secret\w*|key\w*|auth\w*|otp|pin|login)\b|비번|비밀번호|암호|토큰|인증", re.I)
_SYMBOL = re.compile(r"[_=:;$#%^&*|<>{}\[\]`~+@]")
_SURNAMES = "김이박최정강조윤장임한오서신권황안송류유전홍고문양손배백허남심노하곽성차주우구민진나지엄채원천방공현함변염여추도소석선설마길연위표명기반왕금옥육인맹제모탁국어은편용예봉경사부"
_KO_NAME = re.compile(rf"[{_SURNAMES}][가-힣]{{1,2}}(?:한테|에게|께|님|씨|이랑|이가|이한테|이네)")
_EN_NAME = re.compile(r"\b[A-Z][a-z]{2,}\b")
_CORRECTION = re.compile(r"^\s*(아니(?!면)|no\b|nope\b)", re.I)
_WHY = re.compile(r"왜|\bwhy\b", re.I)
_HANGUL = re.compile(r"[가-힣]")


@dataclass(frozen=True)
class Prompt:
    agent: str  # claude | codex
    session: str
    ts: float
    text: str


def _parse_ts(value: str | None) -> float | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() if value else None
    except ValueError:
        return None


_own: tuple[str, ...] | None = None


def own_prefixes() -> tuple[str, ...]:
    """stoner 가 세션에 넣는 첫 지시(dispatcher·작업 세션)와 summarizer·판정 프롬프트의 첫 줄 (바뀌는 값 앞까지)."""
    global _own
    if _own is None:
        from stoner import explain, gcjudge, ingress, tabjudge, worklog
        texts = [worklog.PROMPT, gcjudge.PROMPT, tabjudge.PROMPT, PROMPT]
        for d in (ingress.DISPATCHER_PROMPT, ingress.WORK_PROMPT, ingress.WORK_PROMPT_CODEX, explain.PROMPT):
            texts += list(d.values()) if isinstance(d, dict) else [d]
        _own = tuple(x for x in (str(v).split("{", 1)[0].split("\n", 1)[0].strip() for v in texts) if len(x) >= 8)
    return _own


def is_auto(text: str) -> bool:
    s = text.lstrip()
    return not s or s.startswith("<") or s.startswith(AUTO_PREFIXES) or s.startswith(own_prefixes())


def bursts(times: list[float], width: float = BURST_WIDTH, minimum: int = BURST_MIN) -> set[int]:
    """사람이 칠 수 없게 몰린 프롬프트의 번호 (times 는 시간순). width 초 안에 minimum 개 이상이면 그 구간 전부.
    Codex Desktop 이 옛 세션을 새 파일로 옮기면서 프롬프트 수백 개의 시각을 옮긴 순간(1초 안)으로 다시 찍은 일이
    있었음 (세션 하나에 몰리기도, 수십 세션에 한두 개씩 퍼지기도 함). 원본은 압축 기록(.jsonl.zst)에 제 시각으로 남음."""
    out, j = set(), 0
    for i, x in enumerate(times):
        while j < len(times) and times[j] - x < width:
            j += 1
        if j - i >= minimum:
            out.update(range(i, j))
    return out


def clean(prompts) -> list[Prompt]:
    """자동 주입 글·몰려 찍힌 사본을 빼고 중복을 하나로. 시간순."""
    seen, kept = set(), []
    for p in sorted(prompts, key=lambda p: p.ts):
        if is_auto(p.text):
            continue
        # 같은 세션에 두 번 기록된 글, 분기 세션들에 같은 시각(ms)으로 복사된 글은 한 번만
        keys = ((p.session, p.text.strip(), int(p.ts)), (p.text.strip(), round(p.ts, 3)))
        if not any(k in seen for k in keys):
            seen.update(keys)
            kept.append(p)
    bad = bursts([p.ts for p in kept])
    return [p for i, p in enumerate(kept) if i not in bad]


def period(start: date | None, end: date | None, days: int | None, today: date) -> tuple[date, date]:
    """(첫날, 마지막 날) 둘 다 포함. 기본은 오늘까지 최근 30일. 셋을 다 주면 어긋날 수 있어 막음."""
    if start and end and days:
        raise SystemExit(t("--from·--to·--days 는 둘까지만 줄 수 있음"))
    end = end or (start + timedelta(days=days - 1) if start and days else today)
    start = start or end - timedelta(days=(days or DEFAULT_DAYS) - 1)
    if start > end:
        raise SystemExit(t("기간이 거꾸로임: {a} > {b}", a=start, b=end))
    return start, end


def _bounds(start: date, end: date) -> tuple[float, float]:
    a = datetime.combine(start, datetime.min.time()).timestamp()
    return a, datetime.combine(end + timedelta(days=1), datetime.min.time()).timestamp()


def load_prompts(start: date, end: date) -> list[Prompt]:
    """search 색인을 새로 맞춘 뒤 기간 안의 사용자 글을 읽고, 압축된 옛 Codex 기록을 더함."""
    from stoner import search_index
    a, b = _bounds(start, end)
    iso = lambda x: datetime.fromtimestamp(x, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")  # noqa: E731
    conn = search_index.connect()
    try:
        search_index.refresh(conn)
        rows = conn.execute(
            "SELECT s.agent, COALESCE(s.sid, s.path), u.ts, u.text FROM utterance u JOIN source s ON s.path = u.path "
            "WHERE u.role = 'user' AND u.inherited = 0 AND s.skip = 0 AND u.ts >= ? AND u.ts < ?",
            (iso(a - 1), iso(b + 1))).fetchall()
    finally:
        conn.close()
    out = []
    for agent, sid, ts, text in rows:
        x = _parse_ts(ts)
        if x is not None:
            out.append(Prompt(agent, sid, x, text))
    old, failed = archived_codex(start, end)
    if failed:
        print(t("압축된 Codex 기록 {n}개는 못 읽음 (zstd 명령이 없음)", n=failed), file=sys.stderr)
    return [p for p in clean(out + old) if a <= p.ts < b]


def _unzstd(path: str) -> bytes | None:
    """표준 라이브러리 zstd(3.14+) 또는 zstd 명령으로 풂. 둘 다 없으면 None."""
    try:
        from compression import zstd  # type: ignore[import-not-found]
        with zstd.open(path, "rb") as f:
            return f.read()
    except ImportError:
        pass
    except OSError:
        return None
    exe = shutil.which("zstd")
    if not exe:
        return None
    r = subprocess.run([exe, "-dcq", path], capture_output=True)
    return r.stdout if r.returncode == 0 else None


def archived_codex(start: date, end: date, home: Path | None = None) -> tuple[list[Prompt], int]:
    """Codex 가 압축해 둔 옛 기록(~/.codex/sessions/YYYY/MM/DD/*.jsonl.zst)의 사용자 글. search 색인은 이 파일을 안 읽음.
    (프롬프트, 못 읽은 파일 수). 읽는 규칙은 색인과 같음 (search_index._codex_line: 하위 에이전트 세션·주입 글 제외).
    분기 세션은 원래 세션에 이미 있는 앞부분 사용자 글을 뺌."""
    from stoner import search_index
    root = (home or Path.home()) / ".codex/sessions"
    first, out, failed, texts = start - timedelta(days=ARCHIVE_SLACK), [], 0, {}
    for path in sorted(glob.glob(str(root / "*/*/*/*.jsonl.zst"))):
        try:
            day = date(*map(int, Path(path).parts[-4:-1]))
        except ValueError:
            continue
        if not first <= day <= end:
            continue
        raw = _unzstd(path)
        if raw is None:
            failed += 1
            continue
        state = {"sid": None, "cwd": None, "forked_from": None, "skip": 0, "next_head": 1}
        got = []
        for line in raw.splitlines():
            row = search_index._codex_line(line, state)
            if state["skip"]:
                break
            if row and row[0] == "user":
                got.append((row[1], row[2]))
        if state["skip"] or not state["sid"]:
            continue
        parent = texts.get(state["forked_from"]) or set()
        while got and got[0][1] in parent:
            got.pop(0)
        texts[state["sid"]] = {x for _, x in got} | parent
        for ts, text in got:
            x = _parse_ts(ts)
            if x is not None:
                out.append(Prompt("codex", state["sid"], x, text))
    return out, failed


def load_work(conn: sqlite3.Connection, start: date, end: date) -> dict:
    """PR 연 수·머지 수(저장소별), 티켓 수, stoner 가 기록한 세션 수. PR·티켓 제목은 summarizer 입력용."""
    a, b = _bounds(start, end)
    opened, merged, titles = Counter(), Counter(), []
    tickets = set()
    for repo, created, merged_at, title, ticket in conn.execute(
            "SELECT p.repo, COALESCE(p.created_at, p.first_seen_at), p.merged_at, p.title, w.ticket_key "
            "FROM pull_request p LEFT JOIN work_unit w ON w.id = p.work_unit_id "
            "WHERE (COALESCE(p.created_at, p.first_seen_at) >= ? AND COALESCE(p.created_at, p.first_seen_at) < ?) "
            "OR (p.merged_at >= ? AND p.merged_at < ?)", (a, b, a, b)):
        hit = False
        if a <= created < b:
            opened[repo] += 1
            hit = True
        if merged_at and a <= merged_at < b:
            merged[repo] += 1
            hit = True
        if hit:
            if ticket:
                tickets.add(ticket)
            if title:
                titles.append(f"{repo}: {title}")
    ticket_titles = {}
    for key, title in conn.execute(
            "SELECT DISTINCT w.ticket_key, w.title FROM event_log e JOIN work_unit w ON w.id = e.work_unit_id "
            "WHERE e.ts >= ? AND e.ts < ? AND w.ticket_key IS NOT NULL", (a, b)):
        tickets.add(key)
        ticket_titles[key] = title
    recorded = conn.execute("SELECT COUNT(*) FROM agent_session WHERE started_at >= ? AND started_at < ?",
                            (a, b)).fetchone()[0]
    return {"prs_opened": dict(opened.most_common()), "prs_merged": dict(merged.most_common()),
            "tickets": len(tickets), "sessions_recorded": recorded,
            "_pr_titles": titles, "_ticket_titles": [f"{k}: {v}" for k, v in sorted(ticket_titles.items()) if v]}


# ---- 숫자 (결정적) ----

def quartiles(values: list[int]) -> tuple[int, int, int]:
    """0 이 아닌 날의 사분위 경계 (q1, q2, q3). 잔디밭 5단계: 0 · 1–q1 · –q2 · –q3 · q3 초과."""
    xs = sorted(v for v in values if v > 0)
    if not xs:
        return 0, 0, 0
    if len(xs) == 1:
        return xs[0], xs[0], xs[0]
    q = statistics.quantiles(xs, n=4, method="inclusive")
    q1 = round(q[0])
    q2 = max(round(q[1]), q1)
    return q1, q2, max(round(q[2]), q2)


def level(v: int, q: tuple[int, int, int]) -> int:
    if v <= 0:
        return 0
    return 1 if v <= q[0] else 2 if v <= q[1] else 3 if v <= q[2] else 4


def busiest_window(ts: list[float], width: float = 3600) -> tuple[int, float | None]:
    """width 초 안에 든 프롬프트가 가장 많은 구간 (개수, 시작 시각)."""
    ts = sorted(ts)
    best, at, j = 0, None, 0
    for i, x in enumerate(ts):
        while j < len(ts) and ts[j] - x < width:
            j += 1
        if j - i > best:
            best, at = j - i, x
    return best, at


def max_concurrent(prompts: list[Prompt], bucket: int = CONCURRENT_BUCKET) -> tuple[int, float | None]:
    """같은 bucket 초 칸 안에 프롬프트를 받은 서로 다른 세션 수의 최대 (개수, 칸 시작 시각)."""
    cells: dict[int, set] = defaultdict(set)
    for p in prompts:
        cells[int(p.ts // bucket)].add(p.session)
    if not cells:
        return 0, None
    k = max(sorted(cells), key=lambda c: len(cells[c]))
    return len(cells[k]), k * bucket


def _mixed(word: str) -> bool:
    return any(c.isascii() and c.isalpha() for c in word) and any(c.isdigit() for c in word)


def shareable(text: str) -> bool:
    """화면에 그대로 찍어도 되는 짧은 글인지. 모양으로만 거르므로 넓게 뺌: 주소·경로·토큰·긴 숫자·여러 줄,
    비밀값 가림에 걸리는 글, 영문과 숫자가 섞인 낱말(hunter2!), 기호 낀 낱말(token=x, sk_live_x), 비밀번호 같은 낱말(pw),
    사람 이름 꼴(김민수한테, John)."""
    from stoner import reminders
    if not text or len(text) > SHORT or "\n" in text or _UNSAFE.search(text):
        return False
    if reminders.mask(text) != text or any(_mixed(w) for w in text.split()):
        return False
    return not (_SYMBOL.search(text) or _SECRET_WORD.search(text) or _KO_NAME.search(text) or _EN_NAME.search(text))


def short_top(prompts: list[Prompt], limit: int = TOP_SHORT, minimum: int = MIN_SHORT) -> list[tuple[str, int]]:
    norm = lambda s: re.sub(r"\s+", " ", s.strip())  # noqa: E731
    counts = Counter(norm(p.text) for p in prompts if len(norm(p.text)) <= SHORT)
    return [(k, n) for k, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
            if n >= minimum and shareable(k)][:limit]


def build(prompts: list[Prompt], start: date, end: date, work: dict | None = None, now: float | None = None,
          short_prompts: bool = False, show_user: bool = False) -> dict:
    """영수증 숫자. prompts 는 clean() 을 거친 것. 원문은 short_prompts 일 때 short_top 에 든 것 외에는 담지 않음.
    show_user: OS 사용자명을 찍음 (공유용이라 기본은 뺌)."""
    work = work or {}
    local = [(p, datetime.fromtimestamp(p.ts)) for p in prompts]
    ndays = (end - start).days + 1
    per_day = [0] * ndays
    hours, weekdays = [0] * 24, [0] * 7
    for _, d in local:
        i = (d.date() - start).days
        if 0 <= i < ndays:
            per_day[i] += 1
        hours[d.hour] += 1
        weekdays[d.weekday()] += 1
    by_agent = Counter(p.agent for p in prompts)
    by_session = Counter(p.session for p in prompts)
    worked = sum(1 for v in per_day if v)
    total = len(prompts)
    top_day = max(range(ndays), key=lambda i: (per_day[i], -i)) if total else None
    window, window_at = busiest_window([p.ts for p in prompts])
    conc, conc_at = max_concurrent(prompts)
    dawn = max((d for _, d in local if d.hour < DAWN_HOUR), key=lambda d: d.time(), default=None)
    lengths = [len(p.text.strip()) for p in prompts]
    q = quartiles(per_day)
    pct = lambda n: round(100 * n / total, 1) if total else 0.0  # noqa: E731
    top_hour = max(range(24), key=lambda h: (hours[h], -h)) if total else None
    corrections = sum(1 for p in prompts if _CORRECTION.match(p.text))
    return {
        "start": start.isoformat(), "end": end.isoformat(),
        "issued": datetime.fromtimestamp(now or time.time()).strftime("%Y-%m-%d"),
        "user": getpass.getuser() if show_user else None,
        "prompts": total, "by_agent": {"claude": by_agent.get("claude", 0), "codex": by_agent.get("codex", 0)},
        "sessions": len(by_session), "sessions_recorded": work.get("sessions_recorded"),
        "days": ndays, "worked_days": worked, "per_worked_day": round(total / worked) if worked else 0,
        "first": datetime.fromtimestamp(prompts[0].ts).strftime("%m-%d %H:%M") if prompts else None,
        "top_day": {"date": (start + timedelta(days=top_day)).isoformat(), "count": per_day[top_day]} if total else None,
        "top_hour_window": {"count": window, "start": datetime.fromtimestamp(window_at).strftime("%m-%d %H:%M")}
        if window_at else None,
        "concurrent": {"count": conc, "at": datetime.fromtimestamp(conc_at).strftime("%m-%d %H:%M")} if conc_at else None,
        "latest_dawn": dawn.strftime("%H:%M (%m-%d)") if dawn else None,
        "per_day": per_day, "quartiles": list(q), "levels": [level(v, q) for v in per_day],
        "hours": hours, "top_hour": top_hour, "late_share": pct(sum(hours[0:3])),
        "weekdays": weekdays, "weekend_share": pct(weekdays[5] + weekdays[6]),
        "median_length": round(statistics.median(lengths)) if lengths else 0,
        "short_share": pct(sum(1 for n in lengths if n <= SHORT)),
        "korean_share": pct(sum(1 for p in prompts if _HANGUL.search(p.text))),
        "per_session": round(total / len(by_session), 1) if by_session else 0,
        "longest_session": max(by_session.values(), default=0),
        "short_top": [{"text": k, "count": n} for k, n in short_top(prompts)] if short_prompts else [],
        "corrections": {"count": corrections, "share": pct(corrections)},
        "why": sum(1 for p in prompts if _WHY.search(p.text)),
        "prs_opened": work.get("prs_opened") or {}, "prs_merged": work.get("prs_merged") or {},
        "tickets": work.get("tickets", 0),
    }


# ---- 해석 (--summarize) ----

PROMPT = """아래는 한 개발자가 {start} – {end} 동안 코딩 에이전트에게 보낸 프롬프트(시간순, 일부는 잘림)와 그 기간의 PR·티켓 제목임.
이 사람의 '작업 영수증'에 들어갈 해석을 써 줘.

규칙:
- 프롬프트 원문을 인용하거나 그대로 옮기지 말 것. 무엇을 했는지 자기 말로 요약
- 사람 이름·이메일·주소·토큰·비밀값은 쓰지 말 것
- 항목마다 짧게 ({style})

다음 형식의 JSON 하나만 출력 (코드 블록·설명 없이):
{{"focus": [{{"name": "집중한 일 이름 (15자 안팎)", "refs": "12자 이내 짧은 표시 (예: DP-910 외 3, PR 91개, 6 티켓)", "note": "무엇을 했는지 40자 안팎 한 줄"}}],
 "returns": ["막히거나 되돌리거나 오래 헤맨 일, 40자 안팎 한 줄"],
 "learned": ["새로 배우거나 정리한 개념·도구, 30자 안팎 한 줄"],
 "oneliner": "이 기간을 한 줄로 (영수증 맨 아래 인사말처럼)"}}
focus 는 3~6개, returns 는 3~7개, learned 는 3~8개.

{data}"""
STYLE = {"ko": "한국어, 명사형 종결(~함, ~됨)", "en": "English, short plain phrases"}
LIMITS = {"focus": 6, "returns": 7, "learned": 8}
TEXT_BUDGET = 60000  # summarizer 에 넘길 프롬프트 글자 수 상한
ONE_LIMIT = 300  # 프롬프트 하나에서 넘기는 글자 수


def _sample(prompts: list[Prompt], budget: int = TEXT_BUDGET) -> list[str]:
    """너무 짧은 글은 빼고, 자격 증명 모양을 가리고, 넘치면 기간 전체에서 고르게 뽑음."""
    from stoner import reminders
    lines = [f"{datetime.fromtimestamp(p.ts):%m-%d %H:%M} {reminders.mask(re.sub(r'\s+', ' ', p.text.strip()))[:ONE_LIMIT]}"
             for p in prompts if len(p.text.strip()) > 6]
    size = sum(len(x) + 1 for x in lines)
    if size <= budget:
        return lines
    step = size / budget
    return [lines[int(i * step)] for i in range(int(len(lines) / step))]


def _short(value, limit: int = 120) -> str:
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def interpret(result: dict | None) -> dict | None:
    """summarizer 결과를 고정 모양으로. 모양이 다른 값은 버림."""
    if not isinstance(result, dict):
        return None
    focus = []
    for x in result.get("focus") or []:
        if isinstance(x, dict) and x.get("name"):
            focus.append({"name": _short(x["name"], 40), "refs": _short(x.get("refs") or "", 20),
                          "note": _short(x.get("note") or "")})
    lists = {k: [_short(v) for v in result.get(k) or [] if isinstance(v, str) and v.strip()][:LIMITS[k]]
             for k in ("returns", "learned")}
    out = {"focus": focus[:LIMITS["focus"]], **lists,
           "oneliner": _short(result.get("oneliner") or "", 80) if isinstance(result.get("oneliner"), str) else ""}
    return out if any(out.values()) else None


def summarize(data: dict, prompts: list[Prompt], work: dict, command: str, timeout: int = 600) -> bool:
    from stoner import reminders, worklog
    payload = {"prompts": _sample(prompts), "pull_requests": [reminders.mask(x) for x in work.get("_pr_titles", [])[:200]],
               "tickets": [reminders.mask(x) for x in work.get("_ticket_titles", [])[:100]]}
    prompt = PROMPT.format(start=data["start"], end=data["end"], style=STYLE.get(i18n.lang(), STYLE["en"]),
                           data=json.dumps(payload, ensure_ascii=False, indent=0))
    found = interpret(worklog._ask(prompt, command, timeout))
    data["summary"] = found
    return found is not None


# ---- 그리기 ----

def _n(v) -> str:
    return f"{v:,}"


def _repos(d: dict) -> str:
    return ", ".join(f"{k} {v}" for k, v in d.items())


def render_markdown(data: dict) -> str:
    out = [f"# {t('작업 영수증')}", "", f"{t('기록 기간')}: {data['start']} – {data['end']}", ""]
    if not data["prompts"]:
        out.append(t("이 기간 프롬프트 없음"))
    rows = [
        (t("보낸 프롬프트"), f"{_n(data['prompts'])} (Claude {_n(data['by_agent']['claude'])} · Codex {_n(data['by_agent']['codex'])})"),
        (t("프롬프트를 보낸 세션"), _n(data["sessions"])),
        (t("일한 날"), t("{a}일 / {b}일", a=data["worked_days"], b=data["days"])),
        (t("가장 많이 쓴 날"), f"{data['top_day']['count']} ({data['top_day']['date']})" if data["top_day"] else "-"),
        (t("가장 바빴던 1시간"), f"{data['top_hour_window']['count']} ({data['top_hour_window']['start']}–)" if data["top_hour_window"] else "-"),
        (t("동시에 굴린 세션 최대"), str(data["concurrent"]["count"]) if data["concurrent"] else "-"),
        (t("가장 늦은 새벽"), data["latest_dawn"] or t("없음")),
        (t("프롬프트 길이 중앙값"), t("{n}자", n=data["median_length"])),
        (t("12자 이하 짧은 지시"), f"{data['short_share']}%"),
        (t("\"아니\"·no 로 시작한 프롬프트"), f"{data['corrections']['count']} ({data['corrections']['share']}%)"),
        (t("연 PR"), f"{sum(data['prs_opened'].values())} ({_repos(data['prs_opened'])})" if data["prs_opened"] else "0"),
        (t("머지된 PR"), f"{sum(data['prs_merged'].values())} ({_repos(data['prs_merged'])})" if data["prs_merged"] else "0"),
        (t("티켓"), str(data["tickets"])),
    ]
    out += [f"- {k}: {v}" for k, v in rows]
    if data["short_top"]:
        out += ["", f"## {t('자주 쓴 짧은 프롬프트')}"] + [f"- {x['text']} — {t('{n}회', n=x['count'])}" for x in data["short_top"]]
    s = data.get("summary")
    if s:
        if s["focus"]:
            out += ["", f"## {t('주문 내역 · 집중한 일')}"] + [
                f"- **{x['name']}**{f' ({x['refs']})' if x['refs'] else ''}: {x['note']}" for x in s["focus"]]
        for key, title in (("returns", "반품 · 교환 내역"), ("learned", "적립 포인트 · 배운 것")):
            if s[key]:
                out += ["", f"## {t(title)}"] + [f"- {x}" for x in s[key]]
        if s["oneliner"]:
            out += ["", f"> {s['oneliner']}"]
    return "\n".join(out) + "\n"


CSS = """
/* 80mm 감열지 영수증. 외부 폰트·스크립트 없음 (오프라인으로 열림) */
:root{color-scheme:light dark;--bg:light-dark(#d9dbdf,#1b1c1f);--paper:#fbfaf6;--ink:#151515;--mute:#5d5d5d;--stamp:#c8102e}
*{box-sizing:border-box;min-width:0}
html,body{margin:0}
body{background:var(--bg);font:15px/1.5 ui-monospace,"SF Mono",Menlo,"D2Coding","Nanum Gothic Coding",Consolas,monospace;padding:32px 12px 56px}
.rc{position:relative;max-width:460px;margin:0 auto;background:var(--paper);color:var(--ink);padding:28px 24px 30px;box-shadow:0 1px 0 rgba(0,0,0,.08),0 10px 28px rgba(0,0,0,.16)}
.rc::before,.rc::after{content:"";position:absolute;left:0;right:0;height:10px;background:linear-gradient(-45deg,transparent 7px,var(--paper) 0) 0 0/14px 10px,linear-gradient(45deg,transparent 7px,var(--paper) 0) 0 0/14px 10px}
.rc::before{top:-10px;transform:scaleY(-1)}.rc::after{bottom:-10px}
.ctr{text-align:center}.sub{font-size:13px;letter-spacing:.04em}
h1{font:800 clamp(30px,8vw,40px)/1.1 system-ui,-apple-system,"Apple SD Gothic Neo","Malgun Gothic",sans-serif;margin:6px 0 4px;letter-spacing:-.02em}
.hr{border:0;border-top:2px dashed var(--ink);margin:14px 0}.hr2{border:0;border-top:1px solid var(--ink);margin:10px 0}
.row{display:flex;justify-content:space-between;gap:12px;align-items:baseline}
.row .v{white-space:nowrap;text-align:right;font-variant-numeric:tabular-nums}
.ind{padding-left:1.2em;color:var(--mute)}.big{font-size:17px;font-weight:700}
.sec{background:var(--ink);color:var(--paper);font-weight:700;padding:3px 8px;margin:18px 0 10px}
.note{font-size:13px;color:var(--mute);margin:6px 0 0}
.grass{display:grid;justify-content:center;gap:3px;font-size:12px}
.grass span{aspect-ratio:1;border:1px solid var(--ink)}
.grass i{font-style:normal;text-align:center;color:var(--mute);white-space:nowrap;overflow:visible}
.grass span.x{border:0}
.l0{background:transparent;border-color:#bbb!important}
.l1{background:repeating-linear-gradient(45deg,var(--ink) 0 1px,transparent 1px 4px)}
.l2{background:repeating-linear-gradient(45deg,var(--ink) 0 2px,transparent 2px 4px)}
.l3{background:repeating-linear-gradient(45deg,var(--ink) 0 3px,transparent 3px 4px)}
.l4{background:var(--ink)}
.key{display:flex;gap:10px;flex-wrap:wrap;font-size:13px;margin-top:8px;align-items:center}
.key span{display:inline-block;width:12px;height:12px;border:1px solid var(--ink);vertical-align:-2px;margin-right:3px}
.hours{display:grid;grid-template-columns:repeat(24,minmax(0,1fr));gap:2px;align-items:end;height:110px;border-bottom:1px solid var(--ink)}
.hours div{background:repeating-linear-gradient(0deg,var(--ink) 0 2px,transparent 2px 3px)}
.hours div.top,.bars .t.top{background:var(--ink)}
.hx{display:grid;grid-template-columns:repeat(4,1fr);font-size:13px;color:var(--mute)}
.bars{display:grid;grid-template-columns:1.4em minmax(0,1fr) max-content;gap:4px 8px;align-items:center}
.bars .t{height:12px;background:repeating-linear-gradient(90deg,var(--ink) 0 2px,transparent 2px 3px)}
.bars .v{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.item{margin:0 0 9px}.item p{margin:1px 0 0 1.2em;font-size:13px;color:var(--mute)}
ul.plain{list-style:none;margin:0;padding:0}
ul.plain li{padding-left:1.2em;text-indent:-1.2em;margin-bottom:4px}
ul.plain li::before{content:"* "}
.stamp{position:absolute;left:30%;top:-12px;transform:rotate(-12deg);border:3px double var(--stamp);color:var(--stamp);font-weight:800;font-size:18px;padding:4px 10px;opacity:.82;pointer-events:none}
.bc{display:block;width:100%;height:56px;margin-top:6px}
.total{font-size:20px;font-weight:700}
@media(max-width:420px){.rc{padding:24px 14px 26px}}
"""


def _row(k: str, v: str, cls: str = "row") -> str:
    return f'<div class="{cls}"><span>{html.escape(k)}</span><span class="v">{html.escape(v)}</span></div>'


def _grass(data: dict, names: str) -> str:
    start, end = date.fromisoformat(data["start"]), date.fromisoformat(data["end"])
    first = start - timedelta(days=start.weekday())
    weeks = (end - first).days // 7 + 1
    every = max(1, -(-weeks // 8))  # 머리 날짜는 8개 안팎만
    cells = ["<i></i>"]
    for w in range(weeks):
        d = first + timedelta(days=7 * w)
        cells.append(f"<i>{d.month}/{d.day}</i>" if w % every == 0 else "<i></i>")
    for r in range(7):
        cells.append(f"<i>{names[r]}</i>")
        for w in range(weeks):
            d = first + timedelta(days=7 * w + r)
            i = (d - start).days
            if 0 <= i < data["days"]:
                v = data["per_day"][i]
                cells.append(f'<span class="l{data["levels"][i]}" title="{d.month}/{d.day} {v}"></span>')
            else:
                cells.append('<span class="x"></span>')
    size = "36px" if weeks <= 10 else "1fr"
    return (f'<div class="grass" style="grid-template-columns:2.2em repeat({weeks},minmax(0,{size}))">'
            + "".join(cells) + "</div>")


def _barcode(seed: int) -> str:
    s, x, bars = seed or 1, 0, []
    while x < 300:
        s = s * 16807 % 2147483647
        w = 1 + s % 4
        s = s * 16807 % 2147483647
        bars.append(f'<rect x="{x}" y="0" width="{w}" height="56" fill="#151515"/>')
        x += w + 1 + s % 3
    return f'<svg class="bc" viewBox="0 0 {x} 56" preserveAspectRatio="none" aria-hidden="true">{"".join(bars)}</svg>'


def render_html(data: dict) -> str:
    e = html.escape
    lang = i18n.lang()
    names = DAYS.get(lang, DAYS["en"])
    s = data.get("summary") or {}
    b = []
    customer = f'<div class="sub">{e(t("손님 {user}", user=data["user"]))}</div>' if data.get("user") else ""
    b.append(f'<div class="ctr"><div class="sub">STONER · CLAUDE CODE + CODEX</div><h1>{e(t("작업 영수증"))}</h1>'
             f'{customer}</div><hr class="hr">')
    b.append(_row(t("기록 기간"), f"{data['start']} – {data['end']}") + _row(t("발행"), data["issued"]) + '<hr class="hr">')
    b.append(_row(t("보낸 프롬프트"), t("{n}개", n=_n(data["prompts"])), "row big"))
    b.append(_row("Claude", t("{n}개", n=_n(data["by_agent"]["claude"])), "row ind"))
    b.append(_row("Codex", t("{n}개", n=_n(data["by_agent"]["codex"])), "row ind"))
    b.append(_row(t("프롬프트를 보낸 세션"), t("{n}개", n=_n(data["sessions"]))))
    if data.get("sessions_recorded") is not None:
        b.append(_row(t("stoner 가 기록한 세션"), t("{n}개", n=_n(data["sessions_recorded"]))))
    b.append(_row(t("일한 날"), t("{a}일 / {b}일", a=data["worked_days"], b=data["days"])))
    b.append(_row(t("하루 평균 (일한 날)"), t("{n}개", n=_n(data["per_worked_day"]))))
    if data["first"]:
        b.append(_row(t("첫 프롬프트"), data["first"]))
    if data["top_day"]:
        b.append(_row(t("가장 많이 쓴 날"), f"{t('{n}개', n=_n(data['top_day']['count']))} ({data['top_day']['date'][5:]})"))
    if data["top_hour_window"]:
        w = data["top_hour_window"]
        b.append(_row(t("가장 바빴던 1시간"), f"{t('{n}개', n=w['count'])} ({w['start']}–)"))
    if data["concurrent"]:
        b.append(_row(t("동시에 굴린 세션 최대"), t("{n}개 (10분 안)", n=data["concurrent"]["count"])))
    b.append(_row(t("가장 늦은 새벽"), data["latest_dawn"] or t("없음")))

    q = data["quartiles"]
    b.append(f'<div class="sec">{e(t("잔디밭"))}</div>{_grass(data, names)}')
    b.append(f'<div class="key">{e(t("하루 프롬프트"))} <span class="l0"></span>0 <span class="l1"></span>1–{q[0]} '
             f'<span class="l2"></span>{q[0] + 1}–{q[1]} <span class="l3"></span>{q[1] + 1}–{q[2]} '
             f'<span class="l4"></span>{q[2] + 1}+</div>')

    hm = max(data["hours"]) or 1
    bars = "".join(f'<div class="{"top" if v == hm and v else ""}" style="height:{v / hm * 100:.1f}%" title="{h} {v}"></div>'
                   for h, v in enumerate(data["hours"]))
    b.append(f'<div class="sec">{e(t("시간대별 프롬프트"))}</div><div class="hours">{bars}</div>'
             f'<div class="hx"><span>0</span><span>6</span><span>12</span><span>18</span></div>')
    if data["top_hour"] is not None:
        b.append('<div style="margin-top:8px"></div>' + _row(
            t("가장 많이 쓴 시간대"), f"{t('{h}시', h=data['top_hour'])} ({t('{n}개', n=_n(data['hours'][data['top_hour']]))})"))
    b.append(_row(t("자정–새벽 3시 비중"), f"{data['late_share']}%"))

    wm = max(data["weekdays"]) or 1
    wd = "".join(f'<span>{names[i]}</span><div class="t{" top" if v == wm and v else ""}" style="width:{max(v / wm * 100, 1 if v else 0):.1f}%"></div>'
                 f'<span class="v">{e(t("{n}개", n=_n(v)))}</span>' for i, v in enumerate(data["weekdays"]))
    b.append(f'<div class="sec">{e(t("요일별 프롬프트"))}</div><div class="bars">{wd}</div>'
             f'<div style="margin-top:8px"></div>' + _row(t("주말 비중"), f"{data['weekend_share']}%"))

    b.append(f'<div class="sec">{e(t("주문 내역 · 집중한 일"))}</div>')
    for x in s.get("focus") or []:
        b.append(f'<div class="item"><div class="row"><b>{e(x["name"])}</b><span class="v">{e(x["refs"])}</span></div>'
                 f'<p>{e(x["note"])}</p></div>')
    if s.get("focus"):
        b.append('<hr class="hr2">')
    opened, merged = data["prs_opened"], data["prs_merged"]
    b.append(_row(t("연 PR"), t("{n}개", n=_n(sum(opened.values())))))
    b += [_row(k, t("{n}개", n=_n(v)), "row ind") for k, v in opened.items()]
    b.append(_row(t("머지된 PR"), t("{n}개", n=_n(sum(merged.values())))))
    b.append(_row(t("티켓"), t("{n}개", n=_n(data["tickets"]))))
    b.append(f'<hr class="hr"><div style="position:relative"><div class="row total"><span>{e(t("합계"))}</span>'
             f'<span class="v">{e(t("머지 {n}건", n=_n(sum(merged.values()))))}</span></div>'
             f'<div class="stamp">{e(t("수고했어요"))}</div></div>')

    b.append(f'<div class="sec">{e(t("일하는 방식"))}</div>')
    b.append(_row(t("프롬프트 길이 중앙값"), t("{n}자", n=data["median_length"])))
    b.append(_row(t("12자 이하 짧은 지시"), f"{data['short_share']}%"))
    b.append(_row(t("한글로 쓴 프롬프트"), f"{data['korean_share']}%"))
    b.append(_row(t("세션당 평균 프롬프트"), t("{n}개", n=data["per_session"])))
    b.append(_row(t("가장 긴 세션"), t("{n}개", n=_n(data["longest_session"]))))
    if data["short_top"]:
        b.append(f'<p class="note">[{e(t("자주 쓴 짧은 프롬프트"))}]</p>')
        b += [_row(x["text"], t("{n}회", n=x["count"]), "row ind") for x in data["short_top"]]

    for key, title in (("returns", "반품 · 교환 내역"), ("learned", "적립 포인트 · 배운 것")):
        if s.get(key):
            b.append(f'<div class="sec">{e(t(title))}</div><ul class="plain">'
                     + "".join(f"<li>{e(x)}</li>" for x in s[key]) + "</ul>")

    b.append(f'<div class="sec">{e(t("인내심 지표"))}</div>')
    c = data["corrections"]
    b.append(_row(t("\"아니\"·no 로 시작한 프롬프트"), f"{t('{n}개', n=_n(c['count']))} ({c['share']}%)"))
    b.append(_row(t("\"왜\"·why 가 들어간 프롬프트"), t("{n}개", n=_n(data["why"]))))

    b.append('<hr class="hr">')
    if s.get("oneliner"):
        b.append(f'<p class="ctr" style="margin:4px 0">{e(s["oneliner"])}</p>')
    b.append(_barcode(int(data["end"].replace("-", ""))))
    b.append(f'<p class="ctr sub" style="margin:4px 0 0">{data["start"]} – {data["end"]} · {e(t("감사합니다"))}</p>')
    note = t("로컬 대화 기록·stoner DB 기준 집계. 프롬프트 원문은 담지 않음") if not data["short_top"] else t(
        "로컬 대화 기록·stoner DB 기준 집계. 자주 쓴 짧은 프롬프트 말고는 원문을 담지 않음")
    if s:
        note += ". " + t("주문·반품·적립 내역은 summarizer 가 프롬프트를 읽고 요약한 것")
    b.append(f'<p class="note ctr">{e(note)}</p>')
    return (f'<!doctype html>\n<html lang="{lang}">\n<head>\n<meta charset="utf-8">\n'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f'<title>{e(t("작업 영수증"))} {data["start"]} – {data["end"]}</title>\n<style>{CSS}</style>\n</head>\n'
            f'<body>\n<main class="rc">\n' + "\n".join(b) + "\n</main>\n</body>\n</html>\n")


def render_json(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1) + "\n"


RENDER = {"html": render_html, "json": render_json, "md": render_markdown}


def _connect() -> sqlite3.Connection | None:
    """stoner DB 를 읽기 전용으로 (없으면 None: PR·티켓 없이 프롬프트만 셈)."""
    return store.connect_readonly(timeout=3) if store.db_path().exists() else None


def summary_command() -> str:
    """요약 명령. 설정이 없으면 worklog.summarizer 가 기본 AI 명령(dispatcher 엔진)을 고름. 그것도 없으면 멈춤."""
    from stoner import worklog
    conn = _connect()
    if conn is None:
        from stoner import ingress
        command = os.environ.get("STONER_SUMMARIZER") or next(
            (v for k, v in ingress.AI_COMMANDS.items() if shutil.which(k)), "")
    else:
        with closing(conn):
            command = worklog.summarizer(conn, read_only=True)
    if not command:
        raise SystemExit(t("요약할 AI 명령을 못 찾음 (claude·codex 없음) → stoner config set summarizer '<명령>'"))
    return command


def collect(first: date, last: date, command: str | None = None, short_prompts: bool = False,
            show_user: bool = False) -> tuple[dict, bool | None]:
    """영수증 데이터와 요약 결과 (요약 안 함: None, 성공: True, 실패: False)."""
    conn = _connect()
    if conn is None:
        work = {}
    else:
        with closing(conn):
            work = load_work(conn, first, last)
    prompts = load_prompts(first, last)
    data = build(prompts, first, last, work, short_prompts=short_prompts, show_user=show_user)
    summarized = summarize(data, prompts, work, command) if command and prompts else None
    return data, summarized


def run(start: date | None, end: date | None, days: int | None, fmt: str, out: str | None, summarize_: bool = False,
        open_: bool = False, today: date | None = None, short_prompts: bool = False,
        show_user: bool = False) -> tuple[dict, Path | None]:
    """영수증을 만들어 out 에 저장하거나 stdout 으로 냄. (데이터, 저장한 경로) 를 돌려줌."""
    if open_:
        fmt = "html"
        out = out or str(store.data_dir() / "reports" / "receipt-{start}-{end}.html")
    if fmt == "text":  # 형식을 안 주면 저장 파일 확장자로, 아니면 Markdown
        fmt = next((k for k in RENDER if out and out.endswith("." + k)), "md")
    if fmt not in RENDER:
        raise SystemExit(t("영수증은 html·json·md 만 냄"))
    first, last = period(start, end, days, today or date.today())
    command = summary_command() if summarize_ else None
    data, summarized = collect(first, last, command, short_prompts, show_user)
    if summarized is False:
        print(t("요약 실패 → 요약 없이 냄"), file=sys.stderr)
    text = RENDER[fmt](data)
    if not out:
        print(text, end="")
        return data, None
    path = Path(out.format(start=first.isoformat(), end=last.isoformat(), date=last.isoformat(),
                           kind="receipt")).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    print(t("저장: {path}", path=path))
    if open_:
        subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", str(path)], capture_output=True)
    return data, path
