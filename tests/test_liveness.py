"""프로세스 기준 세션 생존 판정. 실제 ps·lsof·세션 파일 대신 가짜 HOME 과 명령 출력을 씀."""
import json
import os
import time
from pathlib import Path

import pytest

from stoner import agents, mcp_server, report, store
from stoner.agents import live_sessions as real_live_sessions
from stoner.snapshot import Snapshot
from stoner.sync import sync

UUID = "01a1afbc-73e4-7c51-a02b-99df9ddd39f1"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def claude_file(home: Path, pid: int, sid: str, proc_start: str | None = "Wed Nov  4 02:30:38 2026", **extra):
    folder = home / ".claude" / "sessions"
    folder.mkdir(parents=True, exist_ok=True)
    data = {"pid": pid, "sessionId": sid, **extra}
    if proc_start is not None:
        data["procStart"] = proc_start
    (folder / f"{pid}.json").write_text(json.dumps(data))


def fake_commands(monkeypatch, ps_start="", ps_comm="", lsof=""):
    """명령별 가짜 출력. None 이면 그 명령 실패."""
    calls = []

    def run(args, timeout=60, env=None, check=True):
        calls.append(args)
        if args[:3] == ["ps", "-o", "pid=,lstart="]:
            assert env and env["TZ"] == "UTC"
            return ps_start
        if args[:2] == ["ps", "-axo"]:
            return ps_comm
        if args[0] == "lsof":
            return lsof
        raise AssertionError(args)
    monkeypatch.setattr(agents, "run", run)
    monkeypatch.setattr(store, "_alive", lambda pid: pid in (100, 200, 300))
    # ps·lsof 폴백 경로를 봄 (sysctl·Rust stoner-procs 경로는 tests/test_native_procs.py)
    monkeypatch.setattr(agents, "_sysctl_starts", lambda pids: None)
    monkeypatch.setattr(agents, "_native_codex_files", lambda sessions: None)
    return calls


def test_claude_session_alive_by_pid_and_proc_start(home, monkeypatch):
    claude_file(home, 100, "s-live")
    claude_file(home, 999, "s-dead-pid")                                  # 프로세스 없음
    claude_file(home, 200, "s-reused", proc_start="Mon Nov  2 07:57:02 2026")  # 같은 pid 를 다른 프로세스가 씀
    fake_commands(monkeypatch, ps_start="  100 Wed Nov  4 02:30:38 2026\n  200 Fri Nov  6 08:20:24 2026\n")
    live = real_live_sessions()
    assert "claude" in live.agents
    assert live.pids == {"s-live": 100}


def test_claude_unreadable_proc_start_trusts_kill0(home, monkeypatch):
    claude_file(home, 100, "s1", proc_start="1793759439")  # 다른 형식 (다른 OS·버전) → 시작 시각 비교 생략
    claude_file(home, 200, "s2", proc_start=None)
    fake_commands(monkeypatch, ps_start="")
    assert real_live_sessions().pids == {"s1": 100, "s2": 200}


@pytest.mark.parametrize("setup", ["missing", "empty", "bad_format"])
def test_claude_falls_back_when_session_files_unusable(home, monkeypatch, setup):
    folder = home / ".claude" / "sessions"
    if setup != "missing":
        folder.mkdir(parents=True)
    if setup == "bad_format":
        claude_file(home, 100, "s1")
        (folder / "200.json").write_text(json.dumps({"process": 200, "id": "s2"}))
    fake_commands(monkeypatch)
    live = real_live_sessions()
    assert "claude" not in live.agents and live.pids == {}


def test_codex_sessions_from_open_rollout_files(home, monkeypatch):
    rollout = home / ".codex" / "sessions" / "2026" / "11" / "06" / f"rollout-2026-11-06T16-22-05-{UUID}.jsonl"
    other = f"/elsewhere/rollout-2026-11-06T16-22-05-{UUID.replace('01a1', '0bbb')}.jsonl"
    calls = fake_commands(
        monkeypatch,
        ps_comm="  300 /Users/u/.codex/packages/app-server-daemon/bin/codex\n  400 /usr/bin/claude\n"
                "  500 /Applications/ChatGPT.app/Contents/MacOS/codex\n",
        lsof=f"p300\nn{home}/.codex/sessions\nn{rollout}\nn{other}\np500\nn/dev/null\n")
    live = real_live_sessions()
    assert "codex" in live.agents
    assert live.pids == {UUID: 300}
    assert ["lsof", "-p", "300,500", "-Fpn"] in calls  # codex 프로세스만 한 번에


def test_codex_without_processes_is_authoritative_empty(home, monkeypatch):
    calls = fake_commands(monkeypatch, ps_comm="  400 /usr/bin/claude\n")
    live = real_live_sessions()
    assert "codex" in live.agents and live.pids == {}
    assert not any(c[0] == "lsof" for c in calls)


@pytest.mark.parametrize("ps_comm,lsof", [(None, ""), ("  300 codex\n", None), ("  300 codex\n", "")])
def test_codex_falls_back_when_ps_or_lsof_fails(home, monkeypatch, ps_comm, lsof):
    fake_commands(monkeypatch, ps_comm=ps_comm, lsof=lsof)
    assert "codex" not in real_live_sessions().agents


def add_session(conn, sid, agent="claude", pid=None, ended=None, continued_in=None, seen=100.0):
    conn.execute("INSERT INTO agent_session (session_id, agent, pid, started_at, last_seen_at, ended_at, continued_in) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?)", (sid, agent, pid, 1.0, seen, ended, continued_in))


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    c = store.connect()
    yield c
    c.close()


def test_who_and_status_follow_process_list(conn, monkeypatch):
    """프로세스 목록에 있으면 오래 쉬었거나 종료 기록이 있어도 활성, 없으면 기록된 pid 가 살아 있어도 종료."""
    me = os.getpid()
    with conn:
        add_session(conn, "idle-claude", ended=50.0, seen=1.0)        # 가져오기(import)가 종료로 넣은 세션
        add_session(conn, "closed-codex", agent="codex", pid=me)      # 데몬 pid 는 살아 있지만 창을 닫음
        add_session(conn, "gemini-1", agent="gemini", pid=me)         # 목록을 못 만든 에이전트 → pid 판정
        for sid in ("idle-claude", "closed-codex", "gemini-1"):
            conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, "
                         "worked_at) VALUES (?, '/r/DP-1-x', 1, 1, 1)", (sid,))
    live = agents.LiveSessions({"idle-claude": 4242}, {"claude", "codex"})
    monkeypatch.setattr(agents, "live_sessions", lambda: live)
    who = mcp_server._who(conn, time.time())
    assert "idle-claude" in who and "gemini-1" in who and "closed-codex" not in who
    _, _, _, sessions = report._load(conn)
    assert {sid: s["live"] for sid, s in sessions["/r/DP-1-x"].items()} == {
        "idle-claude": True, "closed-codex": False, "gemini-1": True}


@pytest.mark.parametrize("extra", [[], ["--tag", "infra"]])
def test_cli_who_prints_same_as_mcp_who(conn, monkeypatch, capsys, extra):
    """`stoner who` (안내 문구·원칙 문서가 가리키는 CLI) 는 MCP who 와 같은 출력, 읽기 전용."""
    from stoner import cli
    with conn:
        add_session(conn, "live-claude", seen=1.0)
        conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, "
                     "worked_at) VALUES ('live-claude', '/r/DP-1-x', 1, 1, 1)")
    monkeypatch.setattr(agents, "live_sessions", lambda: agents.LiveSessions({"live-claude": 4242}, {"claude"}))
    monkeypatch.setattr("sys.argv", ["stoner", "who", *extra])
    cli.main()
    out = capsys.readouterr().out.rstrip("\n")
    assert out == mcp_server._who(conn, time.time(), extra[1] if extra else None)
    assert ("live-claude" in out) is (not extra)


def test_continued_session_resolves_to_successor(conn, monkeypatch):
    """백그라운드로 옮겨 ID 가 바뀐 대화: 옛 ID 프로세스만 남아 있어도 이어받은 세션을 활성으로 봄. 옛 행은 그대로 종료."""
    with conn:
        add_session(conn, "old", ended=10.0, continued_in="new")
        add_session(conn, "new", ended=20.0)
    live = agents.LiveSessions({"old": 100}, {"claude"})
    assert store.live_ids(conn, live) == {"new": 100}
    assert not store.is_live(live, store.live_ids(conn, live), "claude", "old", 10.0, 100)
    live = agents.LiveSessions({"old": 100, "new": 200}, {"claude"})
    assert store.live_ids(conn, live) == {"new": 200}  # 이어받은 세션 자기 프로세스 우선
    with conn:
        counts = store.reconcile_sessions(conn, live, 500.0)
    assert counts == {"session_revived": 1}
    assert dict(conn.execute("SELECT session_id, ended_at FROM agent_session")) == {"old": 10.0, "new": None}
    assert conn.execute("SELECT pid, continued_in FROM agent_session WHERE session_id = 'new'").fetchone() == (200, None)


def test_sync_reconciles_ended_records(conn):
    with conn:
        add_session(conn, "revive-me", ended=50.0, pid=1)
        add_session(conn, "end-me", agent="codex", pid=os.getpid())
        add_session(conn, "keep-live", pid=7)
        add_session(conn, "already-ended", ended=60.0)
        add_session(conn, "gemini-1", agent="gemini", pid=None)  # 목록을 못 만든 에이전트는 건드리지 않음
    live = agents.LiveSessions({"revive-me": 111, "keep-live": 7}, {"claude", "codex"})
    with conn:
        counts = sync(conn, Snapshot(Path("/r"), [], [], {}, True, True, [], 900.0, live))
    assert counts == {"session_revived": 1, "session_ended": 1}
    rows = {sid: (ended, pid) for sid, ended, pid in conn.execute("SELECT session_id, ended_at, pid FROM agent_session")}
    assert rows == {"revive-me": (None, 111), "end-me": (900.0, os.getpid()), "keep-live": (None, 7),
                    "already-ended": (60.0, None), "gemini-1": (None, None)}


def test_sync_without_process_list_keeps_records(conn):
    with conn:
        add_session(conn, "s1", pid=1)
        counts = sync(conn, Snapshot(Path("/r"), [], [], {}, True, True, [], 900.0))
    assert counts == {}
    assert conn.execute("SELECT ended_at FROM agent_session").fetchone() == (None,)


def test_worktree_usage_uses_process_list(conn, monkeypatch):
    now = time.time()
    with conn:
        add_session(conn, "live-idle", ended=1.0)
        add_session(conn, "gone", pid=os.getpid())
        for sid in ("live-idle", "gone"):
            conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, "
                         "worked_at) VALUES (?, ?, ?, ?, ?)", (sid, f"/r/{sid}", now, now, now))
    _, used = store.worktree_usage(now, agents.LiveSessions({"live-idle": 1}, {"claude"}))
    assert set(used) == {"/r/live-idle"}
