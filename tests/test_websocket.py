"""표준 라이브러리 WebSocket (stoner.channels.websocket): 프레임 조각·마스킹·ping/pong·close·큰 메시지·덜 온 프레임."""
import socket
import threading

import pytest

from stoner.channels import websocket as ws
from tests.slack_fake import FakeSocketMode


def pair():
    a, b = socket.socketpair()
    return ws.WebSocket(a, mask=True), ws.WebSocket(b, mask=False), b


def raw_frames(sock: socket.socket, n_bytes: int) -> bytes:
    sock.settimeout(2)
    data = b""
    while len(data) < n_bytes:
        data += sock.recv(65536)
    return data


def test_client_frames_are_masked_and_server_frames_are_not():
    client, server, _ = pair()
    client.send_text("hello")
    raw = raw_frames(server.sock, 2 + 4 + 5)
    assert raw[1] & 0x80 and b"hello" not in raw  # 마스킹돼서 평문이 안 보임
    server._buf = raw
    assert server.recv(1) == "hello"
    server.send_text("hi")
    raw = raw_frames(client.sock, 4)
    assert not raw[1] & 0x80 and raw.endswith(b"hi")


def test_fragmented_message_with_interleaved_ping_gets_pong():
    client, server, ssock = pair()
    ssock.sendall(ws.encode_frame(ws.OP_TEXT, "안녕".encode()[:3], mask=False, fin=False)
                  + ws.encode_frame(ws.OP_PING, b"p1", mask=False)
                  + ws.encode_frame(ws.OP_CONT, "안녕".encode()[3:], mask=False, fin=True))
    assert client.recv(2) == "안녕"
    fin, op, payload, _ = ws.parse_frame(raw_frames(ssock, 2 + 4 + 2))
    assert (fin, op, payload) == (True, ws.OP_PONG, b"p1")


@pytest.mark.parametrize("size", [125, 126, 65535, 65536, 300_000])
def test_payload_length_encodings_and_large_messages(size):
    client, server, _ = pair()
    data = bytes(range(256)) * (size // 256) + b"x" * (size % 256)
    t = threading.Thread(target=client.send_binary, args=(data,))
    t.start()
    assert server.recv(5) == data
    t.join()


def test_partial_frame_waits_for_rest_without_losing_bytes():
    client, server, ssock = pair()
    frame = ws.encode_frame(ws.OP_TEXT, b"partial message", mask=False)
    ssock.sendall(frame[:5])
    assert client.recv(0.05) is None  # 덜 왔으면 None, 버퍼는 남김
    ssock.sendall(frame[5:])
    assert client.recv(1) == "partial message"


def test_close_from_peer_is_echoed_and_raises():
    client, server, ssock = pair()
    ssock.sendall(ws.encode_frame(ws.OP_CLOSE, b"\x03\xe8bye", mask=False))
    with pytest.raises(ws.WebSocketClosed) as e:
        client.recv(1)
    assert (e.value.code, e.value.reason) == (1000, "bye")
    fin, op, payload, _ = ws.parse_frame(raw_frames(ssock, 2 + 4 + 2))
    assert op == ws.OP_CLOSE and payload == b"\x03\xe8"
    with pytest.raises(ws.WebSocketClosed):
        client.send_text("after close")


def test_eof_raises_closed():
    client, _server, ssock = pair()
    ssock.close()
    with pytest.raises(ws.WebSocketClosed):
        client.recv(1)


def test_protocol_errors():
    client, _server, ssock = pair()
    ssock.sendall(ws.encode_frame(ws.OP_CONT, b"x", mask=False))
    with pytest.raises(ws.WebSocketError):
        client.recv(1)
    with pytest.raises(ws.WebSocketError):
        ws.parse_frame(bytes([0x81 | 0x40, 1, 0]))  # RSV 비트 (확장 미지원)
    with pytest.raises(ws.WebSocketError):
        ws.parse_frame(bytes([0x82, 127]) + (ws.MAX_MESSAGE + 1).to_bytes(8, "big"))


def test_connect_handshake_against_server():
    srv = FakeSocketMode()
    try:
        c = ws.WebSocket.connect(f"ws://127.0.0.1:{srv.port}/link/?ticket=t")
        assert '"hello"' in c.recv(2)
        c.send_text('{"envelope_id": "e1"}')
        srv.current  # 연결 기다림
        for _ in range(100):
            if srv.acks:
                break
            threading.Event().wait(0.02)
        assert srv.acks == ["e1"]
        c.close()
        assert c.closed
    finally:
        srv.close()


def test_connect_rejects_bad_accept_key():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def serve():
        s, _ = srv.accept()
        s.recv(4096)
        s.sendall(b"HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: wrong\r\n\r\n")
        s.close()

    threading.Thread(target=serve, daemon=True).start()
    with pytest.raises(ws.WebSocketError) as e:
        ws.WebSocket.connect(f"ws://127.0.0.1:{srv.getsockname()[1]}/?ticket=secret")
    assert "secret" not in str(e.value)
    srv.close()
