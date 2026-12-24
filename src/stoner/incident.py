"""사건(incident) 기록: 예외·hook 실패·느린 처리를 한 줄씩 남기고, 읽을 때 지문(fingerprint)으로 묶음.

- 저장: 데이터 폴더의 incidents.jsonl (DB 아님 — `database is locked` 같은 DB 문제 자체가 사건이라 DB 에 쓰면 정작 필요할 때 못 씀).
  Python·Rust(native hook) 둘 다 같은 형식으로 append 만 함. MAX_BYTES 를 넘으면 .1 로 한 번 돌림 (최대 2배).
- 쓸 때 비밀값·개인정보 모양을 가림(scrub). 읽어서 보여 줄 때 한 번 더 가림 (Rust 가 쓴 줄 포함).
- 지문은 읽을 때 계산 → 쓰는 쪽(Python·Rust)은 필드만 채우면 됨.
- 기록 실패는 조용히 무시 (사건 기록 때문에 hook·listen 이 멈추면 안 됨).

종류(kind): error(Python 예외) · hook-fail(Rust hook 이 기록한 실패) · slow(기준 시간 초과) · cleared(해결 표시).
"""
import getpass
import hashlib
import json
import os
import re
import socket
import sqlite3
import sys
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path

from stoner import i18n, store

_EN = {
    "[최근 사건 · {days}일]": "[recent incidents · {days} days]",
    "{n}회": "{n}x", "마지막 {ago} 전": "last {ago} ago", "재발": "recurred",
    "자세히: stoner bug --list · 제보: stoner bug --incident <지문> · 해결 표시: stoner bug --clear <지문>":
        "details: stoner bug --list · report: stoner bug --incident <fingerprint> · mark resolved: stoner bug --clear <fingerprint>",
    "최근 {days}일 사건 없음": "no incidents in the last {days} days",
    "지문 {fp} 해결 표시": "marked {fp} resolved",
    "모르는 지문: {fp}": "unknown fingerprint: {fp}",
    "처음 {first} · 마지막 {last} · {n}회": "first {first} · last {last} · {n}x",
    "제보됨 {url}": "reported {url}",
    "느림": "slow", "오류": "error", "hook 실패": "hook failure",
    "단계별 시간 (ms)": "stage timings (ms)",
    "세부 시간 (ms, 일부 중첩)": "detailed timings (ms, some overlap)",
    "hook 1회가 이보다 오래 걸리면 느림 사건으로 기록 (밀리초, 0 이면 끔)":
        "record a slow incident when one hook run takes longer than this (ms, 0 = off)",
    "MCP 도구 1회가 이보다 오래 걸리면 느림 사건 (밀리초, 0 이면 끔)":
        "slow incident when one MCP tool call takes longer than this (ms, 0 = off)",
    "listen 의 메시지 1건 처리·관리 1회차가 이보다 오래 걸리면 느림 사건 (밀리초, 0 이면 끔)":
        "slow incident when listen takes longer than this for one message or one manage round (ms, 0 = off)",
    "{n}초": "{n}s", "{n}분": "{n}m", "{n}시간": "{n}h", "{n}일": "{n}d",
}
t = i18n.translator(_EN)

FILE = "incidents.jsonl"
MAX_BYTES = 1024 * 1024
TRACE_MAX = 4000            # traceback 은 끝부분만 (가장 안쪽 프레임이 끝에 있음)
MSG_MAX = 500
SENT_MAX = 500              # 프로세스 안 throttle 기록 상한 (넘으면 지난 것부터 비움)
THROTTLE_SEC = 60           # 같은 프로세스에서 같은 지문은 이 간격에 한 줄만 (listen·MCP 같은 오래 사는 프로세스의 폭주 방지)
SLOW_FLOOR_MS = 200         # 이보다 빠르면 기준값(설정)을 읽지도 않음 — hook 의 평소 경로에 비용 0
DAYS = 7

# 느림 기준 (밀리초). 권한 확인 알림 hook(hook-notify)은 자리 비움 중 사용자 답을 기다리느라 오래 걸리는 게 정상이라 재지 않음. stoner config set <키> <값> 으로 조정, 0 이면 그 경로는 느림 기록 끔
SETTINGS = {
    "incident_slow_hook_ms": (800.0, "hook 1회가 이보다 오래 걸리면 느림 사건으로 기록 (밀리초, 0 이면 끔)"),
    "incident_slow_mcp_ms": (3000.0, "MCP 도구 1회가 이보다 오래 걸리면 느림 사건 (밀리초, 0 이면 끔)"),
    "incident_slow_listen_ms": (5000.0, "listen 의 메시지 1건 처리·관리 1회차가 이보다 오래 걸리면 느림 사건 (밀리초, 0 이면 끔)"),
}
_SLOW_KEY = {"hook": "incident_slow_hook_ms", "hook-rs": "incident_slow_hook_ms",
             "mcp": "incident_slow_mcp_ms",
             "listen": "incident_slow_listen_ms", "listen-manage": "incident_slow_listen_ms"}

_PKG = Path(__file__).resolve().parent
_sent: dict[str, float] = {}


def path() -> Path:
    # hook-errors.log 와 같은 폴더 (Rust hook 도 DB 경로의 부모 폴더에 씀)
    return store.db_path().parent / FILE


# ---------------------------------------------------------------- 가리기

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_WALLET = re.compile(r"\b0x([0-9a-fA-F]{4})[0-9a-fA-F]{32,}([0-9a-fA-F]{4})\b")
_UUID = re.compile(r"\b([0-9a-f]{4})[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
# 티켓 키 (회사·프로젝트 이름이 드러남). 표준·인코딩 이름은 남김
_TICKET = re.compile(r"\b(?!(?:UTF|ISO|SHA|RFC|CVE|TLS|HTTP|X|PEP|GPT|EUC|CP)-)[A-Z][A-Z0-9]{1,9}-\d+\b")
# chat_id=123, "chat_id": -100123 꼴 (텔레그램 대화·사용자 ID) + 단독으로 나온 텔레그램 그룹 ID(-100…)
_CHAT = re.compile(r"((?:chat|user|from|author)_?id[\s\"':=]{1,4})-?\d{5,}", re.I)
_GROUP_ID = re.compile(r"(?<![\w-])-100\d{8,}\b")
_DONE = r"(?!\[(?:토큰 |비밀값 )?가림\](?!\w))"   # 이미 가린 자리. 그 글자를 흉내 내고 값을 이어 붙인 것은 아님
# channels.redact 가 모르는 토큰 모양: GitHub·Anthropic·OpenAI·AWS 키, JWT, Bearer/Basic, key=value 꼴 비밀값
_TOKENS = (
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"), "[토큰 가림]"),
    (re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}"), "[토큰 가림]"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[토큰 가림]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "[토큰 가림]"),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{12,}"), r"\1 [가림]"),
    (re.compile(r"(?i)(?<![a-z0-9])((?:secret[_-]?access[_-]?key|access[_-]?key|api[_-]?key|private[_-]?key|password|passwd|"
                r"pwd|secret|token|authorization|auth)[\"']?\s*(?:\+?=|:)\s*[\"']?)" + _DONE + r"(?!(?<=[Tt]oken=)\d{1,4}\b|(?<=TOKEN=)\d{1,4}\b)[^\s\"',;&]+"), r"\1[가림]"),
)
# AWS 비밀 키는 앞머리가 없는 40글자라 모양만으로는 모름 → 대·소문자와 숫자가 다 있고 가까이에 이름이나 키 ID 가 있을 때만.
# 커밋 해시(40글자)는 소문자와 숫자뿐이라 안 걸림
_AWS_SECRET = re.compile(r"(?<![A-Za-z0-9_/+-])(?=[^A-Z]{0,39}[A-Z])(?=[^a-z]{0,39}[a-z])(?=[^0-9]{0,39}[0-9])[A-Za-z0-9/+]{40}(?![A-Za-z0-9_/+=-])")
_AWS_NAME = re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|(?i:(?<![a-z0-9])aws(?![a-z0-9])[^\n]{0,40}?(?:secret|credential|key|키|시크릿|비밀)|"
                       r"secret[\s_-]?(?:access[\s_-]?)?key|access[\s_-]?key|(?:비밀|시크릿|액세스)\s?키)")
# 명령 인자로 준 비밀값. 이름이 비밀번호처럼 생기지 않아 (-p, -u 사용자:값) 위 모양으로는 못 잡음.
# $변수는 값이 아니라 남김. 앞 토막 길이를 묶어 둔 것은 긴 글에서 느려지지 않게
_VALUE = r"(?!\"?\$(?!'))(?![\"']?\[(?:토큰 |비밀값 )?가림\])(?:\$'(?:[^'\\\n]|\\.)*'|'[^'\n]*'|\"[^\"\n]*\"|[^\s'\"|;&<>()]+)"
_PLAIN = r"(?!(?:\d{1,4}|true|false|on|off|yes|no|ok|none|null|string|boolean|number|undefined|str|bool|int)(?![^\s\"',;&|)]))"  # PASS=12 · MAX_TOKEN=4096 은 비밀값이 아님
_WITHIN = r"[^|;&\n]{0,400}?\s"
_ARGS = tuple((re.compile(pattern), r"\1[가림]") for pattern in (
    r"((?<![\w.-])(?:mysql|mysqldump|mysqladmin|mysqlimport|mysqlsh|mariadb|mariadb-dump|7z|7za)\s(?:" + _WITHIN + r")??-p)" + _VALUE,
    r"((?<![\w.-])sshpass\s(?:" + _WITHIN + r")??-p\s*)" + _VALUE,
    r"((?<![\w.-])(?:docker|podman|nerdctl|oras|crane|skopeo|helm\s+registry)\s+login\s(?:" + _WITHIN + r")??-p[\s=]*)" + _VALUE,
    r"((?<![\w.-])mongo(?:sh|dump|restore|export|import)?\s(?:" + _WITHIN + r")??-p(?!ort\b)\s*)" + _VALUE,
    r"((?<![\w.-])redis-cli\s(?:" + _WITHIN + r")??-a\s*)" + _VALUE,
    r"((?<![\w.-])(?:zip|unzip)\s(?:" + _WITHIN + r")??-P\s*)" + _VALUE,
    r"((?<![\w.-])openssl\s(?:" + _WITHIN + r")??(?:-(?:k|K)\s+|pass:))" + _VALUE,
    r"((?<![\w.-])htpasswd\s+(?:-\w+\s+)*-\w*b\w*\s+(?:-\w+\s+)*\S+\s+\S+\s+)" + _VALUE,
    r"((?<![\w.-])aws\s+configure\s+set\s+\S*(?:secret|token|access_key)\S*\s+)" + _VALUE,
    # curl -u 사용자:비밀번호. 비밀번호 없이 '키:' 만 쓰는 API 도 있어 그때는 앞쪽을 가림
    r"((?<![\w.-])(?:curl|wget|http|https|xh)\s(?:" + _WITHIN + r")??(?:-[a-zA-Z]{0,8}[uU]|--(?:proxy-)?user|--auth)[\s=]*[\"']?(?![$\"'])[^\s:\"'$|;&]+:)[^\s\"'|;&]+",
    r"((?<![\w.-])(?:curl|wget|http|https|xh)\s(?:" + _WITHIN + r")??(?:-[a-zA-Z]{0,8}[uU]|--(?:proxy-)?user|--auth)[\s=]*[\"']?)(?![$\"'\[])[^\s:\"'$|;&]+(?=:(?:\s|$|[\"'](?:\s|$)))",
    # 비밀번호만 따옴표로 감싼 것: -u 이름:'값'
    r"((?<![\w.-])(?:curl|wget|http|https|xh)\s(?:" + _WITHIN + r")??(?:-[a-zA-Z]{0,8}[uU]|--(?:proxy-)?user|--auth)[\s=]*[^\s:\"'$|;&]+:)(?:'[^'\n]+'|\"[^\"\n]+\")",
    r"((?<![\w-])--(?:[a-z]+-)*(?:password|passwd|passphrase|pass|token|secret|api-?key|access-key|secret-key|private-key)[ \t]+)(?!-|\d{1,6}(?!\S)|id=)" + _VALUE,
    r"((?<![\w-])--(?:[a-z]+-)*(?:password|passwd|passphrase|pass|token|secret|api-?key|access-key|secret-key|private-key)=)" + _VALUE,
    r"((?i:(?<![\w-])(?:[a-z0-9]+_)*(?:pass|passphrase))\+?=)" + _PLAIN + _VALUE,
    r"((?<![A-Za-z0-9])[a-z][A-Za-z0-9]{0,40}(?:Token|Secret|Password|Passwd|ApiKey|AccessKey|SecretKey|PrivateKey)[\"']?\s*[=:]\s*[\"']?)" + _PLAIN + _DONE + r"[^\s\"',;&]+",
    r"((?<![\w$])(?:(?:[A-Z0-9]+_)*(?:PASS|[A-Z0-9]*(?:PASSWORD|PASSWD|PASSPHRASE|TOKEN|SECRET|APIKEY|API_KEY|ACCESS_KEY|SECRET_KEY))|(?:[A-Z0-9]+_)+PWD)\+?=)" + _PLAIN + _VALUE,
    r"((?i:aws_(?:secret_access_key|session_token))[ \t]+)" + _DONE + r"[!-~]{8,}",
    r"((?i:authorization)[\"']?\s*[=:]\s*[\"']?[A-Za-z][\w-]{0,30}\s+)(?!\[)[^\s\"']+",
    r"((?<![\w.-])(?:echo|printf)\s+(?:-n\s+)?)" + _VALUE + r"(?=\s*\|[^|;&\n]{0,400}--password-stdin)",
    r"(\b[a-zA-Z][a-zA-Z0-9+.-]{1,20}://[^\s:/@\"']{0,200}:)(?![$\[])[^\s/\"']+(?=@)",
))
_SEG = r"[^\s'\"<>:,()\[\]{}]"
_SEG_NS = r"[^\s'\"<>:,()\[\]{}/]"
# 따옴표 안 절대 경로 (traceback 의 File "…" 등, 공백이 있어도 통째로)
_QUOTED_PATH = re.compile(r"([\"'])((?:~|/)[^\"'\n]*/[^\"'\n]*)\1")
# file: 주소 속 경로
_FILE_URL = re.compile(r"\bfile:(?://)?((?:~|/)" + _SEG + r"+)")
# 홈 아래 경로는 공백이 든 폴더 이름도 이어서 봄 (My Documents 등). 뒤 낱말까지 먹어도 남는 건 마지막 조각뿐이라 새지 않음
_HOME_PATH = re.compile(r"(?<![\w.:/~<>-])(?:~|/Users|/home)/" + _SEG + r"+(?: " + _SEG_NS + r"+)*"
                        r"(?:/" + _SEG + r"+(?: " + _SEG_NS + r"+)*)*")
# 경로: 앞이 단어·점·콜론·슬래시·<·> 가 아닌 / 로 시작 (URL 경로는 호스트 뒤, 닫는 태그 </x> 는 < 뒤라 안 걸림)
_PATH = re.compile(r"(?<![\w.:/~<>-])(?:~|/)(?:" + _SEG + r"+/)*" + _SEG_NS + r"+")
# 상대 경로 (조각 3개 이상: PycharmProjects/<레포>/src/a.py). stoner/… 는 stoner 안 경로라 남김. URL 은 / 뒤라 안 걸림
_REL_PATH = re.compile(r"(?<![\w.:/~<>@-])(?!stoner/)[\w.-]+(?:/[\w.-]+){2,}")


def _short(raw: str) -> str:
    p = raw.replace("~", str(Path.home()), 1) if raw.startswith("~") else raw
    if p.startswith("/"):
        try:
            return f"stoner/{Path(p).resolve(strict=False).relative_to(_PKG)}"
        except (ValueError, OSError, RuntimeError):
            pass
    name = raw.rstrip("/").rsplit("/", 1)[-1]
    return f"<path>/{name}" if name else "<path>"


def _short_path(m: re.Match) -> str:
    return _short(m.group(0))


def _identity() -> list[str]:
    out = []
    for fn in (getpass.getuser, socket.gethostname):
        try:
            v = fn().split(".")[0]
        except Exception:
            continue
        if len(v) >= 3:
            out.append(v)
    return out


def aws_secrets(text: str) -> list[tuple[int, int]]:
    """이름이나 키 ID 곁에 있는 AWS 비밀 키의 자리 (앞 120글자·뒤 60글자 안)."""
    return [m.span() for m in _AWS_SECRET.finditer(text)
            if _AWS_NAME.search(text, max(0, m.start() - 120), m.start()) or _AWS_NAME.search(text, m.end(), m.end() + 60)]


def scrub_credentials(text: str, secrets: tuple[str, ...] = ()) -> str:
    from stoner.channels import redact

    for a, b in reversed(aws_secrets(text)):  # 키 ID 를 가리기 전에: 그것이 이름 노릇을 함
        text = text[:a] + "[가림]" + text[b:]
    for s in sorted((s for s in secrets if s and len(s) >= 6), key=len, reverse=True):
        text = text.replace(s, "[가림]")
    text = hide_arguments(redact(text))
    for rx, rep in _TOKENS:
        text = rx.sub(rep, text)
    return text


def hide_arguments(text: str) -> str:
    """명령 인자·환경 변수·주소로 준 비밀번호 (mysql -p값, curl -u 이름:값, PGPASSWORD=값)."""
    for rx, rep in _ARGS:
        text = rx.sub(rep, text)
    return text


def scrub(text: str, secrets: tuple[str, ...] = ()) -> str:
    """사건·제보에 넣기 전에 가림: 토큰·URL 속 키(channels.redact + GitHub·Anthropic·OpenAI·AWS 키·JWT·Bearer·key=value),
    알려진 비밀값(정확히 일치), 경로(따옴표 안·file:·공백 든 홈 경로·상대 경로 포함, stoner 안은 상대 경로, 밖은 파일 이름만),
    이메일, 대화·사용자·그룹 ID, 지갑·긴 hex, 티켓 키, 세션 UUID, OS 사용자명·호스트명."""
    if not text:
        return text
    text = scrub_credentials(text, secrets)
    text = _EMAIL.sub("<email>", text)
    text = _QUOTED_PATH.sub(lambda m: m.group(1) + _short(m.group(2)) + m.group(1), text)
    text = _FILE_URL.sub(lambda m: "file:" + _short(m.group(1)), text)
    text = _HOME_PATH.sub(_short_path, text)
    text = _PATH.sub(_short_path, text)
    text = _REL_PATH.sub(_short_path, text)
    text = _CHAT.sub(r"\1<id>", text)
    text = _GROUP_ID.sub("<chat>", text)
    text = _WALLET.sub(r"0x\1…\2", text)
    text = _UUID.sub(r"\1…", text)
    text = _TICKET.sub("<ticket>", text)
    for word in _identity():
        text = re.sub(rf"(?<![\w-]){re.escape(word)}(?![\w-])", "<user>", text)
    return text


# ---------------------------------------------------------------- 쓰기

def _version() -> str:
    try:
        from importlib.metadata import version
        return version("stoner")
    except Exception:
        return "?"


def _lock(fd: int) -> bool:
    """0.3초까지만 기다림: 사건 한 줄 때문에 hook 이 제한 시간을 넘기지 않게. 못 잡으면 그 사건은 남기지 않음."""
    import fcntl
    for _ in range(30):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            time.sleep(0.01)
    return False


def _append(rec: dict) -> None:
    """한 줄 append. 파일에 flock 을 잡고 크기를 본 뒤 돌림 → 두 프로세스가 동시에 돌려 .1 을 덮어 기록을 잃지 않음
    (Rust hook 도 같은 방식). 기다리는 동안 다른 프로세스가 돌렸으면 새 파일을 열어 씀."""
    try:
        p = path()
        p.parent.mkdir(parents=True, exist_ok=True)
        line = (json.dumps(rec, ensure_ascii=False) + "\n").encode()
        for _ in range(3):
            fd = os.open(p, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                if not _lock(fd):
                    return
                try:
                    if os.fstat(fd).st_ino != os.stat(p).st_ino:
                        continue
                except FileNotFoundError:
                    continue
                if os.fstat(fd).st_size > MAX_BYTES:
                    os.replace(p, p.with_name(FILE + ".1"))
                    continue  # 잠근 채 돌렸으니 다음 회차에 새 파일을 만들어 씀
                os.write(fd, line)  # 한 줄을 write 한 번에 (O_APPEND → 줄이 섞이지 않음)
                return
            finally:
                os.close(fd)
    except Exception:
        pass


def _throttled(rec: dict, now: float) -> bool:
    fp = fingerprint(rec)
    if now - _sent.get(fp, 0) < THROTTLE_SEC:
        return True
    if len(_sent) > SENT_MAX:  # 오래 사는 프로세스(listen·MCP)에서 계속 커지지 않게
        for k in [k for k, v in _sent.items() if now - v >= THROTTLE_SEC]:
            del _sent[k]
    _sent[fp] = now
    return False


def _first_today(fp: str, now: float) -> bool:
    """이 지문의 traceback 을 오늘 처음 남기는지 (데이터 폴더의 작은 표시 파일). 매번 실패하는 hook 이 5KB 짜리
    traceback 으로 파일을 금방 채워 다른 사건을 밀어내지 않게, 같은 지문은 하루 한 번만 traceback 을 남김."""
    try:
        mark = path().parent / "incidents.seen" / fp
        try:
            if now - mark.stat().st_mtime < 86400:
                return False
        except FileNotFoundError:
            mark.parent.mkdir(parents=True, exist_ok=True)
        mark.touch()
        os.utime(mark, (now, now))
        return True
    except OSError:
        return True


def _frame(tb) -> str:
    """stoner 코드 안의 가장 안쪽 프레임 "파일:함수" (지문용). 없으면 가장 안쪽 프레임."""
    frames = traceback.extract_tb(tb) if tb else []
    ours = [f for f in frames if Path(f.filename).resolve().is_relative_to(_PKG)]
    f = (ours or frames or [None])[-1]
    if f is None:
        return ""
    try:
        name = str(Path(f.filename).resolve().relative_to(_PKG))
    except ValueError:
        name = Path(f.filename).name
    return f"{name}:{f.name}"


def record_exc(where: str, exc: BaseException | None = None, now: float | None = None) -> None:
    """지금 처리 중인 예외(또는 exc)를 error 사건으로 남김. except 블록 안에서 부름."""
    try:
        exc = exc or sys.exc_info()[1]
        if exc is None:
            return
        now = time.time() if now is None else now
        trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        rec = {"ts": round(now, 3), "kind": "error", "where": where, "type": type(exc).__name__,
               "frame": _frame(exc.__traceback__), "msg": scrub(str(exc))[:MSG_MAX], "ver": _version(), "pid": os.getpid()}
        if _throttled(rec, now):
            return
        if _first_today(fingerprint(rec), now):
            rec["trace"] = scrub(trace)[-TRACE_MAX:]
        _append(rec)
    except Exception:
        pass


def slow_ms(where: str, conn: sqlite3.Connection | None = None) -> float:
    """where 경로의 느림 기준(밀리초). 설정 → 기본값. 0 이면 끔."""
    key = _SLOW_KEY.get(where.split(":")[0])
    if not key:
        return 0.0
    default = SETTINGS[key][0]
    try:
        if conn is None:
            db = store.db_path()
            if not db.exists():
                return default
            c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=0.2)
            try:
                row = c.execute("SELECT value FROM setting WHERE key = ?", (key,)).fetchone()
            finally:
                c.close()
        else:
            row = conn.execute("SELECT value FROM setting WHERE key = ?", (key,)).fetchone()
        return max(0.0, float(row[0])) if row and str(row[0]).strip() else default
    except Exception:
        return default


def check_slow(where: str, ms: float, stages: dict[str, float] | None = None, conn: sqlite3.Connection | None = None,
               now: float | None = None, *, timings: dict[str, float] | None = None) -> bool:
    """ms 가 기준을 넘으면 slow 사건으로 남기고 True. 기준 아래 SLOW_FLOOR_MS 면 설정을 읽지도 않음."""
    try:
        if ms < SLOW_FLOOR_MS:
            return False
        limit = slow_ms(where, conn)
        if not limit or ms < limit:
            return False
        now = time.time() if now is None else now
        stages = {k: round(v) for k, v in (stages or {}).items()}
        top = max(stages, key=stages.get) if stages else ""
        detail = " ".join(f"{k}={v}" for k, v in stages.items())
        rec = {"ts": round(now, 3), "kind": "slow", "where": where, "ms": round(ms), "limit": round(limit),
               "stage": top, "msg": scrub(detail)[:MSG_MAX], "ver": _version(), "pid": os.getpid()}
        if timings:
            rec["timings_ms"] = {name: round(value) for name, value in timings.items()}
        if not _throttled(rec, now):
            _append(rec)
        return True
    except Exception:
        return False


@dataclass
class Timer:
    """단계별 시간 재기. with Timer("listen-manage") as tm: ... tm.stage("watch") ...
    끝날 때 전체 시간이 기준을 넘으면 slow 사건 (단계별 ms 포함). 예외로 끝나도 시간은 잼."""
    where: str
    conn: sqlite3.Connection | None = None
    stages: dict[str, float] = field(default_factory=dict)
    timings: dict[str, float] = field(default_factory=dict)
    _t0: float = 0.0
    _last: float = 0.0

    def __enter__(self) -> "Timer":
        self._t0 = self._last = time.monotonic()
        return self

    def stage(self, name: str) -> None:
        """앞 표시부터 지금까지를 name 단계로."""
        now = time.monotonic()
        self.stages[name] = self.stages.get(name, 0.0) + (now - self._last) * 1000
        self._last = now

    def __exit__(self, *exc) -> None:
        check_slow(self.where, (time.monotonic() - self._t0) * 1000, self.stages, self.conn, timings=self.timings)


def clear(fp: str, now: float | None = None) -> bool:
    """지문(앞부분 가능)을 해결 표시. 지우지 않고 cleared 줄을 남김 → 그 뒤 다시 나면 재발로 보임."""
    groups = [g for g in summarize(days=3650) if g.fp.startswith(fp)]
    if len(groups) != 1:
        return False
    _append({"ts": round(time.time() if now is None else now, 3), "kind": "cleared", "fp": groups[0].fp})
    return True


def mark_reported(fp: str, url: str, now: float | None = None) -> None:
    """이 지문을 이슈로 제보함 (doctor·목록에 표시)."""
    _append({"ts": round(time.time() if now is None else now, 3), "kind": "reported", "fp": fp, "url": url})


# ---------------------------------------------------------------- 읽기

_NORM = (
    (re.compile(r"<path>/[^\s'\",)]*"), "<p>"),   # 가린 경로는 파일 이름도 지문에서 뺌
    (re.compile(r"<[^<>]{1,40}>"), "<>"),
    (re.compile(r"'[^']*'|\"[^\"]*\""), "''"),
    (re.compile(r"0x[0-9a-fA-F]+|\b[0-9a-f]{6,}\b"), "#"),
    (re.compile(r"\d+(?:\.\d+)?"), "#"),
    (re.compile(r"\s+"), " "),
)


def _norm(msg: str) -> str:
    msg = _PATH.sub("<p>", msg or "")
    for rx, rep in _NORM:
        msg = rx.sub(rep, msg)
    return msg.strip()[:200]


def fingerprint(rec: dict) -> str:
    """같은 원인의 사건을 묶는 열 자리 지문. slow 는 경로·가장 오래 걸린 단계, 나머지는 경로·예외 타입·프레임·정규화한 메시지."""
    if rec.get("fp"):
        return rec["fp"]
    kind = rec.get("kind", "")
    if kind == "slow":
        key = f"slow|{rec.get('where', '')}|{rec.get('stage', '')}"
    else:
        key = "|".join((kind, rec.get("where", ""), rec.get("type", ""), rec.get("frame", ""), _norm(rec.get("msg", ""))))
    return hashlib.sha1(key.encode()).hexdigest()[:10]


def read(days: float = DAYS, now: float | None = None) -> list[dict]:
    """최근 days 일의 줄 (회전된 .1 포함, 오래된 것부터). 깨진 줄은 건너뜀."""
    now = time.time() if now is None else now
    since = now - days * 86400
    out = []
    p = path()
    for f in (p.with_name(FILE + ".1"), p):
        try:
            with f.open(errors="replace") as fh:
                for line in fh:
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(rec, dict) and float(rec.get("ts") or 0) >= since:
                        out.append(rec)
        except (OSError, ValueError, TypeError):
            continue
    out.sort(key=lambda r: float(r.get("ts") or 0))
    return out


@dataclass
class Group:
    fp: str
    kind: str
    where: str
    title: str
    count: int = 0
    first: float = 0.0
    last: float = 0.0
    latest: dict = field(default_factory=dict)
    cleared_at: float = 0.0
    recurred: bool = False
    reported: str = ""
    trace: str = ""             # 가장 최근에 남은 traceback (같은 지문은 하루 한 번만 남김)


def _title(rec: dict) -> str:
    kind = rec.get("kind")
    if kind == "slow":
        stage = f" · {rec['stage']}" if rec.get("stage") else ""
        return f"{t('느림')} {rec.get('where', '')} {rec.get('ms', '?')}ms ≥ {rec.get('limit', '?')}ms{stage}"
    head = rec.get("type") or (t("hook 실패") if kind == "hook-fail" else t("오류"))
    msg = " ".join(scrub(rec.get("msg", "")).split())
    return f"{rec.get('where', '')} {head}: {msg}"[:160]


def summarize(days: float = DAYS, now: float | None = None) -> list[Group]:
    """지문별로 묶음. 해결 표시 뒤에 없던 것은 빠지고, 해결 표시 뒤에 다시 난 것은 recurred. 마지막 시각이 최근인 순."""
    groups: dict[str, Group] = {}
    cleared: dict[str, float] = {}
    reported: dict[str, str] = {}
    for rec in read(days, now):
        if rec.get("kind") == "reported":
            reported[rec.get("fp", "")] = rec.get("url", "")
            continue
        if rec.get("kind") == "cleared":
            cleared[rec.get("fp", "")] = float(rec["ts"])
            g = groups.get(rec.get("fp", ""))
            if g:  # 해결 표시 전 기록은 세지 않음
                g.count, g.cleared_at = 0, float(rec["ts"])
            continue
        fp = fingerprint(rec)
        g = groups.setdefault(fp, Group(fp, rec.get("kind", ""), rec.get("where", ""), _title(rec)))
        ts = float(rec.get("ts") or 0)
        if g.count == 0:
            g.first = ts
        g.count += 1
        g.last, g.latest, g.title = ts, rec, _title(rec)
        if rec.get("trace"):
            g.trace = rec["trace"]
        if fp in cleared:
            g.recurred = True
    for fp, url in reported.items():
        if fp in groups:
            groups[fp].reported = url
    return sorted((g for g in groups.values() if g.count), key=lambda g: g.last, reverse=True)


def _ago(sec: float) -> str:
    sec = max(0, int(sec))
    for unit, n in (("일", 86400), ("시간", 3600), ("분", 60)):
        if sec >= n:
            return t(f"{{n}}{unit}", n=sec // n)
    return t("{n}초", n=sec)


def doctor_lines(days: int = DAYS, limit: int = 5, now: float | None = None) -> list[str]:
    """stoner doctor 끝에 붙일 최근 사건 절. 없으면 빈 목록."""
    now = time.time() if now is None else now
    groups = summarize(days, now)
    if not groups:
        return []
    out = [t("[최근 사건 · {days}일]", days=days)]
    for g in groups[:limit]:
        tags = [t("{n}회", n=g.count), t("마지막 {ago} 전", ago=_ago(now - g.last))]
        if g.recurred:
            tags.append(t("재발"))
        if g.reported:
            tags.append(t("제보됨 {url}", url="#" + g.reported.rsplit("/", 1)[-1]))
        out.append(f"  ✗ {g.title}  ({' · '.join(tags)}) [{g.fp}]")
    if len(groups) > limit:
        out.append(f"  … +{len(groups) - limit}")
    out.append("  " + t("자세히: stoner bug --list · 제보: stoner bug --incident <지문> · 해결 표시: stoner bug --clear <지문>"))
    return out


def _when(ts: float) -> str:
    return time.strftime("%m-%d %H:%M", time.localtime(ts))


def list_text(days: int = DAYS, verbose: bool = False, now: float | None = None) -> str:
    now = time.time() if now is None else now
    groups = summarize(days, now)
    if not groups:
        return t("최근 {days}일 사건 없음", days=days)
    out = []
    for g in groups:
        out.append(f"[{g.fp}] {g.title}")
        out.append("    " + t("처음 {first} · 마지막 {last} · {n}회", first=_when(g.first), last=_when(g.last), n=g.count)
                   + (f" · {t('재발')}" if g.recurred else "")
                   + (f" · {t('제보됨 {url}', url=g.reported)}" if g.reported else ""))
        if verbose and g.trace:
            out.extend("    " + line for line in scrub(g.trace).rstrip().splitlines()[-12:])
        if verbose and g.kind == "slow":
            if detail := g.latest.get("msg"):
                out.append(f"    {t('단계별 시간 (ms)')} · {scrub(detail)}")
            if isinstance(timings := g.latest.get("timings_ms"), dict):
                detail = " ".join(f"{k}={v}" for k, v in timings.items() if re.fullmatch(r"[a-z_]+", k)
                                  and type(v) is int)
                if detail:
                    out.append(f"    {t('세부 시간 (ms, 일부 중첩)')} · {detail}")
    return "\n".join(out)
