"""Preview and optionally apply the workspace-write settings stoner workers use."""

import difflib
import json
import os
import re
from io import StringIO
from pathlib import Path

from stoner import codex_config, i18n, store

_SECTION = "sandbox_workspace_write"
_EN = {
    "설정 완료": "configured",
    "Codex sandbox 에 쓸 수 없는 경로: {path} → stoner setup --root <작업 폴더> 로 별도 작업 폴더 지정":
        "unsafe Codex sandbox path: {path} → choose a dedicated work folder with stoner setup --root <folder>",
    "network_access 또는 writable_roots 누락 → stoner setup 에서 변경 제안":
        "network_access or writable_roots missing → run stoner setup to review the proposed change",
    "network_access = true: workspace-write 에서 git·gh 등의 외부 네트워크 접근 허용":
        "network_access = true enables outbound network access from workspace-write, including for git and gh.",
    "writable_roots: 기존 경로를 유지하고 stoner 데이터, 설치 소스의 Git 메타데이터(있는 경우), 작업 폴더에 쓰기 허용":
        "writable_roots keeps existing paths and allows writes to stoner data, the install checkout's Git metadata (if present), and the work folder.",
    "이 설정을 적용하면 Codex 가 stoner DB·로그 등 데이터 폴더의 파일을 직접 수정할 수 있음":
        "With these settings, Codex can directly modify files in the stoner data directory, including the database and logs.",
    "이 Codex sandbox 설정을 적용할까?": "Apply these Codex sandbox settings?",
    "Codex sandbox 설정 적용: {path}": "Applied Codex sandbox settings in {path}",
}
t = i18n.translator(_EN)


class UnsafeRoot(ValueError):
    pass


def _contains(outer: Path, inner: Path) -> bool:
    if inner.is_relative_to(outer):
        return True
    depth = len(inner.parts) - len(outer.parts)
    if depth < 0:
        return False
    # On case-insensitive filesystems distinct spellings may name the same directory.
    ancestor = inner.parents[depth - 1] if depth else inner
    try:
        return ancestor.samefile(outer)
    except FileNotFoundError:
        return False


def required_roots(work_root: Path | None = None) -> list[str]:
    from stoner import lifecycle
    from stoner.git_scan import _common_dir

    home = Path.home().resolve()
    stoner_home = store.stoner_home()
    lexical_stoner_home = Path(os.path.abspath(stoner_home))
    default_stoner_home = home / ".stoner"
    # Resolve the original path too: a symlink followed by ".." can have a different parent.
    install_dirs = (
        lexical_stoner_home, lexical_stoner_home.resolve(), stoner_home.resolve(),
        default_stoner_home, default_stoner_home.resolve(),
    )
    config = codex_config.config_path()
    protected = [home / ".codex", home / ".claude", home / ".gemini", config.parent, config]
    protected += [Path(os.environ[name]).expanduser()
                  for name in ("CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME") if os.environ.get(name)]
    protected = [Path(os.path.abspath(path)) for path in protected]
    protected += [path.resolve() for path in protected]
    git_dir = _common_dir(lifecycle.SRC)
    work = (work_root or Path(store.work_root())).resolve()
    paths = [store.data_dir().resolve(), *([git_dir.resolve()] if git_dir else []), work]
    for path in paths:
        if (_contains(path, home) or any(_contains(path, folder) for folder in install_dirs)
                or any(_contains(path, folder) or _contains(folder, path) for folder in protected)
                or (path == work and (not path.is_dir() or any(_contains(folder, path) for folder in install_dirs)))):
            raise UnsafeRoot(t("Codex sandbox 에 쓸 수 없는 경로: {path} → stoner setup --root <작업 폴더> 로 별도 작업 폴더 지정",
                               path=path))
    return list(dict.fromkeys(map(str, paths)))


def _missing_roots(required: list[str], existing: list[str]) -> list[str]:
    # Codex applies these paths relative to a session's cwd. Only count absolute paths as
    # already configured, so running setup from a different cwd cannot change the result.
    absolute = {str(Path(path).resolve()) for path in existing if Path(path).is_absolute()}
    return [path for path in required if path not in absolute]


def _proposal(text: str, required: list[str]) -> str:
    original = codex_config.parse(text)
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
            text = _edit(text, key, value, literal)
    return text


def _root_literals(paths: list[str]) -> str:
    return ", ".join(json.dumps(path, ensure_ascii=False).replace("\x7f", "\\u007f") for path in paths)


def _edit(text: str, key: str, value: bool | list[str], literal: str) -> str:
    """Find the edit whose parsed effect is exactly one key in the target table."""
    expected = codex_config.parse(text)
    values = expected[_SECTION]
    existed = key in values
    separator = ", " if values.get(key) else ""
    values[key] = value
    if not existed:
        return codex_config.add_key(text, f"{_SECTION}.{key}", literal, expected)
    if key == "network_access":
        candidates = ((m.start(1), m.end(1), literal) for m in re.finditer(r"=[ \t]*(false)\b", text))
    else:
        candidates = ((m.end(), m.end(), literal[1:-1] + separator)
                      for m in re.finditer(r"=[ \t]*\[", text))
    for start, end, replacement in candidates:
        revised = text[:start] + replacement + text[end:]
        if codex_config.matches(revised, expected):
            return revised
    raise ValueError(key)


def status(required: list[str]) -> tuple[bool, str]:
    path = codex_config.config_path()
    try:
        before = codex_config.read(path) or ""
        if _proposal(before, required) == before:
            return True, t("설정 완료")
    except (OSError, ValueError, RuntimeError):
        return False, codex_config.invalid_message(path)
    return False, t("network_access 또는 writable_roots 누락 → stoner setup 에서 변경 제안")


def offer(required: list[str], *, dry_run: bool, approve: bool | None) -> None:
    from stoner import install

    path = codex_config.config_path()

    def confirm(before, after, preview_only):
        diff = difflib.unified_diff(StringIO(before or "").readlines(), StringIO(after).readlines(),
                                    fromfile=str(path) if before is not None else "/dev/null",
                                    tofile=str(path), n=0)
        for line in diff:
            print(line, end="" if line.endswith("\n") else "\n\\ No newline at end of file\n")
        print(t("network_access = true: workspace-write 에서 git·gh 등의 외부 네트워크 접근 허용"))
        print(t("writable_roots: 기존 경로를 유지하고 stoner 데이터, 설치 소스의 Git 메타데이터(있는 경우), 작업 폴더에 쓰기 허용"))
        print(t("이 설정을 적용하면 Codex 가 stoner DB·로그 등 데이터 폴더의 파일을 직접 수정할 수 있음"))
        return not preview_only and (install._ask(t("이 Codex sandbox 설정을 적용할까?")) if approve is None else approve)

    if codex_config.edit(path, lambda text: _proposal(text, required), confirm, dry_run=dry_run):
        print(t("Codex sandbox 설정 적용: {path}", path=path))
