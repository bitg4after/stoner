"""연습용 환경 (stoner practice). 진짜 데이터가 비어 있거나, 정리(clean --apply)·메시지처럼 진짜로 해 보기 부담스러운
기능을 안전하게 눌러 보는 곳. README 스크린샷용 예시 데이터(scripts/demo_data.py: 가상 회사 ACME 의 레포·worktree·
세션·PR·메시지·메모)를 데이터 폴더 practice/ 에 만들고, 그 안에서만 stoner 명령을 돌림.

    stoner practice start            연습용 환경 만들기 (있으면 새로)
    stoner practice <stoner 명령>     연습용 환경에서 실행 (예: status, clean --apply, report weekly --open)
    stoner practice end              연습용 환경 지우기"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

from stoner import i18n, store

_EN = {
    "연습용 환경을 만드는 중 (가상 회사 ACME 의 레포·worktree·세션·PR·메시지·메모)":
        "building the practice environment (fictional company ACME: repos, worktrees, sessions, PRs, messages, memos)",
    "연습용 환경 준비됨: {path}": "practice environment ready: {path}",
    "  stoner practice status · stoner practice clean --apply · stoner practice report weekly --open · stoner practice top":
        "  stoner practice status · stoner practice clean --apply · stoner practice report weekly --open · stoner practice top",
    "  끝나면 stoner practice end (진짜 데이터·레포는 건드리지 않음)": "  when done: stoner practice end (your real data and repos are untouched)",
    "연습용 환경이 없음 → stoner practice start": "no practice environment → stoner practice start",
    "연습용 환경 지움: {path}": "practice environment removed: {path}",
    "연습용 환경이 없음": "no practice environment",
    "연습용 환경에서는 '{cmd}' 를 쓸 수 없음 (진짜 에이전트 설정·설치를 바꾸는 명령)":
        "'{cmd}' is not available in the practice environment (it changes your real agent settings or install)",
    "예시 데이터 스크립트가 없음: {path}": "sample data script not found: {path}",
    "사용법: stoner practice start | end | <stoner 명령>": "usage: stoner practice start | end | <stoner command>",
}
t = i18n.translator(_EN)

# DB 를 바꿔도 진짜 에이전트 설정·설치·외부 전송을 건드리는 명령은 막음
BLOCKED = {"setup", "uninstall", "remove", "update", "install-hooks", "install-mcp", "install-skill", "install-schedule",
           "install-scanner", "hook", "hook-wait", "mcp", "import", "deliver", "tutorial", "practice", "doctor"}


def home() -> Path:
    return store.data_dir() / "practice"


def _script() -> Path:
    from stoner import lifecycle
    return lifecycle.SRC / "scripts" / "demo_data.py"


def _env(base: Path) -> dict:
    """연습용 환경 안에서만 읽고 쓰게: DB·작업 폴더·데이터 폴더(report 저장 위치)를 모두 base 아래로."""
    lang = os.environ.get("STONER_LANG") or _real_lang()
    # data/ 가 없으면 data_dir() 가 예전 위치(~/.local/share/stoner)로 넘어가서 report 가 진짜 데이터 폴더에 쌓임
    (base / "data").mkdir(parents=True, exist_ok=True)
    return {**os.environ, "STONER_HOME": str(base), "STONER_DB": str(base / "stoner.db"), "STONER_ROOT": str(base / "code"),
            "STONER_LANG": lang, "STONER_NO_UPDATE_CHECK": "1", "STONER_PRACTICE": "1"}


def _real_lang() -> str:
    conn = store.connect()
    try:
        return store.get_setting(conn, "lang", "ko")
    finally:
        conn.close()


def start() -> int:
    script, base = _script(), home()
    if not script.exists():
        print(t("예시 데이터 스크립트가 없음: {path}", path=script))
        return 1
    print(t("연습용 환경을 만드는 중 (가상 회사 ACME 의 레포·worktree·세션·PR·메시지·메모)"))
    env = _env(base)  # build 가 폴더를 지우고 다시 만들므로 data/ 는 만든 뒤에 다시 둠
    r = subprocess.run([sys.executable, str(script), "build", str(base)], env=env, capture_output=True, text=True)
    (base / "data").mkdir(parents=True, exist_ok=True)
    if r.returncode != 0:
        print(r.stderr.strip()[-2000:])
        return r.returncode
    print(t("연습용 환경 준비됨: {path}", path=base))
    print(t("  stoner practice status · stoner practice clean --apply · stoner practice report weekly --open · stoner practice top"))
    print(t("  끝나면 stoner practice end (진짜 데이터·레포는 건드리지 않음)"))
    return 0


def end() -> int:
    base = home()
    if not base.exists():
        print(t("연습용 환경이 없음"))
        return 0
    shutil.rmtree(base)
    print(t("연습용 환경 지움: {path}", path=base))
    return 0


def run(args: list[str]) -> int:
    base = home()
    if not (base / "stoner.db").exists():
        print(t("연습용 환경이 없음 → stoner practice start"))
        return 1
    if args[0] in BLOCKED:
        print(t("연습용 환경에서는 '{cmd}' 를 쓸 수 없음 (진짜 에이전트 설정·설치를 바꾸는 명령)", cmd=args[0]))
        return 1
    # 예시 데이터 스크립트의 run: 가짜 GitHub·Jira 응답을 켠 채로 stoner 명령 실행
    return subprocess.run([sys.executable, str(_script()), "run", str(base), *args], env=_env(base)).returncode


def main(args: list[str]) -> int:
    if not args:
        print(t("사용법: stoner practice start | end | <stoner 명령>"))
        return 1
    if args == ["start"]:
        return start()
    if args == ["end"]:
        return end()
    return run(args)
