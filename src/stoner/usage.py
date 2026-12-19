"""Claude·Codex 사용 한도(5시간·주간) 사용률 읽기 — top 배너와 `stoner usage` 용. 설계: .brief/usage-model-policy-design.md

- Codex: ~/.codex/sessions 의 rollout 기록에 남는 `rate_limits` 스냅샷 중 가장 늦은 것. 대화 본문은 파싱하지 않음
- Claude: 공식 기계 판독 경로가 statusline 입력의 `rate_limits` 뿐이라, `stoner usage statusline` 이 그 값만 캐시에 저장
"""
import json
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path

from stoner import i18n, store

t = i18n.translator({
    "주": "wk",
    "{n}일": "{n}d",
    "{n}시간": "{n}h",
    "{n}분": "{n}m",
    "초기화됨": "reset",
    "{engine} {name}: 사용 {used} · 초기화 {at} ({left} 뒤) · 이 속도면 초기화 때 {proj}":
        "{engine} {name}: used {used} · resets {at} (in {left}) · at this pace {proj} by reset",
    "{engine} {name}: 창이 초기화됨 (새 사용률은 다음 요청 뒤에 보임)":
        "{engine} {name}: window has reset (new usage shows after the next request)",
    "{engine}: 기록 없음": "{engine}: no data",
    "  이미 statusLine 을 쓰면: \"stoner usage statusline -- <기존 명령>\"":
        "  If you already have a statusLine: \"stoner usage statusline -- <existing command>\"",
    "  마지막 관측 {ago} 전": "  last seen {ago} ago",
    "Claude 사용률은 statusline 입력으로만 받을 수 있음. ~/.claude/settings.json 에 다음을 넣으면 기록됨:":
        "Claude usage is only available through statusline input. Add this to ~/.claude/settings.json to record it:",
})

FILES = 8                  # 최근에 쓴 rollout 파일 몇 개만 봄
MAX_AGE = 8 * 86400        # 그보다 오래 안 쓴 파일은 안 봄 (주간 창보다 조금 길게)
TAIL = 512 * 1024          # 파일 끝에서 읽을 바이트
STALE = 6 * 3600           # 관측이 이보다 오래면 흐리게
NAMES = {300: "5h", 10080: "week"}
CLAUDE_WINDOWS = (("five_hour", 300), ("seven_day", 10080))


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def cache_path() -> Path:
    return store.data_dir() / "usage" / "claude.json"


def _ts(iso) -> float | None:
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _window(name: str, used, minutes: int, resets_at, now: float) -> dict | None:
    if not isinstance(used, (int, float)) or not isinstance(resets_at, (int, float)):
        return None
    return {"name": name, "used": float(used) if resets_at > now else None, "minutes": minutes, "resets_at": resets_at}


def _tail_lines(path: Path) -> list[str]:
    with path.open("rb") as f:
        f.seek(0, os.SEEK_END)
        f.seek(max(0, f.tell() - TAIL))
        return f.read().decode("utf-8", "replace").splitlines()


def _latest_in(path: Path) -> tuple[float, dict] | None:
    try:
        lines = _tail_lines(path)
    except OSError:  # 권한 없음·그새 옮겨짐
        return None
    for line in reversed(lines):
        if '"rate_limits"' not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        payload = row.get("payload") if isinstance(row, dict) else None
        limits = payload.get("rate_limits") if isinstance(payload, dict) else None
        if isinstance(limits, dict) and (ts := _ts(row.get("timestamp"))) is not None:
            return ts, limits
    return None


def codex(home: Path, now: float) -> dict | None:
    root = home / "sessions"
    files = []
    try:
        paths = list(root.glob("*/*/*/rollout-*.jsonl"))
    except OSError:
        return None
    for p in paths:
        try:
            files.append((p.stat().st_mtime, p))
        except OSError:
            continue
    files = sorted((f for f in files if now - f[0] <= MAX_AGE), reverse=True)[:FILES]
    found = [hit for _, p in files if (hit := _latest_in(p))]
    if not found:
        return None
    ts, limits = max(found, key=lambda hit: hit[0])
    windows = []
    for key in ("primary", "secondary"):
        w = limits.get(key)
        if isinstance(w, dict) and isinstance(minutes := w.get("window_minutes"), int):
            if win := _window(NAMES.get(minutes, f"{minutes}m"), w.get("used_percent"), minutes, w.get("resets_at"), now):
                windows.append(win)
    return {"observed_at": ts, "plan": limits.get("plan_type"), "reached": limits.get("rate_limit_reached_type"),
            "windows": windows}


def claude(cache: Path, now: float) -> dict | None:
    try:
        saved = json.loads(cache.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(saved, dict):
        return None
    limits = saved.get("rate_limits") if isinstance(saved.get("rate_limits"), dict) else {}
    windows = [win for key, minutes in CLAUDE_WINDOWS if isinstance(w := limits.get(key), dict)
               and (win := _window(NAMES[minutes], w.get("used_percentage"), minutes, w.get("resets_at"), now))]
    return {"observed_at": saved.get("saved_at"), "model": saved.get("model"), "windows": windows}


def projected(window: dict, now: float) -> float | None:
    """지금 속도를 유지하면 초기화 시점에 몇 % 가 되는지. 창 시작 직후는 판단 안 함
    (주간 5% 미만, 5시간 창은 첫 몇 요청에 크게 흔들려 15% 미만 경과)."""
    if window["used"] is None:
        return None
    elapsed = 1 - (window["resets_at"] - now) / (window["minutes"] * 60)
    return round(window["used"] / elapsed, 1) if elapsed >= (0.15 if window["minutes"] <= 300 else 0.05) else None


def read_all(now: float) -> dict:
    return {"codex": codex(codex_home(), now), "claude": claude(cache_path(), now)}


_CACHE: dict = {}


def cached(now: float, ttl: float = 60) -> dict:
    """top 은 몇 초마다 다시 그리므로 파일 읽기는 ttl 마다 한 번."""
    if not _CACHE or now - _CACHE["at"] >= ttl:
        try:
            snap = read_all(now)
        except Exception:  # 사용량 표시 때문에 top 이 죽지 않게
            snap = {"codex": None, "claude": None}
        _CACHE.update(at=now, snap=snap)
    return _CACHE["snap"]


def _left(sec: float) -> str:
    if sec >= 86400:
        return t("{n}일", n=int(sec // 86400))
    if sec >= 3600:
        return t("{n}시간", n=int(sec // 3600))
    return t("{n}분", n=max(1, int(sec // 60)))


def _label(name: str) -> str:
    return t("주") if name == "week" else name


def _pct(value: float) -> str:
    return f"{value:.0f}%"


def chips(snap: dict, now: float) -> list[tuple[str, str]]:
    """top 배너 칩: ('Codex 주 20% ↻3일', 역할). 이 속도면 초기화 전 소진이거나 90% 넘으면 warn."""
    out = []
    for engine, data in (("Codex", snap.get("codex")), ("Claude", snap.get("claude"))):
        if not data or not data["windows"]:
            continue
        parts, warn = [], False
        for w in data["windows"]:
            if w["used"] is None:
                parts.append(f"{_label(w['name'])} {t('초기화됨')}")
                continue
            parts.append(f"{_label(w['name'])} {_pct(w['used'])}")
            warn |= w["used"] >= 90 or (projected(w, now) or 0) > 100
        soonest = min(data["windows"], key=lambda w: w["resets_at"])
        if soonest["used"] is not None:
            parts.append(f"↻{_left(soonest['resets_at'] - now)}")
        stale = now - (data.get("observed_at") or 0) > STALE
        out.append((f"{engine} " + " · ".join(parts), "warn" if warn else "muted" if stale else "ok"))
    return out


def report(snap: dict, now: float) -> str:
    lines = []
    for engine, data in (("Codex", snap.get("codex")), ("Claude", snap.get("claude"))):
        if not data or not data["windows"]:
            lines.append(t("{engine}: 기록 없음", engine=engine))
        for w in (data or {}).get("windows", []):
            name = _label(w["name"])
            if w["used"] is None:
                lines.append(t("{engine} {name}: 창이 초기화됨 (새 사용률은 다음 요청 뒤에 보임)", engine=engine, name=name))
                continue
            proj = projected(w, now)
            lines.append(t("{engine} {name}: 사용 {used} · 초기화 {at} ({left} 뒤) · 이 속도면 초기화 때 {proj}",
                           engine=engine, name=name, used=_pct(w["used"]),
                           at=time.strftime("%m-%d %H:%M", time.localtime(w["resets_at"])),
                           left=_left(w["resets_at"] - now), proj=_pct(proj) if proj is not None else "-"))
        if data and data.get("observed_at"):
            lines.append(t("  마지막 관측 {ago} 전", ago=_left(max(60, now - data["observed_at"]))))
    if not snap.get("claude"):
        lines += ["", t("Claude 사용률은 statusline 입력으로만 받을 수 있음. ~/.claude/settings.json 에 다음을 넣으면 기록됨:"),
                  '  "statusLine": {"type": "command", "command": "stoner usage statusline"}',
                  t("  이미 statusLine 을 쓰면: \"stoner usage statusline -- <기존 명령>\"")]
    return "\n".join(lines)


def statusline(stdin, stdout, cache: Path, now: float, then: list[str] | None = None) -> None:
    """Claude Code statusLine 명령. rate_limits·모델 이름만 캐시에 남기고 한 줄 출력. 어떤 입력에도 예외를 내지 않음.
    then: 이미 쓰던 statusLine 명령 — 같은 입력으로 돌려 그 출력을 대신 보여 줌 (`stoner usage statusline -- <명령>`)."""
    raw = stdin.read()
    try:
        payload = json.loads(raw or "{}")
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    limits = payload.get("rate_limits")
    model = payload.get("model") if isinstance(payload.get("model"), dict) else {}
    if isinstance(limits, dict) and any(isinstance(limits.get(k), dict) for k, _ in CLAUDE_WINDOWS):
        keep = {k: {f: limits[k].get(f) for f in ("used_percentage", "resets_at")}
                for k, _ in CLAUDE_WINDOWS if isinstance(limits.get(k), dict)}
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps({"saved_at": now, "model": model.get("id"), "rate_limits": keep}))
            tmp.replace(cache)
        except OSError:
            pass
    if then:
        try:
            done = subprocess.run(then, input=raw, capture_output=True, text=True, timeout=5)
            if done.returncode == 0:
                stdout.write(done.stdout)
                return
        except (OSError, subprocess.SubprocessError):
            pass
    data = claude(cache, now)
    parts = [model.get("display_name") or ""]
    parts += [f"{_label(w['name'])} {_pct(w['used'])}" for w in (data or {}).get("windows", []) if w["used"] is not None]
    stdout.write(" · ".join(p for p in parts if p) + "\n")
