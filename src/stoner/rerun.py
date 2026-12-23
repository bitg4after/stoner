"""답 없이 만료된 실행 요청을 한 번에 다시 받기 (사용자가 자리를 비운 사이 코드가 만료됨). 규격: docs/spec/user-run-v1.md#만료된-요청-다시-받기

승인 전용 대화에 안내 글 하나: 만료된 요청 목록과 [🔁 N건 다시 받기][그만 보기]. 더 만료되면 새 글 없이 그 글을 고침 (밤에 울리지 않게).
누르거나 `/run again` 을 입력하면 파일을 다시 읽어 **새 요청**으로 등록함.

승인이 아니라 다시 묻기임:
- 만료된 코드·버튼은 그대로 무효. 새 요청은 처음과 똑같이 내용 전체·규칙 요약·새 코드로 올라가고, 높음은 2단계 확인을 거침
- 파일이 만료된 요청의 sha256 과 다르면 다시 올리지 않고 등록한 세션에 알림 (그 사이 바뀐 스크립트를 '아까 그것' 으로 여기지 않게)
- 등록 규칙(userrun.request: 허용 폴더·열린 요청 5건·다른 사람 요청을 처리 중인 세션)도 그대로
- 등록은 관리 회차가 함 (받기 흐름은 무엇을 다시 받을지만 남김)"""
import hmac
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from stoner import i18n, store
from stoner.channels import ChannelError

_EN = {
    "⌛ 답 없이 만료된 실행 요청 {n}건": "⌛ {n} run requests expired unanswered",
    "… 그 밖에 {n}건": "… and {n} more",
    "다시 받으면 파일을 새로 읽어 내용과 새 코드를 올림. 실행은 그때 따로 승인":
        "Getting them again re-reads each file and posts its content with a new code. You approve each run then",
    "버튼을 누르거나 입력:": "Press the button or type:",
    "입력:": "Type:",
    "🔁 {n}건 다시 받기": "🔁 Get {n} again", "그만 보기": "Dismiss",
    "🔁 다시 받기 ({n}건)": "🔁 Getting {n} again",
    "#{old} {name} → 새 요청 #{new}": "#{old} {name} → new request #{new}",
    "#{old} {name} — 다시 올리지 않음: {why}": "#{old} {name} — not posted again: {why}",
    "만료된 뒤 파일이 바뀜 (등록한 세션이 다시 등록해야 함)": "the file changed after it expired (the session must register it again)",
    "열린 요청이 많아 다음에 (지금 것을 처리한 뒤 다시 받기)": "too many open requests (get it again after handling these)",
    "사용자가 다시 받음 → 새 요청 #{new} (다시 등록하지 않아도 됨)": "the user asked for it again → new request #{new} (no need to register again)",
    "사용자가 다시 받으려 했지만 올리지 않음: {why}": "the user asked for it again but it was not posted: {why}",
    "🔁 다시 올리는 중…": "🔁 posting again…",
    "다시 받을 만료된 요청 없음": "no expired requests to get again",
    "⌛ 만료된 요청 안내를 닫음": "⌛ expired requests dismissed",
    "⌛ 다시 받을 만료된 요청 없음": "⌛ no expired requests left",
    "이미 처리됐거나 바뀐 버튼": "the button was already used or changed",
    "버튼이 바뀜 — 봇 토큰 유출 의심": "the button was altered — the bot token may have leaked",
    "⌛ 만료된 요청 {n}건 — 다시 받기: `/run again`": "⌛ {n} expired requests — get them again: `/run again`",
}
t = i18n.translator(_EN)

WINDOW = 86400.0            # 이보다 오래전에 만료된 것은 안 보여 줌
RETRY_SEC = 60.0            # 안내 글을 못 올렸으면(대화 인원·채널 오류) 이만큼 뒤에 다시
SHOWN_MAX = 8               # 안내 글에 보이는 줄 수
CARD_KEY = "run_again_post"  # 안내 글 위치 (listen 이 다시 떠도 새 글 대신 그 글을 고침). 권한과 무관한 표시용
SKIP_KIND = "run-again-skip"  # watchdog 기록 종류: 그만 보기로 했거나 파일이 바뀌어 다시 안 올리는 요청


@dataclass
class Card:
    id: str
    nonce: str = field(repr=False)
    thread_ref: str
    external_id: str
    ids: tuple[str, ...]
    shown: str = field(repr=False)


_card: Card | None = None
_wanted: list[str] = []     # 사용자가 다시 받겠다고 한 요청 (다음 관리 회차에 등록)
_repost = False
_held_until = 0.0


def _lock():
    from stoner import userrun
    return userrun._lock


def reset() -> None:
    global _card, _repost, _held_until
    with _lock():
        _card, _repost, _held_until = None, False, 0.0
        _wanted.clear()


def expired(conn, now: float) -> list[dict]:
    """다시 받을 수 있는 만료 요청 (오래된 순). 같은 파일로 더 나중에 등록한 요청이 있으면 뺌 (이미 처리됐거나 다시 올라감)."""
    from stoner import userrun
    return userrun._rows(
        conn, "state = 'expired' AND finished_at > ? "
        "AND NOT EXISTS (SELECT 1 FROM user_run n WHERE n.path = user_run.path AND n.rowid > user_run.rowid) "
        "AND NOT EXISTS (SELECT 1 FROM watchdog w WHERE w.kind = ? AND w.ref = user_run.id) ORDER BY created_at",
        (now - WINDOW, SKIP_KIND))


def _skip(conn, ids, now: float) -> None:
    conn.executemany("INSERT OR REPLACE INTO watchdog (kind, ref, since, attempts) VALUES (?, ?, ?, 0)",
                     [(SKIP_KIND, i, now) for i in ids])


def _name(row: dict) -> str:
    from stoner import userrun
    return userrun._plain(Path(row["path"]).name)


def _text(rows: list[dict], button: bool) -> str:
    from stoner import userrun
    lines = [t("⌛ 답 없이 만료된 실행 요청 {n}건", n=len(rows))]
    lines += [f"· {userrun._clock(r['created_at'])} `{_name(r)}`" for r in rows[-SHOWN_MAX:]]
    if len(rows) > SHOWN_MAX:
        lines.append(t("… 그 밖에 {n}건", n=len(rows) - SHOWN_MAX))
    return "\n".join([*lines, "", t("다시 받으면 파일을 새로 읽어 내용과 새 코드를 올림. 실행은 그때 따로 승인"),
                      t("버튼을 누르거나 입력:") if button else t("입력:"), userrun.copyable("/run again")])


def repost() -> None:
    """안내 글을 대화 맨 아래에 다시 (사용자가 /run 으로 목록을 볼 때)."""
    global _repost
    with _lock():
        _repost = True


def line(conn, now: float) -> str | None:
    """/run 목록 끝에 붙일 줄."""
    n = len(expired(conn, now))
    return t("⌛ 만료된 요청 {n}건 — 다시 받기: `/run again`", n=n) if n else None


# ---------- 채널 입력 (userrun.channel_command·_press 가 사용자·대화 검증을 마친 뒤 부름) ----------

def again(conn, now: float):
    from stoner import userrun
    ids = [r["id"] for r in expired(conn, now)]
    if not ids:
        return userrun.Hit(t("다시 받을 만료된 요청 없음"))
    with _lock():
        _wanted[:] = ids
    return userrun.Hit(t("🔁 다시 올리는 중…"))


def press(conn, m, cfg, ref: str, nonce: str, act: str, now: float, tap, data: str = ""):
    global _card
    from stoner import userrun
    with _lock():
        card = _card
        if (card is None or card.id != ref or not hmac.compare_digest(card.nonce, nonce) or not m.reply_to_ext
                or m.reply_to_ext != card.external_id or cfg.chat != card.thread_ref or act not in ("y", "n")):
            return tap(t("이미 처리됐거나 바뀐 버튼"), m)
        if not userrun.markup_ok(m, card.shown, data):
            return tap(t("버튼이 바뀜 — 봇 토큰 유출 의심"), m)
        _card = None  # 1회용
        if act == "y":
            _wanted[:] = card.ids
    store.set_setting(conn, CARD_KEY, "")
    if act == "n":
        _skip(conn, card.ids, now)
        return userrun.Hit(None, callback=t("⌛ 만료된 요청 안내를 닫음"), edit=t("⌛ 만료된 요청 안내를 닫음"))
    return userrun.Hit(None, callback=t("🔁 다시 올리는 중…"), edit=t("🔁 다시 받기 ({n}건)", n=len(card.ids)))


# ---------- 관리 회차 (ingress.run_flush, userrun.flush 앞) ----------

def _register(conn, ch, cfg, now: float, log) -> None:
    """다시 받겠다고 한 요청을 새 요청으로 등록. 결과를 승인 대화와 등록한 세션에 알림."""
    from stoner import userrun
    with _lock():
        ids, _wanted[:] = list(_wanted), []
    if not ids:
        return
    rows = [r for r in expired(conn, now) if r["id"] in ids]
    lines = []
    for r in rows:
        marks = ",".join("?" * len(userrun.OPEN))
        if conn.execute(f"SELECT COUNT(*) FROM user_run WHERE state IN ({marks}) AND expires_at > ?",
                        (*userrun.OPEN, now)).fetchone()[0] >= userrun.MAX_PENDING:
            lines.append(t("#{old} {name} — 다시 올리지 않음: {why}", old=r["id"], name=_name(r),
                           why=t("열린 요청이 많아 다음에 (지금 것을 처리한 뒤 다시 받기)")))
            continue
        why = new = None
        try:
            if userrun.inspect(cfg, r["path"])[2] != r["sha256"]:
                why = t("만료된 뒤 파일이 바뀜 (등록한 세션이 다시 등록해야 함)")
            else:
                with conn:
                    new = userrun.request(conn, r["path"], r["summary"], r["requester"], now,
                                          tell_output=bool(r["tell_output"]), profile=r["run_env"])
        except ValueError as e:
            why = str(e)
        with conn:
            if why:
                _skip(conn, [r["id"]], now)
                userrun._tell(conn, r["requester"], r["id"], t("사용자가 다시 받으려 했지만 올리지 않음: {why}", why=why), now, wake=True)
            else:
                userrun._tell(conn, r["requester"], r["id"],
                              t("사용자가 다시 받음 → 새 요청 #{new} (다시 등록하지 않아도 됨)", new=new), now)
        lines.append(t("#{old} {name} — 다시 올리지 않음: {why}", old=r["id"], name=_name(r), why=why) if why
                     else t("#{old} {name} → 새 요청 #{new}", old=r["id"], name=_name(r), new=new))
        log(f"run #{r['id']} again → {new or why}")
    try:
        ch.reply(cfg.chat, "\n".join([t("🔁 다시 받기 ({n}건)", n=len(rows)), *lines]) if rows
                 else t("다시 받을 만료된 요청 없음"), None)
    except ChannelError as e:
        log(f"run again: {e}")


def _place(conn, chat: str) -> str | None:
    """전에 올린 안내 글의 external_id (이 대화의 것만)."""
    saved = store.get_setting(conn, CARD_KEY, "")
    return saved if saved.rpartition(":")[0] == chat else None


def flush(conn, ch, now: float, log) -> None:
    """한 회차: 다시 등록 → 안내 글을 지금 목록에 맞춤 (바뀐 때만)."""
    global _card, _repost, _held_until
    from stoner import userrun
    cfg, _ = userrun.load(conn, ch.name)
    if cfg is None:
        with _lock():
            _card = None
            _wanted.clear()
        return
    _register(conn, ch, cfg, now, log)
    rows = expired(conn, now)
    ids = tuple(r["id"] for r in rows)
    with _lock():
        card, fresh = _card, _repost
        _repost = False
        if card and card.ids == ids and not fresh or now < _held_until and not fresh:
            return
        _held_until = now + RETRY_SEC  # 아래에서 끝까지 가면 풀림
    old = card.external_id if card else _place(conn, cfg.chat)
    edit = getattr(ch, "edit_message", None)
    if not rows:
        if old and edit:
            _try(lambda: edit(cfg.chat, old, t("⌛ 다시 받을 만료된 요청 없음")), log)
        _save(conn, None, "")
        _held_until = 0.0
        return
    if userrun.crowd(ch, cfg.chat):  # 다른 사람이 있는 대화에는 파일 이름을 올리지 않음
        return
    send = getattr(ch, "send_buttons", None)
    use_buttons = bool(send) and userrun.buttons_on(conn)
    card_id, nonce = secrets.token_hex(3), userrun.new_nonce()
    base = f"{userrun.BUTTON}:e:{card_id}:{nonce}"
    buttons = [[(t("🔁 {n}건 다시 받기", n=len(rows)), f"{base}:y"), (t("그만 보기"), f"{base}:n")]] if use_buttons else None
    text = _text(rows, use_buttons)
    if old and edit and not fresh:
        done = _try(lambda: edit(cfg.chat, old, text, buttons) if buttons else edit(cfg.chat, old, text), log)
        ext = old if done else None
    else:
        ext = None
    if ext is None:
        if old and edit:
            _try(lambda: edit(cfg.chat, old, t("⌛ 답 없이 만료된 실행 요청 {n}건", n=len(rows)) + " ↓"), log)
        ext = userrun.post_code(ch, cfg.chat, text, buttons)
    if ext:
        _save(conn, Card(card_id, nonce, cfg.chat, ext, ids, userrun.markup_of(buttons)), ext)
        _held_until = 0.0
        log(f"run again: {len(rows)}건 안내")


def _save(conn, card: Card | None, ext: str) -> None:
    global _card
    with _lock():
        _card = card
    if store.get_setting(conn, CARD_KEY, "") != ext:
        with conn:
            store.set_setting(conn, CARD_KEY, ext)


def _try(call, log) -> bool:
    try:
        call()
        return True
    except ChannelError as e:
        log(f"run again: {e}")
        return False
