"""권한 생략(bypassPermissions) 작업 세션의 guard 추가 규칙 (worker_permission_bypass_dirs, PR #230 리뷰).

확인 창이 없는 세션은 Claude Code 자체 확인이 막던 것도 그대로 실행되므로, 'PR 까지 자율' 범위를 넘는 것을 거부함:
  1. 작업 폴더 밖 쓰기·삭제: 파일 도구(Write·Edit…)의 경로, Bash 리다이렉트·rm·mv·cp·sed -i·tee 등의 대상, git -C <밖>
  2. 에이전트 지시·설정(~/.claude·~/.codex·셸 rc·.git/hooks 등)·stoner 설치 폴더 쓰기 — 작업 폴더 안이어도
  3. gh pr merge·릴리스·저장소 삭제, 기본 브랜치(main·master·origin/HEAD) push, 강제 push·원격 브랜치 삭제
  4. gh api 원격 쓰기 (GET 이 아닌 메서드, 필드·--input 이 있어 기본 POST 가 되는 호출, graphql mutation)
  5. git config --global/--system 쓰기, curl·wget·tar·unzip 이 작업 폴더 밖에 파일을 쓰는 호출
비밀값 읽기는 guard.decide 판정을 그대로 씀. 작업 폴더 = 세션 worktree 기록 + 세션 cwd. 임시 폴더·/dev 는 허용.
"""
import os
import re
import subprocess
from pathlib import Path

from stoner import guard, i18n, shellscan

t = i18n.translator({
    "작업 폴더 밖 쓰기·삭제": "write or delete outside the work folder",
    "에이전트 지시·설정 파일 쓰기": "write to agent instruction/settings files",
    "stoner 설치 코드·실행 파일 쓰기": "write to the stoner install",
    "기본 브랜치 push": "push to the default branch",
    "강제 push·원격 브랜치 삭제": "force push or remote branch deletion",
    "merge·릴리스·저장소 변경": "merge, release or repository change",
    "명령을 해석하지 못해 쓰기 대상을 확인 못 함": "could not parse the command to check what it writes",
    "gh api 원격 쓰기": "remote write through gh api",
    "전역 git 설정 쓰기": "write to global git config",
})

PROTECTED_BRANCHES = frozenset({"main", "master"})
_WRAPPERS = frozenset({"sudo", "env", "command", "nohup", "nice", "time", "exec", "xargs"})
_ALL_ARGS = frozenset({"rm", "rmdir", "unlink", "shred", "touch", "truncate", "chmod", "chown", "chgrp", "mkdir", "tee"})
_DEST_ARG = frozenset({"cp", "ln", "install", "rsync"})
_GIT_READ = frozenset({"status", "log", "diff", "show", "rev-parse", "ls-files", "ls-remote", "blame", "grep", "describe",
                       "merge-base", "merge-tree", "cat-file", "fetch", "shortlog", "reflog", "rev-list", "for-each-ref",
                       "show-ref", "name-rev", "symbolic-ref", "help", "version"})
_GIT_VALUE_OPTS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"})
_WRITE_HINT = re.compile(guard._SHELL_WRITE.pattern + r"|\bgit\b|\bgh\b|\bdd\b|\bfind\b")
_GH_BLOCK = (("pr", "merge"), ("release", "create"), ("release", "delete"), ("release", "edit"), ("release", "upload"),
             ("repo", "delete"), ("repo", "archive"), ("repo", "rename"), ("repo", "edit"))


def _temp_dirs() -> list[Path]:
    dirs = [Path("/tmp"), Path("/private/tmp"), Path("/var/folders"), Path("/private/var/folders"), Path("/dev")]
    if tmp := os.environ.get("TMPDIR"):
        dirs.append(Path(tmp))
    return [d.resolve() if d.exists() else d for d in dirs]


def _target_reason(raw: str, path: Path, work_dirs: list[Path], session_id: str | None) -> str | None:
    if guard.instruction_path(path):
        return f"{t('에이전트 지시·설정 파일 쓰기')}: {raw}"
    if guard._install_path(path, raw):
        return f"{t('stoner 설치 코드·실행 파일 쓰기')}: {raw}"
    home = guard._home().resolve()
    temp = any(guard._under(path, d) for d in _temp_dirs()) and not guard._under(path, home)  # 시험 HOME 이 임시 폴더 안일 때도
    if temp or any(guard._under(path, d) for d in work_dirs) or guard._own_session_dir(path, session_id):
        return None
    return f"{t('작업 폴더 밖 쓰기·삭제')}: {raw}"


def _positional(args: list[str], value_opts: frozenset[str] = frozenset()) -> list[str]:
    out, skip, ended = [], False, False
    for a in args:
        if skip:
            skip = False
        elif ended or not a.startswith("-") or a == "-":
            out.append(a)
        elif a == "--":
            ended = True
        elif a in value_opts:
            skip = True
    return out


def _sed_files(args: list[str]) -> list[str] | None:
    """sed -i 의 대상 파일 (아니면 None)."""
    if not any(a == "--in-place" or a.startswith("--in-place=") or re.fullmatch(r"-[a-zA-Z]*i\S*", a) for a in args):
        return None
    files, script_given, skip = [], False, False
    for a in args:
        if skip:
            skip = False
        elif a in ("-e", "-f", "--expression", "--file"):
            script_given, skip = True, True
        elif a.startswith("-") and a != "-":
            continue
        else:
            files.append(a)
    return files if script_given else files[1:]


def _git_split(args: list[str]) -> tuple[list[str], str | None, list[str]]:
    """git 전역 옵션 → (-C 값들, 하위 명령, 나머지)."""
    dirs, i = [], 0
    while i < len(args):
        a = args[i]
        if a in _GIT_VALUE_OPTS:
            if a == "-C" and i + 1 < len(args):
                dirs.append(args[i + 1])
            i += 2
        elif a.startswith("-"):
            i += 1
        else:
            return dirs, a, args[i + 1:]
    return dirs, None, []


_GIT_CONFIG_READ = frozenset({"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--get-color", "--get-colorbool",
                              "-l", "--list", "--show-origin", "--show-scope", "--name-only"})


def _opts(args: list[str], value_short: str, value_long: frozenset[str]) -> tuple[list[tuple[str, str]], set[str]]:
    """옵션 → ([(옵션, 값)], 값 없는 옵션들). -o X·-oX·-sSLo X·--output X·--output=X 를 모두 읽음."""
    pairs, flags, i = [], set(), 0
    while i < len(args):
        a = args[i]
        if a == "--":
            break
        if a.startswith("--"):
            name, eq, value = a.partition("=")
            if name in value_long:
                if not eq:
                    i += 1
                    value = args[i] if i < len(args) else ""
                pairs.append((name, value))
            else:
                flags.add(name)
        elif a.startswith("-") and len(a) > 1:
            for j, ch in enumerate(a[1:]):
                if ch in value_short:
                    value = a[2 + j:]
                    if not value:
                        i += 1
                        value = args[i] if i < len(args) else ""
                    pairs.append(("-" + ch, value))
                    break
                flags.add("-" + ch)
        i += 1
    return pairs, flags


def _values(pairs: list[tuple[str, str]], *names: str) -> list[str]:
    return [v for k, v in pairs if k in names and v and v != "-"]


def _download_targets(name: str, args: list[str]) -> list[str]:
    """curl·wget·tar·unzip 가 쓰는 파일·폴더 (이름이 정해지지 않으면 현재 폴더 '.')."""
    if name == "curl":
        pairs, flags = _opts(args, "AbcCdDeEFHKmoPQrtTuUwxXyYz", frozenset({
            "--output", "--output-dir", "--dump-header", "--cookie-jar", "--trace", "--trace-ascii", "--stderr"}))
        targets = _values(pairs, "-o", "--output", "-D", "--dump-header", "-c", "--cookie-jar",
                          "--trace", "--trace-ascii", "--stderr")
        if flags & {"-O", "--remote-name", "--remote-name-all"}:
            targets += _values(pairs, "--output-dir") or ["."]
        return targets
    if name == "wget":
        pairs, _ = _opts(args, "aABDeiIlOoPQRtTUwXY", frozenset({
            "--output-document", "--directory-prefix", "--output-file", "--append-output"}))
        targets = _values(pairs, "-o", "--output-file", "-a", "--append-output")
        documents = _values(pairs, "-O", "--output-document")
        if not documents and not any(k in ("-O", "--output-document") for k, _ in pairs):  # -O - 는 화면으로
            documents = _values(pairs, "-P", "--directory-prefix") or ["."]
        return targets + documents
    if name in ("tar", "gtar", "bsdtar"):
        if args and not args[0].startswith("-"):  # 옛 형식 'xzf a.tgz' → -x -z -f a.tgz
            rest, expanded = list(args[1:]), []
            for ch in args[0]:
                expanded.append("-" + ch)
                if ch in "fCbT" and rest:
                    expanded.append(rest.pop(0))
            args = expanded + rest
        pairs, flags = _opts(args, "bCfFgIKLNTVX", frozenset({"--directory", "--file"}))
        if flags & {"-x", "--extract", "--get"}:
            if flags & {"-O", "--to-stdout"}:
                return []
            return _values(pairs, "-C", "--directory") or ["."]
        if flags & {"-c", "-r", "-u", "--create", "--append", "--update"}:
            return _values(pairs, "-f", "--file")
        return []
    if name == "unzip":
        pairs, flags = _opts(args, "dPx", frozenset())
        if flags & {"-l", "-t", "-p", "-v", "-Z", "-z"}:  # 목록·검사·화면 출력
            return []
        return _values(pairs, "-d") or ["."]
    return []


def _gh_api_reason(args: list[str], pos: list[str]) -> str | None:
    """gh api 원격 쓰기 거부 이유. GET(명시하거나 필드 없는 기본값)과 mutation 없는 graphql 조회만 허용."""
    pairs, _ = _opts(args, "XfFHqtp", frozenset({"--method", "--field", "--raw-field", "--input", "--header", "--jq",
                                                 "--template", "--preview", "--hostname", "--cache"}))
    endpoint = pos[1] if len(pos) > 1 else ""
    fields = [v for k, v in pairs if k in ("-f", "-F", "--field", "--raw-field")]
    has_input = any(k == "--input" for k, _ in pairs)
    label = f"{t('gh api 원격 쓰기')}: gh api {endpoint}"
    if endpoint.strip("/") == "graphql":  # graphql 은 늘 POST. 조회만 허용 (파일로 넘긴 질의는 확인 못 함)
        if has_input or any(re.search(r"\bmutation\b", v, re.I) or v.partition("=")[2].startswith("@") for v in fields):
            return label
        return None
    methods = [v.upper() for k, v in pairs if k in ("-X", "--method")]
    method = methods[-1] if methods else ("POST" if fields or has_input else "GET")
    return None if method in ("GET", "HEAD") else label


def _git(cwd: str | None, *rest: str) -> str:
    try:
        out = subprocess.run(["git", *(["-C", cwd] if cwd else []), *rest], capture_output=True, text=True, timeout=2)
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _protected(cwd: str | None) -> set[str]:
    names = set(PROTECTED_BRANCHES)
    if head := _git(cwd, "symbolic-ref", "--short", "refs/remotes/origin/HEAD"):
        names.add(head.split("/", 1)[-1])
    return names


def _push_reason(args: list[str], cwd: str | None) -> str | None:
    for a in args:
        if a in ("--force", "--mirror", "--delete", "--prune", "--all") or a.startswith("--force-with-lease") \
                or re.fullmatch(r"-[a-zA-Z]*[fd][a-zA-Z]*", a):
            return f"{t('강제 push·원격 브랜치 삭제')}: git push {a}"
    refspecs = _positional(args, frozenset({"-o", "--push-option", "--repo", "--receive-pack", "--exec"}))[1:]
    protected = _protected(cwd)
    if not refspecs:
        refspecs = ["HEAD"]
    for spec in refspecs:
        if spec.startswith(("+", ":")):
            return f"{t('강제 push·원격 브랜치 삭제')}: git push {spec}"
        dst = spec.split(":", 1)[-1].removeprefix("refs/heads/")
        if dst == "HEAD":
            dst = _git(cwd, "rev-parse", "--abbrev-ref", "HEAD") or "HEAD"
        if dst in protected:
            return f"{t('기본 브랜치 push')}: {spec}"
    return None


def _command_reason(argv: list[str], redirects: list, cwd: str | None, work_dirs, session_id) -> tuple[str | None, str | None]:
    """(거부 이유, 바뀐 cwd)."""
    def check(raws, base=None):
        for raw in raws:
            if raw and (r := _target_reason(raw, guard._norm(raw, base or cwd), work_dirs, session_id)):
                return r
        return None
    if r := check([dst for op, dst in redirects if ">" in op and not re.fullmatch(r"&?-?\d*-?", dst or "")]):
        return r, cwd
    i = 0
    while i < len(argv) and (argv[i].rsplit("/", 1)[-1] in _WRAPPERS or argv[i].startswith("-") or re.match(r"[A-Za-z_]\w*=", argv[i])):
        i += 1
    if i >= len(argv):
        return None, cwd
    name, args = argv[i].rsplit("/", 1)[-1], argv[i + 1:]
    if name in ("cd", "pushd"):
        dest = _positional(args)
        return None, str(guard._norm(dest[0], cwd)) if dest else str(guard._home())
    if name in _ALL_ARGS:
        return check(_positional(args, frozenset({"-m", "--mode"}))), cwd
    if name == "mv":
        return check(_positional(args, frozenset({"-t", "--target-directory", "-S", "--suffix"}))), cwd
    if name in _DEST_ARG:
        pos = _positional(args, frozenset({"-t", "--target-directory", "-S", "--suffix", "-m", "--mode", "-e"}))
        targets = [args[k + 1] for k, a in enumerate(args[:-1]) if a in ("-t", "--target-directory")] or pos[-1:]
        return check(targets), cwd
    if name in ("sed", "gsed", "perl") and (files := _sed_files(args)) is not None:
        return check(files), cwd
    if name == "dd":
        return check([a[3:] for a in args if a.startswith("of=")]), cwd
    if name == "find" and ("-delete" in args or any(a in ("-exec", "-execdir", "-ok") for a in args)):
        return check(_positional(args[:next((k for k, a in enumerate(args) if a.startswith("-")), len(args))])), cwd
    if name == "git":
        dirs, sub, rest = _git_split(args)
        git_cwd = str(guard._norm(dirs[-1], cwd)) if dirs else cwd
        if dirs and sub not in _GIT_READ and (r := check(dirs)):
            return r, cwd
        if sub == "push":
            return _push_reason(rest, git_cwd), cwd
        if sub == "config" and {"--global", "--system"} & set(rest) and not _GIT_CONFIG_READ & set(rest):
            return f"{t('전역 git 설정 쓰기')}: git config {' '.join(rest)[:60]}", cwd  # core.hooksPath 주입 등
        if sub == "config" and (files := _values(_opts(rest, "f", frozenset({"--file"}))[0], "-f", "--file")) \
                and not _GIT_CONFIG_READ & set(rest):
            return check(files, git_cwd), cwd
        return None, cwd
    if name in ("curl", "wget", "tar", "gtar", "bsdtar", "unzip") and (targets := _download_targets(name, args)):
        return check(targets), cwd
    if name == "gh":
        pos = _positional(args, frozenset({"-R", "--repo", "-X", "--method", "-H", "--header", "-f", "-F", "--field",
                                           "--raw-field", "--jq", "-q", "--template", "-t", "-b", "--body"}))
        if tuple(pos[:2]) in _GH_BLOCK:
            return f"{t('merge·릴리스·저장소 변경')}: gh {' '.join(pos[:2])}", cwd
        if pos[:1] == ["api"]:
            return _gh_api_reason(args, pos), cwd
    return None, cwd


def _bash_reason(command: str, cwd: str | None, work_dirs, session_id, depth: int = 0) -> str | None:
    parsed = shellscan.parse(command)
    if parsed.incomplete and _WRITE_HINT.search(command):
        return f"{t('명령을 해석하지 못해 쓰기 대상을 확인 못 함')}: {command.strip()[:80]}"
    for c in parsed.commands:
        reason, cwd = _command_reason(list(c.argv), list(c.redirections), cwd, work_dirs, session_id)
        if reason:
            return reason
    nested = guard._nested_scripts(command)
    if nested is None:
        return f"{t('명령을 해석하지 못해 쓰기 대상을 확인 못 함')}: {command.strip()[:80]}"
    if depth < guard.MAX_SHELL_DEPTH:
        for script in nested:
            if r := _bash_reason(script, cwd, work_dirs, session_id, depth + 1):
                return r
    return None


def reason(tool: str, tool_input, cwd: str | None, session_id: str | None, work_dirs: list[Path]) -> str | None:
    """권한 생략 세션에서 거부할 이유 (없으면 None)."""
    if not isinstance(tool_input, dict):
        return None
    verdict = guard.decide(tool, tool_input, cwd)
    if verdict and verdict[0] == guard.DENY and verdict[1].startswith(guard.t("비밀값 읽기")):
        return verdict[1]
    work = [d.resolve() if d.exists() else d for d in work_dirs]
    if tool in guard._WRITE_TOOLS:
        for raw in guard._tool_paths(tool_input):
            if r := _target_reason(raw, guard._norm(raw, cwd), work, session_id):
                return r
    if tool == "Bash" and isinstance(command := tool_input.get("command"), str):
        return _bash_reason(command, cwd, work, session_id)
    return None
