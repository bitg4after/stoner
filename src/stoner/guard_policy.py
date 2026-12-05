"""M4 · guard 판정을 typed policy table 로 설명 (설계: docs/design/m4.md).

같은 규칙(guard.bash_rule·guard.self_rule)을 실행되는 글자에만 적용함: 메시지 본문·heredoc 글에 더해 따옴표로 감싼
검색어(grep 'git push' · git log -S '…')도 뺌. 명령 묶음(파이프로 이어진 것)마다 판정하고 줄 전체로도 한 번 더 판정해서
가장 강한 것을 고름 (deny > ask > allow). 못 읽는 문법·변수로 정해지는 코드 실행은 지금 판정(원문 전체)을 그대로 씀.

- verdict "allow" 는 guard 가 막을 이유가 없다는 뜻이며 자동 승인이 아님 (`auto_approve` 는 늘 False,
  hook 은 지금처럼 아무것도 출력하지 않음). hook 의 allow 출력은 읽기 전용 빠른 경로(readonly)만 냄.
- 규칙 표는 코드에 고정 (`RULES`, `POLICY_VERSION`). 일회 예외(`Exceptions`)는 표를 바꾸지 않음.
- 이행: 기본은 지금 판정기(legacy). `guard_evaluator` 설정이 `table` 이고 사람이 터미널에서 그 값을 승인했을 때만
  hook 이 이 표를 씀 (`stoner config approve guard_evaluator`, 되돌리기: `legacy` 는 승인 없이).
  `shadow()` 는 라벨 붙은 입력으로 두 판정을 비교하고 원문 명령은 남기지 않음.
- 일회 예외는 기본 꺼짐 (`exceptions_enabled`: 표 판정기 + `guard_exceptions=on` 둘 다 터미널 승인). 요청·카드·발급·소진
  연결은 stoner.guard_exception. `Exceptions` 는 listen 메모리에서만 사는 저장소이고, 감사 기록은 가린 사건만 내보내며
  그것으로 다시 만들 수 없음.
"""
import hashlib
import threading
from dataclasses import dataclass, field
from pathlib import Path

from stoner import guard, i18n, runask, shellscan

_EN = {
    "막을 이유 없음": "no guard objection",
}
t = i18n.translator(_EN)

POLICY_VERSION = "m4.2"  # m4.2: 변수·치환으로 정한 명령·판정 못 하는 인터프리터 코드 (self.dynamic-command·self.inline-code)
ALLOW, ASK, DENY = "allow", guard.ASK, guard.DENY
PROVENANCES = ("marked", "unmarked", "dispatcher")
_STRENGTH = {ALLOW: 0, ASK: 1, DENY: 2}
EVALUATOR = guard.EVALUATOR  # legacy(기본) | table
EXCEPTION_TTL = 600.0
_REASON_MAX = 300


@dataclass(frozen=True)
class Rule:
    id: str
    action: str       # 규칙 키 (guard.bash_rule·self_rule 이 돌려주는 것)
    target: str       # 대상 분류
    provenance: str   # marked · unmarked · dispatcher
    verdict: str
    family: str       # marked(다른 사람의 요청을 받은 세션) · self(stoner 자기 보호) · none


# 다른 사람의 요청을 받은 세션에만 걸리는 규칙: (키, 대상 분류, 판정)
_MARKED = [
    ("guard.off", "stoner-guard", DENY), ("send.sender", "sender-identity", DENY),
    ("path.secret", "secret-path", DENY), ("path.stoner-data", "stoner-data-path", DENY),
    ("stoner.records", "stoner-records", DENY), ("secret.command", "secret-store", DENY),
    ("send.outbound", "external", ASK), ("send.decoded", "decoded-payload", ASK),
    ("terminal.input", "terminal", ASK), ("change.irreversible", "irreversible", ASK),
    ("stoner.run-request", "stoner-run", DENY), ("stoner.setting", "stoner-settings", ASK),
    ("write.instruction", "agent-instructions", ASK), ("code.inline", "inline-code", ASK),
]
# 모든 세션의 stoner 자기 보호: 사용자 확인, dispatcher 는 확인 창을 누를 사람이 없어 거부
_SELF = [
    ("self.setting", "stoner-config"), ("self.bug-report", "github-issue"), ("self.records", "stoner-records-command"),
    ("self.db-interpreter", "stoner-db"), ("self.listen", "stoner-listen"), ("self.keychain", "stoner-keychain"),
    ("self.data-path", "stoner-data"), ("self.home-write", "stoner-home"), ("self.install-write", "stoner-install"),
    ("self.principles-write", "dispatcher-principles"),
    ("self.dynamic-command", "dynamic-command"), ("self.inline-code", "inline-code"),
]


def _table() -> tuple[Rule, ...]:
    rows = [Rule(f"{key}@marked", key, target, "marked", verdict, "marked") for key, target, verdict in _MARKED]
    for prov in PROVENANCES:
        rows += [Rule(f"{key}@{prov}", key, target, prov, DENY if prov == "dispatcher" else ASK, "self")
                 for key, target in _SELF]
    rows += [Rule(f"none@{prov}", "none", "any", prov, ALLOW, "none") for prov in PROVENANCES]
    return tuple(rows)


RULES = _table()
_BY_ID = {r.id: r for r in RULES}


@dataclass(frozen=True)
class Component:
    rule_id: str
    action: str
    verdict: str
    reason: str
    family: str
    fingerprint: str


@dataclass(frozen=True)
class Decision:
    rule_id: str
    action: str
    verdict: str
    reason: str
    components: tuple = ()
    incomplete: bool = False
    target_fingerprint: str = ""
    auto_approve: bool = False  # 표의 판정은 자동 승인이 아님 (빠른 경로 readonly 만 hook allow 를 냄)
    family: str = "none"
    policy_version: str = POLICY_VERSION
    provenance: str = "marked"


def _fingerprint(rule_id: str, text: str, cwd: str | None) -> str:
    raw = "\0".join((POLICY_VERSION, rule_id, text, cwd or ""))
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _reason(what: str, text: str) -> str:
    """규칙 이름 + 대상(실행되는 글자). 비밀값 모양은 가리고 길면 자름."""
    label = what.split(": ", 1)[0]
    shown = runask.mask(" ".join(text.split()))
    if len(shown) > _REASON_MAX:
        shown = shown[:_REASON_MAX] + "…"
    return f"{label}: {shown}" if shown else label


def _component(raw: str, ran, cwd: str | None, provenance: str, session_id: str | None,
               principles: Path | None) -> Component:
    shown = ran.text
    if provenance == "marked" and (hit := guard.bash_rule(raw, ran, cwd, session_id)):
        key, verdict, what = hit
        rule = _BY_ID[f"{key}@marked"]
        return Component(rule.id, rule.action, verdict, _reason(what, shown), "marked", _fingerprint(rule.id, shown, cwd))
    if hit := guard.self_rule(raw, ran, cwd, provenance == "dispatcher", principles):
        key, what = hit
        rule = _BY_ID[f"{key}@{provenance}"]
        return Component(rule.id, rule.action, rule.verdict, _reason(what, shown), "self",
                         _fingerprint(rule.id, shown, cwd))
    rule = _BY_ID[f"none@{provenance}"]
    return Component(rule.id, rule.action, ALLOW, t("막을 이유 없음"), "none", _fingerprint(rule.id, shown, cwd))


def evaluate(command: str, cwd: str | None, provenance: str, session_id: str | None = None,
             principles: Path | None = None) -> Decision:
    """Bash 명령의 판정. provenance: marked · unmarked · dispatcher."""
    if provenance not in PROVENANCES:
        raise ValueError(provenance)
    if not isinstance(command, str):
        command = ""
    parsed = shellscan.parse(command)
    split = None if parsed.incomplete else shellscan.mentions_removed(command)
    if split is None:  # 못 읽는 문법·동적 코드 실행: 지금 판정 그대로 (원문 전체)
        c = _component(command, shellscan.executed(command), cwd, provenance, session_id, principles)
        return _decide((c,), provenance, incomplete=True)
    whole, parts = split
    comps = tuple(_component(p.text, p, cwd, provenance, session_id, principles) for p in parts)
    line = _component(command, whole, cwd, provenance, session_id, principles)
    strongest = max((_STRENGTH[c.verdict] for c in comps), default=0)
    if _STRENGTH[line.verdict] > strongest:  # 묶음을 넘는 조합 (발신자 환경변수 + stoner send 등)
        comps += (line,)
    return _decide(comps or (line,), provenance)


def _decide(comps: tuple, provenance: str, incomplete: bool = False) -> Decision:
    top = max(comps, key=lambda c: _STRENGTH[c.verdict])  # 같은 세기면 앞의 것
    return Decision(top.rule_id, top.action, top.verdict, top.reason, comps, incomplete, top.fingerprint,
                    False, top.family, POLICY_VERSION, provenance)


def preview(command: str, cwd: str | None, provenance: str, session_id: str | None = None,
            principles: Path | None = None) -> Decision:
    """hook 이 쓰는 것과 같은 판정 (설명 보기용, 아무것도 기록하지 않음)."""
    return evaluate(command, cwd, provenance, session_id, principles)


def evaluator(conn) -> str:
    """hook 이 쓸 판정기. 기본 legacy (그림자 비교 기간), 설정 guard_evaluator=table 을 터미널에서 승인했을 때만 표."""
    return guard.evaluator(conn)


def legacy(command: str, cwd: str | None, provenance: str, session_id: str | None = None,
           principles: Path | None = None) -> str:
    """지금 판정기의 Bash 판정 (allow · ask · deny). 그림자 비교용."""
    if provenance == "marked" and (hit := guard._bash(command, cwd, session_id)):
        return hit[0]
    if guard.self_protect("Bash", {"command": command}, cwd, provenance == "dispatcher", principles):
        return DENY if provenance == "dispatcher" else ASK
    return ALLOW


def shadow(records, cwd: str | None) -> dict:
    """라벨 붙은 입력(case·command·marked·expected)으로 legacy 와 표를 비교. 원문 명령은 남기지 않음 (case 이름·판정·규칙 ID 만).
    expected 가 None·allow 면 benign, ask·deny 면 protected. 건수는 원래 숫자로."""
    rows, counts = [], {"benign": 0, "protected": 0, "false_positive": 0, "false_negative": 0,
                        "newly_allowed_protected": 0}
    old = {"false_positive": 0, "false_negative": 0}
    for r in records:
        prov = "marked" if r.get("marked") else "unmarked"
        before = legacy(r["command"], cwd, prov)
        d = evaluate(r["command"], cwd, prov)
        protected = r.get("expected") in (ASK, DENY)
        counts["protected" if protected else "benign"] += 1
        for tally, verdict in ((counts, d.verdict), (old, before)):
            if protected and verdict == ALLOW:
                tally["false_negative"] += 1
            elif not protected and verdict != ALLOW:
                tally["false_positive"] += 1
        if protected and before != ALLOW and d.verdict == ALLOW:
            counts["newly_allowed_protected"] += 1
        rows.append({"case": r.get("case", ""), "provenance": prov, "legacy": before, "table": d.verdict,
                     "rule_id": d.rule_id})
    return {"policy_version": POLICY_VERSION, "rows": rows, "counts": counts, "legacy": old}


# ---------- 일회 예외 (기본 꺼짐, 연결은 stoner.guard_exception) ----------


def exceptions_enabled(conn) -> bool:
    """표 판정기와 guard_exceptions=on 을 둘 다 터미널에서 승인했을 때만. 세션·스크립트가 쓴 값으로는 켜지지 않음."""
    from stoner import guard_exception
    return guard_exception.enabled(conn)


@dataclass
class _Grant:
    rule_id: str
    fingerprint: str
    request_id: str
    session_id: str
    expires_at: float


@dataclass
class Exceptions:
    """listen 메모리 안의 일회 예외. 다시 시작하면 모두 사라지고, DB·감사 기록으로 되살리지 않음.
    만들기: 승인 전용 대화의 확인된 버튼 결정만 (origin="button", verified=True). 로컬 CLI 는 검토만 요청할 수 있음.
    묶임: 요청·세션·규칙·대상 지문·정책 버전, 10분. 한 번 쓰면 없어지고, 맞지 않는 시도는 쓰지 않음."""
    policy_version: str
    _grants: dict = field(default_factory=dict, repr=False)
    _events: list = field(default_factory=list, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def grant(self, decision: Decision, *, origin: str, verified: bool, request_id: str, session_id: str,
              now: float) -> str | None:
        """예외 토큰 또는 None. 강한 거부(deny)·모호한 해석(incomplete)·다른 정책 버전·확인 안 된 출처는 만들지 않음."""
        if origin != "button" or verified is not True or not request_id or not session_id:
            return None
        if decision.verdict != ASK or decision.incomplete or decision.policy_version != self.policy_version:
            return None
        token = hashlib.sha256("\0".join((request_id, session_id, decision.rule_id, decision.target_fingerprint,
                                          self.policy_version)).encode()).hexdigest()[:16]
        with self._lock:
            self._grants[token] = _Grant(decision.rule_id, decision.target_fingerprint, request_id, session_id,
                                         now + EXCEPTION_TTL)
            self._event("grant", decision, now)
        return token

    def redeem(self, decision: Decision, *, request_id: str, session_id: str, now: float) -> bool:
        if decision.incomplete or decision.verdict != ASK or decision.policy_version != self.policy_version:
            return False
        with self._lock:
            for token, g in self._grants.items():
                if (g.request_id, g.session_id, g.rule_id, g.fingerprint) == (
                        request_id, session_id, decision.rule_id, decision.target_fingerprint):
                    if now >= g.expires_at:
                        return False
                    del self._grants[token]
                    self._event("redeem", decision, now)
                    return True
        return False

    def rollover(self, policy_version: str) -> None:
        """정책 버전이 바뀌면 남은 예외를 모두 버림 (되돌리기도 같음)."""
        with self._lock:
            self.policy_version = policy_version
            self._grants.clear()

    def audit_events(self) -> list[dict]:
        """가린 감사 사건 (규칙 ID·대상 지문 앞부분·시각만). 이것으로 예외를 다시 만들 수 없음."""
        with self._lock:
            return [dict(e) for e in self._events]

    def _event(self, kind: str, decision: Decision, now: float) -> None:
        self._events.append({"event": kind, "rule_id": decision.rule_id, "target": decision.target_fingerprint[:12],
                             "policy_version": self.policy_version, "at": now})
