"""상시 설정 설치: 주기 sync(launchd), 에이전트 스킬 링크. 실행은 사용자가 직접 (에이전트 자기 설정 변경 방지)."""
import json
import os
import plistlib
import shutil
import subprocess
from pathlib import Path

from stoner import i18n, store

LAUNCH_AGENTS = Path.home() / "Library/LaunchAgents"
LABEL = "dev.stoner.sync"
PLIST = LAUNCH_AGENTS / f"{LABEL}.plist"
SKILL_SRC = Path(__file__).resolve().parents[2] / "skills" / "stoner"
SKILL_TARGETS = [Path.home() / ".claude/skills/stoner", Path.home() / ".codex/skills/stoner"]
# launchd 는 로그인 셸 PATH 를 모르므로 sync 가 부르는 도구(git·gh·twg·herdr)의 위치를 설치 시점에 고정
TOOLS = ("git", "gh", "twg", "herdr", "claude", "codex", "gemini")  # 에이전트 CLI 는 report 요약(summarizer)용

_EN = {
    "설치: {plist} ({n}초마다 stoner sync)": "installed: {plist} (stoner sync every {n}s)",
    "등록 실패: {err}": "registration failed: {err}",
    "제거: {plist}": "removed: {plist}",
    "설치: {plist} (stoner listen {channel} 상시 실행)": "installed: {plist} (stoner listen {channel} always on)",
    "설치: {plist} ({when} report {kind})": "installed: {plist} ({kind} report {when})",
    "설치: {plist} ({n}초마다 디스패처 감시, 채널 {channel})":
        "installed: {plist} (dispatcher watchdog every {n}s, channel {channel})",
    "매주 월요일 {at}": "every Monday {at}", "매일 {at}": "every day {at}",
    "{path} 없음 → 건너뜀": "{path} not found → skipped",
    "{target} 이미 연결됨": "{target} already linked",
    "{target} 에 다른 파일 있음 → 건너뜀 (직접 확인 필요)": "{target} has a different file → skipped (check manually)",
    "{target} 이 예전 소스({old})를 가리킴 → 지금 소스로 바꿈": "{target} points to an old source ({old}) → relinking to this source",
    "claude: 이미 등록됨": "claude: already registered",
    "claude: 명령 없음 → 건너뜀": "claude: command not found → skipped",
    "Codex 에서 읽기 전용 stoner 도구({tools})를 승인 없이 쓰게 할까? (send·ack 는 계속 물음)":
        "Let Codex use read-only stoner tools ({tools}) without approval? (send/ack still ask)",
    "codex: 승인 없이 쓰는 도구 추가 → {tools}": "codex: tools allowed without approval → {tools}",
    "codex: 읽기 전용 도구는 이미 승인 없이 씀": "codex: read-only tools already allowed without approval",
    "완료": "done",
    "codex: {path} 없음 → 건너뜀": "codex: {path} not found → skipped",
    "codex: 이미 등록됨": "codex: already registered",
    "claude: MCP 명령 갱신 {old} → {new}": "claude: MCP command updated {old} → {new}",
    "codex: {path} MCP 명령 갱신 {old} → {new}": "codex: MCP command in {path} updated {old} → {new}",
    "codex: {path} 에 추가{block}": "codex: added to {path}{block}",
    "claude: MCP 서버 제거": "claude: MCP server removed",
    "codex: {path} 에서 stoner MCP 설정 제거": "codex: stoner MCP settings removed from {path}",
    "스킬 링크 제거: {target}": "skill link removed: {target}",
    "stoner listen 다시 시작함 (launchd)": "restarted stoner listen (launchd)",
    "stoner listen 다시 시작 실패: {err}": "failed to restart stoner listen: {err}",
    "stoner listen 상시 실행이 등록돼 있지 않음 → stoner install-listen 또는 stoner channel setup":
        "stoner listen is not registered to run always → stoner install-listen or stoner channel setup",
}
t = i18n.translator(_EN)


def schedule_plist(interval_sec: int) -> dict:
    exe = shutil.which("stoner") or str(Path.home() / ".local/bin/stoner")
    dirs = []
    for d in [str(Path(exe).parent)] + [str(Path(p).parent) for t in TOOLS if (p := shutil.which(t))] + [
            "/usr/bin", "/bin", "/usr/sbin", "/sbin"]:
        if d not in dirs:
            dirs.append(d)
    log = store.data_dir() / "sync.log"
    return {
        "Label": LABEL,
        "ProgramArguments": [exe, "sync", "--quiet"],
        "StartInterval": interval_sec,
        "RunAtLoad": True,
        "EnvironmentVariables": {"PATH": ":".join(dirs), "HOME": str(Path.home())},
        "StandardOutPath": str(log),
        "StandardErrorPath": str(log),
        "Umask": 0o077,  # launchd 가 만드는 로그·report 를 사용자 전용으로 (DB 와 같은 내용이 담김)
    }


def _private_log(path: str) -> None:
    """launchd 가 로그를 만들기 전에 0o600 으로 먼저 만들어 둠."""
    Path(path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))


def install_schedule(interval_sec: int, dry_run: bool) -> None:
    data = schedule_plist(interval_sec)
    print(plistlib.dumps(data).decode())
    if dry_run:
        return
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    _private_log(data["StandardOutPath"])
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", domain, str(PLIST)], capture_output=True)  # 재설치 대비, 실패 무시
    PLIST.write_bytes(plistlib.dumps(data))
    r = subprocess.run(["launchctl", "bootstrap", domain, str(PLIST)], capture_output=True, text=True)
    print(t("설치: {plist} ({n}초마다 stoner sync)", plist=PLIST, n=interval_sec) if r.returncode == 0
          else t("등록 실패: {err}", err=r.stderr.strip()))




def report_plist(kind: str, at: str, slack: bool, summarize: bool = False) -> tuple[Path, dict]:
    """daily 는 매일 at 시각, weekly 는 매주 월요일 at 시각에 직전 기간(어제·지난주) report 생성.
    파일은 항상 남기고(데이터 폴더 reports/), slack 이면 Slack 으로도 보냄."""
    hour, minute = (int(x) for x in at.split(":"))
    base = schedule_plist(0)
    args = [base["ProgramArguments"][0], "report", kind, "--prev", "--format", "md",
            "--out", str(store.data_dir() / "reports" / f"{kind}-{{date}}.md")] + (["--slack"] if slack else []) \
        + (["--summarize"] if summarize else [])
    when = {"Hour": hour, "Minute": minute} | ({"Weekday": 1} if kind == "weekly" else {})
    label = f"dev.stoner.report.{kind}"
    log = str(store.data_dir() / "report.log")
    data = {"Label": label, "ProgramArguments": args, "StartCalendarInterval": when,
            "EnvironmentVariables": base["EnvironmentVariables"], "StandardOutPath": log, "StandardErrorPath": log,
            "Umask": base["Umask"]}
    return LAUNCH_AGENTS / f"{label}.plist", data


def install_report_schedule(kind: str, at: str, slack: bool, dry_run: bool, uninstall: bool,
                            summarize: bool = False) -> None:
    plist, data = report_plist(kind, at, slack, summarize)
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{data['Label']}"], capture_output=True)
    if uninstall:
        plist.unlink(missing_ok=True)
        print(t("제거: {plist}", plist=plist))
        return
    print(plistlib.dumps(data).decode())
    if dry_run:
        return
    (store.data_dir() / "reports").mkdir(mode=0o700, parents=True, exist_ok=True)
    _private_log(data["StandardOutPath"])
    plist.write_bytes(plistlib.dumps(data))
    r = subprocess.run(["launchctl", "bootstrap", domain, str(plist)], capture_output=True, text=True)
    print(t("설치: {plist} ({when} report {kind})", plist=plist, kind=kind,
            when=(t("매주 월요일 {at}", at=at) if kind == "weekly" else t("매일 {at}", at=at)))
          if r.returncode == 0 else t("등록 실패: {err}", err=r.stderr.strip()))


def uninstall_schedule() -> None:
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{PLIST.stem}"], capture_output=True)
    PLIST.unlink(missing_ok=True)
    print(t("제거: {plist}", plist=PLIST))


LISTEN_LABEL = "dev.stoner.listen"


def listen_plist(channel: str) -> tuple[Path, dict]:
    """stoner listen 상시 실행 (ingress v1). 죽으면 launchd 가 다시 띄움 (KeepAlive, 30초 간격).
    dispatcher_command 가 부르는 도구(tmux 등)도 찾게 PATH 에 넣음."""
    base = schedule_plist(0)
    dirs = base["EnvironmentVariables"]["PATH"].split(":")
    for tool in ("tmux", "cmux"):
        if (p := shutil.which(tool)) and str(Path(p).parent) not in dirs:
            dirs.insert(-4, str(Path(p).parent))
    from stoner import ingress
    log = str(ingress.listen_log_path())
    data = {
        "Label": LISTEN_LABEL,
        "ProgramArguments": [base["ProgramArguments"][0], "listen", "--channel", channel],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "EnvironmentVariables": {**base["EnvironmentVariables"], "PATH": ":".join(dirs)},
        "StandardOutPath": log,
        "StandardErrorPath": log,
        "Umask": base["Umask"],
    }
    return listen_plist_path(), data


def listen_plist_path() -> Path:
    return LAUNCH_AGENTS / f"{LISTEN_LABEL}.plist"


def install_listen(channel: str, dry_run: bool, uninstall: bool, show: bool = True) -> None:
    plist, data = listen_plist(channel)
    domain = f"gui/{os.getuid()}"
    if uninstall:
        subprocess.run(["launchctl", "bootout", f"{domain}/{LISTEN_LABEL}"], capture_output=True)
        plist.unlink(missing_ok=True)
        print(t("제거: {plist}", plist=plist))
        return
    if show:
        print(plistlib.dumps(data).decode())
    if dry_run:
        return
    plist.parent.mkdir(parents=True, exist_ok=True)
    _private_log(data["StandardOutPath"])
    subprocess.run(["launchctl", "bootout", f"{domain}/{LISTEN_LABEL}"], capture_output=True)  # 재설치 대비
    plist.write_bytes(plistlib.dumps(data))
    r = subprocess.run(["launchctl", "bootstrap", domain, str(plist)], capture_output=True, text=True)
    print(t("설치: {plist} (stoner listen {channel} 상시 실행)", plist=plist, channel=channel) if r.returncode == 0
          else t("등록 실패: {err}", err=r.stderr.strip()))


def restart_listen() -> bool:
    """launchd 로 도는 stoner listen 을 끄고 바로 다시 띄움 (새 코드 적용). 등록돼 있지 않으면 False."""
    if not listen_plist_path().exists():
        print(t("stoner listen 상시 실행이 등록돼 있지 않음 → stoner install-listen 또는 stoner channel setup"))
        return False
    r = subprocess.run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{LISTEN_LABEL}"],
                       capture_output=True, text=True)
    print(t("stoner listen 다시 시작함 (launchd)") if r.returncode == 0
          else t("stoner listen 다시 시작 실패: {err}", err=r.stderr.strip()))
    return r.returncode == 0


WATCHDOG_LABEL = "dev.stoner.watchdog"
WATCHDOG_INTERVAL = 60


def watchdog_plist(channel: str) -> tuple[Path, dict]:
    """디스패처 장애 감시 (failover.py). listen 과 따로 1분마다 한 번 실행 → listen·dispatcher 가 멈춰도 돎.
    새 디스패처를 띄울 수 있게 PATH 는 listen 과 같게."""
    _, base = listen_plist(channel)
    log = str(store.data_dir() / "watchdog.log")
    data = {
        "Label": WATCHDOG_LABEL,
        "ProgramArguments": [base["ProgramArguments"][0], "watchdog", "--channel", channel],
        "StartInterval": WATCHDOG_INTERVAL,
        "RunAtLoad": True,
        "EnvironmentVariables": base["EnvironmentVariables"],
        "StandardOutPath": log,
        "StandardErrorPath": log,
        "Umask": base["Umask"],
    }
    return LAUNCH_AGENTS / f"{WATCHDOG_LABEL}.plist", data


def install_watchdog(channel: str, dry_run: bool, uninstall: bool) -> None:
    plist, data = watchdog_plist(channel)
    domain = f"gui/{os.getuid()}"
    if uninstall:
        subprocess.run(["launchctl", "bootout", f"{domain}/{WATCHDOG_LABEL}"], capture_output=True)
        plist.unlink(missing_ok=True)
        print(t("제거: {plist}", plist=plist))
        return
    print(plistlib.dumps(data).decode())
    if dry_run:
        return
    plist.parent.mkdir(parents=True, exist_ok=True)
    _private_log(data["StandardOutPath"])
    subprocess.run(["launchctl", "bootout", f"{domain}/{WATCHDOG_LABEL}"], capture_output=True)  # 재설치 대비
    plist.write_bytes(plistlib.dumps(data))
    r = subprocess.run(["launchctl", "bootstrap", domain, str(plist)], capture_output=True, text=True)
    print(t("설치: {plist} ({n}초마다 디스패처 감시, 채널 {channel})", plist=plist, n=WATCHDOG_INTERVAL, channel=channel)
          if r.returncode == 0 else t("등록 실패: {err}", err=r.stderr.strip()))


def _old_skill_link(target: Path) -> bool:
    """다른 위치의 stoner 스킬(…/skills/stoner, SKILL.md 가 stoner 스킬)을 가리키는 링크인지. 그 밖의 파일·링크는 건드리지 않음."""
    if not target.is_symlink():
        return False
    dest = Path(os.readlink(target))
    if not dest.is_absolute():
        dest = target.parent / dest
    if dest.parts[-2:] != ("skills", "stoner"):
        return False
    if not dest.exists():  # 예전 소스를 지워 깨진 링크
        return True
    skill = dest / "SKILL.md"
    return skill.is_file() and "\nname: stoner\n" in skill.read_text(errors="replace")[:500]


def install_skill(dry_run: bool) -> None:
    for target in SKILL_TARGETS:
        if not target.parent.parent.exists():  # 에이전트 폴더(~/.claude 등) 자체가 없으면 그 에이전트는 안 씀
            print(t("{path} 없음 → 건너뜀", path=target.parent.parent))
            continue
        if target.is_symlink() and target.resolve() == SKILL_SRC:
            print(t("{target} 이미 연결됨", target=target))
            continue
        if _old_skill_link(target):  # 소스를 옮긴 뒤(다른 checkout·vendored 사본에서 옮김) 남은 링크. 깨진 링크도
            print(t("{target} 이 예전 소스({old})를 가리킴 → 지금 소스로 바꿈", target=target, old=os.readlink(target)))
            if not dry_run:
                target.unlink()
                target.symlink_to(SKILL_SRC)
            continue
        if target.exists() or target.is_symlink():
            print(t("{target} 에 다른 파일 있음 → 건너뜀 (직접 확인 필요)", target=target))
            continue
        print(f"{target} → {SKILL_SRC}")
        if not dry_run:
            target.parent.mkdir(exist_ok=True)
            target.symlink_to(SKILL_SRC)


CODEX_CONFIG = Path.home() / ".codex/config.toml"


# 읽기·파일 생성만 하는 도구. 메시지를 보내거나 상태를 바꾸는 send·ack 는 넣지 않음
READONLY_TOOLS = ("status", "who", "inbox", "report", "memos")


def codex_auto_approve(tools: tuple[str, ...], dry_run: bool) -> list[str]:
    """Codex 가 stoner MCP 도구를 승인 묻지 않고 쓰게 config.toml 에 도구별 approval_mode 를 추가. 추가한 도구 반환."""
    if not CODEX_CONFIG.exists():
        return []
    text = CODEX_CONFIG.read_text()
    added = [name for name in tools if f"[mcp_servers.stoner.tools.{name}]" not in text]
    block = "".join(f'\n[mcp_servers.stoner.tools.{name}]\napproval_mode = "approve"\n' for name in added)
    if block and not dry_run:
        store.backup(CODEX_CONFIG)
        with CODEX_CONFIG.open("a") as f:
            f.write(block)
    return added


def _ask(question: str) -> bool:
    import sys
    if not sys.stdin.isatty():  # 에이전트·스크립트가 돌릴 때는 묻지 않고 기본값(아니오)
        return False
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def mcp_command() -> list[str]:
    """MCP 서버 실행 명령. Rust stoner-mcp 가 지금 소스로 빌드돼 있으면 그것(대기 메모리가 적음), 아니면 Python stoner mcp.
    Rust 쪽은 ~/.stoner 실행 환경에서 돌 때만: 개발용 환경(uv run)의 바이너리가 실제 등록에 들어가지 않게."""
    from stoner import lifecycle, scanner
    if lifecycle.in_home_venv() and scanner.native_ready():
        return [str(scanner.installed_path(scanner.NATIVE, "stoner-mcp"))]
    return [shutil.which("stoner") or str(Path.home() / ".local/bin/stoner"), "mcp"]


def _claude_registered(out: str) -> str:
    """`claude mcp get stoner` 출력의 Command·Args 를 한 줄로."""
    fields = {k.strip(): v.strip() for k, _, v in (line.partition(":") for line in out.splitlines()) if v}
    return " ".join(x for x in (fields.get("Command", ""), fields.get("Args", "")) if x)


def _codex_registered(text: str) -> str | None:
    import tomllib
    try:
        server = tomllib.loads(text).get("mcp_servers", {}).get("stoner")
    except tomllib.TOMLDecodeError:
        return None
    return " ".join([server.get("command", ""), *server.get("args", [])]) if isinstance(server, dict) else None


def _codex_block(cmd: list[str]) -> str:
    # TOML 기본 문자열은 JSON 문자열 이스케이프와 같음
    return f'\n[mcp_servers.stoner]\ncommand = {json.dumps(cmd[0])}\nargs = {json.dumps(cmd[1:])}\n'


def set_codex_mcp(text: str, cmd: list[str]) -> str:
    """config.toml 의 [mcp_servers.stoner] 의 command·args 만 바꿈 (하위 표 tools.* 와 다른 설정은 그대로)."""
    out, section, done = [], None, False
    for line in text.splitlines(keepends=True):
        head = line.strip()
        if head.startswith("["):
            section = head.strip("[]").strip()
        key = head.partition("=")[0].strip()
        if section == "mcp_servers.stoner" and key in ("command", "args"):
            if not done:
                out.append(f"command = {json.dumps(cmd[0])}\nargs = {json.dumps(cmd[1:])}\n")
                done = True
            continue
        out.append(line)
    return "".join(out)


def install_mcp(dry_run: bool, codex_approve: bool | None = None, only_update: bool = False) -> None:
    """Claude(user scope)·Codex 에 stoner MCP 서버 등록. 이미 있으면 명령만 지금 모양(mcp_command)으로 맞춤.
    codex_approve: Codex 에서 읽기 전용 도구를 승인 없이 쓰게 할지. None 이면 터미널에서 물음.
    only_update: 등록돼 있는 것만 맞추고 새로 등록하지 않음 (Rust 바이너리를 새로 빌드·삭제한 뒤)."""
    cmd = mcp_command()
    want = " ".join(cmd)
    listed = subprocess.run(["claude", "mcp", "get", "stoner"], capture_output=True, text=True) \
        if shutil.which("claude") else None
    if listed is None:
        print(t("claude: 명령 없음 → 건너뜀"))
    elif listed.returncode == 0:
        old = _claude_registered(listed.stdout)
        if old == want:
            print(t("claude: 이미 등록됨"))
        else:
            # claude mcp 에 고치기 명령이 없어서 지우고 다시 등록
            print(t("claude: MCP 명령 갱신 {old} → {new}", old=old, new=want))
            if not dry_run:
                subprocess.run(["claude", "mcp", "remove", "--scope", "user", "stoner"], capture_output=True)
                r = subprocess.run(["claude", "mcp", "add", "--scope", "user", "stoner", "--", *cmd], capture_output=True, text=True)
                print("  →", t("완료") if r.returncode == 0 else r.stderr.strip())
    elif not only_update:
        add = ["claude", "mcp", "add", "--scope", "user", "stoner", "--", *cmd]
        print("claude:", " ".join(add))
        if not dry_run:
            r = subprocess.run(add, capture_output=True, text=True)
            print("  →", t("완료") if r.returncode == 0 else r.stderr.strip())
    if not CODEX_CONFIG.exists():
        print(t("codex: {path} 없음 → 건너뜀", path=CODEX_CONFIG))
    elif "[mcp_servers.stoner]" in (text := CODEX_CONFIG.read_text()):
        old = _codex_registered(text)
        if old == want or old is None:  # 못 읽는 파일은 손대지 않음
            print(t("codex: 이미 등록됨"))
        else:
            print(t("codex: {path} MCP 명령 갱신 {old} → {new}", path=CODEX_CONFIG, old=old, new=want))
            if not dry_run:
                store.backup(CODEX_CONFIG)
                CODEX_CONFIG.write_text(set_codex_mcp(text, cmd))
    elif not only_update:
        block = _codex_block(cmd)
        print(t("codex: {path} 에 추가{block}", path=CODEX_CONFIG, block=block))
        if not dry_run:
            store.backup(CODEX_CONFIG)
            with CODEX_CONFIG.open("a") as f:
                f.write(block)
    if only_update or not CODEX_CONFIG.exists():
        return
    text = CODEX_CONFIG.read_text()
    todo = [n for n in READONLY_TOOLS if f"[mcp_servers.stoner.tools.{n}]" not in text]
    if todo:
        if codex_approve is None:
            codex_approve = _ask(t("Codex 에서 읽기 전용 stoner 도구({tools})를 승인 없이 쓰게 할까? (send·ack 는 계속 물음)",
                                   tools=", ".join(todo)))
        if codex_approve:
            added = codex_auto_approve(tuple(todo), dry_run)
            print(t("codex: 승인 없이 쓰는 도구 추가 → {tools}", tools=", ".join(added)))
    else:
        print(t("codex: 읽기 전용 도구는 이미 승인 없이 씀"))


def strip_codex_mcp(text: str) -> str:
    """config.toml 에서 [mcp_servers.stoner] 와 그 하위 표([mcp_servers.stoner.tools.*]) 만 뺌."""
    out, skip = [], False
    for line in text.splitlines(keepends=True):
        head = line.strip()
        if head.startswith("["):
            name = head.strip("[]").strip()
            skip = name == "mcp_servers.stoner" or name.startswith("mcp_servers.stoner.")
        if not skip:
            out.append(line)
    return "".join(out).rstrip("\n") + "\n" if out else ""


def uninstall_mcp(dry_run: bool) -> None:
    if shutil.which("claude") and subprocess.run(["claude", "mcp", "get", "stoner"], capture_output=True).returncode == 0:
        print(t("claude: MCP 서버 제거"))
        if not dry_run:
            subprocess.run(["claude", "mcp", "remove", "--scope", "user", "stoner"], capture_output=True)
    if CODEX_CONFIG.exists():
        text = CODEX_CONFIG.read_text()
        stripped = strip_codex_mcp(text)
        if stripped != text:
            print(t("codex: {path} 에서 stoner MCP 설정 제거", path=CODEX_CONFIG))
            if not dry_run:
                store.backup(CODEX_CONFIG)
                CODEX_CONFIG.write_text(stripped)


def uninstall_skill(dry_run: bool) -> None:
    for target in SKILL_TARGETS:
        # 소스 위치를 옮겼으면 링크 대상이 지금 SKILL_SRC 와 다를 수 있어서 링크 모양(…/skills/stoner)으로 판정
        if target.is_symlink() and Path(os.readlink(target)).parts[-2:] == ("skills", "stoner"):
            print(t("스킬 링크 제거: {target}", target=target))
            if not dry_run:
                target.unlink()


def uninstall_schedules(dry_run: bool) -> None:
    """주기 sync·자동 report·디스패처 감시 launchd 등록 중 있는 것만 해제."""
    for plist in [PLIST, LAUNCH_AGENTS / f"{WATCHDOG_LABEL}.plist"] + \
            [LAUNCH_AGENTS / f"dev.stoner.report.{kind}.plist" for kind in ("daily", "weekly")]:
        if not plist.exists():
            continue
        print(t("제거: {plist}", plist=plist))
        if not dry_run:
            subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{plist.stem}"], capture_output=True)
            plist.unlink()
