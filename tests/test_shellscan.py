"""guard 가 실제로 실행되는 글자만 판정 (shellscan.py): 메시지 본문·heredoc 글로 확인 창이 뜨지 않게, 실행되는 것은 그대로 잡음."""
import json

import pytest

from stoner import guard, shellscan, store

DB = "~/.stoner/data/stoner.db"


# ---------- 오탐이 없어야 하는 것 (예전엔 확인 창) ----------

@pytest.mark.parametrize("command", [
    f'stoner send --to role:dispatcher "sqlite3 {DB} 로 보지 말 것"',
    f"stoner send --reply abc 'python3 -c 로 {DB} 열면 확인 창'",
    f'uv run stoner memo "sqlite3 와 stoner.db 메모"',
    f'git commit -m "guard: sqlite3 + stoner.db 오탐 수정"',
    f'gh pr create --title "x" --body "sqlite3 {DB}"',
    f'echo "sqlite3 {DB}"',
    f"cat > /tmp/brief.md <<'EOF'\nsqlite3 {DB} 금지\nstoner config set x y\nEOF",
    f'grep -rn "sqlite3 .*stoner.db" src',
    'stoner send --to role:dispatcher "stoner config set wake_terminal on 해 주세요"',
])
def test_text_is_not_judged(command):
    assert guard.self_protect("Bash", {"command": command}, "/repo") is None


# ---------- 실행되는 것은 그대로 ----------

@pytest.fixture
def data(monkeypatch, tmp_path):
    """실제로 있는 데이터 폴더 (경로 판정이 HOME 위치·심볼릭 링크에 흔들리지 않게)."""
    monkeypatch.setenv("STONER_HOME", str(tmp_path / ".stoner"))
    monkeypatch.setenv("STONER_DB", str(tmp_path / ".stoner/data/stoner.db"))
    store.connect().close()
    return store.data_dir().resolve()


@pytest.mark.parametrize("command", [
    "sqlite3 {db} .tables",
    "cat {db} | sqlite3",
    "python3 - <<'EOF'\nimport sqlite3\nsqlite3.connect('{db}')\nEOF",
    'bash -c "sqlite3 {db} .dump"',
    'stoner send --to x "$(sqlite3 {db} .dump)"',
    'echo hi > "{data}/x"',  # 리다이렉트 대상은 메시지가 아님
    "stoner config set wake_terminal on",
])
def test_executed_text_is_still_judged(data, command):
    command = command.format(db=data / "stoner.db", data=data)
    assert guard.self_protect("Bash", {"command": command}, "/repo") is not None


def test_unparsable_command_is_judged_whole():
    command = 'stoner send "abc'
    assert shellscan.executed(command).text == command and shellscan.executed(command).exec_texts == [command]


@pytest.mark.parametrize("command, decision", [
    ('stoner send --to x "$(cat ~/.ssh/id_rsa)"', guard.DENY),   # 명령 치환은 실행됨
    ('stoner send --to x "token $GITHUB_TOKEN"', guard.DENY),    # 큰따옴표 안 변수 확장
    ('cat "my dir/.env"', guard.DENY),                           # 따옴표 속 경로는 남김
    ('git commit -m "x" && git push', guard.ASK),
    ('stoner send --to x "git push 해도 되나요?"', None),
    ('stoner send --to x "cat ~/.ssh/id_rsa 하지 말 것"', None),
])
def test_guarded_session_decisions(command, decision):
    verdict = guard.decide("Bash", {"command": command}, "/repo")
    assert (verdict[0] if verdict else None) == decision


def test_spoofed_sender_still_caught():
    assert guard.decide("Bash", {"command": 'stoner send --from other --to x "hi"'}, "/repo", "me")[0] == guard.DENY


# ---------- dispatcher 는 확인 창 대신 거부 ----------

def _check(sid, command):
    out = guard.check({"session_id": sid, "tool_name": "Bash", "tool_input": {"command": command}, "cwd": "/repo"})
    return json.loads(out)["hookSpecificOutput"] if out else None


def test_dispatcher_gets_deny_with_alternatives():
    conn = store.connect()
    with conn:
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', 'disp', 1)")
    out = _check("disp", f"sqlite3 {DB} .tables")
    assert out["permissionDecision"] == guard.DENY
    assert "stoner inbox --all" in out["permissionDecisionReason"] and ".brief/" in out["permissionDecisionReason"]
    other = _check("worker", f"sqlite3 {DB} .tables")
    assert other["permissionDecision"] == guard.ASK
    assert _check("disp", f'stoner send --to x "sqlite3 {DB}"') is None


# ---------- 우회 막기 (실행되는 글을 메시지·heredoc 으로 잘못 보던 것) ----------

@pytest.mark.parametrize("command", [
    # 산술 명령 (( … )) 의 << 는 시프트 → 다음 줄은 heredoc 본문이 아니라 실행됨
    "(( y = 1<<EOF ))\nsqlite3 {db} .dump\nEOF",
    "(( y = 1<<EOF ))\ncat {data}/listen.log\nEOF",
    "(( $(sqlite3 {db} 'select 1') ))",
    # 명령 이름이 변수: 무엇을 실행할지 모름 → heredoc·인자를 빼지 않음
    "\"$SHELL\" <<'EOF'\nsqlite3 {db} .dump\nEOF",
    "read -r a b c <<'EOF'\nsqlite3 {db} .dump\nEOF\n$a $b $c",
    "printf -v x '%s' 'sqlite3 {db} .dump'; $x",
    "printf -v p '%s' '{data}/listen.log'; cat \"$p\"",
    "read -r p <<'EOF'\n{data}/listen.log\nEOF\ncat \"$p\"",
    # 따옴표로 감싼 옵션은 argparse 가 옵션으로 읽음
    "stoner send hi \"--attach={db}\" --to role:dispatcher",
])
def test_bypasses_are_judged(data, command):
    command = command.format(db=data / "stoner.db", data=data)
    assert guard.self_protect("Bash", {"command": command}, "/repo") is not None, shellscan.executed(command).text


@pytest.mark.parametrize("command, decision", [
    ("(( y = 1<<EOF ))\ngit push origin main\nEOF", guard.ASK),
    ("read -r a <<'EOF'\ngit push\nEOF\n$a", guard.ASK),
    ('stoner send hi "--from=other"', guard.DENY),
    ("stoner send hi '--from' other", guard.DENY),
])
def test_guarded_bypasses_are_judged(command, decision):
    verdict = guard.decide("Bash", {"command": command}, "/repo", "me")
    assert (verdict[0] if verdict else None) == decision, shellscan.executed(command).text


def test_arithmetic_is_not_a_heredoc_but_message_text_still_dropped():
    assert guard.self_protect("Bash", {"command": f'(( n = 1<<3 )) && stoner send --to x "sqlite3 {DB}"'}, "/repo") is None


# ---------- 다른 명령의 인자로 나온 stoner 낱말 (사후 리뷰 ①) ----------

@pytest.mark.parametrize("command, decision", [
    ('cat stoner send "~/.ssh/id_rsa"', guard.DENY),        # cat 이 stoner·send·경로 세 파일을 읽음 — 경로는 글이 아님
    ("cat stoner send '~/.aws/credentials'", guard.DENY),
    ('head stoner memo "my dir/.env"', guard.DENY),
    ('uv run stoner send --to x "cat ~/.ssh/id_rsa 하지 말 것"', None),  # 실행기 뒤 stoner 는 그대로 메시지 명령
    ('uvx stoner send --to x "cat ~/.ssh/id_rsa 하지 말 것"', None),
    ('sudo stoner send --to x "cat ~/.ssh/id_rsa 하지 말 것"', None),
])
def test_stoner_word_as_another_commands_argument(command, decision):
    verdict = guard.decide("Bash", {"command": command}, "/repo")
    assert (verdict[0] if verdict else None) == decision, shellscan.executed(command).text


def test_quoted_db_path_after_stoner_word_is_still_judged(data):
    db = data / "stoner.db"
    for command in (f'cat stoner query "{db}"', f'cat stoner send "{db}"', f'uv run cat stoner query "{db}"'):
        assert str(db) in shellscan.executed(command).text, command
        assert guard.self_protect("Bash", {"command": command}, "/repo") is not None, command
    # 실행기 옵션이 값을 받으면 어디까지가 옵션인지 모름 → 빼지 않음 (보수적)
    assert str(db) in shellscan.executed(f'uv run --with x stoner send "{db}"').text
