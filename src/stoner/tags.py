"""작업 태그: 작업 단위(work_unit)에 붙이는 이름표. 작업 하나에 여러 개, 티켓 없는 작업(untracked:<경로>)에도 붙음.

붙이는 경로: `stoner tag add`·MCP tag 도구(바로), `send --tag`(handoff 만). handoff 태그는 메시지에 남겨 두었다가
받은 세션이 그 메시지 뒤에 실제로 작업한 worktree(worked_at, 기준 checkout 제외)의 작업 단위에 붙임 — 넘길 때는
받는 쪽이 어느 티켓·worktree 에서 일할지 모르기 때문. 읽을 때마다(by_unit) settle 로 맞춤.
뗀 태그는 지우지 않고 removed_at 만 남겨서 settle 이 handoff 태그를 다시 붙이지 않게 함."""
import json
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
                    "SELECT DISTINCT w.work_unit_id, ?, ?, ? FROM session_worktree sw "
                    "JOIN worktree w ON w.path = sw.worktree_path "
                    "WHERE sw.session_id = ? AND sw.worked_at >= ? AND w.is_base = 0",
                    (name, f"msg:{mid}", created, sid, created))
        conn.execute(
            "INSERT OR IGNORE INTO work_tag (work_unit_id, tag, source, created_at, removed_at) "
            "SELECT w.work_unit_id, g.tag, g.work_unit_id, g.created_at, g.removed_at FROM work_tag g "
            "JOIN worktree w ON g.work_unit_id = 'untracked:' || w.path WHERE w.work_unit_id <> g.work_unit_id")


def by_unit(conn) -> dict[str, list[str]]:
    settle(conn)
    out: dict[str, list[str]] = {}
    for unit, name in conn.execute("SELECT work_unit_id, tag FROM work_tag WHERE removed_at IS NULL ORDER BY tag"):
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
