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


@pytest.mark.parametrize("window, tier, why", [
    (_week(60, 72), "down", "down:1"),       # 정확히 잔여 40%·72h
    (_week(80, 24), "down", "down:2"),       # 정확히 잔여 20%·24h
    (_week(60, 36), "up", "up:1"),           # 정확히 잔여 40%·36h
    (_week(40, 48), "up", "up:2"),           # 정확히 잔여 60%·48h
    (_week(60.04, 30), "base", None),        # 잔여 39.96% — 반올림하면 40 이지만 상향 아님
    (_week(79.96, 24), "base", None),        # 잔여 20.04% — 반올림하면 20 이지만 하향 아님
])
def test_boundaries_compare_unrounded_values(window, tier, why):
    got = model_policy.choose(window, NOW, model_policy.DEFAULTS)

    assert (got.tier, got.why) == (tier, why)


def _five(used):
    return {"name": "5h", "used": used, "minutes": 300, "resets_at": NOW + 2 * H}


@pytest.mark.parametrize("weekly, tier", [(_week(55, 30), "base"), (_week(50, 45), "down"), (_week(65, 80), "down")])
def test_nearly_spent_five_hour_window_blocks_step_up_and_steps_down(weekly, tier):
    got = model_policy.choose(weekly, NOW, model_policy.DEFAULTS, short=_five(95))

    assert got.tier == tier and (got.why == "5h" or tier == "down" and got.why == "down:1")


def _auto(conn, monkeypatch, codex_used, reset_h=80):
    from stoner import usage
    store.set_setting(conn, model_policy.MODE, "auto")
    snap = {"codex": {"observed_at": NOW, "windows": [_week(codex_used, reset_h)]}, "claude": None}
    monkeypatch.setattr(usage, "read_all", lambda now: snap)
    monkeypatch.setattr(model_policy.time, "time", lambda: NOW)


def test_auto_policy_picks_model_and_effort_for_new_codex_worker(conn_db, monkeypatch):
    from stoner import ingress
    _auto(conn_db, monkeypatch, 65)                        # 잔여 35%·80h → 하향

    profile, preset = ingress.worker_launch_profile(conn_db, "codex", None, False)

    assert (profile.model, profile.effort, preset) == ("gpt-6.3-astra", "low", True)
    assert 'model_reasoning_effort="low"' in profile.argv("s", "p", None, worker=True)
    assert "low" in profile.report("s", worker=True) and "35%" in profile.report("s", worker=True)


def test_auto_policy_light_and_explicit_model(conn_db, monkeypatch):
    from stoner import ingress
    _auto(conn_db, monkeypatch, 20)

    light, _ = ingress.worker_launch_profile(conn_db, "codex", None, True)
    explicit, _ = ingress.worker_launch_profile(conn_db, "codex", "gpt-6.2-sol", False)

    assert (light.model, light.effort) == ("gpt-6.2-sol", "medium")
    assert (explicit.model, explicit.effort) == ("gpt-6.2-sol", None)


def test_explicit_effort_overrides_policy_effort_only(conn_db, monkeypatch):
    from stoner import ingress
    _auto(conn_db, monkeypatch, 65)                        # 하향 단계: 모델은 정책대로, 강도만 명시한 값

    profile, _ = ingress.worker_launch_profile(conn_db, "codex", None, False, "xhigh")

    assert (profile.model, profile.effort) == ("gpt-6.3-astra", "xhigh")


def test_policy_never_picks_xhigh():
    assert {effort for tiers in model_policy.TIERS.values() for _, effort in tiers.values()} <= {"low", "medium", "high"}


def test_policy_off_leaves_launch_unchanged(conn_db, monkeypatch):
    from stoner import ingress, usage
    monkeypatch.setattr(usage, "read_all", lambda now: pytest.fail("off 인데 사용량을 읽음"))

    profile, _ = ingress.worker_launch_profile(conn_db, "codex", None, False)

    assert (profile.model, profile.effort) == (None, None)


def test_usage_report_does_not_create_db_when_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "none" / "stoner.db"))

    assert model_policy.report_lines({"codex": None, "claude": None}, NOW) == []
    assert not (tmp_path / "none").exists()
