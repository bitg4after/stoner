"""Slack 채널. 규격은 docs/spec/ingress-v1.md 의 Slack 절.

- 개인 앱 모드(slack_mode=app): 사람마다 자기 Slack 앱. Socket Mode(WebSocket)로 로컬 PC 가 직접 받음 → SlackApp
- 중계 서버 모드(slack_mode=relay): stoner.channels.slack.relay
Web API 호출·서식 변환·이벤트 해석·Socket Mode 는 relay 서버(stoner.relay)도 같이 씀. 의존성 없이 urllib."""
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from pathlib import Path

from stoner import i18n
from stoner.channels import ChannelError, Inbound, api_base as _api_base, keychain
from stoner.channels.telegram.bot import split_text
from stoner.channels.websocket import WebSocket, WebSocketError

NAME = "slack"
KEYCHAIN_BOT = "stoner.slack.bot"
KEYCHAIN_APP = "stoner.slack.app"
BOT_RE = re.compile(r"xoxb-[0-9A-Za-z-]{20,}")
APP_RE = re.compile(r"xapp-[0-9A-Za-z-]{20,}")
CHUNK = 2800           # section 블록 글자 상한(3000)보다 작게. 이스케이프로 늘어나는 몫을 남김
SECTION_LIMIT = 3000
MANIFEST = Path(__file__).with_name("manifest.json")
AUTH_HINT = "→ stoner channel setup slack --mode app"
LINK_COMMAND = "/stoner-link"  # manifest.json 의 slash command
# ingress.REACTIONS 의 이모지 → Slack 이모지 이름
EMOJI = {"👀": "eyes", "✍": "writing_hand", "👍": "+1", "👎": "-1"}
STATUS_NAMES = tuple(EMOJI.values())
_AUTH_ERRORS = ("invalid_auth", "not_authed", "token_revoked", "token_expired", "account_inactive")


_EN = {
    "app 모드는 연결 코드가 필요 없음. 이 대화의 user_id = {uid}\n허용 사용자 등록: `stoner config set slack_allowed_users {uid}`":
        "app mode needs no link code. Your user_id = {uid}\nAllow it: `stoner config set slack_allowed_users {uid}`",
}
t = i18n.translator(_EN)


def api_base() -> str:
    return _api_base("STONER_SLACK_API", "https://slack.com/api")


def bot_token() -> str | None:
    return os.environ.get("STONER_SLACK_BOT_TOKEN") or keychain.get(KEYCHAIN_BOT)


def app_token() -> str | None:
    return os.environ.get("STONER_SLACK_APP_TOKEN") or keychain.get(KEYCHAIN_APP)


# ---------- 서식 ----------

def escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def unescape(s: str) -> str:
    return s.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_CODE = re.compile(r"`([^`\n]+)`")
_HEAD = re.compile(r"^#{1,6}\s+(.+)$")
_ITEM = re.compile(r"^(\s*)[-*]\s+(.*)$")


def _inline(line: str) -> str:
    """이스케이프한 뒤 **굵게** → *굵게*. `코드` 안은 이스케이프만."""
    out, last = [], 0
    for m in _CODE.finditer(line):
        out.append(_BOLD.sub(r"*\1*", escape(line[last:m.start()])))
        out.append(f"`{escape(m.group(1))}`")
        last = m.end()
    out.append(_BOLD.sub(r"*\1*", escape(line[last:])))
    return "".join(out)


def render(text: str) -> str:
    """에이전트가 쓰는 간단한 마크다운을 Slack mrkdwn 으로. # 제목 → *굵게*, - 항목 → •, **굵게** → *굵게*,
    `코드`·``` 블록은 그대로(안은 이스케이프만). 모르는 문법은 글자 그대로 (&<> 만 이스케이프)."""
    lines, block = [], None
    for line in text.split("\n"):
        if line.strip().startswith("```"):
            if block is None:
                block = []
            else:
                lines.append("```\n" + escape("\n".join(block)) + "\n```")
                block = None
            continue
        if block is not None:
            block.append(line)
        elif m := _HEAD.match(line):
            lines.append(f"*{_inline(m.group(1))}*")
        elif m := _ITEM.match(line):
            lines.append(f"{m.group(1)}• {_inline(m.group(2))}")
        else:
            lines.append(_inline(line))
    if block is not None:  # 닫히지 않은 블록 (나눠 보낸 경우 등)
        lines.append("```\n" + escape("\n".join(block)) + "\n```")
    return "\n".join(lines)


def ts_key(ts: str) -> tuple[int, int]:
    """Slack ts("1700000000.000100") 비교용. float 는 16자리라 끝자리가 뭉개질 수 있음."""
    a, _, b = ts.partition(".")
    return int(a or 0), int(b or 0)


# ---------- 이벤트 ----------

def parse_event(event: dict, bot_user: str | None) -> Inbound | None:
    """봇에게 온 DM(message.im)과 채널의 @멘션(app_mention)만. 봇 글·편집·삭제 등은 None.
    private 는 "봇에게 직접 건 말" (DM 또는 @멘션) 이라는 뜻으로 씀. 회신은 그 메시지의 스레드로."""
    etype = event.get("type") if isinstance(event, dict) else None
    if etype not in ("message", "app_mention"):
        return None
    if event.get("bot_id") or event.get("subtype") not in (None, "file_share", "thread_broadcast"):
        return None
    user, channel, ts = event.get("user"), event.get("channel"), event.get("ts")
    if not (user and channel and ts) or (bot_user and user == bot_user):
        return None
    if etype == "message" and event.get("channel_type") != "im":
        return None
    text = event.get("text") or ""
    if etype == "app_mention" and bot_user:
        text = re.sub(rf"<@{re.escape(bot_user)}(\|[^>]*)?>", "", text, count=1).strip()
    thread_ts = event.get("thread_ts")
    return Inbound(
        channel=NAME,
        external_id=f"{channel}:{ts}",
        thread_ref=f"{channel}:{thread_ts or ts}",
        author_id=user,
        author_name=user,
        text=unescape(text),
        reply_to_ext=f"{channel}:{thread_ts}" if thread_ts and thread_ts != ts else None,
        forwarded=any(isinstance(a, dict) and a.get("is_share") for a in event.get("attachments") or []),
        private=True,
        home_ref=channel,
    )


def parse_action(payload: dict) -> Inbound | None:
    """버튼 누름(block_actions). Telegram callback_query 와 같은 모양으로 넘김: text=버튼 값, reply_to_ext=버튼 메시지,
    callback_id='채널:누른 사람' (결과를 그 사람에게만 보이게 알릴 때 씀). 허용 여부는 ingress 가 판정."""
    if not isinstance(payload, dict) or payload.get("type") != "block_actions":
        return None
    user = (payload.get("user") or {}).get("id")
    container = payload.get("container") or {}
    channel = (payload.get("channel") or {}).get("id") or container.get("channel_id")
    msg_ts = container.get("message_ts") or (payload.get("message") or {}).get("ts")
    # 스레드 안 버튼이면 대화 = 그 스레드 (직접 연결이 스레드 단위). 스레드 부모 글은 thread_ts 가 자기 ts 라 채널로 둠
    thread_ts = container.get("thread_ts") or (payload.get("message") or {}).get("thread_ts")
    actions = payload.get("actions") or []
    act = actions[0] if actions and isinstance(actions[0], dict) else {}
    if not (user and channel and msg_ts and act.get("value")):
        return None
    return Inbound(
        channel=NAME,
        external_id=f"cb:{channel}:{act.get('action_ts') or payload.get('trigger_id') or msg_ts}",
        thread_ref=f"{channel}:{thread_ts}" if thread_ts and thread_ts != msg_ts else channel,
        author_id=user,
        author_name=user,
        text=str(act["value"]),
        reply_to_ext=f"{channel}:{msg_ts}",
        forwarded=False,
        private=True,
        home_ref=channel,
        callback_id=f"{channel}:{user}",
    )


def button_fits(text: str) -> bool:
    """버튼 글 하나에 잘리지 않고 들어가는지. '&' 가 '&amp;' 가 되는 등 서식 변환으로 늘어난 뒤의 길이로 잼."""
    return len(render(text)) <= SECTION_LIMIT


def button_blocks(text: str, buttons: list[list[tuple[str, str]]]) -> list[dict]:
    """본문 section + 버튼 줄마다 actions 블록. 버튼 글자는 75자, 값은 2000자가 Slack 상한."""
    blocks: list[dict] = [{"type": "section", "text": {"type": "mrkdwn", "text": render(text)[:SECTION_LIMIT] or " "}}]
    for r, row in enumerate(buttons):
        blocks.append({"type": "actions", "elements": [
            {"type": "button", "text": {"type": "plain_text", "text": label[:75]}, "value": data[:2000],
             "action_id": f"stoner_{r}_{i}"} for i, (label, data) in enumerate(row)]})
    return blocks


# ---------- Web API ----------

class SlackWeb:
    """Slack Web API. 토큰은 load 로 다시 읽음 (없거나 거부되면 다음 호출 때). 오류 문구에 토큰을 넣지 않음."""

    def __init__(self, token: str | None, load=None, pattern: re.Pattern = BOT_RE, label: str = "bot"):
        self._token, self._load, self._pattern, self._label = token, load, pattern, label
        self._stale = False
        self._reacted: dict[str, str] = {}
        self._names: dict[str, str] = {}

    def _auth(self) -> str:
        if self._load and (self._stale or not self._token):
            self._token, self._stale = self._load(), False
        if not self._token:
            raise ChannelError(f"slack {self._label} 토큰 없음 {AUTH_HINT}")
        if not self._pattern.fullmatch(self._token):
            self._stale = True
            prefix = "xoxb-" if self._pattern is BOT_RE else "xapp-"
            raise ChannelError(f"slack {self._label} 토큰 모양이 아님 (길이 {len(self._token)}, '{prefix}…' 이어야 함) "
                               f"{AUTH_HINT}")
        return self._token

    def call(self, method: str, params: dict | None = None, timeout: float = 30) -> dict:
        token = self._auth()
        fields = {k: json.dumps(v) if isinstance(v, (dict, list, bool)) else str(v)
                  for k, v in (params or {}).items() if v is not None}
        req = urllib.request.Request(f"{api_base()}/{method}", data=urllib.parse.urlencode(fields).encode(),
                                     headers={"Authorization": f"Bearer {token}",
                                              "Content-Type": "application/x-www-form-urlencoded; charset=utf-8"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise ChannelError(f"slack {method}: rate limited (retry after {e.headers.get('Retry-After', '?')}s)") \
                    from None
            raise ChannelError(f"slack {method}: HTTP {e.code}") from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise ChannelError(f"slack {method}: {getattr(e, 'reason', None) or type(e).__name__}") from None
        if not isinstance(data, dict) or not data.get("ok"):
            err = data.get("error", "not ok") if isinstance(data, dict) else "not ok"
            if err in _AUTH_ERRORS:
                self._stale = True
                err = f"{err} {AUTH_HINT}"
            raise ChannelError(f"slack {method}: {err}")
        return data

    def user_name(self, user: str) -> str:
        """표시 이름 (users.info, 캐시). 못 읽으면 user ID 그대로."""
        if user not in self._names:
            try:
                u = self.call("users.info", {"user": user}).get("user") or {}
                prof = u.get("profile") or {}
                self._names[user] = prof.get("display_name") or u.get("name") or prof.get("real_name") or user
            except ChannelError:
                return user
        return self._names[user]

    def post(self, thread_ref: str, text: str, reply_to_ext: str | None, footer: str | None = None
             ) -> tuple[str | None, str | None]:
        """(보낸 첫 메시지 external_id, 스레드 ts). thread_ref 가 '채널:ts' 면 그 스레드, '채널' 이면 reply_to_ext 의 스레드,
        둘 다 없으면 새 글. 나눠 보내면 이어지는 조각은 첫 글의 스레드로 (요청 하나 = 스레드 하나).
        footer 는 마지막 조각 아래 context 블록 (작은 회색 글씨)."""
        channel, _, ts = thread_ref.partition(":")
        thread_ts = ts or (reply_to_ext.partition(":")[2] if reply_to_ext else "") or None
        parts = split_text(text, CHUNK)
        first = None
        for i, part in enumerate(parts):
            body = render(part) or " "
            params = {"channel": channel, "text": body, "unfurl_links": False, "unfurl_media": False,
                      "thread_ts": thread_ts}
            if footer and i == len(parts) - 1:
                if len(body) <= SECTION_LIMIT and body.strip():
                    params["blocks"] = [{"type": "section", "text": {"type": "mrkdwn", "text": body}},
                                        {"type": "context", "elements": [{"type": "mrkdwn", "text": escape(footer)}]}]
                else:
                    params["text"] = f"{body}\n\n_{escape(footer)}_"
            r = self.call("chat.postMessage", params)
            if first is None:
                first = f"{channel}:{r.get('ts')}"
            thread_ts = thread_ts or r.get("ts")
        return first, thread_ts

    def post_buttons(self, channel: str, text: str, buttons: list[list[tuple[str, str]]],
                     thread_ts: str | None = None) -> str:
        """버튼 달린 새 글 하나 (thread_ts 가 있으면 그 스레드에). 보낸 메시지의 external_id."""
        params = {"channel": channel, "text": render(text)[:SECTION_LIMIT] or " ",
                  "blocks": button_blocks(text, buttons), "unfurl_links": False, "unfurl_media": False}
        if thread_ts:
            params["thread_ts"] = thread_ts
        r = self.call("chat.postMessage", params)
        return f"{channel}:{r.get('ts')}"

    def update(self, external_id: str, text: str) -> None:
        """보낸 글 본문을 바꾸고 버튼을 내림 (blocks 를 본문 section 하나로 바꿈)."""
        channel, _, ts = external_id.partition(":")
        body = render(text)[:SECTION_LIMIT] or " "
        self.call("chat.update", {"channel": channel, "ts": ts, "text": body,
                                  "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": body}}]})

    def ephemeral(self, channel: str, user: str, text: str) -> None:
        """그 사람에게만 보이는 짧은 글 (버튼 누름 결과. Telegram 의 answerCallbackQuery 대신)."""
        self.call("chat.postEphemeral", {"channel": channel, "user": user, "text": render(text)[:SECTION_LIMIT]})

    def upload(self, channel: str, thread_ts: str | None, filename: str, data: bytes) -> str:
        """files.getUploadURLExternal → 받은 주소로 올림 → files.completeUploadExternal (스레드에 공유)."""
        r = self.call("files.getUploadURLExternal", {"filename": filename, "length": len(data)})
        url, file_id = r.get("upload_url"), r.get("file_id")
        if not url or not file_id:
            raise ChannelError("slack files.getUploadURLExternal: no upload_url")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/octet-stream"})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                resp.read()
        except urllib.error.HTTPError as e:
            raise ChannelError(f"slack upload: HTTP {e.code}") from None
        except (urllib.error.URLError, OSError) as e:  # upload_url 에 서명이 들어 있으므로 주소는 남기지 않음
            raise ChannelError(f"slack upload: {getattr(e, 'reason', None) or type(e).__name__}") from None
        self.call("files.completeUploadExternal", {"files": [{"id": file_id, "title": filename}],
                                                   "channel_id": channel, "thread_ts": thread_ts})
        return file_id

    def react(self, external_id: str, emoji: str) -> None:
        """처리 상태 반응을 바꿈. Slack 은 반응을 더하기만 하므로 앞서 단 상태 반응을 지움
        (프로세스가 다시 떠서 앞 반응을 모르면 다른 상태 반응을 모두 지워 봄. 없으면 no_reaction 이라 무시)."""
        channel, _, ts = external_id.partition(":")
        name = EMOJI.get(emoji, emoji)
        prev = self._reacted.get(external_id)
        olds = [prev] if prev else ([] if name == EMOJI["👀"] else [n for n in STATUS_NAMES if n != name])
        for old in olds:
            if old and old != name:
                try:
                    self.call("reactions.remove", {"channel": channel, "timestamp": ts, "name": old})
                except ChannelError:
                    pass
        try:
            self.call("reactions.add", {"channel": channel, "timestamp": ts, "name": name})
        except ChannelError as e:
            if "already_reacted" not in str(e):
                raise
        self._reacted[external_id] = name

    def reply_with_files(self, thread_ref: str, text: str, reply_to_ext: str | None, footer: str | None,
                         files: list[str]) -> str | None:
        """본문 → 파일. 파일만 실패하면 예외 대신 그 스레드에 실패 안내 (본문은 이미 갔으므로 다시 보내면 중복)."""
        first, thread_ts = self.post(thread_ref, text, reply_to_ext, footer)
        channel = thread_ref.partition(":")[0]
        for path in map(Path, files):
            try:
                self.upload(channel, thread_ts, path.name, path.read_bytes())
            except (ChannelError, OSError) as e:
                try:
                    self.post(f"{channel}:{thread_ts}" if thread_ts else channel, f"📎 {path.name} 보내기 실패: {e}", None)
                except ChannelError:
                    pass
        return first


# ---------- Socket Mode ----------

class SocketMode:
    """apps.connections.open 으로 받은 wss 주소에 붙어 이벤트를 받음. envelope 는 받자마자 ack (3초 안에 해야 Slack 이 재전송 안 함).
    끊기거나 disconnect 를 받으면 다음 poll 때 다시 염. Slack 재전송 중복은 event_id 로 거름."""
    PING_SEC = 60     # 이만큼 아무것도 못 받으면 ping
    DEAD_SEC = 150    # 이만큼 아무것도 못 받으면 끊긴 것으로 보고 다시 염
    REOPEN_SEC = 2    # 다시 열기 최소 간격. 바로 끊기는 연결을 무한히 다시 열지 않게 (apps.connections.open 은 분당 호출 제한이 낮음)
    SEEN_MAX = 2000

    def __init__(self, app: SlackWeb, connect=WebSocket.connect, on_command=None):
        self.app = app
        self._connect = connect
        self.on_command = on_command  # slash command payload → 그 사람에게만 보일 답장 글 (없으면 None)
        self.ws: WebSocket | None = None
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._opened_at = 0.0

    def _open(self) -> None:
        wait = self.REOPEN_SEC - (time.monotonic() - self._opened_at)
        if wait > 0:
            time.sleep(wait)
        self._opened_at = time.monotonic()
        url = self.app.call("apps.connections.open", {}, timeout=15).get("url")
        if not url:
            raise ChannelError("slack apps.connections.open: no url")
        try:
            self.ws = self._connect(url)
        except WebSocketError as e:  # 주소에 일회용 ticket 이 있어 문구에 넣지 않음
            raise ChannelError(f"slack socket: {e}") from None

    def drop(self) -> None:
        if self.ws:
            self.ws.close()
        self.ws = None

    def _command_reply(self, payload) -> str | None:
        if not self.on_command or not isinstance(payload, dict):
            return None
        try:
            return self.on_command(payload)
        except Exception:  # 명령 처리 실패로 ack 를 못 보내면 Slack 이 재전송함. 답장 없이 ack 만
            return None

    def _seen_before(self, event_id: str | None) -> bool:
        if not event_id:
            return False
        if event_id in self._seen:
            return True
        self._seen[event_id] = None
        while len(self._seen) > self.SEEN_MAX:
            self._seen.popitem(last=False)
        return False

    def poll(self, timeout: float) -> tuple[list[dict], bool]:
        """(timeout 초 안에 받은 이벤트, 이번에 새로 연결했는지). 받은 게 있으면 잠깐만 더 모으고 돌아옴.
        새로 연결했으면 끊긴 동안 놓친 메시지가 있을 수 있음 → 호출 쪽이 보충."""
        deadline = time.monotonic() + timeout
        events: list[dict] = []
        fresh = False
        while True:
            if self.ws is None or self.ws.closed:
                self._open()
                fresh = True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                raw = self.ws.recv(min(remaining, 5))
            except WebSocketError:
                self.drop()
                continue
            if raw is None:
                idle = time.monotonic() - self.ws.last_rx
                if idle > self.DEAD_SEC:
                    self.drop()
                elif idle > self.PING_SEC:
                    try:
                        self.ws.ping()
                    except WebSocketError:
                        self.drop()
                continue
            try:
                msg = json.loads(raw)
            except (ValueError, TypeError):
                continue
            if not isinstance(msg, dict):
                continue
            if msg.get("envelope_id"):
                ack = {"envelope_id": msg["envelope_id"]}
                if msg.get("type") == "slash_commands":
                    # 답장을 ack 에 실어 보냄 (response_type 기본 ephemeral → 명령을 친 사람에게만 보임). 3초 안에 해야 함
                    text = self._command_reply(msg.get("payload"))
                    if text:
                        ack["payload"] = {"text": text}
                try:
                    self.ws.send_text(json.dumps(ack))
                except WebSocketError:
                    self.drop()
            if msg.get("type") == "disconnect":
                self.drop()  # Slack 이 연결을 갈아 끼우라고 알림 (refresh_requested 등)
                continue
            if msg.get("type") == "interactive":  # 버튼 누름 (manifest interactivity). 이벤트와 같은 목록으로 넘김
                payload = msg.get("payload")
                if isinstance(payload, dict) and payload.get("type") == "block_actions":
                    events.append(payload)
                    deadline = min(deadline, time.monotonic() + 0.2)
                continue
            if msg.get("type") == "events_api":
                payload = msg.get("payload") or {}
                if self._seen_before(payload.get("event_id")):
                    continue
                if isinstance(payload.get("event"), dict):
                    events.append(payload["event"])
                    deadline = min(deadline, time.monotonic() + 0.2)
        return events, fresh


# ---------- 개인 앱 모드 어댑터 ----------

class SlackApp:
    """커서: DM 채널별 마지막으로 받은 ts (JSON). 다시 연결하면 conversations.history 로 그 뒤 DM 을 보충.
    채널 @멘션과 DM 안의 스레드 답글은 보충하지 않음 (channels:history 권한·스레드별 조회가 필요)."""
    name = NAME
    button_fits = staticmethod(button_fits)

    def __init__(self, bot: SlackWeb, app: SlackWeb, connect=WebSocket.connect):
        self.web = bot
        self.socket = SocketMode(app, connect, on_command=self.command)
        self._bot_user: str | None = None
        self._need_backfill = False

    def bot_user(self) -> str:
        if not self._bot_user:
            self._bot_user = self.web.call("auth.test").get("user_id") or ""
        return self._bot_user

    @staticmethod
    def command(payload: dict) -> str | None:
        """/stoner-link: app 모드는 relay 연결 코드가 없으므로 허용 사용자로 넣을 user_id 를 알려 줌."""
        uid = payload.get("user_id")
        if payload.get("command") != LINK_COMMAND or not uid:
            return None
        return t("app 모드는 연결 코드가 필요 없음. 이 대화의 user_id = {uid}\n허용 사용자 등록: "
                 "`stoner config set slack_allowed_users {uid}`", uid=uid)

    def _backfill(self, state: dict, bot: str) -> list[Inbound]:
        found = []
        for channel, oldest in state.items():
            # 최신 글부터 오므로 마지막 페이지까지 읽어야 중간의 DM을 건너뛰지 않음.
            params = {"channel": channel, "oldest": oldest, "limit": 200}
            messages, cursors = [], set()
            while True:
                r = self.web.call("conversations.history", params)
                messages.extend(r.get("messages") or [])
                cursor = (r.get("response_metadata") or {}).get("next_cursor")
                if not cursor and not r.get("has_more"):
                    break
                if not cursor or cursor in cursors:
                    raise ChannelError("slack conversations.history: missing or repeated cursor")
                cursors.add(cursor)
                params["cursor"] = cursor
            for msg in reversed(messages):
                if not isinstance(msg, dict) or ts_key(msg.get("ts") or "0") <= ts_key(oldest):
                    continue
                m = parse_event({**msg, "type": "message", "channel": channel, "channel_type": "im"}, bot)
                if m:
                    found.append(m)
        return found

    def receive(self, cursor: str | None, timeout: int) -> tuple[list[Inbound], str | None]:
        try:
            state = json.loads(cursor) if cursor else {}
            state = state if isinstance(state, dict) else {}
        except ValueError:
            state = {}
        bot = self.bot_user()
        events, fresh = self.socket.poll(timeout)
        self._need_backfill = self._need_backfill or (fresh and bool(state))
        found, backfill_ok = [], True
        if self._need_backfill:
            try:
                found = self._backfill(state, bot)
                self._need_backfill = False
            except ChannelError:
                backfill_ok = False  # 다음 receive 에 다시. 커서도 그대로 둬서 놓친 구간을 건너뛰지 않음
        seen = {m.external_id for m in found}
        for ev in events:
            m = parse_event(ev, bot) or parse_action(ev)
            if m and m.external_id not in seen:
                seen.add(m.external_id)
                found.append(m)
        for m in found:
            m.author_name = self.web.user_name(m.author_id)
            channel, _, ts = m.external_id.partition(":")
            if channel.startswith("D") and ts_key(ts) > ts_key(state.get(channel, "0")):
                state[channel] = ts
        if not backfill_ok:
            return found, cursor
        return found, (json.dumps(state, sort_keys=True) if state else cursor)

    def reply(self, thread_ref: str, text: str, reply_to_ext: str | None, footer: str | None = None,
              files: list[str] = ()) -> str | None:
        return self.web.reply_with_files(thread_ref, text, reply_to_ext, footer, list(files))

    def react(self, thread_ref: str, external_id: str, emoji: str) -> None:
        self.web.react(external_id, emoji)

    def send_buttons(self, thread_ref: str, text: str, buttons: list[list[tuple[str, str]]]) -> str | None:
        channel, _, thread_ts = thread_ref.partition(":")
        return self.web.post_buttons(channel, text, buttons, thread_ts or None)

    def edit_message(self, thread_ref: str, external_id: str, text: str) -> None:
        self.web.update(external_id, text)

    def answer_callback(self, callback_id: str, text: str) -> None:
        channel, _, user = callback_id.partition(":")
        self.web.ephemeral(channel, user, text)


def from_settings(conn) -> SlackApp:
    return SlackApp(SlackWeb(bot_token(), load=bot_token, pattern=BOT_RE, label="bot"),
                    SlackWeb(app_token(), load=app_token, pattern=APP_RE, label="app"))
