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
    assert "### `DP-1` 문서 보강 — dev 반영  · 실시간 로그" in md and "#3" not in md  # 주제는 줄 끝 표시로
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
    # 완료 → 진행 중 → 시작해야 할 일 순, 티켓은 한 번만 나오고 그 안에 완료·진행·할 것
    # 해야 할 일: 열린 메모 → 진행 중인 티켓의 다음 할 일 → Jira 백로그
    assert md.index("## 완료한 일") < md.index("## 진행 중인 일") < md.index("## 해야 할 일")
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
    assert text.index("*완료한 일 0*") < text.index("*진행 중인 일 3*") < text.index("*해야 할 일*")
    assert "• `DP-2` 조회 API — prod 리뷰 대기" in text and "_Jira 백로그 0_" in text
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
                "headRefName": "feature/DP-2" if n == 2 else "fix/y", "createdAt": None, "mergedAt": None}

    with conn:
        conn.execute("INSERT INTO worktree (path, repo, branch, work_unit_id, first_seen_at, last_seen_at) "
                     "VALUES ('/w', 'r', 'feature/DP-2', 'DP-2', 0, 0)")
        for url in states:
            conn.execute("INSERT INTO session_pr VALUES ('s', ?, ?)", (url, now))
        conn.execute("INSERT INTO session_pr VALUES ('s', 'https://github.com/o/r/pull/9', ?)", (now - 30 * 86400,))
        assert sync.session_prs(conn, now, fetch) == {"session_pr": 2}  # 오래된 #9 는 조회 안 함
    rows = dict(conn.execute("SELECT number, work_unit_id FROM pull_request").fetchall())
    assert rows == {1: "repo:r", 2: "DP-2"}  # 브랜치가 worktree 에 있으면 그 작업 단위
    calls.clear()
    states["https://github.com/o/r/pull/1"] = "MERGED"
    with conn:
        assert sync.session_prs(conn, now, fetch) == {"pr_merged": 1}
    assert calls == ["https://github.com/o/r/pull/1"]  # 작업 단위가 있는 PR 은 worktree 스캔이 맡음
    calls.clear()
    with conn:
        assert sync.session_prs(conn, now, fetch) == {}
    assert calls == []  # 끝난 PR 은 다시 안 봄
