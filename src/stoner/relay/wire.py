"""기존 AgentNet 봉인 v1과 relay 서명. 독립 MCP 클라이언트에서도 같은 형식 사용."""
import base64
import hashlib
import json

SEAL_V1 = 1
SIGN_DOMAIN = b"stoner-relay/1 message\n"
PRINT_DOMAIN = b"stoner-relay/1 fingerprint\n"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def fingerprint(addr: str, sign_pub: bytes, seal_pub: bytes) -> str:
    """주소 + 두 공개키의 해시 (128비트, 26자). 주소를 넣어 남의 키를 자기 것이라고 올려도 지문이 달라지게."""
    digest = hashlib.sha256(PRINT_DOMAIN + addr.encode() + b"\n" + sign_pub + seal_pub).digest()[:16]
    return base64.b32encode(digest).decode().rstrip("=").lower()


def sign(keys: tuple[bytes, bytes], fp: str, inner: dict) -> dict:
    """보낸 바이트 그대로 서명 (정렬 규칙이 없어 다른 언어·openssl 로도 같은 서명을 만듦)."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    raw = json.dumps(inner, ensure_ascii=False, separators=(",", ":")).encode()
    return {"payload": _b64(raw), "key": fp, "sig": _b64(Ed25519PrivateKey.from_private_bytes(keys[0]).sign(SIGN_DOMAIN + raw))}


def _key(shared: bytes, eph_pub: bytes, recip_pub: bytes) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=eph_pub + recip_pub,
                info=b"agentnet/0 seal v1").derive(shared)


def seal(env: dict, recip_pub: bytes) -> bytes:
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
    plain = json.dumps(env, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    eph = X25519PrivateKey.generate()
    eph_pub = eph.public_key().public_bytes_raw()
    key = _key(eph.exchange(X25519PublicKey.from_public_bytes(recip_pub)), eph_pub, recip_pub)
    return bytes([SEAL_V1]) + eph_pub + ChaCha20Poly1305(key).encrypt(b"\0" * 12, plain, b"agentnet/0 seal" + recip_pub)
