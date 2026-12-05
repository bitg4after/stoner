"""PR #174 Codex 1차 리뷰 9건 회귀 테스트 (⑨ 은 test_reminders 의 spawn·pytest 거부 테스트와 conftest)."""
import pytest

from stoner import memo, reminders, store
from tests.test_reminders import NOW, FakeAdapter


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


def _link(conn, mid):
    return reminders.load_links(conn).get(mid)


# ① 작성 근거는 보낼 본문 버전에 묶임
def test_non_human_edit_drops_evidence(conn, fake):
    mid = memo.add(conn, "사람이 쓴 첫 줄", NOW, notify=False, origin="top")
    _sync(conn, fake)
    assert len(fake.items) == 1
    memo.edit(conn, mid, "MCP 가 바꾼 본문", now=NOW + 5)  # origin 없이 고침 (Python MCP 편집과 같음)
    p, _ = _sync(conn, fake, NOW + 6)
    assert p.ops == []  # 2차 리뷰 ②: 근거가 없으면 지우지 않고 보류 (새 본문도 안 보냄)
    assert all("MCP" not in r.title for r in fake.items.values())


def test_rust_style_edit_drops_evidence(conn, fake):
    mid = memo.add(conn, "사람", NOW, notify=False, origin="top")
    with conn:  # Rust MCP memo_edit 와 같은 SQL (origin 칸을 모름)
        conn.execute("UPDATE memo SET body = ?, changed_at = ? WHERE id = ?", ("에이전트 본문", NOW + 1, mid))
    p, _ = _sync(conn, fake, NOW + 2)
    assert p.ops == []


def test_human_edit_keeps_evidence(conn, fake):
    mid = memo.add(conn, "사람", NOW, notify=False, origin="top")
    _sync(conn, fake)
    memo.edit(conn, mid, "사람이 고침", now=NOW + 5, origin="terminal")
    _sync(conn, fake, NOW + 6)
    assert [r.title for r in fake.items.values()] == ["사람이 고침"]


def test_kind_only_edit_keeps_evidence(conn, fake):
    mid = memo.add(conn, "사람", NOW, notify=False, origin="top")
    memo.edit(conn, mid, None, kind="pending", now=NOW + 1)  # 본문은 그대로
    p, _ = _sync(conn, fake, NOW + 2)
    assert [o.memo_id for o in p.ops] == [mid]


def test_legacy_channel_memo_needs_same_body(conn, fake):
    """origin 이 없던 옛 채널 /memo 메모: inbound 원문에 지금 본문이 그대로 있어야 사람 메모."""
    with conn:
        a = conn.execute("INSERT INTO memo (body, created_at) VALUES ('그대로', ?)", (NOW,)).lastrowid
        b = conn.execute("INSERT INTO memo (body, created_at) VALUES ('나중에 바뀜', ?)", (NOW,)).lastrowid
        for i, (mid, text) in enumerate([(a, "/memo 그대로"), (b, "/memo 원래 글")]):
            conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, status, memo_id, "
                         "received_at) VALUES ('telegram', ?, 't', 'u', ?, 'memo', ?, ?)", (f"e{i}", text, mid, NOW))
    assert memo.human_ids(conn) == {a}


def test_top_origin_requires_person(monkeypatch):
    from stoner import guard_exception, top
    monkeypatch.setattr(guard_exception, "person_at_terminal", lambda: False)
    assert top.memo_origin() is None
    monkeypatch.setattr(guard_exception, "person_at_terminal", lambda: True)
    assert top.memo_origin() == "top"


# ② 제목의 자격 증명 가림
@pytest.mark.parametrize("secret", [
    "Bearer " + "Ab9" * 8,
    "api_key=" + "Zx7" * 8,
    "AKIA" + "ABCDEFGHIJKLMNOP",
    "ghp_" + "a1" * 12,
    "eyJ" + "abcdefgh" + "." + "ijklmnop" + "." + "qrstuv",
    "x" * 4 + "Q9" * 20,  # 이름 없는 긴 토큰
])
def test_title_masks_credentials(conn, fake, secret, capsys):
    mid = memo.add(conn, f"배포 키 {secret} 확인", NOW, notify=False, origin="top")
    fake.fail_ops = {mid}
    reminders.run(conn, fake, quiet=False)
    sent = [o.title for call in fake.calls for o in call]
    assert sent and all(secret not in t for t in sent)
    out = capsys.readouterr()
    assert secret not in out.out + out.err


# ③ 목록 변경은 삭제가 아님
def test_list_change_is_not_user_delete(conn, fake):
    mid = memo.add(conn, "옮겨질 메모", NOW, notify=False, origin="top")
    _sync(conn, fake)
    old = _link(conn, mid)
    with conn:
        store.set_setting(conn, reminders.LIST, "다른목록")
    p, _ = _sync(conn, fake, NOW + 10)
    new = _link(conn, mid)
    assert new is not None and new.removed_at is None and new.list_id != old.list_id
    assert fake.where[new.rid] == "다른목록"
    assert [o.op for o in p.ops] == ["create"]


def test_script_uses_default_account():
    from stoner import reminders_osa
    text = reminders_osa.SCRIPT.read_text()
    assert "default account" in text
    assert "every list whose name is listName" not in text  # 앱 전체에서 찾지 않음


# ④ 다른 DB 의 같은 번호 메모와 섞이지 않음
def test_two_databases_same_list(tmp_path, monkeypatch, fake):
    def db(name):
        monkeypatch.setenv("STONER_DB", str(tmp_path / f"{name}.sqlite"))
        c = store.connect()
        with c:
            store.set_setting(c, reminders.ENABLED, "1")
        return c
    a = db("a")
    ma = memo.add(a, "A 의 메모", NOW, notify=False, origin="top")
    _sync(a, fake)
    rid_a = _link(a, ma).rid
    fake.user_edit(rid_a, done=True, modified=NOW + 50)
    b = db("b")
    mb = memo.add(b, "B 의 무관한 메모", NOW, notify=False, origin="top")
    assert ma == mb == 1
    _sync(b, fake, NOW + 100)
    assert memo.get(b, mb).done_at is None          # B 메모가 닫히지 않음
    assert fake.items[rid_a].title == "A 의 메모"   # A 항목 제목이 바뀌지 않음
    assert _link(b, mb).rid != rid_a


def test_recovery_needs_unique_token_and_never_pulls(conn, fake):
    mid = memo.add(conn, "복구", NOW, notify=False, origin="top")
    fake.crash_after_create = True
    with pytest.raises(RuntimeError):
        _sync(conn, fake)
    fake.crash_after_create = False
    rid = next(iter(fake.items))
    fake.user_edit(rid, done=True, modified=NOW + 5)  # 복구 전 체크된 상태
    p, _ = _sync(conn, fake, NOW + 10)
    assert p.pulls == [] and memo.get(conn, mid).done_at is None
    assert _link(conn, mid).rid == rid and len(fake.items) == 1


def test_recovery_ambiguous_does_not_link(conn, fake):
    mid = memo.add(conn, "복구", NOW, notify=False, origin="top")
    fake.crash_after_create = True
    with pytest.raises(RuntimeError):
        _sync(conn, fake)
    fake.crash_after_create = False
    r = next(iter(fake.items.values()))
    fake.items["x-apple-reminder://COPY"] = reminders.Remote("x-apple-reminder://COPY", r.title, r.notes, False, NOW)
    _sync(conn, fake, NOW + 10)
    assert _link(conn, mid) is None or _link(conn, mid).rid not in (r.rid, "x-apple-reminder://COPY")


# ⑤ 적용 직전에 다시 확인
def test_pull_rechecks_kind_in_transaction(conn, fake, monkeypatch):
    mid = memo.add(conn, "체크될 메모", NOW, notify=False, origin="top")
    _sync(conn, fake)
    fake.user_edit(_link(conn, mid).rid, done=True, modified=NOW + 50)
    real_plan = reminders.plan

    def plan_then_change(*a, **k):
        p = real_plan(*a, **k)
        with conn:  # 계획 뒤·적용 전에 다른 연결이 approved 로 바꿈
            conn.execute("UPDATE memo SET kind = 'approved', changed_at = ? WHERE id = ?", (NOW + 60, mid))
        return p
    monkeypatch.setattr(reminders, "plan", plan_then_change)
    _sync(conn, fake, NOW + 70)
    assert memo.get(conn, mid).done_at is None


def test_stale_title_op_dropped(conn, fake, monkeypatch):
    mid = memo.add(conn, "처음", NOW, notify=False, origin="top")
    _sync(conn, fake)
    memo.edit(conn, mid, "둘째", now=NOW + 5, origin="top")
    real_plan = reminders.plan

    def plan_then_change(*a, **k):
        p = real_plan(*a, **k)
        memo.edit(conn, mid, "셋째", now=NOW + 7, origin="top", notify=False)
        return p
    monkeypatch.setattr(reminders, "plan", plan_then_change)
    _sync(conn, fake, NOW + 8)
    assert all(r.title != "둘째" for r in fake.items.values())


# ⑥ 미리보기는 쓰지 않음
def test_dry_run_relink_writes_nothing(conn, fake, monkeypatch, capsys):
    mid = memo.add(conn, "a", NOW, notify=False, origin="top")
    _sync(conn, fake)
    monkeypatch.setattr("stoner.reminders_osa.OsaAdapter", lambda: fake)
    reminders.main("sync", dry_run=True, relink_id=mid, quiet=True)
    assert _link(conn, mid) is not None


def test_dry_run_relink_when_off(fake, monkeypatch):
    c = store.connect()
    with c:
        c.execute("INSERT INTO reminder_link (memo_id, reminder_id, list_id, pushed_hash, pushed_at) "
                  "VALUES (1, 'r', 'L', 'h', 0)")
    reminders.main("sync", dry_run=True, relink_id=1, quiet=True)
    assert c.execute("SELECT COUNT(*) FROM reminder_link").fetchone()[0] == 1


def test_dry_run_does_not_create_list(conn, fake):
    with conn:
        store.set_setting(conn, reminders.LIST, "없는목록")
    memo.add(conn, "a", NOW, notify=False, origin="top")
    _sync(conn, fake, dry_run=True)
    assert fake.snapshots[-1] == ("없는목록", False) and "없는목록" not in fake.lists


# ⑦ 항목별 실패
def test_failed_ops_exit_nonzero_and_back_off(conn, fake):
    mid = memo.add(conn, "늘 실패", NOW, notify=False, origin="top")
    fake.fail_ops = {mid}
    assert reminders.run(conn, fake, quiet=True) == 2  # op 일부 실패는 0 이 아님
    with conn:
        conn.execute("DELETE FROM reminder_fail")
    reminders.sync_once(conn, fake, NOW)
    n = len(fake.calls)
    reminders.sync_once(conn, fake, NOW + 1)  # 바로 다음 회차는 미룸
    assert len(fake.calls) == n
    row = conn.execute("SELECT count, error FROM reminder_fail WHERE memo_id = ?", (mid,)).fetchone()
    assert row[0] >= 1 and row[1] == "-10000"


def test_failure_cleared_on_success(conn, fake):
    mid = memo.add(conn, "한 번 실패", NOW, notify=False, origin="top")
    fake.fail_ops = {mid}
    _sync(conn, fake)
    fake.fail_ops = set()
    _sync(conn, fake, NOW + 100_000)
    assert _link(conn, mid) is not None
    assert conn.execute("SELECT COUNT(*) FROM reminder_fail").fetchone()[0] == 0


def test_repeated_failure_needs_action(conn, fake, capsys):
    mid = memo.add(conn, "계속 실패", NOW, notify=False, origin="top")
    fake.fail_ops = {mid}
    t = NOW
    for _ in range(reminders.STUCK_AFTER):
        reminders.sync_once(conn, fake, t)
        t += 100_000
    assert conn.execute("SELECT COUNT(*) FROM event_log WHERE kind = 'reminders_stuck'").fetchone()[0] >= 1


def test_purge_keeps_links_that_failed(conn, fake):
    a = memo.add(conn, "a", NOW, notify=False, origin="top")
    b = memo.add(conn, "b", NOW, notify=False, origin="top")
    _sync(conn, fake)
    gone = _link(conn, b).rid
    del fake.items[gone]  # b 는 이미 없음 → 지운 것으로
    fake.fail_ops = {a}
    assert reminders.purge(conn, fake) == (1, 1)  # (정리, 실패)
    assert _link(conn, a) is not None and _link(conn, b) is None


# ⑧ launchd 등록 실패면 켜지 않음
def _install_env(monkeypatch, tmp_path, ok: bool):
    from stoner import install
    monkeypatch.setattr(install, "LAUNCH_AGENTS", tmp_path / "LaunchAgents")
    calls = []

    def run(argv, **kw):
        import subprocess
        calls.append(argv)
        rc = 0 if ok or argv[1] != "bootstrap" else 5
        return subprocess.CompletedProcess(argv, rc, "", "" if rc == 0 else "Bootstrap failed: 5")
    monkeypatch.setattr(install.subprocess, "run", run)
    return install, calls


def test_install_failure_keeps_off(monkeypatch, tmp_path):
    install, _ = _install_env(monkeypatch, tmp_path, ok=False)
    assert install.install_reminders(300, dry_run=False, uninstall=False) is False
    assert not reminders.enabled(store.connect())
    assert not (tmp_path / "LaunchAgents" / "dev.stoner.reminders.plist").exists()


def test_install_success_turns_on(monkeypatch, tmp_path):
    install, _ = _install_env(monkeypatch, tmp_path, ok=True)
    assert install.install_reminders(300, dry_run=False, uninstall=False) is True
    assert reminders.enabled(store.connect())


def test_reinstall_failure_restores_previous(monkeypatch, tmp_path):
    install, _ = _install_env(monkeypatch, tmp_path, ok=True)
    install.install_reminders(300, dry_run=False, uninstall=False)
    plist = tmp_path / "LaunchAgents" / "dev.stoner.reminders.plist"
    before = plist.read_bytes()
    import subprocess
    boots = []

    def run(argv, **kw):  # 새 등록만 실패, 이전 등록으로 되돌리는 bootstrap 은 성공
        if argv[1] == "bootstrap":
            boots.append(argv)
            rc = 5 if len(boots) == 1 else 0
            return subprocess.CompletedProcess(argv, rc, "", "Bootstrap failed: 5" if rc else "")
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(install.subprocess, "run", run)
    assert install.install_reminders(600, dry_run=False, uninstall=False) is False
    assert len(boots) == 2
    assert plist.read_bytes() == before and reminders.enabled(store.connect())
