import json
import time
from pathlib import Path

import pytest

from stoner import incident, store


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(incident, "_sent", {})


@pytest.fixture
def conn():
    c = store.connect()
    yield c
    c.close()


def lines() -> list[dict]:
    p = incident.path()
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def boom(msg: str):
    def inner():
        raise RuntimeError(msg)
    try:
        inner()
    except RuntimeError:
        incident.record_exc("hook")


def test_record_exc_writes_scrubbed_line():
    home = str(Path.home())
    boom(f"could not open {home}/work/secret-repo/DP-123/x.py for user@example.com")
    [rec] = lines()
    assert rec["kind"] == "error" and rec["where"] == "hook" and rec["type"] == "RuntimeError"
    assert rec["frame"].endswith(":inner")
    for leak in (home, "secret-repo", "DP-123", "user@example.com"):
        assert leak not in rec["msg"] and leak not in rec["trace"]
    assert "<path>/x.py" in rec["msg"] and "<email>" in rec["msg"]
    assert oct(incident.path().stat().st_mode & 0o777) == "0o600"


def test_same_cause_same_fingerprint_and_throttle(monkeypatch):
    boom("database is locked after 120 ms at /tmp/a/b.db")
    boom("database is locked after 999 ms at /var/x/c.db")  # 숫자·경로만 다름 → 같은 지문 → 60초 안이라 안 씀
    assert len(lines()) == 1
    monkeypatch.setattr(incident, "_sent", {})
    boom("database is locked after 5 ms at /q/d.db")
    recs = lines()
    assert len(recs) == 2 and incident.fingerprint(recs[0]) == incident.fingerprint(recs[1])
    boom("no such table: foo")
    assert len({incident.fingerprint(r) for r in lines()}) == 2


def test_scrub_cases():
    s = incident.scrub
    assert "[토큰 가림]" in s("token 123456789:AAbbCCddEEffGGhhIIjjKKllMMnnOOppQQ")
    assert s("wallet 0x" + "ab" * 20) == "wallet 0xabab…abab"
    assert s("chat_id=-1001234567890 ok") == "chat_id=<id> ok"
    assert s("ticket HP-42 and UTF-8") == "ticket <ticket> and UTF-8"
    assert s("session 0f3a9c1d-1111-2222-3333-444455556666") == "session 0f3a…"
    assert s("key=supersecretvalue!", secrets=("supersecretvalue!",)) == "key=[가림]"
    pkg = Path(incident.__file__).resolve().parent
    assert s(f'File "{pkg}/guard.py", line 1') == 'File "stoner/guard.py", line 1'
    assert s("https://api.example.com/v1/x") == "https://api.example.com/v1/x"  # URL 경로는 경로로 보지 않음
    once = s("/Users/zz/proj/a.py")
    assert s(once) == once  # 두 번 가려도 같음 (읽을 때 다시 가림)


SECRET, COMMIT = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "e4ac9093a1b2c3d4e5f60718293a4b5c6d7e8f90"


@pytest.mark.parametrize("text", [
    "The AWS secret access key is {}.", "AWS 비밀 키는 {}입니다", "AKIAIOSFODNN7EXAMPLE {}", "AKIAIOSFODNN7EXAMPLE:{}", "key AKIAIOSFODNN7EXAMPLE\nsecret {}",
    "I put {} there. It is the secret access key of the build.", "aws_secret_access_key={}", "액세스 키 {}"])
def test_an_aws_secret_is_hidden_beside_its_name(text):
    from stoner import shellmask
    for shown in (incident.scrub_credentials(text.format(SECRET)), shellmask.hide(text.format(SECRET)).text, shellmask.hide_data(text.format(SECRET)).text):
        assert SECRET not in shown and SECRET[20:] not in shown and "[가림]" in shown
    assert incident.scrub_credentials(incident.scrub_credentials(text.format(SECRET))) == incident.scrub_credentials(text.format(SECRET))


@pytest.mark.parametrize("text", [
    f"The aws secret key page is merged as {COMMIT}.", f"AKIA keys are gone since {COMMIT}", f"git show {COMMIT.upper()} # aws secret", f"commit {COMMIT}",
    f"{SECRET} is a sample without a name", f"aws secret page: {SECRET}{SECRET}", f"aws secret page: src/{SECRET}", "aws secret page: src/components/board/cards/Stopped/index"])
def test_a_commit_and_other_long_words_are_not_taken_for_an_aws_secret(text):
    from stoner import shellmask
    assert incident.aws_secrets(text) == [] and incident.scrub_credentials(text) == text and shellmask.hide(text).text == text


def test_an_aws_secret_in_another_command_than_its_key_id_is_hidden():
    from stoner import shellmask
    shown = shellmask.hide(f"export A=AKIAIOSFODNN7EXAMPLE; ./deploy {SECRET} && git show {COMMIT}")
    assert SECRET not in shown.text and "AKIA" not in shown.text and COMMIT in shown.text and "./deploy" in shown.text


def test_slow_floor_threshold_and_setting(conn):
    assert not incident.check_slow("hook", 150)           # 바닥 아래: 설정도 안 읽음
    assert not incident.check_slow("hook", 700)           # 기본 800ms 아래
    assert incident.check_slow("hook", 900, {"PostToolUse": 900})
    [rec] = lines()
    assert rec["kind"] == "slow" and rec["ms"] == 900 and rec["limit"] == 800 and rec["stage"] == "PostToolUse"
    with conn:
        store.set_setting(conn, "incident_slow_hook_ms", "0")
    assert not incident.check_slow("hook", 5000)          # 0 = 끔
    with conn:
        store.set_setting(conn, "incident_slow_mcp_ms", "250")
    assert incident.check_slow("mcp:inbox", 300)
    assert not incident.check_slow("unknown-path", 99999)


def test_timer_stages(conn, monkeypatch):
    clock = iter([0.0, 1.0, 7.0, 7.0])
    monkeypatch.setattr(incident.time, "monotonic", lambda: next(clock))
    with incident.Timer("listen-manage", conn) as tm:
        tm.stage("manage")
        tm.stage("watch")
        tm.timings["proc_cmux"] = 5100
    [rec] = lines()
    assert rec["stage"] == "watch" and rec["ms"] == 7000 and "manage=1000 watch=6000" == rec["msg"]
    assert rec["timings_ms"] == {"proc_cmux": 5100}
    assert "proc_cmux=5100" in incident.list_text(verbose=True)


def test_rotation(monkeypatch):
    monkeypatch.setattr(incident, "MAX_BYTES", 300)
    for i in range(6):
        monkeypatch.setattr(incident, "_sent", {})
        boom(f"err kind {chr(97 + i)}")
    assert incident.path().with_name("incidents.jsonl.1").exists()
    assert len(incident.read()) >= 2  # 돌린 파일도 읽음


def test_summarize_clear_and_recur(monkeypatch):
    now = time.time()
    for i in range(3):
        monkeypatch.setattr(incident, "_sent", {})
        incident.record_exc("hook", RuntimeError("database is locked"), now=now - 100 + i)
    old = {"ts": now - 30 * 86400, "kind": "error", "where": "x", "msg": "old"}
    rust = {"ts": now - 50, "kind": "hook-fail", "where": "hook-rs", "msg": "sqlite busy: database is locked"}
    with incident.path().open("a") as f:
        f.write(json.dumps(old) + "\n" + json.dumps(rust) + "\nnot json\n")
    groups = incident.summarize(now=now)
    assert [g.count for g in groups] == [1, 3]  # 7일 밖은 빠지고, 최근 것이 먼저
    fp = groups[1].fp
    assert incident.clear(fp[:6], now=now)
    assert [g.where for g in incident.summarize(now=now)] == ["hook-rs"]
    monkeypatch.setattr(incident, "_sent", {})
    incident.record_exc("hook", RuntimeError("database is locked"), now=now + 1)
    g = next(g for g in incident.summarize(now=now + 2) if g.fp == fp)
    assert g.count == 1 and g.recurred
    assert not incident.clear("zzzz")


def test_doctor_lines_and_cli(capsys, monkeypatch):
    assert incident.doctor_lines() == []
    boom("kaboom")
    out = "\n".join(incident.doctor_lines())
    assert "[최근 사건 · 7일]" in out and "kaboom" in out and "stoner bug --clear" in out
    from stoner import cli
    monkeypatch.setattr("sys.argv", ["stoner", "bug", "-v"])
    cli.main()
    out = capsys.readouterr().out
    assert "RuntimeError: kaboom" in out and "1회" in out
    fp = incident.summarize()[0].fp
    monkeypatch.setattr("sys.argv", ["stoner", "bug", "--clear", fp])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 0 and incident.summarize() == []


def test_doctor_english(monkeypatch):
    monkeypatch.setenv("STONER_LANG", "en")
    boom("kaboom")
    out = "\n".join(incident.doctor_lines())
    assert "[recent incidents · 7 days]" in out and "1x" in out


def test_hook_main_records_exception(monkeypatch, capsys):
    from stoner import hook
    monkeypatch.setattr(hook, "handle", lambda *a: (_ for _ in ()).throw(ValueError("bad payload")))
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("{}"))
    with pytest.raises(SystemExit):
        hook.main("claude")
    [rec] = lines()
    assert rec["where"] == "hook" and rec["type"] == "ValueError"
    assert (store.db_path().parent / "hook-errors.log").exists()  # 기존 로그도 그대로


def test_hook_main_records_slow(monkeypatch):
    from stoner import hook
    clock = iter([0.0, 1.0])
    monkeypatch.setattr(hook.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(hook, "handle", lambda *a: None)
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO('{"hook_event_name": "Stop"}'))
    with pytest.raises(SystemExit):
        hook.main("claude")
    [rec] = lines()
    assert rec["kind"] == "slow" and rec["where"] == "hook" and rec["stage"] == "Stop"
    assert set(rec["timings_ms"]) == {"thread_cpu", "read_payload"}


def test_mcp_tool_error_recorded(monkeypatch):
    from stoner import mcp_server
    monkeypatch.setattr(mcp_server, "call", lambda name, args: 1 / 0)
    resp = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "inbox"}})
    assert resp["result"]["isError"]
    [rec] = lines()
    assert rec["where"] == "mcp:inbox" and rec["type"] == "ZeroDivisionError"


def test_cli_uncaught_exception_recorded(monkeypatch):
    from stoner import entry, report
    monkeypatch.setattr("sys.argv", ["stoner", "status"])
    monkeypatch.setattr(report, "cli_status", lambda: (_ for _ in ()).throw(KeyError("x")))
    with pytest.raises(KeyError):
        entry.main()
    [rec] = lines()
    assert rec["where"] == "cli:status"


def test_config_lists_incident_keys(capsys, monkeypatch):
    from stoner import cli
    monkeypatch.setattr("sys.argv", ["stoner", "config"])
    cli.main()
    assert "incident_slow_hook_ms" in capsys.readouterr().out


def test_mcp_bad_params_still_tool_error_and_status_works():
    from stoner import mcp_server
    resp = mcp_server.handle({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": [1]})
    assert resp["result"]["isError"]  # 예전처럼 도구 오류로 돌려줌 (서버가 죽지 않음)
    resp = mcp_server.handle({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "status"}})
    assert not resp["result"]["isError"]  # call() 안 지역 변수 report 가 모듈을 가려 늘 실패하던 문제


@pytest.mark.parametrize("raw, leak, want", [
    ("token ghp_" + "a" * 36, "ghp_", "[토큰 가림]"),
    ("github_pat_11ABC_" + "x" * 40, "github_pat_", "[토큰 가림]"),
    ("key sk-ant-api03-" + "Z" * 40, "sk-ant", "[토큰 가림]"),
    ("key sk-proj-" + "q" * 30, "sk-proj", "[토큰 가림]"),
    ("aws AKIAABCDEFGHIJKLMNOP", "AKIA", "[토큰 가림]"),
    ("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abcdefghijkl", "eyJ", "[가림]"),
    ("db password=hunter2xyz", "hunter2", "password=[가림]"),
    ("aws_secret_access_key = wJalrXUtnFEMI/K7MDENG", "wJalr", "[가림]"),
    ("open file:/Users/zz/PycharmProjects/acme-api/x.db", "acme-api", "file:<path>/x.db"),
    ("open /Users/x/My Documents/acmecorp/x.py failed", "acmecorp", "<path>/x.py failed"),
    ('File "/Users/x/My Docs/proj/y.py", line 3', "My Docs", 'File "<path>/y.py", line 3'),
    ("at PycharmProjects/acme-core/src/a.py", "acme-core", "<path>/a.py"),
    ("chat -1001234567890 down", "1001234567890", "chat <chat> down"),
])
def test_scrub_more_shapes(raw, leak, want):
    out = incident.scrub(raw)
    assert leak not in out and want in out


def test_scrub_keeps_markup_urls_and_stoner_paths():
    s = incident.scrub
    assert s("<details><summary>hook-errors.log</summary>\n</details>") == \
        "<details><summary>hook-errors.log</summary>\n</details>"
    assert s("https://github.com/a/b/c/d") == "https://github.com/a/b/c/d"
    assert s("stoner/channels/__init__.py") == "stoner/channels/__init__.py"


def _writer(db, n, tag):
    import os as _os
    _os.environ["STONER_DB"] = db
    from stoner import incident as inc
    inc.MAX_BYTES = 2000
    for i in range(n):
        inc._append({"ts": time.time(), "kind": "error", "where": tag, "msg": f"{tag}-{i}-" + "x" * 50})


def test_concurrent_rotation_loses_nothing_beyond_two_files():
    """여러 프로세스가 동시에 쓰고 돌려도 줄이 섞이지 않고, 돌린 직후 .1 을 또 덮어 막 쓴 줄을 잃지 않음."""
    import multiprocessing as mp
    import os as _os
    db = _os.environ["STONER_DB"]
    ctx = mp.get_context("spawn")
    procs = [ctx.Process(target=_writer, args=(db, 15, f"p{k}")) for k in range(4)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(30)
    recs = []
    for f in (incident.path().with_name("incidents.jsonl.1"), incident.path()):
        for line in f.read_text().splitlines():
            recs.append(json.loads(line))  # 깨진 줄(섞인 줄)이 있으면 여기서 실패
    total = sum(f.stat().st_size for f in (incident.path(), incident.path().with_name("incidents.jsonl.1")))
    assert total <= 2 * 2000 + 200
    last = sorted(recs, key=lambda r: r["ts"])[-1]
    assert last["msg"].endswith("x" * 50)


def test_sent_is_capped(monkeypatch):
    monkeypatch.setattr(incident, "SENT_MAX", 5)
    now = 1000.0
    for i in range(20):
        incident._throttled({"kind": "error", "where": f"w{i}", "msg": "m"}, now + i * 100)
    assert len(incident._sent) <= 6


def test_trace_kept_once_per_day_per_fingerprint(monkeypatch):
    now = time.time()
    for i in range(3):
        monkeypatch.setattr(incident, "_sent", {})
        incident.record_exc("hook", RuntimeError("same"), now=now + i)
    recs = lines()
    assert [bool(r.get("trace")) for r in recs] == [True, False, False]
    [g] = incident.summarize(now=now + 5)
    assert g.count == 3 and "RuntimeError: same" in g.trace
    monkeypatch.setattr(incident, "_sent", {})
    incident.record_exc("hook", RuntimeError("same"), now=now + 86401)
    assert lines()[-1].get("trace")


@pytest.mark.parametrize("agent,event", [("claude", "PreToolUse"), ("claude", "PostToolUse"), ("codex", "PreToolUse")])
def test_hook_main_gives_no_answer_when_the_check_fails(monkeypatch, capsys, agent, event):
    """판정 중 예외는 무응답 (= Claude Code 평소 권한 판정). stoner 가드 확인창은 0.2.9 에서 뺌."""
    import io
    from stoner import hook
    monkeypatch.setattr(hook, "handle", lambda *a: (_ for _ in ()).throw(RuntimeError("db locked")))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"hook_event_name": event, "session_id": "s"})))
    with pytest.raises(SystemExit) as e:
        hook.main(agent)
    assert e.value.code == 0
    assert capsys.readouterr().out == ""
