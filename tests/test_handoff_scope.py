"""handoff 승인 범위 (`send --scope push,pr`, 승인 줄이기 B4).

확인된 dispatcher 가 사용자 원문(채널·터미널 ref)을 붙여 넘긴 handoff 에만 범위를 기록하고, 받는 쪽 머리줄 아래에
stoner 가 '승인 범위' 줄을 붙임 → 작업 세션(특히 Codex)이 push·PR 마다 원문을 다시 요구하지 않게.
범위는 작업 브랜치 push·PR 생성뿐. merge·release·main push 같은 값은 없음.
"""
import sys

import pytest

from stoner import cli, mailbox, shared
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
