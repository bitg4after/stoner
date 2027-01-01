"""stoner update(소스 받아 새로 고침)와 stoner uninstall(설치한 것 모두 해제)."""
import fcntl
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

from stoner import channels, codex_config, distribution, guard_exception, hooks_install, i18n, install, store, userrun
from stoner.proc import run

_EN = {
    "{formula} 로 옮길까?": "Switch to {formula}?",
    "{command} 실행 및 hook·MCP·스킬·launchd 등록 갱신":
        "Run {command} and refresh hook, MCP, skill and launchd registrations",
    "Homebrew 변경 취소: stoner update 는 사용자 터미널에서 직접 실행 ({reason})":
        "Homebrew change cancelled: run stoner update yourself in a regular terminal ({reason})",
    "listen 을 다시 올리지 못함: {error} — `stoner install-listen` 으로 다시 등록":
        "Could not start listen again: {error} — re-register with `stoner install-listen`",
    "경고: 채널을 읽을 수 없어 listen 확인을 건너뜀 ({plist})":
        "Warning: Skipping listen verification because the channel could not be read ({plist})",
    "이전 listen 다시 시작 확인": "Verified the previous listener restarted",
    "Homebrew 전환 완료": "Switched to Homebrew",
    "Homebrew 업데이트 완료": "Homebrew update complete",
    "Homebrew 업데이트 실패: {error}": "Homebrew update failed: {error}",
    "이전 등록 복구 실패: {error}": "Could not restore a previous registration: {error}",
    "설치된 Homebrew 버전은 사용자 지정 데이터 경로 전환을 지원하지 않음":
        "The installed Homebrew version cannot migrate custom data paths",
    "PATH 에서 {exe} 를 먼저 사용": "Put {exe} first on PATH",
    "Homebrew 업데이트가 이미 진행 중": "A Homebrew update is already running",
    "Homebrew 패키지 제거: {command}": "Remove the Homebrew package with {command}",
    "소스: {src} ({branch} ← {upstream})": "source: {src} ({branch} ← {upstream})",
    "{branch} 브랜치에 upstream 이 없음 → git -C {src} branch -u origin/<브랜치> 후 다시 실행":
        "branch {branch} has no upstream → run git -C {src} branch -u origin/<branch> and retry",
    "git pull 실패 (fast-forward 불가 또는 충돌) → 소스 폴더에서 직접 확인 필요":
        "git pull failed (not fast-forward or conflict) → check the source folder yourself",
    "이미 최신": "already up to date",
    "원격을 받지 못함 (네트워크·인증 확인)": "could not fetch the remote (check network and auth)",
    "릴리스 서명자 목록 없음 ({path}) → 받지 않음 (update_channel=release)":
        "no release signer list ({path}) → not updating (update_channel=release)",
    "릴리스 태그({pattern}) 없음 → 받지 않음": "no release tag ({pattern}) → not updating",
    "{tag} 에 SSH 서명 없음 → 받지 않음": "{tag} has no SSH signature → not updating",
    "{tag} 서명이 설치된 서명자 목록({path})에 없음 → 받지 않음": "{tag} is not signed by the installed signer list ({path}) → not updating",
    "실행 코드(hook·설치·Rust)를 바꾸는 파일 {n}개:": "{n} files that change executed code (hooks, install, Rust):",
    "받을까? [y/N] ": "Update? [y/N] ", "받지 않음": "not updated",
    "받은 변경 {n}개": "{n} new commits",
    "의존성이 바뀜 → 다시 설치": "dependencies changed → reinstalling",
    "hook·MCP·스킬·스캐너 다시 확인": "re-checking hooks, MCP, skill and scanner",
    "hook·주기 sync 는 새 코드를 사용함. 실행 중인 Claude Code 에서는 /mcp → stoner → Reconnect, 등록 경로가 바뀌었거나 다른 에이전트면 세션을 다시 시작":
        "Hooks and periodic sync use the new code. In a running Claude Code session, use /mcp → stoner → Reconnect. "
        "Restart the session if the registered command changed or if you use another agent.",
    "- cmux 자동 승인 규칙 (~/.claude/settings.json permissions.allow 의 stoner 가 넣은 cmux 규칙)":
        "- cmux auto-approve rules (the cmux rules stoner added to permissions.allow in ~/.claude/settings.json)",
    "- hook (Claude ~/.claude/settings.json · Codex ~/.codex/hooks.json 의 stoner 항목만)":
        "- hooks (only the stoner entries in Claude ~/.claude/settings.json and Codex ~/.codex/hooks.json)",
    "- MCP 서버 등록 (Claude user scope · Codex config.toml)": "- MCP server registration (Claude user scope · Codex config.toml)",
    "- 스킬 링크 (~/.claude/skills/stoner · ~/.codex/skills/stoner)": "- skill links (~/.claude/skills/stoner · ~/.codex/skills/stoner)",
    "- 주기 sync·자동 report (launchd)": "- periodic sync and scheduled reports (launchd)",
    "제거: {path}": "removed: {path}",
    "- 데이터 폴더 {path} (DB·report·로그·설정 백업) — 따로 물음": "- data folder {path} (DB, reports, logs, config backups) — asked separately",
    "- 데이터 폴더 {path} 는 남김": "- data folder {path} is kept",
    "위 항목을 지울까?": "Remove the items above?",
    "취소함": "cancelled",
    "터미널이 아니면 --yes 로 확인 필요": "not a terminal: pass --yes to confirm",
    "데이터 폴더 {path} 도 지울까? (세션·작업 기록·메모·report 모두 사라지고 되돌릴 수 없음)":
        "Also delete the data folder {path}? (sessions, work history, memos and reports are gone for good)",
    "데이터 폴더 삭제: {path}": "data folder deleted: {path}",
    "데이터 폴더 남김: {path}": "data folder kept: {path}",
    "STONER_DB({path}) 는 기본 위치가 아니라 지우지 않음": "STONER_DB ({path}) is not the default location, so it is not deleted",
    "소스 폴더는 남겨 둠: {src}": "source folder left in place: {src}",
    "실행 중인 에이전트 세션은 다시 시작해야 hook·MCP 가 빠짐": "restart running agent sessions to drop the hooks and MCP server",
    "예전 데이터 {old} 를 {new} 로 옮길까?": "Move the old data {old} to {new}?",
    "데이터 옮김: {old} → {new}": "data moved: {old} → {new}",
    "~/.stoner 설치가 아님 ({prefix}) → {src}/install.sh 로 설치하면 옮겨짐":
        "not a ~/.stoner install ({prefix}) → install with {src}/install.sh to move it",
    "예전 설치 제거: uv tool uninstall stoner": "removing the old install: uv tool uninstall stoner",
    "{link} 에 다른 파일이 있음 → 링크를 만들지 않음 (직접 확인 필요)": "{link} is another file → link not created (check it yourself)",
    "명령 링크: {link} → {target}": "command link: {link} → {target}",
    "{src} 는 git checkout 이 아님 → 소스를 새로 받은 뒤 install.sh 실행": "{src} is not a git checkout → get the source again and run install.sh",
    "~/.stoner 구조로 옮김: install.sh 실행": "moving to the ~/.stoner layout: running install.sh",
    "- 명령 링크 ~/.local/bin/stoner": "- command link ~/.local/bin/stoner",
    "- Slack 키체인 항목 (있으면 따로 물음)": "- Slack keychain items (asked separately if present)",
    "- {home} (실행 환경·Rust 바이너리·소스 링크, Rust 자체는 남김)": "- {home} (runtime, Rust binaries, source link; Rust itself is kept)",
    "남김 (안에 다른 파일 있음): {path}": "kept (other files inside): {path}",
    "소스가 다른 레포({top})의 하위 폴더임 → 독립 stoner 레포로 옮기려면: stoner update --source {url}":
        "the source is a subfolder of another repo ({top}) → to move to the standalone stoner repo: stoner update --source {url}",
    "{path} 가 이미 있는데 {url} 의 clone 이 아님 → --dir 로 다른 폴더를 주거나 직접 확인":
        "{path} already exists and is not a clone of {url} → pass another folder with --dir or check it yourself",
    "{path} 에 커밋 안 한 변경이 있음 → 정리한 뒤 다시 실행": "{path} has uncommitted changes → clean it up and retry",
    "받기 실패: git clone {url} {path}": "clone failed: git clone {url} {path}",
    "{path} 는 stoner 소스가 아님 (install.sh·pyproject.toml·src/stoner 필요)":
        "{path} is not a stoner source (needs install.sh, pyproject.toml and src/stoner)",
    "이미 이 소스로 설치됨: {path}": "already installed from this source: {path}",
    "소스 옮기기: {old} → {new}": "switching source: {old} → {new}",
    "  데이터(~/.stoner/data)·설정·hook·MCP·launchd 는 그대로 쓰고, 실행 환경만 새 소스로 다시 설치함":
        "  data (~/.stoner/data), settings, hooks, MCP and launchd stay; only the runtime is reinstalled from the new source",
    "  되돌리기: sh {old}/install.sh": "  to roll back: sh {old}/install.sh",
    "옮길까? [y/N] ": "Switch? [y/N] ",
    "--source 는 다른 곳의 install.sh 를 실행함 → 터미널에서 직접 실행해 확인해 주세요":
        "--source runs install.sh from somewhere else → run it yourself in a terminal to confirm",
    "  {url} 에서 받음 ({how})": "  fetching from {url} ({how})",
    "이미 있는 clone 을 최신으로": "updating the existing clone",
    "새로 clone": "fresh clone",
    "옮기지 않음": "not switched",
    "최신으로 받지 못함 (git -C {path} pull --ff-only) → 직접 확인": "could not update (git -C {path} pull --ff-only) → check it yourself",
    "  설치할 커밋: {commit}": "  installing commit: {commit}",
}
t = i18n.translator(_EN)

SRC = distribution.source_tree()
PLIST_GLOB = "dev.stoner.*.plist"
# update_channel=release: 이 패턴의 가장 새 태그가 설치된 사본의 서명자 목록으로 SSH 서명 확인될 때만 받음 (보안 #22).
# 목록은 받기 전 지금 설치된 쪽 파일을 씀 → upstream 이 목록을 같이 바꿔도 통하지 않음
RELEASE_TAGS = "v*"
# stoner update --source 의 기본 위치·안내에 쓰는 독립 레포 (다른 레포 안에 복사해 둔 사본에서 옮길 때)
STANDALONE_URL = "https://github.com/bitg4after/stoner.git"
PREVIOUS_SOURCE = "previous_source"  # 옮기기 전 소스 경로 (되돌리기 안내용)
ALLOWED_SIGNERS = "scripts/allowed_signers"
# 받기 전에 따로 보여 주는 파일: hook 은 모든 도구 호출마다, 설치·Rust 는 update 가 바로 실행함
SENSITIVE = re.compile(r"^(native|scanner)/|(^|/)(hook[^/]*|install[^/]*)$")


def _git(*args: str) -> str | None:
    out = run(["git", "-C", str(SRC), *args])
    return out.strip() if out is not None else None


def release_target(remote: str) -> tuple[str | None, str | None]:
    """(받을 커밋, None) 또는 (None, 받지 않는 이유)."""
    signers = SRC / ALLOWED_SIGNERS
    if not signers.is_file():
        return None, t("릴리스 서명자 목록 없음 ({path}) → 받지 않음 (update_channel=release)", path=signers)
    if _git("fetch", "--quiet", "--tags", remote) is None:
        return None, t("원격을 받지 못함 (네트워크·인증 확인)")
    tags = (_git("tag", "-l", RELEASE_TAGS, "--sort=-v:refname") or "").splitlines()
    if not tags:
        return None, t("릴리스 태그({pattern}) 없음 → 받지 않음", pattern=RELEASE_TAGS)
    tag = tags[0]
    if "-----BEGIN SSH SIGNATURE-----" not in (_git("cat-file", "tag", tag) or ""):  # gpg 서명은 사용자 키링 전체를 믿게 됨
        return None, t("{tag} 에 SSH 서명 없음 → 받지 않음", tag=tag)
    verify = subprocess.run(["git", "-C", str(SRC), "-c", f"gpg.ssh.allowedSignersFile={signers}", "verify-tag", tag],
                            capture_output=True)
    if verify.returncode != 0:
        return None, t("{tag} 서명이 설치된 서명자 목록({path})에 없음 → 받지 않음", tag=tag, path=signers)
    return _git("rev-parse", f"{tag}^{{commit}}"), None


def _branch_target(upstream: str) -> tuple[str | None, str | None]:
    remote, _, branch = upstream.partition("/")
    if _git("fetch", "--quiet", remote, branch) is None:
        return None, t("원격을 받지 못함 (네트워크·인증 확인)")
    return _git("rev-parse", "@{u}"), None


def _confirm(before: str, target: str) -> bool:
    """실행 코드를 바꾸는 파일이 있으면 받기 전에 보여 주고, 터미널이면 물음."""
    files = (_git("diff", "--name-only", "--relative", before, target) or "").splitlines()
    risky = [f for f in files if SENSITIVE.search(f)]
    if not risky:
        return True
    print(t("실행 코드(hook·설치·Rust)를 바꾸는 파일 {n}개:", n=len(risky)))
    for f in risky[:20]:
        print(f"  ! {f}")
    return not sys.stdin.isatty() or input(t("받을까? [y/N] ")).strip().lower() == "y"


def fetch_update(conn) -> tuple[str | None, str | None]:
    """update_channel(main: upstream 브랜치, release: 서명 확인한 태그)대로 받고 fast-forward. (받기 전 HEAD, None) 또는 (None, 이유)."""
    upstream = _git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}") or ""
    before = _git("rev-parse", "HEAD")
    if store.get_setting(conn, "update_channel", "main") == "release":
        target, why = release_target(upstream.partition("/")[0] or "origin")
    else:
        target, why = _branch_target(upstream)
    if not target:
        return None, why
    if not _confirm(before, target):
        return None, t("받지 않음")
    if subprocess.run(["git", "-C", str(SRC), "merge", "--ff-only", "--quiet", target]).returncode != 0:
        return None, t("git pull 실패 (fast-forward 불가 또는 충돌) → 소스 폴더에서 직접 확인 필요")
    return before, None


def venv_dir() -> Path:
    return store.stoner_home() / "venv"


def link_path() -> Path:
    return Path.home() / ".local/bin/stoner"


def in_home_venv() -> bool:
    """지금 도는 stoner 가 ~/.stoner/venv 설치인지 (예전 uv tool 설치면 False)."""
    return Path(sys.prefix).resolve() == venv_dir().resolve()


def _stoner() -> list[str]:
    exe = Path(sys.prefix) / "bin" / "stoner"
    return [str(exe)] if exe.exists() else [sys.executable, "-m", "stoner.entry"]


def _ask(question: str, default: bool = False) -> bool:
    answer = input(f"{question} [{'Y/n' if default else 'y/N'}] ").strip().lower()
    return default if not answer else answer in ("y", "yes")


def _uv_tool_installed() -> bool:
    """예전 방식(uv tool install)으로 설치된 stoner 가 남아 있는지."""
    out = run(["uv", "tool", "list"]) if shutil.which("uv") else None
    return bool(out) and any(line.split()[:1] == ["stoner"] for line in out.splitlines())


def _rewrite_plists(old: Path, new: Path) -> None:
    """launchd 등록의 로그·report 경로를 새 데이터 폴더로 바꾸고 다시 불러옴."""
    def swap(v):
        if isinstance(v, str):
            return v.replace(str(old), str(new))
        if isinstance(v, list):
            return [swap(x) for x in v]
        if isinstance(v, dict):
            return {k: swap(x) for k, x in v.items()}
        return v
    for plist in install.LAUNCH_AGENTS.glob(PLIST_GLOB):
        if plist == install.herdr_plist_path():
            continue  # stoner 경로가 없고, 내리면 herdr 탭의 에이전트가 모두 꺼짐
        data = plistlib.loads(plist.read_bytes())
        plist.write_bytes(plistlib.dumps(swap(data)))
        domain = f"gui/{os.getuid()}"
        subprocess.run(["launchctl", "bootout", f"{domain}/{plist.stem}"], capture_output=True)
        install.bootstrap_agent(domain, plist.stem, plist)  # bootout 직후라 EIO(5) 가 날 수 있음 (#216)


def ensure_layout(dry_run: bool) -> None:
    """~/.stoner 구조 맞추기 (setup 이 부름, 여러 번 실행해도 같은 결과).
    예전 데이터(~/.local/share/stoner)를 ~/.stoner/data 로 옮기고, 예전 uv tool 설치를 지우고, 명령 링크와 소스 링크를 둠."""
    home = store.stoner_home()
    legacy, new = store.legacy_data_dir(), home / "data"
    if legacy.is_dir() and not new.exists() and not os.environ.get("STONER_DB"):
        if not sys.stdin.isatty() or _ask(t("예전 데이터 {old} 를 {new} 로 옮길까?", old=legacy, new=new), default=True):
            print(t("데이터 옮김: {old} → {new}", old=legacy, new=new))
            if not dry_run:
                new.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(legacy), str(new))
                _rewrite_plists(legacy, new)
    if distribution.brew_prefix():
        return
    if not in_home_venv():
        print(t("~/.stoner 설치가 아님 ({prefix}) → {src}/install.sh 로 설치하면 옮겨짐", prefix=sys.prefix, src=SRC))
        return
    if dry_run:
        return
    home.mkdir(parents=True, exist_ok=True)
    (home / store.HOME_MARKER).touch()
    src_link = home / "src"  # 소스 위치를 한곳에서 찾게 하는 링크 (따라가서 지우는 일 없게 링크만 다룸)
    if src_link.is_symlink() or not src_link.exists():
        src_link.unlink(missing_ok=True)
        src_link.symlink_to(SRC)
    if _uv_tool_installed():
        print(t("예전 설치 제거: uv tool uninstall stoner"))
        subprocess.run(["uv", "tool", "uninstall", "stoner"], capture_output=True)
    link, target = link_path(), venv_dir() / "bin" / "stoner"
    if link.exists() and not link.is_symlink():
        print(t("{link} 에 다른 파일이 있음 → 링크를 만들지 않음 (직접 확인 필요)", link=link))
    elif not (link.is_symlink() and link.resolve() == target.resolve()):
        link.parent.mkdir(parents=True, exist_ok=True)
        link.unlink(missing_ok=True)
        link.symlink_to(target)
        print(t("명령 링크: {link} → {target}", link=link, target=target))


def _brew_available(brew: str) -> bool:
    from urllib.request import Request, urlopen

    tap, _, name = distribution.BREW_FORMULA.rpartition("/")
    try:
        result = subprocess.run([brew, "--repository", tap], capture_output=True, text=True, timeout=10,
                                env={**os.environ, "HOMEBREW_NO_AUTO_UPDATE": "1"})
        repo = Path(result.stdout.strip())
        if result.returncode == 0 and repo.is_absolute() and (repo / "Formula" / f"{name}.rb").is_file():
            return True
        # Look up the file without loading formula code or adding a tap before confirmation.
        url = f"https://raw.githubusercontent.com/bitg4after/homebrew-tap/HEAD/Formula/{name}.rb"
        with urlopen(Request(url, method="HEAD"), timeout=5):
            return True
    except (OSError, subprocess.TimeoutExpired):
        return False


def _bootstrap(domain: str, label: str, plist: Path) -> None:
    """launchd 재등록 (install.bootstrap_agent 의 재시도·이미 올라옴 처리). 끝내 실패하면 CalledProcessError."""
    r = install.bootstrap_agent(domain, label, plist, launchctl="/bin/launchctl")
    if r.returncode:
        raise subprocess.CalledProcessError(r.returncode, r.args, r.stdout, r.stderr)


def _ensure_listen() -> None:
    """update 가 성공하든 실패하든 끝에 listen 이 반드시 떠 있게: listen 이 설치돼 있는데(plist) 지금 안 올라와 있으면
    올림 (EIO 재시도·이미 올라옴은 성공). update 전에 내려가 있던 경우도 포함 — 설치된 listen 은 늘 떠 있어야 함."""
    if sys.platform != "darwin":
        return
    domain = f"gui/{os.getuid()}"
    plist = install.LAUNCH_AGENTS / f"{install.LISTEN_LABEL}.plist"
    if not plist.is_file():
        return
    try:
        if not install.agent_loaded(domain, install.LISTEN_LABEL, "/bin/launchctl"):
            _bootstrap(domain, install.LISTEN_LABEL, plist)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(t("listen 을 다시 올리지 못함: {error} — `stoner install-listen` 으로 다시 등록", error=exc),
              file=sys.stderr)


def _restore_listen(domain: str, channel: str, limit: float) -> None:
    """The previous plist and keg links are back. A loaded job can still be running the failed keg."""
    try:
        loaded, pid = install._listen_status(f"{domain}/{install.LISTEN_LABEL}", channel, launchctl="/bin/launchctl")
        install._start_listen(domain, channel, pid, kick=loaded, launchctl="/bin/launchctl", limit=limit)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        install._listen_failure(channel, exc)
    else:
        print(t("이전 listen 다시 시작 확인"), file=sys.stderr)


def _restore(action, *args, **kwargs) -> None:
    try:
        action(*args, **kwargs)
    except (OSError, subprocess.SubprocessError) as exc:
        print(t("이전 등록 복구 실패: {error}", error=exc), file=sys.stderr)


def _save_path(rollback: ExitStack, path: Path, *, follow_link: bool = True) -> None:
    if not follow_link and path.is_symlink():
        target = path.readlink()

        def restore_link():
            if not path.is_symlink() or path.readlink() != target:
                with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
                    replacement = Path(tmp) / path.name
                    replacement.symlink_to(target)
                    replacement.replace(path)

        rollback.callback(_restore, restore_link)
        return
    if follow_link:
        path = path.resolve()
    if path.is_file():
        before = path.read_bytes()
        mode = path.stat().st_mode

        def restore_file():
            if not path.exists() or path.read_bytes() != before:
                path.write_bytes(before)
                path.chmod(mode)

        rollback.callback(_restore, restore_file)
    elif not path.exists():
        rollback.callback(_restore, path.unlink, True)


def _brew_registrations(exe: Path, env: dict[str, str], rollback: ExitStack) -> None:
    home = Path.home()
    claude_home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home).expanduser()
    claude_config = claude_home / ".claude.json"
    codex = codex_config.config_path()
    for path in (claude_config, codex, *(target[0] for target in hooks_install.TARGETS.values())):
        _save_path(rollback, path)
    for path in install.SKILL_TARGETS:
        _save_path(rollback, path, follow_link=False)
    for args in (["install-hooks"], ["install-mcp", "--no-codex-approve"], ["install-skill"]):
        subprocess.run([str(exe), *args], stdin=subprocess.DEVNULL, cwd=home, env=env, check=True)

    # Some older install-mcp commands report failures without returning a nonzero exit status.
    native = exe.parent.parent / "libexec/bin/stoner-mcp"
    commands = [(str(exe), ["mcp"]), (str(native), [])]
    if shutil.which("claude"):
        config = json.loads(claude_config.read_text()) if claude_config.exists() else {}
        server = config.get("mcpServers", {}).get("stoner", {})
        if (server.get("command"), server.get("args", [])) not in commands:
            raise ValueError(f"{claude_config}: stoner MCP")
    if codex.exists() or shutil.which("codex"):
        server = install._codex_server(codex_config.parse(codex_config.read(codex) or "")) or {}
        if (server.get("command"), server.get("args", [])) not in commands:
            raise ValueError(f"{codex}: stoner MCP")


def _brew_launch_agents(exe: Path, paths: dict[str, str], rollback: ExitStack, restart: ExitStack, listen: ExitStack) -> None:
    if sys.platform != "darwin":
        return
    domain = f"gui/{os.getuid()}"
    # Handle listen last so other agents cannot consume its recovery window.
    for label in (install.LABEL, install.WATCHDOG_LABEL, install.REMINDERS_LABEL,
                  install.report_label("daily"), install.report_label("weekly"), install.LISTEN_LABEL):
        plist = install.LAUNCH_AGENTS / f"{label}.plist"
        if not plist.is_file():
            continue
        if label == install.LISTEN_LABEL:
            channel = install.listen_plist_channel()
            if channel not in channels.NAMES:
                print(t("경고: 채널을 읽을 수 없어 listen 확인을 건너뜀 ({plist})", plist=plist), file=sys.stderr)
                continue
        before = plist.read_bytes()
        data = plistlib.loads(before)
        args = data["ProgramArguments"]
        service = f"{domain}/{label}"
        args[0] = str(exe)
        if "Program" in data:
            data["Program"] = str(exe)
        env = data.setdefault("EnvironmentVariables", {})
        if "PATH" in env:
            dirs = env["PATH"].split(os.pathsep)
            env["PATH"] = os.pathsep.join(dict.fromkeys([str(exe.parent), *dirs]))
        for key, value in paths.items():
            env.setdefault(key, value)
        if label == install.LISTEN_LABEL:
            data.setdefault("ProcessType", install.LISTEN_PROCESS_TYPE)  # 예전 등록에는 없음. 직접 고른 값은 둠
            limit = time.monotonic() + 2 * install.LISTEN_READY_SEC
            # The updater still imports the previous keg. Ask the newly linked Python what listen will load.
            python = exe.parents[1] / "libexec/bin/python"
            expected = json.loads(subprocess.check_output(
                [str(python), "-I", "-c", "import json; from stoner.install import code_identity; print(json.dumps(code_identity()))"],
                text=True, timeout=10))
            loaded, old_pid = install._listen_status(service, channel, launchctl="/bin/launchctl")
            listen.pop_all()  # Replace the early-failure registration check with a verified restart.
            restart.callback(_restore_listen, domain, channel, limit)
        else:
            loaded = subprocess.run(["/bin/launchctl", "print", service], capture_output=True).returncode == 0
        changed = data != plistlib.loads(before)
        if changed:
            if loaded:
                if label == install.LISTEN_LABEL:
                    subprocess.run(["/bin/launchctl", "bootout", service], check=True, timeout=10)
                else:
                    subprocess.run(["/bin/launchctl", "bootout", service], check=True)
                    restart.callback(_restore, _bootstrap, domain, label, plist)
            rollback.callback(_restore, plist.write_bytes, before)
            plist.write_bytes(plistlib.dumps(data))
        if label == install.LISTEN_LABEL:
            # Keep an unchanged registration, but verify even a previously unloaded job.
            if changed or not loaded:
                rollback.callback(_restore, subprocess.run, ["/bin/launchctl", "bootout", service], capture_output=True, timeout=10)
            # Leave 35s for rollback, including launchd’s 30s throttle on a quick restart.
            install._start_listen(domain, channel, old_pid, kick=loaded and not changed,
                                  expected=expected, launchctl="/bin/launchctl", limit=limit - 35)
        elif changed and loaded:
            _bootstrap(domain, label, plist)
            rollback.callback(_restore, subprocess.run, ["/bin/launchctl", "bootout", service], check=True)


def _save_brew_links(rollback: ExitStack, opt: Path) -> None:
    root = opt.parents[1]
    for path in (opt, *(root / entry / opt.name for entry in ("bin", "share", "var/homebrew/linked"))):
        if path.is_symlink() or not path.exists():
            _save_path(rollback, path, follow_link=False)


def _brew_install(brew: str, env: dict[str, str], paths: dict[str, str]) -> Path:
    root = Path(subprocess.check_output([brew, "--prefix"], text=True, env=env).strip())
    if not root.is_absolute():
        raise ValueError(root)
    opt = root / "opt" / distribution.BREW_FORMULA.rsplit("/", 1)[1]
    target = distribution.brew_paths_file()
    with ExitStack() as rollback:
        _save_brew_links(rollback, opt)
        _save_path(rollback, target, follow_link=False)
        if paths:
            # The public CLI can become visible while brew is running.
            with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
                pending = Path(tmp) / target.name
                pending.touch(mode=0o600)
                pending.write_text(json.dumps(paths) + "\n")
                pending.replace(target)
        else:
            target.unlink(missing_ok=True)
        subprocess.run([brew, "install", distribution.BREW_FORMULA], check=True, env=env)
        if paths:
            probe = subprocess.run([str(opt / "libexec/bin/python"), "-I", "-c",
                                    "from stoner.distribution import brew_data_path"], capture_output=True)
            if probe.returncode:
                raise ValueError(t("설치된 Homebrew 버전은 사용자 지정 데이터 경로 전환을 지원하지 않음"))
        # Once a compatible package is visible on PATH, keep its data paths even
        # if refreshing integrations fails and those registrations roll back.
        rollback.pop_all()
    return opt


def _brew_update(brew: str, prefix: Path | None) -> int:
    migrating = prefix is None
    operation = "install" if migrating else "upgrade"
    command = t("{command} 실행 및 hook·MCP·스킬·launchd 등록 갱신",
                command=f"brew {operation} {distribution.BREW_FORMULA}")
    # 사람이 자기 터미널에서 직접 친 update 는 그 자체가 승인 → 숫자를 다시 묻지 않음 (2026-12-09 사용자 요청).
    # 에이전트 세션(표지 환경 변수)·터미널 아닌 곳에서는 지금처럼 거부.
    if not guard_exception.person_at_terminal():
        print(t("Homebrew 변경 취소: stoner update 는 사용자 터미널에서 직접 실행 ({reason})",
                reason=guard_exception.blocker() or "-"), file=sys.stderr)
        return 1
    print(command)
    return _brew_update_locked(brew, prefix, migrating)


def _brew_update_locked(brew: str, prefix: Path | None, migrating: bool) -> int:
    lock_dir = Path.home() / ".stoner"
    try:
        lock_dir.mkdir(mode=0o700, exist_ok=True)
        # On failure restore files and Homebrew links before bootstrapping any previous jobs.
        with (lock_dir / "homebrew-update.lock").open("a") as lock, ExitStack() as restart, ExitStack() as rollback:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print(t("Homebrew 업데이트가 이미 진행 중"), file=sys.stderr)
                return 1
            listen = restart.enter_context(ExitStack())
            listen.callback(_ensure_listen)  # On failure, check after rollback and before releasing the lock.
            paths = {}
            if os.environ.get("STONER_HOME") or store.stoner_home() != lock_dir:
                paths["STONER_HOME"] = str(store.stoner_home().resolve())
            if os.environ.get("STONER_DB"):
                paths["STONER_DB"] = str(store.db_path().resolve())
            # Keep the previous keg available for the restored links.
            brew_env = {**os.environ, "HOMEBREW_NO_INSTALL_CLEANUP": "1"}
            if prefix is None:
                prefix = _brew_install(brew, brew_env, paths)
            else:
                _save_brew_links(rollback, prefix)
                subprocess.run([brew, "upgrade", distribution.BREW_FORMULA], check=True, env=brew_env)
            exe = prefix / "bin/stoner"
            env = {**os.environ, **paths}
            _brew_registrations(exe, env, rollback)
            _brew_launch_agents(exe, paths, rollback, restart, listen)
            link = link_path()
            if migrating and link.is_symlink() and link.resolve() == (venv_dir() / "bin/stoner").resolve():
                link.unlink()
            rollback.pop_all()
            restart.pop_all()
    except (OSError, ValueError, KeyError, IndexError, TypeError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        print(t("Homebrew 업데이트 실패: {error}", error=exc), file=sys.stderr)
        return 1

    print(t("Homebrew 전환 완료" if migrating else "Homebrew 업데이트 완료"))
    command = shutil.which("stoner")
    if not command or Path(command).resolve() != exe.resolve():
        print(t("PATH 에서 {exe} 를 먼저 사용", exe=exe))
    print(t("hook·주기 sync 는 새 코드를 사용함. 실행 중인 Claude Code 에서는 /mcp → stoner → Reconnect, 등록 경로가 바뀌었거나 다른 에이전트면 세션을 다시 시작"))
    subprocess.run([str(exe), "doctor", "--compact"], stdin=subprocess.DEVNULL, env=env)
    return 0


def update() -> int:
    """소스가 git checkout 이면 git pull --ff-only, 의존성이 바뀌었으면 다시 설치, 등록 상태를 새 코드로 다시 맞춤.
    예전 uv tool 설치면 install.sh 로 ~/.stoner 구조로 옮김."""
    prefix = distribution.brew_prefix()
    brew = distribution.brew_command(prefix)
    if prefix:
        if brew is None:
            print(t("Homebrew 업데이트 실패: {error}", error="brew"), file=sys.stderr)
            return 1
        return _brew_update(brew, prefix)
    if _git("rev-parse", "--git-dir") is None:
        print(t("{src} 는 git checkout 이 아님 → 소스를 새로 받은 뒤 install.sh 실행", src=SRC))
        return 1
    if brew and userrun.at_terminal() and _brew_available(brew):
        if _ask(t("{formula} 로 옮길까?", formula=distribution.BREW_FORMULA)):
            return _brew_update(brew, None)
    branch = _git("rev-parse", "--abbrev-ref", "HEAD")
    upstream = _git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if not upstream:
        print(t("{branch} 브랜치에 upstream 이 없음 → git -C {src} branch -u origin/<브랜치> 후 다시 실행", branch=branch, src=SRC))
        return 1
    print(t("소스: {src} ({branch} ← {upstream})", src=SRC, branch=branch, upstream=upstream))
    if top := vendored_top():
        print(t("소스가 다른 레포({top})의 하위 폴더임 → 독립 stoner 레포로 옮기려면: stoner update --source {url}",
                top=top, url=STANDALONE_URL))
    conn = store.connect()
    before, why = fetch_update(conn)
    conn.close()
    if not before:
        print(why)
        return 1
    # 소스가 큰 레포의 하위 폴더일 수 있음 (예: packages/stoner). 받기는 레포 전체, 변경 표시는 이 폴더만
    after = _git("rev-parse", "HEAD")
    changes = (_git("log", "--oneline", f"{before}..{after}", "--", ".") or "").splitlines()
    if not in_home_venv():
        print(t("~/.stoner 구조로 옮김: install.sh 실행"))
        return subprocess.run(["sh", str(SRC / "install.sh")]).returncode
    from stoner import updates
    conn = store.connect()
    updates.mark_updated(conn, time.time())  # 받았으니 알림을 지움 (다음 확인은 하루 뒤)
    conn.close()
    if not changes:
        if install.listen_plist_path().is_file() and install._running_problems() and not install.restart_listen():
            return 1
        print(t("이미 최신"))
        return 0
    print(t("받은 변경 {n}개", n=len(changes)))
    for line in changes[:20]:
        print("  " + line)
    deps = subprocess.run(["git", "-C", str(SRC), "diff", "--quiet", before, after, "--", "pyproject.toml", "uv.lock"])
    if deps.returncode == 1 and shutil.which("uv"):
        print(t("의존성이 바뀜 → 다시 설치"))
        subprocess.run(["uv", "pip", "install", "--quiet", "--python", sys.executable, "-e", str(SRC)])
    print(t("hook·MCP·스킬·스캐너 다시 확인"))
    # 새 코드로 돌리려고 새 프로세스에서 실행 (DB 마이그레이션도 그때 맞춰짐)
    # Rust 바이너리는 소스가 바뀌었을 때만 다시 빌드됨. update 중에는 Rust 설치를 묻지 않음.
    # 먼저 빌드해야 MCP 등록 명령(stoner-mcp 유무)이 맞음. 예전 Python 전용 hook·MCP 명령도 여기서 새 모양으로 바뀜
    # 받은 코드를 스키마 기준으로 남김 (이 프로세스는 옛 코드라 새 프로세스로). 옛 프로세스가 버전을 되돌리지 않게 함
    subprocess.run([sys.executable, "-c", "from stoner import store; store.connect(own_schema=True).close()"])
    for sub in (["install-scanner", "--no-rust-install"], ["install-hooks"], ["install-mcp", "--no-codex-approve"],
                ["install-skill"]):
        subprocess.run(_stoner() + sub)
    if install.listen_plist_path().exists():  # 떠 있는 listen 은 예전 코드를 계속 씀
        if not install.restart_listen():
            return 1
    print(t("hook·주기 sync 는 새 코드를 사용함. 실행 중인 Claude Code 에서는 /mcp → stoner → Reconnect, 등록 경로가 바뀌었거나 다른 에이전트면 세션을 다시 시작"))
    # 이 프로세스는 옛 코드라 목록도 새 프로세스에서 (listen 은 방금 다시 띄워서 빠짐)
    subprocess.run([sys.executable, "-c", "from stoner import stale, store\n"
                    "for line in stale.report(store.connect()): print(line)"])
    subprocess.run(_stoner() + ["doctor", "--compact"], stdin=subprocess.DEVNULL)
    return 0


def vendored_top() -> Path | None:
    """소스가 다른 레포 안에 복사해 둔 사본(레포 루트가 소스 폴더보다 위)이면 그 레포 루트."""
    top = _git("rev-parse", "--show-toplevel")
    return Path(top) if top and Path(top).resolve() != SRC.resolve() else None


def _same_url(a: str, b: str) -> bool:
    def norm(u: str) -> str:
        u = u.strip().rstrip("/")
        return u[:-4] if u.endswith(".git") else u
    return norm(a) == norm(b)


def _is_source(path: Path) -> bool:
    pyproject = path / "pyproject.toml"
    return ((path / "install.sh").is_file() and (path / "src/stoner/__init__.py").is_file()
            and pyproject.is_file() and 'name = "stoner"' in pyproject.read_text())


def switch_source(source: str, dest: str | None = None) -> int:
    """다른 소스로 옮겨 설치 (stoner update --source). source 가 로컬 폴더면 그대로, 아니면 git URL 로 보고 dest(기본 ~/stoner)에 clone.
    dest 가 이미 있으면 같은 URL 의 깨끗한 clone 일 때만 받아(ff) 씀. 새 소스의 install.sh 를 실행해 ~/.stoner/venv 를 다시 설치하고
    ~/.stoner/src·스킬 링크를 새 소스로 바꿈 (setup). 데이터·설정은 그대로. 옛 소스 경로는 설정 previous_source 에 남김.
    다른 곳의 코드를 실행하고 stoner(hook·guard) 자체를 바꿔 끼우므로 터미널에서 사람이 확인할 때만 진행 (받기 전에 물음)."""
    if distribution.brew_prefix():
        from stoner import updates
        print(updates.brew_update_message())
        return 1
    if not sys.stdin.isatty():
        print(t("--source 는 다른 곳의 install.sh 를 실행함 → 터미널에서 직접 실행해 확인해 주세요"))
        return 1
    local = Path(source).expanduser()
    is_url = not local.is_dir()
    new = local.resolve() if not is_url else (Path(dest).expanduser() if dest else Path.home() / "stoner").resolve()
    reuse = False
    if is_url and new.exists():
        origin = run(["git", "-C", str(new), "remote", "get-url", "origin"])
        if not origin or not _same_url(origin, source):
            print(t("{path} 가 이미 있는데 {url} 의 clone 이 아님 → --dir 로 다른 폴더를 주거나 직접 확인", path=new, url=source))
            return 1
        if run(["git", "-C", str(new), "status", "--porcelain"]):
            print(t("{path} 에 커밋 안 한 변경이 있음 → 정리한 뒤 다시 실행", path=new))
            return 1
        reuse = True
    if not is_url and not _is_source(new):
        print(t("{path} 는 stoner 소스가 아님 (install.sh·pyproject.toml·src/stoner 필요)", path=new))
        return 1
    if new == SRC.resolve():
        print(t("이미 이 소스로 설치됨: {path}", path=new))
        return 0
    print(t("소스 옮기기: {old} → {new}", old=SRC, new=new))
    if is_url:
        print(t("  {url} 에서 받음 ({how})", url=source, how=t("이미 있는 clone 을 최신으로") if reuse else t("새로 clone")))
    print(t("  데이터(~/.stoner/data)·설정·hook·MCP·launchd 는 그대로 쓰고, 실행 환경만 새 소스로 다시 설치함"))
    print(t("  되돌리기: sh {old}/install.sh", old=SRC))
    if input(t("옮길까? [y/N] ")).strip().lower() != "y":
        print(t("옮기지 않음"))
        return 1
    if reuse:
        if subprocess.run(["git", "-C", str(new), "pull", "--ff-only", "--quiet"]).returncode != 0:
            print(t("최신으로 받지 못함 (git -C {path} pull --ff-only) → 직접 확인", path=new))
            return 1
    elif is_url:
        if subprocess.run(["git", "clone", "--quiet", "--", source, str(new)]).returncode != 0:
            print(t("받기 실패: git clone {url} {path}", url=source, path=new))
            return 1
    if not _is_source(new):
        print(t("{path} 는 stoner 소스가 아님 (install.sh·pyproject.toml·src/stoner 필요)", path=new))
        if is_url and not reuse:
            shutil.rmtree(new)  # 방금 받은 것만 지움
        return 1
    commit = run(["git", "-C", str(new), "log", "-1", "--format=%h %s"])
    if commit:
        print(t("  설치할 커밋: {commit}", commit=commit))
    conn = store.connect()
    store.set_setting(conn, PREVIOUS_SOURCE, str(SRC))
    conn.commit()
    conn.close()
    return subprocess.run(["sh", str(new / "install.sh")]).returncode


def uninstall(yes: bool, keep_data: bool, dry_run: bool) -> int:
    """에이전트 설정의 stoner 항목·launchd·명령 링크 해제 → (확인 후) 데이터 삭제 → ~/.stoner 삭제. 소스 폴더는 남김.
    STONER_DB 로 옮긴 DB 는 지우지 않고 경로만 알려 줌."""
    home, data = store.stoner_home(), store.data_dir()
    custom_db = os.environ.get("STONER_DB")
    brewed = distribution.brew_prefix() is not None
    print(f"[{t('지울 항목')}]")
    for line in ("- hook (Claude ~/.claude/settings.json · Codex ~/.codex/hooks.json 의 stoner 항목만)",
                 "- cmux 자동 승인 규칙 (~/.claude/settings.json permissions.allow 의 stoner 가 넣은 cmux 규칙)",
                 "- MCP 서버 등록 (Claude user scope · Codex config.toml)",
                 "- 스킬 링크 (~/.claude/skills/stoner · ~/.codex/skills/stoner)", "- 주기 sync·자동 report (launchd)",
                 "- Slack 키체인 항목 (있으면 따로 물음)"):
        print("  " + t(line))
    if not brewed:
        print("  " + t("- 명령 링크 ~/.local/bin/stoner"))
        print("  " + t("- {home} (실행 환경·Rust 바이너리·소스 링크, Rust 자체는 남김)", home=home))
    if data.exists():
        print("  " + t("- 데이터 폴더 {path} 는 남김" if keep_data else "- 데이터 폴더 {path} (DB·report·로그·설정 백업) — 따로 물음",
                       path=data))
    print()
    if not yes and not dry_run:
        if not sys.stdin.isatty():
            print(t("터미널이 아니면 --yes 로 확인 필요"))
            return 1
        if not _ask(t("위 항목을 지울까?")):
            print(t("취소함"))
            return 1
    hooks_install.uninstall(dry_run)
    hooks_install.uninstall_cmux_permissions(dry_run)
    install.uninstall_mcp(dry_run)
    install.uninstall_skill(dry_run)
    install.uninstall_schedules(dry_run)
    from stoner.channels.slack import cli as slack_cli
    slack_cli.uninstall(yes, dry_run, _ask)
    # 예전 버전이 설정 파일 옆에 남긴 백업. 지금은 데이터 폴더 backups/ 에 남김
    from stoner import codex_config
    legacy = [p.with_name(p.name + ".bak-stoner") for p in
              [path for path, _e, _a in hooks_install.TARGETS.values()] + [codex_config.config_path()]]
    link = link_path()
    ours = not brewed and link.is_symlink() and (home in link.resolve().parents or "uv/tools/stoner" in str(link.resolve()))
    for path in [p for p in legacy if p.exists()] + ([link] if ours else []):
        print(t("제거: {path}", path=path))
        if not dry_run:
            path.unlink()
    if data.exists() and not keep_data:
        drop = yes or (not dry_run and sys.stdin.isatty() and _ask(t(
            "데이터 폴더 {path} 도 지울까? (세션·작업 기록·메모·report 모두 사라지고 되돌릴 수 없음)", path=data)))
        if drop and not dry_run:
            shutil.rmtree(data)
        print(t("데이터 폴더 삭제: {path}" if drop else "데이터 폴더 남김: {path}", path=data))
    if custom_db and Path(custom_db).expanduser().resolve().parent != data.resolve():
        print(t("STONER_DB({path}) 는 기본 위치가 아니라 지우지 않음", path=custom_db))
    print(t("실행 중인 에이전트 세션은 다시 시작해야 hook·MCP 가 빠짐"))
    if brewed:
        print(t("Homebrew 패키지 제거: {command}", command=f"brew uninstall {distribution.BREW_FORMULA}"))
        return 0
    print(t("소스 폴더는 남겨 둠: {src}", src=SRC))
    uv_tool = _uv_tool_installed()
    if dry_run:
        print(t("제거: {path}", path=home))
        return 0
    if uv_tool:
        print(t("예전 설치 제거: uv tool uninstall stoner"))
        subprocess.run(["uv", "tool", "uninstall", "stoner"], capture_output=True)
    # 마지막 단계: 지금 도는 이 프로그램의 실행 환경(~/.stoner/venv)을 지우므로 이후엔 새 모듈을 불러오지 않음
    (home / "src").unlink(missing_ok=True)  # 링크만 지움 (소스는 그대로)
    (home / store.HOME_MARKER).unlink(missing_ok=True)
    shutil.rmtree(home / "venv", ignore_errors=True)
    if home.is_dir() and not any(home.iterdir()):
        home.rmdir()
    print(t("제거: {path}", path=home) if not home.exists() else t("남김 (안에 다른 파일 있음): {path}", path=home))
    return 0
