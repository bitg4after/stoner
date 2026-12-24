"""채널 대화 ↔ 세션 직접 연결. 규격: docs/spec/ingress-v1.md#직접-연결

- 봇 회신에 [직접 대화] 버튼 → 그 대화(Slack 스레드, Telegram 1:1 대화 전체)를 세션과 연결
- 연결된 대화의 말은 dispatcher 대신 그 세션 우편함으로 (from external:<채널> 이라 받는 세션이 사용자 말로 다룸)
- [중단] 은 그 세션 터미널(cmux 탭·herdr pane·Orca 터미널)에 Esc. 우편함 전달로는 진행 중인 턴을 끊지 못해서 키 입력을 씀
버튼 누른 사람의 허용 여부는 ingress.route 가 먼저 판정함."""
import json

from stoner import i18n, mailbox, remote, store, waittab

_EN = {
    "🔗 {name} 와 직접 대화": "🔗 Talk to {name} directly",
    "⏹ 중단": "⏹ Stop",
    "↩ dispatcher 로": "↩ Back to dispatcher",
    "🔗 이 대화 → {name} 직접 연결. 여기 쓰는 말은 dispatcher 를 거치지 않고 그 세션으로 감":
        "🔗 This conversation → {name}, linked directly. Messages here go to that session without the dispatcher",
    "(Telegram 은 이 대화 전체가 연결됨)": "(On Telegram the whole chat is linked)",
    "연결함": "Linked",
    "↩ 연결 해제 — 이제 dispatcher 가 받음": "↩ Unlinked — the dispatcher takes messages again",
    "연결 해제함": "Unlinked",
    "연결된 세션이 아님": "Not the linked session",
    "그 세션이 끝남": "That session has ended",
    "⏹ 중단 키(Esc) 보냄 → {name}": "⏹ Sent stop (Esc) → {name}",
    "중단 키 보냄": "Stop sent",
    "Codex 승인 대기 — Codex 창에서 응답": "Codex is waiting for approval. Respond in the Codex prompt.",
    "→ {name} (직접 연결)": "→ {name} (direct)",
    "연결된 세션 {name} 이 끝나서 연결을 풂": "Linked session {name} ended; unlinked",
    "연결된 세션 {name} 이 끝나서 연결을 풀고 dispatcher 로 보냄": "Linked session {name} ended; unlinked and sent to the dispatcher",
    "이 대화 버튼": "Buttons for this conversation",
    "stoner 가 올린 버튼이 아님": "Not a button stoner posted",
}
t = i18n.translator(_EN)

LINK, UNLINK, STOP = "dl", "du", "dx"   # 버튼 데이터 앞부분. Telegram callback_data 는 64바이트까지 (dl:<36자 ID> = 39)
MAX_CANDIDATES = 3


def linked(conn, channel: str, thread_ref: str) -> str | None:
    """연결된 세션 ID (대화를 백그라운드로 옮겨 새 ID 로 이어졌으면 새 ID)."""
    row = conn.execute("SELECT session_id FROM channel_link WHERE channel = ? AND thread_ref = ?",
                       (channel, thread_ref)).fetchone()
    return store.resolve_session(conn, row[0]) if row else None


def link(conn, channel: str, thread_ref: str, session_id: str, now: float) -> None:
    conn.execute("INSERT INTO channel_link (channel, thread_ref, session_id, created_at) VALUES (?, ?, ?, ?) "
                 "ON CONFLICT(channel, thread_ref) DO UPDATE SET session_id = excluded.session_id, "
                 "created_at = excluded.created_at", (channel, thread_ref, session_id, now))


def unlink(conn, channel: str, thread_ref: str) -> None:
    conn.execute("DELETE FROM channel_link WHERE channel = ? AND thread_ref = ?", (channel, thread_ref))


def alive(conn, session_id: str) -> bool:
    state = store.session_state(conn, session_id)
    return bool(state) and state[0] is None and store._alive(state[1])


def _requests(conn, message_id: str | None) -> list[str]:
    """reply_to 를 거슬러 올라가며 만나는 채널 요청(external: 발신) ID 들."""
    found, seen = [], set()
    while message_id and message_id not in seen and len(seen) < 50:
        seen.add(message_id)
        row = conn.execute("SELECT sender, reply_to FROM message WHERE id = ?", (message_id,)).fetchone()
        if not row:
            break
        if row[0].startswith(mailbox.EXTERNAL_PREFIX):
            found.append(message_id)
        message_id = row[1]
    return found


def candidates(conn, sender: str, reply_to: str | None, dispatcher: str | None) -> list[str]:
    """회신에 [직접 대화] 버튼을 달 세션. 작업 세션이 직접 회신했으면 그 세션,
    dispatcher 회신이면 dispatcher 가 그 요청을 넘긴 세션 (handoff 의 refs 에 '#<요청 ID>')."""
    sids: list[str] = []
    if dispatcher and store.resolve_session(conn, sender) == dispatcher:
        for req in _requests(conn, reply_to):
            for to_value, refs in conn.execute(
                    "SELECT to_value, refs FROM message WHERE sender = ? AND kind = 'handoff' AND to_type = 'session' "
                    "ORDER BY created_at DESC", (sender,)).fetchall():
                if f"#{req}" in (json.loads(refs) if refs else []):
                    sids.append(store.resolve_session(conn, to_value))
    elif store.session_exists(conn, sender):
        sids.append(store.resolve_session(conn, sender))
    out = []
    for sid in sids:
        if sid not in out and sid != dispatcher and alive(conn, sid):
            out.append(sid)
    return out[:MAX_CANDIDATES]


def buttons_for(conn, channel: str, thread_ref: str, sender: str, reply_to: str | None,
                dispatcher: str | None) -> list[list[tuple[str, str]]]:
    """채널 회신에 붙일 버튼 줄. 연결된 대화면 [중단][dispatcher 로], 아니면 후보 세션마다 [직접 대화]."""
    sid = linked(conn, channel, thread_ref)
    if sid:
        row = ([(t("⏹ 중단"), f"{STOP}:{sid}")]
               if not waittab.codex_approval_wait(conn, sid) and remote._surface(conn, sid) else [])
        return [row + [(t("↩ dispatcher 로"), f"{UNLINK}:")]]
    return [[(t("🔗 {name} 와 직접 대화", name=remote._name(conn, s))[:60], f"{LINK}:{s}")]
            for s in candidates(conn, sender, reply_to, dispatcher)]


def record_post(conn, channel: str, external_id: str | None, now: float) -> None:
    """직접 연결 버튼을 단 글. answer_button 전에 posted() 로 확인함."""
    if external_id:
        with conn:
            conn.execute("DELETE FROM button_post WHERE created_at < ?", (now - 30 * 86400,))
            conn.execute("INSERT OR IGNORE INTO button_post (channel, external_id, created_at) VALUES (?, ?, ?)",
                         (channel, external_id, now))


def posted(conn, channel: str, external_id: str | None) -> bool:
    return bool(external_id) and conn.execute("SELECT 1 FROM button_post WHERE channel = ? AND external_id = ?",
                                              (channel, external_id)).fetchone() is not None


def is_button(data: str) -> bool:
    return data.partition(":")[0] in (LINK, UNLINK, STOP)


def answer_button(conn, channel: str, thread_ref: str, data: str, now: float
                  ) -> tuple[str, str | None, str | None, list]:
    """버튼 누름. (누른 사람에게 보일 짧은 글, 버튼 메시지를 바꿀 본문 또는 None,
    대화에 새로 보낼 글 또는 None, 그 글에 달 버튼)."""
    kind, _, sid = data.partition(":")
    if kind == UNLINK:
        unlink(conn, channel, thread_ref)
        return t("연결 해제함"), t("↩ 연결 해제 — 이제 dispatcher 가 받음"), None, []
    sid = store.resolve_session(conn, sid)
    if not alive(conn, sid):
        return t("그 세션이 끝남"), None, None, []
    name = remote._name(conn, sid)
    if kind == STOP:
        if linked(conn, channel, thread_ref) != sid:
            return t("연결된 세션이 아님"), None, None, []
        surface = remote._surface(conn, sid)
        if not surface:
            return remote.t("세션 터미널을 모름"), None, None, []
        if waittab.codex_approval_wait(conn, sid):
            return t("Codex 승인 대기 — Codex 창에서 응답"), None, None, []
        if not remote.escape(surface):
            return remote.t("키 입력 실패"), None, None, []
        return t("중단 키 보냄"), None, t("⏹ 중단 키(Esc) 보냄 → {name}", name=name), []
    link(conn, channel, thread_ref, sid, now)
    text = t("🔗 이 대화 → {name} 직접 연결. 여기 쓰는 말은 dispatcher 를 거치지 않고 그 세션으로 감", name=name)
    if channel == "telegram":
        text += "\n" + t("(Telegram 은 이 대화 전체가 연결됨)")
    return t("연결함"), None, text, buttons_for(conn, channel, thread_ref, "", None, None)
