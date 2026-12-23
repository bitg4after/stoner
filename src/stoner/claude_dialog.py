"""지금 떠 있는 Claude 확인 창이 기록한 요청(remote_ask)의 창인지 — 창 안의 글만 봄.

도구 여러 개를 함께 부르면 대화에는 명령이 모두 보이고 창은 하나씩 뜸 (12-24 실측, v2.1.345~357). 화면 전체에서 명령을 찾으면
둘째 요청의 '허용' 이 첫 명령을 승인함 → 창의 명령 칸과 기록이 글자까지 같을 때만 같은 창으로 봄.
잘렸거나 모르는 모양이면 같다고 하지 않음 (키를 넣지 않고 탭에서 확인하게 함).

    ────────────────                 창 위 가로줄 (대화 글과의 경계)
     Bash command                    머리글 (하위 에이전트면 ' · from the … agent')
     Create one.txt file             에이전트 설명 (명령이 아님)
    ╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌
     touch one.txt                   명령 칸 (여러 줄·접힌 줄은 앞에 │)
    ╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌
     Do you want to proceed?
     ❯ 1. Yes
"""
import json
import os
import re
from dataclasses import dataclass

_RULE = re.compile(r"^(?:[─━]{10,}|╭[─━]{4,}╮?)")  # 새 형식의 가로줄 · 예전 상자의 윗줄 (명령 속 가로줄은 │ 뒤라 안 걸림)
_DASHES = re.compile(r"^╌{10,}$")
_CARD = re.compile(r"^╭\s*Run anyway\?", re.I)
_CARD_END = re.compile(r"^(?:╰\s*)?ctrl\+x\s+y\b", re.I)
_FILE_TITLE = re.compile(r"^(?:create|edit|overwrite|write|update)\s+(?:file|notebook)\b", re.I)


@dataclass
class Dialog:
    title: str
    head: list[str]     # 머리글과 명령 칸 사이 (설명·파일 이름)
    body: list[str]     # 명령 칸. 칸이 없는 예전 상자면 머리글 아래 전부
    framed: bool        # 명령 칸이 따로 있음
    card: bool = False  # 새 단축키 줄 창 (auto mode 거부 카드)


def _inner(line: str) -> str:
    """창 안쪽 글: 앞의 │(여러 줄 명령·상자)와 상자 오른쪽 │ 를 뺌."""
    line = line.strip()
    if line[:1] in ("│", "┃"):
        line = line[1:]
        if line[-1:] in ("│", "┃"):
            line = line[:-1]
    return line.strip()


def _text(lines) -> list[str]:
    return [x for x in map(_inner, lines) if x]


def read(screen: str) -> Dialog | None:
    """화면 맨 아래에 떠 있는 창. 없거나 위쪽이 잘려 어디부터 창인지 모르면 None."""
    from stoner import remote
    if not remote.dialog_shown(screen):
        return None
    lines = [line.strip() for line in screen.splitlines()]
    if remote.card_shown(screen):
        end = next(i for i in range(len(lines) - 1, -1, -1) if _CARD_END.match(lines[i].strip("│┃ ")))
        top = next((i for i in range(end - 1, -1, -1) if _CARD.match(lines[i])), None)
        return Dialog("", [], _text(lines[(-1 if top is None else top) + 1:end]), False, card=True)
    ask = max((i for i, line in enumerate(lines) if any(m in line for m in remote.DIALOG_MARKS)), default=None)
    if ask is None:
        return None
    tops = [i for i in range(ask) if _RULE.match(lines[i])]
    while tops and not _text(lines[tops[-1] + 1:ask]):  # 계획 승인 창은 질문 바로 위에도 가로줄이 있음
        ask = tops.pop()
    if not tops:
        return None
    block = lines[tops[-1] + 1:ask]
    marks = [i for i, line in enumerate(block) if _DASHES.match(line)]
    if marks and len(marks) != 2:
        return None
    title, *head = _text(block[:marks[0]] if marks else block)
    return Dialog(title, head if marks else [], _text(block[marks[0] + 1:marks[1]]) if marks else head, bool(marks))


def _same(recorded: str, shown: list[str]) -> bool:
    """화면은 긴 줄을 접음 → 줄이 바뀌는 곳의 빈칸만 있어도 없어도 되고, 나머지 글자와 띄어쓰기는 모두 같아야 함."""
    left = " ".join(recorded.split())
    if not left or not shown:
        return False
    for line in shown:
        line = " ".join(line.split())
        if not left.startswith(line):
            return False
        left = left[len(line):].lstrip(" ")
    return not left


def _path(shown: list[str], row: dict) -> bool:
    """창의 파일 이름은 작업 폴더 기준이라 그 폴더로 풀어 견줌. 이름만 같은 다른 폴더의 파일은 같은 창이 아님."""
    cwd, name = row.get("cwd") or "", os.path.expanduser("".join(shown))
    if not name or not (cwd or os.path.isabs(name)):
        return False
    here = [os.path.realpath(os.path.join(cwd, x)) for x in (name, os.path.expanduser(row["summary"].strip()))]
    return here[0] == here[1]


def _letters(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


def _command(row: dict) -> tuple[str, str]:
    """(명령, 에이전트 설명). 명령 원문이 없는 옛 기록은 요약에서. 잘린 요약은 화면과 달라 같은 창으로 안 봄."""
    from stoner import remote
    summary = row.get("summary") or ""
    command = row.get("command")
    for mark in {remote._EN["에이전트 설명: {desc}"], "에이전트 설명: {desc}"}:
        lead, found, desc = summary.rpartition("\n\n" + mark.removesuffix("{desc}"))
        if found:
            return command or lead, desc
    return command or summary, ""


def matches(row: dict, dialog: Dialog) -> bool:
    """그 창이 기록한 요청의 창인지."""
    from stoner import remote
    tool, summary = row.get("tool_name") or "", (row.get("summary") or "").strip()
    body = dialog.body
    if dialog.card:  # 명령은 단축키 줄 바로 위. 앞의 설명은 어디까지인지 몰라 끝에서부터 견줌
        command = _command(row)[0] if tool == "Bash" else summary
        return any(_same(text, body[i:]) for i in range(len(body)) for text in (command, f"{tool}({command})"))
    if tool == "Bash":
        command, desc = _command(row)
        return dialog.title.startswith("Bash command") and (
            _same(command, body) or not dialog.framed and bool(desc) and _same(f"{command} {desc}", body))
    if tool == "Read":
        shown = "".join(body)
        return dialog.title.startswith("Read file") and _path([shown.removeprefix("Read(").removesuffix(")")], row)
    if tool in remote.SAFE_EDIT_TOOLS:
        return bool(_FILE_TITLE.match(dialog.title)) and _path(dialog.head if dialog.framed else body[:1], row)
    if tool in ("계획 승인", remote._EN["계획 승인"]):
        return dialog.title.startswith("Ready to code")  # 계획 창은 한 번에 하나
    if tool == "WebFetch":
        end = next((i for i, line in enumerate(body) if line.startswith("prompt:")), len(body))
        return dialog.title.startswith("Fetch") and _same("url: " + summary, body[:end])
    if tool.startswith("mcp__"):
        try:
            given = json.loads(summary)
        except ValueError:
            return False
        name = _letters(tool.removeprefix("mcp__"))  # 창에는 'lab — Note It Tool: (MCP)' 처럼 보임
        if not isinstance(given, dict) or _letters(" ".join(dialog.head)) not in (name + "toolmcp", name + "mcp"):
            return False
        return _same("\n".join(f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in given.items()), body) if given else not body
    return False
