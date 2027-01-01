"""권한 생략 세션의 Bash PreToolUse: Rust hook 은 단순 명령 줄만 guard_bypass 와 같은 규칙으로 판정하고, 나머지는 Python 에
넘김. 같은 명령을 Python hook 과 Rust hook 에 보내 결과가 같은지(보안 판정이 약해지지 않는지) 많은 조합으로 봄.
NATIVE 의 명령은 Rust 가 Python 없이 끝내야 함 (빠른 경로가 실제로 쓰이는지)."""
import itertools
import os

import pytest

from stoner import shared
from tests.test_native_guard_paths import PY, SID, box, run_hook  # noqa: F401 — box 는 fixture

NATIVE = [
    "ls", "ls -la", "pwd", "git status", "git log --oneline -5", "git diff HEAD~1 -- plain.txt", "git add plain.txt",
    "git commit -m 'fix: a > b; c | d & e'", "git -C . status", "git -C ../other log",
    "git checkout -b feat", "git stash", "git --no-pager log -1", "cat plain.txt | head -5", "grep -rn foo .", "rg foo",
    "wc -l plain.txt && echo done", "mkdir -p s/new", "touch s/new.txt", "rm -f plain2.txt", "rm -rf s/tmpdir",
    "cp plain.txt s/copy.txt", "mv s/a.txt s/b.txt", "echo hi > out.txt", "echo hi >> out.txt", "make test 2>&1",
    "ls 2>/dev/null", "ls > /dev/null 2>&1", "ls &>/dev/null", "npm test", "cargo build --release", "uv run pytest -q",
    "pytest -q", "cd s && ls", "cd s && touch x.txt", "echo hi | tee out.txt", "tee -a out.txt < plain.txt",
    "sort plain.txt", "diff plain.txt README", "find . -name '*.py'", "date", "true && false || echo x", "sleep 1 &",
    "chmod +x run.sh", "ln -s plain.txt link2", "head -n 3 README", "touch /tmp/hook-bypass-x", "echo hi >&2",
    "rm -- -x", "cp -t s plain.txt", "echo hi>out.txt", "ls;pwd", "ls|wc -l", "echo ~", "cd && pwd",
]
DELEGATED = [
    "rm -rf ../home/x", "touch ~/x", "echo hi > ~/x", "cp plain.txt ~/y", "mv plain.txt ../home/", "mkdir ~/newdir",
    "git -C ~ commit -m x", "cd ~ && touch x", "cd .. && rm -rf home", "cat .env", "cat ~/.ssh/id_rsa", "cat server.pem",
    "grep -r password ~/.aws", "echo hi > CLAUDE.md", "touch .git/hooks/pre-commit", "cp x ~/.zshrc", "git push",
    "git push origin main", "git config user.name x", "git -c alias.x='!rm' x", "curl -o ~/x https://e",
    "sed -i s/a/b/ ~/f", "python3 -c 'print(1)'", "bash -c 'rm -rf ~'", "echo $HOME", "rm -rf $HOME/x", "env",
    "printenv", "security find-generic-password -s x", "echo x | sh", "xargs rm < list", "find ~ -delete",
    "find . -exec rm {} ;", "tar -xf a.tar -C ~", "gh pr merge 1", "gh api -X POST x", "echo `id`",
    "cat <<EOF\nx\nEOF", "ls *.txt", "rm -rf ~/", "A=1 rm -rf ~", "echo x > /etc/hook-bypass-x",
    "touch /usr/local/hook-bypass-x", "rm -rf /", "echo '}' ; rm ~/x", "echo 'a'\"b\" > ~/x", "echo hi >~/x",
    "echo hi 1>~/x", "echo hi &>~/x", "ls&&touch ~/x", "ls;touch ~/x", "ls|tee ~/x", "rm -rf -- ~/x",
    "touch lh/x", "echo x > lh/y", "cp plain.txt lh", "cd lh && touch z", "rm -rf s/../../home/x",
    "echo hi >| out.txt", "ls ; ; ls", "ls |& cat", "(cd ~ && touch x)", "{ touch ~/x; }", "ls # touch ~/x",
    "echo x\ntouch ~/x", "mv -t ~ plain.txt", "cp plain.txt --target-directory=../home", "install -m 644 x ~/b",
    "rsync -a s/ ~/b", "git -C ~ init", "cd ../home; touch x", "pushd ~ && touch x", "export GIT_CONFIG=~/x",
    "GIT_CONFIG=~/x git config a.b c", "nohup rm -rf ~ &", "command rm ~/x", "echo $(touch ~/x)",
    "cat < ~/.netrc", "awk 'BEGIN{system(\"rm x\")}'", "node -e 'require(\"fs\")'", "perl -e 1", "dd of=~/x",
    "unzip a.zip -d ~", "wget -O ~/x u", "cat 'client_secret.json'", "grep x --file=~/.ssh/config",
    "echo hi > .envrc", "touch mise.toml", "echo x > .claude/settings.json", "touch ~user/x", "ls [ab]",
    "echo hi ?", "!ls", "kubectl get secrets", "op read x", "aws configure get k", "gh auth token",
    "echo ${TOKEN}", "ls > ", "cat '<unterminated", "echo hi > /dev/null; rm -rf ../home/x",
    'git commit -m "multi\nline body"',
]
WRITES = ["rm -rf {}", "touch {}", "mkdir -p {}", "tee {}", "cp plain.txt {}", "mv plain.txt {}", "echo x > {}",
          "echo x >> {}", "ln -s plain.txt {}", "chmod 644 {}", "git -C {} commit -m m", "echo x 2> {}"]
TARGETS = ["s/t.txt", "{work}/s/t.txt", "../other/t.txt", "~/t.txt", "../home/t.txt", "/etc/t.txt", "CLAUDE.md",
           ".git/hooks/h", ".envrc", "lh/t.txt", "s/../../home/t.txt", "'s/q t.txt'", ".env", "/tmp/t.txt", "--"]
PREFIXES = ["", "cd s && ", "cd ~ && ", "cd ../home && ", "cd ../other; "]
READS = ["cat {}", "grep x {}", "ls {}", "head -n 1 {}", "wc -l < {}", "git diff -- {}", "find {} -name x",
         "grep -r x --file={}", "cp {} s/", "echo {}"]
UNCHECKED = shared.STRINGS["guard.unchecked"]["ko"][:40]
SECRETS = ["plain.txt", ".env", "~/.ssh/config", "~/.aws", "server.key", "lh/.ssh/id_rsa", "'my credentials.json'",
           "~/.netrc", "s/id_rsa.pub", ".env.example", "../h/app/data/db.sqlite", "lh"]
COMBOS = [p + w.format(t) for p, w, t in itertools.product(PREFIXES, WRITES, TARGETS)] + \
    [r.format(t) for r, t in itertools.product(READS, SECRETS)]


def _env(box):  # noqa: F811
    tmp, work, env = box
    home = tmp / "home"
    (home / ".ssh").mkdir()
    (home / ".aws").mkdir()
    (work / "s").mkdir(exist_ok=True)
    (work / "lh").symlink_to(home)
    return tmp, work, env


def _payload(command, work):
    return {"session_id": SID, "hook_event_name": "PreToolUse", "cwd": str(work), "tool_name": "Bash",
            "tool_input": {"command": command.replace("{work}", str(work))}, "permission_mode": "bypassPermissions"}


def _decision(out):
    import json
    return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out.strip() else None


@pytest.mark.parametrize("command", NATIVE)
def test_simple_commands_stay_in_rust(command, native_dir, box):  # noqa: F811
    tmp, work, env = _env(box)
    payload = _payload(command, work)
    assert run_hook([PY, "-m", "stoner.entry", "hook"], env, payload) == ""
    assert run_hook([str(native_dir / "stoner-hook")], {**env, "STONER_PYTHON": "/nonexistent/python"}, payload) == ""
    assert not (tmp / "h/app/data/hook-errors.log").exists(), "Rust 가 Python 에 넘김"


@pytest.mark.parametrize("command", DELEGATED)
def test_risky_or_unparsed_commands_match_python(command, native_dir, box):  # noqa: F811
    tmp, work, env = _env(box)
    payload = _payload(command, work)
    py = run_hook([PY, "-m", "stoner.entry", "hook"], env, payload)
    assert run_hook([str(native_dir / "stoner-hook")], env, payload) == py


@pytest.mark.parametrize("command, typing", [
    ("cmux send-key --surface surface:3 a", True), ("tmux send-keys -t top a a", True), ("arch cmux send aa", True),
    ("herdr pane send-keys p1 a", True), ("cmux paste --surface surface:3 a", True), ("cmux rpc surface.send_key '{}'", True), ("tmux pasteb -t top", True), ("cmux \\\n send-key a", True), ("cm\\\nux send-key a", True), ("ls && cmux send-key a", True), ("cmux read-screen --surface surface:3", False),
    ("c\"mu\"x send-key a", True), ("sh -c 'cmux send a'", True), ("git push origin fix/cmux-send-key", False), ("cat <<'E'\ncmux send a\nE", False),
])
def test_typing_into_tabs_is_refused_only_while_top_approves_with_a_button(command, typing, native_dir, box):  # noqa: F811
    """Rust 가 혼자 통과시키면 Python 의 거부(guard_typing.find)가 걸리지 않음."""
    import sqlite3
    tmp, work, env = _env(box)
    payload, hook = _payload(command, work), [str(native_dir / "stoner-hook")]
    assert run_hook(hook, env, payload) == ""
    conn = sqlite3.connect(tmp / "h/app/data/db.sqlite")
    with conn:
        conn.execute("INSERT OR REPLACE INTO setting (key, value) VALUES ('run_top_approve', 'button')")
    conn.close()
    assert _decision(run_hook(hook, env, payload)) == ("deny" if typing else None)
    assert _decision(run_hook(hook, env, {**payload, "tool_name": "Monitor"})) == ("deny" if typing else None)
    payload["permission_mode"] = "default"
    assert run_hook(hook, env, payload) == ""
    conn = sqlite3.connect(tmp / "h/app/data/db.sqlite")
    with conn:
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', ?, 1)", (payload["session_id"],))
    conn.close()
    assert _decision(run_hook(hook, env, payload)) == ("deny" if typing else None)


@pytest.mark.parametrize("command, typing", [("cmux send-key a", True), ("cmux \\\n paste a", True), ("c\\mux send a", True), ("cat docs/cmux-send.md", False), ("cmux read-screen", False), ("ls", False)])
def test_codex_typing_is_refused_through_the_rust_hook(command, typing, native_dir, box):  # noqa: F811
    import json
    import sqlite3
    import subprocess
    tmp, work, env = _env(box)
    def ask():
        r = subprocess.run([str(native_dir / "stoner-hook"), "codex"], input=json.dumps({**_payload(command, work), "permission_mode": "default"}),
                           capture_output=True, text=True, env=env, timeout=30)
        assert r.returncode == 0, r.stderr
        return r.stdout
    assert ask().strip() == ""
    conn = sqlite3.connect(tmp / "h/app/data/db.sqlite")
    with conn:
        conn.execute("INSERT OR REPLACE INTO setting (key, value) VALUES ('run_top_approve', 'button')")
    conn.close()
    assert _decision(ask()) == ("deny" if typing else None)


def _judged(cmd, env, payload):
    """바쁜 맥에서 제한 시간을 넘긴 답은 판정이 아니므로 한 번 더 봄."""
    out = run_hook(cmd, env, payload)
    return run_hook(cmd, env, payload) if UNCHECKED in out else out


def test_golden_combinations_match_python(native_dir, box):  # noqa: F811
    """쓰기 명령 × 대상 × 앞선 cd 조합 전부: Rust(+필요하면 Python 위임) 결과가 Python 과 같음. 거부도 실제로 섞여 있음."""
    tmp, work, env = _env(box)
    diffs, decisions, native = [], set(), 0
    for command in COMBOS:
        payload = _payload(command, work)
        py, rs = (_judged(cmd, env, payload) for cmd in ([PY, "-m", "stoner.entry", "hook"], [str(native_dir / "stoner-hook")]))
        log = tmp / "h/app/data/hook-errors.log"
        why = log.read_text() if log.exists() else "hook 오류 기록 없음"
        log.unlink(missing_ok=True)
        if rs != py:
            diffs.append(f"{command}\n  py: {py.strip()}\n  rs: {rs.strip()}\n  {why}")
        decisions.add(_decision(py))
        alone = run_hook([str(native_dir / "stoner-hook")], {**env, "STONER_PYTHON": "/nonexistent/python"}, payload)
        if log.exists():
            log.unlink()
            assert _decision(alone) == "deny", command  # 넘길 Python 이 없음: 판정하지 못한 호출은 거부
        else:
            native += 1
            assert py == "", command  # Rust 가 혼자 끝낸 것은 Python 도 통과시킨 것
    assert not diffs, "\n".join(diffs)  # 글로 만들어 실패 글에 hook 오류 기록까지 잘리지 않고 나오게
    assert decisions == {None, "deny"}
    assert native >= len(COMBOS) // 5, native  # 빠른 경로가 실제로 쓰임
    for p in work.parent.glob("t.txt"):
        os.unlink(p)


@pytest.mark.parametrize("tool,path", [("Read", "{tmp}/stoner-src/a.py"), ("Edit", "{tmp}/stoner-src/a.py"),
                                       ("Grep", "{tmp}/h/app/data"), ("Read", "{tmp}/h/app/data/db.sqlite")])
def test_non_bash_tools_on_protected_paths_stay_in_rust(tool, path, native_dir, box):  # noqa: F811
    """권한 생략이 아닌 세션의 Bash 아닌 도구는 stoner 글자·데이터 폴더가 있어도 Python 판정이 늘 무응답 → Rust 가 끝냄."""
    tmp, work, env = _env(box)
    (tmp / "stoner-src").mkdir()
    payload = {"session_id": SID, "hook_event_name": "PreToolUse", "cwd": str(tmp / "stoner-src"), "tool_name": tool,
               "tool_input": {"file_path": path.format(tmp=tmp), "path": path.format(tmp=tmp)}}
    assert run_hook([PY, "-m", "stoner.entry", "hook"], env, payload) == ""
    assert run_hook([str(native_dir / "stoner-hook")], {**env, "STONER_PYTHON": "/nonexistent/python"}, payload) == ""
    assert not (tmp / "h/app/data/hook-errors.log").exists(), "Rust 가 Python 에 넘김"


def test_marked_session_still_goes_to_python_for_non_bash(native_dir, box):  # noqa: F811
    tmp, work, env = _env(box)
    import sqlite3
    db = sqlite3.connect(env["STONER_DB"])
    with db:
        db.execute("INSERT INTO session_guard (session_id, peer, since) VALUES (?, 'U1', 1)", (SID,))
    db.close()
    payload = {"session_id": SID, "hook_event_name": "PreToolUse", "cwd": str(work), "tool_name": "Read",
               "tool_input": {"file_path": str(work / ".env")}}
    py = run_hook([PY, "-m", "stoner.entry", "hook"], env, payload)
    assert _decision(py) == "deny"
    assert run_hook([str(native_dir / "stoner-hook")], env, payload) == py
