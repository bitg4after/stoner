import json
import time
from argparse import Namespace
from pathlib import Path

import pytest

from stoner import cli, gcjudge, snapshot, store, tabjudge
from stoner import worktree_tabs as wtabs

WT = Path("/r/APP-1-x")


def add_session(sid, *, prompt_at=100.0, turn_end=200.0, ended=None, agent="claude", cwd="/r"):
    conn = store.connect()
    with conn:
        conn.execute("INSERT INTO agent_session (session_id, agent, start_cwd, started_at, last_seen_at, last_prompt_at, "
                     "turn_ended_at, ended_at) VALUES (?, ?, ?, 0, 0, ?, ?, ?)",
                     (sid, agent, cwd, prompt_at, turn_end, ended))
    conn.close()


def tab(tid, sid, skip=None, kind="cmux"):
    return wtabs.Tab(kind, tid, f"t-{tid}", WT, skip, sid)


@pytest.fixture
def env(monkeypatch):
    """탭 목록·화면·닫기·AI 응답을 흉내 냄."""
    class E:
        tabs: list = []
        screens: dict = {}
        closed: list = []
        opinions: dict = {}
        prompts: list = []
    e = E()
    e.tabs, e.screens, e.closed, e.opinions, e.prompts = [], {}, [], {}, []
    monkeypatch.setattr(wtabs, "find_all", lambda: e.tabs)
    monkeypatch.setattr(tabjudge, "screen", lambda t: e.screens.get(t.id, "❯ \n  ? for shortcuts"))
    monkeypatch.setattr(wtabs, "close", lambda t: e.closed.append(t.id) or (True, ""))

    def ask(prompt, keys, decisions, command, timeout):
        e.prompts.append(prompt)
        return {k: v for k, v in e.opinions.items() if k in keys}
    monkeypatch.setattr(gcjudge, "ask", ask)
    return e


def test_guard_protects_dispatcher_working_asking_and_waiting(env):
    for sid in ("disp", "busy", "dialog", "wait", "task-wait", "idle"):
        add_session(sid)
    conn = store.connect()
    with conn:
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', 'disp', 0)")
        conn.execute("INSERT INTO session_wait (session_id, since, reason) VALUES ('wait', 0, 'permission')")
        conn.execute("INSERT INTO task (title, owner, state, created_at, updated_at) "
                     "VALUES ('q', 'task-wait', 'waiting-user', 0, 0)")
    assert tabjudge.guard(conn, tab("a", "disp"), "") == "dispatcher"
    assert tabjudge.guard(conn, tab("b", "busy"), "✻ Thinking… (esc to interrupt)") == "에이전트 작업 중"
    assert tabjudge.guard(conn, tab("c", "dialog"), "Do you want to proceed?\n❯ 1. Yes") == "권한 확인·질문 창"
    assert tabjudge.guard(conn, tab("d", "wait"), "") == "사용자 답 기다림"
    assert "#1" in tabjudge.guard(conn, tab("e", "task-wait"), "")
    assert tabjudge.guard(conn, tab("f", "idle", skip="지금 이 탭"), "") == "지금 이 탭"
    assert tabjudge.guard(conn, tab("g", "idle"), "❯ \n") is None
    conn.close()


def test_dry_run_shows_opinions_and_resume_without_closing(env, capsys):
    add_session("done", cwd="/r/APP-1-x")
    add_session("going")
    add_session("disp")
    conn = store.connect()
    with conn:
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', 'disp', 0)")
    conn.close()
    env.tabs = [tab("S1", "done"), tab("S2", "going"), tab("S3", "disp"), tab("S4", "going", skip="실행 중: vim")]
    env.opinions = {"cmux:S1": {"decision": "close", "reason": "handoff 완료"},
                    "cmux:S2": {"decision": "keep", "reason": "열린 할 일"},
                    "cmux:S3": {"decision": "close", "reason": "보호인데 AI 가 닫으라 함"}}
    tabjudge.run(False, "claude -p")
    out = capsys.readouterr().out
    assert env.closed == []
    assert "AI: 닫아도 됨 (1건)" in out and "AI: 남김 (1건)" in out and "보호 (안 닫음) (2건)" in out
    assert "다시 열기: cd /r/APP-1-x && claude --resume done" in out
    data = env.prompts[0]
    assert "cmux:S1" in data and "cmux:S3" not in data and "cmux:S4" not in data  # 보호 탭은 AI 에 안 넘김


def test_apply_closes_only_close_and_rechecks_before_closing(env, capsys, monkeypatch):
    for sid in ("a", "b", "c", "d"):
        add_session(sid)
    env.tabs = [tab("S1", "a"), tab("S2", "b"), tab("S3", "c"), tab("S4", "d", kind="herdr")]
    env.opinions = {"cmux:S1": {"decision": "close", "reason": "끝남"},
                    "cmux:S2": {"decision": "close", "reason": "끝남"},
                    "cmux:S3": {"decision": "close", "reason": "끝남"},
                    "herdr:S4": {"decision": "check", "reason": "모름"}}
    real_recheck = tabjudge.recheck

    def recheck(conn, t, info):  # 판정과 닫기 사이: S2 는 일을 시작, S3 은 새 프롬프트를 받음
        env.screens["S2"] = "✻ Working… (esc to interrupt)"
        if t.id == "S3":
            with conn:
                conn.execute("UPDATE agent_session SET last_prompt_at = ? WHERE session_id = 'c'", (time.time(),))
        return real_recheck(conn, t, info)
    monkeypatch.setattr(tabjudge, "recheck", recheck)
    tabjudge.run(True, "claude -p")
    out = capsys.readouterr().out
    assert env.closed == ["S1"]
    assert "건너뜀: 에이전트 작업 중" in out and "건너뜀: 판정 뒤 새 작업 시작" in out
    assert "결과: 닫음 1 · 건너뜀 2" in out


def test_ai_failure_closes_nothing(env, capsys):
    add_session("a")
    env.tabs = [tab("S1", "a")]
    tabjudge.run(True, "claude -p")
    out = capsys.readouterr().out
    assert env.closed == [] and "AI 판단 실패" in out and "AI 의견 없음 (1건)" in out


def test_evidence_masks_secrets_and_carries_work_state(env):
    add_session("a")
    conn = store.connect()
    with conn:
        conn.execute("INSERT INTO task (title, owner, state, created_at, updated_at) VALUES ('리뷰 반영', 'a', 'done', 0, 0)")
        conn.execute("INSERT INTO message (id, kind, sender, to_type, to_value, subject, body, state, created_at) "
                     "VALUES ('m1', 'handoff', 'disp', 'session', 'a', '탭 정리', 'b', 'completed', 0)")
    info = tabjudge._session(conn, "a")
    ev = tabjudge.evidence(conn, tab("S1", "a"), info, "export GITHUB_TOKEN=ghp_abcdefghijklmnopqrstuvwxyz0123\n❯ ", 260.0)
    conn.close()
    assert "ghp_" not in ev["screen"]
    assert ev["tasks"] == ["#1 done 리뷰 반영"] and ev["handoffs_received"] == ["completed 탭 정리"]
    assert ev["minutes_since_turn_end"] == 1 and ev["session_ended"] is False
    json.dumps(ev)


def test_clean_ai_runs_tab_judge_only_with_summarizer(tmp_path, monkeypatch):
    snap = snapshot.Snapshot(tmp_path, [], [], {}, True, True, [], 0.0)
    monkeypatch.setattr(snapshot, "gather", lambda *args: snap)
    monkeypatch.setattr(cli.sync_mod, "sync", lambda *args: None)
    calls = []
    monkeypatch.setattr(tabjudge, "run", lambda apply, command: calls.append((apply, command)))
    args = Namespace(root=str(tmp_path), idle_days=14, apply=True, interactive=False, ai=True)
    monkeypatch.delenv("STONER_SUMMARIZER", raising=False)
    from stoner import ingress
    with monkeypatch.context() as missing_cli:
        missing_cli.setattr(ingress.shutil, "which", lambda name: None)
        cli.cmd_gc(args)
    assert calls == []

    cli.cmd_gc(args)
    monkeypatch.setenv("STONER_SUMMARIZER", "claude -p")
    cli.cmd_gc(args)
    args.ai = False
    cli.cmd_gc(args)
    assert calls == [(True, 'claude -p --model sonnet --tools "" --strict-mcp-config'), (True, "claude -p")]
