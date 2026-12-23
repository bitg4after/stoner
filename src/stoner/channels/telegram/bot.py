"""Telegram Bot API 채널 (의존성 없이 urllib). getUpdates long polling 이라 공개 URL 이 필요 없음.
토큰: STONER_TELEGRAM_TOKEN > macOS 키체인 (security find-generic-password -s stoner.telegram -w)."""
import html
import http.client
import json
import os
import re
import secrets
import ssl
import urllib.error
import urllib.request
from pathlib import Path

from stoner import channels
from stoner.channels import ChannelError, Inbound, TokenConflict, api_base
from stoner.channels.keepalive import Connections

NAME = "telegram"
KEYCHAIN_SERVICE = "stoner.telegram"
TEXT_LIMIT = 4096
CHUNK = 3500  # HTML 로 바꾸면서 태그가 붙으므로 원문은 여유 있게 자름
TOKEN_RE = re.compile(r"\d+:[A-Za-z0-9_-]{30,}")  # BotFather 토큰 모양: <봇 id>:<35자 안팎>
AUTH_HINT = "→ 봇 토큰 확인: security add-generic-password -U -s stoner.telegram -a bot -w \"$(pbpaste)\""
API = "https://api.telegram.org"  # STONER_TELEGRAM_API 는 루프백 주소만 (channels.api_base)


# TLS 신뢰 파일: root 만 바꿀 수 있는 시스템 CA 묶음. Python 의 기본 묶음은 설치(pyenv·Homebrew openssl 등)에 따라 사용자가 쓸 수
# 있는 파일이라, 같은 사용자 권한으로 인증서를 더해 두면 Bot API 통신을 가로채고 '사용자 입력' 을 만들 수 있음
# (사용자 승인 원격 실행 재리뷰 2026-11-27 B). 사용자가 SSL_CERT_FILE·SSL_CERT_DIR 로 정한 묶음은 그대로 씀 (그때 원격 실행은 꺼짐)
SYSTEM_CA = ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt")


def _root_only(path: str) -> bool:
    """파일과 그 위 폴더가 모두 root 소유이고 다른 사용자가 쓸 수 없음."""
    p = Path(path)
    for q in (p, *p.parents):
        try:
            st = os.stat(q)
        except OSError:
            return False
        if st.st_uid != 0 or st.st_mode & 0o022:
            return False
    return True


def system_ca() -> str | None:
    """root 만 바꿀 수 있는 시스템 CA 묶음의 실제 경로. 없으면 None."""
    for found in SYSTEM_CA:
        real = os.path.realpath(found)
        if os.path.isfile(real) and _root_only(real):
            return real
    return None


def trust_source() -> tuple:
    """tls_context 가 지금 무엇을 믿는지. 이어 쓰는 연결이 이 값이 다를 때 맺은 것이면 버림 (channels/keepalive.py)."""
    return os.environ.get("SSL_CERT_FILE"), os.environ.get("SSL_CERT_DIR"), system_ca()


def tls_context() -> ssl.SSLContext | None:
    """Bot API 통신의 TLS 설정: 시스템 CA 묶음만 믿음. 사용자가 묶음을 정했거나 시스템 묶음이 없으면 None (Python 기본)."""
    if os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR"):
        return None
    ca = system_ca()
    return ssl.create_default_context(cafile=ca) if ca else None


def token() -> str | None:
    if os.environ.get("STONER_TELEGRAM_TOKEN"):
        return os.environ["STONER_TELEGRAM_TOKEN"]
    from stoner.proc import run
    out = run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"], timeout=5)
    return out.strip() if out and out.strip() else None


def split_text(text: str, limit: int = TEXT_LIMIT) -> list[str]:
    return channels.split_text(text, limit)


_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_CODE = re.compile(r"`([^`\n]+)`")
_HEAD = re.compile(r"^#{1,6}\s+(.+)$")
_ITEM = re.compile(r"^(\s*)[-*]\s+(.*)$")


def _inline(line: str) -> str:
    """한 줄을 이스케이프한 뒤 **굵게**·`코드` 만 태그로. 태그는 한 줄 안에서 열고 닫음."""
    out, last = [], 0
    for m in _CODE.finditer(line):  # 코드 안은 굵게 처리하지 않음
        out.append(_BOLD.sub(r"<b>\1</b>", html.escape(line[last:m.start()], quote=False)))
        out.append(f"<code>{html.escape(m.group(1), quote=False)}</code>")
        last = m.end()
    out.append(_BOLD.sub(r"<b>\1</b>", html.escape(line[last:], quote=False)))
    return "".join(out)


def render(text: str) -> str:
    """에이전트가 쓰는 간단한 마크다운을 Telegram HTML 로. 모르는 문법은 글자 그대로 (이스케이프만).
    # 제목 → 굵게, - 항목 → •, **굵게**, `코드`, ``` 블록 → <pre>."""
    lines, block = [], None
    for line in text.split("\n"):
        if line.strip().startswith("```"):
            if block is None:
                block = []
            else:
                lines.append("<pre>" + html.escape("\n".join(block), quote=False) + "</pre>")
                block = None
            continue
        if block is not None:
            block.append(line)
        elif m := _HEAD.match(line):
            lines.append(f"<b>{_inline(m.group(1))}</b>")
        elif m := _ITEM.match(line):
            lines.append(f"{m.group(1)}• {_inline(m.group(2))}")
        else:
            lines.append(_inline(line))
    if block is not None:  # 닫히지 않은 블록 (나눠 보낸 경우 등)
        lines.append("<pre>" + html.escape("\n".join(block), quote=False) + "</pre>")
    return "\n".join(lines)


def multipart(fields: dict, file_field: str, path: Path | tuple[str, bytes]) -> tuple[bytes, str]:
    """multipart/form-data 본문과 Content-Type. dict 값은 JSON 으로 (reply_parameters 등).
    path: 올릴 파일 경로, 또는 (이름, 바이트) — 디스크를 거치지 않고 메모리의 내용 그대로 올림."""
    boundary = "stoner" + secrets.token_hex(12)
    out = []
    for key, value in fields.items():
        value = json.dumps(value) if isinstance(value, dict) else str(value)
        out.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
    name, data = path if isinstance(path, tuple) else (path.name, path.read_bytes())
    name = re.sub(r'["\r\n\\]', "_", name)
    out.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{name}"\r\n'
               f"Content-Type: application/octet-stream\r\n\r\n".encode() + data + b"\r\n")
    out.append(f"--{boundary}--\r\n".encode())
    return b"".join(out), f"multipart/form-data; boundary={boundary}"


def parse_callback(cq: dict) -> Inbound | None:
    """인라인 버튼 누름. 누른 사람·대화·버튼 메시지를 그대로 넘김 (허용 여부는 ingress 가 판정)."""
    msg = cq.get("message") or {}
    chat = msg.get("chat") or {}
    author = cq.get("from") or {}
    if not cq.get("id") or not chat.get("id"):
        return None
    rows = (msg.get("reply_markup") or {}).get("inline_keyboard")
    markup = json.dumps([[[str(b.get("text", "")), str(b.get("callback_data", ""))] for b in row if isinstance(b, dict)]
                         for row in rows if isinstance(row, list)], ensure_ascii=False) if isinstance(rows, list) else None
    return Inbound(
        channel=NAME,
        external_id=f"cb:{cq['id']}",
        thread_ref=str(chat["id"]),
        author_id=str(author.get("id", "")),
        author_name=author.get("username") or author.get("first_name") or "",
        text=str(cq.get("data") or ""),
        reply_to_ext=f"{chat['id']}:{msg['message_id']}" if msg.get("message_id") else None,
        forwarded=False,
        private=chat.get("type") == "private",
        callback_id=str(cq["id"]),
        markup=markup,
        reply_text=msg.get("text"),
        reply_by_bot=bool((msg.get("from") or {}).get("is_bot")),
    )


def parse_update(update: dict) -> Inbound | None:
    """message·버튼 누름(callback_query)만. 편집·채널 글 등은 None (커서만 넘어감)."""
    if isinstance(update.get("callback_query"), dict):
        return parse_callback(update["callback_query"])
    msg = update.get("message")
    if not isinstance(msg, dict):
        return None
    chat = msg.get("chat") or {}
    author = msg.get("from") or {}
    name = author.get("username") or " ".join(filter(None, (author.get("first_name"), author.get("last_name"))))
    reply = msg.get("reply_to_message") or {}
    quote = msg.get("quote") or {}
    return Inbound(
        channel=NAME,
        external_id=f"{chat.get('id')}:{msg.get('message_id')}",
        thread_ref=str(chat.get("id")),
        author_id=str(author.get("id", "")),
        author_name=name or "",
        text=msg.get("text") or msg.get("caption") or "",
        reply_to_ext=f"{chat.get('id')}:{reply['message_id']}" if reply.get("message_id") else None,
        forwarded=bool(msg.get("forward_origin") or msg.get("forward_from") or msg.get("forward_date")),
        private=chat.get("type") == "private",
        # 답장 대상: 어떤 글에 대한 답장인지 dispatcher 가 알게 원문·인용도 넘김 (ingress.reply_context)
        replied=bool(reply.get("message_id")),
        reply_text=(reply.get("text") or reply.get("caption") or None) if reply.get("message_id") else None,
        reply_quote=(quote.get("text") or None) if isinstance(quote, dict) else None,
        reply_by_bot=bool((reply.get("from") or {}).get("is_bot")) and not reply.get("forward_origin"),
    )


class Telegram:
    name = NAME

    def __init__(self, bot_token: str | None, load=None):
        """load: 토큰을 다시 읽는 함수. 토큰이 없거나 거부되면 다음 호출 때 다시 읽음
        (키체인에 다시 등록하면 stoner listen 을 재시작하지 않아도 됨)."""
        self._token = bot_token
        self._load = load
        self._stale = False
        self._http = Connections()

    def _call(self, method: str, payload: dict, timeout: float,
              file: tuple[str, Path | tuple[str, bytes]] | None = None) -> object:
        if self._load and (self._stale or not self._token):
            self._token, self._stale = self._load(), False
        if not self._token:
            raise ChannelError(f"telegram 토큰 없음 (STONER_TELEGRAM_TOKEN 또는 키체인 stoner.telegram) {AUTH_HINT}")
        if not TOKEN_RE.fullmatch(self._token):
            self._stale = True
            raise ChannelError(f"telegram 토큰 모양이 아님 (길이 {len(self._token)}, '숫자:문자열' 이어야 함) {AUTH_HINT}")
        if file:
            data, ctype = multipart(payload, *file)
        else:
            data, ctype = json.dumps(payload).encode(), "application/json"
        req = urllib.request.Request(f"{api_base('STONER_TELEGRAM_API', API)}/bot{self._token}/{method}", data=data,
                                     headers={"Content-Type": ctype})
        try:
            # 조회(get…)만 끊긴 뒤 다시 보내도 됨. 글 보내기는 이미 갔을 수 있음 (keepalive.py)
            with self._http.urlopen(req, timeout=timeout, context=tls_context, trust=trust_source(),
                                    repeatable=method.startswith("get")) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            # 오류 본문의 description 만 씀. 예외 문자열·URL 에는 토큰이 들어 있을 수 있음
            try:
                detail = json.loads(e.read()).get("description", "")
            except (ValueError, OSError):
                detail = ""
            if e.code in (401, 404):  # 토큰이 틀리면 401, 모양이 깨졌으면 404
                self._stale = True
                detail = f"{detail} {AUTH_HINT}".strip()
            if e.code == 409:
                raise TokenConflict(f"telegram {method}: HTTP 409 {detail}".strip()) from None
            raise ChannelError(f"telegram {method}: HTTP {e.code} {detail}".strip()) from None
        except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:
            reason = getattr(e, "reason", None) or type(e).__name__
            raise ChannelError(f"telegram {method}: {reason}") from None
        if not data.get("ok"):
            raise ChannelError(f"telegram {method}: {data.get('description', 'not ok')}")
        return data.get("result")

    def receive(self, cursor: str | None, timeout: int) -> tuple[list[Inbound], str | None]:
        payload = {"timeout": timeout, "allowed_updates": ["message", "callback_query"]}
        if cursor:
            payload["offset"] = int(cursor)
        updates = self._call("getUpdates", payload, timeout + 10) or []
        found = [m for m in map(parse_update, updates) if m]
        last = max((u["update_id"] for u in updates), default=None)
        return found, (str(last + 1) if last is not None else cursor)

    def react(self, thread_ref: str, external_id: str, emoji: str) -> None:
        """받은 메시지에 반응 하나 (바꾸면 이전 반응을 대체). 봇은 정해진 이모지만 쓸 수 있음 (✅·❌ 없음)."""
        self._call("setMessageReaction", {"chat_id": int(thread_ref), "message_id": int(external_id.rsplit(":", 1)[1]),
                                          "reaction": [{"type": "emoji", "emoji": emoji}]}, 30)

    def send_buttons(self, thread_ref: str, text: str, buttons: list[list[tuple[str, str]]],
                     *, plain_text: bool = False) -> str | None:
        """인라인 버튼 달린 메시지 하나 (버튼: [(글, 데이터)] 줄 목록). 보낸 메시지의 external_id."""
        body = text[:TEXT_LIMIT - 200]
        payload = {"chat_id": int(thread_ref), "text": body,
                   "link_preview_options": {"is_disabled": True},
                   "reply_markup": {"inline_keyboard": [[{"text": label, "callback_data": data} for label, data in row]
                                                        for row in buttons]}}
        if not plain_text:
            payload.update(text=render(body), parse_mode="HTML")
        try:
            result = self._call("sendMessage", payload, 30)
        except ChannelError as e:
            if plain_text or "parse entities" not in str(e):
                raise
            del payload["parse_mode"]
            payload["text"] = body
            result = self._call("sendMessage", payload, 30)
        return f"{thread_ref}:{result.get('message_id')}" if isinstance(result, dict) else None

    def send_document(self, thread_ref: str, name: str, data: bytes) -> str | None:
        """메모리의 바이트를 파일로 보냄 (디스크의 사본을 다시 읽지 않음: 보여 준 것 = 가진 것). 실패하면 ChannelError.
        사용자 승인 원격 실행(userrun.py)의 내용 첨부용."""
        result = self._call("sendDocument", {"chat_id": int(thread_ref)}, 120, file=("document", (name, data)))
        return f"{thread_ref}:{result.get('message_id')}" if isinstance(result, dict) else None

    def is_private_chat(self, thread_ref: str) -> bool:
        chat = self._call("getChat", {"chat_id": int(thread_ref)}, 10)
        return isinstance(chat, dict) and chat.get("type") == "private" and str(chat.get("id")) == thread_ref

    def member_count(self, thread_ref: str) -> int:
        """대화 인원 (봇 포함). 사용자 승인 원격 실행이 승인 전용 대화에 다른 사람이 없는지 볼 때 씀."""
        result = self._call("getChatMemberCount", {"chat_id": int(thread_ref)}, 30)
        if not isinstance(result, int) or isinstance(result, bool):
            raise ChannelError("telegram getChatMemberCount: unexpected result")
        return result

    def answer_callback(self, callback_id: str, text: str) -> None:
        """버튼 누른 사람 화면에 짧은 알림 (안 하면 버튼이 계속 로딩 표시)."""
        self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:200]}, 30)

    def edit_message(self, thread_ref: str, external_id: str, text: str,
                     buttons: list[list[tuple[str, str]]] | None = None, *, plain_text: bool = False) -> None:
        """보낸 메시지 본문을 바꾸고 버튼을 내림 (buttons 를 주면 그 버튼으로 바꿈)."""
        body = text[:TEXT_LIMIT - 100]
        payload = {"chat_id": int(thread_ref), "message_id": int(external_id.rsplit(":", 1)[1]),
                   "text": body, "link_preview_options": {"is_disabled": True}}
        if not plain_text:
            payload.update(text=render(body), parse_mode="HTML")
        if buttons is not None or plain_text:
            payload["reply_markup"] = {"inline_keyboard": [[{"text": label, "callback_data": data} for label, data in row]
                                                           for row in buttons or []]}
        try:
            self._call("editMessageText", payload, 30)
        except ChannelError as e:
            if plain_text or "parse entities" not in str(e):
                raise
            del payload["parse_mode"]
            payload["text"] = body
            self._call("editMessageText", payload, 30)

    def reply(self, thread_ref: str, text: str, reply_to_ext: str | None, footer: str | None = None,
              files: list[str] = ()) -> str | None:
        first = None
        reply_id = int(reply_to_ext.rsplit(":", 1)[1]) if reply_to_ext else None
        parts = split_text(text, CHUNK)
        for i, part in enumerate(parts):
            formatted = render(part)
            if footer and i == len(parts) - 1:
                formatted += f"\n\n<i>{html.escape(footer, quote=False)}</i>"
            payload = {"chat_id": int(thread_ref), "text": formatted, "parse_mode": "HTML",
                       "link_preview_options": {"is_disabled": True}}
            if reply_id and first is None:
                payload["reply_parameters"] = {"message_id": reply_id, "allow_sending_without_reply": True}
            try:
                result = self._call("sendMessage", payload, 30)
            except ChannelError as e:
                if "parse entities" not in str(e):
                    raise
                # 서식 해석이 실패하면 글자 그대로 다시 (내용은 잃지 않음)
                del payload["parse_mode"]
                payload["text"] = part + (f"\n\n{footer}" if footer and i == len(parts) - 1 else "")
                result = self._call("sendMessage", payload, 30)
            if first is None and isinstance(result, dict):
                first = f"{thread_ref}:{result.get('message_id')}"
        for path in map(Path, files):
            payload = {"chat_id": int(thread_ref)}
            if reply_id:
                payload["reply_parameters"] = {"message_id": reply_id, "allow_sending_without_reply": True}
            try:
                self._call("sendDocument", payload, 120, file=("document", path))
            except (ChannelError, OSError) as e:
                try:  # 본문은 이미 갔으므로 예외로 올리면 다음 회차에 본문이 중복됨 → 안내만
                    self._call("sendMessage", {"chat_id": int(thread_ref), "text": f"📎 {path.name} 보내기 실패: {e}"}, 30)
                except ChannelError:
                    pass
        return first


def from_settings(conn) -> Telegram:
    return Telegram(token(), load=token)
