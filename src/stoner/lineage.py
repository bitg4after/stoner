"""메시지 계보 (docs/design/tui-audience-lineage.md 3절): 원 요청 → 근거(ref)·답장·채널 답장·경유로 이어진 메시지 트리.

DB 만 읽고 스키마는 안 바꿈. 이어 주는 필드:
- 답장: message.reply_to → message.id
- 근거: message.refs 의 "#<id>" → message.id 또는 terminal_prompt.id (dispatcher 터미널 입력)
- 채널 원문: inbound.message_id → message.id (사용자가 채널로 보낸 글)
- 채널 안 답장: inbound.reply_to_ext = outbound.external_id (같은 채널) → 사용자가 stoner 글에 답장한 것
- 메모로 감: inbound.memo_id → memo.id
- 경유(약함): role:dispatcher 본문 머리줄 "[경유 요청 → … · 답장 #<id>]" 의 #<id>
할 일 배정(assignment)의 task·epoch 는 handoff 노드의 꼬리표로만 붙임.
트리는 선택한 메시지에서 위로 뿌리를 찾고(깊이 MAX_DEPTH), 뿌리에서 아래로 펼침(노드 MAX_NODES, 뿌리부터 WINDOW 안)."""
import json
import re
import sqlite3
from dataclasses import dataclass, field

MAX_DEPTH = 20
MAX_NODES = 200
WINDOW = 14 * 86400
_RELAY = re.compile(r"\[(?:경유 요청|relay request) → [^\]\n]*?· (?:답장|reply) #([0-9A-Za-z]{4,})\]")

# 간선 종류: 뿌리 "" · reply 답장 · ref 근거 · chan 채널 안 답장 · relay 경유(약함) · memo 메모로 감
EDGES = ("", "reply", "ref", "chan", "relay", "memo")


@dataclass
class Node:
    kind: str                 # message | inbound | terminal | memo
    id: str
    edge: str = ""
    weak: bool = False
    info: dict = field(default_factory=dict)
    children: list["Node"] = field(default_factory=list)


def _ids(refs: str | None) -> list[str]:
    try:
        raw = json.loads(refs or "[]")
    except ValueError:
        return []
    return [r.removeprefix("#") for r in raw if isinstance(r, str) and r.startswith("#")]


def relay_parent(body: str) -> str | None:
    """경유 요청 머리줄이 가리키는 답장 대상 ID (본문 글이라 약한 간선)."""
    m = _RELAY.match(body or "")
    return m.group(1) if m else None


def _message(conn, mid: str) -> dict | None:
    row = conn.execute("SELECT id, kind, state, sender, to_type, to_value, subject, body, refs, reply_to, created_at "
                       "FROM message WHERE id = ?", (mid,)).fetchone()
    if not row:
        return None
    keys = ("id", "kind", "state", "sender", "to_type", "to_value", "subject", "body", "refs", "reply_to", "created_at")
    return dict(zip(keys, row))


def parent(conn, mid: str) -> tuple[str, str, bool] | None:
    """위로 한 단계: (간선, 부모 메시지 ID, 약함). 답장 → 근거 메시지 → 채널 안 답장 → 경유 순으로 첫 번째."""
    m = _message(conn, mid)
    if not m:
        return None
    if m["reply_to"] and _message(conn, m["reply_to"]):
        return "reply", m["reply_to"], False
    for ref in _ids(m["refs"]):
        if _message(conn, ref):
            return "ref", ref, False
    row = conn.execute("SELECT o.message_id FROM inbound i JOIN outbound o ON o.channel = i.channel "
                       "AND o.external_id = i.reply_to_ext WHERE i.message_id = ? AND i.reply_to_ext IS NOT NULL",
                       (mid,)).fetchone()
    if row and row[0] != mid:
        return "chan", row[0], False
    if m["to_type"] == "role" and (rid := relay_parent(m["body"])) and _message(conn, rid):
        return "relay", rid, True
    return None


def root(conn, mid: str) -> str:
    """위로 따라가 더 갈 곳이 없는 메시지. 순환·깊이 상한에서 멈춤."""
    seen, cur = {mid}, mid
    for _ in range(MAX_DEPTH):
        up = parent(conn, cur)
        if not up or up[1] in seen:
            break
        cur = up[1]
        seen.add(cur)
    return cur


@dataclass
class Window:
    """since~until 창 안의 근거·경유 간선을 한 번 훑어 부모 ID 별로 묶은 것 (트리 하나에 한 번)."""
    refs: dict[str, list[tuple[float, str]]]
    relays: dict[str, list[tuple[float, str]]]


def window(conn, since: float, until: float) -> Window:
    """근거(refs 의 "#id")와 경유(role 로 간 경유 요청 머리줄)를 창 안에서 한 번씩만 훑음. 노드마다 LIKE 로
    창 전체를 다시 훑으면 메시지가 많을 때 트리 하나에 수백 ms 가 걸려서 (top 의 계보 미리보기는 줄을 옮길 때마다 그림)."""
    refs: dict[str, list[tuple[float, str]]] = {}
    for cid, ts, raw, reply_to in conn.execute(
            "SELECT id, created_at, refs, reply_to FROM message WHERE created_at BETWEEN ? AND ? "
            "AND instr(refs, '\"#') > 0", (since, until)):
        for ref in dict.fromkeys(_ids(raw)):
            if ref != reply_to and f'"#{ref}"' in raw:  # 예전 쿼리와 같게: 따옴표 안 "#id" 이고 답장 대상이 아님
                refs.setdefault(ref, []).append((ts, cid))
    relays: dict[str, list[tuple[float, str]]] = {}
    for cid, ts, body in conn.execute(
            "SELECT id, created_at, body FROM message WHERE to_type = 'role' AND created_at BETWEEN ? AND ?",
            (since, until)):
        if (pid := relay_parent(body)) and f"#{pid}]" in body:
            relays.setdefault(pid, []).append((ts, cid))
    return Window(refs, relays)


def children(conn, mid: str, since: float, until: float,
             win: Window | None = None) -> list[tuple[str, str, str, bool]]:
    """아래로 한 단계: (간선, 노드 종류, ID, 약함) 시각순. 근거·경유는 since~until 창 안에서만 (win: 미리 훑은 창)."""
    win = win or window(conn, since, until)
    out: list[tuple[float, str, str, str, bool]] = []
    for cid, ts in conn.execute("SELECT id, created_at FROM message WHERE reply_to = ? AND id != ?", (mid, mid)):
        out.append((ts, "reply", "message", cid, False))
    for ts, cid in win.refs.get(mid, ()):
        out.append((ts, "ref", "message", cid, False))
    for cid, ts in conn.execute(
            "SELECT i.message_id, i.received_at FROM outbound o JOIN inbound i ON i.channel = o.channel "
            "AND i.reply_to_ext = o.external_id WHERE o.message_id = ? AND i.message_id IS NOT NULL", (mid,)):
        out.append((ts, "chan", "message", cid, False))
    for memo_id, ts in conn.execute(
            "SELECT memo_id, received_at FROM inbound WHERE message_id = ? AND memo_id IS NOT NULL", (mid,)):
        out.append((ts, "memo", "memo", str(memo_id), False))
    for ts, cid in win.relays.get(mid, ()):
        out.append((ts, "relay", "message", cid, True))
    seen, rows = set(), []
    for ts, edge, kind, cid, weak in sorted(out, key=lambda r: (r[0], r[3])):
        if (kind, cid) not in seen:
            seen.add((kind, cid))
            rows.append((edge, kind, cid, weak))
    return rows


def _info(conn, kind: str, nid: str) -> dict:
    if kind == "message":
        info = _message(conn, nid) or {}
        try:
            row = conn.execute("SELECT task_id, epoch FROM assignment WHERE handoff_id = ?", (nid,)).fetchone()
        except sqlite3.OperationalError:
            row = None
        if row:
            info["task"], info["epoch"] = row
        sent = conn.execute("SELECT status FROM outbound WHERE message_id = ?", (nid,)).fetchone()
        info["sent"] = sent[0] if sent else None
        acks = conn.execute("SELECT COUNT(*), COUNT(acked_at) FROM delivery WHERE message_id = ?", (nid,)).fetchone()
        info["delivered"], info["acked"] = acks
        return info
    if kind == "memo":
        row = conn.execute("SELECT body, created_at, done_at, author FROM memo WHERE id = ?", (nid,)).fetchone()
        return {"body": row[0], "created_at": row[1], "done": row[2] is not None, "author": row[3]} if row else {}
    return {}


def origin(conn, mid: str) -> Node | None:
    """뿌리 메시지의 출처 노드: 채널 원문(inbound) 또는 dispatcher 터미널 입력(근거 refs 의 terminal_prompt)."""
    row = conn.execute("SELECT channel, external_id, text, received_at, forwarded FROM inbound WHERE message_id = ? "
                       "ORDER BY received_at LIMIT 1", (mid,)).fetchone()
    if row:
        return Node("inbound", f"{row[0]}:{row[1]}", info={"channel": row[0], "text": row[2], "created_at": row[3],
                                                            "forwarded": bool(row[4])})
    m = _message(conn, mid)
    for ref in _ids(m["refs"] if m else None):
        try:
            prompt = conn.execute("SELECT text, at FROM terminal_prompt WHERE id = ?", (ref,)).fetchone()
        except sqlite3.OperationalError:
            prompt = None
        if prompt:
            return Node("terminal", ref, edge="ref", info={"text": prompt[0], "created_at": prompt[1]})
    return None


@dataclass
class Tree:
    root: Node
    origin: Node | None
    count: int
    more: int


def tree(conn, mid: str, max_nodes: int = MAX_NODES) -> Tree | None:
    """mid 가 든 계보 트리. mid 가 없으면 None. 노드가 max_nodes 를 넘으면 나머지는 more 로 셈."""
    if not _message(conn, mid):
        return None
    top = root(conn, mid)
    base = _message(conn, top)["created_at"]
    since, until = base, base + WINDOW
    win = window(conn, since, until)
    head = Node("message", top, info=_info(conn, "message", top))
    seen, queue, count, more = {("message", top)}, [head], 1, 0
    while queue:  # 너비 우선: 가까운 줄부터 상한 안에 담음
        node = queue.pop(0)
        if node.kind != "message":
            continue
        for edge, kind, cid, weak in children(conn, node.id, since, until, win):
            if (kind, cid) in seen:
                continue
            seen.add((kind, cid))
            if count >= max_nodes:
                more += 1
                continue
            child = Node(kind, cid, edge, weak, _info(conn, kind, cid))
            node.children.append(child)
            queue.append(child)
            count += 1
    return Tree(head, origin(conn, top), count, more)


def flatten(t: Tree) -> list[tuple[str, Node]]:
    """(줄 앞 가지 그림, 노드) 목록. 뿌리는 가지 없이, 자식은 ├ └ │ 로."""
    rows: list[tuple[str, Node]] = [("", t.root)]

    def walk(node: Node, prefix: str) -> None:
        for i, child in enumerate(node.children):
            last = i == len(node.children) - 1
            rows.append((prefix + ("└" if last else "├"), child))
            walk(child, prefix + ("  " if last else "│ "))

    walk(t.root, "")
    return rows


# ---------- 이벤트·메모 계보 (설계 8.3) ----------
# 노드 종류 추가: event · group(같은 run/op/batch 묶음) · unit(작업) · pr · journal. 간선 추가: result 결과 · approved 승인 근거 ·
# journal 저널이 가리킴 · unit 같은 작업 · pr. 메시지 근거는 위 tree() 를 가지로 붙여 메시지 계보와 이어짐.
SIBLINGS = 50


def _payload(raw: str | None) -> dict:
    try:
        value = json.loads(raw or "null")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _json_key(key: str) -> str:
    """깨진 payload 가 있어도 쿼리가 실패하지 않는 json_extract 식."""
    return f"(CASE WHEN json_valid(payload) THEN json_extract(payload, '$.{key}') END)"


def _event(conn, eid, edge: str = "") -> Node | None:
    row = conn.execute("SELECT id, ts, work_unit_id, kind, summary, payload, source FROM event_log WHERE id = ?",
                       (eid,)).fetchone()
    if not row:
        return None
    return Node("event", str(row[0]), edge, info={"ts": row[1], "unit": row[2], "kind": row[3], "summary": row[4],
                                                    "payload": _payload(row[5]), "source": row[6]})


def _events_where(conn, sql: str, params: tuple, edge: str = "") -> list[Node]:
    rows = conn.execute(f"SELECT id FROM event_log WHERE {sql} ORDER BY ts, id LIMIT {SIBLINGS}", params).fetchall()
    return [n for (eid,) in rows if (n := _event(conn, eid, edge))]


def _message_branch(conn, mid: str, edge: str) -> Node | None:
    """메시지 mid 가 든 메시지 계보를 가지 하나로 (출처 노드는 첫 자식)."""
    t = tree(conn, mid)
    if not t:
        return None
    t.root.edge = edge
    if t.origin:
        t.root.children.insert(0, t.origin)
    return t.root


def _message_node(conn, mid: str | None, edge: str) -> Node | None:
    return Node("message", mid, edge, info=_info(conn, "message", mid)) if mid and _message(conn, mid) else None


def _count(root: Node) -> int:
    return 1 + sum(_count(c) for c in root.children)


def event_tree(conn, eid) -> Tree | None:
    """이벤트 하나의 계보. 실행 요청·작업 요청은 같은 ID 이벤트 묶음 + 근거 메시지·결과, 승인 묶음은 묶음 + 항목별 결과,
    작업 단위가 있는 이벤트는 작업 → handoff·PR·같은 작업 이벤트(14일). 그 밖은 이벤트 하나. payload 가 깨져도 노드는 보임."""
    ev = _event(conn, eid)
    if not ev:
        return None
    kind, p = ev.info["kind"], ev.info["payload"]
    if kind in ("user_run", "operation_request") and isinstance(p.get("id"), str):
        head = Node("group", f"{kind}:{p['id']}", info={"kind": kind, "id": p["id"]})
        head.children = _events_where(conn, f"kind = ? AND {_json_key('id')} = ?", (kind, p["id"]))
        if kind == "operation_request":
            row = conn.execute("SELECT requester, source_message, result_ref FROM operation_request WHERE id = ?",
                               (p["id"],)).fetchone()
            if row:
                head.info["requester"] = row[0]
                if row[1] and (branch := _message_branch(conn, row[1].removeprefix("#"), "ref")):
                    head.children.append(branch)
                if node := _message_node(conn, (row[2] or "").removeprefix("#"), "result"):
                    head.children.append(node)
        else:
            row = conn.execute("SELECT requester FROM user_run WHERE id = ?", (p["id"],)).fetchone()
            if row:
                head.info["requester"] = row[0]
        return Tree(head, None, _count(head), 0)
    if kind == "approval_batch" and isinstance(p.get("batch"), str):
        head = Node("group", f"approval_batch:{p['batch']}", info={"kind": kind, "id": p["batch"]})
        head.children = _events_where(conn, f"kind = 'approval_batch' AND {_json_key('batch')} = ?", (p["batch"],))
        for item in head.children:
            ref = item.info["payload"].get("ref")
            if isinstance(ref, str):
                item.children = _events_where(
                    conn, f"kind IN ('user_run', 'operation_request') AND {_json_key('id')} = ?", (ref,), "result")[:1]
        return Tree(head, None, _count(head), 0)
    if unit := ev.info["unit"]:
        head = Node("unit", unit)
        seen = set()
        for (source,) in conn.execute("SELECT source FROM work_tag WHERE work_unit_id = ? AND source LIKE 'msg:%' "
                                      "ORDER BY created_at", (unit,)):
            mid = source.removeprefix("msg:")
            if mid not in seen and (node := _message_node(conn, mid, "unit")):
                seen.add(mid)
                head.children.append(node)
        for url, number, state in conn.execute("SELECT url, number, state FROM pull_request WHERE work_unit_id = ? "
                                               "ORDER BY first_seen_at", (unit,)):
            head.children.append(Node("pr", url, "pr", info={"number": number, "state": state}))
        ts = ev.info["ts"]
        head.children += _events_where(conn, "work_unit_id = ? AND ts BETWEEN ? AND ? AND source != 'backfill'",
                                       (unit, ts - WINDOW, ts + WINDOW))
        return Tree(head, None, _count(head), 0)
    return Tree(ev, None, 1, 0)


def memo_node(conn, memo_id, edge: str) -> Node | None:
    info = _info(conn, "memo", str(memo_id))
    return Node("memo", str(memo_id), edge, info=info) if info else None


def memo_tree(conn, memo_id) -> Tree | None:
    """메모 하나의 계보: 출처(채널 글이 메모로 감) · 승인 근거 메시지의 계보 · 이 메모를 가리키는 저널 · 같은 작업의 메모·이벤트."""
    row = conn.execute("SELECT id, body, author, work_unit_id, created_at, done_at, source FROM memo WHERE id = ?",
                       (memo_id,)).fetchone()
    if not row:
        return None
    mid, body, author, unit, created, done, source = row
    head = Node("memo", str(mid), info={"body": body, "author": author, "created_at": created, "done": done is not None})
    origin = None
    if src := conn.execute("SELECT channel, external_id, text, received_at, forwarded FROM inbound WHERE memo_id = ? "
                           "ORDER BY received_at LIMIT 1", (mid,)).fetchone():
        origin = Node("inbound", f"{src[0]}:{src[1]}", info={"channel": src[0], "text": src[2], "created_at": src[3],
                                                            "forwarded": bool(src[4])})
    if source and (branch := _message_branch(conn, source.removeprefix("#"), "approved")):
        head.children.append(branch)
    for jid, kind, summary, status in conn.execute(
            "SELECT id, kind, summary, status FROM journal_entry WHERE source = ? ORDER BY created_at", (f"memo:{mid}",)):
        head.children.append(Node("journal", str(jid), "journal", info={"kind": kind, "summary": summary, "status": status}))
    if unit:
        for (other,) in conn.execute(f"SELECT id FROM memo WHERE work_unit_id = ? AND id != ? ORDER BY created_at "
                                     f"LIMIT {SIBLINGS}", (unit, mid)):
            if node := memo_node(conn, other, "unit"):
                head.children.append(node)
        head.children += _events_where(conn, "work_unit_id = ? AND source != 'backfill'", (unit,), "unit")
    return Tree(head, origin, _count(head), 0)


def related(conn, mid: str) -> list[tuple]:
    """이 메시지에 대한 답장(reply_to)과 이 메시지를 ref 로 단 메시지 한 단계 (stoner log --msg).
    (id, kind, state, sender, to_type, to_value, created_at, reply_to) 시각순."""
    return conn.execute("SELECT id, kind, state, sender, to_type, to_value, created_at, reply_to FROM message "
                        "WHERE reply_to = ?1 OR refs LIKE '%\"#' || ?1 || '\"%' OR refs LIKE '%\"' || ?1 || '\"%' "
                        "ORDER BY created_at", (mid,)).fetchall()
