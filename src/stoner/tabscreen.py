"""웹(stoner top)에서 세션 탭 화면을 그대로 보고 키를 넣음 — 기록(remote_ask)이 없거나 여러 개인 확인창
(Codex·MCP·여러 보기 질문 등)도 답할 수 있게.

위험하거나 가린 곳이 있는 요청을 허용할 수 있는 키는 허용 단추와 같이 '허용' 을 입력해야 넣음 (allows): 화면을 더 보려고 연 곳이
한 번에 허용하는 옆길이 되지 않게. 오입력도 막음 — 보여 준 화면의 해시를 받아 두고, 키를 넣기 직전 화면을 다시 읽어 해시가 정확히 같을 때만 넣음
(그 사이 창이 바뀌었으면 넣지 않고 새 화면을 돌려줌). 화면 글자에 섞인 비밀값 모양은 보여 줄 때만 가림 (해시는 원문).
"""
import hashlib
import re

from stoner import adapters, i18n, incident, top_risk

_EN = {
    "세션 터미널을 모름": "The session's terminal is unknown",
    "방금 키를 넣음 — 잠시 뒤 화면을 다시 확인하고 누르세요": "A key was just sent — check the screen again in a moment",
    "화면이 바뀜 — 새 화면을 확인하고 다시 누르세요": "The screen changed — check the new screen and press again",
    "키 입력 실패": "Key input failed",
    "보냄: {key}": "Sent: {key}",
    "'허용' 을 입력해야 함": "Type 'allow' first",
}
t = i18n.translator(_EN)

LINES = 40
# 웹에서 누를 수 있는 키 → (cmux send-key, herdr send-keys, Orca 로 보낼 바이트). 글자 키(숫자·y·n)는 그대로 보냄.
# 확인창 답에 필요한 키만 (자유 글·Esc·Tab 없음): 쓰기 웹 토큰을 같은 계정 작업 세션이 읽어 키를 넣을 수 있어 범위를 좁힘
KEYS = {
    "enter": ("enter", "enter", "\r"),
    "up": ("up", "up", "\x1b[A"),
    "down": ("down", "down", "\x1b[B"),
}
CHARS = re.compile(r"[1-9yn]")
_FRAME = re.compile(r"[╰└][─━]{2,}[╯┘]?$")
_KEYS_LINE = re.compile(r"(?:(?:tab to amend|enter to confirm|ctrl\+\w(?: \w)? to [^·]+|[~/][^·]*) · )*esc to cancel", re.I)
_OPTION = re.compile(r"^\s*[│┃|]?\s*([❯›>]\s*)?([1-9])[.)]\s+(.+?)\s*[│┃|]?\s*$")


def fingerprint(screen: str) -> str:
    """화면 해시. 줄 끝 공백·끝 빈 줄만 무시 (터미널 읽기마다 달라질 수 있는 부분). 나머지는 정확히 같아야 같은 화면."""
    norm = "\n".join(line.rstrip() for line in screen.splitlines()).rstrip("\n")
    return hashlib.sha256(norm.encode()).hexdigest()


def _capture(conn, sid: str) -> tuple[adapters.Term | None, str]:
    from stoner import remote
    term = remote._surface(conn, sid)
    return term, (remote._screen(term, LINES) if term else "")


def view(conn, sid: str) -> dict:
    """{'screen': 가린 화면, 'hash': 원문 해시, 'terminal': 종류} 또는 {'error': ...}."""
    term, screen = _capture(conn, sid)
    if not term:
        return {"error": "noTerminal", "message": t("세션 터미널을 모름")}
    return {"screen": incident.scrub_credentials(screen), "hash": fingerprint(screen), "terminal": term.kind, **_shown(conn, sid, screen)}


def codex_approval(screen: str) -> dict | None:
    """Presentation only, for an active Codex command prompt. Never a grant or a remote answer.

    Keep the terminal's line breaks in both the command and the prefix. The standard
    parser intentionally rejects wrapped options for remote approval. Here only a
    complete, known second option may wrap. The original screen fingerprint still
    gates every key.
    """
    from stoner import remote

    # Ambiguous display direction and terminal control sequences require the original view.
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", screen):
        return None
    lines = [remote._BOX_EDGE.sub("", s).rstrip() for s in screen.splitlines()]
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines or lines[-1].strip() != "Press enter to confirm or esc to cancel":
        return None
    heads = [i for i, line in enumerate(lines) if line.strip() == remote.CODEX_RUN_HEAD]
    if len(heads) != 1:
        return None
    start = heads[0]
    options = [(i, m[3]) for i, line in enumerate(lines) if i > start and (m := remote._CODEX_OPTION.match(line.strip()))]
    if len(options) not in (2, 3):
        return None
    (first, once), (last, deny) = options[0], options[-1]
    if once not in (name + " (y)" for name in remote.CODEX_ONCE) or deny not in (name + " (esc)" for name in remote.CODEX_NO):
        return None
    body = lines[start + 1:first]
    markers = [i for i, line in enumerate(body) if line.lstrip().startswith("$ ")]
    if len(markers) != 1 or any(line.strip().startswith(remote.CODEX_FOOTER) for line in body):
        return None
    reason = "\n".join(s.strip() for s in body[:markers[0]]).strip()
    if reason and not reason.startswith("Reason:"):
        return None
    result = {"reason": reason.removeprefix("Reason:").strip(), "deny": str(len(options))}
    if len(options) == 3:
        second, label = options[1]
        tails = lines[second + 1:last]
        if second != first + 1 or any(not line.startswith(" ") or not line.strip() for line in tails):
            return None
        # Do not infer the missing half of a clipped option or collapse whitespace inside a quoted prefix.
        choice = "\n".join([label, *tails])
        lead, _, quoted = choice.partition("`")
        if " ".join(lead.split()) != "Yes, and don't ask again for commands that start with":
            return None
        match = re.fullmatch(r"([^`]+)` \(p\)", quoted)
        if not match or not match[1].strip() or "…" in match[1] or remote._forged_lines(match[1]):
            return None
        result["prefix"] = match[1]
        lines[second:last] = [" ".join(s.strip() for s in lines[second:last])]
    dialog = remote.codex_dialog("\n".join(lines))
    if not dialog or "…" in dialog["command"] or remote._forged_lines(dialog["command"]):
        return None
    return {**result, "command": dialog["command"]}


def valid_key(key: str) -> bool:
    return key in KEYS or bool(CHARS.fullmatch(key))


def _asks(lines: list[str]) -> list[int]:
    """The question lines that have a first option below them, before the next question."""
    from stoner import remote
    marks = [i for i, line in enumerate(lines) if any(mark in line for mark in remote.DIALOG_MARKS)]
    return [i for i, end in zip(marks, [*marks[1:], len(lines)]) if any((m := _OPTION.match(line)) and m[2] == "1" for line in lines[i + 1:end])]


def several(screen: str) -> bool:
    """More than one prompt on the screen. A worker can write below the real one, so nobody can say which one takes the key."""
    from stoner import remote
    return len(_asks(screen.splitlines())) > 1 or sum(remote.CODEX_RUN_HEAD in line for line in screen.splitlines()) > 1


def options(screen: str) -> dict[str, tuple[str, bool]]:
    """The options of the prompt, {digit: (label, marked)}. Empty unless the screen ends with exactly one prompt of a known shape:
    a question, options from 1 upwards in one column, then only the frame and the line of its keys. Anything else there, such as
    a line that looks like an option, can come from the command or be written by the worker, and then no label is believed."""
    lines = [line.rstrip() for line in screen.splitlines()]
    if approval := codex_approval(screen):
        found = [m for m in map(_OPTION.match, lines) if m][-int(approval["deny"]):]
        labels = ["Yes"] * (len(found) - 1) + ["No"]
        return {str(n): (label, bool(m[1])) for n, (m, label) in enumerate(zip(found, labels), 1)}
    asks = _asks(lines)
    if len(asks) != 1:
        return {}
    found, column, ended, framed, rest = [], None, False, False, []
    for line in lines[asks[0] + 1:]:
        text, m = line.strip().strip("│┃").strip(), _OPTION.match(line)
        if m:
            if ended or m[2] != str(len(found) + 1) or column not in (None, m.start(2)):
                return {}
            column = m.start(2)
            found.append((m[3], bool(m[1])))
        elif not text or _FRAME.match(text):
            ended, framed = bool(found), framed or bool(found and text)
        elif ended:
            rest.append(text)
        elif found and line.index(text) <= column:
            return {}  # not the rest of a long label: that is set further in
    labels = [label for label, _ in found]
    refused = [bool(re.match(r"No\b", label)) for label in labels]
    if len(found) < 2 or not labels[0].startswith("Yes") or refused != sorted(refused) or sum(marked for _, marked in found) != 1:
        return {}
    if not (_KEYS_LINE.fullmatch(" ".join(rest)) if rest else framed):
        return {}
    return {str(n): option for n, option in enumerate(found, 1)}


def _label(screen: str, key: str) -> str:
    """The option that the key picks: a digit, or Enter on the marked one. Empty when that is not certain."""
    found = options(screen)
    return next((label for label, marked in found.values() if marked), "") if key == "enter" else found.get(key, ("",))[0]


def allows(screen: str, key: str) -> bool:
    """Whether the key may allow what the screen asks. Only what surely does not is no."""
    return key not in ("up", "down", "n") and not re.match(r"No\b", _label(screen, key))


def _shown(conn, sid: str, screen: str) -> dict:
    """What the page needs to know about this screen: its risk, and the keys that surely refuse."""
    return {**top_risk.of_screen(conn, sid, screen), "refuses": [key for key in options(screen) if not allows(screen, key)]}


def _answers(conn, held: list[dict], screen: str, key: str) -> tuple[dict | None, str | None]:
    """The recorded request that this screen shows, and what the key says to it. Nothing unless both are certain."""
    from stoner import remote
    said = re.match(r"(Yes|No)\b", _label(screen, key))
    rows = [row for row in held if row.get("mode") not in (remote.HOOK, "away") and remote._is_open(conn, row, screen)] if said else []
    return (rows[0], "y" if said[1] == "Yes" else "n") if len(rows) == 1 else (None, None)


def _deliver(term: adapters.Term, key: str) -> bool:
    from stoner import remote
    if key in KEYS:
        cmux_key, herdr_key, raw = KEYS[key]
        if term.kind == "herdr":
            return remote._herdr("pane", "send-keys", term.id, herdr_key)
        if term.kind == "orca":
            return remote._orca(term, raw)
        return remote._cmux("send-key", "--force", "--surface", term.id, cmux_key)
    if term.kind == "herdr":
        return remote._herdr("pane", "send-text", term.id, key)
    if term.kind == "orca":
        return remote._orca(term, key, enter=False)
    return remote._cmux("send", "--force", "--surface", term.id, key)


def press(conn, sid: str, expected: str, key: str, confirmed: bool = False) -> dict:
    """화면 해시가 expected 와 같을 때만 키를 넣음. 결과: {'result': 글, 'sent': bool, ...새 화면(view)}.
    다르면 sent=False·error=screenChanged 와 새 화면. 확인창에 답한 키면 decision(y·n), 기록이 있는 요청이면 그 답으로 적고 row.
    confirmed: '허용' 을 입력함. 화면의 창이 위험하면 이것 없이 허용할 수 있는 키를 넣지 않음 (top_risk.of_screen). 같은 창에 채널 버튼이나 자동 거부의 키가 함께 들어가지 않게 차례를 잡음."""
    from stoner import remote
    held = remote.claim_screen(conn, sid)
    if held is None:
        return {"sent": False, "error": "answering", "result": t("방금 키를 넣음 — 잠시 뒤 화면을 다시 확인하고 누르세요")}
    result = {}
    try:
        result = _press(conn, sid, expected, key, held, confirmed)
        return result
    finally:
        remote.release_screen(conn, held, linger=bool(result.get("sent")) and key not in ("up", "down"))  # an arrow closes no prompt


def _press(conn, sid: str, expected: str, key: str, held: list[dict], confirmed: bool) -> dict:
    from stoner import remote
    term, screen = _capture(conn, sid)
    if not term:
        return {"sent": False, "error": "noTerminal", "result": t("세션 터미널을 모름")}
    if fingerprint(screen) != expected:
        return {"sent": False, "error": "screenChanged", "result": t("화면이 바뀜 — 새 화면을 확인하고 다시 누르세요"),
                "screen": incident.scrub_credentials(screen), "hash": fingerprint(screen), "terminal": term.kind,
                **_shown(conn, sid, screen)}
    if not confirmed and allows(screen, key) and top_risk.needs_word(top_risk.of_screen(conn, sid, screen)):
        return {"sent": False, "error": "confirmDanger", "result": t("'허용' 을 입력해야 함")}
    approval = codex_approval(screen)
    row, decision = _answers(conn, held, screen, key)
    if not all(remote._still_mine(conn, r) for r in held) or not _deliver(term, key):
        return {"sent": False, "error": "keyFailed", "result": t("키 입력 실패")}
    # 이어지는 진행 표시용. 뜻이 분명한 키만 (enter 는 고른 줄에 따라 다름)
    if approval:
        decision = {"y": "y", "1": "y", "2": "y", approval["deny"]: "n"}.get(key)
    if row and remote.keyed(conn, row, decision):
        return {"sent": True, "result": remote.t("✅ 허용함") if decision == "y" else remote.t("🚫 거부함"), "decision": decision, "row": row}
    return {"sent": True, "result": t("보냄: {key}", key=key), **({"decision": decision} if approval and decision else {})}
