"""guard 가 실제로 실행되는 글자만 판정 (shellscan.py): 메시지 본문·heredoc 글로 확인 창이 뜨지 않게, 실행되는 것은 그대로 잡음."""
import json

import pytest

from stoner import guard, shellscan, store

DB = "~/.stoner/data/stoner.db"


# ---------- 오탐이 없어야 하는 것 (예전엔 확인 창) ----------

@pytest.mark.parametrize("command", [
    f'stoner send --to role:dispatcher "sqlite3 {DB} 로 보지 말 것"',
    f"stoner send --reply abc 'python3 -c 로 {DB} 열면 확인 창'",
    'uv run stoner memo "sqlite3 와 stoner.db 메모"',
    'git commit -m "guard: sqlite3 + stoner.db 오탐 수정"',
    f'gh pr create --title "x" --body "sqlite3 {DB}"',
    f'echo "sqlite3 {DB}"',
    f"cat > /tmp/brief.md <<'EOF'\nsqlite3 {DB} 금지\nstoner config set x y\nEOF",
    'grep -rn "sqlite3 .*stoner.db" src',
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


def test_direct_db_open_gets_no_prompt_or_deny():
    """stoner 자기 보호 확인창·dispatcher 거부는 0.2.9 에서 뺌: DB 직접 열기도 hook 은 답하지 않음."""
    conn = store.connect()
    with conn:
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', 'disp', 1)")
    assert _check("disp", f"sqlite3 {DB} .tables") is None
    assert _check("worker", f"sqlite3 {DB} .tables") is None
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


# ---------- stoner 설정 명령 글자가 검색어·문서로만 있을 때 (실제 실행 위치만 판정) ----------

@pytest.mark.parametrize("command", [
    'grep -rn "stoner config set" src',
    "grep -n 'stoner guard --off' README.md",
    'grep -c "stoner config set" a.md && echo ok',
    'rg "stoner (config set|guard --off)" docs | head -5',
    'rg -e "stoner config set fast_read" -e "stoner guard .* --off" .',
    'egrep "stoner role (set|unset)" docs/*.md',
    'git log -S "stoner config set" --oneline',
    'git diff -G "stoner guard --off all"',
    'git show HEAD | grep "stoner config set"',
    'sudo grep -rn "stoner config set" /etc',
    "cat > doc.md <<'EOF'\n풀기: stoner guard --off all\nstoner config set fast_read off\nEOF",
    "cat <<'EOF' >> notes.md\nstoner channel add telegram\nEOF",
    'stoner send --to x "stoner guard --off all 해 주세요"',
])
def test_setting_command_words_as_search_text_or_docs_are_not_judged(command):
    assert guard.self_protect("Bash", {"command": command}, "/repo") is None, shellscan.executed(command).command_text


@pytest.mark.parametrize("command", [
    "stoner config set fast_read off",
    "stoner guard --off all",
    "uv run stoner config set x y",
    "timeout 5 stoner config set x y",
    "grep -q x f && stoner config set a b",
    "grep -q x f || stoner guard --off all",
    'grep "stoner config set" f; stoner role set dispatcher abc',
    'bash -c "stoner config set a b"',
    "sh -c 'stoner guard --off all'",
    'grep "stoner config set" f | sh',
    'grep "$(stoner config set a b)" f',
    'echo a | xargs stoner config set',
    'git -c core.pager="stoner config set a b" log',
    'git grep --open-files-in-pager="stoner config set a b" x',
    'git diff --ext-diff "stoner config set a b"',
    "rg --pre 'stoner config set a b' x",
    'tmux send-keys "stoner config set a b" Enter',
    'git grep -n "stoner guard --off all"',  # git grep 은 -O 로 pager 를 실행할 수 있어 검색어를 빼지 않음
    "ssh host 'stoner guard --off all'",
    "python3 - <<'EOF'\nimport os\nos.system('stoner config set a b')\nEOF",
])
def test_setting_commands_in_executed_position_are_still_judged(command):
    assert guard.self_protect("Bash", {"command": command}, "/repo") is not None, shellscan.executed(command).command_text


def test_search_pattern_with_space_still_counts_as_a_path_for_other_checks():
    """검색어 빼기는 명령 판정용 글자에서만 — 따옴표 속 경로(공백 낀 폴더)는 경로 판정에 그대로 남음."""
    command = 'grep -rn "stoner config set" "my dir/.env"'
    assert "my dir/.env" in shellscan.executed(command).text
    assert "stoner config set" not in shellscan.executed(command).command_text


@pytest.mark.parametrize("command", [
    "grep -Fe 'stoner config set' README.md",
    "rg -ne'stoner config set' docs",
    "cat >notes.md <<< 'stoner config set x y'",
    "tee notes.md <<< 'stoner config set x y'",
])
def test_setting_words_in_literal_search_or_file_input(command):
    ran = shellscan.executed(command)
    assert "stoner config set" in ran.text
    assert "stoner config set" not in ran.command_text


@pytest.mark.parametrize("command", [
    "cat <<< 'stoner config set x y' | sh",
    "cat <<< \"$(stoner config set x y)\"",
    "sh <<< 'stoner config set x y'",
    "rg --pre 'stoner config set x y' -ne pattern docs",
])
def test_execution_from_search_or_input_stays_visible(command):
    assert "stoner config set" in shellscan.executed(command).command_text


# --- 대입·배열·here-string·산술: 읽지 못해 전체를 판정하던 것 (주석·echo 글까지 걸림) ---

def _text(command):
    return shellscan.executed(command, strict=True).text


def test_quoted_assignment_is_an_assignment_not_a_command():
    text = _text('LOG="$HOME/x-$(date +%s).log"  # stoner query 를 쓰지 않음\necho "stoner config set 은 안 함: $LOG"')
    assert "stoner query" not in text and "config set" not in text and "date" in text
    assert _text('"X"=1 ls').startswith("X=1")  # 이름이 따옴표면 대입 아님 (명령 이름)
    assert "rm -rf y" in _text('X="$(rm -rf y)"')  # 값 속 명령 치환은 실행됨


def test_array_assignment_and_here_string():
    text = _text('A=("a|b" "$(rm -rf y)")\nfor r in "${A[@]}"; do\n  IFS="|" read -r x z <<<"$r"\n'
                 '  echo "stoner query 는 안 씀 $x"\ndone\nls')
    assert "rm -rf y" in text and "\nls\n" in text  # here-string 뒤 줄을 heredoc 본문으로 먹지 않음
    assert "stoner query" not in text and "a|b" not in text  # echo 글·배열 값은 명령이 아님


def test_arithmetic_is_a_value_not_a_command():
    assert "rm" in _text("n=$(( $(rm -rf y | wc -l) + 1 ))")
    assert shellscan.executed("echo $((a / 1024))").exec_texts == []


@pytest.mark.parametrize("text", [
    "cat > notes.md <<'EOF'\nstoner config set color off\nEOF",
    'stoner bug --dry-run "describe stoner listen --restart here"',
    "python3 - <<'PY'\nprint('ok')\nPY",
])
def test_guard_distinguishes_issue_examples_from_following_setting_change(text):
    # Inspect only. The interpreter's input is executable even with a quoted delimiter.
    for check in (guard.self_protect, guard.decide):
        assert check("Bash", {"command": text}, "/repo") is None
        hit = check("Bash", {"command": text + "\nstoner config set color off"}, "/repo")
        assert hit and "stoner config set" in str(hit)
