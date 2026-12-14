"""메모: 세션·사람이 '나중에 할 일·기억할 것' 을 남겨 두는 곳. CLI·MCP·top·status 가 같이 씀.

남길 때 작업 단위를 붙임: ticket 을 주면 그 티켓, 아니면 지금 위치(cwd)가 속한 worktree 의 작업 단위.
남긴 세션(author)도 기록해서 top 에서 어느 대화에서 나온 메모인지 볼 수 있음.

종류(kind): approved(사용자가 미리 허락한 범위) · pending(기다리는 일) · done(끝난 일 기록) · note(그 밖).
종류 칸이 비어 있는 옛 메모는 본문 첫머리 머리표([APPROVED] 등)로 보고, 없으면 note.
approved 는 근거(source)가 사용자가 채널로 직접 보낸 메시지일 때만 남길 수 있음 (DB 기록으로 확인, 본문 글은 안 봄).
근거는 받은 지 memo_source_max_age_sec(기본 24시간) 안이어야 하고, 기한(until)이 꼭 있어야 하며 memo_approved_max_sec
(기본 14일)를 넘지 못함 (두 설정은 줄이는 쪽만 반영). 근거 메시지 하나는 메모 하나에만 쓰임.
이미 있는 메모를 approved 로 고치거나(본문·종류·근거·기한 무엇이든) 닫힌 승인을 다시 열 때는 그 메모의 마지막 변경
(changed_at: 고침·닫음·다시 엶, 없으면 남긴 때) 뒤에 받은 사용자 메시지를 새 근거로 붙여야 함 → 세션이 범위를 넓히거나
기한을 늘리거나 닫힌 승인을 되살리지 못함.
until_at 이 지난 approved 는 만료 — 다시 물어야 함. stoner clean 은 열린 approved·pending 메모가 붙은 worktree 를
자동정리하지 않음 (snapshot.gather)."""
import re
import time
import unicodedata
from dataclasses import dataclass

from stoner import i18n

t = i18n.translator({
    "새 메모는 제목 필수 → stoner memo --title \"한 줄 제목\" \"내용\"":
        "A new memo needs a title → stoner memo --title \"one-line title\" \"body\"",
    "메모 #{id} 없음": "memo #{id} not found", "빈 메모": "empty memo",
    "메모 제목은 비어 있지 않은 한 줄이어야 함": "memo title must be one non-empty line",
    "제목": "Title", "본문": "Body",
    "종류는 {kinds} 중 하나": "kind must be one of {kinds}",
    "approved 메모는 --source 로 사용자가 채널로 보낸 메시지 ID 를 붙여야 함": (
        "an approved memo needs --source with the ID of a message the user sent on a channel"),
    "근거 #{id} 는 사용자가 채널로 직접 보낸 메시지가 아님 (전달·다른 사람·세션 메시지는 안 됨)": (
        "source #{id} is not a message the user sent on a channel (forwarded, other people's and session messages do not count)"),
    "근거 #{id} 는 {hours}시간보다 오래된 메시지 — 사용자에게 다시 물어 새 메시지를 근거로": (
        "source #{id} is older than {hours} hours — ask the user again and use the new message as the source"),
    "근거 #{id} 는 메모 #{memo} 의 마지막 변경보다 앞선 메시지 — 승인 메모를 고치려면 그 뒤 사용자에게 받은 새 메시지를 근거로": (
        "source #{id} predates the last change of memo #{memo} — to change an approval, use a newer message from the user"),
    "근거 #{id} 는 이미 메모 #{memo} 의 근거 — 메시지 하나는 승인 메모 하나에만": (
        "source #{id} is already the source of memo #{memo} — one message backs one approval only"),
    "approved 메모는 --until 기한이 필요 (최대 {days}일)": "an approved memo needs --until (at most {days} days)",
    "approved 기한은 지금부터 {days}일까지": "an approval's --until must be within {days} days from now",
    "approved 기한이 이미 지남": "the approval's --until is already past",
    "붙은 작업 없음 — clean 이 지키는 worktree 없음": "no attached work — keeps no worktree from clean",
    "근거 없음": "no source",
    "approved 메모 근거(사용자 채널 메시지)로 쓸 수 있는 최대 나이 (초)": (
        "maximum age of the user's channel message used as an approved memo's source (seconds)"),
    "approved 메모 기한(--until)의 최대 길이 (초, 남기거나 고친 때부터)": (
        "maximum length of an approved memo's --until (seconds from when it is saved or changed)"), "⌛ 만료 — 다시 물을 것": "⌛ expired — ask again", "~{date} 까지": "until {date}",
    "사용자가 미리 허락한 범위": "approved in advance by the user", "기다리는 일": "waiting work",
    "끝난 일": "finished work", "그 밖의 메모": "other memos", "열린 메모 없음": "no open memos",
    "열림": "open", "끝남 {ago}": "done {ago}", "남김 {ago}": "left {ago}", "종류 {kind}": "kind {kind}",
    "작업 {unit}": "work {unit}", "남긴 세션 {sid}": "session {sid}", "사용자용": "for the user",
    "⏳ 사용자 답 대기 메모 {n}건 (오래된 순)": "⏳ {n} pending memos waiting for the user (oldest first)",
    "질문 #{id} 답 없이 만료": "question #{id} expired unanswered", "질문 #{id}": "question #{id}",
    "  … 외 {n}건 → stoner memo --by-kind": "  … {n} more → stoner memo --by-kind",
    "📌 {days}일 넘게 그대로인 PENDING 메모 {n}건 — 확인 필요 → stoner memo --stale":
        "📌 {n} pending memos unchanged for over {days} days — check them → stoner memo --stale",
    "'{word}' 는 메모로 남기지 않음 — 하위 명령이 아님. 목록: stoner memo (--by-kind·--stale·--all), 한 건: --show ID, "
    "닫기: --done ID, 고치기: --edit ID. 이 낱말을 저장하려면 stoner memo --text {word}": (
        "'{word}' was not saved as a memo — it is not a subcommand. List: stoner memo (--by-kind, --stale, --all), "
        "one memo: --show ID, close: --done ID, edit: --edit ID. To save this word, use stoner memo --text {word}"),
    "{days}일 넘게 그대로인 PENDING 메모 없음": "no pending memos unchanged for over {days} days",
    "{days}일 넘게 그대로인 PENDING 메모 {n}건 (오래된 순, 자동으로 닫지 않음 — 끝난 것은 stoner memo --done ID)":
        "{n} pending memos unchanged for over {days} days (oldest first, never closed automatically — "
        "close finished ones with stoner memo --done ID)",
})

TITLE_PREVIEW_LIMIT = 80
KINDS = ("approved", "pending", "done", "note")
TAGS = {"approved": "[APPROVED]", "pending": "[PENDING]", "done": "[DONE]", "note": "[NOTE]"}
# 본문 첫머리 머리표 → 종류 (종류 칸이 빈 옛 메모용). 한글 머리표는 PR #36 이전 dispatcher 메모
_BODY_TAGS = {"[APPROVED]": "approved", "[PENDING]": "pending", "[DONE]": "done", "[NOTE]": "note",
              "[승인]": "approved", "[대기]": "pending", "[완료 기록]": "done", "[완료]": "done"}
TITLES = {"approved": "사용자가 미리 허락한 범위", "pending": "기다리는 일", "done": "끝난 일", "note": "그 밖의 메모"}

# 설정 키 → (기본값, 설명). stoner config 로 줄이기만 됨 (기본값보다 큰 값·0 이하·inf·nan·숫자 아님은 기본값)
SETTINGS = {
    "memo_source_max_age_sec": (86400.0, "approved 메모 근거(사용자 채널 메시지)로 쓸 수 있는 최대 나이 (초)"),
    "memo_approved_max_sec": (14 * 86400.0, "approved 메모 기한(--until)의 최대 길이 (초, 남기거나 고친 때부터)"),
}


def setting(conn, key: str) -> float:
    """설정값. 상한을 넓히는 값은 받지 않음 (세션이 config 로 승인 규칙을 풀지 못하게)."""
    from stoner import store
    default = SETTINGS[key][0]
    try:
        value = float(store.get_setting(conn, key, "") or default)
    except ValueError:
        return default
    return value if 0 < value <= default else default  # nan 은 비교가 모두 False → 기본값


@dataclass
class Memo:
    id: int
    body: str
    author: str | None
    unit: str | None
    path: str | None
    created_at: float
    done_at: float | None
    stored_kind: str | None = None
    source: str | None = None
    until: float | None = None
    changed_at: float | None = None
    for_user: bool = False  # 에이전트가 대화를 보고 사용자를 위해 남김 (top 의 사용자 메모)

    @property
    def kind(self) -> str:
        return self.stored_kind or body_kind(self.body) or "note"

    def expired(self, now: float) -> bool:
        return self.until is not None and self.until <= now and not self.done_at

    @property
    def special(self) -> bool:
        """종류·근거·기한·사용자용 표시가 있거나 머리표로 시작 → 줄 모양이 일반 메모와 다름 (Rust MCP 는 이 경우 Python 에 넘김)."""
        return bool(self.stored_kind or self.source or self.until is not None or self.for_user or body_kind(self.body))


COLUMNS = ("id, body, author, work_unit_id, worktree_path, created_at, done_at, kind, source, until_at, changed_at, "
           "for_user")
# 승인 메모 (종류 칸 approved, 종류 칸이 빈 옛 메모는 본문 머리표). top 이 승인 메모를 고를 때 씀.
# Memo.kind 와 똑같이 판정: 앞 공백은 str.lstrip() 이 떼는 문자 전부(NBSP·전각 공백 포함), 머리표는 대소문자 구분
# (LIKE 는 영문 대소문자를 무시해서 substr 비교)
_LSTRIP_SQL = "ltrim(body, char({}))".format(", ".join(str(c) for c in range(0x3001) if chr(c).isspace()))
APPROVED_SQL = ("(COALESCE(kind, '') = 'approved' OR (COALESCE(kind, '') = '' AND ("
                + " OR ".join(f"substr({_LSTRIP_SQL}, 1, {len(tag)}) = '{tag}'"
                              for tag, k in _BODY_TAGS.items() if k == "approved")
                + ")))")
# 사람이 직접 남긴 메모. author 가 비었다는 것만으로는 사람으로 안 봄 — 세션을 모르는 MCP·Rust MCP·옛 메모도 author 가 빔.
# 근거는 **지금 본문**에 묶임 (human_ids): origin(top·terminal·channel) 을 붙인 때의 본문 해시(origin_hash)가 지금 본문과 같거나,
# origin 이 없던 옛 채널 /memo 메모는 받은 원문(inbound.text)에 지금 본문이 그대로 있어야 함. 다른 경로(MCP·Rust MCP·세션)가
# 본문을 고치면 해시가 달라져 근거가 사라짐. HUMAN_SQL 은 후보만 고르는 SQL 조건 (최종 판정은 human_ids).
HUMAN_ORIGINS = ("top", "terminal", "channel")
HUMAN_SQL = ("(origin IN ('top', 'terminal', 'channel') "
             "OR id IN (SELECT memo_id FROM inbound WHERE memo_id IS NOT NULL))")


def body_hash(body: str) -> str:
    import hashlib
    return hashlib.sha256((body or "").strip().encode()).hexdigest()[:32]


def human_ids(conn, ids: list[int] | None = None) -> set[int]:
    """사람이 직접 쓴 지금 본문이 확인되는 메모 ID (ids 를 주면 그중에서)."""
    where = f"WHERE {HUMAN_SQL}" + (f" AND id IN ({','.join('?' * len(ids))})" if ids else "")
    if ids is not None and not ids:
        return set()
    out = set()
    for mid, body, origin, ohash in conn.execute(f"SELECT id, body, origin, origin_hash FROM memo {where}", ids or ()):
        if origin in HUMAN_ORIGINS:
            if ohash and ohash == body_hash(body):
                out.add(mid)
            continue
        texts = [r[0] or "" for r in conn.execute("SELECT text FROM inbound WHERE memo_id = ?", (mid,))]
        if body and any(_channel_body(x) == body.strip() for x in texts):
            out.add(mid)
    return out


def _channel_body(text: str) -> str | None:
    """채널 /memo 원문에서 ingress 가 메모로 남긴 본문 (명령·티켓 머리를 뗀 것). /memo 가 아니면 None."""
    from stoner import ingress
    cmd = ingress.COMMAND_RE.match(text or "")
    if not cmd or cmd.group(1).lower() != "memo":
        return None
    rest = cmd.group(2).strip()
    if km := ingress.TICKET_RE.match(rest):
        rest = km.group(2).strip()
    return rest


def body_kind(body: str) -> str | None:
    head = (body or "").lstrip()
    return next((k for tag, k in _BODY_TAGS.items() if head.startswith(tag)), None)


def _user_row(conn, source: str) -> tuple[str, float, set[str]] | None:
    """source 가 사용자가 채널로 직접 보낸 메시지면 (ID, 받은 시각, 같은 메시지를 가리키는 근거 표기들). mailbox.user_request 와 같은 기준:
    external:<채널> 발신 + stoner listen 기록(inbound)상 그 채널 허용 사용자 본인 + 전달 아님.
    `<채널>:<채널 메시지 ID>` 꼴은 사용자가 채널 /memo 로 직접 남긴 글 (inbound 기록으로 확인)."""
    from stoner import ingress
    mid = (source or "").strip().removeprefix("#")
    if ":" in mid:
        channel, ext = mid.split(":", 1)
        row = conn.execute("SELECT channel, author_id, received_at, external_id, message_id FROM inbound "
                           "WHERE channel = ? AND external_id = ? AND forwarded = 0", (channel, ext)).fetchone()
    else:
        row = conn.execute(
            "SELECT i.channel, i.author_id, i.received_at, i.external_id, i.message_id FROM message o "
            "JOIN inbound i ON i.message_id = o.id "
            "WHERE o.id = ? AND o.sender = 'external:' || i.channel AND i.forwarded = 0", (mid,)).fetchone()
    if not row or row[1] not in ingress.allowed_users(conn, row[0]):
        return None
    return mid, row[2], {f"{row[0]}:{row[3]}", *([row[4]] if row[4] else [])}  # 메시지 ID 꼴·<채널>:<ID> 꼴


def _checked(conn, body: str, kind: str | None, source: str | None, until: float | None, now: float,
             by_user: bool = False, after: tuple[int, float] | None = None
             ) -> tuple[str | None, str | None, float | None]:
    """(저장할 종류, 근거, 기한). 종류가 approved(직접 주거나 본문 머리표)면 아니면 ValueError:
    근거가 사용자 메시지이고 받은 지 memo_source_max_age_sec 안, 기한이 있고 지금부터 memo_approved_max_sec 안.
    after: (메모 ID, 마지막 변경 시각) — 고칠 때 근거는 그보다 뒤에 받은 메시지여야 함.
    근거 메시지는 다른 메모(닫힌 것·종류를 바꾼 것 포함)의 근거로 쓰인 적이 없어야 함.
    by_user: 허용 사용자가 채널에서 직접 쓴 글 (ingress /memo, 수신 기록이 아직 없어 확인을 건너뜀, 기한이 없으면 최대 기한)."""
    if kind is not None and kind not in KINDS:
        raise ValueError(t("종류는 {kinds} 중 하나", kinds=", ".join(KINDS)))
    source = (source or "").strip().removeprefix("#") or None
    if (kind or body_kind(body)) != "approved":
        return kind, source, until
    max_until = setting(conn, "memo_approved_max_sec")
    days = f"{max_until / 86400:g}"
    if by_user and source and not after:
        return kind, source, until if until is not None else now + max_until
    if not source:
        raise ValueError(t("approved 메모는 --source 로 사용자가 채널로 보낸 메시지 ID 를 붙여야 함"))
    row = _user_row(conn, source)
    if not row:
        raise ValueError(t("근거 #{id} 는 사용자가 채널로 직접 보낸 메시지가 아님 (전달·다른 사람·세션 메시지는 안 됨)",
                           id=source))
    names = sorted(row[2])
    used = conn.execute(f"SELECT id FROM memo WHERE id != ? AND source IN ({','.join('?' * len(names))}) LIMIT 1",
                        (after[0] if after else -1, *names)).fetchone()
    if used:
        raise ValueError(t("근거 #{id} 는 이미 메모 #{memo} 의 근거 — 메시지 하나는 승인 메모 하나에만", id=source, memo=used[0]))
    max_age = setting(conn, "memo_source_max_age_sec")
    if row[1] < now - max_age:
        raise ValueError(t("근거 #{id} 는 {hours}시간보다 오래된 메시지 — 사용자에게 다시 물어 새 메시지를 근거로",
                           id=source, hours=f"{max_age / 3600:g}"))
    if after and row[1] <= after[1]:
        raise ValueError(t("근거 #{id} 는 메모 #{memo} 의 마지막 변경보다 앞선 메시지 — 승인 메모를 고치려면 그 뒤 "
                           "사용자에게 받은 새 메시지를 근거로", id=source, memo=after[0]))
    if until is None:
        raise ValueError(t("approved 메모는 --until 기한이 필요 (최대 {days}일)", days=days))
    if until <= now:
        raise ValueError(t("approved 기한이 이미 지남"))
    if until > now + max_until:
        raise ValueError(t("approved 기한은 지금부터 {days}일까지", days=days))
    return kind, source, until


def _unit_for(conn, cwd: str | None) -> tuple[str | None, str | None]:
    """cwd 가 속한 worktree 의 (작업 단위, 경로). 가장 깊은 worktree 를 고름 (기준 checkout 은 작업 단위로 안 봄)."""
    if not cwd:
        return None, None
    best = None
    for path, uid, is_base in conn.execute("SELECT path, work_unit_id, is_base FROM worktree WHERE removed_at IS NULL"):
        if (cwd == path or cwd.startswith(path.rstrip("/") + "/")) and (best is None or len(path) > len(best[0])):
            best = (path, uid, is_base)
    if not best:
        return None, None
    return (None if best[2] else best[1]), best[0]


def add(conn, body: str, now: float | None = None, author: str | None = None, ticket: str | None = None,
        cwd: str | None = None, kind: str | None = None, source: str | None = None,
        until: float | None = None, by_user: bool = False, notify: bool = True, origin: str | None = None,
        for_user: bool = False) -> int:
    """kind·source 가 맞지 않으면 ValueError (approved 는 사용자 메시지 근거 필수, by_user 는 _checked 참고).
    origin: 사람이 직접 남긴 경로 (HUMAN_ORIGINS 중 하나, 아니면 저장 안 함). 부르는 쪽이 사람임을 확인한 때만 줌.
    notify: 저장한 뒤 미리알림 연동이 켜져 있으면 별도 프로세스로 반영 (기다리지 않음, _notify).
    for_user: 에이전트가 대화를 보고 사용자를 위해 남기는 메모 (사용자가 나중에 볼 것 — top 의 사용자 메모)."""
    now = now or time.time()
    kind, source, until = _checked(conn, body, kind, source, until, now, by_user)
    unit, path = _unit_for(conn, cwd)
    origin = origin if origin in HUMAN_ORIGINS and author is None else None
    with conn:
        cur = conn.execute(
            "INSERT INTO memo (body, author, work_unit_id, worktree_path, created_at, kind, source, until_at, origin, "
            "origin_hash, for_user) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (body.strip(), author, ticket or unit, path, now, kind, source, until, origin,
             body_hash(body) if origin else None, int(bool(for_user))))
    if notify:
        _notify(conn, cur.lastrowid)
    return cur.lastrowid


def _notify(conn, memo_id: int) -> None:
    """미리알림 연동(reminders.kick)에 알림. 꺼져 있으면 설정 한 줄만 읽고 끝 (reminders 모듈도 안 불러옴).
    어떤 실패도 메모 저장을 되돌리지 않음."""
    try:
        if conn.execute("SELECT 1 FROM setting WHERE key = 'reminders_enabled' AND value = '1'").fetchone():
            from stoner import reminders
            reminders.kick(conn, memo_id)
    except Exception:
        pass


def find(conn, include_done: bool = False, unit: str | None = None, author: str | None = None,
         query: str | None = None, limit: int = 100, kind: str | None = None, *,
         done_only: bool = False, literal_query: bool = False, where_sql: str | None = None) -> list[Memo]:
    """where_sql: 호출 쪽이 정한 고정 조건 (값을 넣지 않는 SQL 조각, 예: top 의 대상자 거르기). LIMIT 전에 걸림."""
    where, params = ([where_sql] if where_sql else []), []
    if done_only:
        where.append("done_at IS NOT NULL")
    elif not include_done:
        where.append("done_at IS NULL")
    if unit:
        where.append("work_unit_id = ?")
        params.append(unit)
    if author:
        where.append("author = ?")
        params.append(author)
    if query:
        if literal_query:
            where.append("instr(lower(body), lower(?)) > 0")
            params.append(query)
        else:
            where.append("body LIKE ?")
            params.append(f"%{query}%")
    sql = f"SELECT {COLUMNS} FROM memo" + (" WHERE " + " AND ".join(where) if where else "") + \
        " ORDER BY done_at IS NOT NULL, created_at DESC" + ("" if kind else " LIMIT ?")
    rows = [Memo(*r) for r in conn.execute(sql, (*params,) if kind else (*params, limit))]
    return [m for m in rows if m.kind == kind][:limit] if kind else rows


def get(conn, memo_id: int) -> Memo | None:
    r = conn.execute(f"SELECT {COLUMNS} FROM memo WHERE id = ?", (memo_id,)).fetchone()
    return Memo(*r) if r else None


def _last_change(m: Memo) -> tuple[int, float]:
    return m.id, max(m.created_at, m.changed_at or 0)


def done(conn, memo_id: int, now: float | None = None, undo: bool = False, source: str | None = None,
         until: float | None = None, notify: bool = True) -> Memo:
    """끝냄 표시 (undo 면 되돌림, 둘 다 changed_at 을 적음). 없으면 KeyError. notify 는 add 참고.
    닫힌 승인을 다시 열 때는 고치기와 같은 검사 (마지막 변경 뒤에 받은 사용자 메시지 source, 기한) → 아니면 ValueError."""
    old = get(conn, memo_id)
    if not old:
        raise KeyError(t("메모 #{id} 없음", id=memo_id))
    now = now or time.time()
    new_source, new_until = old.source, old.until
    if undo and old.done_at and old.kind == "approved":
        _, new_source, new_until = _checked(conn, old.body, old.stored_kind, source,
                                            until if until is not None else old.until, now, after=_last_change(old))
    with conn:
        conn.execute("UPDATE memo SET done_at = ?, changed_at = ?, source = ?, until_at = ? WHERE id = ?",
                     (None if undo else now, now, new_source, new_until, memo_id))
    if notify:
        _notify(conn, memo_id)
    return get(conn, memo_id)


def edit(conn, memo_id: int, body: str | None, kind: str | None = None, source: str | None = None,
         until: float | None = None, now: float | None = None, origin: str | None = None,
         notify: bool = True) -> Memo:
    """내용·종류·근거·기한 고침 (붙은 작업·남긴 세션은 그대로, 준 것만 바뀜). 없으면 KeyError,
    origin: 사람이 직접 고친 경로 (HUMAN_ORIGINS) — 주면 새 본문에 사람 근거를 다시 묶음. 안 주면 근거는 그대로라
    본문이 바뀌면 해시가 달라져 사람 메모가 아니게 됨 (MCP·세션 편집).
    고칠 것이 없거나 approved 근거가 맞지 않으면 ValueError. 고친 결과가 approved 면 무엇을 고치든 이 메모의
    마지막 변경 뒤에 받은 사용자 메시지를 새 근거로 요구 (범위 넓히기·기한 늘리기·종류 바꿨다 되돌리기를 막음).
    approved 가 아닌 종류로 바꾸는 것(승인 거두기)은 근거 없이 됨."""
    old = get(conn, memo_id)
    if not old:
        raise KeyError(t("메모 #{id} 없음", id=memo_id))
    body = (body or "").strip()
    if not body and kind is None and source is None and until is None:
        raise ValueError(t("빈 메모"))
    now = now or time.time()
    new_body = body or old.body
    new_kind, new_source, new_until = _checked(
        conn, new_body, kind if kind is not None else old.stored_kind, source if source is not None else old.source,
        until if until is not None else old.until, now, after=_last_change(old))
    with conn:
        conn.execute("UPDATE memo SET body = ?, kind = ?, source = ?, until_at = ?, changed_at = ? WHERE id = ?",
                     (new_body, new_kind, new_source, new_until, now, memo_id))
        if origin in HUMAN_ORIGINS and body:  # 본문을 직접 준 편집만 새 근거 (기한·종류만 고친 사람은 본문 작성자가 아님)
            conn.execute("UPDATE memo SET origin = ?, origin_hash = ? WHERE id = ?",
                         (origin, body_hash(new_body), memo_id))
    if notify:
        _notify(conn, memo_id)
    return get(conn, memo_id)


def _char_width(c: str) -> int:
    return 2 if unicodedata.east_asian_width(c) in "WF" else 1


def _text_width(text: str) -> int:
    return sum(map(_char_width, text))


def wrap(text: str, cols: int, hang: str | None = None) -> list[str]:
    """한 줄을 표시 폭(한글·전각은 2칸) cols 에 맞게 접음. 되도록 공백에서 끊고, 이어지는 줄은 hang 만큼 들여씀
    (없으면 첫 줄의 들여쓰기). 폭이 너무 좁으면(들여쓰기 빼고 8칸 미만) 접지 않음."""
    indent = text[:len(text) - len(text.lstrip())] if hang is None else hang
    start = _text_width(indent)
    if cols - start < 8 or _text_width(text) <= cols:
        return [text]
    out, cur, used = [], "", 0
    for ch in text:
        w = _char_width(ch)
        if used + w > cols:
            cut = cur.rfind(" ")
            if ch == " ":
                head, cur = cur, indent
            elif cut > 0 and cur[:cut].strip() and start + _text_width(cur[cut + 1:]) + w <= cols:
                head, cur = cur[:cut], indent + cur[cut + 1:]  # 공백에서 끊음 (끊은 뒤 조각이 한 줄에 들어갈 때만)
            else:
                head, cur = cur, indent
            out.append(head.rstrip())
            used = _text_width(cur)
            if ch == " ":
                continue
        cur += ch
        used += w
    if cur.strip():
        out.append(cur)
    return out


def with_title(body: str, title: str | None) -> str:
    """Store the title and body together so existing memos need no migration."""
    if title is None:
        return body
    if not isinstance(title, str) or title.splitlines() != [title] or not title.strip():
        raise ValueError(t("메모 제목은 비어 있지 않은 한 줄이어야 함"))
    return f"{title.strip()}\n{body}" if body else title.strip()


def long_line_hint(body: str, title: str | None) -> str:
    from stoner import shared
    if title is not None:
        return ""
    lines = body.strip().splitlines()
    if len(lines) == 1 and len(lines[0]) > TITLE_PREVIEW_LIMIT:
        return shared.text("mcp.memo_long_line")
    return ""


def title_preview(body: str) -> str:
    first = next(iter(body.splitlines()), "")
    return first[:TITLE_PREVIEW_LIMIT - 1] + "…" if len(first) > TITLE_PREVIEW_LIMIT else first


def more_lines(body: str) -> str:
    """Return a count of the lines after the title."""
    from stoner import shared
    extra = len(body.splitlines()) - 1
    return shared.text("mcp.memo_more_lines", n=extra) if extra > 0 else ""


def summary(body: str) -> str:
    title = title_preview(body)
    return f"{title}  ({more})" if (more := more_lines(body)) else title


def body_lines(m: Memo, cols: int = 0, skip: int = 0, stop: int | None = None) -> list[str]:
    """지정 범위의 줄을 그대로 표시. cols 가 있으면 접힌 줄을 2칸 더 들여씀."""
    out = []
    for raw in m.body.splitlines()[skip:stop]:
        lead = raw[:len(raw) - len(raw.lstrip())]
        out += wrap(raw, cols, lead + "  ") if cols else [raw]
    return out


def line(m: Memo, now: float, root: str = "") -> str:
    """목록 한 줄에 제목 미리 보기와 본문 줄 수 표시."""
    from stoner import report
    unit = (m.unit or "").removeprefix("untracked:").removeprefix(root.rstrip("/") + "/") if m.unit else "-"
    mark = "✓" if m.done_at else "·"
    first = title_preview(m.body)
    if m.unit and first.startswith(f"[{unit}]"):  # 제목 앞 티켓 키가 붙은 작업과 같으면 한 번만 ([DP-1] [DP-1] …)
        first = first[len(unit) + 2:].lstrip()
    if m.stored_kind and not first.startswith(TAGS[m.kind]):
        first = f"{TAGS[m.kind]} {first}"
    notes = [more] if (more := more_lines(m.body)) else []
    if m.for_user:
        notes.append(t("사용자용"))
    if m.kind == "approved":
        notes.append(f"← #{m.source}" if m.source else t("근거 없음"))
    if m.until is not None:
        notes.append(t("⌛ 만료 — 다시 물을 것") if m.expired(now)
                     else t("~{date} 까지", date=time.strftime("%m-%d %H:%M", time.localtime(m.until))))
    if m.kind in ("approved", "pending") and not m.done_at and not m.unit and not m.path:
        notes.append(t("붙은 작업 없음 — clean 이 지키는 worktree 없음"))
    return f"{mark} #{m.id:<4} {report.ago(m.created_at, now):<8} [{unit}] {first}" + \
        (f"  ({' · '.join(notes)})" if notes else "")


def full(m: Memo, now: float, root: str = "", cols: int = 0) -> str:
    """메모 한 건의 상태·종류·작업 등과 제목·본문 표시.
    cols 가 있으면(터미널) 긴 줄을 그 폭에 맞게 접음."""
    from stoner import report
    unit = (m.unit or "").removeprefix("untracked:").removeprefix(root.rstrip("/") + "/") if m.unit else "-"
    head = [f"#{m.id}", t("끝남 {ago}", ago=report.ago(m.done_at, now)) if m.done_at else t("열림"),
            t("남김 {ago}", ago=report.ago(m.created_at, now)), t("종류 {kind}", kind=m.kind), t("작업 {unit}", unit=unit)]
    if m.author:
        head.append(t("남긴 세션 {sid}", sid=m.author[:8]))
    if m.for_user:
        head.append(t("사용자용"))
    if m.kind == "approved":
        head.append(f"← #{m.source}" if m.source else t("근거 없음"))
    if m.until is not None:
        head.append(t("⌛ 만료 — 다시 물을 것") if m.expired(now)
                    else t("~{date} 까지", date=time.strftime("%m-%d %H:%M", time.localtime(m.until))))
    lines = body_lines(m, cols=cols, stop=1)
    rest = body_lines(m, cols=cols, skip=1)
    content = [t("제목"), *lines]
    if rest:
        content += ["", t("본문"), *rest]
    return "\n".join([" · ".join(head), "", *content])


def listing(rows: list[Memo], now: float, root: str = "", cols: int = 0) -> str:
    out = []
    for m in rows:
        head = line(m, now, root)
        out.extend(wrap(head, cols, "        ") if cols else [head])
    return "\n".join(out)


def by_kind(conn, now: float, root: str = "", ticket: str | None = None, cols: int = 0) -> str:
    """열린 메모를 종류별로 (approved → pending → done → note). 만료된 승인은 '다시 물을 것' 표시."""
    rows = find(conn, unit=ticket, limit=1000)
    out = []
    for kind in KINDS:
        group = [m for m in rows if m.kind == kind]
        if kind == "approved":  # 만료된 승인은 뒤로
            group.sort(key=lambda m: m.expired(now))
        if not group:
            continue
        out.append(f"{TAGS[kind]} {t(TITLES[kind])} ({len(group)})")
        found = listing(group, now, root, cols - 2 if cols > 2 else 0)
        out.extend("  " + row for row in found.splitlines())
        out.append("")
    return "\n".join(out).rstrip() or t("열린 메모 없음")


_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


def parse_until(value: str, now: float | None = None) -> float:
    """--until: YYYY-MM-DD (그날 끝까지, 현지 시각) 또는 기간(24h·90m·3d, 숫자만이면 시간). 틀리면 ValueError."""
    value = value.strip()
    if m := _DATE.match(value):
        day = time.mktime((int(m[1]), int(m[2]), int(m[3]), 0, 0, 0, 0, 0, -1))
        return day + 86400 - 1
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([smhd]?)", value)
    if not m:
        raise ValueError(value)
    return (now or time.time()) + float(m[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400, "": 3600}[m[2]]


def for_worktree(memos: list[Memo], path: str, units: set[str]) -> list[Memo]:
    """그 worktree 에 붙은 메모: 남길 때 그 worktree 에 있었거나, 작업 단위(티켓 등)가 같음."""
    return [m for m in memos if m.path == path or (m.unit and m.unit in units)]


# ---------- 사용자 답을 기다리는 PENDING 메모 · 오래된 메모 ----------
# 메모와 질문 잇기: PENDING 메모의 source 나 본문 속 '#<메시지 ID>' 가 채널로 보낸 메시지(질문)를 가리키면 그 질문을 기다리는 메모.
# 이어진 질문이 없어도 본문에 아래 문구가 있으면 사용자 답 대기로 봄 (질문 ID 를 안 적은 옛 메모).
WAIT_WORDS = re.compile(r"사용자\s*(?:의\s*)?(?:답|확인|승인|결정|선택|판단)|답\s*대기|결정\s*대기|확인\s*대기"
                        r"|waiting (?:for|on) (?:the )?user|user(?:'s)? (?:answer|decision|approval|confirmation)",
                        re.IGNORECASE)
_MSG_REF = re.compile(r"#([0-9a-f]{8})\b")
STALE_DAYS = 7
# 'stoner memo list' 처럼 하위 명령으로 착각한 한 낱말 → 메모를 만들지 않고 안내 (예전 #147·#158·#241 이 'list' 로 생김)
COMMAND_WORDS = frozenset({"list", "ls", "show", "view", "all", "done", "close", "undo", "edit", "rm", "remove",
                           "delete", "del", "search", "find", "help", "stale", "pending", "approved", "open"})


def command_word(text: str) -> bool:
    return text.strip().lower() in COMMAND_WORDS
WAIT_SHOW = 5



@dataclass
class Ask:
    """채널로 보낸 메시지(사용자에게 한 질문). answered: 사용자가 그 메시지에 답장(인용)함."""
    id: str
    created_at: float
    expires_at: float | None
    answered: bool

    def expired(self, now: float) -> bool:
        return not self.answered and self.expires_at is not None and self.expires_at <= now


def _refs(m: Memo) -> list[str]:
    out = [m.source.strip().removeprefix("#")] if m.source else []
    return list(dict.fromkeys(out + _MSG_REF.findall(m.body or "")))


def _asks(conn, ids: set[str]) -> dict[str, Ask]:
    """ids 중 채널로 보낸 메시지. 답 여부: 허용 사용자가 그 메시지에 단 답장(inbound.reply_to_ext, 전달 아님)."""
    if not ids:
        return {}
    from stoner import ingress
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT m.id, m.created_at, m.expires_at, m.to_value, o.external_id FROM message m "
        f"LEFT JOIN outbound o ON o.message_id = m.id WHERE m.to_type = 'channel' AND m.id IN ({marks})",
        sorted(ids)).fetchall()
    out = {}
    for mid, created, expires, channel, ext in rows:
        answered = False
        if ext:
            allowed = ingress.allowed_users(conn, channel)
            answered = any(r[0] in allowed for r in conn.execute(
                "SELECT author_id FROM inbound WHERE channel = ? AND reply_to_ext = ? AND forwarded = 0", (channel, ext)))
        out[mid] = Ask(mid, created, expires, answered)
    return out


def waiting(conn, now: float) -> list[tuple[Memo, list[Ask]]]:
    """사용자 답을 기다리는 열린 PENDING 메모와 이어진 질문들, 오래된 순."""
    rows = find(conn, kind="pending", limit=10_000)
    refs = {m.id: _refs(m) for m in rows}
    asks = _asks(conn, {r for rs in refs.values() for r in rs})
    out = []
    for m in rows:
        linked = [asks[r] for r in refs[m.id] if r in asks]
        if linked or WAIT_WORDS.search(m.body or ""):
            out.append((m, linked))
    return sorted(out, key=lambda p: p[0].created_at)


def stale(conn, now: float, days: float = STALE_DAYS) -> list[Memo]:
    """마지막 변경(남김·고침)에서 days 일 넘게 그대로인 열린 PENDING 메모, 오래된 순. 닫지는 않음."""
    cutoff = now - days * 86400
    rows = [m for m in find(conn, kind="pending", limit=10_000) if max(m.created_at, m.changed_at or 0) < cutoff]
    return sorted(rows, key=lambda m: max(m.created_at, m.changed_at or 0))


def _clip(text: str, cols: int) -> str:
    if _text_width(text) <= cols:
        return text
    out, used = "", 0
    for ch in text:
        if used + _char_width(ch) > cols - 1:
            break
        out, used = out + ch, used + _char_width(ch)
    return out + "…"


def _strip_tag(first: str) -> str:
    head = first.lstrip()
    tag = next((tg for tg in _BODY_TAGS if head.startswith(tg)), None)
    return head[len(tag):].lstrip() if tag else head


def waiting_section(conn, now: float, limit: int = WAIT_SHOW) -> str:
    """status 할 일표 아래에 붙이는 블록: 사용자 답 대기 메모(오래된 순 limit 줄) + 오래된 PENDING 메모 수. 없으면 빈 글자."""
    from stoner import report
    rows, old = waiting(conn, now), stale(conn, now)
    out = []
    if rows:
        out.append(t("⏳ 사용자 답 대기 메모 {n}건 (오래된 순)", n=len(rows)))
        for m, asks in rows[:limit]:
            gone = next((a for a in asks if a.expired(now)), None)
            note = (t("질문 #{id} 답 없이 만료", id=gone.id) if gone
                    else t("질문 #{id}", id=asks[0].id) if asks else "")
            first = _strip_tag((m.body or "").splitlines()[0] if m.body else "")
            out.append(f"  #{m.id} {report.ago(m.created_at, now):<7} {_clip(first, 60)}" + (f" · {note}" if note else ""))
        if len(rows) > limit:
            out.append(t("  … 외 {n}건 → stoner memo --by-kind", n=len(rows) - limit))
    if old:
        out.append(t("📌 {days}일 넘게 그대로인 PENDING 메모 {n}건 — 확인 필요 → stoner memo --stale",
                     days=STALE_DAYS, n=len(old)))
    return "\n".join(out)


def stale_listing(conn, now: float, days: float = STALE_DAYS, root: str = "", cols: int = 0) -> str:
    rows = stale(conn, now, days)
    label = f"{days:g}"
    if not rows:
        return t("{days}일 넘게 그대로인 PENDING 메모 없음", days=label)
    head = t("{days}일 넘게 그대로인 PENDING 메모 {n}건 (오래된 순, 자동으로 닫지 않음 — 끝난 것은 stoner memo --done ID)",
             days=label, n=len(rows))
    return head + "\n" + listing(rows, now, root, cols)
