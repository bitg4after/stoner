"""PR #174 Codex 2차 리뷰 8건 회귀 테스트."""
import subprocess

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


# ② 업그레이드 첫 동기화가 기존 미리알림을 지우지 않음 (가장 위험: 사용자 실데이터)
def test_upgrade_without_hash_holds_not_deletes(conn, fake):
    mid = memo.add(conn, "이전 버전에서 연결된 사람 메모", NOW, notify=False, origin="top")
    _sync(conn, fake)
    with conn:  # 이전 버전 DB 모양: origin 은 있지만 origin_hash 칸이 비어 있음
        conn.execute("UPDATE memo SET origin_hash = NULL WHERE id = ?", (mid,))
    p, _ = _sync(conn, fake, NOW + 10)
    assert [o for o in p.ops if o.op == "delete"] == []
    assert len(fake.items) == 1 and _link(conn, mid) is not None


def test_unproven_edit_holds_without_leaking(conn, fake):
    mid = memo.add(conn, "사람이 쓴 첫 줄", NOW, notify=False, origin="top")
    _sync(conn, fake)
    memo.edit(conn, mid, "MCP 가 바꾼 본문", now=NOW + 5)
    p, _ = _sync(conn, fake, NOW + 6)
    assert p.ops == []                                   # 지우지도, 새 본문을 보내지도 않음
    assert [r.title for r in fake.items.values()] == ["사람이 쓴 첫 줄"]


def test_kind_change_still_deletes(conn, fake):
    mid = memo.add(conn, "note", NOW, notify=False, origin="top")
    _sync(conn, fake)
    memo.edit(conn, mid, None, kind="done", now=NOW + 5)
    p, _ = _sync(conn, fake, NOW + 6)
    assert [o.op for o in p.ops] == ["delete"]


# ① 본문을 직접 준 편집만 새 근거
def test_until_only_edit_does_not_grant_proof(conn, fake):
    mid = memo.add(conn, "세션이 쓴 본문", NOW, author="sess", notify=False)
    memo.edit(conn, mid, None, until=NOW + 86400, now=NOW + 1, origin="terminal")
    assert memo.human_ids(conn, [mid]) == set()
    mid2 = memo.add(conn, "근거 없는 본문", NOW, notify=False)
    memo.edit(conn, mid2, None, kind="pending", now=NOW + 1, origin="top")
    assert memo.human_ids(conn, [mid2]) == set()


def test_legacy_channel_exact_body(conn):
    with conn:
        a = conn.execute("INSERT INTO memo (body, created_at) VALUES ('우유', ?)", (NOW,)).lastrowid
        b = conn.execute("INSERT INTO memo (body, created_at) VALUES ('우유 사기', ?)", (NOW,)).lastrowid
        c = conn.execute("INSERT INTO memo (body, created_at) VALUES ('티켓 있는 메모', ?)", (NOW,)).lastrowid
        for i, (mid, text) in enumerate([(a, "/memo 우유 사기"), (b, "/memo 우유 사기"), (c, "/memo DP-12 티켓 있는 메모")]):
            conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, status, memo_id, "
                         "received_at) VALUES ('telegram', ?, 't', 'u', ?, 'memo', ?, ?)", (f"e{i}", text, mid, NOW))
    assert memo.human_ids(conn) == {b, c}  # '우유' 는 원문의 일부일 뿐 → 아님


# ③ 계정: 기본 계정이 대상임을 안내
def test_install_tells_default_account(monkeypatch, tmp_path, capsys):
    from tests.test_reminders_review import _install_env
    install, _ = _install_env(monkeypatch, tmp_path, ok=True)
    install.install_reminders(300, dry_run=False, uninstall=False)
    out = capsys.readouterr().out
    assert "기본 계정" in out or "default account" in out


# ④ 만든 뒤 연결 전 멈춤: 목록이 바뀌었거나 메모가 대상에서 빠졌을 때
def _crash_create(conn, fake, mid):
    fake.crash_after_create = True
    with pytest.raises(RuntimeError):
        _sync(conn, fake)
    fake.crash_after_create = False
    assert _link(conn, mid) is None and len(fake.items) == 1


def test_crash_then_list_change_no_duplicate(conn, fake):
    mid = memo.add(conn, "목록 바뀜", NOW, notify=False, origin="top")
    _crash_create(conn, fake, mid)
    with conn:
        store.set_setting(conn, reminders.LIST, "B")
    _sync(conn, fake, NOW + 10)
    in_b = [r for r, w in fake.where.items() if w == "B" and r in fake.items]
    assert len(in_b) == 1                                     # B 에 하나만
    assert [r for r, w in fake.where.items() if w == "stoner" and r in fake.items] == []  # A 의 고아는 지움
    assert _link(conn, mid).rid == in_b[0]


def test_crash_then_memo_ineligible_cleans_orphan(conn, fake):
    mid = memo.add(conn, "곧 빠짐", NOW, notify=False, origin="top")
    _crash_create(conn, fake, mid)
    memo.edit(conn, mid, None, kind="done", now=NOW + 5)
    _sync(conn, fake, NOW + 10)
    assert fake.items == {}
    assert conn.execute("SELECT COUNT(*) FROM reminder_create").fetchone()[0] == 0


def test_purge_cleans_pending_creates(conn, fake):
    mid = memo.add(conn, "purge 대상", NOW, notify=False, origin="top")
    _crash_create(conn, fake, mid)
    removed, failed = reminders.purge(conn, fake)
    assert fake.items == {} and failed == 0


# ⑤ 삭제도 적용 직전에 다시 확인
def test_delete_dropped_when_memo_eligible_again(conn, fake, monkeypatch):
    mid = memo.add(conn, "note", NOW, notify=False, origin="top")
    _sync(conn, fake)
    memo.edit(conn, mid, None, kind="done", now=NOW + 5)
    real_plan = reminders.plan

    def plan_then_change(*a, **k):
        p = real_plan(*a, **k)
        memo.edit(conn, mid, "사람이 다시 고침", kind="note", now=NOW + 7, origin="top", notify=False)
        return p
    monkeypatch.setattr(reminders, "plan", plan_then_change)
    _sync(conn, fake, NOW + 8)
    assert len(fake.items) == 1 and _link(conn, mid) is not None


# ⑥ 미리보기는 dirty 신호도 오류 기록도 안 건드림
def test_dry_run_keeps_dirty_and_no_health(conn, fake):
    _, dirty = reminders._paths()
    dirty.parent.mkdir(parents=True, exist_ok=True)
    dirty.touch()
    fake.error = reminders.PERMISSION_DENIED
    assert reminders.run(conn, fake, quiet=True, dry_run=True) == 1
    assert dirty.exists()
    assert conn.execute("SELECT COUNT(*) FROM event_log WHERE kind = 'reminders_error'").fetchone()[0] == 0


# ⑦ 일부 삭제 실패면 제거 명령도 실패
def test_purge_counts_and_uninstall_fails(conn, fake, monkeypatch, tmp_path):
    a = memo.add(conn, "a", NOW, notify=False, origin="top")
    memo.add(conn, "b", NOW, notify=False, origin="top")
    _sync(conn, fake)
    fake.fail_ops = {a}
    assert reminders.purge(conn, fake) == (1, 1)
    from tests.test_reminders_review import _install_env
    install, _ = _install_env(monkeypatch, tmp_path, ok=True)
    monkeypatch.setattr("stoner.reminders_osa.OsaAdapter", lambda: fake)
    assert install.install_reminders(300, dry_run=False, uninstall=True, purge=True) is False


# ⑧ 재설치·원복 둘 다 실패하면 켠 채로 두지 않고 알림
def test_reinstall_and_restore_both_fail(monkeypatch, tmp_path, capsys):
    from tests.test_reminders_review import _install_env
    install, _ = _install_env(monkeypatch, tmp_path, ok=True)
    install.install_reminders(300, dry_run=False, uninstall=False)
    assert reminders.enabled(store.connect())

    def run(argv, **kw):
        rc = 5 if argv[1] == "bootstrap" else 0
        return subprocess.CompletedProcess(argv, rc, "", "Bootstrap failed: 5" if rc else "")
    monkeypatch.setattr(install.subprocess, "run", run)
    capsys.readouterr()
    assert install.install_reminders(600, dry_run=False, uninstall=False) is False
    assert not reminders.enabled(store.connect())
    out = capsys.readouterr().out
    assert "복구" in out or "restore" in out
