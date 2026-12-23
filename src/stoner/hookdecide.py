"""Claude 권한 확인을 PreToolUse hook 이 직접 허용·거부로 돌려줌 (방향 1: PreToolUse long-poll, 사용자 결정 #2e26b705).

왜: Claude 대화형 화면은 PermissionRequest hook 의 결정(allow·deny)을 따르지 않음 (2.1.319·2.1.345 실측). 그래서 지금은
채널 버튼을 누르면 listen 이 탭에 키를 넣음. PreToolUse 의 permissionDecision=allow·deny 는 대화형에서도 따름 (실측).

무엇을
- stoner 가 띄운 Claude 작업 세션만 (환경 변수 ENV 가 붙고, spawned_work 에 기록된 세션). dispatcher·사용자 세션은 그대로.
- '확인 창이 뜰 것'으로 보는 호출만 (would_prompt): 권한 모드가 default·acceptEdits 이고, 설정 파일의 allow 규칙·Claude 의
  읽기 전용 명령 목록 밖. deny·ask 규칙에 맞으면 기다리지 않음 (ask 규칙은 hook allow 로도 못 넘김). 모르면 기다리지 않음.
  auto·plan·bypass 모드는 그대로 (auto 는 분류기 판단이라 예측 못 함 → 기존 키 입력).
- guard(PreToolUse 의 다른 stoner hook)가 판정을 내는 호출은 기다리지 않음: 같은 이벤트의 hook 결정은 deny > ask > allow
  순으로 합쳐져서 guard 의 ask 를 여기 allow 로 못 넘김. 보호 중인 세션도 기다리지 않음.
- 기다림: 질문을 remote_ask(mode=hook, queued)로 기록 → listen 이 채널에 버튼으로, 웹 '할 일'에도 보임. 최대 SETTING 초
  (기본 90) 동안 답을 기다려 allow·deny 를 돌려줌. 시간이 지나면 결정 없이 끝나 평소 확인 창 (그 뒤는 지금과 같은 키 입력 길).
- 결정 없이 끝나면(시간 초과·행이 닫힘·Esc 등으로 hook 이 끊김) 행을 timeout 으로 닫아 늦은 버튼이 '만료' 로 답함.
  SIGKILL 처럼 정리할 틈이 없을 때는 listen 이 마지막 get 시각(LIVE 초 안)으로 hook 이 아직 기다리는지 보고, 아니면 put 을
  'gone' 으로 거절 → 버튼은 '만료' (거짓 '✅ 허용함' 없음).
- 위험 작업(remote.classify)은 원격 승인 세션(approval_session, listen 메모리)이 켜져 있을 때만 기다림. 꺼져 있으면 채널에
  버튼이 붙지 않으므로(/run 코드 길) 기다리지 않고 평소 확인 창 → PermissionRequest 기록·runask 길.

답의 근거: DB 행이 아니라 listen 메모리 (store.approvals_trusted 와 같은 이유: 작업 세션이 DB 에 쓸 수 있음).
- 채널 버튼·웹·dispatcher 답은 remote._answer → put() 이 listen 소켓으로 보냄. listen 은 처음 받은 답만 둠.
- hook 은 get() 으로 묻고, 지금 listen 의 키로 서명된 답(nonce·token·답에 묶은 HMAC)만 믿음.
- 키는 listen 이 뜰 때마다 새로 만들어 데이터 폴더에 0600 (workapprove·guard_exception 과 같은 방식). 같은 계정 프로세스가
  키 파일을 읽어 답을 위조하는 것은 그 두 모듈과 같은 전제로 막지 못함. listen 이 없으면 기다리지 않음."""
import fnmatch
import hashlib
import hmac
import json
import os
import re
import secrets
import shlex
import socket
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from stoner import i18n, store

_EN = {
    "사용자가 원격으로 허용함 (stoner)": "Allowed remotely by the user (stoner)",
    "사용자가 원격으로 거부함 (stoner)": "Denied remotely by the user (stoner)",
    "stoner 가 띄운 Claude 작업 세션의 권한 확인을 hook 이 채널·웹 답을 기다려 직접 허용·거부하는 시간(초). "
    "지나면 평소 확인 창. 0 이면 끔 (기본 90)":
        "seconds the hook waits for a channel/web answer to allow or deny a permission prompt itself in Claude working "
        "sessions stoner started; after that the usual prompt shows. 0 turns it off (default 90)",
}
t = i18n.translator(_EN)

SETTING = "remote_hook_wait_sec"
DEFAULT_WAIT = 90.0
MAX_WAIT = 600.0
HOOK_TIMEOUT = 660           # 설치하는 hook timeout (초). 기다림은 이보다 MARGIN 짧게
MARGIN = 30.0
POLL = 1.0
ENV = "STONER_HOOK_DECIDE"   # stoner 가 띄운 Claude 작업 세션에만 붙음 (ingress.LaunchProfile.argv)
SOCKET = "hook-decide.sock"
KEY = "hook-decide.key"
MODE = "hook"                # remote_ask.mode
_TIMEOUT = 2.0
_KEEP = 3600.0
LIVE = 5.0                   # 이 시간 안에 get 이 없었으면 hook 이 더 기다리지 않는 것으로 봄 (POLL·소켓 지연 여유)
WAITING = ("queued", "posting", "forwarded", "sent")   # 아직 답을 기다리는 행 (posting: listen 이 채널에 올리는 중)
WAIT_MODES = ("default", "acceptEdits")
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
# Claude 가 묻지 않고 실행하는 읽기 전용 명령 (일부). 목록 밖이면 물을 것으로 봄 — 틀리면 원격으로 한 번 더 물을 뿐
READ_ONLY = ("cd", "ls", "cat", "head", "tail", "wc", "grep", "rg", "pwd", "echo", "printf", "which", "type", "true",
             "false", "date", "sort", "uniq", "diff", "file", "stat", "du", "df", "basename", "dirname", "realpath",
             "test", "[", "tree", "whoami", "id", "uname", "env", "printenv", "cut", "tr", "column", "nl", "less",
             "more", "jq", "sleep",
             "git status", "git diff", "git log", "git show", "git branch", "git rev-parse", "git blame", "git ls-files",
             "git remote", "git config --get", "git describe", "git tag --list", "git stash list", "git worktree list")
_SPLIT = re.compile(r"&&|\|\||[;|\n]")
_SUBST = re.compile(r"\$\(|`|<\(|>\(")
_REDIRECT = re.compile(r"(?<![0-9&])>(?!&)|>>")


def wait_seconds(conn) -> float:
    try:
        value = float(store.get_setting(conn, SETTING, str(int(DEFAULT_WAIT))))
    except ValueError:
        value = DEFAULT_WAIT
    return max(0.0, min(value, MAX_WAIT, HOOK_TIMEOUT - MARGIN))


# ---------- 확인 창이 뜰지 (Claude 설정의 permissions 규칙) ----------

def settings_files(cwd: str | None) -> list[Path]:
    """권한 규칙을 읽을 Claude 설정 파일: 관리·사용자·프로젝트(cwd 와 그 위 git 루트까지의 .claude)."""
    files = [Path("/Library/Application Support/ClaudeCode/managed-settings.json"),
             Path.home() / ".claude" / "settings.json", Path.home() / ".claude" / "settings.local.json"]
    if cwd:
        here = Path(cwd)
        for folder in (here, *here.parents):
            files += [folder / ".claude" / "settings.json", folder / ".claude" / "settings.local.json"]
            if (folder / ".git").exists() or folder == Path.home():
                break
    return files


def rules(cwd: str | None) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {"allow": [], "deny": [], "ask": []}
    for path in settings_files(cwd):
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        perms = data.get("permissions") if isinstance(data, dict) else None
        if not isinstance(perms, dict):
            continue
        for kind in found:
            found[kind] += [r for r in perms.get(kind) or [] if isinstance(r, str)]
    return found


def _parse(rule: str) -> tuple[str, str | None]:
    m = re.fullmatch(r"\s*([^()\s]+)\s*(?:\((.*)\))?\s*", rule, re.S)
    return (m.group(1), m.group(2)) if m else (rule.strip(), None)


def _bash_match(spec: str | None, command: str) -> bool:
    if spec is None or spec.strip() in ("", "*"):
        return True
    spec = spec.strip()
    if spec.endswith(":*"):
        prefix = spec[:-2]
        return command == prefix or command.startswith(prefix + " ")
    if "*" in spec:
        return fnmatch.fnmatchcase(command, spec)
    return command == spec


def matches(rule: str, tool: str, data: dict, command: str | None = None) -> bool:
    """규칙 하나가 이 호출에 맞는지. 모르는 모양은 맞는 것으로 봄 (allow 면 기다리지 않음, deny·ask 도 기다리지 않음)."""
    name, spec = _parse(rule)
    if tool.startswith("mcp__"):
        if name == tool:
            return True
        parts = name.split("__")  # mcp__서버 · mcp__서버__* 는 그 서버의 도구 전부
        return spec is None and parts[0] == "mcp" and (len(parts) == 2 or (len(parts) == 3 and parts[2] == "*")) \
            and tool.startswith(f"mcp__{parts[1]}__")
    if tool == "Bash":
        return name == "Bash" and _bash_match(spec, command if command is not None else str(data.get("command", "")))
    if tool in EDIT_TOOLS:
        return name in EDIT_TOOLS and (name == tool or name == "Edit")
    if tool == "WebFetch" and name == "WebFetch" and spec and spec.startswith("domain:"):
        host = urlparse(str(data.get("url", ""))).hostname or ""
        want = spec[len("domain:"):].strip()
        return host == want or fnmatch.fnmatchcase(host, want)
    return name == tool


def _segments(command: str) -> list[str] | None:
    """이어 붙인 명령을 나눔. 치환·리다이렉트가 있으면 None (Claude 가 물음)."""
    if _SUBST.search(command) or _REDIRECT.search(command):
        return None
    parts = [p.strip() for p in _SPLIT.split(command)]
    return [p for p in parts if p]


def _loose_segments(command: str) -> list[str]:
    """deny·ask 검사용: 치환(`$( )`·백틱·`<( )`)·괄호·리다이렉트 경계까지 나눈 조각 전부."""
    loose = re.sub(r"\$\(|<\(|>\(|[`()]|>>?|<", "\n", command)
    parts = [p.strip() for p in _SPLIT.split(loose)]
    return [p for p in parts if p]


def _read_only(segment: str) -> bool:
    try:
        words = shlex.split(segment)
    except ValueError:
        return False
    if words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0]):
        return False  # 환경 변수 접두사는 Claude 도 물음
    return bool(words) and any(words[:len(a.split())] == a.split() for a in READ_ONLY)


def would_prompt(payload: dict, found: dict[str, list[str]] | None = None) -> bool:
    """이 호출에 Claude 확인 창이 뜰 것으로 보는지. 확실하지 않으면 False (기다리지 않음)."""
    mode = payload.get("permission_mode") or "default"
    if mode not in WAIT_MODES:
        return False
    tool = str(payload.get("tool_name") or "")
    data = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
    if not (tool == "Bash" or tool in EDIT_TOOLS or tool == "WebFetch" or tool.startswith("mcp__")):
        return False
    found = rules(cwd) if found is None else found
    if any(matches(r, tool, data) for r in found["deny"] + found["ask"]):
        return False
    if any(matches(r, tool, data) for r in found["allow"]):
        return False
    if tool == "Bash":
        command = str(data.get("command", "")).strip()
        if not command:
            return False
        # deny·ask 는 치환·리다이렉트 안쪽 조각까지 먼저 봄: 맞으면 기다리지 않음 (hook allow 로 deny 규칙을 넘기지 않게)
        if any(any(matches(r, tool, data, p) for r in found["deny"] + found["ask"]) for p in _loose_segments(command)):
            return False
        parts = _segments(command)
        if parts is None:
            return True
        return not all(_read_only(p) or any(matches(r, tool, data, p) for r in found["allow"]) for p in parts)
    if tool in EDIT_TOOLS:
        if mode != "acceptEdits":
            return True
        raw = data.get("file_path") or data.get("notebook_path")
        if not isinstance(raw, str) or not raw or not cwd:
            return False
        p = os.path.realpath(os.path.join(cwd, os.path.expanduser(raw)))
        root = os.path.realpath(cwd)
        return not (p == root or p.startswith(root.rstrip("/") + "/"))
    return True


# ---------- listen 메모리 · 소켓 ----------

_lock = threading.Lock()
_answers: dict[str, tuple[str, float]] = {}
_polled: dict[str, float] = {}   # token → hook 이 마지막으로 get 한 시각


def socket_path() -> Path:
    return store.db_path().parent / SOCKET


def key_path() -> Path:
    return store.data_dir() / KEY


def _body(op: str, nonce: str, token: str, answer: str) -> bytes:
    return json.dumps([f"hook-decide/v1/{op}", nonce, token, answer]).encode()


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


def available() -> bool:
    return _read_key() is not None and socket_path().exists()


def _valid(token, answer=None) -> bool:
    return isinstance(token, str) and bool(re.fullmatch(r"[0-9a-f]{16}", token)) \
        and (answer is None or answer in ("y", "n"))


def answer(msg, key: bytes, now: float) -> dict:
    """listen 쪽: 요청 하나에 대한 답 (테스트가 소켓 없이 부름)."""
    if not isinstance(msg, dict) or not isinstance(msg.get("nonce"), str) or not _valid(msg.get("token")):
        return {"ok": False}
    op, token, nonce = msg.get("op"), msg["token"], msg["nonce"]
    with _lock:
        for old in [k for k, (_, at) in _answers.items() if now - at > _KEEP]:
            del _answers[old]
        for old in [k for k, at in _polled.items() if now - at > _KEEP]:
            del _polled[old]
        if op == "put":
            got = msg.get("answer")
            if not _valid(token, got) or not isinstance(msg.get("mac"), str) \
                    or not hmac.compare_digest(_mac(key, _body("put", nonce, token, got)).encode(), msg["mac"].encode()):
                return {"ok": False}
            if token not in _answers and now - _polled.get(token, -LIVE - 1) > LIVE:
                return {"ok": False, "gone": True}  # hook 이 더 기다리지 않음 (끊김·시간 초과) → 답을 두지 않음
            first = _answers.setdefault(token, (got, now))[0]
            return {"ok": first == got}
        if op == "get":
            _polled[token] = now
            got = _answers.get(token, ("", 0.0))[0]
            return {"ok": True, "answer": got, "mac": _mac(key, _body("get", nonce, token, got))}
        if op == "waive":  # 원격 승인 세션이 켜져 있는지 (위험 작업도 버튼이 붙는지)
            from stoner import approval_session
            on = "1" if approval_session.any_active(now) else "0"
            return {"ok": True, "answer": on, "mac": _mac(key, _body("waive", nonce, token, on))}
    return {"ok": False}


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


def put(token: str, choice: str) -> str:
    """채널·웹·dispatcher 답을 listen 에 넘김. 'ok' (listen 이 받음) · 'gone' (hook 이 더 기다리지 않음) · 'fail'."""
    key = _read_key()
    if key is None or not _valid(token, choice):
        return "fail"
    nonce = secrets.token_hex(16)
    try:
        reply = _call({"op": "put", "token": token, "answer": choice, "nonce": nonce,
                       "mac": _mac(key, _body("put", nonce, token, choice))})
    except (OSError, ValueError):
        return "fail"
    if not isinstance(reply, dict):
        return "fail"
    return "ok" if reply.get("ok") is True else "gone" if reply.get("gone") is True else "fail"


def get(token: str) -> str | None:
    """hook 쪽: listen 에 답을 물음. 지금 listen 의 키로 서명된 'y'·'n' 만, 아니면 None."""
    key = _read_key()
    if key is None:
        return None
    nonce = secrets.token_hex(16)
    try:
        reply = _call({"op": "get", "token": token, "nonce": nonce})
    except (OSError, ValueError):
        return None
    if not isinstance(reply, dict) or not isinstance(reply.get("answer"), str) or not isinstance(reply.get("mac"), str):
        return None
    got = reply["answer"]
    if not hmac.compare_digest(_mac(key, _body("get", nonce, token, got)).encode(), reply["mac"].encode()):
        return None
    return got if got in ("y", "n") else None


def waivable() -> bool:
    """listen 에 원격 승인 세션이 켜져 있는지 물음 (서명 확인). 모르면 False → 위험 작업은 기다리지 않음."""
    key = _read_key()
    if key is None:
        return False
    nonce, token = secrets.token_hex(16), secrets.token_hex(8)
    try:
        reply = _call({"op": "waive", "token": token, "nonce": nonce})
    except (OSError, ValueError):
        return False
    if not isinstance(reply, dict) or reply.get("answer") not in ("0", "1") or not isinstance(reply.get("mac"), str):
        return False
    return hmac.compare_digest(_mac(key, _body("waive", nonce, token, reply["answer"])).encode(),
                               reply["mac"].encode()) and reply["answer"] == "1"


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
    """listen 안 스레드. 뜰 때마다 새 키·빈 답, 끝나면 키·소켓을 지움."""
    with _lock:
        _answers.clear()
        _polled.clear()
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
        log(f"hook decide socket: {e}")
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


# ---------- hook ----------

def decision(behavior: str, reason: str) -> str:
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": behavior,
                                              "permissionDecisionReason": reason}}, ensure_ascii=False)


def _worker(conn, session_id: str) -> bool:
    return conn.execute("SELECT 1 FROM spawned_work WHERE session_id = ? AND closed_at IS NULL",
                        (session_id,)).fetchone() is not None


def handle(agent: str, payload: dict, now: float, sleep=time.sleep, clock=time.time) -> str | None:
    """PreToolUse hook 출력 (allow·deny JSON) 또는 None (결정 없음 → 다른 hook·평소 확인 창)."""
    sid = payload.get("session_id")
    if agent != "claude" or payload.get("hook_event_name") != "PreToolUse" or not isinstance(sid, str) or not sid:
        return None
    if not would_prompt(payload) or not available():
        return None
    from stoner import guard, remote, waittab
    conn = store.connect()
    try:
        secs = wait_seconds(conn)
        if secs <= 0 or not remote.enabled(conn) or not store.session_exists(conn, sid) or not _worker(conn, sid):
            return None
        ids = (sid, store.resolve_session(conn, sid))
        if guard.is_dispatcher(conn, *ids) or any(guard.guarded(conn, i) for i in ids):
            return None
        if guard.check(payload) is not None:  # guard 가 판정하는 호출(ask·deny·allow)은 guard hook 에 맡김
            return None
        # 비밀값 모양을 가려야 하는 명령에는 세션 중에도 버튼이 없음 (remote._waived) → 기다리지 않음
        if _danger(conn, sid, payload) and (remote.masks(remote.summarize(str(payload.get("tool_name") or ""), payload.get("tool_input") or {}))
                                            or not waivable()):
            return None  # 위험 작업은 원격 승인 세션 중에만 버튼이 붙음. 아니면 평소 확인 창 → /run 코드 길 (runask)
        with conn:
            token = remote.record_permission(conn, sid, payload, now, mode=MODE)
        waittab.mark(conn, sid, "permission", now, move=False, tool_use_id=waittab.tool_key(payload))
        deadline = now + secs
        result = None
        try:
            while True:
                got = get(token)
                if got == "y":
                    result = decision("allow", t("사용자가 원격으로 허용함 (stoner)"))
                    break
                if got == "n":
                    result = decision("deny", t("사용자가 원격으로 거부함 (stoner)"))
                    break
                row = conn.execute("SELECT state FROM remote_ask WHERE token = ?", (token,)).fetchone()
                if not row or row[0] not in (*WAITING, "done"):
                    break  # 만료·실패·건너뜀: 결정 없이 평소 확인 창
                if clock() >= deadline:
                    break
                sleep(POLL)
        finally:
            if result is None:  # 결정 없이 끝남 (시간 초과·중단 포함): 늦은 버튼이 거짓 '허용함' 대신 '만료' 로 답하게
                _close(conn, token, clock())
            waittab.clear(conn, sid, clock(), event="PostToolUse", tool_use_id=payload.get("tool_use_id"),
                          input_key=waittab.input_key(payload))
        return result
    finally:
        conn.close()


def _danger(conn, sid: str, payload: dict) -> str | None:
    """record_permission 과 같은 위험 판정 (기록 전에 미리)."""
    from stoner import confine, remote
    tool = str(payload.get("tool_name") or "")
    data = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) and payload.get("cwd") else None
    return remote.classify(tool, data, cwd, confine.roots(conn, sid, cwd), display=tool)


def _close(conn, token: str, now: float) -> None:
    from stoner import remote
    try:
        with conn:
            if conn.execute(f"UPDATE remote_ask SET state = 'timeout' WHERE token = ? "
                            f"AND state IN ({', '.join('?' * len(WAITING))})", (token, *WAITING)).rowcount:
                remote._ledger(conn, now, token)
    except Exception:  # noqa: BLE001 — 정리 실패는 listen 의 LIVE 검사로 막음 (put → gone)
        pass


def _interrupted(signum, _frame):
    raise SystemExit(128 + signum)


def main(agent: str) -> None:
    """출력은 allow·deny JSON 뿐. 그 밖(오류 포함)에는 출력 없이 끝남 → 결정 없음 (guard hook·평소 확인 창이 그대로)."""
    if os.environ.get("STONER_NO_RECORD") or os.environ.get(ENV) != "1":
        sys.exit(0)
    import signal
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):  # Esc·세션 종료로 끊겨도 finally 가 행을 닫게
        signal.signal(sig, _interrupted)
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        if isinstance(payload, dict) and (output := handle(agent, payload, time.time())):
            print(output, flush=True)
    except Exception:
        import traceback
        from stoner import incident
        from stoner.channels import redact
        incident.record_exc("hook-decide")
        log = store.db_path().parent / "hook-errors.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a") as f:
            f.write(redact(f"{time.strftime('%F %T')} hook-decide\n{traceback.format_exc()}\n"))
    sys.exit(0)
