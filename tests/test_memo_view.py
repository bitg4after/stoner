"""메모 표시: 여러 줄 메모의 '+N줄' 표시, 한 건 전체 보기(--show), 터미널 폭에 맞춘 줄 접기, top 상세의 본문 접기."""
import sys

import pytest

from stoner import cli, digest, mcp_server, memo, store, top

NOW = 1_800_000_000.0
BODY = "PR #41 리뷰 — merge 비권장\n고칠 것: (1) 허용 목록에서 빼기 (2) 읽기 하위 명령만 남기기\n\n사소: 백틱 3개"


@pytest.fixture
def conn():
    c = store.connect()
    yield c
    c.close()


def test_lists_show_the_title_and_body_line_count(conn):
    multi, single = memo.get(conn, memo.add(conn, BODY, NOW)), memo.get(conn, memo.add(conn, "한 줄", NOW))
    assert memo.line(multi, NOW).endswith("PR #41 리뷰 — merge 비권장  (+3줄)")
    assert "+" not in memo.line(single, NOW)
    for listed in (memo.listing([multi, single], NOW), memo.by_kind(conn, NOW)):
        assert "PR #41 리뷰 — merge 비권장  (+3줄)" in listed
        assert "사소" not in listed



def test_wrap_folds_by_display_width_and_keeps_indent():
    out = memo.wrap("    가나다 라마바 사아자 차카타 파하", 20)
    assert out == ["    가나다 라마바", "    사아자 차카타", "    파하"]
    assert all(memo._text_width(x) <= 20 for x in out)
    assert memo.wrap("짧음", 20) == ["짧음"] and memo.wrap("아주 긴 글 " * 5, 6) == ["아주 긴 글 " * 5]  # 너무 좁으면 그대로
    assert memo.wrap("a" * 25, 10) == ["a" * 10, "a" * 10, "a" * 5]                               # 공백이 없으면 폭에서 끊음
    assert memo.wrap("· #1 제목 하나 둘 셋 넷 다섯", 16, "    ") == ["· #1 제목 하나", "    둘 셋 넷", "    다섯"]


def test_full_shows_whole_body_with_line_breaks(conn):
    m = memo.get(conn, memo.add(conn, BODY, NOW - 120, author="sess-1234567", ticket="DP-1", kind="pending"))
    out = memo.full(m, NOW)
    head, blank, *body = out.split("\n")
    assert head == "#1 · 열림 · 남김 2분 전 · 종류 pending · 작업 DP-1 · 남긴 세션 sess-123" and blank == ""
    title, first, gap, label, *rest = body
    assert (title, gap, label) == ("제목", "", "본문")
    assert [first, *rest] == BODY.split("\n")
    assert max(map(memo._text_width, memo.full(m, NOW, cols=30).split("\n")[2:])) <= 30
    memo.done(conn, m.id, NOW)
    assert "끝남" in memo.full(memo.get(conn, m.id), NOW + 60)


def test_cli_show_and_list(conn, monkeypatch, capsys):
    mid = memo.add(conn, BODY, NOW)
    monkeypatch.setattr(sys, "argv", ["stoner", "memo", "--show", str(mid)])
    cli.main()
    assert capsys.readouterr().out.endswith("제목\n" + BODY.replace("\n", "\n\n본문\n", 1) + "\n")
    monkeypatch.setattr(sys, "argv", ["stoner", "memo"])       # 파이프(터미널 아님): 접지 않고 줄 그대로
    cli.main()
    out = capsys.readouterr().out
    assert "PR #41 리뷰 — merge 비권장  (+3줄)" in out and "고칠 것" not in out
    monkeypatch.setattr(sys, "argv", ["stoner", "memo", "--show", "999"])
    with pytest.raises(SystemExit, match="메모 #999 없음"):
        cli.main()


def test_ticket_key_at_title_start_is_shown_once(conn):
    mid = memo.add(conn, "[DP-1374] 배포 확인\n본문", NOW, ticket="DP-1374")
    line = memo.line(memo.get(conn, mid), NOW)
    assert "[DP-1374] 배포 확인" in line and line.count("DP-1374") == 1


def test_mcp_confirmation_and_list_show_body_count_with_full_text_available_by_id(conn):
    assert mcp_server.call("memo", dict(zip(("title", "body"), BODY.split("\n", 1)))).endswith("(+3줄)")
    listed = mcp_server.call("memos", {})
    assert "+3줄" in listed and "사소" not in listed
    assert "사소: 백틱 3개" in mcp_server.call("memos", {"id": 1})
    assert mcp_server.call("memo_done", {"id": 1}).endswith("(+3줄)")


def test_top_marks_more_lines_and_wraps_detail_body(conn):
    long_line = "긴 줄 " * 40
    mid = memo.add(conn, f"제목\n{long_line}\n끝", NOW)
    sections = top.frame(conn, NOW, "/r")
    item = next(i for s in sections if s.title == "메모" for i in s.items if i.kind == "memo")
    assert "제목  (+2줄)" in item.text
    _, plain = top.detail(conn, "memo", str(mid), NOW, "/r")
    assert long_line.strip() in [x.strip() for x in plain if isinstance(x, str)]   # 폭을 모르면 줄 그대로
    _, lines = top.detail(conn, "memo", str(mid), NOW, "/r", cols=40)
    body = lines[next(i for i, x in enumerate(lines) if isinstance(x, top.Item) and x.text == "본문") + 1:]
    assert len(body) > 3 and all(top.width(x) <= 40 for x in body) and body[-1] == "끝"
    assert "".join(body[:-1]).replace(" ", "") == long_line.replace(" ", "")


def test_cli_title_on_create_and_edit(conn, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["stoner", "memo", "--title", "릴리스 확인", "list"])
    cli.main()
    assert memo.get(conn, 1).body == "릴리스 확인\nlist"
    monkeypatch.setattr(sys, "argv", ["stoner", "memo", "--edit", "1", "--title", "배포 점검", "첫 줄\n둘째 줄"])
    cli.main()
    assert memo.get(conn, 1).body == "배포 점검\n첫 줄\n둘째 줄"
    legacy = "긴" * 81  # 제목 없는 새 메모는 거절 (예전처럼 긴 한 줄로 남지 않음)
    monkeypatch.setattr(sys, "argv", ["stoner", "memo", legacy])
    with pytest.raises(SystemExit, match="제목 필수"):
        cli.main()
    assert memo.get(conn, 2) is None


def test_mcp_title_and_long_untitled_memo(conn):
    assert "점검  (+1줄)" in mcp_server.call("memo", {"title": "점검", "body": "대시보드"})
    with pytest.raises(ValueError, match="한 줄"):
        mcp_server.call("memo_edit", {"id": 1, "title": "줄 하나\n줄 둘", "body": "x"})
    assert memo.get(conn, 1).body == "점검\n대시보드"
    legacy = "긴" * 81
    result = mcp_server.call("memo_edit", {"id": 1, "body": legacy})
    assert "…" in result and "짧은 제목" in result
    assert mcp_server.call("memos", {"id": 1}).endswith(legacy)


def test_report_expands_to_show_the_full_memo_body():
    rendered = digest._todo_html({
        "memos": [{"id": 1, "unit": None, "body": "점검\n첫 줄\n두 번째 줄\n<세 번째 줄>"}],
        "next": [], "todo_tickets": [],
    })
    assert '<summary>점검  (+3줄)</summary>' in rendered
    assert "<p>첫 줄\n두 번째 줄\n&lt;세 번째 줄&gt;</p>" in rendered
