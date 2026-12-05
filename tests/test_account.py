"""Claude 계정 문제 감지 (docs/spec/account-v1.md)."""
import json
import os
from datetime import datetime, timezone

import pytest

from stoner import account, hook, ingress, mailbox, remote, store, watchdog
from tests.test_ingress import FakeChannel, OWNER, ingest, msg

LOGIN_PAYLOAD = {"hook_event_name": "StopFailure", "error": "authentication_failed",
                 "last_assistant_message": "Login expired · Please run /login"}
FUTURE = "2099-01-01T00:00:00.000Z"


@pytest.fixture
def conn(monkeypatch):
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    c = store.connect()
    with c:
        store.set_setting(c, "telegram_allowed_users", OWNER)
    return c


def session(sid, now=10.0, title=None):
    hook.handle("claude", {"session_id": sid, "hook_event_name": "SessionStart", "cwd": "/tmp"}, now)
    if title:
        c = store.connect()
        with c:
            c.execute("UPDATE agent_session SET title = ? WHERE session_id = ?", (title, sid))


def transcript(tmp_path, sid, lines=()):
    p = tmp_path / f"{sid}.jsonl"
    p.write_text("".join(json.dumps(x) + "\n" for x in lines))
    return str(p)


def append(path, *lines):
    with open(path, "a") as f:
        for x in lines:
            f.write(json.dumps(x) + "\n")


def fail(sid, path, now, **extra):
    return remote.handle_hook("claude", {**LOGIN_PAYLOAD, "session_id": sid, "transcript_path": path, **extra}, now)


class Status:
    """claude auth status 대역."""

    def __init__(self, logged_in=True, expires_at=FUTURE):
        self.value = {"logged_in": logged_in, "expires_at": expires_at}
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return dict(self.value)


def run(conn, now, status=None):
    sent = []
    woke = account.check(conn, now, sent.append, status or Status())
    return sent, woke


def test_stop_failure_records_login_once_for_all_sessions(conn, tmp_path):
    session("s1", title="중계")
    session("s2")
    assert fail("s1", transcript(tmp_path, "s1"), 100.0) is None  # 출력 없음 (fire-and-forget)
    fail("s2", transcript(tmp_path, "s2"), 105.0)
    assert account.blocked(conn) == "login"
    sent, _ = run(conn, 106.0)
    assert len(sent) == 1 and "[로그인 만료]" in sent[0] and "/login" in sent[0] and "중계 (s1)" in sent[0] \
        and "외 1" in sent[0]
    assert run(conn, 109.0)[0] == []  # 세션이 더 멈춰도 다시 알리지 않음
    fail("s3", None, 110.0)
    assert run(conn, 112.0)[0] == []


def test_other_api_errors_are_ignored(conn):
    session("s1")
    for err in ("overloaded", "server_error", "max_output_tokens", "invalid_request", "unknown"):
        remote.handle_hook("claude", {"hook_event_name": "StopFailure", "session_id": "s1", "error": err}, 100.0)
    assert account.blocked(conn) is None
    assert conn.execute("SELECT COUNT(*) FROM account_issue").fetchone()[0] == 0


def test_stop_failure_is_recorded_even_when_remote_answer_is_off(conn):
    with conn:
        store.set_setting(conn, "remote_answer", "off")
    session("s1")
    fail("s1", None, 100.0)
    assert account.blocked(conn) == "login"


def test_usage_limit_alert_carries_the_message(conn):
    session("s1")
    remote.handle_hook("claude", {"hook_event_name": "StopFailure", "session_id": "s1", "error": "rate_limit",
                                  "last_assistant_message": "Your group's usage limit is set to $0"}, 100.0)
    assert account.blocked(conn) == "limit"
    (text,), _ = run(conn, 101.0)
    assert "[사용 한도]" in text and "usage limit is set to $0" in text and "/login" not in text


def test_login_successful_in_transcript_resolves_and_returns_sessions(conn, tmp_path):
    session("s1")
    p = transcript(tmp_path, "s1", [{"type": "assistant", "timestamp": "2026-01-01T00:00:00Z",
                                     "message": {"content": [{"type": "text", "text": "옛 응답"}]}}])
    fail("s1", p, 1000.0)
    append(p, {"type": "assistant", "isApiErrorMessage": True, "error": "authentication_failed",
               "message": {"content": [{"type": "text", "text": "Login expired · Please run /login"}]}})
    run(conn, 1001.0)
    assert run(conn, 1004.0)[0] == []  # 오류 줄만 더해졌으면 그대로
    append(p, {"type": "user", "message": {"content": "<local-command-stdout>Login successful</local-command-stdout>"}})
    sent, woke = run(conn, 1300.0)
    assert sent == ["✅ [로그인 만료] 풀림 (" + account._at(1300.0) + "). 멈춘 동안 5분"]
    assert woke == ["s1"] and account.blocked(conn) is None


def test_normal_assistant_reply_after_failure_resolves(conn, tmp_path):
    session("s1")
    p = transcript(tmp_path, "s1")
    fail("s1", p, 1000.0)
    run(conn, 1001.0)
    append(p, {"type": "assistant", "message": {"content": [{"type": "text", "text": "다시 일함"}]}})
    sent, _ = run(conn, 1010.0)
    assert sent and sent[0].startswith("✅") and account.blocked(conn) is None


def test_relogin_seen_in_auth_status_resolves(conn):
    session("s1")
    fail("s1", None, 1000.0)
    st = Status(expires_at="2026-11-10T13:18:00Z")
    run(conn, 1001.0, st)  # hook 뒤 첫 회차에 바로 status 를 봐서 그때 만료 시각을 남김
    assert st.calls == 1
    assert conn.execute("SELECT expires_at FROM account_issue WHERE kind = 'login'").fetchone()[0] \
        == "2026-11-10T13:18:00Z"
    assert run(conn, 1010.0, st)[0] == [] and st.calls == 1  # 막힌 동안은 30초마다
    st.value["expires_at"] = FUTURE  # /login 으로 만료 시각이 바뀜
    sent, _ = run(conn, 1032.0, st)
    assert st.calls == 2 and sent and sent[0].startswith("✅")


def test_auth_status_detects_expiry_without_any_failure(conn):
    st = Status(expires_at="2000-01-01T00:00:00Z")
    sent, _ = run(conn, 4e9, st)
    assert len(sent) == 1 and "[로그인 만료]" in sent[0] and "claude auth status" in sent[0]
    assert account.blocked(conn) == "login"
    st.value["logged_in"] = False
    assert run(conn, 4e9 + 31, st)[0] == []


def test_auth_status_is_polled_every_interval(conn):
    st = Status()
    run(conn, 1000.0, st)
    run(conn, 1100.0, st)
    assert st.calls == 1
    run(conn, 1300.0, st)
    assert st.calls == 2
    with conn:
        store.set_setting(conn, "account_status_sec", "0")
    run(conn, 9000.0, st)
    assert st.calls == 2


def test_warns_once_before_login_expires_and_clears_after_relogin(conn):
    now = 1_800_000_000.0
    soon = datetime.fromtimestamp(now + 5 * 3600, timezone.utc).isoformat()
    st = Status(expires_at=soon)
    (text,), _ = run(conn, now, st)
    assert text.startswith("⏰") and "5시간 남음" in text
    assert account.blocked(conn) is None  # 미리 알림은 막힌 상태가 아님
    assert run(conn, now + 400, st)[0] == []
    st.value["expires_at"] = FUTURE
    run(conn, now + 800, st)
    assert conn.execute("SELECT COUNT(*) FROM account_issue").fetchone()[0] == 0


def test_messages_while_blocked_get_an_immediate_notice_and_are_kept(conn):
    session("s1")
    fail("s1", None, 100.0)
    ch = FakeChannel()
    (_, r), = ingest(conn, ch, msg(1, "상태 알려줘"))
    assert r.status == "routed" and r.react is None
    assert ch.sent == [("55", f"⚠️ 로그인 만료 상태 — 컴퓨터에서 /login 하면 이 메시지부터 처리 (#{r.message_id})", "55:1")]
    assert conn.execute("SELECT to_value FROM message WHERE id = ?", (r.message_id,)).fetchone()[0] == "dispatcher"


def test_watchdog_pauses_only_claude_sessions_while_blocked(conn, monkeypatch):
    excluded = []
    monkeypatch.setattr(watchdog, "check", lambda c, now, live, exclude, log: excluded.append(exclude) or [])
    session("s1")
    hook.handle("codex", {"session_id": "s2", "hook_event_name": "SessionStart", "cwd": "/tmp"}, 10.0)
    fail("s1", None, 100.0)
    ingress.watch(conn, FakeChannel(), 200.0, log=lambda *_: None)
    with conn:
        conn.execute("DELETE FROM account_issue")
    ingress.watch(conn, FakeChannel(), 201.0, log=lambda *_: None)
    assert excluded == [frozenset({"s1"}), frozenset()]


def test_account_watch_wakes_stopped_sessions_with_pending_messages(conn, tmp_path, monkeypatch):
    woken = []
    monkeypatch.setattr(watchdog, "wake", lambda c, s, ids, alive: woken.append((s.session_id, len(ids))) or ["터미널 입력"])
    session("s1", title="중계")
    session("s2")
    p1, p2 = transcript(tmp_path, "s1"), transcript(tmp_path, "s2")
    fail("s1", p1, 1000.0)
    fail("s2", p2, 1001.0)
    with conn:
        mailbox.send(conn, kind="handoff", sender="x", to_type="session", to_value="s1", body="밀린 일", now=1002.0,
                     priority="wake")
        store.set_setting(conn, "telegram_chat", "55")
    ch = FakeChannel()
    logs = []
    ingress.account_watch(conn, ch, 1003.0, log=logs.append, status=Status())
    append(p1, {"type": "user", "message": {"content": "<local-command-stdout>Login successful</local-command-stdout>"}})
    ingress.account_watch(conn, ch, 1100.0, log=logs.append, status=Status())
    assert woken == [("s1", 1)]  # 밀린 메시지가 없는 s2 는 안 깨움
    texts = [x[1] for x in ch.sent]
    assert texts[0].startswith("⚠️ [로그인 만료]") and texts[1].startswith("✅") \
        and texts[2] == "밀린 메시지가 있는 세션 깨움: 중계 (s1)"


def test_login_in_another_session_resolves(conn, tmp_path, monkeypatch):
    session("s1")
    fail("s1", transcript(tmp_path, "s1"), 1000.0)
    run(conn, 1001.0)
    other = transcript(tmp_path, "s9", [
        {"type": "assistant", "timestamp": "1970-01-01T00:10:00Z", "message": {"content": []}},  # 멈추기 전 응답
        {"type": "assistant", "message": {"content": []}}])  # 시각 없는 줄은 다른 세션에서는 안 봄
    monkeypatch.setattr(account, "transcript_of", lambda sid: other if sid == "s9" else None)
    session("s9", now=1500.0)  # 멈춘 뒤 hook 활동이 있던 세션
    assert run(conn, 1600.0)[0] == []
    append(other, {"type": "assistant", "timestamp": "1970-01-01T00:30:00Z", "message": {"content": []}})
    sent, _ = run(conn, 1640.0)
    assert sent and sent[0].startswith("✅")


def test_unchanged_logged_out_status_does_not_realert_after_sessions_recover(conn, tmp_path, monkeypatch):
    # 데스크톱 앱 세션은 정상인데 CLI 만 로그아웃 → 알림·풀림이 확인 주기마다 반복되던 문제
    st = Status(logged_in=False, expires_at=None)
    sent, _ = run(conn, 1000.0, st)
    assert len(sent) == 1 and "[로그인 만료]" in sent[0]
    other = transcript(tmp_path, "s9", [
        {"type": "assistant", "timestamp": "1970-01-01T00:20:00Z", "message": {"content": []}}])
    monkeypatch.setattr(account, "transcript_of", lambda sid: other if sid == "s9" else None)
    session("s9", now=1100.0)
    sent, _ = run(conn, 1300.0, st)
    assert sent and sent[0].startswith("✅") and account.blocked(conn) is None
    calls = st.calls
    assert run(conn, 1700.0, st)[0] == [] and st.calls == calls + 1  # 같은 결과로는 다시 안 알림
    assert account.blocked(conn) is None
    st.value = {"logged_in": True, "expires_at": FUTURE}  # 다시 로그인
    run(conn, 2100.0, st)
    st.value = {"logged_in": False, "expires_at": None}  # 그 뒤 로그아웃은 새로 알림
    sent, _ = run(conn, 2500.0, st)
    assert len(sent) == 1 and "[로그인 만료]" in sent[0]


def test_dispatcher_alerts_count_from_recovery(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(ingress, "nudge", lambda c, sid, n: "cmux")
    session("disp")
    with conn:
        conn.execute("UPDATE agent_session SET pid = ? WHERE session_id = 'disp'", (os.getpid(),))
        ingress.assign(conn, "disp", 10.0)
        store.set_setting(conn, "telegram_chat", "55")
    p = transcript(tmp_path, "disp")
    fail("disp", p, 100.0)
    ch = FakeChannel()
    ingest(conn, ch, msg(1, "일"), now=110.0)
    state = ingress.ManageState()
    ingress.manage(conn, ch, 2000.0, state, log=lambda *_: None)
    assert state.nudged == set() and state.alerted == set()  # 막힌 동안 재촉·알림 없음
    append(p, {"type": "user", "message": {"content": "<local-command-stdout>Login successful</local-command-stdout>"}})
    run(conn, 2001.0)
    ingress.manage(conn, ch, 2004.0, state, log=lambda *_: None)
    assert state.alerted == set()  # 1890초 된 메시지지만 풀린 지 3초
    ingress.manage(conn, ch, 2001.0 + ingress.SILENT_ALERT_SEC, state, log=lambda *_: None)
    assert len(state.alerted) == 1


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_claude_limit_only_pauses_claude_dispatcher(conn, monkeypatch, agent):
    session("old-claude")
    fail("old-claude", None, 100.0, error="rate_limit")
    hook.handle(agent, {"session_id": "current", "hook_event_name": "SessionStart", "cwd": "/tmp"}, 101.0)
    with conn:
        ingress.assign(conn, "current", 101.0)
    monkeypatch.setattr(ingress, "is_alive", lambda *_: True)
    nudges = []
    monkeypatch.setattr(ingress, "nudge", lambda c, sid, n: nudges.append(sid))
    ch = FakeChannel()

    (_, routed), = ingest(conn, ch, msg(1, "상태 알려줘"), now=102.0)
    ingress.manage(conn, ch, 102.0 + ingress.STALE_SEC, ingress.ManageState(), log=lambda *_: None)
    if agent == "codex":
        assert routed.react == ingress.REACTIONS["submitted"]
        assert remote.live_dispatcher(conn) == "current"
        assert nudges == ["current"]
        assert not any("한도가 풀리면" in body for _, body, _ in ch.sent)
    else:
        assert routed.react is None
        assert remote.live_dispatcher(conn) is None
        assert not nudges
        assert any("한도가 풀리면" in body for _, body, _ in ch.sent)


def test_pending_codex_dispatcher_receives_normal_telegram_reaction(conn):
    session("old-claude")
    fail("old-claude", None, 100.0, error="rate_limit")
    with conn:
        store.reserve_codex_launch(conn, "pending-codex", "/tmp", 101.0)
        ingress.assign(conn, "pending-codex", 101.0, spawned=True)

    (_, routed), = ingest(conn, FakeChannel(), msg(1, "상태 알려줘"), now=102.0)

    assert routed.react == ingress.REACTIONS["submitted"]


def test_direct_linked_codex_session_still_woken_while_claude_blocked(conn, monkeypatch):
    """Claude 한도 동안에도 Telegram 에 직접 연결된 Codex 세션은 깨우기·무응답 알림이 이어짐 (Claude 세션만 멈춤)."""
    from stoner import direct
    session("cl")
    hook.handle("codex", {"session_id": "cx", "hook_event_name": "SessionStart", "cwd": "/tmp"}, 10.0)
    fail("cl", None, 100.0, error="rate_limit")
    monkeypatch.setattr(direct, "alive", lambda c, sid: True)
    with conn:
        direct.link(conn, "telegram", "55", "cx", 100.0)
    (_, routed), = ingest(conn, FakeChannel(), msg(1, "결과 어때?"), now=101.0)
    assert routed.react == ingress.REACTIONS["submitted"]
    with conn:
        mailbox.send(conn, kind="handoff", sender="cx", to_type="session", to_value="cl", body="리뷰", now=101.0)
    woken = []
    monkeypatch.setattr(watchdog, "wake", lambda c, s, n, alive, **_: woken.append(s.session_id) or [])
    ingress.watch(conn, FakeChannel(), 101.0 + watchdog.setting(conn, "watchdog_wake_sec") + 1, log=lambda *_: None)
    assert woken == ["cx"]
