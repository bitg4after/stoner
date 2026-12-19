"""잔여 사용량으로 워커 모델 단계를 고름 (2단계: 계산·추천 표시만). 설계: .brief/usage-model-policy-design.md §2

규칙은 (잔여 % 비교, 초기화까지 시간 비교) 쌍의 OR 목록 — 사용자 확정 #717d3dc0·#d353d8e9.
순서: light 요청 → 잔여 아주 적음(light) → 하향 규칙 → 예상 소진(하향) → 상향 규칙 → 기본.
설정은 전부 터미널 전용 config 키(top_config._TERMINAL_ONLY): 모델 선택은 비용이 걸려 웹·세션에서 못 바꿈.
"""
import json
import sqlite3
from dataclasses import dataclass

from stoner import i18n, store, usage

t = i18n.translator({
    "추천 {engine} 모델: {model} {effort} ({why})": "Suggested {engine} model: {model} {effort} ({why})",
    "사용량 정보 없음": "no usage data",
    "단순 작업": "light task",
    "잔여 {left}% < {pct}%": "{left}% left < {pct}%",
    "하향 규칙 {n}: 잔여 {left}%, 초기화 {hours}시간 뒤": "down rule {n}: {left}% left, resets in {hours}h",
    "상향 규칙 {n}: 잔여 {left}%, 초기화 {hours}시간 뒤": "up rule {n}: {left}% left, resets in {hours}h",
    "이 속도면 초기화 때 {proj}%": "{proj}% by reset at this pace",
    "기본: 잔여 {left}%, 초기화 {hours}시간 뒤": "base: {left}% left, resets in {hours}h",
    "추천 {model} {effort}": "suggest {model} {effort}",
    "잔여 사용량 기반 워커 모델 정책: off | suggest (추천만 표시)":
        "Worker model policy from remaining usage: off | suggest (show the suggestion only)",
    '하향 규칙 JSON 목록, 하나라도 맞으면 하향: [{"left_le": 잔여%, "reset_ge_h": 초기화까지 시간}]':
        'Step-down rules, JSON list, any match steps down: [{"left_le": % left, "reset_ge_h": hours to reset}]',
    '상향 규칙 JSON 목록, 하나라도 맞으면 상향: [{"left_ge": 잔여%, "reset_le_h": 초기화까지 시간}]':
        'Step-up rules, JSON list, any match steps up: [{"left_ge": % left, "reset_le_h": hours to reset}]',
    "이 속도면 초기화 전 소진일 때 하향: on | off": "Step down when the current pace runs out before reset: on | off",
    "잔여가 이 % 미만이면 가장 싼 모델 (light)": "Use the cheapest model (light) below this % left",
})

MODE = "worker_model_policy"          # off | suggest  (auto 는 3단계에서)
MODES = ("off", "suggest")
DOWN_RULES = "usage_down_rules"
UP_RULES = "usage_up_rules"
DOWN_ON_PACE = "usage_down_on_pace"
LIGHT_LEFT = "usage_light_left_pct"
KEYS = (MODE, DOWN_RULES, UP_RULES, DOWN_ON_PACE, LIGHT_LEFT)

DEFAULTS = {
    DOWN_RULES: [{"left_le": 40, "reset_ge_h": 72}, {"left_le": 20, "reset_ge_h": 24}],
    UP_RULES: [{"left_ge": 40, "reset_le_h": 36}, {"left_ge": 60, "reset_le_h": 48}],
    DOWN_ON_PACE: True,
    LIGHT_LEFT: 10.0,
}
RULE_FIELDS = {DOWN_RULES: ("left_le", "reset_ge_h"), UP_RULES: ("left_ge", "reset_le_h")}
TIERS = {
    "codex": {"up": ("gpt-6.3-astra", "high"), "base": ("gpt-6.3-astra", "medium"),
              "down": ("gpt-6.3-astra", "low"), "light": ("gpt-6.2-sol", "medium")},
    "claude": {"up": ("opus", "high"), "base": ("opus", "medium"),
               "down": ("sonnet", "medium"), "light": ("sonnet", "low")},
}
# config 키: (기본값, 설명). cli.CONFIG_KEYS 에 합쳐지고, top_config._TERMINAL_ONLY 라 터미널에서만 바꿈
SETTINGS = {
    MODE: ("off", "잔여 사용량 기반 워커 모델 정책: off | suggest (추천만 표시)"),
    DOWN_RULES: (json.dumps(DEFAULTS[DOWN_RULES]),
                 '하향 규칙 JSON 목록, 하나라도 맞으면 하향: [{"left_le": 잔여%, "reset_ge_h": 초기화까지 시간}]'),
    UP_RULES: (json.dumps(DEFAULTS[UP_RULES]),
               '상향 규칙 JSON 목록, 하나라도 맞으면 상향: [{"left_ge": 잔여%, "reset_le_h": 초기화까지 시간}]'),
    DOWN_ON_PACE: ("on", "이 속도면 초기화 전 소진일 때 하향: on | off"),
    LIGHT_LEFT: ("10", "잔여가 이 % 미만이면 가장 싼 모델 (light)"),
}


@dataclass(frozen=True)
class Choice:
    tier: str
    why: str | None          # 판정 근거 코드: light | down:N | pace | up:N | unknown | None(기본)
    detail: str = ""
    engine: str = "codex"
    model: str = ""
    effort: str = ""


def _parse(key: str, value: str):
    if key == MODE:
        if value not in MODES:
            raise ValueError(f"{key}: {' | '.join(MODES)}")
        return value
    if key == DOWN_ON_PACE:
        if value not in ("on", "off"):
            raise ValueError(f"{key}: on | off")
        return value == "on"
    if key == LIGHT_LEFT:
        try:
            pct = float(value)
        except ValueError:
            raise ValueError(f"{key}: 0-100") from None
        if not 0 <= pct <= 100:
            raise ValueError(f"{key}: 0-100")
        return pct
    try:
        rules = json.loads(value)
    except ValueError:
        raise ValueError(f"{key}: JSON") from None
    left, hours = RULE_FIELDS[key]
    if not isinstance(rules, list) or not all(isinstance(r, dict) and set(r) == {left, hours} for r in rules):
        raise ValueError(f'{key}: [{{"{left}": 0-100, "{hours}": 0-720}}, ...]')
    for r in rules:
        if not all(isinstance(r[k], (int, float)) and not isinstance(r[k], bool) for k in (left, hours)) \
                or not 0 <= r[left] <= 100 or not 0 <= r[hours] <= 720:
            raise ValueError(f'{key}: [{{"{left}": 0-100, "{hours}": 0-720}}, ...]')
    return rules


def validate(key: str, value: str) -> None:
    """`stoner config set` 이 저장 전에 부름. 형식이 틀리면 ValueError."""
    _parse(key, value)


def load(conn: sqlite3.Connection) -> dict:
    """저장된 값. 형식이 틀린 값(손으로 DB 를 고친 경우 등)은 기본값."""
    rules = dict(DEFAULTS)
    for key, value in conn.execute(f"SELECT key, value FROM setting WHERE key IN ({','.join('?' * len(KEYS))})", KEYS):
        try:
            rules[key] = _parse(key, value)
        except ValueError:
            continue
    rules.setdefault(MODE, "off")
    return rules


def choose(window: dict | None, now: float, rules: dict, light: bool = False) -> Choice:
    if light:
        return Choice("light", "light", t("단순 작업"))
    if not window or window["used"] is None:
        return Choice("base", "unknown", t("사용량 정보 없음"))
    left = round(100 - window["used"], 1)
    hours = (window["resets_at"] - now) / 3600
    shown = {"left": f"{left:g}", "hours": f"{hours:.0f}"}
    if left < rules[LIGHT_LEFT]:
        return Choice("light", "light", t("잔여 {left}% < {pct}%", left=shown["left"], pct=f"{rules[LIGHT_LEFT]:g}"))
    for n, r in enumerate(rules[DOWN_RULES], 1):
        if left <= r["left_le"] and hours >= r["reset_ge_h"]:
            return Choice("down", f"down:{n}", t("하향 규칙 {n}: 잔여 {left}%, 초기화 {hours}시간 뒤", n=n, **shown))
    if rules[DOWN_ON_PACE] and (proj := usage.projected(window, now)) is not None and proj > 100:
        return Choice("down", "pace", t("이 속도면 초기화 때 {proj}%", proj=f"{proj:.0f}"))
    for n, r in enumerate(rules[UP_RULES], 1):
        if left >= r["left_ge"] and hours <= r["reset_le_h"]:
            return Choice("up", f"up:{n}", t("상향 규칙 {n}: 잔여 {left}%, 초기화 {hours}시간 뒤", n=n, **shown))
    return Choice("base", None, t("기본: 잔여 {left}%, 초기화 {hours}시간 뒤", **shown))


def _governing(data: dict | None) -> dict | None:
    """판정에 쓰는 창: 주간 창, 없으면 가장 긴 창."""
    windows = (data or {}).get("windows") or []
    return next((w for w in windows if w["name"] == "week"), max(windows, key=lambda w: w["minutes"], default=None))


def suggest(conn: sqlite3.Connection, snap: dict, now: float, light: bool = False) -> dict[str, Choice]:
    """엔진별 추천. 정책이 off 면 빈 dict. 관측이 오래됐으면(usage.STALE) 사용량 정보 없음으로 봄."""
    rules = load(conn)
    if rules[MODE] == "off":
        return {}
    out = {}
    for engine, tiers in TIERS.items():
        data = snap.get(engine)
        if not data or now - (data.get("observed_at") or 0) > usage.STALE:
            data = None
        c = choose(_governing(data), now, rules, light)
        model, effort = tiers[c.tier]
        out[engine] = Choice(c.tier, c.why, c.detail, engine, model, effort)
    return out


def describe(c: Choice) -> str:
    return t("추천 {engine} 모델: {model} {effort} ({why})",
             engine={"codex": "Codex", "claude": "Claude"}[c.engine], model=c.model, effort=c.effort, why=c.detail)


def chip(conn: sqlite3.Connection, snap: dict, now: float) -> tuple[str, str] | None:
    """top 배너 칩: Codex 추천 단계. 기본 단계면 안 보임."""
    c = suggest(conn, snap, now).get("codex")
    if not c or c.tier == "base":
        return None
    return t("추천 {model} {effort}", model=c.model, effort=c.effort), "warn" if c.tier in ("down", "light") else "ok"


def report_lines(snap: dict, now: float) -> list[str]:
    try:
        conn = store.connect()
    except Exception:
        return []
    try:
        return [describe(c) for c in suggest(conn, snap, now).values()]
    finally:
        conn.close()
