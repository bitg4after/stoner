"""웹(stoner top)에서 세션 탭 화면을 그대로 보고 키를 넣음 — 기록(remote_ask)이 없거나 여러 개인 확인창
(Codex·MCP·여러 보기 질문 등)도 답할 수 있게.

위험하거나 가린 곳이 있거나 읽을 수 없는 요청에는 거부(n)와 방향키 말고 모든 키가 '허용' 입력을 요구함 (allows): 화면을 더 보려고 연 곳이
한 번에 허용하는 옆길이 되지 않게. 보기 글('3. No')은 작업 세션이 흉내 낼 수 있어 믿지 않음. 거부는 늘 한 번에 됨. 오입력도 막음 — 보여 준 화면의 해시를 받아 두고, 키를 넣기 직전 화면을 다시 읽어 해시가 정확히 같을 때만 넣음
(그 사이 창이 바뀌었으면 넣지 않고 새 화면을 돌려줌). 화면 글자에 섞인 비밀값 모양은 보여 줄 때만 가림 (해시는 원문).
"""
import hashlib
import re
import sqlite3
import time
from contextlib import closing

from stoner import adapters, i18n, incident, top_risk

_EN = {
    "세션 터미널을 모름": "The session's terminal is unknown",
    "방금 키를 넣음 — 잠시 뒤 화면을 다시 확인하고 누르세요": "A key was just sent — check the screen again in a moment",
    "화면이 바뀜 — 새 화면을 확인하고 다시 누르세요": "The screen changed — check the new screen and press again",
    "키 입력 실패": "Key input failed",
    "보냄: {key}": "Sent: {key}",
    "거부를 보냄": "Denial sent",
    "허용을 보냄": "Permission sent",
    "답을 보냈지만 확인창이 아직 열려 있거나 화면을 읽지 못함 — 탭에서 확인하세요":
        "The answer was sent, but the prompt is still open or the screen could not be read. Check the tab",
    "'허용' 을 입력해야 함": "Type 'allow' first",
}
t = i18n.translator(_EN)

LINES = 40
# 웹에서 누를 수 있는 키 → (cmux send-key, herdr send-keys, Orca 로 보낼 바이트). 글자 키(숫자·y·n)는 그대로 보냄.
# 확인창 답에 필요한 키만 (자유 글·Tab 없음). n 은 거부: 권한 확인창이 떠 있으면 거부 단추처럼 Esc 를 넣음 (remote.refuse): 쓰기 웹 토큰을 같은 계정 작업 세션이 읽어 키를 넣을 수 있어 범위를 좁힘
KEYS = {
    "enter": ("enter", "enter", "\r"),
    "up": ("up", "up", "\x1b[A"),
    "down": ("down", "down", "\x1b[B"),
}
CHARS = re.compile(r"[1-9yn]")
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
    return {"screen": incident.scrub_credentials(screen), "hash": fingerprint(screen), "terminal": term.kind, **top_risk.of_screen(conn, sid, screen)}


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
    head = [s.strip() for s in body[:markers[0]] if s.strip()]
    where = head.pop(0) if head and head[0].startswith("Environment: ") else ""  # Codex 0.179 says where it runs
    reason = "\n".join(head)
    if reason and not reason.startswith("Reason:"):
        return None
    reason = reason.removeprefix("Reason:").strip()
    result = {"reason": "\n".join(filter(None, (where if where != "Environment: local" else "", reason))), "deny": str(len(options))}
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


def allows(key: str) -> bool:
    """Whether the key may allow something. What the options say does not count: a worker can write lines like them to its terminal."""
    return key not in ("up", "down", "n")


def _said(screen: str, key: str) -> str | None:
    """What the key says to the prompt, for the record only: y, n, or None when no single line of the screen tells."""
    if key == "n":
        return "n"
    lines = [m for m in map(_OPTION.match, screen.splitlines()) if m and (m[1] if key == "enter" else m[2] == key)]
    said = re.match(r"(Yes|No)\b", lines[0][3]) if len(lines) == 1 else None
    return {"Yes": "y", "No": "n"}[said[1]] if said else None


def _answers(conn, held: list[dict], screen: str, key: str) -> tuple[dict | None, str | None]:
    """The recorded request that this screen shows, and what the key says to it. Nothing unless both are certain."""
    from stoner import remote
    said = _said(screen, key)
    rows = [row for row in held if row.get("mode") not in (remote.HOOK, "away") and remote._is_open(conn, row, screen)] if said else []
    return (rows[0], said) if len(rows) == 1 else (None, None)


def _asked(conn, sid: str, screen: str, approval: dict | None) -> tuple[str, str | None]:
    """What a prompt without a record asks to run, for the record of the answer, and the key under which its hook left the same command.
    Without a key the text is what the terminal shows, broken into lines anywhere."""
    from stoner import claude_dialog, remote
    if approval:
        exact = remote._hook_pending(conn, sid, approval["command"])
        return (exact[1], exact[0]) if exact else (approval["command"], None)
    dialog = claude_dialog.read(screen)
    return "\n".join(dialog.body or dialog.head).strip() if dialog else "", None


_FOOT = re.compile(r"\b(?:esc|enter|return)\b.{0,12}\bto (?:cancel|confirm|submit|select|continue)\b", re.I)
CLEAR_FOR = 15.0  # for how long a screen without a prompt is believed
FOLLOW_EVERY, FOLLOW_MAX = 5.0, 7200.0


def clear(screen: str) -> bool:
    """A screen that was read and shows no prompt of any kind. What cannot be told apart is not clear."""
    from stoner import promptwatch, remote
    return promptwatch.screen_state(screen) in ("busy", "other") and not remote.question_shown(screen) and not any(
        _FOOT.search(line) or ((option := _OPTION.match(line)) and option[1]) for line in screen.splitlines())


def follow(db, event: int, sid: str) -> None:
    """After an answer to Codex, look at its screen for as long as the command runs. The answer keeps the request out of "Needs you" only while no
    prompt is there (waittab._answered_by_key): a prompt that no hook reports would stay unseen behind it. When this stops, for whatever
    reason, the request comes back by itself. Only that tab is read: the list of all tabs doubles the cost of a look (12-25, 33 tabs: 0.29 s and 0.14 s)."""
    from stoner import remote
    end, wait, at, term = time.time() + FOLLOW_MAX, 1.0, None, None
    while time.time() < end:
        time.sleep(wait)
        wait = FOLLOW_EVERY
        try:
            with closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=0.4)) as conn:
                row = conn.execute("SELECT s.pid FROM session_wait w JOIN agent_session s USING (session_id) JOIN event_log e ON e.id = ? "
                                   "WHERE w.session_id = ? AND w.cleared_at IS NULL AND w.since = json_extract(e.payload, '$.wait') "
                                   "AND w.tool_use_id = json_extract(e.payload, '$.prompt')", (event, sid)).fetchone()
                if not row:
                    return
                if not term or row != at:  # a session that goes on in another process may be in another tab
                    at, term = row, remote._surface(conn, sid)
                screen = remote._screen(term, LINES) if term else ""
                if not screen.strip():
                    continue
                seen = clear(screen)
                with conn:
                    conn.execute("UPDATE event_log SET payload = json_set(payload, '$.until', ?) WHERE id = ?", (time.time() + CLEAR_FOR if seen else 0, event))
                if not seen:
                    return
        except sqlite3.OperationalError:  # the ledger is busy: the next look tells
            continue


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
                **top_risk.of_screen(conn, sid, screen)}
    if not confirmed and allows(key) and top_risk.needs_word(top_risk.of_screen(conn, sid, screen)):
        return {"sent": False, "error": "confirmDanger", "result": t("'허용' 을 입력해야 함")}
    approval = codex_approval(screen)
    refusing = key == "n" and top_risk.asks_permission(conn, sid, screen)
    row, decision = _answers(conn, held, screen, key)
    asked, prompt = _asked(conn, sid, screen, approval)  # before the key: it closes the prompt
    told = {"asked": asked, "recorded": prompt is not None}
    if not all(remote._still_mine(conn, r) for r in held) or not (refusing or _deliver(term, key)):
        return {"sent": False, "error": "keyFailed", "result": t("키 입력 실패")}
    if refusing and (went := remote.refuse(term, screen, LINES)) != "closed":  # never "denied" while the prompt still waits
        return {"sent": False, "error": "stillOpen", "result": remote.t(remote.REFUSED[went]), "tried": "n", **told, **view(conn, sid)}
    # 이어지는 진행 표시용. 뜻이 분명한 키만 (enter 는 고른 줄에 따라 다름)
    if refusing:
        decision = "n"
    elif approval:
        decision = {"y": "y", "1": "y", "2": "y", approval["deny"]: "n"}.get(key)
    # The number of a No says as much as Deny, and what the user writes with it goes out only after the prompt has closed.
    if (approval and decision or row and decision == "n") and not refusing and remote.after_key(term, screen, LINES)[0] != "closed":  # it would leave "Needs you" while it waits
        return {"sent": False, "error": "stillOpen", "result": t("답을 보냈지만 확인창이 아직 열려 있거나 화면을 읽지 못함 — 탭에서 확인하세요"), "tried": decision, **told, **view(conn, sid)}
    if row and remote.keyed(conn, row, decision):
        return {"sent": True, "result": remote.t("✅ 허용함") if decision == "y" else remote.t("🚫 거부함"), "decision": decision, "row": row}
    if not decision or not (approval or refusing):
        return {"sent": True, "result": t("보냄: {key}", key=key)}
    if prompt and clear(_capture(conn, sid)[1]):  # another prompt may have taken its place
        told["prompt"] = prompt
    return {"sent": True, "result": t("허용을 보냄") if decision == "y" else t("거부를 보냄"), "decision": decision, **told}
