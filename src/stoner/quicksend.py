"""listen 관리 흐름이 회차 사이에 쉬는 동안, 새로 저장된 채널 글과 승인 요청·권한 확인을 바로 보냄.
전에는 다음 회차를 기다려 답장이 저장된 뒤 최대 3초 넘게 늦었음 (2026-12-24 실측: 기다림 중간 0.9초, 최대 2.9초).

- 관리 스레드에서만 돌고 보내기는 회차와 같은 함수 (ingress.flush_outbound·run_flush·remote_flush) → 두 스레드가 같은 글을 보내지 않음
- 쉬는 비용: 0.2초마다 PRAGMA data_version 하나. 다른 연결이 커밋해 값이 바뀐 때만 새 행이 있는지 봄
- 처음 보내는 것만. 못 보낸 글이 하나라도 다시 보내기를 기다리면 나서지 않고 회차에 맡김
  → 채널이 막혔을 때 다시 부르는 간격이 전보다 짧아지지 않고, 뒤에 온 글이 앞 글을 앞지르지 않음
- 메시지와 첨부·버튼은 한 트랜잭션에 저장돼야 함 (따로 커밋하면 글만 먼저 나감)
- 쉬는 시간의 끝은 실패했을 때 한 번만 늦춰짐 → 글이 계속 와도 세션 감시·권한 확인 회차는 제때 돎"""
import sqlite3
import threading
import time

from stoner import ingress

CHECK_SEC = 0.2


class QuickSend:
    def __init__(self, conn: sqlite3.Connection, ch, log=None):
        self.conn, self.ch, self.log = conn, ch, log or ingress._log
        self.version: int | None = None  # 마지막으로 본 data_version. None = 다음에 꼭 봄 (이 연결의 커밋은 값을 안 바꿈)
        self.row = 0                     # 이미 본 마지막 메시지 행
        self.runs: set[str] = set()      # 이미 본 실행 요청. 한 요청으로는 한 번만 나섬
        self.asks: set[str] = set()      # 이미 본 권한 확인·질문. 세션 화면을 읽을 수 있어 한 건에 한 번만

    def rest(self, wake: threading.Event, seconds: float) -> None:
        """wake 가 켜지거나 seconds 가 지날 때까지 쉼."""
        end, self.version, usable = time.monotonic() + seconds, None, True
        while True:
            if usable:
                try:
                    if self._send(end):
                        end = time.monotonic() + seconds  # 방금 실패한 글을 회차가 곧바로 다시 보내지 않게
                except Exception as e:  # DB 잠김 등: 이번에는 그냥 쉬고 회차에 맡김
                    from stoner import incident
                    incident.record_exc("listen-quicksend")
                    self.log(f"quick send error: {type(e).__name__}: {e}")
                    usable = False
            left = end - time.monotonic()
            if left <= 0 or wake.wait(min(CHECK_SEC, left)):
                return

    def _send(self, until: float) -> bool:
        """새 글·요청이 있으면 보냄. 못 보낸 것이 생겼으면 True."""
        version = self.conn.execute("PRAGMA data_version").fetchone()[0]
        if version == self.version:
            return False
        ingress._check_transport(self.conn, self.ch)
        self.version = version
        failed = False
        if self._new_ask():
            self.version = None
            ingress.remote_flush(self.conn, self.ch, time.time(), self.log)
        if self._new_run():
            self.version = None
            ingress.run_flush(self.conn, self.ch, time.time(), self.log)
            failed = any(attempts for _, attempts in self._requested())
        if self._new_mail() and not self._retrying():
            self.version = None
            ingress.flush_outbound(self.conn, self.ch, time.time(), self.log, until=until)
            failed = self._retrying() or failed
        return failed

    def _last_row(self) -> int:
        return self.conn.execute("SELECT max(rowid) FROM message").fetchone()[0] or 0

    def _new_mail(self) -> bool:
        seen, self.row = self.row, self._last_row()
        return self.row > seen and self.conn.execute(
            "SELECT 1 FROM message WHERE rowid > ? AND to_type = 'channel' AND to_value = ? LIMIT 1",
            (seen, self.ch.name)).fetchone() is not None

    def _retrying(self) -> bool:
        return any(row[4] for row in ingress.outbound_due(self.conn, self.ch.name, time.time()))

    def _requested(self) -> list[tuple[str, int]]:
        return self.conn.execute("SELECT id, attempts FROM user_run WHERE state = 'requested'").fetchall()

    def _new_ask(self) -> bool:
        seen, self.asks = self.asks, {r[0] for r in self.conn.execute("SELECT token FROM remote_ask WHERE state = 'queued'")}
        return bool(self.asks - seen)

    def _new_run(self) -> bool:
        rows = self._requested()
        seen, self.runs = self.runs, {i for i, _ in rows}
        return bool(self.runs - seen) and not any(attempts for _, attempts in rows)
