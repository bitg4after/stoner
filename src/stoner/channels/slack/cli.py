"""stoner channel setup·link·allow slack, doctor 상태 줄, uninstall 정리. 비밀값은 화면·로그에 출력하지 않음."""
import getpass
import socket
import sys
import time

from stoner import i18n, store
from stoner.channels import ChannelError, keychain
from stoner.channels.slack import app as slack, relay as slack_relay

NAME = "slack"
MODES = ("app", "relay")
SETTINGS = ("slack_mode", "slack_relay_url", "slack_allowed_users", "slack_chat")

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


def setup(mode: str | None, server: str | None) -> None:
    """기본(relay)은 묻지 않고 안내만: 모드·주소·기기 토큰은 link 가 정함. app 모드(내 Slack 앱·토큰)는 --mode app 고급 옵션."""
    if mode not in (None, *MODES):
        raise SystemExit(f"--mode {'|'.join(MODES)}")
    conn = store.connect()
    if mode == "app":
        print(t("1) https://api.slack.com/apps → Create New App → From a manifest → 아래 파일 내용 붙여넣기"))
        print(f"   {slack.MANIFEST}")
        print(t("2) Basic Information → App-Level Tokens → connections:write 범위로 토큰 만들기 (xapp-…)"))
        print(t("3) Install App → 워크스페이스에 설치 → Bot User OAuth Token 복사 (xoxb-…)"))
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


def link(code: str, server: str | None, yes: bool = False) -> None:
    """이 명령 하나로 연결 끝: relay 모드·주소·기기 토큰·허용 사용자 저장 → dispatcher_command(비었으면 감지값) →
    listen 상시 실행(macOS launchd, 이미 있으면 건너뜀). 주소는 --server(/stoner-link 응답 명령에 실림) > 저장된 값.
    저장 전에 relay 가 알려 준 계정을 보여 주고 확인받음 (yes 면 생략)."""
    conn = store.connect()
    base = (server or store.get_setting(conn, "slack_relay_url", "")).rstrip("/")
    if not base:
        raise SystemExit(t("relay 주소 없음 → Slack /stoner-link 응답의 명령을 --server 까지 그대로 실행 (또는 --server <주소>)"))
    check_base(base)
    if not yes and not _tty():  # 코드는 한 번만 쓰이므로 relay 에 보내기 전에 멈춤
        raise SystemExit(t("터미널이 아니라 연결할 계정을 확인할 수 없음 → 터미널에서 실행하거나 --yes"))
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
    with conn:
        store.set_setting(conn, "slack_mode", "relay")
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


def peers(mode: str | None, allow: list[str], block: list[str], remove: list[str]) -> None:
    """받는 사람 정책 보기·고치기 (relay). 기본 blacklist(비면 전체 허용). remove 는 두 목록에서 모두 뺌."""
    from stoner import peer
    conn = store.connect()
    if store.get_setting(conn, "slack_mode", "") != "relay":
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
    if store.get_setting(conn, "slack_mode", "") != "relay":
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


KEYCHAIN_ITEMS = (slack.KEYCHAIN_BOT, slack.KEYCHAIN_APP, slack_relay.KEYCHAIN_RELAY)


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
