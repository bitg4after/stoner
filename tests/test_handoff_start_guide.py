"""#244 후속: handoff 를 수락만 하고 턴을 끝내지 않게, 깨우기 알림뿐 아니라 받은 메시지를 읽는 모든 화면
(hook 주입 본문·stoner inbox·MCP inbox Python/Rust)과 감시기 재깨우기 알림에도 'accepted 면 이번 턴에 바로 시작' 안내."""
import time

import pytest

from stoner import adapters, hook, mailbox, shared, store, watchdog
from tests.test_assignment_fencing_cli import mcp, native_mcp, run

WORK = "11111111-2222-3333-4444-555555555555"
DISP = "99999999-8888-7777-6666-555555555555"


@pytest.fixture(autouse=True)
def work_session(monkeypatch):
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    hook.handle("codex", {"session_id": WORK, "hook_event_name": "SessionStart", "cwd": "/tmp"}, time.time() - 10)


def guide(en=False) -> str:
    entry = shared.STRINGS["mailbox.handoff_start"]
    return entry["en"] if en else shared.text("mailbox.handoff_start")


def deliver(conn, kind: str, now: float) -> str:
    with conn:
        mid = mailbox.send(conn, kind=kind, sender=DISP, to_type="session", to_value=WORK, body="일해 줘", now=now)
        mailbox.mark_delivered(conn, [mid], WORK, "test", now)
    return mid


def received(conn) -> list[mailbox.Message]:
    return [m for m, *_ in mailbox.inbox(conn, WORK)]


def test_render_adds_start_guide_only_for_open_handoffs():
    conn = store.connect()
    now = time.time()
    deliver(conn, "event", now)
    assert guide() not in mailbox.render(received(conn), conn)
    hid = deliver(conn, "handoff", now + 1)
    assert guide() in mailbox.render(received(conn), conn)
    with conn:
        mailbox.ack(conn, hid, WORK, now + 2, state="accepted")
    assert guide() in mailbox.render(received(conn), conn)  # 수락 뒤에도 (이번 턴에 시작해야 함)
    with conn:
        mailbox.ack(conn, hid, WORK, now + 3, state="completed")
    assert guide() not in mailbox.render(received(conn), conn)


def test_cli_and_mcp_inbox_carry_start_guide(monkeypatch, capsys):
    conn = store.connect()
    now = time.time()
    deliver(conn, "event", now)
    code, out = run(monkeypatch, capsys, WORK, "inbox")
    assert code == 0 and guide() not in out, out
    assert guide() not in mcp("inbox", session=WORK)
    deliver(conn, "handoff", now + 1)
    code, out = run(monkeypatch, capsys, WORK, "inbox")
    assert code == 0 and out.rstrip().endswith(guide()), out
    assert mcp("inbox", session=WORK).endswith(guide())


def test_native_mcp_inbox_carries_start_guide(native_dir, tmp_path):
    conn = store.connect()
    now = time.time()
    deliver(conn, "event", now)
    deliver(conn, "handoff", now + 1)
    [out] = native_mcp(native_dir, tmp_path, ("inbox", {"session": WORK}))
    assert out.endswith(guide(en=True)), out


def test_watchdog_rewake_notice_keeps_handoff_wording():
    """감시기 재깨우기(_notice)도 handoff 수를 넘겨 ack·착수 안내가 빠지지 않음 (첫 깨우기 pending_notice 와 같게)."""
    conn = store.connect()
    now = time.time()
    with conn:
        mailbox.send(conn, kind="handoff", sender=DISP, to_type="session", to_value=WORK, body="일해 줘", now=now)
    pending = [m for m in mailbox.pending_for(conn, WORK, now + 1) if mailbox.wake_eligible(m)]
    assert watchdog._notice(conn, WORK, 1) == adapters.pending_notice(conn, WORK, pending)
    assert "이번 턴에서 바로 작업을 시작" in watchdog._notice(conn, WORK, 1)
