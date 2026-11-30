"""'이 세션 30분 같은 종류 허용' (규격: docs/spec/remote-answer-v1.md#같은-종류-허용).

채널 권한 확인 글의 두 번째 버튼(ra:<token>:g)을 누르면 그 확인을 허용하고 허용(grant)을 남김: (세션, 종류, 만료).
그 뒤 같은 세션의 같은 종류 도구 호출은 만료까지 PreToolUse hook(guard.check)이 확인 창 없이 허용하고 grant-allow.log 에 남김.

지키는 것
- 만드는 길은 하나: listen 이 확인한 사용자 버튼 누름(remote.answer_button → _answer, 버튼과 같은 검증: 허용 사용자·
  보낸 글·대화·1회용 상태). 허용 버튼에는 게시한 글 ID·누른 사람이 꼭 있어야 하고, 터미널 화면으로 답하는 경우는 화면의 확인 창이
  기록한 명령 전체와 맞을 때만 (hook 이 기다리는 away 모드는 그 요청 자체). 에이전트 명령·MCP 도구·파일 쓰기로는 못 만듦
  (DB 는 stoner 데이터 보호(guard.self_protect) 안이고, stoner query 로 읽을 수 있는 표(query.TABLES)에도 없음).
  에이전트가 쓸 수 있는 것은 끄기(stoner grant --clear)뿐이고, 자동 허용 사유에도 종류·누른 사람을 싣지 않음.
- 줄 수 있는 것은 효과를 확정할 수 있는 것뿐 (confine — 2단계와 같은 판정): 작업 폴더 안 파일 편집, 읽기와 작업 폴더 안
  쓰기뿐인 Bash. 코드를 실행하는 것(테스트·빌드·인터프리터)·네트워크·WebFetch·MCP·모르는 명령은 매번 확인.
- 그 밖에 줄 수 없는 것: 위험 분류(remote.classify)에 걸린 것·잘린 명령, stoner 보호(self_protect)에 걸린 것, 돈·거래 낱말,
  dispatcher 세션, 다른 사람의 요청을 받아 보호 중인 세션. 쓸 때도 같은 판정을 다시 거침.
- 자동 허용마다 grant-allow.log 에 한 줄 (못 쓰면 자동 허용하지 않음). 사용자는 채널 /grant log 로 봄.
- 시간: 최대 30분 (remote_grant_min 으로 줄일 수만 있음). 끄기: stoner grant --clear [세션] · 채널 /grant clear.

종류
- Bash: 명령 이름 묶음 (git 은 하위 명령까지, sed 는 sed -i 를 따로). 파이프 뒤 grep·head 같은 읽기 명령과 cd 는 뺌.
  새 명령의 이름 묶음이 허용한 묶음 안에 들고 그 명령도 confine.scan 을 지나면 같은 종류.
- 파일 편집(Edit·Write·MultiEdit·NotebookEdit): 같은 작업 폴더(git worktree) 안 (confine.edit 조건 그대로)."""
import json
import re
import time
from pathlib import Path

from stoner import i18n, store

_EN = {
    "이 세션 30분 같은 종류 허용": "Allow this kind for this session · 30 min",
    "이 세션 {min}분 같은 종류 허용": "Allow this kind for this session · {min} min",
    "✅ 허용함 · {name} 의 '{kind}' 를 {min}분 동안 자동 허용 (끄기: /grant clear)":
        "✅ Allowed · '{kind}' auto-allowed for {name} for {min} min (turn off: /grant clear)",
    "🔓 {name}: '{kind}' 자동 허용 중 — {at} 까지 (누른 사람 {by})":
        "🔓 {name}: '{kind}' auto-allowed until {at} (granted by {by})",
    "자동 허용 없음": "No active auto-allows",
    "자동 허용 {n}개 끔": "Turned off {n} auto-allow(s)",
    "사용자가 채널에서 허용함 (stoner)": "Allowed by the user from the channel (stoner)",
    "자동 허용 기록 없음": "No auto-allows logged",
    "사용법: /grant (목록) · /grant log (최근 자동 허용) · /grant clear (모두 끄기)":
        "usage: /grant (list) · /grant log (recent auto-allows) · /grant clear (turn all off)",
}
t = i18n.translator(_EN)

ENABLED = "remote_grant"       # on(기본) | off: 버튼을 달지 않고 남은 허용도 쓰지 않음
MINUTES = "remote_grant_min"   # 허용 시간 (분, 1~30)
MAX_SEC = 1800.0
LOG = "grant-allow.log"
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")

# 하위 명령까지 봐야 종류가 갈리는 명령 (git diff 와 git log 는 다른 종류). confine.scan 을 지난 명령만 오므로 읽기 git 뿐
_MULTI = {"git"}
# 종류 묶음에서 빼는 것: 읽기만 하는 짧은 명령 (sed -i … | head 도 sed -i … 와 같은 종류). 판정은 confine.scan 이 이미 함
_IGNORE = {"grep", "egrep", "fgrep", "rg", "head", "tail", "wc", "sort", "uniq", "cut", "tr", "cat", "echo",
           "printf", "true", "column", "nl", "jq", "sleep", "pwd", "ls"}
_MONEY = re.compile(r"(?i)(?<![a-z])(?:trad(?:e|es|ing)|orders?|buy|sell|payments?|pay|payouts?|transfers?|withdraw\w*|"
                    r"deposits?|refunds?|wallets?|broker\w*|invoices?|checkout|charges?|stripe|paypal|exchange)(?![a-z])")
_SEP = " · "


def enabled(conn) -> bool:
    return store.get_setting(conn, ENABLED, "on").strip().lower() not in ("off", "0", "false", "no")


def seconds(conn) -> float:
    try:
        minutes = float(store.get_setting(conn, MINUTES, "") or 30)
    except ValueError:
        minutes = 30
    return max(60.0, min(MAX_SEC, minutes * 60))


def label(conn) -> str:
    minutes = int(seconds(conn) // 60)
    return t("이 세션 30분 같은 종류 허용") if minutes == 30 else t("이 세션 {min}분 같은 종류 허용", min=minutes)


# ---------- 종류 ----------

def _head_key(name: str, values: list[str]) -> str:
    if name == "sed" and any(v.startswith(("-i", "--in-place")) for v in values):
        return "sed -i"
    if name not in _MULTI:
        return name
    subs = [v for v in values if not v.startswith("-")]
    return f"{name} {subs[0]}" if subs else name


def bash_heads(command: str, cwd: str | None, work: list[Path]) -> set[str] | None:
    """Bash 명령의 종류 (이름 묶음). 하는 일이 읽기와 그 세션 작업 폴더 안 쓰기뿐이라고 확정될 때만 (confine.scan —
    2단계와 같은 판정). 코드를 실행하는 것(테스트·빌드·인터프리터)·네트워크·모르는 명령은 None (매번 확인)."""
    from stoner import confine, guard
    if not isinstance(command, str) or "stoner" in command or _MONEY.search(command) or guard._OUTBOUND.search(command) \
            or guard._TERM_INPUT.search(command) or guard._IRREVERSIBLE.search(command):
        return None
    parts = confine.scan(command, cwd, work)
    if not parts:
        return None
    heads = {_head_key(name, values) for name, values in parts}
    sig = {h for h in heads if h not in _IGNORE}
    return sig or heads


def category(tool: str, data: dict, cwd: str | None, work: list[Path]) -> str | None:
    """허용을 줄 수 있으면 종류 글 (예: 'Bash: sed -i', 'Edit: <작업 폴더>'), 아니면 None.
    줄 수 있는 것은 효과를 확정할 수 있는 것뿐: 작업 폴더 안 파일 편집과, 읽기·작업 폴더 안 쓰기뿐인 Bash.
    WebFetch(같은 호스트라도 경로·질의로 내보낼 수 있음)·MCP(같은 도구라도 인자마다 효과가 다름)는 매번 확인."""
    from stoner import confine, guard
    if not isinstance(data, dict):
        return None
    if guard.self_protect(tool, data, cwd if isinstance(cwd, str) else None):
        return None
    if tool == "Bash":
        heads = bash_heads(data.get("command"), cwd, work)
        return f"Bash: {_SEP.join(sorted(heads))}" if heads else None
    if tool in EDIT_TOOLS:
        if not confine.edit(tool, data, cwd, work):
            return None
        p = confine._resolve(guard._norm(str(data.get("file_path") or data.get("notebook_path")), cwd))
        root = next(r for r in work if confine._under(p, r))
        return f"Edit: {root}"
    return None


def covers(granted: str, kind: str) -> bool:
    """허용한 종류(granted)가 이번 종류(kind)를 덮는지. Bash 는 이름 묶음이 안에 들면, 나머지는 같아야 함."""
    g_tool, _, g_rest = granted.partition(": ")
    k_tool, _, k_rest = kind.partition(": ")
    if g_tool != k_tool:
        return False
    if g_tool == "Bash":
        return set(k_rest.split(_SEP)) <= set(g_rest.split(_SEP))
    return g_rest == k_rest


# ---------- 저장·쓰기 ----------

def create(conn, session_id: str, kind: str, granted_by: str, token: str, now: float) -> float:
    """사용자 버튼 누름(remote._answer)에서만 부름. 만료 시각."""
    until = now + seconds(conn)
    conn.execute("INSERT INTO remote_grant (session_id, category, granted_by, token, created_at, expires_at) "
                 "VALUES (?, ?, ?, ?, ?, ?)", (store.resolve_session(conn, session_id), kind, granted_by, token, now, until))
    return until


def live(conn, *session_ids: str, now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    ids = [s for s in session_ids if s]
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    cur = conn.execute(f"SELECT id, session_id, category, granted_by, created_at, expires_at FROM remote_grant "
                       f"WHERE session_id IN ({marks}) AND expires_at > ? AND revoked_at IS NULL ORDER BY id", (*ids, now))
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def match(grants: list[dict], tool: str, data: dict, cwd: str | None, work: list[Path]) -> tuple[dict, str] | None:
    """이 도구 호출을 덮는 허용과 이번 종류. 위험 분류에 걸리면 None (허용 뒤에도 위험한 것은 확인)."""
    from stoner import remote
    if not grants or remote.classify(tool, data, cwd, work):
        return None
    if tool == "Bash" and len(str(data.get("command", "")).strip()) > remote.SUMMARY_MAX:
        return None  # 원격 확인 글에서 잘리는 길이 (종류 판정 밖)
    kind = category(tool, data, cwd, work)
    if not kind:
        return None
    hit = next((g for g in grants if covers(g["category"], kind)), None)
    return (hit, kind) if hit else None


def audit(session_id: str, grant: dict, kind: str, tool: str, data: dict) -> bool:
    """허용으로 자동 허용한 것마다 한 줄 (채널 /grant log). 명령은 자르지 않음 (비밀값 꼴만 가림).
    못 쓰면 False — 부르는 쪽(guard.check)은 자동 허용하지 않고 평소 확인 창으로 돌림."""
    from stoner import remote
    from stoner.channels import redact
    what = remote.summarize(tool, data).split("\n\n", 1)[0] if tool == "Bash" else remote.summarize(tool, data)
    line = " ".join(what.split())
    granted = time.strftime("%m-%d %H:%M:%S", time.localtime(grant["created_at"]))
    try:
        with open(store.db_path().parent / LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {str(session_id)[:8]} grant#{grant['id']} "
                    f"[{kind}] by {grant['granted_by']} at {granted} · {tool}: {redact(line)}\n")
            f.flush()
    except OSError:
        return False
    return True


def decision(grant: dict, kind: str) -> str:
    """에이전트에게는 허용됐다는 것만 (종류·누른 사람·시각은 grant-allow.log 와 채널에만)."""
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                              "permissionDecisionReason": t("사용자가 채널에서 허용함 (stoner)")}},
                      ensure_ascii=False)


def recent(n: int = 10) -> list[str]:
    """grant-allow.log 의 마지막 n 줄 (채널 /grant log — 사용자만 봄)."""
    try:
        with open(store.db_path().parent / LOG, encoding="utf-8") as f:
            return [ln.rstrip("\n") for ln in f.readlines()[-n:]]
    except OSError:
        return []


def clear(conn, session: str | None = None, now: float | None = None) -> int:
    now = time.time() if now is None else now
    if session and session != "all":
        sid = store.resolve_session(conn, session)
        return conn.execute("UPDATE remote_grant SET revoked_at = ? WHERE revoked_at IS NULL AND expires_at > ? "
                            "AND session_id IN (?, ?)", (now, now, session, sid)).rowcount
    return conn.execute("UPDATE remote_grant SET revoked_at = ? WHERE revoked_at IS NULL AND expires_at > ?",
                        (now, now)).rowcount


def lines(conn, now: float) -> list[str]:
    """/pending·/grant 에 보일 살아 있는 허용."""
    from stoner import remote
    rows = conn.execute("SELECT session_id, category, granted_by, expires_at FROM remote_grant "
                        "WHERE expires_at > ? AND revoked_at IS NULL ORDER BY expires_at", (now,)).fetchall()
    return [t("🔓 {name}: '{kind}' 자동 허용 중 — {at} 까지 (누른 사람 {by})", name=remote._name(conn, sid), kind=kind,
              at=time.strftime("%H:%M", time.localtime(until)), by=by) for sid, kind, by, until in rows]


def channel_command(conn, rest: str, now: float) -> str:
    arg = rest.strip().lower()
    if arg in ("clear", "off"):
        return t("자동 허용 {n}개 끔", n=clear(conn, None, now))
    if arg == "log":
        return "\n".join(recent()) or t("자동 허용 기록 없음")
    if arg:
        return t("사용법: /grant (목록) · /grant log (최근 자동 허용) · /grant clear (모두 끄기)")
    return "\n".join(lines(conn, now)) or t("자동 허용 없음")


def main(session: str | None) -> None:
    """stoner grant --clear [세션|all]: 끄기만 (목록·만들기·늘리기는 채널에서만)."""
    conn = store.connect()
    with conn:
        n = clear(conn, session)
    print(t("자동 허용 {n}개 끔", n=n))
