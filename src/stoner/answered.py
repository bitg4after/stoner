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
    "확인창 답 실패": "Prompt not answered",
    "{who}에서 {name} 의 확인창에 답하려 했으나 넣지 못함: {result}\n창은 아직 답을 기다릴 수 있음. 이 알림은 허락이나 거부가 아님 (고른 답: {answer})":
        "An answer to {name}'s prompt from {who} could not be entered: {result}\n"
        "The prompt may still be waiting. This notice neither allows nor denies anything (answer picked: {answer})",
    "{answer} → {result} · {name} 의 확인창 ({who}에서 답함)": "{answer} → {result} · {name}'s prompt (answered from {who})",
}
t = i18n.translator(_EN)

SOURCES = {"web": "웹", "channel": "채널", "dispatcher": "dispatcher", "screen": "웹 탭 화면"}
TTL = 6 * 3600   # 알림이라 오래 둘 필요 없음
WHAT_MAX = 160


def subjects() -> list[str]:
    """이 알림의 제목들 (두 언어). 웹이 이 글만 골라 보임."""
    return [text for key in ("확인창 답", "확인창 답 실패") for text in (key, _EN[key])]


def _name(conn, sid: str) -> str:
    row = conn.execute("SELECT title FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    return f"{row[0]} ({sid[:8]})" if row and row[0] else sid[:8]


def announce(conn, sid: str, source: str, answer: str, result: str, now: float, what: str = "", *,
             entered: bool = True) -> list[str]:
    """그 세션과 (살아 있고 답한 쪽이 아니면) dispatcher 에 결과 event. 보낸 메시지 ID 목록 (실패하면 빈 목록).
    entered=False: 답이 창에 들어가지 않음 → 그 세션에는 안 보냄. '허용' 이 적힌 글을 작업 세션이 허락으로 읽지 않게."""
    try:
        from stoner import remote
        body = t("{answer} → {result} · {name} 의 확인창 ({who}에서 답함)" if entered else
                 "{who}에서 {name} 의 확인창에 답하려 했으나 넣지 못함: {result}\n창은 아직 답을 기다릴 수 있음. 이 알림은 허락이나 거부가 아님 (고른 답: {answer})", who=t(SOURCES.get(source, source)),
                 name=_name(conn, sid), answer=answer, result=result)
        what = " ".join((what or "").split())
        if what:
            body += "\n" + incident.scrub_credentials(what)[:WHAT_MAX]
        targets = [sid] if entered else []
        dispatcher = remote.live_dispatcher(conn)
        if dispatcher and dispatcher != sid and source != "dispatcher":
            targets.append(dispatcher)
        return [mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=target, now=now,
                             subject=t("확인창 답" if entered else "확인창 답 실패"), body=body, ttl=TTL) for target in targets]
    except Exception:  # 알림 실패가 답 처리를 되돌리지 않게
        incident.record_exc("answer-notice")
        return []

