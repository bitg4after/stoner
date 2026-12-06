"""주간 report 권유: 정한 요일(기본 월요일) 정한 시각 이후 첫 세션 시작 때, 지난주 report 를 만들어 보라고 한 줄 알림.
만들지는 사용자가 정함 (자동 생성 아님). 지난주 report 를 이미 만들었거나, report 자동 생성(install-schedule --report weekly)을
걸어 뒀거나, 꺼 두었으면 안 보냄. hook 이 빨라야 해서 다음 확인 시각(NEXT_AT)을 남기고 그 전에는 보지 않음
(Rust stoner-hook 도 그 시각만 보고, 지나면 Python 에 넘김)."""
import os
from datetime import date, datetime, time as dtime, timedelta

from stoner import i18n, store

ENABLED, DAY, AT = "report_nudge", "report_nudge_day", "report_nudge_at"
NEXT_AT = "report_nudge_next_at"    # 다음에 확인할 시각 (정수 초). 비었으면 바로 확인
DONE = "report_weekly_done"         # 마지막으로 만든 주간 report 의 시작일 (YYYY-MM-DD)
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

SETTINGS = {
    ENABLED: ("on", "off 면 주간 report 권유 알림 끔 (기본 on)"),
    DAY: ("mon", "주간 report 권유 요일 mon~sun (기본 mon)"),
    AT: ("00:00", "주간 report 권유 시각 HH:MM, 그 이후 첫 세션 시작 때 알림 (기본 00:00)"),
}
_EN = {
    "off 면 주간 report 권유 알림 끔 (기본 on)": "off: turn off the weekly report reminder (default on)",
    "주간 report 권유 요일 mon~sun (기본 mon)": "weekly report reminder day mon–sun (default mon)",
    "주간 report 권유 시각 HH:MM, 그 이후 첫 세션 시작 때 알림 (기본 00:00)":
        "weekly report reminder time HH:MM; shown at the first session start after it (default 00:00)",
}
t = i18n.translator(_EN)


def parse_at(value: str) -> tuple[int, int] | None:
    try:
        hour, minute = (int(x) for x in value.strip().split(":"))
    except ValueError:
        return None
    return (hour, minute) if 0 <= hour < 24 and 0 <= minute < 60 else None


def _get(conn, key: str) -> str:
    return store.get_setting(conn, key, "").strip().lower() or SETTINGS[key][0]


def mark_made(conn, start: float) -> None:
    """주간 report 를 만들었음 (digest.run). start: 그 주 월요일 0시."""
    with conn:
        store.set_setting(conn, DONE, date.fromtimestamp(start).isoformat())


def reset(conn) -> None:
    """설정을 바꾸면 다음 확인 시각을 지워 바로 다시 계산하게 함."""
    conn.execute("DELETE FROM setting WHERE key = ?", (NEXT_AT,))


def weekly(conn, now: float) -> str | None:
    """알릴 때면 알림 한 줄. 어느 경우든 다음 확인 시각을 남겨, 그 전에는 hook 이 다시 보지 않게 함."""
    day = DAYS.index(_get(conn, DAY)) if _get(conn, DAY) in DAYS else 0
    hour, minute = parse_at(_get(conn, AT)) or (0, 0)
    today = date.fromtimestamp(now)
    monday = today - timedelta(days=today.weekday())
    due = datetime.combine(monday + timedelta(days=day), dtime(hour, minute))
    if now < due.timestamp():
        store.set_setting(conn, NEXT_AT, str(int(due.timestamp())))
        return None
    store.set_setting(conn, NEXT_AT, str(int((due + timedelta(weeks=1)).timestamp())))  # 이번 주는 한 번만
    if (today != due.date() or _get(conn, ENABLED) in ("off", "0", "false", "no")
            or os.environ.get("STONER_NO_REPORT_NUDGE")
            or store.get_setting(conn, DONE, "") == (monday - timedelta(weeks=1)).isoformat()):
        return None
    from stoner import features
    if not features.is_enabled(conn, "report"):  # report 확장이 꺼져 있으면 권하지 않음 (다음 확인 시각은 위에서 남김)
        return None
    from stoner import install
    if (install.LAUNCH_AGENTS / "dev.stoner.report.weekly.plist").exists():  # 자동 생성을 걸어 둠
        return None
    from stoner import shared
    return shared.text("hook.report_nudge")
