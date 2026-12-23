"""채널 승인 세션: 사용자가 채널(1:1 대화)에서 첫 말을 보내면 정한 시간(기본 8시간) 동안 그 채널의 확인창 버튼이
위험 작업에도 그대로 붙음 (내용 가림·승인 전용 대화 /run 코드 대신 일반 [허용][거부]).

보안 모델 (사용자 결정 2026-12-11): 메신저 계정이 탈취됐다면 /run 코드도 같은 메신저로 받으므로 건별 확인의 이득이 작고
불편이 큼. 그래서 '그 채널에서 사용자가 최근에 직접 말을 걸었음' 을 승인 근거로 삼고 시간으로 끊음.
- 근거는 listen 프로세스 메모리에만 둠 (작업 세션이 쓸 수 있는 DB 에 두지 않음 — DB 행으로 승인을 꾸미지 못하게).
  listen 이 다시 뜨면 세션도 사라지고 다음 말에서 새로 시작.
- 시작은 허용 사용자(allowed_users)의 1:1 대화 말만. 만료 뒤 다음 말이 새 세션을 시작 (말할 때마다 늘리지 않음).
- /revoke 로 바로 끝냄, /approval 로 남은 시간.
- 비밀값 모양이 있어 다 보여 줄 수 없는 명령에는 버튼을 붙이지 않음 (remote._waived). 컴퓨터에서 답함.
- 비밀값 모양 가림, 작업 세션 자체의 위험 명령 차단(guard·bypass 가드)은 그대로.
"""
import threading
import time

from stoner import i18n, store

_EN = {
    "🔓 원격 승인 세션 시작 — {until} 까지 ({hours}시간) 위험 작업도 이 대화의 버튼으로 바로 답함. 끝내기: /revoke":
        "🔓 Remote approval session started — until {until} ({hours} h), risky actions also get plain buttons here. "
        "End it: /revoke",
    "🔓 원격 승인 세션 — {until} 까지 ({left} 남음). 끝내기: /revoke":
        "🔓 Remote approval session — until {until} ({left} left). End it: /revoke",
    "🔒 원격 승인 세션 없음 — 이 대화에 말을 보내면 시작 ({hours}시간)":
        "🔒 No remote approval session — send any message here to start one ({hours} h)",
    "🔒 원격 승인 세션 끝냄 — 위험 작업은 다시 내용 가림·/run 코드. 다음 말을 보내면 새로 시작":
        "🔒 Remote approval session ended — risky actions are masked and need /run codes again. "
        "Your next message starts a new one",
    "🔒 끝낼 원격 승인 세션이 없음": "🔒 No remote approval session to end",
    "{h}시간 {m}분": "{h} h {m} min",
    "{m}분": "{m} min",
}
t = i18n.translator(_EN)

SETTING = "remote_approval_hours"   # 0 이면 끔 (예전처럼 위험 작업은 가림·/run 코드)
DEFAULT_HOURS = 8.0
MAX_HOURS = 24.0

_lock = threading.Lock()
_sessions: dict[str, tuple[float, float, str]] = {}   # 채널 → (시작, 만료, 시작한 사용자)


def hours(conn) -> float:
    try:
        value = float(store.get_setting(conn, SETTING, str(DEFAULT_HOURS)))
    except ValueError:
        return DEFAULT_HOURS
    return max(0.0, min(value, MAX_HOURS))


def _until(at: float) -> str:
    return time.strftime("%m-%d %H:%M", time.localtime(at))


def _left(seconds: float) -> str:
    minutes = max(0, int(seconds // 60))
    return t("{h}시간 {m}분", h=minutes // 60, m=minutes % 60) if minutes >= 60 else t("{m}분", m=minutes)


def touch(conn, channel: str, user: str, now: float) -> str | None:
    """허용 사용자가 1:1 대화로 말을 보냄 → 세션이 없거나 끝났으면 새로 시작하고 알릴 글을, 이미 있으면 None."""
    span = hours(conn)
    if span <= 0:
        return None
    with _lock:
        current = _sessions.get(channel)
        if current and current[1] > now:
            return None
        _sessions[channel] = (now, now + span * 3600, user)
    return t("🔓 원격 승인 세션 시작 — {until} 까지 ({hours}시간) 위험 작업도 이 대화의 버튼으로 바로 답함. 끝내기: /revoke",
             until=_until(now + span * 3600), hours=f"{span:g}")


def active(channel: str | None, now: float | None = None) -> float | None:
    """그 채널의 세션 만료 시각 (없거나 끝났으면 None)."""
    if not channel:
        return None
    now = time.time() if now is None else now
    with _lock:
        current = _sessions.get(channel)
        if current and current[1] <= now:
            _sessions.pop(channel, None)
            current = None
    return current[1] if current else None


def any_active(now: float | None = None) -> bool:
    """어느 채널이든 세션이 켜져 있는지 (hookdecide: 위험 작업을 기다릴지)."""
    now = time.time() if now is None else now
    with _lock:
        return any(until > now for _, until, _ in _sessions.values())


def revoke(channel: str) -> str:
    with _lock:
        had = _sessions.pop(channel, None)
    return t("🔒 원격 승인 세션 끝냄 — 위험 작업은 다시 내용 가림·/run 코드. 다음 말을 보내면 새로 시작") if had \
        else t("🔒 끝낼 원격 승인 세션이 없음")


def status(conn, channel: str, now: float) -> str:
    until = active(channel, now)
    if until is None:
        return t("🔒 원격 승인 세션 없음 — 이 대화에 말을 보내면 시작 ({hours}시간)", hours=f"{hours(conn):g}")
    return t("🔓 원격 승인 세션 — {until} 까지 ({left} 남음). 끝내기: /revoke", until=_until(until), left=_left(until - now))


def reset() -> None:
    """테스트·listen 재시작용."""
    with _lock:
        _sessions.clear()
