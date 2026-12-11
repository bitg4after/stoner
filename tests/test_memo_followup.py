"""사용자 답을 기다리는 PENDING 메모 — status 블록, 오래된 메모(--stale), 만료 질문 알림(watchdog), 하위 명령 착각 방지."""
import sys

import pytest

from stoner import cli, ingress, memo, store, watchdog

OWNER = "111"
NOW = 1_800_000_000.0
DAY = 86400
DISPATCHER = "disp-0001"


@pytest.fixture
def conn():
    c = store.connect()
    with c:
        store.set_setting(c, "telegram_allowed_users", OWNER)
    yield c
    c.close()


def question(conn, mid, at, ttl=3 * DAY, ext=None):
    """dispatcher 가 채널로 보낸 메시지 (질문) + 보낸 기록(outbound)."""
    with conn:
        conn.execute("INSERT INTO message (id, kind, sender, to_type, to_value, body, state, created_at, expires_at) "
                     "VALUES (?, 'reply', ?, 'channel', 'telegram', '할까요?', 'open', ?, ?)", (mid, DISPATCHER, at, at + ttl))
        conn.execute("INSERT INTO outbound (message_id, channel, external_id, status, updated_at) "
                     "VALUES (?, 'telegram', ?, 'sent', ?)", (mid, ext or f"ext-{mid}", at))


def answer(conn, mid, author=OWNER, forwarded=0):
    """사용자가 그 질문에 답장(인용)."""
    with conn:
        conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, reply_to_ext, forwarded, "
                     "status, received_at) VALUES ('telegram', ?, '55', ?, '응', ?, ?, 'routed', ?)",
                     (f"in-{mid}-{author}", author, f"ext-{mid}", forwarded, NOW))


def pending(conn, body, at=NOW - DAY, source=None):
    return memo.add(conn, body, at, kind="pending", source=source)


def dispatcher(conn):
    with conn:
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', ?, 1.0)",
                     (DISPATCHER,))


def events(conn):
    return [r[0] for r in conn.execute("SELECT body FROM message WHERE kind = 'event' AND to_value = ? "
                                       "ORDER BY created_at", (DISPATCHER,))]


# ---------- 메모와 질문 잇기 ----------

def test_waiting_links_by_source_body_id_and_words(conn):
    question(conn, "aaaa1111", NOW - 2 * DAY)
    question(conn, "bbbb2222", NOW - 2 * DAY)
    by_source = pending(conn, "umaker 해제 할지", NOW - 3 * DAY, source="aaaa1111")
    by_body = pending(conn, "a+b 배포 결정 (#bbbb2222 회신 대기)", NOW - 2 * DAY)
    by_words = pending(conn, "정리 후보 닫을지 사용자 답 대기", NOW - DAY)
    plain = pending(conn, "CI 끝나면 다시 볼 것")          # 사용자와 무관한 기다림
    other = pending(conn, "#cccc3333 은 세션 메시지", NOW)  # 채널로 보낸 메시지가 아님
    with conn:
        conn.execute("INSERT INTO message (id, kind, sender, to_type, to_value, body, state, created_at) "
                     "VALUES ('cccc3333', 'handoff', 'x', 'session', 'y', 'b', 'submitted', ?)", (NOW,))
    rows = memo.waiting(conn, NOW)
    assert [m.id for m, _ in rows] == [by_source, by_body, by_words]  # 오래된 순
    assert [[a.id for a in asks] for _, asks in rows] == [["aaaa1111"], ["bbbb2222"], []]
    assert plain not in {m.id for m, _ in rows} and other not in {m.id for m, _ in rows}


def test_answer_only_counts_a_quoted_reply_from_the_allowed_user(conn):
    for mid in ("aaaa1111", "bbbb2222", "cccc3333"):
        question(conn, mid, NOW - 5 * DAY)
        pending(conn, f"결정 #{mid}")
    answer(conn, "aaaa1111")
    answer(conn, "bbbb2222", author="999")            # 다른 사람
    answer(conn, "cccc3333", forwarded=1)              # 전달된 글
    asks = {a.id: a for _, aa in memo.waiting(conn, NOW) for a in aa}
    assert asks["aaaa1111"].answered and not asks["aaaa1111"].expired(NOW)
    assert not asks["bbbb2222"].answered and asks["bbbb2222"].expired(NOW)
    assert not asks["cccc3333"].answered


def test_done_memos_drop_out(conn):
    mid = pending(conn, "사용자 확인 필요")
    memo.done(conn, mid, NOW)
    assert memo.waiting(conn, NOW) == [] and memo.waiting_section(conn, NOW) == ""


# ---------- status 블록 ----------

def test_section_lists_oldest_first_marks_expired_and_counts_stale(conn):
    question(conn, "aaaa1111", NOW - 10 * DAY)                      # 만료됨
    pending(conn, "[PENDING] umaker 해제 #aaaa1111", NOW - 9 * DAY)
    for i in range(6):
        pending(conn, f"사용자 결정 {i}", NOW - (5 - i) * 3600)
    out = memo.waiting_section(conn, NOW)
    lines = out.splitlines()
    assert lines[0] == "⏳ 사용자 답 대기 메모 7건 (오래된 순)"
    assert "umaker 해제 #aaaa1111" in lines[1] and "[PENDING]" not in lines[1]
    assert lines[1].endswith("질문 #aaaa1111 답 없이 만료")
    assert len([x for x in lines if x.startswith("  #")]) == memo.WAIT_SHOW
    assert "  … 외 2건 → stoner memo --by-kind" in lines
    assert lines[-1] == "📌 7일 넘게 그대로인 PENDING 메모 1건 — 확인 필요 → stoner memo --stale"


def test_long_first_line_is_clipped(conn):
    pending(conn, "사용자 답 " + "가" * 200)
    line = memo.waiting_section(conn, NOW).splitlines()[1]
    assert line.endswith("…") and memo._text_width(line) < 90


def test_status_cli_shows_section_under_the_board(conn, monkeypatch, capsys):
    pending(conn, "배포 순서 사용자 결정 대기")
    monkeypatch.setattr(sys, "argv", ["stoner", "status", "--board"])
    monkeypatch.setattr("time.time", lambda: NOW)
    cli.main()
    assert "⏳ 사용자 답 대기 메모 1건" in capsys.readouterr().out


def test_mcp_status_board_shows_section(conn, monkeypatch):
    from stoner import mcp_server
    pending(conn, "배포 순서 사용자 결정 대기")
    monkeypatch.setattr("time.time", lambda: NOW)
    assert "⏳ 사용자 답 대기 메모 1건" in mcp_server.call("status", {"board": True})
    assert "사용자 답 대기" not in mcp_server.call("status", {"board": True, "tag": "x"})


# ---------- 오래된 메모 ----------

def test_stale_uses_last_change_and_never_closes(conn, monkeypatch, capsys):
    old = pending(conn, "옛 일", NOW - 10 * DAY)
    edited = pending(conn, "고친 옛 일", NOW - 20 * DAY)
    memo.edit(conn, edited, "고친 옛 일 (갱신)", now=NOW - DAY)
    new = pending(conn, "새 일", NOW - DAY)
    assert [m.id for m in memo.stale(conn, NOW)] == [old]
    rows = memo.stale(conn, NOW, 0.5)
    assert rows[0].id == old and {m.id for m in rows} == {old, edited, new}
    monkeypatch.setattr("time.time", lambda: NOW)
    monkeypatch.setattr(sys, "argv", ["stoner", "memo", "--stale"])
    cli.main()
    out = capsys.readouterr().out
    assert out.startswith("7일 넘게 그대로인 PENDING 메모 1건") and f"#{old}" in out
    assert memo.get(conn, old).done_at is None
    monkeypatch.setattr(sys, "argv", ["stoner", "memo", "--stale", "30"])
    cli.main()
    assert "30일 넘게 그대로인 PENDING 메모 없음" in capsys.readouterr().out


# ---------- 하위 명령 착각 ----------

@pytest.mark.parametrize("word", ["list", "ls", "show", "LIST", "done"])
def test_single_command_word_is_not_saved(conn, monkeypatch, word):
    monkeypatch.setattr(sys, "argv", ["stoner", "memo", word])
    with pytest.raises(SystemExit, match="메모로 남기지 않음"):
        cli.main()
    assert memo.find(conn, include_done=True) == []


@pytest.mark.parametrize("text", ["", "   "])
def test_empty_literal_memo_is_rejected(conn, monkeypatch, text):
    monkeypatch.setattr(sys, "argv", ["stoner", "memo", "--text", text])
    with pytest.raises(SystemExit, match="메모 내용이 비어 있음"):
        cli.main()
    assert memo.find(conn, include_done=True) == []


def test_explicit_text_saves_command_word(conn, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["stoner", "memo", "--title", "t", "--text", "LIST"])
    cli.main()
    assert [m.body for m in memo.find(conn)] == ["t\nLIST"]


def test_sentence_with_command_word_is_saved(conn, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["stoner", "memo", "--title", "t", "list", "정리하기"])
    cli.main()
    assert [m.body for m in memo.find(conn)] == ["t\nlist 정리하기"]


def test_new_memo_needs_title(conn, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["stoner", "memo", "배포 후 확인"])
    with pytest.raises(SystemExit, match="새 메모는 제목 필수"):
        cli.main()
    assert memo.find(conn, include_done=True) == []


# ---------- 만료 질문 → dispatcher event ----------

def test_expired_question_notifies_dispatcher_once(conn):
    dispatcher(conn)
    question(conn, "aaaa1111", NOW - 5 * DAY)          # 만료 NOW-2d → 하루 넘음
    question(conn, "bbbb2222", NOW - 3.5 * DAY)        # 만료 NOW-0.5d → 아직
    question(conn, "cccc3333", NOW - 5 * DAY)          # 답 있음
    question(conn, "dddd4444", NOW - 30 * DAY)         # 너무 옛날
    m1 = pending(conn, "umaker #aaaa1111")
    m2 = pending(conn, "같은 질문 #aaaa1111")
    for mid in ("bbbb2222", "cccc3333", "dddd4444"):
        pending(conn, f"결정 #{mid}")
    answer(conn, "cccc3333")
    text = watchdog.expired_asks(conn, NOW)
    assert text and events(conn) == [text]
    assert "질문 #aaaa1111" in text and f"#{m1} #{m2}" in text
    assert "bbbb2222" not in text and "cccc3333" not in text and "dddd4444" not in text
    assert watchdog.expired_asks(conn, NOW + 60) is None and len(events(conn)) == 1
    # 반나절 뒤 bbbb2222 도 하루가 지나면 그것만 알림
    later = watchdog.expired_asks(conn, NOW + DAY)
    assert "bbbb2222" in later and "aaaa1111" not in later
    # 메모는 닫지 않음
    assert memo.get(conn, m1).done_at is None


def test_prune_keeps_ask_records_so_no_repeat(conn):
    dispatcher(conn)
    question(conn, "aaaa1111", NOW - 5 * DAY)
    pending(conn, "결정 #aaaa1111")
    assert watchdog.expired_asks(conn, NOW)
    watchdog.prune(conn, NOW + 3 * DAY)
    assert watchdog.expired_asks(conn, NOW + 3 * DAY) is None
    watchdog.prune(conn, NOW + 15 * DAY)              # 기록이 지워질 즈음엔 질문도 창 밖
    assert watchdog.expired_asks(conn, NOW + 15 * DAY) is None


def test_no_dispatcher_no_event(conn):
    question(conn, "aaaa1111", NOW - 5 * DAY)
    pending(conn, "결정 #aaaa1111")
    assert watchdog.expired_asks(conn, NOW) is None and events(conn) == []


def test_closed_memo_question_is_not_reported(conn):
    dispatcher(conn)
    question(conn, "aaaa1111", NOW - 5 * DAY)
    memo.done(conn, pending(conn, "결정 #aaaa1111"), NOW - DAY)
    assert watchdog.expired_asks(conn, NOW) is None


# ---------- 원칙 ----------

@pytest.mark.parametrize(("lang", "rule"), [("ko", "질문 메시지 `#ID` 를 적어"), ("en", "citing the question's `#ID`")])
def test_principles_ask_to_cite_question_and_close_when_done(monkeypatch, lang, rule):
    monkeypatch.setenv("STONER_LANG", lang)
    assert rule in ingress.default_principles()


def test_english_strings(conn, monkeypatch):
    monkeypatch.setenv("STONER_LANG", "en")
    pending(conn, "waiting for the user to pick", NOW - 10 * DAY)
    out = memo.waiting_section(conn, NOW)
    assert out.startswith("⏳ 1 pending memos waiting for the user") and "unchanged for over 7 days" in out
