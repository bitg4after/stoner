"""macOS 키체인 (security 명령). 채널 토큰 보관용."""
import re
import subprocess

from stoner.proc import run

_SAFE = re.compile(r"[A-Za-z0-9._:-]+")


def get(service: str) -> str | None:
    out = run(["security", "find-generic-password", "-s", service, "-w"], timeout=5)
    return out.strip() if out and out.strip() else None


def exists(service: str) -> bool:
    return run(["security", "find-generic-password", "-s", service], timeout=5) is not None


def put(service: str, account: str, value: str) -> bool:
    """값을 명령 인자 대신 `security -i` 의 표준 입력으로 넘김 (인자는 ps 로 다른 프로세스에 보임).
    표준 입력 한 줄에 그대로 들어가므로 토큰 모양 문자만 받음."""
    if not all(_SAFE.fullmatch(x) for x in (service, account, value)):
        raise ValueError("keychain: unexpected characters")
    try:
        r = subprocess.run(["security", "-i"], input=f"add-generic-password -U -s {service} -a {account} -w {value}\n",
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    # 실패 문구에 입력 줄(토큰)이 섞일 수 있어 결과 코드·오류 유무만 봄
    return r.returncode == 0 and "error" not in (r.stderr or "").lower()


def delete(service: str) -> bool:
    return run(["security", "delete-generic-password", "-s", service], timeout=5) is not None
