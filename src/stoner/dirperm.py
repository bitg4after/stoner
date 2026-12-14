"""umask 가 0o177 로 굳어 있던 동안 mkdir(mode=0o700) 으로 만든 폴더 고치기.

0.2.7 까지 listen 의 소켓 스레드들이 동시에 os.umask 를 바꾸다 0o177 로 굳는 일이 있었음 (#273). 그동안 만든 폴더는
0o700 & ~0o177 = 0o600 이라 안에 아무것도 만들거나 열 수 없음 (예: runs/<id> → run 사본 [Errno 13]).
listen 이 뜰 때 stoner 데이터 폴더 안에서 정확히 그 모양(내 소유·0600 폴더)인 것만 0700 으로 되돌림.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

BROKEN = 0o600  # 0o700 & ~0o177


def repair(roots) -> list[Path]:
    """roots 아래(자기 포함) 내 소유 0600 폴더를 0700 으로. 링크는 따라가지 않음. 고친 폴더 목록."""
    fixed: list[Path] = []
    seen: set[tuple[int, int]] = set()
    uid = os.getuid()
    stack = [Path(r) for r in roots]
    while stack:
        folder = stack.pop()
        try:
            st = os.lstat(folder)
        except OSError:
            continue
        if not stat.S_ISDIR(st.st_mode) or (st.st_dev, st.st_ino) in seen:
            continue
        seen.add((st.st_dev, st.st_ino))
        if st.st_uid == uid and stat.S_IMODE(st.st_mode) == BROKEN:
            try:
                os.chmod(folder, 0o700)  # 먼저 고쳐야 안을 볼 수 있음 (x 없음)
                fixed.append(folder)
            except OSError:
                continue
        try:
            with os.scandir(folder) as it:
                stack.extend(Path(e.path) for e in it if e.is_dir(follow_symlinks=False))
        except OSError:
            continue
    return fixed


def repair_data_dirs() -> list[Path]:
    from stoner import store
    return repair({store.data_dir(), store.db_path().parent})
