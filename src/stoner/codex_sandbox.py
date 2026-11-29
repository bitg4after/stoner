"""Preview Codex workspace-write settings and optional PR lookup rules."""

import ast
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
_RULES = (
    "# Managed by stoner setup. The -- ends gh option parsing.\n"
    'prefix_rule(pattern=["gh", "pr", ["view", "list", "checks", "diff"], "--"], decision="allow")\n'
)
_RISKY_PREFIXES = (
    ("git", "push"),
    ("git", "merge"),
    ("gh", "api"),
    ("gh", "pr", "merge"),
    ("gh", "repo", "create"),
    ("gh", "repo", "delete"),
    ("rm",),
)

_EN = {
    "설정 완료": "configured",
    "network_access 또는 writable_roots 누락 → stoner setup 에서 변경 제안":
        "network_access or writable_roots missing → run stoner setup to review the proposed change",
    "Codex sandbox 설정을 읽거나 안전하게 수정할 수 없음. {path} 확인":
        "cannot read or safely edit Codex sandbox settings. Check {path}",
    "network_access = true: workspace-write 에서 git·gh 등의 외부 네트워크 접근 허용":
        "network_access = true enables outbound network access from workspace-write, including for git and gh.",
    "writable_roots: 기존 경로를 유지하고 작업 폴더, 설치 checkout 의 Git 메타데이터, 임시 폴더를 추가":
        "writable_roots keeps existing paths and adds the work folder, the install checkout's Git metadata, and the temp directory.",
    "Codex PR 조회 규칙이 없음 → stoner setup 에서 변경 제안":
        "PR lookup rules missing → run stoner setup to review the proposed change",
    "Codex 규칙을 읽을 수 없거나 다른 내용이 있음. {path} 확인":
        "cannot read Codex rules or they contain other content. Check {path}",
    "이 Codex PR 조회 규칙을 적용할까?": "Apply these Codex PR lookup rules?",
    "Codex PR 조회 규칙 적용: {path}": "Applied Codex PR lookup rules in {path}",
    "Codex 규칙이 미리보기 이후 바뀜 → 변경을 다시 확인하려면 stoner setup 실행":
        "Codex rules changed after the preview → run stoner setup to review the new diff",
    "Codex 규칙 경고: {file} 에서 {commands} 허용 규칙 발견 → 직접 검토":
        "Codex rules warning: {file} contains allow rules for {commands} → review manually",
    "Codex 규칙 경고: {file} 의 규칙을 검사할 수 없음":
        "Codex rules warning: could not inspect rules in {file}",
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

    home = Path.home()
    protected = {
        (home / ".stoner").resolve(),
        store.stoner_home().resolve(),
        store.data_dir().resolve(),
        (home / ".claude").resolve(),
        (home / ".codex").resolve(),
        config_path().parent.resolve(),
    }
    paths = (_common_dir(lifecycle.SRC), work_root or Path(store.work_root()), Path(tempfile.gettempdir()))
    roots = []
    for path in paths:
        if path is not None:
            resolved = path.resolve()
            if not any(p.is_relative_to(resolved) or resolved.is_relative_to(p) for p in protected):
                roots.append(str(resolved))
    return list(dict.fromkeys(roots))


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

    _print_diff(path, before, after)
    print(t("network_access = true: workspace-write 에서 git·gh 등의 외부 네트워크 접근 허용"))
    print(t("writable_roots: 기존 경로를 유지하고 작업 폴더, 설치 checkout 의 Git 메타데이터, 임시 폴더를 추가"))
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


def _print_diff(path: Path, before: str | None, after: str) -> None:
    diff = difflib.unified_diff(StringIO(before or "").readlines(), StringIO(after).readlines(),
                                fromfile=str(path) if before is not None else "/dev/null",
                                tofile=str(path), n=0)
    for line in diff:
        print(line, end="" if line.endswith("\n") else "\n\\ No newline at end of file\n")


def _rules_path() -> Path:
    return config_path().parent / "rules" / "stoner.rules"


def _read_managed_rules(path: Path) -> str | None:
    if path.is_symlink():
        raise ValueError(path)
    current = _read(path)
    if current not in (None, _RULES):
        raise ValueError(path)
    return current


def rules_status() -> tuple[bool, str]:
    path = _rules_path()
    try:
        if _read_managed_rules(path) is not None:
            return True, str(path)
    except (OSError, ValueError):
        return False, t("Codex 규칙을 읽을 수 없거나 다른 내용이 있음. {path} 확인", path=path)
    return False, t("Codex PR 조회 규칙이 없음 → stoner setup 에서 변경 제안")


def offer_rules(*, dry_run: bool, approve: bool | None) -> None:
    from stoner import install

    path = _rules_path()
    error = t("Codex 규칙을 읽을 수 없거나 다른 내용이 있음. {path} 확인", path=path)
    try:
        target = path.resolve()
        if _read_managed_rules(path) is not None:
            return
    except (OSError, ValueError, RuntimeError):
        print(error)
        return

    _print_diff(path, None, _RULES)
    if dry_run or not (install._ask(t("이 Codex PR 조회 규칙을 적용할까?")) if approve is None else approve):
        return
    try:
        applied = _apply(path, target, None, _RULES)
    except (OSError, ValueError, RuntimeError):
        print(error)
        return
    if applied:
        print(t("Codex PR 조회 규칙 적용: {path}", path=path))
    else:
        print(t("Codex 규칙이 미리보기 이후 바뀜 → 변경을 다시 확인하려면 stoner setup 실행"))


def rule_warnings() -> list[str]:
    """Flag literal allow rules without evaluating user-authored Starlark."""
    folder = _rules_path().parent
    warnings = []
    for path in sorted(folder.glob("*.rules")):
        try:
            source = _read(path)
            commands = _risky_allows(ast.parse(source)) if source is not None else set()
        except (OSError, ValueError, SyntaxError, RecursionError):
            warnings.append(t("Codex 규칙 경고: {file} 의 규칙을 검사할 수 없음", file=path.name))
            continue
        if commands:
            warnings.append(t("Codex 규칙 경고: {file} 에서 {commands} 허용 규칙 발견 → 직접 검토",
                              file=path.name, commands=", ".join(sorted(commands))))
    return warnings


def _risky_allows(tree: ast.Module) -> set[str]:
    risky = set()
    for call in ast.walk(tree):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "prefix_rule"):
            continue
        arguments = {keyword.arg: keyword.value for keyword in call.keywords}
        try:
            if ast.literal_eval(arguments.get("decision", ast.Constant("allow"))) != "allow":
                continue
            pattern = ast.literal_eval(arguments["pattern"] if "pattern" in arguments else call.args[0])
        except (ValueError, IndexError, TypeError):
            continue
        if not isinstance(pattern, list) or not pattern:
            continue
        slots = [slot if isinstance(slot, list) else [slot] for slot in pattern]
        slots[0] = [Path(value).name for value in slots[0] if isinstance(value, str)]
        for prefix in _RISKY_PREFIXES:
            if all(token in slot for token, slot in zip(prefix, slots)):
                risky.add(" ".join(prefix))
    return risky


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
