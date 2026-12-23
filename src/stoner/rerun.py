"""답 없이 만료된 실행 요청을 한 번에 다시 받기 (사용자가 자리를 비운 사이 코드가 만료됨). 규격: docs/spec/user-run-v1.md#만료된-요청-다시-받기

승인 전용 대화에 안내 글 하나: 만료된 요청 목록과 [🔁 N건 다시 받기][그만 보기]. 더 만료되면 새 글 없이 그 글을 고침 (밤에 울리지 않게).
누르거나 `/run again` 을 입력하면 파일을 다시 읽어 **새 요청**으로 등록함.

승인이 아니라 다시 묻기임:
- 만료된 코드·버튼은 그대로 무효. 새 요청은 처음과 똑같이 내용 전체·규칙 요약·새 코드로 올라가고, 높음은 2단계 확인을 거침
- 파일이 만료된 요청의 sha256 과 다르면 다시 올리지 않고 등록한 세션에 알림 (그 사이 바뀐 스크립트를 '아까 그것' 으로 여기지 않게).
  그 밖의 이유로 못 올린 것은 목록에 남아 다시 받을 수 있음
- 등록 규칙(userrun.request: 허용 폴더·열린 요청 5건·다른 사람 요청을 처리 중인 세션)도 그대로
- 등록은 관리 회차가 함 (받기 흐름은 무엇을 다시 받을지만 남김)"""
import hmac
import secrets
import sqlite3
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
    "🔁 {n}건 다시 받기": "🔁 Get {n} again", "안내 닫기": "Close notice",
    "🔁 {n}건 다시 올리는 중 (한 건씩, 약 {sec}초)": "🔁 posting {n} again (one at a time, about {sec}s)",
    "🔁 다시 올리는 중": "🔁 posting again",
    "{name} — 파일이 바뀌거나 없어져 안 올림. 등록한 세션에 다시 등록하라고 알림":
        "{name} — not posted: the file changed or is gone. The session that registered it was told to register it again",
    "{name} — 파일이 바뀌거나 없어져 안 올림. 등록한 세션은 끝남 → dispatcher 에게 다시 등록을 부탁":
        "{name} — not posted: the file changed or is gone, and the session that registered it has ended. "
        "Ask the dispatcher to register it again",
    "{name} — 지금은 못 올림: {why}": "{name} — cannot be posted now: {why}",
    "나머지 {n}건은 대기: 한 번에 {max}건까지. 위 요청을 처리한 뒤 다시 받기":
        "{n} more are waiting: at most {max} at a time. Get them again after handling the ones above",
    "사용자가 다시 받음 → 새 요청 #{new} (다시 등록하지 않아도 됨)": "the user asked for it again → new request #{new} (no need to register again)",
    "사용자가 다시 받으려 했지만 파일이 바뀌거나 없어져 안 올림 → 필요하면 다시 등록: {path}":
        "the user asked for it again but the file changed or is gone, so it was not posted → register it again if still needed: {path}",
    "다시 받을 만료된 요청 없음": "no expired requests to get again",
    "⌛ 안내를 닫음. 다시 받으려면 입력: `/run again`": "⌛ notice closed. To get them again, type `/run again`",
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
SKIP_KIND = "run-again-skip"  # watchdog 기록 종류: 파일이 바뀌거나 없어져 다시 올릴 수 없는 요청
HIDE_KIND = "run-again-hide"  # 안내를 닫은 요청: 안내 글에는 안 나오지만 `/run again` 으로는 받을 수 있음
PACE_SEC = 15.0             # 한 건씩 올리는 간격: 한 건이 글 4~6개라 한꺼번에 올리면 채널 전송 한도에 걸리고 다른 회신도 늦어짐


@dataclass
class Card:
    id: str
    nonce: str = field(repr=False)
    thread_ref: str
    external_id: str
    ids: tuple[str, ...]
    shown: str = field(repr=False)


_card: Card | None = None
_wanted: list[str] = []     # 사용자가 다시 받겠다고 한 요청 (관리 회차가 하나씩 등록)
_notes: list[str] = []      # 안 올린 것의 이유 (다 올린 뒤 글 하나로)
_next_at = 0.0
_repost = False
_held_until = 0.0


def _lock():
    from stoner import userrun
    return userrun._lock


def reset() -> None:
    global _card, _repost, _held_until, _next_at
    with _lock():
        _card, _repost, _held_until, _next_at = None, False, 0.0, 0.0
        _wanted.clear()
        _notes.clear()


def expired(conn, now: float, hidden=False) -> list[dict]:
    """다시 받을 수 있는 만료 요청 (오래된 순). 같은 파일로 더 나중에 등록한 요청이 있으면 뺌 (이미 처리됐거나 다시 올라감).
    승인 글을 못 올려 거부된 것은 사용자가 본 적이 없으므로 '나중 요청' 으로 치지 않음. hidden: 안내를 닫은 것도."""
    from stoner import userrun
    return userrun._rows(
        conn, "state = 'expired' AND finished_at > ? "
        "AND NOT EXISTS (SELECT 1 FROM user_run n WHERE n.path = user_run.path AND n.rowid > user_run.rowid AND n.state != 'refused') "
        "AND NOT EXISTS (SELECT 1 FROM watchdog w WHERE w.ref = user_run.id AND (w.kind = ? OR w.kind = ? AND NOT ?)) "
        "ORDER BY created_at", (now - WINDOW, SKIP_KIND, HIDE_KIND, hidden))


def _mark(conn, kind: str, ids, now: float) -> None:
    conn.executemany("INSERT OR REPLACE INTO watchdog (kind, ref, since, attempts) VALUES (?, ?, ?, 0)",
                     [(kind, i, now) for i in ids])


def _name(row: dict) -> str:
    from stoner import userrun
    return userrun._plain(Path(row["path"]).name)


def _text(rows: list[dict], button: bool) -> str:
    from stoner import userrun
    lines = [t("⌛ 답 없이 만료된 실행 요청 {n}건", n=len(rows))]
    lines += [f"· {userrun._clock(r['created_at'])} `{_name(r)}` — {userrun._plain(r['summary'])[:60]}" for r in rows[-SHOWN_MAX:]]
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
    n = len(expired(conn, now, hidden=True))
    return t("⌛ 만료된 요청 {n}건 — 다시 받기: `/run again`", n=n) if n else None


# ---------- 채널 입력 (userrun.channel_command·_press 가 사용자·대화 검증을 마친 뒤 부름) ----------

def again(conn, now: float):
    from stoner import userrun
    ids = [r["id"] for r in expired(conn, now, hidden=True)]
    if not ids:
        return userrun.Hit(t("다시 받을 만료된 요청 없음"))
    _want(ids)
    return userrun.Hit(_posting(len(ids)))


def _want(ids) -> None:
    with _lock():
        _wanted[:] = [*_wanted, *(i for i in ids if i not in _wanted)]


def _posting(n: int) -> str:
    from stoner import userrun
    return (t("🔁 {n}건 다시 올리는 중 (한 건씩, 약 {sec}초)", n=n, sec=int((min(n, userrun.MAX_PENDING) - 1) * PACE_SEC) + 3))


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
    store.set_setting(conn, CARD_KEY, "")  # DB 가 잠겨 실패하면 버튼은 살아 있어 다시 누를 수 있음
    if act == "n":
        _mark(conn, HIDE_KIND, card.ids, now)
    with _lock():
        _card = None if _card is card else _card  # 1회용
    if act == "n":
        return userrun.Hit(None, callback=t("⌛ 안내를 닫음. 다시 받으려면 입력: `/run again`"),
                           edit=t("⌛ 안내를 닫음. 다시 받으려면 입력: `/run again`"))
    _want(card.ids)
    return userrun.Hit(None, callback=t("🔁 다시 올리는 중"), edit=_posting(len(card.ids)))


# ---------- 관리 회차 (ingress.run_flush, userrun.flush 앞) ----------

def _register(conn, ch, cfg, now: float, log) -> bool:
    """다시 받겠다고 한 요청을 한 회차에 하나씩 새 요청으로 등록. 다 끝나면 안 올린 것만 글 하나로 알림. 아직 할 것이 있으면 True."""
    global _next_at, _repost
    from stoner import userrun
    with _lock():
        wanted = list(_wanted)
        notes = list(_notes)
    if not wanted:
        if notes:  # 마지막 요청의 승인 글이 올라간 다음 회차 → 결과와 남은 안내가 맨 아래에 옴
            _try(lambda: ch.reply(cfg.chat, "\n".join(notes), None), log)
            with _lock():
                del _notes[:len(notes)]
                _repost = True
        return False
    if now < _next_at <= now + PACE_SEC:
        return True
    row = next((r for r in expired(conn, now, hidden=True) if r["id"] == wanted[0]), None)
    note = None
    if row:
        marks = ",".join("?" * len(userrun.OPEN))
        if conn.execute(f"SELECT COUNT(*) FROM user_run WHERE state IN ({marks}) AND expires_at > ?",
                        (*userrun.OPEN, now)).fetchone()[0] >= userrun.MAX_PENDING:
            with _lock():
                _wanted.clear()
                _notes.append(t("나머지 {n}건은 대기: 한 번에 {max}건까지. 위 요청을 처리한 뒤 다시 받기", n=len(wanted),
                                max=userrun.MAX_PENDING))
            return True
        note = _again(conn, cfg, row, now, log)  # DB 가 잠겼으면 예외 → 다음 회차에 같은 것부터 다시
        _next_at = now + PACE_SEC if note is None else 0.0
    with _lock():
        if wanted[0] in _wanted:
            _wanted.remove(wanted[0])
        if note:
            _notes.append(note)
    return True


def _again(conn, cfg, row: dict, now: float, log) -> str | None:
    """요청 하나를 새로 등록. 안 올렸으면 사용자에게 보일 이유."""
    from stoner import remote, userrun
    try:
        same = userrun.inspect(cfg, row["path"])[2] == row["sha256"]
    except (ValueError, OSError):
        same = False
    if not same:
        ended = not conn.execute("SELECT 1 FROM agent_session WHERE session_id = ? AND ended_at IS NULL", (row["requester"],)).fetchone()
        target = remote.live_dispatcher(conn) if ended else row["requester"]
        with conn:
            _mark(conn, SKIP_KIND, [row["id"]], now)
            if target:
                userrun._tell(conn, target, row["id"], t("사용자가 다시 받으려 했지만 파일이 바뀌거나 없어져 안 올림 → 필요하면 다시 등록: {path}",
                                                        path=row["path"]), now, wake=True)
        log(f"run #{row['id']} again: 파일이 바뀜")
        return (t("{name} — 파일이 바뀌거나 없어져 안 올림. 등록한 세션은 끝남 → dispatcher 에게 다시 등록을 부탁", name=_name(row)) if ended
                else t("{name} — 파일이 바뀌거나 없어져 안 올림. 등록한 세션에 다시 등록하라고 알림", name=_name(row)))
    try:
        with conn:
            new = userrun.request(conn, row["path"], row["summary"], row["requester"], now, tell_output=bool(row["tell_output"]),
                                  profile=row["run_env"])
            userrun._tell(conn, row["requester"], row["id"],
                          t("사용자가 다시 받음 → 새 요청 #{new} (다시 등록하지 않아도 됨)", new=new), now)
    except sqlite3.OperationalError:
        raise
    except Exception as e:  # 지금만 안 되는 이유일 수 있음 (다른 사람 요청을 처리 중인 세션 등) → 목록에 남김
        log(f"run #{row['id']} again: {type(e).__name__}: {e}")
        return t("{name} — 지금은 못 올림: {why}", name=_name(row), why=e)
    log(f"run #{row['id']} again → {new}")
    return None


def _place(conn, chat: str) -> str | None:
    """전에 올린 안내 글의 external_id (이 대화의 것만)."""
    saved = store.get_setting(conn, CARD_KEY, "")
    if saved.rpartition(":")[0] != chat or conn.execute("SELECT 1 FROM user_run WHERE external_id = ?", (saved,)).fetchone():
        return None  # 승인 글을 안내로 덮어쓰지 않음 (이 값은 다른 프로세스가 고칠 수 있음)
    return saved


def flush(conn, ch, now: float, log) -> None:
    """한 회차: 다시 등록 → 안내 글을 지금 목록에 맞춤 (바뀐 때만)."""
    global _card, _repost, _held_until
    from stoner import userrun
    cfg, _ = userrun.load(conn, ch.name)
    if cfg is None:
        with _lock():
            _card = None
            _wanted.clear()
            _notes.clear()
        return
    if _register(conn, ch, cfg, now, log):
        return  # 다 올린 뒤에 안내 글을 맞춤
    rows = expired(conn, now)
    ids = tuple(r["id"] for r in rows)
    with _lock():
        card, fresh = _card, _repost
        _repost = False
        if card and card.ids == ids and not fresh or now < _held_until <= now + RETRY_SEC and not fresh:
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
    buttons = [[(t("🔁 {n}건 다시 받기", n=len(rows)), f"{base}:y"), (t("안내 닫기"), f"{base}:n")]] if use_buttons else None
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
        if "not modified" in str(e):
            return True  # 이미 그 글임 (listen 이 다시 떠 같은 내용으로 고칠 때)
        log(f"run again: {e}")
        return False
