"""stoner bug: 버그 제보 초안 만들기 → 미리보기 → 사용자가 확인하면 GitHub 이슈 등록 (설계: 버그 제보 P2).

- 모으는 것: 버전·커밋·설치 방식·OS·Python·Rust native 유무·에이전트·listen 상시 실행·설정 키 이름(값 제외)·최근 사건·
  로그 끝부분(hook-errors 는 끝 40줄, listen·watchdog·dispatcher 는 오류 줄만 — 메시지 본문이 들어가지 않게).
- 전부 incident.scrub 으로 가림 + 설정값·STONER_* 비밀 환경변수 값은 정확히 일치로 가림. 키체인은 읽지 않음 (확인 창이 뜰 수 있음).
- 올리기는 터미널에서 사람이 y 를 눌러야만. 터미널이 아니면(에이전트·스크립트) 초안 파일만 만들고 끝.
- 같은 지문의 이슈가 이미 있으면 새로 만들지 않고 그 이슈에 환경 정보를 댓글로 붙일지 물음.
- gh 가 없거나 로그인 안 됐거나 실패하면 이슈 양식 칸을 미리 채운 주소를 엶.
- 보안 문제로 보이면 이슈를 만들지 않고 SECURITY.md 의 비공개 경로를 안내.
"""
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from stoner import i18n, incident, store

_EN = {
    "무슨 일이 있었나 (한 줄 이상): ": "What happened (one line or more): ",
    "설명이 필요함: stoner bug \"무슨 일이 있었나\" 또는 --incident <지문>":
        "a description is needed: stoner bug \"what happened\" or --incident <fingerprint>",
    "모르는 지문: {fp}": "unknown fingerprint: {fp}",
    "초안: {path}": "draft: {path}",
    "제목: {title}": "title: {title}",
    "크기 {size}자 · 사건 {n}개 · 로그 {logs}줄": "{size} chars · {n} incident(s) · {logs} log line(s)",
    "가린 항목: 토큰·비밀값·경로·사용자/호스트 이름·레포·회사 이름·이메일·대화 ID·지갑·티켓 키 (더 가릴 낱말: stoner config set bug_mask_words a,b)":
        "masked: tokens, secrets, paths, user/host names, repo and company names, emails, chat ids, wallets, ticket keys (more words: stoner config set bug_mask_words a,b)",
    "터미널이 아니라 초안만 만듦 — 올리려면 터미널에서 stoner bug 를 실행":
        "not a terminal, draft only — run stoner bug in a terminal to file it",
    "미리보기만 (--dry-run)": "preview only (--dry-run)",
    "[y] 이슈 올리기  [e] 초안 편집  [N] 취소: ": "[y] file issue  [e] edit draft  [N] cancel: ",
    "취소함 (초안은 남아 있음)": "cancelled (draft kept)",
    "이미 같은 사건의 이슈가 있음: #{n} {title}\n{url}": "an issue for this incident already exists: #{n} {title}\n{url}",
    "그 이슈에 이번 환경 정보를 댓글로 붙일까요? [y/N]: ": "add this report's environment as a comment there? [y/N]: ",
    "댓글 붙임: {url}": "commented: {url}",
    "이슈 등록: {url}": "issue filed: {url}",
    "gh 로 올리지 못함 ({why}) → 브라우저에서 미리 채운 양식을 엶": "could not file with gh ({why}) → opening a prefilled form in the browser",
    "브라우저를 못 열면 이 주소로: {url}": "if the browser did not open, use this URL: {url}",
    "본문이 길어 일부만 채움 — 나머지는 초안 파일에서 붙여 넣기": "body too long, only part was prefilled — paste the rest from the draft file",
    "올릴 곳: {repo}": "target: {repo}",
    "올릴 곳: https://github.com/{repo} (공개 여부는 그 레포 설정을 따름)":
        "target: https://github.com/{repo} (visibility follows that repo)",
    "주소에 본문이 들어 있어 제출하지 않아도 브라우저 기록·GitHub 서버 기록에 남음":
        "the body is in the URL, so it stays in browser history and GitHub's server logs even if you do not submit",
    "gh 없음": "gh not installed", "gh 로그인 안 됨": "gh not logged in",
    "보안 문제로 보여 공개 이슈로 올리지 않음 (단어: {word}).": "this looks like a security problem, so no issue is filed (matched: {word}).",
    "SECURITY.md 안내대로 비공개로 알려 주세요. 초안: {path}": "please report it privately as SECURITY.md describes. draft: {path}",
    "보안 문제가 아니면: stoner bug --not-security …": "if it is not a security problem: stoner bug --not-security …",
}
t = i18n.translator(_EN)

REPO = "bitg4after/stoner"
MARK = "<!-- stoner-bug v1 fp:{fp} -->"
URL_MAX = 6000                   # 미리 채운 주소의 본문 상한 (브라우저·GitHub 주소 길이 제한)
HOOK_ERR_LINES = 40
LOG_ERR_LINES = 20
TRACE_LINES = 25
INCIDENTS = 5
LOGS = ("listen", "watchdog", "dispatcher")
# 오류 줄: 시각 뒤 앞부분(40자 안)에 'error:'·'실패:'·'failed:' 꼴 표시가 있는 줄, Traceback 줄. 알림 본문·설정 변경 알림처럼
# 세션 제목·설정값이 담기는 줄은 단어가 들어 있어도 뺌
_ERR_LINE = re.compile(r"^(?:\d{4}-\d\d-\d\d[ T][\d:]+\s+)?[^\n]{0,40}?(?:error|실패|failed|exception|panic)\s*:|^Traceback \(",
                       re.I)
_NOT_ERR = re.compile(r"설정 변경|setting changed|⚠️|🔔|알림 보냄|alert sent")
# 이 단어가 설명에 있으면 보안 문제로 보고 공개 이슈 대신 비공개 제보 안내
_SECURITY = re.compile(r"보안|취약|우회|유출|탈취|권한\s*상승|주입|비밀\s*값|토큰\s*(노출|유출)|"
                       r"\b(security|vulnerab\w*|exploit\w*|bypass\w*|injection|leak\w*|cve-\d+|rce|xss|csrf|privilege)\b", re.I)

# 이슈 양식(.github/ISSUE_TEMPLATE/bug.yml)의 칸: (id, 머리글). 본문 머리글 = 양식 칸 이름 → 양식으로 쓴 이슈와 모양이 같음
FIELDS = (
    ("what", "무슨 일이 있었나 (What happened)"),
    ("steps", "재현 방법 (Steps to reproduce)"),
    ("expected", "기대한 동작 (Expected behavior)"),
    ("env", "환경 (Environment)"),
    ("incidents", "최근 사건 (Recent incidents)"),
    ("logs", "로그 (Logs)"),
)


@dataclass
class Draft:
    title: str
    sections: dict[str, str]
    fp: str | None = None
    path: Path | None = None
    incidents: int = 0
    log_lines: int = 0
    secrets: tuple[str, ...] = field(default_factory=tuple)
    words: tuple[str, ...] = field(default_factory=tuple)

    def body(self) -> str:
        out = []
        for key, head in FIELDS:
            text = self.sections.get(key, "").strip() or "_-_"
            out.append(f"### {head}\n\n{text}\n")
        if self.fp:
            out.append(MARK.format(fp=self.fp))
        return "\n".join(out)


# ---------------------------------------------------------------- 모으기

def _secrets(conn) -> tuple[str, ...]:
    """정확히 일치로 가릴 값: 설정값 전부(6자 이상) + 비밀 모양 STONER_* 환경변수."""
    vals = [v for (v,) in conn.execute("SELECT value FROM setting") if isinstance(v, str)]
    vals += [v for k, v in os.environ.items() if k.startswith("STONER_") and re.search(r"TOKEN|KEY|SECRET|WEBHOOK|PASS", k)]
    # 평범한 낱말·숫자(on/off·release·600 등)는 비밀이 아니고, 가리면 본문 곳곳이 지워짐
    plain = re.compile(r"[a-z_-]+|[\d.]+")
    return tuple(v.strip() for v in vals if v and len(v.strip()) >= 6 and not plain.fullmatch(v.strip()))


_GENERIC = {"src", "lib", "app", "apps", "api", "web", "main", "test", "tests", "docs", "work", "home", "users", "user",
            "stoner", "repos", "repo", "projects", "project", "code", "dev", "tmp", "private", "var", "data", "github",
            "worktree", "worktrees", "desktop", "documents", "downloads", "library", "local", "share", "base", "master",
            # stoner·에이전트가 쓰는 낱말과 흔한 영어 낱말 (가리면 본문이 읽히지 않음)
            "claude", "codex", "gemini", "cmux", "herdr", "agentnet", "dispatcher", "listen", "watchdog", "scanner", "native",
            "hook", "hooks", "memo", "memos", "inbox", "report", "default", "public", "readme", "contributing", "merge",
            "task", "tasks", "memories", "scratchpad", "platform", "research", "fast", "crypto", "notes", "fix", "feat",
            "review", "backup", "temp", "python", "rust", "node", "build", "release", "config", "setup", "tutorial"}


def _words_from_path(raw: str) -> list[str]:
    """경로에서 사용자 고유 낱말: 홈 아래 폴더 이름들과 그 첫 '-'·'_' 조각 (회사·제품 접두어가 흔히 여기 있음)."""
    home = str(Path.home())
    if not raw.startswith(home + "/"):  # 임시 폴더(/private/tmp 등)는 사용자 고유 이름이 아님
        return []
    rel = raw[len(home):]
    out = []
    for part in Path(rel).parts:
        part = part.strip("/")
        if not part or part.startswith("."):
            continue
        out.append(part)
        head = re.split(r"[-_]", part)[0]
        if head != part:
            out.append(head)
    return out


def mask_words(conn, rep: str | None = None) -> tuple[str, ...]:
    """공개 본문에서 가릴 사용자 고유 낱말 (대소문자 무시, 낱말 단위): 작업 폴더·세션이 일한 worktree 경로의 폴더 이름,
    그 레포들의 git remote owner·레포 이름, prod_guess.<레포> 의 레포 이름, git 커밋 이메일의 회사 도메인(stoner 소스와
    작업 레포 모두), 설정 bug_mask_words(쉼표 — 한글 제품 이름처럼 다른 데서 알 수 없는 낱말). 일반 낱말·짧은 낱말·
    올릴 레포 자체의 이름은 뺌."""
    words: list[str] = []
    try:
        words += _words_from_path(str(store.work_root()))
    except Exception:
        pass
    try:
        for (wt,) in conn.execute("SELECT DISTINCT worktree_path FROM session_worktree LIMIT 500"):
            if wt:
                words += _words_from_path(wt)
    except Exception:
        pass
    words += [k.split(".", 1)[1] for (k,) in conn.execute("SELECT key FROM setting WHERE key LIKE 'prod_guess.%'")]
    emails = [_git("config", "user.email") or ""]
    try:
        dirs = [p for (p,) in conn.execute("SELECT DISTINCT worktree_path FROM session_worktree "
                                           "ORDER BY last_seen_at DESC LIMIT 200") if p]
    except Exception:
        dirs = []
    remote_words, more_emails = _repo_identity(tuple(dirs))
    words += remote_words
    emails += more_emails
    for email in emails:
        domain = email.rpartition("@")[2].split(".")[0]
        if domain and domain.lower() not in _MAIL_HOSTS:
            words.append(domain)
    words += [w.strip() for w in store.get_setting(conn, "bug_mask_words", "").split(",")]
    words += [re.split(r"[-_]", w)[0] for w in list(words) if w]  # 첫 조각 (회사·제품 접두어: <회사>-api·<회사>-web)
    skip = set(_GENERIC) | {x.lower() for x in (rep or REPO).split("/")}
    out = {w for w in words if len(w) >= 4 and w.lower() not in skip and not w.startswith(".")}
    return tuple(sorted(out, key=len, reverse=True))


_MAIL_HOSTS = {"gmail", "users", "icloud", "naver", "outlook", "hotmail", "yahoo", "proton", "protonmail", "kakao",
               "daum", "hanmail", "me", "mac", "live", "noreply"}
_REMOTE = re.compile(r"[:/]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")
REPO_SCAN_MAX = 40               # git remote·이메일을 볼 작업 레포 수
_identity_cache: dict[tuple, tuple[float, tuple[list[str], list[str]]]] = {}


def _repo_identity(dirs: tuple[str, ...]) -> tuple[list[str], list[str]]:
    """작업한 레포들의 git remote owner·레포 이름(과 첫 조각)과 커밋 이메일. 10분 동안 기억 (git 을 여러 번 부름)."""
    hit = _identity_cache.get(dirs)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    words, emails, seen = [], [], set()
    for d in dirs:
        if len(seen) >= REPO_SCAN_MAX or not os.path.isdir(d):
            continue
        try:
            top = subprocess.run(["git", "-C", d, "rev-parse", "--git-common-dir"], capture_output=True, text=True,
                                 timeout=5).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            continue
        key = os.path.realpath(os.path.join(d, top)) if top else d
        if not top or key in seen:
            continue
        seen.add(key)
        for args, sink in ((("remote", "get-url", "origin"), "url"), (("config", "user.email"), "email")):
            try:
                out = subprocess.run(["git", "-C", d, *args], capture_output=True, text=True, timeout=5).stdout.strip()
            except (OSError, subprocess.TimeoutExpired):
                continue
            if sink == "email" and out:
                emails.append(out)
            elif sink == "url" and (m := _REMOTE.search(out)):
                owner, name = m.group(1), m.group(2)
                words += [owner, name, re.split(r"[-_]", name)[0]]
    result = (words, emails)
    _identity_cache[dirs] = (time.time(), result)
    return result


def mask(text: str, secrets: tuple[str, ...], words: tuple[str, ...]) -> str:
    """incident.scrub + 사용자 고유 낱말을 <name> 으로."""
    text = incident.scrub(text, secrets)
    for w in words:
        text = re.sub(rf"(?i)(?<![\w-]){re.escape(w)}(?![\w])", "<name>", text)
    return text


def _git(*args: str) -> str | None:
    from stoner import lifecycle
    if not (lifecycle.SRC / ".git").exists():
        return None
    try:
        r = subprocess.run(["git", "-C", str(lifecycle.SRC), *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


_DYNAMIC_KEY = re.compile(r"([A-Za-z_]+)[.@:]")


def setting_keys(keys: list[str]) -> str:
    """설정 키 목록. 알려진 고정 키(stoner config 가 보여 주는 키)만 이름으로 보여 주고, 이름에 사용자 데이터가 들어가는
    동적 키(prod_guess.<레포>·net_spend@<지갑> 등)는 앞부분과 개수로, 그 밖의 내부 상태 키는 개수로만."""
    from stoner import cli
    known = set(cli.CONFIG_KEYS)
    shown, dynamic, other = [], {}, 0
    for k in keys:
        if k in known:
            shown.append(k)
        elif m := _DYNAMIC_KEY.match(k):
            dynamic[m.group(1)] = dynamic.get(m.group(1), 0) + 1
        else:
            other += 1
    parts = shown + [f"{p}.* ({n})" for p, n in sorted(dynamic.items())] + ([f"other ({other})"] if other else [])
    return ", ".join(parts)


def _install_kind() -> str:
    from stoner import lifecycle
    prefix = sys.prefix
    if Path("/.dockerenv").exists():
        return "docker"
    if lifecycle.in_home_venv():
        return "stoner setup (~/.stoner venv)"
    for mark, name in (("/uv/tools/", "uv tool"), ("/pipx/", "pipx")):
        if mark in prefix:
            return name
    return "dev (uv run / other venv)"


def environment(conn) -> str:
    from stoner import install, scanner
    commit = _git("rev-parse", "--short", "HEAD")
    dirty = _git("status", "--porcelain")
    agents = [a for a in ("claude", "codex", "gemini") if shutil.which(a)]
    try:
        native = "yes" if scanner.native_ready() else "no / older than source"
    except Exception:
        native = "?"
    keys = setting_keys([k for (k,) in conn.execute("SELECT key FROM setting ORDER BY key")])
    channel = store.get_setting(conn, "update_channel", "") or "main"
    rows = [
        ("stoner", f"{incident._version()}" + (f" ({commit}{', dirty' if dirty else ''})" if commit else "")),
        ("update_channel", channel),
        ("install", _install_kind()),
        ("OS", f"{platform.system()} {platform.release()} {platform.machine()}"),
        ("Python", platform.python_version()),
        ("Rust hook·MCP", native),
        ("agents", ", ".join(agents) or "-"),
        ("gh", "yes" if shutil.which("gh") else "no"),
        ("listen (launchd)", "yes" if install.listen_plist_path().exists() else "no"),
        ("setting keys", keys or "-"),
    ]
    return "\n".join(f"- {k}: {v}" for k, v in rows)


def _incident_text(groups: list[incident.Group]) -> str:
    out = []
    for g in groups:
        out.append(f"- `{g.fp}` {g.title} — {g.count}x, "
                   f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(g.first))} → "
                   f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(g.last))}" + (" (recurred)" if g.recurred else ""))
        trace = g.trace
        if trace:
            lines = incident.scrub(trace).rstrip().splitlines()[-TRACE_LINES:]
            out.append("  ```\n" + "\n".join("  " + x for x in lines) + "\n  ```")
    return "\n".join(out)


def _tail(path: Path, max_bytes: int = 256 * 1024) -> list[str]:
    try:
        with path.open("rb") as f:
            f.seek(max(0, path.stat().st_size - max_bytes))
            return f.read().decode(errors="replace").splitlines()
    except OSError:
        return []


def logs() -> tuple[str, int]:
    """hook-errors 끝 HOOK_ERR_LINES 줄 + 다른 로그는 오류 줄(과 이어지는 traceback 줄)만 LOG_ERR_LINES 줄. (본문, 줄 수)"""
    from stoner import trail
    parts, total = [], 0
    hook = _tail(trail.log_path("hook-errors"))[-HOOK_ERR_LINES:]
    if hook:
        parts.append(("hook-errors", hook))
    for name in LOGS:
        picked, in_trace = [], False
        for line in _tail(trail.log_path(name)):
            if (_ERR_LINE.search(line) and not _NOT_ERR.search(line)) or (in_trace and line.startswith((" ", "\t"))):
                picked.append(line)
                in_trace = "Traceback" in line or (in_trace and line.startswith((" ", "\t")))
            else:
                in_trace = False
        if picked:
            parts.append((name, picked[-LOG_ERR_LINES:]))
    out = []
    for name, lines in parts:
        total += len(lines)
        out.append(f"<details><summary>{name}.log</summary>\n\n```\n" + "\n".join(lines) + "\n```\n</details>")
    return "\n\n".join(out), total


def build(conn, description: str, fp: str | None = None, now: float | None = None) -> Draft:
    groups = incident.summarize(days=3650 if fp else incident.DAYS, now=now)
    chosen = [g for g in groups if g.fp.startswith(fp)] if fp else groups[:INCIDENTS]
    if fp and len(chosen) != 1:
        raise SystemExit(t("모르는 지문: {fp}", fp=fp))
    secrets = _secrets(conn)
    words = mask_words(conn, repo(conn))
    description = description.strip()
    title_src = description.splitlines()[0] if description else chosen[0].title
    log_text, log_lines = logs()
    sections = {
        "what": description or chosen[0].title,
        "env": environment(conn),
        "incidents": _incident_text(chosen),
        "logs": log_text,
    }
    sections = {k: mask(v, secrets, words) for k, v in sections.items()}
    title = mask(title_src, secrets, words).strip()[:80]
    return Draft(title, sections, chosen[0].fp if fp else None, None, len(chosen), log_lines, secrets, words)


DRAFT_KEEP = 30                  # 초안은 최근 이만큼만 남김
DRAFT_DAYS = 30                  # 이보다 오래된 초안은 지움


def prune(folder: Path, now: float) -> None:
    """오래됐거나 DRAFT_KEEP 개를 넘는 초안(과 딸린 표시 파일)을 지움."""
    try:
        drafts = sorted(folder.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return
    for i, p in enumerate(drafts):
        try:
            if i >= DRAFT_KEEP or now - p.stat().st_mtime > DRAFT_DAYS * 86400:
                for f in folder.glob(p.stem + ".*"):
                    f.unlink(missing_ok=True)
        except OSError:
            pass


def drafts_dir() -> Path:
    return store.db_path().parent / "bug-drafts"


def save(d: Draft, now: float | None = None) -> Path:
    folder = drafts_dir()
    folder.mkdir(parents=True, exist_ok=True)
    prune(folder, time.time() if now is None else now)
    stem = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    p, n = folder / f"{stem}.md", 0
    while p.exists():
        n += 1
        p = folder / f"{stem}-{n}.md"
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(f"# {d.title}\n\n{d.body()}\n")
    d.path = p
    return p


def load(p: Path, d: Draft) -> None:
    """편집한 초안 파일을 다시 읽음: 첫 줄 '# 제목', 나머지는 본문 그대로 (다시 가림)."""
    text = p.read_text()
    first, _, rest = text.partition("\n")
    if first.startswith("# "):
        d.title = mask(first[2:], d.secrets, d.words).strip()[:80] or d.title
    d.sections = {"__raw__": mask(rest.strip(), d.secrets, d.words)}


def body_of(d: Draft) -> str:
    raw = d.sections.get("__raw__")
    if raw is None:
        return d.body()
    mark = MARK.format(fp=d.fp) if d.fp else ""
    return raw if not mark or mark in raw else f"{raw}\n\n{mark}"


def security_word(description: str) -> str | None:
    m = _SECURITY.search(description or "")
    return m.group(0) if m else None


# ---------------------------------------------------------------- 올리기

GH_TIMEOUT = 30


def _gh(*args: str, input: str | None = None) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(["gh", *args], capture_output=True, text=True, timeout=GH_TIMEOUT, input=input)
    except (OSError, subprocess.TimeoutExpired):
        return None


def repo(conn) -> str:
    return store.get_setting(conn, "bug_repo", "").strip() or REPO


def gh_ready() -> str | None:
    """gh 로 올릴 수 없는 이유. 되면 None."""
    if not shutil.which("gh"):
        return t("gh 없음")
    r = _gh("auth", "status")
    if r is None or r.returncode != 0:
        return t("gh 로그인 안 됨")
    return None


def find_existing(rep: str, fp: str) -> dict | None:
    import json
    r = _gh("issue", "list", "-R", rep, "--state", "all", "--search", f"\"fp:{fp}\" in:body", "--json", "number,title,url",
            "--limit", "5")
    if r is None or r.returncode != 0:
        return None
    try:
        items = json.loads(r.stdout or "[]")
    except ValueError:
        return None
    return items[0] if items else None


def create(rep: str, d: Draft) -> tuple[str | None, str]:
    """(이슈 주소, 실패 이유). bug 라벨이 없으면 라벨 없이 한 번 더."""
    body = body_of(d)
    for labels in (["--label", "bug"], []):
        r = _gh("issue", "create", "-R", rep, "--title", d.title, "--body-file", "-", *labels, input=body)
        if r is not None and r.returncode == 0:
            return r.stdout.strip().splitlines()[-1], ""
    return None, (r.stderr.strip().splitlines() or ["gh issue create failed"])[-1] if r else "gh issue create failed"


def comment(rep: str, number: int, d: Draft) -> str | None:
    r = _gh("issue", "comment", str(number), "-R", rep, "--body-file", "-", input=body_of(d))
    return r.stdout.strip().splitlines()[-1] if r is not None and r.returncode == 0 and r.stdout.strip() else None


def prefilled_url(rep: str, d: Draft) -> tuple[str, bool]:
    """이슈 양식 칸을 채운 주소. 길면 칸별로 잘라 넣음. (주소, 잘랐는지)"""
    params = {"template": "bug.yml", "title": d.title}
    raw = d.sections.get("__raw__")
    fields = {"what": raw} if raw is not None else {k: v for k, v in d.sections.items() if v}
    cut, budget = False, URL_MAX
    for key in ("what", "steps", "expected", "env", "incidents", "logs"):
        val = fields.get(key, "")
        if not val:
            continue
        if len(urllib.parse.quote(val)) > budget:
            val, cut = val[: max(0, budget // 3)] + "\n…", True
        budget -= len(urllib.parse.quote(val))
        params[key] = val
    return f"https://github.com/{rep}/issues/new?" + urllib.parse.urlencode(params), cut


def _open(url: str) -> None:
    import webbrowser
    try:
        webbrowser.open(url)
    except Exception:
        pass


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip().lower()
    except EOFError:
        return ""


def show(d: Draft, rep: str) -> None:
    """올리기 전에 그대로 올라갈 제목·본문 전체와 올릴 곳을 보여 줌."""
    bar = "─" * 60
    print(bar)
    print(t("올릴 곳: https://github.com/{repo} (공개 여부는 그 레포 설정을 따름)", repo=rep))
    print(t("제목: {title}", title=d.title))
    print(bar)
    print(body_of(d))
    print(bar)


def run(description: str, fp: str | None = None, dry_run: bool = False, not_security: bool = False) -> int:
    interactive = sys.stdin.isatty()
    if not description.strip() and not fp:
        if not interactive:
            raise SystemExit(t("설명이 필요함: stoner bug \"무슨 일이 있었나\" 또는 --incident <지문>"))
        description = input(t("무슨 일이 있었나 (한 줄 이상): "))
        if not description.strip():
            raise SystemExit(t("설명이 필요함: stoner bug \"무슨 일이 있었나\" 또는 --incident <지문>"))
    conn = store.connect()
    try:
        d = build(conn, description, fp)
        rep = repo(conn)
    finally:
        conn.close()
    path = save(d)
    print(t("제목: {title}", title=d.title))
    print(t("올릴 곳: {repo}", repo=rep))
    print(t("크기 {size}자 · 사건 {n}개 · 로그 {logs}줄", size=len(d.body()), n=d.incidents, logs=d.log_lines))
    print(t("가린 항목: 토큰·비밀값·경로·사용자/호스트 이름·레포·회사 이름·이메일·대화 ID·지갑·티켓 키 (더 가릴 낱말: stoner config set bug_mask_words a,b)"))
    print(t("초안: {path}", path=path))
    if not not_security and (word := security_word(description)):
        print(t("보안 문제로 보여 공개 이슈로 올리지 않음 (단어: {word}).", word=word))
        print(t("SECURITY.md 안내대로 비공개로 알려 주세요. 초안: {path}", path=path))
        print(t("보안 문제가 아니면: stoner bug --not-security …"))
        return 2
    if dry_run:
        print(t("미리보기만 (--dry-run)"))
        return 0
    if not interactive:
        print(t("터미널이 아니라 초안만 만듦 — 올리려면 터미널에서 stoner bug 를 실행"))
        return 0
    show(d, rep)
    while True:
        answer = _ask(t("[y] 이슈 올리기  [e] 초안 편집  [N] 취소: "))
        if answer == "e":
            editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
            subprocess.run([*editor.split(), str(path)])
            load(path, d)
            show(d, rep)
            continue
        if answer != "y":
            print(t("취소함 (초안은 남아 있음)"))
            return 1
        break
    return file(rep, d)


def submit(rep: str, d: Draft, confirm_comment) -> tuple[str, str]:
    """gh 로 올리기. 같은 지문의 이슈가 있으면 confirm_comment(이슈) 가 True 일 때 댓글.
    (결과 종류, 주소 또는 이유): created·commented·existing(댓글 안 함)·failed(이유)."""
    why = gh_ready()
    if why is not None:
        return "failed", why
    if d.fp and (hit := find_existing(rep, d.fp)):
        if not confirm_comment(hit):
            return "existing", hit["url"]
        if url := comment(rep, hit["number"], d):
            incident.mark_reported(d.fp, hit["url"])
            return "commented", url
        return "failed", "gh issue comment failed"  # 댓글을 고른 사람에게 새 이슈를 만들지 않음
    url, why = create(rep, d)
    if not url:
        return "failed", why
    if d.fp:
        incident.mark_reported(d.fp, url)
    return "created", url


def file(rep: str, d: Draft) -> int:
    """터미널: gh 로 올리기 (같은 지문 이슈가 있으면 댓글을 물음), 안 되면 미리 채운 양식을 엶."""
    def confirm(hit: dict) -> bool:
        print(t("이미 같은 사건의 이슈가 있음: #{n} {title}\n{url}", n=hit["number"], title=hit["title"], url=hit["url"]))
        return _ask(t("그 이슈에 이번 환경 정보를 댓글로 붙일까요? [y/N]: ")) == "y"
    kind, value = submit(rep, d, confirm)
    if kind == "created":
        print(t("이슈 등록: {url}", url=value))
        return 0
    if kind == "commented":
        print(t("댓글 붙임: {url}", url=value))
        return 0
    if kind == "existing":
        return 0
    link, cut = prefilled_url(rep, d)
    print(t("gh 로 올리지 못함 ({why}) → 브라우저에서 미리 채운 양식을 엶", why=value))
    if cut:
        print(t("본문이 길어 일부만 채움 — 나머지는 초안 파일에서 붙여 넣기"))
    print(t("주소에 본문이 들어 있어 제출하지 않아도 브라우저 기록·GitHub 서버 기록에 남음"))
    _open(link)
    print(t("브라우저를 못 열면 이 주소로: {url}", url=link))
    return 0


# ---------------------------------------------------------------- 채널(/bug)·에이전트(MCP bug_draft)
#
# listen 의 메시지 처리(route)는 DB 쓰기 트랜잭션 안에서 돌아서 git·gh 처럼 오래 걸릴 수 있는 일을 하면 hook 이 DB 를 못 씀.
# 관리 루프도 회신·원격 승인·dispatcher 관리를 같은 스레드에서 하므로 거기서 gh 를 기다려도 안 됨.
# 그래서 route·버튼·MCP 는 요청 파일만 queue/ 에 남기고, 관리 루프(flush)는 따로 도는 작업 스레드를 깨우기만 함.

BUTTON = "bg"                      # 버튼 데이터 'bg:<f|v|x|c>:<초안 id>' 또는 'bg:i:<지문>'
_DRAFT_ID = re.compile(r"\d{8}-\d{6}(?:-\d+)?")
_MARK_RE = re.compile(r"<!-- stoner-bug v1 fp:([0-9a-f]+) -->")
AGENT_PER_HOUR = 3                 # 에이전트가 올리는 초안 알림 상한 (도배 방지)
DRAIN_MAX = 10                     # 작업 스레드가 한 번 깨어 처리할 요청 수
VIEW_MAX = 3500
PREVIEW_MAX = 2500                 # 초안 알림에 같이 보내는 본문 길이 (텔레그램 글 4096자 안)

_EN.update({
    "🐞 이슈 올리기": "🐞 File issue", "본문 보기": "Show body", "취소": "Cancel",
    "💬 그 이슈에 댓글": "💬 Comment there",
    "🐞 버그 제보 초안 — 아래 본문이 그대로 올라감, [이슈 올리기] 를 눌러야 올라감":
        "🐞 Bug report draft — the body below is what gets filed; nothing is filed until you press [File issue]",
    "에이전트가 만든 초안: {who}": "draft made by an agent: {who}",
    "에이전트가 쓴 설명 (그대로 올라감):": "description written by the agent (filed as is):",
    "(본문 일부 — 전체는 [본문 보기])": "(part of the body — [Show body] for all of it)",
    "제보할 사건을 고르세요 (최근 {days}일)": "pick an incident to report (last {days} days)",
    "최근 사건 없음 — /bug 무슨 일이 있었나 로 제보": "no recent incidents — report with /bug what happened",
    "초안 만드는 중…": "building the draft…",
    "올리는 중…": "filing…",
    "이미 처리됨": "already handled",
    "초안 없음": "draft not found",
    "🐞 제보 취소함": "🐞 report cancelled",
    "🐞 이슈 등록: {url}": "🐞 issue filed: {url}",
    "🐞 기존 이슈에 댓글: {url}": "🐞 commented on the existing issue: {url}",
    "🐞 같은 사건의 이슈가 이미 있음: #{n} {title}\n{url}\n새로 만들지 않았음 — 이번 환경 정보를 댓글로 붙일까요?":
        "🐞 an issue for this incident already exists: #{n} {title}\n{url}\nnot filed again — add this report as a comment?",
    "🐞 gh 로 올리지 못함 ({why})\n이 주소에서 올려 주세요 (칸을 미리 채움, 열기만 해도 본문이 브라우저 기록에 남음): {url}":
        "🐞 could not file with gh ({why})\nfile it here (fields prefilled; opening it keeps the body in browser history): {url}",
    "(잘림 — 전체는 초안 파일 {path})": "(cut — the full draft is {path})",
    "올릴 곳: {repo}": "target: {repo}",
    "⚠️ 새 사건: {title}": "⚠️ new incident: {title}", "🐞 제보": "🐞 Report",
    "에이전트 초안 알림이 1시간 {n}개를 넘어 건너뜀": "skipped: more than {n} agent drafts in an hour",
    "초안 요청을 남김 — 사용자 채널에 요약과 [이슈 올리기] 버튼이 감 (올리기는 사용자만)":
        "draft requested — the user's channel gets a summary with a [File issue] button (only the user can file)",
})


def _queue() -> Path:
    return drafts_dir() / "queue"


def enqueue(req: dict, now: float | None = None) -> Path:
    import json
    q = _queue()
    q.mkdir(parents=True, exist_ok=True)
    now = time.time() if now is None else now
    p = q / f"{now:.6f}-{os.getpid()}-{os.urandom(3).hex()}.json"
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({**req, "at": now}, f, ensure_ascii=False)
    return p


def is_button(data: str) -> bool:
    return data.partition(":")[0] == BUTTON


def draft_buttons(draft_id: str) -> list[list[tuple[str, str]]]:
    return [[(t("🐞 이슈 올리기"), f"{BUTTON}:f:{draft_id}"), (t("본문 보기"), f"{BUTTON}:v:{draft_id}"),
             (t("취소"), f"{BUTTON}:x:{draft_id}")]]


def summary(d: Draft, path: Path, rep: str, agent: str | None = None, agent_desc: str | None = None) -> str:
    """초안 알림: 올릴 곳·제목·크기 + 본문(PREVIEW_MAX 까지). 에이전트 초안이면 에이전트가 쓴 설명을 따로 보여 줌.
    사용자가 [이슈 올리기] 전에 무엇이 공개 레포로 가는지 이 글에서 볼 수 있게."""
    lines = [t("🐞 버그 제보 초안 — 아래 본문이 그대로 올라감, [이슈 올리기] 를 눌러야 올라감"), t("올릴 곳: {repo}", repo=rep),
             t("제목: {title}", title=d.title),
             t("크기 {size}자 · 사건 {n}개 · 로그 {logs}줄", size=len(body_of(d)), n=d.incidents, logs=d.log_lines),
             t("초안: {path}", path=path.name)]
    if agent:
        lines.append(t("에이전트가 만든 초안: {who}", who=agent[:8]))
        if agent_desc:
            lines += ["", t("에이전트가 쓴 설명 (그대로 올라감):"), agent_desc[:800]]
    body = body_of(d)
    lines += ["", "─" * 20, body[:PREVIEW_MAX]]
    if len(body) > PREVIEW_MAX:
        lines.append(t("(본문 일부 — 전체는 [본문 보기])"))
    return "\n".join(lines)


def channel_command(conn, rest: str, thread: str) -> tuple[str, list]:
    """/bug [설명] (route 안, 빠르게 끝내야 함). (답할 글, 버튼)."""
    rest = rest.strip()
    if not rest:
        groups = incident.summarize()[:INCIDENTS]
        if not groups:
            return t("최근 사건 없음 — /bug 무슨 일이 있었나 로 제보"), []
        rows = [[(f"{g.title[:40]} ×{g.count}", f"{BUTTON}:i:{g.fp}")] for g in groups]
        return t("제보할 사건을 고르세요 (최근 {days}일)", days=incident.DAYS), rows
    if word := security_word(rest):
        return "\n".join((t("보안 문제로 보여 공개 이슈로 올리지 않음 (단어: {word}).", word=word),
                          t("SECURITY.md 안내대로 비공개로 알려 주세요. 초안: {path}", path="-"))), []
    enqueue({"action": "draft", "desc": rest, "thread": thread})
    return t("초안 만드는 중…"), []


def _draft_path(draft_id: str) -> Path | None:
    if not _DRAFT_ID.fullmatch(draft_id or ""):
        return None
    p = drafts_dir() / f"{draft_id}.md"
    return p if p.is_file() else None


def answer_button(data: str, thread: str) -> tuple[str, str | None]:
    """버튼 누름 (route 안, 빠르게). (누른 사람에게 보일 짧은 글, 버튼 메시지를 바꿀 본문 또는 None)."""
    _, _, rest = data.partition(":")
    kind, _, ref = rest.partition(":")
    if kind == "i":
        if not re.fullmatch(r"[0-9a-f]{4,10}", ref):
            return t("초안 없음"), None
        enqueue({"action": "draft", "desc": "", "fp": ref, "thread": thread})
        return t("초안 만드는 중…"), None
    path = _draft_path(ref)
    if path is None:
        return t("초안 없음"), None
    done = path.with_suffix(".done")
    state = done.read_text().strip() if done.exists() else ""
    if kind == "v":
        enqueue({"action": "view", "id": ref, "thread": thread})
        return t("본문 보기"), None
    if kind == "x" and state in ("", "existing"):
        done.write_text("cancelled")
        return t("🐞 제보 취소함"), t("🐞 제보 취소함")
    if kind == "f" and not state:
        done.write_text("filing")  # 두 번 눌러도 한 번만
        enqueue({"action": "file", "id": ref, "thread": thread})
        return t("올리는 중…"), t("올리는 중…")
    if kind == "c" and state == "existing":  # 같은 사건 이슈가 있다고 알린 뒤 사용자가 댓글을 고름
        done.write_text("commenting")
        enqueue({"action": "comment", "id": ref, "thread": thread})
        return t("올리는 중…"), t("올리는 중…")
    if kind in ("f", "x", "c"):
        return t("이미 처리됨"), None
    return t("초안 없음"), None


def load_file(path: Path) -> Draft:
    text = path.read_text()
    first, _, rest = text.partition("\n")
    m = _MARK_RE.search(rest)
    return Draft(first[2:].strip() if first.startswith("# ") else path.stem, {"__raw__": rest.strip()},
                 fp=m.group(1) if m else None, path=path)


def _agent_recent(now: float) -> int:
    n = 0
    for p in drafts_dir().glob("*.agent"):
        try:
            if now - p.stat().st_mtime < 3600:
                n += 1
        except OSError:
            pass
    return n


NOTIFY = "incident_notify"          # new 면 처음 보는 사건 지문을 채널에 한 번 알림 (기본 끔)
NOTIFIED = "incident_notified"      # 알린 지문 (쉼표, 최근 NOTIFIED_MAX 개)
NOTIFIED_MAX = 200
NOTIFY_MAX = 3                      # 한 번에 알리는 새 사건 수
_seen_mtime: dict[str, float] = {}


def _notify_due(conn, ch) -> bool:
    if store.get_setting(conn, NOTIFY, "").strip().lower() != "new":
        return False
    try:
        return _seen_mtime.get(ch.name) != incident.path().stat().st_mtime
    except OSError:
        return False


def notify_new(conn, ch, now: float) -> None:
    """incident_notify=new: 처음 보는 지문마다 한 번 [제보] 버튼과 함께 알림. 사건 파일이 바뀔 때만 읽음.
    켜기 전에 이미 있던 사건은 알리지 않음 (처음 켰을 때 쏟아지지 않게)."""
    if not _notify_due(conn, ch):
        return
    _seen_mtime[ch.name] = incident.path().stat().st_mtime
    from stoner import direct, ingress
    thread = ingress.default_thread(conn, ch.name)
    send = getattr(ch, "send_buttons", None)
    groups = incident.summarize(now=now)
    raw = store.get_setting(conn, NOTIFIED, None)
    seen = raw.split(",") if raw else []
    fresh = [g for g in groups if g.fp not in seen and not g.reported]
    with conn:
        store.set_setting(conn, NOTIFIED, ",".join((seen + [g.fp for g in fresh])[-NOTIFIED_MAX:]))
    if raw is None or not thread or not send or not fresh:  # 처음 켠 회차는 기억만
        return
    secrets, words = _secrets(conn), mask_words(conn, repo(conn))
    for g in fresh[:NOTIFY_MAX]:
        text = t("⚠️ 새 사건: {title}", title=mask(g.title, secrets, words))
        direct.record_post(conn, ch.name, send(thread, text, [[(t("🐞 제보"), f"{BUTTON}:i:{g.fp}")]]), now)


_worker = None
_worker_lock = __import__("threading").Lock()


def flush(conn, ch, now: float, log=print) -> None:
    """listen 관리 루프에서 부름: 할 일(쌓인 요청·새 사건 알림)이 있으면 작업 스레드를 띄우고 바로 돌아감.
    gh·git 을 기다리는 동안에도 회신·원격 승인·dispatcher 관리는 계속 돎."""
    import threading
    global _worker
    q = _queue()
    pending = q.is_dir() and any(q.glob("*.json"))
    if not pending and not _notify_due(conn, ch):
        return
    with _worker_lock:
        if _worker is not None and _worker.is_alive():
            return
        _worker = threading.Thread(target=_work, args=(ch, log), name="stoner-bug", daemon=True)
        _worker.start()


def wait(timeout: float = 60) -> None:
    """작업 스레드가 끝날 때까지 (테스트·종료용)."""
    w = _worker
    if w is not None:
        w.join(timeout)


def _work(ch, log) -> None:
    conn = store.connect()
    try:
        try:
            notify_new(conn, ch, time.time())
        except Exception as e:
            log(f"incident notify error: {type(e).__name__}: {e}")
        drain(conn, ch, time.time(), log)
    finally:
        conn.close()


def _reply_file_result(conn, ch, thread: str, path: Path, d: Draft, rep: str, kind: str, value) -> None:
    from stoner import direct
    send = getattr(ch, "send_buttons", None)
    if kind == "created":
        msg = t("🐞 이슈 등록: {url}", url=value)
    elif kind == "commented":
        msg = t("🐞 기존 이슈에 댓글: {url}", url=value)
    elif kind == "existing":
        hit = value
        text = t("🐞 같은 사건의 이슈가 이미 있음: #{n} {title}\n{url}\n새로 만들지 않았음 — 이번 환경 정보를 댓글로 붙일까요?",
                 n=hit["number"], title=hit["title"], url=hit["url"])
        path.with_suffix(".done").write_text("existing")
        rows = [[(t("💬 그 이슈에 댓글"), f"{BUTTON}:c:{path.stem}"), (t("취소"), f"{BUTTON}:x:{path.stem}")]]
        if send:
            direct.record_post(conn, ch.name, send(thread, text, rows), time.time())
        else:
            ch.reply(thread, text, None)
        return
    else:
        msg = t("🐞 gh 로 올리지 못함 ({why})\n이 주소에서 올려 주세요 (칸을 미리 채움, 열기만 해도 본문이 브라우저 기록에 남음): {url}",
                why=value, url=prefilled_url(rep, d)[0])
    path.with_suffix(".done").write_text(kind)
    ch.reply(thread, msg, None)


def drain(conn, ch, now: float, log=print) -> None:
    """쌓인 요청 처리 (초안 → 본문 미리보기·버튼 보내기, 본문 보내기, gh 올리기·댓글). 작업 스레드에서 돎."""
    import json
    q = _queue()
    if not q.is_dir():
        return
    send = getattr(ch, "send_buttons", None)
    for req_path in sorted(q.glob("*.json"))[:DRAIN_MAX]:
        try:
            req = json.loads(req_path.read_text())
        except (OSError, ValueError):
            req = {}
        try:
            req_path.unlink()
        except OSError:
            continue
        from stoner import direct, ingress
        thread = req.get("thread") or ingress.default_thread(conn, ch.name)
        if not thread:
            continue
        action = req.get("action")
        try:
            if action == "draft":
                agent = req.get("agent")
                if agent and _agent_recent(now) >= AGENT_PER_HOUR:
                    log(t("에이전트 초안 알림이 1시간 {n}개를 넘어 건너뜀", n=AGENT_PER_HOUR))
                    continue
                try:
                    d = build(conn, req.get("desc", ""), req.get("fp"), now)
                except SystemExit as e:
                    ch.reply(thread, str(e), None)
                    continue
                path = save(d, now)
                if agent:
                    path.with_suffix(".agent").write_text(agent)
                head = summary(d, path, repo(conn), agent, d.sections.get("what") if agent else None)
                if send:
                    direct.record_post(conn, ch.name, send(thread, head, draft_buttons(path.stem)), now)
                else:
                    ch.reply(thread, head, None)
            elif action == "view":
                path = _draft_path(req.get("id", ""))
                if path:
                    body = path.read_text()
                    if len(body) > VIEW_MAX:
                        body = body[:VIEW_MAX] + "\n" + t("(잘림 — 전체는 초안 파일 {path})", path=path.name)
                    ch.reply(thread, body, None)
            elif action in ("file", "comment"):
                path = _draft_path(req.get("id", ""))
                if path:
                    d, rep = load_file(path), repo(conn)
                    # [이슈 올리기]: 같은 사건 이슈가 있으면 올리지 않고 물음. [댓글]: 사용자가 고른 뒤라 바로 댓글
                    found = {}

                    def confirm(hit, found=found):
                        found.update(hit)
                        return action == "comment"
                    kind, value = submit(rep, d, confirm)
                    _reply_file_result(conn, ch, thread, path, d, rep, kind, found if kind == "existing" else value)
        except Exception as e:  # 한 요청이 실패해도 다음 요청은 계속
            incident.record_exc("bug-flush")
            log(f"bug flush error: {type(e).__name__}: {e}")


def agent_draft(description: str, fp: str | None, session: str | None) -> str:
    """MCP bug_draft: 요청만 남김. 실제 초안·알림은 listen 이 만들고, 올리기는 사용자가 버튼으로만."""
    if not (description or "").strip() and not fp:
        raise ValueError(t("설명이 필요함: stoner bug \"무슨 일이 있었나\" 또는 --incident <지문>"))
    if word := security_word(description or ""):
        return t("보안 문제로 보여 공개 이슈로 올리지 않음 (단어: {word}).", word=word) + " SECURITY.md"
    enqueue({"action": "draft", "desc": description or "", "fp": fp, "agent": session or "agent"})
    return t("초안 요청을 남김 — 사용자 채널에 요약과 [이슈 올리기] 버튼이 감 (올리기는 사용자만)")
