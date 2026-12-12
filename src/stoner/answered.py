"""확인창 답 처리 결과 알림: 누가(웹·채널·dispatcher) 어떤 창에 무엇을 답했고 결과가 어땠는지를 그 창을 띄운 세션과
dispatcher 에 event 메시지로 남김. 답을 넣는 길(remote._answer·웹 탭 화면 키·채널 버튼)은 각자 결과만 넘김.
알림은 기록이라 실패해도 답 처리에는 영향 없음 (부르는 쪽이 잡지 않아도 되게 여기서 삼킴)."""
from stoner import i18n, incident, mailbox

_EN = {
    "확인창 답": "Prompt answered",
    "웹": "web",
    "채널": "channel",
    "dispatcher": "dispatcher",
    "웹 탭 화면": "web tab screen",
    "{who} 에서 {name} 의 확인창에 답함: {answer} → {result}": "Answered {name}'s prompt from {who}: {answer} → {result}",
}
t = i18n.translator(_EN)

SOURCES = {"web": "웹", "channel": "채널", "dispatcher": "dispatcher", "screen": "웹 탭 화면"}
TTL = 6 * 3600   # 알림이라 오래 둘 필요 없음
WHAT_MAX = 160


def _name(conn, sid: str) -> str:
    row = conn.execute("SELECT title FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    return f"{row[0]} ({sid[:8]})" if row and row[0] else sid[:8]


def announce(conn, sid: str, source: str, answer: str, result: str, now: float, what: str = "") -> list[str]:
    """그 세션과 (살아 있고 답한 쪽이 아니면) dispatcher 에 결과 event. 보낸 메시지 ID 목록 (실패하면 빈 목록)."""
    try:
        from stoner import remote
        body = t("{who} 에서 {name} 의 확인창에 답함: {answer} → {result}", who=t(SOURCES.get(source, source)),
                 name=_name(conn, sid), answer=answer, result=result)
        what = " ".join((what or "").split())
        if what:
            body += "\n" + incident.scrub_credentials(what)[:WHAT_MAX]
        targets = [sid]
        dispatcher = remote.live_dispatcher(conn)
        if dispatcher and dispatcher != sid and source != "dispatcher":
            targets.append(dispatcher)
        return [mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=target, now=now,
                             subject=t("확인창 답"), body=body, ttl=TTL) for target in targets]
    except Exception:  # 알림 실패가 답 처리를 되돌리지 않게
        incident.record_exc("answer-notice")
        return []

