"""S9 one-time approvals for refused operations (docs/design/s9-approval-path.md), written before the implementation.

Only existing entry points are used: `stoner send` (attachment refusal and `--to new` launch refusal), one listener
cycle (`userrun.flush` + `ingress.flush_outbound`) and a code typed into the run approval chat. The tests do not name
the approval command: they take whatever `/<word> <6 digits>` the card in the run chat shows.

Regression tests pin what must stay true. Strict xfails record the design contract and must fail only because the
operation request path does not exist yet."""
import hashlib
import re
import sys
import time
from types import SimpleNamespace

import pytest

from stoner import cli, hook, ingress, mcp_server, store, userrun
from tests.test_userrun import DM, OTHER, OTHER_GROUP, OWNER, RUN_CHAT, FakeChannel, dm, group, quiet

T0 = 1_800_000_000.0
TTL = 600  # one-time exceptions: 10 minutes, separate from the 30-minute run default
DESIGN_COLUMNS = {"id", "kind", "requester", "canonical_subject", "destination", "payload_digest", "created_at",
                  "expires_at", "state", "source_message", "result_ref"}
CODE = re.compile(r"(/\w+ \d{6})\b")


@pytest.fixture(autouse=True)
def _fresh_listen():
    userrun.reset()
    yield
    userrun.reset()


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Run approvals configured as a human did in a terminal, one agent session and a file outside attach_dirs."""
    clock = {"now": T0}
    monkeypatch.setattr(time, "time", lambda: clock["now"])
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    monkeypatch.setenv("STONER_LANG", "ko")
    scripts, outside, root = tmp_path / "scripts", tmp_path / "outside", tmp_path / "work"
    for d in (scripts, outside, root / "repo"):
        d.mkdir(parents=True)
    monkeypatch.setenv("STONER_ROOT", str(root))
    conn = store.connect()
    with conn:
        store.set_setting(conn, "telegram_allowed_users", f"{OWNER},{OTHER}")
        store.set_setting(conn, "telegram_chat", DM)
        for key, value in {"run_enabled": "on", "run_chat": f"telegram:{RUN_CHAT}", "run_dirs": str(scripts),
                           "run_allowed_users": OWNER}.items():
            store.set_setting(conn, key, value)
            store.approve_setting(conn, key)
    hook.handle("claude", {"session_id": "agent-1", "hook_event_name": "SessionStart", "cwd": "/tmp"}, T0 - 50)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "agent-1")
    report = outside / "report.txt"
    report.write_bytes(b"quarterly numbers\nsecond line\n")
    return SimpleNamespace(conn=conn, ch=FakeChannel(), clock=clock, outside=outside, root=root, report=report,
                           tmp=tmp_path)


@pytest.fixture
def launcher(env, monkeypatch):
    """A dispatcher with a preset launch template; spawn only records its arguments."""
    hook.handle("claude", {"session_id": "disp", "hook_event_name": "SessionStart", "cwd": "/tmp"}, T0 - 40)
    with env.conn:
        ingress.assign(env.conn, "disp", T0 - 30)
        store.set_setting(env.conn, "dispatcher_command", "preset:tmux")
    spawned = []
    monkeypatch.setattr(ingress, "spawn",
                        lambda tpl, sid, cwd, prompt=None, name=None, **kw: spawned.append((sid, cwd)))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "disp")
    return spawned


def run_off(env):
    with env.conn:
        store.set_setting(env.conn, "run_enabled", "off")
        store.approve_setting(env.conn, "run_enabled")


def send_fails(monkeypatch, *argv) -> str:
    monkeypatch.setattr(sys, "argv", ["stoner", "send", *argv])
    with pytest.raises(SystemExit) as e:
        cli.main()
    return str(e.value)


def refuse_attach(env, monkeypatch, path=None) -> str:
    return send_fails(monkeypatch, "보고서", "--to", "channel:telegram", "--attach", str(path or env.report))


def refuse_launch(env, monkeypatch, target) -> str:
    return send_fails(monkeypatch, "밖에서 할 일", "--kind", "handoff", "--to", f"new:{target}")


def cycle(env, at: float) -> None:
    """One listener management cycle: approval cards and expiry, then outbound channel messages."""
    env.clock["now"] = at
    userrun.flush(env.conn, env.ch, at, log=quiet)
    ingress.flush_outbound(env.conn, env.ch, at, log=quiet)


def type_in(env, inbound, at: float) -> None:
    env.clock["now"] = at
    env.ch.queue.append(inbound)
    got, cursor = env.ch.receive(ingress.get_cursor(env.conn, "telegram"), 0)
    done = ingress.ingest(env.conn, got, cursor, "telegram", at)
    ingress._reply_direct(env.ch, done, log=quiet, conn=env.conn)
    cycle(env, at)


def requests(env) -> list[dict]:
    exists = env.conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'operation_request'").fetchone()
    if not exists:
        return []
    cur = env.conn.execute("SELECT * FROM operation_request ORDER BY created_at")
    names = [c[0] for c in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def only(env) -> dict:
    rows = requests(env)
    assert len(rows) == 1, f"expected one operation request, found {len(rows)}"
    return rows[0]


def card(env) -> str:
    posts = [text for thread, text, _ in env.ch.sent if thread == RUN_CHAT]
    assert posts, "no approval card in the run chat"
    return "\n".join(posts)


def code_of(env) -> str:
    found = CODE.search(card(env))
    assert found, "approval card shows no one-time code"
    return found.group(1)


def delivered(env, thread=DM) -> list[bytes]:
    """Attachment bytes that reached a conversation, either as uploaded bytes or as a file path."""
    out = [data for t, _, data in env.ch.docs if t == thread]
    for (t, _, _), files in zip(env.ch.sent, env.ch.files):
        if t == thread:
            out += [b"<path>" + f.encode() for f in files]
    return out


def leaked(env, secret: str) -> bool:
    """Whether a record agents can read through status, query or logs holds the text (every DB row)."""
    return secret in "\n".join(env.conn.iterdump())


# ---------- regressions: what S9 must keep ----------

def test_refusals_stay_inert_while_run_approvals_are_off(env, launcher, monkeypatch):
    run_off(env)
    assert "허용 폴더 밖" in refuse_attach(env, monkeypatch).splitlines()[0]
    assert "작업 폴더" in refuse_launch(env, monkeypatch, env.outside).splitlines()[0]
    cycle(env, T0 + 1)
    assert env.ch.sent == [] and env.ch.docs == [] and launcher == []
    assert env.conn.execute("SELECT COUNT(*) FROM message WHERE sender IN ('agent-1', 'disp')").fetchone()[0] == 0
    assert requests(env) == []


def test_refused_attachment_keeps_its_reason_and_sends_nothing_before_approval(env, monkeypatch):
    first = refuse_attach(env, monkeypatch).splitlines()[0]
    assert first.startswith("전송 실패") and "허용 폴더 밖" in first
    for at in (T0 + 1, T0 + TTL - 1, T0 + TTL + 1):
        cycle(env, at)
    assert delivered(env) == []
    assert env.conn.execute("SELECT COUNT(*) FROM message WHERE sender = 'agent-1'").fetchone()[0] == 0
    assert not leaked(env, "quarterly numbers")


def test_sensitive_files_are_never_offered_or_previewed(env, monkeypatch):
    for name in (".env", "id_rsa", "client_secret.json"):
        secret = env.outside / name
        secret.write_text(f"TOKEN_VALUE_{name}=hunter2\n")
        assert refuse_attach(env, monkeypatch, secret).startswith("전송 실패")
    cycle(env, T0 + 1)
    shown = "\n".join(text for _, text, _ in env.ch.sent) + "".join(d.decode("latin-1") for _, _, d in env.ch.docs)
    run_chat = "\n".join(text for thread, text, _ in env.ch.sent if thread == RUN_CHAT)
    # Fail closed before offering: no card means no code to type. Any code that does appear must still send nothing.
    for n, code in enumerate(CODE.findall(run_chat), 1):
        type_in(env, group(n, code), T0 + 10 + n)
    assert not CODE.search(run_chat)
    assert "hunter2" not in shown and delivered(env) == [] and not leaked(env, "hunter2")
    assert all(r["state"] != "approved" for r in requests(env))


def test_out_of_root_launch_never_spawns_without_approval(env, launcher, monkeypatch):
    assert "작업 폴더" in refuse_launch(env, monkeypatch, env.outside)
    for at in (T0 + 1, T0 + TTL + 1):
        cycle(env, at)
    assert launcher == []
    assert env.conn.execute("SELECT COUNT(*) FROM message WHERE sender = 'disp'").fetchone()[0] == 0


# ---------- design contract ----------

def test_fresh_install_has_empty_operation_request_table(env):
    cols = {r[1] for r in env.conn.execute("PRAGMA table_info(operation_request)")}
    assert DESIGN_COLUMNS <= cols
    assert requests(env) == []


def test_refused_attachment_records_one_request_with_frozen_identity(env, monkeypatch):
    first = refuse_attach(env, monkeypatch).splitlines()[0]
    assert "허용 폴더 밖" in first  # the original refusal stays visible to the agent
    req = only(env)
    assert req["kind"] == "attachment" and req["requester"] == "agent-1" and req["state"] == "requested"
    assert req["payload_digest"] == hashlib.sha256(env.report.read_bytes()).hexdigest()
    assert req["canonical_subject"] == str(env.report.resolve())
    assert req["destination"] and "telegram" in req["destination"]
    assert req["expires_at"] - req["created_at"] == TTL
    assert req["id"] in first  # agents learn the request ID from the refusal itself
    assert not leaked(env, "quarterly numbers")


def test_card_shows_full_descriptor_and_the_code_stays_in_the_run_chat(env, monkeypatch):
    env.report.write_bytes(b"x" * 12345)
    refuse_attach(env, monkeypatch)
    cycle(env, T0 + 1)
    shown, data = card(env), env.report.read_bytes()
    assert str(env.report.resolve()) in shown and hashlib.sha256(data).hexdigest() in shown
    assert str(len(data)) in shown and "telegram" in shown
    code = code_of(env).split()[-1]
    assert all(code not in text for thread, text, _ in env.ch.sent if thread != RUN_CHAT)
    assert not leaked(env, code)


def test_large_text_preview_is_bounded_and_redacted(env, monkeypatch):
    big = env.outside / "big.log"
    lines = ["api_key=sk-" + "a" * 32] + [f"line-{i:04d} payload" for i in range(1, 400)]
    big.write_text("\n".join(lines) + "\n")
    refuse_attach(env, monkeypatch, big)
    cycle(env, T0 + 1)
    shown = card(env)
    assert hashlib.sha256(big.read_bytes()).hexdigest() in shown
    assert "sk-" + "a" * 32 not in shown
    assert sum(f"line-{i:04d}" in shown for i in range(1, 400)) <= 2  # three lines in total, the first one redacted
    assert "line-0399" not in shown and ("400" in shown or "…" in shown or "..." in shown)  # truncation is shown


def test_binary_attachment_shows_a_label_not_its_bytes(env, monkeypatch):
    blob = env.outside / "image.bin"
    blob.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00MARKER-INSIDE-BINARY\x00" * 50)
    refuse_attach(env, monkeypatch, blob)
    cycle(env, T0 + 1)
    shown = card(env)
    assert hashlib.sha256(blob.read_bytes()).hexdigest() in shown and "MARKER-INSIDE-BINARY" not in shown


def test_approved_attachment_sends_frozen_bytes_once(env, monkeypatch):
    original = env.report.read_bytes()
    refuse_attach(env, monkeypatch)
    cycle(env, T0 + 1)
    code = code_of(env)
    type_in(env, group(1, code), T0 + 30)
    sent = delivered(env)
    assert len(sent) == 1
    assert sent[0] == original or sent[0].startswith(b"<path>") and open(sent[0][6:], "rb").read() == original
    req = only(env)
    assert req["state"] == "approved" and req["result_ref"]
    type_in(env, group(2, code), T0 + 40)  # a second press gets the existing result
    cycle(env, T0 + 50)
    assert len(delivered(env)) == 1
    assert not leaked(env, code.split()[-1])


def test_wrong_person_chat_or_forward_cannot_approve(env, monkeypatch):
    refuse_attach(env, monkeypatch)
    cycle(env, T0 + 1)
    code = code_of(env)
    type_in(env, group(1, code, author=OTHER), T0 + 10)
    type_in(env, dm(2, code), T0 + 11)
    type_in(env, group(3, code, chat=OTHER_GROUP), T0 + 12)
    type_in(env, group(4, code, forwarded=True), T0 + 13)
    assert delivered(env) == []
    assert [r["state"] for r in requests(env)] in (["requested"], ["presented"])


def test_withheld_approval_expires_at_the_deadline_without_side_effects(env, monkeypatch):
    refuse_attach(env, monkeypatch)
    cycle(env, T0 + 1)
    code = code_of(env)
    cycle(env, T0 + TTL - 1)
    assert only(env)["state"] != "expired"
    type_in(env, group(1, code), T0 + TTL)  # the deadline itself is too late
    cycle(env, T0 + TTL + 1)
    assert delivered(env) == [] and only(env)["state"] == "expired"


def test_source_replaced_after_the_card_fails_closed(env, monkeypatch):
    refuse_attach(env, monkeypatch)
    cycle(env, T0 + 1)
    code = code_of(env)
    env.report.write_bytes(b"swapped after approval was shown\n")
    type_in(env, group(1, code), T0 + 30)
    assert delivered(env) == []
    assert only(env)["state"] != "approved"


def test_listener_restart_expires_announced_requests(env, monkeypatch):
    refuse_attach(env, monkeypatch)
    cycle(env, T0 + 1)
    code = code_of(env)
    userrun.reset()  # a restarted listener has no pins
    cycle(env, T0 + 2)
    assert only(env)["state"] == "expired"
    type_in(env, group(1, code), T0 + 10)
    assert delivered(env) == []


def test_edited_request_rows_cannot_authorize_or_redirect(env, monkeypatch):
    refuse_attach(env, monkeypatch)
    cycle(env, T0 + 1)
    code = code_of(env)
    with env.conn:
        env.conn.execute("UPDATE operation_request SET state = 'approved', destination = ?, expires_at = ?",
                         (f"telegram:{OTHER_GROUP}", T0 + 86400))
    cycle(env, T0 + 5)
    assert delivered(env) == [] and delivered(env, OTHER_GROUP) == []
    type_in(env, group(1, code), T0 + 30)  # the pinned destination wins over the edited row
    assert delivered(env, OTHER_GROUP) == []
    cycle(env, T0 + TTL + 5)
    assert delivered(env, OTHER_GROUP) == []


def test_approved_out_of_root_launch_spawns_once_in_that_directory(env, launcher, monkeypatch):
    assert "작업 폴더" in refuse_launch(env, monkeypatch, env.outside).splitlines()[0]
    req = only(env)
    assert req["kind"] == "launch" and req["canonical_subject"] == str(env.outside.resolve())
    cycle(env, T0 + 1)
    assert str(env.outside.resolve()) in card(env)
    code = code_of(env)
    type_in(env, group(1, code), T0 + 30)
    assert len(launcher) == 1
    sid, cwd = launcher[0]
    assert cwd == str(env.outside.resolve())
    assert env.conn.execute("SELECT COUNT(*) FROM message WHERE kind = 'handoff' AND to_value = ?",
                            (sid,)).fetchone()[0] == 1
    type_in(env, group(2, code), T0 + 40)
    assert len(launcher) == 1


@pytest.mark.parametrize("surface", ["cli", "mcp"])
@pytest.mark.parametrize("model", [None, "gpt-6-luna"])
def test_out_of_root_approval_keeps_profile_selected_at_request_time(env, launcher, monkeypatch, surface, model):
    with env.conn:
        store.set_setting(env.conn, "worker_light_engine", "codex")
        if model:
            store.set_setting(env.conn, "worker_light_model", model)
    profiles = []
    spawn = ingress.spawn

    def capture(*args, **kwargs):
        profiles.append(kwargs["profile"])
        spawn(*args, **kwargs)

    monkeypatch.setattr(ingress, "spawn", capture)
    if surface == "cli":
        assert "작업 폴더" in send_fails(
            monkeypatch, "밖에서 할 일", "--kind", "handoff", "--to", f"new:{env.outside}", "--light")
    else:
        result = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                    "params": {"name": "send", "arguments": {
                                        "to": f"new:{env.outside}", "kind": "handoff", "body": "밖에서 할 일",
                                        "session": "disp", "light": True}}})["result"]
        assert result["isError"] and "작업 폴더" in result["content"][0]["text"]
    assert only(env)["destination"] == "new:codex"
    assert launcher == []

    with env.conn:
        store.set_setting(env.conn, "worker_light_engine", "claude")
        store.set_setting(env.conn, "worker_light_model", "sonnet")
    cycle(env, T0 + 1)
    assert "엔진 codex" in card(env) and (model or "기본 설정 사용") in card(env)
    type_in(env, group(1, code_of(env)), T0 + 30)
    (sid, cwd), = launcher
    assert cwd == str(env.outside.resolve())
    assert profiles[0].model == model
    assert env.conn.execute("SELECT engine FROM spawned_work WHERE session_id = ?", (sid,)).fetchone() == ("codex",)


@pytest.mark.parametrize("surface", ["cli", "mcp"])
def test_out_of_root_approval_keeps_and_shows_effort(env, launcher, monkeypatch, surface):
    profiles = []
    spawn = ingress.spawn
    monkeypatch.setattr(ingress, "spawn", lambda *a, **kw: (profiles.append(kw["profile"]), spawn(*a, **kw)))
    if surface == "cli":
        send_fails(monkeypatch, "밖에서 할 일", "--kind", "handoff", "--to", f"new:{env.outside}", "--effort", "xhigh")
    else:
        mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "send", "arguments": {
            "to": f"new:{env.outside}", "kind": "handoff", "body": "밖에서 할 일", "session": "disp", "effort": "xhigh"}}})
    cycle(env, T0 + 1)
    assert "추론 강도: xhigh" in card(env)  # 승인하는 사람이 비용을 보고 정하게
    type_in(env, group(1, code_of(env)), T0 + 30)
    assert [p.effort for p in profiles] == ["xhigh"]


def test_default_effort_and_explicit_medium_share_one_request(env, launcher, monkeypatch):
    argv = ("밖에서 할 일", "--kind", "handoff", "--to", f"new:{env.outside}")
    send_fails(monkeypatch, *argv)
    send_fails(monkeypatch, *argv, "--effort", "medium")
    only(env)  # 같은 기동이므로 카드 하나


def test_replaced_launch_directory_fails_closed(env, launcher, monkeypatch):
    target = env.tmp / "elsewhere"
    target.mkdir()
    refuse_launch(env, monkeypatch, target)
    cycle(env, T0 + 1)
    code = code_of(env)
    target.rename(env.tmp / "moved")
    (env.tmp / "decoy").mkdir()
    target.symlink_to(env.tmp / "decoy")  # same path, different directory
    type_in(env, group(1, code), T0 + 30)
    assert launcher == []
    assert only(env)["state"] != "approved"


def fail_deliveries(env, thread=DM, during=None):
    """Make sends to one conversation raise (an ambiguous send) or run `during` while the first one is in flight."""
    from stoner.channels import ChannelError
    reply, upload = env.ch.reply, env.ch.send_document

    def hit():
        if during is None:
            raise ChannelError("timed out after the request left")
        callback, env.ch._during = during, None
        if callback:
            callback()

    env.ch._during = during

    def guarded_reply(thread_ref, text, reply_to_ext, footer=None, files=()):
        if thread_ref == thread and files:
            if during is None:
                hit()
            out = reply(thread_ref, text, reply_to_ext, footer, files)
            if during is not None:
                hit()
            return out
        return reply(thread_ref, text, reply_to_ext, footer, files)

    def guarded_upload(thread_ref, name, data):
        if thread_ref == thread:
            if during is None:
                hit()
            out = upload(thread_ref, name, data)
            if during is not None:
                hit()
            return out
        return upload(thread_ref, name, data)

    env.ch.reply, env.ch.send_document = guarded_reply, guarded_upload


def test_restart_during_send_marks_execution_unknown_and_never_resends(env, monkeypatch):
    refuse_attach(env, monkeypatch)
    cycle(env, T0 + 1)
    code = code_of(env)
    reply, upload = env.ch.reply, env.ch.send_document
    fail_deliveries(env)
    type_in(env, group(1, code), T0 + 30)  # claimed, then the send ends without a receipt
    env.ch.reply, env.ch.send_document = reply, upload
    userrun.reset()  # the listener restarts with the outcome unknown
    cycle(env, T0 + 31)
    assert only(env)["state"] == "execution-unknown"
    type_in(env, group(2, code), T0 + 40)
    cycle(env, T0 + TTL + 5)
    assert delivered(env) == [] and only(env)["state"] == "execution-unknown"


def test_changed_destination_after_the_card_fails_closed(env, monkeypatch):
    refuse_attach(env, monkeypatch)
    cycle(env, T0 + 1)
    code = code_of(env)
    with env.conn:
        store.set_setting(env.conn, "telegram_chat", OTHER_GROUP)
        store.approve_setting(env.conn, "telegram_chat")
    type_in(env, group(1, code), T0 + 30)
    cycle(env, T0 + 31)
    assert delivered(env) == [] and delivered(env, OTHER_GROUP) == []
    assert only(env)["state"] != "approved"


def test_concurrent_presses_consume_the_approval_once(env, monkeypatch):
    refuse_attach(env, monkeypatch)
    cycle(env, T0 + 1)
    code = code_of(env)
    fail_deliveries(env, during=lambda: type_in(env, group(2, code), T0 + 30))  # same code arrives mid-send
    type_in(env, group(1, code), T0 + 30)
    cycle(env, T0 + 31)
    assert len(delivered(env)) == 1
    assert only(env)["state"] == "approved"


def test_oversized_target_descriptor_is_rejected_not_truncated(env, monkeypatch):
    monkeypatch.setattr(userrun, "POST_MAX", 400)
    monkeypatch.setattr(userrun, "PART", 300)
    deep = env.outside
    for i in range(6):
        deep = deep / (f"d{i}-" + "x" * 70)
    deep.mkdir(parents=True)
    target = deep / "report.txt"
    target.write_bytes(b"fits nowhere\n")
    refuse_attach(env, monkeypatch, target)
    cycle(env, T0 + 1)
    run_chat = "\n".join(text for thread, text, _ in env.ch.sent if thread == RUN_CHAT)
    assert not CODE.search(run_chat)  # nothing to approve
    assert only(env)["state"] in ("declined", "revoked", "expired")
    full, digest = str(target.resolve()), hashlib.sha256(target.read_bytes()).hexdigest()
    assert (full in run_chat or "x" * 70 not in run_chat) and (digest in run_chat or digest[:16] not in run_chat)
    assert delivered(env) == []
