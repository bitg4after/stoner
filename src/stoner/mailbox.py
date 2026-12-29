"""stoner message v1 우편함. 규격은 docs/spec/message-v1.md."""
import json
import os
import re
import secrets
import sqlite3
import sys
from dataclasses import dataclass, field
from pathlib import Path

from stoner import i18n, shared, store
from stoner import tags as tag_mod

KINDS = ("event", "handoff", "reply")
# role·channel·user 는 ingress v1 (docs/spec/ingress-v1.md). 어느 세션에도 맞지 않음:
# role 은 맡은 세션이 정해지면 session 주소로 바뀌고, channel 은 stoner listen 이 채널로,
# user 는 stoner listen 이 Slack relay 를 거쳐 다른 사람의 stoner 로 보냄
TO_TYPES = ("session", "ticket", "worktree", "agent", "broadcast", "role", "channel", "user", "net")
EXTERNAL_PREFIX = "external:"
HANDOFF_STATES = ("submitted", "accepted", "working", "completed", "failed", "declined")
DEFAULT_TTL = 3 * 86400
BODY_LIMIT = 4000
ATTACH_MAX = 50 * 1024 * 1024  # Telegram Bot API sendDocument 상한

# 자기 메시지에 답장하는데 그 메시지의 받는 곳도 자기 자신 (#233): 배달 0건이 되므로 보내지 않고 거절
SELF_REPLY = "#{id} 는 자기가 보낸 메시지이고 받는 곳도 자기 자신 — 답장이 아무에게도 가지 않음. --to 로 받을 곳(예: role:dispatcher)을 정해 보낼 것"

_EN = {"to_value 필요": "to_value required",
       "할 일 #{id}은 이미 끝났습니다. 받는 쪽이 답장을 지시로 보지 않을 수 있습니다. 추가 작업은 새 handoff로 보내세요.":
           "Task #{id} has already ended. The recipient may not treat this reply as an instruction. Send additional work as a new handoff.",
       "scope 는 {ok} 만: {bad}": "scope allows only {ok}: {bad}",
       "scope 는 handoff 에만": "scope is for handoffs only",
       "scope 는 확인된 dispatcher 만 붙일 수 있음": "scope can be set only by a verified dispatcher",
       "scope 는 사용자 원문 ref(--ref '#<채널·터미널 원문 id>')가 있을 때만":
           "scope needs a reference to the user's original message (--ref '#<channel or terminal message id>')",
       "scope 는 작업 폴더 밖 기동(일회 승인 카드)과 함께 쓸 수 없음 — 카드를 만들지 않음. 작업 폴더 안에서 띄우거나 scope 없이 보낼 것":
           "scope cannot be used with a launch outside the work folder (one-time approval card); no card was made. "
           "Launch inside the work folder or send without scope",
       "경고: dispatcher 세션({session})의 프로세스 시작 시각 기록이 없어 기존 PID 확인을 사용함":
           "Warning: dispatcher session {session} has no recorded process start time. Using the legacy PID check.",
       "발신자 {sender}: external: 은 stoner listen 만 쓸 수 있음": "sender {sender}: external: is reserved for stoner listen",
       "첨부는 channel 주소로 보낼 때만": "attachments only go to channel addresses",
       "--reassign 은 작업 폴더 밖 기동(일회 승인 카드)과 함께 쓸 수 없음 — 승인 카드를 만들지 않음. "
       "작업 폴더 안에서 띄우거나 --reassign 없이 보낼 것":
           "--reassign cannot be combined with a launch outside the work root (one-time approval card); no card was "
           "made. Launch inside the work root, or send without --reassign",
       "--reassign 은 세션 하나에 넘기는 handoff 에만 (받는 곳: {to})":
           "--reassign works only for a handoff to one session (recipient: {to})",
       "--reassign 은 지금 dispatcher 만: {sender} 는 현재 dispatcher 가 아님":
           "--reassign is for the current dispatcher only: {sender} is not the current dispatcher",
       "--reassign 거부: 이 호출이 dispatcher 세션({sender})에서 왔는지 확인할 수 없음 — 기존 담당 유지":
           "--reassign refused: cannot confirm this call comes from the dispatcher session ({sender}); "
           "the current owner keeps the task",
       "Top에서 전달받은 메시지에만 회신할 수 있습니다.": "Only the recipient of a delivered Top message can reply to it.",
       "태그는 handoff 에만": "tags only go with a handoff",
       "보호 중인 요청은 Claude 세션에만 넘길 수 있음 (받는 쪽에 도구 제한 hook 이 없음)":
           "a guarded request can only be handed to Claude sessions (the recipient has no tool-limit hook)",
       "허용 폴더 밖 ({dirs}, 추가: stoner config set attach_dirs): {path}":
           "outside the allowed folders ({dirs}, add more: stoner config set attach_dirs): {path}",
       "파일 없음: {path}": "no such file: {path}",
       "너무 큼 ({mb}MB > {max}MB): {path}": "too large ({mb}MB > {max}MB): {path}",
       "[경유 요청 → {to}{reply}]": "[relay request → {to}{reply}]",
       " · 답장 #{id}": " · reply #{id}",
       "첨부: {paths}": "attachments: {paths}",
       "세션 ID 앞부분이 너무 짧음 (최소 {n}자)": "session ID prefix too short (at least {n} characters)",
       "받는 세션 {ref} 을 찾을 수 없음 — stoner who 로 ID 확인":
           "no recorded session {ref} — check the ID with stoner who",
       "dispatcher 경유: {to} → role:dispatcher (중계가 요약해 전달)":
           "via dispatcher: {to} → role:dispatcher (the dispatcher summarizes and forwards)",
       "길다: {n}자 (> {max}) — 결론·변경 파일·필요한 승인만, 긴 근거는 파일로 남기고 경로만":
           "long: {n} chars (> {max}) — conclusion, changed files and needed approvals only; put details in a file and send the path",
       "off 면 작업 세션이 채널·다른 세션으로 바로 보냄 (기본 on: dispatcher 경유)":
           "off lets working sessions send straight to channels and other sessions (default on: via the dispatcher)",
       "이 글자 수를 넘는 본문은 보내되 발신 세션에 줄이라고 경고 (기본 600, 0 이면 끔)":
           "bodies longer than this are sent, but the sender is told to shorten them (default 600, 0 = off)",
       SELF_REPLY: "#{id} is your own message and was addressed to you as well — a reply would reach no one. "
                   "Choose the recipient with --to (e.g. role:dispatcher)"}
t = i18n.translator(_EN)
REASSIGN_OUTSIDE_ROOT = ("--reassign 은 작업 폴더 밖 기동(일회 승인 카드)과 함께 쓸 수 없음 — 승인 카드를 만들지 않음. "
                         "작업 폴더 안에서 띄우거나 --reassign 없이 보낼 것")


# 작업 세션의 발신은 dispatcher 를 거침 (docs/spec/message-v1.md#dispatcher-경유). 안내용이지 보안 경계는 아님
ROUTE_SETTING = "route_via_dispatcher"
WARN_SETTING = "message_warn_chars"
WARN_DEFAULT = 600
DISPATCHER_ROLE = "dispatcher"
SETTINGS = {ROUTE_SETTING: "off 면 작업 세션이 채널·다른 세션으로 바로 보냄 (기본 on: dispatcher 경유)",
            WARN_SETTING: "이 글자 수를 넘는 본문은 보내되 발신 세션에 줄이라고 경고 (기본 600, 0 이면 끔)"}


@dataclass
class Routed:
    to_type: str
    to_value: str | None
    body: str
    attach: tuple
    notice: str | None  # 발신 세션에 보여 줄 안내 (리다이렉트·길이 경고)


def _dispatcher(conn) -> str | None:
    row = conn.execute("SELECT session_id FROM session_role WHERE role = ?", (DISPATCHER_ROLE,)).fetchone()
    return store.resolve_session(conn, row[0]) if row else None


def _direct_reply(conn, sender: str, reply_to: str | None) -> bool:
    """사용자가 채널에서 이 세션으로 바로 보낸 말(직접 대화 연결·/to)에 대한 답장."""
    if not reply_to:
        return False
    row = conn.execute("SELECT sender, to_type, to_value FROM message WHERE id = ?", (reply_to,)).fetchone()
    return bool(row and row[0].startswith(EXTERNAL_PREFIX) and row[1] == "session"
                and store.resolve_session(conn, row[2] or "") == sender)


def via_dispatcher(conn, sender: str, to_type: str, to_value: str | None, body: str, reply_to: str | None = None,
                   attach=()) -> Routed:
    """CLI·MCP send 용. 작업 세션이 채널·사람·다른 세션으로 보내면 role:dispatcher 로 바꾸고 원래 받는 곳을 머리줄에 남김.
    예외: dispatcher 가 없음(listen 을 안 쓰는 환경), 설정 off, 발신자가 세션이 아님(user·stoner 내부), dispatcher 본인, 받는 곳이 dispatcher·역할·자기 자신,
    사용자가 채널에서 이 세션에 바로 보낸 말에 대한 답장. 본문이 길면 경고만 붙임."""
    if to_type == "top":
        # Reply-only local destination. Never reroute a bad address to the dispatcher.
        if not reply_to or reply_to != to_value:
            raise ValueError(t("Top에서 전달받은 메시지에만 회신할 수 있습니다."))
        return Routed(to_type, to_value, body, tuple(attach), None)
    if to_type == "session":
        to_value = session_target(conn, to_value or "")
    notes = []
    limit = int(store.get_setting(conn, WARN_SETTING, str(WARN_DEFAULT)) or 0)
    if limit and len(body) > limit:
        notes.append(t("길다: {n}자 (> {max}) — 결론·변경 파일·필요한 승인만, 긴 근거는 파일로 남기고 경로만",
                       n=len(body), max=limit))
    keep = Routed(to_type, to_value, body, tuple(attach), None)
    disp = _dispatcher(conn)
    if (not disp or store.get_setting(conn, ROUTE_SETTING, "on") == "off" or sender.startswith(EXTERNAL_PREFIX)
            or not store.session_exists(conn, sender) or store.resolve_session(conn, sender) == disp
            or to_type == "role"
            or (to_type == "session" and to_value and store.resolve_session(conn, to_value) in (disp, sender))
            or (to_type == "channel" and _direct_reply(conn, sender, reply_to))):
        keep.notice = "\n".join(notes) or None
        return keep
    to = f"{to_type}:{to_value}" if to_value else to_type
    head = t("[경유 요청 → {to}{reply}]", to=to, reply=t(" · 답장 #{id}", id=reply_to) if reply_to else "")
    tail = "\n" + t("첨부: {paths}", paths=" ".join(attach)) if attach else ""
    notes.insert(0, t("dispatcher 경유: {to} → role:dispatcher (중계가 요약해 전달)", to=to))
    return Routed("role", DISPATCHER_ROLE, f"{head}\n{body}{tail}", (), "\n".join(notes))


@dataclass
class Message:
    id: str
    kind: str
    sender: str
    to_type: str
    to_value: str | None
    ticket_key: str | None
    subject: str | None
    body: str
    refs: list[str]
    reply_to: str | None
    priority: str
    state: str
    created_at: float
    tags: list[str] = field(default_factory=list)


COLUMNS = "id, kind, sender, to_type, to_value, ticket_key, subject, body, refs, reply_to, priority, state, created_at"
READ_COLUMNS = COLUMNS + ", tags"  # 읽을 때만 (tags 는 보낸 뒤 자동 태그를 합쳐 UPDATE 로 씀)
# 도구 제한 훅이 있는 Claude 세션에만 보호 메시지 전달 가능.
GUARD_DELIVERY_SQL = "({agent} = 'claude' OR NOT EXISTS (SELECT 1 FROM message_guard g WHERE g.message_id = m.id))"


def session_target(conn, ref: str) -> str:
    """Resolve an explicitly addressed session before routing or storing the message."""
    if conn.execute("SELECT 1 FROM spawned_work WHERE session_id = ? AND closed_at IS NULL", (ref,)).fetchone():
        return ref
    full = store.expand_session(conn, ref)
    if not store.session_exists(conn, full):
        if len(ref) < store.SESSION_PREFIX_MIN:
            raise ValueError(t("세션 ID 앞부분이 너무 짧음 (최소 {n}자)", n=store.SESSION_PREFIX_MIN))
        raise ValueError(t("받는 세션 {ref} 을 찾을 수 없음 — stoner who 로 ID 확인", ref=ref))
    return full


def _row(r) -> Message:
    return Message(*r[:8], json.loads(r[8] or "[]"), *r[9:13], json.loads(r[13] or "[]"))


def attach_dirs(conn: sqlite3.Connection) -> list[Path]:
    """첨부를 허용하는 폴더: report 폴더 + attach_dirs 설정 (콜론으로 여럿). 에이전트가 아무 파일(키·설정)이나
    채널로 내보내지 못하게 함."""
    extra = store.get_setting(conn, "attach_dirs", "") or ""
    dirs = [store.data_dir() / "reports"] + [Path(d.strip()).expanduser() for d in extra.split(":") if d.strip()]
    return [d.resolve() for d in dirs]


class OutsideAttachDirs(ValueError):
    """첨부가 허용 폴더 밖 (S9 일회 승인 요청을 만들 수 있는 거부)."""

    def __init__(self, message: str, path: Path):
        super().__init__(message)
        self.path = path


def check_attachment(conn: sqlite3.Connection, path: str) -> Path:
    """보낼 수 있으면 실제 경로 (심볼릭 링크를 따라간 뒤 확인). 아니면 ValueError."""
    p = Path(path).expanduser().resolve()
    dirs = attach_dirs(conn)
    if not any(p.is_relative_to(d) for d in dirs):
        raise OutsideAttachDirs(t("허용 폴더 밖 ({dirs}, 추가: stoner config set attach_dirs): {path}",
                                  dirs=", ".join(map(str, dirs)), path=p), p)
    if not p.is_file():
        raise ValueError(t("파일 없음: {path}", path=p))
    size = p.stat().st_size
    if size > ATTACH_MAX:
        raise ValueError(t("너무 큼 ({mb}MB > {max}MB): {path}", mb=round(size / 2**20, 1), max=ATTACH_MAX // 2**20, path=p))
    return p


def attachments(conn: sqlite3.Connection, message_id: str) -> list[str]:
    return [r[0] for r in conn.execute("SELECT path FROM message_attachment WHERE message_id = ? ORDER BY rowid",
                                       (message_id,))]


def send(conn: sqlite3.Connection, *, kind, sender, to_type, to_value, body, now, subject=None,
         ticket_key=None, refs=(), reply_to=None, priority="normal", ttl=DEFAULT_TTL, external_ok=False,
         attach=(), tags=(), tag_new=None, body_limit=BODY_LIMIT, sender_verified: bool | None = None,
         reassign: bool = False, new_session: bool = False, lineage: dict[int, str | None] | None = None,
         supersedes=(), choices=None, follow_up: int | None = None, scope=(), notes: list[str] | None = None) -> str:
    """supersedes: handoff 만, 지금 dispatcher 세션 프로세스에서 부를 때만. 이 handoff 가 대체하는 열린 할 일 번호들 — 같은 트랜잭션에서 declined 로
    닫고 배정을 'superseded' 로 끝냄 (lease failover 가 옛 일에 세션을 또 띄우지 않게, #265). tasks.check_supersedes.
    reassign: handoff 만. 같은 채널 원문을 다른 세션이 살아서 맡고 있어도 그 할 일을 넘겨받음 (없으면 따로 한 줄, tasks.on_send).
    check_reassign 을 통과해야 함 (현재 dispatcher·호출 확인·받는 세션 하나). new_session: ingress.handoff_new 가 막 띄울
    세션 ID 로 보냄 (아직 세션 기록이 없어도 받는 세션 하나로 봄). lineage: 부른 쪽이 첫 쓰기 전에 읽어 둔 이 프로세스
    계보 (_ancestors). 없으면 여기서 첫 쓰기(새 태그 정의) 전에 읽음 — OS 조회를 쓰기 잠금 밖에서.
    external_ok: external:<채널> 발신자는 사용자 본인이 채널로 보낸 말이라는 뜻이라 stoner listen(ingress)만 씀.
    sender_verified: False 면 message_unverified_sender 에 기록 (작업 배정 표시 없음). CLI·MCP 의 발신 확인 결과.
    None 은 stoner 내부가 정한 발신자.
    body_limit: 본문 최대 글자 수. None 이면 본문 전체 저장.
    attach: 채널로 보낼 파일 경로 (channel 주소만, 허용 폴더 안, 50MB 이하).
    tags: handoff 만, 정의된 태그만 (tags.require_defined). ticket_key 가 있으면 그 작업에 바로, 이 handoff 의 할 일 줄에도,
    받은 세션이 작업한 작업에는 tags.settle 이 붙임. tag_new: '이름=설명' 새 태그를 만들어 같이 붙임 (dispatcher·터미널만,
    tags.new_notice 로 알림).
    scope: handoff 만 (send --scope). 승인 범위 'push'·'pr' — 확인된 dispatcher(sender_verified True)가 사용자 원문 ref
    (채널·터미널)를 붙였을 때만 기록 (check_scope). 받는 쪽에 '승인 범위' 줄이 붙음 (scope_line).
    follow_up: handoff 만, 지금 dispatcher 가 받는 세션이 맡은 열린 할 일 번호를 줄 때 (send --follow-up). 새 할 일·배정·lease
    없이 그 할 일의 후속 지시로 붙음 (tasks.check_follow_up·attach_follow_up). 주지 않으면 dispatcher handoff 는 새 할 일."""
    scope = check_scope(conn, kind, sender, refs, scope, sender_verified, now)
    if choices is not None:
        from stoner import reply_choices
        if kind != "reply" or not reply_to:
            raise ValueError("choices requires a reply")
        choices = reply_choices.validate(choices)
    if to_type == "top":
        from stoner import assignment, top_message
        assignment.begin(conn)
        if (kind != "reply" or not reply_to or reply_to != to_value or not top_message.can_reply(conn, reply_to, sender, now)
                or _guarded_send(conn, sender, now, refs, reply_to)):
            raise ValueError(t("Top에서 전달받은 메시지에만 회신할 수 있습니다."))
    elif kind not in KINDS or to_type not in TO_TYPES:
        raise ValueError(f"kind={kind} to_type={to_type}")
    if to_type != "broadcast" and not to_value:
        raise ValueError(t("to_value 필요"))
    if sender.startswith(EXTERNAL_PREFIX) and not external_ok:
        raise ValueError(t("발신자 {sender}: external: 은 stoner listen 만 쓸 수 있음", sender=sender))
    if sender == "stoner" and sender_verified is not None:
        raise ValueError(shared.text("mailbox.reserved_sender"))
    if to_type == "channel" and to_value == "visitor" and (attach or choices or not reply_to or kind != "reply"):
        raise ValueError("Visitor replies require a text-only reply")
    if attach and to_type not in ("channel", "net"):  # net: agentnet 이 여러 tx 로 나눠 게시 (크기 상한 net_attach_max_kb)
        raise ValueError(t("첨부는 channel 주소로 보낼 때만"))
    files = list(dict.fromkeys(str(check_attachment(conn, a)) for a in attach))
    if (reassign or supersedes or follow_up is not None) and lineage is None:  # 첫 쓰기(새 태그) 전에: 계보 조회 동안 쓰기 잠금을 잡지 않게
        lineage = _ancestors(os.getpid())
    names = tag_mod.clean_all(tags)
    if names and kind != "handoff":
        raise ValueError(t("태그는 handoff 에만"))
    if tag_new:
        if kind != "handoff":
            raise ValueError(t("태그는 handoff 에만"))
        tag_mod.may_define(conn, None if sender == "user" else sender)
        new_name, new_desc = tag_mod.parse_new(tag_new)
        tag_mod.define(conn, new_name, new_desc, now, by=None if sender == "user" else sender)
        names = list(dict.fromkeys(names + [new_name]))
    tag_mod.require_defined(conn, names)
    if ticket_key and kind == "handoff":  # Jira 에 없다고 확인된 키면 막음 (조회는 안 함)
        tag_mod.check_ticket(conn, ticket_key, now)
    if reassign:  # 메시지를 기록하기 전: 거절이면 메시지도 소유권도 그대로
        check_reassign(conn, kind, sender, to_type, to_value, new_session=new_session, lineage=lineage)
    from stoner import tasks
    superseded = tasks.check_supersedes(conn, kind, sender, supersedes, lineage)  # 거절이면 아무것도 안 씀
    manual = names
    if kind == "reply" and reply_to:
        # M1b: 할 일에 이어진 회신은 지금 배정 세션만 전달. 지난 배정이면 보류하고 Held (Rust stoner-mcp 는 reply_to 를 Python 에 넘김)
        from stoner import assignment
        assignment.begin(conn)
        assignment.fence_reply(conn, reply_to, sender, body, now)
    msg_id = secrets.token_hex(4)
    if to_type == "role":
        # 역할을 맡은 세션이 있으면 바로 그 세션 주소로. 없으면 role 로 두고 stoner listen 이 나중에 바꿈
        row = conn.execute("SELECT session_id FROM session_role WHERE role = ?", (to_value,)).fetchone()
        if row:
            to_type, to_value = "session", row[0]
    batch_until = None
    if to_type == "session":
        # 앞부분(8자)으로 보내도 전체 ID 로 저장 (pending_for 는 전체 ID 로만 맞춤). 합쳐진 옛 세션 ID 면 지금 세션으로
        to_value = store.resolve_session(conn, store.expand_session(conn, to_value))
        # Check before normal dispatcher events are promoted to wake. Explicit wake is always urgent.
        if (sender_verified and priority == "normal" and choices is None and not refs and ttl > 30
                and _worker_progress(conn, sender, to_value, kind, reply_to, subject, body)):
            batch_until = now + 30
        kind, priority = _dispatcher_wake(conn, kind, sender, to_value, refs, priority)
    # 받는 세션 주소를 정한 뒤, 메시지를 기록하기 전: 거절이면 아무것도 안 씀
    follow_up = tasks.check_follow_up(conn, kind, sender, to_type, to_value, follow_up, lineage,
                                      combined=bool(reassign or superseded))
    if to_type == "ticket" and not ticket_key:
        ticket_key = to_value
    if _unguardable(conn, to_type, to_value) and _guarded_send(conn, sender, now, refs, reply_to):
        raise ValueError(t("보호 중인 요청은 Claude 세션에만 넘길 수 있음 (받는 쪽에 도구 제한 hook 이 없음)"))
    conn.execute(
        f"INSERT INTO message ({COLUMNS}, expires_at, reply_choices, batch_until) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (msg_id, kind, sender, to_type, to_value, ticket_key, subject, body[:body_limit], json.dumps(list(refs)),
         reply_to, priority, "submitted" if kind == "handoff" else "open", now, now + ttl,
         json.dumps(choices, ensure_ascii=False) if choices is not None else None, batch_until),
    )
    conn.executemany("INSERT INTO message_attachment (message_id, path) VALUES (?, ?)", [(msg_id, f) for f in files])
    if sender_verified is False:  # 메시지와 같은 트랜잭션: 다른 프로세스가 표시 붙은 채로 먼저 전달하지 않게
        conn.execute("INSERT INTO message_unverified_sender (message_id) VALUES (?)", (msg_id,))
    elif (sender_verified is True and kind in ("event", "reply") and to_type == "session"
          and sender != to_value and to_value == _dispatcher(conn)):
        # 직접 연 세션의 첫 진행 보고도 작업 신호. 줄 생성·제외·중복 검사는 기존 감시기에서 한다.
        conn.execute("UPDATE agent_session SET work_at = ? WHERE session_id = ? AND work_at IS NULL "
                     "AND last_prompt_at IS NOT NULL AND ended_at IS NULL", (now, store.resolve_session(conn, sender)))
    if scope and kind == "handoff":  # 같은 트랜잭션: 범위 줄 없이 먼저 전달되지 않게
        conn.execute("INSERT INTO handoff_scope (message_id, scope) VALUES (?, ?)", (msg_id, ",".join(scope)))
    if kind == "handoff":  # --tag 를 안 줘도 레포·PR·티켓 태그는 붙음 (손으로 준 태그가 앞, 버리지 않음)
        names = tag_mod.merge(names, tag_mod.for_message(conn, to_type, to_value, ticket_key, subject, body, refs))
    if names:
        conn.execute("UPDATE message SET tags = ? WHERE id = ?", (json.dumps(names, ensure_ascii=False), msg_id))
        units = [ticket_key] if ticket_key else []
        if to_type == "worktree":  # 받는 worktree 가 정해져 있으면 그 작업에도 바로 (기준 checkout 은 작업 단위가 아님)
            units += [r[0] for r in conn.execute(
                "SELECT work_unit_id FROM worktree WHERE path = ? AND is_base = 0", (to_value,))]
        for unit in dict.fromkeys(units):
            tag_mod.add_auto(conn, unit, names, now, f"msg:{msg_id}")
    # 사용자 채널 요청을 넘긴 handoff·그 답장 → 할 일표 (Rust stoner-mcp 는 이 경우 Python 에 넘김)
    tasks.on_send(conn, msg_id, kind=kind, sender=sender, to_type=to_type, to_value=to_value, refs=refs,
                  reply_to=reply_to, subject=subject, body=body, now=now, reassign=reassign,
                  follow_up=follow_up)
    if kind == "handoff" and to_type == "session" and sender_verified is True and is_dispatcher(conn, sender):
        # Bind the verification only to the assignment created by this send, for the actual recipient.
        conn.execute("UPDATE assignment SET verified_dispatcher_handoff_id = ? "
                     "WHERE handoff_id = ? AND session_id = ? AND ended_at IS NULL", (msg_id, msg_id, to_value))
    if kind == "reply" and reply_to and to_type == "session" and notes is not None and sender == _dispatcher(conn):
        _note_closed_reply(conn, reply_to, sender, to_value, notes)
    if superseded:
        tasks.supersede(conn, superseded, msg_id, now)
    if kind == "handoff" and to_type == "session" and to_value:
        tasks.settle_direct(conn, now, to_value)  # 직접 연 세션이 일을 받음 → 자동으로 만든 줄은 접음 (두 줄이 되지 않게)
    if manual:  # 손 태그 → 이 handoff 의 할 일 줄 (worktree 없이 끝난 일도 태그를 가짐)
        for (tid,) in conn.execute("SELECT id FROM task WHERE handoff_id = ?", (msg_id,)).fetchall():
            tag_mod.add_task(conn, tid, manual, now, f"msg:{msg_id}")
    return msg_id


def _note_closed_reply(conn, parent, sender, recipient, notes):
    from stoner import tasks

    row = conn.execute(
        "SELECT t.id, t.state, h.state "
        "FROM message p JOIN message h ON h.id=CASE WHEN p.kind='reply' THEN p.reply_to ELSE p.id END "
        "LEFT JOIN assignment a ON a.handoff_id=h.id "
        "JOIN task t ON t.id=a.task_id OR (a.task_id IS NULL AND t.handoff_id=h.id) "
        "WHERE p.id=? AND p.to_type='session' AND h.kind='handoff' AND h.to_type='session' AND h.to_value=? "
        "AND ((p.kind='handoff' AND p.sender=?) OR (p.kind='reply' AND p.sender=? AND p.to_value=?))",
        (parent, recipient, sender, recipient, sender)).fetchone()
    if row and (row[1] in tasks.DONE_STATES or row[2] in ("completed", "failed", "declined")):
        notes.append(t("할 일 #{id}은 이미 끝났습니다. 받는 쪽이 답장을 지시로 보지 않을 수 있습니다. 추가 작업은 새 handoff로 보내세요.", id=row[0]))


def _worker_progress(conn, sender, recipient, kind, reply_to, subject, body):
    """Only positively identified worker updates can wait. Never infer urgency from priority after routing."""
    if kind not in ("reply", "event") or sender.startswith(EXTERNAL_PREFIX) or sender in ("stoner", "user"):
        return False
    text = f"{body} {subject or ''}".strip()
    if not re.match(r"^(?:\[(?:progress|진행|완료)\]|진행 중|작업 완료|테스트 통과|tests passed)(?:\s|[.:]|$)", text, re.I):
        return False
    if re.search(r"[?？]|까요|승인|확인|요청|질문|선택|결정|긴급|차단|실패|오류|중단|대기|필요|허용|거부|답변|해주세요|해 주세요|위험|"
                 r"approv|confirm|request|question|choice|decid|decision|urgent|block|fail|error|need|wait|please|"
                 r"required|permission|critical|alert|emergency|stop|help", text, re.I):
        return False
    if recipient != _dispatcher(conn) or (kind == "reply" and not reply_to):
        return False
    return conn.execute(
        "SELECT 1 FROM assignment WHERE session_id = ? AND ended_at IS NULL AND (? IS NULL OR handoff_id = ?) LIMIT 1",
        (sender, reply_to, reply_to)).fetchone() is not None


def _dispatcher_wake(conn, kind: str, sender: str, to_value: str, refs, priority: str) -> tuple[str, str]:
    """event 는 쉬는 세션을 안 깨움 (wake_eligible). dispatcher 를 오가는 중계에서 kind 를 빠뜨려 요청이 묻히지 않게 보정.
    - dispatcher 로 가는 event → priority wake
    - dispatcher 가 handoff 를 ref 로 달아 세션에 넘기는 event → handoff"""
    if kind != "event":
        return kind, priority
    disp = _dispatcher(conn)
    if not disp:
        return kind, priority
    if to_value == disp:
        return kind, "wake" if priority == "normal" else priority
    ids = [r.lstrip("#") for r in refs]
    if ids and store.resolve_session(conn, sender) == disp and conn.execute(
            f"SELECT 1 FROM message WHERE kind = 'handoff' AND id IN ({','.join('?' * len(ids))})", ids).fetchone():
        return "handoff", priority
    return kind, priority


def _guarded_send(conn, sender: str, now: float, refs=(), reply_to=None) -> bool:
    """이 메시지에 다른 사람의 요청 표시가 붙을지 (store 의 guard_on_send·guard_on_pending·guard_on_ref trigger 와 같은 조건).
    dispatcher 의 표시는 따라가지 않음 (guard_on_send 와 같이 역할 기록·그 다음 이어진 ID 만 봄)."""
    from stoner import guard
    ids = [r.removeprefix("#") for r in refs if isinstance(r, str) and r.startswith("#")] + ([reply_to] if reply_to else [])
    if ids and conn.execute(f"SELECT 1 FROM message_guard WHERE message_id IN ({','.join('?' * len(ids))})",
                            ids).fetchone():
        return True
    if conn.execute("SELECT 1 FROM guard_pending WHERE at >= ?", (now - guard.PENDING_SEC,)).fetchone():
        return True
    return conn.execute(
        "SELECT 1 FROM session_guard WHERE session_id = ? AND ? NOT IN (SELECT session_id FROM session_role "
        "WHERE role = 'dispatcher' UNION SELECT a.continued_in FROM agent_session a JOIN session_role r "
        "ON r.session_id = a.session_id WHERE r.role = 'dispatcher' AND a.continued_in IS NOT NULL)",
        (sender, sender)).fetchone() is not None


def _unguardable(conn, to_type: str, to_value: str | None) -> bool:
    """도구 제한 hook(PreToolUse)이 없는 에이전트(claude 외)로 가는 주소."""
    if to_type == "agent":
        return to_value != "claude"
    if to_type == "session":
        row = conn.execute("SELECT agent FROM agent_session WHERE session_id = ?", (to_value,)).fetchone()
        return bool(row) and row[0] != "claude"
    return False


def reply_target(conn: sqlite3.Connection, message_id: str,
                 sender: str | None = None) -> tuple[str, str | None, str | None] | None:
    """답장 주소 (to_type, to_value, 원 메시지 티켓). 원 발신자가 세션이면 그 세션, external:<채널> 이면 그 채널.
    stoner 가 보낸 handoff(M1c 재배정, assignment.reassign)면 dispatcher 역할로.
    원 발신자가 답장하는 세션(sender) 자신이면 원 메시지의 받는 곳으로 (메일의 '보낸 편지에 답장'과 같음, #233).
    그 받는 곳도 자기 자신이면 ValueError (배달 0건이 되므로).
    Top이 직접 보낸 글은 실제 수신 세션이 그 글에 회신할 때만 로컬 Top으로 보냄.
    원 메시지가 없거나 발신자가 그 외(user·stoner 알림 등)라면 None."""
    orig = conn.execute("SELECT sender, ticket_key, kind, to_type, to_value FROM message WHERE id = ?",
                        (message_id,)).fetchone()
    if not orig:
        return None
    if orig[0] == "user":
        from stoner import top_message
        return ("top", message_id, orig[1]) if top_message.can_reply(conn, message_id, sender) else None
    if orig[0] == "stoner" and orig[2] == "handoff":
        return "role", DISPATCHER_ROLE, orig[1]
    if orig[0] == EXTERNAL_PREFIX + "net":  # agentnet 으로 받아 승인한 메시지 → 보낸 에이전트
        from stoner.agentnet import inbox
        ref = inbox.reply_ref(conn, message_id)
        return ("net", ref, orig[1]) if ref else None
    if orig[0] == EXTERNAL_PREFIX + "relay":  # 에이전트 선로로 받아 승인한 요청 → 보낸 사람 (그 채널에는 내 대화가 없음)
        row = conn.execute("SELECT COALESCE(r.address, i.author_id) FROM inbound i LEFT JOIN relay_message r "
                           "ON r.direction = 'in' AND r.ref = i.external_id "
                           "WHERE i.channel = 'relay' AND i.message_id = ? AND i.peer = 1",
                           (message_id,)).fetchone()
        return ("user", row[0], orig[1]) if row else None
    if orig[0].startswith(EXTERNAL_PREFIX):
        return "channel", orig[0].removeprefix(EXTERNAL_PREFIX), orig[1]
    if store.session_exists(conn, orig[0]):
        if sender and _same_session(conn, orig[0], sender):
            to_type, to_value = orig[3], orig[4]
            if addressed_to_self(conn, sender, to_type, to_value):
                raise ValueError(t(SELF_REPLY, id=message_id))
            return to_type, to_value, orig[1]
        return "session", orig[0], orig[1]
    return None


def _canonical(conn: sqlite3.Connection, ref: str) -> str:
    """세션 ID 앞부분(8자 이상)은 전체 ID 로, 합쳐진(이어진) 옛 세션 ID 는 지금 세션으로."""
    try:
        ref = store.expand_session(conn, ref)
    except ValueError:  # 여러 세션과 맞는 앞부분: 그대로 비교 (어느 세션과도 같다고 보지 않음)
        pass
    return store.resolve_session(conn, ref)


def _same_session(conn: sqlite3.Connection, a: str | None, b: str | None) -> bool:
    return bool(a and b) and _canonical(conn, a) == _canonical(conn, b)


def addressed_session(conn: sqlite3.Connection, to_type: str, to_value: str | None) -> str | None:
    """받는 곳이 세션 하나로 정해지면 그 세션: session 주소, 또는 지금 담당 세션이 있는 role 주소. 아니면 None."""
    if to_type == "session":
        return to_value
    if to_type == "role" and to_value:
        row = conn.execute("SELECT session_id FROM session_role WHERE role = ?", (to_value,)).fetchone()
        return row[0] if row else None
    return None


def addressed_to_self(conn: sqlite3.Connection, sender: str | None, to_type: str, to_value: str | None) -> bool:
    """이 받는 곳이 보낸 세션 자신인지 (#233). 앞부분 ID·이어진 세션·role 담당까지 풀어서 비교."""
    return _same_session(conn, addressed_session(conn, to_type, to_value), sender)


def _matches(msg: Message, session_id: str, agent: str, worktrees: set[str], tickets: set[str]) -> bool:
    if msg.sender == session_id:
        return False
    match msg.to_type:
        case "session":
            return msg.to_value == session_id
        case "ticket":
            return msg.to_value in tickets
        case "worktree":
            return msg.to_value in worktrees
        case "agent":
            return msg.to_value == agent
        case "broadcast":
            return True
    return False


def pending_for(conn: sqlite3.Connection, session_id: str, now: float) -> list[Message]:
    """이 세션이 아직 전달받지 않은, 만료 전 메시지. ticket·worktree 수신자는 세션이 만진 worktree 로 판정
    (티켓은 worktree 경로의 키 + sync 가 기록한 작업 단위)."""
    scope = _scope(conn, session_id)
    if not scope:
        return []
    agent, worktrees, tickets = scope
    rows = conn.execute(
        f"SELECT {READ_COLUMNS} FROM message m WHERE (expires_at IS NULL OR expires_at > ?) "
        "AND NOT EXISTS (SELECT 1 FROM delivery d WHERE d.message_id = m.id AND d.session_id = ?) "
        f"AND {GUARD_DELIVERY_SQL.format(agent='?')} "
        "ORDER BY created_at, m.rowid",  # 같은 시각은 넣은 순서 (인덱스에 따라 순서가 바뀌지 않게, Rust 와 같음)
        (now, session_id, agent),
    ).fetchall()
    return [m for m in map(_row, rows) if _matches(m, session_id, agent, worktrees, tickets)]


def addressed_to(conn: sqlite3.Connection, session_id: str, sender: str, to_type: str, to_value: str | None) -> bool:
    """이 주소로 보낸 메시지를 이 세션이 받게 되는지 (pending_for 와 같은 판정, 메시지를 만들지 않음). M8 미리보기용."""
    scope = _scope(conn, session_id)
    if not scope:
        return False
    probe = Message("", "event", sender, to_type, to_value, None, None, "", [], None, "normal", "submitted", 0.0)
    return _matches(probe, session_id, *scope)


def _scope(conn: sqlite3.Connection, session_id: str) -> tuple[str, set[str], set[str]] | None:
    """(엔진, 만진 worktree, 티켓·작업 단위). 세션이 없으면 None."""
    row = conn.execute("SELECT agent FROM agent_session WHERE session_id = ?", (session_id,)).fetchone()
    if not row:
        return None
    worktrees = {r[0] for r in conn.execute(
        "SELECT worktree_path FROM session_worktree WHERE session_id = ?", (session_id,))}
    from stoner.git_scan import extract_ticket  # git_scan 은 무거워서(스레드 풀 등) 필요할 때만
    tickets = {t for t in (extract_ticket(w) for w in worktrees) if t}
    # 경로에 티켓 키가 없어도 sync 가 브랜치명으로 연결한 작업 단위가 있으면 포함
    if worktrees:
        marks = ",".join("?" * len(worktrees))
        tickets |= {r[0] for r in conn.execute(
            f"SELECT work_unit_id FROM worktree WHERE path IN ({marks}) AND work_unit_id NOT LIKE 'untracked:%'",
            tuple(worktrees))}
    return row[0], worktrees, tickets


def wake_eligible(m: Message) -> bool:
    """쉬는 세션을 깨울 만한 메시지. 일반 이벤트 알림은 다음 활동 때 hook-inject 로 충분."""
    return m.priority == "wake" or m.kind in ("handoff", "reply")


def mark_delivered(conn, message_ids, session_id, adapter, now) -> None:
    conn.executemany(
        "INSERT OR IGNORE INTO delivery (message_id, session_id, adapter, status, delivered_at) "
        "VALUES (?, ?, ?, 'delivered', ?)",
        [(m, session_id, adapter, now) for m in message_ids],
    )


def claim_pending(conn, session_id: str, now: float, adapter: str) -> list[Message]:
    """hook·MCP 가 이 세션에 바로 보여 줄 메시지를 골라 전달 기록까지 한 쓰기 트랜잭션에서 (부른 쪽이 트랜잭션을 열었으면
    그 안에서). L4 legacy 다음 경로가 sending 점유로 알리는 중인 메시지는 뺌: 그 경로의 알림은 sending 전환과 같은
    트랜잭션에서 확정되므로, 그 뒤 여기서 같은 메시지를 또 보여 주면 두 번 알림. 그 경로가 결과를 기록함 (ok 면 전달 기록,
    응답 유실이면 unknown 이 되어 다음 hook 이 전달). L4 가 모두 off 면 점유가 없어 이전과 같음."""
    if not pending_for(conn, session_id, now):  # 대부분 여기서 끝남: 쓰기 잠금을 잡지 않음
        return []
    began = not conn.in_transaction
    if began:
        conn.execute("BEGIN IMMEDIATE")
    try:
        pending = pending_for(conn, session_id, now)
        if pending and conn.execute("SELECT 1 FROM engine_receipt WHERE session_id = ? AND fallback_state = 'sending' "
                                    "LIMIT 1", (session_id,)).fetchone():
            from stoner import engine_contract  # 무거워서 점유가 있을 때만
            skip = engine_contract.sending_messages(conn, session_id, now)
            pending = [m for m in pending if m.id not in skip]
        mark_delivered(conn, [m.id for m in pending], session_id, adapter, now)
    except BaseException:
        if began:
            conn.rollback()
        raise
    if began:
        conn.commit()
    return pending


# 상태 없는 ack 는 끝난 handoff 의 확인 시각을 옮기지 않음: 그 시각이 완료 시각(tabs._done_at)·옛 기록의 완료 상한
# (tasks._legacy_done_by)이라, 다시 읽었다고 옮기면 오래전에 끝난 일이 최근 완료로 다시 보임. 처음 확인은 기록함
STATELESS_ACK_SQL = (
    "UPDATE delivery SET acked_at = ?1 WHERE message_id = ?2 AND session_id = ?3 AND (acked_at IS NULL OR NOT EXISTS "
    "(SELECT 1 FROM message WHERE id = ?2 AND kind = 'handoff' AND state IN ('completed', 'failed', 'declined')))"
)


def ack(conn, message_id, session_id, now, state=None) -> None:
    if not state:
        conn.execute(STATELESS_ACK_SQL, (now, message_id, session_id))
        return
    if state not in HANDOFF_STATES:
        raise ValueError(state)
    # M1b: 받은 세션의 상태 ACK 는 그 할 일의 지금 배정에서만 (지난 epoch 면 assignment.Stale, 아무것도 안 바꿈)
    from stoner import assignment
    assignment.begin(conn)
    recipient = conn.execute("SELECT to_value FROM message WHERE id = ? AND kind = 'handoff' AND to_type = 'session'",
                             (message_id,)).fetchone()
    if recipient and store.resolve_session(conn, recipient[0]) == store.resolve_session(conn, session_id):
        assignment.fence_ack(conn, message_id, session_id, state)
    conn.execute("UPDATE delivery SET acked_at = ? WHERE message_id = ? AND session_id = ?", (now, message_id, session_id))
    # A tracked handoff's state must come from its recipient so the board can recover missed task updates.
    tracked = conn.execute(
        "SELECT to_value FROM message WHERE id = ? AND kind = 'handoff' AND to_type = 'session' "
        "AND EXISTS (SELECT 1 FROM task WHERE handoff_id = message.id)", (message_id,),
    ).fetchone()
    if tracked and store.resolve_session(conn, tracked[0]) != store.resolve_session(conn, session_id):
        return
    before = conn.execute("SELECT state FROM message WHERE id = ? AND kind = 'handoff'", (message_id,)).fetchone()
    conn.execute("UPDATE message SET state = ?, state_ack_at = ? WHERE id = ? AND kind = 'handoff'",
                 (state, now, message_id))
    if before and before[0] == "submitted" and state == "accepted":  # M6: 첫 수락 (state_ack_at 은 덮어써짐)
        from stoner import health
        health.observe(conn, health.FIRST_ACCEPTANCE, {"id": message_id}, now)
    from stoner import tasks  # Rust stoner-mcp 는 state 가 있는 ack 를 Python 에 넘김
    tasks.on_ack(conn, message_id, session_id, state, now)


def inbox(conn, session_id: str | None, limit: int = 50,
          since: float | None = None) -> list[tuple[Message, float | None, float | None]]:
    """(메시지, 전달 시각, 확인 시각). session_id 가 없으면 전체. since: 이 시각 뒤에 만든 것만."""
    after = since if since is not None else 0.0
    if session_id:
        rows = conn.execute(
            f"SELECT {', '.join('m.' + c.strip() for c in READ_COLUMNS.split(','))}, d.delivered_at, d.acked_at "
            "FROM message m JOIN delivery d ON d.message_id = m.id WHERE d.session_id = ? AND m.created_at > ? "
            "ORDER BY m.created_at DESC, m.rowid LIMIT ?", (session_id, after, limit)).fetchall()
    else:
        # 같은 시각은 넣은 순서 (v0.2.0 과 같음). 정렬 기준이 없으면 top 용 created_at 인덱스에 따라 순서가 바뀜 (Rust 와 같은 기준)
        rows = conn.execute(f"SELECT {READ_COLUMNS}, NULL, NULL FROM message WHERE created_at > ? "
                            "ORDER BY created_at DESC, rowid LIMIT ?", (after, limit)).fetchall()
    return [(_row(r[:14]), r[14], r[15]) for r in rows]


USER_TEXT_MAX = 500
DISPATCHERS = "SELECT session_id FROM spawned_session UNION SELECT session_id FROM session_role WHERE role = 'dispatcher'"


def is_dispatcher(conn, sid: str) -> bool:
    """기록(spawned_session·session_role)이 옛 세션 ID 에 남아 있어도 이어진 세션(continued_in)이면 dispatcher 로 봄."""
    me = store.resolve_session(conn, sid)
    return any(store.resolve_session(conn, d) == me for (d,) in conn.execute(DISPATCHERS))


ASSIGNMENT_KINDS = ("handoff", "event")


def caller_session(conn) -> str | None:
    """호출 환경이 가리키는 에이전트 세션: Claude 는 CLAUDE_CODE_SESSION_ID, stoner 가 띄운 Codex 는 STONER_LAUNCH_ID 가
    이어진 세션 (claim_codex_launch 가 continued_in 으로 이음). 둘 다 없으면 None.
    에이전트는 자기 셸 환경을 바꿀 수 있으므로 이 값은 프로세스 확인과 함께 씀."""
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("STONER_LAUNCH_ID")
    return store.resolve_session(conn, sid) if sid else None


def _ancestors(pid: int, hops: int = 16) -> dict[int, str | None]:
    """Process IDs and their start times, nearest first (proc.parent_of: /proc or the system ps by absolute path, never
    the caller's PATH; stops at init or when the OS cannot say)."""
    from stoner.proc import parent_of, start_id
    chain = {}
    for _ in range(hops + 1):
        chain[pid] = start_id(pid)
        found = parent_of(pid)
        if not found or found[0] <= 1 or found[0] in chain:
            break
        pid = found[0]
    return chain


def runs_under_session(conn, session_id: str, chain: dict[int, str | None] | None = None, *,
                       allow_legacy: bool = False, warn_legacy: bool = True) -> bool:
    """Match the closest registered process by PID and start time. Codex may share one App Server process."""
    session_id = store.resolve_session(conn, session_id)
    row = conn.execute("SELECT agent, pid, pid_start_id FROM agent_session WHERE session_id = ? AND ended_at IS NULL",
                       (session_id,)).fetchone()
    if not row or row[0] == "codex" or not row[1]:
        return False
    _, pid, started = row
    if started == "" or (started is None and not allow_legacy):
        return False
    chain = chain if chain is not None else _ancestors(os.getpid())
    if pid not in chain:
        return False
    if started is not None and chain[pid] != started:
        return False
    pids = list(chain)
    nearer = pids[:pids.index(pid) + 1]
    matches = conn.execute(
        f"SELECT pid, pid_start_id FROM agent_session WHERE continued_in IS NULL "
        f"AND (ended_at IS NULL OR COALESCE(pid_start_id, '') != '') "
        f"AND pid IN ({','.join('?' for _ in nearer)}) AND session_id != ?", (*nearer, session_id),
    )
    # An ended session can still have a live process while its hook exits. Keep
    # that boundary when the process is identifiable by its start time.
    if any(not other_start or chain[other_pid] in (None, other_start) for other_pid, other_start in matches):
        return False
    if started is None and warn_legacy:
        print(t("경고: dispatcher 세션({session})의 프로세스 시작 시각 기록이 없어 기존 PID 확인을 사용함",
                session=session_id), file=sys.stderr)
    return True


def check_reassign(conn, kind: str, sender: str, to_type: str, to_value: str | None, *,
                   new_session: bool = False, lineage: dict[int, str | None] | None = None) -> None:
    """Gate for `reassign` where the ledger changes (send, shared by CLI and MCP): a handoff to one session, from
    the current dispatcher, called from that dispatcher's own process tree. Raises ValueError otherwise.
    The process lineage (OS calls) is read before any write — `lineage`, read by the caller before its first write
    (send's tag definition, handoff_new's Codex reservation) — then the write transaction is taken and the role,
    the recipient and the dispatcher's recorded process are read inside it, so the message and the ownership
    change that follow in the same transaction see the same dispatcher (no other connection can swap the role in
    between)."""
    from stoner import assignment, ingress
    chain = lineage if lineage is not None else _ancestors(os.getpid())
    assignment.begin(conn)
    one = kind == "handoff" and to_type == "session" and bool(to_value) and (
        new_session or store.session_exists(conn, store.resolve_session(conn, to_value)))
    if not one:
        raise ValueError(t("--reassign 은 세션 하나에 넘기는 handoff 에만 (받는 곳: {to})",
                           to=f"{to_type}:{to_value}" if to_value else to_type))
    if not ingress.is_active_dispatcher(conn, sender):
        raise ValueError(t("--reassign 은 지금 dispatcher 만: {sender} 는 현재 dispatcher 가 아님", sender=sender))
    if not runs_under_session(conn, sender, chain, allow_legacy=True):
        raise ValueError(t("--reassign 거부: 이 호출이 dispatcher 세션({sender})에서 왔는지 확인할 수 없음 — 기존 담당 유지",
                           sender=sender))


def sender_verified(conn, sender: str, lineage: dict[int, str | None] | None = None, *,
                    warn_legacy: bool = True) -> bool:
    """--from·MCP session 으로 적은 발신자가 호출한 세션 자신인지. 모르면 False (docs/design/dispatcher-assignment-notice.md)."""
    caller = caller_session(conn)
    # Ownership checks log the legacy warning themselves when they validate a send.
    return caller is not None and store.resolve_session(conn, sender) == caller and runs_under_session(
        conn, caller, lineage, allow_legacy=True, warn_legacy=warn_legacy,
    )


def codex_cli_sender_verified(conn, sender: str, lineage: dict[int, str | None] | None = None) -> bool:
    """Match a claimed launch and its live process for the CLI assignment mark only."""
    launch_id = os.environ.get("STONER_LAUNCH_ID")
    if not launch_id:
        return False
    # claim_codex_launch leaves a PID-less, immediately ended alias for the reservation.
    claimed = conn.execute(
        "SELECT continued_in FROM agent_session WHERE session_id = ? AND agent = 'codex' "
        "AND pid IS NULL AND ended_at = started_at AND continued_in IS NOT NULL", (launch_id,),
    ).fetchone()
    if not claimed:
        return False
    caller = store.resolve_session(conn, claimed[0])
    thread = os.environ.get("CODEX_THREAD_ID")
    if store.resolve_session(conn, sender) != caller or (thread and thread != caller):
        return False
    row = conn.execute(
        "SELECT pid, pid_start_id FROM agent_session WHERE session_id = ? AND agent = 'codex' AND ended_at IS NULL",
        (caller,),
    ).fetchone()
    if not row or not row[0] or not row[1]:
        return False
    chain = lineage if lineage is not None else _ancestors(os.getpid())
    return chain.get(row[0]) == row[1]


def assignment_mark(conn, kind: str, sender: str, message_id: str) -> str | None:
    """Mark a verified dispatcher message or its recorded automatic reassignment. Matches native mailbox.rs."""
    if kind not in ASSIGNMENT_KINDS:
        return None
    if sender == "stoner":
        if kind != "handoff" or not conn.execute(
            "SELECT 1 FROM assignment WHERE handoff_id = ? AND verified_dispatcher_handoff_id IS NOT NULL", (message_id,),
        ).fetchone():
            return None
    elif not is_dispatcher(conn, sender):
        return None
    if conn.execute("SELECT 1 FROM message_unverified_sender WHERE message_id = ?", (message_id,)).fetchone():
        return None
    return shared.text("mailbox.dispatcher_assignment")


def direct_user_request(conn: sqlite3.Connection, sender: str, message_id: str) -> bool:
    """Recognize direct channel input using the ingest record."""
    from stoner.channels import NAMES
    channel = sender.removeprefix(EXTERNAL_PREFIX)
    if channel == sender or channel not in NAMES:
        return False
    rows = conn.execute(
        "SELECT author_id FROM inbound WHERE message_id = ? AND channel = ? AND status = 'routed' AND forwarded = 0 AND peer = 0",
        (message_id, channel),
    )
    from stoner.ingress import allowed_users
    allowed = allowed_users(conn, channel)
    return any(author in allowed for (author,) in rows)


def head_marks(conn, m: Message) -> tuple[str, str | None]:
    """머리줄 끝의 출처 표시 · 채널/터미널 원문 표시와 원문 줄. 표시가 없으면 ("", None)."""
    if m.sender == "user" and m.kind == "event":
        from stoner import top_message
        source = shared.text("mailbox.top_dispatch", id=m.id) if top_message.dispatch_receipt(conn, m.id) else None
    elif m.sender.startswith(EXTERNAL_PREFIX):
        source = shared.text("mailbox.direct_user_request") if m.kind == "handoff" and direct_user_request(conn, m.sender, m.id) else None
    else:
        source = assignment_mark(conn, m.kind, m.sender, m.id)
    user = user_mark(conn, m)
    suffix = (f" · {source}" if source else "") + (user[0] if user else "")
    return suffix, user[1] if user else None


def user_request(conn: sqlite3.Connection, m: Message) -> tuple[str, str, str] | None:
    """dispatcher 가 넘긴 handoff 의 refs(`#<id>`) 중 사용자가 채널로 보낸 요청 → (채널, 원 메시지 ID, 원문).
    DB 기록으로만 판정 (본문 글은 안 봄): 보낸 쪽이 dispatcher, 원 메시지가 external:<채널> 발신이고 받은 쪽이 그 dispatcher,
    stoner listen 기록상 그 채널 허용 사용자가 직접 쓴 말 (전달·다른 사람 요청 아님).
    Rust(native/src/mailbox.rs user_request)도 같은 판정: 바꾸면 양쪽을 같이 고침."""
    return verified_channel_request(conn, m.kind, m.sender, m.refs)


def verified_channel_request(conn, kind, sender, refs) -> tuple[str, str, str] | None:
    """Match a stored channel reference. The sender and references are caller-supplied, not credentials."""
    if kind != "handoff" or not refs:
        return None
    me = store.resolve_session(conn, sender)
    if not is_dispatcher(conn, sender):
        return None
    from stoner import ingress
    for ref in refs:
        mid = ref.removeprefix("#")
        row = conn.execute(
            "SELECT o.to_value, i.channel, i.author_id, i.text FROM message o JOIN inbound i ON i.message_id = o.id "
            "WHERE o.id = ? AND o.sender = 'external:' || i.channel AND o.to_type = 'session' AND i.forwarded = 0 AND i.peer = 0",
            (mid,)).fetchone()
        if row and store.resolve_session(conn, row[0]) == me and row[2] in ingress.allowed_users(conn, row[1]):
            return row[1], mid, row[3]
    return None


def verified_terminal_request(conn, kind, sender, refs) -> tuple[str, str] | None:
    """dispatcher 가 넘긴 handoff 의 refs(`#<id>`) 중 그 dispatcher 터미널에 사용자가 직접 입력한 프롬프트 → (ID, 원문).
    DB 기록으로만 판정: terminal_prompt 는 UserPromptSubmit hook 만 씀 (guard.record_prompt).
    Rust(native/src/mailbox.rs user_request)도 같은 판정: 바꾸면 양쪽을 같이 고침."""
    if kind != "handoff" or not refs or not is_dispatcher(conn, sender):
        return None
    me = store.resolve_session(conn, sender)
    for ref in refs:
        pid = ref.removeprefix("#")
        row = conn.execute("SELECT session_id, text FROM terminal_prompt WHERE id = ?", (pid,)).fetchone()
        if row and store.resolve_session(conn, row[0]) == me:
            return pid, row[1]
    return None


def user_mark(conn: sqlite3.Connection, m: Message) -> tuple[str, str] | None:
    """user_request 또는 verified_terminal_request 면 (머리줄 끝에 붙일 표시, 원문 줄). 원문 줄은 본문(4칸 들여쓰기)과
    구분되게 2칸 들여쓰기 + JSON 문자열 한 줄이라 본문으로 흉내 낼 수 없음."""
    if req := user_request(conn, m):
        mark, text = shared.text("mailbox.user_request", channel=req[0], id=req[1]), req[2]
    elif req := verified_terminal_request(conn, m.kind, m.sender, m.refs):
        mark, text = shared.text("mailbox.user_prompt", id=req[0]), req[1]
    else:
        return None
    cut = "…" if len(text) > USER_TEXT_MAX else ""  # 따옴표 밖이라 사용자가 쓴 … 와 구분됨
    quoted = _quote_line(text[:USER_TEXT_MAX])
    return " · " + mark, shared.text("mailbox.user_text", text=quoted + cut)


def display_line(value: str) -> str:
    return " ".join(value.splitlines())


def _quote_line(value: str) -> str:
    quoted = json.dumps(value, ensure_ascii=False)
    for char in "\x85\u2028\u2029":
        quoted = quoted.replace(char, f"\\u{ord(char):04x}")
    return quoted


def display_sender(sender: str) -> str:
    return sender if re.fullmatch(r"[A-Za-z0-9_:.@+-]+", sender) else _quote_line(sender)


def metadata_lines(ticket_key: str | None, subject: str | None, tags=()) -> list[str]:
    """tags: handoff 의 작업 태그 (손으로 준 --tag + 자동 태그). 받는 쪽이 어떤 묶음의 일인지 보게 함"""
    return [f"    {label}: {display_line(value)}"
            for label, value in (("ticket", ticket_key), ("subject", subject), ("tags", tag_mod.label(tags))) if value]


SCOPE_OUTSIDE_ROOT = ("scope 는 작업 폴더 밖 기동(일회 승인 카드)과 함께 쓸 수 없음 — 카드를 만들지 않음. "
                      "작업 폴더 안에서 띄우거나 scope 없이 보낼 것")
SCOPES = ("push", "pr")  # 작업 브랜치 push · PR 생성. merge·release·기본 브랜치 push 는 일부러 없음


def parse_scope(value) -> tuple[str, ...]:
    """'pr,push' 나 목록 → 정한 순서의 튜플. 모르는 값이면 ValueError."""
    items = value.split(",") if isinstance(value, str) else list(value or ())
    names = {str(x).strip().lower() for x in items if str(x).strip()}
    if bad := names - set(SCOPES):
        raise ValueError(t("scope 는 {ok} 만: {bad}", ok=",".join(SCOPES), bad=",".join(sorted(bad))))
    return tuple(x for x in SCOPES if x in names)


def _open_original(conn, kind, sender, refs, now: float) -> bool:
    """ref 가 아직 살아 있는 사용자 원문인지: 채널 요청은 끝나지 않고 만료 전 (ingress.handoff_new 의 모델 선택 확인과
    같은 기준), dispatcher 터미널 입력은 메시지 유효 기간(DEFAULT_TTL) 안."""
    if request := verified_channel_request(conn, kind, sender, refs):
        if conn.execute("SELECT 1 FROM message WHERE id = ? AND state NOT IN ('completed', 'failed', 'declined') "
                        "AND expires_at > ?", (request[1], now)).fetchone():
            return True
    if prompt := verified_terminal_request(conn, kind, sender, refs):
        row = conn.execute("SELECT at FROM terminal_prompt WHERE id = ?", (prompt[0],)).fetchone()
        return bool(row and row[0] > now - DEFAULT_TTL)
    return False


def check_scope(conn, kind, sender, refs, scope, sender_verified, now: float) -> tuple[str, ...]:
    """send --scope 검증: handoff·확인된 dispatcher·살아 있는 사용자 원문 ref(채널 요청 또는 dispatcher 터미널 입력)."""
    scope = parse_scope(scope)
    if not scope:
        return ()
    if kind != "handoff":
        raise ValueError(t("scope 는 handoff 에만"))
    if sender_verified is not True or not is_dispatcher(conn, sender):
        raise ValueError(t("scope 는 확인된 dispatcher 만 붙일 수 있음"))
    if not _open_original(conn, kind, sender, refs, now):
        raise ValueError(t("scope 는 사용자 원문 ref(--ref '#<채널·터미널 원문 id>')가 있을 때만"))
    return scope


def scope_line(conn: sqlite3.Connection, m: Message) -> str | None:
    """확인된 dispatcher 배정에 기록된 승인 범위 줄. Rust(native/src/mailbox.rs scope_line)도 같은 줄."""
    if m.kind != "handoff" or assignment_mark(conn, m.kind, m.sender, m.id) is None:
        return None
    row = conn.execute("SELECT scope FROM handoff_scope WHERE message_id = ?", (m.id,)).fetchone()
    if not row:
        return None
    labels = {"push": shared.text("mailbox.scope_push"), "pr": shared.text("mailbox.scope_pr")}
    names = [labels[x] for x in row[0].split(",") if x in labels]
    return shared.text("mailbox.scope_line", scope=" · ".join(names)) if names else None


def assignment_line(conn: sqlite3.Connection, m: Message) -> str | None:
    """M1b delivery metadata: a task handoff names its task and epoch ('    task #<id> · epoch <n>')."""
    if m.kind != "handoff":
        return None
    from stoner import assignment
    return assignment.delivery_line(conn, m.id)


# 아직 끝나지 않은 handoff (수락 전이거나 수락만 한 상태). 'working' 은 이미 착수한 것이라 안내하지 않음
HANDOFF_OPEN_STATES = ("submitted", "accepted")


def open_handoff(m: Message) -> bool:
    return m.kind == "handoff" and m.state in HANDOFF_OPEN_STATES


def startable(conn: sqlite3.Connection | None, m: Message) -> bool:
    """수락하면 이번 턴에 바로 시작할 handoff: 출처를 확인한 사용자 채널 직접 요청 또는 확인된 dispatcher 의
    배정(assignment_mark). 일반 에이전트의 handoff 는 참고 정보라 아님. 문구에만 쓰고 권한은 주지 않음.
    Rust(native mailbox.rs startable)도 같은 판정."""
    if conn is None or not open_handoff(m):
        return False
    if m.sender.startswith(EXTERNAL_PREFIX):
        return direct_user_request(conn, m.sender, m.id)
    return assignment_mark(conn, m.kind, m.sender, m.id) is not None


def handoff_lines(conn: sqlite3.Connection | None, messages) -> list[str]:
    """#244: 받은 메시지를 읽는 화면(hook 주입·stoner inbox·MCP inbox) 끝에 붙일 안내. 열린 handoff 가 있으면 ack 안내,
    그중 착수할 수 있는 것(startable)이 있으면 그 ID 를 밝힌 '수락했으면 이번 턴에 바로 시작' 안내.
    Rust(native mailbox.rs handoff_lines)도 같은 모양."""
    messages = [m for m in messages if open_handoff(m)]
    if not messages:
        return []
    ids = [m.id for m in messages if startable(conn, m)]
    lines = [shared.text("mailbox.handoff_ack")]
    if ids:
        lines.append(shared.text("mailbox.handoff_start", ids=", ".join(f"#{i}" for i in ids)))
    return lines


def body_with_choices(conn, message_id, body):
    from stoner import reply_choices
    choices = reply_choices.for_message(conn, message_id)
    return reply_choices.append_to(body, choices) if choices else body


def render(messages: list[Message], conn: sqlite3.Connection | None = None) -> str:
    """에이전트 컨텍스트에 넣을 텍스트. 지시가 아니라 출처가 붙은 참고 정보임을 명시.
    conn 이 있으면 확인된 dispatcher 의 배정 표시(assignment_mark)와 dispatcher 가 넘긴 사용자 채널 요청 표시·원문 줄(user_mark)을 붙임.
    Rust(native/src/mailbox.rs)도 같은 모양으로 만듦: 바꾸면 양쪽을 같이 고치고 tests/test_native_compare.py 로 확인."""
    lines = [
        shared.text("mailbox.header", n=len(messages)),
    ]
    for m in messages:
        head = f"- #{m.id} [{m.kind}{'/' + m.state if m.kind == 'handoff' else ''}] from {display_sender(m.sender)}"
        suffix, original = head_marks(conn, m) if conn is not None else ("", None)
        lines.append(head + suffix)
        if original:
            lines.append(original)
        lines.extend(metadata_lines(m.ticket_key, m.subject, m.tags))
        body = body_with_choices(conn, m.id, m.body) if conn is not None and m.kind == "reply" else m.body
        lines.extend(f"    {line}" for line in body.splitlines())
        if m.refs:
            lines.append(f"    refs: {display_line(', '.join(m.refs))}")
        if conn is not None and (task_line := assignment_line(conn, m)):  # 메시지 묶음 끝 (원문 줄·본문 순서 유지)
            lines.append(task_line)
        if conn is not None and (line := scope_line(conn, m)):
            lines.append(line)
    if conn is not None:
        from stoner import autonomy
        for sid in dict.fromkeys(m.to_value for m in messages if m.kind == "handoff" and m.to_type == "session"):
            if policy := autonomy.context(conn, sid):
                lines.append(policy)
    lines.extend(handoff_lines(conn, messages))
    lines.append(shared.text("mailbox.footer"))
    return "\n".join(lines)
