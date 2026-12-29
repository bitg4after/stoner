"""relay 를 믿지 않고 보낸 사람과 본문을 확인 (규격: docs/spec/relay-v1.md#서명과-키-확인).

보낼 때 내 키로 서명하고, 받을 때 상대의 고정한 키로 서명을 확인함. 상대 키는 relay 에서 처음 받아 고정하고(pinned),
사람이 직접 전달받은 지문과 맞춰 보면(stoner peer verify) 확인됨(verified). 고정한 키가 있는데 서명이 없거나 다른 키면 받지 않음 —
relay 가 서명을 떼거나 키를 바꿔도 '키 없음' 으로 낮춰 받지 않게.
암호 연산은 cryptography(선택 설치)가 함. 없으면 서명 없이 보내고, 받은 글은 '키 없음' 으로 보임."""
import base64
import json
import re
import time
import secrets
import uuid

from stoner import channels, i18n, store
from stoner.relay.wire import SIGN_DOMAIN, _b64, fingerprint, sign as sign
from stoner.channels import ChannelError, Inbound, keychain

KEYCHAIN = "stoner.relay.sign"        # '<서명 seed hex>.<암호화 비밀키 hex>'
PUBLISHED = "relay_key"               # {"url", "user", "fingerprint"} relay 에 올린 내 키. conflict 면 다른 PC 의 키가 먼저 있음
APPROVAL = "relay_approval"           # local 이면 승인을 이 PC 의 주 채널에서만 (relay 의 승인 표시·버튼은 안 믿음)
ACTIVE = ("pinned", "verified")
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
    "표시 이름 (relay 가 알려 준 것)": "display name (as the relay says)",
    "보낸 사람의 키를 더는 믿지 않음": "the sender's key is no longer trusted",
    "기한이 지남": "expired",
    "보낸 쪽이 거뒀거나 기한이 지났거나 다른 PC 에서 처리함": "withdrawn by the sender, expired, or handled on another PC",
    "다시 배달됨 → 새로 올라온 승인 글에서 처리": "delivered again → use the new approval post",
    "📥 이 PC 에서 승인할 요청 {n}건이 있음. 지금 대화 창구가 공유 relay 뿐이라 본문과 버튼을 올리지 않음 → 개인 앱이나 Telegram 을 연결하면 그쪽에 승인 글이 뜸":
        "📥 {n} request(s) to approve on this PC. Your only chat channel is the shared relay, so the text and buttons are not posted here "
        "→ connect your own app or Telegram to get the approval posts there",
    "🚫 전달하지 않음: {why}": "🚫 Not delivered: {why}",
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


class _BadKey(ChannelError):
    """relay 가 준 공개키를 읽을 수 없음. 다시 받아도 같음."""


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


def _unb64(value, size: int | None = None) -> bytes:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", value):
        raise ValueError("base64url")
    value = value.rstrip("=")
    raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if size is not None and len(raw) != size:
        raise ValueError(f"{size} bytes")
    return raw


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
        if getattr(e, "status", None) in (400, 403):
            raise _BadKey(str(e)) from None
        raise
    try:
        sign, seal = _unb64(r.get("sign"), 32), _unb64(r.get("seal"), 32)
    except ValueError:
        raise _BadKey(f"relay /v1/keys: {address(user, agent)}") from None
    return fingerprint(address(user, agent), sign, seal), _b64(sign), _b64(seal)


# ---------- 상대 키 ----------

def rows(conn, addr: str | None = None) -> list[tuple]:
    where, params = ("WHERE address = ? ", (addr,)) if addr else ("", ())
    return conn.execute(f"SELECT address, fingerprint, sign_pub, seal_pub, state, first_seen FROM relay_peer_key {where}"
                        "ORDER BY address, first_seen", params).fetchall()


def _set(conn, addr: str, fp: str, state: str, now: float) -> None:
    if state != "verified":
        conn.execute("DELETE FROM relay_question_grant WHERE address = ? AND fingerprint = ?", (addr, fp))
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
        conn.execute("DELETE FROM relay_question_grant WHERE address = ?", (addr,))
        return conn.execute("UPDATE relay_peer_key SET state = 'revoked', changed_at = ? WHERE address = ? AND state != 'revoked'",
                            (now, addr)).rowcount


def questions(conn, addr: str, allow: bool, now: float) -> bool:
    """수신 허용은 검증한 지문에 한정. 다른 키에 승계하지 않음."""
    with conn:
        if not allow:
            conn.execute("DELETE FROM relay_question_grant WHERE address = ?", (addr,))
            return True
        conn.execute("BEGIN IMMEDIATE")
        if not local_approval(conn):
            return False
        return conn.execute("INSERT OR REPLACE INTO relay_question_grant SELECT address, fingerprint, ? FROM relay_peer_key "
                            "WHERE address = ? AND state = 'verified'", (now, addr)).rowcount == 1


def _allowed_question(conn, ref: str) -> bool:
    return local_approval(conn) and conn.execute(
        "SELECT 1 FROM relay_message r JOIN relay_question_grant g ON g.address = r.address AND g.fingerprint = r.key_fp "
        "JOIN relay_peer_key k ON k.address = g.address AND k.fingerprint = g.fingerprint AND k.state = 'verified' "
        "JOIN inbound i ON i.external_id = r.ref AND i.channel = 'relay' AND i.status = 'held' AND i.peer = 1 "
        "WHERE r.direction = 'in' AND r.ref = ? AND r.route = 'local' AND r.kind = 'question' AND r.refused IS NULL "
        "AND r.relay_id IS NOT NULL AND r.round IS NOT NULL AND r.card IS NULL AND r.created_at > g.granted_at",
        (ref,)).fetchone() is not None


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
        for k in ("check", "refused", "seen", "sealed"):
            info.pop(k, None)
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
        except _BadKey:  # 이 글만 거부 — 다시 받아도 같으므로 받기 전체를 멈추지 않게
            raise Refused(t("형식이 틀림")) from None
        if key:
            with conn:
                _add(conn, addr, key, "pinned", now)
            known = rows(conn, addr)
    if not known:
        if info.get("payload"):
            try:
                inner = json.loads(_unb64(info["payload"]))
            except (ValueError, RecursionError):
                inner = None
            if isinstance(inner, dict) and "sealed" in inner:
                raise Refused(t("서명이 틀림"))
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
    except (InvalidSignature, ValueError, RecursionError):
        raise Refused(t("서명이 틀림")) from None
    if not isinstance(inner, dict) or inner.get("from") != m.author_id or inner.get("to") not in me or any(
            (inner.get(k) or None) != (info.get(k) or None) for k in ("id", "from_agent", "to_agent", "kind", "reply_to")):
        raise Refused(t("서명한 내용이 배달된 값과 다름"))
    created, expires, text = inner.get("created_at"), inner.get("expires_at"), inner.get("text")
    if not (type(created) is type(expires) is int and created <= now + CLOCK_SKEW and now < expires <= created + MESSAGE_TTL):
        raise Refused(t("만료됐거나 날짜가 틀림"))
    if "sealed" in inner:
        from stoner.agentnet import NetError, seal
        keys = my_keys()
        if text is not None or not keys or m.channel != "relay" or not local_approval(conn):
            raise Refused(t("형식이 틀림"))
        try:
            opened = seal.open_sealed(_unb64(inner["sealed"]), keys[1])
        except (NetError, ValueError, RecursionError):
            raise Refused(t("형식이 틀림")) from None
        if opened.get("id") != inner.get("id"):
            raise Refused(t("서명한 내용이 배달된 값과 다름"))
        text = opened.get("text")
        info["sealed"] = True
    if not isinstance(text, str) or not text.strip() or len(text) > TEXT_MAX or re.search("[\ud800-\udfff]", text):
        raise Refused(t("형식이 틀림"))
    m.text = text
    info.update(auto=inner.get("auto") is True, context_id=inner.get("context_id"), seen=(active[1], inner["id"], expires),
                expires_at=expires)
    return active[4]


def record(conn, m: Inbound, now: float) -> str | None:
    """받은 글의 확인 결과를 남김 → 거부 이유 또는 None. ingest 의 트랜잭션 안 (중복 기록이 받은 기록과 함께 커밋되게)."""
    info, local = m.relay or {}, is_local(conn, m)
    refused, copy = info.get("refused"), False
    if not refused and info.get("id"):
        # 다른 PC 에 다녀온 글(회차가 더 큼)은 다시 받음. 이 PC 에서 전달했거나 relay 가 거절로 확정한 적이 있으면 안 받음 (relay 가 회차를
        # 지어내도 한 번만). 여기서 거절만 누르고 확정되지 않은 것은 앞 회차에 대한 답 → 새 회차는 다시 물음
        before = conn.execute("SELECT i.status <> 'routed' AND COALESCE(r.state, '') <> 'declined', COALESCE(r.round, 0) FROM relay_message r JOIN inbound i ON i.external_id = r.ref "
                              "AND i.peer = 1 WHERE r.direction = 'in' AND r.relay_id = ? AND r.ref <> ?", (info["id"], m.external_id)).fetchall()
        again = bool(before) and local and all(undelivered and round_ < (_round(info) or 0) for undelivered, round_ in before)
        new = not before
        if info.get("seen"):
            conn.execute("DELETE FROM relay_seen WHERE expires_at < ?", (now,))
            new = conn.execute("INSERT OR IGNORE INTO relay_seen (fingerprint, message_id, expires_at) VALUES (?, ?, ?)",
                               info["seen"]).rowcount and new
        if not new and not again:
            refused, copy = t("이미 받은 글이 다시 옴"), bool(before)
    until = info.get("expires_at")
    until = min(until, now + MESSAGE_TTL) if type(until) in (int, float) else now + MESSAGE_TTL
    conn.execute("INSERT OR IGNORE INTO relay_message (direction, ref, relay_id, address, sender, to_agent, kind, refused, route, key_fp, "
                 "expires_at, round, state, created_at, sealed) VALUES ('in', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (m.external_id, info.get("id"), sender_address(m, info), label(m, info), info.get("to_agent"), info.get("kind"), refused,
                  "local" if local else "relay", info["seen"][0] if info.get("seen") else None, until,
                  _round(info), "gone" if copy else None, now, int(info.get("sealed") is True)))  # copy: 결과는 먼저 받은 쪽이 알림 → 이 회차를 거절로 알리지 않음
    return refused


def _round(info: dict) -> int | None:
    return info["round"] if type(info.get("round")) is int else None


def is_local(conn, m: Inbound) -> bool:
    """이 글을 주 채널에서 승인받을지. relay 가 이 PC 로 넘긴 것(local)은 그 뒤 설정을 바꿨어도 여기서만."""
    from stoner import ingress
    return (m.channel == ingress.LANE and local_approval(conn)) or (m.relay or {}).get("local") is True


def held(conn, ref: str) -> dict | None:
    """보류한 글의 기록 (이 기능이 생기기 전에 받은 것이면 None)."""
    row = conn.execute("SELECT route, relay_id, address, key_fp, expires_at, approved_at, card_thread, card FROM relay_message WHERE direction = 'in' AND ref = ?",
                       (ref,)).fetchone()
    return dict(zip(("route", "relay_id", "address", "key_fp", "expires_at", "approved_at", "card_thread", "card"), row)) if row else None


def stale(conn, ref: str, now: float) -> str | None:
    """받은 뒤에 사정이 바뀌어 더는 승인하면 안 되는 이유. 버튼을 누를 때와 전달하기 직전에 다시 봄."""
    h = held(conn, ref)
    if not h:
        return None
    if h["expires_at"] and now >= h["expires_at"]:
        return t("기한이 지남")
    keys = {r[1]: r[4] for r in rows(conn, h["address"])}
    if h["key_fp"] and keys.get(h["key_fp"]) not in ACTIVE:
        return t("보낸 사람의 키를 더는 믿지 않음")
    if not h["key_fp"] and keys:
        return t("서명이 없음 (이 상대는 서명해서 보내던 사람)")
    return None


def _redelivered(conn, ref: str) -> bool:
    """같은 글이 새 회차로 다시 와 있는지 → 이 승인 글과 여기서 누른 기록은 더 쓰지 않음."""
    return conn.execute("SELECT 1 FROM relay_message old JOIN relay_message new ON new.direction = 'in' AND new.relay_id = old.relay_id "
                        "AND new.rowid > old.rowid AND new.refused IS NULL WHERE old.direction = 'in' AND old.ref = ?", (ref,)).fetchone() is not None


def close(conn, ref: str, why: str) -> str:
    """보류한 글을 전달하지 않고 닫음 → 승인 글에 남길 문구."""
    conn.execute("UPDATE inbound SET status = 'rejected' WHERE external_id = ? AND peer = 1 AND status = 'held'", (ref,))
    conn.execute("UPDATE relay_message SET refused = ? WHERE direction = 'in' AND ref = ?", (why, ref))
    return t("🚫 전달하지 않음: {why}", why=why)


def answers(conn, sender: str, to: str, reply_to: str | None) -> bool:
    """이 세션이 자기가 받은 요청에 답하는 것인지 → [보내기] 확인 없이 보냄. 에이전트가 보낸 요청이면 그 에이전트 주소로,
    그 요청에 단 답장(--reply)일 때만 (같은 주인의 다른 에이전트나 요청과 무관한 글은 확인받음)."""
    from stoner import guard
    peers = guard.peers_of(conn, sender)
    if to == guard.RELAY or to not in peers or "question:" + to in peers or sealing(conn, reply_to):
        return False
    if reply_to and conn.execute("SELECT 1 FROM message_guard WHERE message_id = ? AND peer = ?",
                                 (reply_to, "question:" + to)).fetchone():
        return False
    return "/" not in to or conn.execute(
        "SELECT 1 FROM relay_message r JOIN inbound i ON i.external_id = r.ref AND i.peer = 1 "
        "WHERE r.direction = 'in' AND i.message_id = ? AND r.address = ?", (reply_to, to)).fetchone() is not None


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
    for step in (lambda: publish(conn, relay, now, log), lambda: _settle(conn, ch, relay, now, log), lambda: _notify(conn, ch, now),
                 lambda: _report(conn, relay, now)):
        try:
            step()
        except ChannelError as e:
            log(f"relay: {e}")


def _permanent(e: ChannelError) -> bool:
    """relay 가 이 메시지에 대해 거절함 (다시 해도 같음). not_found 는 기능이 없는 옛 relay."""
    return getattr(e, "status", None) in (400, 403, 404, 409) and getattr(e, "code", None) != "not_found"


def _settle(conn, ch, relay, now: float, log) -> None:
    """주 채널에서 승인할 글: 사용자가 [승인] 을 누른 것은 relay 에서 이 PC 의 승인으로 확정한 뒤 전달하고 (거뒀거나 만료됐거나 다른 PC 로
    옮겨 간 글, 두 번 전달을 막음), 키가 폐기되거나 기한이 지난 글은 닫음. relay 의 답만으로는 승인되지 않음 — 누른 기록이 있어야 함."""
    from stoner import ingress, peer
    for ref, relay_id, round_, approved_at, card_thread, card in conn.execute(
            "SELECT r.ref, r.relay_id, r.round, r.approved_at, r.card_thread, r.card FROM relay_message r JOIN inbound i ON i.external_id = r.ref "
            "AND i.peer = 1 WHERE r.direction = 'in' AND r.route = 'local' AND i.status = ? ORDER BY r.created_at", (peer.HELD,)).fetchall():
        gone = _redelivered(conn, ref)
        why = t("다시 배달됨 → 새로 올라온 승인 글에서 처리") if gone else stale(conn, ref, now)
        if not why and not approved_at and not _allowed_question(conn, ref):
            continue
        if not why and relay_id:
            if now < _retry_at.get(ref, 0):
                continue
            try:
                relay.set_message_state(relay_id, "accepted", round_)
            except ChannelError as e:
                if not _permanent(e):
                    _retry_at[ref] = now + 30
                    log(f"relay: {e}")
                    continue
                why, gone = t("보낸 쪽이 거뒀거나 기한이 지났거나 다른 PC 에서 처리함"), True
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            # relay 에 묻는 사이에 키를 폐기했거나 기한이 지났거나 다시 배달됐을 수 있음 → 쓰기 잠금을 잡은 뒤 지금 시각으로 다시 봄
            now = time.time()
            if not why and (gone := _redelivered(conn, ref)):
                why = t("다시 배달됨 → 새로 올라온 승인 글에서 처리")
            why = why or stale(conn, ref, now)
            if not why and not approved_at and not _allowed_question(conn, ref):
                # relay 응답을 기다리는 동안 허용을 거둔 경우 다시 개인 앱에서 승인받음.
                continue
            if why:
                text = close(conn, ref, why)
            else:
                text = peer.approve(conn, ref, now, ingress.ROLE)
            if gone or not why:  # gone: relay 쪽은 이미 정해짐 → 더 알리지 않음
                conn.execute("UPDATE relay_message SET state = ? WHERE direction = 'in' AND ref = ?", ("gone" if gone else "accepted", ref))
        if card and not _shared(ch) and (edit := getattr(ch, "edit_message", None)):
            try:
                edit(card_thread, card, text)
            except ChannelError as e:
                log(f"relay: {e}")


def _shared(ch) -> bool:
    """이 창구가 공유 relay 인지. 설정(slack_mode)은 이 창구를 연 뒤에 바뀌었을 수 있어서 보지 않음."""
    return hasattr(ch, "get_key")


def _notify(conn, ch, now: float) -> None:
    from stoner import ingress, peer
    thread, card = ingress.default_thread(conn, ch.name), None
    if not thread or not getattr(ch, "send_buttons", None):
        return
    # 승인 글을 올린 뒤 대화 창구를 바꿨으면(card_thread 가 다름) 지금 창구에 다시 올림 — 옛 창구의 버튼은 더 받지 않음
    waiting = conn.execute(
        "SELECT r.ref, r.sender, r.to_agent, r.kind, r.refused, i.text, i.author_name FROM relay_message r "
        "JOIN inbound i ON i.external_id = r.ref AND i.peer = 1 WHERE r.direction = 'in' "
        "AND ((r.notified_at IS NULL AND r.refused IS NOT NULL) OR (i.status = ? AND r.route = 'local' AND r.approved_at IS NULL "
        "AND COALESCE(r.card_thread, '') <> ?)) ORDER BY r.created_at", (peer.HELD, thread)).fetchall()
    if not waiting:
        return
    # 내 PC 에서 승인하는 글은 공유 relay 에 올리지 않음 (relay 가 본문을 보고 버튼 누름도 지어낼 수 있음) → 다른 창구가 생길 때까지 둠
    if _shared(ch):
        kept = [w[0] for w in waiting if not w[4]]
        waiting = [w for w in waiting if w[4]]
        if set(kept) - _shared_told:
            ch.reply(thread, t("📥 이 PC 에서 승인할 요청 {n}건이 있음. 지금 대화 창구가 공유 relay 뿐이라 본문과 버튼을 올리지 않음 → "
                               "개인 앱이나 Telegram 을 연결하면 그쪽에 승인 글이 뜸", n=len(kept)), None)
            _shared_told.update(kept)
    for ref, sender, to_agent, kind, refused, text, name in waiting:
        if refused:
            told = conn.execute("SELECT 1 FROM relay_message WHERE direction = 'in' AND sender = ? AND refused = ? AND notified_at > ?",
                                (sender, refused, now - NOTICE_SEC)).fetchone()
            if not told:
                ch.reply(thread, t("🚫 {who} 이름으로 온 메시지를 받지 않음: {why}", who=sender, why=refused), None)
        else:
            # 첫 줄은 확인한 주소와 확인 수준만. 이름은 relay 가 알려 준 값이라 따로 한 줄로
            head = [t("📨 {who} 의 요청 — 승인 전에는 어느 에이전트 세션에도 전달하지 않음", who=sender)]
            head += [f"{t('표시 이름 (relay 가 알려 준 것)')}: {peer.one_line(name)}"] if name else []
            head += [f"{t('받는 에이전트')}: {to_agent}"] if to_agent else []
            head += [f"{t('종류')}: {t(kind)}"] if kind else []
            # 안 보고 승인하면 승인이 뜻이 없음 → 본문을 보임 (토큰 모양은 가림)
            card = ingress.post_confirm(ch, thread, "\n".join(head), channels.redact(text), t("(위 글이 받은 메시지 전체)"),
                                        peer.hold_notice(sender, ref)[1])
        with conn:
            conn.execute("UPDATE relay_message SET notified_at = ?, card_thread = ?, card = ? WHERE direction = 'in' AND ref = ?",
                         (now, thread, None if refused else card, ref))


_shared_told: set[str] = set()  # 공유 앱에는 카드를 못 올린다고 알린 글


_STATES = {"submitted": "accepted", "accepted": "accepted", "working": "working", "completed": "completed", "failed": "failed",
           "declined": "declined"}


def _report(conn, relay, now: float) -> None:
    """받은 메시지가 여기서 어떻게 됐는지 relay 에 알림 (보낸 쪽이 GET /v1/messages/<id> 로 봄)."""
    for ref, relay_id, round_, told, status, state in conn.execute(
            "SELECT r.ref, r.relay_id, r.round, r.state, i.status, m.state FROM relay_message r JOIN inbound i ON i.external_id = r.ref AND i.peer = 1 "
            "LEFT JOIN message m ON m.id = i.message_id WHERE r.direction = 'in' AND r.relay_id IS NOT NULL AND r.created_at > ? "
            "AND COALESCE(r.state, '') NOT IN ('completed', 'failed', 'declined', 'canceled', 'gone')", (now - MESSAGE_TTL,)).fetchall():
        want = "declined" if status in ("rejected", "declined") else _STATES.get(state) if status == "routed" else None
        if not want or want == told or now < _retry_at.get(ref, 0):
            continue
        try:
            relay.set_message_state(relay_id, want, round_)
        except ChannelError as e:
            if not _permanent(e):
                raise
            # 거절됨 → 보고했다고 적지 않고 relay 의 지금 상태를 적음. 아직 안 끝난 상태면 나중에 다시
            # 다시 배달됐거나 다른 PC 로 옮겨 감 → 이 회차의 결과는 더 쓰이지 않음
            gone = e.status == 404 or getattr(e, "code", None) in ("wrong_round", "wrong_device")
            want = "gone" if gone else relay.message(relay_id).get("state")
            _retry_at[ref] = now + RETRY_SEC
        with conn:
            conn.execute("UPDATE relay_message SET state = ? WHERE direction = 'in' AND ref = ?", (want, ref))


# ---------- 보내기 ----------

def sealing(conn, reply_to=None) -> bool:
    """봉인해서 받은 글에 대한 답장은 발송 기본값과 관계없이 봉인."""
    if store.get_setting(conn, "relay_seal", "off") == "on":
        return True
    return bool(reply_to and conn.execute(
        "SELECT 1 FROM relay_message r JOIN inbound i ON i.external_id = r.ref AND i.peer = 1 "
        "WHERE r.direction = 'in' AND r.sealed = 1 AND i.message_id = ?", (reply_to,)).fetchone())


def outgoing(conn, relay, msg_id: str, to_user: str, to_agent: str | None, auto: bool, now: float) -> dict | None:
    """/v1/messages 로 보낼 요청. 다시 보낼 때도 같은 것 (같은 id 라 relay 가 한 번만 받음).
    내 키도 에이전트 주소도 답할 메시지도 없으면 None → 지금까지처럼 /v1/send."""
    row = conn.execute("SELECT request FROM relay_message WHERE direction = 'out' AND ref = ?", (msg_id,)).fetchone()
    old = json.loads(row[0]) if row else None
    kind, body, parent = conn.execute("SELECT kind, body, reply_to FROM message WHERE id = ?", (msg_id,)).fetchone()
    recipient = None
    if sealing(conn, parent) or (old and old.get("sealed")):
        recipient = next((r for r in rows(conn, address(to_user, to_agent)) if r[4] == "verified"), None)
        if not recipient or (old and old.get("sealed") != recipient[1]):
            raise _final("Sealed messages require a verified recipient key")
    if old:
        return old
    mine = published(conn)
    signed = mine.get("url") == getattr(relay, "base", None) and bool(mine)
    found = conn.execute("SELECT r.relay_id FROM relay_message r JOIN inbound i ON i.external_id = r.ref AND i.peer = 1 "
                         "WHERE r.direction = 'in' AND r.relay_id IS NOT NULL AND i.message_id = ? AND r.address = ?",
                         (parent, address(to_user, to_agent))).fetchone() if parent else None
    if recipient and not signed:
        raise _final("No signing key for sealed message")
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
        if recipient:
            from stoner.agentnet import seal
            try:
                inner["sealed"] = _b64(seal.seal({"id": inner["id"], "text": inner.pop("text")}, _unb64(recipient[3], 32)))
            except ValueError:
                raise _final("Invalid recipient key") from None
        request = {k: inner[k] for k in ("id", "to", "to_agent", "reply_to")} | sign(keys, mine["fingerprint"], inner)
        if recipient:
            request["sealed"] = recipient[1]
    with conn:
        conn.execute("INSERT INTO relay_message (direction, ref, relay_id, to_agent, kind, request, created_at) "
                     "VALUES ('out', ?, ?, ?, ?, ?, ?)",
                     (msg_id, inner["id"], to_agent, inner["kind"], json.dumps(request, ensure_ascii=False), now))
    return request


def _final(message: str) -> ChannelError:
    """다시 해도 같은 실패 (flush_peer 가 바로 포기로 남김)."""
    e = ChannelError(message)
    e.status = 400
    return e


def send(conn, relay, msg_id: str, to: str, body: str, footer: str | None, auto: bool, now: float) -> str | None:
    """확인이 끝난 메시지를 relay 로 → relay 가 올린 글 ID (/v1/messages 는 None). to: 이름·'U…' 또는 'U…/에이전트'."""
    user, agent = split_address(to)
    request = outgoing(conn, relay, msg_id, user, agent, auto, now) if hasattr(relay, "send_message") else None
    if not request and sealing(conn, conn.execute("SELECT reply_to FROM message WHERE id = ?", (msg_id,)).fetchone()[0]):
        raise _final("Sealed messages require a compatible relay")
    if request:
        try:
            relay.send_message(request)
            return None
        except ChannelError as e:
            if getattr(e, "code", None) != "not_found":
                raise
        if request.get("sealed"):
            raise _final("Sealed messages require a compatible relay")
        if agent:
            raise _final(t("relay 가 에이전트 주소를 모르는 옛 버전 — relay 업데이트 필요"))
    return relay.send_peer(to, body, footer)


def known_id(conn, ref: str) -> str | None:
    """stoner 메시지 번호 → relay 메시지 id (stoner peer status)."""
    row = conn.execute("SELECT r.relay_id FROM relay_message r LEFT JOIN inbound i ON i.external_id = r.ref AND i.peer = 1 "
                       "WHERE (r.direction = 'out' AND r.ref = ?) OR (r.direction = 'in' AND i.message_id = ?)", (ref, ref)).fetchone()
    return row[0] if row else None
