"""PR #16 보안 리뷰에서 나온 우회 (모두 막혀야 함). 자동 허용(readonly)·검색어 제외(shellscan.command_text)·적용 순서(guard.check)."""
import json
import subprocess
import time

import pytest

from stoner import guard, readonly, shellscan, store


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    (h / ".ssh").mkdir(parents=True)
    (h / ".ssh/id_ed25519").write_text("k")
    (h / ".config/gh").mkdir(parents=True)
    (h / ".config/gh/hosts.yml").write_text("oauth_token: x")
    (h / "proj/src").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("STONER_HOME", str(h / ".stoner"))
    monkeypatch.setenv("STONER_DB", str(h / ".stoner/data/stoner.db"))
    (h / ".stoner/data").mkdir(parents=True)
    return h


def ro(cmd, cwd):
    return readonly.command(cmd, str(cwd))


# H1. -h·--help 는 stoner 바로 뒤나 하위 명령 바로 뒤의 마지막 낱말일 때만 (-- 뒤 -h 는 argparse 에서 값이 됨)
@pytest.mark.parametrize("cmd", [
    "stoner config unset update_channel -- -h", "stoner config set summarizer -- -h",
    "stoner close 0123456789abcdef -- -h", "stoner memo anything -- -h", "stoner practice clean --apply -h",
    "stoner send x --help", "stoner config -h set a b",
])
def test_help_flag_only_right_after_the_command(home, cmd):
    assert ro(cmd, home / "proj") is None


@pytest.mark.parametrize("cmd", ["stoner -h", "stoner --help", "stoner send --help", "stoner config -h"])
def test_plain_help_is_still_allowed(home, cmd):
    assert ro(cmd, home / "proj")


def _out(sid, command, cwd):
    out = guard.check({"session_id": sid, "hook_event_name": "PreToolUse", "tool_name": "Bash",
                       "tool_input": {"command": command}, "cwd": cwd})
    return json.loads(out)["hookSpecificOutput"] if out else None


@pytest.mark.parametrize("cmd", ["stoner config set summarizer -- -h", "stoner guard --off all -- -h"])
def test_auto_allow_never_skips_setting_protection(home, monkeypatch, cmd):
    """readonly 판정에 구멍이 있어도 stoner 설정 보호(self_protect)가 먼저 봄."""
    monkeypatch.setattr(readonly, "command", lambda text, cwd: "stoner")  # 구멍이 있다고 가정
    conn = store.connect()
    with conn:
        store.insert_session(conn, "work", "claude", None, [], "/repo", None, time.time())
    assert _out("work", cmd, str(home / "proj"))["permissionDecision"] == guard.ASK


# H2. brace 펼침
def test_brace_expansion_is_not_allowed(home):
    for cmd in (f"cat {{{home}/.ssh/id_ed25519,x}}", f"head {{{home}/.config/gh/hosts.yml,x}}",
                "cat {~/.config/gh/hosts.yml,x}", "cat src/{a,b}.py"):
        assert ro(cmd, home / "proj") is None, cmd


# H3. 검색어 제외로 실행되는 옵션 값을 숨기기
@pytest.mark.parametrize("cmd", [
    "git grep -iO'stoner config set summarizer x' foo", "git grep -O'stoner config set a b' x",
    "git grep --open='stoner config set summarizer x' foo", "git grep --open-files='stoner role set dispatcher' foo",
    "ack --pager='stoner config set summarizer x' foo", "ag --pager 'stoner config set summarizer x' foo",
    "git diff --ext 'stoner config set a b'", "git log --textc 'stoner config set a b'",
    "rg --pre 'stoner config set a b' x", "grep 'stoner config set a b' f | sh",
    "grep \"$(stoner config set a b) x\" f",
])
def test_pattern_exclusion_does_not_hide_executed_options(home, cmd):
    assert guard.self_protect("Bash", {"command": cmd}, str(home / "proj")), shellscan.executed(cmd).command_text


# M1. cd 가 실패하거나 서브셸(파이프)이면 cwd 가 안 바뀜
@pytest.mark.parametrize("cmd", ["cd /nonexistent-dir || grep -r oauth_token .", "cd proj | grep -r oauth_token .",
                                 "cd proj; grep -r oauth_token .", "cd proj && ls || grep -r oauth_token .",
                                 "cd proj && ls; grep -r oauth_token ."])
def test_cd_only_counts_when_chained_with_and(home, cmd):
    assert ro(cmd, home) is None


def test_cd_and_chain_is_still_allowed(home):
    assert ro("cd proj && grep -r x src | head", home)


# M2·M3. git 저장소 판정
def test_git_multiple_C_accumulates(home):
    evil = home / "proj/evil"
    subprocess.run(["git", "init", "-q", str(evil)], check=True)
    with open(evil / ".git/config", "a") as f:
        f.write("[core]\n\tfsmonitor = ./x\n")
    assert ro("git -C evil -C . status", home / "proj") is None


@pytest.mark.parametrize("extra", ["[gpg]\n\tprogram = ./x\n[log]\n\tshowSignature = true\n",
                                   "[core]\n\thooksPath = ./h\n"])
def test_git_config_that_runs_programs(home, extra):
    repo = home / "proj"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    with open(repo / ".git/config", "a") as f:
        f.write(extra)
    assert ro("git log -1", repo) is None
    assert ro("git status", repo) is None


def test_git_repo_with_active_hook(home):
    repo = home / "proj"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    assert ro("git status", repo)
    (repo / ".git/hooks/post-index-change").write_text("#!/bin/sh\n")
    assert ro("git status", repo) is None


def test_bare_repo_config_is_checked(home):
    bare = home / "proj/bare"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    assert ro("git log -1", bare)
    with open(bare / "config", "a") as f:
        f.write("[core]\n\tfsmonitor = ./x\n")
    assert ro("git log -1", bare) is None


# M4·M5·L1·L2·L3·L4
@pytest.mark.parametrize("cmd", [
    "ps eww", "ps -E -ww", "ps aux", "pgrep -lf claude", "jq -n env", "jq -n '$ENV'", "jq -n '$__loc__'",
    "jq 'input_filename' a.json", "jq -n 'import \"x\" as x; 1'",
    "sort -uo out.txt src", "sort -ro out.txt src", "sort --out=x src", "file -C -m src", "file -m x src",
    "tree -R -H . -L 1", "tree -Ro x",
    "awk 'BEGIN{f=\"sys\" \"tem\"; @f(\"id\")}'", "awk --file=prog.awk src", "awk -i inc.awk 'BEGIN{}'",
    "awk '@include \"inc.awk\"'", "awk -E prog.awk", "awk -l ext 'BEGIN{}'",
    "shasum -c list", "sha256sum --check list", "md5sum -c list",
])
def test_env_leaks_writes_and_program_files(home, cmd):
    assert ro(cmd, home / "proj") is None


def test_attached_short_option_value_is_a_path(home):
    assert ro(f"grep -f{home}/.ssh/id_ed25519 src", home / "proj") is None
    assert ro("grep -f~/.ssh/id_ed25519 src", home / "proj") is None
    assert ro("grep -rn x src", home / "proj")


def test_recursive_listing_does_not_show_names_in_protected_folders(home):
    for cmd in ("ls -R ~", "ls -laR ~", "du -a ~", "du ~"):
        assert ro(cmd, home / "proj") is None, cmd
    assert ro("ls -la ~", home / "proj")
    assert ro("du -sh ~/.stoner/data", home / "proj")
