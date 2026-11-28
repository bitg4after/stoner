"""'어떤 일을 했고 하고 있는가' 관점의 report 재료 모으기. 에이전트 없이 git·DB 만으로 만듦.

- 커밋: 각 레포에서 기간 안에 내가(git user.email) 쓴 커밋. 다른 사람 커밋은 뺌
- 커밋 → 작업: 메시지의 티켓 키 > 그 커밋을 가진 로컬 브랜치의 작업 단위
- PR: 기간 안에 열리거나 머지된 PR 의 제목, 지금 열린 PR
- 세션: 기간 안에 파일을 고친 세션의 제목, 코드 변경 없이 대화만 한 세션의 제목(조사·검토)
- 기준 checkout(레포 원래 폴더)·작업 폴더 밖 레포: 그 레포 작업(repo:<이름>)으로 묶음. 커밋·PR 이 없어도
  그 폴더에서 일한 세션과 기간 안에 바뀐(커밋 안 한) 파일로 보여 줌
요약 문장은 설정한 summarizer 명령(아무 에이전트 CLI)이 있을 때만 붙임."""
import json
import os
import re
import subprocess
from collections import defaultdict
from pathlib import Path

from stoner import i18n, memo, prod, store, tickets
from stoner.proc import command_args, run

_EN = {"커밋 안 한 변경: 파일 {n}개": "uncommitted changes: {n} files",
       "summarizer 가 승인한 값과 다름 → 실행 안 함. 확인: 터미널에서 stoner config approve summarizer":
           "summarizer differs from the approved value → not run. Review it in a terminal: stoner config approve summarizer",
       "{base} 반영: {text}": "shipped to {base}: {text}", "{base} 리뷰 대기: {text}": "in review for {base}: {text}",
       "운영 PR 리뷰·머지": "get the production PR reviewed·merged", "운영 반영 PR 올리기": "open the production PR",
       "PR 올리기": "open a PR","상위 에픽 없음": "no parent epic", "티켓 없는 작업": "work without a ticket", "prod 리뷰 대기": "awaiting prod review",
       "prod 반영": "in prod", "리뷰 대기": "awaiting review", "dev 반영": "in dev", "진행 중": "in progress",
       "머지됨": "merged"}
t = i18n.translator(_EN)

KEY_RE = tickets.KEY_RE
CLEANUP = {"worktree_gc", "worktree_removed"}


def _repos(conn) -> dict[str, str]:
    """레포 이름 → git 명령을 돌릴 경로 (살아 있는 worktree 아무거나)."""
    found: dict[str, str] = {}
    for repo, path in conn.execute("SELECT repo, path FROM worktree WHERE removed_at IS NULL ORDER BY is_base DESC"):
        if repo not in found and Path(path).is_dir():
            found[repo] = path
    return found


BASE_BRANCHES = {"main", "master", "prod", "dev", "develop"}
_repo_cache: dict[str, tuple[str, str] | None] = {}


def repo_of(path: str) -> tuple[str, str] | None:
    """git 폴더면 (레포 이름, 공통 .git 실제 경로). worktree 는 원래 레포 이름. git 이 아니면 None."""
    if path not in _repo_cache:
        found = None
        if Path(path).is_dir():
            common = run(["git", "-C", path, "rev-parse", "--path-format=absolute", "--git-common-dir"])
            if common and common.strip():
                c = Path(common.strip()).resolve()
                found = ((c.parent.name if c.name == ".git" else c.name.removesuffix(".git")), str(c))
        _repo_cache[path] = found
    return _repo_cache[path]


AGENT_HOMES = (".claude", ".codex", ".gemini", ".stoner")  # 에이전트 자체 설정·기억 폴더는 작업이 아님


def outside_paths(conn, start: float, end: float) -> dict[str, str]:
    """기간 안에 세션이 일한(worked_at) 폴더 중 worktree 로 기록되지 않은 git 폴더 (작업 폴더 밖 레포 등) → 레포 이름."""
    out = {}
    homes = [Path.home() / d for d in AGENT_HOMES]
    for (path,) in conn.execute(
            "SELECT DISTINCT sw.worktree_path FROM session_worktree sw LEFT JOIN worktree w ON w.path = sw.worktree_path "
            "WHERE w.path IS NULL AND sw.worked_at >= ? AND sw.worked_at < ?", (start, end)):
        if any(Path(path).is_relative_to(h) for h in homes):
            continue
        if found := repo_of(path):
            out[path] = found[0]
    return out


def _git_paths(conn, start: float, end: float) -> list[tuple[str, str]]:
    """커밋을 볼 (레포 이름, 경로). 같은 레포(공통 .git)는 한 번만."""
    out, seen = [], set()
    for repo, path in [*_repos(conn).items(), *((r, p) for p, r in outside_paths(conn, start, end).items())]:
        key = (repo_of(path) or (repo, path))[1]
        if key not in seen:
            seen.add(key)
            out.append((repo, path))
    return out


CHANGED_FILES_SCAN = 5000  # 이보다 많은 파일은 보지 않음 (큰 레포에서 느려지지 않게)


def changed_files(path: str, start: float, end: float) -> list[str]:
    """커밋 안 한 변경 중 기간 안에 고친 파일 (최근 순). 커밋이 없는 레포(git init 만)도 일한 흔적이 보이게."""
    out = run(["git", "-C", path, "ls-files", "-m", "-o", "--exclude-standard", "-z"]) or ""
    found = []
    for rel in dict.fromkeys(out.split("\0")[:CHANGED_FILES_SCAN]):
        try:
            mtime = (Path(path) / rel).stat().st_mtime
        except OSError:
            continue
        if rel and start <= mtime < end:
            found.append((mtime, rel))
    return [rel for _, rel in sorted(found, reverse=True)]


def _owner_unit(path, repo, sha, refs, branch_unit, judge) -> str | None:
    """커밋을 가진 브랜치 중 커밋을 만든 브랜치를 고름. 뒤에 딴 브랜치도 같은 커밋을 갖고 있어서(예: DP-10 위에서
    DP-11 시작), 커밋 뒤로 쌓인 커밋이 가장 적은 브랜치를 그 커밋의 브랜치로 봄.
    기준 브랜치(main·prod 등)가 가장 가까우면 티켓 없는 레포 작업(repo:<이름>)으로 봄."""
    owned = []
    for b in refs:
        if b in BASE_BRANCHES:
            uid = f"repo:{repo}"
        else:
            uid = branch_unit.get((repo, b)) or next(iter(judge.keys(b)), None)
        if uid:
            ahead = run(["git", "-C", path, "rev-list", "--count", f"{sha}..{b}"])
            owned.append((int(ahead or 0), uid.startswith(("untracked:", "repo:")), uid))
    return min(owned)[2] if owned else None


def commits(conn, start: float, end: float, units: dict) -> list[dict]:
    branch_unit: dict[tuple[str, str], str] = {}
    for repo, branch, uid, is_base in conn.execute(
            "SELECT repo, branch, work_unit_id, is_base FROM worktree WHERE branch IS NOT NULL"):
        branch_unit[(repo, branch)] = f"repo:{repo}" if is_base else uid
    judge = tickets.Judge(conn)  # DB 에 확인된 티켓만 키로 인정 (확인은 sync·import 가 Jira 로 해 둠)
    out, seen = [], set()
    for repo, path in _git_paths(conn, start, end):
        email = (run(["git", "-C", path, "config", "user.email"]) or "").strip()
        if not email:
            continue
        log = run(["git", "-C", path, "log", "--all", "--no-merges", f"--author={email}", f"--since=@{int(start)}",
                   f"--until=@{int(end)}", "--format=%H%x1f%ct%x1f%s"]) or ""
        for line in log.splitlines():
            sha, ts, subject = line.split("\x1f", 2)
            uid = next(iter(judge.keys(subject)), None)
            if not uid:
                refs = (run(["git", "-C", path, "for-each-ref", "--contains", sha, "--format=%(refname:short)",
                             "refs/heads"]) or "").split()
                uid = _owner_unit(path, repo, sha, refs, branch_unit, judge) or f"repo:{repo}"
            if (uid, subject) in seen:  # cherry-pick·동기화로 같은 커밋이 여러 번 보이는 경우
                continue
            seen.add((uid, subject))
            out.append({"unit": uid, "repo": repo, "sha": sha[:9], "ts": float(ts), "subject": subject})
    return sorted(out, key=lambda c: c["ts"])


# 브랜치를 맞추는 동기화·되돌리기는 '한 일' 이 아니라서 뺌
NOISE_RE = re.compile(r"동기화|\bsync\b|^merge\b|^revert\b|병합 이력", re.I)
PREFIX_RE = re.compile(r"^(\[[A-Z][A-Z0-9]+-\d+(?:_[A-Z]+)?\]\s*)?(\w+(\([^)]*\))?!?:\s*)?")
KEY_TAIL_RE = re.compile(r"\s*[\[(][A-Z][A-Z0-9]+-\d+[\])]\s*$")
DEV_BASES = {"dev", "develop"}


def clean(subject: str | None) -> str:
    """'[DP-1_DEV] feat(x): 내용 [DP-1]' → '내용'. 커밋·PR 제목에서 사람이 읽을 부분만."""
    text = PREFIX_RE.sub("", subject or "", count=1)
    return KEY_TAIL_RE.sub("", text).strip() or (subject or "")


def stage(w: dict) -> tuple[str, str]:
    """(단계, 표시 종류 done·wait·doing). PR 이 어디까지 갔는지 판단. 운영 PR 여부는 레포별 기준(prod.py)으로
    build 가 붙여 둔 p["prod"] (없으면 base 가 prod 인지)."""
    merged = {p["base"] for p in w["merged"]}
    waiting = {p["base"] for p in w["open_now"]}
    if any(p.get("prod", p["base"] == "prod") for p in w["open_now"]):
        return t("prod 리뷰 대기"), "wait"
    if any(p.get("prod", p["base"] == "prod") for p in w["merged"]):
        return t("prod 반영"), "done"
    if waiting:
        return t("리뷰 대기"), "wait"
    if merged & DEV_BASES:
        return t("dev 반영"), "doing"
    if merged:
        return t("머지됨"), "done"
    return t("진행 중"), "doing"


def progress(w: dict, local_repos: set[str] = frozenset()) -> tuple[list[str], list[str], list[str]]:
    """(완료된 것, 진행 중인 것, 해야 할 것). 요약 없이도 PR·커밋으로 채움 (summarize 가 문장으로 바꿔 씀)."""
    done = [t("{base} 반영: {text}", base=p["base"], text=p["text"]) for p in w["merged"]]
    doing = [t("{base} 리뷰 대기: {text}", base=p["base"], text=p["text"]) for p in w["open_now"]]
    if not w["merged"] and not w["open_now"]:
        doing += list(dict.fromkeys(c["text"] for c in w["commits"]))[-3:]
    if w.get("files"):
        doing.append(t("커밋 안 한 변경: 파일 {n}개", n=len(w["files"])))
    shipped = any(p.get("prod") for p in w["merged"])
    todo = []
    if any(p.get("prod") for p in w["open_now"]):
        todo.append(t("운영 PR 리뷰·머지"))
    elif not shipped and any(p["base"] in DEV_BASES for p in w["merged"]):
        todo.append(t("운영 반영 PR 올리기"))
    elif not w["merged"] and not w["open_now"] and any(c["repo"] not in local_repos for c in w["commits"]):
        # 원격(origin)이 없는 로컬 레포는 PR 을 안 씀
        todo.append(t("PR 올리기"))
    return done, doing, todo  # Jira 상태 정리(반영됐는데 미완료)는 할 일이 아니라 점검 탭에서 보여 줌


def _sessions(conn, start: float, end: float, work: dict, units: dict, pr_info: dict) -> list[dict]:
    """이 기간에 움직인 세션: 작업한 티켓, 만든 PR, 보낸 메시지·받은 handoff, 남긴 메모. 티켓 항목에도 세션을 붙임
    (w["session_list"]: 그 티켓에서 일한 세션과, 그 세션이 이 티켓에 만든 PR)."""
    span = (start, end)
    outside = outside_paths(conn, start, end)
    rows = conn.execute(
        "SELECT session_id, agent, title, started_at, last_seen_at, last_prompt_at FROM agent_session s "
        "WHERE continued_in IS NULL AND ("
        "(last_prompt_at >= ? AND started_at < ?) "
        "OR EXISTS (SELECT 1 FROM session_worktree sw WHERE sw.session_id = s.session_id AND sw.worked_at >= ? AND sw.worked_at < ?) "
        "OR EXISTS (SELECT 1 FROM session_pr sp WHERE sp.session_id = s.session_id AND sp.created_at >= ? AND sp.created_at < ?))",
        span * 3).fetchall()
    out = []
    for sid, agent, title, started, seen, prompted in rows:
        uids = list(dict.fromkeys(filter(None, (
            (f"repo:{repo}" if is_base else uid) if repo is not None else (f"repo:{outside[path]}" if path in outside else None)
            for path, repo, is_base, uid in conn.execute(
                "SELECT sw.worktree_path, w.repo, w.is_base, w.work_unit_id FROM session_worktree sw "
                "LEFT JOIN worktree w ON w.path = sw.worktree_path "
                "WHERE sw.session_id = ? AND sw.worked_at >= ? AND sw.worked_at < ?", (sid, *span))))))
        prs = [{**pr_info[url], "url": url, "text": clean(pr_info[url]["title"])} for (url,) in conn.execute(
            "SELECT url FROM session_pr WHERE session_id = ? AND created_at >= ? AND created_at < ? ORDER BY created_at",
            (sid, *span)) if url in pr_info]
        sent = conn.execute("SELECT COUNT(*) FROM message WHERE sender = ? AND created_at >= ? AND created_at < ?",
                            (sid, *span)).fetchone()[0]
        handoffs = conn.execute(
            "SELECT COUNT(*) FROM message m JOIN delivery d ON d.message_id = m.id WHERE d.session_id = ? "
            "AND m.kind = 'handoff' AND m.created_at >= ? AND m.created_at < ?", (sid, *span)).fetchone()[0]
        memos = [r[0].splitlines()[0] for r in conn.execute(
            "SELECT body FROM memo WHERE author = ? AND created_at >= ? AND created_at < ? ORDER BY created_at", (sid, *span))]
        if any(not u.startswith("repo:") for u in uids):  # 티켓 작업이 있으면 기준 checkout 에서 시작한 것은 빼고 봄
            uids = [u for u in uids if not u.startswith("repo:")]
        if not (title or uids or prs):  # 내용을 알 수 없는 빈 세션(예비 세션 등)은 뺌
            continue
        tickets = [{"id": u, "ticket": (units.get(u) or {}).get("ticket") or (u if KEY_RE.fullmatch(u) else None),
                    "title": (units.get(u) or {}).get("title") or u.split("/")[-1].removeprefix("repo:")} for u in uids]
        # 기간 안의 마지막 실제 활동 (작업·PR·프롬프트). 기간 경계로 자르면 '수 00:00' 처럼 없는 시각이 나와서
        acts = [r[0] for r in conn.execute(
            "SELECT MAX(worked_at) FROM session_worktree WHERE session_id = ? AND worked_at >= ? AND worked_at < ? "
            "UNION ALL SELECT MAX(created_at) FROM session_pr WHERE session_id = ? AND created_at >= ? AND created_at < ?",
            (sid, *span, sid, *span)) if r[0]]
        if prompted and start <= prompted < end:
            acts.append(prompted)
        first = max(started, start) if started else start
        s = {"id": sid, "agent": agent, "title": title, "started": first, "last": max(acts, default=first),
             "tickets": tickets, "prs": prs, "sent": sent, "handoffs": handoffs, "memos": memos}
        out.append(s)
        for u in uids:
            if u in work and (title or not u.startswith("repo:")):  # 레포 작업엔 제목 없는 짧은 세션까지 늘어놓지 않음
                work[u]["session_list"].append({"id": sid, "agent": agent, "title": title,
                                                "prs": [p for p in prs if p["unit"] == u]})
    return sorted(out, key=lambda s: -s["last"])


def build(conn, kind: str, start: float, end: float, label: str, now: float) -> dict:
    units = {r[0]: dict(zip(("id", "ticket", "title", "status", "category", "epic", "epic_title", "description",
                             "comments"), r))
             for r in conn.execute("SELECT id, ticket_key, title, jira_status, jira_category, parent_key, parent_title, "
                                   "description, comments FROM work_unit")}
    rules = prod.rules(conn)
    pr_info = {url: dict(number=n, repo=repo, base=base, state=state, title=title, unit=uid, body=body, reviews=reviews,
                         files=files,
                         # 기준이 아직 없는 레포는 prod 대상만 (main 은 인프라 레포에서 dev 설정도 받음)
                         prod=prod.is_prod(rules[repo], base, title) if repo in rules else base == "prod")
               for url, n, repo, base, state, title, uid, body, reviews, files in conn.execute(
                   "SELECT url, number, repo, base, state, title, work_unit_id, body, reviews, files FROM pull_request")}
    work: dict[str, dict] = {}

    def entry(uid: str) -> dict:
        if uid not in work:
            u = units.get(uid, {})
            ticket = u.get("ticket") or (uid if KEY_RE.fullmatch(uid) else None)  # worktree 를 지운 티켓도 키는 앎
            work[uid] = {"id": uid, "ticket": ticket, "title": u.get("title"), "status": u.get("status"),
                         "closed": u.get("category") == "done", "epic": u.get("epic"), "epic_title": u.get("epic_title"),
                         "description": u.get("description"), "comments": u.get("comments"),
                         "commits": [], "merged": [], "open_now": [], "sessions": [], "session_list": [], "what": None,
                         "files": []}
        return work[uid]

    for c in commits(conn, start, end, units):
        if not NOISE_RE.search(clean(c["subject"])):
            entry(c["unit"])["commits"].append({**c, "text": clean(c["subject"])})
    # 머지 시각은 GitHub 의 mergedAt 이 있으면 그걸 씀 (처음 sync 로 들어온 PR 도 정확함). 없으면 sync 가 본 머지 이벤트 시각
    merged_at = {url: ts for url, ts in conn.execute("SELECT url, merged_at FROM pull_request WHERE merged_at IS NOT NULL")}
    for ts, ekind, payload in conn.execute(
            "SELECT ts, kind, payload FROM event_log WHERE source != 'backfill' AND kind IN ('pr_merged', 'pr_opened') "
            "ORDER BY ts"):
        url = (json.loads(payload) if payload else {}).get("url")
        # sync 사이에 열리고 머지까지 된 PR 은 처음 볼 때(pr_opened) 이미 MERGED
        if url and (ekind == "pr_merged" or (pr_info.get(url) or {}).get("state") == "MERGED"):
            merged_at.setdefault(url, ts)
    for url, ts in sorted(merged_at.items(), key=lambda kv: kv[1]):
        pr = pr_info.get(url)
        if not (start <= ts < end) or not pr or not pr["unit"] or NOISE_RE.search(clean(pr["title"])):
            continue
        items = entry(pr["unit"])["merged"]
        if not any(p["url"] == url for p in items):
            items.append({**pr, "url": url, "ts": ts, "text": clean(pr["title"])})
    worked = conn.execute(
        "SELECT DISTINCT s.session_id, s.agent, s.title, w.work_unit_id FROM session_worktree sw JOIN agent_session s "
        "USING (session_id) JOIN worktree w ON w.path = sw.worktree_path "
        "WHERE sw.worked_at >= ? AND sw.worked_at < ? AND w.is_base = 0", (start, end)).fetchall()
    for url, pr in pr_info.items():
        if pr["state"] == "OPEN" and pr["unit"] in work and not NOISE_RE.search(clean(pr["title"])):
            work[pr["unit"]]["open_now"].append({**pr, "url": url, "text": clean(pr["title"])})

    # 기준 checkout·작업 폴더 밖 레포에서 일한 세션: 커밋·PR 이 없어도 그 레포 작업으로 보이게 (+ 커밋 안 한 변경 파일)
    worked_sids = set()
    repo_paths: dict[str, set] = defaultdict(set)
    outside = outside_paths(conn, start, end)
    for sid, title, path, repo in conn.execute(
            "SELECT DISTINCT sw.session_id, s.title, sw.worktree_path, w.repo FROM session_worktree sw "
            "JOIN agent_session s USING (session_id) LEFT JOIN worktree w ON w.path = sw.worktree_path "
            "WHERE sw.worked_at >= ? AND sw.worked_at < ? AND s.continued_in IS NULL "
            "AND (w.is_base = 1 OR w.path IS NULL)", (start, end)):
        name = repo if repo is not None else outside.get(path)
        if name:
            w = entry(f"repo:{name}")
            repo_paths[w["id"]].add(path)
            worked_sids.add(sid)
            if title and title not in w["sessions"]:
                w["sessions"].append(title)
    for uid, paths in repo_paths.items():
        work[uid]["files"] = list(dict.fromkeys(f for path in sorted(paths) for f in changed_files(path, start, end)))

    # 코드 변경 없이 대화만 한 세션 = 조사·검토. 제목 없는 세션(예비 세션 등)은 내용을 알 수 없어서 뺌
    talks = []
    for sid, agent, title, uid in worked:
        if uid in work:
            worked_sids.add(sid)
            if title and title not in work[uid]["sessions"]:
                work[uid]["sessions"].append(title)
    for sid, agent, title in conn.execute(
            "SELECT session_id, agent, title FROM agent_session WHERE title IS NOT NULL AND continued_in IS NULL "
            "AND last_prompt_at >= ? AND started_at < ? ORDER BY started_at", (start, end)):
        if sid not in worked_sids and not any(x["title"] == title for x in talks):
            talks.append({"id": sid, "agent": agent, "title": title})

    sessions = _sessions(conn, start, end, work, units, pr_info)

    groups: dict[str, dict] = {}
    for w in sorted(work.values(), key=lambda w: -max([c["ts"] for c in w["commits"]] +
                                                      [p["ts"] for p in w["merged"]] + [0])):
        w["stage"], w["stage_kind"] = stage(w)
        if w["ticket"] and not w["title"]:  # 작업 단위가 없는 티켓은 첫 커밋 내용을 제목 대신 씀
            w["title"] = (w["commits"] or w["merged"] or [{"text": w["ticket"]}])[0]["text"]
        if w["ticket"]:
            gid, name = w["epic"] or "-", w["epic_title"] or (w["epic"] or t("상위 에픽 없음"))
        else:
            gid, name = "untracked", t("티켓 없는 작업")
            w["title"] = w["id"].split("/")[-1].removeprefix("repo:")
        groups.setdefault(gid, {"id": gid, "name": name, "items": [], "about": None})["items"].append(w)
    ordered = sorted(groups.values(), key=lambda g: (g["id"] == "untracked", g["id"] == "-", -len(g["items"])))
    ongoing = [w for w in work.values() if not w["closed"] and w["open_now"]]
    local_repos = {repo for repo, path in _git_paths(conn, start, end)
                   if run(["git", "-C", path, "remote", "get-url", "origin"]) is None}
    for w in work.values():
        w["done"], w["doing"], w["todo"] = progress(w, local_repos)
    # 시작해야 할 일: 나에게 할당된 Jira 할 일 중 아직 손대지 않은 것 (PR·worktree·이 기간 활동 없음)
    todo_tickets = [dict(zip(("ticket", "title", "status", "epic_title"), r)) for r in conn.execute(
        "SELECT id, title, jira_status, parent_title FROM work_unit u WHERE todo = 1 "
        "AND NOT EXISTS (SELECT 1 FROM pull_request p WHERE p.work_unit_id = u.id) "
        "AND NOT EXISTS (SELECT 1 FROM worktree w WHERE w.work_unit_id = u.id) ORDER BY updated_at DESC")
        if r[0] not in work]
    return {
        "view": "work", "kind": kind, "label": label, "start": start, "end": end, "generated_at": now,
        "groups": ordered, "talks": talks, "ongoing": ongoing, "summary": None, "todo_tickets": todo_tickets,
        "sessions": sessions,
        # 해야 할 일의 '열린 메모' (기간과 상관없이 아직 끝내지 않은 것)
        "memos": [{"id": m.id, "body": m.body, "unit": m.unit, "created_at": m.created_at}
                  for m in memo.find(conn, limit=50)],
        "counts": {"commits": sum(len(w["commits"]) for w in work.values()),
                   "merged": sum(len(w["merged"]) for w in work.values()),
                   "tickets": sum(1 for w in work.values() if w["ticket"])},
    }


PROMPT = """아래 JSON 은 한 사람의 {label} 작업 기록임 (커밋·PR·에이전트 세션 제목, 티켓·에픽 제목, 일부 티켓 설명·댓글,
PR 본문·리뷰·바뀐 파일).
이 기간에 '어떤 일을 했고, 어떤 일을 하고 있고, 무엇이 남았는지' 를 사람이 읽기 좋게 정리할 것.

다음 형식의 JSON 하나만 출력 (코드 블록·설명 없이):
{{"summary": ["기간 전체 요약을 개조식 3~5줄. 한 줄 = 한 가지 일, 무엇을 어디까지 했는지"],
  "items": {{"<item id>": {{"what": "이 티켓에서 무엇을 했는지 1~2문장",
                         "done": ["끝낸 것 (개조식, 1~4개)"], "doing": ["진행 중인 것 (0~3개)"],
                         "todo_extra": ["progress.todo 에 없는 남은 일 (0~2개)"]}}}}}}
- items 문장: 커밋·PR 제목을 묶어 '무엇을 바꿨고 어디까지 갔는지' 를 씀. stage 값(prod 반영·리뷰 대기 등)과 맞출 것
- pr_details(PR 본문·리뷰·댓글·바뀐 파일)는 실제로 무엇을 바꿨는지·리뷰에서 무엇이 나왔는지 파악에 씀.
  리뷰에서 요청된 수정이 아직 반영 안 됐으면 doing·todo 에 넣음. 파일 경로는 어디를 바꿨는지 판단에만 쓰고 나열하지 말 것
- ticket_comments(Jira 댓글)는 최근 결정·막힌 점 파악에 씀
- ticket_description(티켓 설명)이 있으면 왜 하는 일인지·무엇이 바뀌는지 파악에 씀. 실제로 한 일은 커밋·PR 기준으로 쓰고,
  설명에만 있고 커밋·PR 에 없는 계획은 한 일로 쓰지 말 것
- done·doing: progress 값(PR·커밋으로 미리 나눈 것)을 바탕으로 사람이 읽는 말로 다시 씀.
  done = 머지된 PR·끝난 변경, doing = 열린 PR·PR 없는 최근 커밋
- todo_extra: progress.todo(남은 반영 단계)는 stoner 가 그대로 붙이므로 다시 쓰지 말 것. 티켓 설명의 액션·결과물이나
  리뷰 요청 중 커밋·PR 에 아직 안 보이는 것만 넣음. 근거가 없거나 끝난 일(prod 반영·머지됨)이면 빈 목록. Jira 상태 옮기기는 넣지 말 것
- 커밋·PR 번호, 커밋 메시지 그대로 옮기기 금지. JSON 에 없는 내용 추측 금지
- 문장은 {style}

{data}
"""
DESC_LIMIT = 1000  # 티켓 설명은 앞부분만 (요약이 느려지지 않게)
STYLE = {"ko": "한국어, 명사형 종결(~함, ~했음). summary 각 줄은 40자 안팎", "en": "English, short plain sentences"}


COMMENT_LIMIT = 800  # Jira 댓글은 최근 것 위주로 뒷부분만
PR_BODY_LIMIT, PR_REVIEW_LIMIT, PR_FILES, PR_PER_ITEM = 700, 500, 20, 4


def _pr_details(w: dict) -> list[dict]:
    """요약에 넘길 PR 내용: 본문 앞부분·리뷰·댓글·바뀐 파일(경로와 줄 수). 운영·열린 PR 을 먼저, 티켓당 몇 개만."""
    prs = sorted(w["merged"] + w["open_now"], key=lambda p: (not p.get("prod"), p["state"] != "OPEN"))
    out, seen = [], set()
    for p in prs:
        if p["url"] in seen or not (p.get("body") or p.get("reviews") or p.get("files")):
            continue
        seen.add(p["url"])
        files = (p.get("files") or "").splitlines()
        out.append({"pr": f"{p['base']} {p['state'].lower()}: {p['text']}",
                    **({"body": p["body"][:PR_BODY_LIMIT]} if p.get("body") else {}),
                    **({"reviews": p["reviews"][:PR_REVIEW_LIMIT]} if p.get("reviews") else {}),
                    **({"files": files[:PR_FILES] + ([f"… +{len(files) - PR_FILES}"] if len(files) > PR_FILES else [])}
                       if files else {})})
        if len(out) >= PR_PER_ITEM:
            break
    return out


def _slim(data: dict) -> dict:
    return {"label": data["label"], "groups": [
        {"id": g["id"], "epic": g["name"], "items": [
            {"id": w["id"], "ticket": w["ticket"], "title": w["title"], "stage": w["stage"],
             "commits": [c["text"] for c in w["commits"]][:30], "merged_prs": [f"{p['base']}: {p['text']}" for p in w["merged"]],
             "open_prs": [f"{p['base']}: {p['text']}" for p in w["open_now"]], "sessions": w["sessions"],
             **({"uncommitted_files": w["files"][:20]} if w.get("files") else {}),
             "progress": {"done": w["done"], "doing": w["doing"], "todo": w["todo"]},
             **({"ticket_description": w["description"][:DESC_LIMIT]} if w.get("description") else {}),
             **({"ticket_comments": w["comments"][-COMMENT_LIMIT:]} if w.get("comments") else {}),
             **({"pr_details": _pr_details(w)} if _pr_details(w) else {})}
            for w in g["items"]]} for g in data["groups"]],
        "research_sessions": [s["title"] for s in data["talks"]]}


# 요약 AI 가 바꿀 수 있는 범위. 구조(묶음·순서·단계·PR·남은 반영 단계)는 stoner 가 정하고, AI 는 문장만 씀
LIMITS = {"summary": 5, "done": 4, "doing": 3, "todo_extra": 2}


def _digest(obj) -> str:
    import hashlib
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:20]


def _cache_file(data: dict, command: str):
    """기간·명령마다 캐시 파일 하나: 티켓별 결과(입력 해시 → 결과)와 요약(구성 해시 → 줄)."""
    return store.db_path().parent / "cache" / "summaries" / f"{_digest([command, data['kind'], data['label'], i18n.lang()])}.json"


def _signature(data: dict) -> str:
    """요약을 다시 쓸지 정하는 구성: 티켓마다 단계와 PR 목록. 커밋 하나 늘어난 것으로는 바뀌지 않음."""
    return _digest(sorted((w["id"], w["stage"], sorted(p["url"] for p in w["merged"]), sorted(p["url"] for p in w["open_now"]))
                          for g in data["groups"] for w in g["items"]))


def _lines(value, limit: int) -> list[str]:
    return [str(v).strip() for v in value if str(v).strip()][:limit] if isinstance(value, list) else []


def _ask(prompt: str, command: str, timeout: int) -> dict | None:
    try:
        # 요약용 에이전트 실행도 hook 을 타므로, 세션으로 기록되지 않게 표시해서 넘김 (hook.main 이 봄)
        env = {**os.environ, "STONER_NO_RECORD": "1"}
        args, shell = command_args(command, command)
        r = subprocess.run(args, shell=shell, input=prompt, capture_output=True, text=True, timeout=timeout, env=env)
    except (subprocess.TimeoutExpired, OSError):
        return None
    match = re.search(r"\{.*\}", r.stdout, re.S) if r.returncode == 0 else None
    try:
        result = json.loads(match.group(0)) if match else None
    except ValueError:
        return None
    return result if isinstance(result, dict) else None


def summarize(data: dict, command: str, timeout: int = 300) -> bool:
    """summarizer 명령(예: 'claude -p', 'codex exec', 'gemini -p')에 프롬프트를 stdin 으로 넘기고, 돌려받은 JSON 으로
    data 의 summary·티켓별 문장(what)·완료·진행·덧붙일 할 일을 채움. 실패하면 False (report 는 그대로 나감).
    - 다시 만들 때마다 문장이 바뀌지 않게: 입력이 그대로인 티켓은 저장해 둔 결과를, 구성이 그대로면 요약도 저장해 둔 것을 씀.
      모두 그대로면 AI 를 부르지 않음
    - AI 가 비워 보낸 완료·진행은 PR·커밋으로 계산한 값을 유지. 남은 반영 단계는 늘 넣고 AI 것은 뒤에 덧붙임"""
    slim = _slim(data)
    items = [w for g in data["groups"] for w in g["items"]]
    keys = {it["id"]: _digest(it) for g in slim["groups"] for it in g["items"]}
    sig = _signature(data)
    path = _cache_file(data, command)
    try:
        cache = json.loads(path.read_text()) if path.exists() else {}
    except ValueError:
        cache = {}
    cached_items, cached_summary = cache.get("items") or {}, cache.get("summary") or {}
    have_all = all(keys[w["id"]] in cached_items for w in items) and cached_summary.get("sig") == sig
    if have_all:
        result = {"summary": cached_summary.get("lines"), "items": {}}
    else:
        prompt = PROMPT.format(label=data["label"], style=STYLE.get(i18n.lang(), STYLE["en"]),
                               data=json.dumps(slim, ensure_ascii=False, indent=1))
        result = _ask(prompt, command, timeout)
        if result is None:
            return False
    fresh = result.get("items") or {}
    picked = {}
    for w in items:  # 입력이 그대로인 티켓은 예전 결과를 유지
        x = cached_items.get(keys[w["id"]]) or fresh.get(w["id"])
        if isinstance(x, str):  # 예전 형식: 문장 하나
            x = {"what": x}
        picked[w["id"]] = x if isinstance(x, dict) else {}  # 결과가 없던 티켓도 기록해서 다음에 다시 묻지 않음
    summary = cached_summary.get("lines") if cached_summary.get("sig") == sig else result.get("summary")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"items": {keys[i]: x for i, x in picked.items()},
                                "summary": {"sig": sig, "lines": summary}}, ensure_ascii=False))
    # 개조식 목록이 기본. 문단 하나로 돌려준 경우도 받아서 한 줄짜리 목록으로
    data["summary"] = (_lines(summary, LIMITS["summary"]) if isinstance(summary, list)
                       else ([summary.strip()] if isinstance(summary, str) and summary.strip() else None)) or None
    for w in items:
        x = picked.get(w["id"])
        if not x:
            continue
        w["what"] = str(x["what"]).strip() if x.get("what") else None
        for k in ("done", "doing"):
            w[k] = _lines(x.get(k), LIMITS[k]) or w[k]
        if w["stage_kind"] != "done":
            extra = [v for v in _lines(x.get("todo_extra") or x.get("todo"), LIMITS["todo_extra"]) if v not in w["todo"]]
            w["todo"] = w["todo"] + extra
    return True


def summarizer(conn) -> str:
    """요약 명령. DB 설정값은 승인한 값일 때만 (환경변수 STONER_SUMMARIZER 는 사용자가 직접 준 것이라 그대로)."""
    if os.environ.get("STONER_SUMMARIZER"):
        return os.environ["STONER_SUMMARIZER"]
    value = store.get_setting(conn, "summarizer", "")
    if value and not store.command_approved(conn, "summarizer", value):
        raise SystemExit(t("summarizer 가 승인한 값과 다름 → 실행 안 함. 확인: 터미널에서 stoner config approve summarizer"))
    return value
