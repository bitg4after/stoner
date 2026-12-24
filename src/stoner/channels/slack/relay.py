"""Slack 중계 서버 모드 (slack_mode=relay). 공유 Slack 앱 하나 + relay 서버(stoner.relay)를 이 PC 의 stoner 가 롱폴링.
HTTP 규격은 docs/spec/relay-v1.md. 기기 토큰: STONER_SLACK_RELAY_TOKEN > macOS 키체인 stoner.slack.relay."""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import fields
from pathlib import Path

from stoner.channels import ChannelError, Inbound, keychain
from stoner.channels.slack.app import button_fits

NAME = "slack"
KEYCHAIN_RELAY = "stoner.slack.relay"
TOKEN_RE = re.compile(r"srt_[A-Za-z0-9_-]{30,}")
AUTH_HINT = "→ Slack 에서 /stoner-link 후 응답의 stoner channel link slack … 명령 실행"
_INBOUND_FIELDS = {f.name for f in fields(Inbound)} - {"channel"}
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}
ROTATE_EVERY = 7 * 86400  # 기기 토큰 회전 간격 (listen 이 함)


def device_token() -> str | None:
    return os.environ.get("STONER_SLACK_RELAY_TOKEN") or keychain.get(KEYCHAIN_RELAY)


def check_base(base: str) -> str:
    """https:// 만 허용. 기기 토큰이 매 요청 헤더에 실리므로 평문은 이 PC 안(루프백)에서만."""
    u = urllib.parse.urlsplit(base)
    if (u.scheme == "https" and u.hostname) or (u.scheme == "http" and u.hostname in _LOOPBACK):
        return base
    raise ChannelError("relay 주소는 https:// 여야 함 (http:// 는 127.0.0.1·localhost·::1 만)")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # 따라가면 Authorization 이 다른 주소(https → http 포함)로 다시 실림 → 3xx 는 오류로
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


class RelayError(ChannelError):
    def __init__(self, message: str, status: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status, self.code = status, code


def request(base: str, method: str, path: str, token: str | None = None, body: dict | bytes | None = None,
            params: dict | None = None, timeout: float = 30) -> dict:
    """relay 호출 하나. 오류는 RelayError (상태 코드·relay 오류 코드). 문구에 토큰을 넣지 않음."""
    url = base.rstrip("/") + path + (f"?{urllib.parse.urlencode(params)}" if params else "")
    headers = {}
    data = None
    if isinstance(body, bytes):
        data, headers["Content-Type"] = body, "application/octet-stream"
    elif body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read())
        except (ValueError, OSError):
            err = {}
        code = err.get("error") if isinstance(err, dict) else None
        raise RelayError(f"relay {path}: HTTP {e.code} {code or ''}".strip(), e.code, code) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise RelayError(f"relay {path}: {getattr(e, 'reason', None) or type(e).__name__}") from None


def link(base: str, code: str, device_name: str) -> dict:
    """일회용 코드로 이 기기를 Slack 사용자에 연결. {token, user_id, user_name}."""
    return request(base, "POST", "/v1/link", body={"code": code, "device": device_name})


class SlackRelay:
    button_fits = staticmethod(button_fits)

    def __init__(self, base: str, token: str | None, load=None, name: str = NAME):
        self.base, self.name = base, name  # name: 주 채널이면 slack, 에이전트 선로면 relay (커서·받은 기록이 섞이지 않게)
        self._token, self._load, self._stale = token, load, False

    def _call(self, method: str, path: str, body=None, params=None, timeout: float = 30) -> dict:
        if not self.base:
            raise ChannelError(f"slack relay 주소 없음 {AUTH_HINT}")
        check_base(self.base)
        if self._load and (self._stale or not self._token):
            self._token, self._stale = self._load(), False
        if not self._token:
            raise ChannelError(f"slack relay 기기 토큰 없음 {AUTH_HINT}")
        if not TOKEN_RE.fullmatch(self._token):
            self._stale = True
            raise ChannelError(f"slack relay 기기 토큰 모양이 아님 (길이 {len(self._token)}) {AUTH_HINT}")
        try:
            return request(self.base, method, path, self._token, body, params, timeout)
        except RelayError as e:
            if e.status == 401:
                self._stale = True
                raise RelayError(f"{e} {AUTH_HINT}", e.status, e.code) from None
            raise

    def receive(self, cursor: str | None, timeout: int) -> tuple[list[Inbound], str | None]:
        r = self._call("GET", "/v1/inbox", params={"cursor": cursor or "0", "timeout": timeout}, timeout=timeout + 10)
        items = []
        for it in r.get("items") or []:
            data = {k: v for k, v in it.items() if k in _INBOUND_FIELDS}
            if not isinstance(data.get("relay"), dict):
                data.pop("relay", None)
            try:
                items.append(Inbound(channel=self.name, **data))
            except TypeError:  # 필수 필드가 빠진 항목은 건너뜀 (커서는 넘어감)
                continue
        return items, str(r.get("cursor") or cursor or "0")

    def reply(self, thread_ref: str, text: str, reply_to_ext: str | None, footer: str | None = None,
              files: list[str] = ()) -> str | None:
        ext = self._call("POST", "/v1/reply", {"thread_ref": thread_ref, "text": text, "reply_to_ext": reply_to_ext,
                                               "footer": footer}).get("external_id")
        for path in map(Path, files):
            try:
                self._call("POST", "/v1/file", path.read_bytes(),
                           {"thread_ref": thread_ref, "filename": path.name, "reply_to_ext": reply_to_ext or ""},
                           timeout=120)
            except (ChannelError, OSError) as e:  # 본문은 이미 갔으므로 예외로 올리면 다음 회차에 본문이 중복됨 → 안내만
                try:
                    self._call("POST", "/v1/reply", {"thread_ref": thread_ref, "text": f"📎 {path.name} 보내기 실패: {e}",
                                                     "reply_to_ext": reply_to_ext})
                except ChannelError:
                    pass
        return ext

    def react(self, thread_ref: str, external_id: str, emoji: str) -> None:
        self._call("POST", "/v1/react", {"external_id": external_id, "emoji": emoji})

    def send_buttons(self, thread_ref: str, text: str, buttons: list[list[tuple[str, str]]]) -> str | None:
        return self._call("POST", "/v1/buttons", {"thread_ref": thread_ref, "text": text,
                                                  "buttons": [[list(b) for b in row] for row in buttons]}).get("external_id")

    def edit_message(self, thread_ref: str, external_id: str, text: str) -> None:
        self._call("POST", "/v1/edit", {"external_id": external_id, "text": text})

    def answer_callback(self, callback_id: str, text: str) -> None:
        # 받는 사람은 relay 가 기기 주인으로 정함 (callback_id 의 사용자 부분은 안 씀)
        self._call("POST", "/v1/ephemeral", {"channel": callback_id.partition(":")[0], "text": text})

    def resolve_peer(self, to: str) -> dict:
        """받는 사람 확인 → {user_id, name, email?}. 한 사람으로 정해지지 않으면 RelayError 404 user_unknown."""
        return self._call("GET", "/v1/resolve", params={"to": to})

    def send_peer(self, to: str, text: str, footer: str | None = None) -> str | None:
        return self._call("POST", "/v1/send", {"to": to, "text": text, "footer": footer}).get("external_id")

    # ---------- 에이전트 메시지 (relay-v1.md#에이전트-메시지). 이 기능이 없는 relay 는 404 not_found ----------

    def send_message(self, request: dict) -> str:
        return self._call("POST", "/v1/messages", request).get("state") or ""

    def message(self, message_id: str) -> dict:
        return self._call("GET", f"/v1/messages/{message_id}")

    def set_message_state(self, message_id: str, state: str, round_: int | None = None) -> None:
        """round_: 내 PC 에서 승인하는 메시지를 승인·거절할 때, 받은 항목의 relay.round."""
        self._call("POST", f"/v1/messages/{message_id}/state", {"state": state, "round": round_})

    def get_key(self, user: str, agent: str | None = None) -> dict:
        return self._call("GET", "/v1/keys", params={"user": user, **({"agent": agent} if agent else {})})

    def put_key(self, sign: str, seal: str) -> None:
        self._call("POST", "/v1/keys", {"sign": sign, "seal": seal})

    def agents(self, user: str | None = None) -> list[dict]:
        return self._call("GET", "/v1/agents", params={"user": user} if user else None).get("agents") or []

    def add_agent(self, name: str, kind: str, description: str) -> dict:
        return self._call("POST", "/v1/agents", {"name": name, "kind": kind, "description": description})

    def revoke_agent(self, name: str) -> None:
        self._call("POST", "/v1/agents/revoke", {"name": name})

    def approval(self, place: str | None = None) -> dict:
        return self._call("POST", "/v1/approval", {"place": place} if place else {})

    def allow(self, add: list[str] = (), remove: list[str] = ()) -> list[dict]:
        if add or remove:
            return self._call("POST", "/v1/allow", {"add": list(add), "remove": list(remove)}).get("users") or []
        return self._call("GET", "/v1/allow").get("users") or []

    def peer(self, **change) -> dict:
        """받는 사람 정책 (mode·allow·deny). change 가 있으면 고친 뒤 결과 (relay v1 /v1/peer)."""
        return self._call("POST", "/v1/peer", change) if change else self._call("GET", "/v1/peer")

    def me(self) -> dict:
        return self._call("GET", "/v1/me")

    def devices(self) -> list[dict]:
        return self._call("GET", "/v1/devices").get("devices") or []

    def revoke(self, device_id: str | None = None, all_others: bool = False) -> int:
        body = {"all_others": True} if all_others else {"id": device_id}
        return int(self._call("POST", "/v1/devices/revoke", body).get("revoked") or 0)

    def rotate(self) -> bool:
        """새 기기 토큰을 받아 키체인에 저장. 환경변수 토큰을 쓰면 키체인을 바꿔도 소용없으므로 안 함."""
        if os.environ.get("STONER_SLACK_RELAY_TOKEN"):
            return False
        token = self._call("POST", "/v1/rotate").get("token") or ""
        if not TOKEN_RE.fullmatch(token) or not keychain.put(KEYCHAIN_RELAY, "device", token):
            raise ChannelError(f"slack relay 새 기기 토큰 저장 실패 {AUTH_HINT}")
        self._token = token
        return True


def from_settings(conn, name: str = NAME) -> SlackRelay:
    from stoner import store
    return SlackRelay(store.get_setting(conn, "slack_relay_url", ""), device_token(), load=device_token, name=name)
