import re
import shlex
import subprocess

from stoner import timing

_TIMED_TOOLS = {"ps", "lsof", "cmux", "herdr", "orca"}

# 프로세스 계보(부모 pid)는 권한 근거라서 호출자의 PATH·환경을 따르지 않음: Linux 는 /proc, 그 밖에는 시스템 ps 절대 경로
TRUSTED_PS = "/bin/ps"
_SYSTEM_ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}


def parent_of(pid: int) -> tuple[int, str] | None:
    """(부모 pid, 명령 이름) — 운영체제에서 직접: /proc/<pid>/stat 이 있으면 그것, 없으면 TRUSTED_PS 를 최소 환경으로.
    못 읽으면 None (권한 판단에서는 '확인 불가')."""
    import os
    stat = f"/proc/{pid}/stat"
    if os.path.exists(stat):
        try:
            with open(stat, encoding="utf-8", errors="replace") as f:
                raw = f.read()
            head, _, rest = raw.rpartition(")")  # 명령 이름에 공백·괄호가 있을 수 있음: 마지막 ')' 뒤가 상태·부모 pid
            return int(rest.split()[1]), head.partition("(")[2]
        except (OSError, ValueError, IndexError):
            return None
    if not os.path.exists(TRUSTED_PS):
        return None
    out = run([TRUSTED_PS, "-o", "ppid=,comm=", "-p", str(pid)], timeout=3, env=_SYSTEM_ENV)
    ppid, _, comm = (out or "").strip().partition(" ")
    try:
        return int(ppid), comm.strip()
    except ValueError:
        return None

# 셸 문법(파이프·연결·리다이렉트·치환·글롭 등)이 없는 명령 틀은 셸 없이 실행함
SHELL_SYNTAX = re.compile(r"[|&;<>()$`*?~#\n\\]")


def command_args(template: str, command: str) -> tuple[str | list[str], bool]:
    """설정한 명령 틀(template)과 치환을 끝낸 명령(command) → (Popen 인자, shell). 치환값은 shlex.quote 로 들어 있어서
    틀에 셸 문법이 없으면 shlex.split 이 셸과 같은 인자를 만듦."""
    if SHELL_SYNTAX.search(template):
        return command, True
    return shlex.split(command), False


def run(args: list[str], timeout: int = 60, env: dict[str, str] | None = None, check: bool = True) -> str | None:
    """명령 실패·타임아웃 시 None 반환. 수집은 best-effort 라 예외를 올리지 않음.
    check=False 면 종료 코드가 0 이 아니어도 출력을 돌려줌 (ps·lsof 는 대상 pid 중 하나만 없어도 1 로 끝남)."""
    tool = args[0].rsplit("/", 1)[-1] if args else ""
    with timing.measure(f"proc_{tool}" if tool in _TIMED_TOOLS else "proc_other"):
        try:
            result = subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=env)
        except (OSError, subprocess.TimeoutExpired):
            return None
    if check and result.returncode != 0:
        return None
    return result.stdout


def run_outcome(args: list[str], timeout: int = 60, env: dict[str, str] | None = None) -> str:
    """보낸 명령의 결과를 구분 (L4 계약 경로): ok(0 으로 끝남) · not_run(시작 못 함 — 실행 파일 없음 등, 효과 없음 확인) ·
    unknown(시작은 됐지만 실패·타임아웃·신호로 끝남 — 받는 쪽이 이미 접수했을 수 있음)."""
    tool = args[0].rsplit("/", 1)[-1] if args else ""
    with timing.measure(f"proc_{tool}" if tool in _TIMED_TOOLS else "proc_other"):
        try:
            result = subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=env)
        except subprocess.TimeoutExpired:
            return "unknown"
        except OSError:
            return "not_run"
    return "ok" if result.returncode == 0 else "unknown"
