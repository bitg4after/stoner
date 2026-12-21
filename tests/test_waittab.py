"""사용자 응답 대기 탭 옮기기 (waittab.py): 권한 확인·질문 창이 뜨면 기록·탭 옮김, 답하면 지우고 되돌림."""
import errno
import fcntl
import json
import os

import pytest

from stoner import adapters, hook, lanes, remote, store, tabs, tasks, waittab

SID = "s" * 8 + "-0000-0000-0000-000000000001"
NOW = 1_800_000_000.0


def cmux_command(args):
    return args[4:] if args[1:4] == ["--json", "--id-format", "both"] else args[1:]


class FakeCmux:
    """cmux tree·move-surface·move-tab-to-new-workspace·rename-tab·close-workspace 와
    레인용 new-workspace·rename-workspace·workspace-action pin·new-surface 만 흉내 냄."""

    def __init__(self, workspaces: dict[str, list[dict]], selected: str | None = None):
        self.ws = {wid: {"title": title, "surfaces": surfaces, "pinned": False} for wid, (title, surfaces) in workspaces.items()}
        self.selected = selected
        self.calls: list[list[str]] = []
        self.tree_reads = 0
        self.n = 0

    def tree(self) -> str:
        return json.dumps({"windows": [{"id": "win1", "workspaces": [
            {"id": wid, "title": w["title"], "selected": wid == self.selected, "pinned": w["pinned"],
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
        cmd = cmux_command(args)
        if cmd[0] == "tree":
            self.tree_reads += 1
            return self.tree()
        if cmd[0] == "capabilities":
            return json.dumps({"methods": []})
        self.calls.append(cmd)
        opt = {cmd[i]: cmd[i + 1] for i in range(1, len(cmd) - 1) if cmd[i].startswith("--")}
        if cmd[0] == "move-surface":
            s = self._take(opt["--surface"])
            target = self.ws[opt["--workspace"]]["surfaces"]
            target.insert(int(opt.get("--index", len(target))), s)
            if opt.get("--focus") == "true":
                _viewing(self, opt["--workspace"], s["id"])
            if args[1] == "--json":
                return json.dumps({"surface_id": s["id"], "workspace_id": opt["--workspace"]})
        elif cmd[0] == "move-tab-to-new-workspace":
            self.n += 1
            self.ws[f"new{self.n}"] = {"title": opt["--title"], "surfaces": [self._take(opt["--surface"])], "pinned": False}
            if opt.get("--focus") == "true":
                _viewing(self, f"new{self.n}", opt["--surface"])
        elif cmd[0] == "new-workspace":  # 빈 셸 탭 하나로 시작
            self.n += 1
            self.ws[f"new{self.n}"] = {"title": opt["--name"], "surfaces": [{"id": f"shell{self.n}"}], "pinned": False}
        elif cmd[0] == "rename-workspace":
            self.ws[opt["--workspace"]]["title"] = cmd[-1]
        elif cmd[0] == "workspace-action" and opt["--action"] == "pin":
            self.ws[opt["--workspace"]]["pinned"] = True
        elif cmd[0] == "new-surface":
            self.n += 1
            self.ws[opt["--workspace"]]["surfaces"].append({"id": f"shell{self.n}"})
        elif cmd[0] == "rename-tab":
            for w in self.ws.values():
                for s in w["surfaces"]:
                    if s["id"] == opt["--surface"]:
                        s["title"] = cmd[-1]
        elif cmd[0] == "close-workspace":
            del self.ws[opt["--workspace"]]
        elif cmd[0] == "focus-panel":
            _viewing(self, opt["--workspace"], opt["--panel"])
        return "OK"


@pytest.fixture
def conn(monkeypatch):
    c = store.connect()
    with c:
        store.insert_session(c, SID, "claude", "1", "", "/tmp", os.getpid(), NOW - 100)
        c.execute("UPDATE agent_session SET title = '할 일표 작업' WHERE session_id = ?", (SID,))
    yield c
    c.close()


@pytest.fixture
def origin_restore(conn):
    """Exercise original-position restore independently of state-based routing."""
    with conn:
        store.set_setting(conn, "lane_tabs", "off")


def use_cmux(monkeypatch, fake: FakeCmux, surface="S1"):
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "cmux")
    monkeypatch.setattr(adapters, "terminal_of", lambda pid, sid, pick=None: adapters.Term("cmux", surface))
    monkeypatch.setattr(waittab, "run", fake.run)
    monkeypatch.setattr(lanes, "run", fake.run)


def row(conn):
    return conn.execute("SELECT reason, mode, target, origin, origin_index, old_title FROM session_wait "
                        "WHERE session_id = ?", (SID,)).fetchone()


def titles(fake, wid):
    return [s["id"] for s in fake.ws[wid]["surfaces"]]


def test_cmux_tab_moves_to_new_wait_workspace_and_back(conn, monkeypatch):
    """레인을 끈 예전 흐름: 대기 workspace 를 탭으로 만들고, 비면 닫음."""
    with conn:
        store.set_setting(conn, "lane_tabs", "off")
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S0", "title": "a"}, {"id": "S1", "title": "b"},
                                           {"id": "S2", "title": "c"}])})
    use_cmux(monkeypatch, fake)
    assert waittab.mark(conn, SID, "permission", NOW)
    assert row(conn) == ("permission", "cmux-move", "S1", "W", 1, "stoner-running")
    assert fake.calls[-1][0] == "move-tab-to-new-workspace" and fake.ws["new1"]["title"] == "stoner-wait"
    assert titles(fake, "W") == ["S0", "S2"]
    moves = len(fake.calls)
    assert waittab.mark(conn, SID, "permission", NOW + 1) and len(fake.calls) == moves  # 이미 옮김 → 그대로
    assert waittab.clear(conn, SID, NOW + 2)
    assert not waittab.waiting(conn, SID)
    assert titles(fake, "W") == ["S0", "S1", "S2"]  # 원래 순서로
    assert "new1" not in fake.ws  # 빈 대기 workspace 는 닫음
    assert not waittab.clear(conn, SID)


def test_cmux_existing_wait_workspace_is_reused(conn, origin_restore, monkeypatch):
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S0"}, {"id": "S1"}]), "WAIT": ("stoner-wait", [{"id": "X"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "question", NOW)
    assert fake.calls[-1] == ["move-surface", "--surface", "S1", "--workspace", "WAIT", "--focus", "false"]
    assert titles(fake, "WAIT") == ["X", "S1"]
    waittab.clear(conn, SID)
    assert titles(fake, "W") == ["S0", "S1"] and "WAIT" in fake.ws  # 다른 탭이 남은 대기 workspace 는 그대로


@pytest.mark.parametrize("select_during_check", [False, True])
def test_cmux_moves_unselected_tab_without_interrupting_current_tab(conn, monkeypatch, select_during_check):
    fake = FakeCmux({
        "W": ("stoner-running", [{"id": "A"}, {"id": "S1"}, {"id": "C"}]),
        "WAIT": ("stoner-wait", [{"id": "X"}]),
    })
    use_cmux(monkeypatch, fake)
    _viewing(fake, "W", "A")
    read_tree = fake.tree

    def tree():
        snapshot = read_tree()
        if select_during_check and fake.tree_reads == 1:
            _viewing(fake, "W", "S1")
        return snapshot

    monkeypatch.setattr(fake, "tree", tree)
    assert waittab.mark(conn, SID, "question", NOW)
    assert fake.selected == "W"
    if select_during_check:
        assert titles(fake, "W") == ["A", "S1", "C"]
        assert fake.ws["W"]["surfaces"][1]["selected_in_pane"]
    else:
        assert titles(fake, "W") == ["A", "C"]
        assert titles(fake, "WAIT") == ["X", "S1"]
        assert fake.ws["W"]["surfaces"][0]["selected_in_pane"]


@pytest.mark.parametrize("selected_at_rpc", [False, True])
def test_cmux_guarded_move_uses_rpc_without_fallback(conn, monkeypatch, selected_at_rpc):
    fake = FakeCmux({
        "W": ("stoner-running", [{"id": "A"}, {"id": "S1"}, {"id": "C"}]),
        "WAIT": ("stoner-wait", [{"id": "X", "selected_in_pane": True}]),
    })
    use_cmux(monkeypatch, fake)
    _viewing(fake, "W", "A")

    def run(args, timeout=None, env=None):
        call = cmux_command(args)
        if call[0] == "capabilities":
            return json.dumps({"methods": ["surface.move_background"]})
        if call[0] == "rpc":
            assert call[1] == "surface.move_background"
            assert json.loads(call[2]) == {"surface_id": "S1", "source_workspace_id": "W", "workspace_id": "WAIT"}
            fake.calls.append(call)
            if selected_at_rpc:
                _viewing(fake, "W", "S1")
                return None
            fake.ws["WAIT"]["surfaces"].append(fake._take("S1"))
            return json.dumps({"surface_id": "S1", "workspace_id": "WAIT"})
        return fake.run(args, timeout, env)

    monkeypatch.setattr(waittab, "run", run)
    assert waittab.mark(conn, SID, "question", NOW)
    assert [call[0] for call in fake.calls] == ["rpc"]
    assert fake.selected == "W"
    if selected_at_rpc:
        assert titles(fake, "W") == ["A", "S1", "C"]
        assert fake.ws["W"]["surfaces"][1]["selected_in_pane"]
    else:
        assert titles(fake, "W") == ["A", "C"]
        assert titles(fake, "WAIT") == ["X", "S1"]
        assert fake.ws["W"]["surfaces"][0]["selected_in_pane"]
        assert fake.ws["WAIT"]["surfaces"][0]["selected_in_pane"]


def test_cmux_custom_wait_workspace_is_created_and_pinned_by_the_fake(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    with conn:
        store.set_setting(conn, waittab.WORKSPACE, "답 기다림")
    waittab.mark(conn, SID, "permission", NOW)
    workspaces = {ws["title"]: ws for ws in fake.ws.values()}
    assert set(workspaces) == {"stoner-running", "답 기다림", "stoner-idle", "stoner-goal"}
    wait = workspaces["답 기다림"]
    assert wait["pinned"]
    assert len(wait["surfaces"]) == 2 and wait["surfaces"][-1]["id"] == "S1"
    assert "S1" not in titles(fake, "W")
    calls = list(fake.calls)
    assert waittab.mark(conn, SID, "permission", NOW + 1)
    assert fake.calls == calls


def test_cmux_only_tab_gets_title_prefix_instead(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S1", "title": "디스패처"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    assert row(conn)[1:] == ("cmux-title", "S1", None, None, "디스패처")
    assert fake.ws["W"]["surfaces"][0]["title"] == "⏳ 디스패처"
    waittab.clear(conn, SID)
    assert fake.ws["W"]["surfaces"][0]["title"] == "디스패처"


def test_cmux_tab_user_is_looking_at_is_left_alone(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S0"}, {"id": "S1", "selected_in_pane": True}])}, selected="W")
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    assert row(conn)[1] == "none" and fake.calls == []
    waittab.clear(conn, SID)
    assert fake.calls == []


def test_tab_user_already_moved_is_not_pulled_back(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S0"}, {"id": "S1"}]), "MINE": ("내 자리", [])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    fake.run(["cmux", "move-surface", "--surface", "S1", "--workspace", "MINE"])
    fake.calls.clear()
    waittab.clear(conn, SID)
    assert fake.calls == [] and titles(fake, "MINE") == ["S1"]


def test_origin_workspace_gone_recreates_it(conn, origin_restore, monkeypatch):
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    del fake.ws["W"]
    waittab.clear(conn, SID)
    assert any(w["title"] == "stoner-running" and [s["id"] for s in w["surfaces"]] == ["S1"] for w in fake.ws.values())


class FakeHerdr:
    """herdr workspace/tab/pane list·pane move·pane rename·tab focus·workspace close 만 흉내 냄.
    tabs: {workspace: [(tab label, [terminal ids])]}. pane ID 는 옮길 때마다 바뀜 (herdr 와 같음)."""

    def __init__(self, workspaces: dict[str, tuple[str, list[tuple[str, list[str]]]]], focused=None, active=None):
        self.ws = {wid: {"label": label, "tabs": [{"id": f"{wid}:t{i}", "label": t, "terms": list(terms)}
                                                 for i, (t, terms) in enumerate(tabs)]}
                   for wid, (label, tabs) in workspaces.items()}
        self.focused, self.active = focused, active  # active: 그 workspace 의 보이는 탭 ID
        self.calls: list[list[str]] = []
        self.n = 0

    def pane_of(self, term):
        return f"p-{term}-{self.n}"

    def _find(self, pane):
        for wid, w in self.ws.items():
            for tab in w["tabs"]:
                for term in tab["terms"]:
                    if self.pane_of(term) == pane:
                        return wid, tab, term
        raise AssertionError(pane)

    def result(self, r):
        return json.dumps({"result": r})

    def run(self, args, timeout=None, env=None):
        assert args[0] == "herdr"
        cmd = args[1:]
        if cmd == ["workspace", "list"]:
            return self.result({"workspaces": [
                {"workspace_id": wid, "label": w["label"], "focused": wid == self.focused, "tab_count": len(w["tabs"]),
                 "active_tab_id": self.active if wid == self.focused else (w["tabs"][0]["id"] if w["tabs"] else None)}
                for wid, w in self.ws.items()]})
        if cmd == ["tab", "list"]:
            return self.result({"tabs": [{"tab_id": t["id"], "workspace_id": wid, "label": t["label"],
                                          "pane_count": len(t["terms"])} for wid, w in self.ws.items() for t in w["tabs"]]})
        if cmd == ["pane", "list"]:
            return self.result({"panes": [{"pane_id": self.pane_of(term), "terminal_id": term, "tab_id": t["id"],
                                           "workspace_id": wid} for wid, w in self.ws.items() for t in w["tabs"]
                                          for term in t["terms"]]})
        self.calls.append(cmd)
        if cmd[:2] == ["pane", "move"]:
            wid, tab, term = self._find(cmd[2])
            opt = {cmd[i]: cmd[i + 1] for i in range(3, len(cmd) - 1) if cmd[i] in ("--workspace", "--label", "--tab-label")}
            tab["terms"].remove(term)
            if not tab["terms"]:
                self.ws[wid]["tabs"].remove(tab)
            self.n += 1
            if "--new-workspace" in cmd:
                dest = f"new{self.n}"
                self.ws[dest] = {"label": opt["--label"], "tabs": []}
                label = opt.get("--tab-label", "1")
            else:
                dest, label = opt["--workspace"], opt.get("--label", "1")
            new = {"id": f"{dest}:t{self.n}", "label": label, "terms": [term]}
            self.ws[dest]["tabs"].append(new)
            if "--focus" in cmd:
                self.focused, self.active = dest, new["id"]
            return self.result({"move_result": {"changed": True}})
        if cmd[:2] == ["tab", "focus"]:
            self.active = cmd[2]
        elif cmd[:2] == ["workspace", "close"]:
            del self.ws[cmd[2]]
        return "{}"

    def tabs(self, wid):
        return [(t["label"], t["terms"]) for t in self.ws[wid]["tabs"]]


def use_herdr(monkeypatch, fake: FakeHerdr, term="T1"):
    monkeypatch.setattr(adapters, "terminal_of", lambda pid, sid, pick=None: adapters.Term("herdr", fake.pane_of(term)))
    monkeypatch.setattr(waittab, "run", fake.run)


def test_herdr_tab_moves_to_wait_workspace_and_back(conn, monkeypatch):
    with conn:
        store.set_setting(conn, "lane_tabs", "off")  # 레인을 켜면 빈 대기 workspace 를 안 닫음 (test_lanes)
    fake = FakeHerdr({"w1": ("stoner-running", [("schema", ["T0"]), ("my-work", ["T1"])])}, focused="w9")
    use_herdr(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    assert row(conn)[1:] == ("herdr-move", "T1", "w1", None, "my-work")
    assert fake.calls[-1][-1] == "--no-focus" and "--new-workspace" in fake.calls[-1]
    assert fake.tabs("new1") == [("⏳ my-work", ["T1"])] and fake.ws["new1"]["label"] == "stoner-wait"
    waittab.clear(conn, SID, NOW + 1, event="PostToolUse")  # 보고 있지 않으면 바로 되돌림
    assert fake.tabs("w1") == [("schema", ["T0"]), ("my-work", ["T1"])]
    assert "new1" not in fake.ws and fake.focused == "w9"  # 빈 대기 workspace 는 닫고 화면은 그대로


def test_herdr_auto_tab_label_is_not_pinned(conn, origin_restore, monkeypatch):
    fake = FakeHerdr({"w1": ("stoner-running", [("1 · prod › claude › 작업", ["T0"]), ("2 · prod › claude › 다른", ["T1"])])})
    use_herdr(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    waittab.clear(conn, SID, NOW + 1, event="Stop")
    back = fake.calls[-2] if fake.calls[-1][:2] == ["workspace", "close"] else fake.calls[-1]
    assert "--label" not in back


def test_herdr_split_or_lone_tab_gets_pane_label_instead(conn, monkeypatch):
    fake = FakeHerdr({"w1": ("stoner-running", [("split", ["T0", "T1"]), ("other", ["T2"])])})
    use_herdr(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    waittab.clear(conn, SID, NOW + 1, event="Stop")
    pane = fake.pane_of("T1")
    assert fake.calls == [["pane", "rename", pane, "⏳ 할 일표 작업"], ["pane", "rename", pane, "--clear"]]
    fake2 = FakeHerdr({"w1": ("stoner-idle", [("only", ["T1"])])})
    use_herdr(monkeypatch, fake2)
    waittab.mark(conn, SID, "permission", NOW + 100)
    assert fake2.calls == [["pane", "rename", fake2.pane_of("T1"), "⏳ 할 일표 작업"]]


def test_herdr_tab_user_is_looking_at_is_left_alone(conn, monkeypatch):
    fake = FakeHerdr({"w1": ("stoner-running", [("a", ["T0"]), ("b", ["T1"])])}, focused="w1", active="w1:t1")
    use_herdr(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    assert row(conn)[1] == "none" and fake.calls == []


def test_herdr_answer_goes_to_next_waiting_tab(conn, origin_restore, monkeypatch):
    fake = FakeHerdr({"w1": ("stoner-running", [("a", ["T0"]), ("b", ["T1"])]), "WAIT": ("stoner-wait", [("⏳ x", ["X"])])})
    use_herdr(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    assert fake.tabs("WAIT") == [("⏳ x", ["X"]), ("⏳ b", ["T1"])]
    fake.focused, fake.active = "WAIT", fake.ws["WAIT"]["tabs"][1]["id"]
    waittab.clear(conn, SID, NOW + 1, event="PostToolUse")  # 권한 승인 → 보고 있어도 바로 되돌림
    assert fake.tabs("w1") == [("a", ["T0"]), ("b", ["T1"])] and "--no-focus" in fake.calls[-2]
    assert fake.calls[-1] == ["tab", "focus", "WAIT:t0"] and fake.focused == "WAIT"


def test_orca_terminal_title(conn, monkeypatch):
    calls = []
    monkeypatch.setattr(adapters, "terminal_of", lambda pid, sid, pick=None: adapters.Term("orca", "term_abc"))
    monkeypatch.setattr(waittab, "run", lambda args, timeout=None, env=None: calls.append(args) or "")
    waittab.mark(conn, SID, "permission", NOW)  # Orca 는 기본 안 함 (wait_tab 을 직접 on 으로 켜야 함)
    waittab.clear(conn, SID)
    assert calls == []
    with conn:
        store.set_setting(conn, waittab.ENABLED, "on")
    waittab.mark(conn, SID, "permission", NOW + 100)
    waittab.clear(conn, SID)
    assert calls == [["orca", "terminal", "rename", "--terminal", "term_abc", "--title", "⏳ 할 일표 작업"],
                     ["orca", "terminal", "rename", "--terminal", "term_abc"]]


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
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S0"}, {"id": "S1"}])})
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
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    looked = []
    real = adapters.terminal_of
    monkeypatch.setattr(adapters, "terminal_of", lambda *a, **k: looked.append(a) or real(*a, **k))
    remote.handle_hook("claude", {"session_id": SID, "hook_event_name": "PermissionRequest", "tool_name": "Bash",
                                  "tool_input": {"command": "ls"}, "tool_use_id": "toolu_A"}, NOW)
    assert waittab.waiting(conn, SID) and looked == [] and fake.calls == []
    remote.handle_hook("claude", {"session_id": SID, "hook_event_name": "Notification",
                                  "notification_type": "permission_prompt", "message": "Bash"}, NOW + 0.2)
    assert len(looked) == 1 and "S1" not in titles(fake, "W")
    remote.handle_hook("claude", {"session_id": SID, "hook_event_name": "Notification",
                                  "notification_type": "permission_prompt", "message": "Bash"}, NOW + 0.3)
    assert len(looked) == 1  # 이미 옮김


def test_late_notification_after_answer_is_ignored(conn, monkeypatch):
    """권한을 빨리 답해서 PostToolUse(풂)가 async Notification 보다 먼저 와도 다시 대기로 찍지 않음."""
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW, move=False, tool_use_id="toolu_A")
    waittab.clear(conn, SID, NOW + 1, event="PostToolUse", tool_use_id="toolu_A")
    assert not waittab.mark(conn, SID, "permission", NOW + 2)
    assert not waittab.waiting(conn, SID) and fake.calls == []
    # 새 권한 창(PermissionRequest 가 먼저 옴)은 바로 다시 대기
    waittab.mark(conn, SID, "permission", NOW + 3, move=False, tool_use_id="toolu_B")
    assert waittab.mark(conn, SID, "permission", NOW + 3.1) and waittab.waiting(conn, SID)
    assert "S1" not in titles(fake, "W")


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


def test_failed_restore_is_retried_on_next_hook(conn, origin_restore, monkeypatch):
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    real_run = fake.run
    broken = {"on": True}

    def flaky(args, timeout=None, env=None):
        if broken["on"] and cmux_command(args)[0] == "move-surface":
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
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    monkeypatch.setattr(waittab, "run", lambda args, timeout=None, env=None:
                        None if cmux_command(args)[0] == "move-surface" else fake.run(args, timeout, env))
    for i in range(5):
        waittab.clear(conn, SID, NOW + 1 + i, event="Stop")
    assert conn.execute("SELECT restore_failures FROM session_wait").fetchone() == (waittab.RESTORE_TRIES,)
    assert not conn.execute(f"SELECT 1 FROM session_wait WHERE {waittab.PENDING_SQL}").fetchone()


def test_restore_without_index_when_index_is_gone(conn, origin_restore, monkeypatch):
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S0"}, {"id": "S2"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)  # index 2
    fake.ws["W"]["surfaces"].pop(0)  # 그 사이 탭이 닫혀 index 2 가 범위를 벗어남
    real_run = fake.run

    def strict(args, timeout=None, env=None):
        if cmux_command(args)[0] == "move-surface" and "--index" in args and int(args[args.index("--index") + 1]) > len(fake.ws["W"]["surfaces"]):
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


@pytest.mark.parametrize("after", ["next", "follow"])
def test_cmux_restore_preserves_a_user_switch_after_the_tree_read(conn, monkeypatch, after):
    monkeypatch.setattr(lanes, "restore_workspace", lambda *args: None)
    fake = FakeCmux({
        "W": ("stoner-running", [{"id": "S0"}, {"id": "S1"}]),
        "WAIT": ("stoner-wait", [{"id": "A"}]),
        "OTHER": ("my current work", [{"id": "B"}, {"id": "C"}]),
    })
    use_cmux(monkeypatch, fake)
    with conn:
        store.set_setting(conn, waittab.AFTER, after)
    waittab.mark(conn, SID, "permission", NOW)
    _viewing(fake, "WAIT", "S1")
    read_tree = fake.tree

    def switch_after_snapshot():
        snapshot = read_tree()
        _viewing(fake, "OTHER", "B")
        monkeypatch.setattr(fake, "tree", read_tree)
        return snapshot

    monkeypatch.setattr(fake, "tree", switch_after_snapshot)
    fake.calls.clear()
    tree_reads = fake.tree_reads
    waittab.clear(conn, SID, NOW + 1, event="PostToolUse")
    assert titles(fake, "W") == ["S0", "S1"]
    assert fake.selected == "OTHER"
    assert fake.ws["OTHER"]["surfaces"][0]["selected_in_pane"]
    assert fake.calls == [["move-surface", "--surface", "S1", "--workspace", "W", "--index", "1", "--focus", "false"]]
    assert fake.tree_reads - tree_reads == 1


@pytest.mark.parametrize("reply", ["OK", '{"surface_id":"S1","workspace_id":"WAIT"}'])
def test_restore_checks_tree_when_move_reply_does_not_confirm_destination(conn, origin_restore, monkeypatch, reply):
    fake = FakeCmux({
        "W": ("stoner-running", [{"id": "S0"}, {"id": "S1"}]),
        "WAIT": ("stoner-wait", [{"id": "A"}]),
    })
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)

    def uncertain(args, timeout=None, env=None):
        result = fake.run(args, timeout, env)
        return reply if cmux_command(args)[0] == "move-surface" else result

    monkeypatch.setattr(waittab, "run", uncertain)
    tree_reads = fake.tree_reads
    waittab.clear(conn, SID, NOW + 1, event="PostToolUse")
    assert fake.tree_reads - tree_reads == 2
    assert titles(fake, "W") == ["S0", "S1"]
    assert conn.execute("SELECT restore_failures FROM session_wait").fetchone() == (0,)


@pytest.mark.parametrize("event", ["UserPromptSubmit", "Stop"])
def test_restore_last_waiting_tab_without_requesting_focus(conn, monkeypatch, event):
    with conn:
        store.set_setting(conn, lanes.ENABLED, "off")
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    _viewing(fake, "new1", "S1")
    waittab.clear(conn, SID, NOW + 1, event=event)
    move = [c for c in fake.calls if c[0] == "move-surface"][-1]
    assert _focus(move) == "false" and titles(fake, "W") == ["S0", "S1"]
    assert "new1" not in fake.ws


def test_answered_question_leaves_waiting_tabs_in_order_without_refocusing(conn, origin_restore, monkeypatch):
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S0"}, {"id": "S1"}]),
                     "WAIT": ("stoner-wait", [{"id": "A"}, {"id": "B"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "question", NOW)
    fake.ws["WAIT"]["surfaces"].insert(1, fake.ws["WAIT"]["surfaces"].pop())  # A, S1, B
    _viewing(fake, "WAIT", "S1")
    waittab.clear(conn, SID, NOW + 1, event="PostToolUse")
    move = [c for c in fake.calls if c[0] == "move-surface"][-1]
    assert _focus(move) == "false" and titles(fake, "W") == ["S0", "S1"]
    assert titles(fake, "WAIT") == ["A", "B"]
    assert not any(c[0] == "focus-panel" for c in fake.calls)


def test_restore_to_new_workspace_without_requesting_focus(conn, origin_restore, monkeypatch):
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S0"}, {"id": "S1"}]), "WAIT": ("stoner-wait", [{"id": "A"}])})
    use_cmux(monkeypatch, fake)
    with conn:
        store.set_setting(conn, waittab.AFTER, "follow")
    waittab.mark(conn, SID, "permission", NOW)
    del fake.ws["W"]
    _viewing(fake, "WAIT", "S1")
    fake.calls.clear()
    waittab.clear(conn, SID, NOW + 1, event="UserPromptSubmit")
    assert fake.calls == [["move-tab-to-new-workspace", "--surface", "S1", "--title", "stoner-running", "--focus", "false"]]
    assert titles(fake, "new1") == ["S1"] and fake.selected == "WAIT"


def test_permission_clear_moves_tab_user_is_looking_at_right_away(conn, origin_restore, monkeypatch):
    """권한 승인은 도구가 끝날 때 풀림. 보고 있는 탭도 포커스 전환 없이 바로 되돌림."""
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S0"}, {"id": "S1"}]), "WAIT": ("stoner-wait", [{"id": "A"}])})
    use_cmux(monkeypatch, fake)
    waittab.mark(conn, SID, "permission", NOW)
    _viewing(fake, "WAIT", "S1")
    waittab.clear(conn, SID, NOW + 1, event="PostToolUse")
    move = [c for c in fake.calls if c[0] == "move-surface"][-1]
    assert _focus(move) == "false" and titles(fake, "W") == ["S0", "S1"] and titles(fake, "WAIT") == ["A"]
    assert not any(c[0] == "focus-panel" for c in fake.calls)
    assert conn.execute("SELECT restore_failures FROM session_wait").fetchone() == (0,)


@pytest.mark.parametrize("managed", [True, False])
def test_last_tab_enters_pinned_wait_workspace_only_for_managed_worker(conn, monkeypatch, managed):
    fake = FakeCmux({
        "W": ("stoner-running", [{"id": "S1", "title": "work"}]),
        "WAIT": ("stoner-wait", [{"id": "shell"}]),
        "IDLE": ("stoner-idle", [{"id": "idle-shell"}]),
        "OTHER": ("current work", [{"id": "my-tab", "selected_in_pane": True}]),
    }, selected="OTHER")
    for key in ("W", "WAIT", "IDLE"):
        fake.ws[key]["pinned"] = True
    use_cmux(monkeypatch, fake)
    if managed:
        with conn:
            tabs.record_work(conn, SID, NOW - 100)

    assert waittab.mark(conn, SID, "permission", NOW, tool_use_id="toolu_A")
    assert titles(fake, "WAIT") == (["shell", "S1"] if managed else ["shell"])
    assert len(titles(fake, "W")) == 1
    assert ("S1" not in titles(fake, "W")) == managed
    assert fake.selected == "OTHER"
    if managed:
        assert all(_focus(call) == "false" for call in fake.calls)
    else:
        assert all(call[0] == "rename-tab" for call in fake.calls)


def test_restore_retries_when_cmux_tree_temporarily_omits_wait_workspace(conn, origin_restore, monkeypatch):
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S0"}, {"id": "S1"}]), "WAIT": ("stoner-wait", [{"id": "shell"}])})
    use_cmux(monkeypatch, fake)
    assert waittab.mark(conn, SID, "permission", NOW, tool_use_id="tool_A")
    assert titles(fake, "WAIT") == ["shell", "S1"]
    tree = waittab._tree
    with monkeypatch.context() as patch:
        patch.setattr(waittab, "_tree", lambda exe: [ws for ws in tree(exe) if ws["id"] != "WAIT"])
        hook.handle("claude", {"session_id": SID, "hook_event_name": "PostToolUse", "tool_use_id": "tool_A"}, NOW + 1)
    assert not waittab.waiting(conn, SID)
    assert conn.execute("SELECT restore_failures FROM session_wait").fetchone() == (1,)
    hook.handle("claude", {"session_id": SID, "hook_event_name": "Stop"}, NOW + 2)
    assert titles(fake, "W") == ["S0", "S1"]
    assert conn.execute("SELECT restore_failures FROM session_wait").fetchone() == (0,)


def test_permission_wait_keeps_last_tab_selected_during_spare_creation(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S1"}]), "WAIT": ("stoner-wait", [{"id": "shell"}])})
    fake.ws["W"]["pinned"] = True
    use_cmux(monkeypatch, fake)
    with conn:
        tabs.record_work(conn, SID, NOW - 100)

    def select_during_spare(args, **kwargs):
        result = fake.run(args, **kwargs)
        if args[1] == "new-surface":
            _viewing(fake, "W", "S1")
        return result

    monkeypatch.setattr(waittab, "run", select_during_spare)
    assert waittab.mark(conn, SID, "permission", NOW)
    assert waittab.waiting(conn, SID)
    assert "S1" in titles(fake, "W")
    assert fake.selected == "W"


@pytest.mark.parametrize(("title", "pinned", "dispatcher", "selected"), [
    ("my work", True, False, None),
    ("stoner-running", False, False, None),
    ("stoner-running", True, True, None),
    ("stoner-running", True, False, "W"),
])
def test_last_tab_moves_only_from_background_pinned_worker_lane(conn, monkeypatch, title, pinned, dispatcher, selected):
    from stoner import ingress

    fake = FakeCmux({"W": (title, [{"id": "S1", "title": "work", "selected_in_pane": True}])}, selected=selected)
    fake.ws["W"]["pinned"] = pinned
    use_cmux(monkeypatch, fake)
    with conn:
        tabs.record_work(conn, SID, NOW - 100)
    if dispatcher:
        with conn:
            ingress.assign(conn, SID, NOW)

    assert waittab.mark(conn, SID, "permission", NOW)
    assert titles(fake, "W") == ["S1"]
    assert all(call[0] == "rename-tab" for call in fake.calls)
    assert fake.selected == selected


@pytest.mark.parametrize("spare_fails_once", [False, True])
def test_approval_clear_restores_last_tab_in_pinned_wait_workspace(conn, monkeypatch, spare_fails_once):
    fake = FakeCmux({
        "W": ("stoner-running", [{"id": "running-shell"}, {"id": "S1"}]),
        "WAIT": ("stoner-wait", [{"id": "shell"}]),
        "IDLE": ("stoner-idle", [{"id": "idle-shell"}]),
        "GOAL": ("stoner-goal", [{"id": "goal-shell"}]),
    })
    for key in ("W", "WAIT", "IDLE", "GOAL"):
        fake.ws[key]["pinned"] = True
    use_cmux(monkeypatch, fake)
    assert waittab.mark(conn, SID, "permission", NOW, tool_use_id="toolu_A")
    fake.ws["WAIT"]["surfaces"].pop(0)  # The user closed the spare shell during the approval.
    _viewing(fake, "WAIT", "S1")
    run = fake.run

    def reject_last_surface_move(args, **kwargs):
        if args[1] == "new-surface" and spare_fails_once:
            return None
        if args[1] == "move-surface" and titles(fake, "WAIT") == ["S1"]:
            return None
        return run(args, **kwargs)

    monkeypatch.setattr(waittab, "run", reject_last_surface_move)
    hook.handle("claude", {"session_id": SID, "hook_event_name": "PostToolUse", "tool_use_id": "toolu_A"}, NOW + 1)
    if spare_fails_once:
        assert titles(fake, "WAIT") == ["S1"]
        assert conn.execute("SELECT restore_failures FROM session_wait").fetchone() == (1,)
        spare_fails_once = False
        hook.handle("claude", {"session_id": SID, "hook_event_name": "Stop"}, NOW + 2)
    assert not waittab.waiting(conn, SID) and titles(fake, "IDLE") == ["idle-shell", "S1"]
    assert conn.execute("SELECT restore_failures FROM session_wait").fetchone() == (0,)
    assert fake.ws["WAIT"]["pinned"] and len(titles(fake, "WAIT")) == 1
    assert fake.selected == "WAIT"
    assert all(_focus(call) == "false" for call in fake.calls)


def test_queued_notification_move_does_not_run_after_approval_clears(conn, monkeypatch):
    fake = FakeCmux({"W": ("stoner-running", [{"id": "S0"}, {"id": "S1"}]), "WAIT": ("stoner-wait", [{"id": "A"}])})
    use_cmux(monkeypatch, fake)
    queued = []
    locked = waittab._locked
    monkeypatch.setattr(waittab, "_locked", queued.append)
    waittab.mark(conn, SID, "permission", NOW, tool_use_id="toolu_A")
    monkeypatch.setattr(waittab, "_locked", locked)

    hook.handle("claude", {"session_id": SID, "hook_event_name": "PostToolUse", "tool_use_id": "toolu_A"}, NOW + 1)
    queued[0]()
    assert not waittab.waiting(conn, SID)
    assert titles(fake, "W") == ["S0", "S1"] and fake.calls == []


def test_clear_during_flock_timeout_does_not_strand_late_move(conn, monkeypatch):
    fake = FakeCmux({"ORIGIN": ("stoner-running", [{"id": "S0"}, {"id": "S1"}]),
                     "WAIT": ("stoner-wait", [{"id": "shell"}])})
    use_cmux(monkeypatch, fake)
    lock = waittab._locked

    def terminal(*args, **kwargs):
        # A move holds the lock and stalls in terminal discovery past another hook's deadline.
        with monkeypatch.context() as while_move_paused:
            def busy_flock(*args):
                raise BlockingIOError("other hook still holds the flock")

            while_move_paused.setattr(fcntl, "flock", busy_flock)
            def short_lock(fn, wait=5):
                assert wait == 0.3
                return lock(fn, wait=0)

            while_move_paused.setattr(waittab, "_locked", short_lock)
            hook.handle("claude", {"session_id": SID, "hook_event_name": "PostToolUse",
                                   "tool_use_id": "tool_A"}, NOW + 6)
        return adapters.Term("cmux", "S1")

    monkeypatch.setattr(adapters, "terminal_of", terminal)
    assert waittab.mark(conn, SID, "permission", NOW, tool_use_id="tool_A")
    hook.handle("claude", {"session_id": SID, "hook_event_name": "Stop"}, NOW + 7)
    assert titles(fake, "ORIGIN") == ["S0", "S1"]


@pytest.mark.parametrize("matching_tool", [True, False])
def test_clear_during_move_rpc_restores_after_it_finishes(conn, origin_restore, monkeypatch, matching_tool):
    fake = FakeCmux({"ORIGIN": ("stoner-running", [{"id": "S0"}, {"id": "S1"}]),
                     "WAIT": ("stoner-wait", [{"id": "shell"}])})
    use_cmux(monkeypatch, fake)
    lock = waittab._locked

    def run(args, **kwargs):
        if args[1:6] == ["move-surface", "--surface", "S1", "--workspace", "WAIT"]:
            with monkeypatch.context() as paused:
                paused.setattr(waittab, "_locked", lambda fn, wait=0: lock(fn, wait=0))
                hook.handle("claude", {"session_id": SID, "hook_event_name": "PostToolUse",
                                       "tool_use_id": "tool_A" if matching_tool else "tool_B"}, NOW + 1)
            assert waittab.waiting(conn, SID) is not matching_tool
        return fake.run(args, **kwargs)

    monkeypatch.setattr(waittab, "run", run)
    assert waittab.mark(conn, SID, "permission", NOW, tool_use_id="tool_A")
    if not matching_tool:
        assert titles(fake, "WAIT") == ["shell", "S1"]
        hook.handle("claude", {"session_id": SID, "hook_event_name": "PostToolUse",
                               "tool_use_id": "tool_A"}, NOW + 2)
    assert titles(fake, "ORIGIN") == ["S0", "S1"]
    assert conn.execute("SELECT restore_failures FROM session_wait WHERE session_id = ?", (SID,)).fetchone() == (0,)


def test_ended_session_wait_is_pruned_and_not_shown(conn, monkeypatch):
    from stoner import agents
    with conn:
        tasks.add(conn, "멈춘 일", NOW - 50, owner=SID)
        conn.execute("INSERT INTO session_wait (session_id, since, reason) VALUES (?, ?, 'permission')", (SID, NOW - 40))
        conn.execute("UPDATE agent_session SET pid = 999999 WHERE session_id = ?", (SID,))  # 죽은 프로세스
    row_ = tasks.board(conn, NOW)[0][0]
    assert row_.shown_state == tasks.OWNER_ENDED and row_.owner_ended
    with conn:
        store.reconcile_sessions(conn, agents.LiveSessions({}, {"claude"}), NOW)
    assert conn.execute("SELECT COUNT(*) FROM session_wait").fetchone() == (0,)


def test_busy_tty_defers_restore_and_closes_fd(conn, monkeypatch):
    monkeypatch.setattr(adapters, "terminal_of", lambda pid, sid: None)
    monkeypatch.setattr(waittab, "_tty", lambda pid: "/dev/ttys001")
    closed = []
    with monkeypatch.context() as patch:
        patch.setattr(os, "open", lambda *args: 42)
        patch.setattr(os, "close", closed.append)

        def busy(fd, data):
            raise BlockingIOError(errno.EAGAIN, "busy")

        patch.setattr(os, "write", lambda fd, data: len(data))
        waittab.mark(conn, SID, "permission", NOW)
        patch.setattr(os, "write", busy)
        waittab.clear(conn, SID, NOW + 1, event="Stop")
        assert conn.execute("SELECT restore_failures FROM session_wait").fetchone() == (1,)
        patch.setattr(os, "write", lambda fd, data: len(data))
        waittab.clear(conn, SID, NOW + 2)
    assert conn.execute("SELECT restore_failures FROM session_wait").fetchone() == (0,)
    assert closed == [42, 42, 42]


def test_personal_workspace_keeps_waiting_tab(conn, monkeypatch):
    fake = FakeCmux({"W": ("personal", [{"id": "S0"}, {"id": "S1"}])})
    use_cmux(monkeypatch, fake)
    assert waittab.mark(conn, SID, "permission", NOW)
    assert waittab.waiting(conn, SID)
    assert titles(fake, "W") == ["S0", "S1"]
    assert waittab.clear(conn, SID)
    assert not fake.calls


def test_herdr_private_wait(conn, monkeypatch):
    fake = FakeHerdr({"w": ("personal", [("a", ["T0"]), ("b", ["T1"])])})
    use_herdr(monkeypatch, fake)
    assert waittab.mark(conn, SID, "permission", NOW)
    assert waittab.waiting(conn, SID) and not fake.calls
    assert waittab.clear(conn, SID) and not fake.calls
