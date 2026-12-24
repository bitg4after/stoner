"""relay 를 믿지 않고 보낸 사람과 본문을 확인 (규격: docs/spec/relay-v1.md#서명과-키-확인).

보낼 때 내 키로 서명하고, 받을 때 상대의 고정한 키로 서명을 확인함. 상대 키는 relay 에서 처음 받아 고정하고(pinned),
사람이 직접 전달받은 지문과 맞춰 보면(stoner peer verify) 확인됨(verified). 고정한 키가 있는데 서명이 없거나 다른 키면 받지 않음 —
relay 가 서명을 떼거나 키를 바꿔도 '키 없음' 으로 낮춰 받지 않게.
암호 연산은 cryptography(선택 설치)가 함. 없으면 서명 없이 보내고, 받은 글은 '키 없음' 으로 보임."""
import base64
import hashlib
import json
import re
import secrets
import uuid

from stoner import channels, i18n, store
from stoner.channels import ChannelError, Inbound, keychain

KEYCHAIN = "stoner.relay.sign"        # '<서명 seed hex>.<암호화 비밀키 hex>'
PUBLISHED = "relay_key"               # {"url", "user", "fingerprint"} relay 에 올린 내 키. conflict 면 다른 PC 의 키가 먼저 있음
APPROVAL = "relay_approval"           # local 이면 승인을 이 PC 의 주 채널에서만 (relay 의 승인 표시·버튼은 안 믿음)
ACTIVE = ("pinned", "verified")
SIGN_DOMAIN = b"stoner-relay/1 message\n"
PRINT_DOMAIN = b"stoner-relay/1 fingerprint\n"
MESSAGE_TTL = 3 * 86400
CLOCK_SKEW = 900                      # 이만큼 넘게 미래에 쓴 글은 거부
TEXT_MAX = 4000
RETRY_SEC = 600                       # 키 올리기 실패 뒤 다시 할 때까지
NOTICE_SEC = 600                      # 같은 상대·같은 이유의 거부 알림 간격
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
ID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
KINDS = ("question", "task", "reply")

_EN = {
    "키 확인": "key verified",
    "⚠ 키 확인 안 됨": "⚠ key not verified",
    "⚠ 키 없음 — 이름은 relay 가 알려 준 것": "⚠ no key — the name is what the relay says",
    "본인 표기": "self-declared",
    "에이전트": "agent",
    "서명이 없음 (이 상대는 서명해서 보내던 사람)": "no signature (this sender used to sign)",
    "키가 바뀜 — 상대에게 직접 새 지문을 받아 stoner peer verify 로 대조하면 다시 받음":
        "the key changed — get the new fingerprint from them directly and run stoner peer verify to receive again",
    "막아 둔 키 — 새 지문을 stoner peer verify 로 대조하면 다시 받음":
        "blocked key — run stoner peer verify with the new fingerprint to receive again",
    "서명이 틀림": "bad signature",
    "서명한 내용이 배달된 값과 다름": "the signed content does not match what was delivered",
    "만료됐거나 날짜가 틀림": "expired or wrong date",
    "이미 받은 글이 다시 옴": "an already received message came again",
    "형식이 틀림": "malformed",
    "서명을 확인할 수 없음 (cryptography 미설치)": "cannot check the signature (cryptography is not installed)",
    "🚫 {who} 이름으로 온 메시지를 받지 않음: {why}": "🚫 Refused a message sent as {who}: {why}",
    "📨 {who} 의 요청 — 승인 전에는 어느 에이전트 세션에도 전달하지 않음":
        "📨 Request from {who} — not passed to any agent session until you approve",
    "받는 에이전트": "to agent", "종류": "kind",
    "question": "question", "task": "task", "reply": "reply",
    "(위 글이 받은 메시지 전체)": "(the message above is the full text)",
    "[에이전트 메시지 — 보낸 쪽 {who}{to} · 종류 {kind}]": "[agent message — from {who}{to} · kind {kind}]",
    " · 받는 에이전트 {name}": " · to agent {name}",
    "이 PC 의 키가 relay 에 올라간 내 키와 다름 (다른 PC 에서 먼저 올림) → 이 PC 의 키로 바꾸려면 stoner peer fingerprint --replace":
        "this PC's key differs from the one on the relay (another PC uploaded first) → to use this PC's key: stoner peer fingerprint --replace",
    "서명 키를 못 읽음 (키체인 {item} 또는 cryptography 없음) — 서명 없이 보내면 상대가 받지 않으므로 보내지 않음":
        "cannot read the signing key (keychain {item} or cryptography missing) — not sent, because the recipient would refuse it unsigned",
    "relay 가 에이전트 주소를 모르는 옛 버전 — relay 업데이트 필요": "the relay is too old for agent addresses — update the relay",
    "relay 내 키 올림: {fp}": "relay: uploaded my key {fp}",
}
t = i18n.translator(_EN)


class _OldRelay(Exception):
    """이 기능이 없는 relay (404 not_found)."""


class Refused(Exception):
    """받은 글을 거부하는 이유 (화면에 그대로 보임)."""


def available() -> bool:
    try:
        import cryptography  # noqa: F401
    except ImportError:
        return False
    return True


def address(user: str, agent: str | None = None) -> str:
    return f"{user}/{agent}" if agent else user


def split_address(to: str) -> tuple[str, str | None]:
    """'<사람>/<에이전트>' → (사람, 에이전트). 에이전트가 없으면 None."""
    who, slash, agent = to.partition("/")
    return who.strip(), agent.strip() if slash else None


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(value, size: int | None = None) -> bytes:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("base64url")
    raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if size is not None and len(raw) != size:
        raise ValueError(f"{size} bytes")
    return raw


def fingerprint(addr: str, sign_pub: bytes, seal_pub: bytes) -> str:
    """주소 + 두 공개키의 해시 (128비트, 26자). 주소를 넣어 남의 키를 자기 것이라고 올려도 지문이 달라지게."""
    digest = hashlib.sha256(PRINT_DOMAIN + addr.encode() + b"\n" + sign_pub + seal_pub).digest()[:16]
    return base64.b32encode(digest).decode().rstrip("=").lower()


# ---------- 내 키 ----------

def my_keys(create: bool = False) -> tuple[bytes, bytes] | None:
    """(서명 seed, 암호화 비밀키). 키체인에 없으면 None, create 면 새로 만들어 넣음."""
    raw = keychain.get(KEYCHAIN)
    if raw:
        try:
            sign, seal = (bytes.fromhex(x) for x in raw.split("."))
            return (sign, seal) if len(sign) == len(seal) == 32 else None
        except ValueError:
            return None
    if not create:
        return None
    sign, seal = secrets.token_bytes(32), secrets.token_bytes(32)
    return (sign, seal) if keychain.put(KEYCHAIN, "relay", f"{sign.hex()}.{seal.hex()}") else None


def public(keys: tuple[bytes, bytes]) -> tuple[bytes, bytes]:
    from stoner.agentnet import seal
    return seal.sig_public(keys[0]), seal.enc_public(keys[1])


def published(conn) -> dict:
    try:
        return json.loads(store.get_setting(conn, PUBLISHED, "") or "{}")
    except ValueError:
        return {}


_retry_at: dict[str, float] = {}


def publish(conn, ch, now: float, log=lambda *_: None, replace: bool = False) -> str | None:
    """내 공개키를 relay 에 한 번 올림 → 내 지문. 다른 PC 의 키가 이미 있으면 덮어쓰지 않고 conflict 로 남김 (replace 면 바꿈)."""
    base = ch.base
    have = published(conn)
    if have.get("url") == base and not replace:
        return None if have.get("conflict") else have.get("fingerprint")
    if not available() or (now < _retry_at.get(base, 0) and not replace):
        return None
    _retry_at[base] = now + RETRY_SEC
    from stoner import ingress
    user = ch.me().get("user_id")
    if user not in ingress.allowed_users(conn, ch.name):  # relay 가 엉뚱한 계정을 내 것이라고 알려 줌
        return None
    try:
        current = _fetch(ch, user, None)
    except _OldRelay:
        return None  # 이 기능이 없는 옛 relay
    if not (keys := my_keys(create=True)):
        return None
    sign, seal = public(keys)
    mine = fingerprint(user, sign, seal)
    row = {"url": base, "user": user, "fingerprint": mine}
    if current and current[0] != mine and not replace:
        row["conflict"] = current[0]
        log(t("이 PC 의 키가 relay 에 올라간 내 키와 다름 (다른 PC 에서 먼저 올림) → 이 PC 의 키로 바꾸려면 stoner peer fingerprint --replace"))
    elif not current or current[0] != mine:
        ch.put_key(_b64(sign), _b64(seal))
        log(t("relay 내 키 올림: {fp}", fp=mine))
    with conn:
        store.set_setting(conn, PUBLISHED, json.dumps(row))
    return None if row.get("conflict") else mine


def _fetch(ch, user: str, agent: str | None) -> tuple[str, str, str] | None:
    """relay 가 주는 상대 공개키 → (지문, sign, seal). 없으면 None. 이 기능이 없는 relay 면 _OldRelay."""
    try:
        r = ch.get_key(user, agent)
    except ChannelError as e:
        if getattr(e, "code", None) == "key_unknown":
            return None
        if getattr(e, "code", None) == "not_found":
            raise _OldRelay from None
        raise
    try:
        return fingerprint(address(user, agent), _unb64(r.get("sign"), 32), _unb64(r.get("seal"), 32)), r["sign"], r["seal"]
    except ValueError:
        raise ChannelError(f"relay /v1/keys: {address(user, agent)}") from None


# ---------- 상대 키 ----------

def rows(conn, addr: str | None = None) -> list[tuple]:
    where, params = ("WHERE address = ? ", (addr,)) if addr else ("", ())
    return conn.execute(f"SELECT address, fingerprint, sign_pub, seal_pub, state, first_seen FROM relay_peer_key {where}"
                        "ORDER BY address, first_seen", params).fetchall()


def _set(conn, addr: str, fp: str, state: str, now: float) -> None:
    conn.execute("UPDATE relay_peer_key SET state = ?, changed_at = ? WHERE address = ? AND fingerprint = ?", (state, now, addr, fp))


def _add(conn, addr: str, key: tuple[str, str, str], state: str, now: float) -> None:
    conn.execute("INSERT INTO relay_peer_key (address, fingerprint, sign_pub, seal_pub, state, first_seen, changed_at) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?)", (addr, *key, state, now, now))


def verify(conn, ch, addr: str, given: str, now: float) -> str:
    """사람이 직접 받은 지문과 대조 → 'verified' | 'mismatch' | 'revoked' | 'no_key'.
    고정한 키와 맞으면 확인됨. 다르면 relay 의 지금 키와 맞춰 봄(키를 바꾼 경우). 그것도 아니면 확인 안 된 고정 키는 더 안 씀."""
    given = re.sub(r"[^a-z2-7]", "", given.lower())
    known = {r[1]: r[4] for r in rows(conn, addr)}
    if known.get(given) == "revoked":
        return "revoked"
    key = None
    if given not in known:
        try:
            key = _fetch(ch, *split_address(addr))
        except _OldRelay:
            pass
        if not key and not known:
            return "no_key"
    with conn:
        if given in known or (key and key[0] == given):
            for fp, state in known.items():
                if fp != given and state != "revoked":
                    _set(conn, addr, fp, "replaced", now)
            if given in known:
                _set(conn, addr, given, "verified", now)
            else:
                _add(conn, addr, key, "verified", now)
            return "verified"
        for fp, state in known.items():
            if state == "pinned":
                _set(conn, addr, fp, "blocked", now)
        if not known:
            _add(conn, addr, key, "blocked", now)
    return "mismatch"


def untrust(conn, addr: str, now: float) -> int:
    """이 상대의 지금까지 키를 모두 폐기 (다시 안 받음). 새 지문을 대조하면 새 키로만 풀림."""
    with conn:
        return conn.execute("UPDATE relay_peer_key SET state = 'revoked', changed_at = ? WHERE address = ? AND state != 'revoked'",
                            (now, addr)).rowcount


# ---------- 받기 ----------

def prepare(conn, ch, items: list[Inbound], now: float) -> None:
    """다른 사람의 글마다 서명을 확인하고 결과를 m.relay 에 적음 (check: 표시, refused: 거부 이유). 서명한 글은 본문도 안쪽 것으로 바꿈.
    키가 처음이면 relay 에서 받아 고정함. relay 호출이 있으므로 DB 트랜잭션 밖(ingest 앞)에서 부름."""
    from stoner import ingress
    if not hasattr(ch, "get_key"):
        return
    for m in items:
        if not m.peer or m.callback_id:
            continue
        info = m.relay = dict(m.relay) if isinstance(m.relay, dict) else {}
        info.pop("check", None), info.pop("refused", None)
        try:
            _shape(info)
            info["check"] = _check(conn, ch, m, info, ingress.allowed_users(conn, ch.name), now)
        except Refused as e:
            info["refused"] = str(e)


def _shape(info: dict) -> None:
    """relay 가 준 값은 화면·전달 글에 들어가므로 정해진 모양만."""
    if not info:
        return
    ok = (isinstance(info.get("id"), str) and ID_RE.fullmatch(info["id"]) and info.get("kind") in KINDS
          and all(info.get(k) is None or (isinstance(info[k], str) and NAME_RE.fullmatch(info[k])) for k in ("from_agent", "to_agent"))
          and (info.get("reply_to") is None or (isinstance(info["reply_to"], str) and ID_RE.fullmatch(info["reply_to"]))))
    if not ok:
        raise Refused(t("형식이 틀림"))


def _check(conn, ch, m: Inbound, info: dict, me: set[str], now: float) -> str:
    """→ 'verified' | 'pinned' | 'none'(키 없음). 받으면 안 되면 Refused."""
    addr = sender_address(m, info)
    known = rows(conn, addr)
    if not known and available():
        try:
            key = _fetch(ch, *split_address(addr))
        except _OldRelay:
            key = None
        if key:
            with conn:
                _add(conn, addr, key, "pinned", now)
            known = rows(conn, addr)
    if not known:
        return "none"
    active = next((r for r in known if r[4] in ACTIVE), None)
    if not active:
        raise Refused(t("막아 둔 키 — 새 지문을 stoner peer verify 로 대조하면 다시 받음"))
    if not info.get("payload"):
        raise Refused(t("서명이 없음 (이 상대는 서명해서 보내던 사람)"))
    if info.get("key") != active[1]:
        raise Refused(t("키가 바뀜 — 상대에게 직접 새 지문을 받아 stoner peer verify 로 대조하면 다시 받음"))
    if not available():
        raise Refused(t("서명을 확인할 수 없음 (cryptography 미설치)"))
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        raw = _unb64(info["payload"])
        Ed25519PublicKey.from_public_bytes(_unb64(active[2], 32)).verify(_unb64(info.get("sig"), 64), SIGN_DOMAIN + raw)
        inner = json.loads(raw)
    except (InvalidSignature, ValueError):
        raise Refused(t("서명이 틀림")) from None
    if not isinstance(inner, dict) or inner.get("from") != m.author_id or inner.get("to") not in me or any(
            (inner.get(k) or None) != (info.get(k) or None) for k in ("id", "from_agent", "to_agent", "kind", "reply_to")):
        raise Refused(t("서명한 내용이 배달된 값과 다름"))
    created, expires, text = inner.get("created_at"), inner.get("expires_at"), inner.get("text")
    if not (type(created) is type(expires) is int and created <= now + CLOCK_SKEW and now < expires <= created + MESSAGE_TTL):
        raise Refused(t("만료됐거나 날짜가 틀림"))
    if not isinstance(text, str) or not text.strip() or len(text) > TEXT_MAX:
        raise Refused(t("형식이 틀림"))
    m.text = text
    info.update(auto=inner.get("auto") is True, context_id=inner.get("context_id"), seen=(active[1], inner["id"], expires))
    return active[4]


def record(conn, m: Inbound, now: float) -> str | None:
    """받은 글의 확인 결과를 남김 → 거부 이유 또는 None. ingest 의 트랜잭션 안 (중복 기록이 받은 기록과 함께 커밋되게)."""
    info = m.relay or {}
    refused = info.get("refused")
    if not refused and info.get("seen"):
        conn.execute("DELETE FROM relay_seen WHERE expires_at < ?", (now,))
        if not conn.execute("INSERT OR IGNORE INTO relay_seen (fingerprint, message_id, expires_at) VALUES (?, ?, ?)",
                            info["seen"]).rowcount:
            refused = t("이미 받은 글이 다시 옴")
    conn.execute("INSERT OR IGNORE INTO relay_message (direction, ref, relay_id, address, sender, to_agent, kind, refused, created_at) "
                 "VALUES ('in', ?, ?, ?, ?, ?, ?, ?, ?)",
                 (m.external_id, info.get("id"), sender_address(m, info), label(m, info), info.get("to_agent"), info.get("kind"), refused, now))
    return refused


def sender_address(m: Inbound, info: dict) -> str:
    """토큰으로 확인한 에이전트만 주소에 넣음. 사람이 적은 에이전트 이름은 등록된 주소가 아닐 수 있음."""
    return address(m.author_id, info.get("from_agent") if info.get("from_trust") == "agent" else None)


def label(m: Inbound, info: dict) -> str:
    """승인 화면·전달 글에 보일 보낸 쪽. 이름은 본인이 바꿀 수 있으므로 Slack ID 와 확인 수준을 같이."""
    agent, who = info.get("from_agent"), sender_address(m, info)
    if agent and info.get("from_trust") != "agent":
        who += f", {t('에이전트')} '{agent}' ({t('본인 표기')})"
    check = {"verified": "키 확인", "pinned": "⚠ 키 확인 안 됨"}.get(info.get("check"), "⚠ 키 없음 — 이름은 relay 가 알려 준 것")
    return who if info.get("refused") else f"{who} ({t(check)})"


def context(conn, ext: str) -> str:
    """dispatcher 에 넘기는 글 앞에 붙일 한 줄 (에이전트 메시지일 때만)."""
    row = conn.execute("SELECT sender, to_agent, kind FROM relay_message WHERE direction = 'in' AND ref = ? AND relay_id IS NOT NULL",
                       (ext,)).fetchone()
    if not row:
        return ""
    return t("[에이전트 메시지 — 보낸 쪽 {who}{to} · 종류 {kind}]", who=row[0], kind=t(row[2]),
             to=t(" · 받는 에이전트 {name}", name=row[1]) if row[1] else "") + "\n"


def local_approval(conn) -> bool:
    return store.get_setting(conn, APPROVAL, "relay") == "local"


# ---------- 알림·상태 (listen 의 관리 반복문) ----------

def flush(conn, ch, lane, now: float, log) -> None:
    """내 키 올리기, 내 PC 에서 승인할 글과 거부한 글 알림(주 채널 ch), 처리 상태를 relay(lane)에 알리기."""
    relay = lane or ch
    if not hasattr(relay, "get_key"):
        return
    for step in (lambda: publish(conn, relay, now, log), lambda: _notify(conn, ch, now), lambda: _report(conn, relay, now)):
        try:
            step()
        except ChannelError as e:
            log(f"relay: {e}")


def _notify(conn, ch, now: float) -> None:
    from stoner import ingress, peer
    waiting = conn.execute(
        "SELECT r.ref, r.sender, r.to_agent, r.kind, r.refused, i.text, i.author_name FROM relay_message r "
        "JOIN inbound i ON i.external_id = r.ref AND i.peer = 1 WHERE r.direction = 'in' AND r.notified_at IS NULL "
        "AND (r.refused IS NOT NULL OR (i.status = ? AND i.channel = ?)) ORDER BY r.created_at", (peer.HELD, ingress.LANE)).fetchall()
    if not waiting:
        return
    thread, buttons = ingress.default_thread(conn, ch.name), getattr(ch, "send_buttons", None)
    if not thread or not buttons:
        return
    for ref, sender, to_agent, kind, refused, text, name in waiting:
        if refused:
            told = conn.execute("SELECT 1 FROM relay_message WHERE direction = 'in' AND sender = ? AND refused = ? AND notified_at > ?",
                                (sender, refused, now - NOTICE_SEC)).fetchone()
            if not told:
                ch.reply(thread, t("🚫 {who} 이름으로 온 메시지를 받지 않음: {why}", who=sender, why=refused), None)
        else:
            head = t("📨 {who} 의 요청 — 승인 전에는 어느 에이전트 세션에도 전달하지 않음", who=f"{name or ''} · {sender}".strip(" ·"))
            extra = [f"{t('받는 에이전트')}: {to_agent}"] if to_agent else []
            extra += [f"{t('종류')}: {t(kind)}"] if kind else []
            body = channels.redact(text)  # 안 보고 승인하면 승인이 뜻이 없음 → 본문을 보임 (토큰 모양은 가림)
            post = "\n".join([head, *extra]) + "\n\n" + body
            if len(post) > ingress.CONFIRM_MAX:
                ch.reply(thread, body, None)
                post = "\n".join([head, *extra]) + "\n\n" + t("(위 글이 받은 메시지 전체)")
            buttons(thread, post, peer.hold_notice(name or sender, ref)[1])
        with conn:
            conn.execute("UPDATE relay_message SET notified_at = ? WHERE direction = 'in' AND ref = ?", (now, ref))


_STATES = {"submitted": "accepted", "accepted": "accepted", "working": "working", "completed": "completed", "failed": "failed",
           "declined": "declined"}


def _report(conn, relay, now: float) -> None:
    """받은 메시지가 여기서 어떻게 됐는지 relay 에 알림 (보낸 쪽이 GET /v1/messages/<id> 로 봄)."""
    for ref, relay_id, told, status, state in conn.execute(
            "SELECT r.ref, r.relay_id, r.state, i.status, m.state FROM relay_message r JOIN inbound i ON i.external_id = r.ref AND i.peer = 1 "
            "LEFT JOIN message m ON m.id = i.message_id WHERE r.direction = 'in' AND r.relay_id IS NOT NULL AND r.created_at > ? "
            "AND COALESCE(r.state, '') NOT IN ('completed', 'failed', 'declined')", (now - MESSAGE_TTL,)).fetchall():
        want = "declined" if status in ("rejected", "declined") else _STATES.get(state) if status == "routed" else None
        if not want or want == told:
            continue
        try:
            relay.set_message_state(relay_id, want)
        except ChannelError as e:
            if getattr(e, "status", None) not in (400, 403, 404, 409):  # 거두거나 만료된 것은 다시 해도 같음
                raise
        with conn:
            conn.execute("UPDATE relay_message SET state = ? WHERE direction = 'in' AND ref = ?", (want, ref))


# ---------- 보내기 ----------

def outgoing(conn, relay, msg_id: str, to_user: str, to_agent: str | None, auto: bool, now: float) -> dict | None:
    """/v1/messages 로 보낼 요청. 다시 보낼 때도 같은 것 (같은 id 라 relay 가 한 번만 받음).
    내 키도 에이전트 주소도 답할 메시지도 없으면 None → 지금까지처럼 /v1/send."""
    row = conn.execute("SELECT request FROM relay_message WHERE direction = 'out' AND ref = ?", (msg_id,)).fetchone()
    if row:
        return json.loads(row[0])
    mine = published(conn)
    signed = mine.get("url") == getattr(relay, "base", None) and bool(mine)
    kind, body, parent = conn.execute("SELECT kind, body, reply_to FROM message WHERE id = ?", (msg_id,)).fetchone()
    found = conn.execute("SELECT r.relay_id FROM relay_message r JOIN inbound i ON i.external_id = r.ref AND i.peer = 1 "
                         "WHERE r.direction = 'in' AND r.relay_id IS NOT NULL AND i.message_id = ? AND i.author_id = ?",
                         (parent, to_user)).fetchone() if parent else None
    if not (signed or to_agent or found):
        return None
    reply_to = found[0] if found else None
    inner = {"id": str(uuid.uuid4()), "to": to_user, "to_agent": to_agent, "reply_to": reply_to,
             "kind": "reply" if reply_to else "task" if kind == "handoff" else "question", "text": body, "context_id": None,
             "auto": auto}
    request = inner
    if signed:
        keys = my_keys() if available() else None
        if mine.get("conflict"):
            raise _final(t("이 PC 의 키가 relay 에 올라간 내 키와 다름 (다른 PC 에서 먼저 올림) → 이 PC 의 키로 바꾸려면 stoner peer fingerprint --replace"))
        if not keys or fingerprint(mine["user"], *public(keys)) != mine["fingerprint"]:
            raise _final(t("서명 키를 못 읽음 (키체인 {item} 또는 cryptography 없음) — 서명 없이 보내면 상대가 받지 않으므로 보내지 않음",
                           item=KEYCHAIN))
        inner |= {"from": mine["user"], "from_agent": None, "created_at": int(now), "expires_at": int(now) + MESSAGE_TTL}
        request = {k: inner[k] for k in ("id", "to", "to_agent", "reply_to")} | sign(keys, mine["fingerprint"], inner)
    with conn:
        conn.execute("INSERT INTO relay_message (direction, ref, relay_id, to_agent, kind, request, created_at) "
                     "VALUES ('out', ?, ?, ?, ?, ?, ?)",
                     (msg_id, inner["id"], to_agent, inner["kind"], json.dumps(request, ensure_ascii=False), now))
    return request


def sign(keys: tuple[bytes, bytes], fp: str, inner: dict) -> dict:
    """보낸 바이트 그대로 서명 (정렬 규칙이 없어 다른 언어·openssl 로도 같은 서명을 만듦)."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    raw = json.dumps(inner, ensure_ascii=False, separators=(",", ":")).encode()
    return {"payload": _b64(raw), "key": fp, "sig": _b64(Ed25519PrivateKey.from_private_bytes(keys[0]).sign(SIGN_DOMAIN + raw))}


def _final(message: str) -> ChannelError:
    """다시 해도 같은 실패 (flush_peer 가 바로 포기로 남김)."""
    e = ChannelError(message)
    e.status = 400
    return e


def send(conn, relay, msg_id: str, to: str, body: str, footer: str | None, auto: bool, now: float) -> str | None:
    """확인이 끝난 메시지를 relay 로 → relay 가 올린 글 ID (/v1/messages 는 None). to: 이름·'U…' 또는 'U…/에이전트'."""
    user, agent = split_address(to)
    request = outgoing(conn, relay, msg_id, user, agent, auto, now) if hasattr(relay, "send_message") else None
    if request:
        try:
            relay.send_message(request)
            return None
        except ChannelError as e:
            if getattr(e, "code", None) != "not_found":
                raise
        if agent:
            raise _final(t("relay 가 에이전트 주소를 모르는 옛 버전 — relay 업데이트 필요"))
    return relay.send_peer(to, body, footer)


def known_id(conn, ref: str) -> str | None:
    """stoner 메시지 번호 → relay 메시지 id (stoner peer status)."""
    row = conn.execute("SELECT r.relay_id FROM relay_message r LEFT JOIN inbound i ON i.external_id = r.ref AND i.peer = 1 "
                       "WHERE (r.direction = 'out' AND r.ref = ?) OR (r.direction = 'in' AND i.message_id = ?)", (ref, ref)).fetchone()
    return row[0] if row else None

