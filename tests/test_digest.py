import json
from datetime import date, datetime

import pytest

from stoner import digest, install, store


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    monkeypatch.setenv("STONER_LANG", "ko")
    c = store.connect()
    yield c
    c.close()


def ts(day, hour=12):
    return datetime(2026, 11, day, hour).timestamp()


def test_period_daily_weekly_and_prev():
    assert digest.period("daily", date(2026, 11, 4), False)[2] == "2026-11-04"
    assert digest.period("daily", date(2026, 11, 4), True)[2] == "2026-11-03"
    start, end, label = digest.period("weekly", date(2026, 11, 4), False)  # 수요일 → 그 주 월~일
    assert label == "2026-11-02 ~ 2026-11-08" and end - start == 7 * 86400
    assert digest.period("weekly", date(2026, 11, 4), True)[2] == "2026-10-26 ~ 2026-11-01"


def seed(conn):
    with conn:
        conn.execute("INSERT INTO work_unit (id, ticket_key, title, jira_status, jira_category, origin, created_at, "
                     "updated_at) VALUES ('DP-1', 'DP-1', '로그인 수정', '진행 중', 'indeterminate', 'ticket', 0, 0)")
        conn.execute("INSERT INTO worktree (path, repo, branch, work_unit_id, local_state, tier, last_seen_at, "
                     "first_seen_at) VALUES ('/r/DP-1', 'r', 'feature/DP-1', 'DP-1', 'clean', 'active', 0, 0)")
        rows = [(ts(3, 10), "DP-1", "pr_opened", "PR #7 → dev (OPEN)", json.dumps({"url": "https://gh/7"}), "sync"),
                (ts(3, 15), "DP-1", "pr_merged", "PR #7 → dev OPEN → MERGED", None, "sync"),
                (ts(3, 11), "DP-9", "worktree_gc", "자동정리 r/DP-9", None, "gc"),
                (ts(2, 11), "DP-1", "pr_opened", "PR #6 → dev (OPEN)", None, "sync"),   # 기간 밖
                (ts(3, 9), "DP-1", "unit_created", "작업 단위 등록", None, "backfill")]  # 첫 sync 기록은 뺌
        conn.executemany("INSERT INTO event_log (ts, work_unit_id, kind, summary, payload, source) "
                         "VALUES (?, ?, ?, ?, ?, ?)", rows)
        conn.execute("INSERT INTO agent_session (session_id, agent, title, started_at, last_seen_at) "
                     "VALUES ('s1', 'claude', '로그인 버그', 0, 0)")
        conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, worked_at) "
                     "VALUES ('s1', '/r/DP-1', 0, ?, ?)", (ts(3), ts(3)))


def test_build_and_render(conn):
    seed(conn)
    start, end, label = digest.period("daily", date(2026, 11, 3), False)
    data = digest.build(conn, "daily", start, end, label, ts(4))
    assert data["summary"] == {**data["summary"], "pr_opened": 1, "pr_merged": 1, "cleaned": 1,
                                    "sessions": 1, "tickets": 1}
    assert [w["id"] for w in data["work"]] == ["DP-1"] and data["work"][0]["sessions"] == ["로그인 버그"]
    md = digest.render_markdown(data)
    assert "[PR #7 → dev (OPEN)](https://gh/7)" in md and "정리한 worktree 1" in md and "PR #6" not in md
    assert "<https://gh/7|PR #7 → dev (OPEN)>" in digest.render_slack(data)
    html = digest.render_html(data)
    assert html.startswith("<!doctype html>") and 'href="https://gh/7"' in html and "prefers-color-scheme" in html
    assert json.loads(digest.RENDER["json"](data))["label"] == "2026-11-03"


def test_slack_requires_webhook(conn, monkeypatch):
    monkeypatch.delenv("STONER_SLACK_WEBHOOK", raising=False)
    with pytest.raises(SystemExit, match="webhook"):
        digest.post_slack(conn, {})


def test_report_schedule_plist():
    path, data = install.report_plist("weekly", "08:30", slack=True)
    assert path.name == "dev.stoner.report.weekly.plist"
    assert data["StartCalendarInterval"] == {"Hour": 8, "Minute": 30, "Weekday": 1}
    args = data["ProgramArguments"]
    assert args[1:4] == ["report", "weekly", "--prev"] and "--slack" in args and args[-2].endswith("weekly-{date}.md")


def test_report_open_saves_html_and_opens(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    opened = []
    monkeypatch.setattr(digest.subprocess, "run", lambda cmd, **kw: opened.append(cmd))
    digest.run("daily", date(2026, 11, 3), False, "text", None, False, open_=True)
    path = tmp_path / ".stoner/data/reports/daily-2026-11-03.html"
    assert path.read_text().startswith("<!doctype html>") and opened[-1][-1] == str(path)


def test_report_palette_random_or_fixed(conn):
    import random
    from stoner import palettes, store as st
    rng = random.Random(7)
    names = [palettes.pick(conn, rng)[0] for _ in range(2000)]
    assert 0.36 < names.count("Sage") / len(names) < 0.44  # 기본 색 40%, 나머지 60% 는 다른 팔레트끼리
    assert len(set(names)) == len(palettes.NAMES)
    with conn:
        st.set_setting(conn, "report_palette", "tokyonight")
    name, css = palettes.pick(conn)
    assert name == "Tokyo Night" and "--bg:#1a1b26" in css and css.count(":root:root:root") == 1  # 고른 것 하나만
    with conn:
        st.set_setting(conn, "report_palette", "sage")
    assert palettes.pick(conn) == ("Sage", "")  # 기본 색은 덧붙이는 CSS 없음


def test_report_favicon_takes_palette_accent():
    from urllib.parse import unquote
    assert digest._report_favicon({}) == digest._report_favicon({"palette": {"name": "Sage", "css": ""}}) == digest.FAVICON
    icon = unquote(digest._report_favicon({"palette": {"name": "Tokyo Night", "css": "x"}}))
    assert 'fill="#7aa2f7"' in icon and 'fill="#20222f"' in icon and "var(--" not in icon  # accent 돌, surface 얼굴
