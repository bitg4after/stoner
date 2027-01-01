"""이름·패턴으로 프로세스를 끄는 명령(pkill·killall) 거부 (guard_broadkill.py): 모든 Claude 세션, Python·Rust hook 모두.

2027-01-01: 시험용 프로세스를 정리하던 세션의 `pkill -f "<패턴>" -P 1` 에서 macOS pkill 이 패턴 뒤의 `-P`·`1` 도 패턴으로 읽어,
명령줄에 "1" 이 든 프로세스(Claude 세션 30여 개·상주 작업)가 함께 종료됨. 여기서는 판정만 하고 아무 프로세스도 끄지 않음."""
import json
import subprocess
import sys

import pytest

from stoner import guard, guard_broadkill
from tests.test_native_compare import base_env, seed_db

INCIDENT = 'cd /tmp; sleep 1; pgrep -fl "^claude 600"; pkill -f "^claude 600|^codex 600" -P 1 2>/dev/null; git status'
BLOCKED = [
    INCIDENT, "pkill -f node", "killall node", "/usr/bin/pkill -9 python3", "pkill -P 1", "pkill -TERM -P 0", "pkill -P 123,1", "pkill x -P 123", "pkill -P 123 x",
    "pkill -P", "pkill", "killall -P 123", "true && pkill x || true",
    "sudo pkill x", "sudo -n killall -9 x", "env A=1 pkill x", "nohup pkill x &", "timeout 5 pkill x", "command pkill x",
    "if true; then pkill x; fi", "for p in a b; do pkill -f $p; done", "(pkill x)", "{ killall x; }", "! pkill x",
    "echo $(pkill x)", 'echo "`killall x`"', "echo a | xargs pkill", "echo a | xargs -n1 killall -9",
    "bash -c 'pkill -f x'", "zsh -lc \"sleep 1; killall x\"", "eval 'pkill x'", "'pkill' x", "pk\\ill x",
    "trap 'pkill -f srv' EXIT", "bash <<'EOF'\npkill -f x\nEOF", "sleep 1\npkill x", "pkill 'unclosed",
]
# 대상 -1 은 내 프로세스 전부
BLOCKED += ["kill -9 -1", "kill -- -1", "kill -s KILL -1", "kill -KILL -- -1", "kill -sKILL -1", "sudo kill -9 -1",
            "/bin/kill -TERM -1", "kill -1 -1", "kill 123 -1", "kill -9 '-1'", "bash -c 'kill -9 -1'", "env kill -9 -01"]
# pgrep 결과를 바로 끄기: 패턴이 넓으면 pkill 과 같음
BLOCKED += ["kill $(pgrep -f x)", "kill -9 `pgrep x`", 'kill "$(pgrep -f x | head -1)"', "sudo kill $(pgrep x)",
            "pgrep x | xargs kill", "pgrep -f x | xargs -n1 kill -9", "pgrep x | head -3 | xargs kill -TERM",
            "kill $(/usr/bin/pgrep x)", "kill $(pgrep -P 1)", "true; pgrep x | sudo xargs kill"]
ALLOWED = [
    "kill -1", "kill -1 123", "kill -9 -123", "kill -l", "kill -- -$PGID", "ls -1; kill 123", "kill -9 123; head -1 f",
    "pgrep x | xargs ps -p", "echo $(pgrep x); kill $(cat p.pid)", "pgrep x | wc -l; kill 123", "grep 'kill -9 -1' f",
    "kill $(pgrep -P 123)", "pgrep -P $run | xargs kill",  # 저장한 PID 의 하위 프로세스뿐
    "command -v pkill", "command -V killall", "pkill --help", "killall --help", "echo 'kill $(pgrep x)' > n.md",
    # 패턴 없이 부모 PID 로만: 그 PID 의 하위 프로세스뿐이라 둠
    "pkill -P 123", "pkill -TERM -P $run", 'pkill -9 -P "$p" 2>/dev/null', "pkill -TERM -P $(cat job.pid)",
    "kill 123", 'kill "$PID"', "kill -TERM $(cat srv.pid)", "pgrep -fl node", "man pkill", "which pkill killall",
    "grep -rn pkill src", "rg 'pkill|killall' .", "git log --grep='pkill x'", 'git commit -m "fix: pkill x 대신 kill"',
    "git commit -F - <<'EOF'\npkill -f x 를 막음\nEOF", 'echo "pkill -f x"', "stoner send --reply ab 'pkill -f x 가 원인'",
    "cat > note.md <<'EOF'\npkill -f x\nEOF", "ls # pkill x", "pytest tests/test_pkill.py -k pkill", "./pkill_report.sh",
]


# 하위 프로세스만 끄기(-P)의 값: 부모·찾은 PID·만든 값이면 다른 세션까지 걸림 (herdr 서버의 자식 = 모든 탭)
BLOCKED += ["pkill -P 01", "pkill -P $PPID", "pkill -TERM -P ${PPID}", 'pkill -P "$PPID"', "kill $(pgrep -P $PPID)",
            "pgrep -P $PPID | xargs kill", "pkill -P $(pgrep -f claude)", "pkill -P `pgrep herdr`",
            "kill $(pgrep -P $(pgrep herdr))", "pkill -P $(ps -o ppid= -p $PPID)", "pkill -P $(echo 1)",
            "pkill -P ${X:-1}", "pkill -P ${!X}", "pkill -P 1$x", "pkill -P $(cat p; echo 1)", "pkill -P $(cat p | head -1)",
            "pkill -P $(cat $(echo p))", "pkill -P $(cat <<< 1)", "echo $(cat p) $(echo 1); pkill -P $(echo 1)"]
BLOCKED += ["pgrep x | grep -v y | xargs kill", "pgrep x | tr a b | xargs kill -9", "kill -9 $(pgrep a) $(pgrep b)",
            "kill -n 9 -1", "kill -SIGKILL -1", "kill -9 -- -1", "kill -9 123 -- -1", "sh -c 'kill $(pgrep x)'",
            "sudo -u a kill -9 -1", "nohup kill -9 -1", "xargs kill -9 -1", "kill -9 $(echo -1)", "{ kill -9 -1; }",
            "pgrep x |& xargs kill", "xargs kill < <(pgrep x)", "xargs kill <<< $(pgrep x)", "kill $(pidof x)",
            "pgrep x | while read p; do kill $p; done"]
ALLOWED += ["pkill -P $!", "pkill -P $$", "pkill -P ${run}", 'pkill -9 -P "$(cat "$R/job.pid")"', "pkill -P `cat job.pid`",
            "kill $(pgrep -P $(cat job.pid))", "kill $(pgrep -P $run)", "echo $(echo 1); pkill -P $(cat p.pid)"]
ALLOWED += ["kill -HUP 1234", "kill -9 1234 -5678", "kill %1", "kill -0 $PID && echo up", "kill -s 0 123",
            "git log -1; kill 123", "git log -1 --grep kill", "rg -n 'kill' -1", "grep -rn kill . | head -10",
            "npm run kill-port -- -1", "pgrep -fl x; echo kill", "cat <<'EOF' > n.md\nkill -9 -1\nEOF",
            "python3 x.py --kill -1", "docker kill -s TERM x-1", "tmux kill-pane -t -1", "kill $(lsof -ti :3000) # -1",
            "kill $(cat a-1.pid)", "kill -l -1", "pgrep x | while read p; do echo $p; done; kill $mine"]


@pytest.mark.parametrize("command", BLOCKED)
def test_blocks_kill_by_name(command):
    assert guard_broadkill.reason(command)


@pytest.mark.parametrize("command", ALLOWED)
def test_leaves_pid_kill_lookups_and_text(command):
    assert guard_broadkill.reason(command) is None


@pytest.fixture(params=["python", "rust"])
def hook(request, tmp_path):
    if request.param == "rust":
        cmd = [str(request.getfixturevalue("native_dir") / "stoner-hook")]
    else:
        cmd = [sys.executable, "-m", "stoner.entry", "hook"]
    env = base_env(tmp_path)  # HOME·DB 를 임시 폴더로 (실제 stoner 데이터는 안 건드림)
    seed_db(tmp_path / "db.sqlite", lambda conn: None)
    work = tmp_path / "w"
    work.mkdir()

    def run(command, agent="claude", **extra):
        payload = {"hook_event_name": "PreToolUse", "session_id": "u1", "cwd": str(work), "tool_name": "Bash",
                   "tool_input": {"command": command}, **extra}
        out = subprocess.run([*cmd, agent], input=json.dumps(payload), text=True, capture_output=True, timeout=30,
                             env={**env, "STONER_LANG": "ko"})
        assert out.returncode == 0, out.stderr
        return json.loads(out.stdout)["hookSpecificOutput"] if out.stdout.strip() else None
    return run


@pytest.mark.parametrize("mode", ["default", "acceptEdits", "auto", "bypassPermissions"])
def test_hook_denies_in_every_mode_and_tells_to_use_the_pid(hook, mode):
    got = hook(INCIDENT, permission_mode=mode)
    assert got["permissionDecision"] == guard.DENY
    assert "pkill" in got["permissionDecisionReason"]
    assert "kill <PID>" in got["permissionDecisionReason"]


@pytest.mark.parametrize("agent", ["claude", "codex"])
@pytest.mark.parametrize("command", [INCIDENT, "kill -9 -1", "kill -s KILL -01", "kill $(pgrep -f x)", "pgrep x | xargs kill"])
def test_hook_denies_for_both_agents(hook, agent, command):
    got = hook(command, agent=agent)
    assert got["permissionDecision"] == guard.DENY
    assert "pgrep 결과를 kill 로 바로 넘기지 말 것" in got["permissionDecisionReason"]


def test_hook_checks_the_monitor_tool(hook):
    assert hook("pkill -f x", tool_name="Monitor")["permissionDecision"] == guard.DENY
    assert hook("tail -f app.log", tool_name="Monitor") is None


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_hook_leaves_kill_by_pid_alone(hook, agent):
    for command in ("kill 123", "kill -1 123", "grep -rn pkill src", "command -v pkill"):
        assert hook(command, agent=agent) is None


def test_denies_without_opening_the_db(monkeypatch):
    """DB 가 잠겨도 거부가 빠지지 않게 DB 보다 먼저 봄. dispatcher 도 같은 판정."""
    monkeypatch.setattr(guard.store, "connect", lambda *a, **k: pytest.fail("DB 를 엶"))
    out = json.loads(guard.check({"session_id": "u1", "tool_name": "Bash", "tool_input": {"command": "killall node"}}))
    assert out["hookSpecificOutput"]["permissionDecision"] == guard.DENY
