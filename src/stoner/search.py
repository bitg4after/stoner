"""지난 대화 찾기 (stoner search). 세션 제목·사용자가 직접 쓴 말·에이전트 답변에서 찾고, 다시 여는 명령을 알려 줌.

대화 기록은 search_index 가 새로 붙은 부분만 이어 읽어 둔 색인에서 찾음 (어떤 글을 담는지는 search_index 참고).
모든 낱말이 들어 있는 대화만 보여 주고, 어디서 맞았는지로 순서를 정함:
1. 제목에 모든 낱말  2. 사용자 글 하나에 모든 낱말  3. 제목·사용자 글에 흩어져 있음  4. 답변까지 합쳐야 맞음
3·4 안에서는 낱말이 가까운 글들에 모여 있는 대화부터(모든 낱말을 담는 가장 짧은 구간), 그다음 마지막 글이 최근인 순.
최근 여부(정렬·`days`·표시 시각)는 마지막 글 시각으로 봄. 파일 mtime 은 대화 없이 세션을 열기만 해도 바뀌어 쓰지 않음.
발화가 수천 개인 긴 세션은 낱말이 우연히 흩어져 있기만 해도 3 이 되기 쉬워서, 최근 순만으로는 늘 위로 올라옴.
붙여 넣은 문서·로그처럼 긴 사용자 글(ONE_PROMPT_MAX 자 초과)은 낱말이 다 들어 있기 쉬워서 2 가 아니라 3 으로 봄.
분기 세션이 원래 세션에서 물려받은 글로만 맞으면 따로 보여 주지 않고 원래 세션 아래 '분기' 로 붙임.

낱말 자리 하나에 '|' 로 여러 표현을 줄 수 있음 (`단축|shorten 커뮤니티|community`): 자리마다 하나만 맞으면 됨.
뜻이 같은 다른 말·영어·어간은 검색을 부르는 에이전트가 넣고, 여기서는 언어를 따로 다루지 않음.
결과마다 맞은 글이 속한 구간의 머리 글(search_index 참고)과, 그 세션이 실제로 작업한 작업 단위(티켓 키·제목, 티켓이 없으면
브랜치)를 같이 보여 줌. 작업 단위는 고를 때 구분하는 데만 쓰고 맞춤에는 넣지 않음 (티켓을 알고 세션을 찾는 경우는 적음)."""
import os
import shlex
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from stoner import i18n, report, search_index, store, titles

_EN = {"맞는 대화 없음": "no matching conversations", "(답변)": "(reply)", "분기": "fork", "구간": "section", "작업": "work"}
t = i18n.translator(_EN)

SNIPPETS = 2
SNIPPET_WIDTH = 120
WORK_SHOWN = 2  # 결과마다 보여 줄 작업 단위 수 (최근에 작업한 순)
WORK_WIDTH = 60
ONE_PROMPT_MAX = 1500  # 실제 기록에서 stoner summarizer 에 넘긴 작업 기록(JSON)이 2단계를 차지하던 것 기준


@dataclass
class Hit:
    sid: str
    agent: str
    path: str
    last: float
    cwd: str | None = None
    title: str | None = None
    tier: int = 0
    span: int = 0  # 모든 낱말을 담는 가장 짧은 발화 구간 (순번 차이)
    snippets: list[tuple[str, str]] = field(default_factory=list)  # (role, 발췌)
    anchor: int | None = None  # 첫 발췌의 글 순번 (구간 머리를 찾을 때 씀)
    section: str | None = None  # 그 글이 속한 구간의 머리 글 (발췌와 같은 글이면 없음)
    forks: list[tuple[str, float]] = field(default_factory=list)   # 물려받은 글로만 맞은 분기 세션 (ID, 마지막 활동)
    work: list[str] = field(default_factory=list)  # 이 세션이 작업한 작업 단위 ('키 제목' 또는 브랜치), 최근 순

    @property
    def resume(self) -> str:
        if self.agent == "codex":
            return f"codex resume {self.sid}"
        return (f"cd {shlex.quote(self.cwd)} && " if self.cwd else "") + f"claude -r {self.sid}"


Slot = tuple[str, ...]  # 낱말 자리 하나의 표현들 (하나만 맞으면 됨)


def parse(query: str) -> list[Slot]:
    return [alts for alts in (tuple(a for a in token.lower().split("|") if a) for token in query.split()) if alts]


def _in(slot: Slot, text: str) -> bool:
    return any(a in text for a in slot)


def _snippet(text: str, slot: Slot) -> str:
    flat = " ".join(text.split())
    low = flat.lower()
    at = min((low.find(a) for a in slot if a in low), default=0)
    start = max(0, at - SNIPPET_WIDTH // 3)
    cut = flat[start:start + SNIPPET_WIDTH]
    return ("…" if start else "") + cut + ("…" if start + SNIPPET_WIDTH < len(flat) else "")


def _tier(words: list[Slot], title: str, user: list[str], agent: list[str]) -> int | None:
    if all(_in(w, title) for w in words):
        return 1
    if any(len(u) <= ONE_PROMPT_MAX and all(_in(w, u) for w in words) for u in user):
        return 2
    hay = "\n".join([title, *user])
    if all(_in(w, hay) for w in words):
        return 3
    if all(_in(w, hay + "\n" + "\n".join(agent)) for w in words):
        return 4
    return None


def _span(words: list[Slot], title: str, rows: list[tuple[int, str]]) -> int:
    """제목에 없는 낱말을 모두 담는 가장 짧은 발화 구간(seq 차이). rows 는 (seq, 소문자 글) seq 순."""
    need = [w for w in words if not _in(w, title)]
    if not need:
        return 0
    marks = [(seq, [w for w in need if _in(w, x)]) for seq, x in rows]
    count, covered, left, best = defaultdict(int), 0, 0, 1 << 30
    for seq, ws in marks:
        for w in ws:
            count[w] += 1
            covered += count[w] == 1
        while covered == len(need):
            best = min(best, seq - marks[left][0])
            for w in marks[left][1]:
                count[w] -= 1
                covered -= count[w] == 0
            left += 1
    return best


def _snippets(words: list[Slot], tier: int, texts: list[tuple[str, str, int]]) -> list[tuple[str, str, int]]:
    """(role, 발췌, 글 순번). 맞은 낱말이 많은 글부터. 답변에서만 맞은 대화는 답변 발췌를 하나 넣음."""
    def best(role):
        scored = [(sum(_in(w, x.lower()) for w in words), i, x, seq) for i, (r, x, seq) in enumerate(texts) if r == role]
        return [(role, _snippet(x, next(w for w in words if _in(w, x.lower()))), seq)
                for n, _, x, seq in sorted(scored, key=lambda s: (-s[0], s[1])) if n]
    user = best("user")
    return (user[:SNIPPETS - 1] + best("agent")[:1]) if tier == 4 else user[:SNIPPETS]


def refresh() -> int:
    """색인을 지금 대화 기록에 맞춤 (sync 가 미리 불러 첫 검색이 원본을 다 읽지 않게 함)."""
    conn = search_index.connect()
    try:
        return search_index.refresh(conn)
    finally:
        conn.close()


def find(query: str, days: int | None = None, agent: str | None = None, limit: int = 20) -> list[Hit]:
    """모든 낱말이 제목·사용자 글·답변 어딘가에 있는 대화. 지금 대화(CLAUDE_CODE_SESSION_ID)는 뺌."""
    words = parse(query)
    if not words:
        return []
    conn = store.connect()
    try:
        db_titles = dict(conn.execute("SELECT session_id, title FROM agent_session WHERE title IS NOT NULL"))
        idx = search_index.connect()
        try:
            search_index.refresh(idx, agent)
            hits = _match(idx, words, days, agent, limit, db_titles)
        finally:
            idx.close()
        _attach_work(conn, hits)
        return hits
    finally:
        conn.close()


def _attach_work(conn, hits: list[Hit]) -> None:
    """세션이 실제로 작업한(worked_at) worktree 의 작업 단위. 읽기만 한 곳과 기준 checkout(prod·main)은 뺌."""
    if not hits:
        return
    by_sid = {h.sid: h for h in hits}
    rows = conn.execute(
        "SELECT sw.session_id, u.ticket_key, u.title, MIN(w.branch), MAX(sw.worked_at) AS last "
        "FROM session_worktree sw JOIN worktree w ON w.path = sw.worktree_path JOIN work_unit u ON u.id = w.work_unit_id "
        f"WHERE sw.worked_at IS NOT NULL AND w.is_base = 0 AND sw.session_id IN ({','.join('?' * len(by_sid))}) "
        "GROUP BY sw.session_id, u.id ORDER BY last DESC", list(by_sid)).fetchall()
    for sid, key, title, branch, _ in rows:
        label = " ".join(x for x in (key, title) if x) if key else branch
        if label:
            by_sid[sid].work.append(label if len(label) <= WORK_WIDTH else label[:WORK_WIDTH] + "…")


def _match(idx, words, days, agent, limit, db_titles) -> list[Hit]:
    since = time.time() - days * 86400 if days else 0
    where, params = "skip = 0 AND sid IS NOT NULL AND mtime >= ?", [since]
    if agent:
        where, params = where + " AND agent = ?", params + [agent]
    current = os.environ.get("CLAUDE_CODE_SESSION_ID")
    sources = {}
    for path, ag, sid, mtime, last_ts, cwd, file_titles, forked_from in idx.execute(
            f"SELECT path, agent, sid, mtime, last_ts, cwd, titles, forked_from FROM source WHERE {where}", params):
        last = _epoch(last_ts) or mtime  # mtime 조건은 1차로 넓게 거르는 용도 (마지막 글 시각 ≤ mtime)
        if sid == current or last < since:
            continue
        title = db_titles.get(sid) or (search_index.claude_title(file_titles) if ag == "claude"
                                       else titles.meta_for(sid, "codex")[0])
        sources[path] = (Hit(sid, ag, path, last, cwd, title), forked_from)
    # 낱말이 하나라도 든 글만 가져와서 Python 으로 판정. SQLite lower() 는 ASCII 만 바꾸므로, 검색어에 대소문자가 있는
    # 다른 글자(é·Ü·Я 등)가 있을 때만 Python lower 를 씀 (글마다 Python 을 불러 느려서 한글·영어 검색에는 안 씀)
    texts = defaultdict(list)
    alts = [a for w in words for a in w]
    lower = "lower"
    if any(not c.isascii() and c.upper() != c for a in alts for c in a):
        idx.create_function("pylower", 1, lambda x: x.lower() if isinstance(x, str) else x, deterministic=True)
        lower = "pylower"
    cond = " OR ".join(f"instr({lower}(text), ?) > 0" for _ in alts)
    for path, role, text, inherited, seq in idx.execute(
            f"SELECT path, role, text, inherited, seq FROM utterance WHERE ({cond}) "
            f"AND path IN (SELECT path FROM source WHERE {where}) ORDER BY path, seq", alts + params):
        if path in sources:
            texts[path].append((role, text, inherited, seq))
    by_sid = {h.sid: p for p, (h, _) in sources.items()}
    hits, folded = {}, []
    for path, (hit, forked_from) in sources.items():
        rows, title = texts.get(path, []), (hit.title or "").lower()
        if not rows and not any(_in(w, title) for w in words):
            continue
        has_parent = forked_from in by_sid
        own = [row for row in rows if not (row[2] and has_parent)]
        if _rank(hit, words, title, own) is None:
            if has_parent and _rank(hit, words, title, rows) is not None:
                folded.append((by_sid[forked_from], hit))
            continue
        hits[path] = hit
    for parent_path, fork in folded:
        if parent_path in hits:
            hits[parent_path].forks.append((fork.sid, fork.last))
        else:  # 원래 세션이 낱말에 안 맞으면(제외 조건 등) 분기 세션을 그대로 보여 줌 (순위는 접을 때 이미 계산함)
            hits[fork.path] = fork
    top = sorted(hits.values(), key=lambda h: (h.tier, h.span, -h.last))[:limit]
    for h in top:
        if h.anchor is not None:
            head = idx.execute("SELECT seq, text FROM utterance WHERE path = ? AND role = 'user' AND head = 1 AND seq <= ? "
                               "ORDER BY seq DESC LIMIT 1", (h.path, h.anchor)).fetchone()
            if head and head[0] != h.anchor:
                h.section = _snippet(head[1], ("",))
    return top


def _epoch(iso: str | None) -> float | None:
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


def _rank(hit: Hit, words: list[Slot], title: str, rows: list[tuple]) -> int | None:
    """단계·구간·발췌를 hit 에 채움. rows 는 (role, 글, inherited, seq). 안 맞으면 None."""
    user = [(seq, x.lower()) for r, x, _, seq in rows if r == "user"]
    tier = _tier(words, title, [x for _, x in user], [x.lower() for r, x, _, _ in rows if r == "agent"])
    if tier is None:
        return None
    hit.tier = tier
    hit.span = 0 if tier <= 2 else _span(words, title, user if tier == 3 else [(seq, x.lower()) for _, x, _, seq in rows])
    picked = _snippets(words, tier, [(r, x, seq) for r, x, _, seq in rows])
    hit.snippets = [(r, x) for r, x, _ in picked]
    hit.anchor = picked[0][2] if picked else None
    return tier


def render(hits: list[Hit], now: float) -> str:
    if not hits:
        return t("맞는 대화 없음")
    root = store.work_root().rstrip("/") + "/"
    lines = []
    for h in hits:
        lines.append(f"{h.sid}  {h.agent}  {report.ago(h.last, now)}  {h.title or '-'}")
        if h.cwd:
            lines.append(f"    {h.cwd.removeprefix(root)}")
        if h.work:
            more = len(h.work) - WORK_SHOWN
            lines.append(f"    {t('작업')}: " + " · ".join(h.work[:WORK_SHOWN]) + (f" (+{more})" if more > 0 else ""))
        if h.section:
            lines.append(f"    {t('구간')}: \"{h.section}\"")
        lines += [f"    {t('(답변)') + ' ' if role == 'agent' else ''}\"{s}\"" for role, s in h.snippets]
        lines += [f"    {t('분기')}: {sid} ({report.ago(last, now)})" for sid, last in h.forks]
        lines.append(f"    → {h.resume}")
    return "\n".join(lines)
