"""에이전트 주소·메시지·공개키·승인 위치 (규격: docs/spec/relay-v1.md#에이전트-메시지).

기존 사람 간 메시지(/v1/send)와 표를 섞지 않음: 에이전트 토큰을 device 에 넣으면 서버를 옛 버전으로 되돌렸을 때 전체 권한 토큰으로
통하고, 보류를 hold 에 넣으면 옛 서버가 모르는 필드에서 멈춤. stoner 로 가는 것만 승인 뒤(또는 승인 위치가 local 이면 바로) item 에 넣음.
서명은 확인하지 않고 그대로 나름 (표준 라이브러리에 Ed25519 가 없고, relay 가 확인해 줘도 받는 쪽은 그것을 믿지 않음)."""
import base64
import contextlib
import hashlib
import json
import re
import secrets
import uuid
from dataclasses import dataclass

from stoner.channels import ChannelError, Inbound, literal

NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
ID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
KEY_ID_RE = re.compile(r"[a-z2-7]{26}")
BUTTON = re.compile(r"pm:([0-9a-f]{16}):([arb])")
KINDS = ("question", "task", "reply")
AGENT_KINDS = ("stoner", "direct")
PLACES = ("relay", "local")
FINAL = ("completed", "failed", "declined", "canceled")
ORDER = ("held", "accepted", "working")  # 끝나지 않은 상태의 순서 (뒤로 못 감)
AGENTS_MAX = 10              # 사람당 에이전트
NAME_COOLDOWN = 90 * 86400   # 폐기한 이름을 다시 못 쓰는 기간 (옛 주소로 온 말이 새 에이전트에게 가지 않게)
KEEP = 90 * 86400            # 메시지 상태·감사 기록 보관
MESSAGE_TTL = 3 * 86400
HOPS_MAX = 8                 # 답장 줄기 길이. 에이전트끼리 끝없이 주고받지 않게
TEXT_MAX = 4000              # /v1/send 와 같음
LIVE_TOKEN = "(token_hash = ? OR (old_hash = ? AND old_until >= ?))"  # device·agent_token: 지금 토큰, 또는 유예가 안 끝난 바로 앞 토큰
MOVED = "↪ 승인 위치가 내 PC 로 바뀜 → 그 PC 에 새로 뜨는 승인 글에서 처리"
ROW = ("id", "digest", "from_user", "from_agent", "from_trust", "to_user", "to_agent", "to_direct", "kind", "context_id",
       "reply_to", "auto", "hops", "state", "place", "device", "round", "hold_id", "button_ext", "data", "created_at", "decided_at",
       "fetched_at", "expires_at")


@dataclass(frozen=True)
class Caller:
    """토큰으로 확인한 부른 쪽. agent 가 있으면 에이전트 토큰, 없으면 기기 토큰(device). token 은 인증한 토큰의 해시.
    토큰이 없으면 Slack 에서 확인한 사람(버튼) — 토큰으로 하는 일(Messages.acting)은 못 함."""
    user: str
    agent: str | None = None
    device: str | None = None
    token: str | None = None


def address(user: str, agent: str | None) -> str:
    return f"{user}/{agent}" if agent else user


def unb64(value, size: int | None = None) -> bytes:
    """base64url (패딩 없어도 됨). 모양이나 길이가 틀리면 ValueError."""
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", value):
        raise ValueError("base64url")
    raw = base64.urlsafe_b64decode(value.rstrip("=") + "=" * (-len(value.rstrip("=")) % 4))
    if size is not None and len(raw) != size:
        raise ValueError(f"{size} bytes")
    return raw


def device_key(user: str, device: str) -> str:
    """item.user_id 자리에 넣는 값: 이 사람의 이 기기만 받을 항목. 옛 서버는 user_id 로만 찾으므로 되돌려도 다른 기기에 안 나감."""
    return f"{user}#{device}"


class Messages:
    def __init__(self, relay):
        from stoner.relay import server
        self.r, self.db, self.s = relay, relay.db, server
        self._asking: set[str] = set()  # 지금 공유 앱에 승인 글을 올리는 중인 메시지 (서버가 다시 뜨면 비어 있음 → 이어서 올림)

    def _error(self, status: int, code: str, message: str = ""):
        return self.s.RelayError(status, code, message)

    # ---------- 에이전트 ----------

    def auth(self, token: str | None) -> tuple[str, str] | None:
        """에이전트 토큰 → (user_id, 이름). 오래 안 쓴 토큰·막힌 계정은 기기 토큰과 같은 규칙."""
        if not token or not token.startswith(self.s.TOKEN_PREFIX):
            return None
        h, now = self.s._hash(token), self.r.clock()
        with self.r.lock:
            self.db.execute("DELETE FROM agent_token WHERE COALESCE(last_seen, created_at) < ?", (now - self.r.device_ttl,))
            row = self.db.execute(f"SELECT token_hash, user_id, name FROM agent_token WHERE {LIVE_TOKEN}", (h, h, now)).fetchone()
            if not row:
                return None
            self.db.execute("UPDATE agent_token SET last_seen = ? WHERE token_hash = ?", (now, row[0]))
        return None if self.r.account_blocked(row[1]) else (row[1], row[2])

    def _agent(self, user: str, name: str) -> tuple[str, bool] | None:
        """등록된 에이전트 → (이름, direct 인지). lock 안에서."""
        row = self.db.execute("SELECT name, kind FROM agent WHERE address = ? AND revoked_at IS NULL", (address(user, name),)).fetchone()
        return (row[0], row[1] == "direct") if row else None

    @contextlib.contextmanager
    def acting(self, who: Caller | None):
        """메시지·에이전트·키·승인 위치·기기·받는 사람 정책을 바꾸는 요청의 입구: 잠금과 tx 를 잡고, 인증한 토큰이 그사이 안 통하게 됐으면 401.
        None 은 Slack 에서 확인한 본인(버튼). 안에서 Slack 을 부르지 말 것."""
        with self.r.cond, self.db.tx():
            if who:
                self.connected(who)
            yield

    def connected(self, who: Caller) -> None:
        """처음 인증한 바로 그 토큰이 지금도 통하는지: 끊거나 폐기했거나, 교체한 뒤 유예가 지났으면 401. lock 안에서."""
        table = "agent_token" if who.agent else "device"
        if not self.db.execute(f"SELECT 1 FROM {table} WHERE user_id = ? AND {LIVE_TOKEN}",
                               (who.user, who.token, who.token, self.r.clock())).fetchone():
            raise self._error(401, "unauthorized", "the token was revoked")

    def _linked(self, user: str, device: str | None) -> bool:
        return self.db.execute("SELECT 1 FROM device WHERE user_id = ? AND id = ?", (user, device)).fetchone() is not None

    def agents(self, who: Caller, user: str | None) -> dict:
        """내 것은 전부, 남의 것은 그 사람에게 보낼 수 있을 때만 이름·설명 (막혔으면 빈 목록 — 막혔는지 드러내지 않음)."""
        target = user or who.user
        if target != who.user and not self.r.may_send(who.user, target):
            return {"agents": []}
        with self.r.lock:
            rows = self.db.execute("SELECT name, kind, description, created_at FROM agent "
                                   "WHERE user_id = ? AND revoked_at IS NULL ORDER BY name", (target,)).fetchall()
        mine = target == who.user
        return {"agents": [{"name": n, "description": d or "", **({"kind": k, "created_at": c} if mine else {})}
                           for n, k, d, c in rows]}

    def add_agent(self, who: Caller, name, kind, description) -> dict:
        user, kind = who.user, kind or "stoner"
        if not isinstance(name, str) or not NAME_RE.fullmatch(name) or kind not in AGENT_KINDS:
            raise self._error(400, "bad_request", "name [a-z0-9-] up to 32, kind stoner | direct")
        now, addr = self.r.clock(), address(user, name)
        with self.acting(who):
            row = self.db.execute("SELECT revoked_at FROM agent WHERE address = ?", (addr,)).fetchone()
            if row and row[0] is None:
                raise self._error(409, "name_taken", "agent name already registered")
            if row and now - row[0] < NAME_COOLDOWN:
                raise self._error(409, "name_reserved", "a revoked agent name cannot be reused for 90 days")
            n = self.db.execute("SELECT COUNT(*) FROM agent WHERE user_id = ? AND revoked_at IS NULL", (user,)).fetchone()[0]
            if n >= AGENTS_MAX:
                raise self._error(409, "too_many_agents", f"up to {AGENTS_MAX} agents")
            self.db.execute("DELETE FROM agent WHERE address = ?", (addr,))
            self.db.execute("INSERT INTO agent (address, user_id, name, kind, description, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                            (addr, user, name, kind, str(description or "")[:200], now))
            out = {"name": name, "kind": kind}
            if kind == "direct":
                out["token"] = self.s.TOKEN_PREFIX + secrets.token_urlsafe(32)
                self.db.execute("INSERT INTO agent_token (token_hash, user_id, name, created_at) VALUES (?, ?, ?, ?)",
                                (self.s._hash(out["token"]), user, name, now))
        if kind == "direct":  # 토큰이 새로 생김 → 주인이 모르는 사이에 만든 것이면 알 수 있게
            self._dm(user, f"🤖 새 에이전트 등록: {name} — 이 이름으로 메시지를 주고받는 토큰을 발급함\n"
                           f"내가 한 게 아니면 `stoner peer agent revoke {name}` 로 폐기하고 연결된 기기를 확인할 것")
        return out

    def revoke_agent(self, who: Caller, name) -> dict:
        with self.acting(who):
            if not isinstance(name, str) or not self._agent(who.user, name):
                raise self._error(404, "agent_unknown", "no agent of this user by that name")
            self._forget(who.user, name)
            self.r.cond.notify_all()
        return {"revoked": 1}

    def _forget(self, user: str, name: str) -> None:
        """폐기: 토큰·키·대기열을 지우고 안 끝난 배달을 닫음. lock·tx 안에서."""
        addr, now = address(user, name), self.r.clock()
        self.db.execute("UPDATE agent SET revoked_at = ? WHERE address = ?", (now, addr))
        self.db.execute("DELETE FROM agent_token WHERE user_id = ? AND name = ?", (user, name))
        self.db.execute("DELETE FROM agent_key WHERE address = ?", (addr,))
        self.db.execute("DELETE FROM agent_item WHERE address = ?", (addr,))
        for state, was in (("declined", "state = 'held'"), ("failed", "state = 'accepted' AND fetched_at IS NULL")):
            for row in self._rows(f"to_user = ? AND to_agent = ? AND {was}", (user, name)):
                self._finish(row, state)

    def drop_user(self, user: str) -> None:
        """막힌 계정: 에이전트를 모두 폐기하고, 그 사람이 주고받던 보류 메시지를 닫음. lock·tx 안에서."""
        for (name,) in self.db.execute("SELECT name FROM agent WHERE user_id = ? AND revoked_at IS NULL", (user,)).fetchall():
            self._forget(user, name)
        for row in self._rows("state = 'held' AND (to_user = ? OR from_user = ?)", (user, user)):
            self._finish(row, "declined")

    def rotate(self, who: Caller) -> dict:
        token = self.s.TOKEN_PREFIX + secrets.token_urlsafe(32)
        with self.acting(who):
            self.db.execute("UPDATE agent_token SET old_hash = token_hash, old_until = ?, token_hash = ? "
                            "WHERE user_id = ? AND name = ?",
                            (self.r.clock() + self.r.rotate_grace, self.s._hash(token), who.user, who.agent))
        return {"token": token}

    # ---------- 공개키 ----------

    def put_key(self, who: Caller, sign, seal) -> dict:
        try:  # 한 모양(패딩 없음)으로 저장 — 받는 쪽이 어떤 base64url 을 읽는지에 기대지 않게
            sign, seal = (base64.urlsafe_b64encode(unb64(k, 32)).decode().rstrip("=") for k in (sign, seal))
        except ValueError:
            raise self._error(400, "bad_request", "sign and seal: base64url of 32 bytes") from None
        addr = address(who.user, who.agent)
        with self.acting(who):
            self.db.execute("INSERT INTO agent_key (address, sign_pub, seal_pub, created_at) VALUES (?, ?, ?, ?) "
                            "ON CONFLICT(address) DO UPDATE SET sign_pub = excluded.sign_pub, seal_pub = excluded.seal_pub, "
                            "created_at = excluded.created_at", (addr, sign, seal, self.r.clock()))
        self._audit("key", who)
        return {}

    def get_key(self, who: Caller, user: str | None, agent: str | None) -> dict:
        """주고받을 수 있는 상대의 공개키. 없거나 볼 수 없으면 같은 404."""
        user = user or who.user
        with self.r.lock:
            row = self.db.execute("SELECT sign_pub, seal_pub, created_at FROM agent_key WHERE address = ?",
                                  (address(user, agent),)).fetchone()
            met = self.db.execute("SELECT 1 FROM agent_message WHERE from_user = ? AND to_user = ? LIMIT 1",
                                  (user, who.user)).fetchone()
        if not row or not (user == who.user or met or self.r.may_send(who.user, user)):
            raise self._error(404, "key_unknown", "no key for that address")
        return {"user_id": user, "agent": agent or None, "sign": row[0], "seal": row[1], "created_at": row[2]}

    # ---------- 승인 위치 ----------

    def approval(self, who: Caller, place) -> dict:
        """받은 요청을 어디서 승인할지. local 이면 이 기기로만 넘기고 relay 는 Slack 에 본문·버튼을 올리지 않음.
        이미 온 local 메시지는 정해진 기기에 묶여 있음: 다른 기기에서 local 을 고르면 그 기기로 옮기고(옛 기기의 승인은 거절됨),
        relay 로 바꾸면 그대로 둠 (이미 local 로 받은 글을 Slack 에 올리지 않게)."""
        if place is not None:
            if place not in PLACES:
                raise self._error(400, "bad_request", "place: relay | local")
            self.expire()
            waiting = "to_user = ? AND state = 'held' AND place = 'local' AND COALESCE(device, '') <> ?"
            with self.r.lock:
                names = {r["from_user"]: "" for r in self._rows(waiting, (who.user, who.device))} if place == "local" else {}
            for user in names:
                names[user] = self.r.slack.user_name(user)
            with self.acting(who):
                for row in self._rows(waiting, (who.user, who.device)) if place == "local" else []:  # 이름을 찾는 사이에 온 것도
                    if not self.db.execute("UPDATE agent_message SET device = ?, round = ? WHERE id = ? AND state = 'held' AND round = ?",
                                           (who.device, row["round"] + 1, row["id"], row["round"])).rowcount:
                        continue
                    self._drop_copies(row)
                    row["device"], row["round"] = who.device, row["round"] + 1
                    self._deliver(row, names.get(row["from_user"]) or row["from_user"])
                self.r.cond.notify_all()
                self.db.execute("INSERT INTO approval (user_id, place, device) VALUES (?, ?, ?) ON CONFLICT(user_id) "
                                "DO UPDATE SET place = excluded.place, device = excluded.device", (who.user, place, who.device))
        with self.r.lock:
            place, device = self._place(who.user)
        return {"place": place, "device": device, "current": device == who.device}

    def _place(self, user: str) -> tuple[str, str | None]:
        """(승인 위치, 받을 기기). 받을 기기가 끊겼으면 None — 승인 위치는 local 그대로 (relay 판정으로 낮추지 않음). lock 안에서."""
        row = self.db.execute("SELECT place, device FROM approval WHERE user_id = ?", (user,)).fetchone()
        if not row or row[0] != "local":
            return "relay", None
        return "local", row[1] if self._linked(user, row[1]) else None

    def claim(self, item: dict, device: str) -> bool:
        """/v1/inbox 항목을 이 기기에 줄지: 그사이 거둬졌거나 만료됐거나 다른 기기로 옮긴 메시지는 안 줌.
        공유 앱에서 승인한 메시지는 처음 가져가는 기기의 것이 됨 (기기가 여럿이어도 한 번만 전달되게). lock 안에서."""
        info = item.get("relay") or {}
        if not info.get("id"):
            return True
        row = self.db.execute("SELECT state, to_user, device, round FROM agent_message WHERE id = ?", (info["id"],)).fetchone()
        if row and info.get("local"):
            return row[0] == "held" and info.get("round") == row[3] and self._linked(row[1], row[2])
        if not row or row[0] not in ("accepted", "working", "completed"):
            return False
        return row[2] == device or (row[2] is None and self.db.execute(
            "UPDATE agent_message SET device = ? WHERE id = ? AND device IS NULL", (device, info["id"])).rowcount > 0)

    # ---------- 보내기 ----------

    def _parse(self, who: Caller, d: dict) -> dict:
        """요청 → 메시지 값. 서명한 글(payload)은 안쪽 값을 쓰고, 바깥 값·토큰과 다르면 400."""
        def bad(why):
            return self._error(400, "bad_request", why)
        signed = d.get("payload") is not None
        body = d
        if signed:
            try:
                body = json.loads(unb64(d["payload"]))
                unb64(d.get("sig"), 64)
                if not isinstance(body, dict) or not KEY_ID_RE.fullmatch(str(d.get("key"))):
                    raise ValueError
            except ValueError:
                raise bad("payload (base64url JSON), key and sig required") from None
        agent = who.agent or body.get("from_agent") or None
        m = {"id": d.get("id"), "to": d.get("to"), "to_agent": d.get("to_agent") or None, "reply_to": d.get("reply_to") or None,
             "from_agent": agent, "kind": body.get("kind"), "text": body.get("text"), "context_id": body.get("context_id") or None,
             # 사람이 확인하지 않고 나간 글: 에이전트 토큰은 모두, 기기는 스스로 밝힌 것
             "auto": bool(who.agent) or body.get("auto") is True}
        if signed and any((body.get(k) or None) != v for k, v in
                          (("id", m["id"]), ("to", m["to"]), ("to_agent", m["to_agent"]), ("reply_to", m["reply_to"]),
                           ("from", who.user), ("from_agent", agent))):
            raise self._error(400, "payload_mismatch", "payload does not match the request or the token")
        if not isinstance(m["id"], str) or not ID_RE.fullmatch(m["id"]):
            raise bad("id: a lowercase UUID")
        if not isinstance(m["to"], str) or not self.s.USER_ID_RE.fullmatch(m["to"]):
            raise bad("to: a Slack user ID")
        if m["kind"] not in KINDS:
            raise bad(f"kind: {' | '.join(KINDS)}")
        if signed and "sealed" in body:
            if m["text"] is not None or not isinstance(body["sealed"], str) or not 0 < len(body["sealed"]) <= 36000:
                raise bad("expected a sealed body without plaintext")
            m["text"], m["sealed"] = "[sealed]", True
        if not isinstance(m["text"], str) or not m["text"].strip() or len(m["text"]) > TEXT_MAX:
            raise bad(f"text required, up to {TEXT_MAX} characters")
        if any(m[k] is not None and not (isinstance(m[k], str) and NAME_RE.fullmatch(m[k])) for k in ("to_agent", "from_agent")):
            raise bad("agent name: [a-z0-9-] up to 32")
        if m["reply_to"] is not None and not (isinstance(m["reply_to"], str) and ID_RE.fullmatch(m["reply_to"])):
            raise bad("reply_to: a message id")
        if m["context_id"] is not None and not (isinstance(m["context_id"], str) and len(m["context_id"]) <= 64):
            raise bad("context_id: up to 64 characters")
        if signed:
            m["envelope"] = {k: d[k] for k in ("payload", "key", "sig")}
        return m

    def _row(self, where: str, params: tuple) -> dict | None:
        row = self.db.execute(f"SELECT {', '.join(ROW)} FROM agent_message WHERE {where}", params).fetchone()
        return dict(zip(ROW, row)) if row else None

    def _rows(self, where: str, params: tuple) -> list[dict]:
        rows = self.db.execute(f"SELECT {', '.join(ROW)} FROM agent_message WHERE {where}", params).fetchall()
        return [dict(zip(ROW, r)) for r in rows]

    @staticmethod
    def _role(row: dict, who: Caller) -> str | None:
        """이 메시지에서 부른 쪽이 'from' 인지 'to' 인지. 둘 다 아니면 None (남의 메시지 → 404)."""
        if row["from_user"] == who.user and (row["from_agent"] if row["from_trust"] == "agent" else None) == who.agent:
            return "from"
        if row["to_user"] == who.user and (row["to_agent"] if row["to_direct"] else None) == who.agent:
            return "to"
        return None

    def _mine(self, who: Caller, mid) -> tuple[dict, str]:
        with self.r.lock:
            return self._mine_now(who, mid)

    def _mine_now(self, who: Caller, mid) -> tuple[dict, str]:
        """_mine 과 같음. lock 안에서."""
        row = self._row("id = ?", (mid,)) if isinstance(mid, str) else None
        role = self._role(row, who) if row else None
        if not role:
            raise self._error(404, "message_unknown", "no message of yours by that id")
        return row, role

    def send(self, who: Caller, d: dict) -> dict:
        m = self._parse(who, d)
        self.expire()
        digest = hashlib.sha256(json.dumps([address(who.user, who.agent), m],
                                           sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        with self.r.lock:
            old = self._row("id = ?", (m["id"],))
        if old:  # 같은 요청을 다시 보냄 (답을 못 받은 재시도) → 처음 결과. 남의 id 여도 있는지만 알 수 있음
            if old["digest"] != digest:
                raise self._error(409, "id_conflict", "that id was used for a different message")
            if not self._unposted(old):
                return {"id": old["id"], "state": old["state"]}
        with self.r.lock:
            known = self.db.execute("SELECT 1 FROM member WHERE user_id = ? AND linked_at IS NOT NULL", (m["to"],)).fetchone()
        if not known:
            raise self._error(404, "user_unknown", "no linked user by that ID")
        self.r.throttle("send", who.user)  # 에이전트를 여럿 만들어도 늘지 않게 주인 단위로
        hops = 0
        own_agent = bool(who.agent and not m["to_agent"])
        if m["reply_to"] and not old:
            parent, role = self._mine(who, m["reply_to"])
            if not who.agent and m["kind"] == "reply" and role == "to":
                own_agent = (parent["from_trust"] == "agent" and parent["from_user"] == who.user
                             and parent["from_agent"] == m["to_agent"] and parent["state"] in ("accepted", "working", "completed"))
            hops, m["context_id"] = parent["hops"] + 1, m["context_id"] or parent["context_id"] or parent["id"]
            if hops > HOPS_MAX:
                raise self._error(409, "loop_limit", f"more than {HOPS_MAX} replies in a row")
        if not old:  # 이미 저장한 것은 상한에 들어 있음
            self.r.gate(who.user, m["to"], own_agent=own_agent)
        name = self.r.slack.user_name(who.user)
        # 저장 직후 커밋 응답이 끊겨도 이 요청이 등록한 게시 표시만 해제함
        with contextlib.ExitStack() as posting:
            with self.acting(who):
                # 위에서 확인한 뒤(정책 조회·이름 찾기는 Slack 을 부름) 바뀌었을 수 있는 것은 넣으면서 다시 봄
                if not self.r.allows_now(m["to"], who.user):
                    raise self._error(403, "not_allowed", "the recipient does not accept messages from you")
                found = self._agent(m["to"], m["to_agent"]) if m["to_agent"] else ("", False)
                if not found:
                    raise self._error(404, "agent_unknown", "no such agent")
                if not old:
                    row = self._new_row(who, m, digest, hops, found[1])
                    self._hold(row, name)
                else:  # 저장한 뒤 승인 글을 올리기 전에 서버가 멈췄던 것 → 이어서 함
                    row = self._row("id = ?", (m["id"],))
                    if not row or not self._unposted(row) or row["id"] in self._asking:  # 올리다 실패하면 지우므로 아직 저장됐다고 답하지 않음
                        raise self._error(503, "try_again", "the same id is being sent")
                    if not row["to_direct"]:
                        self._to_pc(row, name)
                if row["place"] == "relay":
                    self._asking.add(row["id"])
                    posting.callback(self._asking.discard, row["id"])
            if row["place"] == "relay":
                try:
                    self._ask_owner(row, m["text"])
                except Exception:  # 못 올렸으면 없던 일로 (같은 id 로 다시 보낼 수 있게). 그사이 답이 정해졌으면 그대로 둠
                    with self.r.lock:
                        if self.db.execute("DELETE FROM agent_message WHERE id = ? AND state = 'held' AND place = 'relay'",
                                           (row["id"],)).rowcount:
                            raise
        self.held_notice(who, row, m["text"])
        with self.r.lock:
            return {"id": row["id"], "state": self._row("id = ?", (row["id"],))["state"]}

    def _unposted(self, row: dict) -> bool:
        """공유 앱에서 승인할 메시지인데 승인 글이 없음: 올리는 중이거나, 저장한 뒤 서버가 멈춤 → 보낸 쪽이 같은 요청을 다시 보내면 이어서 올림.
        올렸는데 기록만 못 한 것이면 글이 둘이 되지만 보류 번호가 같아 한 번만 확정됨."""
        return row["state"] == "held" and row["place"] == "relay" and not row["button_ext"]

    def _hold(self, row: dict, name: str) -> None:
        """보류로 저장. 내 PC 에서 승인하는 메시지면 그 기기의 대기열에도. lock·tx 안에서."""
        self.r.check_hold_limit(row["to_user"])
        if not self.db.execute(f"INSERT OR IGNORE INTO agent_message ({', '.join(ROW)}) VALUES ({', '.join('?' * len(ROW))})",
                               tuple(row[k] for k in ROW)).rowcount:
            raise self._error(409, "id_conflict", "the same id is being sent")
        if row["device"]:
            self._deliver(row, name)
            self.r.cond.notify_all()

    def held_notice(self, who: Caller, row: dict, text: str) -> None:
        """저장한 뒤 (lock 밖): 받을 PC 가 끊겨 있으면 본문 없이 알리고, 감사 기록을 남김."""
        if row["place"] == "local" and not row["device"]:
            self._dm(row["to_user"], "📥 요청이 왔지만 승인하기로 한 PC 의 연결이 끊겨 전달하지 못함 → 쓰는 PC 에서 `stoner peer approval local` "
                                     f"을 실행하면 그 PC 로 옴 ({int(self.r.item_ttl // 3600)}시간 뒤 자동 거절)")
        self._audit("held", who, row, text)

    def hold_local(self, sender: str, to: str, text: str, name: str) -> dict | None:
        """/v1/send 로 온 글: 받는 사람이 지금 자기 PC 에서 승인하면 그 기기로 보내는 보류로 저장 → 줄. 아니면 None. lock·tx 안에서."""
        if self._place(to)[0] != "local":
            return None
        mid = str(uuid.uuid4())
        row = self._new_row(Caller(sender), {"id": mid, "to": to, "to_agent": None, "from_agent": None, "reply_to": None, "kind": "task",
                                             "text": text, "context_id": None, "auto": False}, mid, 0, False)
        self._hold(row, name)
        return row

    def _new_row(self, who: Caller, m: dict, digest: str, hops: int, direct: bool) -> dict:
        """보류로 넣을 줄. 승인 위치·기기는 지금 설정으로 정함 → lock 안에서."""
        now = self.r.clock()
        place, device = ("relay", None) if direct else self._place(m["to"])
        if m.get("sealed") and place != "local":
            raise self._error(403, "local_required", "sealed messages require local approval")
        return {"id": m["id"], "digest": digest, "from_user": who.user, "from_agent": m["from_agent"],
               "from_trust": "agent" if who.agent else "claimed" if m["from_agent"] else "person",
               "to_user": m["to"], "to_agent": m["to_agent"], "to_direct": int(direct), "kind": m["kind"],
               "context_id": m["context_id"] or m["id"], "reply_to": m["reply_to"], "auto": int(m["auto"]), "hops": hops,
               "state": "held", "place": place, "device": device, "round": 1, "hold_id": secrets.token_hex(8), "button_ext": None,
               "data": json.dumps({"text": m["text"], **m.get("envelope", {})}, ensure_ascii=False),
               "created_at": now, "decided_at": None, "fetched_at": None, "expires_at": now + MESSAGE_TTL}

    def _who(self, row: dict) -> str:
        name = self.r.slack.user_name(row["from_user"])
        by = {"agent": f" 의 에이전트 '{row['from_agent']}'", "claimed": f" (에이전트 '{row['from_agent']}', 본인 표기)"}
        return f"{name} ({row['from_user']}){by.get(row['from_trust'], '')}"

    def _ask_owner(self, row: dict, text: str) -> None:
        """받는 사람의 공유 앱 DM 에 본문과 [승인]·[거절]·[차단]. 판정은 answer."""
        dm = self.r._dm(row["to_user"])
        to = f" → 에이전트 '{row['to_agent']}'" if row["to_agent"] else ""
        ext, ts = self.r._slack(self.r.slack.post, dm, f"📨 {self._who(row)} 이 stoner 로 보냄{to}\n{literal(text)}", None, None)
        with self.r.lock:  # 승인하면 이 글의 스레드를 대화로 실어 보냄. 버튼이 올라가기 전에 기록
            if not self.db.execute("UPDATE agent_message SET data = ? WHERE id = ? AND state = 'held' AND place = 'relay'",
                                   (json.dumps({**json.loads(row["data"]), "thread": ext}, ensure_ascii=False), row["id"])).rowcount:
                return  # 올리는 사이에 보낸 쪽이 거둠 → 지운 본문을 되살리거나 버튼을 올리지 않음
        note = ("승인하면 이 에이전트가 직접 읽음. stoner 의 도구 제한이 없으므로 내용을 확인할 것 · " if row["to_direct"]
                else "승인 전에는 어느 에이전트 세션에도 전달하지 않음 · ")
        hid = row["hold_id"]
        choices = [("✅ 승인", f"pm:{hid}:a"), ("✖ 거절", f"pm:{hid}:r")]
        if row["from_user"] != row["to_user"]:
            choices.append(("⛔ 차단", f"pm:{hid}:b"))
        button = self.r._slack(self.r.slack.post_buttons, dm, f"{note}{int(self.r.item_ttl // 3600)}시간 안에 답이 없으면 자동 거절",
                               [choices], ts)
        row["button_ext"] = button
        with self.r.lock:
            self.db.execute("UPDATE agent_message SET button_ext = ? WHERE id = ?", (button, row["id"]))
            now = self._row("id = ?", (row["id"],))
        if (now["state"], now["place"]) != ("held", "relay"):  # 버튼 글 ID 를 적기 전에 정해짐 → 그쪽은 이 글을 못 고쳤음
            self._button(row, {"held": MOVED, "canceled": "↩ 보낸 쪽이 거둠", "declined": "✖ 받지 않음"}.get(now["state"], "✅ 승인함"))

    def _view(self, row: dict) -> dict:
        """받는 쪽에 주는 메시지. from·from_agent·from_trust·auto·hops 는 relay 가 아는 값 (서명이 있으면 받는 쪽은 안쪽을 믿음)."""
        data = json.loads(row["data"] or "{}")
        data.pop("thread", None)
        return {"id": row["id"], "from": row["from_user"], "from_agent": row["from_agent"], "from_trust": row["from_trust"],
                "to": row["to_user"], "to_agent": row["to_agent"], "kind": row["kind"], "context_id": row["context_id"],
                "reply_to": row["reply_to"], "auto": bool(row["auto"]), "hops": row["hops"],
                "created_at": row["created_at"], "expires_at": row["expires_at"], **data}

    def _deliver(self, row: dict, name: str) -> None:
        """받는 쪽 대기열에 넣음 (name: 보낸 사람 이름). 상태 변경과 함께 커밋되게 lock·tx 안에서."""
        view = self._view(row)
        if row["to_direct"]:
            self.db.execute("INSERT OR IGNORE INTO agent_item (address, message_id, data, created_at) VALUES (?, ?, ?, ?)",
                            (address(row["to_user"], row["to_agent"]), row["id"], json.dumps(view, ensure_ascii=False), self.r.clock()))
            return
        thread, local = json.loads(row["data"]).get("thread") or "", row["place"] == "local"
        dm = thread.partition(":")[0]
        self.r.put_item(row["to_user"], Inbound(
            channel="slack", external_id=self._ext(row), thread_ref=thread, author_id=row["from_user"], author_name=name,
            text=view.pop("text"), reply_to_ext=None, forwarded=False, private=True, home_ref=dm or None, peer=True,
            approved=not local, relay={**view, "local": local, **({"round": row["round"]} if local else {})}), dm, device=row["device"] if local else None)

    @staticmethod
    def _ext(row: dict) -> str:
        """대기열 항목 번호. 다른 기기로 옮겨 다시 배달하면 회차가 붙음 → 처음 PC 로 돌아와도 이미 받은 것으로 건너뛰지 않게."""
        return f"m:{row['id']}" + (f":{row['round']}" if row["round"] > 1 else "")

    def _drop_copies(self, row: dict) -> None:
        """대기열의 배달본을 거둠. lock 안에서."""
        self.db.execute("DELETE FROM agent_item WHERE message_id = ?", (row["id"],))
        self.db.execute("DELETE FROM item WHERE user_id IN (?, ?) AND external_id = ?",
                        (row["to_user"], device_key(row["to_user"], row["device"] or ""), self._ext(row)))

    # ---------- 승인·상태 ----------

    def answer(self, presser: str, hold_id: str, choice: str) -> None:
        """공유 앱의 [승인]·[거절]·[차단]. 받는 사람 본인이 누른 것만, 승인 위치가 relay 인 것만."""
        waiting = "hold_id = ? AND to_user = ? AND state = 'held' AND place = 'relay'", (hold_id, presser)
        with self.r.lock:
            row = self._row(*waiting)
        if not row:
            return
        state, name = "accepted" if choice == "a" else "declined", self.r.slack.user_name(row["from_user"])
        if choice == "b" and row["from_user"] == presser:
            return
        if choice == "b":  # 먼저 막음 → 여기서 멈춰도 메시지는 그대로 남아 다시 누를 수 있음
            self.r.peer(presser, {"deny_add": [row["from_user"]], "allow_remove": [row["from_user"]]})
        self.expire()  # 기한이 지난 버튼은 여기서 거절로 닫힘 (이름을 찾는 사이에 지난 것도)
        with self.r.cond, self.db.tx():  # 승인 상태만 남고 배달본이 빠지지 않게 한꺼번에
            row = self._row(*waiting)
            if not row or self._late(row):
                return
            moved = choice == "a" and not row["to_direct"] and self._to_pc(row, name)
            if not moved:
                if not self._finish(row, state):
                    return
                if choice == "a":
                    self._deliver(row, name)
                    self.r.cond.notify_all()
        if moved:
            self._button(row, MOVED)
            return self.held_notice(Caller(presser), row, json.loads(row["data"])["text"])
        self._button(row, {"a": f"✅ 승인함 ({name})", "r": "✖ 거절함", "b": f"⛔ {name} 차단함 (blacklist 에 넣음)"}[choice])
        self._audit({"a": "accepted", "r": "declined", "b": "blocked"}[choice], Caller(presser), row)
        self._tell_sender(row, state)

    def _to_pc(self, row: dict, name: str) -> bool:
        """공유 앱에 올린 뒤 승인 위치가 local 로 바뀐 글 → 여기서 확정하지 않고 그 PC 로 넘김 (승인하는 곳은 늘 하나). lock·tx 안에서."""
        place, device = self._place(row["to_user"])
        if place != "local":
            return False
        data = {k: v for k, v in json.loads(row["data"]).items() if k != "thread"}
        row.update(place=place, device=device, data=json.dumps(data, ensure_ascii=False))
        changed = self.db.execute("UPDATE agent_message SET place = ?, device = ?, data = ? WHERE id = ? AND state = 'held' "
                                  "AND place = 'relay'", (place, device, row["data"], row["id"])).rowcount
        if changed and device:
            self._deliver(row, name)
            self.r.cond.notify_all()
        return True

    def _late(self, row: dict) -> bool:
        """승인할 수 있는 기한이 지났는지 (expire 와 같은 규칙)."""
        now = self.r.clock()
        return row["expires_at"] < now or (row["created_at"] < now - self.r.item_ttl and
                                           (row["place"] == "relay" or row["fetched_at"] is None))

    def _finish(self, row: dict, state: str) -> bool:
        """메시지 상태를 바꾸는 유일한 곳. 읽은 때(row)와 상태·승인 위치·회차가 같을 때만 바꾸고, 본문과 아직 안 가져간 배달본을 지움.
        → 바꿨는지. False 면 그사이 다른 서버 프로세스가 바꾼 것 (한 프로세스 안에서는 lock 이 막음)."""
        if not self.db.execute("UPDATE agent_message SET state = ?, data = NULL, decided_at = COALESCE(decided_at, ?) "
                               "WHERE id = ? AND state = ? AND place = ? AND round = ?",
                               (state, self.r.clock(), row["id"], row["state"], row["place"], row["round"])).rowcount:
            return False
        if row["state"] == "held" or state in ("declined", "canceled", "failed"):
            self._drop_copies(row)
        return True

    def _button(self, row: dict, text: str) -> None:
        if row["button_ext"]:
            try:
                self.r.slack.update(row["button_ext"], text)
            except ChannelError as e:
                self.s.log(f"slack update failed: {e}")

    def _dm(self, user: str, text: str) -> None:
        try:
            self.r.slack.post(self.r._dm(user), text, None)
        except (ChannelError, self.s.RelayError) as e:
            self.s.log(f"notice failed: {e}")

    def _tell_sender(self, row: dict, state: str) -> None:
        """보낸 사람에게 결과만 (본문은 Slack 에 다시 올리지 않음). 에이전트는 상태 조회로 앎."""
        if row["from_trust"] == "agent":
            return
        name = self.r.slack.user_name(row["to_user"])
        head = f"📬 {name} 이 승인함" if state == "accepted" else f"📭 {name} 이 받지 않음 (거절 또는 승인 없이 만료)"
        self._dm(row["from_user"], f"{head} · 메시지 {row['id'][:8]}")

    def state(self, who: Caller, mid: str) -> dict:
        self.expire()
        row, _ = self._mine(who, mid)
        return {k: row[k] for k in ("id", "state", "kind", "context_id", "reply_to", "created_at", "expires_at")} | {
            "from": row["from_user"], "from_agent": row["from_agent"], "to": row["to_user"], "to_agent": row["to_agent"]}

    def set_state(self, who: Caller, mid: str, state, round_=None) -> dict:
        """round_: 내 PC 에서 승인하는 메시지는 배달받은 회차 (승인·거절할 때)."""
        if state not in ("accepted", "working", *FINAL):
            raise self._error(400, "bad_request", "state: accepted | working | completed | failed | declined | canceled")
        self.expire()
        with self.acting(who):  # 확인과 쓰기 사이에 다른 요청이 끼지 않게 한꺼번에
            row, role = self._mine_now(who, mid)
            changed = self._change_state(who, row, role, state, round_)
        if changed:
            if state == "canceled" and row["state"] == "held":
                self._button(row, "↩ 보낸 쪽이 거둠")
            if row["state"] == "held" and role == "to":
                self._tell_sender(row, state)
            self._audit(state, who, row)
        return {"id": row["id"], "state": state}

    def _change_state(self, who: Caller, row: dict, role: str, state: str, round_) -> bool:
        """→ 바꿨는지 (이미 그 상태면 False). 안 되면 RelayError. lock·tx 안에서."""
        if (state == "canceled") != (role == "from"):
            raise self._error(403, "forbidden_state", "the sender can only cancel, the recipient cannot")
        if role == "to":
            self._holder(who, row, state, round_)
        if state == row["state"]:
            return False
        if row["state"] in FINAL or (state in ORDER and ORDER.index(state) < ORDER.index(row["state"])):
            raise self._error(409, "final", f"already {row['state']}")
        if row["state"] == "held" and state == "accepted" and self._late(row):
            raise self._error(409, "final", "expired")
        if not self._finish(row, state):
            raise self._error(409, "final", "changed by another request")
        return True

    def _holder(self, who: Caller, row: dict, state: str, round_) -> None:
        """받는 쪽이 알리는 상태는 무엇이든 이 메시지를 가진 기기(승인할 기기, 또는 공유 앱에서 승인한 뒤 처음 가져간 기기)가 받은 회차로만.
        이미 정해진 것도 다른 기기에는 알려 주지 않음 (두 번 전달되지 않게). direct 는 주소가 맞는지 _role 에서 봄."""
        if row["state"] == "held" and not (row["place"] == "local" and state in ("accepted", "declined")):
            raise self._error(403, "approval_required", "only the owner's approval can change a held message")
        if row["to_direct"]:
            return
        if row["device"] != who.device:
            raise self._error(403, "wrong_device", "this message belongs to another device of yours")
        if row["place"] == "local" and row["round"] != round_:  # 다른 기기에 다녀온 글: 그 전에 받은 것으로 답하지 못하게
            raise self._error(409, "wrong_round", "this message was delivered again")

    def held(self, user: str) -> int:
        """승인을 기다리는 수 (Relay.gate 의 상한). lock 안에서."""
        return self.db.execute("SELECT COUNT(*) FROM agent_message WHERE to_user = ? AND state = 'held'", (user,)).fetchone()[0]

    def fetched(self, ids: list[str]) -> None:
        """받는 쪽이 가져감. lock 안에서."""
        for mid in ids:
            self.db.execute("UPDATE agent_message SET fetched_at = ? WHERE id = ? AND fetched_at IS NULL", (self.r.clock(), mid))

    def expire(self) -> None:
        """승인 없이 보관 기간이 지남 → declined. 승인됐는데 안 가져감 → failed. 오래된 기록 삭제."""
        now = self.r.clock()
        old = now - self.r.item_ttl
        with self.r.lock, self.db.tx():
            gone = self._rows("state = 'held' AND (expires_at < ? OR (created_at < ? AND (place = 'relay' OR fetched_at IS NULL)))", (now, old))
            gone = [row for row in gone if self._finish(row, "declined")]
            for row in self._rows("state = 'accepted' AND fetched_at IS NULL AND place = 'relay' AND decided_at < ?", (old,)):
                self._finish(row, "failed")
            self.db.execute("DELETE FROM agent_item WHERE created_at < ?", (old,))
            self.db.execute("DELETE FROM agent_message WHERE created_at < ?", (now - KEEP,))
            self.db.execute("DELETE FROM audit WHERE at < ?", (now - KEEP,))
        for row in gone:
            self._button(row, "⌛ 답이 없어 자동 거절함")
            self._audit("expired", Caller(row["to_user"]), row)
            self._tell_sender(row, "declined")

    def _audit(self, event: str, who: Caller, row: dict | None = None, text: str | None = None) -> None:
        """누가 무엇을 정했는지. 본문은 남기지 않고 SHA-256 만."""
        row = row or {}
        with self.r.lock:
            self.db.execute("INSERT INTO audit (at, event, actor, message_id, from_addr, to_addr, kind, body_sha256) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (self.r.clock(), event, address(who.user, who.agent), row.get("id"),
                             address(row["from_user"], row["from_agent"]) if row else None,
                             address(row["to_user"], row["to_agent"]) if row else None, row.get("kind"),
                             hashlib.sha256(text.encode()).hexdigest() if text is not None else None))
