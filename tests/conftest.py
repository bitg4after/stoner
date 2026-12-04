import pytest

from stoner import agents


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path, monkeypatch):
    """모든 테스트가 실제 DB(~/.stoner/data) 대신 임시 DB 를 씀. 실제 설정(표시 언어 등)에 결과가 흔들리지 않게."""
    monkeypatch.setenv("STONER_DB", str(tmp_path / "isolated.sqlite"))
    # 데이터 폴더(store.data_dir: report·agentnet 첨부·백업 등)도 임시 폴더로. STONER_DB 만 바꾸면 data_dir() 는 실제 ~/.stoner/data 를,
    # 테스트가 STONER_HOME 을 빈 임시 폴더로 바꾸면 예전 위치(실제 ~/.local/share/stoner)를 가리켜 거기에 파일을 남김.
    # 실제 홈의 그 두 폴더로 갈 때만 임시 폴더로 돌리고, 테스트가 HOME·STONER_HOME 을 임시 폴더로 바꾼 경우는 그대로 따라감.
    # 설치 폴더 판정(store.stoner_home)은 그대로 둠 (보호 경로 테스트가 ~/.stoner 를 씀)
    import os
    from pathlib import Path

    from stoner import store
    real_home = Path.home()
    # 실제 에이전트와 cmux 를 실행하지 않게 HOME 을 임시 폴더로 두고 PATH 앞에 실패하는 실행 파일을 둠.
    # 이 도구들의 동작을 보는 테스트는 직접 가짜를 끼움.
    home = tmp_path / "_home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    stubs = tmp_path / "agent-stubs"
    stubs.mkdir(exist_ok=True)
    for name in ("claude", "codex", "cmux"):
        stub = stubs / name
        stub.write_text(f"#!/bin/sh\necho 'tests must not run the real {name}' >&2\nexit 127\n")
        stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{stubs}{os.pathsep}{os.environ.get('PATH', '')}")
    real = (real_home / ".stoner", real_home / ".local/share/stoner")
    real_data_dir, real_legacy = store.data_dir, store.legacy_data_dir

    def away(path: Path, instead: Path) -> Path:
        return instead if any(path.is_relative_to(r) for r in real) else path

    monkeypatch.delenv("STONER_HOME", raising=False)
    monkeypatch.setattr(store, "legacy_data_dir", lambda: away(real_legacy(), tmp_path / "stoner-legacy-data"))
    monkeypatch.setattr(store, "data_dir", lambda: away(real_data_dir(), tmp_path / "stoner-data"))
    # 개발 PC 의 환경이 섞이지 않게 (채널 주소·토큰·통신 경로를 바꾸는 값이 있으면 사용자 승인 원격 실행이 꺼짐)
    for var in ("STONER_TELEGRAM_API", "STONER_TELEGRAM_TOKEN", "STONER_TEST", "HTTPS_PROXY", "https_proxy", "ALL_PROXY",
                "all_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("STONER_LANG", raising=False)
    monkeypatch.delenv("STONER_SUMMARIZER", raising=False)
    monkeypatch.delenv("CMUX_BUNDLED_CLI_PATH", raising=False)
    monkeypatch.delenv("CMUX_SOCKET_PATH", raising=False)
    monkeypatch.delenv("CMUX_SURFACE_ID", raising=False)
    monkeypatch.setenv("STONER_NO_UPDATE_CHECK", "1")  # 테스트 중 실제 소스 레포로 git fetch 하지 않게  # cmux 안에서 테스트를 돌려도 세션에 surface 가 붙지 않게
    monkeypatch.setenv("STONER_NO_REPORT_NUDGE", "1")  # 월요일에 돌려도 세션 시작 hook 출력이 바뀌지 않게 (test_nudge 가 직접 확인)
    # 개발 PC 의 실제 에이전트 프로세스·세션 파일이 판정에 섞이지 않게 기본은 기존 pid 판정(폴백)으로 둠.
    # 프로세스 기준 판정은 test_liveness 가 직접 확인
    monkeypatch.setattr(agents, "live_sessions", lambda: agents.LiveSessions({}, set()))
    # 개발 PC 의 실제 cmux 를 부르지 않게 (알림 대상 탭 찾기가 cmux tree 를 읽음). cmux 를 보는 테스트는 직접 바꿔 끼움
    from stoner import adapters
    monkeypatch.setattr(adapters, "cmux_cli", lambda: None)
    # 실제 macOS 키체인을 읽거나 쓰지 않게. 키체인을 보는 테스트는 직접 바꿔 끼움
    from stoner.channels import keychain
    monkeypatch.setattr(keychain, "get", lambda service: None)
    monkeypatch.setattr(keychain, "exists", lambda service: False)
    monkeypatch.setattr(keychain, "put", lambda service, account, value: False)
    monkeypatch.setattr(keychain, "delete", lambda service: False)
    # 실제 launchd 등록(~/Library/LaunchAgents)을 보거나 다시 띄우지 않게 (update 가 listen 을 다시 띄움)
    from stoner import install
    monkeypatch.setattr(install, "LAUNCH_AGENTS", tmp_path / "LaunchAgents")
    for var in ("STONER_SLACK_BOT_TOKEN", "STONER_SLACK_APP_TOKEN", "STONER_SLACK_RELAY_TOKEN", "STONER_SLACK_API"):
        monkeypatch.delenv(var, raising=False)
    # Claude·Codex 세션 안에서 테스트를 돌려도 '에이전트 표시'가 섞이지 않게 (journal.caller). 필요한 테스트는 직접 넣음
    for var in [v for v in os.environ if v.startswith("CODEX_") and v != "CODEX_HOME"] + ["CLAUDECODE", "STONER_LAUNCH_ID"]:
        monkeypatch.delenv(var, raising=False)


def native_bin_dir():
    """비교 테스트용 Rust hook·MCP 바이너리 폴더: STONER_NATIVE_DIR > 지금 소스로 빌드해 설치한 것(sys.prefix/bin,
    `stoner install-scanner`). 없으면 None → Rust 쪽 테스트는 skip (Python 만으로도 전체 테스트가 통과해야 함)."""
    import os
    from pathlib import Path

    from stoner import scanner
    if os.environ.get("STONER_NATIVE_DIR"):
        return Path(os.environ["STONER_NATIVE_DIR"])
    return scanner.bin_dir() if scanner.native_ready() else None


@pytest.fixture
def native_dir():
    found = native_bin_dir()
    if found is None:
        pytest.skip("Rust hook·MCP 바이너리 없음 (stoner install-scanner 또는 STONER_NATIVE_DIR)")
    return found


@pytest.fixture(autouse=True)
def _no_detached_deliver(monkeypatch):
    """Codex Stop hook 이 띄우는 `stoner deliver`(adapters.deliver_later)를 테스트에서는 실제로 띄우지 않고 기록만."""
    from stoner import adapters
    calls = []
    monkeypatch.setattr(adapters, "deliver_later", lambda: calls.append(True), raising=False)
    return calls
