"""Python 구현과 Rust 구현(native/: stoner-mcp·stoner-hook·stoner-wait)이 같은 입력에 같은 결과를 내는지 비교.
같은 시드 DB 를 구현마다 따로 만들어 같은 요청·이벤트를 보내고 응답(바이트)·stdout·stderr·종료 코드·DB 변경을 비교함.
Rust 바이너리가 없으면 skip (conftest.native_bin_dir). 무작위 메시지 ID·시각·임시 경로는 정규화함.
Rust 가 처리 못 하는 요청은 Python 으로 넘기므로, 여기 결과는 '넘김 포함 전체 동작'이 같다는 뜻."""
import json
import os
import queue
import re
import sqlite3
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path

import pytest

from stoner import assignment, ingress, mailbox, proc, shared, store, tasks
from stoner.channels import Inbound

PY = sys.executable


def base_env(tmp: Path, **extra) -> dict:
    """에이전트 안에서 테스트를 돌려도 세션·cmux·herdr 환경이 섞이지 않게 최소 환경으로 실행.
    PATH 에서 herdr·cmux 를 빼서 adapters.push 가 실제 터미널에 알림을 보내지 않게 함."""
    return {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(tmp / "home"), "STONER_DB": str(tmp / "db.sqlite"),
            "STONER_HOME": str(tmp / "home/.stoner"), "STONER_NO_UPDATE_CHECK": "1", "STONER_PYTHON": PY, **extra}


def seed_db(path: Path, fill) -> None:
    old = os.environ.get("STONER_DB")
    os.environ["STONER_DB"] = str(path)
    try:
        conn = store.connect()
        with conn:
            fill(conn)
        conn.close()
    finally:
        os.environ["STONER_DB"] = old or ""


def dump(db: Path, tmp: Path) -> dict:
    """DB 상태. 시각은 있음/없음만, 메시지 ID 는 만든 순서로 이름 붙임"""
    if not db.exists():
        return {}
    conn = sqlite3.connect(db)
    label = {mid: f"M{i}" for i, (mid,) in enumerate(conn.execute("SELECT id FROM message ORDER BY created_at, rowid"))}

    def t(x):
        return None if x is None else "T"
    out = {
        "user_version": conn.execute("PRAGMA user_version").fetchone()[0],
        "session": [(r[0], r[1], r[2], r[3], r[4], t(r[5]), t(r[6]), t(r[7]), r[8], t(r[9]), r[10], r[11], t(r[12]),
                     label.get(r[13], r[13]), r[14], t(r[15]))
                    for r in conn.execute(
            "SELECT session_id, agent, agent_version, env_stack, pid, started_at, last_seen_at, last_prompt_at, ended_at "
            "IS NOT NULL, waiter_token, messaging_socket, continued_in, turn_ended_at, choice_turn_request, claude_stop_pending, "
            "work_at FROM agent_session ORDER BY session_id")],
        "worktree": sorted((r[0], r[1], r[2], t(r[3])) for r in conn.execute(
            "SELECT session_id, worktree_path, touches, worked_at FROM session_worktree")),
        "pr": sorted(conn.execute("SELECT session_id, url FROM session_pr")),
        "message": [(label[r[0]], *r[1:9], label.get(r[9], r[9]), r[10], r[11], None if r[13] is None else round(r[13] - r[12], 3)) for r in conn.execute(
            "SELECT id, kind, sender, to_type, to_value, ticket_key, subject, body, refs, reply_to, priority, state, "
            "created_at, expires_at FROM message ORDER BY created_at, rowid")],
        "delivery": sorted((label.get(r[0], r[0]), r[1], r[2], r[3], t(r[4]), t(r[5])) for r in conn.execute(
            "SELECT message_id, session_id, adapter, status, delivered_at, acked_at FROM delivery")),
        "memo": [(r[0], r[1], r[2], r[3], r[4], t(r[5]), t(r[6]), t(r[7]), r[8]) for r in conn.execute(
            "SELECT id, body, author, work_unit_id, worktree_path, created_at, done_at, changed_at, for_user FROM memo "
            "ORDER BY id")],
        "guard": sorted(conn.execute("SELECT session_id, peer FROM session_guard")),
        # 보낸 쪽 확인 실패 기록 (MCP send 의 session 인자가 호출 세션과 다르면 Python·Rust 둘 다 같은 트랜잭션에 씀)
        "unverified": sorted(label.get(r[0], r[0]) for r in conn.execute(
            "SELECT message_id FROM message_unverified_sender")) if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'message_unverified_sender'").fetchone() else [],
        "message_tags": [r[0] for r in conn.execute("SELECT tags FROM message ORDER BY created_at, rowid")],
        "work_tag": sorted((r[0], r[1], label.get(r[2].removeprefix("msg:"), r[2]) if r[2] else r[2], t(r[3]))
                           for r in conn.execute("SELECT work_unit_id, tag, source, removed_at FROM work_tag")),
    }
    conn.close()
    text = json.dumps(out, ensure_ascii=False).replace(str(tmp), "<TMP>")
    for mid, name in label.items():
        text = text.replace(mid, name)
    return json.loads(text)


def first_diff(a, b) -> str:
    for k in a:
        if a[k] != b.get(k):
            return f"{k}:\n  py={a[k]!r}\n  rs={b.get(k)!r}"
    return ""


@pytest.fixture(scope="module")
def sleeper():
    """살아 있는 pid 로 쓸 프로세스"""
    p = subprocess.Popen(["sleep", "600"])
    yield p.pid
    p.kill()


# ---------------------------------------------------------------- MCP


def mcp_seed(root: str, sleeper: int, codex: bool, lang_db: str | None, dispatcher: bool = False):
    def fill(conn):
        now = time.time()
        sess = [("c1", "claude", "2.1.0", "cmux>zsh", sleeper, None, now - 35 * 60),
                ("c2", "claude", None, None, sleeper, None, now - 5.5 * 3600),
                ("c3", "claude", "2.0.0", "zsh", 999999, None, now - 100),
                ("c4", "claude", "2.0.0", "zsh", sleeper, now - 50, now - 100)]
        if codex:
            sess.append(("x1", "codex", "0.9", "tmux", sleeper, None, now - 600))
        for sid, agent, ver, env, pid, ended, seen in sess:
            conn.execute("INSERT INTO agent_session (session_id, agent, agent_version, env_stack, pid, started_at, "
                         "last_seen_at, ended_at) VALUES (?,?,?,?,?,?,?,?)", (sid, agent, ver, env, pid, 1.0, seen, ended))
        conn.execute("INSERT INTO agent_session (session_id, agent, pid, started_at, last_seen_at, ended_at, continued_in) "
                     "VALUES ('old1', 'claude', ?, 1.0, 2.0, 3.0, 'c2')", (sleeper,))
        for sid, path in (("c1", f"{root}/DP-1-x"), ("c1", f"{root}/DP-2-y"), ("c2", f"{root}/DP-1-x")):
            conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at) "
                         "VALUES (?,?,1.0,2.0)", (sid, path))
        for path, unit, base in ((f"{root}/DP-1-x", "DP-1", 0), (f"{root}/DP-1-x/sub", "DP-9", 0), (f"{root}/base", "DP-3", 1),
                                 (f"{root}/DP-2-y", "untracked:DP-2-y", 0)):
            conn.execute("INSERT INTO worktree (path, repo, branch, work_unit_id, first_seen_at, last_seen_at, is_base) "
                         "VALUES (?, 'r', 'b', ?, 0, ?, ?)", (path, unit, now - 100, base))
        msgs = [("aaaa0001", "event", "c1", "session", "c2", None, "제목", "본문 하나\n둘째 줄", "[]", "open", now - 3000),
                ("aaaa0002", "handoff", "c1", "session", "c2", "DP-1", None, "리뷰 부탁", '["x"]', "submitted", now - 2000),
                ("aaaa0003", "event", "c3", "broadcast", None, None, "s", "b", "[]", "open", now - 1000),
                ("aaaa0004", "event", "c2", "session", "c1", None, "", "zero ack", "[]", "open", now - 500)]
        for mid, kind, snd, tt, tv, tk, subj, body, refs, state, created in msgs:
            conn.execute("INSERT INTO message (id, kind, sender, to_type, to_value, ticket_key, subject, body, refs, "
                         "priority, state, created_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?, 'normal', ?, ?, ?)",
                         (mid, kind, snd, tt, tv, tk, subj, body, refs, state, created, created + 259200))
        for mid, sid, acked in (("aaaa0001", "c2", None), ("aaaa0002", "c2", now - 100), ("aaaa0003", "c2", None),
                                ("aaaa0004", "c1", 0.0)):
            conn.execute("INSERT INTO delivery (message_id, session_id, adapter, status, delivered_at, acked_at) "
                         "VALUES (?,?, 'hook-inject', 'delivered', ?, ?)", (mid, sid, now - 400, acked))
        conn.execute("INSERT INTO memo (body, author, work_unit_id, worktree_path, created_at) VALUES "
                     "('시드 메모\n둘째 줄\r\n셋째 줄', 'c1', 'DP-1', ?, ?)", (f"{root}/DP-1-x", now - 7200))
        conn.execute("INSERT INTO memo (body, work_unit_id, created_at, done_at) VALUES ('끝난 시드', ?, ?, ?)",
                     (f"untracked:{root}/DP-2-y", now - 90000, now - 80000))
        # 사용자 채널 요청(aaaa0005) → dispatcher c1 → c2 에 넘김 (inbox 에 mailbox.user_mark 표시).
        # 역할(session_role)로 두면 다른 send 가 dispatcher 경유로 바뀌어서 stoner 가 띄운 dispatcher 기록으로
        conn.execute("INSERT INTO spawned_session (session_id, spawned_at) VALUES ('c1', 1.0)")
        store.set_setting(conn, "slack_allowed_users", "U1")
        # aaaa0006: 확인된 dispatcher 배정 표시 + 채널 원문 표시. aaaa0007: 보낸 쪽 확인 실패(사칭)라 배정 표시 없음
        for mid, kind, snd, tv, body, refs in (("aaaa0005", "handoff", "external:slack", "c1", "사용자 원문", "[]"),
                                               ("aaaa0006", "handoff", "c1", "c2", "요약", '["#aaaa0005"]'),
                                               ("aaaa0007", "handoff", "c1", "c2", "사칭", "[]")):
            conn.execute("INSERT INTO message (id, kind, sender, to_type, to_value, body, refs, priority, state, created_at, "
                         "expires_at) VALUES (?,?,?, 'session', ?,?,?, 'normal', 'submitted', ?, ?)",
                         (mid, kind, snd, tv, body, refs, now - 300, now + 259200))
        conn.execute("INSERT INTO message_unverified_sender (message_id) VALUES ('aaaa0007')")
        conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, status, message_id, received_at) "
                     "VALUES ('slack', 'D1:1', 'D1', 'U1', '사용자 원문', 'routed', 'aaaa0005', 1.0)")
        for mid in ("aaaa0006", "aaaa0007"):
            conn.execute("INSERT INTO delivery (message_id, session_id, adapter, status, delivered_at) "
                         "VALUES (?, 'c2', 'hook-inject', 'delivered', ?)", (mid, now - 200))
        if lang_db:
            store.set_setting(conn, "lang", lang_db)
        if dispatcher:  # 작업 세션의 send 가 dispatcher 경유로 바뀜 → Rust 는 Python 에 넘김
            conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', 'c2', 1.0)")
    return fill


class Mcp:
    def __init__(self, cmd, tmp: Path, cfg: dict, sleeper: int):
        self.tmp, self.ids = tmp, {}
        root = tmp / "root"
        for d in ("home/.stoner", "root/DP-1-x/sub", "root/DP-2-y", "root/base"):
            (tmp / d).mkdir(parents=True, exist_ok=True)
        seed_db(tmp / "db.sqlite", mcp_seed(str(root), sleeper, cfg.get("codex", False), cfg.get("lang_db"),
                                                    cfg.get("dispatcher", False)))
        env = base_env(tmp, STONER_ROOT=str(root), **cfg.get("env", {}))
        cwd = {"wt": root / "DP-1-x/sub", "base": root / "base", "out": tmp}[cfg.get("cwd", "wt")]
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                  env=env, cwd=cwd, bufsize=1)
        self.q = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        for line in self.p.stdout:
            self.q.put(line.rstrip("\n"))

    def send(self, req, expect=True):
        self.p.stdin.write((req if isinstance(req, str) else json.dumps(req, ensure_ascii=False)) + "\n")
        self.p.stdin.flush()
        if not expect:
            return None
        resp = self.q.get(timeout=60)
        for mid in re.findall(r"#([0-9a-f]{8})", resp):
            if not mid.startswith("aaaa") and mid not in self.ids:
                self.ids[mid] = f"<MSG{len(self.ids)}>"
        out = resp.replace(str(self.tmp), "<TMP>")
        for mid, name in self.ids.items():
            out = out.replace(mid, name)
        return out

    def close(self):
        self.p.stdin.close()
        self.p.wait(timeout=30)


def mcp_requests(s: Mcp, full: bool) -> list[tuple[str, str | None]]:
    n = iter(range(1, 10_000))

    def rpc(method, params=None, **kw):
        msg = {"jsonrpc": "2.0", "id": next(n), "method": method}
        if params is not None:
            msg["params"] = params
        return msg

    def tool(name, **args):
        return rpc("tools/call", {"name": name, "arguments": args})

    out = []

    def go(label, req, expect=True):
        out.append((label, s.send(req, expect)))

    def last_id():
        return list(s.ids)[-1] if s.ids else "none"

    go("initialize", rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}}))
    go("notification", {"jsonrpc": "2.0", "method": "notifications/initialized"}, expect=False)
    go("id null", {"jsonrpc": "2.0", "id": None, "method": "ping"}, expect=False)
    go("ping id string", {"jsonrpc": "2.0", "id": "abc-1", "method": "ping"})
    go("ping id 0", {"jsonrpc": "2.0", "id": 0, "method": "ping"})
    go("tools/list", rpc("tools/list"))
    go("unknown method", rpc("nope/thing"))
    go("parse error", "{bad json")
    go("lone surrogate", '{"jsonrpc": "2.0", "id": 77, "method": "ping", "x": "\\ud800"}')
    go("blank", "   ", expect=False)
    go("unknown tool", tool("nope"))
    go("no name", rpc("tools/call", {"arguments": {}}))
    go("params list", rpc("tools/call", [1]))
    go("arguments list", rpc("tools/call", {"name": "memos", "arguments": [1]}))
    go("who", tool("who"))
    go("send rich", tool("send", body='안녕 "따옴표" \\ \t탭', to="session:c2", session="c1", subject="주제", ticket="DP-5",
                         refs=["a", "한글", "\U0001f600", 'q"x']))
    go("send handoff", tool("send", body="리뷰 부탁", to="session:c2", kind="handoff", session="c1"))
    h = last_id()
    go("send to merged old session", tool("send", body="옛 ID", to="session:old1", session="c1"))
    go("send unknown full ID", tool("send", body="missing", to="session:" + "0" * 36, session="c1"))
    go("send ambiguous prefix", tool("send", body="ambiguous", to="session:c", session="c1"))
    go("send ticket", tool("send", body="티켓", to="ticket:DP-1", ticket="", session="c1"))
    go("send broadcast no session", tool("send", body="bc", to="broadcast"))
    go("send broadcast:value", tool("send", body="bc2", to="broadcast:xyz", session="c1"))
    go("send long body", tool("send", body="가" * 5000, to="session:c2", session="c1"))
    go("send null refs", tool("send", body="n", to="session:c2", session="c1", refs=None))
    go("send reply", tool("send", body="LGTM", to="broadcast", reply_to=h, session="c2"))
    go("send reply missing", tool("send", body="x", to="broadcast", reply_to="deadbeef", session="c2"))
    go("send reply non-session", tool("send", body="x", to="broadcast", reply_to="aaaa0003", session="c2"))
    go("send invalid to_type", tool("send", body="x", to="foo:bar", session="c1"))
    go("send spoof external sender", tool("send", body="x", to="broadcast", session="external:telegram"))
    go("send to role", tool("send", body="분배", to="role:dispatcher", kind="handoff", session="c1"))
    go("send to channel", tool("send", body="알림", to="channel:telegram", session="c1"))
    go("send invalid kind", tool("send", body="x", to="session:c2", kind="weird", session="c1"))
    go("send empty value", tool("send", body="x", to="session:", session="c1"))
    go("send missing to", tool("send", body="x"))
    go("send body number", tool("send", body=5, to="session:c2", session="c1"))
    go("send handoff tags", tool("send", body="실험", to="session:c2", kind="handoff", ticket="APP-8",
                                 tags=["Exp", "#exp", "infra"], session="c1"))
    go("send empty tags", tool("send", body="빈 태그", to="session:c2", tags=[], session="c1"))
    go("send event tags", tool("send", body="x", to="session:c2", tags=["exp"], session="c1"))
    go("routine internal send", tool("routine", operation="send", session="c1",
                                     arguments={"body": "internal", "to": "session:c2"}))
    go("routine external denial", tool("routine", operation="send", session="c1",
                                       arguments={"body": "blocked", "reply_to": "aaaa0005"}))
    go("tag list", tool("tag"))
    go("tag add", tool("tag", action="add", tags=["a", "B"], ticket="APP-1"))
    go("tag remove", tool("tag", action="remove", tags=["a"], ticket="APP-1"))
    go("inbox c2", tool("inbox", session="c2"))
    go("inbox c1 acked 0", tool("inbox", session="c1"))
    go("inbox no session", tool("inbox"))
    go("ack", tool("ack", id="aaaa0001", session="c2"))
    go("ack state", tool("ack", id="aaaa0002", state="accepted", session="c2"))
    go("ack invalid state", tool("ack", id="aaaa0003", state="bogus", session="c2"))
    go("ack submitted", tool("ack", id="aaaa0003", state="submitted", session="c2"))
    go("ack missing id", tool("ack", session="c2"))
    go("ack id int", tool("ack", id=5, session="c2"))
    go("inbox after", tool("inbox", session="c2"))
    go("memos", tool("memos"))
    go("memos done", tool("memos", include_done=True))
    go("memos ticket", tool("memos", ticket="DP-1"))
    go("memos query %", tool("memos", query="%"))
    go("memo add", tool("memo", body="  배포 후 확인\n대시보드\r\n  끝 ", session="c1"))
    go("memo add ticket", tool("memo", body="ADR", ticket="DP-7"))
    go("memo add blank", tool("memo", body="   "))
    go("memo add \\x1c", tool("memo", body="\x1cabc\x1d"))
    go("memo missing body", tool("memo"))
    go("memo_edit", tool("memo_edit", id=3, body=" 고침\n둘째 "))
    go("memo_edit str id", tool("memo_edit", id=" 3 ", body="문자열"))
    go("memo_edit float id", tool("memo_edit", id=3.9, body="실수"))
    go("memo_edit bad id", tool("memo_edit", id="abc", body="x"))
    go("memo_edit empty", tool("memo_edit", id=3, body="  "))
    go("memo_edit missing", tool("memo_edit", id=999, body="x"))
    go("memo_done", tool("memo_done", id=3))
    go("memo_done undo truthy", tool("memo_done", id=3, undo="yes"))
    go("memo_done missing", tool("memo_done", id=999))
    go("memos after", tool("memos", include_done=True))
    # 종류·근거·기한이 있는 메모 → Rust 는 Python 에 넘김 (approved 근거 확인·줄 모양이 Python 한 곳)
    go("memo add kind", tool("memo", body="리뷰 대기", kind="pending", until="2030-01-02"))  # 고정 날짜: 상대 기간은 두 실행이 분 경계를 넘으면 표시가 달라짐
    go("memo add approved no source", tool("memo", body="배포", kind="approved"))
    go("memo add approved session msg", tool("memo", body="배포", kind="approved", source="aaaa0006"))
    go("memo add tagged", tool("memo", body="[PENDING] 머리표"))
    go("memo add kind null", tool("memo", body="null 종류", kind=None))
    go("memo add for_user", tool("memo", body="사용자에게 남김", for_user=True))
    go("memo add for_user false", tool("memo", body="자기 기록", for_user=False))
    go("memos with kinds", tool("memos"))
    go("memos by kind", tool("memos", by_kind=True))
    go("memos kind filter", tool("memos", kind="pending"))
    go("memo_edit kind memo", tool("memo_edit", id=6, body="리뷰 대기 (고침)"))
    go("memo_edit set kind", tool("memo_edit", id=4, body="ADR", kind="done"))
    go("memo_done kind memo", tool("memo_done", id=6))
    go("memo add title", tool("memo", title="제목", body="두 줄\n뒤"))
    go("memo edit title", tool("memo_edit", id=3, title="고침", body="전체 본문"))
    go("memo edit invalid title", tool("memo_edit", id=3, title="제목\n둘", body="본문"))
    go("memo details", tool("memos", id=3))
    go("memo long line", tool("memo", body="긴" * 81))
    go("memo summaries with title", tool("memos", include_done=True))
    # require: M8 판정·경고·거절은 Python 한 곳 → Rust 는 넘김 (안 넘기면 요구를 무시하고 그냥 보냄). 메시지 ID 가 앞 단언에
    # 쓰이므로 맨 뒤에 둠
    go("send require", tool("send", body="능력 확인", to="session:c2", session="c1", require=["ask"]))
    go("send require unknown", tool("send", body="x", to="session:c2", session="c1", require=["teleport"]))
    go("send require empty", tool("send", body="빈 요구", to="session:c2", session="c1", require=[]))
    for option, value in (("engine", "codex"), ("model", "opus"), ("effort", "high"), ("light", True)):  # 새 세션 전용 → 거절
        go(f"send {option} without new", tool("send", body="x", to="session:c2", session="c1", **{option: value}))
    if full:
        go("status", tool("status"))
        go("status ticket", tool("status", ticket="DP-1"))
        go("status tag", tool("status", tag="b"))
        go("who tag", tool("who", tag="b"))
        go("report missing kind", tool("report"))
    return out


MCP_CONFIGS = {
    "ko·worktree": dict(full=True),
    "ko·base checkout": dict(cwd="base"),
    "ko·outside": dict(cwd="out", env={"CLAUDE_CODE_SESSION_ID": "c1"}),
    "en env": dict(env={"STONER_LANG": "en"}),
    "en DB": dict(lang_db="en"),
    "codex live (send → Python)": dict(codex=True),
    "dispatcher (send → Python)": dict(dispatcher=True),
}


@pytest.mark.parametrize("name", list(MCP_CONFIGS))
def test_mcp_same_as_python(name, native_dir, tmp_path, sleeper):
    cfg = MCP_CONFIGS[name]
    results, dumps = {}, {}
    for impl, cmd in (("py", [PY, "-m", "stoner.entry", "mcp"]), ("rs", [str(native_dir / "stoner-mcp")])):
        tmp = tmp_path / impl
        tmp.mkdir()
        server = Mcp(cmd, tmp, cfg, sleeper)
        results[impl] = mcp_requests(server, cfg.get("full", False))
        server.close()
        dumps[impl] = dump(tmp / "db.sqlite", tmp)
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    expected_version = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
    versions = {
        impl: json.loads(dict(responses)["initialize"])["result"]["serverInfo"]["version"]
        for impl, responses in results.items()
    }
    assert versions == {"py": expected_version, "rs": expected_version}
    diffs = [(label, a, b) for (label, a), (_, b) in zip(results["py"], results["rs"]) if a != b]
    assert not diffs, "\n".join(f"{label}\n  py={a}\n  rs={b}" for label, a, b in diffs[:5])
    assert dumps["py"] == dumps["rs"], first_diff(dumps["py"], dumps["rs"])
    # inbox 의 배정 표시: 확인된 dispatcher(c1) handoff 에는 있고 보낸 쪽 확인 실패(aaaa0007)에는 없음 (둘 다 없어서 같은 게 아님)
    inbox = dict(results["rs"])["inbox c2"]  # JSON 응답 글: 줄바꿈은 \n 으로 이스케이프됨
    heads = {mid: re.search(rf"#{mid}[^\\\"]*", inbox).group() for mid in ("aaaa0006", "aaaa0007")}
    assert "from c1 · dispatcher " in heads["aaaa0006"], heads
    assert heads["aaaa0007"].endswith("from c1"), heads


@pytest.mark.parametrize("implementation", ["python", "native"])
@pytest.mark.parametrize("light", [False, True])
def test_mcp_worker_launch_returns_report_without_channel_reply(native_dir, tmp_path, implementation, light):
    (tmp_path / "home").mkdir()
    launcher = tmp_path / "tmux"
    launcher.write_text("#!/bin/sh\nexit 0\n")
    launcher.chmod(0o755)
    db = tmp_path / "db.sqlite"
    refs = []

    def fill(conn):
        now = time.time()
        store.insert_session(conn, "dispatcher", "claude", None, [], str(tmp_path), os.getpid(), now)
        ingress.assign(conn, "dispatcher", now)
        store.set_setting(conn, "dispatcher_command", "preset:tmux")
        store.set_setting(conn, "worker_light_engine", "codex")
        store.set_setting(conn, "worker_light_model", "gpt-6-luna")
        store.set_setting(conn, "telegram_allowed_users", "111")
        inbound = Inbound("telegram", "55:1", "55", "111", "me", "investigate", None, False, True)
        (_, routed), = ingress.ingest(conn, [inbound], "1", "telegram", now)
        refs.append(f"#{routed.message_id}")

    seed_db(db, fill)
    args = dict(session="dispatcher", to="new", kind="handoff", body="investigate", refs=refs)
    if light:
        args["light"] = True
    else:
        args["engine"] = "codex"
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "send", "arguments": args}}
    env = base_env(tmp_path, PATH=f"{tmp_path}:/usr/bin:/bin", STONER_ROOT=str(tmp_path),
                   CLAUDE_CODE_SESSION_ID="dispatcher")
    cmd = [PY, "-m", "stoner.entry", "mcp"] if implementation == "python" else [str(native_dir / "stoner-mcp")]
    result = subprocess.run(cmd, input=json.dumps(request) + "\n", capture_output=True, text=True, env=env, timeout=30,
                            check=True)
    response = json.loads(result.stdout)["result"]
    assert not response["isError"], response
    model = "gpt-6-luna" if light else "기본 설정 사용"
    assert f"Codex / {model} / medium" in response["content"][0]["text"]
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT count(*) FROM spawned_work").fetchone() == (1,)
        assert conn.execute("SELECT body FROM message WHERE to_type = 'channel'").fetchall() == []


@pytest.mark.parametrize("identity", ["current", "different_start", "legacy", "codex"])
@pytest.mark.parametrize("reassign", [False, True])
def test_mcp_dispatcher_caller_same_as_python(native_dir, tmp_path, identity, reassign):
    results = []
    caller_pid = os.getpid()  # parent of both MCP servers
    assert proc.start_id(caller_pid)
    for impl, cmd in (("py", [PY, "-m", "stoner.entry", "mcp"]), ("rs", [str(native_dir / "stoner-mcp")])):
        tmp = tmp_path / impl
        (tmp / "home").mkdir(parents=True)

        def fill(conn):
            store.insert_session(conn, "dispatcher", "codex" if identity == "codex" else "claude",
                                 None, [], str(tmp), caller_pid, 1)
            store.insert_session(conn, "worker", "claude", None, [], str(tmp), None, 1)
            # Only spawned_session for the event case, so it exercises native send's fast path.
            conn.execute("INSERT INTO spawned_session (session_id, spawned_at) VALUES ('dispatcher', 1)")
            if reassign:
                conn.execute("INSERT INTO session_role (role, session_id, assigned_at) "
                             "VALUES ('dispatcher', 'dispatcher', 1)")
            if identity in ("different_start", "legacy"):
                conn.execute("UPDATE agent_session SET pid_start_id = ? WHERE session_id = 'dispatcher'",
                             ("old start" if identity == "different_start" else None,))

        seed_db(tmp / "db.sqlite", fill)
        args = dict(session="dispatcher", to="session:worker", body="new work")
        if reassign:
            args.update(kind="handoff", reassign=True)
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "send", "arguments": args}}
        result = subprocess.run(cmd, input=json.dumps(request) + "\n", capture_output=True, text=True,
                                env=base_env(tmp, CLAUDE_CODE_SESSION_ID="dispatcher"), timeout=30)
        assert result.returncode == 0, result.stderr
        with sqlite3.connect(tmp / "db.sqlite") as conn:
            message = conn.execute("SELECT id FROM message WHERE body = 'new work'").fetchone()
            unverified = conn.execute("SELECT 1 FROM message_unverified_sender").fetchone()
        expect_send = not reassign or identity in ("current", "legacy")
        assert bool(message) == expect_send
        assert bool(unverified) == (expect_send and identity not in ("current", "legacy"))
        assert result.stderr.count("프로세스 시작 시각 기록이 없어") == (identity == "legacy")
        saved_id = message[0] if message else ""
        response = result.stdout.replace(saved_id, "<MSG>") if saved_id else result.stdout
        results.append((response, result.stderr))
    assert results[0] == results[1]


def test_mcp_stateless_ack_keeps_finished_handoff_ack_time(native_dir, tmp_path):
    """상태 없는 ack: 끝난 handoff 의 확인 시각은 그대로, 안 끝난 메시지는 옮김 (mailbox.STATELESS_ACK_SQL)"""
    out = {}
    for impl, cmd in (("py", [PY, "-m", "stoner.entry", "mcp"]), ("rs", [str(native_dir / "stoner-mcp")])):
        tmp = tmp_path / impl
        (tmp / "home/.stoner").mkdir(parents=True)

        def fill(conn):
            for mid, state in (("aaaa0001", "completed"), ("aaaa0002", "accepted")):
                conn.execute("INSERT INTO message (id, kind, sender, to_type, to_value, body, refs, priority, state, "
                             "created_at) VALUES (?, 'handoff', 'zz', 'session', 'c1', 'b', '[]', 'normal', ?, 1)",
                             (mid, state))
                conn.execute("INSERT INTO delivery (message_id, session_id, adapter, status, delivered_at, acked_at) "
                             "VALUES (?, 'c1', 'test', 'delivered', 2, 3)", (mid,))
        seed_db(tmp / "db.sqlite", fill)
        reqs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"}]
        reqs += [{"jsonrpc": "2.0", "id": i + 2, "method": "tools/call",
                  "params": {"name": "ack", "arguments": {"id": mid, "session": "c1"}}}
                 for i, mid in enumerate(("aaaa0001", "aaaa0002"))]
        r = subprocess.run(cmd, input="".join(json.dumps(x) + "\n" for x in reqs), capture_output=True, text=True,
                           env=base_env(tmp), cwd=tmp, timeout=30)
        assert r.returncode == 0 and r.stdout.count('"result"') == 3, r.stdout + r.stderr
        conn = sqlite3.connect(tmp / "db.sqlite")
        out[impl] = dict(conn.execute("SELECT message_id, acked_at FROM delivery"))
        conn.close()
    assert out["py"]["aaaa0001"] == out["rs"]["aaaa0001"] == 3
    assert out["py"]["aaaa0002"] > 3 and out["rs"]["aaaa0002"] > 3


def test_mcp_without_db_or_old_schema(native_dir, tmp_path):
    """DB 없음·스키마 버전 다름은 Python 이 만들거나 마이그레이션하고 같은 응답을 냄 (그다음 요청부터 Rust)."""
    for case in ("missing", "old"):
        results = {}
        for impl, cmd in (("py", [PY, "-m", "stoner.entry", "mcp"]), ("rs", [str(native_dir / "stoner-mcp")])):
            tmp = tmp_path / case / impl
            (tmp / "home").mkdir(parents=True)
            if case == "old":
                seed_db(tmp / "db.sqlite", lambda c: c.execute("PRAGMA user_version = 1"))
            reqs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "memo", "arguments": {"body": "m"}}},
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "memos"}}]
            r = subprocess.run(cmd, input="".join(json.dumps(x) + "\n" for x in reqs), capture_output=True, text=True,
                               env=base_env(tmp), cwd=tmp, timeout=60)
            results[impl] = (r.stdout, dump(tmp / "db.sqlite", tmp))
        assert results["py"] == results["rs"], case


def test_mcp_without_python_reports_clear_error(native_dir, tmp_path):
    """Python 을 못 찾으면 Rust 가 처리하는 요청은 그대로 되고, 넘겨야 하는 요청만 JSON-RPC 오류로 알려 줌."""
    (tmp_path / "home").mkdir()
    seed_db(tmp_path / "db.sqlite", lambda c: None)
    reqs = [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "status"}}]
    r = subprocess.run([str(native_dir / "stoner-mcp")], input="".join(json.dumps(x) + "\n" for x in reqs),
                       capture_output=True, text=True, env=base_env(tmp_path, STONER_PYTHON="/nonexistent/python"), timeout=30)
    first, second = map(json.loads, r.stdout.splitlines())
    assert [tool["name"] for tool in first["result"]["tools"]] == [tool["name"] for tool in shared.mcp_tools()]
    assert second["error"]["code"] == -32603 and "Python" in second["error"]["message"]


# ---------------------------------------------------------------- hook


def hook_seed(root: Path, sleeper: int, lang: str | None):
    def fill(conn):
        sessions = [("s1", "claude", sleeper, None, None), ("s2", "claude", sleeper, None, None),
                    ("dead", "claude", 999999, None, None), ("nopid", "claude", None, None, None),
                    ("ended", "claude", sleeper, 5.0, None), ("merged", "claude", sleeper, 5.0, "s1"),
                    ("x1", "codex", sleeper, None, None)]
        for sid, agent, pid, ended, cont in sessions:
            conn.execute("INSERT INTO agent_session (session_id, agent, agent_version, env_stack, pid, started_at, "
                         "last_seen_at, ended_at, continued_in, waiter_token) VALUES (?,?,'1.0','zsh',?,1,1,?,?,'tok')",
                         (sid, agent, pid, ended, cont))
        conn.execute("INSERT INTO worktree (path, repo, work_unit_id, first_seen_at, last_seen_at) VALUES (?, 'r', 'DP-77', 1, 1)",
                     (str(root / "plain"),))
        now = time.time()
        msgs = [("m-sess", "session", "s1", "event", "normal", None), ("m-tkA", "ticket", "DP-1", "handoff", "normal", None),
                ("m-tk77", "ticket", "DP-77", "event", "normal", None), ("m-wt", "worktree", str(root / "DP-2-y"), "event", "normal", None),
                ("m-agent", "agent", "codex", "event", "normal", None), ("m-bc", "broadcast", None, "reply", "wake", None),
                ("m-exp", "session", "s1", "event", "normal", -10), ("m-self", "session", "s2", "event", "normal", None),
                ("m-guard", "broadcast", None, "event", "normal", None)]
        for i, (mid, tt, tv, kind, prio, exp) in enumerate(msgs):
            conn.execute("INSERT INTO message (id, kind, sender, to_type, to_value, ticket_key, subject, body, refs, priority, "
                         "state, created_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (mid, kind, "s2" if mid == "m-self" else "zz", tt, tv, "DP-1" if tt == "ticket" else None,
                          "제목\n추가" if i % 2 else "", f"본문 {mid}\n둘째 줄\r\n셋째", '["r1", "한"]' if i % 3 == 0 else "[]", prio,
                          "submitted" if kind == "handoff" else "open", now + i, now + (exp or 3600)))
        conn.execute("INSERT INTO message_guard (message_id, peer) VALUES ('m-guard', 'UBOB')")  # codex(x1) 는 안 받음
        # zz 가 dispatcher 이고 사용자 채널 요청(m-user)을 받아 s2 에 넘김 (m-ref, mailbox.user_mark 표시)
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', 'zz', 1.0)")
        store.set_setting(conn, "slack_allowed_users", "U1")
        # zz 터미널 입력(p0000001)을 근거로 단 handoff (m-term, 사용자 원문 참고 · 터미널 표시)
        conn.execute("INSERT INTO terminal_prompt VALUES ('p0000001', 'zz', '터미널 \"원문\"\n둘째', 1.0)")
        # m-ref·m-term·m-zev 는 dispatcher 작업 배정 표시, m-fake 는 보낸 쪽 확인 실패라 표시 없음
        for mid, kind, snd, tv, refs in (("m-user", "handoff", "external:slack", "zz", "[]"),
                                         ("m-ref", "handoff", "zz", "s2", '["#m-user"]'),
                                         ("m-term", "handoff", "zz", "s2", '["#p0000001"]'),
                                         ("m-fake", "handoff", "zz", "s2", "[]"), ("m-zev", "event", "zz", "s2", "[]")):
            conn.execute("INSERT INTO message (id, kind, sender, to_type, to_value, body, refs, priority, state, created_at, "
                         "expires_at) VALUES (?, ?, ?, 'session', ?, '요약', ?, 'normal', ?, ?, ?)",
                         (mid, kind, snd, tv, refs, "submitted" if kind == "handoff" else "open", now - 5, now + 3600))
        conn.execute("INSERT INTO message_unverified_sender (message_id) VALUES ('m-fake')")
        conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, status, message_id, received_at) "
                     "VALUES ('slack', 'D1:1', 'D1', 'U1', '원문 \"하나\"\n둘\u2028셋', 'routed', 'm-user', 1.0)")
        if lang:
            store.set_setting(conn, "lang", lang)
        store.set_setting(conn, "update_behind", "2")  # 첫 SessionStart(s2) 만 업데이트 알림, 다음(x1)은 하루 안이라 없음
        # s1 은 Slack relay 요청과 다른 사람(UBOB) 요청 표시가 붙은 세션. 터미널 입력 턴에 relay 표시만 풀림
        conn.execute("INSERT INTO session_guard VALUES ('s1', 'relay', 1.0), ('s1', 'UBOB', 1.0)")
    return fill


def hook_events(root: Path) -> list[tuple[str, object]]:
    wt, wt2, plain = root / "DP-1-x", root / "DP-2-y", root / "plain"
    gh_out = "Creating pull request\nhttps://github.com/o/r/pull/7\n\nhttps://github.com/o/r/pull/8 \nWarning: x\n"
    return [
        ("claude", {"session_id": "s2", "hook_event_name": "SessionStart", "cwd": str(wt)}),
        ("claude", {"session_id": "s2", "hook_event_name": "PostToolUse", "cwd": str(wt / "src"), "tool_name": "Bash",
                    "tool_input": {"command": f"cat {wt2}/a.txt ~/x '{plain}/q' \"{wt}/b\"; ls =/Users/none (/tmp/zz)"}}),
        ("claude", {"session_id": "s2", "hook_event_name": "PostToolUse", "cwd": str(wt), "tool_name": "Edit",
                    "tool_input": {"file_path": str(wt2 / "new/file.py"), "old_string": "a", "new_string": "b"}}),
        ("claude", {"session_id": "s2", "hook_event_name": "PostToolUse", "cwd": str(wt), "tool_name": "apply_patch",
                    "tool_input": {"input": f"*** Begin Patch\n*** Update File: {plain}/x.py\n*** Add File:  rel/y.py \n*** End Patch"}}),
        ("claude", {"session_id": "s2", "hook_event_name": "PostToolUse", "cwd": str(wt), "tool_name": "Bash",
                    "tool_input": {"command": "FOO=1 gh pr create --fill"}, "tool_response": {"stdout": gh_out}}),
        ("claude", {"session_id": "s2", "hook_event_name": "PostToolUse", "cwd": str(wt), "tool_name": "Bash",
                    "tool_input": {"command": "echo 'gh pr create'"}, "tool_response": {"stdout": "https://github.com/o/r/pull/9"}}),
        ("claude", {"session_id": "s2", "hook_event_name": "PostToolUse", "cwd": str(wt), "tool_name": "Bash",
                    "tool_input": {"cmd": ["git push", "gh pr create"]}, "tool_response": "https://github.com/o/r/pull/10"}),
        ("claude", {"session_id": "s2", "hook_event_name": "PostToolUse", "cwd": str(wt),
                    "tool_name": "mcp__github__create_pull_request", "tool_input": {"title": "x"},
                    "tool_response": [{"type": "text", "text": json.dumps({"html_url": "https://github.com/o/r/pull/11",
                                                                           "body": "See https://github.com/o/r/pull/12"})}]}),
        ("claude", {"session_id": "s2", "hook_event_name": "CwdChanged", "cwd": str(wt), "old_cwd": str(wt), "new_cwd": str(wt2)}),
        ("claude", {"session_id": "s2", "hook_event_name": "UserPromptSubmit", "cwd": str(wt2), "prompt": "hi"}),
        ("claude", {"session_id": "s1", "hook_event_name": "PostToolUse", "cwd": str(wt), "tool_input": {"a": [{"path": "rel"}]}}),
        ("claude", {"session_id": "s1", "hook_event_name": "PostToolUse", "cwd": str(wt), "tool_input": {}}),
        ("claude", {"session_id": "s1", "hook_event_name": "UserPromptSubmit", "cwd": str(wt),
                    "prompt": "[stoner 알림 — 사용자가 직접 입력한 것 아님] 새 메시지 1건 도착."}),
        ("claude", {"session_id": "s1", "hook_event_name": "UserPromptSubmit", "cwd": str(wt), "prompt": "계속"}),
        ("claude", {"session_id": "s2", "hook_event_name": "Stop", "cwd": str(wt2)}),
        ("claude", {"session_id": "s2", "hook_event_name": "PostToolUse", "cwd": str(plain)}),
        ("codex", {"session_id": "x1", "hook_event_name": "SessionStart", "cwd": str(wt)}),
        ("codex", {"session_id": "x1", "hook_event_name": "Stop", "cwd": str(wt)}),
        ("codex", {"session_id": "x1", "hook_event_name": "PreToolUse", "cwd": str(wt),
                   "tool_name": "Bash", "tool_input": {"command": "pwd"}}),
        ("codex", {"session_id": "x1", "hook_event_name": "PostToolUse", "cwd": str(wt)}),
        ("claude", {"session_id": "dead", "hook_event_name": "PostToolUse", "cwd": str(wt)}),
        ("claude", {"session_id": "nopid", "hook_event_name": "PostToolUse", "cwd": str(wt)}),
        ("claude", {"session_id": "nopid", "hook_event_name": "UserPromptSubmit", "cwd": str(wt)}),
        ("claude", {"session_id": "ended", "hook_event_name": "PostToolUse", "cwd": str(wt)}),
        ("claude", {"session_id": "merged", "hook_event_name": "PostToolUse", "cwd": str(wt)}),
        ("gemini", {"session_id": "g1", "hook_event_name": "SessionStart", "cwd": str(wt)}),
        ("gemini", {"session_id": "g1", "hook_event_name": "AfterTool", "cwd": str(wt)}),
        ("claude", {"session_id": "s1", "hook_event_name": "SessionEnd", "cwd": str(wt)}),
        ("claude", {"session_id": "s1", "hook_event_name": "PostToolUse", "cwd": str(wt)}),
        ("claude", {"session_id": "", "hook_event_name": "PostToolUse"}),
        ("claude", {"hook_event_name": "PostToolUse"}),
        ("claude", "{not json"),
        ("claude", "[1, 2]"),
        ("claude", ""),
        ("claude", {"session_id": 5, "hook_event_name": "PostToolUse"}),
        ("claude", {"session_id": "s2", "hook_event_name": "PostToolUse", "cwd": 7}),
        ("claude", {"session_id": "s2", "hook_event_name": None, "cwd": str(wt)}),
        ("claude", {"session_id": "s2", "hook_event_name": "PostToolUse", "cwd": str(wt), "new_cwd": 3}),
    ]


@pytest.mark.parametrize("lang", [None, "en"])
def test_hook_same_as_python(lang, native_dir, tmp_path, sleeper):
    out = {}
    for impl, cmd in (("py", [PY, "-m", "stoner.entry", "hook"]), ("rs", [str(native_dir / "stoner-hook")])):
        tmp = tmp_path / impl
        root = tmp / "root"
        for d in ("DP-1-x/src", "DP-2-y", "plain"):
            (root / d).mkdir(parents=True)
            (root / d.split("/")[0] / ".git").write_text("gitdir: /x")
        (tmp / "home").mkdir()
        seed_db(tmp / "db.sqlite", hook_seed(root, sleeper, lang))
        env = base_env(tmp, CLAUDE_CODE_EXECPATH="/x/versions/2.1.9/claude", CLAUDE_CODE_MESSAGING_SOCKET="/sock",
                       CMUX_SURFACE_ID="surf")
        steps = []
        for agent, payload in hook_events(root):
            data = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
            r = subprocess.run([*cmd, agent], input=data, capture_output=True, text=True, env=env, timeout=30)
            steps.append((agent, data[:60], r.returncode, r.stdout.replace(str(tmp), "<TMP>"), r.stderr))
        log = tmp / "hook-errors.log"
        incidents = [json.loads(x)["kind"] for x in (tmp / "incidents.jsonl").read_text().splitlines()] \
            if (tmp / "incidents.jsonl").exists() else []
        out[impl] = (steps, dump(tmp / "db.sqlite", tmp), log.exists(), [k for k in incidents if k != "slow"])
    py, rs = out["py"], out["rs"]
    diffs = [(a, b) for a, b in zip(py[0], rs[0]) if a != b]
    assert not diffs, "\n".join(f"py={a}\nrs={b}" for a, b in diffs[:3])
    assert py[1] == rs[1], first_diff(py[1], rs[1])
    assert py[2] == rs[2]
    assert py[3] == rs[3]  # 오류 사건도 같음 (잘못된 입력은 둘 다 Python 이 처리. 느림은 실행 환경마다 달라 뺌)
    assert ["s2", "https://github.com/o/r/pull/11"] in rs[1]["pr"]
    assert ["s2", "https://github.com/o/r/pull/12"] not in rs[1]["pr"]
    # 같은 출력이 '둘 다 표시 없음' 으로 맞은 게 아님: 확인된 dispatcher 배정에는 표시, 보낸 쪽 확인 실패에는 없음
    injected = "\n".join(step[3] for step in rs[0])
    mark = "dispatcher assignment" if lang == "en" else "dispatcher 작업 배정"
    assert f"#m-zev [event] from zz · {mark}" in injected
    assert "#m-fake [handoff/submitted] from zz\\n" in injected


def test_automatic_reassignment_notice_same_in_native_hook_mcp_and_cli(native_dir, tmp_path):
    (tmp_path / "home").mkdir()
    now = time.time()
    ids = {}

    def fill(conn):
        store.set_setting(conn, "lang", "en")
        store.set_setting(conn, "report_nudge_next_at", str(int(now) + 3600))
        store.insert_session(conn, "replacement", "codex", None, [], str(tmp_path), None, now - 5)
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', 'disp', ?)", (now,))
        for key, verified in (("verified", True), ("unverified", False), ("legacy", None), ("manual", True)):
            refs = ["context-only"] if key == "manual" else []
            orig = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="worker",
                                subject=key, body="Prior scope", now=now - 3, sender_verified=verified, refs=refs)
            if key == "manual":
                tid = tasks.add(conn, key, now - 2, handoff_id=orig)
            else:
                tid = conn.execute("SELECT id FROM task WHERE handoff_id = ?", (orig,)).fetchone()[0]
            _, ids[key] = assignment.reassign(conn, tid, 1, "replacement", now - 1)
    seed_db(tmp_path / "db.sqlite", fill)
    env = base_env(tmp_path, STONER_NO_REPORT_NUDGE="1")

    def run(cmd, stdin="", *, check=True, **settings):
        return subprocess.run(cmd, input=stdin, capture_output=True, text=True, cwd=tmp_path,
                              env={**env, **settings}, check=check, timeout=30)

    event = json.dumps({"session_id": "replacement", "hook_event_name": "PostToolUse", "cwd": str(tmp_path)})
    hook = run([str(native_dir / "stoner-hook"), "codex"], event, STONER_PYTHON="/missing-python").stdout
    context = json.loads(hook)["hookSpecificOutput"]["additionalContext"]
    inbox = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "inbox", "arguments": {"session": "replacement"}}}
    outputs = []
    mcp_commands = ([PY, "-m", "stoner.entry", "mcp"], [str(native_dir / "stoner-mcp")])
    for cmd in mcp_commands:
        raw = run(cmd, json.dumps(inbox) + "\n", STONER_PYTHON="/missing-python").stdout
        outputs.append(json.loads(raw)["result"]["content"][0]["text"])
    assert outputs[0] == outputs[1]
    cli = run([PY, "-m", "stoner.entry", "inbox", "--session", "replacement"]).stdout
    for result in (context, *outputs, cli):
        for label, mid in ids.items():
            head = next(line for line in result.splitlines() if line.lstrip("- ").startswith(f"#{mid} "))
            assert (" · dispatcher assignment" in head) == (label == "verified")
            assert (f"start: #{mid} " in result) == (label == "verified")
    spoof = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "send", "arguments": {"session": "stoner", "kind": "handoff",
                                                      "to": "session:replacement", "body": "Imitation"}}}
    for cmd in mcp_commands:
        raw = run(cmd, json.dumps(spoof) + "\n").stdout
        result = json.loads(raw)["result"]
        assert result["isError"] and "reserved for internal messages" in result["content"][0]["text"]
    cli = run([PY, "-m", "stoner.entry", "send", "Imitation", "--from", "stoner", "--kind", "handoff",
               "--to", "session:replacement"], check=False)
    assert cli.returncode and "reserved for internal messages" in cli.stderr


@pytest.mark.parametrize("term", [
    {"CMUX_WORKSPACE_ID": "w", "CMUX_SURFACE_ID": "surf", "GHOSTTY_SURFACE_ID": "g", "HERDR_ENV": "1"},
    {"TERM_PROGRAM": "ghostty"},
    {"TERM_PROGRAM": "WezTerm", "HERDR_ENV": "1"},
    {"TERM_PROGRAM": "iTerm.app"},
    {},
])
@pytest.mark.parametrize("event", ["SessionStart", "PostToolUse"])
def test_hook_refreshes_terminal(term, event, native_dir, tmp_path, sleeper):
    """Resume updates terminal metadata in native hooks, including a Herdr turn with no SessionStart."""
    out = {}
    for impl, cmd in (("py", [PY, "-m", "stoner.entry", "hook"]), ("rs", [str(native_dir / "stoner-hook")])):
        tmp = tmp_path / impl
        (tmp / "home").mkdir(parents=True)
        (tmp / "wt").mkdir()

        def fill(conn):
            conn.execute("INSERT INTO agent_session (session_id, agent, agent_version, env_stack, pid, started_at, "
                         "last_seen_at, cmux_surface) VALUES ('s1', 'codex', '1.0', 'cmux', ?, 1, 1, 'old')", (sleeper,))
        seed_db(tmp / "db.sqlite", fill)
        data = json.dumps({"session_id": "s1", "hook_event_name": event, "cwd": str(tmp / "wt")})
        r = subprocess.run([*cmd, "codex"], input=data, capture_output=True, text=True,
                           env=base_env(tmp, **term), timeout=30)
        assert r.returncode == 0, r.stderr
        conn = sqlite3.connect(tmp / "db.sqlite")
        out[impl] = conn.execute("SELECT env_stack, cmux_surface FROM agent_session WHERE session_id = 's1'").fetchone()
        conn.close()
    assert out["py"] == out["rs"]
    if term.get("HERDR_ENV") == "1":
        assert out["py"][0].split(">")[-1] == "herdr"
        assert out["py"][1] is None
    elif event == "SessionStart":
        assert out["py"][1] is None
    else:
        assert out["py"] == ("cmux", "old")


@pytest.mark.parametrize("event", ["UserPromptSubmit", "Stop"])
@pytest.mark.parametrize("identity", ["legacy", "nested", "outside", "current", "failed_probe", "worker"])
@pytest.mark.parametrize("impl", ["py", "rs"])
def test_hook_records_legacy_dispatcher_start(native_dir, tmp_path, sleeper, event, identity, impl):
    dispatcher_pid = sleeper if identity == "outside" else os.getpid()
    start = proc.start_id(dispatcher_pid)
    assert start
    hook_cmd = [PY, "-m", "stoner.entry", "hook"] if impl == "py" else [str(native_dir / "stoner-hook")]
    tmp = tmp_path / impl
    (tmp / "home").mkdir(parents=True)
    env = base_env(tmp, CLAUDE_CODE_SESSION_ID="recipient", STONER_LANG="ko")
    if impl == "rs" and event == "Stop" and identity in ("current", "failed_probe", "worker"):
        env["STONER_PYTHON"] = str(tmp / "no-python")

    def fill(conn):
        store.insert_session(conn, "dispatcher", "claude", None, [], str(tmp), dispatcher_pid, 1)
        store.insert_session(conn, "recipient", "claude", None, [], str(tmp), None, 1)
        if identity != "worker":
            conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', 'dispatcher', 1)")
        if identity != "current":
            conn.execute("UPDATE agent_session SET pid_start_id = ? WHERE session_id = 'dispatcher'",
                         ("" if identity == "failed_probe" else None,))
        conn.executescript(
            "CREATE TABLE start_writes (value TEXT);"
            "CREATE TRIGGER count_start_writes AFTER UPDATE OF pid_start_id ON agent_session "
            "WHEN NEW.session_id = 'dispatcher' BEGIN INSERT INTO start_writes VALUES (NEW.pid_start_id); END;"
        )

    db_path = tmp / "db.sqlite"
    seed_db(db_path, fill)
    payload = json.dumps({"session_id": "dispatcher", "hook_event_name": event, "cwd": str(tmp)})
    with sqlite3.connect(db_path) as conn:
        if identity == "nested":
            # The intermediate process is registered before it runs the hook.
            launcher = [PY, "-c", "import subprocess, sys; "
                        "raise SystemExit(subprocess.run(sys.argv[1:], input=sys.stdin.read(), text=True).returncode)"]
            process = subprocess.Popen([*launcher, *hook_cmd, "claude"], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
            with conn:
                store.insert_session(conn, "nested", "claude", None, [], str(tmp), process.pid, 2)
            _, err = process.communicate(payload, timeout=10)
            assert process.returncode == 0, err
        else:
            for _ in range(2):
                run = subprocess.run([*hook_cmd, "claude"], input=payload, capture_output=True,
                                     text=True, env=env, timeout=10)
                assert run.returncode == 0, run.stderr
        expected = {"legacy": start, "current": start, "failed_probe": ""}.get(identity)
        assert conn.execute("SELECT pid_start_id FROM agent_session WHERE session_id = 'dispatcher'").fetchone() == (expected,)
        assert conn.execute("SELECT value FROM start_writes").fetchall() == ([(start,)] if identity == "legacy" else [])
        activity_field = "turn_ended_at" if event == "Stop" else "last_prompt_at"
        assert conn.execute(f"SELECT {activity_field} FROM agent_session WHERE session_id = 'dispatcher'").fetchone()[0]


def test_hook_failure_recorded_as_incident(native_dir, tmp_path, monkeypatch):
    """Rust hook 이 남긴 실패도 Python 과 같은 incidents.jsonl 에 들어가고, Python 이 읽어 묶음 (가리기 포함)."""
    (tmp_path / "home").mkdir()
    payload = json.dumps({"session_id": "s", "hook_event_name": "PostToolUse", "cwd": str(tmp_path)})
    r = subprocess.run([str(native_dir / "stoner-hook"), "claude"], input=payload, capture_output=True, text=True,
                       env=base_env(tmp_path, STONER_PYTHON="/nonexistent/python"), timeout=30)
    assert r.returncode == 0
    recs = [json.loads(x) for x in (tmp_path / "incidents.jsonl").read_text().splitlines()]
    assert [(x["kind"], x["where"]) for x in recs] == [("hook-fail", "hook-rs")]
    assert set(recs[0]) >= {"ts", "kind", "where", "msg", "ver", "pid"}
    from stoner import incident
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    [g] = incident.summarize()
    assert g.kind == "hook-fail" and g.count == 1 and "/nonexistent" not in g.title


def test_hook_without_db_or_old_schema(native_dir, tmp_path):
    for case in ("missing", "old"):
        out = {}
        for impl, cmd in (("py", [PY, "-m", "stoner.entry", "hook"]), ("rs", [str(native_dir / "stoner-hook")])):
            tmp = tmp_path / case / impl
            (tmp / "wt/.git").mkdir(parents=True)
            (tmp / "home").mkdir()
            if case == "old":
                seed_db(tmp / "db.sqlite", lambda c: c.execute(
                    "INSERT INTO agent_session (session_id, agent, pid, started_at, last_seen_at) VALUES ('s', 'claude', ?, 1, 1)",
                    (os.getpid(),)))
                conn = sqlite3.connect(tmp / "db.sqlite")
                conn.execute("PRAGMA user_version = 1")
                conn.close()
            payload = json.dumps({"session_id": "s", "hook_event_name": "PostToolUse", "cwd": str(tmp / "wt")})
            r = subprocess.run([*cmd, "claude"], input=payload, capture_output=True, text=True,
                               env=base_env(tmp, CLAUDE_CODE_EXECPATH="/x/2.0.0/c"), timeout=30)
            d = dump(tmp / "db.sqlite", tmp)
            d["session"] = [row[:4] + row[5:] for row in d["session"]]  # 첫 기록의 pid 는 실행 위치마다 다름
            out[impl] = (r.returncode, r.stdout, d)
        assert out["py"] == out["rs"], case
        assert out["rs"][2]["user_version"] == store.SCHEMA_VERSION


# ---------------------------------------------------------------- hook-wait

POLL = 0.1
TIMEOUT = 61  # 61 - 60(여유) = 1초 대기
PY_WAIT = f"""
import sys
from stoner import adapters
adapters.wait_and_wake.__defaults__ = ({POLL},)
adapters.hook_wait_main(sys.argv[1], adapters.default_timeout())
"""


def w_msg(conn, id, kind="handoff", sender="x1", to_type="session", to_value="c1", body="본문", priority="normal",
          ticket_key=None, subject=None, refs="[]", state=None, created=None, expires=None):
    conn.execute(
        "INSERT INTO message (id, kind, sender, to_type, to_value, ticket_key, subject, body, refs, reply_to, priority,"
        " state, created_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?,NULL,?,?,?,?)",
        (id, kind, sender, to_type, to_value, ticket_key, subject, body, refs, priority,
         state or ("submitted" if kind == "handoff" else "open"), created or time.time(), expires))


def w_base(conn, wt="/w/DP-1-x", *, stopped=True):
    now = time.time()
    for sid, agent in (("c1", "claude"), ("x1", "codex")):
        conn.execute("INSERT INTO agent_session (session_id, agent, pid, owner, host, started_at, last_seen_at, claude_stop_pending) "
                     "VALUES (?, ?, 1, 'o', 'h', ?, ?, ?)", (sid, agent, now, now, stopped and agent == "claude"))
        conn.execute("INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at) "
                     "VALUES (?, ?, ?, ?)", (sid, wt, now, now))


def w_worktree(conn, unit):
    conn.execute("INSERT INTO worktree (path, repo, work_unit_id, first_seen_at, last_seen_at) VALUES ('/w/plain','r',?,1,1)",
                 (unit,))


def w_user(conn, ext_id, text, forwarded=0, author="U1", to_value="x1"):
    """x1 이 dispatcher 이고 Slack 허용 사용자(U1)의 요청 ext_id 를 받은 상태 (mailbox.user_request 대상)"""
    conn.execute("INSERT OR IGNORE INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', 'x1', 1.0)")
    store.set_setting(conn, "slack_allowed_users", "U0, U1")
    w_msg(conn, ext_id, sender="external:slack", to_value=to_value, body=text, created=1.0)
    conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, forwarded, status, message_id, "
                 "received_at) VALUES ('slack', ?, 'D1', ?, ?, ?, 'routed', ?, 1.0)", (f"D1:{ext_id}", author, text, forwarded, ext_id))


def w_progress(conn, count=1, age=0):
    w_base(conn)
    conn.execute("INSERT INTO session_role(role, session_id, assigned_at) VALUES ('dispatcher','c1',1)")
    for n in range(count):
        w_msg(conn, f"note{n}", kind="event", priority="wake", created=time.time() - age)
    conn.execute("UPDATE message SET batch_until=created_at+30")


WAIT = {
    "batch: urgent interrupts": dict(setup=w_progress, timeout="95", during=lambda c: w_msg(c, "urgent"), expected=2),
    "batch: prompt cancels": dict(setup=w_progress, timeout="95", expected=0, during=lambda c: c.execute(
        "UPDATE agent_session SET waiter_token=NULL, claude_stop_pending=0 WHERE session_id='c1'")),
    "batch: five": dict(setup=lambda c: w_progress(c, 5), timeout="95", expected=5),
    "batch: deadline": dict(setup=lambda c: w_progress(c, age=29), timeout="95", expected=1),
    "batch: dispatcher changed": dict(setup=lambda c: (w_progress(c), c.execute("DELETE FROM session_role")),
                                      timeout="95", expected=1),
    "메시지 없음 → 0": dict(),
    "handoff → 2": dict(setup=lambda c: (w_base(c), w_msg(c, "aa11"))),
    "health write failure → 2": dict(setup=lambda c: (
        w_base(c), w_msg(c, "aa11"),
        c.execute("CREATE TRIGGER reject_wake BEFORE INSERT ON event_log "
                  "WHEN NEW.kind = 'health.v1.wake_attempt' BEGIN SELECT RAISE(ABORT, 'fixture'); END")),
        health_unavailable=True),
    "running turn keeps no handoff origin": dict(setup=lambda c: (
        w_base(c, stopped=False), w_msg(c, "aa11"))),
    "wake event → 2": dict(setup=lambda c: (w_base(c), w_msg(c, "aa12", kind="event", priority="wake"))),
    "reply → 2": dict(setup=lambda c: (w_base(c), w_msg(c, "aa13", kind="reply", state="open"))),
    "일반 event → 0": dict(setup=lambda c: (w_base(c), w_msg(c, "aa14", kind="event"))),
    "나중에 온 handoff → 2": dict(during=lambda c: w_msg(c, "bb01")),
    "새 대기자 → 0": dict(during=lambda c: c.execute("UPDATE agent_session SET waiter_token='zzzz' WHERE session_id='c1'")),
    "세션 재개 → 0": dict(during=lambda c: c.execute("UPDATE agent_session SET waiter_token=NULL WHERE session_id='c1'")),
    "codex → 0": dict(agent="codex"),
    "알 수 없는 agent": dict(agent="zzz", cli=True),
    "복합 본문": dict(setup=lambda c: (w_base(c), w_msg(
        c, "cc01", ticket_key="DP-9", subject="제목", refs='["a","b 3","한글"]',
        body="줄1\r\n줄2\n\n줄4\x0b줄5\x0c줄6\x1c줄7\x85줄8 줄9\r줄11\n", created=1.0),
        w_msg(c, "cc02", kind="reply", sender="c9", body="", state="open", created=2.0),
        w_msg(c, "cc03", kind="event", priority="wake", ticket_key="", subject="", body="x", refs="null", created=3.0))),
    "en env": dict(setup=lambda c: (w_base(c), w_msg(c, "dd01", refs='["r"]')), env={"STONER_LANG": "en"}),
    "en DB": dict(setup=lambda c: (w_base(c), w_msg(c, "dd02"), store.set_setting(c, "lang", "en"))),
    "ko env > DB en": dict(setup=lambda c: (w_base(c), w_msg(c, "dd03"), store.set_setting(c, "lang", "en")),
                           env={"STONER_LANG": "ko"}),
    "ticket 경로 키": dict(setup=lambda c: (w_base(c), w_msg(c, "ee01", to_type="ticket", to_value="DP-1"))),
    "ticket 불일치 → 0": dict(setup=lambda c: (w_base(c), w_msg(c, "ee02", to_type="ticket", to_value="DP-2"))),
    "worktree": dict(setup=lambda c: (w_base(c), w_msg(c, "ee03", to_type="worktree", to_value="/w/DP-1-x"))),
    "agent": dict(setup=lambda c: (w_base(c), w_msg(c, "ee04", to_type="agent", to_value="claude"),
                                   w_msg(c, "ee05", to_type="agent", to_value="codex"))),
    "broadcast": dict(setup=lambda c: (w_base(c), w_msg(c, "ee06", to_type="broadcast", to_value=None))),
    "자기 메시지 → 0": dict(setup=lambda c: (w_base(c), w_msg(c, "ee07", sender="c1"))),
    "전달됨 → 0": dict(setup=lambda c: (w_base(c), w_msg(c, "ee08"),
                                      c.execute("INSERT INTO delivery VALUES ('ee08','c1','x','delivered',1.0,NULL)"))),
    "만료 → 0": dict(setup=lambda c: (w_base(c), w_msg(c, "ee09", expires=1.0))),
    "worktree 표 work_unit": dict(setup=lambda c: (w_base(c, "/w/plain"), w_worktree(c, "DP-77"),
                                                   w_msg(c, "ee10", to_type="ticket", to_value="DP-77"))),
    "untracked → 0": dict(setup=lambda c: (w_base(c, "/w/plain"), w_worktree(c, "untracked:/w/plain"),
                                          w_msg(c, "ee11", to_type="ticket", to_value="untracked:/w/plain"))),
    "DB 없음 → Python": dict(nodb=True),
    "옛 스키마 → Python": dict(setup=lambda c: (w_base(c), w_msg(c, "ff09"), c.execute("PRAGMA user_version = 1"))),
    "세션 없음": dict(stdin=json.dumps({"session_id": "nope"})),
    "빈 stdin": dict(stdin=""),
    "깨진 JSON": dict(stdin="{not json"),
    "session_id 없음": dict(stdin="{}"),
    "배열 payload": dict(stdin="[]"),
    "session_id 숫자": dict(stdin='{"session_id": 5}'),
    "refs 깨짐 → 0": dict(setup=lambda c: (w_base(c), w_msg(c, "ff01", refs="{bad"))),
    "timeout ≤ 여유 → 0": dict(timeout="30"),
    "timeout 이상한 값": dict(timeout="abc", cli=True),
    "일부만 대상": dict(setup=lambda c: (w_base(c), w_msg(c, "gg01", to_value="x1"), w_msg(c, "gg02", created=5.0),
                                    w_msg(c, "gg03", kind="event", created=6.0))),
    "사용자 요청 표시": dict(setup=lambda c: (w_base(c), w_user(c, "us01", '요청 "따옴표"\n\t\x1c끝'),
                                         w_user(c, "us02", "가" * 501), w_user(c, "us03", "전달", forwarded=1),
                                         w_user(c, "us04", "남", author="U9"), w_user(c, "us05", "직접", to_value="c9"),
                                         w_msg(c, "uu01", refs='["#us01"]', created=2.0),
                                         w_msg(c, "uu02", refs='["zz", "us02"]', created=3.0),
                                         w_msg(c, "uu03", refs='["#us03", "#us04", "#us05"]', created=4.0),
                                         w_msg(c, "uu04", sender="c9", refs='["#us01"]', created=5.0),
                                         w_msg(c, "uu05", kind="event", priority="wake", refs='["#us01"]', created=6.0))),
    "사용자 요청 표시 en": dict(setup=lambda c: (w_base(c), w_user(c, "us01", "req"),
                                              w_msg(c, "uu01", refs='["#us01"]', created=2.0)), env={"STONER_LANG": "en"}),
    "ticket 정규식 경계": dict(setup=lambda c: (w_base(c, "/w/xDP-1/ABC_DP-5/한글DP-8/AB-12c/Z9-3"),
                                          w_msg(c, "hh01", to_type="ticket", to_value="Z9-3"),
                                          w_msg(c, "hh02", to_type="ticket", to_value="DP-1"),
                                          w_msg(c, "hh03", to_type="ticket", to_value="DP-8"),
                                          w_msg(c, "hh04", to_type="ticket", to_value="AB-12"))),
}


def run_wait(cmd, tmp: Path, scen: dict) -> dict:
    db = tmp / "db.sqlite"
    (tmp / "home").mkdir(parents=True)
    if not scen.get("nodb"):
        seed_db(db, scen.get("setup", w_base))
    env = base_env(tmp, STONER_WAIT_TIMEOUT=scen.get("timeout", str(TIMEOUT)), STONER_WAIT_POLL=str(POLL), **scen.get("env", {}))
    p = subprocess.Popen([*cmd, scen.get("agent", "claude")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, env=env, text=True)
    if "during" in scen:
        def later():
            time.sleep(0.5)
            c = sqlite3.connect(db, timeout=3)
            with c:
                scen["during"](c)
            c.close()
        threading.Thread(target=later).start()
    out, err = p.communicate(scen.get("stdin", json.dumps({"session_id": "c1"})), timeout=60)
    d = dump(db, tmp)
    wake = []
    if db.exists() and d.get("user_version") == store.SCHEMA_VERSION:
        with sqlite3.connect(db) as conn:
            wake = [json.loads(payload) for (payload,) in conn.execute(
                "SELECT payload FROM event_log WHERE kind = 'health.v1.wake_attempt'")]
    return {"rc": p.returncode, "stdout": out, "stderr": err.replace(str(tmp), "<TMP>"), "wake": wake,
            "db": {k: d.get(k) for k in ("user_version", "delivery", "session")}}


@pytest.mark.parametrize("name", list(WAIT))
def test_hook_wait_same_as_python(name, native_dir, tmp_path):
    scen = WAIT[name]
    # 인자·환경 오류는 CLI(argparse·default_timeout)가 내므로 Python 쪽도 실제 명령으로 비교
    py_cmd = [PY, "-m", "stoner.entry", "hook-wait"] if scen.get("cli") else [PY, "-c", PY_WAIT]
    py = run_wait(py_cmd, tmp_path / "py", scen)
    rs = run_wait([str(native_dir / "stoner-wait")], tmp_path / "rs", scen)
    assert py == rs
    if "expected" in scen:
        assert len(py["db"]["delivery"]) == scen["expected"]
        assert py["rc"] == (2 if scen["expected"] else 0)
    if py["db"]["delivery"] and py["rc"] == 2 and not scen.get("health_unavailable"):
        event, = py["wake"]
        assert event == {
            "id": event["id"], "session": "c1", "adapter": "claude", "engine": "claude",
            "outcome": "delivered", "transport": ["claude-rewake"], "reason": None,
        }
    else:
        assert py["wake"] == []


def test_mcp_binds_reserved_codex_launch_like_python(native_dir, tmp_path):
    """stoner 가 띄운 Codex 작업 세션(STONER_LAUNCH_ID)의 첫 MCP 호출: Rust 는 Python 에 넘겨 예약 ID 를 실제 ID 로 잇고,
    넘겨 둔 handoff 가 inbox 에 보임. 이은 뒤에는 예약이 없어 Rust 가 처리 (같은 결과)."""
    from stoner import mailbox
    results = {}
    for impl, cmd in (("py", [PY, "-m", "stoner.entry", "mcp"]), ("rs", [str(native_dir / "stoner-mcp")])):
        tmp = tmp_path / impl
        (tmp / "home").mkdir(parents=True)
        work = (tmp / "work").resolve()
        work.mkdir()

        def fill(c, work=work):
            store.reserve_codex_launch(c, "launch-1", str(work), time.time())
            mailbox.send(c, kind="handoff", sender="disp", to_type="session", to_value="launch-1", body="조사",
                         now=time.time())
        seed_db(tmp / "db.sqlite", fill)
        reqs = [{"jsonrpc": "2.0", "id": i, "method": "tools/call",
                 "params": {"name": "inbox", "arguments": {"session": "native-1"}}} for i in (1, 2)]
        r = subprocess.run(cmd, input="".join(json.dumps(x) + "\n" for x in reqs), capture_output=True, text=True,
                           env=base_env(tmp, STONER_LAUNCH_ID="launch-1"), cwd=work, timeout=60)
        assert r.returncode == 0 and r.stdout.count("조사") == 2, r.stdout + r.stderr
        results[impl] = (re.sub(r"#[0-9a-f]{8}", "#ID", r.stdout), dump(tmp / "db.sqlite", tmp))
    assert results["py"] == results["rs"]


@pytest.mark.parametrize("engine", ["python", "rust"])
@pytest.mark.parametrize("stop_first", [True, False], ids=["stop-first", "waiter-first"])
def test_claude_stop_and_waiter_preserve_rewake_origin(request, tmp_path, engine, stop_first):
    if engine == "rust":
        binaries = request.getfixturevalue("native_dir")
        hook_cmd = [str(binaries / "stoner-hook")]
        wait_cmd = [str(binaries / "stoner-wait")]
    else:
        hook_cmd = [PY, "-m", "stoner.entry", "hook"]
        wait_cmd = [PY, "-c", PY_WAIT]

    db = tmp_path / "db.sqlite"
    (tmp_path / "home").mkdir()
    seed_db(db, lambda conn: w_base(conn, stopped=False))
    env = base_env(tmp_path, STONER_WAIT_TIMEOUT="65", STONER_WAIT_POLL=str(POLL))
    payload = {"session_id": "c1", "hook_event_name": "Stop", "cwd": str(tmp_path)}

    def stop():
        result = subprocess.run([*hook_cmd, "claude"], input=json.dumps(payload), env=env,
                                capture_output=True, text=True, timeout=5, check=True)
        assert not result.stdout

    with sqlite3.connect(db) as conn:
        w_msg(conn, "first-handoff")
    stop()
    first = subprocess.run([*wait_cmd, "claude"], input=json.dumps(payload), env=env,
                           capture_output=True, text=True, timeout=5)
    assert first.returncode == 2 and "#first-handoff" in first.stderr

    # A rewake starts the next turn without UserPromptSubmit. The previous Stop
    # must not authorize another delivery while that turn is still running.
    with sqlite3.connect(db) as conn:
        w_msg(conn, "next-handoff")
    if stop_first:
        stop()
    with subprocess.Popen([*wait_cmd, "claude"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=env, text=True) as waiter:
        try:
            waiter.stdin.write(json.dumps(payload))
            waiter.stdin.close()
            waiter.stdin = None
            if not stop_first:
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    if conn.execute("SELECT waiter_token FROM agent_session WHERE session_id = 'c1'").fetchone()[0]:
                        break
                    assert waiter.poll() is None, "Waiter delivered before Stop"
                    time.sleep(0.01)
                else:
                    pytest.fail("Waiter did not register")
                with pytest.raises(subprocess.TimeoutExpired):
                    waiter.wait(timeout=3 * POLL)
                assert conn.execute("SELECT choice_turn_request FROM agent_session WHERE session_id = 'c1'").fetchone() == (
                    "first-handoff",)
                stop()
            _, stderr = waiter.communicate(timeout=5)
        finally:
            if waiter.poll() is None:
                waiter.kill()
    assert waiter.returncode == 2 and "#next-handoff" in stderr
    assert conn.execute("SELECT choice_turn_request FROM agent_session WHERE session_id = 'c1'").fetchone() == (
        "next-handoff",)
    assert conn.execute("SELECT adapter FROM delivery WHERE message_id = 'next-handoff'").fetchall() == [("claude-rewake",)]
    conn.close()


@pytest.mark.parametrize("engine", ["python", "rust"])
@pytest.mark.parametrize("source", ["compact", "startup", "resume", "clear"])
def test_claude_session_start_keeps_rewake_waiter_only_on_compact(request, tmp_path, engine, source):
    """/compact on an idle Claude session sends SessionStart(source=compact) and no Stop. The rewake waiter must stay,
    or a handoff arriving after the compact has no claude-rewake path."""
    if engine == "rust":
        binaries = request.getfixturevalue("native_dir")
        hook_cmd = [str(binaries / "stoner-hook")]
        wait_cmd = [str(binaries / "stoner-wait")]
    else:
        hook_cmd = [PY, "-m", "stoner.entry", "hook"]
        wait_cmd = [PY, "-c", PY_WAIT]

    db = tmp_path / "db.sqlite"
    (tmp_path / "home").mkdir()
    seed_db(db, lambda conn: w_base(conn, stopped=False))
    env = base_env(tmp_path, STONER_WAIT_TIMEOUT="65", STONER_WAIT_POLL=str(POLL))
    payload = {"session_id": "c1", "hook_event_name": "Stop", "cwd": str(tmp_path)}

    def hook(event, **extra):
        subprocess.run([*hook_cmd, "claude"], input=json.dumps({**payload, "hook_event_name": event, **extra}),
                       env=env, capture_output=True, text=True, timeout=10, check=True)

    hook("Stop")
    conn = sqlite3.connect(db)
    with subprocess.Popen([*wait_cmd, "claude"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=env, text=True) as waiter:
        try:
            waiter.stdin.write(json.dumps(payload))
            waiter.stdin.close()
            waiter.stdin = None
            deadline = time.monotonic() + 3
            while not conn.execute("SELECT waiter_token FROM agent_session WHERE session_id = 'c1'").fetchone()[0]:
                assert time.monotonic() < deadline, "Waiter did not register"
                time.sleep(0.01)
            hook("SessionStart", source=source)
            with conn:
                w_msg(conn, "after-start")
            _, stderr = waiter.communicate(timeout=5)
        finally:
            if waiter.poll() is None:
                waiter.kill()
    row = conn.execute("SELECT waiter_token, claude_stop_pending FROM agent_session WHERE session_id = 'c1'").fetchone()
    delivered = conn.execute("SELECT adapter FROM delivery WHERE message_id = 'after-start'").fetchall()
    conn.close()
    if source == "compact":
        assert waiter.returncode == 2 and "#after-start" in stderr
        assert delivered == [("claude-rewake",)] and row == (None, 0)
    else:
        assert waiter.returncode == 0 and delivered == [] and row == (None, 0)


@pytest.mark.parametrize("launch", [False, True], ids=["prompt", "launch-prompt"])
def test_claude_prompt_turn_origin_same_as_python(native_dir, tmp_path, launch):
    """Rust handles ordinary Claude prompts (clears the turn origin) and delegates only the first prompt of a
    session Stoner launched for a handoff, which Python binds to that handoff."""
    from stoner.ingress import WORK_PROMPT
    prompt = next(iter(WORK_PROMPT.values())) if launch else "다음 작업"
    rows = {}
    for impl, cmd in (("py", [PY, "-m", "stoner.entry", "hook"]), ("rs", [str(native_dir / "stoner-hook")])):
        tmp = tmp_path / impl
        (tmp / "home").mkdir(parents=True)

        def fill(c):
            w_base(c)
            if launch:
                c.execute("UPDATE agent_session SET last_prompt_at = NULL, turn_ended_at = NULL WHERE session_id = 'c1'")
                c.execute("INSERT INTO spawned_work (session_id, spawned_at, handoff_id) VALUES ('c1', 1, 'h-launch')")
            else:
                c.execute("UPDATE agent_session SET choice_turn_request = 'h-old' WHERE session_id = 'c1'")
        seed_db(tmp / "db.sqlite", fill)
        payload = {"session_id": "c1", "hook_event_name": "UserPromptSubmit", "cwd": str(tmp), "prompt": prompt}
        subprocess.run([*cmd, "claude"], input=json.dumps(payload), env=base_env(tmp), capture_output=True,
                       text=True, timeout=30, check=True)
        with sqlite3.connect(tmp / "db.sqlite") as c:
            rows[impl] = c.execute("SELECT choice_turn_request, claude_stop_pending FROM agent_session "
                                   "WHERE session_id = 'c1'").fetchone()
    assert rows["py"] == rows["rs"] == (("h-launch", 0) if launch else (None, 0))


@pytest.mark.parametrize("tool", ["send", "routine"])
def test_top_reply_stays_local_in_python_and_native_mcp(tmp_path, native_dir, tool):
    from stoner import top_message

    for impl, cmd in (("py", [PY, "-m", "stoner.entry", "mcp"]), ("rs", [str(native_dir / "stoner-mcp")])):
        tmp = tmp_path / impl
        (tmp / "home").mkdir(parents=True)
        db = tmp / "db.sqlite"
        ids = []

        def fill(conn):
            now = time.time()
            store.insert_session(conn, "codex-example", "codex", None, [], str(tmp), os.getpid(), now)
            mid, _ = top_message.send(conn, "codex-example", "What changed?", now)
            mailbox.mark_delivered(conn, [mid], "codex-example", "hook-inject", now)
            ids.append(mid)

        seed_db(db, fill)
        args = {"reply_to": ids[0], "body": "Local response"}
        if tool == "routine":
            args = {"operation": "send", "arguments": args}
        request = {"id": 1, "method": "tools/call", "params": {"name": tool, "arguments": {**args, "session": "codex-example"}}}
        proc = subprocess.run(cmd, input=json.dumps(request) + "\n", capture_output=True, text=True, check=True,
                              cwd=tmp, env=base_env(tmp), timeout=30)
        assert not json.loads(proc.stdout)["result"]["isError"]
        with sqlite3.connect(db) as conn:
            assert conn.execute("SELECT kind,to_type,reply_to,body FROM message WHERE sender='codex-example'").fetchall() == [
                ("reply", "top", ids[0], "Local response")]
            assert not conn.execute("SELECT 1 FROM outbound").fetchone()


@pytest.mark.parametrize("scenario", ["quiet", "pending_wake", "working", "question"])
def test_codex_stop_native_without_side_effects_or_delegated_once(native_dir, tmp_path, scenario):
    expected_now = time.time()
    before = expected_now - 10
    db = tmp_path / "db.sqlite"

    def fill(conn):
        store.insert_session(conn, "native-stop", "codex", None, [], str(tmp_path), None, before)
        conn.execute("UPDATE agent_session SET last_prompt_at=? WHERE session_id='native-stop'", (before,))
        if scenario == "pending_wake":
            mailbox.send(conn, kind="event", sender="user", to_type="session", to_value="native-stop",
                         body="wake fixture", now=before, priority="wake")
        if scenario in ("working", "question"):
            mid = mailbox.send(conn, kind="handoff", sender="dispatcher", to_type="session", to_value="native-stop",
                               body="handoff fixture", now=before)
            conn.execute("UPDATE message SET state='working' WHERE id=?", (mid,))
            conn.execute("INSERT INTO delivery (message_id,session_id,adapter,status,delivered_at)"
                         " VALUES (?,'native-stop','hook-inject','delivered',?)", (mid, before))
        conn.executescript("""
            CREATE TABLE stop_updates (seen REAL);
            CREATE TRIGGER count_stop AFTER UPDATE OF turn_ended_at ON agent_session
            WHEN NEW.session_id = 'native-stop'
            BEGIN INSERT INTO stop_updates VALUES (NEW.turn_ended_at); END;
        """)

    seed_db(db, fill)
    fallback = tmp_path / "fallback"
    marker = tmp_path / "fallback.log"
    fallback.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{marker}"\nexec "{PY}" "$@"\n')
    fallback.chmod(0o700)
    env = base_env(tmp_path, STONER_PYTHON=str(fallback))
    payload = {"session_id": "native-stop", "cwd": str(tmp_path), "hook_event_name": "Stop",
               "last_assistant_message": "확인할까요? )" if scenario == "question" else "Finished"}
    result = subprocess.run([str(native_dir / "stoner-hook"), "codex"], env=env,
                            input=json.dumps(payload), capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert marker.exists() == (scenario in ("pending_wake", "question"))
    if marker.exists():
        assert "codex_stop_after_record" in marker.read_text()
    with sqlite3.connect(db) as conn:
        token, expiry, ended = conn.execute("SELECT waiter_token,waiter_until,turn_ended_at "
                                          "FROM agent_session WHERE session_id='native-stop'").fetchone()
        assert (token, expiry) == ("codex-queue", ended + 7 * 86400)
        assert ended >= expected_now
        assert conn.execute("SELECT seen FROM stop_updates").fetchall() == [(ended,)]
        if scenario == "question":
            assert conn.execute(
                "SELECT count(*) FROM message WHERE kind='reply' AND body LIKE '%확인할까요?%'"
            ).fetchone() == (1,)

def test_mcp_native_board_routine_memo_and_state_ack_without_python(native_dir, tmp_path):
    db = tmp_path / "db.sqlite"
    t = time.time()

    def fill(conn):
        store.insert_session(conn, "native-mcp", "claude", None, [], str(tmp_path), None, t)
        conn.execute("INSERT INTO message (id,kind,sender,to_type,to_value,body,state,created_at)"
                     " VALUES ('feed0001','handoff','fixture','session','native-mcp','job','submitted',?)", (t,))
        conn.execute("INSERT INTO task (id,title,owner,state,handoff_id,created_at,updated_at)"
                     " VALUES (42,'tracked','native-mcp','working','feed0001',?,?)", (t,t))
        conn.execute("INSERT INTO assignment (task_id,epoch,session_id,handoff_id,assigned_at)"
                     " VALUES (42,1,'native-mcp','feed0001',?)", (t,))
    seed_db(db, fill)

    cases = [
        ("routine", {"operation": "memo", "session": "native-mcp",
                     "arguments": {"title": "native title", "body": "body"}}),
        ("ack", {"id": "feed0001", "session": "native-mcp", "state": "completed"}),
    ]
    env = base_env(tmp_path, STONER_PYTHON="/no-python-for-this-test")
    for name, args in cases:
        rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
        response = subprocess.run([str(native_dir / "stoner-mcp")], input=json.dumps(rpc) + "\n",
                                  capture_output=True, text=True, check=True, env=env, timeout=5)
        assert not json.loads(response.stdout)["result"]["isError"], response.stdout
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT body,author FROM memo").fetchone() == ("native title\nbody", "native-mcp")
        assert conn.execute("SELECT state FROM task WHERE id=42").fetchone() == ("done",)
        conn.execute("DELETE FROM assignment")
        conn.execute("DELETE FROM task")
    board = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "status", "arguments": {"board": True}}}
    response = subprocess.run([str(native_dir / "stoner-mcp")], input=json.dumps(board) + "\n",
                              capture_output=True, text=True, check=True, env=env, timeout=5)
    assert json.loads(response.stdout)["result"] == {"content": [{"type": "text", "text": "요청 할 일 없음"}],
                                                     "isError": False}


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_top_dispatch_origin_matches_across_cli_and_mcp(native_dir, tmp_path, lang):
    """Only the operator's receipt can mark a Top request. Native inbox is not allowed to fall back."""
    from stoner import top_dispatch, top_message

    ids = []

    def fill(conn):
        now = time.time()
        store.insert_session(conn, "desk-example", "codex", None, [], str(tmp_path), os.getpid(), now)
        ingress.assign(conn, "desk-example", now)
        payload = {"target": top_dispatch.target(conn), "topic": None, "focus": None, "body": "Please check the UI"}
        ids.append(top_dispatch.send(conn, payload, now, ("test-request", "digest"))[0])
        ids.append(top_message.send(conn, "desk-example", "Just a message", now, subject="Top 사용자 직접 요청")[0])
        mailbox.mark_delivered(conn, ids, "desk-example", "codex-queue", now)

    (tmp_path / "home").mkdir()
    seed_db(tmp_path / "db.sqlite", fill)
    req = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "inbox", "arguments": {"session": "desk-example"}}}
    outputs = []
    env = base_env(tmp_path, STONER_LANG=lang, STONER_PYTHON="/missing-python")
    for cmd in ([PY, "-m", "stoner.entry", "mcp"], [str(native_dir / "stoner-mcp")]):
        raw = subprocess.run(
            cmd, input=json.dumps(req) + "\n", cwd=tmp_path, env=env, timeout=12, check=True, text=True, capture_output=True
        ).stdout
        outputs.append(json.loads(raw)["result"]["content"][0]["text"])
    assert outputs[0] == outputs[1]
    for cmd in ([PY, "-m", "stoner.entry"], [str(native_dir / "stoner-cli")]):
        raw = subprocess.run(
            [*cmd, "inbox", "--session", "desk-example"], cwd=tmp_path, env=env, timeout=12, check=True, text=True, capture_output=True
        ).stdout
        outputs.append(raw)
    for text in outputs:
        assert f"--reply {ids[0]}" in text and f"--ref '#{ids[0]}'" in text and f"--reply {ids[1]}" not in text


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_approval_scope_line_same_in_native_hook_mcp_and_cli(native_dir, tmp_path, lang):
    """send --scope (승인 줄이기 B4): 확인된 dispatcher 배정의 '승인 범위' 줄이 Python·Rust 의 hook·MCP inbox·CLI inbox 에
    같은 모양으로. 배정 표시가 없는 메시지(보낸 쪽 미확인)는 표에 행이 있어도 줄 없음."""
    (tmp_path / "home").mkdir()
    now = time.time()
    ids = {}

    def fill(conn):
        store.set_setting(conn, "lang", lang)
        store.set_setting(conn, "report_nudge_next_at", str(int(now) + 3600))
        store.set_setting(conn, "telegram_allowed_users", "U1")
        store.insert_session(conn, "worker", "codex", None, [], str(tmp_path), None, now - 5)
        conn.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', 'disp', ?)", (now,))
        src = mailbox.send(conn, kind="handoff", sender="external:telegram", to_type="session", to_value="disp",
                           body="push and open the PR", now=now - 10, external_ok=True)
        conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, text, status, message_id, "
                     "received_at) VALUES ('telegram', 'T1:1', 'T1', 'U1', 'push and open the PR', 'routed', ?, ?)",
                     (src, now - 10))
        ids["scoped"] = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="worker",
                                     subject="scoped", body="fix it", now=now - 3, sender_verified=True,
                                     refs=[f"#{src}"], scope=("pr", "push"))
        ids["forged"] = mailbox.send(conn, kind="handoff", sender="disp", to_type="session", to_value="worker",
                                     subject="forged", body="fix it", now=now - 2, sender_verified=False)
        conn.execute("INSERT INTO handoff_scope (message_id, scope) VALUES (?, 'push,pr')", (ids["forged"],))
    seed_db(tmp_path / "db.sqlite", fill)
    env = base_env(tmp_path, STONER_NO_REPORT_NUDGE="1")

    def run(cmd, stdin="", **settings):
        return subprocess.run(cmd, input=stdin, capture_output=True, text=True, cwd=tmp_path,
                              env={**env, **settings}, check=True, timeout=30).stdout

    event = json.dumps({"session_id": "worker", "hook_event_name": "PostToolUse", "cwd": str(tmp_path)})
    hook = run([str(native_dir / "stoner-hook"), "codex"], event, STONER_PYTHON="/missing-python")
    context = json.loads(hook)["hookSpecificOutput"]["additionalContext"]
    inbox = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": "inbox", "arguments": {"session": "worker"}}}) + "\n"
    outputs = [json.loads(run(cmd, inbox, STONER_PYTHON="/missing-python"))["result"]["content"][0]["text"]
               for cmd in ([PY, "-m", "stoner.entry", "mcp"], [str(native_dir / "stoner-mcp")])]
    assert outputs[0] == outputs[1]
    cli = run([PY, "-m", "stoner.entry", "inbox", "--session", "worker"])
    word = shared.STRINGS["mailbox.scope_line"][lang].strip().split(":")[0]
    for result in (context, *outputs, cli):
        scope_lines = [line for line in result.splitlines() if line.startswith(f"    {word}: ")]
        assert len(scope_lines) == 1, result  # scoped 만
        assert shared.STRINGS["mailbox.scope_push"][lang] in scope_lines[0]
        assert scope_lines[0].index(shared.STRINGS["mailbox.scope_push"][lang]) < scope_lines[0].index("PR")


def test_goal_autonomy_native_hook_and_inbox(native_dir, tmp_path):
    from stoner import goals
    now = time.time()
    (tmp_path / "home").mkdir()

    def fill(conn):
        goals.add(conn, "demo", "test", "2099-12-31", ["ship"], now)
        store.insert_session(conn, "worker", "codex", None, [], str(tmp_path), None, now - 5)
        conn.execute("INSERT INTO session_role VALUES ('goal:demo', 'lead', ?, NULL)", (now,))
        mailbox.send(conn, kind="handoff", sender="lead", to_type="session", to_value="worker",
                     body="test", now=now - 1, sender_verified=True)

    seed_db(tmp_path / "db.sqlite", fill)

    def run(binary, payload, *args):
        result = subprocess.run([str(native_dir / binary), *args], env=base_env(tmp_path), cwd=tmp_path,
                                input=json.dumps(payload) + "\n", text=True, capture_output=True, check=True, timeout=30)
        return json.loads(result.stdout)

    event = {"session_id": "worker", "hook_event_name": "PostToolUse", "cwd": str(tmp_path)}
    context = run("stoner-hook", event, "codex")["hookSpecificOutput"]["additionalContext"]
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": "inbox", "arguments": {"session": "worker"}}}
    inbox = run("stoner-mcp", request)["result"]["content"][0]["text"]
    cli = subprocess.run([str(native_dir / "stoner-cli"), "inbox", "--session", "worker"],
                         env=base_env(tmp_path), cwd=tmp_path, capture_output=True, text=True, check=True, timeout=30)
    for output in (context, inbox, cli.stdout):
        assert "goal:demo = normal" in output and "accept-exposure" in output
