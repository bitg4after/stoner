"""guard 가 판정할 '실제로 실행되는 글자'만 남김 (guard.executed).

명령 문자열 전체를 글자로 매칭하면 stoner send 본문·커밋 메시지·heredoc 으로 파일에 쓰는 글 안의
도구 이름·경로까지 걸려서, 사람이 없는 세션(dispatcher)이 권한 확인 창에 멈춤 (오탐).
여기서는 셸 문법을 가볍게 나눠서 아래만 빼고 나머지는 그대로 둠:
- 메시지 명령(stoner send·memo·bug·search·report·remote·query, echo·printf, git commit·tag -m, gh --title·--body)의 따옴표 인자
  (리다이렉트 대상은 메시지가 아니라 파일이므로 남김)
- 셸·인터프리터가 아닌 명령에 붙은 heredoc 본문 (cat > 파일 <<EOF 등)
그 밖의 명령의 따옴표 인자는 공백이 있어도 남김 (`cat "my dir/.env"` 처럼 따옴표 속 경로를 놓치지 않게).
빼더라도 `$(...)`·백틱·`<(...)` 속 명령은 실행되므로 따로 꺼내 다시 판정하고, 큰따옴표 안 변수($TOKEN 등)는 남김.
셸·인터프리터(bash -c, python -c, sqlite3, xargs, ssh …)가 낀 파이프라인은 인자·heredoc 을 모두 남김.
명령 이름이 변수·명령 치환인 명령이 하나라도 있으면("$SHELL" <<'EOF', read 뒤 $a $b) 아무것도 빼지 않음.
글을 변수에 담는 명령(read·mapfile·readarray, printf -v)의 heredoc·인자도 빼지 않음 (뒤에서 경로·명령으로 쓰임).
산술 명령 (( … )) 안의 << 는 heredoc 이 아님. 따옴표로 감싼 옵션("--from=x")도 옵션으로 봄.
문법을 못 읽으면(따옴표가 안 닫힘 등) 원문 그대로 돌려줌 (보수적: 예전처럼 전체를 판정)."""
import re
import shlex
from dataclasses import dataclass, field

# 인자·표준 입력을 코드로 실행하는 명령. 이게 낀 파이프라인은 아무것도 빼지 않음
_EXEC = re.compile(r"(?:(?:ba|da|tc|[ckz])?sh|fish|eval|source|ssh|su|watch|xargs|parallel|script|expect|python[\d.]*|pypy[\d.]*"
                   r"|node|nodejs|ruby|perl|php|deno|bun|osascript|swift|sqlite3|duckdb|[gnm]?awk|lua|tclsh|Rscript)")
# 명령 이름 앞에 올 수 있는 것 (메시지 명령 찾기용)
_PREFIX = {"!", "{", "do", "then", "else", "elif", "if", "while", "until", "time", "nohup", "command", "builtin",
           "exec", "env", "sudo", "doas", "nice"}
_ASSIGN = re.compile(r"[A-Za-z_]\w*=")
_ARRAY = re.compile(r"[A-Za-z_]\w*\+?=")


def is_assign(w) -> bool:
    """변수 대입 낱말인지 (A=1 · A="글" · A=(…)). "A"=1 처럼 이름이 따옴표면 대입이 아니라 명령 이름."""
    return w.assign or (not w.quoted and bool(_ASSIGN.match(w.value)))
# 값이 메시지 글인 옵션
_MSG_OPTS = {"-m", "--message", "--body", "-b", "--title", "-t", "--subject", "--notes", "-n"}
_SHORT_MSG = re.compile(r"-[A-Za-z]*[mbt]")
_STONER_TEXT = {"send", "memo", "search", "report", "remote", "query"}  # query: SQL 글 (stoner 가 authorizer 로 따로 판정)
_BUG_FLAGS = frozenset({"--dry-run", "--not-security", "--list", "-v", "--verbose", "-h", "--help"})
_GIT_TEXT = {"commit", "tag", "notes", "stash"}
_REDIR = re.compile(r"(?:\d+|&)?(?:<<<|<<-|<<|>>|>&|<&|>\||<>|<|>)")
_VAR = re.compile(r"\$(?:\{[^}]*\}|[A-Za-z_]\w*|[0-9@*#?$!-])")
MAX_DEPTH = 6


class Unparsed(ValueError):
    pass


@dataclass
class Word:
    value: str = ""
    quoted: bool = False
    vars: list = field(default_factory=list)  # 작은따옴표 밖의 $NAME·${...}
    glob: bool = False  # 따옴표·역슬래시 밖의 * ? [ { (셸이 파일 이름으로 펼침, readonly.py)
    assign: bool = False  # 따옴표 밖 NAME= 로 시작 (값은 따옴표여도 대입: LOG="$HOME/x" · A=(…))
    bare: bool = False  # 큰따옴표 밖의 $NAME·$(…)·백틱 (bash 는 값을 낱말로 나누고 glob 으로 펼침, readonly.py)
    array: str = ""  # 배열 대입 A=(…) 의 괄호 안 원문 (value 에는 A=() 만 남음, guard_typing.py)


@dataclass
class Simple:
    words: list = field(default_factory=list)  # Word 또는 리다이렉트 연산자(str)
    heredocs: list = field(default_factory=list)
    sep: str = ""


@dataclass
class Executed:
    text: str          # 판정할 글자 (빠진 인자는 '' 또는 그 안의 변수만)
    exec_texts: list   # 셸·인터프리터가 낀 명령의 글자 (stoner.db 를 인터프리터로 여는지 판정)
    command_text: str = ""  # text 에서 검색 명령의 공백 낀 검색어도 뺀 것 (stoner config set 같은 명령 판정용)


_HEREDOC_OP = re.compile(r"<<(-?)[ \t]*(?:'([A-Za-z_]\w*)'|\"([A-Za-z_]\w*)\"|\\?([A-Za-z_]\w*))(?=[\s;&|<>)]|\Z)")


def _skip_heredocs(cmd: str, i: int, delims: list[tuple[str, bool]]) -> int:
    """cmd[i] 가 heredoc 본문의 첫 글자일 때 마지막 끝 표시 줄 다음 위치. 끝 표시 줄이 없으면 건너뛰지 않음."""
    start, n = i, len(cmd)
    for delim, strip in delims:
        while True:
            if i >= n:
                return start
            j = cmd.find("\n", i)
            end = n if j < 0 else j
            line = cmd[i:end]
            i = min(end + 1, n)
            if (line.lstrip("\t") if strip else line) == delim:
                break
    return i


def _close(cmd: str, i: int, opener: str = "(", closer: str = ")", arith: bool = False) -> int:
    """cmd[i] 가 여는 괄호 바로 뒤일 때 짝이 맞는 닫는 괄호의 위치. 안의 heredoc 본문은 글이라 그 속 따옴표·괄호는
    짝에 넣지 않음 (`"$(cat <<'EOF' … isn't … EOF)"`). arith: 산술 식이라 << 가 시프트 연산."""
    depth, n = 1, len(cmd)
    delims: list[tuple[str, bool]] = []
    while i < n:
        c = cmd[i]
        if c == "\n" and delims:
            i = _skip_heredocs(cmd, i + 1, delims)
            delims = []
            continue
        if not arith and cmd.startswith("$((", i):
            i = _close(cmd, i + 2, arith=True) + 1
            continue
        if not arith and cmd.startswith("<<", i):
            if cmd.startswith("<<<", i):
                i += 3
                continue
            if m := _HEREDOC_OP.match(cmd, i):
                delims.append((m.group(2) or m.group(3) or m.group(4), m.group(1) == "-"))
                i = m.end()
                continue
        if c == "\\":
            i += 2
            continue
        if c == "'":
            j = cmd.find("'", i + 1)
            if j < 0:
                raise Unparsed("'")
            i = j + 1
            continue
        if c == '"':
            i = _dq_end(cmd, i + 1) + 1
            continue
        if c == opener:
            depth += 1
        elif c == closer:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise Unparsed(opener)


def _dq_end(cmd: str, i: int) -> int:
    """큰따옴표 안(cmd[i] 부터)의 닫는 따옴표 위치."""
    n = len(cmd)
    while i < n:
        c = cmd[i]
        if c == "\\":
            i += 2
            continue
        if c == '"':
            return i
        if cmd.startswith("$(", i):
            i = _close(cmd, i + 2) + 1
            continue
        if c == "`":
            i = _tick_end(cmd, i + 1) + 1
            continue
        i += 1
    raise Unparsed('"')


def _tick_end(cmd: str, i: int) -> int:
    n = len(cmd)
    while i < n:
        if cmd[i] == "\\":
            i += 2
            continue
        if cmd[i] == "`":
            return i
        i += 1
    raise Unparsed("`")


def _subs_in(text: str) -> list[str]:
    """따옴표 없는 heredoc 본문 안의 명령 치환 (본문은 글이어도 이것은 실행됨)."""
    out, i = [], 0
    while i < len(text):
        if text.startswith("$((", i):  # 산술 확장
            j = _close(text, i + 3, arith=True)
            out.extend(_subs_in(text[i + 3:j]))
            i = j + 1
        elif text.startswith("$(", i):
            j = _close(text, i + 2)
            out.append(text[i + 2:j])
            i = j + 1
        elif text[i] == "`":
            j = _tick_end(text, i + 1)
            out.append(text[i + 1:j])
            i = j + 1
        elif text[i] == "\\":
            i += 2
        else:
            i += 1
    return out


def _arith(cmd: str, i: int, w: "Word", subs: list[str]) -> int:
    """cmd[i:] 가 $(( 로 시작: 산술 확장 끝 다음 위치. 값 자리라 변수로 남기고, 안의 명령 치환은 subs 로."""
    j = _close(cmd, i + 3, arith=True)  # 안쪽 ( 의 짝
    if not cmd.startswith(")", j + 1):
        raise Unparsed("$((")
    inner = cmd[i + 3:j]
    subs.extend(_subs_in(inner))
    w.vars.extend(m.group() for m in _VAR.finditer(inner))
    w.value += "$(())"
    return j + 2


def lex(cmd: str) -> tuple[list[Simple], list[str]]:
    """(단순 명령 목록, 명령 치환 속 명령 목록). 못 읽으면 Unparsed."""
    simples, subs, pending = [Simple()], [], []
    word: Word | None = None
    expect_delim: str | None = None
    i, n = 0, len(cmd)

    def cur() -> Word:
        nonlocal word
        if word is None:
            word = Word()
        return word

    def end_word() -> None:
        nonlocal word, expect_delim
        if word is None:
            return
        if expect_delim:
            pending.append((word.value, word.quoted, expect_delim == "<<-", simples[-1]))
            expect_delim = None
        else:
            simples[-1].words.append(word)
        word = None

    while i < n:
        c = cmd[i]
        if c == "\\":
            if cmd.startswith("\\\n", i):
                i += 2
                continue
            w = cur()
            w.value += cmd[i + 1:i + 2]
            w.quoted = True
            i += 2
            continue
        if c in " \t":
            end_word()
            i += 1
            continue
        if c == "#" and word is None:
            j = cmd.find("\n", i)
            i = n if j < 0 else j
            continue
        if cmd.startswith("((", i) and word is None:  # 산술 명령 (( … )): 안의 << 는 시프트 연산 (heredoc 아님)
            j = _close(cmd, i + 1, arith=True)
            subs.extend(_subs_in(cmd[i + 2:j]))
            cur().value += "(())"
            i = j + 1
            continue
        if c in "<>" and cmd.startswith("(", i + 1):  # 프로세스 치환 <(...)
            j = _close(cmd, i + 2)
            subs.append(cmd[i + 2:j])
            cur().value += "$()"
            i = j + 1
            continue
        if c in "<>" or (c == "&" and cmd.startswith(">", i + 1)) or (
                c.isdigit() and word is None and (m := _REDIR.match(cmd, i)) and m.group()[0].isdigit()):
            if word is not None and word.value.isdigit() and not word.quoted:
                word = None  # 2> 의 fd 번호
            end_word()
            m = _REDIR.match(cmd, i)
            if not m:
                raise Unparsed(c)
            op = m.group()
            simples[-1].words.append(op)
            i = m.end()
            if op in ("<<", "<<-"):  # <<< 는 here-string (뒤 낱말이 입력 글, heredoc 아님)
                expect_delim = "<<-" if op.endswith("<<-") else "<<"
            continue
        if c == "(" and word is not None and word.assign and _ARRAY.fullmatch(word.value):  # 배열 대입 A=(…)
            j = _close(cmd, i + 1)
            subs.extend(_subs_in(cmd[i + 1:j]))
            word.value += "()"
            word.array = cmd[i + 1:j]
            i = j + 1
            continue
        if c in ";&|()\n":
            end_word()
            if expect_delim:
                raise Unparsed("<<")
            op = cmd[i:i + 2] if cmd[i:i + 2] in ("&&", "||", ";;", "|&") else c
            simples[-1].sep = op
            simples.append(Simple())
            i += len(op)
            if op == "\n" and pending:
                i = _read_heredocs(cmd, i, pending, subs)
            continue
        if c == "'":
            j = cmd.find("'", i + 1)
            if j < 0:
                raise Unparsed("'")
            w = cur()
            w.value += cmd[i + 1:j]
            w.quoted = True
            i = j + 1
            continue
        if cmd.startswith("$'", i):
            j, w = i + 2, cur()
            while j < n and cmd[j] != "'":
                j += 2 if cmd[j] == "\\" else 1
            if j >= n:
                raise Unparsed("$'")
            w.value += cmd[i + 2:j]
            w.quoted = True
            i = j + 1
            continue
        if c == '"':
            w = cur()
            w.quoted = True
            i = _read_dq(cmd, i + 1, w, subs)
            continue
        if cmd.startswith("$((", i):  # 산술 확장: 값 (명령 치환 아님). 안의 $(…) 는 실행됨
            i = _arith(cmd, i, cur(), subs)
            continue
        if cmd.startswith("$(", i):
            j = _close(cmd, i + 2)
            subs.append(cmd[i + 2:j])
            cur().value += "$()"
            word.bare = True
            i = j + 1
            continue
        if c == "`":
            j = _tick_end(cmd, i + 1)
            subs.append(cmd[i + 1:j])
            cur().value += "$()"
            word.bare = True
            i = j + 1
            continue
        if c == "$" and (m := _VAR.match(cmd, i)):
            w = cur()
            w.vars.append(m.group())
            w.value += m.group()
            w.bare = True
            i = m.end()
            continue
        w = cur()
        if c == "=" and not w.quoted and not w.vars and re.fullmatch(r"[A-Za-z_]\w*\+?", w.value):
            w.assign = True
        w.value += c
        w.glob = w.glob or c in "*?[{"
        i += 1
    end_word()
    if expect_delim:
        raise Unparsed("<<")
    if pending:  # 마지막 줄바꿈 없이 끝난 heredoc 은 본문이 없음
        _read_heredocs(cmd, n, pending, subs)
    return [s for s in simples if s.words or s.heredocs], subs


def _read_dq(cmd: str, i: int, w: Word, subs: list[str]) -> int:
    n = len(cmd)
    while i < n:
        c = cmd[i]
        if c == "\\":
            nxt = cmd[i + 1:i + 2]
            w.value += nxt if nxt in ('$', '`', '"', '\\', '\n') else c + nxt
            i += 2
            continue
        if c == '"':
            return i + 1
        if cmd.startswith("$((", i):
            i = _arith(cmd, i, w, subs)
            continue
        if cmd.startswith("$(", i):
            j = _close(cmd, i + 2)
            subs.append(cmd[i + 2:j])
            w.value += "$()"
            i = j + 1
            continue
        if c == "`":
            j = _tick_end(cmd, i + 1)
            subs.append(cmd[i + 1:j])
            w.value += "$()"
            i = j + 1
            continue
        if c == "$" and (m := _VAR.match(cmd, i)):
            w.vars.append(m.group())
            w.value += m.group()
            i = m.end()
            continue
        w.value += c
        i += 1
    raise Unparsed('"')


def _read_heredocs(cmd: str, i: int, pending: list, subs: list[str]) -> int:
    n = len(cmd)
    for delim, quoted, strip, simple in pending:
        lines = []
        while i < n:
            j = cmd.find("\n", i)
            line = cmd[i:n if j < 0 else j]
            i = n if j < 0 else j + 1
            if (line.lstrip("\t") if strip else line) == delim:
                break
            lines.append(line)
        body = "\n".join(lines)
        simple.heredocs.append(body)
        if not quoted:
            subs.extend(_subs_in(body))
    pending.clear()
    return i


def _name(w: Word) -> str:
    return w.value.rsplit("/", 1)[-1]


_TO_VAR = {"read", "mapfile", "readarray"}  # 입력(heredoc)을 변수에 담음 → 뒤에서 경로·명령으로 쓰일 수 있음
_HEREDOC_WRITERS = {"cat", "tee"}  # strict 에서 heredoc 본문을 글로 보는 명령 (파일·화면으로 쓰기만 함)


def _head(s: Simple) -> tuple[str | None, list]:
    """(명령 이름, 그 뒤 낱말들). 앞의 변수 지정·sudo 같은 앞말은 건너뜀."""
    words = [w for w in s.words if isinstance(w, Word)]
    start = next((k for k, w in enumerate(words)
                  if not is_assign(w) and w.value not in _PREFIX), None)
    return (None, []) if start is None else (_name(words[start]), words[start + 1:])


def _is_exec(s: Simple) -> bool:
    if any(isinstance(w, Word) and not any(ch.isspace() for ch in w.value) and _EXEC.fullmatch(_name(w))
           for w in s.words):
        return True
    name, args = _head(s)
    # . (dot) 은 파일을 셸 코드로 읽음 (source 와 같음). 인자 자리의 . 은 폴더라 명령 자리만 봄
    return name in _TO_VAR or name == "." or (name == "printf" and any(w.value.startswith("-v") for w in args))


def _option_texts(args: list[tuple[int, Word]], positional: bool, flags: frozenset = frozenset()) -> set[int]:
    """메시지 글인 인자 위치: _MSG_OPTS 의 값 (+ positional 이면 옵션 값이 아닌 인자). flags: 값을 받지 않는 옵션."""
    out, skip_next = set(), False
    for k, (idx, w) in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if w.value.startswith("-") and len(w.value) > 1:  # 따옴표로 감싸도 옵션 ("--from=x" 를 argparse 가 읽음)
            if "=" in w.value or w.value in flags:
                continue
            nxt = args[k + 1][1] if k + 1 < len(args) else None
            if nxt is None or (nxt.value.startswith("-") and not nxt.quoted):
                continue  # 값 없는 옵션 (-a 등)
            if w.value in _MSG_OPTS or _SHORT_MSG.fullmatch(w.value):  # git commit -am "…"
                out.add(args[k + 1][0])
            skip_next = True  # 다른 옵션의 값 (경로·주소 등) 은 남김
            continue
        if positional:
            out.add(idx)
    return out


def _stoner_at(words: list[tuple[int, Word]], start: int) -> int | None:
    """명령 이름 자리의 stoner 위치: 맨 앞, 또는 실행기(uv run·pipx run·uvx) 바로 뒤 첫 비옵션 낱말.
    `cat stoner send "경로"` 처럼 다른 명령의 인자로 나온 stoner 는 아님 (그 따옴표 경로를 글로 빼면 판정을 놓침)."""
    def plain(k: int, *names: str) -> bool:
        return k < len(words) and not words[k][1].quoted and _name(words[k][1]) in names
    k = start
    if plain(k, "uv", "pipx") and k + 1 < len(words) and words[k + 1][1].value == "run":
        k += 2
    elif plain(k, "uvx"):
        k += 1
    if k != start:  # 실행기 옵션 건너뜀 (값을 받는 옵션이면 그 값이 첫 낱말이 되어 stoner 로 안 봄 = 보수적)
        while k < len(words) and words[k][1].value.startswith("-"):
            k += 1
    return k if plain(k, "stoner") else None


def _message_args(s: Simple) -> set[int]:
    words = [(i, w) for i, w in enumerate(s.words) if isinstance(w, Word)]
    start = next((k for k, (_, w) in enumerate(words)
                  if not is_assign(w) and w.value not in _PREFIX), None)
    if start is None:
        return set()
    if (k := _stoner_at(words, start)) is not None and k + 1 < len(words):
        if words[k + 1][1].value == "bug":  # 설명 글. 이슈를 올리는지는 남은 옵션으로 따로 판정 (guard.bug_file_reason)
            return _option_texts(words[k + 2:], positional=True, flags=_BUG_FLAGS)
        if words[k + 1][1].value in _STONER_TEXT:
            return _option_texts(words[k + 2:], positional=True)
    name, args = _name(words[start][1]), words[start + 1:]
    if name in ("echo", "printf"):
        return {i for i, _ in args}
    sub = args[0][1].value if args else ""
    if name == "git" and sub in _GIT_TEXT:
        return _option_texts(args[1:], positional=False)
    if name == "gh" and sub in ("pr", "issue", "release", "gist", "repo"):
        return _option_texts(args[1:], positional=False)
    return set()


# 검색어 인자가 명령으로 실행되지 않는 검색 명령 (grep "stoner config set" 같은 오탐 방지).
# ag·ack(--pager)·git grep(-O·--open-files-in-pager)은 인자를 셸로 실행할 수 있어 넣지 않음
_SEARCH = {"grep", "egrep", "fgrep", "rg"}
_GIT_SEARCH = {"log", "show", "diff"}
# 인자를 명령으로 실행하게 만드는 긴 옵션. 줄임(--ext → --ext-diff)도 같이 봄. 하나라도 있으면 검색어를 빼지 않음
_SEARCH_EXEC_LONG = ("--pre", "--hostname-bin", "--ext-diff", "--textconv", "--open-files-in-pager", "--pager",
                     "--exec")


def _exec_opt(value: str) -> bool:
    name = value.split("=", 1)[0]
    if not name.startswith("--"):
        return False
    return any(name.startswith(full) or (len(name) > 2 and full.startswith(name)) for full in _SEARCH_EXEC_LONG)


# 값을 받지 않는 옵션 (패턴 위치를 찾을 때 건너뜀). 여기 없는 옵션이 나오면 그 뒤가 값인지 모르므로 더 찾지 않음
_GREP_FLAGS = set("rRnicvwlLHhoqsxEFGPzZaIUbTu")
_RG_FLAGS = set("inclLHhoqsxvwFPSUuzaIbNp")  # rg -r(바꿀 글)·-E(인코딩) 은 값을 받음
_SEARCH_LONG_FLAGS = {
    "--recursive", "--line-number", "--ignore-case", "--count", "--files-with-matches", "--files-without-match",
    "--word-regexp", "--line-regexp", "--fixed-strings", "--invert-match", "--with-filename", "--no-filename",
    "--only-matching", "--quiet", "--silent", "--extended-regexp", "--perl-regexp", "--no-heading", "--heading",
    "--hidden", "--no-ignore", "--smart-case", "--case-sensitive", "--multiline", "--follow", "--text", "--null",
    "--no-messages", "--byte-offset", "--column", "--vimgrep", "--json", "--pretty", "--stats", "--no-line-number",
    "--unrestricted"}
_GIT_PATTERN_OPTS = ("-S", "-G", "--grep")


def _pattern_args(s: Simple, any_word: bool = False) -> set[int]:
    """검색 명령(grep·rg·git log|show|diff)의 검색어 자리에 있는 공백 낀 인자 위치. 검색어는 명령으로 실행되지 않음.
    검색어 자리만: grep·rg 는 -e/--regexp 값, -e 가 없으면 첫 위치 인자 (rg -r·grep --label 처럼 글을 그대로 출력하는
    옵션 값은 빼지 않음 — 출력을 파일·셸로 넘겨 실행할 수 있음). git 은 -S·-G·--grep 값.
    경로(공백 낀 폴더)일 수도 있어 경로 판정용 text 에서는 빼지 않고 command_text 에서만 뺌.
    any_word: 공백 없는 검색어도 (runsummary 의 명령 낱말용 — grep rm 의 rm 은 명령이 아님).
    git 은 하위 명령이 바로 와야 함 (git -c core.pager=… 처럼 설정으로 실행하게 하는 것 제외)."""
    words = [(i, w) for i, w in enumerate(s.words) if isinstance(w, Word)]
    start = next((k for k, (_, w) in enumerate(words)
                  if not is_assign(w) and w.value not in _PREFIX), None)
    if start is None:
        return set()
    name, rest = _name(words[start][1]), words[start + 1:]
    if name == "git":
        if not rest or rest[0][1].value not in _GIT_SEARCH:
            return set()
        rest = rest[1:]
    elif name not in _SEARCH:
        return set()
    if any(_exec_opt(w.value) for _, w in rest):
        return set()
    targets = {i for i, w in enumerate(s.words) if i > 0 and isinstance(s.words[i - 1], str)}
    rest = [(i, w) for i, w in rest if i not in targets]
    found = set()
    if name == "git":
        for k, (i, w) in enumerate(rest):
            v = w.value
            if v in _GIT_PATTERN_OPTS and k + 1 < len(rest):
                found.add(rest[k + 1][0])
            elif v.startswith(("-S", "-G", "--grep=")) and len(v) > 2:
                found.add(i)
    else:
        flags = _GREP_FLAGS if name in ("grep", "egrep", "fgrep") else _RG_FLAGS
        by_e, ended, k = False, False, 0
        while k < len(rest):
            i, w = rest[k]
            v = w.value
            if not ended and v == "--":
                ended = True
            elif not ended and v in ("-e", "--regexp"):
                if k + 1 < len(rest):
                    found.add(rest[k + 1][0])
                by_e = True
                k += 1
            elif not ended and v.startswith("--regexp="):
                found.add(i)
                by_e = True
            elif not ended and v.startswith("--"):
                if v not in _SEARCH_LONG_FLAGS:
                    break  # 값을 받는 옵션일 수 있음 (--label 글 등) → 더 찾지 않음
            elif not ended and v.startswith("-") and len(v) > 1:
                short_flags, by_regexp, attached = v[1:].partition("e")
                if not all(c in flags for c in short_flags):
                    break
                if by_regexp:
                    if attached:
                        found.add(i)
                    elif k + 1 < len(rest):
                        found.add(rest[k + 1][0])
                        k += 1
                    by_e = True
            else:
                if not by_e:
                    found.add(i)
                break  # 첫 위치 인자만 검색어, 나머지는 파일 이름
            k += 1
    return {i for i, w in rest if i in found and (any_word or (w.quoted and any(ch.isspace() for ch in w.value)))}


_PLAIN = re.compile(r"[^\s'\"\\;&|<>()`]*")


def _q(value: str) -> str:
    """다시 판정할 글자로: 특수 문자가 없으면 그대로 (정규식이 ~·$HOME 앞의 따옴표에 막히지 않게)."""
    return value if value and _PLAIN.fullmatch(value) else shlex.quote(value)


def _render(s: Simple, run_all: bool, strict: bool = False, patterns: bool = False, mentions: bool = False,
            command_only: bool = False) -> str:
    """mentions: 따옴표로 감싼 검색어는 공백이 없어도 뺌 (grep -n '~/.ssh/id_rsa' notes 의 검색어는 경로가 아님, M4 판정 표)."""
    msg = set() if run_all else _message_args(s) | (_pattern_args(s, any_word=mentions) if patterns else set())
    first = s.words[0] if s.words else None
    file_input = (command_only and not run_all and isinstance(first, Word)
                  and first.value in _HEREDOC_WRITERS and not first.vars)
    parts = []
    leading = True  # 명령 이름 앞 자리 (do·then·sudo 같은 앞말·변수 대입만 지나옴)
    for i, w in enumerate(s.words):
        if isinstance(w, str):
            parts.append(w)
            continue
        target = i > 0 and isinstance(s.words[i - 1], str)  # > 파일 · < 파일
        assign = leading and not target and is_assign(w)
        leading = leading and (target or assign or (w.value in _PREFIX and not w.quoted))
        here_text = file_input and i > 0 and s.words[i - 1] == "<<<"
        if here_text:
            parts[-1] += "''"
            parts.extend(_q(v) for v in w.vars)
        elif not run_all and w.quoted and i in msg and not target:
            # 글은 빼고 그 안의 변수 확장만 남김 (비밀값 변수 읽기는 그대로 판정)
            parts.append(" ".join(_q(v) for v in w.vars) or "''")
        elif target:  # 연산자에 붙여 씀 (>/dev/null·>&1 을 guard 가 원문처럼 알아보게)
            parts[-1] += _q(w.value)
        elif assign:
            # `이름=` 은 따옴표 밖에: 통째로 감싸면('out=$()') 다시 읽을 때 대입이 아니라 이름이 `out=$()` 인 명령이 됨
            name, _, value = w.value.partition("=")
            parts.append(f"{name}={_q(value) if value else ''}")
        else:
            parts.append(_q(w.value))
    if run_all or (strict and s.heredocs and _head(s)[0] not in _HEREDOC_WRITERS):
        parts += ["\n" + body for body in s.heredocs]
    return " ".join(parts)


def _dynamic(s: Simple) -> bool:
    """명령 이름이 변수·명령 치환이면 무엇을 실행할지 모름 ("$SHELL" <<'EOF' …, read a b <<'EOF' … 뒤 $a $b)."""
    for w in s.words:
        if isinstance(w, str):
            return False
        if is_assign(w) or w.value in _PREFIX:
            continue
        return bool(w.vars) or "$()" in w.value
    return False


def _groups(simples: list[Simple]) -> list[list[Simple]]:
    """파이프로 이어진 명령 묶음 (&&·||·;·줄바꿈으로 나뉨)."""
    groups, group = [], []
    for s in simples:
        group.append(s)
        if s.sep not in ("|", "|&"):
            groups.append(group)
            group = []
    if group:
        groups.append(group)
    return groups


def _sanitize(cmd: str, depth: int, strict: bool = False, mentions: bool = False, parts: list | None = None) -> Executed:
    """mentions: 검색어·메시지 글을 모두 뺀 글자를 text 로도 씀 (M4 판정 표). parts: 주면 묶음마다 Executed 를 넣음."""
    if depth > MAX_DEPTH:
        raise Unparsed("depth")
    simples, subs = lex(cmd)
    if any(_dynamic(s) for s in simples):  # 빼 둔 글이 변수를 거쳐 실행될 수 있음 → 아무것도 빼지 않음
        raise Unparsed("dynamic")
    out, cmd_out, exec_texts = [], [], []
    for g in _groups(simples):
        run_all = any(_is_exec(s) for s in g)  # 셸·인터프리터에 파이프로 넘기면 앞 명령의 글도 코드
        texts = [_render(s, run_all, strict, patterns=mentions, mentions=mentions) for s in g]
        if run_all:
            exec_texts.append(" | ".join(texts))
        g_out, g_cmd = [], []
        for s, text in zip(g, texts):
            end = f" {s.sep} " if s.sep and s.sep != "\n" else "\n"
            g_out.append(text + end)
            g_cmd.append(_render(s, run_all, strict, patterns=True, mentions=mentions, command_only=True) + end)
        out += g_out
        cmd_out += g_cmd
        if parts is not None:
            last = f" {g[-1].sep} " if g[-1].sep and g[-1].sep != "\n" else "\n"
            body = "".join(g_out)[:-len(last)] if last else "".join(g_out)
            parts.append(Executed(body, [" | ".join(texts)] if run_all else [], "".join(g_cmd)[:-len(last)]))
    for inner in subs:
        e = _sanitize(inner, depth + 1, strict, mentions, parts)
        out.append(e.text + "\n")
        cmd_out.append(e.command_text + "\n")
        exec_texts += e.exec_texts
    return Executed("".join(out).rstrip("\n"), exec_texts, "".join(cmd_out).rstrip("\n"))


def mentions_removed(command: str) -> tuple[Executed, list[Executed]] | None:
    """(줄 전체, 묶음마다) 판정할 글자: 실행되지 않는 메시지 글과 따옴표로 감싼 검색어를 모두 뺌 (M4 판정 표).
    못 읽거나 명령 이름이 변수면 None (원문으로 판정해야 함)."""
    parts: list[Executed] = []
    try:
        whole = _sanitize(command, 0, mentions=True, parts=parts)
    except (Unparsed, RecursionError):
        return None
    return whole, parts


@dataclass
class Command:
    """실행되는 단순 명령 하나 (M4). argv: 리다이렉트를 뺀 낱말(따옴표를 푼 값, 앞의 변수 대입 제외),
    literal: argv 낱말마다 변수·명령 치환이 없는지, redirections: (연산자, 대상), interpreter_input: 셸·인터프리터에
    heredoc 으로 들어가는 글 (없으면 None), sep: 뒤 명령과의 연결 (|·&&·;…).
    quoted·redirect_quoted: argv 낱말·리다이렉트 대상마다 따옴표·역슬래시가 있었는지 (셸은 따옴표 없는 앞의 ~ 만 펼침)."""
    argv: list
    literal: list
    redirections: list
    interpreter_input: str | None = None
    sep: str = ""
    quoted: list = field(default_factory=list)
    redirect_quoted: list = field(default_factory=list)
    assigns: list = field(default_factory=list)  # 명령 앞의 변수 대입 낱말 (GIT_CONFIG=x git …)


@dataclass
class Parsed:
    commands: list          # 명령 치환·프로세스 치환 속 명령도 포함 (바깥 명령 뒤에)
    incomplete: bool = False  # 못 읽음·명령 이름이 변수·동적 코드 실행 → 원문으로 판정해야 함


_DYNAMIC_EXEC = {"eval", "source", "."}


def _command(s: Simple) -> Command:
    argv, literal, redirs, quoted, rquoted, assigns = [], [], [], [], [], []
    words = s.words
    leading = True
    for i, w in enumerate(words):
        if isinstance(w, str):
            if w not in ("<<", "<<-"):
                nxt = words[i + 1] if i + 1 < len(words) and not isinstance(words[i + 1], str) else None
                redirs.append((w, nxt.value if nxt else ""))
                rquoted.append(bool(nxt and nxt.quoted))
            continue
        if i > 0 and isinstance(words[i - 1], str) and words[i - 1] not in ("<<", "<<-"):
            continue  # 리다이렉트 대상 (heredoc 구분자는 lex 가 낱말로 넣지 않음)
        if leading and is_assign(w):
            assigns.append(w.value)
            continue
        leading = False
        argv.append(w.value)
        literal.append(not w.vars and "$()" not in w.value)
        quoted.append(w.quoted)
    name = _head(s)[0]
    run = name is not None and (_EXEC.fullmatch(name) is not None)
    return Command(argv, literal, redirs, "\n".join(s.heredocs) if run and s.heredocs else None, s.sep,
                   quoted, rquoted, assigns)


def _dynamic_code(c: Command) -> bool:
    """실행할 코드가 변수에서 옴 (eval "$X" · bash -c "$CMD" · source "$F")."""
    if not c.argv:
        return False
    name = c.argv[0].rsplit("/", 1)[-1]
    return (name in _DYNAMIC_EXEC or bool(_EXEC.fullmatch(name))) and not all(c.literal[1:])


def parse(command: str) -> Parsed:
    """typed 단순 명령 목록 (M4 판정 표). 못 읽으면 incomplete (원문으로 판정)."""
    out: list[Command] = []
    try:
        pending = [(command, 0)]
        while pending:
            cmd, depth = pending.pop(0)
            if depth > MAX_DEPTH:
                raise Unparsed("depth")
            simples, subs = lex(cmd)
            if any(_dynamic(s) for s in simples):
                return Parsed(out, True)
            out += [_command(s) for s in simples]
            pending += [(sub, depth + 1) for sub in subs]
    except (Unparsed, RecursionError):
        return Parsed(out, True)
    return Parsed(out, any(_dynamic_code(c) for c in out))


def executed(command: str, strict: bool = False, *, mentions: bool = False) -> Executed:
    """strict: heredoc 본문은 cat·tee 로 쓰는 것만 글로 봄 (psql·mysql 처럼 표준 입력을 실행할 수 있는 명령의
    본문은 남김). mentions: 따옴표로 감싼 검색어는 공백이 없어도 판정 글자에서 뺌."""
    try:
        return _sanitize(command, 0, strict, mentions=mentions)
    except (Unparsed, RecursionError):
        return Executed(command, [command], command)
