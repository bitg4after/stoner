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
    prod_guess.<레포> 의 레포 이름, git 사용자 이메일의 회사 도메인, 설정 bug_mask_words(쉼표). 일반 낱말·짧은 낱말·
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
    email = _git("config", "user.email") or ""
    domain = email.rpartition("@")[2].split(".")[0]
    if domain and domain not in ("gmail", "users", "icloud", "naver", "outlook", "hotmail", "yahoo", "proton", "kakao"):
        words.append(domain)
    words += [w.strip() for w in store.get_setting(conn, "bug_mask_words", "").split(",")]
    skip = set(_GENERIC) | {x.lower() for x in (rep or REPO).split("/")}
    out = {w for w in words if len(w) >= 4 and w.lower() not in skip and not w.startswith(".")}
    return tuple(sorted(out, key=len, reverse=True))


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


def save(d: Draft, now: float | None = None) -> Path:
    folder = store.db_path().parent / "bug-drafts"
    folder.mkdir(parents=True, exist_ok=True)
    prune(folder, time.time() if now is None else now)
    p = folder / time.strftime("%Y%m%d-%H%M%S.md", time.localtime(now))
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

def _gh(*args: str, input: str | None = None) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(["gh", *args], capture_output=True, text=True, timeout=60, input=input)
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


def file(rep: str, d: Draft) -> int:
    """gh 로 올리기 (같은 지문 이슈가 있으면 댓글 제안), 안 되면 미리 채운 양식을 엶."""
    why = gh_ready()
    if why is None:
        if d.fp and (hit := find_existing(rep, d.fp)):
            print(t("이미 같은 사건의 이슈가 있음: #{n} {title}\n{url}", n=hit["number"], title=hit["title"], url=hit["url"]))
            if _ask(t("그 이슈에 이번 환경 정보를 댓글로 붙일까요? [y/N]: ")) == "y":
                if url := comment(rep, hit["number"], d):
                    print(t("댓글 붙임: {url}", url=url))
                    incident.mark_reported(d.fp, hit["url"])
                    return 0
            else:
                return 0
        url, why = create(rep, d)
        if url:
            print(t("이슈 등록: {url}", url=url))
            if d.fp:
                incident.mark_reported(d.fp, url)
            return 0
    link, cut = prefilled_url(rep, d)
    print(t("gh 로 올리지 못함 ({why}) → 브라우저에서 미리 채운 양식을 엶", why=why))
    if cut:
        print(t("본문이 길어 일부만 채움 — 나머지는 초안 파일에서 붙여 넣기"))
    print(t("주소에 본문이 들어 있어 제출하지 않아도 브라우저 기록·GitHub 서버 기록에 남음"))
    _open(link)
    print(t("브라우저를 못 열면 이 주소로: {url}", url=link))
    return 0
