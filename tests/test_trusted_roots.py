"""추가 작업 루트 (trusted_roots): `root` 밖이지만 사용자가 승인한 폴더에서도 `--to new` 로 작업 세션을 띄움.

- 터미널 숫자 승인(config set)을 거친 값만 씀. 값이 바뀌면 승인이 지워짐 → 작업 세션이 몰래 넓히지 못함
- 일회 승인 카드의 `/run always <코드>`: 이번 기동을 승인하면서 그 폴더를 목록에 더함 (승인 대화 검증을 지난 입력만)
"""
import argparse
from pathlib import Path
import json

import pytest

from stoner import cli, guard_exception, ingress, oprequest, store
from tests.test_assignment_lease_cli import DISP, NOW, channel_request, conn  # noqa: F401
from tests.test_operation_request import (  # noqa: F401  (fixtures)
    T0, cycle, code_of, env, launcher, only, send_fails, type_in)
from tests.test_userrun import group

KEY = ingress.TRUSTED_ROOTS


def trust(conn, *dirs):  # noqa: F811
    with conn:
        store.set_setting(conn, KEY, json.dumps([str(d) for d in dirs]))
        store.approve_setting(conn, KEY)


@pytest.fixture
def dirs(conn, monkeypatch, tmp_path):  # noqa: F811
    root, extra = tmp_path / "work", tmp_path / "stoner"
    (extra / "sub").mkdir(parents=True)
    root.mkdir()
    with conn:
        ingress.assign(conn, DISP, NOW - 90)
        store.set_setting(conn, "dispatcher_command", "preset:tmux")
    monkeypatch.setenv("STONER_ROOT", str(root))
    seen = []
    monkeypatch.setattr(ingress, "spawn", lambda *a, **kw: seen.append(kw))
    return root, extra, seen


def _launch(conn, path):  # noqa: F811
    return ingress.handoff_new(conn, DISP, str(path), "task", NOW, refs=[channel_request(conn)])


def test_approved_trusted_root_launches_outside_root(conn, dirs):  # noqa: F811
    _, extra, seen = dirs
    with pytest.raises(ingress.OutsideRoot):
        _launch(conn, extra / "sub")
    trust(conn, extra)
    _launch(conn, extra / "sub")
    assert len(seen) == 1


def test_unapproved_or_widened_value_is_ignored(conn, dirs, tmp_path):  # noqa: F811
    _, extra, seen = dirs
    with conn:
        store.set_setting(conn, KEY, json.dumps([str(extra)]))
    with pytest.raises(ingress.OutsideRoot):  # 승인 전
        _launch(conn, extra)
    trust(conn, extra / "sub")
    with conn:  # 승인 뒤 세션이 값을 넓힘 → 승인과 달라 무시
        store.set_setting(conn, KEY, json.dumps([str(extra)]))
    with pytest.raises(ingress.OutsideRoot):
        _launch(conn, extra / "sub")
    assert seen == []


def test_bypass_flag_is_allowed_under_a_trusted_root(conn, dirs, monkeypatch):  # noqa: F811
    _, extra, seen = dirs
    trust(conn, extra)
    with conn:
        store.set_setting(conn, ingress.WORKER_BYPASS, json.dumps([str(extra)]))
        store.approve_setting(conn, ingress.WORKER_BYPASS)
    ingress.handoff_new(conn, DISP, str(extra), "task", NOW, refs=[channel_request(conn)], bypass=True,
                        sender_verified=True)
    assert seen[0]["profile"].bypass


def test_config_set_validates_and_needs_terminal_number(conn, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(guard_exception, "approve_at_terminal", lambda *a, **k: False)
    for bad in ("relative", "/"):
        with pytest.raises(SystemExit):
            cli.cmd_config(argparse.Namespace(action="set", key=KEY, value=bad))
    cli.cmd_config(argparse.Namespace(action="set", key=KEY, value=str(tmp_path / "x")))
    assert json.loads(store.get_setting(conn, KEY, "")) == [str(tmp_path / "x")]
    assert ingress.trusted_roots(conn) == []
    assert KEY in cli.APPROVED_KEYS and KEY in ingress.WATCHED_SETTINGS


# ---------- 일회 승인 카드: /run always <코드> ----------

def digits(env) -> str:  # noqa: F811
    return code_of(env).removeprefix("/run ").strip()


def test_run_always_launches_once_and_trusts_the_folder(env, launcher, monkeypatch):  # noqa: F811
    send_fails(monkeypatch, "밖에서 할 일", "--kind", "handoff", "--to", f"new:{env.outside}")
    cycle(env, T0 + 1)
    assert "/run always" in env.ch.sent[-1][1]
    type_in(env, group(1, f"/run always {digits(env)}"), T0 + 30)
    assert only(env)["state"] == "approved" and len(launcher) == 1
    assert ingress.trusted_roots(env.conn) == [env.outside.resolve()]
    # 다음 기동은 카드 없이 바로
    monkeypatch.setattr("sys.argv", ["stoner", "send", "--kind", "handoff", "--to", f"new:{env.outside}", "다음 일"])
    cli.main()
    assert len(launcher) == 2


def test_plain_code_does_not_trust_the_folder(env, launcher, monkeypatch):  # noqa: F811
    send_fails(monkeypatch, "밖에서 할 일", "--kind", "handoff", "--to", f"new:{env.outside}")
    cycle(env, T0 + 1)
    type_in(env, group(1, code_of(env)), T0 + 30)
    assert len(launcher) == 1 and ingress.trusted_roots(env.conn) == []


def test_run_always_is_refused_for_non_launch_cards(env, monkeypatch):  # noqa: F811
    from tests.test_operation_request import refuse_attach
    refuse_attach(env, monkeypatch)
    cycle(env, T0 + 1)
    code = digits(env)
    type_in(env, group(1, f"/run always {code}"), T0 + 30)
    assert only(env)["state"] == "presented", "첨부 카드는 always 로 승인되지 않음 (코드는 그대로 살아 있음)"
    assert code in oprequest.codes() and ingress.trusted_roots(env.conn) == []


def test_wrong_run_always_codes_count_as_failures(env, monkeypatch):  # noqa: F811
    """틀린 코드를 /run always 로 넣어도 실패로 셈 → MAX_FAILS 번이면 열린 요청을 모두 취소 (코드 맞히기 방지)."""
    from stoner import userrun
    from tests.test_operation_request import refuse_attach
    refuse_attach(env, monkeypatch)
    cycle(env, T0 + 1)
    real = digits(env)
    wrong = next(f"{n:06d}" for n in range(10 ** 6) if f"{n:06d}" != real)
    for i in range(userrun.MAX_FAILS):
        type_in(env, group(10 + i, f"/run always {wrong}"), T0 + 30 + i)
    assert only(env)["state"] == "revoked" and real not in oprequest.codes()


@pytest.mark.parametrize("which", ["ssh", "stoner-data"])
def test_sensitive_folders_are_refused(conn, which, tmp_path):  # noqa: F811
    """비밀값·stoner 데이터 폴더는 추가 루트·권한 생략 목록 어디에도 못 넣음 (설정·/run always 둘 다)."""
    path = Path.home() / ".ssh" if which == "ssh" else store.data_dir()
    path.mkdir(parents=True, exist_ok=True)
    for key in (KEY, ingress.WORKER_BYPASS):
        with pytest.raises(ValueError):
            ingress.parse_bypass_dirs(str(path), key)
    with pytest.raises(ValueError), conn:
        ingress.trust_root(conn, path.resolve())
    assert ingress.trusted_roots(conn) == []
