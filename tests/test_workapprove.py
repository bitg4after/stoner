"""작업 단위 승인과 분류별 끄기 (stoner/workapprove.py).

- 범위 안의 push·merge·release·tag 는 guard 가 허용 (확인 창 = 승인 대화의 /run 코드가 뜨지 않음)
- 범위 밖(다른 종류·다른 저장소·다른 세션)·만료·거둔 뒤·listen 없음·서명이 틀린 답은 지금처럼 (결정 없음 → 평소 확인)
- guard.<분류>=off 는 터미널 승인이 있을 때만, 자기 저장소에만
- 삭제·강제·main force push·이어 붙인 명령·비밀값·보호 중인 세션은 범위·끄기와 상관없이 그대로
"""
import json
import subprocess
import time
from types import SimpleNamespace

import pytest

from stoner import guard, hook, store, workapprove
from stoner.channels import Inbound

T0 = 1_800_000_000.0
A = "aaaaaaaa-1111-2222-3333-444444444444"
B = "bbbbbbbb-1111-2222-3333-444444444444"


def git(cwd, *args) -> str:
    base = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
            "-c", "init.defaultBranch=main"]
    return subprocess.run([*base, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture(autouse=True)
def _fresh():
    workapprove.clear()
    yield
    workapprove.clear()


@pytest.fixture
def env(tmp_path, monkeypatch):
    clock = {"now": T0}
    monkeypatch.setattr(time, "time", lambda: clock["now"])
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    monkeypatch.setenv("STONER_LANG", "en")
    monkeypatch.delenv("GH_REPO", raising=False)
    monkeypatch.delenv("GH_HOST", raising=False)
    for sid in (A, B):
        hook.handle("claude", {"session_id": sid, "hook_event_name": "SessionStart", "cwd": str(tmp_path)}, T0 - 50)
    root = tmp_path / "work" / "stoner"
    root.mkdir(parents=True)
    git(root, "init", "-q")
    git(root, "remote", "add", "origin", "git@github.com:acme/stoner.git")
    (root / "a.txt").write_text("one\n")
    git(root, "add", "a.txt")
    git(root, "commit", "-q", "-m", "first")
    git(root, "checkout", "-q", "-b", "feat")
    other = tmp_path / "work" / "other"
    other.mkdir(parents=True)
    git(other, "init", "-q")
    git(other, "remote", "add", "origin", "https://github.com/acme/other.git")
    # listen ↔ hook 전송: 소켓 대신 같은 프로세스에서 listen 쪽 answer 를 부름 (키·서명 검증은 그대로)
    key = workapprove._write_key()
    replies = {"tamper": False}

    def call(msg):
        out = workapprove.answer(json.loads(json.dumps(msg)), key, clock["now"])
        if replies["tamper"] and out.get("mac"):
            out["mac"] = "0" * 64
        return out
    monkeypatch.setattr(workapprove, "_call", call)
    conn = store.connect()
    yield SimpleNamespace(conn=conn, clock=clock, root=root, other=other, replies=replies, tmp=tmp_path)
    conn.close()


def bash(cwd, command, session=A) -> dict:
    return {"session_id": session, "hook_event_name": "PreToolUse", "cwd": str(cwd), "tool_name": "Bash",
            "tool_input": {"command": command}}


def decision(out) -> str | None:
    return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else None


def allow(env, repo="acme/stoner", kinds=("merge",), seconds=3600, session=None) -> str:
    return workapprove.issue(env.conn, repo, frozenset(kinds), seconds, "telegram:1", env.clock["now"], session)


def off(env, category: str, approved: bool = True) -> None:
    key = f"guard.{category}"
    with env.conn:
        store.set_setting(env.conn, key, "off")
        if approved:
            store.approve_setting(env.conn, key)


MERGE = "gh pr merge 215 --squash"


# ---------------------------------------------------------------- 오늘 그대로 (승인 없음)

def test_without_approval_nothing_changes(env):
    assert guard.check(bash(env.root, MERGE)) is None
    assert guard.check(bash(env.root, "git push origin feat")) is None


# ---------------------------------------------------------------- 범위 안 / 밖

def test_in_scope_merge_is_allowed_and_logged(env):
    aid = allow(env)
    out = guard.check(bash(env.root, MERGE))
    assert decision(out) == "allow" and aid in out
    log = (store.db_path().parent / workapprove.LOG).read_text()
    assert f"work#{aid} merge github.com/acme/stoner" in log and MERGE not in log  # 명령 원문은 남기지 않음
    states = env.conn.execute("SELECT state FROM approval WHERE source_kind = 'work' AND source_id = ?", (aid,)).fetchall()
    assert states == [("approved",)]


@pytest.mark.parametrize("command", [
    MERGE, "gh pr merge --squash --auto", "gh pr merge https://github.com/acme/stoner/pull/7 -s",
    "gh pr merge 215 -R acme/stoner --rebase", f"cd {{root}} && {MERGE}",
])
def test_merge_shapes_in_scope(env, command):
    allow(env)
    assert decision(guard.check(bash(env.root, command.format(root=env.root)))) == "allow"


def test_out_of_scope_kind_and_repo(env):
    allow(env, kinds=("merge",))
    assert guard.check(bash(env.root, "git push origin feat")) is None           # 다른 종류
    assert guard.check(bash(env.other, MERGE)) is None                           # 다른 저장소
    assert guard.check(bash(env.root, "gh pr merge 1 -R acme/other")) is None    # -R 로 다른 저장소
    assert guard.check(bash(env.root, "gh pr merge https://github.com/acme/other/pull/1")) is None


def test_owner_qualified_repo(env):
    allow(env, repo="stoner")  # 이름만 준 범위는 (parse 가 거절하지만 혹시 들어와도) 맞지 않음
    assert guard.check(bash(env.root, MERGE)) is None
    allow(env, repo="evil/stoner")
    assert guard.check(bash(env.root, MERGE)) is None
    allow(env, repo="acme/stoner")
    assert decision(guard.check(bash(env.root, MERGE))) == "allow"


def test_push_release_tag_kinds(env):
    allow(env, kinds=("push", "release", "tag"))
    assert decision(guard.check(bash(env.root, "git push -u origin feat"))) == "allow"
    assert decision(guard.check(bash(env.root, "gh release create v1.0 --title v1 --notes hi"))) == "allow"
    assert decision(guard.check(bash(env.root, "git tag -a v1.0 -m release"))) == "allow"
    git(env.root, "tag", "v1.0")
    assert decision(guard.check(bash(env.root, "git push origin v1.0"))) == "allow"


def test_tag_push_needs_tag_kind(env):
    git(env.root, "tag", "v2")
    allow(env, kinds=("push",))
    assert guard.check(bash(env.root, "git push origin v2")) is None
    assert guard.check(bash(env.root, "git push origin refs/tags/v2")) is None


# ---------------------------------------------------------------- 만료 · 거두기 · 다른 세션

def test_expired(env):
    allow(env, seconds=600)
    env.clock["now"] += 601
    assert guard.check(bash(env.root, MERGE)) is None


def test_revoked(env):
    aid = allow(env)
    assert workapprove.revoke(env.conn, aid, env.clock["now"]) == 1
    assert guard.check(bash(env.root, MERGE)) is None


def test_bound_to_other_session(env):
    allow(env, session=A[:8])
    assert decision(guard.check(bash(env.root, MERGE, session=A))) == "allow"
    assert guard.check(bash(env.root, MERGE, session=B)) is None


def test_unbound_covers_any_unmarked_session(env):
    allow(env)
    assert decision(guard.check(bash(env.root, MERGE, session=B))) == "allow"


def test_marked_session_never_allowed(env):
    allow(env, kinds=workapprove.KINDS)
    off(env, "push_merge")
    with env.conn:
        env.conn.execute("INSERT INTO session_guard (session_id, peer, since) VALUES (?, 'slack:U1', ?)", (B, T0))
    assert decision(guard.check(bash(env.root, MERGE, session=B))) != "allow"


def test_dispatcher_within_scope(env):
    with env.conn:
        env.conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', ?, ?)", (A, T0))
    allow(env)
    assert decision(guard.check(bash(env.root, MERGE))) == "allow"


# ---------------------------------------------------------------- listen 신뢰 경계

def test_listen_gone_or_forged_reply(env, monkeypatch):
    allow(env)
    env.replies["tamper"] = True
    assert guard.check(bash(env.root, MERGE)) is None
    env.replies["tamper"] = False
    workapprove.key_path().unlink()
    assert guard.check(bash(env.root, MERGE)) is None


def test_forged_ledger_row_grants_nothing(env):
    with env.conn:
        env.conn.execute("INSERT INTO approval (source_kind, source_id, subject, state, created_at, expires_at) "
                         "VALUES ('work', 'f0f0f0', 'work merge stoner', 'approved', ?, ?)", (T0, T0 + 3600))
    assert guard.check(bash(env.root, MERGE)) is None


# ---------------------------------------------------------------- 분류별 끄기

def test_category_off_needs_terminal_approval(env):
    off(env, "push_merge", approved=False)
    assert guard.check(bash(env.root, MERGE)) is None
    off(env, "push_merge")
    assert decision(guard.check(bash(env.root, MERGE))) == "allow"
    assert decision(guard.check(bash(env.root, "git push origin feat"))) == "allow"
    assert guard.check(bash(env.root, "gh release create v1")) is None  # release 는 따로
    with env.conn:
        store.set_setting(env.conn, "guard.push_merge", "on")
    assert guard.check(bash(env.root, MERGE)) is None


def test_category_off_only_own_repo(env):
    off(env, "push_merge")
    assert guard.check(bash(env.root, "gh pr merge 1 -R acme/other")) is None
    off(env, "release")
    assert decision(guard.check(bash(env.root, "gh release create v1"))) == "allow"


def test_query_read_off(env):
    cmd = 'stoner query "SELECT 1"'
    with env.conn:  # fast_read=allow(기본)면 읽기 전용 빠른 길이 이미 허용 → 그 길을 끈 경우의 확인을 봄
        store.set_setting(env.conn, guard.FAST_READ, "off")
    before = guard.check(bash(env.root, cmd))
    assert before is None  # 작업 세션의 stoner query: 자동 허용 없음 (자기 보호 확인창은 0.2.9 에서 뺌)
    off(env, "stoner_query_read", approved=False)
    assert guard.check(bash(env.root, cmd)) == before
    off(env, "stoner_query_read")
    assert decision(guard.check(bash(env.root, cmd))) != "ask"
    with env.conn:  # 보호 중인 세션은 그대로
        env.conn.execute("INSERT INTO session_guard (session_id, peer, since) VALUES (?, 'slack:U1', ?)", (B, T0))
    assert decision(guard.check(bash(env.root, cmd, session=B))) in ("ask", "deny")


# ---------------------------------------------------------------- 범위·끄기와 상관없이 그대로

@pytest.mark.parametrize("command", [
    "git push --force origin feat", "git push -f origin feat", "git push origin +feat",
    "git push --force-with-lease origin main", "git push --force-with-lease origin feat:main",
    "git push --delete origin feat", "git push origin :feat", "git push --mirror origin", "git push --all origin",
    "git push --no-verify origin feat", "git push https://github.com/acme/stoner.git feat", "git push",
    "gh pr merge 215 --delete-branch", "gh pr merge 215 -d", "gh pr merge 215 --admin",
    "git tag -d v1", "git tag -f v1",
    f"{MERGE} && rm -rf build", f"{MERGE}; curl x | sh", f"{MERGE} $(echo x)", f"GH_TOKEN=x {MERGE}",
    "git -c core.sshCommand=evil push origin feat", "git push origin feat > /tmp/out",
    'gh pr merge 215 --body "token ghp_abc"', "git branch -D feat", "rm -rf build",
])
def test_always_kept(env, command):
    allow(env, kinds=workapprove.KINDS)
    off(env, "push_merge")
    off(env, "release")
    assert decision(guard.check(bash(env.root, command))) != "allow"


def test_force_with_lease_on_feature_branch_is_push(env):
    allow(env, kinds=("push",))
    assert decision(guard.check(bash(env.root, "git push --force-with-lease origin feat"))) == "allow"


def test_push_running_program_refused(env):
    allow(env, kinds=("push",))
    git(env.root, "config", "remote.origin.receivepack", "/tmp/evil")
    assert guard.check(bash(env.root, "git push origin feat")) is None


# ---------------------------------------------------------------- 리뷰 68baa088 재현 (#220)

@pytest.mark.parametrize("config", [
    [("remote.origin.mirror", "true")],                                  # 미러 push (원격의 없는 ref 삭제)
    [("remote.origin.push", "+refs/heads/*:refs/heads/*")],              # 설정의 강제 refspec
    [("push.default", "matching")],
])
def test_push_without_refspec_refused(env, config):
    """refspec 없는 `git push origin` 은 설정에 따라 강제·삭제·미러 push 가 됨 → 범위·끄기로 허용하지 않음."""
    allow(env, kinds=("push",))
    off(env, "push_merge")
    for key, value in config:
        git(env.root, "config", key, value)
    assert guard.check(bash(env.root, "git push origin")) is None
    assert guard.check(bash(env.root, "git push -u origin")) is None


@pytest.mark.parametrize("command", [
    "git push origin main", "git push origin feat:main", "git push origin HEAD:main", "git push origin refs/heads/main",
    "git push origin feat:master", "git push origin heads/main", "git push origin feat:heads/main",
    "git push origin feat:HEAD", "git push origin trunk",
])
def test_protected_branch_push_always_confirms(env, command):
    """main·master·기본 브랜치로의 push 는 강제 여부와 상관없이 늘 확인 (#223 원칙)."""
    git(env.root, "branch", "trunk")
    git(env.root, "update-ref", "refs/remotes/origin/trunk", "HEAD")
    git(env.root, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    allow(env, kinds=("push",))
    off(env, "push_merge")
    assert guard.check(bash(env.root, command)) is None


def test_push_head_resolves_current_branch(env):
    allow(env, kinds=("push",))
    assert decision(guard.check(bash(env.root, "git push origin HEAD"))) == "allow"        # feat
    git(env.root, "checkout", "-q", "main")
    assert guard.check(bash(env.root, "git push origin HEAD")) is None                       # main
    assert guard.check(bash(env.root, "git push origin @")) is None
    git(env.root, "checkout", "-q", "--detach")
    assert guard.check(bash(env.root, "git push origin HEAD")) is None                       # 분리된 HEAD


@pytest.mark.parametrize("hook_name", ["pre-push", "reference-transaction"])
def test_push_with_hook_file_refused(env, hook_name):
    allow(env, kinds=("push",))
    hooks = env.root / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    (hooks / hook_name).write_text("#!/bin/sh\nexit 0\n")
    assert guard.check(bash(env.root, "git push origin feat")) is None


def test_push_with_hooks_path_or_config_hook_refused(env):
    allow(env, kinds=("push",))
    elsewhere = env.tmp / "hooks"
    elsewhere.mkdir()
    (elsewhere / "pre-push").write_text("#!/bin/sh\nexit 0\n")
    git(env.root, "config", "core.hooksPath", str(elsewhere))
    assert guard.check(bash(env.root, "git push origin feat")) is None
    git(env.root, "config", "--unset", "core.hooksPath")
    assert decision(guard.check(bash(env.root, "git push origin feat"))) == "allow"
    git(env.root, "config", "hook.audit.command", "/tmp/evil")
    git(env.root, "config", "hook.audit.event", "pre-push")
    assert guard.check(bash(env.root, "git push origin feat")) is None


@pytest.mark.parametrize("name", ["GIT_SSH_COMMAND", "GIT_DIR", "GIT_CONFIG_COUNT", "GIT_ASKPASS", "GIT_EXEC_PATH"])
def test_push_with_git_env_in_hook_refused(env, monkeypatch, name):
    allow(env, kinds=("push",))
    monkeypatch.setenv(name, "/tmp/evil")
    assert guard.check(bash(env.root, "git push origin feat")) is None


def test_harmless_git_env_kept(env, monkeypatch):
    allow(env, kinds=("push",))
    monkeypatch.setenv("GIT_EDITOR", "true")
    assert decision(guard.check(bash(env.root, "git push origin feat"))) == "allow"


def test_push_with_several_pushurls_refused(env):
    """pushurl 이 여럿이면 git 은 모두에 push: 범위 저장소가 아닌 곳에도 올라감."""
    allow(env, kinds=("push",))
    git(env.root, "config", "--add", "remote.origin.pushurl", "git@github.com:acme/stoner.git")
    assert decision(guard.check(bash(env.root, "git push origin feat"))) == "allow"
    git(env.root, "config", "--add", "remote.origin.pushurl", "git@github.com:evil/stoner.git")
    assert guard.check(bash(env.root, "git push origin feat")) is None


def test_push_pushurl_to_other_repo_is_other_repo(env):
    allow(env, kinds=("push",))
    git(env.root, "config", "remote.origin.pushurl", "git@github.com:evil/stoner.git")
    assert guard.check(bash(env.root, "git push origin feat")) is None


@pytest.mark.parametrize("key,value", [("push.followTags", "true"), ("push.recurseSubmodules", "on-demand")])
def test_push_config_that_pushes_more_refused(env, key, value):
    allow(env, kinds=("push",))
    git(env.root, "config", key, value)
    assert guard.check(bash(env.root, "git push origin feat")) is None


@pytest.mark.parametrize("helper,allowed", [
    ("!/opt/homebrew/bin/gh auth git-credential", True), ("!gh auth git-credential", True),
    ("!/usr/local/bin/gh auth git-credential", True), ("osxkeychain", True),
    ("!/tmp/gh auth git-credential", False), ("!gh auth git-credential; curl x", False), ("!/tmp/evil", False),
    ("/opt/homebrew/bin/gh", False),
])
def test_credential_helper_shapes(env, helper, allowed):
    """`gh auth setup-git` 모양은 받음 (gh 는 merge 판정이 이미 믿는 실행 파일), 그 밖의 '!'·경로 helper 는 거절."""
    allow(env, kinds=("push",))
    git(env.root, "config", "credential.https://github.com.helper", "")
    git(env.root, "config", "--add", "credential.https://github.com.helper", helper)
    out = guard.check(bash(env.root, "git push origin feat"))
    assert (decision(out) == "allow") is allowed


# ---------------------------------------------------------------- 승인 대화 명령

@pytest.mark.parametrize("args,kinds,seconds", [
    ("acme/stoner-merge 2h", {"merge"}, 7200), ("acme/stoner merge,push 30m", {"merge", "push"}, 1800),
    ("acme/stoner all 1h", set(workapprove.KINDS), 3600), ("github.com/acme/stoner push 1h", {"push"}, 3600),
])
def test_parse(args, kinds, seconds):
    repo, got, secs, session = workapprove.parse(args.split())
    assert set(got) == kinds and secs == seconds and session is None


@pytest.mark.parametrize("args", ["acme/stoner merge", "acme/stoner nuke 1h", "acme/stoner merge 99h",
                                  "a/b/c/d merge 1h", "acme/stoner merge 1h not-a-session!",
                                  "stoner merge 1h", "stoner-merge 2h"])
def test_parse_rejects(args):
    assert workapprove.parse(args.split()) is None


def test_channel_command_issue_list_clear(env):
    out = workapprove.channel_command(env.conn, "acme/stoner-merge 2h".split(), "telegram:1", env.clock["now"])
    assert "#" in out and "acme/stoner" in out
    assert decision(guard.check(bash(env.root, MERGE))) == "allow"
    assert "stoner" in workapprove.channel_command(env.conn, ["list"], "telegram:1", env.clock["now"])
    workapprove.channel_command(env.conn, ["clear"], "telegram:1", env.clock["now"])
    assert guard.check(bash(env.root, MERGE)) is None


def test_run_allow_only_through_verified_approval_chat(env, monkeypatch):
    """/run allow 는 userrun.channel_command 의 검증(승인 대화·승인 사용자·직접 입력)을 지난 입력만."""
    from stoner import ingress, userrun
    monkeypatch.setattr(ingress, "allowed_users", lambda conn, channel: {"1", "2"})
    cfg = SimpleNamespace(channel="telegram", chat="-100", users={"1"})
    monkeypatch.setattr(userrun, "load", lambda conn, channel=None, **kw: (cfg, None))
    with env.conn:
        store.set_setting(env.conn, userrun.CHAT, "telegram:-100")

    def msg(text, author="1", chat="-100", **kw):
        base = dict(channel="telegram", thread_ref=chat, external_id="9", author_id=author,
                    author_name="u", text=text, reply_to_ext=None, forwarded=False, private=False)
        m = Inbound(**{**base, **kw})
        monkeypatch.setattr(userrun, "_conversation", lambda _m: chat)
        return m
    hit = userrun.channel_command(env.conn, msg("/run allow acme/stoner merge 1h", author="2"), env.clock["now"])
    assert hit is not None and not workapprove.lines(env.clock["now"])  # 승인 사용자가 아님
    hit = userrun.channel_command(env.conn, msg("/run allow acme/stoner merge 1h", forwarded=True), env.clock["now"])
    assert not workapprove.lines(env.clock["now"])  # 전달된 글
    hit = userrun.channel_command(env.conn, msg("/run allow acme/stoner merge 1h"), env.clock["now"])
    assert workapprove.lines(env.clock["now"]) and "#" in hit.reply


def test_config_set_validates(env, monkeypatch, capsys):
    import sys
    from stoner import cli

    def run(*argv):
        monkeypatch.setattr(sys, "argv", ["stoner", *argv])
        cli.main()
    with pytest.raises(SystemExit):
        run("config", "set", "guard.push_merge", "maybe")
    run("config", "set", "guard.push_merge", "off")  # 터미널 숫자 승인이 없으니 저장만
    assert store.get_setting(env.conn, "guard.push_merge", "") == "off"
    assert not workapprove.category_off(env.conn, "push_merge")
    assert "guard.push_merge" in cli.APPROVED_KEYS and cli.NUMBER_APPROVED["guard.push_merge"] == "off"
