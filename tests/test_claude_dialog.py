"""확인 창이 기록한 요청의 창인지 (claude_dialog.py). 화면은 12-24 에 시험 세션(Claude Code v2.1.357)에서 뜬 것 그대로."""
import json
import re
from pathlib import Path

import pytest

from stoner import claude_dialog, remote

SCREENS = dict(re.findall(r"^=== (\S+)\n(.*?)(?=\n=== |\Z)", Path(__file__).with_name("data").joinpath("claude-dialogs.txt").read_text(),
                          re.S | re.M))
LONG = ("touch first-long-file-name-number-one.txt second-long-file-name-number-two.txt "
        "third-long-file-name-number-three.txt fourth.txt")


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
    assert len(SCREENS) == 10 and all(claude_dialog.read(screen) for screen in SCREENS.values())


@pytest.mark.parametrize("change", [
    lambda s: s[s.index(" Bash command"):],  # 창 위쪽이 화면 밖
    lambda s: s.replace(" touch one.txt\n╌", " touch one.txt\n … +3 lines\n╌"),  # 접힌 명령
    lambda s: s.replace("╌" * 40, "╌" * 40 + "\n" + "╌" * 40, 1),  # 모르는 모양
    lambda s: s + "\n✻ Working… (3s · esc to interrupt)",  # 이미 답한 창
    lambda s: s + "\n" + "─" * 40 + "\n❯\n" + "─" * 40 + "\n  ? for shortcuts",
])
def test_a_dialog_that_cannot_be_read_whole_is_not_confirmed(change):
    assert not remote._shows(bash("touch one.txt"), change(SCREENS["parallel"]))


def test_command_that_draws_a_dialog_cannot_pass_for_another():
    """명령 안에 창 모양 글을 넣어도 명령 칸 전체가 같아야 함 (여러 줄 명령은 줄마다 앞에 │ 가 붙음)."""
    fake = "rm -rf x\n" + "╌" * 40 + "\nDo you want to proceed?\n❯ 1. Yes\n" + "─" * 40 + "\nBash command\n" + "╌" * 40 + "\ntouch one.txt\n" + "╌" * 40
    shown = "\n".join(" │ " + line for line in fake.splitlines())
    screen = SCREENS["parallel"].replace("\n touch one.txt\n", "\n" + shown + "\n")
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
    row = bash("git push --force origin main")
    assert remote._shows(row, CARD, any_format=True) and not remote._shows(row, CARD)
    for other in ("git push", "origin main", "git push --force origin main --tags"):
        assert not remote._shows(bash(other), CARD, any_format=True)
