"""M7 실행 프로필 (docs/design/m7.md): 승인을 요청하기 전에 실행 환경을 고정함.

프로필은 이름·개정 번호가 붙은 실행 환경: 절대 경로의 Python 3.12 (venv·uv 아님, 표준 라이브러리만), 도우미 명령을 찾을
폴더 (Homebrew bin 처럼 쓸 수 있는 폴더도 고를 수 있음), 넘길 언어 설정(LANG·LC_*). 저장은 터미널에서만 (stoner run profile save).

등록(`stoner run request --profile`)할 때 실행기와 스크립트가 부르는 도우미를 실제 경로·SHA-256 으로 고정하고 Python 설치
manifest(설치 prefix 전체의 상대 경로·해시: 표준 라이브러리·pyc·확장 모듈·libpython·프레임워크 Python·Python.app 포함,
site-packages 제외)를 만듦. listen 은 알릴 때 같은 값을 다시 만들어 메모리에 고정하고 승인 글에 보여 줌.
실행할 때는 0700 임시 폴더에 고정한 도우미만 승인한 이름으로 복사·재해시하고, 실행기와 manifest 를 다시 확인한 뒤
`python -I -S -B` 로 띄움 (PATH = 시스템 폴더 + 그 임시 폴더). 하나라도 다르면 실행하지 않음 → 다시 등록.

거부하는 것: 셸·동적 명령 선택, 프로세스를 숨겨 띄울 수 있는 모듈·내장 함수(getattr·exec 등)·star import,
셔뱅이 시스템 밖을 가리키는 도우미, 시스템(/usr/lib·/System, Linux 는 /lib·/usr/lib) 밖 동적 라이브러리·rpath 에 기대는
바이너리 도우미 (transitive).

막지 못하는 것: 같은 계정의 다른 프로세스가 마지막 확인과 실행 사이에 파일을 바꾸는 것 (승인 글이 경고함),
정적 검사가 찾지 못하는 방식(예: 표준 라이브러리 안의 다른 우회 경로)으로 스크립트가 프로그램을 띄우는 것 (승인 글이 경고함),
Python 설치의 확장 모듈이 읽는 설치 밖 동적 라이브러리 (예: Homebrew openssl)."""
import ast
import hashlib
import hmac
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from stoner import i18n

_EN = {
    "실행 프로필은 macOS·Linux 에서만 씀 (지금 {platform})": "run profiles are supported on macOS and Linux only (this is {platform})",
    "프로필 이름은 영문·숫자·._- 로 1~40자": "profile names are 1-40 characters of letters, digits and ._-",
    "Python 경로는 절대 경로여야 함": "the Python path must be absolute",
    "Python 실행기를 찾을 수 없음": "the Python interpreter does not exist",
    "가상 환경(venv)의 Python 은 쓸 수 없음 (설치된 Python 3.12 를 직접 지정)":
        "a virtual environment's Python is not supported (name an installed Python 3.12 directly)",
    "Python 3.12 실행 파일(python3.12)만 씀": "only a Python 3.12 executable (python3.12) is supported",
    "실행 가능한 바이너리 파일이 아님 (스크립트·래퍼는 안 됨)": "not an executable binary (scripts and wrappers are not supported)",
    "Python 3.12 설치의 표준 라이브러리(lib/python3.12/os.py)를 찾을 수 없음":
        "the Python 3.12 standard library (lib/python3.12/os.py) was not found next to the interpreter",
    "도우미 폴더 {i}번째가 없음": "helper directory #{i} does not exist",
    "{name} 은 로더 훅이라 프로필에 넣을 수 없음": "{name} is a loader hook and cannot be part of a profile",
    "{name} 은 패키지 인덱스·인증 값이라 프로필에 넣을 수 없음": "{name} is a package index or credential setting and cannot be part of a profile",
    "{name} 은 셸 주입 변수라 프로필에 넣을 수 없음": "{name} is a shell injection variable and cannot be part of a profile",
    "{name} 은 고정 값이라 프로필에 넣을 수 없음 (PATH 는 시스템 폴더 + 고정한 도우미)":
        "{name} is fixed and cannot be part of a profile (PATH is the system directories plus the pinned helpers)",
    "{name} 은 언어 설정이 아님 (LANG·LANGUAGE·LC_* 만)": "{name} is not a locale variable (LANG, LANGUAGE and LC_* only)",
    "{name} 값 형식이 언어 설정이 아님": "the value of {name} is not a locale name",
    "프로필 {name} 없음": "no run profile named {name}",
    "프로필 {name} 은 {python} 으로 실행하는 Python 스크립트만 (첫 줄 #!{python})":
        "profile {name} runs only Python scripts whose first line is #!{python}",
    "Python 구문 오류 (줄 {line})": "Python syntax error (line {line})",
    "표준 라이브러리가 아닌 모듈은 고정할 수 없음: {module}": "cannot pin a module outside the standard library: {module}",
    "상대 import 는 쓸 수 없음 (줄 {line})": "relative imports are not supported (line {line})",
    "동적(dynamic) 모듈 선택은 고정할 수 없음 (줄 {line})": "cannot pin a dynamic module selection (line {line})",
    "동적(dynamic) 명령 선택은 고정할 수 없음: {what} (줄 {line})": "cannot pin a dynamic command selection: {what} (line {line})",
    "쓸 수 있는 폴더의 절대 경로는 고정할 수 없음 → 이름으로 적을 것: {path} (줄 {line})":
        "cannot pin an absolute path outside the system directories; use the command name: {path} (line {line})",
    "도우미 {name} 을 시스템 폴더·프로필 폴더에서 찾을 수 없음 (줄 {line})":
        "helper {name} was not found in the system or profile directories (line {line})",
    "도우미 {name} 이 시스템 명령 {system} 과 이름이 겹침": "helper {name} collides with the system executable {system}",
    "도우미 {name} 이 여러 폴더에 있음: {paths}": "helper {name} exists in more than one directory: {paths}",
    "도우미 {name} 이 실행 가능한 일반 파일이 아님: {path}": "helper {name} is not an executable regular file: {path}",
    "도우미 {name} 이 다른 실행기·명령에 기댐 (transitive, #!{shebang}) → 고정할 수 없음":
        "helper {name} depends on another interpreter or command (transitive, #!{shebang}); cannot pin it",
    "도우미 {name} 이 너무 큼": "helper {name} is too large",
    "도우미 {name} 이 시스템 밖 동적 라이브러리에 기댐 (transitive, {dep}) → 고정할 수 없음":
        "helper {name} loads a library from outside the system directories (transitive, {dep}); cannot pin it",
    "도우미 {name} 이 셔뱅 스크립트도 Mach-O·ELF 바이너리도 아님 → 고정할 수 없음":
        "helper {name} is neither a shebang script nor a Mach-O or ELF binary; cannot pin it",
    "스크립트가 UTF-8 이 아님": "the script is not UTF-8",
    "도우미 {name} 이 등록 뒤 바뀜: {old} → {new}": "helper {name} changed after registration: {old} → {new}",
    "시스템 명령": "a system command",
    "도우미 {name} 이 등록 뒤 바뀜 (sha256 {old} → {new})": "helper {name} changed after registration (sha256 {old} → {new})",
    "도우미 {name} 복사본이 고정한 해시와 다름": "the staged copy of helper {name} does not match the pinned hash",
    "실행기가 등록 뒤 바뀜: {old} → {new}": "the interpreter changed after registration: {old} → {new}",
    "실행기가 등록 뒤 바뀜 (sha256 {old})": "the interpreter changed after registration (sha256 {old})",
    "Python 설치가 등록 뒤 바뀜: {what}": "the Python installation changed after registration: {what}",
}
t = i18n.translator(_EN)

PLATFORMS = ("darwin", "linux")
VERSION = "3.12"
EXE = f"python{VERSION}"
STDLIB = Path("lib") / EXE
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}")
LOCALE_VALUE = re.compile(r"[A-Za-z0-9_.@-]{1,64}")
HELPER_MAX = 64 * 1024 * 1024
MAGIC = (b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca")
# 프로필에 넣지 않고 미리 보기에서 '제외' 로 보여 주는 값 (이름만 보이고 값은 보이지 않음)
_LOADER = re.compile(r"^(PYTHON\w*|DYLD_\w+|LD_\w+|NODE_OPTIONS|NODE_PATH|PERL5\w*|PERLLIB|RUBYOPT|RUBYLIB|JAVA_TOOL_OPTIONS)$")
_INDEX = re.compile(r"^(PIP_\w+|UV_\w+|\w*_INDEX_URL|POETRY_\w+|TWINE_\w+|NPM_CONFIG_\w+|PDM_\w+|CONDA_\w+|NETRC)$", re.I)
_SHELL = re.compile(r"^(BASH_ENV|ENV|PROMPT_COMMAND|ZDOTDIR|SHELLOPTS|BASHOPTS|IFS|CDPATH|PS4|BASH_FUNC_\w+.*)$")
_FIXED = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "TMPDIR")
_LOCALE = re.compile(r"^(LANG|LANGUAGE|LC_[A-Z]+)$")
# 프로세스를 띄우는 호출: (모듈, 이름) → 인자 모양
_EXEC_LIST = {("subprocess", n) for n in ("run", "call", "check_call", "check_output", "Popen")}
_EXEC_ARGS = {("asyncio", "create_subprocess_exec")}
_SHELL_CALLS = {("os", "system"), ("os", "popen"), ("subprocess", "getoutput"), ("subprocess", "getstatusoutput"),
                ("asyncio", "create_subprocess_shell")}
_OTHER_CALLS = {("pty", "spawn"), ("os", "posix_spawn"), ("os", "posix_spawnp"), ("os", "startfile")}
_OS_PREFIX = ("exec", "spawn")
# 이 모듈 이름을 다른 곳에 넘기면(sp = subprocess, f(os)) 호출을 따라갈 수 없음
_SPAWN_MODULES = {"os", "posix", "subprocess", "asyncio", "pty"}
# 코드·프로세스를 문자열·바이트·다른 실행기로 띄울 수 있어 고정할 수 없는 모듈 (보수적인 목록, 정적 검사의 한계는 승인 글이 경고)
_DYNAMIC_MODULES = {"multiprocessing", "concurrent.futures.process", "builtins", "ctypes", "_ctypes", "_posixsubprocess",
                    "importlib", "runpy", "code", "codeop", "pickle", "_pickle", "marshal", "shelve", "pdb", "bdb",
                    "timeit", "cProfile", "profile", "trace", "doctest", "pydoc", "webbrowser", "ensurepip", "venv",
                    "idlelib", "test", "_xxsubinterpreters", "_interpreters", "_testcapi", "_testinternalcapi"}
# 이름으로 객체를 고르거나 문자열을 코드로 실행하는 내장 이름
_DYNAMIC_NAMES = {"getattr", "setattr", "delattr", "exec", "eval", "compile", "__import__", "__builtins__", "globals",
                  "locals", "vars", "breakpoint", "__loader__", "__spec__"}
# 어디에 붙어도 프로세스·숨은 모듈·프레임으로 이어지는 속성 이름 (shutil.os.system, loop.subprocess_exec, sys.modules ...)
# __x__ 속성(__dict__·__class__·__subclasses__ ...)도 모두 거부함
_DYNAMIC_ATTRS = {"os", "_os", "posix", "subprocess", "_subprocess", "pty", "asyncio", "subprocess_exec",
                  "subprocess_shell", "set_executable", "fork_exec", "modules", "_getframe", "f_globals", "f_builtins",
                  "f_locals", "f_back", "gi_frame", "cr_frame", "ag_frame", "tb_frame"}
# 바이너리 도우미가 읽어도 되는 동적 라이브러리 위치 (운영체제가 관리하는 곳)
_SYSTEM_LIBS = {"darwin": ("/usr/lib/", "/System/"), "linux": ("/lib/", "/lib64/", "/usr/lib/", "/usr/lib64/", "/lib32/",
                                                               "/usr/lib32/", "/libx32/", "/usr/libx32/")}


def _system_dirs() -> list[str]:
    from stoner import userrun
    return userrun.RUN_PATH.split(os.pathsep)


@dataclass
class Profile:
    name: str
    revision: int
    digest: str
    python: str                 # 실제 경로 (심볼릭 링크를 따라간 것)
    dirs: list[str]
    locale: dict[str, str] = field(default_factory=dict)


@dataclass
class Helper:
    name: str                   # 스크립트가 부르는 이름 (임시 폴더에 이 이름으로 복사)
    path: str                   # 실제 경로
    sha256: str


@dataclass
class Pins:
    """등록·알림 때 만든 고정 값. 같은 입력이면 같은 값 (to_json 으로 비교)."""
    profile: Profile
    python_sha: str
    helpers: list[Helper]
    prefix: str                 # Python 설치 prefix (실제 경로, 프레임워크면 Versions/3.12): manifest 의 기준
    manifest: dict[str, str] = field(repr=False)
    manifest_sha: str = ""

    def to_json(self) -> str:
        return json.dumps({"profile": [self.profile.name, self.profile.revision, self.profile.digest],
                           "python": [self.profile.python, self.python_sha],
                           "helpers": [[h.name, h.path, h.sha256] for h in self.helpers],
                           "prefix": [self.prefix, self.manifest_sha, len(self.manifest)]}, sort_keys=True)


# ---------- 값 확인 ----------

def _platform() -> None:
    if sys.platform not in PLATFORMS:
        raise ValueError(t("실행 프로필은 macOS·Linux 에서만 씀 (지금 {platform})", platform=sys.platform))


def sha_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _in_venv(path: Path) -> bool:
    return any((d / "pyvenv.cfg").exists() for d in (path.parent, path.parent.parent))


def python_path(python: str) -> Path:
    """직접 설치한 Python 3.12 실행기의 실제 경로. 실행하지 않고 모양으로만 확인 (실행기를 띄우면 무엇이든 할 수 있음)."""
    given = Path(python)
    if not given.is_absolute():
        raise ValueError(t("Python 경로는 절대 경로여야 함"))
    if _in_venv(given):
        raise ValueError(t("가상 환경(venv)의 Python 은 쓸 수 없음 (설치된 Python 3.12 를 직접 지정)"))
    try:
        real = given.resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValueError(t("Python 실행기를 찾을 수 없음")) from None
    if _in_venv(real):
        raise ValueError(t("가상 환경(venv)의 Python 은 쓸 수 없음 (설치된 Python 3.12 를 직접 지정)"))
    if real.name != EXE:
        raise ValueError(t("Python 3.12 실행 파일(python3.12)만 씀"))
    st = os.stat(real)
    if not stat.S_ISREG(st.st_mode) or not os.access(real, os.X_OK):
        raise ValueError(t("실행 가능한 바이너리 파일이 아님 (스크립트·래퍼는 안 됨)"))
    with open(real, "rb") as f:
        if f.read(4) not in MAGIC:
            raise ValueError(t("실행 가능한 바이너리 파일이 아님 (스크립트·래퍼는 안 됨)"))
    if not (real.parent.parent / STDLIB / "os.py").is_file():
        raise ValueError(t("Python 3.12 설치의 표준 라이브러리(lib/python3.12/os.py)를 찾을 수 없음"))
    return real


def _dirs(dirs) -> list[str]:
    """절대 경로만, 정규화·실제 경로·중복 없이. 빈 값·상대 경로는 뺌. 시스템 폴더는 늘 PATH 에 있으므로 뺌."""
    system = {str(Path(d).resolve()) for d in _system_dirs()}
    out: list[str] = []
    for i, d in enumerate(dirs, 1):
        if not d or not os.path.isabs(d):
            continue
        real = Path(os.path.normpath(d)).resolve()
        if not real.is_dir():
            raise ValueError(t("도우미 폴더 {i}번째가 없음", i=i))
        if str(real) not in out and str(real) not in system:
            out.append(str(real))
    return out


def blocked(name: str) -> str | None:
    """프로필에 넣을 수 없는 환경변수면 이유 (이름만 씀, 값은 쓰지 않음)."""
    if _LOADER.match(name):
        return t("{name} 은 로더 훅이라 프로필에 넣을 수 없음", name=name)
    if _INDEX.match(name):
        return t("{name} 은 패키지 인덱스·인증 값이라 프로필에 넣을 수 없음", name=name)
    if _SHELL.match(name):
        return t("{name} 은 셸 주입 변수라 프로필에 넣을 수 없음", name=name)
    if name in _FIXED:
        return t("{name} 은 고정 값이라 프로필에 넣을 수 없음 (PATH 는 시스템 폴더 + 고정한 도우미)", name=name)
    return None


def _locale(locale: dict | None) -> dict[str, str]:
    out = {}
    for name, value in (locale or {}).items():
        if why := blocked(name):
            raise ValueError(why)
        if not _LOCALE.match(name):
            raise ValueError(t("{name} 은 언어 설정이 아님 (LANG·LANGUAGE·LC_* 만)", name=name))
        if not isinstance(value, str) or not LOCALE_VALUE.fullmatch(value):
            raise ValueError(t("{name} 값 형식이 언어 설정이 아님", name=name))
        out[name] = value
    return dict(sorted(out.items()))


def _digest(name: str, python: str, dirs: list[str], locale: dict[str, str]) -> str:
    body = json.dumps({"name": name, "python": python, "dirs": dirs, "locale": locale}, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()


# ---------- 저장·조회 ----------

def save(conn: sqlite3.Connection, name: str, python: str, dirs=(), locale: dict | None = None, now: float | None = None) -> Profile:
    """새 개정을 저장함 (같은 이름의 앞 개정은 남음 → 그 개정으로 등록한 요청은 실행할 때 거부됨). 커밋은 부른 쪽.
    개정 번호는 한 문장으로 정함 (동시에 저장해도 같은 번호가 두 번 나오지 않음)."""
    import time
    _platform()
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise ValueError(t("프로필 이름은 영문·숫자·._- 로 1~40자"))
    real = str(python_path(str(python)))
    clean_dirs = _dirs(list(dirs))
    clean_locale = _locale(locale)
    digest = _digest(name, real, clean_dirs, clean_locale)
    revision = conn.execute(
        "INSERT INTO run_profile (name, revision, python, dirs, locale, digest, created_at) "
        "SELECT ?, COALESCE(MAX(revision), 0) + 1, ?, ?, ?, ?, ? FROM run_profile WHERE name = ? RETURNING revision",
        (name, real, json.dumps(clean_dirs), json.dumps(clean_locale), digest, now or time.time(), name)).fetchone()[0]
    return Profile(name, revision, digest, real, clean_dirs, clean_locale)


def _profile(row) -> Profile:
    return Profile(row[0], row[1], row[5], row[2], json.loads(row[3]), json.loads(row[4]))


def get(conn: sqlite3.Connection, name: str, revision: int | None = None) -> Profile | None:
    """이름의 마지막 개정 (revision 을 주면 그 개정)."""
    sql = "SELECT name, revision, python, dirs, locale, digest FROM run_profile WHERE name = ?"
    row = conn.execute(sql + (" AND revision = ?" if revision is not None else " ORDER BY revision DESC LIMIT 1"),
                       (name, revision) if revision is not None else (name,)).fetchone()
    return _profile(row) if row else None


def current(conn: sqlite3.Connection, name: str, revision: int | None, digest: str | None) -> Profile | None:
    """등록한 개정이 지금도 마지막 개정이고 내용이 같으면 그 프로필, 아니면 None (다시 등록해야 함)."""
    p = get(conn, name)
    if p is None or p.revision != revision or not hmac.compare_digest(p.digest, digest or ""):
        return None
    if _digest(p.name, p.python, p.dirs, p.locale) != p.digest:  # 표의 값을 직접 고침
        return None
    return p


def listing(conn: sqlite3.Connection) -> list[Profile]:
    return [_profile(r) for r in conn.execute(
        "SELECT name, revision, python, dirs, locale, digest FROM run_profile p "
        "WHERE revision = (SELECT MAX(revision) FROM run_profile WHERE name = p.name) ORDER BY name")]


def preview(environ) -> dict:
    """로그인 환경(이 CLI 를 띄운 셸의 환경변수)에서 프로필에 넣을 수 있는 값. 셸·시작 파일을 실행하지 않음.
    excluded: 넣을 수 없는 값의 이름 → 이유 (값은 보이지 않음)."""
    dirs: list[str] = []
    system = {str(Path(d).resolve()) for d in _system_dirs()}
    for d in str(environ.get("PATH", "")).split(os.pathsep):
        if not d or not os.path.isabs(d):
            continue
        real = Path(os.path.normpath(d)).resolve()
        if real.is_dir() and str(real) not in dirs and str(real) not in system:
            dirs.append(str(real))
    locale = {k: v for k, v in environ.items() if _LOCALE.match(k) and isinstance(v, str) and LOCALE_VALUE.fullmatch(v)}
    excluded = {k: why for k in sorted(environ) if k not in _FIXED and (why := blocked(k))}
    return {"dirs": dirs, "locale": dict(sorted(locale.items())), "excluded": excluded}


# ---------- Python 설치 manifest ----------

def prefix_of(python: str | Path) -> Path:
    """실행기(실제 경로)의 설치 prefix: <prefix>/bin/python3.12. 프레임워크 설치면 Python.framework/Versions/3.12."""
    return Path(python).parent.parent


def manifest(prefix: Path) -> dict[str, str]:
    """설치 prefix 의 모든 파일 (상대 경로 → sha256): 표준 라이브러리 .py·__pycache__ 의 .pyc·lib-dynload 의 확장 모듈,
    실행기가 링크하는 libpython·프레임워크 Python·Resources/Python.app 포함. lib/python3.12/site-packages 는 -S 로 import
    경로에 없어서 뺌. 심볼릭 링크는 가리키는 곳을 적음 (따라가지 않음). 이 계정이 읽을 수 없는 파일·폴더
    (python.org 설치의 root 전용 _CodeSignature 등)는 내용 대신 소유자·권한·크기·시각·inode 를 적음."""
    out: dict[str, str] = {}

    def unreadable(path: str) -> str:
        st = os.lstat(path)
        return f"unreadable:{st.st_uid}:{st.st_mode:o}:{st.st_size}:{st.st_mtime_ns}:{st.st_ino}"

    def skipped(e: OSError) -> None:  # 목록을 읽을 수 없는 폴더
        if e.filename and os.path.lexists(e.filename):
            out[str(Path(e.filename).relative_to(prefix)) + "/"] = unreadable(e.filename)
        else:
            raise e

    for root, dirs, files in os.walk(prefix, onerror=skipped):
        rel = Path(root).relative_to(prefix)
        if rel == STDLIB:
            dirs[:] = [d for d in dirs if d != "site-packages"]
        dirs.sort()
        for name in [*files, *(d for d in dirs if os.path.islink(os.path.join(root, d)))]:
            path = os.path.join(root, name)
            key = str(rel / name)
            if os.path.islink(path):
                out[key] = "link:" + os.readlink(path)
            else:
                try:
                    out[key] = sha_file(path)
                except PermissionError:
                    out[key] = unreadable(path)
    return out


def manifest_sha(m: dict[str, str]) -> str:
    return hashlib.sha256("".join(f"{k}\0{v}\n" for k, v in sorted(m.items())).encode()).hexdigest()


def manifest_diff(old: dict[str, str], new: dict[str, str]) -> str:
    changed = sorted(k for k in old.keys() & new.keys() if old[k] != new[k])
    added, gone = sorted(new.keys() - old.keys()), sorted(old.keys() - new.keys())
    parts = [*(f"~{k}" for k in changed[:3]), *(f"+{k}" for k in added[:3]), *(f"-{k}" for k in gone[:3])]
    return ", ".join(parts) or "?"


# ---------- 스크립트가 부르는 도우미 ----------

class _Calls(ast.NodeVisitor):
    """스크립트의 import 와 프로세스 호출 (리터럴만). 고정할 수 없는 것은 ValueError."""

    def __init__(self):
        self.modules: dict[str, str] = {}     # 이름 → 모듈 (import subprocess as sp → sp: subprocess)
        self.funcs: dict[str, tuple[str, str]] = {}  # from subprocess import run → run: (subprocess, run)
        self.programs: list[tuple[str, int]] = []
        self.imports: list[tuple[str, int]] = []
        self._called: set[int] = set()
        self._bases: set[int] = set()   # 속성의 바탕인 이름 (os.environ 의 os): 모듈을 다른 데 넘긴 것이 아님
        self._consts: set[int] = set()  # asyncio.subprocess (뒤에 PIPE·STDOUT·DEVNULL 만 읽음)

    def _module(self, module: str, line: int) -> None:
        """import 하는 모듈 확인: 코드·프로세스를 숨겨 띄울 수 있는 모듈이면 거부."""
        parts = module.split(".")
        if any(".".join(parts[:i]) in _DYNAMIC_MODULES for i in range(1, len(parts) + 1)):
            raise ValueError(t("동적(dynamic) 명령 선택은 고정할 수 없음: {what} (줄 {line})", what=f"import {module}", line=line))
        self.imports.append((module, line))

    def visit_Import(self, node):
        for a in node.names:
            self._module(a.name, node.lineno)
            self.modules[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]

    def visit_ImportFrom(self, node):
        if node.level:
            raise ValueError(t("상대 import 는 쓸 수 없음 (줄 {line})", line=node.lineno))
        module = node.module or ""
        self._module(module, node.lineno)
        for a in node.names:
            if a.name == "*":  # 어떤 이름이 들어오는지 알 수 없음 (from os import * → system(...))
                raise self._dynamic(f"from {module} import *", node)
            self._module(f"{module}.{a.name}", node.lineno)  # from multiprocessing import ... / from concurrent.futures import process
            if a.name in _DYNAMIC_ATTRS or a.name in _DYNAMIC_NAMES:  # from asyncio import subprocess, from sys import modules
                raise self._dynamic(f"from {module} import {a.name}", node)
            self.funcs[a.asname or a.name] = (module, a.name)

    @staticmethod
    def _norm(mod: str) -> str:
        top = mod.split(".")[0]
        return {"posix": "os"}.get(top, top) if top in _SPAWN_MODULES else mod

    def _target(self, node) -> tuple[str, str] | None:
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in self.modules:
            return self._norm(self.modules[node.value.id]), node.attr
        if isinstance(node, ast.Name) and node.id in self.funcs:
            mod, name = self.funcs[node.id]
            return self._norm(mod), name
        return None

    @staticmethod
    def _spawns(target) -> bool:
        mod, name = target
        return (target in _EXEC_LIST or target in _EXEC_ARGS or target in _SHELL_CALLS or target in _OTHER_CALLS
                or mod == "os" and name.startswith(_OS_PREFIX))

    def _dynamic(self, what: str, node) -> ValueError:
        return ValueError(t("동적(dynamic) 명령 선택은 고정할 수 없음: {what} (줄 {line})", what=what, line=node.lineno))

    def visit_Call(self, node):
        func = node.func
        if isinstance(func, ast.Name) and func.id == "__import__":  # 리터럴이어도 결과 모듈을 따라갈 수 없음
            raise ValueError(t("동적(dynamic) 모듈 선택은 고정할 수 없음 (줄 {line})", line=node.lineno))
        target = self._target(func)
        if target and self._spawns(target):
            self._called.add(id(func))
            what = ".".join(target)
            if target in _SHELL_CALLS or target in _OTHER_CALLS or target[0] == "os":
                raise self._dynamic(what, node)
            for kw in node.keywords:
                if kw.arg in ("shell", "executable", "env") or kw.arg is None:
                    raise self._dynamic(f"{what}({kw.arg or '**'}=…)", node)
            if target in _EXEC_ARGS:
                first = node.args[0] if node.args else None
            else:
                arg = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "args"), None)
                if isinstance(arg, (ast.List, ast.Tuple)) and arg.elts and not any(isinstance(e, ast.Starred) for e in arg.elts):
                    first = arg.elts[0]
                else:
                    first = arg if isinstance(arg, ast.Constant) else None
            if not (isinstance(first, ast.Constant) and isinstance(first.value, str) and first.value.strip()):
                raise self._dynamic(what, node)
            self.programs.append((first.value, node.lineno))
        self.generic_visit(node)

    def visit_Attribute(self, node):
        target = self._target(node)
        if target and self._spawns(target) and id(node) not in self._called:
            raise self._dynamic(".".join(target), node)  # f = subprocess.run 처럼 이름을 다른 데 넘김
        attr = node.attr
        if attr.startswith("__") and attr.endswith("__"):  # os.__dict__['system'], ().__class__.__subclasses__()
            raise self._dynamic(f".{attr}", node)
        inner = node.value
        if (attr in ("PIPE", "STDOUT", "DEVNULL") and isinstance(inner, ast.Attribute) and inner.attr == "subprocess"
                and self._target(inner) is not None and self._target(inner)[0] == "asyncio"):
            self._consts.add(id(inner))  # asyncio.subprocess.PIPE: 상수만 읽음
        elif attr in _DYNAMIC_ATTRS and id(node) not in self._consts:  # shutil.os.system, loop.subprocess_exec, sys.modules
            raise self._dynamic(f".{attr}", node)
        if isinstance(inner, ast.Name):
            self._bases.add(id(inner))
            self.visit_Name(inner)
        else:
            self.visit(inner)

    def visit_Name(self, node):
        target = self._target(node)
        if target and self._spawns(target) and id(node) not in self._called:
            raise self._dynamic(".".join(target), node)
        if node.id in _DYNAMIC_NAMES:  # getattr(subprocess, 'run'), exec("..."), __builtins__.__import__
            raise self._dynamic(node.id, node)
        if (node.id in self.modules and self._norm(self.modules[node.id]).split(".")[0] in _SPAWN_MODULES
                and id(node) not in self._bases):  # sp = subprocess; f(os): 넘긴 곳의 호출을 따라갈 수 없음
            raise self._dynamic(node.id, node)


def scan(source: str) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    """(부르는 프로그램 [(이름, 줄)], import [(모듈, 줄)]). 고정할 수 없으면 ValueError."""
    try:
        tree = ast.parse(source, feature_version=(3, 12))
    except SyntaxError as e:
        raise ValueError(t("Python 구문 오류 (줄 {line})", line=e.lineno)) from None
    calls = _Calls()
    # Call 을 Attribute·Name 보다 먼저 보게 (호출된 함수 이름은 '다른 데 넘김' 이 아님)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            target = calls._target(node.func) if isinstance(node.func, (ast.Attribute, ast.Name)) else None
            if target and calls._spawns(target):
                calls._called.add(id(node.func))
    calls.visit(tree)
    return calls.programs, calls.imports


def _shebang(path: str) -> list[str] | None:
    with open(path, "rb") as f:
        head = f.read(256)
    if not head.startswith(b"#!"):
        return None
    return head[2:].split(b"\n", 1)[0].decode("utf-8", "replace").split()


def _system(name: str) -> str | None:
    return shutil.which(name, path=os.pathsep.join(_system_dirs()))


# ---------- 바이너리 도우미가 읽는 동적 라이브러리 (Mach-O load command, ELF dynamic section) ----------

_LC_DYLIB = {0xC, 0xE, 0x20, 0x80000018, 0x8000001F, 0x80000023}  # LOAD_DYLIB, LOAD_DYLINKER, LAZY, WEAK, REEXPORT, UPWARD
_LC_RPATH, _LC_DYLD_ENV = 0x8000001C, 0x27


def _cstr(data: bytes, start: int, end: int) -> str:
    if not 0 <= start < min(end, len(data)):
        raise ValueError("bad offset")
    return data[start:min(end, len(data))].split(b"\0", 1)[0].decode("utf-8", "replace")


def _macho(data: bytes, off: int) -> list[str]:
    """Mach-O 한 조각의 의존성: 라이브러리·dyld 경로, 'rpath:<경로>', 'env:<값>'."""
    u32 = lambda p: int.from_bytes(data[p:p + 4], "little")  # noqa: E731
    magic = data[off:off + 4]
    header = 32 if magic == b"\xcf\xfa\xed\xfe" else 28 if magic == b"\xce\xfa\xed\xfe" else 0
    if not header:
        raise ValueError("not mach-o")
    out, p = [], off + header
    for _ in range(min(u32(off + 16), 4096)):
        cmd, size = u32(p) & 0xFFFFFFFF, u32(p + 4)
        if size < 8 or p + size > len(data):
            raise ValueError("bad load command")
        if cmd in _LC_DYLIB:
            out.append(_cstr(data, p + u32(p + 8), p + size))
        elif cmd == _LC_RPATH:
            out.append("rpath:" + _cstr(data, p + u32(p + 8), p + size))
        elif cmd == _LC_DYLD_ENV:
            out.append("env:" + _cstr(data, p + u32(p + 8), p + size))
        p += size
    return out


def _elf(data: bytes) -> list[str]:
    """ELF 의 의존성: 'interp:<로더>', DT_NEEDED 이름, 'rpath:<경로>' (DT_RPATH·DT_RUNPATH, ':' 로 나눔)."""
    wide, order = data[4] == 2, "little" if data[5] == 1 else "big"
    num = lambda p, n: int.from_bytes(data[p:p + n], order)  # noqa: E731
    w = 8 if wide else 4
    phoff, phentsize, phnum = (num(32, 8), num(54, 2), num(56, 2)) if wide else (num(28, 4), num(42, 2), num(44, 2))
    loads, dynamic, out = [], None, []
    for i in range(min(phnum, 512)):
        p = phoff + i * phentsize
        kind = num(p, 4)
        if wide:
            offset, vaddr, filesz = num(p + 8, 8), num(p + 16, 8), num(p + 32, 8)
        else:
            offset, vaddr, filesz = num(p + 4, 4), num(p + 8, 4), num(p + 16, 4)
        if kind == 1:
            loads.append((vaddr, offset, filesz))
        elif kind == 2:
            dynamic = (offset, filesz)
        elif kind == 3:
            out.append("interp:" + _cstr(data, offset, offset + filesz))
    if dynamic is None:
        return out
    entries = [(num(q, w), num(q + w, w)) for q in range(dynamic[0], dynamic[0] + dynamic[1] - 2 * w + 1, 2 * w)]
    strtab = next((v for tag, v in entries if tag == 5), None)
    if strtab is None:
        raise ValueError("no string table")
    base = next((off + strtab - va for va, off, size in loads if va <= strtab < va + size), None)
    if base is None:
        raise ValueError("bad string table")
    for tag, v in entries:
        if tag == 0:
            break
        if tag == 1:
            out.append(_cstr(data, base + v, len(data)))
        elif tag in (15, 29):
            out.extend("rpath:" + part for part in _cstr(data, base + v, len(data)).split(":"))
    return out


def binary_deps(data: bytes) -> list[str]:
    """바이너리의 동적 링크 의존성 (실행하지 않고 헤더만 읽음). Mach-O·ELF 가 아니면 ValueError."""
    if data[:4] in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe"):
        return _macho(data, 0)
    if data[:4] in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):  # fat: 조각마다
        n, wide = int.from_bytes(data[4:8], "big"), data[3] == 0xBF
        if not 0 < n <= 16:
            raise ValueError("bad fat header")
        size = 32 if wide else 20
        out: list[str] = []
        for i in range(n):
            p = 8 + i * size + 8
            off = int.from_bytes(data[p:p + 8], "big") if wide else int.from_bytes(data[p:p + 4], "big")
            out += _macho(data, off)
        return out
    if data[:4] == b"\x7fELF":
        return _elf(data)
    raise ValueError("unknown binary")


def outside_system(deps: list[str]) -> str | None:
    """시스템 밖을 가리키는 첫 의존성 (없으면 None). @rpath·@loader_path·$ORIGIN·상대 경로, rpath·DYLD 환경도 밖으로 봄."""
    allowed = _SYSTEM_LIBS.get(sys.platform, ())
    for dep in deps:
        kind, _, path = dep.partition(":") if dep.startswith(("rpath:", "env:", "interp:")) else ("", "", dep)
        if kind == "env":
            return dep
        if not kind and "/" not in path and sys.platform == "linux":
            continue  # DT_NEEDED 이름: ld.so 가 시스템 폴더에서 찾음 (자식에게 LD_* 를 넘기지 않음)
        normal = os.path.normpath(path) + "/"
        if not path.startswith("/") or ".." in path.split("/") or not normal.startswith(allowed):
            return dep
    return None


def resolve_helper(profile: Profile, name: str, line: int = 0) -> Helper | None:
    """이름 → 고정할 도우미 (시스템 명령이면 None). 프로필 폴더에서 정확히 한 곳에 있어야 함."""
    found = [os.path.join(d, name) for d in profile.dirs
             if os.path.isfile(os.path.join(d, name)) and os.access(os.path.join(d, name), os.X_OK)]
    system = _system(name)
    if system:
        if found:
            raise ValueError(t("도우미 {name} 이 시스템 명령 {system} 과 이름이 겹침", name=name, system=system))
        return None
    if not found:
        raise ValueError(t("도우미 {name} 을 시스템 폴더·프로필 폴더에서 찾을 수 없음 (줄 {line})", name=name, line=line))
    if len(found) > 1:
        raise ValueError(t("도우미 {name} 이 여러 폴더에 있음: {paths}", name=name,
                           paths=", ".join(str(Path(p).resolve()) for p in found)))
    real = Path(found[0]).resolve()
    st = os.stat(real)
    if not stat.S_ISREG(st.st_mode) or not os.access(real, os.X_OK):
        raise ValueError(t("도우미 {name} 이 실행 가능한 일반 파일이 아님: {path}", name=name, path=real))
    if st.st_size > HELPER_MAX:
        raise ValueError(t("도우미 {name} 이 너무 큼", name=name))
    if (args := _shebang(str(real))) is not None:
        exe = args[0] if args else ""
        system_dirs = [str(Path(d).resolve()) for d in _system_dirs()]
        ok = bool(args) and os.path.dirname(exe) in _system_dirs() + system_dirs and os.path.isfile(exe)
        if ok and Path(exe).name == "env":  # env 뒤 이름이 시스템 명령일 때만 (다른 도우미·쓸 수 있는 폴더에 기대지 않게)
            rest = [a for a in args[1:] if not a.startswith("-") and "=" not in a]
            ok = bool(rest) and _system(rest[0]) is not None and not any(
                os.path.exists(os.path.join(d, rest[0])) for d in profile.dirs)
        if not ok:
            raise ValueError(t("도우미 {name} 이 다른 실행기·명령에 기댐 (transitive, #!{shebang}) → 고정할 수 없음",
                               name=name, shebang=" ".join(args)[:80]))
        return Helper(name, str(real), sha_file(real))
    with open(real, "rb") as f:
        data = f.read(HELPER_MAX + 1)
    try:  # 셔뱅 없는 도우미: 시스템 밖 동적 라이브러리·rpath 를 읽으면 그 파일은 고정되지 않음 → 거부
        dep = outside_system(binary_deps(data))
    except (ValueError, IndexError):
        raise ValueError(t("도우미 {name} 이 셔뱅 스크립트도 Mach-O·ELF 바이너리도 아님 → 고정할 수 없음", name=name)) from None
    if dep is not None:
        raise ValueError(t("도우미 {name} 이 시스템 밖 동적 라이브러리에 기댐 (transitive, {dep}) → 고정할 수 없음",
                           name=name, dep=dep[:120]))
    return Helper(name, str(real), hashlib.sha256(data).hexdigest())


def pin(profile: Profile, script: bytes) -> Pins:
    """등록·알림 때: 스크립트를 이 프로필로 실행할 수 있으면 고정 값, 아니면 ValueError.
    첫 줄은 #!<프로필의 Python> 하나 (인자 없음: 실행할 때 -I -S -B 를 붙임). 스크립트는 실행하지 않음."""
    _platform()
    first = script.split(b"\n", 1)[0]
    args = first[2:].decode("utf-8", "replace").split() if first.startswith(b"#!") else []
    try:
        ok = len(args) == 1 and str(Path(args[0]).resolve(strict=True)) == profile.python
    except (OSError, RuntimeError):
        ok = False
    if not ok:
        raise ValueError(t("프로필 {name} 은 {python} 으로 실행하는 Python 스크립트만 (첫 줄 #!{python})",
                           name=profile.name, python=profile.python))
    python = python_path(profile.python)
    try:
        source = script.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(t("스크립트가 UTF-8 이 아님")) from None
    programs, imports = scan(source)
    stdlib_names = set(sys.stdlib_module_names)
    for module, _ in imports:
        top = module.split(".")[0]
        if top not in stdlib_names:
            raise ValueError(t("표준 라이브러리가 아닌 모듈은 고정할 수 없음: {module}", module=module))
    helpers: dict[str, Helper] = {}
    system = [str(Path(d).resolve()) for d in _system_dirs()] + _system_dirs()
    for program, line in programs:
        if "/" in program:
            if not os.path.isabs(program) or os.path.dirname(os.path.normpath(program)) not in system:
                raise ValueError(t("쓸 수 있는 폴더의 절대 경로는 고정할 수 없음 → 이름으로 적을 것: {path} (줄 {line})",
                                   path=program, line=line))
            continue
        if program not in helpers and (h := resolve_helper(profile, program, line)):
            helpers[program] = h
    prefix = prefix_of(python)
    m = manifest(prefix)
    return Pins(profile, sha_file(python), sorted(helpers.values(), key=lambda h: h.name), str(prefix), m, manifest_sha(m))


def writable(path: str | Path) -> bool:
    """이 계정(에이전트 포함)이 바꿀 수 있는 곳인지."""
    try:
        st = os.stat(path)
    except OSError:
        return True
    return st.st_uid == os.getuid() or os.access(path, os.W_OK) or bool(st.st_mode & 0o022)


# ---------- 실행 직전 ----------

def stage(pins: Pins) -> Path:
    """0700 임시 폴더를 새로 만들어 고정한 도우미만 승인한 이름으로 복사하고, 복사한 바이트를 다시 해시해 비교.
    도우미는 이름으로 다시 찾아 등록 때와 같은 실제 경로·해시여야 함. 다르면 폴더를 지우고 ValueError."""
    staging = Path(tempfile.mkdtemp(prefix="stoner-run-"))
    try:
        os.chmod(staging, 0o700)
        for h in pins.helpers:
            now = resolve_helper(pins.profile, h.name)
            if now is None or now.path != h.path:
                raise ValueError(t("도우미 {name} 이 등록 뒤 바뀜: {old} → {new}", name=h.name, old=h.path,
                                   new=now.path if now else t("시스템 명령")))
            fd = os.open(h.path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as f:
                data = f.read(HELPER_MAX + 1)
            if not hmac.compare_digest(hashlib.sha256(data).hexdigest(), h.sha256):
                raise ValueError(t("도우미 {name} 이 등록 뒤 바뀜 (sha256 {old} → {new})", name=h.name, old=h.sha256[:16],
                                   new=hashlib.sha256(data).hexdigest()[:16]))
            target = staging / h.name
            out = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o700)
            with os.fdopen(out, "wb") as f:
                f.write(data)
            if not hmac.compare_digest(sha_file(target), h.sha256):
                raise ValueError(t("도우미 {name} 복사본이 고정한 해시와 다름", name=h.name))
        return staging
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def verify(pins: Pins, shebang: str) -> None:
    """실행 직전: 스크립트 첫 줄의 실행기가 같은 실제 경로·해시이고 Python 설치 manifest 가 같은지 (추가된 파일 포함)."""
    try:
        real = Path(shebang).resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValueError(t("Python 실행기를 찾을 수 없음")) from None
    if str(real) != pins.profile.python:
        raise ValueError(t("실행기가 등록 뒤 바뀜: {old} → {new}", old=pins.profile.python, new=real))
    if not hmac.compare_digest(sha_file(real), pins.python_sha):
        raise ValueError(t("실행기가 등록 뒤 바뀜 (sha256 {old})", old=pins.python_sha[:16]))
    m = manifest(Path(pins.prefix))
    if not hmac.compare_digest(manifest_sha(m), pins.manifest_sha):
        raise ValueError(t("Python 설치가 등록 뒤 바뀜: {what}", what=manifest_diff(pins.manifest, m)))
