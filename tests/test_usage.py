import io
import json
import os

from stoner import usage

NOW = 1_800_000_000.0
WEEK = 10080


def _iso(ts: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def _rollout(path, rows, mtime):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    os.utime(path, (mtime, mtime))


def _snap(ts, used, resets_at, secondary=None):
    return {"timestamp": _iso(ts), "type": "event_msg", "payload": {
        "type": "token_count", "info": {"total_token_usage": {"input_tokens": 1}},
        "rate_limits": {"primary": {"used_percent": used, "window_minutes": WEEK, "resets_at": resets_at},
                        "secondary": secondary, "plan_type": "pro", "rate_limit_reached_type": None}}}


def test_codex_takes_latest_snapshot_across_sessions(tmp_path):
    day = tmp_path / "sessions" / "2026" / "12" / "19"
    reset = NOW + 3 * 86400
    # 오래된 날짜 폴더지만 최근까지 쓴 긴 세션이 가장 새 스냅샷을 가짐
    _rollout(tmp_path / "sessions" / "2026" / "12" / "16" / "rollout-a.jsonl",
             [_snap(NOW - 60, 20.0, reset), {"type": "response_item", "payload": {"text": "rate_limits 본문"}}], NOW - 60)
    _rollout(day / "rollout-b.jsonl", [_snap(NOW - 3600, 18.0, reset)], NOW - 3600)

    got = usage.codex(tmp_path, NOW)

    assert got["observed_at"] == NOW - 60
    assert got["plan"] == "pro"
    assert got["windows"] == [{"name": "week", "used": 20.0, "minutes": WEEK, "resets_at": reset}]


def test_codex_window_past_reset_has_unknown_use(tmp_path):
    _rollout(tmp_path / "sessions" / "2026" / "12" / "10" / "rollout-a.jsonl",
             [_snap(NOW - 3 * 86400, 90.0, NOW - 3600)], NOW - 3 * 86400)

    (window,) = usage.codex(tmp_path, NOW)["windows"]

    assert window["used"] is None


def test_projected_use_follows_elapsed_share_of_window():
    half = {"name": "week", "used": 60.0, "minutes": WEEK, "resets_at": NOW + WEEK * 30}  # 창 절반 지남

    assert usage.projected(half, NOW) == 120.0
    assert usage.projected({**half, "used": None}, NOW) is None


def test_statusline_keeps_only_rate_limits_and_prints_line(tmp_path):
    payload = {"session_id": "s1", "model": {"id": "claude-opus-5-5", "display_name": "Opus"},
               "transcript_path": "/secret/path.jsonl", "cwd": "/x",
               "rate_limits": {"five_hour": {"used_percentage": 23.5, "resets_at": NOW + 3600},
                               "seven_day": {"used_percentage": 41.2, "resets_at": NOW + 2 * 86400}}}
    cache = tmp_path / "claude.json"
    out = io.StringIO()

    usage.statusline(io.StringIO(json.dumps(payload)), out, cache, NOW)

    saved = json.loads(cache.read_text())
    assert "transcript_path" not in json.dumps(saved) and "cwd" not in saved
    got = usage.claude(cache, NOW)
    assert [(w["name"], w["used"]) for w in got["windows"]] == [("5h", 23.5), ("week", 41.2)]
    assert "5h 24%" in out.getvalue() and "주 41%" in out.getvalue()


def test_statusline_without_rate_limits_keeps_previous_cache(tmp_path):
    cache = tmp_path / "claude.json"
    usage.statusline(io.StringIO(json.dumps({"rate_limits": {"seven_day": {"used_percentage": 5, "resets_at": NOW + 99}}})),
                     io.StringIO(), cache, NOW)

    usage.statusline(io.StringIO(json.dumps({"session_id": "s2"})), io.StringIO(), cache, NOW + 10)
    usage.statusline(io.StringIO("not json"), io.StringIO(), cache, NOW + 20)

    assert usage.claude(cache, NOW + 30)["windows"][0]["used"] == 5


def test_chips_warn_when_pace_runs_out_before_reset():
    snap = {"codex": {"observed_at": NOW, "windows": [
                {"name": "week", "used": 60.0, "minutes": WEEK, "resets_at": NOW + WEEK * 30}]},
            "claude": None}

    (chip,) = usage.chips(snap, NOW)

    assert chip[0].startswith("Codex 주 60%") and chip[1] == "warn"


def test_codex_skips_unreadable_or_moved_files(tmp_path):
    day = tmp_path / "sessions" / "2026" / "12" / "19"
    _rollout(day / "rollout-ok.jsonl", [_snap(NOW - 600, 30.0, NOW + 86400)], NOW - 600)
    _rollout(day / "rollout-locked.jsonl", [_snap(NOW - 60, 99.0, NOW + 86400)], NOW - 60)
    (day / "rollout-locked.jsonl").chmod(0)
    (day / "rollout-moved.jsonl").symlink_to(day / "gone.jsonl")
    try:
        assert usage.codex(tmp_path, NOW)["windows"][0]["used"] == 30.0
    finally:
        (day / "rollout-locked.jsonl").chmod(0o600)


def test_codex_ignores_non_object_lines_mentioning_rate_limits(tmp_path):
    good = json.dumps(_snap(NOW - 600, 30.0, NOW + 86400))
    path = tmp_path / "sessions" / "2026" / "12" / "19" / "rollout-a.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("\n".join([good, '["rate_limits"]', '"rate_limits"', '{"payload": "rate_limits"}',
                               '{"timestamp": 1, "payload": {"rate_limits": 3}}']) + "\n")
    os.utime(path, (NOW - 600, NOW - 600))

    assert usage.codex(tmp_path, NOW)["windows"][0]["used"] == 30.0


def test_claude_cache_that_is_not_an_object_reads_as_missing(tmp_path):
    cache = tmp_path / "claude.json"
    for text in ("[1]", '{"rate_limits": [1]}', '{"rate_limits": {"seven_day": 5}}'):
        cache.write_text(text)
        assert not (usage.claude(cache, NOW) or {}).get("windows")


def test_cached_keeps_top_alive_when_reading_fails(monkeypatch):
    def boom(now):
        raise RuntimeError("bad")
    monkeypatch.setattr(usage, "read_all", boom)

    assert usage.cached(NOW) == {"codex": None, "claude": None}


def test_five_hour_pace_waits_longer_than_weekly():
    early = {"name": "5h", "used": 5.0, "minutes": 300, "resets_at": NOW + 300 * 60 * 0.9}  # 10% 경과

    assert usage.projected(early, NOW) is None


def test_statusline_runs_previous_command_with_same_input(tmp_path):
    out = io.StringIO()
    usage.statusline(io.StringIO('{"model": {"display_name": "Opus"}}'), out, tmp_path / "c.json", NOW,
                     then=["sh", "-c", "cat >/dev/null; echo mine"])

    assert out.getvalue() == "mine\n"
