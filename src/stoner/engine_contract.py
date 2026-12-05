"""L4 · 엔진 어댑터 계약 v1 (in-process). 설계: docs/design/l4.md, 규격: docs/spec/engine-adapter-v1.md

- 네 연산: wake·ask·resume 은 core → 어댑터, report 는 어댑터 → core. 봉투(Envelope)에는 계약 버전·request ID·연산·
  대상 세션·assignment epoch(선택)·deadline·참조(ref)만 — 실행할 명령·자격 증명은 넣지 않음
- 결과 8가지: accepted·delivered·acknowledged·unsupported·stale_target·timeout·retryable_failure·permanent_failure.
  receipt 는 effect(none·occurred·unknown)를 함께 남김. legacy fallback 은 effect=none 이 확인된 실패에서만 (may_fallback)
- 중복 제거 키는 (어댑터 identity, 연산, request ID). 같은 키를 다시 보내면 기록된 receipt 를 돌려주고 어댑터를 다시 부르지 않음.
  애매한 timeout 뒤에는 늦게 온 receipt → 어댑터 reconcile 순서로 맞춰 본 뒤 효과가 없었다고 확인될 때만 다시 시도
- 대상·epoch 판정, 만료, 가림, 재시도, 상태 전이는 core 가 맡음. 어댑터가 보고한 상태나 보여 준 질문은 권한을 만들지 않음
  (report 에 승인·허용 칸이 있으면 거절). 어댑터는 등록 때 받은 token 으로만 report 할 수 있고, 선언한 세션·M8 능력 안에서만
- 지금은 실제 전달 경로(adapters.push·hook·codex queue)에 연결하지 않음. 기록은 Core 인스턴스 메모리에 둠 (DB 표 없음).
  기존 Claude/Codex 경로는 shadow_wake 로 해석·렌더링만 비교함 — 깨우기·입력·전달 표시를 하지 않음. 활성화는 다음 단계
"""
from __future__ import annotations

import secrets
import sqlite3
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

from stoner import adapters, engine_capabilities, mailbox, store

CONTRACT = "stoner-engine/1"
SUPPORTED_CONTRACTS = (CONTRACT,)

OPERATIONS = ("wake", "ask", "resume", "report")
OUTCOMES = ("accepted", "delivered", "acknowledged", "unsupported", "stale_target",
            "timeout", "retryable_failure", "permanent_failure")
EFFECTS = ("none", "occurred", "unknown")

# core → 어댑터 연산이 요구하는 M8 능력 (engine_capabilities.OPERATIONS 의 역방향)
REQUIRED = {"wake": "wake@idle", "ask": "ask.present", "resume": "resume@exited"}
# report 종류별 요구 능력. progress·receipt 는 능력 없이 받음 (관찰이 아니라 자기 요청의 결과)
OBSERVES = {"permission": "observe.permission", "question": "observe.question"}
REPORT_TYPES = ("progress", "receipt", *OBSERVES)
# 어댑터가 권한을 만들려는 칸. report 에 있으면 통째로 거절함
AUTHORITY_KEYS = frozenset({"decision", "approved", "approve", "grant", "granted", "allow", "allowed", "verdict"})
# receipt 에 남기는 오류는 이 코드만 (어댑터가 준 메시지·명령·경로는 남기지 않음)
ERRORS = frozenset({"unknown_version", "malformed", "unauthenticated", "undeclared_session", "stale_target",
                    "unsupported_capability", "deadline", "disconnected", "adapter_error", "unknown_request",
                    "authority_not_accepted", "not_recipient"})
EVIDENCE_MAX = 200


def capability_for(operation: str) -> tuple[str, ...]:
    """연산에 대응하는 M8 능력들 (report 는 관찰 능력 둘)."""
    if operation == "report":
        return tuple(OBSERVES.values())
    return (REQUIRED[operation],) if operation in REQUIRED else ()


# ---------- 봉투·receipt ----------

@dataclass(frozen=True)
class Envelope:
    contract: str
    request_id: str
    operation: str
    session: str
    ref: dict = field(default_factory=dict)  # wake {"messages": [...]}, ask {"request": id}, resume {"checkpoint": id}
    epoch: int | None = None
    deadline: float | None = None  # epoch 초. 지났으면 core 가 부르지 않음

    def to_dict(self) -> dict:
        return {"contract": self.contract, "request_id": self.request_id, "operation": self.operation,
                "session": self.session, "epoch": self.epoch, "deadline": self.deadline, "ref": dict(self.ref)}

    @classmethod
    def from_dict(cls, d: dict) -> Envelope:
        return cls(contract=str(d.get("contract")), request_id=str(d.get("request_id")),
                   operation=str(d.get("operation")), session=str(d.get("session")), ref=dict(d.get("ref") or {}),
                   epoch=d.get("epoch"), deadline=d.get("deadline"))


@dataclass(frozen=True)
class Receipt:
    adapter: str
    operation: str
    request_id: str
    session: str
    outcome: str
    effect: str = "none"
    epoch: int | None = None
    error: str | None = None  # ERRORS 중 하나
    evidence: str | None = None  # 가린 뒤 짧게 자른 어댑터 근거
    resulting_session: str | None = None  # resume 결과 세션
    late: bool = False  # timeout 뒤에 온 receipt 로 맞춘 결과
    at: float | None = None
    contract: str = CONTRACT

    def to_dict(self) -> dict:
        return asdict(self)


# ---------- 어댑터가 쓰는 예외 ----------

class DeadlineExceeded(Exception):
    """deadline 안에 결과를 모름 (효과가 났는지 모름)."""


class Disconnected(Exception):
    """연결이 끊김. effect: 끊기기 전 효과가 났는지 — none(전)·occurred(후)·unknown."""

    def __init__(self, effect: str = "unknown"):
        super().__init__(effect)
        self.effect = effect if effect in EFFECTS else "unknown"


class RetryableError(Exception):
    """효과 없이 실패, 다시 시도해도 됨."""


class PermanentError(Exception):
    """효과 없이 실패, 다시 시도해도 같음. code 는 ERRORS 중 하나여야 남음 (아니면 adapter_error)."""

    def __init__(self, code: str = "adapter_error"):
        super().__init__(code)
        self.code = code


class Adapter(Protocol):
    identity: str

    def sessions(self) -> set[str]: ...

    def declaration(self) -> dict: ...  # engine_capabilities.declaration 과 같은 모양

    # 지원하는 연산만 구현: wake(envelope)·ask(envelope)·resume(envelope) → {"outcome": accepted|delivered, ...}
    # 선택: reconcile(request_id) → "none"|"occurred"|"unknown"


def declaration_for(adapter_version: str, statuses: dict[str, str], *, engine: str = "generic",
                    transport: str | None = None, evidence: dict[str, str] | None = None) -> dict:
    """제3자 어댑터용 M8 모양 선언. 주지 않은 능력은 unknown."""
    evidence = evidence or {}
    return {
        "version": engine_capabilities.DECLARATION_VERSION,
        "engine": engine,
        "transport": transport,
        "adapter_version": adapter_version,
        "capabilities": {
            name: {"operation": op, "status": statuses.get(name, "unknown"), "evidence": evidence.get(name)}
            for name, op in engine_capabilities.OPERATIONS.items()
        },
    }


def _scrub(text: Any) -> str | None:
    if text is None:
        return None
    from stoner.incident import scrub
    return scrub(str(text))[:EVIDENCE_MAX]


Target = tuple[str, "int | None"]  # (지금 이어지는 세션 ID, 지금 epoch 또는 None)


class Sink(Protocol):
    def delivered(self, session: str, message_ids: list[str], adapter: str, now: float) -> None: ...

    def acked(self, message_id: str, session: str, state: str | None, now: float) -> None: ...


class NotRecipient(ValueError):
    pass


# ---------- core ----------

class Core:
    """계약 판정과 receipt 기록. targets(session) → (지금 세션, 지금 epoch) 또는 None(없음·끝남)."""

    def __init__(self, targets: Callable[[str], Target | None], *, clock: Callable[[], float] = time.time,
                 sink: Sink | None = None):
        self.targets, self.clock, self.sink = targets, clock, sink
        self.adapters: dict[str, Adapter] = {}
        self._tokens: dict[str, str] = {}
        self.ledger: dict[tuple[str, str, str], Receipt] = {}

    def register(self, adapter: Adapter) -> str:
        """어댑터 등록. report 에 쓸 local token 을 돌려줌 (다시 등록하면 새 token)."""
        token = secrets.token_hex(16)
        self.adapters[adapter.identity] = adapter
        self._tokens[adapter.identity] = token
        return token

    def may_fallback(self, receipt: Receipt) -> bool:
        """legacy 경로로 넘어가도 되는지: 어댑터가 효과가 없었다고 확인한 실패만."""
        return receipt.effect == "none" and receipt.outcome in ("unsupported", "retryable_failure",
                                                                 "permanent_failure")

    # --- 판정 도우미 ---

    def _receipt(self, adapter: str, operation: str, request_id: str, session: str, outcome: str, *,
                 epoch=None, effect="none", error=None, evidence=None, resulting_session=None, late=False) -> Receipt:
        assert outcome in OUTCOMES and effect in EFFECTS and (error is None or error in ERRORS)
        return Receipt(adapter=adapter, operation=operation, request_id=request_id, session=session,
                       outcome=outcome, effect=effect, epoch=epoch, error=error, evidence=_scrub(evidence),
                       resulting_session=resulting_session, late=late, at=self.clock())

    def _supports(self, adapter: Adapter, capability: str) -> bool:
        caps = (adapter.declaration() or {}).get("capabilities") or {}
        return (caps.get(capability) or {}).get("status") == "supported"

    def _stale(self, session: str, epoch) -> bool:
        cur = self.targets(session)
        return cur is None or cur[0] != session or (epoch is not None and cur[1] is not None and epoch != cur[1])

    # --- core → 어댑터 ---

    def send(self, adapter_id: str, env: Envelope) -> Receipt:
        def fail(outcome, error, effect="none"):
            return self._receipt(adapter_id, env.operation, env.request_id, env.session, outcome,
                                 epoch=env.epoch, effect=effect, error=error)

        adapter = self.adapters.get(adapter_id)
        if adapter is None:
            return fail("permanent_failure", "unauthenticated")
        if env.contract not in SUPPORTED_CONTRACTS:
            return fail("permanent_failure", "unknown_version")
        if env.operation not in REQUIRED or not env.request_id or not isinstance(env.ref, dict):
            return fail("permanent_failure", "malformed")
        if env.session not in adapter.sessions():
            return fail("permanent_failure", "undeclared_session")
        key = (adapter_id, env.operation, env.request_id)
        prior = self.ledger.get(key)
        if prior is not None and prior.outcome != "timeout":
            return prior  # 같은 요청: 기록 그대로, 효과 다시 내지 않음
        if prior is not None and prior.effect != "none":
            # 애매한 timeout 이고 늦은 receipt 도 없음 → 다시 하기 전에 어댑터에게 맞춰 봄
            reconcile = getattr(adapter, "reconcile", None)
            answer = reconcile(env.request_id) if reconcile else "unknown"
            if answer == "occurred":
                done = self._receipt(adapter_id, env.operation, env.request_id, env.session, "delivered",
                                     epoch=env.epoch, effect="occurred", evidence="reconciled")
                self.ledger[key] = done
                return done
            if answer != "none":
                return prior
        if self._stale(env.session, env.epoch):
            return fail("stale_target", "stale_target")
        if not self._supports(adapter, REQUIRED[env.operation]):
            return fail("unsupported", "unsupported_capability")
        call = getattr(adapter, env.operation, None)
        if call is None:
            return fail("permanent_failure", "malformed")
        if env.deadline is not None and self.clock() >= env.deadline:
            self.ledger[key] = r = fail("timeout", "deadline")
            return r
        try:
            result = call(env)
        except DeadlineExceeded:
            r = fail("timeout", "deadline", effect="unknown")
        except Disconnected as e:
            if e.effect == "occurred":
                r = self._receipt(adapter_id, env.operation, env.request_id, env.session, "delivered",
                                  epoch=env.epoch, effect="occurred", evidence="disconnected after effect")
            elif e.effect == "none":
                r = fail("retryable_failure", "disconnected")
            else:
                r = fail("timeout", "disconnected", effect="unknown")
        except RetryableError:
            r = fail("retryable_failure", "adapter_error")
        except PermanentError as e:
            r = fail("permanent_failure", e.code if e.code in ERRORS else "adapter_error")
        except Exception:  # 어댑터 오류 메시지는 남기지 않음 (명령·토큰·경로가 들어 있을 수 있음)
            r = fail("permanent_failure", "adapter_error", effect="unknown")
        else:
            outcome = (result or {}).get("outcome")
            if outcome not in ("accepted", "delivered"):
                r = fail("permanent_failure", "malformed", effect="unknown")
            else:
                resulting = (result.get("resulting_session") or env.session) if env.operation == "resume" else None
                r = self._receipt(adapter_id, env.operation, env.request_id, env.session, outcome, epoch=env.epoch,
                                  effect="occurred", evidence=result.get("evidence"), resulting_session=resulting)
                if outcome == "delivered" and env.operation == "wake" and self.sink:
                    self.sink.delivered(env.session, list(env.ref.get("messages") or []), adapter_id, self.clock())
        self.ledger[key] = r
        return r

    # --- 어댑터 → core ---

    def report(self, adapter_id: str, token: str, session: str, event: dict) -> Receipt:
        event = dict(event or {})
        rid = str(event.get("request_id") or event.get("message_id") or f"report:{secrets.token_hex(4)}")

        def fail(outcome, error):
            return self._receipt(adapter_id, "report", rid, session, outcome, epoch=event.get("epoch"), error=error)

        expected = self._tokens.get(adapter_id)
        if expected is None or not isinstance(token, str) or not secrets.compare_digest(expected, token):
            return fail("permanent_failure", "unauthenticated")
        adapter = self.adapters[adapter_id]
        if event.get("contract") not in SUPPORTED_CONTRACTS:
            return fail("permanent_failure", "unknown_version")
        if AUTHORITY_KEYS & set(event):
            return fail("permanent_failure", "authority_not_accepted")
        kind = event.get("type")
        if kind not in REPORT_TYPES:
            return fail("permanent_failure", "malformed")
        if session not in adapter.sessions():
            return fail("permanent_failure", "undeclared_session")
        if self._stale(session, event.get("epoch")):
            return fail("stale_target", "stale_target")
        if kind in OBSERVES and not self._supports(adapter, OBSERVES[kind]):
            return self._receipt(adapter_id, "report", rid, session, "unsupported", error="unsupported_capability")
        if kind == "receipt" and event.get("request_id"):
            key = (adapter_id, str(event.get("operation")), str(event["request_id"]))
            prior = self.ledger.get(key)
            if prior is None or prior.session != session:
                return fail("permanent_failure", "unknown_request")
            if self._stale(prior.session, prior.epoch):
                return fail("stale_target", "stale_target")
            if prior.outcome == "acknowledged":
                return prior  # 같은 receipt 를 다시 보냄
            done = self._receipt(adapter_id, prior.operation, prior.request_id, session, "acknowledged",
                                 epoch=prior.epoch, effect="occurred", evidence=event.get("evidence"),
                                 resulting_session=prior.resulting_session, late=prior.outcome == "timeout")
            self.ledger[key] = done
            return done
        if kind == "receipt" and event.get("message_id"):
            if self.sink is None:
                return fail("permanent_failure", "unknown_request")
            from stoner import assignment
            try:
                self.sink.acked(str(event["message_id"]), session, event.get("state"), self.clock())
            except NotRecipient:
                return fail("permanent_failure", "not_recipient")
            except assignment.Stale:  # 지난 epoch 의 ACK: 아무것도 안 바뀜
                return fail("stale_target", "stale_target")
            except ValueError:  # 모르는 상태
                return fail("permanent_failure", "malformed")
        return self._receipt(adapter_id, "report", rid, session, "acknowledged", epoch=event.get("epoch"),
                             effect="occurred", evidence=event.get("evidence"))


# ---------- 참조 fake 어댑터 ----------

_ALL = {name: "supported" for name in engine_capabilities.CAPABILITIES}


class FakeAdapter:
    """참조 어댑터. script[(연산, request ID)] 에 예외나 결과 dict 를 넣으면 그대로 냄. reconciled[request ID] 는 reconcile 답."""

    def __init__(self, identity: str, *, sessions: set[str], capabilities: dict[str, str] | None = None):
        self.identity = identity
        self._sessions = set(sessions)
        self._caps = dict(_ALL if capabilities is None else capabilities)
        self.script: dict[tuple[str, str], Any] = {}
        self.reconciled: dict[str, str] = {}
        self.calls: list[Envelope] = []

    def sessions(self) -> set[str]:
        return set(self._sessions)

    def declaration(self) -> dict:
        return declaration_for(self.identity, self._caps, evidence={c: "tests/test_engine_contract.py" for c in self._caps})

    def reconcile(self, request_id: str) -> str:
        return self.reconciled.get(request_id, "unknown")

    def _do(self, env: Envelope) -> dict:
        self.calls.append(env)  # 어댑터까지 온 시도 (예외로 끝나도)
        step = self.script.get((env.operation, env.request_id))
        if isinstance(step, BaseException):
            raise step
        if isinstance(step, dict):
            return step
        out = {"outcome": "delivered", "evidence": f"fake {env.operation}"}
        if env.operation == "resume":
            out["resulting_session"] = env.session
        return out

    wake = ask = resume = _do


# ---------- DB 쪽 연결 (core 가 대상·상태 전이를 맡음) ----------

def db_targets(conn: sqlite3.Connection) -> Callable[[str], Target | None]:
    """agent_session·assignment 로 지금 대상과 epoch. 합쳐진 세션은 이어지는 세션으로, 끝난 세션은 None."""
    def resolve(session: str) -> Target | None:
        cur = store.resolve_session(conn, session)
        row = conn.execute("SELECT ended_at FROM agent_session WHERE session_id = ?", (cur,)).fetchone()
        if not row or row[0] is not None:
            return None
        epoch = conn.execute("SELECT MAX(epoch) FROM assignment WHERE session_id = ? AND ended_at IS NULL",
                             (cur,)).fetchone()[0]
        return cur, epoch
    return resolve


class MailboxSink:
    """전달·ACK 를 기존 우편함 기록으로 (mark_delivered·ack 의 epoch 확인·할 일 갱신을 그대로 씀)."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def delivered(self, session: str, message_ids: list[str], adapter: str, now: float) -> None:
        with self.conn:
            mailbox.mark_delivered(self.conn, message_ids, session, adapter, now)

    def acked(self, message_id: str, session: str, state: str | None, now: float) -> None:
        row = self.conn.execute("SELECT to_value FROM message WHERE id = ? AND to_type = 'session'",
                                (message_id,)).fetchone()
        if not row or store.resolve_session(self.conn, row[0]) != store.resolve_session(self.conn, session):
            raise NotRecipient(message_id)
        with self.conn:
            mailbox.ack(self.conn, message_id, session, now, state)


# ---------- shadow: 기존 경로의 순수 해석·렌더링 ----------

def shadow_wake(conn: sqlite3.Connection, session_id: str, now: float, herdr) -> dict | None:
    """push 가 지금 이 세션을 깨운다면 쓸 방식·문구와 그에 해당하는 v1 wake 봉투. 깨울 메시지가 없으면 None.
    전송·전달 표시·대기자 변경 없음 (wake_route 와 pending_notice 만 부름)."""
    row = conn.execute("SELECT agent, pid, waiter_token, waiter_until, last_prompt_at FROM agent_session "
                       "WHERE session_id = ? AND ended_at IS NULL", (session_id,)).fetchone()
    if not row:
        return None
    agent, pid, waiter, until, prompted = row
    pending = [m for m in mailbox.pending_for(conn, session_id, now) if mailbox.wake_eligible(m)]
    if not pending:
        return None
    route = adapters.wake_route(session_id, agent, pid, waiter, until, prompted, now, herdr)
    ids = [m.id for m in pending]
    epoch = db_targets(conn)(session_id)
    env = Envelope(contract=CONTRACT, request_id="shadow:" + ",".join(ids), operation="wake", session=session_id,
                   ref={"messages": ids}, epoch=epoch[1] if epoch else None)
    return {"transport": route.transport, "alive": route.alive, "notice": adapters.pending_notice(conn, session_id, pending),
            "envelope": env.to_dict()}
