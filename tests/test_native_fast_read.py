"""권한 생략이 아닌 세션의 Bash 에 stoner 글자가 있을 때: Python guard 가 낼 수 있는 답은 읽기 빠른 허용(fast_read)뿐.
Rust hook 은 그 허용이 확실히 안 되는 명령(readonly.command 가 None)만 Python 없이 끝내고, 허용될 수 있으면 넘김.
같은 명령을 두 hook 에 보내 출력이 같은지(허용·무응답 모두), 확실한 것은 Rust 가 혼자 끝내는지 봄."""
import itertools
import json
import sqlite3

import pytest

from tests.test_native_guard_paths import PY, SID, box, run_hook  # noqa: F401 — box 는 fixture

NATIVE = [
    "stoner send --reply ab12 'done: a > b'", "stoner ack ab12 --state completed", "stoner inbox",
    "stoner memo --title x body", "cargo build --release", "pytest -q", "make test", "git commit -m x",
    "git add -A && git commit -m 'm'", "git checkout -b x", "cat x | stoner send --to s", "npm test",
    "ls && stoner send x", "echo hi > out.txt", "stoner log > out.txt", "git -c a=b status", "git --git-dir=x log",
    "stoner task done 3", "stoner memo --search", "stoner tag add x", "stoner -- query", "uv run pytest",
    "python3 -m pytest", "git fetch origin", "rm -rf build", "cd sub && cargo test",
]
MAYBE = [
    "stoner query 'SELECT 1'", "stoner log -n 5", "stoner status", "stoner who", "stoner search rust",
    "stoner task list", "stoner tag", "stoner goal show 3", "stoner memo --search x --all", "stoner net status ab",
    "stoner --help", "stoner send -h", "ls", "cat plain.txt", "grep -rn x .", "git status", "git log -1",
    "git diff HEAD", "ls | wc -l", "cat plain.txt > /dev/null", "echo stoner", "stoner status && ls",
    "find . -name x", "sed -n 1p plain.txt", "awk '{print}' plain.txt", "sort plain.txt", "jq . x.json",
    "cd sub && ls", "x=1", "FOO=1 ls", "stoner status 2>&1",
]
DELEGATE_PARSE = ["echo $HOME && stoner send x", "stoner send `id`", "ls *.txt; stoner send x", "(stoner send x)",
                  "stoner send x\nstoner ack y", "/usr/local/bin/stoner send x", "stoner send x # c", "git push"]
HEADS = ["stoner send x", "stoner status", "ls", "git status", "git commit -m x", "cargo test", "cat plain.txt",
         "echo hi > o.txt", "stoner query 'SELECT 1'", "stoner ack 1"]
COMBOS = [f"{a} {sep} {b}" for a, b in itertools.product(HEADS, HEADS) for sep in ("&&", "|")]


def _env(box):  # noqa: F811
    tmp, work, env = box
    sw = tmp / "stoner-work"
    (sw / "sub").mkdir(parents=True)
    (sw / "plain.txt").write_text("hi")
    return tmp, sw, env


def _payload(command, cwd):
    return {"session_id": SID, "hook_event_name": "PreToolUse", "cwd": str(cwd), "tool_name": "Bash",
            "tool_input": {"command": command}}


def _alone(native_dir, env, payload, tmp):
    out = run_hook([str(native_dir / "stoner-hook")], {**env, "STONER_PYTHON": "/nonexistent/python"}, payload)
    log = tmp / "h/app/data/hook-errors.log"
    delegated = log.exists()
    if delegated:
        log.unlink()
    return out, delegated


@pytest.mark.parametrize("command", NATIVE)
def test_never_fast_read_stays_in_rust(command, native_dir, box):  # noqa: F811
    tmp, cwd, env = _env(box)
    payload = _payload(command, cwd)
    assert run_hook([PY, "-m", "stoner.entry", "hook"], env, payload) == ""
    out, delegated = _alone(native_dir, env, payload, tmp)
    assert out == "" and not delegated, "Rust 가 Python 에 넘김"


@pytest.mark.parametrize("command", MAYBE + DELEGATE_PARSE)
def test_possible_fast_read_goes_to_python(command, native_dir, box):  # noqa: F811
    tmp, cwd, env = _env(box)
    payload = _payload(command, cwd)
    py = run_hook([PY, "-m", "stoner.entry", "hook"], env, payload)
    assert run_hook([str(native_dir / "stoner-hook")], env, payload) == py
    assert _alone(native_dir, env, payload, tmp)[1], "허용될 수 있는 명령을 Rust 가 혼자 끝냄"


def test_golden_pairs_match_python(native_dir, box):  # noqa: F811
    tmp, cwd, env = _env(box)
    diffs, allowed, native = [], 0, 0
    for command in COMBOS:
        payload = _payload(command, cwd)
        py = run_hook([PY, "-m", "stoner.entry", "hook"], env, payload)
        rs = run_hook([str(native_dir / "stoner-hook")], env, payload)
        if rs != py:
            diffs.append((command, py, rs))
        allowed += '"allow"' in py
        out, delegated = _alone(native_dir, env, payload, tmp)
        if not delegated:
            native += 1
            assert py == "" and out == "", command
    assert diffs == []
    assert allowed and native, (allowed, native)  # 허용·무응답 양쪽이 실제로 섞임


@pytest.mark.parametrize("setting,value", [("fast_read", "off"), ("fast_read", "quiet"), ("guard_evaluator", "table"),
                                           ("guard_exceptions", "on")])
def test_settings_match_python(setting, value, native_dir, box):  # noqa: F811
    tmp, cwd, env = _env(box)
    db = sqlite3.connect(env["STONER_DB"])
    with db:
        db.execute("INSERT OR REPLACE INTO setting (key, value) VALUES (?, ?)", (setting, value))
    db.close()
    for command in ["stoner status", "stoner send x", "ls", "git commit -m x"]:
        payload = _payload(command, cwd)
        py = run_hook([PY, "-m", "stoner.entry", "hook"], env, payload)
        assert run_hook([str(native_dir / "stoner-hook")], env, payload) == py, (setting, command)
    if setting == "fast_read" and value == "off":  # 꺼져 있으면 허용이 없음 → Rust 가 끝냄
        assert not _alone(native_dir, env, _payload("stoner status", cwd), tmp)[1]


def test_allow_output_is_real(native_dir, box):  # noqa: F811
    tmp, cwd, env = _env(box)
    out = run_hook([str(native_dir / "stoner-hook")], env, _payload("stoner status", cwd))
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "allow"
