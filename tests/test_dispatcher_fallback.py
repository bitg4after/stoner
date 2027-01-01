"""herdr 에서 디스패처가 안 뜨면 cmux 로 한 번 (launchcheck.relaunch_dispatcher). 디스패처가 둘이 되지 않는 것이 먼저."""
import subprocess
import time

import pytest

from stoner import failover, herdr_resume, ingress, install, launchcheck, lease_failover, store
from tests.test_launch_probe import OFF, disp, real_spawn, tool  # noqa: F401
from tests.test_launchcheck import CMUX_RUNS, SILENT

CMUX_OFF = "echo 'Error: Socket not found' >&2; exit 1"


@pytest.fixture
def box(tool, real_spawn, tmp_path, monkeypatch):  # noqa: F811
    conn, ran, said = real_spawn, tmp_path / "ran", []
    tool("claude", f'echo "$@" >> {ran}')
    with conn:
        store.approve_setting(conn, "dispatcher_command")
        conn.execute("DELETE FROM session_role")
    monkeypatch.setattr(ingress, "notify", lambda conn, ch, mid, text, log: said.append(text))
    monkeypatch.setattr(ingress, "_waiting", lambda conn, now: [("abc", "x")])
    state = ingress.ManageState()

    def manage(now):
        ingress.manage(conn, None, now, state, log=lambda x: None)
        role = ingress.get_role(conn)
        if role and (launch := ingress._LAUNCHES.get(role.session_id)):
            launch[0].wait(10)
        return role and role.session_id
    return conn, tool, manage, said, lambda: ran.read_text().count("--session-id") if ran.exists() else 0


def test_herdr_off_starts_the_dispatcher_in_cmux(box):
    conn, tool, manage, said, starts = box
    tool("herdr", OFF)
    tool("cmux", CMUX_RUNS)
    sid = manage(time.time())
    assert starts() == 1 and "no herdr server" in launchcheck.reason(conn, sid) and "cmux 로 대신 띄움" in said[-1]


def test_silent_launch_is_repeated_once_with_the_same_session(box):
    conn, tool, manage, said, starts = box
    tool("herdr", SILENT)
    tool("cmux", CMUX_RUNS)
    now = time.time()
    sid = manage(now)
    first = ingress.launcher_path(sid)
    assert manage(now + 10) == sid and starts() == 0
    assert manage(now + 40) == sid and starts() == 1 and "cmux 로 대신 띄움" in said[-1]
    assert subprocess.run(["sh", str(first)], capture_output=True).returncode and starts() == 1  # 늦게 뜬 첫 탭
    assert ingress.get_role(conn).spawned_at == pytest.approx(now + 40)                          # 기다리는 시간을 새로 셈
    assert manage(now + 80) == sid and starts() == 1


def test_first_tab_that_began_is_not_doubled(box):
    conn, tool, manage, said, starts = box
    tool("herdr", SILENT)
    tool("cmux", CMUX_RUNS)
    now = time.time()
    sid = manage(now)
    path = ingress.launcher_path(sid)
    agent = subprocess.Popen(["sleep", "30"])
    path.rename(path.with_name(f"{path.name}.{agent.pid}"))
    try:
        assert manage(now + 40) == sid and starts() == 0 and launchcheck.reason(conn, sid) == ""
    finally:
        agent.kill()
        agent.wait()


def test_role_taken_meanwhile_stops_the_relaunch(box, monkeypatch):
    """도구에 묻는 사이에 사용자가 다른 세션에 역할을 줌."""
    conn, tool, manage, said, starts = box
    tool("herdr", SILENT)
    tool("cmux", CMUX_RUNS)
    now = time.time()
    sid = manage(now)
    role = ingress.get_role(conn)

    def taken(_):
        with conn:
            ingress.assign(conn, "disp", now)
    monkeypatch.setattr(launchcheck, "_unusable", taken)
    assert launchcheck.relaunch_dispatcher(conn, role, ingress.DISPATCHER_TEMPLATES["herdr"], now + 40) == (False, None)
    assert starts() == 0 and ingress.get_role(conn).session_id == "disp" and launchcheck.reason(conn, sid) == ""


def test_next_launch_withdraws_the_tab_that_never_began(box):
    """새 디스패처를 띄운 뒤 앞서 띄운 탭이 뒤늦게 시작하면 둘이 됨."""
    conn, tool, manage, said, starts = box
    tool("herdr", SILENT)
    tool("cmux", CMUX_OFF)
    with conn:
        store.set_setting(conn, launchcheck.SETTING, "0")
    now = time.time()
    first = manage(now)
    path = ingress.launcher_path(first)
    assert path.exists()
    second = manage(now + 2 * ingress.SPAWN_GRACE)
    assert second != first and not path.exists() and ingress.launcher_path(second).exists()


@pytest.mark.parametrize("kept", [True, False])
def test_dispatcher_in_herdr_is_given_time_to_come_back(box, kept):
    """launchd 가 herdr 를 다시 켜면 옛 디스패처가 되살아남: 그동안 cmux 로 새로 띄우면 둘이 됨."""
    conn, tool, manage, said, starts = box
    tool("herdr", OFF)
    tool("cmux", CMUX_RUNS)
    now = time.time()
    with conn:
        store.insert_session(conn, "old", "claude", None, ["herdr"], "/tmp", None, now)
        conn.execute("UPDATE agent_session SET ended_at = ? WHERE session_id = 'old'", (now,))
        ingress.assign(conn, "old", now)
    if kept:
        install.herdr_plist_path().parent.mkdir(parents=True, exist_ok=True)
        install.herdr_plist_path().write_text("")
        assert manage(now) == "old" and manage(now + lease_failover.RESTORE_SEC - 1) == "old" and starts() == 0
    assert manage(now + lease_failover.RESTORE_SEC) != "old" and starts() == 1


def test_user_replacing_the_dispatcher_also_falls_back(box):
    conn, tool, manage, said, starts = box
    tool("herdr", OFF)
    tool("cmux", CMUX_RUNS)
    with conn:
        ingress.assign(conn, "disp", time.time())
    reply = failover.command(conn, "new", time.time())
    sid = ingress.get_role(conn).session_id
    ingress._LAUNCHES[sid][0].wait(10)
    assert sid != "disp" and starts() == 1 and "no herdr server" in launchcheck.reason(conn, sid) and reply


def test_automatic_replacement_also_waits_for_herdr(box):
    conn, *_ = box
    now = time.time()
    with conn:
        store.insert_session(conn, "old", "claude", None, ["herdr"], "/tmp", None, now)
        ingress.assign(conn, "old", now)
    gone = failover.Diagnosis("old", "old", False, ["x"], ["abc"])
    assert failover.blocker(conn, gone, now) is None
    install.herdr_plist_path().parent.mkdir(parents=True, exist_ok=True)
    install.herdr_plist_path().write_text("")
    assert failover.blocker(conn, gone, now) and failover.blocker(conn, gone, now + lease_failover.RESTORE_SEC) is None


def test_second_herdr_crash_waits_for_the_dispatcher_again(box, monkeypatch):
    conn, tool, manage, said, starts = box
    tool("herdr", OFF)
    tool("cmux", CMUX_RUNS)
    now, live = time.time(), set()
    monkeypatch.setattr(ingress, "is_alive", lambda conn, sid, *_: sid in live)
    with conn:
        store.insert_session(conn, "old", "claude", None, ["herdr"], "/tmp", None, now)
        ingress.assign(conn, "old", now)
    install.herdr_plist_path().parent.mkdir(parents=True, exist_ok=True)
    install.herdr_plist_path().write_text("")
    assert manage(now) == "old"
    live.add("old")
    assert manage(now + 30) == "old"
    live.clear()
    assert manage(now + 120) == "old" and manage(now + 179) == "old" and starts() == 0
    assert manage(now + 180) != "old" and starts() == 1


def ended(sid, ago):
    """시작한 지 ago 초 된 첫 탭의 프로세스가 등록 없이 끝남."""
    path = ingress.launcher_path(sid)
    gone = subprocess.Popen(["true"])
    gone.wait()
    path.rename(path.with_name(f"{path.name}.{gone.pid}"))
    return time.time() + ago


@pytest.mark.parametrize("ago, again", [(5, True), (launchcheck.QUICK_SEC + 5, False)])
def test_dispatcher_that_ran_for_a_while_is_not_started_again_with_the_same_session(box, ago, again):
    """워커와 같은 규칙: 기록 없이 오래 돈 것은 일을 했을 수 있음 → SPAWN_GRACE 뒤 새 세션으로."""
    conn, tool, manage, said, starts = box
    tool("herdr", SILENT)
    tool("cmux", CMUX_RUNS)
    sid = manage(time.time())
    assert manage(ended(sid, ago)) == sid and starts() == int(again)
    assert bool(launchcheck.reason(conn, sid)) is again


def test_dispatcher_moved_to_cmux_forgets_its_herdr_tab(box):
    conn, tool, manage, said, starts = box
    tool("herdr", SILENT)
    tool("cmux", CMUX_RUNS)
    sid = manage(time.time())
    now = ended(sid, 5)
    first, = ingress.launcher_path(sid).parent.glob(f"{sid}.sh.*")
    with first.open("a") as f:
        f.write("\n# pane w1:p4\n")
    assert herdr_resume.pane_of(first) == "w1:p4"
    assert manage(now) == sid and starts() == 1
    left = list(first.parent.glob(f"{sid}.*"))
    assert left and [herdr_resume.pane_of(p) for p in left] == [None] * len(left)
