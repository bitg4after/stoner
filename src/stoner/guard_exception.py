"""M4 일회 예외 연결 (docs/design/m4.md "One-time correction", 테스트 tests/test_guard_exception.py, 리뷰 #152).

표 판정기(guard_policy)가 확인(ask)을 띄우는 Bash 명령 하나를, 사람이 승인 전용 대화의 버튼으로 승인하면 10분 안에 한 번만
guard 가 막지 않게 함. guard 가 막지 않는 것뿐이고 자동 승인이 아님: hook 은 아무것도 출력하지 않고 Claude Code 자체 권한
확인은 그대로 적용됨.

지키는 것
- 켜기: `guard_evaluator=table` 과 `guard_exceptions=on` 을 둘 다 사람이 승인했을 때만 (store.command_approved). 승인은
  에이전트 세션 표지(_AGENT_ENV: CLAUDECODE·CLAUDE_CODE_SESSION_ID·CODEX_THREAD_ID·STONER_LAUNCH_ID 등, 사용자 기능 토글은
  아님)가 없는 터미널에서 화면의 숫자를 따라 친 때만
  (`person_at_terminal`·`confirm`). 값을 바꾸면(어느 경로든) 이전 승인은 지워짐. 기본 꺼짐.
- 만드는 길은 하나: 에이전트가 `stoner exception request '<명령>'` 으로 요청 → listen 이 승인 전용 대화에 버튼 카드
  (oprequest kind 'guard-exception', 코드 없음) → 허용 사용자가 그 카드의 [✅ 한 번 허용] 을 누름. 누름은 userrun 의 버튼 검증
  (허용 사용자·승인 대화·승인 사용자·그 카드 글·1회용 nonce·버튼 바꿔치기 확인·대화 인원)을 거친 것만 → listen 이 실행 직전
  판정을 다시 계산해 카드와 같을 때만 `guard_policy.Exceptions.grant(origin="button")`. 코드 입력·CLI·MCP·소켓으로는 못 만듦.
- 묶임: 요청(카드 ID)·세션·규칙 ID(출처 포함)·정책 버전, 그리고 `binding` 키 = 명령 전체 글 + 실제 cwd(경로·identity) +
  구성 요소마다의 규칙·판정·지문 + 경로 피연산자·리다이렉트 대상을 cwd 기준으로 푼 실제 경로·identity.
  허용 목록(_SPECS: cat·head·tail·wc·rm·rmdir·mv·cp·ln·touch·mkdir·chmod, launchctl setenv·unsetenv·getenv)의 명령만,
  옵션을 명령별로 해석함. 모르는 명령·감싸는 명령(env·sudo·command…)·모르는 옵션·긴 옵션·glob·변수·명령 치환이 끼면
  예외 대상이 아님 (확인 유지). 아직 없는 파일은 OS 가 찾을 부모 폴더(정규화 없이 링크를 따라간 실제 경로)·identity 와
  이름에 묶임; 접근 실패·부모 없음·끊긴 링크는 거절. 10분, 한 번.
  명령 이름은 PATH 로 풀지 않고 글자로만 묶음 (hook·listen 의 PATH 가 달라서; 한계).
- 강한 거부(deny)·모호한 해석(incomplete)·dispatcher 는 요청도 소진도 안 됨. 끝난 세션은 소진 못 함.
- 예외는 listen 메모리에만. listen 재시작·정책 버전 바뀜·두 설정의 승인이 바뀜(승인 세대, 소진 때 바로 확인)·listen 관리
  회차에서 꺼진 것을 보면 모두 사라짐. DB 의 operation_request·event_log 는 표시·감사용이고 권한 근거가 아님.
- 소진은 원자적 (Exceptions 의 잠금): 같은 예외에 두 hook 이 동시에 와도 하나만.
- hook ↔ listen: listen 은 뜰 때마다 새 키를 데이터 폴더(guard 가 보호하는 곳)에 0600 으로 쓰고, 답에 hook 이 보낸 nonce·
  요청 내용을 묶은 HMAC 을 붙임. hook 은 키로 검증하고, 키가 없거나 맞지 않으면 확인을 유지함.

남은 한계 (좁은 보증): 같은 OS 사용자로 도는 프로세스가 guard 를 거치지 않고 키 파일을 읽으면 listen 대신 답을 위조할 수
있음 (guard 는 에이전트 세션의 도구 호출만 봄). 같은 계정은 이미 사용자 권한으로 그 명령을 실행할 수 있다는 M3 와 같은 전제.
예외를 만들거나 다른 명령으로 옮기는 길은 listen 메모리와 버튼 검증에만 있음."""
import dataclasses
import hashlib
import hmac
import json
import os
import secrets
import socket
import stat as stat_mod
import sys
import threading
import time
from pathlib import Path

from stoner import guard, i18n, shellscan, store

_EN = {
    "guard_exceptions: off(기본) | on(표 판정기의 확인 한 번을 승인 전용 대화의 버튼으로 풀 수 있음, 터미널 승인 필요)":
        "guard_exceptions: off (default) | on (a person can lift one table-evaluator check with a button in the "
        "approval conversation, needs terminal approval)",
    "dispatcher 는 일회 예외를 받을 수 없음": "the dispatcher cannot get a one-time exception",
    "이 명령은 일회 예외 대상이 아님 (guard 가 확인을 띄우는 명령만, 막는 명령·해석이 모호한 명령은 안 됨): {rule}":
        "this command cannot get a one-time exception (only commands the guard asks about; not blocked or "
        "ambiguous ones): {rule}",
    "대상을 확정할 수 없는 명령은 일회 예외 대상이 아님 (지원 명령·옵션만, glob·변수·치환·확인 못 하는 경로 안 됨)":
        "a command whose targets cannot be identified gets no one-time exception (supported commands and options only; "
        "no globs, variables, substitutions or unresolvable paths)",
    "명령이 너무 김 ({n}자 넘음)": "command too long (over {n} characters)",
    "명령에 보이지 않는 문자가 있음": "the command has invisible characters",
    "일회 예외 요청 내용이 기록과 다름": "the one-time exception request differs from the record",
    "일회 예외가 꺼짐": "one-time exceptions are off",
    "세션이 끝남": "the session has ended",
    "판정이 바뀜 (규칙·대상·세션 출처·정책 버전)": "the decision changed (rule, target, session provenance or policy version)",
    "{key} = {value}\n이 값을 승인하려면 {number} 입력: ": "{key} = {value}\nType {number} to approve this value: ",
    "에이전트 세션 표지 변수: {names}": "agent session marker variables: {names}",
    "입출력이 터미널이 아님": "input/output is not a terminal",
}
t = i18n.translator(_EN)

SETTING = "guard_exceptions"
SETTINGS = {SETTING: ("off", "guard_exceptions: off(기본) | on(표 판정기의 확인 한 번을 승인 전용 대화의 버튼으로 풀 수 있음, "
                             "터미널 승인 필요)")}
APPROVED = (guard.EVALUATOR, SETTING)  # 사람이 터미널에서 숫자를 따라 쳐야 승인되는 설정 (켜는 값만 승인이 필요)
ENABLING = {guard.EVALUATOR: "table", SETTING: "on"}
KIND = "guard-exception"
SOCKET = "guard-exception.sock"
KEY = "guard-exception.key"
COMMAND_MAX = 1000  # 카드에 자르지 않고 다 보여 줌
_TIMEOUT = 2.0
_DIGEST_KEYS = ("v", "cwd", "command", "session", "provenance", "rule_id", "fingerprint", "policy_version")
# 에이전트 세션이 자기 셸·도구 실행에 실제로 넣는 표지만 (#264). 사용자가 셸 설정에 두는 기능 토글
# (CLAUDE_CODE_EXPERIMENTAL_*·CLAUDE_CODE_USE_*·CLAUDE_CODE_MAX_*·CLAUDE_CODE_DISABLE_*·CODEX_HOME 등)은 표지가 아님.
# 근거: Claude Code 의 Bash 도구 셸에 실제로 있는 변수 (CLAUDECODE=1·ENTRYPOINT·SESSION_ID·EXECPATH·CHILD_SESSION·
# MESSAGING_SOCKET), codex-cli 0.174 바이너리가 명령 실행 환경에 넣는 변수 (THREAD_ID·TOOL_CALL_ID·SANDBOX·
# SANDBOX_NETWORK_DISABLED·CI), npm 실행기 codex.js 가 codex 프로세스에 넣는 변수 (MANAGED_PACKAGE_ROOT·MANAGED_BY_*),
# stoner 가 띄운 세션의 STONER_LAUNCH_ID. 하나만 있어도 에이전트 (터미널 판정 userrun.at_terminal 과 함께).
_AGENT_ENV = frozenset({
    "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_EXECPATH",
    "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_MESSAGING_SOCKET",
    "CODEX_THREAD_ID", "CODEX_TOOL_CALL_ID", "CODEX_SANDBOX", "CODEX_SANDBOX_NETWORK_DISABLED", "CODEX_CI",
    "CODEX_MANAGED_PACKAGE_ROOT",
    "STONER_LAUNCH_ID",
})
_AGENT_ENV_PREFIX = ("CODEX_MANAGED_BY_",)  # BUN·NPM·PNPM·VITE_PLUS: 설치 방식마다 codex.js 가 하나를 넣음
_GLOB = frozenset("*?[")


def _policy():
    from stoner import guard_policy
    return guard_policy


_live = None  # listen 메모리의 guard_policy.Exceptions (처음 쓸 때 만듦)
_gen = None   # 예외를 만들 때의 승인 세대 (두 설정의 승인 기록). 바뀌면 남은 예외를 모두 버림
_live_lock = threading.RLock()


def _store():
    global _live
    with _live_lock:
        if _live is None:
            _live = _policy().Exceptions(_policy().POLICY_VERSION)
        return _live


# ---------- 설정·승인 ----------

def enabled(conn) -> bool:
    """표 판정기와 guard_exceptions=on 을 둘 다 승인했을 때만."""
    value = store.get_setting(conn, SETTING, "off").strip()
    return value == "on" and store.command_approved(conn, SETTING, value) and guard.evaluator(conn) == "table"


def generation(conn) -> tuple:
    """두 설정의 승인 세대: 승인할 때마다 새 ID (store.approve_setting). 지우면 빈 값."""
    return tuple(store.get_setting(conn, f"{k}_approval_id", "") for k in APPROVED)


def person_at_terminal() -> bool:
    """입출력이 모두 터미널이고 에이전트가 띄운 셸의 표지(환경 변수)가 없음. 같은 사용자가 pty 를 직접 다루는 프로세스는
    막지 못함 (규격의 한계) — 에이전트의 Bash 도구·스크립트가 승인을 남기는 것을 막는 정도."""
    from stoner import userrun
    return userrun.at_terminal() and not agent_markers()


def agent_markers(environ=None) -> list[str]:
    """지금 환경에 있는 에이전트 세션 표지의 이름 (값은 안 봄·안 돌려줌), 정렬."""
    env = os.environ if environ is None else environ
    return sorted(k for k in env if k in _AGENT_ENV or k.startswith(_AGENT_ENV_PREFIX))


def blocker() -> str | None:
    """터미널 승인을 못 하는 이유 (거부 사유에 붙임): 표지 변수 이름만, 값은 출력하지 않음. 사람이 터미널에 있으면 None."""
    from stoner import userrun
    names = agent_markers()
    if names:
        return t("에이전트 세션 표지 변수: {names}", names=", ".join(names))
    if not userrun.at_terminal():
        return t("입출력이 터미널이 아님")
    return None


def confirm(key: str, value: str) -> bool:
    """값을 보여 주고 화면의 숫자를 따라 치게 함. 사람이 터미널에 있지 않거나 틀리면 False."""
    if not person_at_terminal():
        return False
    number = f"{secrets.randbelow(10 ** 4):04d}"
    try:
        typed = input(t("{key} = {value}\n이 값을 승인하려면 {number} 입력: ", key=key, value=value or "-", number=number))
    except (EOFError, KeyboardInterrupt, OSError):
        return False
    return hmac.compare_digest(typed.strip().encode(), number.encode())


def forget(conn, key: str) -> None:
    """승인 기록을 지움 (값이 바뀌면 늘). 기다리던 터미널 승인도 무효가 됨. 커밋은 부른 쪽."""
    conn.execute("DELETE FROM setting WHERE key IN (?, ?, ?, ?)",
                 (f"{key}_approved", f"{key}_approval_id", f"{key}_approval_pending", f"{key}_approved_at"))


def stage_numbered_setting(conn, key: str, value: str) -> None:
    """Store a value and invalidate any previous or in-progress numeric approval."""
    store.set_setting(conn, key, value)
    forget(conn, key)


def approve_at_terminal(conn, key: str, value: str) -> bool:
    """터미널 숫자 확인으로 지금 값(value)을 승인. 숫자를 기다리는 동안 DB 쓰기 잠금을 잡지 않음 (사람이 자리를 비워도
    listen·다른 세션이 막히지 않게): 지금까지의 변경(새 값·이전 승인 무효화)과 대기 표지를 먼저 커밋하고, 입력 뒤 짧은
    트랜잭션에서 값과 대기 표지(그 사이 값을 다시 쓰면 forget 이 지움 = 변경 세대)가 그대로일 때만 승인."""
    pending = f"{key}_approval_pending"
    token = secrets.token_hex(8)
    with conn:  # 부른 쪽의 트랜잭션(새 값·forget)까지 함께 커밋
        store.set_setting(conn, pending, token)
    if not confirm(key, value):
        return False
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        same = (store.get_setting(conn, key, None) == value and store.get_setting(conn, pending, "") == token)
        if same:
            store.approve_setting(conn, key)
            conn.execute("DELETE FROM setting WHERE key = ?", (pending,))
    return same


# ---------- listen 메모리 수명 ----------

def restart() -> None:
    """listen 시작 (테스트에서는 비우기): 이전 listen 의 예외는 없음."""
    global _live, _gen
    with _live_lock:
        _live, _gen = None, None


def rollover(policy_version: str) -> None:
    """정책 버전이 바뀜: 남은 예외를 모두 버림."""
    _store().rollover(policy_version)


def _drop() -> None:
    rollover(_policy().POLICY_VERSION)


def sweep(conn) -> None:
    """listen 관리 회차: 판정기를 legacy 로 되돌렸거나 예외를 껐으면 남은 예외를 모두 버림 (다시 켜도 살아나지 않음)."""
    try:
        on = enabled(conn)
    except Exception:  # noqa: BLE001 — 설정을 못 읽으면 꺼진 것으로
        on = False
    if not on:
        _drop()


# ---------- 대상 식별 ----------

def _identity(path: str) -> list | None:
    """실제 경로와 (장치, inode). 아직 없으면(ENOENT) OS 가 원래 경로를 따라 찾을 부모 폴더의 실제 경로·identity 와
    파일 이름 (만들 파일은 그 부모에 묶임). 글자 정규화(normpath)를 하지 않음: `lnk/../x` 의 부모는 lnk 가 가리키는 곳의
    부모. 접근 실패 등 다른 오류·끊긴 링크·부모가 폴더가 아님·이름이 비었거나 '.'·'..' 면 None (대상을 확정할 수 없음)."""
    try:
        st = os.stat(path)
        return [os.path.realpath(path), st.st_dev, st.st_ino]
    except FileNotFoundError:
        pass
    except OSError:
        return None  # 권한 없음·루프 등: 없는 것과 구분 못 함
    if os.path.lexists(path):
        return None  # 끊긴 링크: 만들어질 곳을 확정할 수 없음
    parent, name = os.path.split(path)
    if name in ("", ".", ".."):
        return None
    try:
        st = os.stat(parent)  # OS 의 경로 해석 (링크를 따라간 뒤 ..)
        real = os.path.realpath(parent, strict=True)
        rst = os.stat(real)
    except (OSError, ValueError):
        return None
    if not stat_mod.S_ISDIR(st.st_mode) or (st.st_dev, st.st_ino) != (rst.st_dev, rst.st_ino):
        return None  # realpath 가 OS 와 다른 폴더를 가리킴
    return ["new", real, st.st_dev, st.st_ino, name]


@dataclasses.dataclass(frozen=True)
class _Spec:
    """예외를 줄 수 있는 명령의 인자 형식. flags: 값 없는 짧은 옵션(묶어 쓰기 가능), valued: 값을 받는 짧은 옵션
    (값은 경로가 아닌 수·모드), text_operands: 앞에서부터 경로가 아닌 피연산자 수, 나머지 피연산자는 모두 경로.
    files_only: 경로 피연산자가 폴더면 거절 (cp·mv·ln 은 폴더 안에 새 이름으로 씀 — 실제로 쓰일 파일이 지문에 없음)."""
    flags: str = ""
    valued: str = ""
    text_operands: int = 0
    files_only: bool = False
    min_paths: int = 1  # ln <원본> 처럼 목적지를 생략하면 현재 폴더에 이름을 지어 씀 → 목적지를 적은 형식만 (#160 리뷰)


# 허용 목록 (리뷰 #152 r3): 피연산자 의미를 아는 명령·옵션만. 모르는 명령·감싸는 명령(env·sudo·command…)·모르는 옵션·
# 긴 옵션이면 예외 대상이 아님 (확인 유지). 작업 폴더를 옮기거나 다른 코드를 실행하는 명령은 목록에 없음.
# 재귀 옵션(rm·cp -r·-R, cp -a, chmod -R)은 폴더 안의 대상 집합을 묶지 못해서 목록에 없음 (4차 리뷰).
_SPECS = {
    "cat": _Spec("benstuv"),
    "head": _Spec("qv", "nc"),
    "tail": _Spec("fFqrv", "nc"),
    "wc": _Spec("clmw"),
    "rm": _Spec("dfiIPvWx"),
    "rmdir": _Spec("pv"),
    "mv": _Spec("fhinv", files_only=True, min_paths=2),
    "cp": _Spec("cfHilLnPpsvXx", files_only=True, min_paths=2),
    "ln": _Spec("fFhinsv", files_only=True, min_paths=2),
    "touch": _Spec("achm"),
    "mkdir": _Spec("pv", "m"),
    "chmod": _Spec("fhHLPv", text_operands=1),
}
_LAUNCHCTL_TEXT = frozenset({"setenv", "unsetenv", "getenv"})  # 피연산자가 모두 글 (파일 아님)


def _paths(c) -> list | None:
    """이 명령에서 경로로 쓰이는 낱말 (피연산자·리다이렉트 대상): (낱말, 따옴표가 있었는지, 폴더면 거절) 목록.
    형식을 모르면 None."""
    if c.interpreter_input is not None or not c.argv or "/" in c.argv[0]:
        return None
    name, args = c.argv[0], c.argv[1:]
    quoted = list(c.quoted[1:]) if len(c.quoted) == len(c.argv) else [True] * len(args)  # 모르면 따옴표로 (펼치지 않음)
    paths: list = []
    if name == "launchctl":
        if not args or args[0] not in _LAUNCHCTL_TEXT or any(a.startswith("-") for a in args):
            return None
    elif name in _SPECS:
        spec = _SPECS[name]
        operands, i, opts = [], 0, True
        while i < len(args):
            a, q = args[i], quoted[i]
            i += 1
            if opts and a == "--":
                opts = False
            elif opts and a.startswith("-") and a != "-":
                if a.startswith("--"):
                    return None  # 긴 옵션은 해석하지 않음
                for j, ch in enumerate(a[1:], 1):
                    if ch in spec.valued:
                        if j == len(a) - 1:  # 값이 다음 낱말
                            if i >= len(args):
                                return None
                            i += 1
                        break  # 붙은 값 (-n3)
                    if ch not in spec.flags:
                        return None
            else:
                operands.append((a, q, spec.files_only))
        if len(operands) < spec.text_operands + spec.min_paths or any(o[0] == "-" for o in operands):
            return None
        paths = operands[spec.text_operands:]
    else:
        return None
    rquoted = c.redirect_quoted if len(c.redirect_quoted) == len(c.redirections) else [True] * len(c.redirections)
    for (op, target), q in zip(c.redirections, rquoted):
        if op in (">&", "<&") and (target.isdigit() or target == "-"):
            continue  # 파일 설명자 복제
        if op == "<<<":
            continue  # here-string: 글
        paths.append((target, q, False))
    return paths


def _resolve(cwd: str, word: str, quoted: bool) -> str | None:
    """셸처럼 경로를 풂: 따옴표 없는 앞의 ~ 만 홈으로 펼침. ~ 로 시작하는데 따옴표·역슬래시가 낀 낱말은 어디까지
    펼쳐지는지 확정하지 않고 None (예외 거절)."""
    if word.startswith("~"):
        if quoted:
            return None
        word = os.path.expanduser(word)
        if word.startswith("~"):
            return None  # 모르는 사용자 (~nobody-such)
    return os.path.join(cwd, word)


def binding(command: str, cwd: str, decision) -> str | None:
    """명령 전체와 해석된 대상 전체를 묶는 키. 대상을 확정할 수 없으면 None (그 명령은 예외 대상이 아님 — 확인 유지).
    허용 목록(_SPECS·launchctl 의 글 하위 명령)의 명령만: 옵션을 명령별로 해석해 경로 피연산자·리다이렉트 대상을 골라
    cwd 기준 실제 경로·identity 를 넣음. 모르는 명령·감싸는 명령·모르는 옵션, glob·변수·치환, 아직 없는 대상의 부모를
    확정할 수 없음(_identity) 이면 None. 작업 폴더를 옮기는 명령·셸·인터프리터는 목록에 없어서 늘 None."""
    parsed = shellscan.parse(command)
    if parsed.incomplete or not parsed.commands:
        return None
    targets = []
    for c in parsed.commands:
        if not all(c.literal):
            return None
        words = list(c.argv) + [r[1] for r in c.redirections]
        if any(not isinstance(w, str) or _GLOB & set(w) or "$" in w or "`" in w for w in words):
            return None
        paths = _paths(c)
        if paths is None:
            return None
        for w, quoted, files_only in paths:
            path = _resolve(cwd, w, quoted)
            if path is None:
                return None
            if files_only and (w.endswith("/") or os.path.isdir(path)):
                return None  # 폴더 피연산자: 그 안에 쓰일 파일을 묶지 못함 (4차 리뷰)
            ident = _identity(path)
            if ident is None:
                return None
            targets.append([w, *ident])
    try:
        st = os.stat(cwd)
    except OSError:
        return None
    raw = {"v": 1, "policy_version": decision.policy_version, "provenance": decision.provenance, "command": command,
           "cwd": [os.path.realpath(cwd), st.st_dev, st.st_ino],
           "components": [[c.rule_id, c.verdict, c.fingerprint] for c in decision.components],
           "targets": targets}
    return hashlib.sha256(json.dumps(raw, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


# ---------- 요청 내용·확인 (oprequest 가 부름) ----------

def describe(conn, session: str, cwd: str, command: str):
    """(payload, Decision) — 이 세션·폴더·명령의 지금 판정이 예외 대상일 때. Decision 의 target_fingerprint 는
    binding 키 (명령 전체·대상 전체). 아니면 ValueError (이유)."""
    from stoner import userrun
    if not isinstance(command, str) or not command.strip():
        raise ValueError(t("이 명령은 일회 예외 대상이 아님 (guard 가 확인을 띄우는 명령만, 막는 명령·해석이 모호한 명령은 안 됨): "
                           "{rule}", rule="-"))
    if len(command) > COMMAND_MAX:
        raise ValueError(t("명령이 너무 김 ({n}자 넘음)", n=COMMAND_MAX))
    if userrun.hidden_char(command, "\n\t") is not None:
        raise ValueError(t("명령에 보이지 않는 문자가 있음"))
    prov = guard.provenance(conn, session)
    if prov == "dispatcher":
        raise ValueError(t("dispatcher 는 일회 예외를 받을 수 없음"))
    gp = _policy()
    d = gp.evaluate(command, cwd, prov, session, guard.principles_path(conn))
    if d.verdict != gp.ASK or d.incomplete or d.provenance != prov:
        raise ValueError(t("이 명령은 일회 예외 대상이 아님 (guard 가 확인을 띄우는 명령만, 막는 명령·해석이 모호한 명령은 안 됨): "
                           "{rule}", rule=d.rule_id))
    key = binding(command, cwd, d)
    if key is None:
        raise ValueError(t("대상을 확정할 수 없는 명령은 일회 예외 대상이 아님 (지원 명령·옵션만, glob·변수·치환·확인 못 하는 경로 안 됨)"))
    d = dataclasses.replace(d, target_fingerprint=key)
    payload = {"v": 1, "cwd": cwd, "command": command, "session": session, "provenance": prov, "rule_id": d.rule_id,
               "fingerprint": key, "policy_version": d.policy_version}
    return payload, d


def digest(payload: dict) -> str:
    return hashlib.sha256(json.dumps({k: payload.get(k) for k in _DIGEST_KEYS}, sort_keys=True,
                                     ensure_ascii=False).encode()).hexdigest()


def _alive(conn, session: str) -> bool:
    sid = store.resolve_session(conn, session)
    row = conn.execute("SELECT ended_at FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    return row is not None and row[0] is None


def verify(conn, subject: str, payload: dict, want: str):
    """(Decision, 문제) — 지금 다시 계산한 판정(명령 전체·대상 전체 포함)이 카드에 적은 것과 같은지
    (listen 이 카드를 올릴 때·실행 직전)."""
    if not isinstance(payload, dict) or digest(payload) != want or payload.get("cwd") != subject:
        return None, t("일회 예외 요청 내용이 기록과 다름")
    if not enabled(conn):
        return None, t("일회 예외가 꺼짐")
    session = str(payload.get("session") or "")
    if not _alive(conn, session):
        return None, t("세션이 끝남")
    try:
        now_payload, d = describe(conn, session, subject, str(payload.get("command") or ""))
    except ValueError as e:
        return None, str(e)
    if any(now_payload[k] != payload.get(k) for k in _DIGEST_KEYS):
        return None, t("판정이 바뀜 (규칙·대상·세션 출처·정책 버전)")
    return d, None


def grant(conn, decision, request_id: str, session: str, now: float, *, origin: str) -> str | None:
    """listen 이 검증된 버튼 누름 뒤에만 부름 (oprequest._execute, origin 은 그 누름이 지나온 길). 예외 토큰 또는 None."""
    global _gen
    sid = store.resolve_session(conn, session)
    with _live_lock:
        gen = generation(conn)
        if _gen != gen:  # 승인이 바뀐 뒤 처음: 이전 세대의 예외는 버림
            _drop()
            _gen = gen
        return _store().grant(decision, origin=origin, verified=origin == "button", request_id=request_id,
                              session_id=sid, now=now)


# ---------- 소진 (listen) ----------

def _audit(conn, now: float, rid: str, decision) -> bool:
    """가린 감사 한 줄 (명령 원문 없음). 이 기록으로 예외를 다시 만들 수 없음."""
    try:
        with conn:
            conn.execute("INSERT INTO event_log (ts, work_unit_id, kind, summary, payload, source) "
                         "VALUES (?, NULL, 'guard_exception', ?, ?, 'listen')",
                         (now, f"guard exception #{rid} used", json.dumps(
                             {"id": rid, "rule_id": decision.rule_id, "target": decision.target_fingerprint[:12],
                              "policy_version": decision.policy_version}, ensure_ascii=False)))
    except Exception:  # noqa: BLE001
        return False
    return True


def redeem(conn, session: str, cwd: str, command: str, now: float) -> str | None:
    """listen 안: 이 세션·명령에 맞는 일회 예외를 하나 쓰고 그 요청 ID. 없으면 None. 판정·묶음 키는 listen 이 다시 계산함
    (hook 이 보낸 판정을 믿지 않음)."""
    if not all(isinstance(v, str) and v for v in (session, cwd, command)):
        return None
    if not enabled(conn):
        sweep(conn)
        return None
    with _live_lock:
        if _gen != generation(conn):  # 승인이 바뀜 (관리 회차를 기다리지 않음)
            _drop()
            return None
    if not _alive(conn, session):
        return None
    try:
        cwd = str(Path(cwd).resolve(strict=True))  # 요청 때와 같게 (예: /tmp → /private/tmp)
        _, d = describe(conn, session, cwd, command)
    except (OSError, RuntimeError, ValueError):
        return None
    sid = store.resolve_session(conn, session)
    rows = conn.execute("SELECT id FROM operation_request WHERE kind = ? AND requester IN (?, ?) AND state = 'approved' "
                        "AND result_ref IS NOT NULL ORDER BY decided_at DESC, created_at DESC LIMIT 20",
                        (KIND, session, sid)).fetchall()
    live = _store()
    for (rid,) in rows:  # DB 행은 후보 ID 만 줌: 맞는 예외가 메모리에 있어야 함
        if live.redeem(d, request_id=rid, session_id=sid, now=now):
            return rid if _audit(conn, now, rid, d) else None
    return None


# ---------- 훅 ↔ listen 전송 (Unix 소켓 + 응답 HMAC) ----------

def socket_path() -> Path:
    return store.db_path().parent / SOCKET


def key_path() -> Path:
    """listen 이 뜰 때마다 새로 쓰는 응답 키 (데이터 폴더, 0600). guard 가 세션의 데이터 폴더 접근을 확인·차단함."""
    return store.data_dir() / KEY


def reply_body(nonce: str, session: str, cwd: str, command: str, redeemed: bool) -> bytes:
    return json.dumps(["guard-exception/v1", nonce, session, cwd, command, bool(redeemed)], ensure_ascii=False).encode()


def _mac(key: bytes, body: bytes) -> str:
    return hmac.new(key, body, hashlib.sha256).hexdigest()


def _call(msg: dict) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(_TIMEOUT)
        s.connect(str(socket_path()))
        s.sendall(json.dumps({"v": 1, **msg}).encode() + b"\n")
        buf = b""
        while not buf.endswith(b"\n") and len(buf) < 65536:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf.decode())


def _read_key() -> bytes | None:
    try:
        fd = os.open(key_path(), os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            return None
        key = f.read(128)
    return key if len(key) >= 32 else None


def ask_listen(session: str, cwd: str, command: str) -> bool:
    """listen 에 이 명령의 일회 예외를 쓰라고 청함. 지금 listen 의 키로 서명된 '썼음' 답일 때만 True."""
    key = _read_key()
    if key is None:
        return False
    nonce = secrets.token_hex(16)
    reply = _call({"op": "redeem", "session": session, "cwd": cwd, "command": command, "nonce": nonce})
    if not isinstance(reply, dict) or reply.get("redeemed") is not True or not isinstance(reply.get("mac"), str):
        return False
    want = _mac(key, reply_body(nonce, session, cwd, command, True))
    return hmac.compare_digest(want.encode(), reply["mac"].encode())


def lift(session: str, cwd: str | None, command: str) -> bool:
    """guard.check 가 부름 (표 판정 ask, 예외가 켜졌을 때만): listen 이 이 명령에 일회 예외를 썼으면 True.
    listen 이 없거나 답이 이상하거나 서명이 맞지 않으면 False (평소 확인)."""
    me = sys.modules[__name__]  # 테스트가 전송을 바꿔 끼울 수 있게 모듈 속성으로 부름
    if not isinstance(cwd, str) or not isinstance(command, str):
        return False
    try:
        return me.ask_listen(session, cwd, command) is True
    except Exception:  # noqa: BLE001 — listen 을 잃으면 막던 대로
        return False


_HANDLERS = threading.BoundedSemaphore(16)


def _serve_one(sock: socket.socket, key: bytes) -> None:
    try:
        with sock:
            sock.settimeout(_TIMEOUT)
            buf = b""
            try:
                while not buf.endswith(b"\n") and len(buf) < 65536:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                msg = json.loads(buf.decode())
                out = {"ok": False}
                if isinstance(msg, dict) and msg.get("op") == "redeem" and isinstance(msg.get("nonce"), str):
                    args = [msg.get(k) for k in ("session", "cwd", "command")]
                    conn = store.connect()
                    try:
                        rid = redeem(conn, *args, time.time())
                    finally:
                        conn.close()
                    out = {"ok": True, "redeemed": rid is not None}
                    if all(isinstance(a, str) for a in args):
                        out["mac"] = _mac(key, reply_body(msg["nonce"], *args, rid is not None))
                sock.sendall(json.dumps(out).encode() + b"\n")
            except (OSError, ValueError):
                pass
    finally:
        _HANDLERS.release()


def _write_key() -> bytes:
    key = secrets.token_bytes(32)
    path = key_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    return key


def serve(stop: threading.Event, log=lambda *_: None) -> None:
    """listen 안 스레드: redeem 만 받음 (발급 길 없음). 뜰 때마다 새 응답 키, 끝나면 키·소켓을 지움."""
    path = socket_path()
    try:
        key = _write_key()
        path.unlink(missing_ok=True)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            srv.bind(str(path))
        finally:
            os.umask(old)
        os.chmod(path, 0o600)
        srv.listen(16)
        srv.settimeout(1.0)
    except OSError as e:
        log(f"guard exception socket: {e}")
        key_path().unlink(missing_ok=True)
        return
    try:
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            if not _HANDLERS.acquire(blocking=False):
                conn.close()  # 너무 많음: 답하지 않음 → hook 은 막던 대로
                continue
            threading.Thread(target=_serve_one, args=(conn, key), daemon=True).start()
    finally:
        srv.close()
        path.unlink(missing_ok=True)
        try:
            if key_path().read_bytes() == key:  # 다음 listen 이 이미 새 키를 썼으면 두기
                key_path().unlink()
        except OSError:
            pass
