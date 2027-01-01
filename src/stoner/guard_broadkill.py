"""넓게 프로세스를 끄는 명령 거부: 모든 Claude·Codex 세션 (dispatcher·권한 생략 세션 포함).

2027-01-01: `pkill -f "<패턴>" -P 1` 이 Claude 세션 30여 개와 상주 작업을 함께 종료함. macOS 의 pkill 은 패턴 뒤의 옵션을
패턴으로 읽어 명령줄에 "1" 이 든 프로세스가 모두 대상이 됐음. 막는 것:
  1. 이름·패턴으로 끄기: pkill·killall. 순서가 맞아도 다른 세션의 같은 이름 프로세스가 걸리므로 모양을 가리지 않음
  2. 대상이 -1 인 kill (`kill -9 -1`·`kill -- -1`): 내 프로세스 전부. 신호만 쓴 `kill -1 <PID>` 는 둠
  3. pgrep·pidof 결과를 바로 끄기: `kill $(pgrep …)`·`pgrep … | xargs kill`·`pgrep … | while read p; do kill $p; done`. 1 과 같음
패턴 없이 부모 PID 만 준 `pkill [-신호] -P <PID>`·`pgrep -P <PID>` 는 그 하위 프로세스뿐이라 둠. PID 는 저장해 둔 것이어야 함:
1 보다 큰 숫자, 단순 변수(`$run`·`$!`·`$$`), `$(cat <파일>)`. `$PPID`·pgrep·ps 결과는 막음 — herdr 서버의 자식은 모든 탭임.
확인(ask)이 아니라 거부: 권한 생략·자동 모드에서는 확인 창이 사람에게 닿지 않음.
실제로 실행되는 자리만 봄: 명령 이름(sudo·env·timeout·xargs 같은 앞말 뒤), `$(…)`·`bash -c '…'`·`eval`·trap·셸에 넣는 heredoc 안.
못 막는 것: 스크립트 파일·인터프리터 코드 안, ssh·docker exec 안(다른 기계), 변수로 정한 이름·PID(`P=$(pgrep x); kill $P`·`P=1; pkill -P $P`),
ps|grep|awk 로 뽑은 PID, find -exec·env -S·setsid·parallel 같은 다른 앞말."""
import itertools
import json
import re

from stoner import guard, i18n, shellscan

t = i18n.translator({
    "차단: {name} 은 이름·패턴이 맞는 프로세스를 모두 꺼서 다른 세션·앱까지 종료할 수 있음.":
        "Blocked: {name} stops every process whose name or pattern matches, which can end other sessions and apps.",
    "차단: 대상이 -1 인 kill 은 내 프로세스를 전부 끔.": "Blocked: kill with target -1 stops every process you own.",
    "차단: pgrep 에 걸린 프로세스를 그대로 끄면 다른 세션·앱까지 종료할 수 있음.":
        "Blocked: killing whatever pgrep matches can end other sessions and apps.",
    "직접 띄운 것만 PID 로 끌 것: 띄울 때 `cmd & echo $! > srv.pid` 로 저장하고 `kill <PID>`. PID 를 모르면 "
    "`pgrep -fl <패턴>` 으로 보고 내가 띄운 것인지 확인한 뒤 `kill <PID>`. pgrep 결과를 kill 로 바로 넘기지 말 것.":
        "Stop only what you started, by PID: save it at launch with `cmd & echo $! > srv.pid`, then `kill <PID>`. "
        "If you do not know the PID, list with `pgrep -fl <pattern>`, check that you started it, then `kill <PID>`. "
        "Do not pass pgrep output straight to kill.",
})

TOOLS = frozenset({"Bash", "Monitor"})  # 셸 명령을 돌리는 도구 (Codex 도 셸 도구를 Bash 로 알려 줌)
NAMES = frozenset({"pkill", "killall"})
_LOOKUPS = frozenset({"pgrep", "pidof"})
_ALL, _PGREP = "kill -1", "pgrep"  # _find 가 돌려주는 나머지 종류
_PLAIN = str.maketrans("", "", "\\'\"")
_KEYWORDS = frozenset({"!", "{", "do", "then", "else", "elif", "if", "while", "until"})
_HELP = frozenset({"--help", "--version"})
_SIGNAL = re.compile(r"-(?:\d+|(?:SIG)?(?:TERM|INT|KILL|HUP|QUIT|USR1|USR2|STOP|CONT))")
_PID_VAR = re.compile(r"\$(?:\{(?!PPID\})\w+\}|(?!PPID$)\w+|[!$])")
_EVERYTHING = re.compile(r"-0*1")
# 셸 문법을 못 읽을 때: 명령 자리(줄 처음·; & | ( { 백틱 뒤)의 이름만
_AT_COMMAND = re.compile(r"(?:^|[;&|({`\n])\s*(?:sudo\s+)?(?:\S*/)?(pkill|killall)(?=\s|$)")
MAX_DEPTH = 4


def mentions(command) -> bool:
    """판정할 만한 명령인지 (따옴표·역슬래시를 지운 글자로 넓게). Rust hook 의 broad_kill_candidate 와 같음."""
    if not isinstance(command, str):
        return False
    plain = command.translate(_PLAIN)
    return "pkill" in plain or "killall" in plain or (
        "kill" in plain and ("pgrep" in plain or "pidof" in plain or "-1" in plain or "-0" in plain))


def reason(command) -> str | None:
    """거부 이유, 아니면 None."""
    if not mentions(command) or not (hit := _find(command, 0)):
        return None
    what = {_ALL: t("차단: 대상이 -1 인 kill 은 내 프로세스를 전부 끔."),
            _PGREP: t("차단: pgrep 에 걸린 프로세스를 그대로 끄면 다른 세션·앱까지 종료할 수 있음.")}.get(hit) or \
        t("차단: {name} 은 이름·패턴이 맞는 프로세스를 모두 꺼서 다른 세션·앱까지 종료할 수 있음.", name=hit)
    return what + " " + t(
        "직접 띄운 것만 PID 로 끌 것: 띄울 때 `cmd & echo $! > srv.pid` 로 저장하고 `kill <PID>`. PID 를 모르면 "
        "`pgrep -fl <패턴>` 으로 보고 내가 띄운 것인지 확인한 뒤 `kill <PID>`. pgrep 결과를 kill 로 바로 넘기지 말 것.")


def denial(payload: dict) -> str | None:
    """PreToolUse 입력이 막을 명령이면 hook 출력 JSON (Claude·Codex 같은 모양)."""
    tool_input = payload.get("tool_input")
    if payload.get("tool_name") not in TOOLS or not isinstance(tool_input, dict) or \
            not (why := reason(tool_input.get("command"))):
        return None
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": guard.DENY,
                                              "permissionDecisionReason": why}}, ensure_ascii=False)


def _find(command: str, depth: int) -> str | None:
    if depth > MAX_DEPTH or not mentions(command):
        return None
    try:
        simples, subs = shellscan.lex(command)
    except (shellscan.Unparsed, RecursionError):
        m = _AT_COMMAND.search(command)
        return m.group(1) if m else None
    inner = list(subs)
    piped = looped = False  # 같은 파이프 앞쪽에 pgrep 이 있음 · 그 결과를 읽는 while 반복문 안
    for s, mine in _with_subs(simples, subs):
        words = _words(s)
        first = words[0].value if words else ""
        looped = (looped or (piped and first in ("while", "until"))) and first != "done"
        k = _program(words)
        name = None if k is None else shellscan._name(words[k])
        args = [] if k is None else words[k + 1:]
        if name in NAMES and not (name == "pkill" and _children_only(args, mine)) and \
                not (len(args) == 1 and args[0].value in _HELP):
            return name
        if name == "kill":
            if _kills_everything(args) or any(_prints_everything(x) for x in mine):
                return _ALL
            xargs = any(shellscan._name(w) == "xargs" for w in words[:k])
            if (xargs and piped) or (looped and any(w.vars for w in args)) or (
                    (xargs or any("$()" in w.value for w in args)) and any(_looks_up(x) for x in mine)):
                return _PGREP
        if name == "trap" and args:
            inner.append(args[0].value)
        if name in guard._SHELLS:
            inner += [h if isinstance(h, str) else getattr(h, "value", "") for h in s.heredocs]
        piped = s.sep in ("|", "|&") and (piped or _is_lookup(name, args, mine))
    inner += guard._nested_scripts(command) or []  # bash -c '…' · eval … · echo … | sh
    return next((hit for text in inner if (hit := _find(text, depth + 1))), None)


def _words(s) -> list:
    """인자 낱말만: 리다이렉트(연산자 글자)와 그 대상은 뺌."""
    return [w for i, w in enumerate(s.words) if isinstance(w, shellscan.Word)
            and not (i and isinstance(s.words[i - 1], str))]


def _with_subs(simples: list, subs: list) -> list:
    """(단순 명령, 그 명령에 든 치환들). 어느 명령 것인지 모르면 모두 그 명령 것으로 봄."""
    marks = [sum(w.value.count("$()") for w in s.words if isinstance(w, shellscan.Word)) for s in simples]
    if sum(marks) != len(subs):
        return [(s, subs) for s in simples]
    ends = list(itertools.accumulate(marks))
    return [(s, subs[end - n:end]) for s, n, end in zip(simples, marks, ends, strict=True)]


def _is_lookup(name: str | None, args: list, subs: list) -> bool:
    return name in _LOOKUPS and not (name == "pgrep" and _children_only(args, subs))


def _looks_up(text: str) -> bool:
    """치환 안에서 pgrep·pidof 로 찾는지 (저장한 PID 의 하위 프로세스만 찾는 pgrep -P 는 아님)."""
    try:
        simples, subs = shellscan.lex(text)
    except (shellscan.Unparsed, RecursionError):
        return any(x in text for x in _LOOKUPS)
    return any((k := _program(words := _words(s))) is not None
               and _is_lookup(shellscan._name(words[k]), words[k + 1:], mine) for s, mine in _with_subs(simples, subs))


def _prints_everything(text: str) -> bool:
    """`echo -1`·`printf -- -1` 처럼 -1 을 만들어 kill 에 넘기는 치환인지."""
    try:
        simples, _ = shellscan.lex(text)
    except (shellscan.Unparsed, RecursionError):
        return False
    return any(words and words[0].value in ("echo", "printf") and any(_EVERYTHING.fullmatch(w.value) for w in words[1:])
               for words in map(_words, simples))


def _kills_everything(args: list) -> bool:
    """kill 의 대상(신호 지정을 뺀 나머지)에 -1 이 있는지."""
    values = [w.value for w in args]
    if not values or values[0] in ("-l", "-L"):
        return False
    if values[0] in ("-s", "-n", "--signal"):
        values = values[2:]
    elif values[0] != "--" and values[0].startswith("-"):
        values = values[1:]
    return any(_EVERYTHING.fullmatch(v) for v in values)


def _children_only(args: list, subs: list) -> bool:
    """`[-신호] -P <저장한 PID>` 뿐인지 (패턴 없음). subs: 이 명령에 든 치환들."""
    if args and _SIGNAL.fullmatch(args[0].value):
        args = args[1:]
    if len(args) != 2 or args[0].value != "-P":
        return False
    pid = args[1]
    if re.fullmatch(r"[0-9]+", pid.value):
        return int(pid.value) > 1
    if pid.value == "$()":
        return bool(subs) and all(map(_reads_file, subs))
    return pid.vars == [pid.value] and bool(_PID_VAR.fullmatch(pid.value))


def _reads_file(text: str) -> bool:
    """`cat <파일>` 하나뿐인지 (저장한 PID 읽기)."""
    try:
        simples, subs = shellscan.lex(text)
    except (shellscan.Unparsed, RecursionError):
        return False
    words = simples[0].words if len(simples) == 1 and not simples[0].heredocs and not subs else []
    return len(words) == 2 and all(isinstance(w, shellscan.Word) for w in words) and \
        shellscan._name(words[0]) == "cat" and not words[1].value.startswith("-")


def _program(words: list, names: frozenset = NAMES | {"kill"}) -> int | None:
    """실제로 실행되는 프로그램 낱말의 위치 (앞의 대입·셸 예약어·감싸는 명령 guard._WRAPPERS 를 건너뜀)."""
    k, n = 0, len(words)
    while k < n:
        if shellscan.is_assign(words[k]) or words[k].value in _KEYWORDS:
            k += 1
            continue
        name = shellscan._name(words[k])
        spec = guard._WRAPPERS.get(name)
        if spec is None:
            return k
        if name == "command" and k + 1 < n and re.fullmatch(r"-p?[vV]", words[k + 1].value):
            return None  # command -v pkill: 어디 있는지만 봄
        after = guard._skip_options(words, k + 1, spec)
        if after is None:  # 모르는 옵션: 뒤에 이름이 그대로 있으면 그것으로 봄
            return next((i for i in range(k + 1, n) if shellscan._name(words[i]) in names), None)
        k = after
    return None
