"""What the page says about a permission before it can be allowed, and whether one press is enough. One rule for every way in:
the buttons, the keys of the tab screen, the prompts of Codex and the conversation that the dashboard runs itself.

danger: the kind of risky work, from the command (actkind) or as it was recorded (remote.DANGER). masked: a part is hidden.
Both take a typed word. unknown: nobody recognized the command. The page says so, and one press allows it: that is no claim that it is safe.
A prompt that cannot be read counts as risky."""
import functools
import time
from pathlib import Path

from stoner import actkind, claude_dialog, incident, remote

WORDS = ("허용", "allow")
UNREAD = "내용 모름"


def needs_word(found: dict) -> bool:
    return bool(found.get("danger") or found.get("masked"))


def given(payload: dict) -> bool:
    return str(payload.get("confirm", "")).strip().lower() in WORDS


@functools.lru_cache(maxsize=512)
def _judged(tool: str, text: str, cwd: str | None, recorded: bool, _minute: int) -> tuple[tuple, bool]:
    """(kinds, known). recorded: a hook already looked for remote.DANGER, with more knowledge of the work folder.
    _minute: it also looks at files, such as where a link points, so nothing is kept for longer."""
    from stoner import confine
    try:
        root = confine.git_root(Path(cwd)) if cwd else None
        found = actkind.judge(tool, text, cwd, [root or cwd] if cwd else None)
        kinds = found.kinds or ([UNREAD] if found.over else [])
        if not kinds and not recorded and tool == "Bash":
            kinds = [kind for kind in remote.dangers(f"{tool}\n{text}", text) if kind != remote.SECRET]
        return tuple(kinds), found.known
    except Exception:  # it only reads text, and no text may keep a prompt from the page
        return (UNREAD,), False


def _judge(tool: str, text: str, cwd: str | None, recorded: bool) -> tuple[tuple, bool]:
    return _judged(tool, text, cwd, recorded, int(time.time() // 60))


def _say(kinds, known: bool) -> dict:
    return {"danger": " · ".join(map(remote.t, kinds))} if kinds else {} if known else {"unknown": True}


def of_command(tool: str, text: str, cwd: str | None = None) -> dict:
    return _say(*_judge(tool, text, cwd, False))


def of_row(row: dict) -> dict:
    """A request on record whose own classification found nothing."""
    return _say(*_judge(row["tool_name"] or "", remote._asked(row), row.get("cwd"), True))


def _wrapped(lines: list[str], cwd: str | None) -> dict:
    """A command as a terminal broke it into lines: a break may be one of the command, a space, or nothing."""
    found = [_judge("Bash", mark.join(lines), cwd, False) for mark in ("\n", " ", "")]
    return _say(tuple(dict.fromkeys(kind for kinds, _ in found for kind in kinds)), any(known for _, known in found))


def _of_dialog(dialog, cwd: str | None) -> dict:
    """A prompt of Claude without a record."""
    title, shown = dialog.title, [line for line in (dialog.body or dialog.head) if line.strip()]
    if dialog.card or title.startswith("Bash command"):
        return _wrapped(shown, cwd) if shown else {"danger": remote.t(UNREAD)}
    if title.startswith("Read file"):
        path = "".join(line.strip() for line in shown)
        return of_command("Read", claude_dialog._LINES.sub("", path.removeprefix("Read(").removesuffix(")")), cwd)
    if claude_dialog._FILE_TITLE.match(title):
        return of_command("Edit", next(iter(dialog.head), ""), cwd)
    return {} if title.startswith(("Fetch", "Ready to code")) else {"unknown": True}


def _worst(found: list[dict]) -> dict:
    first = next(filter(needs_word, found), None) or next((ask for ask in found if ask.get("unknown")), {})
    return {key: first[key] for key in ("danger", "masked", "unknown") if key in first}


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
        return {"danger": remote.t(UNREAD)}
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
        found = {"danger": remote.t(UNREAD)}
    else:
        return {}
    if not needs_word(found) and incident.scrub_credentials(screen) != screen:
        found = {**found, "masked": True}
    return found
