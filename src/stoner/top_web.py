"""Loopback server for the read-only stoner top dashboard."""
import json
import os
import secrets
import sqlite3
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from stoner import agents, i18n, palettes, store, top_web_data

t = i18n.translator({
    "웹 열기: {url}": "Open dashboard: {url}",
    "종료: Ctrl-C": "Stop: Ctrl-C",
    "웹 서버를 열 수 없음": "Could not start the dashboard server",
})
ASSETS = Path(__file__).with_name("top_web_assets")
LOOPBACK = "127.0.0.1"


def startup_language() -> str:
    try:
        with closing(store.connect_readonly(timeout=0.2)) as conn:
            return top_web_data.language(conn)
    except sqlite3.Error:
        value = os.environ.get("STONER_LANG")
        return value if value in i18n.LANGS else "ko"


class Unavailable(Exception):
    pass


def _authorizer(action, table, column, _db, _source):
    if action == sqlite3.SQLITE_READ and (table, column) in {("inbound", "text"), ("message", "body")}:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


class Dashboard:
    def __init__(self, root: str | None, interval: int):
        self.root = root
        self.refresh_after = max(15, interval)
        self.conn = None
        self.identity = None
        self.version = None
        self.revision = 0
        self.cache = {}

    def close(self):
        if self.conn is not None:
            self.conn.close()
        self.conn = self.identity = self.version = None
        self.cache.clear()

    def _connection(self):
        try:
            stat = store.db_path().stat()
        except FileNotFoundError:
            self.close()
            raise Unavailable("missing") from None
        identity = stat.st_dev, stat.st_ino
        if identity != self.identity:
            self.close()
            self.conn = store.connect_readonly(timeout=0.2)
            self.conn.execute("PRAGMA query_only=ON")
            self.conn.set_authorizer(_authorizer)
            self.identity = identity
        return self.conn

    def get(self, view: str, since: str):
        conn = self._connection()
        version = conn.execute("PRAGMA data_version").fetchone()[0]
        if version != self.version:
            self.cache.clear()
            self.version = version
        cached = self.cache.get(view)
        if cached is None or time.monotonic() >= cached[0]:
            # Schema versions are hashes, so an older schema can have a larger number.
            if conn.execute("PRAGMA user_version").fetchone()[0] != store.SCHEMA_VERSION:
                raise Unavailable("schema")
            # Process discovery can use ps/lsof. Don't hold a WAL snapshot while it runs.
            processes = agents.live_sessions() if view in ("sessions", "work") else None
            conn.execute("BEGIN")
            try:
                root = self.root or os.environ.get("STONER_ROOT") or store.get_setting(conn, "root", "") or str(store.default_root())
                views = top_web_data.views(conn, view, time.time(), str(Path(root).expanduser()), processes)
            finally:
                conn.rollback()
            self.revision += 1
            expires = time.monotonic() + self.refresh_after
            for name, data in views.items():
                self.cache[name] = expires, {**data, "revision": str(self.revision)}
            cached = self.cache[view]
        data = cached[1]
        return None if data["revision"] == since else data


def _assets(interval: int, lang: str):
    css = (ASSETS / "dashboard.css").read_text(encoding="utf-8")
    for name, _, dark, colors in palettes.PALETTES:
        variables = ";".join(f"--{key}:{color}" for key, color in zip(palettes.KEYS, colors.split()))
        css += f'\nhtml[data-palette="{palettes.slug(name)}"]{{{variables};color-scheme:{"dark" if dark else "light"}}}'
    html = (ASSETS / "dashboard.html").read_text(encoding="utf-8")
    return {
        "/": ("text/html; charset=utf-8", html.replace("@INTERVAL@", str(interval)).replace("@LANG@", lang).encode()),
        "/dashboard.css": ("text/css; charset=utf-8", css.encode()),
        "/dashboard.js": ("application/javascript; charset=utf-8", (ASSETS / "dashboard.js").read_bytes()),
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        # No access logs containing request headers or URLs.
        pass

    def _send(self, status, content_type=None, body=b""):
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'")
        if content_type:
            self.send_header("Content-Type", content_type)
        if status != 204:
            self.send_header("Content-Length", str(len(body)))
        try:
            self.end_headers()
            if body:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            # Switching or hiding a tab can cancel its request.
            pass

    def _json(self, status, data):
        self._send(status, "application/json; charset=utf-8", json.dumps(data, ensure_ascii=False).encode())

    def do_GET(self):
        server = self.server
        origins = self.headers.get_all("Origin")
        if (self.headers.get_all("Host") != [server.host]
                or (origins is not None and origins != [server.origin])
                or self.headers.get("Sec-Fetch-Site") == "cross-site"):
            self._send(403)
            return
        try:
            url = urlsplit(self.path)
        except ValueError:
            self._send(400)
            return
        if url.netloc or url.scheme or url.fragment:
            self._send(400)
            return
        if url.path in server.assets:
            self._send(200, *server.assets[url.path])
            return
        view = url.path.removeprefix("/api/")
        if not url.path.startswith("/api/") or view not in top_web_data.VIEWS:
            self._send(404)
            return
        tokens = self.headers.get_all("X-Stoner-Token") or []
        if len(tokens) != 1 or not tokens[0].isascii() or not secrets.compare_digest(tokens[0], server.token):
            self._send(401)
            return
        try:
            since = parse_qs(url.query, max_num_fields=1).get("since", [""])[0]
        except ValueError:
            self._send(400)
            return
        try:
            snapshot = server.dashboard.get(view, since)
        except Unavailable as e:
            self._json(503, {"error": str(e)})
        except (sqlite3.Error, OSError):
            self._json(503, {"error": "unavailable"})
        else:
            if snapshot is None:
                self._send(204)
            else:
                self._json(200, snapshot)


class Server(HTTPServer):
    def __init__(self, root: str | None, interval: int, lang: str = "ko"):
        self.assets = _assets(interval, lang)
        self.dashboard = Dashboard(root, interval)
        self.token = secrets.token_urlsafe(32)
        super().__init__((LOOPBACK, 0), Handler)
        self.host = f"{LOOPBACK}:{self.server_port}"
        self.origin = f"http://{self.host}"

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(2)
        return sock, address

    def server_close(self):
        super().server_close()
        self.dashboard.close()


def run(root: str | None, interval: int) -> None:
    try:
        with Server(root, interval, i18n.lang()) as server:
            print(t("웹 열기: {url}", url=f"{server.origin}/#{server.token}"), flush=True)
            print(t("종료: Ctrl-C"), flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        return
    except OSError:
        raise SystemExit(t("웹 서버를 열 수 없음")) from None
