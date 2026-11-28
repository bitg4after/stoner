"""테스트용 가짜 Slack: Web API(HTTP) + Socket Mode(WebSocket) 서버. 127.0.0.1 에만 열고 실제 Slack 은 부르지 않음."""
import json
import socket
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from stoner.channels import websocket as wsmod

BOT = "xoxb-" + "1" * 12 + "-" + "a" * 24
APP = "xapp-1-" + "A" * 11 + "-" + "1" * 12 + "-" + "b" * 32
BOT_USER = "UBOT"
TEAM = "TTEAM"


class FakeSlack:
    def __init__(self, bot_token: str = BOT, app_token: str = APP):
        self.bot_token, self.app_token = bot_token, app_token
        self.calls: list[tuple[str, dict]] = []
        self.names: dict[str, str] = {}
        self.users: dict[str, dict] = {}  # users.info 에 더할 계정 속성 (email 은 profile 로, 나머지는 user 로)
        self.history: dict[str, list[dict]] = {}
        self.reactions: dict[tuple[str, str], set[str]] = {}
        self.uploads: dict[str, bytes] = {}
        self.fail: dict[str, str] = {}
        self._ts = 100
        self._fid = 0
        self.lock = threading.Lock()
        self.sock = FakeSocketMode()
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                path = self.path
                if path.startswith("/upload/"):
                    fake.uploads[path.rsplit("/", 1)[1]] = body
                    return self._send(200, b"OK - %d" % len(body))
                method = path.strip("/").rsplit("/", 1)[-1]
                params = {k: v[0] for k, v in urllib.parse.parse_qs(body.decode()).items()}
                out = fake.handle(method, params, self.headers.get("Authorization", ""))
                self._send(200, json.dumps(out).encode())

            def _send(self, status, data):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/api"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.sock.close()

    def next_ts(self) -> str:
        with self.lock:
            self._ts += 1
            return f"1700000{self._ts:03d}.000100"

    def methods(self, name: str) -> list[dict]:
        return [p for m, p in self.calls if m == name]

    def handle(self, method: str, p: dict, auth: str) -> dict:
        self.calls.append((method, p))
        want = self.app_token if method == "apps.connections.open" else self.bot_token
        if auth != f"Bearer {want}":
            return {"ok": False, "error": "invalid_auth"}
        if method in self.fail:
            return {"ok": False, "error": self.fail[method]}
        match method:
            case "auth.test":
                return {"ok": True, "user_id": BOT_USER, "team_id": TEAM}
            case "users.info":
                name = self.names.get(p["user"], p["user"].lower())
                extra = dict(self.users.get(p["user"], {}))
                profile = {"display_name": name, **({"email": extra.pop("email")} if "email" in extra else {})}
                return {"ok": True, "user": {"name": name, "team_id": TEAM, **extra, "profile": profile}}
            case "users.lookupByEmail":
                uid = next((u for u, extra in self.users.items() if extra.get("email") == p["email"]), None)
                return {"ok": True, "user": {"id": uid}} if uid else {"ok": False, "error": "users_not_found"}
            case "chat.postMessage":
                return {"ok": True, "ts": self.next_ts(), "channel": p["channel"]}
            case "chat.update" | "chat.postEphemeral":
                return {"ok": True}
            case "reactions.add":
                key = (p["channel"], p["timestamp"])
                if p["name"] in self.reactions.setdefault(key, set()):
                    return {"ok": False, "error": "already_reacted"}
                self.reactions[key].add(p["name"])
                return {"ok": True}
            case "reactions.remove":
                key = (p["channel"], p["timestamp"])
                if p["name"] not in self.reactions.get(key, set()):
                    return {"ok": False, "error": "no_reaction"}
                self.reactions[key].discard(p["name"])
                return {"ok": True}
            case "files.getUploadURLExternal":
                self._fid += 1
                fid = f"F{self._fid}"
                return {"ok": True, "upload_url": self.url.rsplit("/api", 1)[0] + f"/upload/{fid}", "file_id": fid}
            case "files.completeUploadExternal":
                return {"ok": True}
            case "conversations.history":
                oldest = p.get("oldest", "0")
                msgs = [m for m in self.history.get(p["channel"], []) if m["ts"] > oldest]
                return {"ok": True, "messages": list(reversed(msgs))}
            case "conversations.open":
                return {"ok": True, "channel": {"id": "D" + p["users"]}}
            case "apps.connections.open":
                return {"ok": True, "url": f"ws://127.0.0.1:{self.sock.port}/link/?ticket=secret-ticket"}
        return {"ok": False, "error": "unknown_method"}


class FakeSocketMode:
    """Socket Mode 서버 흉내. 연결마다 hello 를 보내고, 클라이언트가 보낸 ack 를 모음."""

    def __init__(self):
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.port = self.srv.getsockname()[1]
        self.conns: list[wsmod.WebSocket] = []
        self.acks: list[str] = []
        self.ack_payloads: dict[str, dict] = {}  # envelope_id → ack 에 실린 payload (slash command 답장)
        self.connected = threading.Event()
        self._closed = False
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while not self._closed:
            try:
                sock, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(sock,), daemon=True).start()

    def _serve(self, sock):
        req = b""
        while b"\r\n\r\n" not in req:
            chunk = sock.recv(4096)
            if not chunk:
                return
            req += chunk
        headers = {k.strip().lower(): v.strip() for k, _, v in
                   (line.partition(":") for line in req.decode().split("\r\n")[1:] if line)}
        sock.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Accept: {wsmod.accept_key(headers['sec-websocket-key'])}\r\n\r\n").encode())
        ws = wsmod.WebSocket(sock, mask=False)
        self.conns.append(ws)
        ws.send_text(json.dumps({"type": "hello", "num_connections": 1}))
        self.connected.set()
        while True:
            try:
                raw = ws.recv(None)
            except wsmod.WebSocketError:
                return
            try:
                msg = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if msg.get("envelope_id"):
                if "payload" in msg:
                    self.ack_payloads[msg["envelope_id"]] = msg["payload"]
                self.acks.append(msg["envelope_id"])

    @property
    def current(self) -> wsmod.WebSocket:
        deadline = time.monotonic() + 5
        while (not self.conns or self.conns[-1].closed) and time.monotonic() < deadline:
            time.sleep(0.01)
        return self.conns[-1]

    def push_event(self, event: dict, event_id: str, envelope_id: str | None = None):
        self.current.send_text(json.dumps({
            "type": "events_api", "envelope_id": envelope_id or f"env-{event_id}", "retry_attempt": 0,
            "payload": {"type": "event_callback", "event_id": event_id, "event": event}}))

    def push_command(self, user: str, command: str = "/stoner-link", channel: str = "CGEN", envelope_id: str = "env-cmd"):
        self.current.send_text(json.dumps({
            "type": "slash_commands", "envelope_id": envelope_id, "accepts_response_payload": True,
            "payload": {"command": command, "text": "", "user_id": user, "channel_id": channel,
                        "response_url": "https://hooks.slack.invalid/commands/x", "trigger_id": "t"}}))

    def push_action(self, user: str, channel: str, message_ts: str, value: str, envelope_id: str = "env-act"):
        """버튼 누름 (interactive block_actions)."""
        self.current.send_text(json.dumps({
            "type": "interactive", "envelope_id": envelope_id, "accepts_response_payload": False,
            "payload": action(user, channel, message_ts, value, action_ts=envelope_id)}))

    def drop(self):
        """연결을 갑자기 끊음 (네트워크 끊김 흉내)."""
        ws = self.current
        ws.closed = True
        ws.sock.shutdown(socket.SHUT_RDWR)
        ws.sock.close()

    def close(self):
        self._closed = True
        self.srv.close()
        for ws in self.conns:
            try:
                ws.sock.close()
            except OSError:
                pass


def dm(user: str, text: str, ts: str, channel: str | None = None, thread_ts: str | None = None, **extra) -> dict:
    ev = {"type": "message", "channel_type": "im", "channel": channel or f"D{user}", "user": user, "text": text, "ts": ts}
    if thread_ts:
        ev["thread_ts"] = thread_ts
    return {**ev, **extra}


def mention(user: str, text: str, ts: str, channel: str = "CGEN", thread_ts: str | None = None) -> dict:
    ev = {"type": "app_mention", "channel": channel, "user": user, "text": f"<@{BOT_USER}> {text}", "ts": ts}
    if thread_ts:
        ev["thread_ts"] = thread_ts
    return ev


def action(user: str, channel: str, message_ts: str, value: str, action_ts: str = "1700000999.000100",
           thread_ts: str | None = None) -> dict:
    container = {"type": "message", "message_ts": message_ts, "channel_id": channel}
    if thread_ts:
        container["thread_ts"] = thread_ts
    return {"type": "block_actions", "user": {"id": user}, "channel": {"id": channel}, "trigger_id": "trig",
            "container": container,
            "actions": [{"action_id": "stoner_0_0", "type": "button", "value": value, "action_ts": action_ts}]}
