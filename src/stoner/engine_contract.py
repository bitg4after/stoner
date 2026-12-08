"""L4 · 엔진 어댑터 계약 v1 (in-process). 설계: docs/design/l4.md, 규격: docs/spec/engine-adapter-v1.md

- 네 연산: wake·ask·resume 은 core → 어댑터, report 는 어댑터 → core. 봉투(Envelope)에는 계약 버전·request ID·연산·
  대상 세션·할 일(task)과 그 assignment epoch(선택)·deadline·참조(ref)만 — 실행할 명령·자격 증명은 넣지 않음
- 결과 8가지: accepted·delivered·acknowledged·unsupported·stale_target·timeout·retryable_failure·permanent_failure.
  receipt 는 effect(none·occurred·unknown)를 함께 남김. legacy fallback 은 효과 없음이 확인된 허용 사유(FALLBACK)에서만,
  그것도 요청마다 한 호출자만 (claim_fallback)
- 중복 제거 키는 (어댑터 identity, 연산, request ID). 어댑터를 부르기 전에 원장에 '진행 중'(timeout·unknown·in_flight)을
  먼저 예약하므로 같은 프로세스의 동시 요청도, 다른 연결·재시작 뒤의 같은 요청도 어댑터를 두 번 부르지 않음.
  같은 키에 다른 봉투가 오면 request_conflict. 애매한 기록(진행 중으로 남은 예약 포함)은 어댑터 reconcile 로 맞춰 본 뒤
  효과 없음이 확인될 때만 다시 시도
- 원장: 기본은 메모리(MemoryLedger), 활성화 경로는 DB(DbLedger: engine_receipt·engine_event)
- 확인된 wake 는 처음 요청의 메시지 ID 로 우편함에 한 번 반영. 반영은 쓰기 트랜잭션 안에서 대상·epoch 를 다시 확인하고,
  그새 바뀌었으면 효과 기록은 남기되(stale_target·occurred) 우편함은 건드리지 않음
- report 의 receipt 이벤트는 이벤트 ID(없으면 수신 세션+메시지 ID+상태)로 중복 제거하고, 이벤트 ID 는 수신 세션·메시지·
  상태에 묶임. handoff 상태는 앞으로만 감 (늦게 온 accepted 가 working 을 되돌리지 않음 — out_of_order)
- epoch 는 할 일(task)마다 판정함. resume 은 끝난 세션이 대상이므로 targets.for_resume 으로 판정
- 대상·epoch 판정, 만료, 가림, 재시도, 상태 전이는 core 가 맡음. 어댑터가 보고한 상태나 보여 준 질문은 권한을 만들지 않음
- 활성화(기본 off): 전달 방식별 설정(TARGETS)이 사람이 터미널에서 승인한 on 일 때만 adapters.push 가 그 방식을
  이 계약으로 보냄 (deliver). off 면 기존 경로 그대로
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, MutableMapping
from dataclasses import asdict, dataclass, field, fields, replace
from typing import Any, Protocol

from stoner import adapters, engine_capabilities, i18n, mailbox, proc, store

CONTRACT = "stoner-engine/1"
SUPPORTED_CONTRACTS = (CONTRACT,)

OPERATIONS = ("wake", "ask", "resume", "report")
OUTCOMES = ("accepted", "delivered", "acknowledged", "unsupported", "stale_target",
            "timeout", "retryable_failure", "permanent_failure")
EFFECTS = ("none", "occurred", "unknown")

# core → 어댑터 연산이 요구하는 M8 능력 (engine_capabilities.OPERATIONS 의 역방향)
REQUIRED = {"wake": "wake@idle", "ask": "ask.present", "resume": "resume@exited"}
# 연산별 ref 필수 칸
REF_FIELDS = {"wake": "messages", "ask": "request", "resume": "checkpoint"}
# report 종류별 요구 능력. progress·receipt 는 능력 없이 받음 (관찰이 아니라 자기 요청의 결과)
OBSERVES = {"permission": "observe.permission", "question": "observe.question"}
REPORT_TYPES = ("progress", "receipt", *OBSERVES)
# 어댑터가 권한을 만들려는 칸. report 에 있으면 통째로 거절함
AUTHORITY_KEYS = frozenset({"decision", "approved", "approve", "grant", "granted", "allow", "allowed", "verdict"})
# receipt 에 남기는 오류는 이 코드만 (어댑터가 준 메시지·명령·경로는 남기지 않음)
ERRORS = frozenset({"unknown_version", "malformed", "unauthenticated", "undeclared_session", "stale_target",
                    "unsupported_capability", "deadline", "disconnected", "adapter_error", "unknown_request",
                    "authority_not_accepted", "not_recipient", "out_of_order", "in_flight", "request_conflict",
                    "route_mismatch"})
# legacy 로 넘어가도 되는 (결과, 오류). 효과 없음이 확인돼야 하고(effect=none), 계약 거절(형식·버전·인증·세션·대상·충돌)은
# 넣지 않음. route_mismatch 는 M8 이 판정한 경로가 legacy 쪽이라는 뜻이라 넣음
FALLBACK = frozenset({("unsupported", "unsupported_capability"), ("retryable_failure", "disconnected"),
                      ("retryable_failure", "adapter_error"), ("permanent_failure", "adapter_error"),
                      ("permanent_failure", "route_mismatch")})
FINISHED = frozenset({"completed", "failed", "declined"})  # 되돌리지 않는 handoff 상태
STATE_RANK = {"submitted": 0, "accepted": 1, "working": 2, **{s: 3 for s in FINISHED}}  # handoff 상태는 앞으로만
EVIDENCE_MAX = 200
WAIT_LIMIT = 30.0  # 다른 스레드가 진행 중인 같은 요청을 deadline 없이 기다리는 최대 초


def capability_for(operation: str) -> tuple[str, ...]:
    """연산에 대응하는 M8 능력들 (report 는 관찰 능력 둘)."""
    if operation == "report":
        return tuple(OBSERVES.values())
    return (REQUIRED[operation],) if operation in REQUIRED else ()


def _text(v: Any) -> str:
    """문자열만 그대로, 아니면 빈 문자열 (None 이 "None" 이 되지 않게 — 빈 값은 malformed 로 걸림)."""
    return v if isinstance(v, str) else ""


def _int_or_none(v: Any) -> bool:
    return v is None or (isinstance(v, int) and not isinstance(v, bool))


# ---------- 봉투·receipt ----------

@dataclass(frozen=True)
class Envelope:
    contract: str
    request_id: str
    operation: str
    session: str
    ref: dict = field(default_factory=dict)  # wake {"messages": [...]}, ask {"request": id}, resume {"checkpoint": id}
    epoch: int | None = None  # task 의 assignment epoch. 주면 task 도 있어야 함
    deadline: float | None = None  # epoch 초. 지났으면 core 가 부르지 않음
    task: int | None = None

    def to_dict(self) -> dict:
        return {"contract": self.contract, "request_id": self.request_id, "operation": self.operation,
                "session": self.session, "task": self.task, "epoch": self.epoch, "deadline": self.deadline,
                "ref": dict(self.ref) if isinstance(self.ref, dict) else self.ref}

    @classmethod
    def from_dict(cls, d: dict) -> Envelope:
        """문자열화하지 않음: 빠졌거나 문자열이 아닌 ID 는 빈 값, dict 가 아닌 ref 는 그대로 → send 가 malformed."""
        d = d if isinstance(d, dict) else {}
        ref = d.get("ref")
        return cls(contract=_text(d.get("contract")), request_id=_text(d.get("request_id")),
                   operation=_text(d.get("operation")), session=_text(d.get("session")),
                   ref=dict(ref) if isinstance(ref, dict) else ({} if ref is None else ref),
                   epoch=d.get("epoch"), deadline=d.get("deadline"), task=d.get("task"))

    def well_formed(self) -> bool:
        """연산·ID·자료형·연산별 ref 를 검사 (어댑터를 부르기 전)."""
        if self.operation not in REQUIRED or not (_text(self.request_id) and _text(self.session)):
            return False
        if not _int_or_none(self.task) or not _int_or_none(self.epoch) or (self.epoch is not None and self.task is None):
            return False
        if self.deadline is not None and (isinstance(self.deadline, bool)
                                          or not isinstance(self.deadline, (int, float))):
            return False
        if not isinstance(self.ref, dict):
            return False
        want = self.ref.get(REF_FIELDS[self.operation])
        if self.operation == "wake":
            return isinstance(want, list) and bool(want) and all(_text(m) for m in want)
        return bool(_text(want))

    def fingerprint(self) -> str:
        """같은 요청인지 (deadline 은 재시도마다 달라도 됨)."""
        return json.dumps([self.operation, self.session, self.task, self.epoch, self.ref], sort_keys=True)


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
    resulting_session: str | None = None  # resume 으로 이어진 세션 (모르면 None)
    late: bool = False  # timeout 뒤에 온 receipt 로 맞춘 결과
    at: float | None = None
    task: int | None = None
    contract: str = CONTRACT

    def to_dict(self) -> dict:
        return asdict(self)


_RECEIPT_FIELDS = {f.name for f in fields(Receipt)}


def _load(text: str) -> Receipt:
    return Receipt(**{k: v for k, v in json.loads(text).items() if k in _RECEIPT_FIELDS})


def _load_row(text, key, session: str | None = None) -> Receipt:
    """원장 줄의 receipt. 읽을 수 없으면(깨진 JSON·필수 칸 없음) 효과 모름으로 봄 — 다시 보내지 않고, 전달 기록으로만 끝남."""
    try:
        return _load(text)
    except (ValueError, TypeError, AttributeError):
        return Receipt(adapter=key[0], operation=key[1], request_id=key[2], session=session or "", outcome="timeout",
                       effect="unknown", error="malformed")


def _ids(text) -> list[str]:
    """원장 줄의 메시지 ID 목록 (receipt 와 따로 읽음). 읽을 수 없으면 빈 목록."""
    try:
        value = json.loads(text or "[]")
    except (ValueError, TypeError):
        return []
    return [str(m) for m in value if isinstance(m, str) and m] if isinstance(value, list) else []


def _messages(env: Envelope) -> list[str]:
    return [str(m) for m in (env.ref.get("messages") or [])] if env.operation == "wake" else []


_RID = re.compile(r"(push|shadow):(.+):([0-9a-f]{16})(?:#(\d+))?")


def _rid_session(request_id: str) -> str | None:
    """push_request_id 모양("push:<세션>:<해시>[#n]")의 세션 부분. 모양이 다르면 None."""
    m = _RID.fullmatch(request_id or "")
    return m.group(2) if m else None


def _owner_start(owner: str) -> str:
    """점유자("pid:토큰@시작")의 프로세스 시작 시각. 이전 빌드가 쓴 "pid:토큰" 이면 빈 문자열."""
    return str(owner).partition(":")[2].partition("@")[2]


def _owner_pid(owner: str) -> int | None:
    try:
        pid = int(str(owner).split(":", 1)[0])
    except ValueError:
        return None
    return pid if pid > 0 else None


def _holder_state(owner: str) -> str:
    """fallback 점유자("pid:토큰@시작", 이전 빌드는 "pid:토큰")의 프로세스: dead · alive · unverified.
    시작 시각은 첫 콜론 뒤에 둠: 첫 콜론 앞을 정수 pid 로 읽는 이전 빌드(되돌림·업그레이드 중 작업자)도 같은 pid 를 읽음.
    - dead: 모양이 다름, pid 가 없음, 끝났는데 회수 전(좀비), 적힌 시작 시각과 지금 시작 시각이 다름(pid 재사용)
    - alive: pid 가 있고 적힌 시작 시각과 지금 시작 시각이 같음 (같은 프로세스가 확실함)
    - unverified: pid 는 있으나 시작 시각을 대조할 수 없음 (이전 빌드 점유자, 또는 지금 시작 시각을 못 읽음)"""
    pid = _owner_pid(owner)
    if pid is None:
        return "dead"
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return "dead"
    except PermissionError:
        pass
    if proc.zombie(pid):
        return "dead"
    started = _owner_start(owner)
    now_started = proc.start_id(pid) if started else None
    if not started or now_started is None:
        return "unverified"
    return "alive" if now_started == started else "dead"


def _holder_alive(owner: str) -> bool:
    """점유자가 죽은 것이 확실하지 않은지 (claimed 점유의 무효화 판정 — lease 와 함께 씀)."""
    return _holder_state(owner) != "dead"


def _sending_live(owner: str | None, until: float | None, now: float) -> bool:
    """sending 점유를 맡은 호출이 아직 결과를 낼 수 있다고 보고 기다릴지.
    - 같은 프로세스가 확실히 살아 있으면(alive) lease 를 넘겨도 SENDING_CAP 까지: 명령이 lease 를 넘겨 늦게 성공해도 그
      결과가 기록되므로, 그 사이 다른 push 가 unknown 으로 바꾸거나 hook 이 같은 메시지를 보여 주면 두 번 알림.
      상한을 넘기면 멈춘 것으로 보고 unknown (hook 전달로 넘김; 그 뒤 늦은 결과는 finish_next 가 그대로 기록).
    - 확인할 수 없으면(unverified: 이전 빌드 점유자·시작 시각 못 읽음) 이전처럼 lease 안에서만.
    - 죽었으면(좀비·pid 재사용 포함) 바로 아님."""
    if not owner or until is None:
        return False
    state = _holder_state(owner)
    if state == "dead":
        return False
    return now < until + (SENDING_CAP if state == "alive" else 0)


def may_fallback(receipt: Receipt) -> bool:
    """legacy 경로로 넘어가도 되는 결과인지: 효과 없음이 확인된 허용 사유만."""
    return receipt.effect == "none" and (receipt.outcome, receipt.error) in FALLBACK


def phase(r: Receipt | None) -> str:
    """원장 기록의 상태 (전이표: docs/spec/engine-adapter-v1.md 'Receipt states').
    none(기록 없음) · in_flight(콜백 중이거나 끝을 모르는 예약) · no_effect(효과 없음 확인) · unknown(효과 모름) ·
    occurred(accepted·delivered) · stale(효과는 났지만 대상이 바뀜) · acknowledged(끝)"""
    if r is None:
        return "none"
    if r.error == "in_flight":
        return "in_flight"
    if r.effect == "none":
        return "no_effect"
    if r.outcome == "acknowledged":
        return "acknowledged"
    if r.effect == "unknown":
        return "unknown"
    if r.outcome == "stale_target":
        return "stale"
    return "occurred"


RECEIPT_FROM = frozenset({"in_flight", "unknown", "occurred"})


def _open(r: Receipt, reflected: bool) -> bool:
    """끝나지 않은 요청: 효과를 모르거나, 확인된 wake 인데 우편함 반영이 안 됨."""
    return phase(r) in ("in_flight", "unknown") or (
        r.operation == "wake" and r.effect == "occurred" and r.outcome in ("delivered", "acknowledged") and not reflected)  # report receipt 로 acknowledged 가 될 수 있는 상태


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
    # 선택: reconcile(operation, request_id) → "none"|"occurred"|"unknown" 또는 {"effect": ..., "resulting_session": ...}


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


Target = tuple[str, "int | None"]  # (지금 이어지는 세션 ID, 그 task 의 지금 epoch 또는 None)


class Sink(Protocol):
    # current(): 쓰기 트랜잭션 안에서 부름 — 대상·epoch 가 아직 맞는지. 아니면 StaleTarget 을 내고 아무것도 안 씀
    def delivered(self, session: str, message_ids: list[str], adapter: str, now: float,
                  current: Callable[[], bool] | None = None) -> None: ...

    def acked(self, message_id: str, session: str, state: str | None, now: float) -> None: ...


class NotRecipient(ValueError):
    pass


class OutOfOrder(ValueError):
    """handoff 상태를 뒤로 돌리려는 ACK (끝난 일을 다시 열거나, working 뒤의 accepted)."""


class StaleTarget(Exception):
    """우편함에 반영하려는 순간 대상·epoch 가 바뀜."""


class _Replay(Exception):
    """쓰기 트랜잭션 안에서 보니 같은 이벤트가 이미 기록됨."""

    def __init__(self, seen):
        super().__init__("replay")
        self.seen = seen


# ---------- 원장 ----------

def _blank() -> dict:
    return {"messages": [], "fingerprint": None, "route": None, "reflected": False, "fallback": False}


class MemoryLedger(dict):
    """요청 원장 (프로세스 메모리, 기본). 키 → Receipt 이고, 요청의 메시지·지문·경로·반영·fallback 표시를 함께 둠."""

    def __init__(self):
        super().__init__()
        self._meta: dict[tuple, dict] = {}
        self._events: dict[tuple, tuple[tuple, Receipt]] = {}

    def claim(self, key, provisional: Receipt, messages: list[str], fingerprint: str | None = None, route=None,
              envelope: dict | None = None) -> bool:
        """어댑터를 부르기 전의 예약. 기록이 없거나 효과 없음이 확인된 기록일 때만 성공."""
        prior = self.get(key)
        if prior is not None and prior.effect != "none":
            return False
        self[key] = provisional
        self._meta[key] = dict(_blank(), messages=list(messages), fingerprint=fingerprint, route=route)
        return True

    def messages(self, key) -> list[str]:
        return list(self._meta.get(key, _blank())["messages"])

    def fingerprint(self, key) -> str | None:
        return self._meta.get(key, _blank())["fingerprint"]

    def route(self, key) -> dict | None:
        return self._meta.get(key, _blank())["route"]

    def is_reflected(self, key) -> bool:
        return self._meta.get(key, _blank())["reflected"]

    def mark_reflected(self, key) -> None:
        self._meta.setdefault(key, _blank())["reflected"] = True

    def fallback_claimed(self, key) -> bool:
        return self._meta.get(key, _blank())["fallback"]

    def claim_fallback(self, key, receipt: Receipt, messages: list[str], fingerprint: str, holder: str | None = None,
                       until: float | None = None) -> bool:
        prior = self.get(key)
        meta = self._meta.get(key)
        if prior is not None:
            if meta is None or meta["fallback"] or not may_fallback(prior) or meta["fingerprint"] != fingerprint:
                return False
            meta["fallback"] = True
            return True
        self[key] = receipt
        self._meta[key] = dict(_blank(), messages=list(messages), fingerprint=fingerprint, fallback=True)
        return True

    def event(self, ekey) -> tuple[tuple, Receipt] | None:
        return self._events.get(ekey)

    def put_event(self, ekey, binding: tuple, receipt: Receipt, commit: bool = True) -> None:
        self._events.setdefault(ekey, (binding, receipt))


class DbLedger(MutableMapping):
    """요청 원장을 DB 에 (engine_receipt·engine_event): 재시작·다른 연결에서도 같은 요청은 같은 기록.
    쓰기는 하나씩 바로 commit 함 — 어댑터를 부르기 전의 예약이 프로세스가 죽어도 남게.
    sqlite3 연결은 만든 스레드에 묶이므로 이 원장을 쓰는 Core 는 그 스레드에서만 부름 (스레드마다 연결·Core)."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def _row(self, key, cols: str = "receipt"):
        return self.conn.execute(f"SELECT {cols} FROM engine_receipt WHERE adapter = ? AND operation = ? "
                                 "AND request_id = ?", tuple(key)).fetchone()

    def _begin(self) -> None:
        if not self.conn.in_transaction:
            self.conn.execute("BEGIN IMMEDIATE")

    def __getitem__(self, key) -> Receipt:
        row = self._row(key)
        if row is None:
            raise KeyError(key)
        return _load_row(row[0], key)

    def __setitem__(self, key, receipt: Receipt) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO engine_receipt (adapter, operation, request_id, receipt, updated_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (adapter, operation, request_id) DO UPDATE SET receipt = excluded.receipt, "
                "updated_at = excluded.updated_at", (*key, json.dumps(receipt.to_dict()), time.time()))

    def __delitem__(self, key) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM engine_receipt WHERE adapter = ? AND operation = ? AND request_id = ?",
                              tuple(key))

    def __iter__(self):
        rows = self.conn.execute("SELECT adapter, operation, request_id FROM engine_receipt "
                                 "ORDER BY updated_at, adapter, operation, request_id").fetchall()
        return iter([tuple(r) for r in rows])

    def __len__(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM engine_receipt").fetchone()[0]

    def claim(self, key, provisional: Receipt, messages: list[str], fingerprint: str | None = None, route=None,
              envelope: dict | None = None) -> bool:
        with self.conn:
            self._begin()
            row = self._row(key)
            if row is not None and _load_row(row[0], key).effect != "none":
                return False
            self.conn.execute(
                "INSERT INTO engine_receipt (adapter, operation, request_id, receipt, messages, fingerprint, route, "
                "reflected, fallback, session_id, envelope, notified, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, 0, ?) "
                "ON CONFLICT (adapter, operation, request_id) DO UPDATE SET receipt = excluded.receipt, "
                "messages = excluded.messages, fingerprint = excluded.fingerprint, route = excluded.route, "
                "reflected = 0, fallback = 0, session_id = excluded.session_id, envelope = excluded.envelope, "
                "notified = 0, updated_at = excluded.updated_at",
                (*key, json.dumps(provisional.to_dict()), json.dumps(list(messages)), fingerprint,
                 json.dumps(route) if route is not None else None, provisional.session,
                 json.dumps(envelope) if envelope is not None else None, time.time()))
        return True

    def messages(self, key) -> list[str]:
        row = self._row(key, "messages")
        return _ids(row[0]) if row else []

    def fingerprint(self, key) -> str | None:
        row = self._row(key, "fingerprint")
        return row[0] if row else None

    def route(self, key) -> dict | None:
        row = self._row(key, "route")
        return json.loads(row[0]) if row and row[0] else None

    def is_reflected(self, key) -> bool:
        row = self._row(key, "reflected")
        return bool(row and row[0])

    def mark_reflected(self, key) -> None:
        with self.conn:
            self.conn.execute("UPDATE engine_receipt SET reflected = 1 WHERE adapter = ? AND operation = ? "
                              "AND request_id = ?", tuple(key))

    def fallback_claimed(self, key) -> bool:
        row = self._row(key, "fallback")
        return bool(row and row[0])

    def claim_fallback(self, key, receipt: Receipt, messages: list[str], fingerprint: str, holder: str | None = None,
                       until: float | None = None) -> bool:
        """holder·until: legacy 다음 경로를 맡은 호출자와 점유 만료. holder 가 있으면 점유를 claimed 로 남김 — 그 호출이
        다음 경로를 실행하기 직전 begin_next 로 sending 으로 바꾸고, 결과를 finish_next 로 기록함. holder 가 없으면 점유 없음."""
        until = until if holder else None
        state = "claimed" if holder else None
        with self.conn:
            self._begin()
            row = self._row(key, "receipt, fingerprint, fallback")
            if row is not None:
                if row[2] or not may_fallback(_load_row(row[0], key)) or row[1] != fingerprint:
                    return False
                self.conn.execute("UPDATE engine_receipt SET fallback = 1, fallback_owner = ?, fallback_until = ?, "
                                  "fallback_state = ? WHERE adapter = ? AND operation = ? AND request_id = ?",
                                  (holder, until, state, *key))
                return True
            self.conn.execute(
                "INSERT INTO engine_receipt (adapter, operation, request_id, receipt, messages, fingerprint, "
                "reflected, fallback, session_id, fallback_owner, fallback_until, fallback_state, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 0, 1, ?, ?, ?, ?, ?)",
                (*key, json.dumps(receipt.to_dict()), json.dumps(list(messages)), fingerprint, receipt.session,
                 holder, until, state, time.time()))
        return True

    def _set_hold(self, key, state: str, *, when: str, owner: str | None = None) -> bool:
        """점유 상태를 비교 후 교체 (지금 상태가 when 이고, owner 를 주면 그 소유자일 때만). 바꿨으면 True."""
        sql = ("UPDATE engine_receipt SET fallback_state = ? WHERE adapter = ? AND operation = ? AND request_id = ? "
               "AND fallback_state = ?")
        args = [state, *key, when]
        if owner is not None:
            sql += " AND fallback_owner = ?"
            args.append(owner)
        with _write(self.conn):
            return self.conn.execute(sql, args).rowcount > 0

    def held(self, session: str, now: float, holder: str | None = None) -> set[str]:
        """이 호출자(holder)가 보내면 안 되는 이 세션의 fallback 점유 메시지 (아직 전달될 수 있는 것만).
        - claimed: 다른 호출자의 것이면 막음. 만료됐거나 맡은 프로세스가 없으면 무효화(void)하고 막지 않음 — 원래 호출자는
          begin_next 의 비교 교체가 실패해 보내지 못함 (만료 뒤 후임이 생겨도 이전 호출의 송신 권한이 남지 않음).
        - sending: 다음 경로가 실행됐을 수 있음 → 막음. 맡은 호출이 결과를 낼 수 없으면(_sending_live: 프로세스가 없거나,
          시작 시각 없는 옛 점유자의 lease 만료) unknown 으로 기록하고 알림. 살아 있으면 lease 를 넘겨도 sending 그대로 (알림 한 번).
        - unknown: 막음 (전달 기록이 생기거나 만료·삭제될 때까지).
        - void 인데 소유자가 이 호출: 후임이 맡았으므로 막음.
        메시지가 전달·만료·삭제됐으면 점유를 done 으로 닫음. 쓰기가 필요할 때만 쓰기 잠금을 잡음."""
        out: set[str] = set()
        # 상태 없이 소유자만 있는 점유(63b1788 작업자가 쓴 것 — 마이그레이션 뒤에 썼거나, 같은 스키마 번호의 중간 빌드를 거쳐
        # restore_receipts 가 다시 돌지 않은 DB)는 다음 경로를 시작했는지 모름 → 미확정으로 기록하고 아래에서 함께 처리
        if self.conn.execute("SELECT 1 FROM engine_receipt WHERE session_id = ? AND fallback_state IS NULL "
                             "AND fallback_owner IS NOT NULL LIMIT 1", (session,)).fetchone():
            with _write(self.conn):
                self.conn.execute("UPDATE engine_receipt SET fallback_state = 'unknown' WHERE session_id = ? "
                                  "AND fallback_state IS NULL AND fallback_owner IS NOT NULL", (session,))
        for a, o, rid, owner, until, state, msgs, notified in self.conn.execute(
                "SELECT adapter, operation, request_id, fallback_owner, fallback_until, fallback_state, messages, "
                "notified FROM engine_receipt WHERE session_id = ? AND (fallback_state IN ('claimed', 'sending', "
                "'unknown') OR (fallback_state = 'void' AND fallback_owner = ?))", (session, holder)).fetchall():
            key = (a, o, rid)
            live = set(self.live_messages(session, _ids(msgs), now))
            if not live:
                if state != "void":
                    self._set_hold(key, "done", when=state)
                continue
            if state == "claimed":
                if owner == holder:
                    continue
                if until is not None and until > now and _holder_alive(owner):
                    out |= live
                else:
                    self._set_hold(key, "void", when="claimed", owner=owner)
                continue
            if state == "sending" and owner != holder and not _sending_live(owner, until, now):
                if self._set_hold(key, "unknown", when="sending", owner=owner):
                    _notify_once(self.conn, key, _fallback_notice(key, session))
            elif state == "sending" and owner != holder and until <= now and not notified:
                # lease 를 넘겼지만 맡은 프로세스가 살아 있음: 상한까지 그 결과를 기다리며 막아 둠. dispatcher 에 한 번
                _notify_once(self.conn, key, _stalled_notice(key, session, owner, until))
            elif state == "unknown" and not notified:  # 미확정이 됐을 때 dispatcher 가 없었으면 지금 (한 번)
                _notify_once(self.conn, key, _fallback_notice(key, session))
            out |= live
        return out

    def begin_next(self, holder: str, session: str, ids: list[str] | None = None, now: float | None = None,
                   render: Callable[[list[str]], Any] | None = None) -> tuple[list[str], Any] | None:
        """다음 경로를 실행하기 직전: 이 호출의 claimed 점유를 sending 으로 (자기 토큰으로 비교 교체). ids 를 주면 그 메시지가
        모두 이 호출의 claimed 점유에 들어 있어야 함. 후임이 무효화했으면 None → 보내지 않음.
        같은 쓰기 트랜잭션에서 아직 전달될 수 있는 메시지를 다시 구해 (그 사이 hook 이 전달한 것은 뺌) render 로 알림을 만듦.
        (남은 메시지, 알림). 남은 메시지가 없으면 점유를 done 으로 닫고 ([], None)."""
        now = time.time() if now is None else now
        with _write(self.conn):
            rows = self.conn.execute("SELECT adapter, operation, request_id, messages FROM engine_receipt "
                                     "WHERE session_id = ? AND fallback_owner = ? AND fallback_state = 'claimed'",
                                     (session, holder)).fetchall()
            covered = {m for r in rows for m in _ids(r[3])}
            if not rows or (ids is not None and not set(ids) <= covered):
                return None
            wanted = list(ids) if ids is not None else sorted(covered)
            live = set(self.live_messages(session, wanted, now))
            remaining = [m for m in wanted if m in live]
            state = "sending" if remaining else "done"
            self.conn.executemany(f"UPDATE engine_receipt SET fallback_state = '{state}' WHERE adapter = ? "
                                  "AND operation = ? AND request_id = ? AND fallback_state = 'claimed'",
                                  [tuple(r[:3]) for r in rows])
            notice = render(remaining) if remaining and render is not None else None
        return remaining, notice

    def finish_next(self, holder: str, session: str, outcome: str) -> None:
        """다음 경로의 결과: ok → done (호출자가 전달 기록을 먼저 씀) · not_run → claimed (같은 호출의 그다음 경로가 이어 감,
        호출이 끝나면 void) · 그 밖(응답 유실·예외) → unknown (다시 보내지 않음, dispatcher 에 요청마다 한 번).
        원래 소유자의 결과가 우선: 실행이 길어져 만료된 사이 다른 호출이 unknown 으로 바꿔 둔 이 소유자의 줄도 비교 교체로 고침."""
        state = {"ok": "done", "not_run": "claimed"}.get(outcome, "unknown")
        rows = self.conn.execute("SELECT adapter, operation, request_id, fallback_state FROM engine_receipt "
                                 "WHERE session_id = ? AND fallback_owner = ? AND fallback_state IN ('sending', 'unknown')",
                                 (session, holder)).fetchall()
        for a, o, rid, was in rows:
            key = (a, o, rid)
            if was == state:
                continue
            if self._set_hold(key, state, when=was, owner=holder) and state == "unknown":
                _notify_once(self.conn, key, _fallback_notice(key, session))

    def hand_over(self, holder: str | None, session: str) -> None:
        """이 호출의 claimed 점유를 계약 경로의 새 요청으로 넘김 (done). 그 요청이 자기 결과를 기록함. 부른 쪽 트랜잭션 안에서."""
        if holder:
            self.conn.execute("UPDATE engine_receipt SET fallback_state = 'done' WHERE session_id = ? "
                              "AND fallback_owner = ? AND fallback_state = 'claimed'", (session, holder))

    def finalize(self, holder: str) -> None:
        """push 가 끝날 때: 다음 경로를 시작하지 않은 claimed 는 void (다음 차례가 #n 으로 다시 시도), 시작했는데 결과가
        기록되지 않은 sending(예외 등)은 unknown 으로 남기고 알림."""
        rows = self.conn.execute("SELECT adapter, operation, request_id, session_id, fallback_state FROM engine_receipt "
                                 "WHERE fallback_owner = ? AND fallback_state IN ('claimed', 'sending')",
                                 (holder,)).fetchall()
        for a, o, rid, sid, state in rows:
            key = (a, o, rid)
            if state == "claimed":
                self._set_hold(key, "void", when="claimed", owner=holder)
            elif self._set_hold(key, "unknown", when="sending", owner=holder):
                _notify_once(self.conn, key, _fallback_notice(key, sid or ""))

    def orphans(self) -> list[tuple[tuple, Receipt, list[str], set[str]]]:
        """수신 세션을 복원하지 못한 시험판 receipt 중 끝나지 않은 것: (키, receipt, 메시지, 후보 세션).
        후보는 request ID 의 세션, receipt 의 세션, 메시지의 수신 세션. 비어 있으면 어느 세션인지 모름.
        receipt 와 메시지 목록은 따로 읽음: receipt 를 읽을 수 없어도(효과 모름) 읽히는 메시지 ID 는 그대로 씀."""
        out = []
        for a, o, rid, text, reflected, msgs in self.conn.execute(
                "SELECT adapter, operation, request_id, receipt, reflected, messages FROM engine_receipt "
                "WHERE session_id IS NULL").fetchall():
            r = _load_row(text, (a, o, rid))
            ids = _ids(msgs)
            if not _open(r, bool(reflected)):
                continue
            cands = {s for s in (_rid_session(rid), r.session) if s}
            if ids:
                cands.update(row[0] for row in self.conn.execute(
                    f"SELECT to_value FROM message WHERE to_type = 'session' AND id IN ({','.join('?' * len(ids))})",
                    ids).fetchall() if row[0])
            out.append(((a, o, rid), r, ids, cands))
        return out

    def event(self, ekey) -> tuple[tuple, Receipt] | None:
        row = self.conn.execute("SELECT session_id, message_id, state, receipt FROM engine_event "
                                "WHERE adapter = ? AND event_id = ?", tuple(ekey)).fetchone()
        return ((row[0], row[1], row[2]), _load(row[3])) if row else None

    def put_event(self, ekey, binding: tuple, receipt: Receipt, commit: bool = True) -> None:
        """commit=False: 부른 쪽의 쓰기 트랜잭션 안에서 (ACK 와 함께 커밋·되돌림)."""
        sql = ("INSERT OR IGNORE INTO engine_event (adapter, event_id, session_id, message_id, state, receipt, at) "
               "VALUES (?, ?, ?, ?, ?, ?, ?)")
        values = (*ekey, *binding, json.dumps(receipt.to_dict()), time.time())
        if not commit:
            self.conn.execute(sql, values)
            return
        with self.conn:
            self.conn.execute(sql, values)

    def unresolved(self, session: str) -> list[tuple[tuple, Receipt, dict | None, bool]]:
        """이 세션의 끝나지 않은 요청: 효과를 모르거나(진행 중 예약·timeout) 전달은 확인됐는데 우편함 반영이 안 된 것.
        (키, receipt, 봉투, dispatcher 에 알렸는지). 전달 방식·메시지 묶음·설정과 무관하게 찾음."""
        out = []
        for a, o, rid, text, reflected, envelope, notified in self.conn.execute(
                "SELECT adapter, operation, request_id, receipt, reflected, envelope, notified FROM engine_receipt "
                "WHERE session_id = ? ORDER BY updated_at", (session,)).fetchall():
            r = _load_row(text, (a, o, rid), session)
            if _open(r, bool(reflected)):
                out.append(((a, o, rid), r, json.loads(envelope) if envelope else None, bool(notified)))
        return out

    def live_messages(self, session: str, ids: list[str], now: float) -> list[str]:
        """아직 이 세션에 전달될 수 있는 메시지: 있고, 만료 전이고, 이 세션 전달 기록이 없음."""
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        return [r[0] for r in self.conn.execute(
            f"SELECT id FROM message m WHERE id IN ({marks}) AND (expires_at IS NULL OR expires_at > ?) "
            "AND NOT EXISTS (SELECT 1 FROM delivery d WHERE d.message_id = m.id AND d.session_id = ?)",
            (*ids, now, session)).fetchall()]

    def _keep(self, r: Receipt, reflected: bool, session: str | None, messages: list[str], now: float,
              hold: str | None = None) -> bool:
        """보관 기간이 지나도 남길 기록: 결과 세션을 기다리는 resume, 그리고 끝나지 않은 요청 중
        (wake 면) 그 메시지가 아직 전달될 수 있는 것. 메시지가 만료·삭제·전달됐으면 더 막을 것이 없어 지움.
        fallback 점유가 아직 막고 있는(claimed·sending·unknown) 줄도 같은 기준으로 남김."""
        if r.operation == "resume" and r.effect == "occurred" and r.resulting_session is None:
            return True
        if hold in ("claimed", "sending", "unknown"):
            return not session or bool(self.live_messages(session, messages, now))
        if not _open(r, reflected):
            return False
        if r.operation != "wake" or not session:
            return True
        return bool(self.live_messages(session, messages, now))

    def prune(self, before: float, now: float | None = None) -> None:
        """보관 기간이 지난 끝난 기록만 지움 (_keep). 제출 경로는 그 메시지가 이 세션에 전달됐거나 만료·삭제된 것만.
        부른 쪽이 트랜잭션을 열고 있으면 아무것도 하지 않음 (그 트랜잭션을 대신 커밋하지 않게)."""
        if self.conn.in_transaction:
            return
        now = time.time() if now is None else now
        old = self.conn.execute("SELECT adapter, operation, request_id, receipt, reflected, session_id, messages, "
                                "fallback_state FROM engine_receipt WHERE updated_at < ?", (before,)).fetchall()
        done = [(a, o, rid) for a, o, rid, text, reflected, sid, msgs, hold in old
                if not self._keep(_load_row(text, (a, o, rid), sid), bool(reflected), sid, _ids(msgs), now, hold)]
        with self.conn:
            self.conn.executemany("DELETE FROM engine_receipt WHERE adapter = ? AND operation = ? AND request_id = ?",
                                  done)
            self.conn.execute("DELETE FROM engine_event WHERE at < ?", (before,))
            self.conn.execute(
                "DELETE FROM engine_route WHERE decided_at < ? AND ("
                "EXISTS (SELECT 1 FROM delivery d WHERE d.message_id = engine_route.message_id "
                "AND d.session_id = engine_route.session_id) "
                "OR NOT EXISTS (SELECT 1 FROM message m WHERE m.id = engine_route.message_id "
                "AND (m.expires_at IS NULL OR m.expires_at > ?)))", (before, now))


# ---------- core ----------

class Core:
    """계약 판정과 receipt 기록. targets(session, task) → (지금 세션, 그 task 의 지금 epoch) 또는 None(없음·끝남·다른 세션 배정).
    targets.for_resume 이 있으면 resume 판정에 씀 (끝난 세션도 대상)."""

    def __init__(self, targets: Callable[..., Target | None], *, clock: Callable[[], float] = time.time,
                 sink: Sink | None = None, ledger: MutableMapping | None = None, wait_limit: float = WAIT_LIMIT):
        self.targets, self.clock, self.sink, self.wait_limit = targets, clock, sink, wait_limit
        self.adapters: dict[str, Adapter] = {}
        self._tokens: dict[str, str] = {}
        self.ledger = ledger if ledger is not None else MemoryLedger()
        self._guard = threading.Lock()
        self._locks: dict[tuple, threading.Lock] = {}
        # 어댑터 콜백이 진행 중인 요청: 키 → (봉투, 끝남 표시, 부른 스레드). 콜백은 키 잠금 밖에서 돎
        self._inflight: dict[tuple[str, str, str], tuple[Envelope, threading.Event, int]] = {}

    def register(self, adapter: Adapter) -> str:
        """어댑터 등록. report 에 쓸 local token 을 돌려줌 (다시 등록하면 새 token)."""
        token = secrets.token_hex(16)
        self.adapters[adapter.identity] = adapter
        self._tokens[adapter.identity] = token
        return token

    @staticmethod
    def may_fallback(receipt: Receipt) -> bool:
        return may_fallback(receipt)

    def claim_fallback(self, adapter_id: str, env: Envelope, receipt: Receipt, *, holder: str | None = None,
                       until: float | None = None) -> bool:
        """legacy 전송을 맡을 권리 — 요청마다 한 호출자만, 재시도·재시작을 통틀어 한 번 (원장에 표시).
        허용 사유의 효과 없음 결과이고, 그 receipt 가 이 요청·세션의 것이며, 원래 대상이 지금도 맞을 때만.
        holder·until 을 주면 그 호출자가 풀 때까지(또는 만료·프로세스 종료까지) 메시지 점유를 유지 (DbLedger.held)."""
        if not may_fallback(receipt) or receipt.request_id != env.request_id or receipt.session != env.session:
            return False
        key = (adapter_id, env.operation, env.request_id)
        with self._lock(key):
            if self._stale(env.session, env.task, env.epoch, env.operation):
                return False
            return self.ledger.claim_fallback(key, receipt, _messages(env), env.fingerprint(), holder=holder,
                                              until=until)

    def unreflected(self) -> list[tuple[str, str, str]]:
        """전달은 확인됐지만 우편함 반영이 아직 안 된 wake 요청 (같은 요청을 다시 보내면 반영만 다시 함)."""
        if self.sink is None:
            return []
        return [k for k, r in self.ledger.items() if self._confirmed_wake(r) and not self.ledger.is_reflected(k)]

    # --- 판정 도우미 ---

    def _lock(self, key: tuple) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())

    def _receipt(self, adapter: str, operation: str, request_id: str, session: str, outcome: str, *,
                 epoch=None, task=None, effect="none", error=None, evidence=None, resulting_session=None,
                 late=False) -> Receipt:
        assert outcome in OUTCOMES and effect in EFFECTS and (error is None or error in ERRORS)
        return Receipt(adapter=adapter, operation=operation, request_id=request_id, session=session,
                       outcome=outcome, effect=effect, epoch=epoch, task=task, error=error,
                       evidence=_scrub(evidence), resulting_session=resulting_session, late=late, at=self.clock())

    @staticmethod
    def _status(decl: dict, capability: str) -> str | None:
        caps = decl.get("capabilities") if isinstance(decl, dict) else None
        entry = caps.get(capability) if isinstance(caps, dict) else None
        return entry.get("status") if isinstance(entry, dict) else None

    def _metadata(self, adapter) -> tuple[set, dict] | None:
        """어댑터 sessions()·declaration(). 잠금 밖에서, 실패·잘못된 모양은 None (호출 전이라 효과 없음)."""
        try:
            sessions, decl = adapter.sessions(), adapter.declaration()
        except Exception:
            return None
        if not isinstance(sessions, (set, frozenset, list, tuple)) or not isinstance(decl, dict):
            return None
        return set(sessions), decl

    def _stale(self, session: str, task, epoch, operation: str | None = None) -> bool:
        resolve = getattr(self.targets, "for_resume", None) if operation == "resume" else None
        cur = (resolve or self.targets)(session, task)
        return cur is None or cur[0] != session or (epoch is not None and cur[1] != epoch)

    @staticmethod
    def _confirmed_wake(r: Receipt) -> bool:
        return r.operation == "wake" and r.effect == "occurred" and r.outcome in ("delivered", "acknowledged")

    def _reflect(self, key: tuple[str, str, str], r: Receipt) -> Receipt:
        """확인된 wake 를 우편함에 한 번 반영하고 기록을 돌려줌. 반영은 sink 의 쓰기 트랜잭션 안에서 대상을 다시 확인:
        그새 바뀌었으면 효과 기록만 남기고(stale_target·occurred) 우편함은 그대로. 쓰기 실패면 남겨 두고 다음에 반영만 다시."""
        if self.sink is None or not self._confirmed_wake(r) or self.ledger.is_reflected(key):
            return r
        ids = self.ledger.messages(key)

        def current() -> bool:
            return not self._stale(r.session, r.task, r.epoch, r.operation)

        try:
            if ids:
                self.sink.delivered(r.session, ids, key[0], self.clock(), current)
        except StaleTarget:
            done = replace(r, outcome="stale_target", error="stale_target")
            self.ledger[key] = done
            return done
        except Exception:  # 우편함 쓰기 실패: 효과는 이미 났으므로 어댑터를 다시 부르지 않음
            return r
        self.ledger.mark_reflected(key)
        return r

    # --- core → 어댑터 ---

    def send(self, adapter_id: str, env: Envelope, *, route: dict | None = None) -> Receipt:
        """route: M8 이 판정한 경로 {"adapter": identity, "adapter_version": ...}. 주면 실행 시점의 어댑터 선언과 맞을 때만
        부르고, 원장에 함께 남김 (어긋나면 route_mismatch)."""
        def fail(outcome, error, effect="none"):
            return self._receipt(adapter_id, _text(env.operation), _text(env.request_id), _text(env.session), outcome,
                                 epoch=env.epoch if _int_or_none(env.epoch) else None,
                                 task=env.task if _int_or_none(env.task) else None, effect=effect, error=error)

        adapter = self.adapters.get(adapter_id)
        if adapter is None:
            return fail("permanent_failure", "unauthenticated")
        if env.contract not in SUPPORTED_CONTRACTS:
            return fail("permanent_failure", "unknown_version")
        if not env.well_formed():
            return fail("permanent_failure", "malformed")
        meta = self._metadata(adapter)
        if meta is None:
            return fail("permanent_failure", "adapter_error")
        sessions, decl = meta
        if env.session not in sessions:
            return fail("permanent_failure", "undeclared_session")
        if route is not None and (route.get("adapter", adapter_id) != adapter_id
                                  or route.get("adapter_version") != decl.get("adapter_version")):
            return fail("permanent_failure", "route_mismatch")
        # 경로가 바뀌었어도 제출 때 승인된 요구 능력으로 다시 판정 (route["required"]; enforce=False 면 기록만)
        needed = {REQUIRED[env.operation]}
        if (route or {}).get("enforce", True):
            needed.update((route or {}).get("required") or [])
        supported = all(self._status(decl, c) == "supported" for c in needed)
        key = (adapter_id, env.operation, env.request_id)
        while True:
            r = self._send_once(adapter, adapter_id, env, key, fail, supported, route)
            if r is not None:
                return r  # None: reconcile 이 효과 없음을 확인함 → 처음부터 다시 판정해 한 번 더 시도

    def _wait_for(self, env: Envelope) -> float:
        if env.deadline is None:
            return self.wait_limit
        return max(0.0, min(self.wait_limit, env.deadline - self.clock()))

    def _send_once(self, adapter, adapter_id: str, env: Envelope, key, fail, supported: bool, route) -> Receipt | None:
        """요청 키마다 실행권: 판정·예약·진행 중 등록은 키 잠금 안, 어댑터 콜백(호출·reconcile)은 잠금 밖.
        콜백 안에서 같은 요청의 receipt 를 report 해도 교착하지 않고, 먼저 온 receipt 가 반환값보다 우선함.
        같은 요청을 다른 스레드가 보내면 자기 deadline(없으면 wait_limit)까지 기다렸다가 기록을 받고, 넘기면 효과 모름."""
        me = threading.get_ident()
        while True:
            with self._lock(key):
                flight = self._inflight.get(key)
                if flight is None:
                    step = self._plan(adapter, env, key, fail, supported)
                    if isinstance(step, Receipt):
                        return step
                    if step == "call" and not self.ledger.claim(key, self._pending(adapter_id, env), _messages(env),
                                                                env.fingerprint(), route, env.to_dict()):
                        continue  # 다른 연결이 먼저 예약함: 그 기록으로 다시 판정
                    finished = threading.Event()
                    self._inflight[key] = (env, finished, me)
                    break
            if flight[2] == me:  # 콜백 안에서 같은 요청을 다시 보냄: 기다리면 교착. 효과는 아직 모름 (기록 안 함)
                return fail("timeout", "deadline", effect="unknown")
            if not flight[1].wait(self._wait_for(env)):
                return fail("timeout", "deadline", effect="unknown")  # 자기 기한 안에 안 끝남 (기록 안 함)
        result: Any = None
        final = None
        try:
            result = self._invoke(adapter, adapter_id, env, step, fail)
        finally:
            try:
                with self._lock(key):
                    self._inflight.pop(key, None)
                    final = self._merge(adapter_id, env, key, step, result, fail) if result is not None else None
            finally:
                finished.set()  # 합치다 예외가 나도 기다리는 쪽은 깨움
        return final

    def _pending(self, adapter_id: str, env: Envelope) -> Receipt:
        """어댑터를 부르기 전에 남기는 예약: 이대로 남아 있으면(프로세스 종료) 효과를 모르는 timeout."""
        return self._receipt(adapter_id, env.operation, env.request_id, env.session, "timeout", epoch=env.epoch,
                             task=env.task, effect="unknown", error="in_flight")

    def _plan(self, adapter, env: Envelope, key, fail, supported: bool) -> Receipt | str:
        """키 잠금 안의 판정. 끝난 결과면 Receipt, 어댑터를 불러야 하면 "call" 또는 "reconcile"."""
        prior = self.ledger.get(key)
        if prior is not None and self.ledger.fingerprint(key) not in (None, env.fingerprint()):
            return fail("permanent_failure", "request_conflict")  # 같은 키, 다른 봉투 (다른 수신자 등)
        state = phase(prior)
        if state in ("occurred", "acknowledged", "stale") or (state == "no_effect" and prior.outcome != "timeout"):
            return self._reflect(key, prior)  # 같은 요청: 기록 그대로, 효과 다시 내지 않음 (우편함 반영만 다시)
        if state in ("in_flight", "unknown"):
            return "reconcile"  # 애매함 (끝을 모르는 예약 포함) → 다시 하기 전에 어댑터에게 맞춰 봄
        if self._stale(env.session, env.task, env.epoch, env.operation):
            return fail("stale_target", "stale_target")
        if not supported:
            return fail("unsupported", "unsupported_capability")
        if getattr(adapter, env.operation, None) is None:
            return fail("permanent_failure", "malformed")
        if env.deadline is not None and self.clock() >= env.deadline:
            return fail("timeout", "deadline")  # 부르지 않았으므로 원장에 남기지 않음
        return "call"

    def _merge(self, adapter_id: str, env: Envelope, key, step: str, result, fail) -> Receipt | None:
        """키 잠금 안에서 콜백 결과를 기록과 합침. None 이면 다시 시도."""
        current = self.ledger.get(key)
        if step == "call":
            if current is not None and current.error != "in_flight" and current.outcome == "acknowledged":
                # 콜백 중에 receipt 가 먼저 옴: 그 기록이 우선. resume 의 이어진 세션은 반환값으로 채움
                if (env.operation == "resume" and current.resulting_session is None
                        and result.resulting_session is not None):
                    current = replace(current, resulting_session=result.resulting_session)
                    self.ledger[key] = current
                return self._reflect(key, current)
            if result.effect == "occurred" and self._stale(env.session, env.task, env.epoch, env.operation):
                # 효과는 났음(기록), 그새 세션·epoch 가 바뀜 → 지금 배정의 전달로 반영하지 않음
                result = replace(result, outcome="stale_target", error="stale_target")
            self.ledger[key] = result
            return self._reflect(key, result)
        prior = current
        if phase(prior) not in ("in_flight", "unknown"):  # reconcile 중에 늦은 receipt 가 옴
            return self._reflect(key, prior)
        effect, resulting = result
        if effect == "error":  # 어댑터 문구는 남기지 않음. 효과는 여전히 모름
            return fail("timeout", "adapter_error", effect="unknown")
        if effect == "occurred":
            outcome = "accepted" if prior.operation == "resume" and resulting is None else "delivered"
            done = self._receipt(adapter_id, prior.operation, prior.request_id, prior.session, outcome,
                                 epoch=prior.epoch, task=prior.task, effect="occurred", evidence="reconciled",
                                 resulting_session=resulting if prior.operation == "resume" else None)
            if self._stale(prior.session, prior.task, prior.epoch, prior.operation):
                done = replace(done, outcome="stale_target", error="stale_target")  # 효과는 남김 (effect=none 아님)
            self.ledger[key] = done
            return self._reflect(key, done)
        if effect == "none":
            error = prior.error if prior.error != "in_flight" else "deadline"
            self.ledger[key] = replace(prior, outcome="timeout", effect="none", error=error)  # 다음 판정이 다시 시도
            return None
        return prior

    def _invoke(self, adapter, adapter_id: str, env: Envelope, step: str, fail):
        """잠금 밖에서 어댑터 콜백. reconcile 은 (effect, 이어진 세션) — effect "error" 는 예외, call 은 Receipt."""
        if step == "reconcile":
            reconcile = getattr(adapter, "reconcile", None)
            try:
                answer = reconcile(env.operation, env.request_id) if reconcile else "unknown"
            except Exception:
                return ("error", None)
            effect, resulting = (answer.get("effect"), answer.get("resulting_session")) \
                if isinstance(answer, dict) else (answer, None)
            return (effect if effect in EFFECTS else "unknown", resulting if _text(resulting) else None)
        call = getattr(adapter, env.operation)
        try:
            result = call(env)
        except DeadlineExceeded:
            return fail("timeout", "deadline", effect="unknown")
        except Disconnected as e:
            if e.effect == "occurred":
                return self._receipt(adapter_id, env.operation, env.request_id, env.session, "delivered",
                                     epoch=env.epoch, task=env.task, effect="occurred",
                                     evidence="disconnected after effect")
            if e.effect == "none":
                return fail("retryable_failure", "disconnected")
            return fail("timeout", "disconnected", effect="unknown")
        except RetryableError:
            return fail("retryable_failure", "adapter_error")
        except PermanentError as e:
            return fail("permanent_failure", e.code if e.code in ERRORS else "adapter_error")
        except Exception:  # 어댑터 오류 메시지는 남기지 않음 (명령·토큰·경로가 들어 있을 수 있음)
            return fail("permanent_failure", "adapter_error", effect="unknown")
        # 호출은 시작됐으므로 반환값이 잘못돼도 효과가 없었다고 단정하지 않음 (effect=unknown → 다음에 reconcile)
        try:
            outcome = result.get("outcome") if isinstance(result, dict) else None
            if outcome not in ("accepted", "delivered"):
                return fail("permanent_failure", "malformed", effect="unknown")
            resulting = None
            if env.operation == "resume":
                resulting = _text(result.get("resulting_session")) or None
                if resulting is None:
                    outcome = "accepted"  # 이어진 세션을 모름: 미확정으로 남김
            return self._receipt(adapter_id, env.operation, env.request_id, env.session, outcome, epoch=env.epoch,
                                 task=env.task, effect="occurred", evidence=result.get("evidence"),
                                 resulting_session=resulting)
        except Exception:
            return fail("permanent_failure", "malformed", effect="unknown")

    # --- 어댑터 → core ---

    def report(self, adapter_id: str, token: str, session: str, event: dict) -> Receipt:
        event = dict(event) if isinstance(event, dict) else {}
        session = _text(session)
        rid = (_text(event.get("request_id")) or _text(event.get("event_id")) or _text(event.get("message_id"))
               or f"report:{secrets.token_hex(4)}")
        task = event.get("task") if _int_or_none(event.get("task")) else None
        epoch = event.get("epoch") if _int_or_none(event.get("epoch")) else None

        def fail(outcome, error):
            return self._receipt(adapter_id, "report", rid, session, outcome, epoch=epoch, task=task, error=error)

        expected = self._tokens.get(adapter_id)
        if expected is None or not isinstance(token, str) or not secrets.compare_digest(expected, token):
            return fail("permanent_failure", "unauthenticated")
        adapter = self.adapters[adapter_id]
        if event.get("contract") not in SUPPORTED_CONTRACTS:
            return fail("permanent_failure", "unknown_version")
        if AUTHORITY_KEYS & set(event):
            return fail("permanent_failure", "authority_not_accepted")
        kind = event.get("type")
        if (kind not in REPORT_TYPES or not session or not _int_or_none(event.get("task"))
                or not _int_or_none(event.get("epoch")) or (epoch is not None and task is None)
                or any(event.get(k) is not None and not _text(event.get(k))
                       for k in ("request_id", "message_id", "event_id", "state", "resulting_session"))):
            return fail("permanent_failure", "malformed")
        if kind == "receipt" and event.get("request_id") and event.get("operation") not in REQUIRED:
            return fail("permanent_failure", "malformed")
        meta = self._metadata(adapter)
        if meta is None:
            return fail("permanent_failure", "adapter_error")
        sessions, decl = meta
        if session not in sessions:
            return fail("permanent_failure", "undeclared_session")
        if self._stale(session, task, epoch):
            return fail("stale_target", "stale_target")
        if kind in OBSERVES and self._status(decl, OBSERVES[kind]) != "supported":
            return self._receipt(adapter_id, "report", rid, session, "unsupported", error="unsupported_capability")
        if kind == "receipt" and event.get("request_id"):
            key = (adapter_id, event["operation"], event["request_id"])
            with self._lock(key):
                return self._request_receipt(adapter_id, session, event, key, fail)
        if kind == "receipt" and event.get("message_id"):
            mid, state = event["message_id"], event.get("state") or ""
            eid = event.get("event_id") or f"{session}:{mid}:{state}"
            ekey, binding = (adapter_id, eid), (session, mid, state)
            with self._lock(("event",) + ekey):
                seen = self.ledger.event(ekey)
                if seen is None:
                    try:
                        return self._message_receipt(adapter_id, session, event, mid, eid, fail, ekey, binding)
                    except _Replay as replay:  # 다른 연결이 같은 이벤트를 먼저 기록함 (그 트랜잭션은 되돌림)
                        seen = replay.seen
                # 같은 이벤트 ID: 같은 수신·메시지·상태면 기록 그대로 (우편함은 다시 쓰지 않음)
                return seen[1] if tuple(seen[0]) == binding else fail("permanent_failure", "request_conflict")
        return self._receipt(adapter_id, "report", rid, session, "acknowledged", epoch=epoch, task=task,
                             effect="occurred", evidence=event.get("evidence"))

    def _request_receipt(self, adapter_id: str, session: str, event: dict, key, fail) -> Receipt:
        """요청 receipt 의 상태 전이: in_flight·unknown·occurred → acknowledged 만. 효과 없음이 확인된 기록은 out_of_order,
        이미 acknowledged 면 그 기록 그대로."""
        prior = self.ledger.get(key)
        flight = self._inflight.get(key)
        reported = _text(event.get("resulting_session")) or None
        if flight is not None and (prior is None or prior.error == "in_flight"):
            env = flight[0]  # 콜백이 아직 안 끝난 요청의 receipt (콜백 안에서 바로 보고하는 경우 등)
            if env.session != session:
                return fail("permanent_failure", "unknown_request")
            if self._stale(env.session, env.task, env.epoch, env.operation):
                return fail("stale_target", "stale_target")
            done = self._receipt(adapter_id, env.operation, env.request_id, session, "acknowledged",
                                 epoch=env.epoch, task=env.task, effect="occurred", evidence=event.get("evidence"),
                                 resulting_session=reported if env.operation == "resume" else None)
            self.ledger[key] = done
            return self._reflect(key, done)
        if prior is None or prior.session != session:
            return fail("permanent_failure", "unknown_request")
        state = phase(prior)
        if state == "acknowledged":
            if prior.operation == "resume" and prior.resulting_session is None and reported:
                prior = replace(prior, resulting_session=reported)  # 처음 receipt 에 없던 이어진 세션을 채움
                self.ledger[key] = prior
            return self._reflect(key, prior)  # 같은 receipt 를 다시 보냄
        if state == "stale":
            return fail("stale_target", "stale_target")
        if state not in RECEIPT_FROM:
            return fail("permanent_failure", "out_of_order")  # 효과 없음이 확인된 요청을 효과 있음으로 바꾸지 않음
        if self._stale(prior.session, prior.task, prior.epoch, prior.operation):
            return fail("stale_target", "stale_target")
        resulting = (prior.resulting_session or reported) if prior.operation == "resume" else None
        done = self._receipt(adapter_id, prior.operation, prior.request_id, session, "acknowledged",
                             epoch=prior.epoch, task=prior.task, effect="occurred", evidence=event.get("evidence"),
                             resulting_session=resulting, late=prior.outcome == "timeout")
        self.ledger[key] = done
        return self._reflect(key, done)  # accepted·timeout 뒤의 수신 확인도 우편함에 반영

    def _message_receipt(self, adapter_id: str, session: str, event: dict, mid: str, eid: str, fail, ekey,
                         binding) -> Receipt:
        """ACK 와 이벤트 기록: 이벤트 확인·ACK 갱신·이벤트 저장을 sink 의 한 쓰기 트랜잭션에서 (MailboxSink).
        다른 연결이 같은 이벤트를 동시에 보내도 한 번만 적용됨."""
        if self.sink is None:
            return fail("permanent_failure", "unknown_request")
        from stoner import assignment
        done = self._receipt(adapter_id, "report", eid, session, "acknowledged", epoch=event.get("epoch"),
                             task=event.get("task"), effect="occurred", evidence=event.get("evidence"))

        def before() -> None:  # 쓰기 잠금을 잡은 뒤 다시 확인
            seen = self.ledger.event(ekey)
            if seen is not None:
                raise _Replay(seen)

        def after() -> None:
            self.ledger.put_event(ekey, binding, done, commit=False)

        atomic = getattr(self.sink, "atomic_events", False)
        try:
            if atomic:
                self.sink.acked(mid, session, event.get("state"), self.clock(), before=before, after=after)
            else:
                self.sink.acked(mid, session, event.get("state"), self.clock())
        except NotRecipient:
            return fail("permanent_failure", "not_recipient")
        except OutOfOrder:
            return fail("permanent_failure", "out_of_order")
        except assignment.Stale:  # 지난 epoch 의 ACK: 아무것도 안 바뀜
            return fail("stale_target", "stale_target")
        except ValueError:  # 모르는 상태
            return fail("permanent_failure", "malformed")
        if not atomic:
            self.ledger.put_event(ekey, binding, done)
        return done


# ---------- 참조 fake 어댑터 ----------

_ALL = {name: "supported" for name in engine_capabilities.CAPABILITIES}


class FakeAdapter:
    """참조 어댑터. script[(연산, request ID)] 에 예외나 결과 dict 를 넣으면 그대로 냄.
    reconciled[(연산, request ID)] 는 reconcile 답."""

    def __init__(self, identity: str, *, sessions: set[str], capabilities: dict[str, str] | None = None):
        self.identity = identity
        self._sessions = set(sessions)
        self._caps = dict(_ALL if capabilities is None else capabilities)
        self.script: dict[tuple[str, str], Any] = {}
        self.reconciled: dict[tuple[str, str], Any] = {}
        self.calls: list[Envelope] = []

    def sessions(self) -> set[str]:
        return set(self._sessions)

    def declaration(self) -> dict:
        return declaration_for(self.identity, self._caps, evidence={c: "tests/test_engine_contract.py" for c in self._caps})

    def reconcile(self, operation: str, request_id: str):
        return self.reconciled.get((operation, request_id), "unknown")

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

def db_targets(conn: sqlite3.Connection) -> Callable[..., Target | None]:
    """agent_session·assignment 로 지금 대상과 task 의 epoch. 합쳐진 세션은 이어지는 세션으로, 끝난 세션은 None.
    task 를 주면 그 task 의 최신 assignment 가 열려 있고 이 세션의 것일 때만 (세션, epoch), 아니면 None.
    for_resume: resume 전용 — 끝난 세션도 대상 (기록된 세션이면)."""
    from stoner import assignment

    def judge(session: str, task: int | None, *, ended_ok: bool) -> Target | None:
        cur = store.resolve_session(conn, session)
        row = conn.execute("SELECT ended_at FROM agent_session WHERE session_id = ?", (cur,)).fetchone()
        if not row or (row[0] is not None and not ended_ok):
            return None
        if task is None:
            return cur, None
        latest = assignment.latest(conn, task)
        if not latest or latest[3] is not None or store.resolve_session(conn, latest[1]) != cur:
            return None
        return cur, latest[0]

    def resolve(session: str, task: int | None = None) -> Target | None:
        return judge(session, task, ended_ok=False)

    resolve.for_resume = lambda session, task=None: judge(session, task, ended_ok=True)  # type: ignore[attr-defined]
    return resolve


def _recipient(conn: sqlite3.Connection, message_id: str, session: str) -> tuple | None:
    """(kind, state) — 이 세션이 실제 수신자일 때만. 세션 주소면 주소로, 그룹 주소면 이 세션의 전달 기록으로."""
    row = conn.execute("SELECT to_type, to_value, kind, state FROM message WHERE id = ?", (message_id,)).fetchone()
    if not row:
        return None
    me = store.resolve_session(conn, session)
    if row[0] == "session":
        return row[2:] if store.resolve_session(conn, row[1]) == me else None
    got = conn.execute("SELECT 1 FROM delivery WHERE message_id = ? AND session_id IN (?, ?)",
                       (message_id, session, me)).fetchone()
    return row[2:] if got else None


class MailboxSink:
    """전달·ACK 를 기존 우편함 기록으로 (mark_delivered·ack 의 epoch 확인·할 일 갱신을 그대로 씀).
    assignments: 메시지 ID → (task, epoch). 전달 표시 때 메시지마다 그 배정이 아직 이 세션의 지금 배정인지 다시 확인."""

    atomic_events = True  # acked(before=, after=): 이벤트 확인·ACK·이벤트 저장을 한 트랜잭션에서

    def __init__(self, conn: sqlite3.Connection, assignments: dict | None = None):
        self.conn = conn
        self.assignments = dict(assignments or {})

    def _assigned(self, session: str, message_ids: list[str]) -> bool:
        from stoner import assignment
        me = store.resolve_session(self.conn, session)
        for mid in message_ids:
            if mid not in self.assignments:
                continue
            task, epoch = self.assignments[mid]
            latest = assignment.latest(self.conn, task)
            if not latest or latest[0] != epoch or latest[3] is not None \
                    or store.resolve_session(self.conn, latest[1]) != me:
                return False
        return True

    def delivered(self, session: str, message_ids: list[str], adapter: str, now: float,
                  current: Callable[[], bool] | None = None) -> None:
        """대상·메시지별 배정 재확인과 전달 표시를 한 쓰기 트랜잭션에서 (확인 뒤 재배정되는 틈이 없게)."""
        from stoner import assignment
        with self.conn:
            assignment.begin(self.conn)
            if (current is not None and not current()) or not self._assigned(session, message_ids):
                raise StaleTarget(session)
            mailbox.mark_delivered(self.conn, message_ids, session, adapter, now)

    def acked(self, message_id: str, session: str, state: str | None, now: float,
              before: Callable[[], None] | None = None, after: Callable[[], None] | None = None) -> None:
        """상태 확인과 ACK 갱신을 한 쓰기 트랜잭션에서 (assignment.begin 으로 먼저 쓰기 잠금):
        확인 뒤 다른 연결이 완료를 기록하고 이 ACK 가 그걸 되돌리는 틈이 없게. 거절하면 아무것도 안 바뀜.
        before·after 는 같은 트랜잭션 안 (이벤트 중복 확인·이벤트 저장)."""
        from stoner import assignment
        with self.conn:
            assignment.begin(self.conn)
            if before is not None:
                before()
            got = _recipient(self.conn, message_id, session)
            if got is None:
                raise NotRecipient(message_id)
            kind, current = got
            if state and kind == "handoff" and state in STATE_RANK and current in STATE_RANK and state != current \
                    and (current in FINISHED or STATE_RANK[state] < STATE_RANK[current]):
                raise OutOfOrder(message_id)  # 끝난 일을 다시 열거나 working 을 accepted 로 되돌리지 않음
            mailbox.ack(self.conn, message_id, session, now, state)
            if after is not None:
                after()


# ---------- shadow: 기존 경로의 순수 해석·렌더링 ----------

def shadow_wake(conn: sqlite3.Connection, session_id: str, now: float, herdr) -> dict | None:
    """push·Claude rewake 가 지금 이 세션을 깨운다면 쓸 방식·문구와 그에 해당하는 v1 wake 봉투. 깨울 메시지가 없으면 None.
    문구는 실제 렌더러를 그대로 씀: Claude rewake 는 wait_and_wake 가 출력하는 mailbox.render, 나머지는 pending_notice.
    request ID 는 수신 세션마다 다름 (같은 그룹 메시지를 받는 두 세션의 전달이 서로의 재시도가 되지 않게).
    전송·전달 표시·대기자 변경 없음."""
    row = conn.execute("SELECT agent, pid, waiter_token, waiter_until, last_prompt_at FROM agent_session "
                       "WHERE session_id = ? AND ended_at IS NULL", (session_id,)).fetchone()
    if not row:
        return None
    agent, pid, waiter, until, prompted = row
    pending = [m for m in mailbox.pending_for(conn, session_id, now) if mailbox.wake_eligible(m)]
    if not pending:
        return None
    route = adapters.wake_route(session_id, agent, pid, waiter, until, prompted, now, herdr,
                                in_herdr=store.session_in_herdr(conn, session_id))
    ids = [m.id for m in pending]
    env = Envelope(contract=CONTRACT, request_id=push_request_id(session_id, ids, prefix="shadow"), operation="wake",
                   session=session_id, ref={"messages": ids})
    notice = (mailbox.render(pending, conn) if route.transport == "claude-rewake"
              else adapters.pending_notice(conn, session_id, pending))
    return {"transport": route.transport, "alive": route.alive, "notice": notice, "envelope": env.to_dict()}


# ---------- 활성화: 전달 방식별 설정 (기본 off, on 은 터미널 승인) ----------

TARGETS = {"codex-queue": "engine_contract_codex_queue", "cmux-message": "engine_contract_cmux_message",
           "herdr-prompt": "engine_contract_herdr_prompt"}
TARGET_VALUES = ("off", "on")
ENABLING = {key: "on" for key in TARGETS.values()}  # on 은 사람이 터미널에서 숫자로 승인해야 쓰임 (M4 와 같은 경로)
SETTINGS = {key: ("off", f"{key}: off(기본: 기존 {transport} 경로) | on(엔진 계약 경로로 전달·receipt 기록, 터미널 승인 필요)")
            for transport, key in TARGETS.items()}
_EN = {help_: f"{key}: off (default: legacy {transport} path) | on (deliver through the engine contract and record "
              "receipts; needs terminal approval)"
       for (transport, key), (_, help_) in zip(TARGETS.items(), SETTINGS.values())}
_EN["L4 전달 확인 불가: {session} 의 {transport} 전달이 접수됐는지 알 수 없어 다시 보내지 않습니다 "
    "(요청 {rid}). hook 전달 등으로 우편함에 기록되면 자동으로 끝나고, 그 전까지 이 메시지는 다시 알리지 않습니다."] = (
    "L4 delivery unconfirmed: it is unknown whether {transport} accepted the notice for {session}, so it is not resent "
    "(request {rid}). It closes on its own once the mailbox records the delivery (hook delivery etc.); until then "
    "this message is not announced again.")
_EN["L4 전달 보류: 이전 시험판 요청 {rid} 의 수신 세션을 확인할 수 없어 {session} 에 그 메시지를 "
    "다시 보내지 않습니다. 그 메시지가 전달되거나 만료되면 자동으로 풀립니다."] = (
    "L4 delivery held: the receiving session of an earlier trial request {rid} cannot be verified, so its messages "
    "are not sent to {session} again. This clears on its own once they are delivered or expire.")
_EN["L4 대체 전송 확인 불가: {session} 의 legacy 다음 경로 전달(요청 {rid})이 접수됐는지 알 수 없어 다시 보내지 "
    "않습니다. hook 전달 등으로 우편함에 기록되면 자동으로 끝납니다."] = (
    "L4 fallback unconfirmed: it is unknown whether the legacy next route accepted the notice for {session} "
    "(request {rid}), so it is not resent. It closes on its own once the mailbox records the delivery (hook delivery "
    "etc.).")
_EN["L4 대체 전송 지연: {session} 의 legacy 다음 경로(요청 {rid})가 lease 를 넘겨 결과를 기다리는 중입니다 "
    "(송신 프로세스 pid {pid}). 그 메시지는 다시 보내지 않고 hook 에도 보이지 않습니다. 그 프로세스가 끝나거나 "
    "{cap} 이 지나면 미확정으로 바꾸고 hook 전달로 넘깁니다. 바로 풀려면 pid {pid} 를 끝내세요."] = (
    "L4 fallback stalled: the legacy next route for {session} (request {rid}) ran past its lease and its result is "
    "still awaited (sending process pid {pid}). Its messages are not resent and the hook does not show them. Once "
    "that process ends or {cap} passes, the request becomes unconfirmed and hook delivery takes over. To release it "
    "now, end pid {pid}.")
_EN["L4 전달 거절(M8 enforce): {session} 의 {transport} 경로에 요구 능력 {missing} 이 "
    "없어 보내지 않았습니다 (요청 {rid}). 능력이 있는 세션으로 다시 배정하세요."] = (
    "L4 delivery refused (M8 enforce): the {transport} route of {session} lacks the required {missing}, so nothing "
    "was sent (request {rid}). Reassign to a capable session.")
t = i18n.translator(_EN)
RETENTION = 14 * 86400  # 끝난 receipt·이벤트·제출 경로 기록을 남기는 기간 (끝나지 않은 요청은 기간과 무관하게 남김)
PRUNE_EVERY = 3600.0
# fallback 점유 상한(초): 맡은 push 가 끝나면 바로 풀고, 프로세스가 죽으면 바로 무시. 살아 있는데 멈춘 호출만 이 시간 뒤 풀림
FALLBACK_LEASE = 600.0
# lease 를 넘긴 sending 점유를, 같은 프로세스가 확실히 살아 있을 때 더 기다리는 시간 (lease 끝 + 이만큼 = 처음부터 lease 의 2배).
# 정상 cmux·herdr 호출 제한은 10초라 이를 넘기면 멈춘 것으로 보고 unknown → hook 전달로 넘김
SENDING_CAP = FALLBACK_LEASE
_pruned_at: dict[str, float] = {}


def enabled_targets(conn: sqlite3.Connection) -> set[str]:
    """계약 경로로 보낼 전달 방식: 값이 on 이고 그 on 을 사람이 터미널에서 승인한 것만."""
    on = set()
    for transport, key in TARGETS.items():
        value = store.get_setting(conn, key, "off").strip()
        if value == "on" and store.command_approved(conn, key, value):
            on.add(transport)
    return on


def prune(conn: sqlite3.Connection, now: float) -> None:
    """보관 기간이 지난 끝난 기록을 한 시간에 한 번 정리 (DB 파일마다). 부른 쪽이 트랜잭션을 열고 있으면 다음으로 미룸
    (그 트랜잭션을 대신 커밋하지 않게)."""
    if conn.in_transaction:
        return
    db = str(store.db_path())
    if now - _pruned_at.get(db, 0.0) < PRUNE_EVERY:
        return
    _pruned_at[db] = now
    DbLedger(conn).prune(now - RETENTION, now)


def push_request_id(session: str, message_ids: list[str], attempt: int = 0, *, prefix: str = "push",
                    assignments: dict | None = None) -> str:
    """push 한 번의 전달 요청 ID: 수신 세션·메시지 묶음·메시지별 배정으로 고정 (재시작해도 같은 ID).
    legacy 로 넘긴 뒤의 다음 시도는 #n."""
    text = "\n".join(sorted(message_ids))
    if assignments:
        text += "\n" + json.dumps(sorted((m, list(a)) for m, a in assignments.items()))
    base = f"{prefix}:{session}:{hashlib.sha256(text.encode()).hexdigest()[:16]}"
    return base if attempt == 0 else f"{base}#{attempt}"


def message_assignments(conn: sqlite3.Connection, session: str, message_ids: list[str]) -> dict[str, tuple[int, int]]:
    """할 일에 묶인 handoff 의 지금 배정 (task, epoch) — 이 세션이 맡은 열린 배정만."""
    from stoner import assignment
    me = store.resolve_session(conn, session)
    out = {}
    for mid in message_ids:
        row = conn.execute("SELECT id FROM task WHERE handoff_id = ? ORDER BY id DESC LIMIT 1", (mid,)).fetchone()
        latest = assignment.latest(conn, row[0]) if row else None
        if latest and latest[3] is None and store.resolve_session(conn, latest[1]) == me:
            out[mid] = (row[0], latest[0])
    return out


def submitted_route(conn: sqlite3.Connection, session: str, message_ids: list[str]) -> tuple[list[str], list[dict]]:
    """보낼 때 M8 이 판정한 요구 능력(합집합)과 메시지별 경로 (engine_capabilities.record_plan)."""
    required, routes = set(), []
    for mid in message_ids:
        row = conn.execute("SELECT transport, adapter_version, required FROM engine_route "
                           "WHERE message_id = ? AND session_id = ?", (mid, session)).fetchone()
        if row:
            required.update(json.loads(row[2]))
            routes.append({"message": mid, "transport": row[0], "adapter_version": row[1]})
    return sorted(required), routes


class LegacyTransport:
    """기존 전달 방식(codex queue·cmux·herdr)을 계약 어댑터로 감쌈. identity 는 전달 방식 이름이라 delivery 기록의
    adapter 칸과 메시지 ID 가 기존과 같음. 선언은 M8 이 판정할 때 쓰는 engine_capabilities.declaration 그대로.
    perform(notice) → ok · not_run(보내지 못함: 효과 없음 확인) · unknown(보낸 뒤 응답을 잃음: 효과 모름)."""

    def __init__(self, conn, transport: str, engine: str, session: str, perform: Callable[[str], str] | None,
                 notice: str, ledger: DbLedger):
        self.identity, self.engine, self.session = transport, engine, session
        self.conn, self._perform, self._notice, self._ledger = conn, perform, notice, ledger

    def sessions(self) -> set[str]:
        return {self.session}

    def declaration(self) -> dict:
        return engine_capabilities.declaration(self.engine, self.identity)

    def wake(self, env: Envelope) -> dict:
        if self._perform is None:  # 복구 중: 새로 보내지 않음
            raise Disconnected("unknown")
        outcome = self._perform(self._notice)
        if outcome == "ok":
            return {"outcome": "delivered", "evidence": self.identity}
        if outcome == "not_run":
            raise Disconnected("none")  # 보내기 전에 실패 (실행 파일 없음 등): 다음 방식으로 넘겨도 됨
        raise Disconnected("unknown")  # 보낸 뒤 실패·타임아웃: 받는 쪽이 접수했을 수 있음

    def reconcile(self, operation: str, request_id: str) -> str:
        """전달 기록(hook 주입 등 다른 경로 포함)이 메시지 전부에 있으면 occurred, 아니면 unknown.
        받는 쪽에 접수 조회·중복 제거 키가 없으므로 시간이 지났다는 것만으로 none 이라 하지 않음."""
        ids = self._ledger.messages((self.identity, operation, request_id))
        if ids:
            got = self.conn.execute(
                f"SELECT COUNT(DISTINCT message_id) FROM delivery WHERE session_id = ? AND message_id IN "
                f"({','.join('?' * len(ids))})", (self.session, *ids)).fetchone()[0]
            if got == len(set(ids)):
                return "occurred"
        return "unknown"


def _core(conn, ledger: DbLedger, now: float, assignments: dict | None) -> Core:
    return Core(db_targets(conn), clock=lambda: now, sink=MailboxSink(conn, assignments), ledger=ledger)


@contextlib.contextmanager
def _write(conn: sqlite3.Connection):
    """쓰기 잠금을 잡은 한 트랜잭션. 부른 쪽이 이미 트랜잭션을 열었으면 그 안에서 (커밋은 부른 쪽이 함)."""
    if conn.in_transaction:
        yield
        return
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        yield


def _notify_once(conn: sqlite3.Connection, key, body: str) -> None:
    """요청마다 dispatcher 에 한 번: 알림 저장과 통지 표시를 한 트랜잭션에서 (동시 복구에서도 한 번).
    dispatcher 가 없으면 표시하지 않고 미룸 — 생긴 뒤 다음 차례에 전달."""
    with _write(conn):
        disp = mailbox._dispatcher(conn)
        row = conn.execute("SELECT notified FROM engine_receipt WHERE adapter = ? AND operation = ? AND request_id = ?",
                           tuple(key)).fetchone()
        if not disp or not row or row[0]:
            return
        mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=disp, now=time.time(),
                     subject="engine-contract " + key[2], body=body)
        conn.execute("UPDATE engine_receipt SET notified = 1 WHERE adapter = ? AND operation = ? AND request_id = ?",
                     tuple(key))


def _unconfirmed_notice(key, session: str) -> str:
    return t("L4 전달 확인 불가: {session} 의 {transport} 전달이 접수됐는지 알 수 없어 다시 보내지 않습니다 "
             "(요청 {rid}). hook 전달 등으로 우편함에 기록되면 자동으로 끝나고, 그 전까지 이 메시지는 다시 알리지 않습니다.",
             session=session[:8], transport=key[0], rid=key[2])


def restore_receipts(conn: sqlite3.Connection) -> int:
    """시험판(6e074ae) receipt 의 빈 session_id·envelope 를 검증 가능한 근거로 채움 (store.connect 의 마이그레이션 안에서,
    부른 쪽 트랜잭션으로). 근거: request ID 가 push_request_id 모양이고 그 세션·해시가 저장된 receipt 의 세션·메시지와 맞음.
    봉투는 저장된 fingerprint 에서 다시 만든 봉투의 fingerprint 가 같을 때만. 못 채운 줄은 그대로 (orphans → 실행 때 막음).
    채운 줄 수를 돌려줌.
    직전 빌드(63b1788)가 남긴 fallback 점유(소유자·만료만 있고 상태 없음)는 다음 경로를 시작했는지 기록하지 않았으므로
    미확정(unknown)으로 둠 — 그 빌드는 push 가 끝나면 소유자를 지웠으니, 소유자가 남은 줄은 끝나지 않은 push 의 것."""
    conn.execute("UPDATE engine_receipt SET fallback_state = 'unknown' WHERE fallback_state IS NULL "
                 "AND fallback_owner IS NOT NULL")
    n = 0
    for a, o, rid, text, msgs, fp in conn.execute(
            "SELECT adapter, operation, request_id, receipt, messages, fingerprint FROM engine_receipt "
            "WHERE session_id IS NULL").fetchall():
        found = _verified_binding(o, rid, text, msgs, fp)
        if found is None:
            continue
        session, envelope = found
        conn.execute("UPDATE engine_receipt SET session_id = ?, envelope = ? WHERE adapter = ? AND operation = ? "
                     "AND request_id = ? AND session_id IS NULL",
                     (session, json.dumps(envelope) if envelope else None, a, o, rid))
        n += 1
    return n


def _verified_binding(operation: str, rid: str, text: str, msgs: str, fp: str | None) -> tuple[str, dict | None] | None:
    """(세션, 봉투 또는 None) — request ID·receipt·메시지 해시가 서로 맞을 때만. 하나라도 어긋나면 None."""
    m = _RID.fullmatch(rid or "")
    if not m:
        return None
    prefix, session, attempt = m.group(1), m.group(2), int(m.group(4) or 0)
    try:
        r = _load(text)
        ids = [str(x) for x in json.loads(msgs or "[]")]
    except (ValueError, TypeError):
        return None
    if not ids or r.session != session or r.request_id != rid or r.operation != operation:
        return None
    env, assignments = None, None
    try:
        op, fsession, task, epoch, ref = json.loads(fp) if fp else (None,) * 5
    except (ValueError, TypeError):
        op = None
    if op == operation and fsession == session and isinstance(ref, dict) \
            and sorted(str(x) for x in ref.get("messages") or []) == sorted(ids):
        candidate = Envelope(contract=CONTRACT, request_id=rid, operation=op, session=session, ref=ref, task=task,
                             epoch=epoch)
        if candidate.well_formed() and candidate.fingerprint() == fp:
            env, assignments = candidate.to_dict(), ref.get("assignments")
    if rid not in {push_request_id(session, ids, attempt, prefix=prefix),
                   push_request_id(session, ids, attempt, prefix=prefix, assignments=assignments)}:
        return None
    return session, env


def _orphaned(conn: sqlite3.Connection, ledger: DbLedger, session: str, now: float) -> tuple[set[str], bool]:
    """수신 세션을 복원하지 못한 시험판 요청 중 이 세션일 수 있는 것(후보에 있거나 후보를 모름): (그 요청의 메시지 중
    이 세션에 아직 전달될 수 있는 것, 이 세션의 계약 전송을 멈출지). 메시지는 어느 경로로도 다시 보내지 않고, 다른 메일은
    그대로 진행. 메시지 ID 를 하나도 읽을 수 없을 때만 그 세션의 계약 전송을 멈춤. 요청마다 dispatcher 에 한 번 알림.
    후보마다 그 메시지가 그 세션에 전달되거나 만료·삭제되면 풀림 (그 세션이 수신자가 아니면 애초에 보낼 일이 없음)."""
    out: set[str] = set()
    pause = False
    for key, _r, ids, cands in ledger.orphans():
        if cands and session not in cands:
            continue
        live = ledger.live_messages(session, ids, now)
        if not live and ids:
            continue
        out.update(live)
        pause = pause or not ids
        _notify_once(conn, key, t("L4 전달 보류: 이전 시험판 요청 {rid} 의 수신 세션을 확인할 수 없어 {session} 에 그 메시지를 "
                                  "다시 보내지 않습니다. 그 메시지가 전달되거나 만료되면 자동으로 풀립니다.",
                                  rid=key[2], session=session[:8]))
    return out, pause


def _fallback_notice(key, session: str) -> str:
    return t("L4 대체 전송 확인 불가: {session} 의 legacy 다음 경로 전달(요청 {rid})이 접수됐는지 알 수 없어 다시 보내지 "
             "않습니다. hook 전달 등으로 우편함에 기록되면 자동으로 끝납니다.", session=session[:8], rid=key[2])


def _stalled_notice(key, session: str, owner: str, until: float) -> str:
    return t("L4 대체 전송 지연: {session} 의 legacy 다음 경로(요청 {rid})가 lease 를 넘겨 결과를 기다리는 중입니다 "
             "(송신 프로세스 pid {pid}). 그 메시지는 다시 보내지 않고 hook 에도 보이지 않습니다. 그 프로세스가 끝나거나 "
             "{cap} 이 지나면 미확정으로 바꾸고 hook 전달로 넘깁니다. 바로 풀려면 pid {pid} 를 끝내세요.",
             session=session[:8], rid=key[2], pid=_owner_pid(owner) or "?",
             cap=time.strftime("%m-%d %H:%M", time.localtime(until + SENDING_CAP)))


def fallback_holder() -> str:
    """push 한 번을 가리키는 fallback 점유자 ("pid:토큰@시작"). 시작 시각을 읽을 수 없으면 "pid:토큰".
    첫 콜론 앞은 정수 pid 그대로: 이전 빌드의 판독기(되돌림·업그레이드 중)도 살아 있는 점유자로 읽음."""
    pid = os.getpid()
    started = proc.start_id(pid)
    token = secrets.token_hex(8)
    return f"{pid}:{token}@{started}" if started else f"{pid}:{token}"


def begin_next(conn: sqlite3.Connection, holder: str, session: str, ids: list[str] | None = None,
               now: float | None = None, render: Callable[[list[str]], Any] | None = None):
    """legacy 다음 경로를 실행하기 직전 (DbLedger.begin_next). None 이면 보내지 않음 (후임이 맡음),
    아니면 (그 트랜잭션에서 다시 구한 남은 메시지, render 로 만든 알림)."""
    return DbLedger(conn).begin_next(holder, session, ids, now, render)


def finish_next(conn: sqlite3.Connection, holder: str, session: str, outcome: str) -> None:
    """legacy 다음 경로의 결과 기록 (DbLedger.finish_next). ok 면 부른 쪽이 전달 기록을 먼저 씀."""
    DbLedger(conn).finish_next(holder, session, outcome)


def finalize_fallback(conn: sqlite3.Connection, holder: str) -> None:
    """push 가 끝날 때 (DbLedger.finalize): 시작하지 않은 점유는 void, 결과 없이 끝난 sending 은 unknown."""
    DbLedger(conn).finalize(holder)


def sending_messages(conn: sqlite3.Connection, session: str, now: float) -> set[str]:
    """legacy 다음 경로가 지금 알리는 중인 이 세션의 메시지 (sending 점유, 맡은 호출이 아직 결과를 낼 수 있음 —
    _sending_live). hook·MCP 전달은 이 메시지를 건너뜀 (mailbox.claim_pending) — 알림 목록은 sending 전환 때 확정되므로.
    맡은 호출이 결과를 낼 수 없는 점유는 다음 push 가 unknown 으로 기록하며(held), unknown 은 hook 전달을 막지 않음.
    수신 hook 만 도는 동안에도 멈춘 송신자를 알리도록, lease 를 넘긴 점유를 만나면 dispatcher 에 한 번 (_notify_once —
    같은 요청의 미확정 알림과 함께 한 번). 부른 쪽 쓰기 트랜잭션 안에서."""
    out: set[str] = set()
    for a, o, rid, owner, until, msgs, notified in conn.execute(
            "SELECT adapter, operation, request_id, fallback_owner, fallback_until, messages, notified "
            "FROM engine_receipt WHERE session_id = ? AND fallback_state = 'sending'", (session,)).fetchall():
        if _sending_live(owner, until, now):
            out |= set(_ids(msgs))
            if until <= now and not notified:
                _notify_once(conn, (a, o, rid), _stalled_notice((a, o, rid), session, owner, until))
    return out


def recover(conn: sqlite3.Connection, session: str, agent: str, now: float, holder: str | None = None) -> set[str]:
    """이 세션의 끝나지 않은 계약 요청을 설정·메시지 묶음·경로와 무관하게 그 요청(같은 전달 방식·request ID·봉투)으로
    복구: 재조회(새로 보내지 않음), 확인된 전달의 우편함 반영. 아직 끝나지 않은 요청의 메시지 중 전달될 수 있는 것
    (만료·삭제·전달 전)을 돌려줌 — push 는 이 메시지만 빼고 나머지를 보냄. 다른 호출자(holder 가 아닌)가 legacy 다음
    경로로 보내는 중인 메시지와, 수신 세션을 모르는 시험판 요청의 메시지도 함께 돌려줌."""
    ledger = DbLedger(conn)
    blocked = ledger.held(session, now, holder) | _orphaned(conn, ledger, session, now)[0]
    open_ = ledger.unresolved(session)
    if not open_:
        return blocked
    engine = engine_capabilities._engine(agent)
    for key, _receipt, envelope, _notified in open_:
        if envelope is not None:
            env = Envelope.from_dict(envelope)
            core = _core(conn, ledger, now, {m: tuple(a) for m, a in (env.ref.get("assignments") or {}).items()})
            core.register(LegacyTransport(conn, key[0], engine, session, None, "", ledger))
            r = core.send(key[0], env)
            if Core._confirmed_wake(r) and ledger.is_reflected(key):
                if key[0] == "codex-queue":
                    with conn:
                        adapters.stop_waiter(conn, session)
                continue
        current = ledger.get(key)
        if current is None or not _open(current, ledger.is_reflected(key)):
            continue  # stale_target 등으로 끝남
        live = ledger.live_messages(session, ledger.messages(key), now)
        blocked.update(live)
        if live and phase(current) in ("in_flight", "unknown"):
            _notify_once(conn, key, _unconfirmed_notice(key, session))
    return blocked


def deliver(conn: sqlite3.Connection, transport: str, session: str, agent: str, pending, now: float,
            perform: Callable[[str], str], *, holder: str | None = None) -> str:
    """deliver_scoped 의 결과만 (대상 메시지 없이)."""
    return deliver_scoped(conn, transport, session, agent, pending, now, perform, holder=holder)[0]


def deliver_scoped(conn: sqlite3.Connection, transport: str, session: str, agent: str, pending, now: float,
                   perform: Callable[[str], str], *, holder: str | None = None) -> tuple[str, list]:
    """(결과, 그 결과가 다루는 메시지). "fallback"·"legacy" 의 메시지만 호출자가 다음 방식으로 보낼 수 있음:
    다른 요청이 점유했거나 이미 전달·만료된 메시지는 빠짐 (fallback 은 효과 없음이 확인된 그 요청의 메시지).
    adapters.push 가 켜진 전달 방식에 쓰는 계약 경로.
    "delivered"(우편함 반영까지 끝남) · "fallback"(효과 없음 확인, 이 호출자가 legacy 다음 방식을 맡음) ·
    "legacy"(제출 요구 없이 M8 이 이 방식의 깨우기를 인정하지 않음 — 이 방식을 기존 코드로) ·
    "wait"(효과 모름·우편함 반영 실패·대상 바뀜·M8 enforce 거절·다른 호출자가 이미 점유 — 다음 차례에 recover 가 이어 감).
    메시지 점유는 원자적: 쓰기 잠금 안에서 이미 다른 요청이 점유했거나 전달된 메시지를 빼고, 남은 메시지로 예약함.
    holder: 이 push 호출. fallback 을 맡으면 그 메시지 점유가 claimed 로 남아 다른 호출은 다음 요청 번호(#n)로 같은
    메시지를 다시 맡지 못함 (DbLedger.held). 같은 holder 의 다음 계약 경로는 그 점유를 새 요청으로 넘겨받음 (hand_over).
    수신 세션을 모르는 시험판 요청의 메시지는 빼고 보냄 (메시지 ID 를 읽을 수 없는 요청이면 이 세션은 wait)."""
    engine = engine_capabilities._engine(agent)
    decl = engine_capabilities.declaration(engine, transport)  # M8 send_plan 이 쓰는 선언
    ledger = DbLedger(conn)
    with _write(conn):
        orphaned, pause = _orphaned(conn, ledger, session, now)
        if pause:
            return "wait", []
        taken = ledger.held(session, now, holder) | orphaned
        for key, _r, _e, _n in ledger.unresolved(session):
            taken.update(ledger.messages(key))
        live = set(ledger.live_messages(session, [m.id for m in pending], now))
        pending = [m for m in pending if m.id in live and m.id not in taken]
        if not pending:
            return "wait", []
        ids = [m.id for m in pending]
        required, submitted = submitted_route(conn, session, ids)
        missing = [c for c in required if Core._status(decl, c) != "supported"]
        enforce = bool(missing) and engine_capabilities.mode(conn) == "enforce"
        if not enforce and Core._status(decl, REQUIRED["wake"]) != "supported":
            return "legacy", ids  # 제출 요구 없이 이 방식의 깨우기 능력이 없음: 요청을 만들지 않고 기존 코드 그대로
        assignments = message_assignments(conn, session, ids)
        tasks = {a for a in assignments.values()}
        task, epoch = next(iter(tasks)) if len(tasks) == 1 else (None, None)

        def rid(n: int) -> str:
            return push_request_id(session, ids, n, assignments=assignments)

        attempt = 0
        while ledger.fallback_claimed((transport, "wake", rid(attempt))):
            attempt += 1  # legacy 로 넘긴 요청은 끝: 다음 차례는 새 시도 (요청마다 legacy 는 최대 한 번)
        ref = {"messages": ids}
        if assignments:
            ref["assignments"] = {m: list(a) for m, a in assignments.items()}
        env = Envelope(contract=CONTRACT, request_id=rid(attempt), operation="wake", session=session, ref=ref,
                       task=task, epoch=epoch)
        key = (transport, "wake", env.request_id)
        if enforce:  # 보낼 때의 M8 정책을 실행 때도: enforce 면 이 방식으로 보내지 않고 기록·dispatcher 알림
            if ledger.get(key) is None:
                refused = Receipt(adapter=transport, operation="wake", request_id=env.request_id, session=session,
                                  outcome="unsupported", effect="none", error="unsupported_capability", at=now,
                                  task=task, epoch=epoch)
                conn.execute(
                    "INSERT OR IGNORE INTO engine_receipt (adapter, operation, request_id, receipt, messages, fingerprint, "
                    "route, session_id, envelope, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (*key, json.dumps(refused.to_dict()), json.dumps(ids), env.fingerprint(),
                     json.dumps({"adapter": transport, "required": required, "missing": missing, "enforce": True,
                                 "submitted": submitted}), session, json.dumps(env.to_dict()), time.time()))
                _notify_once(conn, key, t("L4 전달 거절(M8 enforce): {session} 의 {transport} 경로에 요구 능력 {missing} 이 "
                                          "없어 보내지 않았습니다 (요청 {rid}). 능력이 있는 세션으로 다시 배정하세요.",
                                          session=session[:8], transport=transport, missing=", ".join(missing),
                                          rid=env.request_id))
            return "wait", []
        core = _core(conn, ledger, now, assignments)
        notice = adapters.pending_notice(conn, session, pending)
        core.register(LegacyTransport(conn, transport, engine, session, perform, notice, ledger))
        route = {"adapter": transport, "adapter_version": decl["adapter_version"], "declaration": decl["version"],
                 "required": required, "missing": missing, "enforce": False, "submitted": submitted,
                 "rejudged": any(s["transport"] != transport or s["adapter_version"] != decl["adapter_version"]
                                 for s in submitted)}
        ledger.hand_over(holder, session)  # 이 호출이 맡은 fallback 은 이 요청이 이어 받고 결과를 기록함
        # 예약(claim)이 이 쓰기 트랜잭션을 커밋함: 점유 확인과 예약 사이에 다른 연결이 끼어들지 못함
        r = core.send(transport, env, route=route)
    if Core._confirmed_wake(r):
        if not ledger.is_reflected(key):
            return "wait", []  # 접수는 됐지만 우편함 반영 실패: 완료 표시·대기자 해제는 반영 뒤 (recover)
        if transport == "codex-queue":
            with conn:
                adapters.stop_waiter(conn, session)
        return "delivered", ids
    if may_fallback(r) and core.claim_fallback(transport, env, r, holder=holder, until=now + FALLBACK_LEASE):
        return "fallback", ledger.messages(key)  # 효과 없음이 확인된 이 요청의 메시지만 다음 방식으로
    return "wait", []
