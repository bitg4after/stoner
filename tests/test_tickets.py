import pytest

from stoner import store, tickets
from stoner.external import Ticket


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    c = store.connect()
    with c:
        c.execute("INSERT INTO work_unit (id, ticket_key, origin, created_at, updated_at) VALUES ('DP-1', 'DP-1', 'ticket', 0, 0)")
    yield c
    c.close()


def test_judge_with_jira_uses_only_db_tickets(conn, monkeypatch):
    monkeypatch.setattr(tickets.shutil, "which", lambda name: "/bin/twg")
    judge = tickets.Judge(conn)
    assert judge.keys("docs: ADR-DOC-006 콘솔 task (DP-1)") == ["DP-1"]  # 문서 번호는 DB 에 없어서 무시
    assert judge.keys("fix: UTF-8 로 읽음 [DP-9]") == []  # 아직 확인 안 한 키는 다음 sync 까지 기다림


def test_judge_without_jira_uses_ticket_positions(conn, monkeypatch):
    monkeypatch.setattr(tickets.shutil, "which", lambda name: None)
    with conn:
        conn.execute("INSERT INTO ticket_check VALUES ('BAD-1', 0, 0)")
    judge = tickets.Judge(conn)
    assert judge.keys("[ENG-12_DEV] feat: 추가") == ["ENG-12"]
    assert judge.keys("feat(ENG-12): 추가") == ["ENG-12"]
    assert judge.keys("ENG-12: 추가") == ["ENG-12"]
    assert judge.keys("fix: 파일을 UTF-8 로 읽음") == []  # 문장 중간은 티켓 자리가 아님
    assert judge.keys("docs: ADR-DOC-006 정리") == []
    assert judge.keys("feature/ENG-7-login") == ["ENG-7"]  # 브랜치 이름
    assert judge.keys("[BAD-1] 확인했더니 없던 키") == []


def test_verify_saves_found_and_missing_but_not_failures(conn, monkeypatch):
    monkeypatch.setattr(tickets.shutil, "which", lambda name: "/bin/twg")
    calls = []

    def fake(keys):
        calls.append(keys)
        return {"DP-7": Ticket("DP-7", "로그인 수정", "진행 중", "indeterminate", "DP-100", "에픽", "인증 개선")}

    monkeypatch.setattr(tickets.external, "fetch_tickets", fake)
    with conn:
        assert tickets.verify(conn, {"DP-1", "DP-7", "UTF-8"}, 1000.0) == {"tickets_found": 1, "keys_rejected": 1}
    assert calls == [["DP-7", "UTF-8"]]  # 이미 아는 DP-1 은 묻지 않음
    assert conn.execute("SELECT title, parent_title FROM work_unit WHERE id = 'DP-7'").fetchone() == ("로그인 수정", "인증 개선")
    assert dict(conn.execute("SELECT key, found FROM ticket_check")) == {"DP-7": 1, "UTF-8": 0}
    with conn:
        assert tickets.verify(conn, {"UTF-8"}, 2000.0) == {}  # 확인한 지 7일 안 된 키는 다시 안 물음
    monkeypatch.setattr(tickets.external, "fetch_tickets", lambda keys: None)
    with conn:
        assert tickets.verify(conn, {"NEW-1"}, 3000.0) == {}
    assert conn.execute("SELECT COUNT(*) FROM ticket_check WHERE key = 'NEW-1'").fetchone() == (0,)  # 실패는 저장 안 함


def test_adf_text_keeps_headings_and_items_only():
    from stoner.external import adf_text
    doc = {"type": "doc", "content": [
        {"type": "heading", "content": [{"type": "text", "text": "[배경]"}]},
        {"type": "bulletList", "content": [
            {"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "현황 파악 어려움"}]}]},
            {"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "inlineCard", "attrs": {}}]}]}]},
        {"type": "mediaSingle", "content": [{"type": "media"}]}]}
    assert adf_text(doc) == "[배경]\n  - 현황 파악 어려움"
    assert adf_text(None) == ""


def test_descriptions_only_for_tickets_that_reached_dev_or_production(conn, monkeypatch):
    now = 10_000_000.0
    with conn:
        conn.execute("INSERT INTO work_unit (id, ticket_key, origin, created_at, updated_at) VALUES ('DP-2', 'DP-2', 'ticket', 0, 0)")
        conn.execute("INSERT INTO work_unit (id, ticket_key, origin, created_at, updated_at) VALUES ('DP-3', 'DP-3', 'ticket', 0, 0)")
        for url, uid, base, state in [("u1", "DP-1", "dev", "MERGED"), ("u2", "DP-2", "feature/x", "MERGED"),
                                      ("u3", "DP-3", "prod", "OPEN")]:
            conn.execute("INSERT INTO pull_request (url, repo, number, head, base, state, work_unit_id, first_seen_at, "
                         "updated_at) VALUES (?, 'r', 1, 'h', ?, ?, ?, 0, ?)", (url, base, state, uid, now))
    assert tickets.description_targets(conn, now) == ["DP-1", "DP-3"]  # 다른 작업 브랜치로만 머지된 DP-2 는 뺌
    monkeypatch.setattr(tickets.shutil, "which", lambda name: "/bin/twg")
    monkeypatch.setattr(tickets.external, "fetch_descriptions", lambda keys: {"DP-1": {"description": "[배경]\n  - 이유", "comments": "김: 확인함"}})
    assert tickets.refresh_descriptions(conn, now) == {"ticket_descriptions": 1}
    assert conn.execute("SELECT description FROM work_unit WHERE id = 'DP-1'").fetchone()[0] == "[배경]\n  - 이유"
    assert tickets.description_targets(conn, now + 60) == []  # 하루 안에는 다시 안 가져옴


def test_pr_text_strips_boilerplate_and_keeps_reviews_and_files():
    from stoner.external import _pr_text
    pr = {"body": "<!-- jira-link -->\n> **Jira**: [DP-1](x)\n\n조회 API 추가",
          "reviews": {"nodes": [{"author": {"login": "kim"}, "state": "CHANGES_REQUESTED", "body": "캐시\n빼주세요"},
                                {"author": {"login": "lee"}, "state": "APPROVED", "body": ""}]},
          "comments": {"nodes": [{"author": {"__typename": "Bot", "login": "github-actions"}, "body": "배포 완료"},
                                 {"author": {"login": "park"}, "body": "x" * 300}]},
          "reviewThreads": {"nodes": [{"comments": {"nodes": [{"author": {"login": "kim"}, "body": "이름 변경", "path": "a.py"}]}}]},
          "files": {"nodes": [{"path": "a.py", "additions": 10, "deletions": 2}]}}
    x = _pr_text(pr)
    assert x["body"] == "조회 API 추가"
    # 수정 요청 → 코드 줄 댓글 → 나머지 순, 봇 계정 댓글은 빼고 긴 댓글은 자름
    assert x["reviews"] == "kim(수정 요청): 캐시 / 빼주세요\nkim [a.py]: 이름 변경\npark: " + "x" * 200 + "…"
    assert x["files"] == "a.py +10 -2"


def test_pr_detail_targets_dev_and_production_only(conn, monkeypatch):
    now = 10_000_000.0
    with conn:
        for n, base, state, details_at, merged_at in [(1, "dev", "MERGED", None, None), (2, "feature/x", "MERGED", None, None),
                                                      (3, "prod", "OPEN", now - 60, None), (4, "prod", "MERGED", now - 600, now - 60)]:
            conn.execute("INSERT INTO pull_request (url, repo, number, head, base, state, work_unit_id, first_seen_at, "
                         "updated_at, details_at, merged_at) VALUES (?, 'r', ?, 'h', ?, ?, 'DP-1', 0, ?, ?, ?)",
                         (f"https://github.com/o/r/pull/{n}", n, base, state, now, details_at, merged_at))
    # 1: 처음 봄 · 2: 작업 브랜치 대상이라 뺌 · 3: 열렸지만 방금 읽음 · 4: 읽은 뒤 머지됨
    assert tickets.pr_detail_targets(conn, now) == {"o/r": [1, 4]}
    monkeypatch.setattr(tickets.shutil, "which", lambda name: "/bin/gh")
    monkeypatch.setattr(tickets.external, "fetch_pr_details",
                        lambda slug, numbers: {n: {"body": f"본문 {n}", "reviews": "", "files": "a.py +1 -0"} for n in numbers})
    assert tickets.refresh_pr_details(conn, now) == {"pr_details": 2}
    assert conn.execute("SELECT body, files FROM pull_request WHERE number = 4").fetchone() == ("본문 4", "a.py +1 -0")
    assert tickets.pr_detail_targets(conn, now + 60) == {}
