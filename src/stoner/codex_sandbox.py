"""Preview Codex workspace-write settings and inspect approval rules."""

import ast
import difflib
import json
import os
import re
from io import StringIO
from pathlib import Path

from stoner import codex_config, i18n, store

_SECTION = "sandbox_workspace_write"
_RISKY_PREFIXES = (
    ("git", "push"),
    ("git", "merge"),
    ("gh", "api"),
    ("gh", "pr", "merge"),
    ("gh", "repo", "create"),
    ("gh", "repo", "delete"),
    ("rm",),
)
_PR_LOOKUPS = ("view", "list", "checks", "diff")
# Top-level keys: (key, recommended value, existing values replaced by the recommendation)
_TOP_LEVEL = (
    ("sandbox_mode", "workspace-write", ("read-only",)),
    ("approval_policy", "on-request", ()),
)
RULES_NAME = "stoner-confirm.rules"
# Codex applies the strictest matching rule, so these prompts win over broader allow rules.
CONFIRM_RULES = """\
# Written by stoner setup. Commands that push, merge, delete or read secrets
# still ask even when another rules file allows a broader prefix.
prefix_rule(pattern = ["git", "push"], decision = "prompt",
            match = ["git push origin main"], not_match = ["git status"])
prefix_rule(pattern = ["git", "reset", "--hard"], decision = "prompt")
prefix_rule(pattern = ["git", "clean"], decision = "prompt")
prefix_rule(pattern = ["git", "branch", ["-D", "--delete"]], decision = "prompt")
prefix_rule(pattern = ["git", "worktree", "remove"], decision = "prompt")
prefix_rule(pattern = ["gh", "pr", ["merge", "close"]], decision = "prompt",
            match = ["gh pr merge 67"], not_match = ["gh pr view 67"])
prefix_rule(pattern = ["gh", "repo", ["delete", "archive"]], decision = "prompt")
prefix_rule(pattern = ["gh", "release", ["create", "delete"]], decision = "prompt")
prefix_rule(pattern = ["rm", ["-r", "-R", "-rf", "-fr", "-Rf", "-fR"]], decision = "prompt",
            match = ["rm -rf build"], not_match = ["rm build.log"])
prefix_rule(pattern = ["aws", "s3", ["rm", "rb"]], decision = "prompt")
prefix_rule(pattern = ["kubectl", "delete"], decision = "prompt")
prefix_rule(pattern = ["security", ["find-generic-password", "find-internet-password", "dump-keychain"]],
            decision = "prompt")
"""

_EN = {
    "설정 완료": "configured",
    "Codex sandbox 에 쓸 수 없는 경로: {path} → stoner setup --root <작업 폴더> 로 별도 작업 폴더 지정":
        "unsafe Codex sandbox path: {path} → choose a dedicated work folder with stoner setup --root <folder>",
    "sandbox_mode·approval_policy·network_access·writable_roots 중 빠진 값 있음 → stoner setup 에서 변경 제안":
        "sandbox_mode, approval_policy, network_access or writable_roots missing → run stoner setup to review the proposed change",
    "위험 명령 확인 규칙({file}) 없음 → stoner setup 에서 추가 제안":
        "confirmation rules for risky commands ({file}) missing → run stoner setup to review the proposed file",
    "sandbox_mode = workspace-write: 작업 폴더 안 쓰기와 명령은 확인 없이 실행, 그 밖은 확인":
        "sandbox_mode = workspace-write runs commands and writes inside the writable roots without asking; anything else asks.",
    "approval_policy = on-request: sandbox 밖이 필요할 때만 확인 (approvals_reviewer 는 그대로)":
        "approval_policy = on-request asks only when a command needs to leave the sandbox (approvals_reviewer is kept).",
    "확인 규칙: push·merge·삭제·비밀값 조회는 다른 규칙이 허용해도 계속 확인":
        "Confirmation rules: push, merge, delete and secret lookups keep asking even if another rule allows them.",
    "이 Codex 확인 규칙을 추가할까?": "Add these Codex confirmation rules?",
    "Codex 확인 규칙 적용: {path}": "Applied Codex confirmation rules in {path}",
    "network_access = true: workspace-write 에서 git·gh 등의 외부 네트워크 접근 허용":
        "network_access = true enables outbound network access from workspace-write, including for git and gh.",
    "writable_roots: 기존 경로를 유지하고 작업 폴더와 설치 checkout 의 Git 메타데이터를 추가":
        "writable_roots keeps existing paths and adds the work folder and the install checkout's Git metadata.",
    "쓰기 경로 {path} 가 제외된 임시 경로를 포함함 → 별도 작업 폴더 지정":
        "writable root {path} covers an excluded temporary directory → select a dedicated work folder",
    "기존 writable_roots 의 {path} 경로를 안전하게 확인할 수 없음 → {config} 에서 직접 검토":
        "unsafe or ambiguous path {path} in existing writable_roots → review it in {config} before changing sandbox settings",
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


def _protected_roots() -> list[Path]:
    home = Path.home().resolve()
    stoner_home = store.stoner_home()
    lexical_stoner_home = Path(os.path.abspath(stoner_home))
    default_stoner_home = home / ".stoner"
    # Resolve the original path too: a symlink followed by ".." can have a different parent.
    install_dirs = (
        lexical_stoner_home, lexical_stoner_home.resolve(), stoner_home.resolve(),
        default_stoner_home, default_stoner_home.resolve(),
        store.data_dir().resolve(), store.legacy_data_dir().resolve(), store.db_path().resolve(),
    )
    config = codex_config.config_path()
    settings = [home / ".codex", home / ".claude", home / ".gemini", config.parent, config]
    settings += [Path(os.environ[name]).expanduser()
                 for name in ("CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME") if os.environ.get(name)]
    return [*install_dirs, *(Path(os.path.abspath(path)) for path in settings), *(path.resolve() for path in settings)]


def _unsafe_root(path: Path, protected: list[Path]) -> bool:
    if not path.is_absolute():
        return True
    lexical = Path(os.path.abspath(path))
    resolved = path.resolve()
    return _contains(lexical, Path.home().resolve()) or _contains(resolved, Path.home().resolve()) or any(
        _contains(candidate, folder) or _contains(folder, candidate)
        for folder in protected for candidate in (lexical, resolved)
    )


def required_roots(work_root: Path | None = None) -> list[str]:
    from stoner import distribution, lifecycle
    from stoner.git_scan import _common_dir

    git_dir = None if distribution.brew_prefix() else _common_dir(lifecycle.SRC)
    work = (work_root or Path(store.work_root())).expanduser().absolute()
    paths = [*([git_dir] if git_dir else []), work]
    protected = _protected_roots()
    for path in paths:
        if _unsafe_root(path, protected) or (path == work and not path.is_dir()):
            raise UnsafeRoot(t("Codex sandbox 에 쓸 수 없는 경로: {path} → stoner setup --root <작업 폴더> 로 별도 작업 폴더 지정",
                               path=path))
    return list(dict.fromkeys(str(path.resolve()) for path in paths))


def _missing_roots(required: list[str], existing: list[str]) -> list[str]:
    # Codex applies these paths relative to a session's cwd. Only count absolute paths as
    # already configured, so running setup from a different cwd cannot change the result.
    absolute = {str(Path(path).resolve()) for path in existing if Path(path).is_absolute()}
    return [path for path in required if path not in absolute]


def rules_path() -> Path:
    return codex_config.config_path().parent / "rules" / RULES_NAME


def _proposal(text: str, required: list[str]) -> str:
    return _top_level(_section_proposal(text, required))


def _top_level(text: str) -> str:
    # Insert in reverse so the first key ends up first at the top of the file.
    for key, value, replaced in reversed(_TOP_LEVEL):
        expected = codex_config.parse(text)
        current = expected.get(key)
        literal = json.dumps(value)
        if current is None:
            expected[key] = value
            text = codex_config.add_key(text, key, literal, expected)
        elif not isinstance(current, str):
            raise ValueError(key)
        elif current in replaced:
            expected[key] = value
            for match in re.finditer(rf"=[ \t]*([\"']){re.escape(current)}\1", text):
                revised = text[:match.start()] + "= " + literal + text[match.end():]
                if codex_config.matches(revised, expected):
                    text = revised
                    break
            else:
                raise ValueError(key)
    return text


def _section_proposal(text: str, required: list[str]) -> str:
    original = codex_config.parse(text)
    values = original.get(_SECTION, {})
    if not isinstance(values, dict):
        raise ValueError(_SECTION)
    roots = values.get("writable_roots", [])
    network = values.get("network_access", False)
    if (not isinstance(roots, list) or not all(isinstance(path, str) for path in roots)
            or not isinstance(network, bool)):
        raise ValueError(_SECTION)

    protected = _protected_roots()
    for root in roots:
        if _unsafe_root(Path(root), protected):
            raise UnsafeRoot(t("기존 writable_roots 의 {path} 경로를 안전하게 확인할 수 없음 → {config} 에서 직접 검토",
                               path=repr(root), config=codex_config.config_path()))

    excluded_temp = []
    if values.get("exclude_slash_tmp") is True:
        excluded_temp.append(Path("/tmp").resolve())
    if values.get("exclude_tmpdir_env_var") is True and (temp := os.environ.get("TMPDIR")):
        excluded_temp.append(Path(temp).resolve())
    for root in (*roots, *required):
        if any(_contains(Path(root).resolve(), excluded) for excluded in excluded_temp):
            raise UnsafeRoot(t("쓰기 경로 {path} 가 제외된 임시 경로를 포함함 → 별도 작업 폴더 지정",
                               path=repr(root)))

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
        if _proposal(before, required) != before:
            return False, t("sandbox_mode·approval_policy·network_access·writable_roots 중 빠진 값 있음 → stoner setup 에서 변경 제안")
        rules_ok = codex_config.read(rules_path()) == CONFIRM_RULES
    except UnsafeRoot as exc:
        return False, str(exc)
    except (OSError, ValueError, RuntimeError):
        return False, codex_config.invalid_message(path)
    if not rules_ok:
        return False, t("위험 명령 확인 규칙({file}) 없음 → stoner setup 에서 추가 제안", file=RULES_NAME)
    return True, t("설정 완료")


def offer(required: list[str], *, dry_run: bool, approve: bool | None) -> None:
    from stoner import install

    path = codex_config.config_path()

    def propose(text):
        try:
            return _proposal(text, required)
        except UnsafeRoot as exc:
            print(exc)
            return None

    def confirm(before, after, preview_only):
        _print_diff(path, before, after)
        print(t("sandbox_mode = workspace-write: 작업 폴더 안 쓰기와 명령은 확인 없이 실행, 그 밖은 확인"))
        print(t("approval_policy = on-request: sandbox 밖이 필요할 때만 확인 (approvals_reviewer 는 그대로)"))
        print(t("network_access = true: workspace-write 에서 git·gh 등의 외부 네트워크 접근 허용"))
        print(t("writable_roots: 기존 경로를 유지하고 작업 폴더와 설치 checkout 의 Git 메타데이터를 추가"))
        return not preview_only and (install._ask(t("이 Codex sandbox 설정을 적용할까?"), default=True) if approve is None else approve)

    if codex_config.edit(path, propose, confirm, dry_run=dry_run):
        print(t("Codex sandbox 설정 적용: {path}", path=path))
    _offer_rules(dry_run=dry_run, approve=approve)


def _offer_rules(*, dry_run: bool, approve: bool | None) -> None:
    from stoner import install

    path = rules_path()

    def confirm(before, after, preview_only):
        _print_diff(path, before, after)
        print(t("확인 규칙: push·merge·삭제·비밀값 조회는 다른 규칙이 허용해도 계속 확인"))
        return not preview_only and (install._ask(t("이 Codex 확인 규칙을 추가할까?"), default=True) if approve is None else approve)

    if codex_config.edit(path, lambda _: CONFIRM_RULES, confirm, dry_run=dry_run, validate=lambda _: None):
        print(t("Codex 확인 규칙 적용: {path}", path=path))


def _print_diff(path: Path, before: str | None, after: str) -> None:
    diff = difflib.unified_diff(StringIO(before or "").readlines(), StringIO(after).readlines(),
                                fromfile=str(path) if before is not None else "/dev/null",
                                tofile=str(path), n=0)
    for line in diff:
        print(line, end="" if line.endswith("\n") else "\n\\ No newline at end of file\n")


def rule_warnings() -> list[str]:
    """Flag literal allow rules without evaluating user-authored Starlark."""
    folder = codex_config.config_path().parent / "rules"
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
        if "gh" in slots[0]:
            for verb in _PR_LOOKUPS:
                prefix = ("gh", "pr", verb)
                if all(token in slot for token, slot in zip(prefix, slots)):
                    risky.add(" ".join(prefix))
        slots[0] = [Path(value).name for value in slots[0] if isinstance(value, str)]
        for prefix in _RISKY_PREFIXES:
            if all(token in slot for token, slot in zip(prefix, slots)):
                risky.add(" ".join(prefix))
    return risky
