"""Preview and optionally apply the workspace-write settings stoner workers use."""

import difflib
import fcntl
import json
import os
import re
import stat
import tempfile
import tomllib
from io import StringIO
from pathlib import Path

from stoner import i18n, store

_SECTION = "sandbox_workspace_write"
_EN = {
    "설정 완료": "configured",
    "network_access 또는 writable_roots 누락 → stoner setup 에서 변경 제안":
        "network_access or writable_roots missing → run stoner setup to review the proposed change",
    "Codex sandbox 설정을 읽거나 안전하게 수정할 수 없음. {path} 확인":
        "cannot read or safely edit Codex sandbox settings. Check {path}",
    "network_access = true: workspace-write 에서 git·gh 등의 외부 네트워크 접근 허용":
        "network_access = true enables outbound network access from workspace-write, including for git and gh.",
    "writable_roots: 기존 경로를 유지하고 stoner 데이터, 설치 소스의 Git 메타데이터(있는 경우), 작업 폴더에 쓰기 허용":
        "writable_roots keeps existing paths and allows writes to stoner data, the install checkout's Git metadata (if present), and the work folder.",
    "이 설정을 적용하면 Codex 가 stoner DB·로그 등 데이터 폴더의 파일을 직접 수정할 수 있음":
        "With these settings, Codex can directly modify files in the stoner data directory, including the database and logs.",
    "이 Codex sandbox 설정을 적용할까?": "Apply these Codex sandbox settings?",
    "Codex 설정이 미리보기 이후 바뀜 → 변경을 다시 확인하려면 stoner setup 실행":
        "Codex config changed after the preview → run stoner setup to review the new diff",
    "Codex sandbox 설정 적용: {path}": "Applied Codex sandbox settings in {path}",
}
t = i18n.translator(_EN)


def config_path() -> Path:
    home = os.environ.get("CODEX_HOME")
    return (Path(home).expanduser() if home else Path.home() / ".codex") / "config.toml"


def required_roots(work_root: Path | None = None) -> list[str]:
    from stoner import lifecycle
    from stoner.git_scan import _common_dir

    git_dir = _common_dir(lifecycle.SRC)
    paths = [store.data_dir(), git_dir, work_root or Path(store.work_root())]
    return list(dict.fromkeys(str(path.resolve()) for path in paths if path is not None))


def _read(path: Path) -> str | None:
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return None


def _parse(text: str) -> dict:
    # Keep floating-point values comparable even if an unrelated setting uses NaN.
    return tomllib.loads(text, parse_float=lambda value: ("float", value))


def _missing_roots(required: list[str], existing: list[str]) -> list[str]:
    # Codex applies these paths relative to a session's cwd. Only count absolute paths as
    # already configured, so running setup from a different cwd cannot change the result.
    absolute = {str(Path(path).resolve()) for path in existing if Path(path).is_absolute()}
    return [path for path in required if path not in absolute]


def _proposal(text: str, required: list[str]) -> str:
    original = _parse(text)
    values = original.get(_SECTION, {})
    if not isinstance(values, dict):
        raise ValueError(_SECTION)
    roots = values.get("writable_roots", [])
    network = values.get("network_access", False)
    if (not isinstance(roots, list) or not all(isinstance(path, str) for path in roots)
            or not isinstance(network, bool)):
        raise ValueError(_SECTION)

    missing = _missing_roots(required, roots)
    newline = "\r\n" if "\r\n" in text else "\n"
    if _SECTION not in original:
        return (text + ("" if not text or text.endswith("\n") else newline) + (newline if text else "")
                + f"[{_SECTION}]{newline}network_access = true{newline}"
                + f"writable_roots = [{_root_literals(missing)}]{newline}")

    for key, changed, value, literal in (
        ("network_access", not network, True, "true"),
        ("writable_roots", bool(missing), [*missing, *roots], f"[{_root_literals(missing)}]"),
    ):
        if changed:
            text = _edit(text, key, value, literal, newline)
    return text


def _root_literals(paths: list[str]) -> str:
    return ", ".join(json.dumps(path, ensure_ascii=False).replace("\x7f", "\\u007f") for path in paths)


def _edit(text: str, key: str, value: bool | list[str], literal: str, newline: str) -> str:
    """Find the edit whose parsed effect is exactly one key in the target table."""
    expected = _parse(text)
    values = expected[_SECTION]
    existed = key in values
    separator = ", " if values.get(key) else ""
    values[key] = value
    assignment = f"{key} = {literal}"
    if existed and key == "network_access":
        candidates = ((m.start(1), m.end(1), literal) for m in re.finditer(r"=[ \t]*(false)\b", text))
    elif existed:
        candidates = ((m.end(), m.end(), literal[1:-1] + separator)
                      for m in re.finditer(r"=[ \t]*\[", text))
    else:
        def insertions():
            for m in re.finditer(r"(?m)^[ \t]*\[[^\r\n]+?\][ \t]*(?:#[^\r\n]*)?(\r?\n|$)", text):
                prefix = "" if m.group(1) else newline
                yield m.end(), m.end(), prefix + assignment + newline
            yield 0, 0, f"{_SECTION}.{assignment}{newline}"
            for m in re.finditer(r"(?:=|,)\s*\{", text):
                suffix = "" if text[m.end():].lstrip().startswith("}") else ", "
                yield m.end(), m.end(), " " + assignment + suffix
        candidates = insertions()
    for start, end, replacement in candidates:
        revised = text[:start] + replacement + text[end:]
        try:
            if _parse(revised) == expected:
                return revised
        except tomllib.TOMLDecodeError:
            continue
    raise ValueError(key)


def status(required: list[str]) -> tuple[bool, str]:
    path = config_path()
    try:
        before = _read(path) or ""
        if _proposal(before, required) == before:
            return True, t("설정 완료")
    except (OSError, ValueError, RuntimeError):
        return False, t("Codex sandbox 설정을 읽거나 안전하게 수정할 수 없음. {path} 확인", path=path)
    return False, t("network_access 또는 writable_roots 누락 → stoner setup 에서 변경 제안")


def offer(required: list[str], *, dry_run: bool, approve: bool | None) -> None:
    from stoner import install

    path = config_path()
    error = t("Codex sandbox 설정을 읽거나 안전하게 수정할 수 없음. {path} 확인", path=path)
    try:
        target = path.resolve()
        before = _read(target)
        after = _proposal(before or "", required)
    except (OSError, ValueError, RuntimeError):
        print(error)
        return
    if before == after:
        return

    diff = difflib.unified_diff(StringIO(before or "").readlines(), StringIO(after).readlines(),
                                fromfile=str(path) if before is not None else "/dev/null",
                                tofile=str(path), n=0)
    for line in diff:
        print(line, end="" if line.endswith("\n") else "\n\\ No newline at end of file\n")
    print(t("network_access = true: workspace-write 에서 git·gh 등의 외부 네트워크 접근 허용"))
    print(t("writable_roots: 기존 경로를 유지하고 stoner 데이터, 설치 소스의 Git 메타데이터(있는 경우), 작업 폴더에 쓰기 허용"))
    print(t("이 설정을 적용하면 Codex 가 stoner DB·로그 등 데이터 폴더의 파일을 직접 수정할 수 있음"))
    if dry_run or not (install._ask(t("이 Codex sandbox 설정을 적용할까?")) if approve is None else approve):
        return

    try:
        applied = _apply(path, target, before, after)
    except (OSError, ValueError, RuntimeError):
        print(error)
        return
    if applied:
        print(t("Codex sandbox 설정 적용: {path}", path=path))
    else:
        print(t("Codex 설정이 미리보기 이후 바뀜 → 변경을 다시 확인하려면 stoner setup 실행"))


def _apply(path: Path, target: Path, before: str | None, after: str) -> bool:
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Lock the directory so concurrent setup processes agree even if config.toml
    # does not exist yet or has already been atomically replaced.
    directory = os.open(target.parent, os.O_RDONLY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        if path.resolve() != target or _read(target) != before:
            return False
        mode = stat.S_IMODE(target.stat().st_mode) if before is not None else 0o600
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as fh:
            tmp = Path(fh.name)
        try:
            tmp.write_bytes(after.encode("utf-8"))
            tmp.chmod(mode)
            if path.resolve() != target or _read(target) != before:
                return False
            store.backup(path)
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)
        return True
    finally:
        os.close(directory)
