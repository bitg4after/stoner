import http.client
import json
import os
import threading
import time
from pathlib import Path

import pytest

from stoner import classify, gc, gcjudge, snapshot, store, tabjudge, top_clean, top_web, worklog, worktree_tabs
from stoner.classify import ASK, AUTO, Verdict
from stoner.git_scan import Worktree
from stoner.snapshot import Row, Snapshot

ROOT = Path("/r")


def row(name, tier, reasons=("PR 머지됨",)):
    return Row(Worktree("repo", ROOT / name, f"fix/{name}", "abc"), [], None, None,
               Verdict(tier, list(reasons)))


def tab(tid, sid="s1"):
    return worktree_tabs.Tab("cmux", tid, f"t-{tid}", ROOT, None, sid)


@pytest.fixture
def judged(monkeypatch):
    """worktree 3개(확정·AI 지워도 됨·AI 남김) + 탭 3개(닫아도 됨·남김·보호) 판정을 흉내 냄."""
    rows = [row("done", AUTO), row("old", ASK, ["20일간 활동 없음"]), row("going", ASK, ["20일간 활동 없음"])]
    monkeypatch.setattr(worklog, "summarizer", lambda conn: "claude -p")
    monkeypatch.setattr(snapshot, "gather", lambda *a, **k: Snapshot(ROOT, rows, [], {}, True, True, [], 0.0))
    monkeypatch.setattr(gcjudge, "judge", lambda ask, cmd: {
        str(ROOT / "old"): {"decision": "delete", "reason": "다른 PR 로 반영"},
        str(ROOT / "going"): {"decision": "keep", "reason": "최근 커밋"}})
    monkeypatch.setattr(gc, "likely", lambda r, op: bool(op) and op["decision"] == "delete")
    info = {"agent": "claude", "start_cwd": "/r/x", "last_prompt_at": 1.0}
    tabs = [tab("S1"), tab("S2"), tab("S3")]
    monkeypatch.setattr(tabjudge, "collect", lambda conn, cmd: (
        tabs, [(tabs[2], "dispatcher")], {"cmux:S1": info, "cmux:S2": info}, {},
        {"cmux:S1": {"decision": "close", "reason": "handoff 완료"},
         "cmux:S2": {"decision": "keep", "reason": "열린 할 일"}}))
    return rows, tabs


def by_id(items):
    return {i["id"]: i for i in items}


def test_preview_marks_only_what_apply_would_take_as_selectable(judged):
    items = by_id(top_clean.preview("/r"))
    assert {k for k, v in items.items() if v["selectable"]} == {"wt:/r/done", "wt:/r/old", "tab:cmux:S1"}
    assert items["wt:/r/done"]["group"] == "auto" and items["wt:/r/going"]["group"] == "keep"
    assert items["tab:cmux:S3"]["group"] == "protected" and items["tab:cmux:S3"]["reason"] == "dispatcher"
    assert items["tab:cmux:S1"]["resume"] == "cd /r/x && claude --resume s1"


def test_preview_without_summarizer_fails_with_hint(judged, monkeypatch):
    monkeypatch.setattr(worklog, "summarizer", lambda conn: "")
    top_clean.save({"state": "running"})
    top_clean.main(["preview", "/r", "14"])
    state = top_clean.load()
    assert state["state"] == "failed" and "stoner config set summarizer" in state["error"]


def test_start_runs_once_select_drops_unselectable_and_apply_needs_selection(judged, monkeypatch):
    spawned = []
    monkeypatch.setattr(top_clean, "_spawn", lambda action, root, days: spawned.append(action) or os.getpid())
    assert top_clean.start("/r")["state"] == "running"
    top_clean.start("/r")  # 돌고 있으면 다시 안 띄움
    assert spawned == ["preview"]
    top_clean.main(["preview", "/r", "14"])  # 자식 프로세스 몫을 이 프로세스에서
    assert top_clean.status()["state"] == "done"
    assert top_clean.select(["wt:/r/going", "tab:cmux:S1", "nope"])["selected"] == ["tab:cmux:S1"]
    assert top_clean.apply([])["state"] == "done" and spawned == ["preview"]  # 고른 것 없으면 안 띄움
    assert top_clean.apply(["tab:cmux:S1"])["state"] == "applying" and spawned == ["preview", "apply"]


def test_apply_rechecks_with_fresh_snapshot_and_closes_tabs_safely(judged, monkeypatch):
    items = top_clean.preview("/r")
    rows, tabs = judged
    rows[1] = Row(rows[1].wt, [], None, None, Verdict(classify.ACTIVE, ["진행 중"]))  # 판정 뒤 다시 일을 시작함
    removed, closed = [], []
    monkeypatch.setattr(gc, "remove", lambda r: removed.append(r.wt.path) or (True, ""))
    monkeypatch.setattr(gc, "_record", lambda *a: None)
    monkeypatch.setattr(worktree_tabs, "find", lambda paths: [])
    monkeypatch.setattr(worktree_tabs, "find_all", lambda: [tabs[0]])
    monkeypatch.setattr(tabjudge, "close_checked", lambda conn, t, info: closed.append((t.id, info["last_prompt_at"]))
                        or (True, "닫음"))
    from stoner import sync as sync_mod
    monkeypatch.setattr(sync_mod, "sync", lambda *a: None)
    ids = ["wt:/r/done", "wt:/r/old", "wt:/r/going", "tab:cmux:S1", "tab:cmux:S3"]
    results = by_id(top_clean.apply_selected("/r", ids, items))
    assert removed == [ROOT / "done"] and closed == [("S1", 1.0)]
    assert results["wt:/r/old"]["message"] == "판정이 바뀌어 건너뜀"
    assert set(results) == {"wt:/r/done", "wt:/r/old", "tab:cmux:S1"}  # 고를 수 없는 항목은 아예 안 건드림
    monkeypatch.setattr(worktree_tabs, "find_all", lambda: [])
    assert top_clean.apply_selected("/r", ["tab:cmux:S1"], items)[0]["message"] == "이미 닫힘"


def test_tui_confirm_step_before_apply(judged, monkeypatch):
    monkeypatch.setattr(top_clean, "_spawn", lambda *a: os.getpid())
    top_clean.save({"state": "done", "items": top_clean.preview("/r"), "selected": []})

    class App:
        root, message = "/r", ""

        def reload(self):
            pass
    app = App()
    line = type("L", (), {"kind": "clean_item", "ref": "tab:cmux:S1"})()
    assert top_clean.tui_key(app, ord("x"), line)
    assert top_clean.status()["selected"] == ["tab:cmux:S1"]
    assert any("[x]" in getattr(x, "text", "") for x in top_clean.tui_lines(0))
    top_clean.tui_key(app, ord("a"), None)
    assert "y 확인" in app.message and top_clean.status()["state"] == "done"
    top_clean.tui_key(app, ord("n"), None)  # y 가 아니면 취소
    assert app.message == "취소" and top_clean.status()["state"] == "done"
    top_clean.tui_key(app, ord("a"), None)
    top_clean.tui_key(app, ord("y"), None)
    assert top_clean.status()["state"] == "applying"
    assert not top_clean.tui_key(app, ord("j"), None)  # 그 밖의 키는 top 이 처리


def test_web_routes_need_write_mode_token_and_confirm(judged, monkeypatch):
    monkeypatch.setattr(top_clean, "_spawn", lambda *a: os.getpid())
    top_clean.save({"state": "done", "items": top_clean.preview("/r"), "selected": []})
    for writable in (False, True):
        server = top_web.Server("/r", 5, writable=writable)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01))
        thread.start()

        def call(path, payload=None, token=True, operator=None):
            headers = {"X-Stoner-Token": server.token} if token else {}
            if operator:
                headers["X-Stoner-Operator"] = operator
            if payload is not None:
                headers |= {"Origin": server.origin, "Content-Type": "application/json"}
            conn = http.client.HTTPConnection(server.host, timeout=3)
            try:
                conn.request("POST" if payload is not None else "GET", path, headers=headers,
                             body=json.dumps(payload) if payload is not None else None)
                r = conn.getresponse()
                return r.status, r.read()
            finally:
                conn.close()
        try:
            assert call("/api/clean", token=False)[0] == 401
            status, raw = call("/api/clean")
            data = json.loads(raw)
            assert status == 200 and data["state"] == "done" and all("info" not in i for i in data["items"])
            if not writable:
                assert call("/api/clean/start", {})[0] == 405
                continue
            assert call("/api/clean/apply", {"ids": ["tab:cmux:S1"], "confirm": True})[0] == 403  # token 만으로는 안 됨
            assert top_clean.load()["state"] == "done"
            assert call("/api/clean/apply", {"ids": ["tab:cmux:S1"]}, operator=server.operator)[0] == 400  # confirm 없음
            status, raw = call("/api/clean/apply", {"ids": ["tab:cmux:S1"], "confirm": True}, operator=server.operator)
            assert status == 200 and json.loads(raw)["state"] == "applying"
            assert call("/clean.js")[0] == 200
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


def test_apply_saves_progress_per_item_for_the_web_chip(monkeypatch):
    seen = []

    def fake_apply(root, ids, items, idle_days=14, results=None):
        for item in ids:
            results.append({"id": item, "ok": item != "wt:/r/b", "message": "x"})
            seen.append(len(top_clean.load()["results"]))
        return results

    monkeypatch.setattr(top_clean, "apply_selected", fake_apply)
    top_clean.save({"state": "applying", "pid": 123, "applied_at": 5, "selected": ["wt:/r/a", "wt:/r/b"], "items": []})
    top_clean.main(["apply", "/r", "14"])
    state = top_clean.load()
    assert seen == [1, 2] and state["state"] == "done" and len(state["results"]) == 2
    assert top_clean.web_state()["applied_at"] == 5


def test_rejudge_keeps_previous_results_until_done(judged, monkeypatch):
    monkeypatch.setattr(top_clean, "_spawn", lambda *a: 123)
    monkeypatch.setattr(top_clean, "_alive", lambda pid: True)
    top_clean.save({"state": "done", "finished_at": 7, "items": top_clean.preview("/r"), "selected": []})
    top_clean.start("/r")
    web = top_clean.web_state()
    assert web["state"] == "running" and web["items"] == [] and web["previous_finished_at"] == 7
    assert web["previous_items"] and all("info" not in i for i in web["previous_items"])
    assert any("이전 판정 결과" in str(line) for line in top_clean.tui_lines(time.time()))
    top_clean.main(["preview", "/r", "14"])
    assert "previous" not in top_clean.load() and top_clean.web_state()["previous_items"] == []


def test_dead_worker_shows_as_failed():
    top_clean.save({"state": "running", "pid": 999999, "started_at": 0})
    assert top_clean.status()["state"] == "failed" and not top_clean.busy()
    assert store.db_path().parent == top_clean.state_path().parent


def test_retry_selection_preserves_confirmation(monkeypatch):
    from types import SimpleNamespace
    state = {"state": "done", "items": [{"id": k, "selectable": k != "blocked"} for k in ("ok", "bad", "blocked")],
             "results": [{"id": k, "ok": k == "ok"} for k in ("ok", "bad", "blocked", "missing")]}
    monkeypatch.setattr(top_clean, "status", lambda: state)
    monkeypatch.setattr(top_clean, "save", lambda s: None)
    app = SimpleNamespace(reload=lambda: None)
    assert top_clean.tui_key(app, ord("F"), None)
    assert state["selected"] == ["bad"] and not app.clean_confirm
    assert top_clean.tui_key(app, ord("a"), None) and app.clean_confirm


def test_herdr_pane_outside_cleanup_is_not_reported_closed(monkeypatch):
    monkeypatch.setattr(worktree_tabs, "find_all", lambda: [])
    item = {"id": "tab:herdr:w1:p1", "kind": "tab", "selectable": True}
    result, = top_clean.apply_selected("/r", [item["id"]], [item])
    assert not result["ok"] and not result["retryable"]
    assert result["message"] == "herdr 관리 대상 탭을 확인할 수 없음"
