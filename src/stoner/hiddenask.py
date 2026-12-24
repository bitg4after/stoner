"""가린 곳이 있는 위험 명령을 채널에서 허용할 때 한 번 더 확인: [허용] → "가린 곳이 있습니다. 그래도 허용할까요?" [취소][그래도 허용].

밖에서는 채널이 유일한 길이라 막지 않고(사용자 결정 2026-12-24), 다 보지 못한 명령을 무심코 한 번 눌러 허용하지 않게만 함.
- 두 번째 버튼은 그 요청·그 대화·처음 누른 사람에게만, WINDOW 초 동안 한 번만 통함. 원격 승인 세션이 끝났으면 안 통함.
- 근거(일회용 값)는 listen 메모리에만 (approval_session 과 같은 이유: DB 는 작업 세션도 쓸 수 있음). listen 이 다시 뜨면 [허용]부터 다시.
- 처음 누른 뒤 기록된 명령이 달라졌으면 거절. 화면 확인·키 입력은 remote._answer 그대로."""
import hashlib
import hmac
import json
import secrets
import threading
from dataclasses import dataclass

from stoner import i18n

_EN = {
    "아래 글에서 한 번 더 확인": "Confirm once more in the message below",
    "⚠️ {name}: 가린 곳이 {n}군데 있습니다. 그래도 허용할까요?": "⚠️ {name}: {n} part(s) are hidden. Allow it anyway?",
    "가린 곳 안에서도 명령이 실행될 수 있습니다.": "A command may also run inside a hidden part.",
    "명령은 위 글에 있습니다. {sec}초 안에 한 번만 누를 수 있습니다.": "The command is in the message above. This works once, within {sec} seconds.",
    "그래도 허용": "Allow anyway",
    "취소": "Cancel",
    "취소함. 아직 허용하지도 거부하지도 않았습니다. 위 글의 버튼으로 다시 답할 수 있습니다.":
        "Cancelled. Nothing was allowed or denied yet. You can still answer with the buttons above.",
    "확인 시간이 지났거나 이미 쓴 버튼입니다. 위 글의 [허용]부터 다시 눌러 주세요.":
        "This confirmation expired or was already used. Start again with Allow in the message above.",
    "원격 승인 세션이 끝나 허용하지 않았습니다. 이 대화에 말을 보낸 뒤 /pending 을 보내 주세요.":
        "Not allowed: the remote approval session has ended. Send any message here, then /pending.",
}
t = i18n.translator(_EN)

PREFIX = "rh"
WINDOW = 60.0
MAX_OPEN = 100
MAX_POSTED = 1000


@dataclass(frozen=True)
class _Ask:
    nonce: str
    author: str
    thread: str
    until: float
    digest: str


_lock = threading.Lock()
_open: dict[str, _Ask] = {}      # token → 마지막 확인 하나
_posted: dict[str, tuple] = {}   # 버튼과 함께 보낸 token → (그때의 요청, 위험 작업인지, 채널) (다음에 DB 의 행이 바뀌었는지 봄)
_settled: dict[str, str] = {}    # 두 번째 버튼으로 끝난 token → 결과. 첫 글의 버튼을 내릴 차례 (remote.flush)


def is_button(data: str) -> bool:
    return data.partition(":")[0] == PREFIX


def _digest(row: dict) -> str:
    return hashlib.sha256(json.dumps([row.get(k) for k in ("session_id", "kind", "tool_name", "summary", "full_summary", "truncated", "command", "options",
                                                     "cwd", "wait_key", "mode")]
                                     ).encode()).hexdigest()


@dataclass(frozen=True)
class Seen:
    same: bool      # 지금 기록이 보낸 글의 요청과 같음
    risky: bool     # 원격 승인 세션이라서 버튼을 붙인 위험 작업
    channel: str


def posted(row: dict, channel: str) -> None:
    """버튼 글을 보낼 때의 요청을 기억. 사용자가 본 것은 이 글이라, 허용할 때 기록이 이와 같아야 함."""
    with _lock:
        while len(_posted) >= MAX_POSTED:
            del _posted[next(iter(_posted))]
        _posted[row["token"]] = (_digest(row), bool(row.get("waived")), channel)


def seen(row: dict) -> Seen | None:
    """그 token 으로 보낸 글. listen 이 다시 떴으면 모름(None)."""
    with _lock:
        held = _posted.get(row["token"])
    return Seen(hmac.compare_digest(held[0], _digest(row)), *held[1:]) if held else None


def ask(conn, row: dict, thread_ref: str, author: str, now: float) -> tuple[str, str, list]:
    """첫 [허용] 누름 → (짧은 글, 새로 보낼 확인 글, 버튼). 다시 누르면 앞의 확인은 못 씀."""
    from stoner import remote
    nonce = secrets.token_hex(8)
    with _lock:
        for token in [k for k, a in _open.items() if a.until <= now] + (list(_open)[:1] if len(_open) >= MAX_OPEN else []):
            _open.pop(token, None)
        _open[row["token"]] = _Ask(nonce, author, thread_ref, now + WINDOW, _digest(row))
    hidden = remote.hidden(row)
    lines = [t("⚠️ {name}: 가린 곳이 {n}군데 있습니다. 그래도 허용할까요?", name=remote._name(conn, row["session_id"]), n=hidden.hidden)]
    if hidden.unsure:
        lines.append(t("가린 곳 안에서도 명령이 실행될 수 있습니다."))
    lines += ["", t("명령은 위 글에 있습니다. {sec}초 안에 한 번만 누를 수 있습니다.", sec=int(WINDOW))]
    # [취소]가 앞: 첫 글의 [허용] 자리를 이어 눌러도 허용되지 않게
    return (t("아래 글에서 한 번 더 확인"), "\n".join(lines),
            [[(t("취소"), f"{PREFIX}:{row['token']}:n:{nonce}"), (t("그래도 허용"), f"{PREFIX}:{row['token']}:y:{nonce}")]])


def answer(conn, channel: str, thread_ref: str, data: str, author: str, now: float) -> tuple[str, str | None]:
    """두 번째 버튼 누름 → (짧은 글, 확인 글을 바꿀 본문. None 이면 버튼이 남음)."""
    from stoner import remote
    late = t("확인 시간이 지났거나 이미 쓴 버튼입니다. 위 글의 [허용]부터 다시 눌러 주세요.")
    parts = data.split(":")
    if len(parts) != 4 or parts[2] not in ("y", "n"):
        return late, late
    _, token, choice, nonce = parts
    with _lock:
        held = _open.get(token)
        if not held or not hmac.compare_digest(held.nonce, nonce) or held.until <= now:
            return late, late
        if held.author != author or held.thread != thread_ref:  # 남이 눌러도 원래 사용자의 확인은 그대로
            return remote.t("다른 대화의 버튼"), None
        del _open[token]
    if choice == "n":
        text = t("취소함. 아직 허용하지도 거부하지도 않았습니다. 위 글의 버튼으로 다시 답할 수 있습니다.")
        return text, text
    row = next(iter(remote._rows(conn, "token = ?", (token,))), None)
    if not row or row["state"] != "sent" or row["thread_ref"] != thread_ref or _digest(row) != held.digest:
        return remote.t("이미 처리됐거나 만료됨"), late
    if why := remote.refused(row, "y", now):
        return why, why
    text, _ = remote._answer(conn, row, "y", now)
    if conn.execute("SELECT state FROM remote_ask WHERE token = ?", (token,)).fetchone()[0] != "sent":
        with _lock:
            _settled[token] = text
    return text, text


def settled() -> dict[str, str]:
    with _lock:
        done = dict(_settled)
        _settled.clear()
    return done


def reset() -> None:
    with _lock:
        _open.clear()
        _posted.clear()
        _settled.clear()
