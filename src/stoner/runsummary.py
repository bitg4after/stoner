"""승인 글에 붙이는 요약: 무엇을 실행하는지 · 위험도 · 영향 (stoner 가 규칙으로 만듦).

요청한 에이전트가 쓴 설명은 믿을 수 없으므로 (승인을 받으려는 쪽이 쓴 글) 요약은 명령 글자만 보고 만듦:
- 무엇: shellscan 으로 실제 실행되는 부분(메시지 본문·따옴표 글·파일로 쓰는 heredoc 제외)의 명령 이름
- 영향: remote.DANGER 분류 전부 + 네트워크·파일 쓰기·다른 셸/언어 실행
- 위험도: 영향 중 가장 높은 것 (없으면 낮음)
규칙이라 빠진 것이 있을 수 있음 (특히 다른 언어로 쓴 스크립트 안의 동작) → 글에 그렇게 적고 원문은 늘 함께 보여 줌.
LLM 요약은 쓰지 않음: 요약기가 에이전트가 쓴 명령·주석을 읽으므로 글 속 지시로 '안전함' 요약을 만들 수 있음."""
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
    "- 규칙에 걸린 것 없음 (조회·읽기로 보임)": "- nothing matched the rules (looks like a read or a query)",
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
}
_SKIP = {"sudo", "doas", "env", "nohup", "time", "command", "builtin", "exec", "nice", "then", "do", "else", "if", "while",
         "until", "!", "{", "}", "(", ")", "fi", "done"}
_SUB = {"git", "gh", "docker", "kubectl", "npm", "pnpm", "yarn", "uv", "pip", "brew", "cargo", "go", "stoner", "launchctl",
        "systemctl", "terraform", "aws", "gcloud"}
_ASSIGN = re.compile(r"^[A-Za-z_]\w*=")
_SPLIT = re.compile(r"\|\||&&|[;&|\n()`]|\$\(")
MAX_NAMES = 8


@dataclass
class Summary:
    names: list[str] = field(default_factory=list)
    kinds: list[str] = field(default_factory=list)
    level: str = LOW
    not_shell: str | None = None    # 셸이 아닌 스크립트의 실행기 (userrun)


def _executed(command: str) -> str:
    """실제로 실행되는 글자 (shellscan strict + 셸·인터프리터가 실행하는 글은 따옴표를 벗겨서)."""
    from stoner import shellscan
    ran = shellscan.executed(command, strict=True)
    return "\n".join([ran.text, *(re.sub(r"['\"]", " ", x) for x in ran.exec_texts)])


def names(text: str) -> list[str]:
    out: list[str] = []
    for seg in _SPLIT.split(text):
        try:
            words = shlex.split(seg, comments=True)
        except ValueError:
            words = seg.split()
        words = [w for w in words if w]
        i = 0
        while i < len(words) and (words[i] in _SKIP or _ASSIGN.match(words[i]) or words[i].startswith("-")):
            if words[i] == "sudo" and "sudo" not in out:
                out.append("sudo")
            i += 1
        if i >= len(words):
            continue
        name = words[i].rsplit("/", 1)[-1]
        if not re.fullmatch(r"[\w.+-]{1,40}", name):
            continue
        if name in _SUB:
            sub = next((w for w in words[i + 1:] if not w.startswith("-")), None)
            if sub and re.fullmatch(r"[\w.-]{1,30}", sub):
                name = f"{name} {sub}"
        if name not in out:
            out.append(name)
    return out[:MAX_NAMES]


def analyze(command: str, not_shell: str | None = None) -> Summary:
    """명령(또는 셸 스크립트) 글자로 요약. not_shell: 셸이 아닌 스크립트의 실행기 이름 → 최소 '중간'."""
    from stoner import remote
    try:
        acts = _executed(command)
    except Exception:  # 문법을 못 읽으면 글자 전체로 (보수적)
        acts = command
    kinds = [name for name, pattern in remote.DANGER if pattern.search(command if name == remote.SECRET else acts)]
    kinds += [name for name, pattern in EXTRA if pattern.search(acts)]
    level = max((IMPACT[k][2] for k in kinds), key=_RANK.get, default=LOW)
    if not_shell and _RANK[level] < _RANK[MID]:
        level = MID
    return Summary(names=[] if not_shell else names(acts), kinds=kinds, level=level, not_shell=not_shell)


def lines(s: Summary) -> list[str]:
    out = [t("📋 stoner 요약 (명령 글자로 규칙 판정 · 빠진 것이 있을 수 있음 → 원문 확인)")]
    if not s.not_shell:
        out.append(t("무엇: {names}", names=", ".join(s.names) or t("(알 수 없음)")))
    out.append(t("위험도: {level}", level=f"{_ICON[s.level]} {t(s.level)}"))
    out.append(t("영향:"))
    if s.not_shell:
        out.append(t("- 셸이 아닌 스크립트({exe}): 안의 동작은 이 요약이 셸 낱말로만 봄", exe=s.not_shell))
    out += [t("- {what} — {undo}", what=t(IMPACT[k][0]), undo=t(IMPACT[k][1])) for k in s.kinds]
    if not s.kinds and not s.not_shell:
        out.append(t("- 규칙에 걸린 것 없음 (조회·읽기로 보임)"))
    return out


def high(s: Summary) -> bool:
    return s.level == HIGH
