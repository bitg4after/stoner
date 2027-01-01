"""Loopback server for the stoner top dashboard."""
import hashlib
import http.client
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from stoner import agents, digest, i18n, palettes, store, tabscreen, top_clean, top_web_data, top_web_report, top_web_write

t = i18n.translator({
    "쓰기 모드 웹은 에이전트 세션에서 열 수 없음 ({names}) — 직접 연 터미널에서 실행하거나 --read-only":
        "The write-mode web can't be opened from an agent session ({names}) — run it in your own terminal, or use --read-only",
    "웹 열기: {url}": "Open dashboard: {url}",
    "종료: stoner top --web-stop": "Stop with stoner top --web-stop",
    "업데이트 전 대시보드 {n}개는 쓰던 글이 없으면 곧 스스로 꺼짐. 다른 브라우저는 새 창의 더보기 → 다른 브라우저 연결에서 다시 연결":
        "{n} dashboard(s) from before the update will stop on their own once no page holds unsent text. To use another browser again, choose More → Connect browser in the new window",
    "어느 코드로 열었는지 알 수 없는 대시보드 {n}개가 떠 있음. 필요 없으면 stoner top --web-stop 뒤 다시 열기 (이 DB 의 대시보드가 모두 꺼짐)":
        "{n} running dashboard(s) did not record which code opened them. If you do not need them, run stoner top --web-stop and open again (stops every dashboard for this DB)",
    "웹 대시보드 종료": "Dashboard stopped",
    "실행 중인 웹 대시보드 없음": "No dashboard is running",
    "웹 대시보드에 연결할 수 없음": "Could not reach the dashboard",
    "실행 중인 대시보드의 옵션을 사용합니다. 옵션을 바꾸려면 종료 후 다시 여세요": (
        "Using the running dashboard's options. To change options, stop it and reopen it"
    ),
    "브라우저를 자동으로 열지 못했습니다. 위 주소를 열어 주세요": "Could not open a browser. Open the URL above",
    "웹 서버를 열 수 없음": "Could not start the dashboard server",
})
ASSETS = Path(__file__).with_name("top_web_assets")
LOOPBACK = "127.0.0.1"
CLEAN_POSTS = ("/api/clean/start", "/api/clean/apply")
TABS_DONE, TABS_CLOSE = "/api/tabs/done", "/api/tabs/close"


def finished_tabs() -> dict:
    """GET /api/tabs/done: 완료 레인 탭마다 닫을 수 있는지·안 닫는 이유 (tabs.done_tabs, 닫지 않음)."""
    with closing(store.connect()) as conn:
        from stoner import tabs
        return {"tabs": tabs.done_tabs(conn, time.time())}


def finished_tabs_close(payload) -> dict:
    """POST /api/tabs/close: {session} 그 탭 하나 (stoner 가 띄우지 않은 세션도) 또는 {all: true} 자동 닫기 후보 전부.
    둘 다 confirm: true 필요. 결과마다 닫았는지·이유, 그리고 새 목록."""
    from stoner import tabs
    if not isinstance(payload, dict) or payload.get("confirm") is not True:
        raise ValueError("invalid")
    sid, every = payload.get("session"), payload.get("all")
    if (every is True) == isinstance(sid, str) or (isinstance(sid, str) and not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", sid)):
        raise ValueError("invalid")
    now = time.time()
    with closing(store.connect()) as conn:
        targets = [x["session"] for x in tabs.done_tabs(conn, now) if x["ok"] and not x["manual"]] if every else [sid]
        results = []
        for target in targets:
            ok, text = tabs.close_finished(conn, target, now)
            results.append({"session": target, "ok": ok, "text": text})
        return {"results": results, "tabs": tabs.done_tabs(conn, time.time())}
# 리포트 경로 → 서버의 발행 작업 (주간 리포트·작업 영수증)
REPORT_PUBLISH = {"/api/report/weekly/publish": "weekly_report", "/api/report/receipt/publish": "receipt_report"}
REPORT_LISTS = {"/api/report/weekly": "weekly_report", "/api/report/receipt": "receipt_report"}
INSTANCE = "/api/dashboard-instance"
# 다른 브라우저 연결: 운영자 브라우저가 1회용 코드를 받고(pair), 다른 브라우저가 그 코드로 자기 운영자 키를 받음(claim).
# 키·코드는 daemon 메모리에만 있어서 daemon 이 끝나면 전부 폐기됨.
OPERATOR_POSTS = ("/api/operator/pair", "/api/operator/claim", "/api/operator/browsers", "/api/operator/revoke")
# token 은 제어 파일에 있어 같은 계정의 작업 세션도 읽을 수 있음 → 사용자로서 하는 일(확인창 답·탭 키 입력·메시지·설정·정리 적용)은
# 운영자 키가 있어야 받음. 여기 있는 것만 token 으로 됨: 세션이 stoner 명령으로도 할 수 있거나 아무것도 정하지 않는 쓰기.
TOKEN_POSTS = re.compile(r"/api/(?:memos(?:/[0-9]+)?|tasks/[0-9]+(?:/state)?|sessions/[A-Za-z0-9_-]+/focus"
                         r"|report/(?:weekly|receipt)/publish|clean/start|operator/claim|dashboard-instance)")
PAIR_TTL = 60.0
PAIR_MAX = 8  # 동시에 살아 있는 연결 코드 상한
# 업데이트로 바뀐 대시보드의 마무리 (Server.retire): 열려 있는 화면이 끝날 때까지 기다렸다가 스스로 끝남
PAGE = re.compile(r"([A-Za-z0-9-]{1,64})(?:;(draft|closed))?")
PAGE_KEEP = 60.0  # 화면의 마지막 요청 뒤 기다리는 시간. 갱신 주기가 더 길면 그 주기보다 길게 (Server.page_keep)
DRAFT_KEEP = 24 * 3600.0  # 보내지 않은 글이 있는 화면은 가려져 있어도 이만큼
RETIRE_CHECK = 5.0


def startup_language() -> str:
    try:
        with closing(store.connect_readonly(timeout=0.2)) as conn:
            return top_web_data.language(conn)
    except sqlite3.Error:
        value = os.environ.get("STONER_LANG")
        return value if value in i18n.LANGS else "ko"


class Unavailable(Exception):
    pass


def _authorizer(action, table, column, _db, source):
    if action == sqlite3.SQLITE_READ:
        if (table, column) == ("inbound", "text"):
            return sqlite3.SQLITE_DENY
        if (table, column) == ("message", "body") and source in (top_web_data.TOP_REPLIES_VIEW, top_web_data.TOP_OPERATOR_VIEW, top_web_data.WORKER_VIEW,
                                                                  top_web_data.NOTICE_VIEW, top_web_data.SESSIONS_VIEW):
            return sqlite3.SQLITE_OK
        if (table, column) in {("message", "body"), ("terminal_prompt", "text")} and source != top_web_data.PROMPT_LINKS_VIEW:
            return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


class Dashboard:
    def __init__(self, root: str | None, interval: int, writable: bool = False):
        self.root = root
        self.writable = writable
        self.refresh_after = max(15, interval)
        self.conn = None
        self.identity = None
        self.version = None
        self.processes = None
        self.revision = 0
        self.cache = {}

    def close(self):
        if self.conn is not None:
            self.conn.close()
        self.conn = self.identity = self.version = self.processes = None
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
            top_web_data.install_prompt_link_projection(self.conn)
            if self.writable:
                top_web_data.install_reply_projection(self.conn)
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
            processes = None
            if view in ("sessions", "work"):
                # Unrelated mail, events and receipts invalidate rows, not the process scan.
                if self.processes is None or time.monotonic() >= self.processes[0]:
                    self.processes = (time.monotonic() + self.refresh_after, agents.live_sessions())
                processes = self.processes[1]
            conn.execute("BEGIN")
            try:
                root = self.root or os.environ.get("STONER_ROOT") or store.get_setting(conn, "root", "") or str(store.default_root())
                views = top_web_data.views(conn, view, time.time(), str(Path(root).expanduser()), processes, writable=self.writable)
            finally:
                conn.rollback()
            self.revision += 1
            expires = self.processes[0] if processes is not None else time.monotonic() + self.refresh_after
            for name, data in views.items():
                self.cache[name] = expires, {**data, "revision": str(self.revision)}
            cached = self.cache[view]
        data = cached[1]
        return None if data["revision"] == since else data


    def linked(self, view: str, ref: str):
        conn = self._connection()
        conn.execute("BEGIN")
        try:
            if conn.execute("PRAGMA user_version").fetchone()[0] != store.SCHEMA_VERSION:
                raise Unavailable("schema")
            return top_web_data.linked_row(conn, view, ref, time.time(), self.writable)
        finally:
            conn.rollback()


def _assets(interval: int, lang: str, writable: bool):
    css = (ASSETS / "dashboard.css").read_text(encoding="utf-8")
    for name, _, dark, colors in palettes.PALETTES:
        named = {**dict(zip(palettes.KEYS, colors.split())), **palettes.inks(colors, dark)}
        variables = ";".join(f"--{key}:{color}" for key, color in named.items())
        css += f'\nhtml[data-palette="{palettes.slug(name)}"]{{{variables};color-scheme:{"dark" if dark else "light"}}}'
    html = (ASSETS / "dashboard.html").read_text(encoding="utf-8")
    html = html.replace("@WRITE@", str(writable).lower()).replace("@FAVICON@", digest.FAVICON)
    return {
        "/": ("text/html; charset=utf-8", html.replace("@INTERVAL@", str(interval)).replace("@LANG@", lang).encode()),
        "/dashboard.css": ("text/css; charset=utf-8", css.encode()),
        "/weekly-viewer.js": ("application/javascript; charset=utf-8", (ASSETS / "weekly-viewer.js").read_bytes()),
        "/conversation.js": ("application/javascript; charset=utf-8", (ASSETS / "conversation.js").read_bytes()),
        "/dispatcher.js": ("application/javascript; charset=utf-8", (ASSETS / "dispatcher.js").read_bytes()),
        "/dispatch-inbox.js": ("application/javascript; charset=utf-8", (ASSETS / "dispatch-inbox.js").read_bytes()),
        "/dispatch-history.js": ("application/javascript; charset=utf-8", (ASSETS / "dispatch-history.js").read_bytes()),
        "/side-pane.js": ("application/javascript; charset=utf-8", (ASSETS / "side-pane.js").read_bytes()),
        "/side-pane.css": ("text/css; charset=utf-8", (ASSETS / "side-pane.css").read_bytes()),
        "/board-answer.js": ("application/javascript; charset=utf-8", (ASSETS / "board-answer.js").read_bytes()),
        "/board-move.js": ("application/javascript; charset=utf-8", (ASSETS / "board-move.js").read_bytes()),
        "/board-words.js": ("application/javascript; charset=utf-8", (ASSETS / "board-words.js").read_bytes()),
        "/board-find.js": ("application/javascript; charset=utf-8", (ASSETS / "board-find.js").read_bytes()),
        "/board-glide.js": ("application/javascript; charset=utf-8", (ASSETS / "board-glide.js").read_bytes()),
        "/board-log.js": ("application/javascript; charset=utf-8", (ASSETS / "board-log.js").read_bytes()),
        "/board-about.js": ("application/javascript; charset=utf-8", (ASSETS / "board-about.js").read_bytes()),
        "/board-keys.js": ("application/javascript; charset=utf-8", (ASSETS / "board-keys.js").read_bytes()),
        "/board.js": ("application/javascript; charset=utf-8", (ASSETS / "board.js").read_bytes()),
        "/board.css": ("text/css; charset=utf-8", (ASSETS / "board.css").read_bytes()),
        "/dispatcher.css": ("text/css; charset=utf-8", (ASSETS / "dispatcher.css").read_bytes()),
        "/dashboard.js": ("application/javascript; charset=utf-8", (ASSETS / "dashboard.js").read_bytes()),
        "/clean.js": ("application/javascript; charset=utf-8", (ASSETS / "clean.js").read_bytes()),
        "/clean.css": ("text/css; charset=utf-8", (ASSETS / "clean.css").read_bytes()),
        # 문서 탭의 mermaid 다이어그램 (vendor/mermaid.VERSION: 버전·출처·무결성). mermaid 블록이 있는 문서에서만 불러옴
        "/vendor/mermaid.min.js": ("application/javascript; charset=utf-8", (ASSETS / "vendor/mermaid.min.js").read_bytes()),
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        # No access logs containing request headers or URLs.
        pass

    def _send(self, status, content_type=None, body=b"", *, viewer=False):
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if self.server.retiring:
            self.send_header("X-Stoner-Retired", "1")
        # mermaid 가 그린 SVG 는 안에 <style> 을 넣어서 인라인 스타일만 허용 (img·font·connect 는 그대로 막혀
        # 스타일로 밖에 내보낼 길은 없음). 스크립트는 여전히 'self' 만
        # img-src data: 는 팔레트 색 돌 파비콘 (data: SVG) 용
        sources = "script-src 'self'; style-src 'self' 'unsafe-inline'; img-src data:; "
        if viewer:
            sources = (f"script-src 'self' 'sha256-{top_web_report.SCRIPT_HASH}'; style-src 'unsafe-inline'; "
                       "frame-src 'self'; img-src data:; ")
        self.send_header("Content-Security-Policy", "default-src 'none'; " + sources +
                         "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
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

    def _has_token(self):
        tokens = self.headers.get_all("X-Stoner-Token") or []
        if len(tokens) != 1 or not tokens[0].isascii() or not secrets.compare_digest(tokens[0], self.server.token):
            return False
        self.server.seen(self.headers.get("X-Stoner-Page"))
        return True

    def _operator_key(self) -> str | None:
        keys = self.headers.get_all("X-Stoner-Operator") or []
        if len(keys) != 1 or not keys[0].isascii():
            return None
        return next((k for k in self.server.operators if secrets.compare_digest(keys[0], k)), None)

    def _connected(self) -> bool:
        """사용자로서 답할 수 있는 브라우저인지. 임시 Codex 창의 token 은 파일에 남지 않고 그 창에만 있음."""
        return bool(self.server.codex or self._operator_key())

    def _operator(self):
        # The token in the daemon's address file is not proof of an operator launch.
        if not self.server.dashboard.writable:
            self._json(405, {"error": "readonly"})
            return False
        if not self._operator_key():
            self._json(403, {"error": "operatorRequired"})
            return False
        return True

    def _operator_post(self, payload) -> tuple[int, dict]:
        """다른 브라우저 연결. claim 만 운영자 키 없이 받음 (대신 살아 있는 1회용 코드가 있어야 함)."""
        server, now = self.server, time.time()
        server.pairings = {c: exp for c, exp in server.pairings.items() if exp > now}
        if self.path == "/api/operator/pair":
            if len(server.pairings) >= PAIR_MAX:
                return 429, {"error": "pairingBusy"}
            code = secrets.token_urlsafe(24)
            server.pairings[code] = now + PAIR_TTL
            return 200, {"code": code, "expiresIn": PAIR_TTL}
        if self.path == "/api/operator/claim":
            code = payload.get("code") if isinstance(payload, dict) else None
            found = isinstance(code, str) and code.isascii() and next(
                (c for c in server.pairings if secrets.compare_digest(code, c)), None)
            if not found:
                return 403, {"error": "pairingInvalid"}
            del server.pairings[found]
            key = secrets.token_urlsafe(32)
            agent = self.headers.get("User-Agent") or ""
            server.operators[key] = {"id": secrets.token_hex(4), "created": now,
                                     "label": "".join(c for c in agent if c.isprintable())[:120]}
            return 200, {"operator": key}
        current = self._operator_key()
        if self.path == "/api/operator/revoke":
            target = payload.get("id") if isinstance(payload, dict) else None
            for key, info in list(server.operators.items()):
                if info["id"] == target:
                    del server.operators[key]
                    return 200, {"revoked": target, "self": key == current}
            return 404, {"error": "missing"}
        return 200, {"browsers": [{**info, "current": key == current} for key, info in server.operators.items()]}

    def _instance(self, *, stop=False):
        server = self.server
        if not server.managed:
            self._send(404)
            return
        if not self._has_token():
            self._send(401)
            return
        if stop and self.headers.get("X-Stoner-Retire") == "1":
            server.retire()
        elif stop:
            server.stopping = True
            # Close the listening socket before acknowledging stop; the accepted request stays open.
            server.socket.close()
        elif self.headers.get("X-Stoner-Retire") == "0":
            server.resume()
        self.send_response(204)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Stoner-Instance", "1")
        self.end_headers()

    def do_POST(self):
        server = self.server
        if (self.headers.get_all("Host") != [server.host]
                or self.headers.get_all("Origin") != [server.origin]
                or self.headers.get("Sec-Fetch-Site") == "cross-site"):
            self._json(403, {"error": "origin"})
            return
        if not self._has_token():
            self._json(401, {"error": "auth"})
            return
        if (self.path in ("/api/dispatcher", "/api/dispatcher/history", "/api/dispatcher/memo", "/api/pr-digest", "/api/board/order", TABS_CLOSE)
                or self.path.endswith("/input")) and not self._operator():
            return
        if self.path in OPERATOR_POSTS and self.path != "/api/operator/claim" and not self._operator():
            return
        if not server.codex and not TOKEN_POSTS.fullmatch(self.path) and not self._operator():
            return
        if self.path == INSTANCE:
            self._instance(stop=True)
            return
        # 리포트 발행은 DB 에 쓰지 않아 읽기 전용 대시보드에서도 받음
        report_publish = REPORT_PUBLISH.get(self.path)
        if not report_publish and not server.dashboard.writable:
            self._json(405, {"error": "readonly"})
            return
        if self.headers.get_content_type() != "application/json":
            self._json(415, {"error": "invalid"})
            return
        lengths = self.headers.get_all("Content-Length") or []
        if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit() or self.headers.get("Transfer-Encoding"):
            self._json(400, {"error": "invalid"})
            return
        if len(lengths[0]) > 5 or int(lengths[0]) > 32768:
            self._json(413, {"error": "invalid"})
            return
        request_id = self.headers.get("X-Stoner-Request")
        if request_id and not re.fullmatch(r"[a-f0-9-]{36}", request_id):
            self._json(400, {"error": "invalid"})
            return
        try:
            body = self.rfile.read(int(lengths[0]))
            if self.path == "/api/pr-digest":
                data = json.loads(body)
                repos = data.get("repos") if isinstance(data, dict) else None
                if not (request_id and isinstance(repos, list) and 1 <= len(repos) <= 10
                        and all(isinstance(r, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]*/[a-zA-Z0-9_.-]+", r)
                                for r in repos)):
                    self._json(400, {"error": "invalid"})
                    return
                if request_id != server.pr_request:
                    if server.pr_result.get("pending") or data.get("poll"):
                        self._json(409, {"error": "conflict"})
                        return
                    server.pr_request = request_id
                    server.pr_result = {"pending": True}
                    threading.Thread(target=server.load_prs, args=(repos,), daemon=True).start()
                self._json(200, server.pr_result)
                return
            if self.path == "/api/dispatcher/history":
                # Read-only search. Do not log search words in a URL or store results in saved_writes.
                from stoner import top_dispatch
                conn = server.dashboard._connection()
                if conn.execute("PRAGMA user_version").fetchone()[0] != store.SCHEMA_VERSION:
                    raise Unavailable("schema")
                conn.execute("BEGIN")
                try:
                    result = top_dispatch.history(conn, time.time(), json.loads(body))
                finally:
                    conn.rollback()
                self._json(200, result)
                return
            if self.path in OPERATOR_POSTS:  # 키·코드는 saved_writes 에 남기지 않음
                self._json(*self._operator_post(json.loads(body)))
                return
            if self.path == TABS_CLOSE:  # 끝난 탭 닫기 (운영자만): 닫기 직전에 기준을 다시 확인, saved_writes 에 안 남김
                self._json(200, finished_tabs_close(json.loads(body)))
                return
            # top_message.WRITER is not part of the message: a retry may differ in it.
            fingerprint = (self.path, hashlib.sha256(re.sub(rb',"(?:prompted|sure)":true', b"", body)).digest()) if request_id else None
            previous = server.saved_writes.get(request_id)
            if previous is not None:
                saved_fingerprint, result = previous
                if fingerprint != saved_fingerprint:
                    self._json(409, {"error": "conflict"})
                else:
                    self._json(200, result)
                return
            payload = json.loads(body)
            # Taking the work from its agent is a decision of the user, unlike the other changes of a task (TOKEN_POSTS).
            if self.path.startswith("/api/tasks/") and isinstance(payload, dict) and "release" in payload and not self._connected():
                self._json(403, {"error": "operatorRequired"})
                return
            if report_publish:
                result = getattr(server, report_publish).start(payload)
            elif self.path.endswith("/input") and request_id:
                result = server.submit_input(request_id, fingerprint, payload)
                if result is None:
                    self._json(202, {"input": "pending"})
                    return
            elif self.path == "/api/codex" and server.codex:
                result = server.codex.post(payload)
            elif self.path in CLEAN_POSTS:  # 정리(AI): 미리보기 시작·고른 것 적용 (쓰기 모드만)
                result = top_clean.web(self.path, payload, server.dashboard.root)
            else:
                result = top_web_write.save(self.path, payload, request_id=request_id)
        except Unavailable as exc:
            self._json(503, {"error": str(exc)})
        except (ValueError, OverflowError, RecursionError):
            self._json(400, {"error": "invalid"})
        except top_web_write.Rejected as exc:
            self._json(exc.status, {"error": exc.code, **({"detail": exc.detail} if exc.detail else {})})
        except sqlite3.Error as exc:
            cause = getattr(exc, "sqlite_errorcode", 0) & 0xff
            if cause in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_PERM):
                self._json(403, {"error": "writeDenied"})
            elif cause in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                self._json(503, {"error": "writeBusy"})
            else:
                self._json(503, {"error": "saveFailed"})
        except PermissionError:
            self._json(403, {"error": "writeDenied"})
        except OSError:
            self._json(503, {"error": "saveFailed"})
        else:
            if request_id:
                server.saved_writes[request_id] = (fingerprint, result)
                if len(server.saved_writes) > 100:
                    server.saved_writes.pop(next(iter(server.saved_writes)))
            server.dashboard.cache.clear()
            self._json(200, result)

    def _run_request(self, run_id: str) -> None:
        """기다리는 실행 요청의 내용 (top_run.view). 답할 수 있는 브라우저에서만."""
        server = self.server
        if not self._has_token():
            self._send(401)
            return
        if not server.dashboard.writable:
            self._send(405)
            return
        if not self._connected():
            self._json(403, {"error": "operatorRequired"})
            return
        from stoner import top_run
        try:
            with closing(store.connect_readonly(timeout=0.2)) as conn, i18n.using_language(top_web_data.language(conn)):
                result = top_run.view(conn, run_id, time.time())
        except (sqlite3.Error, OSError):
            self._json(503, {"error": "unavailable"})
        else:
            self._json(200, result) if result else self._json(404, {"error": "missingRow"})

    def _tab_screen(self, sid: str) -> None:
        """그 세션 탭 화면 그대로 (tabscreen.view). 키를 넣을 수 있는 쓰기 모드에서만."""
        server = self.server
        if not self._has_token():
            self._send(401)
            return
        if not server.dashboard.writable:
            self._send(405)
            return
        if not self._connected():  # 가림 규칙이 못 잡는 비밀값도 화면에는 그대로 있음
            self._json(403, {"error": "operatorRequired"})
            return
        try:
            # 화면 읽기는 터미널 조회 표(세션 pid 등)를 봄 → 화면용 연결(읽기 표 제한)이 아니라 따로 읽기 전용 연결
            with closing(store.connect_readonly(timeout=0.2)) as conn:
                if conn.execute("SELECT 1 FROM agent_session WHERE session_id = ? AND ended_at IS NULL AND continued_in IS NULL",
                                (sid,)).fetchone() is None:
                    self._send(404)
                    return
                wait = conn.execute("SELECT w.since,w.reason FROM session_wait w JOIN agent_session s USING(session_id) "
                                    "WHERE w.session_id=? AND w.reason IN ('permission','question') AND w.cleared_at IS NULL "
                                    "AND s.agent='codex' AND s.continued_in IS NULL", (sid,)).fetchone()
                result = tabscreen.view(conn, sid)
                if wait and result.get("screen", "").strip():
                    result["waitSince"] = wait[0]
                    # A redacted prompt cannot establish the complete scope. Keep the masked original.
                    if wait[1] == "permission" and result.get("hash") == tabscreen.fingerprint(result["screen"]):
                        if detail := tabscreen.codex_approval(result["screen"]):
                            result["approval"] = detail
        except (sqlite3.Error, OSError):
            self._json(503, {"error": "unavailable"})
        else:
            self._json(200, result)

    def do_GET(self):
        server = self.server
        origins = self.headers.get_all("Origin")
        if (self.headers.get_all("Host") != [server.host]
                or (origins is not None and origins != [server.origin])):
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
        # A link from another site may open the public shell. The API still requires a same-origin request and a token.
        if self.headers.get("Sec-Fetch-Site") == "cross-site" and not (
            url.path == "/" and self.headers.get("Sec-Fetch-Mode") == "navigate"
        ):
            self._send(403)
            return
        if url.path == INSTANCE:
            self._instance()
            return
        if url.path in server.assets:
            self._send(200, *server.assets[url.path])
            return
        if re.fullmatch(rf"/reports/({top_web_report.REPORT_ID}|{top_web_report.RECEIPT_ID})", url.path):
            self._send(200, "text/html; charset=utf-8", b'''<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>stoner report</title><script src="/weekly-viewer.js" defer></script></head>
<body style="margin:0"><p id="report-status" role="status"></p>
<iframe title="stoner report" sandbox="allow-scripts allow-popups allow-popups-to-escape-sandbox"
        style="width:100%;height:100dvh;border:0" hidden></iframe></body></html>''', viewer=True)
            return
        view = url.path.removeprefix("/api/")
        screen = re.fullmatch(r"/api/sessions/([A-Za-z0-9_-]{1,128})/screen", url.path)
        if screen:
            self._tab_screen(screen[1])
            return
        if run := re.fullmatch(r"/api/runs/([0-9a-f]{6})", url.path):
            self._run_request(run[1])
            return
        timeline = re.fullmatch(r"/api/sessions/([A-Za-z0-9_-]{1,128})/timeline", url.path)
        history = re.fullmatch(r"/api/sessions/([A-Za-z0-9_-]{1,128})/conversation", url.path)
        message = re.fullmatch(r"/api/messages/([A-Za-z0-9_-]{1,64})", url.path)
        linked = re.fullmatch(r"/api/linked/(tasks|sessions|work|memos)/([^/]{1,1500})", url.path)
        reports = REPORT_LISTS.get(url.path)
        clean = url.path == "/api/clean"
        finished = url.path == TABS_DONE
        document = (re.fullmatch(rf"/api/report/(weekly)/({top_web_report.REPORT_ID})\.html", url.path)
                    or re.fullmatch(rf"/api/report/(receipt)/({top_web_report.RECEIPT_ID})\.html", url.path))
        if not (history or timeline or message or url.path == "/api/dispatcher" or linked or reports or clean or finished or document or url.path == "/api/recipients"
                or (url.path.startswith("/api/") and view in top_web_data.VIEWS)):
            self._send(404)
            return
        if not self._has_token():
            self._send(401)
            return
        if (url.path == "/api/dispatcher" or timeline or message or finished or (linked and linked[1] == "memos")) and not self._operator():
            return
        if finished:
            try:
                self._json(200, finished_tabs())
            except (sqlite3.Error, OSError):
                self._json(503, {"error": "unavailable"})
            return
        if history or timeline or message:
            if not server.dashboard.writable:
                self._send(405)
                return
            try:
                conn = server.dashboard._connection()
                if conn.execute("PRAGMA user_version").fetchone()[0] != store.SCHEMA_VERSION:
                    raise Unavailable("schema")
                if message:
                    from stoner import top_history
                    self._json(200, top_history.message_text(conn, message[1]))
                elif timeline:
                    from stoner import top_history
                    if url.query and not re.fullmatch(r"task=[1-9][0-9]{0,17}", url.query):
                        self._json(400, {"error": "invalid"})
                        return
                    task = int(url.query[5:]) if url.query else None
                    self._json(200, top_history.timeline(conn, timeline[1], time.time(), task=task))
                else:
                    self._json(200, top_web_data.conversation(conn, history[1], time.time()))
            except top_web_write.Rejected as exc:
                self._json(exc.status, {"error": exc.code})
            except (Unavailable, sqlite3.Error, OSError):
                self._json(503, {"error": "unavailable"})
            return
        if clean:
            self._json(200, top_clean.web_state())
            return
        if reports or document:
            try:
                if reports:
                    jobs = getattr(server, reports)
                    self._json(200, {"job": jobs.status(), "reports": jobs.history()})
                else:
                    jobs = getattr(server, f"{document[1]}_report")
                    self._send(200, "text/plain; charset=utf-8", jobs.document(document[2]))
            except FileNotFoundError:
                self._json(404, {"error": "reportMissing"})
            except OSError:
                self._json(503, {"error": "unavailable"})
            return
        if url.path == "/api/recipients":
            if not server.dashboard.writable:
                self._send(405)
                return
            try:
                rows = top_web_data.recipients(server.dashboard._connection(), agents.live_sessions())
            except (Unavailable, sqlite3.Error, OSError):
                self._json(503, {"error": "unavailable"})
            else:
                self._json(200, {"rows": rows})
            return
        if linked:
            try:
                row = server.dashboard.linked(linked[1], unquote(linked[2]))
            except Unavailable as exc:
                self._json(503, {"error": str(exc)})
            except (sqlite3.Error, OSError):
                self._json(503, {"error": "unavailable"})
            else:
                if row is None:
                    self._send(404)
                else:
                    self._json(200, row if self._connected() else top_web_data.unanswerable(row))
            return
        try:
            since = parse_qs(url.query, max_num_fields=1).get("since", [""])[0]
        except ValueError:
            self._send(400)
            return
        try:
            snapshot = server.snapshot(view, since)
            if view == "board" and snapshot is not None and self._operator_key():
                from stoner import top_history
                conn = server.dashboard._connection()
                snapshot = {**snapshot, "cards": top_history.with_board_questions(conn, snapshot["cards"]), "given": top_history.given(conn, time.time())}
            elif view == "messages" and snapshot is not None and self._operator_key():
                from stoner import top_history
                snapshot = {**snapshot, "rows": top_history.with_message_previews(server.dashboard._connection(), snapshot["rows"])}
            elif view in ("tasks", "responses") and snapshot is not None and self._operator_key():
                # Never mutate the cached rows shared with token-only clients.
                from stoner import top_history
                conn, rows = server.dashboard._connection(), snapshot["rows"]
                snapshot = {**snapshot, "rows": top_history.with_reasons(conn, top_history.with_questions(conn, view, rows))}
                if snapshot.get("answered"):
                    snapshot["answered"] = top_history.with_said(conn, snapshot["answered"])
                if view == "tasks":
                    from stoner import news
                    if news.enabled(conn):
                        snapshot["news"] = news.inbox(conn)
                        snapshot["newsCounts"] = news.counts(conn)
                    snapshot["previews"] = top_history.task_previews(conn, rows)
        except Unavailable as e:
            self._json(503, {"error": str(e)})
        except (sqlite3.Error, OSError):
            self._json(503, {"error": "unavailable"})
        else:
            if snapshot is None:
                self._send(204)
            elif view == "dispatcher":
                # Scope this tab's drafts to its paired browser, outside the shared dashboard cache.
                self._json(200, {**snapshot, "browserId": server.operators[self._operator_key()]["id"]})
            else:
                self._json(200, snapshot if self._connected() else top_web_data.unanswerable(snapshot))


class Server(HTTPServer):
    # A browser requests several assets at once. Keep DB writes serialized while multiple tabs load.
    request_queue_size = 64
    input_workers = 4

    def submit_input(self, key, fingerprint, payload):
        """A slow agent CLI must not block other conversations. Repeated polls join the same submission."""
        if key not in self.pending_inputs:
            if len(self.pending_inputs) >= self.input_workers:
                finished = next((k for k, (_, f) in self.pending_inputs.items() if f.done()), None)
                if finished is None:
                    raise top_web_write.Rejected(503, "writeBusy")
                del self.pending_inputs[finished]
            job = self.input_pool.submit(top_web_write.save, fingerprint[0], payload, request_id=key)
            self.pending_inputs[key] = fingerprint, job
            wait([job], timeout=0.1)
        original, job = self.pending_inputs[key]
        if original != fingerprint:
            raise top_web_write.Rejected(409, "conflict")
        if not job.done():
            return None
        del self.pending_inputs[key]
        return job.result()

    def load_prs(self, repos):
        from stoner import pr_digest
        from datetime import datetime
        try:
            groups = pr_digest.fetch(repos)
            today = datetime.now(pr_digest.KST).date()

            def age(stamp):
                return (today - datetime.fromisoformat(stamp).astimezone(pr_digest.KST).date()).days

            self.pr_result = {"groups": [[
                {"repo": repo, "number": pr["number"], "title": pr["title"],
                 "author": (pr.get("author") or {}).get("login", ""), "days": age(pr["updatedAt"]),
                 "added": pr["additions"], "removed": pr["deletions"], "last": age(last) if last else None}
                for repo, pr, last in sorted(rows, key=lambda item: item[1]["updatedAt"])
            ] for rows in groups]}
        except (Exception, SystemExit):
            self.pr_result = {"error": "github"}

    def __init__(self, root: str | None, interval: int, lang: str = "ko", *, writable: bool = False):
        self.assets = _assets(interval, lang, writable)
        self.dashboard = Dashboard(root, interval, writable)
        self.token = secrets.token_urlsafe(32)
        self.operator = secrets.token_urlsafe(32) if writable else None
        self.pr_request = None
        self.pr_result = {}
        # 운영자 키 → 브라우저 정보. 처음 띄운 브라우저 키(operator)도 여기 있어서 같이 폐기할 수 있음
        self.operators = {self.operator: {"id": secrets.token_hex(4), "created": time.time(), "label": "launch"}} \
            if writable else {}
        self.pairings: dict[str, float] = {}
        self.saved_writes = {}
        self.input_pool = ThreadPoolExecutor(max_workers=self.input_workers, thread_name_prefix="top-input")
        self.pending_inputs = {}
        self.codex = None
        self.managed = self.stopping = self.retiring = False
        self.pages: dict[str, float] = {}  # 화면 → 이때까지 기다림 (monotonic)
        self.page_keep = max(PAGE_KEEP, interval + PAGE_KEEP / 2)
        self.weekly_report = top_web_report.WeeklyReport(store.data_dir() / "reports" / "web-weekly")
        self.receipt_report = top_web_report.ReceiptReport(store.data_dir() / "reports" / "web-receipt")
        super().__init__((LOOPBACK, 0), Handler)
        self.host = f"{LOOPBACK}:{self.server_port}"
        self.origin = f"http://{self.host}"

    def seen(self, page: str | None) -> None:
        """요청을 보낸 화면. draft: 보내지 않은 글이 있음, closed: 닫히거나 새로 고치는 중 (다시 읽을 동안은 기다림)."""
        if not (found := PAGE.fullmatch(page or "")):
            return
        name, state = found.groups()
        self.pages[name] = time.monotonic() + (DRAFT_KEEP if state == "draft" else
                                               PAGE_KEEP if state == "closed" else self.page_keep)
        if len(self.pages) > 100:
            del self.pages[min(self.pages, key=self.pages.get)]

    def retire(self) -> None:
        """새 버전이 떴음: 새 화면을 쓰라고 알리고, 쓰던 글과 만들던 리포트가 끝나면 스스로 끝남."""
        if not self.retiring:
            self.retiring, self.timeout = True, RETIRE_CHECK
            self.retire_after = time.monotonic() + self.page_keep

    def resume(self) -> None:
        """같은 버전을 다시 열었음 (이전 버전으로 되돌린 경우): 계속 씀."""
        self.retiring, self.timeout = False, None

    def finished(self) -> bool:
        if self.stopping or not self.retiring:
            return self.stopping
        now = time.monotonic()
        working = self.pr_result.get("pending") or any(
            job.future is not None and not job.future.done() for job in (self.weekly_report, self.receipt_report))
        return not working and now >= self.retire_after and all(until <= now for until in self.pages.values())

    def snapshot(self, view, since):
        owner = self.codex
        if not (owner and self.dashboard.writable and view in ("tasks", "sessions", "responses", "board")):
            return self.dashboard.get(view, since)
        data = self.dashboard.get(view, "")
        revision = f"{data['revision']}.{owner.revision}"
        if revision == since:
            return None
        if view == "board":
            from stoner import top_board
            threads = [thread for thread in owner.overlay("sessions", data["lang"]) if owner.pending or not owner.closed]
            same = f"session:{owner.thread}"
            known = next((card for card in data["cards"] if threads and card["id"] == same), None)
            cards = [top_board.managed(owner.overlay("responses", data["lang"]) if owner.pending else [], thread, known)
                     for thread in threads]
            return {**data, "revision": revision, "cards": cards + [card for card in data["cards"] if card is not known],
                    "responseCount": data["responseCount"] + len(owner.pending)}
        rows = [row for row in data["rows"] if view != "sessions" or row["id"] != owner.thread]
        return {**data, "revision": revision, "rows": owner.overlay(view, data["lang"]) + rows,
                "responseCount": data.get("responseCount", 0) + len(owner.pending)}

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(2)
        return sock, address

    def server_close(self):
        super().server_close()
        self.input_pool.shutdown(wait=False, cancel_futures=True)
        self.dashboard.close()


def open_browser(url: str) -> bool:
    import webbrowser

    try:
        return webbrowser.open(url)
    except (OSError, webbrowser.Error):
        return False


def responses_once(root: str | None, cols: int) -> None:
    """Agent-safe status. Never open a dashboard, project a command, or pull a terminal screen."""
    from stoner import top
    try:
        with closing(Dashboard(root, 5)) as dashboard:
            data = dashboard.get("responses", "")
    except (Unavailable, sqlite3.Error, OSError):
        raise SystemExit(t("웹 대시보드에 연결할 수 없음")) from None
    label = "Needs you" if data["lang"] == "en" else "내 응답"
    print(top.fit(f"{label} · {len(data['rows'])}", cols))
    for row in data["rows"]:
        kind, title, name, age = row["cells"]
        fields = [kind, name or row["sessionIdShort"], age]
        if not row.get("titleFromQuestion"):
            fields.append(title)
        text = " · ".join(dict.fromkeys(filter(None, fields)))
        print(top.fit("".join(c if c.isprintable() else " " for c in text), cols))


def run(root: str | None, interval: int, *, writable: bool = False, responses: bool = False) -> None:
    from stoner import guard_exception, top_web_daemon

    # 쓰기 모드 주소(토큰)는 확인창 키 입력·위험 작업 허용까지 하므로 '이 컴퓨터 앞 사용자' 만 받음: 에이전트 세션 셸에서
    # 열면 그 에이전트가 자기 확인창에 웹으로 답할 수 있음 → 보기 전용만 (표지 변수 이름만 알림, 값은 안 봄)
    if writable and (markers := guard_exception.agent_markers()):
        raise SystemExit(t("쓰기 모드 웹은 에이전트 세션에서 열 수 없음 ({names}) — 직접 연 터미널에서 실행하거나 --read-only",
                           names=", ".join(markers)))
    try:
        url, options_changed = top_web_daemon.start(root, interval, writable)
    except (OSError, http.client.HTTPException):
        raise SystemExit(t("웹 서버를 열 수 없음")) from None
    if responses:
        url = url.replace("/#", "/?view=responses#", 1)
    # Keep the operator credential out of normal terminal transcripts.
    public_url = url.rsplit(".", 1)[0] if "." in url.partition("#")[2] else url
    print(t("웹 열기: {url}", url=public_url), flush=True)
    print(t("종료: stoner top --web-stop"), flush=True)
    if options_changed:
        print(t("실행 중인 대시보드의 옵션을 사용합니다. 옵션을 바꾸려면 종료 후 다시 여세요"), flush=True)
    if not open_browser(url):
        if url != public_url:
            print(t("웹 열기: {url}", url=url), flush=True)
        print(t("브라우저를 자동으로 열지 못했습니다. 위 주소를 열어 주세요"))
    replaced, unknown = top_web_daemon.retire_replaced(writable)
    if replaced:
        print(t("업데이트 전 대시보드 {n}개는 쓰던 글이 없으면 곧 스스로 꺼짐. 다른 브라우저는 새 창의 더보기 → 다른 브라우저 연결에서 다시 연결",
                n=replaced), flush=True)
    if unknown:
        print(t("어느 코드로 열었는지 알 수 없는 대시보드 {n}개가 떠 있음. 필요 없으면 stoner top --web-stop 뒤 다시 열기 (이 DB 의 대시보드가 모두 꺼짐)",
                n=unknown), flush=True)


def stop() -> None:
    from stoner import top_web_daemon

    try:
        stopped = top_web_daemon.stop()
    except (OSError, http.client.HTTPException):
        raise SystemExit(t("웹 대시보드에 연결할 수 없음")) from None
    print(t("웹 대시보드 종료") if stopped else t("실행 중인 웹 대시보드 없음"))
