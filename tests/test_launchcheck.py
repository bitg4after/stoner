"""띄운 작업 세션이 시작하지 않으면 cmux 로 한 번만 다시 띄움 (launchcheck). 가짜 herdr·cmux·claude 만 씀."""
import subprocess
import time

import pytest

from stoner import assignment, ingress, launchcheck, lease_failover, store, unstarted
from tests.test_launch_probe import OFF, disp, real_spawn, tool  # noqa: F401

HERDR = """case "$1 $2" in "workspace list") echo '{"result":{"workspaces":[]}}';;
"pane run") %s;; *) echo '{"result":{"tab":{"tab_id":"t"},"root_pane":{"pane_id":"p"}}}';; esac"""
SILENT = HERDR % "exit 0"             # 명령은 성공했는데 셸이 실행 파일을 돌리지 않음
RUNS = HERDR % 'shift 3; sh -c "$1"'
CMUX = """case "$1" in ping) echo PONG;; --json) echo '{}';; new-workspace) while [ $# -gt 1 ]; do shift; done; %s;; esac"""
CMUX_RUNS = CMUX.replace("while [ $# -gt 1 ]; do shift; done; %s", 'eval "sh \\"\\${$#}\\""')
CMUX_SILENT = CMUX % ":"


@pytest.fixture
def box(tool, real_spawn, tmp_path):  # noqa: F811
    """(conn, tool, 에이전트가 시작된 기록 파일)."""
    ran = tmp_path / "ran"
    tool("claude", f'echo "$@" >> {ran}')
    return real_spawn, tool, ran


def hand(conn, now):
    mid, report = ingress.handoff_new(conn, "disp", "", "일", now, sender_verified=True)
    sid, = conn.execute("SELECT to_value FROM message WHERE id = ?", (mid,)).fetchone()
    return mid, sid, report


def settle(sid):
    if launch := ingress._LAUNCHES.get(sid):
        launch[0].wait(10)


def starts(ran):
    return ran.read_text().count("--session-id") if ran.exists() else 0


def events(conn):
    return [b for (b,) in conn.execute("SELECT body FROM message WHERE kind = 'event' AND sender = 'stoner' ORDER BY created_at")]


def test_worker_that_never_began_is_started_once_in_cmux(box):
    """herdr 명령이 성공으로 끝나서 맡긴 것으로 기록됐는데, 탭에서는 아무것도 돌지 않았음."""
    conn, tool, ran = box
    tool("herdr", SILENT)
    tool("cmux", CMUX_RUNS)
    now = time.time()
    mid, sid, report = hand(conn, now)
    assert "기동 요청" in report and starts(ran) == 0
    assert launchcheck.check(conn, now + 10) == [] and starts(ran) == 0  # 아직 기다림
    assert launchcheck.check(conn, now + 40) == []
    settle(sid)
    assert starts(ran) == 1 and f"--session-id {sid}" in ran.read_text()  # 같은 세션 → handoff·배정이 그대로 이어짐
    assert conn.execute("SELECT launcher FROM spawned_work WHERE session_id = ?", (sid,)).fetchone() == ("cmux",)
    assert "30초" not in events(conn)[0] and "40초" in events(conn)[0] and "cmux" in events(conn)[0]
    assert conn.execute("SELECT count(*) FROM assignment WHERE ended_at IS NULL").fetchone() == (1,)
    first = ingress.launcher_path(sid)
    assert subprocess.run(["sh", str(first)], capture_output=True).returncode and starts(ran) == 1  # 늦게 뜬 herdr 탭


def test_late_first_tab_wins_and_nothing_is_started_twice(box, monkeypatch):
    """도구에 묻는 사이에 herdr 탭이 시작함: 이름 바꾸기에 져서 cmux 로 띄우지 않음."""
    conn, tool, ran = box
    tool("herdr", SILENT)
    tool("cmux", CMUX_RUNS)
    now = time.time()
    _, sid, _ = hand(conn, now)
    path = ingress.launcher_path(sid)
    monkeypatch.setattr(launchcheck, "state", lambda s: ("waiting", path))
    subprocess.run(["sh", str(path)], check=True)
    assert launchcheck.check(conn, now + 40) == []
    assert starts(ran) == 1 and launchcheck.reason(conn, sid) == "" and events(conn) == []


def test_two_tabs_on_one_script_start_one_agent(box):
    """실행 파일 하나를 여러 셸이 동시에 돌려도 하나만 시작함."""
    conn, tool, ran = box
    for n in range(20):
        path = ingress.write_launcher(f"race{n}", "/tmp", "일", worker=True)
        shells = [subprocess.Popen(["sh", str(path)]) for _ in range(4)]
        assert [p.wait(10) for p in shells].count(0) == 1
        assert starts(ran) == n + 1


def test_running_agent_without_a_record_is_left_alone(box):
    """시작 창에 멈춘 세션: 프로세스가 있으므로 다시 띄우지 않음 (unstarted 가 화면과 함께 알림)."""
    conn, tool, ran = box
    tool("herdr", SILENT)
    tool("cmux", CMUX_RUNS)
    now = time.time()
    _, sid, _ = hand(conn, now)
    path = ingress.launcher_path(sid)
    agent = subprocess.Popen(["sleep", "30"])
    begun = path.rename(path.with_name(f"{path.name}.{agent.pid}"))
    try:
        assert launchcheck.state(sid) == ("running", begun)
        assert launchcheck.check(conn, now + 40) == [] and launchcheck.reason(conn, sid) == ""
    finally:
        agent.kill()
        agent.wait()
    alert, = launchcheck.check(conn, now + 50)  # 그 뒤 herdr 서버가 죽어 함께 끝남: 얼마나 일했는지 모르므로 알리기만
    settle(sid)
    assert "기록 없이 끝남" in alert.text and starts(ran) == 0 and launchcheck.reason(conn, sid) == ""


def test_both_tools_failing_wakes_the_dispatcher_once(box):
    conn, tool, ran = box
    tool("herdr", SILENT)
    tool("cmux", CMUX_SILENT)
    now = time.time()
    mid, sid, _ = hand(conn, now)
    assert launchcheck.check(conn, now + 40) == []
    settle(sid)
    assert launchcheck.check(conn, now + 80) == []   # cmux 탭이 뜨기를 기다림
    alert, = launchcheck.check(conn, now + 40 + launchcheck.GIVE_UP_SEC)
    assert "herdr" in alert.text and "cmux" in alert.text and alert.message_id == mid
    body, priority = conn.execute("SELECT body, priority FROM message WHERE body LIKE '%시작하지 않음%supersedes%'").fetchone()
    assert priority == "wake" and f"#{mid}" in body
    later = now + 60 + 2 * launchcheck.GIVE_UP_SEC
    assert launchcheck.check(conn, later) == [] and unstarted.find(conn, later, untold=True) == []  # 한 번만
    assert launchcheck.state(sid) == ("unknown", None) and starts(ran) == 0                          # 늦게 시작하지도 못함


def test_cmux_off_keeps_waiting_for_the_first_tab_then_gives_up(box):
    conn, tool, ran = box
    tool("herdr", SILENT)
    tool("cmux", "echo 'Error: Socket not found' >&2; exit 1")
    now = time.time()
    _, sid, _ = hand(conn, now)
    assert launchcheck.check(conn, now + 40) == [] and launchcheck.state(sid)[0] == "waiting"
    alert, = launchcheck.check(conn, now + launchcheck.GIVE_UP_SEC + 1)
    assert "Socket not found" in alert.text and launchcheck.state(sid)[0] == "unknown"


def test_finished_or_registered_work_is_not_started_again(box):
    conn, tool, ran = box
    tool("herdr", SILENT)
    tool("cmux", CMUX_RUNS)
    now = time.time()
    mid, _, _ = hand(conn, now)
    with conn:
        conn.execute("UPDATE message SET state = 'declined' WHERE id = ?", (mid,))
    _, sid, _ = hand(conn, now)
    with conn:
        store.insert_session(conn, sid, "claude", None, "", "/tmp", 1, now)
    assert launchcheck.check(conn, now + 40) == [] and starts(ran) == 0 and events(conn) == []


def test_zero_turns_the_check_off(box):
    conn, tool, ran = box
    tool("herdr", SILENT)
    tool("cmux", CMUX_RUNS)
    with conn:
        store.set_setting(conn, launchcheck.SETTING, "0")
    now = time.time()
    hand(conn, now)
    assert launchcheck.check(conn, now + 40) == [] and starts(ran) == 0


@pytest.mark.parametrize("half", [False, True])
def test_handoff_moves_to_cmux_at_once_when_herdr_says_no(box, half):
    """herdr 가 꺼져 있거나(띄우기 전) 탭을 못 만들면(띄운 직후) 기다리지 않고 cmux 로."""
    conn, tool, ran = box
    tool("herdr", f"""[ "$1 $2" = "workspace list" ] && {{ echo '{{"result":{{"workspaces":[]}}}}'; exit 0; }}\n({OFF}) >&2; exit 1""" if half else OFF)
    tool("cmux", CMUX_RUNS)
    mid, sid, report = hand(conn, time.time())
    settle(sid)
    assert not isinstance(report, ingress.NoTab) and "cmux 로 대신 띄움: " in report and "no herdr server" in report
    assert starts(ran) == 1 and "no herdr server" in launchcheck.reason(conn, sid)


def test_handoff_says_so_when_both_tools_are_off(box):
    conn, tool, ran = box
    tool("herdr", OFF)
    tool("cmux", "echo 'Error: Socket not found' >&2; exit 1")
    with pytest.raises(ValueError, match="no herdr server.*Socket not found"):
        hand(conn, time.time())
    assert conn.execute("SELECT count(*) FROM message").fetchone() == (0,)
    tool("cmux", """case "$1" in ping) exit 0;; --json) echo '{}';; *) echo 'Error: no window' >&2; exit 1;; esac""")
    _, sid, report = hand(conn, time.time())
    assert isinstance(report, ingress.NoTab) and "no herdr server" in report.splitlines()[0] and "no window" in report.splitlines()[0]
    assert launchcheck.state(sid) == ("unknown", None)


def test_codex_keeps_its_reservation_and_tab_mark(box, monkeypatch):
    conn, tool, ran = box
    tool("codex", f'echo "$STONER_LAUNCH_ID" >> {ran}')
    tool("herdr", SILENT)
    tool("cmux", CMUX_SILENT)
    now = time.time()
    mid, _ = ingress.handoff_new(conn, "disp", "", "일", now, sender_verified=True, engine="codex")
    sid, = conn.execute("SELECT to_value FROM message WHERE id = ?", (mid,)).fetchone()
    assert launchcheck.check(conn, now + 40) == []
    settle(sid)
    assert f"{unstarted.codex_tag(sid)}" in launchcheck.retry_path(sid).read_text()
    until, = conn.execute("SELECT expires_at FROM codex_launch WHERE launch_id = ?", (sid,)).fetchone()
    assert until == pytest.approx(now + 40 + store.CODEX_LAUNCH_TTL)
    monkeypatch.delenv("CMUX_SURFACE_ID", raising=False)
    subprocess.run(["sh", str(launchcheck.retry_path(sid))], check=True)
    assert ran.read_text().split() == [sid]


def test_left_over_scripts_are_removed(box):
    conn, tool, ran = box
    with conn:
        store.insert_session(conn, "known", "claude", None, "", "/tmp", 1, time.time())
    for sid in ("known", "other"):
        subprocess.run(["sh", str(ingress.write_launcher(sid, "/tmp", "일", worker=True))], check=True)
    folder = ingress.launcher_path("x").parent
    launchcheck.check(conn, time.time())
    assert [p.name.split(".")[0] for p in folder.iterdir()] == ["other"]
    launchcheck.check(conn, time.time() + launchcheck.KEEP_SEC + 60)
    assert list(folder.iterdir()) == []


def test_replacement_that_does_not_begin_frees_the_attempt(box):
    """재배정으로 띄운 세션: cmux 로 다시 띄우고, 그래도 안 뜨면 시도를 끝내 다음 시도를 잡고 dispatcher 에 말함."""
    conn, tool, ran = box
    tool("herdr", SILENT)
    tool("cmux", CMUX_SILENT)
    now = time.time()
    mid, owner, _ = hand(conn, now)
    with conn:
        store.insert_session(conn, owner, "claude", None, "", "/tmp", 1, now)
    task, epoch = conn.execute("SELECT task_id, epoch FROM assignment WHERE handoff_id = ?", (mid,)).fetchone()
    seen, lease = conn.execute("SELECT s.last_seen_at, a.lease_until_active_tick FROM agent_session s JOIN assignment a USING (session_id) "
                               "WHERE s.session_id = ?", (owner,)).fetchone()
    assert lease_failover.replace(conn, task, epoch, now, launch=None, reason="x", expect=(owner, seen, lease)) == "launch-pending"
    new, = conn.execute("SELECT launch_id FROM assignment_launch_attempt").fetchone()
    assert assignment.latest(conn, task)[1] == owner
    settle(new)
    launchcheck.check(conn, now + 40)
    assert launchcheck.reason(conn, new) and launchcheck.state(new)[0] == "waiting"
    assert conn.execute("SELECT retry_at FROM assignment_launch_attempt").fetchone()[0] == pytest.approx(now + 40 + lease_failover.LAUNCH_GRACE)
    launchcheck.check(conn, now + 41 + launchcheck.GIVE_UP_SEC)
    assert conn.execute("SELECT launch_id, attempts FROM assignment_launch_attempt").fetchone() == (None, 1)
    assert any(f"#{task}" in b and "시작하지 않음" in b for b in events(conn)) and launchcheck.state(new)[0] == "unknown"


@pytest.mark.parametrize("caller", ["listener", "sender"])
@pytest.mark.parametrize("cmux_gone", [False, True])
def test_slower_check_leaves_the_relaunched_script_alone(box, monkeypatch, caller, cmux_gone):
    """도구에 묻는 사이에 다른 프로세스가 cmux 로 다시 띄웠고 그 탭의 셸은 아직 실행 전: 그 실행 파일을 지워서 아무것도 안 떴음."""
    conn, tool, ran = box
    tool("herdr", SILENT)
    tool("cmux", CMUX_SILENT)
    now = time.time()
    _, sid, _ = hand(conn, now)
    other, real = store.connect(), launchcheck._unusable

    def slow(name):
        monkeypatch.setattr(launchcheck, "_unusable", real)
        assert launchcheck.retry(other, sid, "first", now + 40) is None
        return "cmux gone" if cmux_gone else real(name)
    monkeypatch.setattr(launchcheck, "_unusable", slow)
    if caller == "listener":
        assert launchcheck.check(conn, now + 40) == []
    else:
        assert launchcheck.retry(conn, sid, "second", now + 40) is None
    other.close()
    assert launchcheck.reason(conn, sid) == "first"
    assert subprocess.run(["sh", str(launchcheck.retry_path(sid))], capture_output=True).returncode == 0 and starts(ran) == 1


def test_reassignment_reports_when_the_second_tool_fails_too(box, monkeypatch):
    """다시 띄운 기록이 있어도 그 도구의 실패는 바로 알려야 다음 시도를 잡음."""
    conn, *_ = box
    with conn:
        launchcheck.record(conn, "launch", "herdr off", time.time())
    monkeypatch.setattr(ingress, "launch_error", lambda sid, wait=0.0, keep=False: None if keep else "cmux off")
    assert lease_failover._launch_error(conn, "launch", time.time()) == "cmux off"


@pytest.mark.parametrize("ran_for, again", [(5, True), (40, False), (3000, False)])
def test_only_a_worker_that_ended_at_once_is_started_again(box, ran_for, again):
    """hook 기록 없이 일하고 끝난 Codex 를 '시작하다 끝남' 으로 보고 cmux 에 다시 띄워서, 같은 일을 두 번 했음."""
    conn, tool, ran = box
    tool("codex", f"echo work >> {ran}")
    tool("herdr", RUNS)
    tool("cmux", CMUX_RUNS)
    now = time.time()
    mid, _ = ingress.handoff_new(conn, "disp", "", "일", now, sender_verified=True, engine="codex")
    sid, = conn.execute("SELECT to_value FROM message WHERE id = ?", (mid,)).fetchone()
    settle(sid)
    assert launchcheck.state(sid)[0] == "ended"
    alerts = launchcheck.check(conn, now + ran_for)
    settle(sid)
    assert ran.read_text().split() == ["work"] * (2 if again else 1)
    if not again:
        assert [a.message_id for a in alerts] == [mid] and "일을 했을 수 있어" in alerts[0].text
        assert "supersedes" in events(conn)[-1]
        assert launchcheck.check(conn, now + ran_for + 5) == [] and unstarted.find(conn, now + ran_for + 200, untold=True) == []  # 한 번만


def test_replacement_that_ran_for_a_while_is_reported_and_left_to_its_launch_window(box):
    """재배정으로 띄운 세션도 같음: 시도를 바로 끝내면 곧 새 세션이 같은 일을 또 함."""
    conn, tool, ran = box
    tool("herdr", SILENT)
    tool("cmux", CMUX_RUNS)
    now = time.time()
    mid, owner, _ = hand(conn, now)
    with conn:
        store.insert_session(conn, owner, "claude", None, "", "/tmp", 1, now)
    task, epoch = conn.execute("SELECT task_id, epoch FROM assignment WHERE handoff_id = ?", (mid,)).fetchone()
    seen, lease = conn.execute("SELECT s.last_seen_at, a.lease_until_active_tick FROM agent_session s JOIN assignment a USING (session_id) "
                               "WHERE s.session_id = ?", (owner,)).fetchone()
    lease_failover.replace(conn, task, epoch, now, launch=None, reason="x", expect=(owner, seen, lease))
    attempt = conn.execute("SELECT launch_id, attempts, retry_at FROM assignment_launch_attempt").fetchone()
    settle(attempt[0])
    subprocess.run(["sh", str(ingress.launcher_path(attempt[0]))], check=True)
    launchcheck.check(conn, now + 300)
    settle(attempt[0])
    assert starts(ran) == 1 and "일을 했을 수 있어" in events(conn)[-1]
    assert conn.execute("SELECT launch_id, attempts, retry_at FROM assignment_launch_attempt").fetchone() == attempt


def test_error_here_does_not_silence_the_unstarted_notice(box, monkeypatch):
    """한 try 안에서 먼저 불러서, 여기서 오류가 나면 그 회차의 '시작하지 못함' 안내가 사라졌음."""
    from tests.test_ingress import FakeChannel
    conn, *_ = box
    called = []

    def broken(*_):
        raise PermissionError("x")
    monkeypatch.setattr(launchcheck, "check", broken)
    monkeypatch.setattr(unstarted, "check", lambda *_: called.append(1) or [])
    ingress.watch(conn, FakeChannel(), time.time())
    assert called
