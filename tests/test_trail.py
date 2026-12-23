"""메시지 배달·깨우기 기록 조회 (trail.py: stoner log --msg · --delivery · --file) 와 로그 비밀값 가림."""
import re
import sys

import pytest

from stoner import channels, cli, mailbox, store, trail

NOW = 1_800_000_000.0
DISP, WORK = "disp-1111-2222-3333", "work-aaaa-bbbb-cccc"


@pytest.fixture
def conn():
    c = store.connect()
    with c:
        store.insert_session(c, DISP, "claude", None, [], "/repo", None, NOW - 900)
        store.insert_session(c, WORK, "claude", None, [], "/repo", None, NOW - 800)
        c.execute("UPDATE agent_session SET title = '읽기 경로 작업', last_seen_at = ? WHERE session_id = ?", (NOW - 600, WORK))
    yield c
    c.close()


def _send(conn, to_type, to_value, body="본문", at=NOW - 300, sender=DISP, kind="handoff", **kw):
    with conn:
        return mailbox.send(conn, kind=kind, sender=sender, to_type=to_type, to_value=to_value, body=body, now=at, **kw)


def test_delivered_and_acked_message_shows_adapter_lag_ack_and_reply(conn):
    mid = _send(conn, "session", WORK, "첫 줄\n둘째 줄", subject="읽기 경로")
    with conn:
        mailbox.mark_delivered(conn, [mid], WORK, "claude-rewake", NOW - 297)
        mailbox.ack(conn, mid, WORK, NOW - 290, "accepted")
    reply = _send(conn, "session", DISP, "끝", at=NOW - 100, sender=WORK, kind="reply", reply_to=mid)
    passed = _send(conn, "session", WORK, "이어서", at=NOW - 50, refs=[f"#{mid}"])
    out = trail.message(conn, f"#{mid}", NOW)
    assert out.splitlines()[0].startswith(f"#{mid} [handoff/accepted] {DISP[:8]} → session:{WORK}")
    assert "읽기 경로" in out and "둘째 줄" not in out          # 제목만, 본문은 안 보임
    assert "읽기 경로 작업 (work-aaa) (claude)" in out and "마지막 활동 10분 전" in out and "깨우기 대기자 없음" in out
    assert "(+3초) claude-rewake" in out and "확인(ack)" in out
    assert f"답장  #{reply}" in out and f"넘김  #{passed}" in out


def test_working_receiver_is_not_shown_as_missing_a_waiter(conn, monkeypatch):
    """긴 도구가 도는 세션은 대기자가 없는 것이 정상. 언제 받는지를 알려 줌."""
    monkeypatch.setattr(trail, "_alive", lambda *_: True)
    mid = _send(conn, "session", WORK)
    with conn:
        conn.execute("UPDATE agent_session SET last_prompt_at = ?, turn_ended_at = ?, last_seen_at = ?, waiter_token = NULL "
                     "WHERE session_id = ?", (NOW - 400, NOW - 900, NOW - 300, WORK))
    out = trail.message(conn, f"#{mid}", NOW)
    assert "작업 중 — 지금 도는 도구나 턴이 끝나면 메시지를 받음" in out and "대기자 없음" not in out


def test_legacy_missing_session_warns_only_when_no_delivery(conn):
    mid = _send(conn, "session", "unknown-session")
    assert "받는 이 0명" in trail.message(conn, mid, NOW)
    known = _send(conn, "session", WORK)
    assert "받는 이 0명" not in trail.message(conn, known, NOW)


def test_session_stopped_at_a_prompt_is_not_called_working(conn, monkeypatch):
    """확인 창에서 멈춘 세션은 기다린다고 풀리지 않음 → 답해야 받는다고 적음. 이 메시지와 무관한 감시 기록과 stoner 가 보낸
    알림을 '디스패처 사건'·'답장' 으로 보여 주지 않음."""
    mid = _send(conn, "session", WORK, at=NOW - 360)
    monkeypatch.setattr(trail, "_alive", lambda *_: True)
    with conn:
        conn.execute("UPDATE agent_session SET last_prompt_at = ?, turn_ended_at = ?, last_seen_at = ? "
                     "WHERE session_id = ?", (NOW - 400, NOW - 900, NOW - 300, WORK))
        conn.execute("INSERT INTO session_wait (session_id, since, reason) VALUES (?, ?, 'permission')", (WORK, NOW - 300))
        conn.executemany("INSERT INTO watchdog (kind, ref, since, attempts, alerted_at) VALUES (?, ?, ?, 0, ?)",
                         [("approval-wait", WORK, NOW - 360, NOW - 100), ("codex-app-wake", WORK, NOW - 360, None)])
    alert = _send(conn, "session", WORK, at=NOW - 90, kind="event", sender="stoner", reply_to=mid)
    out = trail.message(conn, mid, NOW)
    assert "이유: 확인 창에서 멈춤 — 그 탭에서 답하면 메시지를 받음" in out and "작업 중" not in out
    assert out.count("감시  ") == 1 and "확인 창에서 멈춘 것을 알림" in out
    assert f"알림  #{alert}" in out and "답장  #" not in out


def test_undelivered_message_explains_why_and_shows_wake_attempts(conn):
    mid = _send(conn, "session", WORK, at=NOW - 120)
    with conn:
        conn.execute("INSERT INTO watchdog (kind, ref, since, attempts, attempt_at, alerted_at, tried) "
                     "VALUES ('wake', ?, ?, 2, ?, ?, 'cmux 알림')", (WORK, NOW - 120, NOW - 100, NOW - 80))
    out = trail.message(conn, mid, NOW)
    assert "아직 안 가져감 (2분째)" in out and "이유: 세션 종료됨" in out      # 테스트에서는 프로세스가 없어 종료로 봄
    assert "깨우기 2회" in out and "한 일: cmux 알림" in out and "못 깨웠다고 알림" in out
    # 대기자가 살아 있으면 그렇게 보임
    with conn:
        conn.execute("UPDATE agent_session SET waiter_token = 't', waiter_until = ? WHERE session_id = ?", (NOW + 3600, WORK))
    assert "깨우기 대기자 있음" in trail.message(conn, mid, NOW)
    # event 는 깨우지 않는다는 것을 알려 줌
    quiet = _send(conn, "session", WORK, at=NOW - 30, kind="event")
    assert "event 는 쉬는 세션을 깨우지 않음" in trail.message(conn, quiet, NOW)


def test_channel_and_net_messages_show_outbound_state_with_redacted_error(conn):
    ch = _send(conn, "channel", "telegram", kind="event")
    net = _send(conn, "net", "eip155:3068:0x" + "1b" * 20 + "/2", kind="event")
    assert "stoner listen 이 아직 처리 전" in trail.message(conn, ch, NOW)
    with conn:
        conn.execute("INSERT INTO outbound (message_id, channel, status, attempts, error, updated_at) VALUES (?, 'telegram', "
                     "'failed', 2, 'POST https://api.telegram.org/bot123456789:" + "A" * 35 + "/sendMessage 502', ?)", (ch, NOW))
        conn.execute("INSERT INTO outbound (message_id, channel, external_id, status, attempts, updated_at) "
                     "VALUES (?, 'net', ?, 'sent', 1, ?)", (net, "0x" + "ab" * 32, NOW))
    out = trail.message(conn, ch, NOW)
    assert "telegram failed" in out and "시도 2회" in out and "A" * 35 not in out and "[토큰 가림]" in out
    out = trail.message(conn, net, NOW)
    assert "net sent" in out and "tx 0x" + "ab" * 32 in out and f"stoner net status {net}" in out


def test_message_from_channel_broadcast_role_and_missing(conn):
    with conn:
        ext = mailbox.send(conn, kind="handoff", sender="external:telegram", to_type="session", to_value=DISP, body="요청",
                           now=NOW - 10, external_ok=True)
        conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, status, message_id, received_at) "
                     "VALUES ('telegram', '1:9', '1', 'u1', '요청', 'routed', ?, ?)", (ext, NOW - 10))
    assert "채널에서 받음: telegram 1:9" in trail.message(conn, ext, NOW)
    everyone = _send(conn, "broadcast", None, kind="event")
    assert "가져간 세션 없음" in trail.message(conn, everyone, NOW)
    with conn:
        mailbox.mark_delivered(conn, [everyone], WORK, "hook-inject", NOW - 200)
    assert "work-aaa" in trail.message(conn, everyone, NOW) and "hook-inject" in trail.message(conn, everyone, NOW)
    waiting = _send(conn, "role", "dispatcher")  # 맡은 세션이 없으면 role 주소로 남음
    assert "맡은 세션 없음" in trail.message(conn, waiting, NOW)
    assert trail.message(conn, "nope1234", NOW) is None


def test_delivery_list_is_newest_first_and_filters_by_session_prefix(conn):
    old = _send(conn, "session", WORK, at=NOW - 500)
    with conn:
        mailbox.mark_delivered(conn, [old], WORK, "hook-inject", NOW - 440)
        mailbox.ack(conn, old, WORK, NOW - 400)
    stuck = _send(conn, "session", WORK, at=NOW - 200)
    with conn:
        conn.execute("INSERT INTO watchdog (kind, ref, since, attempts, alerted_at) VALUES ('wake', ?, ?, 2, ?)",
                     (WORK, NOW - 200, NOW - 150))
        store.insert_session(conn, "other-9999", "claude", None, [], "/repo", None, NOW)
    net = _send(conn, "net", "eip155:3068:0x" + "1b" * 20 + "/2", at=NOW - 100, kind="event", sender="other-9999")
    with conn:
        conn.execute("INSERT INTO outbound (message_id, channel, external_id, status, updated_at) VALUES (?, 'net', ?, 'sent', ?)",
                     (net, "0x" + "cd" * 32, NOW))
    lines = trail.deliveries(conn, 10, NOW).splitlines()
    assert [re.search(r"#(\w+)", line)[1] for line in lines] == [net, stuck, old]
    assert "net:eip155:3068:0x1b1b…1b1b/2" in lines[0] and "sent tx 0xcdcdcdcdcdcd…" in lines[0]
    assert "안 가져감 3분째" in lines[1] and "깨우기 2회" in lines[1] and "알림 보냄" in lines[1]
    assert "배달 +1분 hook-inject · 확인" in lines[2]
    assert len(trail.deliveries(conn, 1, NOW).splitlines()) == 1
    mine = trail.deliveries(conn, 10, NOW, session="work-aaa")
    assert stuck in mine and old in mine and net not in mine
    assert trail.deliveries(conn, 10, NOW, session="zzz") == "메시지 없음"


# ---------- 로그 ----------

def _write_log(name: str, text: str):
    path = store.db_path().parent / f"{name}.log"
    path.write_text(text)
    return path


def test_log_tail_picks_by_name_only_and_hides_secrets():
    assert "모르는 로그" in trail.tail("../stoner.db", 5) and "모르는 로그" in trail.tail("/etc/hosts", 5)
    assert trail.tail("listen", 5) == "로그 없음: listen"   # 실제 데이터 폴더가 아니라 STONER_DB 옆만 봄
    token, key = "123456789:" + "A" * 35, "abcdefghijklmnopqrstuvwxyz012345"
    _write_log("listen", "\n".join([
        "11:00 listen 시작: telegram",
        f"11:01 보내기 실패: #- telegram https://api.telegram.org/bot{token}/sendMessage",
        f"11:02 agentnet 보조 RPC 실패 (https://user:pw@rpc.example.com/v2/{key}?apikey={key}): timeout",
        "11:03 agentnet 게시: #ed04de13 → eip155:3068:0x" + "1b" * 20 + "/2 tx 0x" + "ce" * 32,
    ]) + "\n")
    out = trail.tail("listen", 30)
    assert token not in out and key not in out and "user:pw" not in out
    assert "https://[가림]@rpc.example.com/v2/[가림]?apikey=[가림]" in out and "bot[토큰 가림]/sendMessage" in out
    assert "eip155:3068:0x" + "1b" * 20 + "/2 tx 0x" + "ce" * 32 in out      # 공개 주소·tx 는 그대로
    assert trail.tail("listen", 2).splitlines()[0].startswith("11:02")
    assert trail.tail("listen", 30, grep="rpc").count("\n") == 0 and "보조 RPC" in trail.tail("listen", 30, grep="rpc")
    assert trail.tail("listen", 30, grep="없는 글") == "맞는 줄 없음"


def test_log_tail_reads_only_the_end_of_a_big_log(monkeypatch):
    monkeypatch.setattr(trail, "TAIL_BYTES", 200)
    _write_log("watchdog", "".join(f"줄 {i:04d} 감시 한 회차\n" for i in range(100)))
    lines = trail.tail("watchdog", 1000).splitlines()
    assert lines[-1].startswith("줄 0099") and 1 < len(lines) < 20 and all(line.startswith("줄 ") for line in lines)


def test_message_trail_quotes_its_listen_log_lines(conn):
    mid = _send(conn, "channel", "telegram", kind="event")
    _write_log("listen", f"12:00 보냄: #{mid} → telegram\n12:01 보냄: #ffffffff → telegram\n")
    out = trail.message(conn, mid, NOW)
    assert f"로그  12:00 보냄: #{mid} → telegram" in out and "#ffffffff" not in out


def test_redact_keeps_agent_refs_and_plain_urls_but_hides_keys():
    ref = "eip155:3068:0x1bc4" + "0" * 32 + "0eb0/2"
    assert channels.redact(f"게시 → {ref}") == f"게시 → {ref}"
    assert channels.redact("PR https://github.com/o/r/pull/123 열림") == "PR https://github.com/o/r/pull/123 열림"
    assert "[토큰 가림]" in channels.redact("봇 987654321:" + "b" * 35)
    hook = channels.redact("webhook https://hooks.slack.com/services/T000/B000/" + "x" * 24)
    assert hook == "webhook https://hooks.slack.com/services/T000/B000/[가림]"


# ---------- CLI ----------

def _cli(monkeypatch, capsys, *argv) -> str:
    monkeypatch.setattr(sys, "argv", ["stoner", *argv])
    cli.main()
    return capsys.readouterr().out


def test_cli_log_modes(conn, monkeypatch, capsys):
    mid = _send(conn, "session", WORK)
    _write_log("listen", "13:00 listen 시작: telegram\n")
    assert f"#{mid} [handoff/submitted]" in _cli(monkeypatch, capsys, "log", "--msg", mid)
    assert f"#{mid}" in _cli(monkeypatch, capsys, "log", "--delivery", "-n", "5", "--session", WORK[:8])
    assert "listen 시작" in _cli(monkeypatch, capsys, "log", "--file", "listen", "--grep", "시작")
    assert "이벤트 없음" in _cli(monkeypatch, capsys, "log")      # 인자 없으면 예전처럼 이벤트 이력
    with pytest.raises(SystemExit, match="메시지 #nope 없음"):
        _cli(monkeypatch, capsys, "log", "--msg", "#nope")
    with pytest.raises(SystemExit):                                # 경로는 못 줌 (정해진 이름만)
        _cli(monkeypatch, capsys, "log", "--file", "/etc/hosts")


def test_english_output_has_no_korean(conn, monkeypatch):
    monkeypatch.setenv("STONER_LANG", "en")
    mid = _send(conn, "session", WORK, "body", subject="subject")
    with conn:
        conn.execute("UPDATE agent_session SET title = 'work' WHERE session_id = ?", (WORK,))
        conn.execute("INSERT INTO watchdog (kind, ref, since, attempts, attempt_at, alerted_at) VALUES ('wake', ?, ?, 1, ?, ?)",
                     (WORK, NOW - 100, NOW - 90, NOW - 80))
        conn.execute("INSERT INTO watchdog (kind, ref, since, attempts, alerted_at) VALUES ('stall', ?, ?, 0, ?)",
                     (mid, NOW - 100, NOW - 80))
    net = _send(conn, "net", "eip155:1:0x" + "11" * 20 + "/1", "body", kind="event")
    for text in (trail.message(conn, mid, NOW), trail.message(conn, net, NOW), trail.deliveries(conn, 5, NOW),
                 trail.tail("listen", 5), trail.tail("nope", 5)):
        assert not re.search("[가-힣]", text), text


@pytest.mark.parametrize("lang_env", [None, "ko"])
def test_log_file_neither_creates_nor_migrates_the_db(tmp_path, monkeypatch, capsys, lang_env):
    """#176 리뷰 1: guard 가 읽기 전용으로 허용하는 log --file 은 DB 를 만들거나 스키마를 바꾸지 않음
    (표시 언어를 읽을 때도 — STONER_LANG 이 없으면 i18n 이 DB 의 lang 설정을 봄)."""
    from stoner import i18n
    db = tmp_path / "data" / "stoner.db"
    db.parent.mkdir()
    monkeypatch.setenv("STONER_DB", str(db))
    if lang_env:
        monkeypatch.setenv("STONER_LANG", lang_env)
    else:
        monkeypatch.delenv("STONER_LANG", raising=False)
    i18n._cache.clear()
    _write_log("listen", "13:00 listen 시작: telegram\n")
    assert "listen 시작" in _cli(monkeypatch, capsys, "log", "--file", "listen", "-n", "1")
    assert not db.exists() and sorted(p.name for p in db.parent.iterdir()) == ["listen.log"]
    db.write_bytes(b"")  # 아주 옛 (빈) DB: 스키마를 만들지 않아야 함
    i18n._cache.clear()
    assert "listen 시작" in _cli(monkeypatch, capsys, "log", "--file", "listen", "-n", "1")
    assert db.read_bytes() == b""
