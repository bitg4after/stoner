"""메시지 규칙 (docs/spec/relay-v1.md#지키는-규칙) 을 무작위 순서로 검사. 보내는 사람 한 명과 PC 두 대·direct 에이전트를 가진 받는 사람이 실제
relay 서버를 쓰고, 요청 하나가 끝나기 전에(Slack 을 부르는 사이, 인증 직후, 조회를 기다리는 사이, 응답 앞뒤) 다른 일이 끼어들거나 서버가
중단됨. 시드가 같으면 순서도 같음."""
import contextlib
import http.client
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
SEEDS, STEPS = [*range(300), 794, 1061, 1321, 2186, 2590], 40  # 뒤의 다섯은 드문 순서 (보호 장치를 하나씩 빼 보고 고름. 동작을 바꾸면 다시 고를 것)
LOST_COMMIT = range(3000, 3040)  # 저장은 됐는데 커밋 응답만 끊기는 일도 섞음 (다른 시드의 순서는 그대로 두려고 따로)
NO_RETRY = range(4000, 4040)     # 끝에 다시 보내지 않고 기한을 넘김
WRITES = ("agent", "agent_token", "agent_key", "agent_message", "agent_item", "item", "hold", "approval", "device", "peer_mode", "allow", "deny")
DAY = 86400
GATED = ("/v1/inbox", "/v1/agent", "/v1/approval", "/v1/rotate", "/v1/devices/revoke")  # 처리 중에 끊기면 다른 이유보다 먼저 401 인 경로
SERVER = "server"  # 토큰을 가진 쪽이 아니라 서버가 스스로 하는 쓰기 (만료 정리, 저장한 뒤의 게시)


class Crash(BaseException):
    """서버 프로세스가 그 자리에서 죽음 (except Exception 으로 잡히지 않게)."""


class Window:
    """PC 의 대화 창구 (개인 앱 slack 또는 telegram). 올라온 승인 글의 버튼을 모아 둠."""

    def __init__(self, name, pc):
        self.name, self.pc = name, pc

    def reply(self, ref, text, reply_to, footer=None, files=()):
        return "D:1"

    def send_buttons(self, ref, text, buttons):
        notice = f"{ref}:{len(self.pc.cards) + 1}"
        self.pc.cards += [(self.name, v, notice) for row in buttons for _, v in row if v.startswith("pa:")]
        return notice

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
        self.token = self.w.link(UB)
        self.device = self.w.linked(self.token)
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

    def use(self, token):
        self.token = self.relay._token = token

    def press(self, card, kind):
        if self.conn.in_transaction:
            return
        name, data, notice = card
        ref = data.partition(":")[2]
        channel = "slack" if self.window == "shared" else name
        m = Inbound(channel=channel, external_id=f"cb-{uuid.UUID(int=self.w.rnd.getrandbits(128))}", thread_ref=notice.split(":")[0], author_id=UB,
                    author_name="", text=f"{kind}:{ref}", reply_to_ext=notice, forwarded=False, private=True, callback_id="D:x")
        done = ingress.ingest(self.conn, [m], None, channel, time.time())
        if self.window != "shared" and done and done[0][1].edit:
            self.pressed.setdefault(ref, peer.APPROVE if kind == peer.APPROVE else peer.DECLINE)
        if kind == peer.BLOCK:
            self.w.mp.setattr(ingress, "lane_for", lambda *_: self.relay)
            ingress._reply_direct(self.relay if self.window == "shared" else Window(name, self), done, QUIET, self.conn)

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
        token = self._token
        r = self.w.as_token(token, lambda: super(Lane, self)._call(method, path, body, params, timeout) or {"ok": True})
        if path.endswith("/state"):
            if not self.w.quiet and self.w.rnd.random() < 0.1:  # 답이 늦게 옴 (기한이 지날 만큼)
                self.w.net.now += 73 * 3600
            self.w.judge(self.pc, path.split("/")[3], body)
            self.w.reported(self.pc.device, path.split("/")[3], body)
        self.w.interrupt("after " + path[:9])
        if self.w.fault("lost"):
            raise ChannelError("response lost")
        return r


class World:
    def __init__(self, seed, path, mp):
        self.rnd, self.mp, self.bad, self.log = random.Random(seed), mp, [], []
        self.depth, self.token, self.quiet, self.faults = 0, None, True, Counter()
        self.sent, self.old, self.reasons, self.withdrawn = {}, set(), {}, set()
        self.agents = {}            # 받는 사람의 에이전트 이름 → direct 면 토큰, 아니면 None
        self.direct = set()         # direct 로 만든 적이 있는 이름 (폐기한 것도)
        self.posts, self.kept = {}, {}  # 글 → (보낸 쪽 에이전트|None, 요청) / 저장됐다고 답한 id → 시각
        self.given = {}             # id → relay 가 본문을 건넨 (기기 또는 주소, 회차) 순서대로
        self.crashed, self.error, self.was_cut = False, "", False
        self.chose = set()          # 내 PC 에서 승인하겠다고 한 적이 있는 기기
        self.lost_commit, self.no_retry = seed in LOST_COMMIT, seed in NO_RETRY
        # 시드마다 하는 일을 일부 빼서 남은 것끼리 더 자주 겹치게 함
        self.acts = [(n, w) for n, w in ACTS if w > 8 or self.rnd.random() < 0.6]
        connect = sqlite3.connect  # 끼어드는 일은 서버 스레드에서 돎 (그동안 이 스레드는 답을 기다림)
        mp.setattr(sqlite3, "connect", lambda *a, **kw: connect(*a, **{**kw, "check_same_thread": False}))
        self.net = Net()
        mp.setattr(time, "time", lambda: self.net.now)
        mp.setattr(keychain, "get", lambda *_: None)
        relay_trust._retry_at.clear()
        self.alice = self.net.link(UA)
        self.pcs = [PC(self, n, path) for n in ("A", "B")]
        self.net.relay.db.execute("INSERT INTO conversation (user_id, channel_id) VALUES (?, 'DUBOB')", (UB,))
        mp.setattr(threading, "excepthook", lambda args: None if args.exc_type is Crash else threading.__excepthook__(args))
        self._hook()
        self._hook_relay()
        self.quiet = False

    # ----- 끼어들기

    def _hook(self):
        net, mp = self.net, self.mp
        for name in ("user_name", "post", "post_buttons"):
            real = getattr(net.slack, name)

            def slow(*args, _real=real, _name=name, **kw):
                self.interrupt("slack " + _name, 0.2)
                self.crash(0.03)
                out = _real(*args, **kw)
                self.interrupt("slack " + _name + " done")
                self.crash(0.02)
                if _name.startswith("post") and self.token is not None and self.fault("slack"):
                    raise ChannelError("slack down")
                return out
            mp.setattr(net.slack, name, slow)
        real_caller, real_body = relay_server.Handler._caller, relay_server.Handler._body

        def caller(handler):  # 인증을 통과한 바로 뒤 (본문을 읽는 사이)
            who = real_caller(handler)
            self.cut(who, handler.path)
            self.interrupt("authorized")
            return who

        def body(handler, limit):  # 본문까지 읽고 처리하기 직전
            data = real_body(handler, limit)
            if handler._who:
                self.cut(handler._who, handler.path)
            return data
        mp.setattr(relay_server.Handler, "_caller", caller)
        mp.setattr(relay_server.Handler, "_body", body)
        real_execute = net.relay.db.execute

        def execute(sql, params=()):
            table = sql.split({"INSERT": " INTO ", "DELETE": " FROM ", "UPDATE": "UPDATE "}.get(sql[:6], "\0"))[-1].split()[0]
            if table in WRITES and sql[:6] != "SELECT":
                if self.fault("write"):
                    raise sqlite3.OperationalError("disk I/O error")
                self.crash(0.004)
                # 저장한 뒤에 올린 결과를 적거나(hold) 못 올려서 되돌리는 것은 끊기 전에 받아들인 요청의 마무리
                if self.token not in (None, SERVER) and not self.linked(self.token) and not sql.startswith(
                        ("UPDATE hold", "DELETE FROM agent_message")):
                    self.bad.append(f"끊긴 토큰으로 {table} 을 바꿈")
                if table == "item" and sql.startswith("INSERT") and params[0] == UB and self.raw_one("SELECT 1 FROM approval WHERE place = 'local'"):
                    self.bad.append("PC 에서 승인하는데 공유 앱의 승인으로 배달함")
            return real_execute(sql, params)
        self.raw = real_execute
        real_tx = net.relay.db.tx

        @contextlib.contextmanager
        def tx():
            with real_tx():
                yield
            if self.lost_commit and self.fault("commit"):
                self.log.append("커밋 응답 유실")
                raise sqlite3.OperationalError("commit response lost")
        mp.setattr(net.relay.db, "tx", tx)
        mp.setattr(net.relay.db, "execute", execute)
        real_approve = peer.approve

        def approve(*args):
            if self.fault("write"):
                raise sqlite3.OperationalError("database is locked")
            return real_approve(*args)
        mp.setattr(peer, "approve", approve)
        real_deliver = peer.deliver_approved

        def deliver(*args, **kwargs):
            row = next((self.row(t) for t in self.sent if t in args[4]), None)
            if row and net.now >= self.raw_one("SELECT expires_at FROM agent_message WHERE id = ?", row[0])[0]:
                self.bad.append("기한이 지난 뒤에 전달됨")
            return real_deliver(*args, **kwargs)
        mp.setattr(peer, "deliver_approved", deliver)

    def _hook_relay(self):
        """서버를 다시 띄울 때마다 새로 생기는 것."""
        net, mp = self.net, self.mp
        for obj, name in ((net.relay, "auth"), (net.relay, "expire_holds"), (net.relay.messages, "auth"), (net.relay.messages, "expire"),
                          (net.relay.messages, "_ask_owner")):
            real = getattr(obj, name)

            def by_server(*args, _real=real, **kw):
                before, self.token = self.token, self.token and SERVER
                try:
                    return _real(*args, **kw)
                finally:
                    self.token = before
            mp.setattr(obj, name, by_server)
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
        real_finish = net.relay.messages._finish

        def finish(row, state):
            before = self.raw_one("SELECT state FROM agent_message WHERE id = ?", row["id"])[0]
            done = real_finish(row, state)
            if state == "canceled" and before == "held" and done is not False:
                self.withdrawn.add(row["id"])
            return done
        mp.setattr(net.relay.messages, "_finish", finish)

    def cut(self, who, path):
        """지금 처리 중인 요청의 토큰이 안 통하게 됨."""
        if self.quiet or self.rnd.random() > (0.3 if path.endswith("/revoke") else 0.03):
            return
        how = self.rnd.choice(["끊김", "토큰을 두 번 바꿈"]) if who.device else "토큰을 두 번 바꿈"
        self.log.append(f"{'  ' * self.depth}{how} ({path[:16]})")
        try:
            if how == "끊김":
                self.net.relay.revoke(who.user, "", who.device)
            for _ in range(2 * (how != "끊김")):
                (self.net.relay.messages if who.agent else self.net.relay).rotate(who)
            self.was_cut = path.startswith(GATED)
        except (sqlite3.OperationalError, relay_server.RelayError):
            pass

    def crash(self, chance):
        """서버가 여기서 죽음. 다른 요청이 처리되는 사이면 안 함 (그 요청도 함께 죽어야 하므로)."""
        if not self.quiet and not self.depth and self.token is not None and self.rnd.random() < chance:
            self.log.append("서버 중단")
            self.crashed = True
            raise Crash

    def server_restart(self):
        """DB 만 남기고 서버를 새로 띄움."""
        if self.depth:
            return
        old, self.crashed = self.net.relay, False
        self.net.relay = relay_server.Relay(old.db, old.slack, clock=old.clock, rates={k: () for k in relay_server.RATE_DEFAULTS})
        self.net.httpd.RequestHandlerClass.relay = self.net.relay
        self._hook_relay()

    def link(self, user):
        quiet, self.quiet = self.quiet, True
        try:
            return self.net.link(user)
        finally:
            self.quiet = quiet

    def linked(self, token):
        """지금 통하는 토큰이면 그 기기 id 또는 에이전트 주소."""
        params = (relay_server._hash(token), relay_server._hash(token), self.net.now)
        valid = "token_hash = ? OR (old_hash = ? AND old_until >= ?)"
        row = (self.raw_one(f"SELECT id FROM device WHERE {valid}", *params) or
               self.raw_one(f"SELECT user_id || '/' || name FROM agent_token WHERE {valid}", *params))
        return row and row[0]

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
        (before, self.token), who = (self.token, token), self.linked(token)
        error, was_cut, self.was_cut = "", self.was_cut, False
        try:
            r = call()
            error = "" if r else self.error
        except slack_relay.RelayError as e:
            error = e.code
            raise
        finally:
            self.token = before
            if self.crashed:
                self.server_restart()
            refused, self.was_cut = not who or self.was_cut, was_cut
            if refused and error not in ("", None, "internal", "unauthorized"):
                self.bad.append(f"끊긴 토큰의 요청을 401 이 아니라 {error} 로 거절함")
            if who and error == "unauthorized" and self.linked(token):
                self.bad.append("통하는 토큰의 요청을 401 로 거절함")
        if r and not who:
            self.bad.append("끊긴 토큰의 요청을 받아들임")
        if not self.linked(token) and r.get("items"):
            self.bad.append("끊긴 기기가 조회로 받음")
        for item in r.get("items") or []:
            info = item.get("relay") or item
            if not info.get("id"):
                continue
            given = self.given.setdefault(info["id"], [])
            if not self.addressed(info, who):
                self.bad.append("받을 사람·기기·주소가 아닌 곳에 건넴")
            if not info.get("local"):
                if self.raw_one("SELECT state FROM agent_message WHERE id = ?", info["id"])[0] not in ("accepted", "working", "completed", "failed"):
                    self.bad.append("승인되지 않은 글을 건넴")
                if given and given[-1][0] != who:
                    self.bad.append("공유 앱에서 승인한 글이 두 곳에 감")
            given.append((who, info.get("round")))
        return r

    def addressed(self, info, who):
        """보낸 요청에 적은 받는 쪽이 맞는지 (relay 가 적은 받는 쪽은 보지 않음)."""
        body = next((b for _, b in self.posts.values() if b["id"] == info["id"]), {"to": UB})  # 없으면 /v1/send
        agent = body.get("to_agent")
        if agent in self.direct:
            return who == f"{body['to']}/{agent}"
        if info.get("local") and who not in self.chose:
            return False
        return self.raw_one("SELECT user_id FROM device WHERE id = ?", who) in ((body["to"],), None)  # None: 답이 오는 사이 끊김

    def http(self, token, method, path, body=None):
        if token == self.alice and not self.linked(token):
            token = self.alice = self.link(UA)

        def call():
            try:
                status, r = self.net.http(method, path, token, body)
            except (OSError, http.client.HTTPException):
                status, r = 0, {}
            self.error = r.get("error") if status != 200 else ""
            return r if status == 200 else {}
        return self.as_token(token, call)

    # ----- 하는 일

    def act(self, where=""):
        name = self.rnd.choices([n for n, _ in self.acts], [w for _, w in self.acts])[0]
        self.log.append(f"{'  ' * self.depth}{name}{f' ({where})' if where else ''}")
        getattr(self, name)()

    def new_text(self):
        return f"글{len(self.sent):03d}끝"

    def token_of(self, agent):
        return self.agents.get(agent) if agent else self.alice

    def send(self):
        """보내는 사람 → 받는 사람(또는 그 에이전트), 가끔은 direct 에이전트 → 보내는 사람."""
        text, direct = self.new_text(), [n for n, t in self.agents.items() if t]
        sender = self.rnd.choice(direct) if direct and self.rnd.random() < 0.25 else None
        body = {"id": str(uuid.UUID(int=self.rnd.getrandbits(128))), "to": UA if sender else UB, "kind": "task", "text": text}
        if self.agents and not sender and self.rnd.random() < 0.6:
            body["to_agent"] = self.rnd.choice(list(self.agents))
        self.sent[text], self.posts[text] = body["id"], (sender, body)
        if self.rnd.random() < 0.7 and self.policy_now() != ("blacklist", (), ()):
            self.policy({"mode": "blacklist", "allow_remove": [UA], "deny_remove": [UA]})
        self.post(text)

    def post(self, text):
        sender, body = self.posts[text]
        if (token := self.token_of(sender)) and self.http(token, "POST", "/v1/messages", body):
            self.kept.setdefault(body["id"], self.net.now)

    def resend(self):
        """답을 못 받은 쪽이 같은 요청을 다시 보냄."""
        if self.posts:
            self.post(self.rnd.choice(list(self.posts)[-2:]))

    def send_old(self):
        text = self.new_text()
        self.sent[text] = None
        self.old.add(text)
        ext = self.http(self.alice, "POST", "/v1/send", {"to": UB, "text": text}).get("external_id", "")
        if ext.startswith("m:"):  # PC 에서 승인할 글로 저장함 → 사라지면 안 됨
            self.sent[text] = ext[2:]
            self.kept[ext[2:]] = self.net.now

    def cancel(self):
        if self.posts:
            sender, body = self.rnd.choice(list(self.posts.values()))
            if token := self.token_of(sender):
                self.http(token, "POST", f"/v1/messages/{body['id']}/state", {"state": "canceled"})

    def report(self):
        """본문을 받은 적이 있는 글의 작업 상태를 아무 PC·에이전트나, 받았던 아무 회차로 알림. 여러 번 건넨 글을 먼저 고름."""
        known = [(mid, round_) for mid, given in self.given.items() for _, round_ in given]
        moved = [(mid, round_) for mid, round_ in known if round_ != self.given[mid][-1][1]]
        tokens = [pc.token for pc in self.pcs] * 2 + [self.alice] + [t for t in self.agents.values() if t]
        if not known:
            return
        (mid, round_), token = self.rnd.choice(moved if moved and self.rnd.random() < 0.7 else known[-8:]), self.rnd.choice(tokens)
        if (row := self.raw_one("SELECT state FROM agent_message WHERE id = ?", mid)) and row[0] != "held":
            who, body = self.linked(token), {"state": self.rnd.choice(["working", "completed", "failed", "declined"]), "round": round_}
            ok = self.http(token, "POST", f"/v1/messages/{mid}/state", body)
            if ok or self.error in ("wrong_device", "wrong_round"):
                self.reported(who, mid, body, bool(ok))

    def reported(self, who, mid, body, ok=True):
        """받아들인 상태 보고는 relay 가 그 글을 마지막으로 건넨 곳에서, 그 회차로 온 것이어야 하고, 그런 보고를 거절하면 안 됨."""
        row = self.raw_one("SELECT place, device, round FROM agent_message WHERE id = ?", mid)
        last = self.given.get(mid, [(None, None)])[-1]
        right = row and last[0] == who and (row[0] == "relay" or last[1] == body["round"])
        if ok and row and not right:
            self.bad.append("받은 기기·회차가 아닌 상태 보고가 통함")
        elif ok and body["state"] == "declined":
            self.reasons.setdefault(mid, "declined")
        elif not ok and right and row[1] == who and body["round"] in (None, row[2]):  # 옮겼는데 아직 안 가져간 글이면 거절이 맞음
            self.bad.append("받은 기기의 상태 보고를 거절함")

    def policy_now(self):
        lists = (tuple(self.raw(f"SELECT {c} FROM {t} WHERE user_id = ?", (UB,)).fetchall()) for t, c in (("allow", "allowed_user"), ("deny", "denied_user")))
        return ((self.raw_one("SELECT mode FROM peer_mode WHERE user_id = ?", UB) or ("blacklist",))[0], *lists)

    def policy(self, change=None):
        before, n = self.policy_now(), len(self.log)
        ok = self.http(self.rnd.choice(self.pcs).token, "POST", "/v1/peer", change or self.rnd.choice(
            [{"deny_add": [UA], "allow_remove": [UA]}, {"mode": "whitelist", "allow_add": [UA], "deny_remove": [UA]}]))
        if not ok and len(self.log) in (n, n + 1) and self.log[n:] in ([], ["서버 중단"]) and self.policy_now() != before:
            self.bad.append("받는 사람 정책이 반만 바뀜")

    def shared_button(self):
        """공유 앱에 올라온 승인 버튼 가운데 하나 (이미 처리된 것도)."""
        buttons = [v for _, _, values in self.net.slack.posts for v in values if v.startswith(("pm:", "pq:"))]
        if buttons:
            self.press_shared(self.rnd.choice(buttons[-9:]))

    def press_shared(self, value, final=False):
        kind, hold, _ = value.split(":")
        choice = "a" if final else self.rnd.choice("aaaaaaarrb")
        if kind == "pm":
            row = self.raw_one("SELECT id, state, place, to_user FROM agent_message WHERE hold_id = ?", hold)
            if row and row[1:3] == ("held", "relay") and choice != "a":
                self.reasons.setdefault(row[0], "declined")
        else:
            row = self.raw_one("SELECT data FROM hold WHERE id = ?", hold)
            if row and choice != "a":
                self.reasons.setdefault(json.loads(row[0])["text"], "declined")
        try:
            (self.net.relay.messages.answer(row[3] if row else UB, hold, choice) if kind == "pm"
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
            pc.press(self.rnd.choice(pc.cards[-6:]), self.rnd.choice([peer.APPROVE] * 6 + [peer.DECLINE] * 3 + [peer.BLOCK]))

    def place_local(self):
        pc = self.rnd.choice(self.pcs)
        if pc.window != "shared":
            self.chose.add(pc.device)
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
        try:
            self.net.relay.revoke(UB, "", pc.device) if pc.alive() else pc.link()
        except (sqlite3.OperationalError, relay_server.RelayError):
            pass

    def revoke_api(self):
        """PC 가 자기나 다른 PC 의 연결을 끊음."""
        me, other = self.rnd.choice(self.pcs), self.rnd.choice(self.pcs)
        self.http(me.token, "POST", "/v1/devices/revoke", self.rnd.choice([{"id": other.device}, {"all_others": True}]))

    def rotate(self):
        """토큰 교체. 답을 못 받으면 옛 토큰을 계속 쓰다가 유예가 지나면 끊김."""
        who = self.rnd.choice(self.pcs + ["alice"] + [n for n, t in self.agents.items() if t])
        token = who.token if isinstance(who, PC) else self.token_of(None if who == "alice" else who)
        new = self.http(token, "POST", "/v1/rotate", {}).get("token")
        if new and self.rnd.random() < 0.8:
            if isinstance(who, PC):
                who.use(new)
            elif who == "alice":
                self.alice = new
            else:
                self.agents[who] = new

    def new_agent(self):
        """받는 사람의 에이전트 주소. 셋째부터는 앞에 만든 주소를 폐기함."""
        pc, kind, name = self.rnd.choice(self.pcs), self.rnd.choice(["direct", "stoner"]), f"a{len(self.log)}"
        if len(self.agents) > 1 or (self.agents and self.rnd.random() < 0.4):
            old = self.rnd.choice(list(self.agents))
            if self.http(pc.token, "POST", "/v1/agents/revoke", {"name": old}):
                self.agents.pop(old, None)
        if r := self.http(pc.token, "POST", "/v1/agents", {"name": name, "kind": kind}):
            self.agents[name] = r.get("token")
            if kind == "direct":
                self.direct.add(name)

    def others_turn(self):
        """direct 에이전트와 보내는 사람의 PC 가 자기 대기열을 읽음."""
        for name, token in list(self.agents.items()):
            if token:
                self.http(token, "GET", "/v1/agent/inbox")
        self.http(self.alice, "GET", "/v1/inbox")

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
        self.net.now += self.rnd.choice([1, 400, 3600, 23 * 3600, 25 * 3600, 71 * 3600, 73 * 3600])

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
            if text in self.old and not row and self.sent[text] not in self.kept:  # /v1/send 를 공유 앱에서 승인: 연결된 PC 모두가 받는 기존 규칙
                assert max(delivered["A", text], delivered["B", text]) <= 1
                continue
            if delivered[text] > 1:
                self.flag(text, f"두 번 전달됨 ({'옛 경로' if text in self.old else '새 경로'})")
            if not row:
                if self.net.now - self.kept.get(self.sent[text], 0) < 90 * DAY:
                    self.flag(text, "저장됐다고 답한 글이 사라짐")
                continue
            created, decided, fetched, direct = self.raw_one(
                "SELECT created_at, decided_at, fetched_at, to_direct OR to_user <> ? FROM agent_message WHERE id = ?", UB, row[0])
            if row[1] in ("accepted", "working", "completed") and decided - created > (3 * DAY if row[2] == "local" and fetched else DAY):
                self.flag(text, "기한이 지난 뒤에 승인됨")
            if direct and delivered[text]:
                self.flag(text, "PC 로 올 글이 아님")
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
        """방해를 멈추고 PC 를 되살린 뒤, 아직 정해지지 않은 글은 모두 승인할 수 있고 한 번만 전달되어야 함.
        답을 못 받은 쪽은 같은 요청을 다시 보냄."""
        self.quiet = True
        for pc in self.pcs:
            relay_trust._retry_at.clear()
            if not pc.alive():
                pc.link()
            if pc.window == "shared":
                pc.setup("telegram")
        self.policy({"mode": "blacklist", "allow_remove": [UA], "deny_remove": [UA]})
        self.http(self.alice, "POST", "/v1/peer", {"deny_remove": [UB]})
        for text in self.posts:
            self.post(text)
        mine = {pc.device for pc in self.pcs}
        for _ in range(5):  # 공유 앱에서 누른 글이 PC 로 넘어가면 거기서 한 번 더 누름
            self.net.now += 1
            for pc in self.pcs:
                relay_trust._retry_at.clear()
                pc.turn()
            self.others_turn()
            if any(d not in mine for d, in self.raw("SELECT device FROM agent_message WHERE state = 'held' AND place = 'local'").fetchall()):
                pc = self.rnd.choice(self.pcs)
                self.chose.add(pc.device)
                assert self.http(pc.token, "POST", "/v1/approval", {"place": "local"})
                with pc.conn:
                    store.set_setting(pc.conn, relay_trust.APPROVAL, "local")
            on_slack = {v for _, _, values in self.net.slack.posts for v in values}
            for hold, in self.raw("SELECT hold_id FROM agent_message WHERE state = 'held' AND place = 'relay'").fetchall():
                if f"pm:{hold}:a" in on_slack:
                    self.press_shared(f"pm:{hold}:a", final=True)
            for pc in self.pcs:
                for ref, in pc.conn.execute("SELECT external_id FROM inbound WHERE peer = 1 AND status = 'held'").fetchall():
                    card = next((c for c in reversed(pc.cards) if c[:2] == (pc.window, f"pa:{ref}")), None)
                    if card and ref not in pc.pressed:
                        pc.press(card, peer.APPROVE)
        for text in self.sent:
            row = self.row(text)
            if not row:
                continue
            direct = self.raw_one("SELECT to_direct OR to_user <> ? FROM agent_message WHERE id = ?", UB, row[0])[0]
            got = bool(self.given.get(row[0])) if direct else sum(text in b for p in self.pcs for b in p.bodies())
            if row[1] == "held":
                if text in self.old or self.linked(self.token_of(self.posts[text][0]) or ""):  # 보낸 쪽 토큰이 끊겨 다시 못 보내면 24시간 뒤 닫힘
                    self.bad.append("승인할 길이 없음")
            elif row[1] == "declined" and not {row[0], text} & set(self.reasons) and not any(
                    ref.startswith(f"m:{row[0]}") and kind == peer.DECLINE for p in self.pcs for ref, kind in p.pressed.items()) and not self.expired(row[0]) and not self.raw_one(
                    "SELECT 1 FROM agent_message m JOIN agent a ON a.address = m.to_user || '/' || m.to_agent WHERE m.id = ? AND a.revoked_at > 0", row[0]):
                self.bad.append("거절하지 않았는데 닫힘")
            elif row[1] == "accepted" and not got and (row[3] or self.reader(row[0])) in mine | {self.linked(self.alice), *map(self.linked, filter(
                    None, self.agents.values()))} and self.net.now < self.keeps_until(row[0]):
                self.bad.append("승인했는데 전달 안 됨")
        self.check()

    def finish_silent(self):
        """아무도 답하지 않고 보낸 쪽도 다시 보내지 않은 채 기한이 지남 → 모두 닫히고 보낸 사람마다 알림이 한 번 감."""
        self.quiet = True
        waiting = self.raw("SELECT id, from_trust, from_user FROM agent_message WHERE state = 'held'").fetchall()
        old = [json.loads(d)["text"] for d, in self.raw("SELECT data FROM hold").fetchall()]
        self.net.now += 3 * DAY + 1
        seen = len(self.net.slack.posts)
        self.http(self.alice, "GET", "/v1/inbox")
        told = [(channel, text) for channel, text, _ in self.net.slack.posts[seen:]]
        for mid, trust, sender in waiting:
            if self.raw_one("SELECT state FROM agent_message WHERE id = ?", mid) != ("declined",):
                self.bad.append("기한이 지났는데 안 닫힘")
            if sum(c == f"D{sender}" and mid[:8] in t and "받지 않음" in t for c, t in told) != (trust != "agent"):
                self.bad.append("만료를 보낸 사람에게 한 번 알리지 않음")
        if self.raw_one("SELECT 1 FROM hold") or any(sum(c == f"D{UA}" and text in t for c, t in told) != 1 for text in old):
            self.bad.append("/v1/send 만료를 닫고 한 번 알리지 않음")
        self.check()

    def keeps_until(self, mid):
        """승인된 글을 받을 수 있는 기한: 공유 앱에서 승인했으면 대기열에 24시간, PC 에서 승인했으면 글의 기한(3일)까지."""
        decided, expires, place = self.raw_one("SELECT decided_at, expires_at, place FROM agent_message WHERE id = ?", mid)
        return expires if place == "local" else decided + DAY

    def reader(self, mid):
        """아직 아무도 안 가져간 글을 읽을 수 있는 곳 하나."""
        user, agent, direct = self.raw_one("SELECT to_user, to_agent, to_direct FROM agent_message WHERE id = ?", mid)
        return f"{user}/{agent}" if direct else self.pcs[0].device if user == UB else self.linked(self.alice)

    def expired(self, mid):
        """승인 없이 닫힌 때가 기한 뒤인지: 24시간, PC 가 가져가 거기서 승인하는 글은 3일."""
        created, decided, place, fetched = self.raw_one("SELECT created_at, decided_at, place, fetched_at FROM agent_message WHERE id = ?", mid)
        return decided - created > (3 * DAY if place == "local" and fetched else DAY)

    def run(self):
        for _ in range(STEPS):
            self.act()
            self.check()
        self.finish_silent() if self.no_retry else self.finish()
        threading.Thread(target=lambda: (self.net.httpd.shutdown(), self.net.httpd.server_close())).start()  # 끝나길 0.5초씩 기다리지 않음
        for pc in self.pcs:
            pc.conn.close()
        return self.bad


ACTS = [("send", 11), ("send_old", 4), ("resend", 3), ("cancel", 2), ("shared_button", 9), ("pc_turn", 22), ("pc_waits", 4), ("pc_button", 14),
        ("report", 7), ("others_turn", 4), ("place_local", 8), ("place_relay", 3), ("unlink", 4), ("revoke_api", 4), ("rotate", 4), ("policy", 2),
        ("new_agent", 5), ("window", 6), ("restart", 3), ("server_restart", 2), ("clock", 4)]


@pytest.mark.parametrize("batch", range(6))
def test_rules_hold_in_any_order(batch, tmp_path, monkeypatch):
    for seed in [*SEEDS, *LOST_COMMIT, *NO_RETRY][batch::6]:
        path = tmp_path / str(seed)
        path.mkdir()
        with monkeypatch.context() as mp:
            world = World(seed, path, mp)
            bad = world.run()
        assert not bad, f"시드 {seed}: {bad}\n" + "\n".join(world.log)
