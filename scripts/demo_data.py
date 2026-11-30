"""README 스크린샷용 예시 데이터. 가상의 회사 acme 의 레포·티켓·PR·세션·메시지·메모를 임시 폴더에 만듦.

실제 git 저장소와 worktree 를 만들고, GitHub·Jira 조회만 가짜 응답으로 바꿔 `stoner sync` 를 그대로 돌림
(단계·정리 판정·커밋 연결이 실제 코드가 계산한 결과가 되게). 실제 데이터는 하나도 들어가지 않음.

    uv run python scripts/demo_data.py build /tmp/stoner-demo
    uv run python scripts/demo_data.py run /tmp/stoner-demo clean --ai   # 가짜 GitHub·Jira 조회로 stoner 명령
    export STONER_DB=/tmp/stoner-demo/stoner.db STONER_ROOT=/tmp/stoner-demo/code
    stoner top          # 예시 데이터로 보기
"""
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

EMAIL = "you@acme.dev"
NOW = time.time()
MONDAY = datetime.combine(date.today() - timedelta(days=date.today().weekday()), datetime.min.time()).timestamp()


def at(day: int, hour: int, minute: int = 0) -> float:
    """이번 주 day 요일(0=월) hour:minute. 지금보다 늦으면 지금 조금 전으로."""
    return min(MONDAY + day * 86400 + hour * 3600 + minute * 60, NOW - 120)


def git(repo: Path, *args, ts: float | None = None) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "you", "GIT_AUTHOR_EMAIL": EMAIL, "GIT_COMMITTER_NAME": "you",
           "GIT_COMMITTER_EMAIL": EMAIL}
    if ts:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"@{int(ts)} +0900"
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env).stdout.strip()


# 레포 → 기준 브랜치들
REPOS = {"shop-api": ["main", "dev"], "web-app": ["main", "dev"], "infra": ["main"]}

# 티켓: 키, 레포, 브랜치, 제목, Jira 상태(분류), 에픽, 커밋 [(요일, 시, 제목)]. 스크린샷은 영어 화면이라 글도 영어로
TICKETS = [
    ("ACME-101", "shop-api", "feature/ACME-101", "Retry and timeout policy for the payment API", ("In Progress", "indeterminate"),
     ("ACME-10", "Payment reliability"),
     [(0, 10, "feat: exponential backoff retries for payment approval [ACME-101]"),
      (0, 15, "feat: per-gateway timeout settings [ACME-101]"),
      (1, 11, "test: retry boundary tests [ACME-101]"),
      (2, 14, "fix: never retry requests without an idempotency key [ACME-101]")]),
    ("ACME-102", "web-app", "feature/ACME-102", "Export order history as CSV", ("In Progress", "indeterminate"),
     ("ACME-20", "Order management"),
     [(0, 11, "feat: CSV export button on order history [ACME-102]"),
      (1, 9, "feat: apply date and status filters to the CSV [ACME-102]")]),
    ("ACME-103", "infra", "feature/ACME-103", "Kafka topic for order events", ("In Progress", "indeterminate"),
     ("ACME-20", "Order management"),
     [(2, 10, "feat: order-events topic and ACLs [ACME-103]")]),
    ("ACME-104", "shop-api", "feature/ACME-104", "Cache product search results", ("In Progress", "indeterminate"),
     ("ACME-30", "Search performance"),
     [(2, 16, "feat: draft Redis cache for search results [ACME-104]"),
      (3, 10, "feat: invalidate cache on product change events [ACME-104]")]),
    ("ACME-105", "web-app", "feature/ACME-105", "Login page accessibility", ("In Progress", "indeterminate"),
     ("ACME-20", "Order management"),
     [(1, 14, "fix: login form labels and focus order [ACME-105]"),
      (1, 16, "fix: announce error messages to screen readers [ACME-105]")]),
    ("ACME-106", "shop-api", "feature/ACME-106", "Consolidate payment alert channels", ("Done", "done"),
     ("ACME-10", "Payment reliability"),
     [(0, 9, "chore: route payment alerts to #payments-alert only [ACME-106]")]),
]
TODO = [("ACME-110", "Coupon applied twice at checkout", "ACME-20", "Order management"),
        ("ACME-111", "Webhook for shipping status changes", "ACME-20", "Order management"),
        ("ACME-112", "Clean up payment failure reason codes", "ACME-10", "Payment reliability"),
        ("ACME-113", "Measure search autocomplete latency", "ACME-30", "Search performance")]

# PR: 레포, 번호, 브랜치, base, 상태, 제목, 머지(요일, 시) 또는 None
PRS = [
    ("shop-api", 41, "feature/ACME-101", "dev", "MERGED", "[ACME-101] Retry and timeout policy for payments (dev)", (1, 13)),
    ("shop-api", 44, "feature/ACME-101", "main", "OPEN", "[ACME-101] Retry and timeout policy for payments", None),
    ("web-app", 12, "feature/ACME-102", "dev", "MERGED", "[ACME-102] Export order history as CSV (dev)", (1, 10)),
    ("web-app", 15, "feature/ACME-102", "main", "MERGED", "[ACME-102] Export order history as CSV", (2, 11)),
    ("infra", 88, "feature/ACME-103", "main", "OPEN", "feat: order-events topic (prod) [ACME-103]", None),
    ("web-app", 18, "feature/ACME-105", "dev", "MERGED", "[ACME-105] Login page accessibility (dev)", (1, 17)),
    ("shop-api", 39, "feature/ACME-106", "main", "MERGED", "[ACME-106] Consolidate payment alert channels", (0, 10)),
]
DETAILS = {
    44: ("Fixes duplicate approvals when the payment gateway responds slowly. Adds exponential backoff retries (max 3) "
         "and per-gateway timeouts; requests without an idempotency key are never retried.",
         "mina(changes_requested): please make the max retry interval configurable / so ops can tune it",
         "app/payment/retry.py +120 -8\napp/payment/config.py +34 -2\ntests/test_retry.py +88 -0"),
    15: ("Download the order history as CSV with the current filters. Over 100k rows it is built in the background and emailed.",
         "jun(approved): looks good 👍", "src/orders/export.ts +140 -3\nsrc/orders/OrdersPage.tsx +22 -4"),
    88: ("Adds the order-events topic, write ACL for shop-api and read ACL for analytics.", "",
         "kafka/topics/order-events.tf +40 -0\nkafka/acl/order-events.tf +26 -0"),
}
DESCRIPTIONS = {
    "ACME-101": "[What]\n  - Retry and timeout policy for payment approval\n[Why]\n  - Slow gateway responses cause duplicate approvals\n"
                "[Actions]\n  - Exponential backoff retries\n  - Per-gateway timeouts\n  - Configurable max retry interval\n"
                "  - Check the payment failure rate after release",
    "ACME-104": "[What]\n  - Redis cache for product search results\n[Actions]\n  - Define cache keys and TTL\n"
                "  - Invalidate on product change events\n  - Cache hit rate dashboard",
}

# 세션: id, 에이전트, 제목, 시작(요일, 시), 마지막(요일, 시), 살아 있음, 작업한 worktree(티켓), 만든 PR 번호(레포, 번호)
SESSIONS = [
    ("0a1b2c3d-1111-4000-8000-000000000001", "claude", "Refactor payment retry policy", (0, 9), (3, 11), True,
     ["ACME-101"], [("shop-api", 41), ("shop-api", 44)]),
    ("0a1b2c3d-2222-4000-8000-000000000002", "codex", "Address ACME-101 review", (2, 13), (3, 10), True, ["ACME-101"], []),
    ("0a1b2c3d-3333-4000-8000-000000000003", "claude", "Order CSV export", (0, 10), (2, 12), False,
     ["ACME-102"], [("web-app", 12), ("web-app", 15)]),
    ("0a1b2c3d-4444-4000-8000-000000000004", "claude", "Review Kafka topic design", (2, 9), (3, 9), True,
     ["ACME-103"], [("infra", 88)]),
    ("0a1b2c3d-5555-4000-8000-000000000005", "codex", "Search cache experiment", (2, 15), (3, 11), True, ["ACME-104"], []),
    ("0a1b2c3d-6666-4000-8000-000000000006", "claude", "Login accessibility pass", (1, 13), (1, 18), False,
     ["ACME-105"], [("web-app", 18)]),
    ("0a1b2c3d-7777-4000-8000-000000000007", "claude", "Clean up alert channels", (0, 8), (0, 11), False,
     ["ACME-106"], [("shop-api", 39)]),
    ("0a1b2c3d-8888-4000-8000-000000000008", "codex", "Investigate payment failure codes", (3, 9), (3, 10), True, [], []),
]


def install_fakes(stage: int = 1) -> None:
    """GitHub·Jira 조회를 예시 응답으로 바꿈. stage 0 은 모든 PR 이 아직 열린 상태."""
    from stoner import external

    def fetch_prs(slug, branches):
        repo = slug.split("/")[1]
        out = []
        for r, n, head, b, state, title, merged in PRS:
            if r != repo or head not in branches:
                continue
            state = "OPEN" if stage == 0 else state
            merged_ts = at(*merged) if merged and state == "MERGED" else None
            out.append(external.PullRequest(n, head, b, state, None, f"https://github.com/acme/{repo}/pull/{n}",
                                            title, at(0, 9), merged_ts))
        return out

    def lookup_tickets(keys):
        out = {}
        for key, *_, title, (status, cat), (epic, epic_title), _c in TICKETS:
            if key in keys:
                out[key] = external.Ticket(key, title, status, cat, epic, "Epic", epic_title)
        return external.TicketLookup(out)

    external.fetch_prs, external.lookup_tickets = fetch_prs, lookup_tickets


def build(base: Path) -> None:
    if base.exists():
        shutil.rmtree(base)
    code = base / "code"
    code.mkdir(parents=True)
    os.environ["STONER_DB"] = str(base / "stoner.db")
    os.environ["STONER_ROOT"] = str(code)
    os.environ["STONER_LANG"] = os.environ.get("STONER_LANG", "en")
    from stoner import external, git_scan, store, sync as sync_mod

    # 1. 레포·기준 브랜치·티켓 브랜치·worktree
    paths = {}
    for repo, bases in REPOS.items():
        r = code / repo
        r.mkdir()
        git(r, "init", "-q", "-b", "main")
        git(r, "config", "user.email", EMAIL)
        git(r, "remote", "add", "origin", f"https://github.com/acme/{repo}.git")
        (r / "README.md").write_text(f"# {repo}\n")
        git(r, "add", "-A")
        git(r, "commit", "-q", "-m", "chore: initial setup", ts=MONDAY - 7 * 86400)
        for b in bases[1:]:
            git(r, "branch", b)
        for b in bases:
            git(r, "update-ref", f"refs/remotes/origin/{b}", git(r, "rev-parse", b))
    for key, repo, branch, *_ , commits in TICKETS:
        r = code / repo
        wt = code / f"{repo}-{key}"
        git(r, "worktree", "add", "-q", "-b", branch, str(wt), "main")
        for n, (day, hour, subject) in enumerate(commits):
            (wt / f"{key.lower()}-{n}.txt").write_text(subject + "\n")
            git(wt, "add", "-A")
            git(wt, "commit", "-q", "-m", subject, ts=at(day, hour))
        git(r, "update-ref", f"refs/remotes/origin/{branch}", git(wt, "rev-parse", "HEAD"))
        paths[key] = wt
    # 끝난 일(ACME-106)은 main 에 반영된 것으로 (정리 대상이 되게)
    git(code / "shop-api", "update-ref", "refs/remotes/origin/main", git(paths["ACME-106"], "rev-parse", "HEAD"))
    git(code / "web-app", "update-ref", "refs/remotes/origin/main", git(paths["ACME-102"], "rev-parse", "HEAD"))
    # 검색 캐시는 커밋하지 않은 변경이 남아 있음
    (paths["ACME-104"] / "cache_ttl.md").write_text("TTL candidates: 5 / 30 minutes\n")

    # 2. GitHub·Jira 조회는 가짜 응답으로 바꾸고 sync 두 번 (처음엔 열린 PR, 두 번째에 머지 → 이벤트가 생김)
    from stoner import snapshot
    for stage in (0, 1):
        install_fakes(stage)
        snap = snapshot.gather(code, 14)
        conn = store.connect()
        with conn:
            sync_mod.sync(conn, snap)
        conn.close()

    # 3. hook·sync 가 채웠을 나머지: 티켓 설명·PR 본문·Jira 할 일·세션·메시지·메모·설정
    conn = store.connect()
    with conn:
        for key, desc in DESCRIPTIONS.items():
            conn.execute("UPDATE work_unit SET description = ?, description_at = ? WHERE id = ?", (desc, NOW, key))
        for n, (body, reviews, files) in DETAILS.items():
            conn.execute("UPDATE pull_request SET body = ?, reviews = ?, files = ?, details_at = ? WHERE number = ?",
                         (body, reviews or None, files, NOW, n))
        for key, title, epic, epic_title in TODO:
            conn.execute("INSERT INTO work_unit (id, ticket_key, title, jira_status, jira_category, parent_key, parent_type, "
                         "parent_title, origin, created_at, updated_at, todo) VALUES (?, ?, ?, 'To Do', 'new', ?, 'Epic', ?, "
                         "'ticket', ?, ?, 1)", (key, key, title, epic, epic_title, NOW, NOW))
        for sid, agent, title, start, last, alive, keys, made in SESSIONS:
            # 화면에 그대로 나오는 값이라 실제 임시 폴더 경로 대신 ~/code/... 로 (사용자 이름 등이 드러나지 않게)
            cwd = "~/code/" + (paths[keys[0]].name if keys else "shop-api")
            conn.execute("INSERT INTO agent_session (session_id, agent, agent_version, env_stack, start_cwd, pid, started_at, "
                         "last_seen_at, last_prompt_at, ended_at, title) VALUES (?, ?, ?, 'herdr', ?, ?, ?, ?, ?, ?, ?)",
                         (sid, agent, "2.1.0" if agent == "claude" else "0.160.0", cwd, 1 if alive else None,
                          at(*start), at(*last), at(*last), None if alive else at(*last), title))
            for key in keys:
                conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, touches, "
                             "worked_at) VALUES (?, ?, ?, ?, 12, ?)", (sid, str(paths[key]), at(*start), at(*last), at(*last)))
            if not keys:  # 기준 checkout 에서 읽기만 한 세션
                conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, touches) "
                             "VALUES (?, ?, ?, ?, 3)", (sid, str(code / "shop-api"), at(*start), at(*last)))
            for repo, n in made:
                conn.execute("INSERT INTO session_pr VALUES (?, ?, ?)",
                             (sid, f"https://github.com/acme/{repo}/pull/{n}", at(*start) + 3600))
        claude, codex = SESSIONS[0][0], SESSIONS[1][0]
        msgs = [("m-0001", "handoff", claude, "session", codex, "ACME-101", "Please address the review",
                 "The PR #44 review asks to make the max retry interval configurable. Could you take it?", "completed", at(2, 13)),
                ("m-0002", "reply", codex, "session", claude, "ACME-101", "Done",
                 "Added RETRY_MAX_INTERVAL and more tests, pushed to PR #44", "submitted", at(3, 10))]
        for mid, kind, sender, tt, tv, key, subject, body, state, ts in msgs:
            conn.execute("INSERT INTO message (id, kind, sender, to_type, to_value, ticket_key, subject, body, refs, priority, "
                         "state, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '[]', 'normal', ?, ?)",
                         (mid, kind, sender, tt, tv, key, subject, body, state, ts))
            conn.execute("INSERT INTO delivery VALUES (?, ?, 'hook-inject', 'delivered', ?, ?)", (mid, tv, ts + 30, ts + 60))
        for body, author, unit, ts in [
                ("Check the payment failure dashboard after release\nCompare a week before and after retries", claude, "ACME-101", at(3, 11)),
                ("Decide the search cache TTL\n5 vs 30 minutes, talk to the PM", SESSIONS[4][0], "ACME-104", at(3, 11)),
                ("Share CSV export usage at Friday retro", None, None, at(3, 9))]:
            conn.execute("INSERT INTO memo (body, author, work_unit_id, created_at) VALUES (?, ?, ?, ?)", (body, author, unit, ts))
        for key, value in [("prod_branch.shop-api", "main"), ("prod_branch.web-app", "main"),
                           ("prod_branch.infra", "title:PROD"), ("jira_url", "https://acme.atlassian.net/browse/"),
                           ("report_palette", "sage")]:
            store.set_setting(conn, key, value)
    conn.close()
    print(f"예시 데이터: {base}\n  export STONER_DB={base / 'stoner.db'} STONER_ROOT={code}")


if __name__ == "__main__":
    # build <폴더> : 예시 데이터 만들기 / run <폴더> <stoner 인자…> : 가짜 GitHub·Jira 조회를 켠 채로 stoner 명령 실행
    cmd, base = sys.argv[1], Path(sys.argv[2]).resolve()
    if cmd == "build":
        build(base)
    else:
        os.environ.update(STONER_DB=str(base / "stoner.db"), STONER_ROOT=str(base / "code"))
        install_fakes()
        from stoner import cli
        sys.argv = ["stoner", *sys.argv[3:]]
        cli.main()
