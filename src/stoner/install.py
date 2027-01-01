"""상시 설정 설치: 주기 sync(launchd), 에이전트 스킬 링크. 실행은 사용자가 직접 (에이전트 자기 설정 변경 방지)."""
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from stoner import codex_config, distribution, i18n, proc, shared, store

LAUNCH_AGENTS = Path.home() / "Library/LaunchAgents"
LABEL = "dev.stoner.sync"
PLIST = LAUNCH_AGENTS / f"{LABEL}.plist"
SKILL_SRC = distribution.source_tree() / "skills" / "stoner"
SKILL_TARGETS = [Path.home() / ".claude/skills/stoner", Path.home() / ".codex/skills/stoner"]
# launchd 는 로그인 셸 PATH 를 모르므로 sync 가 부르는 도구(git·gh·twg·herdr)의 위치를 설치 시점에 고정
TOOLS = ("git", "gh", "twg", "herdr", "claude", "codex", "gemini")  # 에이전트 CLI 는 report 요약(summarizer)용

_EN = {
    "설치: {plist} ({n}초마다 stoner sync)": "installed: {plist} (stoner sync every {n}s)",
    "listen 등록 또는 새 PID·버전 확인 실패 ({err}). 복구: stoner install-listen --channel {channel}":
        "Failed to verify listen registration, new PID or version ({err}). Recover with stoner install-listen --channel {channel}",
    "등록 실패: {err}": "registration failed: {err}",
    "제거: {plist}": "removed: {plist}",
    " (도는 herdr 서버는 탭이 꺼지지 않게 로그아웃할 때까지 둠)": " (a running herdr server stays until you log out, so its tabs are not closed)",
    "herdr 실행 파일을 찾을 수 없음": "the herdr executable was not found",
    "launchd 가 띄운 herdr 서버(PID {pid})가 도는 중 → 지금 해제하면 모든 탭의 에이전트가 함께 꺼짐. 그래도 하려면 --force":
        "the herdr server started by launchd (PID {pid}) is running → removing it now ends the agents in all its tabs. To do it anyway: --force",
    "설치: {plist} — 도는 서버(PID {pid})는 그대로 둠. 바뀐 내용은 다음 로그인부터 (지금 바꾸려면 --force, 모든 탭이 꺼짐)":
        "installed: {plist} — the running server (PID {pid}) is left alone. Changes apply from the next login (--force applies them now and ends all tabs)",
    "설치: {plist} (herdr 서버 상시 실행)": "installed: {plist} (keeps the herdr server running)",
    "이미 켜 둔 herdr 서버가 있으면 그대로 두고, 그 서버가 꺼지면 30초 안에 이어받음":
        "a herdr server you already started is left alone; launchd takes over within 30s of it stopping",
    "listen 실행 중 (PID {pid}), 새 설치본인지 확인 못 함": "listen is running (PID {pid}), but the new install could not be verified",
    "새 listen 이 시작되지 않음 ({err})": "the new listener did not start ({err})",
    "설치: {plist} (stoner listen {channel} 상시 실행)": "installed: {plist} (stoner listen {channel} always on)",
    "설치: {plist} ({when} report {kind})": "installed: {plist} ({kind} report {when})",
    "설치: {plist} ({n}초마다 디스패처 감시, 채널 {channel})":
        "installed: {plist} (dispatcher watchdog every {n}s, channel {channel})",
    "매주 월요일 {at}": "every Monday {at}", "매일 {at}": "every day {at}",
    "설치: {plist} ({n}초마다 사용자 메모 → 미리알림)": "installed: {plist} (user memos → Reminders every {n}s)",
    "처음 한 번 '미리알림' 제어 확인 창이 뜨면 허용 (거부했으면 시스템 설정 → 개인정보 보호 및 보안 → 자동화)":
        "allow the one-time prompt to control 'Reminders' (if you denied it: System Settings → Privacy & Security → "
        "Automation)",
    "미리알림 연동 실패: {code}": "Reminders sync failed: {code}",
    "미리알림 정리 {n}건 · 실패 {f}건 (실패한 것은 연결을 남김 → 다시 --uninstall --purge)":
        "cleaned up {n} reminders · {f} failed (failed ones keep their link → run --uninstall --purge again)",
    "이전 등록 복구도 실패: {err} — 미리알림 연동을 껐음. 다시 켜려면 stoner install-reminders":
        "restoring the previous registration also failed: {err} — Reminders sync is now off. Run stoner install-reminders "
        "to turn it on again",
    "대상: 미리알림 앱의 기본 계정 안의 목록 '{name}'. 로컬에만 두려면 미리알림 설정에서 기본 계정을 '나의 Mac에' 로":
        "target: the list '{name}' in the Reminders default account. To keep it local only, set the default account "
        "to 'On My Mac' in Reminders settings",
    "{path} 없음 → 건너뜀": "{path} not found → skipped",
    "이 Codex 스킬 연결을 적용할까?": "Apply this Codex skill link?",
    "{target} 이미 연결됨": "{target} already linked",
    "{target} 에 다른 파일 있음 → 건너뜀 (직접 확인 필요)": "{target} has a different file → skipped (check manually)",
    "{target} 이 예전 소스({old})를 가리킴 → 지금 소스로 바꿈": "{target} points to an old source ({old}) → relinking to this source",
    "claude: 이미 등록됨": "claude: already registered",
    "claude: 명령 없음 → 건너뜀": "claude: command not found → skipped",
    "Codex 에서 stoner 도구({tools})를 승인 없이 쓰게 할까? (작업 세션이 handoff 를 받고 회신하는 send·ack 포함)":
        "Let Codex use stoner tools ({tools}) without approval? (includes send/ack, which working sessions use to take and answer handoffs)",
    "codex: 승인 없이 쓰는 도구 {tools} 가 빠져 있음 — 터미널이 아니라 묻지 않고 건너뜀. "
    "추가하려면 stoner install-mcp --codex-approve":
        "codex: stoner tools {tools} are not approved yet; skipped because there is no terminal to ask. "
        "Add them with stoner install-mcp --codex-approve",
    "codex: 승인 없이 쓰는 도구 추가 → {tools}": "codex: tools allowed without approval → {tools}",
    "완료": "done",
    "Codex MCP 등록 변경 ({path}): {command}": "Codex MCP registration change ({path}): {command}",
    "Codex MCP 일상 도구 기본 승인: {tools}": "Codex MCP routine tools allowed by default: {tools}",
    "이 Codex MCP 등록을 적용할까?": "Apply this Codex MCP registration?",
    "claude: MCP 명령 갱신 {old} → {new}": "claude: MCP command updated {old} → {new}",
    "claude: MCP 서버 제거": "claude: MCP server removed",
    "codex: {path} 에서 stoner MCP 설정 제거": "codex: stoner MCP settings removed from {path}",
    "스킬 링크 제거: {target}": "skill link removed: {target}",
    "stoner listen 다시 시작함 (launchd)": "restarted stoner listen (launchd)",
    "stoner listen 이 내려가 있어 다시 등록함 (launchd)": "stoner listen was not loaded → registered it again (launchd)",
    "stoner listen 다시 등록 실패: {err} — stoner install-listen 으로 다시 등록":
        "could not register stoner listen again: {err} — run stoner install-listen",
    "stoner listen 다시 시작 실패: {err}": "failed to restart stoner listen: {err}",
    "stoner listen 상시 실행이 등록돼 있지 않음 → stoner install-listen 또는 stoner channel setup":
        "stoner listen is not registered to run always → stoner install-listen or stoner channel setup",
    "listen plist 의 PYTHONPATH 가 설치본이 아닌 코드를 가리킴: {path}":
        "PYTHONPATH in the listen plist points to code other than the install: {path}",
    "listen plist 의 Program(실행 파일)이 설치본과 다름: {exe} (설치본 {installed})":
        "the listen plist Program (executable) differs from the install: {exe} (install: {installed})",
    "listen plist 의 실행 파일이 설치본과 다름: {exe} (설치본 {installed})":
        "the listen plist runs a different executable: {exe} (install: {installed})",
    "listen plist 의 명령이 install-listen 이 쓰는 모양과 다름: 인자 {n}개, {pos}번째 인자부터 다름{opts} "
    "(기대: listen --channel {names})":
        "the listen plist command differs from what install-listen writes: {n} arguments, different from argument "
        "{pos}{opts} (expected: listen --channel {names})",
    ", 모르는 옵션 {names}": ", unknown options {names}",
    "실행 중인 listen(pid {pid})의 버전을 확인할 수 없음 (listen {version} · 설치본 {installed})":
        "cannot tell the running listen's (pid {pid}) version (listen {version} · install {installed})",
    "실행 중인 listen(pid {pid})의 코드: {module} (설치본 {installed})":
        "the running listen (pid {pid}) loads code from {module} (install: {installed})",
    "실행 중인 listen(pid {pid})의 버전: {version} (설치본 {installed}) → 다시 시작 필요 (stoner listen --restart)":
        "the running listen (pid {pid}) is version {version} (install: {installed}) → restart it (stoner listen --restart)",
    "실행 중인 listen(pid {pid})이 코드 기록을 남기지 않음 (이 확인 전 코드로 뜸) → 어떤 코드인지 모름":
        "the running listen (pid {pid}) left no code record (started by code older than this check) → its code is unknown",
}
t = i18n.translator(_EN)


def schedule_plist(interval_sec: int) -> dict:
    exe = distribution.command()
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




def report_label(kind: str) -> str:
    return f"dev.stoner.report.{kind}"


def report_plist(kind: str, at: str, slack: bool, summarize: bool = False) -> tuple[Path, dict]:
    """daily 는 매일 at 시각, weekly 는 매주 월요일 at 시각에 직전 기간(어제·지난주) report 생성.
    파일은 항상 남기고(데이터 폴더 reports/), slack 이면 Slack 으로도 보냄."""
    hour, minute = (int(x) for x in at.split(":"))
    base = schedule_plist(0)
    args = [base["ProgramArguments"][0], "report", kind, "--prev", "--format", "md",
            "--out", str(store.data_dir() / "reports" / f"{kind}-{{date}}.md")] + (["--slack"] if slack else []) \
        + (["--summarize"] if summarize else [])
    when = {"Hour": hour, "Minute": minute} | ({"Weekday": 1} if kind == "weekly" else {})
    label = report_label(kind)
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
# launchd 는 이 값이 없으면 앱보다 낮은 CPU 우선순위로 돌려서, 맥이 바쁘면 회신·승인 버튼이 몇 초씩 밀림. 채널 답은 사용자가 기다리는 일
LISTEN_PROCESS_TYPE = "Interactive"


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
        "ProcessType": LISTEN_PROCESS_TYPE,
        "ThrottleInterval": 30,
        "EnvironmentVariables": {**base["EnvironmentVariables"], "PATH": ":".join(dirs)},
        "StandardOutPath": log,
        "StandardErrorPath": log,
        "Umask": base["Umask"],
    }
    return listen_plist_path(), data


LISTEN_READY_SEC = 45  # launchd 재기동 제한(30초)과 이전 listener의 잠금 해제를 기다림
BOOTSTRAP_RETRIES = 5
BOOTSTRAP_RETRY_SEC = 1.0
BOOTSTRAP_EIO = 5  # "Bootstrap failed: 5: Input/output error": 앞 bootout 정리가 덜 끝났거나 이미 올라와 있음


def agent_loaded(domain: str, label: str, launchctl: str = "launchctl") -> bool:
    return subprocess.run([launchctl, "print", f"{domain}/{label}"], capture_output=True).returncode == 0


def bootstrap_agent(domain: str, label: str, plist: Path, launchctl: str = "launchctl") -> subprocess.CompletedProcess:
    """launchctl bootstrap. 실패 5(EIO)는 잠깐 뒤 다시 하고, 그새 서비스가 올라와 있으면 성공으로 봄
    (2026-12-09: install-listen 이 '등록 실패' 를 냈지만 listen 은 떠 있었고, stoner update 는 같은 실패로 중단돼
    listen 이 내려간 채 끝났음). 다른 실패 코드는 그대로 돌려줌."""
    import time
    cmd = [launchctl, "bootstrap", domain, str(plist)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    for _ in range(BOOTSTRAP_RETRIES):
        if r.returncode != BOOTSTRAP_EIO:
            return r
        time.sleep(BOOTSTRAP_RETRY_SEC)
        if agent_loaded(domain, label, launchctl):
            return subprocess.CompletedProcess(r.args, 0, r.stdout, "")
        r = subprocess.run(cmd, capture_output=True, text=True)
    return r

def listen_plist_path() -> Path:
    return LAUNCH_AGENTS / f"{LISTEN_LABEL}.plist"


# ---------- listen 이 설치본 코드로 도는지 (doctor) ----------
# 2026-12-06: plist 에 손으로 넣은 PYTHONPATH 로 listen 만 옛 실험 코드로 돌아, listen 쪽 재설계 기능이 설정과 상관없이
# 꺼져 있었음. listen 은 시작할 때 자기 코드 위치·버전을 남기고, doctor 가 plist 와 그 기록을 설치본과 비교함.

def _version_of(module: Path) -> str | None:
    """이 stoner 패키지 폴더의 버전. 소스 트리(src/stoner 옆 pyproject.toml)면 그 값, 아니면(wheel·brew 등) 설치한
    배포 패키지 메타데이터 (#176 리뷰 5: wheel 설치에서 None 이던 것). 둘 다 없으면 None (미확인)."""
    import importlib.metadata
    from stoner import updates
    pyproject = module.parent.parent / "pyproject.toml"
    if module.parent.name == "src" and pyproject.is_file():
        text = pyproject.read_text(errors="replace")
        if re.search(r'^name\s*=\s*"stoner"', text, re.M) and (version := updates._version(text)):
            return version
    try:
        return importlib.metadata.version("stoner")
    except Exception:
        return None


def code_identity() -> dict:
    """지금 프로세스가 불러온 stoner 코드 위치와 버전."""
    import stoner
    module = Path(stoner.__file__).resolve().parent
    return {"module": str(module), "version": _version_of(module)}


def listen_code_path() -> Path:
    return store.db_path().parent / "listen-code.json"  # listen.lock 옆 (DB 하나에 listen 하나)


def record_listen_code() -> None:
    """listen 시작 때 (lock 을 잡은 뒤) 코드 위치·버전을 남김. 실패해도 listen 은 그대로 돔.
    같은 폴더의 새 임시 일반 파일(O_EXCL, 0600)에 다 쓴 뒤 os.replace 로 바꿈: 기존 경로가 심볼릭 링크여도 가리키는
    파일을 건드리지 않고, 쓰다 멈추면 마지막 정상 기록이 남음 (#176 리뷰 7)."""
    import tempfile
    import time
    path = listen_code_path()
    tmp = None
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".listen-code.", suffix=".tmp", dir=path.parent)  # 0600, 새 파일만
        with os.fdopen(fd, "w") as f:
            json.dump({"pid": os.getpid(), "started": time.time(), **code_identity()}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        tmp = None
    except (OSError, TypeError, ValueError):
        pass
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _same_file(a: str, b: str) -> bool:
    return a == b or Path(a).resolve() == Path(b).resolve()


def _other_stoner_paths(pythonpath: str) -> list[str]:
    """PYTHONPATH 항목 중 설치본이 아닌 stoner 패키지를 담은 것. 재정의 자체(설치본 폴더·stoner 없는 폴더·없는 폴더)는
    stoner 코드를 바꾸지 않으므로 빼고, 실제로 다른 stoner 를 먼저 불러오게 하는 것만 (#176 리뷰 4)."""
    mine = Path(code_identity()["module"]).resolve()
    out = []
    for entry in (p for p in pythonpath.split(os.pathsep) if p.strip()):
        pkg = Path(entry).expanduser() / "stoner"
        if (pkg / "__init__.py").is_file() and pkg.resolve() != mine:
            out.append(entry)
    return out


def _plist_problems(data: dict) -> list[str]:
    out = []
    env = data.get("EnvironmentVariables") or {}
    if other := _other_stoner_paths(str(env.get("PYTHONPATH") or "")):
        out.append(t("listen plist 의 PYTHONPATH 가 설치본이 아닌 코드를 가리킴: {path}", path=os.pathsep.join(other)))
    args = [str(a) for a in data.get("ProgramArguments") or []]
    installed = distribution.command()
    # launchd 는 Program 이 있으면 그것을 실행하고 ProgramArguments[0] 은 argv[0] 일 뿐 (#176 2차 리뷰 ②)
    program = data.get("Program")
    if program is not None:
        if not _same_file(str(program), installed):
            out.append(t("listen plist 의 Program(실행 파일)이 설치본과 다름: {exe} (설치본 {installed})",
                         exe=program, installed=installed))
    elif args and not _same_file(args[0], installed):
        out.append(t("listen plist 의 실행 파일이 설치본과 다름: {exe} (설치본 {installed})", exe=args[0], installed=installed))
    if shape := _args_shape_problem(args[1:]):
        out.append(shape)
    return out


def _args_shape_problem(rest: list[str]) -> str | None:
    """인자 배열이 install-listen 이 쓰는 모양(listen --channel <알려진 채널>)과 다르면 안내 한 줄.
    값은 보이지 않음: 처음 다른 자리, 인자 수, 모르는 옵션 이름(= 뒤 값 뺌)만 (#176 2차 리뷰 ③ — 수동 설치의 토큰 등)."""
    from stoner import channels
    expected = ["listen", "--channel", None]  # None: 알려진 채널 이름
    ok = [w == e if e else w in channels.NAMES for w, e in zip(rest, expected)]
    if len(rest) == len(expected) and all(ok):
        return None
    pos = (ok.index(False) if False in ok else min(len(rest), len(expected))) + 1
    unknown = list(dict.fromkeys(w.split("=", 1)[0] for w in rest if w.startswith("-") and w.split("=", 1)[0] != "--channel"))
    opts = t(", 모르는 옵션 {names}", names=" ".join(unknown)) if unknown else ""
    return t("listen plist 의 명령이 install-listen 이 쓰는 모양과 다름: 인자 {n}개, {pos}번째 인자부터 다름{opts} "
             "(기대: listen --channel {names})", n=len(rest), pos=pos, opts=opts, names="|".join(channels.NAMES))


def _running_problems() -> list[str]:
    try:
        pid = int((store.db_path().parent / "listen.lock").read_text().strip() or 0)
    except (OSError, ValueError):
        return []
    if not store._alive(pid):
        return []
    try:
        record = json.loads(listen_code_path().read_text())
    except (OSError, ValueError):
        record = {}
    if not isinstance(record, dict) or record.get("pid") != pid:
        return [t("실행 중인 listen(pid {pid})이 코드 기록을 남기지 않음 (이 확인 전 코드로 뜸) → 어떤 코드인지 모름", pid=pid)]
    mine = code_identity()
    module = str(record.get("module") or "")
    if module and not _same_file(module, mine["module"]):
        return [t("실행 중인 listen(pid {pid})의 코드: {module} (설치본 {installed})", pid=pid, module=module,
                  installed=mine["module"])]
    version = record.get("version")
    if not version or not mine["version"]:  # 모르면 같다고 보지 않음 (#176 리뷰 5)
        return [t("실행 중인 listen(pid {pid})의 버전을 확인할 수 없음 (listen {version} · 설치본 {installed})",
                  pid=pid, version=version or "?", installed=mine["version"] or "?")]
    if version != mine["version"]:
        return [t("실행 중인 listen(pid {pid})의 버전: {version} (설치본 {installed}) → 다시 시작 필요 (stoner listen --restart)",
                  pid=pid, version=version, installed=mine["version"])]
    return []


def listen_code_problems() -> list[str]:
    """launchd listen 이 설치본과 다른 코드로 도는 근거 (없으면 빈 목록). plist 가 없거나 못 읽으면 판단하지 않음."""
    try:
        data = plistlib.loads(listen_plist_path().read_bytes())
    except Exception:  # 없음·손상: 기존 doctor 판정(있다/없다)만
        return []
    if not isinstance(data, dict):
        return []
    return _plist_problems(data) + _running_problems()


def listen_plist_channel() -> str | None:
    """plist 에 적힌 --channel 값 (안내 문구용). 모르면 None."""
    try:
        args = [str(a) for a in plistlib.loads(listen_plist_path().read_bytes()).get("ProgramArguments") or []]
    except Exception:
        return None
    return args[args.index("--channel") + 1] if "--channel" in args[:-1] else None


def _listen_ctl(*args, launchctl="launchctl", timeout=10):
    return subprocess.run([launchctl, *args], capture_output=True, text=True, timeout=timeout)


def _listen_status(target: str, channel: str, *, launchctl="launchctl", timeout=10) -> tuple[bool, int | None]:
    status = _listen_ctl("print", target, launchctl=launchctl, timeout=timeout)
    if status.returncode:
        if status.returncode == 113 or "Could not find service" in status.stderr:
            return False, None
        raise OSError(status.stderr.strip() or f"launchctl print: {status.returncode}")
    # Both channels use the same label. Check launchd's live arguments, not a possibly stale plist.
    lines = status.stdout.rstrip().splitlines()
    if not lines or lines[0].strip() != target + " = {" or lines[-1].strip() != "}":
        raise ValueError(target)
    start = lines.index("\targuments = {") + 1
    args = [line.strip() for line in lines[start:lines.index("\t}", start)]]
    if args[1:] != ["listen", "--channel", channel]:
        raise ValueError(f"{target}: --channel {channel} expected")
    # Only the job's own pid is indented one tab. Nested jobs can have their own pid.
    pid = re.search(r"(?m)^\tpid = ([1-9][0-9]*)[ \t]*$", status.stdout)
    return True, int(pid[1]) if pid else None


def install_listen(channel: str, dry_run: bool, uninstall: bool, show: bool = True) -> None:
    plist, data = listen_plist(channel)
    domain = f"gui/{os.getuid()}"
    if uninstall:
        subprocess.run(["launchctl", "bootout", f"{domain}/{LISTEN_LABEL}"], capture_output=True)
        plist.unlink(missing_ok=True)
        print(t("제거: {plist}", plist=plist))
        return
    try:
        env = plistlib.loads(plist.read_bytes()).get("EnvironmentVariables")
    except Exception:  # Missing or malformed plist: install with defaults.
        env = None
    if isinstance(env, dict):
        data["EnvironmentVariables"].update({
            key: value for key, value in env.items()
            if (key == "STONER_WATCH" or key.startswith("STONER_WATCH_")) and isinstance(value, str)
        })
    if show:
        print(plistlib.dumps(data).decode())
    if dry_run:
        return
    target = f"{domain}/{LISTEN_LABEL}"
    try:
        limit = time.monotonic() + 2 * LISTEN_READY_SEC
        loaded, old_pid = _listen_status(target, channel)
        plist.parent.mkdir(parents=True, exist_ok=True)
        _private_log(data["StandardOutPath"])
        plist.write_bytes(plistlib.dumps(data))
        if loaded:
            _listen_ctl("bootout", target)
        _start_listen(domain, channel, old_pid, kick=False, limit=limit)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        _listen_failure(channel, exc)
        raise SystemExit(1)
    print(t("설치: {plist} (stoner listen {channel} 상시 실행)", plist=plist, channel=channel))


def _listen_failure(channel, error):
    print(t("listen 등록 또는 새 PID·버전 확인 실패 ({err}). 복구: stoner install-listen --channel {channel}",
            err=error, channel=channel), file=sys.stderr)


def _start_listen(domain: str, channel: str, old_pid: int | None, *, kick: bool,
                  expected: dict | None = None, launchctl="launchctl", limit: float) -> None:
    """A timed-out bootstrap may already have registered the job. Only retry a confirmed absence."""
    target = f"{domain}/{LISTEN_LABEL}"
    if expected is None:
        expected = code_identity()
    bootstrap = ("bootstrap", domain, str(listen_plist_path()))
    command = ("kickstart", "-k", target) if kick else bootstrap
    registered_at = None
    error = target
    retries = BOOTSTRAP_RETRIES
    deadline = min(limit, time.monotonic() + LISTEN_READY_SEC)
    saw_new_pid = False
    pid = None
    while (remaining := deadline - time.monotonic()) > 0:
        if command:
            before = time.time()
            try:
                result = _listen_ctl(*command, launchctl=launchctl, timeout=min(10, remaining))
                if command == bootstrap and result.returncode not in (0, BOOTSTRAP_EIO):
                    retries = 0  # Only EIO or an uncertain timeout warrants retrying a failed bootstrap.
                # A retry can race the first registration. Keep the earliest possible start.
                if result.returncode == 0 and registered_at is None:
                    registered_at = before
                error = result.stderr.strip() or target
            except subprocess.TimeoutExpired as exc:
                if registered_at is None:
                    registered_at = before
                error = str(exc)
            command = None
        time.sleep(min(BOOTSTRAP_RETRY_SEC, max(0, deadline - time.monotonic())))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            loaded, pid = _listen_status(target, channel, launchctl=launchctl, timeout=min(10, remaining))
        except (OSError, subprocess.TimeoutExpired) as exc:
            # Unknown status: poll again without submitting another registration.
            error = str(exc)
            continue
        if not loaded and not saw_new_pid:
            if not retries:
                break
            retries -= 1
            command = bootstrap
            continue
        if not pid or pid == old_pid:
            continue
        if not saw_new_pid:
            saw_new_pid = True
            deadline = min(limit, time.monotonic() + LISTEN_READY_SEC)
        if registered_at is None:
            continue
        started = proc.start_id(pid)  # macOS p_starttime, in Unix seconds
        if not started or not registered_at <= float(started) <= time.time():
            continue
        try:
            record = json.loads(listen_code_path().read_text())
        except (OSError, ValueError):
            continue  # The listener writes its identity after acquiring the lock.
        if (isinstance(record, dict) and record.get("pid") == pid and expected["version"]
                and record.get("version") == expected["version"] and record.get("module") == expected["module"]
                and isinstance(record.get("started"), (int, float)) and registered_at <= record["started"] <= time.time()):
            return
    if pid and pid != old_pid:
        raise OSError(t("listen 실행 중 (PID {pid}), 새 설치본인지 확인 못 함", pid=pid))
    raise OSError(t("새 listen 이 시작되지 않음 ({err})", err=error))


def restart_listen() -> bool:
    """Restart the registered channel or restore its missing job, then verify the new listener."""
    from stoner import channels

    channel = listen_plist_channel()
    if channel not in channels.NAMES:
        print(t("stoner listen 상시 실행이 등록돼 있지 않음 → stoner install-listen 또는 stoner channel setup"))
        return False
    domain = f"gui/{os.getuid()}"
    try:
        limit = time.monotonic() + 2 * LISTEN_READY_SEC
        loaded, old_pid = _listen_status(f"{domain}/{LISTEN_LABEL}", channel)
        _start_listen(domain, channel, old_pid, kick=loaded, limit=limit)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        _listen_failure(channel, exc)
        return False
    print(t("stoner listen 다시 시작함 (launchd)") if loaded else t("stoner listen 이 내려가 있어 다시 등록함 (launchd)"))
    return True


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
    r = bootstrap_agent(domain, WATCHDOG_LABEL, plist)
    print(t("설치: {plist} ({n}초마다 디스패처 감시, 채널 {channel})", plist=plist, n=WATCHDOG_INTERVAL, channel=channel)
          if r.returncode == 0 else t("등록 실패: {err}", err=r.stderr.strip()))


HERDR_LABEL = "dev.stoner.herdr"


def herdr_plist_path() -> Path:
    return LAUNCH_AGENTS / f"{HERDR_LABEL}.plist"


def herdr_plist() -> tuple[Path, dict]:
    """herdr 서버 상시 실행. herdr 에는 스스로 다시 켜지는 기능이 없음 (0.9.5). 죽으면 launchd 가 다시 띄우고, 탭과 저장된 대화는 herdr 가
    되살림. 사용자가 켠 서버가 이미 있으면 `herdr server` 는 오류로 바로 끝남 → 30초마다 다시 해 보다가 그 서버가 꺼지면 이어받음.
    탭의 에이전트가 이 서버의 환경·자원 한도를 물려받음 → 지금 셸의 환경은 넣지 않고 Interactive 로 둠. 기록은 herdr 가 자기 로그에 남김."""
    exe = shutil.which("herdr")
    if not exe:
        raise OSError(t("herdr 실행 파일을 찾을 수 없음"))
    dirs = schedule_plist(0)["EnvironmentVariables"]["PATH"].split(":")
    if (folder := str(Path(exe).parent)) not in dirs:
        dirs.insert(0, folder)
    return herdr_plist_path(), {
        "Label": HERDR_LABEL,
        "ProgramArguments": [exe, "server"],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ProcessType": "Interactive",
        "ThrottleInterval": 30,
        "WorkingDirectory": str(Path.home()),
        "EnvironmentVariables": {"PATH": ":".join(dirs), "LANG": os.environ.get("LANG") or "en_US.UTF-8"},
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": "/dev/null",
    }


def _job_pid(target: str) -> tuple[bool, int | str | None]:
    """launchd 항목 → (등록됨, 도는 pid). 도는데 pid 를 못 읽거나 도는지 알 수 없으면 '?' (도는 것으로 다룸), 안 돌면 None."""
    r = subprocess.run(["launchctl", "print", target], capture_output=True, text=True)
    pid = re.search(r"(?m)^\tpid = ([1-9][0-9]*)[ \t]*$", r.stdout or "")
    if r.returncode:
        return False, None
    state = re.search(r"(?m)^\tstate = (.+?)[ \t]*$", r.stdout or "")
    return True, int(pid[1]) if pid else None if state and state[1] != "running" else "?"


def install_herdr(dry_run: bool, uninstall: bool, force: bool = False) -> bool:
    """launchd 항목을 내리면 그 서버와 모든 탭의 에이전트가 함께 꺼짐 → 도는 서버는 force 일 때만 내림. 돌려줌: 성공 여부."""
    target = f"gui/{os.getuid()}/{HERDR_LABEL}"
    if uninstall:
        plist = herdr_plist_path()
        loaded, pid = _job_pid(target)
        if pid and not force:
            print(t("launchd 가 띄운 herdr 서버(PID {pid})가 도는 중 → 지금 해제하면 모든 탭의 에이전트가 함께 꺼짐. "
                    "그래도 하려면 --force", pid=pid), file=sys.stderr)
            return False
        if dry_run:
            print(t("제거: {plist}", plist=plist))
            return True
        if loaded:
            subprocess.run(["launchctl", "bootout", target], capture_output=True)
        plist.unlink(missing_ok=True)
        print(t("제거: {plist}", plist=plist))
        return True
    try:
        plist, data = herdr_plist()
    except OSError as e:
        print(t("등록 실패: {err}", err=e), file=sys.stderr)
        return False
    print(plistlib.dumps(data).decode())
    if dry_run:
        return True
    plist.parent.mkdir(parents=True, exist_ok=True)
    loaded, pid = _job_pid(target)
    previous = plist.read_bytes() if plist.exists() else None
    plist.write_bytes(plistlib.dumps(data))
    if pid and not force:
        print(t("설치: {plist} — 도는 서버(PID {pid})는 그대로 둠. 바뀐 내용은 다음 로그인부터 (지금 바꾸려면 --force, 모든 탭이 꺼짐)",
                plist=plist, pid=pid))
        return True
    if loaded:
        subprocess.run(["launchctl", "bootout", target], capture_output=True)
    r = bootstrap_agent(target.rsplit("/", 1)[0], HERDR_LABEL, plist)
    if r.returncode:
        if previous is None:
            plist.unlink(missing_ok=True)
        else:
            plist.write_bytes(previous)
        print(t("등록 실패: {err}", err=(r.stderr or "").strip()), file=sys.stderr)
        return False
    print(t("설치: {plist} (herdr 서버 상시 실행)", plist=plist))
    print(t("이미 켜 둔 herdr 서버가 있으면 그대로 두고, 그 서버가 꺼지면 30초 안에 이어받음"))
    return True


REMINDERS_LABEL = "dev.stoner.reminders"
REMINDERS_INTERVAL = 300


def reminders_plist(interval_sec: int = REMINDERS_INTERVAL) -> tuple[Path, dict]:
    """사용자 메모 → 미리알림 한 회차(reminders.py)를 interval 초마다. sync·listen 과 따로 → 미리알림 앱이 느리거나
    권한 창이 떠도 그쪽이 멈추지 않음. 메모를 바꿀 때 바로 도는 회차가 실패해도 여기서 다시 함."""
    base = schedule_plist(0)
    log = str(store.data_dir() / "reminders.log")
    data = {
        "Label": REMINDERS_LABEL,
        "ProgramArguments": [base["ProgramArguments"][0], "reminders", "sync", "--quiet"],
        "StartInterval": interval_sec,
        "RunAtLoad": True,
        "EnvironmentVariables": base["EnvironmentVariables"],
        "StandardOutPath": log,
        "StandardErrorPath": log,
        "Umask": base["Umask"],
    }
    return LAUNCH_AGENTS / f"{REMINDERS_LABEL}.plist", data


def install_reminders(interval_sec: int, dry_run: bool, uninstall: bool, purge: bool = False) -> bool:
    """켜기: launchd 등록이 **성공한 뒤에만** reminders_enabled=1 (메모를 바꿀 때 바로 반영도 이 설정으로 켜짐).
    등록에 실패하면 이전 plist 를 되돌려 다시 등록하고 설정은 그대로 둠 (처음 설치면 꺼진 채). 돌려줌: 성공 여부.
    끄기: launchd 해제 + 설정 끔. 목록·연결은 그대로 (purge 면 연결된 미리알림 항목만 지우고, 지우지 못한 것은 연결을 남김)."""
    from stoner import reminders
    plist, data = reminders_plist(interval_sec)
    domain = f"gui/{os.getuid()}"
    if uninstall:
        if dry_run:
            print(t("제거: {plist}", plist=plist))
            return True
        subprocess.run(["launchctl", "bootout", f"{domain}/{REMINDERS_LABEL}"], capture_output=True)
        plist.unlink(missing_ok=True)
        conn = store.connect()
        with conn:
            store.set_setting(conn, reminders.ENABLED, "0")
        ok = True
        if purge:
            from stoner import reminders_osa
            try:
                removed, failed = reminders.purge(conn, reminders_osa.OsaAdapter())
                print(t("미리알림 정리 {n}건 · 실패 {f}건 (실패한 것은 연결을 남김 → 다시 --uninstall --purge)",
                        n=removed, f=failed))
                ok = failed == 0
            except reminders.ReminderError as e:
                ok = False
                print(t("미리알림 연동 실패: {code}", code=e.args[0] if e.args else "error"))
        print(t("제거: {plist}", plist=plist))
        return ok
    print(plistlib.dumps(data).decode())
    if dry_run:
        return True
    plist.parent.mkdir(parents=True, exist_ok=True)
    _private_log(data["StandardOutPath"])
    previous = plist.read_bytes() if plist.exists() else None
    subprocess.run(["launchctl", "bootout", f"{domain}/{REMINDERS_LABEL}"], capture_output=True)  # 재설치 대비
    plist.write_bytes(plistlib.dumps(data))
    r = subprocess.run(["launchctl", "bootstrap", domain, str(plist)], capture_output=True, text=True)
    if r.returncode != 0:
        print(t("등록 실패: {err}", err=r.stderr.strip()))
        if previous is None:
            plist.unlink(missing_ok=True)
        else:  # 재설치 실패: 이전 등록으로 되돌림 (설정·5분 회차는 전과 같게)
            plist.write_bytes(previous)
            back = subprocess.run(["launchctl", "bootstrap", domain, str(plist)], capture_output=True, text=True)
            if back.returncode != 0:  # 원복도 실패: 5분 회차가 없으니 즉시 반영도 끔 (켠 채로 두지 않음)
                conn = store.connect()
                with conn:
                    store.set_setting(conn, reminders.ENABLED, "0")
                print(t("이전 등록 복구도 실패: {err} — 미리알림 연동을 껐음. 다시 켜려면 stoner install-reminders",
                        err=(back.stderr or "").strip()))
        return False
    conn = store.connect()
    with conn:
        store.set_setting(conn, reminders.ENABLED, "1")
    print(t("설치: {plist} ({n}초마다 사용자 메모 → 미리알림)", plist=plist, n=interval_sec))
    print(t("대상: 미리알림 앱의 기본 계정 안의 목록 '{name}'. 로컬에만 두려면 미리알림 설정에서 기본 계정을 '나의 Mac에' 로",
            name=reminders.list_name(conn)))
    print(t("처음 한 번 '미리알림' 제어 확인 창이 뜨면 허용 (거부했으면 시스템 설정 → 개인정보 보호 및 보안 → 자동화)"))
    return True


def skill_needs_relink(target: Path) -> bool:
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


def skill_linked(target: Path) -> bool:
    if not target.is_symlink():
        return False
    if distribution.brew_prefix():
        # Keep the opt path in the symlink so it survives cleanup of an older keg.
        return target.parent / target.readlink() == SKILL_SRC
    return target.resolve() == SKILL_SRC


def install_skill(dry_run: bool, *, confirm_codex: bool = False) -> None:
    for target in SKILL_TARGETS:
        agent_dir = target.parent.parent
        if not agent_dir.exists():
            print(t("{path} 없음 → 건너뜀", path=agent_dir))
            continue
        if skill_linked(target):
            print(t("{target} 이미 연결됨", target=target))
            continue
        relink = skill_needs_relink(target)
        if relink:
            print(t("{target} 이 예전 소스({old})를 가리킴 → 지금 소스로 바꿈", target=target, old=os.readlink(target)))
        elif target.exists() or target.is_symlink():
            print(t("{target} 에 다른 파일 있음 → 건너뜀 (직접 확인 필요)", target=target))
            continue
        else:
            print(f"{target} → {SKILL_SRC}")
        if dry_run or (confirm_codex and agent_dir.name == ".codex" and not _ask(t("이 Codex 스킬 연결을 적용할까?"))):
            continue
        if relink:
            target.unlink()
        target.parent.mkdir(exist_ok=True)
        target.symlink_to(SKILL_SRC)


# 읽기·파일 생성만 하는 도구
READONLY_TOOLS = ("status", "who", "inbox", "report", "memos")
# Codex 에서 승인 없이 쓰는 도구: 읽기 도구 + 작업 세션이 handoff 를 받고 회신하는 send·ack.
# MCP 서버는 Codex sandbox 밖에서 돌아서, 작업 세션 안내문(WORK_PROMPT_CODEX)이 CLI 대신 이 도구를 쓰면
# ~/.stoner 를 Codex 쓰기 허용 폴더에서 빼도 확인 창이 늘지 않음 (지금도 쓰기 허용이면 CLI 로 같은 일을 승인 없이 함)
CODEX_TOOLS = (*READONLY_TOOLS, "send", "ack")


def _add_codex_tool_approvals(text: str, tools: tuple[str, ...]) -> tuple[str, list[str]]:
    added = []
    for name in tools:
        expected = codex_config.parse(text)
        server = _codex_server(expected)
        had_tools = "tools" in server
        entries = server.setdefault("tools", {})
        if not isinstance(entries, dict):
            raise ValueError("mcp_servers.stoner.tools")
        if name in entries:
            continue
        entries[name] = {"approval_mode": "approve"}
        block = text + f'\n[mcp_servers.stoner.tools.{name}]\napproval_mode = "approve"\n'
        if codex_config.matches(block, expected):
            text = block
        else:
            entry = f'{name} = {{ approval_mode = "approve" }}'
            text = codex_config.add_member(text, entry if had_tools else f"tools = {{ {entry} }}", expected)
        added.append(name)
    return text, added


def codex_auto_approve(tools: tuple[str, ...], dry_run: bool, approve: bool | None = True) -> list[str]:
    path = codex_config.config_path()
    added = []

    def propose(text):
        if _codex_server(codex_config.parse(text)) is None:
            return None
        updated, names = _add_codex_tool_approvals(text, tools)
        added.extend(names)
        return updated

    def confirm(before, after, preview_only):
        if preview_only:
            return False
        if approve is not None:
            return approve
        import sys
        if not sys.stdin.isatty():  # 물을 수 없음 → 기본값(아니오)인데, 조용히 넘기면 빠진 도구가 왜 안 들어갔는지 모름
            print(t("codex: 승인 없이 쓰는 도구 {tools} 가 빠져 있음 — 터미널이 아니라 묻지 않고 건너뜀. "
                    "추가하려면 stoner install-mcp --codex-approve", tools=", ".join(added)))
            return False
        return _ask(t("Codex 에서 stoner 도구({tools})를 승인 없이 쓰게 할까? (작업 세션이 handoff 를 받고 회신하는 send·ack 포함)",
                      tools=", ".join(added)))

    changed = codex_config.edit(path, propose, confirm, dry_run=dry_run)
    return added if changed or dry_run else []


def _ask(question: str, default: bool = False) -> bool:
    import sys
    if not sys.stdin.isatty():  # 에이전트·스크립트가 돌릴 때는 묻지 않고 아니오 (동의는 명시 옵션으로)
        return False
    answer = input(f"{question} {'[Y/n]' if default else '[y/N]'} ").strip().lower()
    return answer in ("y", "yes") or (default and not answer)


def mcp_command() -> list[str]:
    """MCP 서버 실행 명령. Rust stoner-mcp 가 지금 소스로 빌드돼 있으면 그것(대기 메모리가 적음), 아니면 Python stoner mcp.
    Rust 쪽은 Homebrew 또는 ~/.stoner 실행 환경에서 돌 때만: 개발용 환경의 바이너리는 등록하지 않음."""
    from stoner import lifecycle, scanner
    if (distribution.brew_prefix() or lifecycle.in_home_venv()) and scanner.native_ready():
        return [str(scanner.installed_path(scanner.NATIVE, "stoner-mcp"))]
    return [distribution.command(), "mcp"]


def _claude_registered(out: str) -> str:
    """`claude mcp get stoner` 출력의 Command·Args 를 한 줄로."""
    fields = {k.strip(): v.strip() for k, _, v in (line.partition(":") for line in out.splitlines()) if v}
    return " ".join(x for x in (fields.get("Command", ""), fields.get("Args", "")) if x)


def _codex_server(config: dict) -> dict | None:
    servers = config.get("mcp_servers", {})
    if not isinstance(servers, dict):
        raise ValueError("mcp_servers")
    server = servers.get("stoner")
    if server is not None and not isinstance(server, dict):
        raise ValueError("mcp_servers.stoner")
    return server


def _toml_literal(value: str | list[str]) -> str:
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _replace_mcp_value(text: str, key: str, value: str | list[str]) -> str:
    expected = codex_config.parse(text)
    server = _codex_server(expected)
    if key in server and server[key] == value:
        return text
    old = server.get(key)
    server[key] = value
    literal = _toml_literal(value)
    if old is None:
        return codex_config.add_key(text, f"mcp_servers.stoner.{key}", literal, expected)

    # Locate the existing literal (including multiline TOML arrays/strings) and
    # accept the replacement only if it makes the intended parsed change.
    pattern = rf"""(?<![\w-])(?:{key}|"{key}"|'{key}')[ \t]*=[ \t]*"""
    for match in re.finditer(pattern, text):
        at = match.end()
        closer = {"[": "]", "'": "'", '"': '"'}.get(text[at:at + 1])
        if closer is None:
            continue
        for end in re.finditer(re.escape(closer), text[at + 1:]):
            stop = at + 1 + end.end()
            if codex_config.matches("value = " + text[at:stop], {"value": old}):
                revised = text[:at] + literal + text[stop:]
                if codex_config.matches(revised, expected):
                    return revised
    raise ValueError(f"mcp_servers.stoner.{key}")


def set_codex_mcp(text: str, cmd: list[str], *, only_update: bool = False,
                  tool_defaults: tuple[str, ...] = ()) -> str | None:
    """Set the stoner MCP command in TOML while preserving unrelated settings."""
    expected = codex_config.parse(text)
    server = _codex_server(expected)
    if server is not None:
        if "url" in server:
            raise ValueError("mcp_servers.stoner.url")
        return _replace_mcp_value(_replace_mcp_value(text, "command", cmd[0]), "args", cmd[1:])
    if only_update:
        return None

    command = _toml_literal(cmd[0])
    args = _toml_literal(cmd[1:])
    expected.setdefault("mcp_servers", {})["stoner"] = {"command": cmd[0], "args": cmd[1:]}
    block = text + f"\n[mcp_servers.stoner]\ncommand = {command}\nargs = {args}\n"
    if not codex_config.matches(block, expected):
        block = codex_config.add_member(text, f"stoner = {{ command = {command}, args = {args} }}", expected)
    return _add_codex_tool_approvals(block, tool_defaults)[0]


def install_mcp(dry_run: bool, codex_approve: bool | None = None, only_update: bool = False,
                *, confirm_codex: bool = False, default_codex_tools: bool = False) -> None:
    """Claude(user scope)·Codex 에 stoner MCP 서버 등록. 이미 있으면 명령만 지금 모양(mcp_command)으로 맞춤.
    codex_approve: Codex 에서 읽기 전용 도구를 승인 없이 쓰게 할지. None 이면 터미널에서 물음.
    only_update: 등록돼 있는 것만 맞추고 새로 등록하지 않음 (Rust 바이너리를 새로 빌드·삭제한 뒤).
    confirm_codex: setup 에서 Codex TOML 의 MCP 등록 변경에 별도 동의를 받음.
    default_codex_tools: 새 Codex 서버 등록에만 일상 도구 승인을 포함."""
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
    path = codex_config.config_path()
    if (confirm_codex or not path.exists()) and not shutil.which("codex"):
        return

    tool_defaults = shared.ROUTINE_MCP_TOOLS if default_codex_tools else ()

    def confirm(before, after, preview_only):
        print(t("Codex MCP 등록 변경 ({path}): {command}", path=path, command=want))
        if tool_defaults and _codex_server(codex_config.parse(before or "")) is None:
            print(t("Codex MCP 일상 도구 기본 승인: {tools}", tools=", ".join(tool_defaults)))
        return not preview_only and (not confirm_codex or _ask(t("이 Codex MCP 등록을 적용할까?")))

    codex_config.edit(path, lambda text: set_codex_mcp(text, cmd, only_update=only_update,
                                                      tool_defaults=tool_defaults), confirm, dry_run=dry_run)
    if not only_update and codex_approve is not False:
        added = codex_auto_approve(CODEX_TOOLS, dry_run, codex_approve)
        if added:
            print(t("codex: 승인 없이 쓰는 도구 추가 → {tools}", tools=", ".join(added)))


def strip_codex_mcp(text: str) -> str | None:
    """Remove only the stoner server and its options, including inline entries."""
    expected = codex_config.parse(text)
    if _codex_server(expected) is None:
        return None
    servers = expected["mcp_servers"]
    old = servers.pop("stoner")
    without_parent = {key: value for key, value in expected.items() if key != "mcp_servers"}
    out, skip = [], False
    for line in text.splitlines(keepends=True):
        head = line.strip()
        if head.startswith("["):
            name = head.strip("[]").strip()
            skip = name == "mcp_servers.stoner" or name.startswith("mcp_servers.stoner.")
        if not skip:
            out.append(line)
    revised = "".join(out)
    if codex_config.matches(revised, expected) or (not servers and codex_config.matches(revised, without_parent)):
        return revised

    for match in re.finditer(r"""([,{])[ \t]*(?:stoner|"stoner"|'stoner')[ \t]*=[ \t]*(?=\{)""", text):
        start = match.end()
        for end in re.finditer(r"\}", text[start:]):
            stop = start + end.end()
            if not codex_config.matches("value = " + text[start:stop], {"value": old}):
                continue
            following = re.match(r"[ \t]*,", text[stop:])
            if following:
                revised = text[:match.start() + 1] + text[stop + following.end():]
            else:
                keep = match.start() + 1 if match.group(1) == "{" else match.start()
                revised = text[:keep] + text[stop:]
            if codex_config.matches(revised, expected):
                return revised
    raise ValueError("mcp_servers.stoner")


def uninstall_mcp(dry_run: bool) -> None:
    if shutil.which("claude") and subprocess.run(["claude", "mcp", "get", "stoner"], capture_output=True).returncode == 0:
        print(t("claude: MCP 서버 제거"))
        if not dry_run:
            subprocess.run(["claude", "mcp", "remove", "--scope", "user", "stoner"], capture_output=True)
    path = codex_config.config_path()

    def confirm(before, after, preview_only):
        print(t("codex: {path} 에서 stoner MCP 설정 제거", path=path))
        return not preview_only

    codex_config.edit(path, strip_codex_mcp, confirm, dry_run=dry_run)


def uninstall_skill(dry_run: bool) -> None:
    for target in SKILL_TARGETS:
        # 소스 위치를 옮겼으면 링크 대상이 지금 SKILL_SRC 와 다를 수 있어서 링크 모양(…/skills/stoner)으로 판정
        if target.is_symlink() and Path(os.readlink(target)).parts[-2:] == ("skills", "stoner"):
            print(t("스킬 링크 제거: {target}", target=target))
            if not dry_run:
                target.unlink()


def uninstall_schedules(dry_run: bool) -> None:
    """주기 sync·자동 report·디스패처 감시·미리알림 연동·herdr 서버 launchd 등록 중 있는 것만 해제."""
    if (herdr := herdr_plist_path()).exists():
        target = f"gui/{os.getuid()}/{HERDR_LABEL}"
        loaded, pid = _job_pid(target)
        print(t("제거: {plist}", plist=herdr) + (t(" (도는 herdr 서버는 탭이 꺼지지 않게 로그아웃할 때까지 둠)") if pid else ""))
        if not dry_run:
            if loaded and not pid:  # 도는 서버가 없음: 두면 launchd 가 30초마다 계속 켜려 함
                subprocess.run(["launchctl", "bootout", target], capture_output=True)
            herdr.unlink()
    for plist in [PLIST, LAUNCH_AGENTS / f"{WATCHDOG_LABEL}.plist", LAUNCH_AGENTS / f"{REMINDERS_LABEL}.plist"] + \
            [LAUNCH_AGENTS / f"dev.stoner.report.{kind}.plist" for kind in ("daily", "weekly")]:
        if not plist.exists():
            continue
        print(t("제거: {plist}", plist=plist))
        if not dry_run:
            subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{plist.stem}"], capture_output=True)
            plist.unlink()
