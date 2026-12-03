"""Read and safely replace the user-level Codex TOML configuration."""

import errno
import fcntl
import os
import re
import stat
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from stoner import i18n, store

_EN = {
    "Codex 설정을 읽거나 안전하게 수정할 수 없음. {path} 확인":
        "cannot read or safely edit Codex config. Check {path}",
    "Codex 설정이 미리보기 이후 바뀜 → 변경을 다시 확인하려면 stoner setup 실행":
        "Codex config changed after the preview → run stoner setup to review the new change",
    "Codex 설정의 접근 권한을 보존할 수 없음 → {path} 변경 중단":
        "cannot preserve Codex config access controls → skipped changes to {path}",
}
t = i18n.translator(_EN)


def config_path() -> Path:
    home = os.environ.get("CODEX_HOME")
    return (Path(home).expanduser() if home else Path.home() / ".codex") / "config.toml"


def read(path: Path) -> str | None:
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return None


def parse(text: str) -> dict:
    # Keep floating-point values comparable even if an unrelated setting uses NaN.
    return tomllib.loads(text, parse_float=lambda value: ("float", value))


def matches(text: str, expected: dict) -> bool:
    try:
        return parse(text) == expected
    except tomllib.TOMLDecodeError:
        return False


def add_member(text: str, assignment: str, expected: dict) -> str:
    """Insert into the inline table whose parsed change matches the intended update."""
    for match in re.finditer(r"(?:=|,)\s*\{", text):
        at = match.end()
        suffix = "" if text[at:].lstrip().startswith("}") else ", "
        revised = text[:at] + " " + assignment + suffix + text[at:]
        if matches(revised, expected):
            return revised
    raise ValueError("no matching inline table")


def add_key(text: str, dotted_key: str, literal: str, expected: dict) -> str:
    """Add a key in an explicit table, dotted keys, or an inline table."""
    newline = "\r\n" if "\r\n" in text else "\n"
    assignment = f"{dotted_key.rsplit('.', 1)[-1]} = {literal}"
    for match in re.finditer(r"(?m)^[ \t]*\[[^\r\n]+?\][ \t]*(?:#[^\r\n]*)?(\r?\n|$)", text):
        at = match.end()
        prefix = "" if match.group(1) else newline
        revised = text[:at] + prefix + assignment + newline + text[at:]
        if matches(revised, expected):
            return revised
    revised = f"{dotted_key} = {literal}{newline}" + text
    if matches(revised, expected):
        return revised
    return add_member(text, assignment, expected)


def invalid_message(path: Path) -> str:
    return t("Codex 설정을 읽거나 안전하게 수정할 수 없음. {path} 확인", path=path)


def edit(path: Path, propose, confirm, *, dry_run: bool, validate=parse) -> bool:
    """Propose and validate one authorized change, then apply it to that same snapshot."""
    try:
        target = path.resolve()
        before = read(target)
        original_stat = target.stat() if before is not None else None
        after = propose(before or "")
        if after is None or before == after:
            return False
        validate(after)
        # Show the proposal even in dry-run, without asking for approval then.
        if not confirm(before, after, dry_run) or dry_run:
            return False
        if _apply(path, target, before, after, original_stat):
            return True
        print(t("Codex 설정이 미리보기 이후 바뀜 → 변경을 다시 확인하려면 stoner setup 실행"))
    except _AccessControlsError:
        print(t("Codex 설정의 접근 권한을 보존할 수 없음 → {path} 변경 중단", path=path))
    except (OSError, ValueError, RuntimeError):
        print(invalid_message(path))
    return False


class _AccessControlsError(OSError):
    pass


def _access_controls(path: Path) -> tuple:
    info = path.stat()
    if sys.platform == "darwin":
        listing = subprocess.check_output(["/bin/ls", "-ldeq", str(path)], stderr=subprocess.PIPE)
        acl = listing.splitlines()[1:]
    else:
        try:
            acl = os.getxattr(path, "system.posix_acl_access")
        except OSError as exc:
            if exc.errno not in (errno.ENODATA, errno.ENOTSUP):
                raise
            acl = None
    return stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid, acl


def _write_replacement(tmp: Path, target: Path, after: str, exists: bool) -> None:
    if not exists:
        tmp.write_bytes(after.encode("utf-8"))
        return
    try:
        controls = _access_controls(target)
        subprocess.run(["/bin/cp", "-p", str(target), str(tmp)], check=True, capture_output=True)
        tmp.write_bytes(after.encode("utf-8"))
        if _access_controls(tmp) != controls:
            raise _AccessControlsError()
    except (OSError, subprocess.SubprocessError) as exc:
        raise _AccessControlsError() from exc


def _same_file(path: Path, target: Path, before: str | None, original_stat: os.stat_result | None) -> bool:
    if path.resolve() != target or read(target) != before:
        return False
    if original_stat is None:
        return True
    current = target.stat()
    return (current.st_dev, current.st_ino, current.st_ctime_ns, current.st_mtime_ns) == (
        original_stat.st_dev, original_stat.st_ino, original_stat.st_ctime_ns, original_stat.st_mtime_ns)


def _apply(path: Path, target: Path, before: str | None, after: str, original_stat: os.stat_result | None) -> bool:
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Lock the directory so the same lock protects missing and replaced configs.
    directory = os.open(target.parent, os.O_RDONLY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        if not _same_file(path, target, before, original_stat):
            return False
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as fh:
            tmp = Path(fh.name)
        try:
            _write_replacement(tmp, target, after, before is not None)
            if not _same_file(path, target, before, original_stat):
                return False
            store.backup(path)
            if not _same_file(path, target, before, original_stat):
                return False
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)
        return True
    finally:
        os.close(directory)
