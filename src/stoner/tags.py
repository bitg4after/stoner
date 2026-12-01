"""작업 태그: 작업 단위(work_unit)에 붙이는 이름표. 작업 하나에 여러 개, 티켓 없는 작업(untracked:<경로>)에도 붙음.

붙이는 경로: `stoner tag add`·MCP tag 도구(바로), `send --tag`(handoff 만). handoff 태그는 메시지에 남겨 두었다가
받은 세션이 그 메시지 뒤에 실제로 작업한 worktree(worked_at, 기준 checkout 제외)의 작업 단위에 붙임 — 넘길 때는
받는 쪽이 어느 티켓·worktree 에서 일할지 모르기 때문. 읽을 때마다(by_unit) settle 로 맞춤.
뗀 태그는 지우지 않고 removed_at 만 남겨서 settle 이 handoff 태그를 다시 붙이지 않게 함.

자동 태그 (아무도 --tag 를 안 줘도 붙음): sync 가 worktree 작업 단위에 레포·브랜치 종류·주제(for_branch),
handoff 는 받는 곳·글·refs 에서 레포·PR 번호·티켓 키(for_message)를 뽑아 손으로 준 태그 뒤에 합침(merge)."""
import json
import re
import time

from stoner import i18n

t = i18n.translator({
    "빈 태그": "empty tag",
    "태그 '{tag}': 공백·쉼표 없이 64자 이하": "tag '{tag}': no spaces or commas, at most 64 characters",
    "태그를 붙일 작업 없음 — --ticket 을 주거나 worktree 안에서 실행": (
        "no work to tag — pass --ticket or run inside a worktree"),
})
MAX_LEN = 64


def clean(tag: str) -> str:
    """앞의 '#' 는 떼고 소문자로. 정의된 태그 목록은 없음 (아무 이름이나 붙일 수 있음)."""
    name = tag.strip().lstrip("#").lower()
    if not name:
        raise ValueError(t("빈 태그"))
    if len(name) > MAX_LEN or any(c.isspace() or c == "," for c in name):
        raise ValueError(t("태그 '{tag}': 공백·쉼표 없이 64자 이하", tag=tag))
    return name


def clean_all(tags) -> list[str]:
    return list(dict.fromkeys(clean(x) for x in tags or ()))


MAX_AUTO = 5  # 자동으로 뽑는 태그 수 상한 (손으로 준 태그는 세지 않고 버리지 않음)
TOPIC_WORDS = 2  # 브랜치 이름에서 주제로 쓸 앞 낱말 수
TOPIC_MAX = 24
BRANCH_KINDS = {"feat": "feat", "feature": "feat", "fix": "fix", "bugfix": "fix", "hotfix": "hotfix", "docs": "docs",
                "chore": "chore", "refactor": "refactor", "perf": "perf", "test": "test", "ci": "ci",
                "build": "build", "release": "release", "review": "review"}
_PR = re.compile(r"(?i)(?:/pull/|\bPR[ #-]?#?)(\d{1,6})\b")
_GH_REPO = re.compile(r"(?i)github\.com/[\w.-]+/([\w.-]+?)(?:\.git)?(?=[/\s#?]|$)")


def _keep(names, cap: int = MAX_AUTO) -> list[str]:
    """자동으로 뽑은 이름: 태그로 못 쓰는 건 조용히 버리고 중복 없이 cap 개까지."""
    out: list[str] = []
    for n in names:
        try:
            name = clean(n or "")
        except ValueError:
            continue
        if name not in out:
            out.append(name)
    return out[:cap]


def _repos(conn) -> list[str]:
    return [r[0] for r in conn.execute("SELECT DISTINCT repo FROM worktree WHERE removed_at IS NULL AND repo <> ''")]


def for_branch(repo: str | None, branch: str | None, ticket_key: str | None = None) -> list[str]:
    """worktree 작업 단위의 자동 태그: 레포 이름, 브랜치 종류(feat·fix…), 브랜치 주제 앞 두 낱말.
    feat/auto-tagging → stoner feat auto-tagging · APP-12-login-page → login-page (티켓 키는 작업 이름이라 뺌)."""
    names = [repo]
    if branch:
        parts = [p for p in branch.lower().split("/") if p]
        kind = next((BRANCH_KINDS[p] for p in parts[:-1] if p in BRANCH_KINDS), None)
        words = [w for w in re.split(r"[-_.]+", parts[-1] if parts else "") if w]
        if ticket_key:
            key = ticket_key.lower().split("-")
            if words[:len(key)] == key:
                words = words[len(key):]
        if not kind and len(words) > 1 and words[0] in BRANCH_KINDS:  # fix-login → fix · login
            kind, words = BRANCH_KINDS[words[0]], words[1:]
        names.append(kind)
        topic = "-".join(words[:TOPIC_WORDS])[:TOPIC_MAX].strip("-")
        if topic and not topic.isdigit() and topic != (repo or "").lower():
            names.append(topic)
    return _keep(names)


PR_TAGS = 3  # 작업 단위에 붙일 PR 번호 태그 수 (번호 큰 것부터)


def for_prs(numbers) -> list[str]:
    return [f"pr-{n}" for n in sorted({int(n) for n in numbers if n}, reverse=True)[:PR_TAGS]]


def for_message(conn, to_type: str, to_value: str | None, ticket_key: str | None, subject: str | None,
                body: str | None, refs=()) -> list[str]:
    """handoff 의 자동 태그: 받는 worktree·티켓의 레포, 글·refs 에 나온 레포 이름(github URL·알려진 레포 이름)과
    PR 번호(pr-28), 티켓 키. 주제 태그(arb·report 등)는 dispatcher 가 --tag 로 줌."""
    names: list[str] = []
    if to_type == "worktree" and to_value:
        names += [r[0] for r in conn.execute("SELECT repo FROM worktree WHERE path = ?", (to_value,))]
    if ticket_key:
        names += [r[0] for r in conn.execute(
            "SELECT DISTINCT repo FROM worktree WHERE work_unit_id = ? AND removed_at IS NULL", (ticket_key,))]
    text = "\n".join([subject or "", *map(str, refs or ()), body or ""])
    names += [m.group(1) for m in _GH_REPO.finditer(text)]
    for repo in _repos(conn):
        if len(repo) >= 3 and re.search(rf"(?i)(?<![\w.-]){re.escape(repo)}(?![\w-])", text):
            names.append(repo)
    names += [f"pr-{m.group(1)}" for m in _PR.finditer(text)]
    if ticket_key:
        names.append(ticket_key)
    return _keep(names)


def merge(manual, auto) -> list[str]:
    """손으로 준 태그를 앞에 두고 (잘못된 이름이면 ValueError) 자동 태그를 뒤에 붙임. 손으로 준 건 버리지 않음."""
    names = clean_all(manual)
    return names + [n for n in auto if n not in names]


def add_auto(conn, unit: str, names, now: float, source: str) -> None:
    """자동 태그: 없을 때만 붙임. 뗀 태그(removed_at)는 다시 붙이지 않고 손으로 붙인 태그의 source 도 안 바꿈.
    commit 은 부르는 쪽이 함 (sync·send 의 트랜잭션 안)."""
    conn.executemany("INSERT OR IGNORE INTO work_tag (work_unit_id, tag, source, created_at) VALUES (?, ?, ?, ?)",
                     [(unit, n, source, now) for n in names if n != unit.lower()])  # 티켓 키 태그를 그 티켓 작업에는 안 붙임


def unit_for(conn, ticket: str | None, cwd: str | None) -> str:
    if ticket:
        return ticket
    from stoner import memo
    unit, _ = memo._unit_for(conn, cwd)
    if not unit:
        raise ValueError(t("태그를 붙일 작업 없음 — --ticket 을 주거나 worktree 안에서 실행"))
    return unit


def add(conn, unit: str, tags, now: float | None = None, source: str | None = None) -> list[str]:
    names = clean_all(tags)
    now = now or time.time()
    with conn:
        conn.executemany(
            "INSERT INTO work_tag (work_unit_id, tag, source, created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (work_unit_id, tag) DO UPDATE SET removed_at = NULL, source = excluded.source",
            [(unit, n, source, now) for n in names])
    return names


def remove(conn, unit: str, tags, now: float | None = None) -> list[str]:
    names = clean_all(tags)
    now = now or time.time()
    with conn:
        conn.executemany(
            "INSERT INTO work_tag (work_unit_id, tag, source, created_at, removed_at) VALUES (?, ?, NULL, ?, ?) "
            "ON CONFLICT (work_unit_id, tag) DO UPDATE SET removed_at = excluded.removed_at",
            [(unit, n, now, now) for n in names])
    return names


def settle(conn) -> None:
    """handoff 태그 → 받은 세션이 그 뒤 작업한 작업 단위. 티켓 없던 작업의 태그 → 같은 worktree 의 지금 작업 단위."""
    rows = conn.execute(
        "SELECT m.id, m.tags, m.created_at, r.session_id FROM message m JOIN ("
        "SELECT message_id, session_id FROM delivery UNION SELECT id, to_value FROM message WHERE to_type = 'session'"
        ") r ON r.message_id = m.id WHERE m.kind = 'handoff' AND m.tags IS NOT NULL").fetchall()
    with conn:
        for mid, raw, created, sid in rows:
            for name in json.loads(raw):
                conn.execute(
                    "INSERT OR IGNORE INTO work_tag (work_unit_id, tag, source, created_at) "
                    "SELECT DISTINCT w.work_unit_id, :tag, :src, :at FROM session_worktree sw "
                    "JOIN worktree w ON w.path = sw.worktree_path "
                    "WHERE sw.session_id = :sid AND sw.worked_at >= :at AND w.is_base = 0 "
                    "AND lower(w.work_unit_id) <> :tag "  # 티켓 키 태그를 그 티켓 작업에는 안 붙임
                    # 같은 세션이 다음 handoff 를 받은 뒤에 처음 손댄 worktree 는 그 다음 일 → 이 메시지 태그는 안 붙임
                    "AND sw.first_seen_at < COALESCE((SELECT MIN(n.created_at) FROM message n WHERE n.kind = 'handoff' "
                    "AND n.to_type = 'session' AND n.to_value = sw.session_id AND n.created_at > :at), 1e18)",
                    {"tag": name, "src": f"msg:{mid}", "at": created, "sid": sid})
        conn.execute(
            "INSERT OR IGNORE INTO work_tag (work_unit_id, tag, source, created_at, removed_at) "
            "SELECT w.work_unit_id, g.tag, g.work_unit_id, g.created_at, g.removed_at FROM work_tag g "
            "JOIN worktree w ON g.work_unit_id = 'untracked:' || w.path WHERE w.work_unit_id <> g.work_unit_id")


def by_unit(conn) -> dict[str, list[str]]:
    settle(conn)
    out: dict[str, list[str]] = {}
    # 티켓 작업이 된 worktree 의 옛 untracked 작업은 settle 이 태그를 옮겼으니 뺌 (목록에 두 번 나오지 않게)
    for unit, name in conn.execute(
            "SELECT g.work_unit_id, g.tag FROM work_tag g WHERE g.removed_at IS NULL AND NOT EXISTS ("
            "SELECT 1 FROM worktree w WHERE 'untracked:' || w.path = g.work_unit_id AND w.work_unit_id <> g.work_unit_id) "
            "ORDER BY g.tag"):
        out.setdefault(unit, []).append(name)
    return out


def label(names) -> str:
    return " ".join(f"#{n}" for n in names or ())


def listing(conn, root: str) -> str:
    """태그마다 붙은 작업 수와 작업 이름"""
    units: dict[str, list[str]] = {}
    for unit, names in by_unit(conn).items():
        for n in names:
            units.setdefault(n, []).append(unit.removeprefix("untracked:").removeprefix(root.rstrip("/") + "/"))
    return "\n".join(f"#{n}  {len(us)}  {', '.join(sorted(us))}" for n, us in sorted(units.items()))
