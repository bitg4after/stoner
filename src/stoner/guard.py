"""다른 사람이 보낸 요청을 받은 세션의 도구 사용 제한 (규격: docs/spec/relay-v1.md#받은-세션-제한).

사용자가 승인한 peer 요청이 세션에 전달되면 그 세션에 표시(session_guard)가 붙고, 그 세션이 보낸 메시지와
그 메시지를 받은 세션으로 따라감 (store.SCHEMA 의 guard_* trigger). 표시가 붙은 세션의 도구 호출은 Claude PreToolUse hook 에서:
비밀값 읽기는 막고(deny), 외부로 내보내기·되돌리기 어려운 일·에이전트 지시·자동 실행 파일 쓰기는 사용자 확인(ask)을 받음.
표시와 상관없이 모든 세션에는 stoner 자기 보호(self_protect)만 적용: stoner DB·설정, 설치된 코드·실행 파일·launchd 등록을
건드리거나 listen 을 다시 띄우고 그 환경변수를 바꾸거나 키체인의 채널 토큰(stoner.*)을 다루면 사용자 확인(ask).
dispatcher 세션은 사람이 원격이라 확인 창을 누를 수 없으므로 ask 대신 deny 와 다른 방법 안내를 돌려줌.
stoner 데이터 폴더(DB·로그)는 dispatcher 도 직접 못 엶. 대신 기록을 읽는 stoner 명령(stoner query·stoner log --file:
허용한 표만·비밀값 가림)은 dispatcher 만 확인 없이 쓰고, 다른 세션은 표시가 붙었으면 차단·아니면 확인.
Bash 는 실제로 실행되는 글자만 판정 (shellscan.py: 메시지 명령의 본문·heredoc 글은 빼고 그 안의 $(…)·변수는 남김).
명령에 적힌 글자로 판정하므로 변수·인코딩으로 감춘 명령까지 잡지는 못함. 사용자 확인·승인 단계를 대신하지 않고 더하는 장치임.
표시가 없는 세션의 읽기만 하는 Bash 명령(readonly.py: stoner query·log·status 와 ls·grep·git log 등)은 확인 창 없이 허용
(설정 fast_read: allow 기본·quiet 는 확인만 안 띄우고 Claude Code 판정에 맡김·off). 허용할 때마다 auto-allow.log 에 남김.
Claude Code 의 deny·ask 규칙은 hook 의 allow 와 상관없이 그대로 적용됨."""
import ast
import fnmatch
import glob
import json
import os
import re
import secrets
import shlex
import time
from pathlib import Path

from stoner import i18n, readonly, shared, shellscan, store

_EN = {
    "차단 (권한 확인 생략 세션): {what}": "Blocked (worker with permission prompts skipped): {what}",
    "권한 확인 생략 모드로 띄운 작업 세션이라 확인 창 대신 거부함. 필요하면 dispatcher 에 회신해 "
    "사용자 확인을 받거나, 권한 생략 폴더(worker_permission_bypass_dirs) 밖에서 띄운 세션에 넘길 것.":
        "Denied instead of prompting: this worker was started with permission prompts skipped. If needed, reply to "
        "the dispatcher to get the user's confirmation, or hand the work to a session started outside "
        "worker_permission_bypass_dirs.",
    "일회 예외: stoner exception request '<이 명령>' → 승인 전용 대화에서 사용자가 승인하면 10분 안에 한 번 이 확인을 건너뜀":
        "One-time exception: stoner exception request '<this command>' → once the user approves it in the approval "
        "conversation, this check is skipped once within 10 minutes",
    "일상 stoner MCP 도구": "Routine Stoner MCP tool",
    "차단 (다른 사람의 요청을 받은 세션): {what}": "Blocked (this session received another person's request): {what}",
    "비밀값 읽기": "reading secrets",
    "stoner 데이터 읽기·쓰기": "reading or writing stoner data",
    "발신자 바꾸기": "changing the sender",
    "인터프리터 한 줄 실행": "inline interpreter code",
    "worktree 밖 경로": "path outside the worktree",
    "사용자 확인 필요 (다른 사람의 요청을 받은 세션): {what}":
        "Needs your confirmation (this session received another person's request): {what}",
    "보호 표시는 사용자만 풀 수 있음": "only the user can lift the guard",
    "외부로 내보내기": "sending data out",
    "되돌리기 어려운 작업": "hard-to-undo action",
    "터미널에 입력 넣기": "typing into a terminal",
    "에이전트 지시·자동 실행 파일 쓰기": "writing an agent instruction or auto-run file",
    "dispatcher 원칙 파일 쓰기": "writing the dispatcher principles file",
    "stoner 설정 변경": "changing stoner settings",
    "GitHub 이슈 올리기": "filing a GitHub issue",
    "사용자 확인 필요 (stoner 데이터·설정 보호): {what}": "Needs your confirmation (protecting stoner data and settings): {what}",
    "stoner 데이터": "stoner data",
    "낱말이 너무 많아 경로를 다 확인 못 함": "too many words to check every path",
    "명령이 너무 길어 확인 못 함": "command too long to check",
    "판정 중 오류로 끝내지 못함": "the check stopped on an error",
    "판정이 {s}초 안에 끝나지 않음": "check did not finish within {s} seconds",
    "glob 옵션을 바꾼 명령": "command changes glob options",
    "셸 문자열을 해석 못 함": "cannot read a shell command string",
    "셸 문자열이 너무 깊거나 많음": "shell command strings nested too deep or too many",
    "변수·치환으로 정한 명령": "command name comes from a variable or substitution",
    "인터프리터 코드를 판정 못 함": "cannot judge interpreter code",
    "셸 변수·치환이 코드에 들어감": "shell variable or substitution inside the code",
    "경로·명령을 만들어 씀": "builds a path or command at run time",
    "경로·명령이 글자 그대로가 아님": "path or command is not a literal",
    "실행 등록": "registering a run",
    "stoner listen 다시 띄우기·실행 환경 변경": "restarting stoner listen or changing its environment",
    "stoner 채널 토큰(키체인)": "stoner channel token (keychain)",
    "stoner 설치 코드·실행 파일·launchd 등록": "installed stoner code, launcher or launchd registration",
    "읽기 전용 명령 (stoner): {rule}": "Read-only command (stoner): {rule}",
    "보호 중인 세션 없음": "no guarded sessions",
    "보호 중인 세션 (다른 사람의 요청 또는 Slack relay 로 받은 요청):":
        "Guarded sessions (received another person's request or a request via the Slack relay):",
    "차단 (Slack relay 로 받은 요청이라 보호 중인 세션): {what}":
        "Blocked (guarded because this session got its request via the Slack relay): {what}",
    "사용자 확인 필요 (Slack relay 로 받은 요청이라 보호 중인 세션): {what}":
        "Needs your confirmation (guarded because this session got its request via the Slack relay): {what}",
    "풀기: stoner guard --off <세션 ID|all>": "lift: stoner guard --off <session id|all>",
    "보호 해제: {n}개 세션": "guard lifted: {n} session(s)",
    "dispatcher 세션이라 확인 창 대신 거부함 (사용자가 원격이라 창을 누를 수 없음). 다른 방법: "
    "조회는 stoner inbox --all · stoner status · stoner who · stoner search, "
    "설정·데이터 변경이나 확인이 필요한 일은 채널로 사용자 확인을 받은 뒤 작업 세션에 넘길 것 "
    "(stoner send --kind handoff --to new). 지시서는 작업 폴더 .brief/ 에.":
        "Denied instead of a confirmation prompt because this is the dispatcher (the user is remote and cannot answer it). "
        "Instead: query with stoner inbox --all · stoner status · stoner who · stoner search; for setting or data "
        "changes or anything needing confirmation, get the user's OK on the channel and hand it to a working session "
        "(stoner send --kind handoff --to new). Put briefs in the work folder's .brief/.",
    "stoner 기록은 명령이나 MCP로 조회: stoner log --msg <id> (배달·깨우기·답장) · "
    "stoner log --delivery · stoner log --file listen · stoner net status <id> (agentnet tx·확인 블록) · "
    "stoner query \"SELECT …\" (읽기 전용, 읽을 수 있는 표는 stoner query --tables)":
        "Read stoner records through commands or MCP: "
        "stoner log --msg <id> (delivery, wakes, replies) · "
        "stoner log --delivery · stoner log --file listen · stoner net status <id> (agentnet tx, confirmed block) · "
        "stoner query \"SELECT …\" (read-only; readable tables: stoner query --tables)",
}
t = i18n.translator(_EN)

DENY, ASK = "deny", "ask"
RELAY = "relay"  # 사람 ID 대신 붙는 표시: relay 로 온 사용자 본인 명령 (relay 응답은 위조될 수 있음, ingress.RELAY_GUARD)

# ---------- A. 비밀값 ----------
_HOME_SECRETS = (".aws", ".ssh", ".gnupg", ".kube/config", ".docker/config.json", ".netrc", ".git-credentials",
                 ".npmrc", ".pypirc", ".config/gh", ".claude/.credentials", ".codex/auth.json")
_SECRET_NAME = re.compile(
    r"^(?:\.env(?:\.(?!example$|sample$|template$|dist$)[\w.-]+)?"
    r"|(?:\w+[_.-])?credentials?(?:\.(?:json|ya?ml|toml|txt|csv|ini))?"
    r"|(?:client_)?secrets?(?:\.(?:json|ya?ml|toml|txt|env|ini))?"
    r"|id_(?:rsa|ed25519|ecdsa|dsa)(?:\.pub)?|.+\.(?:pem|key|p12|pfx|keystore|jks))$", re.I)
_SECRET_CMD = re.compile(
    r"\bsecurity\s+(?:find-(?:generic|internet)-password|dump-keychain|export)\b"
    r"|\bgh\s+auth\s+(?:token|status\b[^\n;|&]*(?:-t\b|--show-token))"
    r"|\baws\s+(?:configure\s+(?:get|export-credentials)|secretsmanager\s+get-secret-value"
    r"|ssm\s+get-parameters?\b[^\n;|&]*--with-decryption|sts\s+get-session-token)"
    r"|\bkubectl\s+(?:get|describe)\s+secrets?\b|\bop\s+(?:read|item\s+get)\b"
    r"|(?:^|[\n;&|(]\s*)(?:printenv|env|export\s+-p|set)\s*(?:$|[\n;&|)])"
    r"|\$\{?\w*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|CREDENTIAL)\w*")

# ---------- B·C. 외부로 내보내기 · 되돌리기 어려운 일 ----------
_OUTBOUND = re.compile(
    r"\bgit\s+push\b|\bgh\s+(?:pr\s+(?:create|merge|comment|review|edit|close|ready)|issue\s+(?:create|comment|edit|close)"
    r"|release\s+(?:create|upload|edit)|gist\s+create|repo\s+(?:create|delete|edit)|secret\s+set|workflow\s+run)\b"
    r"|\bgh\s+api\b[^\n;|&]*(?:-X\s*(?:POST|PUT|PATCH|DELETE)|--method\s+(?:POST|PUT|PATCH|DELETE)|\s-[fF]\s|--field|--raw-field|--input)"
    r"|\bcurl\b[^\n;|&]*(?:\s-d|\s--data|\s-F\s|\s--form|\s-T\s|\s--upload-file|\s--json|-X\s*(?:POST|PUT|PATCH|DELETE)|--request\s+(?:POST|PUT|PATCH|DELETE))"
    r"|\bwget\b[^\n;|&]*--(?:post-data|post-file|method|body-data|body-file)"
    r"|\b(?:scp|sftp|nc|ncat|netcat|socat|ftp)\s|\brsync\b[^\n;|&]*\s[\w.@-]+:"
    r"|\baws\s+s3\s+(?:cp|sync|mv)\b|\baws\s+s3api\s+put-object\b|\bdocker\s+push\b|\bnpm\s+publish\b"
    r"|\btwine\s+upload\b|\buv\s+publish\b|\bcargo\s+publish\b"
    r"|\b(?:twg|acli)\b[^\n;|&]*\b(?:create|update|transition|delete|comment|link|assign|edit)\b"
    r"|\|\s*(?:ba|z|da)?sh\b|\beval\s", re.I)
# base64 디코딩은 외부 전송 명령을 글자 판정에서 숨기는 대표 수단 → 기본은 확인. 출력이 실행될 수 없는 모양만 통과 (허용 목록):
#   맨 바깥 파이프 끝에서 출력만 보거나 파일에 씀 (`… | base64 -d`, `| base64 -d | jq …`, `> 파일`).
#   변수 대입(`x=$(… | base64 -d)`)은 뒤에서 ${x:-}·$($x)·${!y} 처럼 실행될 길이 많아 허용하지 않음
_DECODE = r"\bbase64\s+(?:-d|--decode|-D)\b"
_DECODE_RE = re.compile(_DECODE, re.I)
_PLAIN = r"[^\s|;&<>()`$'\"]+"
_DECODE_TAIL = re.compile(rf"(?:\s+{_PLAIN})*(?:\s*\|\s*(?:jq|head|tail|wc|cat|less|more|grep|xxd|od|hexdump|shasum|sha256sum|md5sum"
                          rf"|md5|file|sort|uniq|tr|cut|tee)\b(?:\s+{_PLAIN})*)*(?:\s*\d?>>?\s*{_PLAIN})?\s*", re.I)
# 터미널 pane·탭에 글·키를 넣는 명령. 표시가 붙은 세션이 자기 pane 에 프롬프트를 넣으면 사용자 입력으로 보여 relay 표시가 풀리고
# (on_prompt), 다른 세션 pane 에 넣으면 표시 없이 일을 시킴 → 확인
_TERM_INPUT = re.compile(r"\bherdr\b[^\n;|&]*\b(?:agent\s+(?:prompt|send-keys?)|pane\s+(?:send-(?:text|keys?)|run))\b"
                         r"|\bcmux\b[^\n;|&]*\bsend(?:-key|-text)?\b|\btmux\b[^\n;|&]*\b(?:send-keys|send|paste-buffer)\b"
                         r"|\bscreen\b[^\n;|&]*\s-X\s+stuff\b|\borca\b[^\n;|&]*\bterminal\s+send\b", re.I)


def _shell_marks(cmd: str) -> tuple[list[tuple[str, ...]], list[int]]:
    """글자마다 감싼 문맥(' " $( <( ` 의 쌓임)과, 맨 바깥에서 문장을 나누는 자리(; && || & 줄바꿈)."""
    stack: list[str] = []
    ctx: list[tuple[str, ...]] = []
    cuts: list[int] = []
    i = 0
    while i < len(cmd):
        c, top = cmd[i], (stack[-1] if stack else None)
        ctx.append(tuple(stack))
        if top == "'":
            if c == "'":
                stack.pop()
        elif c == "\\":
            ctx.append(tuple(stack))
            i += 2
            continue
        elif top == '"' and c == '"':
            stack.pop()
        elif top == "`" and c == "`":
            stack.pop()
        elif c in "$<" and cmd[i + 1:i + 2] == "(":
            stack.append(c + "(")
            ctx.append(tuple(stack))
            i += 2
            continue
        elif c == ")" and top in ("$(", "<("):
            stack.pop()
        elif top == '"':
            pass
        elif c in "'\"`":
            stack.append(c)
        elif not stack and (c in ";\n" or (c == "&" and cmd[i + 1:i + 2] != ">" and cmd[i - 1:i] not in (">", "<"))
                            or (c == "|" and cmd[i + 1:i + 2] == "|")):
            cuts.append(i)
        i += 1
    return ctx, cuts


def _segment(cuts: list[int], pos: int, size: int) -> tuple[int, int]:
    start = max([c + 1 for c in cuts if c < pos], default=0)
    end = min([c for c in cuts if c >= pos], default=size)
    return start, end


def _decode_runs(cmd: str) -> bool:
    """디코딩 결과가 실행될 수 있는 모양이면 True (허용 목록 밖은 모두 True)."""
    ctx, cuts = _shell_marks(cmd)
    for m in _DECODE_RE.finditer(cmd):
        here = ctx[m.start()] if m.start() < len(ctx) else ()
        _, end = _segment(cuts, m.start(), len(cmd))
        if not here:
            if not _DECODE_TAIL.fullmatch(cmd[m.end():end]):
                return True
            continue
        return True  # $(…)·<(…)·`…`·따옴표 안: 결과가 명령·인자로 쓰일 수 있음
    return False


_IRREVERSIBLE = re.compile(
    r"\brm\s+(?:-\w*[rR]\w*\s+)+(?:[^\n;|&]*\s)?(?:/|~|\$HOME|\.\.)"
    r"|\bgit\s+(?:reset\s+--hard|branch\s+-D|clean\s+-\w*f|checkout\s+--\s+\.|stash\s+(?:drop|clear)|worktree\s+remove\s+--force)"
    r"|\bkubectl\s+(?:apply|delete|patch|replace|scale|rollout|edit|create|annotate|label)\b"
    r"|\bterraform\s+(?:apply|destroy|import|state\s+(?:rm|mv))\b|\bhelm\s+(?:install|upgrade|uninstall|rollback)\b"
    r"|\baws\s+\S+\s+(?:delete|terminate|remove|put|update)-", re.I)
_STONER_SETTING = re.compile(r"\bstoner\s+(?:config\s+set|channel|uninstall|remove|install-\w+|setup|role\s+(?:set|unset)"
                             r"|update\b[^\n;|&]*--source)\b")
# stoner bug 는 공개 레포에 이슈를 올림. 터미널 확인(isatty)은 pty 로 감싸면 넘을 수 있어 모든 세션에서 사용자 확인.
# 초안만 만드는 --dry-run·목록 --list/-v·해결 표시 --clear·--help 는 그대로 — 단 실제 인자(따옴표를 푼 낱말)로 볼 때만
# ("x --dry-run" 처럼 설명 글 속 글자로는 빠지지 않음, bug_file_reason)
_STONER_BUG = re.compile(r"\bstoner(?:\.entry)?\s+bug\b")
_BUG_SAFE_OPTS = {"--dry-run", "--list", "--clear", "--help", "-h", "--verbose", "-v"}


def bug_file_reason(command: str) -> str | None:
    """명령에 이슈를 올릴 수 있는 stoner bug 가 있으면 그 부분, 없으면 None. 인자는 셸처럼 나눠 옵션 낱말만 봄."""
    for m in _STONER_BUG.finditer(command):
        # 셸처럼: '\'+줄바꿈은 이어지는 줄(합침), 따옴표 밖 줄바꿈은 ; & | 와 같이 명령 경계
        rest = command[m.end():].replace("\\\n", "")
        lex = shlex.shlex(rest, posix=True, punctuation_chars=";&|\n")
        lex.whitespace = " \t\r"
        lex.whitespace_split = True
        try:
            args = []
            for tok in lex:
                if tok and set(tok) <= set(";&|\n"):
                    break
                args.append(tok)
        except ValueError:  # 따옴표가 안 닫힘 → 판단 못 하면 확인
            return m.group(0)
        opts = []
        for a in args:
            if a == "--":  # 그 뒤는 모두 설명 글
                break
            if a.startswith("-"):
                opts.append(a.split("=", 1)[0])
        if not any(o in _BUG_SAFE_OPTS for o in opts):
            return m.group(0)
    return None


# _STONER_UNGUARD·_STONER_SELF 는 앞에 \b 를 두지 않음: 옵션에 붙여 쓴 값(git grep -O'stoner config set …')도 잡게
_STONER_UNGUARD = re.compile(r"stoner\s+guard\b[^\n;|&]*--off\b")
# 사용자 승인 원격 실행 등록 (userrun.py): 다른 사람의 요청을 받은 세션은 못 함. 등록자 이름(--from)이나 시간차로 피하지 못하게
# 실제 호출 시점이 아니라 hook 이 보는 명령 글자로 막음
_STONER_RUN = re.compile(r"\bstoner\s+run\s+request\b")
# 모든 세션에 적용 (표시 없어도): 신뢰 판정(허용 사용자·승인 상태·실행 명령)이 같은 사용자 권한으로 쓸 수 있는 DB 값이라,
# 세션 하나가 DB·설정을 고치면 권한 확인 창 밖(다른 세션·외부 채널·launchd 의 listen)으로 번짐 (보안 #14)
_STONER_SELF = re.compile(r"stoner\s+(?:config\s+set|role\s+(?:set|unset)|channel"
                          r"|net\s+(?:init|console|register|rotate|revoke|stamp|vault|resolve)"  # agentnet: 키·체인·승인을 바꾸는 명령
                          r"|update\b[^\n;|&]*--source)\b")  # 다른 곳의 install.sh 로 stoner 자체를 바꿔 끼움
_DB_BY_INTERPRETER = re.compile(r"\b(?:sqlite3|python[\d.]*|ruby|node|perl)\b.*stoner\.db", re.S)
# DB·로그 내용을 읽어 주는 stoner 명령 (query.py·trail.tail). dispatcher 가 아닌 세션: 표시가 붙었으면 차단, 아니면 확인
# Only these complete commands are public fast reads for a marked session.
_PUBLIC_LOOKUP = re.compile(r"stoner[ \t]+(?:query[ \t]+--tables|status(?:[ \t]+--board)?|log(?:[ \t]+-n[ \t]+[0-9]+)?)")
_STONER_DATA_READ = re.compile(r"\bstoner\s+(?:query\b|log\b[^\n;|&]*?\s--file\b)")
# 표시 없는 세션의 확인 대상은 SQL 로 표를 읽는 query 만. log --file 은 정해진 로그(trail.LOGS)의 끝부분을 비밀값을 가려
# 보여 주는 읽기 전용 명령이고 안내문이 권하는 명령이라, 반복문·파이프 안에서도 확인하지 않음 (표시가 붙은 세션은 그대로 차단)
_STONER_SQL_READ = re.compile(r"\bstoner\s+query\b")
# launchd 로 도는 listen 을 다시 띄우거나 그 환경변수를 바꾸는 것: 파일을 고치지 않고도 listen 이 다른 주소·코드로 뜨게 됨
# (launchctl setenv 는 그 뒤에 뜨는 모든 launchd 프로세스에 들어감)
_LISTEN_CONTROL = re.compile(r"\bstoner\s+listen\b[^\n;|&]*--restart\b|\blaunchctl\s+(?:setenv|unsetenv)\b"
                             r"|\blaunchctl\s+\S+[^\n;|&]*\bdev\.stoner\.")
# 예외: listen·watchdog 상태 보기와 같은 코드로 다시 띄우기는 dispatcher·작업 세션 모두 확인 없이 (2026-12-10 사용자 요청).
# 이 정확한 한 줄 형태만 (자기 uid, 다른 낱말·연결·리다이렉트 없음). 코드·환경을 바꾸지 않으므로 _LISTEN_CONTROL 의 위험과 다름
_LISTEN_SERVICE_OK = re.compile(r"(?:/bin/)?launchctl[ \t]+(?:print|kickstart[ \t]+-k)[ \t]+gui/(\d+)/dev\.stoner\.(?:listen|watchdog)")


def listen_service_ok(raw: str) -> bool:
    m = _LISTEN_SERVICE_OK.fullmatch(raw.strip())
    return bool(m) and int(m.group(1)) == os.getuid()


# stoner 채널 토큰(키체인 stoner.*)을 읽거나 바꾸는 것: 토큰이 있으면 봇으로 승인 요청 글을 고치거나 다른 봇으로 바꿔 끼울 수 있음
# (사용자 승인 원격 실행 재리뷰 2026-11-27 G). 키체인 전체를 내보내는 명령도 같음. 표시가 붙은 세션은 _SECRET_CMD 가 이미 막음
_STONER_KEYCHAIN = re.compile(r"\bsecurity\s+[\w-]+\b[^\n;|&]*\bstoner\.\w|\bsecurity\s+(?:dump-keychain|export)\b")
LAUNCHD_PREFIX = "dev.stoner."  # install.py 의 launchd 등록 이름 (sync·listen·watchdog)
# 표시가 붙은 세션의 발신자 바꾸기 (보안 #15): 발신자로 표시를 따라 붙이므로 --from·세션 환경변수를 바꾸면 표시가 끊김
_STONER_SEND = re.compile(r"\bstoner\s+send\b")
_SENDER_ENV = re.compile(r"\bCLAUDE_CODE_SESSION_ID\b|\benv\s+(?:-\w*[iu]\b|--ignore-environment|--unset)")
_FROM = re.compile(r"--from(?:=|\s+)(\S+)")
# 명령 글자에 대상이 드러나지 않는 코드 실행 (경로·명령 판정을 못 함)
_INLINE_CODE = re.compile(r"\b(?:python[\d.]*|node|ruby|perl|php|deno|bun)(?:\s+-[A-Za-z]+)*?\s+(?:-[A-Za-z]*[ce]|--eval)\b"
                          r"|\bosascript\b|\bswift\s+-e\b")
PENDING_SEC = 10  # 표시가 붙은 세션이 stoner 를 부른 뒤 이 안에 생긴 메시지는 발신자와 상관없이 표시 (store guard_on_pending)

# ---------- D. 에이전트 지시·자동 실행 파일 ----------
_INSTRUCTION_NAMES = {"CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", "GEMINI.md", ".mcp.json", ".envrc",
                      "mise.toml", ".mise.toml", "mise.local.toml", ".mise.local.toml", ".gitconfig",
                      ".zshrc", ".zprofile", ".zshenv", ".zlogin", ".bashrc", ".bash_profile", ".profile"}
_INSTRUCTION_DIRS = ("/.claude/", "/.codex/", "/.gemini/", "/.git/hooks/", "/Library/LaunchAgents/", "/.config/fish/")
_WRITE_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
_READ_TOOLS = ("Read", "Grep", "Glob", "NotebookRead", "LS")
_LIST_TOOLS = ("Glob", "LS")  # 파일 이름만 봄
# 이름·크기만 보는 명령: 파일 내용을 읽거나 쓰지 않아서 stoner 데이터 폴더여도 확인 안 함.
# 명령 치환·리다이렉트·파이프(`| xargs cat`)·`&` 가 섞이면 내용을 읽거나 쓸 수 있으므로 해당 안 됨. /dev/null·fd 로 보내는 출력은 무시
_LIST_ONLY = re.compile(r"\s*(?:ls|stat|du|tree)(?:\s|$)")
_NULL_REDIRECT = re.compile(r"\d?>\s*/dev/null|\d?>&\d")
_SEGMENT = re.compile(r"&&|\|\||[;\n]")
_SHELL_WRITE = re.compile(r">|\btee\b|\bsed\s+-i|\b(?:cp|mv|ln|rm|install|touch|truncate|chmod|perl|python3?|ruby|node)\b")
# MCP 도구 이름의 낱말에 이런 말이 있으면 바깥에 쓰는 도구로 봄 (stoner 자체 MCP 는 stoner 의 받는 사람 정책을 따름)
_MCP_WRITE = {"send", "create", "update", "edit", "delete", "remove", "post", "publish", "transition", "add", "upload",
              "write", "merge", "push", "comment", "share", "schedule", "apply", "execute", "run", "trigger", "invite",
              "move", "rename", "set", "archive", "forward", "reply", "upsert", "append", "trash", "restore", "resolve"}
FAST_READ = "fast_read"  # allow(기본): 읽기만 하는 명령은 확인 없이 허용 · quiet: stoner 확인만 안 띄움 · off: 예전처럼
FAST_READ_MODES = ("allow", "quiet", "off")
EVALUATOR = "guard_evaluator"  # Bash 판정기: legacy(기본) | table (M4 guard_policy, 터미널 승인한 값일 때만)


def evaluator(conn) -> str:
    """hook 이 쓸 Bash 판정기. table 은 사람이 터미널에서 승인한 값일 때만 (세션·스크립트가 쓴 값이면 legacy 그대로).
    legacy 로 되돌리기는 승인 없이 됨."""
    value = store.get_setting(conn, EVALUATOR, "legacy").strip()
    return "table" if value == "table" and store.command_approved(conn, EVALUATOR, value) else "legacy"


def provenance(conn, session_id: str) -> str:
    """판정 표의 세션 출처: dispatcher · marked(다른 사람의 요청을 받은 세션) · unmarked. check 와 같은 기준."""
    sid = store.resolve_session(conn, session_id)
    if is_dispatcher(conn, sid, session_id):
        return "dispatcher"
    return "marked" if guarded(conn, sid) else "unmarked"


def fast_read_mode(conn) -> str:
    value = store.get_setting(conn, FAST_READ, "allow").strip().lower()
    return value if value in FAST_READ_MODES else "off"
SAFE_MCP = "remote_safe_mcp"  # _MCP_WRITE 판정을 건너뛸 MCP 도구 이름 (쉼표로, 이름 전체 일치. 예: "mcp__x__execute_code")


def _home() -> Path:
    return Path.home()


def _norm(raw: str, cwd: str | None) -> Path:
    raw = raw.replace("$HOME", str(_home())).replace("${HOME}", str(_home()))
    p = Path(raw).expanduser()
    if not p.is_absolute() and cwd:
        p = Path(cwd) / p
    try:
        return p.resolve()
    except (OSError, RuntimeError):
        return p


def _protected_dirs() -> list[Path]:
    home = _home()
    dirs = [home / s for s in _HOME_SECRETS] + [store.stoner_home(), store.data_dir()]
    return [d.resolve() if d.exists() else d for d in dirs]


def _reports(path: Path) -> bool:
    """stoner report 폴더: 채널로 보내려고 만든 결과물이라 보호하지 않음 (dispatcher 의 report 저장·첨부)."""
    d = store.data_dir() / "reports"
    return _under(path, d.resolve() if d.exists() else d)


def secret_path(path: Path) -> bool:
    return _secret_label(path) is not None


def _secret_label(path: Path) -> str | None:
    """표시 세션이 읽고 쓰면 막을 경로의 사유. stoner 폴더는 비밀값이 아니라(토큰은 키체인) 대화 원문·실행 설정이라 따로 표시."""
    if _reports(path):
        return None
    s = str(path)
    for d in _protected_dirs():
        if s == str(d) or s.startswith(str(d) + "/") or (d.name.startswith(".credentials") and s.startswith(str(d))):
            return t("stoner 데이터 읽기·쓰기") if d in _stoner_dirs() else t("비밀값 읽기")
    return t("비밀값 읽기") if _SECRET_NAME.match(path.name) else None


def _stoner_dirs() -> list[Path]:
    return [d.resolve() if d.exists() else d for d in (store.stoner_home(), store.data_dir())]


def principles_path(conn) -> Path | None:
    """설정된 dispatcher 원칙 파일 (상대 경로는 dispatcher_cwd, 없으면 작업 폴더 기준). 비었거나 off 면 None.
    다음 dispatcher 의 시작 안내문에 들어가므로 에이전트가 고치면 확인 (self_protect)."""
    raw = store.get_setting(conn, "dispatcher_principles", "").strip()
    if not raw or raw.lower() in ("off", "none"):
        return None
    p = Path(raw).expanduser()
    if not p.is_absolute():
        base = store.get_setting(conn, "dispatcher_cwd", "").strip()
        p = (Path(base).expanduser() if base else Path(store.work_root())) / p
    try:
        return p.resolve()
    except (OSError, RuntimeError):
        return p


# mise 가 읽는 설정 ([hooks]·[tasks] 가 폴더에 들어올 때 코드를 실행): mise[.<env>][.local].toml·.mise…,
# .mise/·mise/ 폴더(~/.config/mise 포함)의 config[.<env>][.local].toml
_MISE_FILE = re.compile(r"\.?mise(?:\.[\w-]+)?\.toml")
_MISE_DIR_FILE = re.compile(r"config(?:\.[\w-]+)?\.toml")


def instruction_path(path: Path) -> bool:
    s = str(path)
    return (path.name in _INSTRUCTION_NAMES or any(d in s for d in _INSTRUCTION_DIRS) or s.endswith("/.git/config")
            or bool(_MISE_FILE.fullmatch(path.name))
            or (path.parent.name in (".mise", "mise") and bool(_MISE_DIR_FILE.fullmatch(path.name))))


def _words(command: str) -> list[str]:
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=";&|<>()")
        lex.whitespace_split = True
        return list(lex)
    except ValueError:
        return command.split()


def _path_words(command: str) -> list[str]:
    """명령 안에서 경로처럼 보이는 낱말 (옵션 값 `--x=경로` 도 포함)."""
    out = []
    for w in _words(command):
        w = w.split("=", 1)[1] if w.startswith("-") and "=" in w else w
        if w and not w.startswith("-") and ("/" in w or "." in w or w.startswith("~")):
            out.append(w)
    return out


# 경로처럼 안 보이는 낱말을 작업 폴더에서 찾아보는 상한 (넘으면 확인 쪽으로, native hook 은 Python 에 넘김).
# 모두 cwd 에 있으면 낱말마다 realpath 라서 2만 개면 2.5초 → 5천 (native hook 의 MAX_BARE_WORDS 와 같게)
MAX_BARE_WORDS = 5_000
# glob 낱말(`cat r*`)을 cwd 에서 펼친 결과의 상한 (모든 낱말 합. 넘으면 확인, native hook 은 Python 에 넘김)
MAX_GLOB_MATCHES = 5_000
# glob 낱말 수 상한 (넘으면 확인, native hook 은 Python 에 넘김). 낱말마다 패턴을 맞춰 보므로 지연 상한
MAX_GLOB_WORDS = 1_000


def _bash_glob(word: str, classes: str = ":=.") -> str:
    """bash 대괄호 문법을 fnmatch 가 같은 이름(또는 더 넓게)에 맞게 고침: 맨 앞 `^` 는 bash 에서도 부정이라 `!` 로,
    POSIX 클래스 `[:alpha:]`·동치 `[=r=]`·조합 `[.r.]` 가 든 묶음은 통째로 `?` (아무 글자 하나 — 더 넓게 맞음).
    닫히지 않은 `[` 는 그대로 (fnmatch 도 글자로 봄). native hook 의 bash_glob 과 같은 규칙.
    classes: 묶음 안에서 클래스로 읽을 표시 — bash 는 ":=." , zsh 는 ":" 만 (`[.x.]`·`[=x=]` 를 글자로 봄, _glob_words)."""
    out, i, n = [], 0, len(word)
    while i < n:
        c = word[i]
        i += 1
        if c != "[":
            out.append(c)
            continue
        j = i + (i < n and word[i] in "!^")
        j += j < n and word[j] == "]"
        cls = False
        while j < n and word[j] != "]":
            if word[j] == "[" and j + 1 < n and word[j + 1] in classes and (end := word.find(word[j + 1] + "]", j + 2)) >= 0:
                cls, j = True, end + 2
            else:
                j += 1
        if j >= n:
            out.append("[")
            continue
        body = word[i:j]
        out.append("?" if cls else "[" + ("!" + body[1:] if body.startswith("^") else body) + "]")
        i = j + 1
    return "".join(out)


# 한 호출의 `**` 낱말들이 함께 쓰는 상한 (명령 전체에 한 번, 넘으면 확인, native hook 은 Python 에 넘김):
# MAX_GLOB_DIRS 는 새로 읽은 폴더 수(폴더마다 한 번만 읽음), MAX_GLOB_VISITS 는 모든 낱말이 본 폴더 수의 합
# (읽어 둔 목록을 다시 훑는 값싼 일의 상한 — 낱말마다 읽기 예산을 빼면 낱말 6개·폴더 3,661개에 확인이 났음, #150 재리뷰).
# 낱말 하나가 보는 폴더는 MAX_GLOB_MATCHES 까지 (_Walk)
MAX_GLOB_DIRS = 20_000
MAX_GLOB_VISITS = 100_000
# 판정 하나(셸 문자열 안까지)의 마감 시간(초). 넘으면 확인 — hook timeout(5초)에 걸리면 Claude Code 는 막지 않고
# 그대로 실행하므로, 어디서 느려지든 그 전에 확인을 냄 (#156 리뷰). native hook 의 MAX_GUARD_SECS 와 같게
MAX_GUARD_SECONDS = 3
# PreToolUse 판정 전체의 감시 시계(초, check_in_time): `**` 마감이 안 걸리는 곳(realpath·shlex…)에서 느려져도 넘으면
# 확인. Python 시작(~0.3초)·Rust hook 이 넘기기 전 시간을 더해도 hook timeout(5초) 안에 끝나게 (#156 재리뷰)
WATCHDOG_SECONDS = 3.2
# 명령 길이 상한 (heredoc 본문 뺌, 셸 문자열 안도): 넘으면 분석하지 않고 확인. native hook 은 넘김 (hook.rs too_large).
# 낱말은 공백으로 나눈 수 (shlex 낱말보다 많거나 같음)
MAX_COMMAND_WORDS = 10_000
MAX_COMMAND_BYTES = 200_000


def _too_large(command: str) -> bool:
    text = _strip_heredocs(command)
    return len(text.encode()) > MAX_COMMAND_BYTES or len(text.split()) > MAX_COMMAND_WORDS


class _Walk:
    """zsh `**/`·`***/` 가 보는 폴더들. 폴더마다 아래 폴더 목록을 한 번만 읽어 두고(낱말마다 트리를 다시 훑으면 `**`
    낱말 1,000개에 75초), 새로 읽은 폴더 수를 MAX_GLOB_DIRS, 본 폴더 수를 MAX_GLOB_VISITS 에서 뺌.
    native hook 의 Walk 와 같음 (dots 는 Python 만 — glob 옵션을 켠 명령은 native 가 넘김)."""

    def __init__(self) -> None:
        self.reads, self.visits = MAX_GLOB_DIRS, MAX_GLOB_VISITS
        self.children: dict[tuple[str, bool, bool], list[str]] = {}
        # 셸 문자열(`bash -c '…'`) 안까지 한 판정이 함께 쓰는 것: 폴더 목록, 남은 셸 문자열 수, 마감 시간 (#156 리뷰)
        self.listing: dict[str, list[str]] = {}
        self.scripts = MAX_SHELL_SCRIPTS
        self.deadline = time.monotonic() + MAX_GUARD_SECONDS

    def expired(self) -> bool:
        return time.monotonic() > self.deadline

    def subdirs(self, dirs: list[str], follow: bool, dots: bool = False) -> list[str] | None:
        """dirs 와 그 아래 모든 폴더. 숨김 이름은 dots 일 때만, follow 면 폴더 링크도. 이 낱말이 본 폴더가
        MAX_GLOB_MATCHES 를 넘거나 명령 전체의 읽기·방문 예산을 다 쓰면 None (다 못 훑음)."""
        out, todo = [], list(dirs)
        while todo:
            d = todo.pop()
            out.append(d)
            if len(out) > MAX_GLOB_MATCHES or len(out) > self.visits or self.expired():
                return None
            if (kids := self.children.get((d, follow, dots))) is None:
                if (reads := self.reads - 1) < 0:
                    return None
                self.reads = reads
                try:
                    with os.scandir(d or "/") as it:
                        kids = [f"{d}/{e.name}" for e in it
                                if (dots or e.name[0] != ".") and e.is_dir(follow_symlinks=follow)]
                except OSError:
                    kids = []
                self.children[(d, follow, dots)] = kids
            todo += kids
        self.visits -= len(out)
        return out


def _glob_expand(pattern: str, base: str, cap: int, listing: dict[str, list[str]], walk: _Walk,
                 dots: bool = False) -> list[str] | None:
    """glob.glob(base 기준) 처럼 펼친 경로들. `*?[` 가 든 조각은 폴더 목록에서 맞는 이름(숨김은 조각이 `.` 으로 시작할
    때나 dots 일 때만), 다른 조각은 그대로 붙이고 마지막 조각만 있는지 봄. 폴더 목록은 listing 에 한 번만 읽어 둠
    (낱말이 많아도 같은 폴더를 다시 안 읽음). 이름만 읽음. cap 을 넘으면 None. native hook 의 glob_expand 와 같은 방식."""
    cur = ["" if pattern.startswith("/") else base]
    comps = [c for c in pattern.split("/") if c]
    for n, comp in enumerate(comps):
        if walk.expired():  # 판정 전체 마감 시간 (MAX_GUARD_SECONDS)
            return None
        deep: list[str] = []
        if comp in ("**", "***"):
            # zsh 여러 단계: 0단계 포함 모든 아래 폴더 (숨김 폴더는 dots 일 때만, `***` 만 폴더 링크를 따라감).
            # 마지막 조각이면(`**/`·`**`) 그 폴더들과 `*` 에 맞는 것 모두
            if (deep := walk.subdirs(cur, comp == "***", dots)) is None:
                return None
            if n < len(comps) - 1:
                cur = deep
                continue
        if glob.has_magic(comp):
            match, nxt = re.compile(fnmatch.translate(comp)).match, deep
            for d in cur:
                if (names := listing.get(d)) is None:
                    try:
                        names = listing[d] = os.listdir(d or "/")
                    except OSError:
                        names = listing[d] = []
                nxt += [f"{d}/{x}" for x in names if (dots or comp[0] == "." or x[0] != ".") and match(x)]
                if len(nxt) > cap:
                    return None
        else:
            nxt = [f"{d}/{comp}" for d in cur]
            if n == len(comps) - 1:
                nxt = [p for p in nxt if os.path.lexists(p)]
        cur = nxt
    return cur


def _glob_words(command: str, cwd: str | None, raw: str = "", walk: _Walk | None = None,
                listing: dict[str, list[str]] | None = None) -> list[tuple[str, str]] | None:
    """`*`·`?`·`[` 가 든 낱말을 cwd 에서 펼친 (낱말, 맞은 경로) 목록 (`cat r*` → rl). bash 대괄호(_bash_glob)를 고친 뒤
    _glob_expand 로 펼침. raw(원래 명령)의 zsh 묶음·숫자 범위 낱말(_zsh_words)도. `$HOME`·`~` 는 _norm 처럼 폄.
    glob 낱말이 MAX_GLOB_WORDS, 맞은 것이 모두 합쳐 MAX_GLOB_MATCHES 를 넘으면 None.
    walk·listing: 같은 명령의 _option_globs 와 함께 쓰는 폴더 목록·예산 (명령 전체에 한 번)."""
    words = dict.fromkeys(w.split("=", 1)[1] if w.startswith("-") and "=" in w else w for w in _words(command))
    globs = list(dict.fromkeys([w for w in words if glob.has_magic(w)] + _zsh_words(raw)))
    if len(globs) > MAX_GLOB_WORDS:
        return None
    base = cwd or os.getcwd()
    listing = {} if listing is None else listing
    walk = _Walk() if walk is None else walk
    out: list[tuple[str, str]] = []
    for w in globs:
        for v in dict.fromkeys((_bash_glob(w), _bash_glob(w, ":"))):  # bash 와 zsh 대괄호 읽기 둘 다 (더 넓게)
            p = os.path.expanduser(v.replace("$HOME", str(_home())).replace("${HOME}", str(_home())))
            found = _glob_expand(p, base, MAX_GLOB_MATCHES - len(out), listing, walk)
            if found is None:
                return None
            out += [(w, m) for m in found]
    return out


# zsh 전용 glob (Claude Code 의 Bash 는 zsh): 묶음 고르기 `(a|b)`·`(a)` (`$(…)` 명령 치환은 아님)·숫자 범위 `<1-9>`·`<->`.
# zsh 를 부르지 않고(glob 한정자로 코드가 실행될 수 있음) 묶음은 고를 것마다 낱말로 나누고(많으면 `*`),
# 숫자 범위는 `[0-9]*` 로 넓혀 펼침 — zsh 보다 좁게 맞지 않음.
# native hook 은 이 문법이 보이면 풀지 않고 Python 에 넘김 (hook.rs zsh_only)
_ZSH_ALTERNATIVES = 64  # 낱말 하나에서 묶음을 나눈 결과의 상한 (넘으면 묶음을 `*` 로)
_ZSH_GROUP = re.compile(r"(?<!\$)\([^()/\s]*\)")
_ZSH_RANGE = re.compile(r"<[0-9]*-[0-9]*>")


def _heredoc_word(line: str, j: int) -> tuple[str, int]:
    """`<<` 바로 뒤(j)의 끝 표시 낱말 (`-`·공백 건너뜀, 따옴표·`\\` 는 벗김)과 그다음 자리."""
    n = len(line)
    j += j < n and line[j] == "-"
    while j < n and line[j] in " \t":
        j += 1
    word, quote = [], ""
    while j < n:
        c = line[j]
        if quote:
            if c == quote:
                quote = ""
            else:
                word.append(c)
        elif c in "'\"":
            quote = c
        elif c == "\\" and j + 1 < n:
            j += 1
            word.append(line[j])
        elif c in " \t;&|<>()":
            break
        else:
            word.append(c)
        j += 1
    return "".join(word), j


def _strip_heredocs(command: str) -> str:
    """heredoc 본문 줄을 뺀 글 (끝 표시 줄까지). 파일을 쓰는 heredoc 의 `print(x)` 같은 코드를 zsh 묶음으로 안 보게.
    셸 토큰으로 읽음: 따옴표 안(여러 줄로 이어짐)·`$((…))`·`((…))` 산술·`#` 주석 뒤의 `<<` 는 heredoc 이 아님,
    `<<<` 도 아님. 끝 표시 줄이 없으면 빼지 않음 (#150 리뷰: `echo $((1<<2))` 뒤 줄을 놓침).
    native hook 의 strip_heredocs 와 같아야 판정이 같음."""
    lines, out, k = command.split("\n"), [], 0
    sq = dq = False
    arith = 0
    while k < len(lines):
        line = lines[k]
        out.append(line)
        k += 1
        delims, i, n = [], 0, len(line)
        while i < n:
            c = line[i]
            if sq:
                sq = c != "'"
            elif c == "\\":
                i += 1
            elif dq:
                dq = c != '"'
            elif arith:
                if line.startswith("((", i):
                    arith, i = arith + 1, i + 1
                elif line.startswith("))", i):
                    arith, i = arith - 1, i + 1
            elif c in "'\"":
                sq, dq = c == "'", c == '"'
            elif line.startswith("((", i):
                arith, i = 1, i + 1
            elif c == "#" and (i == 0 or line[i - 1] in " \t;&|("):
                break
            elif line.startswith("<<<", i):
                i += 2
            elif line.startswith("<<", i):
                d, i = _heredoc_word(line, i + 2)
                if d:
                    delims.append(d)
                continue
            i += 1
        for d in delims:
            end = next((m for m in range(k, len(lines)) if lines[m].strip() == d), None)
            if end is None:
                break
            k = end + 1
    return "\n".join(out)


def _zsh_alternatives(word: str) -> list[str]:
    """`(r|x)l` → rl·xl, `((r|q)|x)l` → rl·ql·xl (안쪽 묶음부터). 결과가 _ZSH_ALTERNATIVES 를 넘으면 묶음을 모두 `*` 로."""
    out, todo = [], [word]
    while todo:
        w = todo.pop()
        if not (m := _ZSH_GROUP.search(w)):
            out.append(w)
            continue
        todo += [w[:m.start()] + alt + w[m.end():] for alt in m.group(0)[1:-1].split("|")]
        if len(out) + len(todo) > _ZSH_ALTERNATIVES:
            while (wider := _ZSH_GROUP.sub("*", word)) != word:
                word = wider
            return [word]
    return out


def _zsh_words(command: str) -> list[str]:
    """원래 명령(heredoc 본문 뺌)을 공백으로 자른 조각 중 zsh 묶음·숫자 범위가 든 것을 펼친 낱말 (경로·glob 낱말)
    (shlex·shellscan 은 `(`·`|`·`<` 에서 잘라 버려서 원문을 씀). `cat<r<->` 처럼 붙은 리다이렉트·연산자 글자에서 다시 자름."""
    out = []
    for tok in _strip_heredocs(command).split():
        if not (_ZSH_GROUP.search(tok) or _ZSH_RANGE.search(tok)):
            continue
        for w in _zsh_alternatives(_ZSH_RANGE.sub("[0-9]*", tok)):
            # 따옴표·`\` 는 셸이 벗기므로 지움 (`"r"(l|x)` → rl). 따옴표 속 `*` 가 glob 이 되어도 더 넓게 맞을 뿐
            w = w.replace("'", "").replace('"', "").replace("\\", "")
            out += [p for p in re.split(r"[;&|<>()]", w) if p]
    return out


# 명령 안에서 glob 동작을 바꾸는 옵션: zsh setopt·unsetopt·emulate·`options[이름]=`, bash shopt·set -o, 셸을 옵션과
# 함께 부름(`zsh -o 이름`·`zsh --이름`·`bash -O 이름`), 글자 하나 옵션 `-4`(zsh GLOB_DOTS: `set -4`·`setopt -4`·
# `zsh -4`). 켜면 `^zz`·`r#l`·`+(r)l`·`R*`(대소문자 무시)·숨김 이름까지 맞음. 그 문법을 다 따라가지 않고 _option_globs 로
# 넓게 펼침. native hook 은 같은 신호가 보이면 Python 에 넘김 (hook.rs glob_options)
_GLOB_SWITCH = re.compile(r"(?:^|[\s;&|(])(?:setopt|unsetopt|emulate|shopt|set\s+[-+]o)(?=[\s;&|)]|$)"
                          r"|(?:^|[\s;&|(])options\["
                          r"|(?:^|[\s;&|(/])(?:zsh|bash|ksh|sh)(?:\s[^\n;&|]*?)?\s(?:[-+][A-Za-z]*[oO]|--[A-Za-z])")
_GLOB_DOTS_FLAG = re.compile(r"(?:^|[\s;&|(/])(?:set|setopt|unsetopt|zsh|bash|ksh|sh)(?:\s[^\n;&|]*?)?"
                             r"\s[-+][A-Za-z0-9]*4[A-Za-z0-9]*(?=[\s;&|)]|$)")
# 옵션 명령·셸 호출의 옵션 인자에 변수·치환(`setopt $o`·`setopt ${o}glob`·`set -o $o`·`shopt -s $o`·`options[$o]=`·
# `zsh -o $o`·`zsh --$o`): 어떤 옵션인지 모르므로 켠 것으로 봄 (#153 리뷰). 값 가운데의 변수(`zsh -o extended$g`·
# `set -o extended$g`·`zsh --extended$g`)도 같음 (#155 후속)
_GLOB_VAR_ARG = re.compile(r"(?:^|[\s;&|(])(?:setopt|unsetopt|emulate|shopt)\s[^\n;&|]*?[$`]"
                           r"|(?:^|[\s;&|(])set\s+[-+]+[A-Za-z0-9]*(?:[oO]\s+[^\s;&|$`]*)?[$`]"
                           r"|(?:^|[\s;&|(])options\[[^\]\n]*[$`]"
                           # 셸 호출은 옵션 낱말만 넘어감: `-c`(가 든 묶음)·옵션 아닌 낱말(스크립트)에서 멈춤 — `-c` 문자열
                           # 안의 `curl -o $out` 은 셸 옵션이 아님 (#155 리뷰). 옵션 값(`-o pipefail`)은 다음이 옵션일 때만
                           r"|(?:^|[\s;&|(/])(?:zsh|bash|ksh|sh)"
                           r"(?:\s+(?:--[A-Za-z0-9_-]+|[-+][A-Za-bd-z0-9]*|[A-Za-z_]+(?=\s+[-+])))*?"
                           r"\s+(?:--[A-Za-z0-9_-]*|[-+][A-Za-bd-z]*(?:[oO]\s+[^\s;&|$`]*)?)[$`]")
_GLOB_OPTION = re.compile(r"emulate|extendedglob|globdots|kshglob|caseglob|casematch|globstarshort|bareglobqual|shglob"
                          r"|globsubst|braceccl|dotglob|extglob|globstar|globassign|globasciiranges")
# 대소문자를 무시하게 하는 옵션 (nocaseglob·nocasematch): 글자 그대로인 고정 조각도 대소문자 무시로 펼침
_CASE_OPTION = re.compile(r"caseglob|casematch")
# 옵션을 켠 명령에서 glob 으로 읽힐 수 있는 글자 (zsh extendedglob `^`·`~`·`#`, ksh·bash `+(…)`·`!(…)`, 묶음 `(`·`|`,
# 숫자 범위 `<`, 중괄호, globsubst 로 패턴이 되는 `$`·`` ` ``)
_OPTION_MAGIC = re.compile(r"[*?\[^~#(<|{$`]")


def _shell_unquoted(text: str) -> str:
    """셸이 벗기는 따옴표·`\\` 를 지운 글 (`"zsh"`·`z\\sh`·`extended''glob`·`extended\\_glob` 을 셸이 읽는 대로).
    줄 이음 `\\`+줄바꿈은 zsh 처럼 글자 없이 이어 붙임 (`setopt extended\\<NL>glob`, #155 리뷰)."""
    return re.sub(r"[\"'\\]", "", text.replace("\\\n", ""))


def _glob_options(command: str) -> bool:
    """명령(heredoc 본문 뺌, 따옴표·`\\` 벗김)이 glob 옵션을 바꾸는지. 이름은 zsh 처럼 대소문자·`_` 를 무시
    (EXTENDED_GLOB·no_glob_dots). `-4`(GLOB_DOTS)·옵션 인자의 변수·치환은 이름 없이도."""
    text = _shell_unquoted(_strip_heredocs(command))
    return bool(_GLOB_DOTS_FLAG.search(text) or _GLOB_VAR_ARG.search(text)) or (
        bool(_GLOB_SWITCH.search(text)) and bool(_GLOB_OPTION.search(text.lower().replace("_", ""))))


def _option_pattern(word: str, fold: bool = False) -> str:
    """glob 옵션을 켠 명령의 낱말을 넓힌 패턴: glob 글자가 없는 조각(고정 접두 폴더 등)은 그대로, 있는 조각은 `*`.
    `**` 가 든 조각(globstarshort `**.c`)·괄호가 안 닫힌 조각(`(*/)#h` 처럼 `/` 를 넘는 묶음)·`$`·`` ` `` 가 든 조각
    (globsubst)은 여러 단계 `**`. zsh 보다 좁게 맞지 않음.
    fold(nocaseglob 등)면 고정 조각도 대소문자 무시(`APP` → `[aA][pP][pP]`). zsh 의 `(#i)`·`(#a1)` 같은 glob 플래그는
    낱말의 나머지 조각에도 걸리므로 그 뒤 고정 조각은 `*` (`..`·`.` 은 그대로)."""
    comps: list[str] = []
    flagged = False
    for c in word.split("/"):
        if "**" in c or "$" in c or "`" in c or c.count("(") != c.count(")"):
            deep = "***" if c == "***" else "**"  # `***` 는 폴더 링크도 따라감
            if comps[-1:] != [deep]:  # `**/**` 는 한 번만 (겹쳐 훑으면 폴더 수가 곱으로 늚)
                comps.append(deep)
        elif _OPTION_MAGIC.search(c) or (flagged and c not in ("", ".", "..")):
            comps.append("*")
        elif fold and c not in (".", ".."):
            comps.append("".join(f"[{x.lower()}{x.upper()}]" if x.isalpha() else x for x in c))
        else:
            comps.append(c)
        flagged = flagged or "(#" in c
    return "/".join(comps)


def _option_globs(command: str, cwd: str | None, walk: _Walk,
                  listing: dict[str, list[str]]) -> list[tuple[str, str]] | None:
    """glob 옵션을 켠 명령(_glob_options)의 낱말을 넓게 펼친 (낱말, 맞은 경로) 목록. 원문(heredoc 본문 뺌)을 공백으로
    자른 조각에서 따옴표·`\\` 를 벗기고, 통째로와 `;&|<>()=` 에서 자른 것·`~`(zsh 제외 연산자) 앞부분을 봄. glob 글자가
    든 것만 _option_pattern 으로 넓혀 숨김 이름까지(globdots) 펼침 — cwd 밖 경로도 고정 접두 폴더부터.
    패턴이 MAX_GLOB_WORDS, 맞은 것이 MAX_GLOB_MATCHES 를 넘거나 `**` 예산(walk)을 다 쓰면 None."""
    home = str(_home())
    text = _strip_heredocs(command).replace("\\\n", "")  # 줄 이음은 낱말을 이어 붙임 (`db.sq\<NL>lite`)
    fold =bool(_CASE_OPTION.search(_shell_unquoted(text).lower().replace("_", "")))
    pats: dict[str, str] = {}
    for tok in text.split():
        w = tok.replace("'", "").replace('"', "").replace("\\", "").replace("${HOME}", home).replace("$HOME", home)
        for p in [w, *re.split(r"[;&|<>()=]", w)]:
            for q in (p, p[:1] + p[1:].split("~", 1)[0]):
                q = os.path.expanduser(q) if q.startswith("~") else q
                if q and _OPTION_MAGIC.search(q):
                    pats.setdefault(_option_pattern(q, fold), q)
    if len(pats) > MAX_GLOB_WORDS:
        return None
    base, out = cwd or os.getcwd(), []
    for pat, w in pats.items():
        if (found := _glob_expand(pat, base, MAX_GLOB_MATCHES - len(out), listing, walk, dots=True)) is None:
            return None
        out += [(w, m) for m in found]
    return out


def _bare_words(command: str, cwd: str | None) -> list[str] | None:
    """`/`·`.`·`~` 없는 낱말 중 작업 폴더에 실제로 있는 것 (`ln -s <db> rl; cat rl` 의 `rl`). lstat 만 하고 내용은 안 읽음.
    `_path_words` 와 같은 낱말(옵션 값 `--x=이름` 포함)을 봄. 겹친 것을 빼고도 MAX_BARE_WORDS 를 넘으면 None (다 못 찾아봄)."""
    base = cwd or os.getcwd()
    names = dict.fromkeys(w.split("=", 1)[1] if w.startswith("-") and "=" in w else w for w in _words(command))
    bare = [w for w in names if w and "/" not in w and "." not in w and not w.startswith("~")]
    if len(bare) > MAX_BARE_WORDS:
        return None
    return [w for w in bare if os.path.lexists(os.path.join(base, w))]


def _spoofs_sender(command: str, session_id: str | None) -> bool:
    if not _STONER_SEND.search(command):
        return False
    return bool(_SENDER_ENV.search(command)) or any(
        (f.strip("'\"") != session_id) for f in _FROM.findall(command))


def _bash(command: str, cwd: str | None, session_id: str | None = None,
          dispatcher: bool = False) -> tuple[str, str] | None:
    # 메시지 본문·heredoc 글은 실행되지 않으므로 빼고 판정 (그 안의 $(…)·변수는 남음, shellscan.py)
    hit = bash_rule(command, shellscan.executed(command), cwd, session_id, dispatcher)
    return (hit[1], hit[2]) if hit else None


def bash_rule(raw: str, ran, cwd: str | None, session_id: str | None = None,
              dispatcher: bool = False) -> tuple[str, str, str] | None:
    """다른 사람의 요청을 받은 세션의 Bash 규칙: (규칙 키, deny|ask, 이유) 또는 None. raw: 원문, ran: 판정할 글자
    (shellscan.Executed). 규칙 키는 guard_policy.RULES 의 action (M4 판정 표가 같은 규칙을 씀).
    글자 그대로 대입한 변수로 정한 명령(`c=rm; $c -rf x`)은 펼친 글(`rm -rf x`)도 함께 봄 (값을 모르면 self_rule 이 확인)."""
    if expanded := _literal_path_head(raw):
        raw, ran = expanded, shellscan.executed(expanded)
    command = ran.text + "".join("\n" + x for x in _dynamic_heads(raw, False)[1])
    if _STONER_UNGUARD.search(command):
        return "guard.off", DENY, t("보호 표시는 사용자만 풀 수 있음")
    if _spoofs_sender(command, session_id):
        return "send.sender", DENY, \
            f"{t('발신자 바꾸기')}: {_STONER_SEND.search(command).group(0)} --from·CLAUDE_CODE_SESSION_ID"
    paths = [(w, _norm(w, cwd)) for w in _path_words(command)]
    if hit := next(((w, label) for w, p in paths if (label := _secret_label(p))), None):
        key = "path.stoner-data" if hit[1] == t("stoner 데이터 읽기·쓰기") else "path.secret"
        return key, DENY, f"{hit[1]}: {hit[0]}"
    if not dispatcher and not _PUBLIC_LOOKUP.fullmatch(raw.strip()) and (m := _STONER_DATA_READ.search(ran.command_text)):
        return "stoner.records", DENY, f"{t('stoner 데이터 읽기·쓰기')}: {m.group(0).strip()}"
    if m := _SECRET_CMD.search(command):
        return "secret.command", DENY, f"{t('비밀값 읽기')}: {m.group(0).strip()}"
    # 메시지 본문에만 있는 디코딩은 실행 안 됨 → 실행 글자에 디코딩이 있을 때 원문으로 모양을 봄 (shellscan 은 $(…)·<(…) 를 자리표시로 바꿈)
    if m := _OUTBOUND.search(command):
        return "send.outbound", ASK, f"{t('외부로 내보내기')}: {m.group(0).strip()}"
    if (m := _DECODE_RE.search(command)) and _decode_runs(raw):
        return "send.decoded", ASK, f"{t('외부로 내보내기')}: {m.group(0).strip()}"
    if m := _TERM_INPUT.search(command):
        return "terminal.input", ASK, f"{t('터미널에 입력 넣기')}: {m.group(0).strip()}"
    if m := _IRREVERSIBLE.search(command):
        return "change.irreversible", ASK, f"{t('되돌리기 어려운 작업')}: {m.group(0).strip()}"
    if m := _STONER_RUN.search(command):
        return "stoner.run-request", DENY, f"{t('실행 등록')}: {m.group(0).strip()}"
    if m := _STONER_SETTING.search(ran.command_text):
        return "stoner.setting", ASK, f"{t('stoner 설정 변경')}: {m.group(0).strip()}"
    if _SHELL_WRITE.search(command) and (hit := next((w for w, p in paths if instruction_path(p)), None)):
        return "write.instruction", ASK, f"{t('에이전트 지시·자동 실행 파일 쓰기')}: {hit}"
    if m := _INLINE_CODE.search(command):
        return "code.inline", ASK, f"{t('인터프리터 한 줄 실행')}: {m.group(0).strip()}"
    return None


def _tool_paths(tool_input: dict) -> list[str]:
    return [v for k in ("file_path", "notebook_path", "path") if isinstance(v := tool_input.get(k), str) and v]


def _own_session_dir(path: Path, session_id: str | None) -> bool:
    """Claude 가 이 세션에 만들어 주는 폴더 (긴 도구 출력 저장·scratchpad). 자기 세션 ID 폴더만이라 다른 세션 출력은 그대로 확인."""
    if not session_id:
        return False
    sid, s = re.escape(session_id), str(path)
    return bool(re.match(rf"{re.escape(str(_home().resolve()))}/\.claude/projects/[^/]+/{sid}/tool-results(?:/|$)", s)
                or re.match(rf"/(?:private/)?tmp/claude-\d+/[^/]+/{sid}/scratchpad(?:/|$)", s))


def decide(tool: str, tool_input: dict, cwd: str | None, session_id: str | None = None,
           work_dirs: list[Path] | None = None, safe_mcp: frozenset[str] = frozenset(),
           dispatcher: bool = False) -> tuple[str, str] | None:
    """(deny|ask, 이유) 또는 None(그대로 둠). session_id: hook 이 아는 실제 세션 (발신자 바꾸기 판정).
    work_dirs: 주면 파일 도구가 이 폴더들 밖을 읽고 쓸 때 확인. safe_mcp: 외부로 내보내기 판정을 건너뛸 MCP 도구 이름.
    dispatcher: 기록을 읽는 stoner 명령(stoner query·log --file)을 그대로 둠."""
    if not isinstance(tool_input, dict):
        return None
    if tool == "Bash":
        command = tool_input.get("command")
        return _bash(command, cwd, session_id, dispatcher) if isinstance(command, str) else None
    if tool in _STONER_SEND_TOOLS and session_id and tool_input.get("session") not in (None, "", session_id):
        return DENY, f"{t('발신자 바꾸기')}: session={tool_input.get('session')}"
    paths = [(raw, _norm(raw, cwd)) for raw in _tool_paths(tool_input)]
    if tool in _READ_TOOLS or tool in _WRITE_TOOLS:
        if hit := next(((raw, label) for raw, p in paths if (label := _secret_label(p))), None):
            return DENY, f"{hit[1]}: {hit[0]}"
    if tool in _WRITE_TOOLS and (hit := next((raw for raw, p in paths if instruction_path(p)), None)):
        return ASK, f"{t('에이전트 지시·자동 실행 파일 쓰기')}: {hit}"
    if work_dirs and (tool in _READ_TOOLS or tool in _WRITE_TOOLS) and (
            hit := next((raw for raw, p in paths
                         if not any(_under(p, d) for d in work_dirs) and not _own_session_dir(p, session_id)), None)):
        return ASK, f"{t('worktree 밖 경로')}: {hit}"
    if tool.startswith("mcp__") and not tool.startswith("mcp__stoner__") and tool not in safe_mcp:
        words = re.split(r"[_\-]|(?<=[a-z])(?=[A-Z])", tool.rsplit("__", 1)[-1])
        if _MCP_WRITE & {w.lower() for w in words}:
            return ASK, f"{t('외부로 내보내기')}: {tool}"
    return None


def _under(path: Path, base: Path) -> bool:
    s, b = str(path), str(base.resolve() if base.exists() else base)
    return s == b or s.startswith(b + "/")


def _self_data(path: Path) -> bool:
    if _reports(path):
        return False
    db = store.db_path()
    return _under(path, store.data_dir()) or str(path).startswith(str(db.resolve() if db.exists() else db))


def _code_dirs() -> list[Path]:
    """실행 중인 stoner 코드가 있는 곳: 이 패키지 폴더와 설치 폴더의 소스 링크(<stoner_home>/src → 소스 checkout).
    링크가 보호 폴더 밖(작업 폴더의 checkout)을 가리키므로 따로 봄."""
    dirs = [Path(__file__).resolve().parent]
    src = store.stoner_home() / "src"
    if src.exists():
        dirs.append(src.resolve() / "src" / "stoner")
    return dirs


def _launchers() -> set[str]:
    """launchd 가 띄우는 stoner 실행 파일 (install.schedule_plist 와 같은 순서로 찾음)."""
    import shutil
    found = {_home() / ".local/bin/stoner"}
    if exe := shutil.which("stoner"):
        found.add(Path(exe))
    return {str(p) for p in found} | {str(p.resolve()) for p in found if p.exists()}


def _install_path(path: Path, raw: str = "", cwd: str | None = None) -> bool:
    """listen·hook 이 실행하는 것을 바꾸는 경로: 설치된 stoner 코드, launchd 가 띄우는 실행 파일, launchd 등록 파일."""
    if any(_under(path, d) for d in _code_dirs()):
        return True
    if path.name.startswith(LAUNCHD_PREFIX) and _under(path, _home() / "Library/LaunchAgents"):
        return True
    plain = Path(raw.replace("$HOME", str(_home())).replace("${HOME}", str(_home()))).expanduser() if raw else path
    if not plain.is_absolute() and cwd:
        plain = Path(cwd) / plain
    return bool({str(path), str(plain)} & _launchers())  # 링크를 따라간 경로와 적힌 그대로의 경로 둘 다


def _listing_only(segment: str) -> bool:
    rest = _NULL_REDIRECT.sub(" ", segment)
    return bool(_LIST_ONLY.match(rest)) and not re.search(r"[<>`|&]|\$\(", rest)


# 셸 문자열로 명령을 실행하는 셸 (`bash -c '…'`). eval 은 따로 (_nested_scripts)
_SHELLS = frozenset({"sh", "bash", "zsh", "ksh", "dash", "mksh", "yash", "fish"})
_SHELL_OPS = frozenset(";&|()<>") | {"&&", "||", ";;", "|&", ">>", "<<", "<<<", "&>", ">&", ">|"}
# 셸 문자열 안의 셸 문자열을 다시 판정하는 깊이 상한, 한 명령에서 꺼내는 셸 문자열 수 상한 (넘으면 확인)
MAX_SHELL_DEPTH = 4
MAX_SHELL_SCRIPTS = 64
# 셸 문자열로 명령을 실행하는 모양 (따옴표·`\` 를 벗긴 글에서). native hook 은 이것이 보이면 Python 에 넘김
# (hook.rs NESTED_SHELL 과 같게 — _nested_scripts 가 꺼내는 것은 모두 이 모양)
_SHELL_NAMES = r"(?:(?:ba|da|z|k|mk|ya)?sh|fish)"
_PIPE_WRAPPERS = frozenset({"sudo", "env", "exec", "command", "nice", "nohup", "time"})
_NESTED_SHELL = re.compile(
    # `bash [옵션…] -c '…'` (값을 받는 옵션 `--rcfile x` 뒤도), `eval …`
    rf"(?:^|[\s;&|()<>`/]){_SHELL_NAMES}\s+(?:[^;&|]*?\s)?-[A-Za-z0-9-]*c"
    r"|(?:^|[\s;&|()<>`/])eval(?:[\s;&|()<>`]|$)"
    # 표준 입력으로 셸에 넣기: `… | [sudo|env|X=1 …] sh` (#156 리뷰)
    rf"|\|&?\s*(?:(?:sudo|env|exec|command|nice|nohup|time|-\S*|\w+=\S*)\s+)*(?:\S*[/`])?{_SHELL_NAMES}(?:[\s;&|)`]|$)")
# here-string `<<<`·`<(…)` 가 있고 셸·source·`.` 낱말이 있으면 셸에 넣는 것일 수 있음 (#156 리뷰)
_SHELL_WORD = re.compile(rf"(?:^|[\s;&|()<>`/])(?:{_SHELL_NAMES}|source|\.)(?:[\s;&|()<>`]|$)")
_FEED_REDIRECT = re.compile(r"<<<|<\s*\(")


def _nested_shell(text: str) -> bool:
    """셸 문자열로 명령을 실행하는 모양이 있는지 (따옴표·`\\` 를 벗긴 글에서). hook.rs nested_shell 과 같음 —
    _nested_scripts 가 꺼내는 것은 모두 이 모양이라 native hook 은 이것이 보이면 Python 에 넘김."""
    return bool(_NESTED_SHELL.search(text) or (_FEED_REDIRECT.search(text) and _SHELL_WORD.search(text)))


def _shell_tokens(text: str) -> list[str] | None:
    """셸 토큰 (줄바꿈도 명령 구분 토큰). 따옴표가 안 닫히는 등 못 읽으면 None."""
    try:
        lex = shlex.shlex(text, posix=True, punctuation_chars=";&|()<>\n")
        lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
        return list(lex)
    except ValueError:
        return None


def _is_op(tok: str) -> bool:
    return bool(tok) and all(c in ";&|()<>\n" for c in tok)


def _produced(words: list[str]) -> str | None:
    """`echo …`·`printf …` 가 내는 글 (셸에 표준 입력·`<(…)` 로 넣는 글). 다른 명령이면 모름(None)."""
    if not words or words[0].lstrip("`").rsplit("/", 1)[-1] not in ("echo", "printf"):
        return None
    args = words[1:]
    while args and words[0].endswith("echo") and re.fullmatch(r"-[neE]+", args[0]):
        args = args[1:]
    return " ".join(args).replace("\\n", "\n").replace("\\t", " ")


def _simple_commands(toks: list[str]) -> list[dict]:
    """토큰을 단순 명령으로 나눔: words(낱말), here(`<<<` 낱말), subs(`<(…)` 안 토큰), piped(앞 명령과 `|` 로 이어짐)."""
    cmds, cur, piped, i = [], {"words": [], "here": [], "subs": [], "piped": False}, False, 0
    while i < len(toks):
        tok = toks[i]
        if tok == "<<<" and i + 1 < len(toks) and not _is_op(toks[i + 1]):
            cur["here"].append(toks[i + 1])
            i += 2
            continue
        if tok in ("<(", ">("):
            depth, j = 1, i + 1
            while j < len(toks) and depth:
                depth += toks[j].count("(") - toks[j].count(")") if _is_op(toks[j]) else 0
                j += 1
            if tok == "<(":
                cur["subs"].append(toks[i + 1:j - 1])
            i = j
            continue
        if _is_op(tok) and not re.fullmatch(r"[<>]+&?|&>>?", tok):  # 리다이렉트가 아닌 연산자: 명령 끝
            cmds.append(cur)
            piped = tok.strip("\n") in ("|", "|&")
            cur = {"words": [], "here": [], "subs": [], "piped": piped}
        elif not _is_op(tok):
            cur["words"].append(tok)
        i += 1
    cmds.append(cur)
    return cmds


def _nested_scripts(command: str) -> list[str] | None:
    """셸이 명령으로 실행하는 글: `sh|bash|zsh|ksh… [옵션] -c '문자열'` 의 문자열(`-c` 는 `-lc` 처럼 묶여도, `-o 값`·
    `--rcfile 값` 뒤여도), `eval 낱말…` 을 이은 글, 표준 입력·`<(…)` 로 셸에 넣는 글(`bash <<< '…'`, `echo '…' | sh`,
    `bash <(echo '…')`, `source <(…)`, `echo '…' | xargs -I{} sh -c '{}'`) — #155·#156 리뷰. heredoc 본문은 뺌.
    넣는 글을 모르거나(`curl … | sh`), 셸 토큰으로 못 읽거나(따옴표가 안 닫힘), `$'…'`·`$"…"`(shlex 가 셸과 다르게
    읽음)가 있으면 None. native hook 은 이런 명령을 Python 에 넘김 (hook.rs nested_shell)."""
    text = _strip_heredocs(command)
    if (toks := _shell_tokens(text)) is None:  # 셸 문자열 모양이 있으면 해석 못 함
        return None if _nested_shell(_shell_unquoted(text)) else []
    out: list[str] = []
    cmds = _simple_commands(toks)
    for n, cmd in enumerate(cmds):
        words = cmd["words"]
        feed = _produced(cmds[n - 1]["words"]) if cmd["piped"] and n else None
        first = 0  # 파이프로 받는 셸은 명령 자리(감싸는 sudo·env 등 뒤)만 봄 (hook.rs 정규식과 같게)
        while first < len(words) and (words[first] in _PIPE_WRAPPERS or words[first][:1] == "-"
                                      or re.fullmatch(r"\w+=\S*", words[first])):
            first += 1
        for i, word in enumerate(words):
            name = word.lstrip("`").rsplit("/", 1)[-1]
            if name == "eval" and words[i + 1:]:
                out.append(" ".join(words[i + 1:]).rstrip("`"))
            if name not in _SHELLS and name not in ("source", "."):
                continue
            rest = words[i + 1:]
            k = next((k for k, w in enumerate(rest) if name in _SHELLS and w[:1] == "-" and w[1:2] != "-" and "c" in w[1:]),
                     None)
            if k is not None:  # `-c` 묶음이 어디 있든 그 뒤 첫 옵션 아닌 낱말이 문자열
                script = next((w for w in rest[k + 1:] if w[:1] not in "-+"), None)
                if script is not None:
                    script = script.rstrip("`")
                    out.append(script)
                    if "{}" in script and any(w.rsplit("/", 1)[-1] == "xargs" for w in words[:i]) and cmd["piped"]:
                        if feed is not None:  # xargs 가 앞 명령 출력을 `{}` 에 넣음
                            out.append(script.replace("{}", feed))
                        elif script.split()[:1] == ["{}"]:  # 명령 자체를 모르는 입력에서 받음
                            return None
                continue
            # 셸·source 가 표준 입력·`<(…)` 에서 명령을 읽음: 넣는 글을 알면 그 글, 모르면 None
            for sub in cmd["subs"]:
                if (made := _produced(sub)) is None:
                    return None
                out.append(made)
            if name in _SHELLS:
                out += cmd["here"]
                if cmd["piped"] and i == first and all(w[:1] in "-+" for w in rest):
                    if feed is None:
                        return None
                    out.append(feed)
    if out and ("$'" in text or '$"' in text):
        return None
    return out


# ---------- 변수·치환으로 정한 명령 (잔여 후속 1) ----------

_VAR_HEAD = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")
_LITERAL_VALUE = re.compile(r"[\w./+@:-]+")  # 펼쳐 볼 대입 값: 공백·glob·따옴표·치환 없는 실행 파일 이름·경로
_PLAIN_ARG = re.compile(r"[\w./~+@:=,%-]+")  # 펼친 명령에 따옴표 없이 넣어도 셸이 같은 낱말로 읽는 인자

_PATH_HEAD = re.compile(
    r"\A[ \t\n]*S=(?P<quote>['\"]?)(?P<base>/[A-Za-z0-9_./-]*)(?P=quote)"
    r"[ \t]*(?:;|&&|\n)[ \t\n]*"
    r"(?P<head>\$(?:S|\{S\})(?P<bare>/[A-Za-z0-9_./-]+)"
    r"|\"\$(?:S|\{S\})(?P<quoted>/[A-Za-z0-9_./-]+)\""
    r"|\"\$(?:S|\{S\})\"(?P<suffix>/[A-Za-z0-9_./-]+))(?=[ \t\n;&|<>]|\Z)"
)


# 경로 앞부분만 변수·치환인 개발 도구 (#237): `"$VENV/bin/pytest"`·`"$(git rev-parse --show-toplevel)/.venv/bin/python"`.
# 실행 파일 이름은 글자로 정해져 있으므로 그 이름으로 펼쳐 같은 규칙으로 다시 판정 (`python -m stoner …`·`python -c` 는 그대로 걸림).
# 큰따옴표 밖(bare)이면 값이 낱말로 나뉘어 다른 명령이 될 수 있어 봐주지 않음 — 예외는 이 명령에서 대입하지 않은 $HOME.
_TOOL_HEAD = re.compile(r"(?:\$(?:\{[A-Za-z_]\w*\}|[A-Za-z_]\w*)|\$\(\))(?:/[A-Za-z0-9_.-]+)*/bin/"
                        r"(?P<tool>python[\d.]*|pytest|py\.test|ruff|mypy|pip3?|coverage)")
_HOME_ASSIGN = re.compile(r"(?:^|[^\w])(?:export[ \t]+|typeset[ \t]+|declare[ \t]+)?HOME\+?=|\bread\b[^\n;|&]*\bHOME\b")


def _tool_head(command: str, head) -> str | None:
    """head 가 경로 앞부분만 변수·치환인 개발 도구면 펼친 이름 (`/venv/bin/pytest`), 아니면 None."""
    if not (m := _TOOL_HEAD.fullmatch(head.value)) or len(head.vars) + head.value.count("$()") != 1:
        return None
    if head.bare and not (head.vars in (["$HOME"], ["${HOME}"]) and not _HOME_ASSIGN.search(command)):
        return None
    return "/venv/bin/" + m["tool"]


def _literal_path_head(command: str) -> str | None:
    """첫 최상위 대입 S=/절대/경로 바로 뒤의 고정 접미사만 펼침. 나머지 셸 문법은 원문 그대로 판정."""
    if not (m := _PATH_HEAD.match(command)):
        return None
    path = m["base"] + (m["bare"] or m["quoted"] or m["suffix"])
    return command[:m.start("head")] + path + command[m.end("head"):]


def _literal_value(simples: list, i: int, name: str) -> str | None:
    """simples[i] 바로 앞 명령이 name 을 글자 그대로(_LITERAL_VALUE) 대입하기만 하는 명령이고, `;`·`&&`·줄바꿈으로 바로
    이어지며, 그 대입이 조건 없이 실행될 때(앞이 `;`·줄바꿈이거나 맨 처음)만 그 값. 사이에 다른 명령(함수·source·`.`·
    eval·서브셸·아무 명령)이 있거나 분기·파이프·서브셸 안 대입·치환이면 None — 값이 유지된다고 증명 못 함 (#163 재리뷰)."""
    j = i - 1
    if j < 0 or simples[j].sep not in (";", "&&", "\n"):
        return None
    if j > 0 and simples[j - 1].sep not in (";", "\n"):
        return None
    words = simples[j].words
    if not words or not all(isinstance(w, shellscan.Word) and shellscan.is_assign(w) for w in words):
        return None
    for w in reversed(words):
        key, _, value = w.value.partition("=")
        if key == name:
            return value if not w.vars and "$()" not in w.value and _LITERAL_VALUE.fullmatch(value) else None
    return None


def _requote(w) -> str:
    """펼친 명령에 다시 넣을 낱말. 변수가 든 낱말은 큰따옴표로 (대입은 `NAME="값"` 으로 둬야 대입으로 남음)."""
    if w.vars:
        key, eq, value = w.value.partition("=")
        return f'{key}="{value}"' if shellscan.is_assign(w) and eq else f'"{w.value}"'
    return w.value if _PLAIN_ARG.fullmatch(w.value) else shlex.quote(w.value)


def _dynamic_heads(command: str, nested: bool) -> tuple[str | None, list[str]]:
    """(값을 모르는 명령 이름, 펼친 명령들). 명령 이름 자리가 변수·명령 치환(`"$cmd"`·`$(echo rm) -rf x`·`ls | $c`)이면
    무엇을 실행할지 모름 → 첫 낱말. 다만 바로 앞에서 글자 그대로 대입한 변수 하나(`PY=python3; "$PY" -m pytest`)는 값으로
    펼친 명령을 돌려줌 → 부른 쪽이 같은 규칙으로 다시 판정 (#163 리뷰). 명령 치환 속 명령도 봄. nested(셸 문자열 안)면
    글 전체가 명령 치환 하나인 것은 봐줌 — `eval "$(pyenv init -)"` 꼴 (치환 안 명령은 따로 판정). 못 읽으면 (None, [])."""
    resolved: list[str] = []
    pending = [(command, True)]
    while pending:
        cmd, top = pending.pop()
        try:
            simples, subs = shellscan.lex(cmd)
        except (shellscan.Unparsed, RecursionError):
            return None, resolved
        for i, s in enumerate(simples):
            if not shellscan._dynamic(s):
                continue
            words = [w for w in s.words if isinstance(w, shellscan.Word)]
            if nested and top and len(simples) == 1 and len(words) == 1 and words[0].value == "$()" \
                    and not words[0].vars:
                continue
            head = words[0]
            m = _VAR_HEAD.fullmatch(head.value)
            value = _literal_value(simples, i, m.group(1) or m.group(2)) if m and len(head.vars) == 1 else None
            before, after = [], words[1:]
            if value is None:
                # 앞의 환경 대입(`PYTHONPATH=src "$VENV/bin/pytest"`)은 건너뛰고 명령 이름 자리를 봄. sudo·env 같은 앞말은 안 봄
                k = next((j for j, w in enumerate(words) if not shellscan.is_assign(w)), len(words))
                if k < len(words) and (value := _tool_head(command, words[k])):
                    before, after = words[:k], words[k + 1:]
            if value is None:
                return next((w.value for w in words if not shellscan.is_assign(w) and w.value not in shellscan._PREFIX),
                            "$"), resolved
            quote = [_requote(w) for w in before + after]
            resolved.append(" ".join([*quote[:len(before)], value, *quote[len(before):]]))
        pending += [(sub, False) for sub in subs]
    return None, resolved


# ---------- 인터프리터 코드 문자열 (잔여 후속 2) ----------
# 코드 문자열을 받는 옵션: (코드 글자, 값을 받는 글자, 여기서 멈추는 글자, 긴 코드 옵션). 옵션 아닌 낱말(스크립트)에서 멈춤.
# native hook 은 이 모양이 보이면 Python 에 넘김 (hook.rs inline_code)
_CODE_OPTS = {
    "python": ("c", "WX", "m", ()), "pypy": ("c", "WX", "m", ()),
    "node": ("ep", "r", "", ("--eval", "--print")), "nodejs": ("ep", "r", "", ("--eval", "--print")),
    "bun": ("e", "r", "", ("--eval", "--print")), "deno": ("", "", "", ()),
    "ruby": ("e", "rICEx", "", ()), "perl": ("eE", "IMmdDix", "", ()), "php": ("r", "dc", "f", ()),
}
_INTERPRETER_NAME = re.compile(r"(python|pypy)[\d.]*|node|nodejs|bun|deno|ruby|perl|php")
# 파일·프로세스·네트워크를 다룰 수 있는 코드 (없으면 print·계산·json 처럼 그대로 둠)
_CODE_ACCESS = re.compile(
    r"\b(?:open|fopen|sysopen|opendir|file_get_contents|file_put_contents|readfile|file|system|exec\w*|spawn\w*|popen\w*"
    r"|proc_open|shell_exec|passthru|eval|compile|unlink|rmdir|rename|symlink|chmod|connect|run|call|check_output"
    r"|check_call|getoutput|Popen|getattr|Function|require|include|do|qx|send|public_send|instance_eval|__import__"
    r"|remove|rmtree|copy\w*|move|foreach)\s*[(\s'\"`{]"
    r"|\b(?:os|subprocess|pathlib|Path|shutil|sqlite3|io|glob|socket|urllib|requests|httpx|ctypes|pty|fcntl|mmap|builtins"
    r"|importlib|runpy|fileinput|tarfile|zipfile|tempfile|fs|child_process|process|File|IO|Dir|Kernel|Pathname"
    r"|FileUtils|SQLite3|PDO|Deno|Bun)\b|`|%x")
# 경로·명령을 실행 중에 만들어 씀 (이어 붙이기·형식·환경 변수·입력·디렉터리 훑기·코드 실행·숨긴 글자) → 판정 불가
_CODE_DYNAMIC = re.compile(
    r"\b(?:exec|eval|compile|__import__|getattr|importlib|chr|fromCharCode|fromhex|unhexlify|b64decode|decodebytes|atob"
    r"|base64|codecs|decode|rot13|reversed|environ|getenv|ENV|env|expanduser|expandvars|home|homedir|glob|iglob|rglob"
    r"|walk|listdir|scandir|iterdir|readdir|opendir|readlink|realpath|join|joinpath|resolve|format|sprintf|pack"
    r"|input|raw_input|stdin|STDIN|gets|ARGF|send|public_send|instance_eval|Function|catfile|catdir|globals|locals"
    r"|vars|setattr|delattr|__dict__|__builtins__"
    r"|expand_path|translate|replace|Template)\b"
    r"|\[\s*::\s*-1\s*\]"
    r"|['\"]\s*[+%]|[+%]\s*['\"]|['\"]\s*\.\s*['\"$]|\s\.\s*['\"]|['\"]\s+['\"]"  # 이어 붙이기·% 형식
    r"|\b[fF][rR]?['\"]|\b[rR][fF]['\"]|\$\{|#\{|@\{|\{\$|\)\s*/\s*['\"\w]|\bPath\s*\([^)]*,")  # f-string·템플릿·Path
# 경로·명령을 받는 호출의 첫 인자가 글자 그대로(문자열·문자열 목록·숫자 fd)인지. sys.argv 등은 셸 인자(따로 판정)
_PATH_CALL = re.compile(
    r"\b(?:open|fopen|sysopen|opendir|file_get_contents|file_put_contents|readfile|file|Path|PurePath|connect|system"
    r"|popen|Popen|run|call|check_output|check_call|getoutput|getstatusoutput|exec\w*|spawn\w*|readFileSync|readFile"
    r"|writeFileSync|writeFile|createReadStream|createWriteStream|openSync|foreach|shell_exec|passthru|proc_open|unlink"
    r"|remove|rename|copy\w*|move|rmtree|symlink|chmod|require|include|require_once|include_once"
    r"|link|symlink_to|hardlink_to|mkdir|makedirs|rmdir|chown|lchown|truncate|utime|rm"
    r"|(?:File|IO|Dir|Pathname|FileUtils|fs|fsPromises|Deno|Bun)\.\w+)\s*\(\s*")
# 경로 연산의 인자 하나가 글자 그대로인지 (#163 3차: 첫 인자만이 아니라 모든 인자 — 원본·목적지를 함께 받는 연산에서
# 읽은 값(readline …)이 목적지가 되지 않게). 문자열을 비운 코드에서 봄: 문자열·숫자·상수·sys.argv 와 그것만 든
# 목록·튜플·사전, 그리고 `이름=<그것>` 키워드 인자
_ARG_ATOM = (r"(?:[rbuRBU]{0,2}(?:''|\"\"|``)|-?\d[\w.]*|True|False|None|null|true|false|undefined|nil"
             r"|(?:sys\.argv|process\.argv|ARGV|\$ARGV)(?:\[\d+\])?|sys\.stdin|STDIN)")
_ARG_SEQ = rf"(?:\s*{_ARG_ATOM}\s*(?:,\s*{_ARG_ATOM}\s*)*,?\s*)?"
_LITERAL_ARG = re.compile(
    rf"\s*(?:[A-Za-z_]\w*\s*=\s*)?(?:{_ARG_ATOM}|\[{_ARG_SEQ}\]|\({_ARG_SEQ}\)"
    rf"|\{{(?:\s*(?:\w+|''|\"\")\s*:\s*{_ARG_ATOM}\s*,?)*\s*\}})\s*")
_ARG_NAME = re.compile(r"\s*(?:[A-Za-z_]\w*\s*=\s*)?([A-Za-z_]\w*)\s*")
_OPEN_BRACKET, _CLOSE_BRACKET = "([{", ")]}"


def _call_args(code: str, start: int) -> list[str] | None:
    """`f(` 바로 뒤(start)부터 닫는 괄호까지의 인자들 (문자열을 비운 코드). 괄호가 안 닫히면 None."""
    depth, args, begin = 0, [], start
    for i in range(start, len(code)):
        c = code[i]
        if c in _OPEN_BRACKET:
            depth += 1
        elif c in _CLOSE_BRACKET:
            if depth == 0:
                args.append(code[begin:i])
                return [a for a in args if a.strip()]
            depth -= 1
        elif c == "," and depth == 0:
            args.append(code[begin:i])
            begin = i + 1
    return None
_CODE_STRING = re.compile(r"'((?:[^'\\\n]|\\.)*)'|\"((?:[^\"\\\n]|\\.)*)\"|`((?:[^`\\]|\\.)*)`"
                          r"|%x\{([^}]*)\}|qx\{([^}]*)\}|qx\(([^)]*)\)")
_CODE_LIST = re.compile(r"\[((?:\s*(?:'[^'\\\n]*'|\"[^\"\\\n]*\")\s*,?)+)\]")
# 문자열 안에서 글자를 숨기는 이스케이프 (`"\x72l"`): 문자열을 비우기 전 원래 코드에서 봄
_CODE_ESCAPE = re.compile(r"\\x[0-9a-fA-F]|\\u[0-9a-fA-F{]|\\[0-7]|\\N\{")
# 다음 프로그램을 실행하는 래퍼의 옵션 문법 (#163 재리뷰: 프로그램마다 인자 수가 다름 — sudo -n 은 값 없음, xargs -n 은
# 값 있음): (값 없는 글자, 값 있는 글자, 붙여서만 값을 받는 글자, 값 없는 긴 옵션, 값 있는 긴 옵션, 대입 낱말 허용,
# 옵션 뒤 위치 인자 수). 여기 없는 옵션·모양은 '모름' → 모든 낱말에서 인터프리터를 찾음 (보수적)
_WRAPPERS = {
    "env": ("i0v", "uC", "", {"--ignore-environment", "--null", "--debug"}, {"--unset", "--chdir"}, True, 0),
    "sudo": ("nEHkKbABPV", "ugCDhprtUT", "", {"--non-interactive", "--preserve-env", "--set-home", "--background"},
             {"--user", "--group", "--chdir", "--host", "--prompt", "--role", "--type", "--other-user"}, True, 0),
    "doas": ("n", "uC", "", set(), set(), False, 0),
    "nice": ("", "n", "", set(), {"--adjustment"}, False, 0),
    "nohup": ("", "", "", set(), set(), False, 0),
    "time": ("p", "", "", set(), set(), False, 0),
    "command": ("p", "", "", set(), set(), False, 0),
    "builtin": ("", "", "", set(), set(), False, 0),
    "exec": ("cl", "a", "", set(), set(), False, 0),
    "timeout": ("fvp", "sk", "", {"--foreground", "--preserve-status", "--verbose"}, {"--signal", "--kill-after"},
                False, 1),
    "xargs": ("0rtpxo", "InPLsdEa", "ile", {"--null", "--no-run-if-empty", "--verbose", "--interactive", "--exit",
                                            "--open-tty"},
              {"--max-args", "--max-procs", "--max-lines", "--max-chars", "--delimiter", "--eof", "--arg-file"},
              False, 0),
    "stdbuf": ("", "ioe", "", set(), {"--input", "--output", "--error"}, False, 0),
    "caffeinate": ("dimsu", "tw", "", set(), set(), False, 0),
    "unbuffer": ("p", "", "", set(), set(), False, 0),
}
_WRAPPERS["gtimeout"] = _WRAPPERS["timeout"]
# `<도구> run` 으로 다음 프로그램을 실행: (run 앞 옵션 문법, run 뒤 옵션 문법) — 위와 같은 꼴
_UV_NV = {"-q", "--quiet", "-v", "--verbose", "--offline", "--no-cache", "--frozen", "--locked", "--isolated",
          "--no-sync", "--no-project", "--no-dev", "--all-extras", "--active", "--no-config", "--no-progress"}
_UV_VAL = {"--with", "--python", "-p", "--project", "--directory", "--env-file", "--extra", "--group", "--package",
           "--with-requirements", "--index", "--index-url", "--cache-dir", "--config-file", "--with-editable"}
_RUN_TOOLS = {
    "uv": (("qv", "p", "", _UV_NV, _UV_VAL, False, 0), ("qv", "p", "", _UV_NV, _UV_VAL, False, 0)),
    "conda": (("", "", "", set(), set(), False, 0), ("", "np", "", {"--no-capture-output", "--live-stream"},
                                                     {"--name", "--prefix", "--cwd"}, False, 0)),
}
_RUN_TOOLS["mamba"] = _RUN_TOOLS["conda"]
for _tool in ("poetry", "pipenv", "pdm", "rye", "hatch", "pixi"):
    _RUN_TOOLS[_tool] = (("", "", "", set(), set(), False, 0), ("", "", "", set(), set(), False, 0))
# 인자가 데이터인 명령 (실행하지 않음): 이 뒤의 인터프리터 이름은 코드가 아님 (`echo "python3 -c …"`·`grep python`)
_DATA_COMMANDS = frozenset({
    "echo", "printf", "print", "grep", "egrep", "fgrep", "rg", "ag", "ack", "cat", "less", "more", "head", "tail", "wc",
    "ls", "git", "gh", "man", "which", "type", "whereis", "whatis", "file", "stat", "jq", "yq", "sort", "uniq", "cut",
    "tr", "diff", "cmp", "touch", "mkdir", "cp", "mv", "rm", "ln", "chmod", "tee", "test", "[", "[[", "true", "false",
    "cd", "pushd", "popd", "pwd", "basename", "dirname", "realpath", "readlink", "du", "df", "tree", "column", "fold",
    "fmt", "nl", "rev", "base64", "shasum", "sha256sum", "md5", "md5sum", "date", "sleep", "brew", "pip", "pip3",
    "npm", "pnpm", "yarn", "cargo", "rustc", "ruff", "pytest", "mypy", "black", "stoner",
})


def _skip_options(words: list, k: int, spec: tuple) -> int | None:
    """spec 문법으로 words[k:] 의 옵션(·대입·위치 인자)을 건너뛴 위치. 모르는 옵션이면 None."""
    nv, val, attach, long_nv, long_val, assigns, positional = spec
    n = len(words)
    while k < n:
        a = words[k].value
        if assigns and shellscan.is_assign(words[k]):
            k += 1
        elif a == "--":
            k += 1
            break
        elif a.startswith("--"):
            opt, eq, _ = a.partition("=")
            if opt in long_nv and not eq:
                k += 1
            elif opt in long_val:
                k += 1 if eq else 2
            else:
                return None
        elif a.startswith("-") and len(a) > 1:
            letters, j = a[1:], 0
            if letters.isdigit() and spec is _WRAPPERS["nice"]:  # nice -5
                k += 1
                continue
            while j < len(letters):
                ch = letters[j]
                if ch in nv:
                    j += 1
                elif ch in attach:
                    j = len(letters)
                elif ch in val:
                    if j + 1 == len(letters):
                        k += 1  # 값이 다음 낱말
                    j = len(letters)
                else:
                    return None
            k += 1
        else:
            break
    k += positional
    return k if k <= n else None


def _interpreter_at(words: list) -> int | None:
    """단순 명령 낱말에서 실행되는 인터프리터의 위치: 명령 이름 자리, 또는 다음 프로그램을 실행하는 래퍼(_WRAPPERS·
    `uv run` 등) 뒤. 래퍼 옵션을 모르거나 모르는 명령이면 보수적으로 모든 낱말에서 찾음. 인자가 데이터인 명령
    (_DATA_COMMANDS: echo·grep …)이면 None."""
    def anywhere(start: int) -> int | None:
        return next((i for i in range(start, len(words)) if _INTERPRETER_NAME.fullmatch(shellscan._name(words[i]))), None)

    k, n = 0, len(words)
    while k < n and (shellscan.is_assign(words[k]) or words[k].value in ("!", "{", "do", "then", "else", "elif", "if",
                                                                           "while", "until")):
        k += 1
    while k < n:
        name = shellscan._name(words[k])
        if _INTERPRETER_NAME.fullmatch(name):
            return k
        if name in _DATA_COMMANDS:
            return None
        if name in _WRAPPERS:
            nxt = _skip_options(words, k + 1, _WRAPPERS[name])
        elif name in _RUN_TOOLS:
            before, after = _RUN_TOOLS[name]
            nxt = _skip_options(words, k + 1, before)
            if nxt is not None and (nxt >= n or words[nxt].value != "run"):
                nxt = None
            nxt = None if nxt is None else _skip_options(words, nxt + 1, after)
        else:
            return anywhere(k + 1)  # 모르는 명령: 인자로 받은 프로그램을 실행할 수도 있음
        if nxt is None:
            return anywhere(k + 1)
        k = nxt
    return None


def _code_options(name: str, args: list) -> list:
    """인터프리터 이름 뒤 낱말(shellscan.Word)에서 코드 문자열 낱말들. 옵션 아닌 낱말(스크립트)·`--` 에서 멈춤."""
    base = re.sub(r"[\d.]+$", "", name)
    code, value, stop, long = _CODE_OPTS[base]
    out, i = [], 0
    while i < len(args):
        a = args[i].value
        nxt = args[i + 1] if i + 1 < len(args) else None
        if base == "deno":  # deno eval '<코드>'
            if a == "eval" and nxt is not None:
                out.append(nxt)
            return out
        if a == "--" or not a.startswith("-") or a == "-":
            return out
        if a.startswith("--"):
            opt, eq, rest = a.partition("=")
            if opt in long:
                if eq:
                    out.append(shellscan.Word(rest, args[i].quoted, args[i].vars))
                elif nxt is not None:
                    out.append(nxt)
                    i += 1
            i += 1
            continue
        letters = a[1:]
        for j, ch in enumerate(letters):
            rest = letters[j + 1:]
            if ch in code:
                if rest:
                    out.append(shellscan.Word(rest, args[i].quoted, args[i].vars))
                elif nxt is not None:
                    out.append(nxt)
                    i += 1
                break
            if ch in stop:
                return out
            if ch in value:
                i += not rest  # 값이 다음 낱말
                break
        i += 1
    return out


def _inline_codes(command: str) -> list | None:
    """명령(명령 치환 속 포함)의 인터프리터 코드 문자열 낱말 (`python3 -c '…'`·`node -e`·`ruby -e`·`perl -e`·`php -r`·
    `deno eval`). 인터프리터는 실행되는 자리만 (_interpreter_at: `.venv/bin/python -c`·`uv run python -c`·`env X=1 node -e`).
    못 읽으면 None."""
    out, pending = [], [command]
    while pending:
        try:
            simples, subs = shellscan.lex(pending.pop())
        except (shellscan.Unparsed, RecursionError):
            return None
        pending += subs
        for s in simples:
            words = [w for w in s.words if isinstance(w, shellscan.Word)]
            if (k := _interpreter_at(words)) is not None:
                lang = re.sub(r"[\d.]+$", "", shellscan._name(words[k]))
                out += [(w, lang) for w in _code_options(shellscan._name(words[k]), words[k + 1:])]
    return out


_INTERPOLATION = re.compile(r"#\{|\$\{|@\{|\{\$")  # 문자열 안에서 식을 실행 (Ruby·JS 템플릿·Perl·PHP)
_F_PREFIX = re.compile(r"(?<![\w])[rRbBuU]?[fF][rRbB]?$")  # Python f-string 접두


def _blank_strings(code: str) -> str:
    """코드의 문자열 글자를 비움 (따옴표·구분자는 남김): 출력만 하는 글(`print("os.environ")`)을 코드로 읽지 않게.
    문자열 안에서 식이 실행되는 것(f-string·`#{}`·`${}`·`@{}`·`{$}`)은 비우지 않음 (#163 재리뷰)."""
    def blank(m: re.Match) -> str:
        s = m.group(0)
        if _INTERPOLATION.search(s) or (s[0] in "'\"" and _F_PREFIX.search(code, 0, m.start())):
            return s
        return s[:3] + s[-1] if s[:2] in ("%x", "qx") else s[0] + s[-1]
    return _CODE_STRING.sub(blank, code)


_PY_BINDERS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Global, ast.Nonlocal, ast.ExceptHandler,
               ast.alias, ast.arg, ast.MatchAs, ast.MatchStar)


def _python_literal_name(code: str, name: str) -> bool:
    """Python 코드에서 변수 name 이 문자열 글자 하나로만 정해지는지 문법(ast)으로 확정: 바인딩은 모두 맨 바깥 문장
    `name = '<글자>'` 이고, name 을 읽는 첫 문장이 첫 대입 문장보다 뒤. 다른 바인딩(for·with·:=·+=·del·import·함수·인자·
    global …)·조건 식·이어 붙이기·f-string 이 있으면 False. 그 글자들은 따로 셸 명령으로 다시 판정함 (#163 재리뷰)."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return False
    first_assign = first_load = None
    allowed: set[int] = set()
    for i, stmt in enumerate(tree.body):
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name) \
                and stmt.targets[0].id == name and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
            allowed.add(id(stmt.targets[0]))
            first_assign = i if first_assign is None else first_assign
    if first_assign is None:
        return False
    for i, stmt in enumerate(tree.body):
        for node in ast.walk(stmt):
            if isinstance(node, ast.Name) and node.id == name:
                if isinstance(node.ctx, ast.Load):
                    first_load = i if first_load is None else first_load
                elif id(node) not in allowed:
                    return False
            elif isinstance(node, _PY_BINDERS) and name in (
                    getattr(node, "name", None), getattr(node, "asname", None), getattr(node, "arg", None),
                    *(node.names if isinstance(node, (ast.Global, ast.Nonlocal)) else ())):
                return False
    return first_load is not None and first_load > first_assign


def _code_strings(code: str) -> list[str]:
    """코드 안 문자열 글자 (따옴표·백틱·`%x{}`·`qx{}`) + 문자열만 든 목록을 공백으로 이은 것 (`['cat', '<경로>']`)."""
    found = [next(g for g in m.groups() if g is not None) for m in _CODE_STRING.finditer(code)]
    for m in _CODE_LIST.finditer(code):
        found.append(" ".join(next(g for g in x.groups() if g is not None)
                              for x in _CODE_STRING.finditer(m.group(1))))
    return [s for s in dict.fromkeys(found) if s.strip()]


def _code_undecidable(word, lang: str) -> str | None:
    """코드를 판정할 수 없는 이유, 또는 None. 기준 (docs/design/m4.md 와 같음):
    ① 셸 변수·치환이 코드에 들어가면 늘 (코드 자체를 모름) ② 파일·프로세스를 다루는 코드(_CODE_ACCESS)인데 경로·명령을
    실행 중에 만들어 쓰거나(_CODE_DYNAMIC) 그것을 받는 호출의 인자 중 하나라도 글자 그대로가 아니면(_PATH_CALL —
    #163 3차: 원본·목적지를 함께 받는 연산에서 읽은 값이 목적지가 되지 않게 모든 인자). 그 밖에는
    코드 안 문자열을 셸 명령으로 다시 판정 (self_rule) — 파일·프로세스를 안 다루는 코드는 그대로.
    첫 인자가 코드 안에서 문자열 글자만 대입한 변수(`p = 'README'; open(p)`)면 글자 그대로로 봄.
    호출·연산은 문자열을 비운 코드에서 찾음 (`print("os.environ")` 은 글일 뿐, #163 리뷰). 숨긴 글자(`"\\x72l"`)는 원래 코드로."""
    if word.vars or "$()" in word.value:
        return t("셸 변수·치환이 코드에 들어감")
    code = _blank_strings(word.value)
    if not _CODE_ACCESS.search(code):
        return None
    if m := _CODE_DYNAMIC.search(code) or _CODE_ESCAPE.search(word.value):
        return f"{t('경로·명령을 만들어 씀')} ({m.group(0).strip()})"
    for m in _PATH_CALL.finditer(code):
        args = _call_args(code, m.end())
        if args is None or not all(
                _LITERAL_ARG.fullmatch(a) or (
                    lang in ("python", "pypy") and (v := _ARG_NAME.fullmatch(a))
                    and _python_literal_name(word.value, v.group(1)))
                for a in args):
            return f"{t('경로·명령이 글자 그대로가 아님')} ({m.group(0).strip()}…)"
    return None


def self_rule(raw: str, ran, cwd: str | None, dispatcher: bool = False,
              principles: Path | None = None, depth: int = 0, walk: "_Walk | None" = None,
              code_text: bool = False) -> tuple[str, str] | None:
    """모든 세션의 Bash 자기 보호 규칙: (규칙 키, 이유) 또는 None. 판정은 늘 사용자 확인(dispatcher 는 거부).
    raw: 원문, ran: 판정할 글자 (shellscan.Executed). 규칙 키는 guard_policy.RULES 의 action.
    depth: 셸 문자열(`bash -c '…'`·`eval …`) 안으로 들어간 깊이 — 그 안 명령도 같은 규칙으로 다시 판정.
    walk: 셸 문자열 안까지 한 판정이 함께 쓰는 `**` 예산·폴더 목록·셸 문자열 수·마감 시간 (없으면 새로).
    code_text: raw 가 인터프리터 코드 안 문자열 (셸 명령처럼 다시 판정하되 명령 이름 자리의 변수는 보지 않음)."""
    if _too_large(raw):  # 분석이 hook timeout 을 넘길 수 있는 크기: 보지 않고 확인
        return "self.data-path", f"{t('stoner 데이터')}: {t('명령이 너무 길어 확인 못 함')}"
    if not depth and not code_text and (expanded_path := _literal_path_head(raw)):
        raw, ran = expanded_path, shellscan.executed(expanded_path)
    command = ran.text
    # stoner 명령 판정은 검색어(grep "stoner config set" …)도 뺀 글자로 — 실제로 실행되는 자리만 (경로 판정은 text 로)
    if m := _STONER_UNGUARD.search(ran.command_text) or _STONER_SELF.search(ran.command_text):
        return "self.setting", f"{t('stoner 설정 변경')}: {m.group(0).strip()}"
    if hit := bug_file_reason(command):
        return "self.bug-report", f"{t('GitHub 이슈 올리기')}: {hit}"
    if not dispatcher and not _PUBLIC_LOOKUP.fullmatch(raw.strip()) and (m := _STONER_SQL_READ.search(ran.command_text)):
        return "self.records",f"{t('stoner 데이터')}: {m.group(0).strip()}"
    if any(_DB_BY_INTERPRETER.search(x) for x in ran.exec_texts):  # 셸·인터프리터가 실제로 실행하는 글만
        return "self.db-interpreter", f"{t('stoner 데이터')}: stoner.db"
    if not listen_service_ok(raw) and (m := _LISTEN_CONTROL.search(command)):
        return "self.listen", f"{t('stoner listen 다시 띄우기·실행 환경 변경')}: {m.group(0).strip()}"
    if m := _STONER_KEYCHAIN.search(command):
        return "self.keychain", f"{t('stoner 채널 토큰(키체인)')}: {m.group(0).strip()}"
    command = " ; ".join(seg for seg in _SEGMENT.split(command) if not _listing_only(seg))
    walk = walk or _Walk()  # `**` 폴더 목록·예산·마감 시간은 판정 전체(셸 문자열 안까지)에 한 번
    listing = walk.listing
    if (walk.expired() or (bare := _bare_words(command, cwd)) is None
            or (globbed := _glob_words(command, cwd, raw, walk, listing)) is None or walk.expired()):
        return "self.data-path", f"{t('stoner 데이터')}: {t('낱말이 너무 많아 경로를 다 확인 못 함')}"
    paths = [(w, _norm(w, cwd)) for w in _path_words(command) + bare] + [(w, _norm(m, cwd)) for w, m in globbed]
    if hit := next((w for w, p in paths if _self_data(p)), None):
        return "self.data-path", f"{t('stoner 데이터')}: {hit}"
    # glob 옵션을 바꾼 명령의 glob 낱말은 넓게 펼침 (고정 접두 폴더부터, 숨김 이름까지): 데이터로 풀리면 확인
    if _glob_options(raw):
        if (opt := _option_globs(raw, cwd, walk, listing)) is None:
            return "self.data-path", f"{t('stoner 데이터')}: {t('낱말이 너무 많아 경로를 다 확인 못 함')}"
        if hit := next((w for w, m in opt if _self_data(_norm(m, cwd))), None):
            return "self.data-path", f"{t('stoner 데이터')}: {t('glob 옵션을 바꾼 명령')} — {hit}"
    if _SHELL_WRITE.search(command) and (
            hit := next((w for w, p in paths if _under(p, store.stoner_home()) and not _reports(p)), None)):
        return "self.home-write", f"{t('stoner 데이터')}: {hit}"
    if _SHELL_WRITE.search(command) and (hit := next((w for w, p in paths if _install_path(p, w, cwd)), None)):
        return "self.install-write", f"{t('stoner 설치 코드·실행 파일·launchd 등록')}: {hit}"
    if principles and _SHELL_WRITE.search(command) and (hit := next((w for w, p in paths if p == principles), None)):
        return "self.principles-write", f"{t('dispatcher 원칙 파일 쓰기')}: {hit}"
    # 명령 이름 자리가 변수·치환: 무엇을 실행할지 모름 → 값은 추적하지 않고 확인. 코드 안 문자열을 다시 판정할 때는 안 봄
    # (`"$HOME/x"` 같은 문자열은 명령이 아님)
    head, expanded = (None, []) if code_text else _dynamic_heads(raw, depth > 0)
    if head:
        return "self.dynamic-command", f"{t('변수·치환으로 정한 명령')}: {head}"
    # 인터프리터 코드 문자열(`python -c`·`node -e`…): 판정 못 하면 확인, 아니면 코드 안 문자열을 셸 명령으로 다시 판정.
    # 못 읽는 명령(None)은 위 규칙들이 원문으로 판정함
    codes = _inline_codes(raw) or []
    for word, lang in codes:
        if why := _code_undecidable(word, lang):
            return "self.inline-code", f"{t('인터프리터 코드를 판정 못 함')}: {why}"
    literals = list(dict.fromkeys(s for word, _ in codes for s in _code_strings(word.value)))
    # 셸 문자열 안 명령: 같은 규칙으로 다시 판정 (깊이·개수 상한, 못 읽으면 확인)
    if (scripts := _nested_scripts(raw)) is None:
        return "self.data-path", f"{t('stoner 데이터')}: {t('셸 문자열을 해석 못 함')}"
    scripts = list(dict.fromkeys(scripts + expanded))  # 글자 그대로 대입한 변수를 펼친 명령도 같은 규칙으로
    walk.scripts -= len(scripts) + len(literals)  # 셸 문자열 수 상한은 단계별이 아니라 판정 전체로
    if (scripts or literals) and (depth >= MAX_SHELL_DEPTH or walk.scripts < 0):
        return "self.data-path", f"{t('stoner 데이터')}: {t('셸 문자열이 너무 깊거나 많음')}"
    for script, literal in [(s, False) for s in scripts] + [(s, True) for s in literals]:
        if walk.expired():
            return "self.data-path", f"{t('stoner 데이터')}: {t('낱말이 너무 많아 경로를 다 확인 못 함')}"
        if _too_large(script):  # shellscan 보다 먼저
            return "self.data-path", f"{t('stoner 데이터')}: {t('명령이 너무 길어 확인 못 함')}"
        if hit := self_rule(script, shellscan.executed(script), cwd, dispatcher, principles, depth + 1, walk,
                            code_text=literal):
            return hit
    return None


def self_protect(tool: str, tool_input: dict, cwd: str | None, dispatcher: bool = False,
                 principles: Path | None = None) -> str | None:
    """모든 세션: stoner 데이터·설정·설치 코드·dispatcher 원칙 파일을 건드리면 이유 (사용자 확인), 아니면 None.
    dispatcher: 기록을 읽는 stoner 명령(stoner query·log --file)은 그대로 둠 (파일·DB 를 직접 여는 것은 똑같이 확인).
    principles: 설정된 dispatcher 원칙 파일 (principles_path). 쓰면 확인 — 다음 dispatcher 의 원칙이 바뀜."""
    if not isinstance(tool_input, dict):
        return None
    if tool == "Bash":
        command = tool_input.get("command")
        if not isinstance(command, str):
            return None
        if _too_large(command):  # shellscan 보다 먼저 (큰 명령은 읽는 것만으로 느림)
            return f"{t('stoner 데이터')}: {t('명령이 너무 길어 확인 못 함')}"
        # 메시지 본문·heredoc 글 속 낱말로 확인 창을 띄우지 않게
        hit = self_rule(command, shellscan.executed(command), cwd, dispatcher, principles)
        return hit[1] if hit else None
    paths = [(raw, _norm(raw, cwd)) for raw in _tool_paths(tool_input)]
    if (tool in _READ_TOOLS and tool not in _LIST_TOOLS) or tool in _WRITE_TOOLS:
        if hit := next((raw for raw, p in paths if _self_data(p)), None):
            return f"{t('stoner 데이터')}: {hit}"
    if tool in _WRITE_TOOLS and (
            hit := next((raw for raw, p in paths if _under(p, store.stoner_home()) and not _reports(p)), None)):
        return f"{t('stoner 데이터')}: {hit}"
    if tool in _WRITE_TOOLS and (hit := next((raw for raw, p in paths if _install_path(p, raw, cwd)), None)):
        return f"{t('stoner 설치 코드·실행 파일·launchd 등록')}: {hit}"
    if principles and tool in _WRITE_TOOLS and (hit := next((raw for raw, p in paths if p == principles), None)):
        return f"{t('dispatcher 원칙 파일 쓰기')}: {hit}"
    return None


DISPATCHER_DENY = ("dispatcher 세션이라 확인 창 대신 거부함 (사용자가 원격이라 창을 누를 수 없음). 다른 방법: "
                   "조회는 stoner inbox --all · stoner status · stoner who · stoner search, "
                   "설정·데이터 변경이나 확인이 필요한 일은 채널로 사용자 확인을 받은 뒤 작업 세션에 넘길 것 "
                   "(stoner send --kind handoff --to new). 지시서는 작업 폴더 .brief/ 에.")


# 표 판정기 + 일회 예외가 켜졌을 때 확인 이유에 붙이는 안내 (guard_exception)
EXCEPTION_HINT = "일회 예외: stoner exception request '<이 명령>' → 승인 전용 대화에서 사용자가 승인하면 10분 안에 한 번 이 확인을 건너뜀"

# dispatcher 가 stoner 데이터(DB·로그)를 직접 열려다 거부되면 붙이는 안내
READ_HINT = ("stoner 기록은 명령이나 MCP로 조회: stoner log --msg <id> (배달·깨우기·답장) · "
             "stoner log --delivery · stoner log --file listen · stoner net status <id> (agentnet tx·확인 블록) · "
             "stoner query \"SELECT …\" (읽기 전용, 읽을 수 있는 표는 stoner query --tables)")


def is_dispatcher(conn, *session_ids: str) -> bool:
    """역할 기록이 옛 세션 ID 에 남아 있어도 이어진 세션(continued_in)이면 dispatcher 로 봄."""
    ids = {store.resolve_session(conn, s) for s in session_ids}
    return any(store.resolve_session(conn, d) in ids
               for (d,) in conn.execute("SELECT session_id FROM session_role WHERE role = 'dispatcher'"))


def guarded(conn, session_id: str) -> bool:
    return conn.execute("SELECT 1 FROM session_guard WHERE session_id = ?", (session_id,)).fetchone() is not None


_STONER_SEND_TOOLS = {"mcp__stoner__send", "mcp__stoner__routine"}
_ROUTINE_MCP_TOOLS = {f"mcp__stoner__{name}" for name in shared.ROUTINE_MCP_TOOLS}


def _calls_stoner(tool: str, tool_input) -> bool:
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    return tool in _STONER_SEND_TOOLS or (tool == "Bash" and isinstance(command, str) and "stoner" in command)


class _Overtime(BaseException):
    """마감 신호. BaseException 이라 판정 안의 `except Exception`(grant 조회 등)에 흡수되지 않음 (#157 리뷰)."""


def _overtime(signum, frame):
    raise _Overtime


# 권한 생략(bypassPermissions)으로 띄운 작업 세션 (ingress.worker_bypass). Claude Code 문서는 이 모드에서 hook 의
# "ask" 가 창을 띄우는지 밝히지 않음 → 보호 판정이 자동 통과되지 않게 확인 대신 거부로 냄 ("deny" 는 모든 모드에서 막힘)
BYPASS_MODE = "bypassPermissions"
BYPASS_DENY = ("권한 확인 생략 모드로 띄운 작업 세션이라 확인 창 대신 거부함. 필요하면 dispatcher 에 회신해 "
               "사용자 확인을 받거나, 권한 생략 폴더(worker_permission_bypass_dirs) 밖에서 띄운 세션에 넘길 것.")


def bypass_mode(payload) -> bool:
    return isinstance(payload, dict) and payload.get("permission_mode") == BYPASS_MODE


def _bypass_reason(tool, tool_input, cwd, session_id, work_dirs) -> str | None:
    from stoner import guard_bypass  # 권한 생략 세션에서만 읽음
    return guard_bypass.reason(tool, tool_input, cwd, session_id, work_dirs)


def _ask_json(what: str, payload=None) -> str:
    reason = t("사용자 확인 필요 (stoner 데이터·설정 보호): {what}", what=what)
    decision = ASK
    if bypass_mode(payload):
        decision, reason = DENY, reason + "\n" + t(BYPASS_DENY)
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                              "permissionDecisionReason": reason}},
                      ensure_ascii=False)


def failed_ask(payload=None) -> str:
    """판정이 오류로 끝났을 때의 확인(ask) — 무응답은 통과라서 판정 실패를 무응답으로 내면 안 됨 (#157 재리뷰).
    권한 생략 세션이면 거부 (bypass_mode)."""
    return _ask_json(t("판정 중 오류로 끝내지 못함"), payload)


def check_in_time(payload: dict) -> str | None:
    """check 를 감시 시계(WATCHDOG_SECONDS) 안에서: 넘으면 판정을 멈추고 확인(ask). 판정이 hook timeout(5초)을 넘기면
    Claude Code 는 막지 않고 그대로 실행하므로, `**` 예산·마감이 안 걸리는 곳(realpath·shlex…)에서 느려져도 그 전에
    확인을 냄 (#156 재리뷰).

    SIGALRM 이라 주 스레드에서만 시계를 걺: hook 프로세스(stoner hook)는 늘 주 스레드에서 부름. 다른 스레드나 setitimer 가
    없는 곳에서는 시계 없이 check 를 그대로 부르며, 그때 보장은 `**` 판정 마감(MAX_GUARD_SECONDS)과 Rust hook 의 감시
    시계뿐. 이미 걸린 타이머는 끝나고 나서 남은 시간·반복 주기로 되살림 (판정 중에 울릴 차례였으면 바로 울림)."""
    import signal
    import threading
    if not hasattr(signal, "setitimer") or threading.current_thread() is not threading.main_thread():
        return check(payload)
    started = time.monotonic()
    old = signal.signal(signal.SIGALRM, _overtime)
    prev_left, prev_every = signal.setitimer(signal.ITIMER_REAL, WATCHDOG_SECONDS)
    try:
        try:
            return check(payload)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)  # 판정이 끝난 직후 울려도 아래 except 가 받음
    except _Overtime:
        return _ask_json(t("판정이 {s}초 안에 끝나지 않음", s=WATCHDOG_SECONDS), payload)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)
        if prev_left > 0:
            signal.setitimer(signal.ITIMER_REAL, max(prev_left - (time.monotonic() - started), 1e-6), prev_every)


def check(payload: dict) -> str | None:
    """PreToolUse hook. 표시가 붙은 세션이면 판정, 모든 세션에 stoner 자기 보호(self_protect). Claude hook 출력 JSON 또는 None.
    표시가 붙은 세션이 stoner 를 부르면 guard_pending 에 기록 (발신자를 무엇으로 넣든 표시가 따라가게)."""
    session_id = payload.get("session_id")
    if not session_id:
        return None
    tool, tool_input, cwd = payload.get("tool_name") or "", payload.get("tool_input") or {}, payload.get("cwd")
    conn = store.connect()
    try:
        sid = store.resolve_session(conn, session_id)
        dispatcher = is_dispatcher(conn, sid, session_id)
        # dispatcher 는 표시와 상관없이 제한하지 않음 (사용자가 직접 쓰는 세션). 보호 요청은 넘겨받은 세션에만 붙음 (store guard_on_ref)
        marked = guarded(conn, sid) and not dispatcher
        principles = principles_path(conn)
        work_dirs = None
        relay_only = False
        fast_read = fast_read_mode(conn)
        # M4 판정 표: 설정 guard_evaluator=table 을 터미널에서 승인했을 때만 (기본 legacy). Bash 만. 모듈은 그때만 읽음
        # (hook 호출마다 import 비용). 일회 예외(guard_exception)도 표일 때만, 그 설정도 터미널 승인
        table = tool == "Bash" and isinstance(tool_input, dict) and isinstance(tool_input.get("command"), str) \
            and evaluator(conn) == "table"
        excepting = False
        if table and not dispatcher:
            from stoner import guard_exception
            excepting = guard_exception.enabled(conn)
        safe_mcp: frozenset[str] = frozenset()
        # 작업 단위 승인·분류별 끄기 (workapprove.py): 보호 중인 세션은 받지 않음. 후보 명령일 때만 모듈을 읽음
        work_sessions, query_off = None, False
        if not marked and tool == "Bash" and isinstance(cwd, str) and isinstance(tool_input, dict):
            from stoner import workapprove
            if workapprove.candidate(tool_input.get("command")):
                work_sessions = [session_id, *[s for s in (sid, *store.session_chain(conn, session_id)) if s != session_id]]
            query_off = not dispatcher and _STONER_SQL_READ.search(str(tool_input.get("command"))) is not None \
                and workapprove.category_off(conn, workapprove.QUERY_READ)
        grants, work = [], []
        if not marked and not dispatcher:  # '같은 종류 허용' (grant.py): 보호 중인 세션·dispatcher 는 받지 않음
            grants = _grants(conn, sid, session_id, cwd)
            if grants:
                from stoner import confine
                work = confine.roots(conn, session_id, cwd if isinstance(cwd, str) else None)
        scope_req, scope_mode = None, "off"
        raw_command = tool_input.get("command") if isinstance(tool_input, dict) else None
        if not marked and not dispatcher and tool == "Bash" and isinstance(cwd, str):
            from stoner import scope  # M3: push 후보만 (범위는 listen 메모리, 여기서는 대상만 계산해 물음)
            if scope.candidate(raw_command):
                scope_mode = scope.mode(conn)
                if scope_mode != "off":
                    scope_req = scope.request_of(sid, cwd, raw_command, conn=conn)
        bypass_work = None
        if not marked and not dispatcher and bypass_mode(payload):
            bypass_work = [Path(r[0]) for r in conn.execute(
                "SELECT worktree_path FROM session_worktree WHERE session_id IN (?, ?)", (sid, session_id))]
            bypass_work += [Path(cwd)] if isinstance(cwd, str) and cwd else []
        if marked:
            safe_mcp = frozenset(n.strip() for n in store.get_setting(conn, SAFE_MCP, "").split(",") if n.strip())
            relay_only = peers_of(conn, sid) == {RELAY}  # 본인 요청이지만 relay 를 거쳐 온 것 (문구만 다름)
            work_dirs = [Path(r[0]) for r in conn.execute(
                "SELECT worktree_path FROM session_worktree WHERE session_id IN (?, ?)", (sid, session_id))]
            work_dirs += [Path(cwd)] if isinstance(cwd, str) and cwd else []
            if _calls_stoner(tool, tool_input):
                now = time.time()
                with conn:
                    conn.execute("DELETE FROM guard_pending WHERE at < ?", (now - 60,))
                    conn.execute("INSERT OR REPLACE INTO guard_pending (session_id, at) VALUES (?, ?)", (sid, now))
    finally:
        conn.close()
    cwd_s = cwd if isinstance(cwd, str) else None
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    table_self = None  # 표 판정이 stoner 자기 보호로 걸렸을 때의 이유
    table_blocks_fast_read = False
    if table:
        from stoner import guard_policy
        provenance = "dispatcher" if dispatcher else "marked" if marked else "unmarked"
        d = guard_policy.evaluate(command, cwd_s, provenance, session_id, principles)
        excepting = excepting and d.verdict == ASK and not d.incomplete and provenance != "dispatcher"
        if excepting:
            from stoner import guard_exception
            if guard_exception.lift(session_id, cwd_s, command):
                return None  # 사람이 승인한 일회 예외: guard 가 막지 않을 뿐, Claude Code 자체 권한 확인은 그대로
        verdict = (d.verdict, d.reason) if d.family == "marked" else None
        table_self = d.reason if d.family == "self" else None
        # A record read may take the existing read-only path. Keep the table decision
        # as the fallback when parsing, path checks or the fast-read setting reject it.
        table_blocks_fast_read = table_self is not None and (
            d.incomplete or any(c.family != "none" and c.rule_id != "self.records@unmarked"
                                for c in d.components)
        )
    else:
        verdict = decide(tool, tool_input, cwd, session_id, work_dirs, safe_mcp, dispatcher) if marked else None
    # 권한 생략 세션: 확인 창이 막던 것 중 'PR 까지 자율' 을 넘는 것은 거부 (guard_bypass: 비밀값·작업 폴더 밖 쓰기·
    # 에이전트 설정·기본 브랜치 push·merge)
    if bypass_work is not None and (secret := _bypass_reason(tool, tool_input, cwd_s, session_id, bypass_work)):
        return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": DENY,
                                                  "permissionDecisionReason": t("차단 (권한 확인 생략 세션): {what}",
                                                                                what=secret)}}, ensure_ascii=False)
    # 자동 허용은 stoner 설정·데이터 보호(self_protect) 를 통과한 것만: readonly 판정에 구멍이 있어도 설정 변경은 확인.
    # dispatcher=True 로 부르는 것은 기록을 읽는 stoner 명령(stoner query·log --file)만 그 판정에서 빼기 위함
    public = isinstance(command, str) and _PUBLIC_LOOKUP.fullmatch(command.strip())
    if not verdict and not table_blocks_fast_read and (not marked or public) and fast_read in ("allow", "quiet") and tool == "Bash" and _mentions_stoner(tool_input, cwd) and \
            not self_protect(tool, tool_input, cwd_s, dispatcher=True) and \
            (rule := readonly.command((tool_input or {}).get("command"), cwd_s)):
        if fast_read == "quiet":
            return None
        _audit(session_id, rule, tool_input.get("command"))
        return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                                  "permissionDecisionReason": t("읽기 전용 명령 (stoner): {rule}", rule=rule)}},
                          ensure_ascii=False)
    if verdict:
        decision, what = verdict
        data = what.startswith(t("stoner 데이터 읽기·쓰기"))
        if relay_only:
            reason = t("차단 (Slack relay 로 받은 요청이라 보호 중인 세션): {what}", what=what) if decision == DENY \
                else t("사용자 확인 필요 (Slack relay 로 받은 요청이라 보호 중인 세션): {what}", what=what)
        else:
            reason = t("차단 (다른 사람의 요청을 받은 세션): {what}", what=what) if decision == DENY \
                else t("사용자 확인 필요 (다른 사람의 요청을 받은 세션): {what}", what=what)
    elif what := (table_self if table else self_protect(tool, tool_input, cwd_s, dispatcher or query_off, principles)):
        decision, reason = ASK, t("사용자 확인 필요 (stoner 데이터·설정 보호): {what}", what=what)
        data = what.startswith(t("stoner 데이터"))
    elif (not marked and fast_read == "allow" and os.environ.get(shared.CLAUDE_ROUTINE_ENV) == "1"
          and tool in _ROUTINE_MCP_TOOLS):
        decision, reason, data = "allow", t("일상 stoner MCP 도구"), False
    elif grants and isinstance(tool_input, dict) and (hit := _grant_hit(grants, tool, tool_input, cwd_s, work)):
        from stoner import grant
        if not grant.audit(session_id, hit[0], hit[1], tool, tool_input):
            return None  # 기록을 못 남기면 자동 허용하지 않음 (평소 확인 창)
        return grant.decision(*hit)
    elif work_sessions and (work_hit := _work_decide(work_sessions, command, cwd_s)):
        return work_hit  # 사람이 승인한 작업 범위 안이거나 그 분류를 터미널 승인으로 끈 자기 저장소 명령
    elif scope_req is not None:  # M3 범위 반복 승인: on 이고 listen 이 이 동작에 한 번을 예약했을 때만 허용
        from stoner import scope
        return scope.decide(scope_req, scope_mode)
    else:
        return None
    if decision == ASK and dispatcher:
        # dispatcher 는 사람이 원격이라 확인 창을 누를 수 없음 → 멈추지 않게 거부하고 다른 길을 알려 줌
        decision, reason = DENY, reason + "\n" + t(DISPATCHER_DENY)
    elif decision == ASK and bypass_mode(payload):
        decision, reason = DENY, reason + "\n" + t(BYPASS_DENY)
    if data:  # stoner 기록은 명령으로 읽으면 확인 없이 됨 → 다음부터 그 길로
        reason += "\n" + t(READ_HINT)
    if excepting and decision == ASK and not marked:  # 일회 예외가 켜졌을 때만 (요청은 보호 중인 세션이 없을 때만 됨)
        reason += "\n" + t(EXCEPTION_HINT)
    if decision == ASK:
        _observe_prompt(payload, session_id)
        _record_remote_ask(payload)
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                              "permissionDecisionReason": reason}}, ensure_ascii=False)


def _work_decide(sessions: list, command, cwd) -> str | None:
    from stoner import workapprove
    conn = store.connect()
    try:
        return workapprove.decide(conn, sessions, command, cwd)
    except Exception:  # noqa: BLE001 — 판정을 못 하면 평소 확인
        return None
    finally:
        conn.close()


def _grant_hit(grants: list[dict], tool: str, tool_input: dict, cwd, work):
    from stoner import grant
    return grant.match(grants, tool, tool_input, cwd, work)


def _grants(conn, sid: str, session_id: str, cwd) -> list[dict]:
    """이 세션의 살아 있는 '같은 종류 허용'. 표가 없는 옛 DB·설정 off 면 빈 목록."""
    from stoner import grant
    try:
        if not grant.enabled(conn):
            return []
        return grant.live(conn, sid, *store.session_chain(conn, session_id))
    except Exception:  # sqlite3.OperationalError 등 — 판정은 평소대로
        return []


def _mentions_stoner(tool_input: dict, cwd) -> bool:
    """읽기 전용 빠른 허용(fast_read)의 조건: 도구 입력·cwd 글자에 stoner·데이터 폴더가 적힌 호출.
    Rust hook(native/src/bin/hook.rs pre_tool_use)은 이 밖에 링크·상대 경로를 풀면 데이터 폴더인 호출도 넘기지만(self_protect
    판정용), 그런 호출은 여기서 걸러져 빠른 허용을 받지 않음 → 두 경로가 같은 결과 (tests/test_hook_contract.py,
    tests/test_native_guard_paths.py)."""
    seen = json.dumps(tool_input, ensure_ascii=False) + (cwd if isinstance(cwd, str) else "")
    return "stoner" in seen or any(str(p) in seen for p in (store.stoner_home(), store.data_dir(), store.db_path()))


def _observe_prompt(payload: dict, session_id: str) -> None:
    """M6: 사람에게 띄운 guard 확인창 한 번. 식별자만 남기고 명령은 남기지 않음. 실패해도 판정에는 영향 없음."""
    from stoner import health
    prompt_id = payload.get("tool_use_id") or f"{session_id}@{time.time()!r}"
    try:
        conn = store.connect()
    except Exception:  # noqa: BLE001 — 계측은 판정을 막지 않음
        return
    try:
        with conn:
            health.observe(conn, health.GUARD_PROMPT, {"id": str(prompt_id), "session": session_id}, time.time(),
                           source="guard")
    except Exception:  # noqa: BLE001
        pass
    finally:
        conn.close()


def _record_remote_ask(payload: dict) -> None:
    """guard 가 띄운 확인 창도 일반 권한 확인처럼 채널·dispatcher 로 가게 remote_ask 에 기록 (remote.record_guard_ask).
    실패해도 판정에는 영향 없음."""
    try:
        from stoner import remote
        remote.record_guard_ask(payload, time.time())
    except Exception:  # noqa: BLE001 — 알림 기록은 판정을 막지 않음
        pass


def _audit(session_id: str, rule: str, command) -> None:
    """확인 없이 허용한 명령 기록 (stoner log --file auto-allow). 실패해도 판정에는 영향 없음."""
    from stoner.channels import redact
    try:
        line = " ".join(str(command or "").split())[:300]
        with open(store.db_path().parent / "auto-allow.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {str(session_id)[:8]} [{rule}] {redact(line)}\n")
    except OSError:
        pass


def mark_message(conn, message_id: str, peer: str) -> None:
    """다른 사람의 요청을 담은 메시지 표시. 이 메시지를 받는 세션에 표시가 붙음 (trigger)."""
    conn.execute("INSERT OR IGNORE INTO message_guard (message_id, peer) VALUES (?, ?)", (message_id, peer))


TYPED_SEC = 30  # stoner 가 채널 답장을 입력창에 넣은 뒤 이 안에 온 프롬프트는 사용자 입력으로 보지 않음
# 깨우기 알림(adapters.herdr_notice)의 고정 머리말 (한·영)
_STONER_NOTICE = ("[stoner 알림 —", "[stoner notice —")


def typed(conn, session_id: str, now: float) -> None:
    """stoner 가 이 세션 입력창에 채널 글을 넣기 직전에 기록. 그 프롬프트로 relay 표시가 풀리지 않게 (on_prompt)."""
    conn.execute("DELETE FROM typed_prompt WHERE at < ?", (now - TYPED_SEC,))
    conn.execute("INSERT OR REPLACE INTO typed_prompt (session_id, at) VALUES (?, ?)",
                 (store.resolve_session(conn, session_id), now))


def on_prompt(conn, session_id: str, prompt, now: float) -> None:
    """UserPromptSubmit: 사용자가 직접 입력한 턴이면 relay 표시를 풂 (표시를 세션 단위 → 요청 단위로).
    이 턴에 relay 메시지가 다시 전달되면 trigger 로 다시 붙으므로 메일 주입보다 먼저 불러야 함.
    stoner 가 넣은 프롬프트(깨우기 알림·채널 답장)는 사용자 입력이 아니라 그대로 둠. 다른 사람 요청 표시는 세션 단위 유지."""
    if not _typed_by_user(conn, session_id, prompt, now):
        return
    sid = store.resolve_session(conn, session_id)
    conn.execute("DELETE FROM session_guard WHERE peer = ? AND session_id IN (?, ?)", (RELAY, session_id, sid))


def _typed_by_user(conn, session_id: str, prompt, now: float) -> bool:
    """stoner 가 넣은 프롬프트(깨우기 알림·채널 답장)가 아니면 True."""
    if isinstance(prompt, str) and prompt.lstrip().startswith(_STONER_NOTICE):
        return False
    sid = store.resolve_session(conn, session_id)
    return not conn.execute("SELECT 1 FROM typed_prompt WHERE session_id = ? AND at >= ?",
                            (sid, now - TYPED_SEC)).fetchone()


PROMPT_KEEP_SEC = 3 * 86400


def record_prompt(conn, session_id: str, prompt, now: float) -> str | None:
    """UserPromptSubmit: dispatcher 터미널에 사용자가 직접 입력한 프롬프트를 기록하고 그 ID (아니면 None).
    hook 이 받은 입력만 기록 — dispatcher 가 handoff 에 --ref '#<ID>' 로 붙이면 받는 세션에 원문이 보임
    (mailbox.verified_terminal_request). 원문이 다른 세션 컨텍스트로 퍼지므로 비밀값 모양은 가린 뒤 저장 (runask.mask)."""
    from stoner import mailbox, runask
    if not isinstance(prompt, str) or not prompt.strip() or not mailbox.is_dispatcher(conn, session_id):
        return None
    sid = store.resolve_session(conn, session_id)
    if not _typed_by_user(conn, session_id, prompt, now):
        return None
    conn.execute("DELETE FROM terminal_prompt WHERE at < ?", (now - PROMPT_KEEP_SEC,))
    pid = secrets.token_hex(4)
    conn.execute("INSERT INTO terminal_prompt (id, session_id, text, at) VALUES (?, ?, ?, ?)",
                 (pid, sid, runask.mask(prompt), now))
    return pid


def peers_of(conn, session_id: str) -> set[str]:
    return {r[0] for r in conn.execute("SELECT peer FROM session_guard WHERE session_id = ?", (session_id,))}


def main(off: str | None) -> None:
    conn = store.connect()
    if off:
        with conn:
            n = conn.execute("DELETE FROM session_guard" + ("" if off == "all" else " WHERE session_id = ?"),
                             () if off == "all" else (store.resolve_session(conn, off),)).rowcount
        print(t("보호 해제: {n}개 세션", n=n))
        return
    rows = conn.execute(
        "SELECT g.session_id, group_concat(g.peer, ', '), MIN(g.since), s.title, s.ended_at FROM session_guard g "
        "LEFT JOIN agent_session s ON s.session_id = g.session_id GROUP BY g.session_id ORDER BY MIN(g.since)").fetchall()
    if not rows:
        print(t("보호 중인 세션 없음"))
        return
    print(t("보호 중인 세션 (다른 사람의 요청 또는 Slack relay 로 받은 요청):"))
    for sid, peers, since, title, ended in rows:
        mark = " (ended)" if ended else ""
        print(f"  {sid}  {time.strftime('%m-%d %H:%M', time.localtime(since))}  ← {peers}  {title or ''}{mark}")
    print(t("풀기: stoner guard --off <세션 ID|all>"))
