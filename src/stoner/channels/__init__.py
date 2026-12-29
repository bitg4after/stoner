"""ingress v1 채널 어댑터. 규격은 docs/spec/ingress-v1.md.
채널마다 받기(receive)·보내기(reply) 두 가지만 구현함. 분류·우편함·dispatcher 는 stoner.ingress 가 맡음."""
import os
import re
import sys
import urllib.parse
from dataclasses import dataclass
from typing import Protocol

_LOOPBACK = {"127.0.0.1", "localhost", "::1"}
_warned: set[str] = set()
# Telegram 봇 토큰 · Slack 봇·앱 토큰 · relay 기기 토큰 모양 (로그에 남기 전에 가림).
# agentRef(eip155:<chainId>:0x<주소 40자>/<번호>)의 "<chainId>:0x…" 는 봇 토큰과 모양이 같지만 공개 주소라 남김
_TOKEN_RE = re.compile(r"(?<!\d)\d+:(?!0x[0-9a-fA-F]{40}(?![A-Za-z0-9_-]))[A-Za-z0-9_-]{30,}|\bxox[a-z]-[A-Za-z0-9-]{10,}|\bxapp-[A-Za-z0-9-]{10,}|\bsrt_[A-Za-z0-9_-]{30,}")


def api_base(var: str, default: str) -> str:
    """테스트용 API 주소 바꾸기. 루프백(http(s)://127.0.0.1·localhost·::1) 이거나 STONER_TEST=1 일 때만 따르고,
    그 밖에는 무시하고 경고를 한 번 남김 (오염된 환경변수가 토큰을 다른 서버로 보내지 않게)."""
    value = os.environ.get(var, "").strip()
    if not value:
        return default
    host = urllib.parse.urlsplit(value).hostname
    if os.environ.get("STONER_TEST") == "1" or host in _LOOPBACK:
        return value.rstrip("/")
    if var not in _warned:
        _warned.add(var)
        print(f"{var} 무시: 루프백 주소가 아님 → {default} 사용", file=sys.stderr, flush=True)
    return default


def split_text(text: str, limit: int) -> list[str]:
    """limit 글자 단위로 나눔. 가능하면 줄바꿈에서 자름."""
    parts = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        cut = cut if cut > limit // 2 else limit
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n")
    parts.append(text)
    return parts


LITERAL_MARK = "\u2060"  # 보이지 않고 줄도 안 바꾸는 글자


def literal(text: str) -> str:
    """승인받을 본문처럼 글자 그대로 보여야 하는 글: 채널 렌더러가 서식으로 읽는 기호(``` · ** · 줄 앞의 # · -) 사이에 보이지 않는
    글자를 넣어 이스케이프만 되게 함 (``` 로 시작하는 줄은 렌더러가 버려서, 화면에 없는 글을 승인하게 됨).
    값이 아니라 글에 표시하므로 relay 가 올리는 경우(옛 버전 포함)와 길이로 나눠 올린 조각에도 통함. 전달하는 글에는 쓰지 말 것."""
    text = re.sub(r"([`*])(?=\1)", rf"\1{LITERAL_MARK}", text)
    return re.sub(r"(?m)^(?=[^\S\n]*(?:#{1,6}|[-*])\s)", LITERAL_MARK, text)


# 주소 속 비밀값: user:pass@ 와, 경로·쿼리의 긴 토큰 (RPC API 키·webhook 주소 등). 호스트는 남김
_URL_RE = re.compile(r"(https?://)([^\s/'\"<>]+)(/[^\s'\"<>]*)?")
_URL_KEY_RE = re.compile(r"[A-Za-z0-9_-]{20,}")


def _redact_url(m: re.Match) -> str:
    auth, at, host = m.group(2).rpartition("@")
    return m.group(1) + ("[가림]@" if at else "") + host + _URL_KEY_RE.sub("[가림]", m.group(3) or "")


def redact(text: str) -> str:
    """로그에 남기거나 로그를 보여 주기 전에 비밀값 모양을 가림: 봇·앱·기기 토큰, 주소 속 계정·긴 키."""
    return _URL_RE.sub(_redact_url, _TOKEN_RE.sub("[토큰 가림]", text))


@dataclass
class Inbound:
    channel: str
    external_id: str            # 채널 안에서 유일한 메시지 ID
    thread_ref: str             # 회신할 대화 (Telegram chat_id, Slack "채널ID:스레드ts")
    author_id: str
    author_name: str
    text: str
    reply_to_ext: str | None    # 사용자가 답장한 대상 메시지의 external_id
    forwarded: bool
    private: bool               # 1:1 대화인지 (Slack: DM 또는 봇을 직접 @멘션한 말)
    home_ref: str | None = None  # 회신 대상이 없을 때 새 글을 보낼 대화. None 이면 thread_ref (Slack: 채널 ID)
    peer: bool = False          # 다른 사람이 보낸 사람 간 메시지 (relay 가 받는 사람의 허용 목록으로 확인함). 사용자 지시 아님
    approved: bool = False      # peer 메시지를 받는 사람이 relay 에서 [승인] 을 누른 뒤 넘어온 것
    callback_id: str | None = None  # 버튼 누름이면 그 ID (text 는 버튼 데이터, reply_to_ext 는 버튼 메시지). Telegram 만
    markup: str | None = None       # 버튼 누름: 그 글에 지금 붙은 버튼 [[글, 데이터], …] JSON (몰래 바꾼 버튼을 알아채려고)
    relay: dict | None = None   # relay 에이전트 메시지의 덧붙은 값 (메시지 id·에이전트·서명, docs/spec/relay-v1.md#에이전트-메시지)
    replied: bool = False       # 사용자가 특정 글을 골라 '답장' 함 (Telegram). Slack 스레드 글은 대화 묶음이라 아님
    reply_text: str | None = None   # 답장 대상 글의 원문 (채널이 알려 주면). stoner 기록에 없는 대상의 미리보기에 씀
    reply_quote: str | None = None  # 대상 글에서 사용자가 골라 인용한 부분 (Telegram quote)
    reply_by_bot: bool = False      # 답장 대상 글을 이 봇이 올림 (Telegram reply_to_message.from.is_bot). 서명 #id 를 믿는 조건


class ChannelError(Exception):
    """채널 호출 실패. 문구에 비밀값(토큰)을 넣지 않음."""


class TokenConflict(ChannelError):
    """같은 봇 토큰으로 다른 곳이 받는 중 (Telegram getUpdates 409). 내가 띄운 게 아니면 토큰 유출 신호."""


class Channel(Protocol):
    name: str

    def receive(self, cursor: str | None, timeout: int) -> tuple[list[Inbound], str | None]:
        """새 메시지와 다음 커서. timeout 초까지 기다림 (0 이면 바로 돌아옴)."""

    def reply(self, thread_ref: str, text: str, reply_to_ext: str | None, footer: str | None = None,
              files: list[str] = ()) -> str | None:
        """보낸 메시지의 external_id (여러 개로 나눠 보냈으면 첫 번째). 본문이 실패하면 ChannelError.
        footer: 보낸 쪽 서명 (본문과 구분해 덜 눈에 띄게 붙임, 나눠 보내면 마지막 조각에만).
        files: 본문 뒤에 보낼 파일 (호출 쪽이 이미 확인한 경로). 파일만 실패하면 예외 대신 그 대화에 실패 안내를 보냄
        (본문은 이미 갔으므로 다시 보내면 중복)."""


    # 선택: 받은 메시지에 반응(이모지) 달기. 없는 채널은 ingress 가 글 안내로 대신함
    # def react(self, thread_ref: str, external_id: str, emoji: str) -> None
    # 선택: 사람 간 메시지 (user:<이름|ID> 주소). Slack relay 모드만. 보낸 external_id
    # def send_peer(self, to: str, text: str, footer: str | None) -> str | None


NAMES = ("telegram", "slack")
LANE = "relay"  # 에이전트 선로: 주 채널과 함께 받는 공유 relay (설정 relay_link). 고르는 채널이 아니라 NAMES 에 없음


def get(name: str, conn) -> Channel:
    if name == "telegram":
        from stoner.channels import telegram
        return telegram.from_settings(conn)
    if name == "slack":
        from stoner.channels import slack
        return slack.from_settings(conn)
    if name == LANE:
        from stoner.channels.slack import relay
        return relay.from_settings(conn, LANE)
    raise ValueError(name)
