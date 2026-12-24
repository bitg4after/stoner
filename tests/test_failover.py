"""디스패처 장애 감시 (failover.py): 이상 감지 → 채널 알림(버튼) → 사용자가 누르면 교체 (grace_sec 를 켜면 유예 뒤 자동 교체)."""
import os

import pytest

from stoner import adapters, failover, hook, ingress, install, mailbox, store, watchdog

T0 = 1_000_000.0
MIN = 60.0


class FakeChannel:
    name = "telegram"

    def __init__(self):
        self.sent: list[str] = []

    def reply(self, thread_ref, text, reply_to_ext, footer=None, files=()):
        self.sent.append(text)
        return "1"


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {})
    screen = {"text": None}
    monkeypatch.setattr(watchdog, "locate_surface", lambda s, **_: "surf" if screen["text"] else None)
    monkeypatch.setattr(watchdog, "screen", lambda s: screen["text"])
    spawned, launches = [], []

    def fake_spawn(template, sid, cwd, prompt=None, **opts):
        if spawned and spawned[-1] == "fail":
            raise OSError("no tmux")
        spawned.append((template, sid, cwd))
        launches.append(opts)  # 기본(Claude)이 아닌 실행 프로필이면 profile

    monkeypatch.setattr(ingress, "spawn", fake_spawn)
    conn = store.connect()
    with conn:
        store.set_setting(conn, "telegram_chat", "55")
        store.set_setting(conn, "dispatcher_command", "preset:tmux")
    return {"conn": conn, "ch": FakeChannel(), "spawned": spawned, "launches": launches, "screen": screen}


@pytest.fixture
def auto(env):
    """자동 교체 켬 (기본은 0 = 알림의 버튼을 눌러야만 교체)."""
    with env["conn"]:
        store.set_setting(env["conn"], "failover_grace_sec", "600")


def session(conn, sid, now=T0, alive=True, agent="claude"):
    hook.handle(agent, {"session_id": sid, "hook_event_name": "SessionStart", "cwd": "/tmp"}, now)
    with conn:
        conn.execute("UPDATE agent_session SET pid = ?, last_seen_at = ? WHERE session_id = ?",
                     (os.getpid() if alive else None, now, sid))
        if not alive:
            conn.execute("UPDATE agent_session SET ended_at = ? WHERE session_id = ?", (now, sid))


def dispatcher(conn, sid="disp", now=T0, alive=True, agent="claude"):
    session(conn, sid, now, alive, agent)
    with conn:
        ingress.assign(conn, sid, now)


def request(conn, now, text="일해 줘"):
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender="external:telegram", to_type="role", to_value="dispatcher",
                           body=text, now=now, priority="wake", external_ok=True)
        role = ingress.get_role(conn)
        if role:
            ingress.readdress(conn, role.session_id, now)
    return mid


def deliver(conn, mid, sid="disp", now=T0):
    with conn:
        mailbox.mark_delivered(conn, [mid], sid, "hook-inject", now)


def run(env, now):
    return failover.check(env["conn"], env["ch"], now, log=lambda *_: None, root="/tmp")


def role_sid(conn):
    return ingress.get_role(conn).session_id


# ---------- (c) 무응답 ----------

@pytest.mark.parametrize("to_type,to_value", [("session", "disp"), ("role", "dispatcher")])
def test_guarded_request_does_not_report_codex_dispatcher_unresponsive(env, to_type, to_value):
    conn = env["conn"]
    dispatcher(conn, agent="codex")
    with conn:
        guarded = mailbox.send(conn, kind="handoff", sender="external:slack", to_type=to_type, to_value=to_value,
                               body="forwarded request", now=T0, external_ok=True)
        conn.execute("INSERT INTO message_guard (message_id, peer) VALUES (?, 'U1')", (guarded,))
    now = T0 + 5 * MIN
    assert run(env, now) == "ok" and not env["ch"].sent
    assert failover.pending_external(conn, "disp", now) == [(guarded, T0)]

    ordinary = request(conn, T0 + 1)
    assert failover.pending_external(conn, "disp", now + 1, deliverable_only=True) == [(ordinary, T0 + 1)]
    with conn:
        ingress.readdress(conn, "disp", now)
    assert [m.id for m in mailbox.pending_for(conn, "disp", now)] == [ordinary]
    assert ingress._undelivered(conn, "disp", now) == [(ordinary, T0 + 1)]
    assert watchdog.undelivered(conn, now) == {"disp": [(ordinary, T0 + 1)]}

    dispatcher(conn, sid="claude-disp", now=now)
    assert [m.id for m in mailbox.pending_for(conn, "claude-disp", now)] == [guarded, ordinary]
    assert failover.pending_external(conn, "claude-disp", now, deliverable_only=True) == [
        (guarded, T0), (ordinary, T0 + 1),
    ]


def test_unacked_request_alerts_then_replaces(env, auto):
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    mid = request(conn, T0)
    deliver(conn, mid)  # 확인 창 대기 중 Stop hook 주입으로 '전달됨' 이 돼도 ack 가 없으면 밀린 것
    assert run(env, T0 + 4 * MIN) == "ok" and ch.sent == []
    assert run(env, T0 + 5 * MIN) == "alert"
    assert "디스패처 이상" in ch.sent[0] and "응답 없음" in ch.sent[0] and f"#{mid}" in ch.sent[0]
    assert "10분 뒤" in ch.sent[0]
    assert run(env, T0 + 6 * MIN) == "wait" and len(ch.sent) == 1  # 같은 사건은 한 번
    assert run(env, T0 + 15 * MIN) == "replaced"
    new = role_sid(conn)
    assert new != "disp" and env["spawned"] == [(ingress.DISPATCHER_TEMPLATES["tmux"], new, "/tmp")]
    assert "교체함" in ch.sent[-1] and f"#{mid}" in ch.sent[-1]
    # 밀린 요청은 새 디스패처 주소로, 새 세션에는 아직 전달 안 됨 → 다음 hook 에서 받음
    assert conn.execute("SELECT to_type, to_value FROM message WHERE id = ?", (mid,)).fetchone() == ("session", new)
    assert [m.id for m in mailbox.pending_for(conn, "disp", T0 + 15 * MIN)] != [mid]
    # 옛 세션: 끄지 않고, 깨우지 않는 알림 한 건
    note = conn.execute("SELECT priority, body FROM message WHERE to_value = 'disp' AND sender = 'stoner'").fetchone()
    assert note[0] == "normal" and new in note[1] and f"#{mid}" in note[1]
    assert conn.execute("SELECT ended_at FROM agent_session WHERE session_id = 'disp'").fetchone()[0] is None
    assert conn.execute("SELECT 1 FROM spawned_session WHERE session_id = ?", (new,)).fetchone()


def test_hook_review_holds_auto_failover_and_shows_in_status(env, auto, monkeypatch):
    conn = env["conn"]
    sid = "launch"
    with conn:
        store.set_setting(conn, "dispatcher_command", "preset:cmux")
        store.reserve_codex_launch(conn, sid, "/tmp", T0)
        ingress.assign(conn, sid, T0, spawned=True)
    request(conn, T0)
    monkeypatch.setattr(ingress, "_codex_hook_review_visible", lambda launch_id: launch_id == sid)
    assert failover.check(conn, None, T0 + 5 * MIN, log=lambda *_: None) == "wait"
    assert not env["ch"].sent
    assert run(env, T0 + 5 * MIN) == "wait"
    assert "Hooks need review" in env["ch"].sent[0]
    # listen and standalone watchdog share the same hold and notice.
    ingress.manage(conn, env["ch"], T0 + 5 * MIN + 1, ingress.ManageState(), log=lambda *_: None)
    assert run(env, T0 + 20 * MIN) == "wait"
    assert len(env["ch"].sent) == 1
    assert "Hooks need review" in failover.status_text(conn, T0 + 20 * MIN)
    assert role_sid(conn) == sid and not env["spawned"]


def test_unseen_delivery_is_rewoken_and_replacement_cancelled_on_ack(env, auto):
    """11-23 사례: 턴 끝(마지막 활동과 같은 때)에 '전달됨' 이 됐지만 세션은 못 본 채 쉼 → 교체 대신 먼저 다시 깨움.
    유예 안에 ack 하면 교체하지 않음."""
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    mid = request(conn, T0)
    deliver(conn, mid, now=T0)  # last_seen_at == T0 == 전달 시각 → 그 뒤 활동 없음
    assert run(env, T0 + 5 * MIN) == "alert"
    assert "다시 깨워" in ch.sent[0] and f"#{mid}" in ch.sent[0]
    # 전달 기록이 지워져 깨우기 대기자가 다시 가져감
    assert mid in [m.id for m in mailbox.pending_for(conn, "disp", T0 + 5 * MIN)]
    with conn:  # 대기자가 깨워 전달 (대기자 자체는 test_adapters 가 확인)
        mailbox.mark_delivered(conn, [mid], "disp", "claude-rewake", T0 + 5 * MIN)
    hook.handle("claude", {"session_id": "disp", "hook_event_name": "UserPromptSubmit", "cwd": "/tmp"}, T0 + 6 * MIN)
    with conn:
        mailbox.ack(conn, mid, "disp", T0 + 6 * MIN, "accepted")
    assert run(env, T0 + 7 * MIN) == "ok"
    assert "정상으로 돌아옴" in ch.sent[-1]
    assert run(env, T0 + 20 * MIN) == "ok" and env["spawned"] == [] and role_sid(conn) == "disp"


def test_seen_delivery_is_not_rewoken(env, auto):
    """전달 뒤에 활동이 있었으면(PostToolUse 주입을 보고도 처리 안 함) 다시 보내지 않고 원래대로 교체 흐름."""
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    mid = request(conn, T0)
    deliver(conn, mid, now=T0)
    with conn:
        conn.execute("UPDATE agent_session SET last_seen_at = ? WHERE session_id = 'disp'", (T0 + MIN,))
    assert run(env, T0 + 6 * MIN) == "alert" and "다시 깨워" not in ch.sent[0]
    assert conn.execute("SELECT 1 FROM delivery WHERE message_id = ? AND session_id = 'disp'", (mid,)).fetchone()
    assert run(env, T0 + 16 * MIN) == "replaced"


def test_rewake_only_for_unresponsive_not_prompt(env):
    """확인 창에 멈춘 경우는 다시 깨워도 못 받음 → 전달 기록을 건드리지 않음."""
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    env["screen"]["text"] = "Do you want to proceed?\n❯ 1. Yes\n  2. No"
    mid = request(conn, T0)
    deliver(conn, mid, now=T0)
    assert run(env, T0 + 5 * MIN) == "alert" and "확인 창" in ch.sent[0] and "다시 깨워" not in ch.sent[0]
    assert conn.execute("SELECT 1 FROM delivery WHERE message_id = ? AND session_id = 'disp'", (mid,)).fetchone()


def test_acked_or_answered_request_is_not_stuck(env):
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    a, b = request(conn, T0), request(conn, T0)
    deliver(conn, a)
    deliver(conn, b)
    with conn:
        mailbox.ack(conn, a, "disp", T0 + MIN, "accepted")
        mailbox.send(conn, kind="reply", sender="disp", to_type="session", to_value="x", body="ok", now=T0 + MIN,
                     reply_to=b)
    assert run(env, T0 + 20 * MIN) == "ok" and ch.sent == []


def test_recovery_is_announced_once(env):
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    mid = request(conn, T0)
    assert run(env, T0 + 5 * MIN) == "alert"
    deliver(conn, mid, now=T0 + 6 * MIN)
    with conn:
        mailbox.ack(conn, mid, "disp", T0 + 6 * MIN, "accepted")
    assert run(env, T0 + 7 * MIN) == "ok" and "정상으로 돌아옴" in ch.sent[-1]
    assert run(env, T0 + 8 * MIN) == "ok" and len(ch.sent) == 2


def test_realert_after_interval(env):
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)  # 기본(grace_sec 0): 자동 교체 없음 → 알림만
    request(conn, T0)
    assert run(env, T0 + 5 * MIN) == "alert" and "자동 교체 안 함" in ch.sent[0] and "/dispatcher new" in ch.sent[0]
    assert run(env, T0 + 30 * MIN) == "wait"
    assert run(env, T0 + 66 * MIN) == "alert" and "계속" in ch.sent[-1] and len(ch.sent) == 2
    assert env["spawned"] == []


# ---------- (b) 프로세스 ----------

def test_dead_dispatcher_with_stuck_request(env, auto):
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn, alive=False)
    mid = request(conn, T0)
    assert run(env, T0 + 5 * MIN) == "alert" and "종료됨" in ch.sent[0]
    assert run(env, T0 + 15 * MIN) == "replaced"
    new = role_sid(conn)
    assert conn.execute("SELECT to_value FROM message WHERE id = ?", (mid,)).fetchone()[0] == new
    # 죽은 옛 세션은 늦게 살아나면 '역할 없음' 을 받게 표시 (ingress._check_orphans)
    assert conn.execute("SELECT replaced_at FROM spawned_session WHERE session_id = ?", (new,)).fetchone()[0] is None


def test_no_dispatcher_at_all(env, auto):
    conn, ch = env["conn"], env["ch"]
    request(conn, T0)
    assert run(env, T0 + 5 * MIN) == "alert" and "디스패처 세션 없음" in ch.sent[0]
    assert run(env, T0 + 15 * MIN) == "replaced" and ingress.get_role(conn) is not None


def test_dead_dispatcher_without_requests_is_fine(env):
    dispatcher(env["conn"], alive=False)
    assert run(env, T0 + 60 * MIN) == "ok" and env["ch"].sent == []


# ---------- (a) 확인 창 ----------

def ask(conn, sid, now, state="sent"):
    with conn:
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at) "
                     "VALUES (?, ?, 'permission', 'Write', 'x', ?, ?)", (f"tok{now}", sid, state, now))


def test_open_prompt_alerts_without_messages(env, auto):
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    ask(conn, "disp", T0 + MIN)
    assert run(env, T0 + 5 * MIN) == "ok"
    assert run(env, T0 + 6 * MIN) == "alert" and "확인 창 대기" in ch.sent[0] and "Write" in ch.sent[0]
    assert run(env, T0 + 16 * MIN) == "replaced"


def test_prompt_closed_after_hook_activity(env):
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    ask(conn, "disp", T0 + MIN, state="recorded")
    with conn:  # 컴퓨터에서 허용 → 도구가 돌아 PostToolUse 기록
        store.touch_session(conn, "disp", T0 + 2 * MIN)
    assert run(env, T0 + 20 * MIN) == "ok" and ch.sent == []


def test_prompt_seen_on_terminal_screen(env):
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    env["screen"]["text"] = "Write(/x)\nDo you want to create x?\n❯ 1. Yes"
    assert run(env, T0 + 6 * MIN) == "alert" and "터미널 화면" in ch.sent[0]


def test_prompt_open_while_parallel_tool_bumps_activity(env):
    """12-10: 창이 열린 동안 병렬 도구의 PostToolUse 가 활동 시각을 올려도 그 창의 대기가 안 풀렸으면 '확인 창 대기'."""
    conn = env["conn"]
    dispatcher(conn)
    risky_ask(conn, "disp", T0 + MIN)
    with conn:
        conn.execute("INSERT INTO session_wait (session_id, since, reason) VALUES ('disp', ?, 'permission')", (T0 + MIN,))
        store.touch_session(conn, "disp", T0 + 2 * MIN)
    s = watchdog.load_session(conn, "disp")
    assert failover.open_dialog(conn, s, T0 + 10 * MIN) == (T0 + MIN, "Bash", False)  # 알림만, 버튼 없는 교체 근거 아님
    with conn:  # 대기가 풀림 (그 도구 실행) → 활동 시각 기준으로 돌아감
        conn.execute("UPDATE session_wait SET cleared_at = ? WHERE session_id = 'disp'", (T0 + 3 * MIN,))
    assert failover.open_dialog(conn, s, T0 + 10 * MIN) is None


def test_wait_open_prompt_alerts_but_never_replaces_without_button(env):
    """허용 뒤 도구가 오래 돌아도 대기는 PostToolUse 전까지 열림 → '확인 창' 알림은 하되 버튼 없는 교체는 안 함."""
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    risky_ask(conn, "disp", T0 + MIN)
    with conn:
        conn.execute("INSERT INTO session_wait (session_id, since, reason) VALUES ('disp', ?, 'permission')", (T0 + MIN,))
        store.touch_session(conn, "disp", T0 + 2 * MIN)
    assert run(env, T0 + 7 * MIN) == "alert" and "확인 창" in ch.sent[0]
    assert run(env, T0 + 30 * MIN) != "replaced" and env["spawned"] == []


def test_auto_deny_sees_new_format_prompt(env):
    from stoner import remote
    row = {"tool_name": "Bash", "summary": "gh api repos/x"}
    screen = "Bash(gh api repos/x)\nctrl+x y this session · ctrl+x o once · ctrl+x d deny"
    assert not remote._shows(row, screen) and remote._shows(row, screen, any_format=True)


def test_stale_older_wait_is_not_evidence_for_a_new_prompt_record(env):
    conn = env["conn"]
    dispatcher(conn)
    risky_ask(conn, "disp", T0 + 5 * MIN)
    with conn:  # 정리 hook 이 빠져 남은 훨씬 오래된 대기
        conn.execute("INSERT INTO session_wait (session_id, since, reason) VALUES ('disp', ?, 'permission')", (T0,))
        store.touch_session(conn, "disp", T0 + 6 * MIN)
    assert failover.open_dialog(conn, watchdog.load_session(conn, "disp"), T0 + 10 * MIN) is None


def test_new_claude_prompt_footer_seen_on_screen(env):
    """새 Claude 권한 창은 '하고 싶나요' 문구 없이 맨 아래 단축키 줄만 보임."""
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    env["screen"]["text"] = "Bash(gh api repos/x)\n\nctrl+x y this session · ctrl+x o once · ctrl+x d deny\n"
    assert run(env, T0 + 6 * MIN) == "alert" and "터미널 화면" in ch.sent[0]


def risky_ask(conn, sid, now, answered_at=None):
    """위험 작업 확인 창: 채널에는 버튼 없이 알리고 바로 state 'done' (remote.post). 답이 없으면 창은 열려 있음."""
    with conn:
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, danger, state, created_at, "
                     "answered_at) VALUES (?, ?, 'permission', 'Bash', 'gh api repos/x', 'push', 'done', ?, ?)",
                     (f"risky{now}", sid, now, answered_at))


def test_risky_prompt_posted_without_buttons_is_still_open(env):
    """12-10: 디스패처의 gh api 확인 창이 위험 작업이라 'done' 이 돼 확인 창으로 안 잡히고 '응답 없음' 으로 1시간 뒤에야 교체됨."""
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    risky_ask(conn, "disp", T0 + MIN)
    assert run(env, T0 + 6 * MIN) == "alert" and "확인 창 대기" in ch.sent[0] and "Bash" in ch.sent[0]


def test_answered_risky_prompt_is_closed(env):
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    risky_ask(conn, "disp", T0 + MIN, answered_at=T0 + 2 * MIN)
    assert run(env, T0 + 20 * MIN) == "ok" and ch.sent == []


def test_stuck_prompt_replaces_without_a_button(env):
    """기본(grace 0)이어도 확인 창 멈춤은 dialog_replace_sec(10분) 뒤 교체 — 버튼을 기다리다 모든 요청이 밀리지 않게."""
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    mid = request(conn, T0 + MIN)
    risky_ask(conn, "disp", T0 + MIN)
    assert run(env, T0 + 6 * MIN) == "alert" and "확인 창이 5분 뒤에도 그대로면 새 디스패처로 교체" in ch.sent[0]
    assert run(env, T0 + 10 * MIN) == "wait" and env["spawned"] == []
    assert run(env, T0 + 11 * MIN) == "replaced" and role_sid(conn) != "disp"
    assert "확인 창 대기" in ch.sent[-1] and f"#{mid}" in ch.sent[-1]


def test_stuck_prompt_replacement_can_be_turned_off(env):
    conn = env["conn"]
    dispatcher(conn)
    risky_ask(conn, "disp", T0)
    with conn:
        store.set_setting(conn, "failover_dialog_replace_sec", "0")
    assert run(env, T0 + 5 * MIN) == "alert" and "자동 교체 안 함" in env["ch"].sent[0]
    assert run(env, T0 + 120 * MIN) == "alert" and env["spawned"] == [] and role_sid(conn) == "disp"


def test_stuck_prompt_after_auto_deny_is_not_replaced(env, monkeypatch):
    """자동 거부가 먼저 돌아 창이 닫히면 교체하지 않음. 거부가 안 되면(화면에서 못 찾음) 교체."""
    from stoner import remote
    conn = env["conn"]
    monkeypatch.setattr(remote, "_deny_on_screen", lambda c, row, shared=False: True)
    dispatcher(conn)
    risky_ask(conn, "disp", T0)
    assert failover.auto_deny(conn, env["ch"], T0 + 10 * MIN, log=lambda *_: None)
    assert run(env, T0 + 10 * MIN) == "ok" and env["spawned"] == []


def test_prompt_seen_only_on_screen_is_never_replaced_without_button(env):
    """화면 문구로만 잡은 창의 '열린 시각' 은 마지막 활동 시각 → 오래 쉬다 처음 보이면 첫 회차에 바로 교체될 수 있었음.
    문구 오탐일 수도 있으므로 알리기만 하고 버튼 없는 교체는 하지 않음."""
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    env["screen"]["text"] = "Bash(rm x)\nDo you want to proceed?\n❯ 1. Yes"
    assert run(env, T0 + 120 * MIN) == "alert" and "터미널 화면" in ch.sent[0]
    assert "자동 교체 안 함" in ch.sent[0] and env["spawned"] == []
    assert run(env, T0 + 300 * MIN) in ("wait", "alert") and env["spawned"] == [] and role_sid(conn) == "disp"


def test_screen_not_yet_refreshed_after_auto_deny_does_not_replace(env, monkeypatch):
    """자동 거부(Esc) 직후 화면이 아직 확인 창 문구를 보여도 같은 회차에 교체하지 않음."""
    from stoner import remote
    conn = env["conn"]
    monkeypatch.setattr(remote, "_deny_on_screen", lambda c, row, shared=False: True)
    dispatcher(conn)
    risky_ask(conn, "disp", T0)
    env["screen"]["text"] = "Bash(gh api repos/x)\nDo you want to proceed?\n❯ 1. Yes"
    assert failover.auto_deny(conn, env["ch"], T0 + 11 * MIN, log=lambda *_: None)
    assert run(env, T0 + 11 * MIN) == "alert" and env["spawned"] == [] and role_sid(conn) == "disp"


# ---------- 교체 안전장치 ----------

def test_cooldown_blocks_second_replacement(env, auto):
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    request(conn, T0)
    run(env, T0 + 5 * MIN)
    assert run(env, T0 + 15 * MIN) == "replaced"
    first = role_sid(conn)
    session(conn, first, T0 + 16 * MIN)  # 새 디스패처가 떴지만 또 멈춤
    request(conn, T0 + 16 * MIN)
    assert run(env, T0 + 21 * MIN) == "alert" and "다음 교체는" in ch.sent[-1]
    assert run(env, T0 + 32 * MIN) == "wait" and role_sid(conn) == first and len(env["spawned"]) == 1
    assert run(env, T0 + 46 * MIN) == "replaced" and role_sid(conn) != first


def test_unapproved_command_is_not_run(env, auto):
    conn, ch = env["conn"], env["ch"]
    store.init_approvals(conn)  # 첫 확인(기존 값 승인)은 이미 지남
    with conn:
        store.set_setting(conn, "dispatcher_command", "evil {claude}")
    dispatcher(conn)
    request(conn, T0)
    assert run(env, T0 + 5 * MIN) == "alert" and "교체 못 함" in ch.sent[0] and "승인 필요" in ch.sent[0]
    assert run(env, T0 + 20 * MIN) == "wait" and env["spawned"] == [] and role_sid(conn) == "disp"


def test_spawn_failure_alerts_and_waits_before_retry(env, auto):
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    mid = request(conn, T0)
    run(env, T0 + 5 * MIN)
    env["spawned"].append("fail")
    assert run(env, T0 + 15 * MIN) == "failed" and "띄우기 실패" in ch.sent[-1]
    # 실패하면 아무것도 바뀌지 않음 (트랜잭션 되돌림)
    assert role_sid(conn) == "disp" and conn.execute("SELECT to_value FROM message WHERE id = ?", (mid,)).fetchone()[0] == "disp"
    assert run(env, T0 + 16 * MIN) == "wait"
    env["spawned"].clear()
    assert run(env, T0 + 21 * MIN) == "replaced"


def test_role_changed_meanwhile_is_left_alone(env, auto, monkeypatch):
    conn = env["conn"]
    dispatcher(conn)
    request(conn, T0)
    run(env, T0 + 5 * MIN)
    real = failover.diagnose

    def stale(*a, **k):  # 판정한 뒤 listen 이 다른 세션에 역할을 맡김
        d = real(*a, **k)
        session(conn, "other", T0 + 15 * MIN)
        with conn:
            ingress.assign(conn, "other", T0 + 15 * MIN)
        return d

    monkeypatch.setattr(failover, "diagnose", stale)
    assert run(env, T0 + 15 * MIN) == "skip" and env["spawned"] == [] and role_sid(conn) == "other"


def test_lease_single_owner(env):
    conn = env["conn"]
    other = store.connect()
    assert failover.acquire(conn, "a", T0)
    assert not failover.acquire(other, "b", T0 + 10)
    assert failover.acquire(conn, "a", T0 + 10)  # 자기 리스는 다시 잡음
    assert failover.acquire(other, "b", T0 + failover.LEASE_SEC + 11)  # 만료되면 넘어감
    failover.release(conn, "a")  # 남의 리스는 못 풂
    assert not failover.acquire(conn, "a", T0 + failover.LEASE_SEC + 12)
    failover.release(other, "b")
    assert failover.acquire(conn, "a", T0 + failover.LEASE_SEC + 13)


def test_run_skips_when_lease_held(env, monkeypatch):
    conn = env["conn"]
    import time
    assert failover.acquire(conn, "someone", time.time())
    called = []
    monkeypatch.setattr(failover, "check", lambda *a, **k: called.append(1))
    logs = []
    assert failover.run("telegram", log=logs.append) == 0 and called == [] and "건너뜀" in logs[0]


def test_blocked_account_is_not_judged(env):
    conn = env["conn"]
    dispatcher(conn)
    request(conn, T0)
    with conn:
        conn.execute("INSERT INTO account_issue (kind, since, last_at) VALUES ('limit', ?, ?)", (T0, T0))
    assert run(env, T0 + 30 * MIN) == "skip" and env["ch"].sent == []


def test_codex_dispatcher_is_still_judged_while_the_claude_account_is_blocked(env):
    """계정 상태(로그인 만료·사용 한도)는 Claude 것 → Codex 디스패처는 그동안에도 판정함."""
    conn = env["conn"]
    dispatcher(conn, "cdx", agent="codex")
    request(conn, T0)
    with conn:
        conn.execute("INSERT INTO account_issue (kind, since, last_at) VALUES ('limit', ?, ?)", (T0, T0))
    assert run(env, T0 + 30 * MIN) == "alert" and "디스패처 이상" in env["ch"].sent[0]


# ---------- 알림 버튼: 사용자가 눌러야 교체 ----------

class ButtonChannel(FakeChannel):
    def __init__(self):
        super().__init__()
        self.posts: list[tuple[str, list]] = []  # (external_id, 버튼 줄)

    def send_buttons(self, thread_ref, text, buttons):
        if self.posts and self.posts[-1] == "fail":
            from stoner.channels import ChannelError
            raise ChannelError("BUTTON_DATA_INVALID")
        ext = f"{thread_ref}:{100 + len(self.posts)}"
        self.sent.append(text)
        self.posts.append((ext, buttons))
        return ext


@pytest.fixture
def benv(env):
    with env["conn"]:
        store.set_setting(env["conn"], "telegram_allowed_users", "42")
    env["ch"] = ButtonChannel()
    return env


def press(conn, post, label, now, uid="42"):
    """알림 글(post)의 버튼 하나를 누름 → listen 의 route 결과."""
    from stoner.channels import Inbound
    ext, rows = post
    data = next(d for row in rows for text, d in row if label in text)
    m = Inbound("telegram", f"cb:{now}", "55", uid, "me", data, ext, False, True, callback_id=f"q{now}")
    with conn:
        return ingress.route(conn, m, now)


def test_default_alert_has_buttons_and_never_replaces_unasked(benv):
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn)
    mid = request(conn, T0)
    assert run(benv, T0 + 5 * MIN) == "alert"
    assert "디스패처 이상" in ch.sent[0] and f"#{mid}" in ch.sent[0] and "자동 교체 안 함" in ch.sent[0]
    ext, rows = ch.posts[0]
    assert [d for _, d in rows[0]] == ["fr:disp", "fw:disp"] and all(len(d.encode()) <= 64 for _, d in rows[0])
    assert conn.execute("SELECT 1 FROM button_post WHERE channel = 'telegram' AND external_id = ?", (ext,)).fetchone()
    # 안 누르면 얼마를 기다려도 교체 없음. 같은 사건은 realert 마다 버튼과 함께 다시 알림
    assert run(benv, T0 + 15 * MIN) == "wait" and run(benv, T0 + 60 * MIN) == "wait"
    assert run(benv, T0 + 66 * MIN) == "alert" and "계속" in ch.sent[-1] and len(ch.posts) == 2
    assert run(benv, T0 + 600 * MIN) == "alert"
    assert benv["spawned"] == [] and role_sid(conn) == "disp"


def test_replace_button_replaces_once(benv):
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn)
    mid = request(conn, T0)
    deliver(conn, mid)
    run(benv, T0 + 5 * MIN)
    r = press(conn, ch.posts[0], "교체", T0 + 6 * MIN)
    new = role_sid(conn)
    assert r.status == "command" and r.message_id is None and new != "disp" and new[:8] in r.callback
    assert benv["spawned"] == [(ingress.DISPATCHER_TEMPLATES["tmux"], new, store.work_root())]
    assert "교체함" in r.edit and "응답 없음" in r.edit and f"#{mid}" in r.edit and "/dispatcher back" in r.edit
    assert ingress.DEFAULT_LAUNCH.report(new) in r.edit and "Claude / opus / medium" in r.edit  # 기동 요청한 엔진·모델
    assert conn.execute("SELECT to_type, to_value FROM message WHERE id = ?", (mid,)).fetchone() == ("session", new)
    note = conn.execute("SELECT priority, body FROM message WHERE to_value = 'disp' AND sender = 'stoner'").fetchone()
    assert note[0] == "normal" and new in note[1]  # 옛 세션: 끄지 않고 깨우지 않는 알림 한 건
    # 한 번 더 눌러도(같은 글·다시 알린 글) 그 알림의 디스패처가 아니라 또 띄우지 않음
    r = press(conn, ch.posts[0], "교체", T0 + 6 * MIN + 1)
    assert "이미 다른 디스패처로 바뀜" in r.callback and role_sid(conn) == new and len(benv["spawned"]) == 1
    assert "되돌림" in failover.command(conn, "back", T0 + 7 * MIN) and role_sid(conn) == "disp"


def test_replace_button_ignores_cooldown(benv):
    """사용자가 누른 교체는 /dispatcher new 처럼 쿨다운을 보지 않음."""
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn)
    request(conn, T0)
    with conn:
        store.set_setting(conn, failover.REPLACED_KEY, repr(T0 + 4 * MIN))
    run(benv, T0 + 5 * MIN)
    press(conn, ch.posts[0], "교체", T0 + 6 * MIN)
    assert role_sid(conn) != "disp"


def test_replace_button_without_dispatcher(benv):
    conn, ch = benv["conn"], benv["ch"]
    mid = request(conn, T0)
    assert run(benv, T0 + 5 * MIN) == "alert" and ch.posts[0][1][0][0][1] == "fr:-"
    r = press(conn, ch.posts[0], "교체", T0 + 6 * MIN)
    new = role_sid(conn)
    assert "교체함" in r.edit and conn.execute("SELECT to_value FROM message WHERE id = ?", (mid,)).fetchone()[0] == new


def test_wait_button_keeps_the_dispatcher(benv):
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn)
    mid = request(conn, T0)
    run(benv, T0 + 5 * MIN)
    r = press(conn, ch.posts[0], "기다림", T0 + 6 * MIN)
    assert r.callback == "그대로 둠" and "그대로 둠" in r.edit and f"#{mid}" in r.edit and "/dispatcher new" in r.edit
    assert benv["spawned"] == [] and role_sid(conn) == "disp"
    assert run(benv, T0 + 30 * MIN) == "wait"
    assert run(benv, T0 + 66 * MIN) == "alert" and len(ch.posts) == 2  # 계속 이상이면 다시 알림 (버튼도 다시)


def test_wait_button_keeps_a_dispatcher_stuck_at_a_prompt(benv):
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn)
    risky_ask(conn, "disp", T0)
    assert run(benv, T0 + 5 * MIN) == "alert"
    press(conn, ch.posts[0], "기다림", T0 + 6 * MIN)
    assert run(benv, T0 + 30 * MIN) == "wait" and benv["spawned"] == [] and role_sid(conn) == "disp"


def test_wait_button_cancels_auto_replacement_for_that_incident(benv, auto):
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn)
    mid = request(conn, T0)
    assert run(benv, T0 + 5 * MIN) == "alert" and "10분 뒤" in ch.sent[0] and ch.posts  # 자동 교체를 켜도 버튼은 닮
    press(conn, ch.posts[0], "기다림", T0 + 6 * MIN)
    assert run(benv, T0 + 15 * MIN) == "wait" and run(benv, T0 + 60 * MIN) == "wait"
    assert run(benv, T0 + 66 * MIN) == "alert" and "자동 교체 안 함" in ch.sent[-1]
    assert benv["spawned"] == [] and role_sid(conn) == "disp"
    # 정상으로 돌아왔다가 다시 생긴 이상은 새 사건 → 자동 교체가 다시 적용됨
    with conn:
        mailbox.ack(conn, mid, "disp", T0 + 67 * MIN, "accepted")
    assert run(benv, T0 + 68 * MIN) == "ok"
    request(conn, T0 + 70 * MIN)
    assert run(benv, T0 + 75 * MIN) == "alert" and "10분 뒤" in ch.sent[-1]
    assert run(benv, T0 + 85 * MIN) == "replaced" and role_sid(conn) != "disp"


def test_auto_alert_replace_button_replaces_right_away(benv, auto):
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn)
    request(conn, T0)
    run(benv, T0 + 5 * MIN)
    press(conn, ch.posts[0], "교체", T0 + 6 * MIN)  # 유예(10분)를 기다리지 않음
    assert role_sid(conn) != "disp" and len(benv["spawned"]) == 1


def test_stale_button_does_not_replace_a_recovered_dispatcher(benv):
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn)
    mid = request(conn, T0)
    run(benv, T0 + 5 * MIN)
    with conn:
        mailbox.ack(conn, mid, "disp", T0 + 6 * MIN, "accepted")
    for label in ("교체", "기다림"):  # 감시기가 '정상' 을 알리기 전이어도 지금 판정으로 봄
        r = press(conn, ch.posts[0], label, T0 + 6 * MIN + len(label))
        assert "이상으로 보지 않음" in r.callback and r.edit == r.callback
    assert benv["spawned"] == [] and role_sid(conn) == "disp"


def test_button_needs_allowed_user_and_a_post_stoner_made(benv):
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn)
    request(conn, T0)
    run(benv, T0 + 5 * MIN)
    ext, rows = ch.posts[0]
    assert press(conn, (ext, rows), "교체", T0 + 6 * MIN, uid="666").status == "rejected"
    r = press(conn, ("55:999", rows), "교체", T0 + 6 * MIN + 1)  # stoner 가 올린 글이 아닌 곳의 같은 버튼 값
    assert "stoner 가 올린 버튼이 아님" in r.callback and r.edit is None
    assert benv["spawned"] == [] and role_sid(conn) == "disp"


def test_replace_button_failure_keeps_the_buttons(benv):
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn)
    mid = request(conn, T0)
    run(benv, T0 + 5 * MIN)
    benv["spawned"].append("fail")
    r = press(conn, ch.posts[0], "교체", T0 + 6 * MIN)
    assert "띄우기 실패" in r.callback and r.edit is None  # 글·버튼 그대로 → 다시 누를 수 있음
    assert role_sid(conn) == "disp" and conn.execute("SELECT to_value FROM message WHERE id = ?", (mid,)).fetchone()[0] == "disp"
    benv["spawned"].clear()
    assert "교체함" in press(conn, ch.posts[0], "교체", T0 + 7 * MIN).edit and role_sid(conn) != "disp"


def test_replace_button_keeps_a_codex_dispatcher_on_codex(benv):
    """Codex 디스패처는 Codex 로 바꿈 (/dispatcher new 와 같음). 새 세션의 예약 ID 는 SessionStart 때 실제 ID 로 바뀜."""
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn, "cdx", agent="codex")
    mid = request(conn, T0)
    deliver(conn, mid, "cdx")
    assert run(benv, T0 + 5 * MIN) == "alert"
    r = press(conn, ch.posts[0], "교체", T0 + 6 * MIN)
    new = role_sid(conn)
    assert new != "cdx" and benv["launches"][-1]["profile"].engine == "codex"
    assert "교체함" in r.edit and "Codex / gpt-6.2-sol / medium" in r.edit
    assert conn.execute("SELECT 1 FROM codex_launch WHERE launch_id = ?", (new,)).fetchone()
    assert conn.execute("SELECT to_value FROM message WHERE id = ?", (mid,)).fetchone()[0] == new


def test_codex_replace_failure_points_to_a_claude_dispatcher(benv):
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn, "cdx", agent="codex")
    request(conn, T0)
    run(benv, T0 + 5 * MIN)
    benv["spawned"].append("fail")
    r = press(conn, ch.posts[0], "교체", T0 + 6 * MIN)
    assert "띄우기 실패" in r.callback and "/dispatcher new claude" in r.callback and r.edit is None
    assert role_sid(conn) == "cdx" and not conn.execute("SELECT 1 FROM codex_launch").fetchone()  # 예약도 되돌림


def test_unusable_command_alert_has_no_buttons(benv):
    conn, ch = benv["conn"], benv["ch"]
    store.init_approvals(conn)
    with conn:
        store.set_setting(conn, "dispatcher_command", "evil {claude}")
    dispatcher(conn)
    request(conn, T0)
    assert run(benv, T0 + 5 * MIN) == "alert" and "교체 못 함" in ch.sent[0] and "승인 필요" in ch.sent[0]
    assert ch.posts == []
    # 알림 뒤에 값이 바뀐 경우: 버튼을 눌러도 승인 안 된 명령은 실행하지 않음
    with conn:
        conn.execute("INSERT INTO button_post (channel, external_id, created_at) VALUES ('telegram', '55:1', ?)", (T0,))
    r = press(conn, ("55:1", failover.alert_buttons("disp")), "교체", T0 + 6 * MIN + 1)
    assert "승인 필요" in r.callback and r.edit is None and benv["spawned"] == [] and role_sid(conn) == "disp"


def test_alert_falls_back_to_text_when_buttons_fail(benv):
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn)
    request(conn, T0)
    ch.posts.append("fail")
    assert run(benv, T0 + 5 * MIN) == "alert" and len(ch.sent) == 1 and "디스패처 이상" in ch.sent[0]


# ---------- 교체 전 통신 확인 (깨워 보고 다시 움직이면 교체 안 함) ----------

@pytest.fixture
def nudged(monkeypatch):
    calls = []
    monkeypatch.setattr(ingress, "nudge", lambda conn, sid, count: calls.append(sid) or "cmux")
    return calls


def moved(conn, sid, at):
    """그 세션에 hook 활동이 있었음 (요청을 처리하지는 않음)."""
    with conn:
        conn.execute("UPDATE agent_session SET last_seen_at = ? WHERE session_id = ?", (at, sid))


def post_reply(conn, ch, r):
    """listen 이 버튼 누름의 답(새 글 + 버튼)을 대화에 올림 (ingress._reply_direct). 올린 글 = ch.posts[-1]."""
    from stoner.channels import Inbound
    m = Inbound("telegram", "cb:reply", "55", "42", "me", "", "55:1", False, True, callback_id="q")
    ingress._reply_direct(ch, [(m, r)], lambda *_: None, conn)
    return ch.posts[-1]


def test_alert_wakes_the_dispatcher_and_replace_asks_again_within_ping_sec(benv, nudged):
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn)
    request(conn, T0)
    assert run(benv, T0 + 5 * MIN) == "alert" and nudged == ["disp"] and "깨워 봄" in ch.sent[0]
    r = press(conn, ch.posts[0], "교체", T0 + 5 * MIN + 10)  # 깨운 지 10초 → 바로 바꾸지 않고 한 번 더 물음 (알림 버튼은 그대로)
    assert r.edit is None and "10초 전에 깨워 봄" in r.reply and [d for _, d in r.buttons[0]] == ["fx:disp", "fw:disp"]
    assert role_sid(conn) == "disp" and benv["spawned"] == []
    r = press(conn, ch.posts[0], "교체", T0 + 5 * MIN + 31)  # ping_sec(30초) 뒤에도 그대로 → 묻지 않고 교체
    assert "교체함" in r.edit and r.reply is None and role_sid(conn) != "disp"


def test_codex_dispatcher_woken_through_its_input_counts_as_woken(benv, monkeypatch):
    """Codex 디스패처는 입력창에 문구를 넣어 깨움 (ingress.nudge → cmux-input): Claude 를 깨웠을 때와 같이 셈."""
    conn, ch = benv["conn"], benv["ch"]
    monkeypatch.setattr(ingress, "nudge", lambda conn, sid, count: "cmux-input")
    dispatcher(conn, "cdx", agent="codex")
    request(conn, T0)
    assert run(benv, T0 + 5 * MIN) == "alert" and "깨워 봄" in ch.sent[0]
    r = press(conn, ch.posts[0], "교체", T0 + 5 * MIN + 10)
    assert r.edit is None and "10초 전에 깨워 봄" in r.reply and role_sid(conn) == "cdx" and benv["spawned"] == []


def test_dispatcher_that_moved_after_the_wake_is_replaced_only_on_replace_anyway(benv, nudged):
    """통신은 되는데 일을 못 하는 디스패처 (깨우면 한 턴 돌고 밀린 요청은 그대로): 막지 않고 한 번 더 물은 뒤 바꿈."""
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn)
    mid = request(conn, T0)
    run(benv, T0 + 5 * MIN)
    moved(conn, "disp", T0 + 5 * MIN + 20)  # 깨운 뒤 다시 움직임. 요청은 아직 처리 전이라 판정은 여전히 '응답 없음'
    r = press(conn, ch.posts[0], "교체", T0 + 6 * MIN)
    assert r.edit is None and "다시 움직임 (마지막 활동 40초 전)" in r.reply and f"#{mid}" in r.reply
    assert "/dispatcher new" in r.reply and role_sid(conn) == "disp" and benv["spawned"] == []
    confirm = post_reply(conn, ch, r)  # listen 이 올린 확인 글의 버튼만 받음
    assert conn.execute("SELECT 1 FROM button_post WHERE external_id = ?", (confirm[0],)).fetchone()
    r = press(conn, confirm, "그래도 교체", T0 + 6 * MIN + 5)
    new = role_sid(conn)
    assert "교체함" in r.edit and new != "disp" and len(benv["spawned"]) == 1
    assert conn.execute("SELECT to_value FROM message WHERE id = ?", (mid,)).fetchone()[0] == new
    assert "이미 다른 디스패처로 바뀜" in press(conn, confirm, "그래도 교체", T0 + 6 * MIN + 6).callback


def test_keep_waiting_on_the_confirm_message(benv, nudged):
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn)
    request(conn, T0)
    run(benv, T0 + 5 * MIN)
    moved(conn, "disp", T0 + 5 * MIN + 20)
    confirm = post_reply(conn, ch, press(conn, ch.posts[0], "교체", T0 + 6 * MIN))
    r = press(conn, confirm, "기다림", T0 + 6 * MIN + 5)
    assert "그대로 둠" in r.edit and role_sid(conn) == "disp" and benv["spawned"] == []
    assert "새 디스패처 띄움" in failover.command(conn, "new", T0 + 7 * MIN)  # 명령은 확인 없이 바꿈


def test_failed_wake_does_not_delay_the_replace_button(benv):
    """깨울 수단이 없었으면(재촉 실패·다시 보낸 요청 없음) 깨웠다고 치지 않음 → [교체] 는 바로 교체."""
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn)
    request(conn, T0)
    assert run(benv, T0 + 5 * MIN) == "alert" and "깨워 봄" not in ch.sent[0]
    r = press(conn, ch.posts[0], "교체", T0 + 5 * MIN + 5)
    assert "교체함" in r.edit and r.reply is None


def test_replace_button_losing_a_race_says_already_changed(benv, monkeypatch):
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn)
    request(conn, T0)
    run(benv, T0 + 5 * MIN)

    def raced(*a, **k):  # 판정한 뒤 자동 교체·다른 누름이 먼저 바꿈
        raise ValueError("role changed")

    monkeypatch.setattr(failover, "replace", raced)
    r = press(conn, ch.posts[0], "교체", T0 + 6 * MIN)
    assert r.callback == "이미 다른 디스패처로 바뀜" and r.edit == r.callback


def test_activity_before_the_wake_does_not_count(benv, nudged):
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn)
    request(conn, T0)
    moved(conn, "disp", T0 + 4 * MIN)
    run(benv, T0 + 5 * MIN)
    assert "교체함" in press(conn, ch.posts[0], "교체", T0 + 6 * MIN).edit


def test_ping_off_replaces_without_checking(benv, nudged):
    conn, ch = benv["conn"], benv["ch"]
    with conn:
        store.set_setting(conn, "failover_ping_sec", "0")
    dispatcher(conn)
    request(conn, T0)
    assert run(benv, T0 + 5 * MIN) == "alert" and nudged == [] and "깨워 봄" not in ch.sent[0]
    moved(conn, "disp", T0 + 5 * MIN + 5)
    assert "교체함" in press(conn, ch.posts[0], "교체", T0 + 5 * MIN + 10).edit


def test_dispatcher_stuck_at_a_prompt_or_dead_is_replaced_without_a_wake(benv, nudged):
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn)
    benv["screen"]["text"] = "Do you want to proceed?\n❯ 1. Yes\n  2. No"  # 확인 창에 멈춘 세션은 깨워도 못 받음
    request(conn, T0)
    assert run(benv, T0 + 5 * MIN) == "alert" and "확인 창" in ch.sent[0] and nudged == []
    assert "교체함" in press(conn, ch.posts[0], "교체", T0 + 5 * MIN + 5).edit
    new = role_sid(conn)
    session(conn, new, T0 + 6 * MIN, alive=False)  # 새 디스패처가 죽음
    benv["screen"]["text"] = None
    request(conn, T0 + 6 * MIN)
    assert run(benv, T0 + 11 * MIN) == "alert" and "종료됨" in ch.sent[-1] and nudged == []
    assert "교체함" in press(conn, ch.posts[-1], "교체", T0 + 11 * MIN + 5).edit


def test_auto_replacement_skips_a_dispatcher_that_moved_after_the_wake(benv, auto, nudged):
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn)
    request(conn, T0)
    assert run(benv, T0 + 5 * MIN) == "alert"
    moved(conn, "disp", T0 + 6 * MIN)
    assert run(benv, T0 + 15 * MIN) == "wait" and role_sid(conn) == "disp"  # 유예(10분)가 지났지만 통신이 됨
    # 다시 알릴 때 또 깨워 봄 → 그 뒤로도 움직임이 없으면 교체
    assert run(benv, T0 + 66 * MIN) == "alert" and "다시 움직임" in ch.sent[-1] and nudged == ["disp", "disp"]
    assert run(benv, T0 + 67 * MIN) == "replaced" and role_sid(conn) != "disp"


# ---------- 맥 절전: 자던 시간은 '응답 없음' 으로 세지 않음 ----------

def tick(env, now):
    """감시기 한 회차 (stoner watchdog 이 1분마다 하는 일 가운데 판정 부분)."""
    failover.mark_run(env["conn"], now)
    return run(env, now)


def test_sleep_gap_is_not_counted_as_unresponsive(env):
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    request(conn, T0)
    assert tick(env, T0 + MIN) == "ok"
    wake = T0 + 600 * MIN  # 10시간 자다 깸: 요청은 10시간째 그대로지만 디스패처도 그동안 못 움직였음
    assert [tick(env, wake + m * MIN) for m in range(5)] == ["skip"] * 5 and ch.sent == []
    assert tick(env, wake + 5 * MIN) == "alert" and "응답 없음" in ch.sent[0]  # 깬 뒤 alert_sec 동안 그대로일 때만


def test_dispatcher_that_answers_after_wake_is_never_reported(env):
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    mid = request(conn, T0)
    tick(env, T0 + MIN)
    wake = T0 + 600 * MIN
    assert tick(env, wake) == "skip"
    with conn:
        mailbox.ack(conn, mid, "disp", wake + MIN, "accepted")
    assert [tick(env, wake + m * MIN) for m in range(1, 8)] == ["skip"] * 4 + ["ok"] * 3 and ch.sent == []


def test_sleep_does_not_announce_recovery_or_use_up_the_grace(env, auto):
    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    request(conn, T0)
    assert [tick(env, T0 + m * MIN) for m in (3, 4, 5, 6)] == ["ok", "ok", "alert", "wait"]
    wake = T0 + 600 * MIN  # 유예(10분)는 한참 지났지만 자던 시간
    assert [tick(env, wake + m * MIN) for m in range(5)] == ["skip"] * 5
    assert len(ch.sent) == 1 and env["spawned"] == []  # '정상으로 돌아옴' 도, 교체도 없음
    assert tick(env, wake + 5 * MIN) == "alert" and "계속" in ch.sent[-1]
    assert [tick(env, wake + m * MIN) for m in range(6, 10)] == ["wait"] * 4 and role_sid(conn) == "disp"
    assert tick(env, wake + 10 * MIN) == "replaced"  # 깬 뒤로 유예를 다시 셈


def test_sleep_gap_check_can_be_turned_off(env):
    conn = env["conn"]
    with conn:
        store.set_setting(conn, "failover_sleep_gap_sec", "0")
    dispatcher(conn)
    request(conn, T0)
    tick(env, T0 + MIN)
    assert tick(env, T0 + 600 * MIN) == "alert"


def test_button_pressed_right_after_wake_says_why_it_does_nothing(benv):
    conn, ch = benv["conn"], benv["ch"]
    dispatcher(conn)
    request(conn, T0)
    assert [tick(benv, T0 + m * MIN) for m in (4, 5)] == ["ok", "alert"]
    wake = T0 + 600 * MIN
    assert tick(benv, wake) == "skip"
    r = press(conn, ch.posts[0], "교체", wake + 2 * MIN)  # 자기 전 알림의 버튼
    assert "자다 깨서 4분 뒤부터" in r.callback and r.edit == r.callback and role_sid(conn) == "disp"


# ---------- 교체된 옛 디스패처 탭 닫기 ----------

IDLE_SCREEN = "❯ \n  ? for shortcuts"


@pytest.fixture
def tabs(env, monkeypatch):
    from stoner import remote
    state = {"screens": {}, "closed": []}
    monkeypatch.setattr(adapters, "terminal_of", lambda pid, sid: adapters.Term("cmux", f"surf-{pid}"))
    monkeypatch.setattr(remote, "_screen", lambda term: state["screens"].get(term.id, IDLE_SCREEN))
    monkeypatch.setattr(remote, "_cmux_close_args", lambda sid, allowed: ["close-surface"])
    monkeypatch.setattr(remote, "close", lambda term, **kwargs: state["closed"].append(term.id) or True)
    return state


def replaced(conn, old="old", spawned=True):
    """옛 디스패처(old, T0 부터 쉼)를 T0+1분에 새 디스패처로 바꾼 상태. 둘 다 살아 있음. (새 세션 ID, 프로세스 목록)"""
    from stoner import agents
    dispatcher(conn, old)
    if spawned:  # stoner 가 디스패처로 띄운 기록
        with conn:
            conn.execute("INSERT INTO spawned_session (session_id, spawned_at) VALUES (?, ?)", (old, T0))
    failover.command(conn, "new", T0 + MIN)
    new = role_sid(conn)
    session(conn, new, T0 + MIN)
    return new, agents.LiveSessions({old: 11, new: 22}, {"claude"})


def test_idle_old_dispatcher_tab_is_closed_after_close_sec(env, tabs):
    conn, ch = env["conn"], env["ch"]
    new, live = replaced(conn)
    with conn:  # 옛 세션 앞으로 왔지만 아직 못 받은 메시지 → 닫기 전에 지금 디스패처로
        mid = mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value="old", body="결과",
                           now=T0 + 2 * MIN, priority="wake")
    assert failover.close_old(conn, ch, T0 + 10 * MIN, live) == [] and tabs["closed"] == []  # 아직 /dispatcher back 할 수 있는 때
    assert failover.close_old(conn, ch, T0 + 11 * MIN, live) == ["old"] and tabs["closed"] == ["surf-11"]
    assert conn.execute("SELECT to_value FROM message WHERE id = ?", (mid,)).fetchone()[0] == new
    assert "옛 디스패처 탭 닫음" in ch.sent[-1] and "claude --resume" in ch.sent[-1] and "old" in ch.sent[-1]
    assert failover.close_old(conn, ch, T0 + 12 * MIN, live) == [] and len(ch.sent) == 1  # 한 번만 (지금 디스패처는 안 닫음)
    # 사용자가 claude --resume 으로 다시 열어(같은 세션 ID) 쓰다가 쉬어도 다시 닫지 않음 — 며칠 뒤에도 (띄운 기록이 남아 있는 동안 내내)
    for days in (1, 3, 6):
        watchdog.prune(conn, T0 + days * 86400)
        assert failover.close_old(conn, ch, T0 + days * 86400, live) == []
    assert tabs["closed"] == ["surf-11"] and len(ch.sent) == 1
    from stoner import tabs as tabs_mod
    assert "이미 한 번 닫은" in tabs_mod.close(conn, "old", T0 + 86400, live)[1]  # stoner close 로도 안 닫음


def test_closed_codex_dispatcher_tab_reopens_with_codex_resume(env, tabs):
    conn, ch = env["conn"], env["ch"]
    from stoner import agents
    dispatcher(conn, "cdx", agent="codex")
    with conn:
        conn.execute("INSERT INTO spawned_session (session_id, spawned_at) VALUES ('cdx', ?)", (T0,))
    assert "새 디스패처 띄움" in failover.command(conn, "new claude", T0 + MIN)
    new = role_sid(conn)
    session(conn, new, T0 + MIN)
    live = agents.LiveSessions({"cdx": 11, new: 22}, {"claude", "codex"})
    tabs["screens"]["surf-11"] = "Working (12s • Esc to interrupt)"  # 작업 중 표시는 대소문자를 가리지 않고 봄
    assert failover.close_old(conn, ch, T0 + 11 * MIN, live) == []
    del tabs["screens"]["surf-11"]
    assert failover.close_old(conn, ch, T0 + 11 * MIN, live) == ["cdx"] and tabs["closed"] == ["surf-11"]
    assert "codex resume cdx" in ch.sent[-1] and "claude --resume" not in ch.sent[-1]


def test_old_dispatcher_tab_is_left_unless_clearly_idle(env, tabs):
    conn, ch = env["conn"], env["ch"]
    new, live = replaced(conn)
    now = T0 + 30 * MIN
    for screen in ("✻ Thinking… (esc to interrupt)", "Do you want to proceed?\n❯ 1. Yes", "  \n"):  # 작업 중 · 확인 창 · 못 읽음
        tabs["screens"]["surf-11"] = screen
        assert failover.close_old(conn, ch, now, live) == []
    del tabs["screens"]["surf-11"]
    moved(conn, "old", now - 5 * MIN)  # 방금까지 움직임
    assert failover.close_old(conn, ch, now, live) == []
    moved(conn, "old", T0)
    request(conn, now - 6 * MIN)  # 지금 디스패처가 이상 → 옛 디스패처를 남겨 둠
    assert run(env, now) == "alert" and failover.close_old(conn, ch, now, live) == []
    assert tabs["closed"] == []


def test_only_dispatchers_stoner_spawned_are_closed(env, tabs):
    conn, ch = env["conn"], env["ch"]
    new, live = replaced(conn, "mine", spawned=False)  # 사용자가 직접 열어 역할을 맡겼던 세션
    assert failover.close_old(conn, ch, T0 + 60 * MIN, live) == [] and tabs["closed"] == []


def test_close_old_needs_a_live_dispatcher_and_can_be_turned_off(env, tabs):
    from stoner import agents
    conn, ch = env["conn"], env["ch"]
    new, live = replaced(conn)
    now = T0 + 60 * MIN
    assert failover.close_old(conn, ch, now, agents.LiveSessions({"old": 11}, {"claude"})) == []  # 지금 디스패처가 죽음
    assert failover.close_old(conn, ch, now, agents.LiveSessions({new: 22}, {"claude"})) == []  # 옛 세션 프로세스 없음
    with conn:
        store.set_setting(conn, "failover_close_sec", "0")
    assert failover.close_old(conn, ch, now, live) == [] and tabs["closed"] == []
    with conn:
        conn.execute("DELETE FROM setting WHERE key = 'failover_close_sec'")
    assert failover.close_old(conn, ch, now, live) == ["old"]


# ---------- 확인 창 자동 거부 ----------

def test_open_prompt_is_auto_denied_after_deny_sec(env, monkeypatch):
    from stoner import remote
    conn, ch = env["conn"], env["ch"]
    pressed = []
    monkeypatch.setattr(remote, "_deny_on_screen", lambda c, row, shared=False: pressed.append(row["token"]) or True)
    dispatcher(conn)
    ask(conn, "disp", T0)
    assert not failover.auto_deny(conn, ch, T0 + 9 * MIN, log=lambda *_: None) and pressed == []
    assert failover.auto_deny(conn, ch, T0 + 10 * MIN, log=lambda *_: None) and len(pressed) == 1
    assert conn.execute("SELECT state, answer FROM remote_ask").fetchone() == ("done", "n")
    assert "자동 거부" in ch.sent[-1] and "Write" in ch.sent[-1]
    told = conn.execute("SELECT priority, body FROM message WHERE to_value = 'disp' AND sender = 'stoner'").fetchone()
    assert told[0] == "wake" and "작업 세션" in told[1]
    assert not failover.auto_deny(conn, ch, T0 + 11 * MIN, log=lambda *_: None)  # 한 번만
    assert run(env, T0 + 11 * MIN) == "ok"  # 창이 닫혀 이상 아님


def test_auto_deny_finds_the_prompt_on_screen_among_parallel_ones(env, monkeypatch):
    """함께 부른 명령 둘: 떠 있는 창은 먼저 부른 것. 다른 하나의 창으로 보고 그만두지 않음."""
    from stoner import adapters, remote
    from tests.test_claude_dialog import SCREENS
    conn, keys = env["conn"], []
    monkeypatch.setattr(remote, "_surface", lambda *a: adapters.Term("cmux", "SURF"))
    monkeypatch.setattr(remote, "_screen", lambda term, lines=40: SCREENS["parallel"])
    monkeypatch.setattr(remote, "_cmux", lambda *a: keys.append(a[-1]) or True)
    dispatcher(conn)
    for i, name in enumerate(("one", "two")):
        remote.handle_hook("claude", {"session_id": "disp", "hook_event_name": "PermissionRequest", "tool_name": "Bash",
                                      "tool_input": {"command": f"touch {name}.txt"}, "cwd": "/lab/proj"}, T0 + i / 10)
    with conn:  # 앞의 셋째 창에 방금 답함 → 이 창은 이제 막 뜸
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at, closed_at) "
                     "VALUES ('z', 'disp', 'permission', 'Bash', 'ls', 'recorded', ?, ?)", (T0 - 1, T0 + 9 * MIN))
    assert not failover.auto_deny(conn, env["ch"], T0 + 11 * MIN, log=lambda *_: None) and keys == []
    assert failover.auto_deny(conn, env["ch"], T0 + 20 * MIN, log=lambda *_: None) and keys == ["escape"]
    assert conn.execute("SELECT command FROM remote_ask WHERE answer = 'n'").fetchall() == [("touch one.txt",)]


def test_auto_deny_does_not_need_to_tell_two_edits_of_one_file_apart(env, monkeypatch):
    """어느 요청의 창인지 몰라도 거부함 (디스패처가 계속 멈추지 않게). 허용은 그 뒤에도 안 됨."""
    from stoner import adapters, remote
    from tests.test_claude_dialog import SCREENS
    conn, keys = env["conn"], []
    monkeypatch.setattr(remote, "_surface", lambda *a: adapters.Term("cmux", "SURF"))
    monkeypatch.setattr(remote, "_screen", lambda term, lines=40: SCREENS["edit"])
    monkeypatch.setattr(remote, "_cmux", lambda *a: keys.append(a[-1]) or True)
    dispatcher(conn)
    for i, old in enumerate("xz"):
        remote.handle_hook("claude", {"session_id": "disp", "hook_event_name": "PermissionRequest", "tool_name": "Edit", "cwd": "/lab/proj",
                                      "tool_input": {"file_path": "/lab/proj/edit.txt", "old_string": old, "new_string": "y"}}, T0 + i / 10)
    assert failover.auto_deny(conn, env["ch"], T0 + 11 * MIN, log=lambda *_: None) and keys == ["escape"]
    left = remote._rows(conn, "answer IS NULL")[0]
    assert not remote._is_open(conn, left, SCREENS["edit"])


def test_auto_deny_does_not_pick_the_request_it_already_denied(env, monkeypatch):
    """가릴 수 없는 위험 명령 짝: 거부한 요청이 '답한 때' 없이 열린 채 남아, 짝의 창이 뜰 때마다 같은 요청을 또 거부했다고 알렸음."""
    from stoner import remote
    pressed = []
    monkeypatch.setattr(remote, "_deny_on_screen", lambda c, row, shared=False: shared and (pressed.append(row["token"]) or True))
    conn = env["conn"]
    dispatcher(conn)
    for token in ("a", "b"):
        with conn:
            conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, command, danger, state, created_at) "
                         "VALUES (?, 'disp', 'permission', 'Bash', 'rm -rf x', 'rm -rf x', '삭제', 'recorded', ?)", (token, T0))
    for minute in (10, 11, 12):
        failover.auto_deny(conn, env["ch"], T0 + minute * MIN, log=lambda *_: None)
    assert sorted(pressed) == ["a", "b"]


def test_auto_deny_still_works_after_listen_expired_the_buttons(env, monkeypatch):
    """listen 이 버튼 만료(state expired)를 감시기보다 먼저 해도 창은 열려 있으므로 자동 거부함."""
    from stoner import remote
    pressed = []
    monkeypatch.setattr(remote, "_deny_on_screen", lambda c, row, shared=False: pressed.append(row["token"]) or True)
    dispatcher(env["conn"])
    ask(env["conn"], "disp", T0, state="expired")
    assert failover.auto_deny(env["conn"], env["ch"], T0 + 10 * MIN, log=lambda *_: None) and len(pressed) == 1


def test_auto_deny_ignores_worker_status_notice_after_dispatcher_role_change(env, monkeypatch):
    from stoner import remote

    conn, ch = env["conn"], env["ch"]
    dispatcher(conn)
    ask(conn, "disp", T0)
    with conn:
        conn.execute("UPDATE remote_ask SET mode = ?", (remote.CODEX_WORKER,))
    monkeypatch.setattr(remote, "_deny_on_screen", lambda *_: pytest.fail("worker notices must never send Esc"))
    assert not failover.auto_deny(conn, ch, T0 + 10 * MIN)


def test_reissued_prompt_keeps_original_open_time(env):
    """버튼을 다시 발급해도 창이 열린 시각은 처음 시각 (교체 판단이 늦어지지 않게)."""
    conn = env["conn"]
    dispatcher(conn)
    with conn:
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at, origin_at) "
                     "VALUES ('new', 'disp', 'permission', 'Write', 'x', 'sent', ?, ?)", (T0 + 12 * MIN, T0))
    s = watchdog.load_session(conn, "disp")
    assert failover.open_dialog(conn, s, T0 + 13 * MIN)[0] == T0


def test_risky_prompt_is_auto_denied(env, monkeypatch):
    from stoner import remote
    pressed = []
    monkeypatch.setattr(remote, "_deny_on_screen", lambda c, row, shared=False: pressed.append(row["token"]) or True)
    dispatcher(env["conn"])
    risky_ask(env["conn"], "disp", T0)
    assert failover.auto_deny(env["conn"], env["ch"], T0 + 10 * MIN, log=lambda *_: None) and len(pressed) == 1
    assert env["conn"].execute("SELECT answer FROM remote_ask").fetchone() == ("n",)


def test_auto_deny_skips_when_prompt_not_on_screen(env, monkeypatch):
    from stoner import remote
    monkeypatch.setattr(remote, "_deny_on_screen", lambda c, row, shared=False: False)
    dispatcher(env["conn"])
    ask(env["conn"], "disp", T0)
    assert not failover.auto_deny(env["conn"], env["ch"], T0 + 20 * MIN, log=lambda *_: None) and env["ch"].sent == []


# ---------- Stop 대기자: 확인 창이 뜨면 내림 ----------

def test_permission_prompt_stops_rewake_waiter(env):
    from stoner import remote
    conn = env["conn"]
    session(conn, "s1")

    def waiter():
        with conn:
            conn.execute("UPDATE agent_session SET waiter_token = 'w', waiter_until = ? WHERE session_id = 's1'",
                         (T0 + 3600,))

    def token():
        return conn.execute("SELECT waiter_token FROM agent_session WHERE session_id = 's1'").fetchone()[0]

    waiter()
    remote.handle_hook("claude", {"session_id": "s1", "hook_event_name": "Notification",
                                  "notification_type": "idle_prompt", "message": "waiting"}, T0)
    assert token() == "w"  # 쉬는 중 알림은 대기자를 그대로 둠
    remote.handle_hook("claude", {"session_id": "s1", "hook_event_name": "PermissionRequest", "tool_name": "Write",
                                  "tool_input": {"file_path": "/x"}}, T0)
    assert token() is None
    waiter()
    remote.handle_hook("claude", {"session_id": "s1", "hook_event_name": "Notification",
                                  "notification_type": "permission_prompt", "message": "needs permission"}, T0)
    assert token() is None  # 대기자는 자기 표시가 없어지면 메시지를 가져가지 않고 끝남 (adapters.wait_and_wake)


# ---------- /dispatcher 명령 ----------

def test_dispatcher_status_command(env):
    conn = env["conn"]
    dispatcher(conn)
    mid = request(conn, T0)
    text = failover.command(conn, "", T0 + MIN)
    assert "disp" in text and "살아 있음" in text and f"#{mid}" in text and "install-watchdog" in text
    assert "사용법" in failover.command(conn, "what", T0)


def test_dispatcher_new_and_back(env):
    conn = env["conn"]
    dispatcher(conn)
    mid = request(conn, T0)
    reply = failover.command(conn, "new", T0 + MIN)
    new = role_sid(conn)
    assert new != "disp" and "되돌리기" in reply and conn.execute(
        "SELECT to_value FROM message WHERE id = ?", (mid,)).fetchone()[0] == new
    assert "이미 띄우는 중" in failover.command(conn, "new", T0 + MIN + 1)  # 두 번 눌러도 하나만
    reply = failover.command(conn, "back", T0 + 2 * MIN)
    assert "되돌림" in reply and role_sid(conn) == "disp"
    assert conn.execute("SELECT to_value FROM message WHERE id = ?", (mid,)).fetchone()[0] == "disp"
    # 다시 back: 직전 기록은 방금 뗀 새 세션인데 아직 안 떴음
    assert "살아 있지 않음" in failover.command(conn, "back", T0 + 3 * MIN) and role_sid(conn) == "disp"


def test_new_dispatcher_starts_in_fixed_folder_with_principles(env, monkeypatch, tmp_path):
    """/dispatcher new·자동 교체도 listen 과 같이 고정 폴더에서 원칙 파일을 먼저 읽게 띄움. 파일이 없으면 알림에 경고."""
    conn = env["conn"]
    started = []
    monkeypatch.setattr(ingress, "spawn", lambda tpl, sid, cwd, prompt=None: started.append((cwd, prompt)))
    (tmp_path / "DISPATCHER.md").write_text("원칙")
    with conn:
        store.set_setting(conn, ingress.DISPATCHER_CWD, str(tmp_path))
        store.set_setting(conn, ingress.DISPATCHER_PRINCIPLES, "DISPATCHER.md")
    dispatcher(conn)
    reply = failover.command(conn, "new", T0 + MIN)
    cwd, prompt = started[-1]
    assert cwd == str(tmp_path.resolve()) and str((tmp_path / "DISPATCHER.md").resolve()) in prompt and "⚠️" not in reply
    (tmp_path / "DISPATCHER.md").unlink()
    with conn:
        conn.execute("DELETE FROM agent_session WHERE session_id = ?", (role_sid(conn),))
        conn.execute("UPDATE session_role SET spawned_at = NULL")
    reply = failover.command(conn, "new", T0 + 2 * MIN)
    assert "원칙 파일 없음" in reply and "DISPATCHER.md" not in started[-1][1]


def test_dispatcher_back_needs_live_previous(env):
    conn = env["conn"]
    assert "되돌릴 교체 기록 없음" in failover.command(conn, "back", T0)
    dispatcher(conn, alive=False)
    failover.command(conn, "new", T0 + MIN)
    new = role_sid(conn)
    assert "살아 있지 않음" in failover.command(conn, "back", T0 + 2 * MIN) and role_sid(conn) == new


def test_dispatcher_command_via_channel_skips_the_dispatcher(env):
    from stoner.channels import Inbound
    conn = env["conn"]
    with conn:
        store.set_setting(conn, "telegram_allowed_users", "42")
    dispatcher(conn)
    m = Inbound("telegram", "1", "55", "42", "me", "/dispatcher", None, False, True)
    with conn:
        r = ingress.route(conn, m, T0)
    assert r.status == "command" and "디스패처" in r.reply and r.message_id is None
    m = Inbound("telegram", "2", "55", "42", "me", "/dispatcher new", None, False, True)
    with conn:
        r = ingress.route(conn, m, T0 + MIN)
    assert "새 디스패처 띄움" in r.reply and role_sid(conn) != "disp"


# ---------- 설치·안내문 ----------

def test_watchdog_plist_runs_every_minute():
    path, data = install.watchdog_plist("telegram")
    assert path.name == "dev.stoner.watchdog.plist"
    assert data["ProgramArguments"][1:] == ["watchdog", "--channel", "telegram"]
    assert data["StartInterval"] == 60 and "KeepAlive" not in data
    assert data["EnvironmentVariables"] == install.listen_plist("telegram")[1]["EnvironmentVariables"]


def test_install_watchdog_dry_run_writes_nothing(capsys):
    install.install_watchdog("telegram", dry_run=True, uninstall=False)
    assert "dev.stoner.watchdog" in capsys.readouterr().out
    assert not (install.LAUNCH_AGENTS / "dev.stoner.watchdog.plist").exists()


def test_dispatcher_prompt_avoids_confirmation_prompts():
    ko, en = ingress.DISPATCHER_PROMPT["ko"], ingress.DISPATCHER_PROMPT["en"]
    assert ".brief/" in ko and "--attach" in ko and "확인 창" in ko
    assert ".brief/" in en and "--attach" in en and "confirmation prompt" in en
