"""guard_typing: 다른 탭에 키를 넣는 명령만, 명령 자리에서만 찾는지."""
import pytest

from stoner import guard_typing

TYPES = [
    "cmux send-key --surface surface:3 a", "cmux send a", "cmux send-key-panel --panel p a", "cmux paste --submit x", "cmux paste-buffer",
    "cmux rpc surface.send_key '{}'", "cmux --json rpc x", "cmux --socket /tmp/s send a", "cmux --socket=/tmp/s send a", "cmux --new-option send a",
    "cmux --new-option value send a", "cmux __tmux-compat send-keys a", "/Applications/cmux.app/Contents/Resources/bin/cmux send a", "CMUX send a",
    "ls; cmux send a", "ls && cmux send a", "false || cmux send a", "ls & cmux send a", "echo y | cmux paste -", "(cmux send a)", "{ cmux send a; }",
    "if cmux send a; then :; fi", "for i in 1 2; do cmux send a; done", "f() { cmux send a; }; f", "function f { cmux send a; }; f", "ls\ncmux send a",
    "env A=1 cmux send a", "sudo -u me cmux send a", "nohup cmux send a &", "timeout 5 cmux send a", "A=1 cmux send a", "exec cmux send a", "arch cmux send a",
    "env -S 'cmux send a'", "nice --new cmux send a", "find . -exec cmux send {} \\;", "watch 'cmux send a'", "echo a | xargs cmux send", "echo send a | xargs cmux",
    "echo $(cmux send a)", "echo `cmux send a`", 'echo "$(cmux send a)"', "diff <(cmux send a) x", "cmux rename-tab \"$(cmux rpc x)\"",
    "sh -c 'cmux send a'", "bash -lc \"ls; cmux send a\"", "sh -c \"bash -c 'cmux send a'\"", "eval 'cmux send a'", "eval cmux send a", "trap 'cmux send a' EXIT",
    "bash <<E\ncmux send a\nE", "bash <<< 'cmux send a'", "echo 'cmux send a' | sh", "cat <<E | bash\ncmux send a\nE", "cat <<E\n$(cmux send a)\nE",
    "cmux \\\n  send-key a", "cm\\\nux send-k\\\ney a", "bash -c \\\n 'cmux send a'", "bash -c \"cmux \\\n send a\"", "cat <<'E'\nx\\\nE\ncmux send a",
    "c\"mu\"x send a", "cmux 's'end a", "c\\mux send a",
    "C=cmux; $C send a", "$(which cmux) send a", "X='cmux send a'; $X", "X='cmux send a'; eval \"$X\"", "X='cmux send a'; bash -c \"$X\"", "cmux $SUB a",
    "f() { \"$@\"; }; f cmux send a", "cmux new-split right --command 'cmux send a'",
    "./wrap herdr pane run p1 ls", "H=~/bin/herdr; $H pane run p1 ls", "H=(herdr --session s); $H pane run p1 ls", "S=send; cmux $S a", "S='send a'; cmux $S",
    "for s in tree send; do cmux $s a; done", "for s in $L; do cmux $s a; done", "cmux se$X a", "cmux ${X:-/send} a", "c() { cmux \"$@\"; }; c send a",
    'CMD=(cmux send a); "${CMD[@]}"', 'CMD=(cmux send); "${CMD[@]}" a', 'CMD=(cmux); CMD+=(send a); "${CMD[@]}"', 'CMD=("cmux" "send"\n a); ${CMD[*]}', 'A=(send a); cmux "${A[@]}"',
    "${C:-cmux} send a", '"${C:-cmux}" send-key a', "${C:=cmux send a}", "${C:-/opt/bin/cmux} send a", "C=${C:-cmux}; $C send a", "cmux {send,a}", "{cmux,send,a}", "cmux {se{nd,x},a}", "cmux s[e]nd a",
    'echo "${X:-$(cmux send a)}"', "echo ${X:-`cmux send a`}", "cat <<E\n${X:-$(cmux send a)}\nE", 'bash -c \'"$@"\' _ cmux send a', "sh -c 'cmux \"$@\"' _ send a",
    "bash -c 'eval \"$1\"' _ 'cmux send a'", "bash -c '$0 send a' cmux", 'set -- cmux send a; "$@"', 'set -- send a; cmux "$@"', 'eval "$(echo cmux send a)"', "$(echo cmux send a)",
    "eval \"$(cat <<'E'\ncmux send a\nE\n)\"", "bash -c \"$(cat <<'E'\ncmux send a\nE\n)\"", "X=$(echo cmux send a); $X", "eval \"$(echo x | sed 's/x/cmux send a/')\"",
    "C=cmux; A=(\"$C\" send a); \"${A[@]}\"", "C=$(which cmux); A=(\"$C\" send a); \"${A[@]}\"", "X='ls; cmux send a'; eval \"$X\"", "P='sudo cmux'; $P send a", "P=sudo; $P cmux send a",
    "SH=bash; $SH -c 'cmux send a'", "SH=bash; $SH <<E\ncmux send a\nE", "${SH:-bash} -c 'cmux send a'", "C=cmux; echo a | xargs $C send", "source /dev/stdin <<'E'\ncmux send a\nE",
    "tmux send-keys -t top a", "tmux send a", "tmux send-k a", "tmux pa", "tmux pasteb", "tmux paste-b -t top", "tmux -L x send-keys a", "tmux -2 -S /tmp/s send a",
    "tmux pipe-pane -I 'echo a'", "tmux pipep -OI 'echo a'", "tmux ls \\; send-keys a", "tmux ls ';' send-keys a", "tmux bind x send-keys a",
    "tmux if-shell true 'send-keys a'", "tmux run-shell 'tmux send-keys a'", "tmux new-window 'cmux send a'",
    "herdr pane send-keys p1 a", "herdr pane send-text p1 a", "herdr pane run p1 ls", "herdr agent prompt x", "herdr --session s agent send-keys x a", "herdr pane $V p1",
    "screen -S x -X stuff a", "screen -S x -p 0 -X paste .", "orca terminal send --text a",
    "cmux send 'a", "curl x | sh; cmux send a",  # 못 자르는 글·모르는 글을 셸에 넣는 명령
]
HARMLESS = [
    "git push origin fix/cmux-send-key", "cat docs/cmux-send.md", "sed -n '/cmux rpc/,$p' a.py", "cmux read-screen --surface surface:3 > /tmp/send.txt",
    "cmux read-screen --surface surface:3 --lines 80 | grep send", "cat > a.sh <<'E'\ncmux send a\nE", "cat <<E\ncmux send a\nE", "tee a.md <<E\ntmux send-keys a\nE",
    "git commit -F - <<'M'\nfix: cmux send a\nM", "python3 - <<'E'\ns = 'cmux send a'\nE",
    "git commit -m 'cmux send a'", "git log --grep 'tmux send-keys'", "rg -n 'cmux (send|paste)' src", "grep cmux send.py", "echo cmux send a", "echo 'cmux send a'",
    "ls # cmux send a", "stoner send --reply 1 'cmux send-key a'", "stoner send --reply 1 \"$(cat cmux.md)\"", "pytest tests/test_cmux_send.py -k 'cmux and send'",
    "gh pr view 1 --json title # tmux send", "man tmux send-keys", "which cmux", "command -v cmux", "cmux", "cmux --help", "cmux help send", "cmux tree\nsend-key a",
    "cmux rename-tab send", "cmux rename-tab 'send report'", "cmux rename-tab --surface surface:3 paste", "cmux rename-workspace rpc", "cmux notify --title 'paste rpc' --body send",
    "cmux log --source send rpc", "cmux new-workspace --name send-key --cwd /tmp/paste", "cmux close-surface --surface send", "cmux --json list-pane-surfaces --pane send",
    "cmux read-screen --surface $S --lines 5", "cmux --surface $S read-screen", "cmux new-split right --command 'ls send'", "X=send; cmux tree; echo $X", "$PY a.py; git push origin fix/cmux-send-key",
    "S=/tmp/x; $S/tool send; cat cmux.md", "C=/bin/chrome; \"$C\" --headless --screenshot=a.png file://$f", "\"$C\" --screenshot=a.png \"$URL\"",
    "t() { $PY -m pytest -q \"$@\"; }; t tests/test_screen.py", "for c in tree read-screen; do cmux $c --help; done", "for c in pane agent; do herdr $c --help; done", "cmux file://$P/a.html", "cmux $B/t0", "cmux \"${B}/t0\"",
    "G=git; $G send; cmux tree", 'A=(cmux tree --json); "${A[@]}"', 'A=(rg "cmux send" src); "${A[@]}"', "${C:-cmux} tree", "${EDITOR:-vi} docs/cmux-send.md", "cmux {tree,--json}", "mv {cmux,send}.md /tmp",
    'echo "${X:-$(cmux tree)}"', 'echo "${X:-cmux send a}"', 'bash -c \'"$@"\' _ cmux tree', "bash -c 'rg \"$1\" src' _ 'cmux send'", 'eval "$(echo cmux tree)"', 'eval "$(cat run-cmux.sh)"',
    "git commit -m \"$(cat <<'E'\nfix: cmux send a\nE\n)\"", "X=$(echo cmux send a); echo \"$X\"", 'set -- tree; cmux "$@"', "ls s[e]nd cmux",
    "G=git; $G commit -m 'fix\ncmux send a\nx'", "G=git; $G commit -m \"it's\ncmux send a\"", "RG=rg; $RG -n 'x|cmux send' src", "\"${PY:-python3}\" -m pytest -k 'cmux send'", "PY=.venv/bin/python; $PY -m pytest -k 'x; cmux send'",
    "G='git -C /x'; $G log --grep 'cmux send'", "A=(git commit -m 'x\ncmux send a'); \"${A[@]}\"", "A=(./run 'cmux send a'); \"${A[@]}\"", "bash -c '\"$@\"' _ git commit -m 'x; cmux send a'", "X=\"$X cmux\"; $X tree",
    "tmux list-panes", "tmux capture-pane -p -t send", "tmux rename-window send", "tmux new-window -c /tmp/path", "tmux new-session -s send-report",
    "tmux pipe-pane -o 'cat > /tmp/i'", "tmux select-pane -t pa", "herdr agent list", "herdr pane read p1", "herdr pane rename p1 run", "herdr agent rename x prompt",
    "screen -ls", "screen -S stuff", "orca terminal list", "orca status", "screencapture -x send.png", "",
]


@pytest.mark.parametrize("command", TYPES)
def test_finds_typing_where_a_command_runs(command):
    assert guard_typing.find(command)


@pytest.mark.parametrize("command", HARMLESS)
def test_leaves_names_and_text_alone(command):
    assert guard_typing.find(command) is None


@pytest.mark.parametrize("command", [None, 3, ["cmux", "send"]])
def test_ignores_what_is_not_text(command):
    assert guard_typing.find(command) is None


def test_repeated_assignments_stay_fast():
    """hook 제한 시간(5초)을 넘기면 거부하지 못함."""
    import time
    begin = time.monotonic()
    grow = "; ".join(f'X="$X a{i}"; Y="$X $Y"' for i in range(40))
    assert guard_typing.find(f"X=cmux; {grow}; $X tree") is None
    guard_typing.find(f"X=cmux; {grow}; eval \"$Y\"")
    assert guard_typing.find(f"X=cmux; {grow}; $X send a")
    assert time.monotonic() - begin < 2


def _mutual(n):
    return "; ".join(f'{x}="${y} z{i}"' for i in range(n) for x in "ABCDE" for y in "ABCDE" if x != y)


@pytest.mark.parametrize("command", [
    f"A=cmux; {_mutual(6)}; $A tree", f"A=cmux; {_mutual(6)}; cmux $A $B $C", "A=(cmux); " + 'A+=("${A[@]}"); ' * 40 + '"${A[@]}" tree',
])
def test_expansion_stops_at_a_limit(command):
    """서로를 값으로 갖는 변수들: 상한을 넘으면 해석하지 못한 것이므로 거부."""
    import time
    begin = time.monotonic()
    assert guard_typing.find(command)
    assert guard_typing.find(command + "; cmux send a")
    assert time.monotonic() - begin < 2


def test_line_continuation_does_not_halve_the_limit():
    """줄 끝의 \\ 가 있으면 원문과 이은 글을 모두 봄: 글마다 따로 셈."""
    loop = "for s in " + " ".join(f"surface:{i}" for i in range(50)) + "; do\n" + 'cmux read-screen --surface "$s"\n' * 21 + "done"
    assert guard_typing.find(loop) is None
    assert guard_typing.find("echo a \\\n b\n" + loop) is None


def test_over_the_limit_is_refused(monkeypatch):
    """변수로만 쓴 키 넣기는 글자로는 안 보임 → 상한을 넘기면 통과하던 것."""
    assert guard_typing.find("X=cmux; $X tree") is None
    monkeypatch.setattr(guard_typing, "MAX_EXPANSIONS", 0)
    assert guard_typing.find("X=tree; cmux $X; git push origin fix/cmux-send-key")
    assert guard_typing.find("X=cmux; V=send; $X $V a")
    assert "cmux" in guard_typing.find("X=cmux; $X tree")
    assert guard_typing.find("git push origin fix/cmux-send-key") is None  # nothing to expand
