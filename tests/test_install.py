import json

from stoner import install


def test_schedule_plist_runs_quiet_sync_with_fixed_path():
    data = install.schedule_plist(600)
    assert data["ProgramArguments"][1:] == ["sync", "--quiet"]
    assert data["StartInterval"] == 600
    assert "/usr/bin" in data["EnvironmentVariables"]["PATH"].split(":")


def test_skill_source_exists():
    assert (install.SKILL_SRC / "SKILL.md").exists()


def test_codex_auto_approve_adds_readonly_tools_once(tmp_path, monkeypatch):
    from stoner import install
    config = tmp_path / "config.toml"
    config.write_text('[mcp_servers.stoner]\ncommand = "stoner"\nargs = ["mcp"]\n\n[mcp_servers.stoner.tools.who]\napproval_mode = "approve"\n')
    monkeypatch.setattr(install, "CODEX_CONFIG", config)
    assert install.codex_auto_approve(install.READONLY_TOOLS, dry_run=True) == ["status", "inbox", "report", "memos"]
    assert "tools.report" not in config.read_text()  # dry-run 은 안 씀
    assert install.codex_auto_approve(install.READONLY_TOOLS, dry_run=False) == ["status", "inbox", "report", "memos"]
    assert install.codex_auto_approve(install.READONLY_TOOLS, dry_run=False) == []  # 두 번째는 추가 없음
    text = config.read_text()
    assert text.count('approval_mode = "approve"') == 5 and "tools.send" not in text and "tools.memo]" not in text
    import tomllib
    assert tomllib.loads(text)["mcp_servers"]["stoner"]["tools"]["report"] == {"approval_mode": "approve"}


def _fake_claude(tmp_path, monkeypatch, registered: str | None):
    """claude CLI 대신 호출을 기록하는 가짜 (실제 ~/.claude 설정을 건드리지 않음)."""
    import subprocess
    calls = []

    def run(args, **kw):
        calls.append(args)
        if args[:3] == ["claude", "mcp", "get"]:
            if registered is None:
                return subprocess.CompletedProcess(args, 1, "", "not found")
            cmd, _, rest = registered.partition(" ")
            return subprocess.CompletedProcess(args, 0, f"stoner:\n  Scope: User config\n  Command: {cmd}\n  Args: {rest}\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(install.subprocess, "run", run)
    monkeypatch.setattr(install.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(install, "CODEX_CONFIG", tmp_path / "config.toml")
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    from stoner import lifecycle
    monkeypatch.setattr(lifecycle, "in_home_venv", lambda: True)
    return calls


def test_mcp_registers_rust_server_when_built(tmp_path, monkeypatch):
    from stoner import scanner
    calls = _fake_claude(tmp_path, monkeypatch, registered=None)
    monkeypatch.setattr(scanner, "native_ready", lambda: True)
    monkeypatch.setattr(scanner, "bin_dir", lambda: tmp_path / "venv/bin")
    (tmp_path / "config.toml").write_text('model = "x"\n')
    install.install_mcp(dry_run=False, codex_approve=False)
    rust = str(tmp_path / "venv/bin/stoner-mcp")
    assert ["claude", "mcp", "add", "--scope", "user", "stoner", "--", rust] in calls
    import tomllib
    assert tomllib.loads((tmp_path / "config.toml").read_text())["mcp_servers"]["stoner"] == {"command": rust, "args": []}


def test_mcp_registration_follows_binary(tmp_path, monkeypatch, capsys):
    """이미 등록된 명령이 지금 모양과 다르면 Claude 는 remove→add, Codex 는 command·args 만 바꿈 (하위 표는 그대로).
    only_update 는 등록 안 된 곳에 새로 등록하지 않음."""
    from stoner import scanner
    rust = str(tmp_path / "venv/bin/stoner-mcp")
    calls = _fake_claude(tmp_path, monkeypatch, registered="/bin/stoner mcp")
    monkeypatch.setattr(scanner, "native_ready", lambda: True)
    monkeypatch.setattr(scanner, "bin_dir", lambda: tmp_path / "venv/bin")
    cfg = tmp_path / "config.toml"
    cfg.write_text('[mcp_servers.stoner]\ncommand = "/bin/stoner"\nargs = ["mcp"]\n\n'
                   '[mcp_servers.stoner.tools.who]\napproval_mode = "approve"\n\n[other]\nx = 1\n')
    install.install_mcp(dry_run=False, only_update=True)
    assert ["claude", "mcp", "remove", "--scope", "user", "stoner"] in calls
    assert ["claude", "mcp", "add", "--scope", "user", "stoner", "--", rust] in calls
    import tomllib
    data = tomllib.loads(cfg.read_text())
    assert data["mcp_servers"]["stoner"]["command"] == rust and data["mcp_servers"]["stoner"]["args"] == []
    assert data["mcp_servers"]["stoner"]["tools"]["who"] == {"approval_mode": "approve"} and data["other"] == {"x": 1}
    # Rust 바이너리를 지우면 다시 Python 명령으로
    calls.clear()
    monkeypatch.setattr(scanner, "native_ready", lambda: False)
    _fake_claude(tmp_path, monkeypatch, registered=rust)
    install.install_mcp(dry_run=False, only_update=True)
    assert tomllib.loads(cfg.read_text())["mcp_servers"]["stoner"]["args"] == ["mcp"]
    # 같으면 아무것도 안 바꿈, 등록 안 된 곳은 only_update 로 새로 등록하지 않음
    calls = _fake_claude(tmp_path, monkeypatch, registered=None)
    cfg.write_text('model = "x"\n')
    install.install_mcp(dry_run=False, only_update=True)
    assert not any(c[:3] == ["claude", "mcp", "add"] for c in calls) and cfg.read_text() == 'model = "x"\n'


# ---------- setup: dispatcher_command·listen 상시 실행 ----------

import pytest


@pytest.fixture
def ingress_setup(tmp_path, monkeypatch):
    """실제 LaunchAgents·launchctl 대신 임시 폴더와 기록용 가짜. 질문 답은 answers 로 정함."""
    from stoner import ingress, setup, store
    monkeypatch.setattr(install, "LAUNCH_AGENTS", tmp_path / "LaunchAgents")
    monkeypatch.setattr(setup.sys, "platform", "darwin")
    monkeypatch.setattr(ingress, "detect_launcher", lambda: "cmux")
    monkeypatch.setattr(ingress, "installed_launchers", lambda: ["cmux", "tmux", "orca"])
    state = {"answers": [], "asked": [], "listen": [], "channels": []}

    def choose(tools, default):
        state["asked"].append((tools, default))
        return state["answers"].pop(0)
    monkeypatch.setattr(setup, "_choose_launcher", choose)
    monkeypatch.setattr(install, "install_listen", lambda ch, dry_run, uninstall: state["listen"].append(ch))
    monkeypatch.setattr(setup, "linked_channels", lambda conn: state["channels"])
    state["get"] = lambda: store.get_setting(store.connect(), "dispatcher_command", "")
    return state


def test_setup_asks_dispatcher_but_not_listen(ingress_setup):
    from stoner import setup
    ingress_setup.update(answers=["cmux"], channels=["slack"])
    notes = setup.setup_ingress(dry_run=False, interactive=True)
    assert ingress_setup["get"]() == "preset:cmux"
    assert ingress_setup["listen"] == [] and ingress_setup["asked"] == [(["cmux", "tmux", "orca"], "cmux")]
    assert notes == ["slack 채널 메시지 받기 상시 실행: stoner install-listen --channel slack"]


def test_setup_declined_saves_nothing_and_leaves_hint(ingress_setup):
    from stoner import setup
    ingress_setup.update(answers=[None], channels=["slack"])
    notes = setup.setup_ingress(dry_run=False, interactive=True)
    assert ingress_setup["get"]() == "" and ingress_setup["listen"] == []
    assert notes == ["slack 채널 메시지 받기 상시 실행: stoner install-listen --channel slack"]


def test_setup_non_interactive_saves_dispatcher_only(ingress_setup):
    from stoner import setup
    ingress_setup.update(channels=["telegram"])
    notes = setup.setup_ingress(dry_run=False, interactive=False)
    assert ingress_setup["get"]() == "preset:cmux"
    assert ingress_setup["asked"] == [] and ingress_setup["listen"] == []
    assert "stoner install-listen --channel telegram" in notes[0]


def test_setup_lets_user_pick_other_installed_tool(ingress_setup, capsys):
    """감지값(cmux)이 기본이어도 설치된 다른 도구를 고를 수 있음. preset 이라 승인 없이 실행 가능."""
    from stoner import ingress, setup, store
    ingress_setup.update(answers=["orca"])
    setup.setup_ingress(dry_run=False, interactive=True)
    assert ingress_setup["get"]() == "preset:orca"
    assert ingress.dispatcher_template(store.connect()) == (ingress.DISPATCHER_TEMPLATES["orca"], True)
    out = capsys.readouterr().out
    assert "1) cmux (감지)" in out and "3) orca\n" in out


def test_setup_lists_detected_tool_even_if_not_in_installed(ingress_setup, monkeypatch):
    from stoner import ingress, setup
    monkeypatch.setattr(ingress, "installed_launchers", lambda: ["tmux"])
    ingress_setup.update(answers=[None])
    setup.setup_ingress(dry_run=False, interactive=True)
    assert ingress_setup["asked"] == [(["cmux", "tmux"], "cmux")]


@pytest.mark.parametrize("typed, want", [(["", ], "cmux"), (["2"], "tmux"), (["9", "x", "n"], None), (["no"], None)])
def test_choose_launcher_reads_number_enter_or_n(monkeypatch, typed, want):
    from stoner import setup
    monkeypatch.setattr(setup.sys.stdin, "isatty", lambda: True, raising=False)
    answers = iter(typed)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert setup._choose_launcher(["cmux", "tmux"], "cmux") == want


def test_choose_launcher_without_tty_skips(monkeypatch):
    from stoner import setup
    monkeypatch.setattr(setup.sys.stdin, "isatty", lambda: False, raising=False)
    assert setup._choose_launcher(["cmux"], "cmux") is None


def test_setup_keeps_existing_dispatcher_and_skips_installed_listen(ingress_setup):
    from stoner import setup, store
    conn = store.connect()
    with conn:
        store.set_setting(conn, "dispatcher_command", "my-own {claude}")
    install.listen_plist_path().parent.mkdir(parents=True)
    install.listen_plist_path().write_text("x")
    ingress_setup.update(channels=["slack"])
    assert setup.setup_ingress(dry_run=False, interactive=True) == []
    assert ingress_setup["get"]() == "my-own {claude}" and ingress_setup["asked"] == []


def test_setup_without_channel_or_tool(ingress_setup, monkeypatch):
    from stoner import ingress, setup
    monkeypatch.setattr(ingress, "detect_launcher", lambda: None)
    monkeypatch.setattr(ingress, "installed_launchers", list)
    notes = setup.setup_ingress(dry_run=False, interactive=True)
    assert ingress_setup["asked"] == [] and ingress_setup["get"]() == ""
    assert len(notes) == 1 and "dispatcher_command" in notes[0]


def test_setup_dry_run_changes_nothing(ingress_setup):
    from stoner import setup
    ingress_setup.update(channels=["slack"])
    setup.setup_ingress(dry_run=True, interactive=True)
    assert ingress_setup["get"]() == "" and ingress_setup["asked"] == [] and ingress_setup["listen"] == []


def test_doctor_shows_dispatcher_and_listen_lines(ingress_setup):
    from stoner import setup, store
    rows = {c.name: c for c in setup.checks()}
    assert not rows["dispatcher 자동 기동 (설정 dispatcher_command)"].ok
    assert not rows["listen 상시 실행 (launchd)"].ok
    conn = store.connect()
    with conn:
        store.set_setting(conn, "dispatcher_command", "tmux x")
    install.listen_plist_path().parent.mkdir(parents=True)
    install.listen_plist_path().write_text("x")
    rows = {c.name: c for c in setup.checks()}
    assert rows["dispatcher 자동 기동 (설정 dispatcher_command)"].detail == "tmux x"
    assert rows["listen 상시 실행 (launchd)"].ok


# ---------- 데이터 파일 권한 (보안 #21) ----------

def _mode(path) -> int:
    import os
    import stat
    return stat.S_IMODE(os.stat(path).st_mode)


def test_new_data_folder_and_db_are_private(tmp_path, monkeypatch):
    from stoner import store
    db = tmp_path / "data" / "stoner.db"
    monkeypatch.setenv("STONER_DB", str(db))
    conn = store.connect()
    with conn:
        store.set_setting(conn, "x", "1")
    assert _mode(db.parent) == 0o700
    for suffix in ("", "-wal", "-shm"):
        assert _mode(f"{db}{suffix}") == 0o600, suffix
    conn.close()


def test_existing_wide_data_folder_is_narrowed_on_setup_connect(tmp_path, monkeypatch):
    import os
    import sqlite3
    from stoner import store
    data = tmp_path / "data"
    (data / "dispatcher").mkdir(parents=True)
    db = data / "stoner.db"
    sqlite3.connect(db).close()
    (data / "listen.log").write_text("x")
    (data / "dispatcher" / "a.sh").write_text("x")
    for p, mode in ((data, 0o755), (data / "dispatcher", 0o755), (db, 0o644), (data / "listen.log", 0o644),
                    (data / "dispatcher" / "a.sh", 0o755)):
        os.chmod(p, mode)
    monkeypatch.setenv("STONER_DB", str(db))
    store.connect(own_schema=True).close()   # setup·doctor·update 가 쓰는 경로
    assert _mode(data) == _mode(data / "dispatcher") == 0o700
    assert _mode(db) == _mode(data / "listen.log") == 0o600
    assert _mode(data / "dispatcher" / "a.sh") == 0o700   # 실행 비트는 유지
    assert store.secure_data_dir() == 0


def test_listen_plist_sets_umask_and_log_is_private(tmp_path, monkeypatch):
    import subprocess
    from stoner import ingress
    monkeypatch.setenv("STONER_DB", str(tmp_path / "data" / "stoner.db"))
    monkeypatch.setattr(install.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "", ""))
    assert install.listen_plist("slack")[1]["Umask"] == 0o077
    assert install.schedule_plist(600)["Umask"] == 0o077
    assert install.report_plist("daily", "09:00", False)[1]["Umask"] == 0o077
    install.install_listen("slack", dry_run=False, uninstall=False, show=False)
    assert _mode(ingress.listen_log_path()) == 0o600 and _mode(ingress.listen_log_path().parent) == 0o700


# ---------- cmux 명령 자동 승인 규칙 ----------

@pytest.fixture
def claude_settings(tmp_path, monkeypatch):
    from stoner import hooks_install
    path = tmp_path / ".claude" / "settings.json"
    path.parent.mkdir()
    monkeypatch.setattr(hooks_install, "TARGETS", {"claude": (path, [], True)})
    monkeypatch.setattr(hooks_install.shutil, "which", lambda name: f"/bin/{name}" if name == "cmux" else None)
    return path


def test_cmux_rules_cover_json_flag_and_skip_input_commands():
    from stoner import hooks_install
    rules = hooks_install.cmux_rules()
    assert "Bash(cmux tree:*)" in rules and "Bash(cmux --json tree:*)" in rules
    # 입력 넣기·임의 명령/에이전트 띄우기(--command·--layout·--type agent-session)·임의 URL·browser eval/cookies 는 계속 확인
    for risky in ("send", "send-key", "agent", "rpc", "close-surface", "sudo", "pipe-pane", "set-hook",
                  "new-surface", "new-workspace", "new-split", "new-pane", "open", "browser"):
        assert not any(r.startswith((f"Bash(cmux {risky}", f"Bash(cmux --json {risky}")) for r in rules)


def test_cmux_permissions_added_only_after_yes_and_kept_with_user_rules(claude_settings):
    from stoner import hooks_install
    claude_settings.write_text(json.dumps({"permissions": {"allow": ["Bash(ls:*)", "Bash(cmux tree:*)"]}, "model": "x"}))
    asked = []
    hooks_install.install_cmux_permissions(False, lambda q: asked.append(q) or False)
    assert len(asked) == 1 and json.loads(claude_settings.read_text())["permissions"]["allow"] == ["Bash(ls:*)", "Bash(cmux tree:*)"]
    hooks_install.install_cmux_permissions(False, lambda q: True)
    allow = json.loads(claude_settings.read_text())["permissions"]["allow"]
    assert allow[0] == "Bash(ls:*)" and set(hooks_install.cmux_rules()) <= set(allow)
    assert len(allow) == len(set(allow))  # 이미 있던 규칙은 겹쳐 넣지 않음
    asked.clear()
    hooks_install.install_cmux_permissions(False, lambda q: asked.append(q) or True)
    assert asked == []  # 다 있으면 묻지 않음

    hooks_install.uninstall_cmux_permissions(False)
    # 사용자가 직접 넣어 둔 같은 규칙(cmux tree)은 stoner 가 넣은 게 아니라 남김
    assert json.loads(claude_settings.read_text()) == {"permissions": {"allow": ["Bash(ls:*)", "Bash(cmux tree:*)"]},
                                                       "model": "x"}


def test_cmux_permissions_uninstall_without_record_keeps_rules(claude_settings):
    from stoner import hooks_install
    rules = {"permissions": {"allow": hooks_install.cmux_rules()}}
    claude_settings.write_text(json.dumps(rules))  # stoner 가 넣은 기록이 없으면 손대지 않음
    hooks_install.uninstall_cmux_permissions(False)
    assert json.loads(claude_settings.read_text()) == rules


def test_cmux_permissions_uninstall_drops_empty_permissions(claude_settings):
    from stoner import hooks_install
    hooks_install.install_cmux_permissions(False, lambda q: True)
    hooks_install.uninstall_cmux_permissions(False)
    assert json.loads(claude_settings.read_text()) == {}


def test_cmux_permissions_skipped_without_cmux_or_on_dry_run(claude_settings, monkeypatch):
    from stoner import hooks_install
    hooks_install.install_cmux_permissions(True, lambda q: True)
    assert not claude_settings.exists()
    monkeypatch.setattr(hooks_install.shutil, "which", lambda name: None)
    hooks_install.install_cmux_permissions(False, lambda q: pytest.fail("cmux 가 없으면 묻지 않음"))
    assert not claude_settings.exists()
