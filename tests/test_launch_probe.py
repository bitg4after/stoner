"""탭을 띄우는 도구가 꺼져 있을 때: 띄운 것으로 기록하지 않음 (ingress.require_launcher). 가짜 herdr·cmux 만 씀."""
import sqlite3
import time
from contextlib import closing

import pytest

from stoner import ingress, store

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
