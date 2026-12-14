"""읽기만 하는 Bash 명령 판정 (PreToolUse 에서 확인 창 없이 허용할지, guard.check).

허용 목록 방식: 아래에 적힌 명령·옵션 모양만 '읽기 전용' 으로 보고, 조금이라도 모르는 것이 섞이면 None (평소 흐름 —
stoner 보호·Claude Code 권한 판정이 그대로 봄). 틀리면 확인 없이 실행되므로 빠뜨려서 못 허용하는 쪽으로 기움.
- 문법: shellscan.lex 로 따옴표를 알고 나눔. 프로세스 치환·heredoc·서브셸·백그라운드(&)·/dev/null 과 fd 복사 밖의
  리다이렉트가 하나라도 있으면 None. && || ; | 줄바꿈으로 이은 조각은 하나씩 모두 맞아야 함.
- 명령 치환 $(…)·백틱: 안쪽 명령도 같은 규칙으로 읽기 전용일 때만. 치환·변수 값은 ① 대입만 하는 조각(out=$(git …))의 값
  ② echo·printf·test 의 큰따옴표 안 인자("$out")로만 씀. 명령 이름 자리·다른 명령의 인자·리다이렉트 대상(경로·옵션이 될
  수 있음)·큰따옴표 밖(bash 가 나누고 glob 으로 펼침)이면 None. 변수는 같은 명령 앞에서 대입한 이름만 읽음 ($HOME·
  $GITHUB_TOKEN 처럼 밖에서 온 값은 None — 비밀값 출력). 대입은 셸·프로그램 동작을 바꾸는 이름(PATH·IFS·이미 환경에 있는
  이름 등, _assign_ok)이면 None. 명령 앞에 붙인 대입(FOO=1 ls)은 그 명령의 환경이라 None.
- 명령별 함정: find -exec·-delete, sed -i·w·e, awk system·getline·출력, sort -o, rg --pre, sqlite3 점 명령·ATTACH·파일 함수,
  git 저장소 설정이 실행하는 것(core.fsmonitor·pager·외부 diff·textconv·filter·include).
- 경로: 비밀값·stoner 데이터(DB·로그·설정, guard._secret_label)·~/.config·~/Library·에이전트 설정 폴더는 안 봄.
  stoner 데이터는 stoner query·stoner log 로만 읽음 (main 설계: 파일·DB 를 직접 열지 않고 명령으로). 이름만 보는 ls·stat·du 는 예외.
  셸이 펼치는 * ? [ { 는 펼칠 수 있는 폴더가 보호 폴더를 품으면 None.
명령 글자로만 판정하므로 PATH 에 가짜 ls 를 심는 식은 막지 못함 (에이전트가 그런 파일을 쓰는 단계에서 따로 확인됨)."""
import os
import re
from pathlib import Path

from stoner import shellscan, store

# 옵션·인자를 따지지 않아도 읽기만 하는 명령 (쓰는 옵션이 없음). 펼친 파일 이름이 옵션으로 읽혀도 해가 없음
_PLAIN = {"ls", "cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "pwd", "echo", "stat", "du", "df",
          "readlink", "realpath", "basename", "dirname", "nl", "cut", "tr", "column", "cmp", "strings", "md5",
          "whoami", "id", "uname", "which", "true", "sleep", "comm", "rev", "fold", "expand", "od", "hexdump"}
# ps·pgrep 은 넣지 않음: 다른 프로세스의 인자·환경변수(토큰)를 보여 줌
# lsof: 프로세스 번호·연 파일·포트만 (인자·환경 안 보임). 옵션 글자는 고정 — -D(장치 캐시 파일 쓰기)·-r(끝없이 반복) 등 거부
_LSOF_OPT = re.compile(r"-[tnPalVwUR]*(?:i\S*|s\S*|[pcdug])?")
_SUMS = {"shasum", "sha256sum", "md5sum"}  # -c·--check 는 목록 파일 속 경로를 읽음 (경로 판정 밖) → 거부
_JQ_BAD = re.compile(r"\benv\b|\$ENV|\$__loc__|\$__prog|input_filename|\bimport\b|\binclude\b|get_search_list")
_LISTERS = {"ls", "stat", "du", "pwd", "cd"}  # 이름·크기만 봄 → stoner 데이터 폴더도 됨
_OPT_RISK = {"rg", "sort", "find", "tree", "git", "sed", "awk", "jq", "diff", "uniq", "date", "printf", "sqlite3",
             "stoner"}  # 펼친 파일 이름이 옵션으로 읽히면 위험할 수 있음 → 셸 펼침 금지
_SEPS = {"", "&&", "||", ";", "|", "\n"}
_GIT_SAFE = {"status", "log", "show", "diff", "rev-parse", "ls-files", "blame", "describe", "shortlog", "cat-file",
             "branch", "remote", "worktree", "reflog", "stash", "merge-tree"}
# merge-tree: 충돌 미리보기. 결과 트리·blob 객체만 쓰고 ref·작업 폴더·index 는 안 바꿈 (merge 드라이버 설정은 _GIT_EXEC_CONF)
_GIT_BAD_OPT = re.compile(r"^--(?:output|ext-diff|textconv|exec|upload-pack|open-files-in-pager|paginate)|^-p$|^-O")
# 저장소 설정 중 읽기 명령이 실행하게 만드는 것. 이런 줄이 있는 저장소의 git 은 허용 안 함
_GIT_EXEC_CONF = re.compile(r"fsmonitor|pager|external|textconv|command|filter|include|\bdriver\b|askpass|"
                            r"untrackedcache|hooks|program", re.I)  # hooks: core.hooksPath · program: gpg.program 등
_STONER_READ = {"query", "log", "status", "who", "search"}
_SQLITE_FLAGS = {"-readonly", "-header", "-noheader", "-column", "-csv", "-json", "-line", "-list", "-box",
                 "-markdown", "-table", "-quote", "-tabs", "-ascii", "-bail", "-batch", "-safe"}
_SQLITE_VALUE_FLAGS = {"-separator", "-newline", "-nullvalue"}
_SQLITE_DOTS = re.compile(r"\.(?:schema|tables|indexes|indices)(?:\s+[\w%*]+)?")
_SQL_BAD = re.compile(r"\b(?:readfile|writefile|edit|fsdir|lsdir|zipfile|sqlar_\w+|load_extension|fts3_tokenizer"
                      r"|attach|detach|vacuum|backup|pragma|insert|update|delete|replace|drop|create|alter|reindex)\b",
                      re.I)
_SED_ADDR = r"(?:\d+|\$|/[^/\n]*/)(?:,(?:\d+|\$|/[^/\n]*/|\+\d+))?!?"
_SED_CMD = re.compile(rf"\s*(?:{_SED_ADDR})?\s*(?:[pdqn=]|s/[^/\n]*/[^/\n]*/[gpiI0-9]*)?\s*")
# @: gawk 간접 호출(@f())·@include·@load. 옵션: -f/--file·-i/--include·-E/--exec·-l/--load 는 프로그램·확장을 파일에서 읽음
_AWK_BAD = re.compile(r"system|getline|[|>]|close|fflush|ENVIRON|@|^-[fiEl]|^--(?:f|in|ex|lo)")
# 대입만 해도 셸·뒤 명령의 동작이 바뀌는 이름 (zsh 는 소문자 path·cdpath… 가 PATH·CDPATH 와 묶임)
_SHELL_VARS = {"PATH", "IFS", "CDPATH", "HOME", "ENV", "BASH_ENV", "PS4", "PROMPT_COMMAND", "GLOBIGNORE", "SHELLOPTS",
               "BASHOPTS", "FPATH", "ZDOTDIR", "NULLCMD", "READNULLCMD", "PWD", "OLDPWD", "TMPDIR", "SHELL", "HISTFILE",
               "path", "cdpath", "fpath", "manpath", "module_path", "mailpath", "psvar", "argv"}
_ENV_PREFIX = ("LD_", "DYLD_", "GIT_", "BASH_", "ZSH", "PYTHON", "NODE_", "PERL", "RUBY")
_VALUE_ONLY = {"echo", "printf", "test", "["}
# test·[ 에서 값을 모르는 낱말 바로 앞에 와도 되는 연산자. 값이 -v 가 되면(test "$x" 'a[$(…)]') bash 가 배열 첨자를 계산하며
# 안의 명령 치환을 실행함 → 연산자 자리에 값을 모르는 낱말이 오면 안 됨
_TEST_VALUE_OPS = {"-n", "-z", "=", "==", "!=", "-eq", "-ne", "-lt", "-le", "-gt", "-ge"}  # 인자를 출력·비교만 함 (경로·옵션으로 쓰지 않음) → 치환·변수 값을 받아도 됨
_SENSITIVE_HOME = (".config", "Library", ".claude", ".codex", ".gemini", ".gitconfig",
                   ".zsh_history", ".bash_history", ".python_history", ".node_repl_history", ".lesshst", ".viminfo")


def _home() -> Path:
    return Path.home()


def _sensitive() -> list[Path]:
    """이름도 안 보는 곳: 비밀값 폴더·~/.config·~/Library·에이전트 설정·셸 기록."""
    from stoner import guard
    home = _home()
    dirs = [d for d in guard._protected_dirs() if d not in guard._stoner_dirs()] + [home / x for x in _SENSITIVE_HOME]
    return [d.resolve() if d.exists() else d for d in dirs]


def _stoner_data() -> list[Path]:
    """이름만 보는 명령(ls·stat·du)만 되는 곳: stoner 폴더·데이터 폴더(지금·예전 위치)."""
    from stoner import guard
    legacy = store.legacy_data_dir()
    return guard._stoner_dirs() + [legacy.resolve() if legacy.exists() else legacy]


def _under(p: Path, base: Path) -> bool:
    s, b = str(p), str(base)
    return s == b or s.startswith(b.rstrip("/") + "/")


def _path_ok(raw: str, cwd: Path, lister: bool, recursive: bool = False) -> bool:
    """낱말 하나를 경로로 보고 읽어도 되는지. 경로가 아닌 낱말(검색어 등)도 cwd 아래 이름으로 보고 같이 따짐 (안전한 쪽).
    recursive: 하위 폴더까지 이름을 보여 주는 ls -R·du — 보호 폴더를 품은 폴더면 안 됨 (그 안의 이름이 보임)."""
    from stoner import guard
    p = guard._norm(raw, str(cwd))
    if guard._SECRET_NAME.match(p.name) or any(_under(p, d) for d in _sensitive()):
        return False
    if recursive and any(_under(d, p) for d in _sensitive()):
        return False
    if not lister and _holds_protected(p):
        return False  # grep -r foo ~ 처럼 보호 폴더를 품은 폴더를 통째로 읽기
    if any(_under(p, d) for d in _stoner_data()) and not guard._reports(p):
        return lister
    return True


def _holds_protected(p: Path) -> bool:
    return any(_under(d, p) for d in _sensitive() + _stoner_data())


def _glob_ok(raw: str, cwd: Path) -> bool:
    """셸이 펼칠 낱말: 펼침이 시작되는 폴더가 보호 폴더를 품거나 그 안이면 안 됨 (~/.*/* 로 ~/.ssh 를 읽는 것 등)."""
    from stoner import guard
    first = min(i for i, c in enumerate(raw) if c in "*?[{")
    lit = raw[:first]
    base = (lit.rsplit("/", 1)[0] or "/") if "/" in lit else "."
    p = guard._norm(base, str(cwd))
    return not any(_under(d, p) or _under(p, d) for d in _sensitive() + _stoner_data())


def git_sub(args: list[str], cwd: Path) -> tuple[int, Path] | None:
    """git 앞 옵션(-C·--no-pager·--no-optional-locks)을 건너뛴 하위 명령 위치와 저장소 폴더. 그 밖의 앞 옵션이면 None.
    '같은 종류 허용'의 종류(grant._head_key)도 이것으로 하위 명령을 읽음 (검사와 같은 해석)."""
    i, repo = 0, cwd
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "-C" and i + 1 < len(args):
            repo = repo / Path(args[i + 1]).expanduser()  # git 처럼 앞의 -C 에 이어 붙임 (절대 경로면 바뀜)
            i += 2
        elif args[i] in ("--no-pager", "--no-optional-locks"):
            i += 1
        else:
            return None  # -c·--git-dir·--exec-path·--config-env 등
    return (i, repo) if i < len(args) else None


def _git(args: list[str], cwd: Path) -> bool:
    found = git_sub(args, cwd)
    if found is None or args[found[0]] not in _GIT_SAFE:
        return False
    i, repo = found
    sub, rest = args[i], args[i + 1:]
    if any(_GIT_BAD_OPT.search(a) or _git_abbrev(a) for a in rest if a.startswith("-")):
        return False
    if sub == "branch":
        if any(a in ("-d", "-D", "-m", "-M", "-c", "-C", "-f", "-u", "--delete", "--move", "--copy", "--force",
                     "--edit-description", "--unset-upstream") or a.startswith("--set-upstream") for a in rest):
            return False
        value_opts = {"--contains", "--no-contains", "--merged", "--no-merged", "--points-at", "--sort", "--format",
                      "--list", "-l"}
        prev = None
        for a in rest:
            if not a.startswith("-") and prev not in value_opts and "--list" not in rest and "-l" not in rest:
                return False  # 위치 인자 = 새 브랜치 만들기
            prev = a
    if sub == "remote" and rest not in ([], ["-v"], ["--verbose"]) and not (rest[:1] == ["get-url"]):
        return False
    if sub == "worktree" and rest[:1] != ["list"]:
        return False
    if sub == "reflog" and rest[:1] not in ([], ["show"]) and not rest[0].startswith("-"):
        return False
    if sub == "stash" and rest[:1] not in (["list"], ["show"]):
        return False
    return _repo_conf_ok(repo)


_GIT_BAD_LONG = ("--output", "--ext-diff", "--textconv", "--exec", "--upload-pack", "--open-files-in-pager",
                 "--paginate")


def _abbrev(opt: str, longs: tuple) -> bool:
    """긴 옵션 줄임도 같은 옵션으로 봄 (git parse-options·getopt_long: --ext → --ext-diff, --out= → --output)."""
    name = opt.split("=", 1)[0]
    return name.startswith("--") and len(name) > 2 and any(full.startswith(name) for full in longs)


def _git_abbrev(opt: str) -> bool:
    return _abbrev(opt, _GIT_BAD_LONG)


def _short_has(opt: str, letters: str) -> bool:
    """묶은 짧은 옵션(-uo·-Ro)에 이 글자가 있는지. 값이 붙은 경우(-ofile)도 걸림 (안전한 쪽)."""
    return opt.startswith("-") and not opt.startswith("--") and any(c in opt[1:] for c in letters)


def _hooks_ok(git_dir: Path) -> bool:
    """.git/hooks 에 .sample 이 아닌 파일이 있으면 git status 등이 실행할 수 있음."""
    hooks = git_dir / "hooks"
    try:
        return not hooks.is_dir() or all(f.name.endswith(".sample") for f in hooks.iterdir())
    except OSError:
        return False


# ~- (OLDPWD)·~+ (PWD)·~N·~-N·~+N (디렉터리 스택): 셸이 펼치는 폴더를 여기서 알 수 없음 (expanduser 는 못 펼침).
# 낱말 맨 앞과 = : 뒤 (셸에 따라 --opt=~- 도 펼침)
_DIR_TILDE = re.compile(r"(?:^|[=:])~(?:[-+]|\d)")
_NESTED_SCAN_LIMIT = 20000  # 작업 폴더에서 하위 저장소를 찾을 때 볼 항목 수. 넘으면 자동 허용 안 함


def _gitfile_dirs(dot: Path) -> list[Path] | None:
    """'gitdir: …' 파일이 가리키는 git 폴더 (+ worktree 면 공용 폴더). 못 읽으면 None."""
    try:
        m = re.match(r"gitdir:\s*(.+)", dot.read_text().strip())
        if not m:
            return None
        gd = Path(m.group(1))
        gd = gd if gd.is_absolute() else (dot.parent / gd)
        dirs = [gd]
        common = gd / "commondir"
        if common.is_file():
            c = Path(common.read_text().strip())
            dirs.append(c if c.is_absolute() else gd / c)
        return dirs
    except (OSError, ValueError):  # 못 푸는 글자(UnicodeDecodeError)·NUL 이 든 경로도 못 읽음으로 봄
        return None


def _nested_git_dirs(root: Path) -> list[Path] | None:
    """작업 폴더 안 하위 저장소의 git 폴더들. 항목이 너무 많거나 못 읽으면 None (보수적으로)."""
    found, seen = [], 0
    try:
        for top, dirs, files in os.walk(root):
            seen += len(dirs) + len(files)
            if seen > _NESTED_SCAN_LIMIT:
                return None
            if Path(top) != root:
                if ".git" in dirs:
                    found.append(Path(top) / ".git")
                elif ".git" in files:
                    sub = _gitfile_dirs(Path(top) / ".git")
                    if sub is None:
                        return None
                    found += sub
            if ".git" in dirs:
                dirs.remove(".git")
    except OSError:
        return None
    return found


def git_location(start: Path) -> tuple[Path, list[Path]] | None | bool:
    """git 이 start 에서 찾을 저장소: (작업 트리 맨 위 또는 bare 폴더, git 폴더들 — worktree 면 공용 폴더 포함).
    저장소가 아니면 False, 못 읽으면 None (_repo_conf_ok 가 씀)."""
    try:
        d = start.resolve()
    except OSError:
        return None
    for cand in [d, *d.parents]:
        dot = cand / ".git"
        if (cand / "HEAD").is_file() and (cand / "config").is_file() and (cand / "objects").is_dir():
            return cand, [cand]
        if dot.is_dir():
            return cand, [dot]
        if dot.is_file():
            dirs = _gitfile_dirs(dot)
            return None if dirs is None else (cand, dirs)
    return False


def _repo_conf_ok(start: Path) -> bool:
    """저장소 설정(.git/config, worktree 면 공용 config 와 config.worktree)에 실행을 부르는 줄이 없는지, 훅 파일이 없는지.
    사용자 전역 설정(~/.gitconfig)은 사용자가 쓴 것이라 믿음. 저장소가 아니면 git 이 오류만 냄 → 됨.
    bare 저장소(.git 없이 HEAD·config·objects)도 그 폴더의 config 를 봄."""
    found = git_location(start)
    if found is False:
        return True
    if found is None:
        return False
    cand, git_dirs = found
    # submodule: git status 는 submodule 마다 그 안에서 git 을 다시 돌림 → .git/modules/** 의 config·훅도 같이 봄
    try:
        git_dirs += [c.parent for gd in list(git_dirs) if (gd / "modules").is_dir()
                     for c in (gd / "modules").rglob("config") if c.is_file()]
    except OSError:
        return False
    # 작업 폴더 안의 하위 저장소(sub/.git 폴더·파일)도. bare 저장소는 작업 폴더가 없음
    if git_dirs[0] != cand:
        nested = _nested_git_dirs(cand)
        if nested is None:
            return False  # 너무 크거나 못 읽음 → 자동 허용 안 함
        git_dirs += nested
    for gd in git_dirs:
        if not _hooks_ok(gd):
            return False
        for name in ("config", "config.worktree"):
            f = gd / name
            try:
                text = f.read_text(errors="replace") if f.exists() else ""
            except OSError:
                return False
            if _GIT_EXEC_CONF.search(text):
                return False
    return True


def _sqlite(args: list[str]) -> bool:
    flags, positional, it = set(), [], iter(args)
    for a in it:
        if a.startswith("-") and len(a) > 1:
            a = "-" + a.lstrip("-")
            if a in _SQLITE_VALUE_FLAGS:
                next(it, None)
            elif a in _SQLITE_FLAGS:
                flags.add(a)
            else:
                return False  # -cmd·-init·-A·-unsafe-testing·-deserialize 등
        else:
            positional.append(a)
    if "-readonly" not in flags or len(positional) < 2:
        return False  # SQL 이 없으면 표준 입력을 읽음
    for sql in positional[1:]:
        for stmt in sql.split("\n"):
            st = stmt.strip()
            if st.startswith(".") and not _SQLITE_DOTS.fullmatch(st):
                return False
        if _SQL_BAD.search(sql):
            return False
    return True


def _stoner(args: list[str]) -> bool:
    """-h·--help 는 stoner 바로 뒤나 하위 명령 바로 뒤의 마지막 낱말일 때만 (`-- -h` 는 argparse 에서 값이 되어 실제로 실행됨,
    REMAINDER 를 받는 하위 명령은 -- 없이도)."""
    if not args or "--" in args:
        return False
    if args in (["-h"], ["--help"]) or (len(args) == 2 and args[1] in ("-h", "--help") and not args[0].startswith("-")):
        return True
    if args[0] in _STONER_READ:
        return True
    sub, *rest = args
    if sub == "task":
        return rest in ([], ["list"], ["--json"], ["list", "--json"], ["--json", "list"])
    if sub in ("tag", "goal"):
        return not rest or (len(rest) == 2 and rest[0] == "show" and not rest[1].startswith("-"))
    if sub == "memo":
        # Any positional text adds a memo. Consume only values of known read filters.
        values = iter(rest)
        for option in values:
            if option in ("--all", "--by-kind"):
                continue
            if option not in ("--search", "--show", "--ticket", "--kind") or next(values, "-").startswith("-"):
                return False
        return True
    return args[:2] == ["net", "status"]


def _sed(args: list[str]) -> bool:
    scripts, i, files = [], 0, []
    while i < len(args):
        a = args[i]
        if a in ("-n", "-E", "-r", "--quiet", "--silent", "-u"):
            i += 1
        elif a == "-e" and i + 1 < len(args):
            scripts.append(args[i + 1])
            i += 2
        elif a.startswith("-"):
            return False  # -i·-f·-s 등
        else:
            files.append(a)
            i += 1
    if not scripts and files:
        scripts.append(files.pop(0))
    return bool(scripts) and all(all(_SED_CMD.fullmatch(part) for part in s.split(";")) for s in scripts)


def _awk(args: list[str]) -> bool:
    """옵션은 -F·-v 만 (gawk 의 -d·-o·--profile 등은 파일을 씀). 프로그램 글은 _AWK_BAD 로."""
    if any(_AWK_BAD.search(a) for a in args):
        return False
    i = 0
    while i < len(args) and args[i].startswith("-") and args[i] != "-":
        a = args[i]
        if a == "--":
            break
        if a in ("-F", "-v"):
            i += 2
        elif a.startswith(("-F", "-v")):
            i += 1
        else:
            return False
    return True


def _check(name: str, args: list[str], cwd: Path) -> bool:
    if name in _PLAIN:
        return True
    if name == "lsof":
        return all(_LSOF_OPT.fullmatch(a) for a in args if a.startswith(("-", "+")))
    if name in ("test", "["):  # -v·-R 이름: bash 가 배열 첨자(a[$(…)])를 계산하며 치환을 실행
        return not any(a in ("-v", "-R") for a in args)
    if name == "date":
        return not any(a.startswith("-s") or a.startswith("--set") for a in args)
    if name == "printf":
        return not any(a.startswith("-v") for a in args)
    if name == "uniq":
        return len([a for a in args if not a.startswith("-")]) <= 1  # 두 번째 이름은 출력 파일
    if name == "find":
        return not any(a.startswith(("-exec", "-ok", "-delete", "-fprint", "-fls")) for a in args)
    if name == "sort":  # 묶은 짧은 옵션(-uo out)·긴 옵션 줄임(--out=)도
        return not any(_short_has(a, "o") or _abbrev(a, ("--output", "--compress-program")) for a in args)
    if name == "tree":  # -o 출력 파일 · -R 은 폴더마다 00Tree.html 을 씀
        return not any(_short_has(a, "oR") or _abbrev(a, ("--output",)) for a in args)
    if name == "file":  # -C 컴파일·-m 마법 파일 (.mgc 를 씀·다른 파일을 읽음)
        return not any(_short_has(a, "Cm") or _abbrev(a, ("--compile", "--magic-file")) for a in args)
    if name in _SUMS:  # -c 는 목록 파일 속 경로를 읽음
        return not any(_short_has(a, "c") or _abbrev(a, ("--check",)) for a in args)
    if name == "rg":
        return not any(a.startswith(("--pre", "--hostname-bin", "-z", "--search-zip")) for a in args)
    if name == "jq":  # 환경변수·파일 이름·모듈 읽기도 막음
        return not any(a.startswith(("--rawfile", "--slurpfile", "-L", "--library", "--run-tests")) or
                       _JQ_BAD.search(a) for a in args)
    if name == "diff":
        return not any(a.startswith("--to-file") or a.startswith("--from-file") for a in args)
    if name == "sed":
        return _sed(args)
    if name == "awk":
        return _awk(args)
    if name == "git":
        return _git(args, cwd)
    if name == "sqlite3":
        return _sqlite(args)
    if name == "stoner":
        return _stoner(args)
    return name == "cd"


_OWN_VAR = re.compile(r"\$(?:([A-Za-z_]\w*)|\{([A-Za-z_]\w*)\})")


def _own_vars(w, assigned: set) -> bool:
    """낱말의 변수가 모두 같은 명령 앞에서 대입한 이름인지 (${x:-…}·${!x} 같은 확장은 안 됨)."""
    return all((m := _OWN_VAR.fullmatch(v)) and (m.group(1) or m.group(2)) in assigned for v in w.vars)


def _assign_ok(w) -> bool:
    """대입만 하는 낱말(out=$(…))의 이름이 셸 동작을 바꾸지 않는지. 이미 환경에 있는 이름은 바꾸면 뒤 명령에 넘어감."""
    name = w.value.split("=", 1)[0].rstrip("+")
    return not (name in _SHELL_VARS or name.upper() in _SHELL_VARS or name in os.environ
                or name.upper().startswith(_ENV_PREFIX))


def _stoner_bin(word: str) -> bool:
    try:
        return Path(word).expanduser().resolve() == (store.stoner_home() / "venv" / "bin" / "stoner").resolve()
    except OSError:
        return False


def command(text: str, cwd: str | None, depth: int = 0) -> str | None:
    """읽기만 하는 명령이면 이유(맨 앞 명령 이름들), 아니면 None. depth: 명령 치환 안쪽을 읽는 깊이."""
    from stoner import guard
    if not isinstance(text, str) or not text.strip() or len(text) > 4000 or depth > shellscan.MAX_DEPTH:
        return None
    try:
        simples, subs = shellscan.lex(text)
    except (shellscan.Unparsed, ValueError, IndexError):
        return None
    if guard._SECRET_CMD.search(text):
        return None
    if any(f"<({sub})" in text or f">({sub})" in text for sub in subs):
        return None  # 프로세스 치환: 파일 이름 자리에 들어가 경로 판정을 못 함
    here = Path(cwd) if cwd else Path.cwd()
    dirs = [here]  # 치환 안쪽 명령이 돌 수 있는 폴더 (앞의 cd 뒤)
    assigned: set[str] = set()  # 앞에서 대입한 이름 (값을 쓸 수 있는 변수)
    names = []
    moved, prev_sep = False, ""
    for idx, s in enumerate(simples):
        if s.heredocs or s.sep not in _SEPS:
            return None
        # 앞의 cd 가 실패해도 || ; 뒤 명령은 원래 폴더에서 돎 → 판정한 폴더와 달라짐
        if moved and s.sep in ("||", ";", "\n") and idx < len(simples) - 1:
            return None
        args, words, k = [], s.words, 0
        while k < len(words):
            w = words[k]
            if isinstance(w, str):  # 리다이렉트: 뒤 낱말이 대상
                core = w.lstrip("0123456789&")
                target = words[k + 1] if k + 1 < len(words) and isinstance(words[k + 1], shellscan.Word) else None
                if target is None or target.vars or "$()" in target.value or target.glob \
                        or _DIR_TILDE.search(target.value):
                    return None
                if core in (">", ">>", ">|") and target.value == "/dev/null":
                    pass
                elif core in (">&", "<&") and (target.value.isdigit() or target.value == "-"):
                    pass
                elif core == "<" and _path_ok(target.value, here, False):
                    pass
                else:
                    return None
                k += 2
                continue
            if _DIR_TILDE.search(w.value) or "(())" in w.value:
                return None  # 산술 $((x))·((…)): bash 는 변수 값을 다시 산술로 계산 (x='a[$(id)]' 의 치환을 실행)
            args.append(w)
            k += 1
        if not args:
            return None
        if not all(_own_vars(a, assigned) for a in args):
            return None
        dynamic = [bool(a.vars) or "$()" in a.value for a in args]
        if all(shellscan.is_assign(a) for a in args):  # 대입만 (out=$(git merge-tree …)): 값은 치환 판정으로
            if not all(_assign_ok(a) for a in args):
                return None
            assigned.update(a.value.split("=", 1)[0].rstrip("+") for a in args)
            prev_sep = s.sep
            continue
        head = args[0]
        if dynamic[0]:
            return None  # 명령 이름 자리가 변수·치환
        if any(dynamic[1:]):
            # 값을 모르는 낱말은 출력·비교만 하는 명령의 큰따옴표 안 인자로만 (printf 는 서식 자리 빼고: -v 가 될 수 있음)
            if head.value not in _VALUE_ONLY or any(a.bare or a.glob for a, d in zip(args, dynamic) if d) \
                    or (head.value == "printf" and dynamic[1]) \
                    or (head.value in ("test", "[") and any(
                        d and (args[i - 1].value not in _TEST_VALUE_OPS or dynamic[i - 1] or args[i - 1].quoted)
                        for i, d in enumerate(dynamic) if i > 0)):
                return None
            args = [a for a, d in zip(args, dynamic) if not d]
        if head.glob or (not head.quoted and shellscan._ASSIGN.match(head.value)):
            return None
        name = head.value
        if "/" in name:
            if not _stoner_bin(name):
                return None
            name = "stoner"
        rest = args[1:]
        if any(a.glob for a in rest) and name in _OPT_RISK:
            return None
        if any(a.glob and "{" in a.value for a in rest):
            return None  # brace 펼침 {~/.ssh/x,y}: 펼친 뒤의 경로를 여기서 알 수 없음
        values = [a.value for a in rest]
        if name == "cd":
            # && 로 이을 때만 폴더가 바뀐 것으로 봄 (파이프 안 cd 는 서브셸, || ; 는 cd 가 실패해도 다음이 돎)
            if len(values) > 1 or prev_sep == "|" or s.sep not in ("&&", ""):
                return None
            target = values[0] if values else "~"
            if target.startswith(("-", "+")):
                return None  # cd - (OLDPWD)·cd -P/-L (옵션, 인자 없으면 HOME)·cd +N/-N (zsh 디렉터리 스택)
            if not _path_ok(target, here, True):
                return None
            here = guard._norm(target, str(here))
            dirs.append(here)
            names.append("cd")
            moved, prev_sep = True, s.sep
            continue
        prev_sep = s.sep
        if not _check(name, values, here):
            return None
        lister = name in _LISTERS
        if not lister and _holds_protected(here):
            return None  # 홈 같은 곳에서 rg foo (경로 없이 cwd 전체를 읽음)
        # 하위 폴더 이름까지 보여 주는 것: ls -R, du (-s 가 없으면)
        recursive = (name == "ls" and any(_short_has(v, "R") or v == "--recursive" for v in values)) or \
            (name == "du" and not any(_short_has(v, "s") or v == "--summarize" for v in values))
        if recursive and not [v for v in values if not v.startswith("-")] and not _path_ok(".", here, True, True):
            return None
        for a in rest:
            v = a.value.split("=", 1)[1] if a.value.startswith("-") and "=" in a.value else a.value
            if v.startswith("-") and not v.startswith("--") and len(v) > 2 and not _path_ok(v[2:], here, lister):
                return None  # 붙여 쓴 짧은 옵션 값 (grep -f~/.ssh/id_rsa)
            if not v or (v.startswith("-") and not a.quoted):
                continue
            if a.glob and not _glob_ok(v, here):
                return None
            if not _path_ok(v, here, lister, recursive):
                return None
        if name not in names:
            names.append(name)
    for sub in subs:  # 명령 치환 안쪽도 읽기 전용이어야 함 (앞의 cd 뒤 어느 폴더에서 돌아도)
        for d in dirs:
            inner = command(sub, str(d), depth + 1)
            if inner is None:
                return None
            names += [n for n in inner.split(" · ") if n not in names]
    return " · ".join(names) or None
