"""#233: 자기 메시지에 답장하면 자기 자신에게 가서 배달 0건으로 사라지던 문제.

- 원 발신자가 답장하는 세션 자신이면 원 메시지의 받는 곳으로 (메일의 '보낸 편지에 답장')
- 그 받는 곳도 자기 자신이면 전송 거절 (CLI·MCP 같은 문구)
- 그래도 자기 자신에게 간 handoff·reply 는 watchdog 이 보낸 세션·dispatcher 에 한 번 알림
"""
import os
import sys
import time

import pytest

from stoner import cli, ingress, mailbox, mcp_server, store, watchdog

DISP = "d" * 8 + "-0000-0000-0000-000000000001"
WORK = "w" * 8 + "-0000-0000-0000-000000000002"
OTHER = "o" * 8 + "-0000-0000-0000-000000000003"
NOW = 1_800_000_000.0


@pytest.fixture
def conn(monkeypatch, tmp_path):
    assert os.environ["STONER_DB"] == str(tmp_path / "isolated.sqlite")  # conftest _isolated_db: 실제 원장을 쓰지 않음
    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setattr(time, "time", lambda: NOW)
    c = store.connect()
    with c:
        for sid in (DISP, WORK, OTHER):
            store.insert_session(c, sid, "claude", "1", "", "/tmp", None, NOW - 1000)
    yield c
    c.close()


def make_dispatcher(conn, sid=DISP):
    with conn:
        conn.execute("INSERT OR REPLACE INTO session_role (role, session_id, assigned_at) VALUES (?, ?, ?)",
                     (ingress.ROLE, sid, NOW - 900))


def sent(conn, **kw) -> str:
    with conn:
        return mailbox.send(conn, now=NOW - 100, **kw)


def run(monkeypatch, capsys, session, *argv) -> tuple[int, str]:
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", session)
    monkeypatch.setattr(sys, "argv", ["stoner", *argv])
    code = 0
    try:
        cli.main()
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 1
        if e.code and not isinstance(e.code, int):
            print(e.code, file=sys.stderr)
    out = capsys.readouterr()
    return code, out.out + out.err


def last_from(conn, sender):
    return conn.execute("SELECT kind, to_type, to_value, reply_to FROM message WHERE sender = ? "
                        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (sender,)).fetchone()


# ---------- reply_target ----------

def test_reply_to_someone_else_still_goes_to_the_original_sender(conn):
    mid = sent(conn, kind="event", sender=OTHER, to_type="session", to_value=WORK, body="hi")
    assert mailbox.reply_target(conn, mid, WORK)[:2] == ("session", OTHER)


def test_reply_to_own_message_goes_to_its_recipient(conn):
    mid = sent(conn, kind="event", sender=WORK, to_type="session", to_value=OTHER, body="plan")
    assert mailbox.reply_target(conn, mid, WORK)[:2] == ("session", OTHER)
    # sender 를 안 주는 옛 호출은 그대로 (원 발신자)
    assert mailbox.reply_target(conn, mid)[:2] == ("session", WORK)


def test_reply_to_own_message_keeps_a_non_session_recipient(conn):
    mid = sent(conn, kind="event", sender=WORK, to_type="ticket", to_value="ABC-1", body="note")
    assert mailbox.reply_target(conn, mid, WORK)[:2] == ("ticket", "ABC-1")
    mid = sent(conn, kind="event", sender=WORK, to_type="broadcast", to_value=None, body="all")
    assert mailbox.reply_target(conn, mid, WORK)[:2] == ("broadcast", None)


def test_reply_to_own_message_sent_to_self_is_refused(conn):
    mid = sent(conn, kind="event", sender=WORK, to_type="session", to_value=WORK, body="note to self")
    with pytest.raises(ValueError, match=f"#{mid} is your own message"):
        mailbox.reply_target(conn, mid, WORK)


# ---------- CLI · MCP ----------

def test_cli_reply_to_own_plan_reaches_the_dispatcher(conn, monkeypatch, capsys):
    """이슈 재현: 계획을 dispatcher 에 event 로 공유한 뒤 그 메시지에 --reply 로 질문."""
    make_dispatcher(conn)
    plan = sent(conn, kind="event", sender=WORK, to_type="role", to_value=ingress.ROLE, body="plan")
    code, out = run(monkeypatch, capsys, WORK, "send", "--reply", plan, "[question] which repo?")
    assert code == 0, out
    assert last_from(conn, WORK) == ("reply", "session", DISP, plan)
    assert [m.reply_to for m in mailbox.pending_for(conn, DISP, NOW)] == [None, plan]  # 계획 + 질문 둘 다 받음
    assert mailbox.pending_for(conn, WORK, NOW) == []


def test_cli_reply_to_own_self_note_fails_loudly(conn, monkeypatch, capsys):
    mid = sent(conn, kind="event", sender=WORK, to_type="session", to_value=WORK, body="note to self")
    code, out = run(monkeypatch, capsys, WORK, "send", "--reply", mid, "question")
    assert code != 0 and "reply would reach no one" in out, out
    assert conn.execute("SELECT COUNT(*) FROM message WHERE reply_to = ?", (mid,)).fetchone()[0] == 0


def test_mcp_reply_to_own_message(conn):
    mid = sent(conn, kind="event", sender=WORK, to_type="session", to_value=OTHER, body="plan")
    mcp_server.call("send", {"reply_to": mid, "body": "question", "session": WORK})
    assert last_from(conn, WORK) == ("reply", "session", OTHER, mid)
    self_note = sent(conn, kind="event", sender=WORK, to_type="session", to_value=WORK, body="note")
    with pytest.raises(ValueError, match="reply would reach no one"):
        mcp_server.call("send", {"reply_to": self_note, "body": "question", "session": WORK})


# ---------- watchdog ----------

def self_reply(conn, kind="reply") -> str:
    """옛 버전이 남긴 것처럼 자기 자신에게 간 메시지를 직접 만듦."""
    return sent(conn, kind=kind, sender=WORK, to_type="session", to_value=WORK, body="[question] which repo?")


def notices_to(conn, sid):
    return [m for m in mailbox.pending_for(conn, sid, NOW) if m.sender == "stoner"]


def test_watchdog_tells_sender_and_dispatcher_once(conn):
    make_dispatcher(conn)
    mid = self_reply(conn)
    assert watchdog._self_addressed(conn, NOW) == []  # dispatcher 에 보냈으니 채널 알림은 없음
    for sid in (WORK, DISP):
        got = notices_to(conn, sid)
        assert len(got) == 1 and f"#{mid}" in got[0].body and "reaches no one" in got[0].body
        assert got[0].reply_to == mid
    assert watchdog._self_addressed(conn, NOW + 60) == []  # 한 번만
    assert len(notices_to(conn, DISP)) == 1


def test_watchdog_alerts_channel_without_dispatcher(conn):
    mid = sent(conn, kind="handoff", sender=WORK, to_type="session", to_value=WORK, body="do it")
    alerts = watchdog._self_addressed(conn, NOW)
    assert [a.message_id for a in alerts] == [mid] and "reaches no one" in alerts[0].text
    assert len(notices_to(conn, WORK)) == 1


def test_watchdog_alerts_channel_when_dispatcher_sent_to_itself(conn):
    make_dispatcher(conn)
    mid = sent(conn, kind="reply", sender=DISP, to_type="session", to_value=DISP, body="q")
    assert [a.message_id for a in watchdog._self_addressed(conn, NOW)] == [mid]


def test_watchdog_ignores_plain_events_and_other_recipients(conn):
    make_dispatcher(conn)
    sent(conn, kind="event", sender=WORK, to_type="session", to_value=WORK, body="note to self")
    sent(conn, kind="reply", sender=WORK, to_type="session", to_value=OTHER, body="answer")
    assert watchdog._self_addressed(conn, NOW) == []
    assert notices_to(conn, DISP) == [] and notices_to(conn, WORK) == []


def test_watchdog_check_includes_self_addressed(conn, monkeypatch):
    from stoner import agents
    mid = self_reply(conn)
    alerts = watchdog.check(conn, NOW, live=agents.LiveSessions({}, set()))
    assert mid in [a.message_id for a in alerts]


# ---------- 리뷰 후속: role 주소·앞부분 ID·이어진 dispatcher·native ----------

def test_reply_to_own_message_sent_to_own_role_is_refused(conn):
    """role:dispatcher 담당이 없을 때 보내 role 로 남은 메시지: 지금 그 담당이 자기 자신이면 자기에게 간 것."""
    mid = sent(conn, kind="event", sender=DISP, to_type="role", to_value=ingress.ROLE, body="note")
    assert conn.execute("SELECT to_type FROM message WHERE id = ?", (mid,)).fetchone() == ("role",)
    assert mailbox.reply_target(conn, mid, DISP)[:2] == ("role", ingress.ROLE)  # 담당이 없으면 role 로 그대로
    make_dispatcher(conn)
    with pytest.raises(ValueError, match="reply would reach no one"):
        mailbox.reply_target(conn, mid, DISP)
    with pytest.raises(ValueError, match="reply would reach no one"):  # 앞부분 ID 로 불러도 같은 세션
        mailbox.reply_target(conn, mid, DISP[:8])


def raw_message(conn, sender, to_type, to_value, kind="reply") -> str:
    """mailbox.send 를 거치지 않은 기록 (옛 버전·다른 경로): 앞부분 ID·role 주소가 그대로 남음."""
    mid = f"raw{conn.execute('SELECT COUNT(*) FROM message').fetchone()[0]:05d}"
    with conn:
        conn.execute("INSERT INTO message (id, kind, sender, to_type, to_value, body, refs, priority, state, created_at, "
                     "expires_at) VALUES (?, ?, ?, ?, ?, 'q', '[]', 'normal', 'open', ?, ?)",
                     (mid, kind, sender, to_type, to_value, NOW - 100, NOW + 86400))
    return mid


def test_watchdog_catches_prefix_and_role_self_addresses(conn):
    make_dispatcher(conn)
    by_prefix = raw_message(conn, WORK, "session", WORK[:8])
    by_role = raw_message(conn, DISP, "role", ingress.ROLE)
    other = raw_message(conn, WORK, "session", OTHER[:8])
    alerts = watchdog._self_addressed(conn, NOW)
    assert [a.message_id for a in alerts] == [by_role]  # dispatcher 자신 → 채널
    assert [m.reply_to for m in notices_to(conn, DISP)] == [by_prefix, by_role]  # dispatcher 몫 + 보낸 세션 몫
    assert other not in [m.reply_to for m in notices_to(conn, WORK)]


def test_watchdog_notifies_continued_dispatcher_once(conn):
    """role 에 옛 dispatcher ID 가 남아 있고 지금은 이어진 세션: 보낸 쪽이 그 이어진 세션이면 dispatcher 알림 아님."""
    new_disp = "n" * 8 + "-0000-0000-0000-000000000009"
    with conn:
        store.insert_session(conn, new_disp, "claude", "1", "", "/tmp", None, NOW - 500)
        conn.execute("UPDATE agent_session SET continued_in = ? WHERE session_id = ?", (new_disp, DISP))
    make_dispatcher(conn, DISP)
    mid = raw_message(conn, new_disp, "session", new_disp)
    alerts = watchdog._self_addressed(conn, NOW)
    assert [a.message_id for a in alerts] == [mid]
    assert len(notices_to(conn, new_disp)) == 1  # 보낸 세션 알림 한 건 (dispatcher 몫으로 또 가지 않음)

    mid2 = raw_message(conn, WORK, "session", WORK)
    assert watchdog._self_addressed(conn, NOW + 1) == []
    assert [m.reply_to for m in notices_to(conn, new_disp)][-1] == mid2  # 이어진 dispatcher 로 감
    assert conn.execute("SELECT COUNT(*) FROM message WHERE reply_to = ? AND to_value = ?", (mid2, DISP)).fetchone()[0] == 0


def test_native_mcp_reply_to_own_message_goes_to_its_recipient(conn, native_dir, tmp_path):
    from tests.test_assignment_fencing_cli import native_mcp
    mid = sent(conn, kind="event", sender=WORK, to_type="session", to_value=OTHER, body="plan")
    native_mcp(native_dir, tmp_path, ("send", {"reply_to": mid, "body": "question", "session": WORK}))
    assert conn.execute("SELECT kind, to_type, to_value FROM message WHERE reply_to = ? AND sender = ?",
                        (mid, WORK)).fetchone() == ("reply", "session", OTHER)


def test_cli_reply_to_top_is_local_even_with_dispatcher(conn, monkeypatch, capsys):
    from stoner import top_message

    make_dispatcher(conn)
    with conn:
        mid, _ = top_message.send(conn, WORK, "Is this ready?", NOW)
        mailbox.mark_delivered(conn, [mid], WORK, "hook-inject", NOW)
    monkeypatch.setattr(cli, "_push", lambda *_: pytest.fail("no wake on a reply to Top"))
    code, result = run(monkeypatch, capsys, WORK, "send", "--reply", mid, "Ready")
    assert code == 0, result
    assert last_from(conn, WORK) == ("reply", "top", mid, mid)
    assert not mailbox.pending_for(conn, DISP, NOW)
    assert not mailbox.pending_for(conn, WORK, NOW)
    for sid, args in ((OTHER, ["--reply", mid]), (WORK, ["--to", "top:"+mid])):
        code, _ = run(monkeypatch, capsys, sid, "send", *args, "wrong")
        assert code and not conn.execute("SELECT 1 FROM message WHERE body='wrong'").fetchone()


@pytest.mark.parametrize("case", ["wrong sender", "wrong delivery", "expired", "protected", "receipt mismatch", "ended"])
def test_top_rechecks_delivery_and_guard_before_accepting_any_reply(conn, case):
    from stoner import top_message

    with conn:
        mid, _ = top_message.send(conn, WORK, "Check status", NOW)
        mailbox.mark_delivered(conn, [mid], WORK, "hook-inject", NOW)
    assert mailbox.reply_target(conn, mid, WORK) == ("top", mid, None)
    with conn:
        if case == "wrong delivery":
            conn.execute("UPDATE delivery SET session_id=?", (OTHER,))
        elif case == "protected":
            conn.execute("INSERT INTO message_guard (message_id,peer) VALUES (?,'test')", (mid,))
        elif case == "receipt mismatch":
            conn.execute("UPDATE event_log SET payload='{}' WHERE kind='top_message'")
        elif case == "expired":
            conn.execute("UPDATE message SET expires_at=? WHERE id=?", (NOW, mid))
        elif case == "ended":
            conn.execute("UPDATE agent_session SET ended_at=? WHERE session_id=?", (NOW, WORK))
    with pytest.raises(ValueError):
        with conn:
            mailbox.send(conn, kind="reply", sender=OTHER if case == "wrong sender" else WORK, now=NOW,
                         to_type="top", to_value=mid, reply_to=mid, body="blocked")
    assert not conn.execute("SELECT 1 FROM message WHERE to_type='top'").fetchone()
