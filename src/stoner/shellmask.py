"""셸 명령에서 비밀값 글자만 가림: 가린 값 뒤에 이어지는 명령(| ; && 줄바꿈 $(…) 백틱 리다이렉트)은 보이게.

incident.scrub_credentials 는 글(보고서·메시지)용이라 token=x|./deploy.sh 를 token=[가림] 으로 만듦 → 휴대폰에서 허용하는 사람이
무엇이 실행되는지 못 봄. 여기서는 셸처럼 읽어 값이 어디서 끝나는지 정함. 어떤 것이 비밀값인지는 incident·runask 의 규칙 그대로.
- 따옴표 밖: 값은 그 낱말의 끝까지. 큰따옴표 안의 $(…)·백틱은 실행되므로 보임.
- 어디서 끝나는지 확실하지 않으면(더 큰 따옴표 안·heredoc·짝이 안 맞음) 넓게 가리고, 가린 글에 실행될 만한 글자가 있으면 unsure.
비밀값이 보이는 쪽과 덜 보이는 쪽 중 고를 때는 늘 덜 보이는 쪽. 보이는 것만으로 허용하지 않게 막는 것은 부르는 쪽(hiddenask) 몫."""
import re
from dataclasses import dataclass

HIDE = "[가림]"
_ENDS = " \t\r\n|;&<>()"
_RUNS = re.compile(r"[|;&<>`\s(]|\$\(")
# "{\"password\":\"값\"}" 처럼 역슬래시가 붙은 따옴표. incident 의 규칙은 못 잡음
_ESCAPED = re.compile(r"(?i)((?<![a-z0-9])(?:[\w-]*(?:key|password|passwd|pwd|secret|token)|authorization|auth)\\[\"']\s*[=:]\s*\\[\"'])"
                      r"[^\"'\\\n]+")
_EMPTY = re.compile(r"\w=\s+$|(?<!\\)\n\s*$")
_HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)([^\s'\"<>|;&()]+)\1")


@dataclass(frozen=True)
class Masked:
    text: str
    hidden: int = 0       # 가린 곳 수
    unsure: bool = False  # 가린 자리에 실행되는 글자가 있을 수 있음


class _Shell:
    """글자마다 어디에 있는지: u 따옴표 밖 · s 작은따옴표 · d 큰따옴표 · c 주석 · h heredoc 본문."""

    def __init__(self, text: str):
        n = len(text)
        self.text, self.at, self.quote = text, ["u"] * n, [-1] * n
        self.escaped, self.close, self.runs, self.parens = set(), {}, {}, {}
        run_ends = set()  # $(…)·백틱 바로 뒤의 # 은 주석이 아니라 같은 낱말
        stack, docs, i = [("u", -1)], [], 0   # (종류, 여는 자리). 종류: u ( ` " ' $
        while i < n:
            c, (kind, start) = text[i], stack[-1]
            if kind in "'\"$" and start >= 0:
                self.at[i], self.quote[i] = "d" if kind == '"' else "s", start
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
            if kind == "$" or kind == '"':
                if c == ("'" if kind == "$" else '"'):
                    self.close[start] = i
                    stack.pop()
                    i += 1
                    continue
                if kind == "$":
                    i += 1
                    continue
            if text.startswith("$(", i):
                stack.append(("(", i))
                i += 2
                continue
            if c == "`":
                if kind == "`":
                    self.runs[start] = i + 1
                    run_ends.add(i + 1)
                    stack.pop()
                else:
                    stack.append(("`", i))
                i += 1
                continue
            if kind == '"':
                i += 1
                continue
            if c in "'\"":
                dollar = c == "'" and i and text[i - 1] == "$" and i - 1 not in self.escaped
                stack.append(("$" if dollar else c, i))
                self.at[i], self.quote[i] = "d" if c == '"' else "s", i
            elif c == "(":
                stack.append(("p", i))
            elif c == ")" and kind in "(p":
                (self.runs if kind == "(" else self.parens)[start] = i + 1
                if kind == "(":
                    run_ends.add(i + 1)
                stack.pop()
            elif c == "#" and (not i or text[i - 1] in _ENDS and i - 1 not in self.escaped and i not in run_ends):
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
        self.whole = len(stack) == 1 and not docs

    def _bodies(self, i: int, words: list) -> int:
        for word in words:
            end = re.compile(r"^\t*" + re.escape(word) + r"[ \t]*$", re.M).search(self.text, i) if word else None
            stop = end.end() if end else len(self.text)
            self.at[i:stop] = "h" * (stop - i)
            i = min(stop + 1, len(self.text))
        return i

    def word(self, i: int, show: list) -> int:
        """따옴표 밖 i 에서 시작하는 낱말의 끝. 그 안에서 실행되는 곳은 show 에."""
        n = len(self.text)
        while i < n and (i in self.escaped or self.text[i] not in _ENDS):
            if i in self.runs:
                show.append((i, self.runs[i]))
                i = self.runs[i]
            elif i in self.close:
                i = self.quoted(i + 1, self.close[i], show)
            else:
                i += 1
        return i

    def quoted(self, i: int, end: int, show: list) -> int:
        while i < end:
            if self.at[i] == "d" and i in self.runs and i not in self.escaped:
                show.append((i, self.runs[i]))
                i = self.runs[i]
            else:
                i += 1
        return end + 1


def _rules():
    from stoner import incident, runask
    # 뒤에 이어질 글(@호스트, --password-stdin)로 값의 끝이 정해진 규칙은 그 끝을 지킴
    return [(rx, "(?=" in rx.pattern[-60:]) for rx in (incident._TOKENS[-1][0], *(rx for rx, _ in incident._ARGS), _ESCAPED,
                                                              *(rx for rx, _ in runask._KO_SECRETS))]


def hide(command: str) -> Masked:
    from stoner import incident
    from stoner.channels import redact
    sh = _Shell(command)
    spans, shown, unsure = [], [], False
    for rx, exact in _rules():
        pos = 0
        while m := rx.search(command, pos):
            s, e = m.end(1), m.end()
            pos = max(s, m.start() + 1)
            first = s - 1 if s < len(command) and sh.quote[s] == s - 1 else s  # 값을 여는 따옴표까지
            empty = _EMPTY.search(command, m.start(), first) is not None
            if empty and sh.whole and sh.at[first - 1] == "u":
                continue  # token= ./x 는 빈 값을 주고 ./x 를 실행함. 줄이 바뀌면 다음 명령
            show: list = []
            quote = sh.quote[s] if s < len(command) else -1
            if not sh.whole or sh.at[s] in "ch":
                end, sure = e, sh.whole and sh.at[s] == "c"
            elif quote >= m.start() and quote in sh.close:  # 값의 따옴표: 닫힐 때까지, 이어 붙은 글자도
                end = sh.quoted(s if quote < s else s + 1, sh.close[quote], show)
                closed = end - 1
                more = end < len(command) and sh.at[end] != "d" and command[end] not in _ENDS and not exact
                end = sh.word(end, show) if more else closed if quote < s else end
                sure = False
            elif sh.at[s] == "u":
                if command[s] == "(" and s in sh.parens:  # 배열 token=(값 값)
                    end, sure = sh.parens[s], False
                else:
                    end, sure = min(e, sh.word(s, show)) if exact else sh.word(s, show), True
            else:  # 더 큰 따옴표 안의 값: 그 안을 다시 셸이 읽는지 모름
                end, sure = e, False
                if command[s - 1] in "\"'" and (near := command.find(command[s - 1], s, max(sh.close.get(quote, e), e))) >= 0:
                    end = max(e, near)
                sh.quoted(s, end, show)
            end = max(end, s)
            spans.append((s, end))
            shown += show
            left, literal = s, []
            for a, b in sorted(show):
                literal.append(command[left:a])
                left = max(left, b)
            literal.append(command[left:end])
            unsure |= not sure and (empty or not sh.whole or any(_RUNS.search(part) for part in literal))
    keep = [False] * len(command)
    for s, e in spans:
        keep[s:e] = [True] * (e - s)
    # 실행되는 곳은 보이되, 그 안에서 따로 잡힌 비밀값은 그대로 가림
    for a, b in shown:
        inner = [(s, e) for s, e in spans if a < s]
        keep[a:b] = [any(s <= i < e for s, e in inner) for i in range(a, b)]
    out, hidden, i = [], 0, 0
    while i < len(command):
        if keep[i]:
            out.append(HIDE)
            hidden += 1
            while i < len(command) and keep[i]:
                i += 1
        else:
            out.append(command[i])
            i += 1
    text = "".join(out)
    before = text.count("가림]")
    text = redact(text)
    for rx, rep in incident._TOKENS[:-1]:
        text = rx.sub(rep, text)
    return Masked(text, hidden + text.count("가림]") - before, unsure)
