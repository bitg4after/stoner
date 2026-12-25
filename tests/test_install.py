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
    monkeypatch.setenv("CODEX_HOME", str(config.parent))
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
    real_run = subprocess.run

    def run(args, **kw):
        # 설정 파일 권한 보존(codex_config: /bin/cp -p · /bin/ls -ldeq)은 실제로 돌림. 가짜로 두면 임시 파일 권한이
        # 달라져 변경이 중단됨 — 예전에는 i18n 이 같은 폴더에 DB 를 만들며 권한을 좁혀서 우연히 통과했음 (#176 리뷰 1)
        if args[:1] in (["/bin/cp"], ["/bin/ls"]):
            return real_run(args, **kw)
        calls.append(args)
        if args[:3] == ["claude", "mcp", "get"]:
            if registered is None:
                return subprocess.CompletedProcess(args, 1, "", "not found")
            cmd, _, rest = registered.partition(" ")
            return subprocess.CompletedProcess(args, 0, f"stoner:\n  Scope: User config\n  Command: {cmd}\n  Args: {rest}\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(install.subprocess, "run", run)
    monkeypatch.setattr(install.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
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


def test_doctor_tells_terminal_wake_is_on_and_how_to_turn_it_off(ingress_setup):
    from stoner import setup, store, watchdog
    row = {c.name: c for c in setup.checks()}["쉬는 세션 자동 깨우기 (터미널 자동 입력)"]
    assert row.ok and row.detail == "켜짐 · 끄려면 stoner config set wake_terminal off"
    conn = store.connect()
    with conn:
        store.set_setting(conn, watchdog.WAKE_TERMINAL, "off")
    row = {c.name: c for c in setup.checks()}["쉬는 세션 자동 깨우기 (터미널 자동 입력)"]
    assert not row.ok and "stoner config set wake_terminal on" in row.missing_effect


@pytest.mark.parametrize(("value", "allowed", "effective"), [
    (None, True, "allow"), ("quiet", False, "quiet"), ("off", False, "off"),
    ("invalid", False, "off"),
])
def test_doctor_and_config_show_effective_fast_read(ingress_setup, capsys, value, allowed, effective):
    from stoner import cli, setup, store

    if value is not None:
        with store.connect() as conn:
            store.set_setting(conn, "fast_read", value)
    row = next(c for c in setup.checks() if "fast_read" in c.name)
    assert row.ok is allowed
    assert effective in (row.detail if row.ok else row.missing_effect)
    args = cli.argparse.Namespace(action="get", key="fast_read", value=None)
    cli.cmd_config(args)
    assert capsys.readouterr().out.split()[:2] == ["fast_read", effective]


def test_config_fast_read_opt_out_and_one_shot_enable(ingress_setup, capsys, monkeypatch):
    import sys

    from stoner import cli

    def config(*args):
        monkeypatch.setattr(sys, "argv", ["stoner", "config", *args])
        cli.main()

    for value in ("off", "quiet", "allow"):
        config("set", "fast_read", value)
        assert capsys.readouterr().out.split()[:2] == ["fast_read", value]
    with pytest.raises(SystemExit, match="allow.*quiet.*off"):
        config("set", "fast_read", "typo")
    config("get", "fast_read")
    assert capsys.readouterr().out.split()[:2] == ["fast_read", "allow"]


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


@pytest.fixture
def listen_launchctl(tmp_path, monkeypatch):
    import subprocess
    from types import SimpleNamespace

    clock = [1000.0]

    def sleep(seconds):
        clock[0] += seconds

    time = SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0], sleep=sleep)
    monkeypatch.setattr(install, "time", time)
    monkeypatch.setattr(install, "listen_plist_path", lambda: tmp_path / "listen.plist")
    monkeypatch.setattr(install.proc, "start_id", lambda pid: str(time.time() if pid != 10 else 1))
    calls = []

    def simulate(states, result=0, channel="telegram", version=None, delay=0):
        def run(cmd, **kwargs):
            assert cmd[0] == "launchctl" and kwargs["timeout"] > 0
            calls.append(cmd[1])
            if cmd[1] == "print":
                state = states.pop(0) if len(states) > 1 else states[0]
                if isinstance(state, Exception):
                    raise state
                if state is None:
                    return subprocess.CompletedProcess(cmd, 113, "", "Could not find service")
                if isinstance(state, int):
                    return subprocess.CompletedProcess(cmd, state, "", "query failed")
                for line in state.splitlines():
                    if not line.strip().startswith("pid = "):
                        continue
                    record = {**install.code_identity(), "pid": int(line.split()[-1]), "started": time.time()}
                    if version is not None:
                        record["version"] = version
                    if time.time() >= 1000 + delay:
                        install.listen_code_path().write_text(json.dumps(record))
                args = f"\targuments = {{\n\t\tstoner\n\t\tlisten\n\t\t--channel\n\t\t{channel}\n\t}}"
                return subprocess.CompletedProcess(cmd, 0, f"{cmd[2]} = {{\n{args}\n\t{state}\n}}", "")
            assert cmd[1] in ("bootout", "bootstrap")
            code = 0
            if cmd[1] == "bootstrap":
                assert cmd[-1] == str(install.listen_plist_path()) and install.listen_plist_channel() == channel
                code = result if isinstance(result, int) else next(result)
                if code == "timeout":
                    raise subprocess.TimeoutExpired(cmd, 10)
            return subprocess.CompletedProcess(cmd, code, "", "error" if code else "")

        monkeypatch.setattr(install.subprocess, "run", run)
        return calls

    return simulate


@pytest.mark.parametrize("initial,state,code", [
    ("pid = 10", None, 0), ("pid = 10", "pid = 10", 0), ("pid = 10", "pid = 10", 5),
    ("pid = 10", "state = waiting", 0), ("pid = 10", None, 1), (None, "pid = 10", 5),
    (None, "pid = 10", 0), (None, "pid = 12", 5), (None, "other = {\n\t\tpid = 12\n\t}", 0),
])
def test_install_listen_requires_new_pid(listen_launchctl, capsys, initial, state, code):
    listen_launchctl([initial, state], code)
    with pytest.raises(SystemExit) as exc:
        install.install_listen("telegram", False, False, show=False)
    assert exc.value.code
    output = capsys.readouterr()
    assert "설치:" not in output.out
    assert "stoner install-listen --channel telegram" in output.err


def test_install_listen_retries_missing_service_and_waits_for_pid(listen_launchctl, capsys):
    calls = listen_launchctl(["pid = 10", None, "state = waiting", " state = running\n\tpid = 11\n"], channel="slack")
    install.install_listen("slack", False, False, show=False)
    assert calls.count("bootstrap") == 2
    assert calls.count("bootout") == 1
    assert "설치:" in capsys.readouterr().out


@pytest.mark.parametrize("missing", [True, False])
def test_bootstrap_timeout_rechecks_before_retry(listen_launchctl, missing):
    states = ["pid = 10"] + ([None] if missing else []) + ["pid = 12"]
    calls = listen_launchctl(states, iter(["timeout", 0]))
    install.install_listen("telegram", False, False, show=False)
    assert calls == ["print", "bootout"] + ["bootstrap", "print"] * (1 + missing)


def test_bootstrap_timeout_polls_unknown_status_without_resubmitting(listen_launchctl):
    calls = listen_launchctl(["pid = 10", OSError("busy"), "pid = 12"], iter(["timeout"]))
    install.install_listen("telegram", False, False, show=False)
    assert calls == ["print", "bootout", "bootstrap", "print", "print"]


def test_bootstrap_timeout_exhausted(listen_launchctl, capsys):
    calls = listen_launchctl(["pid = 10", None], iter(["timeout"] * 6))
    with pytest.raises(SystemExit) as exc:
        install.install_listen("telegram", False, False, show=False)
    assert exc.value.code == 1 and calls == ["print", "bootout"] + ["bootstrap", "print"] * 6
    assert "stoner install-listen --channel telegram" in capsys.readouterr().err


@pytest.mark.parametrize("missing", [0, 5])
def test_listen_waits_for_delayed_identity_without_registering_again(listen_launchctl, missing):
    states = ["pid = 10"] + [None] * missing + ["pid = 12", None, "pid = 12"]
    calls = listen_launchctl(states, delay=43 + missing)
    install.install_listen("telegram", False, False, show=False)
    assert calls.count("bootstrap") == 1 + missing
    assert install.time.monotonic() == 1043 + missing


@pytest.mark.parametrize("state,detail", [("pid = 12", "실행 중"), ("state = waiting", "시작되지 않음")])
def test_listen_timeout_reports_whether_pid_started(listen_launchctl, capsys, state, detail):
    calls = listen_launchctl(["pid = 10", state], delay=100)
    with pytest.raises(SystemExit):
        install.install_listen("telegram", False, False, show=False)
    assert calls.count("bootstrap") == 1
    assert 1045 <= install.time.monotonic() <= 1046
    assert detail in capsys.readouterr().err


@pytest.mark.parametrize("first", [0, "timeout"])
def test_bootstrap_retry_eio_does_not_forget_pending_start(listen_launchctl, first):
    calls = listen_launchctl(["pid = 10", None, "pid = 12"], iter([first, 5]))
    install.install_listen("telegram", False, False, show=False)
    assert calls.count("bootstrap") == 2


def test_slow_status_cannot_extend_listen_wait_past_90s(listen_launchctl, monkeypatch):
    listen_launchctl(["pid = 10"] + ["state = waiting"] * 3 + ["pid = 12"], delay=120)
    run = install.subprocess.run

    def slow(cmd, **kwargs):
        if cmd[1] == "print":
            install.time.sleep(min(9, kwargs["timeout"]))
        return run(cmd, **kwargs)

    monkeypatch.setattr(install.subprocess, "run", slow)
    with pytest.raises(SystemExit):
        install.install_listen("telegram", False, False, show=False)
    assert install.time.monotonic() - 1000 <= 90


def test_bootstrap_wrong_version(listen_launchctl, capsys):
    listen_launchctl(["pid = 10", "pid = 12"], version="old")
    with pytest.raises(SystemExit) as exc:
        install.install_listen("telegram", False, False, show=False)
    assert exc.value.code == 1 and "stoner install-listen --channel telegram" in capsys.readouterr().err


def test_install_listen_waits_out_old_registration(listen_launchctl):
    calls = listen_launchctl(["pid = 10", "pid = 10", None, "pid = 12"], iter([5, 0]))
    install.install_listen("telegram", False, False, show=False)
    assert calls == ["print", "bootout", "bootstrap", "print", "print", "bootstrap", "print"]


@pytest.mark.parametrize("state", [OSError("query failed"), 5, "pid = 10", None],
                         ids=["read_error", "nonzero", "other_channel", "absent"])
def test_install_listen_preserves_other_service(listen_launchctl, capsys, state):
    import plistlib

    path, data = install.listen_plist("telegram")
    previous = plistlib.dumps(data)
    path.write_bytes(previous)
    calls = listen_launchctl([state, None], 5, channel="slack" if state is None else "telegram")
    with pytest.raises(SystemExit) as exc:
        install.install_listen("slack", False, False, show=False)
    assert exc.value.code and "stoner install-listen --channel slack" in capsys.readouterr().err
    assert "bootout" not in calls
    if state is None:
        assert calls.count("bootstrap") == 6 and install.listen_plist_channel() == "slack"
    else:
        assert calls == ["print"] and path.read_bytes() == previous


def test_install_listen_cannot_verify_process_start(listen_launchctl, monkeypatch):
    listen_launchctl(["pid = 10", "pid = 12"])
    monkeypatch.setattr(install.proc, "start_id", lambda _: None)
    with pytest.raises(SystemExit) as exc:
        install.install_listen("telegram", False, False, show=False)
    assert exc.value.code


def test_listen_reinstall_preserves_watch_settings(tmp_path, monkeypatch, listen_launchctl):
    import plistlib

    path = tmp_path / "listen.plist"
    monkeypatch.setattr(install, "listen_plist_path", lambda: path)
    monkeypatch.setenv("STONER_DB", str(tmp_path / "data" / "stoner.db"))
    listen_launchctl([None, "pid = 11"], channel="slack")
    watch = {"STONER_WATCH": "off", "STONER_WATCH_REPOS": "a/b", "STONER_WATCH_SECONDS": "600"}
    path.write_bytes(plistlib.dumps({"EnvironmentVariables": {**watch, "PATH": "old", "OTHER": "skip"}}))
    install.install_listen("slack", dry_run=False, uninstall=False, show=False)
    env = plistlib.loads(path.read_bytes())["EnvironmentVariables"]
    assert watch.items() <= env.items()
    assert env["PATH"] != "old" and "OTHER" not in env


def test_only_listen_asks_for_app_priority():
    """값이 없으면 launchd 가 낮은 우선순위로 돌려 바쁜 맥에서 채널 답이 밀림. 주기 작업은 기다리는 사람이 없어 그대로."""
    assert install.listen_plist("telegram")[1]["ProcessType"] == "Interactive"
    assert "ProcessType" not in install.schedule_plist(600)
    assert "ProcessType" not in install.report_plist("daily", "09:00", False)[1]


def test_listen_plist_sets_umask_and_log_is_private(tmp_path, monkeypatch, listen_launchctl):
    from stoner import ingress
    monkeypatch.setenv("STONER_DB", str(tmp_path / "data" / "stoner.db"))
    listen_launchctl([None, "pid = 11"], channel="slack")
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


@pytest.mark.parametrize("choice", ["accept", "decline", "opt-out", "dry-run"])
def test_first_claude_hook_previews_and_preserves_routine_approval_choice(claude_settings, monkeypatch, capsys, choice):
    import sys
    from stoner import hooks_install

    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.setattr(hooks_install, "TARGETS", {"claude": (claude_settings, ["PreToolUse"], True)})
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "y" if choice == "accept" else "n")
    permissions = {"allow": ["Bash(ls:*)"], "ask": ["mcp__stoner__ack"], "deny": ["mcp__stoner__send"]}
    original = json.dumps({"permissions": permissions})
    claude_settings.write_text(original)

    hooks_install.install(choice == "dry-run", default_claude_routine=choice != "opt-out")
    output = capsys.readouterr().out
    assert ("status, inbox, who, search, memos, task, ack, routine" in output) == (choice != "opt-out")
    if choice == "dry-run":
        assert claude_settings.read_text() == original
        return
    saved = claude_settings.read_text()
    assert json.loads(saved)["permissions"] == permissions
    assert ("STONER_CLAUDE_ROUTINE=1" in saved) == (choice == "accept")
    hooks_install.install(False, default_claude_routine=True)
    assert claude_settings.read_text() == saved
    assert "routine tools" not in capsys.readouterr().out


def test_claude_routine_consent_preserves_settings_edited_during_preview(claude_settings, monkeypatch):
    import sys
    from stoner import hooks_install

    monkeypatch.setattr(hooks_install, "TARGETS", {"claude": (claude_settings, ["PreToolUse"], True)})
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    latest = '{"permissions": {"deny": ["mcp__stoner__routine"]}}'

    def accept_after_edit(_):
        claude_settings.write_text(latest)
        return "y"

    monkeypatch.setattr("builtins.input", accept_after_edit)
    hooks_install.install(False, default_claude_routine=True)
    assert claude_settings.read_text() == latest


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


@pytest.fixture
def codex_sandbox_home(tmp_path, monkeypatch):
    from stoner import lifecycle, store

    temp_root = tmp_path / "scratch"
    temp_root.mkdir()
    monkeypatch.setenv("TMPDIR", str(temp_root))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "custom-codex"))
    monkeypatch.setenv("STONER_HOME", str(tmp_path / "custom-stoner"))
    monkeypatch.setenv("STONER_DB", str(store.data_dir() / "stoner.db"))
    checkout = tmp_path / "checkout"
    install.subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    monkeypatch.setattr(lifecycle, "SRC", checkout)
    root = tmp_path / "worktrees"
    root.mkdir()
    monkeypatch.setenv("STONER_ROOT", str(root))
    config = tmp_path / "custom-codex/config.toml"
    return config, [str(p.resolve()) for p in (checkout / ".git", root)]


def test_codex_sandbox_requires_consent_backs_up_and_merges(codex_sandbox_home, monkeypatch, capsys):
    import tomllib
    from stoner import codex_sandbox, store

    config, roots = codex_sandbox_home
    config.parent.mkdir()
    original = ('model = "example"\n[sandbox_workspace_write] # keep this\n'
                'network_access = false # keep this too\n'
                'writable_roots = [\n  "/existing", # keep this path\n]\n'
                'exclude_tmpdir_env_var = true\n[other]\nkey = "keep"\n')
    config.write_text(original)

    def decline(prompt, default=False):
        assert default
        preview = capsys.readouterr().out
        if codex_sandbox.RULES_NAME in preview:
            assert '+prefix_rule(pattern = ["git", "push"], decision = "prompt",' in preview
            return False
        assert '+sandbox_mode = "workspace-write"' in preview
        assert '+approval_policy = "on-request"' in preview
        assert "-network_access = false" in preview
        assert "+network_access = true" in preview
        assert all(root in preview for root in roots)
        assert "config.toml" in preview
        return False

    monkeypatch.setattr(install, "_ask", decline)
    codex_sandbox.offer(roots, dry_run=False, approve=None)
    assert config.read_text() == original
    assert not (store.data_dir() / "backups").exists()

    codex_sandbox.offer(roots, dry_run=True, approve=True)
    assert config.read_text() == original

    codex_sandbox.offer(roots, dry_run=False, approve=True)
    updated = config.read_text()
    before, after = tomllib.loads(original), tomllib.loads(updated)
    before["sandbox_workspace_write"].update(network_access=True, writable_roots=[*roots, "/existing"])
    before.update(sandbox_mode="workspace-write", approval_policy="on-request")
    assert after == before
    assert codex_sandbox.rules_path().read_text() == codex_sandbox.CONFIRM_RULES
    assert all(comment in updated for comment in ("# keep this", "# keep this too", "# keep this path"))
    assert (store.data_dir() / "backups/custom-codex__config.toml.last").read_text() == original
    assert codex_sandbox.status(roots)[0]
    codex_sandbox.offer(roots, dry_run=False, approve=True)
    assert config.read_text() == updated


@pytest.mark.parametrize("tty, answer, applied", [
    (True, "", True), (True, "n", False), (False, "", False),
])
def test_codex_sandbox_prompt_defaults_to_yes_only_interactively(codex_sandbox_home, monkeypatch, tty, answer, applied):
    import builtins
    import sys
    from stoner import codex_sandbox

    config, roots = codex_sandbox_home
    prompts = []
    monkeypatch.setattr(sys.stdin, "isatty", lambda: tty)
    monkeypatch.setattr(builtins, "input", lambda prompt: prompts.append(prompt) or answer)
    codex_sandbox.offer(roots, dry_run=False, approve=None)
    assert config.exists() is applied and codex_sandbox.rules_path().exists() is applied
    assert all(prompt.endswith("[Y/n] ") for prompt in prompts) and len(prompts) == (2 if tty else 0)


def test_codex_sandbox_reports_missing_and_can_create_config(codex_sandbox_home):
    import stat
    import tomllib
    from stoner import codex_sandbox

    config, roots = codex_sandbox_home
    assert codex_sandbox.required_roots() == roots
    assert not codex_sandbox.status(roots)[0]
    codex_sandbox.offer(roots, dry_run=False, approve=True)
    assert tomllib.loads(config.read_text()) == {
        "sandbox_mode": "workspace-write", "approval_policy": "on-request",
        "sandbox_workspace_write": {"network_access": True, "writable_roots": roots},
    }
    assert stat.S_IMODE(config.stat().st_mode) == 0o600
    assert codex_sandbox.status(roots)[0]


def test_codex_sandbox_top_level_values_respect_user_choices(codex_sandbox_home):
    import tomllib
    from stoner import codex_sandbox

    config, roots = codex_sandbox_home
    config.parent.mkdir()
    config.write_text("sandbox_mode = 'read-only' # keep\napprovals_reviewer = \"auto_review\"\n")
    codex_sandbox.offer(roots, dry_run=False, approve=True)
    text = config.read_text()
    values = tomllib.loads(text)
    assert values["sandbox_mode"] == "workspace-write" and "# keep" in text
    assert values["approval_policy"] == "on-request" and values["approvals_reviewer"] == "auto_review"

    # A broader choice the user already made stays as it is.
    config.write_text('sandbox_mode = "danger-full-access"\napproval_policy = "never"\n')
    codex_sandbox.offer(roots, dry_run=False, approve=True)
    values = tomllib.loads(config.read_text())
    assert (values["sandbox_mode"], values["approval_policy"]) == ("danger-full-access", "never")


def test_codex_confirm_rules_are_reported_and_backed_up(codex_sandbox_home):
    from stoner import codex_sandbox, store

    config, roots = codex_sandbox_home
    codex_sandbox.offer(roots, dry_run=False, approve=True)
    rules = codex_sandbox.rules_path()
    rules.write_text("# edited by hand\n")
    ok, detail = codex_sandbox.status(roots)
    assert not ok and codex_sandbox.RULES_NAME in detail
    codex_sandbox.offer(roots, dry_run=False, approve=True)
    assert rules.read_text() == codex_sandbox.CONFIRM_RULES
    assert (store.data_dir() / f"backups/custom-codex__rules__{codex_sandbox.RULES_NAME}.last").read_text() == "# edited by hand\n"
    assert codex_sandbox.status(roots)[0]


@pytest.mark.parametrize("original", [
    'sandbox_workspace_write = { writable_roots = ["/existing"], exclude_slash_tmp = true }\n',
    'sandbox_workspace_write.writable_roots = ["/existing"]\nsandbox_workspace_write.exclude_slash_tmp = true\n',
    '["sandbox_workspace_write"]\n"writable_roots" = ["/existing"]\nexclude_slash_tmp = true\n',
])
def test_codex_sandbox_preserves_other_values_across_toml_forms(codex_sandbox_home, original):
    import tomllib
    from stoner import codex_sandbox

    config, roots = codex_sandbox_home
    config.parent.mkdir()
    config.write_text(original)
    codex_sandbox.offer(roots, dry_run=False, approve=True)
    values = tomllib.loads(config.read_text())["sandbox_workspace_write"]
    assert values == {"network_access": True, "writable_roots": [*roots, "/existing"], "exclude_slash_tmp": True}


def test_codex_sandbox_reports_invalid_config_without_writing(codex_sandbox_home):
    from stoner import codex_sandbox

    config, roots = codex_sandbox_home
    config.parent.mkdir()
    config.write_text("[incomplete")
    assert not codex_sandbox.status(roots)[0]
    codex_sandbox.offer(roots, dry_run=False, approve=True)
    assert config.read_text() == "[incomplete"


def test_codex_sandbox_does_not_overwrite_concurrent_edit(codex_sandbox_home, monkeypatch):
    from stoner import codex_sandbox

    config, roots = codex_sandbox_home
    config.parent.mkdir()
    config.write_text('model = "old"\n')

    def edit_and_accept(prompt, default=False):
        config.write_text('model = "edited while prompting"\n')
        return True

    monkeypatch.setattr(install, "_ask", edit_and_accept)
    codex_sandbox.offer(roots, dry_run=False, approve=None)
    assert config.read_text() == 'model = "edited while prompting"\n'


@pytest.mark.parametrize("installed, flags, applied", [
    (False, ["--apply-codex-sandbox"], False),
    (True, [], False),
    (True, ["--apply-codex-sandbox", "--dry-run", "--verbose"], False),
    (True, ["--apply-codex-sandbox"], True),
])
def test_codex_sandbox_through_setup_and_doctor(
    codex_sandbox_home, monkeypatch, capsys, installed, flags, applied,
):
    import sys
    from stoner import cli, codex_sandbox, hooks_install, lifecycle, scanner, setup

    config, roots = codex_sandbox_home
    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.setattr(setup, "_which", lambda name: "/bin/codex" if installed and name == "codex" else None)
    monkeypatch.setattr(setup, "setup_ingress", lambda *args: [])
    for module, name in ((lifecycle, "ensure_layout"), (scanner, "install"), (hooks_install, "install"),
                         (hooks_install, "install_cmux_permissions"), (install, "install_mcp"),
                         (install, "install_skill")):
        monkeypatch.setattr(module, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(sys, "argv", ["stoner", "setup", "--no-import", *flags])

    cli.main()

    output = capsys.readouterr().out
    assert ("Codex sandbox settings (workspace-write)" in output) is installed
    assert ("+network_access = true" in output) is installed
    assert config.exists() is applied
    assert (config.parent / "rules" / codex_sandbox.RULES_NAME).exists() is applied
    if installed:
        assert all(root in output for root in roots)
        assert ("sandbox_mode, approval_policy, network_access or writable_roots missing" in output) is not applied


def test_setup_can_skip_codex_sandbox_proposal(codex_sandbox_home, monkeypatch, capsys):
    import sys
    from stoner import cli, hooks_install, lifecycle, scanner, setup

    config, _ = codex_sandbox_home
    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.setattr(setup, "_which", lambda name: "/bin/codex" if name == "codex" else None)
    monkeypatch.setattr(setup, "setup_ingress", lambda *args: [])
    for module, name in ((lifecycle, "ensure_layout"), (scanner, "install"), (hooks_install, "install"),
                         (hooks_install, "install_cmux_permissions"), (install, "install_mcp"),
                         (install, "install_skill")):
        monkeypatch.setattr(module, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(sys, "argv", ["stoner", "setup", "--no-import", "--no-codex-sandbox", "--apply-codex-sandbox"])

    cli.main()

    output = capsys.readouterr().out
    assert "+network_access = true" not in output
    assert not config.exists() and not (config.parent / "rules").exists()
    assert "Codex sandbox settings (workspace-write)" in output


def test_codex_doctor_reports_risky_existing_rules(codex_sandbox_home, monkeypatch, capsys):
    from stoner import setup

    config, _ = codex_sandbox_home
    rules = config.parent / "rules"
    rules.mkdir(parents=True)
    default = rules / "default.rules"
    text = """
# prefix_rule(pattern=["gh", "pr", "merge"])
prefix_rule(
    decision="allow",
    pattern=['git', ['show', 'push'], 'origin', 'main'],
)
prefix_rule(pattern=["gh", "pr", "merge"], decision="prompt")
prefix_rule(pattern=["gh", "repo", "create"])
prefix_rule(pattern=["gh", "api", "--method", "POST"])
"""
    default.write_text(text)
    legacy = rules / "stoner.rules"
    legacy_text = 'prefix_rule(pattern=["gh", "pr", ["view", "list"], "--"])\n'
    legacy.write_text(legacy_text)
    other = rules / "custom.rules"
    other.write_text('prefix_rule(pattern=["/usr/bin/git", "merge"])\n')
    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.setattr(setup, "_which", lambda command: "/bin/codex" if command == "codex" else None)

    setup.doctor()

    output = capsys.readouterr().out
    assert "default.rules" in output and "git push" in output and "gh repo create" in output
    assert "gh api" in output
    assert "custom.rules" in output and "git merge" in output
    assert "gh pr merge" not in output
    assert "stoner.rules" in output and "gh pr view" in output and "gh pr list" in output
    assert legacy.read_text() == legacy_text
    assert default.read_text() == text


@pytest.mark.parametrize("folder", [
    "default", "/", "home", "codex", "claude", "stoner", "default-stoner", "default-stoner-alias", "symlink", "ancestor",
])
def test_setup_never_grants_protected_work_folder(codex_sandbox_home, monkeypatch, capsys, folder):
    from pathlib import Path
    from stoner import setup, store

    config, _ = codex_sandbox_home
    dirs = {
        "/": Path("/"), "home": Path.home(), "codex": config.parent, "claude": Path.home() / ".claude",
        "stoner": store.stoner_home(), "default-stoner": Path.home() / ".stoner",
        "default-stoner-alias": Path.home() / "stoner-alias", "symlink": Path.home() / "link",
        "ancestor": Path.home().parent,
    }
    config.parent.mkdir()
    dirs["claude"].mkdir()
    dirs["stoner"].mkdir()
    dirs["default-stoner"].mkdir()
    dirs["default-stoner-alias"].symlink_to(dirs["default-stoner"], target_is_directory=True)
    dirs["symlink"].symlink_to(config.parent, target_is_directory=True)
    monkeypatch.delenv("STONER_ROOT")
    monkeypatch.setattr(store, "COMMON_ROOTS", ())
    monkeypatch.setattr(setup, "_repo_count", lambda path: 0)
    _isolate_setup(monkeypatch)
    setup.setup(str(dirs[folder]) if folder in dirs else None, False, False, apply_codex_sandbox=True)

    assert not config.exists()
    output = capsys.readouterr().out
    assert "stoner setup --root" in output
    assert "+network_access = true" not in output


@pytest.mark.parametrize("work_subdir", [".", "venv"])
def test_setup_protects_active_stoner_home_with_symlink_and_parent(codex_sandbox_home, monkeypatch, capsys, work_subdir):
    from pathlib import Path
    from stoner import setup, store

    config, _ = codex_sandbox_home
    active = Path.home() / "active-stoner"
    (active / "nested").mkdir(parents=True)
    (active / "data").mkdir()
    (active / "venv").mkdir()
    link = Path.home() / "aliases" / "install-link"
    link.parent.mkdir()
    link.symlink_to(active / "nested", target_is_directory=True)
    monkeypatch.setenv("STONER_HOME", str(link / ".."))
    monkeypatch.setenv("STONER_DB", str(active / "data/stoner.db"))
    monkeypatch.delenv("STONER_ROOT")
    assert store.stoner_home().samefile(active)
    _isolate_setup(monkeypatch)

    setup.setup(str(active / work_subdir), False, False, apply_codex_sandbox=True)

    assert not config.exists()
    output = capsys.readouterr().out
    assert "unsafe Codex sandbox path" in output
    assert "+network_access = true" not in output


def _isolate_setup(monkeypatch, *, interactive=False):
    import sys
    from stoner import hooks_install, lifecycle, scanner, setup

    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.setattr(install.shutil, "which", lambda name: "/bin/codex" if name == "codex" else None)
    monkeypatch.setattr(setup, "setup_ingress", lambda *args: [])
    monkeypatch.setattr(setup, "setup_channel", lambda *args: [])
    for module, name in ((lifecycle, "ensure_layout"), (scanner, "install"), (hooks_install, "install"),
                         (hooks_install, "install_cmux_permissions"), (install, "install_skill")):
        monkeypatch.setattr(module, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: interactive)


def test_setup_uses_fast_read_default_and_preserves_opt_out(codex_sandbox_home, monkeypatch, capsys):
    from stoner import setup, store

    _, (_, work) = codex_sandbox_home
    _isolate_setup(monkeypatch)
    setup.setup(str(work), False, False)
    assert "allow · disable with stoner config set fast_read off" in capsys.readouterr().out
    with store.connect() as conn:
        store.set_setting(conn, "fast_read", "off")
    setup.setup(str(work), False, False)
    assert "off · enable with stoner config set fast_read allow" in capsys.readouterr().out


@pytest.mark.parametrize("original", [
    None,
    b'model = "preview-example"\n',
    b'mcp_servers = {}\n',
    b'mcp_servers = { other = { command = "keep" } } # leave this\n',
    b'[broken',
    b'\xff',
])
@pytest.mark.parametrize("consent", [False, True])
@pytest.mark.parametrize("opt_out", [False, True])
def test_setup_covers_real_codex_mcp_registration(codex_sandbox_home, monkeypatch, capsys, original, consent, opt_out):
    import sys
    import tomllib
    from pathlib import Path
    from stoner import cli, store

    _isolate_setup(monkeypatch, interactive=consent)
    monkeypatch.delenv("CODEX_HOME")
    config = Path.home() / ".codex/config.toml"
    config.parent.mkdir()
    if original is not None:
        config.write_bytes(original)
    monkeypatch.setattr(sys, "argv", ["stoner", "setup", "--no-import", "--no-codex-sandbox",
                                       *(["--no-codex-approve"] if opt_out else [])])
    prompts = []

    def answer(prompt):
        prompts.append(prompt)
        return "y" if "MCP registration" in prompt else ""

    monkeypatch.setattr("builtins.input", answer)
    cli.main()

    output = capsys.readouterr().out
    if original in (b'[broken', b'\xff'):
        assert config.read_bytes() == original
        assert "cannot read or safely edit Codex" in output
        assert not (store.data_dir() / "backups").exists()
    elif consent:
        before = tomllib.loads(original.decode()) if original is not None else {}
        after = tomllib.loads(config.read_text())
        server = after["mcp_servers"].pop("stoner")
        assert server["command"].endswith("/stoner")
        expected_tools = {} if opt_out else dict.fromkeys(("status", "inbox", "who", "search", "memos", "task", "ack", "routine"),
                                                        {"approval_mode": "approve"})
        assert server.get("tools", {}) == expected_tools
        assert ("status, inbox, who, search, memos, task, ack, routine" in output) is not opt_out
        assert not any("handoffs" in prompt for prompt in prompts)
        before.setdefault("mcp_servers", {})
        assert after == before
        backup = store.data_dir() / "backups/.codex__config.toml.orig"
        if original is not None:
            assert "# leave this" not in original.decode() or "# leave this" in config.read_text()
            assert backup.read_bytes() == original
        else:
            assert not backup.exists()
        assert prompts[0].endswith("[y/N] ")
    else:
        assert (config.read_bytes() if config.exists() else None) == original
        assert not prompts
        assert not (store.data_dir() / "backups").exists()


def test_setup_preserves_existing_codex_mcp_policy(codex_sandbox_home, monkeypatch):
    from stoner import setup

    config, (_, work) = codex_sandbox_home
    _isolate_setup(monkeypatch, interactive=True)
    monkeypatch.setattr(install, "_ask", lambda _: True)
    original = ('[mcp_servers.stoner]\ncommand = "stoner"\nargs = ["mcp"]\n'
                'default_tools_approval_mode = "prompt"\n'
                '[mcp_servers.stoner.tools.status]\napproval_mode = "prompt"\n'
                '[mcp_servers.stoner.tools.send]\napproval_mode = "approve"\n')
    config.parent.mkdir()
    config.write_text(original)
    monkeypatch.setattr(install, "PLIST", config)
    monkeypatch.setattr(install, "mcp_command", lambda: ["stoner", "mcp"])
    monkeypatch.setattr(setup.codex_sandbox, "offer", lambda *args, **kwargs: None)

    setup.setup(str(work), False, False)

    assert config.read_text() == original


def test_codex_sandbox_rechecks_after_backup(codex_sandbox_home, monkeypatch):
    from stoner import codex_sandbox, store

    config, roots = codex_sandbox_home
    config.parent.mkdir()
    config.write_text('model = "old"\n')
    backup = store.backup

    def edit_during_backup(path):
        backup(path)
        config.write_text('model = "saved during backup"\n')

    monkeypatch.setattr(store, "backup", edit_during_backup)
    codex_sandbox.offer(roots, dry_run=False, approve=True)
    assert config.read_text() == 'model = "saved during backup"\n'


def test_codex_sandbox_preserves_macos_acl(codex_sandbox_home):
    import getpass
    import subprocess
    import sys
    from stoner import codex_sandbox

    if sys.platform != "darwin":
        pytest.skip("macOS extended ACLs")
    config, roots = codex_sandbox_home
    config.parent.mkdir()
    config.write_text('model = "old"\n')
    config.chmod(0o640)
    subprocess.run(["/bin/chmod", "+a", f"{getpass.getuser()} deny execute", str(config)], check=True)

    def acl():
        return subprocess.check_output(["/bin/ls", "-lde", str(config)], text=True).splitlines()[1:]

    before = acl()
    assert before
    codex_sandbox.offer(roots, dry_run=False, approve=True)
    assert "network_access = true" in config.read_text()
    assert _mode(config) == 0o640
    assert acl() == before


@pytest.fixture
def codex_cli_env(codex_sandbox_home, tmp_path):
    import os
    from pathlib import Path

    binaries = tmp_path / "bin"
    binaries.mkdir()
    codex = binaries / "codex"
    codex.write_text("#!/bin/sh\nexit 0\n")
    codex.chmod(0o700)
    env = {key: os.environ[key] for key in ("HOME", "TMPDIR", "CODEX_HOME", "STONER_HOME", "STONER_DB", "STONER_ROOT")}
    return dict(env, STONER_LANG="en", PATH=f"{binaries}:/usr/bin:/bin:/usr/sbin:/sbin",
                PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))


def test_setup_with_piped_yes_leaves_codex_config_unchanged(codex_sandbox_home, codex_cli_env):
    import subprocess
    import sys
    from pathlib import Path

    config, _ = codex_sandbox_home
    codex_home = Path.home() / ".codex"
    codex_home.mkdir()
    config.parent.mkdir()
    original = b'model = "preview-example"\nmcp_servers = {}\n'
    config.write_bytes(original)
    result = subprocess.run([sys.executable, "-m", "stoner.entry", "setup", "--no-import"],
                            env=codex_cli_env, input="y\ny\ny\n", capture_output=True, text=True, check=True)
    assert "Codex MCP registration change" in result.stdout
    assert "+network_access = true" in result.stdout
    assert config.read_bytes() == original


    assert list(codex_home.iterdir()) == []


@pytest.mark.parametrize("dry_run", [False, True])

def test_install_mcp_with_no_codex_config(codex_sandbox_home, codex_cli_env, dry_run):
    import subprocess
    import sys
    import tomllib

    config, _ = codex_sandbox_home
    args = ["install-mcp", "--no-codex-approve", *(["--dry-run"] if dry_run else [])]
    result = subprocess.run([sys.executable, "-m", "stoner.entry", *args], env=codex_cli_env,
                            input="", capture_output=True, text=True, check=True)
    assert "Codex MCP registration change" in result.stdout
    if dry_run:
        assert not config.parent.exists()
    else:
        parsed = tomllib.loads(config.read_text())
        assert parsed["mcp_servers"]["stoner"]["command"].endswith("/stoner")
        assert parsed["mcp_servers"]["stoner"]["args"] == ["mcp"]
        assert set(parsed) == {"mcp_servers"}


def test_inline_codex_mcp_update_preserves_other_settings(tmp_path, monkeypatch):
    import tomllib

    config = tmp_path / "config.toml"
    config.write_text('mcp_servers = { other = { command = "keep" }, '
                      'stoner = { command = "old", args = ["arg"], enabled = true } } # keep\n')
    monkeypatch.setenv("CODEX_HOME", str(config.parent))
    monkeypatch.setattr(install.shutil, "which", lambda name: None)
    monkeypatch.setattr(install, "mcp_command", lambda: ["new", "mcp"])
    install.install_mcp(dry_run=False, codex_approve=True)

    text = config.read_text()
    server = tomllib.loads(text)["mcp_servers"]["stoner"]
    assert server["command"] == "new" and server["args"] == ["mcp"] and server["enabled"] is True
    assert set(server["tools"]) == set(install.CODEX_TOOLS)
    assert "# keep" in text

    install.uninstall_mcp(dry_run=False)
    assert tomllib.loads(config.read_text())["mcp_servers"] == {"other": {"command": "keep"}}
    assert "# keep" in config.read_text()


def test_codex_sandbox_rejects_case_alias_of_protected_directory(codex_sandbox_home):
    from stoner import codex_sandbox

    config, _ = codex_sandbox_home
    config.parent.mkdir()
    alias = config.parent.with_name(config.parent.name.upper())
    if not alias.exists():
        pytest.skip("case-sensitive filesystem")
    with pytest.raises(codex_sandbox.UnsafeRoot):
        codex_sandbox.required_roots(alias)


def test_codex_sandbox_rechecks_symlink_target_after_backup(codex_sandbox_home, monkeypatch):
    from stoner import codex_sandbox, store

    config, roots = codex_sandbox_home
    config.parent.mkdir()
    original = config.with_name("original.toml")
    other = config.with_name("other.toml")
    original.write_text('model = "old"\n')
    other.write_text('model = "new"\n')
    config.symlink_to(original)
    backup = store.backup

    def retarget_during_backup(path):
        backup(path)
        path.unlink()
        path.symlink_to(other)

    monkeypatch.setattr(store, "backup", retarget_during_backup)
    codex_sandbox.offer(roots, dry_run=False, approve=True)
    assert config.resolve() == other
    assert original.read_text() == 'model = "old"\n'
    assert other.read_text() == 'model = "new"\n'


@pytest.mark.parametrize("network", [False, True])
@pytest.mark.parametrize("kind", ["home", "data", "alias", "relative"])
def test_codex_current_roots_block_sandbox_changes(codex_sandbox_home, monkeypatch, capsys, network, kind):
    import json
    from pathlib import Path

    from stoner import codex_sandbox, store

    config, required = codex_sandbox_home
    config.parent.mkdir()
    data = store.data_dir()
    data.mkdir(parents=True, exist_ok=True)
    alias = config.parent.parent / "data-alias"
    alias.symlink_to(data, target_is_directory=True)
    unsafe = {"home": Path.home(), "data": data, "alias": alias, "relative": Path("..")}[kind]
    original = (
        "[sandbox_workspace_write]\n"
        f"network_access = {str(network).lower()}\n"
        f"writable_roots = {json.dumps([*required, str(unsafe)])}\n"
    )
    config.write_text(original)
    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.setattr(install, "_ask", lambda *_, **__: pytest.fail("unsafe proposal reached the consent prompt"))

    ok, detail = codex_sandbox.status(required)
    assert not ok and "existing writable_roots" in detail
    codex_sandbox.offer(required, dry_run=False, approve=True)
    assert "existing writable_roots" in capsys.readouterr().out
    assert config.read_text() == original


@pytest.mark.parametrize("key", ["exclude_slash_tmp", "exclude_tmpdir_env_var"])
def test_codex_does_not_add_explicit_temp_roots(codex_sandbox_home, key):
    import tomllib
    from stoner import codex_sandbox

    config, _ = codex_sandbox_home
    config.parent.mkdir()
    config.write_text(f"[sandbox_workspace_write]\n{key} = true\n")

    codex_sandbox.offer(codex_sandbox.required_roots(), dry_run=False, approve=True)

    values = tomllib.loads(config.read_text())["sandbox_workspace_write"]
    assert values[key] is True
    assert str(config.parent.parent / "scratch") not in values["writable_roots"]


@pytest.mark.parametrize("key", ["exclude_slash_tmp", "exclude_tmpdir_env_var"])
def test_codex_rejects_a_root_that_reopens_excluded_temp(codex_sandbox_home, key, monkeypatch, capsys):
    from pathlib import Path
    from stoner import codex_sandbox

    config, required = codex_sandbox_home
    config.parent.mkdir()
    original = f"[sandbox_workspace_write]\n{key} = true\n"
    config.write_text(original)
    work = Path("/tmp") if key == "exclude_slash_tmp" else config.parent.parent / "scratch"
    monkeypatch.setenv("STONER_LANG", "en")

    codex_sandbox.offer([*required, str(work)], dry_run=False, approve=True)

    assert "excluded temporary directory" in capsys.readouterr().out
    assert config.read_text() == original


def test_codex_hook_and_skill_confirm_separately(tmp_path, monkeypatch):
    from stoner import hooks_install

    home = tmp_path / ".codex"
    home.mkdir()
    hook = home / "hooks.json"
    skill = home / "skills/stoner"
    monkeypatch.setattr(hooks_install, "TARGETS", {"codex": (hook, ["SessionStart"], False)})
    monkeypatch.setattr(install, "SKILL_TARGETS", [skill])
    answers = iter([False, True, True])
    monkeypatch.setattr(install, "_ask", lambda _: next(answers))

    hooks_install.install(False, confirm_codex=True)
    install.install_skill(False, confirm_codex=True)
    assert not hook.exists()
    assert skill.resolve() == install.SKILL_SRC

    hooks_install.install(False, confirm_codex=True)
    assert hook.is_file()


def test_codex_auto_approves_worker_send_and_ack():
    """Codex 작업 세션은 MCP send·ack·inbox 로 handoff 를 받고 회신 → 확인 창 없이 (~/.stoner 쓰기 허용 없이도)."""
    assert {"send", "ack", "inbox"} <= set(install.CODEX_TOOLS)
    assert not {"send", "ack"} & set(install.READONLY_TOOLS)


def _registered_codex(tmp_path, monkeypatch):
    """stoner 가 이미 등록돼 있고 읽기 도구만 승인된 Codex 설정 (send·ack 가 생기기 전 버전으로 설치한 상태)."""
    config = tmp_path / "config.toml"
    tools = "".join(f'\n[mcp_servers.stoner.tools.{n}]\napproval_mode = "approve"\n' for n in install.READONLY_TOOLS)
    config.write_text('model = "m"\n\n[mcp_servers.stoner]\ncommand = "stoner"\nargs = ["mcp"]\n' + tools)
    monkeypatch.setenv("CODEX_HOME", str(config.parent))
    monkeypatch.setattr(install.shutil, "which", lambda name: None)
    monkeypatch.setattr(install, "mcp_command", lambda: ["stoner", "mcp"])
    return config


def test_install_mcp_codex_approve_upserts_missing_tools_when_already_registered(tmp_path, monkeypatch, capsys):
    import tomllib

    config = _registered_codex(tmp_path, monkeypatch)
    before = config.read_text()
    install.install_mcp(dry_run=True, codex_approve=True)
    assert config.read_text() == before and "send, ack" in capsys.readouterr().out  # dry-run 은 보여 주기만
    install.install_mcp(dry_run=False, codex_approve=True)
    text = config.read_text()
    assert text.startswith(before)  # 기존 내용은 그대로, 빠진 도구만 뒤에 더함
    assert set(tomllib.loads(text)["mcp_servers"]["stoner"]["tools"]) == set(install.CODEX_TOOLS)
    install.install_mcp(dry_run=False, codex_approve=True)
    assert config.read_text() == text  # 두 번째는 바뀌지 않음


def test_install_mcp_without_terminal_says_why_tools_were_skipped(tmp_path, monkeypatch, capsys):
    config = _registered_codex(tmp_path, monkeypatch)
    before = config.read_text()
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    install.install_mcp(dry_run=False)
    assert config.read_text() == before
    assert "--codex-approve" in capsys.readouterr().out


def test_install_mcp_cli_accepts_codex_approve_and_old_name(monkeypatch):
    import sys
    from stoner import cli
    seen = []
    monkeypatch.setattr(install, "install_mcp", lambda dry_run, approve: seen.append((dry_run, approve)))
    for flag in ("--codex-approve", "--codex-approve-readonly"):
        monkeypatch.setattr(sys, "argv", ["stoner", "install-mcp", "--dry-run", flag])
        cli.main()
    assert seen == [(True, True), (True, True)]


@pytest.mark.parametrize("tty, columns, dry_run, lang, title", [
    (True, 80, True, "en", "Setup preview"),
    (True, 80, False, "en", "Setup"),
    (True, 80, True, "ko", "설정 미리보기"),
    (True, 50, True, "en", "Setup preview"),
    (True, 32, True, "en", "Setup preview"),
    (True, 20, True, "en", "Setup preview"),
    (True, 15, True, "en", "Setup preview"),
    (False, 80, True, "en", "Setup preview"),
])
def test_setup_output_labels_mode_and_shows_rock_in_terminal(tmp_path, monkeypatch, capsys, tty, columns, dry_run, lang, title):
    import os
    import sys

    from stoner import setup

    _isolate_setup(monkeypatch)
    monkeypatch.setenv("STONER_LANG", lang)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: tty)
    monkeypatch.setattr(setup.shutil, "get_terminal_size", lambda: os.terminal_size((columns, 24)))
    setup.setup(str(tmp_path), False, dry_run)

    output = capsys.readouterr().out
    header = output.partition("\n\n")[0]
    if tty and columns >= 20:
        assert output.startswith("\n") and not output.startswith("\n\n")
        header, separator, _ = output.removeprefix("\n").partition(f"\n\n{title}\n\n")
        assert separator
    if tty and columns == 80:
        lines = header.splitlines()
        assert lines[5].startswith("⣿⣿⣿⣿⣿⣿⣿⠁⠀⢙")
        assert len(lines[5]) > 60
        assert len(lines) == 11
    elif tty and columns in (50, 32, 20):
        lines = header.splitlines()
        assert max(map(len, lines)) <= columns
        if columns == 50:
            assert lines[5].lstrip(" ").startswith("⣿⣿⣿⣿⣿⣿⣿⠁⠀⢙")
            assert lines[11] == ""
            assert lines[12].startswith("⠀⣿⣿⣿⣿")
        else:
            assert lines[-1] == "[Stoner]" and "⣿" in lines[0]
    else:
        assert header == f"[Stoner] {title}"
        assert not output.startswith("\n")
    assert "\x1b" not in header
    if lang == "en" and dry_run:
        assert "stoner setup --dry-run --verbose" in output
        assert "[optional]" not in output and "[Integrations]" not in output
    elif lang == "en":
        assert output.index("[Integrations]") < output.index("[Environment checks]") < output.index("[next steps]")
        assert "restart running agent sessions" in output



def test_compact_setup_preview_reports_sandbox_proposal_without_diff(codex_sandbox_home, monkeypatch, capsys):
    import sys

    from stoner import cli

    config, _ = codex_sandbox_home
    _isolate_setup(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["stoner", "setup", "--dry-run", "--apply-codex-sandbox"])

    cli.main()

    output = capsys.readouterr().out
    assert "network_access or writable_roots missing" in output
    assert "+network_access = true" not in output
    assert "[optional]" not in output
    assert not config.exists()


def test_compact_setup_preview_shows_both_agent_integrations(tmp_path, monkeypatch, capsys):
    from stoner import install, setup

    _isolate_setup(monkeypatch)
    monkeypatch.setattr(setup, "_which", lambda name: f"/bin/{name}" if name in ("claude", "codex") else None)
    monkeypatch.setattr(setup, "_hooks_installed", lambda: ["claude", "codex"])
    monkeypatch.setattr(setup, "_mcp_installed", lambda: ["claude"])
    current = tmp_path / "current/skills/stoner"
    old = tmp_path / "old/skills/stoner"
    current.mkdir(parents=True)
    old.mkdir(parents=True)
    (old / "SKILL.md").write_text("---\nname: stoner\n---\n")
    claude = tmp_path / ".claude/skills/stoner"
    codex = tmp_path / ".codex/skills/stoner"
    for target, source in ((claude, current), (codex, old)):
        target.parent.mkdir(parents=True)
        target.symlink_to(source)
    monkeypatch.setattr(install, "SKILL_SRC", current)
    monkeypatch.setattr(install, "SKILL_TARGETS", [claude, codex])

    setup.setup(str(tmp_path), False, True)

    output = capsys.readouterr().out
    assert "Claude Code: hooks ✓ · MCP ✓ · skill ✓" in output
    assert "Codex: hooks ✓ · MCP ✗ · skill relink" in output
    assert codex.readlink() == old


@pytest.mark.parametrize("ok", [True, False])
def test_doctor_compact_cli_preserves_required_exit_status(monkeypatch, capsys, ok):
    import sys

    from stoner import cli, setup

    _isolate_setup(monkeypatch)
    monkeypatch.setattr(setup, "_hooks_installed", lambda: ["codex"])
    monkeypatch.setattr(setup, "_mcp_installed", lambda: ["codex"])
    monkeypatch.setattr(setup, "checks", lambda **kwargs: [
        setup.Check("required example", True, ok),
        setup.Check("optional example", False, False),
    ])
    monkeypatch.setattr(sys, "argv", ["stoner", "doctor", "--compact"])

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == (0 if ok else 1)
    output = capsys.readouterr().out
    assert "Codex: hooks ✓ · MCP ✓" in output
    assert ("required example" in output) is not ok
    assert "optional example" not in output
    assert "[optional]" not in output


@pytest.mark.parametrize(("agent", "launcher", "installed", "custom", "expected"), [
    ("claude", "preset:cmux", {"claude", "codex"}, False, 'claude -p --model sonnet --tools "" --strict-mcp-config'),
    ("codex", "preset:tmux", {"claude", "codex"}, False, "codex exec -m gpt-6-luna --sandbox read-only --skip-git-repo-check"),
    (None, "/usr/local/bin/codex", {"claude", "codex"}, False, "codex exec -m gpt-6-luna --sandbox read-only --skip-git-repo-check"),
    (None, "", {"claude", "codex"}, False, 'claude -p --model sonnet --tools "" --strict-mcp-config'),
    (None, "", {"codex"}, False, "codex exec -m gpt-6-luna --sandbox read-only --skip-git-repo-check"),
    ("codex", "preset:tmux", {"claude"}, False, ""),
    ("claude", "preset:cmux", {"codex"}, False, ""),
    (None, "", set(), False, ""),
    ("codex", "preset:tmux", set(), True, ""),
])
def test_ai_commands_follow_dispatcher(monkeypatch, agent, launcher, installed, custom, expected):
    from stoner import ingress, setup, store, top_tools, worklog

    real_which = setup.shutil.which
    monkeypatch.setattr(setup.shutil, "which", lambda name: f"/bin/{name}" if name in installed else
                        None if name in {"claude", "codex"} else real_which(name))
    conn = store.connect()
    with conn:
        if agent:
            store.insert_session(conn, "dispatcher-test", agent, "", [], "", None, 1)
            ingress.assign(conn, "dispatcher-test", 1)
        if launcher:
            store.set_setting(conn, "dispatcher_command", launcher)
            if not launcher.startswith("preset:"):
                store.approve_setting(conn, "dispatcher_command")
        if custom:
            for key, command in (("summarizer", "my-summary --json"), ("doctor_command", "my-doctor --brief")):
                store.set_setting(conn, key, command)
                store.approve_setting(conn, key)

    summarizer = "my-summary --json" if custom else expected
    doctor = "my-doctor --brief" if custom else expected
    assert worklog.summarizer(conn) == worklog.summarizer(conn, read_only=True) == summarizer
    assert top_tools.command(conn) == doctor

    rows = {row.name: row for row in setup.checks()}
    for label, command in (("summarizer (report 요약 문단)", summarizer), ("doctor_command (AI 진단)", doctor)):
        assert rows[label].ok == bool(command)
        assert rows[label].detail == ("사용자 지정 명령" if custom else command)
    if not custom:
        assert store.get_setting(conn, "summarizer", "") == store.get_setting(conn, "doctor_command", "") == ""
    conn.close()


@pytest.fixture
def channel_setup(monkeypatch):
    """setup_channel: 연결된 채널은 state["channels"], 입력은 state["typed"], Slack 설정 호출은 state["slack"]."""
    from stoner import setup
    from stoner.channels.slack import cli as slack_cli
    state = {"channels": [], "typed": [], "slack": []}
    monkeypatch.setattr(setup, "linked_channels", lambda conn: state["channels"])
    monkeypatch.setattr(slack_cli, "setup", lambda mode, server: state["slack"].append((mode, server)))
    monkeypatch.setattr(slack_cli, "set_relay", lambda server: state["slack"].append((None, server)))
    monkeypatch.setattr("builtins.input", lambda prompt="": state["typed"].pop(0))
    return state


@pytest.mark.parametrize("typed, slack, note", [
    (["", ""], [], "stoner.telegram"),                                   # 개인 → Telegram (기본)
    (["1", "2"], [("app", None)], None),                                  # 개인 → Slack 개인 앱
    (["2", "", "https://relay.example.com"], [(None, "https://relay.example.com")], "/stoner-link"),  # 회사·팀 → relay
    (["2", "1", ""], [], "/stoner-link"),                                # relay 주소는 나중에 (/stoner-link 응답의 --server)
    (["2", "2"], [("app", None)], None),                                  # 회사·팀 → Slack 개인 앱
    (["2", "3"], [], "stoner.telegram"),                                 # 회사·팀도 Telegram 가능
    (["n"], [], None),                                                   # 건너뜀
])
def test_setup_channel_picks_usage_then_channel(channel_setup, typed, slack, note):
    from stoner import setup
    channel_setup["typed"] = typed
    notes = setup.setup_channel(dry_run=False, interactive=True)
    assert channel_setup["slack"] == slack and channel_setup["typed"] == []
    assert (note in notes[0]) if note else notes == []


@pytest.mark.parametrize("retry, saved", [("https://relay.example.com/", "https://relay.example.com"), ("", "")])
def test_setup_channel_asks_again_after_bad_relay_url(monkeypatch, capsys, retry, saved):
    from stoner import setup, store
    typed = ["2", "", "relay.example.com", "https://[", retry]
    monkeypatch.setattr(setup, "linked_channels", lambda conn: [])
    monkeypatch.setattr("builtins.input", lambda prompt="": typed.pop(0))
    notes = setup.setup_channel(dry_run=False, interactive=True)
    out = capsys.readouterr().out
    assert typed == [] and out.count("https:// 여야 함") == 2
    assert "/stoner-link" not in out and len(notes) == 1 and "/stoner-link" in notes[0]  # 안내는 다음 단계에 한 번만
    conn = store.connect()
    assert store.get_setting(conn, "slack_relay_url", "") == saved
    assert store.get_setting(conn, "slack_mode", "") == ("relay" if saved else "")
    conn.close()


@pytest.mark.parametrize("relay", ["relay.example.com", "http://relay.example.com", ""])
def test_setup_checks_relay_flag_before_changing_anything(monkeypatch, relay):
    from stoner import lifecycle, setup
    monkeypatch.setattr(lifecycle, "ensure_layout", lambda *a, **k: pytest.fail("changed before the check"))
    with pytest.raises(SystemExit, match="https://"):
        setup.setup(None, False, False, relay=relay)


def test_setup_channel_relay_flag_skips_questions(channel_setup):
    from stoner import setup
    notes = setup.setup_channel(dry_run=False, interactive=False, relay="https://relay.example.com")
    assert channel_setup["slack"] == [(None, "https://relay.example.com")] and "/stoner-link" in notes[0]


@pytest.mark.parametrize("channels, mode", [(["telegram"], ""), ([], "relay")])
def test_setup_channel_leaves_existing_channel_alone(channel_setup, channels, mode):
    from stoner import setup, store
    channel_setup["channels"] = channels
    conn = store.connect()
    with conn:
        store.set_setting(conn, "slack_mode", mode)
    assert setup.setup_channel(dry_run=False, interactive=True, relay="https://relay.example.com") == []
    assert channel_setup["slack"] == []


def test_setup_channel_dry_run_or_no_tty_asks_nothing(channel_setup):
    from stoner import setup
    assert setup.setup_channel(dry_run=True, interactive=True) == []
    assert setup.setup_channel(dry_run=False, interactive=False) == []
    assert channel_setup["slack"] == []
