"""메모 표시: 여러 줄 메모의 '+N줄' 표시, 한 건 전체 보기(--show), 터미널 폭에 맞춘 줄 접기, top 상세의 본문 접기."""
import sys

import pytest

from stoner import cli, mcp_server, memo, store, top

NOW = 1_800_000_000.0
BODY = "PR #41 리뷰 — merge 비권장\n고칠 것: (1) 허용 목록에서 빼기 (2) 읽기 하위 명령만 남기기\n\n사소: 백틱 3개"


@pytest.fixture
def conn():
    c = store.connect()
    yield c
    c.close()


def test_line_marks_more_lines_only_where_the_body_is_not_shown(conn):
    multi, single = memo.get(conn, memo.add(conn, BODY, NOW)), memo.get(conn, memo.add(conn, "한 줄", NOW))
    assert memo.line(multi, NOW).endswith("PR #41 리뷰 — merge 비권장  (+3줄)")
    assert "+" not in memo.line(single, NOW) and "+3줄" not in memo.line(multi, NOW, more=False)
    listed = memo.listing([multi, single], NOW)                 # 목록은 나머지 줄을 들여써서 다 보여 줌 → 표시 없음
    assert "+3줄" not in listed and "\n        사소: 백틱 3개" in listed and "\n\n" not in listed.replace("\n        \n", "")
    assert "+3줄" not in memo.by_kind(conn, NOW) and "          사소: 백틱 3개" in memo.by_kind(conn, NOW)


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
    assert body == BODY.split("\n")
    assert max(map(memo._text_width, memo.full(m, NOW, cols=30).split("\n")[2:])) <= 30
    memo.done(conn, m.id, NOW)
    assert "끝남" in memo.full(memo.get(conn, m.id), NOW + 60)


def test_cli_show_and_list(conn, monkeypatch, capsys):
    mid = memo.add(conn, BODY, NOW)
    monkeypatch.setattr(sys, "argv", ["stoner", "memo", "--show", str(mid)])
    cli.main()
    assert capsys.readouterr().out.endswith(BODY + "\n")
    monkeypatch.setattr(sys, "argv", ["stoner", "memo"])       # 파이프(터미널 아님): 접지 않고 줄 그대로
    cli.main()
    out = capsys.readouterr().out
    assert "PR #41 리뷰 — merge 비권장\n        고칠 것: (1) 허용 목록에서 빼기 (2) 읽기 하위 명령만 남기기\n" in out
    monkeypatch.setattr(sys, "argv", ["stoner", "memo", "--show", "999"])
    with pytest.raises(SystemExit, match="메모 #999 없음"):
        cli.main()


def test_mcp_confirmation_marks_more_lines_and_list_shows_them(conn):
    assert mcp_server.call("memo", {"body": BODY}).endswith("(+3줄)")
    listed = mcp_server.call("memos", {})
    assert "+3줄" not in listed and "\n      사소: 백틱 3개" in listed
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
    body = lines[next(i for i, x in enumerate(lines) if isinstance(x, top.Item) and "내용" in x.text) + 1:]
    assert len(body) > 3 and all(top.width(x) <= 40 for x in body) and body[-1] == "끝"
    assert "".join(body[1:-1]).replace(" ", "") == long_line.replace(" ", "")
