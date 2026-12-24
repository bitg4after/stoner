"""셸 명령에서 비밀값 글자만 가림: 가린 값 뒤에 이어지는 명령(| ; && 줄바꿈 $(…) 백틱 리다이렉트)은 보이게.

incident.scrub_credentials 는 글(보고서·메시지)용이라 token=x|./deploy.sh 를 token=[가림] 으로 만듦 → 휴대폰에서 허용하는 사람이
무엇이 실행되는지 못 봄. 여기서는 셸처럼 읽어 값이 어디서 끝나는지 정함. 어떤 것이 비밀값인지는 incident·runask 의 규칙 그대로.
- 모든 규칙은 원문의 자리(span)만 정하고 글은 마지막에 한 번 만듦 → 가린 곳 수는 실제로 지운 곳의 수.
- 따옴표 밖의 값은 그 낱말의 끝까지. 큰따옴표 안의 $(…)·백틱은 실행되므로 보임.
- 어디서 끝나는지 모르면(더 큰 따옴표 안·heredoc·짝이 안 맞음) 넓게 가림.
- unsure: 가린 글에 실행될 만한 글자가 있거나, 가린 값을 담은 변수가 어디서든 다시 쓰이거나(token=…; . $token. curl 에 넘기는 것은 뺌),
  셸·파일로 들어가거나, 비밀값인지 프로그램 이름인지 모양으로 못 가리면. 확실한 것만 빼고 알림.
비밀값이 보이는 쪽과 덜 보이는 쪽 중 고를 때는 늘 덜 보이는 쪽. 보이는 것만으로 허용하지 않게 막는 것은 부르는 쪽(hiddenask) 몫."""
import functools
import re
from dataclasses import dataclass, field

HIDE = "[가림]"
_ENDS = " \t\n|;&<>()"
_RUNS = re.compile(r"[|;&<>`(\r\n]")
_HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)([^\s'\"<>|;&()]+)\1")
_EMPTY = re.compile(r"\w=\s+$|(?<!\\)\n\s*$")
_VAR = re.compile(r"\$(?:\w+|\{\w+\})(?![^\s\"'|;&<>)`])")
_MORE = re.compile(r"(?:,(?![\w.-]+=)[^\s\"',;&]+)*")   # password=aa,bb 의 뒷부분. a=1,b=2 는 아님
# 이 글 바로 뒤의 따옴표가 셸 명령인 것. bash 파일 "이름=값"·tmux -e "이름=값" 은 인자
_TAKES_COMMAND = re.compile(
    r"\s*(?:\w+=\S*\s+|sudo\s+)*(?:(?:ssh|mosh|watch|trap|parallel|eval)\s(?:.*\s)?"
    r"|tmux\s+(?:send(?:-keys)?|new(?:-session|-window|w)?|split(?:-window|w)|respawn-(?:pane|window)|run(?:-shell)?|if(?:-shell)?)\s(?:.*\s)?"
    r"|(?:su|script|flock|(?:ba|z|da|k)?sh)\s(?:.*\s)?-\w*c\s+)", re.S)
_GO = re.compile(r"[^\s\"',;&\\]*\\?")
_QUOTED_VAR = re.compile(r"\"\$(?:\w+|\{\w+\})\"(?=[\s|;&<>)]|$)")
_SCHEME = re.compile(r"(?i:bearer|basic|token)\s+\$(?:\w+|\{\w+\})(?=[\"'\s]|$)")   # Authorization: Bearer $TOKEN
_NAME = re.compile(r"([A-Za-z_]\w*)\s*(?::?\+?=|:)[\"']?$")
_SHELLS = r"(?:\S*/)?(?:ba|z|da|k|a|fi)?sh"
# 가린 글이 셸·실행기로 들어가는 명령: … | sh · bash -c · bash <(…) · eval · xargs
_INTO = re.compile(r"\|&?\s*(?:(?:\S*/)?(?:sudo|env|nohup|time|command|exec)\s+(?:-\S+\s+|\w+=\S*\s+)*)*"
                   r"(?:" + _SHELLS + r"|(?:\S*/)?(?:python[\d.]*|perl|ruby|node|php|xargs|parallel|osascript))(?![\w.-])"
                   r"|(?<![\w./-])" + _SHELLS + r"\s+(?:-\S+\s+)*(?:-\w*[cs]\w*(?![\w-])|<)|(?<![\w./-])(?:eval|xargs|alias|source|printenv|hash)(?![\w.-])|(?<![\w./-])\.\s+[^\s|;&]|(?<![\w-])alias\.\w"
                   r"|(?<![\w.-])(?:python[\d.]*|perl|ruby|node|php|osascript|deno|bun)\s[^|;&\n]{0,400}?(?<![\w-])-\w*[ceErp](?![\w-])"
                   r"|\$\{?SHELL\b|(?:echo|printf)\b[^|;&\n]*>(?!\s*/dev/null|&)|(?<![\w-])tee(?![\w.-])")
# 명령 자리에 온 변수: 무엇이 실행되는지 글만으로는 모름
_COMMAND = re.compile(r"(?:^|[|;&\n(`{!]|(?<![\w.-])(?:do|then|else|elif|if|while|until|sudo|exec|env|nohup|nice|time|command|builtin|source|\.)\s)"
                      r"[ \t]*(?:\w+=[^\s|;&]*[ \t]+)*[\"']?(\$)[\w{(=~^@*#!?-]")
_KEY_BLOCK = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S)
_PARAMS = re.compile(r"\$(?:[@*1-9]|\{[@*1-9!])")   # 함수·set -- 의 인자
# 받은 값을 주소·머리말로만 쓰는 프로그램
_CARRIES = re.compile(r"\s*(?:[A-Za-z_]\w*=\S*\s+)*(?:curl|http|https|xh)\s")


@dataclass(frozen=True)
class Masked:
    text: str
    hidden: int = 0       # 가린 곳 수
    unsure: bool = False  # 가린 자리에서 무언가 실행될 수 있음
    values: tuple = field(default=(), repr=False, compare=False)  # 가린 글. 같은 값이 설명·제목에도 있으면 거기서도 지움


class _Shell:
    """글자마다 어디에 있는지: u 따옴표 밖 · s 작은따옴표 · d 큰따옴표 · c 주석 · h heredoc 본문.
    runs: 실행되는 곳 $(…)·백틱·<(…) 의 시작 → 끝. braces: ${…}. close: 여는 따옴표 → 닫는 따옴표."""

    def __init__(self, text: str):
        n = len(text)
        self.text, self.at, self.quote = text, ["u"] * n, [-1] * n
        self.escaped, self.close, self.runs, self.parens, self.braces = set(), {}, {}, {}, {}
        stack, docs, i, broken = [("u", -1)], [], 0, False   # (종류, 여는 자리). 종류: u ( p ` { " ' $
        after = set()  # ) 와 백틱 바로 뒤: 여기의 # 은 같은 낱말일 수 있어 주석으로 보지 않음
        while i < n:
            c, (kind, start) = text[i], stack[-1]
            inside = next((s for k, s in reversed(stack[-2:]) if k == '"'), -1) if kind == "{" else start
            if kind in "'\"$" or kind == "{" and inside >= 0:
                self.at[i], self.quote[i] = "s" if kind in "'$" else "d", inside
            if kind == "'":
                if c == "'":
                    self.close[start] = i
                    stack.pop()
                i += 1
                continue
            if c == "\\" and i + 1 < n:
                self.at[i + 1], self.quote[i + 1] = self.at[i], self.quote[i]
                self.escaped |= {i, i + 1}
                i += 2
                continue
            if kind in '$"':
                if c == ("'" if kind == "$" else '"'):
                    self.close[start] = i
                    stack.pop()
                    i += 1
                    continue
                if kind == "$":
                    i += 1
                    continue
            if text.startswith("$(", i) or kind != '"' and c in "<>" and text.startswith("(", i + 1):
                stack.append(("(", i))
                i += 2
                continue
            if text.startswith("${", i):
                stack.append(("{", i))
                i += 2
                continue
            if c == "}" and kind == "{":
                self.braces[start] = i + 1
                stack.pop()
                i += 1
                continue
            if c == "`":
                if kind == "`":
                    self.runs[start] = i + 1
                    after.add(i + 1)
                    stack.pop()
                else:
                    stack.append(("`", i))
                i += 1
                continue
            if kind == '"' or kind == "{" and c not in "'\"":
                i += 1
                continue
            if c in "'\"":
                dollar = c == "'" and i and text[i - 1] == "$" and i - 1 not in self.escaped
                stack.append(("$" if dollar else c, i))
                self.at[i], self.quote[i] = "d" if c == '"' else "s", i
            elif c == "(":
                stack.append(("p", i))
            elif c == ")":
                after.add(i + 1)
                if kind in "(p":
                    (self.runs if kind == "(" else self.parens)[start] = i + 1
                    stack.pop()
                else:  # case 의 갈래 등: 앞에서 짝을 잘못 맞췄을 수 있음
                    broken = True
            elif c == "#" and i not in after and (not i or text[i - 1] in _ENDS and i - 1 not in self.escaped):
                end = text.find("\n", i)
                end = n if end < 0 else end
                self.at[i:end] = "c" * (end - i)
                i = end
                continue
            elif text.startswith("<<<", i):
                i += 3
                continue
            elif text.startswith("<<", i):
                word = _HEREDOC.match(text, i)
                docs.append(word[2] if word else None)
                i += 2
                continue
            elif c == "\n" and docs:
                i = self._bodies(i + 1, docs)
                docs = []
                continue
            i += 1
        self.whole = len(stack) == 1 and not docs and not broken

    def _bodies(self, i: int, words: list) -> int:
        for word in words:
            end = re.compile(r"^\t*" + re.escape(word) + r"[ \t]*$", re.M).search(self.text, i) if word else None
            stop = end.end() if end else len(self.text)
            self.at[i:stop] = "h" * (stop - i)
            i = min(stop + 1, len(self.text))
        return i

    def word(self, i: int, show: list, stop: int) -> int:
        """따옴표 밖 i 에서 시작하는 낱말의 끝 (stop 까지만). 그 안에서 실행되는 곳은 show 에."""
        while i < stop and (i in self.escaped or i in self.runs or self.text[i] not in _ENDS):
            if i in self.runs:
                show.append((i, self.runs[i]))
                i = self.runs[i]
            elif i in self.close:
                i = self.quoted(i + 1, self.close[i], show) + 1
            elif i in self.braces:
                i = self.quoted(i + 2, self.braces[i], show)
            else:
                i += 1
        return i

    def quoted(self, i: int, end: int, show: list) -> int:
        while i < end:
            if i in self.runs:
                show.append((i, self.runs[i]))
                i = self.runs[i]
            else:
                i += 1
        return end


@functools.cache
def _rules():
    """(규칙, 값의 끝을 아는 법). exact: 뒤에 이어질 글(@호스트)로 끝이 정해짐 · header: 따옴표가 닫힐 때까지 ·
    word: 앞 낱말이 프로그램 이름이고 값이 그 인자(실행할 파일)일 수 있음."""
    from stoner import incident, runask

    value = r"(?:\$?'[^'\n]*'|\"[^\"\n]*\"|[^\s'\"|;&<>()$]+)"
    rules = [(rx, "exact" if "(?=" in rx.pattern[-60:] else "") for rx, _ in (incident._TOKENS[-1], *incident._ARGS)]
    header = r"(?i)((?<![\w-])(?:(?:proxy-)?authorization|(?:set-)?cookie|x-(?:[\w-]{0,40}-)?(?:key|token|secret|auth))\s*:\s*)[^\n]"
    return [(re.compile(header), "header"), *((rx, "") for rx, _ in runask._KO_SECRETS), *rules, *((re.compile(p), kind) for p, kind in (
        # "{\"password\":\"값\"}" 처럼 역슬래시가 붙은 따옴표
        (r"(?i)((?<![a-z0-9])(?:[\w-]{0,40}(?:key|password|passwd|pwd|secret|token)|authorization|auth)\\[\"']\s*[=:]\s*\\[\"'])[^\"'\\\n]+", "exact"),
        (r"((?i:(?<![a-z0-9])(?:bearer|basic))\s+)(?=\S*\d)[A-Za-z0-9._~+/=-]{12,}", "word"),
        # 이름_token 값 (글에서는 '비밀번호 얘기' 와 못 가려 명령에서만)
        (r"((?i:(?<![\w-])(?:[a-z0-9]+_)+(?:secret_access_key|access_key|secret_key|password|secret|token))[ \t]+)(?![-=:])(?=\S*\d)[!-~]{6,}", "word"),
        # 모르는 프로그램의 -u 이름:값 (docker run -u 1000:1000 은 아님)
        (r"((?:^|\s)(?:-u|--user)(?:=|\s+)[\"']?(?!\d+:)[^\s:'\"$]+:)(?![$\"'\s])[^\s'\"@]+", ""),
        (r"((?:^|\s)(?:-u|--user)(?:=|\s+)(?!\d+:)[^\s:'\"$]+:)(?:'[^'\n]+'|\"[^\"\n]+\")", ""),
        # 이름이 비밀값인 대입·머리말, 변수 뒤에 이어 붙인 값
        (r"((?i:(?<![a-z0-9])(?:[a-z0-9]+_)*(?:credentials?|passphrase|secret_key_base|private_key)[\"']?\s*(?:\+?=|:)\s*[\"']?))" + value, ""),
        (r"((?i:(?<![\w-])(?:[a-z0-9]+_)*(?:[a-z0-9]*password|passwd|secret|token)=)\$\{\w+\})[^\s'\"|;&<>()$]+", ""),
        # 주소의 ?key=값, X_KEY=값 (짧은 낱말은 정렬 기준 같은 것일 수 있어 숫자가 섞인 8글자부터)
        (r"((?i:[?&](?:key|sig|signature|code|[a-z_]*(?:api_?key|token|secret))=))[^\s&'\"|;<>()$]{6,}", ""),
        (r"((?<![\w$])(?:[A-Z0-9]+_)*KEY=[\"']?)(?=[^\s'\"]*\d)[^\s'\"|;&<>()$]{8,}", ""),
        (r"((?<![\w.-])az\s+login\s(?:[^|;&\n]{0,400}?\s)??-p\s*)" + value, ""),
        (r"((?<![\w.-])security\s+(?:unlock|create|set)-keychain(?:-password)?\s(?:[^|;&\n]{0,400}?\s)??-p\s*)" + value, ""),
        (r"((?<![\w$])SSHPASS\+?=)" + value, ""),
        (r"((?i:identified\s+(?:with\s+\S+\s+)?by|password)\s+['\"])[^'\"\n]+", ""),
        (r"((?<![\w.-])curl\s(?:[^|;&\n]{0,400}?\s)??(?:-x|--proxy)[\s=]*[\"']?[^\s:/@\"']+:)[^\s@\"'$|;&]+(?=@)", "exact"),
        (r"((?<![\w.-])curl\s(?:[^|;&\n]{0,400}?\s)??--oauth2-bearer[\s=]+)" + value, ""),
        (r"((?<![\w.-])curl\s(?:[^|;&\n]{0,400}?\s)??(?:-b|--cookie)[\s=]*[\"']?[^\s=\"';|&]+=)[^\"'\s|&]+", ""),
        (r"((?<![\w-])--(?:[a-z]+[-_])*(?:password|passwd|passphrase|pass|token|secret|api_key|secret-string)(?:=|[ \t]+(?!-|\d{1,6}(?!\S)|id=)))" + value, ""),
        *((place + value, "") for place in _PLACES),
        # 이름이 덜 분명한 옵션은 숫자가 섞인 8글자부터 (--key 파일 · --auth 방식)
        (r"((?<![\w-])--?(?:[A-Za-z]+[-_])*(?:auth|key|api_?key|apiKey|authToken|accessToken|credentials?|token|secret|pwd|jwt|bearer|mnemonic|otp|passcode)(?:=|[ \t]+))"
         r"(?=[^\s'\"]*\d)(?!\S+\.(?:json|ya?ml|toml|pem|key|crt|txt|env)\b)[^\s'\"|;&<>()$./-][^\s'\"|;&<>()$/]{7,}", ""),
        # os.environ['API_KEY']='값' · {"ansible_ssh_pass":"값"} · .pgpass 한 줄
        (r"((?i:(?:password|passwd|_pass|secret|token|api_?key))[\"'\]]{1,3}\s*[=:]\s*[\"'])[^\"'\n]+", ""),
        (r"((?<![\w.*-])[\w.*-]+:(?:\d{2,5}|\*):[^\s:]+:[^\s:]+:)[^\s:'\"]+", ""),
        # 표준 입력으로 주는 비밀번호
        (r"((?<![\w.-])(?:echo|printf)\s+(?:-\w+\s+)*(?:['\"]?%s(?:\\n)?['\"]?\s+)?)" + value
         + r"(?=\s*\|[^|;&\n]{0,400}(?:--password-stdin|--with-token|--passphrase-fd|(?<![\w-])sudo\s+(?:-\w+\s+)*-\w*S|(?<![\w-])(?:gh|wrangler)\s+secret\s+(?:set|put)|(?<![\w-])vercel\s+env\s+add|(?<![\w-])(?:passwd|chpasswd)(?![\w-])))", "exact"),
        (r"((?:--password-stdin|--with-token|--passphrase-fd\s+\d+|(?<![\w-])sudo\s+-\w*S)[^|;&\n<]{0,200}<<<\s*)" + value, ""),
        (r"(<<<\s*)" + value + r"(?=\s*\|[^|;&\n]{0,400}(?:--password-stdin|--with-token))", "exact"),
        # 비밀값을 받는 옵션이 정해진 프로그램
        (r"((?<![\w.-])gh\s+secret\s+set\s[^|;&\n]{0,400}?(?:--body[\s=]+|-b\s*))" + value, ""),
        (r"((?<![\w.-])vault\s+login\s+(?:-[\w=-]+\s+)*)(?!-)" + value, ""),
        (r"((?<![\w.-])(?:ldap(?:search|modify|add|delete|passwd|whoami)|security\s+add-(?:generic|internet)-password)\s(?:[^|;&\n]{0,400}?\s)??-w\s*)" + value, ""),
        (r"((?<![\w.-])(?:sqlcmd|bcp)\s(?:[^|;&\n]{0,400}?\s)??-P\s*)" + value, ""),
        (r"((?<![\w.-])(?:smbclient|rpcclient|net)\s(?:[^|;&\n]{0,400}?\s)??(?:-U|--user)[\s=]*[^\s%'\"]+%)" + value, ""),
    ))]


# 프로그램마다 비밀값이 오는 자리: (프로그램, 그 앞까지의 인자)
_PLACES = tuple(rf"((?<![\w.-]){program}\s(?:[^|;&\n]{{0,400}}?\s)??{before})" for program, before in (
    (r"(?:twine|altool|usermod|useradd|unrar|rar|age)", r"-h?p\s*"), (r"ssh-keygen", r"-N\s*"), (r"ssh-keygen", r"-P\s*"), (r"security\s+import", r"-P\s*"),
    (r"(?:doctl|vercel)", r"-t\s+"), (r"(?:http|https|xh)", r"-a\s*[^\s:'\"]+:"), (r"lftp", r"-u\s*[^\s,'\"]+,"),
    (r"(?:npm|pnpm|yarn|poetry)", r"(?:config\s+set\s+|config\s+)\S*(?i:auth|token|password)\S*\s+"), (r"npm\s+login", r"--auth[\s=]+"),
    (r"poetry\s+config", r"http-basic\.\S+\s+\S+\s+"), (r"cargo", r"login\s+"), (r"gem\s+push", r"--key[\s=]+"), (r"bw", r"unlock\s+"),
    (r"bw", r"login\s+[^\s-]\S*\s+"), (r"ansible-vault", r"encrypt_string\s+(?:--\S+\s+\S+\s+)*"), (r"redis-cli", r"(?i:auth|requirepass)\s+"),
    (r"sqlplus", r"[^\s/]+/"), (r"dscl", r"-passwd\s+\S+\s+(?:\S+\s+(?=[^\s|;&]))?"), (r"networksetup", r"-setairportnetwork\s+\S+\s+\S+\s+"),
    (r"defaults\s+write", r"\S*(?i:token|password|secret|api_?key)\S*\s+(?:-string\s+)?"), (r"kubectl", r"--from-literal[=\s][^\s=]+="),
    (r"heroku\s+config:set", r"[A-Z_][A-Z0-9_]*="), (r"(?:fly|flyctl)\s+secrets\s+set", r"[A-Z_][A-Z0-9_]*="), (r"vercel\s+env\s+add", r"\S+\s+(?!(?:production|preview|development)\b)"),
    (r"\S+", r"-password\s+"), (r"openssl\s+passwd", r"(?:-(?:\d|apr1|salt\s+\S+)\s+)+(?!-)"), (r"zip", r"-\w*P\s*"),
    (r"htpasswd", r"-\w*n\w*b\w*\s+(?:-\w+\s+)*[^\s-]\S*\s+"), (r"gh\s+secret\s+set", r"<<<\s*"), (r"(?:wrangler\s+secret|pass\s+insert|cryptsetup)", r"<<<\s*"),
))


def _joined(sh: _Shell) -> str:
    """규칙이 명령 하나를 끊긴 것으로 보지 않게, 길이는 그대로 두고 따옴표 안의 구분자와 줄 이어쓰기를 다른 글자로."""
    text = sh.text
    out = ["_" if c in "|;&\n" and sh.at[i] in "sd" else c for i, c in enumerate(text)]
    for m in re.finditer(r"\\\n", text):
        if m.start() in sh.escaped and sh.at[m.start()] != "s":
            out[m.start()] = out[m.start() + 1] = " "
    return "".join(out)


def _chunks(sh: _Shell):
    """따옴표 밖의 구분자를 넘지 않는 토막들."""
    start, text = 0, sh.text
    edges = {*sh.runs, *sh.runs.values()} if sh.whole else set()
    for i, c in enumerate(text):
        ends = c in _ENDS and i not in sh.escaped and sh.at[i] not in "sd" if sh.whole else c in _ENDS
        if ends or i in edges:
            if start < i:
                yield start, i
            start = i + 1 if ends else i
    if start < len(text):
        yield start, len(text)


def _shapes(text: str, a: int, b: int, aws=()):
    """이름 없이 모양만으로 비밀값인 것: 토큰, 주소 속 계정과 긴 키. aws: 다른 명령에 있는 이름까지 보고 찾은 자리."""
    from stoner import channels, incident
    yield from (span for span in aws if a <= span[0] < b)
    for rx in (channels._TOKEN_RE, *(rx for rx, _ in incident._TOKENS[:4])):
        for m in rx.finditer(text, a, b):
            yield m.span()
    for m in channels._URL_RE.finditer(text, a, b):
        if (at := m[2].rfind("@")) >= 0:
            yield m.start(2), m.start(2) + at
        for key in channels._URL_KEY_RE.finditer(text, m.start(3), m.end(3)) if m[3] else ():
            yield key.span()


@functools.lru_cache(maxsize=64)  # 한 요청에 여러 번 부름
def hide(command: str) -> Masked:
    n, sh = len(command), _Shell(command)
    gone, names = bytearray(n), set()
    unsure = False

    def cover(s: int, end: int, show=()) -> None:
        nonlocal unsure
        left = s
        for a, b in [*sorted(show), (end, end)]:
            if left < a:
                gone[left:a] = b"\1" * (a - left)
                unsure |= _RUNS.search(command, left, a) is not None
            left = max(left, b)

    joined = _joined(sh)
    for rx, kind in _rules():
        for source in (joined, command) if joined != command else (command,):
            pos = 0
            while m := rx.search(source, pos):
                s, e = m.end(1), m.end()
                pos = max(s, m.start() + 1)
                if s >= n or gone[s] or gone[s - 1]:
                    continue  # 이미 가린 낱말 안
                at, quote = sh.at[s], sh.quote[s]
                own = quote >= m.start(1) and quote in sh.close  # 값을 여는 따옴표가 이 값의 것
                opened = quote if own and quote < s else s
                empty = _EMPTY.search(source, m.start(), opened) is not None
                if sh.whole and empty and (not opened or sh.at[opened - 1] == "u"):
                    continue  # token= ./x 는 빈 값을 주고 ./x 를 실행함. 줄이 바뀌면 다음 명령
                if at != "s" and (_VAR.match(command, s) or _SCHEME.match(command, s) or _QUOTED_VAR.match(command, s)):
                    continue  # $변수는 값이 아님
                unsure |= empty or not sh.whole or at == "h" or kind == "word"
                if name := _NAME.search(command, max(m.start(), s - 80), s):
                    names.add(name[1])
                show: list = []
                if not sh.whole or at in "ch":
                    end = command.find("\n", s) if kind == "header" or at == "h" else e
                    end = n if end < 0 else end
                elif own:
                    end = sh.quoted(s if quote < s else s + 1, sh.close[quote], show)
                    if quote == s or end + 1 < n and command[end + 1] not in _ENDS and sh.quote[end + 1] in (-1, end + 1) and kind != "exact":
                        end = sh.word(end + 1, show, n)
                elif at == "u":
                    if command[s] == "(" and s in sh.parens:  # 배열 token=(값 값)
                        end, unsure = sh.parens[s], True
                    else:
                        end = sh.word(s, show, e if kind == "exact" else n)
                elif kind == "header" and quote in sh.close:
                    end = sh.quoted(s, sh.close[quote], show)
                else:  # 더 큰 따옴표 안의 값
                    end = e
                    if at in "sd" and quote in sh.close and kind != "exact" and re.fullmatch(r"[\w.:/-]*\W{0,3}", command[quote + 1:s]):
                        # "이름=값" 이 인자 하나: 닫는 따옴표까지 값. ssh 호스트 "이름=값 명령" 은 값 뒤가 명령
                        before = command[max(command.rfind(c, 0, quote) for c in "|;&\n(`") + 1:quote]
                        if not _TAKES_COMMAND.fullmatch(before) or re.search(r"(?:^|\s)-[eo]\s*$", before) \
                                or command[s] == "\\" or "\\ " in command[s:sh.close[quote]]:  # 값이 \"aa bb\" 나 aa\ bb
                            end = sh.close[quote]
                            unsure |= re.search(r"\s", command[e:end]) is not None  # 명령일 수도 있음
                    if at in "sd" and end == e and kind != "exact":
                        end = _MORE.match(command, e).end()
                    while end < n and command[end] in "\"'" and command[end - 1] == "\\" and end not in sh.escaped:  # 작은따옴표 속 JSON 의 \"
                        end = _GO.match(command, end + 1).end()
                    while end < n and end in sh.escaped and end - 1 in sh.escaped and command[end - 1] == "\\":  # 값 속의 \"
                        end = _GO.match(command, end + 1).end()
                    if command[s - 1] in "\"'" and (near := command.find(command[s - 1], s, max(sh.close.get(quote, e), e))) >= 0:
                        end = max(end, near)
                    sh.quoted(s, end, show)
                cover(s, max(end, s), show)
    for m in _KEY_BLOCK.finditer(command):
        cover(*m.span())
        unsure = True
    from stoner import incident
    aws = incident.aws_secrets(command)
    for a, b in _chunks(sh):
        for s, e in _shapes(command, a, b, aws):
            # 이름=·주소 뒤가 아니면 토큰처럼 생긴 프로그램 이름일 수 있음 (sudo ./sk-deploy-production)
            unsure |= not re.search(r"[=:]", command[a:s])
            if name := _NAME.search(command, max(a, s - 80), s):
                names.add(name[1])
            cover(s, e)
    for value in {command[s:e] for s, e in _spans(gone)}:  # 가린 값이 다른 곳에 또 있으면 거기도
        if len(value) >= 6 and not re.fullmatch(r"[a-z]+|[A-Z]+|\W+", value):  # postgres 같은 낱말은 이미지·DB 이름일 수 있음
            for m in re.finditer(r"(?<!\w)" + re.escape(value) + r"(?!\w)", command):
                if not gone[m.start()]:
                    gone[m.start():m.end()] = b"\1" * len(value)
                    unsure = True
    out, values, i = [], [], 0
    while i < n:
        j = i
        while j < n and gone[j] == gone[i]:
            j += 1
        out.append(HIDE if gone[i] else command[i:j])
        if gone[i]:
            values.append(command[i:j])
        i = j
    if values and not unsure:
        unsure = (_INTO.search(command) is not None or any(sh.at[m.start()] != "s" for m in _PARAMS.finditer(command))
                  or any(sh.at[m.start(1)] != "s" for m in _COMMAND.finditer(command))
                  or bool(names) and _reused(command, names))
    return Masked("".join(out), len(values), unsure, tuple(values))


def _spans(gone: bytearray):
    for m in re.finditer(rb"\x01+", bytes(gone)):
        yield m.span()


def _reused(command: str, names: set) -> bool:
    """가린 값을 담은 변수가 다시 나옴. 어떻게 쓰이면 실행되는지는 다 셀 수 없어, 실행하지 않는 것이 분명한 자리만 뺌."""
    for m in re.finditer(r"\$\{?[=~^!#]*(\w+)", command):
        if m[1] in names and not _CARRIES.match(command, max(command.rfind(c, 0, m.start()) for c in "|;&\n(`") + 1):
            return True
    return False


_KEY_BLOCK_IN_TEXT = re.compile("()" + _KEY_BLOCK.pattern, re.S)
# 셸이 아닌 도구의 입력 (JSON·주소). 키 이름으로 값 전체를 가림
_DATA = (
    re.compile(r"""((?i:"[^"\\]{0,60}(?:password|passwd|passphrase|pwd|[_-]pass|secret|token|credentials?|cookie|authorization|api[_-]?key|access[_-]?key"""
               r"""|private[_-]?key|x-[\w-]{0,40}key|[_-]key|auth)"\s*:\s*|"(?:pass|pw)"\s*:\s*))(?:"(?:[^"\\]|\\.)*(?:"|\\?$)|\d+|\[[^\]]*(?:\]|$)|\{[^}]*(?:\}|$))"""),
    # 글 안의 따옴표: "export TOKEN=\"값\""
    re.compile(r"((?i:[\w-]{0,40}(?:password|passwd|passphrase|pwd|secret|token|api_?key))\s*[=:]\s*\\[\"'])[^\"'\\]+"),
    _KEY_BLOCK_IN_TEXT,
    re.compile(r"(?i)((?<![\w-])(?:(?:proxy-)?authorization|(?:set-)?cookie|x-(?:[\w-]{0,40}-)?(?:key|token|secret|auth))\s*:\s*)(?![\"\s])[^\"\n]+"),
    re.compile(r"((?i:[?&](?:key|sig|signature|code|[a-z_]*(?:api_?key|token|secret|password))=))[^\s&'\"]+"),
    re.compile(r"((?<![\w$])(?:[A-Z0-9]+_)+KEY=)[^\s\"\\]+"),
)


def hide_data(text: str) -> Masked:
    """셸로 읽지 않는 도구의 요청 글. 무엇이 실행되는지 모르므로 가린 곳이 있으면 늘 unsure."""
    from stoner import incident
    out = text
    for rx in _DATA:
        out = rx.sub(lambda m: m[1] + HIDE, out)
    out = incident.scrub_credentials(out)
    return Masked(out, max(1, out.count(HIDE) - text.count(HIDE)) if out != text else 0, out != text)
