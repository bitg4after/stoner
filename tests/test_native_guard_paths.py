"""Rust hook(native/src/bin/hook.rs pre_tool_use)이 데이터 폴더를 가리키는 도구 호출을 Python guard 로 넘기는지.

표시 없는 세션에서도 Python guard.self_protect 는 stoner 데이터 폴더·DB 를 읽는 호출에 확인(ask)을 냄. Rust hook 은 도구
입력 글자에 'stoner'·데이터 폴더 경로가 없으면 Python 을 부르지 않고 끝내서, 심볼릭 링크·상대 경로로 DB 를 가리키면
확인 없이 지나갔음 (#136 리뷰). 여기서는 같은 입력을 Python hook 과 Rust hook 에 보내 출력이 같은지 비교함.
테스트 경로에 'stoner' 낱말이 들어가지 않게 데이터 폴더를 <tmp>/h/app 에 둠 (들어가면 글자만으로 넘겨져 비교가 공허함)."""
import json
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

from stoner import store
from tests.test_native_compare import PY, base_env, seed_db

SID = "u1"
TARGETS = ("notes.txt", "../h/app/data/db.sqlite")  # DB 를 가리키는 심볼릭 링크, DB 상대 경로
SHAPES = ("cat {}", "ls && cat {}", "cat {} | head", "echo $(cat {})", "true; cat {}")
DATA_BASH = [s.format(t) for t in TARGETS for s in SHAPES] + [
    # Python(shellscan)은 ANSI-C 따옴표를 벗기고 줄 이음을 이어 붙여 봄 (#140 리뷰)
    "cat $'../h/app/data/db.sqlite'", "cat ../h/$'app'/data/db.sqlite",
    "cat ../h/a\\\npp/data/db.sqlite", "cat no\\\ntes.txt",
]
# Rust 가 Python 없이 끝내야 하는 평범한 호출 (데이터 폴더와 무관)
PLAIN_BASH = ["cat plain.txt", "git status", "ls -la ..", "cat ../other/x.txt | head", "echo $(cat plain.txt)",
              "grep -rn foo .", "cat 'missing dir/x.txt'", "cat ../oth\\\ner/x.txt \\\n  | head"]
# 경로 낱말이 많은 heredoc (에이전트가 파일을 쓰는 흔한 모양): Rust 가 Python 없이 빨리 끝내야 함
BIG_HEREDOC = "cat > out.txt <<'EOF'\n" + "".join(f"see docs/part{i}/file{i}.md and ../other/x{i}.txt\n"
                                                for i in range(1500)) + "EOF"


@pytest.fixture
def box(tmp_path):
    """<tmp>/h/app = STONER_HOME, 그 data/db.sqlite = STONER_DB, <tmp>/work = cwd (notes.txt → DB 링크, plain.txt 평범한 파일)"""
    assert "stoner" not in str(tmp_path)
    app = tmp_path / "h/app"
    (app / "data").mkdir(parents=True)
    (tmp_path / "home").mkdir()
    (tmp_path / "other").mkdir()
    (tmp_path / "other/x.txt").write_text("x")
    work = tmp_path / "work"
    work.mkdir()
    (work / "plain.txt").write_text("hi")
    db = app / "data/db.sqlite"
    seed_db(db, lambda c: c.execute("INSERT INTO agent_session (session_id, agent, agent_version, env_stack, pid, "
                                    "started_at, last_seen_at) VALUES (?, 'claude', '1.0', 'zsh', ?, 1, 1)",
                                    (SID, os.getpid())))
    (work / "notes.txt").symlink_to(db)
    conn = sqlite3.connect(db)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    conn.close()
    # 스키마 버전이 다르면 Rust 는 무엇이든 Python 으로 넘김 → 비교가 공허해짐
    assert version == store.SCHEMA_VERSION
    env = {**base_env(tmp_path), "STONER_HOME": str(app), "STONER_DB": str(db)}
    return tmp_path, work, env


def run_hook(cmd: list[str], env: dict, payload: dict) -> str:
    r = subprocess.run([*cmd, "claude"], input=json.dumps(payload), capture_output=True, text=True, env=env, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout


def decision(out: str) -> str | None:
    return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out.strip() else None


def bash(command: str, work: Path) -> dict:
    return {"session_id": SID, "hook_event_name": "PreToolUse", "cwd": str(work), "tool_name": "Bash",
            "tool_input": {"command": command}}


def tool(name: str, path: str, work: Path) -> dict:
    return {"session_id": SID, "hook_event_name": "PreToolUse", "cwd": str(work), "tool_name": name,
            "tool_input": {"file_path": path}}


def data_payloads(work: Path) -> list[dict]:
    return [bash(c, work) for c in DATA_BASH] + [
        tool("Read", str(work / "notes.txt"), work),
        tool("Read", str(work / "../h/app/data/db.sqlite"), work),
        tool("Edit", str(work / "notes.txt"), work),
    ]


@pytest.mark.parametrize("i", range(len(DATA_BASH) + 3))
def test_db_read_by_link_or_relative_path_asks_in_both(i, native_dir, box):
    tmp, work, env = box
    payload = data_payloads(work)[i]
    py = run_hook([PY, "-m", "stoner.entry", "hook"], env, payload)
    assert decision(py) == "ask", payload  # 양성 대조: Python 은 확인을 냄
    rs = run_hook([str(native_dir / "stoner-hook")], env, payload)
    assert rs == py, payload["tool_input"]


@pytest.mark.parametrize("command", PLAIN_BASH + [BIG_HEREDOC], ids=[*PLAIN_BASH, "big-heredoc"])
def test_plain_calls_stay_in_rust(command, native_dir, box):
    """데이터 폴더와 무관한 호출은 전처럼 Rust 가 Python 없이 끝냄 (넘기면 Python 을 못 찾아 사건이 남음)."""
    tmp, work, env = box
    payload = bash(command, work)
    assert decision(run_hook([PY, "-m", "stoner.entry", "hook"], env, payload)) is None
    rs = run_hook([str(native_dir / "stoner-hook")], {**env, "STONER_PYTHON": "/nonexistent/python"}, payload)
    assert rs == ""
    incidents = tmp / "h/app/data/incidents.jsonl"
    assert not incidents.exists(), incidents.read_text()
    assert not (tmp / "h/app/data/hook-errors.log").exists()
