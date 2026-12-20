import json
import time
from pathlib import Path

import pytest

from stoner import adapters, gc, store, worktree_tabs
from stoner.classify import AUTO, Verdict
from stoner.git_scan import Worktree
from stoner.snapshot import Row, Snapshot

WT = Path("/r/APP-1-x")
OTHER = Path("/r/APP-2-y")


def herdr_pane(pane_id, cwd="/r/prod", sid=None, status="idle", agent="claude"):
    return {"workspace_id": "w", "pane_id": pane_id, "cwd": cwd, "foreground_cwd": cwd, "agent": agent, "agent_status": status,
            "agent_session": {"value": sid} if sid else {}, "terminal_title_stripped": f"t-{pane_id}"}


class Fake:
    """herdr·cmux·ps·lsof 응답을 흉내 내고, 닫기 호출을 기록."""

    def __init__(self, panes=(), fg=None, surfaces=(), tty_procs=None, cwds=None, current=None, screens=None):
        self.panes, self.fg, self.surfaces = list(panes), fg or {}, list(surfaces)
        self.screens = screens or {}
        self.fg_info = {}  # pane → process_info 통째 (fg 대신)
        self.ttys = {}     # pid → tty (`ps -o tty= -p`). 없으면 지금 이 탭(ttys999)
        self.in_herdr = set()  # HERDR_ENV=1 로 도는 pid (`ps eww`)
        self.workspaces = None
        self.tty_procs, self.cwds, self.current = tty_procs or {}, cwds or {}, current
        self.closed = []

    def __call__(self, args, timeout=60, env=None, check=True, errors=None):
        if args[:3] == ["herdr", "workspace", "list"]:
            return json.dumps({"result": {"workspaces": [{"workspace_id": "w", "label": getattr(self, "label", "stoner-idle")}]}})
        if args[:3] == ["herdr", "pane", "list"]:
            return json.dumps({"result": {"panes": self.panes}})
        if args[:3] == ["herdr", "pane", "current"]:
            return json.dumps({"result": {"pane": {"pane_id": self.current}}})
        if args[:3] == ["herdr", "pane", "process-info"]:
            pane = args[-1]
            if pane in self.fg_info:
                return json.dumps({"result": {"process_info": self.fg_info[pane]}})
            procs = [{"name": n, "pid": i + 100} for i, n in enumerate(self.fg.get(pane, ["zsh"]))]
            return json.dumps({"result": {"process_info": {"foreground_processes": procs, "shell_pid": 1}}})
        if "read-screen" in args:
            return self.screens.get(args[args.index("--surface") + 1], "")
        if args[:3] == ["herdr", "pane", "close"] or "close-surface" in args:
            self.closed.append(args[args.index("--surface") + 1] if "close-surface" in args else args[-1])
            return ""
        if "close-workspace" in args:
            assert "--force" in args  # 프로세스가 돌면 cmux 가 확인을 요구함
            self.closed.append(args[args.index("--workspace") + 1])
            return ""
        if args[-1] == "--all":  # cmux tree. workspaces 를 주면 그대로, 아니면 surfaces 를 workspace 하나에
            workspaces = self.workspaces or [{"id": "WS1", "title": "stoner-idle", "panes": [{"surfaces": self.surfaces}]}]
            return json.dumps({"windows": [{"id": "W1", "workspaces": workspaces}]})
        if args[:2] == ["ps", "-t"]:
            return "\n".join(f"{pid} {pgid} {stat} {name}" for pid, pgid, stat, name in self.tty_procs.get(args[2], []))
        if args[:2] == ["ps", "eww"]:
            return f"claude HERDR_ENV={int(int(args[-1]) in self.in_herdr)}\n"
        if args[:2] == ["ps", "-o"]:
            return self.ttys.get(int(args[-1]), "ttys999") + "\n"
        if args[0] == "lsof":
            pids = args[-1].split(",")
            return "\n".join(f"p{p}\nn{self.cwds[int(p)]}" for p in pids if int(p) in self.cwds)
        return None


@pytest.fixture
def fake(monkeypatch):
    f = Fake()
    monkeypatch.setattr(worktree_tabs, "run", f)
    monkeypatch.delenv("HERDR_ENV", raising=False)
    return f


@pytest.fixture
def cmux(monkeypatch):
    monkeypatch.setattr(adapters, "cmux_cli", lambda: "/bin/cmux")


def add_session(sid, pid, worked: dict[Path, float], ask_state=None, ended=True, surface=None):
    conn = store.connect()
    with conn:
        conn.execute("INSERT INTO agent_session (session_id, agent, pid, started_at, last_seen_at, ended_at, cmux_surface) "
                     "VALUES (?, 'claude', ?, 0, 0, ?, ?)", (sid, pid, 1 if ended else None, surface))
        for path, at in worked.items():
            conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, worked_at) "
                         "VALUES (?, ?, 0, 0, ?)", (sid, str(path), at))
        if ask_state:
            conn.execute("INSERT INTO remote_ask (token, session_id, kind, summary, state, created_at) "
                         "VALUES ('tk', ?, 'permission', 's', ?, ?)", (sid, ask_state, time.time()))
    conn.close()


def by_id(found):
    return {t.id: t for t in found}


def test_herdr_matches_by_cwd_and_by_last_worked_session(fake):
    add_session("s-done", 11, {WT: 200, OTHER: 100})     # 마지막 작업이 WT → 붙은 세션
    add_session("s-moved", 12, {WT: 100, OTHER: 200})    # WT 뒤에 다른 작업으로 넘어감 → 대상 아님
    fake.panes = [herdr_pane("p1", cwd=str(WT / "sub")), herdr_pane("p2", sid="s-done"),
                  herdr_pane("p3", sid="s-moved"), herdr_pane("p4")]
    fake.fg = {"p2": ["claude"]}
    found = by_id(worktree_tabs.find([WT]))
    assert set(found) == {"p1", "p2"}
    assert found["p1"].skip is None and found["p2"].skip is None
    assert found["p2"].worktree == WT


def test_herdr_skips_running_working_asking_and_self(fake, monkeypatch):
    add_session("s-ask", 11, {WT: 1}, ask_state="sent")
    add_session("s-work", 12, {WT: 1})
    monkeypatch.setenv("HERDR_ENV", "1")
    fake.current = "p-me"
    fake.panes = [herdr_pane("p-run", cwd=str(WT)), herdr_pane("p-ask", sid="s-ask"),
                  herdr_pane("p-work", sid="s-work", status="working"),
                  herdr_pane("p-blocked", cwd=str(WT), status="blocked"), herdr_pane("p-me", cwd=str(WT))]
    fake.fg = {"p-run": ["npm"]}
    found = by_id(worktree_tabs.find([WT]))
    assert "npm" in found["p-run"].skip
    assert found["p-ask"].skip == found["p-blocked"].skip == "권한 요청·입력 대기 중"
    assert found["p-work"].skip == "에이전트 작업 중"
    assert found["p-me"].skip == "지금 이 탭"


def test_herdr_idle_agent_of_unrelated_cwd_match_is_kept(fake):
    """cwd 만 맞고 세션 기록이 없는 탭에서 도는 에이전트는 끝났다고 볼 근거가 없어 남김."""
    fake.panes = [herdr_pane("p1", cwd=str(WT))]
    fake.fg = {"p1": ["claude"]}
    assert "claude" in worktree_tabs.find([WT])[0].skip


def test_cmux_matches_by_tty_cwd_and_session_pid(fake, cmux):
    add_session("s-done", 21, {WT: 5})
    fake.surfaces = [{"id": "S1", "tty": "ttys001", "title": "a"}, {"id": "S2", "tty": "ttys002", "title": "b"},
                     {"id": "S3", "tty": "ttys003", "title": "c"}, {"id": "S4", "tty": None, "title": "d"}]
    fake.tty_procs = {"ttys001": [(10, 10, "Ss+", "-zsh")],
                      "ttys002": [(20, 20, "Ss", "-zsh"), (21, 21, "S+", "claude")],
                      "ttys003": [(30, 30, "Ss+", "-zsh")]}
    fake.cwds = {10: str(WT), 20: "/r/prod", 21: "/r/prod", 30: "/r/prod"}
    found = by_id(worktree_tabs.find([WT]))
    assert set(found) == {"S1", "S2"}
    assert found["S1"].skip is None and found["S2"].skip is None


def test_cmux_skips_running_process_and_self(fake, cmux, monkeypatch):
    fake.surfaces = [{"id": "S1", "tty": "ttys001"}, {"id": "S9", "tty": "ttys999"}]
    fake.tty_procs = {"ttys001": [(10, 10, "Ss", "-zsh"), (11, 11, "S+", "python")], "ttys999": [(90, 90, "Ss+", "zsh")]}
    fake.cwds = {10: str(WT), 11: str(WT), 90: str(WT)}
    found = by_id(worktree_tabs.find([WT]))
    assert found["S1"].skip == "실행 중: python"
    assert found["S9"].skip == "지금 이 탭"


def test_live_idle_session_tab_is_kept_even_if_its_last_worktree_goes(fake, cmux):
    """상위 폴더(/r)에서 떠서 worktree 를 오가는 살아 있는 세션(쉬는 dispatcher 등)은 마지막 작업 worktree 가 지워져도 탭을 남김."""
    add_session("s-live-h", 11, {WT: 5}, ended=False)
    add_session("s-live-c", 21, {WT: 5}, ended=False)
    fake.panes = [herdr_pane("p1", cwd="/r", sid="s-live-h", status="idle")]
    fake.fg = {"p1": ["claude"]}
    fake.surfaces = [{"id": "S1", "tty": "ttys001"}]
    fake.tty_procs = {"ttys001": [(20, 20, "Ss", "-zsh"), (21, 21, "S+", "claude")]}
    fake.cwds = {20: "/r", 21: "/r"}
    found = by_id(worktree_tabs.find([WT]))
    assert found["p1"].skip == found["S1"].skip == "살아 있는 세션 (끝난 뒤 닫음)"


def test_herdr_pane_of_a_continued_session_is_kept_while_the_new_session_lives(fake):
    """이어진 세션은 옛 ID 에 ended_at 이 찍히지만 herdr 는 pane 을 옛 ID 로 기억할 수 있음 → 이어진 세션이 살아 있으면 남김."""
    add_session("s-old", 11, {WT: 5})
    add_session("s-new", 12, {}, ended=False)
    conn = store.connect()
    with conn:
        conn.execute("UPDATE agent_session SET continued_in = 's-new' WHERE session_id = 's-old'")
    conn.close()
    fake.panes = [herdr_pane("p1", cwd="/r", sid="s-old", status="idle")]
    fake.fg = {"p1": ["claude"]}
    assert worktree_tabs.find([WT])[0].skip == "살아 있는 세션 (끝난 뒤 닫음)"


def test_cmux_ended_session_tab_is_kept_while_screen_shows_work_or_draft(fake, cmux):
    add_session("s-a", 21, {WT: 5})
    add_session("s-b", 31, {WT: 5})
    add_session("s-c", 41, {WT: 5})
    fake.surfaces = [{"id": f"S{n}", "tty": f"ttys00{n}"} for n in (2, 3, 4)]
    fake.tty_procs = {"ttys002": [(21, 21, "S+", "claude")], "ttys003": [(31, 31, "S+", "claude")], "ttys004": [(41, 41, "S+", "claude")]}
    fake.cwds = {21: "/r", 31: "/r", 41: "/r"}
    fake.screens = {"S2": "✻ Thinking… (esc to interrupt)", "S3": "❯ 이거 보내려던 글", "S4": "❯ \n  ? for shortcuts"}
    found = by_id(worktree_tabs.find([WT]))
    assert found["S2"].skip == "에이전트 작업 중"
    assert found["S3"].skip == "입력창에 보내지 않은 글"
    assert found["S4"].skip is None


def test_herdr_agent_leading_foreground_group_with_mcp_children_is_closed(fake):
    """claude 의 MCP 자식(uv·python·stoner-mcp)은 claude 와 같은 앞 그룹. claude 는 name 이 버전, argv0 이 claude."""
    add_session("s-done", 11, {WT: 1})
    fake.panes = [herdr_pane("p1", sid="s-done"), herdr_pane("p2", cwd=str(WT))]
    claude = {"pid": 50, "name": "2.1.323", "argv0": "claude"}
    kids = [{"pid": 51, "name": "uv", "argv0": "uv"}, {"pid": 52, "name": "stoner-mcp", "argv0": "stoner-mcp"}]
    info = {"foreground_process_group_id": 50, "foreground_processes": [*kids, claude]}
    fake.fg_info = {"p1": info, "p2": info}
    found = by_id(worktree_tabs.find([WT]))
    assert found["p1"].skip is None
    assert found["p2"].skip  # 세션 기록 없이 cwd 만 맞는 탭은 그대로 남김


def test_cmux_tab_without_tty_found_by_recorded_surface(fake, cmux):
    """--command 로 띄운 탭은 cmux tree 에 tty 가 없음 → 기록된 surface 의 세션 프로세스 tty 로 찾음.
    MCP 자식은 claude 와 같은 프로세스 그룹이라 남길 사유가 아님."""
    add_session("s-done", 21, {WT: 5}, surface="S1")
    add_session("s-other", 31, {OTHER: 5}, surface="S2")
    fake.surfaces = [{"id": "S1", "tty": None, "title": "a"}, {"id": "S2", "tty": None, "title": "b"}]
    fake.ttys = {21: "ttys021", 31: "ttys031"}
    fake.tty_procs = {"ttys021": [(20, 20, "Ss", "/usr/bin/login"), (21, 21, "S+", "claude"),
                                  (22, 21, "S+", "uv"), (23, 21, "S+", "stoner-mcp")],
                      "ttys031": [(31, 31, "S+", "claude")]}
    found = by_id(worktree_tabs.find([WT]))
    assert set(found) == {"S1"}
    assert found["S1"].skip is None and found["S1"].worktree == WT


def test_cmux_recorded_surface_with_tty_is_not_trusted(fake, cmux):
    """herdr 안 세션은 바깥 herdr 탭 surface 가 기록됨. tty 있는 탭에 기록값을 쓰면 herdr 전체를 닫게 되므로 안 씀."""
    add_session("s-in-herdr", 21, {WT: 5}, surface="S-herdr")
    fake.surfaces = [{"id": "S-herdr", "tty": "ttys000", "title": "herdr"}]
    fake.tty_procs = {"ttys000": [(1, 1, "Ss", "-zsh"), (2, 2, "S+", "herdr")]}
    fake.cwds = {1: "/r/prod", 2: "/r/prod"}
    assert worktree_tabs.find([WT]) == []


def test_cmux_tab_without_tty_not_trusted_for_session_inside_herdr(fake, cmux):
    """herdr 를 --command 로 띄운 탭(tty 없음)이 안쪽 세션에 기록돼 있어도, 그 탭을 닫으면 herdr 전체가 닫히므로 안 씀."""
    add_session("s-in-herdr", 21, {WT: 5}, surface="S-herdr")
    fake.surfaces = [{"id": "S-herdr", "tty": None, "title": "herdr"}]
    fake.ttys = {21: "ttys021"}
    fake.in_herdr = {21}
    fake.tty_procs = {"ttys021": [(21, 21, "S+", "claude")]}
    assert worktree_tabs.find([WT]) == []


def test_cmux_other_foreground_group_still_kept(fake, cmux):
    add_session("s-done", 21, {WT: 5}, surface="S1")
    fake.surfaces = [{"id": "S1", "tty": None}]
    fake.ttys = {21: "ttys021"}
    fake.tty_procs = {"ttys021": [(21, 21, "S", "claude"), (40, 40, "S+", "python")]}
    assert worktree_tabs.find([WT])[0].skip == "실행 중: python"


def test_cmux_close_last_surface_closes_its_workspace(fake, cmux):
    """workspace 의 마지막 탭은 close-surface 가 거절함 → workspace 를 닫음. 탭이 더 있으면 그 탭만."""
    fake.workspaces = [{"id": "WS-one", "title": "stoner-idle", "panes": [{"surfaces": [{"id": "S1"}]}]},
                       {"id": "WS-two", "title": "stoner-idle", "panes": [{"surfaces": [{"id": "S2"}]}, {"surfaces": [{"id": "S3"}]}]}]
    assert worktree_tabs.close(worktree_tabs.Tab("cmux", "S1", "", WT, None))[0]
    assert worktree_tabs.close(worktree_tabs.Tab("cmux", "S2", "", WT, None))[0]
    assert fake.closed == ["WS-one", "S2"]
    assert worktree_tabs._cmux_close_args("cmux", "S2") == [
        "close-surface", "--force", "--surface", "S2", "--workspace", "WS-two", "--window", "W1"]


def test_nothing_without_herdr_or_cmux(fake):
    assert worktree_tabs.find([WT]) == []
    assert worktree_tabs.find([]) == []


def snap_with(path: Path) -> Snapshot:
    row = Row(Worktree("app", path, "feature/APP-1", "abc"), [], None, None, Verdict(AUTO, ["티켓 완료"]))
    return Snapshot(root=Path("/r"), rows=[row], running=[], session_live={}, jira_ok=True, pr_ok=True,
                    pr_failed=[], now=time.time())


def test_clean_dry_run_lists_tabs_without_closing(fake, capsys):
    fake.panes = [herdr_pane("p1", cwd=str(WT)), herdr_pane("p2", cwd=str(WT))]
    fake.fg = {"p2": ["vim"]}
    gc.run(snap_with(WT), apply=False, interactive=False, root=Path("/r"))
    out = capsys.readouterr().out
    assert "[터미널 탭] 2건" in out and "p1" in out and "남김: 실행 중: vim" in out
    assert fake.closed == []


def test_clean_apply_closes_only_tabs_of_removed_worktrees(fake, monkeypatch, capsys):
    monkeypatch.setattr(gc, "remove", lambda row: (True, ""))
    monkeypatch.setattr(gc, "_record", lambda *a: None)
    fake.panes = [herdr_pane("p1", cwd=str(WT)), herdr_pane("p2", cwd=str(WT)), herdr_pane("p3", cwd=str(OTHER))]
    fake.fg = {"p2": ["vim"]}
    gc.run(snap_with(WT), apply=True, interactive=False, root=Path("/r"))
    assert fake.closed == ["p1"]
    assert "결과: 닫음 1 · 남김 1" in capsys.readouterr().out


def test_clean_apply_keeps_tabs_when_removal_failed(fake, monkeypatch):
    monkeypatch.setattr(gc, "remove", lambda row: (False, "삭제 직전 확인: 로컬 변경/ignored 파일 생김"))
    fake.panes = [herdr_pane("p1", cwd=str(WT))]
    gc.run(snap_with(WT), apply=True, interactive=False, root=Path("/r"))
    assert fake.closed == []


def test_orca_terminal_found_by_handle_tty_and_closed_with_remote_close(fake, monkeypatch):
    """Orca 는 tty 를 안 알려 줘서 ORCA_TERMINAL_HANDLE 을 가진 프로세스 중 맨 위(터미널이 띄운 셸)의 tty 로 찾음.
    worktreePath·cwd·마지막 작업 세션으로 붙은 탭을 고르고, 판정은 cmux 와 같음 (앞 프로세스·화면)."""
    from stoner import remote
    add_session("s-done", 21, {WT: 5})
    terms = [{"handle": "term_a", "worktreePath": str(WT), "title": "a"},
             {"handle": "term_b", "worktreePath": "/r", "title": "b"},
             {"handle": "term_c", "worktreePath": "/r", "title": "c"},
             {"handle": "term_d", "worktreePath": str(WT), "title": "d"},
             {"handle": "term_e", "worktreePath": str(WT), "title": "e"}]   # tty 모름 → 안 건드림
    ps = ["10 1 ttys001 /bin/zsh ORCA_TERMINAL_HANDLE=term_a",
          "20 1 ttys002 /bin/zsh ORCA_TERMINAL_HANDLE=term_b",
          "21 20 ttys002 claude ORCA_TERMINAL_HANDLE=term_b",
          "30 1 ttys003 /bin/zsh ORCA_TERMINAL_HANDLE=term_c",
          "40 1 ttys004 /bin/zsh ORCA_TERMINAL_HANDLE=term_d",
          "41 40 ttys004 python ORCA_TERMINAL_HANDLE=term_d",
          "50 21 ttys009 node ORCA_TERMINAL_HANDLE=term_b"]                    # 물려받은 다른 tty 의 자식
    base = Fake.__call__

    def call(self, args, timeout=60, env=None, check=True, errors=None):
        if args[:3] == ["orca", "terminal", "list"]:
            return json.dumps({"result": {"terminals": terms}})
        if args[:2] == ["ps", "-A"]:
            return "\n".join(ps)
        return base(self, args, timeout, env, check)
    monkeypatch.setattr(Fake, "__call__", call)
    fake.tty_procs = {"ttys001": [(10, 10, "Ss+", "-zsh")], "ttys002": [(20, 20, "Ss", "-zsh"), (21, 21, "S+", "claude")],
                      "ttys003": [(30, 30, "Ss+", "-zsh")], "ttys004": [(40, 40, "Ss", "-zsh"), (41, 41, "S+", "python")]}
    fake.cwds = {10: "/r", 20: "/r", 21: "/r", 30: "/r", 40: "/r", 41: "/r"}
    screens = {"term_b": "❯ \n  ? for shortcuts"}
    monkeypatch.setattr(remote, "_screen", lambda term: screens.get(term.id, ""))
    found = by_id(worktree_tabs.find([WT]))
    assert set(found) == {"term_a", "term_b", "term_d"}
    assert found["term_a"].skip is None and found["term_b"].skip is None and found["term_a"].kind == "orca"
    assert found["term_d"].skip == "실행 중: python"
    screens["term_b"] = "✻ Thinking… (esc to interrupt)"
    assert by_id(worktree_tabs.find([WT]))["term_b"].skip == "에이전트 작업 중"
    closed = []
    monkeypatch.setattr(remote, "close", lambda term: closed.append(term) or True)
    assert worktree_tabs.close(found["term_a"]) == (True, "")
    assert closed == [adapters.Term("orca", "term_a")]


def test_find_all_lists_every_agent_tab_without_live_skip(fake, cmux):
    """clean --ai: worktree 와 상관없이 에이전트 세션이 도는 탭 전부. 살아 있는 세션도 넣고(닫을지는 tabjudge), 세션 없는 탭은 뺌."""
    add_session("s-live", 11, {WT: 5}, ended=False)
    add_session("s-nowt", 21, {}, ended=False)  # worktree 기록 없이 시작 폴더에서만 일한 세션
    fake.panes = [herdr_pane("p-live", sid="s-live"), herdr_pane("p-shell", cwd="/r/prod"),
                  herdr_pane("p-work", sid="s-live", status="working")]
    fake.fg = {"p-live": ["claude"]}
    fake.surfaces = [{"id": "S1", "tty": "ttys001"}, {"id": "S2", "tty": "ttys002"}]
    fake.tty_procs = {"ttys001": [(20, 20, "Ss", "-zsh"), (21, 21, "S+", "claude")], "ttys002": [(30, 30, "Ss+", "-zsh")]}
    fake.cwds = {20: "/elsewhere", 21: "/elsewhere", 30: "/elsewhere"}
    found = by_id(worktree_tabs.find_all())
    assert set(found) == {"p-live", "p-work", "S1"}
    assert found["p-live"].skip is None and found["p-live"].session == "s-live"
    assert found["p-work"].skip == "에이전트 작업 중"
    assert found["S1"].skip is None and found["S1"].session == "s-nowt"


@pytest.mark.parametrize("title,pinned", [("personal", False), (None, False), ("stoner-idle", True)])
def test_cleanup_rechecks_workspace_before_closing(fake, cmux, title, pinned):
    fake.workspaces = [{"id": "WS", "title": title, "pinned": pinned,
                        "panes": [{"surfaces": [{"id": "S", "tty": "ttys001"}]}]}]
    fake.tty_procs["ttys001"] = [(10, 10, "Ss+", "-zsh")]
    fake.cwds[10] = str(WT)
    if not pinned:
        assert not worktree_tabs.find([WT])
    assert not worktree_tabs.close(worktree_tabs.Tab("cmux", "S", "", WT, None))[0]
    assert not fake.closed


def test_cmux_close_reports_cli_error(cmux, monkeypatch):
    import subprocess
    monkeypatch.setattr(worktree_tabs, "_cmux_close_args", lambda *args: ["close-surface"])
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 1, "", "confirmation_required"))
    ok, msg = worktree_tabs.close(worktree_tabs.Tab("cmux", "S", "", WT, None))
    assert not ok and "confirmation_required" in msg


@pytest.mark.parametrize("label", ["personal", "stoner-work", None])
def test_herdr_private_cleanup_and_close(fake, label):
    add_session("done", 21, {WT: 5})
    fake.panes = [herdr_pane("p", sid="done")]
    tab = worktree_tabs.find_all()[0]
    fake.label = label
    assert not worktree_tabs.find([WT])
    assert not worktree_tabs.find_all()
    assert not worktree_tabs.close(tab)[0]
    assert not fake.closed


def test_herdr_custom_workspace_and_missing_metadata(fake):
    from stoner import lanes
    conn = store.connect()
    with conn:
        store.set_setting(conn, lanes.IDLE_WS, "custom")
    conn.close()
    fake.panes = [herdr_pane("p", cwd=str(WT))]
    assert not worktree_tabs.find([WT])
    fake.label = "custom"
    assert worktree_tabs.find([WT])[0].id == "p"
    del fake.panes[0]["workspace_id"]
    assert not worktree_tabs.find([WT])
