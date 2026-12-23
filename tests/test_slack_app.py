"""Slack 개인 앱 모드: 가짜 Slack Web API + 가짜 Socket Mode 로 받기 → 우편함 → 스레드 회신·반응·파일까지."""
import json
import time

import pytest

from stoner import channels, hook, ingress, mailbox, store
from stoner.channels import ChannelError
from stoner.channels.slack import app as slack
from tests.slack_fake import APP, BOT, BOT_USER, FakeSlack, dm, mention


@pytest.fixture(autouse=True)
def _all_sessions_from_channel(monkeypatch):
    """이 파일의 세션은 채널에서 시작한 작업으로 봄 (거르는 동작은 test_remote 의 from_channel 테스트)."""
    from stoner import remote
    monkeypatch.setattr(remote, "from_channel", lambda conn, sid: True)


OWNER = "UOWNER"
DM = "DUOWNER"


@pytest.fixture
def fake(monkeypatch):
    f = FakeSlack()
    monkeypatch.setenv("STONER_SLACK_API", f.url)
    monkeypatch.setenv("STONER_SLACK_BOT_TOKEN", BOT)
    monkeypatch.setenv("STONER_SLACK_APP_TOKEN", APP)
    monkeypatch.setattr(slack.SocketMode, "REOPEN_SEC", 0)
    yield f
    f.close()


@pytest.fixture
def conn(monkeypatch):
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    c = store.connect()
    with c:
        store.set_setting(c, "slack_mode", "app")
        store.set_setting(c, "slack_allowed_users", OWNER)
    return c


@pytest.fixture
def ch(fake, conn):
    c = channels.get("slack", conn)
    assert isinstance(c, slack.SlackApp)
    yield c
    c.socket.drop()


def step(conn, ch, timeout=2.0):
    return ingress.step(conn, ch, timeout, log=lambda *_: None)


def connect(conn, ch, fake):
    assert step(conn, ch, 0) == []
    fake.sock.current  # 서버 쪽 연결이 잡힐 때까지


def test_dm_goes_to_dispatcher_with_eyes_reaction_and_ack(fake, conn, ch):
    connect(conn, ch, fake)
    fake.names[OWNER] = "owner"
    fake.sock.push_event(dm(OWNER, "배포 상태 &lt;prod&gt; 확인", "1700000001.000100"), "Ev1")
    (m, r), = step(conn, ch)
    assert r.status == "routed"
    assert (m.external_id, m.thread_ref, m.author_name, m.text) == (
        f"{DM}:1700000001.000100", f"{DM}:1700000001.000100", "owner", "배포 상태 <prod> 확인")
    row = conn.execute("SELECT sender, to_type, to_value, body FROM message WHERE id = ?", (r.message_id,)).fetchone()
    assert row == ("external:slack", "role", "dispatcher", "배포 상태 <prod> 확인")
    assert fake.reactions[(DM, "1700000001.000100")] == {"eyes"}
    assert fake.methods("chat.postMessage") == []  # 반응을 달았으면 접수 글을 보내지 않음
    assert "env-Ev1" in fake.sock.acks
    assert store.get_setting(conn, "slack_chat", "") == DM  # 먼저 보낼 때는 DM 에 새 글로
    assert json.loads(ingress.get_cursor(conn, "slack")) == {DM: "1700000001.000100"}


def test_thread_reply_with_footer_files_and_reaction_states(fake, conn, ch, tmp_path):
    connect(conn, ch, fake)
    fake.sock.push_event(dm(OWNER, "리포트 줘", "1700000001.000100"), "Ev1")
    (_, r), = step(conn, ch)
    report = tmp_path / "daily.html"
    report.write_bytes(b"<html>report</html>")
    with conn:
        store.set_setting(conn, "attach_dirs", str(tmp_path))
        reply_id = mailbox.send(conn, kind="reply", sender="sess-1", to_type="channel", to_value="slack",
                                body="# 결과\n- **완료** `ok`\n```\na < b\n```", now=time.time(), reply_to=r.message_id,
                                attach=[str(report)])
    assert ingress.flush_outbound(conn, ch, time.time(), log=lambda *_: None) == 1
    post, = fake.methods("chat.postMessage")
    assert (post["channel"], post["thread_ts"]) == (DM, "1700000001.000100")
    blocks = json.loads(post["blocks"])
    assert blocks[0]["text"]["text"] == "*결과*\n• *완료* `ok`\n```\na &lt; b\n```"
    assert blocks[1]["type"] == "context" and f"#{reply_id}" in blocks[1]["elements"][0]["text"]
    up, = fake.methods("files.getUploadURLExternal")
    assert (up["filename"], up["length"]) == ("daily.html", str(len(b"<html>report</html>")))
    assert list(fake.uploads.values()) == [b"<html>report</html>"]
    done, = fake.methods("files.completeUploadExternal")
    assert (done["channel_id"], done["thread_ts"]) == (DM, "1700000001.000100")
    ext = conn.execute("SELECT external_id, status FROM outbound WHERE message_id = ?", (reply_id,)).fetchone()
    assert ext[1] == "sent" and ext[0].startswith(f"{DM}:")

    key = (DM, "1700000001.000100")
    with conn:
        mailbox.ack(conn, r.message_id, "sess-1", time.time(), "accepted")
    ingress.sync_reactions(conn, ch, time.time(), log=lambda *_: None)
    assert fake.reactions[key] == {"writing_hand"}
    with conn:
        mailbox.ack(conn, r.message_id, "sess-1", time.time(), "completed")
    ingress.sync_reactions(conn, ch, time.time(), log=lambda *_: None)
    assert fake.reactions[key] == {"+1"}


def test_user_reply_in_bot_thread_links_to_previous_message(fake, conn, ch):
    connect(conn, ch, fake)
    fake.sock.push_event(dm(OWNER, "첫 요청", "1700000001.000100"), "Ev1")
    (_, first), = step(conn, ch)
    fake.sock.push_event(dm(OWNER, "추가로 이것도", "1700000002.000100", thread_ts="1700000001.000100"), "Ev2")
    (m, r), = step(conn, ch)
    assert m.thread_ref == f"{DM}:1700000001.000100" and m.reply_to_ext == f"{DM}:1700000001.000100"
    assert conn.execute("SELECT reply_to FROM message WHERE id = ?", (r.message_id,)).fetchone()[0] == first.message_id


def test_duplicate_events_are_processed_once(fake, conn, ch):
    connect(conn, ch, fake)
    ev = dm(OWNER, "한 번만", "1700000001.000100")
    fake.sock.push_event(ev, "Ev1", "env-a")
    fake.sock.push_event(ev, "Ev1", "env-b")    # Slack 재전송 (같은 event_id)
    fake.sock.push_event(ev, "Ev1-other", "env-c")  # 다른 event_id 로 같은 메시지
    done = step(conn, ch)
    time.sleep(0.1)
    assert len(done) == 1
    assert conn.execute("SELECT COUNT(*) FROM inbound").fetchone()[0] == 1
    assert {"env-a", "env-b", "env-c"} <= set(fake.sock.acks)  # 중복이어도 ack 는 함 (안 하면 계속 재전송)


def test_reconnect_backfills_missed_dms(fake, conn, ch):
    connect(conn, ch, fake)
    fake.sock.push_event(dm(OWNER, "하나", "1700000001.000100"), "Ev1")
    assert len(step(conn, ch)) == 1
    fake.sock.drop()
    fake.history[DM] = [
        {"type": "message", "user": OWNER, "text": "하나", "ts": "1700000001.000100"},
        {"type": "message", "user": OWNER, "text": "끊긴 동안 보냄", "ts": "1700000002.000100"},
        {"type": "message", "bot_id": "B1", "user": BOT_USER, "text": "봇 글", "ts": "1700000003.000100"},
    ]
    done = step(conn, ch, 0.5)
    assert [m.text for m, _ in done] == ["끊긴 동안 보냄"]
    hist, = fake.methods("conversations.history")
    assert (hist["channel"], hist["oldest"]) == (DM, "1700000001.000100")
    assert len(fake.methods("apps.connections.open")) == 2
    assert json.loads(ingress.get_cursor(conn, "slack")) == {DM: "1700000002.000100"}


def test_link_slash_command_shows_user_id_only_to_caller(fake, conn, ch):
    connect(conn, ch, fake)
    fake.sock.push_command("UNEW", envelope_id="env-link")
    fake.sock.push_command("UNEW", command="/other", envelope_id="env-other")
    assert step(conn, ch, 0.5) == []  # 우편함에 안 들어감
    deadline = time.monotonic() + 2
    while "env-other" not in fake.sock.acks and time.monotonic() < deadline:
        time.sleep(0.01)
    assert "stoner config set slack_allowed_users UNEW" in fake.sock.ack_payloads["env-link"]["text"]
    assert "env-other" in fake.sock.acks and "env-other" not in fake.sock.ack_payloads
    assert not fake.methods("chat.postMessage")


def test_disconnect_envelope_reconnects(fake, conn, ch):
    connect(conn, ch, fake)
    fake.sock.current.send_text(json.dumps({"type": "disconnect", "reason": "refresh_requested"}))
    step(conn, ch, 0.5)
    assert len(fake.methods("apps.connections.open")) == 2
    fake.sock.push_event(dm(OWNER, "새 연결로", "1700000005.000100"), "Ev5")
    assert [m.text for m, _ in step(conn, ch)] == ["새 연결로"]


def test_failed_backfill_keeps_cursor_and_retries(fake, conn, ch):
    connect(conn, ch, fake)
    fake.sock.push_event(dm(OWNER, "하나", "1700000001.000100"), "Ev1")
    step(conn, ch)
    fake.sock.drop()
    fake.fail["conversations.history"] = "ratelimited"
    fake.history[DM] = [{"type": "message", "user": OWNER, "text": "놓친 것", "ts": "1700000002.000100"}]
    step(conn, ch, 0.3)
    assert json.loads(ingress.get_cursor(conn, "slack")) == {DM: "1700000001.000100"}
    del fake.fail["conversations.history"]
    assert [m.text for m, _ in step(conn, ch, 0.3)] == ["놓친 것"]


def test_allowed_users_mentions_and_ignored_events(fake, conn, ch):
    connect(conn, ch, fake)
    fake.sock.push_event(dm("UOTHER", "나도", "1700000001.000100"), "Ev1")
    fake.sock.push_event(mention(OWNER, "채널에서 부름", "1700000002.000100"), "Ev2")
    fake.sock.push_event(dm(OWNER, "봇 글", "1700000003.000100", bot_id="B1"), "Ev3")
    fake.sock.push_event(dm(OWNER, "편집", "1700000004.000100", subtype="message_changed"), "Ev4")
    fake.sock.push_event({"type": "message", "channel_type": "channel", "channel": "CGEN", "user": OWNER,
                          "text": "멘션 없는 채널 글", "ts": "1700000005.000100"}, "Ev5")
    done = step(conn, ch)
    assert [(m.author_id, r.status) for m, r in done] == [("UOTHER", "rejected"), (OWNER, "routed")]
    m = done[1][0]
    assert (m.text, m.thread_ref, m.home_ref) == ("채널에서 부름", "CGEN:1700000002.000100", "CGEN")
    assert fake.methods("chat.postMessage") == []  # 허용 목록이 있으면 낯선 사람에게 답하지 않음


def test_channel_mention_keeps_dm_as_default_and_notices_go_to_dm(fake, conn, ch):
    """채널에서 @멘션해도 기본 대화(알림·[보내기] 확인)는 DM 으로 남고, 그 요청에 대한 알림도 DM 으로 감."""
    connect(conn, ch, fake)
    fake.sock.push_event(dm(OWNER, "안녕", "1700000001.000100"), "Ev1")
    fake.sock.push_event(mention(OWNER, "이거 분석가능?", "1700000002.000100"), "Ev2")
    (_, _), (_, r) = step(conn, ch)
    assert store.get_setting(conn, "slack_chat", "") == DM
    ingress.notify(conn, ch, r.message_id, "⚠️ 세션 무응답", log=lambda *_: None)
    post = fake.methods("chat.postMessage")[-1]
    assert post["channel"] == DM and "thread_ts" not in post


def test_unconfigured_allowlist_hints_user_id(fake, conn, ch):
    with conn:
        store.set_setting(conn, "slack_allowed_users", "")
    connect(conn, ch, fake)
    fake.sock.push_event(dm("UNEW", "안녕", "1700000001.000100"), "Ev1")
    step(conn, ch)
    post, = fake.methods("chat.postMessage")
    assert "UNEW" in post["text"] and "slack_allowed_users" in post["text"]
    assert post["thread_ts"] == "1700000001.000100"


def test_long_reply_is_split_in_one_thread_with_footer_last(fake, conn, ch):
    ext = ch.reply(f"{DM}:1700000001.000100", ("가" * 100 + "\n") * 60, None, footer="▸ 📮 disp · #abcd")
    posts = fake.methods("chat.postMessage")
    assert len(posts) >= 3 and all(p["thread_ts"] == "1700000001.000100" for p in posts)
    assert "blocks" not in posts[0] and "#abcd" in json.loads(posts[-1]["blocks"])[1]["elements"][0]["text"]
    assert ext.startswith(f"{DM}:")


def test_new_post_without_thread_continues_in_its_own_thread(fake, conn, ch):
    ch.reply(DM, "가" * 3000 + "\n" + "나" * 100, None)
    first, second = fake.methods("chat.postMessage")
    assert "thread_ts" not in first and second["thread_ts"]


def test_file_failure_becomes_notice_not_exception(fake, conn, ch, tmp_path):
    fake.fail["files.getUploadURLExternal"] = "not_allowed_token_type"
    f = tmp_path / "x.txt"
    f.write_text("x")
    assert ch.reply(f"{DM}:1700000001.000100", "본문", None, files=[str(f)])
    notice = fake.methods("chat.postMessage")[-1]
    assert "x.txt" in notice["text"] and notice["thread_ts"] == "1700000001.000100"


@pytest.mark.parametrize("env,value,needle", [
    ("STONER_SLACK_BOT_TOKEN", "not-a-token", "xoxb-"),
    ("STONER_SLACK_APP_TOKEN", "xoxb-" + "1" * 30, "xapp-"),
])
def test_token_shape_errors_do_not_leak_token(fake, conn, monkeypatch, env, value, needle):
    monkeypatch.setenv(env, value)
    ch = channels.get("slack", conn)
    with pytest.raises(ChannelError) as e:
        ch.receive(None, 0)
    assert needle in str(e.value) and value not in str(e.value)


def test_rejected_token_hint_without_token(fake, conn, monkeypatch):
    wrong = "xoxb-" + "9" * 30
    monkeypatch.setenv("STONER_SLACK_BOT_TOKEN", wrong)
    ch = channels.get("slack", conn)
    with pytest.raises(ChannelError) as e:
        ch.receive(None, 0)
    assert "invalid_auth" in str(e.value) and "stoner channel setup slack" in str(e.value) and wrong not in str(e.value)


def test_render_mrkdwn():
    assert slack.render("**굵게** & <태그>") == "*굵게* &amp; &lt;태그&gt;"
    assert slack.render("# 제목\n  * 항목\n`a<b`") == "*제목*\n  • 항목\n`a&lt;b`"
    assert slack.render("```\n**그대로** <x>\n```") == "```\n**그대로** &lt;x&gt;\n```"
    assert slack.render("```\n열린 블록") == "```\n열린 블록\n```"


def test_parse_event_strips_mention_and_marks_share():
    m = slack.parse_event(mention(OWNER, "해줘", "1.2", thread_ts="1.0"), BOT_USER)
    assert (m.text, m.thread_ref, m.reply_to_ext) == ("해줘", "CGEN:1.0", "CGEN:1.0")
    shared = slack.parse_event(dm(OWNER, "", "1.3", attachments=[{"is_share": True}]), BOT_USER)
    assert shared.forwarded
    assert slack.parse_event(dm(BOT_USER, "내 글", "1.4"), BOT_USER) is None


# ---------- 권한 확인·질문 원격 답변 (remote.py) ----------

@pytest.fixture
def remote_env(fake, conn, ch, monkeypatch):
    from stoner import adapters, remote
    keys = []
    monkeypatch.setattr(adapters, "cmux_surface_of", lambda pid: "SURF")
    monkeypatch.setattr(remote, "_screen", lambda s: "╭────╮\n│ Bash command │\n│   uv run pytest -q │\n│ Do you want to proceed? │\n│ ❯ 1. Yes │\n│   2. No │\n╰────╯")
    monkeypatch.setattr(remote, "_cmux", lambda *a: keys.append(a) or True)
    connect(conn, ch, fake)
    with conn:
        store.set_setting(conn, "slack_chat", DM)
    hook.handle("claude", {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": "/tmp"}, 10.0)
    return remote, keys


def test_permission_buttons_are_answered_from_slack(fake, conn, ch, remote_env):
    remote, keys = remote_env
    now = time.time()
    remote.handle_hook("claude", {"session_id": "s1", "hook_event_name": "PermissionRequest", "tool_name": "Bash",
                                  "tool_input": {"command": "uv run pytest -q"}}, now)
    remote.handle_hook("claude", {"session_id": "s1", "hook_event_name": "Notification",
                                  "notification_type": "permission_prompt", "message": "x"}, now + 1)
    token = conn.execute("SELECT token FROM remote_ask").fetchone()[0]
    ingress.remote_flush(conn, ch, now + 2, log=lambda *_: None)
    post, detail = fake.methods("chat.postMessage")[-2:]
    blocks = json.loads(post["blocks"])
    assert post["channel"] == DM and "uv run pytest -q" not in blocks[0]["text"]["text"]
    assert [e["value"] for e in blocks[1]["elements"]] == [f"ra:{token}:y", f"ra:{token}:n"]
    ts = conn.execute("SELECT external_id FROM remote_ask").fetchone()[0].partition(":")[2]
    assert detail["thread_ts"] == ts and "uv run pytest -q" in detail["text"]  # 명령은 버튼 글의 스레드 답글

    fake.sock.push_action("UOTHER", DM, ts, f"ra:{token}:y", envelope_id="env-other")  # 허용 안 된 사람
    (_, r), = step(conn, ch)
    assert r.status == "rejected" and keys == []

    fake.sock.push_action(OWNER, DM, ts, f"ra:{token}:y")
    (m, r), = step(conn, ch)
    assert m.callback_id == f"{DM}:{OWNER}" and r.callback == "✅ 허용함"
    assert keys == [("send", "--force", "--surface", "SURF", "1")]
    upd = fake.methods("chat.update")[-1]
    assert upd["ts"] == ts and upd["text"].endswith("✅ 허용함") and "actions" not in upd["blocks"]
    eph = fake.methods("chat.postEphemeral")[-1]
    assert (eph["channel"], eph["user"], eph["text"]) == (DM, OWNER, "✅ 허용함")
    assert "env-act" in fake.sock.acks


def test_input_wait_is_answered_by_slack_thread_reply(fake, conn, ch, remote_env, tmp_path):
    remote, keys = remote_env
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "A 로 할까요?"}]}}))
    now = time.time()
    remote.handle_hook("claude", {"session_id": "s1", "hook_event_name": "Notification", "notification_type": "idle_prompt",
                                  "transcript_path": str(transcript)}, now)
    ingress.remote_flush(conn, ch, now + 1, log=lambda *_: None)
    ts = conn.execute("SELECT external_id FROM remote_ask").fetchone()[0].partition(":")[2]
    fake.sock.push_event(dm(OWNER, "B 로 해", "1700000900.000100", thread_ts=ts), "EvQ")
    (_, r), = step(conn, ch)
    assert r.reply == "입력함 → s1"
    assert keys == [("paste", "--surface", "SURF", "--submit", "--", "B 로 해")]


def test_parse_action_keeps_thread_for_buttons_inside_a_thread():
    from tests.slack_fake import action
    from stoner.channels.slack import app as slack_app
    inside = slack_app.parse_action(action("U1", "D1", "200.1", "dl:s", thread_ts="100.1"))
    assert (inside.thread_ref, inside.reply_to_ext) == ("D1:100.1", "D1:200.1")
    top = slack_app.parse_action(action("U1", "D1", "100.1", "ra:t:y", thread_ts="100.1"))  # 답글 달린 부모 글
    assert top.thread_ref == "D1"
    assert slack_app.parse_action(action("U1", "D1", "100.1", "ra:t:y")).thread_ref == "D1"


def test_permission_prompt_after_channel_mention_goes_only_to_dm(fake, conn, ch, remote_env):
    """채널에서 @멘션한 뒤 생긴 권한 확인(명령 전문 포함)은 공유 채널이 아니라 DM 에만 (보안 #17)."""
    remote, _ = remote_env
    fake.sock.push_event(mention(OWNER, "이거 고쳐줘", "1700000002.000100"), "Ev-m")
    step(conn, ch)
    assert store.get_setting(conn, "slack_chat", "") == DM
    before = len(fake.methods("chat.postMessage"))
    now = time.time()
    remote.handle_hook("claude", {"session_id": "s1", "hook_event_name": "PermissionRequest", "tool_name": "Bash",
                                  "tool_input": {"command": "uv run pytest -q"}}, now)
    remote.handle_hook("claude", {"session_id": "s1", "hook_event_name": "Notification",
                                  "notification_type": "permission_prompt", "message": "x"}, now + 1)
    ingress.remote_flush(conn, ch, now + 2, log=lambda *_: None)
    posts = fake.methods("chat.postMessage")[before:]
    assert posts and {p["channel"] for p in posts} == {DM}
