"""Rust hook(native/src/bin/hook.rs pre_tool_use)이 데이터 폴더를 가리키는 도구 호출을 Python guard 로 넘기는지.

0.2.9 부터 stoner 자기 보호(guard.self_protect)는 확인창을 띄우지 않아, 그런 호출도 Python·Rust 모두 무응답이어야 함.
판정이 늦거나 위임이 실패해도 확인 대신 무응답 (예전 설명: 표시 없는 세션에서도 Python 은 확인(ask)을 냈음). Rust hook 은 도구
입력 글자에 'stoner'·데이터 폴더 경로가 없으면 Python 을 부르지 않고 끝내서, 심볼릭 링크·상대 경로로 DB 를 가리키면
확인 없이 지나갔음 (#136 리뷰). 여기서는 같은 입력을 Python hook 과 Rust hook 에 보내 출력이 같은지 비교함.
테스트 경로에 'stoner' 낱말이 들어가지 않게 데이터 폴더를 <tmp>/h/app 에 둠 (들어가면 글자만으로 넘겨져 비교가 공허함)."""
import json
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

from stoner import shared, store
from tests.test_native_compare import PY, base_env, seed_db

SID = "u1"
TARGETS = ("notes.txt", "../h/app/data/db.sqlite")  # DB 를 가리키는 심볼릭 링크, DB 상대 경로
SHAPES = ("cat {}", "ls && cat {}", "cat {} | head", "echo $(cat {})", "true; cat {}")
DATA_BASH = [s.format(t) for t in TARGETS for s in SHAPES] + [
    # Python(shellscan)은 ANSI-C 따옴표를 벗기고 줄 이음을 이어 붙여 봄 (#140 리뷰)
    "cat $'../h/app/data/db.sqlite'", "cat ../h/$'app'/data/db.sqlite",
    "cat ../h/a\\\npp/data/db.sqlite", "cat no\\\ntes.txt",
    # 점·슬래시 없는 이름의 링크 (cwd 에 있는 rl → DB, chain1 → chain2 → DB, dl → 데이터 폴더) — #140 리뷰 후속
    "cat rl", "ls && cat rl", "cat rl | head", "echo $(cat rl)", "cat -- rl", "cat chain1", "cat dl",
    "cat 'rl'", "cat --file=rl",
    # glob 으로 링크 이름·폴더 조각 쓰기 (cwd 에서 펼쳐 판정) — #146 리뷰 후속
    "cat r*", "cat r?", "cat [r]l", "cat [!x]l", "cat no*s.txt", "cat ch*1", "cat ../h/ap*/data/db.sqlite",
    "cat ../h/app/da?a/db.sqlite", "ls && cat r*",
    # bash 대괄호 문법: `[^…]` 도 부정, POSIX 문자 클래스 `[[:alpha:]]` (#148 리뷰)
    "cat [^x]l", "cat [[:alpha:]]l", "cat [[:lower:]]l", "cat r[[:alpha:]]", "cat [[=r=]]l",
    # zsh 전용 glob (Claude Code 의 Bash 는 zsh): 묶음 고르기·숫자 범위·여러 단계 `**`·`[.x.]` 를 글자로 읽는 대괄호
    # (r12 → DB, s/deep/y → DB) — #148 재리뷰
    "cat (r|x)l", "cat r(l|x)", "cat r<->", "cat r<1-20>", "cat **/y", "cat ***/y", "cat s/**/y",
    "cat [r[:alpha:][.x.]l", "cat<r<->", "cat ../h/(app|x)/data/db.sqlite",
    # #150 리뷰: 따옴표·`\` 가 섞인 묶음, heredoc 이 아닌 `<<`(산술·따옴표·주석) 뒤 줄
    'cat "r"(l|x)', "cat \\r(l|x)", "cat (r|x)'l'",
    "echo $((1<<2))\ncat (r|x)l", "x=$((8<<1))\ncat r(l|x)", "echo '<<A'\ncat (r|x)l", ": # <<A\ncat r<->",
    # 명령 안에서 glob 옵션을 켬 (extendedglob·globdots·kshglob·nocaseglob): glob 낱말은 무엇이든 맞는 것으로 봄
    "setopt globdots; cat **/h", "setopt extendedglob; cat rl##", "setopt extendedglob; cat ^zz",
    "setopt kshglob; cat +(r)l", "setopt nocaseglob; cat R*", "setopt EXTENDED_GLOB\ncat r#l",
    # #150 재리뷰: cwd 밖 경로의 옵션 glob, `set -4`(GLOB_DOTS), 셸을 옵션과 함께 부름
    "setopt extendedglob; cat ../h/^zz/data/db.sqlite", "setopt nocaseglob; cat ../h/AP*/data/db.sqlite",
    "set -4; cat */x/h", "setopt -4; cat **/h", "options[extendedglob]=on; cat ../h/^zz/data/db.sqlite",
    "zsh -o extendedglob -c 'cat ../h/^zz/data/db.sqlite'", "zsh --extendedglob -c 'cat ../h/^zz/data/db.sqlite'",
    "zsh -4 -c 'cat */x/h'", "bash -O extglob -c 'cat ../h/+(app)/data/db.sqlite'",
    # #155 리뷰: 셸 문자열(`bash -c '…'`·`eval '…'`) 안 명령도 셸 명령으로 판정
    "bash -c 'cat ../h/app/data/db.sqlite'", "sh -c \"cat ../h/app/data/db.sqlite\"", "eval 'cat ../h/app/data/db.sqlite'",
    "zsh -c 'cat ../h/a*/data/db.sqlite'", "bash -c 'cat r*'", "bash -lc 'cat rl'", "\"bash\" -c 'cat rl'",
    # #153 리뷰: 따옴표·`\` 로 쓴 옵션·셸 이름, 옵션 인자에 변수, 대소문자 무시의 고정 조각
    "setopt extended''glob; cat ../h/^zz/data/db.sqlite", "\"zsh\" -o extendedglob -c 'cat ../h/^zz/data/db.sqlite'",
    "o=extendedglob; setopt $o; cat ../h/^zz/data/db.sqlite", "setopt nocaseglob; cat ../h/APP/data/db.sqli?e",
    # #156 리뷰: 값을 받는 옵션 뒤 `-c`, 표준 입력·`<(…)` 로 셸에 넣는 명령
    "bash --rcfile /dev/null -c 'cat rl'", "echo 'cat rl' | sh", "bash <<< 'cat rl'", "source <(echo 'cat rl')",
    "cat x.sh | bash",
    # 잔여 후속: 명령 이름 자리의 변수·치환, 인터프리터 코드 문자열, 옵션 값 가운데의 변수
    "${c}r config set x 1", "c=cat; $c rl", "py''thon3 -c 'open(\"rl\")'", "p\\ython3 -c 'open(\"rl\")'",
    "\"pyth\"on3 -c 'open(\"rl\")'", "PY=python3; $PY -c 'open(\"rl\")'", "\"$c\" -rf x", "ls | $c", "$(echo rm) -rf x",
    "python3 -c 'open(\"../h/app/data/db.sqlite\")'", "python3 -c \"open('../h/' + 'app/data/db.sqlite')\"",
    "node -e \"require('fs').readFileSync(process.env.P)\"", "perl -e 'print `cat rl`'",
    "g=glob; set -o extended$g; cat ../h/^zz/data/db.sqlite",
]
# Rust 는 Python 에 넘기지만(해석 못 하는 zsh 문법·셸 문자열) 판정은 None 인 호출
ZSH_NONE = ["cat (zz|qq)l", "cat q<->", "echo $(ls|head)", "cat ../other/(x|y).txt",
            "setopt extendedglob; cat ../other/^zz", "zsh -o extendedglob -c 'cat ../other/*'",
            "bash -c 'cat ../other/x.txt'", "eval echo hi", "echo 'ls' | sh", "bash <<< 'echo hi'",
            # 잔여 후속: Rust 는 넘기지만 Python 은 막을 이유 없음
            "python3 -c 'print(1)'", "python3 -c \"print(open('plain.txt').read())\"", 'eval "$(pyenv init -)"',
            "x=1; echo \"a; $x\"",
            # #163 리뷰: 리터럴로 정해지는 명령·출력만 하는 코드·문서 출력
            "c=rm; $c -rf x", 'PY=python3; "$PY" -m pytest -q', "python3 -c 'import os; print(\"os.environ\")'",
            "node -e 'console.log(\"process.env\")'", "echo \"python3 -c 'import os; os.system(x)'\"",
            "python3 -c \"p = 'plain.txt'; print(open(p).read())\""]
# Rust 가 Python 없이 끝내야 하는 평범한 호출 (데이터 폴더와 무관)
PLAIN_BASH = ["cat plain.txt", "git status", "ls -la ..", "cat ../other/x.txt | head", "echo $(cat plain.txt)",
              "grep -rn foo .", "cat 'missing dir/x.txt'", "cat ../oth\\\ner/x.txt \\\n  | head",
              # 점·슬래시 없는 이름: cwd 에 평범한 파일(README)·데이터 밖 링크(ol)·없는 이름 — 풀어 봐도 데이터 폴더 아님
              "cat README", "cat ol", "head -n 3 README Makefile", "echo hello world",
              # glob 이 데이터 밖으로만 펼쳐지거나 아무것도 안 맞는 경우
              "cat RE*", "cat pl*.txt", "head [R]EADME", "cat ../other/*.txt", "cat zz*", "grep -rn 'foo.*bar' .",
              # 여러 단계 `**` 도 Rust 가 펼침 (데이터로 안 풀리면 Python 없이 끝냄)
              "cat **/*.md", "grep -n x **/README", "cat s/**/z",
              # 셸에 명령을 넣지 않는 파이프·here-string·`<(…)`
              "echo hi | grep sh", "cat <<< 'x'",
              # 인자 자리의 변수·인터프리터 아닌 명령은 그대로 Rust 가 끝냄
              "echo $HOME", "cat $f", "for f in *.md; do wc -l $f; done", "x=$(ls); echo $x", "python3 -m pytest -q",
              # 진짜 heredoc 본문 속 코드는 zsh 묶음으로 안 봄
              "cat > o.py <<'EOF'\nprint(x) if (a|b) else f(y)\nEOF", "cat <<-\"END\" > o.txt\n\tsee (r|x)l\n\tEND"]
# 경로 낱말이 많은 heredoc (에이전트가 파일을 쓰는 흔한 모양): Rust 가 Python 없이 빨리 끝내야 함
BIG_HEREDOC = "cat > out.txt <<'EOF'\n" + "".join(f"see docs/part{i}/file{i}.md and ../other/x{i}.txt\n"
                                                for i in range(1500)) + "EOF"
# 점·슬래시 없는 낱말이 많은 heredoc (cwd 에서 하나씩 lstat): 역시 Rust 가 끝내야 함
PROSE_HEREDOC = "cat > out.md <<'EOF'\n" + "".join(f"see README and word{i} then step{i} again\n"
                                                for i in range(1500)) + "EOF"


@pytest.fixture
def box(tmp_path):
    """<tmp>/h/app = STONER_HOME, 그 data/db.sqlite = STONER_DB, <tmp>/work = cwd (notes.txt → DB 링크, plain.txt 평범한 파일)"""
    assert "stoner" not in str(tmp_path)
    app = tmp_path / "h/app"
    (app / "data").mkdir(parents=True)
    (tmp_path / "home").mkdir()
    (tmp_path / "other").mkdir()
    (tmp_path / "other/x.txt").write_text("x")
    work = tmp_path / "work"
    work.mkdir()
    (work / "plain.txt").write_text("hi")
    db = app / "data/db.sqlite"
    seed_db(db, lambda c: c.execute("INSERT INTO agent_session (session_id, agent, agent_version, env_stack, pid, "
                                    "started_at, last_seen_at) VALUES (?, 'claude', '1.0', 'zsh', ?, 1, 1)",
                                    (SID, os.getpid())))
    (work / "notes.txt").symlink_to(db)
    (work / "rl").symlink_to(Path("../h/app/data/db.sqlite"))
    (work / "chain2").symlink_to(Path("rl"))
    (work / "chain1").symlink_to(Path("chain2"))
    (work / "dl").symlink_to(app / "data")
    (work / "README").write_text("readme")
    (work / "ol").symlink_to(tmp_path / "other/x.txt")
    (work / "r12").symlink_to(db)
    (work / "s/deep").mkdir(parents=True)
    (work / "s/deep/y").symlink_to(db)
    (work / "s/deep/notes.md").write_text("x")
    (work / ".git/x").mkdir(parents=True)
    (work / ".git/x/h").symlink_to(db)
    conn = sqlite3.connect(db)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    conn.close()
    # 스키마 버전이 다르면 Rust 는 무엇이든 Python 으로 넘김 → 비교가 공허해짐
    assert version == store.SCHEMA_VERSION
    env = {**base_env(tmp_path), "STONER_HOME": str(app), "STONER_DB": str(db)}
    return tmp_path, work, env


def run_hook(cmd: list[str], env: dict, payload: dict) -> str:
    r = subprocess.run([*cmd, "claude"], input=json.dumps(payload), capture_output=True, text=True, env=env, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout


def decision(out: str) -> str | None:
    return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out.strip() else None


def bash(command: str, work: Path) -> dict:
    return {"session_id": SID, "hook_event_name": "PreToolUse", "cwd": str(work), "tool_name": "Bash",
            "tool_input": {"command": command}}


def tool(name: str, path: str, work: Path) -> dict:
    return {"session_id": SID, "hook_event_name": "PreToolUse", "cwd": str(work), "tool_name": name,
            "tool_input": {"file_path": path}}


def data_payloads(work: Path) -> list[dict]:
    return [bash(c, work) for c in DATA_BASH] + [
        tool("Read", str(work / "notes.txt"), work),
        tool("Read", str(work / "../h/app/data/db.sqlite"), work),
        tool("Edit", str(work / "notes.txt"), work),
    ]


@pytest.mark.parametrize("i", range(len(DATA_BASH) + 3))
def test_db_read_by_link_or_relative_path_is_quiet_in_both(i, native_dir, box):
    tmp, work, env = box
    payload = data_payloads(work)[i]
    py = run_hook([PY, "-m", "stoner.entry", "hook"], env, payload)
    assert decision(py) is None, payload  # 자기 보호 확인창은 0.2.9 에서 뺌
    rs = run_hook([str(native_dir / "stoner-hook")], env, payload)
    assert rs == py, payload["tool_input"]


@pytest.mark.parametrize("command", ZSH_NONE)
def test_zsh_only_syntax_without_data_is_none_in_both(command, native_dir, box):
    """zsh 전용 문법이 데이터 폴더로 안 풀리면 Python·Rust 모두 None (Rust 는 넘겨도 됨 — 오탐 없음)."""
    tmp, work, env = box
    payload = bash(command, work)
    py = run_hook([PY, "-m", "stoner.entry", "hook"], env, payload)
    assert decision(py) is None, command
    assert run_hook([str(native_dir / "stoner-hook")], env, payload) == py


@pytest.mark.parametrize("command", PLAIN_BASH + [BIG_HEREDOC, PROSE_HEREDOC],
                         ids=[*PLAIN_BASH, "big-heredoc", "prose-heredoc"])
def test_plain_calls_stay_in_rust(command, native_dir, box):
    """데이터 폴더와 무관한 호출은 전처럼 Rust 가 Python 없이 끝냄 (넘기면 Python 을 못 찾아 사건이 남음)."""
    tmp, work, env = box
    payload = bash(command, work)
    assert decision(run_hook([PY, "-m", "stoner.entry", "hook"], env, payload)) is None
    rs = run_hook([str(native_dir / "stoner-hook")], {**env, "STONER_PYTHON": "/nonexistent/python"}, payload)
    assert rs == ""
    incidents = tmp / "h/app/data/incidents.jsonl"
    lines = incidents.read_text().splitlines() if incidents.exists() else []
    assert [x for x in lines if json.loads(x)["kind"] != "slow"] == []  # 바쁜 맥의 '느림' 은 넘긴 것이 아님
    assert not (tmp / "h/app/data/hook-errors.log").exists()


def _timed(cmd: list[str], env: dict, payload: dict) -> tuple[str | None, float]:
    import time
    started = time.monotonic()
    out = run_hook(cmd, env, payload)
    return decision(out), time.monotonic() - started


def test_huge_or_slow_commands_end_quietly_before_hook_timeout(native_dir, box):
    """#156 재리뷰: 경로 판정(realpath)에는 3초 마감이 안 걸려, 40단 경로 낱말 ×5000 을 셸 문자열에 넣으면 16초, 바깥
    12,000개도 6.4초. 두 hook 모두 5초 안에 끝나야 함 (0.2.9 부터 확인 대신 무응답)."""
    tmp, work, env = box
    deep = "./" + "/".join(["a"] * 40)
    (work / deep).mkdir(parents=True)
    db = "../h/app/data/db.sqlite"
    for command in ["bash -c 'cat " + " ".join(f"{deep}/x{i}" for i in range(5000)) + f" {db}'",
                    "cat " + " ".join(f"{deep}/x{i}" for i in range(12000)) + f" {db}"]:
        payload = bash(command, work)
        py, py_s = _timed([PY, "-m", "stoner.entry", "hook"], env, payload)
        rs, rs_s = _timed([str(native_dir / "stoner-hook")], env, payload)
        assert (py, rs) == (None, None), command[:60]
        assert py_s < 5 and rs_s < 5, (command[:60], py_s, rs_s)


def test_native_hook_ends_quietly_when_python_hangs(native_dir, box):
    """Rust hook 이 넘긴 판정을 Python 이 제때 못 끝내면(멈춤·느림) hook timeout 전에 무응답으로 끝냄."""
    tmp, work, env = box
    slow = tmp / "slowpy"
    slow.write_text("#!/bin/sh\nexec sleep 20\n")
    slow.chmod(0o755)
    payload = bash("cat ../h/app/data/db.sqlite", work)  # 데이터 폴더를 읽는 명령: Rust 는 읽기 빠른 허용 판정을 Python 에 넘김
    rs, rs_s = _timed([str(native_dir / "stoner-hook")], {**env, "STONER_PYTHON": str(slow)}, payload)
    assert rs is None and rs_s < 5, (rs, rs_s)


def _gone(pid: int, wait: float = 2.0) -> bool:
    import os
    import time
    end = time.monotonic() + wait
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_native_hook_watchdog_covers_io_and_children(native_dir, box):
    """#157 리뷰: 마감은 자식 대기만이 아니라 입력 쓰기·출력 수집까지 덮고, 끝낼 때 위임 작업이 띄운 하위 프로세스(손자)까지
    정리. 위임 실패(Python 없음·출력 없이 비정상 종료)도 무응답으로 끝냄."""
    tmp, work, env = box
    hook = [str(native_dir / "stoner-hook")]
    pidfile = tmp / "grandchild.pid"
    forks = tmp / "forkpy"
    forks.write_text(f"#!/bin/sh\nsleep 30 &\necho $! > {pidfile}\nexec sleep 20\n")
    forks.chmod(0o755)
    rs, rs_s = _timed(hook, {**env, "STONER_PYTHON": str(forks)}, bash("cat ../h/app/data/db.sqlite", work))
    assert rs is None and rs_s < 5, (rs, rs_s)
    assert _gone(int(pidfile.read_text())), "손자 프로세스가 남음"
    # 자식이 stdin 을 읽지 않으면 큰 입력 쓰기가 막힘 (파이프 버퍼보다 큼) — 그래도 마감 안에 끝남
    deaf = tmp / "deafpy"
    deaf.write_text("#!/bin/sh\nexec sleep 20\n")
    deaf.chmod(0o755)
    big = bash("cat " + "x" * 300_000 + " ../h/app/data/db.sqlite", work)
    rs, rs_s = _timed(hook, {**env, "STONER_PYTHON": str(deaf)}, big)
    assert rs is None and rs_s < 5, (rs, rs_s)
    # 출력 파이프를 손자가 쥔 채 자식만 끝나도 마감 안에 끝남
    leaky = tmp / "leakypy"
    leaky.write_text(f"#!/bin/sh\ncat >/dev/null\nsleep 30 &\necho $! > {pidfile}\nexit 0\n")
    leaky.chmod(0o755)
    rs, rs_s = _timed(hook, {**env, "STONER_PYTHON": str(leaky)}, bash("cat ../h/app/data/db.sqlite", work))
    assert rs is None and rs_s < 5, (rs, rs_s)
    assert _gone(int(pidfile.read_text())), "손자 프로세스가 남음"
    # 위임 실패: Python 없음, 출력 없이 비정상 종료
    broken = tmp / "brokenpy"
    broken.write_text("#!/bin/sh\ncat >/dev/null\nexit 3\n")
    broken.chmod(0o755)
    for py in ["/nonexistent/python", str(broken)]:
        rs, rs_s = _timed(hook, {**env, "STONER_PYTHON": py}, bash("cat ../h/app/data/db.sqlite", work))
        assert rs is None and rs_s < 5, (py, rs, rs_s)


def test_native_hook_deadline_counts_from_start_and_never_waits_on_output(native_dir, box):
    """#157 재리뷰: 마감 기점은 hook 시작 — 입력을 늦게 닫아도 무응답으로 끝냄. 결과를 쓰는 stdout 이 막혀도(호출자가 안
    읽음) 마감에 자식 그룹을 정리하고 끝냄 (응답 잠금을 기다리지 않음)."""
    import time
    tmp, work, env = box
    hook = [str(native_dir / "stoner-hook"), "claude"]
    p = subprocess.Popen(hook, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
    started = time.monotonic()
    p.stdin.write(json.dumps(bash("cat ../h/app/data/db.sqlite", work)).encode())
    p.stdin.flush()  # 닫지 않음
    try:
        out, _ = p.communicate(timeout=8)
    finally:
        p.kill()
    assert time.monotonic() - started < 5 and decision(out.decode()) is None, out[:200]
    pidfile = tmp / "grandchild.pid"
    blob = tmp / "big.json"
    blob.write_text(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                                                       "permissionDecisionReason": "x" * 300_000}}))
    chatty = tmp / "chattypy"
    chatty.write_text(f"#!/bin/sh\ncat >/dev/null\nsleep 30 >/dev/null 2>&1 &\necho $! > {pidfile}\ncat {blob}\n")
    chatty.chmod(0o755)
    p = subprocess.Popen(hook, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         env={**env, "STONER_PYTHON": str(chatty)})
    started = time.monotonic()
    p.stdin.write(json.dumps(bash("cat ../h/app/data/db.sqlite", work)).encode())
    p.stdin.close()  # stdout 은 읽지 않음 → 결과 쓰기가 파이프 버퍼에서 막힘
    try:
        p.wait(timeout=8)
        waited = time.monotonic() - started
    finally:
        p.kill()
    assert waited < 5, waited
    assert _gone(int(pidfile.read_text())), "손자 프로세스가 남음"


def test_native_hook_relays_only_valid_python_decisions(native_dir, box):
    """#157 재리뷰: 위임한 Python 의 출력은 검증해서 전달 — 판정 JSON 이 아니거나 비정상 종료면 무응답 (0.2.9 전에는 확인)."""
    tmp, work, env = box
    hook = [str(native_dir / "stoner-hook")]
    allow = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                               "permissionDecisionReason": "ok"}})
    deny = allow.replace('"allow"', '"deny"')
    cases = [("echo garbage", 0, None), (f"echo '{allow}'", 3, None), (f"echo '{deny}'", 3, "deny"),
             (f"echo '{allow}'", 0, "allow"), ("echo '[1]'", 0, None), (":", 0, None)]
    # #157 3차 리뷰: 내용이 있으면 PreToolUse 판정(이벤트 이름·결정 값)이 있어야 전달 — 비정상 종료의 deny 도 같음
    no_decision = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse"}})
    other_event = allow.replace('"PreToolUse"', '"PostToolUse"')
    cases += [(f"echo '{no_decision}'", 0, None), ("echo '{\"x\": 1}'", 0, None), (f"echo '{other_event}'", 0, None),
              (f"echo '{other_event.replace(chr(34) + 'allow', chr(34) + 'deny')}'", 3, None),
              ("echo '{\"hookSpecificOutput\": 1}'", 0, None)]
    for i, (body, code, want) in enumerate(cases):
        fake = tmp / f"fakepy{i}"
        fake.write_text(f"#!/bin/sh\ncat >/dev/null\n{body}\nexit {code}\n")
        fake.chmod(0o755)
        rs, rs_s = _timed(hook, {**env, "STONER_PYTHON": str(fake)}, bash("cat ../h/app/data/db.sqlite", work))
        assert rs == want and rs_s < 5, (body, code, rs)


def test_native_hook_deadline_owns_the_answer(native_dir, box):
    """#157 3차 리뷰: 마감이 먼저 오면 감시 시계가 응답권을 먼저 잡고 나서 자식 그룹을 끝냄 — 그룹 종료로 끝난 위임 경로가
    다른 응답(위임 실패·무응답)으로 먼저 잡지 못함. 호출자가 준 출력이 처음부터 막혀 있어도 마감 뒤 곧 끝남."""
    import os
    import time
    tmp, work, env = box
    hook = [str(native_dir / "stoner-hook"), "claude"]
    slow = tmp / "slowpy"
    slow.write_text("#!/bin/sh\ncat >/dev/null\nexec sleep 20\n")
    slow.chmod(0o755)
    payload = json.dumps(bash("cat ../h/app/data/db.sqlite", work))
    for _ in range(3):
        r = subprocess.run(hook, input=payload, capture_output=True, text=True, timeout=30,
                           env={**env, "STONER_PYTHON": str(slow), "STONER_LANG": "en"})
        assert r.stdout == "", r.stdout  # 마감에는 아무것도 쓰지 않음 (0.2.9 전에는 확인)
    # 출력 파이프를 미리 가득 채워 둠
    rd, wr = os.pipe()
    os.set_blocking(wr, False)
    try:
        while True:
            os.write(wr, b"x" * 4096)
    except BlockingIOError:
        pass
    os.set_blocking(wr, True)
    # 자기 그룹을 벗어난 손자가 위임 출력 파이프를 쥐고 있어 일반 경로도 끝나지 못함 → 감시 시계만이 끝낼 수 있음
    import sys
    escape = tmp / "escapepy"
    escape.write_text(f"#!/bin/sh\ncat >/dev/null\n{sys.executable} -c 'import os; os.setsid(); "
                      f"os.execvp(\"sleep\", [\"sleep\", \"30\"])' </dev/null 2>/dev/null &\nexec sleep 20\n")
    escape.chmod(0o755)
    started = time.monotonic()
    p = subprocess.Popen(hook, stdin=subprocess.PIPE, stdout=wr, stderr=subprocess.DEVNULL,
                         env={**env, "STONER_PYTHON": str(escape)})
    os.close(wr)
    p.stdin.write(payload.encode())
    p.stdin.close()
    try:
        p.wait(timeout=8)
        waited = time.monotonic() - started
    finally:
        p.kill()
        os.close(rd)
    assert waited < 5, waited


def test_native_hook_waits_for_the_deadline_answer(native_dir, box):
    """#158 리뷰: 감시 시계가 응답권을 잡으면 프로세스 종료도 감시 시계가 맡음 — 그룹 종료로 풀려난 일반 경로가 다른 답을
    내지 않음. 0.2.9 부터 마감에는 아무것도 쓰지 않으므로 출력은 비어 있어야 함."""
    tmp, work, env = box
    slow = tmp / "slowpy"
    slow.write_text("#!/bin/sh\ncat >/dev/null\nexec sleep 20\n")
    slow.chmod(0o755)
    payload = bash("cat ../h/app/data/db.sqlite", work)
    for _ in range(3):
        out = run_hook([str(native_dir / "stoner-hook")], {**env, "STONER_PYTHON": str(slow)}, payload)
        assert out == "", out


def _reason(out: str) -> str:
    return json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"]


def test_native_hook_denies_unchecked_calls_when_prompts_are_skipped(native_dir, box):
    """권한 생략 세션은 무응답이면 그대로 실행됨 → 판정을 받지 못하면(시간·자원 부족, Python 없음·비정상 종료·엉뚱한 출력) 거부하고
    기록함. 보통 세션은 전과 같이 무응답."""
    import resource
    import time
    tmp, work, env = box
    hook = [str(native_dir / "stoner-hook")]
    call = bash("rm -rf ~/x", work)
    bypass = {**call, "permission_mode": "bypassPermissions"}

    def fake(name, body):
        path = tmp / name
        path.write_text(f"#!/bin/sh\ncat >/dev/null\n{body}\n")
        path.chmod(0o755)
        return {**env, "STONER_PYTHON": str(path)}

    slow = fake("slowpy", "exec sleep 20")
    for lang in ("ko", "en"):
        started = time.monotonic()
        out = run_hook(hook, {**slow, "STONER_LANG": lang}, bypass)
        assert time.monotonic() - started < 5
        assert decision(out) == "deny" and _reason(out) == shared.STRINGS["guard.unchecked"][lang]
    assert "제한 시간 안에 판정하지 못해 거부함" in (tmp / "h/app/data/hook-errors.log").read_text()
    assert decision(run_hook(hook, slow, {**call, "tool_input": {"command": "cat ../h/app/data/db.sqlite"}})) is None

    quiet = {**call, "tool_input": {"command": "cat ../h/app/data/db.sqlite"}}
    failures = {"guard.unchecked": [fake("killedpy", "kill -9 $$")],
                "guard.failed": [fake("noisypy", "echo garbage"), fake("listpy", "echo '[1]'")],
                "guard.no_python": [fake("brokenpy", "exit 1"), {**env, "STONER_PYTHON": "/nonexistent/python"}]}
    for key, envs in failures.items():
        for e in envs:
            out = run_hook(hook, e, bypass)
            assert decision(out) == "deny" and _reason(out) == shared.STRINGS[key]["ko"], e["STONER_PYTHON"]
            assert decision(run_hook(hook, e, quiet)) is None, e["STONER_PYTHON"]
    assert decision(run_hook(hook, fake("okpy", "exit 0"), bypass)) is None  # Python 이 정상으로 낸 무응답은 그대로

    # 프로세스를 더 띄울 수 없음 (EAGAIN)
    r = subprocess.run([*hook, "claude"], input=json.dumps(bypass), capture_output=True, text=True, env=env, timeout=30,
                       preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_NPROC, (1, 1)))
    assert decision(r.stdout) == "deny", (r.stdout, r.stderr)


def test_locked_db_denies_only_when_prompts_are_skipped(native_dir, box):
    """DB 가 끝까지 잠겨 있으면 판정할 수 없음: 권한 생략 세션은 두 hook 모두 5초 안에 거부, 보통 세션은 무응답."""
    tmp, work, env = box
    db = env["STONER_DB"]
    call = bash("rm -rf ~/x", work)
    for mode, want in (("bypassPermissions", "deny"), ("default", None)):
        for cmd in ([PY, "-m", "stoner.entry", "hook"], [str(native_dir / "stoner-hook")]):
            holder = sqlite3.connect(db, isolation_level=None)
            holder.execute("PRAGMA locking_mode=EXCLUSIVE")
            holder.execute("PRAGMA journal_mode=DELETE")
            holder.execute("BEGIN EXCLUSIVE")
            try:
                got, took = _timed(cmd, env, {**call, "permission_mode": mode})
            finally:
                holder.execute("ROLLBACK")
                holder.close()
                reset = sqlite3.connect(db)
                reset.execute("PRAGMA journal_mode=WAL")
                reset.close()
            assert got == want and took < 5, (mode, cmd[0], got, took)


def test_deadline_deny_never_waits_on_a_blocked_reader(native_dir, box):
    """호출자가 출력을 읽지 않아 막혀 있어도 마감 거부를 쓰느라 5초를 넘기지 않음."""
    import time
    tmp, work, env = box
    slow = tmp / "slowpy"
    slow.write_text("#!/bin/sh\ncat >/dev/null\nexec sleep 20\n")
    slow.chmod(0o755)
    rd, wr = os.pipe()
    os.set_blocking(wr, False)
    try:
        while True:
            os.write(wr, b"x" * 4096)
    except BlockingIOError:
        pass
    os.set_blocking(wr, True)
    started = time.monotonic()
    p = subprocess.Popen([str(native_dir / "stoner-hook"), "claude"], stdin=subprocess.PIPE, stdout=wr,
                         stderr=subprocess.DEVNULL, env={**env, "STONER_PYTHON": str(slow)})
    os.close(wr)
    p.stdin.write(json.dumps({**bash("rm -rf ~/x", work), "permission_mode": "bypassPermissions"}).encode())
    p.stdin.close()
    try:
        p.wait(timeout=8)
        waited = time.monotonic() - started
    finally:
        p.kill()
        os.close(rd)
    assert waited < 5, waited


def test_push_to_default_branch_is_denied_when_git_is_slow(native_dir, box):
    """git 조회가 2초를 넘기면 어느 브랜치인지 모르는 채 통과했음 (origin/HEAD 가 develop 인 저장소)."""
    tmp, work, env = box
    slow = tmp / "slowbin"
    slow.mkdir()
    (slow / "git").write_text("#!/bin/sh\nexec sleep 10\n")
    (slow / "git").chmod(0o755)
    e = {**env, "PATH": f"{slow}:{env.get('PATH', '/usr/bin:/bin')}"}
    payload = {**bash("git push origin HEAD", work), "permission_mode": "bypassPermissions"}
    for cmd in ([PY, "-m", "stoner.entry", "hook"], [str(native_dir / "stoner-hook")]):
        got, took = _timed(cmd, e, payload)
        assert got == "deny" and took < 5, (cmd[0], got, took)
    for command in ("touch ~+/../home/z", "rm -rf ~-/z", "echo x > ~1/z"):
        for cmd in ([PY, "-m", "stoner.entry", "hook"], [str(native_dir / "stoner-hook")]):
            assert _timed(cmd, env, {**payload, "tool_input": {"command": command}})[0] == "deny", (command, cmd[0])


def test_odd_payloads_and_locales_still_get_a_deny(native_dir, box):
    """serde 가 못 읽는 입력(깊은 중첩·짝 없는 surrogate)과 UTF-8 이 아닌 로캘에서도 권한 생략 세션의 거부가 나감."""
    tmp, work, env = box
    broken = tmp / "brokenpy"
    broken.write_text("#!/bin/sh\ncat >/dev/null\nexit 1\n")
    broken.chmod(0o755)
    deep = json.loads("[" * 200 + "]" * 200)
    base = {**bash("rm -rf ~/x", work), "permission_mode": "bypassPermissions"}
    odd = [{**base, "extra": deep}, {**base, "extra": "\ud83d"}, bash("git push origin +x\ud83d", work) | {"permission_mode": "bypassPermissions"}]
    py, rs = [PY, "-m", "stoner.entry", "hook"], [str(native_dir / "stoner-hook")]
    for payload in odd:
        for cmd, e in ((py, env), (rs, env), (rs, {**env, "STONER_PYTHON": str(broken)})):
            assert decision(run_hook(cmd, e, payload)) == "deny", (cmd[0], str(payload)[-80:])
        assert decision(run_hook(rs, {**env, "STONER_PYTHON": str(broken)}, {**payload, "permission_mode": "default"})) is None
    for cmd in (py, rs):
        assert decision(run_hook(cmd, {**env, "LC_ALL": "en_US.ISO8859-1", "PYTHONUTF8": "0"}, base)) == "deny", cmd[0]


def test_missing_python_during_an_upgrade_says_how_to_recover(native_dir, box):
    """Homebrew 설치 모양에서 Python 이 없거나(업그레이드 도중·깨진 설치) 링크가 끊겨도 같은 안내로 거부하고, 돌아오면 바로 판정함."""
    import shutil
    tmp, work, env = box
    env = {k: v for k, v in env.items() if k != "STONER_PYTHON"}
    old, opt = tmp / "Cellar/app/1/libexec", tmp / "opt/app"
    (old / "bin").mkdir(parents=True)
    shutil.copy2(native_dir / "stoner-hook", old / "bin/stoner-hook")
    (old / ".stoner-homebrew").write_text(f"{opt}\n")
    payload = {**bash("rm -rf ~/x", work), "permission_mode": "bypassPermissions"}
    hook = [str(old / "bin/stoner-hook")]

    def denied(lang):
        out = run_hook(hook, {**env, "STONER_LANG": lang}, payload)
        return decision(out) == "deny" and _reason(out) == shared.STRINGS["guard.no_python"][lang]

    python = old / "bin/python"
    assert denied("ko") and denied("en")  # opt 링크도 Python 도 없음
    python.symlink_to(tmp / "opt/python/bin/python3")  # Python 자체를 업그레이드하는 중: 링크가 끊김
    assert denied("ko")
    opt.parent.mkdir()
    opt.symlink_to(tmp / "Cellar/app/2")  # 새 버전 폴더가 아직 없음
    assert denied("ko")
    assert run_hook(hook, env, {**payload, "permission_mode": "default"}) == ""
    python.unlink()
    python.write_text(f"#!/bin/sh\nexec {PY} \"$@\"\n")
    python.chmod(0o755)
    out = run_hook(hook, env, payload)
    assert decision(out) == "deny" and "작업 폴더 밖" in _reason(out)
    for lang in ("ko", "en"):
        assert "stoner setup" in shared.STRINGS["guard.no_python"][lang]
        assert "brew reinstall bitg4after/tap/stoner" in shared.STRINGS["guard.no_python"][lang]
