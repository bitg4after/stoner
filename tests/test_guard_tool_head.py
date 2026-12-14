"""#237 남은 오탐: 경로 앞부분만 변수·치환인 개발 도구(`"$VENV/bin/pytest"`)는 펼쳐서 같은 규칙으로 판정."""
import json

import pytest

from stoner import guard, store


def _decide(command: str):
    out = guard.check({"session_id": "s", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                       "tool_input": {"command": command}, "cwd": "/repo"})
    return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else None


@pytest.mark.parametrize("command", [
    '"$VENV/bin/pytest" -q tests',
    '"${VIRTUAL_ENV}/bin/python" -m pytest -q',
    'PYTHONPATH=src "$(git rev-parse --show-toplevel)/.venv/bin/python" -m pytest -q',
    'PYTHONPATH="$PWD/src" "$(git rev-parse --show-toplevel)/.venv/bin/pytest" -x',
    '"$HOME/stoner/.venv/bin/pytest" -q',
    '$HOME/stoner/.venv/bin/pytest -q',
    '"$ROOT/.venv/bin/ruff" check src',
    'cd /repo && "$VENV/bin/python3.12" -m pytest',
])
def test_venv_tool_behind_variable_runs_without_asking(command):
    assert _decide(command) is None


@pytest.mark.parametrize("command", [
    '"$VENV/bin/python" -m stoner config set a b',                  # 펼친 명령도 같은 규칙으로
    '"$(stoner config set a b)/bin/pytest"',                         # 치환 속 명령은 따로 판정
    '$VENV/bin/pytest -q',                                           # 큰따옴표 밖: 값이 낱말로 나뉠 수 있음
    '$(git rev-parse --show-toplevel)/.venv/bin/pytest -q',
    'HOME="x y"; $HOME/stoner/.venv/bin/pytest -q',                  # 이 명령에서 HOME 을 바꿈
    'export HOME=/tmp/a; $HOME/bin/pytest',
    '"$VENV/bin/stoner" config set a b',                             # 개발 도구가 아님
    '"$VENV/bin/rm" -rf x',
    '"$A$B/bin/pytest"',                                             # 변수 둘
    '"$VENV/bin/pytest" && "$X" -rf /',                              # 뒤 명령은 여전히 모름
    'sudo "$VENV/bin/pytest"',
])
def test_still_asks(command):
    assert _decide(command) == "ask"


def test_expanded_interpreter_code_is_still_judged():
    db = store.db_path()
    command = f'"$VENV/bin/python" -c "import sqlite3; sqlite3.connect(\'{db}\').execute(\'DELETE FROM message\')"'
    assert _decide(command) == "ask"
    assert _decide(f"python3 -c \"import sqlite3; sqlite3.connect('{db}').execute('DELETE FROM message')\"") == "ask"
