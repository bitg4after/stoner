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
    protected = "stoner config set telegram_allowed_users 1"
    assert _decision(_payload(protected, "default"))["permissionDecision"] == guard.ASK
    out = _decision(_payload(protected, guard.BYPASS_MODE))
    assert out["permissionDecision"] == guard.DENY and KEY in out["permissionDecisionReason"]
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


def test_failed_judgement_denies_in_bypass():
    payload = _payload("x", guard.BYPASS_MODE)
    assert json.loads(guard.failed_ask(payload))["hookSpecificOutput"]["permissionDecision"] == guard.DENY
    assert json.loads(guard.failed_ask())["hookSpecificOutput"]["permissionDecision"] == guard.ASK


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
