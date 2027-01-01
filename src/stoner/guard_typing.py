"""다른 탭에 키를 넣는 명령 찾기 (Top 버튼 승인이 켜진 동안 guard.typing_refusal 이 거부).

글자가 아니라 실제로 실행되는 자리만 봄: cmux·tmux·herdr·screen·orca 가 명령 이름이고(sudo·env·nohup 같은 앞말 뒤, `$(…)`·
`bash -c '…'`·`eval`·trap·셸에 넣는 heredoc 안 포함) 그 하위 명령이 키 넣기일 때. 그래서 가지·파일 이름(`fix/cmux-send-key`),
검색어, 파일로 쓰는 heredoc 은 걸리지 않음. 명령 자르기는 guard_broadkill 과 같은 것을 씀.
모르는 프로그램(`./wrap cmux send a`)은 뒤 낱말도 봄 (echo·git 처럼 인자가 데이터인 guard._DATA_COMMANDS 는 아님).
해석하지 못하면 거부 쪽: 못 자르는 글·모르는 글을 셸에 넣는 명령은 글자(guard._TERM_INPUT)로 보고, 하위 명령이 값을 모르는
변수·치환이거나 변수를 너무 많이 펼쳐야 하면 키 넣기로 봄 (같은 글의 대입·배열·for 목록·`sh -c` 인자로 값을 알면 그 값으로).
못 막는 것: 스크립트 파일·인터프리터 코드(python -c) 안, 명령을 글로 받아 대신 실행하는 프로그램(git rebase --exec·ssh·make),
alias, 인코딩으로 감춘 이름. 실수를 막는 것이지 보안 경계가 아님."""
import fnmatch
import itertools
import re

from stoner import guard, guard_broadkill, shellscan

PROGRAMS = frozenset({"cmux", "tmux", "herdr", "screen", "orca"})  # Rust hook 의 TERMINALS 와 같음
MAX_DEPTH = 4
_QUOTES = str.maketrans("", "", "\\'\"")
_RUNNERS = frozenset({"setsid", "script", "parallel", "watch", "flock", "su", "entr"})  # 한 낱말로 준 글을 셸 명령으로 실행
_VAR = re.compile(r"\$(?:(\w+|[@*])|\{(\w+|[@*])(?:\[[^\]]*\])?\})")
_DEFAULT = re.compile(r"\$\{\w+:?[-=+](.*)\}", re.S)  # ${C:-cmux}
_BRACES = re.compile(r"\{([^{}]*,[^{}]*)\}")
MAX_VARIANTS = 64
MAX_EXPANSIONS = 2000  # 명령 하나에서 변수를 펼치는 횟수, 넘으면 거부. 실제 기록의 명령은 70번 아래
# 값을 모르는 낱말의 앞부분이 이것으로 이어질 수 없으면(file://$x) 키 넣기가 아님
_VERBS = ("send", "paste", "rpc", "pane", "agent", "terminal", "pipe-pane", "prompt", "run", "__tmux-compat")
# 하위 명령 앞 옵션: (값을 받는 것, 값이 없는 것). 어느 쪽도 아니면 다음 낱말을 값으로도 하위 명령으로도 봄
_OPTIONS = {
    "cmux": ({"--socket", "--password", "--id-format"}, {"--json", "--help", "-h", "--version", "-v"}),
    "tmux": ({"-L", "-S", "-f", "-c", "-T"}, {"-2", "-C", "-CC", "-D", "-l", "-N", "-u", "-U", "-v", "-V"}),
    "herdr": ({"--session", "--machine", "--remote", "--remote-keybindings"}, {"--handoff", "--json"}),
    "orca": (set(), {"--json"}),
}
_CMUX = re.compile(r"send(?:-.*)?|paste(?:-buffer)?|rpc")  # rpc 는 메서드 이름이 늘어날 수 있어 모두
_HERDR = {"agent": re.compile(r"prompt|send(?:-.*)?"), "pane": re.compile(r"send(?:-.*)?|run")}
# tmux 는 명령 앞부분만 적어도 됨 (pasteb·send-k)
_TMUX = re.compile(r"send(?:-k[a-z]*)?|pa(?:s(?:te?)?)?(?:-?b[a-z]*)?")
_TMUX_PIPE = re.compile(r"pi(?:pe?)?(?:-?p[a-z]*)?")  # -I 일 때만 입력
# 인자로 받은 셸·tmux 명령을 실행하는 tmux 명령
_TMUX_RUNS = re.compile(r"run.*|if.*|bind.*|new.*|neww|split.*|respawn.*|set-h.*|confirm.*|command-p.*|display-p.*|popup|pipe.*")


class _TooMany(Exception):
    pass


class _Work:
    """판정하는 동안 이미 본 글(done)과, 글 하나에서 펼친 횟수."""

    def __init__(self, done: set) -> None:
        self.done = done
        self.expansions = 0

    def expand(self, n: int = 1) -> None:
        self.expansions += n
        if self.expansions > MAX_EXPANSIONS:
            raise _TooMany


def mentions(command) -> bool:
    """판정할 만한 명령인지 (넓게). Rust hook 의 names_terminal 과 같음."""
    plain = command.replace("\\\n", "").translate(_QUOTES).lower()
    return any(name in plain for name in PROGRAMS)


def find(command) -> str | None:
    """키를 넣는 명령이 있으면 그 이름 (거부 문구에 씀)."""
    if not isinstance(command, str):
        return None
    # 셸은 줄 끝의 \ 를 이어 붙이지만 작은따옴표·따옴표 친 heredoc 안에서는 아님 → 원문과 이어 붙인 글을 모두 봄
    done: set = set()
    try:
        return next((hit for text in dict.fromkeys((command, command.replace("\\\n", ""))) if (hit := _find(text, 0, {}, _Work(done)))), None)
    except _TooMany:  # 서로를 값으로 갖는 변수들: hook 제한 시간을 넘기기 전에 멈춤. 해석하지 못했으므로 거부
        plain = command.replace("\\\n", "").translate(_QUOTES).lower()
        return _by_letters(command) or f"{next(p for p in sorted(PROGRAMS) if p in plain)} $…"


def _by_letters(command: str) -> str | None:
    text = command.replace("\\\n", "")
    m = guard._TERM_INPUT.search(text) or guard._TERM_INPUT.search(text.translate(_QUOTES))
    return m.group(0).strip()[:120] if m else None


def _find(command: str, depth: int, known: dict, work: _Work) -> str | None:
    """known: 변수 이름 → 바깥에서 넣은 값들. 글은 str, 배열은 낱말의 tuple (X='cmux send a'; eval "$X").
    X="$X a" 가 되풀이될 때 같은 (글, 변수 값)을 거듭 보지 않게 work 에 적음."""
    if not mentions(command) and not (known and "$" in command):
        return None
    if (key := (command, frozenset((name, tuple(values)) for name, values in known.items()))) in work.done:
        return None
    work.done.add(key)
    if depth > MAX_DEPTH:
        return _by_letters(command)
    try:
        simples, subs = shellscan.lex(command)
        nested = guard._nested_scripts(command)
    except (shellscan.Unparsed, RecursionError):
        return _by_letters(command)
    if nested is None and (hit := _by_letters(command)):
        return hit
    inner = [*subs, *(nested or [])]
    pairs = guard_broadkill._with_subs(simples, subs)
    lines = [_braces(guard_broadkill._words(s)) for s in simples]
    known = _values(lines, [mine for _, mine in pairs], known, work)
    try:  # "${X:-$(cmux send a)}": 자르기는 ${…} 를 통째로 변수로 봄
        inner += [x for words in lines for w in words for v in w.vars if v.startswith("${") for x in shellscan._subs_in(v)]
    except shellscan.Unparsed:
        if hit := _by_letters(command):
            return hit
    for (s, mine), words in zip(pairs, lines, strict=True):
        if len(words) > 2 and words[0].value == "function":  # function f { cmux …; }
            words = words[2:]
        if hit := _judge(words, s.heredocs, mine, lines, known, inner, command, depth, work, frozenset()):
            return hit
    return next((hit for text in dict.fromkeys(inner) if text != command and (hit := _find(text, depth + 1, known, work))), None)


def _judge(words: list, heredocs: list, mine: list, lines: list, known: dict, inner: list, command: str, depth: int,
           work: _Work, opened: frozenset) -> str | None:
    """단순 명령 하나(낱말 목록)를 판정. 더 볼 셸 글은 inner 에 더함. mine: 이 명령에 든 치환들, opened: 펼치는 중인 변수."""
    k = guard_broadkill._program(words, PROGRAMS)
    if k is None:
        inner += _env_split(words)
        return None
    head, args = words[k], words[k + 1:]
    name = shellscan._name(head).lower()
    if name in PROGRAMS:
        if hit := _typed_any(name, args, known, work):
            return hit
        if not args and any(shellscan._name(w) == "xargs" for w in words[:k]):  # 하위 명령을 입력에서 받음
            return f"xargs {name}"
        inner += _runs(name, args)
    elif "$" in name or head.glob or _DEFAULT.fullmatch(head.value):  # 이름이 변수·치환
        if name in ("$@", "$*", "${@}", "${*}") and (hit := next(filter(None, map(_anywhere, lines)), None)):
            return hit  # 함수가 받은 낱말을 실행: 부르는 쪽 낱말에서 찾음
        if head.value == "$()":  # eval "$(echo cmux send a)"
            for text in mine:
                if (out := _output(text)) is None and (hit := _by_letters(text)):
                    return hit
                inner.append(out or "")
        m, var = _DEFAULT.fullmatch(head.value), _VAR.fullmatch(head.value)
        values = [m[1]] if m else known.get(var[1] or var[2], []) if var else []
        if values and head.value not in opened and len(opened) < MAX_DEPTH:
            # 값을 낱말로 펼쳐 같은 판정 (글로 이으면 인자의 따옴표가 사라져 글 속 낱말이 명령으로 보임)
            work.expand(len(values))
            inner += [v for v in values if isinstance(v, str)]  # eval "$X" 의 X='ls; cmux send a'
            return next((hit for v in values if (hit := _judge(
                [*words[:k], *map(shellscan.Word, _split(v)), *args], heredocs, [], lines, known, inner, command, depth,
                work, opened | {head.value}))), None)
        # 값을 모름: 인자가 글자 그대로 키 넣기이고, 이 글에 그 프로그램 이름이 낱말로 있을 때만
        seen = " ".join([command, *(x for v in itertools.chain(*known.values()) for x in _split(v))]).lower()
        return next((hit for p in sorted(PROGRAMS) if re.search(rf"(?<![\w-]){p}(?![\w-])", seen)
                     and (hit := _typed_any(p, args, known, work, sure=True))), None)
    elif name == "trap" and args:
        inner.append(args[0].value)
    elif name in guard._SHELLS or name in ("source", "."):
        if hit := _script_with_args(args, depth, known, work):
            return hit
        inner += [h if isinstance(h, str) else getattr(h, "value", "") for h in heredocs]
    elif name not in guard._DATA_COMMANDS:
        if hit := _anywhere(args):
            return hit
        if name in _RUNNERS:
            inner += [w.value for w in args if " " in w.value]
    return None


def _split(value) -> list[str]:
    """변수 값이 되는 낱말들: 글은 빈칸으로 나누고, 배열(tuple)은 낱말 그대로."""
    return value.split() if isinstance(value, str) else list(value)


def _braces(words: list) -> list:
    """따옴표 밖의 {a,b} 를 펼침: cmux {send,a}."""
    out = []
    for w in words:
        texts = [w.value]
        while w.glob and not w.assign and len(texts) <= MAX_VARIANTS and (n := next((n for n, t in enumerate(texts) if _BRACES.search(t)), None)) is not None:
            m = _BRACES.search(texts[n])
            texts[n:n + 1] = [texts[n][:m.start()] + part + texts[n][m.end():] for part in m[1].split(",")]
        out += [w] if texts == [w.value] else [shellscan.Word(t, w.quoted, w.vars) for t in texts if t]
    return out


def _array(text: str, known: dict, work: _Work) -> tuple:
    """배열 대입 괄호 안의 낱말들. 값을 아는 변수는 펼침: A=("$C" send a)."""
    try:
        words = [w for s in shellscan.lex(text)[0] for w in _braces(guard_broadkill._words(s))]
    except (shellscan.Unparsed, RecursionError):
        return tuple(text.split())
    out = []
    for w in words:
        texts = _texts(w.value, known)
        values = _split(texts[0]) if texts and len(texts) == 1 else [w.value]
        if texts:
            work.expand(len(values))  # A+=("${A[@]}") 는 되풀이할 때마다 두 배
        out += values
    return tuple(out)


def _output(command: str) -> str | None:
    """치환 안의 명령이 내는 글: echo·printf 의 인자, `cat <<E` 의 본문. 다른 명령이면 모름(None)."""
    try:
        simples, subs = shellscan.lex(command)
    except (shellscan.Unparsed, RecursionError):
        return None
    if len(simples) != 1 or subs or not (words := guard_broadkill._words(simples[0])):
        return None
    if len(words) == 1 and shellscan._name(words[0]) == "cat" and len(simples[0].heredocs) == 1:
        return simples[0].heredocs[0]
    return guard._produced([w.value for w in words])


def _script_with_args(args: list, depth: int, known: dict, work: _Work) -> str | None:
    """bash -c '"$@"' _ cmux send a: 글 뒤의 낱말이 $0·$1… 이 됨."""
    k = next((k for k, w in enumerate(args) if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", w.value)), None)
    rest = [w for w in args[k + 1:] if w.value[:1] not in ("-", "+")] if k is not None else []
    if not rest:
        return None
    given = [" ".join(_split(t[0])) if (t := _texts(w.value, known)) else w.value for w in rest[1:]]
    numbered = {str(n): [value] for n, value in enumerate(given)}
    return _find(rest[0].value, depth + 1, {**known, **numbered, "@": [tuple(given[1:])], "*": [tuple(given[1:])]}, work)


def _values(lines: list, subs: list, known: dict, work: _Work) -> dict:
    """변수 이름 → 넣은 글들: 앞의 대입(배열 포함), `for x in a b`, `set -- a b`. subs: 명령마다 든 치환들."""
    out = {name: list(texts) for name, texts in known.items()}
    for words, mine in zip(lines, subs, strict=True):
        for w in words:
            if w.assign:
                name, _, text = w.value.partition("=")
                if w.array:
                    text = _array(w.array, out, work)
                elif text == "$()" and len(mine) == 1:
                    text = _output(mine[0]) or text
                elif m := _DEFAULT.fullmatch(text):  # C=${C:-cmux}
                    text = m[1]
                if name.endswith("+"):  # A+=(send a): 앞의 값에 이어 붙임
                    name = name[:-1]
                    out[name] = [t + text if isinstance(t, str) and isinstance(text, str) else (*_split(t), *_split(text))
                                 for t in out.get(name, [""])][:MAX_VARIANTS]
                else:
                    out.setdefault(name, []).append(text)
        if len(words) > 2 and words[0].value == "set" and words[1].value == "--":
            given = [w.value for w in words[2:]]
            out.update({str(n): [value] for n, value in enumerate(given, 1)} | {"@": [tuple(given)], "*": [tuple(given)]})
        if len(words) > 2 and words[0].value == "for" and words[2].value == "in":
            out.setdefault(words[1].value, []).extend(w.value for w in words[3:])
    return out


def _texts(value: str, known: dict) -> list | None:
    """낱말 전체가 변수일 때 그 값들. 하나라도 모르면 None."""
    m = _VAR.fullmatch(value)
    texts = known.get(m[1] or m[2]) if m else None
    return texts if texts and not any("$" in x for t in texts for x in (t if isinstance(t, tuple) else [t])) else None


def _typed_any(name: str, args: list, known: dict, work: _Work, sure: bool = False) -> str | None:
    """값을 아는 변수를 펼쳐 본 _typed. sure: 값을 모르는 낱말은 키 넣기로 보지 않음."""
    names = list(dict.fromkeys(w.value for w in args if _texts(w.value, known)))
    variants = list(itertools.islice(itertools.product(*(_texts(n, known) for n in names)), MAX_VARIANTS + 1))
    if len(variants) > MAX_VARIANTS:
        names, variants = [], [()]
    if names:
        work.expand(len(variants))
    for texts in variants:
        value = dict(zip(names, texts, strict=True))
        words = [x for w in args for x in ([shellscan.Word(t) for t in _split(value[w.value])] if w.value in value else [w])]
        if (hit := _typed(name, words)) and not (sure and "$" in hit):
            return hit
    return None


def _unknown(value: str) -> bool:
    """값을 모르는 낱말이 키 넣기 명령이 될 수 있는지 (file://$x·$dir/a 는 아님)."""
    head, dollar, _ = value.partition("$")
    return bool(dollar) and "/" not in re.sub(r"\$\{[^}]*\}", "$", value) and any(v.startswith(head) for v in _VERBS)


def _open(w) -> bool:
    """하위 명령 자리의 낱말이 키 넣기 명령으로 펼쳐질 수 있는지 (변수·치환, s[e]nd)."""
    return _unknown(w.value) or w.glob and any(fnmatch.fnmatchcase(v, w.value) for v in _VERBS)


def _env_split(words: list) -> list[str]:
    """env -S 'cmux send a': 한 낱말로 준 명령."""
    for i, w in enumerate(words):
        for flag in ("--split-string=", "--split-string", "-S"):
            if w.value.startswith(flag):
                return [" ".join([w.value[len(flag):], *(x.value for x in words[i + 1:])])]
    return []


def _anywhere(words: list) -> str | None:
    return next((hit for i, w in enumerate(words) if (name := shellscan._name(w).lower()) in PROGRAMS
                 and (hit := _typed(name, words[i + 1:]))), None)


def _runs(name: str, args: list) -> list[str]:
    """탭을 열며 실행할 셸 명령 (--command '…')."""
    values = [w.value for w in args]
    if name == "tmux":
        return [v for v in values if " " in v] if any(map(_TMUX_RUNS.fullmatch, values)) else []
    return [v.partition("=")[2] or "".join(values[i + 1:i + 2]) for i, v in enumerate(values) if v.partition("=")[0] == "--command"]


def _subcommands(name: str, args: list) -> list[int]:
    """하위 명령일 수 있는 낱말의 위치."""
    valued, plain = _OPTIONS[name]
    found, k, unsure = [], 0, False
    while k < len(args):
        value = args[k].value
        if value.startswith("-") and len(value) > 1:
            unsure = False
            if value in valued:
                k += 1
            elif value not in plain and "=" not in value:
                unsure = True
        elif unsure:  # 모르는 옵션의 값이거나 하위 명령
            unsure = False
            if "$" not in value:
                found.append(k)
        else:
            return [*found, k]
        k += 1
    return found


def _typed(name: str, args: list) -> str | None:
    """이 프로그램의 이 인자가 키 넣기면 그 명령 이름."""
    if name == "screen":  # screen -S x -X stuff a
        values = [w.value for w in args]
        return next((f"screen -X {b}" for a, b in zip(values, values[1:], strict=False)
                     if re.fullmatch(r"-[a-zA-Z]*X", a) and (b.lower() in ("stuff", "paste") or "$" in b)), None)
    if name == "tmux":
        return _tmux(args)
    for k in _subcommands(name, args):
        sub, rest = args[k].value.lower(), args[k + 1:]
        if _open(args[k]):
            return f"{name} {sub}"
        if name == "cmux":
            if sub == "__tmux-compat" and (hit := _tmux(rest)):
                return f"cmux {sub} {hit}"
            if _CMUX.fullmatch(sub):
                return f"cmux {sub}"
            continue
        verbs = _HERDR.get(sub) if name == "herdr" else re.compile("send") if sub == "terminal" else None
        verb = next((w.value.lower() for w in rest if not w.value.startswith("-")), "")
        if verbs and (_unknown(verb) or verbs.fullmatch(verb)):
            return f"{name} {sub} {verb}"
    return None


def _tmux(args: list) -> str | None:
    lines: list[list] = [[]]  # tmux a \; b: 명령 여러 개
    for w in args:
        if w.value.endswith(";") and not w.value.endswith("\\;"):
            if w.value != ";":
                lines[-1].append(shellscan.Word(w.value[:-1]))
            lines.append([])
        else:
            lines[-1].append(w)
    for n, line in enumerate(lines):
        for k in _subcommands("tmux", line) if n == 0 else range(min(1, len(line))):
            sub, values = line[k].value.lower(), [w.value for w in line[k + 1:]]
            if _open(line[k]) or _TMUX.fullmatch(sub) or (
                    _TMUX_PIPE.fullmatch(sub) and any(re.fullmatch(r"-[a-zA-Z]*I[a-zA-Z]*", v) for v in values)):
                return f"tmux {sub}"
            if _TMUX_RUNS.fullmatch(sub):  # bind x send-keys a · if-shell true 'send-keys a'
                for v in values:
                    first = (v.split() or [""])[0].lower()
                    if re.fullmatch(r"send(?:-k[a-z]*)?|paste-?b[a-z]*", first):
                        return f"tmux {sub} … {first}"
    return None
