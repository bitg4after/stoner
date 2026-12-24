"""권한 생략(bypassPermissions) 작업 세션의 guard 추가 규칙 (worker_permission_bypass_dirs, PR #230 리뷰).

확인 창이 없는 세션은 Claude Code 자체 확인이 막던 것도 그대로 실행되므로, 'PR 까지 자율' 범위를 넘는 것을 거부함:
  1. 작업 폴더 밖 쓰기·삭제: 파일 도구(Write·Edit…)의 경로, Bash 리다이렉트·rm·mv·cp·sed -i·tee 등의 대상, git -C <밖>
  2. 에이전트 지시·설정(~/.claude·~/.codex·셸 rc·.git/hooks 등)·stoner 설치 폴더 쓰기 — 작업 폴더 안이어도
  3. gh pr merge·릴리스·저장소 삭제, 기본 브랜치(main·master·origin/HEAD) push, 강제 push·원격 브랜치 삭제
  4. gh api 원격 쓰기 (GET 이 아닌 메서드, 필드·--input 이 있어 기본 POST 가 되는 호출, graphql mutation)
  5. git config --global/--system 쓰기, 실행 계열 git 설정(alias.*·core.hooksPath·core.sshCommand…)은 범위와 상관없이,
     git -c 로 넘긴 실행 계열 설정, GIT_CONFIG* 로 설정 파일 바꾸기, curl·wget·tar·unzip 이 작업 폴더 밖에 파일을 쓰는 호출
  6. gh 별칭·확장 정의와 모르는 gh 명령(별칭·확장 호출), gh config set
해석 못 하는 모양은 거부 (모르면 거부): xargs·parallel 로 인자를 받는 판정 대상 명령, env -S 를 못 나누는 경우, 판정에
쓰는 인자 자리의 변수·치환($A·"${ARR[@]}"·따옴표 없는 확장), 변수로 정한 쓰기 대상. 인터프리터 한 줄 실행(python -c …)은
guard 의 코드 판정을 그대로 써서 코드 안 명령 문자열을 다시 판정하고, 판정 못 하는 코드는 거부. 스크립트 파일을 써 두고
실행하는 것은 원리상 못 막음 (docs/security.md 한계).
비밀값 읽기는 guard.decide 판정을 그대로 씀. 작업 폴더 = 세션 worktree 기록 + 세션 cwd. 임시 폴더·/dev 는 허용.
"""
import os
import re
import shlex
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
    "실행 계열 git 설정": "git setting that runs commands",
    "git 설정 파일 바꾸기": "redirect the git config file",
    "gh 별칭·확장·설정": "gh alias, extension or config",
    "인터프리터 코드를 판정 못 함": "could not judge interpreter code",
    "인터프리터 코드가 파일·프로세스를 다룸": "interpreter code touches files or processes",
    "표준 입력·heredoc 으로 받는 인터프리터 코드": "interpreter code from stdin or a heredoc",
})

PROTECTED_BRANCHES = frozenset({"main", "master"})
_WRAPPERS = frozenset({"sudo", "env", "command", "nohup", "nice", "time", "exec", "xargs", "parallel", "timeout",
                       "gtimeout", "stdbuf", "caffeinate", "unbuffer", "doas"})
_STDIN_ARGS = frozenset({"xargs", "parallel"})
_FIND_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
# 인자를 읽어 판정하는 명령 (xargs 로 인자를 받으면 판정 못 함)
_INSPECTED = frozenset({"rm", "rmdir", "unlink", "shred", "touch", "truncate", "chmod", "chown", "chgrp", "mkdir", "tee",
                        "mv", "cp", "ln", "install", "rsync", "sed", "gsed", "perl", "dd", "find", "git", "gh", "curl",
                        "wget", "tar", "gtar", "bsdtar", "unzip", "cd", "pushd"})  # 표준 입력에서 인자를 더 받음 → 뒤 명령의 인자를 모름
# 래퍼의 값 받는 옵션 (guard._WRAPPERS 문법을 씀; 없는 래퍼는 값 없는 옵션만)
_WRAPPER_VALUE_EXTRA = {"parallel": {"-j", "-S", "-a", "--jobs", "--arg-file", "--sshlogin"}}
_ALL_ARGS = frozenset({"rm", "rmdir", "unlink", "shred", "touch", "truncate", "chmod", "chown", "chgrp", "mkdir", "tee"})
_DEST_ARG = frozenset({"cp", "ln", "install", "rsync"})
_GIT_READ = frozenset({"status", "log", "diff", "show", "rev-parse", "ls-files", "ls-remote", "blame", "grep", "describe",
                       "merge-base", "merge-tree", "cat-file", "fetch", "shortlog", "reflog", "rev-list", "for-each-ref",
                       "show-ref", "name-rev", "symbolic-ref", "help", "version"})
_GIT_VALUE_OPTS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"})
# 값이 명령으로 실행되거나 다른 설정·실행 파일을 끌어오는 git 설정 (#230 재리뷰: worktree 에서는 로컬 설정도 공유 .git/config)
_GIT_EXEC_KEY = re.compile(
    r"(?:alias|include|includeif|filter|credential|uploadpack|receivepack|pager|gpg|protocol)(?:\.|$)"
    r"|core\.(?:hookspath|fsmonitor|sshcommand|pager|editor|askpass|gitproxy|alternaterefscommand|worktree)$"
    r"|(?:sequence\.editor|diff\.external|ssh\.variant|web\.browser)$"
    r"|\.(?:textconv|command|cmd|helper|program|driver|process|clean|smudge|proxy|uploadpack|receivepack|vcs)$")
_GIT_CONFIG_ENV = re.compile(r"GIT_CONFIG\w*")
# gh 내장 명령 (이 밖은 별칭·확장 실행 → 무엇을 할지 모름)
_GH_COMMANDS = frozenset({
    "auth", "browse", "codespace", "cs", "discussion", "gist", "issue", "org", "pr", "project", "release", "repo",
    "skill", "cache", "run", "workflow", "co", "agent-task", "alias", "api", "attestation", "completion", "config",
    "copilot", "extension", "ext", "extensions", "gpg-key", "label", "licenses", "preview", "ruleset", "search",
    "secret", "ssh-key", "status", "variable", "help", "version", "--version", "--help", "-h"})
_GH_VALUE_OPTS = frozenset({
    "-R", "--repo", "-X", "--method", "-H", "--header", "--head", "-f", "-F", "--field", "--raw-field", "--jq", "-q",
    "--template", "-t", "--title", "-b", "--body", "--body-file", "--input", "--hostname", "--cache", "-p",
    "--preview", "-B", "--base", "-a", "--assignee", "-l", "--label", "-m", "--milestone", "-r", "--reviewer",
    "--json", "-L", "--limit", "--state", "-A", "--author", "-S", "--search"})
_WRITE_HINT = re.compile(guard._SHELL_WRITE.pattern + r"|\bgit\b|\bgh\b|\bdd\b|\bfind\b")
_GH_BLOCK = (("workflow", "run"), ("workflow", "enable"), ("workflow", "disable"), ("secret", "set"),
             ("secret", "delete"), ("secret", "remove"), ("variable", "set"), ("variable", "delete"), ("pr", "merge"), ("release", "create"), ("release", "delete"), ("release", "edit"), ("release", "upload"),
             ("repo", "delete"), ("repo", "archive"), ("repo", "rename"), ("repo", "edit"))


def _temp_dirs() -> list[Path]:
    dirs = [Path("/tmp"), Path("/private/tmp"), Path("/var/folders"), Path("/private/var/folders"), Path("/dev")]
    if tmp := os.environ.get("TMPDIR"):
        dirs.append(Path(tmp))
    return [d.resolve() if d.exists() else d for d in dirs]


def _expand(raw: str, cwd: str | None) -> str | None:
    """쓰기 대상의 알려진 변수($HOME·$TMPDIR·$PWD)를 펼침. 다른 변수·치환이 남으면 None (대상을 모름)."""
    known = {"HOME": str(guard._home()), "PWD": cwd or ""}
    if tmp := os.environ.get("TMPDIR"):
        known["TMPDIR"] = tmp
    out = re.sub(r"\$(?:\{(\w+)\}|(\w+))", lambda m: known.get(m.group(1) or m.group(2), m.group(0)), raw)
    return None if "$" in out or "`" in out else out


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


def _git_split(args: list[str]) -> tuple[list[str], list[str], str | None, list[str]]:
    """git 전역 옵션 → (-C 값들, -c·--config-env 설정들, 하위 명령, 나머지)."""
    dirs, configs, i = [], [], 0
    while i < len(args):
        a = args[i]
        if a in _GIT_VALUE_OPTS:
            if a == "-C" and i + 1 < len(args):
                dirs.append(args[i + 1])
            if a in ("-c", "--config-env") and i + 1 < len(args):
                configs.append(args[i + 1])
            i += 2
        elif a.startswith("--config-env="):
            configs.append(a.partition("=")[2])
            i += 1
        elif a.startswith("-"):
            i += 1
        else:
            return dirs, configs, a, args[i + 1:]
    return dirs, configs, None, []


_GIT_CONFIG_READ = frozenset({"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--get-color", "--get-colorbool",
                              "-l", "--list", "--show-origin", "--show-scope", "--name-only"})


def _long(name: str, known) -> str:
    """긴 옵션 줄임(--outp·--dir·--glob)을 판정에 쓰는 이름으로 (git·curl·wget·tar 는 겹치지 않는 앞부분을 받음).
    판정하는 이름만 알기 때문에 여럿과 겹치면 첫 것으로 (보수적: 판정 대상 쪽으로 읽음)."""
    if name in known or len(name) < 4:
        return name
    return next((k for k in sorted(known) if k.startswith(name)), name)


def _opts(args: list[str], value_short: str, value_long: frozenset[str],
          flag_long: frozenset[str] = frozenset()) -> tuple[list[tuple[str, str]], set[str]]:
    """옵션 → ([(옵션, 값)], 값 없는 옵션들). -o X·-oX·-sSLo X·--output X·--output=X·--outp X 를 모두 읽음."""
    pairs, flags, i = [], set(), 0
    while i < len(args):
        a = args[i]
        if a == "--":
            break
        if a.startswith("--"):
            name, eq, value = a.partition("=")
            name = _long(name, value_long | flag_long)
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


_UNKNOWN_TARGET = "?"  # 설정 파일(curl -K·wget --config)·절대 경로 풀기(tar -P·unzip -:)처럼 쓰는 곳을 모름


def _download_targets(name: str, args: list[str]) -> list[str]:
    """curl·wget·tar·unzip 가 쓰는 파일·폴더 (이름이 정해지지 않으면 현재 폴더 '.', 모르면 _UNKNOWN_TARGET)."""
    if name == "curl":
        pairs, flags = _opts(args, "AbcCdDeEFHKmoPQrtTuUwxXyYz", frozenset({
            "--output", "--output-dir", "--dump-header", "--cookie-jar", "--trace", "--trace-ascii", "--stderr",
            "--config"}), frozenset({"--remote-name", "--remote-name-all"}))
        if any(k in ("-K", "--config") for k, _ in pairs):  # 설정 파일 안의 output 등은 못 봄
            return [_UNKNOWN_TARGET]
        targets = _values(pairs, "-o", "--output", "-D", "--dump-header", "-c", "--cookie-jar",
                          "--trace", "--trace-ascii", "--stderr")
        if flags & {"-O", "--remote-name", "--remote-name-all"}:
            targets += _values(pairs, "--output-dir") or ["."]
        return targets
    if name == "wget":
        pairs, _ = _opts(args, "aABDeiIlOoPQRtTUwXY", frozenset({
            "--output-document", "--directory-prefix", "--output-file", "--append-output", "--execute", "--config"}))
        if any(k == "--config" for k, _ in pairs):
            return [_UNKNOWN_TARGET]
        # -e 'output_document=…' 처럼 wgetrc 명령으로 넘긴 것 (이름은 대소문자·_·- 를 가리지 않음)
        rc = []
        for k, v in pairs:
            if k in ("-e", "--execute"):
                key, _, val = v.partition("=")
                rc.append(("-" + key.strip().lower().replace("_", "").replace("-", ""), val.strip()))
        pairs += [("-O" if k == "-outputdocument" else "-P" if k in ("-dirprefix", "-directoryprefix")
                   else "-o" if k == "-logfile" else k, v) for k, v in rc]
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
        pairs, flags = _opts(args, "bCfFgIKLNTVX", frozenset({"--directory", "--file"}), frozenset({
            "--extract", "--get", "--to-stdout", "--absolute-names", "--create", "--append", "--update"}))
        if flags & {"-x", "--extract", "--get"}:
            if flags & {"-O", "--to-stdout"}:
                return []
            if flags & {"-P", "--absolute-names"}:  # 묶음 안 절대 경로·.. 를 그대로 풂
                return [_UNKNOWN_TARGET]
            return _values(pairs, "-C", "--directory") or ["."]
        if flags & {"-c", "-r", "-u", "--create", "--append", "--update"}:
            return _values(pairs, "-f", "--file")
        return []
    if name == "unzip":
        pairs, flags = _opts(args, "dPx", frozenset())
        if flags & {"-l", "-t", "-p", "-v", "-Z", "-z"}:  # 목록·검사·화면 출력
            return []
        if "-:" in flags:  # ../ 경로를 그대로 풂
            return [_UNKNOWN_TARGET]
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
    except FileNotFoundError:  # git 이나 폴더가 없음: push 도 되지 않음
        return ""
    except subprocess.TimeoutExpired:  # 어느 브랜치인지 모르는 채 통과시키지 않음
        raise guard.Unjudged("git 조회가 제한 시간을 넘김") from None
    if out.returncode < 0:
        raise guard.Unjudged("git 조회가 강제로 끝남")
    return out.stdout.strip() if out.returncode == 0 else ""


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
            if dst == "HEAD" and cwd and any((d / ".git").exists() for d in (Path(cwd), *Path(cwd).parents)) \
                    and not _git(cwd, "rev-parse", "HEAD"):  # 저장소인데 git 이 답하지 못함 (분리된 HEAD 는 답함)
                raise RuntimeError("지금 브랜치를 알 수 없음")
        if dst in protected:
            return f"{t('기본 브랜치 push')}: {spec}"
    return None


def _opaque(argv: list[str], literal: list[bool], quoted: list[bool], k: int) -> bool:
    """argv[k] 가 셸이 펼친 뒤에야 정해지는 낱말인지: 변수·치환으로 시작하거나($A·"${ARR[@]}" — 옵션이 될 수 있음)
    따옴표 없이 변수·치환이 든 낱말(여러 낱말로 나뉨)."""
    if k >= len(literal) or literal[k]:
        return False
    return argv[k].startswith(("$", "`")) or not (quoted[k] if k < len(quoted) else False)


def _unwrap(argv: list[str], assigns: list[str]) -> tuple[int, bool, list[str], str | None, list[str] | None]:
    """래퍼(env·sudo·xargs…)와 대입을 건너뛴 명령 위치 → (위치, 표준 입력 인자, 대입들, env -C 폴더, env -S 로 나눈 argv)."""
    i, stdin_args, assigns, chdir = 0, False, list(assigns), None
    while i < len(argv):
        word = argv[i].rsplit("/", 1)[-1]
        if re.match(r"[A-Za-z_]\w*=", argv[i]):
            assigns.append(argv[i])
            i += 1
            continue
        if word not in _WRAPPERS:
            break
        spec = guard._WRAPPERS.get(word)
        extra = _WRAPPER_VALUE_EXTRA.get(word, set())
        value_short = (spec[1] if spec else "") + "".join(o[1] for o in extra if len(o) == 2)
        value_long = (spec[4] if spec else set()) | {o for o in extra if o.startswith("--")}
        stdin_args = stdin_args or word in _STDIN_ARGS
        i += 1
        while i < len(argv) and argv[i].startswith("-") and argv[i] != "-":
            a = argv[i]
            if a == "--":
                i += 1
                break
            short_s = not a.startswith("--") and "S" in a[1:]  # -S·-iS·-S'…'
            if word == "env" and (short_s or a == "--split-string" or a.startswith("--split-string=")):
                attached = a.partition("=")[2] if a.startswith("--") else a[a.index("S", 1) + 1:]
                if attached or (a.startswith("--") and "=" in a):
                    value, rest = attached, argv[i + 1:]
                else:
                    value, rest = (argv[i + 1] if i + 1 < len(argv) else ""), argv[i + 2:]
                try:
                    return i, stdin_args, assigns, chdir, shlex.split(value) + rest
                except ValueError:
                    return i, stdin_args, assigns, chdir, None
            name, eq, value = a.partition("=")
            if a.startswith("--"):
                if name in value_long and not eq:
                    value = argv[i + 1] if i + 1 < len(argv) else ""
                    i += 1
                if word == "env" and name == "--chdir":
                    chdir = value
            elif len(a) == 2 and a[1] in value_short:
                value = argv[i + 1] if i + 1 < len(argv) else ""
                if word == "env" and a == "-C":
                    chdir = value
                i += 1
            elif len(a) > 2 and a[1] in value_short and word == "env" and a[1] == "C":  # -Cdir
                chdir = a[2:]
            i += 1
        if word in ("timeout", "gtimeout") and i < len(argv):  # timeout 의 첫 위치 인자는 시간
            i += 1
    return i, stdin_args, assigns, chdir, []


_GIT_CONFIG_SUBS = frozenset({"get", "list", "set", "unset", "rename-section", "remove-section", "edit"})


def _git_config_reason(rest: list[str], lit: list[bool], quo: list[bool], assigns: list[str], git_cwd, check):
    """git config 쓰기 판정: 전역·시스템 범위, 작업 폴더 밖 설정 파일(-f·GIT_CONFIG), 실행 계열 키(범위 상관없이).
    긴 옵션 줄임(--glob·--sys·--fil)은 git 처럼 앞부분으로 읽음."""
    known = frozenset({
        "--global", "--system", "--local", "--worktree", "--file", "--blob", "--get", "--get-all", "--get-regexp",
        "--get-urlmatch", "--get-color", "--get-colorbool", "--list", "--show-origin", "--show-scope", "--name-only",
        "--add", "--replace-all", "--unset", "--unset-all", "--rename-section", "--remove-section", "--edit", "--type",
        "--bool", "--int", "--bool-or-int", "--bool-or-str", "--path", "--expiry-date", "--no-type", "--null",
        "--includes", "--no-includes", "--default", "--fixed-value", "--comment", "--all", "--value", "--url",
        "--show-names", "--no-show-names", "--regexp"})
    value_opts = {"--file", "--blob", "--type", "--default", "--comment", "--value", "--url"}
    opts, files, positional, k = set(), [], [], 0
    while k < len(rest):
        a = rest[k]
        if _opaque(rest, lit, quo, k) and len(positional) < (2 if positional and positional[0] in _GIT_CONFIG_SUBS else 1):
            return t("명령을 해석하지 못해 쓰기 대상을 확인 못 함") + ": git config " + a
        if a.startswith("--") and a != "--":
            name, eq, value = a.partition("=")
            name = _long(name, known)
            opts.add(name)
            if name in value_opts and not eq:
                k += 1
                value = rest[k] if k < len(rest) else ""
            if name == "--file":
                files.append(value)
        elif a.startswith("-") and len(a) > 1 and a != "--":
            for j, ch in enumerate(a[1:]):
                opts.add("-" + ch)
                if ch == "f":
                    value = a[2 + j:]
                    if not value:
                        k += 1
                        value = rest[k] if k < len(rest) else ""
                    files.append(value)
                    break
        else:
            positional.append(a)
        k += 1
    env = {n: v for n, _, v in (x.partition("=") for x in assigns)}
    files += [env[n] for n in ("GIT_CONFIG",) if n in env]
    sub = positional[0] if positional and positional[0] in _GIT_CONFIG_SUBS else None
    keys = positional[1:] if sub else positional
    read = "--blob" in opts or sub in ("get", "list") or bool(opts & {
        "--get", "--get-all", "--get-regexp", "--get-urlmatch", "--get-color", "--get-colorbool", "--list", "-l"}) \
        or (sub is None and len(keys) == 1 and not opts & {
            "--unset", "--unset-all", "--remove-section", "--rename-section", "--add", "--replace-all", "--edit", "-e"})
    if read:
        return None
    if opts & {"--global", "--system"} or any(n in env for n in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM")):
        return f"{t('전역 git 설정 쓰기')}: git config {' '.join(rest)[:60]}"  # core.hooksPath 주입 등
    if r := check(files, git_cwd):
        return r
    if opts & {"--edit", "-e"} or sub == "edit":
        return f"{t('실행 계열 git 설정')}: git config --edit"
    names = keys if opts & {"--rename-section"} or sub == "rename-section" else keys[:1]
    if hit := next((n for n in names if _GIT_EXEC_KEY.match(n.lower())), None):
        return f"{t('실행 계열 git 설정')}: git config {hit}"
    return None


# 코드를 표준 입력으로도 받는 인터프리터 (guard._CODE_OPTS 밖: osascript·lua …은 -e 만 봄)
_STDIN_CODE = re.compile(r"(?:python|pypy)[\d.]*|node|nodejs|bun|deno|ruby|perl|php|osascript|lua|luajit|Rscript|tclsh"
                         r"|swift|expect|irb|jshell")
_AWK = re.compile(r"[gnm]?awk")
# awk 프로그램이 명령을 실행하거나 파일에 씀: system()·"cmd" | getline·print > "f"·print | "cmd"
_AWK_EXEC = re.compile(r"\bsystem\s*\(|\|\s*getline|\b(?:print|printf)\b[^;}]*?(?:\||>)")
_VERSION_FLAGS = frozenset({"-V", "--version", "-v", "-h", "--help", "-VV"})


def _interpreter_reason(c, name: str, args: list[str]) -> str | None:
    """표준 입력·heredoc·here-string 으로 받는 인터프리터 코드(python3 - <<EOF·echo … | node), osascript 의
    do shell script, 명령을 실행·쓰는 awk 프로그램 (#230 3차 재리뷰). -c·-e 한 줄 코드는 _bash_reason 이 봄."""
    if _AWK.fullmatch(name):
        pairs, _ = _opts(args, "fvF", frozenset({"--file", "--assign", "--field-separator"}))
        program = next((a for a in _positional(args, frozenset({"-f", "-v", "-F", "--file", "--assign",
                                                               "--field-separator"}))), "")
        if not any(k in ("-f", "--file") for k, _ in pairs) and _AWK_EXEC.search(program):
            return f"{t('인터프리터 코드가 파일·프로세스를 다룸')}: {name} {program[:60]}"
        return None
    if not _STDIN_CODE.fullmatch(name):
        return None
    if name == "osascript":
        codes = [v for k, v in _opts(args, "el", frozenset())[0] if k == "-e"]
        if any(re.search(r"do\s+shell\s+script|run\s+script", code, re.I) for code in codes):
            return f"{t('인터프리터 코드가 파일·프로세스를 다룸')}: osascript do shell script"
        if codes:
            return None
    # 스크립트·한 줄 코드가 없으면 코드가 표준 입력(heredoc·here-string·파이프)에서 옴. 있으면 표준 입력은 데이터
    if set(args) and set(args) <= _VERSION_FLAGS:
        return None
    base = re.sub(r"[\d.]+$", "", name)
    code_short, value_short, _, code_long = guard._CODE_OPTS.get(base, ("e", "", "", ()))
    k = 0
    while k < len(args):
        a = args[k]
        if a == "-":
            break  # 표준 입력에서 코드
        if a in code_long or a.startswith("--") and a.partition("=")[0] in code_long:
            return None  # -e·--eval 한 줄 코드는 _bash_reason 이 판정
        if a.startswith("-") and len(a) > 1:
            letters = a[1:] if not a.startswith("--") else ""
            if any(ch in code_short for ch in letters) or (base in ("python", "pypy") and "m" in letters):
                return None  # 한 줄 코드(-c)·모듈 실행(-m)
            if letters and letters[-1] in value_short and len(letters) == 1:
                k += 1
            k += 1
            continue
        return None  # 스크립트 파일 (써 두고 실행하는 것은 원리상 못 봄 — docs/security 한계)
    return f"{t('표준 입력·heredoc 으로 받는 인터프리터 코드')}: {name}"


def _command_reason(c, cwd: str | None, work_dirs, session_id, depth: int = 0) -> tuple[str | None, str | None]:
    """단순 명령 하나(shellscan.Command)의 (거부 이유, 바뀐 cwd)."""
    unknown = t("명령을 해석하지 못해 쓰기 대상을 확인 못 함")

    def check(raws, base=None):
        for raw in raws:
            if raw == _UNKNOWN_TARGET:
                return f"{t('작업 폴더 밖 쓰기·삭제')}: {name} {' '.join(args)[:60]}"
            if not raw:
                continue
            if (expanded := _expand(raw, base or cwd)) is None:
                return f"{unknown}: {raw}"
            if r := _target_reason(raw, guard._norm(expanded, base or cwd), work_dirs, session_id):
                return r
        return None
    argv, literal, quoted = list(c.argv), list(c.literal), list(c.quoted)
    name, args = "", []
    if r := check([dst for op, dst in c.redirections if ">" in op and not re.fullmatch(r"&?-?\d*-?", dst or "")]):
        return r, cwd
    i, stdin_args, assigns, chdir, split = _unwrap(argv, list(getattr(c, "assigns", [])))
    if split is None:
        return f"{unknown}: env -S", cwd
    if any(_GIT_CONFIG_ENV.fullmatch(a.partition("=")[0]) for a in assigns):  # GIT_CONFIG=…: --file 과 같음
        return f"{t('git 설정 파일 바꾸기')}: {next(a for a in assigns if a.startswith('GIT_CONFIG'))[:60]}", cwd
    if split:  # env -S '…': 나눈 낱말을 새 명령으로 (따옴표 안 글이라 변수는 펼쳐지지 않음)
        if depth >= guard.MAX_SHELL_DEPTH:
            return f"{unknown}: env -S", cwd
        sub = type(c)(split, [True] * len(split), [], quoted=[True] * len(split), assigns=assigns)
        return _command_reason(sub, cwd, work_dirs, session_id, depth + 1)
    if i >= len(argv):
        return None, cwd
    name, args = argv[i].rsplit("/", 1)[-1], argv[i + 1:]
    lit, quo = literal[i + 1:], quoted[i + 1:]
    if chdir is not None:  # env -C <폴더> 명령: 그 폴더에서 판정, 뒤 명령의 cwd 는 그대로
        inner = type(c)(argv[i:], literal[i:], [], quoted=quoted[i:], assigns=assigns)
        return _command_reason(inner, str(guard._norm(chdir, cwd)), work_dirs, session_id, depth + 1)[0], cwd
    if name in ("export", "declare", "typeset", "readonly", "local") and (
            hit := next((a for a in args if _GIT_CONFIG_ENV.fullmatch(a.partition("=")[0])), None)):
        return f"{t('git 설정 파일 바꾸기')}: {name} {hit[:60]}", cwd
    # xargs gh api …: 인자가 표준 입력에서 옴. 셸·인터프리터면 표준 입력 글이 코드에 들어감 (xargs -I{} sh -c '… {}')
    if stdin_args and (name in _INSPECTED or shellscan._EXEC.fullmatch(name)):
        return f"{unknown}: xargs {name}", cwd
    if r := _interpreter_reason(c, name, args):
        return r, cwd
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
    if name == "find" and ("-delete" in args or any(a in _FIND_EXEC for a in args)):
        roots = _positional(args[:next((k for k, a in enumerate(args) if a.startswith("-")), len(args))])
        if r := check(roots):
            return r, cwd
        # -exec 뒤 명령도 판정 ({} 는 찾은 파일 — 찾는 폴더 안). 셸·인터프리터면 파일 이름이 코드에 들어갈 수 있음
        for k, a in enumerate(args):
            if a not in _FIND_EXEC:
                continue
            end = next((j for j in range(k + 1, len(args)) if args[j] in (";", "+")), len(args))
            root = roots[0] if roots else "."
            inner_argv = [root if w == "{}" else w for w in args[k + 1:end]]
            off = i + 1 + k + 1
            inner = type(c)(inner_argv, literal[off:off + len(inner_argv)], [],
                            quoted=quoted[off:off + len(inner_argv)])
            if inner_argv and shellscan._EXEC.fullmatch(inner_argv[0].rsplit("/", 1)[-1]) \
                    and any("{}" in w for w in args[k + 1:end]):
                return f"{unknown}: find {a} {inner_argv[0]}", cwd
            if depth >= guard.MAX_SHELL_DEPTH:
                return f"{unknown}: find {a}", cwd
            if r := _command_reason(inner, cwd, work_dirs, session_id, depth + 1)[0]:
                return r, cwd
        return None, cwd
    if name == "git":
        dirs, configs, sub, rest = _git_split(args)
        head = len(args) - len(rest)  # 전역 옵션·하위 명령 자리
        if any(_opaque(args, lit, quo, k) for k in range(head)) or \
                sub == "push" and any(_opaque(args, lit, quo, k) for k in range(head, len(args))):
            return f"{unknown}: git {' '.join(args)[:60]}", cwd
        git_cwd = str(guard._norm(dirs[-1], cwd)) if dirs else cwd
        if hit := next((k for k in configs if _GIT_EXEC_KEY.match(k.partition("=")[0].lower())), None):
            return f"{t('실행 계열 git 설정')}: git -c {hit[:60]}", cwd  # git -c alias.x='!…' x
        if dirs and sub not in _GIT_READ and (r := check(dirs)):
            return r, cwd
        if sub == "push":
            return _push_reason(rest, git_cwd), cwd
        if sub == "config":
            off = len(args) - len(rest)
            return _git_config_reason(rest, lit[off:], quo[off:], assigns, git_cwd, check), cwd
        return None, cwd
    if name in ("curl", "wget", "tar", "gtar", "bsdtar", "unzip"):
        if any(_opaque(args, lit, quo, k) for k in range(len(args))):
            return f"{unknown}: {name} {' '.join(args)[:60]}", cwd
        if targets := _download_targets(name, args):
            return check(targets), cwd
        return None, cwd
    if name == "gh":
        k, prev_value = 0, False
        for k, a in enumerate(args):  # 판정에 쓰는 자리(옵션·위치 인자)의 변수는 모름. 옵션 값은 따옴표 안이면 글
            if (_opaque(args, lit, quo, k) and not prev_value) or (prev_value and not lit[k] and not quo[k]):
                return f"{unknown}: gh {' '.join(args)[:60]}", cwd
            prev_value = a in _GH_VALUE_OPTS
        pos = _positional(args, _GH_VALUE_OPTS)
        if pos and pos[0] not in _GH_COMMANDS:  # 별칭·확장 실행 (gh mk)
            return f"{t('gh 별칭·확장·설정')}: gh {pos[0]}", cwd
        if pos[:1] == ["alias"] and pos[1:2] and pos[1] in ("set", "import") \
                or pos[:1] and pos[0] in ("extension", "ext", "extensions") and pos[1:2] \
                and pos[1] not in ("list", "ls", "search", "browse") \
                or pos[:2] == ["config", "set"]:
            return f"{t('gh 별칭·확장·설정')}: gh {' '.join(pos[:2])}", cwd
        if tuple(pos[:2]) in _GH_BLOCK or pos[:2] == ["pr", "close"] and (
                "--delete-branch" in args or any(re.fullmatch(r"-[a-zA-Z]*d[a-zA-Z]*", a) for a in args)):
            return f"{t('merge·릴리스·저장소 변경')}: gh {' '.join(pos[:2])}", cwd
        if pos[:1] == ["api"]:
            return _gh_api_reason(args, pos), cwd
    return None, cwd


def _bash_reason(command: str, cwd: str | None, work_dirs, session_id, depth: int = 0) -> str | None:
    parsed = shellscan.parse(command)
    if parsed.incomplete and _WRITE_HINT.search(command):
        return f"{t('명령을 해석하지 못해 쓰기 대상을 확인 못 함')}: {command.strip()[:80]}"
    for c in parsed.commands:
        reason, cwd = _command_reason(c, cwd, work_dirs, session_id)
        if reason:
            return reason
    nested = guard._nested_scripts(command)
    if nested is None:
        return f"{t('명령을 해석하지 못해 쓰기 대상을 확인 못 함')}: {command.strip()[:80]}"
    # 인터프리터 한 줄 실행(python -c·node -e…): guard 의 코드 판정을 씀 — 판정 못 하는 코드는 거부, 아니면 코드 안
    # 문자열(os.system("…")·subprocess.run([...]))을 셸 명령으로 다시 판정. 스크립트 파일 실행은 원리상 못 봄
    codes = guard._inline_codes(command)
    if codes is None:
        return f"{t('명령을 해석하지 못해 쓰기 대상을 확인 못 함')}: {command.strip()[:80]}"
    for word, lang in codes:
        # 권한 생략 세션: 파일·프로세스를 다루는 코드는 경로가 글자 그대로여도 거부 (#230 3차 재리뷰 — 코드 안 쓰기 대상·
        # sys.argv 로 받은 명령은 판정 못 함). print·계산·json 처럼 다루지 않는 코드만 통과
        if word.vars or "$()" in word.value or guard._CODE_ACCESS.search(guard._blank_strings(word.value)):
            return f"{t('인터프리터 코드가 파일·프로세스를 다룸')}: {lang}"
    literals = list(dict.fromkeys(x for word, _ in codes for x in guard._code_strings(word.value)))
    if (nested or literals) and depth >= guard.MAX_SHELL_DEPTH:
        return f"{t('명령을 해석하지 못해 쓰기 대상을 확인 못 함')}: {command.strip()[:80]}"
    for script in nested + literals:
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
