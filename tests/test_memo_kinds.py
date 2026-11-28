"""메모 종류(approved·pending·done·note)·근거·기한, 종류별 보기, stoner clean 연동 — memo.py · snapshot._apply_memos · gc."""
import time
from pathlib import Path

import pytest

from stoner import classify, gc, gcjudge, memo, snapshot, store
from stoner.classify import ASK, AUTO, Verdict

OWNER = "111"
NOW = 1_800_000_000.0


@pytest.fixture
def conn():
    c = store.connect()
    with c:
        store.set_setting(c, "telegram_allowed_users", OWNER)
    yield c
    c.close()


def channel_message(conn, mid, author=OWNER, forwarded=0, sender="external:telegram", ext=None, at=NOW):
    """stoner listen 이 남기는 기록 흉내: message(발신 external:<채널>) + inbound(채널 원문, at 에 받음)."""
    with conn:
        conn.execute("INSERT INTO message (id, kind, sender, to_type, to_value, body, state, created_at) "
                     "VALUES (?, 'handoff', ?, 'session', 'd1', '해도 됨', 'submitted', ?)", (mid, sender, at))
        conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, forwarded, status, "
                     "message_id, received_at) VALUES ('telegram', ?, '55', ?, '해도 됨', ?, 'routed', ?, ?)",
                     (ext or f"55:{mid}", author, forwarded, mid, at))


def legacy(conn, body, done_at=None, path=None, unit=None):
    """종류 칸이 생기기 전에 남은 메모 (본문 머리표만 있음)."""
    with conn:
        return conn.execute("INSERT INTO memo (body, work_unit_id, worktree_path, created_at, done_at) "
                            "VALUES (?, ?, ?, ?, ?)", (body, unit, path, NOW - 60, done_at)).lastrowid


# ---------- 종류·근거 ----------

def test_approved_needs_a_message_the_user_sent_on_a_channel(conn):
    with pytest.raises(ValueError, match="--source"):
        memo.add(conn, "배포까지 진행", NOW, kind="approved")
    with pytest.raises(ValueError, match="#nope"):
        memo.add(conn, "배포까지 진행", NOW, kind="approved", source="nope")
    channel_message(conn, "fwd00001", forwarded=1)
    channel_message(conn, "other001", author="999")
    channel_message(conn, "sess0001", sender="c1-session")
    for bad in ("fwd00001", "other001", "sess0001"):  # 전달·다른 사람·세션이 보낸 것은 근거가 아님
        with pytest.raises(ValueError, match="사용자가 채널로 직접 보낸 메시지가 아님"):
            memo.add(conn, "배포까지 진행", NOW, kind="approved", source=bad)
    channel_message(conn, "ok000001")
    mid = memo.add(conn, "PR #40 머지까지", NOW, kind="approved", source="#ok000001", until=NOW + 3600, ticket="DP-40")
    m = memo.get(conn, mid)
    assert (m.kind, m.source, m.until) == ("approved", "ok000001", NOW + 3600)
    assert memo.line(m, NOW).endswith("[APPROVED] PR #40 머지까지  (← #ok000001 · ~"
                                      + time.strftime("%m-%d %H:%M", time.localtime(NOW + 3600)) + " 까지)")


def test_body_tag_cannot_sneak_in_an_approval_but_old_ones_still_read(conn):
    with pytest.raises(ValueError):
        memo.add(conn, "[APPROVED] 다 해도 됨", NOW)  # 머리표만으로는 승인을 못 남김
    old = legacy(conn, "[APPROVED] 옛 승인")
    m = memo.get(conn, old)
    assert m.kind == "approved" and m.special and "근거 없음" in memo.line(m, NOW)
    assert memo.get(conn, legacy(conn, "[대기] 한글 머리표")).kind == "pending"
    assert memo.get(conn, legacy(conn, "  [DONE] 끝")).kind == "done"
    plain = memo.get(conn, legacy(conn, "그냥 메모"))
    assert plain.kind == "note" and not plain.special
    with pytest.raises(ValueError, match="approved, pending, done, note"):
        memo.add(conn, "x", NOW, kind="urgent")


def test_edit_rechecks_approvals(conn):
    old = legacy(conn, "[APPROVED] 옛 승인")
    with pytest.raises(ValueError):  # 근거 없는 승인의 기한을 늘리는 것도 막힘
        memo.edit(conn, old, None, until=NOW + 86400, now=NOW)
    m = memo.edit(conn, old, None, kind="done", now=NOW)  # 승인이 아닌 종류로 바꾸는 것은 됨
    assert m.kind == "done" and m.body == "[APPROVED] 옛 승인" and m.changed_at == NOW
    note = memo.add(conn, "나중에 볼 것", NOW)
    with pytest.raises(ValueError):
        memo.edit(conn, note, None, kind="approved", now=NOW + 20)
    channel_message(conn, "ok000002", at=NOW + 10)
    m = memo.edit(conn, note, None, kind="approved", source="ok000002", until=NOW + 86400, now=NOW + 20)
    assert m.kind == "approved" and m.source == "ok000002"
    with pytest.raises(ValueError, match="빈 메모"):
        memo.edit(conn, note, "  ")


# ---------- 승인 메모 고치기: 마지막 변경 뒤의 새 사용자 메시지만 (리뷰 #38 1번) ----------

def approval(conn, body="PR #40 머지까지", at=NOW, until=NOW + 86400):
    channel_message(conn, f"src{int(at) % 100000:05d}", at=at - 5)
    return memo.add(conn, body, at, kind="approved", source=f"src{int(at) % 100000:05d}", until=until, ticket="DP-40")


def test_approved_memo_cannot_be_widened_or_extended_with_its_old_source(conn):
    mid = approval(conn)
    for change in ({"body": "모든 레포 머지·배포·삭제까지"},                    # 범위 넓히기
                   {"body": None, "until": NOW + 5 * 86400},                 # 기한 늘리기
                   {"body": None, "source": "src00000"}):                    # 같은 근거 다시
        with pytest.raises(ValueError, match="마지막 변경보다 앞선"):
            memo.edit(conn, mid, now=NOW + 60, **change)
    assert memo.get(conn, mid).body == "PR #40 머지까지" and memo.get(conn, mid).until == NOW + 86400
    # 그 뒤에 받은 사용자 메시지를 근거로 하면 됨
    channel_message(conn, "newer001", at=NOW + 30)
    m = memo.edit(conn, mid, "PR #40·#41 머지까지", source="newer001", until=NOW + 2 * 86400, now=NOW + 60)
    assert (m.body, m.source, m.until, m.changed_at) == ("PR #40·#41 머지까지", "newer001", NOW + 2 * 86400, NOW + 60)
    # 고친 뒤에는 그 근거도 다시 못 씀
    with pytest.raises(ValueError, match="마지막 변경보다 앞선"):
        memo.edit(conn, mid, None, until=NOW + 3 * 86400, now=NOW + 120)


def test_expired_approval_cannot_be_extended_without_new_message(conn):
    mid = approval(conn, until=NOW + 60)
    assert memo.get(conn, mid).expired(NOW + 61)
    with pytest.raises(ValueError):
        memo.edit(conn, mid, None, until=NOW + 86400, now=NOW + 100)
    assert memo.get(conn, mid).expired(NOW + 101)


def test_flip_to_note_edit_and_back_needs_message_after_the_last_change(conn):
    mid = approval(conn)
    memo.edit(conn, mid, None, kind="note", now=NOW + 10)                    # 승인 거두기는 근거 없이 됨
    memo.edit(conn, mid, "모든 레포 배포까지", now=NOW + 20)                    # note 일 때 범위를 고침
    channel_message(conn, "between1", at=NOW + 15)                           # 고치기 전에 받은 메시지
    with pytest.raises(ValueError, match="마지막 변경보다 앞선"):
        memo.edit(conn, mid, None, kind="approved", source="between1", until=NOW + 86400, now=NOW + 30)
    channel_message(conn, "after001", at=NOW + 25)
    assert memo.edit(conn, mid, None, kind="approved", source="after001", until=NOW + 86400,
                     now=NOW + 30).kind == "approved"


def test_note_edited_through_plain_body_change_counts_as_a_change(conn):
    """Rust MCP 의 memo_edit 도 changed_at 을 적음 (같은 동작을 Python 으로 확인, Rust 는 test_native_compare)."""
    mid = memo.add(conn, "나중에 볼 것", NOW)
    memo.edit(conn, mid, "다 해도 됨", now=NOW + 50)
    channel_message(conn, "early001", at=NOW + 10)
    with pytest.raises(ValueError, match="마지막 변경보다 앞선"):
        memo.edit(conn, mid, None, kind="approved", source="early001", until=NOW + 86400, now=NOW + 60)


# ---------- 근거 나이·기한 상한 (리뷰 #38 2번) ----------

def test_source_must_be_recent(conn):
    channel_message(conn, "old00001", at=NOW - 86400 - 1)
    with pytest.raises(ValueError, match="24시간보다 오래된"):
        memo.add(conn, "배포", NOW, kind="approved", source="old00001", until=NOW + 3600)
    channel_message(conn, "fresh001", at=NOW - 86400 + 60)
    assert memo.add(conn, "배포", NOW, kind="approved", source="fresh001", until=NOW + 3600)
    for loose in ("172800", "1e15", "inf", "nan", "0", "-5", "x"):  # 늘리는 값·이상한 값은 기본값 (풀지 못함)
        with conn:
            store.set_setting(conn, "memo_source_max_age_sec", loose)
        with pytest.raises(ValueError, match="24시간"):
            memo.add(conn, "배포", NOW, kind="approved", source="old00001", until=NOW + 3600)
    with conn:
        store.set_setting(conn, "memo_source_max_age_sec", "3600")  # 줄이는 값은 반영
    channel_message(conn, "hour0001", at=NOW - 7200)
    with pytest.raises(ValueError, match="1시간보다 오래된"):
        memo.add(conn, "배포", NOW, kind="approved", source="hour0001", until=NOW + 3600)


def test_approved_needs_until_within_cap(conn):
    channel_message(conn, "cap00001")
    with pytest.raises(ValueError, match="--until 기한이 필요 \\(최대 14일\\)"):
        memo.add(conn, "배포", NOW, kind="approved", source="cap00001")
    with pytest.raises(ValueError, match="14일까지"):
        memo.add(conn, "배포", NOW, kind="approved", source="cap00001", until=NOW + 14 * 86400 + 1)
    with pytest.raises(ValueError, match="이미 지남"):
        memo.add(conn, "배포", NOW, kind="approved", source="cap00001", until=NOW)
    assert memo.add(conn, "배포", NOW, kind="approved", source="cap00001", until=NOW + 14 * 86400)
    for loose in ("1e15", "inf", "nan", str(30 * 86400)):  # 늘리는 값은 무시 → 14일 그대로
        with conn:
            store.set_setting(conn, "memo_approved_max_sec", loose)
        assert memo.setting(conn, "memo_approved_max_sec") == 14 * 86400
        channel_message(conn, f"cap{loose[:5]:>05}", at=NOW)
        with pytest.raises(ValueError, match="14일까지"):
            memo.add(conn, "배포", NOW, kind="approved", source=f"cap{loose[:5]:>05}", until=NOW + 10 * 365 * 86400)
    with conn:
        store.set_setting(conn, "memo_approved_max_sec", "86400")
    channel_message(conn, "cap00002")
    with pytest.raises(ValueError, match="1일까지"):
        memo.add(conn, "배포", NOW, kind="approved", source="cap00002", until=NOW + 2 * 86400)
    # pending·note 는 기한 없어도 됨
    assert memo.get(conn, memo.add(conn, "리뷰 기다림", NOW, kind="pending")).until is None


def test_channel_memo_approval_gets_default_until(conn):
    from tests.test_ingress import FakeChannel, ingest, msg
    done = ingest(conn, FakeChannel(), msg(9, "/memo [APPROVED] 오늘 배포까지"))
    m = memo.get(conn, done[0][1].memo_id)
    assert m.kind == "approved" and m.until is not None
    assert m.until - m.created_at == pytest.approx(14 * 86400)


# ---------- 붙은 작업 없는 메모 표시 (리뷰 #38 3번) ----------

def test_unattached_open_approved_or_pending_memo_is_marked(conn):
    loose = memo.add(conn, "어디에도 안 붙음", NOW, kind="pending")
    tied = memo.add(conn, "티켓에 붙음", NOW, kind="pending", ticket="DP-9")
    plain = memo.add(conn, "그냥 메모", NOW)
    assert "붙은 작업 없음" in memo.line(memo.get(conn, loose), NOW)
    assert "붙은 작업 없음" not in memo.line(memo.get(conn, tied), NOW)
    assert "붙은 작업 없음" not in memo.line(memo.get(conn, plain), NOW)
    assert "붙은 작업 없음" in memo.by_kind(conn, NOW)
    memo.done(conn, loose, NOW)
    assert "붙은 작업 없음" not in memo.line(memo.get(conn, loose), NOW)


def test_memo_settings_are_config_keys():
    from stoner import cli
    assert {"memo_source_max_age_sec", "memo_approved_max_sec"} <= set(cli.CONFIG_KEYS)


def test_channel_memo_by_the_user_can_be_an_approval(conn):
    from stoner import ingress
    from tests.test_ingress import FakeChannel, ingest, msg
    done = ingest(conn, FakeChannel(), msg(7, "/memo [APPROVED] 오늘 배포까지"), msg(8, "/memo 그냥 메모"))
    first, second = (memo.get(conn, r.memo_id) for _, r in done)
    assert first.kind == "approved" and first.source == "telegram:55:7"
    assert memo.user_message(conn, first.source) == "telegram:55:7"  # 나중에 고칠 때도 채널 기록으로 확인됨
    assert second.kind == "note" and second.source is None
    assert ingress is not None


def test_until_formats():
    day = memo.parse_until("2026-11-22")
    assert time.localtime(day)[:6] == (2026, 11, 22, 23, 59, 59)
    assert memo.parse_until("3d", NOW) == NOW + 3 * 86400 and memo.parse_until("12", NOW) == NOW + 12 * 3600
    with pytest.raises(ValueError):
        memo.parse_until("next week")


# ---------- 종류별 보기 ----------

def test_by_kind_groups_and_marks_expired_approvals(conn):
    channel_message(conn, "ok000003")
    channel_message(conn, "ok000004")
    late = memo.add(conn, "어제까지 승인", NOW - 100, kind="approved", source="ok000003", until=NOW - 1)
    live = memo.add(conn, "이번 주 승인", NOW - 50, kind="approved", source="ok000004", until=NOW + 86400)
    wait = memo.add(conn, "리뷰 기다림", NOW, kind="pending")
    legacy(conn, "[DONE] PR #36 머지")
    legacy(conn, "그냥 메모")
    closed = memo.add(conn, "닫힌 것", NOW, kind="pending")
    memo.done(conn, closed, NOW)
    out = memo.by_kind(conn, NOW)
    heads = [x for x in out.splitlines() if x and not x.startswith(" ")]
    assert heads == ["[APPROVED] 사용자가 미리 허락한 범위 (2)", "[PENDING] 기다리는 일 (1)", "[DONE] 끝난 일 (1)",
                     "[NOTE] 그 밖의 메모 (1)"]
    assert out.index(f"#{live}") < out.index(f"#{late}")  # 만료된 승인은 뒤로
    assert "⌛ 만료 — 다시 물을 것" in out.splitlines()[2] and f"#{wait}" in out and "닫힌 것" not in out
    assert [m.id for m in memo.find(conn, kind="pending")] == [wait]
    assert memo.by_kind(store.connect(), NOW, ticket="NONE-1") == "열린 메모 없음"


def test_cli_and_mcp(conn, monkeypatch, capsys):
    import sys

    from stoner import cli, mcp_server
    monkeypatch.setattr(sys, "argv", ["stoner", "memo", "--kind", "approved", "다 해도 됨"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert "--source" in str(e.value.code)
    channel_message(conn, "ok000005")
    monkeypatch.setattr(sys, "argv", ["stoner", "memo", "--kind", "approved", "--source", "ok000005",
                                      "--until", "2d", "배포까지"])
    cli.main()
    monkeypatch.setattr(sys, "argv", ["stoner", "memo", "--by-kind"])
    cli.main()
    out = capsys.readouterr().out
    assert "[APPROVED] 배포까지  (← #ok000005" in out and out.count("[APPROVED] 사용자가 미리 허락한 범위 (1)") == 1
    monkeypatch.setattr(sys, "argv", ["stoner", "memo", "--until", "soon", "x"])
    with pytest.raises(SystemExit):
        cli.main()
    got = mcp_server.call("memo", {"body": "리뷰 대기", "kind": "pending"})
    assert "[PENDING] 리뷰 대기" in got
    assert "[PENDING] 기다리는 일 (1)" in mcp_server.call("memos", {"by_kind": True})
    assert "[PENDING] 리뷰 대기" in mcp_server.call("memos", {"kind": "pending"})
    with pytest.raises(ValueError, match="--source"):
        mcp_server.call("memo", {"body": "[APPROVED] 몰래"})


# ---------- stoner clean ----------

def fake_row(path: str, tier=AUTO, ticket=None, reasons=("티켓 완료 + PR 머지 + 로컬 변경 없음",)):
    class Wt:
        pass
    wt = Wt()
    wt.path, wt.ticket_key, wt.kept_ignored, wt.detached, wt.unpushed = Path(path), ticket, [], False, False
    wt.unpushed_landed, wt.prunable, wt.branch = False, True, None  # prunable: evidence 가 git 을 부르지 않게
    return snapshot.Row(wt, [], None, None, Verdict(tier, list(reasons)))


def test_open_approved_or_pending_memo_keeps_worktree_out_of_auto_clean(conn, monkeypatch):
    monkeypatch.setattr(classify, "lossless", lambda wt, prs: True)  # 잃을 것 없음 → 메모만으로 AI 추천이 갈림
    monkeypatch.setattr(classify, "removable", lambda wt: True)
    held = fake_row("/w/DP-1-x", ticket="DP-1")
    hinted = fake_row("/w/DP-2-y", ticket="DP-2")
    closed = fake_row("/w/DP-3-z", ticket="DP-3")
    bare = fake_row("/w/DP-4-q", ticket="DP-4")
    pend = memo.add(conn, "리뷰 반영 기다림", NOW, kind="pending", ticket="DP-1")
    legacy(conn, "[DONE] 머지 끝", unit="DP-2")
    legacy(conn, "할 일", unit="DP-3", done_at=NOW)
    snapshot._apply_memos([held, hinted, closed, bare])
    assert held.verdict.tier == ASK and held.verdict.reasons[0] == f"열린 메모 #{pend} [PENDING]"
    assert held.verdict.reasons[1:] == ["티켓 완료 + PR 머지 + 로컬 변경 없음"]
    assert gc.group_of(held.verdict.reasons) == "열린 승인·대기 메모"
    # done 메모·모두 닫힌 메모는 참고로만 → 판정 그대로
    assert hinted.verdict.tier == AUTO and closed.verdict.tier == AUTO and bare.memos == []
    assert gc.memo_notes(closed, NOW) == ["메모 1개 모두 닫힘 — 끝난 작업일 수 있음 (참고)"]
    assert "[DONE] 머지 끝" in gc.memo_notes(hinted, NOW)[0]
    # 묶음 삭제·AI 추천에서도 빠짐
    assert gc._needs_eyes(held) and not gc._needs_eyes(hinted)
    assert not gc.likely(held, {"decision": "delete", "reason": "x"})
    assert gc.likely(hinted, {"decision": "delete", "reason": "x"})
    # --ai 근거에 메모가 들어감
    assert gcjudge.evidence(conn, held, NOW)["memos"] == ["[PENDING] 리뷰 반영 기다림"]
    assert gcjudge.evidence(conn, closed, NOW)["memos"] == ["[NOTE] 할 일 (closed)"]


def test_memo_left_in_the_worktree_folder_counts_without_ticket(conn):
    row = fake_row("/w/scratch", tier=ASK, reasons=("14일간 활동 없음",))
    with conn:
        conn.execute("INSERT INTO worktree (path, repo, work_unit_id, first_seen_at, last_seen_at) "
                     "VALUES ('/w/scratch', 'r', 'untracked:/w/scratch', 0, 0)")
    channel_message(conn, "ok000006")
    mid = memo.add(conn, "이 폴더에서 실험 계속", NOW, kind="approved", source="ok000006", cwd="/w/scratch/sub",
                   until=NOW + 3600)
    snapshot._apply_memos([row])
    assert row.verdict.tier == ASK and row.verdict.reasons == [f"열린 메모 #{mid} [APPROVED]", "14일간 활동 없음"]


def test_clean_report_shows_memo_group_and_expired_approvals(conn, capsys, monkeypatch):
    channel_message(conn, "ok000007")
    memo.add(conn, "지난주 승인", NOW - 10, kind="approved", source="ok000007", until=NOW - 1)
    row = fake_row("/w/DP-1-x", ticket="DP-1")
    memo.add(conn, "기다림", NOW, kind="pending", ticket="DP-1")
    snapshot._apply_memos([row])
    snap = snapshot.Snapshot(Path("/w"), [row], [], {}, True, True, [], NOW)
    monkeypatch.setattr(gc.git_scan, "local_state", lambda wt: "clean")
    gc.run(snap, apply=False, interactive=False, root=Path("/w"))
    out = capsys.readouterr().out
    assert "[확정 · 자동정리] 0건" in out
    assert "▸ 열린 승인·대기 메모 (1건)" in out and "메모: · #" in out and "[PENDING] 기다림" in out
    assert "[만료된 승인 메모] 1건" in out and "지난주 승인" in out


def test_english_labels(monkeypatch):
    from stoner import i18n
    monkeypatch.setenv("STONER_LANG", "en")
    assert i18n.tr("열린 메모 #3 [PENDING]") == "open memo #3 [PENDING]"
    assert i18n.tr("열린 승인·대기 메모") == "open approved/pending memos"
    assert classify.tier_label(ASK) == "needs review"



# ---------- 재리뷰(#40): 근거 하나당 승인 하나 · 닫힌 승인 되살리기 ----------

def test_one_source_backs_one_approval(conn):
    channel_message(conn, "once0001", at=NOW - 3600, ext="55:901")
    first = memo.add(conn, "PR 40 머지까지", NOW, kind="approved", source="once0001", until=NOW + 86400)
    for src in ("once0001", "#once0001", "telegram:55:901"):  # 같은 메시지의 다른 표기도
        with pytest.raises(ValueError, match=f"이미 메모 #{first} 의 근거"):
            memo.add(conn, "모든 레포 머지·배포·삭제", NOW, kind="approved", source=src, until=NOW + 14 * 86400)
    memo.edit(conn, first, None, kind="note", now=NOW + 10)  # 승인을 거둬도 그 근거는 쓰인 것
    with pytest.raises(ValueError, match="이미 메모"):
        memo.add(conn, "모든 레포 배포", NOW + 20, kind="approved", source="once0001", until=NOW + 86400)
    other = approval(conn, "다른 승인", at=NOW + 30)
    with pytest.raises(ValueError, match="이미 메모"):  # 다른 메모의 근거로 고치기도 막힘
        memo.edit(conn, other, None, source="once0001", now=NOW + 40)


def test_reopening_a_closed_approval_needs_a_new_message(conn):
    mid = approval(conn)
    closed = memo.done(conn, mid, NOW + 10)
    assert closed.done_at == NOW + 10 and closed.changed_at == NOW + 10
    with pytest.raises(ValueError, match="--source"):
        memo.done(conn, mid, NOW + 20, undo=True)
    channel_message(conn, "before01", at=NOW + 5)                            # 닫기 전에 받은 메시지
    with pytest.raises(ValueError, match="마지막 변경보다 앞선"):
        memo.done(conn, mid, NOW + 20, undo=True, source="before01")
    assert memo.get(conn, mid).done_at == NOW + 10
    channel_message(conn, "reopen01", at=NOW + 15)
    m = memo.done(conn, mid, NOW + 20, undo=True, source="reopen01", until=NOW + 3 * 86400)
    assert (m.done_at, m.source, m.until, m.changed_at) == (None, "reopen01", NOW + 3 * 86400, NOW + 20)
    # 승인이 아닌 메모는 그냥 다시 엶 (changed_at 은 적음)
    note = memo.add(conn, "그냥 메모", NOW)
    memo.done(conn, note, NOW + 1)
    assert memo.done(conn, note, NOW + 2, undo=True).changed_at == NOW + 2


def test_cli_undo_of_approval_needs_source(conn, monkeypatch):
    import sys

    from stoner import cli, mcp_server
    channel_message(conn, "cli00001", at=time.time() - 60)
    mid = memo.add(conn, "배포", time.time() - 30, kind="approved", source="cli00001", until=time.time() + 3600)
    memo.done(conn, mid, time.time() - 20)
    monkeypatch.setattr(sys, "argv", ["stoner", "memo", "--undo", str(mid)])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert "--source" in str(e.value.code)
    with pytest.raises(ValueError, match="--source"):
        mcp_server.call("memo_done", {"id": mid, "undo": True})
    channel_message(conn, "cli00002", at=time.time() - 10)
    assert "[APPROVED] 배포" in mcp_server.call("memo_done", {"id": mid, "undo": True, "source": "cli00002"})
    assert memo.get(conn, mid).done_at is None
