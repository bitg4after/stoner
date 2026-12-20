import re
import shlex
import subprocess

from stoner import timing

_TIMED_TOOLS = {"ps", "lsof", "cmux", "herdr", "orca", "stoner-procs"}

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


def start_id(pid: int) -> str | None:
    """프로세스 시작 시각을 나타내는 문자열 (pid 재사용 구분용, 같은 프로세스면 늘 같은 값). 새 프로세스를 띄우거나
    디스크를 읽지 않음 — 쓰기 트랜잭션 안에서도 부를 수 있음: Linux 는 /proc/<pid>/stat 의 starttime(부팅 뒤 틱),
    macOS 는 sysctl(KERN_PROC_PID) 의 p_starttime. 프로세스가 없거나, 끝났는데 회수 전(좀비)이거나, 읽을 수 없으면 None."""
    found = _probe(pid)
    return None if found is None or found[1] else found[0]


def zombie(pid: int) -> bool:
    """끝났는데 부모가 아직 회수하지 않은 프로세스(상태 Z·X)인지. kill(pid, 0) 은 이런 pid 도 성공함. 모르면 False."""
    found = _probe(pid)
    return bool(found and found[1])


def _probe(pid: int) -> tuple[str | None, bool] | None:
    """(시작 시각, 좀비 여부). 프로세스가 없거나 읽을 수 없으면 None."""
    import os
    import sys
    if pid <= 0:
        return None
    stat = f"/proc/{pid}/stat"
    if os.path.exists(stat):
        try:
            with open(stat, encoding="utf-8", errors="replace") as f:
                rest = f.read().rpartition(")")[2].split()
            # 3번째 필드 state, 22번째 필드 starttime (명령 이름 뒤 3번째 필드부터 셈)
            return rest[19], rest[0] in ("Z", "X", "x")
        except (OSError, IndexError):
            return None
    if sys.platform != "darwin":
        return None
    return _darwin_probe(pid)


_LIBC = None
_SZOMB = 5  # sys/proc.h


def _darwin_probe(pid: int) -> tuple[str | None, bool] | None:
    import ctypes
    import ctypes.util
    import struct
    global _LIBC
    try:
        if _LIBC is None:
            _LIBC = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        mib = (ctypes.c_int * 4)(1, 14, 1, pid)  # CTL_KERN, KERN_PROC, KERN_PROC_PID
        buf = ctypes.create_string_buffer(1024)  # struct kinfo_proc (648 bytes)
        size = ctypes.c_size_t(len(buf))
        if _LIBC.sysctl(mib, 4, buf, ctypes.byref(size), None, ctypes.c_size_t(0)) != 0 or size.value < 40:
            return None  # 없는 pid 는 크기 0 으로 성공함
        # kinfo_proc.kp_proc(extern_proc): 맨 앞 union 의 p_starttime (struct timeval: 64비트 초 + 32비트 마이크로초),
        # 두 포인터(p_vmspace·p_sigacts)와 p_flag 뒤 36바이트 자리의 p_stat (SZOMB 이면 좀비)
        sec, usec = struct.unpack_from("qi", buf.raw, 0)
        stat = buf.raw[36]
    except (OSError, AttributeError, struct.error):
        return None
    return (f"{sec}.{usec:06d}" if sec > 0 else None), stat == _SZOMB


# 셸 문법(파이프·연결·리다이렉트·치환·글롭 등)이 없는 명령 틀은 셸 없이 실행함
SHELL_SYNTAX = re.compile(r"[|&;<>()$`*?~#\n\\]")


def command_args(template: str, command: str) -> tuple[str | list[str], bool]:
    """설정한 명령 틀(template)과 치환을 끝낸 명령(command) → (Popen 인자, shell). 치환값은 shlex.quote 로 들어 있어서
    틀에 셸 문법이 없으면 shlex.split 이 셸과 같은 인자를 만듦."""
    if SHELL_SYNTAX.search(template):
        return command, True
    return shlex.split(command), False


def run(args: list[str], timeout: int = 60, env: dict[str, str] | None = None, check: bool = True,
        *, errors: list[str] | None = None) -> str | None:
    """명령 실패·타임아웃 시 None 반환. 수집은 best-effort 라 예외를 올리지 않음.
    check=False 면 종료 코드가 0 이 아니어도 출력을 돌려줌 (ps·lsof 는 대상 pid 중 하나만 없어도 1 로 끝남)."""
    tool = args[0].rsplit("/", 1)[-1] if args else ""
    with timing.measure(f"proc_{tool}" if tool in _TIMED_TOOLS else "proc_other"):
        try:
            result = subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=env)
        except (OSError, subprocess.TimeoutExpired) as exc:
            if errors is not None:
                errors.append(str(exc))
            return None
    if check and result.returncode != 0:
        if errors is not None:
            errors.append(result.stderr.strip() or f"exit {result.returncode}")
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
