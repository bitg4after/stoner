"""L1 최소 프리셋 (docs/design/l1.md): 코어만 켜고 확장은 끈 설치, 꺼진 확장 안내, 기존 설치 불변."""
import json
import stat
import sys

import pytest

from stoner import features, install, store

EXTENSIONS = ("report", "goals", "clean", "search", "agentnet", "practice")


def _conn():
    return store.connect()


def _settings(conn) -> dict:
    return dict(conn.execute("SELECT key, value FROM setting").fetchall())


def _run_cli(monkeypatch, *argv):
    from stoner import cli
    monkeypatch.setattr(sys, "argv", ["stoner", *argv])
    cli.main()


@pytest.fixture
def setup_env(tmp_path, monkeypatch):
    """setup.setup 를 실제 hook·MCP·launchd 없이 돌림. 일어난 일은 calls 에 남김."""
    from stoner import hooks_install, lifecycle, scanner, setup
    work = tmp_path / "work"
    (work / "repo" / ".git").mkdir(parents=True)
    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.delenv("STONER_ROOT", raising=False)
    monkeypatch.setattr(setup, "_which", lambda name: None)
    monkeypatch.setattr(setup, "setup_ingress", lambda *args: [])
    calls = []
    for module, name in ((lifecycle, "ensure_layout"), (scanner, "install"), (hooks_install, "install"),
                         (hooks_install, "install_cmux_permissions"), (install, "install_mcp"),
                         (install, "install_skill")):
        monkeypatch.setattr(module, name, lambda *a, _n=name, **k: calls.append(_n))
    monkeypatch.setattr(install, "install_schedule", lambda *a, **k: calls.append("install_schedule"))
    monkeypatch.setattr(install, "PLIST", tmp_path / "no-such.plist")
    asked = []
    monkeypatch.setattr(install, "_ask", lambda q, default=False: asked.append(q) or False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    return {"work": work, "calls": calls, "asked": asked, "tmp": tmp_path}


# --- 읽기: 설정이 없는 기존 설치는 모든 기능이 그대로 ---------------------------------------------

def test_install_without_preset_keeps_every_feature():
    conn = _conn()
    assert features.preset(conn) is None
    for name in EXTENSIONS:
        assert features.is_enabled(conn, name)
    assert features.gate_command("report") is None


def test_manifest_maps_features_to_commands_steps_and_core_services():
    names = set(features.FEATURES)
    assert names == set(EXTENSIONS)
    for f in features.FEATURES.values():
        assert f.commands or f.mcp_tools
        assert set(f.requires) <= set(features.CORE)
    assert "net" in features.FEATURES["agentnet"].commands
    assert features.FEATURES["agentnet"].optional_deps  # eth-account·cryptography
    assert {"clean", "gc"} <= set(features.FEATURES["clean"].commands)
    assert features.command_feature("status") is None and features.command_feature("send") is None


# --- 최소 프리셋 ---------------------------------------------------------------------------

def test_minimal_turns_extensions_off_and_core_on():
    conn = _conn()
    with conn:
        features.apply_preset(conn, "minimal")
    assert features.preset(conn) == "minimal"
    assert _settings(conn)[features.MANIFEST_KEY] == str(features.MANIFEST_VERSION)
    for name in EXTENSIONS:
        assert not features.is_enabled(conn, name)
    for core_cmd in ("status", "send", "inbox", "ack", "listen", "approval", "run", "who", "memo", "task"):
        assert features.gate_command(core_cmd) is None, core_cmd


@pytest.mark.parametrize("argv, feature", [
    (["report", "daily"], "report"), (["goal"], "goals"), (["clean"], "clean"), (["gc"], "clean"),
    (["search", "foo"], "search"), (["net", "status"], "agentnet"), (["practice"], "practice"),
    (["tutorial"], "practice"), (["install-schedule", "--report", "daily"], "report"),
])
def test_disabled_command_prints_one_line_hint_and_fails(monkeypatch, capsys, argv, feature):
    conn = _conn()
    with conn:
        features.apply_preset(conn, "minimal")
    conn.close()
    with pytest.raises(SystemExit) as exc:
        _run_cli(monkeypatch, *argv)
    assert exc.value.code == 2
    err = capsys.readouterr().err.strip().splitlines()
    assert len(err) == 1
    assert f"stoner feature enable {feature}" in err[0]


def test_plain_install_schedule_is_not_report(monkeypatch):
    assert features.gate_command("install-schedule", report=None) is None


def test_mcp_tool_of_disabled_extension_returns_hint():
    from stoner import mcp_server
    conn = _conn()
    with conn:
        features.apply_preset(conn, "minimal")
    for tool, feature in (("goal", "goals"), ("report", "report"), ("search", "search")):
        with pytest.raises(features.Disabled, match=f"stoner feature enable {feature}"):
            mcp_server.call(tool, {"kind": "daily", "words": "x"})
    reply = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": "goal", "arguments": {}}})
    assert reply["result"]["isError"] and "stoner feature enable goals" in reply["result"]["content"][0]["text"]


def test_listen_skips_agentnet_entirely_when_disabled(monkeypatch):
    from stoner import ingress
    from stoner.agentnet import inbox
    conn = _conn()
    with conn:
        features.apply_preset(conn, "minimal")
    monkeypatch.setattr(inbox, "configured", lambda c: (_ for _ in ()).throw(AssertionError("agentnet touched")))
    ingress.flush_net(conn, object(), 0.0, log=lambda *_: None)


# --- 켜기·끄기: 기록은 그대로 -------------------------------------------------------------

def _seed_records(conn):
    now = 1_700_000_000.0
    with conn:
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, summary, state, created_at) "
                     "VALUES ('tok1', 's1', 'permission', 'git status', 'answered', ?)", (now,))
        conn.execute("INSERT INTO user_run (id, path, sha256, size, summary, requester, state, created_at, expires_at) "
                     "VALUES ('r1', '/tmp/x.sh', 'ab', 1, 'x', 'user', 'done', ?, ?)", (now, now + 60))


def _counts(conn):
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name != 'setting'")]
    return {t: conn.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tables}


def test_enable_and_disable_keep_records(capsys):
    conn = _conn()
    _seed_records(conn)
    with conn:
        features.apply_preset(conn, "minimal")
    before = _counts(conn)
    with conn:
        features.enable(conn, "report")
    assert features.is_enabled(conn, "report") and not features.is_enabled(conn, "goals")
    with conn:
        features.disable(conn, "report")
        features.enable(conn, "agentnet")
    assert not features.is_enabled(conn, "report")
    assert _counts(conn) == before
    assert conn.execute("SELECT state FROM remote_ask WHERE token = 'tok1'").fetchone() == ("answered",)
    assert conn.execute("SELECT state FROM user_run WHERE id = 'r1'").fetchone() == ("done",)


def test_enable_is_idempotent_and_unknown_name_fails():
    conn = _conn()
    with conn:
        features.apply_preset(conn, "minimal")
        features.enable(conn, "goals")
        features.enable(conn, "goals")
    assert features.enabled_names(conn) == ["goals"]
    with pytest.raises(SystemExit):
        features.enable(conn, "nope")


def test_disable_on_legacy_install_records_the_rest_enabled():
    conn = _conn()
    with conn:
        features.disable(conn, "search")
    assert features.preset(conn) is None  # 프리셋을 고른 적은 없음
    assert not features.is_enabled(conn, "search")
    assert all(features.is_enabled(conn, n) for n in EXTENSIONS if n != "search")


def test_full_restores_every_command():
    conn = _conn()
    with conn:
        features.apply_preset(conn, "minimal")
        features.apply_preset(conn, "full")
    assert all(features.is_enabled(conn, n) for n in EXTENSIONS)
    assert features.gate_command("report") is None


def test_feature_cli_lists_and_toggles(monkeypatch, capsys):
    monkeypatch.setenv("STONER_LANG", "en")
    conn = _conn()
    with conn:
        features.apply_preset(conn, "minimal")
    conn.close()
    _run_cli(monkeypatch, "feature")
    out = capsys.readouterr().out
    assert "preset: minimal" in out and "report" in out and "off" in out
    _run_cli(monkeypatch, "feature", "enable", "report")
    capsys.readouterr()
    assert features.is_enabled(_conn(), "report")
    _run_cli(monkeypatch, "feature", "disable", "report")
    assert not features.is_enabled(_conn(), "report")


# --- setup --preset -------------------------------------------------------------------------

def test_setup_without_preset_writes_no_preset_metadata(setup_env):
    from stoner import setup
    setup.setup(str(setup_env["work"]), False, False)
    keys = _settings(_conn())
    assert features.PRESET_KEY not in keys and features.FEATURES_KEY not in keys and features.MANIFEST_KEY not in keys


def test_setup_minimal_on_fresh_home(setup_env, capsys):
    from stoner import setup
    setup.setup(str(setup_env["work"]), False, False, preset="minimal")
    conn = _conn()
    assert features.preset(conn) == "minimal" and features.enabled_names(conn) == []
    assert "install_schedule" not in setup_env["calls"]
    assert not any("stoner sync" in q for q in setup_env["asked"])  # 주기 sync 는 확장 쪽, 묻지 않음
    assert {"install", "install_mcp", "install_skill"} <= set(setup_env["calls"])  # 코어 hook·MCP 는 그대로
    out = capsys.readouterr().out
    assert "stoner tutorial" not in out
    assert "install-listen --channel telegram" in out
    assert features.PROGRESS_KEY not in _settings(conn)
    assert not list(features.snapshot_dir().glob("*.json")) if features.snapshot_dir().exists() else True


def test_setup_minimal_is_idempotent(setup_env):
    from stoner import setup
    setup.setup(str(setup_env["work"]), False, False, preset="minimal")
    first = _settings(_conn())
    setup.setup(str(setup_env["work"]), False, False, preset="minimal")
    assert _settings(_conn()) == first
    snaps = list(features.snapshot_dir().glob("*.json")) if features.snapshot_dir().exists() else []
    assert snaps == []


def test_setup_minimal_on_existing_install_snapshots_settings_first(setup_env, capsys):
    from stoner import setup
    conn = _conn()
    with conn:
        store.set_setting(conn, "root", str(setup_env["work"]))
        store.set_setting(conn, "jira_url", "https://example.atlassian.net/browse/")
    conn.close()
    setup.setup(None, False, False, preset="minimal")
    snaps = sorted(features.snapshot_dir().glob("*.json"))
    assert len(snaps) == 1
    saved = json.loads(snaps[0].read_text())
    assert set(saved["settings"]) == set(features.SNAPSHOT_KEYS)  # 프리셋·setup 이 바꾸는 키만
    assert saved["settings"]["root"] == str(setup_env["work"])
    assert saved["settings"][features.PRESET_KEY] is None  # 없던 값은 null (되돌릴 때 지움)
    assert "jira_url" not in saved["settings"]
    assert stat.S_IMODE(snaps[0].stat().st_mode) == 0o600
    assert str(snaps[0]) in capsys.readouterr().out
    assert _settings(_conn())["jira_url"] == "https://example.atlassian.net/browse/"  # 사용자 설정은 그대로


def test_setup_minimal_on_existing_install_leaves_schedules_alone(setup_env, capsys):
    from stoner import setup
    plist = setup_env["tmp"] / "sync.plist"
    plist.write_text("x")
    install.PLIST = plist  # monkeypatch 가 fixture 끝에 되돌림
    setup.setup(str(setup_env["work"]), False, False, preset="minimal")
    assert plist.read_text() == "x"
    assert "uninstall" not in " ".join(setup_env["calls"])


def test_setup_preview_enumerates_plan_and_writes_nothing(setup_env, capsys):
    from stoner import setup
    setup.setup(str(setup_env["work"]), False, True, preset="minimal")
    out = capsys.readouterr().out
    for word in ("hooks", "services", "prompts", "optional packages", "telegram", "report", "eth-account"):
        assert word in out.lower(), word
    keys = _settings(_conn())
    assert features.PRESET_KEY not in keys and features.FEATURES_KEY not in keys


def test_interrupted_setup_shows_unfinished_step_and_resumes(setup_env, monkeypatch, capsys):
    from stoner import hooks_install, setup

    def boom(*a, **k):
        raise RuntimeError("interrupted")
    monkeypatch.setattr(hooks_install, "install", boom)
    with pytest.raises(RuntimeError):
        setup.setup(str(setup_env["work"]), False, False, preset="minimal")
    assert features.PROGRESS_KEY in _settings(_conn())
    capsys.readouterr()
    monkeypatch.setattr(hooks_install, "install", lambda *a, **k: None)
    setup.setup(str(setup_env["work"]), False, False, preset="minimal")
    out = capsys.readouterr().out
    assert "unfinished" in out and "hooks" in out
    assert features.PROGRESS_KEY not in _settings(_conn())


def test_cli_setup_preset_flag_and_skips_prod_branch(setup_env, monkeypatch):
    from stoner import cli
    seen = {}
    monkeypatch.setattr("stoner.setup.setup", lambda *a, **k: seen.update(k))
    monkeypatch.setattr(cli, "cmd_sync", lambda *a, **k: None)
    monkeypatch.setattr("stoner.importer.run", lambda *a, **k: None)
    monkeypatch.setattr(cli, "cmd_prod_branch", lambda *a, **k: seen.setdefault("prod", True))
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *a: "")
    _run_cli(monkeypatch, "setup", "--preset", "minimal", "--root", str(setup_env["work"]))
    assert seen["preset"] == "minimal" and "prod" not in seen


# --- PR #182 리뷰 1차 -------------------------------------------------------------------------

def test_snapshot_leaves_out_secret_settings_and_secret_looking_values():
    conn = _conn()
    with conn:
        store.set_setting(conn, "slack_webhook", "https://hooks.slack.com/services/T000/B000/XXXXSECRET")
        store.set_setting(conn, "dispatcher_command", "run --token ghp_" + "a" * 36)
        store.set_setting(conn, "summarizer", "llm --password hunter2-plaintext -p")  # 이름·모양으로는 못 알아보는 비밀
        features.apply_preset(conn, "minimal")
    path = features.snapshot(conn)
    text = path.read_text()
    saved = json.loads(text)
    assert "XXXXSECRET" not in text and "ghp_" not in text and "hunter2" not in text
    assert set(saved["settings"]) == set(features.SNAPSHOT_KEYS)
    assert saved["settings"][features.PRESET_KEY] == "minimal" and saved["settings"][features.FEATURES_KEY] == ""


def test_snapshot_is_taken_before_setup_writes_root_or_progress(setup_env):
    from stoner import setup
    old = setup_env["tmp"] / "old-root"
    (old / "r" / ".git").mkdir(parents=True)
    conn = _conn()
    with conn:
        store.set_setting(conn, "root", str(old))
    conn.close()
    setup.setup(str(setup_env["work"]), False, False, preset="minimal")
    saved = json.loads(sorted(features.snapshot_dir().glob("*.json"))[0].read_text())["settings"]
    assert saved["root"] == str(old)
    assert saved[features.PROGRESS_KEY] is None and saved[features.PRESET_KEY] is None


def _tool_names(reply):
    return {t["name"] for t in reply["result"]["tools"]}


def test_python_mcp_lists_only_enabled_tools():
    from stoner import mcp_server
    req = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    assert {"goal", "report", "search"} <= _tool_names(mcp_server.handle(req))
    conn = _conn()
    with conn:
        features.apply_preset(conn, "minimal")
    names = _tool_names(mcp_server.handle(req))
    assert not {"goal", "report", "search"} & names and {"send", "inbox", "ack", "status"} <= names
    with conn:
        features.enable(conn, "report")
    assert "report" in _tool_names(mcp_server.handle(req))


def test_tool_feature_map_matches_shared_manifest():
    from stoner import shared
    assert shared.feature_tools() == {t: f.name for f in features.FEATURES.values() for t in f.mcp_tools}
    assert set(shared.feature_tools()) <= {t["name"] for t in shared.mcp_tools()}


def test_rust_mcp_lists_only_enabled_tools(native_dir, tmp_path):
    import subprocess
    from tests.test_native_compare import base_env, seed_db
    (tmp_path / "home").mkdir()
    seed_db(tmp_path / "db.sqlite", lambda c: features.apply_preset(c, "minimal"))
    reqs = [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}]

    def names():
        r = subprocess.run([str(native_dir / "stoner-mcp")], input=json.dumps(reqs[0]) + "\n", capture_output=True,
                           text=True, env=base_env(tmp_path), timeout=30)
        return _tool_names(json.loads(r.stdout.splitlines()[0]))
    assert not {"goal", "report", "search"} & names() and "send" in names()
    seed_db(tmp_path / "db.sqlite", lambda c: features.enable(c, "search"))
    assert "search" in names() and "goal" not in names()


def test_agentnet_button_refused_while_off_and_held_item_kept():
    from stoner import ingress
    from stoner.agentnet import inbox
    from stoner.channels import Inbound
    conn = _conn()
    e1 = "ab" * 32
    with conn:
        store.set_setting(conn, "telegram_allowed_users", "111")
        store.set_setting(conn, "telegram_chat", "55")
        conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, author_name, text, status, "
                     "received_at, reaction) VALUES ('net', ?, '', 'r/5', 'r/5', 'x', 'held', 0, '55:2')", (f"{e1}.5",))
        features.apply_preset(conn, "minimal")
    data = f"{inbox.APPROVE}:{inbox.button_key(e1)}"
    m = Inbound("telegram", "cb:1", "55", "111", "me", data, "55:2", False, True, callback_id="1")
    done = ingress.ingest(conn, [m], "1", "telegram", 100.0)
    assert "stoner feature enable agentnet" in (done[0][1].callback or "")
    assert conn.execute("SELECT status FROM inbound WHERE channel = 'net'").fetchone()[0] == "held"
    assert conn.execute("SELECT count(*) FROM message WHERE sender = 'external:net'").fetchone()[0] == 0


def test_concurrent_enables_both_survive(tmp_path):
    import threading
    import time as _time
    conn = _conn()
    with conn:
        features.apply_preset(conn, "minimal")
    conn.close()
    real = features.enabled_names
    first = threading.Event()

    def slow(c):
        names = real(c)
        if threading.current_thread().name == "a":
            first.set()
            _time.sleep(0.4)  # 읽은 뒤 쓰기 전 — 다른 쪽이 끼어들 틈
        return names
    features.enabled_names = slow
    try:
        def run(name):
            c = store.connect()
            try:
                with c:
                    features.enable(c, name)
            finally:
                c.close()
        a = threading.Thread(target=run, args=("search",), name="a")
        a.start()
        first.wait(2)
        b = threading.Thread(target=run, args=("goals",), name="b")
        b.start()
        a.join(5)
        b.join(5)
    finally:
        features.enabled_names = real
    assert set(features.enabled_names(_conn())) == {"search", "goals"}


def test_report_off_still_allows_removing_existing_schedule():
    conn = _conn()
    with conn:
        features.apply_preset(conn, "minimal")
    conn.close()
    assert features.gate_command("install-schedule", report="weekly", uninstall=True) is None
    assert features.gate_command("install-schedule", report="weekly") is not None


def test_cli_uninstall_report_schedule_reaches_uninstall(monkeypatch):
    seen = []
    monkeypatch.setattr(install, "install_report_schedule", lambda *a, **k: seen.append(a))
    conn = _conn()
    with conn:
        features.apply_preset(conn, "minimal")
    conn.close()
    _run_cli(monkeypatch, "install-schedule", "--report", "weekly", "--uninstall", "--dry-run")
    assert seen


def test_weekly_report_nudge_is_silent_while_report_off(monkeypatch):
    from datetime import datetime
    from stoner import nudge
    monday_late = datetime(2026, 12, 7, 23, 0).timestamp()  # 월요일, 기본 시각(0:00) 지남
    monkeypatch.delenv("STONER_NO_REPORT_NUDGE", raising=False)
    conn = _conn()
    assert nudge.weekly(conn, monday_late)  # 켜진 상태에서는 권유
    with conn:
        conn.execute("DELETE FROM setting WHERE key = ?", (nudge.NEXT_AT,))
        features.apply_preset(conn, "minimal")
    assert nudge.weekly(conn, monday_late) is None
    assert store.get_setting(conn, nudge.NEXT_AT, "")  # 다음 확인 시각은 남겨 Rust hook 이 매번 넘기지 않게
