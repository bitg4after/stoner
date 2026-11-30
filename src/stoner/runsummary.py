"""승인 글에 붙이는 요약: 무엇을 실행하는지 · 위험도 · 영향 (stoner 가 규칙으로 만듦).

요청한 에이전트가 쓴 설명은 믿을 수 없으므로 (승인을 받으려는 쪽이 쓴 글) 요약은 명령 글자만 보고 만듦:
- 무엇: shellscan 으로 실제 실행되는 부분(메시지 본문·따옴표 글·파일로 쓰는 heredoc 제외)의 명령 이름
- 영향: remote.DANGER 분류 전부 + 네트워크·파일 쓰기·다른 셸/언어 실행
- 위험도: 영향 중 가장 높은 것 (없으면 낮음)
규칙이라 빠진 것이 있을 수 있음 (특히 다른 언어로 쓴 스크립트 안의 동작) → 글에 그렇게 적고 원문은 늘 함께 보여 줌.
LLM 요약은 쓰지 않음: 요약기가 에이전트가 쓴 명령·주석을 읽으므로 글 속 지시로 '안전함' 요약을 만들 수 있음.
확실한 읽기 전용(READ_ONLY)만 낮음, 모르는 명령은 최소 중간, 삭제·셸/언어 실행·이름을 알 수 없는 명령은 높음."""
import re
import shlex
from dataclasses import dataclass, field

from stoner import i18n

_EN = {
    "📋 stoner 요약 (명령 글자로 규칙 판정 · 빠진 것이 있을 수 있음 → 원문 확인)":
        "📋 stoner summary (rule-based, from the command text only · may miss things → check the original)",
    "무엇: {names}": "what: {names}",
    "위험도: {level}": "risk: {level}",
    "영향:": "impact:",
    "- 규칙에 걸린 것 없음 — 규칙은 일부만 봄 (원문 확인)": "- nothing matched the rules — rules see only part of it (check the original)",
    "- 규칙이 모르는 명령: {names} — 영향을 판정 못 함": "- commands the rules do not know: {names} — impact not judged",
    "명령 이름을 글자로 알 수 없음 (변수·인코딩·치환)": "the command name cannot be read from the text (variable, encoding, substitution)",
    "- {what} — {undo}": "- {what} — {undo}",
    "- 셸이 아닌 스크립트({exe}): 안의 동작은 이 요약이 셸 낱말로만 봄": "- not a shell script ({exe}): this summary only sees shell words inside it",
    "(알 수 없음)": "(unknown)",
    "낮음": "low", "중간": "medium", "높음": "high",
    "네트워크": "network", "파일 쓰기": "file write", "다른 셸·언어 실행": "runs another shell or language",
    "파일·데이터를 지움": "deletes files or data", "되돌리기 어려움": "hard to undo",
    "원격 저장소·브랜치 이력을 바꿈": "changes a remote repository or branch history",
    "되돌리려면 revert·force push 필요": "undo needs a revert or force push",
    "안전장치를 건너뜀 (--force·--hard·--no-verify)": "skips safety checks (--force · --hard · --no-verify)",
    "덮어쓴 것은 되돌리기 어려움": "overwritten work is hard to recover",
    "권한·시스템 설정을 바꿈": "changes permissions or system settings", "원래 값으로 직접 돌려야 함": "must be reverted by hand",
    "비밀값·인증 정보를 다룸": "touches secrets or credentials", "새어 나가면 키를 바꿔야 함": "if leaked, keys must be rotated",
    "인터넷에서 받은 코드를 바로 실행": "runs code fetched from the internet", "무엇이 실행될지 알 수 없음": "what runs cannot be known",
    "프로세스를 끄거나 시스템을 재시작": "kills processes or restarts the system", "다시 띄워야 함": "must be started again",
    "네트워크로 보내거나 받음": "sends or fetches over the network", "보낸 것은 되돌릴 수 없음": "what was sent cannot be recalled",
    "파일을 만들거나 바꿈": "creates or changes files", "git 이 추적하는 파일이면 되돌릴 수 있음": "undoable if git tracks the file",
    "다른 셸·언어로 코드를 실행": "runs code in another shell or language",
    "그 안의 동작은 이 요약이 다 못 봄": "this summary cannot see everything it does",
}
t = i18n.translator(_EN)

LOW, MID, HIGH = "낮음", "중간", "높음"
_ICON = {LOW: "🟢", MID: "🟡", HIGH: "🔴"}
_RANK = {LOW: 0, MID: 1, HIGH: 2}
_B = r"(?:^|[\s;&|(`])"
# remote.DANGER 밖의 영향 (DANGER 는 위험 '분류', 여기는 무엇을 바꾸는지 알리는 용도)
EXTRA = [
    ("네트워크", re.compile(_B + r"(curl|wget|ssh|scp|rsync|sftp|ftp|nc|ncat|telnet|http)\b|\bgit\s+(push|fetch|pull|clone)\b"
                          r"|\bgh\s+\w|\b(npm|pnpm|yarn|pip|uv)\s+(publish|install|add)\b", re.I)),
    ("파일 쓰기", re.compile(r"(?<![<>&\d])>{1,2}\|?\s*(?!&)[^\s&|]|" + _B + r"(tee|mv|cp|install|ln|touch|mkdir|truncate|patch)\b"
                           r"|\bsed\s+(-\w+\s+)*-i|\bgit\s+(commit|add|checkout|switch|stash|apply|am)\b", re.I)),
    ("다른 셸·언어 실행", re.compile(_B + r"((ba|z|da|k)?sh|python[\d.]*|node|ruby|perl|php|osascript)\s+-\w*[ce]\b"
                                 r"|\beval\b|\|\s*(ba|z)?sh\b|\bxargs\b|\bsource\s|" + _B + r"\.\s+\S", re.I)),
]
IMPACT = {
    "삭제": ("파일·데이터를 지움", "되돌리기 어려움", HIGH),
    "push·merge": ("원격 저장소·브랜치 이력을 바꿈", "되돌리려면 revert·force push 필요", MID),
    "강제": ("안전장치를 건너뜀 (--force·--hard·--no-verify)", "덮어쓴 것은 되돌리기 어려움", HIGH),
    "권한·시스템": ("권한·시스템 설정을 바꿈", "원래 값으로 직접 돌려야 함", HIGH),
    "비밀값": ("비밀값·인증 정보를 다룸", "새어 나가면 키를 바꿔야 함", MID),
    "원격 실행": ("인터넷에서 받은 코드를 바로 실행", "무엇이 실행될지 알 수 없음", HIGH),
    "종료": ("프로세스를 끄거나 시스템을 재시작", "다시 띄워야 함", MID),
    "네트워크": ("네트워크로 보내거나 받음", "보낸 것은 되돌릴 수 없음", MID),
    "파일 쓰기": ("파일을 만들거나 바꿈", "git 이 추적하는 파일이면 되돌릴 수 있음", MID),
    "다른 셸·언어 실행": ("다른 셸·언어로 코드를 실행", "그 안의 동작은 이 요약이 다 못 봄", HIGH),
    "알 수 없음": ("명령 이름을 글자로 알 수 없음 (변수·인코딩·치환)", "무엇이 실행될지 알 수 없음", HIGH),
}
_SKIP = {"sudo", "doas", "env", "nohup", "time", "command", "builtin", "exec", "nice", "then", "do", "else", "if", "while",
         "until", "!", "{", "}", "(", ")", "fi", "done", "elif"}
_SUB = {"git", "gh", "docker", "kubectl", "npm", "pnpm", "yarn", "uv", "pip", "brew", "cargo", "go", "stoner", "launchctl",
        "systemctl", "terraform", "aws", "gcloud"}
_ASSIGN = re.compile(r"^[A-Za-z_]\w*=")
_SPLIT = re.compile(r"\|\||&&|[;&|\n()`]|\$\(")
_PLAIN = re.compile(r"[\w.+-]{1,40}")
MAX_NAMES = 8
# 확실히 읽기만 하는 명령 (이 밖의 명령은 규칙이 영향을 모름 → 최소 중간). find·sed 의 쓰기·실행은 DANGER·EXTRA 가 따로 잡음
READ_ONLY = {"ls", "cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "rg", "ag", "pwd", "echo", "printf", "which",
             "type", "file", "stat", "du", "df", "sort", "uniq", "cut", "tr", "diff", "cmp", "jq", "yq", "date", "whoami", "id",
             "uname", "hostname", "basename", "dirname", "realpath", "readlink", "test", "[", "true", "false", "sleep",
             "tree", "less", "more", "column", "nl", "shasum", "sha256sum", "md5", "md5sum", "ps", "pgrep", "lsof", "find",
             "sed", "git status", "git log", "git diff", "git show", "git branch", "git rev-parse", "git remote",
             "git ls-files", "git blame", "git grep", "git describe", "git fetch", "stoner status", "stoner inbox",
             "stoner log", "stoner search"}
# 명령 자리의 이 이름은 다른 셸·언어로 코드를 실행 (인자·표준 입력·heredoc 으로 받은 코드)
INTERP = re.compile(r"(?:ba|z|da|k|c|tc|a|mk|y)?sh|fish|pwsh|python[\d.]*|pypy[\d.]*|node(?:js)?|deno|bun|bunx|ruby|"
                    r"perl[\d.]*|php|lua|luajit|tclsh|osascript|Rscript|swift|julia|elixir|ts-node|tsx|npx|uvx|pipx|"
                    r"xargs|make|just|pytest|source|\.")
# 명령 이름을 글자로 알 수 없음: 명령 자리에 변수·ANSI-C 따옴표·명령 치환
_OPAQUE = re.compile(r"(?:^|[;&|\n(`{]|&&|\|\||\b(?:then|do|else)\s)\s*(?:(?:sudo|doas|env|nohup|time|exec|command|builtin|nice)\s+"
                     r"|[A-Za-z_]\w*=\S*\s+)*[\"']?(?:\$|`)")
_PATH = re.compile(r"(^|[\s;&|(`])(?:~|\.{1,2})?/(?:[^\s/;&|()`'\"]+/)*([^\s/;&|()`'\"]+)")
# remote.DANGER 밖의 삭제·설정 변경·받은 코드 실행
MORE = [
    ("삭제", re.compile(r"(^|[\s;&|(`])(trash|srm)\s|\bdocker\s+(system\s+prune|rm|rmi|volume\s+(rm|prune)|image\s+prune)\b"
                      r"|\bkubectl\s+delete\b|\b(update|insert\s+into|alter\s+table)\b.*\b(set|values|add|drop)\b"
                      r"|\bfind\b.*\s-(exec|execdir|ok|delete)\b", re.I)),
    ("권한·시스템", re.compile(r"\bstoner\s+(config\s+(set|approve|unset)|run\s+request|remote\s+answer|install|uninstall)\b"
                             r"|\bgit\s+config\b|\bnpm\s+config\s+set\b", re.I)),
    ("원격 실행", re.compile(r"\b(npx|uvx|bunx|pipx\s+run)\b|\b(pnpm|yarn)\s+dlx\b|\buv\s+tool\s+run\b", re.I)),
]


@dataclass
class Summary:
    names: list[str] = field(default_factory=list)
    kinds: list[str] = field(default_factory=list)
    level: str = LOW
    not_shell: str | None = None    # 셸이 아닌 스크립트의 실행기 (userrun)
    unknown: list[str] = field(default_factory=list)  # 읽기 전용 목록 밖이라 규칙이 영향을 모르는 명령


def _executed(command: str) -> str:
    """실제로 실행되는 글자 (shellscan strict + 셸·인터프리터가 실행하는 글은 따옴표를 벗겨서)."""
    from stoner import shellscan
    ran = shellscan.executed(command, strict=True)
    return "\n".join([ran.text, *(re.sub(r"['\"]", " ", x) for x in ran.exec_texts)])


def _segments(text: str) -> list[list[str]]:
    """명령마다 낱말 (따옴표를 벗김, 앞의 sudo·env·변수 대입은 뺌, sudo 는 이름으로 남김)."""
    out = []
    for seg in _SPLIT.split(text):
        try:
            words = shlex.split(seg, comments=True)
        except ValueError:
            words = seg.split()
        words = [w for w in words if w]
        i, lead = 0, []
        while i < len(words) and (words[i] in _SKIP or _ASSIGN.match(words[i]) or words[i].startswith("-")):
            if words[i] == "sudo":
                lead.append("sudo")
            i += 1
        if i < len(words):
            out.append(lead + words[i:])
        elif lead:
            out.append(lead)
    return out


def _name(words: list[str]) -> tuple[str | None, bool]:
    """(보이는 이름, 글자로 알 수 있는 이름인지). 경로는 끝 이름으로 (/bin/rm → rm)."""
    words = [w for w in words if w != "sudo"]
    if not words:
        return None, True
    first = words[0]
    base = first.rsplit("/", 1)[-1] if "/" in first and not first.endswith("/") else first
    if not _PLAIN.fullmatch(base):
        return first[:40], False
    if base in _SUB:
        sub = next((w for w in words[1:] if not w.startswith("-")), None)
        if sub and re.fullmatch(r"[\w.-]{1,30}", sub):
            return f"{base} {sub}", True
    return base, True


def names(text: str) -> list[str]:
    out: list[str] = []
    for words in _segments(text):
        if "sudo" in words[:1] and "sudo" not in out:
            out.append("sudo")
        name, _ = _name(words)
        if name and name not in out:
            out.append(name)
    return out[:MAX_NAMES]


def analyze(command: str, not_shell: str | None = None) -> Summary:
    """명령(또는 셸 스크립트) 글자로 요약. not_shell: 셸이 아닌 스크립트의 실행기 이름 → 최소 '중간'.
    확실한 읽기 전용(READ_ONLY)만 낮음, 모르는 명령은 최소 중간, 삭제·셸/언어 실행·이름을 알 수 없는 명령은 높음."""
    from stoner import remote
    try:
        acts = _executed(command)
    except Exception:  # 문법을 못 읽으면 글자 전체로 (보수적)
        acts = command
    acts = _PATH.sub(r"\1\2", re.sub(r"(^|[\s;&|(`])\\(?=\w)", r"\1", acts))  # /bin/rm·\rm → rm
    segs = _segments(acts)
    flat = "\n".join(" ".join(w.rsplit("/", 1)[-1] if i == 0 else w for i, w in enumerate(ws)) for ws in segs)  # 따옴표 벗긴 것
    seen = acts + "\n" + flat
    kinds = [name for name, pattern in remote.DANGER if pattern.search(command if name == remote.SECRET else seen)]
    kinds += [name for name, pattern in EXTRA + MORE if pattern.search(seen) and name not in kinds]
    found, unknown, opaque = [], [], bool(_OPAQUE.search(command))
    for ws in segs:
        name, plain = _name(ws)
        if name is None:
            continue
        opaque = opaque or not plain
        if plain and (INTERP.fullmatch(name.split()[0]) or name in ("uv run", "npm run", "npm exec", "npm test")):
            if "다른 셸·언어 실행" not in kinds:
                kinds.append("다른 셸·언어 실행")
        elif plain and name not in READ_ONLY and name.split()[0] not in READ_ONLY and name not in found:
            unknown.append(name)
        found.append(name)
    if opaque:
        kinds.append("알 수 없음")
    level = max((IMPACT[k][2] for k in kinds), key=_RANK.get, default=LOW)
    if (not_shell or unknown) and _RANK[level] < _RANK[MID]:
        level = MID
    return Summary(names=[] if not_shell else names(acts), kinds=kinds, level=level, not_shell=not_shell,
                   unknown=[] if not_shell else unknown[:MAX_NAMES])


def lines(s: Summary) -> list[str]:
    out = [t("📋 stoner 요약 (명령 글자로 규칙 판정 · 빠진 것이 있을 수 있음 → 원문 확인)")]
    if not s.not_shell:
        out.append(t("무엇: {names}", names=", ".join(s.names) or t("(알 수 없음)")))
    out.append(t("위험도: {level}", level=f"{_ICON[s.level]} {t(s.level)}"))
    out.append(t("영향:"))
    if s.not_shell:
        out.append(t("- 셸이 아닌 스크립트({exe}): 안의 동작은 이 요약이 셸 낱말로만 봄", exe=s.not_shell))
    out += [t("- {what} — {undo}", what=t(IMPACT[k][0]), undo=t(IMPACT[k][1])) for k in s.kinds]
    if s.unknown:
        out.append(t("- 규칙이 모르는 명령: {names} — 영향을 판정 못 함", names=", ".join(s.unknown)))
    if not s.kinds and not s.not_shell and not s.unknown:
        out.append(t("- 규칙에 걸린 것 없음 — 규칙은 일부만 봄 (원문 확인)"))
    return out


def high(s: Summary) -> bool:
    return s.level == HIGH
