import pytest

from stoner import agents

# conftest 밖(scratchpad probe 등)에서 `from tests.conftest import *` 해도 격리 fixture 가 들어오게 밑줄 이름까지 내보냄.
# 빠지면 그 테스트가 실제 DB 에서 돎 (2026-12 사고). store.refuse_real_db_in_tests 가 마지막 방어선
__all__ = ["_isolated_db", "_no_detached_deliver", "native_bin_dir", "native_dir"]

_SESSION_ENV = {}


def pytest_configure(config):
    """수집 단계(테스트 모듈 import)도 격리: fixture 는 테스트마다 걸리므로 그 전에 import 되는 코드
    (예: mcp_server 의 ROOT = store.work_root())가 실제 DB 를 열어 지금 코드의 스키마로 올리는 일이 있었음.
    세션 동안 STONER_DB 를 없는 임시 경로로 둠. 테스트별 값은 _isolated_db 가 다시 정함."""
    import os
    import tempfile
    from pathlib import Path
    _SESSION_ENV["STONER_DB"] = os.environ.get("STONER_DB")
    os.environ["STONER_DB"] = str(Path(tempfile.mkdtemp(prefix="stoner-pytest-")) / "collect.sqlite")


def pytest_unconfigure(config):
    import os
    if "STONER_DB" not in _SESSION_ENV:
        return
    old = _SESSION_ENV.pop("STONER_DB")
    if old is None:
        os.environ.pop("STONER_DB", None)
    else:
        os.environ["STONER_DB"] = old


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
    for var in [v for v in os.environ if v.startswith(("CODEX_", "HERDR_")) and v != "CODEX_HOME"] + [
            "CLAUDECODE", "STONER_LAUNCH_ID", "TERM_PROGRAM"]:  # herdr 탭에서 돌려도 시험 세션이 herdr 안으로 기록되지 않게
        monkeypatch.delenv(var, raising=False)
    # top 배너의 사용량 칩이 실제 ~/.codex/sessions 를 읽지 않게
    from stoner import usage
    monkeypatch.setattr(usage, "codex_home", lambda: tmp_path / "codex-home")
    monkeypatch.setattr(usage, "_CACHE", {})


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
    monkeypatch.setattr(adapters, "deliver_later", lambda session=None: calls.append(session or True), raising=False)
    return calls


@pytest.fixture(autouse=True)
def _no_screen_follower(monkeypatch):
    """웹에서 Codex 창에 답한 뒤 화면을 이어 보는 스레드(tabscreen.follow)가 테스트가 끝난 뒤까지 남지 않게. 그 동작은 직접 불러서 봄."""
    from stoner import top_web_write
    calls = []
    monkeypatch.setattr(top_web_write, "_follow", lambda *args: calls.append(args), raising=False)
    return calls


@pytest.fixture(autouse=True)
def _no_launcher_probe(monkeypatch):
    """새 세션을 띄우기 전에 이 맥의 실제 cmux·herdr 에 묻지 않게. 확인 자체는 tests/test_launch_probe.py 가 되살려 봄."""
    from stoner import ingress
    real = ingress.require_launcher
    monkeypatch.setattr(ingress, "require_launcher", lambda template: None)
    return real


@pytest.fixture(autouse=True)
def _no_native_procs(monkeypatch):
    """설치된 Rust stoner-procs 가 있어도 가짜 ps·lsof 출력을 쓰는 테스트가 실제 프로세스를 읽지 않게.
    stoner-procs 경로는 tests/test_native_procs.py 가 직접 되살려 봄."""
    from stoner import agents
    monkeypatch.setattr(agents, "_native_procs", lambda *args: None)


@pytest.fixture(autouse=True)
def _no_detached_reminders(monkeypatch):
    """메모를 바꿀 때 띄우는 미리알림 동기화 자식(reminders._spawn)을 테스트에서는 절대 띄우지 않고 인자만 기록.
    임시 HOME·DB 로는 macOS 미리알림 저장소가 격리되지 않음 — 자식이 뜨면 실제 미리알림 앱에 쓸 수 있음 (PR #174 리뷰 ⑨).
    2중 방어: reminders_osa 는 PYTEST_CURRENT_TEST 가 있는 환경(이 자식이 물려받음)에서 osascript 를 거부함."""
    from stoner import reminders
    calls = []
    monkeypatch.setattr(reminders, "_spawn", lambda argv: calls.append(list(argv)))
    return calls


@pytest.fixture(autouse=True)
def _no_remote_approval_session(monkeypatch):
    """원격 승인 세션(approval_session.py)은 listen 메모리라 테스트 사이에 남지 않게 비우고, 기본은 꺼 둠: 다른 테스트가
    채널 말을 보낼 때마다 세션 시작 안내 글이 끼거나 위험 작업 버튼이 바뀌지 않게. 이 동작을 보는 테스트는
    remote_approval_hours 를 직접 정함."""
    from stoner import approval_session
    approval_session.reset()
    monkeypatch.setattr(approval_session, "DEFAULT_HOURS", 0.0)
    yield
    approval_session.reset()
