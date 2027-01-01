"""다른 탭에 키를 넣는 명령 찾기 (Top 버튼 승인이 켜진 동안 guard.typing_refusal 이 거부).

글자가 아니라 실제로 실행되는 자리만 봄: cmux·tmux·herdr·screen·orca 가 명령 이름이고(sudo·env·nohup 같은 앞말 뒤, `$(…)`·
`bash -c '…'`·`eval`·trap·셸에 넣는 heredoc 안 포함) 그 하위 명령이 키 넣기일 때. 그래서 가지·파일 이름(`fix/cmux-send-key`),
검색어, 파일로 쓰는 heredoc 은 걸리지 않음. 명령 자르기는 guard_broadkill 과 같은 것을 씀.
모르는 프로그램(`./wrap cmux send a`)은 뒤 낱말도 봄 (echo·git 처럼 인자가 데이터인 guard._DATA_COMMANDS 는 아님).
해석하지 못하면 거부 쪽: 못 자르는 글·모르는 글을 셸에 넣는 명령은 글자(guard._TERM_INPUT)로 보고, 하위 명령이 값을 모르는
변수·치환이면 키 넣기로 봄 (같은 글의 대입·for 목록으로 값을 알면 그 값으로).
못 막는 것: 스크립트 파일·인터프리터 코드 안, alias, 인코딩으로 감춘 이름, 다른 기계(ssh) 안."""
import itertools
import re

from stoner import guard, guard_broadkill, shellscan

PROGRAMS = frozenset({"cmux", "tmux", "herdr", "screen", "orca"})  # Rust hook 의 TERMINALS 와 같음
MAX_DEPTH = 4
_QUOTES = str.maketrans("", "", "\\'\"")
_RUNNERS = frozenset({"setsid", "script", "parallel", "watch", "flock", "su", "entr"})  # 한 낱말로 준 글을 셸 명령으로 실행
_VAR = re.compile(r"\$\{?(\w+)\}?")
MAX_VARIANTS = 64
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


def mentions(command) -> bool:
    """판정할 만한 명령인지 (넓게). Rust hook 의 names_terminal 과 같음."""
    plain = command.replace("\\\n", "").translate(_QUOTES).lower()
    return any(name in plain for name in PROGRAMS)


def find(command) -> str | None:
    """키를 넣는 명령이 있으면 그 이름 (거부 문구에 씀)."""
    if not isinstance(command, str):
        return None
    # 셸은 줄 끝의 \ 를 이어 붙이지만 작은따옴표·따옴표 친 heredoc 안에서는 아님 → 원문과 이어 붙인 글을 모두 봄
    return next((hit for text in dict.fromkeys((command, command.replace("\\\n", ""))) if (hit := _find(text, 0, {}))), None)


def _by_letters(command: str) -> str | None:
    text = command.replace("\\\n", "")
    m = guard._TERM_INPUT.search(text) or guard._TERM_INPUT.search(text.translate(_QUOTES))
    return m.group(0).strip()[:120] if m else None


def _find(command: str, depth: int, known: dict) -> str | None:
    """known: 변수 이름 → 바깥에서 넣은 글들 (X='cmux send a'; eval "$X")."""
    if not mentions(command) and not (known and "$" in command):
        return None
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
    lines = [guard_broadkill._words(s) for s in simples]
    known = _values(lines, known)
    for s, words in zip(simples, lines, strict=True):
        if len(words) > 2 and words[0].value == "function":  # function f { cmux …; }
            words = words[2:]
        k = guard_broadkill._program(words, PROGRAMS)
        if k is None:
            inner += _env_split(words)
            continue
        name, args = shellscan._name(words[k]).lower(), words[k + 1:]
        if name in PROGRAMS:
            if hit := _typed_any(name, args, known):
                return hit
            if not args and any(shellscan._name(w) == "xargs" for w in words[:k]):  # 하위 명령을 입력에서 받음
                return f"xargs {name}"
            inner += _runs(name, args)
        elif name in ("$@", "$*", "${@}", "${*}"):  # 함수가 받은 낱말을 실행: 부르는 쪽 낱말에서 찾음
            if hit := next(filter(None, map(_anywhere, lines)), None):
                return hit
        elif "$" in name or words[k].glob:  # 이름이 변수·치환: 값을 아는 글이거나 뒤가 키 넣기 모양이면
            texts = _texts(words[k].value, known)
            maybe = PROGRAMS if texts is None else {t.split()[0].rsplit("/", 1)[-1].lower() for t in texts if t.strip()} & PROGRAMS
            seen = " ".join([command, *itertools.chain(*known.values())]).lower()
            for p in sorted(maybe):  # 모르는 이름이니 인자가 글자 그대로 키 넣기일 때만, 이 글에 그 프로그램 이름이 낱말로 있을 때만
                if re.search(rf"(?<![\w-]){p}(?![\w-])", seen) and (hit := _typed_any(p, args, known, sure=True)):
                    return hit
            inner += texts or []
        elif name == "trap" and args:
            inner.append(args[0].value)
        elif name in guard._SHELLS:
            inner += [h if isinstance(h, str) else getattr(h, "value", "") for h in s.heredocs]
        elif name not in guard._DATA_COMMANDS:
            if hit := _anywhere(args):
                return hit
            if name in _RUNNERS:
                inner += [w.value for w in args if " " in w.value]
    return next((hit for text in dict.fromkeys(inner) if text != command and (hit := _find(text, depth + 1, known))), None)


def _values(lines: list, known: dict) -> dict:
    """변수 이름 → 넣은 글들: 앞의 대입과 `for x in a b`."""
    out = {name: list(texts) for name, texts in known.items()}
    for words in lines:
        for w in words:
            if w.assign:
                name, _, text = w.value.partition("=")
                out.setdefault(name.rstrip("+"), []).append(text)
        if len(words) > 2 and words[0].value == "for" and words[2].value == "in":
            out.setdefault(words[1].value, []).extend(w.value for w in words[3:])
    return out


def _texts(value: str, known: dict) -> list[str] | None:
    """낱말 전체가 변수일 때 그 값들. 하나라도 모르면 None."""
    m = _VAR.fullmatch(value)
    texts = known.get(m[1]) if m else None
    return texts if texts and not any("$" in t or t == "()" for t in texts) else None


def _typed_any(name: str, args: list, known: dict, sure: bool = False) -> str | None:
    """값을 아는 변수를 펼쳐 본 _typed. sure: 값을 모르는 낱말은 키 넣기로 보지 않음."""
    names = list(dict.fromkeys(w.value for w in args if _texts(w.value, known)))
    variants = list(itertools.islice(itertools.product(*(_texts(n, known) for n in names)), MAX_VARIANTS + 1))
    if len(variants) > MAX_VARIANTS:
        names, variants = [], [()]
    for texts in variants:
        value = dict(zip(names, texts, strict=True))
        words = [x for w in args for x in ([shellscan.Word(t) for t in value[w.value].split()] if w.value in value else [w])]
        if (hit := _typed(name, words)) and not (sure and "$" in hit):
            return hit
    return None


def _unknown(value: str) -> bool:
    """값을 모르는 낱말이 키 넣기 명령이 될 수 있는지 (file://$x·$dir/a 는 아님)."""
    head, dollar, _ = value.partition("$")
    return bool(dollar) and "/" not in re.sub(r"\$\{[^}]*\}", "$", value) and any(v.startswith(head) for v in _VERBS)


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
        if _unknown(sub):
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
            if _unknown(sub) or _TMUX.fullmatch(sub) or (
                    _TMUX_PIPE.fullmatch(sub) and any(re.fullmatch(r"-[a-zA-Z]*I[a-zA-Z]*", v) for v in values)):
                return f"tmux {sub}"
            if _TMUX_RUNS.fullmatch(sub):  # bind x send-keys a · if-shell true 'send-keys a'
                for v in values:
                    first = (v.split() or [""])[0].lower()
                    if re.fullmatch(r"send(?:-k[a-z]*)?|paste-?b[a-z]*", first):
                        return f"tmux {sub} … {first}"
    return None
