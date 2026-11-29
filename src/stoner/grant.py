"""'이 세션 30분 같은 종류 허용' (규격: docs/spec/remote-answer-v1.md#같은-종류-허용).

채널 권한 확인 글의 두 번째 버튼(ra:<token>:g)을 누르면 그 확인을 허용하고 허용(grant)을 남김: (세션, 종류, 만료).
그 뒤 같은 세션의 같은 종류 도구 호출은 만료까지 PreToolUse hook(guard.check)이 확인 창 없이 허용하고 grant-allow.log 에 남김.

지키는 것
- 만드는 길은 하나: listen 이 확인한 사용자 버튼 누름(remote.answer_button → _answer, 버튼과 같은 검증: 허용 사용자·
  보낸 글·대화·1회용 상태). 에이전트 명령·MCP 도구·파일 쓰기로는 못 만듦 (DB 는 stoner 데이터 보호(guard.self_protect)
  안이고, stoner query 로 읽을 수 있는 표(query.TABLES)에도 없음). 에이전트가 쓸 수 있는 것은 끄기(stoner grant --clear)뿐.
- 줄 수 없는 것: 위험 분류(remote.classify)에 걸린 것(삭제·push·merge·강제·권한·비밀값·원격 실행·종료)·잘린 명령,
  stoner 를 부르는 명령·stoner 보호(self_protect)에 걸린 것, 외부로 내보내기(guard._OUTBOUND), 셸·인터프리터에 코드를 넘기는 것
  (shellscan._is_exec: bash -c·python·xargs 등), 돈·거래 낱말, dispatcher 세션, 다른 사람의 요청을 받아 보호 중인 세션.
  쓸 때도 같은 판정을 다시 거침 (허용 뒤에 위험해진 명령은 그대로 확인).
- 시간: 최대 30분 (remote_grant_min 으로 줄일 수만 있음). 끄기: stoner grant --clear [세션] · 채널 /grant clear.

종류
- Bash: 명령 이름 묶음 (git·uv·npm 등은 하위 명령까지: `uv run pytest`). 파이프 뒤 grep·head 같은 읽기 명령과 cd 는 뺌.
  새 명령의 이름 묶음이 허용한 묶음 안에 들면 같은 종류. 리다이렉트로 쓰는 곳은 그 세션 작업 폴더 안이어야 함 (confine).
- 파일 편집(Edit·Write·MultiEdit·NotebookEdit): 같은 작업 폴더(git worktree) 안 (confine.edit 조건 그대로).
- WebFetch: 같은 호스트 · MCP 도구: 같은 도구 이름 (stoner 자체 MCP 제외)."""
import json
import re
import time
from pathlib import Path
from urllib.parse import urlparse

from stoner import i18n, shellscan, store

_EN = {
    "이 세션 30분 같은 종류 허용": "Allow this kind for this session · 30 min",
    "이 세션 {min}분 같은 종류 허용": "Allow this kind for this session · {min} min",
    "✅ 허용함 · {name} 의 '{kind}' 를 {min}분 동안 자동 허용 (끄기: /grant clear)":
        "✅ Allowed · '{kind}' auto-allowed for {name} for {min} min (turn off: /grant clear)",
    "🔓 {name}: '{kind}' 자동 허용 중 — {at} 까지 (누른 사람 {by})":
        "🔓 {name}: '{kind}' auto-allowed until {at} (granted by {by})",
    "자동 허용 없음": "No active auto-allows",
    "자동 허용 {n}개 끔": "Turned off {n} auto-allow(s)",
    "사용법: /grant (목록) · /grant clear (모두 끄기)": "usage: /grant (list) · /grant clear (turn all off)",
    "같은 종류 자동 허용 (stoner): {kind} · {by} 가 {at} 에 허용":
        "Auto-allowed by grant (stoner): {kind} · granted by {by} at {at}",
}
t = i18n.translator(_EN)

ENABLED = "remote_grant"       # on(기본) | off: 버튼을 달지 않고 남은 허용도 쓰지 않음
MINUTES = "remote_grant_min"   # 허용 시간 (분, 1~30)
MAX_SEC = 1800.0
LOG = "grant-allow.log"
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")

# 하위 명령까지 봐야 종류가 갈리는 명령 (git status 와 git push 는 다른 종류). run·exec 는 한 낱말 더
_MULTI = {"git", "uv", "uvx", "npm", "npx", "pnpm", "yarn", "cargo", "go", "make", "docker", "gh", "pip", "pip3",
          "poetry", "just", "brew", "kubectl", "terraform", "helm", "pytest", "ruff", "mypy", "tox", "nox", "rustup"}
_RUNNERS = {"run", "exec", "x", "dlx", "tool"}
# 종류 묶음에서 빼는 것: 읽기만 하는 짧은 명령·이동 (uv run pytest | tail 도 uv run pytest 와 같은 종류)
# (readonly._check 를 통과할 때만 — sort -o·find -exec 같은 쓰기·실행 옵션이면 줄 수 없음)
_IGNORE = {"cd", "grep", "egrep", "fgrep", "rg", "head", "tail", "wc", "sort", "uniq", "cut", "tr", "cat", "echo",
           "printf", "true", "column", "nl", "jq", "sleep", "pwd", "ls"}
# 줄 수 없는 명령 이름 (대부분 위험 분류에도 걸리지만 이름으로 한 번 더)
_NEVER = {"rm", "rmdir", "unlink", "shred", "srm", "kill", "pkill", "killall", "shutdown", "reboot", "sudo", "doas",
          "su", "chmod", "chown", "launchctl", "defaults", "security", "crontab", "systemctl", "diskutil", "csrutil",
          "stoner", "ssh", "scp", "sftp", "rsync", "curl", "wget", "nc", "ncat", "netcat", "socat", "ftp", "eval",
          "exec", "source", ".", "env", "nohup", "open", "dd", "mkfs", "herdr", "cmux", "tmux", "screen", "orca",
          "claude", "codex", "gemini", "ln", "install", "truncate", "chflags", "xattr", "find", "git config"}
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

def _head_key(name: str, rest: list) -> str | None:
    if name not in _MULTI:
        return name
    words = [w.value for w in rest]
    subs = [w for w in words if not w.startswith("-")]
    if not subs:
        return name
    key = [name, subs[0]]
    if subs[0] in _RUNNERS and len(subs) > 1:
        key.append(subs[1])
    return " ".join(key)


def bash_heads(command: str, cwd: str | None, work: list[Path]) -> set[str] | None:
    """Bash 명령의 종류 (이름 묶음). 줄 수 없거나 판단 못 하면 None."""
    from stoner import confine, guard, readonly
    if not isinstance(command, str) or not command.strip() or len(command) > 4000:
        return None
    if guard._OUTBOUND.search(command) or guard._INLINE_CODE.search(command) or guard._SECRET_CMD.search(command) \
            or guard._TERM_INPUT.search(command) or guard._IRREVERSIBLE.search(command) or _MONEY.search(command):
        return None
    try:
        simples, subs = shellscan.lex(command)
    except (shellscan.Unparsed, ValueError, IndexError):
        return None
    if subs or not simples:
        return None
    if guard._SHELL_WRITE.search(command) and any(
            guard.instruction_path(p) or guard.secret_path(p)
            for p in (guard._norm(w, cwd if isinstance(cwd, str) else None) for w in guard._path_words(command))):
        return None  # 에이전트 지시·자동 실행·비밀값 파일을 쓸 수 있는 명령
    heads: set[str] = set()
    here = Path(cwd) if isinstance(cwd, str) and cwd else None
    for s in simples:
        if s.sep not in ("", "&&", "||", ";", "|", "\n") or shellscan._is_exec(s):
            return None
        words, k, args = s.words, 0, []
        while k < len(words):
            w = words[k]
            if isinstance(w, str):
                core = w.lstrip("0123456789&")
                if core in ("<<", "<<-"):
                    k += 1
                    continue
                target = words[k + 1] if k + 1 < len(words) and isinstance(words[k + 1], shellscan.Word) else None
                if target is None or target.vars or target.glob:
                    return None
                if core in (">", ">>", ">|") and target.value != "/dev/null":
                    if here is None or not confine.target_ok(guard._norm(target.value, str(here)), work):
                        return None  # 작업 폴더 밖에 씀
                elif core not in (">", ">>", ">|", ">&", "<&", "<"):
                    return None
                k += 2
                continue
            if w.vars or "$()" in w.value:
                return None  # 펼친 뒤의 값을 모름 (make $TARGET)
            args.append(w)
            k += 1
        if not args:
            return None
        head = args[0]
        if head.vars or head.glob or "$()" in head.value or "/" in head.value or shellscan._ASSIGN.match(head.value):
            return None
        if head.value in _NEVER or head.value in shellscan._PREFIX:
            return None
        if s.heredocs and head.value not in ("cat", "tee"):
            return None
        name, values = head.value, [a.value for a in args[1:]]
        if name in confine._WRITERS or (name == "sed" and any(v.startswith(("-i", "--in-place")) for v in values)):
            # 쓰는 명령은 쓰는 곳이 다 보이고 그 세션 작업 폴더 안이어야 함 (sed 허용이 ~/.zshrc 를 고치지 않게)
            ok = here is not None and (confine._writer(name, values, here, work) if name in confine._WRITERS
                                       else bool(confine._sed_inplace(values, here, work)))
            if not ok:
                return None
        elif name in _IGNORE and name != "cd" and (here is None or not readonly._check(name, values, here)):
            return None
        if name == "cd" and here is not None and len(values) == 1 and not values[0].startswith(("-", "+")):
            here = guard._norm(values[0], str(here))
        key = _head_key(name, args[1:])
        if key is None or key in _NEVER:
            return None
        heads.add(key)
    sig = {h for h in heads if h not in _IGNORE}
    return sig or heads


def category(tool: str, data: dict, cwd: str | None, work: list[Path]) -> str | None:
    """허용을 줄 수 있으면 종류 글 (예: 'Bash: uv run pytest'), 아니면 None. 위험 분류·stoner 보호 판정은 부르는 쪽이 먼저 함."""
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
    if tool == "WebFetch":
        url = data.get("url")
        host = urlparse(url).hostname if isinstance(url, str) else None
        return f"WebFetch: {host}" if host and not _MONEY.search(host) else None
    if tool.startswith("mcp__") and not tool.startswith("mcp__stoner__"):
        return None if _MONEY.search(tool.replace("_", " ")) else f"MCP: {tool}"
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


def audit(session_id: str, grant: dict, kind: str, tool: str, data: dict) -> None:
    """허용으로 자동 허용한 것마다 한 줄 (stoner log --file grant-allow). 실패해도 판정에는 영향 없음."""
    from stoner import remote
    from stoner.channels import redact
    what = remote.summarize(tool, data).split("\n\n", 1)[0] if tool == "Bash" else remote.summarize(tool, data)
    line = " ".join(what.split())[:300]
    granted = time.strftime("%m-%d %H:%M:%S", time.localtime(grant["created_at"]))
    try:
        with open(store.db_path().parent / LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {str(session_id)[:8]} grant#{grant['id']} "
                    f"[{kind}] by {grant['granted_by']} at {granted} · {tool}: {redact(line)}\n")
    except OSError:
        pass


def decision(grant: dict, kind: str) -> str:
    at = time.strftime("%H:%M", time.localtime(grant["created_at"]))
    reason = t("같은 종류 자동 허용 (stoner): {kind} · {by} 가 {at} 에 허용", kind=kind, by=grant["granted_by"], at=at)
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                              "permissionDecisionReason": reason}}, ensure_ascii=False)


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
    if arg:
        return t("사용법: /grant (목록) · /grant clear (모두 끄기)")
    return "\n".join(lines(conn, now)) or t("자동 허용 없음")


def main(session: str | None) -> None:
    """stoner grant --clear [세션|all]: 끄기만 (목록·만들기·늘리기는 채널에서만)."""
    conn = store.connect()
    with conn:
        n = clear(conn, session)
    print(t("자동 허용 {n}개 끔", n=n))
