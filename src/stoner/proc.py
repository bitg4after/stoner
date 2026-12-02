import re
import shlex
import subprocess

from stoner import timing

_TIMED_TOOLS = {"ps", "lsof", "cmux", "herdr", "orca"}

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
