"""메시지 규칙 (docs/spec/relay-v1.md#지키는-규칙) 을 무작위 순서로 검사. 보내는 사람 한 명과 PC 두 대를 가진 받는 사람이 실제 relay 서버를
쓰고, 요청 하나가 끝나기 전에(Slack 을 부르는 사이, 인증 직후, 조회를 기다리는 사이, 응답 앞뒤) 다른 일이 끼어듦. 시드가 같으면 순서도 같음."""
import json
import random
import sqlite3
import threading
import time
import uuid
from collections import Counter

import pytest

from stoner import ingress, peer, relay_trust, store
from stoner.channels import ChannelError, Inbound, keychain
from stoner.channels.slack import relay as slack_relay
from stoner.relay import server as relay_server
from tests.test_relay_agents import UA, UB, Net

QUIET = lambda *_: None  # noqa: E731
SEEDS, STEPS = 300, 34
WRITES = ("agent", "agent_token", "agent_key", "agent_message", "agent_item", "item", "hold", "approval")


class Window:
    """PC 의 대화 창구 (개인 앱 slack 또는 telegram). 올라온 승인 글의 버튼을 모아 둠."""

    def __init__(self, name, pc):
        self.name, self.pc = name, pc

    def reply(self, ref, text, reply_to, footer=None, files=()):
        return "D:1"

    def send_buttons(self, ref, text, buttons):
        self.pc.cards += [(self.name, v) for row in buttons for _, v in row if v.startswith("pa:")]
        return f"D:{len(self.pc.cards)}"

    def edit_message(self, ref, ext, text, buttons=None):
        pass


class PC:
    def __init__(self, world, name, path):
        self.w, self.name, self.path = world, name, path / f"{name}.sqlite"
        self.cards, self.window, self.pressed, self.busy = [], "slack", {}, set()
        self.open()
        self.link()

    def open(self):
        self.w.mp.setenv("STONER_DB", str(self.path))
        self.conn = store.connect()

    def link(self):
        quiet, self.w.quiet = self.w.quiet, True
        self.token = self.w.net.link(UB)
        self.w.quiet = quiet
        self.device = self.w.net.relay.auth(self.token)[1]
        self.relay = Lane(self.w, self, self.token)
        self.setup(self.window)

    def setup(self, window):
        """slack·telegram: 내 창구 + 에이전트 선로 / shared: 공유 relay 하나 (channel split --undo)."""
        self.window = window
        values = {"slack_mode": "relay" if window == "shared" else "app", "relay_link": "off" if window == "shared" else "on",
                  "slack_allowed_users": UB, "relay_allowed_users": UB, "slack_chat": "DUBOB", "telegram_chat": "7",
                  "telegram_allowed_users": UB, "slack_relay_url": self.w.net.url}
        with self.conn:
            for k, v in values.items():
                store.set_setting(self.conn, k, v)

    def alive(self):
        return self.w.linked(self.token)

    def turn(self):
        """listen 한 바퀴. DB 나 연결 오류면 다음 회차에 다시. 받기와 관리는 서로 다른 스레드라 한쪽이 멈춘 사이에 다른 쪽은 돌 수 있음."""
        shared = self.window == "shared"
        self.relay.name = "slack" if shared else "relay"
        ch = self.relay if shared else Window(self.window, self)
        for name, step in (("받기", lambda: ingress.step(self.conn, self.relay, 0, log=QUIET)),
                           ("관리", lambda: relay_trust.flush(self.conn, ch, None if shared else self.relay, time.time(), QUIET))):
            if name in self.busy or self.conn.in_transaction:
                continue
            self.busy.add(name)
            try:
                step()
            except (ChannelError, sqlite3.OperationalError):
                pass
            finally:
                self.busy.discard(name)

    def press(self, card, kind):
        if self.conn.in_transaction:
            return
        name, data = card
        ref = data.partition(":")[2]
        channel = "slack" if self.window == "shared" else name
        m = Inbound(channel=channel, external_id=f"cb-{uuid.UUID(int=self.w.rnd.getrandbits(128))}", thread_ref="D", author_id=UB,
                    author_name="", text=f"{kind}:{ref}", reply_to_ext="D:1", forwarded=False, private=True, callback_id="D:x")
        if self.window != "shared":
            self.pressed.setdefault(ref, kind)
        ingress.ingest(self.conn, [m], None, channel, time.time())

    def bodies(self):
        return [b for b, in self.conn.execute("SELECT body FROM message WHERE sender LIKE 'external:%'")]


class Lane(slack_relay.SlackRelay):
    """PC 가 쓰는 relay. 요청 앞뒤에 다른 일이 끼거나 응답이 끊김."""

    def __init__(self, world, pc, token):
        super().__init__(world.net.url, token, name="relay")
        self.w, self.pc = world, pc

    def _call(self, method, path, body=None, params=None, timeout=30):
        self.w.interrupt("before " + path[:9])
        if self.w.fault("offline"):
            raise ChannelError("offline")
        r = self.w.as_token(self._token, lambda: super(Lane, self)._call(method, path, body, params, timeout))
        if path.endswith("/state"):
            if not self.w.quiet and self.w.rnd.random() < 0.1:  # 답이 늦게 옴 (기한이 지날 만큼)
                self.w.net.now += 73 * 3600
            self.w.judge(self.pc, path.split("/")[3], body)
        self.w.interrupt("after " + path[:9])
        if self.w.fault("lost"):
            raise ChannelError("response lost")
        return r


class World:
    def __init__(self, seed, path, mp):
        self.rnd, self.mp, self.bad, self.log = random.Random(seed), mp, [], []
        self.depth, self.token, self.quiet, self.faults = 0, None, True, Counter()
        self.sent, self.old, self.reasons, self.names, self.withdrawn = {}, set(), {}, [], set()
        connect = sqlite3.connect  # 끼어드는 일은 서버 스레드에서 돎 (그동안 이 스레드는 답을 기다림)
        mp.setattr(sqlite3, "connect", lambda *a, **kw: connect(*a, **{**kw, "check_same_thread": False}))
        self.net = Net()
        mp.setattr(time, "time", lambda: self.net.now)
        mp.setattr(keychain, "get", lambda *_: None)
        relay_trust._retry_at.clear()
        self.alice = self.net.link(UA)
        self.pcs = [PC(self, n, path) for n in ("A", "B")]
        self.net.relay.db.execute("INSERT INTO conversation (user_id, channel_id) VALUES (?, 'DUBOB')", (UB,))
        self._hook()
        self.quiet = False

    # ----- 끼어들기

    def _hook(self):
        net, mp = self.net, self.mp
        for name in ("user_name", "post", "post_buttons"):
            real = getattr(net.slack, name)

            def slow(*args, _real=real, _name=name, **kw):
                self.interrupt("slack " + _name, 0.2)
                out = _real(*args, **kw)
                self.interrupt("slack " + _name + " done")
                if _name.startswith("post") and self.token is not None and self.fault("slack"):
                    raise ChannelError("slack down")
                return out
            mp.setattr(net.slack, name, slow)
        real_caller = relay_server.Handler._caller

        def caller(handler):  # 인증을 통과한 바로 뒤 (본문을 읽는 사이)
            who = real_caller(handler)
            if not self.quiet and who.device and self.rnd.random() < 0.03:
                self.log.append(f"{'  ' * self.depth}끊김 ({handler.path[:16]})")
                net.relay.revoke(who.user, "", who.device)
            self.interrupt("authorized")
            return who
        mp.setattr(relay_server.Handler, "_caller", caller)
        real_wait = net.relay.cond.wait

        def wait(timeout=None):  # 열린 조회가 기다리는 사이 (잠금은 풀려 있음)
            net.relay.lock.release()
            try:
                self.interrupt("waiting", 0.5)
            finally:
                net.relay.lock.acquire()
            if self.rnd.random() < 0.4:  # 실제 시간이 아니라 시드로 끝냄 → 같은 시드는 늘 같은 순서
                for poll in (p for polls in net.relay._polls.values() for p in polls):
                    poll["cancel"] = True
            return real_wait(0)
        mp.setattr(net.relay.cond, "wait", wait)
        real_execute = net.relay.db.execute

        def execute(sql, params=()):
            table = sql.split(" INTO " if sql.startswith("INSERT") else "UPDATE ")[-1].split()[0] if sql[:6] in ("INSERT", "UPDATE") else ""
            if table in WRITES:
                if self.fault("write"):
                    raise sqlite3.OperationalError("disk I/O error")
                if sql.startswith("INSERT") and self.token and not self.linked(self.token):
                    self.bad.append(f"끊긴 토큰으로 {table} 을 만듦")
                if table == "item" and params[0] == UB and self.raw_one("SELECT 1 FROM approval WHERE place = 'local'"):
                    self.bad.append("PC 에서 승인하는데 공유 앱의 승인으로 배달함")
            return real_execute(sql, params)
        self.raw = real_execute
        mp.setattr(net.relay.db, "execute", execute)
        real_finish = net.relay.messages._finish

        def finish(row, state):
            before = self.raw_one("SELECT state FROM agent_message WHERE id = ?", row["id"])[0]
            done = real_finish(row, state)
            if state == "canceled" and before == "held" and done is not False:
                self.withdrawn.add(row["id"])
            return done
        mp.setattr(net.relay.messages, "_finish", finish)
        real_approve = peer.approve

        def approve(*args):
            if self.fault("write"):
                raise sqlite3.OperationalError("database is locked")
            return real_approve(*args)
        mp.setattr(peer, "approve", approve)
        real_deliver = peer.deliver_approved

        def deliver(*args):
            row = next((self.row(t) for t in self.sent if t in args[4]), None)
            if row and net.now >= self.raw_one("SELECT expires_at FROM agent_message WHERE id = ?", row[0])[0]:
                self.bad.append("기한이 지난 뒤에 전달됨")
            return real_deliver(*args)
        mp.setattr(peer, "deliver_approved", deliver)

    def linked(self, token):
        return self.raw_one("SELECT 1 FROM device WHERE token_hash = ?", relay_server._hash(token)) is not None

    def raw_one(self, sql, *params):
        return getattr(self, "raw", self.net.relay.db.execute)(sql, params).fetchone()

    def interrupt(self, where, chance=0.08):
        if not self.quiet and self.depth < 3 and self.rnd.random() < chance:
            token, self.token = self.token, None
            self.depth += 1
            try:
                self.act(where)
            finally:
                self.depth -= 1
                self.token = token

    def fault(self, kind):
        if self.quiet or self.rnd.random() > 0.02:
            return False
        self.faults[kind] += 1
        return True

    def as_token(self, token, call):
        before, self.token = self.token, token
        try:
            r = call()
        finally:
            self.token = before
        if not self.linked(token) and r.get("items"):
            self.bad.append("끊긴 기기가 조회로 받음")
        return r

    def http(self, token, method, path, body=None):
        if token == self.alice and not self.linked(token):
            token = self.alice = self.net.link(UA)

        def call():
            status, r = self.net.http(method, path, token, body)
            return r if status == 200 else {}
        return self.as_token(token, call)

    # ----- 하는 일

    def act(self, where=""):
        name = self.rnd.choices([n for n, _ in ACTS], [w for _, w in ACTS])[0]
        self.log.append(f"{'  ' * self.depth}{name}{f' ({where})' if where else ''}")
        getattr(self, name)()

    def new_text(self):
        return f"글{len(self.sent):03d}끝"

    def send(self):
        text = self.new_text()
        body = {"id": str(uuid.UUID(int=self.rnd.getrandbits(128))), "to": UB, "kind": "task", "text": text}
        if self.names and self.rnd.random() < 0.6:
            body["to_agent"] = self.names[-1]
        self.sent[text] = body["id"]
        if not self.http(self.alice, "POST", "/v1/messages", body) and not self.row(text):
            self.sent[text] = None

    def send_old(self):
        text = self.new_text()
        self.sent[text] = None
        self.old.add(text)
        self.http(self.alice, "POST", "/v1/send", {"to": UB, "text": text})

    def cancel(self):
        if ids := [i for i in self.sent.values() if i]:
            mid = self.rnd.choice(ids)
            self.http(self.alice, "POST", f"/v1/messages/{mid}/state", {"state": "canceled"})

    def shared_button(self):
        """공유 앱에 올라온 승인 버튼 가운데 하나 (이미 처리된 것도)."""
        buttons = [v for _, _, values in self.net.slack.posts for v in values if v.startswith(("pm:", "pq:"))]
        if buttons:
            self.press_shared(self.rnd.choice(buttons[-9:]))

    def press_shared(self, value, final=False):
        kind, hold, _ = value.split(":")
        choice = "a" if final or self.rnd.random() < 0.7 else "r"
        if kind == "pm":
            row = self.raw_one("SELECT id, state, place FROM agent_message WHERE hold_id = ?", hold)
            if row and row[1:] == ("held", "relay") and choice == "r":
                self.reasons.setdefault(row[0], "declined")
        else:
            row = self.raw_one("SELECT data FROM hold WHERE id = ?", hold)
            if row and choice == "r":
                self.reasons.setdefault(json.loads(row[0])["text"], "declined")
        try:
            (self.net.relay.messages.answer(UB, hold, choice) if kind == "pm"
             else self.net.relay.answer_hold(UB, hold, choice, "DUBOB"))
        except sqlite3.OperationalError:
            pass

    def pc_turn(self):
        self.rnd.choice(self.pcs).turn()

    def pc_waits(self):
        """새 글을 기다리는 조회 (기다리는 사이에 일이 생김)."""
        pc = self.rnd.choice(self.pcs)
        try:
            cursor = self.raw_one("SELECT COALESCE(MAX(seq), 0) FROM item")[0]
            pc.relay._call("GET", "/v1/inbox", params={"cursor": cursor, "timeout": 50})
        except ChannelError:
            pass

    def pc_button(self):
        pc = self.rnd.choice(self.pcs)
        if pc.cards:
            pc.press(self.rnd.choice(pc.cards[-6:]), self.rnd.choice([peer.APPROVE, peer.APPROVE, peer.DECLINE]))

    def place_local(self):
        pc = self.rnd.choice(self.pcs)
        if pc.window != "shared" and self.http(pc.token, "POST", "/v1/approval", {"place": "local"}):
            with pc.conn:
                store.set_setting(pc.conn, relay_trust.APPROVAL, "local")

    def place_relay(self, pc=None):
        pc = pc or self.rnd.choice(self.pcs)
        if self.http(pc.token, "POST", "/v1/approval", {"place": "relay"}):
            with pc.conn:
                store.set_setting(pc.conn, relay_trust.APPROVAL, "relay")

    def unlink(self):
        pc = self.rnd.choice(self.pcs)
        self.net.relay.revoke(UB, "", pc.device) if pc.alive() else pc.link()

    def new_agent(self):
        """받는 사람의 에이전트 주소. 앞에 만든 주소는 폐기함. direct 는 토큰만 확인하고 메시지는 stoner 앞으로만 보냄."""
        pc, kind, name = self.rnd.choice(self.pcs), self.rnd.choice(["direct", "stoner"]), f"a{len(self.log)}"
        if self.names:
            self.http(pc.token, "POST", "/v1/agents/revoke", {"name": self.names[-1]})
        if self.http(pc.token, "POST", "/v1/agents", {"name": name, "kind": kind}) and kind == "stoner":
            self.names.append(name)

    def window(self):
        pc = self.rnd.choice(self.pcs)
        window = self.rnd.choice(["slack", "telegram", "shared"])
        if window == "shared" and store.get_setting(pc.conn, relay_trust.APPROVAL, "relay") == "local":
            self.place_relay(pc)  # split --undo 는 승인 위치를 먼저 relay 로 돌려놓게 함
            if store.get_setting(pc.conn, relay_trust.APPROVAL, "relay") == "local":
                return
        pc.setup(window)

    def restart(self):
        pc = self.rnd.choice(self.pcs)
        relay_trust._retry_at.clear()
        if not pc.conn.in_transaction and not self.depth:
            pc.conn.close()
            pc.open()

    def clock(self):
        self.net.now += self.rnd.choice([1, 3600, 23 * 3600, 25 * 3600, 71 * 3600, 73 * 3600])

    # ----- 규칙

    def row(self, text):
        found = self.raw_one("SELECT id, state, place, device, round, data FROM agent_message WHERE id = ?", self.sent[text]) if self.sent.get(
            text) else self.raw_one("SELECT id, state, place, device, round, data FROM agent_message WHERE data LIKE ?", f"%{text}%")
        if found:
            self.sent[text] = found[0]
        return found

    def judge(self, pc, mid, body):
        """PC 가 보낸 승인·거절을 relay 가 받아들였으면: 사용자가 그 PC 에서 바로 그 회차의 승인 글에 같은 답을 눌렀어야 함."""
        row = self.raw_one("SELECT state, place, round FROM agent_message WHERE id = ?", mid)
        if row and row[1] == "relay" and body["state"] == "declined" and pc.pressed.get(f"m:{mid}") == peer.DECLINE:
            self.reasons.setdefault(mid, "declined")
        if row and row[1] == "local" and body["state"] == row[0] and row[0] in ("accepted", "declined"):
            ref = f"m:{mid}" + (f":{row[2]}" if (row[2] or 1) > 1 else "")
            want = peer.APPROVE if row[0] == "accepted" else peer.DECLINE
            closed = pc.conn.execute("SELECT refused FROM relay_message WHERE ref = ?", (ref,)).fetchone()
            if pc.pressed.get(ref) == want or (row[0] == "declined" and closed and closed[0] and "기한" in closed[0]):
                if row[0] == "declined":
                    self.reasons.setdefault(mid, "declined")
            else:
                self.bad.append(f"누르지 않은 회차가 {row[0]} 로 바뀜")

    def check(self):
        delivered = Counter()
        for pc in self.pcs:
            for body in pc.bodies():
                text = next((t for t in self.sent if t in body), None)
                delivered[text] += 1
                delivered[pc.name, text] += 1
        for text in self.sent:
            row = self.row(text)
            if text in self.old and not row:  # /v1/send 를 공유 앱에서 승인: 연결된 PC 모두가 받는 기존 규칙
                assert max(delivered["A", text], delivered["B", text]) <= 1
                continue
            if delivered[text] > 1:
                self.flag(text, f"두 번 전달됨 ({'옛 경로' if text in self.old else '새 경로'})")
            if not row:
                continue
            if delivered[text] and (row[1] == "held" or row[0] in self.withdrawn):
                self.flag(text, "정해지기 전이거나 거둔 글이 전달됨")
            if row[1] in ("declined", "canceled", "failed") and row[5]:
                self.flag(text, "끝난 글의 본문이 남음")
        for value in (v for p in self.net.slack.posts for v in p[2] if v.startswith("pa:m:")):
            if self.raw_one("SELECT 1 FROM agent_message WHERE id = ? AND place = 'local'", value[5:41]):
                self.flag(value, "내 PC 에서 승인할 글의 버튼이 공유 앱에 올라감")
        chosen = self.raw_one("SELECT device FROM approval a WHERE place = 'local' AND EXISTS (SELECT 1 FROM device d WHERE d.id = a.device)")
        for mid, device in self.raw("SELECT id, device FROM agent_message WHERE state = 'held' AND place = 'local'").fetchall():
            if chosen and device != chosen[0]:
                self.flag(mid, "기다리는 글이 지금 고른 기기에 없음")
        if self.raw_one("SELECT 1 FROM agent_message m JOIN agent a ON a.address = m.to_user || '/' || m.to_agent "
                        "WHERE m.state = 'held' AND a.revoked_at IS NOT NULL"):
            self.flag("agent", "폐기된 주소 앞 글이 남음")

    def flag(self, text, what):
        if (text, what) not in self.reasons:
            self.reasons[text, what] = True
            self.bad.append(what)

    def finish(self):
        """방해를 멈추고 PC 를 되살린 뒤, 아직 정해지지 않은 글은 모두 승인할 수 있고 한 번만 전달되어야 함."""
        self.quiet = True
        for pc in self.pcs:
            relay_trust._retry_at.clear()
            if not pc.alive():
                pc.link()
            if pc.window == "shared":
                pc.setup("telegram")
        for _ in range(5):  # 공유 앱에서 누른 글이 PC 로 넘어가면 거기서 한 번 더 누름
            self.net.now += 1
            for pc in self.pcs:
                relay_trust._retry_at.clear()
                pc.turn()
            if self.raw_one("SELECT 1 FROM agent_message m WHERE state = 'held' AND place = 'local' "
                            "AND NOT EXISTS (SELECT 1 FROM device d WHERE d.id = m.device)"):
                pc = self.rnd.choice(self.pcs)
                assert self.http(pc.token, "POST", "/v1/approval", {"place": "local"})
                with pc.conn:
                    store.set_setting(pc.conn, relay_trust.APPROVAL, "local")
            on_slack = {v for _, _, values in self.net.slack.posts for v in values}
            for hold, in self.raw("SELECT hold_id FROM agent_message WHERE state = 'held' AND place = 'relay'").fetchall():
                if f"pm:{hold}:a" in on_slack:
                    self.press_shared(f"pm:{hold}:a", final=True)
            for pc in self.pcs:
                for ref, in pc.conn.execute("SELECT external_id FROM inbound WHERE peer = 1 AND status = 'held'").fetchall():
                    if (pc.window, f"pa:{ref}") in pc.cards and ref not in pc.pressed:
                        pc.press((pc.window, f"pa:{ref}"), peer.APPROVE)
        for text in self.sent:
            row = self.row(text)
            if not row:
                continue
            got = sum(text in b for p in self.pcs for b in p.bodies())
            if row[1] == "held":
                self.bad.append("승인할 길이 없음")
            elif row[1] == "declined" and row[0] not in self.reasons and text not in self.reasons and not self.late(row[0]) and not self.raw_one(
                    "SELECT 1 FROM agent_message m JOIN agent a ON a.address = m.to_user || '/' || m.to_agent WHERE m.id = ? AND a.revoked_at > 0", row[0]):
                self.bad.append("거절하지 않았는데 닫힘")
            elif row[1] == "accepted" and not got and not self.taken_by_lost_pc(row) and not self.late(row[0]):
                self.bad.append("승인했는데 전달 안 됨")

    def late(self, mid):
        created, = self.raw_one("SELECT created_at FROM agent_message WHERE id = ?", mid)
        return self.net.now - created > 23 * 3600

    def taken_by_lost_pc(self, row):
        return row[3] and not self.raw_one("SELECT 1 FROM device WHERE id = ?", row[3])

    def run(self):
        for _ in range(STEPS):
            self.act()
            self.check()
        self.finish()
        threading.Thread(target=lambda: (self.net.httpd.shutdown(), self.net.httpd.server_close())).start()  # 끝나길 0.5초씩 기다리지 않음
        for pc in self.pcs:
            pc.conn.close()
        return self.bad


ACTS = [("send", 10), ("send_old", 5), ("cancel", 2), ("shared_button", 7), ("pc_turn", 22), ("pc_waits", 4), ("pc_button", 14),
        ("place_local", 8), ("place_relay", 3), ("unlink", 4), ("new_agent", 6), ("window", 7), ("restart", 3), ("clock", 4)]


@pytest.mark.parametrize("batch", range(6))
def test_rules_hold_in_any_order(batch, tmp_path, monkeypatch):
    for seed in range(batch * SEEDS // 6, (batch + 1) * SEEDS // 6):
        path = tmp_path / str(seed)
        path.mkdir()
        with monkeypatch.context() as mp:
            world = World(seed, path, mp)
            bad = world.run()
        assert not bad, f"시드 {seed}: {bad}\n" + "\n".join(world.log)
