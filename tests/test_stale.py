"""update 뒤 옛 코드 프로세스: 찾기(stale.py), 스키마 버전 되돌림 방지(store.connect), top 자기 재실행."""
import os
import time
from pathlib import Path

import pytest

from stoner import stale, store, top

# ps -axo pid=,ppid=,lstart=,command= (TZ=UTC, LC_ALL=C) 모양
HOME = "/Users/me/.stoner"  # 설치 폴더를 고정 (conftest 가 HOME 을 테스트마다 임시 폴더로 바꿈)
PS = f"""\
  605     1 Thu Nov 12 01:47:40 2026 {HOME}/venv/bin/python /Users/me/.local/bin/stoner listen --channel telegram
38782 38700 Sun Nov  8 13:09:44 2026 {HOME}/venv/bin/python /Users/me/.local/bin/stoner top
31941 31773 Sun Nov  8 03:29:36 2026 /Users/me/.local/share/uv/tools/stoner/bin/python /Users/me/.local/bin/stoner mcp
42813 33741 Wed Nov 11 16:23:03 2026 {HOME}/venv/bin/stoner-wait claude
62170 61322 Thu Nov 12 02:00:00 2026 {HOME}/venv/bin/stoner-mcp
70000 69999 Thu Nov 12 02:00:00 2026 /usr/bin/python3 -m pytest
70001 69999 Thu Nov 12 02:00:00 2026 /usr/bin/python3 -m stoner hook-wait claude
"""


@pytest.fixture(autouse=True)
def _install_home(monkeypatch):
    monkeypatch.setattr(store, "stoner_home", lambda: Path(HOME))


def test_scan_classifies_stoner_processes():
    procs = {p.pid: p for p in stale.scan(PS)}
    assert {p: (procs[p].kind, procs[p].old_install) for p in procs} == {
        605: ("listen", False), 38782: ("top", False), 31941: ("mcp", True),
        42813: ("wait", False), 62170: ("mcp", False), 70001: ("wait", True)}  # 설치 밖 python 은 옛 설치
    assert procs[42813].ppid == 33741


def test_stale_by_code_and_binary_mtime(tmp_path, monkeypatch):
    import calendar
    monkeypatch.setattr(store, "stoner_home", lambda: tmp_path)
    procs = stale.scan(PS.replace(f"{HOME}/venv/bin/", f"{tmp_path}/"))  # 설치 폴더를 임시 폴더로
    built = calendar.timegm((2026, 11, 12, 1, 47, 0))
    for name in ("stoner-wait", "stoner-mcp"):
        (tmp_path / name).write_text("")
        os.utime(tmp_path / name, (built, built))
    code = calendar.timegm((2026, 11, 12, 1, 47, 20))
    got = {p.pid for p in stale.stale(procs, py_mtime=code)}
    # top(11-08)·옛 설치 mcp·설치 밖 python·update 전 wait 는 옛 것, update 뒤 뜬 listen·mcp 는 새 것
    assert got == {38782, 31941, 42813, 70001}
    (tmp_path / "stoner-wait").unlink()  # 바이너리를 지웠으면(Python 으로 바뀜) 떠 있는 Rust 대기자는 옛 것
    assert 42813 in {p.pid for p in stale.stale(procs, py_mtime=0)}


def test_report_lines(monkeypatch):
    real_scan = stale.scan
    monkeypatch.setattr(stale, "scan", lambda ps_out=None: real_scan(PS))
    monkeypatch.setattr(stale, "code_mtime", lambda pkg=None: time.time())
    conn = store.connect()
    with conn:
        conn.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at, pid) "
                     "VALUES ('d124d62a-0000', 'claude', 0, 0, 31773)")
    lines = stale.report(conn)
    assert lines[0].startswith("옛 코드로 떠 있는 stoner 프로세스")
    mcp = next(line for line in lines if "pid 31941" in line)
    assert "[옛 설치]" in mcp and "세션 d124d62a" in mcp and "다시 시작하면" in mcp
    assert any("top" in line and "스스로 다시 실행" in line for line in lines)
    monkeypatch.setattr(stale, "scan", lambda ps_out=None: [])
    assert stale.report(conn) == [] and stale.status_line() is None


def test_old_code_does_not_roll_back_schema_version(monkeypatch):
    conn = store.connect()  # 지금 코드가 스키마를 맞추고 자기 시각을 남김
    assert conn.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
    assert float(store.get_setting(conn, store.SCHEMA_CODE_TIME, "0")) == store.CODE_TIME
    conn.close()
    # 더 옛 코드 (스키마 버전이 다르고 store.py 가 더 오래됨) 가 열어도 버전을 안 바꿈
    monkeypatch.setattr(store, "SCHEMA_VERSION", 12345)
    monkeypatch.setattr(store, "CODE_TIME", store.CODE_TIME - 3600)
    conn = store.connect()
    assert conn.execute("PRAGMA user_version").fetchone()[0] != 12345
    conn.close()
    # update·setup 은 지금 코드 기준으로 다시 맞춤 (되돌린 소스로 다시 설치한 경우 등)
    conn = store.connect(own_schema=True)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 12345
    assert float(store.get_setting(conn, store.SCHEMA_CODE_TIME, "0")) == store.CODE_TIME


def test_newer_code_takes_over_schema(monkeypatch):
    store.connect().close()
    monkeypatch.setattr(store, "SCHEMA_VERSION", 999)
    monkeypatch.setattr(store, "CODE_TIME", store.CODE_TIME + 3600)
    conn = store.connect()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 999


def test_new_db_without_setting_table(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "new.sqlite"))
    conn = store.connect()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(stale, "code_mtime", lambda pkg=None: 1000.0)
    a = top.App("/tmp", 5)
    return a


def test_top_restarts_when_code_changes_and_idle(app, monkeypatch):
    assert not app.restart_due(time.time())  # 코드 그대로
    monkeypatch.setattr(stale, "code_mtime", lambda pkg=None: 2000.0)
    app.last_input = time.time()
    assert not app.restart_due(time.time()) and "새 버전" in app.message  # 방금 입력함
    assert app.restart_due(time.time() + top.App.RESTART_IDLE + 1)
    app.compose = {"sid": "x", "text": "쓰는 중", "mode": "send"}
    assert not app.restart_due(time.time() + 3600)  # 입력창이 열려 있으면 기다림
    app.compose = None
    app.detail = ("제목", [], "session", "x")
    assert not app.restart_due(app.last_input + top.App.RESTART_IDLE + 1)  # 상세 화면은 더 기다림
    assert app.restart_due(app.last_input + top.App.RESTART_IDLE_DETAIL + 1)


def test_top_resume_state_round_trip(app, monkeypatch):
    app.active, app.on_tabs, app.settings_page = 3, True, "prod"
    app.cursor[3] = 7
    monkeypatch.setenv(top.App.RESUME_ENV, app.resume_state())
    b = top.App("/tmp", 5)
    assert (b.active, b.on_tabs, b.cursor[3], b.settings_page) == (3, True, 7, "prod")
    assert top.App.RESUME_ENV not in os.environ  # 한 번만 이어받음
    monkeypatch.setenv(top.App.RESUME_ENV, "{broken")
    c = top.App("/tmp", 5)
    assert c.active == 1  # 깨진 값은 무시


def test_brew_paths_are_current_install_but_old_cellar_is_not(tmp_path, monkeypatch):
    """#234: Homebrew 설치의 opt 경로·지금 버전 폴더는 지금 설치, 업그레이드 전 Cellar 버전 폴더는 옛 설치."""
    from stoner import distribution
    cellar = tmp_path / "Cellar/stoner"
    (cellar / "0.2.5/libexec/bin").mkdir(parents=True)
    (cellar / "0.2.3/libexec/bin").mkdir(parents=True)
    (tmp_path / "opt").mkdir()
    (tmp_path / "opt/stoner").symlink_to(cellar / "0.2.5")
    monkeypatch.setattr(distribution, "brew_prefix", lambda: tmp_path / "opt/stoner")
    ps = (f"100 1 Thu Nov 12 02:00:00 2026 {tmp_path}/opt/stoner/libexec/bin/stoner-mcp\n"
          f"101 1 Thu Nov 12 02:00:00 2026 {cellar}/0.2.5/libexec/bin/stoner-mcp\n"
          f"102 1 Thu Nov 12 02:00:00 2026 {cellar}/0.2.3/libexec/bin/stoner-mcp\n")
    assert {p.pid: p.old_install for p in stale.scan(ps)} == {100: False, 101: False, 102: True}


def test_mcp_servers_lists_only_stale_mcp(monkeypatch):
    monkeypatch.setattr(stale, "scan", lambda ps_out=None: [
        stale.Proc(1, 10, 0, "mcp", "x", False), stale.Proc(2, 20, 0, "wait", "y", False),
        stale.Proc(3, 30, 0, "mcp", "z", False)])
    monkeypatch.setattr(stale, "stale", lambda ps, py_mtime=None: [p for p in ps if p.pid != 3])
    conn = store.connect()
    with conn:
        conn.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at, pid) "
                     "VALUES ('abcdef12-0000', 'claude', 0, 0, 10)")
    assert stale.mcp_servers(conn) == ["세션 abcdef12"]
    assert stale.mcp_servers() == ["pid 1"]


def test_doctor_reports_stale_mcp_servers(monkeypatch):
    from stoner import setup
    name = "떠 있는 MCP 서버 버전"
    monkeypatch.setattr(stale, "mcp_servers", lambda conn=None: ["세션 abcdef12", "pid 7"])
    row = {c.name: c for c in setup.checks()}[name]
    assert not row.ok and not row.required
    assert row.detail == "옛 코드 2개: 세션 abcdef12, pid 7" and "/mcp" in row.missing_effect
    monkeypatch.setattr(stale, "mcp_servers", lambda conn=None: [])
    assert {c.name: c for c in setup.checks()}[name].ok
