"""확인 창이 기록한 요청의 창인지 (claude_dialog.py). 화면은 12-24 에 시험 세션(Claude Code v2.1.357)에서 뜬 것 그대로."""
import json
import re
import sys
from pathlib import Path

import pytest

from stoner import claude_dialog, remote

SCREENS = dict(re.findall(r"^=== (\S+)\n(.*?)(?=\n=== |\Z)", Path(__file__).with_name("data").joinpath("claude-dialogs.txt").read_text(),
                          re.S | re.M))
LONG = ("touch first-long-file-name-number-one.txt second-long-file-name-number-two.txt "
        "third-long-file-name-number-three.txt fourth.txt")

MEMO = ("이 메모는 화면 너비를 넘겨서 여러 줄로 접히는 긴 글입니다 so that we can see how a long value wraps in the dialog, "
        "with several more words.")
KOREAN = ("if true; then\n    echo '한글  두칸 이어지는 아주 긴 문장입니다 그래서 화면 너비를 넘어가서 다음 줄로 접히게 됩니다 확인용 문장' > k1.txt\n"
          "\ttouch k2.txt\nfi")


def bash(command, desc=None):
    return {"tool_name": "Bash", "summary": remote.summarize("Bash", {"command": command, "description": desc}), "command": command}


def file(tool, path, cwd="/lab/proj"):
    return {"tool_name": tool, "summary": path, "command": None, "cwd": cwd}


def mcp(tool="mcp__lab__note_it", **given):
    return {"tool_name": tool, "summary": json.dumps(given, ensure_ascii=False), "command": None}


SAME = [
    ("parallel", bash("touch one.txt", "Create one.txt file")),
    ("parallel-second", bash("touch two.txt")),
    ("wrapped", bash(LONG)),
    ("lines", bash("touch m1.txt\ntouch m2.txt")),
    ("write", file("Write", "/lab/proj/w1.txt")),
    ("edit", file("Edit", "/lab/proj/edit.txt")),
    ("read", file("Read", "/lab/outside.txt")),
    ("mcp", mcp(text="first note", count=1)),
    ("fetch", {"tool_name": "WebFetch", "summary": "https://example.com/page?a=1"}),
    ("plan", {"tool_name": remote.t("계획 승인"), "summary": "# Plan"}),
    ("mcp-nested", mcp("mcp__lab__batch_it", tags=["a", "b c"], opts={"x": 1, "y": {"z": "한글"}}, flag=True, text="line one\nline two")),
    ("mcp-empty", mcp("mcp__lab__ping")),
    ("search", {"tool_name": "WebSearch", "summary": "weather in Seoul"}),
    ("notebook", file("NotebookEdit", "/lab/proj/nb.ipynb")),
    ("borders", file("Write", "/lab/proj/rule.txt")),
    ("korean", bash(KOREAN + "\n")),
    ("mcp-long", mcp("mcp__lab__note_it", count=3, text=MEMO)),
    ("invisible", bash("echo start \u200bend")),
    ("blank-line", bash("touch q1.txt\n\ntouch q2.txt")),
    ("read-range", file("Read", "/etc/services")),
    ("long-word", bash("echo " + "a" * 108 + " > long.txt")),
]
OTHER = [
    ("parallel", bash("touch two.txt")),  # 대화에는 보이지만 창은 앞의 명령
    ("parallel-second", bash("touch one.txt")),
    ("parallel", bash("touch one.tx")),
    ("parallel", bash("touch one.txt two.txt")),
    ("parallel", bash("touchone.txt")),  # 띄어쓰기도 같아야 함
    ("parallel", bash("Create one.txt file")),  # 설명은 에이전트가 쓴 글
    ("parallel", file("Write", "/lab/proj/one.txt")),
    ("wrapped", bash(LONG.removesuffix(" fourth.txt"))),
    ("lines", bash("touch m1.txt")),
    ("lines", bash("touch m1.txt touch m2.txt")),  # 줄바꿈과 빈칸은 다름: 뒤 줄이 따로 도는 명령
    ("lines", bash("touch m1.txt\n touch m2.txt")),
    ("wrapped", bash(LONG.replace(" third", "\nthird"))),  # 접힌 줄이 아니라 진짜 줄바꿈이면 다른 명령
    ("korean", bash(KOREAN.replace("한글  두칸", "한글 두칸"))),
    ("korean", bash(KOREAN.replace("\n    echo", "\necho"))),
    ("borders", bash("touch one.txt")),  # 파일 내용에 창 테두리와 명령을 그려 넣음
    ("borders", file("Write", "/lab/proj/one.txt")),
    ("mcp-nested", mcp("mcp__lab__batch_it", tags=["a", "b", "c"], opts={"x": 1, "y": {"z": "한글"}}, flag=True, text="line one\nline two")),
    ("mcp-empty", mcp("mcp__lab__ping", text="x")),
    ("mcp", mcp("mcp__lab__ping")),
    ("invisible", bash("echo start end")),
    ("blank-line", bash("touch q1.txt\ntouch q2.txt")),  # 앞 줄이 \\ 로 끝나면 빈 줄 하나로 뜻이 달라짐
    ("read-range", file("Read", "/etc/hosts")),
    ("mcp-long", mcp("mcp__lab__note_it", count=3, text=MEMO.replace(" 화면", "\n화면"))),
    ("mcp-long", mcp("mcp__lab__note_it", count=3, text=MEMO + " more")),
    ("mcp-long", mcp("mcp__lab__note_it", count=3)),
    ("search", {"tool_name": "WebSearch", "summary": "weather"}),
    ("notebook", file("NotebookEdit", "/lab/proj/sub/nb.ipynb")),
    ("write", file("Write", "/lab/proj/w2.txt")),
    ("write", file("Write", "/lab/proj/sub/w1.txt")),
    ("write", file("Write", "/lab/proj/w1.txt", cwd=None)),
    ("edit", bash("edit.txt")),
    ("read", file("Read", "/lab/other/outside.txt")),
    ("mcp", mcp(text="second note", count=2)),
    ("mcp", mcp(text="first note")),
    ("mcp", mcp("mcp__lab__note", text="first note", count=1)),
    ("fetch", {"tool_name": "WebFetch", "summary": "https://example.com/page"}),
    ("plan", bash("touch one.txt")),
    ("parallel", {"tool_name": None, "summary": "Claude needs your permission"}),
]


@pytest.mark.parametrize(("screen", "row"), SAME)
def test_the_open_dialog_matches_its_own_request(screen, row):
    assert remote._shows(row, SCREENS[screen])


@pytest.mark.parametrize(("screen", "row"), OTHER)
def test_the_open_dialog_never_matches_another_request(screen, row):
    assert not remote._shows(row, SCREENS[screen])


def test_every_captured_screen_is_read_as_a_dialog():
    assert len(SCREENS) == 21 and all(claude_dialog.read(screen) for screen in SCREENS.values())


@pytest.mark.parametrize("change", [
    lambda s: s[s.index(" Bash command"):],  # 창 위쪽이 화면 밖
    lambda s: s.replace(" touch one.txt\n╌", " touch one.txt\n … +3 lines\n╌"),  # 접힌 명령
    lambda s: s.replace("\n╌", "\n" + "╌" * 110 + "\n╌", 1),  # 모르는 모양
    lambda s: s + "\n✻ Working… (3s · esc to interrupt)",  # 이미 답한 창
    lambda s: s + "\n" + "─" * 40 + "\n❯\n" + "─" * 40 + "\n  ? for shortcuts",
])
def test_a_dialog_that_cannot_be_read_whole_is_not_confirmed(change):
    assert not remote._shows(bash("touch one.txt"), change(SCREENS["parallel"]))


def test_command_that_draws_a_dialog_cannot_pass_for_another():
    """명령 안에 창 모양 글을 넣어도 명령 칸 전체가 같아야 함 (여러 줄 명령은 줄마다 앞에 │ 가 붙음)."""
    fake = "rm -rf x\n" + "╌" * 40 + "\nDo you want to proceed?\n❯ 1. Yes\n" + "─" * 40 + "\nBash command\n" + "╌" * 40 + "\ntouch one.txt\n" + "╌" * 40
    shown = "\n".join(" │ " + line for line in fake.splitlines())
    screen = SCREENS["parallel"].replace("\n touch one.txt\n╌", "\n" + shown + "\n╌")
    assert not remote._shows(bash("touch one.txt"), screen)
    assert remote._shows(bash(fake), screen)


BOX = """⏺ Bash(make lint)
╭──────────────────────────────╮
│ Bash command                 │
│                              │
│   gh api repos/x/y/pulls     │
│   List pull requests         │
│                              │
│ Do you want to proceed?      │
│ ❯ 1. Yes                     │
│   2. No                      │
╰──────────────────────────────╯"""


def test_older_boxed_dialog():
    """명령 칸이 따로 없는 예전 상자: 명령 뒤의 설명까지 기록과 같아야 함."""
    assert remote._shows(bash("gh api repos/x/y/pulls", "List pull requests"), BOX)
    assert not remote._shows(bash("gh api repos/x/y/pulls"), BOX)  # 뒤에 붙은 줄이 명령인지 설명인지 모름
    assert not remote._shows(bash("make lint"), BOX)


CARD = """✻ Crunched for 13s · done 오후 3:43

╭ Run anyway? Auto mode blocked it: Destructive or Unwanted Actions
│ Claude says: Run the requested force push test
│ git push --force origin main
╰ ctrl+x y always · ctrl+x o once · ctrl+x d deny · Learn more

────────────────────────────────────────
❯
────────────────────────────────────────
  ⏵⏵ auto mode on (shift+tab to cycle)"""


def test_auto_mode_card_is_only_read_for_denial():
    row = bash("git push --force origin main", "Run the requested force push test")
    assert remote._shows(row, CARD, any_format=True) and not remote._shows(row, CARD)
    for other in ("git push", "origin main", "git push --force origin main --tags"):
        assert not remote._shows(bash(other), CARD, any_format=True)
    two = CARD.replace("│ git push", "│ rm -rf build\n│ git push")  # 앞 줄도 명령
    assert not remote._shows(row, two, any_format=True)
    assert not remote._shows(bash("git push --force origin main"), two, any_format=True)


def test_tools_without_a_known_dialog_say_so():
    row = {"tool_name": "Skill", "summary": "{}"}
    skill = SCREENS["parallel"].replace(" Bash command", " Use skill")
    assert claude_dialog.matches(row, claude_dialog.read(skill)) is None and not remote._shows(row, skill)
    assert claude_dialog.matches(row, claude_dialog.read(SCREENS["parallel"])) is False


def test_a_cut_record_is_neither_confirmed_nor_ruled_out():
    dialog = claude_dialog.read(SCREENS["mcp"])
    cut = {"tool_name": "mcp__lab__note_it", "summary": '{"count": 3, "te', "truncated": 1}
    assert claude_dialog.matches(cut, dialog) is None and claude_dialog.could_be(cut, dialog)
    full = mcp("mcp__lab__note_it", **json.loads(next(row for name, row in SAME if name == "mcp")["summary"]))
    assert claude_dialog.matches({**cut, "full_summary": full["summary"]}, dialog) is True


@pytest.mark.parametrize("other", ["echo start end", "echo start\nend", "echo  start end"])
def test_a_rival_may_differ_in_what_the_screen_cannot_show(other):
    dialog = claude_dialog.read(SCREENS["invisible"])
    assert not claude_dialog.matches(bash(other), dialog) and claude_dialog.could_be(bash(other), dialog)
    assert not claude_dialog.could_be(bash("echo start"), dialog)


def test_reading_any_mix_of_dialog_lines_never_fails():
    import random
    rng = random.Random(1)
    parts = [line for screen in SCREENS.values() for line in screen.splitlines()] + CARD.splitlines() + BOX.splitlines() + ["", " ", "│", "╭"]
    rows = [row for _, row in SAME] + [{"tool_name": "Skill", "summary": "{}"}, file("Edit", "a\0b")]
    marks = [" Do you want to proceed?", " ❯ 1. Yes", "─" * 100, "╌" * 100]
    for _ in range(3000):
        screen = "\n".join(rng.choice(marks if rng.random() < .5 else parts) for _ in range(rng.randint(1, 14)))
        dialog = claude_dialog.read(screen)
        if dialog:
            for row in rows:
                claude_dialog.could_be(row, dialog)


def test_a_deeply_nested_value_is_unknown_instead_of_an_error(request):
    limit = sys.getrecursionlimit()  # eth_account (the agentnet extra) raises it to 100000 for the whole process
    request.addfinalizer(lambda: sys.setrecursionlimit(limit))
    sys.setrecursionlimit(1000)
    deep = '{"text": ' + "[" * 3000 + "]" * 3000 + "}"
    dialog = claude_dialog.read(SCREENS["mcp"])
    row = {"tool_name": "mcp__lab__note_it", "summary": deep}
    assert claude_dialog.matches(row, dialog) is None and claude_dialog.could_be(row, dialog)
    assert not remote._shows(row, SCREENS["mcp"])
