"""권한 생략(bypassPermissions) 세션의 PreToolUse: Bash 가 아닌 도구는 Rust hook 이 guard_bypass 가 통과시킬 것이 확실할 때만
Python 없이 끝냄. 비밀값·에이전트 설정으로 보이는 경로, 작업 폴더·임시 폴더 밖 쓰기는 Python 이 판정해 거부 문구를 냄.
같은 입력을 Python hook 과 Rust hook 에 보내 출력이 같은지, 통과할 호출이 Rust 에서 끝나는지 봄."""
import pytest

from tests.test_native_guard_paths import PY, SID, box, run_hook  # noqa: F401 — box 는 fixture

# (도구, 입력 만들기) — work·home 은 box 의 cwd·HOME
NATIVE = [
    ("Read", lambda w, h: {"file_path": str(w / "plain.txt")}),
    ("Read", lambda w, h: {"file_path": "plain.txt"}),
    ("Grep", lambda w, h: {"pattern": "x", "path": str(w)}),
    ("Glob", lambda w, h: {"pattern": "**/*.md"}),
    ("Read", lambda w, h: {"file_path": str(h / "notes.md")}),  # 읽기는 작업 폴더 밖이어도 비밀값만 봄
    ("Edit", lambda w, h: {"file_path": str(w / "plain.txt"), "old_string": "a", "new_string": "b"}),
    ("Write", lambda w, h: {"file_path": str(w / "s/new.txt"), "content": "x"}),
    ("MultiEdit", lambda w, h: {"file_path": "plain.txt", "edits": []}),
    ("TodoWrite", lambda w, h: {"todos": []}),
    ("WebFetch", lambda w, h: {"url": "https://example.com", "prompt": "x"}),
    ("mcp__x__create_issue", lambda w, h: {"title": "x"}),
    ("Task", lambda w, h: {"prompt": "x", "file_path": str(h / ".ssh/id_rsa")}),  # 파일 도구가 아니면 경로를 안 봄
]
# Python 이 거부하거나(비밀값·설정·밖 쓰기) Rust 가 확실하지 않아 넘기는 호출
DELEGATED = [
    ("Read", lambda w, h: {"file_path": str(w / ".env")}),
    ("Read", lambda w, h: {"file_path": str(w / ".env.example")}),  # Python 은 통과, Rust 는 넓게 넘김
    ("Read", lambda w, h: {"file_path": str(h / ".ssh/config")}),
    ("Grep", lambda w, h: {"pattern": "x", "path": str(h / ".aws")}),
    ("Read", lambda w, h: {"file_path": str(w / "server.pem")}),
    ("Read", lambda w, h: {"file_path": str(w / "client_secret.json")}),
    ("Edit", lambda w, h: {"file_path": str(w / "CLAUDE.md"), "old_string": "a", "new_string": "b"}),
    ("Write", lambda w, h: {"file_path": str(w / ".git/hooks/pre-commit"), "content": "x"}),
    ("Write", lambda w, h: {"file_path": str(w / "mise.toml"), "content": "x"}),
    ("Write", lambda w, h: {"file_path": str(w / ".claude/settings.json"), "content": "x"}),
    ("Write", lambda w, h: {"file_path": str(h / "outside.txt"), "content": "x"}),
    ("Edit", lambda w, h: {"file_path": "../home/outside.txt", "old_string": "a", "new_string": "b"}),
    ("Write", lambda w, h: {"file_path": str(w / ".env.local"), "content": "x"}),
    ("Bash", lambda w, h: {"command": "echo hi > ~/outside.txt"}),
]


def _payload(tool, make, work, home):
    return {"session_id": SID, "hook_event_name": "PreToolUse", "cwd": str(work), "tool_name": tool,
            "tool_input": make(work, home), "permission_mode": "bypassPermissions"}


def _box(box):  # noqa: F811
    tmp, work, env = box
    home = tmp / "home"
    (home / ".ssh").mkdir()
    (home / ".aws").mkdir()
    return tmp, work, home, env


@pytest.mark.parametrize("i", range(len(NATIVE)), ids=[f"{t}-{i}" for i, (t, _) in enumerate(NATIVE)])
def test_bypass_non_bash_tool_stays_in_rust(i, native_dir, box):  # noqa: F811
    tmp, work, home, env = _box(box)
    payload = _payload(*NATIVE[i], work, home)
    assert run_hook([PY, "-m", "stoner.entry", "hook"], env, payload) == ""
    rs = run_hook([str(native_dir / "stoner-hook")], {**env, "STONER_PYTHON": "/nonexistent/python"}, payload)
    assert rs == ""
    assert not (tmp / "h/app/data/hook-errors.log").exists(), "Rust 가 Python 에 넘김"


@pytest.mark.parametrize("i", range(len(DELEGATED)), ids=[f"{t}-{i}" for i, (t, _) in enumerate(DELEGATED)])
def test_bypass_risky_tool_matches_python(i, native_dir, box):  # noqa: F811
    tmp, work, home, env = _box(box)
    payload = _payload(*DELEGATED[i], work, home)
    py = run_hook([PY, "-m", "stoner.entry", "hook"], env, payload)
    assert run_hook([str(native_dir / "stoner-hook")], env, payload) == py
    rs = run_hook([str(native_dir / "stoner-hook")], {**env, "STONER_PYTHON": "/nonexistent/python"}, payload)
    # 넘길 Python 이 없음: 판정하지 못한 호출은 거부하고 기록함
    assert '"permissionDecision":"deny"' in rs and (tmp / "h/app/data/hook-errors.log").exists(), "Rust 가 혼자 끝냄"


def test_python_denies_the_risky_writes(native_dir, box):  # noqa: F811
    """위 목록이 공허하지 않게: 거부해야 할 쓰기·비밀값 읽기를 Python 이 실제로 거부함."""
    tmp, work, home, env = _box(box)
    for tool, make in DELEGATED:
        if tool == "Bash" or "example" in str(make(work, home)):
            continue
        out = run_hook([PY, "-m", "stoner.entry", "hook"], env, _payload(tool, make, work, home))
        assert '"deny"' in out, (tool, make(work, home))
