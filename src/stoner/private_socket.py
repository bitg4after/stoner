"""같은 계정만 접속하는 유닉스 소켓 bind (파일 권한 0600).

os.umask 는 프로세스 전체 값이라 listen 의 여러 스레드가 동시에 바꾸고 되돌리면 서로의 값을 덮어
0o177 로 굳을 수 있음 (그 뒤 mkdir(mode=0o700) 이 0o600 폴더를 만듦). 그래서 umask 는 건드리지 않고,
사용자 전용(0700) 임시 폴더 안에서 bind → 0600 으로 바꾼 뒤 제자리로 옮김.
"""
from __future__ import annotations

import os
import socket
import tempfile
from pathlib import Path


def bind(srv: socket.socket, path: Path) -> None:
    """srv 를 path 에 bind 하고 소켓 파일을 0600 으로 둠. 다른 계정이 접속할 수 있는 틈이 없음."""
    staging = Path(tempfile.mkdtemp(prefix=".s", dir=path.parent))
    staged = staging / "s"
    try:
        os.chmod(staging, 0o700)  # mkdtemp 도 umask 를 따르므로 확정
        srv.bind(str(staged))
        os.chmod(staged, 0o600)
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)
        try:
            staging.rmdir()
        except OSError:
            pass
