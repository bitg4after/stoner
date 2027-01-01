"""stoner Slack relay 서버. HTTP 규격은 docs/spec/relay-v1.md 이고 서버는 그 규격만 따름 (구현을 바꿔도 같은 블랙박스 테스트가 통과해야 함).
표준 라이브러리만: ThreadingHTTPServer + SQLite(배포는 MySQL 선택, db.py), 단일 프로세스. Slack 쪽은 공유 앱의 봇 토큰으로 부름.

흐름:
- Slack 이벤트(Socket Mode 기본, Events API 선택) → 연결된 사용자면 그 사람 대기열에 넣음. /stoner-link (또는 DM 'link') 는 일회용 코드 답장
- 각 PC 의 stoner 는 기기 토큰으로 자기 대기열만 롱폴링하고, 회신·반응·파일은 이 서버가 Slack 에 대신 보냄
- 사람 간 메시지: 받는 사람 정책(기본 전체 허용, blacklist·whitelist 선택)과 서버 정책(STONER_RELAY_PEER_*)을 둘 다 통과해야 함.
  받는 사람 Slack DM 으로 알리고 [승인]·[거절]·[차단] 버튼을 닮. 대기열에는 받는 사람이 [승인] 을 누른 뒤에만 넣음 (보류 hold)"""
import fnmatch
import hashlib
import hmac
import ipaddress
import json
import math
import re
import secrets
import sys
import threading
import time
import urllib.parse
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from stoner.channels import ChannelError, Inbound, literal
from stoner.channels.slack import app as slack_mod
from stoner.relay import messages
from stoner.relay.db import Database

ITEM_TTL = 24 * 3600         # 대기열 보관 기간
CODE_TTL = 600               # link 코드 유효 시간
MAX_POLL = 50                # 롱폴링 최대 대기 (초)
JSON_MAX = 1024 * 1024
FILE_MAX = 50 * 1024 * 1024  # 로컬 첨부 상한과 같음
LINK_FAIL_MAX = 10           # 주소(IP)별 link 실패 허용 횟수 (LINK_FAIL_WINDOW 안)
LINK_FAIL_WINDOW = 600
HINT_INTERVAL = 600          # 연결 안 된 사용자에게 안내를 다시 보내는 간격
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 헷갈리는 글자(0·O·1·I) 뺌
USER_ID_RE = re.compile(r"[UW][A-Z0-9]{2,}")
TOKEN_PREFIX = "srt_"
ACCOUNT_TTL = 3600          # 인증·사람 간 메시지 판정에 쓰는 users.info 캐시. 비활성화가 이 시간 안에 반영됨 (user_change 이벤트는 바로)
ACCOUNT_RETRY = 60          # users.info 가 실패하면 이 시간 동안 마지막 값을 씀 (요청마다 Slack 을 기다리지 않게)
PEER_MODES = ("whitelist", "blacklist")
RECIPIENT_MODES = ("blacklist", "whitelist")  # 받는 사람 정책. 기본 blacklist(목록이 비면 전체 허용)
HOLD_BUTTON = re.compile(r"pq:([0-9a-f]{16}):([arb])")  # 보류한 사람 간 메시지 버튼 값 (승인·거절·차단)
DEVICE_BUTTON = re.compile(r"dv:([0-9a-f]{16})")  # 새 기기 알림의 [이 기기 끊기]
DEVICE_IDLE_TTL = 30 * 86400  # 이보다 오래 안 쓴 기기 토큰은 폐기
POSTED_TTL = 7 * 86400       # relay 가 대신 올린 글의 주인 기록 보관 (수정·반응·버튼 누름 판정)
ROTATE_GRACE = 300            # 회전 뒤 옛 토큰이 더 통하는 시간 (다른 스레드의 진행 중 요청용)
MESSAGE_PATH = re.compile(r"/v1/messages/([^/]{1,64})(/state)?")
PEER_BLOCKS = ("deleted", "guest", "external")
AUTH_BLOCK_DEFAULT = "deleted"  # 이 종류 계정의 기기 토큰은 인증 때 폐기 (STONER_RELAY_AUTH_BLOCK)
# 요청 제한 "횟수/초,…" (STONER_RELAY_RATE_<종류> 로 바꿈, 빈 값이면 제한 없음). send_to 는 보낸 사람·받는 사람 쌍 단위
RATE_DEFAULTS = {"send": "5/60,30/3600", "send_to": "2/60", "write": "60/60", "file": "10/60"}
HOLD_MAX = 20                # 받는 사람 한 명이 승인 대기 중인 사람 간 메시지 상한 (넘으면 새 보내기 429)
SEND_TEXT_MAX = 4000         # 로컬 mailbox.BODY_LIMIT 과 같음
CONN_TIMEOUT = 70            # 소켓 읽기 타임아웃. 롱폴링(MAX_POLL)보다 길어야 함
MAX_CONN = 500               # 동시 연결 상한 (넘으면 503)
INBOX_PER_DEVICE = 2         # 기기 토큰 하나의 동시 /v1/inbox. 넘으면 가장 오래된 것을 빈 응답으로 끝냄
MEMO_CAP = 10000             # 메모리 기록(link 실패·안내·계정 캐시·요청 제한) 크기 상한

class RelayError(Exception):
    def __init__(self, status: int, code: str, message: str = "", retry_after: int | None = None):
        super().__init__(message or code)
        self.status, self.code, self.message, self.retry_after = status, code, message or code, retry_after


def parse_rate(value: str) -> tuple[tuple[int, float], ...]:
    """"5/60,30/3600" → ((5, 60.0), (30, 3600.0)). 빈 값은 제한 없음. 잘못된 값은 ValueError."""
    out = []
    for part in (p.strip() for p in value.split(",") if p.strip()):
        n, _, window = part.partition("/")
        if not (n.strip().isdigit() and int(n) > 0) or float(window) <= 0:
            raise ValueError(part)
        out.append((int(n), float(window)))
    return tuple(out)


def _trim(d: dict, keep) -> None:
    """메모리 기록이 MEMO_CAP 을 넘으면 keep(값) 이 거짓인 항목을 지우고, 그래도 넘으면 비움 (무한히 자라지 않게)."""
    if len(d) > MEMO_CAP:
        for k in [k for k, v in d.items() if not keep(v)]:
            d.pop(k, None)
        if len(d) > MEMO_CAP:
            d.clear()


class RateLimiter:
    """메모리 슬라이딩 창. 프로세스 하나 기준 (서버를 여럿 띄우면 서버마다 따로 셈)."""

    def __init__(self, clock):
        self.clock = clock
        self._hits: dict[str, tuple[float, list[float]]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str, limits: tuple[tuple[int, float], ...]) -> None:
        """제한 안이면 한 번 셈. 넘으면 RelayError 429 (retry_after = 가장 빨리 풀리는 초)."""
        if not limits:
            return
        now, longest = self.clock(), max(w for _, w in limits)
        with self._lock:
            _trim(self._hits, lambda v: v[1] and now - v[1][-1] < v[0])
            times = [t for t in self._hits.get(key, (0, []))[1] if now - t < longest]
            for n, window in limits:
                recent = [t for t in times if now - t < window]
                if len(recent) >= n:
                    self._hits[key] = (longest, times)
                    raise RelayError(429, "rate_limited", "too many requests",
                                     retry_after=max(1, math.ceil(recent[-n] + window - now)))
            times.append(now)
            self._hits[key] = (longest, times)


@dataclass(frozen=True)
class PeerPolicy:
    """사람 간 메시지 서버 정책. 있으면 받는 사람 정책과 함께(AND) 보낸 사람을 판정함.
    rules: Slack 사용자 ID 또는 이메일 패턴(* 와일드카드, 대소문자 무시). block: 정책과 상관없이 막을 계정 종류."""
    mode: str
    rules: tuple[str, ...]
    block: frozenset[str]

    @classmethod
    def parse(cls, mode: str, rules: str, block: str | None) -> "PeerPolicy | None":
        """환경변수 값 → 정책. mode 가 비면 None (정책 없음). 잘못된 값은 ValueError."""
        if not mode.strip():
            return None
        mode = mode.strip().lower()
        if mode not in PEER_MODES:
            raise ValueError(f"STONER_RELAY_PEER_POLICY: {mode!r} (whitelist | blacklist)")
        parsed = tuple(r.strip() for r in rules.split(",") if r.strip())
        if not parsed:
            raise ValueError("STONER_RELAY_PEER_RULES 필요 (이메일 패턴·Slack ID, 쉼표로)")
        return cls(mode, parsed, parse_blocks(block, ",".join(PEER_BLOCKS), "STONER_RELAY_PEER_BLOCK"))

    def allows(self, user_id: str, account: dict, own_team: str) -> bool:
        if blocked_kind(self.block, account, own_team):
            return False
        email = ((account.get("profile") or {}).get("email") or "").lower()
        hit = any(rule == user_id if USER_ID_RE.fullmatch(rule)
                  else bool(email) and fnmatch.fnmatchcase(email, rule.lower()) for rule in self.rules)
        return hit if self.mode == "whitelist" else not hit


def parse_blocks(value: str | None, default: str, var: str) -> frozenset[str]:
    """계정 종류 목록 (쉼표로). None 이면 default, 빈 값이면 안 막음. 모르는 종류는 ValueError."""
    blocks = frozenset(b.strip().lower() for b in (default if value is None else value).split(",") if b.strip())
    if unknown := blocks - set(PEER_BLOCKS):
        raise ValueError(f"{var}: {', '.join(sorted(unknown))} ({' | '.join(PEER_BLOCKS)})")
    return blocks


def blocked_kind(block: frozenset[str], account: dict, own_team: str) -> str | None:
    """users.info 계정이 block 의 어느 종류에 걸리면 그 이름 (서버 정책·인증 공용)."""
    team = account.get("team_id")
    for kind, hit in (
        ("deleted", bool(account.get("deleted"))),
        ("guest", bool(account.get("is_restricted") or account.get("is_ultra_restricted"))),
        ("external", bool(account.get("is_stranger") or (team and own_team and team != own_team))),
    ):
        if kind in block and hit:
            return kind
    return None


def _names_of(account: dict) -> set[str]:
    prof = account.get("profile") or {}
    return {n.lower() for n in (prof.get("display_name"), prof.get("real_name"), account.get("real_name"),
                                account.get("name")) if n}


def _is_dm(channel: str) -> bool:
    return channel.startswith("D")


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _item_data(m: Inbound) -> str:
    """대기열·보류에 저장할 모양. relay 는 에이전트 메시지에만 넣음 (옛 버전 서버로 되돌려도 저장한 보류를 읽을 수 있게)."""
    return json.dumps({k: v for k, v in asdict(m).items() if k != "channel" and not (k == "relay" and v is None)},
                      ensure_ascii=False)


def normalize_code(code: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", code.upper())


class Relay:
    """HTTP 와 무관한 relay 동작. 모든 DB 작업은 self.lock 안에서, Slack 호출은 lock 밖에서."""

    def __init__(self, db: Database, slack: slack_mod.SlackWeb, clock=time.time, item_ttl: float = ITEM_TTL,
                 code_ttl: float = CODE_TTL, public_url: str = "", peer_policy: PeerPolicy | None = None,
                 device_ttl: float = DEVICE_IDLE_TTL, rotate_grace: float = ROTATE_GRACE,
                 rates: dict[str, tuple[tuple[int, float], ...]] | None = None, hold_max: int = HOLD_MAX,
                 auth_block: frozenset[str] = frozenset({AUTH_BLOCK_DEFAULT}), account_ttl: float = ACCOUNT_TTL):
        self.db = db
        self.auth_block, self.account_ttl = auth_block, account_ttl
        self.rates = {**{k: parse_rate(v) for k, v in RATE_DEFAULTS.items()}, **(rates or {})}
        self.hold_max = hold_max
        self._posting: dict[str, int] = {}  # 받는 사람별 Slack 게시 중인 보류 건수
        self.limiter = RateLimiter(clock)
        self._polls: dict[str, list[dict]] = {}  # 기기 id → 진행 중인 /v1/inbox (오래된 것부터)
        self.device_ttl, self.rotate_grace = device_ttl, rotate_grace
        self.peer_policy = peer_policy
        self._accounts: dict[str, tuple[float, dict]] = {}
        # 사용자가 /stoner-link 응답 명령을 그대로 실행하면 이 서버에 붙게 주소를 실어 보냄 (클라이언트에 기본 주소를 두지 않음)
        self.public_url = public_url.rstrip("/")
        self.slack = slack
        self.clock = clock
        self.item_ttl, self.code_ttl = item_ttl, code_ttl
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self._bot_user: str | None = None
        self._team: str = ""
        self._hinted: dict[str, float] = {}
        self.messages = messages.Messages(self)
        with self.lock:  # 기기 id 가 생기기 전에 연결한 기기
            for (h,) in self.db.execute("SELECT token_hash FROM device WHERE id IS NULL").fetchall():
                self.db.execute("UPDATE device SET id = ? WHERE token_hash = ?", (secrets.token_hex(8), h))

    # ---------- Slack 이벤트 ----------

    def bot_user(self) -> str:
        if not self._bot_user:
            r = self.slack.call("auth.test")
            self._bot_user, self._team = r.get("user_id") or "", r.get("team_id") or ""
        return self._bot_user

    def _first_seen(self, event_id: str | None) -> bool:
        if not event_id:
            return True
        now = self.clock()
        with self.lock:
            self.db.execute("DELETE FROM seen_event WHERE at < ?", (now - 86400,))
            return self.db.execute("INSERT OR IGNORE INTO seen_event (event_id, at) VALUES (?, ?)",
                                   (event_id, now)).rowcount == 1

    def handle_event(self, event: dict, event_id: str | None = None) -> None:
        """Slack 이벤트 하나. DM 'link' → 코드 답장 / 연결된 사용자 → 대기열 / 그 외 → 안내 (10분에 한 번)."""
        if not self._first_seen(event_id):
            return
        if event.get("type") == "user_change" and isinstance(event.get("user"), dict):
            self.account_changed(event["user"])
            return
        m = slack_mod.parse_event(event, self.bot_user())
        if not m:
            return
        channel = m.external_id.partition(":")[0]
        is_dm = event.get("type") == "message"
        if is_dm:
            with self.lock:
                self.db.execute("INSERT INTO member (user_id, dm_channel) VALUES (?, ?) ON CONFLICT(user_id) "
                                "DO UPDATE SET dm_channel = excluded.dm_channel", (m.author_id, channel))
        if is_dm and m.text.strip().lower() == "link":  # slash command 가 없는 옛 앱 설정용
            self._say(m.thread_ref, self.code_text(m.author_id))
            return
        with self.lock:
            linked = self.db.execute("SELECT 1 FROM device WHERE user_id = ? LIMIT 1", (m.author_id,)).fetchone()
        if not linked:
            now = self.clock()
            if now - self._hinted.get(m.author_id, 0) >= HINT_INTERVAL:
                _trim(self._hinted, lambda at: now - at < HINT_INTERVAL)
                self._hinted[m.author_id] = now
                self._say(m.thread_ref, "이 relay 에 연결된 stoner 가 없음. `/stoner-link` 로 연결 코드 받기")
            return
        m.author_name = self.slack.user_name(m.author_id)
        self.enqueue(m.author_id, m, channel)

    def handle_action(self, payload: dict) -> None:
        """버튼 누름. 이 relay 에 연결된 사람이 자기 대화의 버튼을 누른 것만 그 사람 대기열로 (답 판정은 그 사람 stoner 가 함).
        사람 간 메시지 승인 버튼은 relay 가 직접 판정함."""
        m = slack_mod.parse_action(payload)
        if not m:
            return
        if hold := HOLD_BUTTON.fullmatch(m.text):
            self.answer_hold(m.author_id, hold.group(1), hold.group(2), m.home_ref or "")
            return
        if msg := messages.BUTTON.fullmatch(m.text):
            self.messages.answer(m.author_id, msg.group(1), msg.group(2))
            return
        if dv := DEVICE_BUTTON.fullmatch(m.text):
            self.revoke_button(m.author_id, dv.group(1), m.reply_to_ext)
            return
        channel = m.thread_ref.partition(":")[0]  # 스레드 안 버튼은 thread_ref 가 '채널:스레드ts'
        with self.lock:
            ok = self.db.execute("SELECT 1 FROM device WHERE user_id = ? LIMIT 1", (m.author_id,)).fetchone() and (
                self.db.execute("SELECT 1 FROM conversation WHERE user_id = ? AND channel_id = ?",
                                (m.author_id, channel)).fetchone() if _is_dm(channel)
                # 공유 채널: 그 버튼 글을 누른 사람 자신의 기기가 올렸을 때만 (남이 올린 버튼 값이 내 stoner 로 들어오지 않게)
                else self.db.execute("SELECT 1 FROM posted WHERE external_id = ? AND user_id = ?",
                                     (m.reply_to_ext or "", m.author_id)).fetchone())
        if ok:
            self.enqueue(m.author_id, m, channel)

    def code_text(self, user_id: str) -> str:
        code = self.new_code(user_id)
        cmd = f"stoner channel link slack {code[:4]}-{code[4:]}" + (f" --server {self.public_url}" if self.public_url else "")
        return (f"stoner 연결 코드 ({int(self.code_ttl // 60)}분 안에 한 번만). 이 PC 터미널에서 아래 명령을 그대로 실행:\n"
                f"```\n{cmd}\n```")

    def handle_command(self, payload: dict) -> str | None:
        """slash command 하나 → 명령을 친 사람에게만 보일 답장 (Socket Mode 는 ack 에, Events API 는 응답 본문에 실음)."""
        user = payload.get("user_id")
        if payload.get("command") != slack_mod.LINK_COMMAND or not isinstance(user, str) or not user:
            return None
        return self.code_text(user)

    def _say(self, thread_ref: str, text: str) -> None:
        try:
            self.slack.post(thread_ref, text, None)
        except ChannelError as e:
            log(f"slack post failed: {e}")

    def enqueue(self, user_id: str, m: Inbound, channel: str) -> None:
        """대기열에 넣고 보내기를 허용할 대화를 기록. DM 은 대화 전체, 공유 채널은 그 사람이 멘션한 스레드만."""
        with self.cond:
            self.put_item(user_id, m, channel)
            self.cond.notify_all()

    def put_item(self, user_id: str, m: Inbound, channel: str, device: str | None = None) -> None:
        """enqueue 의 쓰기. device: 그 기기만 받을 항목 (messages.device_key). lock 안에서."""
        thread_ts = m.thread_ref.partition(":")[2] if m.thread_ref.partition(":")[0] == channel else ""
        if _is_dm(channel):
            self.db.execute("INSERT OR IGNORE INTO conversation (user_id, channel_id) VALUES (?, ?)", (user_id, channel))
        elif thread_ts and not m.callback_id:
            self.db.execute("INSERT OR IGNORE INTO conversation_thread (user_id, channel_id, thread_ts) VALUES (?, ?, ?)",
                            (user_id, channel, thread_ts))
        self.db.execute("INSERT OR IGNORE INTO item (user_id, external_id, data, created_at) VALUES (?, ?, ?, ?)",
                        (messages.device_key(user_id, device) if device else user_id, m.external_id, _item_data(m), self.clock()))

    # ---------- link·인증 ----------

    def new_code(self, user_id: str) -> str:
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
        now = self.clock()
        with self.lock:
            # 새 코드를 받으면 그 사람의 쓰지 않은 옛 코드는 무효
            self.db.execute("DELETE FROM link_code WHERE user_id = ? AND used_at IS NULL", (user_id,))
            self.db.execute("DELETE FROM link_code WHERE expires_at < ?", (now - 86400,))
            self.db.execute("INSERT INTO link_code (code_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                            (_hash(code), user_id, now, now + self.code_ttl))
        return code

    def link(self, code: str, device: str) -> dict:
        now = self.clock()
        with self.lock:
            row = self.db.execute("SELECT user_id, expires_at, used_at FROM link_code WHERE code_hash = ?",
                                  (_hash(normalize_code(code)),)).fetchone()
            if not row:
                raise RelayError(404, "code_unknown", "unknown link code")
            user_id, expires_at, used_at = row
            if used_at:
                raise RelayError(409, "code_used", "link code already used")
            if expires_at < now:
                raise RelayError(410, "code_expired", "link code expired")
            self.db.execute("UPDATE link_code SET used_at = ? WHERE code_hash = ?", (now, _hash(normalize_code(code))))
            token = TOKEN_PREFIX + secrets.token_urlsafe(32)
            device_id = secrets.token_hex(8)
            self.db.execute("INSERT INTO device (token_hash, id, user_id, name, created_at) VALUES (?, ?, ?, ?, ?)",
                            (_hash(token), device_id, user_id, device[:80], now))
        name = self.slack.user_name(user_id)
        with self.lock:
            self.db.execute("INSERT INTO member (user_id, name, linked_at) VALUES (?, ?, ?) ON CONFLICT(user_id) "
                            "DO UPDATE SET name = excluded.name, linked_at = excluded.linked_at", (user_id, name, now))
        self._tell_new_device(user_id, device_id, device[:80], now)
        return {"token": token, "user_id": user_id, "user_name": name}

    def _tell_new_device(self, user_id: str, device_id: str, device: str, now: float) -> None:
        """코드를 가로챈 사람이 몰래 연결해도 주인이 알 수 있게 DM 으로 알림. 실패해도 연결은 그대로."""
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(now))
        try:
            self.slack.post_buttons(self._dm(user_id), f"🔌 새 기기 연결: {device or '(이름 없음)'} · {when}\n"
                                    "내가 한 게 아니면 바로 끊기", [[("🔌 이 기기 끊기", f"dv:{device_id}")]], None)
        except (ChannelError, RelayError) as e:
            log(f"new device notice failed: {e}")

    def auth(self, token: str | None, ip: str = "") -> tuple[str, str] | None:
        """기기 토큰 → (user_id, 기기 id). 오래(device_ttl) 안 쓴 기기는 이때 지움. 회전한 옛 토큰은 유예 시간 동안만."""
        if not token or not token.startswith(TOKEN_PREFIX):
            return None
        h, now = _hash(token), self.clock()
        with self.lock:
            self.db.execute("DELETE FROM device WHERE COALESCE(last_seen, created_at) < ?", (now - self.device_ttl,))
            row = self.db.execute(f"SELECT token_hash, user_id, id, last_ip FROM device WHERE {messages.LIVE_TOKEN}", (h, h, now)).fetchone()
            if not row:
                return None
            key, user_id, device_id, last_ip = row
            self.db.execute("UPDATE device SET last_seen = ?, last_ip = ? WHERE token_hash = ?", (now, ip or last_ip, key))
        if ip and last_ip and ip != last_ip:
            log(f"device {device_id} of {user_id}: address changed {last_ip} → {ip}")
        return None if self.account_blocked(user_id) else (user_id, device_id)

    def account_blocked(self, user_id: str) -> bool:
        """막을 계정이면 토큰을 폐기하고 True (기기·에이전트 토큰 인증 공용)."""
        account = self._account(user_id, soft=True)
        if self.auth_block and account and (kind := blocked_kind(self.auth_block, account, self._team_soft())):
            self._drop_user(user_id, kind)
            return True
        return False

    def account_changed(self, account: dict) -> None:
        """Slack user_change 이벤트. 캐시를 바로 바꾸고, 막을 계정이면 1시간 캐시를 기다리지 않고 기기를 폐기."""
        uid = account.get("id")
        if not isinstance(uid, str) or not uid:
            return
        self._accounts[uid] = (self.clock(), account)
        if self.auth_block and (kind := blocked_kind(self.auth_block, account, self._team_soft())):
            self._drop_user(uid, kind)

    def _drop_user(self, user_id: str, why: str) -> None:
        """비활성화 등으로 막힌 계정: 기기·에이전트 토큰 전부 폐기, 대기열·보류 메시지 정리."""
        with self.cond, self.db.tx():
            n = self.db.execute("DELETE FROM device WHERE user_id = ?", (user_id,)).rowcount
            self.db.execute("DELETE FROM item WHERE user_id = ? OR user_id LIKE ?", (user_id, messages.device_key(user_id, "%")))
            self.db.execute("DELETE FROM hold WHERE user_id = ? OR sender = ?", (user_id, user_id))
            self.messages.drop_user(user_id)
            self.cond.notify_all()
        if n:
            log(f"account {user_id} blocked ({why}): revoked {n} device(s)")

    def _team_soft(self) -> str:
        try:
            return self._own_team()
        except RelayError:
            return ""

    def devices(self, user_id: str, current: str) -> dict:
        with self.lock:
            rows = self.db.execute("SELECT id, name, created_at, last_seen, last_ip FROM device WHERE user_id = ? "
                                   "ORDER BY created_at", (user_id,)).fetchall()
        return {"devices": [{"id": i, "name": n, "created_at": c, "last_seen": s, "last_ip": ip, "current": i == current}
                            for i, n, c, s, ip in rows]}

    def revoke(self, user_id: str, current: str, device_id, all_others: bool = False, who: messages.Caller | None = None) -> dict:
        """본인 기기만 지움. 남의 기기 id 는 없는 것과 같게 404. 그 기기가 열어 둔 조회는 바로 끝남 (_poll). who: 토큰으로 온 요청이면 꼭 넘길 것."""
        with self.messages.acting(who):
            if all_others:
                n = self.db.execute("DELETE FROM device WHERE user_id = ? AND id <> ?", (user_id, current)).rowcount
            elif isinstance(device_id, str) and device_id:
                n = self.db.execute("DELETE FROM device WHERE user_id = ? AND id = ?", (user_id, device_id)).rowcount
                if not n:
                    raise RelayError(404, "device_unknown", "no device of this user by that id")
            else:
                raise RelayError(400, "bad_request", "id or all_others required")
            self.cond.notify_all()
        return {"revoked": n}

    def revoke_button(self, presser: str, device_id: str, button_ext: str | None) -> None:
        """새 기기 알림의 [이 기기 끊기]. 기기 주인이 누른 것만 처리."""
        with self.cond:
            n = self.db.execute("DELETE FROM device WHERE user_id = ? AND id = ?", (presser, device_id)).rowcount
            self.cond.notify_all()
        if n and button_ext:
            try:
                self.slack.update(button_ext, "🔌 이 기기 연결을 끊음 (그 기기의 토큰은 더 이상 안 통함)")
            except ChannelError as e:
                log(f"slack update failed: {e}")

    def rotate(self, who: messages.Caller) -> dict:
        """새 토큰 발급. 옛 토큰은 rotate_grace 동안만 더 통함."""
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        with self.messages.acting(who):
            self.db.execute("UPDATE device SET old_hash = token_hash, old_until = ?, token_hash = ? WHERE user_id = ? AND id = ?",
                            (self.clock() + self.rotate_grace, _hash(token), who.user, who.device))
        return {"token": token}

    def me(self, user_id: str) -> dict:
        with self.lock:
            name = self.db.execute("SELECT name FROM member WHERE user_id = ?", (user_id,)).fetchone()
            n = self.db.execute("SELECT COUNT(*) FROM device WHERE user_id = ?", (user_id,)).fetchone()[0]
        return {"user_id": user_id, "user_name": (name[0] if name else None) or user_id, "devices": n}

    # ---------- 대기열 ----------

    def throttle(self, kind: str, key: str) -> None:
        self.limiter.hit(f"{kind}:{key}", self.rates.get(kind, ()))

    def inbox(self, user_id: str, cursor: str, timeout: float, device: str = "", who: messages.Caller | None = None) -> dict:
        """기기 하나가 INBOX_PER_DEVICE 넘게 동시에 기다리면 가장 오래된 것을 빈 응답으로 끝냄 (토큰 하나로 스레드를 다 잡지 않게).
        who: 토큰으로 온 요청이면 꼭 넘길 것 — 기다리는 사이에 끊긴 기기에는 안 줌."""
        self.expire_holds()
        self.messages.expire()

        def fetch(after):
            # 한 기기에만 줄 글(messages.device_key)은 승인을 기다리는 동안 남김 — 정해지거나 만료되면 messages 가 지움
            self.db.execute("DELETE FROM item WHERE created_at < ? AND user_id NOT LIKE ?",
                            (self.clock() - self.item_ttl, messages.device_key("%", "%")))
            rows = self.db.execute("SELECT seq, data FROM item WHERE user_id IN (?, ?) AND seq > ? ORDER BY seq LIMIT 100",
                                   (user_id, messages.device_key(user_id, device), after)).fetchall()
            items = [{**json.loads(d), "seq": s} for s, d in rows]
            return ([i for i in items if self.messages.claim(i, device)], rows[-1][0] if rows else after)
        return self._poll(cursor, timeout, device, "item", fetch, who)

    def agent_inbox(self, who: messages.Caller, cursor: str, timeout: float) -> dict:
        """에이전트 자기 대기열 (/v1/inbox 와 같은 규칙)."""
        self.messages.expire()
        address = messages.address(who.user, who.agent)

        def fetch(after):
            rows = self.db.execute("SELECT seq, data FROM agent_item WHERE address = ? AND seq > ? ORDER BY seq LIMIT 100",
                                   (address, after)).fetchall()
            return [{**json.loads(d), "seq": s} for s, d in rows], rows[-1][0] if rows else after
        return self._poll(cursor, timeout, address, "agent_item", fetch, who)

    def _poll(self, cursor: str, timeout: float, device: str, table: str, fetch, who: messages.Caller | None) -> dict:
        """롱폴링 공용. fetch(커서) → (줄 항목, 새 커서). 이 기기에 안 주는 항목만 있으면 커서를 넘기고 계속 기다림.
        꺼낼 때마다 같은 잠금 안에서 who 의 토큰이 살아 있는지 봄 (폐기됐으면 401)."""
        try:
            after = int(cursor or 0)
        except ValueError:
            raise RelayError(400, "bad_cursor", "cursor must be an integer") from None
        deadline = time.monotonic() + max(0.0, min(timeout, MAX_POLL))
        me = {"cancel": False}
        with self.cond:
            polls = self._polls.setdefault(device, [])
            polls.append(me)
            while len(polls) > INBOX_PER_DEVICE:
                polls.pop(0)["cancel"] = True
                self.cond.notify_all()
            try:
                if after > self.db.top_seq(table):
                    after = 0  # 서버 DB 를 새로 만들어 번호가 다시 시작됨 → 처음부터
                while True:
                    items = []
                    if who:
                        self.messages.connected(who)
                    if not me["cancel"]:
                        items, after = fetch(after)
                    remaining = deadline - time.monotonic()
                    if items or remaining <= 0 or me["cancel"]:
                        self.messages.fetched([i for it in items if (i := (it.get("relay") or {}).get("id") or
                                                                      (it.get("id") if table == "agent_item" else None))])
                        break
                    self.cond.wait(remaining)
            finally:
                if me in polls:
                    polls.remove(me)
                if not polls:
                    self._polls.pop(device, None)
        return {"items": items, "cursor": str(after)}

    # ---------- 보내기 대행 ----------

    def _check_conversation(self, user_id: str, channel: str, thread_ts: str | None = None) -> None:
        """DM 은 그 사람 대화면 됨. 공유 채널은 그 사람이 멘션한 스레드만 (thread_ts None: 그 채널에 그런 스레드가 하나라도)."""
        with self.lock:
            if _is_dm(channel):
                ok = self.db.execute("SELECT 1 FROM conversation WHERE user_id = ? AND channel_id = ?",
                                     (user_id, channel)).fetchone()
            elif thread_ts is None:
                ok = self.db.execute("SELECT 1 FROM conversation_thread WHERE user_id = ? AND channel_id = ? LIMIT 1",
                                     (user_id, channel)).fetchone()
            else:
                ok = thread_ts and self.db.execute("SELECT 1 FROM conversation_thread WHERE user_id = ? AND channel_id = ? "
                                                   "AND thread_ts = ?", (user_id, channel, thread_ts)).fetchone()
        if not ok:
            raise RelayError(403, "forbidden_thread", "not a conversation of this user")

    def _check_message(self, user_id: str, external_id: str, own_message_ok: bool = False) -> None:
        """글 수정·반응: DM 은 그 사람 대화면 됨. 공유 채널은 그 사람 기기가 올린 글만
        (own_message_ok: 반응은 그 사람이 멘션한 스레드 첫 글·대기열에 있는 그 사람 글도)."""
        channel, _, ts = external_id.partition(":")
        if _is_dm(channel):
            return self._check_conversation(user_id, channel)
        with self.lock:
            ok = self.db.execute("SELECT 1 FROM posted WHERE external_id = ? AND user_id = ?", (external_id, user_id)).fetchone()
            if not ok and own_message_ok:
                ok = self.db.execute("SELECT 1 FROM conversation_thread WHERE user_id = ? AND channel_id = ? AND thread_ts = ?",
                                     (user_id, channel, ts)).fetchone() or \
                    self.db.execute("SELECT 1 FROM item WHERE user_id = ? AND external_id = ?", (user_id, external_id)).fetchone()
        if not ok:
            raise RelayError(403, "forbidden_thread", "not a message of this user")

    def _posted(self, user_id: str, external_id: str | None) -> None:
        if external_id:
            now = self.clock()
            with self.lock:
                self.db.execute("DELETE FROM posted WHERE created_at < ?", (now - POSTED_TTL,))
                self.db.execute("INSERT OR IGNORE INTO posted (external_id, user_id, created_at) VALUES (?, ?, ?)",
                                (external_id, user_id, now))

    def _slack(self, fn, *args):
        try:
            return fn(*args)
        except ChannelError as e:
            raise RelayError(502, "slack_error", str(e)) from None

    def reply(self, user_id: str, thread_ref: str, text: str, reply_to_ext: str | None, footer: str | None) -> dict:
        if not thread_ref or not isinstance(text, str):
            raise RelayError(400, "bad_request", "thread_ref and text required")
        channel, _, thread_ts = thread_ref.partition(":")
        self._check_conversation(user_id, channel, thread_ts)
        ext, _ = self._slack(self.slack.post, thread_ref, text, reply_to_ext, footer)
        self._posted(user_id, ext)
        return {"external_id": ext}

    def buttons(self, user_id: str, thread_ref: str, text: str, buttons) -> dict:
        ok = isinstance(buttons, list) and buttons and all(
            isinstance(row, list) and row and all(isinstance(b, list) and len(b) == 2 and all(isinstance(x, str) for x in b)
                                                  for b in row) for row in buttons)
        if not thread_ref or not isinstance(text, str) or not ok:
            raise RelayError(400, "bad_request", "thread_ref, text and buttons [[[label, value]]] required")
        channel, _, thread_ts = thread_ref.partition(":")
        self._check_conversation(user_id, channel, thread_ts)
        ext = self._slack(self.slack.post_buttons, channel, text, [[tuple(b) for b in r] for r in buttons], thread_ts or None)
        self._posted(user_id, ext)
        return {"external_id": ext}

    def edit(self, user_id: str, external_id: str, text: str) -> dict:
        if not external_id or ":" not in external_id or not isinstance(text, str):
            raise RelayError(400, "bad_request", "external_id and text required")
        self._check_message(user_id, external_id)
        self._slack(self.slack.update, external_id, text)
        return {}

    def ephemeral(self, user_id: str, channel: str, text: str) -> dict:
        """기기 주인에게만 보이는 글 (받는 사람은 항상 그 사람)."""
        if not channel or not isinstance(text, str):
            raise RelayError(400, "bad_request", "channel and text required")
        self._check_conversation(user_id, channel)
        self._slack(self.slack.ephemeral, channel, user_id, text)
        return {}

    def react(self, user_id: str, external_id: str, emoji: str) -> dict:
        if not external_id or ":" not in external_id or not emoji:
            raise RelayError(400, "bad_request", "external_id and emoji required")
        self._check_message(user_id, external_id, own_message_ok=True)
        self._slack(self.slack.react, external_id, emoji)
        return {}

    def upload(self, user_id: str, thread_ref: str, filename: str, data: bytes, reply_to_ext: str | None) -> dict:
        if not thread_ref or not filename:
            raise RelayError(400, "bad_request", "thread_ref and filename required")
        channel, _, ts = thread_ref.partition(":")
        thread_ts = ts or (reply_to_ext.partition(":")[2] if reply_to_ext else "") or None
        self._check_conversation(user_id, channel, thread_ts or "")
        name = re.sub(r"[/\\\r\n]", "_", filename)[:200]
        return {"file_id": self._slack(self.slack.upload, channel, thread_ts, name, data)}

    # ---------- 사람 간 메시지 ----------

    def candidates(self, ref: str) -> list[tuple[str, str]]:
        """Slack 사용자 ID · 이메일 · 이름(@ 없이, 대소문자 무시) → 맞는 연결된 사람 [(user_id, name)].
        이름은 본인이 바꿀 수 있어서 기록한 이름이 맞는 사람의 지금 Slack 이름(표시·실명)도 맞아야 함 (users.info 캐시)."""
        ref = ref.strip()
        if "@" in ref.lstrip("@"):
            ref = self._user_by_email(ref)
        ref = ref.lstrip("@")
        with self.lock:
            if USER_ID_RE.fullmatch(ref):
                return [(u, n or u) for u, n in self.db.execute(
                    "SELECT user_id, name FROM member WHERE user_id = ? AND linked_at IS NOT NULL", (ref,)).fetchall()]
            rows = self.db.execute("SELECT user_id, name FROM member WHERE lower(name) = lower(?) "
                                   "AND linked_at IS NOT NULL", (ref,)).fetchall()
        out = []
        for uid, name in rows:
            try:
                current = _names_of(self._account(uid))
            except RelayError:  # Slack 장애면 기록한 이름으로
                current = {(name or "").lower()}
            if ref.lower() in current:
                out.append((uid, name or uid))
        return out

    def resolve_user(self, ref: str) -> tuple[str, str] | None:
        """정확히 한 사람에게만 맞을 때 (user_id, name). 같은 이름이 여럿이면 None (ID·이메일로 보내야 함)."""
        found = self.candidates(ref)
        return found[0] if len(found) == 1 else None

    def _user_by_email(self, email: str) -> str:
        try:
            return (self.slack.call("users.lookupByEmail", {"email": email}).get("user") or {}).get("id") or ""
        except ChannelError as e:
            if "missing_scope" in str(e):
                raise RelayError(400, "email_unsupported", "email lookup needs the users:read.email scope on the relay "
                                                           "bot token — use a Slack ID or name") from None
            if "users_not_found" in str(e):
                return ""
            raise RelayError(502, "slack_error", str(e)) from None

    def lookup(self, ref) -> dict:
        """받는 사람 확인 (정책 판정 없이 대상만). 보내기 전 미리보기에 실제 Slack ID·이메일을 보이려고 씀."""
        if not isinstance(ref, str) or not ref.strip():
            raise RelayError(400, "bad_request", "to required")
        found = self.candidates(ref)
        if len(found) != 1:
            e = RelayError(404, "user_unknown", "no single linked user by that name, email or ID")
            e.extra = {"candidates": len(found)}
            raise e
        uid, name = found[0]
        try:
            email = (self._account(uid).get("profile") or {}).get("email")
        except RelayError:
            email = None
        return {"user_id": uid, "name": name, **({"email": email} if email else {})}

    def gate(self, user_id: str, rid: str, *, own_agent: bool = False) -> None:
        """이 사람에게 지금 보내도 되는지 (/v1/send·/v1/messages 공용). 안 되면 RelayError."""
        if rid == user_id and not own_agent:
            raise RelayError(400, "bad_request", "cannot send to yourself")
        self.throttle("send_to", f"{user_id}>{rid}")
        with self.lock:
            self.check_hold_limit(rid)
        if self.peer_policy and not self.peer_policy.allows(user_id, self._account(user_id), self._own_team()):
            raise RelayError(403, "not_allowed", "blocked by the relay peer policy")
        if not self._recipient_allows(rid, user_id):
            raise RelayError(403, "not_allowed", "the recipient does not accept messages from you")

    def check_hold_limit(self, rid: str) -> None:
        """lock 안에서 확인. Slack 호출 중 다른 요청이 들어올 수 있어 저장 직전에도 확인함."""
        held = self.db.execute("SELECT COUNT(*) FROM hold WHERE user_id = ?", (rid,)).fetchone()[0] + self.messages.held(rid)
        if held + self._posting.get(rid, 0) >= self.hold_max:
            raise RelayError(429, "rate_limited", "the recipient has too many messages waiting for approval",
                             retry_after=int(self.item_ttl))

    def may_send(self, user_id: str, rid: str) -> bool:
        """정책만 봄 (횟수를 세지 않음). 목록·공개키를 보여 줄지 정할 때."""
        with self.lock:
            linked = self.db.execute("SELECT 1 FROM member WHERE user_id = ? AND linked_at IS NOT NULL", (rid,)).fetchone()
        return bool(linked) and self._recipient_allows(rid, user_id) and (
            not self.peer_policy or self.peer_policy.allows(user_id, self._account(user_id), self._own_team()))

    def send(self, who: messages.Caller, to: str, text: str, footer: str | None) -> dict:
        """받는 사람(to) 정책과 서버 정책(있으면)을 둘 다 통과한 경우에만 (docs/spec/relay-v1.md#사람-간-메시지)."""
        if not to or not isinstance(text, str) or not text.strip():
            raise RelayError(400, "bad_request", "to and text required")
        if len(text) > SEND_TEXT_MAX:
            raise RelayError(400, "bad_request", f"text over {SEND_TEXT_MAX} characters")
        user_id = who.user
        self.throttle("send", user_id)
        target = self.resolve_user(to)
        if not target:
            raise RelayError(404, "user_unknown", "no linked user by that name or ID")
        rid, _ = target
        self.gate(user_id, rid)
        sender_name = self.slack.user_name(user_id)
        if local := self._send_local(who, rid, text, sender_name):
            return local
        dm = self._dm(rid)
        try:  # 사칭을 알아보기 쉽게 이메일도 (users:read.email 스코프가 있을 때만 옴)
            email = (self._account(user_id).get("profile") or {}).get("email")
        except RelayError:
            email = None
        shown = f"{user_id}, {email}" if email else user_id
        if local := self._send_local(who, rid, text, sender_name):  # Slack 을 부르는 사이에 바꿈
            return local
        # 상한을 넘긴 요청의 본문이 Slack 에 올라가지 않도록 게시 전에 한 자리 확보
        with self.lock:
            self.check_hold_limit(rid)
            self._posting[rid] = self._posting.get(rid, 0) + 1
        try:
            # 머리는 마크다운 → mrkdwn 변환을 거치므로 <@ID> 멘션 대신 이름·ID 를 글자로 씀. 본문은 보고 승인할 글이라 글자 그대로
            ext, ts = self._slack(self.slack.post, dm, f"📨 {sender_name} ({shown}) 이 stoner 로 보냄\n{literal(text)}", None, footer)
            item = Inbound(channel="slack", external_id=ext, thread_ref=ext, author_id=user_id, author_name=sender_name,
                           text=text, reply_to_ext=None, forwarded=False, private=True, home_ref=dm, peer=True, approved=True)
            hold_id = secrets.token_hex(8)
            with self.messages.acting(who):
                self.db.execute("INSERT OR IGNORE INTO conversation (user_id, channel_id) VALUES (?, ?)", (rid, dm))
                self.db.execute("INSERT INTO hold (id, user_id, sender, data, created_at) VALUES (?, ?, ?, ?, ?)",
                                (hold_id, rid, user_id, _item_data(item), self.clock()))
        finally:
            with self.lock:
                self._posting[rid] -= 1
                if not self._posting[rid]:
                    del self._posting[rid]
        buttons = [[("✅ 승인 → 내 dispatcher", f"pq:{hold_id}:a"), ("✖ 거절", f"pq:{hold_id}:r"),
                    ("⛔ 차단", f"pq:{hold_id}:b")]]
        button_ext = self._slack(self.slack.post_buttons, dm, f"승인 전에는 어느 에이전트 세션에도 전달하지 않음 · "
                                 f"{int(self.item_ttl // 3600)}시간 안에 답이 없으면 자동 거절", buttons, ts)
        with self.lock:
            self.db.execute("UPDATE hold SET button_ext = ? WHERE id = ?", (button_ext, hold_id))
        return {"external_id": ext, "user_id": rid}

    def _send_local(self, who: messages.Caller, rid: str, text: str, name: str) -> dict | None:
        """받는 사람이 자기 PC 에서 승인하면 Slack 에 본문을 올리지 않고 그 기기로. 아니면 None."""
        with self.messages.acting(who):
            if not self.allows_now(rid, who.user):
                raise RelayError(403, "not_allowed", "the recipient does not accept messages from you")
            row = self.messages.hold_local(who.user, rid, text, name)
        if not row:
            return None
        self.messages.held_notice(who, row, text)
        return {"external_id": f"m:{row['id']}", "user_id": rid}

    def _dm(self, user_id: str) -> str:
        with self.lock:
            row = self.db.execute("SELECT dm_channel FROM member WHERE user_id = ?", (user_id,)).fetchone()
        if row and row[0]:
            return row[0]
        dm = (self._slack(self.slack.call, "conversations.open", {"users": user_id}).get("channel") or {}).get("id")
        if not dm:
            raise RelayError(502, "slack_error", "conversations.open: no channel")
        with self.lock:
            self.db.execute("UPDATE member SET dm_channel = ? WHERE user_id = ?", (dm, user_id))
        return dm

    def answer_hold(self, presser: str, hold_id: str, choice: str, channel: str) -> None:
        """보류한 사람 간 메시지의 버튼. 받는 사람 본인이 누른 것만 처리 (보낸 사람·다른 사람은 무시).
        a: 그 사람 대기열에 넣음 (approved) / r: 버림 / b: 버리고 받는 사람 정책으로 막음. 보낸 사람에게는 전달 여부만 알림.
        본문을 올린 뒤 승인 위치가 local 로 바뀌었으면 a 는 여기서 확정하지 않고 그 PC 로 넘김 (기기마다 따로 전달되지 않게)."""
        with self.lock:
            row = self.db.execute("SELECT user_id, sender, data, button_ext FROM hold WHERE id = ?", (hold_id,)).fetchone()
        if not row or row[0] != presser:
            return
        rid, sender, data, button_ext = row
        item = json.loads(data)
        name, text, moved = item.get("author_name") or sender, item.get("text") or "", None
        if choice == "b":  # 먼저 막음 → 여기서 멈춰도 메시지는 그대로 남아 다시 누를 수 있음
            self.peer(rid, {"deny_add": [sender], "allow_remove": [sender]})
        self.expire_holds()  # 기한이 지난 버튼은 여기서 거절로 닫힘
        with self.cond, self.db.tx():
            if not self.db.execute("DELETE FROM hold WHERE id = ? AND created_at >= ?", (hold_id, self.clock() - self.item_ttl)).rowcount:
                return
            if choice == "a" and not (moved := self.messages.hold_local(sender, rid, text, name)):
                m = Inbound(channel="slack", **item)
                self.put_item(rid, m, m.home_ref or channel)
                self.cond.notify_all()
        if moved:
            self.messages.held_notice(messages.Caller(sender), moved, text)
            done = messages.MOVED
        elif choice == "a":
            done = f"✅ 승인함 → 내 dispatcher 로 전달 ({name})"
            self._tell_sender(sender, rid, text, approved=True)
        else:
            done = f"⛔ {name} 차단함 (blacklist 에 넣음)" if choice == "b" else "✖ 거절함"
            self._tell_sender(sender, rid, text)
        if button_ext:
            try:
                self.slack.update(button_ext, done)
            except ChannelError as e:
                log(f"slack update failed: {e}")

    def _tell_sender(self, sender: str, rid: str, text: str, approved: bool = False) -> None:
        """받는 사람이 [승인] 하면 '그 사람 dispatcher 로 전달', 아니면 거절·차단·만료를 구분하지 않고 '넘기지 않음' 만 알림
        (차단 여부를 드러내지 않음). 본문은 보낼 때 이미 받는 사람 Slack DM 에 올라가므로 '전달되지 않음' 이라고 하지 않음
        (#286: 상대는 메시지를 읽었는데 3일 뒤 '전달되지 않음' 경고가 와 잘못 알림)."""
        first = " ".join(text.split())[:80]
        name = self.slack.user_name(rid)
        if approved:
            head = f"📬 {name} 이 승인함 → 그 사람 dispatcher 로 전달됨"
        else:
            head = (f"📭 {name} 이 이 메시지를 자기 dispatcher 로 넘기지 않음 "
                    f"(거절 또는 {int(self.item_ttl // 3600)}시간 안에 승인 없음). "
                    f"본문은 그 사람 Slack DM 에 올라가 있었음 — 읽었는지는 알 수 없음")
        try:
            self.slack.post(self._dm(sender), f"{head}\n> {first}", None)
        except (ChannelError, RelayError) as e:
            log(f"sender notice failed: {e}")

    def expire_holds(self) -> int:
        """보관 기간이 지난 보류 메시지를 자동 거절."""
        with self.lock:
            rows = self.db.execute("SELECT id, user_id, sender, data, button_ext FROM hold WHERE created_at < ?",
                                   (self.clock() - self.item_ttl,)).fetchall()
            for r in rows:
                self.db.execute("DELETE FROM hold WHERE id = ?", (r[0],))
        for _, rid, sender, data, button_ext in rows:
            self._tell_sender(sender, rid, json.loads(data).get("text") or "")
            if button_ext:
                try:
                    self.slack.update(button_ext, "⌛ 답이 없어 자동 거절함")
                except ChannelError as e:
                    log(f"slack update failed: {e}")
        return len(rows)

    def _own_team(self) -> str:
        self._slack(self.bot_user)
        return self._team

    def _account(self, user_id: str, soft: bool = False) -> dict:
        """users.info 의 user (account_ttl 캐시). 이메일은 users:read.email 스코프가 있어야 profile.email 에 옴.
        soft: Slack 이 실패하면 마지막 값(없으면 {})을 돌려주고 ACCOUNT_RETRY 동안 다시 묻지 않음 — Slack 장애로 전원이 끊기지 않게."""
        now = self.clock()
        cached = self._accounts.get(user_id)
        if cached and now - cached[0] < self.account_ttl:
            return cached[1]
        try:
            account = self._slack(self.slack.call, "users.info", {"user": user_id}).get("user") or {}
        except RelayError:
            if not soft:
                raise
            last = cached[1] if cached else {}
            self._accounts[user_id] = (now - self.account_ttl + ACCOUNT_RETRY, last)
            return last
        _trim(self._accounts, lambda v: now - v[0] < self.account_ttl)
        self._accounts[user_id] = (now, account)
        prof = account.get("profile") or {}
        if name := prof.get("display_name") or account.get("name") or prof.get("real_name"):
            with self.lock:  # 기록한 이름을 지금 Slack 이름으로 (link 때 한 번만 쓰면 바꾼 이름이 계속 남음)
                self.db.execute("UPDATE member SET name = ? WHERE user_id = ?", (name, user_id))
        return account

    def _recipient_allows(self, rid: str, sender: str) -> bool:
        """받는 사람 정책. blacklist(기본): deny 목록에 없으면 허용 / whitelist: allow 목록에 있어야 허용."""
        with self.lock:
            return self.allows_now(rid, sender)

    def allows_now(self, rid: str, sender: str) -> bool:
        """_recipient_allows 와 같음. lock 안에서."""
        row = self.db.execute("SELECT mode FROM peer_mode WHERE user_id = ?", (rid,)).fetchone()
        if (row[0] if row else "blacklist") == "whitelist":
            return bool(self.db.execute("SELECT 1 FROM allow WHERE user_id = ? AND allowed_user = ?", (rid, sender)).fetchone())
        return not self.db.execute("SELECT 1 FROM deny WHERE user_id = ? AND denied_user = ?", (rid, sender)).fetchone()

    def _resolve_refs(self, refs) -> list[str]:
        if not isinstance(refs, list) or not all(isinstance(r, str) for r in refs):
            raise RelayError(400, "bad_request", "user refs must be a list of strings")
        out = []
        for ref in refs:
            target = self.resolve_user(ref) or ((ref.strip(), ref.strip()) if USER_ID_RE.fullmatch(ref.strip()) else None)
            if not target:
                raise RelayError(404, "user_unknown", f"unknown user: {ref[:40]}")
            out.append(target[0])
        return out

    def _list(self, table: str, column: str, user_id: str) -> list[dict]:
        rows = self.db.execute(f"SELECT a.{column}, m.name FROM {table} a LEFT JOIN member m ON m.user_id = a.{column} "
                               f"WHERE a.user_id = ? ORDER BY a.{column}", (user_id,)).fetchall()
        return [{"user_id": u, "name": n or u} for u, n in rows]

    def allow(self, user_id: str, add: list, remove: list, who: messages.Caller | None = None) -> dict:
        """whitelist 목록 고치기 (옛 클라이언트용 경로, /v1/peer 의 allow_add·allow_remove 와 같음)."""
        return {"users": self.peer(user_id, {"allow_add": list(add), "allow_remove": list(remove)}, who)["allow"]}

    def peer(self, user_id: str, change: dict, who: messages.Caller | None = None) -> dict:
        """받는 사람 정책 보기·고치기. change: mode?, allow_add·allow_remove·deny_add·deny_remove? (이름|ID 목록).
        who: 토큰으로 온 요청이면 꼭 넘길 것 (버튼으로 막을 때는 없음)."""
        mode = change.get("mode")
        if mode is not None and mode not in RECIPIENT_MODES:
            raise RelayError(400, "bad_request", f"mode: {' | '.join(RECIPIENT_MODES)}")
        ops = {k: self._resolve_refs(change.get(k) or []) for k in ("allow_add", "allow_remove", "deny_add", "deny_remove")}
        with self.messages.acting(who):
            if mode:
                self.db.execute("INSERT INTO peer_mode (user_id, mode) VALUES (?, ?) ON CONFLICT(user_id) "
                                "DO UPDATE SET mode = excluded.mode", (user_id, mode))
            for table, column, key in (("allow", "allowed_user", "allow"), ("deny", "denied_user", "deny")):
                for uid in ops[f"{key}_add"]:
                    self.db.execute(f"INSERT OR IGNORE INTO {table} (user_id, {column}) VALUES (?, ?)", (user_id, uid))
                for uid in ops[f"{key}_remove"]:
                    self.db.execute(f"DELETE FROM {table} WHERE user_id = ? AND {column} = ?", (user_id, uid))
            row = self.db.execute("SELECT mode FROM peer_mode WHERE user_id = ?", (user_id,)).fetchone()
            return {"mode": row[0] if row else "blacklist", "allow": self._list("allow", "allowed_user", user_id),
                    "deny": self._list("deny", "denied_user", user_id)}


def log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}", file=sys.stderr, flush=True)


# ---------- HTTP ----------

def verify_slack_signature(secret: str, timestamp: str, body: bytes, signature: str, now: float) -> bool:
    """Events API 서명 (v0). 5분 넘은 요청은 재전송 공격으로 보고 거부."""
    try:
        if abs(now - int(timestamp)) > 300:
            return False
    except (TypeError, ValueError):
        return False
    expected = "v0=" + hmac.new(secret.encode(), f"v0:{timestamp}:".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature or "")


class Handler(BaseHTTPRequestHandler):
    server_version = "stoner-relay/1"
    protocol_version = "HTTP/1.1"
    relay: Relay
    signing_secret: str | None = None
    trusted_proxies: tuple = ()
    timeout = CONN_TIMEOUT  # 헤더·본문을 보내다 멈춘 연결이 스레드를 계속 잡지 않게 (StreamRequestHandler 가 소켓에 걺)
    _link_failures: dict[str, list[float]] = {}
    _fail_lock = threading.Lock()

    def log_message(self, fmt, *args):  # 기본 로그는 매 요청을 찍음. 오류만 남김 (헤더·토큰은 원래 안 찍힘)
        pass

    def _send(self, status: int, body: dict, retry_after: int | None = None) -> None:
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if retry_after:
            self.send_header("Retry-After", str(retry_after))
        self.send_header("Content-Length", str(len(data)))
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def _body(self, limit: int) -> bytes:
        if self.headers.get("Content-Length") is None:
            raise RelayError(411, "length_required")
        try:
            n = int(self.headers["Content-Length"])
        except ValueError:
            raise RelayError(400, "bad_request", "bad Content-Length") from None
        if n > limit:
            raise RelayError(413, "too_large", f"body over {limit} bytes")
        self._read = True
        body = self.rfile.read(n)
        if self._who:  # 본문을 천천히 보내는 사이에 폐기된 토큰
            with self.relay.lock:
                self.relay.messages.connected(self._who)
        return body

    def _drain(self) -> None:
        """본문을 읽기 전에 끝난 요청(인증 실패 등)의 남은 본문을 처리. 그대로 두면 keep-alive 연결에서 다음 요청 줄
        앞에 붙어 501 이 남 (앞단 프록시가 연결을 재사용). 작으면 읽어 버리고, 크거나 길이를 모르면 연결을 닫음."""
        if self._read:
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if self.headers.get("Transfer-Encoding") or not 0 <= n <= JSON_MAX:
            self.close_connection = True
        elif n:
            self.rfile.read(n)

    def _json(self) -> dict:
        try:
            data = json.loads(self._body(JSON_MAX) or b"{}")
        except ValueError:
            raise RelayError(400, "bad_request", "invalid JSON") from None
        if not isinstance(data, dict):
            raise RelayError(400, "bad_request", "JSON object required")
        return data

    def _caller(self) -> messages.Caller:
        auth = self.headers.get("Authorization") or ""
        # 앞단 프록시가 붙인 마지막 X-Forwarded-For 가 실제 접속 주소. 기록·로그용이라 위조돼도 그 요청자 자신의 기록만 틀어짐
        ip = (self.headers.get("X-Forwarded-For") or "").rpartition(",")[2].strip() or self.client_address[0]
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else None
        if found := self.relay.auth(token, ip[:64]):
            self._who = messages.Caller(found[0], None, found[1], _hash(token))
            return self._who
        if found := self.relay.messages.auth(token):
            self._who = messages.Caller(*found, token=_hash(token))
            return self._who
        raise RelayError(401, "unauthorized", "missing or invalid token")

    def _user(self) -> str:
        """기기 토큰만. 에이전트 토큰은 자기 메시지·키·상태 경로 말고는 모두 403."""
        who = self._caller()
        if who.agent:
            raise RelayError(403, "forbidden_agent", "not available to an agent token")
        return who.user

    def _trusted(self, ip: str) -> bool:
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return False
        return any(addr in net for net in self.trusted_proxies)

    def _client_ip(self) -> str:
        """접속 주소가 신뢰하는 프록시(STONER_RELAY_TRUSTED_PROXIES)일 때만 X-Forwarded-For 를 오른쪽부터 보고 첫 비신뢰 주소를 씀.
        그 밖에는 헤더를 무시 (아무나 위조할 수 있음)."""
        ip = self.client_address[0]
        if not self._trusted(ip):
            return ip
        for hop in reversed([h.strip() for h in (self.headers.get("X-Forwarded-For") or "").split(",") if h.strip()]):
            if not self._trusted(hop):
                return hop[:64]
            ip = hop
        return ip

    def _rate_check(self) -> None:
        ip, now = self._client_ip(), time.monotonic()
        with self._fail_lock:
            recent = [t for t in self._link_failures.get(ip, []) if now - t < LINK_FAIL_WINDOW]
            self._link_failures[ip] = recent
            if len(recent) >= LINK_FAIL_MAX:
                raise RelayError(429, "rate_limited", "too many failed link attempts", retry_after=LINK_FAIL_WINDOW)

    def _rate_fail(self) -> None:
        now = time.monotonic()
        with self._fail_lock:
            _trim(self._link_failures, lambda v: v and now - v[-1] < LINK_FAIL_WINDOW)
            self._link_failures.setdefault(self._client_ip(), []).append(now)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _dispatch(self, method: str) -> None:
        url = urllib.parse.urlsplit(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        self._read, self._who = False, None
        try:
            result = self._route(method, url.path, q)
        except RelayError as e:
            self._drain()
            self._send(e.status, {"error": e.code, "message": e.message, **getattr(e, "extra", {})}, e.retry_after)
        except Exception as e:  # 요청 하나의 실패가 서버를 멈추지 않게. 내부 문구는 응답에 넣지 않음
            log(f"internal error {method} {url.path}: {type(e).__name__}: {e}")
            self._drain()
            self._send(500, {"error": "internal", "message": "internal error"})
        else:
            self._drain()
            self._send(200, result)

    def _route(self, method: str, path: str, q: dict) -> dict:
        r = self.relay
        match method, path:
            case "GET", "/healthz":
                return {"ok": True}
            case "POST", "/v1/link":
                self._rate_check()
                data = self._json()
                if not isinstance(data.get("code"), str):
                    raise RelayError(400, "bad_request", "code required")
                try:
                    return r.link(data["code"], str(data.get("device") or "")[:80])
                except RelayError as e:
                    if e.status in (404, 409, 410):
                        self._rate_fail()
                    raise
            case "GET", "/v1/me":
                return r.me(self._user())
            case "GET", "/v1/devices":
                return r.devices(self._user(), self._who.device)
            case "POST", "/v1/devices/revoke":
                user = self._user()
                d = self._json()
                return r.revoke(user, self._who.device, d.get("id"), d.get("all_others") is True, self._who)
            case "POST", "/v1/rotate":
                who = self._caller()
                return r.messages.rotate(who) if who.agent else r.rotate(who)
            case "GET", "/v1/agents":
                who = self._caller()
                r.throttle("write", who.user)
                return r.messages.agents(who, q.get("user"))
            case "POST", "/v1/agents":
                self._user()
                d = self._json()
                return r.messages.add_agent(self._who, d.get("name"), d.get("kind"), d.get("description"))
            case "POST", "/v1/agents/revoke":
                self._user()
                return r.messages.revoke_agent(self._who, self._json().get("name"))
            case "GET", "/v1/keys":
                who = self._caller()
                r.throttle("write", who.user)
                return r.messages.get_key(who, q.get("user"), q.get("agent"))
            case "POST", "/v1/keys":
                who = self._caller()
                d = self._json()
                return r.messages.put_key(who, d.get("sign"), d.get("seal"))
            case "POST", "/v1/approval":
                self._user()
                return r.messages.approval(self._who, self._json().get("place"))
            case "POST", "/v1/messages":
                who = self._caller()
                return r.messages.send(who, self._json())
            case "GET", "/v1/agent/inbox":
                who = self._caller()
                if not who.agent:
                    raise RelayError(403, "forbidden_device", "agent token required")
                return r.agent_inbox(who, q.get("cursor", "0"), self._timeout(q))
            case "GET", "/v1/inbox":
                user = self._user()
                return r.inbox(user, q.get("cursor", "0"), self._timeout(q), self._who.device, self._who)
            case "POST", "/v1/reply":
                user = self._user()
                r.throttle("write", user)
                d = self._json()
                return r.reply(user, d.get("thread_ref"), d.get("text"), d.get("reply_to_ext"), d.get("footer"))
            case "POST", "/v1/react":
                user = self._user()
                r.throttle("write", user)
                d = self._json()
                return r.react(user, d.get("external_id"), d.get("emoji"))
            case "POST", "/v1/buttons":
                user = self._user()
                r.throttle("write", user)
                d = self._json()
                return r.buttons(user, d.get("thread_ref"), d.get("text"), d.get("buttons"))
            case "POST", "/v1/edit":
                user = self._user()
                r.throttle("write", user)
                d = self._json()
                return r.edit(user, d.get("external_id"), d.get("text"))
            case "POST", "/v1/ephemeral":
                user = self._user()
                r.throttle("write", user)
                d = self._json()
                return r.ephemeral(user, d.get("channel"), d.get("text"))
            case "POST", "/v1/file":
                user = self._user()
                r.throttle("file", user)
                return r.upload(user, q.get("thread_ref", ""), q.get("filename", ""), self._body(FILE_MAX),
                                q.get("reply_to_ext") or None)
            case "POST", "/v1/send":
                self._user()
                d = self._json()
                return r.send(self._who, d.get("to"), d.get("text"), d.get("footer"))
            case "GET", "/v1/resolve":
                r.throttle("write", self._user())
                return r.lookup(q.get("to"))
            case "GET", "/v1/peer":
                return r.peer(self._user(), {})
            case "POST", "/v1/peer":
                user = self._user()
                return r.peer(user, self._json(), self._who)
            case "GET", "/v1/allow":
                return r.allow(self._user(), [], [])
            case "POST", "/v1/allow":
                user = self._user()
                d = self._json()
                add, remove = d.get("add") or [], d.get("remove") or []
                if not isinstance(add, list) or not isinstance(remove, list):
                    raise RelayError(400, "bad_request", "add and remove must be lists")
                return r.allow(user, add, remove, self._who)
            case "POST", "/slack/events":
                return self._slack_events()
            case "POST", "/slack/commands":
                return self._slack_commands()
            case "POST", "/slack/interactive":
                return self._slack_interactive()
        if found := MESSAGE_PATH.fullmatch(path):
            if method == "GET" and not found.group(2):
                return r.messages.state(self._caller(), found.group(1))
            if method == "POST" and found.group(2):
                who = self._caller()
                r.throttle("write", who.user)
                d = self._json()
                return r.messages.set_state(who, found.group(1), d.get("state"), d.get("round"))
        raise RelayError(404, "not_found", f"{method} {path}")

    @staticmethod
    def _timeout(q: dict) -> float:
        try:
            return float(q.get("timeout", 0))
        except ValueError:
            raise RelayError(400, "bad_request", "timeout must be a number") from None

    def _signed_body(self) -> bytes:
        if not self.signing_secret:
            raise RelayError(404, "not_found", "Events API disabled")
        body = self._body(JSON_MAX)
        if not verify_slack_signature(self.signing_secret, self.headers.get("X-Slack-Request-Timestamp", ""), body,
                                      self.headers.get("X-Slack-Signature", ""), time.time()):
            raise RelayError(401, "bad_signature", "invalid Slack signature")
        return body

    def _slack_commands(self) -> dict:
        """slash command (form 인코딩). 응답 본문 {"text"} 가 명령을 친 사람에게만 보임."""
        form = urllib.parse.parse_qs(self._signed_body().decode("utf-8", "replace"))
        text = self.relay.handle_command({k: v[0] for k, v in form.items()})
        return {"text": text} if text else {}

    def _slack_interactive(self) -> dict:
        """버튼 누름 (form 인코딩 payload=JSON). 3초 안에 빈 응답, 처리는 따로."""
        form = urllib.parse.parse_qs(self._signed_body().decode("utf-8", "replace"))
        try:
            payload = json.loads((form.get("payload") or ["{}"])[0])
        except ValueError:
            raise RelayError(400, "bad_request", "invalid payload") from None
        if isinstance(payload, dict):
            threading.Thread(target=self.relay.handle_action, args=(payload,), daemon=True).start()
        return {}

    def _slack_events(self) -> dict:
        body = self._signed_body()
        try:
            payload = json.loads(body)
        except ValueError:
            raise RelayError(400, "bad_request", "invalid JSON") from None
        if payload.get("type") == "url_verification":
            return {"challenge": payload.get("challenge")}
        if payload.get("type") == "event_callback" and isinstance(payload.get("event"), dict):
            # Slack 은 3초 안에 응답을 바람. 처리(코드 답장·이름 조회)는 따로
            threading.Thread(target=self.relay.handle_event, args=(payload["event"], payload.get("event_id")),
                             daemon=True).start()
        return {}


_BUSY = b'{"error": "busy", "message": "too many connections"}'


class _Server(ThreadingHTTPServer):
    """동시 연결 상한. 넘은 연결은 스레드를 만들지 않고 503 을 바로 쓰고 닫음."""
    daemon_threads = True

    def __init__(self, bind, handler, max_conn: int):
        super().__init__(bind, handler)
        self._slots = threading.BoundedSemaphore(max_conn)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            try:
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json\r\n"
                                b"Content-Length: %d\r\nConnection: close\r\n\r\n%s" % (len(_BUSY), _BUSY))
            except OSError:
                pass
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def parse_proxies(value: str) -> tuple:
    """쉼표로 나눈 CIDR·주소 → 네트워크 목록. 잘못된 값은 ValueError."""
    return tuple(ipaddress.ip_network(p.strip(), strict=False) for p in value.split(",") if p.strip())


def make_server(relay: Relay, bind: tuple[str, int], signing_secret: str | None = None, trusted_proxies: tuple = (),
                max_conn: int = MAX_CONN, conn_timeout: float = CONN_TIMEOUT) -> ThreadingHTTPServer:
    handler = type("RelayHandler", (Handler,), {"relay": relay, "signing_secret": signing_secret,
                                                "trusted_proxies": trusted_proxies, "timeout": conn_timeout,
                                                "_link_failures": {}, "_fail_lock": threading.Lock()})
    return _Server(bind, handler, max_conn)


def socket_mode_loop(relay: Relay, app: slack_mod.SlackWeb, stop: threading.Event, connect=None) -> None:
    """Socket Mode 로 이벤트를 받아 relay 에 넘김. 실패하면 늘어나는 간격으로 다시."""
    sm = (slack_mod.SocketMode(app, connect, on_command=relay.handle_command) if connect
          else slack_mod.SocketMode(app, on_command=relay.handle_command))
    backoff = 1
    while not stop.is_set():
        try:
            events, _ = sm.poll(5)
            backoff = 1
        except ChannelError as e:
            log(f"socket mode: {e}")
            stop.wait(backoff)
            backoff = min(backoff * 2, 60)
            continue
        for ev in events:
            try:
                relay.handle_action(ev) if ev.get("type") == "block_actions" else relay.handle_event(ev)
            except Exception as e:  # 이벤트 하나 때문에 받기가 멈추지 않게
                log(f"event error: {type(e).__name__}: {e}")
    sm.drop()
