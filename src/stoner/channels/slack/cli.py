"""stoner channel setup·link·allow slack, doctor 상태 줄, uninstall 정리. 비밀값은 화면·로그에 출력하지 않음."""
import fcntl
import getpass
import json
import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager

from stoner import i18n, store
from stoner.channels import LANE, ChannelError, keychain
from stoner.channels.slack import app as slack, relay as slack_relay

NAME = "slack"
MODES = ("app", "relay")
RELAY_LINK, LANE_USERS, BACKUP = "relay_link", f"{LANE}_allowed_users", "relay_split_backup"
SETTINGS = ("slack_mode", "slack_relay_url", "slack_allowed_users", "slack_chat", RELAY_LINK, LANE_USERS, BACKUP)
LOCK_WAIT = 60  # 끈 listen 이 끝나기를 기다리는 시간 (초). 받기 한 번이 최대 25초

_EN = {
    "1) https://api.slack.com/apps → Create New App → From a manifest → 아래 파일 내용 붙여넣기":
        "1) https://api.slack.com/apps → Create New App → From a manifest → paste the file below",
    "2) Basic Information → App-Level Tokens → connections:write 범위로 토큰 만들기 (xapp-…)":
        "2) Basic Information → App-Level Tokens → create a token with connections:write (xapp-…)",
    "3) Install App → 워크스페이스에 설치 → Bot User OAuth Token 복사 (xoxb-…)":
        "3) Install App → install to the workspace → copy the Bot User OAuth Token (xoxb-…)",
    "봇 토큰 (xoxb-…, 화면에 안 보임): ": "bot token (xoxb-…, hidden): ",
    "앱 토큰 (xapp-…, 화면에 안 보임): ": "app token (xapp-…, hidden): ",
    "토큰 모양이 아님 ({what}: '{prefix}…' 이어야 함, 길이 {n})": "not a token ({what}: must start with '{prefix}', length {n})",
    "키체인 저장 실패: {service}": "failed to save to the keychain: {service}",
    "키체인에 저장: {services}": "saved to the keychain: {services}",
    "터미널이 아니라 토큰을 묻지 않음. 직접 등록: security add-generic-password -U -s {service} -a {account} -w":
        "not a terminal, so tokens are not asked. Register yourself: security add-generic-password -U -s {service} -a {account} -w",
    "다음: Slack 에서 /stoner-link (또는 봇에게 DM) 하면 user_id 를 알려 줌 → stoner config set slack_allowed_users <user_id> → stoner listen --channel slack":
        "next: run /stoner-link in Slack (or DM the bot) and it tells you your user_id → stoner config set slack_allowed_users <user_id> → stoner listen --channel slack",
    "relay 주소는 https:// 여야 함 (http:// 는 127.0.0.1·localhost·::1 만)":
        "the relay URL must be https:// (http:// only for 127.0.0.1, localhost, ::1)",
    "터미널이 아니라 연결할 계정을 확인할 수 없음 → 터미널에서 실행하거나 --yes": "not a terminal, so the account cannot be confirmed → run in a terminal or pass --yes",
    "relay 가 알려 준 계정: {name} ({uid})": "account reported by the relay: {name} ({uid})",
    "이 계정으로 연결? [y/N] ": "link to this account? [y/N] ",
    "연결 취소 — 아무것도 저장 안 함": "link cancelled — nothing saved",
    "Slack 에서 /stoner-link → 응답에 보이는 stoner channel link slack … 명령을 이 PC 터미널에서 그대로 실행 (내 Slack 앱을 쓰려면 --mode app)":
        "run /stoner-link in Slack → run the stoner channel link slack … command it shows in this PC's terminal (own Slack app: --mode app)",
    "Slack 모드: {mode}": "Slack mode: {mode}",
    "relay 주소 없음 → Slack /stoner-link 응답의 명령을 --server 까지 그대로 실행 (또는 --server <주소>)":
        "no relay URL → run the command from the Slack /stoner-link reply as is, including --server (or pass --server <URL>)",
    "연결 실패: {err}": "link failed: {err}",
    "연결됨: {name} ({uid}) → 허용 사용자로 등록, 기기 토큰은 키체인 {service}": "linked: {name} ({uid}) → registered as the allowed user, device token in keychain {service}",
    "dispatcher_command 자동 저장 (감지: {tool})": "saved dispatcher_command (detected: {tool})",
    "dispatcher 를 띄울 터미널 도구를 못 찾음 → 직접 설정: stoner config set dispatcher_command '<명령>'":
        "no terminal tool found to start the dispatcher → set it yourself: stoner config set dispatcher_command '<command>'",
    "listen 상시 실행 이미 등록됨: {plist}": "listen always-on already registered: {plist}",
    "Slack 메시지 받기 상시 실행 (끄기: stoner install-listen --uninstall)":
        "receiving Slack messages always on (turn off: stoner install-listen --uninstall)",
    "macOS 가 아니라 상시 실행 등록 안 함 → stoner listen --channel slack 을 켜 둘 것":
        "not macOS, so always-on is not registered → keep stoner listen --channel slack running",
    "사람 간 메시지 받기 정책은 relay 모드에서만": "person-to-person message policy is relay mode only",
    "받기 정책: {mode} — {label}": "receive policy: {mode} — {label}",
    "(비어 있음)": "(empty)",
    "없음 → stoner listen --channel slack 못 씀 (Slack 에서 /stoner-link → 응답의 명령 실행)":
        "missing → stoner listen --channel slack unavailable (run /stoner-link in Slack → run the command it shows)",
    "app 모드": "app mode", "relay 모드": "relay mode",
    "토큰 없음·모양 아님: {what}": "token missing or malformed: {what}",
    "Slack 키체인 항목({items})도 지울까?": "also delete the Slack keychain items ({items})?",
    "Slack 키체인 삭제: {items}": "deleted Slack keychain items: {items}",
    "Slack 키체인 남김: {items}": "kept Slack keychain items: {items}",
    "기기 목록은 relay 모드에서만": "the device list is only for relay mode",
    "끊은 기기: {n}개": "revoked devices: {n}",
    "연결": "linked",
    "마지막": "last",
    "지금은 개인 앱 모드. 이 연결을 어떻게 쓸지:\n  1) 함께 쓰기 — 나와의 대화는 개인 앱, 다른 사람 요청은 relay (권장)\n  2) 바꾸기 — 개인 앱을 그만 쓰고 relay 만":
        "This PC uses your own Slack app. How should this link be used?\n  1) together — your chat stays in your own app, requests from others come over the relay (recommended)\n  2) switch — stop using your own app and use the relay only",
    "번호 [1]: ": "number [1]: ",
    "지금은 개인 앱 모드라 그대로 바꾸지 않음 → 함께 쓰기: stoner channel link relay <코드> --server <주소> · 바꾸기: stoner channel setup slack --server <주소> 뒤 다시 실행":
        "this PC uses your own Slack app, so it is not switched silently → together: stoner channel link relay <code> --server <URL> · switch: stoner channel setup slack --server <URL>, then run this again",
    "주 채널이 이미 relay 라 함께 쓸 수 없음 → 개인 앱으로 나누기: stoner channel split":
        "the main channel already is the relay, so it cannot be added → separate it from your own app: stoner channel split",
    "승인 위치가 이 PC 로 돼 있음 → 먼저 stoner peer approval relay":
        "approval is set to this PC → first run stoner peer approval relay",
    "에이전트 선로 연결됨: {name} ({uid}), 기기 토큰은 키체인 {service}": "agent lane linked: {name} ({uid}), device token in keychain {service}",
    "적용: stoner listen --restart (끄기: stoner config set relay_link off 뒤 다시 시작)":
        "apply: stoner listen --restart (turn off: stoner config set relay_link off, then restart)",
    "relay 모드에서만 나눌 수 있음 → 개인 앱에 relay 를 더하려면 stoner channel link relay <코드> --server <주소>":
        "only relay mode can be split → to add the relay to your own app: stoner channel link relay <code> --server <URL>",
    "되돌릴 기록 없음 (stoner channel split 을 한 적이 없음) → 선로만 끄기: stoner config set relay_link off":
        "nothing to undo (stoner channel split was not run) → turn off the lane only: stoner config set relay_link off",
    "처리를 기다리는 사람 간 메시지 {n}건 → [승인]·[거절] 또는 [보내기]·[취소] 를 누른 뒤 다시 (전환하면 옛 글의 버튼이 안 통함)":
        "{n} person-to-person messages are waiting → press [Approve]/[Decline] or [Send]/[Cancel], then run this again (old buttons stop working after the switch)",
    "개인 앱 토큰 확인 실패: {err} — 아무것도 바꾸지 않음": "could not verify your app's tokens: {err} — nothing changed",
    "listen 이 {sec}초 안에 끝나지 않음 → 직접 띄운 stoner listen 을 끄고 다시. 아무것도 바꾸지 않음":
        "listen did not stop within {sec}s → stop the stoner listen you started by hand and run this again. Nothing changed",
    "나눔: 나와의 대화는 개인 앱, 다른 사람 요청은 relay": "separated: your chat is in your own app, requests from others come over the relay",
    "되돌림: relay 하나로 받음 (개인 앱 토큰은 키체인에 남김)": "undone: everything comes over the relay again (your app's tokens stay in the keychain)",
    "마지막: 새 봇에게 DM 을 한 번 보낼 것 → 그 대화로 알림이 감. 열린 권한 확인은 /pending 으로 다시 받기 (되돌리기: stoner channel split --undo)":
        "last step: DM the new bot once → notices go to that chat. Get open permission prompts again with /pending (undo: stoner channel split --undo)",
    "listen 이 상시 실행이 아님 → stoner listen --channel slack 을 다시 띄울 것": "listen is not always on → start stoner listen --channel slack again",
    "꺼짐 (개인 앱·Telegram 과 함께 쓰기: stoner channel link relay <코드>)": "off (use it with your own app or Telegram: stoner channel link relay <code>)",
    "꺼짐: 주 채널이 이미 relay": "off: the main channel already is the relay",
    "기기 토큰·주소·허용 사용자가 없음 → stoner channel link relay <코드> --server <주소>":
        "no device token, URL or allowed user → stoner channel link relay <code> --server <URL>",
    "* = 이 기기 · 끊기: stoner channel devices slack --revoke <id> | --revoke-others":
        "* = this device · revoke: stoner channel devices slack --revoke <id> | --revoke-others",
}
t = i18n.translator(_EN)


def _tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _ask_secret(prompt: str, pattern, what: str, prefix: str) -> str:
    value = getpass.getpass(t(prompt)).strip()
    if not pattern.fullmatch(value):
        raise SystemExit(t("토큰 모양이 아님 ({what}: '{prefix}…' 이어야 함, 길이 {n})", what=what, prefix=prefix,
                           n=len(value)))
    return value


def _app_steps() -> None:
    print(t("1) https://api.slack.com/apps → Create New App → From a manifest → 아래 파일 내용 붙여넣기"))
    print(f"   {slack.MANIFEST}")
    print(t("2) Basic Information → App-Level Tokens → connections:write 범위로 토큰 만들기 (xapp-…)"))
    print(t("3) Install App → 워크스페이스에 설치 → Bot User OAuth Token 복사 (xoxb-…)"))


def _register_app_tokens() -> None:
    if _tty():
        bot = _ask_secret("봇 토큰 (xoxb-…, 화면에 안 보임): ", slack.BOT_RE, "bot", "xoxb-")
        app = _ask_secret("앱 토큰 (xapp-…, 화면에 안 보임): ", slack.APP_RE, "app", "xapp-")
        for service, account, value in ((slack.KEYCHAIN_BOT, "bot", bot), (slack.KEYCHAIN_APP, "app", app)):
            if not keychain.put(service, account, value):
                raise SystemExit(t("키체인 저장 실패: {service}", service=service))
        print(t("키체인에 저장: {services}", services=f"{slack.KEYCHAIN_BOT}, {slack.KEYCHAIN_APP}"))
    else:
        for service, account in ((slack.KEYCHAIN_BOT, "bot"), (slack.KEYCHAIN_APP, "app")):
            print(t("터미널이 아니라 토큰을 묻지 않음. 직접 등록: security add-generic-password -U -s {service} -a {account} -w",
                    service=service, account=account))


def setup(mode: str | None, server: str | None) -> None:
    """기본(relay)은 묻지 않고 안내만: 모드·주소·기기 토큰은 link 가 정함. app 모드(내 Slack 앱·토큰)는 --mode app 고급 옵션."""
    if mode not in (None, *MODES):
        raise SystemExit(f"--mode {'|'.join(MODES)}")
    conn = store.connect()
    if mode == "app":
        _app_steps()
        _register_app_tokens()
        with conn:
            store.set_setting(conn, "slack_mode", "app")
        print(t("Slack 모드: {mode}", mode="app"))
        print(t("다음: Slack 에서 /stoner-link (또는 봇에게 DM) 하면 user_id 를 알려 줌 → stoner config set slack_allowed_users <user_id> → "
                "stoner listen --channel slack"))
        return
    if server:
        set_relay(server)
    print(t("Slack 에서 /stoner-link → 응답에 보이는 stoner channel link slack … 명령을 이 PC 터미널에서 그대로 실행 "
            "(내 Slack 앱을 쓰려면 --mode app)"))


def set_relay(server: str) -> None:
    """relay 모드와 주소만 저장. 연결 방법 안내는 부르는 쪽이 함 (stoner setup 은 마지막 '다음 단계' 에 한 번)."""
    server = server.rstrip("/")
    check_base(server)
    conn = store.connect()
    with conn:
        store.set_setting(conn, "slack_mode", "relay")
        store.set_setting(conn, "slack_relay_url", server)
    conn.close()
    print(t("Slack 모드: {mode}", mode=f"relay ({server})"))


def check_base(base: str) -> None:
    """쓸 수 없는 relay 주소면 안내와 함께 SystemExit."""
    try:
        slack_relay.check_base(base)
    except (ChannelError, ValueError):  # ValueError: 'https://[' 처럼 urlsplit 이 못 읽는 주소
        raise SystemExit(t("relay 주소는 https:// 여야 함 (http:// 는 127.0.0.1·localhost·::1 만)")) from None


def lane_conflict(conn) -> bool:
    """주 채널이 이미 relay 인지: 에이전트 선로까지 켜면 같은 대기열을 두 번 읽음. Telegram 이 주 채널이면 상관없음."""
    from stoner import install
    return store.get_setting(conn, "slack_mode", "") == "relay" and install.listen_plist_channel() != "telegram"


def _uses_relay(conn) -> bool:
    return store.get_setting(conn, "slack_mode", "") == "relay" or store.get_setting(conn, RELAY_LINK, "") == "on"


def link(code: str, server: str | None, yes: bool = False, lane: bool = False) -> None:
    """이 명령 하나로 연결 끝: relay 모드·주소·기기 토큰·허용 사용자 저장 → dispatcher_command(비었으면 감지값) →
    listen 상시 실행(macOS launchd, 이미 있으면 건너뜀). 주소는 --server(/stoner-link 응답 명령에 실림) > 저장된 값.
    저장 전에 relay 가 알려 준 계정을 보여 주고 확인받음 (yes 면 생략).
    lane: 주 채널(개인 앱·Telegram)은 그대로 두고 에이전트 선로로 더함 (stoner channel link relay)."""
    conn = store.connect()
    base = (server or store.get_setting(conn, "slack_relay_url", "")).rstrip("/")
    if not base:
        raise SystemExit(t("relay 주소 없음 → Slack /stoner-link 응답의 명령을 --server 까지 그대로 실행 (또는 --server <주소>)"))
    check_base(base)
    if not yes and not _tty():  # 코드는 한 번만 쓰이므로 relay 에 보내기 전에 멈춤
        raise SystemExit(t("터미널이 아니라 연결할 계정을 확인할 수 없음 → 터미널에서 실행하거나 --yes"))
    if not lane and store.get_setting(conn, "slack_mode", "") == "app":  # /stoner-link 안내를 그대로 실행한 개인 앱 사용자
        if yes or not _tty():
            raise SystemExit(t("지금은 개인 앱 모드라 그대로 바꾸지 않음 → 함께 쓰기: stoner channel link relay <코드> --server <주소> · "
                               "바꾸기: stoner channel setup slack --server <주소> 뒤 다시 실행"))
        print(t("지금은 개인 앱 모드. 이 연결을 어떻게 쓸지:\n  1) 함께 쓰기 — 나와의 대화는 개인 앱, 다른 사람 요청은 relay (권장)\n"
                "  2) 바꾸기 — 개인 앱을 그만 쓰고 relay 만"))
        choice = input(t("번호 [1]: ")).strip() or "1"
        if choice not in ("1", "2"):
            raise SystemExit(t("연결 취소 — 아무것도 저장 안 함"))
        lane = choice == "1"
    if lane and lane_conflict(conn):
        raise SystemExit(t("주 채널이 이미 relay 라 함께 쓸 수 없음 → 개인 앱으로 나누기: stoner channel split"))
    try:
        r = slack_relay.link(base, code, socket.gethostname()[:80])
    except ChannelError as e:
        raise SystemExit(t("연결 실패: {err}", err=e)) from None
    # 허용 사용자를 relay 가 준 user_id 로 채우므로, 바꿔치기된 응답이면 사람이 여기서 거름
    print(t("relay 가 알려 준 계정: {name} ({uid})", name=r.get("user_name"), uid=r.get("user_id")))
    if not yes and input(t("이 계정으로 연결? [y/N] ")).strip().lower() not in ("y", "yes"):
        raise SystemExit(t("연결 취소 — 아무것도 저장 안 함"))
    token = r.get("token") or ""
    if not slack_relay.TOKEN_RE.fullmatch(token) or not keychain.put(slack_relay.KEYCHAIN_RELAY, "device", token):
        raise SystemExit(t("키체인 저장 실패: {service}", service=slack_relay.KEYCHAIN_RELAY))
    if lane:
        with conn:
            store.set_setting(conn, "slack_relay_url", base)
            store.set_setting(conn, LANE_USERS, r.get("user_id", ""))
            store.set_setting(conn, "slack_relay_rotated_at", str(int(time.time())))
            store.set_setting(conn, RELAY_LINK, "on")
        print(t("에이전트 선로 연결됨: {name} ({uid}), 기기 토큰은 키체인 {service}", name=r.get("user_name"),
                uid=r.get("user_id"), service=slack_relay.KEYCHAIN_RELAY))
        print(t("적용: stoner listen --restart (끄기: stoner config set relay_link off 뒤 다시 시작)"))
        return
    with conn:
        old = _cursor(conn, NAME)
        if old and not old.isdecimal():  # 개인 앱 → relay: 앱 커서(JSON)를 relay 에 보내면 400, 옛 봇의 DM 으로는 알림이 안 감
            _set_cursor(conn, NAME, _cursor(conn, LANE))
            _set_cursor(conn, LANE, None)
            store.set_setting(conn, "slack_chat", "")
            store.set_setting(conn, "slack_threads_since", str(time.time()))
        store.set_setting(conn, "slack_mode", "relay")
        store.set_setting(conn, RELAY_LINK, "off")  # relay 가 주 채널이 되면 선로는 뜻이 없음
        store.set_setting(conn, "slack_relay_url", base)
        # relay 는 이 사람 메시지만 주므로 허용 사용자는 연결한 본인
        store.set_setting(conn, "slack_allowed_users", r.get("user_id", ""))
        store.set_setting(conn, "slack_relay_rotated_at", str(int(time.time())))
    print(t("연결됨: {name} ({uid}) → 허용 사용자로 등록, 기기 토큰은 키체인 {service}", name=r.get("user_name"),
            uid=r.get("user_id"), service=slack_relay.KEYCHAIN_RELAY))
    _ensure_dispatcher(conn)
    conn.close()
    _ensure_listen()


def _ensure_dispatcher(conn) -> None:
    if store.get_setting(conn, "dispatcher_command", ""):
        return
    from stoner import ingress
    tool = ingress.detect_launcher()
    if not tool:
        print(t("dispatcher 를 띄울 터미널 도구를 못 찾음 → 직접 설정: stoner config set dispatcher_command '<명령>'"))
        return
    with conn:
        store.set_setting(conn, "dispatcher_command", f"preset:{tool}")  # 코드에 든 틀이라 승인 불필요
    print(t("dispatcher_command 자동 저장 (감지: {tool})", tool=tool))


def _ensure_listen() -> None:
    from stoner import install
    if sys.platform != "darwin":
        print(t("macOS 가 아니라 상시 실행 등록 안 함 → stoner listen --channel slack 을 켜 둘 것"))
        return
    plist = install.listen_plist_path()
    if plist.exists():
        print(t("listen 상시 실행 이미 등록됨: {plist}", plist=plist))
        return
    install.install_listen(NAME, dry_run=False, uninstall=False, show=False)
    print(t("Slack 메시지 받기 상시 실행 (끄기: stoner install-listen --uninstall)"))


def _waiting(conn, now: float) -> int:
    """옛 봇의 버튼을 눌러야 끝나는 사람 간 메시지 수 (relay 가 하루 지난 것은 스스로 거절함)."""
    from stoner import peer
    held = conn.execute("SELECT COUNT(*) FROM inbound WHERE status = ? AND received_at > ?", (peer.HELD, now - 86400))
    sends = conn.execute("SELECT COUNT(*) FROM outbound o JOIN message m ON m.id = o.message_id WHERE m.to_type = 'user' "
                         "AND o.status IN (?, ?) AND (m.expires_at IS NULL OR m.expires_at > ?)",
                         (peer.CONFIRM, peer.APPROVED, now))
    return held.fetchone()[0] + sends.fetchone()[0]


@contextmanager
def _listen_stopped():
    """상시 실행 listen 을 끄고 잠금을 쥔 동안 실행, 끝나면(실패해도) 다시 띄움. 도는 listen 이 옛 커서를 다시 쓰지 못하게."""
    from stoner import install
    domain, plist = f"gui/{os.getuid()}", install.listen_plist_path()
    managed = plist.exists()
    if managed:
        subprocess.run(["launchctl", "bootout", f"{domain}/{install.LISTEN_LABEL}"], capture_output=True)
    path = store.db_path().parent / "listen.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("a+") as f:
            deadline = time.monotonic() + LOCK_WAIT
            while True:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > deadline:
                        raise SystemExit(t("listen 이 {sec}초 안에 끝나지 않음 → 직접 띄운 stoner listen 을 끄고 다시. "
                                           "아무것도 바꾸지 않음", sec=LOCK_WAIT)) from None
                    time.sleep(0.2)
            yield
    finally:
        if managed:
            install.restart_listen()
        else:
            print(t("listen 이 상시 실행이 아님 → stoner listen --channel slack 을 다시 띄울 것"))


def _cursor(conn, channel: str) -> str | None:
    row = conn.execute("SELECT cursor FROM channel_cursor WHERE channel = ?", (channel,)).fetchone()
    return row[0] if row else None


def _set_cursor(conn, channel: str, cursor: str | None) -> None:
    conn.execute("DELETE FROM channel_cursor WHERE channel = ?", (channel,))
    if cursor is not None:
        conn.execute("INSERT INTO channel_cursor (channel, cursor, updated_at) VALUES (?, ?, ?)", (channel, cursor, time.time()))


def _stop_if_waiting(conn) -> None:
    if n := _waiting(conn, time.time()):
        raise SystemExit(t("처리를 기다리는 사람 간 메시지 {n}건 → [승인]·[거절] 또는 [보내기]·[취소] 를 누른 뒤 다시 "
                           "(전환하면 옛 글의 버튼이 안 통함)", n=n))


def split(undo: bool = False) -> None:
    """relay 하나로 받던 것을 개인 앱(주 채널) + relay(에이전트 선로)로 나눔. undo 는 나누기 전으로.
    설정·커서는 listen 을 끈 채 한 트랜잭션으로 바꿈 → 중간에 멈추면 그대로."""
    conn = store.connect()
    if undo:
        return _undo(conn)
    if store.get_setting(conn, "slack_mode", "") != "relay" or store.get_setting(conn, RELAY_LINK, "") == "on":
        raise SystemExit(t("relay 모드에서만 나눌 수 있음 → 개인 앱에 relay 를 더하려면 stoner channel link relay <코드> --server <주소>"))
    _stop_if_waiting(conn)
    if not (slack.BOT_RE.fullmatch(slack.bot_token() or "") and slack.APP_RE.fullmatch(slack.app_token() or "")):
        _app_steps()
        _register_app_tokens()
        if not _tty():
            raise SystemExit(1)
    try:  # 바꾸기 전에: 틀린 토큰으로 바꾸면 대화 창구가 끊김
        app = slack.from_settings(conn)
        app.bot_user()
        app.socket.app.call("apps.connections.open")
    except ChannelError as e:
        raise SystemExit(t("개인 앱 토큰 확인 실패: {err} — 아무것도 바꾸지 않음", err=e)) from None
    with _listen_stopped():
        _stop_if_waiting(conn)  # 확인하는 사이 새로 온 것
        cursor = _cursor(conn, NAME)
        cursor = cursor if cursor and cursor.isdecimal() else None  # 선로 커서는 정수 (앱 모드 때의 JSON 이 남아 있으면 처음부터)
        keep = {k: store.get_setting(conn, k, "") for k in ("slack_mode", "slack_allowed_users", "slack_chat")}
        with conn:
            store.set_setting(conn, BACKUP, json.dumps(keep, ensure_ascii=False))
            _set_cursor(conn, LANE, cursor)
            _set_cursor(conn, NAME, None)
            store.set_setting(conn, LANE_USERS, keep["slack_allowed_users"])
            store.set_setting(conn, "slack_mode", "app")
            store.set_setting(conn, "slack_chat", "")  # DM 채널 ID 는 봇마다 다름 → 새 봇에게 온 첫 DM 으로 채워짐
            store.set_setting(conn, "slack_threads_since", str(time.time()))
            store.set_setting(conn, RELAY_LINK, "on")
    print(t("나눔: 나와의 대화는 개인 앱, 다른 사람 요청은 relay"))
    print(t("마지막: 새 봇에게 DM 을 한 번 보낼 것 → 그 대화로 알림이 감. 열린 권한 확인은 /pending 으로 다시 받기 "
            "(되돌리기: stoner channel split --undo)"))


def _undo(conn) -> None:
    try:
        keep = json.loads(store.get_setting(conn, BACKUP, "") or "null")
    except ValueError:
        keep = None
    if not isinstance(keep, dict):
        raise SystemExit(t("되돌릴 기록 없음 (stoner channel split 을 한 적이 없음) → 선로만 끄기: stoner config set relay_link off"))
    if store.get_setting(conn, "relay_approval", "relay") == "local":  # 되돌리면 버튼이 다시 공유 앱에 올라감
        raise SystemExit(t("승인 위치가 이 PC 로 돼 있음 → 먼저 stoner peer approval relay"))
    _stop_if_waiting(conn)
    with _listen_stopped():
        _stop_if_waiting(conn)
        with conn:
            _set_cursor(conn, NAME, _cursor(conn, LANE))
            _set_cursor(conn, LANE, None)
            for k, v in keep.items():
                store.set_setting(conn, k, v)
            store.set_setting(conn, "slack_threads_since", str(time.time()))
            store.set_setting(conn, RELAY_LINK, "off")
            conn.execute("DELETE FROM setting WHERE key IN (?, ?)", (BACKUP, LANE_USERS))
    print(t("되돌림: relay 하나로 받음 (개인 앱 토큰은 키체인에 남김)"))


def peers(mode: str | None, allow: list[str], block: list[str], remove: list[str]) -> None:
    """받는 사람 정책 보기·고치기 (relay). 기본 blacklist(비면 전체 허용). remove 는 두 목록에서 모두 뺌."""
    from stoner import peer
    conn = store.connect()
    if not _uses_relay(conn):
        raise SystemExit(t("사람 간 메시지 받기 정책은 relay 모드에서만"))
    ch = slack_relay.from_settings(conn)
    change = {k: v for k, v in (("mode", mode), ("allow_add", allow), ("deny_add", block),
                                ("allow_remove", remove), ("deny_remove", remove)) if v}
    try:
        policy = peer.sync_policy(conn, ch, **change)
    except ChannelError as e:
        raise SystemExit(str(e)) from None
    print(t("받기 정책: {mode} — {label}", mode=policy["mode"], label=peer.label(policy)))
    for which in ("allow", "deny"):
        users = policy.get(which) or []
        print(f"{'whitelist' if which == 'allow' else 'blacklist'}: "
              + (", ".join(f"{u.get('name')} ({u.get('user_id')})" for u in users) or t("(비어 있음)")))


def devices(revoke: str | None, revoke_others: bool) -> None:
    """이 Slack 계정에 연결된 기기 보기·끊기 (relay). 모르는 기기가 보이면 끊고 /stoner-link 를 다시 할 것."""
    conn = store.connect()
    if not _uses_relay(conn):
        raise SystemExit(t("기기 목록은 relay 모드에서만"))
    ch = slack_relay.from_settings(conn)
    try:
        if revoke or revoke_others:
            n = ch.revoke(revoke, revoke_others)
            print(t("끊은 기기: {n}개", n=n))
        rows = ch.devices()
    except ChannelError as e:
        raise SystemExit(str(e)) from None
    for d in rows:
        seen = time.strftime("%m-%d %H:%M", time.localtime(d["last_seen"])) if d.get("last_seen") else "-"
        print(f"{'*' if d.get('current') else ' '} {d.get('id')}  {d.get('name') or '-'}  "
              f"{t('연결')} {time.strftime('%Y-%m-%d', time.localtime(d.get('created_at') or 0))}  "
              f"{t('마지막')} {seen} {d.get('last_ip') or ''}".rstrip())
    print(t("* = 이 기기 · 끊기: stoner channel devices slack --revoke <id> | --revoke-others"))


def status(conn) -> tuple[bool, str, str]:
    """doctor 줄 (ok, 내용, 없을 때 영향). 모드를 정하지 않았으면 키체인을 읽지 않음."""
    mode = store.get_setting(conn, "slack_mode", "")
    missing = t("없음 → stoner listen --channel slack 못 씀 (Slack 에서 /stoner-link → 응답의 명령 실행)")
    if mode == "app":
        bad = [w for w, tok, pat in (("bot", slack.bot_token(), slack.BOT_RE), ("app", slack.app_token(), slack.APP_RE))
               if not tok or not pat.fullmatch(tok)]
        return (not bad, t("app 모드"), t("토큰 없음·모양 아님: {what}", what=", ".join(bad)) if bad else "")
    if mode == "relay":
        url = store.get_setting(conn, "slack_relay_url", "")
        tok = slack_relay.device_token()
        ok = bool(url) and bool(tok and slack_relay.TOKEN_RE.fullmatch(tok))
        return (ok, f"{t('relay 모드')} ({url})", "" if ok else t(
            "Slack 에서 /stoner-link → 응답에 보이는 stoner channel link slack … 명령을 이 PC 터미널에서 그대로 실행 "
            "(내 Slack 앱을 쓰려면 --mode app)"))
    return False, "", missing


def lane_status(conn) -> tuple[bool, str]:
    """doctor 의 에이전트 선로 줄 (ok, 내용). 꺼져 있으면 키체인을 읽지 않음."""
    if store.get_setting(conn, RELAY_LINK, "off") != "on":
        return True, t("꺼짐 (개인 앱·Telegram 과 함께 쓰기: stoner channel link relay <코드>)")
    if lane_conflict(conn):
        return False, t("꺼짐: 주 채널이 이미 relay")
    url, tok = store.get_setting(conn, "slack_relay_url", ""), slack_relay.device_token()
    if url and store.get_setting(conn, LANE_USERS, "") and tok and slack_relay.TOKEN_RE.fullmatch(tok):
        return True, url
    return False, t("기기 토큰·주소·허용 사용자가 없음 → stoner channel link relay <코드> --server <주소>")


KEYCHAIN_ITEMS = (slack.KEYCHAIN_BOT, slack.KEYCHAIN_APP, slack_relay.KEYCHAIN_RELAY, "stoner.relay.sign")


def uninstall(yes: bool, dry_run: bool, ask) -> None:
    """키체인 항목은 확인 후 지움 (--yes 면 묻지 않음). 지우면 DB 의 Slack 설정도 같이 지움 (데이터 폴더를 남기는 경우 대비)."""
    items = [s for s in KEYCHAIN_ITEMS if keychain.exists(s)]
    if not items:
        return
    names = ", ".join(items)
    drop = yes or (not dry_run and ask(t("Slack 키체인 항목({items})도 지울까?", items=names)))
    if drop and not dry_run:
        for s in items:
            keychain.delete(s)
        conn = store.connect()
        with conn:
            conn.executemany("DELETE FROM setting WHERE key = ?", [(k,) for k in SETTINGS])
        conn.close()
    print(t("Slack 키체인 삭제: {items}" if drop else "Slack 키체인 남김: {items}", items=names))
