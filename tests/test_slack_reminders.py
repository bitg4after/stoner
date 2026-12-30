"""Slack 자동 메모의 미리알림 동의·노출 범위·경합 검사. 실제 앱 대신 메모리 어댑터 사용."""
from datetime import datetime, timezone

import pytest

from stoner import mailbox, memo, reminders, slack_memo, store
from tests.test_reminders import FakeAdapter, NOW

URL = "https://example.slack.com/archives/C0123456789/p1800000000000000"
DUE = NOW + 3600


@pytest.fixture
def conn(monkeypatch):
    monkeypatch.setattr(reminders.time, "time", lambda: NOW)
    monkeypatch.setattr(slack_memo, "_thread", lambda c, url: ("same", False))
    c = store.connect()
    with c:
        store.set_setting(c, reminders.ENABLED, "1")
        store.set_setting(c, "slack_memos", "reminders")
        mailbox.send(c, subject="watch · slack · 1234 · 1", sender="stoner", kind="event", to_type="role",
                     to_value="dispatcher", body="mention · " + URL, now=NOW)
    return c


def _save(conn):
    return slack_memo.save(conn, url=URL, title="비공개 일정", body="민감한 세부 정보", kind="pending",
                           author="dispatcher", now=NOW, remind_at=datetime.fromtimestamp(DUE, timezone.utc).isoformat())


def _change(conn, last, url, now, due=None):
    mailbox.send(conn, subject="watch · slack · 1235 · 1", sender="stoner", kind="event", to_type="role",
                 to_value="dispatcher", body="thread · " + url, now=now)
    return slack_memo.save(conn, url=url, previous_url=last, title="비공개 변경", body="보호할 본문",
                           kind="pending" if due else "done", author="dispatcher", now=now,
                           remind_at=datetime.fromtimestamp(due, timezone.utc).isoformat() if due else None)


def test_only_proven_slack_deadline_syncs_without_content(conn):
    fake = FakeAdapter()
    mid = _save(conn)
    memo.add(conn, "동일 표시만 붙인 에이전트 메모", NOW, author="other", kind="pending",
             source="slack-watch:" + URL, for_user=True, until=DUE, notify=False)
    assert memo.human_ids(conn) == set()
    assert reminders.kick(conn, mid)
    p, _ = reminders.sync_once(conn, fake, NOW)
    assert [op.memo_id for op in p.ops] == [mid]
    rid, item = next(iter(fake.items.items()))
    assert item.title == f"Stoner · Slack #{mid}"
    assert reminders.MARK.fullmatch(item.notes)
    assert fake.due[rid] == DUE
    assert reminders.sync_once(conn, fake, NOW + 1)[0].ops == []
    fake.user_edit(rid, done=True)
    reminders.sync_once(conn, fake, NOW + 2)
    assert memo.get(conn, mid).done_at == NOW + 2
    fake.user_edit(rid, done=False)
    reminders.sync_once(conn, fake, NOW + 3)
    assert memo.get(conn, mid).done_at is None


def test_reschedule_then_cancel_only_updates_linked_reminder(conn):
    fake = FakeAdapter()
    mid = _save(conn)
    reminders.sync_once(conn, fake, NOW)
    rid = next(iter(fake.items))
    update = URL[:-1] + "1"
    assert _change(conn, URL, update, NOW + 10, DUE + 900) == mid
    reminders.sync_once(conn, fake, NOW + 11)
    assert fake.due == {rid: DUE + 900}
    assert fake.items[rid].title == f"Stoner · Slack #{mid}"
    assert _change(conn, update, URL[:-1] + "2", NOW + 20) == mid
    reminders.sync_once(conn, fake, NOW + 21)
    assert len(fake.items) == 1 and fake.items[rid].done


def test_overdue_keeps_completion_sync_without_late_creation(conn, monkeypatch):
    fake = FakeAdapter()
    mid = _save(conn)
    monkeypatch.setattr(reminders.time, "time", lambda: DUE + 1)
    assert reminders.sync_once(conn, fake, DUE + 1)[0].empty()
    monkeypatch.setattr(reminders.time, "time", lambda: NOW)
    reminders.sync_once(conn, fake, NOW)
    fake.user_edit(next(iter(fake.items)), done=True, modified=DUE + 10)
    monkeypatch.setattr(reminders.time, "time", lambda: DUE + 11)
    reminders.sync_once(conn, fake, DUE + 11)
    assert memo.get(conn, mid).done_at == DUE + 11


def test_changed_content_loses_sync_privileges(conn):
    fake = FakeAdapter()
    mid = _save(conn)
    reminders.sync_once(conn, fake, NOW)
    rid = next(iter(fake.items))
    memo.edit(conn, mid, "검증되지 않은 내용", until=DUE + 50, now=NOW + 5, notify=False)
    fake.user_edit(rid, done=True)
    assert reminders.sync_once(conn, fake, NOW + 6)[0].empty()
    assert fake.due == {rid: DUE}
    assert memo.get(conn, mid).done_at is None


@pytest.mark.parametrize("key,value", [("slack_memos", "off"), ("slack_memos", "on"), (reminders.ENABLED, "0")])
def test_both_settings_required(conn, key, value):
    mid = _save(conn)
    with conn:
        store.set_setting(conn, key, value)
    assert not reminders.kick(conn, mid)
    assert reminders.sync_once(conn, FakeAdapter(), NOW)[0].empty()


@pytest.mark.parametrize("kind", ["note", "pending"])
def test_no_deadline_means_no_reminder_even_with_opt_in(conn, kind):
    mid = slack_memo.save(conn, url=URL, title="참고", body="기한 없음", kind=kind, author="dispatcher", now=NOW)
    assert not reminders.kick(conn, mid)
    assert reminders.sync_once(conn, FakeAdapter(), NOW)[0].empty()


@pytest.mark.parametrize("field,value", [("body", "변조"), ("until_at", DUE + 5), ("kind", "approved")])
def test_untrusted_edit_never_syncs(conn, field, value):
    mid = _save(conn)
    with conn:
        conn.execute(f"UPDATE memo SET {field} = ? WHERE id = ?", (value, mid))
    assert reminders.sync_once(conn, FakeAdapter(), NOW)[0].empty()


@pytest.mark.parametrize("pull", [False, True])
def test_opt_out_between_plan_and_apply_blocks_push_and_pull(conn, monkeypatch, pull):
    fake = FakeAdapter()
    mid = _save(conn)
    if pull:
        reminders.sync_once(conn, fake, NOW)
        fake.user_edit(next(iter(fake.items)), done=True)
    original = reminders.plan

    def revoke_after_plan(*args, **kwargs):
        plan = original(*args, **kwargs)
        assert plan.pulls if pull else plan.ops
        with conn:
            store.set_setting(conn, "slack_memos", "off")
        return plan

    monkeypatch.setattr(reminders, "plan", revoke_after_plan)
    reminders.sync_once(conn, fake, NOW + 1)
    assert memo.get(conn, mid).done_at is None
    assert len(fake.calls) == int(pull)


def test_opt_out_preserves_interrupted_creation_and_human_sync(conn):
    fake = FakeAdapter()
    mid = _save(conn)
    fake.crash_after_create = True
    with pytest.raises(RuntimeError, match="crash"):
        reminders.sync_once(conn, fake, NOW)
    fake.crash_after_create = False
    rid = next(iter(fake.items))
    with conn:
        store.set_setting(conn, "slack_memos", "off")
        store.set_setting(conn, reminders.LIST, "다른 목록")
    human = memo.add(conn, "직접 작성", NOW + 1, origin="top", notify=False)
    p, _ = reminders.sync_once(conn, fake, NOW + 2)
    assert [op.memo_id for op in p.ops] == [human]
    assert rid in fake.items
    assert conn.execute("SELECT memo_id FROM reminder_create").fetchone() == (mid,)


def test_pre_visibility_check_memo_is_preserved_but_not_synced(conn):
    import json
    mid = _save(conn)
    item = memo.get(conn, mid)
    legacy = memo.body_hash(json.dumps([item.body, item.source, item.kind, DUE], ensure_ascii=False))
    with conn:
        conn.execute("UPDATE memo SET origin_hash=? WHERE id=?", (legacy, mid))
    assert not slack_memo.reminder_ids(conn)
    assert reminders.sync_once(conn, FakeAdapter(), NOW)[0].empty()
    assert memo.get(conn, mid).body == item.body
