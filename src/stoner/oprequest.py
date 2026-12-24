"""S9 일회 승인: 거부된 동작 하나를 사용자 승인 전용 대화(userrun 의 run_chat)에서 한 번만 허락받음 (docs/design/s9-approval-path.md).

지금 연결된 동작 (close 는 후속):
- attachment: `send --attach` 가 허용 폴더(report 폴더·attach_dirs) 밖이라 거부한 파일 하나를 채널 기본 대화로 보냄
- launch: `send --to new:<폴더>` 가 작업 폴더 밖이라 거부한 새 작업 세션 띄우기
- scope: M3 범위 반복 승인 (`stoner scope request`, scope.issue)
- guard-exception: M4 일회 예외 (`stoner exception request`, guard_exception.grant). 표 판정기가 확인을 띄운 명령 하나를
  10분 안에 한 번 guard 가 막지 않게 함 (자동 승인 아님)

지키는 것:
- 요청은 사용자 승인 원격 실행이 켜져 있을 때(userrun.load)만 만듦. 꺼져 있으면 지금처럼 거부만 (원래 거부 문구는 그대로,
  같은 줄 끝에 요청 ID 만 붙임). 비밀 파일·보호 폴더·다른 사람 요청을 처리 중인 세션은 요청을 만들지 않음 (fail closed)
- operation_request 행은 표시·감사용. 코드·실행할 대상(파일 바이트·폴더 identity·보낼 곳)은 카드를 올린 listen 메모리(_pins)에만
  고정하고, DB 행을 고쳐도 승인·보낼 곳·만료가 바뀌지 않음. 코드는 DB·로그·다른 대화에 남기지 않음
- 코드 입력은 userrun.channel_command 의 검증(허용 사용자 → 설정 승인 → 승인 전용 대화 → 직접 입력 → 승인 사용자)을 거친 것만.
  1회용(받으면 바로 메모리에서 지움), 유효 10분(누를 때와 실행 직전 모두 확인). 같은 코드를 다시 넣으면 이미 처리된 결과만 알림
- 실행 직전 다시 확인: 승인 대화 설정·인원, 파일 실제 경로·바이트 sha256, 보낼 곳, 폴더 identity. 하나라도 다르면 실행하지 않음
- 실행 중 채널 오류·listen 재시작은 execution-unknown 으로 닫고 다시 보내지 않음 (애매한 첨부·띄우기는 재실행 안 함)

상태 (M2 원장 이름): requested → presented → approved(result_ref 가 있으면 완료) / declined(사용자 거절) /
expired(만료·listen 재시작) / revoked(재확인 실패·설정 꺼짐·카드에 다 안 들어감 등 stoner 가 거둠) / execution-unknown"""
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
from dataclasses import dataclass, field
from pathlib import Path

from stoner import i18n, store
from stoner.channels import ChannelError

_EN = {
    "일회 승인 요청 #{id} (승인 전용 대화에서 사용자가 10분 안에 승인하면 한 번만 실행 · "
    "다른 길로 맡겼으면 거두기: stoner request cancel {id})":
        "one-time approval request #{id} (runs once if the user approves it in the approval conversation within 10 "
        "minutes · if you hand the work off another way, withdraw it: stoner request cancel {id})",
    "📎 일회 승인 요청 #{id} — 허용 폴더 밖 첨부를 한 번 보냄": "📎 One-time approval #{id} — send one attachment from outside the allowed folders",
    "🚀 일회 승인 요청 #{id} — 작업 폴더 밖에서 새 작업 세션을 한 번 띄움":
        "🚀 One-time approval #{id} — launch one worker session outside the work folder",
    "파일: `{path}`": "File: `{path}`",
    "폴더: `{path}`": "Folder: `{path}`",
    "크기 {size}바이트 · sha256 `{sha}`": "Size {size} bytes · sha256 `{sha}`",
    "넘길 일 sha256 `{sha}` · 엔진 {engine}": "Handoff sha256 `{sha}` · engine {engine}",
    "작업 모델: {model}": "Worker model: {model}",
    "추론 강도: {effort}": "Reasoning effort: {effort}",
    "보낼 곳: {dest}": "Destination: {dest}",
    "요청한 쪽 (스스로 적은 값, 확인 안 됨): {who}": "Requested by (self-reported, unverified): {who}",
    "함께 보낼 글 (에이전트가 씀): {body}": "Accompanying text (written by the agent): {body}",
    "미리 보기 (앞 {shown}줄 / 전체 {n}줄, 비밀값 모양은 가림):": "Preview (first {shown} of {n} lines, secret-looking values masked):",
    "… 나머지 {more}줄 생략 (전체 {n}줄)": "… {more} more lines omitted ({n} in total)",
    "이진 파일 — 미리 보기 없음": "binary file — no preview",
    "넘길 일 (앞 {shown}줄 / 전체 {n}줄):": "Handoff (first {shown} of {n} lines):",
    "승인하면 이 대상에만 한 번 실행. 아래 명령을 복사해 이 대화에 입력 (만료 {at}):":
        "Approving runs this exact target once. Copy the command below into this conversation (expires {at}):",
    "거절: `/run no {code}`": "Decline: `/run no {code}`",
    "이 폴더를 항상 허용하고 띄우기 (추가 작업 루트에 더함): `/run always {code}`":
        "Launch and always allow this folder (adds it to trusted_roots): `/run always {code}`",
    "/run always 는 작업 폴더 밖 새 작업 세션 카드의 코드에만 씀":
        "/run always only works with the code of a card for launching a worker outside the work folder",
    "📌 #{id} 이 폴더를 항상 허용: {path}": "📌 #{id} this folder is now always allowed: {path}",
    "⚠️ #{id} 항상 허용 안 함: {why}": "⚠️ #{id} not always allowed: {why}",
    "#{id} 코드 무효: {why}": "#{id} code void: {why}",
    "✅ #{id} 승인 — 실행 직전 대상을 다시 확인한 뒤 결과를 여기로 알림":
        "✅ #{id} approved — the target is rechecked right before running and the result is posted here",
    "❌ #{id} 거절함": "❌ #{id} declined",
    "#{id} 는 이미 처리됨 ({state})": "#{id} was already handled ({state})",
    "#{id} 만료됨": "#{id} expired",
    "#{id} 는 취소됐거나 이미 처리됨": "#{id} was canceled or already handled",
    "📎 #{id} 보냄: {dest}": "📎 #{id} sent: {dest}",
    "🚀 #{id} 새 작업 세션 띄움: {sid}": "🚀 #{id} launched a worker session: {sid}",
    "⚠️ #{id} 실행 안 함: {why}": "⚠️ #{id} not run: {why}",
    "⚠️ #{id} 결과 모름 (다시 시도하지 않음): {err}": "⚠️ #{id} outcome unknown (not retried): {err}",
    "[stoner 일회 승인] #{id} {what}": "[stoner one-time approval] #{id} {what}",
    "만료": "expired",
    "요청 닫힘": "request closed",
    "사용자가 거절": "declined by the user",
    "원격 실행이 꺼짐 ({why})": "remote run is off ({why})",
    "listen 이 다시 시작돼 코드가 사라짐": "listen restarted and the code is gone",
    "listen 이 다시 시작돼 결과를 모름": "listen restarted and the outcome is unknown",
    "요청 행이 listen 밖에서 바뀜": "the request row was changed outside listen",
    "승인 카드 한 글에 대상 설명이 다 들어가지 않음 (자르지 않고 거둠)":
        "the target descriptor does not fit in one approval post (withdrawn rather than truncated)",
    "경로에 보이지 않는 문자·백틱이 있음": "the path has invisible characters or backticks",
    "승인 대화 설정이 바뀜": "the approval conversation setting changed",
    "승인 대화 인원이 맞지 않음: {why}": "approval conversation membership is wrong: {why}",
    "보낼 곳이 바뀜 ({old} → {new})": "the destination changed ({old} → {new})",
    "파일이 바뀜 (sha256 {old} → {new})": "the file changed (sha256 {old} → {new})",
    "파일 실제 경로가 바뀜: {path}": "the file's real path changed: {path}",
    "파일을 읽을 수 없음: {err}": "cannot read the file: {err}",
    "비밀 파일·보호 폴더": "secret file or protected folder",
    "폴더가 바뀜: {path}": "the folder changed: {path}",
    "넘길 일 내용이 기록과 다름": "the handoff content differs from the record",
    "채널이 다름 ({channel})": "different channel ({channel})",
    "승인 요청을 올리지 못함: {err}": "could not post the approval request: {err}",
    "횟수는 1~{n}": "uses must be 1..{n}",
    "기한은 {n}시간 이하": "the deadline must be at most {n} hours away",
    "폴더를 읽을 수 없음: {path}": "cannot read the folder: {path}",
    "이 명령은 범위로 묶을 수 없음 (git push --force-with-lease=<ref>:<sha> <remote> <커밋 전체 sha>:<ref> 모양만 — HEAD·"
    "브랜치 이름은 안 됨, push 를 다른 곳으로 보내거나 다른 프로그램을 실행하는 설정·훅이 없어야 함)":
        "this command cannot be scoped (only git push --force-with-lease=<ref>:<sha> <remote> <full commit sha>:<ref> — "
        "not HEAD or a branch name — with no setting or hook that redirects the push or runs another program)",
    "범위 승인 요청을 만들 수 없음 (실행 승인이 꺼졌거나, 보호 중인 세션이 있거나, 열린 요청이 많음)":
        "cannot create a scoped approval request (run approvals are off, a guarded session is open, or too many "
        "requests are open)",
    "범위 요청 내용이 기록과 다름": "the scope request differs from the record",
    "push 대상이 바뀜 (저장소·remote·URL·ref·배정)": "the push target changed (repository, remote, URL, ref or assignment)",
    "범위 기한이 이미 지남": "the scope deadline has already passed",
    "🔁 범위 승인 요청 #{id} — 이 push 를 기한까지 정한 횟수만 확인창 없이 허용":
        "🔁 Scoped approval #{id} — allow this push without a prompt, a set number of times until the deadline",
    "저장소: `{path}`": "Repository: `{path}`",
    "세션: `{sid}` · 할 일 배정: {epoch}": "Session: `{sid}` · task assignment: {epoch}",
    "force push·다른 ref·다른 remote·다른 세션은 덮지 않음. 끄기: `/run revoke <범위 ID>` · `/run off`":
        "Does not cover a force push, another ref, another remote or another session. Turn off: "
        "`/run revoke <scope ID>` · `/run off`",
    "승인하면 이 범위를 만듦 (listen 이 다시 뜨면 사라짐). 아래 명령을 복사해 이 대화에 입력 (만료 {at}):":
        "Approving creates this scope (gone when listen restarts). Copy the command below into this conversation "
        "(expires {at}):",
    "다른 사람의 요청을 처리 중인 세션": "the session is handling someone else's request",
    "🔁 #{id} 범위 #{sid} 만듦: {what}": "🔁 #{id} created scope #{sid}: {what}",
    "일회 예외가 꺼져 있음 (guard_evaluator=table·guard_exceptions=on 을 터미널에서 승인해야 함)":
        "one-time exceptions are off (approve guard_evaluator=table and guard_exceptions=on in a terminal)",
    "일회 예외 요청을 만들 수 없음 (실행 승인이 꺼졌거나, 보호 중인 세션이 있거나, 열린 요청이 많음)":
        "cannot create the one-time exception request (run approvals are off, a session is guarded, or too many "
        "requests are open)",
    "🛡 일회 예외 요청 #{id} — 이 명령의 guard 확인을 10분 안에 한 번만 건너뜀":
        "🛡 One-time exception #{id} — skip the guard check for this command once within 10 minutes",
    "규칙: `{rule}` · 정책 {version}": "Rule: `{rule}` · policy {version}",
    "이유: {reason}": "Reason: {reason}",
    "명령 (비밀값 모양은 가림):": "Command (secret-looking values masked):",
    "세션: `{sid}`": "Session: `{sid}`",
    "Claude Code 의 권한 확인은 그대로. 다른 명령·다른 대상·다른 세션·차단(deny)은 덮지 않음":
        "Claude Code's own permission check still applies. Does not cover another command, target or session, or "
        "a block (deny)",
    "승인하면 이 예외를 만듦 (listen 이 다시 뜨면 사라짐). 아래 명령을 복사해 이 대화에 입력 (만료 {at}):":
        "Approving creates this exception (gone when listen restarts). Copy the command below into this "
        "conversation (expires {at}):",
    "일회 예외 요청 내용이 기록과 다름": "the one-time exception request differs from the record",
    "일회 예외를 만들 수 없음": "could not create the one-time exception",
    "일회 예외는 카드의 버튼으로만 승인": "one-time exceptions are approved only with the card's button",
    "승인은 아래 버튼으로만 (코드 입력으로는 안 됨). 만들면 listen 이 다시 뜰 때 사라짐 (만료 {at})":
        "Approve only with the buttons below (typing a code does not work). Gone when listen restarts (expires {at})",
    "버튼을 달 수 없는 채널이거나 버튼 승인이 꺼짐 (일회 예외는 버튼으로만 승인)":
        "this channel cannot show buttons or button approval is off (one-time exceptions are approved only with a "
        "button)",
    "✅ 한 번 허용": "✅ Allow once",
    "❌ 거절": "❌ Decline",
    "이미 처리됐거나 만료된 버튼": "button already handled or expired",
    "승인 대화 인원을 아직 확인하지 못함 — 잠시 뒤 다시 누름": "approval conversation members not checked yet — press again shortly",
    "버튼이 바뀜 — 봇 토큰 유출 의심, 요청 취소": "buttons were changed — possible bot token leak, request canceled",
    "거부: {why}": "Refused: {why}",
    "🛡 #{id} 일회 예외 만듦: `{rule}` (10분 안에 한 번)": "🛡 #{id} created a one-time exception: `{rule}` (once within 10 minutes)",
    "같은 일({ref})을 이미 할 일 #{task} 로 세션 {sid} 가 맡고 있음 (중복 기동 안 함)":
        "the same work ({ref}) is already held as task #{task} by session {sid} (not launching a duplicate)",
    "요청한 쪽이 취소": "canceled by the requester",
    "#{id} 는 이미 처리됨 ({state}) — 취소할 수 없음": "#{id} was already handled ({state}) — cannot cancel",
    "#{id} 는 요청한 세션만 취소할 수 있음": "only the session that made #{id} can cancel it",
    "일회 승인 요청 #{id} 없음": "no one-time approval request #{id}",
}
t = i18n.translator(_EN)

TTL = 600.0                       # 일회 승인 10분 (등록한 run 의 기본 30분과 별개)
MAX_OPEN = 5                      # 열린 요청 수 상한 (승인 대화 도배 방지)
PREVIEW_LINES, PREVIEW_CHARS = 3, 120
BODY_CHARS = 300
POST_ATTEMPTS = 3
OPEN = ("requested", "presented")
FINAL = ("approved", "declined", "expired", "revoked", "execution-unknown")
COLUMNS = ("id", "kind", "requester", "canonical_subject", "destination", "payload_digest", "created_at", "expires_at",
           "state", "source_message", "result_ref", "payload", "boot", "thread_ref", "external_id", "attempts",
           "decided_by", "decided_at", "error")


@dataclass
class Pin:
    """카드를 올릴 때 listen 이 메모리에 고정한 대상. 사람이 본 것 = 실행되는 것."""
    id: str
    kind: str
    code: str = field(repr=False)
    subject: str                   # 실제 경로 (파일·폴더)
    digest: str                    # 파일 바이트 또는 넘길 일의 sha256
    destination: str
    channel: str
    thread_ref: str                # 승인 전용 대화
    expires_at: float
    requester: str
    payload: dict = field(repr=False)
    data: bytes = field(default=b"", repr=False)   # attachment: 보낼 바이트
    identity: tuple = ()           # launch: (st_dev, st_ino)
    external_id: str | None = None
    nonce: str | None = field(default=None, repr=False)  # guard-exception: 카드 버튼의 1회용 값
    shown: str = field(default="", repr=False)            # guard-exception: 카드에 단 버튼 (바꿔치기 확인)
    via: str = ""                                         # 승인이 지나온 길: button (guard-exception 은 이것만 받음)
    always: bool = False                                  # launch: `/run always` — 띄운 뒤 그 폴더를 추가 작업 루트로


_pins: dict[str, Pin] = {}         # 요청 ID → Pin (이 listen 프로세스 메모리에만)
_ready: list[tuple[Pin, str]] = []  # 코드가 맞아 다음 관리 회차에 실행할 것 (Pin, 승인한 사람)
_used: dict[str, tuple[str, float]] = {}  # 쓴 코드 → (요청 ID, 잊을 시각): 다시 입력하면 결과만 알림
_retired: list[Pin] = []           # 닫힌 카드: 다음 회차에 코드 글을 '무효' 로 고침
_state = {"boot": None}


def _lock():
    from stoner import userrun
    return userrun._lock


def reset() -> None:
    with _lock():
        _pins.clear()
        _ready.clear()
        _used.clear()
        _retired.clear()
        _state["boot"] = None


def codes() -> set[str]:
    with _lock():
        return {p.code for p in _pins.values() if p.code}  # guard-exception 카드는 코드가 없음 (버튼만)


def _boot() -> str:
    from stoner import userrun
    return userrun.BOOT


# ---------- 대상 판정 ----------

def sensitive(p: Path) -> bool:
    """비밀 파일 이름 또는 보호 폴더(비밀값·에이전트 설정·stoner 데이터) 안·그 자체."""
    from stoner import guard, readonly
    if guard._SECRET_NAME.match(p.name):
        return True
    return any(readonly._under(p, d) or readonly._under(d, p) and p.is_dir()
               for d in readonly._sensitive() + readonly._stoner_data())


def _bad_path(p: Path) -> bool:
    from stoner import userrun
    return "`" in str(p) or userrun.hidden_char(str(p)) is not None


def _destination(conn, channel: str) -> str | None:
    thread = store.get_setting(conn, f"{channel}_chat", "").strip()
    return f"{channel}:{thread}" if thread else None


def _identity(p: Path) -> list[int]:
    st = os.stat(p)
    return [st.st_dev, st.st_ino]


def _launch_digest(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _read(path: str) -> bytes:
    """링크를 따라가지 않고 일반 파일만 읽음. 아니면 OSError·ValueError."""
    from stoner import mailbox
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("not a regular file")
        data = f.read(mailbox.ATTACH_MAX + 1)
    if len(data) > mailbox.ATTACH_MAX:
        raise ValueError("too large")
    return data


# ---------- 요청 (에이전트 CLI: 거부 직후) ----------

def _may_request(conn, requester: str, now: float) -> bool:
    from stoner import mailbox, userrun
    cfg, _ = userrun.load(conn)
    if cfg is None or mailbox._guarded_send(conn, requester, now):
        return False
    if conn.execute("SELECT 1 FROM session_guard g JOIN agent_session s ON s.session_id = g.session_id "
                    "WHERE s.ended_at IS NULL LIMIT 1").fetchone():
        return False  # 다른 사람의 요청을 처리 중인 세션이 있는 동안은 (userrun.request 와 같은 이유)
    marks = ",".join("?" * len(OPEN))
    n = conn.execute(f"SELECT COUNT(*) FROM operation_request WHERE state IN ({marks}) AND expires_at > ?",
                     (*OPEN, now)).fetchone()[0]
    return n < MAX_OPEN


def _insert(conn, kind: str, requester: str, subject: str, destination: str, digest: str, payload: dict,
            now: float, source: str | None) -> str:
    marks = ",".join("?" * len(OPEN))
    same = conn.execute(f"SELECT id FROM operation_request WHERE kind = ? AND requester = ? AND canonical_subject = ? "
                        f"AND destination = ? AND payload_digest = ? AND state IN ({marks}) AND expires_at > ?",
                        (kind, requester, subject, destination, digest, *OPEN, now)).fetchone()
    if same:
        return same[0]
    while True:
        rid = secrets.token_hex(3)
        if not conn.execute("SELECT 1 FROM operation_request WHERE id = ?", (rid,)).fetchone():
            break
    conn.execute("INSERT INTO operation_request (id, kind, requester, canonical_subject, destination, payload_digest, "
                 "created_at, expires_at, state, source_message, payload) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'requested', ?, ?)",
                 (rid, kind, requester, subject, destination, digest, now, now + TTL, source,
                  json.dumps(payload, ensure_ascii=False)))
    _event(conn, now, rid, "requested", source="cli", kind=kind, subject=subject, destination=destination,
           digest=digest, requester=requester)
    return rid


def request_attachment(conn, requester: str, to_value: str, path: str, body: str, now: float,
                       source: str | None = None) -> str | None:
    """허용 폴더 밖이라 거부된 첨부 하나 → 요청 ID. 요청을 만들 수 없으면 None (원래 거부만)."""
    from stoner import mailbox
    try:
        p = Path(path).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None
    channel = (to_value or "").strip()
    if ":" in channel or sensitive(p) or _bad_path(p) or not _may_request(conn, requester, now):
        return None
    from stoner import userrun
    cfg, _ = userrun.load(conn)
    destination = _destination(conn, channel)
    if cfg is None or channel != cfg.channel or not destination or destination == f"{cfg.channel}:{cfg.chat}":
        return None
    try:
        data = _read(str(p))
    except (OSError, ValueError):
        return None
    if len(data) > mailbox.ATTACH_MAX:
        return None
    payload = {"v": 1, "to": channel, "size": len(data), "body": body[:2000]}
    with conn:
        return _insert(conn, "attachment", requester, str(p), destination, hashlib.sha256(data).hexdigest(), payload,
                       now, source)


def request_launch(conn, requester: str, cwd: str, body: str, now: float, *, subject=None, ticket_key=None, refs=(),
                   priority="normal", engine="claude", model=None, effort=None, profile_in_card=False, tags=(),
                   sender_verified: bool = False) -> str | None:
    """작업 폴더 밖이라 거부된 `--to new:<폴더>` → 요청 ID. 만들 수 없으면 None.
    sender_verified: 요청 시점의 보낸 쪽 확인 결과 (mailbox.sender_verified). payload 에 저장해 승인 뒤 띄울 때 그대로 넘김.
    승인 시점(listen)의 환경으로 다시 판정하지 않음: dispatcher 작업 배정 표시용이며 권한 근거가 아님."""
    try:
        p = Path(cwd).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None
    if not p.is_dir() or sensitive(p) or _bad_path(p) or not _may_request(conn, requester, now):
        return None
    payload = {"v": 1, "dir": str(p), "identity": _identity(p), "body": body, "subject": subject,
               "ticket_key": ticket_key, "refs": list(refs), "priority": priority, "engine": engine, "model": model,
               "tags": list(tags), "sender_process_verified": bool(sender_verified)}
    if profile_in_card:
        from stoner import ingress
        payload["profile_in_card"] = True
        payload["effort"] = effort or ingress.LAUNCH_EFFORT  # 생략과 medium 명시는 같은 요청 (카드 하나)
    with conn:
        return _insert(conn, "launch", requester, str(p), f"new:{engine}", _launch_digest(payload), payload, now,
                       refs[0].lstrip("#") if refs else None)


def _scope_digest(payload: dict) -> str:
    keys = ("target", "uses", "until", "cwd", "command")
    return hashlib.sha256(json.dumps({k: payload.get(k) for k in keys}, sort_keys=True).encode()).hexdigest()


def request_scope(conn, requester: str, cwd: str, command: str, uses: int, hours: float, now: float) -> str:
    """M3 범위 반복 승인 요청 → 요청 ID. 사람이 승인 전용 대화에서 코드를 넣어야 listen 이 범위를 만듦 (scope.issue).
    만들 수 없으면 ValueError (이유)."""
    from stoner import scope
    if isinstance(uses, bool) or not isinstance(uses, int) or not 1 <= uses <= scope.MAX_USES:
        raise ValueError(t("횟수는 1~{n}", n=scope.MAX_USES))
    if not 0 < hours <= scope.MAX_DAYS * 24:
        raise ValueError(t("기한은 {n}시간 이하", n=scope.MAX_DAYS * 24))
    try:
        p = Path(cwd).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise ValueError(t("폴더를 읽을 수 없음: {path}", path=cwd)) from None
    session = store.resolve_session(conn, requester)
    req = scope.request_of(session, str(p), command, conn=conn)
    if req is None:
        raise ValueError(t("이 명령은 범위로 묶을 수 없음 (git push --force-with-lease=<ref>:<sha> <remote> <커밋 전체 sha>:<ref> "
                           "모양만 — HEAD·브랜치 이름은 안 됨, push 를 다른 곳으로 보내거나 다른 프로그램을 실행하는 설정·훅이 없어야 함)"))
    if _bad_path(p) or sensitive(p) or not _may_request(conn, requester, now):
        raise ValueError(t("범위 승인 요청을 만들 수 없음 (실행 승인이 꺼졌거나, 보호 중인 세션이 있거나, 열린 요청이 많음)"))
    tg = req.target
    payload = {"v": 1, "cwd": str(p), "command": command, "uses": uses, "until": now + hours * 3600,
               "target": {k: getattr(tg, k) for k in ("session", "repo", "remote", "url", "ref", "operation", "epoch")}}
    with conn:
        return _insert(conn, "scope", requester, str(p), f"scope:{tg.remote} {tg.ref}", _scope_digest(payload), payload,
                       now, None)


def _verify_scope(conn, row_or_pin_subject: str, payload: dict, digest: str):
    """(Target, 문제) — 지금 저장소·remote·URL·배정으로 다시 계산한 대상이 카드에 적은 것과 같은지."""
    from stoner import scope
    if _scope_digest(payload) != digest or payload.get("cwd") != row_or_pin_subject:
        return None, t("범위 요청 내용이 기록과 다름")
    try:
        pinned = scope.Target(**payload["target"])
    except (KeyError, TypeError):
        return None, t("범위 요청 내용이 기록과 다름")
    req = scope.request_of(pinned.session, row_or_pin_subject, str(payload.get("command") or ""), conn=conn)
    if req is None or req.target != pinned:
        return None, t("push 대상이 바뀜 (저장소·remote·URL·ref·배정)")
    return pinned, None


def request_exception(conn, requester: str, cwd: str, command: str, now: float) -> str:
    """M4 일회 예외 요청 → 요청 ID. 사람이 승인 전용 대화에서 코드를 넣어야 listen 이 예외를 만듦 (guard_exception.grant).
    만들 수 없으면 ValueError (이유)."""
    from stoner import guard_exception
    if not guard_exception.enabled(conn):
        raise ValueError(t("일회 예외가 꺼져 있음 (guard_evaluator=table·guard_exceptions=on 을 터미널에서 승인해야 함)"))
    try:
        p = Path(cwd).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise ValueError(t("폴더를 읽을 수 없음: {path}", path=cwd)) from None
    payload, d = guard_exception.describe(conn, requester, str(p), command)
    if _bad_path(p) or sensitive(p) or not _may_request(conn, requester, now):
        raise ValueError(t("일회 예외 요청을 만들 수 없음 (실행 승인이 꺼졌거나, 보호 중인 세션이 있거나, 열린 요청이 많음)"))
    with conn:
        return _insert(conn, guard_exception.KIND, requester, str(p), f"guard:{d.rule_id}",
                       guard_exception.digest(payload), payload, now, None)


def cancel(conn, rid: str, caller: str, now: float) -> None:
    """The requester withdraws its own request (`stoner request cancel <id>`): an open card, or one approved but not
    run yet. listen then retires the card (flush: a pin whose row is no longer open) and does not run an approved
    one (_execute reads the row first). ValueError when it is not the caller's or already handled."""
    rid = rid.strip().lstrip("#")
    row = conn.execute("SELECT requester, state, result_ref FROM operation_request WHERE id = ?", (rid,)).fetchone()
    if not row:
        raise ValueError(t("일회 승인 요청 #{id} 없음", id=rid))
    if store.resolve_session(conn, row[0]) != store.resolve_session(conn, caller):
        raise ValueError(t("#{id} 는 요청한 세션만 취소할 수 있음", id=rid))
    states = OPEN + ("approved",)
    marks = ",".join("?" * len(states))
    why = t("요청한 쪽이 취소")
    with conn:
        n = conn.execute(f"UPDATE operation_request SET state = 'revoked', error = ? WHERE id = ? AND state IN ({marks}) "
                         "AND result_ref IS NULL", (why, rid, *states)).rowcount
        if n == 1:
            _event(conn, now, rid, "revoked", source="cli", why=why)
    if n != 1:
        raise ValueError(t("#{id} 는 이미 처리됨 ({state}) — 취소할 수 없음", id=rid, state=row[1]))


def _ref_ids(refs) -> list[str]:
    return list(dict.fromkeys(r.strip().lstrip("#") for r in refs or () if isinstance(r, str) and r.strip("# ")))


def _taken(conn, requester: str, since: float, subject: str | None, refs, now: float) -> tuple[str, int, str] | None:
    """(ref, task, session) when the requester has itself handed this same work to a session that still holds it
    live: a handoff the requester sent after the request was made (created_at >= since), citing one of the request's
    refs, whose task (task.handoff_id, assignment.handoff_id, or the task it joined as a follow-up: task_followup) is
    open and held live. Checked right before a one-time approved launch runs (12-12: the card was approved a minute
    after the requester had handed the same work to another session, and both ran).
    Only the requester's own later handoffs count (PR #281 review): one user message can carry two jobs, and an older
    or someone else's handoff citing the same message is not this launch. When both the request and the handoff have a
    subject and they differ, it is other work."""
    from stoner import assignment, tasks
    marks = ",".join("?" * len(tasks.OPEN_STATES))
    me = store.resolve_session(conn, requester)
    want = " ".join((subject or "").split()).casefold()

    def live(tid: int) -> str | None:
        if not conn.execute(f"SELECT 1 FROM task WHERE id = ? AND state IN ({marks})",
                            (tid, *tasks.OPEN_STATES)).fetchone():
            return None
        return assignment.held_live_by_other(conn, tid, None, now)

    for ref in _ref_ids(refs):
        like = "%" + ref.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        rows = conn.execute("SELECT id, sender, subject, refs FROM message WHERE kind = 'handoff' AND created_at >= ? "
                            "AND refs LIKE ? ESCAPE '\\' ORDER BY created_at DESC", (since, like)).fetchall()
        for mid, sender, their_subject, cited in rows:
            if sender != requester and store.resolve_session(conn, sender) != me:
                continue
            try:
                if ref not in _ref_ids(json.loads(cited or "[]")):
                    continue
            except (ValueError, TypeError):
                continue
            theirs = " ".join((their_subject or "").split()).casefold()
            if want and theirs and want != theirs:
                continue
            linked = [r[0] for r in conn.execute("SELECT id FROM task WHERE handoff_id = ? UNION "
                                                 "SELECT task_id FROM assignment WHERE handoff_id = ?", (mid, mid))]
            if (joined := tasks.follow_up_of(conn, mid)) is not None:
                linked.append(joined)
            for tid in linked:
                if sid := live(tid):
                    return ref, tid, sid
    return None


def refusal_note(rid: str | None) -> str:
    return " · " + t("일회 승인 요청 #{id} (승인 전용 대화에서 사용자가 10분 안에 승인하면 한 번만 실행 · "
                     "다른 길로 맡겼으면 거두기: stoner request cancel {id})", id=rid) if rid else ""


# ---------- 기록 ----------

def _event(conn, now: float, rid: str, what: str, source: str = "listen", **payload) -> None:
    """기록 한 줄 (event_log). 코드·파일 내용은 넣지 않음. 커밋은 부른 쪽."""
    conn.execute("INSERT INTO event_log (ts, work_unit_id, kind, summary, payload, source) VALUES (?, NULL, 'operation_request', ?, ?, ?)",
                 (now, f"operation #{rid} {what}", json.dumps({"id": rid, **payload}, ensure_ascii=False), source))
    # M2c dual-write: every state write (insert, _set) logs here, so the approval read model follows in the same
    # transaction. Display and audit only: nothing here reads the ledger to approve, run or consume a code.
    from stoner import approval
    approval.follow(conn, approval.OPERATION, [rid], now)


def _rows(conn, where: str, args=()) -> list[dict]:
    cols = ", ".join(COLUMNS)
    return [dict(zip(COLUMNS, r)) for r in conn.execute(f"SELECT {cols} FROM operation_request WHERE {where}", args)]


def _tell(conn, requester: str, rid: str, what: str, now: float) -> None:
    if not store.session_exists(conn, requester):
        return
    from stoner import mailbox
    mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=requester, now=now,
                 body=t("[stoner 일회 승인] #{id} {what}", id=rid, what=what))


def _set(conn, rid: str, state: str, now: float, why: str | None = None, only=OPEN, tell: str | None = None,
         **cols) -> bool:
    """상태를 바꿈 (only 상태일 때만). 바꿨으면 True."""
    sets = ", ".join(["state = ?", "error = COALESCE(?, error)", *(f"{k} = ?" for k in cols)])
    marks = ",".join("?" * len(only))
    with conn:
        n = conn.execute(f"UPDATE operation_request SET {sets} WHERE id = ? AND state IN ({marks})",
                         (state, why, *cols.values(), rid, *only)).rowcount
        if n == 1:
            _event(conn, now, rid, state, why=why)
            row = conn.execute("SELECT requester FROM operation_request WHERE id = ?", (rid,)).fetchone()
            if row and tell:
                _tell(conn, row[0], rid, tell, now)
    return n == 1


def _drop(rid: str) -> Pin | None:
    with _lock():
        pin = _pins.pop(rid, None)
        if pin:
            _retired.append(pin)
    return pin


def _close(conn, rid: str, state: str, why: str, now: float) -> bool:
    _drop(rid)
    return _set(conn, rid, state, now, why, tell=f"{state}: {why}")


# ---------- 카드 (listen 관리 흐름) ----------

def _preview(data: bytes) -> list[str]:
    from stoner import userrun
    if b"\x00" in data[:8192]:
        return [t("이진 파일 — 미리 보기 없음")]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return [t("이진 파일 — 미리 보기 없음")]
    lines = text.splitlines()
    shown = [userrun._clean(userrun.redact_output(line), PREVIEW_CHARS) for line in lines[:PREVIEW_LINES]]
    out = [t("미리 보기 (앞 {shown}줄 / 전체 {n}줄, 비밀값 모양은 가림):", shown=len(shown), n=len(lines)),
           userrun._fence("\n".join(shown))]
    if len(lines) > PREVIEW_LINES:
        out.append(t("… 나머지 {more}줄 생략 (전체 {n}줄)", more=len(lines) - PREVIEW_LINES, n=len(lines)))
    return out


def compose(conn, pin: Pin) -> str:
    """카드 한 글: 대상 전체 설명 + 코드. 경로·digest·보낼 곳은 자르지 않음 (안 들어가면 부른 쪽이 거둠)."""
    from stoner import ingress, userrun
    who = userrun._clean(ingress._sender_label(conn, pin.requester), 60)
    if pin.kind == "attachment":
        head = [t("📎 일회 승인 요청 #{id} — 허용 폴더 밖 첨부를 한 번 보냄", id=pin.id),
                t("파일: `{path}`", path=pin.subject),
                t("크기 {size}바이트 · sha256 `{sha}`", size=len(pin.data), sha=pin.digest),
                t("보낼 곳: {dest}", dest=pin.destination),
                t("요청한 쪽 (스스로 적은 값, 확인 안 됨): {who}", who=who)]
        if body := userrun._clean(pin.payload.get("body") or "", BODY_CHARS):
            head.append(t("함께 보낼 글 (에이전트가 씀): {body}", body=body))
        head += _preview(pin.data)
    elif pin.kind == "scope":
        from stoner import scope
        tg = scope.Target(**pin.payload["target"])
        head = [t("🔁 범위 승인 요청 #{id} — 이 push 를 기한까지 정한 횟수만 확인창 없이 허용", id=pin.id),
                t("저장소: `{path}`", path=pin.subject),
                scope.describe_target(tg, int(pin.payload["uses"]), int(pin.payload["uses"]), float(pin.payload["until"])),
                t("세션: `{sid}` · 할 일 배정: {epoch}", sid=tg.session, epoch=tg.epoch or "-"),
                t("요청한 쪽 (스스로 적은 값, 확인 안 됨): {who}", who=who),
                t("force push·다른 ref·다른 remote·다른 세션은 덮지 않음. 끄기: `/run revoke <범위 ID>` · `/run off`")]
        head += ["", t("승인하면 이 범위를 만듦 (listen 이 다시 뜨면 사라짐). 아래 명령을 복사해 이 대화에 입력 (만료 {at}):",
                       at=userrun._clock(pin.expires_at)),
                 userrun.copyable(f"/run {pin.code}"), t("거절: `/run no {code}`", code=pin.code)]
        return "\n".join(head)
    elif pin.kind == "guard-exception":
        p = pin.payload
        command = userrun.redact_output(str(p.get("command") or ""))  # 자르지 않음 (길이는 요청 때 제한, 카드에 안 들어가면 거둠)
        head = [t("🛡 일회 예외 요청 #{id} — 이 명령의 guard 확인을 10분 안에 한 번만 건너뜀", id=pin.id),
                t("규칙: `{rule}` · 정책 {version}", rule=p.get("rule_id"), version=p.get("policy_version")),
                t("이유: {reason}", reason=userrun._clean(str(p.get("reason") or "-"), PREVIEW_CHARS * 2)),
                t("명령 (비밀값 모양은 가림):"), userrun._fence(command),
                t("폴더: `{path}`", path=pin.subject),
                t("세션: `{sid}`", sid=p.get("session")),
                t("요청한 쪽 (스스로 적은 값, 확인 안 됨): {who}", who=who),
                t("Claude Code 의 권한 확인은 그대로. 다른 명령·다른 대상·다른 세션·차단(deny)은 덮지 않음")]
        head += ["", t("승인은 아래 버튼으로만 (코드 입력으로는 안 됨). 만들면 listen 이 다시 뜰 때 사라짐 (만료 {at})",
                       at=userrun._clock(pin.expires_at))]
        return "\n".join(head)
    else:
        lines = (pin.payload.get("body") or "").splitlines()
        shown = [userrun._clean(userrun.redact_output(line), PREVIEW_CHARS) for line in lines[:PREVIEW_LINES]]
        head = [t("🚀 일회 승인 요청 #{id} — 작업 폴더 밖에서 새 작업 세션을 한 번 띄움", id=pin.id),
                t("폴더: `{path}`", path=pin.subject),
                t("넘길 일 sha256 `{sha}` · 엔진 {engine}", sha=pin.digest, engine=pin.payload.get("engine") or "claude"),
                t("요청한 쪽 (스스로 적은 값, 확인 안 됨): {who}", who=who),
                t("넘길 일 (앞 {shown}줄 / 전체 {n}줄):", shown=len(shown), n=len(lines)),
                userrun._fence("\n".join(shown))]
        if pin.payload.get("profile_in_card") is True:
            from stoner.ingress import LaunchProfile
            profile = LaunchProfile(pin.payload["engine"], pin.payload["model"])
            head.insert(3, t("작업 모델: {model}", model=profile.worker_model_label()))
            head.insert(4, t("추론 강도: {effort}", effort=pin.payload.get("effort") or ingress.LAUNCH_EFFORT))
    head += ["", t("승인하면 이 대상에만 한 번 실행. 아래 명령을 복사해 이 대화에 입력 (만료 {at}):", at=userrun._clock(pin.expires_at)),
             userrun.copyable(f"/run {pin.code}"), t("거절: `/run no {code}`", code=pin.code)]
    if pin.kind == "launch":
        head.append(t("이 폴더를 항상 허용하고 띄우기 (추가 작업 루트에 더함): `/run always {code}`", code=pin.code))
    return "\n".join(head)


def _verify_attachment(conn, subject: str, digest: str, destination: str, to: str) -> tuple[bytes, str | None]:
    """(지금 바이트, 문제) — 실제 경로·바이트·보낼 곳이 기록과 같은지."""
    p = Path(subject)
    try:
        real = p.resolve(strict=True)
    except (OSError, RuntimeError) as e:
        return b"", t("파일을 읽을 수 없음: {err}", err=e)
    if str(real) != subject:
        return b"", t("파일 실제 경로가 바뀜: {path}", path=real)
    if sensitive(real):
        return b"", t("비밀 파일·보호 폴더")
    try:
        data = _read(subject)
    except (OSError, ValueError) as e:
        return b"", t("파일을 읽을 수 없음: {err}", err=e)
    sha = hashlib.sha256(data).hexdigest()
    if not hmac.compare_digest(sha, digest):
        return b"", t("파일이 바뀜 (sha256 {old} → {new})", old=digest[:16], new=sha[:16])
    now_dest = _destination(conn, to)
    if now_dest != destination:
        return b"", t("보낼 곳이 바뀜 ({old} → {new})", old=destination, new=now_dest or "-")
    return data, None


def _verify_launch(subject: str, identity) -> str | None:
    p = Path(subject)
    try:
        real = p.resolve(strict=True)
        ident = _identity(real)
    except (OSError, RuntimeError):
        return t("폴더가 바뀜: {path}", path=subject)
    if str(real) != subject or not real.is_dir() or list(ident) != list(identity) or sensitive(real):
        return t("폴더가 바뀜: {path}", path=subject)
    return None


def _present(conn, ch, cfg, row: dict, now: float, log) -> None:
    from stoner import userrun

    def revoke(why: str) -> None:
        _close(conn, row["id"], "revoked", why, now)
        log(f"operation #{row['id']} → revoked: {why}")

    try:
        payload = json.loads(row["payload"] or "{}")
    except ValueError:
        payload = {}
    try:
        many = userrun.crowd(ch, cfg.chat)
    except ChannelError as e:
        log(f"operation #{row['id']}: {e}")
        return
    if many:
        return revoke(t("승인 대화 인원이 맞지 않음: {why}", why=many))
    if _bad_path(Path(row["canonical_subject"])):
        return revoke(t("경로에 보이지 않는 문자·백틱이 있음"))
    data, identity = b"", ()
    if row["kind"] == "attachment":
        to = str(payload.get("to") or "")
        if to != ch.name:
            return revoke(t("채널이 다름 ({channel})", channel=to or "-"))
        data, why = _verify_attachment(conn, row["canonical_subject"], row["payload_digest"], row["destination"], to)
        if why:
            return revoke(why)
    elif row["kind"] == "launch":
        identity = tuple(payload.get("identity") or ())
        if payload.get("dir") != row["canonical_subject"] or _launch_digest(payload) != row["payload_digest"]:
            return revoke(t("넘길 일 내용이 기록과 다름"))
        if why := _verify_launch(row["canonical_subject"], identity):
            return revoke(why)
    elif row["kind"] == "scope":
        _, why = _verify_scope(conn, row["canonical_subject"], payload, row["payload_digest"])
        if why:
            return revoke(why)
        if float(payload.get("until") or 0) <= now:
            return revoke(t("범위 기한이 이미 지남"))
    elif row["kind"] == "guard-exception":
        from stoner import guard_exception
        if payload.get("session") != row["requester"]:
            return revoke(t("일회 예외 요청 내용이 기록과 다름"))
        d, why = guard_exception.verify(conn, row["canonical_subject"], payload, row["payload_digest"])
        if why:
            return revoke(why)
        payload = {**payload, "reason": d.reason}  # 카드 표시용 (다시 계산한 가린 이유, digest 밖)
    else:
        return revoke(f"unknown kind {row['kind']}")
    button_only = row["kind"] == "guard-exception"  # 설계 m4.md: 확인된 버튼 결정만 예외를 만듦 (코드 없음)
    if button_only and not (getattr(ch, "send_buttons", None) and userrun.buttons_on(conn)):
        return revoke(t("버튼을 달 수 없는 채널이거나 버튼 승인이 꺼짐 (일회 예외는 버튼으로만 승인)"))
    expires = min(row["expires_at"], row["created_at"] + TTL, now + TTL)
    pin = Pin(id=row["id"], kind=row["kind"], code="" if button_only else userrun._new_code(),
              subject=row["canonical_subject"], digest=row["payload_digest"], destination=row["destination"],
              channel=cfg.channel, thread_ref=cfg.chat, expires_at=expires, requester=row["requester"], payload=payload,
              data=data, identity=identity)
    card = compose(conn, pin)
    if len(card) > userrun.POST_MAX:
        return revoke(t("승인 카드 한 글에 대상 설명이 다 들어가지 않음 (자르지 않고 거둠)"))
    buttons = None
    if button_only:
        pin.nonce = userrun.new_nonce()
        buttons = [[(t("✅ 한 번 허용"), f"{userrun.BUTTON}:g:{pin.id}:{pin.nonce}:y"),
                    (t("❌ 거절"), f"{userrun.BUTTON}:g:{pin.id}:{pin.nonce}:n")]]
        pin.shown = userrun.markup_of(buttons)
    try:
        pin.external_id = userrun.post_code(ch, pin.thread_ref, card, buttons) if buttons else \
            ch.reply(pin.thread_ref, card, None)
    except ChannelError as e:
        if (row["attempts"] or 0) + 1 >= POST_ATTEMPTS:
            return revoke(t("승인 요청을 올리지 못함: {err}", err=e))
        with conn:
            conn.execute("UPDATE operation_request SET attempts = attempts + 1 WHERE id = ?", (row["id"],))
        return
    if not _set(conn, row["id"], "presented", now, only=("requested",), boot=_boot(), thread_ref=pin.thread_ref,
                external_id=pin.external_id):
        with _lock():
            _retired.append(pin)
        return
    with _lock():
        _pins[pin.id] = pin
    log(f"operation #{pin.id} 승인 요청 보냄: {pin.kind} {pin.subject} sha256 {pin.digest[:16]}")


def _retire_posts(ch, log) -> None:
    edit = getattr(ch, "edit_message", None)
    with _lock():
        gone, _retired[:] = list(_retired), []
    for pin in gone:
        if edit and pin.external_id:
            try:
                edit(pin.thread_ref, pin.external_id, t("#{id} 코드 무효: {why}", id=pin.id, why=t("요청 닫힘")))
            except ChannelError as e:
                log(f"operation #{pin.id}: {e}")


# ---------- 코드 입력 (userrun._claim 이 부름) ----------

def take(conn, m, cfg, code: str, now: float, deny: bool, always: bool = False):
    """코드가 이 모듈 것이면 userrun.Hit, 아니면 None. 맞으면 1회용으로 가져가 실행 줄에 넣음 (실행은 다음 관리 회차).
    always: launch 카드만 — 띄운 뒤 그 폴더를 추가 작업 루트(trusted_roots)로 더함. 다른 카드면 코드를 쓰지 않고 거부."""
    from stoner import userrun
    with _lock():
        if always and any(p.code and hmac.compare_digest(p.code, code) and p.kind != "launch" for p in _pins.values()):
            return userrun.Hit(t("/run always 는 작업 폴더 밖 새 작업 세션 카드의 코드에만 씀"))
        for used, (rid, until) in list(_used.items()):
            if until <= now:
                del _used[used]
        pin = next((p for p in _pins.values() if p.code and hmac.compare_digest(p.code, code)), None)
        seen = None if pin else next((rid for c, (rid, _) in _used.items() if hmac.compare_digest(c, code)), None)
        if pin:
            del _pins[pin.id]
            _used[pin.code] = (pin.id, pin.expires_at)
            _retired.append(pin)
            pin.always = always
    if seen:
        row = conn.execute("SELECT state, result_ref FROM operation_request WHERE id = ?", (seen,)).fetchone()
        return userrun.Hit(t("#{id} 는 이미 처리됨 ({state})", id=seen, state=row[0] if row else "-"))
    if pin is None:
        return None
    who = f"{m.channel}:{m.author_id}"
    if pin.expires_at <= now:
        _set(conn, pin.id, "expired", now, t("만료"), tell=t("만료"))
        return userrun.Hit(t("#{id} 만료됨", id=pin.id))
    if pin.channel != m.channel or pin.thread_ref != cfg.chat:
        _set(conn, pin.id, "revoked", now, t("승인 대화 설정이 바뀜"), tell=t("승인 대화 설정이 바뀜"))
        return userrun.Hit(t("#{id} 는 취소됐거나 이미 처리됨", id=pin.id))
    if deny:
        _set(conn, pin.id, "declined", now, t("사용자가 거절"), tell=t("사용자가 거절"), decided_by=who, decided_at=now)
        userrun._log(f"operation #{pin.id} 거절: {who} ({m.external_id})")
        return userrun.Hit(t("❌ #{id} 거절함", id=pin.id))
    if not _set(conn, pin.id, "approved", now, only=("presented",), decided_by=who, decided_at=now, boot=_boot()):
        return userrun.Hit(t("#{id} 는 취소됐거나 이미 처리됨", id=pin.id))
    with _lock():
        _ready.append((pin, who))
    userrun._log(f"operation #{pin.id} 승인: {who} ({m.external_id}) {pin.kind} {pin.subject} sha256 {pin.digest[:16]}")
    return userrun.Hit(t("✅ #{id} 승인 — 실행 직전 대상을 다시 확인한 뒤 결과를 여기로 알림", id=pin.id))


def press(conn, m, cfg, ref: str, nonce: str, act: str, now: float, tap, data: str):
    """일회 예외 카드의 버튼 (userrun._press 가 허용 사용자·승인 대화·승인 사용자·버튼 승인 켜짐을 확인한 뒤 부름).
    여기서: 그 카드(요청 ID)·그 글(reply_to_ext)·1회용 nonce·버튼 바꿔치기·대화 인원. 맞으면 실행 줄에 넣음
    (via='button', 누른 사람) — listen 이 다음 관리 회차에 판정을 다시 계산한 뒤 예외를 만듦."""
    from stoner import runask, userrun
    who = f"{m.channel}:{m.author_id}"
    fresh = runask.crowd_fresh(now)
    with _lock():
        pin = _pins.get(ref)
        if (pin is None or pin.kind != "guard-exception" or not pin.nonce or act not in ("y", "n")
                or not hmac.compare_digest(pin.nonce.encode(), nonce.encode())
                or not m.reply_to_ext or m.reply_to_ext != pin.external_id):
            return tap(t("이미 처리됐거나 만료된 버튼"), m)
        tampered = not userrun.markup_ok(m, pin.shown, data)
        if not tampered and act == "y" and not fresh:
            return tap(t("승인 대화 인원을 아직 확인하지 못함 — 잠시 뒤 다시 누름"), m)
        del _pins[pin.id]  # 1회용: 이 카드의 버튼은 이제 아무것도 못 함
        _retired.append(pin)
    if tampered:  # 버튼이 몰래 바뀜 (봇 토큰 유출 의심) → 요청을 거둠
        why = t("버튼이 바뀜 — 봇 토큰 유출 의심, 요청 취소")
        _set(conn, pin.id, "revoked", now, why, tell=why)
        userrun._log(f"operation #{pin.id} 버튼 바뀜 감지: {who} ({m.external_id})")
        return userrun.Hit(None, callback=t("거부: {why}", why=why))
    if pin.expires_at <= now:
        _set(conn, pin.id, "expired", now, t("만료"), tell=t("만료"))
        return userrun.Hit(None, callback=t("#{id} 만료됨", id=pin.id))
    if pin.channel != m.channel or pin.thread_ref != cfg.chat:
        _set(conn, pin.id, "revoked", now, t("승인 대화 설정이 바뀜"), tell=t("승인 대화 설정이 바뀜"))
        return userrun.Hit(None, callback=t("#{id} 는 취소됐거나 이미 처리됨", id=pin.id))
    if act == "n":
        _set(conn, pin.id, "declined", now, t("사용자가 거절"), tell=t("사용자가 거절"), decided_by=who, decided_at=now)
        userrun._log(f"operation #{pin.id} 거절 (버튼): {who} ({m.external_id})")
        return userrun.Hit(None, callback=t("❌ #{id} 거절함", id=pin.id))
    if not _set(conn, pin.id, "approved", now, only=("presented",), decided_by=who, decided_at=now, boot=_boot()):
        return userrun.Hit(None, callback=t("#{id} 는 취소됐거나 이미 처리됨", id=pin.id))
    pin.via = "button"
    with _lock():
        _ready.append((pin, who))
    userrun._log(f"operation #{pin.id} 승인 (버튼): {who} ({m.external_id}) {pin.kind} {pin.subject}")
    return userrun.Hit(None, callback=t("✅ #{id} 승인 — 실행 직전 대상을 다시 확인한 뒤 결과를 여기로 알림", id=pin.id))


def revoke_all(conn, why: str, now: float) -> int:
    """열린 요청을 모두 거둠 (/run off·코드 여러 번 틀림)."""
    with _lock():
        ids = set(_pins)
    marks = ",".join("?" * len(OPEN))
    ids |= {r[0] for r in conn.execute(f"SELECT id FROM operation_request WHERE state IN ({marks})", OPEN)}
    return sum(_close(conn, rid, "revoked", why, now) for rid in ids)


def open_lines(conn) -> list[str]:
    from stoner import approval, userrun
    if approval.mode(conn, approval.OPERATION) == approval.LEDGER:  # M2c: shown from the ledger, decided here
        return [approval.line(i) for i in approval.open_items(conn, approval.OPERATION, approval.LEDGER)]
    marks = ",".join("?" * len(OPEN))
    return [f"#{r['id']} {r['kind']} · `{userrun._plain(r['canonical_subject'])}` · {userrun._clock(r['expires_at'])}"
            for r in _rows(conn, f"state IN ({marks}) ORDER BY created_at", OPEN)]


# ---------- 실행 (listen 관리 흐름) ----------

def _execute(conn, ch, pin: Pin, who: str, now: float, log) -> None:
    from stoner import ingress, userrun

    def say(text: str) -> None:
        try:
            ch.reply(pin.thread_ref, text, pin.external_id)
        except ChannelError as e:
            log(f"operation #{pin.id}: {e}")

    def refuse(why: str) -> None:
        _set(conn, pin.id, "revoked", now, why, only=("approved",), tell=why)
        log(f"operation #{pin.id} → revoked: {why}")
        say(t("⚠️ #{id} 실행 안 함: {why}", id=pin.id, why=why))

    row = conn.execute("SELECT state, result_ref, created_at FROM operation_request WHERE id = ?", (pin.id,)).fetchone()
    if not row or row[0] != "approved" or row[1] is not None:  # 승인 뒤 실행 전에 요청한 쪽이 취소함 (cancel)
        log(f"operation #{pin.id}: not run, request is {row[0] if row else 'gone'}")
        return say(t("⚠️ #{id} 실행 안 함: {why}", id=pin.id, why=t("요청 닫힘")))
    cfg, off = userrun.load(conn, ch.name)
    if cfg is None:
        return refuse(t("원격 실행이 꺼짐 ({why})", why=off))
    if cfg.channel != pin.channel or cfg.chat != pin.thread_ref or ch.name != pin.channel:
        return refuse(t("승인 대화 설정이 바뀜"))
    if pin.expires_at <= now:
        return refuse(t("만료"))
    try:
        many = userrun.crowd(ch, pin.thread_ref)
    except ChannelError as e:
        many = str(e)
    if many:
        return refuse(t("승인 대화 인원이 맞지 않음: {why}", why=many))
    if pin.kind == "attachment":
        data, why = _verify_attachment(conn, pin.subject, pin.digest, pin.destination, str(pin.payload.get("to")))
        if why or data != pin.data:
            return refuse(why or t("파일이 바뀜 (sha256 {old} → {new})", old=pin.digest[:16], new="?"))
        thread = pin.destination.split(":", 1)[1]
        name = re.sub(r"[^\w.-]", "_", Path(pin.subject).name) or "attachment"
        try:
            if body := (pin.payload.get("body") or "").strip():
                ch.reply(thread, body, None)
            ext = ch.send_document(thread, name, pin.data)
        except ChannelError as e:
            _set(conn, pin.id, "execution-unknown", now, str(e), only=("approved",), tell=str(e))
            log(f"operation #{pin.id} → execution-unknown: {e}")
            return say(t("⚠️ #{id} 결과 모름 (다시 시도하지 않음): {err}", id=pin.id, err=e))
        _set(conn, pin.id, "approved", now, only=("approved",), result_ref=ext or f"{thread}:sent",
             tell=t("📎 #{id} 보냄: {dest}", id=pin.id, dest=pin.destination))
        log(f"operation #{pin.id} 보냄: {pin.destination}")
        return say(t("📎 #{id} 보냄: {dest}", id=pin.id, dest=pin.destination))
    if pin.kind == "scope":
        from stoner import guard, scope
        target, why = _verify_scope(conn, pin.subject, pin.payload, pin.digest)
        if why:
            return refuse(why)
        if guard.guarded(conn, store.resolve_session(conn, target.session)):
            return refuse(t("다른 사람의 요청을 처리 중인 세션"))
        try:
            sid = scope.issue(conn, target, uses=int(pin.payload["uses"]), until=float(pin.payload["until"]), by=who,
                              now=now)
        except ValueError as e:
            return refuse(str(e))
        _set(conn, pin.id, "approved", now, only=("approved",), result_ref=f"scope:{sid}",
             tell=t("🔁 #{id} 범위 #{sid} 만듦: {what}", id=pin.id, sid=sid, what=scope.describe(sid)))
        log(f"operation #{pin.id} 범위 #{sid} 만듦: {target.remote} {target.ref}")
        return say(t("🔁 #{id} 범위 #{sid} 만듦: {what}", id=pin.id, sid=sid, what=scope.describe(sid)))
    if pin.kind == "guard-exception":
        from stoner import guard_exception
        if pin.via != "button":  # 설계 m4.md: 확인된 버튼 결정만
            return refuse(t("일회 예외는 카드의 버튼으로만 승인"))
        if pin.payload.get("session") != pin.requester:
            return refuse(t("일회 예외 요청 내용이 기록과 다름"))
        d, why = guard_exception.verify(conn, pin.subject, pin.payload, pin.digest)
        if why:
            return refuse(why)
        if not guard_exception.grant(conn, d, pin.id, pin.requester, now, origin=pin.via):
            return refuse(t("일회 예외를 만들 수 없음"))
        _set(conn, pin.id, "approved", now, only=("approved",), result_ref=f"exception:{pin.id}",
             tell=t("🛡 #{id} 일회 예외 만듦: `{rule}` (10분 안에 한 번)", id=pin.id, rule=d.rule_id))
        log(f"operation #{pin.id} 일회 예외 만듦: {d.rule_id}")
        return say(t("🛡 #{id} 일회 예외 만듦: `{rule}` (10분 안에 한 번)", id=pin.id, rule=d.rule_id))
    if why := _verify_launch(pin.subject, pin.identity):
        return refuse(why)
    p = pin.payload
    if taken := _taken(conn, pin.requester, row[2], p.get("subject"), p.get("refs"), now):
        return refuse(t("같은 일({ref})을 이미 할 일 #{task} 로 세션 {sid} 가 맡고 있음 (중복 기동 안 함)",
                        ref="#" + taken[0], task=taken[1], sid=taken[2][:8]))
    try:
        msg_id, report = ingress.handoff_new(conn, pin.requester, pin.subject, p.get("body") or "", now, subject=p.get("subject"),
                                             ticket_key=p.get("ticket_key"), refs=tuple(p.get("refs") or ()),
                                             priority=p.get("priority") or "normal", engine=p.get("engine") or "claude",
                                             model=p.get("model"), effort=p.get("effort"), tags=tuple(p.get("tags") or ()), approved_dir=pin.subject,
                                             approved_profile=p.get("profile_in_card") is True,
                                             # Earlier requests recorded only a matching environment claim.
                                             sender_verified=p.get("sender_process_verified") is True)
    except ValueError as e:
        return refuse(str(e))
    sid = conn.execute("SELECT to_value FROM message WHERE id = ?", (msg_id,)).fetchone()
    if pin.always:  # 사용자가 이 대화에서 `/run always` 로 승인: 실행 직전 다시 확인한 그 폴더만 더함
        try:
            with conn:
                ingress.trust_root(conn, Path(pin.subject))
            log(f"operation #{pin.id} 추가 작업 루트: {pin.subject}")
            say(t("📌 #{id} 이 폴더를 항상 허용: {path}", id=pin.id, path=pin.subject))
        except ValueError as e:
            say(t("⚠️ #{id} 항상 허용 안 함: {why}", id=pin.id, why=e))
    if isinstance(report, ingress.NoTab):  # 승인대로 넘겼지만 받을 세션이 뜨지 않음: 띄웠다고 하지 않음
        _set(conn, pin.id, "approved", now, only=("approved",), result_ref=msg_id, tell=report)
        why = report.splitlines()[0]
        log(f"operation #{pin.id} 탭을 만들지 못함: {why}")
        return say(f"#{pin.id} {why}")
    _set(conn, pin.id, "approved", now, only=("approved",), result_ref=msg_id,
         tell=t("🚀 #{id} 새 작업 세션 띄움: {sid}", id=pin.id, sid=sid[0] if sid else "-"))
    log(f"operation #{pin.id} 띄움: {pin.subject}")
    say(t("🚀 #{id} 새 작업 세션 띄움: {sid}", id=pin.id, sid=sid[0] if sid else "-"))


def flush(conn, ch, now: float, log=lambda *_: None) -> None:
    """관리 회차: 재시작 정리 → 승인된 것 실행 → 만료·거둠 → 새 요청 카드 → 닫힌 카드 고침."""
    from stoner import userrun
    if _state["boot"] != _boot():  # 이 listen 의 첫 회차: 이전 listen 이 실행하다 끝난 것은 결과를 모름 (다시 하지 않음)
        _state["boot"] = _boot()
        for row in _rows(conn, "state = 'approved' AND result_ref IS NULL AND (boot IS NULL OR boot != ?)", (_boot(),)):
            _set(conn, row["id"], "execution-unknown", now, t("listen 이 다시 시작돼 결과를 모름"), only=("approved",),
                 tell=t("listen 이 다시 시작돼 결과를 모름"))
    while True:
        with _lock():
            if not _ready:
                break
            pin, who = _ready.pop(0)
        _execute(conn, ch, pin, who, now, log)
    cfg, why = userrun.load(conn, ch.name)
    marks = ",".join("?" * len(OPEN))
    rows = _rows(conn, f"state IN ({marks}) ORDER BY created_at", OPEN)
    open_ids = {r["id"] for r in rows}
    with _lock():
        stray = [p for p in _pins.values() if p.id not in open_ids]
    for p in stray:  # 메모리에는 있는데 DB 행이 열린 상태가 아님: listen 밖에서 고친 행 → 거둠
        _drop(p.id)
        _set(conn, p.id, "revoked", now, t("요청 행이 listen 밖에서 바뀜"), only=("approved",) + OPEN,
             tell=t("요청 행이 listen 밖에서 바뀜"))
    for row in rows:
        with _lock():
            pin = _pins.get(row["id"])
        if cfg is None:
            _close(conn, row["id"], "revoked", t("원격 실행이 꺼짐 ({why})", why=why), now)
        elif (pin.expires_at if pin else min(row["expires_at"], row["created_at"] + TTL)) <= now:
            _close(conn, row["id"], "expired", t("만료"), now)
        elif pin is None and row["state"] == "presented":
            _close(conn, row["id"], "expired", t("listen 이 다시 시작돼 코드가 사라짐"), now)
        elif pin is None:
            _present(conn, ch, cfg, row, now, log)
    _retire_posts(ch, log)
