"""웹(stoner top)에서 세션 탭 화면을 그대로 보고 키를 넣음 — 기록(remote_ask)이 없거나 여러 개인 확인창
(Codex·MCP·여러 보기 질문 등)도 답할 수 있게.

웹은 이 컴퓨터 앞 사용자가 직접 누르는 화면이라 터미널을 잡은 것과 같게 봄: 위험 작업이라고 다시 묻지 않음.
대신 오입력만 막음 — 보여 준 화면의 해시를 받아 두고, 키를 넣기 직전 화면을 다시 읽어 해시가 정확히 같을 때만 넣음
(그 사이 창이 바뀌었으면 넣지 않고 새 화면을 돌려줌). 화면 글자에 섞인 비밀값 모양은 보여 줄 때만 가림 (해시는 원문).
"""
import hashlib
import re

from stoner import adapters, i18n, incident

_EN = {
    "세션 터미널을 모름": "The session's terminal is unknown",
    "방금 다른 곳에서 키를 넣음 — 잠시 뒤 화면을 다시 확인하고 누르세요": "A key was just sent from elsewhere — check the screen again in a moment",
    "화면이 바뀜 — 새 화면을 확인하고 다시 누르세요": "The screen changed — check the new screen and press again",
    "키 입력 실패": "Key input failed",
    "보냄: {key}": "Sent: {key}",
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
    return {"screen": incident.scrub_credentials(screen), "hash": fingerprint(screen), "terminal": term.kind}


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


def press(conn, sid: str, expected: str, key: str) -> dict:
    """화면 해시가 expected 와 같을 때만 키를 넣음. 결과: {'result': 글, 'sent': bool, ...새 화면(view)}.
    다르면 sent=False·error=screenChanged 와 새 화면. Codex 명령 확인창에 답한 키면 decision(y·n). 같은 창에 채널 버튼이나 자동 거부의 키가 함께 들어가지 않게 차례를 잡음."""
    import os
    from stoner import remote
    tag = f"screen-{os.getpid()}"
    held = remote.claim_screen(conn, sid, tag)
    if held is None:
        return {"sent": False, "error": "answering", "result": t("방금 다른 곳에서 키를 넣음 — 잠시 뒤 화면을 다시 확인하고 누르세요")}
    result = {}
    try:
        result = _press(conn, sid, expected, key, lambda: all(remote._still_mine(conn, row) for row in held))
        return result
    finally:
        remote.release_screen(conn, held, tag if result.get("sent") and key not in ("up", "down") else "")  # an arrow closes no prompt


def _press(conn, sid: str, expected: str, key: str, mine) -> dict:
    term, screen = _capture(conn, sid)
    if not term:
        return {"sent": False, "error": "noTerminal", "result": t("세션 터미널을 모름")}
    if fingerprint(screen) != expected:
        return {"sent": False, "error": "screenChanged", "result": t("화면이 바뀜 — 새 화면을 확인하고 다시 누르세요"),
                "screen": incident.scrub_credentials(screen), "hash": fingerprint(screen), "terminal": term.kind}
    approval = codex_approval(screen)
    if not mine() or not _deliver(term, key):
        return {"sent": False, "error": "keyFailed", "result": t("키 입력 실패")}
    # 이어지는 진행 표시용. 뜻이 분명한 키만 (enter 는 고른 줄에 따라 다름)
    decision = approval and {"y": "y", "1": "y", "2": "y", approval["deny"]: "n"}.get(key)
    return {"sent": True, "result": t("보냄: {key}", key=key), **({"decision": decision} if decision else {})}
