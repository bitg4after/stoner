import itertools
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from stoner import mcp_server, search, search_index, store

_clock = itertools.count()
_NOW = time.time() - 3600


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    return tmp_path


def line(row) -> str:
    return json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"  # 실제 기록처럼 공백 없는 JSON


def write_jsonl(path: Path, rows, age_days: float = 0):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(map(line, rows)))
    ts = time.time() - age_days * 86400
    os.utime(path, (ts, ts))


def append(path: Path, rows, raw: str = ""):
    with open(path, "a") as f:
        f.write("".join(map(line, rows)) + raw)


def ts(age_days: float = 0) -> str:
    """부를 때마다 조금씩 늦은 시각. age_days 는 파일 나이와 같이 줘서 마지막 글 시각으로 정렬·거르는 걸 맞춤."""
    stamp = _NOW - age_days * 86400 + next(_clock) / 1000
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def cl_user(sid, text, cwd="/w/dp/prod", stamp=None, **extra):
    return {"sessionId": sid, "cwd": cwd, "type": "user", "timestamp": stamp or ts(), "message": {"content": text}, **extra}


def cl_reply(sid, text, age_days=0):
    return {"sessionId": sid, "type": "assistant", "timestamp": ts(age_days),
            "message": {"content": [{"type": "thinking", "thinking": "생각 숨김 낱말"}, {"type": "text", "text": text},
                                    {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "도구 입력 낱말"}}]}}


def claude_path(env, sid) -> Path:
    return env / ".claude/projects/-w-dp-prod" / f"{sid}.jsonl"


def claude(env, sid, prompts, title=None, cwd="/w/dp/prod", age_days=0, replies=()):
    rows = [cl_user(sid, p, cwd, ts(age_days)) for p in prompts] + [cl_reply(sid, r, age_days) for r in replies]
    if title:
        rows.append({"type": "custom-title", "customTitle": title, "sessionId": sid})
    write_jsonl(claude_path(env, sid), rows, age_days)
    return claude_path(env, sid)


def cx_msg(role, text, age_days=0):
    kind = "input_text" if role == "user" else "output_text"
    return {"timestamp": ts(age_days), "type": "response_item",
            "payload": {"type": "message", "role": role, "content": [{"type": kind, "text": text}]}}


def codex(env, sid, prompts, cwd="/w/uc/main", age_days=0, meta=None, replies=()):
    rows = [{"timestamp": ts(age_days), "type": "session_meta", "payload": {"id": sid, "cwd": cwd, **(meta or {})}},
            cx_msg("user", "# AGENTS.md instructions for /w\n주입 낱말", age_days),
            cx_msg("user", "<environment_context>주입 낱말</environment_context>", age_days),
            *(cx_msg("user", p, age_days) for p in prompts), *(cx_msg("assistant", r, age_days) for r in replies)]
    path = env / ".codex/sessions/2026/10/14" / f"rollout-2026-10-14T14-29-35-{sid}.jsonl"
    write_jsonl(path, rows, age_days)
    return path


def sids(query, **kw):
    return [h.sid for h in search.find(query, **kw)]


def indexed(path) -> list[tuple]:
    conn = search_index.connect()
    try:
        return conn.execute("SELECT seq, role, text, inherited FROM utterance WHERE path = ? ORDER BY seq",
                            (str(path),)).fetchall()
    finally:
        conn.close()


def test_finds_session_by_words_in_user_prompts_not_title(env):
    codex(env, "cx-1", ["sentinel DAG 이 daily 인데 hourly 로 바꿀 수 있는지",
                        "커뮤니티 게시글 판단을 얼마나 단축시킬 수 있을지"])
    conn = store.connect()
    conn.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at, title) "
                 "VALUES ('cx-1', 'codex', 0, 0, 'DAG hourly 변경')")
    conn.commit()
    hits = search.find("커뮤니티 단축")
    assert [h.sid for h in hits] == ["cx-1"]
    hit = hits[0]
    assert (hit.agent, hit.title, hit.cwd) == ("codex", "DAG hourly 변경", "/w/uc/main")
    assert hit.snippets == [("user", "커뮤니티 게시글 판단을 얼마나 단축시킬 수 있을지")]
    assert hit.resume == "codex resume cx-1"


def test_every_word_must_match_somewhere_in_title_or_prompts(env):
    claude(env, "cl-1", ["태그 생성 구조 설명해 줘"], title="sentinel 커뮤니티 검토")
    assert sids("SENTINEL 태그") == ["cl-1"]  # 제목 + 발화, 대소문자 무시
    assert sids("sentinel 단축") == []


def test_ignores_tool_io_thinking_and_injected_text(env):
    path = claude(env, "cl-1", ["<command-name>/model</command-name> 주입 낱말", "다른 이야기"], replies=["답변"])
    append(path, [cl_user("cl-1", [{"type": "tool_result", "tool_use_id": "t1", "content": "도구 결과 낱말"}]),
                  cl_user("cl-1", "skill 본문 주입 낱말", isMeta=True),
                  cl_user("cl-1", "요약 주입 낱말", isCompactSummary=True),
                  cl_user("cl-1", "하위 작업 주입 낱말", isSidechain=True)])
    codex(env, "cx-1", ["다른 이야기"])
    codex(env, "cx-guardian", ["[3] user: 주입 낱말"], meta={"parent_thread_id": "cx-1"})  # 하위 에이전트의 부모 대화 사본
    codex(env, "cx-spawn", ["주입 낱말"], meta={"source": {"subagent": {"thread_spawn": {}}}})
    from stoner import gcjudge, worklog
    claude(env, "cl-report", [worklog.PROMPT.split("{")[0] + "주입 낱말"])  # stoner 가 summarizer 로 부른 세션
    codex(env, "cx-judge", [gcjudge.PROMPT.split("{")[0] + "주입 낱말"])
    for word in ("주입", "도구", "생각"):
        assert sids(f"{word} 낱말") == []


def test_ranks_title_then_one_prompt_then_scattered_then_replies(env):
    claude(env, "reply", ["다른 이야기"], replies=["원인은 커뮤니티 태그 단축 로직"], age_days=0)
    claude(env, "scattered", ["커뮤니티 정리", "태그 단축"], age_days=1)
    claude(env, "one", ["커뮤니티 태그 단축 방법"], age_days=2)
    claude(env, "title", ["다른 이야기"], title="커뮤니티 태그 단축", age_days=3)
    claude(env, "one-newer", ["커뮤니티 태그를 단축"], age_days=1.5)
    claude(env, "pasted", ["커뮤니티 태그 단축 " + "붙여 넣은 로그 " * 200], age_days=0.5)  # 긴 글은 흩어진 것으로 봄
    hits = search.find("커뮤니티 태그 단축")
    assert [h.sid for h in hits] == ["title", "one-newer", "one", "pasted", "scattered", "reply"]  # 같은 단계는 최근 순
    assert [h.tier for h in hits] == [1, 2, 2, 3, 3, 4]
    assert hits[-1].snippets == [("agent", "원인은 커뮤니티 태그 단축 로직")]
    assert '(답변) "원인은 커뮤니티 태그 단축 로직"' in search.render(hits, time.time())


def test_scattered_words_close_together_rank_before_newer_far_apart(env):
    claude(env, "far-newer", ["커뮤니티 이야기", *[f"다른 이야기 {i}" for i in range(20)], "단축 이야기"])
    claude(env, "close-older", ["커뮤니티 정리", "그리고 단축"], age_days=5)
    hits = search.find("커뮤니티 단축")
    assert [(h.sid, h.tier) for h in hits] == [("close-older", 3), ("far-newer", 3)]
    assert hits[0].span < hits[1].span


def test_alternatives_with_bar_match_any_form(env):
    claude(env, "ko", ["커뮤니티 판단 단축"])
    claude(env, "en", ["shorten the community check"], age_days=1)
    assert sids("단축 커뮤니티") == ["ko"]
    assert sids("단축|shorten 커뮤니티|community") == ["ko", "en"]
    assert search.find("단축|shorten community|커뮤니티")[1].snippets == [("user", "shorten the community check")]


def test_shows_head_of_section_the_match_belongs_to(env):
    path = claude_path(env, "cl-1")
    write_jsonl(path, [cl_user("cl-1", "처음 주제 이야기", stamp="2026-11-02T01:00:00Z"),
                       cl_user("cl-1", "처음 주제 계속", stamp="2026-11-02T01:05:00Z"),
                       cl_user("cl-1", "쉬었다가 새 주제 시작", stamp="2026-11-02T03:00:00Z"),  # 30분 넘게 쉼
                       cl_user("cl-1", "새 주제 낱말 확인", stamp="2026-11-02T03:01:00Z")])
    hit = search.find("확인")[0]
    assert hit.section == "쉬었다가 새 주제 시작"
    assert '구간: "쉬었다가 새 주제 시작"' in search.render([hit], time.time())
    assert search.find("계속")[0].section == "처음 주제 이야기"
    assert search.find("이야기")[0].section is None  # 맞은 글이 머리 글이면 따로 안 보여 줌
    append(path, [{"type": "system", "subtype": "compact_boundary", "timestamp": "2026-11-02T03:02:00Z"},
                  cl_user("cl-1", "압축 뒤 첫 글", stamp="2026-11-02T03:03:00Z"),
                  cl_user("cl-1", "압축 뒤 낱말", stamp="2026-11-02T03:04:00Z")])
    assert search.find("압축 낱말")[0].section == "압축 뒤 첫 글"


def test_claude_title_resume_and_filters(env, monkeypatch):
    claude(env, "cl-old", ["커뮤니티 태그 정리"], title="옛 작업", age_days=40)
    claude(env, "cl-new", ["커뮤니티 태그 정리"], cwd="/w/a b")
    codex(env, "cx-1", ["커뮤니티 태그 정리"], age_days=1)
    assert sids("태그") == ["cl-new", "cx-1", "cl-old"]  # 같은 단계 → 최근 순
    assert sids("태그", days=30) == ["cl-new", "cx-1"]
    assert sids("태그", agent="codex") == ["cx-1"]
    assert sids("태그", limit=1) == ["cl-new"]
    old = search.find("태그", days=60)[-1]
    assert old.title == "옛 작업" and old.resume == "cd /w/dp/prod && claude -r cl-old"
    assert search.find("태그")[0].resume == "cd '/w/a b' && claude -r cl-new"
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "cl-new")  # 지금 검색하는 대화는 빼고 보여 줌
    assert "cl-new" not in sids("태그")


def test_reads_only_bytes_appended_after_saved_position(env, monkeypatch):
    path = claude(env, "cl-1", ["첫 질문 " + "x" * 5000])  # 확인용 해시(4KB)보다 크게
    assert sids("첫") == ["cl-1"]
    before = indexed(path)
    size = path.stat().st_size
    append(path, [cl_user("cl-1", "두번째 질문")], raw='{"sessionId":"cl-1","type":"user","message":{"content":"쓰다 만')
    seeks = []
    real_open = open

    def spy(p, mode="r", *a, **kw):
        f = real_open(p, mode, *a, **kw)
        if str(p) == str(path) and "b" in mode:
            seek = f.seek
            f.seek = lambda n, *w: (seeks.append(n), seek(n, *w))[1]
        return f
    monkeypatch.setattr("builtins.open", spy)
    assert sids("두번째") == ["cl-1"]
    assert size in seeks and 0 not in seeks  # 저장된 위치부터 읽고 처음부터 다시 읽지 않음
    assert indexed(path) == before + [(1, "user", "두번째 질문", 0)]
    assert sids("쓰다") == []  # 줄바꿈이 없는 마지막 줄은 아직 안 읽음
    with real_open(path, "a") as f:
        f.write(' 줄"}}\n')
    assert sids("쓰다") == ["cl-1"]


def test_rereads_rewritten_or_truncated_file_and_drops_deleted(env):
    path = claude(env, "cl-1", ["옛 내용 하나", "옛 내용 둘"])
    assert sids("옛") == ["cl-1"]
    write_jsonl(path, [cl_user("cl-1", "새 내용")])  # 더 짧게 다시 씀
    assert sids("옛") == [] and sids("새") == ["cl-1"]
    rows = [cl_user("cl-1", "새 내용"), cl_user("cl-1", "또 다른 내용 " + "x" * 5000)]
    write_jsonl(path, rows)  # 앞부분이 바뀌었는데 크기는 더 큼 → 해시가 달라서 처음부터
    assert sids("또") == ["cl-1"]
    assert [r[2][:6] for r in indexed(path)] == ["새 내용", "또 다른 내"]
    path.unlink()
    assert sids("새") == [] and indexed(path) == []


def test_rebuilds_index_when_version_changes(env, monkeypatch):
    claude(env, "cl-1", ["색인 낱말"])
    assert sids("색인") == ["cl-1"]
    monkeypatch.setattr(search_index, "VERSION", search_index.VERSION + 1)
    conn = search_index.connect()
    assert conn.execute("SELECT COUNT(*) FROM source").fetchone()[0] == 0
    conn.close()
    assert sids("색인") == ["cl-1"]


def test_codex_fork_folds_inherited_matches_under_original(env):
    parent = codex(env, "cx-parent", ["커뮤니티 태그 단축 검토"], replies=["검토 답변"])
    fork_rows = [{"timestamp": ts(), "type": "session_meta",
                  "payload": {"id": "cx-fork", "cwd": "/w/uc/main", "forked_from_id": "cx-parent"}},
                 cx_msg("user", "커뮤니티 태그 단축 검토"), cx_msg("assistant", "검토 답변"),  # 복사된 앞부분 (시각은 새로)
                 cx_msg("user", "분기 후 새 질문 검토")]
    fork = env / ".codex/sessions/2026/10/15/rollout-2026-10-15T00-00-00-cx-fork.jsonl"
    write_jsonl(fork, fork_rows)
    hits = search.find("커뮤니티 단축")
    assert [h.sid for h in hits] == ["cx-parent"] and [s for s, _ in hits[0].forks] == ["cx-fork"]
    assert "분기: cx-fork" in search.render(hits, time.time())
    assert [r[3] for r in indexed(fork)] == [1, 1, 0]
    assert sids("검토") == ["cx-fork", "cx-parent"]  # 분기 후 자기 글로 맞으면 따로 보여 줌
    parent.unlink()  # 원래 세션이 없어지면 물려받은 글도 분기 세션의 글로 봄
    assert sids("커뮤니티 단축") == ["cx-fork"]


def test_claude_fork_detected_by_first_prompt_time_and_text(env):
    stamp = ts()
    write_jsonl(claude_path(env, "cl-parent"), [cl_user("cl-parent", "커뮤니티 태그 단축", stamp=stamp)], age_days=1)
    write_jsonl(claude_path(env, "cl-fork"), [cl_user("cl-fork", "커뮤니티 태그 단축", stamp=stamp),
                                              cl_user("cl-fork", "새 질문 단축")])
    hits = search.find("커뮤니티 단축")
    assert [h.sid for h in hits] == ["cl-parent"] and [s for s, _ in hits[0].forks] == ["cl-fork"]
    assert sids("새 질문") == ["cl-fork"]
    claude(env, "cl-other", ["커뮤니티 태그 단축"])  # 같은 말이라도 시각이 다르면 분기가 아님
    assert sids("커뮤니티 단축") == ["cl-other", "cl-parent"]


def test_claude_fork_original_is_not_a_sibling_fork_or_its_own_fork(env):
    stamp = ts()
    first = cl_user("x", "커뮤니티 태그 단축", stamp=stamp)
    parent = claude_path(env, "cl-a")
    for sid in ("cl-a", "cl-b", "cl-c"):  # 한 번에 처음 색인. cl-c 는 먼저 만든 형제 분기 cl-b 가 아니라 cl-a 아래
        write_jsonl(claude_path(env, sid), [{**first, "sessionId": sid}] + [cl_user(sid, f"{sid} 질문")] * (sid != "cl-a"))
        time.sleep(0.01)
    hits = search.find("커뮤니티 단축")
    assert [h.sid for h in hits] == ["cl-a"] and sorted(s for s, _ in hits[0].forks) == ["cl-b", "cl-c"]
    parent.unlink()  # 원래 세션 파일이 교체돼 처음부터 다시 읽어도 자기 분기 아래로 접히지 않음
    write_jsonl(parent, [{**first, "sessionId": "cl-a"}])
    hits = search.find("커뮤니티 단축")
    assert [h.sid for h in hits] == ["cl-a"] and sorted(s for s, _ in hits[0].forks) == ["cl-b", "cl-c"]


def test_non_ascii_case_and_odd_json_lines(env):
    path = claude(env, "s-1", ["Über die Änderung"])
    append(path, [], raw='[{"type":"user"}]\n"just a string"\n')  # 객체가 아닌 JSON 줄은 건너뜀
    assert sids("über änderung") == ["s-1"]


def test_shows_work_units_the_session_worked_in(env):
    claude(env, "s-1", ["태그 주기 단축 확인"])
    claude(env, "s-2", ["태그 이벤트 발행"])
    conn = store.connect()
    with conn:
        conn.executemany("INSERT INTO work_unit (id, ticket_key, title, origin, created_at, updated_at) VALUES (?, ?, ?, ?, 0, 0)",
                         [("ABC-1", "ABC-1", "알림 주기 단축", "ticket"), ("XYZ-2", "XYZ-2", "readiness 보안", "ticket"),
                          ("untracked:/r/tmp", None, None, "untracked"), ("base", None, None, "untracked")])
        conn.executemany("INSERT INTO worktree (path, repo, branch, work_unit_id, first_seen_at, last_seen_at, is_base) "
                         "VALUES (?, 'r', ?, ?, 0, 0, ?)",
                         [("/r/ABC-1", "feature/ABC-1", "ABC-1", 0), ("/r/XYZ-2", "cicd/XYZ-2", "XYZ-2", 0),
                          ("/r/tmp", "tmp/try", "untracked:/r/tmp", 0), ("/r/prod", "prod", "base", 1)])
        conn.executemany("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, worked_at) "
                         "VALUES (?, ?, 0, 0, ?)",
                         [("s-1", "/r/ABC-1", 3), ("s-1", "/r/XYZ-2", None),   # XYZ-2 는 읽기만 함
                          ("s-1", "/r/tmp", 2), ("s-1", "/r/prod", 4)])        # 기준 checkout 은 뺌
    conn.close()
    hits = {h.sid: h for h in search.find("태그")}
    assert hits["s-1"].work == ["ABC-1 알림 주기 단축", "tmp/try"] and hits["s-2"].work == []
    assert "작업: ABC-1 알림 주기 단축 · tmp/try" in search.render([hits["s-1"]], time.time())
    assert search.find("readiness") == []  # 작업 단위 제목은 맞춤에 쓰지 않음


def test_recency_uses_last_message_time_not_file_mtime(env):
    old = claude(env, "cl-opened", ["커뮤니티 태그 정리"], age_days=5)
    claude(env, "cl-talked", ["커뮤니티 태그 정리"], age_days=1)
    os.utime(old, None)  # 대화 없이 세션을 열었다 닫아 파일만 지금 바뀜
    hits = search.find("태그")
    assert [h.sid for h in hits] == ["cl-talked", "cl-opened"]
    assert 4.9 < (time.time() - hits[1].last) / 86400 < 5.1
    assert sids("태그", days=3) == ["cl-talked"]


def test_render_and_mcp_tool(env):
    codex(env, "cx-1", ["커뮤니티 게시글 판단을 단축"])
    text = search.render(search.find("단축"), time.time())
    assert "cx-1" in text and "codex resume cx-1" in text and "커뮤니티 게시글" in text
    assert search.render([], time.time()) == "맞는 대화 없음"
    assert "codex resume cx-1" in mcp_server.call("search", {"query": "단축", "agent": "codex"})
