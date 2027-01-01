"""사용자 요청 할 일표 (tasks.py): 채널 요청 handoff·ack·답장으로 생기고 바뀜, status 맨 위에 보임."""
import json
import subprocess
import sys

import pytest

from stoner import mailbox, mcp_server, store, tasks, top

DISP = "d" * 8 + "-0000-0000-0000-000000000001"
WORK = "w" * 8 + "-0000-0000-0000-000000000002"
OTHER = "o" * 8 + "-0000-0000-0000-000000000003"
NOW = 1_800_000_000.0


@pytest.fixture
def conn():
    c = store.connect()
    with c:
        for sid in (DISP, WORK, OTHER):
            store.insert_session(c, sid, "claude", "1", "", "/tmp", None, NOW - 1000)
        c.execute("INSERT INTO spawned_session (session_id, spawned_at) VALUES (?, 1.0)", (DISP,))
        store.set_setting(c, "telegram_allowed_users", "U1")
    yield c
    c.close()


def channel_request(conn, text="stoner 할 일표 만들어줘\n자세한 설명", author="U1", now=NOW - 600) -> str:
    """stoner listen 이 넣는 모양: external:telegram → dispatcher handoff + inbound 기록."""
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender="external:telegram", to_type="session", to_value=DISP,
                           body=text, now=now, external_ok=True)
        conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, status, message_id, "
                     "received_at) VALUES ('telegram', ?, 'T1', ?, ?, 'routed', ?, ?)", (f"T1:{mid}", author, text, mid, now))
    return mid


def handoff(conn, source, to=WORK, sender=DISP, subject="할 일표", now=NOW - 500, reassign=False) -> str:
    if reassign:
        from tests.test_assignment_fencing_cli import trust_dispatcher
        trust_dispatcher(conn, sender)
    with conn:
        return mailbox.send(conn, kind="handoff", sender=sender, to_type="session", to_value=to, body="요약 지시",
                            now=now, subject=subject, refs=[f"#{source}"], reassign=reassign)


def only(conn) -> tasks.Task:
    rows = conn.execute("SELECT id FROM task").fetchall()
    assert len(rows) == 1, rows
    return tasks.get(conn, rows[0][0])


def test_overdue_decisions_stay_above_the_approval_line(conn):
    tasks.add(conn, "choose version", NOW - 4 * 86400, state="waiting-user")
    conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at) "
                 "VALUES ('tok', 'abcdef0123456789', 'permission', 'Bash', 'ls', 'sent', ?)", (NOW - 60,))
    conn.commit()
    text = tasks.render(conn, NOW).splitlines()
    assert "4일째 대기" in text[0] and "choose version" in text[0]
    assert text[1] == "[승인 대기] abcdef01"
    assert "승인 대기" not in tasks.render(conn, NOW, tag="stoner")



def test_three_day_decisions_lead_board_and_daily_digest(conn, capsys):
    from datetime import date
    from unittest.mock import patch
    from stoner import digest, memo
    day = 86400
    tasks.add(conn, "choose version", NOW - 4 * day, state="waiting-user")
    memo.add(conn, "confirm venue", NOW - 5 * day, kind="pending")
    memo.add(conn, "new question", NOW - 3 * day, kind="pending")
    conn.commit()
    text = tasks.render(conn, NOW).splitlines()
    assert "5일째 대기" in text[0] and "confirm venue" in text[0]
    assert "4일째 대기" in text[1] and "choose version" in text[1]
    assert "3일째 대기" not in "\n".join(text)
    with patch("time.time", return_value=NOW):
        digest.run("daily", date.fromtimestamp(NOW), False, "md", None, False)
    assert "5일째 대기" in capsys.readouterr().out


def test_handoff_of_channel_request_creates_task(conn):
    src = channel_request(conn)
    hid = handoff(conn, src)
    task = only(conn)
    assert (task.source_id, task.handoff_id, task.owner, task.state, task.title, task.channel) == \
        (src, hid, WORK, "working", "할 일표", "telegram")
    assert tasks.get(conn, f"#{src}").id == tasks.get(conn, hid).id == task.id


def test_handoff_with_unverified_ref_is_ignored(conn):
    with conn:
        mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=WORK, body="가짜 ref", now=NOW,
                     refs=["#nothere"])
    assert conn.execute("SELECT COUNT(*) FROM task").fetchone()[0] == 0


def test_dispatcher_handoff_without_refs_creates_task(conn):
    """터미널로 받은 요청: dispatcher 가 refs 없이 넘겨도 한 줄, 넘겨받은 세션의 ack 로 바뀜."""
    with conn:
        hid = mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=WORK,
                           body="터미널 요청: 성능 체크\n자세한 설명", now=NOW)
    task = only(conn)
    assert (task.source_id, task.handoff_id, task.owner, task.state, task.title, task.channel) == \
        (None, hid, WORK, "working", "터미널 요청: 성능 체크", None)
    with conn:
        mailbox.ack(conn, hid, WORK, NOW + 10, state="completed")
    assert only(conn).state == "done"


def test_non_dispatcher_handoff_without_refs_is_ignored(conn):
    with conn:
        mailbox.send(conn, kind="handoff", sender=OTHER, to_type="session", to_value=WORK, body="그냥 일", now=NOW)
    assert conn.execute("SELECT COUNT(*) FROM task").fetchone()[0] == 0


def test_not_allowed_author_or_non_dispatcher_sender_is_ignored(conn):
    src = channel_request(conn, author="U9")  # 허용 사용자가 아님
    handoff(conn, src)
    src2 = channel_request(conn)
    handoff(conn, src2, sender=OTHER)  # dispatcher 가 아닌 세션이 넘김
    assert conn.execute("SELECT COUNT(*) FROM task").fetchone()[0] == 0


def test_owner_ack_moves_state(conn):
    src = channel_request(conn)
    hid = handoff(conn, src)
    with conn:
        mailbox.ack(conn, hid, WORK, NOW - 400, "accepted")
    assert only(conn).state == "working"
    with conn:
        mailbox.ack(conn, hid, WORK, NOW - 300, "completed")
    task = only(conn)
    assert task.state == "done" and task.done_at == NOW - 300


def test_rehandoff_after_decline_takes_new_owner(conn):
    src = channel_request(conn)
    hid = handoff(conn, src)
    with conn:
        mailbox.ack(conn, hid, WORK, NOW - 400, "declined")
    assert only(conn).state == "declined"
    hid2 = handoff(conn, src, to=OTHER, now=NOW - 300)
    task = only(conn)
    assert (task.handoff_id, task.owner, task.state, task.done_at) == (hid2, OTHER, "working", None)


def test_dispatcher_accepting_request_creates_task_and_handoff_reuses_it(conn):
    src = channel_request(conn)
    with conn:
        mailbox.ack(conn, src, DISP, NOW - 550, "accepted")
    task = only(conn)
    assert (task.owner, task.state, task.title, task.handoff_id) == (DISP, "working", "stoner 할 일표 만들어줘", None)
    hid = handoff(conn, src)
    task = only(conn)
    assert (task.owner, task.handoff_id) == (WORK, hid)
    # dispatcher 가 받은 메시지를 completed 로 닫아도 넘긴 일은 그대로 (넘겨받은 세션이 끝내야 끝남)
    with conn:
        mailbox.ack(conn, src, DISP, NOW - 450, "completed")
    assert only(conn).state == "working"


def test_dispatcher_handles_request_itself(conn):
    src = channel_request(conn)
    with conn:
        mailbox.ack(conn, src, DISP, NOW - 550, "working")
        mailbox.ack(conn, src, DISP, NOW - 500, "completed")
    assert only(conn).state == "done"


def test_dispatcher_completed_without_accept_creates_nothing(conn):
    src = channel_request(conn)
    with conn:
        mailbox.ack(conn, src, DISP, NOW - 500, "completed")
    assert conn.execute("SELECT COUNT(*) FROM task").fetchone()[0] == 0


def test_other_session_cannot_accept_someone_elses_channel_request(conn):
    src = channel_request(conn)
    with conn:
        mailbox.ack(conn, src, OTHER, NOW - 500, "accepted")
    assert conn.execute("SELECT COUNT(*) FROM task").fetchone()[0] == 0


def test_owner_reply_becomes_note(conn):
    src = channel_request(conn)
    hid = handoff(conn, src)
    with conn:
        mailbox.send(conn, kind="reply", sender=WORK, to_type="session", to_value=DISP, body="PR #15 열었음\n자세히",
                     now=NOW - 100, reply_to=hid)
    task = only(conn)
    assert task.note == "PR #15 열었음" and task.updated_at == NOW - 100
    with conn:  # 주인이 아닌 세션의 답장은 반영 안 함
        mailbox.send(conn, kind="reply", sender=OTHER, to_type="session", to_value=DISP, body="딴 얘기",
                     now=NOW - 50, reply_to=hid)
    assert only(conn).note == "PR #15 열었음"


def test_set_and_add(conn):
    src = channel_request(conn)
    handoff(conn, src)
    task = only(conn)
    with conn:
        changed = tasks.update(conn, task.id, NOW, state="review", next_step="리뷰 반영 후 회신")
    assert (changed.state, changed.next_step, changed.updated_at) == ("review", "리뷰 반영 후 회신", NOW)
    with conn:
        assert tasks.update(conn, src, NOW + 1, next_step="").next_step is None
        tid = tasks.add(conn, "직접 넣은 일", NOW, owner=OTHER[:8])
    assert tasks.get(conn, tid).owner == OTHER
    with pytest.raises(KeyError):
        tasks.update(conn, 999, NOW, state="done")
    with pytest.raises(ValueError):
        tasks.update(conn, tid, NOW, state="nope")
    with pytest.raises(ValueError):
        tasks.update(conn, tid, NOW)
    with pytest.raises(ValueError):
        tasks.add(conn, "  ", NOW)


def test_board_groups_waiting_stale_and_done(conn):
    with conn:
        a = tasks.add(conn, "권한 확인 기다림", NOW - 100, owner=WORK)
        b = tasks.add(conn, "조용한 일", NOW - 7200, owner=OTHER, next_step="테스트 돌리기")
        c = tasks.add(conn, "리뷰 중", NOW - 60, owner=DISP, state="review")
        d = tasks.add(conn, "끝난 일", NOW - 300, state="done")
        tasks.add(conn, "오래전 끝난 일", NOW - 3 * 86400, state="done")
        conn.execute("INSERT INTO session_wait (session_id, since, reason) VALUES (?, ?, 'permission')", (WORK, NOW - 180))
        conn.execute("UPDATE agent_session SET last_seen_at = ? WHERE session_id = ?", (NOW - 7200, OTHER))
        conn.execute("UPDATE agent_session SET last_seen_at = ? WHERE session_id = ?", (NOW - 10, DISP))
    open_rows, done_rows = tasks.board(conn, NOW)
    assert [(r.task.id, r.shown_state) for r in open_rows] == [(a, "waiting-user"), (b, "working"), (c, "review")]
    assert open_rows[1].quiet_since == NOW - 7200 and open_rows[0].quiet_since is None
    assert [r.task.id for r in done_rows] == [d]
    text = tasks.render(conn, NOW)
    lines = text.splitlines()
    assert lines[0] == "요청 할 일 3건 미완료 · 최근 완료 1건"
    assert lines[1] == "[내 답 필요] 1" and f"#{a} 권한 확인 기다림 ({WORK[:8]})" in lines[2] and "권한 확인 대기 3분" in lines[2]
    assert "⚠ 2시간째 소식 없음" in text and "다음: 테스트 돌리기" in text
    assert f"✓ #{d} 끝난 일" in text and "오래전" not in text
    data = json.loads(tasks.as_json(conn, NOW))
    assert [x["id"] for x in data["open"]] == [a, b, c] and data["open"][0]["shown_state"] == "waiting-user"


def test_activity_of_owner_session_is_not_stale(conn):
    with conn:
        tasks.add(conn, "열심히 하는 중", NOW - 7200, owner=WORK)
        conn.execute("UPDATE agent_session SET last_seen_at = ? WHERE session_id = ?", (NOW - 30, WORK))
    assert tasks.board(conn, NOW)[0][0].quiet_since is None
    with conn:
        conn.execute("UPDATE agent_session SET last_seen_at = ? WHERE session_id = ?", (NOW - 90, WORK))
        store.set_setting(conn, tasks.STALE_SETTING, "1")
    assert tasks.board(conn, NOW)[0][0].quiet_since == NOW - 90


def test_ended_owner_is_grouped_apart_from_saved_state(conn):
    # 손으로 waiting-user 로 둔 줄도 주인 세션이 끝났으면 '응답 대기' 가 아니라 따로 묶음
    with conn:
        a = tasks.add(conn, "주인 사라짐", NOW - 60, owner=WORK, state="waiting-user")
        b = tasks.add(conn, "살아 있음", NOW - 60, owner=OTHER, state="waiting-user")
        conn.execute("UPDATE agent_session SET ended_at = ? WHERE session_id = ?", (NOW - 30, WORK))
    open_rows, _ = tasks.board(conn, NOW)
    assert [(r.task.id, r.shown_state, r.owner_ended) for r in open_rows] == \
        [(b, "waiting-user", False), (a, tasks.OWNER_ENDED, True)]
    out = tasks.render(conn, NOW)
    assert "[백로그] 1" in out and "세션 끝남 · 확인 필요" in out and "[내 답 필요] 1" in out
    section = top.task_section(conn, NOW, tasks.OWNER_ENDED)
    assert section.meta["waiting"] == 1 and len(section.items) == 1


def test_the_last_reply_is_the_one_after_my_answer(conn):
    """회신으로 물은 질문에 답하면 다음 회신은 내 답에 달림. 처음 배정에 온 것만 세어, 답한 뒤에도 옛 질문이 '마지막 회신' 이었음."""
    order = handoff(conn, channel_request(conn))
    with conn:
        asked = mailbox.send(conn, kind="reply", sender=WORK, to_type="session", to_value=DISP, body="24 와 48 중 무엇으로 할까요?", reply_to=order, now=NOW - 400)
        mine = mailbox.send(conn, kind="event", sender="user", to_type="session", to_value=WORK, body="24", reply_to=asked, now=NOW - 300)
    assert tasks.detail(conn, only(conn).id, NOW).reply.startswith("24 와 48")
    with conn:
        mailbox.send(conn, kind="reply", sender=WORK, to_type="session", to_value=DISP, body="24개로 만들었습니다", reply_to=mine, now=NOW - 200)
        mailbox.send(conn, kind="reply", sender=OTHER, to_type="session", to_value=DISP, body="남의 회신", reply_to=mine, now=NOW - 100)
    assert tasks.detail(conn, only(conn).id, NOW).reply == "24개로 만들었습니다"


def test_a_stopped_task_says_why(conn):
    """새 눈은 '유휴·조용' 만 보고 끝난 일인지 막힌 일인지 몰라 하나씩 열어 봤음. 아는 것만 적고 끝났다고 단정하지 않음."""
    task_id = handoff(conn, channel_request(conn)) and only(conn).id

    def line(started, ended, seen):
        with conn:
            conn.execute("UPDATE task SET state = 'working', updated_at = ? WHERE id = ?", (started, task_id))
            conn.execute("UPDATE agent_session SET last_prompt_at = ?, turn_ended_at = ?, last_seen_at = ? WHERE session_id = ?", (started, ended, seen, WORK))
        row = tasks.detail(conn, task_id, NOW)
        return row.shown_state, tasks.quiet_label(row, NOW)

    assert line(NOW - 900, NOW - 600, NOW - 600) == (tasks.IDLE, "턴을 끝내고 10분째 멈춤 · 회신 없음")
    assert line(NOW - 9000, NOW - 7200, NOW - 7200) == (tasks.IDLE, "⚠ 턴을 끝내고 2시간째 멈춤 · 회신 없음")
    request = only(conn).handoff_id
    with conn:
        mailbox.send(conn, kind="reply", sender=WORK, to_type="session", to_value=DISP, body="다 했습니다", reply_to=request, now=NOW - 660)
    assert line(NOW - 900, NOW - 600, NOW - 600) == (tasks.IDLE, "턴을 끝내고 10분째 멈춤 · 11분 전에 회신함 · 완료 표시 없음")
    with conn:
        conn.execute("UPDATE task SET created_at = ? WHERE id = ?", (NOW - 9999, task_id))
        conn.execute("INSERT INTO session_pr (session_id, url, created_at) VALUES (?, 'u18', ?)", (WORK, NOW - 700))
        conn.execute("INSERT INTO pull_request (url, repo, number, head, base, state, work_unit_id, first_seen_at, updated_at) "
                     "VALUES ('u18', 'o/r', 18, 'h', 'main', 'MERGED', 'w', ?, ?)", (NOW - 700, NOW - 620))
    assert line(NOW - 900, NOW - 600, NOW - 600) == (tasks.IDLE, "턴을 끝내고 10분째 멈춤 · PR #18 머지됨 · 완료 표시 없음")
    with conn:  # 다른 열린 일도 맡고 있으면 어느 일의 PR 인지 모름
        other = tasks.add(conn, "다른 일", NOW - 650, owner=WORK)
    assert "PR #18" not in line(NOW - 900, NOW - 600, NOW - 600)[1]
    with conn:
        conn.execute("UPDATE task SET state = 'done', done_at = ? WHERE id = ?", (NOW, other))
        conn.execute("UPDATE pull_request SET state = 'OPEN'")
    assert "11분 전에 회신함" in line(NOW - 900, NOW - 600, NOW - 600)[1]
    assert line(NOW - 7200, NOW - 9000, NOW - 7200) == (tasks.IDLE, "⚠ 턴을 안 끝낸 채 2시간째 소식 없음 (오래 도는 명령일 수 있음)")
    assert line(NOW - 60, NOW - 900, NOW - 30) == ("working", "")


def test_saved_waiting_user_gets_quiet_mark(conn):
    # 권한·질문 창 없이 저장 상태만 waiting-user 인 줄도 오래 조용하면 표시, 창이 떠 있으면 안 함
    with conn:
        tid = tasks.add(conn, "결정 기다림", NOW - 7200, owner=WORK, state="waiting-user")
        conn.execute("UPDATE agent_session SET last_seen_at = ? WHERE session_id = ?", (NOW - 7200, WORK))
    row = tasks.detail(conn, tid, NOW)
    assert (row.shown_state, row.quiet_since) == ("waiting-user", NOW - 7200)
    assert "소식 없음" in tasks.render(conn, NOW)
    with conn:
        conn.execute("INSERT INTO session_wait (session_id, since, reason) VALUES (?, ?, 'permission')",
                     (WORK, NOW - 60))
    assert tasks.detail(conn, tid, NOW).quiet_since is None


def test_codex_owner_ignores_shared_daemon_pid(conn):
    # Codex 대화들은 app-server 데몬 pid 하나를 같이 씀: pid 생존으로 끝남을 판정하지 않고 종료 기록만 봄
    with conn:
        conn.execute("UPDATE agent_session SET agent = 'codex', pid = 999999 WHERE session_id = ?", (WORK,))
        tid = tasks.add(conn, "codex 일", NOW - 60, owner=WORK)
    assert tasks.detail(conn, tid, NOW).owner_ended is False
    with conn:
        conn.execute("UPDATE agent_session SET ended_at = ? WHERE session_id = ?", (NOW - 30, WORK))
    assert tasks.detail(conn, tid, NOW).shown_state == tasks.OWNER_ENDED
    with conn:
        conn.execute("UPDATE agent_session SET agent = 'claude', ended_at = NULL WHERE session_id = ?", (WORK,))
    assert tasks.detail(conn, tid, NOW).owner_ended is True  # claude 는 pid 가 죽었으면 끝남


def plain_handoff(conn, to=WORK, sender=DISP, subject="터미널 요청", now=NOW - 500, refs=None) -> str:
    with conn:
        return mailbox.send(conn, kind="handoff", sender=sender, to_type="session", to_value=to, body="지시",
                            now=now, subject=subject, refs=refs or [])


def test_task_add_and_set_link_a_handoff(conn):
    hid = plain_handoff(conn, sender=OTHER)  # dispatcher 가 아니라 자동 줄은 안 생김
    assert conn.execute("SELECT COUNT(*) FROM task").fetchone()[0] == 0
    with conn:
        a = tasks.add(conn, "손으로 넣은 일", NOW - 400, handoff_id=f"#{hid}")
    assert (tasks.get(conn, a).owner, tasks.get(conn, a).handoff_id) == (WORK, hid)
    with conn, pytest.raises(ValueError, match="이미 할 일"):
        tasks.add(conn, "또", NOW - 300, handoff_id=hid)
    with conn, pytest.raises(ValueError, match="없음"):
        tasks.add(conn, "없는 handoff", NOW - 300, handoff_id="nope0000")
    with conn:
        mailbox.ack(conn, hid, WORK, NOW - 200, state="completed")
    assert tasks.get(conn, a).state == "done"

    hid2 = plain_handoff(conn, sender=OTHER, to=OTHER, now=NOW - 100)
    with conn:
        b = tasks.add(conn, "나중에 이을 일", NOW - 90, owner=WORK)
        c = tasks.add(conn, "주인 없는 일", NOW - 90)
        tasks.update(conn, b, NOW - 80, handoff=hid2)
    assert (tasks.get(conn, b).handoff_id, tasks.get(conn, b).owner) == (hid2, WORK)  # 이미 주인이 있으면 그대로
    hid3 = plain_handoff(conn, sender=OTHER, to=OTHER, now=NOW - 70)
    with conn:
        tasks.update(conn, c, NOW - 60, handoff=hid3)
    assert tasks.get(conn, c).owner == OTHER  # 주인이 없으면 받은 세션


def test_backfill_handoffs_once(conn):
    # dispatcher 를 못 알아보던 동안 줄이 안 생긴 handoff (자동 기록을 끈 채로 보냄)
    src = channel_request(conn)
    with conn:
        conn.execute("DELETE FROM spawned_session")
    done = plain_handoff(conn, subject="끝난 일", now=NOW - 5000)
    open_ = plain_handoff(conn, to=OTHER, subject="안 끝난 일", now=NOW - 4000)
    linked = plain_handoff(conn, to=OTHER, subject="손으로 넣은 줄의 일", now=NOW - 3500)
    follow = plain_handoff(conn, subject="추가 단서", now=NOW - 3400, refs=[f"#{done}"])
    old = plain_handoff(conn, subject="오래된 일", now=NOW - (tasks.BACKFILL_HOURS + 1) * 3600)
    by_req = handoff(conn, src, now=NOW - 3300)
    with conn:
        req_task = tasks.add(conn, "채널 요청", NOW - 3300, owner=DISP, source_id=src)
        manual = tasks.add(conn, "손으로 넣은 줄", NOW - 3000, owner=OTHER, state="waiting-user")
        mailbox.ack(conn, done, WORK, NOW - 4500, state="completed")
        conn.execute("INSERT INTO spawned_session (session_id, spawned_at) VALUES (?, 1.0)", (DISP,))
    assert conn.execute("SELECT COUNT(*) FROM task WHERE handoff_id IS NOT NULL").fetchone()[0] == 0

    with conn:
        assert tasks.backfill_handoffs(conn, NOW) == 4
    by_handoff = {r[0]: r[1:] for r in conn.execute("SELECT handoff_id, id, state, owner, title FROM task")}
    assert set(by_handoff) == {done, open_, linked, by_req}
    assert by_handoff[done][1:3] == ("done", WORK)
    assert by_handoff[open_][1:] == ("working", OTHER, "안 끝난 일")
    assert by_handoff[linked][0] == manual
    assert by_handoff[by_req][0] == req_task and tasks.get(conn, req_task).owner == WORK
    assert follow not in by_handoff and old not in by_handoff
    with conn:
        assert tasks.backfill_handoffs(conn, NOW) == 0  # 한 번만


def test_empty_board(conn):
    assert tasks.render(conn, NOW) == "요청 할 일 없음"


def test_render_migrates_legacy_session_wait(conn):
    with conn:
        conn.execute("DROP TABLE session_wait")
        conn.execute("CREATE TABLE session_wait (session_id TEXT PRIMARY KEY, since REAL NOT NULL, "
                     "reason TEXT, mode TEXT, target TEXT, origin TEXT, origin_index INTEGER, old_title TEXT)")
        conn.execute("INSERT INTO session_wait (session_id, since, reason) VALUES (?, ?, 'permission')",
                     (WORK, NOW - 180))
        # The broken release stamped this version even when the columns were missing.
        conn.execute("PRAGMA user_version = 287515624")
        tasks.add(conn, "권한 확인 기다림", NOW - 100, owner=WORK)

    migrated = store.connect()
    assert "권한 확인 대기 3분" in tasks.render(migrated, NOW)
    assert migrated.execute("SELECT tool_use_id, cleared_at, restore_failures FROM session_wait WHERE session_id = ?",
                            (WORK,)).fetchone() == (None, None, 0)
    assert migrated.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
    migrated.close()


def test_mcp_task_and_status_board(conn, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", WORK)
    out = mcp_server.call("task", {"action": "add", "title": "MCP 로 넣은 일", "next": "첫 단계"})
    tid = int(out.lstrip("#"))
    assert tasks.get(conn, tid).owner == WORK
    assert "review" in mcp_server.call("task", {"action": "set", "id": str(tid), "state": "review"})
    assert "MCP 로 넣은 일" in mcp_server.call("task", {})
    board = mcp_server.call("status", {"board": True})
    assert board.startswith("요청 할 일 1건") and "리뷰" in board
    with pytest.raises(ValueError):  # 없는 할 일은 '모르는 도구'(KeyError)가 아니라 도구 실패
        mcp_server.call("task", {"action": "set", "id": "999", "state": "done"})


def test_cli_status_board_and_task(conn):
    with conn:
        tid = tasks.add(conn, "CLI 로 보는 일", NOW, owner=WORK)
    import os
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_SESSION_ID"}  # 터미널의 사용자로

    def stoner(*args):
        return subprocess.run([sys.executable, "-m", "stoner.entry", *args], capture_output=True, text=True, timeout=60,
                              env=env)
    r = stoner("status", "--board")
    assert r.returncode == 0 and r.stdout.startswith("요청 할 일 1건"), r.stderr
    assert "작업 단위" not in r.stdout
    r = stoner("status")
    assert r.returncode == 0 and r.stdout.startswith("요청 할 일 1건"), r.stderr
    assert "기록 없음" in r.stdout
    r = stoner("task", "set", str(tid), "--state", "waiting-session", "--next", "다른 세션 답 기다림")
    assert r.returncode == 0 and "waiting-session" in r.stdout, r.stderr
    r = stoner("status", "--json")
    assert json.loads(r.stdout)["open"][0]["state"] == "waiting-session"
    r = stoner("task", "add", "손으로", "넣은", "일", "--owner", OTHER)
    assert r.returncode == 0 and tasks.get(conn, int(r.stdout.strip().lstrip("#"))).title == "손으로 넣은 일"
    r = stoner("task", "set", "999", "--state", "done")
    assert r.returncode != 0 and "#999" in r.stderr


def test_native_mcp_hands_task_signals_to_python(conn, native_dir):
    """Rust stoner-mcp 는 refs 있는 handoff·state 있는 ack 를 Python 에 넘겨 할 일표가 같이 기록됨."""
    import os
    src = channel_request(conn)
    reqs = [{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "send", "arguments": {
                "to": f"session:{WORK}", "kind": "handoff", "body": "요약", "subject": "네이티브로 넘긴 일",
                "refs": [f"#{src}"], "session": DISP}}}]
    env = {**os.environ, "STONER_PYTHON": sys.executable, "STONER_LANG": "ko"}
    r = subprocess.run([str(native_dir / "stoner-mcp")], input="".join(json.dumps(x) + "\n" for x in reqs),
                       capture_output=True, text=True, env=env, timeout=60)
    assert json.loads(r.stdout.splitlines()[0])["result"]["isError"] is False, r.stdout
    task = only(conn)
    assert (task.title, task.owner) == ("네이티브로 넘긴 일", WORK)
    reqs = [{"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "ack", "arguments": {
                "id": task.handoff_id, "state": "completed", "session": WORK}}}]
    r = subprocess.run([str(native_dir / "stoner-mcp")], input="".join(json.dumps(x) + "\n" for x in reqs),
                       capture_output=True, text=True, env=env, timeout=60)
    assert "completed" in r.stdout, r.stdout
    assert only(conn).state == "done"
    ack_at = conn.execute("SELECT state_ack_at FROM message WHERE id = ?", (task.handoff_id,)).fetchone()[0]
    assert ack_at is not None
    with conn:
        mailbox.mark_delivered(conn, [task.handoff_id], WORK, "test", ack_at)
        tasks.update(conn, task.id, ack_at + 1, state="review")
    del reqs[0]["params"]["arguments"]["state"]
    r = subprocess.run([str(native_dir / "stoner-mcp")], input=json.dumps(reqs[0]) + "\n",
                       capture_output=True, text=True, env=env, timeout=60)
    assert json.loads(r.stdout.splitlines()[0])["result"]["isError"] is False, r.stdout
    assert conn.execute("SELECT state_ack_at FROM message WHERE id = ?", (task.handoff_id,)).fetchone()[0] == ack_at
    assert tasks.board(conn, ack_at + 2)[0][0].shown_state == "review"


def test_native_mcp_hands_handoff_without_refs_to_python(conn, native_dir):
    """Rust stoner-mcp 로 dispatcher 가 refs 없이 넘긴 handoff 도 할 일표에 기록됨."""
    import os
    reqs = [{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "send", "arguments": {
                "to": f"session:{WORK}", "kind": "handoff", "body": "터미널 요청", "session": DISP}}}]
    env = {**os.environ, "STONER_PYTHON": sys.executable, "STONER_LANG": "ko"}
    r = subprocess.run([str(native_dir / "stoner-mcp")], input="".join(json.dumps(x) + "\n" for x in reqs),
                       capture_output=True, text=True, env=env, timeout=60)
    assert json.loads(r.stdout.splitlines()[0])["result"]["isError"] is False, r.stdout
    assert (only(conn).title, only(conn).owner) == ("터미널 요청", WORK)


# ---------- 리뷰 반영 (PR #15) ----------

def test_ack_from_non_owner_does_not_change_task(conn):
    src = channel_request(conn)
    hid = handoff(conn, src)
    with conn:
        mailbox.mark_delivered(conn, [hid], WORK, "test", NOW - 480)
        mailbox.ack(conn, hid, WORK, NOW - 450, "accepted")
        mailbox.ack(conn, hid, OTHER, NOW - 400, "completed")
    assert only(conn).state == "working"
    assert tasks.board(conn, NOW)[0][0].shown_state == "working"


def test_set_only_by_owner_dispatcher_or_terminal(conn):
    with conn:
        tid = tasks.add(conn, "WORK 의 일", NOW, owner=WORK)
    with pytest.raises(ValueError):
        tasks.update(conn, tid, NOW, state="done", caller=OTHER)
    assert tasks.update(conn, tid, NOW, next_step="a", caller=WORK).next_step == "a"
    assert tasks.update(conn, tid, NOW, next_step="b", caller=DISP).next_step == "b"
    assert tasks.update(conn, tid, NOW, state="done").state == "done"  # 터미널의 사용자


def continued_dispatcher(conn) -> str:
    """role 기록은 옛 ID 에 남고 dispatcher 는 이어진 새 세션 ID 로 일함 (fork·resume 으로 합쳐진 경우)."""
    old, new = "c" * 8 + "-0000-0000-0000-000000000004", "f" * 8 + "-0000-0000-0000-000000000005"
    with conn:
        conn.execute("DELETE FROM spawned_session")
        for sid in (old, new):
            store.insert_session(conn, sid, "claude", "1", "", "/tmp", None, NOW - 900)
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', ?, 1.0)", (old,))
        store.merge_session(conn, old, new, NOW - 800)
    return new


def test_continued_dispatcher_can_set_and_hand_off(conn):
    disp = continued_dispatcher(conn)
    with conn:
        tid = tasks.add(conn, "WORK 의 일", NOW, owner=WORK)
    assert tasks.update(conn, tid, NOW, owner=OTHER, caller=disp).owner == OTHER
    with pytest.raises(ValueError):
        tasks.update(conn, tid, NOW, state="done", caller=WORK)  # 이제 남의 일
    with conn:
        mailbox.send(conn, kind="handoff", sender=disp, to_type="session", to_value=WORK, body="터미널 요청", now=NOW)
    assert conn.execute("SELECT COUNT(*) FROM task").fetchone()[0] == 2


def test_continued_dispatcher_channel_handoff_creates_task(conn):
    disp = continued_dispatcher(conn)
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender="external:telegram", to_type="session", to_value=disp,
                           body="요청", now=NOW - 600, external_ok=True)
        conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, status, message_id, "
                     "received_at) VALUES ('telegram', 'T1:x', 'T1', 'U1', '요청', 'routed', ?, ?)", (mid, NOW - 600))
    handoff(conn, mid, sender=disp)
    assert only(conn).source_id == mid


def test_add_duplicate_source_is_a_clean_error(conn):
    src = channel_request(conn)
    handoff(conn, src)
    with pytest.raises(ValueError, match="#1"):
        tasks.add(conn, "같은 요청", NOW, source_id=src)


def test_reply_to_source_only_from_dispatcher(conn):
    src = channel_request(conn)
    with conn:
        mailbox.ack(conn, src, DISP, NOW - 500, "accepted")
    with conn:
        mailbox.send(conn, kind="reply", sender=OTHER, to_type="channel", to_value="telegram", body="남의 답", now=NOW,
                     reply_to=src)
    assert only(conn).note is None
    with conn:
        mailbox.send(conn, kind="reply", sender=DISP, to_type="channel", to_value="telegram", body="넘겼어요", now=NOW,
                     reply_to=src)
    assert only(conn).note == "넘겼어요"


def test_status_json_refuses_filters(conn):
    import os
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_SESSION_ID"}
    r = subprocess.run([sys.executable, "-m", "stoner.entry", "status", "APP-1", "--json"], capture_output=True,
                       text=True, timeout=60, env=env)
    assert r.returncode != 0 and "--json" in r.stderr


def test_board_recovers_a_completed_handoff_from_its_recipient_ack(conn):
    source = channel_request(conn)
    mid = handoff(conn, source)
    with conn:
        mailbox.mark_delivered(conn, [mid], WORK, "test", NOW - 400)
        mailbox.ack(conn, mid, WORK, NOW - 300, "completed")
        # A later reply changes task activity without changing its state.
        conn.execute("UPDATE task SET state = 'working', done_at = NULL, updated_at = ? WHERE handoff_id = ?",
                     (NOW - 200, mid))

    opened, done = tasks.board(conn, NOW)
    assert not opened
    assert [(row.task.state, row.task.done_at) for row in done] == [("done", NOW - 300)]
    assert tasks.detail(conn, done[0].task.id, NOW).task == done[0].task

    with conn:
        tasks.update(conn, source, NOW - 50, state="review")
        mailbox.ack(conn, mid, WORK, NOW - 30)
    assert tasks.board(conn, NOW)[0][0].shown_state == "review"


@pytest.fixture
def legacy_handoff(conn):
    """Build the records and schema left by the old Codex handoff path."""
    launch = "legacy-launch"
    handoff_at = NOW - 3 * tasks.RECENT_DONE_SEC
    source = channel_request(conn, now=handoff_at - 100)
    mid = handoff(conn, source, to=launch, now=handoff_at)
    with conn:
        store.reserve_codex_launch(conn, launch, "/tmp", handoff_at + 1)
        store.claim_codex_launch(conn, launch, WORK, "/tmp", handoff_at + 2)
        mailbox.mark_delivered(conn, [mid], WORK, "test", NOW - 2 * tasks.RECENT_DONE_SEC)
        mailbox.ack(conn, mid, WORK, NOW - 200, "completed")
        conn.execute("UPDATE task SET owner = ?, state = 'working', updated_at = ?, done_at = NULL",
                     (launch, handoff_at))
        conn.execute("DROP INDEX IF EXISTS idx_handoff_ack")  # the old schema had no such index
        conn.execute("ALTER TABLE message DROP COLUMN state_ack_at")
        conn.execute("ALTER TABLE task DROP COLUMN manual_state_at")
        conn.execute("ALTER TABLE task DROP COLUMN title_origin")
        conn.execute("PRAGMA user_version = 1")
    return mid


@pytest.mark.parametrize("later_activity", ["manual reopen", "dispatcher reply"])
def test_board_preserves_legacy_working_state_after_later_activity(conn, legacy_handoff, later_activity):
    with conn:
        conn.execute("UPDATE task SET state = 'working', updated_at = ?, note = ?",
                     (NOW - 100, later_activity if later_activity == "dispatcher reply" else None))
    with store.connect() as migrated:
        # An ordinary read after the legacy task changed cannot prove a state transition.
        mailbox.ack(migrated, legacy_handoff, WORK, NOW - 50)
        opened, done = tasks.board(migrated, NOW)
        assert not done
        assert [row.shown_state for row in opened] == ["working"]


def test_board_includes_legacy_completion_after_old_delivery(conn, legacy_handoff):
    with store.connect() as migrated:
        opened, done = tasks.board(migrated, NOW)
        assert not opened
        [row] = done
        assert row.task.state == "done"
        assert row.task.done_at is None
        assert row.done_by == NOW - 200
        assert "3분 전까지" in tasks.render(migrated, NOW)
        assert any("3분 전까지" in item.text for item in top.task_section(migrated, NOW).items)
        _, detail = top._task_detail(migrated, str(row.task.id), NOW)
        assert any(isinstance(line, str) and "끝남 3분 전까지" in line for line in detail)
        [item] = json.loads(tasks.as_json(migrated, NOW))["recent_done"]
        assert item["done_at"] is None and item["done_by"] == NOW - 200
        assert tasks.board(migrated, NOW + tasks.RECENT_DONE_SEC) == ([], [])


def test_stateless_reack_does_not_bring_back_old_legacy_completion(conn, legacy_handoff):
    """Re-reading a legacy handoff finished 25 h ago must not move its completion bound into the recent window."""
    finished = NOW - tasks.RECENT_DONE_SEC - 3600
    with conn:
        conn.execute("UPDATE delivery SET acked_at = ? WHERE message_id = ?", (finished, legacy_handoff))
    with store.connect() as migrated:
        assert tasks.board(migrated, NOW) == ([], [])
        with migrated:
            mailbox.ack(migrated, legacy_handoff, WORK, NOW - 50)
        assert tasks.board(migrated, NOW) == ([], [])
        assert json.loads(tasks.as_json(migrated, NOW))["recent_done"] == []
        assert migrated.execute("SELECT acked_at FROM delivery WHERE message_id = ?",
                                (legacy_handoff,)).fetchone()[0] == finished


def test_stateless_ack_keeps_finished_handoff_ack_time(conn):
    source = channel_request(conn)
    mid = handoff(conn, source)
    acked = lambda: conn.execute("SELECT acked_at FROM delivery WHERE message_id = ?", (mid,)).fetchone()[0]  # noqa: E731
    with conn:
        mailbox.mark_delivered(conn, [mid], WORK, "test", NOW - 400)
        mailbox.ack(conn, mid, WORK, NOW - 300)  # 처음 읽음은 기록
    assert acked() == NOW - 300
    with conn:
        mailbox.ack(conn, mid, WORK, NOW - 250)  # 아직 안 끝난 일은 읽을 때마다 옮김
    assert acked() == NOW - 250
    with conn:
        mailbox.ack(conn, mid, WORK, NOW - 200, "completed")
        mailbox.ack(conn, mid, WORK, NOW - 100)  # 끝난 뒤 다시 읽어도 완료 시각은 그대로
    assert acked() == NOW - 200
    with conn:
        mailbox.ack(conn, mid, WORK, NOW - 50, "failed")  # 상태를 바꾸는 ack 는 옮김
    assert acked() == NOW - 50


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_board_follows_continued_worker_and_accepts_its_completion(conn, agent):
    launch = "launch00-0000-0000-0000-000000000000"
    source = channel_request(conn)
    mid = handoff(conn, source, to=launch)
    with conn:
        if agent == "codex":
            store.reserve_codex_launch(conn, launch, "/tmp", NOW - 450)
            store.claim_codex_launch(conn, launch, WORK, "/tmp", NOW - 400)
        else:
            store.insert_session(conn, launch, agent, "1", "", "/tmp", None, NOW - 450)
            assert store.merge_session(conn, launch, WORK, NOW - 400)
        conn.execute("INSERT INTO session_wait (session_id, since, reason) VALUES (?, ?, 'question')",
                     (WORK, NOW - 100))

    assert conn.execute("SELECT owner FROM task").fetchone()[0] == WORK
    with conn:
        # Old databases still have the pre-continuation owner.
        conn.execute("UPDATE task SET owner = ?", (launch,))
    row = tasks.board(conn, NOW)[0][0]
    assert (row.task.owner, row.owner_ended, row.shown_state) == (WORK, False, "waiting-user")

    with conn:
        mailbox.ack(conn, mid, WORK, NOW - 50, "completed")
    assert only(conn).state == "done"


def test_delegated_board_note_comes_from_current_handoff_thread(conn):
    source = channel_request(conn)
    previous = handoff(conn, source, to=OTHER)
    with conn:  # the previous worker's (newer-stamped) reply, stored while it still held the task: M1b holds it after
        mailbox.send(conn, kind="reply", sender=OTHER, to_type="session", to_value=DISP,
                     body="Previous worker update", now=NOW - 200, reply_to=previous)
    current = handoff(conn, source, now=NOW - 400, reassign=True)
    with conn:
        for target, sender, body, at in (
            (current, WORK, "Current worker update", NOW - 300),
            (source, DISP, "Unrelated dispatcher update sent to a reused channel thread", NOW - 100),
        ):
            mailbox.send(conn, kind="reply", sender=sender, to_type="session", to_value=DISP,
                         body=body, now=at, reply_to=target)
        assert only(conn).note == "Current worker update"
        # Simulate the dispatcher excerpt cached by an older release.
        conn.execute("UPDATE task SET note = 'Stale cached reply' WHERE handoff_id = ?", (current,))

    assert tasks.board(conn, NOW)[0][0].task.note == "Current worker update"
    _, detail = top._task_detail(conn, str(only(conn).id), NOW)
    assert "  Current worker update" in detail
    assert not any(isinstance(line, str) and "Unrelated dispatcher update" in line for line in detail)


def test_board_uses_question_after_acknowledgement_as_title(conn):
    question = "추가로 status 기능은 어찌되고있어?"
    source = channel_request(conn, f"잘하고있어\n{question}")
    with conn:
        mailbox.ack(conn, source, DISP, NOW - 550, "accepted")
    assert tasks.board(conn, NOW)[0][0].task.title == question

    handoff(conn, source, subject=None)
    assert tasks.board(conn, NOW)[0][0].task.title == question

    with conn:
        tasks.update(conn, source, NOW, title="요약 지시")
    assert tasks.board(conn, NOW)[0][0].task.title == "요약 지시"

    with conn:
        tasks.update(conn, source, NOW, title="Explicit board title")
    handoff(conn, source, subject=None, now=NOW + 1)
    assert tasks.board(conn, NOW)[0][0].task.title == "Explicit board title"


def test_board_migrates_ack_and_title_provenance_and_indexes_replies(conn):
    source = channel_request(conn, "Acknowledged\nWhere is the status?")
    handoff(conn, source, subject="Legacy explicit title")
    with conn:
        conn.execute("DROP INDEX idx_message_reply_at")
        conn.execute("DROP INDEX IF EXISTS idx_handoff_ack")  # the old schema had no such index
        conn.execute("ALTER TABLE message DROP COLUMN state_ack_at")
        conn.execute("ALTER TABLE task DROP COLUMN manual_state_at")
        conn.execute("ALTER TABLE task DROP COLUMN title_origin")
        conn.execute("PRAGMA user_version = 1")

    with store.connect() as migrated:
        plan = migrated.execute(
            "EXPLAIN QUERY PLAN SELECT body FROM message WHERE kind = 'reply' AND reply_to = ? AND sender = ? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1", ("thread", WORK),
        ).fetchall()
        assert any("SEARCH message USING INDEX idx_message_reply_at" in row[-1] for row in plan)
        assert all("TEMP B-TREE" not in row[-1] for row in plan)
        handoff(migrated, source, subject=None)
        assert tasks.board(migrated, NOW)[0][0].task.title == "Legacy explicit title"


def test_a_finished_task_says_that_its_pull_request_is_still_open(conn):
    """목록은 '완료', 보드는 '검토·머지 대기' 라 어느 쪽이 맞는지 몰랐음."""
    task_id = handoff(conn, channel_request(conn)) and only(conn).id
    with conn:
        conn.execute("UPDATE task SET state = 'done', created_at = ?, done_at = ? WHERE id = ?", (NOW - 900, NOW - 600, task_id))
        conn.execute("INSERT INTO session_pr (session_id, url, created_at) VALUES (?, 'u18', ?)", (WORK, NOW - 700))
        conn.execute("INSERT INTO pull_request (url, repo, number, head, base, state, work_unit_id, first_seen_at, updated_at) "
                     "VALUES ('u18', 'o/r', 18, 'h', 'main', 'OPEN', 'w', ?, ?)", (NOW - 700, NOW - 620))

    def line():
        row = next(r for r in tasks.board(conn, NOW)[1] if r.task.id == task_id)
        return row.shown_state, tasks.quiet_label(row, NOW)

    assert line() == ("done", "PR #18 검토·머지 대기")
    with conn:  # 같은 때 다른 일도 했으면 어느 일의 PR 인지 모름
        other = tasks.add(conn, "다른 일", NOW - 800, owner=WORK)
    assert line() == ("done", "")
    with conn:
        conn.execute("DELETE FROM task WHERE id = ?", (getattr(other, "id", other),))
        conn.execute("UPDATE pull_request SET state = 'MERGED'")
    assert line() == ("done", "")
