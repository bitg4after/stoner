"""herdr 서버가 다시 켜질 때 처음 띄운 옵션으로 되살림 (herdr_resume). 실제 herdr 는 부르지 않음."""
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from stoner import agents, guard_exception, herdr_resume, ingress, launchcheck, mailbox, proc, store, tabs

SID = "aaaaaaaa-1111-4111-8111-111111111111"
NEW = "bbbbbbbb-1111-4111-8111-111111111111"


@pytest.fixture
def conn(monkeypatch, tmp_path):
    monkeypatch.setattr(agents, "_claude_live", lambda skipped=None, **_: {})
    monkeypatch.setattr(ingress.shutil, "which", lambda name, **_: f"/bin/{name}")
    c = store.connect()
    yield c
    c.close()


@pytest.fixture(autouse=True)
def codex(monkeypatch):
    """Codex 프로세스 목록. 처음에는 아무도 대화를 쥐고 있지 않음."""
    class Codex:
        live, command, ours, others = {}, "", True, []

        def hold(self, command, ours):
            self.live, self.command, self.ours = None if command is None else {SID: 77}, command or "", ours
    state = Codex()
    state.others = []
    monkeypatch.setattr(agents, "_codex_live", lambda: state.live)
    monkeypatch.setattr(herdr_resume, "_command", lambda pid: state.command)
    monkeypatch.setattr(herdr_resume, "_by_stoner", lambda pid: state.ours)
    monkeypatch.setattr(herdr_resume, "_commands", lambda: [(n, c) for n, c in enumerate(state.others, 900)])
    return state


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "work"   # tmp_path 는 stoner 데이터 폴더를 품어서 권한 생략 폴더로 승인되지 않음
    path.mkdir()
    return path


def worker(conn, folder, engine="claude", sid=SID, **options):
    with conn:
        store.insert_session(conn, sid, engine, "1", ["herdr"], str(folder), None, time.time())
        tabs.record_work(conn, sid, time.time(), "일", engine=engine, cwd=str(folder), launcher="herdr",
                         options=herdr_resume.options(ingress.LaunchProfile(engine, **options)))


def approve(conn, folder, mode="auto"):
    with conn:
        store.set_setting(conn, ingress.WORKER_BYPASS, json.dumps([str(folder)]))
        store.approve_setting(conn, ingress.WORKER_BYPASS)
        store.set_setting(conn, ingress.WORKER_PERMISSION_MODE, mode)


def argv(conn):
    return herdr_resume.plan(conn, SID)[2]


@pytest.mark.parametrize("mode", ["auto", "explicit"])
def test_claude_returns_with_the_options_it_was_launched_with(conn, folder, mode):
    """herdr 는 `claude --resume <ID>` 만 실행해서 모델·강도·권한 모드가 빠진 채 살아났음."""
    worker(conn, folder, model="sonnet", effort="high", bypass=True)
    approve(conn, folder, mode)
    args = argv(conn)
    assert args[:2] == ["env", "STONER_HOOK_DECIDE=1"] and args[2].endswith("/claude")
    assert args[3:] == ["--model", "sonnet", "--effort", "high", "--resume", SID, "--name", "일", *ingress.CLAUDE_BYPASS_ARGS]


def test_codex_returns_with_its_options(conn, folder):
    worker(conn, folder, "codex", model="gpt-6.3-astra", effort="low", bypass=True)
    approve(conn, folder)
    args = argv(conn)
    assert args[:2] == ["env", f"STONER_LAUNCH_ID={SID}"] and args[2].endswith("/codex") and args[3:] == [
        "resume", "--model", "gpt-6.3-astra", "-c", 'model_reasoning_effort="low"', *ingress.CODEX_BYPASS_ARGS, SID]


@pytest.mark.parametrize("case", ["launched without", "never approved", "approval withdrawn", "changed without approval", "guarded", "other folder"])
def test_permission_prompts_are_skipped_only_if_launched_so_and_still_approved(conn, folder, case):
    worker(conn, folder, bypass=case != "launched without")
    (folder.parent / "other").mkdir()
    if case != "never approved":
        approve(conn, folder.parent / "other" if case == "other folder" else folder)
    with conn:
        if case == "approval withdrawn":
            store.set_setting(conn, ingress.WORKER_BYPASS, "")
        elif case == "changed without approval":  # 다른 세션이 목록만 고침
            store.set_setting(conn, ingress.WORKER_BYPASS, json.dumps([str(folder), str(folder / "sub")]))
        elif case == "guarded":
            conn.execute("INSERT INTO session_guard VALUES (?, 'x', 1)", (SID,))
    assert "bypassPermissions" not in argv(conn)


ASK = ["--ask-for-approval", "on-request", "--sandbox", "workspace-write"]


@pytest.mark.parametrize("case", ["approval withdrawn", "unreadable record", "guarded", "launched without"])
def test_codex_is_told_to_ask_because_it_restores_the_saved_policy(conn, folder, case):
    """Codex 는 대화에 저장된 승인 정책(never)을 재개 때 이어받음: 생략 옵션을 빼기만 하면 확인 없이 돎."""
    worker(conn, folder, "codex", bypass=case != "launched without")
    approve(conn, folder)
    with conn:
        if case == "approval withdrawn":
            store.set_setting(conn, ingress.WORKER_BYPASS, "")
        elif case == "unreadable record":
            conn.execute("UPDATE spawned_work SET options = '{'")
        elif case == "guarded":
            conn.execute("INSERT INTO session_guard VALUES (?, 'x', 1)", (SID,))
    args = argv(conn)
    assert "never" not in args and (args[-5:-1] == ASK) == (case != "launched without")


@pytest.mark.parametrize("held", ["daemon", "unknown"])
def test_codex_held_by_a_daemon_is_not_resumed_once_prompts_must_return(conn, folder, codex, held):
    """데몬이 쥔 대화는 명시한 승인 정책을 무시할 수 있음 (다른 화면이 붙어 있거나 턴이 도는 중)."""
    worker(conn, folder, "codex", bypass=True)
    codex.hold(None if held == "unknown" else "codex app-server --listen unix://", ours=True)
    with pytest.raises(herdr_resume.NotResumed):
        argv(conn)
    approve(conn, folder)
    if held == "daemon":
        assert "never" in argv(conn)   # 여전히 승인된 폴더: 데몬이 쥔 그대로 이어도 같은 권한


def test_codex_held_by_a_daemon_someone_else_started_is_not_resumed(conn, folder, codex):
    worker(conn, folder, "codex")
    codex.hold("codex app-server --listen unix://", ours=False)
    with pytest.raises(herdr_resume.NotResumed):
        argv(conn)
    codex.hold("codex app-server --listen unix://", ours=True)
    assert argv(conn)[-1] == SID


@pytest.mark.parametrize("command, daemon", [
    ("/opt/homebrew/bin/codex app-server --listen unix://", True), ("codex -c a=b app-server", True),
    ("codex resume --model x", False), ("/bin/codex -c a=b fix the codex app-server please", False), ("", False)])
def test_daemon_is_told_from_a_tab_by_its_command(conn, folder, codex, monkeypatch, command, daemon):
    monkeypatch.setattr(herdr_resume, "WAIT_SEC", 0)
    worker(conn, folder, "codex")
    codex.hold(command, ours=True)
    if daemon:
        assert argv(conn)[-1] == SID
    else:
        with pytest.raises(herdr_resume.NotResumed):
            argv(conn)


def test_codex_open_in_another_tab_is_not_resumed_twice(conn, folder, codex, monkeypatch):
    """herdr 가 사람이 연 탭에 워커 대화를 `codex resume <ID>` 로 먼저 엶."""
    monkeypatch.setattr(herdr_resume, "WAIT_SEC", 0)
    worker(conn, folder, "codex")
    codex.hold("codex app-server --listen unix://", ours=True)
    codex.others.append(f"node /opt/homebrew/bin/codex resume {SID}")
    with pytest.raises(herdr_resume.NotResumed):
        argv(conn)
    codex.others[:] = [f"node /opt/homebrew/bin/codex resume {NEW}", f"python stoner resume-tab {SID}"]
    assert argv(conn)[-1] == SID


def test_claude_still_ending_is_waited_for(conn, folder):
    """서버가 곧바로 다시 켜지면 옛 프로세스가 아직 끝나는 중이라 거절하고 끝났음."""
    worker(conn, folder)
    old = subprocess.Popen(["sleep", "1"])
    with conn:
        conn.execute("UPDATE agent_session SET pid = ?, pid_start_id = ?", (old.pid, proc.start_id(old.pid)))
    assert "--resume" in argv(conn)
    old.wait()


def test_reused_pid_does_not_block_a_resume(conn, folder, monkeypatch):
    monkeypatch.setattr(herdr_resume, "WAIT_SEC", 0)
    worker(conn, folder)
    with conn:
        conn.execute("UPDATE agent_session SET pid = ?, pid_start_id = ?", (os.getpid(), proc.start_id(os.getpid())))
    with pytest.raises(herdr_resume.NotResumed):
        argv(conn)
    with conn:
        conn.execute("UPDATE agent_session SET pid_start_id = 'before the reboot'")
    assert "--resume" in argv(conn)


@pytest.mark.parametrize("state", ["completed", "declined", "failed", "submitted", "accepted"])
@pytest.mark.parametrize("assigned", [True, False])
def test_worker_with_only_finished_work_stays_closed(conn, folder, state, assigned):
    worker(conn, folder)
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value=SID, body="일", now=time.time())
        conn.execute("UPDATE message SET state = ? WHERE id = ?", (state, mid))
        conn.execute("UPDATE spawned_work SET handoff_id = ?", (mid,))
        conn.execute("DELETE FROM assignment")
        if assigned:
            conn.execute("INSERT INTO assignment (task_id, epoch, session_id, handoff_id, assigned_at, ended_at) VALUES (1, 1, ?, ?, 1, ?)",
                         (SID, mid, 2 if state in tabs.FINISHED_STATES else None))
    if state in tabs.FINISHED_STATES:
        with pytest.raises(ValueError, match="끝난"):
            argv(conn)
        with conn:
            conn.execute("INSERT INTO assignment (task_id, epoch, session_id, assigned_at) VALUES (2, 1, ?, 3)", (SID,))
    assert "--resume" in argv(conn)


@pytest.mark.parametrize("raw", [None, "", "{", "[]", "3", '{"engine":"codex","model":null,"effort":null,"bypass":true}',
                                 '{"engine":"claude","model":"x y","effort":"high","bypass":true}',
                                 '{"engine":"claude","model":"opus","effort":"max","bypass":true}',
                                 '{"engine":"claude","bypass":true}'])
def test_unreadable_record_means_defaults_with_prompts(conn, folder, raw):
    worker(conn, folder, bypass=True)
    approve(conn, folder)
    with conn:
        conn.execute("UPDATE spawned_work SET options = ?", (raw,))
    args = argv(conn)
    assert "bypassPermissions" not in args and args[3:7] == ["--model", "opus", "--effort", "medium"]


def test_bypass_must_be_exactly_true(conn, folder):
    worker(conn, folder)
    approve(conn, folder)
    with conn:
        conn.execute("UPDATE spawned_work SET options = ?", ('{"engine":"claude","model":"opus","effort":null,"bypass":"no"}',))
    assert "bypassPermissions" not in argv(conn)


@pytest.mark.parametrize("case", ["unknown", "closed", "taken over", "alive", "listed", "unreadable list", "no folder"])
def test_not_resumed_when_it_should_not_run(conn, folder, monkeypatch, case):
    monkeypatch.setattr(herdr_resume, "WAIT_SEC", 0)
    if case != "unknown":
        worker(conn, folder)
    with conn:
        if case == "closed":
            conn.execute("UPDATE spawned_work SET closed_at = 1")
        elif case == "taken over":
            conn.executemany("INSERT INTO assignment (task_id, epoch, session_id, assigned_at, ended_at) VALUES (1, ?, ?, 1, ?)",
                             [(1, SID, 2), (2, NEW, None)])
        elif case == "alive":
            conn.execute("UPDATE agent_session SET pid = ?", (os.getpid(),))
    if case == "listed":
        monkeypatch.setattr(agents, "_claude_live", lambda skipped=None, **_: {SID: 1})
    elif case == "unreadable list":
        monkeypatch.setattr(agents, "_claude_live", lambda skipped=None, **_: skipped.append("x") or {})
    elif case == "no folder":
        folder.rmdir()
    with pytest.raises(ValueError):
        argv(conn)


def dispatcher(conn, folder, sid=SID):
    with conn:
        store.insert_session(conn, sid, "claude", "1", ["herdr"], str(folder), None, time.time())
        conn.execute("INSERT INTO spawned_session (session_id, spawned_at) VALUES (?, ?)", (sid, time.time()))
        ingress.assign(conn, sid, time.time(), spawned=True)


def test_dispatcher_returns_only_while_it_still_holds_the_role(conn, folder):
    """그새 새 디스패처가 떴는데 옛 디스패처도 살아나면 둘이 됨."""
    approve(conn, folder)
    dispatcher(conn, folder)
    args = argv(conn)
    assert args[1:] == ["--model", "opus", "--effort", "medium", "--resume", SID]  # 디스패처는 권한 확인을 생략하지 않음
    dispatcher(conn, folder, NEW)
    with pytest.raises(ValueError, match="디스패처"):
        argv(conn)


def test_agents_cannot_call_it(conn, folder, monkeypatch):
    """세션이 자기 셸에서 불러 권한 확인 없는 세션을 얻지 못하게."""
    worker(conn, folder, bypass=True)
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    for name in guard_exception.agent_markers():
        monkeypatch.delenv(name)
    monkeypatch.setattr(herdr_resume.os, "execvp", lambda *a: pytest.fail("ran"))
    with pytest.raises(ValueError, match="터미널"):
        herdr_resume.run(conn, SID)
    from stoner import userrun
    monkeypatch.setattr(userrun, "at_terminal", lambda: True)
    monkeypatch.setenv("CLAUDECODE", "1")
    with pytest.raises(ValueError, match="CLAUDECODE"):
        herdr_resume.run(conn, SID)
    monkeypatch.delenv("CLAUDECODE")
    monkeypatch.delenv("HERDR_ENV")
    with pytest.raises(ValueError, match="herdr"):
        herdr_resume.run(conn, SID)


def test_run_changes_folder_and_leaves_its_tab_for_the_listener(conn, folder, monkeypatch):
    worker(conn, folder)
    monkeypatch.setattr(guard_exception, "blocker", lambda: None)
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p4")
    ran, here = [], os.getcwd()
    monkeypatch.setattr(herdr_resume.os, "execvp", lambda exe, args: ran.append((exe, args[-1], os.getcwd())))
    try:
        herdr_resume.run(conn, SID)
    finally:
        os.chdir(here)
    assert ran[0][0] == "env" and os.path.realpath(ran[0][2]) == os.path.realpath(folder)
    left = ingress.launcher_path(SID).with_name(f"{SID}.sh.{os.getpid()}")
    assert herdr_resume.pane_of(left) == "w1:p4"


@pytest.fixture
def tab(monkeypatch):
    """herdr 탭에서 resume-tab 을 부를 수 있는 상태. 실행하려던 명령을 모음."""
    monkeypatch.setattr(guard_exception, "blocker", lambda: None)
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p4")
    ran, here = [], os.getcwd()
    monkeypatch.setattr(herdr_resume.os, "execvp", lambda exe, args: ran.append(args))
    yield ran
    os.chdir(here)


def told(conn):
    return [b for (b,) in conn.execute("SELECT body FROM message WHERE to_value = ? AND sender = 'stoner'", (NEW,))]


def test_second_restart_waits_for_the_resumed_process_to_end(conn, folder, tab):
    """되살린 프로세스가 차례를 쥔 채 늦게 끝나면 두 번째 재시작은 기다리지 않고 거절했음."""
    worker(conn, folder)
    resumed = subprocess.Popen(["sleep", "1"])
    herdr_resume.claim(conn, SID, resumed.pid)
    with conn:
        conn.execute("UPDATE agent_session SET pid = ?, pid_start_id = ?", (resumed.pid, proc.start_id(resumed.pid)))
    herdr_resume.run(store.connect(), SID)
    resumed.wait()
    assert len(tab) == 1 and "--resume" in tab[0]


@pytest.mark.parametrize("case", ["held", "finished"])
def test_notice_never_offers_a_command_that_brings_the_bypass_back(conn, folder, codex, tab, case):
    dispatcher(conn, folder, NEW)
    if case == "held":
        worker(conn, folder, "codex", bypass=True)
        codex.hold("codex app-server", ours=True)
    else:                                          # 다른 까닭으로 안 살려도 명령은 같음
        finished(conn, folder, "codex", bypass=True)
    with pytest.raises(herdr_resume.NotResumed):
        herdr_resume.run(store.connect(), SID)
    body, = told(conn)
    assert f"codex resume {' '.join(ASK)} {SID}" in body and "데몬이 이 대화를 놓은 뒤" in body


@pytest.mark.parametrize("case", ["another tab", "still running"])
def test_notice_has_no_command_while_the_conversation_is_open(conn, folder, tab, monkeypatch, case):
    """따라 하면 같은 대화가 둘이 됨."""
    monkeypatch.setattr(herdr_resume, "WAIT_SEC", 0)
    dispatcher(conn, folder, NEW)
    worker(conn, folder)
    if case == "another tab":
        herdr_resume.claim(conn, SID, os.getppid())
    else:
        with conn:
            conn.execute("UPDATE agent_session SET pid = ? WHERE session_id = ?", (os.getppid(), SID))
    with pytest.raises(herdr_resume.NotResumed):
        herdr_resume.run(store.connect(), SID)
    body, = told(conn)
    assert SID[:8] in body and "--resume" not in body and tab == []


@pytest.mark.parametrize("held_by", ["old process", "claim"])
@pytest.mark.parametrize("change", ["role", "closed", "approval"])
def test_what_changed_while_waiting_counts(conn, folder, tab, monkeypatch, change, held_by):
    """검사를 먼저 하고 10초까지 기다린 뒤 처음 판단대로 실행했음."""
    if change == "role":
        dispatcher(conn, folder)
    else:
        worker(conn, folder, bypass=True)
        approve(conn, folder)
    old = subprocess.Popen(["sleep", "30"])
    if held_by == "claim":
        herdr_resume.claim(conn, SID, old.pid)
    with conn:
        conn.execute("UPDATE agent_session SET pid = ?, pid_start_id = ?", (old.pid, proc.start_id(old.pid)))

    def meanwhile(_):
        if old.poll() is not None:
            return
        with conn:
            if change == "role":
                ingress.assign(conn, NEW, time.time(), spawned=True)
            elif change == "closed":
                conn.execute("UPDATE spawned_work SET closed_at = 1")
            else:
                store.set_setting(conn, ingress.WORKER_BYPASS, "")
        old.kill()
        old.wait()
    monkeypatch.setattr(herdr_resume.time, "sleep", meanwhile)
    if change == "approval":
        herdr_resume.run(store.connect(), SID)
        assert len(tab) == 1 and "bypassPermissions" not in tab[0]
    else:
        with pytest.raises(ValueError, match="디스패처" if change == "role" else "닫은"):
            herdr_resume.run(store.connect(), SID)
        assert tab == []
    assert old.returncode is not None


def test_approval_withdrawn_during_the_last_look_at_codex(conn, folder, codex, tab, monkeypatch):
    """데몬이 쥔 대화를 승인된 것으로 보고 이으려는 순간 승인을 거둠."""
    worker(conn, folder, "codex", bypass=True)
    approve(conn, folder)
    codex.hold("codex app-server", ours=True)
    real = herdr_resume._codex_running

    def look(sid, must_ask):
        found = real(sid, must_ask)
        with conn:
            store.set_setting(conn, ingress.WORKER_BYPASS, "")
        return found
    monkeypatch.setattr(herdr_resume, "_codex_running", look)
    with pytest.raises(herdr_resume.NotResumed):
        herdr_resume.run(store.connect(), SID)
    assert tab == []


@pytest.mark.parametrize("role", ["dispatcher", "goal:x"])
def test_role_holder_returns_even_if_its_handoffs_are_finished(conn, folder, role):
    finished(conn, folder)
    with pytest.raises(herdr_resume.NotResumed):
        argv(conn)
    with conn:
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES (?, ?, 1)", (role, SID))
    assert "--resume" in argv(conn)


def test_replaced_dispatcher_with_finished_work_stays_closed(conn, folder):
    """역할을 넘기면 끝난 handoff 의 주소도 새 디스패처로 바뀌어, 맡은 일이 있었다는 흔적이 메시지에 안 남음."""
    finished(conn, folder)
    with conn:
        conn.execute("UPDATE spawned_work SET handoff_id = (SELECT id FROM message WHERE kind = 'handoff')")
        store.insert_session(conn, NEW, "claude", "1", ["herdr"], str(folder), None, time.time())
        ingress.assign(conn, SID, time.time())
    assert "--resume" in argv(conn)
    with conn:
        ingress.assign(conn, NEW, time.time())
    with pytest.raises(ValueError, match="끝난"):
        argv(conn)


def finished(conn, folder, engine="claude", **options):
    worker(conn, folder, engine, **options)
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value=SID, body="일", now=time.time())
        conn.execute("UPDATE message SET state = 'completed' WHERE id = ?", (mid,))
        conn.execute("UPDATE assignment SET ended_at = 2")
        conn.execute("UPDATE task SET state = 'done', done_at = 2")


def test_finished_worker_leaves_a_way_to_reopen_it(conn, folder, tab):
    """일이 끝난 탭에서 사용자가 대화를 이어 가던 중일 수 있음."""
    dispatcher(conn, folder, NEW)
    finished(conn, folder)
    with pytest.raises(ValueError, match="끝난"):
        herdr_resume.run(store.connect(), SID)
    body, = told(conn)
    assert f"claude --resume {SID}" in body and "놓은 뒤" not in body and tab == []


def test_two_tabs_cannot_open_the_same_conversation(conn, folder, tab, monkeypatch):
    monkeypatch.setattr(herdr_resume, "WAIT_SEC", 0)
    worker(conn, folder)
    first = subprocess.Popen(["sleep", "30"])
    try:
        herdr_resume.claim(conn, SID, first.pid)
        with pytest.raises(ValueError, match="다른 탭"):
            herdr_resume.run(store.connect(), SID)
        assert tab == []
        first.kill()
        first.wait()                               # 그 탭이 끝났으면 다시 열 수 있음
        herdr_resume.run(store.connect(), SID)
        assert len(tab) == 1
    finally:
        first.kill()
        first.wait()


def test_refusal_that_needs_a_decision_reaches_the_dispatcher(conn, folder, codex, monkeypatch):
    dispatcher(conn, folder, NEW)
    worker(conn, folder, "codex")
    codex.hold("codex app-server", ours=False)
    monkeypatch.setattr(guard_exception, "blocker", lambda: None)
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p4")
    monkeypatch.setattr(herdr_resume.os, "execvp", lambda *a: pytest.fail("ran"))
    with pytest.raises(herdr_resume.NotResumed):
        herdr_resume.run(store.connect(), SID)
    body, = conn.execute("SELECT body FROM message WHERE to_value = ? AND sender = 'stoner'", (NEW,)).fetchone()
    assert SID[:8] in body and "codex resume" in body


# ---------- 재개 명령 맡기기 (launchcheck 회차) ----------

@pytest.fixture
def herdr(monkeypatch):
    calls = []
    state = {"ok": True, "calls": calls}

    def run(args, **_):
        calls.append(args)
        return "" if state["ok"] else None
    monkeypatch.setattr(herdr_resume, "run_tool", run)
    return state


def begun(sid, pane="w1:p4", pid=None):
    path = ingress.launcher_path(sid).with_name(f"{sid}.sh.{pid or os.getpid()}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexec x\n" + (f"\n# pane {pane}\n" if pane else ""))
    return path


def test_script_notes_the_tab_it_really_runs_in(conn, tmp_path, monkeypatch):
    fake = tmp_path / "claude"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    monkeypatch.setattr(ingress.shutil, "which", lambda name, **_: str(fake))
    for sid, env, pane in ((SID, {"HERDR_PANE_ID": "w3:pA"}, "w3:pA"), (NEW, {}, None)):
        subprocess.run(["sh", str(ingress.write_launcher(sid, str(tmp_path), "일", worker=True))], env={"PATH": "/usr/bin:/bin", **env}, check=True)
        left, = Path(ingress.launcher_path(sid).parent).glob(f"{sid}.sh.*")
        assert herdr_resume.pane_of(left) == pane


def test_registered_session_gets_its_resume_command_until_herdr_accepts(conn, folder, herdr):
    path = begun(SID)
    launchcheck.check(conn, time.time())
    assert herdr["calls"] == [] and path.exists()         # 세션이 아직 등록되지 않음
    worker(conn, folder)
    herdr["ok"] = False
    launchcheck.check(conn, time.time())
    assert path.exists()                                  # herdr 가 아직 에이전트를 못 알아봄
    herdr["ok"] = True
    launchcheck.check(conn, time.time())
    assert not path.exists() and herdr["calls"][-1] == [
        "herdr", "pane", "report-agent-session", "w1:p4", "--source", "stoner", "--agent", "claude", "--agent-session-id", SID,
        "--", "stoner", "resume-tab", SID]
    launchcheck.check(conn, time.time())
    assert len(herdr["calls"]) == 2


def test_codex_tabs_keep_their_own_conversations(conn, folder, herdr):
    """공유 데몬의 hook 은 늘 첫 탭을 가리킴 → 탭은 실행 파일이 적은 값으로, 대화는 그 기동이 이어진 세션으로."""
    for launch, real, pane in (("launch-a", SID, "w1:p1"), ("launch-b", NEW, "w1:p2")):
        worker(conn, folder, "codex", real)
        with conn:
            store.insert_session(conn, launch, "codex", None, "", "/tmp", None, 1)
            conn.execute("UPDATE agent_session SET continued_in = ? WHERE session_id = ?", (real, launch))
        begun(launch, pane)
    launchcheck.check(conn, time.time())
    assert sorted((c[3], c[-1]) for c in herdr["calls"]) == [("w1:p1", SID), ("w1:p2", NEW)]


@pytest.mark.parametrize("case", ["outside herdr", "process gone", "closed", "gave up"])
def test_nothing_is_left_behind_when_there_is_nothing_to_mark(conn, folder, herdr, case):
    worker(conn, folder)
    gone = subprocess.Popen(["true"])
    gone.wait()
    path = begun(SID, None if case == "outside herdr" else "w1:p4", gone.pid if case == "process gone" else None)
    herdr["ok"] = False
    with conn:
        if case == "closed":
            conn.execute("UPDATE spawned_work SET closed_at = 1")
    launchcheck.check(conn, time.time() + (launchcheck.MARK_SEC + 1 if case == "gave up" else 0))
    assert not path.exists() and herdr["calls"] == []


# ---------- 다시 띄우기(launchcheck)와 되살리기가 같은 워커를 둘로 만들지 않음 ----------

def launched(conn, folder, *, registered):
    """herdr 에 띄운 지 5초 만에 끝난 워커. registered: 세션 시작이 기록됐는지."""
    now = time.time()
    with conn:
        mid = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value=SID, body="일", now=now)
        tabs.record_work(conn, SID, now, "일", engine="claude", cwd=str(folder), launcher="herdr", handoff_id=mid,
                         options=herdr_resume.options(ingress.LaunchProfile("claude")))
        if registered:
            store.insert_session(conn, SID, "claude", "1", ["herdr"], str(folder), None, now)
    gone = subprocess.Popen(["true"])
    gone.wait()
    begun(SID, pid=gone.pid)
    return now + 5


@pytest.mark.parametrize("registered", [True, False])
def test_exactly_one_of_relaunch_and_resume_applies(conn, folder, herdr, monkeypatch, registered):
    now, spawned = launched(conn, folder, registered=registered), []
    monkeypatch.setattr(launchcheck, "_unusable", lambda tool: None)
    monkeypatch.setattr(ingress, "spawn", lambda *a, **k: spawned.append(a[1]))
    launchcheck.check(conn, now)
    assert spawned == ([] if registered else [SID])
    if registered:
        assert "--resume" in argv(conn)
    else:
        with pytest.raises(ValueError):
            argv(conn)


def test_worker_moved_to_cmux_is_not_resumed_in_its_old_herdr_tab(conn, folder, herdr, monkeypatch):
    monkeypatch.setattr(herdr_resume, "WAIT_SEC", 0)
    now = launched(conn, folder, registered=False)
    monkeypatch.setattr(launchcheck, "_unusable", lambda tool: None)
    monkeypatch.setattr(ingress, "spawn", lambda *a, **k: None)
    launchcheck.check(conn, now)
    with conn:   # cmux 에서 시작해 등록됨
        store.insert_session(conn, SID, "claude", "1", ["cmux"], str(folder), os.getppid(), now)
    with pytest.raises(herdr_resume.StillOpen):
        argv(conn)


def test_worker_moved_to_cmux_is_not_registered_with_its_old_herdr_tab(conn, folder, herdr, monkeypatch):
    """첫 탭의 번호가 남으면 그 탭에 그새 뜬 다른 에이전트와 엮임."""
    now = launched(conn, folder, registered=False)
    monkeypatch.setattr(launchcheck, "_unusable", lambda tool: None)
    monkeypatch.setattr(ingress, "spawn", lambda *a, **k: None)
    launchcheck.check(conn, now)
    target = launchcheck.retry_path(SID)
    assert "exec x" in target.read_text()
    moved = target.rename(target.with_name(f"{target.name}.{os.getpid()}"))   # cmux 에서 시작해 등록됨
    with conn:
        store.insert_session(conn, SID, "claude", "1", ["cmux"], str(folder), os.getpid(), now)
    launchcheck.check(conn, now + 5)
    assert herdr["calls"] == [] and not moved.exists()


@pytest.mark.parametrize("pane", ["w1:p4", None])
def test_a_line_in_the_prompt_is_not_taken_for_the_tab(pane):
    path = ingress.launcher_path(SID)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "#!/bin/sh\nexec claude '일\n# pane w9:p9\n끝'\n"
    path.write_text(body + (f"\n# pane {pane}\n" if pane else ""))
    assert herdr_resume.pane_of(path) == pane
    herdr_resume.forget_pane(path)
    assert path.read_text().rstrip("\n") == body.rstrip("\n") and herdr_resume.pane_of(path) is None
