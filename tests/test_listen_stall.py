"""listen 멈춤 감지: 받기 루프가 멈춘 listen 을 감시기가 다시 띄움 (2026-12-10 00:48~01:09 21분 끊김)."""
import json
import os
import subprocess

import pytest

from stoner import install, listen_stall, store

NOW = 10_000.0


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "data" / "stoner.db"))
    monkeypatch.setenv("STONER_LANG", "ko")
    monkeypatch.setattr(listen_stall.sys, "platform", "darwin")
    monkeypatch.setattr(install, "LAUNCH_AGENTS", tmp_path / "LaunchAgents")
    install.listen_plist_path().parent.mkdir(parents=True)
    install.listen_plist_path().write_bytes(b"")
    conn = store.connect()
    pid = 4242
    (store.db_path().parent / "listen.lock").write_text(str(pid))
    install.listen_code_path().write_text(json.dumps({"pid": pid, "started": NOW - 3600}))
    monkeypatch.setattr(store, "_alive", lambda p: p == pid)
    killed, runs = [], []
    monkeypatch.setattr(listen_stall.os, "kill", lambda p, s: killed.append((p, s)))
    monkeypatch.setattr(listen_stall.time, "sleep", lambda s: None)
    monkeypatch.setattr(listen_stall.subprocess, "run",
                        lambda argv, **kw: runs.append(argv) or subprocess.CompletedProcess(argv, 0, "", ""))
    return conn, killed, runs


def _beat(at):
    listen_stall.beat()
    os.utime(listen_stall.beat_path(), (at, at))


def test_recent_beat_is_ok(env):
    conn, killed, runs = env
    _beat(NOW - 60)
    assert listen_stall.check(conn, NOW, 0, lambda text: None) == "ok"
    assert not runs and not killed


def test_stalled_loop_dumps_stack_restarts_and_notifies_once(env):
    conn, killed, runs = env
    _beat(NOW - 21 * 60)
    sent = []
    assert listen_stall.check(conn, NOW, 0, sent.append) == "restarted"
    assert killed == [(4242, listen_stall.signal.SIGUSR1)]
    assert runs == [["/bin/launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{install.LISTEN_LABEL}"]]
    assert "21분째" in sent[0]
    # 다시 띄운 지 얼마 안 됐으면 또 손대지 않음
    assert listen_stall.check(conn, NOW + 60, 0, sent.append) == "wait"
    assert len(runs) == 1


def test_just_woke_or_just_started_is_not_a_stall(env):
    conn, _, runs = env
    _beat(NOW - 21 * 60)
    assert listen_stall.check(conn, NOW, NOW - 30, lambda text: None) == "ok"  # 맥이 막 깸
    install.listen_code_path().write_text(json.dumps({"pid": 4242, "started": NOW - 30}))
    assert listen_stall.check(conn, NOW, 0, lambda text: None) == "ok"  # listen 이 막 뜸
    assert not runs


def test_no_beat_file_or_dead_listen_is_skipped(env, monkeypatch):
    conn, _, runs = env
    assert listen_stall.check(conn, NOW, 0, lambda text: None) == "skip"  # 이 확인 전 코드로 뜬 listen
    _beat(NOW - 21 * 60)
    monkeypatch.setattr(store, "_alive", lambda p: False)
    assert listen_stall.check(conn, NOW, 0, lambda text: None) == "skip"  # 내려간 건 launchd 몫
    assert not runs


def test_standalone_watchdog_reports_only_news_stall_without_restart(env):
    from stoner import watcher

    conn, killed, runs = env
    with conn:
        store.set_setting(conn, "news_digest", "on")
    watcher._report(["slack"], {}, {"slack"}, NOW - 3700)
    assert listen_stall.check(conn, NOW, 0, pytest.fail) == "skip"
    assert not conn.execute("SELECT 1 FROM message").fetchone()
    _beat(NOW)
    for now in (NOW, NOW + 60):
        assert listen_stall.check(conn, now, 0, pytest.fail) == "ok"
    assert conn.execute("SELECT subject,to_value FROM message").fetchall() == [("watch · news stalled", "dispatcher")]
    assert not runs and not killed
