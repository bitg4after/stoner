"""listen 멈춤 감지 (stoner watchdog 회차에서).

2026-12-10 00:48~01:09: listen 프로세스는 살아 있는데 받기 루프가 21분 돌지 않아 텔레그램 수신이 끊겼음 (launchd KeepAlive 는
프로세스가 살아 있으면 손대지 않음). listen 은 받기 루프를 한 바퀴 돌 때마다 listen.beat 의 시각을 갱신하고, 감시기는 그 시각이
STALL_SEC 넘게 멈췄으면 멈춘 자리의 스택을 남기게(SIGUSR1 → faulthandler) 한 뒤 launchctl kickstart -k 로 다시 띄우고 알림.
한 바퀴는 long poll(25초) + 실패 시 대기(최대 60초)라 정상이면 90초를 넘지 않음. 맥이 자다 깬 직후·listen 이 막 뜬 직후는 빼고,
RESTART_GAP_SEC 안에 다시 띄우지 않음 (원인이 계속되면 알림만 반복되지 않게)."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from stoner import i18n, install, store

STALL_SEC = 180
RESTART_GAP_SEC = 600
RESTARTED_KEY = "listen_stall_restart_at"

_EN = {
    "⚠️ stoner listen 이 {min}분째 받기를 멈춤 (pid {pid}) → 다시 시작함. 멈춘 자리 스택은 listen.log":
        "⚠️ stoner listen stopped receiving {min} min ago (pid {pid}) → restarted. Stack of where it hung is in listen.log",
    "⚠️ stoner listen 이 {min}분째 받기를 멈춤 (pid {pid}) → 다시 시작 실패: {err}":
        "⚠️ stoner listen stopped receiving {min} min ago (pid {pid}) → restart failed: {err}",
}
t = i18n.translator(_EN)


def beat_path() -> Path:
    return store.db_path().parent / "listen.beat"  # listen.lock 옆 (DB 하나에 listen 하나)


def beat() -> None:
    """listen 받기 루프 한 바퀴마다. 실패해도 listen 은 그대로."""
    path = beat_path()
    try:
        path.touch(mode=0o600)
        os.utime(path)
    except OSError:
        pass


def _listen() -> tuple[int, float] | None:
    """살아 있는 listen 의 (pid, 시작 시각). 모르면 None."""
    try:
        pid = int((store.db_path().parent / "listen.lock").read_text().strip())
    except (OSError, ValueError):
        return None
    if not store._alive(pid):
        return None
    try:
        record = json.loads(install.listen_code_path().read_text())
        started = float(record["started"]) if record.get("pid") == pid else 0.0
    except (OSError, ValueError, KeyError, TypeError):
        started = 0.0
    return pid, started


def check(conn, now: float, resumed: float, notify) -> str:
    """한 회차: ok | skip | wait | restarted | failed. notify(text) 로 알림."""
    if sys.platform != "darwin" or not install.listen_plist_path().exists():
        return "skip"
    try:
        last = beat_path().stat().st_mtime
    except OSError:
        return "skip"  # 이 확인 전 코드로 뜬 listen
    running = _listen()
    if running is None:
        return "skip"  # 내려가 있으면 launchd KeepAlive 몫
    pid, started = running
    if now - max(last, started, resumed) < STALL_SEC:
        if now - last < STALL_SEC:
            from stoner import news
            news.check_health(conn, now, max(started, resumed))
        return "ok"
    if now - float(store.get_setting(conn, RESTARTED_KEY, "0") or 0) < RESTART_GAP_SEC:
        return "wait"
    with conn:
        store.set_setting(conn, RESTARTED_KEY, repr(now))
    try:
        os.kill(pid, signal.SIGUSR1)  # listen 의 faulthandler 가 모든 스레드 스택을 listen.log 에 남김
        time.sleep(1)
    except OSError:
        pass
    r = subprocess.run(["/bin/launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{install.LISTEN_LABEL}"],
                       capture_output=True, text=True)
    minutes = max(1, int((now - last) // 60))
    if r.returncode == 0:
        notify(t("⚠️ stoner listen 이 {min}분째 받기를 멈춤 (pid {pid}) → 다시 시작함. 멈춘 자리 스택은 listen.log",
                 min=minutes, pid=pid))
        return "restarted"
    notify(t("⚠️ stoner listen 이 {min}분째 받기를 멈춤 (pid {pid}) → 다시 시작 실패: {err}",
             min=minutes, pid=pid, err=(r.stderr or "").strip() or r.returncode))
    return "failed"
