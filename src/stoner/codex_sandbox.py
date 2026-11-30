"""Preview Codex workspace-write settings and optional PR lookup rules."""

import ast
import difflib
import json
import os
import re
import tempfile
from io import StringIO
from pathlib import Path

from stoner import codex_config, i18n, store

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
    "Codex sandbox 에 쓸 수 없는 경로: {path} → stoner setup --root <작업 폴더> 로 별도 작업 폴더 지정":
        "unsafe Codex sandbox path: {path} → choose a dedicated work folder with stoner setup --root <folder>",
    "network_access 또는 writable_roots 누락 → stoner setup 에서 변경 제안":
        "network_access or writable_roots missing → run stoner setup to review the proposed change",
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
    stoner_home = Path(os.path.abspath(store.stoner_home()))
    install_dirs = (
        stoner_home, stoner_home.resolve(), (home / ".stoner").resolve(),
        store.data_dir().resolve(), store.legacy_data_dir().resolve(),
    )
    config = codex_config.config_path()
    protected = [home / ".codex", home / ".claude", home / ".gemini", config.parent, config]
    protected += [Path(os.environ[name]).expanduser()
                  for name in ("CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME") if os.environ.get(name)]
    protected = [Path(os.path.abspath(path)) for path in protected]
    protected += [path.resolve() for path in protected]
    git_dir = _common_dir(lifecycle.SRC)
    work = (work_root or Path(store.work_root())).resolve()
    paths = [*([git_dir.resolve()] if git_dir else []), work, Path(tempfile.gettempdir()).resolve()]
    for path in paths:
        if (_contains(path, home) or any(_contains(path, folder) or _contains(folder, path) for folder in install_dirs)
                or any(_contains(path, folder) or _contains(folder, path) for folder in protected)
                or (path == work and not path.is_dir())):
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
        _print_diff(path, before, after)
        print(t("network_access = true: workspace-write 에서 git·gh 등의 외부 네트워크 접근 허용"))
        print(t("writable_roots: 기존 경로를 유지하고 작업 폴더, 설치 checkout 의 Git 메타데이터, 임시 폴더를 추가"))
        return not preview_only and (install._ask(t("이 Codex sandbox 설정을 적용할까?")) if approve is None else approve)

    if codex_config.edit(path, lambda text: _proposal(text, required), confirm, dry_run=dry_run):
        print(t("Codex sandbox 설정 적용: {path}", path=path))


def _print_diff(path: Path, before: str | None, after: str) -> None:
    diff = difflib.unified_diff(StringIO(before or "").readlines(), StringIO(after).readlines(),
                                fromfile=str(path) if before is not None else "/dev/null",
                                tofile=str(path), n=0)
    for line in diff:
        print(line, end="" if line.endswith("\n") else "\n\\ No newline at end of file\n")


def _rules_path() -> Path:
    return codex_config.config_path().parent / "rules" / "stoner.rules"


def _read_managed_rules(path: Path) -> str | None:
    if path.is_symlink():
        raise ValueError(path)
    current = codex_config.read(path)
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
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as handle:
            tmp = Path(handle.name)
        try:
            tmp.write_bytes(_RULES.encode("utf-8"))
            if path.resolve() != target:
                raise FileExistsError(path)
            # Publish the complete file and fail atomically if another writer took the path.
            os.link(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
    except FileExistsError:
        print(t("Codex 규칙이 미리보기 이후 바뀜 → 변경을 다시 확인하려면 stoner setup 실행"))
        return
    except (OSError, ValueError, RuntimeError):
        print(error)
        return
    print(t("Codex PR 조회 규칙 적용: {path}", path=path))


def rule_warnings() -> list[str]:
    """Flag literal allow rules without evaluating user-authored Starlark."""
    folder = _rules_path().parent
    warnings = []
    for path in sorted(folder.glob("*.rules")):
        try:
            source = codex_config.read(path)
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
