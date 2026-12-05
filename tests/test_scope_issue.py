"""M3 issuing path and reassignment (docs/design/m3.md; review conditions on PR #135).

A scope exists only after a person approves the request card in the run approval chat. The agent can only ask
(`stoner scope request`); listen rechecks the real target right before issuing. Wrong person, chat or a forwarded
code issue nothing. CLI, MCP and the hook socket have no issuing path. A task reassignment (new epoch) stops the match.
"""
import importlib
import inspect
import json
import subprocess
import sys
from pathlib import Path

import pytest

from stoner import cli, guard, scope, store, userrun
from tests.test_operation_request import (  # noqa: F401  (env is a fixture)
    OTHER, OTHER_GROUP, T0, card, code_of, cycle, dm, env, group, requests, type_in,
)
from tests.test_scoped_approval import bash, make_repo

SESSION = "agent-1"


@pytest.fixture(autouse=True)
def _fresh():
    userrun.reset()
    scope.clear()
    yield
    userrun.reset()
    scope.clear()


@pytest.fixture
def repo(env, monkeypatch):
    found = make_repo(env.tmp / "src" / "proj", env.tmp / "remote.git", "one\n")
    monkeypatch.chdir(found.root)
    return found


def ask(monkeypatch, capsys, command, *extra) -> str:
    monkeypatch.setattr(sys, "argv", ["stoner", "scope", "request", command, *extra])
    cli.main()
    return capsys.readouterr().out


def issued(env) -> str | None:
    rows = [r for r in requests(env) if r["kind"] == "scope"]
    ref = rows[-1]["result_ref"] if rows else None
    return ref[len("scope:"):] if ref and ref.startswith("scope:") else None


def wire(env, monkeypatch):
    with env.conn:
        store.set_setting(env.conn, scope.SETTING, "on")
        store.approve_setting(env.conn, scope.SETTING)
    monkeypatch.setattr(scope, "ask_listen", lambda req: scope.reserve(req, env.clock["now"]))


def test_approved_card_issues_the_exact_scope(env, repo, monkeypatch, capsys):
    ask(monkeypatch, capsys, repo.command, "--uses", "2", "--hours", "1")
    cycle(env, T0 + 1)
    shown = card(env)
    assert "refs/heads/feat" in shown and "origin" in shown and str(repo.root) in shown
    type_in(env, group(1, code_of(env)), T0 + 10)
    sid = issued(env)
    assert sid and scope.remaining(sid) == 2
    assert env.conn.execute("SELECT state, actor_ref FROM approval WHERE source_kind = 'scope' AND source_id = ?",
                            (sid,)).fetchone() == ("approved", "telegram:111")
    wire(env, monkeypatch)
    assert json.loads(guard.check(bash(repo.root, repo.command)))["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert scope.remaining(sid) == 1


def test_wrong_person_chat_or_forward_issues_nothing(env, repo, monkeypatch, capsys):
    ask(monkeypatch, capsys, repo.command)
    cycle(env, T0 + 1)
    code = code_of(env)
    type_in(env, group(1, code, author=OTHER), T0 + 10)
    type_in(env, dm(2, code), T0 + 11)
    type_in(env, group(3, code, chat=OTHER_GROUP), T0 + 12)
    type_in(env, group(4, code, forwarded=True), T0 + 13)
    assert issued(env) is None and scope.lines(T0 + 14) == []


def test_declined_or_expired_card_issues_nothing(env, repo, monkeypatch, capsys):
    ask(monkeypatch, capsys, repo.command)
    cycle(env, T0 + 1)
    code = code_of(env)
    type_in(env, group(1, "/run no " + code.split()[-1]), T0 + 10)
    type_in(env, group(2, code), T0 + 11)
    assert issued(env) is None and scope.lines(T0 + 12) == []


def test_target_change_before_approval_issues_nothing(env, repo, monkeypatch, capsys):
    ask(monkeypatch, capsys, repo.command)
    cycle(env, T0 + 1)
    code = code_of(env)
    other = env.tmp / "elsewhere.git"
    subprocess.run(["git", "init", "--bare", "-q", str(other)], check=True)
    subprocess.run(["git", "config", "remote.origin.pushurl", str(other)], cwd=repo.root, check=True)
    type_in(env, group(1, code), T0 + 10)
    assert issued(env) is None and scope.lines(T0 + 11) == []
    assert [r["state"] for r in requests(env)] == ["revoked"]


@pytest.mark.parametrize("command", [
    "git push origin HEAD:refs/heads/feat",
    "git push --force origin HEAD:refs/heads/feat",
    "git push --force-with-lease=refs/heads/feat:{old} origin HEAD:refs/heads/feat && echo x",
])
def test_unscopable_command_is_refused_at_request(env, repo, monkeypatch, capsys, command):
    with pytest.raises(SystemExit):
        ask(monkeypatch, capsys, command.format(old=repo.old))
    assert requests(env) == []


def test_revoke_and_off_from_the_run_chat(env, repo, monkeypatch, capsys):
    ask(monkeypatch, capsys, repo.command)
    cycle(env, T0 + 1)
    type_in(env, group(1, code_of(env)), T0 + 10)
    sid = issued(env)
    type_in(env, group(2, f"/run revoke {sid}"), T0 + 20)
    req = scope.request_of(SESSION, str(repo.root), repo.command)
    assert scope.reserve(req, T0 + 21) is None
    assert env.conn.execute("SELECT state FROM approval WHERE source_id = ?", (sid,)).fetchone() == ("revoked",)


def test_reassignment_stops_the_match(env, repo):
    with env.conn:
        env.conn.execute("INSERT INTO assignment (task_id, epoch, session_id, assigned_at) VALUES (7, 1, ?, ?)",
                         (SESSION, T0))
    req = scope.request_of(SESSION, str(repo.root), repo.command)
    assert req.target.epoch == "7:1"
    sid = scope.issue(env.conn, req.target, uses=3, until=T0 + 3600, by="telegram:111", now=T0)
    with env.conn:  # the dispatcher hands task 7 to another session (epoch 2)
        env.conn.execute("UPDATE assignment SET ended_at = ?, reason = 'reassigned' WHERE task_id = 7", (T0 + 5,))
        env.conn.execute("INSERT INTO assignment (task_id, epoch, session_id, assigned_at) VALUES (7, 2, 'agent-2', ?)",
                         (T0 + 5,))
    after = scope.request_of(SESSION, str(repo.root), repo.command)
    assert after is not None and after.target.epoch is None
    assert scope.reserve(after, T0 + 10) is None and scope.remaining(sid) == 3


def test_scope_card_is_an_operation_row_in_the_m2c_ledger_and_display_only(env, repo, monkeypatch, capsys):
    """Review #142 ②: main's S9 dual-write projects the scope card as an `operation` item (M2c). The issued scope's
    mirror is source kind `scope`, outside KINDS and the shadow comparison. Neither row grants anything."""
    from stoner import approval
    ask(monkeypatch, capsys, repo.command)
    cycle(env, T0 + 1)
    assert approval.SCOPE not in approval.KINDS
    rows = env.conn.execute("SELECT source_kind, subject FROM approval").fetchall()
    assert [(k, s.split(":")[0]) for k, s in rows] == [(approval.OPERATION, "scope")]
    with env.conn:  # an agent forging the card's ledger row to approved issues nothing
        env.conn.execute("UPDATE approval SET state = 'approved' WHERE source_kind = ?", (approval.OPERATION,))
    wire(env, monkeypatch)
    assert guard.check(bash(repo.root, repo.command)) is None and issued(env) is None
    type_in(env, group(1, code_of(env)), T0 + 10)
    sid = issued(env)
    assert sid and env.conn.execute("SELECT count(*) FROM approval WHERE source_kind = 'scope'").fetchone() == (1,)
    assert all(m["source_kind"] != approval.SCOPE for m in approval.mismatches(env.conn, T0 + 11))


def test_no_issuing_path_outside_the_approved_card():
    """Only oprequest's approved card calls scope.issue; the socket handler, CLI, MCP and native hook cannot."""
    root = Path(importlib.import_module("stoner").__file__).parent
    callers = sorted(p.name for p in root.rglob("*.py") if "scope.issue(" in p.read_text(encoding="utf-8"))
    assert callers == ["oprequest.py"]
    assert "issue(" not in inspect.getsource(scope._handle) + inspect.getsource(scope._serve_one)
    assert "issue" not in inspect.getsource(scope._call)
    hook_rs = root.parents[1] / "native" / "src" / "bin" / "hook.rs"
    if hook_rs.exists():
        assert "scope.sock" not in hook_rs.read_text(encoding="utf-8")
