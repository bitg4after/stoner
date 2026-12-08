import signal

import pytest

from stoner import adapters, move, remote, store


class Live:
    def __init__(self, pids):
        self.pids = pids


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    conn = store.connect()
    with conn:
        conn.execute("INSERT INTO agent_session (session_id, agent, start_cwd, pid, title, started_at, last_seen_at) "
                     "VALUES ('aaaaaaaa-1111', 'claude', '/r/APP-1', 111, '리뷰', 0, 0)")
    calls = {"run": [], "kill": [], "closed": [], "screen": "❯ \n  ? for shortcuts",
             "args": "claude --dangerously-skip-permissions --model opus --resume aaaaaaaa-1111",
             "known": {"/r"}, "create": '{"result": {"handle": "term_new-1"}}'}

    def fake_run(args, timeout=60, **kw):
        calls["run"].append(args)
        if args[:2] == ["ps", "-o"]:
            return calls["args"]
        if args[:3] == ["orca", "worktree", "show"]:
            return "{}" if args[-1].removeprefix("path:") in calls["known"] else None
        if args[:3] == ["orca", "terminal", "create"]:
            return calls["create"]
        return None
    monkeypatch.setattr(move, "run", fake_run)
    monkeypatch.setattr(move.agents, "live_sessions", lambda: Live({"aaaaaaaa-1111": 111}))
    monkeypatch.setattr(adapters, "terminal_of", lambda pid, sid=None: adapters.Term("cmux", "S-1"))
    monkeypatch.setattr(remote, "_screen", lambda term: calls["screen"])
    monkeypatch.setattr(remote, "close", lambda term: calls["closed"].append(term) or True)
    monkeypatch.setattr(move.os, "kill", lambda pid, sig: calls["kill"].append((pid, sig)))
    monkeypatch.setattr(move, "_ended", lambda pid: True)
    yield conn, calls
    conn.close()


def test_move_resumes_in_orca_and_closes_the_old_tab(env):
    conn, calls = env
    ok, name, text = move.move(conn, "aaaaaaaa")
    assert ok and name == "aaaaaaaa 리뷰" and "term_new-1" in text and "cmux:S-1" in text
    assert calls["kill"] == [(111, signal.SIGTERM)]
    create = next(a for a in calls["run"] if a[:3] == ["orca", "terminal", "create"])
    assert create[create.index("--worktree") + 1] == "path:/r"                    # 가장 가까운 등록 폴더
    assert create[create.index("--command") + 1] == \
        "cd /r/APP-1 && claude --dangerously-skip-permissions --model opus --resume aaaaaaaa-1111"
    assert calls["closed"] == [adapters.Term("cmux", "S-1")]


def test_move_resumed_herdr_session_uses_current_pane(env, monkeypatch):
    conn, calls = env
    with conn:
        store.set_terminal_env(conn, "aaaaaaaa-1111", ["herdr"], None)

    monkeypatch.setattr(adapters, "herdr_agents", lambda: {})
    assert not move.move(conn, "aaaaaaaa")[0]
    assert not calls["kill"] and not calls["closed"]

    monkeypatch.setattr(adapters, "herdr_agents", lambda: {"aaaaaaaa-1111": {"pane_id": "w31:p1"}})
    assert move.move(conn, "aaaaaaaa")[0]
    assert calls["closed"] == [adapters.Term("herdr", "w31:p1")]


def test_dry_run_changes_nothing(env):
    conn, calls = env
    ok, _, text = move.move(conn, "aaaaaaaa-1111", dry_run=True)
    assert ok and "옮길 수 있음" in text and not calls["kill"] and not calls["closed"]
    assert not any(a[:3] == ["orca", "terminal", "create"] for a in calls["run"])


@pytest.mark.parametrize("change, reason", [
    ({"screen": "✻ Thinking… (esc to interrupt)"}, "작업 중"),
    ({"screen": "Do you want to proceed?"}, "작업 중"),
    ({"screen": ""}, "작업 중"),                                                  # 화면을 못 읽음
    ({"screen": "❯ \n  ⏵⏵ auto mode on · ← 7 agents"}, "백그라운드"),
    ({"screen": "❯ \n  2 background tasks"}, "백그라운드"),
    ({"args": "claude -p --output-format stream-json"}, "터미널 세션이 아님"),
    ({"known": set()}, "Orca 에 등록된"),
])
def test_move_refuses_busy_or_unsupported_sessions(env, change, reason):
    conn, calls = env
    calls.update(change)
    ok, _, text = move.move(conn, "aaaaaaaa")
    assert not ok and reason in text and not calls["kill"]


def test_move_skips_sessions_already_in_orca_or_unknown(env, monkeypatch):
    conn, calls = env
    assert move.move(conn, "bbbbbbbb")[2] == "모르는 세션"
    monkeypatch.setattr(adapters, "terminal_of", lambda pid, sid=None: adapters.Term("orca", "term_x"))
    ok, _, text = move.move(conn, "aaaaaaaa")
    assert not ok and "이미 Orca" in text and not calls["kill"]


def test_failed_create_tells_how_to_reopen(env):
    conn, calls = env
    calls["create"] = None
    ok, _, text = move.move(conn, "aaaaaaaa")
    assert not ok and "--resume aaaaaaaa-1111" in text and not calls["closed"]


def test_resume_cmd_codex():
    assert move.resume_cmd("s1", "codex", "codex") == "codex resume s1"
    assert move.resume_cmd("s1", "claude", "claude --permission-mode=acceptEdits") == \
        "claude --permission-mode acceptEdits --resume s1"
