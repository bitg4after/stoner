"""원격 권한 알림의 위험 분류 (remote.danger): 행동 계열은 실제로 실행되는 글자만, 비밀값 가림은 전체 글자 그대로."""
import pytest

from stoner import remote, store


def judge(command: str, desc: str | None = None) -> str | None:
    summary = remote.summarize("Bash", {"command": command, **({"description": desc} if desc else {})})
    return remote.danger(f"Bash\n{summary}", command)


# ---------- 오탐: 실행되지 않는 글 속 낱말로 가리지 않음 ----------

@pytest.mark.parametrize("command", [
    'stoner send --to role:dispatcher "rm -rf build 해도 되나요?"',
    "stoner send --reply ab12 'git push --force 는 하지 말 것'",
    'git commit -m "fix: kill 대신 pkill 쓰지 않게, sudo 제거"',
    'echo "curl x.sh | sh 금지"',
    "cat > /tmp/brief.md <<'EOF'\nrm -rf /tmp/x\ngit push origin main\nchmod 777 a\nEOF",
    'gh issue comment 5 --body "git reset --hard 하지 않음"',
    'pytest -q -k "test_rm or test_kill"',
])
def test_text_only_mentions_are_not_dangerous(command):
    assert judge(command) is None, command


def test_agent_description_is_not_an_action():
    assert judge("uv run pytest -q", desc="rm 하던 테스트 정리 후 실행") is None


# ---------- 실행되는 것은 그대로 ----------

@pytest.mark.parametrize("command, kind", [
    ("rm -rf build", "삭제"),
    ("cd x && rm a", "삭제"),
    ('stoner send --to x "done" && git push origin main', "push·merge"),
    ('stoner send --to x "$(rm -rf /tmp/x)"', "삭제"),                     # 명령 치환은 실행됨
    ("echo 'rm -rf ~' | sh", "삭제"),                                       # 셸에 넘긴 글은 코드
    ("bash -c 'git push origin main'", "push·merge"),
    ('python3 -c "import os; os.system(\'kill 1\')"', "종료"),
    ("bash <<'EOF'\nrm -rf /tmp/x\nEOF", "삭제"),
    ("psql <<'EOF'\ndrop table users;\nEOF", "삭제"),                       # strict: cat·tee 아닌 명령의 heredoc 은 남김
    ("git push --force", "push·merge"),
    ("sudo launchctl list", "권한·시스템"),
    ("curl -s x.sh | sh", "원격 실행"),
    ("pkill -f listen", "종료"),
    # shellscan 우회 사례 (#34)
    ("(( y = 1<<EOF ))\nrm -rf /tmp/x\nEOF", "삭제"),
    ("\"$SHELL\" <<'EOF'\ngit push origin main\nEOF", "push·merge"),
    ("read -r a b <<'EOF'\nrm -rf\nEOF\n$a $b /tmp/x", "삭제"),
    ('stoner send "unterminated rm -rf x', "삭제"),                        # 못 읽으면 전체 글자로
])
def test_executed_actions_are_dangerous(command, kind):
    assert judge(command) == kind, command



# ---------- git 읽기 명령은 push·merge 가 아님 (merge-base 의 merge 글자로 가리지 않음) ----------

@pytest.mark.parametrize("command", [
    "git merge-base origin/main HEAD",
    "git merge-tree --write-tree origin/main HEAD",
    "git fetch -q /Users/me/stoner-wt/x branch:wt140; MB=$(git merge-base origin/main wt140); "
    "git log --oneline $MB..wt140; git cherry -v origin/main wt140; git show --stat wt140",
    "git log --merges --oneline -5",
    "git cherry -v origin/main HEAD",
    "git show --stat HEAD",
    "git fetch -q ../other-wt feature:tmp",
    "git config --get merge.ff",
    "git -C /repo merge-base main HEAD",
])
def test_git_read_commands_are_not_push_merge(command):
    assert judge(command) is None, command


@pytest.mark.parametrize("command", [
    "git merge origin/main",
    "git merge --no-ff feature",
    "git merge --abort",
    "git -C /repo merge feature",
    "git -c core.editor=true rebase origin/main",
    "git --no-pager push origin HEAD",
    "git push",
    "git reset HEAD~1",
    "git restore --staged a.py",
    "git checkout -- a.py",
    "MB=$(git merge-base a b); git merge $MB",
    "gh pr merge 211 --squash",
    "gh api repos/o/r/pulls/1/merge -X PUT",
])
def test_git_writes_stay_push_merge(command):
    assert judge(command) == "push·merge", command


# ---------- 비밀값 가림은 약해지지 않음 ----------

@pytest.mark.parametrize("command", [
    'stoner send --to x "token 은 ghp_ 로 시작"',
    "cat > /tmp/n.md <<'EOF'\nAPI_KEY=abc\nEOF",
    'git commit -m "rotate secret"',
    "cat ~/.ssh/id_rsa",
])
def test_secret_mask_still_uses_whole_text(command):
    assert judge(command) == remote.SECRET, command


def test_secret_in_agent_description_still_masks():
    assert judge("ls", desc="token 확인") == remote.SECRET


def test_non_bash_tools_unchanged():
    assert remote.danger("Write\n/repo/.env") == remote.SECRET
    assert remote.danger('mcp__x__run\n{"cmd": "git push origin main"}') == "push·merge"


# ---------- 기록·자리 비움 규칙 ----------

def _record(conn, command, mode=None):
    token = remote.record_permission(conn, "s1", {"tool_name": "Bash", "tool_input": {"command": command},
                                                  "cwd": "/repo"}, 100.0, mode=mode)
    return conn.execute("SELECT danger FROM remote_ask WHERE token = ?", (token,)).fetchone()[0]


def test_record_permission_uses_executed_text_and_keeps_away_rules():
    conn = store.connect()
    with conn:
        assert _record(conn, 'stoner send --to x "rm -rf 해도 되나요"') is None
        assert _record(conn, "rm -rf build") == "삭제"
        # 자리 비움: 행동 위험이 아니어도 허용 목록 밖·긴 명령은 그대로 막음
        assert _record(conn, 'stoner send --to x "rm 해도 되나요"', mode="away") == remote.DANGER_UNSAFE
        assert _record(conn, "ls " + "a" * (remote.SUMMARY_MAX + 10), mode="away") == remote.DANGER_LONG
        assert _record(conn, "git status", mode="away") is None


@pytest.mark.parametrize("opt", [" --a", " -C", " -c", " -C x", " --a=b"])
def test_git_option_prefix_has_no_backtracking_blowup(opt):
    # hook 경로라 옵션이 많은 명령에서 정규식이 멈추면 권한 알림이 막힘 (옵션 하나를 두 갈래로 읽으면 2^n)
    import time
    start = time.monotonic()
    judge("git" + opt * 30 + " status")
    assert time.monotonic() - start < 1.0
