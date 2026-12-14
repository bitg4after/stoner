"""글 속의 stoner 명령 글자로 확인 창을 띄우지 않고, 실제로 실행되는 자리는 그대로 확인 (#237)."""
import pytest

from stoner import guard, shellscan

SET = "stoner config set x y"


def ask(command):
    return guard.self_protect("Bash", {"command": command}, "/tmp/w")


def sub(body, delim="'EOF'", end="EOF"):
    return f'"$(cat <<{delim}\n{body}\n{end}\n)"'


@pytest.mark.parametrize("command", [
    f"git commit -m {sub(SET + chr(10) + 'it isn' + chr(39) + 't run')}",
    f"git commit -m {sub(SET + ' 5' + chr(34) + ' wide')}",
    f"gh pr create --title t --body {sub('1) don' + chr(39) + 't ' + SET)}",
    f"stoner send --to a {sub('don' + chr(39) + 't ' + SET)}",
    f"git commit -m {sub(chr(9) + SET + ' isn' + chr(39) + 't', delim='-' + chr(39) + 'EOF' + chr(39), end=chr(9) + 'EOF')}",
    f"B=$(cat <<'EOF'\n{SET} isn't\nEOF\n)\ngh pr create --body \"$B\"",
    'stoner bug --dry-run "after stoner listen --restart"',
    f'stoner bug --dry-run -v "ran {SET}"',
    f'stoner bug "ran {SET}" --dry-run',
])
def test_text_is_not_a_command(command):
    assert ask(command) is None


@pytest.mark.parametrize("command", [
    SET,
    f"echo {sub('isn' + chr(39) + 't')}; {SET}",           # heredoc 뒤
    f"echo \"$(cat <<'EOF'\nisn't\nEOF\n{SET}\n)\"",     # 끝 표시 줄 뒤, 치환 안
    f"echo \"$(cat <<EOF\nisn't $({SET})\nEOF\n)\"",     # 따옴표 없는 heredoc 의 치환
    f"echo \"$(cat <<'EOF'\nisn't\n EOF\n)\"; {SET}",    # 끝 표시 줄 없음
    f"bash -c {sub(SET + ' isn' + chr(39) + 't')}",
    f"eval {sub(SET + ' isn' + chr(39) + 't')}",
    f"$(cat <<'EOF'\n{SET} isn't\nEOF\n)",
    f"cat <<'EOF' | bash\n{SET} # isn't\nEOF",
    f"echo \"$(echo $((1<<EOF))\n{SET}\nEOF\n)\"",        # 시프트 연산
    f"echo \"$(cat <<<EOF\n{SET}\nEOF\n)\"",             # here-string
    f"echo \"$(true # <<EOF\n{SET}\nEOF\n)\"",           # 주석
    f'stoner bug --dry-run "x"; {SET}',
    f'stoner bug --dry-run "$({SET})"',
    'stoner bug "x --dry-run"',
    'stoner bug "stoner listen --restart"',
])
def test_executed_place_still_asks(command):
    assert ask(command)


def test_apostrophe_in_heredoc_substitution_parses():
    simples, subs = shellscan.lex(f"git commit -m {sub('isn' + chr(39) + 't (done')} && ls")
    assert [w.value for w in simples[0].words] == ["git", "commit", "-m", "$()"]
    assert len(simples) == 2 and len(subs) == 1
