from pathlib import Path

import pytest

from stoner import mailbox, report, store
from stoner.classify import ACTIVE, Verdict
from stoner.external import PullRequest, Ticket
from stoner.git_scan import Worktree
from stoner.snapshot import Row, Snapshot
from stoner.sync import sync


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    return store.connect()


def row(path="/r/DP-1-x", branch="feature/DP-1", pr_state="OPEN", status="진행 중", category="indeterminate"):
    wt = Worktree("dp", Path(path), branch, "abc")
    prs = [PullRequest(7, branch, "dev", pr_state, "abc", "https://gh/pr/7")] if pr_state else []
    ticket = Ticket(wt.ticket_key, "제목", status, category, "DP-100", "에픽") if wt.ticket_key else None
    return Row(wt, prs, ticket, 50.0, Verdict(ACTIVE, []))


def snap(rows, now, jira_ok=True):
    return Snapshot(Path("/r"), rows, [], {}, jira_ok, True, [], now)


def kinds(conn, source=None):
    q = "SELECT kind FROM event_log" + (" WHERE source = ?" if source else "") + " ORDER BY id"
    return [r[0] for r in conn.execute(q, (source,) if source else ())]


def test_initial_sync_is_backfill_without_notifications(conn):
    with conn:
        counts = sync(conn, snap([row(), row("/r/tmp-x", "tmp/x", None)], 100.0))
    assert counts == {"unit_created": 2, "worktree_added": 2, "pr_opened": 1}
    assert set(kinds(conn, "backfill")) == {"unit_created", "worktree_added", "pr_opened"}
    assert conn.execute("SELECT COUNT(*) FROM message").fetchone()[0] == 0
    unit = conn.execute("SELECT id, parent_key, jira_status, origin FROM work_unit WHERE id = 'DP-1'").fetchone()
    assert unit == ("DP-1", "DP-100", "진행 중", "ticket")
    assert conn.execute("SELECT origin FROM work_unit WHERE id = 'untracked:/r/tmp-x'").fetchone() == ("untracked",)


def test_pr_merge_and_jira_change_notify_ticket(conn):
    with conn:
        sync(conn, snap([row()], 100.0))
        counts = sync(conn, snap([row(pr_state="MERGED", status="완료", category="done")], 200.0))
    assert counts == {"pr_merged": 1, "jira_status_changed": 1}
    msgs = [(m.to_type, m.to_value, m.subject) for m, *_ in mailbox.inbox(conn, None)]
    assert ("ticket", "DP-1", "PR #7 → dev OPEN → MERGED") in msgs
    assert ("ticket", "DP-1", "Jira 진행 중 → 완료") in msgs
    assert conn.execute("SELECT closed_at FROM work_unit WHERE id = 'DP-1'").fetchone() == (200.0,)


def test_jira_failure_does_not_overwrite_status(conn):
    with conn:
        sync(conn, snap([row()], 100.0))
        counts = sync(conn, snap([row(status="완료", category="done")], 200.0, jira_ok=False))
    assert counts == {}
    assert conn.execute("SELECT jira_status FROM work_unit WHERE id = 'DP-1'").fetchone() == ("진행 중",)


def test_removed_worktree_is_marked(conn):
    with conn:
        sync(conn, snap([row(), row("/r/DP-2-y", "feature/DP-2", None)], 100.0))
        counts = sync(conn, snap([row()], 200.0))
    assert counts == {"worktree_removed": 1}
    assert conn.execute("SELECT removed_at FROM worktree WHERE path = '/r/DP-2-y'").fetchone() == (200.0,)


def test_status_and_log_render(conn):
    with conn:
        sync(conn, snap([row()], 100.0))
        sync(conn, snap([row(pr_state="MERGED")], 200.0))
    text = report.status(conn, 300.0, "/r", show_all=True)
    assert "DP-1" in text and "#7✓dev" in text and "상위 DP-100 에픽" in text
    assert "PR #7 → dev OPEN → MERGED" in report.log(conn, 10)
    assert "PR #7" in report.status(conn, 300.0, "/r", ticket="DP-1")


def test_status_untracked_list(conn):
    with conn:
        sync(conn, snap([row(), row("/r/tmp-x", "tmp/x", None)], 100.0))
    text = report.status(conn, 200.0, "/r", untracked_only=True)
    assert "[티켓 없는 작업] 1건" in text and "tmp-x" in text and "DP-1" not in text


def test_status_sections_use_worked_sessions_and_closed_tickets(conn):
    """'지금 작업 중' 은 실제로 작업한 살아 있는 세션만 셈. 끝난 티켓은 따로 한 줄씩 모음."""
    import os
    with conn:
        sync(conn, snap([row(), row("/r/DP-2-y", "feature/DP-2", None), row("/r/DP-3-z", "feature/DP-3", None,
                                                                          status="완료", category="done")], 100.0))
        conn.execute("INSERT INTO agent_session (session_id, agent, pid, started_at, last_seen_at) "
                     "VALUES ('s1', 'claude', ?, 1, 150)", (os.getpid(),))
        conn.executemany("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, "
                         "worked_at) VALUES ('s1', ?, 1, 150, ?)",
                         [("/r/DP-1-x", 150), ("/r/DP-2-y", None), ("/r/DP-3-z", 150)])
    text = report.status(conn, 200.0, "/r")
    working, rest = text.split("[최근 7일 활동]")
    assert "DP-1 " in working and "DP-2 " not in working and "DP-3 " not in working
    recent, closed = rest.split("[티켓 끝남 · worktree 남음] 1")
    assert "DP-2 " in recent and "참고만" in recent
    assert "DP-3" in closed and "활성 세션 1" in closed
