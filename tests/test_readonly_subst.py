"""명령 치환·변수 대입이 있는 읽기 명령 (readonly.py). 안쪽·바깥 명령이 모두 읽기 전용이고, 값이 명령 이름·경로·옵션
자리로 가지 않을 때만 확인 없이 허용. 명령 이름 자리 치환·stoner 데이터·셸 동작을 바꾸는 대입은 계속 확인."""
import json
import time

import pytest

from stoner import guard, readonly, store
from tests.test_readonly import home  # noqa: F401 — fixture

ALLOWED = [
    # 작업 세션에서 확인 창에 막혔던 모양 (12-10)
    "out=$(git merge-tree --write-tree origin/main HEAD)", "URL=$(grep -o 'http[^ ]*' web.log | head -1)",
    "P=$(lsof -t -i :8080)", 'out=$(git merge-tree --write-tree a b); echo "$out"',
    "x=1; ls", "A=$(git rev-parse HEAD) B=`git rev-parse HEAD~1`", 'n=$(wc -l < a.txt); echo "lines: $n"',
    'test -n "$(git status --porcelain)" && echo dirty', 'out=$(git diff --stat); test -z "$out" || echo "$out" | head -3',
    'cd src && f=$(ls | head -1) && echo "$f"', 'echo "$(git rev-parse HEAD)"', "out=$(ls); printf '%s\\n' \"$out\"",
    "lsof -t -i :8080", "lsof -nP -iTCP -sTCP:LISTEN", "git merge-tree --write-tree --name-only a b",
    'x=$(echo "$(git log -1 --format=%H)")',
]

REJECTED = [
    # 치환·변수 값이 명령 이름 자리
    "$(echo rm) -rf x", "c=$(echo ls); $c", '"$c" x', "`echo rm` x", 'eval "$(echo ls)"', 'bash -c "$X"',
    'sh -c "$(cat a)"', 'x=$(ls); "$x"',
    # 안쪽 명령이 읽기 전용이 아님
    "x=$(rm -rf y)", 'x=$(echo "$(rm y)")', "x=$(curl -s http://e)", "x=$(git push)", "x=$(cat <(id))",
    # stoner 데이터·비밀값·설정
    "x=$(cat ~/.ssh/id_ed25519)", "x=$(cat ~/.stoner/data/stoner.db)", "x=$(stoner config set a b)",
    "x=$(sqlite3 -readonly ~/.stoner/data/stoner.db 'SELECT 1')", "x=$(stoner send hi)",
    # 값을 모르는 낱말이 경로·옵션이 될 수 있는 자리
    'cat < "$(echo a.txt)"', 'cat < $(echo a.txt)x', 'wc -l <`echo a`',
    'f=$(echo x); cat "$f"', 'o=$(echo --output=z); sort "$o" a', 'printf "$fmt" x', 'git log "$range"',
    # 밖에서 온 변수 (비밀값 출력·값을 모름)
    'echo "$GITHUB_TOKEN"', 'printf %s "${OPENAI_API_KEY}"', 'x=$GITHUB_TOKEN; echo "$x"', 'x=$(echo "$HOME")',
    'echo "${out:-x}"', 'echo "$out"',
    # 큰따옴표 밖 (bash 가 나누고 glob 으로 펼침)
    "echo $(git status)", "P=$(lsof -t -i :8080); echo $P", 'echo "$x"*', "echo `id`",
    # 셸·뒤 명령의 동작을 바꾸는 대입·환경 앞붙이기·내보내기
    "PATH=/tmp; ls", "IFS=/; ls", "path=(/tmp); ls", "CDPATH=/; cd x", "GIT_DIR=/tmp/x; git status",
    "LD_PRELOAD=x; ls", "x=$(ls) cat a", "export x=$(ls)", "local x=$(ls)",
    # bash 가 값을 다시 계산하며 배열 첨자 안 치환을 실행하는 자리 (리뷰 #229)
    "x='a[$(touch pwn)]'; echo \"$((x))\"", "x='a[$(touch pwn)]'; echo $((x))", "echo $((1+2))",
    "x='a[$(touch pwn)]'; test -v \"$x\"", "test -v 'a[$(touch pwn)]'", "[ -v 'a[$(touch pwn)]' ]",
    "test -R x", "x=-v; test \"$x\" 'a[$(touch pwn)]'", 'x=$(ls); test "$x"', 'x=$(ls); test "$x" = y',
    "y='a[$(touch pwn)]'; z=$(echo \"$((y))\")",
    # lsof·merge-tree 의 다른 옵션
    "lsof -D x", "lsof -r 1", "lsof +D /", "git merge-tree --output=x a b",
]


@pytest.mark.parametrize("command", ALLOWED)
def test_substitution_of_read_only_commands_is_allowed(home, command):  # noqa: F811
    assert readonly.command(command, str(home / "proj")), command


@pytest.mark.parametrize("command", REJECTED)
def test_substitution_bypasses_are_not_allowed(home, command):  # noqa: F811
    assert readonly.command(command, str(home / "proj")) is None, command


def test_assigning_a_name_already_in_the_environment_is_not_allowed(home, monkeypatch):  # noqa: F811
    """이미 내보낸 이름(PAGER 등)은 대입하면 뒤 명령의 환경이 바뀜."""
    monkeypatch.setenv("PAGER", "less")
    assert readonly.command("PAGER=x; git log -1", str(home / "proj")) is None
    monkeypatch.delenv("PAGER")
    assert readonly.command("PAGER=x; git log -1", str(home / "proj"))


def test_substitution_after_cd_is_checked_in_the_new_folder(home):  # noqa: F811
    """cd 뒤 치환은 옮긴 폴더에서 돎 → 거기서도 읽어도 되는 곳이어야 함 (홈에서 경로 없는 rg 는 ~/.ssh 까지 읽음)."""
    assert readonly.command("cd src && x=$(rg foo)", str(home / "proj"))
    assert readonly.command("cd ~ && x=$(rg foo)", str(home / "proj")) is None


def test_hook_allows_substitution_reads_in_a_stoner_worktree(home):  # noqa: F811
    work = home / "stoner-wt/guard-subst"
    (work / ".git").mkdir(parents=True)
    conn = store.connect()
    with conn:
        store.insert_session(conn, "work", "claude", None, [], str(work), None, time.time())

    def out(command):
        raw = guard.check({"session_id": "work", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                           "tool_input": {"command": command}, "cwd": str(work)})
        return json.loads(raw)["hookSpecificOutput"]["permissionDecision"] if raw else None

    assert out("out=$(git merge-tree --write-tree origin/main HEAD)") == "allow"
    assert out("P=$(lsof -t -i :8080)") == "allow"
    assert out(f"x=$(cat {store.db_path()})") is None  # stoner DB 는 자동 허용 안 함 (확인창은 0.2.9 에서 뺌)
    assert out("c=$(echo ls); $c") != "allow"
