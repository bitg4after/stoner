"""M8 · 엔진·전달 방식별 능력 선언과 explain-only 배정 미리보기. 설계: docs/design/m8.md, L4 연산: docs/design/l4.md

- 선언은 코드에 둠(DB 표 없음). 항목마다 supported·unsupported·unknown + 근거(테스트·fixture) + 어댑터 버전.
  근거가 없는 능력·검증 안 된 어댑터 버전·전달 방식 없음은 unknown (지원을 물려받지 않음)
- 선언은 '할 수 있다고 알려진 것'일 뿐 지금 살아 있는지·특정 메시지를 받았는지가 아님. 그 둘은 eligible·수신 기록(delivery·ack)으로 따로
- 선언·미리보기는 권한 근거가 아님 (결정 1: DB 행·어댑터가 말한 상태는 권한을 만들지 않음)
- explain: 평소 send 가 닿는 실제 수신자(지금 열린 세션)와 세션별 부족한 능력, 요구를 채우는 추천 대상·대안을 보여 줌.
  메시지를 만들지 않고, 전달(push·codex queue·herdr·cmux)도 부르지 않고, 대기자 칸도 건드리지 않음.
- 강제(enforcement): send --require 는 explain 과 같은 판정(verdict)으로 새 배정을 거름. 설정 capability_routing =
  off | warn(기본: 보내고 경고·dispatcher 알림) | enforce(거절 + 대안). enforce 는 사람이 터미널에서 숫자로 승인한 값일
  때만 (M4 guard_exception 과 같은 경로), 아니면 warn. 명시 대상(session:)은 capability_routing_explicit=enforce 도
  승인됐을 때만 거절, 기본은 경고만. 되돌리기(warn·off)는 승인 없이. 이미 보낸 메시지·수동 우편함 전달은 그대로
"""
import hashlib
import json
import re
import sqlite3
import time

from stoner import adapters, i18n, mailbox, store

_EN = {
    "capability_routing: off | warn(기본: 보내고 경고·dispatcher 알림) | enforce(능력 부족한 새 배정 거절 + 대안, 터미널 승인 필요)":
        "capability_routing: off | warn (default: send, warn and tell the dispatcher) | enforce (refuse new assignments "
        "missing a capability and suggest alternatives, needs terminal approval)",
    "capability_routing_explicit: warn(기본: 명시 대상 session: 은 경고만) | enforce(명시 대상도 거절, 터미널 승인 필요)":
        "capability_routing_explicit: warn (default: explicit session: targets only get a warning) | enforce (refuse "
        "them too, needs terminal approval)",
    "모르는 능력: {name} ({names})": "unknown capability: {name} ({names})",
    "{target} 에 필요 능력 부족: {caps}": "{target} lacks required capability: {caps}",
    "대안: {ids}": "alternatives: {ids}",
    "능력 갖춘 열린 세션 없음 (새 세션은 --to new)": "no open session has it (start one with --to new)",
    "[능력 경고] {sender} → {address}: {problem} (capability_routing={mode}, 선언 {version}) · {alts}":
        "[capability warning] {sender} → {address}: {problem} (capability_routing={mode}, declaration {version}) · {alts}",
    "받을 세션 없음": "no recipient session",
    "{address}: 그룹 주소 handoff 는 판정 뒤 들어온 세션도 받을 수 있음 — session: 으로 지정":
        "{address}: a handoff to a group address can reach sessions that join after the check — use session:",
    "{caps} 를 지원한다고 선언된 엔진·전달 방식이 없음": "no engine or transport declares support for {caps}",
    "능력 갖춘 열린 세션 없음": "no open session has it",
    "--require 는 --to new 와 함께 못 씀 (아직 없는 세션은 능력을 판정할 수 없음)":
        "--require cannot be used with --to new (a session that does not exist yet cannot be checked)",
    "경고: {problem} · {alts}": "warning: {problem} · {alts}",
}
t = i18n.translator(_EN)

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
ALIASES = {"wake": "wake@idle", "resume": "resume@exited", "ask": "ask.present"}  # --require 짧은 이름


def normalize(names) -> list[str]:
    """--require 값을 선언 이름으로 (짧은 이름 허용, 중복 제거). 모르는 이름은 ValueError."""
    out = []
    for name in names:
        full = ALIASES.get(name, name)
        if full not in OPERATIONS:
            raise ValueError(t("모르는 능력: {name} ({names})", name=name, names=" · ".join((*CAPABILITIES, *ALIASES))))
        out.append(full)
    return list(dict.fromkeys(out))


# ---------- 강제 모드 (설정) ----------

MODE = "capability_routing"
EXPLICIT = "capability_routing_explicit"
MODES = ("off", "warn", "enforce")
EXPLICIT_MODES = ("warn", "enforce")
ENABLING = {MODE: "enforce", EXPLICIT: "enforce"}  # 이 값만 사람이 터미널에서 숫자로 승인해야 쓰임
SETTINGS = {
    MODE: ("warn", "capability_routing: off | warn(기본: 보내고 경고·dispatcher 알림) | enforce(능력 부족한 새 배정 거절 + 대안, "
                   "터미널 승인 필요)"),
    EXPLICIT: ("warn", "capability_routing_explicit: warn(기본: 명시 대상 session: 은 경고만) | enforce(명시 대상도 거절, "
                       "터미널 승인 필요)"),
}


def _setting(conn, key: str, allowed: tuple[str, ...]) -> str:
    value = store.get_setting(conn, key, SETTINGS[key][0]).strip()
    if value not in allowed:
        return "warn"
    if value == ENABLING[key] and not store.command_approved(conn, key, value):
        return "warn"  # 세션·스크립트가 쓴 enforce 는 쓰이지 않음
    return value


def mode(conn) -> str:
    return _setting(conn, MODE, MODES)


def explicit_mode(conn) -> str:
    return _setting(conn, EXPLICIT, EXPLICIT_MODES)


def verdict(plan: dict, mode_: str, explicit_mode_: str) -> str:
    """explain 결과에 대한 강제 판정: pass · warn · refuse. 요구 능력이 없거나, 채울 대상이 있거나, 정보성 메시지를
    수동 우편함으로 받을 수 있거나, 세션 없는 주소면 pass.
    enforce 에서 요구 능력을 단 handoff 를 그룹 주소로 보내면 거절: 그룹은 읽는 때의 소속으로 맞춰서, 판정 뒤 들어온
    세션이 검증 없이 같은 배정을 받을 수 있음 (session: 으로 지정하게 함)."""
    if not plan["required"] or mode_ == "off":
        return "pass"
    if mode_ == "enforce" and plan["group_handoff"]:
        return "refuse"
    if plan["next_action"] != "select_capable_session":
        return "pass"
    if mode_ == "enforce" and (not plan["explicit"] or explicit_mode_ == "enforce"):
        return "refuse"
    return "warn"


def problem(plan: dict) -> str:
    """사람이 읽을 한 줄: 어느 수신 세션에 무엇이 부족한지 (그룹 주소면 부족한 수신자 모두)."""
    if plan["group_handoff"] and not plan["lacking"] and plan["enforcement"]["verdict"] == "refuse":
        return t("{address}: 그룹 주소 handoff 는 판정 뒤 들어온 세션도 받을 수 있음 — session: 으로 지정",
                 address=plan["address"])
    who = ", ".join(s[:8] for s in plan["lacking"]) or (plan["address"] if plan["recipients"] else t("받을 세션 없음"))
    return t("{target} 에 필요 능력 부족: {caps}", target=who, caps=", ".join(plan["missing"]) or "-")


def supported_somewhere(capability: str) -> bool:
    """어느 (엔진, 전달 방식) 선언이라도 이 능력을 지원한다고 근거를 갖고 있는지."""
    return any(c.get(capability, ("",))[0] == "supported" for c in _DECLARED.values())


def _new_session_covers(caps) -> bool:
    """--to new (기본 claude) 로 띄운 세션의 선언이 이 능력들을 모두 지원하는지."""
    table = declaration("claude", "claude-rewake")["capabilities"]
    return all(table[c]["status"] == "supported" for c in caps)


def alternatives_line(plan: dict) -> str:
    if plan["alternatives"]:
        return t("대안: {ids}", ids=", ".join(plan["alternative_refs"]))
    unsupported = [c for c in plan["missing"] if not supported_somewhere(c)]
    if unsupported:
        return t("{caps} 를 지원한다고 선언된 엔진·전달 방식이 없음", caps=", ".join(unsupported))
    if _new_session_covers(plan["missing"]):
        return t("능력 갖춘 열린 세션 없음 (새 세션은 --to new)")
    return t("능력 갖춘 열린 세션 없음")


def short_refs(conn, sids) -> list[str]:
    """send --to session: 에 그대로 쓸 수 있는 ID: 앞 8자가 기록된 다른 세션과 겹치지 않으면 8자, 겹치면 전체."""
    out = []
    for sid in sids:
        n = conn.execute("SELECT COUNT(*) FROM agent_session WHERE substr(session_id, 1, ?) = ?",
                         (store.SESSION_PREFIX_MIN, sid[:store.SESSION_PREFIX_MIN])).fetchone()[0]
        out.append(sid[:store.SESSION_PREFIX_MIN] if n == 1 else sid)
    return out


def dispatcher_notice(plan: dict, sender: str, mode_: str) -> str:
    return t("[능력 경고] {sender} → {address}: {problem} (capability_routing={mode}, 선언 {version}) · {alts}",
             sender=sender[:8], address=plan["address"], problem=problem(plan), mode=mode_,
             version=plan["declaration_version"], alts=alternatives_line(plan))


# ---------- send 강제: CLI(send --require)와 MCP(send require)가 같이 씀 ----------

REQUIRE_WITH_NEW = "--require 는 --to new 와 함께 못 씀 (아직 없는 세션은 능력을 판정할 수 없음)"
FOLD_SEC = 600  # 같은 발신자·주소·부족 능력·부족한 수신자의 dispatcher 경고는 이 안에서 한 건으로 (깨우기도 한 번)


def send_plan(conn, *, sender: str, kind: str, to_type: str, to_value: str | None, routed, required: list[str],
              refs=(), herdr=None) -> dict:
    """explain 과 강제가 같이 쓰는 판정. routed 는 mailbox.via_dispatcher 결과 (실제 주소), to_type·to_value 는 원래 주소."""
    rerouted = routed.to_type == "role" and to_type != "role"  # via_dispatcher 가 dispatcher 경유로 바꾼 경우만
    return explain(
        conn, sender=sender, kind=kind, to_type=routed.to_type, to_value=routed.to_value, required=required,
        now=time.time(), routed_from=(f"{to_type}:{to_value}" if to_value else to_type) if rerouted else None,
        notice=routed.notice, refs=refs, herdr=herdr)


def refusal(plan: dict) -> str | None:
    """enforce 판정이 거절이면 그 사유 한 줄, 아니면 None."""
    if plan["enforcement"]["verdict"] != "refuse":
        return None
    return problem(plan) + " · " + alternatives_line(plan) + f" (capability_routing={plan['enforcement']['mode']})"


def record_plan(conn, message_id: str, plan: dict) -> None:
    """보낸 메시지에 대해 판정한 수신자별 경로·요구 능력을 남김 (CLI·MCP 가 저장 직후 재판정한 plan).
    L4 가 실행할 때 같은 요구 능력으로 다시 판정하고, 제출 때 경로와 함께 receipt 의 근거로 씀."""
    now = time.time()
    conn.executemany(
        "INSERT OR REPLACE INTO engine_route (message_id, session_id, transport, adapter_version, required, decided_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [(message_id, r["session_id"], r["transport"], r["adapter_version"], json.dumps(sorted(plan["required"])), now)
         for r in plan["recipients"]])


def warning_line(plan: dict) -> str:
    return t("경고: {problem} · {alts}", problem=problem(plan), alts=alternatives_line(plan))


def warn_dispatcher(conn, plan: dict, sender: str) -> None:
    """warn: dispatcher 가 따로 있으면 알림 (dispatcher 가 보낸 것이면 화면 경고로 충분).
    반복 알림은 아직 전달 안 된 앞 알림 본문의 횟수(×N)만 올림. 부족한 수신자가 바뀌었거나 앞 알림이 이미 전달됐으면 새 알림."""
    disp = mailbox._dispatcher(conn)
    if not disp or store.resolve_session(conn, sender) == disp:
        return
    now = time.time()
    # 묶음 키: 순서와 무관하게 (같은 능력을 다른 순서로 적어도 한 건)
    key = "capability-warning " + hashlib.sha256(json.dumps(
        [sender, plan["address"], sorted(plan["missing"]), sorted(plan["lacking"])]).encode()).hexdigest()[:16]
    body = dispatcher_notice(plan, sender, plan["enforcement"]["mode"])
    row = conn.execute("SELECT id, body FROM message WHERE sender = 'stoner' AND to_type = 'session' AND to_value = ? "
                       "AND subject = ? AND created_at >= ? "
                       "AND NOT EXISTS (SELECT 1 FROM delivery d WHERE d.message_id = message.id) "
                       "ORDER BY created_at DESC LIMIT 1",
                       (disp, key, now - FOLD_SEC)).fetchone()
    if row:
        count = int(m.group(1)) + 1 if (m := re.search(r" ×(\d+)$", row[1])) else 2
        conn.execute("UPDATE message SET body = ? WHERE id = ?", (f"{body} ×{count}", row[0]))
        return
    mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=disp, now=now, subject=key, body=body)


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
    transport = adapters.wake_transport(sid, agent, pid, waiter, until, prompted, now, herdr,
                                        in_herdr=store.session_in_herdr(conn, sid))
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
            notice: str | None = None, refs=()) -> dict:
    """send 미리보기. to_type·to_value 는 via_dispatcher 를 거친 실제 주소, routed_from 은 바뀌기 전 주소(경유일 때).
    refs 는 send 의 --ref (우편함이 event 를 handoff 로 바꾸는지 판정). 읽기만 함.
    enforcement 는 지금 설정으로 send 가 적용할 판정 (verdict 와 같은 함수).
    그룹 주소(agent·ticket·worktree·broadcast)는 실제로 받을 열린 세션 모두를 기준으로 판정함: 하나라도 부족하면 eligible 아님."""
    required = normalize(required)
    herdr = adapters.herdr_agents() if herdr is None else herdr
    explicit = None
    if to_type == "role":  # send 와 같이 역할을 맡은 세션으로
        row = conn.execute("SELECT session_id FROM session_role WHERE role = ?", (to_value,)).fetchone()
        if row:
            to_type, to_value = "session", row[0]
    if to_type == "session" and to_value:
        sid = store.resolve_session(conn, to_value)
        explicit = _session(conn, sid, required, now, herdr)
        # 우편함이 저장할 종류로 판정 (dispatcher 가 handoff 를 ref 로 단 event 는 handoff 로 저장됨)
        kind = mailbox._dispatcher_wake(conn, kind, sender, sid, refs, "normal")[0]
    open_ids = [r[0] for r in conn.execute(
        "SELECT session_id FROM agent_session WHERE ended_at IS NULL ORDER BY last_seen_at DESC, session_id")]
    recipients = [] if to_type in SESSIONLESS else [
        s for s in (_session(conn, sid, required, now, herdr) for sid in open_ids
                    if mailbox.addressed_to(conn, sid, sender, to_type, to_value)) if s]
    if explicit:
        target, lacking = explicit, ([] if explicit["eligible"] else [explicit])
    else:
        target = next((s for s in recipients if s["eligible"]), None)
        lacking = [s for s in recipients if not s["eligible"]] if required else []
    eligible = bool(target) and target["eligible"] and not lacking
    if lacking:
        missing = [c for c in required if any(c in s["missing"] for s in lacking)]
    elif target:
        missing = target["missing"]
    else:
        missing = list(required)
    excluded = {s["session_id"] for s in lacking} | _excluded(conn) | {sender}
    sessionless = to_type in SESSIONLESS
    explicit_addr = to_type == "session" and bool(to_value)
    group_handoff = bool(required) and kind == "handoff" and not explicit_addr and not sessionless
    # 대안: 요구를 채우는 열린 세션 (그룹 안의 적격 수신자 포함 — 명시 대상으로 고르면 그 세션만 받음).
    # 그룹 handoff 는 다 채워도 보여 줌 (enforce 는 session: 으로 고르게 함)
    alternatives = [] if (eligible and not group_handoff) or not required or sessionless else [
        sid for sid in open_ids if sid not in excluded
        and (s := _session(conn, sid, required, now, herdr)) and s["eligible"]]
    if sessionless:
        # 채널·사람·agentnet 주소는 작업 세션을 고르지 않음: 요구 능력은 해당 없음
        missing, eligible = [], False
        action = "not_applicable" if required else "send"
    elif eligible:
        action = "send"
    elif kind == "event" and (explicit["open"] if explicit else bool(recipients)):
        # 정보성 메시지는 열린 수신자의 수동 우편함으로도 받을 수 있음 (다음 활동 때 hook-inject·inbox)
        action = "send_passive"
    else:
        action = "select_capable_session"
    plan = {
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
        "alternative_refs": short_refs(conn, alternatives),  # --to session: 에 그대로 쓸 수 있는 ID
        "lacking": [s["session_id"] for s in lacking] if not sessionless else [],
        "next_action": action,
        # 큐에 들어간 것(accepted·codex queue 성공)은 작업자가 이어 받았다는 확인이 아님 — 수신은 ack 로만
        "receipt": "ack",
        # 명시 대상(session:, 세션을 맡은 role:) — capability_routing_explicit 로 따로 다룸
        "explicit": explicit_addr,
        # 요구 능력을 단 handoff 를 그룹 주소(agent·ticket·worktree·broadcast)로: 받는 세션이 읽는 때 정해짐
        "group_handoff": group_handoff,
    }
    modes = mode(conn), explicit_mode(conn)
    plan["enforcement"] = {"mode": modes[0], "explicit_mode": modes[1], "verdict": verdict(plan, *modes)}
    return plan
