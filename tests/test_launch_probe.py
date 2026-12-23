"""탭을 띄우는 도구가 꺼져 있을 때: 띄운 것으로 기록하지 않음 (ingress.require_launcher). 가짜 herdr·cmux 만 씀."""
import time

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


def test_dispatcher_launch_is_checked_too(tool, disp):
    conn, spawned = disp
    tool("herdr", OFF)
    with pytest.raises(OSError, match="no herdr server"):
        ingress.spawn_dispatcher(conn, ingress.DISPATCHER_TEMPLATES["herdr"], "s", "/tmp", "hi", 1.0, ingress.DEFAULT_LAUNCH, ())
    assert spawned == []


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
