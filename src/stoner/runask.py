"""위험 권한 확인을 사용자 승인 전용 대화(userrun 의 run_chat)로 (설계: 위험 확인 → 승인 전용 대화).

remote.py 는 위험 분류(삭제·push·권한·비밀값 등)에 걸린 권한 확인을 일반 대화에 '내용 가림·버튼 없음' 으로만 알림.
사용자 승인 원격 실행을 쓸 수 있는 상태(userrun.load)이고 승인 전용 대화에 봇과 사용자만 있으면(userrun.crowd),
그 대화에 전체 명령(비밀값 모양은 가림)과 1회용 코드를 올리고, 사용자가 그 대화에 `/run <코드>`(허용)·`/run no <코드>`(거부)를
직접 입력해야 확인 창에 키를 넣음. 일반 대화·dispatcher 에는 여전히 가린 알림만 감.

지키는 것 (userrun 과 같은 방식):
- 코드는 이 listen 프로세스 메모리(_asks)와 승인 전용 대화 글에만. DB·로그·dispatcher 글에 남기지 않음
- 코드 입력은 userrun.channel_command 의 검증(허용 사용자 → 설정 승인 → 승인 전용 대화 → 직접 입력 → 승인 사용자)을 거친 것만
- 1회용 (받으면 바로 메모리에서 지움). 만료는 remote TTL. listen 이 다시 뜨면 코드는 사라짐
- 키는 remote._answer 가 넣음: 기록 뒤 그 세션이 다음으로 넘어갔거나 화면의 확인 창이 기록한 명령과 다르면 넣지 않음
- 자리 비움(away·away-key)·내용 모름·전체를 못 보여 주는 긴 명령은 대상 아님 (지금 동작 그대로)"""
import secrets
from dataclasses import dataclass, field

from stoner import i18n
from stoner.channels import ChannelError, split_text

_EN = {
    "🔐 위험 권한 확인 · {name}": "🔐 Risky permission prompt · {name}",
    "위험 분류: {kind}": "Risk: {kind}",
    "전체 내용 (비밀값 모양은 가림):": "Full request (secret-looking values are masked):",
    "전체 내용 (이어서 {i}/{n}):": "Full request (continued {i}/{n}):",
    "위 내용을 확인한 뒤 이 대화에 입력 — 허용: `/run {code}` · 거부: `/run no {code}`":
        "After checking the request above, type here — allow: `/run {code}` · deny: `/run no {code}`",
    "만료 {at} · 화면에 그 확인 창이 그대로 있을 때만 키를 넣음":
        "expires {at} · keys are typed only while that prompt is still on screen",
    "위험 확인 코드 무효: {why}": "Risky-prompt code void: {why}",
    "만료": "expired", "처리됨": "handled", "컴퓨터에서 처리됨": "handled on the computer",
    "원격 실행이 꺼짐": "remote runs are off", "취소됨": "cancelled",
    "{name}: {result}": "{name}: {result}",
    "→ 내용·승인 코드는 승인 전용 대화로 보냄 (거기서 /run 코드로 허용·거부)":
        "→ details and an approval code were sent to the approval conversation (allow or deny there with the /run code)",
    "위험 확인 · {name} · 만료 {at}": "risky prompt · {name} · expires {at}",
}
t = i18n.translator(_EN)

ELIGIBLE_STATES = ("queued", "forwarded", "sent", "done")  # 위험 작업은 가린 알림을 보내면 바로 done (답 없음)


@dataclass
class Ask:
    token: str
    code: str = field(repr=False)
    channel: str
    thread_ref: str              # 승인 전용 대화
    expires_at: float
    external_id: str | None = None   # 코드 글


_asks: dict[str, Ask] = {}       # token → Ask (이 listen 프로세스 메모리에만)
_retired: list[tuple[Ask, str]] = []  # 채널 명령으로 닫은 것: 다음 flush 에 코드 글을 고침


def _lock():
    from stoner import userrun
    return userrun._lock


def reset() -> None:
    with _lock():
        _asks.clear()
        _retired.clear()


def codes() -> set[str]:
    with _lock():
        return {a.code for a in _asks.values()}


def offered(token: str) -> bool:
    with _lock():
        return token in _asks


def open_lines(conn) -> list[str]:
    """/run 목록에 보일 열린 위험 확인 (코드 없음)."""
    from stoner import remote, userrun
    with _lock():
        asks = list(_asks.values())
    return [t("위험 확인 · {name} · 만료 {at}", name=_session_name(conn, a.token, remote), at=userrun._clock(a.expires_at))
            for a in asks]


def _session_name(conn, token: str, remote) -> str:
    r = conn.execute("SELECT session_id FROM remote_ask WHERE token = ?", (token,)).fetchone()
    return remote._name(conn, r[0]) if r else token[:8]


def _body(row: dict) -> str | None:
    """승인 전용 대화에 보일 전체 내용. 잘렸는데 전체가 없으면 None (안 보이는 내용을 승인하지 않게)."""
    if row.get("truncated"):
        return row.get("full_summary") or None
    return row.get("summary") or None


def eligible(row: dict) -> bool:
    from stoner import remote
    return (row["kind"] == "permission" and bool(row["danger"]) and row["danger"] not in ("?", remote.DANGER_LONG,
            remote.DANGER_UNSAFE) and not row.get("mode") and not row.get("answered_at") and _body(row) is not None)


def _new_code() -> str:
    from stoner import userrun
    used = codes() | {p.code for p in userrun._pins.values()}
    while True:
        code = f"{secrets.randbelow(10 ** 6):06d}"
        if code not in used:
            return code


def offer(conn, ch, row: dict, now: float, log=lambda *_: None) -> bool:
    """대상이면 승인 전용 대화에 전체 내용과 코드를 올림. 올렸으면(또는 이미 올려 둔 것이면) True."""
    from stoner import remote, userrun
    if offered(row["token"]):
        return True
    if not eligible(row):
        return False
    cfg, _ = userrun.load(conn, ch.name)
    if cfg is None:
        return False
    try:
        if userrun.crowd(ch, cfg.chat):  # 다른 사람이 있는 대화에는 내용을 올리지 않음
            return False
    except ChannelError as e:
        log(f"risky ask {row['token']}: {e}")
        return False
    with _lock():
        ask = Ask(row["token"], _new_code(), cfg.channel, cfg.chat, row["created_at"] + remote.ttl(conn))
        _asks[ask.token] = ask  # 보내는 사이 다른 코드와 겹치지 않게 먼저 잡아 둠
    head = [t("🔐 위험 권한 확인 · {name}", name=remote._name(conn, row["session_id"]))]
    if row["tool_name"]:
        head.append(remote.t("도구: {tool}", tool=row["tool_name"]))
    head.append(t("위험 분류: {kind}", kind=remote.t(row["danger"])))
    parts = split_text(userrun.redact_output(_body(row)), userrun.PART) or [""]
    posts = ["\n".join([*head, "", t("전체 내용 (비밀값 모양은 가림):"), remote._fence(parts[0])])]
    posts += [t("전체 내용 (이어서 {i}/{n}):", i=i, n=len(parts)) + "\n" + remote._fence(p)
              for i, p in enumerate(parts[1:], 2)]
    code = "\n".join([t("위 내용을 확인한 뒤 이 대화에 입력 — 허용: `/run {code}` · 거부: `/run no {code}`", code=ask.code),
                      t("만료 {at} · 화면에 그 확인 창이 그대로 있을 때만 키를 넣음", at=userrun._clock(ask.expires_at))])
    try:
        for post in posts:
            ch.reply(ask.thread_ref, post, None)
        ext = ch.reply(ask.thread_ref, code, None)
    except ChannelError as e:
        with _lock():
            _asks.pop(ask.token, None)
        log(f"risky ask {row['token']}: {e}")
        return False
    with _lock():
        if ask.token in _asks:
            ask.external_id = ext
    log(f"risky ask {row['token']} → 승인 전용 대화")
    return True


def take(code: str) -> Ask | None:
    """코드가 맞는 열린 위험 확인을 1회용으로 꺼냄 (맞는 것이 없으면 None)."""
    import hmac
    with _lock():
        ask = next((a for a in _asks.values() if hmac.compare_digest(a.code, code)), None)
        if ask:
            del _asks[ask.token]
        return ask


def answer(conn, ch_name: str, ask: Ask, deny: bool, now: float) -> str:
    """꺼낸 코드로 확인 창에 답함. 회신할 글."""
    from stoner import remote
    rows = remote._rows(conn, "token = ?", (ask.token,))
    row = rows[0] if rows else None
    if row is None or row["state"] not in ELIGIBLE_STATES or not eligible(row) or ask.channel != ch_name:
        result = remote.t("이미 처리됐거나 만료됨")
    elif now >= ask.expires_at:
        result = remote.t("⌛ 만료")
    else:
        result, _ = remote._answer(conn, row, "n" if deny else "y", now)
    name = remote._name(conn, row["session_id"]) if row else ask.token[:8]
    text = t("{name}: {result}", name=name, result=result)
    with _lock():
        _retired.append((ask, text))  # 코드 글을 결과로 고침 (다음 flush)
    return text


def cancel_all(why: str) -> int:
    with _lock():
        asks = list(_asks.values())
        _asks.clear()
        _retired.extend((a, t("위험 확인 코드 무효: {why}", why=why)) for a in asks)
    return len(asks)


def _edit(ch, ask: Ask, text: str, log) -> None:
    edit = getattr(ch, "edit_message", None)
    if not (edit and ask.external_id):
        return
    try:
        edit(ask.thread_ref, ask.external_id, text)
    except Exception as e:  # 고치기 실패는 알림만 빠짐 (코드는 이미 메모리에서 지움)
        log(f"risky ask {ask.token} edit: {type(e).__name__}: {e}")


def flush(conn, ch, now: float, log=lambda *_: None) -> None:
    """만료·처리됨·컴퓨터에서 답함·기능 꺼짐 → 코드를 버리고 코드 글을 고침."""
    from stoner import remote, userrun
    cfg, _ = userrun.load(conn, ch.name)
    with _lock():
        asks = list(_asks.values())
    for ask in asks:
        rows = remote._rows(conn, "token = ?", (ask.token,))
        row = rows[0] if rows else None
        why = None
        if cfg is None or cfg.chat != ask.thread_ref:
            why = t("원격 실행이 꺼짐")
        elif now >= ask.expires_at:
            why = t("만료")
        elif row is None or row["state"] not in ELIGIBLE_STATES or row.get("answered_at"):
            why = t("처리됨")
        elif remote._moved_on(conn, row):
            why = t("컴퓨터에서 처리됨")
        if why:
            with _lock():
                if _asks.pop(ask.token, None) is None:
                    continue
            _edit(ch, ask, t("위험 확인 코드 무효: {why}", why=why), log)
    with _lock():
        done, _retired[:] = list(_retired), []
    for ask, text in done:
        _edit(ch, ask, text, log)
