"""위험 작업 권한 확인을 dispatcher 에 넘길 때 붙이는 '가린 전문 + 구조화 요약'.

채널(텔레그램) 글은 지금처럼 내용을 가리고, dispatcher 전용 알림(remote.forward_text)에만 붙임: dispatcher 가 명령을 보고
사용자에게 무엇을 허용하려는 것인지 판단·추천해 줄 수 있게. 승인은 여전히 사용자만 (승인 전용 대화 /run 코드 또는 탭).
- 전문: Bash 명령(긴 명령은 기록이 없어 빼고 '확인 불가'), 그 밖의 도구는 입력 요약. 숨은 문자가 있으면 뺌
- 가림(best-effort): 이어쓰기(\\⏎)를 합친 전체에 runask.mask + 넓은 가림(변수 할당값 전부·비밀값 이름 뒤 낱말·긴 값·base64·
  Cookie 같은 헤더·htpasswd -b·--password-stdin 앞 echo 등)
- 탐지(suspects): 가림보다 넓게. 걸리면 '⚠ 비밀값 포함 의심 (이유)' 와 함께 사용자에게 노출 사실·대응(키 교체 등)을 알리라고 적음.
  워커가 비밀값을 확인창에 올렸으면 이미 노출된 것이라, 숨기기보다 dispatcher 가 알아채고 사용자에게 대응을 권하는 쪽
- 지켜야 할 선: 전문·값은 채널 글·--ask 본문·턴 요약에 옮기지 않음 (forward_text 머리 경고 + dispatcher 원칙)
- 구조화 요약은 명령 글자만 보고 규칙으로 만듦 (에이전트 설명은 믿지 않음). 분석 못 하는 꼴(셸 -c·변수·치환·별칭·xargs·
  긴 명령)은 force '모름'. --mirror·--delete·:브랜치·--prune 같은 원격 덮어쓰기·삭제도 force 와 같이 표시
설정 remote_dispatcher_danger_detail=off 면 붙이지 않음 (기본 켬)."""
import re

from stoner import i18n, store

_EN = {
    "🔎 dispatcher 전용 — 판단·추천용 (승인은 사용자만)":
        "🔎 Dispatcher only — for judging and recommending (only the user approves)",
    "⛔ 아래 전문·대상·폴더를 채널 글·--ask 본문·턴 요약에 옮기지 말 것 — 사용자에게는 종류와 위험만 한 줄로":
        "⛔ Do not copy the full text, targets or folder below into channel posts, --ask text or your turn summary — "
        "tell the user only the kind and risk in one line",
    "종류: {kinds}": "Kind: {kinds}",
    "대상: {targets}": "Target: {targets}",
    "force: {force}": "Force: {force}",
    "작업 폴더: {cwd}": "Working folder: {cwd}",
    "예": "yes", "아니오": "no", "모름": "unknown", "(모름)": "(unknown)",
    "확인 불가 (명령 전체를 기록하지 못함)": "cannot tell (the full command was not recorded)",
    "모름 (규칙이 분석 못 하는 꼴: {why})": "unknown (a form the rules cannot analyze: {why})",
    "예 ({why})": "yes ({why})",
    "원격 {remote}": "remote {remote}", "브랜치 {refs}": "branch {refs}", "저장소 {repo}": "repo {repo}",
    "PR {pr}": "PR {pr}", "gh {group} {action}": "gh {group} {action}", "git {sub}": "git {sub}",
    "gh api {method} {path}": "gh api {method} {path}",
    "전문 (비밀값 가림, best-effort):": "Full text (secrets masked, best effort):",
    "전문 없음 — 명령이 길어 기록하지 못함": "No full text — the command was too long to record",
    "전문 없음 — 숨은 문자가 있음": "No full text — it contains hidden characters",
    "⚠ 비밀값 포함 의심 (이유: {why})": "⚠ May contain secrets (why: {why})",
    "dispatcher: 사용자에게 노출 사실과 대응(키 교체·env 파일로 옮기기)을 알릴 것, 값은 옮기지 말 것":
        "dispatcher: tell the user it was exposed and what to do (rotate the key, move it to an env file); "
        "never copy the value",
    "위험 분류 비밀값": "secret risk class", "도구 입력의 키 이름": "key names in tool input",
    "변수 할당값": "variable assignment", "비밀값 이름 다음 낱말": "word after a secret name",
    "인증 헤더": "auth header", "알려진 토큰 모양": "known token shape", "주소 속 계정": "credentials in URL",
    "개인 키": "private key", "비밀값 파일": "secret file", "숫자·글자가 섞인 낱말": "word mixing digits and letters", "비밀번호를 인자로 받는 명령": "command taking a password argument", "긴 토큰": "long token", "알려진 비밀값 모양": "known secret shape",
    "가린 뒤에도 비밀값 모양이 남음": "secret-like text remains after masking",
    "… (뒤 {n}자 생략)": "… ({n} more chars omitted)",
}
t = i18n.translator(_EN)

SETTING = "remote_dispatcher_danger_detail"
SECRET = "비밀값"
TEXT_MAX = 4000
HIDE = "[가림]"

# ---------- 가림 ----------
_CONT = re.compile(r"\\\r?\n")  # 셸처럼 \⏎ 를 빈 글자로 합침 (값 한가운데 이어쓰기도 한 낱말로)
_VALUE = r"(\[[^\]\n]*가림\]|\"(?:[^\"\\\n]|\\.)*\"|'[^'\n]*'|[^\s;&|)]+)"
_SECRET_WORD = (r"(?:secret|passw\w*|pass|pwd|pw|token|auth\w*|api[_-]?key|access[_-]?key|private[_-]?key|credential\w*|"
                r"creds?|cookie|session|key|비번|비밀번호|암호)")
# 비밀값 이름과 값 사이: 빈칸·= · : · JSON 목록의 ", " · 'is'·'은/는' 같은 이음말
_SEP = r"[\"']?(?:\s*[=:]\s*|\s*,\s*|\s+)[\"']?(?:(?:is|was|=|은|는|이|가)\s+)?"
# 값을 다음 낱말로 받는 비밀번호 옵션 (명령별). 붙여 쓴 꼴(-pXXX)은 attached 에 든 옵션만
_PW_OPTS = [
    (r"mysql\w*|mariadb\w*|mysqldump", ("-p",), ("-p",)),
    (r"sqlcmd|bcp|osql", ("-P",), ("-P",)),
    (r"zip|unzip|zipcloak", ("-P", "--password"), ()),
    (r"7z|7za|7zz", (), ("-p",)),
    (r"openssl", ("-k", "-pass", "-passin", "-passout"), ()),
    (r"redis-cli|keydb-cli", ("-a", "--pass"), ()),
    (r"ldap\w+", ("-w",), ()),
    (r"security", ("-w", "-p"), ()),
    (r"sshpass", ("-p",), ("-p",)),
    (r"gh\s+secret\s+set|gh\s+variable\s+set", ("-b", "--body"), ()),
    (r"wget|curl", ("--password", "--proxy-password"), ()),
    (r"(?:docker|podman|nerdctl|buildah|skopeo|oras)\s+login|helm\s+registry\s+login|helm\s+repo\s+add",
     ("-p", "--password"), ()),
]
_SCRUB = [
    # 헤더: Authorization·Cookie·X-…-Key/Token 등은 줄 끝(또는 따옴표)까지
    (re.compile(r"(?i)((?:authorization|proxy-authorization|cookie|set-cookie|x-[\w-]*(?:key|token|secret|auth)[\w-]*)"
                r"\s*:\s*)[^'\"\n]+"), r"\1" + HIDE),
    # 변수 할당은 이름과 상관없이 값 전부 (DB_PASS=… · export MYSQL_PWD=… · 주소 쿼리 access_token=…)
    (re.compile(r"(?<![\w.:/-])([A-Za-z_]\w*=)" + _VALUE), r"\1" + HIDE),
    # JSON·설정 꼴: "client_secret": "…"
    (re.compile(r"(?i)(\"[\w.-]*" + _SECRET_WORD + r"[\w.-]*\"\s*:\s*)(\"[^\"\n]*\"|[^\s,}]+)"), r"\1" + HIDE),
    # {"name": "DB_PASSWORD", "value": "…"} (이름과 값이 따로 있는 꼴, 순서 무관)
    (re.compile(r"(?i)(\"name\"\s*:\s*\"[^\"\n]*" + _SECRET_WORD + r"[^\"\n]*\"\s*,\s*\"value\"\s*:\s*)(\"[^\"\n]*\"|[^\s,}]+)"),
     r"\1" + HIDE),
    (re.compile(r"(?i)(\"value\"\s*:\s*)(\"[^\"\n]*\"|[^\s,}]+)(?=\s*,\s*\"name\"\s*:\s*\"[^\"\n]*" + _SECRET_WORD + ")"),
     r"\1" + HIDE),
    # 비밀값 이름 뒤 낱말: password hunter2 · --token 값 · pw: 값 · 비번 값 · "--password", "값" · password is 값
    (re.compile(r"(?i)((?<![\w])-{0,2}[\w.:/-]*" + _SECRET_WORD + r"[\w.-]*" + _SEP + r")(?!-)" + _VALUE),
     r"\1" + HIDE),
    # smbclient -U 사용자%비밀번호 · curl -u 사용자:비밀번호
    (re.compile(r"((?<!\S)(?:(?:-U|-u)[ \t=]*|--user(?:name)?[ \t=]+)[^\s%:'\"]+[%:])" + _VALUE), r"\1" + HIDE),
    # vault login 토큰 (위치 인자)
    (re.compile(r"(\bvault\s+login\s+(?:-\S+\s+)*)(?!-)" + _VALUE), r"\1" + HIDE),
    # htpasswd -b 파일 사용자 비밀번호
    (re.compile(r"(\bhtpasswd\s+(?:-\w+\s+)*?-\w*b\w*\s+(?:-\w+\s+)*\S+\s+\S+\s+)" + _VALUE), r"\1" + HIDE),
    # base64 꼴 (소문자와 대문자·숫자가 섞인 것만: password= 같은 이름은 남김)
    (re.compile(r"(?<![\w/+])(?=[A-Za-z0-9+/]*[a-z])(?=[A-Za-z0-9+/]*[A-Z0-9+/])[A-Za-z0-9+/]{8,}={1,2}(?![\w=])"), HIDE),
]
# 표준 입력·파일로 비밀번호를 넘기는 꼴: echo 값 | … --password-stdin · echo 값 | sudo -S · echo 값 > f && rsync --password-file
_PW_SINK = r"(?:--password-(?:stdin|file)|--with-token|\bsudo\s+(?:-\S+\s+)*-\w*S\b|\bchpasswd\b|\bpasswd\b|--stdin)"
_ESCAPED_SECRET = re.compile(r"(?i)((?<![\w])-{0,2}[\w.:/-]*" + _SECRET_WORD + r"[\w.-]*\s*[=:\s]\s*)"
                             r"(\"(?:[^\"\\\n]|\\.)*\\\"(?:[^\"\\\n]|\\.)*\")")
# echo·printf 의 인자 전부 (printf '%s\n' 값1 값2 …), 리다이렉트 앞까지
_ECHO_STDIN = re.compile(r"(\b(?:echo|printf)\s+(?:-\w+\s+)*)" + _VALUE + r"(?:[ \t]+(?![<>]|\d>)" + _VALUE + r")*"
                         r"(?=[^\n]*" + _PW_SINK + ")")
# expect 스크립트의 send "값"
_EXPECT_SEND = re.compile(r"(\bsend\s+(?:-\S+\s+)*)" + _VALUE)
# <<< 값 (비밀번호를 받는 명령에서만: 셸에 넘기는 <<< 'git push -f' 는 남겨 판단에 씀)
_HERESTRING = re.compile(r"(<<<\s*)" + _VALUE)
_HERESTRING_CMD = re.compile(r"(?i)" + _PW_SINK + r"|\bkeyring\b|\bsecret\b|\bpassw|\btoken\b|\bvault\b|\bsecurity\b")
# printf -v 이름 형식 값… → 형식 뒤 값 전부
_PRINTF_V = re.compile(r"(\bprintf\s+-v\s+\S+\s+" + _VALUE + r")((?:[ \t]+[^\s;&|]+)+)")
# 셸 주석: 줄 첫머리나 빈칸 뒤 # 부터 줄 끝까지 (주소의 #조각은 남김)
_COMMENT = re.compile(r"(?:(?<=\s)|^)#[^\n]*", re.M)
_LONG = re.compile(r"(?<![\w+/=.-])[A-Za-z0-9_+=.-]{16,}(?![\w+/=.-])")
_PREFIXES = re.compile(r"(?i)\b(?:sk[-_]|ghp_|ghs_|gho_|ghu_|ghr_|github_pat_|xox[a-z]-|xapp-|npm_|GOCSPX-|AKIA|ASIA|eyJ)"
                       r"[A-Za-z0-9_-]{4,}")


def _long_secret(word: str) -> bool:
    """규칙이 모르는 긴 값: 숫자와 글자가 섞였거나, 한 낱말 덩어리가 16자 이상 (sk_live_abc… · 해시·키).
    feat/danger-ask 같은 낱말 이어 붙인 이름은 남김."""
    letters = re.findall(r"[A-Za-z]+", word)
    return bool((re.search(r"\d", word) and letters) or any(len(x) >= 16 for x in letters))


def _pw_opts(text: str) -> str:
    """명령별 비밀번호 옵션 다음 낱말(또는 붙여 쓴 값)을 가림: mysql -p 값 · sqlcmd -P 값 · redis-cli -a 값 …"""
    for cmd, spaced, attached in _PW_OPTS:
        for m in list(re.finditer(r"(?:^|(?<=[\s;&|(/]))(?:" + cmd + r")(?=\s)([^\n;&|]*)", text)):
            seg = m.group(1)
            if spaced:
                opt = "|".join(re.escape(o) for o in spaced)
                seg = re.sub(r"((?<!\S)(?:" + opt + r")(?:[ \t]+|=))(?!-)" + _VALUE, r"\1" + HIDE, seg)
            if attached:
                opt = "|".join(re.escape(o) for o in attached)
                seg = re.sub(r"((?<!\S)(?:" + opt + r"))(?![ \t=]|" + re.escape(HIDE) + r")" + _VALUE, r"\1" + HIDE, seg)
            text = text[:m.start(1)] + seg + text[m.end(1):]
    return text


def scrub(text: str) -> str:
    """명령 전체(이어쓰기 합친 뒤)에서 비밀값을 넓게 가림."""
    from stoner import runask
    text = _CONT.sub("", text)
    # \" 가 든 큰따옴표 값은 runask.mask 가 \" 에서 끊으므로 먼저 통째로 가림
    text = _ESCAPED_SECRET.sub(r"\1" + HIDE, text)
    text = runask.mask(text)
    text = _COMMENT.sub("# " + HIDE, text)
    text = _ECHO_STDIN.sub(r"\1" + HIDE, text)
    if re.search(r"\b(?:expect|spawn)\b", text):
        text = _EXPECT_SEND.sub(r"\1" + HIDE, text)
    text = _PRINTF_V.sub(lambda m: m.group(1) + " " + HIDE, text)
    text = "\n".join(_HERESTRING.sub(r"\1" + HIDE, ln) if _HERESTRING_CMD.search(ln) else ln for ln in text.split("\n"))
    text = _pw_opts(text)
    for pattern, shown in _SCRUB:
        text = pattern.sub(shown, text)
    text = _PREFIXES.sub(HIDE, text)
    return _LONG.sub(lambda m: HIDE if _long_secret(m.group(0)) else m.group(0), text)


def looks_secret(text: str) -> bool:
    """가린 결과의 독립 검사 (scrub 과 다른 규칙): 알려진 비밀값 접두사, 비밀값 이름 바로 뒤의 가리지 않은 값,
    개인 키 머리, 숫자·글자가 섞인 20자 이상 덩어리가 남았으면 True."""
    if "PRIVATE KEY" in text or _PREFIXES.search(text):
        return True
    for m in re.finditer(r"(?i)(?:passw\w*|secret\w*|token|api[_-]?key|cookie|bearer)[\"']?\s*[=:\s]\s*[\"']?(\S+)", text):
        value = m.group(1).strip("\"',;)")
        if value and not value.startswith(("[", "$", "-", "<")) and len(value) >= 6:
            return True
    return any(re.search(r"\d", w) and re.search(r"[A-Za-z]", w) for w in re.findall(r"[A-Za-z0-9_+=-]{20,}", text))


def visible(text: str) -> str:
    """숨은 문자(제어·폭 없는·빈칸 변형 등)를 \\u{…} 꼴로 드러냄: 대상·폴더 줄에 보이는 것과 실제가 달라지지 않게."""
    from stoner import userrun
    out, rest = [], text
    while (bad := userrun.hidden_char(rest)) is not None:
        i, c = bad
        out += [rest[:i], f"\\u{{{ord(c):04x}}}"]
        rest = rest[i + 1:]
    return "".join(out) + rest


def warning() -> str:
    """forward_text 머리에 넣는 확산 경고 (dispatcher 턴 끝 글은 텔레그램으로 그대로 감)."""
    return t("⛔ 아래 전문·대상·폴더를 채널 글·--ask 본문·턴 요약에 옮기지 말 것 — 사용자에게는 종류와 위험만 한 줄로")


def enabled(conn) -> bool:
    return store.get_setting(conn, SETTING, "on").strip().lower() not in ("off", "0", "false", "no")


# ---------- 구조화 요약 ----------
_GIT_OPTS_WITH_ARG = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
_GH_OPTS_WITH_ARG = {"-R", "--repo"}
_FORCE = re.compile(r"^(?:--force(?:-with-lease(?:=\S*)?|-if-includes)?|--hard|--no-verify|-[a-zA-Z]*f[a-zA-Z]*)$")
_DESTRUCTIVE = {"--mirror": "--mirror", "--delete": "--delete", "-d": "--delete", "--prune": "--prune"}
# 셸·xargs·eval 로 넘기거나, 변수·치환·별칭이 있으면 무엇이 실행될지 글자로 알 수 없음
_SHELL = r"(?:(?:ba|z|da|k|c|tc|mk)?sh|fish|pwsh|powershell|busybox)"
_OPAQUE = re.compile(
    # 셸 실행 (전체 경로·env 경유 포함): sh -c · /bin/bash x.sh · bash <<< … · … | sh
    r"(?:^|[\s;&|(/])" + _SHELL + r"(?=\s|$)|"
    # 파일을 읽어 실행: source x.sh · . x.sh
    r"(?:^|[;&|(\n])\s*(?:source|\.)\s+\S|"
    # 다른 언어로 실행: python3 -c · perl -e · node -e …
    r"\b(?:python[\d.]*|perl|ruby|node|deno|bun|php|osascript|lua)\s+(?:-\S+\s+)*-\w*[ceE]\b|"
    # 별칭·함수 정의, 남이 대신 실행: alias · f() { … } · xargs · eval · find -exec
    # 빌드 도구가 대신 실행: make deploy · npm run x …
    r"(?:^|[\s;&|(])(?:make|gmake|just|rake|task|invoke|(?:npm|pnpm|yarn|bun)\s+run)\s+\w|"
    r"\balias\s+\S|\bfunction\s+\w|\w\s*\(\s*\)\s*\{|\b(?:xargs|eval|parallel)\b|-exec(?:dir)?\b|"
    r"\$|`|git\s+(?:-\S+\s+\S+\s+)*-c\s+alias\.", re.M)
# 명령 앞에 붙어 뒤 명령을 그대로 실행하는 것 (timeout 60 git push -f → git push -f 로 봄)
_WRAPPERS = {"timeout", "gtimeout", "nohup", "nice", "ionice", "time", "command", "exec", "stdbuf", "caffeinate", "env",
             "sudo", "doas", "watch", "chronic", "unbuffer", "torsocks"}
# 알려진 git 명령 (그 밖은 별칭일 수 있어 '모름')
_GIT_SUBS = set("""add am annotate apply archive bisect blame branch bundle cat-file checkout cherry cherry-pick clean clone
commit config count-objects describe diff diff-files diff-index diff-tree difftool fetch filter-branch format-patch fsck gc
grep help init log ls-files ls-remote ls-tree merge merge-base mergetool mv notes pull push range-diff rebase reflog remote
repack replace reset restore rev-list rev-parse revert rm shortlog show show-branch show-ref sparse-checkout stash status
submodule switch symbolic-ref tag update-index update-ref var verify-commit verify-tag version whatchanged worktree
write-tree hash-object for-each-ref maintenance lfs credential prune""".split())
_RAW_FORCE = re.compile(r"--force|--mirror|--delete|--prune|--hard|--no-verify|(?:^|\s)-[a-zA-Z]*[fd]\b|\s\+\S|\s:\S")


def _gh_api(args: list[str]) -> tuple[str, str | None]:
    method, path, i = "GET", None, 0
    while i < len(args):
        a = args[i]
        if a in ("-X", "--method") and i + 1 < len(args):
            method, i = args[i + 1].upper(), i + 2
            continue
        if a.startswith("--method="):
            method = a.split("=", 1)[1].upper()
        elif a.startswith("-X") and len(a) > 2:
            method = a[2:].upper()
        elif a in ("-f", "-F", "--field", "--raw-field", "-H", "--header", "--jq", "-q", "--input") and i + 1 < len(args):
            i += 2
            continue
        elif not a.startswith("-") and path is None:
            path = a
        i += 1
    return method, path


def facts(command: str | None) -> dict:
    """명령 글자로 본 대상: targets(사람이 읽을 조각), force(True·False·None=모름), why(force 근거·모름 이유), cwd."""
    from stoner import runsummary
    if not command:
        return {"targets": [], "force": None, "why": "", "cwd": None, "unknown": True}
    targets: list[str] = []
    reasons: list[str] = []
    unknown: list[str] = []  # 규칙이 모르는 꼴 (git 별칭 등)
    cwd = None
    for words in runsummary._segments(runsummary._executed(_CONT.sub("", command))):
        words = [w for w in words if w != "sudo"]
        if words and words[0].rsplit("/", 1)[-1] in _WRAPPERS:
            inner = next((i for i, w in enumerate(words[1:6], 1) if w.rsplit("/", 1)[-1] in ("git", "gh")), None)
            words = words[inner:] if inner else words
        if not words:
            continue
        base = words[0].rsplit("/", 1)[-1]
        if base == "cd" and len(words) > 1:
            cwd = words[1]
        elif base == "git":
            rest = words[1:]
            while rest and rest[0].startswith("-"):
                if rest[0] in _GIT_OPTS_WITH_ARG and len(rest) > 1:
                    if rest[0] == "-C":
                        cwd = rest[1]
                    rest = rest[2:]
                else:
                    rest = rest[1:]
            if not rest:
                continue
            sub, args = rest[0], rest[1:]
            if sub not in _GIT_SUBS:
                unknown.append(t("git {sub}", sub=sub))
                continue
            flags = [a for a in args if a.startswith("-")]
            pos = [a for a in args if not a.startswith("-")]
            reasons += [f for f in flags if _FORCE.match(f)]
            if sub == "push":
                reasons += [_DESTRUCTIVE[f] for f in flags if f in _DESTRUCTIVE]
                reasons += [p for p in pos[1:] if p.startswith(("+", ":"))]
                bits = [t("git {sub}", sub=sub)]
                if pos:
                    bits.append(t("원격 {remote}", remote=pos[0]))
                if len(pos) > 1:
                    bits.append(t("브랜치 {refs}", refs=" ".join(pos[1:])))
                targets.append(" · ".join(bits))
            elif sub in ("merge", "rebase", "reset", "branch", "clean", "checkout", "restore", "stash"):
                targets.append(" ".join([t("git {sub}", sub=sub), *pos[:3]]).strip())
        elif base == "gh":
            rest, repo = words[1:], None
            while rest and rest[0].startswith("-"):
                if rest[0] in _GH_OPTS_WITH_ARG and len(rest) > 1:
                    repo, rest = rest[1], rest[2:]
                else:
                    rest = rest[1:]
            if not rest:
                continue
            group, args = rest[0], rest[1:]
            if group == "api":
                method, path = _gh_api(args)
                targets.append(t("gh api {method} {path}", method=method, path=path or t("(모름)")))
                if method == "DELETE":
                    reasons.append("DELETE")
                elif any(re.fullmatch(r"(?i)force=(?:true|1)", a) for a in args):
                    reasons.append("gh api force")
                elif method != "GET" and "/git/refs" in (path or ""):  # ref 를 고치는 API: 덮어쓰기인지 글자로 모름
                    unknown.append(f"gh api {method} refs")
                continue
            if not args:
                continue
            action, args = args[0], args[1:]
            i, pos = 0, []
            while i < len(args):
                a = args[i]
                if a in _GH_OPTS_WITH_ARG and i + 1 < len(args):
                    repo, i = args[i + 1], i + 2
                    continue
                if a.startswith("--repo="):
                    repo = a.split("=", 1)[1]
                elif not a.startswith("-"):
                    pos.append(a)
                i += 1
            bits = [t("gh {group} {action}", group=group, action=action)]
            if pos and group in ("pr", "repo", "release"):
                bits.append(t("PR {pr}", pr=pos[0]) if group == "pr" else pos[0])
            if repo:
                bits.append(t("저장소 {repo}", repo=repo))
            if "--admin" in args:  # 보호 규칙을 건너뛰는 merge
                reasons.append("--admin")
            if action == "delete":
                reasons.append("delete")
            targets.append(" · ".join(bits))
    opaque = _OPAQUE.search(command)
    raw = _RAW_FORCE.search(command)
    if reasons:
        force, why = True, ", ".join(dict.fromkeys(reasons))
    elif opaque or unknown:
        force, why = None, opaque.group(0).strip(" \t\n;&|(/") if opaque else ", ".join(unknown)
    elif raw and re.search(r"\b(?:git|gh)\b", command):  # 글자에는 있는데 규칙이 못 찾음 (괄호·주석·처음 보는 꼴) → 아니오라고 하지 않음
        force, why = None, raw.group(0).strip()
    else:
        force, why = False, ""
    return {"targets": targets, "force": force, "why": why, "cwd": cwd, "unknown": False}


_DETECT = [
    ("변수 할당값", re.compile(r"(?<![\w.:/-])[A-Za-z_]\w*=[^\s;&|)]")),
    ("비밀값 이름 다음 낱말", re.compile(r"(?i)" + _SECRET_WORD + r"[\w.-]*[\"']?(?:\s+|\s*[=:]\s*)[\"']?[^\s\"'-]")),
    ("인증 헤더", re.compile(r"(?i)\b(?:authorization|cookie|x-[\w-]*(?:key|token|secret|auth)[\w-]*)\s*:")),
    ("알려진 토큰 모양", _PREFIXES),
    ("주소 속 계정", re.compile(r"://[^\s/@]+:[^\s/@]+@")),
    ("개인 키", re.compile(r"PRIVATE KEY")),
    ("base64", re.compile(r"[A-Za-z0-9+/]{8,}={1,2}(?![\w=])")),
    ("--password-stdin", re.compile(r"--password-stdin")),
    ("비밀번호를 인자로 받는 명령", re.compile(r"\b(?:htpasswd\s+(?:-\w+\s+)*-\w*b|sshpass|mysql\s[^\n]*-p\S)|" + _PW_SINK)),
    ("비밀값 파일", re.compile(r"(?i)(?:^|[/\s])\.(?:npmrc|netrc|pgpass|my\.cnf|pypirc|env(?:\.\w+)?|git-credentials)\b|"
                          r"\bid_(?:rsa|ed25519|ecdsa)\b|credentials\.json")),
]


def suspects(text: str, kinds: list[str], tool: str | None) -> list[str]:
    """비밀값이 들었을 수 있는 이유 (넓게 탐지: 가림과 달리 놓치지 않는 쪽). 없으면 빈 목록."""
    from stoner import runask
    text = _CONT.sub("", text)
    why = [t("위험 분류 비밀값")] if SECRET in kinds else []
    if tool and tool != "Bash" and re.search(r"(?i)\"[\w.-]*" + _SECRET_WORD + r"[\w.-]*\"\s*:", text):
        why.append(t("도구 입력의 키 이름"))
    why += [t(name) for name, pattern in _DETECT if pattern.search(text)]
    if _pw_opts(text) != text:
        why.append(t("비밀번호를 인자로 받는 명령"))
    if any(re.search(r"\d", w) and re.search(r"[A-Za-z]", w) for w in re.findall(r"(?<![\w-])[A-Za-z0-9]{8,}(?![\w-])", text)):
        why.append(t("숫자·글자가 섞인 낱말"))
    if any(len(w) >= 16 and _long_secret(w) for w in re.split(r"[\s/:@'\"=,;&|()<>]+", text)):
        why.append(t("긴 토큰"))
    if runask.has_secret(text):
        why.append(t("알려진 비밀값 모양"))
    return list(dict.fromkeys(why))


def lines(row: dict, kinds: list[str], cwd: str | None) -> list[str]:
    """dispatcher 알림에 붙일 줄. kinds: 위험 분류 이름(번역 전). 값은 가린 뒤에만(best-effort), 의심되면 표시."""
    from stoner import remote, userrun
    shown_kinds = ", ".join(remote.t(k) for k in kinds) or t("(모름)")
    command = row.get("command") or None
    tool = row.get("tool_name")
    is_bash = tool == "Bash" or (tool is None and command is not None)
    info = facts(command) if is_bash else {"targets": [], "force": None, "why": "", "cwd": None, "unknown": True}
    raw = command if is_bash else (row.get("full_summary") or row.get("summary") or "")
    raw = raw or row.get("summary") or ""
    head = ["", t("🔎 dispatcher 전용 — 판단·추천용 (승인은 사용자만)"), t("종류: {kinds}", kinds=shown_kinds)]
    out = []
    if info["targets"]:
        out.append(t("대상: {targets}", targets=" / ".join(visible(scrub(x)) for x in info["targets"])))
    if info["force"] is True:
        force = t("예 ({why})", why=visible(scrub(info["why"])))
    elif info["force"] is False:
        force = t("아니오")
    elif info["unknown"]:
        force = t("확인 불가 (명령 전체를 기록하지 못함)") if is_bash else t("모름")
    else:
        force = t("모름 (규칙이 분석 못 하는 꼴: {why})", why=visible(scrub(info["why"])))
    out.append(t("force: {force}", force=force))
    if where := info["cwd"] or cwd:
        out.append(t("작업 폴더: {cwd}", cwd=visible(scrub(where))))
    body = None
    if is_bash and command is None:
        out.append(t("전문 없음 — 명령이 길어 기록하지 못함"))
    elif userrun.hidden_char(raw, allow="\n\t") is not None:
        out.append(t("전문 없음 — 숨은 문자가 있음"))
    else:
        body = scrub(raw).strip()
    why = suspects(raw, kinds, tool)
    if body is not None and looks_secret(body):
        why.append(t("가린 뒤에도 비밀값 모양이 남음"))
    if why:
        out += [t("⚠ 비밀값 포함 의심 (이유: {why})", why=", ".join(why)),
                t("dispatcher: 사용자에게 노출 사실과 대응(키 교체·env 파일로 옮기기)을 알릴 것, 값은 옮기지 말 것")]
    if body is not None:
        cut = len(body) - TEXT_MAX if len(body) > TEXT_MAX else 0
        out += [t("전문 (비밀값 가림, best-effort):"), "```", body[:TEXT_MAX] if cut else body, "```"]
        if cut:
            out.append(t("… (뒤 {n}자 생략)", n=cut))
    return head + out
