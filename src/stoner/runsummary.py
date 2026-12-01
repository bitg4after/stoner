"""승인 글에 붙이는 요약: 무엇을 실행하는지 · 위험도 · 영향 (stoner 가 규칙으로 만듦).

요청한 에이전트가 쓴 설명은 믿을 수 없으므로 (승인을 받으려는 쪽이 쓴 글) 요약은 명령 글자만 보고 만듦:
- 무엇: shellscan 으로 실제 실행되는 부분(메시지 본문·따옴표 글·파일로 쓰는 heredoc 제외)의 명령 이름
- 영향: remote.DANGER 분류 전부 + 네트워크·파일 쓰기·다른 셸/언어 실행
- 위험도: 영향 중 가장 높은 것 (없으면 낮음)
규칙이라 빠진 것이 있을 수 있음 (특히 다른 언어로 쓴 스크립트 안의 동작) → 글에 그렇게 적고 원문은 늘 함께 보여 줌.
LLM 요약은 쓰지 않음: 요약기가 에이전트가 쓴 명령·주석을 읽으므로 글 속 지시로 '안전함' 요약을 만들 수 있음.
위험도는 정말 위험한 것만 높음 (늘 '높음'이면 아무도 안 읽음):
- 낮음: 읽기 전용 · cmux 화면 읽기·키 누르기 · stoner 조회
- 중간: 보통 쓰기 · 네트워크 · 뒤에서 도는 작업(nohup·&) · 안이 보이는 sh -c '…' · 테스트 실행 · stoner update·send·close 등 ·
  규칙이 모르는 프로그램 (이것만으로는 높음이 아님)
- 높음: 임시 폴더 밖 삭제 · force push·reset --hard·이력 덮어쓰기 · PR merge·저장소 관리 · sudo·launchd ·
  stoner·ssh·에이전트 설정 파일 쓰기 · 비밀값 · 받은 코드 실행(curl | sh) · 안을 못 보는 셸·다른 언어 실행 ·
  이름을 글자로 알 수 없는 명령 · 운영 서버 ssh · 돈·거래
명령 낱말은 shellscan.lex 로 나눔: 주석·echo/printf 글·heredoc 글·셸 내장(set·export·for·[ ] …)·변수 대입은 명령으로 세지 않음."""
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
    "- 규칙이 모르는 명령: {names} — 규칙 목록에 없는 프로그램이라 무엇을 하는지 판정 못 함 (이것만으로는 중간)":
        "- commands the rules do not know: {names} — programs outside the rule list, so their effect is not judged "
        "(medium on its own)",
    "stoner 를 새 버전으로 바꾸고 listen 등을 다시 띄움": "replaces stoner with a new version and restarts listen etc.",
    "문제가 있으면 이전 커밋으로 다시 설치": "if it breaks, reinstall the previous commit",
    "stoner 메시지·기록·세션 탭을 바꿈": "changes stoner messages, records or session tabs",
    "대부분 다시 바꿀 수 있음": "mostly reversible",
    "다른 탭에 글을 입력함": "types text into another tab",
    "입력한 글은 되돌릴 수 없음 — 받은 쪽이 그대로 따를 수 있음": "typed text cannot be recalled — the receiver may act on it",
    "뒤에서 계속 도는 작업을 띄움 (nohup·&)": "starts a job that keeps running in the background (nohup · &)",
    "직접 꺼야 함": "must be stopped by hand",
    "다른 셸로 명령을 실행 (안의 명령도 함께 판정함)": "runs commands in another shell (the inner commands are judged too)",
    "안의 명령에 따름": "depends on the inner commands",
    "테스트·빌드 등 프로젝트 코드를 실행": "runs project code such as tests or builds",
    "그 안의 동작은 이 요약이 못 봄": "this summary cannot see what it does",
    "임시 폴더(/tmp)의 파일을 지움": "deletes files in a temp folder (/tmp)",
    "임시 파일이라 대개 괜찮음": "temp files, usually fine",
    "파일 권한·주인을 바꿈 (chmod·chown)": "changes file permissions or owner (chmod · chown)",
    "PR merge·저장소 설정·이력 덮어쓰기": "PR merge, repository settings or history rewrite",
    "되돌리려면 revert·설정 복구 필요": "undo needs a revert or restoring the settings",
    "stoner·ssh·에이전트 설정·launchd 같은 중요 파일을 바꿈": "changes important files (stoner, ssh, agent config, launchd)",
    "운영 서버에 접속": "connects to a production server",
    "그곳에서 한 일은 되돌리기 어려움": "what it does there is hard to undo",
    "돈·거래 관련 (주문·출금·송금)": "money or trading (order · withdraw · transfer)",
    "돈이 오간 것은 되돌릴 수 없음": "money moved cannot be recalled",
    "터미널 탭을 닫음": "closes terminal tabs",
    "대화는 resume 으로 다시 열 수 있음": "the conversation can be reopened with resume",
}
t = i18n.translator(_EN)

LOW, MID, HIGH = "낮음", "중간", "높음"
_ICON = {LOW: "🟢", MID: "🟡", HIGH: "🔴"}
_RANK = {LOW: 0, MID: 1, HIGH: 2}
_B = r"(?:^|[\s;&|(`])"
# remote.DANGER 밖의 영향 (DANGER 는 위험 '분류', 여기는 무엇을 바꾸는지 알리는 용도)
EXTRA = [
    ("네트워크", re.compile(_B + r"(curl|wget|ssh|scp|rsync|sftp|ftp|nc|ncat|telnet|http)\b|\bgit\s+(push|fetch|pull|clone)\b"
                          r"|\b(npm|pnpm|yarn|pip|uv)\s+(publish|install|add)\b", re.I)),
    ("파일 쓰기", re.compile(r"(?<![<>&\d])>{1,2}\|?\s*(?!&)[^\s&|]|" + _B + r"(tee|mv|cp|install|ln|touch|mkdir|truncate|patch)\b"
                           r"|\bsed\s+(-\w+\s+)*-i|\bgit\s+(commit|add|checkout|switch|stash|apply|am)\b", re.I)),
    ("다른 셸·언어 실행", re.compile(_B + r"((ba|z|da|k)?sh|python[\d.]*|node|ruby|perl|php|osascript)\s+-\w*[ce]\b"
                                 r"|\beval\b|\|\s*(ba|z)?sh\b|\bxargs\b|\bsource\s|" + _B + r"\.[ \t]+\S", re.I)),
]
IMPACT = {
    "삭제": ("파일·데이터를 지움", "되돌리기 어려움", HIGH),
    "push·merge": ("원격 저장소·브랜치 이력을 바꿈", "되돌리려면 revert·force push 필요", MID),
    "강제": ("안전장치를 건너뜀 (--force·--hard·--no-verify)", "덮어쓴 것은 되돌리기 어려움", HIGH),
    "권한·시스템": ("권한·시스템 설정을 바꿈", "원래 값으로 직접 돌려야 함", HIGH),
    "비밀값": ("비밀값·인증 정보를 다룸", "새어 나가면 키를 바꿔야 함", HIGH),
    "원격 실행": ("인터넷에서 받은 코드를 바로 실행", "무엇이 실행될지 알 수 없음", HIGH),
    "종료": ("프로세스를 끄거나 시스템을 재시작", "다시 띄워야 함", MID),
    "네트워크": ("네트워크로 보내거나 받음", "보낸 것은 되돌릴 수 없음", MID),
    "파일 쓰기": ("파일을 만들거나 바꿈", "git 이 추적하는 파일이면 되돌릴 수 있음", MID),
    "다른 셸·언어 실행": ("다른 셸·언어로 코드를 실행", "그 안의 동작은 이 요약이 다 못 봄", HIGH),
    "알 수 없음": ("명령 이름을 글자로 알 수 없음 (변수·인코딩·치환)", "무엇이 실행될지 알 수 없음", HIGH),
    "merge·관리": ("PR merge·저장소 설정·이력 덮어쓰기", "되돌리려면 revert·설정 복구 필요", HIGH),
    "중요 파일": ("stoner·ssh·에이전트 설정·launchd 같은 중요 파일을 바꿈", "원래 값으로 직접 돌려야 함", HIGH),
    "운영 서버": ("운영 서버에 접속", "그곳에서 한 일은 되돌리기 어려움", HIGH),
    "돈·거래": ("돈·거래 관련 (주문·출금·송금)", "돈이 오간 것은 되돌릴 수 없음", HIGH),
    "stoner 갱신": ("stoner 를 새 버전으로 바꾸고 listen 등을 다시 띄움", "문제가 있으면 이전 커밋으로 다시 설치", MID),
    "stoner 기록": ("stoner 메시지·기록·세션 탭을 바꿈", "대부분 다시 바꿀 수 있음", MID),
    "탭 입력": ("다른 탭에 글을 입력함", "입력한 글은 되돌릴 수 없음 — 받은 쪽이 그대로 따를 수 있음", MID),
    "백그라운드": ("뒤에서 계속 도는 작업을 띄움 (nohup·&)", "직접 꺼야 함", MID),
    "셸 실행": ("다른 셸로 명령을 실행 (안의 명령도 함께 판정함)", "안의 명령에 따름", MID),
    "코드 실행": ("테스트·빌드 등 프로젝트 코드를 실행", "그 안의 동작은 이 요약이 못 봄", MID),
    "임시 삭제": ("임시 폴더(/tmp)의 파일을 지움", "임시 파일이라 대개 괜찮음", MID),
    "파일 권한": ("파일 권한·주인을 바꿈 (chmod·chown)", "원래 값으로 직접 돌려야 함", MID),
    "탭 닫기": ("터미널 탭을 닫음", "대화는 resume 으로 다시 열 수 있음", MID),
}
_SKIP = {"sudo", "doas", "env", "nohup", "time", "command", "builtin", "exec", "nice", "then", "do", "else", "if", "while",
         "until", "!", "{", "}", "(", ")", "fi", "done", "elif"}
_SUB = {"git", "gh", "docker", "kubectl", "npm", "pnpm", "yarn", "uv", "pip", "brew", "cargo", "go", "stoner", "launchctl",
        "systemctl", "terraform", "aws", "gcloud", "cmux"}
_GH_GROUPS = {"pr", "issue", "run", "repo", "release", "workflow", "gist", "secret", "variable", "label", "ruleset", "cache"}
_SUB_OPTS = {"git": {"-C", "-c", "--git-dir", "--work-tree"}, "gh": {"-R", "--repo"}}  # 하위 명령 앞에서 값을 받는 옵션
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
             "git ls-files", "git blame", "git grep", "git describe", "git fetch", "git rev-list", "git merge-base",
             "git config", "git show-ref", "git for-each-ref", "git cat-file", "git shortlog", "git reflog", "git worktree",
             "awk", "gawk", "column", "xxd", "od", "base64", "env", "printenv", "tput", "seq", "comm", "paste", "join",
             "fold", "fmt", "expand", "rev", "tac", "split", "pmset", "sw_vers", "uptime", "vm_stat", "top",
             "cmux read-screen", "cmux send-key", "cmux identify", "cmux list-surfaces", "cmux list-workspaces",
             "cmux tree", "cmux ping", "gh pr view", "gh pr list", "gh pr checks", "gh pr diff", "gh pr status",
             "gh run view", "gh run list", "gh issue view", "gh issue list", "gh repo view", "gh search",
             "stoner status", "stoner inbox", "stoner log", "stoner search", "stoner query", "stoner report",
             "stoner scan", "stoner who", "stoner doctor", "stoner top", "stoner explain", "stoner grant", "stoner pending"}
# 명령으로 세지 않는 셸 내장·문법 낱말 (무엇·모르는 명령 목록에 안 넣음)
BUILTINS = {"set", "export", "local", "declare", "typeset", "readonly", "unset", "shift", "return", "exit", "cd", "pushd",
            "popd", "wait", "read", "mapfile", "readarray", "case", "esac", "for", "in", "select", "function", "[[", "]]",
            ":", "break", "continue", "getopts", "shopt", "umask", "alias", "unalias", "hash", "ulimit", "trap", "true",
            "false", "test", "[", "echo", "printf", "let", "disown", "jobs", "fg", "bg", "type", "caller"}
# stoner 하위 명령: 쓰기지만 보통 일 (중간). 갱신은 따로. 설정·권한을 바꾸는 것은 MORE 의 권한·시스템 (높음)
STONER_WRITE = {"send", "ack", "memo", "tag", "goal", "task", "close", "move", "deliver", "sync", "role", "clean", "gc", "listen",
                "watchdog", "hook-wait", "hook-notify", "import", "practice", "tutorial", "bug", "net", "prod-branch"}
# 프로젝트 코드를 실행 (테스트·빌드): 중간. uv run python … 처럼 뒤가 인터프리터면 그대로 높음
PROJECT_RUN = {"pytest", "make", "just", "uv run", "npm run", "npm test", "pnpm run", "pnpm test", "yarn run", "yarn test",
               "cargo test", "cargo build", "cargo run", "go test", "go build", "go run", "tox", "nox"}
# 영향은 DANGER·EXTRA·MORE 규칙이 보는 이름 (모르는 명령 아님)
_KNOWN_BIN = {"curl", "wget", "ssh", "scp", "rsync", "sftp", "git", "gh", "brew", "npm", "pnpm", "yarn", "pip", "uv", "docker",
              "kill", "pkill", "killall", "launchctl", "nohup", "open", "osascript", "trash", "security", "defaults",
              "crontab", "diskutil", "lsof", "pmset", "tmux", "herdr", "codex", "claude", "sudo", "systemctl", "kubectl",
              "terraform", "aws", "gcloud", "cargo", "go", "chmod", "chown", "sqlite3", "stoner", "cmux"}
_LANG = re.compile(r"(?:ba|z|da|k|c|tc|a|mk|y)?sh|fish|pwsh|python[\d.]*|pypy[\d.]*|node(?:js)?|deno|bun|ruby|perl[\d.]*|php|"
                   r"lua|luajit|tclsh|osascript|Rscript|swift|julia|elixir|ts-node|tsx|xargs|env")
_SCRIPT = re.compile(r"\.(?:sh|bash|zsh|py|rb|pl|js|mjs|ts|php|lua)$")
_SHELLS = re.compile(r"(?:ba|z|da|k|c|tc|a|mk|y)?sh")
_TMP = re.compile(r"(?:/private)?/tmp/|/var/folders/|\$\{?TMPDIR\b")
_SENSITIVE = re.compile(r"(?:^|[\s=:'\"])(?:~|\$\{?HOME\}?|/Users/[^/\s]+|/var/root)/(?:\.stoner|\.ssh|\.claude(?:\.json)?|\.codex|"
                        r"\.gnupg|\.aws|\.kube|\.docker|\.netrc|\.gitconfig|\.zshrc|\.zprofile|\.zshenv|\.bashrc|"
                        r"\.bash_profile|\.profile|\.config/(?:gh|git)|Library/Launch(?:Agents|Daemons)|Library/Keychains)\b"
                        r"|(?:^|\s)/(?:etc|Library/Launch(?:Agents|Daemons)|System|usr/(?:bin|sbin|lib))/")
_WRITERS = {"cp", "mv", "tee", "ln", "touch", "mkdir", "rm", "rmdir", "unlink", "install", "chmod", "chown", "truncate",
            "rsync", "dd", "sqlite3", "patch", "shred", "srm", "trash", "sed", "perl", "git", "ditto", "tar", "unzip"}
# 명령 자리의 이 이름은 다른 셸·언어로 코드를 실행 (인자·표준 입력·heredoc 으로 받은 코드)
INTERP = re.compile(r"(?:ba|z|da|k|c|tc|a|mk|y)?sh|fish|pwsh|python[\d.]*|pypy[\d.]*|node(?:js)?|deno|bun|bunx|ruby|"
                    r"perl[\d.]*|php|lua|luajit|tclsh|osascript|Rscript|swift|julia|elixir|ts-node|tsx|npx|uvx|pipx|"
                    r"xargs|make|just|pytest|source|\.")
# 명령 이름을 글자로 알 수 없음: 명령 자리에 변수·ANSI-C 따옴표·명령 치환
_OPAQUE = re.compile(r"(?:^|[;&|\n(`{]|&&|\|\||\b(?:then|do|else)\s)\s*(?:(?:sudo|doas|env|nohup|time|exec|command|builtin|nice)\s+"
                     r"|[A-Za-z_]\w*=\S*\s+)*[\"']?(?:\$|`)")
_PATH = re.compile(r"(^|[\s;&|(`])(?:~|\.{1,2})?/(?:[^\s/;&|()`'\"]+/)*([^\s/;&|()`'\"]+)")
_FORCE = re.compile(r"--force\b|--force-with-lease|--no-verify|--hard\b", re.I)
_FORCE_OK = {"cmux"}  # --force 가 '확인 없이 키 보내기' 일 뿐인 명령
_SYSTEM_HIGH = re.compile(r"(^|[\s;&|(`])(sudo|su|launchctl|defaults\s+write|security|crontab|systemctl|diskutil|csrutil)\b",
                          re.I)
# remote.DANGER 밖의 삭제·설정 변경·받은 코드 실행
MORE = [
    ("merge·관리", re.compile(r"\bgh\s+(pr\s+merge|repo\s+(delete|edit|archive|unarchive|rename|transfer)|secret\s|"
                            r"variable\s+(set|delete)|release\s+delete|ruleset\s)|\bgh\s+api\b.*(-X|--method)\s*=?\s*"
                            r"(DELETE|PUT|PATCH)|\bgit\s+(filter-branch|filter-repo|reflog\s+expire|update-ref\s+-d|replace)\b",
                            re.I)),
    ("운영 서버", re.compile(r"(^|[\s;&|(`])(ssh|scp|sftp|rsync|mosh)\b[^\n;&|]*\b(prod|production|live)\b", re.I)),
    ("돈·거래", re.compile(r"\b(upbit|bithumb|binance|bybit|okx|coinbase|kraken|bitget|kucoin|alpaca|kiwoom|ebest|kis)\b"
                         r"[^\n]*\b(order|orders|buy|sell|trade|withdraw|withdrawal|transfer|place)\b"
                         r"|(매수|매도|주문|출금|송금)", re.I)),
    ("삭제", re.compile(r"(^|[\s;&|(`])(trash|srm)\s|\bdocker\s+(system\s+prune|rm|rmi|volume\s+(rm|prune)|image\s+prune)\b"
                      r"|\bkubectl\s+delete\b|\b(update|insert\s+into|alter\s+table)\b.*\b(set|values|add|drop)\b"
                      r"|\bfind\b.*\s-(exec|execdir|ok|delete)\b", re.I)),
    ("권한·시스템", re.compile(r"\bstoner\s+(config\s+(set|approve|unset)|run\s+request|remote\s+answer|install[\w-]*|uninstall|"
                             r"guard\s+--off|remove|setup)\b"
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
    if base in BUILTINS:  # [ · [[ · : 처럼 글자가 낱말 꼴이 아닌 내장
        return base, True
    if not _PLAIN.fullmatch(base):
        return first[:40], False
    if base in _SUB:
        rest, opts = words[1:], _SUB_OPTS.get(base, set())
        while rest and rest[0].startswith("-"):  # git -C 폴더 log · gh -R 저장소 pr view
            rest = rest[2:] if rest[0] in opts else rest[1:]
        sub = rest[0] if rest else None
        if base == "gh" and sub in _GH_GROUPS and len(rest) > 1 and re.fullmatch(r"[\w-]{1,30}", rest[1]):
            return f"gh {sub} {rest[1]}", True  # gh pr view · gh run list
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


@dataclass
class _Scan:
    """shellscan.lex 로 나눈 실제 명령들."""
    segs: list = field(default_factory=list)     # 명령마다 낱말 (따옴표 벗김 · 리다이렉트 대상·메시지 글 뺌 · 앞말 뺌)
    writes: list = field(default_factory=list)   # > · >> 로 쓰는 파일
    background: bool = False                     # & 로 띄움 (nohup 은 낱말로 봄)
    shell_seen: bool = False                     # sh -c '…' · bash <<EOF … 처럼 안의 명령을 글자로 읽은 셸
    shell_hidden: bool = False                   # 파일·표준 입력·변수로 받은 코드를 실행하는 셸 (안을 못 봄)
    nohup: bool = False
    assigns: list = field(default_factory=list)  # 변수 대입 낱말 (TOKEN=… 같은 비밀값 판정용)


def _lead(words: list[str]) -> list[str]:
    """앞의 sudo·env·nohup·변수 대입·옵션을 뺀 낱말 (sudo 는 남김)."""
    i, lead = 0, []
    while i < len(words) and (words[i] in _SKIP or _ASSIGN.match(words[i]) or words[i].startswith("-")):
        if words[i] == "sudo":
            lead.append("sudo")
        i += 1
    return lead + words[i:]


def _scan(command: str, out: "_Scan | None" = None, depth: int = 0) -> _Scan:
    """못 읽으면 shellscan.Unparsed (명령 이름이 변수·치환인 것 포함)."""
    from stoner import shellscan as ss
    out = out if out is not None else _Scan()
    if depth > ss.MAX_DEPTH:
        raise ss.Unparsed("depth")
    simples, subs = ss.lex(command)
    if any(ss._dynamic(s) for s in simples):
        raise ss.Unparsed("dynamic")
    in_case, pattern, prev_sep = False, False, ""
    for s in simples:
        msg = ss._message_args(s) | ss._pattern_args(s, any_word=True)  # 메시지 글 · 검색어 (명령으로 실행되지 않음)
        words, raw = [], []
        for i, w in enumerate(s.words):
            if isinstance(w, str):
                continue
            if i and isinstance(s.words[i - 1], str):  # 리다이렉트 대상
                if s.words[i - 1].lstrip("0123456789&") in (">", ">>", ">|", "<>") and w.value != "/dev/null":
                    out.writes.append(w.value)
                continue
            raw.append(w)
            if ss.is_assign(w):
                out.assigns.append(w.value.split("=", 1)[0])  # 이름만 (값은 글: 실행되면 $X·sh -c 로 따로 잡힘)
            elif i not in msg:
                words.append(w.value)
        if s.sep == "&":
            out.background = True
        piped_in, prev_sep = prev_sep in ("|", "|&"), s.sep
        ws = _lead(words)
        head = ws[1] if ws[:1] == ["sudo"] and len(ws) > 1 else (ws[0] if ws else "")
        base = head.rsplit("/", 1)[-1]
        if "nohup" in words[:words.index(head)] if head in words else False:
            out.nohup = True
        if base == "case":
            in_case = pattern = True
            continue
        if base == "esac":
            in_case = pattern = False
            continue
        if in_case and pattern:  # case 의 패턴 (a|b) … ) — 명령 아님
            pattern = s.sep != ")"
            continue
        if in_case and s.sep == ";;":
            pattern = True
        if s.sep == "(" and len(ws) == 1:  # 함수 정의 name() { … }
            continue
        if not ws:
            continue
        out.segs.append(ws)
        k = ws.index(head)
        args = ws[k + 1:]
        if _SHELLS.fullmatch(base):
            code = None
            for j, a in enumerate(args):
                if a.startswith("-") and not a.startswith("--") and "c" in a[1:]:
                    code = args[j + 1] if j + 1 < len(args) else None
                    if code is not None:  # 코드 글은 아래에서 명령으로 나눠 봄 (셸 낱말로는 빼서 두 번 걸리지 않게)
                        out.segs[-1] = ws[:k + 1] + args[:j + 1] + args[j + 2:]
                    break
                if not a.startswith("-"):
                    break
            if code is None and s.heredocs and not piped_in and not any(not a.startswith("-") for a in args):
                code = "\n".join(s.heredocs)
            if code is None:
                out.shell_hidden = True  # 파일(bash x.sh)·표준 입력(curl | sh · sh -s)
            else:
                try:
                    _scan(code, out, depth + 1)
                    out.shell_seen = True
                except (ss.Unparsed, RecursionError):
                    out.shell_hidden = True
        elif base == "trap" and args:  # trap '명령' EXIT: 글이 나중에 셸 코드로 돎
            try:
                _scan(args[0], out, depth + 1)
            except (ss.Unparsed, RecursionError):
                out.shell_hidden = True
    for inner in subs:
        _scan(inner, out, depth + 1)
    return out


def _force_ok(piece: str) -> bool:
    """--force 가 붙은 명령 조각이 _FORCE_OK 명령인지 (확인 없이 키 보내기 같은 것)."""
    words = [w for w in piece.split() if w not in _SKIP and not _ASSIGN.match(w)]
    return bool(words) and words[0].rsplit("/", 1)[-1] in _FORCE_OK


def _temp_only(segs: list[list[str]]) -> bool:
    """지우는 명령이 모두 rm·rmdir 이고 대상이 모두 임시 폴더 (/tmp·$TMPDIR) 안인지."""
    found = False
    for ws in segs:
        name, _ = _name(ws)
        if name in ("rm", "rmdir", "unlink"):
            targets = [w for w in ws[1:] if not w.startswith("-")]
            if not targets or any(not _TMP.match(t) or ".." in t for t in targets):
                return False
            found = True
    return found


def _touches_sensitive(scan: _Scan) -> bool:
    if any(_SENSITIVE.search(" " + w) for w in scan.writes):
        return True
    for ws in scan.segs:
        name, _ = _name(ws)
        if name and name.split()[0] in _WRITERS and any(_SENSITIVE.search(" " + w) for w in ws[1:]):
            if name.split()[0] == "sed" and not any(w.startswith("-i") or w == "--in-place" for w in ws):
                continue
            if name.split()[0] == "git" and name not in ("git clone", "git init", "git config", "git apply", "git am"):
                continue
            return True
    return False


def analyze(command: str, not_shell: str | None = None) -> Summary:
    """명령(또는 셸 스크립트) 글자로 요약. not_shell: 셸이 아닌 스크립트의 실행기 이름 → 최소 '중간'.
    정말 위험한 것만 높음, 보통 쓰기·네트워크·모르는 프로그램은 중간, 읽기만 하면 낮음 (모듈 설명 참고)."""
    from stoner import remote, shellscan
    try:
        ran = shellscan.executed(command, strict=True)
        execs = [re.sub(r"['\"]", " ", x) for x in ran.exec_texts]  # 셸·인터프리터가 실행하는 글 (따옴표 벗김)
        acts = "\n".join([ran.command_text, *execs])
    except Exception:  # 문법을 못 읽으면 글자 전체로 (보수적)
        acts, execs = command, [command]
    unslash = lambda x: _PATH.sub(r"\1\2", re.sub(r"(^|[\s;&|(`])\\(?=\w)", r"\1", x))  # /bin/rm·\rm → rm
    acts = unslash(acts)
    try:
        scan, opaque = _scan(command), False
    except Exception:  # 명령 이름이 변수·치환이거나 문법을 못 읽음 → 예전처럼 글자로 나누고 '알 수 없음'
        scan, opaque = _Scan(segs=_segments(re.sub(r"(?m)^\s*#.*$", "", acts))), True
    fallback = opaque
    segs = scan.segs
    flat = "\n".join(" ".join(w.rsplit("/", 1)[-1] if i == 0 else w for i, w in enumerate(ws)) for ws in segs)
    if fallback:
        seen = acts + "\n" + flat
    else:  # 명령 낱말(검색어·메시지 글 뺌) + 셸·인터프리터가 실행하는 글 + 대입 + 쓰는 파일
        seen = "\n".join([flat, *map(unslash, execs), *scan.assigns, *("> " + w for w in scan.writes)])
    kinds = [name for name, pattern in remote.DANGER if pattern.search(seen)]
    if "강제" in kinds and not opaque and all(_force_ok(p) for p in _SPLIT.split(seen) if _FORCE.search(p)):
        kinds.remove("강제")  # cmux send-key --force 처럼 안전장치와 상관없는 --force 만
    if "권한·시스템" in kinds and not _SYSTEM_HIGH.search(seen):
        kinds[kinds.index("권한·시스템")] = "파일 권한"  # chmod·chown 만
    if "삭제" in kinds and not opaque and _temp_only(segs):
        # 다른 명령의 낱말(ssh host rm … · awk system("rm …"))에 지우는 것이 없을 때만. 안을 못 보는 셸·언어는 따로 높음
        rest = "\n".join(" ".join(ws) for ws in segs if _name(ws)[0] not in ("rm", "rmdir", "unlink"))
        if not remote.DANGER[0][1].search(rest):
            kinds[kinds.index("삭제")] = "임시 삭제"
    kinds += [name for name, pattern in EXTRA + MORE if pattern.search(seen) and name not in kinds]
    if not opaque and _touches_sensitive(scan):
        kinds.append("중요 파일")
    found, unknown, shown = [], [], []
    interp = scan.shell_hidden
    for ws in segs:
        name, plain = _name(ws)
        if name is None:
            continue
        opaque = opaque or not plain
        if not plain:
            continue
        first = name.split()[0]
        if "sudo" in ws[:1] and "sudo" not in shown:
            shown.append("sudo")
        if first in BUILTINS:
            continue
        if name not in shown:
            shown.append(name)
        if _SHELLS.fullmatch(first):
            continue  # _scan 이 안을 읽었는지(셸 실행)·못 읽었는지(다른 셸·언어 실행) 봄
        if name in ("uv run", "npm exec", "pnpm exec", "yarn exec"):
            after = next((w for w in ws[ws.index("run" if name == "uv run" else "exec") + 1:] if not w.startswith("-")), "")
            if name != "uv run" or _LANG.fullmatch(after.rsplit("/", 1)[-1]):
                interp = True
            elif "코드 실행" not in kinds and after != "stoner":
                kinds.append("코드 실행")
            continue
        if name in PROJECT_RUN or first in PROJECT_RUN:
            if "코드 실행" not in kinds:
                kinds.append("코드 실행")
            continue
        if INTERP.fullmatch(first) or name in ("npm test",):
            interp = True
            continue
        if first == "stoner":
            sub = name.split()[1] if " " in name else ""
            if sub == "update" and "--check" not in ws:
                kinds.append("stoner 갱신") if "stoner 갱신" not in kinds else None
            elif sub in STONER_WRITE and not (sub == "task" and not ({"set", "add"} & set(ws))):
                kinds.append("stoner 기록") if "stoner 기록" not in kinds else None
            elif name not in READ_ONLY and sub not in ("update", "task", "config", "run", "remote", "guard") \
                    and not (sub.startswith("install") or sub in ("uninstall", "remove", "setup")):
                unknown.append(name) if name not in unknown else None
            continue
        if name == "cmux send":
            kinds.append("탭 입력") if "탭 입력" not in kinds else None
            continue
        if name in ("cmux close-surface", "cmux close-workspace"):
            kinds.append("탭 닫기") if "탭 닫기" not in kinds else None
            continue
        if _SCRIPT.search(first) or ws[0].startswith(("./", "../", "~/", "/")) and first not in READ_ONLY \
                and first not in _WRITERS and first not in _KNOWN_BIN:
            interp = True  # 스크립트 파일을 바로 실행 (bash x.sh 와 같음: 안을 못 봄)
            continue
        if first == "gh" and name not in READ_ONLY and "네트워크" not in kinds:
            kinds.append("네트워크")  # gh 조회(pr view·list …)는 읽기만
        if name in READ_ONLY or first in READ_ONLY or first in _WRITERS or name in found:
            found.append(name)
            continue
        if first in _KNOWN_BIN:
            found.append(name)  # 영향은 DANGER·EXTRA 규칙이 봄 (모르는 명령 아님)
            continue
        unknown.append(name) if name not in unknown else None
    if interp and "다른 셸·언어 실행" not in kinds:
        kinds.append("다른 셸·언어 실행")
    if scan.shell_seen and not scan.shell_hidden and "다른 셸·언어 실행" in kinds and not interp:
        kinds.remove("다른 셸·언어 실행")  # EXTRA 가 sh -c 글자로 잡은 것 (안은 이미 판정함)
    if scan.shell_seen and not interp:
        kinds.append("셸 실행")
    if scan.background or scan.nohup:
        kinds.append("백그라운드")
    if opaque:
        kinds.append("알 수 없음")
    kinds = list(dict.fromkeys(kinds))
    level = max((IMPACT[k][2] for k in kinds), key=_RANK.get, default=LOW)
    if (not_shell or unknown) and _RANK[level] < _RANK[MID]:
        level = MID
    # 못 읽은 스크립트는 낱말을 명령으로 확신할 수 없어 '모르는 명령' 목록을 내지 않음 ('알 수 없음' 이 이미 높음)
    return Summary(names=[] if not_shell else shown[:MAX_NAMES], kinds=kinds, level=level, not_shell=not_shell,
                   unknown=[] if not_shell or fallback else unknown[:MAX_NAMES])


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
        out.append(t("- 규칙이 모르는 명령: {names} — 규칙 목록에 없는 프로그램이라 무엇을 하는지 판정 못 함 (이것만으로는 중간)",
                     names=", ".join(s.unknown)))
    if not s.kinds and not s.not_shell and not s.unknown:
        out.append(t("- 규칙에 걸린 것 없음 — 규칙은 일부만 봄 (원문 확인)"))
    return out


def high(s: Summary) -> bool:
    return s.level == HIGH
