"""작업 단위 승인과 분류별 끄기 (지시서: 텔레그램 #96b0830a, task #659).

push·merge·release 가 명령마다 승인 전용 대화의 `/run` 코드를 요구해 PR 하나 머지에 여러 번 승인해야 했음.
사람이 승인 전용 대화에서 범위를 한 번 승인하면 그 범위 안의 명령은 guard(PreToolUse)가 허용해 확인 창(=/run 코드)이 뜨지 않음.

작업 단위 승인 (범위)
- 만드는 길은 하나: 승인 전용 대화에 사용자가 직접 `/run allow <owner/저장소> <종류,…> <기간> [세션]` 입력 (userrun.channel_command 의
  검증: 채널 허용 사용자 → 원격 실행 켜짐·승인된 설정 → 승인 전용 대화 → 직접 입력 → 승인 사용자). CLI·MCP·소켓·DB 로는 못 만듦.
  `acme/stoner-merge 2h` 처럼 저장소-종류를 붙여 써도 됨.
- 범위는 listen 메모리에만 (scope.py·guard_exception.py 와 같은 이유: 작업 세션이 DB 에 쓸 수 있음, store.approvals_trusted).
  DB 의 approval 원장(source_kind 'work')은 표시·감사용 거울. listen 이 다시 뜨면 모두 사라짐.
- 묶는 것: 저장소(owner/이름 또는 host/owner/이름 — 이름만은 받지 않음, 같은 이름의 다른 owner 저장소에 맞지 않게. 명령이 실제로 향하는 remote URL·gh 대상에서 계산),
  종류(push·merge·release·tag), 기한(최대 MAX_HOURS), 세션(주면 그 세션과 이어진 세션만, 안 주면 보호 중이 아닌 모든 세션).
- hook ↔ listen: guard_exception 과 같은 방식 (listen 이 뜰 때마다 새 키를 데이터 폴더에 0600, 답에 nonce·요청을 묶은 HMAC).
- 거두기: `/run allow clear [ID]`, `/run off` (원격 실행 끄기).

분류별 끄기
- `stoner config set guard.push_merge off` · `guard.release off` · `guard.stoner_query_read off`.
  끄는 값은 사람이 터미널에서 화면의 숫자를 따라 친 때만 효력 (M4 와 같은 approve_at_terminal). 기본은 지금 그대로(on).
  push_merge·release 는 '자기 저장소'(명령을 실행하는 폴더의 git remote 가 가리키는 저장소)에만 적용.

어느 경우에도 허용하지 않는 것 (범위·끄기와 상관없이 지금처럼 확인)
- 삭제: push --delete·:ref·--prune·--mirror, tag -d, gh pr merge --delete-branch, branch -D·rm 등은 대상 명령이 아님
- 강제: --force·-f·+refspec. --no-verify. gh pr merge --admin
- main·master·기본 브랜치로의 push (강제 여부와 상관없이), remote·refspec 을 적지 않은 push (설정에 따라 미러·강제가 됨)
- 비밀값 모양·권한·원격 실행·종료 등 다른 위험 분류(remote.dangers)가 같이 걸린 명령
- 이어 붙인 명령·치환·리다이렉트 (`cd <폴더> &&` 하나만 앞에 허용), 환경 변수 접두사, git 전역 옵션, push 가 다른 프로그램을
  실행하게 하는 설정(scope._runs_program)·pre-push·reference-transaction 훅·훅 환경의 GIT_* 변수·pushurl 여럿
  (scope.request_of 와 같은 검사), push.followTags·push.recurseSubmodules
- 돈(거래소 주문·출금)·서버 쓰기(ssh·bfc-ctl)·키·토큰 읽기·stoner DB 직접 쓰기는 대상 명령이 아니라 그대로 확인
- 보호 중인 세션(다른 사람의 요청을 받은 세션)

같은 계정 프로세스가 키 파일을 읽어 답을 위조하는 것은 guard_exception 과 같은 전제로 막지 못함."""
import dataclasses
import hashlib
import hmac
import json
import os
import re
import secrets
import shlex
import socket
import subprocess
import threading
import time
from pathlib import Path

from stoner import i18n, store

_EN = {
    "작업 승인 #{id} 안의 {kind} ({repo}) (stoner)": "{kind} within work approval #{id} ({repo}) (stoner)",
    "guard.{cat} off 설정으로 확인 없이 {kind} ({repo}) (stoner)": "{kind} without a prompt: guard.{cat} is off ({repo}) (stoner)",
    "guard.push_merge: on(기본: push·merge 마다 확인) | off(자기 저장소 push·gh pr merge 확인 끄기, 터미널 승인 필요)":
        "guard.push_merge: on (default: prompt for each push/merge) | off (no prompt for push/gh pr merge on your own "
        "repo; needs terminal approval)",
    "guard.release: on(기본) | off(자기 저장소 gh release create·git tag·태그 push 확인 끄기, 터미널 승인 필요)":
        "guard.release: on (default) | off (no prompt for gh release create, git tag or tag pushes on your own repo; "
        "needs terminal approval)",
    "guard.stoner_query_read: on(기본) | off(작업 세션도 stoner query·log --file 을 확인 없이, 터미널 승인 필요)":
        "guard.stoner_query_read: on (default) | off (working sessions may also run stoner query/log --file without a "
        "prompt; needs terminal approval)",
    "사용법: /run allow <owner/저장소> <종류,…> <기간> [세션] · /run allow list · /run allow clear [ID]\n"
    "종류: push · merge · release · tag · all · 기간: 30m · 2h (최대 {max}시간)\n예: /run allow acme/stoner merge,push 2h":
        "Usage: /run allow <owner/repo> <kinds,…> <duration> [session] · /run allow list · /run allow clear [ID]\n"
        "kinds: push · merge · release · tag · all · duration: 30m · 2h (at most {max} hours)\n"
        "e.g. /run allow acme/stoner merge,push 2h",
    "✅ 작업 승인 #{id}: {what}\n이 범위 안의 명령은 /run 코드 없이 실행됨 · 거두기: /run allow clear {id}":
        "✅ Work approval #{id}: {what}\nCommands within this scope run without a /run code · revoke: /run allow clear {id}",
    "{repo} · {kinds} · {who} · {at} 까지": "{repo} · {kinds} · {who} · until {at}",
    "모든 세션": "all sessions", "세션 {s}": "session {s}",
    "살아 있는 작업 승인 없음": "no live work approvals",
    "🔒 작업 승인 {n}개 거둠": "🔒 Revoked {n} work approvals",
    "#{id} 살아 있는 작업 승인 아님": "#{id} is not a live work approval",
}
t = i18n.translator(_EN)

KINDS = ("push", "merge", "release", "tag")
CATEGORIES = {"push_merge": ("push", "merge"), "release": ("release", "tag")}
QUERY_READ = "stoner_query_read"
PREFIX = "guard."
SETTINGS = {
    "guard.push_merge": ("on", "guard.push_merge: on(기본: push·merge 마다 확인) | off(자기 저장소 push·gh pr merge 확인 끄기, 터미널 승인 필요)"),
    "guard.release": ("on", "guard.release: on(기본) | off(자기 저장소 gh release create·git tag·태그 push 확인 끄기, 터미널 승인 필요)"),
    "guard.stoner_query_read": ("on", "guard.stoner_query_read: on(기본) | off(작업 세션도 stoner query·log --file 을 확인 없이, 터미널 승인 필요)"),
}
ENABLING = {k: "off" for k in SETTINGS}  # 사람이 터미널에서 승인해야 효력이 있는 값 (cli.NUMBER_APPROVED)
MAX_HOURS = 24
LOG = "work-allow.log"
SOCKET = "work.sock"
KEY = "work.key"
_TIMEOUT = 2.0
_GIT_TIMEOUT = 5.0
_PROTECTED = ("main", "master")
_NAME = re.compile(r"[A-Za-z0-9._-]+")
_CANDIDATE = re.compile(r"\bgit\b.*\b(push|tag)\b|\bgh\b.*\b(merge|release)\b", re.S)


# ---------- 설정 (분류별 끄기) ----------

def category_off(conn, category: str) -> bool:
    """guard.<분류>=off 이고 그 값을 사람이 터미널에서 승인했을 때만 True."""
    key = PREFIX + category
    value = store.get_setting(conn, key, "on").strip().lower()
    return value == "off" and store.command_approved(conn, key, store.get_setting(conn, key, ""))


def effective(conn, key: str, approved) -> str:
    """config get 표시용 실제 값 (approved: 쓰기 없는 승인 판정)."""
    raw = store.get_setting(conn, key, "on")
    return "off" if raw.strip().lower() == "off" and approved(conn, key, raw) else "on"


def category_of(kind: str) -> str:
    return next(c for c, kinds in CATEGORIES.items() if kind in kinds)


# ---------- 명령 → 동작 ----------

@dataclasses.dataclass(frozen=True)
class Action:
    kind: str   # push | merge | release | tag
    repo: str   # host/owner/name (소문자)
    own: bool   # 명령을 실행하는 폴더의 remote 가 가리키는 저장소인지 (URL·다른 -R 이 아님)


def candidate(command) -> bool:
    """guard·native prefilter 가 판정할 후보 (넓게: 판정은 action_of)."""
    return isinstance(command, str) and bool(_CANDIDATE.search(command))


def _split(command: str) -> tuple[str | None, list[str]] | None:
    """`[cd <폴더> &&] <명령>` 하나만. 따옴표 밖의 ;&|<>(){}·줄바꿈·백슬래시, 작은따옴표 밖의 $·` 가 있으면 None."""
    if len(command) > 4000:
        return None
    m = re.match(r"\s*cd\s+('[^']*'|\"[^\"$`\\]*\"|[^\s;&|<>()$`\\'\"]+)\s*&&(.*)\Z", command, re.S)
    cd, rest = (shlex.split(m.group(1))[0], m.group(2)) if m else (None, command)
    quote = None
    for ch in rest:
        if quote == "'":
            quote = None if ch == "'" else quote
            continue
        if ch in "$`" or ch in "\n\r\\":
            return None
        if quote == '"':
            quote = None if ch == '"' else quote
            continue
        if ch in "'\"":
            quote = ch
        elif ch in ";&|<>(){}#":
            return None
    if quote:
        return None
    try:
        words = shlex.split(rest)
    except ValueError:
        return None
    return cd, words


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    return env


def _git(cwd: str, *args) -> str | None:
    try:
        r = subprocess.run(["git", *args], cwd=cwd, env=_git_env(), capture_output=True, text=True,
                           timeout=_GIT_TIMEOUT, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


_URL_FORMS = (re.compile(r"^(?:https?|ssh|git)://(?:[^@/]+@)?([^/:]+)(?::\d+)?/(.+?)(?:\.git)?/?$"),
              re.compile(r"^(?:[^@/]+@)?([^/:]+):(?!/)(.+?)(?:\.git)?/?$"))


def slug(url: str) -> str | None:
    """remote URL → host/owner/name (소문자). 모르는 모양이면 None."""
    url = (url or "").strip()
    for form in _URL_FORMS:
        m = form.match(url)
        if m:
            path = m.group(2).strip("/")
            if path.count("/") == 1 and all(_NAME.fullmatch(p) for p in path.split("/")):
                return f"{m.group(1)}/{path}".lower()
    return None


def _remote_slug(cwd: str, remote: str) -> str | None:
    if not _NAME.fullmatch(remote) or remote.startswith("-"):
        return None
    return slug(_git(cwd, "remote", "get-url", "--push", remote) or "")


def _remotes(cwd: str) -> list[str]:
    out = _git(cwd, "remote")
    return out.split() if out else []


def _own_slugs(cwd: str) -> set[str]:
    return {s for r in _remotes(cwd) if (s := _remote_slug(cwd, r))}


def _gh_repo(cwd: str) -> str | None:
    """-R 없는 gh 의 대상 저장소 (gh 의 고르는 순서: gh-resolved 표시 → upstream → github → origin → 하나뿐인 remote)."""
    if os.environ.get("GH_REPO") or os.environ.get("GH_HOST"):
        return None  # hook 환경과 Bash 도구 환경이 다를 수 있어 확정하지 않음
    names = _remotes(cwd)
    resolved = [r for r in names if _git(cwd, "config", f"remote.{r}.gh-resolved")]
    pick = resolved[:1] or [r for r in ("upstream", "github", "origin") if r in names][:1] or (names if len(names) == 1 else [])
    return _remote_slug(cwd, pick[0]) if pick else None


def _gh_repo_arg(value: str, cwd: str) -> str | None:
    value = value.strip().strip("/")
    parts = value.split("/")
    if len(parts) == 2 and all(_NAME.fullmatch(p) for p in parts):
        return f"github.com/{value}".lower()
    if len(parts) == 3 and all(_NAME.fullmatch(p) for p in parts):
        return value.lower()
    return slug(value)


def _default_branch(cwd: str, remote: str) -> str | None:
    head = _git(cwd, "symbolic-ref", "--quiet", f"refs/remotes/{remote}/HEAD")
    return head.rsplit("/", 1)[-1] if head else None


def _push(words: list[str], cwd: str) -> Action | None:
    from stoner import scope
    if scope.unsafe_git_env():
        return None  # 훅 환경의 GIT_DIR·GIT_SSH_COMMAND 등이 명령의 git 에도 갔을 수 있음 (scope.request_of 와 같은 검사)
    lease, positional, i = False, [], 0
    while i < len(words):
        w = words[i]
        if w in ("-u", "--set-upstream", "-q", "--quiet", "-v", "--verbose", "--atomic", "--no-progress", "--progress"):
            pass
        elif w == "--force-with-lease" or w.startswith("--force-with-lease=") or w == "--force-if-includes":
            lease = True
        elif w == "--":
            positional += words[i + 1:]
            break
        elif w.startswith("-"):
            return None  # --force·--delete·--mirror·--all·--tags·--prune·--no-verify·--follow-tags·-o 등 모르는 옵션
        else:
            positional.append(w)
        i += 1
    if len(positional) < 2:
        # remote·refspec 을 적지 않은 push 는 브랜치·remote 설정(push.default·remote.<이름>.push·mirror)을 따라가
        # 강제·삭제·미러 push 가 될 수 있어서 확정하지 않음
        return None
    remote, refspecs = positional[0], positional[1:]
    config = scope._config(cwd)
    if config is None or scope._runs_program(config, remote) or scope._hooks(cwd):
        return None
    for key, value in config:
        if key == "push.followtags" and value.strip().lower() not in ("false", "no", "off", "0"):
            return None  # 브랜치 push 에 태그가 따라 올라감
        if key == "push.recursesubmodules" and value.strip().lower() not in ("check", "no", "false", "off", "0"):
            return None  # 다른 저장소(서브모듈)도 push 함
    url = scope.push_url(cwd, remote) if _NAME.fullmatch(remote) and not remote.startswith("-") else None
    repo = slug(url) if url else None
    if repo is None:
        return None
    kinds, protected = set(), {*_PROTECTED, _default_branch(cwd, remote) or "main"}
    for spec in refspecs:
        if spec.startswith(("+", ":")) or "*" in spec or spec.count(":") > 1:
            return None
        src, colon, dst = spec.partition(":")
        if not colon and src in ("HEAD", "@"):
            dst = _git(cwd, "symbolic-ref", "--quiet", "--short", "HEAD") or ""
            if not dst:
                return None  # 분리된 HEAD
        dst = dst or src
        if dst.startswith("refs/tags/"):
            kinds.add("tag")
            continue
        if dst.startswith("refs/") and not dst.startswith("refs/heads/"):
            return None
        if dst in ("HEAD", "@") or dst.split("/", 1)[0] in ("heads", "tags", "remotes", "notes"):
            return None  # 'heads/main' 등은 git 이 refs/heads/main 으로 풀어 아래 보호 브랜치 검사를 비켜 감
        name = dst.removeprefix("refs/heads/")
        if not dst.startswith("refs/heads/") and _git(cwd, "show-ref", "--verify", "--quiet", f"refs/tags/{name}") is not None \
                and _git(cwd, "show-ref", "--verify", "--quiet", f"refs/heads/{name}") is None:
            kinds.add("tag")
            continue
        if name in protected:
            return None  # main·master·기본 브랜치로의 push 는 강제 여부와 상관없이 늘 확인
        kinds.add("push")
    if lease and "tag" in kinds:
        return None
    if len(kinds) != 1:
        return None
    return Action(kinds.pop(), repo, True)


def _tag(words: list[str], cwd: str) -> Action | None:
    positional, i = [], 0
    while i < len(words):
        w = words[i]
        if w in ("-a", "--annotate", "-s", "--sign"):
            pass
        elif w in ("-m", "--message"):
            i += 1
            if i >= len(words):
                return None
        elif w.startswith("--message="):
            pass
        elif w.startswith("-"):
            return None  # -d·-f·-l 등
        else:
            positional.append(w)
        i += 1
    if not 1 <= len(positional) <= 2:
        return None
    remotes = _remotes(cwd)
    remote = "origin" if "origin" in remotes else remotes[0] if len(remotes) == 1 else None
    repo = _remote_slug(cwd, remote) if remote else None
    return Action("tag", repo, True) if repo else None


_GH_FLAGS = {
    "merge": ({"--squash", "-s", "--merge", "-m", "--rebase", "-r", "--auto", "--disable-auto"},
              {"--body", "-b", "--subject", "-t", "--match-head-commit", "--author-email", "-A", "--body-file", "-F"}),
    "release": ({"--draft", "-d", "--prerelease", "-p", "--latest", "--generate-notes", "--verify-tag"},
                {"--title", "-t", "--notes", "-n", "--notes-file", "-F", "--target", "--discussion-category",
                 "--notes-start-tag"}),
}


def _gh(words: list[str], cwd: str) -> Action | None:
    if words[:2] == ["pr", "merge"]:
        kind = "merge"
    elif words[:2] == ["release", "create"]:
        kind = "release"
    else:
        return None
    flags, valued = _GH_FLAGS[kind]
    repo_arg, positional, i, rest = None, [], 0, words[2:]
    while i < len(rest):
        w = rest[i]
        name, eq, value = w.partition("=")
        if name in ("-R", "--repo"):
            if not eq:
                i += 1
                if i >= len(rest):
                    return None
                value = rest[i]
            repo_arg = value
        elif w in flags:
            pass
        elif name in valued and name.startswith("--") and eq:
            pass
        elif w in valued:
            i += 1
            if i >= len(rest):
                return None
        elif w.startswith("-"):
            return None  # --admin·--delete-branch·-d(merge) 등
        else:
            positional.append(w)
        i += 1
    url_repo = None
    if kind == "merge":
        if len(positional) > 1:
            return None
        if positional and "://" in positional[0]:
            m = re.match(r"^https://([^/]+)/([^/]+)/([^/]+)/pull/\d+/?$", positional[0])
            if not m:
                return None
            url_repo = "/".join(m.groups()).lower()
    elif not positional:
        return None
    own = _own_slugs(cwd)
    repo = _gh_repo_arg(repo_arg, cwd) if repo_arg else None
    if repo_arg and repo is None:
        return None
    if url_repo and repo and url_repo != repo:
        return None
    repo = repo or url_repo or _gh_repo(cwd)
    return Action(kind, repo, repo in own) if repo else None


def action_of(command, cwd) -> Action | None:
    """범위·끄기로 확인 없이 허용할 수 있는 모양이면 그 동작, 아니면 None (평소 확인)."""
    from stoner import remote
    if not isinstance(command, str) or not isinstance(cwd, str) or not cwd:
        return None
    split = _split(command)
    if split is None:
        return None
    cd, words = split
    if cd is not None:
        cwd = os.path.normpath(os.path.join(cwd, os.path.expanduser(cd)))
    if not os.path.isdir(cwd) or len(words) < 2:
        return None
    extra = set(remote.dangers(command, command)) - {"push·merge", "강제"}
    if extra:
        return None
    if words[0] == "git" and words[1] == "push":
        return _push(words[2:], cwd)
    if words[0] == "git" and words[1] == "tag":
        return _tag(words[2:], cwd)
    if words[0] == "gh":
        return _gh(words[1:], cwd)
    return None


# ---------- 범위 (listen 메모리) ----------

@dataclasses.dataclass
class Approval:
    id: str
    repo: str            # 사용자가 적은 저장소 (소문자): owner/name · host/owner/name
    kinds: frozenset
    until: float
    by: str
    session: str | None = None
    revoked: bool = False


_lock = threading.Lock()
_live: dict[str, Approval] = {}


def clear() -> None:
    with _lock:
        _live.clear()


def repo_matches(spec: str, repo: str) -> bool:
    parts = repo.split("/")
    want = spec.lower().strip("/").split("/")
    return parts[-len(want):] == want if 2 <= len(want) <= 3 else False  # 이름만은 owner 가 달라도 맞으므로 받지 않음


def _duration(text: str) -> float | None:
    m = re.fullmatch(r"(\d+)\s*(m|min|h|d)?", text.strip().lower())
    if not m:
        return None
    n = int(m.group(1)) * {"m": 60, "min": 60, "h": 3600, "d": 86400, None: 3600}[m.group(2)]
    return float(n) if 0 < n <= MAX_HOURS * 3600 else None


def parse(args: list[str]) -> tuple[str, frozenset, float, str | None] | None:
    """`<owner/저장소> <종류,…> <기간> [세션]` 또는 `<owner/저장소>-<종류> <기간> [세션]` → (저장소, 종류, 초, 세션).

    저장소는 owner/이름 또는 host/owner/이름 (이름만 주면 같은 이름의 다른 owner 저장소에도 맞으므로 거절)."""
    if len(args) in (2, 3) and "-" in args[0] and args[0].rsplit("-", 1)[1] in (*KINDS, "all"):
        repo, kind = args[0].rsplit("-", 1)
        args = [repo, kind, *args[1:]]
    if len(args) not in (3, 4):
        return None
    repo, kinds_text, dur = args[:3]
    session = args[3] if len(args) == 4 else None
    names = {k.strip().lower() for k in kinds_text.split(",") if k.strip()}
    kinds = frozenset(KINDS) if "all" in names else frozenset(names)
    seconds = _duration(dur)
    parts = repo.strip("/").split("/")
    if (not kinds or not kinds <= set(KINDS) or seconds is None or not 2 <= len(parts) <= 3
            or not all(_NAME.fullmatch(p) for p in parts)):
        return None
    if session is not None and not re.fullmatch(r"[0-9a-fA-F-]{8,64}", session):
        return None
    return repo.lower(), kinds, seconds, session.lower() if session else None


def issue(conn, repo: str, kinds, seconds: float, by: str, now: float, session: str | None = None) -> str:
    """listen 의 승인 대화 처리(userrun.channel_command)만 부름."""
    with _lock:
        while (aid := secrets.token_hex(3)) in _live:
            pass
        a = _live[aid] = Approval(aid, repo, frozenset(kinds), now + seconds, by, session)
    _mirror(conn, a, "issued", "approved", now)
    return aid


def _alive(a: Approval, now: float) -> bool:
    return not a.revoked and now < a.until


def match(sessions, action: Action, now: float) -> Approval | None:
    sessions = [s.lower() for s in sessions if isinstance(s, str) and s]
    with _lock:
        for a in _live.values():
            if not _alive(a, now) or action.kind not in a.kinds or not repo_matches(a.repo, action.repo):
                continue
            if a.session and not any(s.startswith(a.session) for s in sessions):
                continue
            return a
    return None


def revoke(conn, aid: str | None, now: float) -> int:
    with _lock:
        hit = [a for a in _live.values() if _alive(a, now) and (aid is None or a.id == aid.lstrip("#"))]
        for a in hit:
            a.revoked = True
    for a in hit:
        _mirror(conn, a, "revoked", "revoked", now)
    return len(hit)


def describe(a: Approval) -> str:
    who = t("세션 {s}", s=a.session[:8]) if a.session else t("모든 세션")
    return t("{repo} · {kinds} · {who} · {at} 까지", repo=a.repo, kinds=",".join(k for k in KINDS if k in a.kinds),
             who=who, at=time.strftime("%m-%d %H:%M", time.localtime(a.until)))


def lines(now: float) -> list[str]:
    with _lock:
        live = [a for a in _live.values() if _alive(a, now)]
    return [f"🟢 #{a.id} {describe(a)}" for a in live]


def channel_command(conn, args: list[str], by: str, now: float) -> str:
    """userrun.channel_command 가 검증을 마친 뒤 부름 (`/run allow …`)."""
    if not args or args[0].lower() == "help":
        return usage()
    if args[0].lower() == "list":
        return "\n".join(lines(now)) or t("살아 있는 작업 승인 없음")
    if args[0].lower() == "clear":
        if len(args) > 2:
            return usage()
        n = revoke(conn, args[1] if len(args) == 2 else None, now)
        if len(args) == 2 and not n:
            return t("#{id} 살아 있는 작업 승인 아님", id=args[1].lstrip("#"))
        return t("🔒 작업 승인 {n}개 거둠", n=n)
    parsed = parse(args)
    if parsed is None:
        return usage()
    repo, kinds, seconds, session = parsed
    aid = issue(conn, repo, kinds, seconds, by, now, session)
    with _lock:
        a = _live[aid]
    return t("✅ 작업 승인 #{id}: {what}\n이 범위 안의 명령은 /run 코드 없이 실행됨 · 거두기: /run allow clear {id}",
             id=aid, what=describe(a))


def usage() -> str:
    return t("사용법: /run allow <owner/저장소> <종류,…> <기간> [세션] · /run allow list · /run allow clear [ID]\n"
             "종류: push · merge · release · tag · all · 기간: 30m · 2h (최대 {max}시간)\n예: /run allow acme/stoner merge,push 2h",
             max=MAX_HOURS)


def _mirror(conn, a: Approval, event: str, state: str, now: float) -> None:
    """approval 원장에 한 줄 (표시·감사용). 실패해도 판정은 그대로."""
    from stoner import approval
    own = conn is None
    try:
        if own:
            conn = store.connect()
        with conn:
            def write() -> int:
                ev = {"source_kind": approval.WORK, "source_id": a.id, "event_id": event, "state": state, "at": now}
                if event == "issued":
                    ev.update(subject=f"work {','.join(sorted(a.kinds))} {a.repo}",
                              scope=approval.scope_digest(approval.scope_key(conn), a.repo, *sorted(a.kinds),
                                                          a.session or ""),
                              requested_by=a.session or "*", created_at=now, expires_at=a.until, decided_at=now,
                              actor_ref=a.by)
                return int(approval.record(conn, ev))
            approval._guarded(conn, "work_mirror", write)
    except Exception:  # noqa: BLE001
        pass
    finally:
        if own and conn is not None:
            conn.close()


def _use(a: Approval, session: str, action: Action, now: float) -> None:
    _mirror(None, a, f"use:{secrets.token_hex(4)}", "approved", now)


# ---------- guard 연결 ----------

def _audit(session: str, how: str, action: Action, command: str) -> bool:
    try:
        with open(store.db_path().parent / LOG, "a", encoding="utf-8") as f:
            digest = hashlib.sha256(command.encode()).hexdigest()[:12]
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {session[:8]} {how} {action.kind} {action.repo} cmd={digest}\n")
            f.flush()
    except OSError:
        return False
    return True


def _allow(reason: str) -> str:
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                              "permissionDecisionReason": reason}}, ensure_ascii=False)


def decide(conn, sessions, command, cwd) -> str | None:
    """guard.check 가 부름 (보호 중인 세션이 아닐 때만): 허용 JSON 또는 None (평소 확인).
    분류가 꺼져 있고 자기 저장소면 바로, 아니면 listen 의 작업 승인에 물음."""
    import sys
    me = sys.modules[__name__]
    if not candidate(command):
        return None
    action = action_of(command, cwd)
    if action is None:
        return None
    session = sessions[0]
    category = category_of(action.kind)
    if action.own and category_off(conn, category):
        if not _audit(session, f"guard.{category}=off", action, command):
            return None
        return _allow(t("guard.{cat} off 설정으로 확인 없이 {kind} ({repo}) (stoner)", cat=category, kind=action.kind,
                        repo=action.repo))
    try:
        aid = me.ask_listen(list(sessions), action)
    except Exception:  # noqa: BLE001 — listen 을 잃으면 허용하지 않음
        return None
    if not aid or not _audit(session, f"work#{aid}", action, command):
        return None
    return _allow(t("작업 승인 #{id} 안의 {kind} ({repo}) (stoner)", id=aid, kind=action.kind, repo=action.repo))


def socket_path() -> Path:
    return store.db_path().parent / SOCKET


def key_path() -> Path:
    return store.data_dir() / KEY


def reply_body(nonce: str, sessions: list, action: Action, aid: str | None) -> bytes:
    return json.dumps(["work-approval/v1", nonce, sessions, action.kind, action.repo, aid or ""]).encode()


def _mac(key: bytes, body: bytes) -> str:
    return hmac.new(key, body, hashlib.sha256).hexdigest()


def _read_key() -> bytes | None:
    try:
        fd = os.open(key_path(), os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            return None
        key = f.read(128)
    return key if len(key) >= 32 else None


def _call(msg: dict) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(_TIMEOUT)
        s.connect(str(socket_path()))
        s.sendall(json.dumps({"v": 1, **msg}).encode() + b"\n")
        buf = b""
        while not buf.endswith(b"\n") and len(buf) < 65536:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf.decode())


def ask_listen(sessions: list, action: Action) -> str | None:
    """listen 에 살아 있는 작업 승인을 물음. 지금 listen 의 키로 서명된 답일 때만 승인 ID."""
    key = _read_key()
    if key is None:
        return None
    nonce = secrets.token_hex(16)
    reply = _call({"op": "match", "sessions": sessions, "kind": action.kind, "repo": action.repo, "nonce": nonce})
    aid = reply.get("id") if isinstance(reply, dict) else None
    if not isinstance(aid, str) or not aid or not isinstance(reply.get("mac"), str):
        return None
    want = _mac(key, reply_body(nonce, sessions, action, aid))
    return aid if hmac.compare_digest(want.encode(), reply["mac"].encode()) else None


def answer(msg, key: bytes, now: float) -> dict:
    """listen 쪽: 요청 하나에 대한 답 (테스트가 소켓 없이 부름)."""
    if not (isinstance(msg, dict) and msg.get("op") == "match" and isinstance(msg.get("nonce"), str)
            and isinstance(msg.get("sessions"), list) and msg.get("kind") in KINDS and isinstance(msg.get("repo"), str)):
        return {"ok": False}
    sessions = [s for s in msg["sessions"] if isinstance(s, str)][:8]
    action = Action(msg["kind"], msg["repo"], False)
    hit = match(sessions, action, now)
    out = {"ok": True, "id": hit.id if hit else None}
    if hit:
        _use(hit, sessions[0] if sessions else "", action, now)
        out["mac"] = _mac(key, reply_body(msg["nonce"], msg["sessions"], action, hit.id))
    return out


_HANDLERS = threading.BoundedSemaphore(16)


def _serve_one(sock: socket.socket, key: bytes) -> None:
    try:
        with sock:
            sock.settimeout(_TIMEOUT)
            buf = b""
            try:
                while not buf.endswith(b"\n") and len(buf) < 65536:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                out = answer(json.loads(buf.decode()), key, time.time())
                sock.sendall(json.dumps(out).encode() + b"\n")
            except (OSError, ValueError):
                pass
    finally:
        _HANDLERS.release()


def _write_key() -> bytes:
    key = secrets.token_bytes(32)
    path = key_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    return key


def serve(stop: threading.Event, log=lambda *_: None) -> None:
    """listen 안 스레드: match 만 받음 (발급 길 없음). 뜰 때마다 새 키, 끝나면 키·소켓을 지움."""
    clear()
    path = socket_path()
    try:
        key = _write_key()
        path.unlink(missing_ok=True)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            srv.bind(str(path))
        finally:
            os.umask(old)
        os.chmod(path, 0o600)
        srv.listen(16)
        srv.settimeout(1.0)
    except OSError as e:
        log(f"work approval socket: {e}")
        key_path().unlink(missing_ok=True)
        return
    try:
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            if not _HANDLERS.acquire(blocking=False):
                conn.close()
                continue
            threading.Thread(target=_serve_one, args=(conn, key), daemon=True).start()
    finally:
        srv.close()
        path.unlink(missing_ok=True)
        try:
            if key_path().read_bytes() == key:
                key_path().unlink()
        except OSError:
            pass
