"""지금 떠 있는 Claude 확인 창이 기록한 요청(remote_ask)의 창인지 — 창 안의 글만 봄.

도구 여러 개를 함께 부르면 대화에는 명령이 모두 보이고 창은 하나씩 뜸 (12-24 실측, v2.1.345~357). 화면 전체에서 명령을 찾으면
둘째 요청의 '허용' 이 첫 명령을 승인함 → 창의 명령 칸과 기록이 글자까지 같을 때만 같은 창으로 봄.
잘렸거나 모르는 모양이면 같다고 하지 않음 (키를 넣지 않고 탭에서 확인하게 함).

────────────────                 창 위 가로줄. 진짜 테두리는 첫 칸에서 시작하고 창 안의 글은 모두 들여 씀
 Bash command                    머리글 (하위 에이전트면 ' · from the … agent')
 Create one.txt file             에이전트 설명 (명령이 아님)
╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌
 touch one.txt                   명령 칸. 여러 줄이거나 접히면 줄마다 앞에 │ (접힌 줄은 끊긴 자리의 빈칸이 남음)
╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌
 Do you want to proceed?
 ❯ 1. Yes
"""
import json
import os
import re
import unicodedata
from dataclasses import dataclass

_RULE = re.compile(r"^(?:[─━]{10,}|╭[─━]{4,})")  # 새 형식의 가로줄 · 예전 상자의 윗줄
_DASHES = re.compile(r"^╌{10,}$")
_CARD = re.compile(r"^╭\s*Run anyway\?", re.I)
_CARD_END = re.compile(r"^(?:╰\s*)?ctrl\+x\s+y\b", re.I)
_OPTION = re.compile(r"^[\s│┃]*(?:[❯›>]\s*)?1[.)]\s")
_FILE_TITLE = re.compile(r"^(?:create|edit|overwrite|write|update)\s+(?:file|notebook)\b", re.I)
_NOTEBOOK_ACTION = re.compile(r"^(?:Replace|Insert|Delete)\b")
_KNOWN_TITLE = re.compile(r"^(?:Bash command|Read file|Fetch|Ready to code)\b")
_NAME = re.compile(r"^[A-Za-z_$][\w$]*$")
_LINES = re.compile(r" · lines? [\d-]+$")  # Read 의 읽을 범위
_CODE = re.compile(r"<U\+[0-9A-F]{4,6}>")
WRAP_SLACK = 8  # 창 너비에서 여백을 뺀 만큼 차 있어야 접힌 줄로 봄


@dataclass
class Dialog:
    title: str
    head: list[str]      # 머리글과 명령 칸 사이 (설명·파일 이름). 칸이 없으면 머리글 아래 전부
    body: list[str]      # 명령 칸 (줄 앞의 빈칸 그대로)
    question: str = ""
    framed: bool = False
    width: int = 0
    card: bool = False   # 새 단축키 줄 창 (auto mode 거부 카드)


def _inner(line: str) -> str:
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
    lines = [line.rstrip() for line in screen.splitlines()]
    if remote.card_shown(screen):
        end = next((i for i in range(len(lines) - 1, -1, -1) if _CARD_END.match(lines[i].strip("│┃ "))), None)
        if end is None:
            return None
        top = next((i for i in range(end - 1, -1, -1) if _CARD.match(lines[i])), None)
        body = _text(lines[top + 1:end]) if top is not None else _text(lines[:end])[-1:]
        return Dialog("", [], body, card=True)
    ask = max((i for i, line in enumerate(lines) if any(m in line for m in remote.DIALOG_MARKS)), default=None)
    if ask is None:
        return None
    option = next((i for i in range(ask + 1, len(lines)) if _OPTION.match(lines[i])), None)
    if option is None:
        return None
    question = " ".join(_text(lines[ask:option]))
    tops = [i for i in range(ask) if _RULE.match(lines[i])]
    while tops and not _text(lines[tops[-1] + 1:ask]):  # 계획 승인 창은 질문 바로 위에도 가로줄이 있음
        ask = tops.pop()
    if not tops:
        return None
    block = lines[tops[-1] + 1:ask]
    marks = [i for i, line in enumerate(block) if _DASHES.match(line)]
    if marks and len(marks) != 2:
        return None
    title, *head = _text(block[:marks[0]] if marks else block) or [""]
    if not title:
        return None  # 머리글이 없는 모양은 모름
    if not marks:
        return Dialog(title, head, [], question)
    body = [line[3:] if line.startswith(" │ ") else "" if line == " │" else line[1:] for line in block[marks[0] + 1:marks[1]]]
    return Dialog(title, head, body, question, True, _width(block[marks[0]]))


_PERMISSION = re.compile(r"(?:^|\s)(?:Do you want to (?:proceed|(?:make this edit|create|overwrite|allow|insert|delete|replace)\b.*)|Would you like to proceed)\?$")


def asks_permission(screen: str) -> bool:
    """떠 있는 창이 권한 확인 창인지 (AskUserQuestion 의 질문이 아니라)."""
    dialog = read(screen)
    return dialog is not None and (dialog.framed or dialog.card or bool(
        _KNOWN_TITLE.match(dialog.title) or _FILE_TITLE.match(dialog.title) or dialog.title.startswith("Tool use")))


def asks_like_permission(prompt: str, options: list) -> bool:
    """물음과 첫 보기가 권한 확인 창과 같은 질문 (계획 승인은 'Yes, and use auto mode'). 창 위쪽이 잘려 무슨 창인지 모를 때도 가를 수 없어, 채널에서 답하지 않음."""
    return bool(_PERMISSION.search(prompt)) and bool(options) and str(options[0]).strip().lower().startswith("yes")


def _width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def _same(recorded: str, shown: list[str], width: int) -> bool:
    """명령 칸 전체가 기록과 같은지. 줄바꿈과 빈칸을 구분함: 기록에 줄바꿈이 없는 곳에서 화면 줄이 바뀌면 그 줄이 꽉 차
    있을 때만 (접힌 것). 'a⏎rm b' 와 'a rm b' 는 다른 명령."""
    recorded = "".join(f"<U+{ord(ch):04X}>" if unicodedata.category(ch) == "Cf" else ch for ch in recorded)  # 안 보이는 글자의 표시
    left = [x.expandtabs(8).rstrip() for x in recorded.strip("\n").split("\n")]
    shown = "\n".join(x.rstrip() for x in shown).strip("\n").split("\n")
    if not any(left) or not any(shown):
        return False
    for line in left:
        if not shown or not line.startswith(shown[0]):
            return False
        last = shown.pop(0)
        line = line[len(last):]
        while line.strip():
            if not shown:
                return False
            piece = shown.pop(0)
            if not line.startswith(piece):
                line, piece = line.lstrip(" "), piece.lstrip(" ")
            if not piece or not line.startswith(piece):
                return False
            if _width(last) + _width(re.match(r"\s*\S*", piece)[0]) < width - WRAP_SLACK:
                return False
            last, line = piece, line[len(piece):]
    return not shown


def _squash(text: str) -> str:
    """빈칸·줄바꿈·안 보이는 글자를 뺌."""
    return "".join(ch for ch in _CODE.sub("", text) if not ch.isspace() and unicodedata.category(ch)[0] != "C")


def _alike(recorded: str, shown: list[str], width: int) -> bool:
    return _squash(recorded) == _squash("".join(shown))


def _loose(recorded: str, shown: list[str]) -> bool:
    """명령 칸이 없는 예전 상자·카드: 줄이 바뀐 까닭을 알 수 없어 빈칸은 있고 없음만 봄."""
    return bool(shown) and "".join(recorded.split()) == "".join("".join(shown).split())


def _path(shown: str, row: dict) -> bool:
    """창의 파일 이름은 작업 폴더 기준이라 그 폴더로 풀어 견줌. 이름만 같은 다른 폴더의 파일은 같은 창이 아님."""
    cwd, name = row.get("cwd") or "", os.path.expanduser(shown)
    if not name or not (cwd or os.path.isabs(name)):
        return False
    here = [os.path.realpath(os.path.join(cwd, x)) for x in (name, os.path.expanduser((row.get("summary") or "").strip()))]
    return here[0] == here[1]


def _letters(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


def _command(row: dict) -> tuple[str, str]:
    """(명령, 에이전트 설명). 명령 원문이 없으면(옛 기록·아주 긴 명령) 요약에서."""
    from stoner import remote
    summary = row.get("full_summary") or row.get("summary") or ""
    command = row.get("command")
    for mark in (remote._EN["에이전트 설명: {desc}"], "에이전트 설명: {desc}"):
        lead, found, desc = summary.rpartition("\n\n" + mark.removesuffix("{desc}"))
        if found:
            return command or lead, desc
    return command or summary, ""


def _value(value) -> str:
    """MCP 창에 보이는 값 모양 (12-24 실측: ["a", "b c"] · { x: 1, y: { z: "한글" } })."""
    if isinstance(value, dict):
        inner = ", ".join(f"{k if _NAME.match(k) else json.dumps(k, ensure_ascii=False)}: {_value(v)}" for k, v in value.items())
        return "{ " + inner + " }" if inner else "{}"
    if isinstance(value, list):
        return "[" + ", ".join(map(_value, value)) + "]"
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return json.dumps(value, ensure_ascii=False)


def _mcp(tool: str, summary: str, dialog: Dialog, same) -> bool | None:
    name = _letters(tool.removeprefix("mcp__"))  # 창에는 'lab — Note It Tool: (MCP)' 처럼 보임
    label = " ".join(dialog.head) if dialog.framed else next(iter(dialog.head), "")
    if not dialog.title.startswith("Tool use") or _letters(label) not in (name + "toolmcp", name + "mcp"):
        return False
    try:
        given = json.loads(summary or "{}")
    except ValueError:
        return None  # 잘린 기록이라 견줄 수 없음
    if not isinstance(given, dict):
        return False
    if not given:
        return not dialog.framed
    body, keys = [line for line in dialog.body if line.strip()], list(given)
    for key, following in zip(keys, [*keys[1:], None]):
        if not body:
            return False
        if body[0] == f"{key}:" and isinstance(given[key], str):  # 길거나 여러 줄인 글은 다음 줄부터 '  │ ' 뒤에
            end = next((i for i, line in enumerate(body[1:], 1) if not line.startswith("  │")), len(body))
            if not same(given[key], [line[4:] for line in body[1:end]], dialog.width - 4):
                return False
        else:
            end = len(body) if following is None else next(
                (i for i, line in enumerate(body[1:], 1) if line == f"{following}:" or line.startswith(f"{following}: ")), len(body))
            if not same(f"{key}: {_value(given[key])}", body[:end], dialog.width):
                return False
        body = body[end:]
    return not body


def _card(tool: str, row: dict, summary: str, body: list[str]) -> bool:
    """카드: 'Claude says: <설명>' 한 줄(없을 수도, 접힐 수도) 아래 명령. 그 밖의 줄이 위에 있으면 명령의 앞부분일 수 있음."""
    command, desc = _command(row) if tool == "Bash" else (summary, "")
    for i in range(len(body)):
        before = body[:i]
        if any(_loose(text, body[i:]) for text in (command, f"{tool}({command})")) and (
                not before or before[0].startswith("Claude says:") and (i == 1 or bool(desc) and _loose("Claude says: " + desc, before))):
            return True
    return False


def known(tool: str) -> bool:
    """창 모양을 아는 도구인지. 모르면 원격으로 허용할 수 없음."""
    from stoner import remote
    return tool in ("Bash", "Read", "WebFetch", "WebSearch", "계획 승인", remote._EN["계획 승인"], *remote.SAFE_EDIT_TOOLS) \
        or tool.startswith("mcp__")


def could_be(row: dict, dialog: Dialog) -> bool:
    """그 창이 이 요청의 것일 수도 있는지: 화면으로 가리기 어려운 차이(빈칸·안 보이는 글자)와 잘린 기록은 같다고 봄.
    다른 요청의 창에 키가 들어가지 않게 하는 데 씀."""
    return matches(row, dialog) is not False or matches(row, dialog, _alike) is not False


def matches(row: dict, dialog: Dialog, same=_same) -> bool | None:
    """그 창이 기록한 요청의 창인지. 이 도구의 창 모양을 모르거나 기록이 잘려 말할 수 없으면 None.
    기록과 화면은 작업 세션이 만듦: 이상한 값(깊이 겹친 JSON·파일 이름의 NUL)에도 listen 이 끊기지 않게 모른다고 함."""
    try:
        return _matches(row, dialog, same)
    except (ValueError, RecursionError, OSError):
        return None


def _matches(row: dict, dialog: Dialog, same) -> bool | None:
    from stoner import remote
    tool, summary = row.get("tool_name") or "", (row.get("full_summary") or row.get("summary") or "").strip()
    unsure = None if row.get("truncated") and not row.get("full_summary") else False
    title, head, question = dialog.title, dialog.head, dialog.question
    if dialog.card:
        return _card(tool, row, summary, dialog.body)
    plain = question.startswith("Do you want to proceed?")
    if tool == "Bash":
        command, desc = _command(row)
        if not title.startswith("Bash command") or not plain:
            return False
        return (same(command, dialog.body, dialog.width) if dialog.framed else
                _loose(f"{command} {desc}", head) or _loose(command, head)) or (not row.get("command") and unsure)
    if tool == "Read":
        shown = "".join(x.strip() for x in dialog.body if x.strip())
        return title.startswith("Read file") and plain and _path(_LINES.sub("", shown.removeprefix("Read(").removesuffix(")")), row)
    if tool in remote.SAFE_EDIT_TOOLS:
        end = next((i for i, line in enumerate(head) if _NOTEBOOK_ACTION.match(line)), len(head)) if tool == "NotebookEdit" else len(head)
        shown = "".join(head[:end]) if dialog.framed else next(iter(head), "")
        name = "".join(os.path.basename(summary).split())
        return bool(_FILE_TITLE.match(title)) and _path(shown, row) and name in "".join(question.split())
    if tool in ("계획 승인", remote._EN["계획 승인"]):
        return title.startswith("Ready to code") and question.startswith("Would you like to proceed?")  # 계획 창은 한 번에 하나
    if tool == "WebFetch":
        end = next((i for i, line in enumerate(dialog.body) if line.startswith("prompt:")), len(dialog.body))
        return title.startswith("Fetch") and "to fetch this content" in question and (
            same("url: " + summary, dialog.body[:end], dialog.width) or unsure)
    if tool == "WebSearch":
        return title.startswith("Tool use") and plain and (
            same(f"Web Search({_value(summary)})", dialog.body, dialog.width) or unsure)
    if tool.startswith("mcp__"):
        return plain and _mcp(tool, summary, dialog, same)
    if _KNOWN_TITLE.match(title) or _FILE_TITLE.match(title) or "(MCP)" in " ".join(head):
        return False  # 다른 도구의 창
    return None
