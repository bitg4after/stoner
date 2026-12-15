"""작업 세션 권한 모드를 폴더별로 (worker_permission_bypass_dirs).

승인된 폴더 안(하위 포함)에서 띄우는 작업 세션만 권한 확인을 생략: Claude bypassPermissions, Codex
--ask-for-approval never + --sandbox workspace-write. 목록 밖·승인 전·dispatcher 는 지금과 같음.
bypass 세션에서도 stoner guard hook 은 그대로 돌고, 확인(ask) 판정은 거부(deny)로 바뀜.
"""
import json
from pathlib import Path

import pytest

from stoner import guard, hook, ingress, store, top_config
from tests.test_assignment_lease_cli import NOW, conn  # noqa: F401
from tests.test_assignment_reassign_review import launch

KEY = ingress.WORKER_BYPASS


@pytest.fixture(autouse=True)
def _home_outside_tmp(monkeypatch, tmp_path_factory, tmp_path):
    """conftest 는 HOME 을 tmp_path 아래에 둠 → tmp_path 가 홈 상위 폴더라 목록에 못 넣음. 홈을 따로 둠.
    실제 원장·설치 폴더를 건드리지 않게 HOME·STONER_HOME·STONER_DB·TMPDIR 를 모두 임시로."""
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
    monkeypatch.setenv("STONER_HOME", str(tmp_path_factory.mktemp("stoner-home")))
    monkeypatch.setenv("STONER_DB", str(tmp_path / "isolated.sqlite"))
    monkeypatch.setenv("TMPDIR", str(tmp_path_factory.mktemp("tmpdir")))
    assert str(store.db_path()).startswith(str(tmp_path))


def allow(conn, *dirs):  # noqa: F811
    with conn:
        store.set_setting(conn, KEY, json.dumps([str(d) for d in dirs]))
        store.approve_setting(conn, KEY)


# ---------- 설정값 읽기 ----------

def test_parse_accepts_json_list_and_commas():
    assert ingress.parse_bypass_dirs("") == []
    assert ingress.parse_bypass_dirs(' ["~/stoner", "~/stoner-wt"] ') == ["~/stoner", "~/stoner-wt"]
    assert ingress.parse_bypass_dirs("~/stoner, /opt/work ,") == ["~/stoner", "/opt/work"]


@pytest.mark.parametrize("value", ["stoner", "./x", "/", "~", "~/", "[1]", "[\"~/a\"", '{"a": 1}'])
def test_parse_rejects_relative_root_home_and_bad_json(value):
    with pytest.raises(ValueError):
        ingress.parse_bypass_dirs(value)
    with pytest.raises(ValueError):  # 홈 폴더 전체 (지금 HOME 기준)
        ingress.parse_bypass_dirs(str(Path.home()))


# ---------- 폴더 매칭 ----------

def test_default_is_empty_and_no_flags(conn, tmp_path):  # noqa: F811
    assert ingress.bypass_dirs(conn) == []
    assert not ingress.worker_bypass(conn, tmp_path)


def test_unapproved_or_changed_value_is_ignored(conn, tmp_path):  # noqa: F811
    with conn:
        store.set_setting(conn, KEY, json.dumps([str(tmp_path)]))
    assert not ingress.worker_bypass(conn, tmp_path), "터미널 승인 전에는 쓰지 않음"
    allow(conn, tmp_path / "a")
    assert ingress.worker_bypass(conn, tmp_path / "a")
    with conn:  # 승인 뒤 세션이 값을 넓혀도 승인과 다르면 무시
        store.set_setting(conn, KEY, json.dumps([str(tmp_path)]))
    assert not ingress.worker_bypass(conn, tmp_path / "a")


def test_subfolders_match_but_sibling_prefixes_do_not(conn, tmp_path):  # noqa: F811
    root, sibling = tmp_path / "stoner-wt", tmp_path / "stoner-wt2"
    (root / "feat/deep").mkdir(parents=True)
    sibling.mkdir()
    allow(conn, root)
    assert ingress.worker_bypass(conn, root)
    assert ingress.worker_bypass(conn, root / "feat/deep")
    assert not ingress.worker_bypass(conn, sibling)
    assert not ingress.worker_bypass(conn, tmp_path)
    assert not ingress.worker_bypass(conn, "")


def test_dotdot_is_resolved_before_matching(conn, tmp_path):  # noqa: F811
    root, outside = tmp_path / "in", tmp_path / "out"
    (root / "sub").mkdir(parents=True)
    outside.mkdir()
    allow(conn, root)
    assert not ingress.worker_bypass(conn, f"{root}/sub/../../out")
    assert ingress.worker_bypass(conn, f"{root}/sub/..")


def test_symlinks_are_resolved_on_both_sides(conn, tmp_path):  # noqa: F811
    real, outside = tmp_path / "real", tmp_path / "outside"
    (real / "wt").mkdir(parents=True)
    outside.mkdir()
    (tmp_path / "into").symlink_to(real)  # 목록 밖 이름이지만 실제로는 안
    (real / "escape").symlink_to(outside)  # 목록 안 이름이지만 실제로는 밖
    (tmp_path / "alias").symlink_to(real)
    allow(conn, tmp_path / "alias")  # 목록에 심볼릭 링크를 적어도 실제 경로로 비교
    assert ingress.worker_bypass(conn, tmp_path / "into/wt")
    assert ingress.worker_bypass(conn, real / "wt")
    assert not ingress.worker_bypass(conn, real / "escape")


def test_tilde_entries_follow_home(conn, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "stoner-wt/x").mkdir(parents=True)
    with conn:
        store.set_setting(conn, KEY, '["~/stoner-wt"]')
        store.approve_setting(conn, KEY)
    assert ingress.worker_bypass(conn, tmp_path / "stoner-wt/x")
    assert not ingress.worker_bypass(conn, tmp_path)


# ---------- 시작 옵션 ----------

def test_launch_flags_per_engine():
    claude = ingress.LaunchProfile("claude", bypass=True).argv("sid", "go", None)
    assert claude[-3:-1] == list(ingress.CLAUDE_BYPASS_ARGS) and claude[-1] == "go"
    codex = ingress.LaunchProfile("codex", bypass=True).argv("sid", "go", None)
    assert codex[-5:-1] == ["--ask-for-approval", "never", "--sandbox", "workspace-write"] and codex[-1] == "go"
    for engine in ("claude", "codex"):
        plain = ingress.LaunchProfile(engine).argv("sid", "go", None)
        assert not {"bypassPermissions", "never", "--dangerously-skip-permissions", "danger-full-access"} & set(plain)
    assert "danger-full-access" not in codex  # sandbox 는 유지


def _spawned(monkeypatch):
    seen = []
    monkeypatch.setattr(ingress, "spawn", lambda *args, **kwargs: seen.append((args, kwargs)))
    return seen


@pytest.mark.parametrize("engine", ["claude", "codex"])
def test_new_worker_inside_listed_folder_skips_prompts(conn, monkeypatch, tmp_path, engine):  # noqa: F811
    allow(conn, tmp_path)
    launch(conn, monkeypatch, tmp_path, engine)  # spawn 을 비움 → 다시 감싸서 확인
    seen = _spawned(monkeypatch)
    from tests.test_assignment_lease_cli import DISP, channel_request
    ingress.handoff_new(conn, DISP, str(tmp_path), "second task", NOW + 1, refs=[channel_request(conn)], engine=engine)
    (_, kwargs), = seen
    assert kwargs["profile"].bypass and kwargs["profile"].engine == engine


@pytest.mark.parametrize("engine", ["claude", "codex"])
def test_new_worker_outside_listed_folder_is_unchanged(conn, monkeypatch, tmp_path, engine):  # noqa: F811
    (tmp_path / "listed").mkdir()
    allow(conn, tmp_path / "listed")
    launch(conn, monkeypatch, tmp_path, engine)
    seen = _spawned(monkeypatch)
    from tests.test_assignment_lease_cli import DISP, channel_request
    ingress.handoff_new(conn, DISP, str(tmp_path), "second task", NOW + 1, refs=[channel_request(conn)], engine=engine)
    (_, kwargs), = seen
    assert not kwargs.get("profile", ingress.DEFAULT_LAUNCH).bypass


@pytest.mark.parametrize("engine", ["claude", "codex"])
def test_explicit_cli_bypass_applies_only_to_flagged_launch(conn, monkeypatch, tmp_path, engine):  # noqa: F811
    import sys

    from stoner import cli, mailbox
    from tests.test_assignment_lease_cli import DISP

    allow(conn, tmp_path)
    launch(conn, monkeypatch, tmp_path, engine)
    seen = _spawned(monkeypatch)
    monkeypatch.setattr(mailbox, "sender_verified", lambda *a, **kw: True)
    monkeypatch.setattr(cli, "_push", lambda conn: None)
    monkeypatch.setattr(sys, "argv", ["stoner", "config", "set", "worker_permission_mode", "explicit"])
    cli.main()

    base = ["stoner", "send", "--from", DISP, "--kind", "handoff", "--to", f"new:{tmp_path}",
            "--engine", engine, "another task"]
    monkeypatch.setattr(sys, "argv", base)
    cli.main()
    monkeypatch.setattr(sys, "argv", [*base, "--bypass"])
    cli.main()

    assert [kw.get("profile", ingress.DEFAULT_LAUNCH).bypass for _, kw in seen] == [False, True]
    profile = seen[-1][1]["profile"]
    argv = profile.argv("sid", "go", None)
    expected = ingress.CLAUDE_BYPASS_ARGS if engine == "claude" else ingress.CODEX_BYPASS_ARGS
    assert tuple(argv[-len(expected)-1:-1]) == expected


@pytest.mark.parametrize("reason", ["folder", "outside-root", "unverified", "guarded"])
def test_explicit_bypass_refuses_without_authority(conn, monkeypatch, tmp_path, reason):  # noqa: F811
    from tests.test_assignment_lease_cli import DISP

    root = tmp_path / "work"
    root.mkdir()
    launch(conn, monkeypatch, root, "claude")
    seen = _spawned(monkeypatch)
    path = tmp_path if reason == "outside-root" else root
    if reason != "folder":
        allow(conn, tmp_path)
    if reason == "guarded":
        conn.execute("INSERT INTO guard_pending (at) VALUES (?)", (NOW,))
        conn.commit()

    before = conn.execute("SELECT COUNT(*) FROM message").fetchone()
    with pytest.raises(ValueError, match="--bypass"):
        ingress.handoff_new(conn, DISP, str(path), "another task", NOW + 1,
                            bypass=True, sender_verified=reason != "unverified")
    assert not seen
    assert conn.execute("SELECT COUNT(*) FROM message").fetchone() == before


def test_failover_relaunch_uses_the_same_folder_rule(conn, monkeypatch, tmp_path):  # noqa: F811
    from stoner import lease_failover
    seen = _spawned(monkeypatch)
    allow(conn, tmp_path / "in")
    (tmp_path / "in").mkdir()
    lease_failover._launch_worker(conn, "sid-1", str(tmp_path / "in"), "t", 7, "preset:tmux", ingress.LaunchProfile())
    lease_failover._launch_worker(conn, "sid-2", str(tmp_path), "t", 7, "preset:tmux", ingress.LaunchProfile())
    assert [kw["profile"].bypass for _, kw in seen] == [True, False]


# ---------- guard 는 bypass 에서도 돌고, 확인은 거부로 ----------

def _decision(payload):
    out = hook.handle("claude", payload, NOW)  # 설치된 PreToolUse hook 과 같은 길
    return json.loads(out)["hookSpecificOutput"] if out else None


def _payload(command, mode):
    return {"session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": "/repo",
            "tool_input": {"command": command}, "permission_mode": mode}


def test_guard_still_runs_and_denies_instead_of_asking_in_bypass(conn):  # noqa: F811
    with conn:
        store.insert_session(conn, "s1", "claude", None, [], "/repo", None, NOW)
    protected = "stoner config set telegram_allowed_users 1"  # 자기 보호 확인창·거부는 0.2.9 에서 뺌
    assert _decision(_payload(protected, "default")) is None
    assert _decision(_payload(protected, guard.BYPASS_MODE)) is None
    secret = _decision(_payload("cat ~/.aws/credentials", guard.BYPASS_MODE))
    assert secret["permissionDecision"] == guard.DENY  # 비밀값 차단은 그대로
    assert _decision(_payload("cat ~/.aws/credentials", "default")) is None  # 평소엔 Claude Code 확인 창 몫 (그대로)
    env_file = _decision({**_payload("", guard.BYPASS_MODE), "tool_name": "Read",
                          "tool_input": {"file_path": "/repo/.env"}})
    assert env_file["permissionDecision"] == guard.DENY
    for publish in ("git push -u origin HEAD", "gh pr create --fill"):  # 'PR 까지 자율' 범위는 막지 않음
        assert _decision(_payload(publish, guard.BYPASS_MODE)) is None, publish
    read = _decision(_payload("git status", guard.BYPASS_MODE))
    assert read is None or read["permissionDecision"] == "allow"  # 읽기는 그대로 통과


# ---------- 설정 화면·config ----------

def test_top_config_exposes_and_requires_number_approval(conn, tmp_path):  # noqa: F811
    assert KEY in top_config.SETTINGS
    assert not top_config.valid(KEY, "relative/dir") and not top_config.valid(KEY, "/")
    value = json.dumps([str(tmp_path)])
    assert top_config.valid(KEY, value) and top_config.valid(KEY, "")
    assert top_config.needs_number(KEY, value) and not top_config.needs_number(KEY, "")
    with conn:
        top_config.stage(conn, KEY, value)
    assert top_config.approval_note(conn, KEY, value, value)  # 승인 전: 터미널 안내
    assert not ingress.worker_bypass(conn, tmp_path)
    with conn:
        store.approve_setting(conn, KEY)
    assert ingress.worker_bypass(conn, tmp_path) and not top_config.approval_note(conn, KEY, value, value)
    with conn:  # 화면에서 값을 바꾸면 이전 승인은 지워짐
        top_config.stage(conn, KEY, json.dumps([str(tmp_path / "x")]))
    assert not ingress.worker_bypass(conn, tmp_path / "x")


def test_cli_config_set_validates_and_waits_for_terminal_approval(conn, tmp_path, monkeypatch, capsys):  # noqa: F811
    import argparse

    from stoner import cli, guard_exception
    monkeypatch.setattr(guard_exception, "approve_at_terminal", lambda *a, **k: False)
    with pytest.raises(SystemExit):
        cli.cmd_config(argparse.Namespace(action="set", key=KEY, value="relative"))
    cli.cmd_config(argparse.Namespace(action="set", key=KEY, value=f"{tmp_path}, {tmp_path}/b"))
    assert json.loads(store.get_setting(conn, KEY, "")) == [str(tmp_path), f"{tmp_path}/b"]
    assert not ingress.worker_bypass(conn, tmp_path)


def test_top_settings_row_shows_folders_and_survives_bad_value(conn, tmp_path):  # noqa: F811
    from stoner import top

    def row():
        items = top.settings_section(conn).items
        return next(" ".join(c[0] for c in i.cells) for i in items if i.cells and i.cells[0][0] == top.t("작업 세션 권한 생략 폴더"))
    assert top.t("없음") in row()
    with conn:
        store.set_setting(conn, KEY, json.dumps([str(tmp_path)]))
    assert str(tmp_path) in row() and top.t(" (승인 안 됨 → 쓰지 않음)") in row()
    allow(conn, tmp_path)
    assert top.t(" (승인 안 됨 → 쓰지 않음)") not in row()
    with conn:  # 형식이 틀린 값도 화면이 깨지지 않고 '쓰지 않음' 으로 보임
        store.set_setting(conn, KEY, "relative/dir")
    assert "relative/dir" in row() and top.t(" (형식 오류 → 쓰지 않음)") in row()


# ---------- bypass 세션의 범위: 작업 폴더 밖 쓰기·에이전트 설정·기본 브랜치 push·merge 는 거부 (PR #230 리뷰) ----------

def _git(*args, cwd):
    import subprocess
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(conn, tmp_path):  # noqa: F811
    root = tmp_path / "wt"
    (root / "src").mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=root)
    _git("-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "x", cwd=root)
    _git("checkout", "-q", "-b", "feat", cwd=root)
    with conn:
        store.insert_session(conn, "s1", "claude", None, [], str(root), None, NOW)
    return root


def _bypass(tool, tool_input, cwd):
    out = hook.handle("claude", {"session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": tool,
                                 "cwd": str(cwd), "tool_input": tool_input, "permission_mode": guard.BYPASS_MODE}, NOW)
    return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else None


DENIED = [
    ("Write", {"file_path": "~/.claude/settings.json", "content": "{}"}),
    ("Write", {"file_path": "~/.codex/config.toml", "content": ""}),
    ("Edit", {"file_path": "~/.zshrc", "old_string": "a", "new_string": "b"}),
    ("Write", {"file_path": "{repo}/.claude/settings.json", "content": "{}"}),
    ("Write", {"file_path": "~/other-repo/a.py", "content": ""}),
    ("Bash", {"command": "sed -i 's/a/b/' ~/.zshrc"}),
    ("Bash", {"command": "rm -rf ~/other-repo"}),
    ("Bash", {"command": "cd ~ && rm -rf other-repo"}),
    ("Bash", {"command": "bash -c 'rm -rf ~/other-repo'"}),
    ("Bash", {"command": "echo x >> ~/.bashrc"}),
    ("Bash", {"command": "cp settings.json ~/.claude/settings.json"}),
    ("Bash", {"command": "git -C ~/other-repo reset --hard"}),
    ("Bash", {"command": "git push --force origin feat"}),
    ("Bash", {"command": "git push -f origin feat"}),
    ("Bash", {"command": "git push origin +feat"}),
    ("Bash", {"command": "git push origin --delete feat"}),
    ("Bash", {"command": "git push origin main"}),
    ("Bash", {"command": "git push origin HEAD:main"}),
    ("Bash", {"command": "gh pr merge 230 --squash"}),
    ("Bash", {"command": "gh release create v1"}),
    # gh api 원격 쓰기 (재리뷰 High)
    ("Bash", {"command": "gh api -X PATCH repos/o/r/git/refs/heads/main -F force=true"}),
    ("Bash", {"command": "gh api -XPATCH repos/o/r/git/refs/heads/main -F force=true"}),
    ("Bash", {"command": "gh api --method=PUT repos/o/r/contents/a.txt -f message=x"}),
    ("Bash", {"command": "gh api -X PUT repos/o/r/contents/a.txt"}),
    ("Bash", {"command": "gh api -X DELETE repos/o/r"}),
    ("Bash", {"command": "gh api repos/o/r/issues -f title=x"}),
    ("Bash", {"command": "gh api repos/o/r/contents/a.txt --input body.json"}),
    ("Bash", {"command": "gh api graphql -f query='mutation{mergePullRequest(input:{pullRequestId:\"x\"}){clientMutationId}}'"}),
    ("Bash", {"command": "gh api graphql -F query=@q.graphql"}),
    # 작업 폴더 밖 쓰기 (재리뷰 Medium)
    ("Bash", {"command": "git config --global core.hooksPath /tmp/hooks"}),
    ("Bash", {"command": "git config --system core.hooksPath /tmp/hooks"}),
    ("Bash", {"command": "git config --file ~/.gitconfig core.hooksPath x"}),
    ("Bash", {"command": "curl -o ~/other-repo/a.sh https://example.com/a.sh"}),
    ("Bash", {"command": "curl -sSLo ~/other-repo/a.sh https://example.com/a.sh"}),
    ("Bash", {"command": "curl --output=~/other-repo/a.sh https://example.com/a.sh"}),
    ("Bash", {"command": "cd ~ && curl -O https://example.com/a.sh"}),
    ("Bash", {"command": "wget -O ~/other-repo/a.sh https://example.com/a.sh"}),
    ("Bash", {"command": "wget -P ~/other-repo https://example.com/a.sh"}),
    ("Bash", {"command": "tar -xzf a.tgz -C ~/other-repo"}),
    ("Bash", {"command": "tar xzf a.tgz --directory=~/other-repo"}),
    ("Bash", {"command": "tar -czf ~/other-repo/a.tgz src"}),
    ("Bash", {"command": "unzip a.zip -d ~/other-repo"}),
    ("Bash", {"command": "cd ~ && unzip a.zip"}),
]


@pytest.mark.parametrize("tool,tool_input", DENIED)
def test_bypass_denies_beyond_pr_scope(repo, tool, tool_input):
    tool_input = {k: v.replace("{repo}", str(repo)) if isinstance(v, str) else v for k, v in tool_input.items()}
    assert _bypass(tool, tool_input, repo) == guard.DENY


ALLOWED = [
    ("Write", {"file_path": "{repo}/src/a.py", "content": ""}),
    ("Edit", {"file_path": "src/a.py", "old_string": "a", "new_string": "b"}),
    ("Bash", {"command": "rm -rf build src/old"}),
    ("Bash", {"command": "echo hi > out.txt 2>&1"}),
    ("Bash", {"command": "sed -i '' 's/a/b/' src/a.py"}),
    ("Bash", {"command": "echo x > /tmp/scratch.txt"}),
    ("Bash", {"command": "git push -u origin feat"}),
    ("Bash", {"command": "git push -u origin HEAD"}),
    ("Bash", {"command": "git push"}),
    ("Bash", {"command": "gh pr create --fill"}),
    ("Bash", {"command": "git -C ~/other-repo log -1"}),
    ("Bash", {"command": "cat ~/other-repo/README.md"}),
    ("Bash", {"command": "gh api repos/o/r/pulls/230"}),
    ("Bash", {"command": "gh api -X GET search/issues -f q=repo:o/r"}),
    ("Bash", {"command": "gh api --method GET repos/o/r/pulls/230/comments --paginate"}),
    ("Bash", {"command": "gh api graphql -f query='query{viewer{login}}'"}),
    ("Bash", {"command": "git config --global --get user.email"}),
    ("Bash", {"command": "git config user.email a@b"}),
    ("Bash", {"command": "curl -sSL https://example.com/a.json"}),
    ("Bash", {"command": "curl -o build/a.sh https://example.com/a.sh"}),
    ("Bash", {"command": "curl -o /tmp/a.sh https://example.com/a.sh"}),
    ("Bash", {"command": "wget -O - https://example.com/a.sh"}),
    ("Bash", {"command": "wget https://example.com/a.sh"}),
    ("Bash", {"command": "tar -xzf a.tgz -C build"}),
    ("Bash", {"command": "tar -tzf ~/other-repo/a.tgz"}),
    ("Bash", {"command": "tar -czf build/a.tgz -C ~/other-repo ."}),
    ("Bash", {"command": "unzip a.zip -d build"}),
    ("Bash", {"command": "unzip -l ~/other-repo/a.zip"}),
]


@pytest.mark.parametrize("tool,tool_input", ALLOWED)
def test_bypass_allows_work_up_to_a_pr(repo, tool, tool_input):
    tool_input = {k: v.replace("{repo}", str(repo)) if isinstance(v, str) else v for k, v in tool_input.items()}
    assert _bypass(tool, tool_input, repo) in (None, "allow")


def test_bypass_push_from_default_branch_is_denied(repo):
    _git("checkout", "-q", "main", cwd=repo)
    assert _bypass("Bash", {"command": "git push"}, repo) == guard.DENY
    assert _bypass("Bash", {"command": "git push -u origin HEAD"}, repo) == guard.DENY


def test_bypass_rules_only_in_bypass_mode(repo):
    out = hook.handle("claude", {"session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                                 "cwd": str(repo), "tool_input": {"command": "rm -rf ~/other-repo"},
                                 "permission_mode": "default"}, NOW)
    assert out is None  # 평소에는 Claude Code 확인 창 몫


def test_parse_rejects_folders_above_home():
    for d in (str(Path.home().parent), "/Users" if str(Path.home()).startswith("/Users/") else "/"):
        with pytest.raises(ValueError):
            ingress.parse_bypass_dirs(d)


def test_native_hook_hands_bypass_sessions_to_python(native_dir, tmp_path):
    """native hook 은 보통 표시·stoner 글자가 없는 호출을 Python 에 안 넘김 → bypass 세션은 늘 넘겨야 규칙이 돎."""
    import os
    import subprocess

    from tests.test_native_compare import base_env
    (tmp_path / "home/.stoner").mkdir(parents=True, exist_ok=True)
    (tmp_path / "wt").mkdir()
    env = base_env(tmp_path, STONER_LANG="en", STONER_DB=os.environ["STONER_DB"])

    def run(mode):
        payload = json.dumps({"session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                              "cwd": str(tmp_path / "wt"), "tool_input": {"command": "rm -rf ~/other-repo"},
                              "permission_mode": mode})
        r = subprocess.run([str(native_dir / "stoner-hook"), "claude"], input=payload, capture_output=True, text=True,
                           env=env, timeout=60)
        assert r.returncode == 0, r.stdout + r.stderr
        return json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] if r.stdout.strip() else None
    assert run(guard.BYPASS_MODE) == guard.DENY
    assert run("default") is None


# ---------- 2차 재리뷰 probe 사례 (xargs·env -S·변수 인자·gh/git 별칭·git config 접두어·tar/wget/curl/unzip) ----------

_PROBE_CASES = [line.split(" ", 1) for line in
                (Path(__file__).parent / "data" / "bypass_probe_cases.txt").read_text().splitlines()
                if line.strip() and not line.startswith("#")]


@pytest.fixture
def probe_work(tmp_path):
    """리뷰어 probe 와 같은 모양: HOME/work 가 작업 폴더(.git 있음), work/link → 홈."""
    from stoner import guard as g
    work = g._home() / "work"
    (work / ".git").mkdir(parents=True)
    (work / "link").symlink_to(g._home())
    return work


@pytest.mark.parametrize("expected,command", _PROBE_CASES)
def test_bypass_probe_cases(probe_work, expected, command):
    from stoner import guard_bypass
    got = guard_bypass._bash_reason(command, str(probe_work), [probe_work.resolve()], "s1")
    assert ("DENY" if got else "ALLOW") == expected, got
