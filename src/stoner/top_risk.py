"""What the page says about a permission before it can be allowed, and whether one press is enough. One rule for every way in:
the buttons, the keys of the tab screen, the prompts of Codex and the conversation that the dashboard runs itself.

danger: the kind of risky work, from the command (actkind) or as it was recorded (remote.DANGER). masked: a part is hidden.
Both take a typed word. unknown: nobody recognized the command. The page says so, and one press allows it: that is no claim that it is safe.
A prompt that cannot be read counts as risky."""
import functools
import re
import time
from pathlib import Path

from stoner import actkind, claude_dialog, i18n, incident, remote

WORDS = ("허용", "allow")
UNREAD = "내용 모름"
FORCE = "강제"

ACCESS = "원격 접속 허용"

# (what happens and what cannot be undone, the same in English), the most dangerous kind first. Never a word of comfort: a file can be put back, but not
# what ran in the meantime. Where it depends on the command, it may be impossible to undo.
_ABOUT = {
    actkind.MONEY: ("돈이 나가거나 거래가 될 수 있습니다. 되돌리지 못할 수 있습니다.",
                    "It may spend money or make a trade. This may be impossible to undo."),
    actkind.FETCHED: ("인터넷에서 받은 코드를 바로 실행합니다. 무엇을 하는지 알 수 없고, 되돌리지 못할 수 있습니다.",
                      "It runs code straight from the internet. What it does is unknown, and it may be impossible to undo."),
    actkind.DELETE: ("파일이나 자료를 지우거나 덮어씁니다. 따로 남긴 사본이 없으면 되돌릴 수 없습니다.",
                     "It deletes or overwrites files or data. Without a copy elsewhere, this cannot be undone."),
    FORCE: ("강제로 덮어쓰거나 확인하는 단계를 건너뜁니다. 덮어쓴 것은 되돌리지 못할 수 있습니다.",
            "It overwrites by force or skips a check. What it overwrites may be impossible to bring back."),
    ACCESS: ("다른 컴퓨터에서 이 컴퓨터로 들어올 수 있게 만들 수 있습니다. 들어와서 한 일은 되돌릴 수 없습니다.",
             "It may let another computer log in to this one. What is done there cannot be undone."),
    actkind.CONFIG: ("앞으로 자동으로 실행될 수 있습니다. 설정이나 시작 파일을 바꾸는 명령입니다. 그사이 실행된 일과 덮어쓴 내용은 되돌릴 수 없습니다.",
                     "It may run by itself from now on. The command changes settings or startup files. What has run in the meantime and what was overwritten cannot be brought back."),
    actkind.SECRET: ("비밀번호나 키를 읽을 수 있습니다. 한번 읽은 것은 되돌릴 수 없습니다.",
                     "It may read passwords or keys. Once read, this cannot be undone."),
    actkind.DEPLOY: ("이 컴퓨터 밖에 올리거나, 올려 둔 것을 바꿉니다. 이미 나간 것은 되돌릴 수 없습니다.",
                     "It publishes something outside this computer, or changes what is there. What has gone out cannot be taken back."),
    actkind.SEND: ("이 컴퓨터 밖으로 무언가를 보내거나, 밖에 있는 것을 바꿉니다. 이미 보낸 것은 되돌릴 수 없습니다.",
                   "It sends something out of this computer, or changes something outside it. What was sent cannot be taken back."),
    actkind.HISTORY: ("git 기록을 바꾸거나 지웁니다. 커밋한 것도, 커밋하지 않은 변경도 되돌리지 못할 수 있습니다.",
                      "It changes or deletes git history. Commits and changes that were not committed may be impossible to bring back."),
    actkind.REMOTE: ("다른 컴퓨터에서 실행합니다. 되돌리지 못할 수 있습니다.",
                     "It runs on another computer. This may be impossible to undo."),
    actkind.SYSTEM: ("컴퓨터의 권한이나 설정을 바꾸거나, 돌고 있는 프로그램을 끕니다. 되돌리지 못할 수 있습니다.",
                     "It changes permissions or settings of the computer, or stops a running program. This may be impossible to undo."),
    actkind.INSTALL: ("프로그램을 설치하고, 그러면서 그 안의 코드를 실행할 수 있습니다. 실행된 일은 되돌릴 수 없습니다.",
                      "It installs software and may run code from it. What has run cannot be undone."),
    "push·merge": ("git 기록이나 올려 둔 코드를 바꿀 수 있습니다. 되돌리지 못할 수 있습니다.",
                   "It may change the git history or published code. This may be impossible to undo."),
    remote.DANGER_LONG: ("명령이 길어 위험한 부분을 놓치기 쉽습니다. 되돌리지 못할 수 있습니다.",
                         "The command is long, so a risky part is easy to miss. This may be impossible to undo."),
    remote.DANGER_UNSAFE: ("미리 허용해 둔 명령이 아닙니다. 되돌리지 못할 수 있습니다.",
                           "It is not a command that was allowed in advance. This may be impossible to undo."),
}
# Everyday commands that belong to a kind above and are less than its words say. Who is warned of everything reads no warning.
# Only a whole command of this very form, in the same case (git branch -d is not -D): with anything beside it, the words of its kind stay.
_EVERYDAY = [(re.compile(form), *says) for form, *says in (
    (r"git config (?:--(?:global|local) )?(?i:user\.(?:name|email)|color\.ui|pull\.(?:rebase|ff)|push\.(?:default|autosetupremote)|init\.defaultbranch|fetch\.prune) .+",
     "git 설정 하나를 바꿉니다. 전에 적혀 있던 값은 남지 않습니다.", "It changes one git setting. The value it had before is not kept."),
    (r"chmod [ugoa]*\+x(?: [^ -][^ ]*)+", "파일을 프로그램으로 실행할 수 있게 합니다. 실행하지는 않습니다.", "It makes files executable. It does not run them."),
    (r"kill (?:-\w+ )?\d+(?: \d+)*", "돌고 있는 프로그램을 끕니다. 그 안에서 저장하지 않은 것은 되돌릴 수 없습니다.",
     "It stops a running program. What was not saved in it cannot be brought back."),
    (r"git merge (?:--(?:no-ff|ff-only|no-edit) )*[^ -][^ ]*", "이 컴퓨터의 지금 브랜치에 다른 브랜치를 합칩니다. 밖으로 올리지는 않습니다.",
     "It merges another branch into the current one on this computer. It does not publish it."),
    (r"git branch -d(?: [^ -][^ ]*)+", "브랜치의 이름을 지웁니다. 아직 합치지 않은 브랜치는 git이 지우지 않습니다.",
     "It deletes the name of a branch. Git keeps a branch that is not merged yet."))]
_PLAIN = re.compile(r"[\w./:@=+,%~ '\"-]+")
_RANK = {kind: at for at, kind in enumerate(_ABOUT)}
# The kinds as a hook records them. Its words are wider than those of actkind, so they count only when that found nothing.
_ABOUT.update({"삭제": _ABOUT[actkind.DELETE], "권한·시스템": _ABOUT[actkind.SYSTEM], "종료": _ABOUT[actkind.SYSTEM],
               remote.SECRET: _ABOUT[actkind.SECRET], "원격 실행": _ABOUT[actkind.FETCHED]})
_NOT_KNOWN = ("무엇을 하는지 알 수 없습니다. 되돌리지 못할 수 있습니다.", "What it does is unknown. It may be impossible to undo.")
_MORE = ("알아보지 못한 부분도 있어 다른 일을 할 수 있습니다.", "Part of it was not recognized, so it may do other things as well.")
_ORDER = [_NOT_KNOWN[0], *dict.fromkeys(ko for ko, _ in _ABOUT.values()), *(ko for _, ko, _ in _EVERYDAY), _MORE[0]]
t = i18n.translator(dict([*_ABOUT.values(), _NOT_KNOWN, _MORE, *(says for _, *says in _EVERYDAY)]))
_ONTO = re.compile(r"\bgit\b[^;&|\n]*\bpush\b[^;&|\n]*\s['\"]?\+\S")  # git push origin +main


def _also(tool: str, text: str, kinds) -> list[str]:
    """What the kinds of a command leave out: it stands behind another one (sudo rm), or in an argument."""
    if tool != "Bash":
        return [ACCESS] if "authorized_keys" in text and kinds else []
    seen = remote.dangers(f"{tool}\n{text}", text)
    return [kind for kind, there in ((FORCE, FORCE in seen or _ONTO.search(text)), (ACCESS, "authorized_keys" in text and kinds),
                                     (actkind.DELETE, "삭제" in seen and not {actkind.DELETE, actkind.HISTORY} & {*kinds})) if there]


def needs_word(found: dict) -> bool:
    return bool(found.get("danger") or found.get("masked"))


def given(payload: dict) -> bool:
    return str(payload.get("confirm", "")).strip().lower() in WORDS


@functools.lru_cache(maxsize=512)
def _judged(tool: str, text: str, cwd: str | None, recorded: bool, _minute: int) -> tuple[tuple, bool, tuple]:
    """(kinds, known, what to say about them). recorded: a hook already looked for remote.DANGER, with more knowledge of the work folder.
    _minute: it also looks at files, such as where a link points, so nothing is kept for longer."""
    from stoner import confine
    try:
        root = confine.git_root(Path(cwd)) if cwd else None
        found = actkind.judge(tool, text, cwd, [root or cwd] if cwd else None)
        kinds = found.kinds or ([UNREAD] if found.over else [])
        if not kinds and not recorded and tool == "Bash":
            kinds = [kind for kind in remote.dangers(f"{tool}\n{text}", text) if kind != remote.SECRET]
        kinds = sorted(kinds, key=lambda kind: _RANK.get(kind, len(_RANK)))
        every = sorted({*kinds, *(_also(tool, text, kinds) if kinds else [])}, key=lambda kind: _RANK.get(kind, len(_RANK)))
        more = found.kinds and (not found.known or any(where in (actkind.INSIDE, actkind.OUTSIDE) for where, _ in found.runs))
        said = [_ABOUT.get(kind, _NOT_KNOWN)[0] for kind in every]
        if tool == "Bash" and len(every) == 1 and _PLAIN.fullmatch(text.strip()):
            said = next(([ko] for form, ko, _ in _EVERYDAY if form.fullmatch(text.strip())), said)
        return tuple(kinds), found.known, tuple(dict.fromkeys([*said, *([_MORE[0]] if more else [])]))
    except Exception:  # it only reads text, and no text may keep a prompt from the page
        return (UNREAD,), False, (_NOT_KNOWN[0],)


def _judge(tool: str, text: str, cwd: str | None, recorded: bool) -> tuple[tuple, bool, tuple]:
    return _judged(tool, text, cwd, recorded, int(time.time() // 60))


def _lines(about) -> list[str]:
    return [t(line) for line in sorted({*about}, key=_ORDER.index)]


def _say(kinds, known: bool, about=()) -> dict:
    if kinds:
        return {"danger": " · ".join(map(remote.t, kinds)), "about": _lines(about)}
    return {} if known else {"unknown": True}


def unread() -> dict:
    return _say((UNREAD,), False, (_NOT_KNOWN[0],))


def about_row(row: dict) -> list[str]:
    """What to say about a request that was recorded as risky."""
    kinds, _, said = _judge(row["tool_name"] or "", remote._asked(row), row.get("cwd"), True)
    kind = row["danger"]
    if not kinds or kind == remote.SECRET and actkind.SECRET not in kinds:
        said = (_ABOUT.get(kind, _NOT_KNOWN)[0], *said)
    return _lines(said)


def of_command(tool: str, text: str, cwd: str | None = None) -> dict:
    return _say(*_judge(tool, text, cwd, False))


def of_row(row: dict) -> dict:
    """A request on record whose own classification found nothing."""
    return _say(*_judge(row["tool_name"] or "", remote._asked(row), row.get("cwd"), True))


def _wrapped(lines: list[str], cwd: str | None) -> dict:
    """A command as a terminal broke it into lines: a break may be one of the command, a space, or nothing."""
    found = [_judge("Bash", mark.join(lines), cwd, False) for mark in ("\n", " ", "")]
    kinds = sorted({kind for kinds, *_ in found for kind in kinds}, key=lambda kind: _RANK.get(kind, len(_RANK)))
    return _say(kinds, any(known for _, known, _ in found), [line for *_, said in found for line in said])


def _of_dialog(dialog, cwd: str | None) -> dict:
    """A prompt of Claude without a record."""
    title, shown = dialog.title, [line for line in (dialog.body or dialog.head) if line.strip()]
    if dialog.card or title.startswith("Bash command"):
        return _wrapped(shown, cwd) if shown else unread()
    if title.startswith("Read file"):
        path = "".join(line.strip() for line in shown)
        return of_command("Read", claude_dialog._LINES.sub("", path.removeprefix("Read(").removesuffix(")")), cwd)
    if claude_dialog._FILE_TITLE.match(title):
        return of_command("Edit", next(iter(dialog.head), ""), cwd)
    return {} if title.startswith(("Fetch", "Ready to code")) else {"unknown": True}


def _worst(found: list[dict]) -> dict:
    first = next(filter(needs_word, found), None) or next((ask for ask in found if ask.get("unknown")), {})
    return {key: first[key] for key in ("danger", "about", "masked", "unknown") if key in first}


def asks_permission(conn, sid: str, screen: str) -> bool:
    """Whether a refusal has something to refuse. Its key would also stop a turn that is at work."""
    from stoner import promptwatch
    reason = (conn.execute("SELECT reason FROM session_wait WHERE session_id = ? AND cleared_at IS NULL", (sid,)).fetchone() or (None,))[0]
    state = promptwatch.screen_state(screen)
    return reason != "question" and (state in ("card", "dialog") or (reason == "permission" and state == "other"))


def of_screen(conn, sid: str, screen: str) -> dict:
    """The permission prompt that this screen shows. Empty when it shows none."""
    from stoner import tabscreen, top_web_data
    session = conn.execute("SELECT s.start_cwd, w.reason FROM agent_session s LEFT JOIN session_wait w ON w.session_id = s.session_id "
                           "AND w.cleared_at IS NULL WHERE s.session_id = ?", (sid,)).fetchone()
    cwd, reason = session or (None, None)
    if reason != "question" and tabscreen.several(screen):
        return unread()
    approval = tabscreen.codex_approval(screen)
    dialog = None if approval else claude_dialog.read(screen)
    if approval:
        exact = remote._hook_pending(conn, sid, approval["command"])  # the screen breaks long lines, and the hook left the command itself
        found = of_command("Bash", exact[1], cwd) if exact else _wrapped(approval["command"].split("\n"), cwd)
        if not exact and not needs_word(found):  # the hook knows of another command: what the screen says is not all there is
            found = next((risk for command, in conn.execute(
                "SELECT c.command FROM codex_pending_command c JOIN session_wait w USING (session_id) WHERE c.session_id = ? "
                "AND w.cleared_at IS NULL AND c.created_at >= w.since", (sid,)) if needs_word(risk := of_command("Bash", command, cwd))), found)
    elif dialog and claude_dialog.asks_permission(screen):
        rows = [row for row in remote._rows(
            conn, "session_id = ? AND kind = 'permission' AND closed_at IS NULL AND answered_at IS NULL AND state <> 'reissued' "
                  "ORDER BY created_at DESC LIMIT 20", (sid,)) if not remote._moved_on(conn, row)]
        near = [row for row in rows if claude_dialog.could_be(row, dialog)]
        # A record that is cut short may be another request, so the screen counts as well. Without any record of this prompt,
        # a risky one that is still open may be what waits there.
        found = _worst([top_web_data._request(row) for row in near] if near else
                       [_of_dialog(dialog, cwd), *filter(needs_word, map(top_web_data._request, rows))])
        if near and not any(claude_dialog.matches(row, dialog) for row in near):
            found = _worst([found, _of_dialog(dialog, cwd)])
    elif reason != "question" and (reason == "permission" or dialog or remote.dialog_shown(screen)):
        found = unread()
    else:
        return {}
    if not needs_word(found) and incident.scrub_credentials(screen) != screen:
        found = {**found, "masked": True}
    return found
