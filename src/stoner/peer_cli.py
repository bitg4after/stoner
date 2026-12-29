"""stoner peer: 다른 사람과 주고받는 메시지의 키 대조·에이전트 주소·승인 위치 (relay_trust.py, docs/spec/relay-v1.md#에이전트-메시지).
verify·untrust·approval·agent add/revoke·fingerprint --replace 는 신뢰를 바꾸므로 에이전트가 부르면 guard 가 확인을 받음."""
import os
import re
import time
from pathlib import Path

from stoner import i18n, relay_trust, store
from stoner.channels import ChannelError

_EN = {
    "지문을 확인한 상대의 새 질문만 사전 허용. 답장은 별도 확인": "Allow new questions from a verified sender. Replies still need confirmation",
    "이 PC 승인과 상대 지문 확인 필요": "Local approval and a verified peer key required",
    "사람 간 메시지의 키 대조·에이전트 주소·승인 위치 (relay)":
        "messages between people: key checks, agent addresses, where to approve (relay)",
    "내 키 지문 보기 (상대에게 직접 보냄)": "show my key fingerprint (send it to them directly)",
    "relay 의 내 키를 이 PC 의 키로 바꿈": "replace my key on the relay with this PC's key",
    "상대에게 직접 받은 지문을 대조": "check a fingerprint you got from them directly",
    "상대의 키를 폐기 (새 지문을 대조할 때까지 안 받음)":
        "revoke their keys (nothing is received until a new fingerprint is verified)",
    "고정한 상대 키 보기": "list pinned keys",
    "받은 요청을 승인하는 곳 보기·바꾸기": "show or change where received requests are approved",
    "보낸·받은 메시지의 처리 상태": "state of a sent or received message",
    "내 에이전트 주소 등록·보기·폐기": "register, list or revoke my agent addresses",
    "stoner 를 거치지 않고 자기 토큰으로 직접 받는 에이전트":
        "an agent that receives directly with its own token, without stoner",
    "--direct: 토큰을 담을 파일 (권한 600)": "--direct: file to put the token in (mode 600)",
    "relay 를 쓰지 않음 → stoner channel link relay <코드>": "the relay is not in use → stoner channel link relay <code>",
    "서명에 필요한 패키지 없음 → uv pip install 'stoner[relay-sign]' 뒤 stoner listen --restart":
        "the signing package is missing → uv pip install 'stoner[relay-sign]', then stoner listen --restart",
    "relay 가 이 기능이 없는 옛 버전 — relay 업데이트 필요": "the relay is too old for this — update the relay",
    "내 지문: {fp}": "my fingerprint: {fp}",
    "상대에게 직접(본인 Slack 계정 DM·전화) 보낼 것. 상대가 실행: stoner peer verify {user} {fp}":
        "send it to them directly (your own Slack account, a call). They run: stoner peer verify {user} {fp}",
    "키 저장 실패 (macOS 키체인)": "could not store the key (macOS Keychain)",
    "이 PC 의 키로 바꿈 — 상대마다 새 지문을 다시 대조해야 내 글을 받음":
        "switched to this PC's key — each contact must verify the new fingerprint before receiving from you",
    "키 확인됨: {addr}": "key verified: {addr}",
    "지문이 다름: {addr} — relay 가 다른 키를 줬을 수 있음. 확인될 때까지 이 키를 쓰지 않음. 지문을 상대에게 직접 다시 받을 것":
        "fingerprint mismatch: {addr} — the relay may have given another key. It is not used until verified. Get the fingerprint from them again",
    "폐기한 키: {addr} — 다시 쓸 수 없음. 상대가 새 키를 만들어야 함": "revoked key: {addr} — cannot be used again. They need a new key",
    "키 없음: {addr} — 상대가 아직 키를 올리지 않음": "no key: {addr} — they have not uploaded one yet",
    "폐기함: {addr} 의 키 {n}개 — 새 지문을 대조할 때까지 이 상대의 글을 받지 않음":
        "revoked: {n} key(s) of {addr} — nothing is received from them until a new fingerprint is verified",
    "주소는 Slack ID 또는 Slack ID/에이전트 이름: {addr}": "the address is a Slack ID or Slack ID/agent name: {addr}",
    "고정한 키 없음": "no pinned keys",
    "확인됨": "verified", "확인 안 됨": "not verified", "막음": "blocked", "바뀜": "replaced", "폐기": "revoked",
    "승인 위치: {place}": "approval happens on: {place}",
    "relay (공유 앱의 버튼)": "the relay (buttons in the shared app)",
    "이 PC (개인 대화 채널의 버튼)": "this PC (buttons in your own chat channel)",
    "다른 PC": "another PC",
    "이 PC 에서 승인하려면 개인 앱·Telegram 과 relay 를 함께 써야 함 → stoner channel split 또는 stoner channel link relay <코드>":
        "approving on this PC needs your own app or Telegram next to the relay → stoner channel split or stoner channel link relay <code>",
    "PC 가 꺼져 있으면 버튼이 늦게 뜸. 24시간 안에 받지 못한 요청은 자동 거절":
        "buttons appear only while this PC is on. Requests not picked up within 24 hours are declined",
    "등록함: {addr}": "registered: {addr}",
    "토큰을 받을 프로그램이 쓸 파일을 --out 으로 줄 것 (화면에는 토큰을 보이지 않음)":
        "give a file for the program that uses the token with --out (the token is never printed)",
    "이미 있는 파일: {path}": "file exists: {path}",
    "토큰 저장: {path} (이 파일을 가진 프로그램이 이 이름으로 메시지를 주고받음)":
        "token saved: {path} (whoever has this file can send and receive as this agent)",
    "폐기함: {name} (같은 이름은 90일 동안 못 씀)": "revoked: {name} (the name is reserved for 90 days)",
    "에이전트 없음": "no agents",
    "relay 메시지 기록 없음: #{id}": "no relay message on record: #{id}",
}
t = i18n.translator(_EN)
ADDRESS_RE = re.compile(r"[UW][A-Z0-9]{2,}(?:/[a-z0-9][a-z0-9-]{0,31})?")
_STATE = {"verified": "확인됨", "pinned": "확인 안 됨", "blocked": "막음", "replaced": "바뀜", "revoked": "폐기"}


def add_parser(sub) -> None:
    p = sub.add_parser("peer", help=t("사람 간 메시지의 키 대조·에이전트 주소·승인 위치 (relay)"))
    s = p.add_subparsers(dest="peer_cmd", required=True)
    fp = s.add_parser("fingerprint", help=t("내 키 지문 보기 (상대에게 직접 보냄)"))
    fp.add_argument("--replace", action="store_true", help=t("relay 의 내 키를 이 PC 의 키로 바꿈"))
    v = s.add_parser("verify", help=t("상대에게 직접 받은 지문을 대조"))
    v.add_argument("address", metavar="ID[/AGENT]")
    v.add_argument("fingerprint")
    u = s.add_parser("untrust", help=t("상대의 키를 폐기 (새 지문을 대조할 때까지 안 받음)"))
    u.add_argument("address", metavar="ID[/AGENT]")
    s.add_parser("keys", help=t("고정한 상대 키 보기"))
    q = s.add_parser("questions", help=t("지문을 확인한 상대의 새 질문만 사전 허용. 답장은 별도 확인"))
    q.add_argument("address", metavar="ID[/AGENT]")
    q.add_argument("action", choices=["allow", "revoke"])
    ap = s.add_parser("approval", help=t("받은 요청을 승인하는 곳 보기·바꾸기"))
    ap.add_argument("place", nargs="?", choices=["relay", "local"])
    st = s.add_parser("status", help=t("보낸·받은 메시지의 처리 상태"))
    st.add_argument("id")
    a = s.add_parser("agent", help=t("내 에이전트 주소 등록·보기·폐기")).add_subparsers(dest="agent_cmd", required=True)
    add = a.add_parser("add")
    add.add_argument("name")
    add.add_argument("--description", default="")
    add.add_argument("--direct", action="store_true", help=t("stoner 를 거치지 않고 자기 토큰으로 직접 받는 에이전트"))
    add.add_argument("--out", type=Path, help=t("--direct: 토큰을 담을 파일 (권한 600)"))
    ls = a.add_parser("list")
    ls.add_argument("--user", metavar="ID")
    a.add_parser("revoke").add_argument("name")


def _relay(conn):
    from stoner import ingress
    from stoner.channels.slack import cli as slack_cli, relay as slack_relay
    if not slack_cli._uses_relay(conn):
        raise SystemExit(t("relay 를 쓰지 않음 → stoner channel link relay <코드>"))
    lane = store.get_setting(conn, ingress.RELAY_LINK, "off") == "on"
    return slack_relay.from_settings(conn, ingress.LANE if lane else slack_relay.NAME), lane


def main(args) -> None:
    conn = store.connect()
    try:
        _run(conn, args)
    except ChannelError as e:
        if getattr(e, "code", None) == "not_found":
            raise SystemExit(t("relay 가 이 기능이 없는 옛 버전 — relay 업데이트 필요")) from None
        raise SystemExit(str(e)) from None


def _run(conn, args) -> None:
    now = time.time()
    if args.peer_cmd == "keys":
        rows = relay_trust.rows(conn)
        for addr, fp, _, _, state, first in rows:
            print(f"{addr}  {t(_STATE[state])}  {fp}  {time.strftime('%Y-%m-%d', time.localtime(first))}")
        if not rows:
            print(t("고정한 키 없음"))
        return
    if args.peer_cmd in ("verify", "untrust", "questions") and not ADDRESS_RE.fullmatch(args.address):
        raise SystemExit(t("주소는 Slack ID 또는 Slack ID/에이전트 이름: {addr}", addr=args.address))
    if args.peer_cmd == "questions":
        if not relay_trust.questions(conn, args.address, args.action == "allow", now):
            raise SystemExit(t("이 PC 승인과 상대 지문 확인 필요"))
        print(f"{args.address} question: {args.action}")
        return
    if args.peer_cmd == "untrust":  # relay 없이도 됨 (relay 가 뚫렸을 때 쓰는 명령)
        print(t("폐기함: {addr} 의 키 {n}개 — 새 지문을 대조할 때까지 이 상대의 글을 받지 않음", addr=args.address,
                n=relay_trust.untrust(conn, args.address, now)))
        return
    relay, lane = _relay(conn)
    if args.peer_cmd in ("verify", "fingerprint") and not relay_trust.available():
        raise SystemExit(t("서명에 필요한 패키지 없음 → uv pip install 'stoner[relay-sign]' 뒤 stoner listen --restart"))
    if args.peer_cmd == "fingerprint":
        _fingerprint(conn, relay, args.replace, now)
    elif args.peer_cmd == "verify":
        result = relay_trust.verify(conn, relay, args.address, args.fingerprint, now)
        text = {"verified": "키 확인됨: {addr}", "no_key": "키 없음: {addr} — 상대가 아직 키를 올리지 않음",
                "revoked": "폐기한 키: {addr} — 다시 쓸 수 없음. 상대가 새 키를 만들어야 함",
                "mismatch": "지문이 다름: {addr} — relay 가 다른 키를 줬을 수 있음. 확인될 때까지 이 키를 쓰지 않음. "
                            "지문을 상대에게 직접 다시 받을 것"}[result]
        if result != "verified":
            raise SystemExit(t(text, addr=args.address))
        print(t(text, addr=args.address))
    elif args.peer_cmd == "approval":
        _approval(conn, relay, lane, args.place)
    elif args.peer_cmd == "status":
        relay_id = relay_trust.known_id(conn, args.id.lstrip("#"))
        if not relay_id:
            raise SystemExit(t("relay 메시지 기록 없음: #{id}", id=args.id.lstrip("#")))
        r = relay.message(relay_id)
        print(f"{relay_trust.address(r['from'], r['from_agent'])} → {relay_trust.address(r['to'], r['to_agent'])}  {r['kind']}  {r['state']}")
    else:
        _agent(relay, args)


def _fingerprint(conn, relay, replace: bool, now: float) -> None:
    fp = relay_trust.publish(conn, relay, now, print, replace=replace)
    if not fp:
        if relay_trust.published(conn).get("conflict"):
            raise SystemExit(relay_trust.t("이 PC 의 키가 relay 에 올라간 내 키와 다름 (다른 PC 에서 먼저 올림) → "
                                           "이 PC 의 키로 바꾸려면 stoner peer fingerprint --replace"))
        relay.get_key(relay.me()["user_id"])  # 옛 relay 면 여기서 not_found, 아니면 키체인 문제
        raise SystemExit(t("키 저장 실패 (macOS 키체인)"))
    user = relay_trust.published(conn)["user"]
    if replace:
        print(t("이 PC 의 키로 바꿈 — 상대마다 새 지문을 다시 대조해야 내 글을 받음"))
    print(t("내 지문: {fp}", fp=fp))
    print(t("상대에게 직접(본인 Slack 계정 DM·전화) 보낼 것. 상대가 실행: stoner peer verify {user} {fp}", user=user, fp=fp))


def _approval(conn, relay, lane: bool, place: str | None) -> None:
    if place == "local" and not lane:
        raise SystemExit(t("이 PC 에서 승인하려면 개인 앱·Telegram 과 relay 를 함께 써야 함 → stoner channel split 또는 "
                           "stoner channel link relay <코드>"))
    r = relay.approval(place)
    if place:
        with conn:
            store.set_setting(conn, relay_trust.APPROVAL, place)
    here = "relay (공유 앱의 버튼)" if r["place"] == "relay" else "이 PC (개인 대화 채널의 버튼)" if r["current"] else "다른 PC"
    print(t("승인 위치: {place}", place=t(here)))
    if place == "local":
        print(t("PC 가 꺼져 있으면 버튼이 늦게 뜸. 24시간 안에 받지 못한 요청은 자동 거절"))


def _agent(relay, args) -> None:
    if args.agent_cmd == "list":
        rows = relay.agents(args.user)
        for a in rows:
            print("  ".join(x for x in (a["name"], a.get("kind"), a.get("description")) if x))
        if not rows:
            print(t("에이전트 없음"))
        return
    if args.agent_cmd == "revoke":
        relay.revoke_agent(args.name)
        print(t("폐기함: {name} (같은 이름은 90일 동안 못 씀)", name=args.name))
        return
    if args.direct and not args.out:
        raise SystemExit(t("토큰을 받을 프로그램이 쓸 파일을 --out 으로 줄 것 (화면에는 토큰을 보이지 않음)"))
    fd = None
    if args.direct:
        try:  # 등록 전에 파일부터 (토큰은 한 번만 받을 수 있음)
            fd = os.open(args.out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise SystemExit(t("이미 있는 파일: {path}", path=args.out)) from None
    try:
        r = relay.add_agent(args.name, "direct" if args.direct else "stoner", args.description)
    except ChannelError:
        if fd is not None:
            os.close(fd)
            args.out.unlink()
        raise
    print(t("등록함: {addr}", addr=relay_trust.address(relay.me()["user_id"], r["name"])))
    if fd is not None:
        with os.fdopen(fd, "w") as f:
            f.write(f"Authorization: Bearer {r['token']}\n")
        print(t("토큰 저장: {path} (이 파일을 가진 프로그램이 이 이름으로 메시지를 주고받음)", path=args.out))
