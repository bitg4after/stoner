"""herdr 안에서 쉬는 Codex 깨우기: 데몬에 붙은 화면의 pane 을 되찾고, 못 깨우면 이유를 구분해 보여 줌.

`codex` 로 연 화면은 공용 데몬(app-server)에 붙음. hook 은 데몬에서 돌아 herdr 는 그 pane 의 세션 ID 를 모르고,
세션에 기록된 pid 도 화면이 아니라 데몬 것 → 화면 제목에 보이는 대화 이름이 유일한 연결."""
import json
import os
import time
from pathlib import Path

import pytest

from stoner import adapters, hook, ingress, mailbox, store, titles, watchdog

SID = "01a20000-0000-7000-8000-000000000001"
OTHER = "01a20000-0000-7000-8000-000000000002"
NAME = "정리하기 | 오래 쉰 대화"


@pytest.fixture
def world(tmp_path, monkeypatch):
    """데몬에 붙은 화면 하나 (herdr 는 세션 ID 를 모름)와 쉬는 세션."""
    monkeypatch.setattr(hook, "agent_pid", lambda agent: os.getpid())
    monkeypatch.setattr(titles, "_codex", (0.0, {}))
    cwd = tmp_path / "sample-project"
    cwd.mkdir()
    w = {"now": time.time(), "cwd": cwd, "queued": [], "outcome": "ok", "names": {SID: NAME},
         "panes": [pane("w1:p1", f"{NAME} | sample-project")], "argv": {"w1:p1": ["codex"]}}
    payload = {"session_id": SID, "cwd": str(cwd)}
    hook.handle("codex", dict(payload, hook_event_name="UserPromptSubmit", prompt="x"), w["now"] - 90)
    hook.handle("codex", dict(payload, hook_event_name="Stop"), w["now"] - 80)
    conn = w["conn"] = store.connect()
    with conn:
        store.set_terminal_env(conn, SID, ["cmux", "herdr"], None)
        w["mid"] = mailbox.send(conn, kind="handoff", sender="c1", to_type="session", to_value=SID, body="본문", now=w["now"])

    def run(args, **kw):
        if args[:3] == ["herdr", "agent", "list"]:
            return json.dumps({"result": {"agents": w["panes"]}})
        if args[:3] == ["herdr", "pane", "process-info"]:
            return json.dumps({"result": {"process_info": {"foreground_processes": [{"pid": 4242, "argv": w["argv"][args[-1]]}]}}})
        assert args[0] != "herdr", "pane 에 입력하면 안 됨"
        return None

    def names():
        index = Path.home() / ".codex/session_index.jsonl"
        index.parent.mkdir(exist_ok=True)
        index.write_text("".join(json.dumps({"id": i, "thread_name": n}) + "\n" for i, n in w["names"].items()))

    def push():
        names()
        with conn:
            return adapters.push(conn, w["now"], session=SID)

    w.update(push=push, write_names=names)
    monkeypatch.setattr(adapters, "run", run)
    monkeypatch.setattr(adapters, "codex_queue_outcome", lambda sid, *a: w["queued"].append(sid) or w["outcome"])
    yield w
    conn.close()


def pane(pane_id, title, status="idle", session=None):
    return {"pane_id": pane_id, "agent": "codex", "agent_status": status, "terminal_title_stripped": title,
            **({"agent_session": {"value": session}} if session else {})}


def test_daemon_screen_is_found_by_its_title_and_woken(world):
    ((sid, text),) = world["push"]()
    assert sid == SID and world["queued"] == [SID] and "깨우기 요청" in text
    assert [m.id for m in mailbox.pending_for(world["conn"], SID, world["now"])] == [world["mid"]]  # 받은 기록은 hook 이 남김


def test_watchdog_and_nudge_use_the_same_link(world):
    world["write_names"]()
    s = watchdog.load_session(world["conn"], SID)
    assert watchdog.wake(world["conn"], s, [world["mid"]], True, now=world["now"]) == ["codex queue"]
    assert world["queued"] == [SID]
    with world["conn"]:
        adapters.codex_wait(world["conn"], SID, world["now"])
    assert ingress.nudge(world["conn"], SID, 1) == "codex-queue"


def test_truncated_project_still_matches(world):
    world["panes"] = [pane("w1:p1", f"{NAME} | sample-pro...", "done")]
    world["push"]()
    assert world["queued"] == [SID]


@pytest.mark.parametrize("change", [
    lambda w: w.update(panes=[]),
    lambda w: w.update(panes=[pane("w1:p1", "다른 대화 | sample-project")]),
    lambda w: w.update(panes=[pane("w1:p1", "정리하기 | 오래... | sample-project")]),      # 잘린 이름
    lambda w: w.update(panes=[pane("w1:p1", f"{NAME} | another")]),                        # 다른 프로젝트
    lambda w: w.update(panes=[pane("w1:p1", NAME)]),                                       # 프로젝트 없음
    lambda w: w.update(panes=[pane(p, f"{NAME} | sample-project") for p in ("w1:p1", "w1:p2")],
                       argv={"w1:p1": ["codex"], "w1:p2": ["codex"]}),                     # 같은 제목의 pane 둘
    lambda w: w["names"].update({OTHER: NAME}),                                            # 같은 이름의 대화 둘
    lambda w: w["names"].clear(),
    lambda w: w.update(panes=[pane("w1:p1", f"{NAME} | sample-project", session=OTHER)]),  # herdr 가 다른 세션으로 앎
    lambda w: w.update(panes=[dict(pane("w1:p1", f"{NAME} | sample-project"), agent="claude")]),
])
def test_uncertain_link_is_not_woken_and_says_what_to_do(world, change):
    change(world)
    ((_, text),) = world["push"]()
    assert world["queued"] == []
    assert "탭을 확인하지 못" in text and "한 번 입력" in text and f"codex resume {SID}" in text


def test_pane_running_another_known_session_is_not_linked(world):
    hook.handle("codex", {"session_id": OTHER, "cwd": str(world["cwd"]), "hook_event_name": "SessionStart"}, world["now"])
    world["argv"]["w1:p1"] = ["codex", "resume", OTHER]
    ((_, text),) = world["push"]()
    assert world["queued"] == [] and "탭을 확인하지 못" in text


def test_title_link_stays_out_of_the_shared_pane_map(world):
    """답·키 입력이 쓰는 pane 목록에는 넣지 않음 (제목은 입력 대상을 정할 근거로 안 씀)."""
    world["write_names"]()
    assert adapters.herdr_agents() == {} and adapters.herdr_terminal(SID) is None


def _sql(w, sql):
    with w["conn"]:
        w["conn"].execute(sql, (SID,))


@pytest.mark.parametrize("change, code, words", [
    (lambda w: w["panes"][0].update(agent_status="working"), "herdr_status=working", "작업 중"),
    (lambda w: w["panes"][0].update(agent_status="blocked"), "herdr_status=blocked", "답하면"),
    (lambda w: w["panes"][0].update(agent_status="unknown"), "herdr_status=unknown", "unknown"),
    (lambda w: w.update(panes=[]), "herdr_unmapped", "탭을 확인하지 못"),
    (lambda w: _sql(w, "UPDATE agent_session SET waiter_token = NULL WHERE session_id = ?"), "codex_wake_requested", "이미"),
    (lambda w: _sql(w, "UPDATE agent_session SET waiter_token = NULL, waiter_until = NULL WHERE session_id = ?"),
     "codex_no_waiter", "한 번 입력"),
    (lambda w: _sql(w, "UPDATE agent_session SET waiter_until = 1 WHERE session_id = ?"), "codex_waiter_expired", "한 번 입력"),
    (lambda w: _sql(w, "INSERT INTO session_wait (session_id, reason, since) VALUES (?, 'permission', 1)"),
     "codex_approval_wait", "답하면"),
    (lambda w: store.set_setting(w["conn"], watchdog.WAKE_TERMINAL, "off"), "wake_terminal_off", "wake_terminal on"),
])
def test_each_skip_reason_is_told_apart(world, change, code, words):
    change(world)
    ((_, text),) = world["push"]()
    assert words in text and "입력 보호" not in text
    why = []
    s = watchdog.load_session(world["conn"], SID)
    assert watchdog.wake(world["conn"], s, [world["mid"]], True, now=world["now"], why=why) == []
    assert why == [code] and world["queued"] == []


def test_busy_session_without_a_pane_is_reported_as_busy(world):
    """턴 중이면 탭을 못 찾아도 다음 도구 호출 hook 이 전달함 → 탭을 다시 열라고 하지 않음."""
    world["panes"] = []
    hook.handle("codex", {"session_id": SID, "cwd": str(world["cwd"]), "hook_event_name": "Stop"}, world["now"] - 5)
    _sql(world, "UPDATE agent_session SET waiter_token = NULL, waiter_until = NULL WHERE session_id = ?")
    ((_, text),) = world["push"]()
    assert "작업 중" in text and "codex resume" not in text


@pytest.mark.parametrize("outcome, words", [("not_run", "실행하지 못"), ("unknown", "확인하지 못")])
def test_queue_failure_is_not_called_input_protection(world, outcome, words):
    world["outcome"] = outcome
    ((_, text),) = world["push"]()
    assert words in text and "입력 보호" not in text


def test_no_response_alert_gives_the_reason(world):
    from stoner import agents
    world["panes"] = []
    world["write_names"]()
    live = agents.LiveSessions({SID: os.getpid()}, {"codex"})
    alerts = []
    for after in (200, 400, 600, 800, 2000, 4000):
        alerts += watchdog.check(world["conn"], world["now"] + after, live=live)
    (alert,) = [a for a in alerts if world["mid"] in a.text]
    assert "탭을 확인하지 못" in alert.text and f"codex resume {SID}" in alert.text


def _daemon_tabs(w, tagged, first="idle"):
    """데몬을 띄운 첫 pane(w1:p1)에 tagged 세션이 붙은 화면 둘. hook pid 는 데몬 것이라 어느 pane 에도 없음."""
    hook.handle("codex", {"session_id": OTHER, "cwd": str(w["cwd"]), "hook_event_name": "SessionStart"}, w["now"])
    w["names"][OTHER] = "다른 대화"
    mine, other = f"{NAME} | sample-project", "다른 대화 | sample-project"
    w["panes"] = [pane("w1:p1", mine if tagged == OTHER else other, first, session=tagged),
                  pane("w1:p2", other if tagged == OTHER else mine)]
    w["argv"]["w1:p2"] = ["codex"]


def test_first_daemon_tab_wakes_though_herdr_tags_it_with_a_later_session(world):
    _daemon_tabs(world, OTHER)
    world["push"]()
    assert world["queued"] == [SID]


def test_latest_daemon_session_is_judged_by_its_own_pane(world):
    _daemon_tabs(world, SID, first="working")
    world["push"]()
    assert world["queued"] == [SID]
    _sql(world, f"UPDATE agent_session SET waiter_token = '{adapters.CODEX_WAITER}' WHERE session_id = ?")
    world["panes"][0]["agent_status"], world["panes"][1]["agent_status"] = "idle", "working"
    ((_, text),) = world["push"]()
    assert world["queued"] == [SID] and "작업 중" in text


def test_pane_whose_tagged_session_runs_there_is_not_taken_by_title(world):
    _daemon_tabs(world, OTHER)
    with world["conn"]:
        world["conn"].execute("UPDATE agent_session SET pid = 4242 WHERE session_id = ?", (OTHER,))
    ((_, text),) = world["push"]()
    assert world["queued"] == [] and "탭을 확인하지 못" in text


def test_worker_running_in_its_pane_ignores_a_matching_title_elsewhere(world):
    """데몬 없이 도는 작업 세션: pid 가 pane 에 있으면 제목보다 먼저."""
    _sql(world, "UPDATE agent_session SET pid = 4242 WHERE session_id = ?")
    world["panes"] = [pane("w1:p1", "x", "working", session=SID), pane("w1:p2", f"{NAME} | sample-project")]
    world["argv"]["w1:p2"] = ["codex"]
    ((_, text),) = world["push"]()
    assert world["queued"] == [] and "작업 중" in text


def test_waking_turned_off_does_not_ask_herdr(world, monkeypatch):
    store.set_setting(world["conn"], watchdog.WAKE_TERMINAL, "off")
    monkeypatch.setattr(adapters, "run", lambda *a, **kw: pytest.fail(f"ran {a}"))
    ((_, text),) = world["push"]()
    assert "wake_terminal on" in text


def test_nothing_to_deliver_is_not_called_already_requested(world):
    world["write_names"]()
    assert adapters.wake_herdr_codex(world["conn"], SID, None, world["now"], set()) == "codex_no_pending"
    assert world["queued"] == []
