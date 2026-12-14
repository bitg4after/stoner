import json
import shutil
import subprocess
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from stoner import cli, mcp_server, receipt, store
from stoner.receipt import Prompt


def at(day: int, hour: int, minute: int = 0, second: float = 0) -> float:
    """2026-11-<day> 현지 시각."""
    return datetime(2026, 11, day, hour, minute).timestamp() + second


def iso(x: float) -> str:
    return datetime.fromtimestamp(x, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def p(text, ts, session="s1", agent="claude"):
    return Prompt(agent, session, ts, text)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def jsonl(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in rows))
    return path


def cl(sid, text, ts, **extra):
    return {"sessionId": sid, "type": "user", "timestamp": iso(ts), "cwd": "/w", "message": {"content": text}, **extra}


def cx(sid, prompts, **meta):
    return [{"timestamp": iso(prompts[0][1]), "type": "session_meta", "payload": {"id": sid, "cwd": "/w", **meta}},
            *({"timestamp": iso(ts), "type": "response_item",
               "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}}
              for text, ts in prompts)]


# ---- 거르기 ----

def test_clean_drops_injected_text_and_duplicates():
    rows = [
        p("[stoner] 할 일 #3 의 lease 가 만료됨", at(3, 10)),
        p("Base directory for this skill: /x", at(3, 10, 1)),
        p("<system-reminder>x</system-reminder>", at(3, 10, 2)),
        p("This session is being continued from a previous conversation", at(3, 10, 3)),
        p("stoner 작업 세션: dispatcher 가 stoner handoff 로 넘긴 일을 맡음.\n...", at(3, 10, 4)),
        p("테스트 돌려", at(3, 11)),
        p("테스트 돌려", at(3, 11, 0, 0.4)),  # 같은 세션·같은 초에 두 번 기록
        p("테스트 돌려", at(3, 12)),  # 다른 때 다시 보냄 → 따로 셈
        p("분기 복사", at(3, 13), "a"), p("분기 복사", at(3, 13), "b"),  # 분기 세션들에 같은 ms 로 복사
    ]
    kept = receipt.clean(rows)
    assert [(x.text, x.session) for x in kept] == [("테스트 돌려", "s1"), ("테스트 돌려", "s1"), ("분기 복사", "a")]


def test_bursts_drop_prompts_no_human_could_type():
    # Codex Desktop 이 옛 세션을 옮기며 1초 안으로 다시 찍은 사본: 한 세션에 몰리거나 여러 세션에 퍼짐
    copies = [p(f"옛 프롬프트 {i}", at(7, 16, 59, i * 0.01), f"c{i % 4}", "codex") for i in range(9)]
    human = [p("이거 고쳐", at(7, 10)), p("응", at(7, 10, 0, 3)), p("푸시해", at(7, 10, 1))]
    assert receipt.clean(copies + human) == human
    assert receipt.bursts([0, 0.5, 1.0, 10]) == {0, 1, 2} and receipt.bursts([0, 1.5, 3, 4.5]) == set()


def test_shareable_short_prompts_filter_secrets_and_addresses():
    ok = ["응", "푸시해", "dev PR 열기", "한국어로"]
    bad = ["https://x.io", "www.a.b", "a@b.com", "sk-abc", "ghp_xyz", "xoxb-1", "eyJhbGci", "AKIAXYZ",
           "PR 1234", "src/a.py", "abcdefghijklmnop", "열세 글자가 넘는 짧지 않은 글", "두\n줄"]
    assert all(receipt.shareable(x) for x in ok)
    assert not any(receipt.shareable(x) for x in bad)


@pytest.mark.parametrize("text", [
    "hunter2!", "Qwer!234", "pw abc123", "token=abc12", "sk_live_x", "김민수한테 보내", "John 한테 줘", "비번 알려줘",
    "my password", "a1b2", "key: v",
])
def test_shareable_drops_secret_and_name_shapes(text):
    # 리뷰 ①: 5번 이상 써도 짧은 비밀값·사람 이름 꼴은 영수증에 찍히면 안 됨
    assert not receipt.shareable(text)
    rows = [p(text, at(3, 10, 0, i * 3)) for i in range(9)]
    assert receipt.short_top(rows) == []


def test_short_prompts_and_user_are_off_by_default():
    rows = [p("응", at(3, 11, i)) for i in range(6)]
    d = receipt.build(rows, date(2026, 11, 1), date(2026, 11, 30))
    assert d["short_top"] == [] and d["user"] is None
    page = receipt.render_html(d)
    assert ">응<" not in page and "손님" not in page and "Customer" not in page
    shown = receipt.build(rows, date(2026, 11, 1), date(2026, 11, 30), short_prompts=True, show_user=True)
    assert shown["short_top"] == [{"text": "응", "count": 6}] and shown["user"]
    assert ">응<" in receipt.render_html(shown)


def test_summarize_masks_credentials_before_the_summarizer(monkeypatch):
    rows = [p("배포해 줘 token=ghp_abcdefghijklmnopqrstuvwxyz0123456789 그리고 확인", at(3, 10))]
    d = receipt.build(rows, date(2026, 11, 1), date(2026, 11, 10))
    seen = {}

    def ask(prompt, command, timeout):
        seen["prompt"] = prompt
        return None

    from stoner import worklog
    monkeypatch.setattr(worklog, "_ask", ask)
    receipt.summarize(d, rows, {"_pr_titles": ["dp: Bearer abcdefghijklmnopqrstuvwxyz012345"]}, "fake")
    assert "배포해 줘" in seen["prompt"]
    assert "ghp_abcdefghijklmnopqrstuvwxyz0123456789" not in seen["prompt"]
    assert "abcdefghijklmnopqrstuvwxyz012345" not in seen["prompt"]


def test_short_top_needs_five_uses_and_keeps_top_five():
    rows = []
    for i, (text, n) in enumerate([("응", 9), ("푸시해", 7), ("ㅇㅇ", 6), ("커밋해", 5), ("머지해", 5), ("확인", 5),
                                   ("로그 봐", 4), ("PR 1234", 8), ("열세 글자가 넘는 긴 지시 문장", 9)]):
        rows += [p(text, at(3, 10, i, j * 3)) for j in range(n)]
    assert receipt.short_top(rows) == [("응", 9), ("푸시해", 7), ("ㅇㅇ", 6), ("머지해", 5), ("커밋해", 5)]


# ---- 숫자 ----

def test_quartiles_and_levels():
    q = receipt.quartiles([0, 0, 10, 20, 30, 40, 50])
    assert q == (20, 30, 40)
    assert [receipt.level(v, q) for v in (0, 1, 20, 21, 30, 40, 41)] == [0, 1, 1, 2, 2, 3, 4]
    assert receipt.quartiles([0, 0]) == (0, 0, 0) and receipt.quartiles([5]) == (5, 5, 5)


def test_busiest_window_and_concurrent_sessions():
    ts = [at(3, 9), at(3, 13, 10), at(3, 13, 40), at(3, 14, 5), at(3, 14, 15), at(3, 15)]
    assert receipt.busiest_window(ts) == (3, at(3, 13, 10))
    rows = [p("a", at(3, 9, 1), "x"), p("b", at(3, 9, 2), "y"), p("c", at(3, 9, 9), "z"), p("d", at(3, 9, 9, 30), "x"),
            p("e", at(3, 9, 11), "w")]
    assert receipt.max_concurrent(rows) == (3, at(3, 9))


def test_build_counts():
    rows = receipt.clean([
        p("이거 왜 이래", at(2, 1, 30), "a"),  # 월요일 새벽
        p("아니 그게 아니라 다시", at(2, 2, 8), "a"),
        p("No, revert it", at(4, 14), "b", "codex"),
        p("아니면 이렇게?", at(4, 14, 5), "b", "codex"),
        p("응", at(4, 15), "c"),
        p("why is it slow", at(8, 18), "c"),  # 일요일
    ])
    work = {"prs_opened": {"dp": 3, "os": 1}, "prs_merged": {"dp": 2}, "tickets": 4, "sessions_recorded": 9}
    d = receipt.build(rows, date(2026, 11, 1), date(2026, 11, 10), work, now=at(10, 12))
    assert d["prompts"] == 6 and d["by_agent"] == {"claude": 4, "codex": 2} and d["sessions"] == 3
    assert d["days"] == 10 and d["worked_days"] == 3 and d["per_worked_day"] == 2
    assert d["per_day"][1] == 2 and d["per_day"][3] == 3 and d["levels"][2] == 0
    assert d["top_day"] == {"date": "2026-11-04", "count": 3}
    assert d["latest_dawn"] == "02:08 (11-02)" and d["first"] == "11-02 01:30"
    assert d["hours"][14] == 2 and d["weekdays"][0] == 2 and d["weekdays"][6] == 1
    assert d["weekend_share"] == round(100 / 6, 1) and d["late_share"] == round(200 / 6, 1)
    assert d["corrections"]["count"] == 2  # "아니면" 은 교정이 아님
    assert d["why"] == 2 and d["short_share"] == round(400 / 6, 1)
    assert d["prs_opened"] == {"dp": 3, "os": 1} and d["tickets"] == 4 and d["sessions_recorded"] == 9
    assert d["short_top"] == []  # 5번 미만


def test_period_defaults():
    today = date(2026, 12, 11)
    assert receipt.period(None, None, None, today) == (date(2026, 11, 12), today)
    assert receipt.period(date(2026, 10, 14), None, None, today) == (date(2026, 10, 14), today)
    assert receipt.period(date(2026, 10, 14), None, 7, today) == (date(2026, 10, 14), date(2026, 10, 20))
    assert receipt.period(None, date(2026, 12, 4), 7, today) == (date(2026, 11, 28), date(2026, 12, 4))
    with pytest.raises(SystemExit):
        receipt.period(date(2026, 12, 5), date(2026, 12, 4), None, today)
    with pytest.raises(SystemExit):  # --from·--to·--days 셋 다
        receipt.period(date(2026, 12, 1), date(2026, 12, 4), 7, today)


# ---- 대화 기록·DB 읽기 ----

def test_load_prompts_from_claude_and_codex_logs(home):
    jsonl(home / ".claude/projects/-w/c1.jsonl", [
        cl("c1", "테이블 만들어 줘", at(3, 10)),
        cl("c1", "<command-name>/clear</command-name>", at(3, 10, 1)),
        cl("c1", "skill 본문", at(3, 10, 2), isMeta=True),
        cl("c1", "하위 에이전트에게", at(3, 10, 3), isSidechain=True),
        {"sessionId": "c1", "type": "user", "timestamp": iso(at(3, 10, 4)), "cwd": "/w",
         "message": {"content": [{"type": "tool_result", "tool_use_id": "t", "content": "결과"}]}},
        cl("c1", "[Request interrupted by user]", at(3, 10, 5)),
        cl("c1", "기간 밖", at(20, 10)),
    ])
    jsonl(home / ".codex/sessions/2026/11/03/rollout-x.jsonl", cx("x1", [("코덱스 질문", at(3, 11)),
                                                                     ("<environment_context>", at(3, 11, 1))]))
    jsonl(home / ".codex/sessions/2026/11/03/rollout-g.jsonl",
          cx("g1", [("검토 사본", at(3, 12))], parent_thread_id="x1"))  # 하위 에이전트 세션
    got = receipt.load_prompts(date(2026, 11, 1), date(2026, 11, 10))
    assert [(x.agent, x.session, x.text) for x in got] == [("claude", "c1", "테이블 만들어 줘"), ("codex", "x1", "코덱스 질문")]


@pytest.mark.skipif(not shutil.which("zstd"), reason="zstd 명령 없음")
def test_load_prompts_reads_compressed_codex_logs(home):
    plain = jsonl(home / ".codex/sessions/2026/11/02/rollout-z.jsonl", cx("z1", [("압축된 옛 질문", at(2, 9))]))
    subprocess.run(["zstd", "-q", "--rm", str(plain)], check=True)
    jsonl(home / ".codex/sessions/2026/09/01/rollout-old.jsonl", [])  # 너무 오래된 폴더는 안 봄
    got = receipt.load_prompts(date(2026, 11, 1), date(2026, 11, 10))
    assert [(x.agent, x.text) for x in got] == [("codex", "압축된 옛 질문")]


def test_load_work_counts_prs_by_repo_and_tickets():
    conn = store.connect()
    a, b, out = at(3, 10), at(5, 10), at(20, 10)
    with conn:
        for url, repo, unit, created, merged in [("u1", "dp", "DP-1", a, b), ("u2", "dp", "DP-2", a, None),
                                                 ("u3", "os", "untracked:/w", out, None), ("u4", "os", "DP-3", 0, b)]:
            conn.execute("INSERT INTO pull_request (url, repo, number, head, base, state, work_unit_id, first_seen_at, "
                         "updated_at, created_at, merged_at, title) VALUES (?, ?, 1, 'h', 'main', 'OPEN', ?, ?, ?, ?, ?, 't')",
                         (url, repo, unit, created, created, created, merged))
        for key in ("DP-1", "DP-2", "DP-3", "DP-9"):
            conn.execute("INSERT INTO work_unit (id, ticket_key, title, origin, created_at, updated_at) "
                         "VALUES (?, ?, ?, 'ticket', 0, 0)", (key, key, f"{key} 제목"))
        conn.execute("INSERT INTO event_log (ts, work_unit_id, kind, summary, source) VALUES (?, 'DP-9', 'x', 'x', 't')", (a,))
    work = receipt.load_work(conn, date(2026, 11, 1), date(2026, 11, 10))
    conn.close()
    assert work["prs_opened"] == {"dp": 2} and work["prs_merged"] == {"dp": 1, "os": 1}
    assert work["tickets"] == 4 and work["_ticket_titles"] == ["DP-9: DP-9 제목"]


# ---- 해석 ----

def test_interpret_keeps_fixed_shape_only():
    got = receipt.interpret({"focus": [{"name": "지표 재정의", "refs": "DP-1", "note": "a\nb"}, {"refs": "이름 없음"}, "x"],
                             "returns": ["백필 원복", 3, " "], "learned": ["SCD type 2"] * 20, "oneliner": "한 줄",
                             "extra": "버림"})
    assert got == {"focus": [{"name": "지표 재정의", "refs": "DP-1", "note": "a b"}], "returns": ["백필 원복"],
                   "learned": ["SCD type 2"] * receipt.LIMITS["learned"], "oneliner": "한 줄"}
    assert receipt.interpret(None) is None and receipt.interpret({"focus": []}) is None


def test_summarize_sends_prompts_but_output_has_only_the_interpretation(monkeypatch):
    rows = [p("비밀 원문 프롬프트 아주 길게 씀", at(3, 10))]
    d = receipt.build(rows, date(2026, 11, 1), date(2026, 11, 10))
    seen = {}

    def ask(prompt, command, timeout):
        seen["prompt"] = prompt
        return {"focus": [{"name": "정리", "refs": "", "note": "무엇을 함"}], "returns": [], "learned": ["배움"], "oneliner": "끝"}

    from stoner import worklog
    monkeypatch.setattr(worklog, "_ask", ask)
    assert receipt.summarize(d, rows, {"_pr_titles": ["dp: PR"]}, "fake")
    assert "비밀 원문 프롬프트" in seen["prompt"] and "dp: PR" in seen["prompt"]
    page = receipt.render_html(d)
    assert "비밀 원문" not in page and "무엇을 함" in page and "배움" in page


# ---- 그리기·CLI·MCP ----

def test_html_is_self_contained_and_hides_prompt_text():
    rows = [p("아주 사적인 긴 프롬프트 내용", at(3, 10, i)) for i in range(3)] + [p("응", at(3, 11, i)) for i in range(5)]
    page = receipt.render_html(receipt.build(rows, date(2026, 11, 1), date(2026, 11, 30), short_prompts=True))
    assert page.startswith("<!doctype html>") and "<script" not in page
    assert "http://" not in page and "https://" not in page and "@import" not in page
    assert "아주 사적인" not in page and ">응<" in page
    assert page.count('class="l') >= 30 and "잔디밭" in page


def test_cli_receipt_json_and_html(home, capsys, monkeypatch):
    run = lambda *a: (monkeypatch.setattr("sys.argv", ["stoner", *a]), cli.main())  # noqa: E731
    jsonl(home / ".claude/projects/-w/c1.jsonl", [cl("c1", "만들어 줘", at(3, 10)), cl("c1", "응", at(4, 10))])
    run("report", "receipt", "--from", "2026-11-01", "--to", "2026-11-10", "--format", "json")
    d = json.loads(capsys.readouterr().out)
    assert d["prompts"] == 2 and d["worked_days"] == 2 and d["start"] == "2026-11-01"
    out = home / "r.html"
    run("report", "receipt", "--from", "2026-11-01", "--days", "10", "--out", str(out))
    assert out.read_text().startswith("<!doctype html>")
    with pytest.raises(SystemExit):
        run("report", "receipt", "--prev")
    with pytest.raises(SystemExit):
        run("report", "daily", "--days", "3")


def test_cli_receipt_open_saves_to_report_folder(home, monkeypatch):
    opened = []
    monkeypatch.setattr(receipt.subprocess, "run", lambda cmd, **kw: opened.append(cmd))
    _data, saved = receipt.run(None, date(2026, 11, 10), 10, "text", None, open_=True)
    path = store.data_dir() / "reports" / "receipt-2026-11-01-2026-11-10.html"
    assert saved == path
    assert path.read_text().startswith("<!doctype html>") and opened[-1][-1] == str(path)


def test_mcp_report_receipt(home):
    tool = next(x for x in mcp_server.tools() if x["name"] == "report")
    assert "receipt" in tool["inputSchema"]["properties"]["kind"]["enum"]
    out = mcp_server.call("report", {"kind": "receipt", "from": "2026-11-01", "to": "2026-11-10"})
    path = out.splitlines()[0].split(": ", 1)[1]
    assert path.endswith("receipt-2026-11-01-2026-11-10.html") and open(path).read().startswith("<!doctype html>")
    assert "# " in out
