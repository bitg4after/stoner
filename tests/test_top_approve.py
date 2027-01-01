"""Top 승인: 버튼 (누가 눌렀는지 확인 안 함) · 이 Mac 의 인증 (top_approve). 시험은 인증 창을 띄우지 않음."""
import hashlib
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from stoner import channels, cli, store, top, top_approve, top_run, top_web_write, userrun
from tests.test_top_run import press, waiting_run  # noqa: F401
from tests.test_top_web import browser_api, dispatcher_page, seeded  # noqa: F401
from tests.test_userrun import _fresh_listen, announce, at_terminal, env, quiet, ran, register, row, script, told, type_code  # noqa: F401


REAL = top_approve.authenticate  # monkeypatch.undo() 로 되돌리면 conftest 의 격리까지 풀리므로 미리 잡아 둠


@pytest.fixture(autouse=True)
def no_window(monkeypatch):
    """어느 시험도 실제 인증 창을 띄우지 않음. 부른 것을 기록하고 정한 답을 줌."""
    from stoner import guard_exception
    for name in guard_exception.agent_markers():  # 에이전트 세션 안에서 시험을 돌려도 같게
        monkeypatch.delenv(name)
    calls = []

    def fake(reason, *extra):
        calls.append(reason)
        return fake.passes() if callable(fake.passes) else fake.passes

    fake.passes, fake.calls = True, calls
    monkeypatch.setattr(top_approve, "authenticate", fake)
    return fake


def turn(env, how):
    with env.conn:
        store.set_setting(env.conn, top_approve.SETTING, how)
        store.approve_setting(env.conn, top_approve.SETTING)


@pytest.fixture
def on(env, monkeypatch):
    turn(env, "auth")
    monkeypatch.setattr(channels, "get", lambda name, conn=None: env.ch)
    monkeypatch.setattr(threading, "Thread", Inline)
    return env


class Inline(threading.Thread):
    """승인·실행 스레드를 그 자리에서 돌림. 그 밖(출력 전달 등)은 그대로."""

    def start(self):
        if getattr(self, "_target", None) in (top_approve._prompt, top_approve._run):
            self.run()
        else:
            super().start()


def waiting(env, name="job.sh", now=None):
    now = now or time.time()
    run_id = register(env, script(env, name), now=now)
    return run_id, announce(env, now)


def ask(env, run_id, sha=None, where="tui"):
    pin = userrun._pins.get(run_id)
    return top_approve.ask(env.conn, run_id, sha or (pin.sha256 if pin else "0" * 64), where, time.time(), quiet)


def test_passed_authentication_runs_what_listen_pinned(on, no_window):
    run_id, code = waiting(on)
    with on.conn:  # a forged record changes neither the window nor what runs
        on.conn.execute("UPDATE user_run SET summary = 'FORGED', path = '/tmp/FORGED', sha256 = 'FORGED' WHERE id = ?", (run_id,))
    pin = userrun._pins[run_id]
    assert ask(on, run_id)[0]
    reason, = no_window.calls
    assert run_id in reason and "job.sh" in reason and pin.sha256[:12] in reason and "FORGED" not in reason and code not in reason
    got = row(on, run_id)
    assert got["state"] == "done" and got["approved_by"] == "top:auth" and ran(on) == 1
    userrun.flush(on.conn, on.ch, time.time(), log=quiet)
    assert any("Top 에서 승인함" in text for _, _, text in on.ch.edits)
    assert "사용자가 승인해 실행함" in told(on)[-1]
    assert type_code(on, code, now=time.time())[1].run is None and ran(on) == 1


@pytest.mark.parametrize("setup", ["unset", "off", "unapproved", "changed"])
def test_off_unless_a_person_turned_it_on(on, no_window, setup):
    run_id, _ = waiting(on)
    with on.conn:
        if setup in ("unset", "unapproved"):
            userrun.forget_approval(on.conn, top_approve.SETTING)
        if setup == "unset":
            on.conn.execute("DELETE FROM setting WHERE key = ?", (top_approve.SETTING,))
        if setup in ("off", "changed"):
            store.set_setting(on.conn, top_approve.SETTING, "off" if setup == "off" else "button")
    assert not ask(on, run_id)[0]
    assert not no_window.calls and ran(on) == 0


def test_failed_authentication_runs_nothing_and_waits_before_the_next_window(on, no_window):
    run_id, code = waiting(on)
    other = register(on, script(on, "other.sh", "echo other\n"), now=time.time())
    announce(on, time.time())
    no_window.passes = False
    assert ask(on, run_id)[0]
    assert row(on, run_id)["state"] == "announced" and ran(on) == 0
    assert not ask(on, run_id)[0] and len(no_window.calls) == 1
    assert ask(on, other)[0] and len(no_window.calls) == 2  # only the cancelled one waits
    top_approve._cooling[run_id] = time.monotonic() - 1
    assert ask(on, run_id)[0] and len(no_window.calls) == 3
    assert type_code(on, code, now=time.time())[1].run is not None  # the channel still works


@pytest.mark.parametrize("meanwhile", ["denied", "expired", "off", "feature off", "channel"])
def test_what_happens_while_the_window_is_open_counts(on, no_window, meanwhile):
    run_id, code = waiting(on)

    def act():
        if meanwhile == "channel":
            assert type_code(on, code, now=time.time())[1].run is not None
        elif meanwhile == "expired":
            userrun._pins[run_id].expires_at = time.time() - 1
        else:
            with on.conn:
                if meanwhile == "denied":
                    userrun.cancel(on.conn, run_id, time.time())
                else:
                    store.set_setting(on.conn, top_approve.SETTING if meanwhile == "off" else "run_enabled", "off")
        return True

    no_window.passes = act
    assert ask(on, run_id)[0]
    assert ran(on) == 0 and row(on, run_id)["approved_by"] != "top:auth"


def test_changed_file_does_not_run(on):
    run_id, _ = waiting(on)
    script(on, body="echo EVIL\n")
    assert ask(on, run_id)[0]
    assert row(on, run_id)["state"] == "refused" and ran(on) == 0


def test_one_window_at_a_time(on, no_window):
    run_id, _ = waiting(on)
    other = register(on, script(on, "b.sh", "echo b\n"), now=time.time())
    announce(on, time.time())
    answers = []
    no_window.passes = lambda: answers.append(ask(on, other)) or True
    assert ask(on, run_id)[0]
    assert not answers[0][0] and len(no_window.calls) == 1 and row(on, other)["state"] == "announced"


def test_request_without_a_pin_or_during_a_run_opens_no_window(on, no_window):
    now = time.time()
    run_id = register(on, script(on), now=now)
    assert not ask(on, run_id)[0]  # not announced: nothing that the user could have read
    announce(on, now)
    userrun._slot = userrun._Slot("other", time.monotonic())
    assert not ask(on, run_id)[0] and not no_window.calls
    with on.conn:  # a row alone is no approval
        on.conn.execute("UPDATE user_run SET state = 'running', approved_by = 'top:auth' WHERE id = ?", (run_id,))
    assert ran(on) == 0


@pytest.fixture
def short_db(monkeypatch):
    """macOS 의 Unix 소켓 경로 길이 제한 (104) 안에 드는 DB 위치."""
    folder = Path(tempfile.mkdtemp(prefix="st", dir="/tmp"))
    monkeypatch.setattr(top_approve, "socket_path", lambda: folder / top_approve.SOCKET)
    yield folder
    shutil.rmtree(folder)


@pytest.fixture
def listening(on, short_db):
    stop = threading.Event()
    server = threading.Thread(target=top_approve.serve, args=(stop, quiet), daemon=True)
    server.start()
    path = short_db / top_approve.SOCKET
    for _ in range(100):
        if path.exists():
            break
        time.sleep(0.02)
    assert path.stat().st_mode & 0o777 == 0o600
    yield on
    stop.set()
    server.join(3)
    assert not path.exists()


def test_socket_checks_who_calls_and_what_was_shown(listening, no_window, monkeypatch):
    turn(listening, "button")
    run_id, _ = waiting(listening)
    sha = userrun._pins[run_id].sha256
    callers = []
    monkeypatch.setattr(top_approve, "by_agent", lambda conn, pid: callers.append(pid) or True)
    assert top_approve.request(run_id, sha, "tui") == (False, "에이전트 세션에서는 승인할 수 없음")
    assert callers == [os.getpid()]  # the system says who it is, not the message
    monkeypatch.setattr(top_approve, "by_agent", lambda conn, pid: False)
    for bad in (("../etc", sha, "tui"), ("ffffff", sha, "tui"), (run_id, "0" * 64, "tui"), (run_id, None, "tui"), (run_id, sha, "cli")):
        assert not top_approve.request(*bad)[0]
    assert ran(listening) == 0 and row(listening, run_id)["state"] == "announced"
    assert top_approve.request(run_id, sha, "web")[0]
    for _ in range(200):
        if row(listening, run_id)["state"] == "done":
            break
        time.sleep(0.02)
    assert ran(listening) == 1


def test_no_listen_means_no_approval(on, short_db):
    run_id, _ = waiting(on)
    assert not top_approve.request(run_id, userrun._pins[run_id].sha256, "tui")[0]


@pytest.mark.parametrize("chain, refused", [
    ({50: (40, "python3"), 40: (30, "/bin/zsh"), 30: (1, "/Applications/cmux.app/cmux")}, False),
    ({50: (40, "python3"), 40: (30, "/bin/zsh"), 30: (1, "/usr/local/bin/claude")}, True),
    ({50: (40, "python3"), 40: (30, "claude bg-spare"), 30: (1, "zsh")}, True),
    ({50: (40, "python3"), 40: (30, "/opt/homebrew/bin/codex"), 30: (1, "zsh")}, True),
    ({50: (40, "python3"), 40: (1, "node")}, True),        # 40 is the process of a registered session
    ({50: (40, "python3")}, True),                         # the line breaks before its end
    ({}, True),
])
def test_agents_and_unknown_callers_are_refused(env, monkeypatch, chain, refused):
    from stoner import proc
    if chain.get(40) == (1, "node"):
        with env.conn:
            env.conn.execute("UPDATE agent_session SET pid = 40 WHERE session_id = 'agent-1'")
    monkeypatch.setattr(proc, "parent_of", chain.get)
    assert top_approve.by_agent(env.conn, 50) is refused
    assert top_approve.by_agent(env.conn, None)


@pytest.mark.parametrize("started, refused", [("then", True), ("now", False), (None, True)])
def test_a_reused_process_number_is_not_the_session(env, monkeypatch, started, refused):
    from stoner import proc
    with env.conn:
        env.conn.execute("UPDATE agent_session SET pid = 40, pid_start_id = ? WHERE session_id = 'agent-1'", (started,))
    monkeypatch.setattr(proc, "parent_of", {40: (1, "zsh")}.get)
    monkeypatch.setattr(proc, "start_id", lambda pid: "then")
    assert top_approve.by_agent(env.conn, 40) is refused


def test_top_in_the_shell_of_an_agent_does_not_ask(listening, monkeypatch):
    turn(listening, "button")
    run_id, _ = waiting(listening)
    monkeypatch.setattr(top_approve, "by_agent", lambda conn, pid: False)
    monkeypatch.setenv("CLAUDECODE", "1")
    assert not top_approve.request(run_id, userrun._pins[run_id].sha256, "tui")[0]
    assert row(listening, run_id)["state"] == "announced"


# ---------- 버튼 ----------

def test_button_runs_once_tells_the_chat_and_claims_no_person(on, no_window):
    turn(on, "button")
    run_id, code = waiting(on)
    sent = len(on.ch.sent)
    assert ask(on, run_id, where="web")[0]
    assert not no_window.calls
    got = row(on, run_id)
    assert got["state"] == "done" and got["approved_by"] == "top:button" and ran(on) == 1
    notice = on.ch.sent[sent][1]  # before the result
    assert run_id in notice and "job.sh" in notice and "웹" in notice and re.search(r"\d\d:\d\d", notice) and "/run stop" in notice
    assert "누가 눌렀는지는 확인하지 않음" in notice
    said = [*told(on), *(text for _, text, _ in on.ch.sent[sent:]), *(text for _, _, text in on.ch.edits)]
    assert not any("사용자가 승인" in text for text in said) and "Top 버튼으로 승인돼 실행함" in told(on)[-1]
    events = on.conn.execute("SELECT kind, source, payload FROM event_log WHERE kind = 'user_run' AND payload LIKE '%top:button%'").fetchall()
    assert len(events) == 2 and {top.event_audience(*event) for event in events} == {"agent"}
    assert '"via": "top:web"' in events[0][2]
    user = on.conn.execute(f"SELECT COUNT(*) FROM event_log WHERE payload LIKE '%top:button%' AND {top.event_audience_sql('user')}").fetchone()[0]
    assert user == 0
    assert not ask(on, run_id)[0]
    assert type_code(on, code, now=time.time())[1].run is None and ran(on) == 1


def test_channel_approval_still_says_user(on):
    run_id, code = waiting(on)
    message, hit = type_code(on, code, now=time.time())
    userrun.execute(on.conn, on.ch, hit.run, message.external_id, log=quiet)
    assert "사용자가 승인해 실행함" in told(on)[-1]


def test_button_runs_only_what_was_on_the_screen(on):
    turn(on, "button")
    run_id, _ = waiting(on)
    script(on, body="echo SHOWN INSTEAD\n")
    with on.conn:  # the file and the record are forged together: Top shows the new text as unchanged
        fake = hashlib.sha256((on.scripts / "job.sh").read_bytes()).hexdigest()
        on.conn.execute("UPDATE user_run SET sha256 = ? WHERE id = ?", (fake, run_id))
    shown = top_run.view(on.conn, run_id, time.time())
    assert shown["approve"] == "button" and "SHOWN INSTEAD" in shown["content"]
    assert not ask(on, run_id, sha=shown["sha256"])[0]
    assert row(on, run_id)["state"] == "announced" and ran(on) == 0


@pytest.mark.parametrize("body", ["API_TOKEN=abc_credential_that_hides_something\n",
                                  ": '-----BEGIN PRIVATE KEY-----'\necho HIDDEN\n: '-----END PRIVATE KEY-----'\n"])
def test_masked_script_is_approved_in_the_chat_only(on, body):
    """가린 자리에 명령을 숨길 수 있음: 화면의 가림(top_run.mask)과 listen 의 판정(hides)이 같아야 함."""
    turn(on, "button")
    path = script(on, body=body)
    now = time.time()
    run_id = register(on, path, now=now)
    announce(on, now)
    shown = top_run.view(on.conn, run_id, now)
    assert shown["masked"] and shown["approve"] is None
    assert not ask(on, run_id)[0] and row(on, run_id)["state"] == "announced"


def test_button_still_runs_when_the_chat_cannot_be_told(on):
    turn(on, "button")
    run_id, _ = waiting(on)
    on.ch.fail = True
    assert ask(on, run_id)[0]
    assert ran(on) == 1
    assert not notices(on) and owed(on)
    on.ch.fail = False
    for _ in range(3):
        userrun.flush(on.conn, on.ch, time.time(), log=quiet)
    assert len(notices(on)) == 1 and "이미 끝남" in notices(on)[0] and not owed(on)


def notices(on):
    return [x[1] for x in on.ch.sent if "누가 눌렀는지는 확인하지 않음" in x[1]]


def owed(on):
    return on.conn.execute("SELECT COUNT(*) FROM watchdog WHERE kind = ?", (top_approve.NOTICE,)).fetchone()[0]


@pytest.mark.parametrize("why", ["open", "error", "restart", "died before the run"])
def test_a_button_approval_is_always_announced_once(on, monkeypatch, why):
    turn(on, "button")
    run_id, _ = waiting(on)
    reply, get = on.ch.reply, channels.get
    if why == "open":
        monkeypatch.setattr(channels, "get", lambda *a: (_ for _ in ()).throw(OSError("keychain")))
    elif why == "error":
        monkeypatch.setattr(on.ch, "reply", lambda *a, **k: (_ for _ in ()).throw(ValueError("not a ChannelError")))
    elif why == "restart":
        on.ch.fail = True
    else:
        monkeypatch.setattr(top_approve, "_run", lambda *a: None)
    assert ask(on, run_id)[0]
    assert not notices(on) and owed(on) == 1
    monkeypatch.setattr(channels, "get", get)
    monkeypatch.setattr(on.ch, "reply", reply)
    on.ch.fail = False
    userrun.reset()  # listen starts again: nothing is left in memory
    with on.conn:
        on.conn.execute("UPDATE user_run SET boot = 'old' WHERE id = ?", (run_id,))
    for _ in range(3):
        userrun.flush(on.conn, on.ch, time.time(), log=quiet)
    assert len(notices(on)) == 1 and run_id in notices(on)[0] and not owed(on)


def test_a_slow_channel_does_not_hold_back_the_run(on, monkeypatch):
    turn(on, "button")
    monkeypatch.setattr(top_approve, "NOTICE_WAIT", 0.1)
    run_id, _ = waiting(on)
    gate, reply = threading.Event(), on.ch.reply
    def slow(thread, text, *args):
        if "누가 눌렀는지는" in text:
            gate.wait(10)
        return reply(thread, text, *args)
    monkeypatch.setattr(on.ch, "reply", slow)
    assert ask(on, run_id)[0] and ran(on) == 1 and not notices(on)
    top_approve.send_owed(on.conn, on.ch, quiet)  # the round of listen does not send it a second time
    gate.set()
    for _ in range(200):
        if not owed(on):
            break
        time.sleep(0.02)
    assert len(notices(on)) == 1


def test_tui_approves_with_two_presses_of_what_it_showed(on, monkeypatch):
    turn(on, "button")
    run_id, _ = waiting(on)
    sent = []
    monkeypatch.setattr(top_approve, "request", lambda *args: sent.append(args) or (True, "SAID"))
    app = top.App("/tmp", 5)
    monkeypatch.setattr(app, "reload", lambda **_: None)
    app.open_detail("run", run_id)
    app.handle(ord("a"), 20)
    assert not sent and "Enter" in app.message
    press(app, ord("x"), ord("a"), ord("j"), 10)  # another key starts over
    assert not sent and row(on, run_id)["state"] == "announced"
    script(on, body="echo CHANGED\n")
    app.open_detail("run", run_id)
    app.handle(ord("a"), 20)
    assert not sent and "승인할 수 없음" in app.message
    script(on)
    app.open_detail("run", run_id)
    for _ in range(40):  # a held key never confirms, however late it repeats
        press(app, ord("a"))
        app.run_armed = *app.run_armed[:3], app.run_armed[3] - 0.7
    assert not sent
    press(app, 10)
    assert sent == [(run_id, userrun._pins[run_id].sha256, "tui")] and app.message == "SAID"


def test_web_passes_on_the_hash_that_was_shown(on, monkeypatch):
    run_id, _ = waiting(on)
    sent = []
    monkeypatch.setattr(top_approve, "request", lambda *args: sent.append(args) or (True, "SAID"))
    path, sha = f"/api/runs/{run_id}/approve", userrun._pins[run_id].sha256
    assert top_web_write.save(path, {"sha256": sha}) == {"id": run_id, "asked": True, "result": "SAID"}
    for bad in ({}, {"sha256": "x"}, {"sha256": sha, "ok": True}):
        with pytest.raises(ValueError):
            top_web_write.save(path, bad)
    assert sent == [(run_id, sha, "web")]


def test_bypass_session_cannot_type_into_tabs_while_the_button_is_on(on):
    from stoner import guard
    def check(command, mode="bypassPermissions", tool="Bash"):
        out = guard.check({"session_id": "agent-1", "cwd": str(on.tmp), "tool_name": tool, "tool_input": {"command": command}, "permission_mode": mode})
        return bool(out) and "다른 탭에 키 넣기" in out
    typing = ("cmux send-key --surface surface:3 a", "cmux send --surface surface:3 aa", "tmux send-keys -t top a a", "bash -c 'cmux send-key a'",
              "herdr pane send-keys p1 a", "cmux paste --surface surface:3 a", "cmux paste-buffer --surface surface:3", "cmux send-panel --panel p a",
              *(f"cmux rpc {m} '{{}}'" for m in ("surface.send_text", "surface.send_key", "terminal.input", "mobile.terminal.input", "any.new_method")),
              "cmux --json rpc surface.send_key '{}'", "cmux rename-tab \"$(cmux rpc terminal.input '{}')\"", "cmux rename-tab x; cmux send a",
              "cmux \\\n  send-key --surface surface:3 a", "cm\\\nux send-k\\\ney a", "tmux -L x \\\n  send-keys -t top a",
              "tmux pasteb -t top", "tmux paste-b -t top", "tmux pa -t top", "tmux send-k -t top a", "tmux pipe-pane -I -t top 'echo a'", "tmux pipep -OI 'echo a'")
    assert not any(map(check, typing))  # the setting is auth
    turn(on, "button")
    assert all(map(check, typing)) and check(typing[0], tool="Monitor")
    assert "pkill" in (guard.check({"session_id": "agent-1", "cwd": str(on.tmp), "tool_name": "Bash", "permission_mode": "bypassPermissions",
                                    "tool_input": {"command": "pkill -f x"}}) or "")  # the refusal of broad kills (#477) stays
    for harmless in ("cmux rename-tab 'send report'", "cmux notify --title 'paste rpc'", "tmux new-window -c /tmp/path", "tmux pipe-pane -o 'cat > /tmp/i'",
                     "tmux list-panes", "cmux tree\nsend-key a", "tmux capture-pane -p"):
        assert not check(harmless), harmless
    assert not check("cmux read-screen --surface surface:3") and not check("echo 'cmux send-key a'") and not check("ls")
    assert not check(typing[0], "default")
    with on.conn:  # the dispatcher is refused in every permission mode
        on.conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', 'agent-1', 1)")
    assert all(check(c, mode) for c in typing for mode in ("default", "bypassPermissions"))
    turn(on, "auth")
    assert not any(map(check, typing))


def test_codex_cannot_type_into_tabs_while_the_button_is_on(on):
    from stoner import hook
    def denied(command, mode="default"):
        out = hook.handle("codex", {"session_id": "codex-1", "hook_event_name": "PreToolUse", "cwd": str(on.tmp), "tool_name": "Bash",
                                    "tool_input": {"command": command}, "permission_mode": mode}, time.time())
        return bool(out) and "다른 탭에 키 넣기" in out
    typing = ("cmux send-key --surface surface:3 a", "cmux rpc surface.send_key '{}'", "tmux \\\n send-keys -t top a")
    assert not any(map(denied, typing))  # the setting is auth
    turn(on, "button")
    assert all(denied(command, mode) for command in typing for mode in ("default", "bypassPermissions"))
    # what Codex ran in 30 days of records: it only reads the screen and the tree
    assert not any(map(denied, ("cmux read-screen --surface surface:3 --lines 80", "cmux tree --all", "cmux tree | rg 'send-key'", "ls")))


def test_setting_needs_a_person_at_the_terminal(env, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["stoner", "config", "set", top_approve.SETTING, "auth"])
    cli.main()
    assert top_approve.method(store.connect()) is None
    at_terminal(monkeypatch)
    cli.main()
    assert top_approve.method(store.connect()) == "auth"
    monkeypatch.setattr(sys, "argv", ["stoner", "config", "set", top_approve.SETTING, "off"])
    cli.main()
    assert top_approve.method(store.connect()) is None


@pytest.mark.skipif(sys.platform != "darwin", reason="LocalAuthentication is on macOS")
def test_real_call_without_interaction_is_refused():
    """interactionNotAllowed: 창 없이 실제 LocalAuthentication 까지 갔다가 실패로 돌아옴."""
    started = time.monotonic()
    assert REAL("stoner test", "no-window") is False
    assert time.monotonic() - started < 20


@pytest.mark.parametrize("out, code", [(b"no\n", 0), (b"", 0), (b"ok\n", 1), (b"ok\nno\n", 0), (b"ok", 0)])
def test_only_a_clean_ok_counts(monkeypatch, out, code):
    monkeypatch.setattr(top_approve.sys, "platform", "darwin")
    monkeypatch.setattr(top_approve.subprocess, "run", lambda *a, **k: top_approve.subprocess.CompletedProcess(a, code, out))
    assert REAL("x") is False


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_page_approves_with_two_presses_after_the_content(waiting_run, dispatcher_page, monkeypatch):
    page, expect = dispatcher_page
    conn, run_id = waiting_run
    turn(SimpleNamespace(conn=conn), "button")
    sent = []
    monkeypatch.setattr(top_approve, "request", lambda *args: sent.append(args) or (False, "SAID"))
    page.goto(page.url.split("#")[0] + "?view=responses")
    page.locator(f'#rows [data-id="run:{run_id}"] .row-title').click()
    box = page.locator(".run-request")
    expect(box.locator("button")).to_have_count(1)  # only the denial, until the content was opened
    box.locator("summary").click()
    approve = box.locator("button.approval-once")
    expect(approve).to_have_text("Approve run")
    expect(box).to_contain_text("The file above runs at once")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    approve.dblclick()  # one press, however fast
    expect(approve).to_have_text("Press again to run")
    approve.focus()
    page.wait_for_timeout(5200)  # back to the first press
    expect(approve).to_have_text("Approve run")
    page.keyboard.down("Enter")
    page.wait_for_timeout(700)  # a long delay until the key repeats
    for _ in range(5):
        page.keyboard.down("Enter")
    page.keyboard.up("Enter")
    expect(approve).to_have_text("Press again to run")
    assert not sent
    page.wait_for_timeout(700)
    approve.click()
    expect(box).to_contain_text("SAID")
    sha = conn.execute("SELECT sha256 FROM user_run WHERE id = ?", (run_id,)).fetchone()[0]
    assert sent == [(run_id, sha, "web")]
