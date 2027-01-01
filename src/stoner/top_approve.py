"""Top 에서 누른 실행 승인을 listen 이 받음 (규격: docs/spec/user-run-v1.md, `run_top_approve`, 기본 꺼짐).

방식 (터미널에서 승인한 설정 값):
- button: 누르면 바로 실행. **누른 쪽이 사람인지 확인하지 않음** (사용자 결정 2027-01-01: 불편 대신 이 위험을 받아들임).
  그래서 기록은 `top:button` 으로 채널 코드와 구분하고, 승인되면 승인 대화에 새 글로 바로 알림
- auth: listen 이 macOS 인증 창(지문 또는 Mac 암호)을 직접 띄우고 통과했을 때만 실행

둘 다 지키는 것
- Top 은 요청 ID 와 화면에 보인 파일의 sha256 만 보냄. 실행하는 것은 listen 메모리에 고정한 내용(userrun._pins)이고, sha256 이
  그것과 다르면 거부함 (DB·파일을 꾸며 다른 내용을 보여 주고 누르게 하지 못하게)
- 비밀값 모양이 있어 Top 에서 가려 보이는 파일은 여기서 승인 못 함: 가린 자리에 명령을 숨길 수 있음. 승인 대화에는 원문이 보임
- 부른 프로세스의 조상에 에이전트가 있거나 확인할 수 없으면 거부 (에이전트의 셸에서 소켓·stoner 를 부르는 것)
- 채널 승인과 같은 길(userrun.begin): 1회용·만료·한 번에 하나·실행 직전 sha256 확인이 그대로
- auth 의 창은 한 번에 하나, 취소하면 그 요청은 COOLDOWN 동안 다시 안 띄움. 글은 listen 메모리의 것

막지 못하는 것 (button): 다른 탭에 키를 넣어 Top 을 누르는 프로세스, 에이전트와 계보를 끊고 소켓을 부르는 프로세스."""
import json
import re
import socket
import sqlite3
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

from stoner import agents, i18n, private_socket, runsummary, store, userrun

_EN = {
    "실행 요청 #{id} 승인 — {name} · sha256 {sha} · 위험도 {level}": "approve run request #{id} — {name} · sha256 {sha} · risk {level}",
    "Mac 화면의 인증 창에서 확인하세요": "Confirm in the authentication window on the Mac",
    "Top 승인이 꺼져 있음 → 승인 전용 대화에서": "Approval in Top is off → use the run approval chat",
    "listen 에 연결하지 못함 → 승인 전용 대화에서": "Cannot reach listen → use the run approval chat",
    "기다리는 요청이 아님 (처리됨·만료·아직 알리는 중)": "Not waiting for approval (handled, expired or still being announced)",
    "이미 승인하고 차례를 기다리는 중": "Already approved and waiting for its turn",
    "다른 실행이 진행 중 → 끝난 뒤 다시": "Another run is in progress → try again when it ends",
    "다른 인증 창이 떠 있음": "Another authentication window is open",
    "방금 취소한 요청 → 잠시 뒤 다시, 또는 승인 전용 대화에서": "Just cancelled → try again later or use the run approval chat",
    "Top 에서 승인함 (이 Mac 에서 인증) → 실행 시작": "Approved in Top (authenticated on this Mac) → started",
    "Top 버튼으로 승인됨 → 실행 시작": "Approved with the button in Top → started",
    "🔔 #{id} Top 버튼으로 승인됨 ({where}) · {at} · `{name}`\n누가 눌렀는지는 확인하지 않음.":
        "🔔 #{id} approved with the button in Top ({where}) · {at} · `{name}`\nWho pressed it was not checked.",
    "직접 누르지 않았으면 중단: `/run stop`": "If it was not you, stop it: `/run stop`",
    "실행은 이미 끝남. 직접 누르지 않았으면 끄기: `/run off`": "The run has ended. If it was not you, turn this off: `/run off`",
    "TUI": "TUI", "웹": "web",
    "#{id} 실행 시작 · 결과는 승인 전용 대화에": "#{id} started · the result goes to the run approval chat",
    "화면에 보인 파일이 승인할 내용과 다름 → 승인 전용 대화에서": "The file on the screen differs from what would run → use the run approval chat",
    "가린 부분이 있는 파일 → 원문이 보이는 승인 전용 대화에서": "Part of this file is masked → use the run approval chat, which shows all of it",
    "에이전트 세션에서는 승인할 수 없음": "An agent session cannot approve",
}
t = i18n.translator(_EN)

SETTING = userrun.TOP_APPROVE
METHODS = ("button", "auth")
WHERE = {"tui": "TUI", "web": "웹"}
SOCKET = "run-approve.sock"
NOTICE = "run_top_notice"             # watchdog 표: 아직 못 보낸 버튼 승인 알림 (ref 요청 ID, since 승인한 때, tried 누른 곳)
NOTICE_WAIT = 5.0                     # 실행 전에 알림을 기다리는 시간 (userrun.CLAIM_GRACE 보다 짧아야 함)
PROMPT_SEC = 60.0
COOLDOWN = 300.0
POLICY = 2                           # LAPolicy.deviceOwnerAuthentication: 지문, 못 쓰면 Mac 암호
_TIMEOUT = 3.0

_lock = threading.Lock()
_open = False                        # 인증 창이 떠 있음
_sending: set[str] = set()           # 지금 알림을 보내는 요청 (실행 스레드와 관리 회차가 겹쳐 두 번 보내지 않게)
_cooling: dict[str, float] = {}      # 요청 ID → 다시 띄울 수 있는 때 (time.monotonic)

# 자식 프로세스: argv = 정책, 창의 글. 통과하면 'ok' 만 찍음. 표준 라이브러리만 씀 (-I: 사용자 환경·site 를 안 봄)
_CHILD = r'''
import ctypes, sys, threading
P = ctypes.c_void_p
ctypes.CDLL("/System/Library/Frameworks/LocalAuthentication.framework/LocalAuthentication")
objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
for f in (objc.objc_getClass, objc.sel_registerName):
    f.restype, f.argtypes = P, [ctypes.c_char_p]
address = ctypes.cast(objc.objc_msgSend, P).value
def send(to, name, result=P, types=(), *args):
    return ctypes.CFUNCTYPE(result, P, P, *types)(address)(to, objc.sel_registerName(name), *args)
class Descriptor(ctypes.Structure):
    _fields_ = [("reserved", ctypes.c_ulong), ("size", ctypes.c_ulong)]
class Block(ctypes.Structure):
    _fields_ = [("isa", P), ("flags", ctypes.c_int), ("reserved", ctypes.c_int), ("invoke", P), ("descriptor", ctypes.POINTER(Descriptor))]
done, passed = threading.Event(), []
@ctypes.CFUNCTYPE(None, P, ctypes.c_bool, P)
def reply(_block, ok, error):
    if ok is True and not error:
        passed.append(True)
    done.set()
descriptor = Descriptor(0, ctypes.sizeof(Block))
isa = ctypes.addressof(P.in_dll(ctypes.CDLL(None), "_NSConcreteGlobalBlock"))
block = Block(isa, 1 << 28, 0, ctypes.cast(reply, P).value, ctypes.pointer(descriptor))
context = send(send(objc.objc_getClass(b"LAContext"), b"alloc"), b"init")
text = send(objc.objc_getClass(b"NSString"), b"stringWithUTF8String:", P, (ctypes.c_char_p,), sys.argv[2].encode())
if len(sys.argv) > 3:
    send(context, b"setInteractionNotAllowed:", None, (ctypes.c_bool,), True)
send(context, b"evaluatePolicy:localizedReason:reply:", None, (ctypes.c_long, P, P), int(sys.argv[1]), text, ctypes.addressof(block))
done.wait()
print("ok" if passed else "no")
'''


def method(conn) -> str | None:
    """켜진 방식 (button·auth). 터미널에서 승인한 값일 때만."""
    value = store.get_setting(conn, SETTING, "").strip().lower()
    return value if value in METHODS and store.command_approved_view(conn, SETTING, store.get_setting(conn, SETTING, "")) else None


def authenticate(reason: str, *extra: str) -> bool:
    """인증 창을 띄우고 통과했는지. 시간 초과·오류·macOS 가 아님은 모두 False. extra 는 시험용 (창 없이 실패시킴)."""
    if sys.platform != "darwin":
        return False
    try:
        done = subprocess.run([sys.executable, "-I", "-S", "-c", _CHILD, str(POLICY), reason, *extra], timeout=PROMPT_SEC,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={"PATH": userrun.RUN_PATH}, cwd="/")
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and done.stdout == b"ok\n"


def hides(content: str) -> bool:
    """Top 화면에서 가려 보이는 부분이 있는지 (top_run.view 와 같은 가림)."""
    from stoner import top_run
    return top_run.masked(content)[1] > 0


def _blocked(run_id: str, sha256: str, now: float) -> tuple[object, str | None]:
    """(Pin, 승인할 수 없는 이유). 판정은 모두 listen 메모리로."""
    from stoner import batch
    with userrun._lock:
        pin = userrun._pins.get(run_id)
        if pin is None or pin.expires_at <= now:
            return None, t("기다리는 요청이 아님 (처리됨·만료·아직 알리는 중)")
        if run_id in batch.queued():
            return None, t("이미 승인하고 차례를 기다리는 중")
        if userrun._slot is not None:
            return None, t("다른 실행이 진행 중 → 끝난 뒤 다시")
    if pin.sha256 != sha256:
        return None, t("화면에 보인 파일이 승인할 내용과 다름 → 승인 전용 대화에서")
    if hides(pin.content.decode("utf-8", "replace")):
        return None, t("가린 부분이 있는 파일 → 원문이 보이는 승인 전용 대화에서")
    return pin, None


def ask(conn, run_id: str, sha256: str, where: str, now: float, log=lambda *_: None) -> tuple[bool, str]:
    """listen 쪽: (받았는지, Top 에 보일 말). button 은 여기서 승인되고, auth 는 창을 띄우는 스레드를 시작함."""
    global _open
    how = method(conn)
    if how is None:
        return False, t("Top 승인이 꺼져 있음 → 승인 전용 대화에서")
    pin, why = _blocked(run_id, sha256, now)
    if why:
        return False, why
    if how == "button":
        if why := start(pin, how, where, now, log):
            return False, why
        threading.Thread(target=_run, args=(pin, how, where, now, log), daemon=True).start()
        return True, t("#{id} 실행 시작 · 결과는 승인 전용 대화에", id=run_id)
    with _lock:
        if _open:
            return False, t("다른 인증 창이 떠 있음")
        if _cooling.get(run_id, 0.0) > time.monotonic():
            return False, t("방금 취소한 요청 → 잠시 뒤 다시, 또는 승인 전용 대화에서")
        _open = True
    try:
        threading.Thread(target=_prompt, args=(pin, where, log), daemon=True).start()
    except RuntimeError:
        with _lock:
            _open = False
        raise
    return True, t("Mac 화면의 인증 창에서 확인하세요")


def _name(pin) -> str:
    return userrun._plain(userrun._clean(Path(pin.path).name, 60))


def _prompt(pin, where: str, log) -> None:
    """창을 띄우고, 통과하면 실행으로 넘김."""
    global _open
    passed = False
    try:
        passed = authenticate(t("실행 요청 #{id} 승인 — {name} · sha256 {sha} · 위험도 {level}", id=pin.id, name=_name(pin),
                                sha=pin.sha256[:12], level=runsummary.t(pin.level)))
    finally:
        with _lock:
            _open = False
            if not passed:
                _cooling[pin.id] = time.monotonic() + COOLDOWN
    if not passed:
        log(f"run #{pin.id} Top 승인: 인증 안 됨")
        return
    now = time.time()
    if start(pin, "auth", where, now, log) is None:
        _run(pin, "auth", where, now, log)


def start(pin, how: str, where: str, now: float, log=lambda *_: None) -> str | None:
    """요청을 1회용으로 가져감. 못 하면 이유. 인증 창이 떠 있는 동안 꺼졌거나 처리됐을 수 있어 설정과 요청을 다시 봄."""
    try:
        conn = store.connect()
        try:
            with conn:  # 쓰기 잠금을 먼저 잡지 않음: begin 은 userrun._lock → DB 순서라, 반대로 잡으면 채널 입력과 서로 기다림
                cfg, why = userrun.load(conn, pin.channel)
                if cfg is not None and method(conn) != how:
                    why = t("Top 승인이 꺼져 있음 → 승인 전용 대화에서")
                why = why or userrun.begin(conn, pin, cfg.channel, cfg.chat, f"top:{how}", None, now, via=f"top:{where}")
                if not why and how == "button":  # 승인과 같은 트랜잭션: 승인만 남고 알림이 빠지는 일이 없게
                    conn.execute("INSERT OR REPLACE INTO watchdog (kind, ref, since, attempts, tried) VALUES (?, ?, ?, 0, ?)",
                                 (NOTICE, pin.id, now, where))
        finally:
            conn.close()
    except sqlite3.Error as e:
        why = f"{type(e).__name__}: {e}"
    if why:
        log(f"run #{pin.id} Top 승인: 실행 안 함 ({why})")
    else:
        pin.confirmed = how != "button"
    return why


def _run(pin, how: str, where: str, now: float, log) -> None:
    """알림을 먼저 보내고 실행. 채널이 느리면 NOTICE_WAIT 만 기다림 (실행이 밀려 자리를 잃지 않게). 못 보낸 알림은 빚으로 남아
    실행 뒤와 관리 회차(send_owed)에 다시 보냄. 채널의 코드 글은 관리 회차가 고침."""
    if pin.external_id:
        said = t("Top 버튼으로 승인됨 → 실행 시작") if how == "button" else t("Top 에서 승인함 (이 Mac 에서 인증) → 실행 시작")
        userrun.edit_later(pin.thread_ref, pin.external_id, f"#{pin.id} {said}")
    notice = threading.Thread(target=_send_now, args=(pin.channel, pin.id, log), daemon=True)
    if how == "button":
        notice.start()
        notice.join(NOTICE_WAIT)
    userrun._run_thread(pin.channel, pin, pin.external_id, log)
    if how == "button" and not notice.is_alive():
        _send_now(pin.channel, pin.id, log)


def _send_now(channel: str, run_id: str, log) -> None:
    from stoner import channels
    try:
        conn = store.connect()
        try:
            _send(conn, channels.get(channel, conn), run_id, log)
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001 — 빚은 DB 에 남아 있음
        log(f"run #{run_id} Top 승인 알림: {type(e).__name__}: {e}")


def _send(conn, ch, run_id: str, log) -> None:
    """알림 하나를 보내고 빚을 지움. 이미 보냈거나 다른 스레드가 보내는 중이면 그만둠. 보낸 직후 listen 이 죽으면 한 번 더 갈 수 있음."""
    with _lock:
        if run_id in _sending:
            return
        _sending.add(run_id)
    try:
        owed = conn.execute("SELECT w.since, w.tried, r.path, r.thread_ref, r.external_id, r.state FROM watchdog w JOIN user_run r ON r.id = w.ref "
                            "WHERE w.kind = ? AND w.ref = ? AND r.channel = ?", (NOTICE, run_id, ch.name)).fetchone()
        if owed is None:
            return
        at, where, path, thread, ext, state = owed
        stop = t("직접 누르지 않았으면 중단: `/run stop`") if state == "running" else t("실행은 이미 끝남. 직접 누르지 않았으면 끄기: `/run off`")
        ch.reply(thread, t("🔔 #{id} Top 버튼으로 승인됨 ({where}) · {at} · `{name}`\n누가 눌렀는지는 확인하지 않음.", id=run_id,
                           where=t(WHERE.get(where, "TUI")), at=userrun._clock(at), name=userrun._plain(userrun._clean(Path(path).name, 60)))
                 + " " + stop, ext)
        with conn:
            conn.execute("DELETE FROM watchdog WHERE kind = ? AND ref = ?", (NOTICE, run_id))
    finally:
        with _lock:
            _sending.discard(run_id)


def send_owed(conn, ch, log) -> None:
    """listen 관리 회차: 아직 못 보낸 Top 승인 알림 (채널이 끊겼거나 listen 이 다시 시작됨). 보낼 때까지 남음."""
    for run_id, in conn.execute("SELECT ref FROM watchdog WHERE kind = ? ORDER BY since", (NOTICE,)).fetchall():
        try:
            _send(conn, ch, run_id, log)
        except Exception as e:  # noqa: BLE001 — 다음 회차에 다시. 다른 관리 일은 계속
            log(f"run #{run_id} Top 승인 알림: {type(e).__name__}: {e}")


# ---------- Top → listen (Unix 소켓). 답에 서명하지 않음: 답을 꾸며도 화면의 말만 바뀜 ----------

def socket_path() -> Path:
    return store.db_path().parent / SOCKET


def peer_pid(sock) -> int | None:
    """소켓을 부른 프로세스 (운영체제가 알려 줌). 모르면 None."""
    try:
        if sys.platform == "darwin":
            return struct.unpack("i", sock.getsockopt(0, 2, 4))[0] or None  # SOL_LOCAL, LOCAL_PEERPID
        return struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[0] or None
    except (OSError, AttributeError, struct.error):
        return None


def by_agent(conn, pid: int | None) -> bool:
    """부른 프로세스나 그 조상이 에이전트인지. 계보를 끝까지 읽지 못하면 True (확인 못 하면 거부)."""
    from stoner.proc import parent_of, start_id
    known = dict(conn.execute("SELECT pid, pid_start_id FROM agent_session WHERE ended_at IS NULL AND pid IS NOT NULL"))
    for _ in range(32):
        if pid is None or pid in known and (not known[pid] or known[pid] == start_id(pid)):  # 시작 시각이 다르면 번호만 재사용된 것
            return True
        found = parent_of(pid)
        if found is None:
            return True
        parent, command = found
        name = Path(command.strip()).name
        if any(name == agent or name.startswith(agent + " ") for agent in agents.AGENT_TYPES):
            return True
        if parent <= 1:
            return False
        pid = parent
    return True


def request(run_id: str, sha256: str, where: str) -> tuple[bool, str]:
    """Top 쪽: 화면에 보인 그 내용의 승인을 listen 에 청함."""
    from stoner import guard_exception
    if guard_exception.agent_markers():
        return False, t("에이전트 세션에서는 승인할 수 없음")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(_TIMEOUT)
            s.connect(str(socket_path()))
            s.sendall(json.dumps({"v": 1, "id": run_id, "sha256": sha256, "where": where}).encode() + b"\n")
            reply = json.loads(_read(s))
        return reply["ok"] is True, str(reply["say"])[:300]
    except (OSError, ValueError, KeyError, TypeError):
        return False, t("listen 에 연결하지 못함 → 승인 전용 대화에서")


def _read(sock) -> bytes:
    buf = b""
    while not buf.endswith(b"\n") and len(buf) < 4096:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf += chunk
    return buf


def _serve_one(sock, log) -> None:
    with sock:
        sock.settimeout(_TIMEOUT)
        try:
            msg = json.loads(_read(sock))
            run_id, sha256, where = (msg.get(key) for key in ("id", "sha256", "where")) if isinstance(msg, dict) else (None,) * 3
            if not (isinstance(run_id, str) and re.fullmatch(r"[0-9a-f]{6}", run_id) and isinstance(sha256, str) and isinstance(where, str)
                    and where in WHERE):
                return
            caller = peer_pid(sock)
            conn = store.connect()
            try:
                if by_agent(conn, caller):
                    log(f"run #{run_id} Top 승인 거부: 에이전트 세션이거나 확인 못 함 (pid {caller})")
                    ok, say = False, t("에이전트 세션에서는 승인할 수 없음")
                else:
                    ok, say = ask(conn, run_id, sha256, where, time.time(), log)
            finally:
                conn.close()
            sock.sendall(json.dumps({"ok": ok, "say": say}, ensure_ascii=False).encode() + b"\n")
        except (OSError, ValueError, sqlite3.Error) as e:
            log(f"run approve socket: {type(e).__name__}")


def serve(stop: threading.Event, log=lambda *_: None) -> None:
    """listen 안 스레드. 한 번에 하나씩 받음 (창은 어차피 하나)."""
    path = socket_path()
    try:
        path.unlink(missing_ok=True)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        private_socket.bind(srv, path)
        srv.listen(4)
        srv.settimeout(1.0)
    except OSError as e:
        log(f"run approve socket: {e}")
        return
    try:
        while not stop.is_set():
            try:
                sock, _ = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            _serve_one(sock, log)
    finally:
        srv.close()
        path.unlink(missing_ok=True)


def reset() -> None:
    global _open
    with _lock:
        _open = False
        _sending.clear()
        _cooling.clear()
