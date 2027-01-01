"""작업 태그: 작업 단위(work_unit)에 붙이는 이름표. 작업 하나에 여러 개, 티켓 없는 작업(untracked:<경로>)에도 붙음.

붙이는 경로: `stoner tag add`·MCP tag 도구(바로), `send --tag`(handoff 만). handoff 태그는 메시지에 남겨 두었다가
받은 세션이 그 메시지 뒤에 실제로 작업한 worktree(worked_at, 기준 checkout 제외)의 작업 단위에 붙임 — 넘길 때는
받는 쪽이 어느 티켓·worktree 에서 일할지 모르기 때문. 읽을 때마다(by_unit) settle 로 맞춤.
뗀 태그는 지우지 않고 removed_at 만 남겨서 settle 이 handoff 태그를 다시 붙이지 않게 함.

자동 태그 (아무도 --tag 를 안 줘도 붙음): sync 가 worktree 작업 단위에 레포·브랜치 종류·주제(for_branch),
handoff 는 받는 곳·글·refs 에서 레포·PR 번호·티켓 키(for_message)를 뽑아 손으로 준 태그 뒤에 합침(merge).

정의된 태그 (tag_def): 손으로 붙이는 주제 태그는 정의된 이름만 (오타로 갈라지지 않게, require_defined). 설명에 범위·그 태그의
규칙을 적음. 맞는 태그가 없으면 dispatcher 가 사용자 사전 수락 없이 한 줄로 만들어 붙이고(`send --tag-new 이름=설명`) 응답에
알림. 잘못 만들었으면 rename·merge·retire 로 되돌림 (합친 옛 이름은 별칭으로 남아 settle·검사에서 새 이름으로 바뀜).
정의는 dispatcher·터미널만 (작업 세션은 정의된 태그를 고르기만). 자동 태그 이름(레포·브랜치 종류·pr-N·티켓 키)은 정의 없이 씀.

할 일 태그 (task_tag): 할 일표 줄(요청 하나)에 붙는 손 태그 → worktree 없이 끝난 일도 태그를 가짐. send --tag 가 그 handoff 의
할 일 줄에 같이 붙이고, settle 이 할 일 태그도 받은 세션이 만진 작업으로 전파 (더하기만, 떼기는 전파 안 함).
stoner 는 저장·검증·표시만 하고 어떤 태그를 고를지는 dispatcher 가 판단 (할 일표 'LLM 판단 없음' 원칙)."""
import bisect
import difflib
import json
import re
import time

from stoner import i18n, store

t = i18n.translator({
    "빈 태그": "empty tag",
    "태그 '{tag}': 공백·쉼표 없이 64자 이하": "tag '{tag}': no spaces or commas, at most 64 characters",
    "태그를 붙일 작업 없음 — --ticket 을 주거나 worktree 안에서 실행": (
        "no work to tag — pass --ticket or run inside a worktree"),
    "정의 안 된 태그: {names}": "undefined tags: {names}",
    "그만 쓰는 태그: {names}": "retired tags: {names}",
    "합쳐진 태그: {names}": "merged tags: {names}",
    " (비슷한 태그: {similar})": " (similar: {similar})",
    "맞는 태그가 없으면 dispatcher 가 만들어 붙임: send --tag-new '이름=설명' 또는 stoner tag def 이름 설명": (
        "if none fits, the dispatcher creates one: send --tag-new 'name=description' or stoner tag def name description"),
    "태그 설명 필요 (이름=설명)": "tag description required (name=description)",
    "#{name} 은 자동 태그 이름 (레포·브랜치 종류·pr-N·티켓 키) — 정의 없이 씀": (
        "#{name} is an automatic tag name (repo, branch kind, pr-N, ticket key) — use it without defining"),
    "#{name} 는 이미 정의됨 (설명을 고치려면 --edit)": "#{name} is already defined (use --edit to change the description)",
    "#{name} 는 정의 안 된 태그": "#{name} is not a defined tag",
    "#{name} 는 이미 있는 #{other} 와 거의 같음 — 그 태그를 쓰거나 다른 이름으로": (
        "#{name} is nearly the same as existing #{other} — use that tag or another name"),
    "태그 정의는 터미널이나 dispatcher 만 (작업 세션은 정의된 태그를 고르기만)": (
        "only the terminal or the dispatcher can define tags (work sessions pick defined tags)"),
    "티켓 {key} 없음 (Jira 확인 결과) — 키 확인": "ticket {key} not found in Jira — check the key",
    "할 일 #{id} 없음": "task #{id} not found",
    "(설명 필요)": "(needs a description)",
    "할 일": "tasks",
    "정의됨 · {via} · {when}": "defined · {via} · {when}",
    "정의 안 됨 (자동 태그 또는 정의 전 태그)": "not defined (automatic or legacy tag)",
    "그만 씀": "retired",
    "→ #{name} 로 합침": "→ merged into #{name}",
    "작업": "work",
    "태그 이름 필요": "tag name required",
    "옛 이름과 새 이름 필요": "give the old and the new name",
    "(stoner 가 모르는 티켓 — 키 확인)": "(ticket unknown to stoner — check the key)",
    "설명 고침": "description updated",
    "정의함": "defined",
    "새 태그 #{name} 만듦": "new tag #{name} created",
    "비슷한 기존 {similar}": "similar existing {similar}",
    "취소: stoner tag merge {name} <기존> · rename {name} <새 이름> · retire {name}": (
        "undo: stoner tag merge {name} <existing> · rename {name} <new name> · retire {name}"),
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


def settle(conn, since: float | None = None) -> None:
    """handoff 태그 → 받은 세션이 그 뒤 작업한 작업 단위. 티켓 없던 작업의 태그 → 같은 worktree 의 지금 작업 단위.
    since: 이 시각 뒤에 작업했거나, 이 뒤에 태그가 붙은 할 일을 받은 세션만 봄 (top 이 몇 초마다 부를 때). 새로 붙을 것이 없으면 쓰기 잠금을 잡지 않음."""
    works: dict[str, list[tuple]] = {}
    recent = (
        "(SELECT +session_id AS session_id FROM session_worktree WHERE worked_at >= ?1 "  # +: 없으면 UNION 의 정렬에 맞추려고 표 전체를 훑음
        "UNION SELECT d.session_id FROM task_tag g CROSS JOIN task k ON k.id = g.task_id CROSS JOIN delivery d ON d.message_id = k.handoff_id "
        "WHERE g.created_at >= ?1 "
        "UNION SELECT m.to_value FROM task_tag g CROSS JOIN task k ON k.id = g.task_id CROSS JOIN message m ON m.id = k.handoff_id "
        "WHERE g.created_at >= ?1 AND m.to_type = 'session') c CROSS JOIN session_worktree sw ON sw.session_id = c.session_id")
    for sid, unit, worked, first in conn.execute(
            "SELECT sw.session_id, w.work_unit_id, sw.worked_at, sw.first_seen_at FROM "
            + ("session_worktree sw" if since is None else recent) +
            " JOIN worktree w ON w.path = sw.worktree_path WHERE +sw.worked_at IS NOT NULL AND w.is_base = 0",
            () if since is None else (since,)):
        works.setdefault(sid, []).append((unit, worked, first))
    sids = json.dumps(list(works))
    # A direct recipient can also have a delivery row, so keep the union distinct.
    handoffs = conn.execute(
        "WITH got(id, sid) AS ("
        "SELECT d.message_id, j.value FROM json_each(?1) j CROSS JOIN delivery d ON d.session_id = j.value "
        "UNION SELECT m.id, j.value FROM json_each(?1) j CROSS JOIN message m ON m.to_type || ':' || m.to_value = 'session:' || j.value "
        "WHERE +m.kind = 'handoff') "
        "SELECT h.id, h.tags, (SELECT json_group_array(g.tag) FROM task k JOIN task_tag g ON g.task_id = k.id "
        "WHERE k.handoff_id = h.id AND g.removed_at IS NULL), h.created_at, got.sid, h.to_type, h.to_value "
        "FROM got CROSS JOIN message h ON h.id = got.id WHERE +h.kind = 'handoff' ORDER BY h.id, got.sid", (sids,)).fetchall()
    received: dict[str, list[float]] = {}
    for _, _, _, created, sid, to_type, to_value in handoffs:
        if to_type == "session" and to_value == sid:
            received.setdefault(sid, []).append(created)
    for times in received.values():
        times.sort()
    merged = aliases(conn)
    have = {(unit, tag) for unit, tag in conn.execute(
        "SELECT work_unit_id, tag FROM work_tag WHERE work_unit_id IN (SELECT value FROM json_each(?))",
        (json.dumps(list({unit for done in works.values() for unit, _, _ in done})),))}
    # Apply message tags first, then tags added to the task. The first source is retained.
    rows = [(mid, raw, created, sid) for mid, raw, _, created, sid, _, _ in handoffs if raw is not None]
    rows += [(mid, raw, created, sid) for mid, _, raw, created, sid, _, _ in handoffs if raw != "[]"]
    new = []
    for mid, raw, created, sid in rows:
        times = received.get(sid, [])
        at = bisect.bisect_right(times, created)
        # 같은 세션이 다음 handoff 를 받은 뒤에 처음 손댄 worktree 는 그 다음 일 → 이 메시지 태그는 안 붙임
        until = times[at] if at < len(times) else float("inf")
        units = dict.fromkeys(unit for unit, worked, first in works[sid] if worked >= created and first < until)
        if not units:
            continue
        for name in dict.fromkeys(merged.get(n, n) for n in json.loads(raw)):
            for unit in units:
                if (unit, name) not in have and _ascii_lower(unit) != name:  # 티켓 키 태그를 그 티켓 작업에는 안 붙임
                    have.add((unit, name))
                    new.append((unit, name, f"msg:{mid}", created))
    moved = (
        "SELECT w.work_unit_id, g.tag, g.work_unit_id, g.created_at, g.removed_at FROM worktree w "
        "CROSS JOIN work_tag g ON g.work_unit_id = 'untracked:' || w.path WHERE w.work_unit_id <> g.work_unit_id "
        + ("" if since is None else "AND +w.removed_at IS NULL ") +
        "AND NOT EXISTS (SELECT 1 FROM work_tag o WHERE o.work_unit_id = w.work_unit_id AND o.tag = g.tag)")
    if not new and not conn.execute(moved + " LIMIT 1").fetchone():
        return
    with conn:
        conn.executemany("INSERT OR IGNORE INTO work_tag (work_unit_id, tag, source, created_at) VALUES (?, ?, ?, ?)", new)
        conn.execute("INSERT OR IGNORE INTO work_tag (work_unit_id, tag, source, created_at, removed_at) " + moved)


def _ascii_lower(text: str) -> str:
    """SQLite lower() 와 같음 (영문자만)."""
    return text.lower() if text.isascii() else "".join(c.lower() if c.isascii() else c for c in text)


def by_unit(conn, since: float | None = None, units=None) -> dict[str, list[str]]:
    settle(conn, since)
    return read_by_unit(conn, units)


def read_by_unit(conn, units=None) -> dict[str, list[str]]:
    """작업 단위 → 태그. units: 이 작업들만."""
    out: dict[str, list[str]] = {}
    # 티켓 작업이 된 worktree 의 옛 untracked 작업은 settle 이 태그를 옮겼으니 뺌 (목록에 두 번 나오지 않게)
    for unit, name in conn.execute(
            "SELECT g.work_unit_id, g.tag FROM work_tag g WHERE g.removed_at IS NULL AND NOT EXISTS ("
            "SELECT 1 FROM worktree w WHERE substr(g.work_unit_id, 1, 10) = 'untracked:' "
            "AND w.path = substr(g.work_unit_id, 11) AND w.work_unit_id <> g.work_unit_id) "
            + ("" if units is None else "AND g.work_unit_id IN (SELECT value FROM json_each(?)) ") +
            "ORDER BY g.tag", () if units is None else (json.dumps(list(units)),)):
        out.setdefault(unit, []).append(name)
    return out


def label(names) -> str:
    return " ".join(f"#{n}" for n in names or ())


def listing(conn, root: str) -> str:
    """태그마다 붙은 작업 수와 작업 이름, 할 일 번호, 정의된 태그면 설명 첫 줄 (정의만 하고 안 쓴 태그도)"""
    seed(conn)
    units: dict[str, list[str]] = {}
    for unit, names in by_unit(conn).items():
        for n in names:
            units.setdefault(n, []).append(unit.removeprefix("untracked:").removeprefix(root.rstrip("/") + "/"))
    task_ids: dict[str, list[int]] = {}
    for tid, names in by_task(conn).items():
        for n in names:
            task_ids.setdefault(n, []).append(tid)
    defs = definitions(conn)
    lines = []
    for n in sorted(set(units) | set(task_ids) | set(defs)):
        us = units.get(n, [])
        parts = [f"#{n}", str(len(us))] + ([", ".join(sorted(us))] if us else [])
        if task_ids.get(n):
            parts.append(t("할 일") + " " + " ".join(f"#{i}" for i in sorted(task_ids[n])))
        if n in defs:
            parts.append("— " + (_first_line(defs[n]) or t("(설명 필요)")))
        lines.append("  ".join(parts))
    return "\n".join(lines)


# ---------- 정의된 태그 ----------

SEED_SETTING = "tag_def_seeded"  # 기존 손 태그를 정의 목록에 한 번 옮긴 표시
SIMILAR_MAX = 3
TYPO_RATIO = 0.85  # 이보다 비슷한 이름의 새 태그는 오타로 보고 막음
_TICKET_KEY = re.compile(r"^[a-z][a-z0-9]*-\d+$")


def _first_line(text: str | None) -> str:
    return next((x.strip() for x in (text or "").splitlines() if x.strip()), "")


def is_auto(conn, name: str) -> bool:
    """자동 태그 이름: 레포 이름·브랜치 종류·pr-N·티켓 키 모양. 이런 이름은 정의 없이 붙임."""
    if name in BRANCH_KINDS.values() or re.fullmatch(r"pr-\d+", name) or _TICKET_KEY.match(name):
        return True
    return conn.execute("SELECT 1 FROM worktree WHERE lower(repo) = ? LIMIT 1", (name,)).fetchone() is not None


def seed(conn) -> None:
    """처음 한 번: 지금 쓰는 태그 중 자동 태그가 아닌 것을 설명 없이 정의 목록에 옮김 (정의 검사를 켜도 기존 태그가 안 막히게).
    sync 가 브랜치에서 뽑은 태그(source=branch)는 자동 태그라 뺌. 설명은 `stoner tag` 에 '(설명 필요)' 로 보임."""
    if store.get_setting(conn, SEED_SETTING, ""):
        return
    branch = {r[0] for r in conn.execute("SELECT DISTINCT tag FROM work_tag WHERE source = 'branch'")}
    used = [r[0] for r in conn.execute("SELECT DISTINCT tag FROM work_tag WHERE removed_at IS NULL "
                                       "UNION SELECT DISTINCT tag FROM task_tag WHERE removed_at IS NULL")]
    now = time.time()
    own = not conn.in_transaction  # send 의 트랜잭션 안에서 불리면 commit 은 send 쪽이 함
    conn.executemany(
        "INSERT OR IGNORE INTO tag_def (name, description, decided_via, created_at, updated_at) "
        "VALUES (?, '', 'seed', ?, ?)",
        [(n, now, now) for n in used if n not in branch and not is_auto(conn, n)])
    store.set_setting(conn, SEED_SETTING, str(now))
    if own:
        conn.commit()


def definitions(conn, retired: bool = False) -> dict[str, str]:
    """정의된 태그 → 설명. retired=True 면 그만 쓰는 태그만 (합친 옛 이름 제외)."""
    cond = "retired_at IS NOT NULL AND merged_into IS NULL" if retired else "retired_at IS NULL"
    return dict(conn.execute(f"SELECT name, description FROM tag_def WHERE {cond} ORDER BY name"))


def aliases(conn) -> dict[str, str]:
    """합친 옛 이름 → 지금 이름 (rename·merge 가 이어지면 끝까지 따라감)"""
    raw = dict(conn.execute("SELECT name, merged_into FROM tag_def WHERE merged_into IS NOT NULL"))
    out = {}
    for old in raw:
        new, seen = raw[old], {old}
        while new in raw and new not in seen:
            seen.add(new)
            new = raw[new]
        out[old] = new
    return out


def similar(conn, name: str) -> list[str]:
    """비슷한 정의된 태그: 이름이 비슷하거나(difflib) 하이픈으로 나눈 낱말(3자 이상)이 겹침. LLM 판단 없음."""
    defs = [n for n in definitions(conn) if n != name]
    out = difflib.get_close_matches(name, defs, n=SIMILAR_MAX, cutoff=0.6)
    words = {w for w in name.split("-") if len(w) >= 3}
    out += [n for n in defs if words & {w for w in n.split("-") if len(w) >= 3}]
    return list(dict.fromkeys(out))[:SIMILAR_MAX]


def require_defined(conn, names) -> None:
    """손으로 준 태그가 모두 정의된 태그(또는 자동 태그 이름)인지. 아니면 ValueError (비슷한 태그·만드는 방법 안내)."""
    if not names:
        return
    seed(conn)
    defs, retired, merged = definitions(conn), definitions(conn, retired=True), aliases(conn)
    missing = [n for n in names if n not in defs and not is_auto(conn, n)]
    if not missing:
        return
    lines = []
    if gone := [n for n in missing if n in merged]:
        lines.append(t("합쳐진 태그: {names}", names=", ".join(f"#{n} → #{merged[n]}" for n in gone)))
    if old := [n for n in missing if n in retired]:
        lines.append(t("그만 쓰는 태그: {names}", names=label(old)))
    if new := [n for n in missing if n not in retired and n not in merged]:
        hints = sorted({s for n in new for s in similar(conn, n)})
        lines.append(t("정의 안 된 태그: {names}", names=label(new))
                     + (t(" (비슷한 태그: {similar})", similar=label(hints)) if hints else ""))
        lines.append(t("맞는 태그가 없으면 dispatcher 가 만들어 붙임: send --tag-new '이름=설명' 또는 stoner tag def 이름 설명"))
    raise ValueError("\n".join(lines))


def may_define(conn, caller: str | None) -> None:
    """정의·고치기는 터미널(세션 아님)이나 dispatcher 만."""
    if caller is None:
        return
    from stoner import tasks
    if not tasks._is_dispatcher(conn, caller):
        raise ValueError(t("태그 정의는 터미널이나 dispatcher 만 (작업 세션은 정의된 태그를 고르기만)"))


def parse_new(spec: str) -> tuple[str, str]:
    """send --tag-new '이름=설명' → (이름, 설명)"""
    name, _, desc = (spec or "").partition("=")
    if not desc.strip():
        raise ValueError(t("태그 설명 필요 (이름=설명)"))
    return clean(name), desc.strip()


def check_new(conn, name: str, description: str | None) -> str:
    """새로 만들 태그 검사: 설명 필수, 자동 태그 이름·이미 있는 이름·기존 태그와 거의 같은 이름(오타)이면 ValueError."""
    name = clean(name)
    if not (description or "").strip():
        raise ValueError(t("태그 설명 필요 (이름=설명)"))
    if is_auto(conn, name):
        raise ValueError(t("#{name} 은 자동 태그 이름 (레포·브랜치 종류·pr-N·티켓 키) — 정의 없이 씀", name=name))
    if conn.execute("SELECT 1 FROM tag_def WHERE name = ? AND retired_at IS NULL", (name,)).fetchone():
        raise ValueError(t("#{name} 는 이미 정의됨 (설명을 고치려면 --edit)", name=name))
    close = difflib.get_close_matches(name, list(definitions(conn)), n=1, cutoff=TYPO_RATIO)
    if close:
        raise ValueError(t("#{name} 는 이미 있는 #{other} 와 거의 같음 — 그 태그를 쓰거나 다른 이름으로", name=name, other=close[0]))
    return name


def define(conn, name: str, description: str, now: float, *, by: str | None = None, edit: bool = False) -> str:
    """태그 정의 (그만 쓰던 태그면 다시 씀). edit 이면 이미 있는 태그의 설명만 고침. commit 은 부르는 쪽.
    decided_via: dispatcher (by 가 세션) · terminal."""
    if edit:
        name = clean(name)
        if not (description or "").strip():
            raise ValueError(t("태그 설명 필요 (이름=설명)"))
        if not conn.execute("UPDATE tag_def SET description = ?, updated_at = ? WHERE name = ? AND merged_into IS NULL",
                            (description.strip(), now, name)).rowcount:
            raise ValueError(t("#{name} 는 정의 안 된 태그", name=name))
        return name
    name = check_new(conn, name, description)
    conn.execute(
        "INSERT INTO tag_def (name, description, created_by, decided_via, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (name) DO UPDATE SET description = excluded.description, created_by = excluded.created_by, "
        "decided_via = excluded.decided_via, updated_at = excluded.updated_at, retired_at = NULL, merged_into = NULL",
        (name, description.strip(), by, "dispatcher" if by else "terminal", now, now))
    return name


def new_notice(conn, name: str) -> str:
    """새로 만든 태그 알림 한 줄 (dispatcher 가 사용자 응답에 그대로 붙임)"""
    hints = similar(conn, name)
    return (t("새 태그 #{name} 만듦", name=name) + (" (" + t("비슷한 기존 {similar}", similar=label(hints)) + ")" if hints else "")
            + " · " + t("취소: stoner tag merge {name} <기존> · rename {name} <새 이름> · retire {name}", name=name))


def retire(conn, name: str, now: float) -> str:
    name = clean(name)
    from stoner import goals
    goals.before_retire(conn, name)  # 열린 목표의 태그는 목표를 닫은 뒤에
    if not conn.execute("UPDATE tag_def SET retired_at = ? WHERE name = ? AND retired_at IS NULL", (now, name)).rowcount:
        raise ValueError(t("#{name} 는 정의 안 된 태그", name=name))
    return name


def merge_tag(conn, old: str, new: str, now: float) -> tuple[str, str]:
    """old 를 정의된 태그 new 로 합침: 붙은 작업·할 일 태그를 new 로 옮기고 old 는 별칭(merged_into)으로 남김.
    handoff 메시지에 남은 old 는 settle 이 new 로 바꿔 붙임. commit 은 부르는 쪽."""
    old, new = clean(old), clean(new)
    if new not in definitions(conn):
        raise ValueError(t("#{name} 는 정의 안 된 태그", name=new))
    if old == new or not conn.execute("SELECT 1 FROM tag_def WHERE name = ? AND merged_into IS NULL", (old,)).fetchone():
        raise ValueError(t("#{name} 는 정의 안 된 태그", name=old))
    from stoner import goals
    goals.before_merge(conn, old, new)  # 둘 다 목표면 거부
    for table, key in (("work_tag", "work_unit_id"), ("task_tag", "task_id")):
        conn.execute(f"INSERT OR IGNORE INTO {table} ({key}, tag, source, created_at, removed_at) "
                     f"SELECT {key}, ?, source, created_at, removed_at FROM {table} WHERE tag = ?", (new, old))
        conn.execute(f"DELETE FROM {table} WHERE tag = ?", (old,))
    conn.execute("UPDATE tag_def SET merged_into = ?, retired_at = COALESCE(retired_at, ?), updated_at = ? WHERE name = ?",
                 (new, now, now, old))
    conn.execute("UPDATE tag_def SET merged_into = ? WHERE merged_into = ?", (new, old))
    goals.after_merge(conn, old, new)  # old 만 목표였으면 목표가 새 이름을 따라감
    return old, new


def rename_tag(conn, old: str, new: str, now: float, by: str | None = None) -> tuple[str, str]:
    """이름 바꾸기 = 같은 설명으로 new 를 만들고 old 를 합침."""
    old = clean(old)
    row = conn.execute("SELECT description FROM tag_def WHERE name = ? AND merged_into IS NULL", (old,)).fetchone()
    if not row:
        raise ValueError(t("#{name} 는 정의 안 된 태그", name=old))
    name = clean(new)
    if is_auto(conn, name):
        raise ValueError(t("#{name} 은 자동 태그 이름 (레포·브랜치 종류·pr-N·티켓 키) — 정의 없이 씀", name=name))
    if conn.execute("SELECT 1 FROM tag_def WHERE name = ? AND retired_at IS NULL", (name,)).fetchone():
        raise ValueError(t("#{name} 는 이미 정의됨 (설명을 고치려면 --edit)", name=name))
    conn.execute(
        "INSERT INTO tag_def (name, description, created_by, decided_via, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (name) DO UPDATE SET description = excluded.description, updated_at = excluded.updated_at, "
        "retired_at = NULL, merged_into = NULL", (name, row[0], by, "dispatcher" if by else "terminal", now, now))
    return merge_tag(conn, old, name, now)


def show(conn, name: str, root: str, now: float, *, task_states: dict | None = None) -> str:
    """태그 하나: 정의 상태·설명 전체, 붙은 할 일, 붙은 작업."""
    from stoner import report
    if task_states is None:
        seed(conn)
    name = clean(name)
    row = conn.execute("SELECT description, decided_via, created_at, retired_at, merged_into FROM tag_def WHERE name = ?",
                       (name,)).fetchone()
    if row and row[4]:
        return f"#{name}  " + t("→ #{name} 로 합침", name=aliases(conn).get(name, row[4]))
    if row:
        head = t("정의됨 · {via} · {when}", via=row[1] or "-", when=report.ago(row[2], now))
        if row[3]:
            head += " · " + t("그만 씀")
        out = [f"#{name}  {head}", row[0] or t("(설명 필요)")]
    else:
        out = [f"#{name}  {t('정의 안 됨 (자동 태그 또는 정의 전 태그)')}"]
    tasks_ = conn.execute("SELECT k.id, k.title, k.state FROM task_tag g JOIN task k ON k.id = g.task_id "
                          "WHERE g.tag = ? AND g.removed_at IS NULL ORDER BY k.id", (name,)).fetchall()
    if tasks_:
        out.append(t("할 일") + ": " + " · ".join(f"#{i} {title} ({(task_states or {}).get(i, state)})" for i, title, state in tasks_))
    units = sorted(u.removeprefix("untracked:").removeprefix(root.rstrip("/") + "/")
                   for u, names in (read_by_unit(conn) if task_states is not None else by_unit(conn)).items() if name in names)
    if units:
        out.append(t("작업") + ": " + ", ".join(units))
    return "\n".join(out)


# ---------- 할 일 태그 ----------

def add_task(conn, task_id: int, names, now: float, source: str | None) -> None:
    """할 일 줄에 태그 (이름 검사는 부르는 쪽). 뗀 태그도 다시 붙음. commit 은 부르는 쪽."""
    conn.executemany(
        "INSERT INTO task_tag (task_id, tag, source, created_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (task_id, tag) DO UPDATE SET removed_at = NULL",
        [(task_id, n, source, now) for n in names])


def remove_task(conn, task_id: int, names, now: float) -> None:
    conn.executemany("UPDATE task_tag SET removed_at = ? WHERE task_id = ? AND tag = ?",
                     [(now, task_id, name) for name in names])


def task_tags(conn, task_id: int) -> list[str]:
    return [name for (name,) in conn.execute(
        "SELECT tag FROM task_tag WHERE task_id = ? AND removed_at IS NULL ORDER BY tag", (task_id,),
    )]


def task_id_for(conn, ref: str) -> int:
    from stoner import tasks
    task = tasks.get(conn, ref)
    if not task:
        raise ValueError(t("할 일 #{id} 없음", id=str(ref).strip().lstrip("#")))
    return task.id


def tag_task(conn, ref: str, tags, now: float, source: str | None, remove: bool = False) -> tuple[int, list[str]]:
    """`tag add|rm --task`: 할 일 줄에 붙이거나 뗌 (붙일 때는 정의된 태그만)."""
    names = clean_all(tags)
    task_id = task_id_for(conn, ref)
    if not remove:
        require_defined(conn, names)
    with conn:
        if remove:
            remove_task(conn, task_id, names, now)
        else:
            add_task(conn, task_id, names, now, source)
    return task_id, names


def by_task(conn, ids=None) -> dict[int, list[str]]:
    """할 일 번호 → 태그. ids: 이 할 일들만 (끝난 할 일까지 다 읽지 않게)."""
    out: dict[int, list[str]] = {}
    only = "" if ids is None else "AND task_id IN (SELECT value FROM json_each(?)) "
    for tid, name in conn.execute(f"SELECT task_id, tag FROM task_tag WHERE removed_at IS NULL {only}ORDER BY tag",
                                  () if ids is None else (json.dumps(list(ids)),)):
        out.setdefault(tid, []).append(name)
    return out


# ---------- 티켓 확인 ----------

def check_ticket(conn, key: str, now: float, lookup: bool = False) -> str | None:
    """태그를 붙일 티켓 확인. 아는 티켓이면 제목('' 일 수 있음), Jira 에 없다고 확인된 키면 ValueError,
    모르면 None. lookup: 모르는 키를 Jira 에 한 번 물어봄 (tag add --ticket 처럼 사람이 키를 직접 준 경우)."""
    for attempt in (0, 1):
        row = conn.execute("SELECT title FROM work_unit WHERE id = ?", (key,)).fetchone()
        if row:
            return row[0] or ""
        chk = conn.execute("SELECT found FROM ticket_check WHERE key = ?", (key,)).fetchone()
        if chk and not chk[0]:
            raise ValueError(t("티켓 {key} 없음 (Jira 확인 결과) — 키 확인", key=key))
        if chk or attempt or not lookup or not re.fullmatch(r"[A-Z][A-Z0-9]*-\d+", key):
            return "" if chk else None
        from stoner import tickets
        tickets.verify(conn, {key}, now)
    return None


# ---------- 명령 (CLI `stoner tag`·MCP tag 도구 공통) ----------

def command(conn, action: str, words, now: float, *, caller: str | None, root: str, cwd: str | None,
            ticket: str | None = None, task_refs=(), edit: bool = False, via: str = "cli") -> str:
    """words: add·rm 은 태그 이름들, def 는 [이름, 설명…], show·retire 는 [이름], rename·merge 는 [옛 이름, 새 이름].
    잘못된 입력은 ValueError."""
    words = [w for w in words or () if w]
    if not words:
        raise ValueError(t("태그 이름 필요"))
    if action in ("add", "rm", "remove"):
        drop = action != "add"
        if task_refs:
            out = []
            for ref in task_refs:
                tid, names = tag_task(conn, ref, words, now, via, remove=drop)
                out.append(f"#{tid}  {'-' if drop else '+'} {label(names)}")
            return "\n".join(out)
        unit = unit_for(conn, ticket, cwd)
        if drop:
            return f"{unit.removeprefix('untracked:')}  - {label(remove(conn, unit, words, now))}"
        names = clean_all(words)
        require_defined(conn, names)
        title = check_ticket(conn, ticket, now, lookup=True) if ticket else ""
        names = add(conn, unit, names, now, source=via)
        head = unit.removeprefix("untracked:") + (f" {title}" if title else "")
        note = "  " + t("(stoner 가 모르는 티켓 — 키 확인)") if title is None else ""
        return f"{head}  + {label(names)}{note}"
    if action == "show":
        return show(conn, words[0], root, now)
    may_define(conn, caller)
    with conn:
        if action in ("def", "define"):
            name = define(conn, words[0], " ".join(words[1:]), now, by=caller, edit=edit)
            return f"#{name}  " + t("설명 고침") if edit else new_notice(conn, name)
        if action == "retire":
            return f"#{retire(conn, words[0], now)}  " + t("그만 씀")
        if action in ("rename", "merge"):
            if len(words) < 2:
                raise ValueError(t("옛 이름과 새 이름 필요"))
            old, new = (rename_tag(conn, words[0], words[1], now, by=caller) if action == "rename"
                        else merge_tag(conn, words[0], words[1], now))
            return f"#{old}  " + t("→ #{name} 로 합침", name=new)
    raise ValueError(action)
