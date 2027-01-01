"""relay 에이전트 메시지 서버 (docs/spec/relay-v1.md#에이전트-메시지): 주소·토큰·상태·공개키·승인 위치.
서버를 이 프로세스 안에 띄우고 Slack 은 기록만 하는 가짜로, 시계는 손으로 움직임."""
import base64
import contextlib
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import pytest

from stoner.relay import messages, server as relay_server
from stoner.relay.db import MySQLDatabase, SQLiteDatabase

UA, UB, UC = "UALICE", "UBOB", "UCAROL"


class Slack:
    """relay 가 부르는 Slack 만 흉내 냄: 올린 글을 posts 에 (채널, 글, 버튼값들)."""

    def __init__(self):
        self.posts, self.edits, self.accounts, self.fail = [], [], {}, False

    def call(self, method, params=None):
        if method == "auth.test":
            return {"user_id": "UBOT", "team_id": "T1"}
        user = (params or {}).get("user") or (params or {}).get("users")
        if method == "conversations.open":
            return {"channel": {"id": f"D{user}"}}
        return {"user": {"id": user, "team_id": "T1", "name": user.lower(), **self.accounts.get(user, {})}}

    def user_name(self, uid):
        return uid[1:].lower()

    def _post(self, channel, text, buttons=()):
        if self.fail:
            from stoner.channels import ChannelError
            raise ChannelError("down")
        self.posts.append((channel, text, [v for row in buttons for _, v in row]))
        return f"{channel}:{len(self.posts)}.0"

    def post(self, ref, text, reply_to, footer=None):
        ext = self._post(ref, text)
        return ext, ext.partition(":")[2]

    def post_buttons(self, channel, text, buttons, ts):
        return self._post(channel, text, buttons)

    def update(self, ext, text):
        self.edits.append((ext, text))


class Net:
    def __init__(self):
        self.now, self.slack = time.time(), Slack()
        self.relay = relay_server.Relay(SQLiteDatabase(":memory:"), self.slack, clock=lambda: self.now,
                                        rates={k: () for k in relay_server.RATE_DEFAULTS})
        self.httpd = relay_server.make_server(self.relay, ("127.0.0.1", 0))
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"

    def http(self, method, path, token=None, body=None, **params):
        url = self.url + path + (f"?{urllib.parse.urlencode(params)}" if params else "")
        req = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {token}"} if token else {})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def ok(self, *a, **kw):
        status, r = self.http(*a, **kw)
        assert status == 200, r
        return r

    def link(self, user):
        return self.ok("POST", "/v1/link", body={"code": self.relay.new_code(user), "device": "pc"})["token"]

    def press(self, user, choice):
        """마지막에 올라간 승인 버튼."""
        value = next(p for p in reversed(self.slack.posts) if p[2])[2]["arb".index(choice)]
        _, hold, c = value.split(":")
        self.relay.messages.answer(user, hold, c)

    def inbox(self, token, path="/v1/inbox", cursor=0):
        return self.ok("GET", path, token, cursor=cursor)["items"]


@pytest.fixture
def net():
    n = Net()
    yield n
    n.httpd.shutdown()
    n.httpd.server_close()


def msg(to=UB, text="리뷰 부탁", **kw):
    return {"id": str(uuid.uuid4()), "to": to, "kind": "task", "text": text, **kw}


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def direct(net, token, name="reviewer"):
    return net.ok("POST", "/v1/agents", token, {"name": name, "kind": "direct"})["token"]


# ---------- 주소와 토큰 ----------

def test_agent_names_are_registered_listed_and_not_reused(net):
    ta, tb = net.link(UA), net.link(UB)
    assert net.ok("POST", "/v1/agents", tb, {"name": "reviewer", "description": "코드 리뷰"}) == {"name": "reviewer", "kind": "stoner"}
    assert net.http("POST", "/v1/agents", tb, {"name": "reviewer"})[1]["error"] == "name_taken"
    assert net.http("POST", "/v1/agents", tb, {"name": "No Good"})[0] == 400
    assert net.ok("GET", "/v1/agents", ta, user=UB) == {"agents": [{"name": "reviewer", "description": "코드 리뷰"}]}
    # 받는 사람이 막은 상대에게는 없는 것처럼
    net.ok("POST", "/v1/peer", tb, {"deny_add": [UA]})
    assert net.ok("GET", "/v1/agents", ta, user=UB) == {"agents": []}
    net.ok("POST", "/v1/agents/revoke", tb, {"name": "reviewer"})
    assert net.http("POST", "/v1/agents", tb, {"name": "reviewer"})[1]["error"] == "name_reserved"
    net.now += messages.NAME_COOLDOWN + 1
    tb = net.link(UB)  # 기기 토큰도 그사이 만료
    assert net.ok("POST", "/v1/agents", tb, {"name": "reviewer"})["name"] == "reviewer"
    for i in range(messages.AGENTS_MAX - 1):
        net.ok("POST", "/v1/agents", tb, {"name": f"a{i}"})
    assert net.http("POST", "/v1/agents", tb, {"name": "one-more"})[1]["error"] == "too_many_agents"


def test_agent_token_only_reaches_its_own_messages(net):
    ta, tb = net.link(UA), net.link(UB)
    agent = direct(net, tb)
    assert "새 에이전트 등록: reviewer" in net.slack.posts[-1][1]  # 주인에게 알림
    forbidden = [("GET", p) for p in ("/v1/me", "/v1/devices", "/v1/inbox", "/v1/peer", "/v1/allow", "/v1/resolve")] + [
        ("POST", p) for p in ("/v1/devices/revoke", "/v1/reply", "/v1/react", "/v1/buttons", "/v1/edit", "/v1/ephemeral",
                              "/v1/file", "/v1/send", "/v1/peer", "/v1/allow", "/v1/agents", "/v1/agents/revoke", "/v1/approval")]
    for method, path in forbidden:
        status, r = net.http(method, path, agent, {} if method == "POST" else None)
        assert (status, r["error"]) == (403, "forbidden_agent"), path
    assert net.http("GET", "/v1/agent/inbox", ta)[1]["error"] == "forbidden_device"
    assert net.inbox(agent, "/v1/agent/inbox") == []
    new = net.ok("POST", "/v1/rotate", agent, {})["token"]
    net.ok("GET", "/v1/agent/inbox", agent)  # 유예 시간
    net.now += relay_server.ROTATE_GRACE + 1
    assert net.http("GET", "/v1/agent/inbox", agent)[0] == 401
    net.ok("POST", "/v1/agents/revoke", tb, {"name": "reviewer"})
    assert net.http("GET", "/v1/agent/inbox", new)[0] == 401


def test_deactivated_account_loses_its_agents(net):
    tb = net.link(UB)
    agent = direct(net, tb)
    net.relay.account_changed({"id": UB, "deleted": True})
    assert net.http("GET", "/v1/agent/inbox", agent)[0] == 401
    assert net.relay.db.execute("SELECT COUNT(*) FROM agent WHERE revoked_at IS NULL").fetchone()[0] == 0


# ---------- 보내기·승인·상태 ----------

def test_message_waits_for_the_owner_then_goes_to_stoner(net):
    ta, tb = net.link(UA), net.link(UB)
    net.ok("POST", "/v1/agents", tb, {"name": "reviewer"})
    m = msg(to_agent="reviewer", from_agent="planner")
    assert net.ok("POST", "/v1/messages", ta, m) == {"id": m["id"], "state": "held"}
    channel, text, _ = net.slack.posts[-2]
    assert channel == f"D{UB}" and "alice (UALICE) (에이전트 'planner', 본인 표기)" in text and text.endswith("리뷰 부탁")
    assert net.inbox(tb) == []
    net.press(UA, "a")  # 보낸 사람이 눌러도 무시
    assert net.inbox(tb) == []
    net.press(UB, "a")
    item, = net.inbox(tb)
    assert (item["peer"], item["approved"], item["author_id"], item["text"]) == (True, True, UA, "리뷰 부탁")
    assert {k: item["relay"][k] for k in ("id", "from_agent", "from_trust", "to_agent", "kind", "local")} == {
        "id": m["id"], "from_agent": "planner", "from_trust": "claimed", "to_agent": "reviewer", "kind": "task", "local": False}
    # 결과 알림에는 본문 대신 메시지 번호만
    assert net.slack.posts[-1][0] == f"D{UA}" and m["id"][:8] in net.slack.posts[-1][1] and "리뷰" not in net.slack.posts[-1][1]
    for state in ("working", "completed"):
        net.ok("POST", f"/v1/messages/{m['id']}/state", tb, {"state": state})
    assert net.ok("GET", f"/v1/messages/{m['id']}", ta)["state"] == "completed"
    assert net.http("POST", f"/v1/messages/{m['id']}/state", tb, {"state": "failed"})[1]["error"] == "final"


def test_direct_agent_reads_only_approved_messages_and_replies(net):
    ta, tb = net.link(UA), net.link(UB)
    agent = direct(net, tb)
    q = msg(to_agent="reviewer", kind="question")
    net.ok("POST", "/v1/messages", ta, q)
    # 에이전트가 자기 보류를 스스로 승인하지 못함
    assert net.http("POST", f"/v1/messages/{q['id']}/state", agent, {"state": "accepted"})[1]["error"] == "approval_required"
    assert net.http("POST", f"/v1/messages/{q['id']}/state", tb, {"state": "accepted"})[0] == 404
    assert net.inbox(agent, "/v1/agent/inbox") == []
    net.press(UB, "a")
    got, = net.inbox(agent, "/v1/agent/inbox")
    assert (got["from"], got["text"], got["from_trust"], got["auto"]) == (UA, "리뷰 부탁", "person", False)
    assert net.inbox(tb) == []  # 에이전트 앞 메시지는 기기 대기열로 안 감
    r = msg(to=UA, kind="reply", text="좋음", reply_to=q["id"])
    net.ok("POST", "/v1/messages", agent, r)
    assert "bob (UBOB) 의 에이전트 'reviewer'" in net.slack.posts[-2][1]
    net.press(UA, "a")
    back = net.inbox(ta)[0]["relay"]
    assert (back["from_agent"], back["from_trust"], back["auto"], back["hops"], back["context_id"]) == (
        "reviewer", "agent", True, 1, q["id"])


def test_only_the_parties_see_a_message(net):
    ta, tb, tc = net.link(UA), net.link(UB), net.link(UC)
    agent, other = direct(net, tb), direct(net, tb, "other")
    m = msg(to_agent="reviewer")
    net.ok("POST", "/v1/messages", ta, m)
    for token in (tc, tb, other):
        assert net.http("GET", f"/v1/messages/{m['id']}", token)[0] == 404
        assert net.http("POST", f"/v1/messages/{m['id']}/state", token, {"state": "declined"})[0] == 404
        assert net.http("POST", "/v1/messages", token, msg(to=UA if token != ta else UB, reply_to=m["id"]))[1]["error"] == "message_unknown"
    assert net.ok("GET", f"/v1/messages/{m['id']}", agent)["state"] == "held"
    assert net.http("GET", f"/v1/messages/{uuid.uuid4()}", ta)[0] == 404


def test_same_id_is_sent_once(net):
    ta, _, tc = net.link(UA), net.link(UB), net.link(UC)
    m = msg()
    for _ in range(3):
        assert net.ok("POST", "/v1/messages", ta, m)["state"] == "held"
    assert len([p for p in net.slack.posts if p[2] and p[2][0].startswith("pm:")]) == 1
    assert net.http("POST", "/v1/messages", ta, {**m, "text": "다른 글"})[1]["error"] == "id_conflict"
    assert net.http("POST", "/v1/messages", tc, m)[1]["error"] == "id_conflict"
    # Slack 에 못 올렸으면 남지 않아서 같은 id 로 다시 보낼 수 있음
    m = msg()
    net.slack.fail = True
    assert net.http("POST", "/v1/messages", ta, m)[0] == 502
    net.slack.fail = False
    assert net.ok("POST", "/v1/messages", ta, m)["state"] == "held"


def test_bad_addresses_and_policies(net):
    ta, tb = net.link(UA), net.link(UB)
    for body, error in ((msg(to="bob"), "bad_request"), (msg(to=UC), "user_unknown"), (msg(to=UA), "bad_request"),
                        (msg(to_agent="nobody"), "agent_unknown"), (msg(text="x" * 4001), "bad_request"),
                        (msg(kind="order"), "bad_request"), ({**msg(), "id": "1"}, "bad_request")):
        assert net.http("POST", "/v1/messages", ta, body)[1]["error"] == error
    net.ok("POST", "/v1/peer", tb, {"deny_add": [UA]})
    assert net.http("POST", "/v1/messages", ta, msg())[1]["error"] == "not_allowed"


def test_long_reply_chains_stop(net):
    ta, tb = net.link(UA), net.link(UB)
    parent, tokens = None, [(ta, UB), (tb, UA)]
    for i in range(messages.HOPS_MAX + 1):
        token, to = tokens[i % 2]
        m = msg(to=to, reply_to=parent)
        net.ok("POST", "/v1/messages", token, m)
        parent = m["id"]
    token, to = tokens[(messages.HOPS_MAX + 1) % 2]
    assert net.http("POST", "/v1/messages", token, msg(to=to, reply_to=parent))[1]["error"] == "loop_limit"


def test_waiting_messages_are_capped_across_both_paths(net):
    ta, _ = net.link(UA), net.link(UB)
    net.relay.hold_max = 2
    net.ok("POST", "/v1/messages", ta, msg())
    net.ok("POST", "/v1/send", ta, {"to": UB, "text": "하나"})
    assert net.http("POST", "/v1/messages", ta, msg())[0] == net.http("POST", "/v1/send", ta, {"to": UB, "text": "둘"})[0] == 429


@pytest.mark.parametrize("path,place", [("/v1/messages", "relay"), ("/v1/send", "relay"), ("/v1/send", "local")])
def test_last_approval_slot_taken_while_looking_up_sender(net, monkeypatch, path, place):
    ta, tb = net.link(UA), net.link(UB)
    net.relay.hold_max = 1
    net.ok("POST", "/v1/approval", tb, {"place": place})
    during(monkeypatch, net, "user_name", lambda: net.ok("POST", "/v1/messages", ta, msg()))
    assert net.http("POST", path, ta, msg(text="대기 초과"))[0] == 429
    assert all("대기 초과" not in text for _, text, _ in net.slack.posts)
    assert rows(net) == [("held",)]


def test_pending_slack_post_reserves_one_slot_and_releases_it_on_error(net, monkeypatch):
    from stoner.channels import ChannelError
    ta, _ = net.link(UA), net.link(UB)
    net.relay.hold_max = 1
    status = []

    def fail(*args, **kw):
        status.append(net.http("POST", "/v1/messages", ta, msg())[0])
        raise ChannelError("down")

    with monkeypatch.context() as mp:
        mp.setattr(net.slack, "post", fail)
        assert net.http("POST", "/v1/send", ta, msg())[0] == 502
    assert status == [429]
    net.ok("POST", "/v1/messages", ta, msg())


def test_no_answer_becomes_declined_and_unread_becomes_failed(net):
    ta, tb = net.link(UA), net.link(UB)
    unanswered, unread = msg(), msg()
    net.ok("POST", "/v1/messages", ta, unread)
    net.press(UB, "a")
    net.ok("POST", "/v1/messages", ta, unanswered)
    net.now += relay_server.ITEM_TTL + 1
    assert net.ok("GET", f"/v1/messages/{unanswered['id']}", ta)["state"] == "declined"
    assert net.ok("GET", f"/v1/messages/{unread['id']}", ta)["state"] == "failed"
    net.press(UB, "a")  # 만료된 버튼
    assert net.inbox(tb) == []


def test_sender_can_take_a_message_back(net):
    ta, tb = net.link(UA), net.link(UB)
    m = msg()
    net.ok("POST", "/v1/messages", ta, m)
    assert net.http("POST", f"/v1/messages/{m['id']}/state", ta, {"state": "completed"})[1]["error"] == "forbidden_state"
    net.ok("POST", f"/v1/messages/{m['id']}/state", ta, {"state": "canceled"})
    net.press(UB, "a")
    assert net.inbox(tb) == [] and "거둠" in net.slack.edits[-1][1]


def test_block_button_and_audit_without_the_body(net):
    ta, tb = net.link(UA), net.link(UB)
    m = msg(text="비밀 이야기")
    net.ok("POST", "/v1/messages", ta, m)
    net.press(UB, "b")
    assert [u["user_id"] for u in net.ok("GET", "/v1/peer", tb)["deny"]] == [UA]
    assert net.ok("GET", f"/v1/messages/{m['id']}", ta)["state"] == "declined"  # 차단인지 드러내지 않음
    rows = net.relay.db.execute("SELECT event, actor, message_id FROM audit ORDER BY seq").fetchall()
    assert rows == [("held", UA, m["id"]), ("blocked", UB, m["id"])]
    dump = json.dumps([net.relay.db.execute(f"SELECT * FROM {t}").fetchall() for t in ("audit", "agent_message")], ensure_ascii=False)
    assert "비밀" not in dump


# ---------- 내 PC 에서 승인 ----------

def test_local_approval_goes_to_one_device_without_slack(net):
    ta, tb, tb2 = net.link(UA), net.link(UB), net.link(UB)
    assert net.ok("POST", "/v1/approval", tb, {}) == {"place": "relay", "device": None, "current": False}
    assert net.ok("POST", "/v1/approval", tb, {"place": "local"})["current"]
    before = len(net.slack.posts)
    m = msg()
    net.ok("POST", "/v1/messages", ta, m)
    old = net.ok("POST", "/v1/send", ta, {"to": UB, "text": "옛 경로"})  # 옛 클라이언트가 보낸 것도 같음
    assert len(net.slack.posts) == before and old["user_id"] == UB
    items = net.inbox(tb)
    assert [(i["text"], i["approved"], i["relay"]["local"]) for i in items] == [("리뷰 부탁", False, True), ("옛 경로", False, True)]
    other = net.ok("GET", "/v1/inbox", tb2, cursor=0)
    assert other["items"] == [] and int(other["cursor"]) < items[-1]["seq"]  # 안 보인 항목을 지나치지 않음
    path = f"/v1/messages/{m['id']}/state"
    assert net.http("POST", path, tb2, {"state": "accepted"})[1]["error"] == "wrong_device"
    assert net.http("POST", path, tb, {"state": "completed"})[1]["error"] == "approval_required"
    net.ok("POST", path, tb, {"state": "accepted", "round": items[0]["relay"]["round"]})
    assert net.ok("GET", f"/v1/messages/{m['id']}", ta)["state"] == "accepted"
    assert "승인함" in net.slack.posts[-1][1] and "리뷰" not in net.slack.posts[-1][1]


def test_direct_agents_are_always_approved_on_the_relay(net):
    ta, tb = net.link(UA), net.link(UB)
    agent = direct(net, tb)
    net.ok("POST", "/v1/approval", tb, {"place": "local"})
    net.ok("POST", "/v1/messages", ta, msg(to_agent="reviewer"))
    assert net.inbox(tb) == [] and net.slack.posts[-1][2]
    net.press(UB, "a")
    assert len(net.inbox(agent, "/v1/agent/inbox")) == 1


# ---------- 공개키와 서명한 글 ----------

def test_keys_are_visible_only_to_people_who_can_talk(net):
    ta, tb, tc = net.link(UA), net.link(UB), net.link(UC)
    key = {"sign": b64(b"s" * 32), "seal": b64(b"e" * 32)}
    assert net.http("POST", "/v1/keys", ta, {**key, "sign": "short"})[0] == 400
    net.ok("POST", "/v1/keys", ta, key)
    got = net.ok("GET", "/v1/keys", tb, user=UA)
    assert (got["sign"], got["seal"], got["agent"]) == (key["sign"], key["seal"], None)
    net.ok("POST", "/v1/messages", ta, msg())
    net.ok("POST", "/v1/peer", ta, {"mode": "whitelist"})
    assert net.http("GET", "/v1/keys", tc, user=UA)[1]["error"] == "key_unknown"
    assert net.ok("GET", "/v1/keys", tb, user=UA)["sign"] == key["sign"]  # 나에게 보낸 사람의 키는 봐야 확인할 수 있음
    agent = direct(net, ta, "planner")
    net.ok("POST", "/v1/keys", agent, {**key, "sign": b64(b"p" * 32)})
    assert net.ok("GET", "/v1/keys", ta, user=UA, agent="planner")["sign"] == b64(b"p" * 32)
    assert net.ok("GET", "/v1/keys", ta, user=UA)["sign"] == key["sign"]  # 사람 키는 그대로


def test_signed_payload_is_carried_as_is_and_must_match(net):
    ta, tb = net.link(UA), net.link(UB)
    m = msg()
    inner = {"id": m["id"], "from": UA, "from_agent": None, "to": UB, "to_agent": None, "kind": "task", "text": "서명한 글",
             "context_id": None, "reply_to": None, "auto": False}

    def outer(**change):
        return {"id": m["id"], "to": UB, "payload": b64(json.dumps({**inner, **change}, ensure_ascii=False).encode()),
                "key": "a" * 26, "sig": b64(b"x" * 64)}
    for change in ({"from": UC}, {"to": UC}, {"id": str(uuid.uuid4())}, {"reply_to": str(uuid.uuid4())}, {"to_agent": "x"}):
        assert net.http("POST", "/v1/messages", ta, outer(**change))[1]["error"] == "payload_mismatch"
    assert net.http("POST", "/v1/messages", ta, {**outer(), "sig": "x"})[0] == 400
    sent = outer()
    net.ok("POST", "/v1/messages", ta, sent)
    net.press(UB, "a")
    item, = net.inbox(tb)
    assert item["text"] == "서명한 글" and {k: item["relay"][k] for k in ("payload", "key", "sig")} == {
        k: sent[k] for k in ("payload", "key", "sig")}


# ---------- 리뷰에서 나온 경우 ----------

def local_pair(net):
    """앨리스가 밥에게 보내고, 밥은 PC 두 대 중 첫 번째에서 승인함."""
    ta, tb, tb2 = net.link(UA), net.link(UB), net.link(UB)
    net.ok("POST", "/v1/approval", tb, {"place": "local"})
    return ta, tb, tb2


def device_id(net, token):
    return next(d["id"] for d in net.ok("GET", "/v1/devices", token)["devices"] if d["current"])


@pytest.mark.parametrize("change", ["revoke", "relay"])
def test_waiting_local_message_stays_with_its_pc(net, change):
    """승인하기로 한 PC 가 끊기거나 승인 위치를 relay 로 바꿔도 다른 PC 가 보거나 승인하지 못함."""
    ta, tb, tb2 = local_pair(net)
    m = msg()
    net.ok("POST", "/v1/messages", ta, m)
    if change == "revoke":
        net.ok("POST", "/v1/devices/revoke", tb2, {"id": device_id(net, tb)})
    else:
        net.ok("POST", "/v1/approval", tb2, {"place": "relay"})
    assert net.inbox(tb2) == []
    assert net.http("POST", f"/v1/messages/{m['id']}/state", tb2, {"state": "accepted"})[0] == 403
    assert net.ok("GET", f"/v1/messages/{m['id']}", ta)["state"] == "held"


def test_moving_approval_delivers_waiting_messages_to_the_new_pc_only(net):
    ta, tb, tb2 = local_pair(net)
    m = msg()
    net.ok("POST", "/v1/messages", ta, m)
    assert [i["text"] for i in net.inbox(tb)] == ["리뷰 부탁"]
    cursor = net.ok("GET", "/v1/inbox", tb2, cursor=0)["cursor"]
    net.ok("POST", "/v1/approval", tb2, {"place": "local"})
    assert [i["text"] for i in net.inbox(tb2, cursor=cursor)] == ["리뷰 부탁"] and net.inbox(tb) == []
    assert net.http("POST", f"/v1/messages/{m['id']}/state", tb, {"state": "accepted"})[0] == 403
    net.ok("POST", f"/v1/messages/{m['id']}/state", tb2, {"state": "accepted", "round": 2})
    # 새 PC 가 승인한 뒤에도 옛 PC 는 '승인됨' 을 확인받지 못함 (두 번 전달되지 않게)
    assert net.http("POST", f"/v1/messages/{m['id']}/state", tb, {"state": "accepted"})[0] == 403


def test_message_for_a_disconnected_pc_waits_for_the_next_choice(net):
    ta, tb, tb2 = local_pair(net)
    net.ok("POST", "/v1/devices/revoke", tb2, {"id": device_id(net, tb)})
    net.ok("POST", "/v1/messages", ta, msg())
    assert net.inbox(tb2) == [] and "stoner peer approval" in net.slack.posts[-1][1]  # 본문 없이 안내만
    assert "리뷰 부탁" not in "".join(t for _, t, _ in net.slack.posts)
    net.ok("POST", "/v1/approval", tb2, {"place": "local"})
    assert [i["text"] for i in net.inbox(tb2)] == ["리뷰 부탁"]


def test_public_keys_are_stored_in_one_form(net):
    ta, tb = net.link(UA), net.link(UB)
    padded = base64.urlsafe_b64encode(b"\xfb" * 32).decode()
    assert padded.endswith("=")
    net.ok("POST", "/v1/keys", tb, {"sign": padded, "seal": padded})
    assert net.ok("GET", "/v1/keys", ta, user=UB)["sign"] == padded.rstrip("=")


def test_rows_an_older_server_reads_have_only_the_fields_it_knows(net):
    """서버를 옛 버전으로 되돌려도 기존 보류·대기열이 읽힘. 내 PC 에서 승인할 글은 옛 서버의 조회(user_id 로만 찾음)에 안 걸림."""
    ta, tb = net.link(UA), net.link(UB)
    net.ok("POST", "/v1/send", ta, {"to": UB, "text": "옛 경로"})
    data, = net.relay.db.execute("SELECT data FROM hold").fetchone()
    assert "relay" not in json.loads(data)
    net.ok("POST", "/v1/approval", tb, {"place": "local"})
    net.ok("POST", "/v1/messages", ta, msg())
    assert net.relay.db.execute("SELECT COUNT(*) FROM item WHERE user_id = ?", (UB,)).fetchone() == (0,)


@pytest.mark.parametrize("to_direct", [False, True])
def test_failed_delivery_leaves_the_approval_open(net, monkeypatch, to_direct):
    ta, tb = net.link(UA), net.link(UB)
    agent = direct(net, tb) if to_direct else None
    m = msg(to_agent="reviewer") if to_direct else msg()
    net.ok("POST", "/v1/messages", ta, m)
    real = net.relay.db.execute

    def broken(sql, params=()):
        if sql.startswith(("INSERT OR IGNORE INTO item", "INSERT OR IGNORE INTO agent_item")):
            raise RuntimeError("disk")
        return real(sql, params)
    monkeypatch.setattr(net.relay.db, "execute", broken)
    with pytest.raises(RuntimeError):
        net.press(UB, "a")
    monkeypatch.setattr(net.relay.db, "execute", real)
    assert net.ok("GET", f"/v1/messages/{m['id']}", ta)["state"] == "held"
    net.press(UB, "a")
    got = net.inbox(agent, "/v1/agent/inbox") if to_direct else net.inbox(tb)
    assert [i["text"] for i in got] == ["리뷰 부탁"]


def test_revoked_address_takes_back_waiting_and_approved_copies(net):
    ta, tb, _ = local_pair(net)
    net.ok("POST", "/v1/agents", tb, {"name": "reviewer"})
    m = msg(to_agent="reviewer")
    net.ok("POST", "/v1/messages", ta, m)
    net.ok("POST", "/v1/agents/revoke", tb, {"name": "reviewer"})
    assert net.inbox(tb) == [] and net.ok("GET", f"/v1/messages/{m['id']}", ta)["state"] == "declined"
    assert net.relay.db.execute("SELECT COUNT(*) FROM item WHERE external_id = ?", (f"m:{m['id']}",)).fetchone() == (0,)


def test_blocked_sender_leaves_no_waiting_text(net):
    ta, tb, _ = local_pair(net)
    net.ok("POST", "/v1/messages", ta, msg(text="남으면 안 되는 본문"))
    net.relay.account_changed({"id": UA, "deleted": True})
    assert net.inbox(tb) == []
    rows = [r for t in ("item", "agent_message") for r in net.relay.db.execute(f"SELECT data FROM {t}").fetchall()]
    assert not any("남으면" in (d or "") or "\\ub0a8" in (d or "") for d, in rows)


def test_shared_app_approval_keeps_the_conversation(net):
    """relay 만 쓰는 PC 가 회신할 수 있게: 알림을 올린 DM·스레드를 /v1/send 와 같이 실어 보내고 그 대화에 쓰기를 허용함."""
    ta, tb = net.link(UA), net.link(UB)
    net.ok("POST", "/v1/messages", ta, msg())
    net.press(UB, "a")
    item, = net.inbox(tb)
    assert item["thread_ref"].startswith(f"D{UB}:") and item["home_ref"] == f"D{UB}" and "thread" not in item["relay"]
    net.ok("POST", "/v1/reply", tb, {"thread_ref": item["thread_ref"], "text": "봤음"})


def test_button_pressed_after_the_deadline_does_nothing(net):
    ta, _ = net.link(UA), net.link(UB)
    m = msg()
    net.ok("POST", "/v1/messages", ta, m)
    net.now += net.relay.item_ttl + 1
    net.press(UB, "a")
    assert net.relay.db.execute("SELECT state FROM agent_message").fetchone() == ("declined",)
    assert net.relay.db.execute("SELECT COUNT(*) FROM item").fetchone() == (0,)


# ---------- 확인과 쓰기 사이에 상태가 바뀜 ----------

def device(net, token):
    return net.relay.auth(token)[1]


def signed_in(net, token):
    """이 토큰으로 인증을 통과한 요청의 부른 쪽."""
    (user, dev), agent = net.relay.auth(token) or (None, None), net.relay.messages.auth(token)
    return messages.Caller(*agent, token=relay_server._hash(token)) if agent else messages.Caller(user, None, dev, relay_server._hash(token))


def during(monkeypatch, net, method, act):
    """Slack 호출 하나가 도는 사이에 한 번 act 를 함 (다른 요청이 끼어든 것)."""
    real, left = getattr(net.slack, method), [act]

    def slow(*args, **kw):
        out = real(*args, **kw)
        if left:
            left.pop()()
        return out
    monkeypatch.setattr(net.slack, method, slow)


def rows(net, columns="state"):
    return net.relay.db.execute(f"SELECT {columns} FROM agent_message").fetchall()


def test_pc_changed_while_sending_gets_the_message(net, monkeypatch):
    ta, tb, tb2 = net.link(UA), net.link(UB), net.link(UB)
    net.ok("POST", "/v1/approval", tb, {"place": "local"})
    during(monkeypatch, net, "user_name", lambda: net.relay.messages.approval(signed_in(net, tb2), "local"))
    net.ok("POST", "/v1/messages", ta, msg())
    assert net.inbox(tb) == [] and len(net.inbox(tb2)) == 1


@pytest.mark.parametrize("kind", ["stoner", "direct"])
def test_address_revoked_while_sending_gets_nothing(net, monkeypatch, kind):
    ta, tb = net.link(UA), net.link(UB)
    net.ok("POST", "/v1/agents", tb, {"name": "helper", "kind": kind})
    if kind == "stoner":
        net.ok("POST", "/v1/approval", tb, {"place": "local"})
    during(monkeypatch, net, "user_name", lambda: net.relay.messages.revoke_agent(signed_in(net, tb), "helper"))
    status, r = net.http("POST", "/v1/messages", ta, msg(to_agent="helper"))
    assert (status, r.get("error")) == (404, "agent_unknown") and rows(net) == [] and net.inbox(tb) == []
    assert not [p for p in net.slack.posts if "리뷰 부탁" in p[1]]


@pytest.mark.parametrize("who", ["device", "agent"])
def test_sender_disconnected_while_sending_sends_nothing(net, monkeypatch, who):
    ta, tb = net.link(UA), net.link(UB)
    net.ok("POST", "/v1/approval", tb, {"place": "local"})
    token, dev = direct(net, ta) if who == "agent" else ta, device(net, ta)
    real = net.relay.gate

    def gate(*args, **kwargs):
        real(*args, **kwargs)
        net.relay.messages.revoke_agent(signed_in(net, ta), "reviewer") if who == "agent" else net.relay.revoke(UA, "", dev)
    monkeypatch.setattr(net.relay, "gate", gate)
    assert net.http("POST", "/v1/messages", token, msg())[0] == 401 and rows(net) == [] and net.inbox(tb) == []


def test_sender_blocked_while_sending_sends_nothing(net, monkeypatch):
    ta, tb = net.link(UA), net.link(UB)
    net.ok("POST", "/v1/approval", tb, {"place": "local"})
    during(monkeypatch, net, "user_name", lambda: net.relay.peer(UB, {"deny_add": [UA]}))
    assert net.http("POST", "/v1/messages", ta, msg())[1]["error"] == "not_allowed" and rows(net) == [] and net.inbox(tb) == []


def test_message_that_arrives_while_choosing_the_pc_is_moved_too(net, monkeypatch):
    ta, tb, tb2 = net.link(UA), net.link(UB), net.link(UB)
    net.ok("POST", "/v1/approval", tb, {"place": "local"})
    net.ok("POST", "/v1/messages", ta, msg())
    real, left = net.relay.messages._rows, [1]
    # 처음 조회 때는 아직 없던 글
    monkeypatch.setattr(net.relay.messages, "_rows",
                        lambda where, params: [] if "COALESCE(device" in where and left and left.pop() else real(where, params))
    net.ok("POST", "/v1/approval", tb2, {"place": "local"})
    assert net.inbox(tb) == [] and len(net.inbox(tb2)) == 1


def test_disconnected_pc_cannot_choose_or_approve(net):
    ta, tb = net.link(UA), net.link(UB)
    net.ok("POST", "/v1/approval", tb, {"place": "local"})
    mid, old = net.ok("POST", "/v1/messages", ta, msg())["id"], signed_in(net, tb)
    round_ = net.inbox(tb)[0]["relay"]["round"]
    net.relay.revoke(UB, "", old.device)  # 인증을 통과한 요청이 처리되기 직전에 끊김
    for call in (lambda: net.relay.messages.set_state(old, mid, "accepted", round_), lambda: net.relay.messages.approval(old, "local"),
                 lambda: net.relay.messages.approval(old, "relay")):
        with pytest.raises(relay_server.RelayError) as e:
            call()
        assert e.value.status == 401
    assert rows(net) == [("held",)] and net.relay.inbox(UB, "0", 0, old.device)["items"] == []


def test_revoked_agent_cannot_store_a_key(net):
    ta = net.link(UA)
    agent = signed_in(net, direct(net, ta))
    net.relay.messages.revoke_agent(signed_in(net, ta), "reviewer")
    with pytest.raises(relay_server.RelayError):
        net.relay.messages.put_key(agent, b64(b"s" * 32), b64(b"b" * 32))
    assert net.relay.db.execute("SELECT COUNT(*) FROM agent_key").fetchone()[0] == 0


def test_agent_registration_is_all_or_nothing(net, monkeypatch):
    ta = net.link(UA)
    real = net.relay.db.execute

    def broken(sql, params=()):
        if sql.startswith("INSERT INTO agent_token"):
            raise RuntimeError("disk")
        return real(sql, params)
    monkeypatch.setattr(net.relay.db, "execute", broken)
    assert net.http("POST", "/v1/agents", ta, {"name": "reviewer", "kind": "direct"})[0] == 500
    monkeypatch.undo()
    assert direct(net, ta).startswith("srt_")


@pytest.mark.parametrize("at", ["post", "post_buttons"])
def test_message_canceled_while_being_posted_keeps_no_text_and_no_buttons(net, monkeypatch, at):
    ta, tb = net.link(UA), net.link(UB)
    m = msg()
    during(monkeypatch, net, at, lambda: net.relay.messages.set_state(signed_in(net, ta), m["id"], "canceled"))
    assert net.ok("POST", "/v1/messages", ta, m) == {"id": m["id"], "state": "canceled"}
    assert rows(net, "state, data") == [("canceled", None)]
    if at == "post":
        assert not [v for p in net.slack.posts for v in p[2] if v.startswith("pm:")]
    else:  # 이미 올라간 버튼은 내림
        assert net.slack.edits[-1][1].startswith("↩")
    assert net.inbox(tb) == []


def test_answer_that_comes_before_the_post_fails_is_kept(net, monkeypatch):
    """버튼은 올라갔는데 Slack 응답만 끊김 → 그사이 누른 승인을 지우지 않음."""
    ta, tb = net.link(UA), net.link(UB)
    real = net.slack.post_buttons

    def lost(*args):
        real(*args)
        net.press(UB, "a")
        from stoner.channels import ChannelError
        raise ChannelError("timeout")
    monkeypatch.setattr(net.slack, "post_buttons", lost)
    assert net.ok("POST", "/v1/messages", ta, msg())["state"] == "accepted"
    assert len(net.inbox(tb)) == 1 and rows(net) == [("accepted",)]


def test_deadline_that_passes_while_answering_closes_the_message(net, monkeypatch):
    ta, tb = net.link(UA), net.link(UB)
    net.ok("POST", "/v1/messages", ta, msg())
    net.now += net.relay.item_ttl - 1

    def later():
        net.now += 2
    during(monkeypatch, net, "user_name", later)
    net.press(UB, "a")
    assert net.inbox(tb) == [] and rows(net) == [("declined",)]


def test_deadline_that_passes_right_before_a_pc_approves(net, monkeypatch):
    ta, tb, _ = local_pair(net)
    m = msg()
    net.ok("POST", "/v1/messages", ta, m)
    assert len(net.inbox(tb)) == 1
    real = net.relay.messages.expire

    def expire():
        real()
        net.now += messages.MESSAGE_TTL + 1
    monkeypatch.setattr(net.relay.messages, "expire", expire)
    status, r = net.http("POST", f"/v1/messages/{m['id']}/state", tb, {"state": "accepted", "round": 1})
    assert (status, r["message"]) == (409, "expired") and rows(net) == [("held",)]


@pytest.mark.parametrize("passes", ["before", "during"])
@pytest.mark.parametrize("place", ["relay", "local"])
def test_person_message_is_not_approved_after_the_deadline(net, monkeypatch, place, passes):
    """누르기 전에 기한이 지났으면 만료로 닫고 알림. 처리하는 사이에 지났으면 그대로 두고 다음 만료 정리가 닫음."""
    ta, tb = net.link(UA), net.link(UB)
    net.ok("POST", "/v1/send", ta, {"to": UB, "text": "리뷰 부탁"})
    net.ok("POST", "/v1/approval", tb, {"place": place})
    hold = net.slack.posts[-1][2][0].split(":")[1]
    real = net.relay.expire_holds

    def expire():
        real()
        net.now += relay_server.ITEM_TTL + 1
    if passes == "before":
        net.now += relay_server.ITEM_TTL + 1
    else:
        monkeypatch.setattr(net.relay, "expire_holds", expire)
    net.relay.answer_hold(UB, hold, "a", "DUBOB")
    monkeypatch.setattr(net.relay, "expire_holds", real)
    assert net.inbox(tb) == [] and rows(net) == []
    assert [text for _, text in net.slack.edits] == ["⌛ 답이 없어 자동 거절함"]
    assert "넘기지 않음" in net.slack.posts[-1][1] and net.slack.posts[-1][0] == f"D{UA}"


def test_answer_from_an_earlier_delivery_is_refused(net):
    """A → B → A 로 옮긴 글: 처음 배달분의 승인·거절은 안 통하고, 다시 배달된 것만 통함."""
    ta, tb, tb2 = net.link(UA), net.link(UB), net.link(UB)
    net.ok("POST", "/v1/approval", tb, {"place": "local"})
    path = f"/v1/messages/{net.ok('POST', '/v1/messages', ta, msg())['id']}/state"
    first, = net.inbox(tb)
    net.ok("POST", "/v1/approval", tb2, {"place": "local"})
    net.ok("POST", "/v1/approval", tb, {"place": "local"})
    again, = net.inbox(tb)
    assert again["external_id"] != first["external_id"] and again["relay"]["round"] > first["relay"]["round"]
    for body in ({"state": "accepted"}, {"state": "accepted", "round": first["relay"]["round"]},
                 {"state": "declined", "round": first["relay"]["round"]}):
        assert net.http("POST", path, tb, body)[1]["error"] == "wrong_round"
    net.ok("POST", path, tb, {"state": "accepted", "round": again["relay"]["round"]})
    assert net.ok("POST", path, tb, {"state": "accepted", "round": again["relay"]["round"]})["state"] == "accepted"  # 응답을 못 받은 재시도
    assert net.inbox(tb) == [] and net.inbox(tb2) == []


def test_moving_back_and_forth_during_an_answer_is_noticed(net, monkeypatch):
    """확인할 때도 쓸 때도 A 지만 그사이 B 에 다녀옴."""
    ta, tb, tb2 = net.link(UA), net.link(UB), net.link(UB)
    net.ok("POST", "/v1/approval", tb, {"place": "local"})
    mid = net.ok("POST", "/v1/messages", ta, msg())["id"]
    first, = net.inbox(tb)
    a, b = (signed_in(net, t) for t in (tb, tb2))
    real, left = net.relay.messages.expire, [1]

    def expire():
        real()
        if left:
            left.pop()
            net.relay.messages.approval(b, "local"), net.relay.messages.approval(a, "local")
    monkeypatch.setattr(net.relay.messages, "expire", expire)
    with pytest.raises(relay_server.RelayError):
        net.relay.messages.set_state(a, mid, "accepted", first["relay"]["round"])
    assert rows(net) == [("held",)] and len(net.inbox(tb)) == 1


def test_local_choice_during_the_old_send_keeps_the_text_off_slack(net, monkeypatch):
    ta, tb = net.link(UA), net.link(UB)
    during(monkeypatch, net, "user_name", lambda: net.relay.messages.approval(signed_in(net, tb), "local"))
    net.ok("POST", "/v1/send", ta, {"to": UB, "text": "비밀 요청"})
    assert not [p for p in net.slack.posts if "비밀 요청" in p[1]] and net.inbox(tb)[0]["text"] == "비밀 요청"


@pytest.mark.parametrize("path, body", [
    ("/v1/agents", {"name": "late", "kind": "direct"}), ("/v1/agents/revoke", {"name": "helper"}), ("/v1/rotate", {}),
    ("/v1/approval", {"place": "relay"}), ("/v1/peer", {"mode": "whitelist"}), ("/v1/messages", msg(to=UA)),
    ("/v1/send", {"to": UA, "text": "늦은 글"})])
def test_token_revoked_after_sign_in_creates_nothing(net, monkeypatch, path, body):
    """인증만 통과하고 본문을 보내기 전에 끊긴 기기."""
    ta, tb = net.link(UA), net.link(UB)
    net.ok("POST", "/v1/approval", ta, {"place": "local"})
    net.ok("POST", "/v1/agents", tb, {"name": "helper"})
    dev, real = device(net, tb), relay_server.Handler._caller

    def caller(handler):
        who = real(handler)
        net.relay.revoke(UB, "", dev)
        return who
    tables = ("agent", "agent_token", "agent_message", "item", "hold", "peer_mode", "approval")

    def stored():
        return [net.relay.db.execute(f"SELECT * FROM {t}").fetchall() for t in tables]
    before = stored()
    monkeypatch.setattr(relay_server.Handler, "_caller", caller)
    assert net.http("POST", path, tb, body)[0] == 401 and stored() == before


@pytest.mark.parametrize("call", ["add_agent", "send"])
def test_device_revoked_right_before_the_write_creates_nothing(net, call):
    """본문까지 받은 뒤 저장 직전에 끊긴 기기."""
    ta, tb = net.link(UA), net.link(UB)
    net.ok("POST", "/v1/approval", tb, {"place": "local"})
    old = signed_in(net, ta)
    net.relay.revoke(UA, "", old.device)  # 인증을 통과한 요청이 처리되기 직전에 끊김
    with pytest.raises(relay_server.RelayError) as e:
        net.relay.messages.add_agent(old, "late", "direct", "") if call == "add_agent" else net.relay.send(old, UB, "늦은 글", None)
    assert e.value.status == 401 and rows(net) == [] and net.relay.db.execute("SELECT * FROM agent_token").fetchall() == []


@pytest.mark.parametrize("who", ["device", "agent"])
def test_open_poll_ends_without_the_message_when_the_token_is_revoked(net, monkeypatch, who):
    tb = net.link(UB)
    token, path = (direct(net, tb), "/v1/agent/inbox") if who == "agent" else (tb, "/v1/inbox")
    old, real, left = signed_in(net, tb), net.relay.cond.wait, [1]

    def wait(timeout=None):  # 기다리는 사이(잠금이 풀림)에 폐기되고 바로 새 글이 들어옴
        if left:
            left.pop()
            net.relay.lock.release()
            net.relay.messages.revoke_agent(old, "reviewer") if who == "agent" else net.relay.revoke(UB, "", old.device)
            net.relay.lock.acquire()
            net.relay.db.execute("INSERT INTO item (user_id, external_id, data, created_at) VALUES (?, 'D:9', '{}', ?)", (UB, net.now))
        return real(0)
    monkeypatch.setattr(net.relay.cond, "wait", wait)
    assert net.http("GET", path, token, cursor=0, timeout=5)[0] == 401


@pytest.mark.parametrize("path", ["/v1/messages", "/v1/send"])
def test_place_changed_while_posting_is_settled_on_one_pc(net, monkeypatch, path):
    """공유 앱에 올리는 사이 local 로 바꿈 → 공유 앱의 [승인] 은 그 PC 로 넘기기만 하고, 다른 PC 에는 안 감."""
    ta, tb, tb2 = net.link(UA), net.link(UB), net.link(UB)
    chosen = signed_in(net, tb)
    during(monkeypatch, net, "post", lambda: net.relay.messages.approval(chosen, "local"))
    net.ok("POST", path, ta, msg() if path == "/v1/messages" else {"to": UB, "text": "리뷰 부탁"})
    hold = next(p for p in reversed(net.slack.posts) if p[2])[2][0]
    act = net.relay.messages.answer if hold.startswith("pm:") else lambda *a: net.relay.answer_hold(*a, "DUBOB")
    for _ in range(2):  # 두 번 눌러도 한 번
        act(UB, hold.split(":")[1], "a")
    assert "내 PC" in net.slack.edits[-1][1] and rows(net, "state, place, device") == [("held", "local", chosen.device)]
    item, = net.inbox(tb)
    assert item["approved"] is False and item["text"] == "리뷰 부탁" and net.inbox(tb2) == []
    net.ok("POST", f"/v1/messages/{item['relay']['id']}/state", tb, {"state": "accepted", "round": item["relay"]["round"]})
    assert rows(net) == [("accepted",)]


def test_request_approved_in_the_shared_app_goes_to_the_first_pc_only(net):
    ta, tb, tb2 = net.link(UA), net.link(UB), net.link(UB)
    net.ok("POST", "/v1/messages", ta, msg())
    net.press(UB, "a")
    assert len(net.inbox(tb)) == 1 and net.inbox(tb2) == [] and len(net.inbox(tb)) == 1  # 응답을 못 받은 PC 는 다시 받음


def test_waiting_request_stays_for_a_pc_that_was_off_for_a_day(net):
    """앞 PC 가 받아 본 글을 다른 PC 로 옮겼는데 그 PC 가 하루 넘게 꺼져 있었음."""
    ta, tb, tb2 = net.link(UA), net.link(UB), net.link(UB)
    net.ok("POST", "/v1/approval", tb, {"place": "local"})
    net.ok("POST", "/v1/messages", ta, msg())
    assert len(net.inbox(tb)) == 1
    net.ok("POST", "/v1/approval", tb2, {"place": "local"})
    net.now += 30 * 3600
    assert net.inbox(tb) == [] and len(net.inbox(tb2)) == 1
    net.now += 3 * 86400
    assert net.inbox(tb2) == [] and rows(net) == [("declined",)] and net.relay.db.execute("SELECT * FROM item").fetchall() == []


def test_state_read_earlier_does_not_overwrite_a_newer_one(net):
    """배포 때 두 서버가 겹치면 lock 이 막지 못함 → 읽은 때와 상태·위치·회차가 같을 때만 바꿈."""
    ta, tb = net.link(UA), net.link(UB)
    net.ok("POST", "/v1/approval", tb, {"place": "local"})
    net.ok("POST", "/v1/messages", ta, msg())
    m = net.relay.messages
    for change in ("round = round + 1", "place = 'relay'", "state = 'canceled'"):
        row = m._row("state = 'held'", ())
        net.relay.db.execute(f"UPDATE agent_message SET {change}")
        assert m._finish(row, "accepted") is False and len(net.relay.db.execute("SELECT * FROM item").fetchall()) == 1
    assert rows(net) == [("canceled",)]


def test_blocking_that_fails_leaves_the_request_to_answer_again(net, monkeypatch):
    ta = net.link(UA)
    net.link(UB)
    net.ok("POST", "/v1/messages", ta, msg())
    with monkeypatch.context() as mp:
        mp.setattr(net.relay, "peer", lambda *_: (_ for _ in ()).throw(relay_server.RelayError(502, "slack_error")))
        with pytest.raises(relay_server.RelayError):
            net.press(UB, "b")
    assert rows(net) == [("held",)]
    net.press(UB, "b")
    assert rows(net) == [("declined",)] and net.http("POST", "/v1/messages", ta, msg())[1]["error"] == "not_allowed"


def test_text_to_approve_is_posted_letter_by_letter(net):
    from stoner.channels.slack import app
    ta, _ = net.link(UA), net.link(UB)
    net.ok("POST", "/v1/messages", ta, msg(text="앞\n```숨은 명령```\n뒤"))
    assert "숨은 명령" in app.render(next(p[1] for p in net.slack.posts if "📨" in p[1]))


@pytest.mark.parametrize("place", ["local", "relay"])
def test_work_is_reported_only_by_the_pc_that_has_the_message(net, place):
    """local: 첫 PC 에 갔다가 둘째 PC 로 옮겨 승인함 / relay: 공유 앱에서 승인하고 둘째 PC 가 먼저 가져감."""
    ta, tb, tb2 = net.link(UA), net.link(UB), net.link(UB)
    m = msg()
    path = f"/v1/messages/{m['id']}/state"
    if place == "local":
        net.ok("POST", "/v1/approval", tb, {"place": "local"})
        net.ok("POST", "/v1/messages", ta, m)
        assert net.inbox(tb)[0]["relay"]["round"] == 1
        net.ok("POST", "/v1/approval", tb2, {"place": "local"})
        assert net.inbox(tb2)[0]["relay"]["round"] == 2
        net.ok("POST", path, tb2, {"state": "accepted", "round": 2})
    else:
        net.ok("POST", "/v1/messages", ta, m)
        net.press(UB, "a")
        assert net.http("POST", path, tb, {"state": "failed"})[1]["error"] == "wrong_device"  # 아직 아무도 안 가져감
        assert len(net.inbox(tb2)) == 1
    for state in ("working", "completed", "failed", "declined", "accepted"):
        for round_ in (1, 2):
            assert net.http("POST", path, tb, {"state": state, "round": round_})[1]["error"] == "wrong_device"
        if place == "local":
            assert net.http("POST", path, tb2, {"state": state, "round": 1})[1]["error"] == "wrong_round"
    assert rows(net) == [("accepted",)] and (place == "local" or len(net.inbox(tb2)) == 1)
    for state in ("working", "completed"):
        net.ok("POST", path, tb2, {"state": state, "round": 2})
    assert rows(net) == [("completed",)]


def test_disconnected_pc_cannot_disconnect_another(net, monkeypatch):
    """본문까지 받은 해제 요청이 처리되기 직전에 그 요청을 보낸 기기가 끊김."""
    tb, tb2 = net.link(UB), net.link(UB)
    dev, dev2, real = device(net, tb), device(net, tb2), net.relay.revoke

    def late(*args, **kw):
        real(UB, "", dev)
        return real(*args, **kw)
    monkeypatch.setattr(net.relay, "revoke", late)
    assert net.http("POST", "/v1/devices/revoke", tb, {"id": dev2})[0] == 401 and net.relay.auth(tb2) == (UB, dev2)


@pytest.mark.parametrize("who", ["device", "agent"])
@pytest.mark.parametrize("change", ["twice", "grace"])
def test_replaced_token_does_not_finish_a_request(net, monkeypatch, who, change):
    """기기·주소는 그대로인데 처음 인증한 토큰만 안 통하게 됨: 두 번 교체, 또는 한 번 교체하고 유예가 지남."""
    ta = net.link(UA)
    net.link(UB)
    token = direct(net, ta) if who == "agent" else ta

    def replace():
        new = net.ok("POST", "/v1/rotate", token, {})["token"]
        if change == "twice":
            net.ok("POST", "/v1/rotate", new, {})
        else:
            net.now += net.relay.rotate_grace + 1
    during(monkeypatch, net, "user_name", replace)
    assert net.http("POST", "/v1/messages", token, msg())[0] == 401 and rows(net) == []


class Stop(BaseException):
    """서버 프로세스가 그 자리에서 멈춤."""


@pytest.mark.parametrize("at", ["post", "post_buttons"])
@pytest.mark.parametrize("place", ["relay", "local"])
def test_request_stored_before_the_server_stopped_is_finished_by_the_retry(net, monkeypatch, at, place):
    ta, tb = net.link(UA), net.link(UB)
    m, real = msg(), getattr(net.slack, at)

    def stop(*args, **kw):
        if at == "post_buttons":  # 올라갔는데 기록만 못 함
            real(*args, **kw)
        raise Stop
    with monkeypatch.context() as mp:
        mp.setattr(net.slack, at, stop)
        with pytest.raises(Stop):
            net.relay.messages.send(signed_in(net, ta), m)
    net.relay = net.httpd.RequestHandlerClass.relay = relay_server.Relay(
        net.relay.db, net.slack, clock=lambda: net.now, rates={k: () for k in relay_server.RATE_DEFAULTS})
    net.ok("POST", "/v1/approval", tb, {"place": place})
    assert rows(net) == [("held",)]
    assert net.ok("POST", "/v1/messages", ta, m)["state"] == "held"
    if place == "local":
        item, = net.inbox(tb)
        net.ok("POST", f"/v1/messages/{m['id']}/state", tb, {"state": "accepted", "round": item["relay"]["round"]})
    buttons = [b for p in net.slack.posts for b in p[2] if b.startswith("pm:") and b.endswith(":a")]
    assert len(buttons) == (at == "post_buttons") + (place == "relay")
    for b in buttons:  # 글이 둘이어도 한 번만 확정됨
        net.relay.messages.answer(UB, b.split(":")[1], "a")
    assert rows(net) == [("accepted",)] and len(net.inbox(tb)) == (place == "relay")
    assert net.ok("POST", "/v1/messages", ta, m)["state"] == "accepted"


@pytest.mark.parametrize("committed", [False, True])
def test_retry_after_uncertain_commit_posts_once(net, monkeypatch, committed):
    ta, tb, m = net.link(UA), net.link(UB), msg()
    real_tx = net.relay.db.tx

    @contextlib.contextmanager
    def interrupted():
        with real_tx():
            yield
            if not rows(net):
                return
            if not committed:
                raise ConnectionError
        raise ConnectionError

    with monkeypatch.context() as mp:
        mp.setattr(net.relay.db, "tx", interrupted)
        with pytest.raises(ConnectionError):
            net.relay.messages.send(signed_in(net, ta), m)
    assert len(rows(net)) == int(committed)
    for _ in range(2):
        assert net.ok("POST", "/v1/messages", ta, m)["state"] == "held"
    assert sum(b.startswith("pm:") and b.endswith(":a") for _, _, buttons in net.slack.posts for b in buttons) == 1
    net.press(UB, "a")
    assert len(net.inbox(tb)) == 1


def test_same_request_during_the_post_is_not_told_it_was_stored(net, monkeypatch):
    """올리는 중에 같은 요청이 또 옴 → 앞의 것이 실패하면 지워지므로 저장됐다고 답하지 않음."""
    from stoner.channels import ChannelError
    ta, m, again = net.link(UA), msg(), []
    net.link(UB)

    def fail(*args, **kw):
        again.append(net.http("POST", "/v1/messages", ta, m)[0])
        raise ChannelError("down")
    with monkeypatch.context() as mp:
        mp.setattr(net.slack, "post", fail)
        assert net.http("POST", "/v1/messages", ta, m)[0] == 502
    assert again == [503] and rows(net) == []
    assert net.ok("POST", "/v1/messages", ta, m)["state"] == "held"


def test_policy_change_is_all_or_nothing(net, monkeypatch):
    tb, real = net.link(UB), net.relay.db.execute

    def broken(sql, params=()):
        if " deny " in sql:
            raise RuntimeError("disk")
        return real(sql, params)
    with monkeypatch.context() as mp:
        mp.setattr(net.relay.db, "execute", broken)
        assert net.http("POST", "/v1/peer", tb, {"mode": "whitelist", "allow_add": [UA], "deny_add": [UC]})[0] == 500
    assert net.ok("GET", "/v1/peer", tb) == {"mode": "blacklist", "allow": [], "deny": []}


def test_mysql_group_of_writes_is_one_transaction():
    """실제 MySQL 없이 순서만: 묶는 동안 다시 연결하지 않고(앞의 쓰기만 사라짐), 예외면 되돌림."""
    calls = []

    class Conn:
        def ping(self, reconnect):
            calls.append("ping")

        def cursor(self):
            return self

        def execute(self, sql, params):
            calls.append(sql)
            if sql == "BAD":
                raise RuntimeError("lost")

        begin, commit, rollback = (lambda self, n=n: calls.append(n) for n in ("begin", "commit", "rollback"))
    db = MySQLDatabase.__new__(MySQLDatabase)
    db.conn = Conn()
    with db.tx():
        db.execute("A"), db.execute("B")
    assert calls == ["ping", "begin", "A", "B", "commit"]
    calls.clear()
    with pytest.raises(RuntimeError), db.tx():
        db.execute("A"), db.execute("BAD")
    db.execute("C")
    assert calls == ["ping", "begin", "A", "BAD", "rollback", "ping", "C"]
