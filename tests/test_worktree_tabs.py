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
    return {"pane_id": pane_id, "cwd": cwd, "foreground_cwd": cwd, "agent": agent, "agent_status": status,
            "agent_session": {"value": sid} if sid else {}, "terminal_title_stripped": f"t-{pane_id}"}


class Fake:
    """herdr·cmux·ps·lsof 응답을 흉내 내고, 닫기 호출을 기록."""

    def __init__(self, panes=(), fg=None, surfaces=(), tty_procs=None, cwds=None, current=None, screens=None):
        self.panes, self.fg, self.surfaces = list(panes), fg or {}, list(surfaces)
        self.screens = screens or {}
        self.tty_procs, self.cwds, self.current = tty_procs or {}, cwds or {}, current
        self.closed = []

    def __call__(self, args, timeout=60, env=None, check=True):
        if args[:3] == ["herdr", "pane", "list"]:
            return json.dumps({"result": {"panes": self.panes}})
        if args[:3] == ["herdr", "pane", "current"]:
            return json.dumps({"result": {"pane": {"pane_id": self.current}}})
        if args[:3] == ["herdr", "pane", "process-info"]:
            pane = args[-1]
            procs = [{"name": n, "pid": i + 100} for i, n in enumerate(self.fg.get(pane, ["zsh"]))]
            return json.dumps({"result": {"process_info": {"foreground_processes": procs, "shell_pid": 1}}})
        if "read-screen" in args:
            return self.screens.get(args[args.index("--surface") + 1], "")
        if args[:3] == ["herdr", "pane", "close"] or "close-surface" in args:
            self.closed.append(args[-1])
            return ""
        if args[-1] == "--all":  # cmux tree
            return json.dumps({"windows": [{"workspaces": [{"panes": [{"surfaces": self.surfaces}]}]}]})
        if args[:2] == ["ps", "-t"]:
            return "\n".join(f"{pid} {stat} {name}" for pid, stat, name in self.tty_procs.get(args[2], []))
        if args[:2] == ["ps", "-o"]:
            return "ttys999\n"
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


def add_session(sid, pid, worked: dict[Path, float], ask_state=None, ended=True):
    conn = store.connect()
    with conn:
        conn.execute("INSERT INTO agent_session (session_id, agent, pid, started_at, last_seen_at, ended_at) "
                     "VALUES (?, 'claude', ?, 0, 0, ?)", (sid, pid, 1 if ended else None))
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
    fake.tty_procs = {"ttys001": [(10, "Ss+", "-zsh")],
                      "ttys002": [(20, "Ss", "-zsh"), (21, "S+", "claude")],
                      "ttys003": [(30, "Ss+", "-zsh")]}
    fake.cwds = {10: str(WT), 20: "/r/prod", 21: "/r/prod", 30: "/r/prod"}
    found = by_id(worktree_tabs.find([WT]))
    assert set(found) == {"S1", "S2"}
    assert found["S1"].skip is None and found["S2"].skip is None


def test_cmux_skips_running_process_and_self(fake, cmux, monkeypatch):
    fake.surfaces = [{"id": "S1", "tty": "ttys001"}, {"id": "S9", "tty": "ttys999"}]
    fake.tty_procs = {"ttys001": [(10, "Ss", "-zsh"), (11, "S+", "python")], "ttys999": [(90, "Ss+", "zsh")]}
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
    fake.tty_procs = {"ttys001": [(20, "Ss", "-zsh"), (21, "S+", "claude")]}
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
    fake.tty_procs = {"ttys002": [(21, "S+", "claude")], "ttys003": [(31, "S+", "claude")], "ttys004": [(41, "S+", "claude")]}
    fake.cwds = {21: "/r", 31: "/r", 41: "/r"}
    fake.screens = {"S2": "✻ Thinking… (esc to interrupt)", "S3": "❯ 이거 보내려던 글", "S4": "❯ \n  ? for shortcuts"}
    found = by_id(worktree_tabs.find([WT]))
    assert found["S2"].skip == "에이전트 작업 중"
    assert found["S3"].skip == "입력창에 보내지 않은 글"
    assert found["S4"].skip is None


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
