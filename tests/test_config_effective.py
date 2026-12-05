"""stoner config get: 승인이 필요한 설정은 '저장값 (승인 여부 → 실제 적용값)' 을 함께 보여 줌.

근거: 2026-12-06 동작 테스트에서 capability_routing=enforce 가 저장만 되고 승인이 안 돼 실제로는 warn 으로 동작했는데,
config get 은 저장값(enforce)만 보여 줘서 send --explain 으로 돌려 봐야 알 수 있었음."""
import argparse

import pytest

from stoner import cli, store


@pytest.fixture
def get(monkeypatch, capsys):
    monkeypatch.setenv("STONER_LANG", "ko")

    def run(key):
        cli.cmd_config(argparse.Namespace(action="get", key=key, value=None))
        return capsys.readouterr().out

    return run


def _set(key, value, approve=False):
    with store.connect() as conn:
        store.set_setting(conn, key, value)
        if approve:
            store.approve_setting(conn, key)


@pytest.mark.parametrize("key, value, effective", [
    ("capability_routing", "enforce", "warn"),
    ("capability_routing_explicit", "enforce", "warn"),
    ("guard_evaluator", "table", "legacy"),
    ("guard_exceptions", "on", "off"),
    ("scope_matching", "on", "compare"),
    ("assignment_failover", "on", "off"),
    ("engine_contract_codex_queue", "on", "off"),
])
def test_unapproved_enabling_value_shows_what_actually_runs(get, key, value, effective):
    _set(key, value)
    out = get(key)
    assert out.split()[:2] == [key, value]
    assert f"(승인 안 됨 → 실제 {effective})" in out


@pytest.mark.parametrize("key, value", [
    ("capability_routing", "enforce"), ("guard_evaluator", "table"), ("scope_matching", "on"),
    ("assignment_failover", "on"), ("engine_contract_codex_queue", "on"),
])
def test_approved_enabling_value_is_marked_approved(get, key, value):
    _set(key, value, approve=True)
    out = get(key)
    assert out.split()[:3] == [key, value, "(승인됨)"]


def test_approved_but_still_off_because_of_another_setting(get):
    """guard_exceptions=on 은 승인돼도 guard_evaluator=table 이 승인돼야 켜짐 → 실제 값을 따로 보여 줌."""
    _set("guard_exceptions", "on", approve=True)
    assert "(승인됨 → 실제 off)" in get("guard_exceptions")
    _set("guard_evaluator", "table", approve=True)
    assert get("guard_exceptions").split()[:3] == ["guard_exceptions", "on", "(승인됨)"]


def test_command_settings_show_whether_they_are_used(get):
    _set("summarizer", "claude -p")
    with store.connect() as conn:
        store.set_setting(conn, store.APPROVAL_INIT, "1")  # 이 확인 전부터 있던 값으로 보지 않게
    assert "(승인 안 됨 → 쓰지 않음)" in get("summarizer")
    _set("summarizer", "claude -p", approve=True)
    assert "claude -p (승인됨)" in get("summarizer")


@pytest.mark.parametrize("key, value", [
    ("capability_routing", "warn"), ("capability_routing", "off"), ("guard_evaluator", "legacy"),
    ("scope_matching", "compare"), ("assignment_failover", "off"), ("run_enabled", "off"), ("lang", "ko"),
])
def test_values_that_need_no_approval_print_as_before(get, key, value):
    _set(key, value)
    out = get(key)
    assert "승인" not in out.split(value, 1)[1].split("  ")[0]
    assert out.split()[:2] == [key, value]


def test_unset_values_print_as_before(get):
    out = get(None)
    assert "승인됨" not in out and "승인 안 됨" not in out


# ---------- #176 리뷰 2: 표시만으로 승인 기록을 바꾸지 않음 ----------

def _rows(conn, *keys):
    return {k: store.get_setting(conn, k, None) for k in keys}


def test_viewing_does_not_run_the_approval_import(get):
    """init_approvals 전(업그레이드 직후) DB: 보기만 해서는 초기화 표지·승인 해시를 쓰지 않음.
    표시는 그 이전이 할 판정(기존 값은 승인)과 같음."""
    _set("summarizer", "claude -p")
    _set("capability_routing", "enforce")
    keys = (store.APPROVAL_INIT, "summarizer_approved", "capability_routing_approved")
    with store.connect() as conn:
        before = _rows(conn, *keys)
    assert before == dict.fromkeys(keys)
    assert "claude -p (승인됨)" in get("summarizer")
    assert "(승인 안 됨 → 실제 warn)" in get("capability_routing")
    get(None)
    with store.connect() as conn:
        assert _rows(conn, *keys) == before


# ---------- #176 리뷰 3: 다른 키에 달린 설정은 실제로 쓰이는지까지 ----------

def test_ai_explain_needs_its_command(get):
    _set(store.APPROVAL_INIT, "1")  # 승인 이전을 마친 DB (이전 전에는 기존 명령 값을 승인된 것으로 봄)
    _set("run_ai_explain", "on", approve=True)
    assert "(승인됨 → 실제 off: run_explain_command 없음)" in get("run_ai_explain")
    _set("run_explain_command", "claude -p")  # 승인 안 됨
    assert "(승인됨 → 실제 off: run_explain_command 승인 안 됨)" in get("run_ai_explain")
    _set("run_explain_command", "claude -p", approve=True)  # 도구를 끄지 않은 claude 명령
    assert "(승인됨 → 실제 off: run_explain_command 도구가 켜져 있음" in get("run_ai_explain")
    _set("run_explain_command", 'claude -p --tools ""', approve=True)
    assert get("run_ai_explain").split()[:3] == ["run_ai_explain", "on", "(승인됨)"]


def _run_ready(tmp_path):
    work = tmp_path / "w"
    work.mkdir(exist_ok=True)
    _set("run_enabled", "on", approve=True)
    for key, value in (("run_chat", "telegram:1"), ("run_dirs", str(work)), ("run_allowed_users", "1")):
        _set(key, value, approve=True)
    return work


def test_run_enabled_needs_its_approved_settings(get, tmp_path):
    _set("run_enabled", "on", approve=True)
    assert "(승인됨 → 실제 off: run_chat 설정 없음)" in get("run_enabled")
    _run_ready(tmp_path)
    assert get("run_enabled").split()[:3] == ["run_enabled", "on", "(승인됨)"]
    _set("run_dirs", "/other")  # 바뀐 값은 승인 안 됨
    assert "(승인됨 → 실제 off: run_dirs 가 터미널에서 승인한 값과 다름" in get("run_enabled")


# #176 2차 리뷰 ①: 실행 진입점(userrun.load)이 쓰지 못한다고 하는 정적 조건은 표시도 실제 off
@pytest.mark.parametrize("case", ["folder gone", "dispatcher chat", "bad chat"])
def test_run_display_follows_the_run_loader(get, tmp_path, case):
    from stoner import userrun
    work = _run_ready(tmp_path)
    if case == "folder gone":
        work.rmdir()
    elif case == "dispatcher chat":
        _set("telegram_chat", "1")
    else:
        _set("run_chat", "telegram1", approve=True)
    with store.connect() as conn:
        _, why = userrun.load(conn)
    assert why
    assert f"(승인됨 → 실제 off: {why})" in get("run_enabled")


def test_run_display_does_no_channel_or_network_check(get, tmp_path, monkeypatch):
    """표시는 채널 없는 판정만: TLS·환경변수 같은 listen 프로세스 조건은 보지 않음 (네트워크 호출 없음)."""
    from stoner.channels.telegram import bot
    monkeypatch.setattr(bot, "system_ca", lambda: (_ for _ in ()).throw(AssertionError("no channel check")))
    _run_ready(tmp_path)
    assert get("run_enabled").split()[:3] == ["run_enabled", "on", "(승인됨)"]


@pytest.mark.parametrize("key, values", [
    ("guard_evaluator", ["legacy", "table", "x"]), ("guard_exceptions", ["off", "on"]),
    ("capability_routing", ["off", "warn", "enforce", "x"]), ("capability_routing_explicit", ["warn", "enforce"]),
    ("scope_matching", ["compare", "on", "off", "x"]), ("assignment_failover", ["off", "on", "ON"]),
    ("engine_contract_herdr_prompt", ["off", "on"]),
])
def test_view_matches_the_modules_own_decision(key, values):
    """표시용 판정(쓰기 없음)이 각 모듈의 실제 판정과 같음 (초기화를 마친 DB에서 비교)."""
    from stoner import guard, guard_exception, engine_capabilities, engine_contract, lease_failover, scope
    real = {"guard_evaluator": guard.evaluator,
            "guard_exceptions": lambda c: "on" if guard_exception.enabled(c) else "off",
            "capability_routing": engine_capabilities.mode, "capability_routing_explicit": engine_capabilities.explicit_mode,
            "scope_matching": scope.mode, "assignment_failover": lambda c: "on" if lease_failover.enabled(c) else "off",
            "engine_contract_herdr_prompt": lambda c: "on" if "herdr-prompt" in engine_contract.enabled_targets(c) else "off"}
    with store.connect() as conn:
        store.init_approvals(conn)
    for evaluator in ("legacy", "table"):
        _set("guard_evaluator", evaluator, approve=True)
        for value in values:
            for approve in (False, True):
                with store.connect() as conn:
                    conn.execute("DELETE FROM setting WHERE key LIKE ?", (f"{key}_approv%",))
                _set(key, value, approve=approve)
                with store.connect() as conn:
                    assert cli._effective(conn, key) == real[key](conn), (evaluator, value, approve)


def test_english(monkeypatch, capsys):
    monkeypatch.setenv("STONER_LANG", "en")
    _set("capability_routing", "enforce")
    cli.cmd_config(argparse.Namespace(action="get", key="capability_routing", value=None))
    assert "(not approved → actually warn)" in capsys.readouterr().out
