"""커밋 메시지의 티켓 키 판단. report 가 Jira 를 부르지 않도록, 확인은 sync·import 때 하고 결과를 DB 에 저장함.

- 확인된 티켓: work_unit 에 행으로 추가 (worktree 를 지웠거나 브랜치에 키를 안 쓰는 티켓도 제목·상태·에픽을 앎)
- 없는 키(UTF-8·DOC-006 같은 글자): ticket_check 에 found=0 으로 남겨 다시 묻지 않음 (RECHECK_DAYS 뒤 다시 확인)
- 조회 실패: 아무것도 저장하지 않고 다음 sync 때 다시 물음
Jira 를 쓰지 않는 환경(twg 없음)에서는 위치 규칙: [DP-1]·(DP-1)·맨 앞 DP-1: 처럼 티켓 표기 자리의 키만 인정."""
import re
import shutil
import time

from stoner import external
from stoner.proc import run

KEY_RE = re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b")
# [DP-1] · [DP-1_DEV] · (DP-1) · 맨 앞 'DP-1 ' 'DP-1:' · 브랜치 이름의 '/DP-1'
POSITION_RE = re.compile(r"[\[(]([A-Z][A-Z0-9]+-\d+)(?:_[A-Z]+)?[\])]|^([A-Z][A-Z0-9]+-\d+)\b|/([A-Z][A-Z0-9]+-\d+)\b")
RECHECK_DAYS = 7


class Judge:
    """report 한 번 동안 쓰는 판단기. DB 를 한 번만 읽음."""

    def __init__(self, conn):
        self.known = {r[0] for r in conn.execute("SELECT ticket_key FROM work_unit WHERE ticket_key IS NOT NULL")}
        self.rejected = {r[0] for r in conn.execute("SELECT key FROM ticket_check WHERE found = 0")}
        self.jira = shutil.which("twg") is not None

    def keys(self, text: str) -> list[str]:
        """text 안의 티켓 키 (앞에서부터). DB 에 있는 티켓만, Jira 를 안 쓰면 티켓 표기 자리의 키만."""
        found = [k for k in KEY_RE.findall(text) if k in self.known]
        if found or self.jira:
            return found  # Jira 를 쓰면 아직 확인 안 한 키는 다음 sync 가 확인할 때까지 기다림
        return [k for m in POSITION_RE.finditer(text) for k in m.groups() if k and k not in self.rejected]


def commit_keys(conn, since: float) -> set[str]:
    """레포마다 since 이후 내 커밋 메시지와 로컬 브랜치 이름에 나온 키 후보."""
    found: set[str] = set()
    paths: dict[str, str] = {}
    for repo, path in conn.execute("SELECT repo, path FROM worktree WHERE removed_at IS NULL"):
        paths.setdefault(repo, path)
    for path in paths.values():
        email = (run(["git", "-C", path, "config", "user.email"]) or "").strip()
        if not email:
            continue
        log = run(["git", "-C", path, "log", "--all", "--no-merges", f"--author={email}", f"--since=@{int(since)}",
                   "--format=%s"]) or ""
        branches = run(["git", "-C", path, "for-each-ref", "--format=%(refname:short)", "refs/heads"]) or ""
        found.update(KEY_RE.findall(log + "\n" + branches))
    return found


def verify(conn, keys: set[str], now: float) -> dict[str, int]:
    """처음 보는 키를 Jira 에 확인해서 저장. 조회 실패면 아무것도 저장하지 않음 (다음에 다시)."""
    known = {r[0] for r in conn.execute("SELECT ticket_key FROM work_unit WHERE ticket_key IS NOT NULL")}
    recent = {r[0] for r in conn.execute("SELECT key FROM ticket_check WHERE checked_at >= ?",
                                         (now - RECHECK_DAYS * 86400,))}
    todo = sorted(keys - known - recent)
    # worktree 없이 커밋으로만 아는 티켓은 sync 의 Jira 조회 대상이 아니라서, 하루 지난 미완료 티켓은 여기서 같이 갱신
    stale = [r[0] for r in conn.execute(
        "SELECT id FROM work_unit u WHERE origin = 'ticket' AND COALESCE(jira_category, '') != 'done' AND updated_at < ? "
        "AND NOT EXISTS (SELECT 1 FROM worktree w WHERE w.work_unit_id = u.id AND w.removed_at IS NULL)",
        (now - 86400,))]
    if not (todo or stale) or not shutil.which("twg"):
        return {}
    found = external.fetch_tickets(todo + stale)
    if found is None:
        return {}
    for key in stale:
        t = found.get(key)
        if t:
            conn.execute("UPDATE work_unit SET title = ?, jira_status = ?, jira_category = ?, parent_key = ?, "
                         "parent_type = ?, parent_title = ?, updated_at = ? WHERE id = ?",
                         (t.summary, t.status, t.category, t.parent_key, t.parent_type, t.parent_title, now, key))
    for key in todo:
        t = found.get(key)
        conn.execute("INSERT INTO ticket_check (key, found, checked_at) VALUES (?, ?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET found = excluded.found, checked_at = excluded.checked_at",
                     (key, 1 if t else 0, now))
        if t:
            conn.execute(
                "INSERT OR IGNORE INTO work_unit (id, ticket_key, title, jira_status, jira_category, parent_key, "
                "parent_type, parent_title, origin, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ticket', ?, ?)",
                (key, key, t.summary, t.status, t.category, t.parent_key, t.parent_type, t.parent_title, now, now))
    return {"tickets_found": sum(1 for k in todo if k in found), "keys_rejected": sum(1 for k in todo if k not in found)}


DESC_TTL = 86400  # 설명은 하루에 한 번만 다시 가져옴
DEV_BASES = {"dev", "develop"}


def description_targets(conn, now: float, days: int = 30) -> list[str]:
    """설명을 읽어 둘 티켓: 최근 PR 이 dev 나 운영으로 머지됐거나 머지를 기다림 (report 가 무엇을 했는지 쓸 때 씀)."""
    from stoner import prod
    rules = prod.rules(conn)
    keys = set()
    for uid, repo, base, title, state in conn.execute(
            "SELECT p.work_unit_id, p.repo, p.base, p.title, p.state FROM pull_request p JOIN work_unit u "
            "ON u.id = p.work_unit_id WHERE u.ticket_key IS NOT NULL AND p.state IN ('MERGED', 'OPEN') "
            "AND p.updated_at >= ? AND (u.description_at IS NULL OR u.description_at < ?)",
            (now - days * 86400, now - DESC_TTL)):
        if base in DEV_BASES or prod.is_prod(rules.get(repo), base, title):
            keys.add(uid)
    return sorted(keys)


def refresh_descriptions(conn, now: float | None = None) -> dict[str, int]:
    now = now or time.time()
    keys = description_targets(conn, now)
    if not keys or not shutil.which("twg"):
        return {}
    found = external.fetch_descriptions(keys)
    if found is None:
        return {}
    with conn:
        for key in keys:
            x = found.get(key) or {}
            conn.execute("UPDATE work_unit SET description = ?, comments = ?, description_at = ? WHERE id = ?",
                         (x.get("description") or None, x.get("comments") or None, now, key))
    return {"ticket_descriptions": len(found)}


PR_URL_RE = re.compile(r"github\.com/([^/]+/[^/]+)/pull/(\d+)")


def pr_detail_targets(conn, now: float, days: int = 30) -> dict[str, list[int]]:
    """본문·리뷰·바뀐 파일을 읽어 둘 PR (레포 slug → 번호): 최근 dev·운영 대상 PR 중 처음 보거나,
    열려 있고 하루 지났거나, 읽은 뒤 머지된 것."""
    from stoner import prod
    rules = prod.rules(conn)
    out: dict[str, list[int]] = {}
    for url, repo, base, title, state, details_at, merged_at in conn.execute(
            "SELECT url, repo, base, title, state, details_at, merged_at FROM pull_request "
            "WHERE state IN ('MERGED', 'OPEN') AND updated_at >= ?", (now - days * 86400,)):
        if not (base in DEV_BASES or prod.is_prod(rules.get(repo), base, title)):
            continue
        stale = details_at is None or (state == "OPEN" and details_at < now - DESC_TTL) or \
            (merged_at is not None and details_at < merged_at)
        m = PR_URL_RE.search(url)
        if stale and m:
            out.setdefault(m.group(1), []).append(int(m.group(2)))
    return out


def refresh_pr_details(conn, now: float | None = None) -> dict[str, int]:
    now = now or time.time()
    targets = pr_detail_targets(conn, now)
    if not targets or not shutil.which("gh"):
        return {}
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = dict(zip(targets, pool.map(lambda slug: external.fetch_pr_details(slug, targets[slug]), targets)))
    n = 0
    with conn:
        for slug, found in results.items():
            for number, x in (found or {}).items():
                conn.execute("UPDATE pull_request SET body = ?, reviews = ?, files = ?, details_at = ? WHERE url = ?",
                             (x["body"] or None, x["reviews"] or None, x["files"] or None, now,
                              f"https://github.com/{slug}/pull/{number}"))
                n += 1
    return {"pr_details": n} if n else {}


def refresh_todo(conn, now: float | None = None) -> dict[str, int]:
    """나에게 할당된 Jira '할 일' 티켓을 work_unit 에 저장하고 todo=1 로 표시 (report 의 시작해야 할 일).
    조회에 성공했을 때만 표시를 새로 맞춤 (실패면 지난 목록 유지)."""
    if not shutil.which("twg"):
        return {}
    found = external.fetch_todo()
    if found is None:
        return {}
    now = now or time.time()
    with conn:
        conn.execute("UPDATE work_unit SET todo = 0 WHERE todo = 1")
        for x in found:
            conn.execute(
                "INSERT INTO work_unit (id, ticket_key, title, jira_status, jira_category, parent_key, parent_type, "
                "parent_title, origin, created_at, updated_at, todo) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ticket', ?, ?, 1) "
                "ON CONFLICT(id) DO UPDATE SET title = excluded.title, jira_status = excluded.jira_status, "
                "jira_category = excluded.jira_category, parent_key = excluded.parent_key, "
                "parent_type = excluded.parent_type, parent_title = excluded.parent_title, todo = 1",
                (x.key, x.key, x.summary, x.status, x.category, x.parent_key, x.parent_type, x.parent_title, now, now))
    return {"todo_tickets": len(found)}


def refresh_from_commits(conn, days: int = 30) -> dict[str, int]:
    now = time.time()
    with conn:
        return verify(conn, commit_keys(conn, now - days * 86400), now)
