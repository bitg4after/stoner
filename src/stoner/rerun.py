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
    "⌛ 실행되지 않고 끝난 요청 {n}건": "⌛ {n} run requests ended without running",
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
    "{name} — 파일이 바뀌거나 없어져 안 올림. 등록한 세션은 끝나서 dispatcher 에게 다시 등록해 달라고 알림":
        "{name} — not posted: the file changed or is gone, and the session that registered it has ended. "
        "The dispatcher was asked to register it again",
    "{name} — 파일이 바뀌거나 없어져 안 올림. 알릴 세션이 없음 → 필요하면 다시 등록해 달라고 부탁하기":
        "{name} — not posted: the file changed or is gone, and there is no session to tell → ask for it to be registered again if still needed",
    "{name} — 지금은 못 올림: {why}": "{name} — cannot be posted now: {why}",
    "⏳ 열린 요청 {n}건을 먼저 처리한 뒤 다시 받기 (한 번에 {max}건까지)":
        "⏳ handle the {n} open requests first, then get these again (at most {max} at a time)",
    "🔁 {n}건 중 {now}건 먼저 다시 올리는 중 (한 번에 {max}건까지, 약 {sec}초)":
        "🔁 posting {now} of {n} again first (at most {max} at a time, about {sec}s)",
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
SKIPPED = "skipped"
RETRY_SEC = 60.0            # 안내 글을 못 올렸으면(대화 인원·채널 오류) 이만큼 뒤에 다시
SHOWN_MAX = 8               # 안내 글에 보이는 줄 수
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
    """다시 받을 수 있는 요청 (오래된 순): 만료된 것, listen 이 다시 떠 코드가 사라진 것, 코드를 여러 번 틀려 한꺼번에 취소된 것. 같은 파일로 더 나중에 등록한 요청이 있으면 뺌 (이미 처리됐거나 다시 올라감).
    승인 글을 못 올린 것(UNSENT)도 사용자가 본 적이 없으므로 다시 받을 수 있음. 그 밖의 거부는 '나중 요청' 으로 치지 않음. hidden: 안내를 닫은 것도."""
    from stoner import userrun
    return userrun._rows(
        conn, "(state = 'expired' OR state = 'canceled' AND error IN (?, ?, ?, ?) OR state = 'refused' AND error LIKE ?) AND finished_at > ? "
        "AND NOT EXISTS (SELECT 1 FROM user_run n WHERE n.path = user_run.path AND n.rowid > user_run.rowid AND (n.state != 'refused' OR n.error LIKE 'unsent:%')) "
        "AND NOT EXISTS (SELECT 1 FROM watchdog w WHERE w.ref = user_run.id AND (w.kind = ? OR w.kind = ? AND NOT ?)) "
        "ORDER BY created_at", (*(f(x) for x in (userrun.GONE, "코드 {n}번 틀림") for f in (
            lambda k: k.format(n=userrun.MAX_FAILS), lambda k: userrun._EN[k].format(n=userrun.MAX_FAILS))), f"{userrun.UNSENT}:%", now - WINDOW, SKIP_KIND, HIDE_KIND, hidden))


def _mark(conn, kind: str, ids, now: float, note: str | None = None) -> None:
    conn.executemany("INSERT OR REPLACE INTO watchdog (kind, ref, since, attempts, tried) VALUES (?, ?, ?, 0, ?)",
                     [(kind, i, now, note) for i in ids])


def _name(row: dict) -> str:
    from stoner import userrun
    return userrun._plain(userrun._clean(Path(row["path"]).name, 80))  # DB 값: 줄바꿈·긴 글로 다른 글처럼 꾸미지 못하게


def _text(rows: list[dict], button: bool) -> str:
    from stoner import userrun
    lines = [t("⌛ 실행되지 않고 끝난 요청 {n}건", n=len(rows))]
    lines += [f"· {userrun._clock(r['created_at'])} `{_name(r)}` — {userrun._plain(userrun._clean(r['summary'], 60))}" for r in rows[-SHOWN_MAX:]]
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
    if full := _full(conn, now):
        return userrun.Hit(full)
    # 닫아 둔 것도 다시 받겠다고 했으므로, 한도를 넘겨 남는 것이 안내 글에 다시 보이게
    conn.executemany("DELETE FROM watchdog WHERE kind = ? AND ref = ?", [(HIDE_KIND, i) for i in ids])
    _want(ids)
    return userrun.Hit(_posting(conn, len(ids), now))


def _open(conn, now: float) -> int:
    from stoner import userrun
    marks = ",".join("?" * len(userrun.OPEN))
    return conn.execute(f"SELECT COUNT(*) FROM user_run WHERE state IN ({marks}) AND expires_at > ?", (*userrun.OPEN, now)).fetchone()[0]


def _full(conn, now: float) -> str | None:
    from stoner import userrun
    n = _open(conn, now)
    return t("⏳ 열린 요청 {n}건을 먼저 처리한 뒤 다시 받기 (한 번에 {max}건까지)", n=n, max=userrun.MAX_PENDING) if n >= userrun.MAX_PENDING else None


def _want(ids) -> None:
    with _lock():
        _wanted[:] = [*_wanted, *(i for i in ids if i not in _wanted)]


def _posting(conn, n: int, now: float) -> str:
    from stoner import userrun
    first = min(n, max(1, userrun.MAX_PENDING - _open(conn, now)))
    sec = int((first - 1) * PACE_SEC) + 3
    if first < n:
        return t("🔁 {n}건 중 {now}건 먼저 다시 올리는 중 (한 번에 {max}건까지, 약 {sec}초)", n=n, now=first, max=userrun.MAX_PENDING, sec=sec)
    return t("🔁 {n}건 다시 올리는 중 (한 건씩, 약 {sec}초)", n=n, sec=sec)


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
    if act == "y" and (full := _full(conn, now)):
        return userrun.Hit(None, callback=full)  # 버튼은 그대로 둠
    if act == "n":
        _mark(conn, HIDE_KIND, card.ids, now)  # DB 가 잠겨 실패하면 버튼은 살아 있어 다시 누를 수 있음
    with _lock():
        _card = None if _card is card else _card  # 1회용
    if act == "n":
        return userrun.Hit(None, callback=t("⌛ 안내를 닫음. 다시 받으려면 입력: `/run again`"),
                           edit=t("⌛ 안내를 닫음. 다시 받으려면 입력: `/run again`"))
    _want(card.ids)
    return userrun.Hit(None, callback=t("🔁 다시 올리는 중"), edit=_posting(conn, len(card.ids), now))


# ---------- 관리 회차 (ingress.run_flush, userrun.flush 앞) ----------

def _register(conn, ch, cfg, now: float, log) -> bool:
    """다시 받겠다고 한 요청을 한 회차에 하나씩 새 요청으로 등록. 다 끝나면 안 올린 것만 글 하나로 알림. 아직 할 것이 있으면 True."""
    global _next_at, _repost
    from stoner import userrun
    with _lock():
        wanted = list(_wanted)
        notes = list(_notes)
    if now < _next_at <= now + RETRY_SEC:
        return bool(wanted)
    if not wanted:
        # 마지막 요청의 승인 글이 올라간 다음 회차 → 결과와 남은 안내가 맨 아래에 옴. 목록에서 뺀 요청의 이유는 DB 에서
        # 읽음: 알리기 전에 채널이 끊기거나 listen 이 다시 떠도 말없이 사라지지 않게
        skipped = conn.execute("SELECT ref, tried FROM watchdog WHERE kind = ? AND alerted_at IS NULL AND tried IS NOT NULL "
                               "ORDER BY since", (SKIP_KIND,)).fetchall()
        lines = [*filter(None, (_skip_note(conn, *x) for x in skipped)), *notes]
        if lines:
            _next_at = now + RETRY_SEC
            if userrun.crowd(ch, cfg.chat) or not _try(lambda: ch.reply(cfg.chat, "\n".join(lines), None), log):
                return False  # 파일 이름이 있어 둘만 있는 대화에만. 잠시 뒤 다시
            _next_at = 0.0
            with conn:
                conn.executemany("UPDATE watchdog SET alerted_at = ? WHERE kind = ? AND ref = ?",
                                 [(now, SKIP_KIND, ref) for ref, _ in skipped])
            with _lock():
                del _notes[:len(notes)]
                _repost = True
        return False
    row = next((r for r in expired(conn, now, hidden=True) if r["id"] == wanted[0]), None)
    note = None
    if row:
        if _open(conn, now) >= userrun.MAX_PENDING:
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
        if note and note is not SKIPPED:
            _notes.append(note)
        last = not _wanted
    if last:  # 다 올렸으면 '모두 승인' 묶음 글을 기다리지 않고 바로 (하나씩 시작한 뒤에 뜨지 않게)
        from stoner import batch
        batch.repost()
    return True


def _skip_note(conn, ref: str, told: str) -> str | None:
    """목록에서 뺀 요청의 이유 한 줄. DB 에는 누구에게 알렸는지만 두고 글은 여기서 만듦 (DB 글을 그대로 올리지 않음)."""
    from stoner import userrun
    rows = userrun._rows(conn, "id = ?", (ref,))
    if not rows:
        return None
    if told == "dispatcher":
        return t("{name} — 파일이 바뀌거나 없어져 안 올림. 등록한 세션은 끝나서 dispatcher 에게 다시 등록해 달라고 알림", name=_name(rows[0]))
    if told == "nobody":
        return t("{name} — 파일이 바뀌거나 없어져 안 올림. 알릴 세션이 없음 → 필요하면 다시 등록해 달라고 부탁하기", name=_name(rows[0]))
    return t("{name} — 파일이 바뀌거나 없어져 안 올림. 등록한 세션에 다시 등록하라고 알림", name=_name(rows[0]))


def _again(conn, cfg, row: dict, now: float, log) -> str | None:
    """요청 하나를 새로 등록. 안 올렸으면 사용자에게 보일 이유 (목록에서 뺀 것은 이유를 DB 에 적고 SKIPPED)."""
    from stoner import userrun
    try:
        same = userrun.inspect(cfg, row["path"])[2] == row["sha256"]
    except (ValueError, OSError):
        same = False
    target = userrun.reader(conn, row["requester"])
    if not same:
        live = conn.execute("SELECT 1 FROM agent_session WHERE session_id = ? AND ended_at IS NULL",
                            (store.resolve_session(conn, target),)).fetchone()  # 이어진 세션이 받음. 세션이 아닌 등록자(user)는 못 받음
        note = "nobody" if not live else "session" if target == row["requester"] else "dispatcher"
        with conn:
            _mark(conn, SKIP_KIND, [row["id"]], now, note)
            userrun._tell(conn, target, row["id"], t("사용자가 다시 받으려 했지만 파일이 바뀌거나 없어져 안 올림 → 필요하면 다시 등록: {path}",
                                                    path=row["path"]), now, wake=True)
        log(f"run #{row['id']} again: 파일이 바뀜")
        return SKIPPED
    try:
        with conn:
            new = userrun.request(conn, row["path"], row["summary"], row["requester"], now, tell_output=bool(row["tell_output"]),
                                  profile=row["run_env"], ttl=row["expires_at"] - row["created_at"])
            userrun._tell(conn, target, row["id"],
                          t("사용자가 다시 받음 → 새 요청 #{new} (다시 등록하지 않아도 됨)", new=new), now)
    except sqlite3.OperationalError:
        raise
    except Exception as e:  # 지금만 안 되는 이유일 수 있음 (다른 사람 요청을 처리 중인 세션 등) → 목록에 남김
        log(f"run #{row['id']} again: {type(e).__name__}: {e}")
        return t("{name} — 지금은 못 올림: {why}", name=_name(row), why=e)
    log(f"run #{row['id']} again → {new}")
    return None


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
        if card and card.ids == ids and not fresh or now < _held_until <= now + RETRY_SEC:
            return
        _held_until = now + RETRY_SEC  # 아래에서 끝까지 가면 풀림
    # 글 위치는 메모리에만 둠: DB 에 두면 다른 프로세스가 그 값을 바꿔 승인 글의 스크립트 내용을 이 안내로 덮게 할 수 있음.
    # listen 이 다시 뜨면 새 글 하나 (옛 글의 버튼은 무효, `/run again` 은 그대로 됨)
    old = card.external_id if card and card.thread_ref == cfg.chat else None
    edit = getattr(ch, "edit_message", None)
    if not rows:
        if old and edit:
            _try(lambda: edit(cfg.chat, old, t("⌛ 다시 받을 만료된 요청 없음")), log)
        _save(None)
        _repost = False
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
        try:  # 새 글이 올라간 뒤에 옛 글의 버튼을 내림 (못 올리면 옛 안내가 그대로 쓸 수 있게 남음)
            ext = userrun.post_code(ch, cfg.chat, text, buttons)
        except ChannelError as e:
            log(f"run again: {e}")
            return
        if old and edit:
            _try(lambda: edit(cfg.chat, old, t("⌛ 실행되지 않고 끝난 요청 {n}건", n=len(rows)) + " ↓"), log)
    if ext:
        _save(Card(card_id, nonce, cfg.chat, ext, ids, userrun.markup_of(buttons)))
        _repost = False  # 올라간 뒤에만 (실패했으면 잠시 뒤 다시)
        _held_until = 0.0
        log(f"run again: {len(rows)}건 안내")


def _save(card: Card | None) -> None:
    global _card
    with _lock():
        _card = card


def _try(call, log) -> bool:
    try:
        call()
        return True
    except ChannelError as e:
        log(f"run again: {e}")
        return False
