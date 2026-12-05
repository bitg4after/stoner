"""M4 일회 예외 연결 (docs/design/m4.md "One-time correction", 테스트 tests/test_guard_exception.py).

표 판정기(guard_policy)가 확인(ask)을 띄우는 Bash 명령 하나를, 사람이 승인 전용 대화에서 승인하면 10분 안에 한 번만
guard 가 막지 않게 함. guard 가 막지 않는 것뿐이고 자동 승인이 아님: hook 은 아무것도 출력하지 않고 Claude Code 자체 권한
확인은 그대로 적용됨.

지키는 것
- 켜기: `guard_evaluator=table` 과 `guard_exceptions=on` 을 둘 다 사람이 터미널에서 승인했을 때만 (store.command_approved).
  세션·스크립트가 쓴 값으로는 켜지지 않음. 기본 꺼짐.
- 만드는 길은 하나: 에이전트가 `stoner exception request '<명령>'` 으로 요청 → listen 이 승인 전용 대화에 카드
  (oprequest kind 'guard-exception') → 허용 사용자가 그 대화에서 코드 입력 → listen 이 실행 직전 판정을 다시 계산해 카드와
  같을 때만 `guard_policy.Exceptions.grant(origin="button", verified=True)`. CLI·MCP·소켓에는 발급 길이 없음 (소켓은 redeem 만).
- 묶임: 요청(카드 ID)·세션·규칙 ID(출처 포함, 예 self.listen@unmarked)·대상 지문·정책 버전, 10분, 한 번.
  강한 거부(deny)·모호한 해석(incomplete)·dispatcher 는 요청도 소진도 안 됨. 끝난 세션은 소진 못 함.
- 예외는 listen 메모리에만. listen 재시작(restart)·정책 버전 바뀜(rollover)·판정기를 legacy 로 되돌리거나 예외 설정을 끈 뒤의
  listen 관리 회차(sweep) 에서 모두 사라짐. DB 의 operation_request·event_log 는 표시·감사용이고 권한 근거가 아님.
- 소진은 원자적 (Exceptions 의 잠금): 같은 예외에 두 hook 이 동시에 와도 하나만.

남은 한계: 같은 계정 프로세스는 소켓으로 이미 승인된 예외를 대신 쓰거나, listen 이 없을 때 소켓 자리에 가짜 서버를 띄워
'소진됨' 을 답할 수 있음 (M3 scope 와 같은 한계: 같은 계정은 이미 사용자 권한으로 그 명령을 실행할 수 있음. 예외를 만들거나
다른 명령으로 옮기는 길은 listen 메모리에만 있음)."""
import hashlib
import json
import os
import socket
import threading
import time
from pathlib import Path

from stoner import guard, i18n, store

_EN = {
    "guard_exceptions: off(기본) | on(표 판정기의 확인 한 번을 승인 전용 대화에서 풀 수 있음, 터미널 승인 필요)":
        "guard_exceptions: off (default) | on (a person can lift one table-evaluator check from the approval "
        "conversation, needs terminal approval)",
    "dispatcher 는 일회 예외를 받을 수 없음": "the dispatcher cannot get a one-time exception",
    "이 명령은 일회 예외 대상이 아님 (guard 가 확인을 띄우는 명령만, 막는 명령·해석이 모호한 명령은 안 됨): {rule}":
        "this command cannot get a one-time exception (only commands the guard asks about; not blocked or "
        "ambiguous ones): {rule}",
    "명령이 너무 김 ({n}자 넘음)": "command too long (over {n} characters)",
    "명령에 보이지 않는 문자가 있음": "the command has invisible characters",
    "일회 예외 요청 내용이 기록과 다름": "the one-time exception request differs from the record",
    "일회 예외가 꺼짐": "one-time exceptions are off",
    "세션이 끝남": "the session has ended",
    "판정이 바뀜 (규칙·대상·세션 출처·정책 버전)": "the decision changed (rule, target, session provenance or policy version)",
}
t = i18n.translator(_EN)

SETTING = "guard_exceptions"
SETTINGS = {SETTING: ("off", "guard_exceptions: off(기본) | on(표 판정기의 확인 한 번을 승인 전용 대화에서 풀 수 있음, "
                             "터미널 승인 필요)")}
KIND = "guard-exception"
SOCKET = "guard-exception.sock"
COMMAND_MAX = 1000  # 카드에 자르지 않고 다 보여 줌
_TIMEOUT = 2.0
_DIGEST_KEYS = ("v", "cwd", "command", "session", "provenance", "rule_id", "fingerprint", "policy_version")


def _policy():
    from stoner import guard_policy
    return guard_policy


_live = None  # listen 메모리의 guard_policy.Exceptions (처음 쓸 때 만듦)
_live_lock = threading.Lock()


def _store():
    global _live
    with _live_lock:
        if _live is None:
            _live = _policy().Exceptions(_policy().POLICY_VERSION)
        return _live


# ---------- 설정 ----------

def enabled(conn) -> bool:
    """표 판정기와 guard_exceptions=on 을 둘 다 터미널에서 승인했을 때만."""
    value = store.get_setting(conn, SETTING, "off").strip()
    return value == "on" and store.command_approved(conn, SETTING, value) and guard.evaluator(conn) == "table"


# ---------- listen 메모리 수명 ----------

def restart() -> None:
    """listen 시작 (테스트에서는 비우기): 이전 listen 의 예외는 없음."""
    global _live
    with _live_lock:
        _live = None


def rollover(policy_version: str) -> None:
    """정책 버전이 바뀜: 남은 예외를 모두 버림."""
    _store().rollover(policy_version)


def sweep(conn) -> None:
    """listen 관리 회차: 판정기를 legacy 로 되돌렸거나 예외를 껐으면 남은 예외를 모두 버림 (다시 켜도 살아나지 않음)."""
    try:
        on = enabled(conn)
    except Exception:  # noqa: BLE001 — 설정을 못 읽으면 꺼진 것으로
        on = False
    if not on:
        rollover(_policy().POLICY_VERSION)


# ---------- 요청 내용·확인 (oprequest 가 부름) ----------

def describe(conn, session: str, cwd: str, command: str):
    """(payload, Decision) — 이 세션·폴더·명령의 지금 판정이 예외 대상일 때. 아니면 ValueError (이유)."""
    from stoner import userrun
    if not isinstance(command, str) or not command.strip():
        raise ValueError(t("이 명령은 일회 예외 대상이 아님 (guard 가 확인을 띄우는 명령만, 막는 명령·해석이 모호한 명령은 안 됨): "
                           "{rule}", rule="-"))
    if len(command) > COMMAND_MAX:
        raise ValueError(t("명령이 너무 김 ({n}자 넘음)", n=COMMAND_MAX))
    if userrun.hidden_char(command, "\n\t") is not None:
        raise ValueError(t("명령에 보이지 않는 문자가 있음"))
    prov = guard.provenance(conn, session)
    if prov == "dispatcher":
        raise ValueError(t("dispatcher 는 일회 예외를 받을 수 없음"))
    gp = _policy()
    d = gp.evaluate(command, cwd, prov, session, guard.principles_path(conn))
    if d.verdict != gp.ASK or d.incomplete or d.provenance != prov:
        raise ValueError(t("이 명령은 일회 예외 대상이 아님 (guard 가 확인을 띄우는 명령만, 막는 명령·해석이 모호한 명령은 안 됨): "
                           "{rule}", rule=d.rule_id))
    payload = {"v": 1, "cwd": cwd, "command": command, "session": session, "provenance": prov, "rule_id": d.rule_id,
               "fingerprint": d.target_fingerprint, "policy_version": d.policy_version}
    return payload, d


def digest(payload: dict) -> str:
    return hashlib.sha256(json.dumps({k: payload.get(k) for k in _DIGEST_KEYS}, sort_keys=True,
                                     ensure_ascii=False).encode()).hexdigest()


def _alive(conn, session: str) -> bool:
    sid = store.resolve_session(conn, session)
    row = conn.execute("SELECT ended_at FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    return row is not None and row[0] is None


def verify(conn, subject: str, payload: dict, want: str):
    """(Decision, 문제) — 지금 다시 계산한 판정이 카드에 적은 것과 같은지 (listen 이 카드를 올릴 때·실행 직전)."""
    if not isinstance(payload, dict) or digest(payload) != want or payload.get("cwd") != subject:
        return None, t("일회 예외 요청 내용이 기록과 다름")
    if not enabled(conn):
        return None, t("일회 예외가 꺼짐")
    session = str(payload.get("session") or "")
    if not _alive(conn, session):
        return None, t("세션이 끝남")
    try:
        now_payload, d = describe(conn, session, subject, str(payload.get("command") or ""))
    except ValueError as e:
        return None, str(e)
    if any(now_payload[k] != payload.get(k) for k in _DIGEST_KEYS):
        return None, t("판정이 바뀜 (규칙·대상·세션 출처·정책 버전)")
    return d, None


def grant(conn, decision, request_id: str, session: str, now: float) -> str | None:
    """승인 전용 대화의 확인된 코드 입력 뒤 listen 이 부름 (oprequest._execute). 예외 토큰 또는 None."""
    sid = store.resolve_session(conn, session)
    return _store().grant(decision, origin="button", verified=True, request_id=request_id, session_id=sid, now=now)


# ---------- 소진 (listen) ----------

def _audit(conn, now: float, rid: str, decision) -> bool:
    """가린 감사 한 줄 (명령 원문 없음). 이 기록으로 예외를 다시 만들 수 없음."""
    try:
        with conn:
            conn.execute("INSERT INTO event_log (ts, work_unit_id, kind, summary, payload, source) "
                         "VALUES (?, NULL, 'guard_exception', ?, ?, 'listen')",
                         (now, f"guard exception #{rid} used", json.dumps(
                             {"id": rid, "rule_id": decision.rule_id, "target": decision.target_fingerprint[:12],
                              "policy_version": decision.policy_version}, ensure_ascii=False)))
    except Exception:  # noqa: BLE001
        return False
    return True


def redeem(conn, session: str, cwd: str, command: str, now: float) -> str | None:
    """listen 안: 이 세션·명령에 맞는 일회 예외를 하나 쓰고 그 요청 ID. 없으면 None. 판정은 listen 이 다시 계산함
    (hook 이 보낸 판정을 믿지 않음)."""
    if not all(isinstance(v, str) and v for v in (session, cwd, command)):
        return None
    if not enabled(conn):
        sweep(conn)
        return None
    if not _alive(conn, session):
        return None
    try:
        cwd = str(Path(cwd).resolve(strict=True))  # 요청 때와 같게 (예: /tmp → /private/tmp)
        _, d = describe(conn, session, cwd, command)
    except (OSError, RuntimeError):
        return None
    except ValueError:
        return None
    sid = store.resolve_session(conn, session)
    rows = conn.execute("SELECT id FROM operation_request WHERE kind = ? AND requester IN (?, ?) AND state = 'approved' "
                        "AND result_ref IS NOT NULL ORDER BY decided_at DESC, created_at DESC LIMIT 20",
                        (KIND, session, sid)).fetchall()
    live = _store()
    for (rid,) in rows:  # DB 행은 후보 ID 만 줌: 맞는 예외가 메모리에 있어야 함
        if live.redeem(d, request_id=rid, session_id=sid, now=now):
            return rid if _audit(conn, now, rid, d) else None
    return None


# ---------- 훅 ↔ listen 전송 (Unix 소켓) ----------

def socket_path() -> Path:
    return store.db_path().parent / SOCKET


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


def ask_listen(session: str, cwd: str, command: str) -> bool:
    reply = _call({"op": "redeem", "session": session, "cwd": cwd, "command": command})
    return isinstance(reply, dict) and reply.get("redeemed") is True


def lift(session: str, cwd: str | None, command: str) -> bool:
    """guard.check 가 부름 (표 판정 ask, 예외가 켜졌을 때만): listen 이 이 명령에 일회 예외를 썼으면 True.
    listen 이 없거나 답이 이상하면 False (평소 확인)."""
    import sys
    me = sys.modules[__name__]  # 테스트가 전송을 바꿔 끼울 수 있게 모듈 속성으로 부름
    if not isinstance(cwd, str) or not isinstance(command, str):
        return False
    try:
        return me.ask_listen(session, cwd, command) is True
    except Exception:  # noqa: BLE001 — listen 을 잃으면 막던 대로
        return False


_HANDLERS = threading.BoundedSemaphore(16)


def _serve_one(sock: socket.socket) -> None:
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
                msg = json.loads(buf.decode())
                out = {"ok": False}
                if isinstance(msg, dict) and msg.get("op") == "redeem":
                    conn = store.connect()
                    try:
                        rid = redeem(conn, msg.get("session"), msg.get("cwd"), msg.get("command"), time.time())
                    finally:
                        conn.close()
                    out = {"ok": True, "redeemed": rid is not None}
                sock.sendall(json.dumps(out).encode() + b"\n")
            except (OSError, ValueError):
                pass
    finally:
        _HANDLERS.release()


def serve(stop: threading.Event, log=lambda *_: None) -> None:
    """listen 안 스레드: redeem 만 받음 (발급 길 없음). 같은 계정만 (파일 권한 0600)."""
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
        log(f"guard exception socket: {e}")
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
                conn.close()  # 너무 많음: 답하지 않음 → hook 은 막던 대로
                continue
            threading.Thread(target=_serve_one, args=(conn,), daemon=True).start()
    finally:
        srv.close()
        path.unlink(missing_ok=True)
