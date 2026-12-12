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
    "화면이 바뀜 — 새 화면을 확인하고 다시 누르세요": "The screen changed — check the new screen and press again",
    "키 입력 실패": "Key input failed",
    "보냄: {key}": "Sent: {key}",
}
t = i18n.translator(_EN)

LINES = 40
TEXT_MAX = 2000
# 웹에서 누를 수 있는 키 → (cmux send-key, herdr send-keys, Orca 로 보낼 바이트). 글자 키(숫자·y·n)는 그대로 보냄
KEYS = {
    "esc": ("escape", "esc", "\x1b"),
    "enter": ("enter", "enter", "\r"),
    "up": ("up", "up", "\x1b[A"),
    "down": ("down", "down", "\x1b[B"),
    "tab": ("tab", "tab", "\t"),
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


def valid_key(key: str, text: str | None) -> bool:
    if key == "text":
        return isinstance(text, str) and 0 < len(text) <= TEXT_MAX and "\x1b" not in text
    return text is None and (key in KEYS or bool(CHARS.fullmatch(key)))


def _deliver(term: adapters.Term, key: str, text: str | None) -> bool:
    from stoner import remote
    if key in KEYS:
        cmux_key, herdr_key, raw = KEYS[key]
        if term.kind == "herdr":
            return remote._herdr("pane", "send-keys", term.id, herdr_key)
        if term.kind == "orca":
            return remote._orca(term, raw)
        return remote._cmux("send-key", "--force", "--surface", term.id, cmux_key)
    body = text if key == "text" else key
    if term.kind == "herdr":
        sent = remote._herdr("pane", "send-text", term.id, body)
    elif term.kind == "orca":
        return remote._orca(term, body, enter=key == "text")
    else:
        sent = remote._cmux("send", "--force", "--surface", term.id, body)
    if sent and key == "text":  # 글은 넣고 Enter 로 보냄
        return _deliver(term, "enter", None)
    return sent


def press(conn, sid: str, expected: str, key: str, text: str | None = None) -> dict:
    """화면 해시가 expected 와 같을 때만 키를 넣음. 결과: {'result': 글, 'sent': bool, ...새 화면(view)}.
    다르면 sent=False·error=screenChanged 와 새 화면."""
    term, screen = _capture(conn, sid)
    if not term:
        return {"sent": False, "error": "noTerminal", "result": t("세션 터미널을 모름")}
    if fingerprint(screen) != expected:
        return {"sent": False, "error": "screenChanged", "result": t("화면이 바뀜 — 새 화면을 확인하고 다시 누르세요"),
                "screen": incident.scrub_credentials(screen), "hash": fingerprint(screen), "terminal": term.kind}
    if not _deliver(term, key, text):
        return {"sent": False, "error": "keyFailed", "result": t("키 입력 실패")}
    return {"sent": True, "result": t("보냄: {key}", key="text" if key == "text" else key)}
