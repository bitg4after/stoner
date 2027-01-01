"""이름·패턴으로 프로세스를 끄는 명령(pkill·killall) 거부: 모든 Claude 세션 (dispatcher·권한 생략 세션 포함).

2027-01-01: `pkill -f "<패턴>" -P 1` 이 Claude 세션 30여 개와 상주 작업을 함께 종료함. macOS 의 pkill 은 패턴 뒤의 옵션을 패턴으로 읽어
명령줄에 "1" 이 든 프로세스가 모두 대상이 됐음. 순서가 맞아도 다른 세션의 같은 이름 프로세스가 걸리므로 모양을 가리지 않고 막고,
띄울 때 저장한 PID 로 끄게 함. 예외는 패턴 없이 부모 PID 만 준 `pkill [-신호] -P <PID>` (그 하위 프로세스뿐, 1·0 은 막음). 확인(ask)이 아니라 거부: 권한 생략·자동 모드에서는 확인 창이 사람에게 닿지 않음.
실제로 실행되는 자리만 봄: 명령 이름(sudo·env·timeout·xargs 같은 앞말 뒤), `$(…)`·`bash -c '…'`·`eval`·trap·셸에 넣는 heredoc 안.
못 막는 것: 스크립트 파일·인터프리터 코드 안, ssh·docker exec 안(다른 기계), 변수로 정한 이름, `kill $(pgrep …)`, Codex 세션(guard hook 없음)."""
import re

from stoner import guard, i18n, shellscan

t = i18n.translator({
    "차단: {name} 은 이름·패턴이 맞는 프로세스를 모두 꺼서 다른 세션·앱까지 종료할 수 있음. 직접 띄운 것만 PID 로 끌 것: "
    "띄울 때 `cmd & echo $! > srv.pid` 로 저장하고 `kill <PID>`. PID 를 모르면 `pgrep -fl <패턴>` 으로 보고 "
    "내가 띄운 것인지 확인한 뒤 `kill <PID>`.":
        "Blocked: {name} stops every process whose name or pattern matches, which can end other sessions and apps. "
        "Stop only what you started, by PID: save it at launch with `cmd & echo $! > srv.pid`, then `kill <PID>`. "
        "If you do not know the PID, list with `pgrep -fl <pattern>`, check that you started it, then `kill <PID>`.",
})

NAMES = frozenset({"pkill", "killall"})
_MENTION = re.compile(r"pkill|killall")
_PLAIN = str.maketrans("", "", "\\'\"")
_KEYWORDS = frozenset({"!", "{", "do", "then", "else", "elif", "if", "while", "until"})
# 셸 문법을 못 읽을 때: 명령 자리(줄 처음·; & | ( { 백틱 뒤)의 이름만
_AT_COMMAND = re.compile(r"(?:^|[;&|({`\n])\s*(?:sudo\s+)?(?:\S*/)?(pkill|killall)(?=\s|$)")
_SIGNAL = re.compile(r"-(?:\d+|(?:SIG)?(?:TERM|INT|KILL|HUP|QUIT|USR1|USR2|STOP|CONT))")
_PID_VALUE = re.compile(r"\$(?:\w+|\{\w+\})")
MAX_DEPTH = 4


def mentions(command) -> bool:
    """판정할 만한 명령인지 (따옴표·역슬래시를 지운 글자에 이름이 있음). Rust hook 의 broad_kill_candidate 와 같음."""
    return isinstance(command, str) and bool(_MENTION.search(command.translate(_PLAIN)))


def reason(command) -> str | None:
    """거부 이유, 아니면 None."""
    if not mentions(command):
        return None
    name = _find(command, 0)
    return t("차단: {name} 은 이름·패턴이 맞는 프로세스를 모두 꺼서 다른 세션·앱까지 종료할 수 있음. 직접 띄운 것만 PID 로 끌 것: "
             "띄울 때 `cmd & echo $! > srv.pid` 로 저장하고 `kill <PID>`. PID 를 모르면 `pgrep -fl <패턴>` 으로 보고 "
             "내가 띄운 것인지 확인한 뒤 `kill <PID>`.", name=name) if name else None


def _find(command: str, depth: int) -> str | None:
    if depth > MAX_DEPTH or not mentions(command):
        return None
    try:
        simples, inner = shellscan.lex(command)
    except (shellscan.Unparsed, RecursionError):
        m = _AT_COMMAND.search(command)
        return m.group(1) if m else None
    inner = list(inner)
    for s in simples:
        # 리다이렉트(연산자 글자)와 그 대상은 인자가 아님
        words = [w for i, w in enumerate(s.words) if isinstance(w, shellscan.Word)
                 and not (i and isinstance(s.words[i - 1], str))]
        k = _program(words)
        if k is None:
            continue
        name = shellscan._name(words[k])
        if name in NAMES:
            if name == "pkill" and _children_only(words[k + 1:]):
                continue
            return name
        if name == "trap" and k + 1 < len(words):
            inner.append(words[k + 1].value)
        if name in guard._SHELLS:
            inner += [h if isinstance(h, str) else getattr(h, "value", "") for h in s.heredocs]
    inner += guard._nested_scripts(command) or []  # bash -c '…' · eval … · echo … | sh
    return next((hit for text in inner if (hit := _find(text, depth + 1))), None)


def _children_only(args: list) -> bool:
    """`[-신호] -P <PID>` 뿐인지: 패턴이 없고 PID 는 숫자(0·1 아님)나 변수·치환 하나."""
    if args and _SIGNAL.fullmatch(args[0].value):
        args = args[1:]
    if len(args) != 2 or args[0].value != "-P":
        return False
    pid = args[1]
    return int(pid.value) > 1 if re.fullmatch(r"[0-9]+", pid.value) else bool(_PID_VALUE.fullmatch(pid.value) or pid.vars or pid.bare)


def _program(words: list) -> int | None:
    """실제로 실행되는 프로그램 낱말의 위치 (앞의 대입·셸 예약어·감싸는 명령 guard._WRAPPERS 를 건너뜀)."""
    k, n = 0, len(words)
    while k < n:
        if shellscan.is_assign(words[k]) or words[k].value in _KEYWORDS:
            k += 1
            continue
        spec = guard._WRAPPERS.get(shellscan._name(words[k]))
        if spec is None:
            return k
        after = guard._skip_options(words, k + 1, spec)
        if after is None:  # 모르는 옵션: 뒤에 이름이 그대로 있으면 그것으로 봄
            return next((i for i in range(k + 1, n) if shellscan._name(words[i]) in NAMES), None)
        k = after
    return None
