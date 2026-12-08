import json
import subprocess
import time
from pathlib import Path

import pytest

from stoner import digest, store, worklog


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    monkeypatch.setenv("STONER_LANG", "ko")
    c = store.connect()
    yield c
    c.close()


def git(repo: Path, *args, author="me@x.io"):
    env = {"GIT_AUTHOR_NAME": "n", "GIT_AUTHOR_EMAIL": author, "GIT_COMMITTER_NAME": "n",
           "GIT_COMMITTER_EMAIL": author, "PATH": "/usr/bin:/bin:/opt/homebrew/bin", "HOME": str(repo)}
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env).stdout


def make_repo(tmp_path) -> Path:
    """main → docs/DP-1 (문서 커밋, 키 없음) → feature/DP-2 (DP-1 위에서 시작) + 다른 사람 커밋."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "me@x.io")
    git(repo, "commit", "-q", "--allow-empty", "-m", "base")
    git(repo, "checkout", "-q", "-b", "docs/DP-1")
    git(repo, "commit", "-q", "--allow-empty", "-m", "docs: 배경 보강")
    git(repo, "checkout", "-q", "-b", "feature/DP-2")
    git(repo, "commit", "-q", "--allow-empty", "-m", "feat: 조회 API 추가")
    git(repo, "commit", "-q", "--allow-empty", "-m", "fix: 다른 사람 작업", author="other@x.io")
    git(repo, "commit", "-q", "--allow-empty", "-m", "chore: DP-1 후속 정리")  # 메시지의 키가 브랜치보다 우선
    return repo


def seed(conn, repo):
    with conn:
        for key, title, epic in (("DP-1", "문서 보강", "E-1"), ("DP-2", "조회 API", "E-1")):
            conn.execute("INSERT INTO work_unit (id, ticket_key, title, jira_status, jira_category, parent_key, "
                         "parent_title, origin, created_at, updated_at) VALUES (?, ?, ?, '진행 중', 'indeterminate', "
                         "?, '실시간 로그', 'ticket', 0, 0)", (key, key, title, epic))
        conn.execute("INSERT INTO worktree (path, repo, branch, work_unit_id, first_seen_at, last_seen_at) "
                     "VALUES (?, 'repo', 'feature/DP-2', 'DP-2', 0, 0)", (str(repo),))
        prs = [("https://gh/r/pull/1", 1, "dev", "MERGED", "DP-1"), ("https://gh/r/pull/2", 2, "prod", "OPEN", "DP-2"),
               ("https://gh/r/pull/3", 3, "dev", "CLOSED", "DP-2")]
        for url, n, base, state, uid in prs:
            conn.execute("INSERT INTO pull_request (url, repo, number, head, base, state, work_unit_id, first_seen_at, "
                         "updated_at, title) VALUES (?, 'r', ?, 'h', ?, ?, ?, 0, 0, ?)", (url, n, base, state, uid, f"PR {n}"))
            conn.execute("INSERT INTO event_log (ts, work_unit_id, kind, summary, payload, source) VALUES "
                         "(?, ?, 'pr_opened', 's', ?, 'sync')", (time.time() - 60, uid, json.dumps({"url": url})))
        conn.execute("INSERT INTO agent_session (session_id, agent, title, started_at, last_seen_at, last_prompt_at) "
                     "VALUES ('s1', 'codex', 'lag 급증 원인 확인', ?, ?, ?)", (time.time() - 100, time.time(), time.time()))


def test_build_groups_commits_by_owning_branch(conn, tmp_path):
    repo = make_repo(tmp_path)
    seed(conn, repo)
    now = time.time()
    data = worklog.build(conn, "weekly", now - 3600, now + 60, "이번 주", now)
    group, other = data["groups"]
    assert group["name"] == "실시간 로그" and other["name"] == "티켓 없는 작업"
    items = {w["id"]: w for w in group["items"]}
    # main 에서 만든 커밋은 티켓이 아니라 레포 작업으로
    assert [(w["title"], [c["subject"] for c in w["commits"]]) for w in other["items"]] == [("repo", ["base"])]
    # 키 없는 문서 커밋은 뒤에 딴 DP-2 가 아니라 만든 브랜치 DP-1 로, 다른 사람 커밋은 빠짐
    assert [c["text"] for c in items["DP-1"]["commits"]] == ["배경 보강", "DP-1 후속 정리"]
    assert [c["text"] for c in items["DP-2"]["commits"]] == ["조회 API 추가"]
    assert (items["DP-1"]["stage"], items["DP-2"]["stage"]) == ("dev 반영", "prod 리뷰 대기")
    # 머지는 '한 일', 열린 PR 은 open_now 에만, 닫힌 PR 은 안 나옴
    assert [p["number"] for p in items["DP-1"]["merged"]] == [1]
    assert items["DP-2"]["merged"] == [] and [p["number"] for p in items["DP-2"]["open_now"]] == [2]
    assert [s["title"] for s in data["talks"]] == ["lag 급증 원인 확인"]
    md = digest.render_work_markdown(data)
    assert "### `DP-1` 문서 보강 — 진행 중 · dev 반영" in md and "#3" not in md
    html = digest.render_work_html(data)
    assert html.startswith("<!doctype html>") and 'rel="icon" type="image/svg+xml" href="data:image/svg+xml,' in html
    assert '<button type="button" class="stone" data-mood="0"' in html and "const MSG" in html  # 돌 이스터에그


def test_summarize_fills_sentences_from_any_command(conn, tmp_path):
    repo = make_repo(tmp_path)
    seed(conn, repo)
    now = time.time()
    data = worklog.build(conn, "weekly", now - 3600, now + 60, "이번 주", now)
    reply = json.dumps({"summary": ["조회 API 를 만들었음", "문서를 보강했음"] + [f"줄 {i}" for i in range(5)],
                        "themes": [{"name": "조회 API", "items": ["DP-2"]}],
                        "items": {"DP-2": "API 추가함"}}, ensure_ascii=False)
    script = tmp_path / "fake.sh"
    script.write_text(f"cat > /dev/null; echo '앞말'; echo '{reply}'")
    assert worklog.summarize(data, f"sh {script}") is True
    assert data["summary"][:2] == ["조회 API 를 만들었음", "문서를 보강했음"] and len(data["summary"]) == 5  # 최대 5줄
    # 묶음은 에픽 그대로 (AI 가 주제를 보내도 바꾸지 않음)
    assert [(g["name"], [w["id"] for w in g["items"]]) for g in data["groups"]] == [
        ("실시간 로그", ["DP-1", "DP-2"]), ("티켓 없는 작업", ["repo:repo"])]
    assert next(w for w in data["groups"][0]["items"] if w["id"] == "DP-2")["what"] == "API 추가함"
    html = digest.render_work_html(data)
    assert "API 추가함" in html and '<details class="t">' in html and "<li>문서를 보강했음</li>" in html
    assert "- 조회 API 를 만들었음" in digest.render_work_markdown(data)
    script.write_text("cat > /dev/null; echo changed")  # 같은 입력이면 저장해 둔 결과를 다시 씀 (명령을 다시 안 부름)
    assert worklog.summarize(data, f"sh {script}") and data["summary"][0] == "조회 API 를 만들었음"
    other = tmp_path / "fake2.sh"
    other.write_text("cat > /dev/null; echo '{\"summary\": \"한 문단 요약\"}'")
    assert worklog.summarize(data, f"sh {other}") and data["summary"] == ["한 문단 요약"]  # 문단도 받음
    assert worklog.summarize(data, "exit 1") is False
    assert worklog.summarize(data, "echo not json") is False


def test_clean_and_noise():
    assert worklog.clean("[DP-1_DEV] feat(api): 조회 추가 [DP-1]") == "조회 추가"
    assert worklog.clean("fix: 이메일 일치 시에만 실행 (DP-55)") == "이메일 일치 시에만 실행"
    assert worklog.NOISE_RE.search(worklog.clean("[DP-9_DEV] chore: prod → dev 동기화"))


def test_status_and_ticket_views_with_progress_and_todo(conn, tmp_path):
    repo = make_repo(tmp_path)
    seed(conn, repo)
    with conn:  # 아직 손대지 않은 Jira 할 일 + 이미 손댄 할 일(DP-1, 목록에서 빠져야 함)
        conn.execute("INSERT INTO work_unit (id, ticket_key, title, origin, created_at, updated_at, todo) "
                     "VALUES ('DP-9', 'DP-9', '새 작업', 'ticket', 0, 0, 1)")
        conn.execute("UPDATE work_unit SET todo = 1 WHERE id = 'DP-1'")
    now = time.time()
    data = worklog.build(conn, "weekly", now - 3600, now + 60, "이번 주", now)
    items = {w["id"]: w for g in data["groups"] for w in g["items"]}
    # 요약 없이도 PR·커밋으로 완료·진행·할 것을 채움
    assert items["DP-1"]["done"] == ["dev 반영: PR 1"] and items["DP-1"]["todo"] == ["운영 반영 PR 올리기"]
    assert items["DP-2"]["doing"] == ["prod 리뷰 대기: PR 2"] and items["DP-2"]["todo"] == ["운영 PR 리뷰·머지"]
    assert [x["ticket"] for x in data["todo_tickets"]] == ["DP-9"]
    b = digest.buckets(data)
    assert b["done"] == [] and {w["id"] for w in b["doing"]} == {"DP-1", "DP-2", "repo:repo"}
    md = digest.render_work_markdown(data)
    # 주제별 작업 다음에 해야 할 일 표시
    # 해야 할 일: 열린 메모 → 진행 중인 티켓의 다음 할 일 → Jira 백로그
    assert md.index("## 실시간 로그 2") < md.index("## 티켓 없는 작업 1") < md.index("## 해야 할 일")
    assert md.index("### 열린 메모") < md.index("### 진행 중인 티켓의 다음 할 일") < md.index("### Jira 백로그")
    assert "- `DP-1` 문서 보강: 운영 반영 PR 올리기" in md and "- `DP-9` 새 작업" in md
    assert "- 해야 할 것: 운영 PR 리뷰·머지" in md
    # 요약이 돌려준 완료·진행·할 것 문장으로 바꿈
    reply = json.dumps({"summary": ["요약"], "items": {"DP-2": {"what": "API 추가함", "done": ["조회 API 추가"],
                                                               "doing": ["운영 PR 리뷰 대기"], "todo": ["운영 머지"]}}},
                       ensure_ascii=False)
    script = tmp_path / "fake.sh"
    script.write_text(f"cat > /dev/null; echo '{reply}'")
    assert worklog.summarize(data, f"sh {script}")
    # AI 가 남은 일을 바꿔 써도 남은 반영 단계는 그대로 두고, AI 것은 뒤에 덧붙임
    assert items["DP-2"]["done"] == ["조회 API 추가"] and items["DP-2"]["todo"] == ["운영 PR 리뷰·머지", "운영 머지"]
    data["days"] = [worklog.build(conn, "daily", now - 3600, now + 60, "오늘", now)]
    html = digest.render_work_html(data)
    assert 'data-period="d0"' in html and 'data-view="sessions"' in html
    assert html.index("열린 메모") < html.index("진행 중인 티켓의 다음 할 일") < html.index('<details class="fold">')
    from stoner import memo
    memo.add(conn, "배포 후 lag 확인\n대시보드 기준", ticket="DP-2")
    data = worklog.build(conn, "weekly", now - 3600, now + 60, "이번 주", now)
    assert "- #1 `DP-2` 배포 후 lag 확인" in digest.render_work_markdown(data)
    assert "대시보드 기준" in digest.render_work_html(data)


def test_sessions_by_ticket_and_by_session(conn, tmp_path):
    repo = make_repo(tmp_path)
    seed(conn, repo)
    now = time.time()
    with conn:  # s2 가 DP-2 worktree 에서 작업하고 PR #2 를 만듦 + 메모
        conn.execute("INSERT INTO agent_session (session_id, agent, title, started_at, last_seen_at, last_prompt_at) "
                     "VALUES ('s2', 'claude', '조회 API 구현', ?, ?, ?)", (now - 300, now - 10, now - 10))
        conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, touches, "
                     "worked_at) VALUES ('s2', ?, ?, ?, 3, ?)", (str(repo), now - 300, now - 10, now - 20))
        conn.execute("INSERT INTO session_pr VALUES ('s2', 'https://gh/r/pull/2', ?)", (now - 30,))
        conn.execute("INSERT INTO memo (body, author, created_at) VALUES ('캐시 빼기 검토', 's2', ?)", (now - 5,))
    data = worklog.build(conn, "weekly", now - 3600, now + 60, "이번 주", now)
    by_id = {x["id"]: x for x in data["sessions"]}
    assert [p["number"] for p in by_id["s2"]["prs"]] == [2] and by_id["s2"]["memos"] == ["캐시 빼기 검토"]
    assert [k["ticket"] for k in by_id["s2"]["tickets"]] == ["DP-2"]
    assert "s1" in by_id and by_id["s1"]["tickets"] == []  # 대화만 한 세션도 세션별에는 나옴
    item = next(w for g in data["groups"] for w in g["items"] if w["id"] == "DP-2")
    assert item["session_list"] == [{"id": "s2", "agent": "claude", "title": "조회 API 구현",
                                     "prs": [p for p in by_id["s2"]["prs"]]}]
    html = digest.render_work_html(data)
    assert 'data-view="sessions"' in html and "조회 API 구현" in html and "세션 1 · claude 1" in html
    assert "대화만 한 세션" in html  # 티켓·PR 없는 s1 은 접힌 묶음으로
    assert 'class="chip open" href="https://gh/r/pull/2"' in html
    md = digest.render_work_markdown(data)
    assert "## 세션 2" in md and "- [claude] 조회 API 구현 — DP-2 / PR [prod #2](https://gh/r/pull/2)" in md
    assert "- 대화만 한 세션 1개" in md


def test_summarize_keeps_computed_lists_when_ai_leaves_them_out(conn, tmp_path):
    repo = make_repo(tmp_path)
    seed(conn, repo)
    now = time.time()
    data = worklog.build(conn, "weekly", now - 3600, now + 60, "이번 주", now)
    reply = json.dumps({"summary": ["요약"], "items": {
        "DP-1": {"what": "문서 보강", "done": [], "doing": [], "todo_extra": []},
        "DP-2": {"what": "API", "todo_extra": ["캐시 제거 검토", "로그 확인", "세 번째는 잘림"]}}}, ensure_ascii=False)
    script = tmp_path / "fake.sh"
    script.write_text(f"cat > /dev/null; echo '{reply}'")
    assert worklog.summarize(data, f"sh {script}")
    items = {w["id"]: w for g in data["groups"] for w in g["items"]}
    assert items["DP-1"]["done"] == ["dev 반영: PR 1"] and items["DP-1"]["todo"] == ["운영 반영 PR 올리기"]
    assert items["DP-2"]["todo"] == ["운영 PR 리뷰·머지", "캐시 제거 검토", "로그 확인"]  # 덧붙이기는 2개까지


def test_summarize_reuses_unchanged_tickets_and_summary(conn, tmp_path):
    repo = make_repo(tmp_path)
    seed(conn, repo)
    now = time.time()
    script = tmp_path / "fake.sh"

    def run(reply, change=None):
        data = worklog.build(conn, "weekly", now - 3600, now + 60, "이번 주", now)
        if change:
            change(data)
        script.write_text(f"cat > /dev/null; echo '{json.dumps(reply, ensure_ascii=False)}'")
        assert worklog.summarize(data, f"sh {script}")
        return data, {w["id"]: w for g in data["groups"] for w in g["items"]}

    run({"summary": ["첫 요약"], "items": {"DP-1": {"what": "문서 첫 문장"}, "DP-2": {"what": "API 첫 문장"}}})

    def more_commits(data):  # DP-2 에 커밋이 하나 늘어남 (단계·PR 구성은 그대로)
        w = next(w for g in data["groups"] for w in g["items"] if w["id"] == "DP-2")
        w["commits"].append({**w["commits"][0], "text": "새 커밋"})
    data, items = run({"summary": ["새 요약"], "items": {"DP-1": {"what": "문서 새 문장"}, "DP-2": {"what": "API 새 문장"}}},
                      more_commits)
    assert items["DP-1"]["what"] == "문서 첫 문장"  # 입력이 그대로인 티켓은 예전 문장
    assert items["DP-2"]["what"] == "API 새 문장"   # 바뀐 티켓만 새로
    assert data["summary"] == ["첫 요약"]           # 단계·PR 구성이 그대로라 요약도 그대로


def test_slack_version_is_short_and_fixed(conn, tmp_path):
    repo = make_repo(tmp_path)
    seed(conn, repo)
    now = time.time()
    data = worklog.build(conn, "weekly", now - 3600, now + 60, "이번 주", now)
    text = digest.render_work_slack(data)
    assert text.startswith("*주간 report · 이번 주*")
    assert text.index("*실시간 로그 2*") < text.index("*티켓 없는 작업 1*") < text.index("*해야 할 일*")
    assert "• [리뷰 대기] `DP-2` 조회 API — prod 리뷰 대기" in text and "_Jira 백로그 0_" in text
    assert "커밋" not in text  # 커밋·PR 목록은 넣지 않음 (자세한 건 HTML)


def test_base_checkout_and_outside_repo_activity(conn, tmp_path):
    """기준 checkout(커밋 없는 레포)·작업 폴더 밖 레포에서 일한 것도 레포 작업으로: 세션·커밋 안 한 변경·커밋·PR."""
    import os
    from stoner import sync
    now = time.time()
    base = tmp_path / "bot"  # git init 만 한 레포, 기준 checkout 으로 기록됨
    base.mkdir()
    git(base, "init", "-q", "-b", "main")
    (base / "new.py").write_text("x")
    (base / "old.py").write_text("y")
    os.utime(base / "old.py", (now - 7200, now - 7200))  # 기간 전에 바뀐 파일은 빼
    (base / ".gitignore").write_text("*.log\n")
    (base / "run.log").write_text("z")  # 무시 파일은 빼
    os.utime(base / ".gitignore", (now - 7200, now - 7200))
    outside = tmp_path / "elsewhere" / "tool"  # worktree 로 기록되지 않은 레포 (작업 폴더 밖)
    outside.mkdir(parents=True)
    git(outside, "init", "-q", "-b", "main")
    git(outside, "config", "user.email", "me@x.io")
    git(outside, "commit", "-q", "--allow-empty", "-m", "base")
    git(outside, "checkout", "-q", "-b", "feat/x")
    git(outside, "commit", "-q", "--allow-empty", "-m", "feat: 첨부 보내기")
    with conn:
        conn.execute("INSERT INTO worktree (path, repo, branch, work_unit_id, first_seen_at, last_seen_at, is_base) "
                     "VALUES (?, 'bot', 'main', 'untracked:bot', 0, 0, 1)", (str(base),))
        for sid, title, path in (("s3", "봇 설계", base), ("s4", "툴 개선", outside), ("s5", None, base)):
            conn.execute("INSERT INTO agent_session (session_id, agent, title, started_at, last_seen_at, last_prompt_at) "
                         "VALUES (?, 'claude', ?, ?, ?, ?)", (sid, title, now - 300, now - 10, now - 10))
            conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, touches, "
                         "worked_at) VALUES (?, ?, ?, ?, 2, ?)", (sid, str(path), now - 300, now - 10, now - 20))
        conn.execute("INSERT INTO session_pr VALUES ('s4', 'https://github.com/o/tool/pull/7', ?)", (now - 30,))
        sync.session_prs(conn, now, fetch=lambda url: {
            "number": 7, "title": "feat: 첨부 보내기", "state": "MERGED", "baseRefName": "main", "headRefName": "feat/x",
            "createdAt": "2026-01-01T00:00:00Z", "mergedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 25))})
    data = worklog.build(conn, "daily", now - 3600, now + 60, "오늘", now)
    items = {w["id"]: w for g in data["groups"] for w in g["items"]}
    bot, tool = items["repo:bot"], items["repo:tool"]
    assert bot["files"] == ["new.py"] and bot["commits"] == [] and bot["doing"] == ["커밋 안 한 변경: 파일 1개"]
    assert [x["id"] for x in bot["session_list"]] == ["s3"] and bot["sessions"] == ["봇 설계"]  # 제목 없는 s5 는 안 늘어놓음
    assert sorted(c["text"] for c in tool["commits"]) == ["base", "첨부 보내기"]
    assert [p["number"] for p in tool["merged"]] == [7] and tool["stage"] == "머지됨"
    by_id = {x["id"]: x for x in data["sessions"]}
    assert [k["id"] for k in by_id["s4"]["tickets"]] == ["repo:tool"] and [p["number"] for p in by_id["s4"]["prs"]] == [7]
    assert data["talks"] == []  # 레포에서 일한 세션은 대화만 한 세션이 아님
    html = digest.render_work_html(data)
    assert "커밋 안 한 변경 파일 1개" in html and "<code>new.py</code>" in html
    assert "- 커밋 안 한 변경 파일 1개: `new.py`" in digest.render_work_markdown(data)


def test_session_prs_fill_missing_and_follow_open(conn):
    from stoner import sync
    now = time.time()
    states = {"https://github.com/o/r/pull/1": "OPEN", "https://github.com/o/r/pull/2": "OPEN"}
    calls = []

    def fetch(url):
        calls.append(url)
        n = int(url.rsplit("/", 1)[1])
        return {"number": n, "title": f"PR {n}", "state": states[url], "baseRefName": "main",
                "headRefName": "feature/DP-2" if n == 2 else "fix/y", "createdAt": None, "mergedAt": None, "updatedAt": "2026-01-01T00:00:00Z"}

    with conn:
        conn.execute("INSERT INTO worktree (path, repo, branch, work_unit_id, first_seen_at, last_seen_at) "
                     "VALUES ('/w', 'r', 'feature/DP-2', 'DP-2', 0, 0)")
        for url in states:
            conn.execute("INSERT INTO session_pr VALUES ('s', ?, ?)", (url, now))
        conn.execute("INSERT INTO session_pr VALUES ('s', 'https://github.com/o/r/pull/9', ?)", (now - 30 * 86400,))
        assert sync.session_prs(conn, now, fetch) == {"session_pr": 2}  # 오래된 #9 는 조회 안 함
    rows = dict(conn.execute("SELECT number, work_unit_id FROM pull_request").fetchall())
    assert rows == {1: "repo:r", 2: "DP-2"}  # 브랜치가 worktree 에 있으면 그 작업 단위
    assert conn.execute("SELECT DISTINCT github_updated_at FROM pull_request").fetchall() == [(1767225600,)]
    calls.clear()
    states["https://github.com/o/r/pull/1"] = "MERGED"
    with conn:
        assert sync.session_prs(conn, now, fetch) == {"pr_merged": 1}
    assert calls == ["https://github.com/o/r/pull/1"]  # 작업 단위가 있는 PR 은 worktree 스캔이 맡음
    calls.clear()
    with conn:
        assert sync.session_prs(conn, now, fetch) == {}
    assert calls == []  # 끝난 PR 은 다시 안 봄


def test_session_prs_refreshes_old_open_pr_of_spawned_worker(conn):
    from stoner import sync, tabs

    now = time.time()
    old = now - 30 * 86400
    url = "https://github.com/o/r/pull/9"
    with conn:
        tabs.record_work(conn, "worker", old)
        conn.execute("INSERT INTO session_pr VALUES ('worker', ?, ?)", (url, old))
        conn.execute("INSERT INTO pull_request (url, repo, number, head, base, state, work_unit_id, first_seen_at, updated_at) "
                     "VALUES (?, 'r', 9, 'fix/y', 'main', 'OPEN', 'repo:r', ?, ?)", (url, old, old))
        assert sync.session_prs(conn, now, fetch=lambda _: {
            "number": 9, "title": "PR 9", "state": "MERGED", "baseRefName": "main", "headRefName": "fix/y",
        }) == {"pr_merged": 1}


def test_session_prs_fetches_before_writing(conn):
    """gh 조회(네트워크) 중에는 쓰기 트랜잭션이 없어야 함: sync 가 `with conn:` 으로 감싸므로 첫 INSERT 뒤에 조회하면
    PR 수만큼 쓰기 잠금을 쥐어 listen·send 가 'database is locked' 로 실패함 (2026-12-06)."""
    from stoner import sync
    now = time.time()
    in_tx = []

    def fetch(url):
        in_tx.append(conn.in_transaction)
        n = int(url.rsplit("/", 1)[1])
        return {"number": n, "title": "t", "state": "OPEN", "baseRefName": "main", "headRefName": f"b{n}",
                "createdAt": None, "mergedAt": None, "updatedAt": None}

    with conn:
        for n in (1, 2, 3):
            conn.execute("INSERT INTO session_pr VALUES ('s', ?, ?)", (f"https://github.com/o/r/pull/{n}", now))
    with conn:
        assert sync.session_prs(conn, now, fetch) == {"session_pr": 3}
    assert in_tx == [False, False, False]


def test_session_prs_late_stale_fetch_does_not_revert_or_duplicate(conn):
    """리뷰 #177 ②: 두 sync 가 같은 PR 을 처음 보고, 뒤에 시작한 쪽이 먼저 MERGED 를 씀. 늦게 돌아온 OPEN 결과는
    상태를 되돌리지 않고 생성 이벤트도 다시 붙이지 않음."""
    from stoner import sync
    now = time.time()
    url = "https://github.com/o/r/pull/7"

    def pr(state, updated):
        return {"number": 7, "title": "t", "state": state, "baseRefName": "main", "headRefName": "b7",
                "createdAt": None, "mergedAt": None, "updatedAt": updated}

    with conn:
        conn.execute("INSERT INTO session_pr VALUES ('s', ?, ?)", (url, now))
    other = store.connect()

    def slow_fetch(u):  # 조회하는 동안 다른 sync 가 더 새 결과를 저장
        with other:
            sync.session_prs(other, now, lambda _: pr("MERGED", "2026-12-06T02:00:00Z"))
        return pr("OPEN", "2026-12-06T01:00:00Z")

    with conn:
        sync.session_prs(conn, now, slow_fetch)
    assert conn.execute("SELECT state FROM pull_request WHERE url = ?", (url,)).fetchone()[0] == "MERGED"
    assert conn.execute("SELECT COUNT(*) FROM event_log WHERE kind = 'pr_opened'").fetchone()[0] == 1


# ---------- 묶음(목표·태그·에픽)과 지금 상태(할 일표 우선) ----------

DAY = 86400


def unit(conn, uid, title, *, epic=None, category="indeterminate", path=None, worked=None, sid=None, branch=None):
    """작업 단위 + (path 를 주면) worktree + (worked 를 주면) 그 시각에 거기서 일한 세션."""
    ticket = None if uid.startswith(("untracked:", "repo:")) else uid
    conn.execute("INSERT INTO work_unit (id, ticket_key, title, jira_status, jira_category, parent_key, parent_title, "
                 "origin, created_at, updated_at) VALUES (?, ?, ?, '-', ?, ?, ?, ?, 0, 0)",
                 (uid, ticket, title, category, epic, epic and f"에픽 {epic}", "ticket" if ticket else "untracked"))
    if path:
        conn.execute("INSERT INTO worktree (path, repo, branch, work_unit_id, first_seen_at, last_seen_at) "
                     "VALUES (?, 'r', ?, ?, 0, 0)", (path, branch or uid, uid))
    if worked is not None:
        sid = sid or f"s-{uid}"
        conn.execute("INSERT OR IGNORE INTO agent_session (session_id, agent, title, started_at, last_seen_at) "
                     "VALUES (?, 'claude', ?, ?, ?)", (sid, f"{title} 작업", worked - 60, worked))
        conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, worked_at) "
                     "VALUES (?, ?, ?, ?, ?)", (sid, path, worked - 60, worked, worked))


def pr(conn, uid, n, base, state, created, merged=None):
    url = f"https://gh/r/pull/{n}"
    conn.execute("INSERT INTO pull_request (url, repo, number, head, base, state, work_unit_id, first_seen_at, "
                 "updated_at, title, created_at, merged_at) VALUES (?, 'r', ?, 'h', ?, ?, ?, ?, ?, ?, ?, ?)",
                 (url, n, base, state, uid, created, created, f"PR {n}", created, merged))


def items_of(data):
    return {w["id"]: w for g in data["groups"] for w in g["items"]}


def test_now_state_follows_task_board_and_recent_activity(conn):
    from stoner import tasks
    now = time.time()
    start, end = now - 6 * DAY, now + 60
    with conn:
        unit(conn, "DP-10", "결정 대기", path="/w/10", worked=now - 5 * DAY, sid="a")
        unit(conn, "DP-11", "커밋 없는 새 작업", path="/w/11", worked=now - 3600, sid="b")
        unit(conn, "DP-12", "dev 반영 후 조용함", path="/w/12")
        pr(conn, "DP-12", 12, "dev", "MERGED", now - 5 * DAY, merged=now - 5 * DAY)
        unit(conn, "DP-13", "리뷰 대기", path="/w/13")
        pr(conn, "DP-13", 13, "main", "OPEN", now - 4 * DAY)
        pr(conn, "DP-13", 14, "dev", "MERGED", now - 4 * DAY, merged=now - 4 * DAY)
        unit(conn, "DP-14", "방금 커밋", path="/w/14", worked=now - 600)
        pr(conn, "DP-14", 15, "prod", "MERGED", now - 600, merged=now - 600)
        tasks.add(conn, "#10 결정 받기", now - 6 * DAY, owner="a", state="waiting-user", next_step="배포일 확정")
        tasks.add(conn, "새 작업 시작", now - 2 * DAY, owner="b")
        tasks.add(conn, "RDS binlog 켜기", now - DAY, owner="c", state="waiting-user")  # 작업한 worktree 없음
        tasks.add(conn, "끝난 옛 일", now - 30 * DAY, owner="d", state="done")
        conn.execute("UPDATE task SET done_at = ? WHERE title = '끝난 옛 일'", (now - 20 * DAY,))
    data = worklog.build(conn, "weekly", start, end, "이번 주", now)
    items = items_of(data)
    got = {u: items[u]["now"] for u in ("DP-10", "DP-11", "DP-12", "DP-13", "DP-14")}
    assert got == {"DP-10": "ask", "DP-11": "doing", "DP-12": "stalled", "DP-13": "review", "DP-14": "doing"}
    # 커밋·PR 없이 할 일만 있는 작업도 나옴 (할 일 줄 → 그 세션이 만진 작업, 없으면 할 일 자체가 항목)
    assert [k["next_step"] for k in items["DP-10"]["tasks"]] == ["배포일 확정"]
    alone = [w for w in items.values() if w["id"].startswith("task:")]
    assert [(w["title"], w["now"]) for w in alone] == [("RDS binlog 켜기", "ask")]
    assert not any(w["title"] == "끝난 옛 일" for w in items.values())  # 기간 전에 끝난 할 일은 빠짐
    assert items["DP-12"]["stage"] == "dev 반영"  # 반영 단계는 배지로 그대로


def test_task_links_only_work_after_it_was_made(conn):
    """같은 세션을 다른 일에 다시 쓴 경우: 할 일을 만들기 전에 만진 worktree 는 그 할 일 작업이 아님."""
    from stoner import tasks
    now = time.time()
    with conn:
        unit(conn, "DP-20", "예전 작업", path="/w/20", worked=now - 3 * DAY - 1, sid="a")
        pr(conn, "DP-20", 20, "dev", "MERGED", now - 3 * DAY - 1, merged=now - 3 * DAY - 1)
        tasks.add(conn, "새 요청", now - DAY, owner="a", state="waiting-user")
    items = items_of(worklog.build(conn, "weekly", now - 6 * DAY, now + 60, "이번 주", now))
    assert items["DP-20"]["tasks"] == [] and items["DP-20"]["now"] == "stalled"
    assert [w["title"] for w in items.values() if w["id"].startswith("task:")] == ["새 요청"]


def test_closed_ticket_is_done_and_old_open_pr_is_left_for_checks(conn):
    now = time.time()
    with conn:
        unit(conn, "DSCI-1", "Jira 완료", path="/w/d1", category="done")
        pr(conn, "DSCI-1", 31, "main", "OPEN", now - 20 * DAY)
        pr(conn, "DSCI-1", 32, "dev", "MERGED", now - DAY, merged=now - DAY)
        unit(conn, "DP-30", "오래 열린 PR", path="/w/30")
        pr(conn, "DP-30", 33, "main", "OPEN", now - 30 * DAY)
        pr(conn, "DP-30", 34, "dev", "MERGED", now - 2 * DAY, merged=now - 2 * DAY)
    data = worklog.build(conn, "weekly", now - 6 * DAY, now + 60, "이번 주", now)
    items = items_of(data)
    assert items["DSCI-1"]["now"] == "done" and items["DSCI-1"]["open_now"] == []
    assert items["DP-30"]["open_now"] == [] and items["DP-30"]["stage"] == "dev 반영"  # 30일 된 PR 은 안 붙임
    assert "이전부터 열린 PR 2건" in digest.render_work_html(data)


def test_weekly_pr_activity_uses_github_time_and_deduplicates_checks(conn):
    now = time.time()
    with conn:
        unit(conn, "DP-21", "이번 주 리뷰 재개", path="/w/21")
        pr(conn, "DP-21", 21, "main", "OPEN", now - 30 * DAY)
        conn.execute("UPDATE pull_request SET github_updated_at = ? WHERE number = 21", (now - DAY,))
        pr(conn, "DP-21", 22, "main", "OPEN", now - 8 * DAY)
        pr(conn, "DP-21", 23, "main", "OPEN", now - 30 * DAY)
        conn.execute("UPDATE pull_request SET title = '같은 PR' WHERE number IN (22, 23)")
        conn.execute("UPDATE pull_request SET updated_at = ?", (now,))
        pr(conn, "DP-21", 24, "main", "MERGED", now - 9 * DAY, merged=now - DAY)
    data = worklog.build(conn, "weekly", now - 6 * DAY, now + 60, "이번 주", now)
    w = items_of(data)["DP-21"]
    assert w["now"] == "review" and [p["number"] for p in w["open_now"]] == [21]
    assert [(p["number"], p["new"]) for p in data["stale_prs"]] == [(22, True)]
    assert "오래 열린 PR 1건" in digest.render_work_html(data)
    past = worklog.build(conn, "weekly", now - 13 * DAY, now - 6 * DAY, "지난주", now)
    assert [p["number"] for p in items_of(past)["DP-21"]["open_now"]] == [22, 24]
    assert not any(p["number"] == 21 for w in items_of(past).values() for p in w["open_now"])


def test_weekly_task_board_lanes_and_summary_signature(conn):
    from stoner import tasks
    now = time.time()
    start, end = now - 6 * DAY, now + 60
    with conn:
        unit(conn, "DP-31", "다음 일 대기", path="/w/31", worked=now - DAY, sid="lane")
        tid = tasks.add(conn, "레인 확인", now - 2 * DAY, owner="lane")
        conn.execute("UPDATE agent_session SET last_prompt_at = ?, turn_ended_at = ? WHERE session_id = 'lane'",
                     (now - 6000, now - 5000))
    data = worklog.build(conn, "weekly", start, end, "이번 주", now)
    assert items_of(data)["DP-31"]["now"] == "stalled"
    with conn:
        tasks.update(conn, tid, now, state="waiting-session", next_step="회신 확인")
    changed = worklog.build(conn, "weekly", start, end, "이번 주", now)
    assert items_of(changed)["DP-31"]["now"] == "waiting"
    assert items_of(changed)["DP-31"]["todo"][0] == "회신 확인"
    assert worklog._signature(data) != worklog._signature(changed)


def test_completed_requests_keep_tags_and_fold_other_rows(conn):
    from stoner import tags, tasks
    now = time.time()
    with conn:
        tags.define(conn, "infra", "인프라", now)
        tagged = tasks.add(conn, "태그 있는 완료 요청", now - 600, state="done")
        plain = tasks.add(conn, "기타 완료 요청", now - 610, state="done")
        tags.add_task(conn, tagged, ["infra"], now, "cli")
    data = worklog.build(conn, "weekly", now - DAY, now + 60, "이번 주", now)
    assert items_of(data)[f"task:{tagged}"]["now"] == "done"
    assert data["completed_requests"] == [{"id": plain, "title": "기타 완료 요청"}]
    assert 'class="fold"><summary><h3>그 밖의 완료 요청 1건' in digest.render_work_html(data)
    assert "그 밖의 완료 요청 1건" in digest.render_work_slack(data)


def test_noise_repo_items_and_dev_pairs(conn):
    now = time.time()
    with conn:
        conn.execute("INSERT INTO worktree (path, repo, branch, work_unit_id, first_seen_at, last_seen_at, is_base) "
                     "VALUES ('/w/.bare', '.bare', 'main', 'untracked:/w/.bare', 0, 0, 1)")
        conn.execute("INSERT INTO agent_session (session_id, agent, title, started_at, last_seen_at, last_prompt_at) "
                     "VALUES ('s9', 'claude', '기준 checkout 대화', ?, ?, ?)", (now - 600, now, now))
        conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, worked_at) "
                     "VALUES ('s9', '/w/.bare', ?, ?, ?)", (now - 600, now, now - 60))
        unit(conn, "untracked:/w/stoner-tag", "stoner-tag", path="/w/stoner-tag", worked=now - 600, branch="feat/tag")
        unit(conn, "untracked:/w/stoner-tag-dev", "stoner-tag-dev", path="/w/stoner-tag-dev", worked=now - 300,
             branch="feat/tag-dev")
        pr(conn, "untracked:/w/stoner-tag", 41, "main", "MERGED", now - 600, merged=now - 500)
        pr(conn, "untracked:/w/stoner-tag-dev", 42, "dev", "MERGED", now - 300, merged=now - 200)
    data = worklog.build(conn, "weekly", now - 6 * DAY, now + 60, "이번 주", now)
    items = items_of(data)
    assert "repo:.bare" not in items  # 커밋·PR·변경 파일 없는 레포 항목은 빼고 세션에만
    assert "s9" in {x["id"] for x in data["sessions"]}
    assert "untracked:/w/stoner-tag-dev" not in items  # dev 짝 worktree 는 한 항목으로
    assert sorted(p["number"] for p in items["untracked:/w/stoner-tag"]["merged"]) == [41, 42]


def test_groups_goal_then_tag_then_epic(conn):
    from stoner import goals, tags, tasks
    now = time.time()
    with conn:
        for name in ("sentinel", "infra", "idle-topic"):
            tags.define(conn, name, f"{name} 설명", now)
        goals.add(conn, "sentinel", "태그 이벤트가 prod 에서 돈다", "2099-01-01", ["prod 배포", "모니터 확인"], now)
        goals.add(conn, "idle-topic", "이번 주 손 안 댄 목표", "2099-01-01", ["무언가"], now)
        unit(conn, "DP-1", "이벤트 발행", epic="E-1", path="/w/1", worked=now - 600)
        unit(conn, "DP-2", "인프라 정리", epic="E-1", path="/w/2", worked=now - 600)
        unit(conn, "DP-3", "에픽만", epic="E-1", path="/w/3", worked=now - 600)
        unit(conn, "untracked:/w/x", "x", path="/w/x", worked=now - 600)
        for uid, n in (("DP-1", 1), ("DP-2", 2), ("DP-3", 3), ("untracked:/w/x", 4)):
            pr(conn, uid, n, "dev", "MERGED", now - 600, merged=now - 500)
        # 묶음은 하나만: 열린 목표의 태그가 먼저, 그다음 손 태그 (자동 branch 태그는 정의 안 된 이름이라 묶음 안 됨)
        for uid, tag, source, at in (("DP-1", "sentinel", "cli", 1), ("DP-2", "r", "branch", 0),
                                     ("DP-2", "infra", "cli", 1), ("DP-2", "sentinel", "msg:x", 2)):
            conn.execute("INSERT INTO work_tag (work_unit_id, tag, source, created_at) VALUES (?, ?, ?, ?)",
                         (uid, tag, source, at))
        k = tasks.add(conn, "알림 채널 정하기", now - 600, owner="nobody", state="waiting-user")
        tags.add_task(conn, k, ["infra"], now, "cli")
    data = worklog.build(conn, "weekly", now - 6 * DAY, now + 60, "이번 주", now)
    got = [(g["kind"], g["name"], [w["id"] for w in g["items"]]) for g in data["groups"]]
    assert got[0] == ("goal", "#idle-topic", []) and got[1][:2] == ("goal", "#sentinel")
    assert sorted(got[1][2]) == ["DP-1", "DP-2"]  # DP-2 는 #infra 도 있지만 목표 묶음 하나에만
    assert got[2][:2] == ("tag", "#infra") and len(got[2][2]) == 1 and got[2][2][0].startswith("task:")
    assert got[3] == ("epic", "에픽 E-1", ["DP-3"]) and got[4][0] == "other"
    goal_head = "\n".join(data["groups"][1]["head"])
    assert "핵심 결과 0/2" in goal_head and "바라는 상태: 태그 이벤트가 prod 에서 돈다" in goal_head
    assert "작업 1" in data["groups"][2]["head"][0]  # 태그 묶음 머리는 작업량
    assert data["groups"][2]["items"][0]["now"] == "ask"  # 묶음 안은 확인 필요가 먼저
    # 요일 보기처럼 빈 목표를 빼고 만들 수도 있음
    lean = worklog.build(conn, "daily", now - 6 * DAY, now + 60, "오늘", now, empty_goals=False)
    assert "#idle-topic" not in [g["name"] for g in lean["groups"]]
    md = digest.render_work_markdown(data)
    assert md.index("## #sentinel 2") < md.index("## #infra 1") < md.index("## 에픽 E-1 1")
    assert "### `DP-1` 이벤트 발행 — 진행 중 · dev 반영" in md and "- 할 일: #" in md
    html = digest.render_work_html(data)
    assert 'class="now ask"' in html and "핵심 결과 0/2" in html
    slack = digest.render_work_slack(data)
    assert slack.index("*#sentinel 2*") < slack.index("*#infra 1*") and "• [진행 중] `DP-1` 이벤트 발행 — dev 반영" in slack
    slim = worklog._slim(data)
    assert slim["groups"][1]["group"] == "#sentinel" and slim["groups"][1]["kind"] == "goal"
    assert {it["now"] for g in slim["groups"] for it in g["items"]} >= {"doing", "ask"}
