"""답 없이 만료된 실행 요청을 한 번에 다시 받기 (사용자가 자리를 비운 사이 코드가 만료됨). 규격: docs/spec/user-run-v1.md#만료된-요청-다시-받기

승인 전용 대화에 안내 글 하나: 만료된 요청 목록과 [🔁 N건 다시 받기][그만 보기]. 더 만료되면 새 글 없이 그 글을 고침 (밤에 울리지 않게).
누르거나 `/run again` 을 입력하면 파일을 다시 읽어 **새 요청**으로 등록함.
처음 만든 지 OLD_SEC(6시간) 넘은 요청은 만든 때를 보이고 한 번 더 확인받은 뒤에만 다시 올림 (2026-12-24: 이미 다음 버전으로
대체된 배포 스크립트를 다시 받아 승인해 옛 태그가 push 됨). 그때 등록한 세션과 dispatcher 에도 알려 필요 없으면 거두게 함 (drop).

listen 이 다시 떠 코드가 사라진 요청은 누르지 않아도 같은 길로 다시 올림 (can_repost, 연달아 AUTO_MAX 번까지). 올릴 계획은 DB 에 둠:
올리기 전에 listen 이 또 다시 떠도 잊지 않게. 못 올리면 늘 등록한 세션을 깨워 다시 등록하라고 알림 (_give_up). 같은 ID 로는 올리지 않음: DB 의 해시를
믿고 아까 본 ID 에 다른 내용이 실릴 수 있어서.

승인이 아니라 다시 묻기임:
- 만료된 코드·버튼은 그대로 무효. 새 요청은 처음과 똑같이 내용 전체·규칙 요약·새 코드로 올라가고, 높음은 2단계 확인을 거침
- 파일이 만료된 요청의 sha256 과 다르면 다시 올리지 않고 등록한 세션에 알림 (그 사이 바뀐 스크립트를 '아까 그것' 으로 여기지 않게).
  그 밖의 이유로 못 올린 것은 목록에 남아 다시 받을 수 있음
- 등록 규칙(userrun.request: 허용 폴더·열린 요청 5건·다른 사람 요청을 처리 중인 세션)도 그대로
- 등록은 관리 회차가 함 (받기 흐름은 무엇을 다시 받을지만 남김)"""
import hmac
import json
import re
import secrets
import sqlite3
import time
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
    "{name} — 파일이나 실행 프로필이 바뀌거나 없어져 안 올림. 등록한 세션에 다시 등록하라고 알림":
        "{name} — not posted: the file or its run profile changed or is gone. The session that registered it was told to register it again",
    "{name} — 파일이나 실행 프로필이 바뀌거나 없어져 안 올림. 등록한 세션은 끝나서 dispatcher 에게 다시 등록해 달라고 알림":
        "{name} — not posted: the file or its run profile changed or is gone, and the session that registered it has ended. "
        "The dispatcher was asked to register it again",
    "{name} — 파일이나 실행 프로필이 바뀌거나 없어져 안 올림. 알릴 세션이 없음 → 필요하면 다시 등록해 달라고 부탁하기":
        "{name} — not posted: the file or its run profile changed or is gone, and there is no session to tell → ask for it to be registered again if still needed",
    "{name} — 지금은 못 올림: {why}": "{name} — cannot be posted now: {why}",
    "⏳ 열린 요청 {n}건을 먼저 처리한 뒤 다시 받기 (한 번에 {max}건까지)":
        "⏳ handle the {n} open requests first, then get these again (at most {max} at a time)",
    "🔁 {n}건 중 {now}건 먼저 다시 올리는 중 (한 번에 {max}건까지, 약 {sec}초)":
        "🔁 posting {now} of {n} again first (at most {max} at a time, about {sec}s)",
    "나머지 {n}건은 대기: 한 번에 {max}건까지. 위 요청을 처리한 뒤 다시 받기":
        "{n} more are waiting: at most {max} at a time. Get them again after handling the ones above",
    "사용자가 다시 받음 → 새 요청 #{new} (다시 등록하지 않아도 됨)": "the user asked for it again → new request #{new} (no need to register again)",
    "사용자가 다시 받으려 했지만 파일이나 실행 프로필이 바뀌거나 없어져 안 올림 → 필요하면 다시 등록: {path}":
        "the user asked for it again but the file or its run profile changed or is gone, so it was not posted → register it again if still needed: {path}",
    "다시 받을 만료된 요청 없음": "no expired requests to get again",
    "⌛ 안내를 닫음. 다시 받으려면 입력: `/run again`": "⌛ notice closed. To get them again, type `/run again`",
    "⌛ 다시 받을 만료된 요청 없음": "⌛ no expired requests left",
    "이미 처리됐거나 바뀐 버튼": "the button was already used or changed",
    "버튼이 바뀜 — 봇 토큰 유출 의심": "the button was altered — the bot token may have leaked",
    "⌛ 만료된 요청 {n}건 — 다시 받기: `/run again`": "⌛ {n} expired requests — get them again: `/run again`",
    "오늘 {at}": "today {at}", "어제 {at}": "yesterday {at}", "{when} ({n}시간 전)": "{when} ({n}h ago)",
    "⚠️ 만든 지 {h}시간이 넘음 — 그 뒤에 상황이 바뀌었을 수 있음. 하나씩 확인한 뒤 받기:":
        "⚠️ Made more than {h} hours ago — things may have changed since. Check and get them one by one:",
    "{when} 에 만든 요청": "Request made {when}",
    "만든 지 {h}시간이 넘어 그 뒤에 상황이 바뀌었을 수 있음 (이미 끝났거나 새 요청으로 바뀐 일일 수 있음). 등록한 쪽에도 아직 필요한지 알림":
        "It is more than {h} hours old, so things may have changed since (the work may be done, or replaced by a newer request). "
        "Whoever registered it is told too, so they can withdraw it",
    "아직 필요한 요청이면 [⚠️ 그래도 다시 받기]": "If you still need it, press [⚠️ Get it anyway]",
    "아직 필요한 요청이면 {min}분 안에 한 번 더 입력:": "If you still need it, type this once more within {min} minutes:",
    "⚠️ 그래도 다시 받기": "⚠️ Get it anyway", "돌아가기": "Back",
    "만든 지 오래된 요청 — 한 번 더 확인": "an old request — confirm once more",
    "만든 지 {h}시간 넘은 요청 {n}건은 안내 글에서 하나씩 확인한 뒤 받기": "{n} requests are more than {h} hours old: check and get them one by one in the notice",
    "다시 받을 수 있는 요청이 아님 — 목록: `/run`": "that request cannot be got again — list: `/run`",
    "{name} — 더는 필요 없다고 거둔 요청이라 다시 올리지 않음 (거둔 쪽: {who})":
        "{name} — not posted again: it was withdrawn as no longer needed (by {who})",
    "거둔 요청 (다시 받을 수 없음):": "Withdrawn (cannot be got again):",
    "· `{name}` — 거둔 쪽: {who}": "· `{name}` — by {who}",
    "사용자": "you", "알 수 없음 (이름을 적지 않음)": "unknown (no name given)", "알 수 없음 (스스로 적은 값: {said})": "unknown (self-reported: {said})",
    "… 그 밖에 {n}건 (오래됨, 하나씩 `/run again <ID>`): {ids}": "… and {n} more old ones (one at a time, `/run again <ID>`): {ids}",
    "세션·CLI 에서 거둠": "withdrawn from a session or the CLI",
    "세션·CLI 에서 거둠 (거둔 쪽이 적은 이유: {why})": "withdrawn from a session or the CLI (reason given by whoever withdrew it: {why})",
    "만료된 이 요청을 거둠: {why} → 사용자가 다시 받을 수 없음. 기다리지 말 것, 아직 필요하면 다시 등록하기 전에 사용자에게 물을 것":
        "this expired request was withdrawn: {why} → the user can no longer get it again. Do not wait for it. If it is still needed, "
        "ask the user before registering it again",
    "이 세션 이름으로 거둠: {why} → 직접 거뒀으면 할 일 없음 (새로 등록한 요청은 그대로). 거둔 적이 없으면 사용자에게 알릴 것":
        "withdrawn in this session's name: {why} → nothing to do if you did it (a newly registered request stays open). If you did not, tell the user",
    "사용자가 거둠: {why} → 같은 스크립트를 다시 등록하지 말고, 다른 방법을 찾거나 사용자에게 물을 것":
        "withdrawn by the user: {why} → do not register the same script again; find another way or ask the user",
    "사용자가 {when} 에 만든 이 요청을 다시 받으려 함 → 이미 끝났거나 새 요청으로 바뀌었으면 바로 거두기: `stoner run cancel {id}`. 아직 필요하면 그대로 둠":
        "the user is about to get this request again (made {when}) → if it is done or replaced by a newer one, withdraw it now: "
        "`stoner run cancel {id}`. If it is still needed, do nothing",
    "🔁 listen 이 다시 시작돼 새로 올림 (파일을 새로 읽었으니 내용을 다시 확인) — 처음 만든 때: {when}":
        "🔁 Posted again because listen restarted (the file was read again, so check the content again) — first made {when}",
    "listen 이 다시 시작돼 코드가 사라졌고 다시 올리지 못함: {why} → 아직 필요하면 다시 등록 (사용자가 먼저 `/run again` 으로 받으면 안 해도 됨)":
        "listen restarted, the code is gone and it could not be posted again: {why} → register it again if still needed "
        "(not needed if the user gets it with `/run again` first)",
    "앞 글의 코드라면: listen 이 다시 시작돼 무효 → 새로 올린 글의 새 코드로 입력해 주세요":
        "If the code is from an earlier post: listen restarted, so it no longer works → type the new code from the newer post",
    "앞 글의 코드라면: listen 이 다시 시작돼 무효 → 새 글이 올라오면 새 코드로 입력해 주세요":
        "If the code is from an earlier post: listen restarted, so it no longer works → type the new code when the new post appears",
    "사용자가 다시 받으려 했지만 올리지 못함": "the user tried to get it again, but it could not be posted",
    "열린 요청이 이미 {max}건": "there are already {max} open requests", "원격 실행이 꺼짐": "remote runs are off",
    "그 사이 시간이 많이 지남": "too much time had passed",
    "같은 파일로 더 나중에 등록한 요청이 있거나 다시 받을 수 있는 시간이 지남": "there is a newer request for the same file, or it can no longer be got again",
    "listen 이 다시 시작돼 다시 올림 → 새 요청 #{new} (다시 등록하지 않아도 됨)": "listen restarted, so it was posted again → new request #{new} (no need to register again)",
    "listen 이 다시 시작돼 다시 올리려 했지만 파일이나 실행 프로필이 바뀌거나 없어져 안 올림 → 필요하면 다시 등록: {path}":
        "listen restarted, but the file or its run profile changed or is gone, so it was not posted again → register it again if still needed: {path}",
    "🔁 다시 받은 요청 — 처음 만든 때: {when}": "🔁 Requested again — first made {when}",
    "⚠️ 그 뒤에 상황이 바뀌었을 수 있음 — 아직 필요한지 확인": "⚠️ Things may have changed since — check that it is still needed",
}
t = i18n.translator(_EN)

WINDOW = 86400.0            # 이보다 오래전에 만료된 것은 안 보여 줌
SKIPPED = "skipped"
DROPPED = "by:"             # SKIP_KIND 기록의 tried 가 이것으로 시작하면 거둔 요청 (뒤는 거둔 쪽)
OLD_SEC = 6 * 3600.0        # 처음 만든 지 이보다 오래된 요청은 한 번 더 확인받음
REMIND_SEC = 3600.0         # 같은 요청을 이만큼 뒤에 또 다시 받으려 하면 등록한 쪽에 다시 알림
CONFIRM_SEC = 600.0         # 그 확인을 기다리는 시간. 지나면 목록으로 돌아감
RETRY_SEC = 60.0            # 안내 글을 못 올렸으면(대화 인원·채널 오류) 이만큼 뒤에 다시
SHOWN_MAX = 20              # 안내 글에 보이는 줄 수
SKIP_KIND = "run-again-skip"  # watchdog 기록 종류: 파일이나 실행 프로필이 바뀌거나 없어져 다시 올릴 수 없는 요청
HIDE_KIND = "run-again-hide"  # 안내를 닫은 요청: 안내 글에는 안 나오지만 `/run again` 으로는 받을 수 있음
ORIGIN_KIND = "run-again-origin"  # 다시 받은 요청 → 'tried' 에 '<처음 만든 때>:<처음 유효 시간>:<앞 요청 ID>' (또 만료돼도 나이를 처음부터 셈)
AUTO_MAX = 2                # listen 재시작 뒤 저절로 다시 올리는 횟수 (연달아 죽을 때 대화가 도배되지 않게)
AUTO_LEFT = 600.0           # 만료까지 이만큼도 안 남았으면 저절로 올릴 계획을 세우지 않음 (한 건씩 올려 마지막 것은 1분쯤 늦음)
AUTO_POST = 300.0           # 올리는 순간에도 이만큼은 남아야 함 (맥이 잠들었다 깨는 등)
AUTO_KIND = "run-again-auto"  # 저절로 다시 올릴 계획 (닫을 때 같은 트랜잭션으로 적음)
PACE_SEC = 15.0             # 한 건씩 올리는 간격: 한 건이 글 4~6개라 한꺼번에 올리면 채널 전송 한도에 걸리고 다른 회신도 늦어짐


@dataclass
class Card:
    id: str
    nonce: str = field(repr=False)
    thread_ref: str
    external_id: str
    ids: tuple[str, ...]
    shown: str = field(repr=False)
    text: str = ""
    items: tuple[str, ...] = ()     # 한 건씩 받는 버튼의 요청 (버튼 y<순서>)
    asking: str | None = None       # 오래된 요청을 한 번 더 확인받는 중
    asked_at: float = 0.0
    first: tuple[str, str] | None = field(default=None, repr=False)  # 확인 단계로 넘어가기 전의 (nonce, 버튼 모양)


_card: Card | None = None
_wanted: list[str] = []     # 사용자가 다시 받겠다고 한 요청 (관리 회차가 하나씩 등록)
_notes: list[str] = []      # 안 올린 것의 이유 (다 올린 뒤 글 하나로)
_typed: dict[str, tuple[float, str]] = {}  # `/run again <ID>` 로 한 번 입력한 오래된 요청 → (그 시각, 그 채널 글)
_ask: list[str] = []        # 등록한 쪽에 아직 필요한지 알릴 요청 (관리 회차가 보냄)
_asked: dict[str, float] = {}  # 알린 요청 → 그 시각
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
        _typed.clear()
        _ask.clear()
        _asked.clear()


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


def _origin(conn, run_id: str) -> tuple[float, float | None] | None:
    """(처음 만든 때, 처음 유효 시간). 다시 받은 요청이 아니거나 기록이 이상하면 None."""
    got = conn.execute("SELECT tried FROM watchdog WHERE kind = ? AND ref = ?", (ORIGIN_KIND, run_id)).fetchone()
    m = re.fullmatch(r"(\d{1,12}(?:\.\d+)?):(?:(\d{1,6}(?:\.\d+)?):)?[0-9a-f]{6}", got[0]) if got and isinstance(got[0], str) else None
    return (float(m[1]), float(m[2]) if m[2] else None) if m else None


def _life(conn, row: dict) -> float:
    """등록할 때의 유효 시간. 재시작 뒤 저절로 올린 요청은 남은 시간만 받았으므로 처음 것을 씀 (설정보다 길게는 안 됨: userrun.request)."""
    got = _origin(conn, row["id"])
    return got[1] if got and got[1] else row["expires_at"] - row["created_at"]


def made(conn, row: dict) -> float:
    """처음 만든 때. 다시 받은 요청이면 앞 요청의 것. 기록이 이상하면 이 요청의 것 (늘 더 오래된 쪽이라 새것처럼 꾸밀 수 없음)."""
    got = _origin(conn, row["id"])
    return min(row["created_at"], got[0]) if got else row["created_at"]


def _when(ts: float, now: float) -> str:
    """'어제 22:51 (13시간 전)'. 한 시간이 안 됐으면 시각만 (안내 글을 1분마다 고치지 않게)."""
    day = [time.strftime("%Y-%m-%d", time.localtime(x)) for x in (ts, now, now - 86400)]
    at = time.strftime("%H:%M", time.localtime(ts))
    when = t("오늘 {at}", at=at) if day[0] == day[1] else t("어제 {at}", at=at) if day[0] == day[2] \
        else time.strftime("%m-%d %H:%M", time.localtime(ts))
    hours = int((now - ts) // 3600)
    return t("{when} ({n}시간 전)", when=when, n=hours) if hours >= 1 else when


def _old(conn, row: dict, now: float) -> bool:
    return now - made(conn, row) > OLD_SEC


def _reposts(conn, run_id: str) -> int:
    """listen 재시작 때문에 저절로 다시 올린 횟수 (사용자가 다시 받으면 0 부터)."""
    got = conn.execute("SELECT attempts FROM watchdog WHERE kind = ? AND ref = ?", (ORIGIN_KIND, run_id)).fetchone()
    return got[0] if got and isinstance(got[0], int) else 0


def can_repost(conn, row: dict, now: float, left: float = AUTO_LEFT) -> bool:
    """listen 이 다시 떠 코드가 사라진 요청을 사용자가 누르지 않아도 다시 올릴지. 남은 시간이 짧거나, 오래됐거나(한 번 더 확인받아야 함),
    listen 이 연달아 다시 떠 여러 번 올린 요청은 /run again 으로만."""
    return row["expires_at"] - now >= left and not _old(conn, row, now) and 0 <= _reposts(conn, row["id"]) < AUTO_MAX


def plan(conn, run_id: str, now: float) -> None:
    """저절로 다시 올릴 계획. 요청을 닫는 트랜잭션 안에서 부름."""
    _mark(conn, AUTO_KIND, [run_id], now)


def _planned(conn) -> list[str]:
    return [r[0] for r in conn.execute("SELECT ref FROM watchdog WHERE kind = ? AND attempts = 0 ORDER BY since, rowid", (AUTO_KIND,))]


def _take(conn, ids, now: float) -> None:
    """계획했던 것을 사용자가 직접 받음: 보통의 다시 받기로 올리되, 못 올리면 기다리는 세션에 알리게 줄은 남김."""
    conn.executemany("UPDATE watchdog SET attempts = 1, since = ? WHERE kind = ? AND ref = ?", [(now, AUTO_KIND, i) for i in ids])


def _taken(conn, before: float | None = None) -> list[str]:
    return [r[0] for r in conn.execute("SELECT ref FROM watchdog WHERE kind = ? AND attempts > 0 AND since < ?",
                                       (AUTO_KIND, float("inf") if before is None else before))]


def _unplan(conn, ids) -> None:
    conn.executemany("DELETE FROM watchdog WHERE kind = ? AND ref = ?", [(AUTO_KIND, i) for i in ids])


def code_hint(conn) -> str | None:
    """맞지 않는 코드를 입력했을 때 덧붙일 말: listen 이 다시 떠 새 코드로 다시 올린 (또는 곧 올릴) 요청이 있으면. 어느 코드가 옛 것인지는
    모름 (코드는 메모리에만 두므로) → 옛 글의 코드라고 단정하지 않음."""
    from stoner import userrun
    rows = userrun._rows(conn, "state IN ('requested', 'announced')")
    # 아직 닫지 않은 옛 글, 다시 올릴 계획, 등록했지만 글이 아직 안 올라간 것
    if _planned(conn) or any(r["boot"] != userrun.BOOT if r["state"] == "announced" else _reposts(conn, r["id"]) for r in rows):
        return t("앞 글의 코드라면: listen 이 다시 시작돼 무효 → 새 글이 올라오면 새 코드로 입력해 주세요")
    if any(_reposts(conn, r["id"]) for r in rows):
        return t("앞 글의 코드라면: listen 이 다시 시작돼 무효 → 새로 올린 글의 새 코드로 입력해 주세요")
    return None


def _give_up(conn, run_id: str, now: float, why: str, log) -> None:
    """저절로 다시 올리기를 그만둠 → '곧 다시 올림' 이라고 들은 세션이 기다리지 않게 깨워 알림."""
    from stoner import userrun
    rows = userrun._rows(conn, "id = ?", (run_id,))
    target = userrun.reader(conn, rows[0]["requester"]) if rows else None
    with conn:
        _unplan(conn, [run_id])
        if target:
            userrun._tell(conn, target, run_id, t("listen 이 다시 시작돼 코드가 사라졌고 다시 올리지 못함: {why} → 아직 필요하면 다시 등록 "
                                                  "(사용자가 먼저 `/run again` 으로 받으면 안 해도 됨)", why=why), now, wake=True)
    log(f"run #{run_id} 다시 올리지 않음: {why}")


def origin_lines(conn, row: dict, now: float) -> list[str]:
    """새 승인 글 머리에 붙일 줄: 다시 받은 요청이면 처음 만든 때."""
    first = made(conn, row)
    if first >= row["created_at"]:
        return []
    out = [t("🔁 listen 이 다시 시작돼 새로 올림 (파일을 새로 읽었으니 내용을 다시 확인) — 처음 만든 때: {when}", when=_when(first, now)) if _reposts(conn, row["id"])
           else t("🔁 다시 받은 요청 — 처음 만든 때: {when}", when=_when(first, now))]
    return out + [t("⚠️ 그 뒤에 상황이 바뀌었을 수 있음 — 아직 필요한지 확인")] if now - first > OLD_SEC else out


def drop(conn, run_id: str, now: float, by: str, why: str | None = None, source: str = "cli", refused: bool = False) -> list[str]:
    """더는 필요 없는 요청을 거둠 (누구나: 줄이는 쪽이라 안전). 열려 있으면 취소하고, 실행되지 않고 끝났으면 다시 받을 수 없게 함.
    사용자가 이미 다시 받았으면 그 새 요청도. 거둔 ID 들 (없으면 빈 목록). 커밋은 부른 쪽."""
    from stoner import userrun
    run_id = run_id.lstrip("#")
    if source == "cli":  # 등록한 세션에 stoner 이름으로 가므로 누가 적은 글인지 밝힘
        why = t("세션·CLI 에서 거둠 (거둔 쪽이 적은 이유: {why})", why=why) if why else t("세션·CLI 에서 거둠")
    again = {r["id"]: r["requester"] for r in expired(conn, now, hidden=True)}
    todo, seen, out = [run_id], set(), []
    while todo:
        rid = todo.pop()
        if rid in seen or not re.fullmatch(r"[0-9a-f]{6}", rid):
            continue
        seen.add(rid)
        todo += [r[0] for r in conn.execute("SELECT ref FROM watchdog WHERE kind = ? AND tried LIKE ?", (ORIGIN_KIND, f"%:{rid}"))]
        who = again.get(rid) or next((r["requester"] for r in userrun._rows(conn, "id = ?", (rid,))), None)
        # 등록한 세션(이어받은 세션도)이 거뒀다고 적혀 있으면: 확인된 값이 아니라 알리기는 하되, 새로 등록한 것까지 취소된 줄 알거나 사용자에게
        # 묻게 하지 않고 깨우지도 않음
        own = None if refused or who is None or by not in (who, store.resolve_session(conn, who)) else t(
            "이 세션 이름으로 거둠: {why} → 직접 거뒀으면 할 일 없음 (새로 등록한 요청은 그대로). 거둔 적이 없으면 사용자에게 알릴 것", why=why)
        if userrun.cancel(conn, rid, now, why, tell=True, source=source, refused=refused, told=own, wake=own is None):
            out.append(rid)
        elif rid in again:
            _unplan(conn, [rid])
            conn.execute("INSERT OR REPLACE INTO watchdog (kind, ref, since, attempts, alerted_at, tried) VALUES (?, ?, ?, 0, ?, ?)",
                         (SKIP_KIND, rid, now, now, f"{DROPPED}{'user' if refused else 'terminal' if by == 'user' else by}"))
            userrun._event(conn, now, rid, "withdrawn", source=source, by=by, why=why)
            if who:  # '사용자가 다시 받을 수 있으니 기다리라' 고 알려 둔 세션이 계속 기다리지 않게. 거둔 쪽이 자기라고 적혀 있어도 확인된 값이 아니므로 늘 알림
                userrun._tell(conn, who, rid, own or (t("사용자가 거둠: {why} → 같은 스크립트를 다시 등록하지 말고, 다른 방법을 찾거나 사용자에게 물을 것", why=why)
                              if refused else t("만료된 이 요청을 거둠: {why} → 사용자가 다시 받을 수 없음. 기다리지 말 것, 아직 필요하면 다시 등록하기 전에 사용자에게 물을 것", why=why)),
                              now, wake=own is None)
            out.append(rid)
    return out


def _dropped(conn, run_id: str) -> str | None:
    """거둔 쪽: user(승인 대화에서 거둠, 확인됨) · 그 밖은 명령에 스스로 적은 값 (안 적었으면 terminal). 거두지 않았으면 None."""
    got = conn.execute("SELECT tried FROM watchdog WHERE kind = ? AND ref = ? AND tried LIKE ?", (SKIP_KIND, run_id, f"{DROPPED}%")).fetchone()
    return got[0][len(DROPPED):] if got and isinstance(got[0], str) else None


def _who(conn, by: str) -> str:
    from stoner import ingress, userrun
    if by == "user":  # 승인 대화에서 온 것만 (drop 의 refused)
        return t("사용자")
    # 나머지는 명령에 스스로 적은 값이라 누구인지 단정하지 않음 (다른 세션이 등록한 세션이나 사용자인 척할 수 있음)
    if by == "terminal":
        return t("알 수 없음 (이름을 적지 않음)")
    said = userrun._plain(userrun._clean(ingress._sender_label(conn, by), 60))
    return t("알 수 없음 (스스로 적은 값: {said})", said=said)


def _drop_note(conn, run_id: str) -> str | None:
    """거둔 요청이면 사용자에게 보일 한 줄."""
    from stoner import userrun
    rows = userrun._rows(conn, "id = ?", (run_id,)) if (by := _dropped(conn, run_id)) is not None else []
    return t("{name} — 더는 필요 없다고 거둔 요청이라 다시 올리지 않음 (거둔 쪽: {who})", name=_name(rows[0]),
             who=_who(conn, by)) if rows else None


def _withdrawn_lines(conn, now: float) -> list[str]:
    """안내 글 끝에 붙일 줄: 세션이 거둬 목록에서 빠진 요청과 거둔 쪽 (사용자가 직접 거둔 것은 뺌). 이유 없이 사라진 것처럼 보이지 않게."""
    from stoner import userrun
    out = []
    for (ref,) in conn.execute("SELECT ref FROM watchdog WHERE kind = ? AND tried LIKE ? AND tried != ? AND since > ? ORDER BY since DESC LIMIT 5",
                               (SKIP_KIND, f"{DROPPED}%", f"{DROPPED}user", now - WINDOW)).fetchall():
        for r in userrun._rows(conn, "id = ?", (ref,)):
            out.append(t("· `{name}` — 거둔 쪽: {who}", name=_name(r)[:50], who=_who(conn, _dropped(conn, ref) or "")))
    return [t("거둔 요청 (다시 받을 수 없음):"), *out] if out else []


def _shown(conn, rows: list[dict], now: float) -> list[dict]:
    """안내에 보일 요청. 넘치면 오래된 것부터 (오래된 것은 한 건씩만 받을 수 있고, 나머지는 '모두 다시 받기' 에 들어감)."""
    if len(rows) <= SHOWN_MAX:
        return rows
    old = [r for r in rows if _old(conn, r, now)][:SHOWN_MAX]
    rest = [r for r in rows if not _old(conn, r, now)]
    return old + (rest[-(SHOWN_MAX - len(old)):] if len(old) < SHOWN_MAX else [])


def _name(row: dict) -> str:
    from stoner import userrun
    return userrun._plain(userrun._clean(Path(row["path"]).name, 80))  # DB 값: 줄바꿈·긴 글로 다른 글처럼 꾸미지 못하게


def _line(conn, r: dict, now: float) -> str:
    from stoner import userrun
    return f"· {_when(made(conn, r), now)} `{_name(r)[:50]}` — {userrun._plain(userrun._clean(r['summary'], 60))}"


def _text(conn, rows: list[dict], now: float, button: bool) -> str:
    from stoner import userrun
    shown = _shown(conn, rows, now)
    old = [r for r in shown if _old(conn, r, now)]
    lines = [t("⌛ 실행되지 않고 끝난 요청 {n}건", n=len(rows)), *(_line(conn, r, now) for r in shown if r not in old)]
    if old:
        lines.append(t("⚠️ 만든 지 {h}시간이 넘음 — 그 뒤에 상황이 바뀌었을 수 있음. 하나씩 확인한 뒤 받기:", h=int(OLD_SEC // 3600)))
        lines += [_line(conn, r, now) + ("" if button else f"\n  `/run again {r['id']}`") for r in old]
    hidden = [r for r in rows if r not in shown]
    far = [r["id"] for r in hidden if _old(conn, r, now)]
    if len(hidden) > len(far):
        lines.append(t("… 그 밖에 {n}건", n=len(hidden) - len(far)))
    if far:
        lines.append(t("… 그 밖에 {n}건 (오래됨, 하나씩 `/run again <ID>`): {ids}", n=len(far), ids=" ".join(far[:40])))
    if gone := _withdrawn_lines(conn, now):
        lines += ["", *gone]
    lines += ["", t("다시 받으면 파일을 새로 읽어 내용과 새 코드를 올림. 실행은 그때 따로 승인")]
    if all(_old(conn, r, now) for r in rows):
        return "\n".join(lines)
    return "\n".join([*lines, t("버튼을 누르거나 입력:") if button else t("입력:"), userrun.copyable("/run again")])


def _buttons(conn, rows: list[dict], now: float, base: str) -> tuple[list, tuple[str, ...]]:
    """(버튼 줄들, 한 건씩 받는 버튼의 요청). 첫 줄은 오래되지 않은 것 모두 받기와 닫기."""
    shown = _shown(conn, rows, now)
    old = [r["id"] for r in rows if _old(conn, r, now)]
    fresh = len(rows) - len(old)
    out = [[*([(t("🔁 {n}건 다시 받기", n=fresh), f"{base}:y")] if fresh else []), (t("안내 닫기"), f"{base}:n")]]
    for i, r in enumerate(shown):
        if r["id"] in old or len(rows) > 1:
            out.append([(f"{'⚠️' if r['id'] in old else '🔁'} {_name(r)[:30]} · {_when(made(conn, r), now)}", f"{base}:y{i}")])
    return out, tuple(r["id"] for r in shown)


def _confirm_text(conn, row: dict, now: float) -> str:
    from stoner import userrun
    return "\n".join(["⚠️ " + t("{when} 에 만든 요청", when=_when(made(conn, row), now)),
                      f"`{_name(row)}` — {userrun._plain(userrun._clean(row['summary'], 200))}", "",
                      t("만든 지 {h}시간이 넘어 그 뒤에 상황이 바뀌었을 수 있음 (이미 끝났거나 새 요청으로 바뀐 일일 수 있음). 등록한 쪽에도 아직 필요한지 알림",
                        h=int(OLD_SEC // 3600))])


def _ask_text(conn, row: dict, now: float) -> str:
    return _confirm_text(conn, row, now) + "\n" + t("아직 필요한 요청이면 [⚠️ 그래도 다시 받기]")


def _check_need(run_id: str, now: float) -> None:
    with _lock():
        if not 0 <= now - _asked.get(run_id, -REMIND_SEC) < REMIND_SEC and run_id not in _ask:
            _asked[run_id] = now
            _ask.append(run_id)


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

def again(conn, now: float, run_id: str | None = None, ext: str = ""):
    """ext: 이 입력의 채널 글. DB 가 잠겨 같은 글을 다시 처리해도 두 번 입력한 것으로 치지 않게."""
    from stoner import userrun
    rows = expired(conn, now, hidden=True)
    if run_id is not None:
        row = next((r for r in rows if r["id"] == run_id.lstrip("#")), None)
        if row is None:
            return userrun.Hit(t("다시 받을 수 있는 요청이 아님 — 목록: `/run`"))
        if full := _full(conn, now):
            return userrun.Hit(full)
        with _lock():
            first, seen = _typed.get(row["id"], (None, ""))
        if _old(conn, row, now) and (first is None or not ext or seen == ext or not 0 <= now - first <= CONFIRM_SEC):
            with _lock():
                _typed[row["id"]] = now, ext
            _check_need(row["id"], now)
            return userrun.Hit("\n".join([_confirm_text(conn, row, now),
                                          t("아직 필요한 요청이면 {min}분 안에 한 번 더 입력:", min=int(CONFIRM_SEC // 60)),
                                          userrun.copyable(f"/run again {row['id']}")]))
        conn.execute("DELETE FROM watchdog WHERE kind = ? AND ref = ?", (HIDE_KIND, row["id"]))
        _take(conn, [row["id"]], now)
        _want([row["id"]])
        return userrun.Hit(_posting(conn, 1, now))
    if not rows:
        return userrun.Hit(t("다시 받을 만료된 요청 없음"))
    if full := _full(conn, now):
        return userrun.Hit(full)
    old = [r["id"] for r in rows if _old(conn, r, now)]
    ids = [r["id"] for r in rows if r["id"] not in old]
    later = None
    if old:  # 한꺼번에 받지 않음: 안내 글에서 하나씩 만든 때를 보고 확인
        conn.executemany("DELETE FROM watchdog WHERE kind = ? AND ref = ?", [(HIDE_KIND, i) for i in old])
        repost()
        later = t("만든 지 {h}시간 넘은 요청 {n}건은 안내 글에서 하나씩 확인한 뒤 받기", h=int(OLD_SEC // 3600), n=len(old))
        if not ids:
            return userrun.Hit(later)
    # 닫아 둔 것도 다시 받겠다고 했으므로, 한도를 넘겨 남는 것이 안내 글에 다시 보이게
    conn.executemany("DELETE FROM watchdog WHERE kind = ? AND ref = ?", [(HIDE_KIND, i) for i in ids])
    _take(conn, ids, now)
    _want(ids)
    return userrun.Hit("\n".join(filter(None, (_posting(conn, len(ids), now), later))))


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
        # 확인 글로 못 바꿔 화면에 앞 버튼이 남았을 수 있음 → 앞 버튼은 처음 누른 것처럼 받음 (확인은 건너뛰지 못함: 'Y' 는 안 됨)
        front = bool(card and card.asking and card.first and act != "Y" and hmac.compare_digest(card.first[0], nonce))
        if (card is None or card.id != ref or not front and not hmac.compare_digest(card.nonce, nonce) or not m.reply_to_ext
                or m.reply_to_ext != card.external_id or cfg.chat != card.thread_ref or (act == "Y") > bool(card.asking)
                or act.startswith("y") and card.asking and not front):
            return tap(t("이미 처리됐거나 바뀐 버튼"), m)
        if not userrun.markup_ok(m, card.first[1] if front else card.shown, data):
            return tap(t("버튼이 바뀜 — 봇 토큰 유출 의심"), m)
        again_same = front and act != "y" and act != "n" and card.items[int(act[1:]):int(act[1:]) + 1] == (card.asking,)
        if front and not again_same:
            (card.nonce, card.shown), card.asking, card.first = card.first, None, None
    if act != "n" and (full := _full(conn, now)):
        return userrun.Hit(None, callback=full)  # 버튼은 그대로 둠
    rows = {r["id"]: r for r in expired(conn, now, hidden=True)}
    if again_same and card.asking in rows:  # 같은 요청을 또 누름 → 같은 확인 글 (버튼 값도 그대로라 어느 쪽이 화면에 남아도 됨)
        card.asked_at = now
        return userrun.Hit(None, callback=t("만든 지 오래된 요청 — 한 번 더 확인"), edit=_ask_text(conn, rows[card.asking], now),
                           buttons=[[(label, d) for label, d in line] for line in json.loads(card.shown)])
    if card.asking and (act == "n" or card.asking not in rows or not 0 <= now - card.asked_at <= CONFIRM_SEC):
        repost()  # 목록으로 (지금 상태로 새로 올림)
        with _lock():
            _card = None if _card is card else _card
        if note := _drop_note(conn, card.asking):  # 확인하는 사이에 등록한 쪽이 거둠
            return userrun.Hit(None, callback=note, edit=note)
        gone = act != "n"
        return userrun.Hit(None, callback=t("이미 처리됐거나 바뀐 버튼") if gone else t("돌아가기"),
                           edit=t("⌛ 실행되지 않고 끝난 요청 {n}건", n=len(rows)) + " ↓")
    if act == "y":
        want = [i for i in card.ids if i in rows and not _old(conn, rows[i], now)]
    elif act == "Y":
        want = [card.asking]
    elif act != "n":
        i = int(act[1:])
        want = [x for x in card.items[i:i + 1] if x in rows]
        if want and _old(conn, rows[want[0]], now):
            base = f"{userrun.BUTTON}:e:{card.id}"
            with _lock():
                card.first = card.nonce, card.shown
                card.nonce = userrun.new_nonce()  # 앞 버튼은 무효: 두 번 눌러도 확인을 건너뛰지 못함
                card.asking, card.asked_at = want[0], now
                buttons = [[(t("⚠️ 그래도 다시 받기"), f"{base}:{card.nonce}:Y"), (t("돌아가기"), f"{base}:{card.nonce}:n")]]
                card.shown = userrun.markup_of(buttons)
            _check_need(want[0], now)
            return userrun.Hit(None, callback=t("만든 지 오래된 요청 — 한 번 더 확인"), buttons=buttons,
                               edit=_ask_text(conn, rows[want[0]], now))
    if act != "n" and not want:  # 안내를 올린 뒤에 거뒀거나 6시간을 넘김 → 지금 목록을 다시 보임
        repost()
        return tap(t("이미 처리됐거나 바뀐 버튼"), m)
    if act != "n":
        _take(conn, want, now)
    if act == "n":
        _mark(conn, HIDE_KIND, card.ids, now)  # DB 가 잠겨 실패하면 버튼은 살아 있어 다시 누를 수 있음
    with _lock():
        _card = None if _card is card else _card  # 1회용
    if act == "n":
        return userrun.Hit(None, callback=t("⌛ 안내를 닫음. 다시 받으려면 입력: `/run again`"),
                           edit=t("⌛ 안내를 닫음. 다시 받으려면 입력: `/run again`"))
    _want(want)
    return userrun.Hit(None, callback=t("🔁 다시 올리는 중"), edit=_posting(conn, len(want), now))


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
    note, planned = None, _planned(conn)
    waiting = [*planned, *_taken(conn)]  # 등록한 세션이 결과를 기다리는 것
    if row:
        if _open(conn, now) >= userrun.MAX_PENDING:
            with _lock():
                _wanted.clear()
                if any(i not in planned for i in wanted):  # 사용자가 받으려던 것이 있을 때만 (저절로 올리려던 것은 안내 글에 남음)
                    _notes.append(t("나머지 {n}건은 대기: 한 번에 {max}건까지. 위 요청을 처리한 뒤 다시 받기", n=len(wanted),
                                    max=userrun.MAX_PENDING))
            for i in wanted:
                if i in waiting:
                    _give_up(conn, i, now, t("열린 요청이 이미 {max}건", max=userrun.MAX_PENDING), log)
            return True
        note = _again(conn, cfg, row, now, log, auto=wanted[0] in planned)  # DB 가 잠겼으면 예외 → 다음 회차에 같은 것부터 다시
        _next_at = now + PACE_SEC if note is None else 0.0
    else:
        note = _drop_note(conn, wanted[0])  # 누른 뒤 올리기 전에 거둠
        if wanted[0] in waiting:
            _give_up(conn, wanted[0], now, t("같은 파일로 더 나중에 등록한 요청이 있거나 다시 받을 수 있는 시간이 지남"), log)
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
        return t("{name} — 파일이나 실행 프로필이 바뀌거나 없어져 안 올림. 등록한 세션은 끝나서 dispatcher 에게 다시 등록해 달라고 알림", name=_name(rows[0]))
    if told == "nobody":
        return t("{name} — 파일이나 실행 프로필이 바뀌거나 없어져 안 올림. 알릴 세션이 없음 → 필요하면 다시 등록해 달라고 부탁하기", name=_name(rows[0]))
    return t("{name} — 파일이나 실행 프로필이 바뀌거나 없어져 안 올림. 등록한 세션에 다시 등록하라고 알림", name=_name(rows[0]))


class _Dropped(Exception):
    pass


class _Changed(Exception):
    pass


def _again(conn, cfg, row: dict, now: float, log, auto: bool = False) -> str | None:
    """요청 하나를 새로 등록. 안 올렸으면 사용자에게 보일 이유 (목록에서 뺀 것은 이유를 DB 에 적고 SKIPPED)."""
    from stoner import userrun
    if auto and not can_repost(conn, row, now, AUTO_POST):  # 닫은 뒤 맥이 잠들었거나 DB 가 오래 잠김 → 안내 글로
        _give_up(conn, row["id"], now, t("그 사이 시간이 많이 지남"), log)
        return SKIPPED
    try:
        same = userrun.inspect(cfg, row["path"])[2] == row["sha256"]
    except (ValueError, OSError):
        same = False
    target = userrun.reader(conn, row["requester"])
    ttl = row["expires_at"] - now if auto else _life(conn, row)  # 저절로 올릴 때는 만료를 늘리지 않음

    def changed() -> str:
        live = conn.execute("SELECT 1 FROM agent_session WHERE session_id = ? AND ended_at IS NULL",
                            (store.resolve_session(conn, target),)).fetchone()  # 이어진 세션이 받음. 세션이 아닌 등록자(user)는 못 받음
        note = "nobody" if not live else "session" if target == row["requester"] else "dispatcher"
        with conn:
            _unplan(conn, [row["id"]])
            _mark(conn, SKIP_KIND, [row["id"]], now, note)
            userrun._tell(conn, target, row["id"], t("사용자가 다시 받으려 했지만 파일이나 실행 프로필이 바뀌거나 없어져 안 올림 → 필요하면 다시 등록: {path}",
                                                    path=row["path"]) if not auto
                          else t("listen 이 다시 시작돼 다시 올리려 했지만 파일이나 실행 프로필이 바뀌거나 없어져 안 올림 → 필요하면 다시 등록: {path}", path=row["path"]),
                          now, wake=True)
        log(f"run #{row['id']} again: 파일이 바뀜")
        return SKIPPED

    if not same:
        return changed()
    try:
        with conn:
            new = userrun.request(conn, row["path"], row["summary"], row["requester"], now, tell_output=bool(row["tell_output"]),
                                  profile=row["run_env"], ttl=ttl)
            if _dropped(conn, row["id"]) is not None:  # 파일을 읽는 사이에 거둠 (위 등록이 쓰기 잠금을 잡았으므로 이 뒤로는 못 거둠)
                raise _Dropped
            now_row = userrun._rows(conn, "id = ?", (new,))[0]
            if any(now_row[k] != row[k] for k in ("sha256", "run_env", "run_env_revision", "run_env_digest", "run_env_pins")):
                raise _Changed  # 위에서 본 뒤에 바뀜, 또는 실행 프로필·도우미가 바뀜: '다시 받은 요청' 으로 올리지 않음
            _unplan(conn, [row["id"]])
            conn.execute("INSERT OR REPLACE INTO watchdog (kind, ref, since, attempts, tried) VALUES (?, ?, ?, ?, ?)",
                         (ORIGIN_KIND, new, now, _reposts(conn, row["id"]) + 1 if auto else 0,
                          f"{made(conn, row):.3f}:{_life(conn, row):.3f}:{row['id']}"))
            userrun._tell(conn, target, row["id"],
                          t("사용자가 다시 받음 → 새 요청 #{new} (다시 등록하지 않아도 됨)", new=new) if not auto
                          else t("listen 이 다시 시작돼 다시 올림 → 새 요청 #{new} (다시 등록하지 않아도 됨)", new=new), now)
    except sqlite3.OperationalError:
        raise
    except _Dropped:
        return _drop_note(conn, row["id"])
    except _Changed:
        return changed()
    except Exception as e:  # 지금만 안 되는 이유일 수 있음 (다른 사람 요청을 처리 중인 세션 등) → 목록에 남김
        log(f"run #{row['id']} again: {type(e).__name__}: {e}")
        if auto or row["id"] in _taken(conn):
            _give_up(conn, row["id"], now, str(e), log)
        if auto:
            return SKIPPED
        return t("{name} — 지금은 못 올림: {why}", name=_name(row), why=e)
    log(f"run #{row['id']} again → {new}")
    return None


def _tell_need(conn, now: float) -> None:
    """사용자가 오래된 요청을 다시 받으려 함 → 등록한 세션과 dispatcher 가 거둘 수 있게 알림. 답을 기다리지 않음."""
    from stoner import remote, userrun
    with _lock():
        ids = list(_ask)
    for run_id in ids:
        for row in userrun._rows(conn, "id = ?", (run_id,)):
            to = dict.fromkeys(filter(None, (userrun.reader(conn, row["requester"]), remote.live_dispatcher(conn))))
            with conn:  # DB 가 잠겼으면 예외 → 다음 회차에 다시
                for sid in to:
                    userrun._tell(conn, sid, run_id, t(
                        "사용자가 {when} 에 만든 이 요청을 다시 받으려 함 → 이미 끝났거나 새 요청으로 바뀌었으면 바로 거두기: `stoner run cancel {id}`. 아직 필요하면 그대로 둠",
                        when=_when(made(conn, row), now), id=run_id), now, wake=True)
        with _lock():
            _ask.remove(run_id)


def flush(conn, ch, now: float, log) -> None:
    """한 회차: 다시 등록 → 안내 글을 지금 목록에 맞춤 (바뀐 때만)."""
    global _card, _repost, _held_until
    from stoner import userrun
    cfg, _ = userrun.load(conn, ch.name)
    if cfg is None:
        for i in (*_planned(conn), *_taken(conn)):
            _give_up(conn, i, now, t("원격 실행이 꺼짐"), log)
        with _lock():
            _card = None
            _wanted.clear()
            _notes.clear()
        return
    _tell_need(conn, now)
    with _lock():
        card = _card
    if card and card.asking and card.thread_ref == cfg.chat and (note := _drop_note(conn, card.asking)):
        # 확인을 기다리는 사이에 등록한 쪽이 거둠 → 목록이 그냥 사라지지 않고 이유가 그 자리에 남음
        if (edit := getattr(ch, "edit_message", None)) and _try(lambda: edit(cfg.chat, card.external_id, note), log):
            with _lock():
                _card = None if _card is card else _card
        else:
            with _lock():
                _notes.append(note)
                card.asking = None
    if ids := _planned(conn):  # 이번에 닫은 것과, 다 올리기 전에 listen 이 또 다시 떠 남은 것
        _want(ids)
    for i in _taken(conn, now - RETRY_SEC):  # 사용자가 받은 뒤 올리기 전에 listen 이 또 다시 떠 잊은 것
        with _lock():
            lost = i not in _wanted
        if lost:
            _give_up(conn, i, now, t("사용자가 다시 받으려 했지만 올리지 못함"), log)
    if _register(conn, ch, cfg, now, log):
        return  # 다 올린 뒤에 안내 글을 맞춤
    rows = expired(conn, now)
    ids = tuple(r["id"] for r in rows)
    use_buttons = bool(getattr(ch, "send_buttons", None)) and userrun.buttons_on(conn)
    text = _text(conn, rows, now, use_buttons)
    with _lock():
        card, fresh = _card, _repost
        asked = card.asking if card else None
        asking = card and card.asking in ids and 0 <= now - card.asked_at <= CONFIRM_SEC  # 확인을 기다리는 글은 덮지 않음
        same = card and card.ids == ids and card.text == text and not card.asking
        if (asking or same) and not fresh or now < _held_until <= now + RETRY_SEC:
            return
        _held_until = now + RETRY_SEC  # 아래에서 끝까지 가면 풀림
    # 글 위치는 메모리에만 둠: DB 에 두면 다른 프로세스가 그 값을 바꿔 승인 글의 스크립트 내용을 이 안내로 덮게 할 수 있음.
    # listen 이 다시 뜨면 새 글 하나 (옛 글의 버튼은 무효, `/run again` 은 그대로 됨)
    old = card.external_id if card and card.thread_ref == cfg.chat else None
    edit = getattr(ch, "edit_message", None)
    if not rows:
        if old and edit:
            _try(lambda: edit(cfg.chat, old, "\n".join([t("⌛ 다시 받을 만료된 요청 없음"), *_withdrawn_lines(conn, now)])), log)
        _save(None)
        _repost = False
        _held_until = 0.0
        return
    if userrun.crowd(ch, cfg.chat):  # 다른 사람이 있는 대화에는 파일 이름을 올리지 않음
        return
    card_id, nonce = secrets.token_hex(3), userrun.new_nonce()
    base = f"{userrun.BUTTON}:e:{card_id}:{nonce}"
    buttons, items = _buttons(conn, rows, now, base) if use_buttons else (None, ())
    if old and edit and not fresh:
        done = _try(lambda: edit(cfg.chat, old, text, buttons) if buttons else edit(cfg.chat, old, text), log)
        if not done and card.ids == ids and not card.asking:  # 'n시간 전' 만 바뀐 것 → 새 글로 울리지 않고 잠시 뒤 다시 고침
            return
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
        with _lock():
            pressed = _card is card and card is not None and card.asking != asked  # 고치는 사이에 누름: 화면의 버튼과 맞지 않음
        _save(None if pressed else Card(card_id, nonce, cfg.chat, ext, ids, userrun.markup_of(buttons), text, items))
        _repost = pressed  # 올라간 뒤에만 (실패했으면 잠시 뒤 다시)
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
