"""메시지 배달·깨우기 기록 조회 (stoner log --msg · --delivery · --file). DB 와 stoner 로그만 읽음.

dispatcher 가 ~/.stoner 의 DB·로그 파일을 직접 열지 않고도 보낸 메시지가 어디까지 갔는지 보게 함:
누가 언제 어떤 어댑터로 가져갔는지(delivery)·확인(ack), 받는 세션 상태(생존·깨우기 대기자), 감시의 깨우기 시도(watchdog),
채널·agentnet 발송(outbound), 답장·넘긴 메시지. 로그는 이름으로만 고르고(경로 못 줌) 비밀값 모양은 가려서 보여 줌.
"""
import re
import sqlite3
import time
from pathlib import Path

from stoner import i18n, lineage, mailbox, store, watchdog
from stoner.channels import redact

_EN = {
    "메시지 #{id} 없음": "no message #{id}",
    "메시지 없음": "no messages",
    "만료 {when}": "expires {when}", "만료됨 {when}": "expired {when}",
    "채널에서 받음: {channel} {ext} ({when})": "received from channel: {channel} {ext} ({when})",
    "답장 대상: #{id}": "reply to: #{id}",
    "경고: 받는 이 0명": "warning: zero recipients",
    "받는 세션": "recipient",
    "살아 있음": "alive", "종료됨": "ended", "기록 없는 세션": "unknown session",
    "띄웠지만 아직 시작 안 함 ({ago}째)": "started by stoner but has not begun ({ago})",
    "시작 못 함을 알림 {when}": "alerted: has not begun {when}",
    "{new} 로 이어짐": "continued in {new}",
    "마지막 활동 {ago} 전": "last activity {ago} ago",
    "깨우기 대기자 있음 ({when} 까지)": "wake waiter present (until {when})",
    "깨우기 대기자 없음": "no wake waiter",
    "배달": "delivery", "확인(ack) {when}": "acked {when}", "확인 안 함": "not acked",
    "아직 안 가져감 ({ago}째)": "not picked up yet ({ago})",
    "이유: {reason}": "reason: {reason}",
    "event 는 쉬는 세션을 깨우지 않음 (다음 활동 때 전달)": "an event does not wake an idle session (delivered on its next activity)",
    "보낸 세션 자신에게는 전달 안 함": "not delivered to the sending session itself",
    "만료돼 전달 안 됨": "expired undelivered",
    "가져간 세션 없음": "no session has picked it up",
    "맡은 세션 없음 — 정해지면 그 세션 주소로 바뀜": "no session holds the role — becomes that session's address once assigned",
    "발송": "send", "대기 — stoner listen 이 아직 처리 전": "queued — stoner listen has not handled it yet",
    "내 Slack DM 의 [보내기] 를 눌러야 나감 (아직 안 누름)": "goes out only after you press [Send] in your Slack DM (not pressed yet)",
    "[보내기] 누름 — 다음 listen 회차에 보냄": "[Send] pressed — sent on the next listen round",
    "relay 로 보냄 — 받는 사람이 [승인] 해야 그 사람 dispatcher 로 감 (24시간 안에 안 하면 relay 가 자동 거절하고 Slack 으로 알림)":
        "handed to the relay — reaches the recipient's dispatcher only after they press [Approve] (declined automatically "
        "after 24 hours, with a Slack notice)",
    "[취소] 누름 — 안 보냄": "[Cancel] pressed — not sent",
    "[보내기] 를 안 누른 채 만료 — 안 보냄": "expired before [Send] was pressed — not sent",
    "시도 {n}회": "{n} attempt(s)", "자세히: stoner net status {id}": "details: stoner net status {id}",
    "감시": "watchdog",
    "이 세션을 깨우기 {n}회 (마지막 {when})": "{n} wake attempt(s) for this session (last {when})", "한 일: {tried}": "tried: {tried}",
    "못 깨웠다고 알림 {when}": "alerted: could not wake it {when}",
    "받고 확인 없음 알림 {when}": "alerted: delivered but no ack {when}",
    "확인 창에서 멈춘 것을 알림 {when}": "alerted: stopped at a prompt {when}",
    "답장": "reply", "넘김": "handed on", "알림": "alert",
    "로그": "log",
    "배달 +{lag}": "delivered +{lag}", "확인": "acked",
    "안 가져감 {ago}째": "not picked up for {ago}", "깨우기 {n}회": "{n} wake(s)", "알림 보냄": "alerted",
    "{n}세션이 가져감": "picked up by {n} session(s)", "맡은 세션 없음": "no session holds the role",
    "대기": "queued", "만료": "expired",
    "모르는 로그: {name} ({names})": "unknown log: {name} ({names})",
    "로그 없음: {name}": "no such log yet: {name}",
    "맞는 줄 없음": "no matching lines",
}
t = i18n.translator(_EN)

LOGS = ("listen", "watchdog", "dispatcher", "sync", "report", "hook-errors", "auto-allow", "waittab")
TAIL_BYTES = 2 * 1024 * 1024    # 로그 끝에서 이만큼만 읽음
LOG_HITS = 5
PREVIEW = 80


def _when(ts: float | None, sec: bool = False) -> str:
    return time.strftime("%m-%d %H:%M:%S" if sec else "%m-%d %H:%M", time.localtime(ts)) if ts else "-"


def _who(sender: str) -> str:
    return sender if sender.startswith(mailbox.EXTERNAL_PREFIX) else sender[:8]


_LONG_HEX = re.compile(r"0x([0-9a-fA-F]{4})[0-9a-fA-F]{32,}([0-9a-fA-F]{4})")


def _addr(to_type: str, to_value: str | None, full: bool = False) -> str:
    """full 이 아니면 한 줄 목록용으로 줄임: 세션 ID 앞 8자, agentRef 의 주소는 앞뒤 4자, 긴 경로는 끝부분."""
    if not to_value:
        return to_type
    if not full:
        to_value = to_value[:8] if to_type == "session" else _LONG_HEX.sub(r"0x\1…\2", to_value)
        to_value = to_value if len(to_value) <= 40 else "…" + to_value[-39:]
    return f"{to_type}:{to_value}"


def _alive(conn, s: watchdog.Session, live) -> bool:
    return store.is_live(live, store.live_ids(conn, live), s.agent, s.session_id, s.ended_at, s.pid)


def _live(live):
    if live is None:
        from stoner import agents
        live = agents.live_sessions()
    return live


def _busy_text(conn, s: watchdog.Session, now: float) -> str | None:
    """쉬는 중이 아니면 그 상태: 확인·질문 창에서 멈춤 (답해야 받음), 아니면 열린 턴."""
    if watchdog.dialog_wait(conn, s.session_id, lambda: watchdog._claude_screen(
            s, store.session_in_herdr(conn, s.session_id), watchdog.locate_surface)):
        return watchdog.t("확인 창에서 멈춤 — 그 탭에서 답하면 메시지를 받음")
    return watchdog.turn_open(conn, s, now)


def _session_line(conn, sid: str, now: float, live) -> tuple[str, watchdog.Session | None, bool]:
    s = watchdog.load_session(conn, sid)
    if not s:
        spawned = conn.execute("SELECT COALESCE(title, ''), spawned_at FROM spawned_work WHERE session_id = ?", (sid,)).fetchone()
        if spawned:  # 시작 창에 멈추면 hook 이 안 돌아 세션 기록이 없음 (unstarted.py)
            name = f"{spawned[0]} ({sid[:8]})" if spawned[0] else sid[:8]
            return f"{name} — " + t("띄웠지만 아직 시작 안 함 ({ago}째)", ago=watchdog._ago(max(0, now - spawned[1]))), None, False
        return f"{sid[:8]} — {t('기록 없는 세션')}", None, False
    alive = _alive(conn, s, live)
    parts = [t("살아 있음") if alive else t("종료됨"), t("마지막 활동 {ago} 전", ago=watchdog._ago(now - s.last_seen_at))]
    if s.continued_in:
        parts.append(t("{new} 로 이어짐", new=s.continued_in[:8]))
    if s.agent == "claude":
        parts.append(t("깨우기 대기자 있음 ({when} 까지)", when=_when(s.waiter_until)) if s.waiter_live(now)
                     else (alive and _busy_text(conn, s, now)) or t("깨우기 대기자 없음"))
    return f"{s.name} ({s.agent}) — " + " · ".join(parts), s, alive


def _watch_lines(conn, refs: list[str]) -> list[str]:
    out = []
    marks = ",".join("?" * len(refs))
    for kind, since, attempts, attempt_at, alerted_at, tried in conn.execute(
            f"SELECT kind, since, attempts, attempt_at, alerted_at, tried FROM watchdog WHERE ref IN ({marks}) "
            "ORDER BY since", refs):
        if kind == "wake":
            parts = [t("이 세션을 깨우기 {n}회 (마지막 {when})", n=attempts, when=_when(attempt_at, True))]
            if tried:
                parts.append(t("한 일: {tried}", tried=tried))
            if alerted_at:
                parts.append(t("못 깨웠다고 알림 {when}", when=_when(alerted_at, True)))
        elif kind == "stall":
            parts = [t("받고 확인 없음 알림 {when}", when=_when(alerted_at, True))]
        elif kind == "unstarted":
            parts = [t("시작 못 함을 알림 {when}", when=_when(alerted_at, True))]
            if tried:
                parts.append(t("이유: {reason}", reason=tried))
        elif kind == "approval-wait":
            parts = [t("확인 창에서 멈춘 것을 알림 {when}", when=_when(alerted_at, True))]
        else:
            continue  # 다른 감시(할 일·디스패처 등)의 내부 기록: 이 메시지의 배달과 무관
        out.append(f"  {t('감시')}  " + " · ".join(parts))
    return out


_PEER_STATUS = {
    "confirm": "내 Slack DM 의 [보내기] 를 눌러야 나감 (아직 안 누름)",
    "approved": "[보내기] 누름 — 다음 listen 회차에 보냄",
    "sent": "relay 로 보냄 — 받는 사람이 [승인] 해야 그 사람 dispatcher 로 감 (24시간 안에 안 하면 relay 가 자동 거절하고 Slack 으로 알림)",
    "canceled": "[취소] 누름 — 안 보냄",
    "expired": "[보내기] 를 안 누른 채 만료 — 안 보냄",
}


def _outbound_line(conn, m: mailbox.Message) -> str:
    row = conn.execute("SELECT channel, status, attempts, error, updated_at, external_id FROM outbound "
                       "WHERE message_id = ?", (m.id,)).fetchone()
    if not row:
        return f"  {t('발송')}  " + t("대기 — stoner listen 이 아직 처리 전")
    channel, status, attempts, error, updated_at, ext = row
    parts = [f"{channel} {status} ({_when(updated_at, True)})"]
    if attempts:
        parts.append(t("시도 {n}회", n=attempts))
    if error:
        parts.append(redact(error))
    if m.to_type == "user" and (note := _PEER_STATUS.get(status)):  # 사람 간 메시지: 상태 뜻 (#258)
        parts.append(t(note))
    if m.to_type == "net":
        if status == "sent" and ext:
            parts.append(f"tx {ext}")
        parts.append(t("자세히: stoner net status {id}", id=m.id))
    return f"  {t('발송')}  " + " · ".join(parts)


def _related(conn, m: mailbox.Message) -> list[str]:
    """이 메시지에 대한 답장(reply_to)과, 이 메시지를 ref 로 달아 넘긴 메시지 (lineage.related 와 같은 행)."""
    out = []
    for mid, kind, state, sender, to_type, to_value, created, reply_to in lineage.related(conn, m.id):
        label = t("알림") if sender == "stoner" else t("답장") if reply_to == m.id else t("넘김")
        out.append(f"  {label}  #{mid} {_when(created, True)} [{kind}/{state}] {_who(sender)} → {_addr(to_type, to_value)}")
    return out


def message(conn: sqlite3.Connection, ref: str, now: float, live=None) -> str | None:
    """메시지 한 건의 배달 기록. 없으면 None."""
    mid = ref.strip().lstrip("#")
    row = conn.execute(f"SELECT {mailbox.READ_COLUMNS}, expires_at FROM message WHERE id = ?", (mid,)).fetchone()
    if not row:
        return None
    m, expires = mailbox._row(row[:14]), row[14]
    head = f"#{m.id} [{m.kind}/{m.state}] {_who(m.sender)} → {_addr(m.to_type, m.to_value, full=True)}  {_when(m.created_at, True)}"
    if m.priority == "wake":
        head += " · wake"
    if m.ticket_key:
        head += f" · {m.ticket_key}"
    if expires:
        head += " · " + (t("만료됨 {when}", when=_when(expires)) if expires <= now else t("만료 {when}", when=_when(expires)))
    lines = [head]
    title = m.subject or (m.body.splitlines()[0] if m.body.strip() else "")
    if title:
        lines.append("  " + (title if len(title) <= PREVIEW else title[:PREVIEW - 1] + "…"))
    for channel, ext, received in conn.execute("SELECT channel, external_id, received_at FROM inbound WHERE message_id = ?",
                                               (m.id,)):
        lines.append("  " + t("채널에서 받음: {channel} {ext} ({when})", channel=channel, ext=ext, when=_when(received, True)))
    if m.reply_to:
        lines.append("  " + t("답장 대상: #{id}", id=m.reply_to))
    watch_refs = [m.id]
    deliveries = conn.execute("SELECT session_id, adapter, delivered_at, acked_at FROM delivery WHERE message_id = ? "
                              "ORDER BY delivered_at", (m.id,)).fetchall()

    def delivered(adapter, at, acked) -> str:
        ack = t("확인(ack) {when}", when=_when(acked, True)) if acked else t("확인 안 함")
        return f"{_when(at, True)} (+{watchdog._ago(max(0, at - m.created_at))}) {adapter} · {ack}"

    if m.to_type == "session":
        sid = m.to_value
        text, s, alive = _session_line(conn, sid, now, _live(live))
        lines.append(f"  {t('받는 세션')}  {text}")
        mine = [d for d in deliveries if d[0] == sid]
        if not mine:  # 이미 받은 메시지에 그 세션의 나중 깨우기를 붙이지 않음
            watch_refs.append(sid)
        if mine:
            lines += [f"  {t('배달')}  " + delivered(*d[1:]) for d in mine]
        elif not s and conn.execute("SELECT 1 FROM spawned_work WHERE session_id = ?", (sid,)).fetchone():
            lines.append(f"  {t('배달')}  " + t("아직 안 가져감 ({ago}째)", ago=watchdog._ago(now - m.created_at)))
        elif not s and not deliveries:
            lines.append("  " + t("경고: 받는 이 0명"))
        elif store.resolve_session(conn, m.sender) == sid:
            lines.append(f"  {t('배달')}  " + t("보낸 세션 자신에게는 전달 안 함"))
        elif expires and expires <= now:
            lines.append(f"  {t('배달')}  " + t("만료돼 전달 안 됨"))
        else:
            line = f"  {t('배달')}  " + t("아직 안 가져감 ({ago}째)", ago=watchdog._ago(now - m.created_at))
            if not mailbox.wake_eligible(m):
                line += " — " + t("event 는 쉬는 세션을 깨우지 않음 (다음 활동 때 전달)")
            elif s:
                line += " — " + t("이유: {reason}", reason=watchdog.reason(s, alive, now, _busy_text(conn, s, now)))
            lines.append(line)
    elif m.to_type in ("channel", "user", "net"):
        lines.append(_outbound_line(conn, m))
    elif m.to_type == "role":
        lines.append(f"  {t('배달')}  " + t("맡은 세션 없음 — 정해지면 그 세션 주소로 바뀜"))
    else:  # ticket · worktree · agent · broadcast: 맞는 세션이 각자 가져감
        lines += [f"  {t('배달')}  {sid[:8]} " + delivered(*rest) for sid, *rest in deliveries] or [
            f"  {t('배달')}  " + t("가져간 세션 없음")]
    lines += _watch_lines(conn, watch_refs)
    lines += _related(conn, m)
    lines += [f"  {t('로그')}  {line}" for line in _log_hits(f"#{m.id}")]
    return "\n".join(lines)


def deliveries(conn: sqlite3.Connection, limit: int, now: float, session: str | None = None) -> str:
    """최근 메시지와 배달 상태를 한 줄씩 (새것부터). session: 보낸·받은·가져간 세션 ID 앞부분으로 거름."""
    rows = conn.execute(
        "SELECT m.id, m.kind, m.state, m.sender, m.to_type, m.to_value, m.created_at, m.expires_at, "
        "o.status, o.error, o.external_id, d.adapter, d.delivered_at, d.acked_at, "
        "(SELECT COUNT(*) FROM delivery x WHERE x.message_id = m.id) "
        "FROM message m LEFT JOIN outbound o ON o.message_id = m.id "
        "LEFT JOIN delivery d ON d.message_id = m.id AND m.to_type = 'session' AND d.session_id = m.to_value "
        "WHERE ?1 IS NULL OR substr(m.sender, 1, length(?1)) = ?1 OR substr(m.to_value, 1, length(?1)) = ?1 "
        "OR EXISTS (SELECT 1 FROM delivery y WHERE y.message_id = m.id AND substr(y.session_id, 1, length(?1)) = ?1) "
        "ORDER BY m.created_at DESC LIMIT ?2", (session or None, limit)).fetchall()
    if not rows:
        return t("메시지 없음")
    wakes = {r[0]: r[1:] for r in conn.execute("SELECT ref, attempts, alerted_at FROM watchdog WHERE kind = 'wake'")}
    out = []
    for (mid, kind, state, sender, to_type, to_value, created, expires, o_status, o_error, o_ext, adapter, delivered_at,
         acked_at, count) in rows:
        if to_type == "session":
            if delivered_at:
                what = t("배달 +{lag}", lag=watchdog._ago(max(0, delivered_at - created))) + f" {adapter}"
                if acked_at:
                    what += " · " + t("확인")
            elif expires and expires <= now:
                what = t("만료")
            else:
                what = t("안 가져감 {ago}째", ago=watchdog._ago(now - created))
                if to_value in wakes and kind not in ("event", "reply"):
                    what += " · " + t("깨우기 {n}회", n=wakes[to_value][0])
                    if wakes[to_value][1]:
                        what += " · " + t("알림 보냄")
        elif to_type in ("channel", "user", "net"):
            what = o_status or t("대기")
            if o_status == "sent" and to_type == "net" and o_ext:
                what += f" tx {o_ext[:14]}…"
            elif o_error and o_status != "sent":
                what += " · " + redact(o_error)[:60]
        elif to_type == "role":
            what = t("맡은 세션 없음")
        else:
            what = t("{n}세션이 가져감", n=count)
        out.append(f"{_when(created)}  #{mid} {kind + '/' + state:<17} {_who(sender):<8} → {_addr(to_type, to_value):<28} {what}")
    return "\n".join(out)


# ---------- 로그 파일 ----------

def log_path(name: str) -> Path:
    """이름으로만 고름 (경로를 받지 않음). 로그는 DB 와 같은 폴더(데이터 폴더)에 있음.
    STONER_DB 로 DB 를 다른 곳에 두면(테스트·연습) 그 옆만 봄 — 실제 데이터 폴더의 로그를 읽지 않게."""
    return store.db_path().parent / f"{name}.log"


def _last_lines(path: Path) -> list[str]:
    try:
        with path.open("rb") as f:
            size = f.seek(0, 2)
            f.seek(max(0, size - TAIL_BYTES))
            data = f.read()
    except OSError:
        return []
    lines = data.decode("utf-8", "replace").splitlines()
    return lines[1:] if size > TAIL_BYTES else lines  # 중간부터 읽었으면 첫 줄은 잘린 줄


def _log_hits(needle: str) -> list[str]:
    return [redact(line) for line in _last_lines(log_path("listen")) if needle in line][-LOG_HITS:]


def tail(name: str, n: int, grep: str | None = None) -> str:
    """stoner 로그의 마지막 n 줄 (grep: 이 글자가 든 줄만, 대소문자 무시). 토큰·주소 속 키는 가림."""
    if name not in LOGS:
        return t("모르는 로그: {name} ({names})", name=name, names=" · ".join(LOGS))
    path = log_path(name)
    if not path.is_file():
        return t("로그 없음: {name}", name=name)
    lines = _last_lines(path)
    if grep:
        lines = [line for line in lines if grep.lower() in line.lower()]
    return "\n".join(redact(line) for line in lines[-max(1, n):]) or t("맞는 줄 없음")
