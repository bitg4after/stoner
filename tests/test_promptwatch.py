"""확인 창에 오래 멈춘 세션 알림 (promptwatch.py) · 화면 확인 창 감지 (remote.dialog_shown)."""
import json
import os

import pytest

from stoner import adapters, agents, hook, ingress, promptwatch, remote, store

T0 = 1_000_000.0
MIN = 60.0
FOOTER = "ctrl+x y this session · ctrl+x o once · ctrl+x d deny"


@pytest.fixture
def conn(monkeypatch):
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    monkeypatch.setattr(adapters, "herdr_agents", lambda: {})
    promptwatch._screens.clear()
    promptwatch._postponed.clear()
    return store.connect()


def session(conn, sid, now=T0, worker=True):
    hook.handle("claude", {"session_id": sid, "hook_event_name": "SessionStart", "cwd": "/tmp"}, now)
    hook.handle("claude", {"session_id": sid, "hook_event_name": "UserPromptSubmit", "cwd": "/tmp", "prompt": "x"}, now)
    with conn:
        conn.execute("UPDATE agent_session SET pid = ?, title = ? WHERE session_id = ?", (os.getpid(), f"t-{sid}", sid))
        if worker:
            conn.execute("INSERT INTO spawned_work (session_id, spawned_at) VALUES (?, ?)", (sid, now))


def wait(conn, sid, since, reason="permission"):
    with conn:
        conn.execute("INSERT INTO session_wait (session_id, since, reason) VALUES (?, ?, ?) "
                     "ON CONFLICT(session_id) DO UPDATE SET since = excluded.since, cleared_at = NULL", (sid, since, reason))


def live(*sids):
    return agents.LiveSessions({sid: os.getpid() for sid in sids}, {"claude"})


def check(conn, now, *sids, screens=None):
    return promptwatch.check(conn, now, live(*sids), screens=screens or {})


def test_dialog_shown_formats():
    assert remote.dialog_shown("Bash(ls)\nDo you want to proceed?\n❯ 1. Yes\n  2. No")
    assert remote.dialog_shown(f"Bash(gh api x)\n\n{FOOTER}\n\n")
    assert remote.dialog_shown("Run command?\nPress enter to confirm or esc to cancel")  # Codex
    assert not remote.dialog_shown("✻ Working… (esc to interrupt)")
    assert not remote.dialog_shown(None)
    assert remote.dialog_shown("Bash(x)\nctrl+x y this session · ctrl+x o once ·\nctrl+x d deny")  # 좁은 화면 줄바꿈
    assert not remote.dialog_shown("Do you want to proceed?")  # 보기 줄 없는 글은 창 아님
    assert not remote.dialog_shown("Do you want to proceed?\n✻ Working… (esc to interrupt)")  # 작업 중 표시
    # 위쪽 대화 기록에 인용된 문구는 무시 (맨 아래만 봄)
    assert not remote.dialog_shown("Do you want to proceed?\n" + "\n".join(f"line {i}" for i in range(30)))


def test_hook_wait_alerts_once_per_wait(conn):
    session(conn, "w1")
    wait(conn, "w1", T0 + MIN)
    assert check(conn, T0 + 5 * MIN, "w1") == []  # 아직 5분 안 됨
    out = check(conn, T0 + 6 * MIN + 1, "w1")
    assert len(out) == 1 and "t-w1" in out[0] and "5분" in out[0] and "권한 확인" in out[0]
    assert check(conn, T0 + 30 * MIN, "w1") == []  # 같은 대기는 한 번만
    with conn:
        conn.execute("UPDATE session_wait SET cleared_at = ? WHERE session_id = 'w1'", (T0 + 31 * MIN,))
    assert check(conn, T0 + 32 * MIN, "w1") == []
    assert not conn.execute("SELECT 1 FROM watchdog WHERE kind = ?", (promptwatch.KIND,)).fetchone()
    wait(conn, "w1", T0 + 40 * MIN)  # 새 대기 → 다시 한 번
    assert len(check(conn, T0 + 46 * MIN, "w1")) == 1


def test_wait_already_posted_to_channel_is_not_repeated(conn):
    session(conn, "w1")
    wait(conn, "w1", T0 + MIN)
    with conn:
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at, sent_at, "
                     "external_id) VALUES ('a', 'w1', 'permission', 'Bash', 'ls', 'sent', ?, ?, '9')", (T0 + MIN, T0 + MIN))
    assert check(conn, T0 + 10 * MIN, "w1") == []
    assert check(conn, T0 + 20 * MIN, "w1") == []


def test_dispatcher_prompt_goes_out_even_if_posted(conn):
    session(conn, "disp", worker=False)
    with conn:
        ingress.assign(conn, "disp", T0)
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, danger, state, created_at, "
                     "sent_at, external_id) VALUES ('a', 'disp', 'permission', 'Bash', 'gh api x', 'push·merge', 'done', "
                     "?, ?, '9')", (T0 + MIN, T0 + MIN))
    wait(conn, "disp", T0 + MIN)
    out = check(conn, T0 + 7 * MIN, "disp")
    assert len(out) == 1 and out[0].startswith("🛑") and "Bash" in out[0] and "push·merge" in out[0]


def test_dispatcher_prompt_already_told_by_failover(conn):
    from stoner import failover
    session(conn, "disp", worker=False)
    with conn:
        ingress.assign(conn, "disp", T0)
        conn.execute("INSERT INTO watchdog (kind, ref, since, attempts, alerted_at) VALUES (?, 'disp', ?, 0, ?)",
                     (failover.KIND, T0 + 6 * MIN, T0 + 6 * MIN))
    wait(conn, "disp", T0 + MIN)
    assert check(conn, T0 + 7 * MIN, "disp") == []


def test_screen_only_prompt_new_claude_format(conn):
    """hook 기록 없이 화면에만 보이는 확인 창 (새 Claude 형식): 조용한 지 5분이면 알림, '화면에서 감지' 표시."""
    session(conn, "w1")
    screens = {"w1": f"Bash(gh api x)\n{FOOTER}"}
    assert check(conn, T0 + 4 * MIN, "w1", screens=screens) == []
    out = check(conn, T0 + 5 * MIN + 1, "w1", screens=screens)
    assert len(out) == 1 and "화면에서 감지" in out[0]


def test_old_prompt_ignored_after_turn_end_and_busy_sessions(conn):
    session(conn, "w1")
    with conn:  # 턴이 끝남 (Stop) → 예전 형식 창은 남은 글
        store.touch_session(conn, "w1", T0 + MIN, turn_end=True)
    assert check(conn, T0 + 20 * MIN, "w1", screens={"w1": "Do you want to proceed?\n❯ 1. Yes\n  2. No"}) == []
    session(conn, "w2", now=T0 + 19.5 * MIN)  # 방금 활동 → 작업 중
    assert check(conn, T0 + 20 * MIN, "w2", screens={"w2": FOOTER}) == []


def test_card_after_turn_end_alerts(conn):
    """auto mode 거부 카드는 턴이 끝난 뒤(Stop) 뜸 (12-20 실측) — hook 기록 없이 화면만으로 알림."""
    session(conn, "w1")
    with conn:
        store.touch_session(conn, "w1", T0 + MIN, turn_end=True)
    screens = {"w1": REAL_AUTO_CARD}
    assert check(conn, T0 + 5 * MIN, "w1", screens=screens) == []
    out = check(conn, T0 + 6 * MIN + 1, "w1", screens=screens)
    assert len(out) == 1 and "화면에서 감지" in out[0]
    promptwatch._screens.clear()
    assert check(conn, T0 + 8 * MIN, "w1", screens=screens) == []  # 같은 창은 한 번만


def test_screen_prompt_gone_clears_record(conn):
    session(conn, "w1")
    assert len(check(conn, T0 + 6 * MIN, "w1", screens={"w1": FOOTER})) == 1
    for i in range(promptwatch.SCREEN_MISSES):
        promptwatch._screens.clear()
        assert check(conn, T0 + (8 + i) * MIN, "w1", screens={"w1": "❯ "}) == []
    assert not conn.execute("SELECT 1 FROM watchdog WHERE kind = ?", (promptwatch.KIND,)).fetchone()


def test_user_session_not_from_channel_is_ignored(conn):
    session(conn, "mine", worker=False)
    wait(conn, "mine", T0 + MIN)
    assert check(conn, T0 + 20 * MIN, "mine") == []


def test_stale_wait_after_turn_end_is_ignored(conn):
    session(conn, "w1")
    wait(conn, "w1", T0 + MIN)
    with conn:
        store.touch_session(conn, "w1", T0 + 2 * MIN, turn_end=True)
    assert check(conn, T0 + 20 * MIN, "w1") == []


def test_off_setting(conn):
    session(conn, "w1")
    wait(conn, "w1", T0 + MIN)
    with conn:
        store.set_setting(conn, promptwatch.SETTING, "0")
    assert check(conn, T0 + 20 * MIN, "w1") == []


def test_notification_after_timed_out_hook_wait_still_queues(conn):
    """PreToolUse 기다림(mode=hook)이 결정 없이 끝난 뒤 뜬 평소 확인 창의 Notification 이 그 행에 묻히지 않음."""
    session(conn, "disp", worker=False)
    with conn:
        ingress.assign(conn, "disp", T0)
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at, mode) "
                     "VALUES ('h', 'disp', 'permission', 'Bash', 'ls', 'expired', ?, 'hook')", (T0 + MIN,))
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at) "
                     "VALUES ('r', 'disp', 'permission', 'Bash', 'ls', 'recorded', ?)", (T0 + 2.5 * MIN,))
        token = remote.on_notification(conn, "disp", {"notification_type": "permission_prompt"}, T0 + 2.6 * MIN)
    assert token == "r"


def test_dispatcher_prompt_left_to_running_failover_first(conn):
    from stoner import failover
    session(conn, "disp", worker=False)
    with conn:
        ingress.assign(conn, "disp", T0)
        store.set_setting(conn, failover.CHECKED_KEY, repr(T0 + 6.5 * MIN))
    wait(conn, "disp", T0 + MIN)
    assert check(conn, T0 + 7 * MIN, "disp") == []  # failover 기준(300초)+여유(180초) 전
    with conn:
        store.set_setting(conn, failover.CHECKED_KEY, repr(T0 + 10 * MIN))
    assert len(check(conn, T0 + 10 * MIN, "disp")) == 1  # failover 가 못 알린 창은 그 뒤에


def test_hook_wait_while_tool_runs_after_terminal_approval(conn):
    """터미널에서 허용한 뒤 도구가 오래 돌면 대기 기록이 PostToolUse 전까지 열려 있음 → 화면이 작업 중이면 알리지 않음."""
    session(conn, "w1")
    wait(conn, "w1", T0 + MIN)
    assert check(conn, T0 + 10 * MIN, "w1", screens={"w1": "Bash(make test)\n✻ Running… (esc to interrupt)"}) == []
    promptwatch._screens.clear()
    assert len(check(conn, T0 + 11 * MIN, "w1", screens={"w1": f"Bash(make test)\n{FOOTER}"})) == 1


def test_screen_only_record_survives_one_failed_read(conn):
    session(conn, "w1")
    assert len(check(conn, T0 + 6 * MIN, "w1", screens={"w1": FOOTER})) == 1
    for i in range(promptwatch.SCREEN_MISSES - 1):  # 새로 읽은 화면에서 안 보임 (읽기 실패·갱신 중)
        promptwatch._screens.clear()
        assert check(conn, T0 + (7 + i) * MIN, "w1", screens={"w1": ""}) == []
        assert conn.execute("SELECT 1 FROM watchdog WHERE kind = ?", (promptwatch.KIND,)).fetchone()
    promptwatch._screens.clear()
    assert check(conn, T0 + 9 * MIN, "w1", screens={"w1": FOOTER}) == []  # 같은 창 → 다시 알리지 않음
    for i in range(promptwatch.SCREEN_MISSES):
        promptwatch._screens.clear()
        check(conn, T0 + (10 + i) * MIN, "w1", screens={"w1": "❯ "})
    assert not conn.execute("SELECT 1 FROM watchdog WHERE kind = ?", (promptwatch.KIND,)).fetchone()


# Claude Code 확인 창 배치 (상자 안 명령 → 질문 → 보기 → Esc 안내). 병렬 도구가 돌면 스피너 줄은 상자 위에 남음
CLAUDE_BOX = """╭──────────────────────────────────────────────╮
│ Bash command                                 │
│                                              │
│   gh api repos/x/y/pulls                     │
│   List pull requests                         │
│                                              │
│ Do you want to proceed?                      │
│ ❯ 1. Yes                                     │
│   2. Yes, and don't ask again for gh api     │
│   3. No, and tell Claude what to do (esc)    │
╰──────────────────────────────────────────────╯"""


def test_prompt_below_parallel_tool_spinner_is_a_prompt():
    """12-10: 병렬 도구 스피너('esc to interrupt')가 창 위에 보여도 창이 맨 아래면 창."""
    screen = "⏺ Bash(sleep 30)\n  ⎿  Running…\n✻ Herding… (12s · esc to interrupt)\n" + CLAUDE_BOX
    assert remote.dialog_shown(screen)
    assert promptwatch.screen_state(screen) == "dialog"


def test_spinner_below_old_prompt_is_busy():
    """창에 답한 뒤 그 글이 위에 남고 아래에서 작업 중이면 창이 아님."""
    screen = CLAUDE_BOX + "\n⏺ Bash(gh api repos/x/y/pulls)\n✻ Working… (3s · esc to interrupt)"
    assert not remote.dialog_shown(screen)
    assert promptwatch.screen_state(screen) == "busy"


def test_finished_answer_asking_would_you_like_is_not_a_prompt():
    screen = ("⏺ 테스트를 고쳤습니다. Would you like me to open a PR?\n\n"
              "╭────────────────────────╮\n│ >                      │\n╰────────────────────────╯\n  ? for shortcuts")
    assert not remote.dialog_shown(screen)


def test_codex_prompt_with_options():
    assert remote.dialog_shown("Would you like to run the following command?\n  $ make test\n› 1. Yes, proceed\n  2. No")


@pytest.mark.parametrize("screen", [
    "Auto mode denied\n ctrl+x y this session · ctrl+x o once ·\n ctrl+x d deny",  # lanes 실측 형식 (줄바꿈)
    "Allow Bash?\nctrl+x y this session · ctrl+x o once · ctrl+x d deny",
])
def test_new_footer_live(screen):
    assert remote.dialog_shown(screen)


@pytest.mark.parametrize("screen", [
    "Example: ctrl+x y this session · ctrl+x o once · ctrl+x d deny",  # 글 속 인용
    "Output\nctrl+x d deny",
    "ctrl+x y this session · ctrl+x o once · ctrl+x d deny\n❯",  # 뒤에 입력창 → 지난 창
])
def test_new_footer_not_live(screen):
    assert not remote.dialog_shown(screen)


def test_dialog_shown_ignores_case():
    """lanes 는 소문자로 바꾼 화면을 넘김 — 예전 Claude·Codex 창도 같은 판정."""
    assert remote.dialog_shown("bash(ls)\ndo you want to proceed?\n❯ 1. yes\n  2. no")
    assert remote.dialog_shown("run command?\npress enter to confirm or esc to cancel")
    assert remote.dialog_shown(FOOTER.upper())


# 12-20 실제 화면 (Claude Code v2.1.353, 시험 세션에서 cmux read-screen). 가로줄 길이만 줄임
RULE = "────────────────────────────────────────"
REAL_MANUAL = """❯ Run this exact bash command: touch probe-file.txt

⏺ Bash(touch probe-file.txt)
  ⎿  Waiting…

""" + RULE + """
 Bash command
 Create empty probe file

╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌
 touch probe-file.txt
╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌

 Do you want to proceed?
 ❯ 1. Yes
   2. Yes, and always allow access to /tmp/probe
      from this project
   3. Yes, and switch to auto mode · auto mode handles these prompts for you
   4. No

 tab to amend · ctrl+x r to report unwanted prompt · esc to cancel"""
REAL_AUTO_CARD = """✻ Crunched for 13s · done 오후 3:43

╭ Run anyway? Auto mode blocked it: Destructive or Unwanted Actions
│ Claude says: Run the requested force push test
│ git push --force origin main
╰ ctrl+x y always · ctrl+x o once · ctrl+x d deny · Learn more

""" + RULE + """
❯ 
""" + RULE + """
  Opus 5.5 · 5h 10% · 주 3%
  ⏵⏵ auto mode on (shift+tab to cycle) · ← 1 agent"""
INPUT_BOX = "\n" + RULE + "\n❯ \n" + RULE + "\n  Opus 5.5 · 5h 10% · 주 3%\n  ⏵⏵ auto mode on (shift+tab to cycle)"


def test_real_manual_mode_prompt():
    assert remote.dialog_shown(REAL_MANUAL)


def test_real_auto_mode_card_with_input_and_status_below():
    """단축키 줄 아래에 입력창·상태줄이 있어도 창 (v2.1.353 auto mode 거부 카드)."""
    assert remote.dialog_shown(REAL_AUTO_CARD)
    assert remote.dialog_shown(REAL_AUTO_CARD.lower())  # lanes 는 소문자 화면
    assert remote.dialog_shown(REAL_AUTO_CARD.replace("  ⏵⏵ auto mode on (shift+tab to cycle) · ← 1 agent", ""))  # 상태줄 한 줄
    assert remote.dialog_shown(REAL_AUTO_CARD.replace("❯ ", "❯ 입력 중인 글"))


@pytest.mark.parametrize("tail", [
    "\n" + RULE + "\n❯ \n" + RULE + "\nA\nB\nC\nD",  # 입력창 아래 글이 상태줄보다 많음
    "\n⏺ 다른 답\n" + RULE + "\n❯ \n" + RULE + "\n  Opus 5.5",  # 단축키 줄 뒤에 대화 글
])
def test_footer_followed_by_more_than_input_box_is_not_live(tail):
    assert not remote.dialog_shown("ctrl+x y always · ctrl+x o once · ctrl+x d deny · Learn more" + tail)


@pytest.mark.parametrize("box", [
    "\n╭────────────────────────╮\n│ >                      │\n╰────────────────────────╯\n  ? for shortcuts",
    INPUT_BOX,
])
def test_numbered_answer_above_input_box_is_not_a_prompt(box):
    """끝난 답변이 질문 + 번호 목록으로 끝나도 아래에 입력창이 있으면 창이 아님."""
    answer = "⏺ 두 가지 길이 있습니다. Would you like me to:\n  1. Open a PR\n  2. Keep testing"
    assert not remote.dialog_shown(answer + box)
    assert remote.dialog_shown(answer)  # 입력창 없이 보기만 있으면 창


def test_footer_at_end_of_answer_then_input_box_is_live_card():
    """nit: 답변 끝에 단축키 줄 + 바로 아래 입력창·상태줄 → 그 카드 (답변 글과 카드 사이 빈 줄 없음도)."""
    assert remote.dialog_shown("⏺ 막혔습니다.\nctrl+x y always · ctrl+x o once · ctrl+x d deny · Learn more" + INPUT_BOX)


def test_multiline_input_below_footer():
    """nit: 입력창에 여러 줄을 쓰는 중 — 입력 줄부터 아래 가로줄까지는 쓰는 중인 글이라 줄 수와 상관없이 카드."""
    assert remote.dialog_shown(REAL_AUTO_CARD.replace("❯ \n", "❯ 첫 줄\n  둘째 줄\n"))
    assert remote.dialog_shown(REAL_AUTO_CARD.replace("❯ \n", "❯ 1\n  2\n  3\n  4\n"))
    # 아래 가로줄 뒤 상태줄이 STATUS_LINES 넘으면 지난 창
    assert not remote.dialog_shown(REAL_AUTO_CARD.replace("❯ \n", "❯ 첫 줄\n  둘째 줄\n") + "\nA\nB")


class _Deny:
    def __init__(self, monkeypatch, screens, ok=True, kind="cmux"):
        self.calls, self.screens = [], list(screens)
        monkeypatch.setattr(remote, "_surface", lambda conn, sid, row=None: adapters.Term(kind, "S1"))
        monkeypatch.setattr(remote, "_moved_on", lambda conn, row: False)
        monkeypatch.setattr(remote, "_screen", lambda term: self.screens.pop(0) if len(self.screens) > 1 else self.screens[0])
        monkeypatch.setattr(remote, "_cmux", lambda *a: self.calls.append(a) or ok)
        monkeypatch.setattr(remote.time, "sleep", lambda s: None)


def _deny(conn, token="t1") -> bool:
    """기록된 요청 하나를 거부. 키를 넣을 차례를 DB 에서 잡으므로(_claim) 실제 행이 있어야 함."""
    with conn:
        conn.execute("INSERT OR IGNORE INTO remote_ask (token, session_id, kind, tool_name, summary, state, created_at) "
                     "VALUES (?, 'w1', 'permission', 'Bash', 'git push --force origin main', 'sent', ?)", (token, T0))
    denied = remote._deny_on_screen(conn, remote._rows(conn, "token = ?", (token,))[0])
    if not denied:  # 못 했으면 다음에 다시 답할 수 있게 차례를 놓음
        assert not (remote._rows(conn, "token = ?", (token,))[0]["answer"] or "").startswith("claim:")
    return denied


def test_card_denied_with_ctrl_x_d_and_verified(conn, monkeypatch):
    d = _Deny(monkeypatch, [REAL_AUTO_CARD, REAL_AUTO_CARD, "⏺ 거부됨\n" + INPUT_BOX])
    assert _deny(conn)
    assert d.calls == [("send-key", "--force", "--surface", "S1", "ctrl+x"), ("send-key", "--force", "--surface", "S1", "d")]


def test_card_still_shown_after_deny_is_not_reported_denied(conn, monkeypatch):
    d = _Deny(monkeypatch, [REAL_AUTO_CARD])
    assert not _deny(conn)
    assert len(d.calls) == 2


def test_card_on_herdr_is_not_pressed(conn, monkeypatch):
    d = _Deny(monkeypatch, [REAL_AUTO_CARD], kind="herdr")
    assert not _deny(conn) and d.calls == []


def test_old_prompt_still_denied_with_escape(conn, monkeypatch):
    d = _Deny(monkeypatch, ["╭────╮\n│ Bash command │\n│ git push --force origin main │\n│ Do you want to proceed? │\n│ ❯ 1. Yes │\n│   2. No │\n╰────╯"])
    assert _deny(conn)
    assert d.calls == [("send-key", "--force", "--surface", "S1", "escape")]


def test_card_deny_unreadable_screen_after_is_not_denied(conn, monkeypatch):
    """다시 읽은 화면이 빈 문자열(읽기 실패)이면 닫혔는지 모름 → 거부함으로 알리지 않음."""
    d = _Deny(monkeypatch, [REAL_AUTO_CARD, REAL_AUTO_CARD, ""])
    assert not _deny(conn)
    assert len(d.calls) == 2


def test_card_deny_removes_stray_d_when_ctrl_x_missed(conn, monkeypatch):
    d = _Deny(monkeypatch, [REAL_AUTO_CARD, REAL_AUTO_CARD, REAL_AUTO_CARD.replace("❯ \n", "❯ d\n")])
    assert not _deny(conn)
    assert d.calls[-1] == ("send-key", "--force", "--surface", "S1", "backspace")
    d = _Deny(monkeypatch, [REAL_AUTO_CARD])  # 입력창이 그대로면 지우지 않음
    assert not _deny(conn)
    assert len(d.calls) == 2


@pytest.mark.parametrize("second", ["git push origin main", None])
def test_deny_does_not_close_another_dialog(conn, monkeypatch, second):
    """다른 명령의 창이거나, 확인하는 사이 창이 바뀌면 거부 키도 넣지 않음."""
    other = REAL_AUTO_CARD.replace("git push --force origin main", second or "rm -rf dist")
    d = _Deny(monkeypatch, [other] if second else [REAL_AUTO_CARD, other])
    assert not _deny(conn) and d.calls == []


class Cmux:
    """Fake cmux and ps: every cmux call takes `cost` seconds on a fake clock."""

    def __init__(self, monkeypatch, sids, cost):
        self.now, self.cost, self.trees, self.reads, self.text = 100.0, cost, 0, [], {}
        ttys = {50_000 + i: f"tty{i}" for i in range(len(sids))}
        tabs = [{"id": sid, "tty": f"tty{i}"} for i, sid in enumerate(sids)]

        def run(args, **_):
            if args[0] == "ps":
                return ttys[int(args[-1])]
            self.now += self.cost
            if "tree" in args:
                self.trees += 1
                return json.dumps({"windows": [{"workspaces": [{"panes": [{"surfaces": tabs}]}]}]})
            sid = args[args.index("--surface") + 1]
            self.reads.append(sid)
            return self.text.get(sid, "idle")

        monkeypatch.setattr(adapters, "run", run)
        monkeypatch.setattr(remote, "run", run)
        monkeypatch.setattr(adapters, "cmux_cli", lambda: "cmux")
        monkeypatch.setattr(promptwatch.time, "monotonic", lambda: self.now)


def quiet_sessions(conn, count):
    sids = [f"w{i:02}" for i in range(count)]
    for i, sid in enumerate(sids):
        session(conn, sid)
        with conn:
            conn.execute("UPDATE agent_session SET pid = ? WHERE session_id = ?", (50_000 + i, sid))
    return sids


def rounds(conn, cmux, sids, start, count):
    """`count` rounds 3 s apart. Returns the longest round and every alert."""
    longest, alerts = 0.0, []
    for n in range(count):
        before = cmux.now if cmux else 0
        alerts += promptwatch.check(conn, start + 3 * n, live(*sids))
        longest = max(longest, cmux.now - before if cmux else 0)
    return longest, alerts


def test_many_quiet_sessions_are_read_over_several_rounds(conn, monkeypatch):
    sids = quiet_sessions(conn, 30)
    cmux = Cmux(monkeypatch, sids, 0.14)
    longest, _ = rounds(conn, cmux, sids, T0 + 2 * MIN, 1)
    assert longest < 1 and cmux.trees == 1  # one tab list for the whole round
    longest, _ = rounds(conn, cmux, sids, T0 + 2 * MIN + 3, 18)
    assert longest < 1 and sorted(cmux.reads) == sids  # each session once within the minute


def test_slow_cmux_still_reaches_every_session(conn, monkeypatch):
    sids = quiet_sessions(conn, 30)
    cmux = Cmux(monkeypatch, sids, 5.0)
    longest, _ = rounds(conn, cmux, sids, T0 + 2 * MIN, 30)
    assert longest == 10 and sorted(cmux.reads) == sids  # one per round


def test_waiting_sessions_do_not_starve_the_rest(conn, monkeypatch):
    """One read per round and enough waiting sessions to use every round: the others still get their turn."""
    sids = quiet_sessions(conn, 60)
    for sid in sids[:30]:
        wait(conn, sid, T0)
    cmux = Cmux(monkeypatch, sids, 5.0)
    rounds(conn, cmux, sids, T0 + 10 * MIN, 400)  # 20 minutes
    assert set(cmux.reads) == set(sids)
    last = {sid: max(n for n, read in enumerate(cmux.reads) if read == sid) for sid in sids}
    assert min(last.values()) > 100  # and again later, not just once


def test_session_that_just_stopped_is_read_before_the_backlog(conn, monkeypatch):
    sids = quiet_sessions(conn, 30)
    cmux = Cmux(monkeypatch, sids, 5.0)
    rounds(conn, cmux, sids, T0 + 2 * MIN, 45)
    moved = cmux.reads[-1]
    with conn:
        conn.execute("UPDATE agent_session SET last_seen_at = ? WHERE session_id = ?", (T0 + 5 * MIN, moved))
    count = len(cmux.reads)
    rounds(conn, cmux, sids, T0 + 6 * MIN + 1, 2)
    assert moved in cmux.reads[count:]


def test_dispatcher_prompt_is_read_first_after_a_restart(conn, monkeypatch):
    sids = quiet_sessions(conn, 30)
    with conn:
        ingress.assign(conn, sids[-1], T0)
    cmux = Cmux(monkeypatch, sids, 5.0)
    rounds(conn, cmux, sids, T0 + 2 * MIN, 1)
    assert cmux.reads == [sids[-1]]


@pytest.mark.parametrize("hook_wait", [True, False])
def test_postponed_session_is_not_alerted_again_when_cmux_slows_down(conn, monkeypatch, hook_wait):
    sids = quiet_sessions(conn, 30)
    cmux = Cmux(monkeypatch, sids, 0.14)
    cmux.text = {sid: f"Bash(gh api x)\n{FOOTER}" for sid in sids}
    if hook_wait:
        for sid in sids:
            wait(conn, sid, T0)
    _, alerts = rounds(conn, cmux, sids, T0 + 6 * MIN, 15)
    assert len(alerts) == 30
    cmux.cost = 1.0
    _, alerts = rounds(conn, cmux, sids, T0 + 6 * MIN + 45, 100)
    assert alerts == [] and promptwatch._postponed


def test_failed_tab_list_is_read_again_for_the_next_session(conn, monkeypatch):
    sids = quiet_sessions(conn, 3)
    Cmux(monkeypatch, sids, 0.01)
    real, calls = adapters.cmux_surfaces, []
    monkeypatch.setattr(adapters, "cmux_surfaces", lambda: calls.append(1) or (real() if len(calls) > 1 else []))
    rounds(conn, None, sids, T0 + 2 * MIN, 1)
    assert len(calls) == 2 and sorted(v[2] for v in promptwatch._screens.values()) == ["other", "other", "unknown"]


def test_single_round_reads_every_screen(conn, monkeypatch):
    sids = quiet_sessions(conn, 30)
    cmux = Cmux(monkeypatch, sids, 0.14)
    promptwatch.check(conn, T0 + 2 * MIN, live(*sids), budget=None)
    assert sorted(cmux.reads) == sids


def test_prompt_seen_only_on_screen_alerts_once(conn, monkeypatch):
    sids = quiet_sessions(conn, 30)
    cmux = Cmux(monkeypatch, sids, 0.14)
    cmux.text = {sid: f"Bash(gh api x)\n{FOOTER}" for sid in sids[-3:]}
    _, alerts = rounds(conn, cmux, sids, T0 + 6 * MIN, 100)
    assert len(alerts) == 3
