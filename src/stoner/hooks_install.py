import json
import re
import shlex
import shutil
from pathlib import Path

from stoner import distribution, i18n, scanner, shared, store

# Claude 깨우기 대기자(Stop hook asyncRewake)가 머무는 시간. 이보다 오래 쉰 세션은 hook 으로 못 깨움
# Claude Code 는 hook timeout 을 setTimeout(ms) 에 그대로 넘겨서 2³¹−1 ms(약 24.8일)를 넘으면 1 ms 로 바뀌어 바로 죽음
WAIT_TIMEOUT = 7 * 86400

_EN = {
    "{agent}: {path} 없음 → 건너뜀": "{agent}: {path} not found → skipped",
    "이 Codex hook 등록을 적용할까?": "Apply this Codex hook registration?",
    "Claude MCP 일상 도구 기본 승인 ({path}): {tools}": "Claude MCP routine tools allowed by default ({path}): {tools}",
    "보호 표시가 없는 세션에서 이 도구들의 자동 승인을 켤까?":
        "Enable automatic approval for these tools in unguarded sessions?",
    "Claude 설정이 미리보기 이후 바뀜 → stoner setup을 다시 실행": "Claude settings changed after the preview; run stoner setup again",
    "{agent}: 이미 설치됨": "{agent}: already installed",
    "{agent}: {path} 에 추가 → {events}": "{agent}: added to {path} → {events}",
    "{agent}: {path} 에서 제거 → {events}": "{agent}: removed from {path} → {events}",
    "{agent}: {path} 명령 갱신 → {events}": "{agent}: updated commands in {path} → {events}",
    "cmux 명령 자동 승인 규칙 {n}개를 {path} 의 permissions.allow 에 추가 (읽기·탭 이름·알림/표시. "
    "send·agent·new-surface·open·browser·close 등은 계속 확인):":
        "add {n} auto-approve rules for cmux commands to permissions.allow in {path} (read, tab names, notify/status; "
        "send, agent, new-surface, open, browser, close etc. still ask):",
    "추가할까? (stoner uninstall 이 같이 뺌)": "Add them? (stoner uninstall removes them)",
    "cmux 자동 승인 규칙 추가 ({n}개)": "added cmux auto-approve rules ({n})",
    "cmux 자동 승인 규칙 제거 ({n}개): {path}": "removed cmux auto-approve rules ({n}): {path}",
}
t = i18n.translator(_EN)

TARGETS = {
    "claude": (
        Path.home() / ".claude" / "settings.json",
        # CwdChanged: 세션 cwd 이동 기록. async: 에이전트 응답을 막지 않음 (PreToolUse 는 결정을 돌려줘야 해서 동기)
        ["SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "SessionEnd", "CwdChanged"],
        True,
    ),
    # Codex 는 async 지원 여부 미확인이라 동기 실행 + 짧은 timeout
    "codex": (
        Path.home() / ".codex" / "hooks.json",
        ["SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"],
        False,
    ),
}


# hook-decide: stoner-decide 는 결정 없이 끝날 호출(bypass·auto 모드, 대상 밖 도구, listen 없음)만 직접 끝내고 나머지는 Python
RUST_BINS = {"hook": "stoner-hook", "hook-wait": "stoner-wait", "hook-decide": "stoner-decide"}
# Claude 권한 확인·입력 대기 → 채널 원격 해소 (remote.py, Python 전용). 이벤트 → async 여부.
# PermissionRequest 는 결정을 내리지 않고 바로 끝나므로 동기여도 확인 창이 늦지 않음 (결과 출력 없음)
# StopFailure: API 오류로 턴이 끝남(로그인 만료·사용 한도 등) → account.py. 이때는 Stop(깨우기 대기자)이 안 뜸
NOTIFY_EVENTS = {"PermissionRequest": False, "Notification": True, "StopFailure": True}
# Codex approvals go through PermissionRequest, including the default for stoner workers.
NOTIFY_BY_AGENT = {"claude": NOTIFY_EVENTS, "codex": {"PermissionRequest": False}}
# 자리 비움이면 PermissionRequest hook 이 채널 답을 기다리므로 넉넉히 (remote.AWAY_HOOK_TIMEOUT 과 같음)
NOTIFY_TIMEOUT = {"PermissionRequest": 660, "Notification": 5, "StopFailure": 5}
# 다른 사람의 요청을 받은 세션의 도구 제한 (guard.py). 결정(deny·ask)을 돌려줘야 하므로 async 로 두지 않음
# Turn boundaries must be recorded before Claude can open a question in the next turn.
SYNC_EVENTS = {"PreToolUse", "SessionStart", "UserPromptSubmit", "Stop"}
_CLAUDE_ROUTINE_PREFIX = f"export {shared.CLAUDE_ROUTINE_ENV}=1; "
# PreToolUse 원격 답 기다리기 (hookdecide.py): stoner 가 띄운 Claude 작업 세션(환경 변수 표지)만 Python 을 띄움.
# 확인 창이 뜰 수 있는 도구만. 기다리므로 timeout 은 길게 (guard 의 PreToolUse hook 은 그대로 5초)
DECIDE_ENV = "STONER_HOOK_DECIDE"  # hookdecide.ENV
DECIDE_MATCHER = "Bash|Edit|Write|MultiEdit|NotebookEdit|WebFetch|mcp__.*"
DECIDE_TIMEOUT = 660  # hookdecide.HOOK_TIMEOUT
_DECIDE_PREFIX = f'[ "${DECIDE_ENV}" = 1 ] || exit 0; '


def rust_path(sub: str) -> Path:
    """scanner.NATIVE 가 설치하는 Rust 바이너리 (stoner 실행 환경의 bin)."""
    return scanner.installed_path(scanner.NATIVE, RUST_BINS[sub])


def _command(agent: str, sub: str = "hook") -> str:
    """Rust 바이너리가 있으면 그것을, 없으면 Python stoner 를 실행하는 셸 명령.
    바이너리를 나중에 설치하거나 지워도(scanner.install) 에이전트 설정을 다시 고칠 필요 없음.
    Claude·Codex 모두 hook 명령을 셸로 실행함 (cmux·orca 가 등록한 hook 도 셸 문법을 씀)."""
    exe = shlex.quote(distribution.command())
    if sub not in RUST_BINS:
        return f"exec {exe} {sub} {agent}"
    rust = shlex.quote(str(rust_path(sub)))
    return f"[ -x {rust} ] && exec {rust} {agent} || exec {exe} {sub} {agent}"


def _is(hook: dict, sub: str, agent: str) -> bool:
    # 실행 파일 경로는 환경마다 달라서 "stoner <sub> <agent>" 로 끝나는지로 판정 (예전 Python 명령·선택형 명령 모두)
    return re.search(rf"stoner'? {re.escape(sub)} {re.escape(agent)}$", hook.get("command", "")) is not None


def _find(entries: list, sub: str, agent: str) -> list[dict]:
    return [h for e in entries for h in e.get("hooks", []) if _is(h, sub, agent)]


def _ensure(entries: list, sub: str, agent: str, make) -> bool:
    """stoner 항목이 없으면 추가, 있는데 명령이 지금 모양과 다르면(예전 Python 전용 명령 등) 명령만 바꿈. 바꿨으면 True."""
    cmd = _command(agent, sub)
    found = _find(entries, sub, agent)
    if not found:
        entries.append(make(cmd))
        return True
    changed = False
    for hook in found:
        old = hook["command"]
        desired = _CLAUDE_ROUTINE_PREFIX + cmd if old.startswith(_CLAUDE_ROUTINE_PREFIX) else cmd
        if desired != old:
            hook["command"] = desired
            changed = True
    return changed


def merge(config: dict, agent: str, events: list[str], use_async: bool) -> list[str]:
    """기존 hook 은 건드리지 않고 이벤트별로 stoner 항목만 추가하거나 명령을 지금 모양으로 맞춤. 바꾼 이벤트 목록 반환."""
    hooks = config.setdefault("hooks", {})
    changed = []

    def hook_entry(event):
        def make(cmd):
            hook = {"type": "command", "command": cmd, "timeout": 5}
            if use_async and event not in SYNC_EVENTS:
                hook["async"] = True
            entry = {"hooks": [hook]}
            if event in ("PreToolUse", "PostToolUse"):
                entry["matcher"] = "*"
            return entry
        return make

    for event in events:
        entries = hooks.setdefault(event, [])
        updated = _ensure(entries, "hook", agent, hook_entry(event))
        if agent == "claude" and event in SYNC_EVENTS:
            for hook in _find(entries, "hook", agent):
                updated = bool(hook.pop("async", False)) or updated
        if updated:
            changed.append(event)
    if agent == "claude":
        pre = hooks.setdefault("PreToolUse", [])
        want = _DECIDE_PREFIX + _command(agent, "hook-decide")
        changed_decide = False
        if not _find(pre, "hook-decide", agent):
            pre.append({"matcher": DECIDE_MATCHER,
                        "hooks": [{"type": "command", "command": want, "timeout": DECIDE_TIMEOUT}]})
            changed_decide = True
        for h in _find(pre, "hook-decide", agent):
            if h.get("command") != want or h.get("timeout") != DECIDE_TIMEOUT:
                h["command"], h["timeout"] = want, DECIDE_TIMEOUT
                changed_decide = True
        if changed_decide:
            changed.append("PreToolUse(hook-decide)")
    # Claude 깨우기: Stop 때 asyncRewake 대기자. exit 2 면 쉬는 세션을 깨움
    if agent == "claude":
        stop = hooks.setdefault("Stop", [])
        changed_wait = _ensure(stop, "hook-wait", agent, lambda cmd: {
            "hooks": [{"type": "command", "command": cmd, "asyncRewake": True, "timeout": WAIT_TIMEOUT}]})
        for h in _find(stop, "hook-wait", agent):  # 예전 설치(8시간)는 그 뒤로 쉰 세션을 못 깨움
            if h.get("timeout") != WAIT_TIMEOUT:
                h["timeout"] = WAIT_TIMEOUT
                changed_wait = True
        if changed_wait:
            changed.append("Stop(hook-wait)")
    for event, is_async in NOTIFY_BY_AGENT.get(agent, {}).items():
        def make(cmd, is_async=is_async, event=event):
            hook = {"type": "command", "command": cmd, "timeout": NOTIFY_TIMEOUT[event]}
            if is_async:
                hook["async"] = True
            return {"hooks": [hook]}
        entries = hooks.setdefault(event, [])
        changed_here = _ensure(entries, "hook-notify", agent, make)
        for h in _find(entries, "hook-notify", agent):  # 예전 설치(timeout 5)는 자리 비움 기다림에 모자람
            if h.get("timeout") != NOTIFY_TIMEOUT[event]:
                h["timeout"] = NOTIFY_TIMEOUT[event]
                changed_here = True
        if changed_here:
            changed.append(f"{event}(hook-notify)")
    return changed


def present(config: dict, agent: str) -> list[str]:
    """이미 등록된 stoner 항목의 이벤트 (명령 모양과 무관). merge 결과와 같은 이름."""
    hooks = config.get("hooks", {})
    found = [event for event, entries in hooks.items() if _find(entries, "hook", agent)]
    if agent == "claude" and _find(hooks.get("Stop", []), "hook-wait", agent):
        found.append("Stop(hook-wait)")
    if agent == "claude" and _find(hooks.get("PreToolUse", []), "hook-decide", agent):
        found.append("PreToolUse(hook-decide)")
    found += [f"{e}(hook-notify)" for e in NOTIFY_BY_AGENT.get(agent, {}) if _find(hooks.get(e, []), "hook-notify", agent)]
    return found


def installed(config: dict, agent: str, events: list[str]) -> bool:
    """모든 이벤트에 stoner hook 이 있는지 (예전 Python 전용 명령도 동작하므로 설치된 것으로 봄)."""
    want = set(events) | ({"Stop(hook-wait)", "PreToolUse(hook-decide)"} if agent == "claude" else set()) \
        | {f"{e}(hook-notify)" for e in NOTIFY_BY_AGENT.get(agent, {})}
    return want <= set(present(config, agent))


def install(dry_run: bool, *, confirm_codex: bool = False, default_claude_routine: bool = False) -> None:
    from stoner.install import _ask
    for agent, (path, events, use_async) in TARGETS.items():
        # 설정 파일이 없어도 에이전트 폴더가 있으면 새로 만듦 (갓 설치한 환경)
        if not path.parent.exists():
            print(t("{agent}: {path} 없음 → 건너뜀", agent=agent, path=path.parent))
            continue
        original = path.read_text() if path.exists() else None
        config = json.loads(original) if original is not None else {}
        before = set(present(config, agent))
        changed = merge(config, agent, events, use_async)
        if not changed:
            print(t("{agent}: 이미 설치됨", agent=agent))
            continue
        if added := [e for e in changed if e not in before]:
            print(t("{agent}: {path} 에 추가 → {events}", agent=agent, path=path, events=", ".join(added)))
        if updated := [e for e in changed if e in before]:
            print(t("{agent}: {path} 명령 갱신 → {events}", agent=agent, path=path, events=", ".join(updated)))
        if agent == "claude" and default_claude_routine and "PreToolUse" in changed and "PreToolUse" not in before:
            print(t("Claude MCP 일상 도구 기본 승인 ({path}): {tools}", path=path,
                    tools=", ".join(shared.ROUTINE_MCP_TOOLS)))
            enable = not dry_run and _ask(t("보호 표시가 없는 세션에서 이 도구들의 자동 승인을 켤까?"))
            if (path.read_text() if path.exists() else None) != original:
                print(t("Claude 설정이 미리보기 이후 바뀜 → stoner setup을 다시 실행"))
                continue
            if enable:
                for hook in _find(config["hooks"]["PreToolUse"], "hook", agent):
                    hook["command"] = _CLAUDE_ROUTINE_PREFIX + hook["command"]
        if dry_run or (confirm_codex and agent == "codex" and not _ask(t("이 Codex hook 등록을 적용할까?"))):
            continue
        store.backup(path)
        path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n")


def _ours(hook: dict, agent: str) -> bool:
    return _is(hook, "hook", agent) or _is(hook, "hook-wait", agent) or _is(hook, "hook-notify", agent) \
        or _is(hook, "hook-decide", agent)


def remove(config: dict, agent: str) -> list[str]:
    """stoner hook 항목만 빼고 다른 hook 은 그대로 둠. 비게 된 이벤트는 지움. 뺀 이벤트 목록 반환."""
    hooks = config.get("hooks", {})
    removed = []
    for event in list(hooks):
        kept = []
        for entry in hooks[event]:
            rest = [h for h in entry.get("hooks", []) if not _ours(h, agent)]
            if len(rest) == len(entry.get("hooks", [])):
                kept.append(entry)
                continue
            removed.append(event)
            if rest:
                kept.append({**entry, "hooks": rest})
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    return removed


def uninstall(dry_run: bool) -> None:
    for agent, (path, _events, _async) in TARGETS.items():
        if not path.exists():
            continue
        config = json.loads(path.read_text())
        removed = remove(config, agent)
        if not removed:
            continue
        print(t("{agent}: {path} 에서 제거 → {events}", agent=agent, path=path, events=", ".join(dict.fromkeys(removed))))
        if dry_run:
            continue
        store.backup(path)
        if not config.get("hooks"):
            config.pop("hooks", None)
        if not config and agent == "codex":  # ~/.codex/hooks.json 은 hook 전용 파일 → 비면 지움 (stoner 가 만든 경우가 대부분)
            path.unlink()
        else:
            path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n")


# 에이전트가 Bash 로 부르는 cmux 명령 중 자동 승인할 것: 읽기·탭 이름 바꾸기·알림/표시·markdown 보기.
# 넣지 않는 것: 다른 탭에 입력을 넣는 send·send-key·paste·pipe-pane·respawn-pane, 다른 세션에 프롬프트를 넣는 agent,
# --command·--layout·--type agent-session 으로 임의 명령·에이전트를 띄우는 new-surface·new-workspace·new-split·new-pane,
# 임의 URL·HTML 을 여는 open, eval·cookies·storage·addscript·repl·goto 가 있는 browser, rpc·hook·설정·close·ssh·sudo·vault 등
# (Claude 권한 확인을 우회하거나, 외부로 내보내거나, 되돌리기 어려움). browser 는 surface 를 앞에 두는 꼴이라 앞부분 일치
# 규칙으로 읽기 전용 하위 명령만 고를 수 없어 통째로 뺌
CMUX_ALLOW = (
    "tree", "identify", "current", "current-window", "current-workspace", "list-buffers", "list-log", "list-notifications",
    "list-pane-surfaces", "list-panels", "list-panes", "list-status", "list-windows", "list-workspaces", "read-screen",
    "capture-pane", "version", "ping", "capabilities", "socket-status", "sidebar-state", "help", "docs",
    "rename-tab", "rename-workspace",
    "notify", "set-status", "clear-status", "set-progress", "clear-progress", "trigger-flash", "markdown",
)
CMUX_ADDED = "cmux_allow_added"  # stoner 가 실제로 넣은 규칙 (JSON 목록). uninstall 은 이것만 뺌 — 사용자가 직접 넣은 같은 규칙은 남김


def cmux_rules() -> list[str]:
    """Claude permissions.allow 규칙. `cmux --json tree` 처럼 --json 을 앞에 둔 꼴도 따로 필요 (규칙은 앞부분 일치)."""
    return [f"Bash(cmux {flag}{sub}:*)" for flag in ("", "--json ") for sub in CMUX_ALLOW]


def _write_claude(path: Path, config: dict) -> None:
    store.backup(path)
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n")


def _cmux_added(conn) -> list[str]:
    try:
        rules = json.loads(store.get_setting(conn, CMUX_ADDED, "[]"))
    except ValueError:
        return []
    return [r for r in rules if isinstance(r, str)] if isinstance(rules, list) else []


def install_cmux_permissions(dry_run: bool, ask) -> None:
    """cmux 가 설치돼 있으면 빠진 자동 승인 규칙을 보여 주고 ask 로 확인받아 추가. 권한을 넓히는 일이라 묻지 않고는 안 넣음.
    넣은 규칙은 DB(CMUX_ADDED)에 적어 두고 uninstall 이 그것만 뺌."""
    path = TARGETS["claude"][0]
    if not shutil.which("cmux") or not path.parent.exists():
        return
    config = json.loads(path.read_text()) if path.exists() else {}
    allow = config.get("permissions", {}).get("allow", [])
    missing = [r for r in cmux_rules() if r not in allow]
    if not missing:
        return
    print(t("cmux 명령 자동 승인 규칙 {n}개를 {path} 의 permissions.allow 에 추가 (읽기·탭 이름·알림/표시. "
            "send·agent·new-surface·open·browser·close 등은 계속 확인):", n=len(missing), path=path))
    print("  cmux " + " ".join(CMUX_ALLOW))
    if dry_run or not ask(t("추가할까? (stoner uninstall 이 같이 뺌)")):
        return
    config.setdefault("permissions", {}).setdefault("allow", []).extend(missing)
    _write_claude(path, config)
    conn = store.connect()
    try:
        with conn:
            store.set_setting(conn, CMUX_ADDED, json.dumps(sorted(set(_cmux_added(conn)) | set(missing))))
    finally:
        conn.close()
    print(t("cmux 자동 승인 규칙 추가 ({n}개)", n=len(missing)))


def uninstall_cmux_permissions(dry_run: bool) -> None:
    """stoner 가 넣은 규칙(CMUX_ADDED)만 뺌. 비게 된 allow·permissions 는 지움."""
    path = TARGETS["claude"][0]
    if not path.exists() or not store.db_path().exists():
        return
    conn = store.connect()
    try:
        ours = set(_cmux_added(conn))
        if not ours:
            return
        config = json.loads(path.read_text())
        perms = config.get("permissions", {})
        kept = [r for r in perms.get("allow", []) if r not in ours]
        n = len(perms.get("allow", [])) - len(kept)
        if n:
            print(t("cmux 자동 승인 규칙 제거 ({n}개): {path}", n=n, path=path))
        if dry_run:
            return
        if n:
            if kept:
                perms["allow"] = kept
            else:
                perms.pop("allow")
            if not perms:
                config.pop("permissions")
            _write_claude(path, config)
        with conn:
            store.set_setting(conn, CMUX_ADDED, "[]")
    finally:
        conn.close()
