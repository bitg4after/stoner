"""PR #174 Codex 3차 리뷰 3건 회귀 테스트 (모두 '원격 생성 직후 연결 기록 전 중단')."""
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


def _crash(conn, fake, now=NOW):
    fake.crash_after_create = True
    with pytest.raises(RuntimeError):
        _sync(conn, fake, now)
    fake.crash_after_create = False


def _pending_count(conn):
    return conn.execute("SELECT COUNT(*) FROM reminder_create").fetchone()[0]


# ③ 고아 정리 삭제도 표식이 정확히 하나일 때만 (사용자 복사본 보호)
def _copy(fake, rid, title):
    src = fake.items[rid]
    fake.items["x-apple-reminder://COPY"] = reminders.Remote("x-apple-reminder://COPY", title, src.notes, False, NOW + 50)
    fake.where["x-apple-reminder://COPY"] = fake.where[rid]


def test_orphan_cleanup_holds_when_marker_duplicated(conn, fake):
    mid = memo.add(conn, "복사될 메모", NOW, notify=False, origin="top")
    _crash(conn, fake)
    _copy(fake, next(iter(fake.items)), "사용자 복사본")
    memo.edit(conn, mid, None, kind="done", now=NOW + 5)
    p, _ = _sync(conn, fake, NOW + 10)
    assert [o for o in p.ops if o.op == "delete"] == []
    assert len(fake.items) == 2                       # 원본·복사본 모두 남음
    assert _pending_count(conn) == 1                  # 표식도 남겨 둠 (보류)


def test_stale_list_cleanup_holds_when_marker_duplicated(conn, fake):
    memo.add(conn, "목록 바뀌기 전 복사", NOW, notify=False, origin="top")
    _crash(conn, fake)
    _copy(fake, next(iter(fake.items)), "사용자 복사본")
    with conn:
        store.set_setting(conn, reminders.LIST, "B")
    _sync(conn, fake, NOW + 10)
    old = [r for r, w in fake.where.items() if w == "stoner" and r in fake.items]
    assert len(old) == 2                              # 옛 목록의 둘 다 남음
    in_b = [r for r, w in fake.where.items() if w == "B" and r in fake.items]
    assert in_b == []                                 # 보류 중엔 새 목록에도 만들지 않음


def test_purge_holds_when_marker_duplicated(conn, fake):
    memo.add(conn, "purge 복사", NOW, notify=False, origin="top")
    _crash(conn, fake)
    _copy(fake, next(iter(fake.items)), "사용자 복사본")
    removed, failed = reminders.purge(conn, fake)
    assert len(fake.items) == 2 and failed == 1 and _pending_count(conn) == 1


def test_orphan_cleanup_single_match_still_deletes(conn, fake):
    mid = memo.add(conn, "하나뿐", NOW, notify=False, origin="top")
    _crash(conn, fake)
    memo.edit(conn, mid, None, kind="done", now=NOW + 5)
    _sync(conn, fake, NOW + 10)
    assert fake.items == {} and _pending_count(conn) == 0


# ② 연결 복구 때 완료 상태가 다르면 완료 쪽을 따름 (사용자 체크를 되돌리지 않음)
def test_recover_keeps_user_done_and_pulls_it(conn, fake):
    mid = memo.add(conn, "만든 뒤 멈춤", NOW, notify=False, origin="top")
    _crash(conn, fake)
    rid = next(iter(fake.items))
    fake.user_edit(rid, done=True)
    _sync(conn, fake, NOW + 200)                      # 복구 회차
    assert fake.items[rid].done is True
    assert _link(conn, mid).rid == rid
    _sync(conn, fake, NOW + 300)                      # 다음 회차
    assert fake.items[rid].done is True               # 체크가 풀리지 않음
    assert memo.get(conn, mid).done_at is not None    # 메모도 완료로
    _sync(conn, fake, NOW + 400)
    assert fake.items[rid].done is True


def test_recover_same_state_unchanged(conn, fake):
    mid = memo.add(conn, "상태 같음", NOW, notify=False, origin="top")
    _crash(conn, fake)
    rid = next(iter(fake.items))
    _sync(conn, fake, NOW + 200)
    _sync(conn, fake, NOW + 300)
    assert fake.items[rid].done is False and memo.get(conn, mid).done_at is None
    assert len(fake.items) == 1


# ① 이미 연결된 메모를 목록 이동 중 만든 직후 멈춤 → 새 목록에 하나만
def test_linked_list_move_crash_no_duplicate(conn, fake):
    mid = memo.add(conn, "연결된 채로 이동", NOW, notify=False, origin="top")
    _sync(conn, fake)
    old_rid = _link(conn, mid).rid
    with conn:
        store.set_setting(conn, reminders.LIST, "B")
    _crash(conn, fake, NOW + 10)                      # B 에 만든 직후 멈춤 (연결은 아직 A)
    assert _link(conn, mid).rid == old_rid
    _sync(conn, fake, NOW + 20)
    in_b = [r for r, w in fake.where.items() if w == "B" and r in fake.items]
    assert len(in_b) == 1
    assert _link(conn, mid).rid == in_b[0]
    assert _pending_count(conn) == 0
    _sync(conn, fake, NOW + 30)
    assert len([r for r, w in fake.where.items() if w == "B" and r in fake.items]) == 1


def test_linked_list_move_crash_duplicate_marker_holds(conn, fake):
    mid = memo.add(conn, "이동 중 복사", NOW, notify=False, origin="top")
    _sync(conn, fake)
    old_rid = _link(conn, mid).rid
    with conn:
        store.set_setting(conn, reminders.LIST, "B")
    _crash(conn, fake, NOW + 10)
    b_rid = next(r for r, w in fake.where.items() if w == "B")
    _copy(fake, b_rid, "사용자 복사본")
    p, _ = _sync(conn, fake, NOW + 20)
    assert [o for o in p.ops if o.op == "create"] == []
    assert len([r for r, w in fake.where.items() if w == "B" and r in fake.items]) == 2
    assert _link(conn, mid).rid == old_rid            # 보류: 연결도 그대로
