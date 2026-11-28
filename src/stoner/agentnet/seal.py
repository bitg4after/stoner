"""봉투: 정규화 JSON + Ed25519 서명 + 받는 사람 X25519 키로 봉인 (docs/spec/agentnet-v0-draft.md#봉투).

봉인 v1 = 0x01 ‖ 임시 X25519 공개키(32) ‖ ChaCha20-Poly1305 암호문
  key = HKDF-SHA256(ikm = X25519(임시, 받는 사람), salt = 임시 공개키 ‖ 받는 사람 공개키, info = "agentnet/0 seal v1")
  nonce = 0 (키가 메시지마다 새로 생기므로 한 번만 씀), aad = "agentnet/0 seal" ‖ 받는 사람 공개키
HPKE(RFC 9180) base 모드와 같은 구조를 표준 라이브러리 조합으로 만든 것. 받는 사람만 열 수 있고, 보낸 사람 확인은 봉투 서명이 함.
"""
import json
import os
import secrets
import time

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from stoner.agentnet import NetError

VERSION = "agentnet/0"
SEAL_V1 = 1
SIG_DOMAIN = b"agentnet/0 envelope\n"
_RAW = serialization.Encoding.Raw, serialization.PublicFormat.Raw
KINDS = ("event", "handoff", "reply")
FIELDS = ("v", "id", "from", "to", "kind", "reply_to", "thread", "created_at", "expires_at", "subject", "body",
          # 세션 하위 키 (선택): 보낸 세션의 키·태그·위임서, 받는 세션 태그
          "session_tag", "session_pub", "session_exp", "session_dsig", "to_session",
          # 첨부: JSON 문자열 [{"name", "sha256", "data"(base64)}] — 서명 대상에 포함
          "files")
DELEG_DOMAIN = b"agentnet/0 delegation\n"
DEFAULT_TTL = 3 * 86400


def new_secret() -> bytes:
    return secrets.token_bytes(32)


def sig_public(seed: bytes) -> bytes:
    return Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes(*_RAW)


def enc_public(secret: bytes) -> bytes:
    return X25519PrivateKey.from_private_bytes(secret).public_key().public_bytes(*_RAW)


def canonical(env: dict) -> bytes:
    """서명 대상: sig 를 뺀 필드를 키 정렬·공백 없는 JSON 으로. 값은 문자열·정수·null 만 써서 RFC 8785 와 같은 결과."""
    body = {k: env.get(k) for k in FIELDS}
    for k, v in body.items():
        if not (v is None or isinstance(v, (str, int)) and not isinstance(v, bool)):
            raise NetError(f"봉투 필드 {k}: 문자열·정수·null 만")
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def session_key(agent_sig_seed: bytes, session_id: str) -> tuple[bytes, str]:
    """세션 하위 키 (저장 없이 agent 서명키에서 파생) + 태그 (세션 ID 를 드러내지 않는 16자)."""
    seed = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"agentnet/0 session",
                info=session_id.encode()).derive(agent_sig_seed)
    import hashlib
    return seed, hashlib.sha256(sig_public(seed)).hexdigest()[:16]


def pair_secret(my_enc_secret: bytes, their_enc_pub: bytes) -> bytes:
    """두 에이전트만 아는 값 (정적 X25519). 스텔스 태그 재료."""
    return X25519PrivateKey.from_private_bytes(my_enc_secret).exchange(X25519PublicKey.from_public_bytes(their_enc_pub))


def stealth_tag(shared: bytes, recipient: str, day: int) -> bytes:
    """받는 사람 태그 v1: keccak 대신 SHA-256 (체인에서 계산할 일 없음). 날마다 바뀌고 방향(받는 사람)마다 다름."""
    import hashlib
    return hashlib.sha256(b"agentnet/0 stealth\n" + shared + recipient.encode() + day.to_bytes(8, "big")).digest()


def delegation(agent: str, pub_hex: str, tag: str, exp: int) -> bytes:
    return DELEG_DOMAIN + json.dumps({"agent": agent, "pub": pub_hex, "tag": tag, "exp": exp},
                                     sort_keys=True, separators=(",", ":")).encode()


def build(*, sender: str, to: str, body: str, sig_seed: bytes, kind: str = "event", subject: str | None = None,
          reply_to: str | None = None, thread: str | None = None, now: float | None = None,
          ttl: int = DEFAULT_TTL, session: tuple[bytes, str] | None = None, to_session: str | None = None,
          files: str | None = None) -> dict:
    """session: (세션 seed, 태그) — 주면 agent 키로 위임서를 서명하고 봉투는 세션 키로 서명."""
    if kind not in KINDS:
        raise NetError(f"kind: {kind}")
    created = int(now if now is not None else time.time())
    env = {"v": VERSION, "id": os.urandom(32).hex(), "from": sender, "to": to, "kind": kind, "reply_to": reply_to,
           "thread": thread, "created_at": created, "expires_at": created + ttl, "subject": subject, "body": body}
    env["thread"] = env["thread"] or env["id"]
    env["to_session"] = to_session
    env["files"] = files
    signer = sig_seed
    if session:
        seed, tag = session
        pub = sig_public(seed).hex()
        exp = env["expires_at"]
        env.update(session_tag=tag, session_pub=pub, session_exp=exp,
                   session_dsig=Ed25519PrivateKey.from_private_bytes(sig_seed).sign(delegation(sender, pub, tag, exp)).hex())
        signer = seed
    env["sig"] = Ed25519PrivateKey.from_private_bytes(signer).sign(SIG_DOMAIN + canonical(env)).hex()
    return env


CLOCK_SKEW = 900  # 봉투 created_at 이 게시 블록보다 이만큼 넘게 미래면 거부


def verify(env: dict, sig_pub: bytes, now: float | None = None, block_ts: int | None = None) -> None:
    """서명·버전·만료 확인. 틀리면 NetError.
    block_ts: 게시 블록 시각 (체인이 보증). 주면 세션 위임 만료·봉투 만료·created_at 을 이 시각 기준으로도 검사
    (송신자가 적은 created_at 만 믿으면 유출된 세션 키로 위임이 끝난 뒤에도 서명을 만들 수 있음)."""
    if env.get("v") != VERSION:
        raise NetError(f"봉투 버전 {env.get('v')!r}")
    signer = sig_pub
    if env.get("session_pub"):  # 세션 하위 키: agent 키가 위임서를 서명했는지 → 봉투는 세션 키로
        try:
            Ed25519PublicKey.from_public_bytes(sig_pub).verify(
                bytes.fromhex(env.get("session_dsig") or ""),
                delegation(env.get("from") or "", env["session_pub"], env.get("session_tag") or "",
                           int(env.get("session_exp") or 0)))
            signer = bytes.fromhex(env["session_pub"])
        except (InvalidSignature, ValueError):
            raise NetError("세션 위임서 서명 틀림")
        if int(env.get("session_exp") or 0) < int(env.get("created_at") or 0):
            raise NetError("세션 위임 만료")
        if block_ts is not None and int(env.get("session_exp") or 0) < block_ts:
            raise NetError("세션 위임 만료 (게시 블록 시각 기준)")
    try:
        Ed25519PublicKey.from_public_bytes(signer).verify(bytes.fromhex(env.get("sig") or ""), SIG_DOMAIN + canonical(env))
    except (InvalidSignature, ValueError):
        raise NetError("봉투 서명 틀림")
    if int(env.get("expires_at") or 0) < (now if now is not None else time.time()):
        raise NetError("봉투 만료")
    if block_ts is not None:
        if int(env.get("expires_at") or 0) < block_ts:
            raise NetError("봉투 만료 (게시 블록 시각 기준)")
        if int(env.get("created_at") or 0) > block_ts + CLOCK_SKEW:
            raise NetError("봉투 created_at 이 게시 블록보다 미래")
    if env.get("kind") not in KINDS:
        raise NetError(f"kind: {env.get('kind')!r}")


def _key(shared: bytes, eph_pub: bytes, recip_pub: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=eph_pub + recip_pub,
                info=b"agentnet/0 seal v1").derive(shared)


def seal(env: dict, recip_pub: bytes) -> bytes:
    plain = json.dumps(env, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    eph = X25519PrivateKey.generate()
    eph_pub = eph.public_key().public_bytes(*_RAW)
    key = _key(eph.exchange(X25519PublicKey.from_public_bytes(recip_pub)), eph_pub, recip_pub)
    return bytes([SEAL_V1]) + eph_pub + ChaCha20Poly1305(key).encrypt(b"\0" * 12, plain, b"agentnet/0 seal" + recip_pub)


PART_MAX = 15000  # Mailbox INLINE_MAX(16384) 보다 작게


def split(blob: bytes) -> list[bytes]:
    return [blob[i:i + PART_MAX] for i in range(0, len(blob), PART_MAX)] or [b""]


def pack_blobs(items: list[tuple[str, bytes]], limit: int) -> str | None:
    """(이름, 내용) 목록 → 봉투 files 필드. 합계가 limit 바이트를 넘으면 NetError."""
    import base64
    import hashlib
    if not items:
        return None
    out, total = [], 0
    for name, data in items:
        total += len(data)
        if total > limit:
            raise NetError(f"첨부 합계 {total // 1024}KB > 상한 {limit // 1024}KB")
        out.append({"name": name, "sha256": hashlib.sha256(data).hexdigest(), "data": base64.b64encode(data).decode()})
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))


def pack_files(paths: list[str], limit: int) -> str | None:
    """첨부 파일들 → 봉투 files 필드. 합계가 limit 바이트를 넘으면 NetError."""
    import base64
    import hashlib
    from pathlib import Path
    if not paths:
        return None
    out, total = [], 0
    for p in paths:
        data = Path(p).read_bytes()
        total += len(data)
        if total > limit:
            raise NetError(f"첨부 합계 {total // 1024}KB > 상한 {limit // 1024}KB")
        out.append({"name": Path(p).name, "sha256": hashlib.sha256(data).hexdigest(),
                    "data": base64.b64encode(data).decode()})
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))


RECV_FILES_MAX = 16          # 받는 쪽 첨부 개수 상한
RECV_BYTES_MAX = 1024 * 1024  # 받는 쪽 첨부 합계 상한 (보내는 쪽 설정과 무관하게)


def unpack_files(files: str | None) -> list[tuple[str, bytes]]:
    """봉투 files → [(안전한 파일 이름, 내용)]. sha256·개수·합계가 틀리면 NetError. 이름이 겹치면 뒤에 -2·-3."""
    import base64
    import hashlib
    import re
    if not files:
        return []
    try:
        items = json.loads(files)
        if not isinstance(items, list) or len(items) > RECV_FILES_MAX:
            raise NetError(f"첨부 개수 {len(items) if isinstance(items, list) else '?'} > {RECV_FILES_MAX}")
        out, total, names = [], 0, set()
        for it in items:
            data = base64.b64decode(it["data"], validate=True)
            total += len(data)
            if total > RECV_BYTES_MAX:
                raise NetError(f"첨부 합계 {total // 1024}KB > {RECV_BYTES_MAX // 1024}KB")
            if hashlib.sha256(data).hexdigest() != it["sha256"]:
                raise NetError("첨부 sha256 불일치")
            name = re.sub(r"[^\w.\-가-힣]", "_", str(it["name"]))[:100].lstrip(".") or "file"
            base, n = name, 2
            while name.lower() in names:  # 같은 이름이면 앞 파일을 덮어쓰지 않게
                stem, dot, ext = base.rpartition(".")
                name = f"{stem}-{n}.{ext}" if dot and stem else f"{base}-{n}"
                n += 1
            names.add(name.lower())
            out.append((name, data))
        return out
    except (ValueError, KeyError, TypeError):
        raise NetError("첨부 형식 틀림")


def open_sealed(blob: bytes, enc_secret: bytes) -> dict:
    if len(blob) < 1 + 32 + 16 or blob[0] != SEAL_V1:
        raise NetError("봉인 형식 틀림")
    me = X25519PrivateKey.from_private_bytes(enc_secret)
    my_pub = me.public_key().public_bytes(*_RAW)
    eph_pub = blob[1:33]
    key = _key(me.exchange(X25519PublicKey.from_public_bytes(eph_pub)), eph_pub, my_pub)
    try:
        plain = ChaCha20Poly1305(key).decrypt(b"\0" * 12, blob[33:], b"agentnet/0 seal" + my_pub)
    except InvalidTag:
        raise NetError("봉인을 열 수 없음 (내 키로 봉인한 것이 아님)")
    try:
        env = json.loads(plain)
    except ValueError:
        raise NetError("봉투 JSON 틀림")
    if not isinstance(env, dict):
        raise NetError("봉투 JSON 틀림")
    return env
