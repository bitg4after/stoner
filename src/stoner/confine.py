"""세션 자신의 작업 폴더(git worktree) 안에서만 일어나는 일인지 판정 (규격: docs/spec/remote-answer-v1.md#작업-폴더-안-편집).

원격 권한 알림의 위험 분류(remote.danger) 중 '비밀값' 은 명령·설명·파일 경로 글자에 token·secret 같은 낱말만 있어도 걸려서,
기능 worktree 안 소스를 고치는 평범한 확인도 '컴퓨터에서만' 이 됨. 실제로 하는 일이 아래 조건을 모두 만족하면
remote.classify 가 그 분류를 지워 일반 버튼을 담음. 모르는 것이 하나라도 섞이면 False (지금처럼 무거운 길) — 보수적으로.

- 대상 폴더: 에이전트 런타임이 hook 에 넘긴 지금 cwd 의 git 저장소 맨 위 폴더 (작업 이력 기록은 쓰지 않음). 단 설치된 stoner checkout(stoner_home/src 가 가리키는 곳·
  지금 도는 stoner 코드의 저장소), stoner 폴더·데이터 폴더, 에이전트 설정(~/.claude·~/.codex·~/.gemini)·~/.config·~/Library
  (launchd 포함), 홈 폴더 자체를 품거나 그 안에 있는 저장소는 제외. 경로는 모두 stoner 설정(store)에서 얻음 (고정 경로 없음).
- 파일 도구(Edit·Write·MultiEdit·NotebookEdit): 대상 파일이 그 폴더 안, .git 폴더 밖, 에이전트 지시·자동 실행 파일
  (guard.instruction_path)·비밀값 파일(guard.secret_path)이 아님. 링크는 따라간 실제 경로로 봄.
- Bash: shellscan.lex 로 읽어서, 조각마다 (a) 읽기 전용 명령(readonly 와 같은 판정) 또는 (b) 경로가 다 보이는 쓰기
  (cp·mv·mkdir·touch·tee, sed -i, cat·tee 의 heredoc, > >> 리다이렉트)이고 쓰는 곳이 모두 위 조건을 만족.
  명령 치환·변수·셸 펼침·인터프리터·네트워크·eval·백그라운드·모르는 명령은 False.
- 쓰는 곳은 그 순간의 실제 대상: 링크를 따라간 경로와 링크 자체(부모만 따라간 경로) 둘 다, 하드링크(링크 수 2 이상)인 기존 파일은
  밖의 파일과 같은 내용이라 False. cp·mv 대상이 폴더면 그 안의 <폴더>/<이름>, 재귀·링크 옵션(-R·-a·-P·-L·-H)과 폴더 옮기기는 False.
  sed -i 는 사본(-i.bak)을 만들지 않는 꼴만 (macOS 의 맨 -i 는 다음 낱말을 사본 꼬리로 읽어서 False).
- cd 는 그 뒤가 실제로 그 폴더에서 돈다고 확정될 때만 따라감 (앞이 || 거나 뒤가 ;·|| 면 False).
- '같은 종류 허용'(grant.py)도 이 판정(scan)을 그대로 씀 — 따로 경로·cd 를 추적하지 않음. 단 쓰기 효과가 있는 조각은
  허용 대상이 아님 (여기 검사와 실제 실행 사이에 링크·폴더가 바뀌어도 막을 수 없어서, 사람이 매번 보는 일반 버튼에만 씀).
  읽기도 작업 폴더 안만 (scan 이 조각마다 알려 줌 — 2단계 일반 버튼은 사람이 보므로 밖 읽기도 됨)."""
import os
import re
import sys
from pathlib import Path

from stoner import shellscan, store

# 쓰기 명령 → 받아 주는 짧은 옵션 글자 (값을 받는 옵션은 없음). 긴 옵션은 받지 않음 (--target-directory 등)
_WRITERS = {"cp": set("fpnvi"), "mv": set("fnvi"), "mkdir": set("pv"), "touch": set("acm"), "tee": set("ai")}
_HEREDOC_OK = {"cat", "tee"}  # heredoc 본문을 글로만 씀
_SED_FLAGS = {"-n", "-E", "-r", "--quiet", "--silent", "-u"}


def _under(p: Path, base: Path) -> bool:
    s, b = str(p), str(base)
    return s == b or s.startswith(b.rstrip("/") + "/")


def _resolve(p: Path) -> Path:
    try:
        return p.resolve()
    except (OSError, RuntimeError):
        return p


def git_root(path: Path) -> Path | None:
    """path 를 품은 git 저장소의 맨 위 폴더 (.git 폴더·파일이 있는 곳). 없으면 None."""
    for cand in [path, *path.parents]:
        try:
            if (cand / ".git").exists():
                return cand
        except OSError:
            return None
    return None


def forbidden() -> list[Path]:
    """worktree 로 보지 않을 곳 (품거나 그 안이면 제외). 모두 stoner 설정에서 얻음."""
    from stoner import guard, readonly
    home = Path.home()
    dirs = [store.stoner_home(), store.data_dir(), store.legacy_data_dir(), *guard._code_dirs(), *readonly._sensitive(),
            home / ".claude", home / ".codex", home / ".gemini", home / ".config", home / "Library"]
    src = store.stoner_home() / "src"  # 설치 폴더의 소스 링크 → 설치된 checkout
    if src.exists():
        dirs.append(_resolve(src))
    for d in guard._code_dirs():  # 지금 도는 stoner 코드가 든 저장소 (편집 설치면 그 checkout 전체)
        if root := git_root(_resolve(d)):
            dirs.append(root)
    return [_resolve(d) for d in dirs]


def allowed_root(root: Path) -> bool:
    root = _resolve(root)
    if root == _resolve(Path.home()) or root == Path("/") or len(root.parts) < 3:
        return False
    return not any(_under(root, d) or _under(d, root) for d in forbidden())


def roots(conn, session_id: str | None, cwd: str | None) -> list[Path]:
    """이 세션의 작업 폴더: 에이전트 런타임이 hook 에 넘긴 지금 cwd 의 저장소 맨 위 (제외 폴더면 없음).
    session_worktree 기록은 쓰지 않음 — 도구 입력 글자(패치 대상처럼 보이는 경로 등)에서 뽑은 이력이라
    실제로 그곳에서 작업했는지 확인되지 않음. conn·session_id 는 부르는 쪽 호환용."""
    if not isinstance(cwd, str) or not cwd:
        return []
    root = git_root(_resolve(Path(cwd)))
    return [root] if root and allowed_root(root) else []


def _lexical(raw: str, here: Path) -> Path | None:
    """마지막 이름은 그대로 두고 부모만 따라간 경로 (링크 자체를 바꾸는 쓰기·이름 바꾸기의 대상)."""
    from stoner import guard
    p = Path(raw.replace("$HOME", str(Path.home())).replace("${HOME}", str(Path.home()))).expanduser()
    if not p.is_absolute():
        p = here / p
    if p.name in ("", ".", ".."):
        return None
    return guard._norm(str(p.parent), None) / p.name


def target_ok(path: Path, work: list[Path]) -> bool:
    """이 경로에 써도 '작업 폴더 안 편집' 인지 (링크를 따라간 실제 경로로 봄)."""
    from stoner import guard
    p = _resolve(path)
    root = next((r for r in work if _under(p, r)), None)
    if root is None or p == root:
        return False
    if ".git" in p.relative_to(root).parts:
        return False
    try:
        if p.is_file() and p.stat().st_nlink > 1:
            return False  # 하드링크: 밖의 다른 이름과 같은 파일일 수 있음
    except OSError:
        return False
    return not guard.instruction_path(p) and not guard.secret_path(p)


def write_ok(raw: str, here: Path, work: list[Path]) -> bool:
    """명령이 쓰는 경로(raw) 하나: 링크를 따라간 곳과 링크 자체 둘 다 작업 폴더 안이어야 함."""
    from stoner import guard
    lex = _lexical(raw, here)
    return lex is not None and target_ok(guard._norm(raw, str(here)), work) and target_ok(lex, work)


def edit(tool: str, data: dict, cwd: str | None, work: list[Path]) -> bool:
    raw = data.get("file_path") or data.get("notebook_path")
    if not isinstance(raw, str) or not raw or not work:
        return False
    here = Path(cwd) if isinstance(cwd, str) and cwd else None
    if here is None and not Path(raw).expanduser().is_absolute():
        return False
    return write_ok(raw, here or Path("/"), work)


def _paths_ok(values: list[str], here: Path, work: list[Path]) -> bool:
    return all(write_ok(v, here, work) for v in values)


def _writer(name: str, values: list[str], here: Path, work: list[Path]) -> bool:
    from stoner import guard
    flags, paths, plain = _WRITERS[name], [], False
    for v in values:
        if not plain and v == "--":
            plain = True
        elif not plain and v.startswith("-") and v != "-":
            if v.startswith("--") or not set(v[1:]) <= flags:
                return False
        else:
            paths.append(v)
    if not paths:
        return name == "tee"  # 파일 없이 화면으로만
    if name not in ("cp", "mv"):
        return _paths_ok(paths, here, work)
    if len(paths) < 2:
        return False
    *srcs, dest = paths
    dest_p = guard._norm(dest, str(here))
    if dest_p.is_dir():  # 실제로 쓰는 곳은 <폴더>/<원본 이름>
        names = [Path(src.rstrip("/")).name for src in srcs]
        if any(n in ("", ".", "..") for n in names):
            return False
        targets = [str(dest_p / n) for n in names]
    elif len(srcs) == 1 and not dest.endswith("/"):
        targets = [dest]
    else:
        return False
    if not _paths_ok(targets, here, work):
        return False
    if name == "mv":  # 원본도 바뀜 (이름이 사라짐). 폴더·링크를 옮기면 안의 것까지 바뀌어 False
        for src in srcs:
            lex = _lexical(src, here)
            if lex is None or lex.is_symlink() or lex.is_dir() or not write_ok(src, here, work):
                return False
    return True


def _sed_inplace(values: list[str], here: Path, work: list[Path]) -> bool | None:
    """sed -i 면 판정 (bool), 아니면 None (읽기 전용 sed 판정으로)."""
    from stoner import readonly
    rest, inplace, i = [], False, 0
    while i < len(values):
        v = values[i]
        if v == "-i" and i + 1 < len(values) and values[i + 1] == "":  # macOS: sed -i '' … (사본 없음)
            inplace = True
            i += 1
        elif v == "-i" or v == "--in-place":
            if sys.platform == "darwin":
                return False  # BSD sed 는 다음 낱말을 사본 꼬리로 읽음 (sed -i -e … → 파일-e 생김)
            inplace = True
        elif v.startswith(("-i", "--in-place=")):
            return False  # -i.bak 등: 사본 파일 (GNU 는 꼬리에 * 와 / 로 다른 폴더에도 씀)
        else:
            rest.append(v)
        i += 1
    if not inplace:
        return None
    scripts, files, i = [], [], 0
    while i < len(rest):
        a = rest[i]
        if a in _SED_FLAGS:
            i += 1
        elif a == "-e" and i + 1 < len(rest):
            scripts.append(rest[i + 1])
            i += 2
        elif a.startswith("-"):
            return False  # -f·-s·--follow-symlinks 등
        else:
            files.append(a)
            i += 1
    if not scripts and files:
        scripts.append(files.pop(0))
    if not files or not scripts:
        return False
    if not all(readonly._SED_CMD.fullmatch(part) for s in scripts for part in s.split(";")):
        return False  # w·e·r 등 다른 파일을 쓰거나 명령을 실행하는 sed 명령
    return _paths_ok(files, here, work)


def _reads_ok(name: str, rest: list, here: Path) -> bool:
    """readonly.command 의 인자 경로 판정과 같음 (이 조각은 읽기만 함)."""
    from stoner import readonly
    values = [a.value for a in rest]
    if not readonly._check(name, values, here):
        return False
    lister = name in readonly._LISTERS
    if not lister and readonly._holds_protected(here):
        return False
    recursive = name in ("ls", "du", "tree")  # 하위 이름까지 보일 수 있음 → 보수적으로 늘 재귀로 봄
    for a in rest:
        v = a.value.split("=", 1)[1] if a.value.startswith("-") and "=" in a.value else a.value
        if v.startswith("-") and not v.startswith("--") and len(v) > 2 and not readonly._path_ok(v[2:], here, lister):
            return False
        if not v or (v.startswith("-") and not a.quoted):
            continue
        if not readonly._path_ok(v, here, lister, recursive and lister):
            return False
    return True


def bash(command: str, cwd: str | None, work: list[Path]) -> bool:
    """명령이 하는 일이 읽기와 작업 폴더 안 쓰기뿐인지."""
    return scan(command, cwd, work) is not None


def _git_env_ok() -> bool:
    """git 이 저장소 위치·설정을 환경 변수(GIT_DIR·GIT_WORK_TREE·GIT_COMMON_DIR·GIT_CONFIG_* 등)로 받지 않는지.
    hook 은 에이전트의 환경을 물려받고 Bash 도구도 같은 환경에서 돎 → GIT_ 로 시작하는 변수가 하나라도 있으면
    git 이 어디를 읽을지 이 판정으로 확정할 수 없어 보수적으로 아님. 앞 명령이 셸 안에서 export 한 값은 hook 에
    안 보이는 한계가 있음 (명령문 안 대입·export 는 scan 이 이미 거절)."""
    return not any(k.startswith("GIT_") for k in os.environ)


# git 설정에서 작업 트리·설정 위치를 바꿀 수 있는 줄 (core.worktree, include·includeIf 의 path)
_GIT_REDIRECT_CONF = re.compile(r"^\s*(worktree|path)\s*=|^\s*\[\s*include", re.I | re.M)


def _verified_worktree(root: Path) -> tuple[Path, list[Path]] | None:
    """작업 폴더가 유효 경로를 git 을 흉내 내지 않고 확인할 수 있는 저장소면 (맨 위, [.git 폴더]).
    가장 단순한 꼴만: 맨 위에 진짜 .git 폴더(심볼릭 링크 아님)가 있고, 그 안에 commondir 도 config.worktree 도 없으며,
    config 에 core.worktree·include 가 없음. 연결 worktree(.git 파일)·bare 저장소·경로를 바꾸는 설정이 있는 저장소,
    메타데이터를 못 읽거나 못 푸는 저장소는 모두 아님 (그럴 때는 '같은 종류 허용' 대상이 아닐 뿐, 일반 확인은 그대로)."""
    from stoner import readonly
    try:
        found = readonly.git_location(root)
        if not found:
            return None
        top, dirs = found
        dot = top / ".git"
        if not _under(_resolve(top), _resolve(root)) or dot.is_symlink() or not dot.is_dir():
            return None  # 작업 폴더가 저장소가 아니면 git 이 바깥 저장소로 올라감 · .git 파일(연결 worktree)
        if [_resolve(d) for d in dirs] != [_resolve(dot)]:
            return None
        if (dot / "commondir").exists() or (dot / "config.worktree").exists():
            return None
        conf = dot / "config"
        text = conf.read_bytes().decode("utf-8") if conf.exists() else ""
        if _GIT_REDIRECT_CONF.search(text):
            return None
        return top, dirs
    except (OSError, ValueError):  # UnicodeDecodeError 포함
        return None


def _git_same_repo(start: Path, work: list[Path]) -> bool:
    """git 이 start 에서 찾을 저장소가 작업 폴더 자신의 저장소인지 ('같은 종류 허용' 용).
    계약: 허용 범위는 작업 폴더 안 (그 안의 .git 폴더 포함). git 을 흉내 내지 않고 확인할 수 있는 경우로만 제한:
    git 위치를 바꾸는 환경 변수가 없고(_git_env_ok), 작업 폴더가 단순한 일반 저장소이며(_verified_worktree),
    start 에서 찾는 저장소가 바로 그것 (바깥 저장소로 올라가거나 하위 저장소·.git 파일이면 아님).
    연결 worktree 는 지금은 대상이 아님 (공용 git 폴더가 밖에 있고 유효 경로를 git 처럼 풀어야 해서)."""
    from stoner import readonly
    if not _git_env_ok():
        return False
    try:
        mine = readonly.git_location(start)
    except (OSError, ValueError):
        return False
    if not mine:  # 못 읽음(None) · 저장소 아님(False) → 보수적으로 아님
        return False
    top, dirs = mine
    for r in work:
        theirs = _verified_worktree(r)
        if theirs and _resolve(top) == _resolve(theirs[0]) \
                and [_resolve(d) for d in dirs] == [_resolve(d) for d in theirs[1]]:
            return True
    return False


def _reads_inside(here: Path, values: list[str], reads: list[str], work: list[Path], name: str = "") -> bool:
    """이 조각이 읽을 수 있는 곳이 모두 작업 폴더 안인지 ('같은 종류 허용' 용, 보수적으로).
    도는 폴더(cd 뒤)·옵션이 아닌 인자·--opt=값 의 값·붙은 짧은 옵션 값(-Cdir)·< 입력을 모두 경로로 봄.
    git 은 -C 를 git 처럼 앞의 -C 에 이어 붙여(readonly.git_sub) 거치는 폴더마다 작업 폴더 안이어야 하고, 거기서 찾는
    저장소가 그 작업 폴더 자신의 것이어야 함 (_git_same_repo). 하위 명령 뒤 인자는 git 이 도는 그 폴더 기준으로 봄."""
    from stoner import guard, readonly

    def inside(p: Path) -> bool:
        p = _resolve(p)
        return any(_under(p, r) for r in work)

    if not inside(here):
        return False
    base, rest = here, values
    if name == "git":
        found = readonly.git_sub(values, here)
        if found is None:
            return False
        d, i = here, 0
        while i < found[0]:  # 앞 옵션: -C 값은 셸 cwd 가 아니라 앞의 -C 기준 (git_sub 와 같은 해석)
            if values[i] == "-C":
                d = d / Path(values[i + 1]).expanduser()
                if not inside(d):
                    return False
                i += 2
            else:
                i += 1
        if not _git_same_repo(found[1], work):
            return False
        base, rest = found[1], values[found[0]:]
    for v, at in [*((v, base) for v in rest), *((r, here) for r in reads)]:  # < 입력은 셸이 셸 cwd 기준으로 엶
        if v.startswith("--") and "=" in v:
            v = v.split("=", 1)[1]
        elif v.startswith("-") and len(v) > 2 and not v.startswith("--"):
            v = v[2:]
        elif v.startswith("-"):
            continue
        if v and not inside(guard._norm(v, str(at))):
            return False
    return True


def scan(command: str, cwd: str | None, work: list[Path]) -> list[tuple[str, list[str], bool, bool]] | None:
    """명령이 하는 일이 읽기와 작업 폴더 안 쓰기뿐이면 조각마다 (명령 이름, 인자, 쓰기 효과 여부, 읽는 곳이 다 작업 폴더 안인지),
    아니면 None (cd 는 뺌)."""
    from stoner import guard, readonly
    if not work or not isinstance(command, str) or not command.strip() or len(command) > 4000:
        return None
    if not isinstance(cwd, str) or not cwd or guard._SECRET_CMD.search(command):
        return None
    try:
        simples, subs = shellscan.lex(command)
    except (shellscan.Unparsed, ValueError, IndexError):
        return None
    if subs or not simples:
        return None
    here, moved, prev_sep, out = _resolve(Path(cwd)), False, "", []
    for idx, s in enumerate(simples):
        if s.sep not in readonly._SEPS:
            return None  # & (백그라운드)·;; 등
        if moved and s.sep in ("||", ";", "\n") and idx < len(simples) - 1:
            return None  # 앞의 cd 가 실패해도 다음이 원래 폴더에서 돎
        args, writes, reads, words, k = [], [], [], s.words, 0
        while k < len(words):
            w = words[k]
            if isinstance(w, str):  # 리다이렉트
                core = w.lstrip("0123456789&")
                if core in ("<<", "<<-"):  # heredoc: 구분자 낱말은 따로 빠짐, 본문은 s.heredocs
                    k += 1
                    continue
                target = words[k + 1] if k + 1 < len(words) and isinstance(words[k + 1], shellscan.Word) else None
                if target is None or target.vars or target.glob or readonly._DIR_TILDE.search(target.value):
                    return None
                if core in (">", ">>", ">|"):
                    if target.value != "/dev/null":
                        writes.append(target.value)
                elif core in (">&", "<&") and (target.value.isdigit() or target.value == "-"):
                    pass
                elif core == "<":
                    reads.append(target.value)
                else:
                    return None  # <<< · <> 등
                k += 2
                continue
            if w.vars or w.glob or "$()" in w.value or readonly._DIR_TILDE.search(w.value):
                return None  # 펼친 뒤의 값을 여기서 알 수 없음
            args.append(w)
            k += 1
        if not args:
            return None
        head = args[0]
        if (not head.quoted and shellscan._ASSIGN.match(head.value)) or "/" in head.value:
            return None
        name, rest = head.value, args[1:]
        values = [a.value for a in rest]
        if s.heredocs and name not in _HEREDOC_OK:
            return None
        if name == "cd":
            if len(values) > 1 or prev_sep in ("|", "||") or s.sep not in ("&&", "") or writes or reads:
                return None
            target = values[0] if values else "~"
            if target.startswith(("-", "+")) or not readonly._path_ok(target, here, True):
                return None
            here = guard._norm(target, str(here))
            moved, prev_sep = True, s.sep
            continue
        prev_sep = s.sep
        inplace = _sed_inplace(values, here, work) if name == "sed" else None
        # 쓰기 효과: 쓰기 명령·sed -i·> 리다이렉트 (tee 는 파일이 없어도 쓰기로 봄 — 보수적으로)
        out.append((name, values, bool(writes) or name in _WRITERS or inplace is not None,
                    _reads_inside(here, values, reads, work, name)))
        if name in _WRITERS:
            ok = _writer(name, values, here, work)
        elif inplace is not None:
            ok = inplace
        else:
            ok = _reads_ok(name, rest, here)
        if not ok:
            return None
        if not _paths_ok(writes, here, work) or not all(readonly._path_ok(r, here, False) for r in reads):
            return None
    return out
