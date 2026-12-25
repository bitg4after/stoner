"""탭을 띄우는 도구가 꺼져 있을 때: 띄운 것으로 기록하지 않음 (ingress.require_launcher). 가짜 herdr·cmux 만 씀."""
import sqlite3
import time
from contextlib import closing

import pytest

from stoner import ingress, store

SPAWN = ingress.spawn
OFF = """echo '{"id":"x","error":{"code":"server_not_running","message":"no herdr server is running"}}'; exit 1"""


@pytest.fixture
def tool(tmp_path, monkeypatch, _no_launcher_probe):
    monkeypatch.setattr(ingress, "require_launcher", _no_launcher_probe)
    folder = tmp_path / "bin"
    folder.mkdir()
    monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")

    def write(name, body):
        path = folder / name
        path.write_text(f"#!/bin/sh\necho \"$@\" >> {tmp_path}/calls\n{body}\n")
        path.chmod(0o755)
    write.calls = tmp_path / "calls"
    return write


@pytest.fixture
def disp(tmp_path, monkeypatch):
    root = tmp_path / "work"
    root.mkdir()
    monkeypatch.setattr(store, "work_root", lambda: str(root))
    conn = store.connect()
    with conn:
        store.insert_session(conn, "disp", "claude", None, "cmux", str(root), 1, time.time())
        ingress.assign(conn, "disp", time.time())
        store.set_setting(conn, "dispatcher_command", "preset:herdr")
    spawned = []
    monkeypatch.setattr(ingress, "spawn", lambda *a, **k: spawned.append(a))
    return conn, spawned


def test_handoff_is_not_recorded_when_the_terminal_tool_is_off(tool, disp):
    """herdr 가 꺼져 있어도 메시지 ID 와 '기동 요청' 이 나와서, 보낸 쪽은 맡긴 줄 알고 일은 멈춰 있었음."""
    conn, spawned = disp
    tool("herdr", OFF)
    with pytest.raises(ValueError, match="no herdr server is running.*preset:"):
        ingress.handoff_new(conn, "disp", "", "일", time.time(), sender_verified=True)
    assert spawned == [] and not conn.in_transaction
    assert conn.execute("SELECT (SELECT count(*) FROM message), (SELECT count(*) FROM spawned_work), (SELECT count(*) FROM task)").fetchone() \
        == (0, 0, 0)
    tool("herdr", "echo '{}'")
    msg_id, _ = ingress.handoff_new(conn, "disp", "", "일", time.time(), sender_verified=True)
    assert len(spawned) == 1 and conn.execute("SELECT 1 FROM message WHERE id = ?", (msg_id,)).fetchone()


@pytest.mark.parametrize("path", ["command", "listen"])
def test_dispatcher_launch_asks_before_it_locks_the_database(tool, disp, monkeypatch, path):
    """쓰기 잠금을 쥔 채 물어서, 도구가 멎으면 그동안 모든 세션의 hook 이 DB 를 기다렸음."""
    from stoner import failover
    from stoner.channels import Inbound
    conn, spawned = disp
    with conn:
        store.approve_setting(conn, "dispatcher_command")
    assert not conn.in_transaction
    now, free = time.time(), []
    real = ingress.require_launcher

    def ask(template):
        with closing(sqlite3.connect(store.db_path(), timeout=0)) as other:   # 다른 세션이 이때 쓸 수 있는지
            other.execute("BEGIN IMMEDIATE")
        free.append(template)
        real(template)
    monkeypatch.setattr(ingress, "require_launcher", ask)

    def launch(n):
        if path == "command":
            m = Inbound("telegram", f"9:{n}", "9", "9", "me", "/dispatcher new", None, False, True)
            monkeypatch.setattr(ingress, "_route", lambda conn, m, now: ingress.Routed("command", reply=failover.command(conn, "new", now)))
            (_, r), = ingress.ingest(conn, [m], str(n), "telegram", now)
            return r.reply
        said = []
        monkeypatch.setattr(ingress, "notify", lambda conn, ch, mid, text, log: said.append(text))
        monkeypatch.setattr(ingress, "_waiting", lambda conn, now: [("abc", "x")])
        with conn:
            conn.execute("DELETE FROM session_role")
        ingress.manage(conn, None, now, ingress.ManageState(), log=lambda x: None)
        return "\n".join(said)
    tool("herdr", OFF)
    assert "no herdr server is running" in launch(1)
    assert spawned == [] and len(free) == 1
    tool("herdr", "echo '{}'")
    launch(2)
    assert len(spawned) == 1 and len(free) == 2


@pytest.mark.parametrize("name, body, error", [
    ("cmux", "echo PONG", None),
    ("cmux", "echo 'Error: Socket not found' >&2; exit 1", "Socket not found"),
    ("herdr", "exit 7", "exit 7"),
    ("herdr", "sleep 5; exit 1", None),   # 답이 늦음: 꺼진 것으로 단정하지 않음
    ("tmux", "exit 1", None),             # 스스로 켜지는 도구에는 묻지 않음
])
def test_only_a_clear_refusal_stops_the_launch(tool, monkeypatch, name, body, error):
    monkeypatch.setattr(ingress, "PROBE_SEC", 1.0)
    tool(name, body)
    if error:
        with pytest.raises(OSError, match=error):
            ingress.require_launcher(ingress.WORK_TEMPLATES[name])
    else:
        ingress.require_launcher(ingress.WORK_TEMPLATES[name])
    assert tool.calls.exists() == (name != "tmux")


def test_handoff_asks_before_it_locks_the_database(disp, monkeypatch):
    conn, _ = disp
    asked = []
    monkeypatch.setattr(ingress, "require_launcher", lambda template: asked.append(conn.in_transaction))
    ingress.handoff_new(conn, "disp", "", "일", time.time(), sender_verified=True)
    assert asked == [False]


def test_missing_tool_is_named(tool):
    with pytest.raises(OSError, match="herdr 실행 파일을 찾을 수 없음.*preset:"):
        ingress.require_launcher(ingress.WORK_TEMPLATES["herdr"])


# ---------- 켜져 있다고 답했는데 탭을 못 만듦 ----------

HALF = """case "$1 $2" in "workspace list") echo '{"result":{"workspaces":[]}}';; *) (""" + OFF.replace("; exit 1", "") + """) >&2; exit 1;; esac"""  # 실제 herdr 는 만들기 오류를 stderr 에 씀
WORKS = """case "$1 $2" in "workspace list") echo '{"result":{"workspaces":[]}}';;
"pane run") shift 3; sh -c "$1";; *) echo '{"result":{"tab":{"tab_id":"t"},"root_pane":{"pane_id":"p"}}}';; esac"""


@pytest.fixture
def real_spawn(disp, monkeypatch):
    monkeypatch.setattr(ingress, "spawn", SPAWN)
    return disp[0]


def test_sender_hears_at_once_that_no_tab_was_opened(tool, real_spawn):
    """전에는 '기동 요청' 만 나오고 3분 뒤에야 까닭 없이 '프로세스 없음' 이라고 했음."""
    conn = real_spawn
    tool("herdr", HALF)
    tool("claude", "exit 0")
    msg_id, report = ingress.handoff_new(conn, "disp", "", "일", time.time(), sender_verified=True)
    sid, = conn.execute("SELECT to_value FROM message WHERE id = ?", (msg_id,)).fetchone()
    assert "no herdr server is running" in report and "기동 요청" not in report
    task = conn.execute("SELECT id FROM task WHERE handoff_id = ?", (msg_id,)).fetchone()
    assert task is None or f"--supersedes {task[0]}" in report
    assert not ingress.launcher_path(sid).exists()  # 늦게라도 시작하지 못함
    assert ingress.launch_error(sid) is None        # 한 번만 말함


def test_a_tab_that_opened_is_not_reported(tool, real_spawn):
    conn = real_spawn
    tool("herdr", WORKS)
    tool("claude", "exit 0")
    _, report = ingress.handoff_new(conn, "disp", "", "일", time.time(), sender_verified=True)
    assert "기동 요청" in report


def test_a_started_script_or_a_slow_command_is_not_a_failure(tmp_path):
    import subprocess
    script = tmp_path / "gone.sh"
    ingress._LAUNCHES["started"] = (subprocess.Popen(["false"]), script, 0)   # 파일이 이미 실행돼 지워짐
    assert ingress.launch_error("started", 5) is None
    slow = subprocess.Popen(["sleep", "30"])
    ingress._LAUNCHES["slow"] = (slow, None, 0)
    try:
        assert ingress.launch_error("slow", 0.05) is None and "slow" in ingress._LAUNCHES
    finally:
        slow.kill()
        slow.wait()
        ingress._LAUNCHES.pop("slow", None)


def test_dispatcher_without_a_tab_is_told_once_with_the_reason(tool, real_spawn, monkeypatch):
    """전에는 두 번 실패한 뒤에야 (몇 분) 까닭 없이 알렸음."""
    conn = real_spawn
    with conn:
        store.approve_setting(conn, "dispatcher_command")
        conn.execute("DELETE FROM session_role")
    tool("herdr", HALF)
    tool("claude", "exit 0")
    said, now, state = [], time.time(), ingress.ManageState()
    monkeypatch.setattr(ingress, "notify", lambda conn, ch, mid, text, log: said.append(text))
    monkeypatch.setattr(ingress, "_waiting", lambda conn, now: [("abc", "x")])
    ingress.manage(conn, None, now, state, log=lambda x: None)
    sid = ingress.get_role(conn).session_id
    ingress._LAUNCHES[sid][0].wait(10)
    for n in range(3):
        ingress.manage(conn, None, now + 3 * (n + 1), state, log=lambda x: None)
    assert [("no herdr server is running" in x) for x in said] == [False, True]
    assert ingress.get_role(conn).session_id == sid  # 다시 띄우는 간격은 그대로

    def hours(start, end):  # 1분마다 보면서 다시 띄움
        launches = set()
        for at in range(start, end, 60):
            ingress.manage(conn, None, now + at, state, log=lambda x: None)
            launches.add(new := ingress.get_role(conn).session_id)
            if new in ingress._LAUNCHES:
                ingress._LAUNCHES[new][0].wait(10)
        return len(launches)
    assert hours(60, 7200) >= 4
    assert len([x for x in said if "no herdr server is running" in x]) == 1 and len([x for x in said if "기동 요청" in x]) == 1
    tool("herdr", HALF.replace("no herdr server is running", "disk is full"))
    hours(7200, 20000)
    assert len([x for x in said if "disk is full" in x]) == 1
    with conn:  # 떴다가 나중에 다시 같은 까닭으로 실패하면 새 일이므로 말함
        store.insert_session(conn, ingress.get_role(conn).session_id, "claude", None, "", "/tmp", 1, now)
    monkeypatch.setattr(ingress, "is_alive", lambda conn, sid, live=None: True)
    for at in (20060, 20120):
        ingress.manage(conn, None, now + at, state, log=lambda x: None)
    assert state.spawn_error is None and len([x for x in said if "떴음" in x]) == 1
