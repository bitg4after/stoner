"""handoff 승인 범위 (`send --scope push,pr`, 승인 줄이기 B4).

확인된 dispatcher 가 사용자 원문(채널·터미널 ref)을 붙여 넘긴 handoff 에만 범위를 기록하고, 받는 쪽 머리줄 아래에
stoner 가 '승인 범위' 줄을 붙임 → 작업 세션(특히 Codex)이 push·PR 마다 원문을 다시 요구하지 않게.
범위는 작업 브랜치 push·PR 생성뿐. merge·release·main push 같은 값은 없음.
"""
import sys

import pytest

from stoner import cli, mailbox, shared, store
from tests.test_assignment_lease_cli import DISP, NOW, OTHER, WORK, channel_request, conn  # noqa: F401


def _send(conn, *, sender=DISP, refs=None, scope=("push", "pr"), verified=True, kind="handoff"):  # noqa: F811
    refs = [channel_request(conn)] if refs is None else refs
    with conn:
        return mailbox.send(conn, kind=kind, sender=sender, to_type="session", to_value=WORK, body="do it",
                            now=NOW, refs=refs, sender_verified=verified, scope=scope)


def _msg(conn, mid):  # noqa: F811
    return mailbox._row(conn.execute(f"SELECT {mailbox.COLUMNS}, tags FROM message WHERE id = ?", (mid,)).fetchone())


def _inbox(conn, mid):  # noqa: F811
    return mailbox.render([_msg(conn, mid)], conn)


def test_scope_from_verified_dispatcher_with_user_original_is_shown(conn):  # noqa: F811
    mid = _send(conn)
    line = mailbox.scope_line(conn, _msg(conn, mid))
    assert line and "push" in line and "PR" in line and "merge" in line  # 범위 밖(merge 등)도 적어 둠
    assert line in _inbox(conn, mid).splitlines()


def test_no_scope_no_line(conn):  # noqa: F811
    mid = _send(conn, scope=())
    assert mailbox.scope_line(conn, _msg(conn, mid)) is None


@pytest.mark.parametrize("case", ["no-ref", "not-dispatcher", "unverified", "event", "bad-value"])
def test_scope_refused(conn, case):  # noqa: F811
    kw = {"no-ref": {"refs": []}, "not-dispatcher": {"sender": OTHER}, "unverified": {"verified": False},
          "event": {"kind": "event"}, "bad-value": {"scope": ("push", "merge")}}[case]
    with pytest.raises(ValueError, match="scope"):
        _send(conn, **kw)
    assert conn.execute("SELECT COUNT(*) FROM handoff_scope").fetchone() == (0,)


def test_row_without_verified_mark_is_not_shown(conn):  # noqa: F811
    """표에 행이 있어도 확인된 dispatcher 배정 표시가 없는 메시지면 줄을 붙이지 않음."""
    mid = _send(conn, scope=())
    with conn:
        conn.execute("INSERT INTO message_unverified_sender (message_id) VALUES (?)", (mid,))
        conn.execute("INSERT INTO handoff_scope (message_id, scope) VALUES (?, 'push,pr')", (mid,))
    assert mailbox.scope_line(conn, _msg(conn, mid)) is None


def test_cli_scope_option(conn, monkeypatch):  # noqa: F811
    from stoner import mailbox as mb
    monkeypatch.setattr(mb, "sender_verified", lambda *a, **kw: True)
    monkeypatch.setattr(cli, "_push", lambda conn: None)
    src = channel_request(conn)
    monkeypatch.setattr(sys, "argv", ["stoner", "send", "--from", DISP, "--kind", "handoff", "--to",
                                      f"session:{WORK}", "--ref", f"#{src}", "--scope", "pr,push", "go"])
    cli.main()
    assert conn.execute("SELECT scope FROM handoff_scope").fetchall() == [("push,pr",)]
    monkeypatch.setattr(sys, "argv", ["stoner", "send", "--from", DISP, "--kind", "handoff", "--to",
                                      f"session:{WORK}", "--ref", f"#{src}", "--scope", "merge", "go"])
    with pytest.raises(SystemExit):
        cli.main()


def test_prompts_explain_the_scope_line():
    for key in ("mailbox.header", "mcp.instructions"):
        for lang in ("ko", "en"):
            word = shared.STRINGS["mailbox.scope_line"][lang].strip().split(":")[0]
            assert word in shared.STRINGS[key][lang], (key, lang)


@pytest.mark.parametrize("state", ["completed", "expired"])
def test_scope_needs_an_open_unexpired_original(conn, state):  # noqa: F811
    """handoff_new 의 모델 선택 확인과 같은 기준: 끝났거나 만료된 원문으로는 범위를 못 붙임."""
    src = channel_request(conn)
    with conn:
        if state == "completed":
            conn.execute("UPDATE message SET state = 'completed' WHERE id = ?", (src,))
        else:
            conn.execute("UPDATE message SET expires_at = ? WHERE id = ?", (NOW - 1, src))
    with pytest.raises(ValueError, match="scope"):
        _send(conn, refs=[f"#{src}"])


def test_old_terminal_original_is_refused(conn):  # noqa: F811
    with conn:
        conn.execute("INSERT INTO terminal_prompt (id, session_id, text, at) VALUES ('p1', ?, 'push it', ?)",
                     (DISP, NOW - mailbox.DEFAULT_TTL - 1))
        conn.execute("INSERT INTO terminal_prompt (id, session_id, text, at) VALUES ('p2', ?, 'push it', ?)",
                     (DISP, NOW - 60))
    with pytest.raises(ValueError, match="scope"):
        _send(conn, refs=["#p1"])
    assert _send(conn, refs=["#p2"])


def test_scope_with_launch_outside_root_is_refused_before_a_card(conn, monkeypatch, tmp_path):  # noqa: F811
    """일회 승인 카드는 scope 를 싣지 못함 → 카드를 만들지 않고 바로 거절 (범위가 몰래 빠지지 않게)."""
    from stoner import ingress
    root, outside = tmp_path / "work", tmp_path / "outside"
    root.mkdir(), outside.mkdir()
    monkeypatch.setenv("STONER_ROOT", str(root))
    monkeypatch.setattr(mailbox, "sender_verified", lambda *a, **kw: True)
    with conn:
        ingress.assign(conn, DISP, NOW - 90)
        store.set_setting(conn, "dispatcher_command", "preset:tmux")
    from stoner import oprequest
    cards = []
    monkeypatch.setattr(oprequest, "request_launch", lambda *a, **kw: cards.append(a) or "r1")
    src = channel_request(conn)
    monkeypatch.setattr(sys, "argv", ["stoner", "send", "--from", DISP, "--kind", "handoff", "--to", f"new:{outside}",
                                      "--ref", f"#{src}", "--scope", "push,pr", "go"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert "scope" in str(e.value) and cards == []


def test_reassigned_scope_line_same_in_native_hook(native_dir, tmp_path):
    """stoner 가 새 세션으로 옮긴 handoff 의 배정 표시·ref·승인 범위 줄: Rust hook 이 Python 과 같은 글을 넣음."""
    import json
    import subprocess
    import time

    from stoner import assignment
    from tests.test_native_compare import base_env, seed_db
    (tmp_path / "home").mkdir()
    now = time.time()

    def fill(db):
        store.set_setting(db, "lang", "ko")
        store.set_setting(db, "report_nudge_next_at", str(int(now) + 3600))
        for sid in ("old", "worker"):
            store.insert_session(db, sid, "codex", None, [], str(tmp_path), None, now - 5)
        db.execute("INSERT INTO session_role (role, session_id, assigned_at) VALUES ('dispatcher', 'disp', ?)", (now,))
        db.execute("INSERT INTO terminal_prompt (id, session_id, text, at) VALUES ('p1', 'disp', 'push it', ?)", (now - 60,))
        hid = mailbox.send(db, kind="handoff", sender="disp", to_type="session", to_value="old", body="fix it", now=now - 3,
                           sender_verified=True, refs=["#p1"], scope=("push",))
        tid, = db.execute("SELECT id FROM task WHERE handoff_id = ?", (hid,)).fetchone()
        assignment._reassign(db, tid, 1, "worker", now - 1)
    seed_db(tmp_path / "db.sqlite", fill)
    event = json.dumps({"session_id": "worker", "hook_event_name": "PostToolUse", "cwd": str(tmp_path)})
    out = subprocess.run([str(native_dir / "stoner-hook"), "codex"], input=event, capture_output=True, text=True, cwd=tmp_path, check=True,
                         timeout=30, env=base_env(tmp_path, STONER_PYTHON="/missing-python", STONER_NO_REPORT_NUDGE="1")).stdout
    lines = json.loads(out)["hookSpecificOutput"]["additionalContext"].splitlines()
    scope = shared.STRINGS["mailbox.scope_line"]["ko"].format(scope=shared.STRINGS["mailbox.scope_push"]["ko"])
    assert "    refs: #p1" in lines and [x for x in lines if x.startswith("    승인 범위:")] == [scope]
    assert shared.STRINGS["mailbox.dispatcher_assignment"]["ko"] in next(x for x in lines if x.startswith("- #"))
