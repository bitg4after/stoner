"""연결 재사용 (channels/keepalive.py): 같은 글이 두 번 가지 않는지, 스레드끼리 섞이지 않는지."""
import http.client
import json
import select
import shutil
import socket
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request

import pytest

from stoner.channels import ChannelError, keepalive
from stoner.channels.telegram import bot

TOKEN = "123:" + "a" * 35


class Server:
    """요청을 세는 HTTP/1.1 서버. script[n]: n 번째 요청(0부터)을 다 받은 뒤 할 일."""

    def __init__(self, tls=None):
        self.tls = tls
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.requests, self.script, self.connections, self.open = [], {}, 0, []
        self.lock = threading.Lock()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with self.lock:
                self.connections += 1
                number = self.connections
                self.open.append(conn)
            threading.Thread(target=self._serve, args=(conn, number), daemon=True).start()

    def _serve(self, conn, number):
        if self.tls:
            try:
                conn = self.tls.wrap_socket(conn, server_side=True)
            except OSError:
                conn.close()
                return
        f = conn.makefile("rb")
        try:
            while line := f.readline():
                size = 0
                while (header := f.readline().strip()):
                    if header.lower().startswith(b"content-length:"):
                        size = int(header.split(b":")[1])
                body = f.read(size)
                with self.lock:
                    n = len(self.requests)
                    self.requests.append((number, line.split()[1].decode().rsplit("/", 1)[-1], json.loads(body)))
                action = self.script.get(n)
                if action == "drop":  # 받아 놓고 응답 없이 끊음
                    break
                if action == "late":  # 답이 늦게 옴 (연결은 그대로)
                    time.sleep(0.6)
                if action in ("102", "103"):  # 진짜 응답 전에 오는 중간 응답
                    conn.sendall(f"HTTP/1.1 {action} Early\r\n\r\n".encode())
                    time.sleep(0.2)
                status = {"400": "400 Bad Request"}.get(action, "200 OK")
                out = json.dumps({"ok": action != "400", "description": "bad", "result": {"message_id": n, "echo": json.loads(body)}}).encode()
                extra = "Connection: close\r\n" if action == "close" else ""
                conn.sendall(f"HTTP/1.1 {status}\r\nContent-Length: {len(out)}\r\n{extra}\r\n".encode() + out)
                if action in ("close", "answer-then-close"):
                    break
        except OSError:
            pass
        finally:
            f.close()
            conn.close()


@pytest.fixture
def server(monkeypatch):
    s = Server()
    monkeypatch.setenv("STONER_TELEGRAM_API", f"http://127.0.0.1:{s.port}")
    yield s
    s.sock.close()


def say(ch, text="hi", timeout=5):
    return ch._call("sendMessage", {"text": text}, timeout)


def texts(server):
    return [body.get("text") for _, method, body in server.requests if method == "sendMessage"]


def test_messages_share_one_connection(server):
    ch = bot.Telegram(TOKEN)
    for i in range(5):
        assert say(ch, f"m{i}")["message_id"] == i
    assert server.connections == 1 and texts(server) == [f"m{i}" for i in range(5)]


@pytest.mark.parametrize("action", ["close", "answer-then-close"])
def test_connection_closed_by_the_server_is_replaced(server, action):
    server.script[0] = action
    ch = bot.Telegram(TOKEN)
    say(ch, "one")
    if action == "answer-then-close":
        assert select.select([ch._http._local.held[0].sock], [], [], 5)[0]  # 서버가 닫은 것이 도착할 때까지
    say(ch, "two")
    assert server.connections == 2 and texts(server) == ["one", "two"]


def test_error_answer_keeps_the_connection(server):
    server.script[0] = "400"
    ch = bot.Telegram(TOKEN)
    with pytest.raises(ChannelError, match="HTTP 400 bad"):
        say(ch, "one")
    say(ch, "two")
    assert server.connections == 1 and texts(server) == ["one", "two"]


def test_message_dropped_without_an_answer_is_not_sent_again(server):
    """서버가 받은 뒤 끊겼으면 갔을 수도 있음 → 다시 보내지 않고 실패로 올림."""
    server.script[1] = "drop"
    ch = bot.Telegram(TOKEN)
    say(ch, "one")
    with pytest.raises(ChannelError):
        say(ch, "two")
    assert texts(server) == ["one", "two"]
    say(ch, "three")
    assert texts(server) == ["one", "two", "three"]


def test_timed_out_message_is_not_sent_again_and_its_late_answer_is_not_mixed_in(server):
    server.script[1] = "late"
    ch = bot.Telegram(TOKEN)
    say(ch, "one")
    with pytest.raises(ChannelError):
        say(ch, "two", timeout=0.2)
    assert say(ch, "three")["echo"]["text"] == "three"
    time.sleep(0.6)  # "two" 의 늦은 답이 나간 뒤
    assert say(ch, "four")["echo"]["text"] == "four"
    assert texts(server) == ["one", "two", "three", "four"] and server.connections == 2


@pytest.mark.parametrize("status", ["102", "103"])
def test_interim_answer_does_not_shift_the_next_answer(server, status):
    server.script[0] = status
    ch = bot.Telegram(TOKEN)
    with pytest.raises(ChannelError, match=status):
        say(ch, "one")
    assert say(ch, "two")["echo"]["text"] == "two"
    assert texts(server) == ["one", "two"]


def test_timeout_while_sending_is_not_tried_again(server, monkeypatch):
    ch = bot.Telegram(TOKEN)
    say(ch, "one")

    def stalled(_):
        raise TimeoutError("timed out")
    monkeypatch.setattr(ch._http._local.held[0], "send", stalled)
    with pytest.raises(ChannelError, match="timed out"):
        say(ch, "two")
    assert texts(server) == ["one"] and server.connections == 1


def test_lookup_dropped_without_an_answer_is_asked_again_once(server):
    server.script.update({1: "drop"})
    ch = bot.Telegram(TOKEN)
    say(ch)
    assert ch._call("getChat", {"chat_id": 1}, 5)["message_id"] == 2
    assert [m for _, m, _ in server.requests] == ["sendMessage", "getChat", "getChat"]


def test_lookup_on_a_new_connection_is_not_repeated(server):
    server.script[0] = "drop"
    with pytest.raises(ChannelError):
        bot.Telegram(TOKEN)._call("getChat", {"chat_id": 1}, 5)
    assert len(server.requests) == 1


def test_message_that_could_not_be_sent_goes_out_once_on_a_new_connection(server, monkeypatch):
    """쉬는 동안 끊긴 것을 미리 못 알아채도, 보내는 중에 실패하면 새 연결로 한 번만 감."""
    ch = bot.Telegram(TOKEN)
    say(ch, "one")
    held = ch._http._local.held[0]

    def broken(_):
        raise BrokenPipeError
    monkeypatch.setattr(held, "send", broken)
    assert say(ch, "two")["echo"]["text"] == "two"
    assert texts(server) == ["one", "two"] and server.connections == 2


@pytest.mark.parametrize("method, idle", [("sendMessage", keepalive.SEND_IDLE), ("getChat", keepalive.IDLE)])
def test_idle_connection_is_not_reused(server, monkeypatch, method, idle):
    """다시 보낼 수 없는 글은 더 짧게 쉰 연결만 씀."""
    ch, clock = bot.Telegram(TOKEN), [1000.0]
    monkeypatch.setattr(keepalive.time, "time", lambda: clock[0])
    say(ch)
    clock[0] += idle - 1
    ch._call(method, {}, 5)
    assert server.connections == 1
    clock[0] += idle + 1
    ch._call(method, {}, 5)
    assert server.connections == 2


def test_connection_is_replaced_when_the_trusted_bundle_changes(server, monkeypatch):
    ch = bot.Telegram(TOKEN)
    monkeypatch.setattr(bot, "system_ca", lambda: None)
    say(ch)
    monkeypatch.setattr(bot, "system_ca", lambda: "/etc/ssl/cert.pem")
    say(ch)
    say(ch)
    assert server.connections == 2


def test_https_uses_the_bot_trust_settings(monkeypatch):
    used, mine = [], ssl.create_default_context()

    def refuse(self, host, *, timeout, context):
        used.append((host, context))
        raise OSError("stop here")
    monkeypatch.setattr(http.client.HTTPSConnection, "__init__", refuse)
    monkeypatch.setattr(bot, "tls_context", lambda: mine)
    with pytest.raises(ChannelError):
        say(bot.Telegram(TOKEN))
    assert used == [("api.telegram.org", mine)]


@pytest.mark.skipif(not shutil.which("openssl"), reason="openssl 없음")
def test_tls_checks_the_certificate_and_reuses_the_connection(tmp_path, monkeypatch):
    def cert(name, host):
        pem, key = tmp_path / f"{name}.pem", tmp_path / f"{name}.key"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", f"/CN={host}",
                        "-addext", f"subjectAltName=DNS:{host}", "-keyout", key, "-out", pem], check=True, capture_output=True)
        return pem, key

    def serve(pem, key):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(pem, key)
        s = Server(ctx)
        monkeypatch.setenv("STONER_TELEGRAM_API", f"https://localhost:{s.port}")
        return s

    good, other, wrong_host = cert("good", "localhost"), cert("other", "localhost"), cert("wrong", "example.org")
    trusted = [good[0]]
    monkeypatch.setattr(bot, "tls_context", lambda: ssl.create_default_context(cafile=trusted[0]))
    server, ch = serve(*good), bot.Telegram(TOKEN)
    assert [say(ch, t)["echo"]["text"] for t in ("one", "two")] == ["one", "two"] and server.connections == 1
    trusted[0] = other[0]
    with pytest.raises(ChannelError, match="CERTIFICATE_VERIFY_FAILED"):
        say(bot.Telegram(TOKEN), "untrusted")
    trusted[0] = wrong_host[0]
    named_wrong = serve(*wrong_host)
    with pytest.raises(ChannelError, match="CERTIFICATE_VERIFY_FAILED"):
        say(bot.Telegram(TOKEN), "wrong host")
    assert texts(server) == ["one", "two"] and named_wrong.requests == []
    server.sock.close()
    named_wrong.sock.close()


def test_threads_do_not_share_a_connection(server):
    ch, wrong = bot.Telegram(TOKEN), []

    def work(name):
        for i in range(20):
            if say(ch, f"{name}-{i}")["echo"]["text"] != f"{name}-{i}":
                wrong.append(name)

    threads = [threading.Thread(target=work, args=(f"t{n}",)) for n in range(8)]
    [x.start() for x in threads]
    [x.join() for x in threads]
    assert not wrong and server.connections == 8
    assert sorted(texts(server)) == sorted(f"t{n}-{i}" for n in range(8) for i in range(20))
    by_connection = {}
    for number, _, body in server.requests:
        by_connection.setdefault(number, set()).add(body["text"].split("-")[0])
    assert all(len(names) == 1 for names in by_connection.values())


def test_proxy_users_keep_going_through_urllib(monkeypatch):
    seen = []
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"https": "http://proxy:3128"})
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda host: False)

    def fake(req, timeout, context):
        seen.append(req.full_url)
        raise urllib.error.URLError("via proxy")
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    with pytest.raises(ChannelError, match="via proxy"):
        say(bot.Telegram(TOKEN))
    assert len(seen) == 1


def test_proxy_exceptions_connect_directly(server, monkeypatch):
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"http": "http://proxy:3128"})
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda host: host == "127.0.0.1")
    ch = bot.Telegram(TOKEN)
    say(ch, "one")
    say(ch, "two")
    assert server.connections == 1 and texts(server) == ["one", "two"]


def test_connection_errors_name_the_reason_but_not_the_token(monkeypatch):
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    monkeypatch.setenv("STONER_TELEGRAM_API", f"http://127.0.0.1:{port}")
    with pytest.raises(ChannelError) as e:
        say(bot.Telegram(TOKEN))
    assert "refused" in str(e.value).lower() and TOKEN not in str(e.value)
