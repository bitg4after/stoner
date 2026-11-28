import json
from pathlib import Path

import pytest

from stoner import importer, store


def repo(tmp_path, name):
    d = tmp_path / "code" / name
    (d / "src").mkdir(parents=True)
    (d / ".git").write_text("gitdir: /x")
    return d


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    return tmp_path


def claude_lines(sid, a, b):
    url = "https://github.com/o/r/pull/7"
    base = {"sessionId": sid, "cwd": str(a), "version": "2.1.0"}
    return [
        {**base, "type": "user", "timestamp": "2026-11-02T01:00:00Z", "message": {"content": "리뷰해 줘"}},
        {**base, "type": "assistant", "timestamp": "2026-11-02T01:01:00Z", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": str(b / "src/x.py")}},
            {"type": "tool_use", "id": "t2", "name": "Edit", "input": {"file_path": str(a / "src/y.py")}},
            {"type": "tool_use", "id": "t3", "name": "Bash", "input": {"command": "gh pr create --base dev"}},
            {"type": "tool_use", "id": "t4", "name": "Bash", "input": {"command": "python3 scan.py  # gh pr create 찾기"}}]}},
        {**base, "type": "user", "timestamp": "2026-11-02T01:02:00Z", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t3", "content": f"Creating...\n{url}\nShell cwd was reset to /x"},
            {"type": "tool_result", "tool_use_id": "t4", "content": "https://github.com/o/r/pull/1\nhttps://github.com/o/r/pull/2"}]}},
        {"type": "custom-title", "customTitle": "로그인 수정", "sessionId": sid},
    ]


def write_jsonl(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n")


def test_import_rebuilds_sessions_worktrees_and_prs(env):
    a, b, c = repo(env, "A"), repo(env, "B"), repo(env, "C")
    write_jsonl(env / ".claude/projects/p/s-claude.jsonl", claude_lines("s-claude", a, b))
    patch = f"*** Begin Patch\n*** Update File: {c}/src/z.py\n*** End Patch"
    write_jsonl(env / ".codex/sessions/2026/11/02/rollout-x.jsonl", [
        {"timestamp": "2026-11-02T02:00:00Z", "type": "session_meta",
         "payload": {"id": "s-codex", "cwd": str(c), "cli_version": "0.1"}},
        {"timestamp": "2026-11-02T02:01:00Z", "type": "response_item", "payload": {"type": "message", "role": "user"}},
        {"timestamp": "2026-11-02T02:02:00Z", "type": "response_item",
         "payload": {"type": "custom_tool_call", "name": "apply_patch", "call_id": "c1", "input": patch}},
    ])
    counts = importer.run(3650, quiet=True)
    assert counts["new"] == 2
    conn = store.connect()
    rows = conn.execute("SELECT session_id, agent, title, ended_at IS NOT NULL, last_prompt_at IS NOT NULL "
                        "FROM agent_session ORDER BY 1").fetchall()
    assert rows == [("s-claude", "claude", "로그인 수정", 1, 1), ("s-codex", "codex", None, 1, 1)]
    links = {(s, Path(p).name): w is not None for s, p, w in
             conn.execute("SELECT session_id, worktree_path, worked_at FROM session_worktree")}
    assert links == {("s-claude", "A"): True, ("s-claude", "B"): False, ("s-codex", "C"): True}
    # gh pr create 결과의 주소 줄만 PR 생성으로 셈. 다른 명령 출력의 주소는 안 셈
    assert conn.execute("SELECT url FROM session_pr").fetchall() == [("https://github.com/o/r/pull/7",)]
    importer.run(3650, quiet=True)  # 다시 돌려도 중복 없음
    assert conn.execute("SELECT COUNT(*) FROM session_worktree").fetchone() == (3,)
    assert conn.execute("SELECT touches FROM session_worktree WHERE session_id = 's-claude' "
                        "AND worktree_path LIKE '%/A'").fetchone() == (4,)


def test_import_keeps_hook_rows_and_fills_missing(env):
    a, b = repo(env, "A"), repo(env, "B")
    write_jsonl(env / ".claude/projects/p/s-claude.jsonl", claude_lines("s-claude", a, b))
    conn = store.connect()
    with conn:
        conn.execute("INSERT INTO agent_session (session_id, agent, pid, started_at, last_seen_at) "
                     "VALUES ('s-claude', 'claude', 123, 5, 6)")
        conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, touches) "
                     "VALUES ('s-claude', ?, 5, 6, 9)", (str(a),))
    counts = importer.run(3650, quiet=True)
    assert counts.get("new", 0) == 0 and counts["old"] == 1
    assert conn.execute("SELECT pid, ended_at FROM agent_session").fetchone() == (123, None)  # 세션 행은 그대로
    touches, worked = conn.execute("SELECT touches, worked_at FROM session_worktree WHERE worktree_path = ?",
                                   (str(a),)).fetchone()
    assert touches == 9 and worked is not None  # hook 기록은 두고, 빠진 '작업함' 만 채움
