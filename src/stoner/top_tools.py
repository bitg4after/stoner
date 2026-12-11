"""stoner top 의 도구: listen 다시 시작·doctor 점검·AI 진단."""
import contextlib
import io
import os
import subprocess
import threading
from collections import deque

from stoner import i18n, incident, ingress, install, setup, store
from stoner.proc import command_args

COMMAND = "doctor_command"
LOG_LINES = 80
TIMEOUT = 300
_EN = {
    "doctor_command 가 승인한 값과 다름 → 실행 안 함. 확인: 터미널에서 stoner config approve doctor_command":
        "doctor_command differs from the approved value → not run. Check: stoner config approve doctor_command in a terminal",
    "AI 진단 시간 초과 ({n}초)": "AI diagnosis timed out ({n}s)",
    "AI 진단 실행 실패: {err}": "AI diagnosis failed to start: {err}",
    "AI 진단 실패 (종료 코드 {code}): {err}": "AI diagnosis failed (exit {code}): {err}",
    "마지막 {n}줄": "last {n} lines",
}
t = i18n.translator(_EN)
PROMPT = {
    "ko": "아래는 stoner(에이전트 작업 현황 도구)의 설치 점검(stoner doctor) 결과와 listen·watchdog 로그 끝부분임. "
          "문제가 있으면 원인과 고칠 명령을 짧게 개조식으로 정리할 것. 문제가 없으면 없다고만 답할 것. 한국어로 답할 것.",
    "en": "Below are the install check (stoner doctor) of stoner, an agent work tracker, and the tails of its listen and "
          "watchdog logs. If something is wrong, list the cause and the command to fix it, briefly. If nothing is wrong, "
          "say so. Answer in English.",
}


RESULTS: dict[str, str] = {}  # 도구 이름 → 마지막 결과 (top 이 켜져 있는 동안만)
RUNNING: set[str] = set()
_lock = threading.Lock()


def start(name: str, fn) -> bool:
    """fn() 의 결과 글을 뒤에서 만들어 RESULTS[name] 에 둠. 이미 도는 중이면 False."""
    with _lock:
        if name in RUNNING:
            return False
        RUNNING.add(name)

    def run():
        try:
            RESULTS[name] = fn()
        finally:
            RUNNING.discard(name)

    threading.Thread(target=run, daemon=True).start()
    return True


def _captured(fn):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        result = fn()
    return result, out.getvalue().strip()


def restart_listen() -> tuple[bool, str]:
    return _captured(install.restart_listen)


def doctor_report() -> str:
    return incident.scrub_credentials(_captured(setup.doctor)[1])


def command(conn, *, read_only=False) -> str:
    """AI 진단 명령. 설정값은 승인한 값일 때만 씀 (설정이 없으면 기본값). 다르면 PermissionError."""
    value = store.get_setting(conn, COMMAND, "")
    if not value.strip():
        return ingress.default_ai_command(conn)
    approved = store.command_approved_view if read_only else store.command_approved
    if not approved(conn, COMMAND, value):
        raise PermissionError(t("doctor_command 가 승인한 값과 다름 → 실행 안 함. "
                                "확인: 터미널에서 stoner config approve doctor_command"))
    return value


def _tail(path) -> str:
    try:
        with open(path, errors="replace") as f:
            return "".join(deque(f, LOG_LINES))
    except OSError:
        return ""


def diagnosis_input(report: str) -> str:
    parts = [PROMPT.get(i18n.lang(), PROMPT["en"]), "## stoner doctor", report]
    for path in (ingress.listen_log_path(), store.data_dir() / "watchdog.log"):
        parts += [f"## {path.name} ({t('마지막 {n}줄', n=LOG_LINES)})", incident.scrub_credentials(_tail(path)) or "-"]
    return "\n\n".join(parts)


def diagnose(command_line: str, report: str) -> str:
    """AI 에 점검 결과·로그를 stdin 으로 넘기고 답을 돌려받음. 실패하면 그 사유."""
    args, shell = command_args(command_line, command_line)
    try:
        # 진단용 에이전트 실행도 hook 을 타므로 세션으로 기록되지 않게 표시 (worklog._ask 와 같음)
        r = subprocess.run(args, shell=shell, input=diagnosis_input(report), capture_output=True, text=True,
                           timeout=TIMEOUT, env={**os.environ, "STONER_NO_RECORD": "1"})
    except subprocess.TimeoutExpired:
        return t("AI 진단 시간 초과 ({n}초)", n=TIMEOUT)
    except OSError as exc:
        return t("AI 진단 실행 실패: {err}", err=exc)
    if r.returncode:
        return t("AI 진단 실패 (종료 코드 {code}): {err}", code=r.returncode, err=r.stderr.strip()[-500:])
    return r.stdout.strip()
