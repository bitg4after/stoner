import json
import sqlite3
from datetime import datetime
from decimal import Decimal

import pytest

from stoner import periodic_check as check
from stoner import store

NOW = datetime(2026, 12, 9, 10, tzinfo=check.KST).timestamp()


def test_local_waits_and_stalled_goal():
    with store.connect() as conn:
        store.insert_session(conn, "test-session", "codex", None, [], "/", 1, NOW - 700)
        conn.execute("INSERT INTO session_wait(session_id,since,reason,target) VALUES (?,?,?,?)",
                     ("test-session", NOW - 601, "permission", "surface:1"))
        conn.execute("INSERT INTO goal(name,desired_state,due_at,created_at,updated_at) VALUES (?,?,?,?,?)",
                     ("example", "goal", NOW + 1, NOW - 9 * 86400, NOW - 9 * 86400))
        conn.execute("INSERT INTO goal_key_result(goal,seq,text,created_at) VALUES (?,?,?,?)",
                     ("example", 1, "result", NOW - 9 * 86400))
    data = check.local_findings(store.db_path(), NOW)
    assert any(key.startswith("approval:") and "surface:1" in item.text for key, item in data.items())
    assert "goal:example" in data


def test_pr_statuses():
    row = {"number": 2, "url": "https://github.com/example/repo/pull/2", "isDraft": False,
           "mergeable": "CONFLICTING", "reviewDecision": "",
           "latestReviews": [], "reviewRequests": [{"login": "reviewer"}],
           "statusCheckRollup": [{"name": "CI", "conclusion": "FAILURE"}]}
    found = check.pr_findings("example/repo", [row])
    assert set(found) == {"pr:example/repo:2:ci", "pr:example/repo:2:conflict", "pr:example/repo:2:review"}
    assert not check.pr_findings("example/repo", [{**row, "isDraft": True, "statusCheckRollup": [],
                                                   "mergeable": "MERGEABLE"}])


def test_state_retains_alerts_when_source_is_down_and_retries_failed_send(tmp_path):
    path = tmp_path / "state.json"
    sent = []
    active = {"repo:one": check.Finding("a", "PR failed"), "local:one": check.Finding("a", "wait")}
    assert check.notify(path, active, set(), sent.append) == 2
    assert len(sent) == 1
    assert check.notify(path, {}, {"repo:"}, sent.append) == 0
    assert check.notify(path, {"repo:one": active["repo:one"]}, set(), sent.append) == 0

    def fail(_):
        raise RuntimeError("send failed")

    changed = {"repo:one": check.Finding("b", "PR changed")}
    with pytest.raises(RuntimeError):
        check.notify(path, changed, set(), fail)
    assert check.notify(path, changed, set(), sent.append) == 1


def test_listener_recovers_without_inbound(tmp_path):
    path = tmp_path / "listen.log"
    path.write_text("2026-12-09 09:58:00 받기 실패: getUpdates\n")
    assert check.listener_status(path, NOW, check.KST)[0] == "error"
    with path.open("a") as log:
        log.write("2026-12-09 09:59:00 stoner-poll-ok telegram\n")
    assert check.listener_status(path, NOW, check.KST)[0] == "ok"
    assert check.listener_status(path, NOW + 600, check.KST)[0] == "stale"


def test_bfc_uses_receipt_and_verified_net(tmp_path):
    export = tmp_path / "snapshot"
    (export / "db").mkdir(parents=True)
    (export / "exported_at").write_text(str(int(NOW)))
    (tmp_path / "bfc-bp100-daily.sent").write_text("2026-12-08 #abcdef01\n")
    ledger = export / check.BFC_LEDGER
    with sqlite3.connect(ledger) as conn:
        conn.executescript("""
            CREATE TABLE attempts(scope,settled_day,state,result);
            CREATE TABLE scopes(scope,halt_reason);
            INSERT INTO scopes VALUES ('bfc-live-1m','operator');
        """)
        result = dict(status="completed", integrity_error=None, balance_status="matched", matched_pnl_krw="-3.50")
        conn.execute("INSERT INTO attempts VALUES (?,?,?,?)",
                     ("bfc-live-1m", "2026-12-08", "closed", json.dumps(result)))
    findings, net = check.bfc_ledger(export, NOW)
    receipt_findings, sent = check.bfc_receipt(export, datetime.fromtimestamp(NOW, check.KST))
    assert not receipt_findings
    assert set(findings) == {"bfc:halt", "bfc:net"}
    assert (net, sent) == (Decimal("-3.50"), True)
    with pytest.raises(ValueError):
        check.bfc_ledger(export, NOW + 601)


def test_report_escapes_model_text():
    page = check.render_summary("<done>", ["a & b"], datetime.fromtimestamp(NOW, check.KST))
    assert "&lt;done&gt;" in page
    assert "a &amp; b" in page


def test_check_and_summary_in_minimal_environment(tmp_path):
    import os
    import plistlib
    import subprocess
    import sys
    from pathlib import Path

    with store.connect() as conn:
        conn.execute("INSERT INTO goal(name,desired_state,due_at,created_at,updated_at) VALUES (?,?,?,?,?)",
                     ("example", "goal", 1, 1, 1))
        conn.execute("INSERT INTO goal_key_result(goal,seq,text,created_at) VALUES (?,?,?,?)",
                     ("example", 1, "result", 1))
    stoner_home = tmp_path / "stoner-home"
    home = tmp_path / "empty-home"
    home.mkdir()
    store.db_path().with_name("listen.log").write_text(
        datetime.now().strftime("%Y-%m-%d %H:%M:%S") + " stoner-poll-ok telegram\n"
    )
    bins = tmp_path / "bin"
    bins.mkdir()
    for name, script in {
        "gh": "#!/bin/sh\nprintf '[]\\n'\n",
        "claude": (
            "#!/bin/sh\n"
            'case "$*" in *--strict-mcp-config*--mcp-config*) ;; *) exit 3 ;; esac\n'
            "/bin/cat >/dev/null\nprintf '진행 요약\\n'\n"
        ),
    }.items():
        tool = bins / name
        tool.write_text(script)
        tool.chmod(0o755)

    env = {"HOME": str(home), "PATH": f"{bins}:/usr/bin:/bin", "STONER_DB": os.environ["STONER_DB"],
           "STONER_HOME": str(stoner_home), "PYTHONPATH": str(Path(check.__file__).parents[1])}

    def run(*args):
        return subprocess.run([sys.executable, "-m", "stoner.entry", "check", *args],
                              env=env, text=True, capture_output=True, check=True).stdout

    assert "목표 #example" in run()
    assert not stoner_home.exists()
    assert "새 알림 1건" in run("--notify")
    assert "새 알림 0건" in run("--notify")
    with sqlite3.connect(store.db_path()) as conn:
        count, = conn.execute("SELECT COUNT(*) FROM message WHERE to_type='role' AND priority='wake'").fetchone()
        assert count == 1

    report = Path(run("--summary").strip())
    assert report.parent == stoner_home / "data" / "reports"
    assert "진행 요약" in report.read_text()
    plist = plistlib.loads(run("--summary", "--telegram", "--print-launch-agent").encode())
    assert plist["StartCalendarInterval"] == [{"Hour": 9, "Minute": 0}, {"Hour": 22, "Minute": 0}]
    assert "--telegram" in plist["ProgramArguments"]
    assert plistlib.loads(run("--notify", "--print-launch-agent").encode())["StartInterval"] == 300
