"""표준 라이브러리만 쓴 WebSocket (RFC 6455) 최소 구현. Slack Socket Mode 용 (개인 앱 모드·relay 서버 공용).
텍스트·바이너리 프레임, 조각(continuation), 마스킹, ping/pong 자동 응답, close 핸드셰이크만 다룸. 확장(압축 등)은 안 씀."""
import base64
import hashlib
import os
import socket
import ssl
import struct
import time
import urllib.parse

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE = 16 * 1024 * 1024  # 조각을 모은 한 메시지 상한. Slack 이벤트는 수십 KB 수준

OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA


class WebSocketError(Exception):
    pass


class WebSocketClosed(WebSocketError):
    def __init__(self, code: int | None = None, reason: str = ""):
        super().__init__(f"closed {code} {reason}".strip())
        self.code, self.reason = code, reason


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def encode_frame(opcode: int, payload: bytes, mask: bool, fin: bool = True) -> bytes:
    head = bytes([(0x80 if fin else 0) | opcode])
    n = len(payload)
    bit = 0x80 if mask else 0
    if n < 126:
        head += bytes([bit | n])
    elif n < 1 << 16:
        head += bytes([bit | 126]) + struct.pack("!H", n)
    else:
        head += bytes([bit | 127]) + struct.pack("!Q", n)
    if not mask:
        return head + payload
    key = os.urandom(4)
    return head + key + _xor(payload, key)


def _xor(data: bytes, key: bytes) -> bytes:
    if not data:
        return data
    # 4바이트 키를 길이만큼 늘려 정수 XOR 한 번으로 (바이트 반복보다 큰 메시지에서 훨씬 빠름)
    k = (key * (len(data) // 4 + 1))[:len(data)]
    return (int.from_bytes(data, "big") ^ int.from_bytes(k, "big")).to_bytes(len(data), "big")


def parse_frame(buf: bytes) -> tuple[bool, int, bytes, int] | None:
    """버퍼 앞의 프레임 하나 (fin, opcode, payload, 쓴 바이트 수). 아직 덜 왔으면 None."""
    if len(buf) < 2:
        return None
    b0, b1 = buf[0], buf[1]
    if b0 & 0x70:
        raise WebSocketError("RSV bit set (확장 미지원)")
    n, pos = b1 & 0x7F, 2
    if n == 126:
        if len(buf) < 4:
            return None
        n, pos = struct.unpack("!H", buf[2:4])[0], 4
    elif n == 127:
        if len(buf) < 10:
            return None
        n, pos = struct.unpack("!Q", buf[2:10])[0], 10
    if n > MAX_MESSAGE:
        raise WebSocketError(f"frame too large ({n})")
    key = None
    if b1 & 0x80:
        if len(buf) < pos + 4:
            return None
        key, pos = buf[pos:pos + 4], pos + 4
    if len(buf) < pos + n:
        return None
    payload = buf[pos:pos + n]
    return bool(b0 & 0x80), b0 & 0x0F, _xor(payload, key) if key else payload, pos + n


class WebSocket:
    """mask: 클라이언트는 True (RFC 6455 상 클라이언트 → 서버 프레임은 반드시 마스킹). 테스트용 서버는 False."""

    def __init__(self, sock: socket.socket, mask: bool = True, buffered: bytes = b""):
        self.sock = sock
        self.mask = mask
        self._buf = buffered
        self._frag_op: int | None = None
        self._frag: list[bytes] = []
        self.closed = False
        self.last_rx = time.monotonic()

    @classmethod
    def connect(cls, url: str, timeout: float = 10, headers: dict | None = None,
                ssl_context: ssl.SSLContext | None = None) -> "WebSocket":
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("ws", "wss"):
            raise WebSocketError(f"scheme {u.scheme}")
        port = u.port or (443 if u.scheme == "wss" else 80)
        try:
            sock = socket.create_connection((u.hostname, port), timeout=timeout)
            if u.scheme == "wss":
                sock = (ssl_context or ssl.create_default_context()).wrap_socket(sock, server_hostname=u.hostname)
        except OSError as e:
            raise WebSocketError(f"connect: {type(e).__name__}") from None
        key = base64.b64encode(os.urandom(16)).decode()
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        host = u.hostname + (f":{u.port}" if u.port else "")
        lines = [f"GET {path} HTTP/1.1", f"Host: {host}", "Upgrade: websocket", "Connection: Upgrade",
                 f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
        lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
        try:
            sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
            resp = b""
            while b"\r\n\r\n" not in resp:
                chunk = sock.recv(4096)
                if not chunk:
                    raise WebSocketError("handshake: connection closed")
                resp += chunk
                if len(resp) > 65536:
                    raise WebSocketError("handshake: header too large")
        except OSError as e:
            sock.close()
            raise WebSocketError(f"handshake: {type(e).__name__}") from None
        head, _, rest = resp.partition(b"\r\n\r\n")
        status, *header_lines = head.decode("latin-1").split("\r\n")
        got = {k.strip().lower(): v.strip() for k, _, v in (h.partition(":") for h in header_lines)}
        # 응답 줄에는 URL 의 일회용 ticket 이 없으므로 상태 줄만 남겨도 비밀값이 새지 않음
        if " 101 " not in status + " " or got.get("sec-websocket-accept") != accept_key(key):
            sock.close()
            raise WebSocketError(f"handshake: {status[:60]}")
        return cls(sock, mask=True, buffered=rest)

    # ---------- 보내기 ----------

    def _send(self, opcode: int, payload: bytes, fin: bool = True) -> None:
        if self.closed:
            raise WebSocketClosed()
        try:
            self.sock.sendall(encode_frame(opcode, payload, self.mask, fin))
        except OSError as e:
            self.closed = True
            raise WebSocketClosed(None, type(e).__name__) from None

    def send_text(self, text: str) -> None:
        self._send(OP_TEXT, text.encode())

    def send_binary(self, data: bytes) -> None:
        self._send(OP_BINARY, data)

    def ping(self, data: bytes = b"") -> None:
        self._send(OP_PING, data)

    def close(self, code: int = 1000, reason: str = "") -> None:
        """close 프레임을 보내고 상대 close 를 잠깐 기다린 뒤 소켓을 닫음. 여러 번 불러도 됨."""
        if not self.closed:
            try:
                self._send(OP_CLOSE, struct.pack("!H", code) + reason.encode()[:120])
                deadline = time.monotonic() + 1
                while time.monotonic() < deadline:
                    self.recv(max(0.0, deadline - time.monotonic()))
            except WebSocketError:
                pass
        self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass

    # ---------- 받기 ----------

    def recv(self, timeout: float | None) -> str | bytes | None:
        """다음 데이터 메시지 (텍스트는 str, 바이너리는 bytes). timeout 안에 없으면 None.
        ping 은 pong 으로 자동 응답, 상대 close 는 응답 후 WebSocketClosed. 덜 받은 프레임은 버퍼에 남겨 다음 호출이 이어 읽음."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            frame = parse_frame(self._buf)
            if frame is None:
                if self.closed:
                    raise WebSocketClosed()
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return None
                self.sock.settimeout(remaining)
                try:
                    chunk = self.sock.recv(65536)
                except (socket.timeout, TimeoutError):
                    return None
                except ssl.SSLWantReadError:
                    continue
                except OSError as e:
                    self.closed = True
                    raise WebSocketClosed(None, type(e).__name__) from None
                if not chunk:
                    self.closed = True
                    raise WebSocketClosed(1006, "eof")
                self._buf += chunk
                self.last_rx = time.monotonic()
                continue
            fin, op, payload, used = frame
            self._buf = self._buf[used:]
            if op == OP_PING:
                self._send(OP_PONG, payload)
            elif op == OP_PONG:
                pass
            elif op == OP_CLOSE:
                code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else None
                reason = payload[2:].decode(errors="replace")
                if not self.closed:
                    try:
                        self._send(OP_CLOSE, payload[:2])
                    except WebSocketError:
                        pass
                self.closed = True
                try:
                    self.sock.close()
                except OSError:
                    pass
                raise WebSocketClosed(code, reason)
            elif op in (OP_TEXT, OP_BINARY):
                if self._frag_op is not None:
                    raise WebSocketError("new message before previous fragments ended")
                if fin:
                    return payload.decode() if op == OP_TEXT else payload
                self._frag_op, self._frag = op, [payload]
            elif op == OP_CONT:
                if self._frag_op is None:
                    raise WebSocketError("continuation without start")
                self._frag.append(payload)
                if sum(map(len, self._frag)) > MAX_MESSAGE:
                    raise WebSocketError("message too large")
                if fin:
                    data, op0 = b"".join(self._frag), self._frag_op
                    self._frag_op, self._frag = None, []
                    return data.decode() if op0 == OP_TEXT else data
            else:
                raise WebSocketError(f"unknown opcode {op}")
