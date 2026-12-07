"""메시지 계보 (docs/design/tui-audience-lineage.md 3절, 5절 테스트 3~8)."""
import json

import pytest

from stoner import lineage, store


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    c = store.connect()
    yield c
    c.close()


def msg(conn, mid, *, sender="sess-a", to_type="session", to_value="sess-b", kind="event", body="본문",
        refs=(), reply_to=None, at=1000.0):
    conn.execute("INSERT INTO message (id, kind, sender, to_type, to_value, body, refs, reply_to, state, created_at, "
                 "expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)",
                 (mid, kind, sender, to_type, to_value, body, json.dumps(list(refs)), reply_to, at, at + 86400))


def inbound(conn, ext, mid, *, reply_to_ext=None, memo_id=None, forwarded=0, text="원문", at=1000.0):
    conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, reply_to_ext, forwarded, "
                 "status, message_id, memo_id, received_at) VALUES ('telegram', ?, 't', 'u', ?, ?, ?, 'routed', ?, ?, ?)",
                 (ext, text, reply_to_ext, forwarded, mid, memo_id, at))


def outbound(conn, mid, ext, status="sent"):
    conn.execute("INSERT INTO outbound (message_id, channel, external_id, status, updated_at) "
                 "VALUES (?, 'telegram', ?, ?, 0)", (mid, ext, status))


def shape(tree):
    return [(prefix, node.kind, node.id, node.edge, node.weak) for prefix, node in lineage.flatten(tree)]


def test_root_follows_reply_chain(conn):
    msg(conn, "aaaa0001", at=1)
    msg(conn, "aaaa0002", reply_to="aaaa0001", kind="reply", at=2)
    msg(conn, "aaaa0003", reply_to="aaaa0002", kind="reply", at=3)
    assert lineage.root(conn, "aaaa0003") == "aaaa0001"
    assert lineage.parent(conn, "aaaa0001") is None


def test_handoff_ref_leads_back_to_channel_request(conn):
    msg(conn, "req00001", sender="external:telegram", to_value="disp", body="tui 대상자별로", at=10)
    inbound(conn, "100", "req00001", text="tui 대상자별로", at=10)
    msg(conn, "hof00001", sender="disp", to_value="worker", kind="handoff", refs=["#req00001"], at=20)
    assert lineage.parent(conn, "hof00001") == ("ref", "req00001", False)
    t = lineage.tree(conn, "hof00001")
    assert t.root.id == "req00001"
    assert t.origin.kind == "inbound" and t.origin.info["text"] == "tui 대상자별로"


def test_cycle_stops(conn):
    msg(conn, "cyc00001", reply_to="cyc00002", at=1)
    msg(conn, "cyc00002", reply_to="cyc00001", at=2)
    assert lineage.root(conn, "cyc00001") in {"cyc00001", "cyc00002"}
    t = lineage.tree(conn, "cyc00001")
    assert t.count == 2


def test_tree_expands_reply_ref_channel_memo_and_relay(conn):
    msg(conn, "req00001", sender="external:telegram", to_value="disp", at=10)
    inbound(conn, "100", "req00001", at=10)
    msg(conn, "hof00001", sender="disp", to_value="worker", kind="handoff", refs=["#req00001"], at=20)
    msg(conn, "rel00001", sender="worker", to_type="role", to_value="dispatcher", kind="event",
        body="[경유 요청 → channel:telegram · 답장 #hof00001]\n결과", at=30)
    msg(conn, "ans00001", sender="disp", to_type="channel", to_value="telegram", kind="reply", reply_to="rel00001", at=40)
    outbound(conn, "ans00001", "200")
    # 사용자가 텔레그램에서 ans00001 글에 답장 → 새 메시지, 또 하나는 메모로
    msg(conn, "fol00001", sender="external:telegram", to_value="disp", at=50)
    inbound(conn, "201", "fol00001", reply_to_ext="200", at=50)
    conn.execute("INSERT INTO memo (id, body, created_at) VALUES (7, '나중에 볼 것', 60)")
    inbound(conn, "202", None, reply_to_ext="300", memo_id=7, at=60)
    conn.execute("UPDATE inbound SET message_id = 'req00001' WHERE external_id = '202'")
    t = lineage.tree(conn, "fol00001")
    assert t.root.id == "req00001"
    assert shape(t) == [
        ("", "message", "req00001", "", False),
        ("├", "message", "hof00001", "ref", False),
        ("│ └", "message", "rel00001", "relay", True),
        ("│   └", "message", "ans00001", "reply", False),
        ("│     └", "message", "fol00001", "chan", False),
        ("└", "memo", "7", "memo", False),
    ]


def test_handoff_node_carries_task_and_epoch(conn):
    msg(conn, "req00001", sender="external:telegram", to_value="disp", at=10)
    msg(conn, "hof00001", sender="disp", kind="handoff", refs=["#req00001"], at=20)
    msg(conn, "hof00002", sender="disp", kind="handoff", refs=["#req00001"], at=30)
    conn.execute("INSERT INTO task (id, title, state, created_at, updated_at) VALUES (366, 't', 'working', 0, 0)")
    conn.execute("INSERT INTO assignment (task_id, epoch, session_id, handoff_id, assigned_at, ended_at) "
                 "VALUES (366, 1, 'w1', 'hof00001', 20, 30)")
    conn.execute("INSERT INTO assignment (task_id, epoch, session_id, handoff_id, assigned_at) "
                 "VALUES (366, 2, 'w2', 'hof00002', 30)")
    t = lineage.tree(conn, "req00001")
    kids = [(c.id, c.info.get("task"), c.info.get("epoch")) for c in t.root.children]
    assert kids == [("hof00001", 366, 1), ("hof00002", 366, 2)]


def test_node_limit_and_window(conn):
    msg(conn, "root0001", at=0)
    for i in range(5):
        msg(conn, f"kid{i:05d}", reply_to="root0001", at=1 + i)
    msg(conn, "late0001", refs=["#root0001"], at=lineage.WINDOW + 10)  # 14일 밖 근거는 안 나옴
    t = lineage.tree(conn, "root0001", max_nodes=4)
    assert t.count == 4 and t.more == 2
    assert "late0001" not in {n.id for _, n in lineage.flatten(t)}


def test_window_scan_gives_same_children_and_tree_scans_window_once(conn, monkeypatch):
    """성능: 근거·경유 가지는 트리마다 창(14일)을 한 번만 훑어 미리 묶음. 노드마다 LIKE 로 전체를 훑지 않음."""
    msg(conn, "req00001", sender="external:telegram", to_value="disp", at=10)
    msg(conn, "hof00001", sender="disp", kind="handoff", refs=["#req00001"], at=20)
    msg(conn, "hof00002", sender="disp", kind="handoff", refs=["#req00001", "#hof00001"], at=25)
    msg(conn, "bare0001", refs=["req00001"], at=26)  # '#' 없는 refs 는 근거가 아님 (예전 쿼리와 같게)
    msg(conn, "rep00001", reply_to="hof00001", refs=["#hof00001"], at=27)  # 답장이면 근거로 또 세지 않음
    msg(conn, "rel00001", to_type="role", to_value="dispatcher", body="[경유 요청 → channel:telegram · 답장 #hof00002]\nok",
        at=30)
    msg(conn, "late0001", refs=["#req00001"], at=lineage.WINDOW + 20)
    since, until = 10, 10 + lineage.WINDOW
    window = lineage.window(conn, since, until)
    for mid in ("req00001", "hof00001", "hof00002", "rel00001", "late0001"):
        assert lineage.children(conn, mid, since, until, window) == lineage.children(conn, mid, since, until)
    statements = []
    conn.set_trace_callback(statements.append)
    t = lineage.tree(conn, "req00001")
    conn.set_trace_callback(None)
    assert {n.id for _, n in lineage.flatten(t)} == {"req00001", "hof00001", "hof00002", "rep00001", "rel00001"}
    assert sum("refs LIKE" in s for s in statements) == 0
    assert sum("BETWEEN" in s for s in statements) <= 2  # 근거 한 번 + 경유 한 번


def test_relay_edge_needs_header_id(conn):
    msg(conn, "hof00001", at=1)
    msg(conn, "rel00001", to_type="role", to_value="dispatcher", body="[경유 요청 → channel:telegram]\n#hof00001", at=2)
    msg(conn, "rel00002", to_type="role", to_value="dispatcher", body="[relay request → user:x · reply #hof00001]\nok", at=3)
    assert lineage.parent(conn, "rel00001") is None
    assert lineage.parent(conn, "rel00002") == ("relay", "hof00001", True)


def test_terminal_prompt_origin(conn):
    conn.execute("INSERT INTO terminal_prompt (id, session_id, text, at) VALUES ('1e849d4d', 'disp', 'tui 3개로', 5)")
    msg(conn, "hof00001", sender="disp", kind="handoff", refs=["#1e849d4d"], at=10)
    t = lineage.tree(conn, "hof00001")
    assert t.root.id == "hof00001"
    assert t.origin.kind == "terminal" and t.origin.info["text"] == "tui 3개로"


def test_missing_message_has_no_tree(conn):
    assert lineage.tree(conn, "nope0000") is None


def test_related_matches_previous_trail_query(conn):
    msg(conn, "base0001", at=1)
    msg(conn, "rep00001", reply_to="base0001", at=2)
    msg(conn, "ref00001", refs=["#base0001"], at=3)
    msg(conn, "ref00002", refs=["base0001"], at=4)
    msg(conn, "oth00001", at=5)
    assert [r[0] for r in lineage.related(conn, "base0001")] == ["rep00001", "ref00001", "ref00002"]


# ---------- 이벤트·메모 계보 (설계 8.3) ----------

def event(conn, eid, kind, *, unit=None, payload=None, source="listen", summary="s", at=1000.0):
    conn.execute("DELETE FROM event_log WHERE kind LIKE 'health.v1.%'")  # connect 가 남기는 관측 행 (ID 가 겹침)
    conn.execute("INSERT INTO event_log (id, ts, work_unit_id, kind, summary, payload, source) VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (eid, at, unit, kind, summary, payload if isinstance(payload, str) or payload is None
                  else json.dumps(payload), source))


def ids(tree):
    return [(prefix, node.kind, node.id, node.edge) for prefix, node in lineage.flatten(tree)]


def test_operation_request_event_tree_joins_message_lineage(conn):
    msg(conn, "req00001", sender="external:telegram", to_value="disp", body="pdf 보내줘", at=10)
    inbound(conn, "100", "req00001", text="pdf 보내줘", at=10)
    msg(conn, "res00001", sender="disp", to_type="channel", to_value="telegram", at=40)
    conn.execute("INSERT INTO operation_request (id, kind, requester, canonical_subject, destination, payload_digest, "
                 "created_at, expires_at, state, source_message, result_ref) VALUES ('op1', 'attachment', 'sess-w', "
                 "'/x.pdf', 'telegram:1', 'd', 20, 620, 'done', 'req00001', 'res00001')")
    event(conn, 1, "operation_request", payload={"id": "op1"}, source="cli", at=20)
    event(conn, 2, "operation_request", payload={"id": "op1", "decided_by": "telegram:7"}, at=30)
    event(conn, 3, "operation_request", payload={"id": "op2"}, source="cli", at=35)
    t = lineage.event_tree(conn, 2)
    assert t.root.kind == "group" and t.root.id == "operation_request:op1"
    got = ids(t)
    assert ("├", "event", "1", "") in got and ("├", "event", "2", "") in got
    assert any(k == "message" and i == "req00001" and e == "ref" for _, k, i, e in got)
    assert any(k == "message" and i == "res00001" and e == "result" for _, k, i, e in got)
    assert t.origin is None and any(k == "inbound" for _, k, _, _ in got)  # 채널 원문은 근거 가지 안에
    assert all(i != "3" for _, _, i, _ in got)


def test_user_run_events_group_by_id(conn):
    event(conn, 1, "user_run", payload={"id": "r1"}, source="cli", at=1)
    event(conn, 2, "user_run", payload={"id": "r1", "approved_by": "telegram:7"}, at=2)
    event(conn, 3, "user_run", payload={"id": "r1"}, at=3)
    event(conn, 4, "user_run", payload={"id": "r2"}, at=4)
    t = lineage.event_tree(conn, 3)
    assert [i for _, k, i, _ in ids(t) if k == "event"] == ["1", "2", "3"]


def test_approval_batch_links_items(conn):
    event(conn, 1, "user_run", payload={"id": "r1"}, source="cli", at=1)
    event(conn, 2, "approval_batch", payload={"batch": "b1", "kind": "run", "ref": "r1", "approved_by": "telegram:7"}, at=2)
    t = lineage.event_tree(conn, 2)
    got = ids(t)
    assert t.root.id == "approval_batch:b1"
    assert any(k == "event" and i == "1" and e == "result" for _, k, i, e in got)


def test_work_change_event_tree_shows_unit_handoffs_prs_and_siblings(conn):
    msg(conn, "hof00001", sender="disp", kind="handoff", at=5)
    conn.execute("INSERT INTO work_tag (work_unit_id, tag, source, created_at) VALUES ('DP-1', 'stoner', 'msg:hof00001', 5)")
    conn.execute("INSERT INTO work_tag (work_unit_id, tag, source, created_at) VALUES ('DP-1', 'pr-7', 'msg:hof00001', 5)")
    conn.execute("INSERT INTO pull_request (url, repo, number, head, base, state, work_unit_id, first_seen_at, updated_at) "
                 "VALUES ('https://gh/pr/7', 'r', 7, 'h', 'main', 'MERGED', 'DP-1', 1, 2)")
    event(conn, 1, "pr_opened", unit="DP-1", source="sync", at=10)
    event(conn, 2, "pr_merged", unit="DP-1", source="sync", at=20)
    event(conn, 3, "pr_merged", unit="DP-2", source="sync", at=20)
    t = lineage.event_tree(conn, 2)
    got = ids(t)
    assert t.root.kind == "unit" and t.root.id == "DP-1"
    assert [i for _, k, i, _ in got if k == "message"] == ["hof00001"]  # 태그 둘이어도 handoff 는 한 번
    assert [i for _, k, i, _ in got if k == "pr"] == ["https://gh/pr/7"]
    assert [i for _, k, i, _ in got if k == "event"] == ["1", "2"]


def test_event_with_broken_payload_still_has_tree(conn):
    event(conn, 1, "operation_request", payload="{not json", at=1)
    t = lineage.event_tree(conn, 1)
    assert [(k, i) for _, k, i, _ in ids(t)] == [("event", "1")]
    assert lineage.event_tree(conn, 999) is None


def test_memo_tree_links_source_inbound_journal_and_siblings(conn):
    msg(conn, "req00001", sender="external:telegram", to_value="disp", at=10)
    inbound(conn, "100", "req00001", text="머지 승인", at=10)
    conn.execute("INSERT INTO memo (id, body, author, work_unit_id, created_at, kind, source) "
                 "VALUES (5, '[APPROVED] 머지', 'disp', 'DP-1', 20, 'approved', 'req00001')")
    conn.execute("INSERT INTO memo (id, body, work_unit_id, created_at) VALUES (6, '같은 작업 메모', 'DP-1', 30)")
    conn.execute("INSERT INTO memo (id, body, created_at) VALUES (7, '채널에서 온 메모', 40)")
    inbound(conn, "101", None, memo_id=7, text="나중에 볼 것", at=40)
    conn.execute("INSERT INTO journal_entry (kind, source, summary, status, created_at) "
                 "VALUES ('decision', 'memo:5', '머지는 사용자가', 'reviewed', 50)")
    t = lineage.memo_tree(conn, 5)
    got = ids(t)
    assert t.root.kind == "memo" and t.root.id == "5"
    assert any(k == "message" and i == "req00001" and e == "approved" for _, k, i, e in got)
    assert any(k == "journal" and e == "journal" for _, k, _, e in got)
    assert any(k == "memo" and i == "6" for _, k, i, _ in got)
    t7 = lineage.memo_tree(conn, 7)
    assert t7.origin is not None and t7.origin.info["text"] == "나중에 볼 것"
    assert lineage.memo_tree(conn, 99) is None
