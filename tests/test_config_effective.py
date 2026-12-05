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


def test_english(monkeypatch, capsys):
    monkeypatch.setenv("STONER_LANG", "en")
    _set("capability_routing", "enforce")
    cli.cmd_config(argparse.Namespace(action="get", key="capability_routing", value=None))
    assert "(not approved → actually warn)" in capsys.readouterr().out
