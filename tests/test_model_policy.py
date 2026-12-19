import pytest

from stoner import model_policy, store

NOW = 1_800_000_000.0
H = 3600


def _week(used, reset_h):
    return {"name": "week", "used": used, "minutes": 10080, "resets_at": NOW + reset_h * H}


@pytest.mark.parametrize("window, tier, why", [
    (_week(65, 80), "down", "down:1"),      # 잔여 35% ≤ 40, 초기화 80h ≥ 72
    (_week(85, 30), "down", "down:2"),      # 잔여 15% ≤ 20, 초기화 30h ≥ 24
    (_week(60, 84), "down", "down:1"),      # 절반 지점 60% — 규칙 1이 먼저
    (_week(45, 100), "down", "pace"),       # 경과 40% 에 45% → 예상 112%
    (_week(95, 30), "light", "light"),      # 잔여 5% < 10
    (_week(55, 30), "up", "up:1"),          # 잔여 45% ≥ 40, 초기화 30h ≤ 36
    (_week(38, 45), "up", "up:2"),          # 잔여 62% ≥ 60, 초기화 45h ≤ 48
    (_week(50, 45), "base", None),          # 잔여 50%, 45h — 어느 규칙도 아님
    (_week(None, 0), "base", "unknown"),    # 창 초기화돼 사용률 모름
    (None, "base", "unknown"),
])
def test_choose_follows_rules(window, tier, why):
    got = model_policy.choose(window, NOW, model_policy.DEFAULTS)

    assert (got.tier, got.why) == (tier, why)


def test_light_request_wins_over_usage():
    assert model_policy.choose(_week(10, 30), NOW, model_policy.DEFAULTS, light=True).tier == "light"


@pytest.mark.parametrize("key, value", [
    (model_policy.DOWN_RULES, '[{"left_le": 40}]'),
    (model_policy.DOWN_RULES, '[{"left_ge": 40, "reset_le_h": 36}]'),
    (model_policy.UP_RULES, '[{"left_ge": 140, "reset_le_h": 36}]'),
    (model_policy.UP_RULES, '{"left_ge": 40, "reset_le_h": 36}'),
    (model_policy.LIGHT_LEFT, "abc"),
])
def test_bad_rule_values_are_refused(key, value):
    with pytest.raises(ValueError):
        model_policy.validate(key, value)


def test_suggestion_uses_saved_rules_and_is_off_by_default(conn_db):
    conn = conn_db
    snap = {"codex": {"observed_at": NOW, "windows": [_week(50, 45)]}, "claude": None}
    assert model_policy.suggest(conn, snap, NOW) == {}

    store.set_setting(conn, model_policy.MODE, "suggest")
    store.set_setting(conn, model_policy.UP_RULES, '[{"left_ge": 50, "reset_le_h": 48}]')
    got = model_policy.suggest(conn, snap, NOW)["codex"]

    assert (got.tier, got.model, got.effort) == ("up", "gpt-6.3-astra", "high")
    assert "gpt-6.3-astra high" in model_policy.describe(got)


@pytest.fixture
def conn_db():
    conn = store.connect()
    yield conn
    conn.close()
