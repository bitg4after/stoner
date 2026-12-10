"""M3 범위 반복 승인: 사람이 승인 전용 대화에서 정확한 대상·횟수·기한을 승인하면 그 범위 안의 push 를 확인창 없이 허용
(docs/design/m3.md, 테스트 tests/test_scoped_approval.py).

지키는 것
- 범위(scope)와 예약(reservation)은 listen 프로세스 메모리에만 있음 (결정 1). DB 의 approval 행(source_kind 'scope')은
  표시·감사용 거울이고 권한 근거가 아님: 작업 세션이 DB 를 쓸 수 있어서. listen 이 다시 뜨면 모든 범위·예약이 사라지고
  거울 행은 revoked(쓰다 만 예약이 있으면 execution-unknown)로 닫힘. 다시 쓰려면 사람이 다시 승인해야 함.
- 범위를 만드는 길은 하나: 에이전트가 `stoner scope request` 로 요청 → listen 이 승인 전용 대화에 카드(oprequest kind
  'scope') → 허용 사용자가 그 대화에서 코드 입력 → listen 이 실행 직전 대상을 다시 계산해 같을 때만 issue. CLI·MCP·소켓에는
  발급 길이 없음 (소켓은 reserve·available·settle 만).
- 대상은 정확히 일치해야 함: 세션, 저장소 identity(같은 자리에 다시 만든 저장소는 다름), remote 이름과 실제 push URL,
  전체 브랜치 ref, 동작(push-lease 하나), 그 세션의 할 일 배정(epoch: 재배정되면 일치하지 않음). 와일드카드·정규식·자유 명령 없음.
- 횟수는 원자적으로 예약 (used < uses, 기한 전, 거두지 않음). 같은 동작(operation_id)을 다시 물으면 횟수를 쓰지 않고
  'replayed'(또는 이미 정해진 결과) 영수증 → 허용하지 않음 (재전송·재시도는 평소 확인: 한 번 승인 = 한 번 실행).
  결과는 PostToolUse(done)·PostToolUseFailure(failed) 훅이 소켓 settle 로 알림. 실패한 push 도 횟수는 돌려주지 않음.
  결과가 불확실하면 그 횟수는 돌려주지 않고 unreconciled 에 남김.
- guard 는 push 후보마다 listen 에 물음 (scope_matching: compare(기본) = 확인창 그대로 두고 '허용됐을 것'만 셈,
  on = 예약된 것만 허용, off = 끔). listen 이 없거나 답이 이 동작에 묶이지 않으면 허용하지 않음.
  보호 중 세션·dispatcher 는 범위가 있어도 허용하지 않음 (guard.check 가 먼저 판정).
- 올릴 커밋은 명령에 적은 전체 sha (`<sha>:<ref>`) 만: HEAD·브랜치 이름은 판정과 실행 사이에 움직일 수 있어서 (TOCTOU).
  operation_id 가 그 sha 를 담으므로 승인된 예약은 정확히 그 커밋 하나에만 쓰임.
- request_of 가 확정할 수 없는 모양은 모두 None: lease 값 없는 push, sha 가 아닌 src, 훅 환경의 GIT_* 변수,
  --force, +refspec, refspec 여럿, 와일드카드,
  --all·--mirror·--tags·--delete, URL 로 적은 remote, 이어 붙인 명령, git 전역 옵션(-c·-C), 환경 변수 접두사,
  --receive-pack·--exec, 그리고 push 가 다른 프로그램을 실행하게 하는 설정(remote.<이름>.receivepack·vcs,
  core.sshCommand, '!' 나 경로로 된 credential helper(gh auth setup-git 모양만 예외), '<transport>::' URL,
  pre-push·reference-transaction 훅(파일·hook.<이름>.command 설정)).
  pushurl·pushInsteadOf 는 실제 push URL 로 따라가므로 범위의 URL 과 달라져 일치하지 않음.

남은 한계 (구현 PR 본문에도 적음)
- 같은 계정 프로세스는 소켓으로 이미 승인된 동작의 예약을 대신 쓰거나, listen 이 없을 때 소켓 자리에 가짜 서버를 띄워
  '예약됨' 을 답할 수 있음 (설계가 받아들인 한계: 같은 계정 프로세스는 이미 사용자 권한으로 push 할 수 있음. 범위를 만들거나
  늘리거나 다른 동작으로 옮기는 길은 listen 메모리에만 있음).
- ssh 설정(~/.ssh/config 의 ProxyCommand 등)과 git 전역·시스템 설정의 url.insteadOf 밖 동작은 판정이 보지 않음: 범위는
  remote URL 문자열에 묶이고, 그 URL 이 실제로 어디로 연결되는지는 사용자 계정 설정을 믿음.
- 결과 알림(settle)이 오지 않으면(훅 실패·listen 재시작) 예약은 reserved 로 남고 listen 이 다시 뜰 때 거울에
  execution-unknown 으로 닫힘."""
import hashlib
import json
import os
import re
import secrets
import shlex
import socket
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from stoner import i18n

_EN = {
    "{op} `{ref}` → {remote} ({url}) · 남은 {left}/{uses}회 · {at} 까지":
        "{op} `{ref}` → {remote} ({url}) · {left} of {uses} uses left · until {at}",
    "범위 승인 #{id} 안의 push (stoner)": "push within scoped approval #{id} (stoner)",
    "scope_matching: compare(기본: 확인창 그대로, 허용됐을 것만 셈) | on(범위 안 push 허용, 터미널 승인 필요) | off":
        "scope_matching: compare (default: keep the prompt, count would-be allows) | on (allow pushes within a scope, "
        "needs terminal approval) | off",
}
t = i18n.translator(_EN)

OPERATIONS = ("push-lease",)
MAX_USES = 10
MAX_DAYS = 14
SETTING = "scope_matching"
MODES = ("compare", "on", "off")
SETTINGS = {SETTING: ("compare", "scope_matching: compare(기본: 확인창 그대로, 허용됐을 것만 셈) | on(범위 안 push 허용, "
                                  "터미널 승인 필요) | off")}
LOG = "scope-allow.log"
SOCKET = "scope.sock"
_TIMEOUT = 2.0
_GIT_TIMEOUT = 5.0

_REF = re.compile(r"refs/heads/[A-Za-z0-9._/-]+")
_REMOTE = re.compile(r"[A-Za-z0-9._-]+")
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_SHELL = re.compile(r"[;&|<>`$()\n\r\\{}*?\[\]!#~]")
_CANDIDATE = re.compile(r"\bgit\b.*\bpush\b", re.S)
# push 대상·실행 프로그램에 영향이 없는 GIT_* (그 밖의 GIT_* 가 훅 환경에 있으면 request_of 가 확정하지 않음)
_HARMLESS_GIT_ENV = frozenset({"GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "GIT_PAGER", "GIT_TERMINAL_PROMPT",
                               "GIT_OPTIONAL_LOCKS", "GIT_MERGE_AUTOEDIT"})


@dataclass(frozen=True)
class Target:
    """범위가 묶는 것. repo 는 저장소 identity (경로가 아님), url 은 git 이 실제로 push 할 URL, epoch 는 그 세션의 열린 할 일 배정."""
    session: str
    repo: str
    remote: str
    url: str
    ref: str
    operation: str
    epoch: str | None = None


@dataclass(frozen=True)
class Request:
    """한 번의 사용: 대상 + 원격의 예상 옛 값(lease) + 올릴 새 값."""
    target: Target
    old: str
    new: str


@dataclass(frozen=True)
class Receipt:
    scope_id: str
    operation_id: str
    state: str  # reserved | done | failed | unknown


@dataclass
class _Scope:
    id: str
    target: Target
    uses: int
    until: float
    by: str
    used: int = 0
    revoked_at: float | None = None
    ops: list = field(default_factory=list)


_lock = threading.Lock()
_scopes: dict[str, _Scope] = {}
_receipts: dict[str, Receipt] = {}
_stats = {"avoided": 0, "would_avoid": 0, "refused": 0}


def clear() -> None:
    """메모리를 비움 (새로 뜬 listen 과 같음). 거울은 건드리지 않음 — listen 시작은 restart."""
    with _lock:
        _scopes.clear()
        _receipts.clear()
        for k in _stats:
            _stats[k] = 0


# ---------- 대상·동작 ----------

def _valid_target(target: Target) -> None:
    if not isinstance(target, Target):
        raise ValueError("not a scope target")
    if target.operation not in OPERATIONS:
        raise ValueError("unsupported operation")
    for name in ("session", "repo", "url"):
        if not isinstance(getattr(target, name), str) or not getattr(target, name).strip():
            raise ValueError(f"empty {name}")
    if not isinstance(target.remote, str) or not _REMOTE.fullmatch(target.remote):
        raise ValueError("remote must be one remote name")
    ref = target.ref
    if (not isinstance(ref, str) or not _REF.fullmatch(ref) or ".." in ref or "//" in ref or ref.endswith(("/", ".", ".lock"))
            or "/." in ref):
        raise ValueError("ref must be one full branch ref (refs/heads/<name>)")


def operation_id(request: Request) -> str:
    """listen 이 정하는 동작 ID: 정규화한 모든 칸(세션·저장소·remote·URL·ref·배정·옛 값·새 값·동작)에서."""
    tg = request.target
    parts = (tg.session, tg.repo, tg.remote, tg.url, tg.ref, tg.epoch or "", request.old, request.new, tg.operation)
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:32]


def _redact_url(url: str) -> str:
    return re.sub(r"(?<=://)[^/@\s]*@", "", url)


# ---------- 발급·예약 (listen 메모리) ----------

def issue(conn, target: Target, *, uses: int, until: float, by: str, now: float) -> str:
    """사람이 승인 전용 대화에서 승인한 범위 하나 → 범위 ID. listen 의 승인 처리(oprequest kind 'scope')만 부름."""
    _valid_target(target)
    if isinstance(uses, bool) or not isinstance(uses, int) or not 1 <= uses <= MAX_USES:
        raise ValueError(f"uses must be 1..{MAX_USES}")
    if not until > now or until > now + MAX_DAYS * 86400:
        raise ValueError(f"deadline must be in the next {MAX_DAYS} days")
    with _lock:
        while True:
            sid = secrets.token_hex(4)
            if sid not in _scopes:
                break
        _scopes[sid] = _Scope(sid, target, uses, float(until), by)
    _mirror(conn, sid, "issued", "approved", now, target=target, until=until, by=by)
    return sid


def _match(request: Request, now: float) -> _Scope | None:
    return next((s for s in _scopes.values() if s.target == request.target and s.revoked_at is None and now < s.until
                 and s.used < s.uses), None)


def _live(s: _Scope | None, now: float) -> bool:
    return s is not None and s.revoked_at is None and now < s.until


def reserve(request: Request, now: float) -> Receipt | None:
    """정확히 일치하는 살아 있는 범위에서 한 번을 예약. 같은 동작을 다시 물으면 횟수를 쓰지 않고 이미 쓴 영수증의 상태
    (아직 결과가 없으면 'replayed', 있으면 done·failed·unknown) — decide 는 'reserved' 만 허용하므로 재전송은 평소 확인."""
    if not isinstance(request, Request) or not isinstance(request.target, Target):
        return None
    op = operation_id(request)
    with _lock:
        seen = _receipts.get(op)
        if seen is not None:
            _stats["refused"] += 1
            if not _live(_scopes.get(seen.scope_id), now):
                return None
            return Receipt(seen.scope_id, op, "replayed" if seen.state == "reserved" else seen.state)
        hit = _match(request, now)
        if hit is None:
            _stats["refused"] += 1
            return None
        hit.used += 1
        hit.ops.append(op)
        receipt = _receipts[op] = Receipt(hit.id, op, "reserved")
        _stats["avoided"] += 1
    _mirror(None, hit.id, f"use:{op}", "approved", now, keep_state=True)
    return receipt


def available(request: Request, now: float) -> bool:
    """비교 모드: 예약하지 않고 '허용됐을 것' 인지만. 피했을 확인창과 범위 밖 거부를 따로 셈."""
    if not isinstance(request, Request) or not isinstance(request.target, Target):
        return False
    with _lock:
        ok = operation_id(request) not in _receipts and _match(request, now) is not None
        _stats["would_avoid" if ok else "refused"] += 1
    return ok


def settle(operation: str, outcome: str) -> bool:
    """예약한 동작의 결과: done | failed | unknown. unknown 은 횟수를 돌려주지 않고 대조 대기로 남김."""
    if outcome not in ("done", "failed", "unknown"):
        raise ValueError("outcome must be done, failed or unknown")
    with _lock:
        seen = _receipts.get(operation)
        if seen is None or seen.state != "reserved":  # 결과는 한 번만 (이미 정해진 결과를 바꾸지 않음)
            return False
        _receipts[operation] = Receipt(seen.scope_id, operation, outcome)
    _mirror(None, seen.scope_id, f"{outcome}:{operation}", "execution-unknown" if outcome == "unknown" else "approved",
            time.time(), keep_state=True)
    return True


def unreconciled() -> list[str]:
    with _lock:
        return [op for op, r in _receipts.items() if r.state == "unknown"]


def revoke(scope_id: str, now: float, conn=None) -> bool:
    """범위를 거둠 (새 예약보다 먼저 적용). conn: 부른 쪽이 이미 연 DB (거울 쓰기에 씀)."""
    with _lock:
        s = _scopes.get(scope_id)
        if s is None or s.revoked_at is not None:
            return False
        s.revoked_at = now
    _mirror(conn, scope_id, "revoked", "revoked", now)
    return True


def revoke_all(now: float, conn=None) -> int:
    """살아 있는 범위를 모두 거둠 (/run off)."""
    with _lock:
        ids = [s.id for s in _scopes.values() if s.revoked_at is None]
    return sum(revoke(sid, now, conn) for sid in ids)


def remaining(scope_id: str) -> int:
    with _lock:
        s = _scopes.get(scope_id)
        return max(0, s.uses - s.used) if s else 0


def stats() -> dict:
    with _lock:
        return dict(_stats)


def describe_target(target: Target, uses: int, left: int, until: float) -> str:
    return t("{op} `{ref}` → {remote} ({url}) · 남은 {left}/{uses}회 · {at} 까지", op=target.operation, ref=target.ref,
             remote=target.remote, url=_redact_url(target.url), left=left, uses=uses,
             at=time.strftime("%m-%d %H:%M", time.localtime(until)))


def describe(scope_id: str) -> str:
    """사람이 읽는 범위 (승인 카드·목록). URL 의 사용자 정보(토큰)는 가림."""
    with _lock:
        s = _scopes.get(scope_id)
        if s is None:
            return ""
        return describe_target(s.target, s.uses, max(0, s.uses - s.used), s.until)


def lines(now: float) -> list[str]:
    """살아 있는 범위 목록 (listen 의 /run list 등)."""
    with _lock:
        live = [s for s in _scopes.values() if _live(s, now)]
    return [f"🔁 #{s.id} " + describe(s.id) for s in live]


# ---------- 거울 (M2 승인 원장, 표시·감사용) ----------

def _mirror(conn, scope_id: str, event: str, state: str, now: float, *, keep_state: bool = False, target=None,
            until=None, by=None) -> None:
    """approval 원장에 한 줄. 실패해도 범위 동작은 막지 않음. conn 이 없으면 따로 열고 닫음."""
    from stoner import approval, store
    own = conn is None
    try:
        if own:
            conn = store.connect()
        with conn:
            def write() -> int:
                ev = {"source_kind": approval.SCOPE, "source_id": scope_id, "event_id": event, "state": state, "at": now}
                if target is not None:
                    key = approval.scope_key(conn)
                    ev.update(subject=f"{target.operation} {target.remote} {target.ref}",
                              scope=approval.scope_digest(key, target.session, target.repo, target.remote, target.url,
                                                          target.ref, target.operation, target.epoch or ""),
                              requested_by=target.session, created_at=now, expires_at=until, decided_at=now,
                              actor_ref=by)
                return int(approval.record(conn, ev, keep_state=keep_state))
            approval._guarded(conn, "scope_mirror", write)
    except Exception:  # noqa: BLE001 — 표시용 거울: 실패해도 범위 판정은 그대로
        pass
    finally:
        if own and conn is not None:
            conn.close()


def _close_rows(conn, where: str, args, now: float, decide) -> int:
    from stoner import approval
    rows = conn.execute(f"SELECT id, source_id FROM approval WHERE source_kind = ? AND state = 'approved' {where}",
                        (approval.SCOPE, *args)).fetchall()
    n = 0
    for approval_id, source_id in rows:
        state = decide(conn, approval_id)
        n += approval.record(conn, {"source_kind": approval.SCOPE, "source_id": source_id, "state": state,
                                    "event_id": f"{state}@{now}", "at": now})
    return n


def _open_use(conn, approval_id: int) -> str:
    events = [e for (e,) in conn.execute("SELECT source_event_id FROM approval_transition WHERE approval_id = ?",
                                         (approval_id,))]
    used = {e[4:] for e in events if e.startswith("use:")}
    settled = {e.split(":", 1)[1] for e in events if e.split(":", 1)[0] in ("done", "failed", "unknown")}
    return "execution-unknown" if used - settled else "revoked"


def restart(conn, now: float) -> int:
    """listen 시작: 메모리의 범위·예약을 모두 버리고, 열린 거울 행을 닫음 (쓰다 만 예약이 있으면 execution-unknown)."""
    clear()
    try:
        with conn:
            return _close_rows(conn, "", (), now, _open_use)
    except Exception:  # noqa: BLE001 — 거울 정리 실패는 listen 시작을 막지 않음 (메모리는 이미 비움)
        return 0


def sweep(conn, now: float) -> int:
    """listen 관리 회차: 기한이 지난 범위의 거울 행을 expired 로."""
    try:
        with conn:
            return _close_rows(conn, "AND expires_at IS NOT NULL AND expires_at <= ?", (now,), now,
                               lambda *_: "expired")
    except Exception:  # noqa: BLE001
        return 0


# ---------- 실제 명령에서 대상 뽑기 ----------

def candidate(command) -> bool:
    """guard·native prefilter 가 listen 에 물을 push 후보 (넓게: 판정은 request_of)."""
    return isinstance(command, str) and bool(_CANDIDATE.search(command))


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
    return r.stdout if r.returncode == 0 else None


def _config(cwd: str) -> list[tuple[str, str]] | None:
    out = _git(cwd, "config", "--list", "-z")
    if out is None:
        return None
    pairs = []
    for entry in out.split("\0"):
        if entry:
            key, _, value = entry.partition("\n")
            pairs.append((key.lower(), value))
    return pairs


# `gh auth setup-git` 이 쓰는 credential helper 모양 그대로만 (경로는 패키지 관리자 자리). gh 는 merge·release 판정이
# 이미 그 실행 파일을 믿으므로 이 helper 를 받아도 믿는 프로그램이 늘지 않음. 인자가 다르거나 다른 경로면 그대로 거절.
_GH_HELPER = re.compile(r"!\s*(?:gh|/opt/homebrew/bin/gh|/usr/local/bin/gh|/usr/bin/gh)\s+auth\s+git-credential\s*")


def _runs_program(config: list[tuple[str, str]], remote: str) -> bool:
    """push 가 설정 때문에 다른 프로그램을 실행하는지 (그 프로그램은 같은 계정이 바꿀 수 있음)."""
    prefix = f"remote.{remote.lower()}."
    for key, value in config:
        if key in (prefix + "receivepack", prefix + "vcs", "core.sshcommand"):
            return True
        if key.startswith("hook.") and key.endswith(".command"):
            return True  # 설정으로 등록한 훅 (git 2.46+) — pre-push 등이 파일 없이도 돎
        if (key.startswith("credential.") and key.endswith("helper") and value.strip().startswith(("!", "/", "~", "."))
                and not _GH_HELPER.fullmatch(value.strip())):
            return True
    return False


def _hooks(cwd: str) -> bool:
    out = _git(cwd, "rev-parse", "--git-path", "hooks")
    if out is None:
        return True
    hooks = Path(cwd, out.strip())
    return any((hooks / name).exists() for name in ("pre-push", "reference-transaction"))


def unsafe_git_env() -> bool:
    """훅 프로세스에 GIT_DIR·GIT_SSH_COMMAND·GIT_CONFIG_* 등이 있으면 그 값이 명령의 git 에도 갔을 수 있음: 판정이 본
    것과 실제 push 가 다를 수 있어서 확정하지 않음 (판정 쪽 git 은 _git_env 로 지움). 편집기·페이저·작성자 정보만 둠
    (Claude Code 는 GIT_EDITOR 를 늘 넣음)."""
    return any(k.startswith("GIT_") and k not in _HARMLESS_GIT_ENV and not k.startswith(("GIT_AUTHOR_", "GIT_COMMITTER_"))
               for k in os.environ)


def push_url(cwd: str, remote: str) -> str | None:
    """git 이 이 remote 로 실제 push 할 URL 하나. pushurl 이 여럿(모두에 push)·'<transport>::'·'-' 로 시작하면 None."""
    out = _git(cwd, "remote", "get-url", "--push", "--all", remote)
    urls = [u.strip() for u in (out or "").splitlines() if u.strip()]
    if len(urls) != 1 or "::" in urls[0] or urls[0].startswith("-"):
        return None
    return urls[0]


def _identity(cwd: str) -> str | None:
    common = _git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    roots = _git(cwd, "rev-list", "--max-parents=0", "HEAD")
    if not common or roots is None:
        return None
    try:
        path = Path(common.strip()).resolve(strict=True)
        st = path.stat()
    except (OSError, RuntimeError):
        return None
    born = getattr(st, "st_birthtime", "")
    raw = "\0".join([str(path), str(st.st_dev), str(st.st_ino), str(born), " ".join(sorted(roots.split()))])
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _epoch(conn, session: str) -> str | None:
    rows = conn.execute("SELECT task_id, epoch FROM assignment WHERE session_id = ? AND ended_at IS NULL "
                        "ORDER BY task_id", (session,)).fetchall()
    return ",".join(f"{task}:{epoch}" for task, epoch in rows) or None


def _parse(command: str) -> tuple[str, str, str, str] | None:
    """(remote, src, ref, old) — 받아들이는 모양은 하나:
    git push [-q] --force-with-lease=<ref>:<sha> <remote> <sha>:<ref>
    src 도 전체 sha 만 (HEAD·브랜치 이름은 판정과 실행 사이에 움직일 수 있어서: 승인한 커밋이 곧 올라가는 커밋)."""
    if _SHELL.search(command):
        return None
    try:
        argv = shlex.split(command)
    except ValueError:
        return None
    if argv[:2] != ["git", "push"]:
        return None
    lease, positional = None, []
    for arg in argv[2:]:
        if arg in ("-q", "--quiet"):
            continue
        if arg.startswith("--force-with-lease="):
            if lease is not None:
                return None
            lease = arg.split("=", 1)[1]
            continue
        if arg.startswith("-") or arg.startswith("+"):
            return None
        positional.append(arg)
    if lease is None or len(positional) != 2:
        return None
    remote, refspec = positional
    lease_ref, _, old = lease.rpartition(":")
    src, sep, dst = refspec.partition(":")
    if (not sep or not _SHA.fullmatch(src) or ":" in dst or not _REMOTE.fullmatch(remote) or not _SHA.fullmatch(old)
            or lease_ref != dst or not _REF.fullmatch(dst)):
        return None
    return remote, src, dst, old


def request_of(session: str, cwd: str, command: str, *, conn=None) -> Request | None:
    """실제 명령·저장소에서 이 사용의 대상. 확정할 수 없으면 None (그 push 는 평소 확인)."""
    if not isinstance(command, str) or not isinstance(session, str) or not session or not isinstance(cwd, str):
        return None
    if unsafe_git_env():
        return None
    parsed = _parse(command.strip())
    if parsed is None:
        return None
    remote, src, ref, old = parsed
    config = _config(cwd)
    if config is None or _runs_program(config, remote) or _hooks(cwd):
        return None
    url = push_url(cwd, remote)
    if url is None:
        return None
    new = _git(cwd, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{src}^{{commit}}")
    repo = _identity(cwd)
    if not new or new.strip() != src or not repo:  # 커밋 객체 그 자체만 (태그 객체 sha 등은 다른 값으로 풀림)
        return None
    from stoner import store
    own = conn is None
    try:
        if own:
            conn = store.connect()
        epoch = _epoch(conn, session)
    except Exception:  # noqa: BLE001 — 배정을 못 읽으면 대상을 확정할 수 없음
        return None
    finally:
        if own and conn is not None:
            conn.close()
    target = Target(session=session, repo=repo, remote=remote, url=url, ref=ref, operation=OPERATIONS[0],
                    epoch=epoch)
    return Request(target=target, old=old, new=new.strip())


# ---------- 판정 설정 ----------

def mode(conn) -> str:
    """compare(기본) | on(터미널에서 승인한 값일 때만) | off."""
    from stoner import store
    value = store.get_setting(conn, SETTING, "compare").strip().lower()
    if value == "off":
        return "off"
    if value == "on":
        return "on" if store.command_approved(conn, SETTING, store.get_setting(conn, SETTING, "")) else "compare"
    return "compare"


# ---------- 훅 ↔ listen 전송 (Unix 소켓) ----------

def socket_path() -> Path:
    from stoner import store
    return store.db_path().parent / SOCKET


def _to_dict(request: Request) -> dict:
    tg = request.target
    return {"target": {k: getattr(tg, k) for k in ("session", "repo", "remote", "url", "ref", "operation", "epoch")},
            "old": request.old, "new": request.new}


def _from_dict(data) -> Request | None:
    try:
        tg = data["target"]
        fields = {k: tg[k] for k in ("session", "repo", "remote", "url", "ref", "operation")}
        if not all(isinstance(v, str) for v in fields.values()) or not (tg.get("epoch") is None or isinstance(tg["epoch"], str)):
            return None
        if not isinstance(data["old"], str) or not isinstance(data["new"], str):
            return None
        return Request(Target(**fields, epoch=tg.get("epoch")), data["old"], data["new"])
    except (KeyError, TypeError):
        return None


def _call(op: str, request: Request, **extra) -> dict:
    path = str(socket_path())
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(_TIMEOUT)
        s.connect(path)
        s.sendall(json.dumps({"v": 1, "op": op, "request": _to_dict(request), **extra}).encode() + b"\n")
        buf = b""
        while not buf.endswith(b"\n") and len(buf) < 65536:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf.decode())


def ask_listen(request: Request) -> Receipt | None:
    """listen 에 한 번 예약을 청함. listen 이 없거나 답이 이상하면 None."""
    reply = _call("reserve", request)
    r = reply.get("receipt") if isinstance(reply, dict) else None
    if not isinstance(r, dict):
        return None
    return Receipt(str(r.get("scope_id") or ""), str(r.get("operation_id") or ""), str(r.get("state") or ""))


def ask_listen_compare(request: Request) -> bool:
    reply = _call("available", request)
    return isinstance(reply, dict) and reply.get("available") is True


def tell_listen_settle(request: Request, outcome: str) -> bool:
    """push 가 끝났다고 listen 에 알림. listen 이 동작 ID 를 다시 계산하므로 결과는 그 예약에만 붙음 (횟수는 돌려주지 않음)."""
    reply = _call("settle", request, outcome=outcome)
    return isinstance(reply, dict) and reply.get("settled") is True


def on_tool_result(payload: dict) -> None:
    """hook 의 PostToolUse(→ done)·PostToolUseFailure(→ failed): 범위 모드가 on 이고 push 후보일 때만 결과를 알림.
    실패해도 조용히 넘어감 — 예약은 reserved 로 남고 같은 동작 재전송은 어차피 평소 확인, listen 이 다시 뜨면 unknown 으로 닫힘."""
    event = payload.get("hook_event_name")
    tool_input = payload.get("tool_input")
    if event not in ("PostToolUse", "PostToolUseFailure") or payload.get("tool_name") != "Bash" \
            or not isinstance(tool_input, dict) or not candidate(tool_input.get("command")):
        return
    session, cwd = payload.get("session_id"), payload.get("cwd")
    from stoner import store
    try:
        conn = store.connect()
        try:
            if mode(conn) != "on":
                return
            request = request_of(session, cwd, tool_input["command"], conn=conn)
        finally:
            conn.close()
        if request is not None:
            tell_listen_settle(request, "done" if event == "PostToolUse" else "failed")
    except Exception:  # noqa: BLE001 — 알림 실패는 허용에 영향 없음
        pass


_HANDLERS = threading.BoundedSemaphore(16)  # 같은 계정 프로세스가 연결을 쌓아 listen 스레드를 늘리지 못하게


def _handle(conn: socket.socket) -> None:
    try:
        _serve_one(conn)
    finally:
        _HANDLERS.release()


def _serve_one(conn: socket.socket) -> None:
    with conn:
        conn.settimeout(_TIMEOUT)
        buf = b""
        try:
            while not buf.endswith(b"\n") and len(buf) < 65536:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                buf += chunk
            msg = json.loads(buf.decode())
            req = _from_dict(msg.get("request")) if isinstance(msg, dict) else None
            now = time.time()
            if req is None:
                out = {"ok": False}
            elif msg.get("op") == "reserve":
                r = reserve(req, now)
                out = {"ok": True, "receipt": None if r is None else
                       {"scope_id": r.scope_id, "operation_id": r.operation_id, "state": r.state}}
            elif msg.get("op") == "available":
                out = {"ok": True, "available": available(req, now)}
            elif msg.get("op") == "settle" and msg.get("outcome") in ("done", "failed"):
                out = {"ok": True, "settled": settle(operation_id(req), msg["outcome"])}
            else:
                out = {"ok": False}
            conn.sendall(json.dumps(out).encode() + b"\n")
        except (OSError, ValueError):
            pass


def serve(stop: threading.Event, log=lambda *_: None) -> None:
    """listen 안 스레드: reserve·available·settle 만 받음 (발급·늘리기는 이 길로 못 함). 같은 계정만 (파일 권한 0600)."""
    path = socket_path()
    try:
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
        log(f"scope socket: {e}")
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
                conn.close()  # 너무 많음: 답하지 않음 → 훅은 허용하지 않음 (평소 확인)
                continue
            threading.Thread(target=_handle, args=(conn,), daemon=True).start()
    finally:
        srv.close()
        path.unlink(missing_ok=True)


# ---------- guard 연결 ----------

def _audit(session: str, receipt: Receipt, request: Request) -> bool:
    from stoner import store
    try:
        with open(store.db_path().parent / LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {session[:8]} scope#{receipt.scope_id} "
                    f"op={receipt.operation_id} {request.target.remote} {request.target.ref} "
                    f"{request.old[:12]}→{request.new[:12]}\n")
            f.flush()
    except OSError:
        return False
    return True


def decide(request: Request, how: str) -> str | None:
    """guard.check 가 부름: 허용 JSON 또는 None (평소 확인). 비교 모드는 늘 None."""
    import sys
    me = sys.modules[__name__]  # 테스트가 전송을 바꿔 끼울 수 있게 모듈 속성으로 부름
    if how == "compare":
        try:
            me.ask_listen_compare(request)
        except Exception:  # noqa: BLE001 — listen 이 없으면 셀 곳도 없음
            pass
        return None
    if how != "on":
        return None
    try:
        receipt = me.ask_listen(request)
    except Exception:  # noqa: BLE001 — listen 을 잃으면 허용하지 않음 (평소 확인)
        return None
    if (receipt is None or not getattr(receipt, "scope_id", None) or getattr(receipt, "state", None) != "reserved"
            or getattr(receipt, "operation_id", None) != operation_id(request)):
        return None
    if not _audit(request.target.session, receipt, request):
        return None
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                              "permissionDecisionReason": t("범위 승인 #{id} 안의 push (stoner)",
                                                                            id=receipt.scope_id)}},
                      ensure_ascii=False)
