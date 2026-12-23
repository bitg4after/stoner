"""Slack relay 서버 블랙박스 테스트 (docs/spec/relay-v1.md). 서버를 별도 프로세스로 띄우고 HTTP 와 가짜 Slack 으로만 검사함.
STONER_RELAY_CMD 로 다른 구현(예: Rust)을 넣어도 같은 테스트가 통과해야 함. 끝에 로컬 relay 채널 ↔ relay ↔ 가짜 Slack 끝까지.
STONER_RELAY_TEST_MYSQL=user:password@host:port 를 주면 서버마다 새 MySQL DB 를 만들어 MySQL 저장소로 같은 테스트를 돌림
(pymysql 필요: uv run --extra relay-mysql pytest). 없으면 SQLite — MySQL 이 없는 PC 에서도 전체가 돌게."""
import hashlib
import hmac
import http.client
import json
import os
import re
import select
import shlex
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from stoner import channels, hook, ingress, mailbox, peer, store
from stoner.channels import keychain
from stoner.channels.slack import cli as slack_cli, relay as slack_relay
from stoner.relay import db as relay_db
from tests.slack_fake import APP, BOT, FakeSlack, action, dm, mention

UA, UB, UC = "UALICE", "UBOB", "UCAROL"
BOUND_URL = re.compile(r"stoner relay: (http://127\.0\.0\.1:[1-9]\d*) ")


@pytest.fixture(autouse=True)
def _all_sessions_from_channel(monkeypatch):
    """이 파일의 세션은 채널에서 시작한 작업으로 봄 (거르는 동작은 test_remote 의 from_channel 테스트)."""
    from stoner import remote
    monkeypatch.setattr(remote, "from_channel", lambda conn, sid: True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(fn, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        got = fn()
        if got:
            return got
        time.sleep(0.02)
    raise AssertionError("timed out")


class Server:
    def __init__(self, fake: FakeSlack, tmp_path, events="socket", **env):
        self.fake = fake
        custom_cmd = os.environ.get("STONER_RELAY_CMD")
        # Alternate implementations may still require an explicit port and have different startup output.
        port = free_port() if custom_cmd else 0
        cmd = shlex.split(custom_cmd) if custom_cmd else [sys.executable, "-m", "stoner.relay", "serve"]
        run_id = uuid.uuid4().hex
        self.log = tmp_path / f"relay-{run_id}.log"
        full_env = {**os.environ, "STONER_SLACK_API": fake.url, "STONER_RELAY_BOT_TOKEN": BOT,
                    "STONER_RELAY_APP_TOKEN": APP, **self._mysql_env(run_id), **{k: str(v) for k, v in env.items()}}
        try:
            with self.log.open("w") as stderr:
                self.proc = subprocess.Popen(
                    cmd + ["--bind", f"127.0.0.1:{port}", "--db", str(tmp_path / f"relay-{run_id}.sqlite"), "--events", events],
                    env=full_env, stdout=subprocess.DEVNULL, stderr=stderr,
                )
            self.url = f"http://127.0.0.1:{port}" if port else wait_for(self._bound_url, 10)
            wait_for(self._healthy, 10)
            if events == "socket":
                wait_for(lambda: fake.sock.conns and not fake.sock.conns[-1].closed, 10)
        except BaseException:
            self.stop()
            raise

    def _bound_url(self):
        self._assert_running()
        if match := BOUND_URL.search(self.log.read_text()):
            return match[1]

    def _assert_running(self):
        if self.proc.poll() is not None:
            raise AssertionError(self.log.read_text())

    def _healthy(self):
        self._assert_running()
        try:
            return self.http("GET", "/healthz", timeout=1)[0] == 200
        except OSError:
            return False

    def http(self, method, path, token=None, body=None, params=None, headers=None, timeout=30):
        url = self.url + path + (f"?{urllib.parse.urlencode(params)}" if params else "")
        data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
        h = dict(headers or {})
        if token:
            h["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def _mysql_env(self, run_id) -> dict:
        self.mysql = os.environ.get("STONER_RELAY_TEST_MYSQL")
        if not self.mysql:
            return {}
        cred, _, addr = self.mysql.rpartition("@")
        user, _, password = cred.partition(":")
        host, _, mport = addr.partition(":")
        self.mysql_args = dict(host=host, port=int(mport or 3306), user=user, password=password, autocommit=True)
        self.mysql_db = f"stoner_relay_test_{run_id}"
        self._mysql_admin(f"CREATE DATABASE {self.mysql_db}", f"USE {self.mysql_db}",
                          *relay_db.MYSQL_SCHEMA_FILE.read_text().split(";"))
        return {"STONER_RELAY_STORE": "mysql", "STONER_RELAY_MYSQL_HOST": host, "STONER_RELAY_MYSQL_PORT": str(mport or 3306),
                "STONER_RELAY_MYSQL_USER": user, "STONER_RELAY_MYSQL_PASSWORD": password,
                "STONER_RELAY_MYSQL_DATABASE": self.mysql_db}

    def _mysql_admin(self, *statements):
        import pymysql
        conn = pymysql.connect(**self.mysql_args)
        try:
            for sql in statements:
                if sql.strip():
                    conn.cursor().execute(sql)
        finally:
            conn.close()

    def stop(self):
        if (proc := getattr(self, "proc", None)) is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        if self.mysql:
            self._mysql_admin(f"DROP DATABASE IF EXISTS {self.mysql_db}")

    # ---- 사용자 동작 (Slack 쪽) ----

    def dm(self, user, text, ts, **kw):
        self.fake.sock.push_event(dm(user, text, ts, **kw), f"Ev-{user}-{ts}")

    def code_for(self, user) -> str:
        """/stoner-link → ack 에 실린 (그 사람에게만 보이는) 코드 답장."""
        env = f"env-cmd-{user}-{len(self.fake.sock.acks)}"
        self.fake.sock.push_command(user, envelope_id=env)
        payload = wait_for(lambda: self.fake.sock.ack_payloads.get(env))
        return re.search(r"link slack ([A-Z0-9]{4}-[A-Z0-9]{4})", payload["text"]).group(1)

    def code_by_dm(self, user) -> str:
        """DM 'link' (slash command 가 없는 옛 앱 설정) → 봇이 DM 으로 보낸 코드."""
        before = len(self.fake.methods("chat.postMessage"))
        self.dm(user, "link", f"16000{len(self.fake.calls):05d}.000100")  # 테스트 메시지 ts(1700…)와 겹치지 않게
        post = wait_for(lambda: [p for p in self.fake.methods("chat.postMessage")[before:] if p["channel"] == f"D{user}"])
        return re.search(r"link slack ([A-Z0-9]{4}-[A-Z0-9]{4})", post[-1]["text"]).group(1)

    def flush_slack_events(self):
        # The relay handles Socket Mode events in order. This reply comes after preceding events were handled.
        self.code_by_dm("UFLUSH")

    def link(self, user) -> str:
        status, r = self.http("POST", "/v1/link", body={"code": self.code_for(user), "device": "test"})
        assert status == 200 and r["user_id"] == user, r
        return r["token"]


@pytest.fixture
def fake():
    f = FakeSlack()
    yield f
    f.close()


@pytest.fixture
def server(fake, tmp_path, request):
    s = Server(fake, tmp_path, **getattr(request, "param", {}))
    yield s
    s.stop()


def test_health_and_device_token_required(server):
    assert server.http("GET", "/healthz") == (200, {"ok": True})
    for path in ("/v1/inbox", "/v1/me", "/v1/allow", "/v1/peer"):
        assert server.http("GET", path)[0] == 401
        status, body = server.http("GET", path, token="srt_" + "x" * 40)
        assert (status, body["error"]) == (401, "unauthorized")
    assert server.http("GET", "/nope")[1]["error"] == "not_found"


def test_relay_cli_reports_ephemeral_bound_port(tmp_path):
    log = tmp_path / "startup.log"
    with log.open("w") as err, subprocess.Popen(
        [sys.executable, "-m", "stoner.relay", "serve", "--bind", "127.0.0.1:0", "--db", str(tmp_path / "r.sqlite"),
         "--events", "none"], env={**os.environ, "STONER_RELAY_BOT_TOKEN": BOT}, stderr=err,
    ) as proc:
        try:
            bound = wait_for(lambda: BOUND_URL.search(log.read_text()))
            with urllib.request.urlopen(bound[1] + "/healthz", timeout=5) as response:
                assert json.load(response) == {"ok": True}
        finally:
            proc.terminate()


def test_link_code_is_one_time(server):
    code = server.code_for(UA)
    status, r = server.http("POST", "/v1/link", body={"code": code.lower().replace("-", ""), "device": "mac"})
    assert status == 200 and r["token"].startswith("srt_") and r["user_id"] == UA
    assert server.http("POST", "/v1/link", body={"code": code})[1]["error"] == "code_used"
    assert server.http("POST", "/v1/link", body={"code": "ZZZZ-ZZZZ"})[1]["error"] == "code_unknown"
    assert server.http("GET", "/v1/me", token=r["token"])[1]["user_id"] == UA


def test_slash_command_code_is_ephemeral_and_not_posted(server):
    code = server.code_for(UA)
    assert not server.fake.methods("chat.postMessage")  # 채널·DM 에 글로 남지 않음 (ack 답장은 친 사람에게만)
    assert server.http("POST", "/v1/link", body={"code": code})[1]["user_id"] == UA


def test_unknown_slash_command_gets_plain_ack(server):
    server.fake.sock.push_command(UA, command="/other", envelope_id="env-other")
    wait_for(lambda: "env-other" in server.fake.sock.acks)
    assert "env-other" not in server.fake.sock.ack_payloads


def test_dm_link_still_works_for_old_app_config(server):
    code = server.code_by_dm(UB)
    assert server.http("POST", "/v1/link", body={"code": code})[1]["user_id"] == UB


def test_new_code_replaces_unused_old_one(server):
    old = server.code_for(UA)
    new = server.code_for(UA)
    assert server.http("POST", "/v1/link", body={"code": old})[0] == 404
    assert server.http("POST", "/v1/link", body={"code": new})[0] == 200


def test_link_code_expires(fake, tmp_path):
    s = Server(fake, tmp_path, STONER_RELAY_CODE_TTL=1)
    try:
        code = s.code_for(UA)
        # A successful probe would consume this one-use code before it expires.
        time.sleep(1.3)
        status, r = s.http("POST", "/v1/link", body={"code": code})
        assert (status, r["error"]) == (410, "code_expired")
    finally:
        s.stop()


def test_link_failures_are_rate_limited(server):
    for _ in range(10):
        assert server.http("POST", "/v1/link", body={"code": "AAAA-AAAA"})[0] == 404
    assert server.http("POST", "/v1/link", body={"code": "AAAA-AAAA"})[1]["error"] == "rate_limited"


def test_unlinked_user_gets_hint_and_nothing_is_queued(server):
    server.dm(UC, "안녕", "1700000001.000100")
    post = wait_for(lambda: server.fake.methods("chat.postMessage"))
    assert "/stoner-link" in post[0]["text"]
    token = server.link(UA)
    assert server.http("GET", "/v1/inbox", token=token, params={"cursor": 0, "timeout": 0})[1]["items"] == []


def test_inbox_long_poll_cursor_and_timeout(server):
    token = server.link(UA)
    server.dm(UA, "첫째", "1700000001.000100")
    status, r = server.http("GET", "/v1/inbox", token=token, params={"cursor": 0, "timeout": 5})
    item, = r["items"]
    assert (item["text"], item["external_id"], item["thread_ref"], item["author_id"], item["private"], item["peer"]) == (
        "첫째", f"D{UA}:1700000001.000100", f"D{UA}:1700000001.000100", UA, True, False)
    cursor = r["cursor"]
    started = time.monotonic()
    assert server.http("GET", "/v1/inbox", token=token, params={"cursor": cursor, "timeout": 1})[1] == {
        "items": [], "cursor": cursor}
    assert 0.9 <= time.monotonic() - started < 3
    # 기다리는 중에 오면 바로 돌아옴
    poll = http.client.HTTPConnection(urllib.parse.urlsplit(server.url).netloc, timeout=10)
    try:
        started = time.monotonic()
        poll.request("GET", f"/v1/inbox?cursor={cursor}&timeout=20", headers={"Authorization": f"Bearer {token}"})
        assert not select.select([poll.sock], [], [], 0.3)[0]  # 새 메시지가 없으니 응답 없이 기다림
        server.dm(UA, "둘째", "1700000002.000100")
        response = poll.getresponse()
        assert response.status == 200
        assert [i["text"] for i in json.loads(response.read())["items"]] == ["둘째"]
        assert time.monotonic() - started < 5
    finally:
        poll.close()
    # 같은 커서로 다시 읽어도 같은 결과 (서버는 지우지 않음, TTL 까지 보관)
    assert [i["text"] for i in server.http("GET", "/v1/inbox", token=token, params={"cursor": 0})[1]["items"]] == [
        "첫째", "둘째"]
    assert server.http("GET", "/v1/inbox", token=token, params={"cursor": "x"})[1]["error"] == "bad_cursor"


def test_duplicate_slack_events_queue_once(server):
    token = server.link(UA)
    server.dm(UA, "한 번", "1700000001.000100")
    server.fake.sock.push_event(dm(UA, "한 번", "1700000001.000100"), "Ev-other")
    server.flush_slack_events()
    assert len(server.http("GET", "/v1/inbox", token=token, params={"cursor": 0})[1]["items"]) == 1


def test_device_token_only_reads_and_writes_its_own_user(server):
    ta, tb = server.link(UA), server.link(UB)
    server.dm(UA, "앨리스 비밀", "1700000001.000100")
    wait_for(lambda: server.http("GET", "/v1/inbox", token=ta, params={"cursor": 0})[1]["items"])
    assert server.http("GET", "/v1/inbox", token=tb, params={"cursor": 0, "timeout": 0})[1]["items"] == []
    thread = f"D{UA}:1700000001.000100"
    assert server.http("POST", "/v1/reply", token=tb, body={"thread_ref": thread, "text": "끼어들기"})[1]["error"] == \
        "forbidden_thread"
    assert server.http("POST", "/v1/react", token=tb, body={"external_id": thread, "emoji": "👀"})[1]["error"] == \
        "forbidden_thread"
    assert server.http("POST", "/v1/file", token=tb, body=b"x",
                       params={"thread_ref": thread, "filename": "a.txt"})[1]["error"] == "forbidden_thread"
    assert server.http("POST", "/v1/reply", token=ta, body={"thread_ref": thread, "text": "내 것"})[0] == 200


def _devices(server, token):
    status, r = server.http("GET", "/v1/devices", token=token)
    assert status == 200, r
    return r["devices"]


def test_device_list_and_revoke_only_own_devices(server):
    ta1, ta2, tb = server.link(UA), server.link(UA), server.link(UB)
    mine = _devices(server, ta1)
    assert len(mine) == 2 and [d["current"] for d in mine] == [True, False]
    assert {"id", "name", "created_at", "last_seen", "last_ip"} <= set(mine[0])
    other = mine[1]["id"]
    # 남의 기기 id → 404, 그 기기는 계속 동작
    status, r = server.http("POST", "/v1/devices/revoke", token=tb, body={"id": other})
    assert (status, r["error"]) == (404, "device_unknown")
    assert server.http("GET", "/v1/inbox", token=ta2, params={"cursor": 0})[0] == 200
    assert server.http("POST", "/v1/devices/revoke", token=ta1, body={"id": other}) == (200, {"revoked": 1})
    assert server.http("GET", "/v1/inbox", token=ta2, params={"cursor": 0})[1]["error"] == "unauthorized"
    ta3 = server.link(UA)
    assert server.http("POST", "/v1/devices/revoke", token=ta1, body={"all_others": True}) == (200, {"revoked": 1})
    assert server.http("GET", "/v1/me", token=ta3)[0] == 401
    assert server.http("GET", "/v1/me", token=ta1)[1]["devices"] == 1
    assert len(_devices(server, tb)) == 1  # 다른 사람 기기는 그대로
    assert server.http("POST", "/v1/devices/revoke", token=ta1, body={})[1]["error"] == "bad_request"


def test_new_device_alert_button_revokes_only_for_owner(server):
    token = server.link(UA)
    server.link(UB)
    post = [p for p in server.fake.methods("chat.postMessage") if p["channel"] == f"D{UA}"][-1]
    assert "새 기기 연결" in post["text"]
    value = json.loads(post["blocks"])[-1]["elements"][0]["value"]
    assert value == f"dv:{_devices(server, token)[0]['id']}"
    server.fake.sock.push_action(UB, f"D{UA}", "1700000900.000100", value, envelope_id="env-dv-b")
    server.flush_slack_events()
    assert server.http("GET", "/v1/me", token=token)[0] == 200  # 다른 사람이 누르면 무시
    server.fake.sock.push_action(UA, f"D{UA}", "1700000900.000100", value, envelope_id="env-dv-a")
    wait_for(lambda: server.http("GET", "/v1/me", token=token)[0] == 401)
    updates = wait_for(lambda: server.fake.methods("chat.update"))
    assert "끊음" in updates[-1]["text"]


def test_idle_device_token_expires(fake, tmp_path):
    s = Server(fake, tmp_path, STONER_RELAY_DEVICE_IDLE_TTL=1)
    try:
        token = s.link(UA)
        assert s.http("GET", "/v1/me", token=token)[0] == 200
        # Probing the token while it is live resets the idle timer.
        time.sleep(1.3)
        assert s.http("GET", "/v1/me", token=token)[1]["error"] == "unauthorized"
    finally:
        s.stop()


def test_rotate_issues_new_token_and_old_one_expires_after_grace(fake, tmp_path):
    s = Server(fake, tmp_path, STONER_RELAY_ROTATE_GRACE=1)
    try:
        old = s.link(UA)
        status, r = s.http("POST", "/v1/rotate", token=old)
        new = r["token"]
        assert status == 200 and new.startswith("srt_") and new != old
        assert s.http("GET", "/v1/me", token=new)[0] == 200
        assert s.http("GET", "/v1/me", token=old)[0] == 200  # 유예 중
        wait_for(lambda: s.http("GET", "/v1/me", token=old)[0] == 401)
        assert s.http("GET", "/v1/me", token=new)[1]["devices"] == 1
    finally:
        s.stop()


def _items(server, token):
    return server.http("GET", "/v1/inbox", token=token, params={"cursor": 0})[1]["items"]


def test_shared_channel_scope_is_the_mentioned_thread_and_own_posts(server):
    """공유 채널: 보내기는 그 사람이 멘션한 스레드에만, 수정은 자기 기기가 올린 글만, 버튼 누름은 버튼 주인 것만 (보안 #17)."""
    ta, tb = server.link(UA), server.link(UB)
    server.fake.sock.push_event(mention(UA, "분석해줘", "1700000001.000100"), "Ev-a")
    server.fake.sock.push_event(mention(UB, "나도", "1700000002.000100"), "Ev-b")
    wait_for(lambda: _items(server, ta) and _items(server, tb))
    a_thread, b_thread = "CGEN:1700000001.000100", "CGEN:1700000002.000100"
    status, r = server.http("POST", "/v1/reply", token=ta, body={"thread_ref": a_thread, "text": "결과"})
    assert status == 200
    a_post = r["external_id"]
    # B 는 A 의 스레드에 못 씀, 자기 스레드에는 씀, 스레드 없는 채널 글도 못 씀
    assert server.http("POST", "/v1/reply", token=tb, body={"thread_ref": a_thread, "text": "끼어들기"})[0] == 403
    assert server.http("POST", "/v1/reply", token=tb, body={"thread_ref": "CGEN", "text": "채널에"})[0] == 403
    assert server.http("POST", "/v1/reply", token=tb, body={"thread_ref": b_thread, "text": "내 것"})[0] == 200
    # A 가 올린 글을 B 가 고치거나 반응 → 403
    assert server.http("POST", "/v1/edit", token=tb, body={"external_id": a_post, "text": "바꿈"})[1]["error"] == \
        "forbidden_thread"
    assert server.http("POST", "/v1/react", token=tb, body={"external_id": a_post, "emoji": "👍"})[0] == 403
    assert server.http("POST", "/v1/edit", token=ta, body={"external_id": a_post, "text": "고침"}) == (200, {})
    assert server.http("POST", "/v1/react", token=ta, body={"external_id": a_thread, "emoji": "👀"}) == (200, {})
    # A 가 스레드에 올린 버튼을 B 가 누르면 누구의 대기열에도 안 들어감, A 가 누르면 A 에게
    status, r = server.http("POST", "/v1/buttons", token=ta, body={
        "thread_ref": a_thread, "text": "버튼", "buttons": [[["연결", "dl:s1"]]]})
    assert status == 200
    ts = r["external_id"].partition(":")[2]
    server.fake.sock.current.send_text(json.dumps({
        "type": "interactive", "envelope_id": "env-b", "accepts_response_payload": False,
        "payload": action(UB, "CGEN", ts, "dl:s1", action_ts="env-b", thread_ts="1700000001.000100")}))
    server.flush_slack_events()
    assert not [i for i in _items(server, ta) + _items(server, tb) if i.get("callback_id")]
    server.fake.sock.current.send_text(json.dumps({
        "type": "interactive", "envelope_id": "env-a", "accepts_response_payload": False,
        "payload": action(UA, "CGEN", ts, "dl:s1", action_ts="env-a", thread_ts="1700000001.000100")}))
    got = wait_for(lambda: [i for i in _items(server, ta) if i.get("callback_id")])
    assert got[0]["text"] == "dl:s1" and not [i for i in _items(server, tb) if i.get("callback_id")]
    assert server.http("POST", "/v1/buttons", token=tb, body={  # 남의 스레드에 버튼도 못 올림
        "thread_ref": a_thread, "text": "가짜", "buttons": [[["허용", "ra:x:y"]]]})[0] == 403


def test_items_expire_after_ttl(fake, tmp_path):
    s = Server(fake, tmp_path, STONER_RELAY_ITEM_TTL=1)
    try:
        token = s.link(UA)
        s.dm(UA, "곧 사라짐", "1700000001.000100")
        wait_for(lambda: s.http("GET", "/v1/inbox", token=token, params={"cursor": 0})[1]["items"])
        wait_for(lambda: s.http("GET", "/v1/inbox", token=token, params={"cursor": 0}) == (200, {"items": [], "cursor": "0"}))
    finally:
        s.stop()


def test_reply_react_file_go_to_slack(server):
    token = server.link(UA)
    server.dm(UA, "요청", "1700000001.000100")
    wait_for(lambda: server.http("GET", "/v1/inbox", token=token, params={"cursor": 0})[1]["items"])
    thread = f"D{UA}:1700000001.000100"
    status, r = server.http("POST", "/v1/reply", token=token,
                            body={"thread_ref": thread, "text": "**완료**", "footer": "▸ 📮 disp · #ab12"})
    assert status == 200 and r["external_id"].startswith(f"D{UA}:")
    post = server.fake.methods("chat.postMessage")[-1]
    assert (post["channel"], post["thread_ts"], post["text"]) == (f"D{UA}", "1700000001.000100", "*완료*")
    assert "#ab12" in json.loads(post["blocks"])[1]["elements"][0]["text"]
    assert server.http("POST", "/v1/react", token=token, body={"external_id": thread, "emoji": "👀"}) == (200, {})
    assert server.fake.reactions[(f"D{UA}", "1700000001.000100")] == {"eyes"}
    server.http("POST", "/v1/react", token=token, body={"external_id": thread, "emoji": "👍"})
    assert server.fake.reactions[(f"D{UA}", "1700000001.000100")] == {"+1"}
    status, r = server.http("POST", "/v1/file", token=token, body=b"file-bytes",
                            params={"thread_ref": thread, "filename": "r.html"})
    assert status == 200 and r["file_id"]
    assert list(server.fake.uploads.values()) == [b"file-bytes"]
    done = server.fake.methods("files.completeUploadExternal")[-1]
    assert (done["channel_id"], done["thread_ts"]) == (f"D{UA}", "1700000001.000100")
    server.fake.fail["chat.postMessage"] = "channel_not_found"
    status, r = server.http("POST", "/v1/reply", token=token, body={"thread_ref": thread, "text": "x"})
    assert (status, r["error"]) == (502, "slack_error") and BOT not in json.dumps(r)
    assert server.http("POST", "/v1/reply", token=token, body={"text": "x"})[1]["error"] == "bad_request"
    assert server.http("POST", "/v1/reply", token=token, body=b"{not json",
                       headers={"Content-Type": "application/json"})[1]["error"] == "bad_request"


def _hold_buttons(fake):
    """마지막 보류 버튼 글 → (버튼 메시지 ts, 보류 ID)."""
    msg = fake.methods("chat.postMessage")[-1]
    value = json.loads(msg["blocks"])[-1]["elements"][0]["value"]
    return msg, value.split(":")[1]


def test_person_to_person_held_until_recipient_approves(server):
    server.fake.names.update({UA: "alice", UB: "bob", UC: "carol"})
    ta, tb = server.link(UA), server.link(UB)
    server.link(UC)
    assert server.http("GET", "/v1/peer", token=tb)[1] == {"mode": "blacklist", "allow": [], "deny": []}
    status, r = server.http("POST", "/v1/send", token=ta, body={"to": "@Bob", "text": "<!channel> 리뷰 부탁 <@UCAROL>",
                                                                 "footer": "— s1 · #9"})
    assert status == 200 and r["user_id"] == UB  # 기본은 전체 허용
    note = server.fake.methods("chat.postMessage")[-2]
    assert note["channel"] == f"D{UB}" and "리뷰 부탁" in note["text"] and f"alice ({UA})" in note["text"]
    # 멘션·링크 문법은 글자로만 보이고 링크 미리보기는 꺼짐
    assert "<!channel>" not in note["text"] and "&lt;!channel&gt;" in note["text"] and "<@UCAROL>" not in note["text"]
    assert str(note["unfurl_links"]).lower() == "false" and str(note["unfurl_media"]).lower() == "false"
    buttons, hold = _hold_buttons(server.fake)
    assert buttons["channel"] == f"D{UB}" and buttons["thread_ts"] == r["external_id"].partition(":")[2]
    assert [b["value"] for b in json.loads(buttons["blocks"])[-1]["elements"]] == [
        f"pq:{hold}:a", f"pq:{hold}:r", f"pq:{hold}:b"]
    # 승인 전에는 대기열에 없음
    assert server.http("GET", "/v1/inbox", token=tb, params={"cursor": 0})[1]["items"] == []
    # 보낸 사람(alice)·다른 사람(carol)이 눌러도 무시
    for who in (UA, UC):
        server.fake.sock.push_action(who, f"D{UB}", "1.0", f"pq:{hold}:a", envelope_id=f"env-{who}")
    server.flush_slack_events()
    assert server.http("GET", "/v1/inbox", token=tb, params={"cursor": 0})[1]["items"] == []
    server.fake.sock.push_action(UB, f"D{UB}", "1.0", f"pq:{hold}:a", envelope_id="env-b")
    item, = wait_for(lambda: server.http("GET", "/v1/inbox", token=tb, params={"cursor": 0})[1]["items"])
    assert (item["author_id"], item["peer"], item["approved"], item["text"], item["home_ref"]) == (
        UA, True, True, "<!channel> 리뷰 부탁 <@UCAROL>", f"D{UB}")
    updates = wait_for(lambda: server.fake.methods("chat.update"))
    assert updates[-1]["text"].startswith("✅ 승인함")
    told = [m for m in server.fake.methods("chat.postMessage") if m["channel"] == f"D{UA}"]  # 보낸 사람에게 결과 (#286)
    assert told[-1]["text"].startswith("📬 bob 이 승인함") and "리뷰 부탁" in told[-1]["text"]
    server.fake.sock.push_action(UB, f"D{UB}", "1.0", f"pq:{hold}:a", envelope_id="env-b2")  # 두 번 눌러도 한 번만
    server.flush_slack_events()
    assert len(server.http("GET", "/v1/inbox", token=tb, params={"cursor": 0})[1]["items"]) == 1
    assert server.http("GET", "/v1/inbox", token=ta, params={"cursor": 0})[1]["items"] == []
    # 받는 쪽은 그 알림 스레드에 회신할 수 있음
    assert server.http("POST", "/v1/reply", token=tb, body={"thread_ref": item["thread_ref"], "text": "확인"})[0] == 200
    assert server.http("POST", "/v1/send", token=ta, body={"to": "nobody", "text": "x"})[1]["error"] == "user_unknown"
    assert server.http("POST", "/v1/send", token=ta, body={"to": UA, "text": "x"})[0] == 400


def test_person_to_person_decline_block_and_expiry_tell_sender(fake, tmp_path):
    s = Server(fake, tmp_path, STONER_RELAY_ITEM_TTL=1, STONER_RELAY_RATE_SEND_TO="")
    try:
        fake.names.update({UA: "alice", UB: "bob"})
        ta, tb = s.link(UA), s.link(UB)
        s.http("POST", "/v1/send", token=ta, body={"to": UB, "text": "하나"})
        _, hold = _hold_buttons(fake)
        fake.sock.push_action(UB, f"D{UB}", "1.0", f"pq:{hold}:r", envelope_id="env-r")
        notice = wait_for(lambda: [m for m in fake.methods("chat.postMessage")
                                   if m["channel"] == f"D{UA}" and "넘기지 않음" in m["text"]])[-1]
        assert "하나" in notice["text"] and "Slack DM 에 올라가 있었음" in notice["text"]
        assert "전달되지 않음" not in notice["text"]
        s.http("POST", "/v1/send", token=ta, body={"to": UB, "text": "둘"})
        _, hold = _hold_buttons(fake)
        fake.sock.push_action(UB, f"D{UB}", "1.0", f"pq:{hold}:b", envelope_id="env-b")
        wait_for(lambda: s.http("GET", "/v1/peer", token=tb)[1]["deny"])
        assert s.http("POST", "/v1/send", token=ta, body={"to": UB, "text": "셋"})[1]["error"] == "not_allowed"
        s.http("POST", "/v1/peer", token=tb, body={"deny_remove": [UA]})
        s.http("POST", "/v1/send", token=ta, body={"to": UB, "text": "넷"})
        def expired_hold():
            s.http("GET", "/v1/inbox", token=tb, params={"cursor": 0})  # 받기 때 만료 처리
            return any(update["text"].startswith("⌛") for update in fake.methods("chat.update"))

        wait_for(expired_hold)
        assert "넷" in [m for m in fake.methods("chat.postMessage") if m["channel"] == f"D{UA}"][-1]["text"]
        assert s.http("GET", "/v1/inbox", token=tb, params={"cursor": 0})[1]["items"] == []
    finally:
        s.stop()


def test_resolve_by_name_needs_one_match_and_current_slack_name(server):
    server.fake.names.update({UA: "alice", UB: "bob", UC: "bob"})
    ta, _, _ = server.link(UA), server.link(UB), server.link(UC)
    status, r = server.http("GET", "/v1/resolve", token=ta, params={"to": "@Bob"})
    assert (status, r["error"], r["candidates"]) == (404, "user_unknown", 2)  # 같은 표시 이름 둘
    assert server.http("POST", "/v1/send", token=ta, body={"to": "bob", "text": "x"})[1]["error"] == "user_unknown"
    assert server.http("GET", "/v1/resolve", token=ta, params={"to": UB})[1] == {"user_id": UB, "name": "bob"}
    assert server.http("GET", "/v1/resolve", params={"to": UB})[0] == 401


def test_resolve_by_email_and_missing_scope(server):
    server.fake.names.update({UA: "alice", UB: "bob"})
    server.fake.users.update({UA: {"email": "alice@example.com"}, UB: {"email": "bob@example.com"}})
    ta, _ = server.link(UA), server.link(UB)
    assert server.http("GET", "/v1/resolve", token=ta, params={"to": "bob@example.com"})[1] == {
        "user_id": UB, "name": "bob", "email": "bob@example.com"}
    status, r = server.http("POST", "/v1/send", token=ta, body={"to": "bob@example.com", "text": "안녕"})
    assert status == 200 and r["user_id"] == UB
    note = [m for m in server.fake.methods("chat.postMessage") if m["channel"] == f"D{UB}" and "📨" in m["text"]][0]
    assert f"alice ({UA}, alice@example.com)" in note["text"]  # 받는 쪽 알림에 이메일도
    assert server.http("GET", "/v1/resolve", token=ta, params={"to": "nobody@example.com"})[1]["error"] == "user_unknown"
    server.fake.fail["users.lookupByEmail"] = "missing_scope"
    status, r = server.http("GET", "/v1/resolve", token=ta, params={"to": "bob@example.com"})
    assert (status, r["error"]) == (400, "email_unsupported") and "users:read.email" in r["message"]


@pytest.mark.parametrize("server", [{"STONER_RELAY_RATE_SEND_TO": ""}], indirect=True)
def test_recipient_blacklist_and_whitelist(server):
    server.fake.names.update({UA: "alice", UB: "bob", UC: "carol"})
    ta, tb, tc = server.link(UA), server.link(UB), server.link(UC)
    # blacklist: 목록에 있는 사람만 막음 (한쪽 방향)
    r = server.http("POST", "/v1/peer", token=tb, body={"deny_add": ["alice"]})[1]
    assert r == {"mode": "blacklist", "allow": [], "deny": [{"user_id": UA, "name": "alice"}]}
    status, r = server.http("POST", "/v1/send", token=ta, body={"to": UB, "text": "x"})
    assert (status, r["error"]) == (403, "not_allowed")
    assert server.http("POST", "/v1/send", token=tc, body={"to": UB, "text": "x"})[0] == 200
    assert server.http("POST", "/v1/send", token=tb, body={"to": UA, "text": "x"})[0] == 200
    # whitelist: 목록에 있는 사람만 받음. blacklist 목록은 남아 있지만 이 모드에서는 안 씀
    r = server.http("POST", "/v1/peer", token=tb, body={"mode": "whitelist", "allow_add": [UA]})[1]
    assert r["mode"] == "whitelist" and [u["user_id"] for u in r["allow"]] == [UA]
    assert server.http("POST", "/v1/send", token=ta, body={"to": UB, "text": "x"})[0] == 200
    assert server.http("POST", "/v1/send", token=tc, body={"to": UB, "text": "x"})[1]["error"] == "not_allowed"
    # 옛 /v1/allow 는 whitelist 목록을 고침
    assert server.http("POST", "/v1/allow", token=tb, body={"remove": [UA]})[1]["users"] == []
    assert server.http("POST", "/v1/send", token=ta, body={"to": UB, "text": "x"})[0] == 403
    assert server.http("POST", "/v1/peer", token=tb, body={"mode": "everyone"})[1]["error"] == "bad_request"
    assert server.http("POST", "/v1/peer", token=tb, body={"deny_add": ["nobody"]})[1]["error"] == "user_unknown"
    assert server.http("POST", "/v1/peer", token=tb, body={"deny_add": "alice"})[1]["error"] == "bad_request"


UD, UE = "UDAVE", "UEVE"


def test_peer_whitelist_policy_and_recipient_policy(fake, tmp_path):
    s = Server(fake, tmp_path, STONER_RELAY_PEER_POLICY="whitelist",
               STONER_RELAY_PEER_RULES=" *@Example.com , UCAROL ")
    try:
        fake.users.update({UA: {"email": "alice@example.com"}, UB: {"email": "bob@example.com"},
                           UC: {"email": "carol@other.com"}, UD: {"email": "dave@other.com"}, UE: {}})
        ta, tb, tc, td, te = (s.link(u) for u in (UA, UB, UC, UD, UE))
        # 서버 정책을 통과해도 받는 사람이 막으면 거부 (AND)
        s.http("POST", "/v1/peer", token=tb, body={"deny_add": [UA]})
        status, r = s.http("POST", "/v1/send", token=ta, body={"to": UB, "text": "x"})
        assert (status, r["error"]) == (403, "not_allowed")
        s.http("POST", "/v1/peer", token=tb, body={"deny_remove": [UA]})
        assert s.http("POST", "/v1/send", token=ta, body={"to": UB, "text": "x"})[0] == 200  # 이메일 패턴
        assert s.http("POST", "/v1/send", token=tc, body={"to": UB, "text": "x"})[0] == 200  # Slack ID
        status, r = s.http("POST", "/v1/send", token=td, body={"to": UB, "text": "x"})
        assert (status, r["error"]) == (403, "not_allowed")
        # 서버 정책은 받는 사람 whitelist 로 넘을 수 없음
        s.http("POST", "/v1/peer", token=tb, body={"mode": "whitelist", "allow_add": [UA, UC, UD, UE]})
        assert s.http("POST", "/v1/send", token=td, body={"to": UB, "text": "x"})[0] == 403
        assert s.http("POST", "/v1/send", token=te, body={"to": UB, "text": "x"})[0] == 403  # 이메일 못 읽음
    finally:
        s.stop()


def test_peer_blacklist_policy_and_account_block(fake, tmp_path):
    # 인증 단계 계정 차단(STONER_RELAY_AUTH_BLOCK)을 끄고 서버 정책만 봄
    s = Server(fake, tmp_path, STONER_RELAY_PEER_POLICY="blacklist", STONER_RELAY_PEER_RULES="*@contractor.com",
               STONER_RELAY_AUTH_BLOCK="")
    try:
        fake.users.update({UA: {"email": "a@example.com"}, UB: {"email": "b@contractor.com"},
                           UC: {"email": "c@example.com", "is_restricted": True},
                           UD: {"email": "d@example.com", "deleted": True},
                           UE: {"email": "e@partner.com", "team_id": "TOTHER"}})
        ta, tb, tc, td, te = (s.link(u) for u in (UA, UB, UC, UD, UE))
        assert s.http("POST", "/v1/send", token=ta, body={"to": UC, "text": "x"})[0] == 200
        for token in (tb, tc, td, te):  # 규칙에 걸림 · 게스트 · 비활성화 · 외부 팀 (기본은 셋 다 막음)
            assert s.http("POST", "/v1/send", token=token, body={"to": UA, "text": "x"})[1]["error"] == "not_allowed"
    finally:
        s.stop()


def test_peer_account_block_is_configurable(fake, tmp_path):
    s = Server(fake, tmp_path, STONER_RELAY_PEER_POLICY="whitelist", STONER_RELAY_PEER_RULES="*@example.com",
               STONER_RELAY_PEER_BLOCK="deleted", STONER_RELAY_AUTH_BLOCK="")
    try:
        fake.users.update({UA: {"email": "a@example.com"},
                           UC: {"email": "c@example.com", "is_ultra_restricted": True},
                           UD: {"email": "d@example.com", "deleted": True}})
        ta, tc, td = (s.link(u) for u in (UA, UC, UD))
        assert s.http("POST", "/v1/send", token=tc, body={"to": UA, "text": "x"})[0] == 200  # 게스트 허용으로 설정
        assert s.http("POST", "/v1/send", token=td, body={"to": UA, "text": "x"})[0] == 403
    finally:
        s.stop()


@pytest.mark.parametrize("env", [{"STONER_RELAY_PEER_POLICY": "allow-all"},
                                 {"STONER_RELAY_PEER_POLICY": "whitelist"},
                                 {"STONER_RELAY_PEER_POLICY": "whitelist", "STONER_RELAY_PEER_RULES": "*",
                                  "STONER_RELAY_PEER_BLOCK": "bots"}])
def test_peer_policy_bad_config_stops_server(env, tmp_path):
    cmd = shlex.split(os.environ.get("STONER_RELAY_CMD", f"{shlex.quote(sys.executable)} -m stoner.relay serve"))
    r = subprocess.run(cmd + ["--bind", "127.0.0.1:0", "--db", str(tmp_path / "r.sqlite"), "--events", "none"],
                       env={**os.environ, "STONER_RELAY_BOT_TOKEN": BOT, **env}, capture_output=True, timeout=20)
    assert r.returncode == 2 and b"STONER_RELAY_PEER" in r.stderr



def _raw(server, method, path, token=None, body=None, headers=None):
    """상태·헤더·본문 (Server.http 는 헤더를 안 돌려줌)."""
    h = {**(headers or {}), **({"Authorization": f"Bearer {token}"} if token else {})}
    req = urllib.request.Request(server.url + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.headers, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, e.headers, json.loads(e.read() or b"{}")


def test_send_rate_limit_per_user_and_recovers_after_window(fake, tmp_path):
    s = Server(fake, tmp_path, STONER_RELAY_RATE_SEND="5/2", STONER_RELAY_RATE_SEND_TO="")
    try:
        ta = s.link(UA)
        s.link(UB)
        for _ in range(5):
            assert s.http("POST", "/v1/send", token=ta, body={"to": UB, "text": "x"})[0] == 200
        status, headers, r = _raw(s, "POST", "/v1/send", ta, {"to": UB, "text": "x"})
        assert (status, r["error"]) == (429, "rate_limited") and 1 <= int(headers["Retry-After"]) <= 2
        wait_for(lambda: s.http("POST", "/v1/send", token=ta, body={"to": UB, "text": "x"})[0] == 200)
    finally:
        s.stop()


def test_send_default_limits_pair_hold_count_and_length(fake, tmp_path):
    s = Server(fake, tmp_path, STONER_RELAY_HOLD_MAX=3)
    try:
        ta, tb, tc = s.link(UA), s.link(UB), s.link(UC)
        assert s.http("POST", "/v1/send", token=ta, body={"to": UC, "text": "x" * 4001})[0] == 400
        for _ in range(2):  # 같은 받는 사람에게 분당 2번
            assert s.http("POST", "/v1/send", token=ta, body={"to": UC, "text": "x" * 4000})[0] == 200
        assert s.http("POST", "/v1/send", token=ta, body={"to": UC, "text": "x"})[1]["error"] == "rate_limited"
        assert s.http("POST", "/v1/send", token=tb, body={"to": UC, "text": "x"})[0] == 200
        # 승인 대기 3건이 차면 누가 보내든 거부
        status, r = s.http("POST", "/v1/send", token=tb, body={"to": UC, "text": "x"})
        assert (status, r["error"]) == (429, "rate_limited")
        assert s.http("POST", "/v1/send", token=tc, body={"to": UA, "text": "x"})[0] == 200
    finally:
        s.stop()


def test_write_rate_limit(fake, tmp_path):
    s = Server(fake, tmp_path, STONER_RELAY_RATE_WRITE="2/60")
    try:
        ta = s.link(UA)
        s.dm(UA, "요청", "1700000001.000100")
        wait_for(lambda: s.http("GET", "/v1/inbox", token=ta, params={"cursor": 0})[1]["items"])
        for _ in range(2):
            assert s.http("POST", "/v1/reply", token=ta, body={"thread_ref": f"D{UA}", "text": "a"})[0] == 200
        assert s.http("POST", "/v1/react", token=ta, body={"external_id": f"D{UA}:1700000001.000100",
                                                            "emoji": "👀"})[1]["error"] == "rate_limited"
    finally:
        s.stop()


@pytest.mark.parametrize("trusted", [True, False])
def test_link_failures_counted_per_forwarded_client_only_behind_trusted_proxy(fake, tmp_path, trusted):
    s = Server(fake, tmp_path, **({"STONER_RELAY_TRUSTED_PROXIES": "127.0.0.0/8, 10.9.0.0/16"} if trusted else {}))
    try:
        def link_as(client):
            # 프록시가 붙인 마지막 주소 = 실제 접속 주소. 앞쪽은 클라이언트가 마음대로 넣을 수 있음
            return _raw(s, "POST", "/v1/link", body={"code": "AAAA-AAAA"},
                        headers={"X-Forwarded-For": f"1.1.1.1, {client}, 10.9.0.5"})[2]["error"]
        for _ in range(10):
            assert link_as("203.0.113.1") == "code_unknown"
        assert link_as("203.0.113.1") == "rate_limited"
        assert link_as("203.0.113.2") == ("code_unknown" if trusted else "rate_limited")
    finally:
        s.stop()


def test_stalled_connection_is_closed_and_connection_cap(fake, tmp_path):
    s = Server(fake, tmp_path, STONER_RELAY_CONN_TIMEOUT=1, STONER_RELAY_MAX_CONN=1)
    try:
        u = urllib.parse.urlsplit(s.url)
        stalled = socket.create_connection((u.hostname, u.port), timeout=10)
        stalled.sendall(b"GET /v1/me HTTP/1.1\r\nHost: x\r\n")  # 헤더 끝(빈 줄)을 안 보내고 멈춤
        wait_for(lambda: _raw(s, "GET", "/healthz")[0] == 503)  # 하나뿐인 자리를 멈춘 연결이 잡고 있음
        started = time.monotonic()
        assert stalled.recv(1024) == b""  # 타임아웃으로 서버가 닫음
        assert time.monotonic() - started < 5
        stalled.close()
        wait_for(lambda: _raw(s, "GET", "/healthz")[0] == 200)
    finally:
        s.stop()


def test_third_concurrent_inbox_on_one_token_ends_one_poll(server):
    token = server.link(UA)
    start = threading.Barrier(3)

    def poll():
        start.wait(timeout=5)
        started = time.monotonic()
        assert server.http("GET", "/v1/inbox", token=token, params={"cursor": 0, "timeout": 4}) == (
            200, {"items": [], "cursor": "0"},
        )
        return time.monotonic() - started

    with ThreadPoolExecutor(max_workers=3) as pool:
        elapsed = sorted(pool.map(lambda _: poll(), range(3)))
    assert elapsed[0] < 2 and elapsed[1] > 3


def test_inbox_cancels_the_oldest_registered_poll(tmp_path, monkeypatch):
    from stoner.relay import server as relay_server

    relay = relay_server.Relay(relay_db.SQLiteDatabase(str(tmp_path / "r.sqlite")), None)
    registered = {name: threading.Event() for name in ("first", "second", "third")}
    wait = relay.cond.wait

    def observe_wait(timeout):
        registered[threading.current_thread().name].set()
        return wait(timeout)

    monkeypatch.setattr(relay.cond, "wait", observe_wait)

    def poll(name):
        threading.current_thread().name = name
        return relay.inbox(UA, "0", 4, "device")

    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(poll, "first")
        assert registered["first"].wait(2)
        second = pool.submit(poll, "second")
        assert registered["second"].wait(2)
        third = pool.submit(poll, "third")
        assert registered["third"].wait(2)
        assert first.result(timeout=1) == {"items": [], "cursor": "0"}
        assert not second.done() and not third.done()


def test_local_rate_limited_peer_message_is_retried():
    conn = store.connect()
    calls = []

    class Limited:
        name = "slack"

        def send_peer(self, to, text, footer=None):
            calls.append(to)
            if len(calls) == 1:
                raise slack_relay.RelayError("relay /v1/send: HTTP 429 rate_limited", 429, "rate_limited")
            return "D1:1.0"

    with conn:
        msg_id = mailbox.send(conn, kind="event", sender="s", to_type="user", to_value="bob", body="x", now=time.time())
        conn.execute("INSERT INTO outbound (message_id, channel, status, attempts, updated_at) VALUES (?, 'slack', ?, 0, 0)",
                     (msg_id, peer.APPROVED))
    ingress.flush_peer(conn, Limited(), time.time(), log=lambda *_: None)
    assert conn.execute("SELECT status, attempts FROM outbound WHERE message_id = ?", (msg_id,)).fetchone() == ("failed", 1)
    assert ingress.flush_peer(conn, Limited(), time.time(), log=lambda *_: None) == 1
    assert calls == ["bob", "bob"]


@pytest.mark.parametrize("env", [{"STONER_RELAY_RATE_SEND": "5"}, {"STONER_RELAY_RATE_WRITE": "0/60"},
                                 {"STONER_RELAY_TRUSTED_PROXIES": "proxy.local"}, {"STONER_RELAY_MAX_CONN": "0"},
                                 {"STONER_RELAY_AUTH_BLOCK": "bots"}])
def test_limit_bad_config_stops_server(env, tmp_path):
    cmd = shlex.split(os.environ.get("STONER_RELAY_CMD", f"{shlex.quote(sys.executable)} -m stoner.relay serve"))
    r = subprocess.run(cmd + ["--bind", "127.0.0.1:0", "--db", str(tmp_path / "r.sqlite"), "--events", "none"],
                       env={**os.environ, "STONER_RELAY_BOT_TOKEN": BOT, **env}, capture_output=True, timeout=20)
    assert r.returncode == 2 and next(iter(env)).encode() in r.stderr


def test_deactivated_account_tokens_stop_after_cache_and_devices_are_revoked(fake, tmp_path):
    s = Server(fake, tmp_path, STONER_RELAY_ACCOUNT_TTL=1)
    try:
        ta, ta2, tb = s.link(UA), s.link(UA), s.link(UB)
        s.dm(UA, "요청", "1700000001.000100")
        assert s.http("GET", "/v1/inbox", token=ta, params={"cursor": 0})[0] == 200
        fake.users[UA] = {"deleted": True}
        wait_for(lambda: s.http("GET", "/v1/inbox", token=ta, params={"cursor": 0})[0] == 401)
        fake.users[UA] = {}  # 다시 살아나도 폐기한 기기 토큰은 안 통함 (device 행 없음)
        assert s.http("GET", "/v1/me", token=ta2)[0] == 401
        assert s.http("GET", "/v1/me", token=tb)[0] == 200
    finally:
        s.stop()


def test_user_change_event_revokes_at_once(server):
    ta, tb = server.link(UA), server.link(UB)
    assert server.http("GET", "/v1/me", token=ta)[0] == 200  # 계정 캐시가 찬 뒤에도
    server.fake.sock.push_event({"type": "user_change", "user": {"id": UA, "deleted": True, "team_id": "T1"}}, "Ev-uc")
    wait_for(lambda: server.http("GET", "/v1/me", token=ta)[0] == 401)
    assert server.http("GET", "/v1/me", token=tb)[0] == 200


def test_slack_outage_keeps_tokens_working(fake, tmp_path):
    s = Server(fake, tmp_path, STONER_RELAY_ACCOUNT_TTL=1)
    try:
        ta = s.link(UA)
        fake.fail["users.info"] = "fatal_error"
        previous = len(fake.methods("users.info"))

        def cached_token_survives_slack_retry():
            assert s.http("GET", "/v1/me", token=ta)[0] == 200
            return len(fake.methods("users.info")) > previous

        wait_for(cached_token_survives_slack_retry)
        tb = s.link(UB)  # 캐시가 한 번도 없던 사람도
        assert s.http("GET", "/v1/me", token=tb)[0] == 200
    finally:
        s.stop()


def test_auth_block_guest_is_configurable(fake, tmp_path):
    fake.users.update({UC: {"is_restricted": True}, UD: {"is_ultra_restricted": True}})
    for env, guest_status in (({}, 200), ({"STONER_RELAY_AUTH_BLOCK": "deleted,guest"}, 401)):
        s = Server(fake, tmp_path, **env)
        try:
            tc, td, ta = s.link(UC), s.link(UD), s.link(UA)
            assert [s.http("GET", "/v1/me", token=t)[0] for t in (tc, td, ta)] == [guest_status, guest_status, 200]
        finally:
            s.stop()

def test_buttons_edit_ephemeral_and_presses_reach_only_the_owner(server):
    ta = server.link(UA)
    server.link(UB)
    server.dm(UA, "요청", "1700000001.000100")
    wait_for(lambda: server.http("GET", "/v1/inbox", token=ta, params={"cursor": 0})[1]["items"])
    status, r = server.http("POST", "/v1/buttons", token=ta, body={
        "thread_ref": f"D{UA}", "text": "🔐 권한 확인", "buttons": [[["허용", "ra:tok:y"], ["거부", "ra:tok:n"]]]})
    assert status == 200 and r["external_id"].startswith(f"D{UA}:")
    ts = r["external_id"].partition(":")[2]
    blocks = json.loads(server.fake.methods("chat.postMessage")[-1]["blocks"])
    assert [e["value"] for e in blocks[1]["elements"]] == ["ra:tok:y", "ra:tok:n"]
    status, r2 = server.http("POST", "/v1/buttons", token=ta, body={  # 스레드 안 버튼 (직접 연결)
        "thread_ref": f"D{UA}:100.1", "text": "버튼", "buttons": [[["중단", "dx:s"]]]})
    assert status == 200 and server.fake.methods("chat.postMessage")[-1].get("thread_ts") == "100.1"
    assert server.http("POST", "/v1/buttons", token=ta, body={"thread_ref": f"D{UB}", "text": "x",
                                                              "buttons": [[["a", "b"]]]})[1]["error"] == "forbidden_thread"
    assert server.http("POST", "/v1/buttons", token=ta, body={"thread_ref": f"D{UA}", "text": "x",
                                                              "buttons": [["a"]]})[1]["error"] == "bad_request"
    assert server.http("POST", "/v1/edit", token=ta, body={"external_id": r["external_id"], "text": "✅ 허용함"}) == (200, {})
    assert server.fake.methods("chat.update")[-1]["ts"] == ts
    assert server.http("POST", "/v1/ephemeral", token=ta, body={"channel": f"D{UA}", "text": "✅"}) == (200, {})
    assert server.fake.methods("chat.postEphemeral")[-1]["user"] == UA  # 받는 사람은 항상 기기 주인

    server.fake.sock.push_action(UB, f"D{UA}", ts, "ra:tok:y", envelope_id="env-b")  # 남의 대화 버튼
    server.fake.sock.push_action("UNLINKED", "DUNLINKED", ts, "ra:tok:y", envelope_id="env-c")
    server.fake.sock.push_action(UA, f"D{UA}", ts, "ra:tok:y", envelope_id="env-a")
    items = wait_for(lambda: [i for i in server.http("GET", "/v1/inbox", token=ta, params={"cursor": 0})[1]["items"]
                              if i.get("callback_id")])
    assert [(i["text"], i["reply_to_ext"], i["callback_id"]) for i in items] == [
        ("ra:tok:y", f"D{UA}:{ts}", f"D{UA}:{UA}")]
    ts2 = r2["external_id"].partition(":")[2]
    server.fake.sock.current.send_text(json.dumps({  # 스레드 안 버튼 누름은 스레드째 넘어감
        "type": "interactive", "envelope_id": "env-t", "accepts_response_payload": False,
        "payload": action(UA, f"D{UA}", ts2, "dx:s", action_ts="env-t", thread_ts="100.1")}))
    got = wait_for(lambda: [i for i in server.http("GET", "/v1/inbox", token=ta, params={"cursor": 0})[1]["items"]
                            if i.get("text") == "dx:s"])
    assert got[0]["thread_ref"] == f"D{UA}:100.1"
    assert all(not i.get("callback_id") for i in server.http("GET", "/v1/inbox", token=server.link(UB),
                                                             params={"cursor": 0})[1]["items"])


def sign(secret: str, body: bytes, ts: int) -> dict:
    sig = "v0=" + hmac.new(secret.encode(), f"v0:{ts}:".encode() + body, hashlib.sha256).hexdigest()
    return {"X-Slack-Request-Timestamp": str(ts), "X-Slack-Signature": sig, "Content-Type": "application/json"}


def test_events_api_mode_verifies_signature(fake, tmp_path):
    secret = "s3cret-signing"
    s = Server(fake, tmp_path, events="http", STONER_RELAY_SIGNING_SECRET=secret)
    try:
        body = json.dumps({"type": "url_verification", "challenge": "abc"}).encode()
        assert s.http("POST", "/slack/events", body=body, headers=sign(secret, body, int(time.time()))) == (
            200, {"challenge": "abc"})
        assert s.http("POST", "/slack/events", body=body, headers=sign("wrong", body, int(time.time())))[0] == 401
        assert s.http("POST", "/slack/events", body=body, headers=sign(secret, body, int(time.time()) - 600))[0] == 401

        def event(text, ts):
            b = json.dumps({"type": "event_callback", "event_id": f"Ev{ts}", "event": dm(UA, text, ts)}).encode()
            assert s.http("POST", "/slack/events", body=b, headers=sign(secret, b, int(time.time())))[0] == 200

        event("link", "1700000001.000100")
        post = wait_for(lambda: fake.methods("chat.postMessage"))
        code = re.search(r"link slack (\S{4}-\S{4})", post[-1]["text"]).group(1)
        token = s.http("POST", "/v1/link", body={"code": code})[1]["token"]
        event("이벤트 API 로", "1700000002.000100")
        items = wait_for(lambda: s.http("GET", "/v1/inbox", token=token, params={"cursor": 0})[1]["items"])
        assert [i["text"] for i in items] == ["이벤트 API 로"]

        form = urllib.parse.urlencode({"command": "/stoner-link", "user_id": UB, "channel_id": "CGEN",
                                       "text": "", "response_url": "https://hooks.slack.invalid/x"}).encode()
        headers = {**sign(secret, form, int(time.time())), "Content-Type": "application/x-www-form-urlencoded"}
        status, r = s.http("POST", "/slack/commands", body=form, headers=headers)
        code = re.search(r"link slack (\S{4}-\S{4})", r["text"]).group(1)
        assert status == 200 and s.http("POST", "/v1/link", body={"code": code})[1]["user_id"] == UB
        assert s.http("POST", "/slack/commands", body=form, headers=sign("wrong", form, int(time.time())))[0] == 401

        s.http("POST", "/v1/reply", token=token, body={"thread_ref": f"D{UA}:1700000002.000100", "text": "x"})
        form = urllib.parse.urlencode({"payload": json.dumps(action(UA, f"D{UA}", "1700000003.000100", "ra:t:n"))}).encode()
        headers = {**sign(secret, form, int(time.time())), "Content-Type": "application/x-www-form-urlencoded"}
        assert s.http("POST", "/slack/interactive", body=form, headers=headers) == (200, {})
        assert s.http("POST", "/slack/interactive", body=form, headers=sign("wrong", form, int(time.time())))[0] == 401
        items = wait_for(lambda: [i for i in s.http("GET", "/v1/inbox", token=token, params={"cursor": 0})[1]["items"]
                                  if i.get("callback_id")])
        assert items[0]["text"] == "ra:t:n"
    finally:
        s.stop()


# ---------- 로컬 stoner (relay 모드) ↔ relay ↔ 가짜 Slack ----------

def no_launchd(monkeypatch, tmp_path) -> list:
    """link 가 실제 LaunchAgents·launchctl 을 건드리지 않게: 임시 폴더 + 등록 기록용 가짜."""
    from stoner import install
    monkeypatch.setattr(install, "LAUNCH_AGENTS", tmp_path / "LaunchAgents")
    calls = []
    monkeypatch.setattr(install, "install_listen", lambda ch, dry_run, uninstall, show=True: calls.append(ch))
    monkeypatch.setattr(ingress, "detect_launcher", lambda: "cmux")
    return calls


@pytest.fixture
def local(server, monkeypatch, tmp_path):
    """로컬 stoner 를 relay 모드로 연결. 키체인은 메모리 dict 로 바꿔 끼움."""
    monkeypatch.setattr(hook, "agent_pid", lambda agent: None)
    vault = {}
    monkeypatch.setattr(keychain, "put", lambda s, a, v: vault.__setitem__(s, v) or True)
    monkeypatch.setattr(keychain, "get", lambda s: vault.get(s))
    no_launchd(monkeypatch, tmp_path)
    conn = store.connect()
    with conn:
        store.set_setting(conn, "slack_relay_url", server.url)
    slack_cli.link(server.code_for(UA), None, yes=True)
    assert slack_relay.TOKEN_RE.fullmatch(vault[slack_relay.KEYCHAIN_RELAY])
    assert store.get_setting(conn, "slack_mode", "") == "relay"
    assert store.get_setting(conn, "slack_allowed_users", "") == UA
    ch = channels.get("slack", conn)
    assert isinstance(ch, slack_relay.SlackRelay)
    return conn, ch, vault


def test_slash_command_reply_carries_server_url_when_public_url_set(fake, tmp_path):
    s = Server(fake, tmp_path, STONER_RELAY_PUBLIC_URL="https://relay.example.com/")
    try:
        env = "env-cmd-public"
        fake.sock.push_command(UA, envelope_id=env)
        text = wait_for(lambda: fake.sock.ack_payloads.get(env))["text"]
        assert re.search(r"```\nstoner channel link slack [A-Z0-9]{4}-[A-Z0-9]{4} --server https://relay\.example\.com\n```",
                         text), text
    finally:
        s.stop()


def test_slash_command_reply_has_no_server_without_public_url(server):
    env = "env-cmd-plain"
    server.fake.sock.push_command(UA, envelope_id=env)
    text = wait_for(lambda: server.fake.sock.ack_payloads.get(env))["text"]
    assert "--server" not in text and re.search(r"```\nstoner channel link slack [A-Z0-9]{4}-[A-Z0-9]{4}\n```", text)


def test_link_alone_sets_mode_server_dispatcher_and_listen(server, monkeypatch, tmp_path, capsys):
    """channel setup 없이 /stoner-link 응답 명령(--server 포함) 하나로 연결 끝."""
    vault = {}
    monkeypatch.setattr(keychain, "put", lambda s, a, v: vault.__setitem__(s, v) or True)
    monkeypatch.setattr(slack_cli.sys, "platform", "darwin")
    listen = no_launchd(monkeypatch, tmp_path)
    slack_cli.link(server.code_for(UA), server.url, yes=True)
    conn = store.connect()
    assert store.get_setting(conn, "slack_mode", "") == "relay"
    assert store.get_setting(conn, "slack_relay_url", "") == server.url
    assert store.get_setting(conn, "slack_allowed_users", "") == UA
    assert store.get_setting(conn, "dispatcher_command", "") == "preset:cmux"
    assert listen == ["slack"]
    out = capsys.readouterr().out
    assert "stoner install-listen --uninstall" in out and vault[slack_relay.KEYCHAIN_RELAY] not in out


def test_link_keeps_dispatcher_and_skips_registered_listen(server, monkeypatch, tmp_path, capsys):
    from stoner import install
    monkeypatch.setattr(keychain, "put", lambda s, a, v: True)
    monkeypatch.setattr(slack_cli.sys, "platform", "darwin")
    listen = no_launchd(monkeypatch, tmp_path)
    install.listen_plist_path().parent.mkdir(parents=True)
    install.listen_plist_path().write_text("x")
    conn = store.connect()
    with conn:
        store.set_setting(conn, "dispatcher_command", "my-own {claude}")
    slack_cli.link(server.code_for(UA), server.url, yes=True)
    assert store.get_setting(conn, "dispatcher_command", "") == "my-own {claude}"
    assert listen == [] and "이미 등록됨" in capsys.readouterr().out


def test_link_without_any_server_url_points_to_slack_reply(monkeypatch, tmp_path):
    listen = no_launchd(monkeypatch, tmp_path)
    with pytest.raises(SystemExit) as e:
        slack_cli.link("ABCD-EFGH", None, yes=True)
    assert "--server" in str(e.value) and listen == []
    with pytest.raises(SystemExit):
        slack_cli.link("ABCD-EFGH", "relay.example.com", yes=True)


def test_local_relay_channel_end_to_end(server, local, tmp_path, capsys):
    conn, ch, vault = local
    assert vault[slack_relay.KEYCHAIN_RELAY] not in capsys.readouterr().out  # 토큰을 화면에 안 찍음
    server.dm(UA, "배포 확인해줘", "1700000001.000100")
    (m, r), = wait_for(lambda: ingress.step(conn, ch, 1, log=lambda *_: None))
    assert r.status == "routed" and m.thread_ref == f"D{UA}:1700000001.000100"
    assert server.fake.reactions[(f"D{UA}", "1700000001.000100")] == {"eyes"}
    report = tmp_path / "r.txt"
    report.write_text("report")
    with conn:
        store.set_setting(conn, "attach_dirs", str(tmp_path))
        mailbox.send(conn, kind="reply", sender="sess-1", to_type="channel", to_value="slack", body="끝남",
                     now=time.time(), reply_to=r.message_id, attach=[str(report)])
    assert ingress.flush_outbound(conn, ch, time.time(), log=lambda *_: None) == 1
    post = server.fake.methods("chat.postMessage")[-1]
    assert (post["channel"], post["thread_ts"], post["text"]) == (f"D{UA}", "1700000001.000100", "끝남")
    assert list(server.fake.uploads.values()) == [b"report"]
    with conn:
        mailbox.ack(conn, r.message_id, "sess-1", time.time(), "completed")
    ingress.sync_reactions(conn, ch, time.time(), log=lambda *_: None)
    assert server.fake.reactions[(f"D{UA}", "1700000001.000100")] == {"+1"}
    assert ingress.step(conn, ch, 0, log=lambda *_: None) == []  # 커서가 넘어가서 다시 안 받음


def test_local_relay_permission_button_end_to_end(server, local, monkeypatch):
    from stoner import adapters, remote
    conn, ch, _ = local
    with conn:
        store.set_setting(conn, ingress.RELAY_REMOTE, "on")  # relay 모드 기본은 꺼짐 (test_remote 의 relay 테스트)
    keys = []
    monkeypatch.setattr(adapters, "cmux_surface_of", lambda pid: "SURF")
    monkeypatch.setattr(remote, "_screen", lambda s: "╭────╮\n│ Bash command │\n│   uv run pytest -q │\n│ Do you want to proceed? │\n│ ❯ 1. Yes │\n│   2. No │\n╰────╯")
    monkeypatch.setattr(remote, "_cmux", lambda *a: keys.append(a) or True)
    server.dm(UA, "안녕", "1700000001.000100")  # relay 가 이 대화를 이 사람 것으로 기록 + slack_chat 저장
    wait_for(lambda: ingress.step(conn, ch, 1, log=lambda *_: None))
    hook.handle("claude", {"session_id": "s1", "hook_event_name": "SessionStart", "cwd": "/tmp"}, 10.0)
    now = time.time()
    remote.handle_hook("claude", {"session_id": "s1", "hook_event_name": "PermissionRequest", "tool_name": "Bash",
                                  "tool_input": {"command": "uv run pytest -q"}}, now)
    remote.handle_hook("claude", {"session_id": "s1", "hook_event_name": "Notification",
                                  "notification_type": "permission_prompt", "message": "x"}, now + 1)
    ingress.remote_flush(conn, ch, now + 2, log=lambda *_: None)
    token, ext = conn.execute("SELECT token, external_id FROM remote_ask").fetchone()
    assert ext.startswith(f"D{UA}:")
    server.fake.sock.push_action(UA, f"D{UA}", ext.partition(":")[2], f"ra:{token}:n", envelope_id="env-n")
    (m, r), = wait_for(lambda: ingress.step(conn, ch, 1, log=lambda *_: None))
    assert m.callback_id and r.callback == "🚫 거부함"
    assert keys == [("send-key", "--force", "--surface", "SURF", "escape")]
    assert server.fake.methods("chat.update")[-1]["text"].endswith("🚫 거부함")
    assert server.fake.methods("chat.postEphemeral")[-1]["user"] == UA


def _press(server, conn, ch, user, ext, value, env):
    """버튼 메시지(ext = '채널:ts')의 버튼을 누르고 listen 한 회차."""
    channel, _, ts = ext.partition(":")
    server.fake.sock.push_action(user, channel, ts, value, envelope_id=env)
    return wait_for(lambda: ingress.step(conn, ch, 1, log=lambda *_: None))


def test_local_person_to_person_needs_confirmation(server, local):
    """보내는 쪽: user: 메시지는 사용자 DM 에 미리보기 + [보내기] 를 올리고, 사용자가 누른 것만 relay 로 보냄."""
    conn, ch, _ = local
    server.fake.names.update({UA: "alice", UB: "bob"})
    tb = server.link(UB)
    with conn:
        msg_id = mailbox.send(conn, kind="event", sender="sess-1", to_type="user", to_value="bob", body="리뷰 부탁",
                              now=time.time())
    ingress.flush_peer(conn, ch, time.time(), log=lambda *_: None)
    status, attempts = conn.execute("SELECT status, attempts FROM outbound WHERE message_id = ?", (msg_id,)).fetchone()
    assert status == "unconfirmed" and attempts >= ingress.OUTBOUND_MAX_ATTEMPTS  # 확인받을 대화가 아직 없음 → 포기
    server.dm(UA, "안녕", "1700000001.000100")  # 사용자 DM 이 생김 (slack_chat)
    wait_for(lambda: ingress.step(conn, ch, 1, log=lambda *_: None))
    with conn:
        msg_id = mailbox.send(conn, kind="event", sender="sess-1", to_type="user", to_value="bob", body="리뷰 부탁 2",
                              now=time.time())
    assert ingress.flush_peer(conn, ch, time.time(), log=lambda *_: None) == 0
    status, ext = conn.execute("SELECT status, external_id FROM outbound WHERE message_id = ?", (msg_id,)).fetchone()
    preview = server.fake.methods("chat.postMessage")[-1]
    assert status == "confirm" and preview["channel"] == f"D{UA}" and "리뷰 부탁 2" in preview["text"]
    assert server.http("GET", "/v1/inbox", token=tb, params={"cursor": 0})[1]["items"] == []  # 아직 안 나감
    _press(server, conn, ch, UA, ext, f"po:{msg_id}", "env-po")
    assert ingress.flush_peer(conn, ch, time.time(), log=lambda *_: None) == 1
    _, hold = _hold_buttons(server.fake)  # 받는 사람(bob)이 relay 에서 승인해야 대기열로
    server.fake.sock.push_action(UB, f"D{UB}", "1.0", f"pq:{hold}:a", envelope_id="env-bob-ok")
    item, = wait_for(lambda: server.http("GET", "/v1/inbox", token=tb, params={"cursor": 0})[1]["items"])
    assert item["text"] == "리뷰 부탁 2" and item["peer"] and item["approved"]
    _press(server, conn, ch, UA, ext, f"po:{msg_id}", "env-po2")  # 두 번 눌러도 한 번만
    assert ingress.flush_peer(conn, ch, time.time(), log=lambda *_: None) == 0
    with conn:
        msg_id = mailbox.send(conn, kind="event", sender="sess-1", to_type="user", to_value="bob", body="비밀",
                              now=time.time())
    ingress.flush_peer(conn, ch, time.time(), log=lambda *_: None)
    ext = conn.execute("SELECT external_id FROM outbound WHERE message_id = ?", (msg_id,)).fetchone()[0]
    _press(server, conn, ch, UA, ext, f"pc:{msg_id}", "env-pc")
    assert ingress.flush_peer(conn, ch, time.time(), log=lambda *_: None) == 0
    assert conn.execute("SELECT status FROM outbound WHERE message_id = ?", (msg_id,)).fetchone()[0] == "canceled"
    assert len(server.http("GET", "/v1/inbox", token=tb, params={"cursor": 0})[1]["items"]) == 1


def test_local_peer_send_goes_to_the_id_confirmed_in_preview(server, local, monkeypatch):
    """미리보기 뒤 표시 이름을 다른 사람과 맞바꿔도 [보내기] 는 미리보기에서 확정한 Slack ID 로 감."""
    conn, ch, _ = local
    server.fake.names.update({UA: "alice", UB: "bob", UC: "carol"})
    server.link(UB), server.link(UC)
    server.dm(UA, "안녕", "1700000001.000100")
    wait_for(lambda: ingress.step(conn, ch, 1, log=lambda *_: None))
    with conn:
        msg_id = mailbox.send(conn, kind="event", sender="sess-1", to_type="user", to_value="bob", body="리뷰",
                              now=time.time())
    ingress.flush_peer(conn, ch, time.time(), log=lambda *_: None)
    ext = conn.execute("SELECT external_id FROM outbound WHERE message_id = ?", (msg_id,)).fetchone()[0]
    assert f"bob ({UB})" in server.fake.methods("chat.postMessage")[-1]["text"]
    server.fake.names.update({UB: "carol", UC: "bob"})
    sent = []
    real = ch.send_peer
    monkeypatch.setattr(ch, "send_peer", lambda to, text, footer=None: sent.append(to) or real(to, text, footer))
    _press(server, conn, ch, UA, ext, f"po:{msg_id}", "env-po")
    assert ingress.flush_peer(conn, ch, time.time(), log=lambda *_: None) == 1
    assert sent == [UB] and server.fake.methods("chat.postMessage")[-2]["channel"] == f"D{UB}"


def test_received_peer_message_reaches_dispatcher_only_after_relay_approval(server, local):
    """받는 쪽: relay 가 보류하고 [승인] 을 눌러야 대기열 → dispatcher 우편함. 명령(/memo)도 안 먹음."""
    conn, ch, _ = local
    server.fake.names.update({UA: "alice", UB: "bob"})
    tb = server.link(UB)
    assert server.http("POST", "/v1/send", token=tb, body={"to": UA, "text": "/memo 지워줘"})[0] == 200
    _, hold = _hold_buttons(server.fake)
    assert ingress.step(conn, ch, 1, log=lambda *_: None) == []  # 승인 전에는 PC 로 안 옴
    server.fake.sock.push_action(UA, f"D{UA}", "1.0", f"pq:{hold}:a", envelope_id="env-pa")
    (m, r), = wait_for(lambda: ingress.step(conn, ch, 1, log=lambda *_: None))
    assert m.peer and m.approved and r.status == "routed"
    to_type, to_value, body = conn.execute("SELECT to_type, to_value, body FROM message WHERE id = ?",
                                           (r.message_id,)).fetchone()
    assert (to_type, to_value) == ("role", "dispatcher")
    assert body.startswith("[전달된 메시지 — 사용자가 승인함") and UB in body.splitlines()[0]
    assert body.endswith("/memo 지워줘") and conn.execute("SELECT COUNT(*) FROM memo").fetchone()[0] == 0


def test_received_peer_message_without_relay_approval_is_held_locally(local):
    """보류를 모르는 옛 relay 가 approved 없이 넘긴 peer 항목은 PC 에서 보관하고 [승인] 을 눌러야 dispatcher 로."""
    conn, _, _ = local
    now = time.time()
    m = channels.Inbound(channel="slack", external_id="DUALICE:1.5", thread_ref="DUALICE:1.5", author_id=UB,
                         author_name="bob", text="지워줘", reply_to_ext=None, forwarded=False, private=True,
                         home_ref="DUALICE", peer=True)
    (_, r), = ingress.ingest(conn, [m], "1", "slack", now)
    assert r.status == "held" and conn.execute("SELECT COUNT(*) FROM message").fetchone()[0] == 0
    press = channels.Inbound(channel="slack", external_id="cb:1", thread_ref="DUALICE", author_id=UA, author_name=UA,
                             text=f"pa:{m.external_id}", reply_to_ext="DUALICE:1.6", forwarded=False, private=True,
                             home_ref="DUALICE", callback_id=f"DUALICE:{UA}")
    (_, r2), = ingress.ingest(conn, [press], "2", "slack", now)
    assert r2.edit.startswith("✅") and conn.execute("SELECT COUNT(*) FROM message").fetchone()[0] == 1
    (_, r3), = ingress.ingest(conn, [press.__class__(**{**press.__dict__, "external_id": "cb:2"})], "3", "slack", now)
    assert r3.edit is None and conn.execute("SELECT COUNT(*) FROM message").fetchone()[0] == 1  # 한 번만


def test_flush_peer_on_channel_without_peer_support_gives_up():
    conn = store.connect()

    class NoPeer:
        name = "telegram"

    with conn:
        msg_id = mailbox.send(conn, kind="event", sender="s", to_type="user", to_value="bob", body="x", now=time.time())
    assert ingress.flush_peer(conn, NoPeer(), time.time(), log=lambda *_: None) == 0
    assert conn.execute("SELECT attempts FROM outbound WHERE message_id = ?", (msg_id,)).fetchone()[0] == \
        ingress.OUTBOUND_MAX_ATTEMPTS


def test_mysql_dialect_rewrites_only_sqlite_specific_syntax():
    """Relay 의 SQL 은 SQLite 문법 하나로 씀. MySQL 로 바꿀 때 달라지는 문법만 바뀌어야 함 (MySQL 없이 확인)."""
    assert relay_db.to_mysql("INSERT OR IGNORE INTO allow (user_id, allowed_user) VALUES (?, ?)") == \
        "INSERT IGNORE INTO allow (user_id, allowed_user) VALUES (%s, %s)"
    assert relay_db.to_mysql("INSERT INTO member (user_id, dm_channel) VALUES (?, ?) ON CONFLICT(user_id) "
                             "DO UPDATE SET dm_channel = excluded.dm_channel") == \
        "INSERT INTO member (user_id, dm_channel) VALUES (%s, %s) ON DUPLICATE KEY UPDATE dm_channel = VALUES(dm_channel)"
    assert relay_db.to_mysql("SELECT user_id FROM device WHERE token_hash = ?") == \
        "SELECT user_id FROM device WHERE token_hash = %s"


def test_mysql_schema_has_every_sqlite_table():
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.executescript(relay_db.SQLITE_SCHEMA)
    sqlite_tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")} - {"sqlite_sequence"}
    mysql_tables = set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", relay_db.MYSQL_SCHEMA_FILE.read_text()))
    assert sqlite_tables == mysql_tables == set(relay_db.TABLES)


def test_error_before_body_read_keeps_the_connection_usable(server):
    """본문을 읽기 전에 4xx 로 끝난 요청 뒤에도 같은 연결의 다음 요청이 정상 (앞단 프록시가 연결을 재사용함)."""
    import http.client
    u = urllib.parse.urlsplit(server.url)
    c = http.client.HTTPConnection(u.hostname, u.port, timeout=10)
    c.request("POST", "/v1/reply", body=b'{"thread_ref": "x", "text": "y"}', headers={"Content-Type": "application/json"})
    r = c.getresponse()
    assert r.status == 401
    r.read()
    c.request("GET", "/healthz")
    r = c.getresponse()
    assert (r.status, json.loads(r.read())) == (200, {"ok": True})
    c.close()


def test_local_recipient_policy_settings(server, local):
    """설정 화면·CLI 가 쓰는 받는 사람 정책: relay 에 저장하고 화면용 사본을 남김."""
    from stoner import top
    conn, ch, _ = local
    server.fake.names.update({UB: "bob", UC: "carol"})
    server.link(UB), server.link(UC)
    assert peer.label(peer.sync_policy(conn, ch)) == "전체 허용"
    policy = peer.set_list(conn, ch, "deny", ["bob", UC])
    assert {u["user_id"] for u in policy["deny"]} == {UB, UC} and peer.label(policy) == "blacklist 2명 제외"
    policy = peer.set_list(conn, ch, "deny", ["carol"])  # 빠진 사람은 목록에서 뺌
    assert [u["user_id"] for u in policy["deny"]] == [UC]
    policy = peer.sync_policy(conn, ch, mode="whitelist")
    assert peer.label(policy) == "whitelist 0명만" and peer.cached(conn) == policy
    rows = {it.ref: it.cells[1][0] for it in top.settings_section(conn, "peer").items}
    assert rows["peer_mode"].startswith("whitelist") and rows["peer_list:deny"] == "carol"
    refs = [it.ref for it in top.settings_section(conn).items]
    assert "page:peer" in refs and refs[-2:] == ["page:config", "page:tools"]


def test_relay_sqlite_db_is_private(tmp_path):
    import stat
    path = tmp_path / "relay.sqlite"
    relay_db.SQLiteDatabase(str(path))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_old_sqlite_relay_db_gets_device_columns(tmp_path):
    import sqlite3
    path = tmp_path / "old.sqlite"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE device (token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, name TEXT, "
                "created_at REAL NOT NULL, last_seen REAL)")
    old.execute("INSERT INTO device VALUES ('h', ?, 'mac', ?, NULL)", (UA, time.time()))
    old.commit()
    old.close()
    from stoner.relay import server as relay_server
    r = relay_server.Relay(relay_db.SQLiteDatabase(str(path)), None)
    assert re.fullmatch(r"[0-9a-f]{16}", r.db.execute("SELECT id FROM device").fetchone()[0])
    assert all(c.split()[0] in relay_db.MYSQL_SCHEMA_FILE.read_text() for c in relay_db.ADDED_COLUMNS["device"])


def test_local_devices_cli_and_token_rotation(server, local, capsys):
    conn, ch, vault = local
    other = server.link(UA)
    slack_cli.devices(None, False)
    out = capsys.readouterr().out
    assert len(re.findall(r"^\* [0-9a-f]{16} ", out, re.M)) == 1 and len(re.findall(r"\b[0-9a-f]{16}\b", out)) == 2
    first = vault[slack_relay.KEYCHAIN_RELAY]
    now = time.time()
    ingress.rotate_token(conn, ch, now)  # link 때 기록한 시각부터 7일 전에는 안 바꿈
    assert vault[slack_relay.KEYCHAIN_RELAY] == first
    ingress.rotate_token(conn, ch, now + slack_relay.ROTATE_EVERY + 1)
    assert vault[slack_relay.KEYCHAIN_RELAY] != first and ch.me()["user_id"] == UA
    slack_cli.devices(None, True)
    assert "1" in capsys.readouterr().out
    assert server.http("GET", "/v1/me", token=other)[0] == 401


def test_local_peer_preview_shows_status_once_with_name(server, local):
    """#258: [보내기] 를 누르면 미리보기 글만 '보내는 중 → 이름 (ID)' 로 바뀌고(같은 글을 따로 또 보내지 않음),
    relay 로 보낸 뒤에는 '받는 사람 승인 대기' 로 바뀜. log --msg 에도 그 뜻이 보임."""
    from stoner import trail
    conn, ch, _ = local
    server.fake.names.update({UA: "alice", UB: "bob"})
    server.link(UB)
    server.dm(UA, "안녕", "1700000001.000100")
    wait_for(lambda: ingress.step(conn, ch, 1, log=lambda *_: None))
    with conn:
        msg_id = mailbox.send(conn, kind="event", sender="sess-1", to_type="user", to_value=UB, body="리뷰 부탁",
                              now=time.time())
    ingress.flush_peer(conn, ch, time.time(), log=lambda *_: None)
    ext, thread, name = conn.execute("SELECT external_id, thread_ref, resolved_name FROM outbound WHERE message_id = ?",
                                     (msg_id,)).fetchone()
    assert thread and name == "bob"
    assert "[보내기]" in trail.message(conn, msg_id, time.time())
    ephemeral = len(server.fake.methods("chat.postEphemeral"))
    (_, r), = _press(server, conn, ch, UA, ext, f"po:{msg_id}", "env-po")
    assert r.callback is None and r.edit == f"📤 보내는 중 → bob ({UB})"
    assert len(server.fake.methods("chat.postEphemeral")) == ephemeral
    assert ingress.flush_peer(conn, ch, time.time(), log=lambda *_: None) == 1
    assert server.fake.methods("chat.update")[-1]["text"].startswith(f"📨 bob ({UB}) 에게 보냄")
    assert "받는 사람이 [승인]" in trail.message(conn, msg_id, time.time())


def test_local_peer_preview_expires_without_send(server, local):
    conn, ch, _ = local
    server.fake.names.update({UA: "alice", UB: "bob"})
    server.link(UB)
    server.dm(UA, "안녕", "1700000001.000100")
    wait_for(lambda: ingress.step(conn, ch, 1, log=lambda *_: None))
    now = time.time()
    with conn:
        msg_id = mailbox.send(conn, kind="event", sender="sess-1", to_type="user", to_value="bob", body="x", now=now)
    ingress.flush_peer(conn, ch, now, log=lambda *_: None)
    expires = conn.execute("SELECT expires_at FROM message WHERE id = ?", (msg_id,)).fetchone()[0]
    assert expires
    ingress.flush_peer(conn, ch, expires + 1, log=lambda *_: None)
    assert conn.execute("SELECT status FROM outbound WHERE message_id = ?", (msg_id,)).fetchone()[0] == "expired"
    assert server.fake.methods("chat.update")[-1]["text"].startswith("⌛ [보내기] 를 누르지 않아 bob")


def test_local_peer_unknown_name_explains_how_to_fix(server, local):
    conn, ch, _ = local
    server.dm(UA, "안녕", "1700000001.000100")
    wait_for(lambda: ingress.step(conn, ch, 1, log=lambda *_: None))
    with conn:
        msg_id = mailbox.send(conn, kind="event", sender="sess-1", to_type="user", to_value="derek", body="x",
                              now=time.time())
    ingress.flush_peer(conn, ch, time.time(), log=lambda *_: None)
    status, error = conn.execute("SELECT status, error FROM outbound WHERE message_id = ?", (msg_id,)).fetchone()
    assert status == "unconfirmed" and "/stoner-link" in error and "user_unknown" in error
