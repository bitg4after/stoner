"""세션 자신의 작업 폴더(git worktree) 안에서만 일어나는 일인지 판정 (규격: docs/spec/remote-answer-v1.md#작업-폴더-안-편집).

원격 권한 알림의 위험 분류(remote.danger) 중 '비밀값' 은 명령·설명·파일 경로 글자에 token·secret 같은 낱말만 있어도 걸려서,
기능 worktree 안 소스를 고치는 평범한 확인도 '컴퓨터에서만' 이 됨. 실제로 하는 일이 아래 조건을 모두 만족하면
remote.classify 가 그 분류를 지워 일반 버튼을 담음. 모르는 것이 하나라도 섞이면 False (지금처럼 무거운 길) — 보수적으로.

- 대상 폴더: 이 세션이 기록한 worktree·cwd 의 git 저장소 맨 위 폴더. 단 설치된 stoner checkout(stoner_home/src 가 가리키는 곳·
  지금 도는 stoner 코드의 저장소), stoner 폴더·데이터 폴더, 에이전트 설정(~/.claude·~/.codex·~/.gemini)·~/.config·~/Library
  (launchd 포함), 홈 폴더 자체를 품거나 그 안에 있는 저장소는 제외. 경로는 모두 stoner 설정(store)에서 얻음 (고정 경로 없음).
- 파일 도구(Edit·Write·MultiEdit·NotebookEdit): 대상 파일이 그 폴더 안, .git 폴더 밖, 에이전트 지시·자동 실행 파일
  (guard.instruction_path)·비밀값 파일(guard.secret_path)이 아님. 링크는 따라간 실제 경로로 봄.
- Bash: shellscan.lex 로 읽어서, 조각마다 (a) 읽기 전용 명령(readonly 와 같은 판정) 또는 (b) 경로가 다 보이는 쓰기
  (cp·mv·mkdir·touch·tee, sed -i, cat·tee 의 heredoc, > >> 리다이렉트)이고 쓰는 곳이 모두 위 조건을 만족.
  명령 치환·변수·셸 펼침·인터프리터·네트워크·eval·백그라운드·모르는 명령은 False."""
import re
from pathlib import Path

from stoner import shellscan, store

# 쓰기 명령 → 받아 주는 짧은 옵션 글자 (값을 받는 옵션은 없음). 긴 옵션은 받지 않음 (--target-directory 등)
_WRITERS = {"cp": set("rRfpnvaiPLHX"), "mv": set("fnvi"), "mkdir": set("pv"), "touch": set("acm"), "tee": set("ai")}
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
    """이 세션의 작업 폴더들 (기록한 worktree·cwd 의 저장소 맨 위, 제외 폴더는 뺌)."""
    cands: list[Path] = []
    if session_id:
        sid = store.resolve_session(conn, session_id)
        cands += [Path(r[0]) for r in conn.execute(
            "SELECT worktree_path FROM session_worktree WHERE session_id IN (?, ?)", (session_id, sid))]
    if isinstance(cwd, str) and cwd:
        cands.append(Path(cwd))
    out: list[Path] = []
    for c in cands:
        root = git_root(_resolve(c))
        if root and root not in out and allowed_root(root):
            out.append(root)
    return out


def target_ok(path: Path, work: list[Path]) -> bool:
    """이 경로에 써도 '작업 폴더 안 편집' 인지."""
    from stoner import guard
    p = _resolve(path)
    root = next((r for r in work if _under(p, r)), None)
    if root is None or p == root:
        return False
    if ".git" in p.relative_to(root).parts:
        return False
    return not guard.instruction_path(p) and not guard.secret_path(p)


def edit(tool: str, data: dict, cwd: str | None, work: list[Path]) -> bool:
    from stoner import guard
    raw = data.get("file_path") or data.get("notebook_path")
    return isinstance(raw, str) and bool(raw) and bool(work) and target_ok(guard._norm(raw, cwd), work)


def _paths_ok(values: list[str], here: Path, work: list[Path]) -> bool:
    from stoner import guard
    return all(target_ok(guard._norm(v, str(here)), work) for v in values)


def _writer(name: str, values: list[str], here: Path, work: list[Path]) -> bool:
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
    return _paths_ok(paths, here, work)


def _sed_inplace(values: list[str], here: Path, work: list[Path]) -> bool | None:
    """sed -i 면 판정 (bool), 아니면 None (읽기 전용 sed 판정으로)."""
    from stoner import readonly
    rest, inplace, i = [], False, 0
    while i < len(values):
        v = values[i]
        if v == "-i" or v == "--in-place" or v.startswith("--in-place="):
            inplace = True
            if v == "-i" and i + 1 < len(values) and values[i + 1] == "":  # macOS: sed -i '' …
                i += 1
        elif v.startswith("-i") and re.fullmatch(r"-i[\w.~-]*", v):  # -i.bak (같은 폴더에 사본)
            inplace = True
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
    from stoner import guard, readonly
    if not work or not isinstance(command, str) or not command.strip() or len(command) > 4000:
        return False
    if not isinstance(cwd, str) or not cwd or guard._SECRET_CMD.search(command):
        return False
    try:
        simples, subs = shellscan.lex(command)
    except (shellscan.Unparsed, ValueError, IndexError):
        return False
    if subs or not simples:
        return False
    here, moved, prev_sep = Path(cwd), False, ""
    for idx, s in enumerate(simples):
        if s.sep not in readonly._SEPS:
            return False  # & (백그라운드)·;; 등
        if moved and s.sep in ("||", ";", "\n") and idx < len(simples) - 1:
            return False  # 앞의 cd 가 실패해도 다음이 원래 폴더에서 돎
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
                    return False
                if core in (">", ">>", ">|"):
                    if target.value != "/dev/null":
                        writes.append(target.value)
                elif core in (">&", "<&") and (target.value.isdigit() or target.value == "-"):
                    pass
                elif core == "<":
                    reads.append(target.value)
                else:
                    return False  # <<< · <> 등
                k += 2
                continue
            if w.vars or w.glob or "$()" in w.value or readonly._DIR_TILDE.search(w.value):
                return False  # 펼친 뒤의 값을 여기서 알 수 없음
            args.append(w)
            k += 1
        if not args:
            return False
        head = args[0]
        if (not head.quoted and shellscan._ASSIGN.match(head.value)) or "/" in head.value:
            return False
        name, rest = head.value, args[1:]
        values = [a.value for a in rest]
        if s.heredocs and name not in _HEREDOC_OK:
            return False
        if name == "cd":
            if len(values) > 1 or prev_sep == "|" or s.sep not in ("&&", "") or writes or reads:
                return False
            target = values[0] if values else "~"
            if target.startswith(("-", "+")) or not readonly._path_ok(target, here, True):
                return False
            here = guard._norm(target, str(here))
            moved, prev_sep = True, s.sep
            continue
        prev_sep = s.sep
        if name in _WRITERS:
            ok = _writer(name, values, here, work)
        elif name == "sed" and (inplace := _sed_inplace(values, here, work)) is not None:
            ok = inplace
        else:
            ok = _reads_ok(name, rest, here)
        if not ok:
            return False
        if not _paths_ok(writes, here, work) or not all(readonly._path_ok(r, here, False) for r in reads):
            return False
    return True
