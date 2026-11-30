"""사용자 응답 대기 탭 옮기기 (waittab.py): 권한 확인·질문 창이 뜨면 기록·탭 옮김, 답하면 지우고 되돌림."""
import json
import os

import pytest

from stoner import adapters, hook, remote, store, tasks, waittab

SID = "s" * 8 + "-0000-0000-0000-000000000001"
NOW = 1_800_000_000.0


class FakeCmux:
    """cmux tree·move-surface·move-tab-to-new-workspace·rename-tab·close-workspace 만 흉내 냄."""

    def __init__(self, workspaces: dict[str, list[dict]], selected: str | None = None):
        self.ws = {wid: {"title": title, "surfaces": surfaces} for wid, (title, surfaces) in workspaces.items()}
        self.selected = selected
        self.calls: list[list[str]] = []
        self.n = 0

    def tree(self) -> str:
        return json.dumps({"windows": [{"id": "win1", "workspaces": [
            {"id": wid, "title": w["title"], "selected": wid == self.selected,
             "panes": [{"surfaces": [{**s, "index_in_pane": i} for i, s in enumerate(w["surfaces"])]}] if w["surfaces"] else []}
            for wid, w in self.ws.items()]}]})

    def _take(self, surface: str) -> dict:
        for w in self.ws.values():
            for s in w["surfaces"]:
                if s["id"] == surface:
                    w["surfaces"].remove(s)
                    return s
        raise AssertionError(surface)

    def run(self, args, timeout=None, env=None):
        assert args[0] == "cmux"
        cmd = args[1:]
        if cmd[:4] == ["--json", "--id-format", "both", "tree"]:
            return self.tree()
        self.calls.append(cmd)
        opt = {cmd[i]: cmd[i + 1] for i in range(1, len(cmd) - 1) if cmd[i].startswith("--")}
        if cmd[0] == "move-surface":
            s = self._take(opt["--surface"])
            target = self.ws[opt["--workspace"]]["surfaces"]
            target.insert(int(opt.get("--index", len(target))), s)
        elif cmd[0] == "move-tab-to-new-workspace":
            self.n += 1
            self.ws[f"new{self.n}"] = {"title": opt["--title"], "surfaces": [self._take(opt["--surface"])]}
        elif cmd[0] == "rename-tab":
            for w in self.ws.values():
                for s in w["surfaces"]:
                    if s["id"] == opt["--surface"]:
                        s["title"] = cmd[-1]
        elif cmd[0] == "close-workspace":
            del self.ws[opt["--workspace"]]
        elif cmd[0] == "focus-panel":
            _ = opt["--panel"]
        return "OK"


@pytest.fixture
def conn(monkeypatch):
    c = store.connect()
    with c:
        store.insert_session(c, SID, "claude", "1", "", "/tmp", os.getpid(), NOW - 100)
        c.execute("UPDATE agent_session SET title = '할 일표 작업' WHERE session_id = ?", (SID,))
    yield c
    c.close()


def use_cmux(monkeypatch, fake: FakeCmux, surface="S1"):
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "cmux")
    monkeypatch.setattr(adapters, "terminal_of", lambda pid, sid, pick=None: adapters.Term("cmux", surface))
    monkeypatch.setattr(waittab, "run", fake.run)


def row(conn):
    return conn.execute("SELECT reason, mode, target, origin, origin_index, old_title FROM session_wait "
                        "WHERE session_id = ?", (SID,)).fetchone()


def titles(fake, wid):
    return [s["id"] for s in fake.ws[wid]["surfaces"]]


def test_cmux_tab_moves_to_new_wait_workspace_and_back(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-work", [{"id": "S0", "title": "a"}, {"id": "S1", "title": "b"},
                                           {"id": "S2", "title": "c"}])})
    use_cmux(monkeypatch, fake)
    assert waittab.mark(conn, SID, "permission", NOW)
    assert row(conn) == ("permission", "cmux-move", "S1", "W", 1, "stoner-work")
    assert fake.calls[-1][0] == "move-tab-to-new-workspace" and fake.ws["new1"]["title"] == "stoner-wait"
    assert titles(fake, "W") == ["S0", "S2"]
    moves = len(fake.calls)
    assert waittab.mark(conn, SID, "permission", NOW + 1) and len(fake.calls) == moves  # 이미 옮김 → 그대로
    assert waittab.clear(conn, SID, NOW + 2)
    assert not waittab.waiting(conn, SID)
    assert titles(fake, "W") == ["S0", "S1", "S2"]  # 원래 순서로
    assert "new1" not in fake.ws  # 빈 대기 workspace 는 닫음
    assert not waittab.clear(conn, SID)


def test_cmux_existing_wait_workspace_is_reused(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-work", [{"id": "S0"}, {"id": "S1"}]), "WAIT": ("stoner-wait", [{"id": "X"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "question", NOW)
    assert fake.calls[-1] == ["move-surface", "--surface", "S1", "--workspace", "WAIT", "--focus", "false"]
    assert titles(fake, "WAIT") == ["X", "S1"]
    waittab.clear(conn, SID)
    assert titles(fake, "W") == ["S0", "S1"] and "WAIT" in fake.ws  # 다른 탭이 남은 대기 workspace 는 그대로


def test_cmux_custom_wait_workspace_name(conn, monkeypatch):
    fake = FakeCmux({"W": ("work", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    with conn:
        store.set_setting(conn, waittab.WORKSPACE, "답 기다림")
    waittab.mark(conn, SID, "permission", NOW)
    assert fake.ws["new1"]["title"] == "답 기다림"


def test_cmux_only_tab_gets_title_prefix_instead(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-dispatcher", [{"id": "S1", "title": "디스패처"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    assert row(conn)[1:] == ("cmux-title", "S1", None, None, "디스패처")
    assert fake.ws["W"]["surfaces"][0]["title"] == "⏳ 디스패처"
    waittab.clear(conn, SID)
    assert fake.ws["W"]["surfaces"][0]["title"] == "디스패처"


def test_cmux_tab_user_is_looking_at_is_left_alone(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-work", [{"id": "S0"}, {"id": "S1", "selected_in_pane": True}])}, selected="W")
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    assert row(conn)[1] == "none" and fake.calls == []
    waittab.clear(conn, SID)
    assert fake.calls == []


def test_tab_user_already_moved_is_not_pulled_back(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-work", [{"id": "S0"}, {"id": "S1"}]), "MINE": ("내 자리", [])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    fake.run(["cmux", "move-surface", "--surface", "S1", "--workspace", "MINE"])
    fake.calls.clear()
    waittab.clear(conn, SID)
    assert fake.calls == [] and titles(fake, "MINE") == ["S1"]


def test_origin_workspace_gone_recreates_it(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-work", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    del fake.ws["W"]
    waittab.clear(conn, SID)
    assert any(w["title"] == "stoner-work" and [s["id"] for s in w["surfaces"]] == ["S1"] for w in fake.ws.values())


def test_herdr_pane_label(conn, monkeypatch):
    calls = []
    monkeypatch.setattr(adapters, "terminal_of", lambda pid, sid, pick=None: adapters.Term("herdr", "w1:p2"))
    monkeypatch.setattr(waittab, "run", lambda args, timeout=None, env=None: calls.append(args) or "")
    waittab.mark(conn, SID, "permission", NOW)
    waittab.clear(conn, SID)
    assert calls == [["herdr", "pane", "rename", "w1:p2", "⏳ 할 일표 작업"], ["herdr", "pane", "rename", "w1:p2", "--clear"]]


def test_other_terminal_gets_window_title(conn, monkeypatch):
    written = []
    monkeypatch.setattr(adapters, "terminal_of", lambda pid, sid, pick=None: None)
    monkeypatch.setattr(waittab, "_tty", lambda pid: "/dev/ttys042")
    monkeypatch.setattr(waittab, "_write_title", lambda tty, title: written.append((tty, title)))
    waittab.mark(conn, SID, "question", NOW)
    waittab.clear(conn, SID)
    assert written == [("/dev/ttys042", "⏳ 할 일표 작업"), ("/dev/ttys042", "할 일표 작업")]


def test_write_title_only_to_tty_devices(tmp_path):
    victim = tmp_path / "file"
    victim.write_text("keep")
    waittab._write_title(str(victim), "x")
    assert victim.read_text() == "keep"
    assert waittab.TTY_RE.fullmatch("/dev/ttys003") and not waittab.TTY_RE.fullmatch("/dev/ttys003/../x")


def test_disabled_still_records_but_does_not_touch_tabs(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-work", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    with conn:
        store.set_setting(conn, waittab.ENABLED, "off")
    waittab.mark(conn, SID, "permission", NOW)
    assert row(conn)[:2] == ("permission", None) and fake.calls == []
    waittab.clear(conn, SID)
    assert not waittab.waiting(conn, SID) and fake.calls == []


def test_terminal_errors_never_raise(conn, monkeypatch, tmp_path):
    def boom(*a, **k):
        raise RuntimeError("cmux broke")
    monkeypatch.setattr(adapters, "terminal_of", boom)
    assert waittab.mark(conn, SID, "permission", NOW)
    assert (store.db_path().parent / "hook-errors.log").read_text().count("waittab\n") == 1
    with conn:
        conn.execute("UPDATE session_wait SET mode = 'cmux-move', target = 'S1'")
    monkeypatch.setattr(adapters, "cmux_cli", boom)
    assert waittab.clear(conn, SID)


def test_hooks_mark_and_clear(conn, monkeypatch):
    """hook-notify 의 권한 확인 → 기록, 다음 도구 실행(PostToolUse) → 지움. 할 일표에 사용자 응답 대기로 보임."""
    monkeypatch.setattr(adapters, "terminal_of", lambda pid, sid, pick=None: None)
    monkeypatch.setattr(waittab, "_tty", lambda pid: None)
    with conn:
        tasks.add(conn, "할 일표", NOW - 50, owner=SID)
    remote.handle_hook("claude", {"session_id": SID, "hook_event_name": "PermissionRequest", "tool_name": "Bash",
                                  "tool_input": {"command": "ls"}}, NOW)
    assert row(conn)[0] == "permission"
    assert tasks.board(conn, NOW)[0][0].shown_state == "waiting-user"
    hook.handle("claude", {"session_id": SID, "hook_event_name": "PreToolUse", "tool_name": "Bash"}, NOW + 1)
    assert waittab.waiting(conn, SID)  # PreToolUse 는 풀지 않음
    hook.handle("claude", {"session_id": SID, "hook_event_name": "PostToolUse", "tool_name": "Bash"}, NOW + 2)
    assert not waittab.waiting(conn, SID)
    assert tasks.board(conn, NOW)[0][0].shown_state == "working"
    remote.handle_hook("claude", {"session_id": SID, "hook_event_name": "Notification",
                                  "notification_type": "elicitation_dialog", "message": "고르세요"}, NOW + 30)
    assert row(conn)[0] == "question" and waittab.waiting(conn, SID)
    remote.handle_hook("claude", {"session_id": SID, "hook_event_name": "Notification",
                                  "notification_type": "idle_prompt", "message": "쉬는 중"}, NOW + 31)
    hook.handle("claude", {"session_id": SID, "hook_event_name": "UserPromptSubmit", "prompt": "응"}, NOW + 32)
    assert not waittab.waiting(conn, SID)
    remote.handle_hook("claude", {"session_id": SID, "hook_event_name": "Notification",
                                  "notification_type": "idle_prompt", "message": "쉬는 중"}, NOW + 90)
    assert not waittab.waiting(conn, SID)  # 쉬는 중(idle_prompt)은 사용자 응답 대기가 아님


def test_unknown_session_is_not_recorded(conn):
    remote.handle_hook("claude", {"session_id": "nobody", "hook_event_name": "PermissionRequest", "tool_name": "Bash"}, NOW)
    assert conn.execute("SELECT COUNT(*) FROM session_wait").fetchone()[0] == 0


def test_clear_events_match():
    assert hook.WAIT_CLEAR_EVENTS == waittab.CLEAR_EVENTS


# ---------- 리뷰 반영 (PR #15) ----------

def test_permission_request_only_records_and_notification_moves(conn, monkeypatch):
    """동기 PermissionRequest 는 기록만 (터미널 조회·이동이 권한 창을 늦추지 않게), 탭 옮기기는 async Notification 에서."""
    fake = FakeCmux({"W": ("stoner-work", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    looked = []
    real = adapters.terminal_of
    monkeypatch.setattr(adapters, "terminal_of", lambda *a, **k: looked.append(a) or real(*a, **k))
    remote.handle_hook("claude", {"session_id": SID, "hook_event_name": "PermissionRequest", "tool_name": "Bash",
                                  "tool_input": {"command": "ls"}, "tool_use_id": "toolu_A"}, NOW)
    assert waittab.waiting(conn, SID) and looked == [] and fake.calls == []
    remote.handle_hook("claude", {"session_id": SID, "hook_event_name": "Notification",
                                  "notification_type": "permission_prompt", "message": "Bash"}, NOW + 0.2)
    assert len(looked) == 1 and titles(fake, "W") == ["S0"]
    remote.handle_hook("claude", {"session_id": SID, "hook_event_name": "Notification",
                                  "notification_type": "permission_prompt", "message": "Bash"}, NOW + 0.3)
    assert len(looked) == 1  # 이미 옮김


def test_late_notification_after_answer_is_ignored(conn, monkeypatch):
    """권한을 빨리 답해서 PostToolUse(풂)가 async Notification 보다 먼저 와도 다시 대기로 찍지 않음."""
    fake = FakeCmux({"W": ("stoner-work", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW, move=False, tool_use_id="toolu_A")
    waittab.clear(conn, SID, NOW + 1, event="PostToolUse", tool_use_id="toolu_A")
    assert not waittab.mark(conn, SID, "permission", NOW + 2)
    assert not waittab.waiting(conn, SID) and fake.calls == []
    # 새 권한 창(PermissionRequest 가 먼저 옴)은 바로 다시 대기
    waittab.mark(conn, SID, "permission", NOW + 3, move=False, tool_use_id="toolu_B")
    assert waittab.mark(conn, SID, "permission", NOW + 3.1) and waittab.waiting(conn, SID)
    assert titles(fake, "W") == ["S0"]


def test_only_the_waited_tool_clears(conn):
    """병렬 도구 호출: 권한을 기다리는 도구가 아닌 다른 도구가 끝나도 대기는 그대로."""
    waittab.mark(conn, SID, "permission", NOW, move=False, tool_use_id="toolu_A")
    assert not waittab.clear(conn, SID, NOW + 1, event="PostToolUse", tool_use_id="toolu_B")
    assert waittab.waiting(conn, SID)
    assert waittab.clear(conn, SID, NOW + 2, event="PostToolUse", tool_use_id="toolu_A")
    assert not waittab.waiting(conn, SID)
    waittab.mark(conn, SID, "permission", NOW + 30, move=False, tool_use_id="toolu_C")
    assert waittab.clear(conn, SID, NOW + 31, event="UserPromptSubmit")  # 프롬프트·Stop 은 언제나 풂
    assert not waittab.waiting(conn, SID)


def test_failed_restore_is_retried_on_next_hook(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-work", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    real_run = fake.run
    broken = {"on": True}

    def flaky(args, timeout=None, env=None):
        if broken["on"] and args[1] == "move-surface":
            return None  # cmux 시간 초과 등
        return real_run(args, timeout, env)
    monkeypatch.setattr(waittab, "run", flaky)
    waittab.clear(conn, SID, NOW + 1, event="Stop")
    assert not waittab.waiting(conn, SID)
    assert conn.execute("SELECT restore_failures FROM session_wait").fetchone() == (1,)
    assert conn.execute(f"SELECT 1 FROM session_wait WHERE {waittab.PENDING_SQL}").fetchone()  # hook 이 다시 넘김
    broken["on"] = False
    assert waittab.clear(conn, SID, NOW + 2, event="UserPromptSubmit")
    assert titles(fake, "W") == ["S0", "S1"]
    assert conn.execute("SELECT restore_failures FROM session_wait").fetchone() == (0,)
    assert not waittab.clear(conn, SID, NOW + 3, event="Stop")  # 더 할 일 없음


def test_restore_gives_up_after_tries(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-work", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    monkeypatch.setattr(waittab, "run", lambda args, timeout=None, env=None:
                        None if args[1] == "move-surface" else fake.run(args, timeout, env))
    for i in range(5):
        waittab.clear(conn, SID, NOW + 1 + i, event="Stop")
    assert conn.execute("SELECT restore_failures FROM session_wait").fetchone() == (waittab.RESTORE_TRIES,)
    assert not conn.execute(f"SELECT 1 FROM session_wait WHERE {waittab.PENDING_SQL}").fetchone()


def test_restore_without_index_when_index_is_gone(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-work", [{"id": "S0"}, {"id": "S2"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)  # index 2
    fake.ws["W"]["surfaces"].pop(0)  # 그 사이 탭이 닫혀 index 2 가 범위를 벗어남
    real_run = fake.run

    def strict(args, timeout=None, env=None):
        if args[1] == "move-surface" and "--index" in args and int(args[args.index("--index") + 1]) > len(fake.ws["W"]["surfaces"]):
            return None
        return real_run(args, timeout, env)
    monkeypatch.setattr(waittab, "run", strict)
    waittab.clear(conn, SID, NOW + 1, event="Stop")
    assert titles(fake, "W") == ["S2", "S1"]


def _viewing(fake, wid, surface):
    """사용자가 wid workspace 에서 surface 탭을 보고 있음."""
    fake.selected = wid
    for s in fake.ws[wid]["surfaces"]:
        s["selected_in_pane"] = s["id"] == surface


def _focus(call):
    return call[call.index("--focus") + 1]


def test_restore_follows_tab_when_it_was_the_last_waiting_one(conn, monkeypatch):
    """대기 workspace 에서 그 탭을 보며 프롬프트로 답했고 남은 대기 탭이 없으면 화면이 되돌린 탭을 따라감."""
    fake = FakeCmux({"W": ("stoner-work", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    _viewing(fake, "new1", "S1")
    waittab.clear(conn, SID, NOW + 1, event="UserPromptSubmit")
    move = [c for c in fake.calls if c[0] == "move-surface"][-1]
    assert _focus(move) == "true" and titles(fake, "W") == ["S0", "S1"]


def test_answered_question_goes_to_next_waiting_tab(conn, monkeypatch):
    """기본(next): 질문에 답하면 대기 workspace 의 다음 대기 탭으로."""
    fake = FakeCmux({"W": ("stoner-work", [{"id": "S0"}, {"id": "S1"}]),
                     "WAIT": ("stoner-wait", [{"id": "A"}, {"id": "B"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "question", NOW)
    fake.ws["WAIT"]["surfaces"].insert(1, fake.ws["WAIT"]["surfaces"].pop())  # A, S1, B
    _viewing(fake, "WAIT", "S1")
    waittab.clear(conn, SID, NOW + 1, event="PostToolUse")
    move = [c for c in fake.calls if c[0] == "move-surface"][-1]
    assert _focus(move) == "false" and titles(fake, "W") == ["S0", "S1"]
    assert fake.calls[-1] == ["focus-panel", "--panel", "B", "--workspace", "WAIT"]


def test_next_waiting_tab_falls_back_to_previous_one(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-work", [{"id": "S0"}, {"id": "S1"}]), "WAIT": ("stoner-wait", [{"id": "A"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)  # A, S1
    _viewing(fake, "WAIT", "S1")
    waittab.clear(conn, SID, NOW + 1, event="UserPromptSubmit")
    assert fake.calls[-1] == ["focus-panel", "--panel", "A", "--workspace", "WAIT"]


def test_follow_setting_follows_restored_tab(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-work", [{"id": "S0"}, {"id": "S1"}]), "WAIT": ("stoner-wait", [{"id": "A"}])})
    use_cmux(monkeypatch, fake)
    with conn:
        store.set_setting(conn, waittab.AFTER, "follow")
    waittab.mark(conn, SID, "permission", NOW)
    _viewing(fake, "WAIT", "S1")
    waittab.clear(conn, SID, NOW + 1, event="UserPromptSubmit")
    move = [c for c in fake.calls if c[0] == "move-surface"][-1]
    assert _focus(move) == "true" and not any(c[0] == "focus-panel" for c in fake.calls)


def test_late_permission_clear_does_not_move_tab_user_is_looking_at(conn, monkeypatch):
    """권한 승인은 도구가 끝날 때(PostToolUse) 풀려 늦을 수 있음 → 보고 있는 탭은 그대로 두고 (화면 안 튐),
    사용자가 다른 탭으로 가면 다음 hook 에서 화면 이동 없이 되돌림. 미루는 건 실패로 세지 않음."""
    fake = FakeCmux({"W": ("stoner-work", [{"id": "S0"}, {"id": "S1"}]), "WAIT": ("stoner-wait", [{"id": "A"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    _viewing(fake, "WAIT", "S1")
    for i in range(5):
        waittab.clear(conn, SID, NOW + 1 + i, event="PostToolUse")
    assert not waittab.waiting(conn, SID)
    assert titles(fake, "WAIT") == ["A", "S1"] and not any(c[0] == "move-surface" for c in fake.calls[1:])
    assert conn.execute(f"SELECT 1 FROM session_wait WHERE {waittab.PENDING_SQL}").fetchone()  # hook 이 계속 넘김
    _viewing(fake, "WAIT", "A")
    waittab.clear(conn, SID, NOW + 10, event="PostToolUse")
    move = [c for c in fake.calls if c[0] == "move-surface"][-1]
    assert _focus(move) == "false" and titles(fake, "W") == ["S0", "S1"]
    assert not any(c[0] == "focus-panel" for c in fake.calls)
    assert conn.execute("SELECT restore_failures FROM session_wait").fetchone() == (0,)


def test_deferred_tab_follows_when_user_then_prompts(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-work", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    _viewing(fake, "new1", "S1")
    waittab.clear(conn, SID, NOW + 1, event="Stop")
    assert titles(fake, "new1") == ["S1"]
    waittab.clear(conn, SID, NOW + 2, event="UserPromptSubmit")
    move = [c for c in fake.calls if c[0] == "move-surface"][-1]
    assert _focus(move) == "true" and titles(fake, "W") == ["S0", "S1"]


def test_ended_session_wait_is_pruned_and_not_shown(conn, monkeypatch):
    from stoner import agents
    with conn:
        tasks.add(conn, "멈춘 일", NOW - 50, owner=SID)
        conn.execute("INSERT INTO session_wait (session_id, since, reason) VALUES (?, ?, 'permission')", (SID, NOW - 40))
        conn.execute("UPDATE agent_session SET pid = 999999 WHERE session_id = ?", (SID,))  # 죽은 프로세스
    row_ = tasks.board(conn, NOW)[0][0]
    assert row_.shown_state == "working" and row_.owner_ended
    with conn:
        store.reconcile_sessions(conn, agents.LiveSessions({}, {"claude"}), NOW)
    assert conn.execute("SELECT COUNT(*) FROM session_wait").fetchone() == (0,)
