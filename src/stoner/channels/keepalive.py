"""HTTP 연결 재사용 (의존성 없이 http.client). 호출마다 새로 연결하면 TLS 협상에만 약 0.55초가 들어,
글을 여러 개 올리는 listen 회차가 몇 초씩 걸렸음 (2026-12-23 실측: 새 연결 약 0.83초, 재사용 약 0.27초).

- 연결은 스레드마다 따로 → 요청과 응답이 다른 스레드와 섞이지 않음
- 쉬는 동안 서버가 닫았거나 오래 쉰 연결은 쓰지 않고 새로 연결 (벽시계라 잠자기 시간도 셈). 망이 바뀌어 소리 없이 끊긴 연결은
  미리 알 수 없고 제한 시간을 다 기다린 뒤 실패하므로, 다시 보낼 수 없는 글은 SEND_IDLE 초까지만 이어 씀 (연달아 보내는 회차용)
- 믿는 인증서 묶음(trust)이 바뀌면 이어 쓰지 않음
- 다시 보내기는 재사용한 연결에서 한 번만, 서버가 요청을 처리했을 리 없을 때만:
  요청을 다 보내기 전에 끊김 → 어떤 요청이든 · 다 보낸 뒤 응답 없이 끊김 → repeatable(여러 번 해도 같은 조회)만.
  그 밖은 처리됐는지 알 수 없으므로 그대로 실패로 올림 (여기서 다시 보내면 같은 글이 두 번 갈 수 있음).
  시간 초과는 보내는 중이었어도 다시 하지 않음 (기다리는 시간이 두 배가 됨)"""
import http.client
import io
import select
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

IDLE = 30.0
SEND_IDLE = 5.0


def _proxied(url: urllib.parse.SplitResult) -> bool:
    return bool(urllib.request.getproxies().get(url.scheme)) and not urllib.request.proxy_bypass(url.hostname or "")


def _quiet(sock) -> bool:
    """쉬는 연결이 그대로인지. 읽을 것이 있으면 서버가 닫았거나 짝이 안 맞는 응답 → 쓰지 않음."""
    if getattr(sock, "pending", int)():  # TLS 가 이미 풀어 둔 바이트는 poll 에 안 보임
        return False
    if hasattr(select, "poll"):
        poll = select.poll()
        poll.register(sock, select.POLLIN)
        return not poll.poll(0)
    return not select.select([sock], [], [], 0)[0]


class Connections:
    def __init__(self):
        self._local = threading.local()

    def _take(self, key, idle: float):
        """이 스레드가 남겨 둔 연결. 쓸 수 없으면 닫고 None."""
        held, self._local.held = getattr(self._local, "held", None), None
        if not held:
            return None
        conn, held_key, used_at = held
        if held_key == key and conn.sock is not None and 0 <= time.time() - used_at < idle and _quiet(conn.sock):
            return conn
        conn.close()
        return None

    def urlopen(self, req: urllib.request.Request, timeout: float, context=lambda: None, repeatable: bool = False,
                trust=None) -> io.BytesIO:
        """응답 본문. 2xx 가 아니면 HTTPError, 연결 실패면 URLError, 응답을 못 받으면 OSError·HTTPException (urllib 과 같음).
        context: 새로 연결할 때만 부르는 TLS 설정 함수. trust: 그 설정이 믿는 것 (연결할 때와 다르면 새로 연결)."""
        url = urllib.parse.urlsplit(req.full_url)
        if _proxied(url):  # 프록시는 urllib 이 처리 (재사용 안 함)
            with urllib.request.urlopen(req, timeout=timeout, context=context()) as resp:
                return io.BytesIO(resp.read())
        key = (url.scheme, url.netloc, trust)
        conn = self._take(key, IDLE if repeatable else SEND_IDLE)
        if conn:
            conn.sock.settimeout(timeout)
            try:
                return self._send(conn, key, req, url)
            except _NotSent:
                pass
            except (ConnectionError, ssl.SSLEOFError):  # 다 보낸 뒤 응답 없이 끊김
                if not repeatable:
                    raise
        if url.scheme == "https":
            conn = http.client.HTTPSConnection(url.netloc, timeout=timeout, context=context())
        else:
            conn = http.client.HTTPConnection(url.netloc, timeout=timeout)
        try:
            return self._send(conn, key, req, url)
        except _NotSent as e:
            raise urllib.error.URLError(e.__cause__) from None

    def _send(self, conn, key, req, url) -> io.BytesIO:
        done = False
        try:
            try:
                conn.request(req.get_method(), urllib.parse.urlunsplit(("", "", url.path or "/", url.query, "")),
                             body=req.data, headers=dict(req.header_items()))
            except TimeoutError as e:
                raise urllib.error.URLError(e) from None
            except OSError as e:
                raise _NotSent from e
            resp = conn.getresponse()
            body = resp.read()
            done = resp.status >= 200 and not resp.will_close  # 1xx 뒤에는 진짜 응답이 더 옴
        finally:
            if done:
                self._local.held = conn, key, time.time()
            else:
                conn.close()
        if not 200 <= resp.status < 300:
            raise urllib.error.HTTPError(req.full_url, resp.status, resp.reason, resp.headers, io.BytesIO(body))
        return io.BytesIO(body)


class _NotSent(Exception):
    """요청을 다 보내지 못함 (서버가 처리했을 리 없음)."""
