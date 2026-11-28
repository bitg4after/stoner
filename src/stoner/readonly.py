"""읽기만 하는 Bash 명령 판정 (PreToolUse 에서 확인 창 없이 허용할지, guard.check).

허용 목록 방식: 아래에 적힌 명령·옵션 모양만 '읽기 전용' 으로 보고, 조금이라도 모르는 것이 섞이면 None (평소 흐름 —
stoner 보호·Claude Code 권한 판정이 그대로 봄). 틀리면 확인 없이 실행되므로 빠뜨려서 못 허용하는 쪽으로 기움.
- 문법: shellscan.lex 로 따옴표를 알고 나눔. 명령 치환·프로세스 치환·heredoc·변수·변수 지정·서브셸·백그라운드(&)·
  /dev/null 과 fd 복사 밖의 리다이렉트가 하나라도 있으면 None. && || ; | 줄바꿈으로 이은 조각은 하나씩 모두 맞아야 함.
- 명령별 함정: find -exec·-delete, sed -i·w·e, awk system·getline·출력, sort -o, rg --pre, sqlite3 점 명령·ATTACH·파일 함수,
  git 저장소 설정이 실행하는 것(core.fsmonitor·pager·외부 diff·textconv·filter·include).
- 경로: 비밀값·stoner 데이터(DB·로그·설정, guard._secret_label)·~/.config·~/Library·에이전트 설정 폴더는 안 봄.
  stoner 데이터는 stoner query·stoner log 로만 읽음 (main 설계: 파일·DB 를 직접 열지 않고 명령으로). 이름만 보는 ls·stat·du 는 예외.
  셸이 펼치는 * ? [ { 는 펼칠 수 있는 폴더가 보호 폴더를 품으면 None.
명령 글자로만 판정하므로 PATH 에 가짜 ls 를 심는 식은 막지 못함 (에이전트가 그런 파일을 쓰는 단계에서 따로 확인됨)."""
import re
from pathlib import Path

from stoner import shellscan, store

# 옵션·인자를 따지지 않아도 읽기만 하는 명령 (쓰는 옵션이 없음). 펼친 파일 이름이 옵션으로 읽혀도 해가 없음
_PLAIN = {"ls", "cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "pwd", "echo", "stat", "du", "df", "file",
          "readlink", "realpath", "basename", "dirname", "nl", "cut", "tr", "column", "cmp", "strings", "shasum",
          "md5", "sha256sum", "md5sum", "whoami", "id", "uname", "which", "true", "test", "[", "sleep", "ps", "pgrep",
          "comm", "rev", "fold", "expand", "od", "hexdump"}
_LISTERS = {"ls", "stat", "du", "pwd", "cd"}  # 이름·크기만 봄 → stoner 데이터 폴더도 됨
_OPT_RISK = {"rg", "sort", "find", "tree", "git", "sed", "awk", "jq", "diff", "uniq", "date", "printf", "sqlite3",
             "stoner"}  # 펼친 파일 이름이 옵션으로 읽히면 위험할 수 있음 → 셸 펼침 금지
_SEPS = {"", "&&", "||", ";", "|", "\n"}
_GIT_SAFE = {"status", "log", "show", "diff", "rev-parse", "ls-files", "blame", "describe", "shortlog", "cat-file",
             "branch", "remote", "worktree", "reflog", "stash"}
_GIT_BAD_OPT = re.compile(r"^--(?:output|ext-diff|textconv|exec|upload-pack|open-files-in-pager|paginate)|^-p$|^-O")
# 저장소 설정 중 읽기 명령이 실행하게 만드는 것. 이런 줄이 있는 저장소의 git 은 허용 안 함
_GIT_EXEC_CONF = re.compile(r"fsmonitor|pager|external|textconv|command|filter|include|\bdriver\b|askpass|"
                            r"untrackedcache", re.I)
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
_AWK_BAD = re.compile(r"system|getline|[|>]|close|fflush|ENVIRON|-f\b")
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


def _path_ok(raw: str, cwd: Path, lister: bool) -> bool:
    """낱말 하나를 경로로 보고 읽어도 되는지. 경로가 아닌 낱말(검색어 등)도 cwd 아래 이름으로 보고 같이 따짐 (안전한 쪽)."""
    from stoner import guard
    p = guard._norm(raw, str(cwd))
    if guard._SECRET_NAME.match(p.name) or any(_under(p, d) for d in _sensitive()):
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


def _git(args: list[str], cwd: Path) -> bool:
    i, repo = 0, cwd
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "-C" and i + 1 < len(args):
            repo = Path(args[i + 1]).expanduser() if Path(args[i + 1]).expanduser().is_absolute() \
                else cwd / args[i + 1]
            i += 2
        elif args[i] in ("--no-pager", "--no-optional-locks"):
            i += 1
        else:
            return False  # -c·--git-dir·--exec-path·--config-env 등
    if i >= len(args) or args[i] not in _GIT_SAFE:
        return False
    sub, rest = args[i], args[i + 1:]
    if any(_GIT_BAD_OPT.search(a) for a in rest if a.startswith("-")):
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


def _repo_conf_ok(start: Path) -> bool:
    """저장소 설정(.git/config, worktree 면 공용 config 와 config.worktree)에 실행을 부르는 줄이 없는지.
    사용자 전역 설정(~/.gitconfig)은 사용자가 쓴 것이라 믿음. 저장소가 아니면 git 이 오류만 냄 → 됨."""
    try:
        d = start.resolve()
    except OSError:
        return False
    for cand in [d, *d.parents]:
        dot = cand / ".git"
        if dot.is_dir():
            git_dirs = [dot]
            break
        if dot.is_file():
            try:
                m = re.match(r"gitdir:\s*(.+)", dot.read_text().strip())
            except OSError:
                return False
            if not m:
                return False
            gd = Path(m.group(1))
            gd = gd if gd.is_absolute() else (cand / gd)
            git_dirs = [gd]
            common = gd / "commondir"
            if common.is_file():
                c = Path(common.read_text().strip())
                git_dirs.append(c if c.is_absolute() else gd / c)
            break
    else:
        return True
    for gd in git_dirs:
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
    if "-h" in args or "--help" in args:
        return True
    if not args:
        return False
    if args[0] in _STONER_READ:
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
    return not any(_AWK_BAD.search(a) for a in args)


def _check(name: str, args: list[str], cwd: Path) -> bool:
    if name in _PLAIN:
        return True
    if name == "date":
        return not any(a.startswith("-s") or a.startswith("--set") for a in args)
    if name == "printf":
        return not any(a.startswith("-v") for a in args)
    if name == "uniq":
        return len([a for a in args if not a.startswith("-")]) <= 1  # 두 번째 이름은 출력 파일
    if name == "find":
        return not any(a.startswith(("-exec", "-ok", "-delete", "-fprint", "-fls")) for a in args)
    if name == "sort":
        return not any(a.startswith(("-o", "--output", "--compress-program")) for a in args)
    if name == "tree":
        return not any(a == "-o" or a.startswith("--output") for a in args)
    if name == "rg":
        return not any(a.startswith(("--pre", "--hostname-bin", "-z", "--search-zip")) for a in args)
    if name == "jq":
        return not any(a.startswith(("--rawfile", "--slurpfile", "-L", "--library", "--run-tests")) for a in args)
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


def _stoner_bin(word: str) -> bool:
    try:
        return Path(word).expanduser().resolve() == (store.stoner_home() / "venv" / "bin" / "stoner").resolve()
    except OSError:
        return False


def command(text: str, cwd: str | None) -> str | None:
    """읽기만 하는 명령이면 이유(맨 앞 명령 이름들), 아니면 None."""
    from stoner import guard
    if not isinstance(text, str) or not text.strip() or len(text) > 4000:
        return None
    try:
        simples, subs = shellscan.lex(text)
    except (shellscan.Unparsed, ValueError, IndexError):
        return None
    if subs or guard._SECRET_CMD.search(text):
        return None
    here = Path(cwd) if cwd else Path.cwd()
    names = []
    for s in simples:
        if s.heredocs or s.sep not in _SEPS:
            return None
        args, words, k = [], s.words, 0
        while k < len(words):
            w = words[k]
            if isinstance(w, str):  # 리다이렉트: 뒤 낱말이 대상
                core = w.lstrip("0123456789&")
                target = words[k + 1] if k + 1 < len(words) and isinstance(words[k + 1], shellscan.Word) else None
                if target is None or target.vars or target.glob:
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
            if w.vars or "$()" in w.value:
                return None
            args.append(w)
            k += 1
        if not args:
            return None
        head = args[0]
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
        values = [a.value for a in rest]
        if name == "cd":
            if len(values) > 1:
                return None
            target = values[0] if values else "~"
            if not _path_ok(target, here, True):
                return None
            here = guard._norm(target, str(here))
            names.append("cd")
            continue
        if not _check(name, values, here):
            return None
        lister = name in _LISTERS
        if not lister and _holds_protected(here):
            return None  # 홈 같은 곳에서 rg foo (경로 없이 cwd 전체를 읽음)
        for a in rest:
            v = a.value.split("=", 1)[1] if a.value.startswith("-") and "=" in a.value else a.value
            if not v or (v.startswith("-") and not a.quoted):
                continue
            if a.glob and not _glob_ok(v, here):
                return None
            if not _path_ok(v, here, lister):
                return None
        if name not in names:
            names.append(name)
    return " · ".join(names) or None
