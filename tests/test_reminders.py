"""사용자 메모 → 미리알림 연동 (reminders.py). 실제 미리알림 앱은 안 건드림: FakeAdapter(메모리) 와 subprocess 가짜만 씀.
DB 는 conftest._isolated_db (임시 STONER_DB·데이터 폴더)."""
import json
import subprocess
import sys

import pytest

from stoner import memo, reminders, reminders_osa, store

NOW = 1_800_000_000.0


class FakeAdapter:
    """미리알림 목록 하나를 dict 로 흉내. fail_ops: 이 메모 ID 의 op 는 실패, error: snapshot 에서 낼 오류 코드."""

    def __init__(self):
        self.items: dict[str, reminders.Remote] = {}   # 모든 목록의 항목 (rid → 항목)
        self.where: dict[str, str] = {}                # rid → 목록 이름
        self.lists: dict[str, str] = {"stoner": "LIST-1"}  # 목록 이름 → 목록 ID
        self.due: dict[str, float | None] = {}
        self.n = 0
        self.calls: list[list[reminders.Op]] = []
        self.snapshots: list[tuple[str, bool]] = []
        self.fail_ops: set[int] = set()
        self.error: str | None = None
        self.crash_after_create = False

    def snapshot(self, list_name, create=True):
        self.snapshots.append((list_name, create))
        if self.error:
            raise reminders.ReminderError(self.error)
        if list_name not in self.lists:
            if not create:
                return "", {}
            self.lists[list_name] = f"LIST-{len(self.lists) + 1}"
        return self.lists[list_name], {r: v for r, v in self.items.items() if self.where.get(r, "stoner") == list_name}

    def apply(self, list_name, ops):
        self.calls.append(list(ops))
        out = []
        for o in ops:
            if o.memo_id in self.fail_ops:
                out.append(reminders.Result(o.memo_id, o.rid, False, "-10000"))
                continue
            if o.op == "create":
                self.n += 1
                rid = f"x-apple-reminder://R{self.n}"
                self.items[rid] = reminders.Remote(rid, o.title, o.notes, o.done, NOW)
                self.where[rid] = list_name
                self.due[rid] = o.due
                out.append(reminders.Result(o.memo_id, rid, True))
            elif o.op == "update":
                if o.rid not in self.items:
                    out.append(reminders.Result(o.memo_id, o.rid, False, "-1728"))
                    continue
                self.items[o.rid] = reminders.Remote(o.rid, o.title, o.notes, o.done, NOW)
                self.due[o.rid] = o.due
                out.append(reminders.Result(o.memo_id, o.rid, True))
            elif o.op == "delete":
                ok = self.items.pop(o.rid, None) is not None
                out.append(reminders.Result(o.memo_id, o.rid, ok, "" if ok else "-1728"))
        if self.crash_after_create:
            raise RuntimeError("crash between create and link write")
        return out

    def user_edit(self, rid, **kw):
        r = self.items[rid]
        self.items[rid] = reminders.Remote(rid, kw.get("title", r.title), kw.get("notes", r.notes),
                                           kw.get("done", r.done), kw.get("modified", NOW + 100))


@pytest.fixture
def conn():
    c = store.connect()
    with c:
        store.set_setting(c, reminders.ENABLED, "1")
    return c


@pytest.fixture
def fake():
    return FakeAdapter()


def _sync(conn, fake, now=NOW, **kw):
    return reminders.sync_once(conn, fake, now, **kw)


def _channel_memo(conn, body, now=NOW):
    """채널 /memo 로 들어온 메모 (author NULL + inbound.memo_id) 대신 세션 author 를 붙이고 inbound 로 잇기:
    inbound 경로만으로 사용자 메모가 되는지 보려고."""
    mid = memo.add(conn, body, now, author="sess-chan", notify=False)
    with conn:
        conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, status, memo_id, received_at) "
                     "VALUES ('telegram', 'e1', 't', 'u', ?, 'memo', ?, ?)", (f"/memo {body}", mid, now))
    return mid


def _link(conn, mid):
    return reminders.load_links(conn).get(mid)


# 1·3. 대상 판정
def test_user_memos_only(conn, fake):
    a = memo.add(conn, "사용자 할 일", NOW, notify=False, origin="top")
    b = memo.add(conn, "세션 메모", NOW, author="sess-1", notify=False)
    c = _channel_memo(conn, "채널에서 남긴 메모")
    p, _ = _sync(conn, fake)
    assert sorted(o.memo_id for o in p.ops if o.op == "create") == sorted([a, c])
    assert b not in {o.memo_id for o in p.ops}


def test_human_sql_needs_evidence(conn, fake):
    """작성 주체로 거름: author 가 비었다는 것만으로는 안 보냄 (세션 모르는 MCP·옛 메모·dispatcher 메모)."""
    top = memo.add(conn, "x", NOW, notify=False, origin="top")
    term = memo.add(conn, "t", NOW, notify=False, origin="terminal")
    agent = memo.add(conn, "y", NOW, author="s", notify=False)
    no_evidence = memo.add(conn, "author 없음, 근거 없음", NOW, notify=False)
    with conn:  # Rust MCP·옛 코드가 남긴 모양 (origin 칸 없이)
        legacy = conn.execute("INSERT INTO memo (body, author, created_at) VALUES ('옛 메모', NULL, ?)", (NOW,)).lastrowid
    forged = memo.add(conn, "세션이 사람 경로를 주장", NOW, author="s", notify=False, origin="terminal")
    bogus = memo.add(conn, "모르는 경로", NOW, notify=False, origin="mcp")
    chan = _channel_memo(conn, "z")
    rows = {r[0] for r in conn.execute(f"SELECT id FROM memo WHERE {memo.HUMAN_SQL}")}
    assert rows == {top, term, chan}
    assert not {agent, no_evidence, legacy, forged, bogus} & rows
    p, _ = _sync(conn, fake)
    assert sorted(o.memo_id for o in p.ops) == sorted([top, term, chan])


@pytest.mark.parametrize("person, session, want", [(True, None, "terminal"), (False, None, None), (True, "sess-1", None)])
def test_cli_origin_only_for_person_at_terminal(monkeypatch, person, session, want):
    import argparse

    from stoner import cli, guard_exception
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setattr(guard_exception, "person_at_terminal", lambda: person)
    cli.cmd_memo(argparse.Namespace(until=None, done=None, undo=None, literal=None, text=["메모"], edit=None,
                                    session=session, ticket=None, kind=None, source=None, title="제목",
                                    show=None, stale=None, search=None, by_kind=False, all=False))
    assert store.connect().execute("SELECT origin FROM memo").fetchone()[0] == want


def test_channel_memo_marks_origin():
    src = (reminders.__file__.rsplit("/", 1)[0])
    text = open(f"{src}/ingress.py").read() + open(f"{src}/top.py").read()
    assert 'by_user=True, origin="channel"' in text and "origin=memo_origin()" in text


# 2. 종류 필터·닫힌 메모
def test_kinds_and_closed(conn, fake):
    note = memo.add(conn, "note", NOW, notify=False, origin="top")
    pend = memo.add(conn, "[PENDING] 기다림", NOW, notify=False, origin="top")
    rec = memo.add(conn, "[DONE] 끝난 기록", NOW, notify=False, origin="top")
    with conn:  # approved 는 근거 검사를 거쳐야 저장되지만 판정만 보려고 직접 넣음
        appr = conn.execute("INSERT INTO memo (body, created_at, kind, source, until_at, origin) VALUES "
                            "('허락 범위', ?, 'approved', 'telegram:1', ?, 'channel')", (NOW, NOW + 3600)).lastrowid
    closed = memo.add(conn, "이미 닫힘", NOW, notify=False, origin="top")
    memo.done(conn, closed, NOW, notify=False)
    p, _ = _sync(conn, fake)
    assert sorted(o.memo_id for o in p.ops) == sorted([note, pend])
    assert not {rec, appr, closed} & {o.memo_id for o in p.ops}


# 4. 멱등
def test_idempotent(conn, fake):
    memo.add(conn, "한 번만", NOW, notify=False, origin="top")
    _sync(conn, fake)
    p, _ = _sync(conn, fake, NOW + 10)
    assert p.ops == [] and p.pulls == []
    assert len(fake.items) == 1


# 5. 제목: 첫 줄만, 머리표 뺌, 80자, 비밀값 가림, id 모드
def test_title_rules(conn, fake):
    secret = "xoxb-" + "1" * 12 + "-" + "a" * 24
    mid = memo.add(conn, f"[PENDING] 토큰 {secret} 확인\n둘째 줄 비밀 로그", NOW, notify=False, origin="top")
    long_id = memo.add(conn, "가" * 120, NOW, notify=False, origin="top")
    _sync(conn, fake)
    titles = {reminders.marker(r.notes)[0]: r.title for r in fake.items.values()}
    t1 = titles[mid]
    assert secret not in t1 and "둘째" not in t1 and not t1.startswith("[PENDING]")
    assert len(titles[long_id]) == reminders.TITLE_MAX
    with conn:
        store.set_setting(conn, reminders.TITLE, "id")
    _sync(conn, fake, NOW + 5)
    assert all("토큰" not in r.title and "가가" not in r.title for r in fake.items.values())


def test_edit_updates_title_once(conn, fake):
    mid = memo.add(conn, "처음", NOW, notify=False, origin="top")
    _sync(conn, fake)
    memo.edit(conn, mid, "고침", now=NOW + 5, origin="top")  # 사람이 고침 (근거 없는 편집은 test_reminders_review ①)
    p, _ = _sync(conn, fake, NOW + 6)
    assert [o.op for o in p.ops] == ["update"]
    assert fake.items[_link(conn, mid).rid].title == "고침"
    assert _sync(conn, fake, NOW + 7)[0].ops == []


def test_remote_title_edit_not_overwritten_until_stoner_changes(conn, fake):
    mid = memo.add(conn, "원래", NOW, notify=False, origin="top")
    _sync(conn, fake)
    rid = _link(conn, mid).rid
    fake.user_edit(rid, title="폰에서 고침")
    assert _sync(conn, fake, NOW + 200)[0].ops == []
    assert fake.items[rid].title == "폰에서 고침"
    assert memo.get(conn, mid).body == "원래"  # 제목은 가져오지 않음


def test_stoner_done_marks_completed(conn, fake):
    mid = memo.add(conn, "닫을 일", NOW, notify=False, origin="top")
    _sync(conn, fake)
    memo.done(conn, mid, NOW + 10, notify=False)
    _sync(conn, fake, NOW + 11)
    assert fake.items[_link(conn, mid).rid].done is True
    memo.done(conn, mid, NOW + 20, undo=True, notify=False)
    _sync(conn, fake, NOW + 21)
    assert fake.items[_link(conn, mid).rid].done is False


# 6. 역방향: 완료 체크만
def test_remote_complete_closes_memo(conn, fake):
    mid = memo.add(conn, "폰에서 체크", NOW, notify=False, origin="top")
    _sync(conn, fake)
    rid = _link(conn, mid).rid
    fake.user_edit(rid, done=True, modified=NOW + 100)
    p, _ = _sync(conn, fake, NOW + 200)
    m = memo.get(conn, mid)
    assert m.done_at == NOW + 200 and m.author is None
    assert p.ops == []
    ev = conn.execute("SELECT kind, source FROM event_log WHERE source = 'reminders'").fetchall()
    assert ev == [("memo_done", "reminders")]
    assert _sync(conn, fake, NOW + 300)[0].empty()
    fake.user_edit(rid, done=False, modified=NOW + 400)
    _sync(conn, fake, NOW + 500)
    assert memo.get(conn, mid).done_at is None


# 9. 충돌: 늦은 쪽, 같으면 stoner
@pytest.mark.parametrize("remote_at, stoner_wins", [(NOW + 50, False), (NOW + 30, True), (NOW + 10, True)])
def test_conflict_later_wins(conn, fake, remote_at, stoner_wins):
    mid = memo.add(conn, "충돌", NOW, notify=False, origin="top")
    _sync(conn, fake, NOW + 1)
    rid = _link(conn, mid).rid
    memo.done(conn, mid, NOW + 30, notify=False)       # stoner: 닫음 (30)
    memo.done(conn, mid, NOW + 30, undo=True, notify=False)  # 다시 엶 (30) → stoner 는 열림
    fake.user_edit(rid, done=True, modified=remote_at)  # 미리알림: 체크
    _sync(conn, fake, NOW + 60)
    assert (memo.get(conn, mid).done_at is None) is stoner_wins
    assert fake.items[rid].done is (not stoner_wins)


# 7. 미리알림에서 삭제
def test_remote_delete_keeps_memo_and_relink(conn, fake):
    mid = memo.add(conn, "지워질 것", NOW, notify=False, origin="top")
    _sync(conn, fake)
    del fake.items[_link(conn, mid).rid]
    _sync(conn, fake, NOW + 10)
    assert memo.get(conn, mid).done_at is None
    assert _link(conn, mid).removed_at == NOW + 10
    assert _sync(conn, fake, NOW + 20)[0].ops == []
    assert reminders.relink(conn, mid)
    p, _ = _sync(conn, fake, NOW + 30)
    assert [o.op for o in p.ops] == ["create"] and len(fake.items) == 1


# 8. 사람이 넣은 항목은 손대지 않음
def test_foreign_items_untouched(conn, fake):
    fake.items["x-apple-reminder://MINE"] = reminders.Remote("x-apple-reminder://MINE", "우유 사기", "", False, NOW)
    memo.add(conn, "내 메모", NOW, notify=False, origin="top")
    p, _ = _sync(conn, fake)
    assert all(o.rid != "x-apple-reminder://MINE" for o in p.ops)
    assert fake.items["x-apple-reminder://MINE"].title == "우유 사기"


# 10. 크래시 복구
def test_crash_between_create_and_link(conn, fake):
    mid = memo.add(conn, "중복 금지", NOW, notify=False, origin="top")
    fake.crash_after_create = True
    with pytest.raises(RuntimeError):
        _sync(conn, fake)
    assert _link(conn, mid) is None and len(fake.items) == 1
    fake.crash_after_create = False
    p, _ = _sync(conn, fake, NOW + 10)
    assert [o.op for o in p.ops] == ["update"]
    assert len(fake.items) == 1 and _link(conn, mid) is not None


# 11. 대상에서 빠짐
def test_kind_change_deletes(conn, fake):
    mid = memo.add(conn, "note", NOW, notify=False, origin="top")
    _sync(conn, fake)
    memo.edit(conn, mid, None, kind="done", now=NOW + 5)
    p, _ = _sync(conn, fake, NOW + 6)
    assert [o.op for o in p.ops] == ["delete"] and fake.items == {} and _link(conn, mid) is None


# 12. 실패: 쓰기 0·DB 그대로·종료 1 / op 하나 실패하면 다음 회차에 다시
def test_snapshot_failure_changes_nothing(conn, fake, capsys):
    memo.add(conn, "권한 없음", NOW, notify=False, origin="top")
    fake.error = reminders.PERMISSION_DENIED
    assert reminders.run(conn, fake, quiet=True) == 1
    assert fake.calls == [] and reminders.load_links(conn) == {}
    assert "자동화" in capsys.readouterr().err or "Automation" in capsys.readouterr().err
    row = conn.execute("SELECT payload, source FROM event_log WHERE kind = 'reminders_error'").fetchone()
    assert json.loads(row[0])["code"] == "-1743" and row[1] == "reminders"


def test_repeated_failure_is_recorded_once_an_hour(conn, fake, capsys, monkeypatch):
    start = 1_800_000_000 // 3600 * 3600
    fake.error = "timeout"
    for at in range(0, 7200, 300):
        monkeypatch.setattr(reminders.time, "time", lambda: float(start + at))
        assert reminders.run(conn, fake, quiet=True) == 1
    fake.error = "-600"  # 다른 오류는 따로 남김
    assert reminders.run(conn, fake, quiet=True) == 1
    codes = [json.loads(p)["code"] for (p,) in conn.execute("SELECT payload FROM event_log WHERE kind = 'reminders_error' ORDER BY id")]
    assert codes == ["timeout", "timeout", "-600"]
    err = capsys.readouterr().err
    assert "미리알림' 제어를 묻는 창" in err or "may control Reminders" in err


def test_failed_op_retried_next_round(conn, fake):
    mid = memo.add(conn, "재시도", NOW, notify=False, origin="top")
    fake.fail_ops = {mid}
    _sync(conn, fake)
    assert _link(conn, mid) is None
    fake.fail_ops = set()
    _sync(conn, fake, NOW + 300)
    assert _link(conn, mid) is not None and len(fake.items) == 1


def test_dry_run_writes_nothing(conn, fake):
    mid = memo.add(conn, "보기만", NOW, notify=False, origin="top")
    p, _ = _sync(conn, fake, dry_run=True)
    assert [o.memo_id for o in p.ops] == [mid] and fake.calls == [] and reminders.load_links(conn) == {}


def test_purge_only_linked(conn, fake):
    fake.items["x-apple-reminder://MINE"] = reminders.Remote("x-apple-reminder://MINE", "내 것", "", False, NOW)
    memo.add(conn, "a", NOW, notify=False, origin="top")
    _sync(conn, fake)
    assert reminders.purge(conn, fake) == (1, 0)
    assert list(fake.items) == ["x-apple-reminder://MINE"] and reminders.load_links(conn) == {}


def test_due_from_until(conn, fake):
    mid = memo.add(conn, "기한 있음", NOW, until=NOW + 86400, notify=False, origin="top")
    _sync(conn, fake)
    assert fake.due[_link(conn, mid).rid] == NOW + 86400


# 비동기 실행: 저장을 막지 않음
def test_kick_spawns_detached_and_never_raises(conn, monkeypatch, _no_detached_reminders):
    mid = memo.add(conn, "바로 반영", NOW, origin="top")
    assert len(_no_detached_reminders) == 1
    assert _no_detached_reminders[0][-3:] == ["reminders", "sync", "--quiet"]
    assert (store.data_dir() / "reminders.dirty").exists()

    def boom(argv):
        raise OSError("no exec")
    monkeypatch.setattr(reminders, "_spawn", boom)
    memo.done(conn, mid, NOW + 1)  # 띄우기가 실패해도 저장은 됨
    assert memo.get(conn, mid).done_at == NOW + 1


def test_spawn_is_detached(monkeypatch):
    """_spawn 자체: 새 세션·입출력 없음 (Popen 은 가짜, 실제로 띄우지 않음)."""
    seen = []
    monkeypatch.setattr(reminders.subprocess, "Popen", lambda args, **kw: seen.append((args, kw)))
    reminders._popen_detached(["x"])
    assert seen[0][1]["start_new_session"] is True and seen[0][1]["stdin"] == subprocess.DEVNULL


def test_kick_skips_agent_memo(conn, _no_detached_reminders):
    memo.add(conn, "세션 메모", NOW, author="sess-x")
    assert _no_detached_reminders == []


def test_existing_tests_never_reach_popen(conn, monkeypatch):
    """리뷰 ⑨: 켜진 DB 에서 notify 를 끄지 않은 편집·닫기를 해도 실제 프로세스 생성까지 가지 않음."""
    called = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: called.append(a))
    mid = memo.add(conn, "a", NOW, origin="top")
    memo.edit(conn, mid, "b", now=NOW + 1)
    memo.done(conn, mid, NOW + 2)
    assert called == []


def test_osa_refuses_under_pytest(monkeypatch):
    """리뷰 ⑨ 2중 방어: pytest 환경을 물려받은 프로세스는 osascript 를 부르지 않음."""
    called = []
    monkeypatch.setattr(reminders_osa.subprocess, "run", lambda *a, **k: called.append(a))
    with pytest.raises(reminders.ReminderError) as e:
        reminders_osa.OsaAdapter().snapshot("stoner")
    assert e.value.args[0] == "refused-under-pytest" and called == []


def test_lock_busy_returns_quickly(conn, fake):
    import fcntl
    import os
    lock, _ = reminders._paths()
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        memo.add(conn, "잠김", NOW, notify=False, origin="top")
        assert reminders.run(conn, fake, quiet=True) == 0 and fake.calls == []
    finally:
        os.close(fd)


def test_dirty_runs_again(conn, fake):
    memo.add(conn, "a", NOW, notify=False, origin="top")
    _, dirty = reminders._paths()
    orig = fake.snapshot
    seen = []

    def snap(name, create=True):
        seen.append(1)
        if len(seen) == 1:
            dirty.touch()  # 돌리는 중에 메모가 또 바뀜
        return orig(name, create)
    fake.snapshot = snap
    assert reminders.run(conn, fake, quiet=True) == 0
    assert len(seen) == 2


# 15. 꺼져 있으면 기존 동작 그대로
def test_off_no_effect(monkeypatch):
    c = store.connect()
    calls = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: calls.append(a))
    sys.modules.pop("stoner.reminders_osa", None)
    mid = memo.add(c, "꺼짐", NOW)
    memo.edit(c, mid, "꺼짐2", now=NOW + 1)
    memo.done(c, mid, NOW + 2)
    assert calls == []
    assert c.execute("SELECT COUNT(*) FROM reminder_link").fetchone()[0] == 0
    assert "stoner.reminders_osa" not in sys.modules
    assert reminders.main("sync", quiet=True) == 0  # 꺼져 있으면 미리알림을 부르지 않음


def test_cli_off_message(capsys):
    assert reminders.main("sync") == 0
    assert "install-reminders" in capsys.readouterr().out


# 13. osascript: 고정 스크립트 + argv JSON, 본문은 스크립트에 안 들어감
@pytest.fixture
def allow_osa(monkeypatch):
    """subprocess.run 을 가짜로 바꾼 어댑터 테스트만 같은 프로세스 안에서 pytest 거부를 풂."""
    monkeypatch.setattr(reminders_osa, "ALLOW_UNDER_PYTEST", True)


def test_osa_argv_only(monkeypatch, allow_osa):
    seen = []

    def fake_run(argv, **kw):
        seen.append(argv)
        if argv[2] in ("read", "peek"):
            out = {"list": "L", "entries": [{"rid": "x-apple-reminder://A", "title": "t", "notes": "stoner #1",
                                             "done": True, "modified": NOW}]}
        else:
            out = [{"memo": 1, "rid": "x-apple-reminder://B", "ok": True, "error": ""}]
        return subprocess.CompletedProcess(argv, 0, json.dumps(out), "")
    monkeypatch.setattr(reminders_osa.subprocess, "run", fake_run)
    a = reminders_osa.OsaAdapter()
    list_id, items = a.snapshot("stoner")
    assert list_id == "L" and items["x-apple-reminder://A"].done is True
    evil = 'x" & (do shell script "rm -rf ~") & "\nend tell'
    res = a.apply("stoner", [reminders.Op("create", 1, "", evil, "stoner #1", None, False)])
    assert res == [reminders.Result(1, "x-apple-reminder://B", True, "")]
    argv = seen[-1]
    assert argv[:4] == ["/usr/bin/osascript", str(reminders_osa.SCRIPT), "write", "stoner"]
    assert json.loads(argv[4])[0]["title"] == evil and json.loads(argv[4])[0]["due"] == -1
    assert evil not in reminders_osa.SCRIPT.read_text()
    a.snapshot("stoner", create=False)  # 미리보기: 목록이 없어도 만들지 않는 peek
    assert seen[-1][2] == "peek"
    assert seen[0][2] == "read"


@pytest.mark.parametrize("stderr, code", [("execution error: Not authorized to send Apple events to Reminders. (-1743)",
                                           "-1743"), ("execution error: stoner: duplicate list (9001)", "9001"),
                                          ("boom", "exit:1")])
def test_osa_errors(monkeypatch, allow_osa, stderr, code):
    monkeypatch.setattr(reminders_osa.subprocess, "run",
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", stderr))
    with pytest.raises(reminders.ReminderError) as e:
        reminders_osa.OsaAdapter().snapshot("stoner")
    assert e.value.args[0] == code


def test_osa_timeout(monkeypatch, allow_osa):
    def slow(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw["timeout"])
    monkeypatch.setattr(reminders_osa.subprocess, "run", slow)
    with pytest.raises(reminders.ReminderError) as e:
        reminders_osa.OsaAdapter().snapshot("stoner")
    assert e.value.args[0] == "timeout"


def test_script_packaged():
    assert reminders_osa.SCRIPT.is_file()
    text = reminders_osa.SCRIPT.read_text()
    assert "on run argv" in text and "do shell script" not in text


# 14. launchd plist
def test_plist_shape(monkeypatch, tmp_path):
    from stoner import install
    path, data = install.reminders_plist(300)
    base = install.schedule_plist(0)
    assert path.name == "dev.stoner.reminders.plist"
    assert data["ProgramArguments"][1:] == ["reminders", "sync", "--quiet"]
    assert data["StartInterval"] == 300 and data["Umask"] == 0o077 and data["RunAtLoad"] is True
    assert data["EnvironmentVariables"] == base["EnvironmentVariables"]


def test_install_dry_run_writes_nothing(monkeypatch, capsys):
    from stoner import install
    monkeypatch.setattr(install, "LAUNCH_AGENTS", store.data_dir() / "LaunchAgents")
    calls = []
    monkeypatch.setattr(install.subprocess, "run", lambda *a, **k: calls.append(a))
    install.install_reminders(300, dry_run=True, uninstall=False)
    assert calls == []
    assert not reminders.enabled(store.connect())
