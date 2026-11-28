import json
import re
import urllib.parse
from pathlib import Path

import pytest

from stoner import bugreport, incident, store, trail

TEMPLATE = Path(__file__).resolve().parents[1] / ".github/ISSUE_TEMPLATE/bug.yml"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(incident, "_sent", {})
    monkeypatch.setattr(bugreport, "_open", lambda url: None)


@pytest.fixture
def conn():
    c = store.connect()
    yield c
    c.close()


@pytest.fixture
def gh(tmp_path, monkeypatch):
    """PATH 의 가짜 gh: 받은 인자·stdin 을 calls.jsonl 에 남기고, 상황(state.json)에 따라 답함."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    state = tmp_path / "gh-state.json"
    calls = tmp_path / "calls.jsonl"
    state.write_text(json.dumps({"auth": 0, "list": [], "create": 0}))
    script = bin_dir / "gh"
    script.write_text(f"""#!/usr/bin/env python3
import json, sys
state = json.load(open({str(state)!r}))
args = sys.argv[1:]
stdin = sys.stdin.read() if "-" in args else ""
open({str(calls)!r}, "a").write(json.dumps({{"args": args, "stdin": stdin}}) + "\\n")
if args[:2] == ["auth", "status"]:
    sys.exit(state["auth"])
if args[:2] == ["issue", "list"]:
    print(json.dumps(state["list"])); sys.exit(0)
if args[:2] == ["issue", "create"]:
    if state["create"]:
        print("label not found", file=sys.stderr); sys.exit(1)
    print("https://github.com/o/r/issues/12"); sys.exit(0)
if args[:2] == ["issue", "comment"]:
    print("https://github.com/o/r/issues/7#issuecomment-1"); sys.exit(0)
sys.exit(1)
""")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")

    class GH:
        def set(self, **kw):
            s = json.loads(state.read_text())
            s.update(kw)
            state.write_text(json.dumps(s))

        def calls(self):
            return [json.loads(x) for x in calls.read_text().splitlines()] if calls.exists() else []
    return GH()


def answers(monkeypatch, *replies):
    it = iter(replies)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(it))


def test_headings_match_issue_template():
    text = TEMPLATE.read_text()
    ids = re.findall(r"^\s+id: (\w+)$", text, re.M)
    labels = re.findall(r"^\s+label: (.+)$", text, re.M)
    assert list(zip(ids, labels)) == list(bugreport.FIELDS)
    body = bugreport.Draft("t", {"what": "x"}, fp="abc").body()
    assert [h for h in re.findall(r"^### (.+)$", body, re.M)] == [h for _, h in bugreport.FIELDS]
    assert body.endswith("<!-- stoner-bug v1 fp:abc -->")


def test_build_masks_secrets_and_keeps_message_bodies_out(conn):
    with conn:
        store.set_setting(conn, "dispatcher_command", "secret-cmd --key Zq9xWv7")
        store.set_setting(conn, "remote_away_policy", "legacy")
    log = trail.log_path("listen")
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("2026-11-28 10:00 inbound: 사용자가 보낸 비밀 메모 내용\n"
                   "2026-11-28 10:01 manage error: OperationalError: database is locked\n"
                   "Traceback (most recent call last):\n  File \"x.py\", line 1\n"
                   "2026-11-28 10:02 sent reply\n")
    incident.record_exc("hook", RuntimeError("boom with secret-cmd --key Zq9xWv7"))
    d = bugreport.build(conn, "dispatcher 가 멈춤")
    body = d.body()
    assert "Zq9xWv7" not in body and "[가림]" in body
    assert "비밀 메모" not in body and "database is locked" in body and "Traceback" in body
    assert "dispatcher_command" in body  # 설정은 키 이름만
    assert "legacy" in body or "remote_away_policy" in body  # 평범한 낱말 값은 비밀로 보지 않음 (본문이 지워지지 않게)
    assert d.title == "dispatcher 가 멈춤" and d.incidents == 1 and d.fp is None


def test_build_for_incident(conn):
    incident.record_exc("mcp:status", ValueError("bad"))
    fp = incident.summarize()[0].fp
    d = bugreport.build(conn, "", fp[:5])
    assert d.fp == fp and "mcp:status ValueError: bad" in d.title and d.incidents == 1
    with pytest.raises(SystemExit):
        bugreport.build(conn, "", "zzzz")


def test_non_interactive_only_drafts(monkeypatch, capsys, gh):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert bugreport.run("listen 이 느림") == 0
    out = capsys.readouterr().out
    assert "초안:" in out and "터미널이 아니라" in out
    assert gh.calls() == []  # gh 를 부르지도 않음
    drafts = list((store.db_path().parent / "bug-drafts").glob("*.md"))
    assert len(drafts) == 1 and oct(drafts[0].stat().st_mode & 0o777) == "0o600"
    with pytest.raises(SystemExit):
        bugreport.run("   ")


def test_security_goes_private(monkeypatch, capsys, gh):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    assert bugreport.run("guard 우회로 비밀값을 읽을 수 있음") == 2
    assert "SECURITY.md" in capsys.readouterr().out and gh.calls() == []
    answers(monkeypatch, "n")
    assert bugreport.run("guard 우회 같지만 오탐", not_security=True) == 1


def test_confirm_and_create(monkeypatch, capsys, gh):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers(monkeypatch, "y")
    assert bugreport.run("status 가 느림") == 0
    assert "issues/12" in capsys.readouterr().out
    create = [c for c in gh.calls() if c["args"][:2] == ["issue", "create"]][0]
    assert create["args"][create["args"].index("-R") + 1] == "bitg4after/stoner"
    assert "--label" in create["args"] and "### 환경 (Environment)" in create["stdin"]


def test_create_retries_without_label_then_prefilled_url(monkeypatch, capsys, gh, conn):
    with conn:
        store.set_setting(conn, "bug_repo", "me/fork")
    gh.set(create=1)
    opened = []
    monkeypatch.setattr(bugreport, "_open", opened.append)
    d = bugreport.build(conn, "x")
    assert bugreport.file("me/fork", d) == 0
    creates = [c["args"] for c in gh.calls() if c["args"][:2] == ["issue", "create"]]
    assert len(creates) == 2 and "--label" not in creates[1]
    [url] = opened
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert url.startswith("https://github.com/me/fork/issues/new?") and q["template"] == ["bug.yml"] and q["what"] == ["x"]
    assert "label not found" in capsys.readouterr().out


def test_gh_not_logged_in_opens_form(monkeypatch, gh, conn):
    gh.set(auth=1)
    opened = []
    monkeypatch.setattr(bugreport, "_open", opened.append)
    assert bugreport.file("o/r", bugreport.build(conn, "y")) == 0
    assert opened and not [c for c in gh.calls() if c["args"][:2] == ["issue", "create"]]


def test_existing_issue_gets_comment_and_marks_reported(monkeypatch, capsys, gh, conn):
    incident.record_exc("hook", RuntimeError("database is locked"))
    fp = incident.summarize()[0].fp
    gh.set(list=[{"number": 7, "title": "locked", "url": "https://github.com/o/r/issues/7"}])
    answers(monkeypatch, "y")
    assert bugreport.file("o/r", bugreport.build(conn, "", fp)) == 0
    assert "issuecomment" in capsys.readouterr().out
    search = [c["args"] for c in gh.calls() if c["args"][:2] == ["issue", "list"]][0]
    assert f'"fp:{fp}" in:body' in search
    assert incident.summarize()[0].reported == "https://github.com/o/r/issues/7"
    assert "#7" in "\n".join(incident.doctor_lines())


def test_prefilled_url_truncates():
    d = bugreport.Draft("t", {"what": "a", "logs": "x" * 20000, "env": "e"})
    url, cut = bugreport.prefilled_url("o/r", d)
    assert cut and len(url) < bugreport.URL_MAX + 2000


def test_edit_reloads_draft(monkeypatch, gh, tmp_path):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    editor = tmp_path / "ed.sh"
    editor.write_text("#!/bin/sh\nprintf '# 새 제목\\n\\n고친 본문 /Users/someone/x.py\\n' > \"$1\"\n")
    editor.chmod(0o755)
    monkeypatch.setenv("EDITOR", str(editor))
    answers(monkeypatch, "e", "y")
    assert bugreport.run("원래 제목") == 0
    create = [c for c in gh.calls() if c["args"][:2] == ["issue", "create"]][0]
    assert create["args"][create["args"].index("--title") + 1] == "새 제목"
    assert "고친 본문 <path>/x.py" in create["stdin"]


def test_cli_bug_list_and_file(monkeypatch, capsys):
    from stoner import cli
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    monkeypatch.setattr("sys.argv", ["stoner", "bug", "--dry-run", "느림", "문제"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 0 and "제목: 느림 문제" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", ["stoner", "bug", "--list"])
    cli.main()
    assert "사건 없음" in capsys.readouterr().out
