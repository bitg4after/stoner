"""M8 · 엔진·전달 방식별 능력 선언과 explain-only 배정 미리보기. 설계: docs/design/m8.md, L4 연산: docs/design/l4.md

- 선언은 코드에 둠(DB 표 없음). 항목마다 supported·unsupported·unknown + 근거(테스트·fixture) + 어댑터 버전.
  근거가 없는 능력·검증 안 된 어댑터 버전·전달 방식 없음은 unknown (지원을 물려받지 않음)
- 선언은 '할 수 있다고 알려진 것'일 뿐 지금 살아 있는지·특정 메시지를 받았는지가 아님. 그 둘은 eligible·수신 기록(delivery·ack)으로 따로
- 선언·미리보기는 권한 근거가 아님 (결정 1: DB 행·어댑터가 말한 상태는 권한을 만들지 않음)
- explain: 평소 send 가 닿는 실제 수신자(지금 열린 세션)와 세션별 부족한 능력, 요구를 채우는 추천 대상·대안을 보여 줌.
  메시지를 만들지 않고, 전달(push·codex queue·herdr·cmux)도 부르지 않고, 대기자 칸도 건드리지 않음. 강제(enforcement)는 다음 단계
"""
import sqlite3

from stoner import adapters, mailbox, store

DECLARATION_VERSION = "m8.1"

# 능력 → L4 연산 (방향이 있음: 보여 주기(ask)와 관찰(report)은 따로)
OPERATIONS = {
    "wake@idle": "wake",
    "resume@exited": "resume",
    "ask.present": "ask",
    "observe.permission": "report",
    "observe.question": "report",
}
CAPABILITIES = tuple(OPERATIONS)

# 전달 방식별 검증한 어댑터 버전. 근거 테스트가 이 버전의 동작을 고정함
ADAPTER_VERSIONS = {
    "claude-rewake": "claude-rewake/1",
    "codex-queue": "codex-queue/1",
    "herdr-prompt": "herdr-prompt/1",
    "cmux-message": "cmux-message/1",
}

_T = "tests/test_adapters.py::"
# (엔진, 전달 방식) → 근거 있는 능력. 엔진이 generic 인 항목은 그 전달 방식을 쓰는 모든 엔진에 적용
_DECLARED: dict[tuple[str, str], dict[str, tuple[str, str]]] = {
    ("claude", "claude-rewake"): {
        "wake@idle": ("supported", _T + "test_waiter_wakes_on_handoff"),
        "observe.permission": ("supported", "tests/test_failover.py::test_permission_prompt_stops_rewake_waiter"),
        "observe.question": ("supported", "tests/test_remote.py::test_single_choice_question_gets_option_buttons"),
    },
    ("codex", "codex-queue"): {
        "wake@idle": ("supported", "tests/test_engine_capabilities.py::test_push_preserves_the_explicit_handoff_until_ack"),
        "observe.question": ("supported", _T + "test_codex_question_left_in_terminal_is_forwarded_to_handoff_sender"),
    },
    ("generic", "herdr-prompt"): {
        "wake@idle": ("supported", _T + "test_herdr_push_only_when_idle"),
        # 고정 알림 문구만 입력함 — 승인된 질문을 보여 주는 표면이 아님
        "ask.present": ("unsupported", "src/stoner/adapters.py::herdr_notice (fixed notice only)"),
    },
    ("generic", "cmux-message"): {
        "wake@idle": ("supported", _T + "test_cmux_push_preferred_over_herdr"),
        "ask.present": ("unsupported", "src/stoner/adapters.py::herdr_notice (fixed notice only)"),
    },
}


def declaration(engine: str, transport: str | None, *, adapter_version: str | None = None) -> dict:
    """(엔진, 전달 방식)의 능력 선언. adapter_version 을 주면 검증한 버전과 같을 때만 근거를 인정."""
    verified = ADAPTER_VERSIONS.get(transport) if transport else None
    version = adapter_version or verified
    known = (_DECLARED.get((engine, transport)) or _DECLARED.get(("generic", transport)) or {}) \
        if transport and verified and version == verified else {}
    return {
        "version": DECLARATION_VERSION,
        "engine": engine,
        "transport": transport,
        "adapter_version": version,
        "capabilities": {
            name: {"operation": op, "status": known[name][0] if name in known else "unknown",
                   "evidence": known[name][1] if name in known else None}
            for name, op in OPERATIONS.items()
        },
    }


def _engine(agent: str) -> str:
    return agent if agent in ("claude", "codex") else "generic"


def _live(transport: str | None, pid, herdr: dict, sid: str) -> bool:
    """선언과 별개로 지금 그 방식으로 깨울 수 있는지."""
    match transport:
        case "codex-queue":
            return adapters.codex_cli() is not None
        case "claude-rewake" | "cmux-message":
            return store._alive(pid)
        case "herdr-prompt":
            return sid in herdr
    return False


def _session(conn: sqlite3.Connection, sid: str, required: list[str], now: float, herdr: dict) -> dict | None:
    row = conn.execute("SELECT agent, pid, waiter_token, waiter_until, last_prompt_at, ended_at "
                       "FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    if not row:
        return None
    agent, pid, waiter, until, prompted, ended = row
    # push 와 같은 판정 함수 (tty 기반 cmux 탐색 포함). 기록된 cmux_surface 칸은 보지 않음
    transport = adapters.wake_transport(sid, agent, pid, waiter, until, prompted, now, herdr)
    # 모듈 속성으로 부름: 선언을 바꿔 끼우는 fixture 가 실제 라우팅과 같은 선언을 보게
    table = declaration(_engine(agent), transport)
    missing = [c for c in required if table["capabilities"][c]["status"] != "supported"]
    open_ = ended is None
    return {
        "session_id": sid, "engine": table["engine"], "transport": transport,
        "adapter_version": table["adapter_version"], "open": open_, "missing": missing,
        "eligible": open_ and not missing and (not required or _live(transport, pid, herdr, sid)),
        "capabilities": table["capabilities"],
    }


SESSIONLESS = ("channel", "user", "net", "role")  # 세션을 고르지 않는 주소 (role 은 맡은 세션이 없을 때만 남음)


def _excluded(conn: sqlite3.Connection) -> set[str]:
    """대안으로 추천하지 않는 세션: 역할을 맡은 세션(dispatcher 등). 일을 맡길 작업 세션이 아님."""
    return {store.resolve_session(conn, r[0]) for r in conn.execute("SELECT session_id FROM session_role")}


def explain(conn: sqlite3.Connection, *, sender: str, kind: str, to_type: str, to_value: str | None,
            required: list[str], now: float, herdr: dict | None = None, routed_from: str | None = None,
            notice: str | None = None) -> dict:
    """send 미리보기. to_type·to_value 는 via_dispatcher 를 거친 실제 주소, routed_from 은 바뀌기 전 주소(경유일 때).
    읽기만 함."""
    required = list(dict.fromkeys(required))
    herdr = adapters.herdr_agents() if herdr is None else herdr
    explicit = None
    if to_type == "role":  # send 와 같이 역할을 맡은 세션으로
        row = conn.execute("SELECT session_id FROM session_role WHERE role = ?", (to_value,)).fetchone()
        if row:
            to_type, to_value = "session", row[0]
    if to_type == "session" and to_value:
        explicit = _session(conn, store.resolve_session(conn, to_value), required, now, herdr)
    open_ids = [r[0] for r in conn.execute(
        "SELECT session_id FROM agent_session WHERE ended_at IS NULL ORDER BY last_seen_at DESC, session_id")]
    recipients = [] if to_type in SESSIONLESS else [
        s for s in (_session(conn, sid, required, now, herdr) for sid in open_ids
                    if mailbox.addressed_to(conn, sid, sender, to_type, to_value)) if s]
    if explicit:
        target = explicit
    else:
        target = next((s for s in recipients if s["eligible"]), None)
    if target:
        missing, eligible = target["missing"], target["eligible"]
    else:
        closest = min(recipients, key=lambda s: len(s["missing"]), default=None)
        missing, eligible = (closest["missing"] if closest else list(required)), False
    taken = {s["session_id"] for s in recipients} | ({target["session_id"]} if target else set())
    taken |= _excluded(conn) | {sender}
    sessionless = to_type in SESSIONLESS
    alternatives = [] if eligible or not required or sessionless else [
        sid for sid in open_ids if sid not in taken
        and (s := _session(conn, sid, required, now, herdr)) and s["eligible"]]
    if sessionless:
        # 채널·사람·agentnet 주소는 작업 세션을 고르지 않음: 요구 능력은 해당 없음
        missing, eligible = [], False
        action = "not_applicable" if required else "send"
    elif eligible:
        action = "send"
    elif kind == "event" and target and target["open"]:
        action = "send_passive"  # 정보성 메시지는 수동 우편함으로도 받을 수 있음 (다음 활동 때 hook-inject·inbox)
    else:
        action = "select_capable_session"
    return {
        "explain_only": True,
        "kind": kind,
        "address": f"{to_type}:{to_value}" if to_value else to_type,
        # dispatcher 경유로 주소가 바뀌었으면 원래 주소와 안내 (요구 능력은 바뀐 주소 기준으로 판정함)
        "routed_from": routed_from,
        "notice": notice,
        "required": required,
        "declaration_version": DECLARATION_VERSION,
        "recipients": [{k: s[k] for k in ("session_id", "engine", "transport", "adapter_version", "missing", "eligible")}
                       for s in recipients],
        "target": target["session_id"] if target else None,
        "transport": target["transport"] if target else None,
        "capabilities": target["capabilities"] if target else None,
        "missing": missing,
        "eligible": eligible,
        "alternatives": alternatives,
        "next_action": action,
        # 큐에 들어간 것(accepted·codex queue 성공)은 작업자가 이어 받았다는 확인이 아님 — 수신은 ack 로만
        "receipt": "ack",
    }
