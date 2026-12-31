import curses
import json
import os
import time

import pytest

from stoner import hook, mailbox, palettes, store, top
from stoner.sync import sync
from tests.test_sync import row, snap


def test_fit_counts_korean_as_two_columns():
    assert top.width("진행 중") == 7
    assert top.fit("진행 중 abc", 6) == "진행 "
    assert top.width(top.pad("완료", 8)) == 8


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    monkeypatch.setenv("STONER_JIRA_URL", "https://jira.example/browse/")
    monkeypatch.setattr(hook, "agent_pid", lambda agent: os.getpid())
    conn = store.connect()
    with conn:
        sync(conn, snap([row(), row("/r/tmp-x", "tmp/x", None)], 100.0))
        sync(conn, snap([row(pr_state="MERGED"), row("/r/tmp-x", "tmp/x", None)], 200.0))
    # DP-1 worktree 를 만진 살아 있는 세션 + 받은 메시지
    hook.handle("claude", {"session_id": "sess-1", "hook_event_name": "SessionStart", "cwd": "/r/DP-1-x"}, time.time())
    with conn:
        conn.execute("INSERT OR IGNORE INTO session_worktree VALUES ('sess-1', '/r/DP-1-x', 1, ?, 3, ?)", (time.time(), time.time()))
        mid = mailbox.send(conn, kind="handoff", sender="other", to_type="session", to_value="sess-1",
                           body="리뷰 부탁\n둘째 줄", now=time.time(), subject="리뷰", refs=["https://gh/pr/7"])
        mailbox.mark_delivered(conn, [mid], "sess-1", "hook-inject", time.time())
    return conn, mid


def test_frame_items_are_selectable(db):
    conn, mid = db
    sections = top.frame(conn, 300.0, "/r")  # 테스트 데이터의 활동 시각(50~200) 기준
    kinds = {s.title.split()[0]: [i.kind for i in s.items] for s in sections}
    assert kinds["살아"] == ["session"]
    assert "unit" in kinds["작업"]
    assert kinds["메시지"] == ["message", "message"]  # handoff + sync 의 PR 머지 알림
    text = top.render_text(sections, 140)
    assert "PR #7 → dev OPEN → MERGED" in text and "tmp-x" in text and "/r/tmp-x" not in text


def text(lines):
    return "\n".join(line.text if isinstance(line, top.Item) else line for line in lines)


def test_details(db):
    conn, mid = db
    now = time.time()
    _, lines = top.detail(conn, "unit", "DP-1", now, "/r")
    assert "DP-1" in text(lines) and "/r/DP-1-x" not in text(lines) and "DP-1-x" in text(lines)
    pr = [line for line in lines if isinstance(line, top.Item) and line.kind == "pr"]
    assert [(p.text, p.ref) for p in pr] == [("  [7] - → dev MERGED [DP-1]", "https://gh/pr/7")]
    _, lines = top.detail(conn, "session", "sess-1", now, "/r", {"sess-1": {"pane_id": "w1:p1", "agent_status": "idle"}})
    body = text(lines)
    assert "w1:p1" in body and "g 로 이동" in body and "DP-1-x" in body and f"#{mid}" in body
    assert "없음 (hook 이 PR 생성을 본 적 없음)" in body
    assert "[7] - → dev MERGED [DP-1]" not in body and "▸ 같은 브랜치의 다른 PR 1개" in body  # 기본은 접힘
    _, lines = top.detail(conn, "session", "sess-1", now, "/r", expanded=frozenset({"related_pr"}))
    assert "▾ 같은 브랜치의 다른 PR 1개" in text(lines) and "[7] - → dev MERGED [DP-1]" in text(lines)
    with conn:                                  # 이 세션이 만든 PR 이면 '다른 PR' 에서 빠짐
        conn.execute("INSERT INTO session_pr VALUES ('sess-1', 'https://gh/pr/7', ?)", (now,))
    _, lines = top.detail(conn, "session", "sess-1", now, "/r", expanded=frozenset({"related_pr"}))
    body = text(lines)
    assert "다른 PR 0개" in body and body.count("[7] - → dev MERGED [DP-1]") == 1
    with conn:
        conn.execute("DELETE FROM session_pr")
    hook.handle("claude", {"session_id": "sess-1", "hook_event_name": "PostToolUse", "cwd": "/r/DP-1-x",
                           "tool_name": "Bash", "tool_input": {"command": "gh pr create --base prod"},
                           "tool_response": {"stdout": "https://github.com/o/r/pull/9\n"}}, now)
    _, lines = top.detail(conn, "session", "sess-1", now, "/r")
    assert "[9] - → (sync 전) [-]" in text(lines)
    _, lines = top.detail(conn, "message", mid, now, "/r")
    body = text(lines)
    assert "둘째 줄" in body and "https://gh/pr/7" in body and "hook-inject" in body


def test_navigation(db, monkeypatch):
    app = top.App("/r", 5)
    app.reload()
    assert app.active == 1 and app.sections[1].meta.get("board")  # 처음엔 할 일 탭
    app.handle(ord("]"), 40)                # ] → 세션 (Tab 은 위 가로 탭)
    assert app.selected().kind == "session"
    app.handle(ord("]"), 40)                # ] → 작업
    assert app.selected().kind == "unit"
    app.handle(10, 40)                      # Enter → 상세
    assert app.detail and app.detail[2] == "unit"
    app.handle(27, 40)                      # Esc → 목록
    assert app.detail is None
    for _ in range(6):
        app.handle(ord("]"), 40)            # 작업 → 메시지 → 메모 → 설정 → 문서 → 할 일 → 세션 (순환, 이벤트·승인은 옆 흐름 창)
    assert app.selected().kind == "session"
    calls = []
    monkeypatch.setattr(top.adapters, "herdr_agents", lambda: {"sess-1": {"pane_id": "w1:p1"}})
    monkeypatch.setattr(top.subprocess, "run", lambda args, **kw: calls.append((args, kw.get("input"))) or
                        type("R", (), {"returncode": 0, "stderr": ""})())
    app.handle(ord("g"), 40)
    assert calls[-1] == (["herdr", "agent", "focus", "w1:p1"], None) and "이동" in app.message
    app.handle(ord("c"), 40)
    assert calls[-1] == (["pbcopy"], "sess-1")
    app.handle(curses.KEY_DOWN, 40)         # 세션 구역 끝 → 작업 구역 첫 항목
    assert app.active == 3 and app.selected().ref == "DP-1"
    app.handle(ord("g"), 40)
    assert calls[-1] == (["open", "https://jira.example/browse/DP-1"], None)
    app.handle(ord("c"), 40)
    assert calls[-1] == (["pbcopy"], "https://jira.example/browse/DP-1")
    app.handle(curses.KEY_UP, 40)           # 작업 구역 처음 → 세션 구역 마지막 항목
    assert app.active == 2 and app.selected().ref == "sess-1"
    app.handle(curses.KEY_UP, 40)           # 세션 구역 처음 → 할 일 구역
    app.handle(curses.KEY_UP, 40)           # 첫 구역 위로는 안 넘어감
    assert app.active == 1
    assert app.handle(ord("q"), 40) is False


def test_left_tabs_focus(db):
    app = top.App("/r", 5)
    app.reload()
    app.handle(curses.KEY_LEFT, 40)         # ← → 왼쪽 탭으로
    assert app.on_tabs
    app.handle(curses.KEY_DOWN, 40)
    app.handle(curses.KEY_DOWN, 40)
    assert app.active == 3                  # 할 일 → 세션 → 작업
    for _ in range(7):
        app.handle(curses.KEY_DOWN, 40)
    assert app.active == 7                  # 마지막 탭(문서)에서 멈춤
    for _ in range(4):
        app.handle(curses.KEY_UP, 40)
    app.handle(curses.KEY_RIGHT, 40)        # → 목록으로 (작업)
    assert not app.on_tabs and app.active == 3
    app.handle(curses.KEY_LEFT, 40)
    app.handle(10, 40)                      # Enter 도 목록으로 (상세는 안 엶)
    assert not app.on_tabs and app.detail is None
    app.handle(curses.KEY_RIGHT, 40)        # 목록에서 → 는 상세로
    assert app.detail is not None
    app.handle(curses.KEY_LEFT, 40)         # 상세에서 ← 는 목록으로
    assert app.detail is None and not app.on_tabs


def test_detail_cursor_copies_pr_link(db, monkeypatch):
    calls = []
    monkeypatch.setattr(top.subprocess, "run", lambda args, **kw: calls.append((args, kw.get("input"))) or
                        type("R", (), {"returncode": 0, "stderr": ""})())
    app = top.App("/r", 5)
    app.reload()
    app.handle(ord("]"), 40)
    app.handle(ord("]"), 40)
    app.handle(10, 40)                      # 작업 DP-1 상세
    lines = app.detail[1]
    pr_at = next(i for i, line in enumerate(lines) if isinstance(line, top.Item) and line.kind == "pr")
    app.handle(ord("c"), 40)                # PR 줄이 아니면 티켓 URL 복사
    assert calls[-1] == (["pbcopy"], "https://jira.example/browse/DP-1")
    for _ in range(pr_at):
        app.handle(curses.KEY_DOWN, 40)
    assert app.dcursor == pr_at
    app.handle(ord("c"), 40)
    assert calls[-1] == (["pbcopy"], "https://gh/pr/7")
    app.handle(10, 40)                      # PR 줄에서 Enter → PR 페이지 열기
    assert calls[-1] == (["open", "https://gh/pr/7"], None)
    plain = [line.text if isinstance(line, top.Item) else line for line in lines]
    app.handle(curses.KEY_PPAGE, 40)        # PgUp → 지금 구역(PR) 첫 줄
    assert app.dcursor == pr_at - 1 and plain[app.dcursor].startswith("PR 1개")
    app.handle(curses.KEY_PPAGE, 40)        # 이미 첫 줄이면 이전 구역 첫 줄
    assert app.dcursor < pr_at - 1 and not plain[app.dcursor - 1].strip()
    app.handle(curses.KEY_NPAGE, 40)        # PgDn → 다음 구역(PR) 첫 줄
    assert app.dcursor == pr_at - 1 and plain[app.dcursor].startswith("PR 1개")
    app.handle(curses.KEY_HOME, 40)
    assert app.dcursor == 0
    app.handle(10, 40)                      # PR 줄이 아니면 Enter 는 아무것도 안 함
    assert calls[-1] == (["open", "https://gh/pr/7"], None) and app.detail
    app.handle(curses.KEY_END, 40)
    assert app.dcursor == len(lines) - 1
    for _ in range(5):
        app.handle(curses.KEY_DOWN, 40)
    assert app.dcursor == len(lines) - 1    # 끝에서 멈춤
    scr = FakeScreen(10, 100)
    app.draw(scr)                           # 선택 줄이 화면 안에 있도록 스크롤
    assert app.scroll <= app.dcursor < app.scroll + 7


def test_enter_on_session_id_focuses_session(db, monkeypatch):
    conn, mid = db
    calls = []
    monkeypatch.setattr(top.adapters, "herdr_agents", lambda: {"sess-1": {"pane_id": "w1:p1"}})
    monkeypatch.setattr(top.subprocess, "run", lambda args, **kw: calls.append((args, kw.get("input"))) or
                        type("R", (), {"returncode": 0, "stderr": ""})())
    app = top.App("/r", 5)
    app.reload()
    app.active = 2
    app.handle(10, 40)                      # 세션 상세, 커서는 첫 줄(세션 ID)
    assert app.detail[1][0].kind == "session"
    app.handle(10, 40)
    assert calls[-1] == (["herdr", "agent", "focus", "w1:p1"], None)
    app.handle(ord("c"), 40)
    assert calls[-1] == (["pbcopy"], "sess-1")
    app.handle(curses.KEY_DOWN, 40)         # 세션 ID 아닌 줄에서 Enter 는 아무것도 안 함
    n = len(calls)
    app.handle(10, 40)
    assert len(calls) == n
    scr = FakeScreen(30, 120)
    app.draw(scr)
    _, lines = top.detail(conn, "message", mid, time.time(), "/r")
    assert any(isinstance(line, top.Item) and line.ref == "sess-1" for line in lines)  # 전달 줄도 세션 대상


def test_section_bounds():
    lines = ["a", "b", "", "제목", top.Item("x", "pr", "u"), "c", "", "d"]
    assert top.section_bounds(lines, 4) == (3, 5)
    assert top.section_bounds(lines, 0) == (0, 1)
    assert top.section_bounds(lines, 7) == (7, 7)


def test_jump_section_moves_between_sections():
    lines = ["a", "b", "c", "", "", "d", "e", "", "f", "g"]
    assert top.jump_section(lines, 0, 1) == 5    # 다음 구역 첫 줄
    assert top.jump_section(lines, 6, 1) == 8
    assert top.jump_section(lines, 8, 1) == 9    # 마지막 구역에서만 맨 아래로
    assert top.jump_section(lines, 9, 1) == 9
    assert top.jump_section(lines, 6, -1) == 5   # 구역 중간이면 지금 구역 첫 줄
    assert top.jump_section(lines, 5, -1) == 0   # 이미 첫 줄이면 이전 구역 첫 줄
    assert top.jump_section(lines, 0, -1) == 0


def test_fold_related_prs(db):
    conn, _ = db
    app = top.App("/r", 5)
    app.reload()
    app.open_detail("session", "sess-1")
    fold = next(i for i, line in enumerate(app.detail[1]) if isinstance(line, top.Item) and line.ref == "related_pr")
    app.dcursor = fold
    assert "Enter/→ 펼치기·접기" in app.keys_hint()
    app.handle(10, 40)                      # Enter → 펼침, 커서는 제목 줄 그대로
    assert app.dcursor == fold and "[7] - → dev MERGED [DP-1]" in text(app.detail[1])
    app.handle(curses.KEY_RIGHT, 40)        # → 로 다시 접힘
    assert "[7] - → dev MERGED [DP-1]" not in text(app.detail[1])
    app.handle(10, 40)
    app.open_detail("session", "sess-1")    # 새로 열면 다시 접힘
    assert "[7] - → dev MERGED [DP-1]" not in text(app.detail[1])


def test_page_keys(db):
    app = top.App("/r", 5)
    app.reload()
    app.active = 4                          # 이벤트 구역 (항목 10개로 채움)
    app.sections[4].items = [top.Item(f"e{i}") for i in range(10)]
    n = 10
    app.visible[4] = 4
    app.handle(curses.KEY_NPAGE, 40)
    assert app.cursor[4] == min(3, n - 1)
    app.handle(curses.KEY_END, 40)
    assert app.cursor[4] == n - 1 and app.active == 4
    app.handle(curses.KEY_HOME, 40)
    assert app.cursor[4] == 0
    app.handle(curses.KEY_END, 40)
    app.handle(curses.KEY_PPAGE, 40)
    assert app.cursor[4] == max(0, n - 4)
    app.handle(curses.KEY_END, 40)
    app.handle(curses.KEY_NPAGE, 40)                    # 탭 끝에서 PgDn: 그 탭 안에 머묾 (다음 탭으로 안 넘어감)
    assert app.active == 4 and app.cursor[4] == n - 1
    app.handle(curses.KEY_HOME, 40)
    app.handle(curses.KEY_PPAGE, 40)                    # 탭 처음에서 PgUp: 그대로
    assert app.active == 4 and app.cursor[4] == 0
    app.active = 1                                      # 첫 탭(할 일)에서도 동일
    app.handle(curses.KEY_END, 40)
    assert app.cursor[1] == len(app.sections[1].items) - 1
    app.handle(curses.KEY_HOME, 40)
    app.handle(curses.KEY_PPAGE, 40)                    # 첫 탭 처음에서는 그대로
    assert app.active == 1 and app.cursor[1] == 0


def test_korean_keys_map_to_shortcuts():
    assert top.normalize_key("ㅊ") == ord("c") and top.normalize_key("ㅎ") == ord("g")
    assert top.normalize_key("ㅂ") == ord("q") and top.normalize_key("c") == ord("c")
    assert top.normalize_key("\n") == 10 and top.normalize_key(curses.KEY_DOWN) == curses.KEY_DOWN


def test_untracked_unit_has_no_ticket_url():
    assert top.ticket_url("untracked:/r/tmp-x") is None
    assert top.open_ticket("untracked:/r/tmp-x") == "티켓 없는 작업"


class FakeScreen:
    def __init__(self, rows, cols):
        self.size, self.cells = (rows, cols), {}

    def getmaxyx(self):
        return self.size

    def erase(self):
        self.cells = {}

    def clear(self):
        self.cells = {}

    def refresh(self):
        pass

    def addstr(self, y, x, text, attr=0):
        rows, cols = self.size
        assert 0 <= y < rows and x + top.width(text) <= cols, (y, x, text)
        self.cells[(y, x)] = text

    def move(self, y, x):
        assert 0 <= y < self.size[0] and 0 <= x < self.size[1]

    def line(self, y):
        return "".join(t for (r, _), t in sorted(self.cells.items()) if r == y)


def test_empty_screens_say_what_belongs_there(monkeypatch, tmp_path):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "empty.db"))
    app = top.App("/r", 5)
    app.reload()
    said = "\n".join(item.text for section in app.sections for item in section.items)
    for text in ("dispatcher 나 세션에", "claude 나 codex", "stoner doctor", "worktree 에서 일하면", "세션끼리 보낸 메시지"):
        assert text in said


def test_an_empty_filter_names_the_key_that_changes_it(db):
    conn, now = db[0], time.time()
    assert "t 로 태그" in top.task_section(conn, now, None, "nope").items[0].text
    both = top.task_section(conn, now, "review", "nope").items[0].text
    assert "t 로 태그" in both and "f 로 상태" in both
    assert "f 로 상태" in top.memo_section(conn, now, "/r/", 50, "done", "").items[-1].text
    both = top.memo_section(conn, now, "/r/", 50, "done", "", "agent").items[-1].text
    assert "Tab" in both and "f 로 상태" in both


def test_keys_that_do_nothing_say_so(db):
    app = top.App("/r", 5)
    app.reload()
    app.handle(ord("/"), 40)
    assert "stoner search" in app.message
    for tabs, said in (False, "이 화면에서 안 쓰는 키"), (True, "→ 로 목록에 들어간 뒤"):
        app.on_tabs, app.message = tabs, ""
        app.handle(ord("?"), 40)
        scr = FakeScreen(20, 80)
        app.draw(scr)
        assert said in scr.line(19)
    app.on_tabs, app.message = False, ""
    app.handle(ord("j"), 40)
    assert app.message == ""


def test_a_new_version_notice_does_not_hide_the_keys(db, monkeypatch):
    app = top.App("/r", 5)
    app.reload()
    monkeypatch.setattr(top.stale, "code_mtime", lambda: app.code_time + 10)
    app.last_input = time.time()
    assert not app.restart_due(time.time()) and "새 버전" in app.message
    scr = FakeScreen(20, 80)
    app.draw(scr)
    assert "상세" in scr.line(19)


def test_draw_left_tabs(db):
    app = top.App("/r", 5)
    app.reload()
    scr = FakeScreen(20, 100)
    app.draw(scr)
    screen = "\n".join(scr.line(y) for y in range(20))
    assert "세션 1" in screen and "작업" in screen and "이벤트" in screen and "메시지 2" in screen
    assert "요청 할 일 0" in scr.line(3) and "없음" in scr.line(6)  # 0·1: 배너, 2: 구분선, 4: 위 가로 탭
    assert "전체" in scr.line(4) and "에이전트" in scr.line(4)
    assert "◆ stoner" in scr.line(0) and (top.MASCOT["idle"] in scr.line(0) or top.MASCOT["blink"] in scr.line(0))
    assert "할 일 0" in scr.line(1) and "● 세션 1" in scr.line(1) and "확인 필요" in scr.line(1)
    app.handle(ord("]"), 20)
    app.draw(scr)
    assert "살아 있는 세션 1" in scr.line(3) and "sess-1"[:6] in scr.line(6)  # 4: 위 가로 탭, 5: 빈 줄
    app.handle(ord("]"), 20)
    app.draw(scr)
    assert "작업 (● 활성 세션)" in scr.line(3)
    app.handle(10, 20)
    app.draw(FakeScreen(20, 100))


def test_compose_sends_stoner_message_and_herdr_prompt(db, monkeypatch):
    conn, _ = db
    calls = []
    monkeypatch.setattr(top.adapters, "herdr_agents", lambda: {"sess-1": {"pane_id": "w1:p1"}})
    monkeypatch.setattr(top.adapters, "push", lambda conn, now: [])
    monkeypatch.setattr(top.subprocess, "run", lambda args, **kw: calls.append(args) or
                        type("R", (), {"returncode": 0, "stderr": ""})())
    app = top.App("/r", 5)
    app.reload()
    app.active = 2
    app.handle(10, 40)                                  # 세션 상세
    lines = app.detail[1]
    app.dcursor = next(i for i, line in enumerate(lines) if isinstance(line, top.Item) and line.kind == "compose")
    app.handle(10, 40)                                  # 메시지 구역에서 Enter → 입력창
    assert app.compose == {"sid": "sess-1", "text": "", "mode": "stoner"}
    for ch in "리뷰 ㅊ":                                # 한글 자모도 단축키로 바뀌지 않고 그대로 입력
        app.compose_key(ch)
    app.compose_key("\x7f")
    app.compose_key("부탁")
    scr = FakeScreen(20, 100)
    app.draw(scr)
    assert "[stoner 메시지] → sess-1: 리뷰 부탁" in scr.line(18)
    app.compose_key("\n")                              # stoner 메시지로 보냄
    assert app.compose is None and "보냄" in app.message
    row = conn.execute("SELECT sender, to_value, body, priority FROM message WHERE body = '리뷰 부탁'").fetchone()
    assert row == ("user", "sess-1", "리뷰 부탁", "wake")

    app.handle(10, 40)                                  # 다시 입력창
    app.compose_key("\t")                              # 직접 입력 (herdr)
    app.compose_key("!ls")
    app.compose_key("\n")
    assert calls[-1] == ["herdr", "agent", "prompt", "w1:p1", "!ls"] and app.compose is None

    app.handle(10, 40)
    app.compose_key("x")
    app.compose_key("\x1b")                            # Esc 취소
    assert app.compose is None and conn.execute("SELECT COUNT(*) FROM message WHERE body = 'x'").fetchone()[0] == 0


def test_compose_herdr_outside_session_keeps_box(db, monkeypatch):
    monkeypatch.setattr(top.adapters, "herdr_agents", lambda: {})
    monkeypatch.setattr(top, "session_orca", lambda sid: None)
    app = top.App("/r", 5)
    app.reload()
    app.compose = {"sid": "sess-1", "text": "hi", "mode": "herdr"}
    app.compose_key("\n")
    assert app.compose is not None and "herdr·Orca 밖" in app.message


def test_compose_types_into_orca_terminal(db, monkeypatch):
    """herdr pane 이 없고 Orca 터미널이면 그 터미널에 입력 (확인 창이 보이면 remote.type_in 이 거절 → 입력창 유지)."""
    from stoner import remote
    monkeypatch.setattr(top.adapters, "herdr_agents", lambda: {})
    monkeypatch.setattr(top, "session_orca", lambda sid: "term_a")
    typed = []
    monkeypatch.setattr(remote, "type_in", lambda term, text: typed.append((term, text)) or text != "막힘")
    app = top.App("/r", 5)
    app.reload()
    app.compose = {"sid": "sess-1", "text": "hi", "mode": "herdr"}
    app.compose_key("\n")
    assert typed == [(top.adapters.Term("orca", "term_a"), "hi")] and app.compose is None
    app.compose = {"sid": "sess-1", "text": "막힘", "mode": "herdr"}
    app.compose_key("\n")
    assert app.compose is not None and "Orca 입력 실패" in app.message


def test_compose_newline_keys(db):
    app = top.App("/r", 5)
    app.reload()
    app.compose = {"sid": "sess-1", "text": "", "mode": "stoner"}
    for k in ["첫", "\x1b[13;2u", "둘", "\x1b[27;2;13~", "셋", "\x1b\r", "넷", "\x1b[A"]:  # 방향키 시퀀스는 무시
        app.compose_key(k)
    assert app.compose["text"] == "첫\n둘\n셋\n넷"
    scr = FakeScreen(20, 80)
    app.draw(scr)
    assert "→ sess-1: 첫" in scr.line(15) and scr.line(18).split()[0] == "넷"
    app.compose_key("\x1b[27u")                        # kitty 프로토콜의 Esc
    assert app.compose is None


class KeyScreen:
    def __init__(self, keys):
        self.keys = list(keys)

    def timeout(self, ms):
        pass

    def get_wch(self):
        if not self.keys:
            raise curses.error
        return self.keys.pop(0)


def test_read_escape_collects_sequence():
    app = top.App("/r", 5)
    assert app.read_escape(KeyScreen("[13;2u")) == "\x1b[13;2u"
    assert app.read_escape(KeyScreen("\r")) == "\x1b\r"
    assert app.read_escape(KeyScreen("")) == "\x1b"
    assert app.read_escape(KeyScreen("[27;2;13~x")) == "\x1b[27;2;13~"


def test_compose_word_and_line_delete(db):
    assert top.delete_word("리뷰 부탁 드림  ") == "리뷰 부탁 "
    assert top.delete_word("첫줄\n") == "첫줄"
    assert top.delete_word("하나") == ""
    assert top.delete_line("첫줄\n둘째 줄") == "첫줄\n"
    assert top.delete_line("첫줄\n") == "첫줄"
    app = top.App("/r", 5)
    app.compose = {"sid": "sess-1", "text": "첫줄\n리뷰 부탁", "mode": "stoner"}
    app.compose_key("\x1b\x7f")                       # Option+Backspace
    assert app.compose["text"] == "첫줄\n리뷰 "
    app.compose_key("\x15")                            # Cmd+Backspace (Ctrl+U)
    assert app.compose["text"] == "첫줄\n"
    app.compose_key("\x1b[127;9u")                     # kitty Super+Backspace → 빈 줄이면 줄바꿈 삭제
    assert app.compose["text"] == "첫줄"
    app.compose_key("\x1b[127;3u")                     # kitty Alt+Backspace
    assert app.compose["text"] == ""
    assert app.read_escape(KeyScreen("\x7f")) == "\x1b\x7f"


def test_unit_detail_lists_worktrees_per_session_and_back(db, monkeypatch):
    monkeypatch.setattr(top.adapters, "herdr_agents", lambda: {})
    app = top.App("/r", 5)
    app.reload()
    app.handle(ord("]"), 40)
    app.handle(ord("]"), 40)
    app.handle(10, 40)                                  # 작업 DP-1 상세
    lines = app.detail[1]
    sess_at = next(i for i, line in enumerate(lines) if isinstance(line, top.Item) and line.kind == "open_session")
    assert lines[sess_at].ref == "sess-1"                # 세션 줄 아래에 그 세션이 만진 worktree
    assert lines[sess_at + 1].kind == "worktree" and "ㄴ worktree" in lines[sess_at + 1].text
    app.dcursor = sess_at
    app.handle(ord("m"), 40)                            # m → 이 세션에 메시지 입력창
    assert app.compose == {"sid": "sess-1", "text": "", "mode": "stoner"}
    app.compose = None
    app.handle(curses.KEY_RIGHT, 40)                    # → 세션 상세
    assert app.detail[2] == "session" and app.detail[3] == "sess-1" and len(app.history) == 1
    app.handle(curses.KEY_LEFT, 40)                     # ← 작업 상세로 돌아옴 (커서 위치 유지)
    assert app.detail[2] == "unit" and app.dcursor == sess_at and not app.history
    app.handle(10, 40)                                  # Enter 도 세션 상세
    assert app.detail[2] == "session"
    app.handle(27, 40)
    app.handle(27, 40)                                  # Esc 두 번 → 목록
    assert app.detail is None


def test_settings_tab_switches_language_and_style(db):
    app = top.App("/r", 5)
    app.reload()
    app.active = 6
    assert app.sections[6].items[0].ref == "lang" and app.style == "badge"
    app.handle(10, 40)                                  # Enter → 언어 편집 시작 (아직 안 바뀜)
    assert app.editing == "lang" and top.i18n.lang() == "ko"
    app.handle(curses.KEY_RIGHT, 40)                    # → 다음 값 = English
    assert top.i18n.lang() == "en" and app.sections[2].title.startswith("Live sessions")
    app.handle(curses.KEY_LEFT, 40)                     # ← 는 탭으로 안 가고 이전 값
    assert top.i18n.lang() == "ko" and not app.on_tabs and app.editing == "lang"
    app.handle(27, 40)                                  # Esc → 편집 끝
    assert app.editing is None
    app.cursor[6] = 1
    app.handle(10, 40)
    app.handle(curses.KEY_RIGHT, 40)                    # 스타일 → panel
    assert app.style == "panel"
    app.handle(curses.KEY_LEFT, 40)
    app.handle(curses.KEY_LEFT, 40)                     # badge 에서 ← → 마지막(table)으로 돌아감
    assert app.style == "table"
    scr = FakeScreen(24, 110)
    app.draw(scr)
    assert any("◀" in scr.line(y) and "▶" in scr.line(y) for y in range(24))  # 편집 중 표시
    app.handle(curses.KEY_DOWN, 40)                     # ↓ 는 편집 끝내고 다음 줄로
    assert app.editing is None and app.cursor[6] == 2
    app.handle(curses.KEY_LEFT, 40)                     # 편집 중 아니면 ← 는 탭으로
    assert app.on_tabs
    for style in ("panel", "table", "badge"):
        app.style = style
        app.on_tabs = False
        app.draw(FakeScreen(24, 110))                   # 세 스타일 모두 화면 밖으로 안 그림
        app.open_detail("unit", "DP-1")
        app.draw(FakeScreen(24, 110))
        app.detail = None


def test_mascot_moods():
    assert top.mascot(100.0, True, 0, 0) in top.MASCOT["sync"]
    assert top.mascot(100.5, False, 0, 101.0) == top.MASCOT["happy"]
    assert top.mascot(100.5, False, 2, 0) == top.MASCOT["mail"]
    assert top.mascot(100.1, False, 0, 0) == top.MASCOT["blink"]  # 5초마다 잠깐 깜빡임
    assert top.mascot(102.0, False, 0, 0) == top.MASCOT["idle"]


def test_palettes(db):
    assert top.hex256("#000000") == 16 and top.hex256("#ffffff") == 231 and top.hex256("#808080") == 244
    app = top.App("/r", 5)
    app.reload()
    assert app.sections[6].items[2].ref == "palette" and top._palette == "terminal"
    seen = []
    for _ in top.PALETTE_ORDER:
        seen.append(top._palette)
        app.handle(ord("p"), 40)                        # 어디서든 p 로 다음 팔레트
    assert seen == list(top.PALETTE_ORDER) and top._palette == "terminal"
    for name in top.PALETTE_ORDER:                      # 같은 색은 팔레트가 달라도 같은 뜻 (선명 빼고)
        top.apply_palette(name)
        if name != "vivid":
            assert top.role_hue("state:MERGED") == "magenta" and top.role_hue("agent:claude") == "orange"
            assert top.role_hue(f"tier:{top.classify.ASK}") == "yellow" and top.role_hue("state:CLOSED") == "red"
    top.apply_palette("vivid")
    assert top.role_hue("agent:claude") == "yellow"     # 선명: 이전 방식 그대로
    top.apply_palette("terminal")


def test_themed_palettes_are_readable():
    """테마 팔레트를 256색으로 옮긴 뒤에도: 본문·보조 글자 4.5:1 이상, 색 글자 3:1 이상, 선택 줄 글자 4.5:1 이상."""
    for name, pal in top.PALETTES.items():
        if "bg" not in pal:
            continue
        def rgb(key):
            return palettes.rgb256(top.hex256(pal[key]))
        bg = rgb("bg")
        assert palettes.contrast(rgb("text"), bg) >= 7, name
        assert palettes.contrast(rgb("muted"), bg) >= 4.5, name
        assert palettes.contrast(rgb("text"), rgb("sel")) >= 4.5, name
        for hue in ("red", "green", "yellow", "blue", "magenta", "cyan", "orange"):
            assert palettes.contrast(rgb(hue), bg) >= 3, (name, hue)
            chip_fg = palettes.rgb256(top.hex256(pal.get("chip_fg", pal["bg"])))
            assert palettes.contrast(chip_fg, rgb(hue)) >= 3, (name, hue, "chip")


def test_raw_escape_sequences_and_aliases(db):
    for seq, key in (("[H", curses.KEY_HOME), ("OH", curses.KEY_HOME), ("[1~", curses.KEY_HOME),
                     ("[F", curses.KEY_END), ("[4~", curses.KEY_END), ("[5~", curses.KEY_PPAGE),
                     ("[6~", curses.KEY_NPAGE), ("[Z", curses.KEY_BTAB)):
        assert top.ESC_KEYS[top.App("/r", 5).read_escape(KeyScreen(seq))] == key
    app = top.App("/r", 5)
    app.reload()
    app.active = 3
    app.sections[3].items = [top.Item(f"e{i}") for i in range(10)]
    app.handle(ord(">"), 40)                            # End 대체
    assert app.cursor[3] == 9
    app.handle(ord("<"), 40)                            # Home 대체
    assert app.cursor[3] == 0
    app.visible[3] = 4
    app.handle(4, 40)                                   # Ctrl+D = PgDn
    assert app.cursor[3] == 3
    app.handle(21, 40)                                  # Ctrl+U = PgUp
    assert app.cursor[3] == 0


def test_page_keys_on_left_tabs(db):
    app = top.App("/r", 5)
    app.reload()
    app.handle(curses.KEY_LEFT, 40)                     # 왼쪽 탭에 커서
    app.handle(curses.KEY_NPAGE, 40)
    assert app.on_tabs and app.active == 7              # PgDn → 마지막 탭
    app.handle(curses.KEY_PPAGE, 40)
    assert app.on_tabs and app.active == 1              # PgUp → 첫 탭
    app.handle(curses.KEY_END, 40)
    assert app.active == 7
    app.handle(21, 40)                                  # Ctrl+U 도 같음
    assert app.active == 1 and app.on_tabs


def test_sessions_show_only_worked_worktrees(db):
    conn, _ = db
    with conn:
        conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at) "
                     "VALUES ('sess-1', '/r/tmp-x', 1, ?)", (time.time(),))  # 읽기만 한 곳
    sections = top.frame(conn, 300.0, "/r")
    row = next(i for s in sections for i in s.items if i.kind == "session" and i.ref == "sess-1")
    text = " ".join(c for c, _ in row.cells)
    assert "DP-1-x" in text and "tmp-x" not in text and "(참고 1곳)" in text
    _, lines = top.detail(conn, "session", "sess-1", 300.0, "/r", herdr={})
    detail = [getattr(x, "text", x) for x in lines]
    joined = "\n".join(map(str, detail))
    assert "작업한 worktree" in joined and "참고만 한 곳 1곳: tmp-x" in joined


def test_pr_section_filters_production_prs(db):
    conn, _ = db
    with conn:
        conn.execute("INSERT INTO pull_request (url, repo, number, title, base, state, work_unit_id, head, first_seen_at, updated_at) "
                     "VALUES ('https://gh/pr/8', 'r', 8, '운영 반영', 'prod', 'OPEN', 'DP-1', 'feature/DP-1', 1, 1)")
    now = time.time()
    _, lines = top.detail(conn, "unit", "DP-1", now, "/r")
    prs = [line.ref for line in lines if isinstance(line, top.Item) and line.kind == "pr"]
    assert prs == ["https://gh/pr/8", "https://gh/pr/7"]
    toggle = next(line for line in lines if isinstance(line, top.Item) and line.ref == top.PROD_PR)
    assert toggle.kind == "fold" and "PR 2개" in toggle.text
    _, lines = top.detail(conn, "unit", "DP-1", now, "/r", expanded=frozenset({top.PROD_PR}))
    prs = [line.ref for line in lines if isinstance(line, top.Item) and line.kind == "pr"]
    assert prs == ["https://gh/pr/8"]  # dev 대상 #7 은 숨김
    assert "1/2개 · 운영 PR 만" in text(lines)


def test_settings_edit_production_rule(db, monkeypatch):
    from stoner import prod
    conn, _ = db
    monkeypatch.setattr(prod, "remote_bases", lambda path: ["main"])
    app = top.App("/r", 5)
    app.reload()
    tab = next(i for i, s in enumerate(app.sections) if s.title == "설정")
    app.active = tab
    assert not any(it.ref == "prod:dp" for it in app.sections[tab].items)  # 레포 줄은 하위 화면에만
    app.cursor[tab] = next(i for i, it in enumerate(app.sections[tab].items) if it.ref == "page:prod")
    app.handle(10, 40)                        # Enter → 운영 브랜치 설정 화면
    assert app.sections[tab].title == "설정 › 운영 브랜치" and app.cursor[tab] == 1
    row = next(i for i, it in enumerate(app.sections[tab].items) if it.ref == "prod:dp")
    app.cursor[tab] = row
    app.handle(10, 40)                        # Enter → 편집
    assert app.editing == "prod:dp"
    app.handle(curses.KEY_RIGHT, 40)          # ←→ 로 고르기 → 사람이 정한 값으로 저장
    assert prod.confirmed(conn) == {"dp"}
    app.handle(ord("i"), 40)                  # i → 브랜치 이름 입력 (s·r·q 도 글자로 받음)
    for ch in "release":
        app.handle(ord(ch), 40)
    assert app.typing == "release"
    app.handle(10, 40)
    assert app.typing is None and prod.rules(conn)["dp"] == "release"
    app.editing = None
    app.cursor[tab] = next(i for i, it in enumerate(app.sections[tab].items) if it.ref == "prod_redetect")
    app.handle(10, 40)                        # 다시 탐지: 사람이 정한 값은 그대로
    assert prod.rules(conn)["dp"] == "release" and "다시 추정" in app.message
    app.handle(curses.KEY_LEFT, 40)           # ← → 설정으로, 커서는 들어갔던 줄
    assert app.sections[tab].title == "설정" and app.sections[tab].items[app.cursor[tab]].ref == "page:prod"


def test_memo_tab_and_details(db):
    from stoner import memo
    conn, _ = db
    with conn:
        conn.execute("UPDATE agent_session SET title = '리뷰 세션' WHERE session_id = 'sess-1'")
    mid = memo.add(conn, "배포 후 lag 확인\n대시보드 기준", author="sess-1", ticket="DP-1")
    app = top.App("/r", 5)
    app.reload()
    tab = next(i for i, s in enumerate(app.sections) if s.title == "메모")
    app.active = tab
    assert app.selected().kind == "memo_new"
    app.handle(curses.KEY_DOWN, 40)
    assert app.selected().kind == "memo" and "배포 후 lag 확인" in app.selected().text
    app.handle(10, 40)                        # Enter → 메모 상세 (본문 전체·남긴 세션)
    body = text(app.detail[1])
    assert app.detail[2] == "memo" and "대시보드 기준" in body and "sess-1" in body
    assert memo.edit(conn, mid, "배포 후 lag 확인\n" + "대시보드 기준 " * 30).body
    scr = FakeScreen(30, 80)
    app.reload()
    app.draw(scr)                             # 그릴 때 정해진 폭으로 긴 줄을 접음 (화면 밖으로 잘리지 않음)
    screen = "\n".join(scr.line(y) for y in range(30))
    assert app.detail_w and screen.count("대시보드 기준") == 30
    assert memo.edit(conn, mid, "배포 후 lag 확인\n대시보드 기준").body
    app.reload()
    app.handle(ord("x"), 40)                  # x → 끝냄
    assert memo.get(conn, mid).done_at is not None and "끝남" in text(app.detail[1])
    app.handle(ord("x"), 40)                  # 다시 x → 되돌림
    assert memo.get(conn, mid).done_at is None
    _, lines = top.detail(conn, "unit", "DP-1", time.time(), "/r")
    assert any(isinstance(x, top.Item) and x.kind == "memo" and x.ref == str(mid) for x in lines)
    _, lines = top.detail(conn, "session", "sess-1", time.time(), "/r")
    assert "이 세션이 남긴 메모 1" in text(lines)


def test_write_memo_in_top(db):
    from stoner import memo
    conn, _ = db
    app = top.App("/r", 5)
    app.reload()
    app.active = next(i for i, s in enumerate(app.sections) if s.title == "메모")
    app.handle(ord("n"), 40)                  # 메모 탭에서 n → 입력창 (작업 없음)
    assert app.compose["mode"] == "memo" and app.compose["unit"] is None
    for ch in "릴리스 노트":
        app.compose_key(ch)
    app.compose_key("\x1b\r")                # Shift+Enter → 줄바꿈
    app.compose_key("x")
    app.compose_key("\t")                     # 메모는 방식 전환 없음
    assert app.compose["mode"] == "memo"
    app.compose_key("\r")                     # Enter → 저장
    assert app.compose is None and "남김" in app.message
    saved = memo.find(conn)[0]
    assert saved.body == "릴리스 노트\nx" and saved.unit is None and saved.author is None
    app.open_detail("unit", "DP-1")           # 작업 상세의 메모 제목 줄 Enter → 그 작업에 붙는 메모
    row = next(i for i, x in enumerate(app.detail[1]) if isinstance(x, top.Item) and x.kind == "memo_new")
    app.dcursor = row
    app.handle(10, 40)
    assert app.compose == {"sid": None, "text": "", "mode": "memo", "unit": "DP-1"}
    app.compose_key("\x1b")                   # Esc → 취소
    assert app.compose is None and "취소" in app.message
    app.handle(ord("n"), 40)                  # 작업 상세에서 n 도 같음
    app.compose_key("확인")
    app.compose_key("\r")
    assert memo.find(conn, unit="DP-1")[0].body == "확인"


def test_memo_letterbox_edits_at_cursor_and_wraps(db):
    app = top.App("/r", 5)
    app.reload()
    app.new_memo("DP-1")
    for ch in "배포 확인":
        app.compose_key(ch)
    app.compose_key("\x1b\r")                # Shift+Enter → 둘째 줄
    for ch in "lag":
        app.compose_key(ch)
    app.compose_key(curses.KEY_UP)            # 윗줄 같은 칸(3) → '배포 |확인'
    app.compose_key("후")
    assert app.compose["text"] == "배포 후확인\nlag"
    app.compose_key(" ")
    app.compose_key(curses.KEY_END)
    app.compose_key("\x7f")                   # 줄 끝에서 지움
    app.compose_key(curses.KEY_DOWN)
    app.compose_key(curses.KEY_HOME)
    app.compose_key("- ")
    assert app.compose["text"] == "배포 후 확\n- lag"
    app.compose_key("x" * 200)                # 상자 폭을 넘는 줄은 접어서 보여 줌
    scr = FakeScreen(24, 110)
    app.draw(scr)
    lines = [scr.line(y) for y in range(24)]
    assert any("✎ 새 메모" in x and "DP-1" in x for x in lines) and any("배포 후 확" in x for x in lines)
    assert sum("│" in x and "xxxx" in x for x in lines) >= 2 and any("esc" in x and "취소" in x for x in lines)
    assert any("╭" in x for x in lines) and any("╰" in x for x in lines)
    app.compose_key("\r")
    assert app.compose is None and "남김" in app.message


def test_wrap_lines_breaks_at_spaces_and_tracks_cursor():
    assert top.wrap_lines("가나다 라마바", 4, 8) == ([("가나다 ", True), ("라마바", True)], (1, 0))
    assert top.wrap_lines("x" * 12 + "\n줄", 13, 5) == (
        [("xxxxx", True), ("xxxxx", True), ("xx", True), ("줄", False)], (3, 0))  # 공백 없으면 글자 단위
    assert top.wrap_lines("", 0, 10) == ([("", True)], (0, 0))


def test_edit_memo_in_top(db):
    from stoner import memo
    conn, _ = db
    mid = memo.add(conn, "배포 확인", ticket="DP-1")
    app = top.App("/r", 5)
    app.reload()
    app.active = next(i for i, s in enumerate(app.sections) if s.title == "메모")
    app.handle(curses.KEY_DOWN, 40)
    app.handle(ord("e"), 40)                  # e → 지금 내용을 채운 입력 상자 (커서는 끝)
    assert app.compose["edit"] == mid and app.compose["text"] == "배포 확인" and app.compose["unit"] == "DP-1"
    app.compose_key(curses.KEY_HOME)
    for ch in "prod ":
        app.compose_key(ch)
    scr = FakeScreen(24, 110)
    app.draw(scr)
    assert any(f"메모 #{mid} 수정" in scr.line(y) for y in range(24))
    app.compose_key("\r")
    assert memo.get(conn, mid).body == "prod 배포 확인" and "고침" in app.message
    assert len(memo.find(conn)) == 1          # 새 메모가 아니라 그 메모가 바뀜
    app.open_detail("memo", str(mid))
    app.handle(ord("e"), 40)                  # 메모 상세에서도 e
    assert app.compose["edit"] == mid


def test_memo_source_label():
    from stoner.memo import Memo
    assert top.memo_source(Memo(1, "x", None, None, None, 0, None), {}) == "직접"
    assert top.memo_source(Memo(2, "x", "abcdef123456", None, None, 0, None), {"abcdef123456": "리뷰 세션"}) == "리뷰 세션"
    assert top.memo_source(Memo(3, "x", "abcdef123456", None, None, 0, None), {}) == "abcdef12"


def test_open_goals_group_live_sessions_without_guessing_from_titles(db):
    from stoner import agents, goals, tags, tasks
    conn, _ = db
    now = time.time()
    live = agents.LiveSessions({sid: os.getpid() for sid in ("sess-1", "lead", "child", "other")}, {"claude"})
    with conn:
        for sid in ("lead", "child", "other"):
            conn.execute("INSERT INTO agent_session(session_id,agent,pid,started_at,last_seen_at,title) VALUES "
                         "(?,'claude',?,?,?,?)", (sid, os.getpid(), now, now + 3, "Release schedule" if sid == "lead" else "goal #launch orchestrator"))
        for name in ("launch", "waiting", "closed", "absent"):
            goals.add(conn, name, "Keep it simple", "2099-09-01", ["One", "Two", "Removed"], now)
        goals.register_orchestrator(conn, "launch", "lead", now)
        goals.register_orchestrator(conn, "absent", "gone", now)
        goals.close(conn, "closed", "done", now)
        goals.check(conn, "launch", 1, "done", now)
        conn.execute("UPDATE goal_key_result SET removed_at=? WHERE goal='launch' AND seq=3", (now,))
        tid = tasks.add(conn, "Tagged worker", now, owner="sess-1")
        tags.add_task(conn, tid, ["launch", "waiting"], now, "manual")
        old = tasks.add(conn, "Done", now, owner="other", state="done")
        tags.add_task(conn, old, ["launch"], now, "manual")
        mid = mailbox.send(conn, kind="handoff", to_type="session", to_value="child", sender="lead",
                           body="Do a check", tags=["launch"], now=now, sender_verified=True)

    def sessions(limit=None):
        return top.session_work_sections(conn, now, "/r", limit, 10, processes=live, read_only=True)[0]

    section = sessions()
    rendered = top.render_text([section], 78)
    assert "목표 담당 #launch" in rendered and "핵심 결과 1/2" in rendered and "2099-09-01" in rendered
    assert "Release schedule" in rendered
    assert "#absent" in rendered and "담당 미접속" in rendered and "#waiting" in rendered and "미배정" in rendered
    assert "목표 담당 미배정" in rendered
    assert "진행 중 1" in rendered and "접속 작업자 1" in rendered
    assert "#closed" not in rendered and "gone" not in rendered
    rows = [item for item in section.items if item.kind == "session"]
    assert [i.ref for i in rows] == ["lead", "child", "sess-1", "other"]
    assert rows[0].bold and "작업자" in rows[1].text and "작업자" in rows[2].text and "작업자" not in rows[3].text
    assert [i.ref for i in sessions(1).items if i.kind == "session"] == ["lead"]
    with conn:
        lead_task = tasks.add(conn, "Plan release", now, owner="lead")
    board = {row.ref: row for row in top.task_section(conn, now).items}
    assert "◆ #launch" in board[str(lead_task)].cells[3][0]
    assert "◆" not in board[str(tid)].cells[3][0]
    with conn:
        tags.rename_tag(conn, "launch", "renamed", now + 1)
        tags.remove_task(conn, tid, ["waiting"], now + 1)
    rows = [i for i in sessions().items if i.kind == "session"]
    assert "담당 #renamed" in rows[0].text and "작업자" in rows[1].text and "#waiting" not in rows[2].text
    with conn:
        mailbox.ack(conn, mid, "child", now + 2, "completed")
        goals.close(conn, "renamed", "done", now + 3)
    assert "#renamed" not in top.render_text([sessions()])
    assert all("목표 담당" not in i.text for i in sessions().items if i.kind == "session")
    assert all("작업자" not in i.text for i in sessions().items)


def _board_app(conn, now):
    from stoner import tasks
    with conn:
        conn.execute("UPDATE agent_session SET title='Release worker', pid=? WHERE session_id='sess-1'", (os.getpid(),))
        conn.execute("INSERT INTO session_wait(session_id,since,reason,tool_use_id) VALUES('sess-1',?,'permission','use-1')",
                     (now - 2820,))
        conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,state,created_at,wait_key) "
                     "VALUES('t','sess-1','permission','Bash','git push origin feature/a','expired',?,'use-1')", (now - 2820,))
        waiting = tasks.add(conn, "배포 전에 재시도 상한을 설정으로 빼기", now, owner="sess-1")
        for i in range(12):
            tasks.add(conn, f"Plain {i}", now - i, next_step="Write tests" if i % 2 else None)
    app = top.App("/r", 5)
    app.reload()
    app.cursor[1] = 0
    return app, waiting


@pytest.mark.parametrize("cols", [48, 80, 132, 170])
def test_task_list_keeps_the_wait_reason_at_every_width(db, cols):
    conn, _ = db
    app, waiting = _board_app(conn, time.time())
    screen = FakeScreen(40, cols)
    app.draw(screen)
    lines = [screen.line(y) for y in range(40)]
    row = next(i for i, line in enumerate(lines) if f"#{waiting} " in line)
    shown = "".join(lines[row:row + 2])
    assert "배포 전에 재시도" in lines[row] and "권한 확인 대기 47분" in shown
    if cols >= 80:
        assert "Bash · git push" in shown
    if cols < app.ICON_TABS_W:
        assert "메모 0" not in "".join(lines) and any("✎" in line for line in lines)


@pytest.mark.parametrize("cols", [48, 80, 132, 170])
def test_session_list_shows_what_each_session_waits_for(db, cols):
    from stoner import goals, tags
    conn, _ = db
    now = time.time()
    app, waiting = _board_app(conn, now)
    with conn:
        for sid, title in (("lead", "릴리스 담당"), ("plain", None)):
            conn.execute("INSERT INTO agent_session(session_id,agent,pid,started_at,last_seen_at,title) VALUES(?,'claude',?,?,?,?)",
                         (sid, os.getpid(), now, now, title))
        for name, due in (("launch", "2099-01-01"), ("later", "2099-02-01")):
            goals.add(conn, name, "Ship", due, ["Ready"], now)
            tags.add_task(conn, waiting, [name], now, "manual")
        goals.register_orchestrator(conn, "launch", "lead", now)
        conn.execute("INSERT INTO session_wait(session_id,since,reason) VALUES('lead',?,'question')", (now - 600,))
    app.reload()
    app.active = 2
    screen = FakeScreen(40, cols)
    app.draw(screen)
    lines = [screen.line(y) for y in range(40)]
    lead = next(i for i, line in enumerate(lines) if "릴리스 담당" in line)
    assert "#launch" in lines[lead] and "질문 대기 10분 · 핵심 결과 0/1" in lines[lead + 1]
    worker = next(i for i, line in enumerate(lines) if "Release worker" in line)
    assert worker > lead and "↳" in lines[worker] and "권한 확인 대기 47분" in lines[worker + 1]
    if cols >= 80:
        assert "Bash · git push" in lines[worker + 1] and "claude" in lines[worker]
        assert ("↳ 작업자 #launch #later · Release worker" if cols == 132 else "↳ #later · Release worker") in lines[worker]
        assert ("sess-1" in lines[worker]) == (cols == 132)  # 넓은 본문에서는 ID 까지
    assert any("plain" in line for line in lines)  # 제목 없는 세션은 ID 로
    text = top.once("/r", 200)
    assert "권한 확인 대기 47분" in text and "git push" not in text


@pytest.mark.parametrize("cols", [48, 80, 200])
def test_waiting_goal_lead_keeps_progress_before_a_long_request(db, cols):
    from stoner import goals
    conn, _ = db
    now = time.time()
    app, _ = _board_app(conn, now)
    command = "git push origin " + "very-long-branch-" * 8
    with conn:
        conn.execute("INSERT INTO agent_session(session_id,agent,pid,started_at,last_seen_at,title) VALUES('lead','claude',?,?,?,'담당')",
                     (os.getpid(), now, now))
        goals.add(conn, "launch", "Ship", "2099-01-01", ["Ready"], now)
        goals.register_orchestrator(conn, "launch", "lead", now)
        conn.execute("INSERT INTO session_wait(session_id,since,reason) VALUES('lead',?,'permission')", (now - 600,))
        conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,command,state,created_at) "
                     "VALUES('tok-lead','lead','permission','Bash',?,?,'sent',?)", (command, command, now - 600))
    app.reload()
    app.active = 2
    screen = FakeScreen(40, cols)
    app.draw(screen)
    lines = [screen.line(y) for y in range(40)]
    line = lines[next(i for i, text in enumerate(lines) if "담당" in text and "#launch" in text) + 1]
    assert "권한 확인 대기 10분 · 핵심 결과 0/1" in line
    if cols >= 80:
        assert "2099-01-01" in line
    # 목록에서 잘린 명령은 상세에 끝까지 (할 일이 없는 세션도)
    _, detail = top.detail(conn, "session", "lead", now, "/r", cols=60)
    texts = [getattr(x, "text", x) for x in detail]
    assert "권한 확인 대기 10분" in " ".join(texts) and command.replace(" ", "") in "".join(texts).replace(" ", "")
    app.open_detail("session", "lead")
    app.draw(screen)
    assert screen.getmaxyx()[1] == cols
    body = "".join(screen.line(y).split("│")[-1] for y in range(40)).replace(" ", "")
    assert command.replace(" ", "") in body  # 처음 열 때도 화면 폭에 맞게 접힘
    with conn:
        conn.execute("UPDATE session_wait SET cleared_at=? WHERE session_id='lead'", (now,))
    _, detail = top.detail(conn, "session", "lead", now, "/r", cols=60)
    assert "권한 확인 대기" not in " ".join(getattr(x, "text", x) for x in detail)


def test_compact_sessions_keep_the_worktree_when_it_fits():
    item = top.Item("", "session", "a", cells=[("id", ""), ("claude", ""), ("제목", ""), ("1", ""), ("cmux", ""), ("방금", ""), ("repo-x", "")])
    item.brief = "제목"
    for w, headers in ((40, ["제목"]), (60, ["제목", "에이전트", "마지막"]), (80, ["제목", "에이전트", "마지막", "worktree"])):
        rows, shown = top.narrow_sessions([item], w)
        assert shown == headers and len(rows[0].cells) == len(headers)
    item.cells[6] = ("-", "")
    assert len(top.narrow_sessions([item], 80)[1]) == 3


@pytest.mark.parametrize("style", ["badge", "panel", "table"])
def test_narrow_task_list_never_shows_a_row_under_another_group(db, style):
    from stoner import tasks
    conn, _ = db
    now = time.time()
    with conn:
        for state in ("review", "waiting-session", "done"):
            for i in range(3):
                tasks.add(conn, f"{state} {i}", now - i, state=state)
    app, _ = _board_app(conn, now)
    app.style = style
    items = {item.ref: item.group[0] for item in app.sections[1].items}
    for rows in range(12, 45):
        for cursor in (0, 8, len(items) - 1):
            app.cursor[1] = cursor
            screen = FakeScreen(rows, 80)
            app.draw(screen)
            group = None
            for y in range(4, rows - 1):
                line = screen.line(y)
                group = next((g for g in items.values() if g in line), group)
                ref = next((ref for ref in items if f"#{ref} " in line), None)
                assert ref is None or items[ref] == group, (rows, cursor, line)


def test_old_requests_do_not_stand_in_for_the_open_prompt(db, capsys):
    conn, _ = db
    now = time.time()
    _board_app(conn, now)
    with conn:
        conn.execute("INSERT INTO remote_ask(token,session_id,kind,summary,state,created_at) "
                     "VALUES('q','sess-1','question','Which region?','sent',?)", (now - 5,))
        conn.execute("INSERT INTO remote_ask(token,session_id,kind,tool_name,summary,state,created_at,wait_key) "
                     "VALUES('old','sess-1','permission','Bash','ls','sent',?,'use-0')", (now - 3000,))
    assert top.waiting_for(conn, "sess-1", now) == "Bash · git push origin feature/a"
    # The request text stays on the interactive screen. Plain output is readable by any session.
    assert "git push" not in top.once("/r", 200) and "권한 확인 대기 47분" in top.once("/r", 200)
    with conn:
        conn.execute("UPDATE session_wait SET tool_use_id='use-2'")
    assert top.waiting_for(conn, "sess-1", now) == ""


@pytest.mark.parametrize("rows", [9, 12, 16])
def test_narrow_task_list_always_shows_the_selected_row_and_its_group(db, rows):
    conn, _ = db
    app, _ = _board_app(conn, time.time())
    items = app.sections[1].items
    for cursor in range(len(items)):
        app.cursor[1] = cursor
        screen = FakeScreen(rows, 80)
        app.draw(screen)
        body = [screen.line(y).split("│", 1)[-1] for y in range(rows)]
        at = next(i for i, line in enumerate(body) if "▎" in line and f"#{items[cursor].ref} " in line)
        if items[cursor].sub or items[cursor].ask:
            assert "└" in body[at + 1]
        assert rows == 9 or any(items[cursor].group[0] in line for line in body[:at])


def test_task_detail_says_what_the_session_waits_for(db):
    conn, _ = db
    now = time.time()
    _, waiting = _board_app(conn, now)
    _, lines = top.detail(conn, "task", str(waiting), now, "/r")
    text = [line.text if isinstance(line, top.Item) else line for line in lines]
    at = text.index(next(line for line in text if "권한 확인 대기 47분" in line))
    assert text[at + 1].strip() == "Bash · git push origin feature/a"
    assert at < next(i for i, line in enumerate(text) if "원 요청" in line)
    with conn:
        conn.execute("UPDATE remote_ask SET danger='rm -rf', command='rm -rf build', summary='hidden'")
    assert top.waiting_for(conn, "sess-1", now) == "⚠ 위험 확인 (rm -rf) · Bash · rm -rf build"
    with conn:
        conn.execute("UPDATE remote_ask SET danger='비밀값', command='mysql --password hunter2'")
    assert "hunter2" not in top.waiting_for(conn, "sess-1", now)
    with conn:
        conn.execute("DELETE FROM remote_ask")
    _, lines = top.detail(conn, "task", str(waiting), now, "/r")
    assert "  그 세션 탭에서 확인" in lines


def test_goal_worker_needs_an_open_tagged_task_or_current_verified_delegation(db):
    from stoner import goals, tags, tasks
    conn, _ = db
    now = time.time()
    live = {sid: {"seen": now} for sid in ("sess-1", "verified", "expired", "other", "unverified", "removed")}
    with conn:
        goals.add(conn, "launch", "Release", "2099-06-01", ["Review"], now)
        goals.register_orchestrator(conn, "launch", "sess-1", now)
        for sid in ("verified", "expired", "other", "unverified", "removed"):
            mid = mailbox.send(conn, kind="handoff", to_type="session", to_value=sid,
                               sender="other" if sid == "other" else "sess-1", sender_verified=sid != "unverified",
                               body="Work", tags=["launch"], now=now, ttl=1 if sid == "expired" else 60)
        task_id = tasks.add(conn, "Remove this tag", now, handoff_id=mid)
        tags.add_task(conn, task_id, ["launch"], now, "manual")
        tags.remove_task(conn, task_id, ["launch"], now + 1)
    writes = conn.total_changes
    assert goals.session_groups(conn, live, now + 2)[0]["workers"] == ["verified"]
    assert goals.session_groups(conn, {}, now + 2)[0]["status"] == "offline"
    assert conn.total_changes == writes


def test_goal_role_transfer_keeps_the_selected_session_and_updates_its_detail(db, monkeypatch):
    from stoner import agents, goals
    conn, _ = db
    now = time.time()
    with conn:
        conn.execute("INSERT INTO agent_session(session_id,agent,pid,started_at,last_seen_at) VALUES "
                     "('next','claude',?,?,?)", (os.getpid(), now, now))
        goals.add(conn, "launch", "Release", "2099-06-01", ["Review"], now)
        goals.add(conn, "later", "Future", "2099-08-01", ["Prepare"], now)
        goals.register_orchestrator(conn, "launch", "sess-1", now)
    live = agents.LiveSessions({"sess-1": os.getpid(), "next": os.getpid()}, {"claude"})
    monkeypatch.setattr(agents, "live_sessions", lambda: live)
    monkeypatch.setattr(top.adapters, "herdr_agents", lambda: {"sess-1": {"pane_id": "p1"}})
    app = top.App("/r", 5)
    app.reload()
    app.active = next(i for i, s in enumerate(app.sections) if s.meta.get("sessions") is True)
    app.on_tabs = False
    assert app.selected().ref == "sess-1"
    app.open_selected()
    app.dcursor = next(i for i, line in enumerate(app.detail[1]) if isinstance(line, top.Item) and line.kind == "goal")
    assert "#launch" in app.detail_line().text
    app.handle(10, 40)
    assert app.detail[2:] == ("goal", "launch") and "Review" in text(app.detail[1])
    app.handle(27, 40)
    assert app.detail[2:] == ("session", "sess-1")
    with conn:
        goals.register_orchestrator(conn, "launch", "next", now + 1, replace=True)
    app.reload()
    assert not any(isinstance(line, top.Item) and line.kind == "goal" for line in app.detail[1])
    app.handle(27, 40)
    assert app.selected().ref == "sess-1" and "목표 담당" not in app.selected().text
    assert app.sections[app.active].items[0].ref == "next"
    app.cursor[app.active] = 1
    assert app.selected().kind == "goal"
    app.handle(ord("m"), 40)
    assert not app.compose
    app.open_selected()
    assert app.detail[2:] == ("goal", "later") and "Prepare" in text(app.detail[1])


def test_session_without_worktree_is_listed_with_role(db, tmp_path):
    """git 저장소 밖에서 뜬 세션(stoner listen 이 띄운 dispatcher 등)도 살아 있으면 세션 목록에 나옴."""
    conn, _ = db
    plain = tmp_path / "plain"
    plain.mkdir()
    hook.handle("claude", {"session_id": "disp-1", "hook_event_name": "SessionStart", "cwd": str(plain)}, time.time())
    from stoner import ingress
    with conn:
        ingress.assign(conn, "disp-1", time.time())
    sections = top.frame(conn, time.time(), "/r")
    live = next(s for s in sections if s.title.startswith("살아"))
    assert {i.ref for i in live.items} == {"disp-1", "sess-1"}
    assert "[dispatcher]" in top.render_text([live], 160)



# ---------- 세션 이동: herdr 우선, cmux 대체 ----------

def _fake_run(calls, code=0):
    return lambda args, **kw: calls.append(args) or type("R", (), {"returncode": code, "stderr": "", "stdout": ""})()


def test_focus_session_prefers_herdr_then_cmux_then_none(monkeypatch):
    calls = []
    monkeypatch.setattr(top.subprocess, "run", _fake_run(calls))
    cmux = []
    monkeypatch.setattr(top.adapters, "cmux_focus", lambda surface: cmux.append(surface) or (True, "작업공간"))
    # herdr pane 이 있으면 cmux surface 가 있어도 herdr
    msg = top.focus_session("s1", {"s1": {"pane_id": "w1:p1"}}, "SURF-1")
    assert calls == [["herdr", "agent", "focus", "w1:p1"]] and cmux == [] and "w1:p1" in msg
    # herdr 에 없으면 cmux
    msg = top.focus_session("s1", {}, "SURF-1")
    assert cmux == ["SURF-1"] and msg == "cmux 작업공간 로 이동"
    # herdr 에 없고 Orca 터미널이 있으면 cmux 보다 Orca
    msg = top.focus_session("s1", {}, "SURF-1", "term_a")
    assert calls[-1] == ["orca", "terminal", "switch", "--terminal", "term_a"] and cmux == ["SURF-1"] and "Orca" in msg
    # 모두 없음
    assert top.focus_session("s1", {}, None) == "herdr·Orca·cmux 밖 세션이라 이동 불가"
    monkeypatch.setattr(top.adapters, "cmux_focus", lambda surface: (False, "denied"))
    assert "denied" in top.focus_session("s1", {}, "SURF-1")


TREE = {"windows": [{"id": "WIN-1", "workspaces": [
    {"id": "WS-A", "title": "개인", "panes": [{"surface_ids": ["S-X"]}]},
    {"id": "WS-B", "title": "선택된 다른 탭 제목", "panes": [
        {"surface_ids": ["S-Y"]},
        {"surface_ids": ["S-Z"], "surfaces": [{"id": "S-Z", "title": "stoner-dispatcher"}]}]}]}]}


def test_cmux_locate_and_focus_commands(monkeypatch):
    import json
    from stoner import adapters
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "/bin/cmux")
    monkeypatch.setattr(adapters, "run", lambda args, **kw: json.dumps(TREE) if "tree" in args else None)
    assert adapters.cmux_locate("S-Z") == {"window": "WIN-1", "workspace": "WS-B", "title": "stoner-dispatcher"}
    assert adapters.cmux_locate("S-Y")["title"] == "선택된 다른 탭 제목"  # 탭 제목을 모르면 workspace 제목
    assert adapters.cmux_locate("NOPE") is None
    calls = []
    monkeypatch.setattr(adapters.subprocess, "run", _fake_run(calls))
    assert adapters.cmux_focus("S-Z") == (True, "stoner-dispatcher")
    assert [c[1] for c in calls] == ["focus-window", "select-workspace", "focus-panel"]
    assert calls[1][1:] == ["select-workspace", "--workspace", "WS-B", "--window", "WIN-1"]
    assert calls[2][1:3] == ["focus-panel", "--panel"] and calls[2][3] == "S-Z"
    calls.clear()
    monkeypatch.setattr(adapters.subprocess, "run", _fake_run(calls, code=1))
    ok, err = adapters.cmux_focus("S-Z")
    assert not ok and len(calls) == 1  # 첫 단계에서 실패하면 멈춤
    monkeypatch.setattr(adapters, "cmux_cli", lambda: None)
    assert adapters.cmux_focus("S-Z")[0] is False


def test_session_detail_shows_cmux_place_and_g_uses_it(db, monkeypatch):
    conn, _ = db
    with conn:
        conn.execute("UPDATE agent_session SET cmux_surface = 'S-Z' WHERE session_id = 'sess-1'")
    monkeypatch.setattr(top.adapters, "herdr_agents", lambda: {})
    monkeypatch.setattr(top.adapters, "cmux_locate", lambda surface: {"window": "W", "workspace": "WS-B",
                                                                    "title": "stoner-dispatcher"})
    app = top.App("/r", 5)
    app.reload()
    app.open_detail("session", "sess-1")
    body = "\n".join(line.text if isinstance(line, top.Item) else line for line in app.detail[1])
    assert "cmux         stoner-dispatcher  → g 로 이동" in body
    focused = []
    monkeypatch.setattr(top.adapters, "cmux_focus", lambda surface: focused.append(surface) or (True, "stoner-dispatcher"))
    app.detail = None
    app.active = 2
    app.handle(ord("g"), 40)
    assert focused == ["S-Z"] and "cmux" in app.message
    # cmux 에서 못 찾으면 그렇게 표시
    monkeypatch.setattr(top.adapters, "cmux_locate", lambda surface: None)
    app.open_detail("session", "sess-1")
    body = "\n".join(line.text if isinstance(line, top.Item) else line for line in app.detail[1])
    assert "cmux 에서 못 찾음" in body


def test_settings_edit_peer_policy(db, monkeypatch):
    """설정 › 사람 간 메시지: blacklist·whitelist 고르기와 목록 입력이 relay 로 감."""
    from stoner import store
    from stoner.channels.slack import relay as slack_relay
    conn, _ = db
    with conn:
        store.set_setting(conn, "slack_mode", "relay")
    state = {"mode": "blacklist", "allow": [], "deny": []}
    calls = []

    class FakeRelay:
        def peer(self, **change):
            calls.append(change)
            if change.get("mode"):
                state["mode"] = change["mode"]
            for which in ("allow", "deny"):
                state[which] = [u for u in state[which] if u["user_id"] not in change.get(f"{which}_remove", [])]
                state[which] += [{"user_id": f"U{r.upper()}", "name": r} for r in change.get(f"{which}_add", [])]
            return {k: list(v) if isinstance(v, list) else v for k, v in state.items()}

    monkeypatch.setattr(slack_relay, "from_settings", lambda c: FakeRelay())
    app = top.App("/r", 5)
    app.reload()
    tab = next(i for i, s in enumerate(app.sections) if s.title == "설정")
    app.active = tab
    app.cursor[tab] = next(i for i, it in enumerate(app.sections[tab].items) if it.ref == "page:peer")
    app.handle(10, 40)                        # Enter → 사람 간 메시지 화면 (relay 에서 읽음)
    assert app.sections[tab].title == "설정 › 사람 간 메시지" and calls == [{}]
    app.cursor[tab] = next(i for i, it in enumerate(app.sections[tab].items) if it.ref == "peer_list:deny")
    app.handle(10, 40)                        # Enter → 바로 입력
    for ch in "alice,eve":
        app.handle(ord(ch), 40)
    app.handle(10, 40)
    assert app.typing is None and app.editing is None
    assert [u["name"] for u in state["deny"]] == ["alice", "eve"]
    app.cursor[tab] = next(i for i, it in enumerate(app.sections[tab].items) if it.ref == "peer_list:deny")
    app.handle(10, 40)
    assert app.typing == "alice,eve"          # 지금 목록이 채워져 있음
    for _ in "eve":
        app.handle(127, 40)
    app.handle(10, 40)                        # eve 는 빠짐
    assert [u["name"] for u in state["deny"]] == ["alice"]
    app.cursor[tab] = next(i for i, it in enumerate(app.sections[tab].items) if it.ref == "peer_mode")
    app.handle(10, 40)
    app.handle(curses.KEY_RIGHT, 40)          # blacklist → whitelist
    assert state["mode"] == "whitelist" and "whitelist" in app.message
    app.handle(27, 40)
    app.handle(curses.KEY_LEFT, 40)           # ← → 설정으로, 커서는 들어갔던 줄
    item = app.sections[tab].items[app.cursor[tab]]
    assert item.ref == "page:peer" and item.cells[1][0] == "whitelist 0명만"


def test_task_message_key_replies_to_owner(db, monkeypatch):
    conn, _ = db
    now = time.time()
    monkeypatch.setattr(top.adapters, "push", lambda *a: None)
    with conn:
        hid = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="sess-1",
                           body="일", now=now - 300, subject="일")
        a = top.tasks.add(conn, "맡긴 일", now - 300, owner="sess-1", handoff_id=hid)
        b = top.tasks.add(conn, "주인 없는 일", now - 200)
    app = top.App("/r", 5)
    app.reload()
    app.active = 1
    items = app.sections[1].items
    app.cursor[1] = next(i for i, it in enumerate(items) if it.kind == "task" and it.ref == str(b))
    app.handle(ord("m"), 40)
    assert app.compose is None and "맡은 세션 없음" in app.message
    app.cursor[1] = next(i for i, it in enumerate(items) if it.kind == "task" and it.ref == str(a))
    app.handle(ord("m"), 40)
    assert app.compose == {"sid": "sess-1", "text": "", "mode": "stoner", "reply_to": hid,
                           "binding": {"task": a, "epoch": 1}}
    app.compose["text"] = "어디까지 됨?"
    app.send_compose()
    assert conn.execute("SELECT reply_to, to_value FROM message WHERE body = '어디까지 됨?'").fetchone() == (hid, "sess-1")
    with conn:
        conn.execute("UPDATE agent_session SET ended_at = ? WHERE session_id = 'sess-1'", (now,))
    app.handle(ord("m"), 40)
    assert app.compose is None and "끝남" in app.message


def test_task_board_tab_filter_focus_and_detail(db, monkeypatch):
    conn, _ = db
    now = time.time()
    with conn:
        conn.execute("UPDATE agent_session SET title = '할 일 담당' WHERE session_id = 'sess-1'")
        hid = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="sess-1",
                           body="top 에 할 일표 보여 줘\n상태별로 묶어서", now=now - 300, subject="할 일표")
        a = top.tasks.add(conn, "할 일표", now - 300, owner="sess-1", handoff_id=hid, next_step="설계안 회신")
        mailbox.send(conn, kind="reply", sender="sess-1", to_type="session", to_value="disp", reply_to=hid,
                     body="설계안 보냄\n확인 부탁", now=now - 100)
        top.tasks.add(conn, "권한 기다리는 일", now - 200, owner="sess-1", state="review")
        c = top.tasks.add(conn, "끝난 일", now - 50, state="done")
        conn.execute("INSERT INTO session_wait (session_id, since, reason) VALUES ('sess-1', ?, 'permission')", (now - 120,))
    app = top.App("/r", 5)
    app.reload()
    sec = app.sections[1]
    assert app.active == 1 and sec.tab == "할 일 2" and sec.meta["waiting"] == 2
    rows = [(it.cells[0][0], it.cells[1][0], it.cells[2][0]) for it in sec.items]
    # 주인 세션에 권한 창이 떠 있으면 둘 다 응답 대기로 묶이고, 묶음 첫 줄에만 상태 이름
    assert rows[0][0] == "내 답 필요 2" and rows[1][0] == "" and rows[2] == ("최근 완료 1", f"✓ #{c}", "끝난 일")
    assert "권한 확인 대기 2분" in sec.items[0].text and "할 일 담당" in sec.items[0].text
    assert "할 일 진행 2 · 내 답 필요 2 · 멈춤 0" in app.sections[0].items[0].text
    # f: 상태 거르기 (전체 → 내 답 필요 → 세션 끝남 → 멈춤 → 진행 중 …)
    app.handle(ord("f"), 40)
    assert app.task_filter == "waiting-user" and "거름: 내 답 필요" in app.sections[1].title
    app.handle(ord("f"), 40)
    assert app.task_filter == top.tasks.OWNER_ENDED and "거름: 세션 끝남 · 확인 필요" in app.sections[1].title
    app.handle(ord("f"), 40)
    assert app.task_filter == top.tasks.IDLE and "거름: 멈춤" in app.sections[1].title
    app.handle(ord("f"), 40)
    assert app.task_filter == "working" and app.sections[1].items[0].kind is None  # 이 상태 없음
    while app.task_filter is not None:
        app.handle(ord("f"), 40)
    # g·c: 맡은 세션으로 이동·ID 복사
    calls = []
    monkeypatch.setattr(top.adapters, "herdr_agents", lambda: {"sess-1": {"pane_id": "w1:p1"}})
    monkeypatch.setattr(top.subprocess, "run", lambda args, **kw: calls.append((args, kw.get("input"))) or
                        type("R", (), {"returncode": 0, "stderr": ""})())
    app.cursor[1] = next(i for i, it in enumerate(app.sections[1].items) if it.ref == str(a))
    app.handle(ord("g"), 40)
    assert calls[-1] == (["herdr", "agent", "focus", "w1:p1"], None)
    app.handle(ord("c"), 40)
    assert calls[-1] == (["pbcopy"], "sess-1")
    # Enter: 상세에 원 요청·마지막 회신 전문, 맡은 세션 줄은 세션 상세로
    app.handle(10, 40)
    body = text(app.detail[1])
    assert app.detail[2] == "task" and "top 에 할 일표 보여 줘\n  상태별로 묶어서" in body
    assert "설계안 보냄\n  확인 부탁" in body and "다음 할 일  설계안 회신" in body
    app.handle(ord("g"), 40)                # 상세 어디서든 g 는 맡은 세션
    assert calls[-1] == (["herdr", "agent", "focus", "w1:p1"], None)
    app.dcursor = next(i for i, line in enumerate(app.detail[1]) if isinstance(line, top.Item) and line.kind == "open_session")
    app.handle(10, 40)
    assert app.detail[2] == "session" and app.detail[3] == "sess-1"
    # 주인 없는 할 일은 이동 대상 없음
    app.detail = None
    app.cursor[1] = next(i for i, it in enumerate(app.sections[1].items) if it.ref == str(c))
    app.handle(ord("g"), 40)
    assert app.message == "맡은 세션 없음"
    app.draw(FakeScreen(20, 120))


def test_english_table_headers_keep_their_capitalized_translation(monkeypatch):
    # 같은 한국어 키가 사전에 두 번 있으면 뒤 값이 앞 값을 덮어 머리글이 'work'·'text' 로 나왔음
    monkeypatch.setenv("STONER_LANG", "en")
    assert [top.t(k) for k in ("시각", "작업", "내용")] == ["Time", "Work", "Text"]


@pytest.mark.parametrize(("lang", "pending", "expired"), [
    ("ko", "대기", "만료"), ("en", "pending", "expired"),
])
@pytest.mark.parametrize("style", ["badge", "panel", "table"])
def test_message_status_and_body_fit_narrow_list(db, monkeypatch, lang, pending, expired, style):
    conn, mid = db
    monkeypatch.setenv("STONER_LANG", lang)
    now = time.time()
    with conn:
        reply = mailbox.send(conn, kind="reply", sender="worker", to_type="session", to_value="reviewer",
                             subject=" ", body="\n  배포 로그 확인\nsecond line", reply_to=mid, now=now)
        old = mailbox.send(conn, kind="event", sender="worker", to_type="session", to_value="reviewer",
                           body="Old message", now=now - 1)
        conn.execute("UPDATE message SET expires_at = ? WHERE id = ?", (now - 0.1, old))
    app = top.App("/r", 5)
    app.reload()
    app.active = 4
    app.style = style
    screen = FakeScreen(22, 48)
    app.draw(screen)
    reply_row = next((screen.line(y) for y in range(22) if "배포 로그" in screen.line(y)), "")
    assert pending in reply_row and reply_row.index(pending) < reply_row.index("배포 로그")
    assert expired in next(screen.line(y) for y in range(22) if "Old message" in screen.line(y))
    assert app.selected().ref == reply
    app.handle(10, 22)
    app.draw(screen)
    assert app.detail[3] == reply and "second line" in text(app.detail[1])


def test_message_keeps_selected_id_after_refresh_and_bounds_after_removal(db):
    conn, mid = db
    app = top.App("/r", 5)
    app.reload()
    app.active = 4
    app.cursor[4] = next(i for i, item in enumerate(app.sections[4].items) if item.ref == mid)
    with conn:
        mailbox.send(conn, kind="event", sender="worker", to_type="session", to_value="reviewer",
                     body="New message", now=time.time())
    app.reload()
    assert app.selected().ref == mid
    app.handle(10, 22)
    with conn:
        conn.execute("DELETE FROM message WHERE id = ?", (mid,))
    app.reload()
    app.handle(27, 22)
    assert app.selected().ref and app.selected().ref != mid


@pytest.mark.parametrize(("lang", "change", "system"), [
    ("ko", "변경", "시스템"), ("en", "Change", "System"),
])
def test_events_prioritize_changes_and_filter_system_entries(db, monkeypatch, lang, change, system):
    conn, _ = db
    monkeypatch.setenv("STONER_LANG", lang)
    with conn:
        conn.executemany(
            "INSERT INTO event_log (ts, work_unit_id, kind, summary, source) VALUES (?, ?, ?, ?, ?)",
            [(390, "DP-1", "jira_status_changed", "Jira open → closed", "sync"),
             (399, None, "user_run", "Scheduled sync finished", "listen"),
             (399, None, "user_run", "Scheduled sync finished", "listen"),
             (400, "DP-1", "pr_merged", "Hidden first sync", "backfill")],
        )
    # --once 출력의 이벤트 구역은 변경을 앞으로, backfill 은 뺌
    events = top.event_section(conn, "/r/", 30, "all").items
    assert events[0].text.startswith(change) and "Jira open" in events[0].text
    # 채널(listen)에서 처리한 실행 요청 이벤트는 이제 '사용자' 로 표시 (설계 8.2)
    assert events[-1].text.startswith(top.t("사용자")) and events[-2].ref != events[-1].ref
    assert "Hidden first sync" not in text(events)
    with conn:
        conn.execute("INSERT INTO event_log (ts, work_unit_id, kind, summary, source) "
                     "VALUES (395, NULL, 'sync_note', 'Plain system note', 'sync')")
    assert all(item.text.startswith(change) for item in top.event_section(conn, "/r/", 30, "change").items)
    assert "Plain system note" in text(top.event_section(conn, "/r/", 30, "system").items)
    # 이벤트 상세(계보 노드에서 엶)는 작업으로 이어짐
    app = top.App("/r", 5)
    app.reload()
    source = next(it.ref for it in events if "Jira open" in it.text)
    app.open_detail("event", source)
    assert "Jira open → closed" in text(app.detail[1])
    app.dcursor = next(i for i, line in enumerate(app.detail[1]) if isinstance(line, top.Item) and line.kind == "open_unit")
    app.handle(10, 22)
    assert app.detail[2:] == ("unit", "DP-1")
    app.handle(27, 22)
    assert app.detail[2:] == ("event", source)
    app.handle(27, 22)
    # 흐름 창: 시간순, backfill 빼고, 위 탭 대상자를 따름
    assert [it.text.split(maxsplit=2)[2] for it in app.stream.items][:2] == ["Scheduled sync finished"] * 2
    assert "Hidden first sync" not in text(app.stream.items)
    app.handle(9, 22)  # 위 가로 탭: 사용자
    assert [item.cells[1][0] for item in app.stream.items] == [top.t("사용자")] * 2
    app.handle(9, 22)  # 위 가로 탭: 에이전트
    assert [item.kind for item in app.stream.items] == [None]


@pytest.mark.parametrize(("lang", "expired", "approved", "done"), [
    ("ko", "만료", "승인", "완료"), ("en", "expired", "Approval", "done"),
])
def test_memo_status_filter_and_approval_metadata(db, monkeypatch, lang, expired, approved, done):
    from stoner import memo

    conn, source = db
    monkeypatch.setenv("STONER_LANG", lang)
    now = time.time()
    with conn:
        approved_id = conn.execute(
            "INSERT INTO memo (body, created_at, kind, source, until_at) VALUES (?, ?, ?, ?, ?)",
            ("Release review", now, "approved", source, now - 20),
        ).lastrowid
        closed = memo.add(conn, "[완료 기록] 배포 기록", now - 10)
        memo.done(conn, closed, now)
    app = top.App("/r", 5)
    app.reload()
    app.active, app.on_tabs = 5, False
    _memo_filter_to(app, "approved")  # 승인 목록은 메모 탭 f 의 '승인'
    screen = FakeScreen(22, 48)
    app.draw(screen)
    preview = next((screen.line(y) for y in range(22) if "Release" in screen.line(y)), "")
    assert expired in preview and approved in preview
    app.handle(10, 22)
    assert app.detail[3] == str(approved_id)
    assert source in text(app.detail[1]) and expired in text(app.detail[1])
    app.handle(ord("x"), 22)
    assert memo.get(conn, approved_id).done_at is not None
    app.handle(ord("x"), 22)
    assert memo.get(conn, approved_id).done_at is not None and app.message
    app.draw(screen)
    assert app.message in screen.line(21)
    app.handle(27, 22)
    _memo_filter_to(app, "done")
    assert {it.ref for it in app.sections[5].items if it.kind == "memo"} == {str(closed)}  # 승인은 '승인' 거르기에만
    assert any(it.text.startswith(done) for it in app.sections[5].items)


def test_memo_search_full_body_unicode_and_literal_punctuation(db):
    from stoner import memo

    conn, _ = db
    found = memo.add(conn, "검색 결과\n한국어 100%")
    memo.add(conn, "다른 검색\n한국어 100x")
    app = top.App("/r", 5)
    app.reload()
    app.active = 5
    app.handle(ord("/"), 22)
    screen = FakeScreen(22, 48)
    app.draw(screen)
    assert any("메모 검색" in screen.line(y) for y in range(22))
    for char in "한국어 100%x":
        app.compose_key(char)
    app.compose_key("\x7f")
    app.compose_key("\r")
    assert {it.ref for it in app.sections[5].items if it.kind == "memo"} == {str(found)}
    assert app.selected().ref == str(found)
    app.handle(ord("/"), 22)
    app.compose_key("x")
    app.compose_key("\x1b")
    assert app.memo_query == "한국어 100%"
    app.handle(ord("/"), 22)
    app.compose_key("\x15")
    app.compose_key("\r")
    assert len([it for it in app.sections[5].items if it.kind == "memo"]) == 2


# ---------- 메시지 대상자 거르기 (docs/design/tui-audience-lineage.md 2절) ----------

AUDIENCE_CASES = [
    ("external:telegram", "session", "user"),
    ("external:net", "session", "user"),
    ("user", "session", "user"),
    ("sess-1", "channel", "user"),
    ("sess-1", "user", "user"),
    ("sess-1", "net", "user"),
    ("sess-1", "session", "agent"),
    ("sess-1", "role", "agent"),
    ("stoner", "role", "agent"),
    ("stoner", "session", "agent"),
    ("sess-1", "ticket", "agent"),
    ("sess-1", "worktree", "agent"),
    ("sess-1", "agent", "agent"),
    ("sess-1", "broadcast", "agent"),
]


@pytest.mark.parametrize(("sender", "to_type", "expected"), AUDIENCE_CASES)
def test_message_audience_uses_sender_and_to_type_only(sender, to_type, expected):
    assert top.message_audience(sender, to_type) == expected


def _raw_message(conn, mid, sender, to_type, to_value="x", body="본문", now=None):
    conn.execute("INSERT INTO message (id, kind, sender, to_type, to_value, body, state, created_at, expires_at) "
                 "VALUES (?, 'event', ?, ?, ?, ?, 'open', ?, ?)",
                 (mid, sender, to_type, to_value, body, now or time.time(), (now or time.time()) + 3600))


def test_message_audience_sql_matches_python(db):
    conn, _ = db
    with conn:
        conn.execute("DELETE FROM message")
        for i, (sender, to_type, _) in enumerate(AUDIENCE_CASES):
            _raw_message(conn, f"aud{i:04d}", sender, to_type)
    for audience in ("user", "agent"):
        got = {r[0] for r in conn.execute(f"SELECT id FROM message m WHERE {top.audience_sql(audience)}")}
        want = {f"aud{i:04d}" for i, (_, _, exp) in enumerate(AUDIENCE_CASES) if exp == audience}
        assert got == want
    assert top.audience_sql("all") == "1"


def _message_section(sections):
    return next(s for s in sections if s.meta.get("messages"))


@pytest.mark.parametrize(("lang", "plain_tab"), [("ko", "메시지 "), ("en", "Messages ")])
def test_frame_filters_messages_by_audience_before_limit(db, monkeypatch, lang, plain_tab):
    conn, mid = db
    monkeypatch.setenv("STONER_LANG", lang)
    now = time.time()
    with conn:
        _raw_message(conn, "usr00001", "external:telegram", "session", "sess-1", "사용자 요청", now - 50)
        for i in range(40):  # 최근 agent 메시지가 많아도 user 필터는 LIMIT 전에 걸러야 함
            _raw_message(conn, f"agt{i:05d}", "sess-1", "session", "sess-2", f"agent {i}", now - i)
    section = _message_section(top.frame(conn, now, "/r", msg_audience="user"))
    refs = {it.ref for it in section.items if it.kind == "message"}
    assert refs == {"usr00001"}
    assert section.tab == plain_tab + "1"  # 옆 탭 이름엔 대상자를 안 붙임 (위 가로 탭이 보여 줌)
    section = _message_section(top.frame(conn, now, "/r", msg_audience="agent"))
    assert "usr00001" not in {it.ref for it in section.items} and section.tab.startswith(plain_tab)


def test_message_direction_and_channel_send_status(db):
    conn, _ = db
    now = time.time()
    with conn:
        conn.execute("DELETE FROM message")
        _raw_message(conn, "in000001", "external:telegram", "session", "sess-1", "직접 요청", now - 5)
        _raw_message(conn, "fw000001", "external:telegram", "session", "sess-1", "전달 글", now - 4)
        _raw_message(conn, "ok000001", "sess-1", "channel", "telegram", "보낸 답", now - 3)
        _raw_message(conn, "ng000001", "sess-1", "channel", "telegram", "실패한 답", now - 2)
        _raw_message(conn, "sy000001", "stoner", "role", "dispatcher", "재배정", now - 1)
        _raw_message(conn, "rl000001", "sess-1", "role", "dispatcher", "[경유 요청 → channel:telegram]\n결과", now)
        for ext, mid, fwd in (("e1", "in000001", 0), ("e2", "fw000001", 1)):
            conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, forwarded, status, "
                         "message_id, received_at) VALUES ('telegram', ?, 't', 'u', 'x', ?, 'routed', ?, ?)",
                         (ext, fwd, mid, now))
        conn.execute("INSERT INTO outbound (message_id, channel, status, updated_at) VALUES ('ok000001', 'telegram', 'sent', ?)", (now,))
        conn.execute("INSERT INTO outbound (message_id, channel, status, updated_at) VALUES ('ng000001', 'telegram', 'failed', ?)", (now,))
    items = {it.ref: [c for c, _ in it.cells] for it in top.message_items(conn, now, 30)}
    assert "⇢" in items["in000001"][0] and "받음" in items["in000001"]
    assert "⇢" in items["fw000001"][0] and "전달됨" in items["fw000001"]
    assert items["ok000001"][0].startswith("발송") and "⇠" in items["ok000001"][0] and "답장" in items["ok000001"]
    assert items["ng000001"][0].startswith("실패")
    assert "시스템" in items["sy000001"] and "⇢" not in items["sy000001"][0]
    assert "경유" in items["rl000001"]


def test_tab_cycles_audience_and_keeps_other_filters(db):
    conn, _ = db
    with conn:
        _raw_message(conn, "usr00002", "external:telegram", "session", "sess-1", "사용자 요청")
    app = top.App("/r", 5)
    app.reload()
    app.active = next(i for i, s in enumerate(app.sections) if s.meta.get("messages"))
    for _ in range(3):
        app.handle(9, 22)
        assert app.cursor[app.active] == 0
    assert app.audience == "all"
    assert app.memo_filter == "open" and app.task_filter is None
    app.handle(9, 22)
    msgs = _message_section(app.sections)
    assert {it.ref for it in msgs.items if it.kind == "message"} == {"usr00002"}
    assert top.t("Tab 대상(전체·사용자·에이전트)") in app.keys_hint()
    app.handle(ord("f"), 22)  # 메시지 탭의 f 는 이제 아무것도 안 바꿈
    assert app.audience == "user"


def test_tab_and_feed_filters_reload_only_the_feed_sections(db, monkeypatch):
    """Tab·메모 f 는 메시지·메모 구역과 이벤트 흐름만 다시 읽음 (프로세스 목록·작업 표·할 일은 그대로).
    전체 다시 읽기는 ps·lsof 를 돌려서 키를 누를 때마다 수백 ms 걸림."""
    conn, _ = db
    with conn:
        _raw_message(conn, "usr00009", "external:telegram", "session", "sess-1", "사용자 요청")
        _raw_message(conn, "agt00009", "sess-1", "session", "sess-2", "에이전트끼리")
    app = top.App("/r", 5)
    app.reload()
    before = {i: s for i, s in enumerate(app.sections) if not (s.meta.get("messages") or s.meta.get("memos"))}
    stream = app.stream
    from stoner import agents

    def boom(*_a, **_k):
        raise AssertionError("full reload on a feed key")
    monkeypatch.setattr(agents, "live_sessions", boom)
    monkeypatch.setattr(top.report, "_load", boom)
    app.active = next(i for i, s in enumerate(app.sections) if s.meta.get("messages"))
    app.handle(9, 22)
    assert {it.ref for it in _message_section(app.sections).items if it.kind == "message"} == {"usr00009"}
    app.handle(9, 22)
    refs = {it.ref for it in _message_section(app.sections).items if it.kind == "message"}
    assert "agt00009" in refs and "usr00009" not in refs
    app.handle(curses.KEY_BTAB, 22)
    assert app.audience == "user" and app.stream is not stream
    app.active = next(i for i, s in enumerate(app.sections) if s.meta.get("memos"))
    app.handle(ord("f"), 22)
    assert app.memo_filter == "done"
    for i, sec in before.items():
        assert app.sections[i] is sec


@pytest.mark.parametrize("cols", [48, 80, 132])
@pytest.mark.parametrize("lang", ["ko", "en"])
def test_message_audience_tab_fits_widths(db, monkeypatch, cols, lang):
    conn, _ = db
    monkeypatch.setenv("STONER_LANG", lang)
    with conn:
        _raw_message(conn, "usr00003", "external:telegram", "session", "sess-1", "ui ux 관련해서 tui를 대상자마다 구분해서 볼 수 있게")
        _raw_message(conn, "out00003", "sess-1", "channel", "telegram", "TUI 대상자별 보기 설계 문서 완료")
    app = top.App("/r", 5)
    app.reload()
    app.active = next(i for i, s in enumerate(app.sections) if s.meta.get("messages"))
    app.handle(9, 22)
    screen = FakeScreen(22, cols)  # addstr 가 폭을 넘으면 assert
    app.draw(screen)
    body = "\n".join(screen.line(y) for y in range(22))
    assert "ui ux" in body and "⇢" in body and "⇠" in body


# ---------- 메시지 계보 화면 (설계 3·4절) ----------

def _lineage_data(conn, now):
    _raw_message(conn, "req00009", "external:telegram", "session", "sess-1", "tui 대상자별로 보고 싶음", now - 30)
    conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, forwarded, status, "
                 "message_id, received_at) VALUES ('telegram', 'x9', 't', 'u', 'tui 대상자별로 보고 싶음', 0, 'routed', "
                 "'req00009', ?)", (now - 30,))
    conn.execute("INSERT INTO message (id, kind, sender, to_type, to_value, body, refs, state, created_at, expires_at) "
                 "VALUES ('hof00009', 'handoff', 'sess-1', 'session', 'sess-2', '설계 부탁', '[\"#req00009\"]', "
                 "'accepted', ?, ?)", (now - 20, now + 3600))
    conn.execute("INSERT INTO message (id, kind, sender, to_type, to_value, body, reply_to, state, created_at, expires_at) "
                 "VALUES ('rep00009', 'reply', 'sess-2', 'session', 'sess-1', '문서 완료', 'hof00009', 'open', ?, ?)",
                 (now - 10, now + 3600))


def _open_messages_tab(app):
    app.reload()
    app.active = next(i for i, s in enumerate(app.sections) if s.meta.get("messages"))
    app.on_tabs = False


def test_t_opens_lineage_and_enter_follows_nodes(db):
    conn, _ = db
    now = time.time()
    with conn:
        _lineage_data(conn, now)
    app = top.App("/r", 5)
    _open_messages_tab(app)
    app.cursor[app.active] = next(i for i, it in enumerate(app.sections[app.active].items) if it.ref == "rep00009")
    app.handle(ord("t"), 22)
    assert app.detail[2] == "lineage" and app.detail[3] == "rep00009"
    lines = app.detail[1]
    body = text(lines)
    assert "tui 대상자별로" in body and "설계 부탁" in body and "문서 완료" in body
    marked = next(line for line in lines if isinstance(line, top.Item) and line.ref == "rep00009")
    assert "▶" in marked.text
    app.dcursor = next(i for i, line in enumerate(lines) if isinstance(line, top.Item) and line.ref == "hof00009")
    app.handle(10, 22)
    assert app.detail[2] == "message" and app.detail[3] == "hof00009"
    app.handle(27, 22)
    assert app.detail[2] == "lineage"
    app.handle(27, 22)
    assert app.detail is None


def test_t_from_message_detail_and_refs_are_selectable(db):
    conn, _ = db
    now = time.time()
    with conn:
        _lineage_data(conn, now)
    app = top.App("/r", 5)
    _open_messages_tab(app)
    app.open_detail("message", "hof00009")
    ref_line = next(i for i, line in enumerate(app.detail[1])
                    if isinstance(line, top.Item) and line.kind == "message" and line.ref == "req00009")
    app.dcursor = ref_line
    app.handle(10, 22)
    assert app.detail[2] == "message" and app.detail[3] == "req00009"
    app.handle(27, 22)
    assert top.t("t 계보") in app.keys_hint()
    app.handle(ord("t"), 22)
    assert app.detail[2] == "lineage" and app.detail[3] == "hof00009"


@pytest.mark.parametrize("lang", ["ko", "en"])
@pytest.mark.parametrize("cols", [48, 80, 132])
def test_lineage_screen_fits_widths(db, monkeypatch, lang, cols):
    conn, _ = db
    monkeypatch.setenv("STONER_LANG", lang)
    now = time.time()
    with conn:
        _lineage_data(conn, now)
    app = top.App("/r", 5)
    _open_messages_tab(app)
    app.open_detail("lineage", "rep00009")
    screen = FakeScreen(22, cols)
    app.draw(screen)
    body = "\n".join(screen.line(y) for y in range(22))
    assert "→" in body  # 좁아도 '누가 → 누구에게' 는 보임


def test_wide_messages_tab_shows_lineage_preview(db):
    conn, _ = db
    now = time.time()
    with conn:
        _lineage_data(conn, now)
    app = top.App("/r", 5)
    _open_messages_tab(app)
    app.cursor[app.active] = next(i for i, it in enumerate(app.sections[app.active].items) if it.ref == "rep00009")
    wide = FakeScreen(30, 140)
    app.draw(wide)
    preview = top.t("계보 미리보기")
    assert any(preview in wide.line(y) for y in range(30))
    assert any("tui 대상자별로" in wide.line(y) for y in range(30))  # 출처(사용자 원문)는 미리보기에만
    narrow = FakeScreen(30, 80)
    app.draw(narrow)
    assert not any(preview in narrow.line(y) for y in range(30))


# ---------- 이벤트·메모 대상자와 계보 (설계 8절) ----------

EVENT_CASES = [
    ("user_run", "listen", {"id": "r1"}, "user"),
    ("user_run", "cli", {"id": "r1"}, "agent"),
    ("user_run", "cli", {"id": "r1", "approved_by": "telegram:7"}, "user"),
    ("operation_request", "cli", {"id": "o1"}, "agent"),
    ("operation_request", "listen", {"id": "o1", "decided_by": "telegram:7"}, "user"),
    ("approval_batch", "listen", {"batch": "b"}, "user"),
    ("pr_merged", "sync", None, "change"),
    ("jira_status_changed", "sync", None, "change"),
    ("worktree_gc", "gc", None, "change"),
    ("sync_note", "sync", None, "system"),
    ("operation_request", "cli", "{broken", "agent"),
]


@pytest.mark.parametrize(("kind", "source", "payload", "expected"), EVENT_CASES)
def test_event_audience_classes(kind, source, payload, expected):
    raw = payload if isinstance(payload, str) or payload is None else json.dumps(payload)
    assert top.event_audience(kind, source, raw) == expected


def test_event_audience_sql_matches_python(db):
    conn, _ = db
    with conn:
        conn.execute("DELETE FROM event_log")
        for i, (kind, source, payload, _) in enumerate(EVENT_CASES):
            raw = payload if isinstance(payload, str) or payload is None else json.dumps(payload)
            conn.execute("INSERT INTO event_log (id, ts, kind, summary, payload, source) VALUES (?, ?, ?, 's', ?, ?)",
                         (i + 1, 100 + i, kind, raw, source))
    for name in ("user", "agent", "change", "system"):
        got = {r[0] for r in conn.execute(f"SELECT id FROM event_log WHERE {top.event_audience_sql(name)}")}
        assert got == {i + 1 for i, case in enumerate(EVENT_CASES) if case[3] == name}, name


MEMO_CASES = [  # (author, kind, from channel, for_user, expected) — 승인은 메모 탭이 아니라 승인 탭
    (None, "note", False, False, "user"),            # 사람이 직접 남김
    ("sess-1", "note", True, False, "user"),         # 채널 글이 메모로 감
    ("sess-1", "note", False, True, "user"),         # 에이전트가 대화를 보고 사용자를 위해 남김
    ("sess-1", "note", False, False, "agent"),
    ("sess-1", "pending", False, False, "agent"),
    ("sess-1", "approved", False, False, "approval"),
]


def _memo_filter_to(app, name):
    """메모 탭 f 를 눌러 상태 거르기를 name 으로 (한 바퀴 안에 없으면 실패)."""
    for _ in range(len(top.MEMO_FILTERS)):
        if app.memo_filter == name:
            return
        app.handle(ord("f"), 22)
    assert app.memo_filter == name


def _memos(conn):
    conn.execute("DELETE FROM memo")
    for i, (author, kind, channel, for_user, _) in enumerate(MEMO_CASES):
        conn.execute("INSERT INTO memo (id, body, author, created_at, kind, for_user) VALUES (?, ?, ?, ?, ?, ?)",
                     (i + 1, f"memo {i + 1}", author, 100 + i, kind, int(for_user)))
        if channel:
            conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, status, memo_id, "
                         "received_at) VALUES ('telegram', ?, 't', 'u', 'x', 'memo', ?, 0)", (f"m{i}", i + 1))


def test_memo_audience_tab_is_independent_of_state_filter(db):
    conn, _ = db
    with conn:
        _memos(conn)
    app = top.App("/r", 5)
    app.reload()
    app.active = next(i for i, s in enumerate(app.sections) if s.meta.get("memos"))
    app.on_tabs = False

    def shown():
        return {int(it.ref) for it in app.sections[app.active].items if it.kind == "memo"}

    assert shown() == {1, 2, 3, 4, 5}  # 승인(6)은 승인 탭으로
    app.handle(9, 22)
    assert app.audience == "user" and shown() == {1, 2, 3}
    app.handle(9, 22)
    assert shown() == {4, 5}
    app.handle(ord("f"), 22)  # 상태 거르기는 따로 돔
    assert app.memo_filter == "done" and app.audience == "agent"
    _memo_filter_to(app, "open")
    app.handle(9, 22)
    assert app.audience == "all" and shown() == {1, 2, 3, 4, 5}
    assert top.t("Tab 대상(전체·사용자·에이전트)") in app.keys_hint()


def _approvals(conn, source, now):
    """열린 허락(6) · 만료된 허락(7) · 끝난 허락(8) · 머리표만 있는 옛 허락(9)."""
    _memos(conn)
    conn.execute("UPDATE memo SET source = ?, created_at = ?, until_at = ?, body = '배포까지 머지 허락' WHERE id = 6",
                 (source, now - 30, now + 3600))
    conn.execute("INSERT INTO memo (id, body, author, created_at, kind, source, until_at) VALUES "
                 "(7, '지난 허락', 'sess-1', ?, 'approved', 'oldmsg', ?)", (now - 100, now - 50))
    conn.execute("INSERT INTO memo (id, body, author, created_at, kind, source, until_at, done_at) VALUES "
                 "(8, '끝난 허락', 'sess-1', ?, 'approved', 'msg8', ?, ?)", (now - 300, now + 3600, now - 200))
    conn.execute("INSERT INTO memo (id, body, created_at) VALUES (9, '[승인] 머리표만 있는 옛 허락', ?)", (now - 400,))


def test_approvals_flow_with_events_not_as_a_tab(db):
    """승인은 옆 탭이 아니라 이벤트 흐름에: 허락이 생김·만료·끝남이 한 줄씩, 위 탭 '사용자' 에도 (에이전트엔 없음)."""
    conn, source = db
    now = time.time()
    with conn:
        conn.execute("DELETE FROM event_log")
        _approvals(conn, source, now)
        conn.execute("INSERT INTO event_log (ts, kind, summary, payload, source) VALUES "
                     "(?, 'operation_request', 'operation #op1 requested', '{}', 'cli')", (now - 60,))
    app = top.App("/r", 5)
    app.reload()
    assert not any(s.meta.get("approvals") for s in app.sections)
    assert app.sections[-2].title == top.t("설정") and app.sections[-1].title == top.t("문서") and len(app.sections) == 8

    def stream():
        return [" ".join(c for c, _ in it.cells) for it in app.stream.items if it.cells]

    lines = stream()
    created = next(i for i, x in enumerate(lines) if "✓ " + top.t("허락") in x and "배포까지 머지 허락" in x)
    request = next(i for i, x in enumerate(lines) if "operation #op1" in x)
    assert created < request  # 시간순 (최근 것 먼저)
    assert any("⌛ " + top.t("만료") in x and "지난 허락" in x for x in lines)
    assert any("■ " + top.t("끝남") in x and "끝난 허락" in x for x in lines)
    assert any("✓ " + top.t("허락") in x and "끝난 허락" in x for x in lines)  # 끝나도 생긴 줄은 남음
    assert any("머리표만 있는 옛 허락" in x for x in lines)
    app.handle(9, 22)
    assert app.audience == "user" and any("배포까지 머지 허락" in x for x in stream())
    assert not any("operation #op1" in x for x in stream())
    app.handle(9, 22)
    assert app.audience == "agent" and not any(top.t("허락") in x for x in stream())


def test_live_approvals_counted_in_summary_and_listed_under_memo_filter(db):
    """요약 줄에 살아 있는 허락·만료 개수, 목록은 메모 탭 f 의 '승인' 에서 (메모 탭 기본 목록엔 승인 없음)."""
    from stoner import memo

    conn, source = db
    now = time.time()
    with conn:
        _approvals(conn, source, now)
    app = top.App("/r", 5)
    app.reload()
    meta = app.sections[0].meta
    assert meta["grants"] == 2 and meta["grants_expired"] == 1  # 열린 6·옛 9, 만료 7
    screen = FakeScreen(24, 200)
    app.draw(screen)
    assert "✓ " + top.t("허락") + " 2" in screen.line(1) and "⌛ " + top.t("만료") + " 1" in screen.line(1)
    memos_i = next(i for i, s in enumerate(app.sections) if s.meta.get("memos"))
    app.active, app.on_tabs = memos_i, False

    def shown():
        return {it.ref: it for it in app.sections[memos_i].items if it.kind == "memo"}

    assert set(shown()) == {"1", "2", "3", "4", "5"}
    _memo_filter_to(app, "approved")
    rows = shown()
    assert set(rows) == {"6", "7", "8", "9"} and top.t("승인") in app.sections[memos_i].title
    assert not any(it.kind == "memo_new" for it in app.sections[memos_i].items)  # 승인은 여기서 새로 안 남김
    screen = FakeScreen(24, 200)
    app.draw(screen)
    assert any(top.t("승인은 모두 사용자 허락이라 위 탭이 걸리지 않음") in screen.line(y) for y in range(24))
    hint = app.keys_hint()
    assert top.t("Tab 대상(전체·사용자·에이전트)") not in hint and top.t("n 새 메모") not in hint
    assert top.t("t 계보") in hint and top.t("x 끝냄·되돌림") in hint
    assert f"#{source}" in rows["6"].text and "만료" in rows["7"].text and "완료" in rows["8"].text
    app.handle(9, 22)  # 승인은 모두 사용자 허락이라 위 대상자 탭이 안 걸림
    assert set(shown()) == set(rows)
    app.cursor[memos_i] = next(i for i, it in enumerate(app.sections[memos_i].items) if it.ref == "6")
    app.handle(ord("t"), 22)
    assert app.detail[2:] == ("memo_lineage", "6")
    app.handle(27, 22)
    app.handle(ord("x"), 22)
    assert memo.get(conn, 6).done_at is not None and app.sections[0].meta["grants"] == 1


def test_t_on_event_and_memo_opens_lineage(db):
    conn, mid = db
    with conn:
        conn.execute("DELETE FROM event_log")
        conn.execute("INSERT INTO operation_request (id, kind, requester, canonical_subject, destination, payload_digest, "
                     "created_at, expires_at, state, source_message) VALUES ('op1', 'attachment', 'sess-1', '/x', "
                     "'telegram:1', 'd', 1, 2, 'done', ?)", (mid,))
        conn.execute("INSERT INTO event_log (id, ts, kind, summary, payload, source) VALUES "
                     "(1, ?, 'operation_request', 'operation #op1 requested', '{\"id\": \"op1\"}', 'cli')", (time.time(),))
        conn.execute("INSERT INTO memo (id, body, author, created_at, kind, source) VALUES (9, '승인 메모', 'sess-1', ?, "
                     "'approved', ?)", (time.time(), mid))
    app = top.App("/r", 5)
    app.reload()
    app.on_tabs = False
    app.open_detail("event", "1")  # 이벤트는 흐름 창(선택 안 됨)이라 상세에서 t
    app.handle(ord("t"), 22)
    assert app.detail[2] == "event_lineage" and app.detail[3] == "1"
    lines = app.detail[1]
    assert any(isinstance(line, top.Item) and line.kind == "message" and line.ref == mid for line in lines)
    marked = next(line for line in lines if isinstance(line, top.Item) and line.kind == "event" and line.ref == "1")
    assert "▶" in marked.text
    app.dcursor = lines.index(marked)
    app.handle(10, 22)
    assert app.detail[2:] == ("event", "1")
    app.handle(27, 22)
    app.dcursor = next(i for i, line in enumerate(app.detail[1]) if isinstance(line, top.Item) and line.ref == mid)
    app.handle(10, 22)
    assert app.detail[2:] == ("message", mid)
    app.detail = None
    app.history = []
    app.active = next(i for i, s in enumerate(app.sections) if s.meta.get("memos"))
    _memo_filter_to(app, "approved")  # 승인 메모는 메모 탭 f 의 '승인'
    app.cursor[app.active] = next(i for i, it in enumerate(app.sections[app.active].items) if it.ref == "9")
    app.handle(ord("t"), 22)
    assert app.detail[2] == "memo_lineage" and app.detail[3] == "9"
    assert any(isinstance(line, top.Item) and line.kind == "message" and line.ref == mid for line in app.detail[1])
    app.handle(27, 22)
    app.open_detail("memo", "9")
    app.handle(ord("t"), 22)
    assert app.detail[2] == "memo_lineage"


@pytest.mark.parametrize("lang", ["ko", "en"])
@pytest.mark.parametrize("cols", [48, 80, 132])
def test_event_and_memo_audience_views_fit_widths(db, monkeypatch, lang, cols):
    conn, mid = db
    monkeypatch.setenv("STONER_LANG", lang)
    with conn:
        _memos(conn)
        conn.execute("INSERT INTO event_log (ts, kind, summary, payload, source) VALUES "
                     "(?, 'user_run', 'run #r1 approved by telegram:7', '{\"id\": \"r1\", \"approved_by\": \"telegram:7\"}', "
                     "'listen')", (time.time(),))
    app = top.App("/r", 5)
    app.reload()
    app.on_tabs = False
    app.handle(9, 22)  # 위 가로 탭 → 사용자
    app.active = next(i for i, s in enumerate(app.sections) if s.meta.get("memos"))
    screen = FakeScreen(22, cols)
    app.draw(screen)
    assert "memo 1" in "\n".join(screen.line(y) for y in range(22))
    app.handle(ord("t"), 22)
    app.draw(screen)
    app.detail, app.history = None, []
    app.active = 1  # 이벤트 흐름: 넓으면 할 일 옆, 좁으면 안 그림 (어느 폭에서도 화면을 넘지 않음)
    for w in (cols, cols + 100):
        screen = FakeScreen(22, w)
        app.draw(screen)
        assert ("run #r1" in "\n".join(screen.line(y) for y in range(22))) == (w > cols)


# ---------- 위 가로 탭(전체·사용자·에이전트) × 옆 탭(메시지·이벤트·메모), 계보는 누가 누구에게 ----------

def _audience_tab_data(conn, now):
    conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', 'sess-1', ?)", (now,))
    conn.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at, title) "
                 "VALUES ('sess-2', 'claude', ?, ?, 'TUI 설계 작업')", (now, now))
    _lineage_data(conn, now)
    _raw_message(conn, "agt00001", "sess-1", "session", "sess-2", "세션끼리 말", now - 5)


def test_top_tabs_are_global_audience_and_tab_key_cycles_them(db):
    conn, _ = db
    now = time.time()
    with conn:
        _audience_tab_data(conn, now)
        _memos(conn)
    app = top.App("/r", 5)
    _open_messages_tab(app)

    def refs(meta, kind):
        sec = next(s for s in app.sections if s.meta.get(meta))
        return {it.ref for it in sec.items if it.kind == kind}

    assert app.audience == "all"
    assert {"req00009", "agt00001"} <= refs("messages", "message")
    seen = []
    for _ in range(3):
        app.handle(9, 22)  # Tab: 전체 → 사용자 → 에이전트 → 전체
        seen.append(app.audience)
        if app.audience == "user":
            assert "req00009" in refs("messages", "message") and "agt00001" not in refs("messages", "message")
            assert refs("memos", "memo") == {"1", "2", "3"}  # 같은 위 탭이 메모에도
        if app.audience == "agent":
            assert "agt00001" in refs("messages", "message") and "req00009" not in refs("messages", "message")
            assert refs("memos", "memo") == {"4", "5"}
    assert seen == ["user", "agent", "all"]
    app.handle(curses.KEY_BTAB, 22)  # Shift-Tab 은 거꾸로
    assert app.audience == "agent"
    assert app.sections[app.active].meta.get("messages")  # 옆 탭은 그대로
    # 옆 탭 이름에는 대상자를 붙이지 않음 (위 탭이 보여 줌)
    assert not any(top.t("사용자") in s.tab or top.t("에이전트") in s.tab for s in app.sections[1:])


def test_brackets_move_side_tabs(db):
    app = top.App("/r", 5)
    app.reload()
    start = app.active
    app.handle(ord("]"), 22)
    assert app.active == start % (len(app.sections) - 1) + 1
    app.handle(ord("["), 22)
    assert app.active == start
    app.handle(ord("["), 22)
    assert app.active == len(app.sections) - 1  # 처음에서 [ 는 마지막으로
    assert app.audience == "all"


@pytest.mark.parametrize("lang", ["ko", "en"])
@pytest.mark.parametrize("cols", [48, 80, 132])
def test_top_tab_bar_is_drawn_and_marks_active(db, monkeypatch, lang, cols):
    monkeypatch.setenv("STONER_LANG", lang)
    app = top.App("/r", 5)
    _open_messages_tab(app)
    app.handle(9, 22)
    screen = FakeScreen(22, cols)
    app.draw(screen)
    bar = next(screen.line(y) for y in range(22) if top.t("전체") in screen.line(y) and top.t("에이전트") in screen.line(y))
    assert top.t("사용자") in bar
    assert top.t("Tab 대상(전체·사용자·에이전트)") in app.keys_hint() or cols < 80


def test_party_names_use_roles_titles_and_channels(db):
    conn, _ = db
    now = time.time()
    with conn:
        _audience_tab_data(conn, now)
    names = top.party_names(conn)
    assert top.party("sess-1", names) == "dispatcher"
    assert top.party("sess-2", names) == "TUI 설계 작업"
    assert top.party("external:telegram", names) == top.t("사용자") + " (telegram)"
    assert top.party("user", names) == top.t("사용자")
    assert top.party("telegram", names, "channel") == top.t("사용자") + " (telegram)"
    assert top.party("dispatcher", names, "role") == "dispatcher"
    assert top.party("abcdef1234567890", names) == "abcdef12"  # 모르는 세션은 앞 8자


def test_lineage_shows_who_to_whom_and_message_not_ids(db):
    conn, _ = db
    now = time.time()
    with conn:
        _audience_tab_data(conn, now)
    title, lines = top.lineage_lines(conn, "rep00009")
    body = text(lines)
    assert top.t("사용자") + "→dispatcher" in body
    assert "dispatcher→TUI 설계 작업" in body and "TUI 설계 작업→dispatcher" in body
    assert "설계 부탁" in body and "문서 완료" in body
    assert "#hof00009" not in body and "#rep00009" not in body and "#req00009" not in body
    assert "#" not in title
    # 줄은 여전히 그 메시지를 가리켜 Enter 로 열림
    assert {line.ref for line in lines if isinstance(line, top.Item) and line.kind == "message"} >= {
        "req00009", "hof00009", "rep00009"}
    items = {it.ref: it.text for it in top.message_items(conn, now, 50)}
    assert "TUI 설계 작업 → dispatcher" in items["rep00009"]


def test_lineage_lines_are_compact_and_leave_room_for_the_message(db):
    """계보 줄은 '누가→누구 메시지' 만: 간선은 글자 하나(맨 위 범례), 따옴표·시각·종류 없음, 메시지는 화면 끝까지."""
    conn, _ = db
    now = time.time()
    long_body = "긴 답장 " + "가나다라마바사 " * 12 + "끝부분"
    with conn:
        _audience_tab_data(conn, now)
        conn.execute("UPDATE message SET body = ? WHERE id = 'rep00009'", (long_body,))
    _, lines = top.lineage_lines(conn, "rep00009")
    rows = {line.ref: line.text for line in lines if isinstance(line, top.Item) and line.kind == "message"}
    root = rows["req00009"]
    assert root.startswith(top.t("사용자") + "→dispatcher tui 대상자별로")  # 뿌리 줄은 가지 그림 없이 바로
    assert rows["hof00009"].endswith("↳ dispatcher→TUI 설계 작업 설계 부탁")
    assert rows["rep00009"].endswith("↩ ▶TUI 설계 작업→dispatcher " + " ".join(long_body.split()))  # 40자에서 안 자름
    for line_text in rows.values():
        assert '"' not in line_text and ":" not in line_text and "handoff" not in line_text
    # 채널 원문이 뿌리 메시지와 같은 말이면 출처 줄을 따로 두지 않음 (같은 말을 두 번 보이지 않음)
    assert text(lines).count("tui 대상자별로") == 1
    legend = lines[0]
    assert isinstance(legend, str) and "↳" + top.t("근거") in legend and "↩" + top.t("답") in legend
    assert "┄" not in legend  # 트리에 없는 간선은 범례에도 없음
    # 누가→누구는 색 칸으로 메시지와 갈림
    hof = next(line for line in lines if isinstance(line, top.Item) and line.ref == "hof00009")
    assert ("dispatcher→TUI 설계 작업", "accent") in hof.cells and ("설계 부탁", "") in hof.cells
    # 계보를 열면 커서는 범례가 아니라 처음 연 노드(▶) 줄
    app = top.App("/r", 5)
    _open_messages_tab(app)
    app.open_detail("lineage", "rep00009")
    assert "▶" in app.detail[1][app.dcursor].text and app.detail[1][app.dcursor].ref == "rep00009"


def test_lineage_keeps_terminal_origin_line(db):
    conn, _ = db
    now = time.time()
    with conn:
        conn.execute("INSERT INTO terminal_prompt (id, session_id, text, at) VALUES ('tp000001', 'sess-1', '이거 해 줘', ?)",
                     (now - 40,))
        conn.execute("INSERT INTO message (id, kind, sender, to_type, to_value, body, refs, state, created_at, expires_at) "
                     "VALUES ('hof00010', 'handoff', 'sess-1', 'session', 'sess-2', '부탁', '[\"#tp000001\"]', 'open', ?, ?)",
                     (now - 30, now + 3600))
    _, lines = top.lineage_lines(conn, "hof00010")
    assert any(top.t("사용자 터미널") in str(getattr(line, "text", line)) and "이거 해 줘" in str(getattr(line, "text", line))
               for line in lines)


# ---------- 넷째 리뷰: 미리보기 안에서 고르기 · 이벤트 흐름 · 할 일 회신 줄 ----------

def test_right_on_a_message_walks_the_lineage_preview_then_opens_details(db):
    """→ 는 계보 미리보기로 들어가고(↑↓ 로 노드 고름), 한 번 더 → 면 그 메시지 상세. 상세에서 다른 메시지로 갔다가
    Esc 로 돌아오면 미리보기 그 줄. 좁아서 미리보기가 없으면 → 는 전처럼 바로 상세."""
    conn, _ = db
    now = time.time()
    with conn:
        _lineage_data(conn, now)
    app = top.App("/r", 5)
    _open_messages_tab(app)
    app.cursor[app.active] = next(i for i, it in enumerate(app.sections[app.active].items) if it.ref == "rep00009")
    app.draw(FakeScreen(30, 80))
    app.handle(curses.KEY_RIGHT, 30)
    assert app.detail[2:] == ("message", "rep00009")
    app.handle(27, 30)
    wide = FakeScreen(30, 200)
    app.draw(wide)
    assert top.t("→ 계보 미리보기") in app.keys_hint()
    app.handle(curses.KEY_RIGHT, 30)
    assert app.detail is None and app.pfocus and app.preview_item().ref == "rep00009"  # ▶ 줄에서 시작
    assert top.t("← 목록으로") in app.keys_hint()
    app.handle(curses.KEY_UP, 30)
    assert app.preview_item().ref == "hof00009"
    app.handle(curses.KEY_UP, 30)
    app.handle(curses.KEY_UP, 30)
    assert app.preview_item().ref == "req00009"  # 맨 위에서 멈춤
    app.draw(FakeScreen(9, 200))  # 낮은 화면에서도 고른 줄까지 그림
    app.handle(curses.KEY_DOWN, 30)
    app.handle(curses.KEY_RIGHT, 30)
    assert app.detail[2:] == ("message", "hof00009")
    app.handle(ord("t"), 30)
    app.dcursor = next(i for i, line in enumerate(app.detail[1]) if isinstance(line, top.Item) and line.ref == "rep00009")
    app.handle(10, 30)
    assert app.detail[2:] == ("message", "rep00009")
    app.handle(27, 30)
    app.handle(27, 30)
    app.handle(27, 30)
    assert app.detail is None and app.pfocus and app.preview_item().ref == "hof00009"
    app.draw(wide)
    app.handle(curses.KEY_LEFT, 30)
    assert not app.pfocus and app.selected().ref == "rep00009"
    app.handle(curses.KEY_RIGHT, 30)
    assert app.pfocus
    app.handle(9, 30)  # 위 탭을 바꾸면 목록으로
    assert not app.pfocus


def test_home_end_and_page_keys_stay_inside_the_lineage_preview(db):
    """미리보기에 들어가 있으면 Home·End·PgUp·PgDn(Ctrl+U·D, <·>)도 계보 줄 안에서만 움직임 (목록·다른 탭으로 안 샘)."""
    conn, _ = db
    now = time.time()
    with conn:
        _lineage_data(conn, now)
    app = top.App("/r", 5)
    _open_messages_tab(app)
    tab = app.active
    start = next(i for i, it in enumerate(app.sections[tab].items) if it.ref == "rep00009")
    app.cursor[tab] = start
    app.draw(FakeScreen(30, 200))
    app.handle(curses.KEY_RIGHT, 30)
    lines = app.ensure_preview()
    picks = [i for i, line in enumerate(lines) if app._pickable(line)]
    assert len(picks) >= 3

    def stays():
        assert app.pfocus and app.detail is None and app.active == tab and app.cursor[tab] == start

    for home, end in ((curses.KEY_HOME, curses.KEY_END), (ord("<"), ord(">"))):
        app.handle(home, 30)
        stays()
        assert app.pcursor == picks[0]
        app.handle(end, 30)
        stays()
        assert app.pcursor == picks[-1]
    app.handle(curses.KEY_NPAGE, 30)  # 끝에서 PgDn: 그대로
    stays()
    assert app.pcursor == picks[-1]
    for up in (curses.KEY_PPAGE, 21):  # PgUp·Ctrl+U: 위로, 처음에서 멈춤
        app.handle(curses.KEY_END, 30)
        app.handle(up, 30)
        stays()
        assert app.pcursor in picks and app.pcursor < picks[-1]
        for _ in range(len(lines)):
            app.handle(up, 30)
        stays()
        assert app.pcursor == picks[0]
    app.handle(4, 30)  # Ctrl+D: 아래로
    stays()
    assert app.pcursor in picks and app.pcursor > picks[0]
    hint = app.keys_hint()
    assert top.t("Home/End 처음/끝") in hint and top.t("PgUp/PgDn 한 화면") in hint


def test_events_flow_beside_tasks_sessions_and_work_not_as_a_tab(db):
    conn, _ = db
    now = time.time()
    with conn:
        conn.execute("DELETE FROM event_log")
        conn.execute("INSERT INTO event_log (ts, kind, summary, source) VALUES (?, 'pr_merged', 'PR 머지됨', 'sync')",
                     (now - 60,))
        conn.execute("INSERT INTO event_log (ts, kind, summary, payload, source) VALUES "
                     "(?, 'user_run', 'run 승인됨', '{\"id\": \"r1\"}', 'listen')", (now,))
    app = top.App("/r", 5)
    app.reload()
    app.on_tabs = False
    assert not any(s.meta.get("events") for s in app.sections)
    assert [it.text.split()[-2:] for it in app.stream.items][0] == ["run", "승인됨"]  # 시간순 (변경이 먼저 오지 않음)

    def body(screen):
        app.draw(screen)
        return "\n".join(screen.line(y) for y in range(screen.size[0]))

    for key in ("board", "sessions", "work"):
        app.active = next(i for i, s in enumerate(app.sections) if s.meta.get(key))
        shown = body(FakeScreen(30, 200))
        assert top.t("이벤트") in shown and "run 승인됨" in shown and "PR 머지됨" in shown, key
    app.active = next(i for i, s in enumerate(app.sections) if s.meta.get("messages"))
    assert "PR 머지됨" not in body(FakeScreen(30, 200))
    app.active = 1
    assert "PR 머지됨" not in body(FakeScreen(30, 100))  # 좁으면 목록에 자리를 줌
    app.handle(9, 30)  # 위 탭 사용자: 흐름도 따라감
    shown = body(FakeScreen(30, 200))
    assert "run 승인됨" in shown and "PR 머지됨" not in shown


def test_task_reply_and_next_hang_under_their_task(db):
    conn, _ = db
    now = time.time()
    with conn:
        a = top.tasks.add(conn, "할 일표", now - 300, owner="sess-1", next_step="설계안 회신")
        b = top.tasks.add(conn, "조용한 일", now - 200, owner="sess-1")
    app = top.App("/r", 5)
    app.reload()
    items = {it.ref: it for it in app.sections[1].items}
    assert items[str(a)].sub == top.tasks.t("다음: {text}", text="설계안 회신")
    assert not any("설계안 회신" in c for c, _ in items[str(a)].cells) and not items[str(b)].sub
    screen = FakeScreen(20, 120)
    app.draw(screen)
    row = next(y for y in range(20) if "할 일표" in screen.line(y))
    title_x = next(x for (y, x), s in screen.cells.items() if y == row and "할 일표" in s)
    sub_x = next(x for (y, x), s in screen.cells.items() if y == row + 1 and s.startswith("└"))
    assert sub_x == title_x and "설계안 회신" in screen.line(row + 1)
    other = next(y for y in range(20) if "조용한 일" in screen.line(y))
    assert "└" not in screen.line(other + 1)
    with conn:
        for i in range(12):
            top.tasks.add(conn, f"일 {i:02d}", now - 100 + i, owner="sess-1", next_step=f"다음 {i}")
    app.reload()
    app.active, app.on_tabs = 1, False
    app.cursor[1] = len(app.sections[1].items) - 1
    small = FakeScreen(14, 120)
    app.draw(small)
    last_title = app.sections[1].items[-1].cells[2][0]
    assert any(last_title in small.line(y) for y in range(14))  # 두 줄짜리 항목이어도 고른 줄이 보임
    assert top.tasks.t("다음: {text}", text="설계안 회신") in top.render_text(top.frame(conn, now, "/r"))


def test_stoner_config_settings_edit_and_cancel(db):
    conn, _ = db
    with conn:
        store.set_setting(conn, "attach_dirs", "/first")
        store.set_setting(conn, "slack_webhook", "PRIVATE_WEBHOOK")
    app = top.App("/r", 5)
    app.reload()
    app.active = next(i for i, section in enumerate(app.sections) if section.title == "설정")
    items = app.sections[app.active].items
    app.cursor[app.active] = next(i for i, item in enumerate(items) if item.ref == "page:config")
    app.handle(10, 40)

    assert "PRIVATE_WEBHOOK" not in str(app.sections[app.active].items)
    app.open_settings_page("config:report")
    assert "PRIVATE_WEBHOOK" not in str(app.sections[app.active].items)
    assert any(item.ref == "config_ro:slack_webhook" for item in app.sections[app.active].items)
    app.open_settings_page("config")
    items = app.sections[app.active].items
    app.cursor[app.active] = next(i for i, item in enumerate(items) if item.ref == "page:config:channel")
    app.handle(10, 40)
    items = app.sections[app.active].items
    app.cursor[app.active] = next(i for i, item in enumerate(items) if item.ref == "config:attach_dirs")
    app.handle(10, 40)
    for char in ":/한국":
        app.handle(ord(char), 40)
    app.handle(27, 40)
    assert store.get_setting(conn, "attach_dirs", "") == "/first"
    app.handle(10, 40)
    for char in ":/한국":
        app.handle(ord(char), 40)
    app.handle(10, 40)
    assert store.get_setting(conn, "attach_dirs", "") == "/first:/한국"


def test_stoner_config_groups_cover_every_key():
    from stoner import cli, store as store_mod, top_config

    placed = [key for _, _, keys in top_config.groups() for key in keys]
    assert sorted(placed) == sorted(k for k in cli.CONFIG_KEYS if k not in top_config.HIDDEN)
    assert len(placed) == len(set(placed))
    # 셸로 실행하는 설정은 화면에서 고치지 못함 (터미널 승인 경로만)
    assert not set(store_mod.APPROVED_COMMANDS) & top_config.SETTINGS.keys()
    assert all(top_config.describe(key) for key in placed)


def test_stoner_config_read_only_and_number_keys(db):
    from stoner import nudge

    conn, _ = db
    with conn:
        store.set_setting(conn, "dispatcher_command", "claude --x")
        store.set_setting(conn, nudge.NEXT_AT, "123")
    app = top.App("/r", 5)
    app.reload()
    app.active = next(i for i, section in enumerate(app.sections) if section.title == "설정")
    app.open_settings_page("config:dispatcher")
    items = app.sections[app.active].items
    app.cursor[app.active] = next(i for i, item in enumerate(items) if item.ref == "config_ro:dispatcher_command")
    app.handle(10, 40)
    assert app.editing is None and "stoner config set dispatcher_command" in app.message

    app.open_settings_page("config:tabs")
    items = app.sections[app.active].items
    app.cursor[app.active] = next(i for i, item in enumerate(items) if item.ref == "config:lane_move_max")
    app.handle(10, 40)
    app.handle(curses.KEY_BACKSPACE, 40)
    for char in "x":
        app.handle(ord(char), 40)
    app.handle(10, 40)
    assert store.get_setting(conn, "lane_move_max", "") == "" and app.editing  # 숫자가 아니면 저장 안 함
    app.handle(curses.KEY_BACKSPACE, 40)
    for char in "12":
        app.handle(ord(char), 40)
    app.handle(10, 40)
    assert store.get_setting(conn, "lane_move_max", "") == "12"

    app.handle(curses.KEY_LEFT, 40)  # 주제 → Stoner 설정 (들어갔던 주제 줄로)
    assert app.settings_page == "config"
    assert app.selected().ref == "page:config:tabs"

    assert top_config_valid("report_nudge_at", "09:30") and not top_config_valid("report_nudge_at", "25:00")
    with conn:
        top.top_config.stage(conn, "report_nudge_day", "fri")
    assert store.get_setting(conn, nudge.NEXT_AT, "") == ""  # 권유 시각을 다시 셈


def test_tools_page_runs_doctor_and_ai(db, monkeypatch):
    from stoner import setup, top_tools

    conn, _ = db
    monkeypatch.setattr(top_tools, "RESULTS", {})
    monkeypatch.setattr(setup, "doctor", lambda: print("✗ token=abc_credential_that_must_be_masked"))
    ran = []

    def fake_diagnose(command, report):
        ran.append((command, report))
        return "AI 답"
    monkeypatch.setattr(top_tools, "diagnose", fake_diagnose)
    app = top.App("/r", 5)
    app.reload()
    app.active = next(i for i, section in enumerate(app.sections) if section.title == "설정")
    app.open_settings_page("tools")

    def press(ref):
        items = app.sections[app.active].items
        app.cursor[app.active] = next(i for i, item in enumerate(items) if item.ref == ref)
        app.handle(10, 40)

    for name in ("doctor", "ai"):
        press(f"tool:{name}")
        for _ in range(200):
            if name not in top_tools.RUNNING:
                break
            time.sleep(0.01)
    assert "abc_credential_that_must_be_masked" not in top_tools.RESULTS["doctor"]
    assert ran[0][0] == 'claude -p --model sonnet --tools "" --strict-mcp-config' and top_tools.RESULTS["ai"] == "AI 답"
    app.reload()
    press("ai")  # 결과 줄 → 상세
    assert app.detail[1] == ["AI 답"]

    app.detail = None
    with monkeypatch.context() as missing_cli:
        from stoner import ingress
        missing_cli.setattr(ingress.shutil, "which", lambda name: None)
        press("tool:ai")
    assert "CLI 를 설치" in app.message and len(ran) == 1

    store.init_approvals(conn)  # 실제 DB 처럼 처음 승인 이전은 끝난 상태로
    with conn:
        store.set_setting(conn, top_tools.COMMAND, "codex exec -m gpt-6-luna")
    app.reload()
    press("tool:ai")
    assert "stoner config approve doctor_command" in app.message and len(ran) == 1
    with conn:
        store.approve_setting(conn, top_tools.COMMAND)
    assert top_tools.command(conn) == "codex exec -m gpt-6-luna"


def test_docs_tab_follows_language(db, tmp_path, monkeypatch):
    from stoner import distribution, top_docs

    (tmp_path / "docs").mkdir()
    (tmp_path / "README.md").write_text("# stoner\nintro\n## Install\n```\n## not a heading\n```\n")
    (tmp_path / "README.ko.md").write_text("# stoner\n소개\n## 설치\n한국어\n")
    (tmp_path / "docs/tour.md").write_text("tour only in English\n")
    (tmp_path / "secret.md").write_text("no")
    monkeypatch.setattr(distribution, "source_tree", lambda: tmp_path)
    app = top.App("/r", 5)
    app.reload()
    app.active = next(i for i, section in enumerate(app.sections) if section.title == "문서")
    items = app.sections[app.active].items
    assert [item.ref for item in items if item.kind] == ["README", "docs/tour"]
    assert items[0].kind is None and "시작하기" in items[0].text  # 주제 머리줄
    app.cursor[app.active] = 1
    app.handle(10, 40)
    assert app.detail[2] == "doc" and "한국어" in [line.text for line in app.detail[1]]
    assert top_docs.read("secret") is None and top_docs.read("../secret") is None
    monkeypatch.setenv("STONER_LANG", "en")
    assert top_docs.path("docs/tour").name == "tour.md"
    assert top_docs.sections(top_docs.read("README")) == [
        ("(intro)", "# stoner\nintro"), ("Install", "```\n## not a heading\n```")]


def test_refresh_keeps_the_chosen_event_task_and_work(db):
    conn, _ = db
    now = time.time()

    def event(text, at):
        return conn.execute("INSERT INTO event_log(ts,kind,summary,payload,source,work_unit_id) VALUES(?,'x',?,'{}','sync','DP-1')",
                            (at, text)).lastrowid
    with conn:
        ids = [event(f"이벤트 {i}", now + i) for i in range(3)]
        tids = [top.tasks.add(conn, f"할 일 {i}", now - i, state="waiting-user") for i in range(3)]
    app = top.App("/r", 5)
    app.reload()
    board = next(i for i, sec in enumerate(app.sections) if sec.meta.get("board"))
    app.cursor[board] = next(i for i, x in enumerate(app.sections[board].items) if x.ref == str(tids[1]))
    app.open_detail("unit", "DP-1")
    app.dcursor = next(i for i, x in enumerate(app.detail[1]) if getattr(x, "ref", None) == str(ids[1]))
    app.scroll = 1
    row = app.dcursor
    with conn:
        event("새 이벤트", now + 9)
        top.tasks.add(conn, "새 할 일", now + 9, state="waiting-user")
    app.reload()
    assert app.detail[1][app.dcursor].ref == str(ids[1]) and (app.dcursor, app.scroll) == (row + 1, 2)
    assert app.sections[board].items[app.cursor[board]].ref == str(tids[1])
    app.handle(10, 40)
    with conn:
        event("또 새 이벤트", now + 10)
    app.handle(27, 40)
    assert app.detail[1][app.dcursor].ref == str(ids[1])  # 읽고 돌아와도 같은 이벤트


def test_terminal_answer_ends_the_wait_and_shows_when_it_is_read(db, monkeypatch):
    """터미널에서 회신 질문에 답하면 '선택 대기'가 바로 풀리고, 목록이 보냄 → 읽음 → 다시 시작을 보여 줌."""
    from stoner import lanes
    conn, _ = db
    now = time.time()
    monkeypatch.setattr(top.adapters, "push", lambda *a: None)
    with conn:
        hid = mailbox.send(conn, kind="handoff", sender="boss", to_type="session", to_value="sess-1", subject="파티션", body="정하기", now=now - 3000)
        tid = top.tasks.add(conn, "파티션 수 정하기", now - 3000, owner="sess-1", handoff_id=hid)
        asked = mailbox.send(conn, kind="reply", sender="sess-1", to_type="session", to_value="boss", reply_to=hid, body="24개로 할까요?", now=now - 2400)
        conn.execute("UPDATE agent_session SET last_prompt_at=?, last_seen_at=? WHERE session_id='sess-1'", (now - 2500, now - 2400))
        conn.execute("INSERT INTO session_wait(session_id,since,reason,reply_id) VALUES('sess-1',?,?,?)", (now - 2400, lanes.REPLY_REASON, asked))

    def shown(at=None):
        row = top.tasks.detail(conn, tid, at or time.time())
        return row.shown_state, row.quiet_since is not None, top.tasks.answer_label(row, at or time.time())

    app = top.App("/r", 5)
    app.reload()
    app.active = 1
    app.cursor[1] = next(i for i, it in enumerate(app.sections[1].items) if it.ref == str(tid))
    assert shown()[0] == "waiting-user"
    app.handle(ord("m"), 40)
    app.compose["text"] = "네, 24개로 해 주세요"
    app.send_compose()
    assert app.message.startswith("답 보냄")
    mid, parent = conn.execute("SELECT id, reply_to FROM message WHERE sender='user'").fetchone()
    assert parent == hid and conn.execute("SELECT cleared_at IS NOT NULL FROM session_wait").fetchone() == (1,)
    assert shown()[1:] == (False, "답 보냄 · 읽기를 기다리는 중")
    app.reload()
    app.draw(screen := FakeScreen(40, 132))
    assert any("답 보냄" in screen.line(y) for y in range(40))
    assert shown(time.time() + 600)[1:] == (False, "⚠ 답을 10분째 안 읽음")
    with conn:  # 읽은 것만으로는 다시 일한다고 하지 않음
        mailbox.mark_delivered(conn, [mid], "sess-1", "hook-inject", time.time())
        conn.execute("UPDATE agent_session SET turn_ended_at=? WHERE session_id='sess-1'", (now - 2400,))
    assert shown() == ("idle", False, "답 읽음")
    with conn:
        conn.execute("UPDATE agent_session SET last_prompt_at=?, last_seen_at=?, turn_ended_at=NULL WHERE session_id='sess-1'", (time.time(), time.time()))
    assert shown() == ("working", False, "답 읽음 · 다시 시작함")
    assert shown(time.time() + 3600)[2] == ""


@pytest.mark.parametrize("cols", [48, 80, 132])
def test_reply_question_is_shown_only_on_its_own_task(db, cols):
    from stoner import lanes
    conn, _ = db
    now = time.time()
    with conn:
        asked = mailbox.send(conn, kind="handoff", sender="boss", to_type="session", to_value="sess-1", subject="파티션", body="정하기", now=now - 60)
        other = mailbox.send(conn, kind="handoff", sender="boss", to_type="session", to_value="sess-1", subject="다른 일", body="하기", now=now - 50)
        for mid, title in ((asked, "파티션 수 정하기"), (other, "다른 일")):
            tid = top.tasks.add(conn, title, now - 40, owner="sess-1")
            conn.execute("UPDATE task SET handoff_id=? WHERE id=?", (mid, tid))
        body = "비교했습니다.\n\n24개로 할까요? token=abc_credential_that_must_be_masked 로 확인했습니다. 진행할까요?"
        reply = mailbox.send(conn, kind="reply", sender="sess-1", to_type="session", to_value="boss", reply_to=asked, body=body, now=now - 30)
        conn.execute("INSERT INTO session_wait(session_id,since,reason,reply_id) VALUES('sess-1',?,?,?)",
                     (now - 1200, lanes.REPLY_REASON, reply))
    app = top.App("/r", 5)
    app.reload()
    screen = FakeScreen(40, cols)
    app.draw(screen)
    lines = [screen.line(y) for y in range(40)]
    mine = next(i for i, line in enumerate(lines) if "파티션 수" in line)
    assert "24개로" in lines[mine] + lines[mine + 1]
    assert sum("24개로" in line for line in lines) == 1  # 같은 세션의 다른 할 일에는 안 붙음
    app.active = 2
    app.draw(screen := FakeScreen(40, cols))
    assert any("회신 질문 대기 20분 · 24개로" in screen.line(y) for y in range(40))
    detail = top.detail(conn, "session", "sess-1", now, "/r", cols=60)[1]
    texts = [getattr(x, "text", x) for x in detail]
    asking = "".join(texts[next(i for i, x in enumerate(texts) if "회신 질문 대기" in x) + 1:][:3])
    assert "24개로 할까요?" in asking and "abc_credential" not in asking and ("message", reply) in [(getattr(x, "kind", None), getattr(x, "ref", None)) for x in detail]
    text = top.once("/r", 200)
    assert "회신 질문 대기 20분" in text and "24개로" not in text
    links = {}
    for tid, in conn.execute("SELECT id FROM task WHERE handoff_id IN (?, ?) ORDER BY id", (asked, other)).fetchall():
        links[tid] = [x.ref for x in top.detail(conn, "task", str(tid), now, "/r", cols=60)[1] if getattr(x, "ref", None) == reply]
    assert [bool(found) for found in links.values()] == [True, False]  # 다른 할 일 상세에는 그 회신을 붙이지 않음
    # 묻는 말을 찾지 못하면 다음 할 일을 그대로 둠
    with conn:
        conn.execute("UPDATE message SET body='정리했습니다.' WHERE id=?", (reply,))
        conn.execute("UPDATE task SET next_step='리뷰 반영하기' WHERE handoff_id=?", (asked,))
    app.active = 1
    app.reload()
    app.draw(screen := FakeScreen(40, cols))
    body = "".join(screen.line(y) for y in range(40))
    assert ("리뷰 반영" if cols >= 80 else "다음:") in body and "정리했습니다" not in body


@pytest.mark.parametrize("style", ["badge", "panel", "table"])
@pytest.mark.parametrize("cols", [48, 60, 80, 100, 132, 145, 170])
def test_message_list_always_has_the_time(db, cols, style, monkeypatch):
    conn, _ = db
    now = time.time()
    noon = time.mktime((*time.localtime(now)[:3], 12, 34, 0, 0, 0, -1))
    with conn:
        store.set_setting(conn, "tui_style", style)
        conn.execute("DELETE FROM message")
        for subject, at in (("오늘 온 긴 제목의 메시지입니다", noon), ("그저께 메시지", noon - 2 * 86400)):
            mailbox.send(conn, kind="event", sender="sess-1", to_type="session", to_value="sess-1", subject=subject, body="x", now=at)
        local = mailbox.send(conn, kind="event", sender="sess-1", to_type="session", to_value="sess-1", body="로컬 저장", now=noon)
        conn.execute("UPDATE message SET to_type='top' WHERE id=?", (local,))  # 가장 긴 상태 글 (arrived)
    app = top.App("/r", 5)
    app.reload()
    app.active = next(i for i, sec in enumerate(app.sections) if sec.meta.get("messages"))
    screen = FakeScreen(30, cols)
    app.draw(screen)
    lines = [screen.line(y) for y in range(30)]
    if style == "badge":  # 상태 글이 긴 영어 48열에서도
        monkeypatch.setenv("STONER_LANG", "en")
        app.reload()
        app.draw(english := FakeScreen(30, cols))
        assert any("12:34" in english.line(y) for y in range(30))
    # 넓은 화면은 옆 미리보기에도 제목이 나옴 → 시각이 붙은 목록 줄을 찾음
    day = time.strftime("%m-%d", time.localtime(noon - 2 * 86400))
    today = next(line for line in lines if "오늘 온" in line and "12:34" in line)
    assert any("그저께" in line and day in line for line in lines)
    if cols >= 100:
        assert "→" in today.split("12:34")[0]  # 보낸 쪽 → 받는 쪽이 들어가던 폭에서는 그대로
    if cols <= 80:
        assert today.rstrip(" │").endswith("12:34")  # 좁은 폭에서는 마지막 열


def test_same_row_handles_repeats_and_missing_rows():
    a, b = top.Item("a", "session", "1"), top.Item("b", "session", "2")
    assert top.same_row(["x", a, b, a], 3, ["x", "y", a, b, a]) == 4  # 두 번째 a
    assert top.same_row([a, b], 1, [a]) == 0 and top.same_row(["x", "y"], 1, ["x", "y", "z"]) == 1
    assert top.same_row([], 0, []) == 0 and top.same_row([a], 0, []) == 0


def test_details_open_linked_work_task_and_session(db):
    conn, _ = db
    now = time.time()
    with conn:
        conn.execute("INSERT INTO agent_session(session_id,agent,pid,started_at,last_seen_at,title) VALUES('boss-session','claude',?,?,?,?)",
                     (os.getpid(), now, now, "아주 긴 제목의 담당 세션 " * 5))
        mid = mailbox.send(conn, kind="handoff", sender="boss-session", to_type="session", to_value="sess-1", subject="묶음",
                           body="본문", now=now)
        tid = top.tasks.add(conn, "연결된 할 일", now, owner="sess-1")
        conn.execute("UPDATE task SET handoff_id=? WHERE id=?", (mid, tid))
        conn.execute("UPDATE message SET ticket_key='DP-1' WHERE id=?", (mid,))
        noted = top.memo.add(conn, "연결된 메모", now=now, ticket="DP-1", notify=False)
        loose = top.memo.add(conn, "혼자 있는 메모", now=now, notify=False)
        gone = mailbox.send(conn, kind="event", sender="missing-session", to_type="session", to_value="sess-1", body="x", now=now)

        conn.execute("UPDATE message SET ticket_key='NOPE-9' WHERE id=?", (gone,))

    def links(kind, ref):
        return [(line.kind, line.ref) for line in top.detail(conn, kind, str(ref), now, "/r")[1]
                if isinstance(line, top.Item) and str(line.kind).startswith("open_")]

    assert links("message", mid) == [("open_session", "boss-session"), ("open_session", "sess-1"),
                                     ("open_task", str(tid)), ("open_unit", "DP-1")]
    texts = [getattr(line, "text", line) for line in top.detail(conn, "message", mid, now, "/r")[1]]
    assert texts[1].startswith("보낸 쪽     boss-ses  아주 긴 제목") and texts[2].startswith("받는 쪽     sess-1  ")
    assert any("missing-session" in getattr(line, "text", line) or "missing-" in getattr(line, "text", line)
               for line in top.detail(conn, "message", gone, now, "/r")[1][:3])
    assert links("memo", noted) == [("open_unit", "DP-1")]
    assert links("memo", loose) == []  # 연결된 작업이 없으면 이동하지 않음
    assert ("open_unit", "NOPE-9") not in links("message", gone)  # 기록에 없는 티켓은 글자로만
    with conn:
        eid = conn.execute("INSERT INTO event_log(ts,kind,summary,payload,source,work_unit_id) VALUES(?,'jira_status',?,'{}','sync','DP-1')",
                           (now + 5, "아주 긴 이벤트 " * 12 + "끝")).lastrowid
    event = next(line for line in top.detail(conn, "unit", "DP-1", now, "/r")[1] if getattr(line, "kind", None) == "event")
    assert event.ref == str(eid)
    assert "끝" in "".join(getattr(x, "text", x) for x in top.detail(conn, "event", event.ref, now, "/r", cols=40)[1])
    assert links("event", eid) == [("open_unit", "DP-1")]
    app = top.App("/r", 5)
    app.reload()
    app.open_detail("message", mid)
    for kind, expected in (("open_task", "task"), ("open_unit", "unit"), ("open_session", "session")):
        app.dcursor = here = next(i for i, line in enumerate(app.detail[1]) if getattr(line, "kind", None) == kind)
        app.handle(10, 40)
        assert app.detail[2] == expected
        app.handle(27, 40)
        assert app.detail[2:] == ("message", mid) and app.dcursor == here


def test_docs_render_markdown_for_the_terminal():
    from stoner import top_docs

    text = ("# 제목\n\n본문 `코드` 와 **굵게** 와 [링크](https://x.y)\n\n## 둘째\n- 하나\n  이어짐\n1. 첫째\n> 인용\n\n"
            "| 이름 | 값 |\n|---|---|\n| 한글 | 1 |\n| ab | 22 |\n\n```python\nprint(1)\n```\n<p><img src=x></p>\n")
    rows = top_docs.terminal(text)
    texts = ["".join(c for c, _ in cells) if sep == "" else sep.join(c for c, _ in cells) for cells, _, sep in rows]
    assert rows[0][0] == [("제목", "brand")] and ([("둘째", "accent")], None, "") in rows
    assert ([("본문 ", ""), ("코드", "code"), (" 와 ", ""), ("굵게", "strong"), (" 와 링크", "")], None, "") in rows
    assert "  • 하나 이어짐" in texts and "  1. 첫째" in texts and "  │ 인용" in texts
    # 표: 한글은 두 칸으로 세어 열을 맞춤. 머리글은 굵게
    head = texts.index("  이름 │ 값")
    assert texts[head:head + 4] == ["  이름 │ 값", "  ─────┼───", "  한글 │ 1 ", "  ab   │ 22"]
    assert {role for _, role in rows[head][0]} == {"strong"}
    assert rows[[r[0] for r in rows].index([("  print(1)", "muted")])][1] is None  # 코드 블록은 흐리게
    assert not any("img" in line for line in texts)  # HTML 만 있는 줄은 안 그림
    # 좁으면 공백에서 접고, 목록 이어지는 줄은 글머리만큼 들여씀
    wrapped = ["".join(c for c, _ in cells) for cells, _, _ in top_docs.terminal("- " + "가나 " * 12, 20)]
    assert all(top.width(line) <= 20 for line in wrapped) and len(wrapped) > 1
    assert all(line.startswith("    ") for line in wrapped[1:])
    # 넓은 표는 화면 폭에 맞춰 칸 안에서 접음
    wide = top_docs.terminal("| a | b |\n|-|-|\n| " + "긴 글 " * 20 + "| x |\n", 40)
    assert all(top.width(" │ ".join(c for c, _ in cells)) <= 40 for cells, _, _ in wide) and len(wide) > 3


@pytest.mark.parametrize("cols", [24, 44, 60, 80, 112])
def test_docs_table_with_many_columns_becomes_labelled_rows(cols):
    from stoner import top_docs

    head = [f"열{i}" for i in range(11)]
    text = "| " + " | ".join(head) + " |\n|" + "---|" * 11 + "\n" + "".join(
        f"| `행{r}` | " + " | ".join(f"내용 {r}-{i} 조금 긴 글" for i in range(1, 11)) + " |\n" for r in range(2))
    rows = top_docs.terminal(text, cols)
    lines = [sep.join(c for c, _ in cells) for cells, _, sep in rows]
    assert all(top.width(line) <= cols for line in lines)
    joined = "".join(lines).replace(" ", "")
    assert all(f"내용{r}-{i}조금긴글" in joined for r in range(2) for i in range(1, 11))  # 잘린 칸 없음
    assert lines[0] == "  열0: 행0" and lines[1].startswith("    열1: ")
    alone = [sep.join(c for c, _ in cells) for cells, _, sep in top_docs.terminal(text.split("| `행0`")[0], cols)]
    assert all(name in "".join(alone) for name in head)  # 머리글만 있어도 보임
    small = top_docs.terminal("| a | b |\n|---|---|\n| 1 | 2 |\n", cols)
    assert " │ ".join(c for c, _ in small[0][0]) == "  a │ b"  # 들어가는 표는 그대로


def test_docs_table_keeps_escaped_pipes_in_their_cell():
    from stoner import top_docs

    text = "| a | b |\n|---|---|\n| `x \\| y` | 1 \\| 2 |\n"
    assert [c for c, _ in top_docs.terminal(text)[2][0]] == ["  x | y", "1 | 2"]
    assert "<td><code>x | y</code></td><td>1 | 2</td>" in top_docs.render(text, "README")
    assert top_docs._cells("| a | |") == ["a", ""] and top_docs._cells("a | b") == ["a", "b"]


def test_docs_table_rule_is_linear_and_needs_a_dash():
    from stoner import top_docs

    start = time.monotonic()
    for text in ("| a |\n" + " " * 200_000 + "x", "| a |\n" + ":" * 200_000 + "x"):
        top_docs.terminal(text, 80)
        top_docs.render(text, "README")
    assert time.monotonic() - start < 5
    assert all(top_docs._is_rule(line) for line in ("|---|", " :-- | --: ", "|-|-|", "\t---\t"))
    assert not any(top_docs._is_rule(line) for line in ("", "| |", "| a |", "|---|x"))


def test_mermaid_page_failure_keeps_top_running(db, tmp_path, monkeypatch):
    from pathlib import Path

    from stoner import distribution, top_docs

    monkeypatch.setenv("STONER_HOME", str(tmp_path / "home"))
    (tmp_path / "README.md").write_text("```mermaid\nflowchart LR\n  a --> b\n```\n")
    monkeypatch.setattr(distribution, "source_tree", lambda: tmp_path)
    app = top.App("/r", 5)
    app.reload()
    app.open_detail("doc", "README")
    app.dcursor = next(i for i, line in enumerate(app.detail[1]) if line.kind == "mermaid")
    page = top_docs.mermaid_page("flowchart LR\n  a --> b")
    before = page.read_text()

    def full(self, *_a, **_k):
        self.write_bytes(b"part")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(top, "open_url", lambda url: pytest.fail("opened a page that was not written"))
    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_text", full)
        assert app.handle(10, 40)
    assert app.message == "그림 파일을 만들지 못함: No space left on device"
    assert page.read_text() == before and [p.name for p in page.parent.iterdir()] == [page.name]


def test_open_url_without_an_opener_reports_instead_of_raising(monkeypatch):
    def missing(*_a, **_k):
        raise FileNotFoundError(2, "No such file or directory")
    monkeypatch.setattr(top.subprocess, "run", missing)
    assert top.open_url("x") == "열기 실패: No such file or directory"


def test_mermaid_pages_allow_only_bundled_scripts_and_old_ones_go(tmp_path, monkeypatch):
    import base64
    import hashlib
    import re

    from stoner import top_docs

    monkeypatch.setenv("STONER_HOME", str(tmp_path))
    old = top_docs.mermaid_page("old")
    keep = top_docs.mermaid_page("recent")
    notes = old.parent / "notes.html"
    notes.write_text("mine")
    for path in (old, notes):
        os.utime(path, (time.time() - 8 * 86400,) * 2)
    body = top_docs.mermaid_page("new").read_text()
    assert not old.exists() and keep.exists() and notes.exists()
    policy = re.search(r'Content-Security-Policy" content="([^"]+)"', body)[1]
    script = body.rsplit("<script>", 1)[1].split("</script>")[0]
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    assert "default-src 'none'" in policy and f"script-src file: 'sha256-{digest}'" in policy
    assert "unsafe-inline" not in policy.split("script-src")[1].split(";")[0]


def test_shipped_docs_tables_have_no_stray_cells():
    from pathlib import Path

    from stoner import top_docs

    root = Path(top_docs.__file__).parents[2]
    bad = []
    for path in [*root.glob("README*.md"), *root.glob("docs/**/*.md")]:
        lines = path.read_text(encoding="utf-8").splitlines()
        fence, width = False, 0
        for i, line in enumerate(lines, 1):
            fence ^= line.lstrip().startswith("```")
            if fence or not line.strip().startswith("|"):
                width = 0
                continue
            cells = len(top_docs._cells(line))
            width = width or cells
            if cells > width:
                bad.append(f"{path.relative_to(root)}:{i}")
    assert not bad  # 코드 안의 | 는 \\| 로 적어야 칸이 나뉘지 않음


def test_docs_mermaid_block_opens_in_browser(db, tmp_path, monkeypatch):
    import subprocess
    from pathlib import Path

    from stoner import distribution, top_docs

    (tmp_path / "README.md").write_text("# stoner\n```mermaid\nflowchart LR\n  a[\"<b>A</b>\"] --> b\n```\nend\n")
    monkeypatch.setattr(distribution, "source_tree", lambda: tmp_path)
    opened = []
    monkeypatch.setattr(top.subprocess, "run", lambda cmd, **kw: opened.append(cmd) or
                        subprocess.CompletedProcess(cmd, 0, "", ""))
    app = top.App("/r", 5)
    app.reload()
    app.open_detail("doc", "README")
    lines = app.detail[1]
    marks = [line for line in lines if line.kind == "mermaid"]
    assert [line.text for line in marks] == ["  mermaid  Enter 로 브라우저에서 그림 보기", "  flowchart LR",
                                             '    a["<b>A</b>"] --> b']  # 기본은 코드 블록 그대로 + 라벨
    assert lines[-1].kind is None and lines[-1].text == "end"
    app.dcursor = lines.index(marks[1])
    app.handle(10, 40)
    page = Path(opened[-1][1])
    assert opened[-1][0] == "open" and page.suffix == ".html"
    body = page.read_text()
    # 원문은 escape 해서 넣고, mermaid 는 stoner 에 들어 있는 파일을 씀 (밖에서 받지 않음)
    assert "&lt;b&gt;A&lt;/b&gt;" in body and "<b>A</b>" not in body
    assert "top_web_assets/vendor/mermaid.min.js" in body and "https://" not in body
    assert top_docs.mermaid_page("flowchart LR\n  a[\"<b>A</b>\"] --> b") == page  # 같은 원문은 같은 파일


def test_diagnose_sends_scrubbed_logs_on_stdin(tmp_path, monkeypatch):
    from stoner import ingress, top_tools

    log = tmp_path / "listen.log"
    log.write_text("old\n" * 100 + "token=abc_credential_that_must_be_masked\n")
    monkeypatch.setattr(ingress, "listen_log_path", lambda: log)
    answer = top_tools.diagnose("cat", "doctor 결과")
    assert "doctor 결과" in answer and "listen.log" in answer and "abc_credential_that_must_be_masked" not in answer
    assert answer.count("old") == top_tools.LOG_LINES - 1
    assert "종료 코드 3" in top_tools.diagnose("sh -c 'exit 3'", "")


def top_config_valid(key, value):
    return top.top_config.valid(key, value)


@pytest.mark.parametrize("typed,agent,approved", [
    ("1234", False, True), ("0000", False, False), ("1234", True, False),
])
def test_stoner_config_setting_uses_terminal_number(db, monkeypatch, typed, agent, approved):
    from stoner import guard, guard_exception, userrun

    conn, _ = db
    monkeypatch.setattr(userrun, "at_terminal", lambda: True)
    monkeypatch.setattr(guard_exception, "agent_markers", lambda: ["CODEX_THREAD_ID"] if agent else [])
    monkeypatch.setattr(guard_exception.secrets, "randbelow", lambda _: 1234)
    monkeypatch.setattr("builtins.input", lambda prompt: typed if "1234" in prompt else "")
    for name in ("def_prog_mode", "endwin", "reset_prog_mode"):
        monkeypatch.setattr(curses, name, lambda: None)

    app = top.App("/r", 5)
    app.reload()
    app.active = next(i for i, section in enumerate(app.sections) if section.title == "설정")
    app.open_settings_page("config:guard")
    items = app.sections[app.active].items
    app.cursor[app.active] = next(i for i, item in enumerate(items) if item.ref == "config:guard_evaluator")
    app.handle(10, 40)
    app.handle(curses.KEY_RIGHT, 40)
    assert store.get_setting(conn, "guard_evaluator", "legacy") == "legacy"
    app.handle(10, 40)
    assert store.get_setting(conn, "guard_evaluator", "") == "table"
    assert guard.evaluator(conn) == ("table" if approved else "legacy")


def test_session_m_restores_draft_and_stale_task_cannot_send(db, monkeypatch):
    conn, _ = db
    app = top.App("/r", 5)
    with conn:
        tid = top.tasks.add(conn, "답장 대상", time.time(), owner="sess-1")
    app.reload()
    app.active = 2
    assert not app.kitty
    app.handle(ord("m"), 40)
    assert app.compose and app.compose["sid"] == "sess-1"
    app.compose_key("한글 q")
    app.compose_key("\x1b")
    app.handle(10, 40)
    app.handle(ord("m"), 40)
    assert app.compose["text"] == "한글 q"
    app.compose_key("\x1b")
    app.handle(27, 40)
    app.active = 1
    app.cursor[1] = next(i for i, item in enumerate(app.sections[1].items) if item.ref == str(tid))
    app.handle(ord("m"), 40)
    app.compose_key("보내지 마")
    with conn:
        conn.execute("UPDATE task SET owner='changed' WHERE id=?", (tid,))
    app.compose_key("\n")
    assert app.compose["text"] == "한글 q보내지 마" and "변경" in app.message
    assert not conn.execute("SELECT 1 FROM message WHERE sender='user'").fetchall()
    monkeypatch.setattr(top.adapters, "herdr_agents", lambda: pytest.fail("must check assignment before direct input"))
    app.compose_key("\t")
    app.compose_key("\n")
    assert app.compose and "변경" in app.message


def test_compose_paste_does_not_send_or_select_direct_input(db):
    conn, _ = db
    app = top.App("/r", 5)
    app.message_session("sess-1")
    for ch in ["\x1b[200~", *"여러 줄\r\n본문\tq", "\x1b[201~"]:
        app.compose_key(ch)
    assert app.compose["text"] == "여러 줄\n본문 q"
    assert app.compose["mode"] == "stoner"
    assert not conn.execute("SELECT 1 FROM message WHERE sender='user'").fetchone()
    app.compose_key("\n")
    assert conn.execute("SELECT body FROM message WHERE sender='user'").fetchone() == ("여러 줄\n본문 q",)


def test_session_and_only_task_share_draft_without_guessing_between_assignments(db):
    conn, mid = db
    now = time.time()
    with conn:
        tid = top.tasks.add(conn, "One", now, owner="sess-1", handoff_id=mid)
    app = top.App("/r", 5)
    app.message_session("sess-1")
    assert app.compose["reply_to"] == mid and app.compose["binding"]["task"] == tid
    app.compose_key("원래 초안")
    app.compose_key("\x1b")
    app.reload()
    app.cursor[1] = next(i for i, item in enumerate(app.sections[1].items) if item.ref == str(tid))
    app.message_task()
    assert app.compose["text"] == "원래 초안"
    app.compose_key("\x1b")
    with conn:
        top.tasks.add(conn, "Two", now, owner="sess-1")
    app.message_session("sess-1")
    assert "binding" not in app.compose and not app.compose["text"]


def test_direct_input_refuses_a_permission_wait_even_for_an_open_chat(db, monkeypatch):
    from stoner import waittab
    conn, _ = db
    app = top.App("/r", 5)
    app.message_session("sess-1")
    app.compose_key("y")
    app.compose_key("\t")
    with conn:
        waittab.mark(conn, "sess-1", "permission", time.time(), move=False)
    monkeypatch.setattr(top.adapters, "herdr_agents", lambda: pytest.fail("a message cannot answer a permission prompt"))
    app.compose_key("\n")
    assert app.compose["text"] == "y"
    assert not conn.execute("SELECT 1 FROM message WHERE sender='user'").fetchall()


def test_usage_chips_shown_in_banner(db, monkeypatch):
    from stoner import usage
    conn, _ = db
    now = time.time()
    monkeypatch.setattr(usage, "cached", lambda _now: {"codex": {"observed_at": now, "windows": [
        {"name": "week", "used": 20.0, "minutes": 10080, "resets_at": now + 3 * 86400 + 60}]}, "claude": None})
    app = top.App("/r", 5)
    app.reload()
    screen = FakeScreen(24, 260)
    app.draw(screen)
    assert "Codex " + usage.t("주") in screen.line(1) and "20%" in screen.line(1)


def test_report_navigation_and_snapshot(db, monkeypatch):
    from stoner import digest
    app = top.App("/r", 5)
    app.reload()
    calls = []
    build = digest.build

    def track(conn, kind, start, end, label, now):
        calls.append((kind, start, end))
        return build(conn, kind, start, end, label, now)

    monkeypatch.setattr(digest, "build", track)
    active, cursor = app.active, app.cursor[app.active]
    app.handle(ord("R"), 20)
    assert app.detail[2:] == ("report", "daily")
    assert "일간 report" in app.detail[0]
    assert any("handoff 1" in str(line) for line in app.detail[1])
    app.handle(curses.KEY_NPAGE, 20)
    assert app.dcursor > 0
    app.draw(FakeScreen(20, 80))
    app.reload()
    app.draw(FakeScreen(20, 52))
    assert len(calls) == 1
    app.handle(9, 20)
    assert calls[-1][0] == "weekly" and app.dcursor == 0
    app.handle(ord("["), 20)
    assert calls[-1][2] == calls[-2][1]
    app.handle(ord("]"), 20)
    assert calls[-1] == calls[1]
    app.handle(ord("r"), 20)
    assert len(calls) == 5
    app.handle(ord("R"), 20)
    assert app.detail is None and (app.active, app.cursor[active]) == (active, cursor)


def test_report_disabled_and_back(db, monkeypatch):
    from stoner import digest, features
    conn, mid = db
    with conn:
        store.set_setting(conn, features.FEATURES_KEY, "")
    monkeypatch.setattr(digest, "build", lambda *a: pytest.fail("disabled report"))
    app = top.App("/r", 5)
    app.reload()
    app.open_detail("message", mid)
    app.handle(ord("R"), 20)
    assert "feature enable report" in str(app.detail[1])
    app.handle(27, 20)
    assert app.detail[2:] == ("message", mid)


@pytest.mark.parametrize("lang, title", [("ko", "주간 report"), ("en", "Weekly report")])
@pytest.mark.parametrize("cols", [48, 80, 132])
def test_report_keys_and_width(db, monkeypatch, lang, title, cols):
    monkeypatch.setenv("STONER_LANG", lang)
    app = top.App("/r", 5)
    app.reload()
    screen = FakeScreen(22, cols)
    app.draw(screen)
    assert top.t("R 리포트") in screen.line(21)
    app.handle(top.normalize_key("ㄲ"), 22)
    app.handle(9, 22)
    app.draw(screen)
    body = "\n".join(screen.line(y) for y in range(22))
    assert title in body and top.t("Tab 일간·주간") in body
    assert all(top.width(line.text if isinstance(line, top.Item) else line) <= app.detail_w for line in app.detail[1])
    app.handle(27, 22)
    assert app.detail is None


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_today_line_matches_daily_report(db, monkeypatch, lang):
    from datetime import date
    from stoner import digest, features
    conn, _ = db
    monkeypatch.setenv("STONER_LANG", lang)
    now = time.time()
    start, end, label = digest.period("daily", date.fromtimestamp(now), False)
    with conn:
        for ts, kind, source in [(start, "pr_merged", "sync"), (end - 1, "pr_merged", "sync"), (now, "pr_opened", "sync"),
                                 (start - 1, "pr_merged", "sync"), (end, "pr_opened", "sync"), (now, "pr_merged", "backfill")]:
            conn.execute("INSERT INTO event_log (ts, kind, summary, source) VALUES (?, ?, 'x', ?)", (ts, kind, source))
    brief = digest.brief(conn, date.fromtimestamp(now))
    summary = digest.build(conn, "daily", start, end, label, now)["summary"]
    assert brief == {key: summary[key] for key in brief}
    assert brief == {"pr_merged": 2, "pr_opened": 1, "sessions": 1, "handoffs": 1}
    app = top.App("/r", 5)
    app.reload()
    line = app.sections[0].meta["today"]
    screen = FakeScreen(22, 132)
    app.draw(screen)
    assert line in screen.line(0) and ("오늘 PR 머지 2" if lang == "ko" else "Today 2 PRs merged") in line
    narrow = FakeScreen(22, 48)
    app.draw(narrow)
    face_x = min(x for (y, x), cell in narrow.cells.items() if y == 0 and cell == app.face())
    assert all(x + top.width(cell) <= face_x for (y, x), cell in narrow.cells.items() if y == 0 and x < face_x)
    with conn:
        store.set_setting(conn, features.FEATURES_KEY, "")
    app.reload()
    app.draw(screen)
    assert app.sections[0].meta["today"] is None and top.t("에이전트 작업 현황") in screen.line(0)


def test_the_reason_a_direct_input_was_refused_is_not_cut_off(db):
    """입력창이 열려 있으면 결과 안내가 키 안내 뒤로 밀려 화면 밖으로 잘렸음."""
    app = top.App("/r", 5)
    app.reload()
    app.compose = {"sid": "sess-1", "text": "막힘", "mode": "herdr"}
    app.message = top.t("herdr·Orca 밖 세션이라 직접 입력 불가 — Tab 으로 stoner 메시지로 바꿔서 보내기")
    screen = FakeScreen(24, 100)
    app.draw_status(screen, 23, 100)
    assert app.message in screen.line(23)
    app.message = ""
    app.draw_status(screen, 23, 100)
    assert "Enter" in screen.line(23)


def test_top_ends_when_its_terminal_is_gone_even_if_the_parent_ignores_hangups(tmp_path):
    """닫힌 터미널에서는 입력 읽기가 바로 실패함. 이를 '입력 없음' 으로 보고 CPU 하나를 3시간 넘게 다 쓴 적이 있음."""
    import pty
    import select
    import signal
    import sys

    code = "import signal; signal.signal(signal.SIGHUP, signal.SIG_IGN); from stoner import top; top.run('.', 60)"
    pid, screen = pty.fork()
    if not pid:
        os.execve(sys.executable, [sys.executable, "-c", code], {**os.environ, "TERM": "xterm"})
    try:
        drawn, end = b"", time.time() + 30
        while b"stoner" not in drawn and time.time() < end and select.select([screen], [], [], 1):
            drawn += os.read(screen, 65536)
        assert b"stoner" in drawn
        os.close(screen)
        end = time.time() + 10
        while (ended := os.waitpid(pid, os.WNOHANG))[0] == 0 and time.time() < end:
            time.sleep(.05)
        pid = pid if ended[0] == 0 else 0
        assert ended != (0, 0) and ended[1] == 0  # 오류로 죽은 것이 아니라 스스로 끝남
    finally:
        if pid:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)


@pytest.mark.parametrize("lang", ["ko", "en"])
@pytest.mark.parametrize("cols", [39, 61, 111])
def test_dispatcher_resume_detail(db, monkeypatch, lang, cols):
    conn, _ = db
    monkeypatch.setenv("STONER_LANG", lang)
    sid = "sess-1"

    def screen():
        _, lines = top.detail(conn, "session", sid, time.time(), "/r", cols=cols)
        return [line.text if isinstance(line, top.Item) else line for line in lines]

    conn.execute("INSERT INTO session_role VALUES ('dispatcher', ?, 3, NULL)", (sid,))
    assert not any("resume-dispatcher" in s for s in screen())  # Claude
    conn.execute("UPDATE agent_session SET ended_at=4 WHERE session_id=?", (sid,))
    claude = screen()
    assert "Claude · dispatcher" in claude and "stoner resume-dispatcher" in claude
    assert not any("App Server" in line or "Codex · dispatcher" in line for line in claude)
    conn.execute("UPDATE agent_session SET agent='codex', ended_at=NULL WHERE session_id=?", (sid,))
    before = conn.total_changes
    live = screen()
    assert conn.total_changes == before
    assert any(("종료 후" if lang == "ko" else "after exit") in s for s in live)
    assert "stoner resume-dispatcher" in live
    conn.execute("UPDATE agent_session SET ended_at=4 WHERE session_id=?", (sid,))
    stopped = screen()
    start = stopped.index("Codex · dispatcher")
    end = stopped.index("", start)
    guide = stopped[start:end]
    assert all(top.width(line) <= cols for line in guide)
    assert "stoner resume-dispatcher" in guide
    text = " ".join(guide)
    for token in ("Goal", "CLI", "Telegram", "App Server", "직접 확인" if lang == "ko" else "confirm"):
        assert token in text
    conn.execute("UPDATE agent_session SET continued_in='next' WHERE session_id=?", (sid,))
    assert "Codex · dispatcher" not in screen()
    conn.execute("UPDATE agent_session SET continued_in=NULL WHERE session_id=?", (sid,))
    conn.execute("DELETE FROM session_role WHERE role='dispatcher'")
    assert "Codex · dispatcher" not in screen()


def test_dispatcher_resume_record_is_not_authority(db, monkeypatch):
    conn, _ = db
    monkeypatch.setenv("STONER_LANG", "en")
    conn.execute("INSERT INTO session_role VALUES ('dispatcher','sess-1',3,NULL)")
    conn.execute("UPDATE agent_session SET agent='codex', pid=71, pid_start_id='start' WHERE session_id='sess-1'")
    conn.execute("INSERT INTO dispatcher_resume VALUES ('sess-1',3,'/r/DP-1-x',71,'start','hidden',10,1)")

    def guide():
        _, lines = top.detail(conn, "open_session", "sess-1", time.time(), "/r")
        return "\n".join(line.text if isinstance(line, top.Item) else line for line in lines)

    assert "Resume recorded" in guide() and "checked on each send" in guide()
    assert "hidden" not in guide()
    for field, value in (("pid", 72), ("start_id", "changed"), ("cwd", "/other"), ("assigned_at", 4), ("claimed", 0)):
        conn.execute("SAVEPOINT mismatch")
        conn.execute(f"UPDATE dispatcher_resume SET {field}=?", (value,))
        assert "Resume recorded" not in guide()
        conn.execute("ROLLBACK TO mismatch")
        conn.execute("RELEASE mismatch")
