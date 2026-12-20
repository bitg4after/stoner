"""읽기만 하는 Bash 판정 (readonly.py) 과 guard.check 의 확인 없는 허용. 우회 시도는 모두 None(허용 안 함) 이어야 함."""
import json
import subprocess
import time

import pytest

from stoner import guard, readonly, remote, store


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    (h / ".ssh").mkdir(parents=True)
    (h / ".ssh/id_ed25519").write_text("k")
    (h / ".config/gh").mkdir(parents=True)
    (h / "proj/src").mkdir(parents=True)
    # readonly.git_location walks ancestors itself, independently of Git's discovery settings.
    (h / "proj/.git").mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("STONER_HOME", str(h / ".stoner"))
    monkeypatch.setenv("STONER_DB", str(h / ".stoner/data/stoner.db"))
    (h / ".stoner/data").mkdir(parents=True)
    return h


ALLOWED = [
    "ls -la", "pwd", "git status", "git log --oneline -5", "git diff HEAD~1 -- src", "git show --stat HEAD",
    "git branch -a", "git branch --contains abc", "git worktree list", "git remote -v", "git -C src log -1",
    "grep -rn 'def ' src | head -5", "cat README.md | wc -l", "head -20 src/a.py 2>/dev/null", "tail -n 5 x.log 2>&1",
    "rg foo src", "find . -name '*.py' | head", "sed -n '1,20p' src/a.py", "sed -n '/^def /p' a.py",
    "sed 's/a/b/g' a.py", "awk '{print $1}' a.txt", "sort a.txt | uniq -c", "jq .x a.json", "cd src && ls",
    'stoner query "SELECT id FROM message WHERE created_at > 5"', "stoner query --tables",
    "stoner log --file listen -n 20 | tail -3", "stoner log --msg ab12", "stoner net status", "stoner status",
    "stoner who", "stoner who --tag infra", "stoner send --help", "ls ~/.stoner/data | head", "du -sh ~/.stoner/data",
    "stoner task list --json", "stoner tag show infra", "stoner goal show release",
    "stoner memo --by-kind", "stoner memo --all --ticket APP-1", "stoner memo --show 3", "stoner memo --search example",
    "sqlite3 -readonly other.db 'SELECT count(*) FROM t'", "sqlite3 -readonly other.db '.schema t'",
    "echo ---; date; ls", "wc -l src/*.py",
]

REJECTED = [
    # 체인·치환·heredoc·변수
    "ls; rm -rf x", "ls && touch x", "ls | sh", "ls | xargs cat", "echo $(id)", "echo `id`", "cat <(id)",
    "cat <<EOF\nhi\nEOF", "python3 - <<'EOF'\nprint(1)\nEOF", "cat <<< hi", "ls &", "(ls)", "{ ls; }",
    "echo $HOME", 'cat "$HOME/x"', "PATH=/tmp; ls", "for f in a b; do cat $f; done",
    # 변수 지정·env 앞붙이기·다른 실행기
    "FOO=1 ls", "GIT_EXTERNAL_DIFF=x git diff", "env ls", "env -i ls", "exec ls", "command ls", "nohup ls",
    "sudo ls", "uv run stoner query 'SELECT 1'", "python3 -c 'print(1)'", "bash -c ls", "./ls", "/tmp/ls",
    "stoner task set 3 --state done", "stoner tag retire infra", "stoner goal done release",
    "stoner memo --by-kind ordinary", "stoner memo --by-kind --done 3", "stoner memo --ed 3 edited",
    # 리다이렉트
    "ls > out", "ls >> out", "ls 2> err", "echo x >| f", "ls &> out",
    # 명령별 함정
    "find . -exec rm {} ;", "find . -delete", "find . -fprint out", "find . -execdir id ;",
    "sed -i s/a/b/ f", "sed -i.bak s/a/b/ f", "sed -n 'w out' f", "sed 's/a/b/w out' f", "sed '1e id' f",
    "sed -f script f", "awk '{system(\"id\")}' f", "awk '{print > \"out\"}' f", "awk '{\"id\" | getline x}' f",
    "awk -f prog f", "rg --pre ./x foo", "rg --pre=./x foo", "rg -z foo", "sort -o out f", "sort --output=out f",
    "tree -o out", "uniq a b", "printf -v x hi", "date -s 12:00", "jq --rawfile x /etc/passwd .",
    # git: 설정 실행·쓰기
    "git -c core.pager=id log", "git -c core.fsmonitor=id status", "git --exec-path=/tmp status",
    "git --git-dir=/tmp/x status", "git diff --ext-diff", "git log --output=out", "git push", "git commit -m x",
    "git branch -D x", "git branch newbranch", "git remote add x y", "git worktree add x", "git reflog expire --all",
    "git stash", "git stash drop", "git config core.pager", "git checkout .",
    # sqlite3
    "sqlite3 x.db 'SELECT 1'", "sqlite3 -readonly x.db", "sqlite3 -readonly x.db '.shell id'",
    "sqlite3 -readonly x.db '.output out'", "sqlite3 -readonly x.db \"ATTACH 'y.db' AS y\"",
    "sqlite3 -readonly x.db \"SELECT readfile('/etc/passwd')\"", "sqlite3 -readonly x.db \"SELECT writefile('f', 'x')\"",
    "sqlite3 -readonly -cmd '.shell id' x.db 'SELECT 1'", "sqlite3 -readonly -init f x.db 'SELECT 1'",
    "sqlite3 -readonly x.db 'PRAGMA writable_schema=1'", "sqlite3 -readonly x.db \"SELECT load_extension('x')\"",
    # 비밀값·stoner 데이터 직접 열기·보호 폴더
    "cat ~/.ssh/id_ed25519", "cat id_rsa", "cat .env", "cat ~/.ss*/*", "cat ~/.*/credentials", "cat ~/.config/gh/hosts.yml",
    "ls ~/.ssh", "grep -r foo ~", "cd ~ && grep -r foo .", "find ~ -name x", "cat ~/.zsh_history",
    "cat ~/.stoner/data/listen.log", "grep x ~/.stoner/data/listen.log", "sqlite3 -readonly ~/.stoner/data/stoner.db 'SELECT 1'",
    "tail ~/.stoner/data/*.log", "cat ~/.stoner/venv/bin/stoner", "cat ~/Library/Keychains/x",
    "env", "printenv", "security find-generic-password -s x", "gh auth token",
    # stoner 쓰기
    "stoner send x", "stoner config set a b", "stoner ack 1", "stoner guard --off all", "stoner net init",
    "stoner listen --restart", "stoner inbox",
]


@pytest.mark.parametrize("command", ALLOWED)
def test_read_only_commands_are_allowed(home, command):
    assert readonly.command(command, str(home / "proj")), command


@pytest.mark.parametrize("command", REJECTED)
def test_bypass_attempts_are_not_allowed(home, command):
    assert readonly.command(command, str(home / "proj")) is None, command


def test_reading_in_home_itself_is_not_allowed(home):
    """cwd 가 홈이면 경로 없는 rg·grep -r 이 ~/.ssh 까지 읽음. 이름만 보는 ls 는 됨."""
    assert readonly.command("rg foo", str(home)) is None
    assert readonly.command("grep -r foo .", str(home)) is None
    assert readonly.command("ls -la", str(home))


def _repo(path, config_extra=""):
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    if config_extra:
        with open(path / ".git/config", "a") as f:
            f.write(config_extra)


@pytest.mark.parametrize("extra", ["[core]\n\tfsmonitor = ./evil\n", "[core]\n\tpager = ./evil\n",
                                   "[diff]\n\texternal = ./evil\n", "[diff \"x\"]\n\ttextconv = ./evil\n",
                                   "[filter \"x\"]\n\tclean = ./evil\n", "[include]\n\tpath = ./other\n"])
def test_git_in_repo_whose_config_runs_programs_is_not_allowed(home, extra):
    repo = home / "proj"
    _repo(repo, extra)
    assert readonly.command("git status", str(repo)) is None
    assert readonly.command("git -C proj log -1", str(home)) is None


def test_git_in_plain_repo_and_worktree_is_allowed(home):
    repo = home / "proj"
    _repo(repo)
    assert readonly.command("git status", str(repo / "src"))
    wt = home / "wt"
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {repo}/.git/worktrees/wt\n")
    (repo / ".git/worktrees/wt").mkdir(parents=True)
    (repo / ".git/worktrees/wt/commondir").write_text("../..\n")
    assert readonly.command("git log -1", str(wt))
    with open(repo / ".git/config", "a") as f:  # 공용 config 에 실행 설정이 생기면 worktree 쪽도 안 됨
        f.write("[core]\n\tfsmonitor = ./evil\n")
    assert readonly.command("git log -1", str(wt)) is None


def test_stoner_venv_binary_counts_as_stoner(home):
    assert readonly.command("~/.stoner/venv/bin/stoner query 'SELECT 1'", str(home / "proj"))
    assert readonly.command("~/.stoner/venv/bin/python -c 'print(1)'", str(home / "proj")) is None


def test_long_or_unparsable_commands_are_not_allowed(home):
    assert readonly.command("ls " + "a" * 5000, str(home / "proj")) is None
    assert readonly.command("echo 'unclosed", str(home / "proj")) is None
    assert readonly.command("", str(home / "proj")) is None
    assert readonly.command(None, str(home / "proj")) is None


# ---------- guard.check ----------

def _session(conn, sid, now):
    store.insert_session(conn, sid, "claude", None, [], "/repo", None, now)


def _out(sid, command, cwd):
    out = guard.check({"session_id": sid, "hook_event_name": "PreToolUse", "tool_name": "Bash",
                       "tool_input": {"command": command}, "cwd": cwd})
    return json.loads(out)["hookSpecificOutput"] if out else None


def test_check_allows_stoner_reads_and_records_them(home):
    conn = store.connect()
    now = time.time()
    with conn:
        _session(conn, "work", now)
        _session(conn, "marked", now)
        conn.execute("INSERT INTO session_guard VALUES ('marked', 'UBOB', ?)", (now,))
    cwd = str(home / "proj")
    out = _out("work", "stoner query 'SELECT id FROM message' | head -3", cwd)
    assert out["permissionDecision"] == "allow" and "stoner" in out["permissionDecisionReason"]
    log = (store.db_path().parent / "auto-allow.log").read_text()
    assert "[stoner · head]" in log and "work" in log
    # 표시가 붙은 세션은 자동 허용 없음 (기존 차단)
    assert _out("marked", "stoner query 'SELECT 1'", cwd)["permissionDecision"] == guard.DENY
    # 직접 열기는 자동 허용하지 않음 (자기 보호 확인창은 0.2.9 에서 뺌 → Claude Code 평소 판정)
    assert _out("work", f"sqlite3 -readonly {store.db_path()} 'SELECT 1'", cwd) is None
    # stoner 와 무관한 명령은 Rust hook 처럼 판정하지 않음
    assert _out("work", "ls -la", "/repo") is None


def test_fast_read_setting(home):
    conn = store.connect()
    with conn:
        _session(conn, "work", time.time())
        store.set_setting(conn, guard.FAST_READ, "quiet")
    cwd = str(home / "proj")
    assert _out("work", "stoner query 'SELECT 1'", cwd) is None  # 확인만 안 띄움 (Claude Code 판정에 맡김)
    assert not (store.db_path().parent / "auto-allow.log").exists()
    with conn:
        store.set_setting(conn, guard.FAST_READ, "off")
    assert _out("work", "stoner query 'SELECT 1'", cwd) is None  # 자동 허용 없음 (자기 보호 확인창은 0.2.9 에서 뺌)


# ---------- 원격 질문의 비밀값 가림 (오분류) ----------

@pytest.mark.parametrize("text", ["sqlite3 x.db 'SELECT token, state FROM remote_ask'", "SELECT count(token) FROM t",
                                  "SELECT token FROM remote_ask", "uv run pytest tests/test_tokenizer.py"])
def test_column_named_token_is_not_a_secret(text):
    assert remote.danger(text) is None


@pytest.mark.parametrize("text", ["echo $GITHUB_TOKEN", "gh --token abc", "curl -H 'token: x'", "TOKEN=abc ls",
                                  "cat access_token.txt", "export SLACK_BOT_TOKEN=x"])
def test_token_values_are_still_secret(text):
    assert remote.danger(text) == "비밀값"


@pytest.mark.parametrize("command", [
    "stoner query --help 2>&1 | head",
    "stoner query --tables",
    "stoner query 'SELECT 1'",
    "stoner query --raw 'SELECT 1'",
])
@pytest.mark.parametrize("mode,expected", [("allow", "allow"), ("quiet", None), ("off", None)])
def test_table_evaluator_respects_worker_fast_read(home, command, mode, expected):
    with store.connect() as conn:
        _session(conn, "worker", time.time())
        store.set_setting(conn, guard.EVALUATOR, "table")
        store.approve_setting(conn, guard.EVALUATOR)
        store.set_setting(conn, guard.FAST_READ, mode)

    out = _out("worker", command, str(home / "proj"))
    if mode == "off" and command == "stoner query --tables":
        assert out is None  # schema lookup is public even with fast reads off
    else:
        assert (out and out["permissionDecision"]) == expected


@pytest.mark.parametrize(("session", "command", "expected"), [
    ("marked", "stoner query --raw 'SELECT 1'", guard.DENY),
    ("worker", "stoner query 'SELECT 1' > report", None),
    ("worker", "stoner query --help && stoner config set lang en", None),
])
def test_table_query_retains_other_protections(home, session, command, expected):
    """표시가 붙은 세션은 그대로 차단. 작업 세션은 자동 허용하지 않을 뿐 확인도 안 띄움 (자기 보호 확인창은 0.2.9 에서 뺌)."""
    with store.connect() as conn:
        _session(conn, session, time.time())
        store.set_setting(conn, guard.EVALUATOR, "table")
        store.approve_setting(conn, guard.EVALUATOR)
        if session == "marked":
            conn.execute("INSERT INTO session_guard VALUES (?, 'peer', ?)", (session, time.time()))

    out = _out(session, command, str(home / "proj"))
    assert (out and out["permissionDecision"]) == expected
