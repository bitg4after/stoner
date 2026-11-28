import json
import re
import time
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


# ---------------------------------------------------------------- 리뷰 반영 (PR #3)

def test_setting_keys_allowlist_hides_dynamic_names(conn):
    with conn:
        for k in ("prod_guess.acme-secret-app", "prod_guess.acme-billing", "net_spend@eip155:1:0x1bc4aaaa0eb0",
                  "account_status_at", "dispatcher_command"):
            store.set_setting(conn, k, "1")
    env = bugreport.environment(conn)
    line = next(x for x in env.splitlines() if x.startswith("- setting keys"))
    assert "dispatcher_command" in line and "prod_guess.* (2)" in line and "net_spend.* (1)" in line
    assert "other (" in line
    for leak in ("acme", "0x1bc4", "account_status_at"):
        assert leak not in line


def test_user_words_masked_company_repo_and_custom(conn, monkeypatch, tmp_path):
    home = Path.home()
    with conn:
        conn.execute("INSERT INTO agent_session (session_id, agent, pid, started_at, last_seen_at) VALUES ('s','claude',1,1,1)")
        conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at) VALUES (?,?,1,1)",
                     ("s", str(home / "work/acmecorp-api-DP-1")))
        store.set_setting(conn, "prod_guess.zebra-portal", "x")
        store.set_setting(conn, "bug_mask_words", "Globex, Initech")
    monkeypatch.setattr(bugreport, "_git", lambda *a: "me@acmecorp.co.kr" if a[:2] == ("config", "user.email") else None)
    text = ("clone https://github.com/acmecorp/zebra-portal failed for AcmeCorp and globex "
            "with token ghp_" + "a" * 36 + " in acmecorp-api-DP-1; initech too; claude ok")
    d = bugreport.build(conn, text)
    body = d.body()
    for leak in ("acmecorp", "AcmeCorp", "zebra-portal", "globex", "initech", "ghp_"):
        assert leak.lower() not in body.lower(), leak
    assert "claude ok" in body  # 일반 낱말은 남김
    assert "github.com/<name>/<name>" in body


def test_user_words_skip_target_repo_and_tmp(conn):
    with conn:
        conn.execute("INSERT INTO agent_session (session_id, agent, pid, started_at, last_seen_at) VALUES ('s','claude',1,1,1)")
        conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at) VALUES (?,?,1,1)",
                     ("s", "/private/tmp/scratch-thing"))
    words = bugreport.mask_words(conn, "bitg4after/stoner")
    assert "scratch-thing" not in words and "bitg4after" not in words and "stoner" not in words


def test_body_and_repo_shown_before_confirm(monkeypatch, capsys, gh):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers(monkeypatch, "n")
    assert bugreport.run("느림 문제") == 1
    out = capsys.readouterr().out
    shown = out.index("### 환경 (Environment)")
    assert out.index("올릴 곳: https://github.com/bitg4after/stoner") < shown < out.index("취소함")


def test_logs_markup_intact_and_lines_picked_strictly(conn):
    log = trail.log_path("listen")
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("2026-11-28 10:00:00 ⚠️ 설정 변경: run_chat (a → b) failed: no\n"
                   "2026-11-28 10:00:01 🔔 세션 '비밀 프로젝트 작업' 응답 없음 — error 가능\n"
                   "2026-11-28 10:00:02 받기 실패: telegram getUpdates: TimeoutError\n"
                   "2026-11-28 10:00:03 manage error: OperationalError: database is locked\n"
                   "2026-11-28 10:00:04 사용자 글 " + "가" * 50 + " 한참 뒤에 error: 라는 말이 나옴\n")
    hook = trail.log_path("hook-errors")
    hook.write_text("--- x\nTraceback (most recent call last):\n  File \"/Users/q/z.py\", line 1\nValueError: x\n")
    text, n = bugreport.logs()
    body = incident.scrub(text)
    assert "<details><summary>hook-errors.log</summary>" in body and "</details>" in body and "<<path>" not in body
    assert "받기 실패" in body and "database is locked" in body
    assert "설정 변경" not in body and "비밀 프로젝트" not in body and "한참 뒤에" not in body


def test_drafts_pruned(conn, monkeypatch):
    monkeypatch.setattr(bugreport, "DRAFT_KEEP", 3)
    d = bugreport.Draft("t", {"what": "x"})
    now = time.time()
    for i in range(6):
        bugreport.save(d, now + i)
    assert len(list((store.db_path().parent / "bug-drafts").glob("*.md"))) <= 4  # 남긴 3개 + 방금 만든 것


def test_prefilled_url_warns_about_history(monkeypatch, capsys, gh, conn):
    gh.set(auth=1)
    bugreport.file("o/r", bugreport.build(conn, "y"))
    assert "브라우저 기록" in capsys.readouterr().out


@pytest.mark.parametrize("cmd, asked", [
    ('stoner bug "x"', True),
    ('echo y | script -q /dev/null stoner bug "x"', True),
    ("stoner bug --incident abc", True),
    ('stoner bug --dry-run "x"', False),
    ("stoner bug --list", False),
    ("stoner bug -v", False),
    ("stoner bug --clear abc", False),
    # 설명 글 속 옵션 모양 글자로는 확인을 피하지 못함 (재리뷰 N1)
    ('stoner bug "x --dry-run"', True),
    ('stoner bug "see -v output"', True),
    ('echo y | script -q /dev/null stoner bug "foo --list"', True),
    ("stoner bug -- --dry-run", True),
    ("stoner bug 'unclosed --dry-run", True),
    ('stoner bug --dry-run "x" ; stoner bug "y"', True),
    ('uv run python -m stoner.entry bug "x"', True),
    ("stoner bug --dry-run=1 x", False),
    # 줄바꿈은 셸에서 명령 끝 — 다음 줄의 옵션 글자로 피하지 못함 (재리뷰 2 R1)
    ("stoner bug x\n--dry-run", True),
    ("script -q /dev/null stoner bug x\n-v", True),
    ("stoner bug x\r\n--list", True),
    # '\'+줄바꿈은 이어지는 줄 → 같은 명령의 실제 옵션
    ("stoner bug x \\\n--dry-run", False),
    # 따옴표 안 줄바꿈은 설명 글
    ('stoner bug "x\n--dry-run"', True),
    ("stoner bug --dry-run x\nstoner bug y", True),
])
def test_guard_asks_before_filing(cmd, asked):
    from stoner import guard
    reason = guard.self_protect("Bash", {"command": cmd}, "/tmp")
    assert bool(reason and "GitHub" in reason) == asked, reason


# ---------------------------------------------------------------- 채널 /bug · 버튼 · MCP bug_draft

from tests.test_ingress import OWNER, ButtonChannel, ingest, msg, press  # noqa: E402


@pytest.fixture
def chconn(monkeypatch):
    from stoner import hook
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    c = store.connect()
    with c:
        store.set_setting(c, "telegram_allowed_users", OWNER)
    yield c
    c.close()


def flush(conn, ch):
    """listen 관리 루프와 같은 경로(작업 스레드)로 처리하고 끝날 때까지 기다림."""
    from stoner import ingress
    ingress.bug_flush(conn, ch, time.time(), log=lambda *_: None)
    bugreport.wait()


def test_channel_bug_draft_view_and_file(chconn, gh):
    ch = ButtonChannel()
    ingest(chconn, ch, msg(1, "/bug listen 이 자꾸 멈춤"))
    assert ch.sent[-1][1] == "초안 만드는 중…" and not ch.buttons  # route 안에서는 요청만 남김
    flush(chconn, ch)
    thread, text, buttons = ch.buttons[-1]
    assert thread == "55" and "제목: listen 이 자꾸 멈춤" in text
    draft_id = buttons[0][0][1].split(":")[2]
    assert [b[1] for b in buttons[0]] == [f"bg:f:{draft_id}", f"bg:v:{draft_id}", f"bg:x:{draft_id}"]
    ingest(chconn, ch, press(2, f"bg:v:{draft_id}", ch.exts[-1]))
    flush(chconn, ch)
    assert "### 환경 (Environment)" in ch.sent[-1][1]
    ingest(chconn, ch, press(3, f"bg:f:{draft_id}", ch.exts[-1]))
    assert ch.toasts[-1] == "올리는 중…"
    ingest(chconn, ch, press(4, f"bg:f:{draft_id}", ch.exts[-1]))  # 두 번 눌러도 한 번만
    assert ch.toasts[-1] == "이미 처리됨"
    flush(chconn, ch)
    assert ch.sent[-1][1] == "🐞 이슈 등록: https://github.com/o/r/issues/12"
    assert len([c for c in gh.calls() if c["args"][:2] == ["issue", "create"]]) == 1


def test_channel_bug_pick_incident_and_existing_issue(chconn, gh):
    incident.record_exc("hook", RuntimeError("database is locked"))
    fp = incident.summarize()[0].fp
    ch = ButtonChannel()
    ingest(chconn, ch, msg(1, "/bug"))
    _, text, rows = ch.buttons[-1]
    assert "제보할 사건" in text and rows[0][0][1] == f"bg:i:{fp}"
    ingest(chconn, ch, press(2, f"bg:i:{fp}", ch.exts[-1]))  # /bug 답의 버튼도 stoner 가 올린 것으로 기록됨
    flush(chconn, ch)
    draft_id = ch.buttons[-1][2][0][0][1].split(":")[2]
    gh.set(list=[{"number": 7, "title": "locked", "url": "https://github.com/o/r/issues/7"}])
    ingest(chconn, ch, press(3, f"bg:f:{draft_id}", ch.exts[-1]))
    flush(chconn, ch)
    # 같은 사건 이슈가 있으면 묻지 않고 댓글을 달지 않음 — [댓글] 버튼으로 물음 (재리뷰 N2)
    _, text, rows = ch.buttons[-1]
    assert "이미 있음: #7" in text and rows[0][0][1] == f"bg:c:{draft_id}"
    assert not [c for c in gh.calls() if c["args"][:2] in (["issue", "create"], ["issue", "comment"])]
    ingest(chconn, ch, press(4, f"bg:c:{draft_id}", ch.exts[-1]))
    flush(chconn, ch)
    assert "기존 이슈에 댓글" in ch.sent[-1][1]
    assert len([c for c in gh.calls() if c["args"][:2] == ["issue", "comment"]]) == 1
    assert not [c for c in gh.calls() if c["args"][:2] == ["issue", "create"]]
    ingest(chconn, ch, press(5, f"bg:c:{draft_id}", ch.exts[-1]))
    assert ch.toasts[-1] == "이미 처리됨"


def test_channel_bug_cancel_security_and_foreign_buttons(chconn, gh):
    ch = ButtonChannel()
    ingest(chconn, ch, msg(1, "/bug 토큰 유출 같음"))
    assert "SECURITY.md" in ch.sent[-1][1] and not list(bugreport._queue().glob("*.json"))
    ingest(chconn, ch, msg(2, "/bug 느림"))
    flush(chconn, ch)
    draft_id = ch.buttons[-1][2][0][0][1].split(":")[2]
    ingest(chconn, ch, press(3, f"bg:x:{draft_id}", ch.exts[-1]))
    assert ch.toasts[-1] == "🐞 제보 취소함"
    ingest(chconn, ch, press(4, f"bg:f:{draft_id}", ch.exts[-1]))
    assert ch.toasts[-1] == "이미 처리됨"
    ingest(chconn, ch, press(5, "bg:f:../../etc/passwd", ch.exts[-1]))
    assert ch.toasts[-1] == "초안 없음"
    ingest(chconn, ch, press(6, f"bg:f:{draft_id}", "55:99999"))  # stoner 가 올리지 않은 글의 버튼
    assert ch.toasts[-1] == "stoner 가 올린 버튼이 아님"
    assert gh.calls() == []


def test_gh_failure_in_channel_gives_prefilled_link(chconn, gh):
    gh.set(auth=1)
    ch = ButtonChannel()
    ingest(chconn, ch, msg(1, "/bug 느림"))
    flush(chconn, ch)
    draft_id = ch.buttons[-1][2][0][0][1].split(":")[2]
    ingest(chconn, ch, press(2, f"bg:f:{draft_id}", ch.exts[-1]))
    flush(chconn, ch)
    assert "gh 로그인 안 됨" in ch.sent[-1][1] and "issues/new?template=bug.yml" in ch.sent[-1][1]


def test_mcp_bug_draft_goes_to_default_thread_with_rate_limit(chconn, gh):
    from stoner import mcp_server
    with chconn:
        store.set_setting(chconn, "telegram_chat", "55")
    ch = ButtonChannel()
    call = lambda body: mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",  # noqa: E731
                                           "params": {"name": "bug_draft", "arguments": {"description": body,
                                                                                         "session": "abcdef123456"}}})
    for i in range(bugreport.AGENT_PER_HOUR + 1):
        assert "사용자만" in call(f"inbox 가 느림 {i}")["result"]["content"][0]["text"]
        flush(chconn, ch)
    assert len(ch.buttons) == bugreport.AGENT_PER_HOUR  # 넘친 것은 알림 안 함
    assert "에이전트가 만든 초안: abcdef12" in ch.buttons[0][1]
    assert gh.calls() == []  # 에이전트는 올리지 못함
    assert "SECURITY.md" in call("guard bypass 발견")["result"]["content"][0]["text"]


def test_incident_notify_new_only_when_on(chconn, monkeypatch):
    monkeypatch.setattr(bugreport, "_seen_mtime", {})
    with chconn:
        store.set_setting(chconn, "telegram_chat", "55")
    ch = ButtonChannel()
    incident.record_exc("hook", RuntimeError("old one"))
    flush(chconn, ch)
    assert not ch.buttons  # 기본 끔
    with chconn:
        store.set_setting(chconn, bugreport.NOTIFY, "new")
    flush(chconn, ch)
    assert not ch.buttons  # 처음 켠 회차: 이미 있던 사건은 기억만
    incident.record_exc("mcp:inbox", ValueError("new one"))
    flush(chconn, ch)
    [(thread, text, rows)] = ch.buttons
    assert "new one" in text and rows[0][0][1].startswith("bg:i:")
    flush(chconn, ch)  # 파일이 안 바뀌면 다시 안 읽음, 같은 지문은 다시 안 알림
    assert len(ch.buttons) == 1
    ingest(chconn, ch, press(9, rows[0][0][1], ch.exts[-1]))
    assert ch.toasts[-1] == "초안 만드는 중…"


def test_summary_shows_target_repo_and_bug_repo_is_watched(chconn, gh):
    from stoner import ingress
    assert "bug_repo" in ingress.WATCHED_SETTINGS
    with chconn:
        store.set_setting(chconn, "bug_repo", "someone/else")
    ch = ButtonChannel()
    ingest(chconn, ch, msg(1, "/bug 느림"))
    flush(chconn, ch)
    assert "올릴 곳: someone/else" in ch.buttons[-1][1]



# ---------------------------------------------------------------- 재리뷰 반영 (N2·N3·H2)

def test_channel_draft_shows_body_and_agent_description(chconn, gh):
    from stoner import mcp_server
    with chconn:
        store.set_setting(chconn, "telegram_chat", "55")
    ch = ButtonChannel()
    mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "bug_draft", "arguments": {"description": "에이전트가 쓴 문장 Q7", "session": "abcdef123456"}}})
    flush(chconn, ch)
    text = ch.buttons[-1][1]
    assert "에이전트가 쓴 설명 (그대로 올라감):\n에이전트가 쓴 문장 Q7" in text
    assert "### 환경 (Environment)" in text and "올릴 곳: bitg4after/stoner" in text


def test_flush_does_not_block_manage_loop(chconn, gh, monkeypatch):
    from stoner import ingress
    started = []

    def slow_submit(rep, d, confirm):
        started.append(1)
        time.sleep(1.5)
        return "created", "https://github.com/o/r/issues/1"
    monkeypatch.setattr(bugreport, "submit", slow_submit)
    ch = ButtonChannel()
    ingest(chconn, ch, msg(1, "/bug 느림"))
    flush(chconn, ch)
    draft_id = ch.buttons[-1][2][0][0][1].split(":")[2]
    ingest(chconn, ch, press(2, f"bg:f:{draft_id}", ch.exts[-1]))
    t0 = time.monotonic()
    ingress.bug_flush(chconn, ch, time.time(), log=lambda *_: None)
    ingress.bug_flush(chconn, ch, time.time(), log=lambda *_: None)  # 작업 중이면 스레드를 또 띄우지 않음
    assert time.monotonic() - t0 < 0.5
    bugreport.wait()
    assert started == [1] and "issues/1" in ch.sent[-1][1]


def test_mask_words_from_git_remote_and_commit_email(conn, tmp_path, monkeypatch):
    import subprocess
    repo_dir = tmp_path / "checkout"
    repo_dir.mkdir()
    for args in (["init", "-q"], ["remote", "add", "origin", "git@github.com:fakecorp/zeta-svc.git"],
                 ["config", "user.email", "dev@fakecorp.io"]):
        subprocess.run(["git", "-C", str(repo_dir), *args], check=True)
    monkeypatch.setattr(bugreport, "_identity_cache", {})
    with conn:
        conn.execute("INSERT INTO agent_session (session_id, agent, pid, started_at, last_seen_at) VALUES ('s','claude',1,1,1)")
        conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at) VALUES (?,?,1,1)",
                     ("s", str(repo_dir)))
    words = bugreport.mask_words(conn, "bitg4after/stoner")
    assert {"fakecorp", "zeta-svc", "zeta"} <= set(words)
    out = bugreport.mask("see https://github.com/fakecorp/zeta-svc and zeta-web at FakeCorp", (), words)
    assert "fakecorp" not in out.lower() and "zeta" not in out.lower()
