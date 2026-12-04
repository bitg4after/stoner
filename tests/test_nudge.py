import sys
from datetime import date, datetime

import pytest

from stoner import cli, digest, hook, install, nudge, store

MON, TUE = date(2026, 11, 30), date(2026, 12, 1)  # 2026-11-30 은 월요일


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_LANG", "ko")
    monkeypatch.delenv("STONER_NO_REPORT_NUDGE")
    monkeypatch.setattr(install, "LAUNCH_AGENTS", tmp_path / "LaunchAgents")
    c = store.connect()
    yield c
    c.close()


def at(day: date, hour: int, minute: int = 0) -> float:
    return datetime(day.year, day.month, day.day, hour, minute).timestamp()


def next_at(conn) -> int:
    return int(store.get_setting(conn, nudge.NEXT_AT, ""))


def test_first_session_on_monday_once_a_week(conn):
    assert "지난주 report" in hook._report_nudge(conn, at(MON, 8))
    assert next_at(conn) == at(date(2026, 12, 7), 0)                # 다음 주 월요일 0시까지 다시 안 봄
    assert hook._report_nudge(conn, at(MON, 15)) is None             # 같은 날 다른 세션
    assert hook._report_nudge(conn, at(date(2026, 12, 7), 9)) is not None


def test_waits_for_set_time_and_skips_other_days(conn):
    store.set_setting(conn, nudge.AT, "09:30")
    assert hook._report_nudge(conn, at(MON, 9)) is None
    assert next_at(conn) == at(MON, 9, 30)
    assert hook._report_nudge(conn, at(MON, 9, 31)) is not None
    store.set_setting(conn, nudge.NEXT_AT, "")
    assert hook._report_nudge(conn, at(TUE, 10)) is None             # 그날 세션이 없었으면 다음 주로 넘김
    assert next_at(conn) == at(date(2026, 12, 7), 9, 30)
    store.set_setting(conn, nudge.DAY, "tue")
    store.set_setting(conn, nudge.NEXT_AT, "")
    assert hook._report_nudge(conn, at(TUE, 10)) is not None


def test_skips_when_made_off_or_scheduled(conn):
    nudge.mark_made(conn, at(date(2026, 11, 23), 0))                 # 지난주 report 를 이미 만듦
    assert hook._report_nudge(conn, at(MON, 10)) is None
    store.set_setting(conn, nudge.DONE, "")
    store.set_setting(conn, nudge.NEXT_AT, "")
    store.set_setting(conn, nudge.ENABLED, "off")
    assert hook._report_nudge(conn, at(MON, 10)) is None
    store.set_setting(conn, nudge.ENABLED, "on")
    store.set_setting(conn, nudge.NEXT_AT, "")
    install.LAUNCH_AGENTS.mkdir()
    (install.LAUNCH_AGENTS / "dev.stoner.report.weekly.plist").write_text("")  # 자동 생성을 걸어 둠
    assert hook._report_nudge(conn, at(MON, 10)) is None


def test_weekly_report_marks_week_made(conn):
    digest.run("weekly", MON, True, "json", None, False)
    assert store.get_setting(conn, nudge.DONE, "") == "2026-11-23"
    digest.run("daily", TUE, False, "json", None, False)             # daily 는 세지 않음
    assert store.get_setting(conn, nudge.DONE, "") == "2026-11-23"


def test_config_validates_and_resets_next_check(conn, monkeypatch, capsys):
    store.set_setting(conn, nudge.NEXT_AT, "9999999999")
    conn.commit()
    for value in ("monday", "25:00"):
        key = nudge.DAY if value == "monday" else nudge.AT
        monkeypatch.setattr(sys, "argv", ["stoner", "config", "set", key, value])
        with pytest.raises(SystemExit):
            cli.main()
    monkeypatch.setattr(sys, "argv", ["stoner", "config", "set", nudge.DAY, "fri"])
    cli.main()
    assert store.get_setting(conn, nudge.NEXT_AT, "") == ""        # 바꾼 요일로 바로 다시 계산
    assert store.get_setting(conn, nudge.DAY, "") == "fri"
