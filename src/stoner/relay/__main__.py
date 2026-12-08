"""python -m stoner.relay serve — 설정은 환경변수 (README.md 참고). 비밀값은 인자로 받지 않음 (ps 에 보임)."""
import argparse
import os
import signal
import sys
import threading

from stoner.channels.slack import app as slack_mod
from stoner.relay import db, server


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m stoner.relay")
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("serve", help="relay 서버 실행")
    s.add_argument("--bind", default=os.environ.get("STONER_RELAY_BIND", "127.0.0.1:8787"), help="host:port")
    s.add_argument("--store", choices=["sqlite", "mysql"], default=os.environ.get("STONER_RELAY_STORE", "sqlite"),
                   help="저장소: sqlite(--db 파일) · mysql(STONER_RELAY_MYSQL_* 환경변수)")
    s.add_argument("--db", default=os.environ.get("STONER_RELAY_DB", "relay.sqlite"), help="SQLite 파일 경로")
    s.add_argument("--events", choices=["socket", "http", "none"], default=os.environ.get("STONER_RELAY_EVENTS", "socket"),
                   help="Slack 이벤트 받기: socket(Socket Mode, 기본) · http(Events API, 서명 검증) · none")
    s.add_argument("--public-url", default=os.environ.get("STONER_RELAY_PUBLIC_URL", ""),
                   help="stoner 가 붙을 이 서버의 공개 주소. 주면 /stoner-link 응답 명령에 --server 로 실음")
    args = p.parse_args(argv)
    env = os.environ
    try:
        peer_policy = server.PeerPolicy.parse(env.get("STONER_RELAY_PEER_POLICY", ""), env.get("STONER_RELAY_PEER_RULES", ""),
                                              env.get("STONER_RELAY_PEER_BLOCK"))
        auth_block = server.parse_blocks(env.get("STONER_RELAY_AUTH_BLOCK"), server.AUTH_BLOCK_DEFAULT,
                                         "STONER_RELAY_AUTH_BLOCK")
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    try:
        limits = _limits(env)
    except ValueError as e:
        print(f"요청 제한 설정 오류: {e}", file=sys.stderr)
        return 2
    host, _, port = args.bind.rpartition(":")
    bot = os.environ.get("STONER_RELAY_BOT_TOKEN")
    web = slack_mod.SlackWeb(bot, pattern=slack_mod.BOT_RE, label="bot")
    if args.store == "mysql":
        missing = [k for k in ("HOST", "USER", "PASSWORD") if not env.get(f"STONER_RELAY_MYSQL_{k}")]
        if missing:
            print(f"--store mysql: STONER_RELAY_MYSQL_{'·'.join(missing)} 필요", file=sys.stderr)
            return 2
        database = env.get("STONER_RELAY_MYSQL_DATABASE", "stoner_relay")
        store = db.MySQLDatabase(env["STONER_RELAY_MYSQL_HOST"], int(env.get("STONER_RELAY_MYSQL_PORT", "3306")),
                                 env["STONER_RELAY_MYSQL_USER"], env["STONER_RELAY_MYSQL_PASSWORD"], database)
        where = f"mysql {env['STONER_RELAY_MYSQL_HOST']}/{database}"
    else:
        store, where = db.SQLiteDatabase(args.db), args.db
    relay = server.Relay(store, web, item_ttl=float(os.environ.get("STONER_RELAY_ITEM_TTL", server.ITEM_TTL)),
                         code_ttl=float(os.environ.get("STONER_RELAY_CODE_TTL", server.CODE_TTL)),
                         public_url=args.public_url, peer_policy=peer_policy,
                         device_ttl=float(env.get("STONER_RELAY_DEVICE_IDLE_TTL", server.DEVICE_IDLE_TTL)),
                         rotate_grace=float(env.get("STONER_RELAY_ROTATE_GRACE", server.ROTATE_GRACE)),
                         rates=limits["rates"], hold_max=limits["hold_max"], auth_block=auth_block,
                         account_ttl=float(env.get("STONER_RELAY_ACCOUNT_TTL", server.ACCOUNT_TTL)))
    secret = os.environ.get("STONER_RELAY_SIGNING_SECRET") if args.events == "http" else None
    if args.events == "http" and not secret:
        print("STONER_RELAY_SIGNING_SECRET 필요 (--events http)", file=sys.stderr)
        return 2
    if not bot:
        print("STONER_RELAY_BOT_TOKEN 없음 → Slack 호출이 모두 실패함", file=sys.stderr)
    httpd = server.make_server(relay, (host or "127.0.0.1", int(port)), secret, limits["proxies"], limits["max_conn"],
                               limits["conn_timeout"])
    stop = threading.Event()
    if args.events == "socket":
        app = slack_mod.SlackWeb(os.environ.get("STONER_RELAY_APP_TOKEN"), pattern=slack_mod.APP_RE, label="app")
        threading.Thread(target=server.socket_mode_loop, args=(relay, app, stop), daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=httpd.shutdown, daemon=True).start())
    server.log(f"stoner relay: http://{host or '127.0.0.1'}:{httpd.server_port} (events: {args.events}, db: {where})")
    if (host or "127.0.0.1") not in ("127.0.0.1", "localhost", "::1"):
        server.log("주의: 평문 HTTP — 외부에서 붙으려면 앞단 TLS(https) 필수 (기기 토큰이 헤더로 오감)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        httpd.server_close()
    return 0


def _limits(env) -> dict:
    """요청 제한·연결 설정 환경변수. 잘못된 값은 ValueError (변수 이름을 담아)."""
    def get(name, parse, default):
        try:
            value = parse(env[name]) if name in env else default
        except ValueError:
            raise ValueError(f"{name}={env[name]!r}") from None
        if isinstance(value, (int, float)) and value <= 0:
            raise ValueError(f"{name}={env[name]!r} (0 보다 커야 함)")
        return value
    return {"rates": {kind: get(f"STONER_RELAY_RATE_{kind.upper()}", server.parse_rate, server.parse_rate(default))
                      for kind, default in server.RATE_DEFAULTS.items()},
            "hold_max": get("STONER_RELAY_HOLD_MAX", int, server.HOLD_MAX),
            "proxies": get("STONER_RELAY_TRUSTED_PROXIES", server.parse_proxies, ()),
            "max_conn": get("STONER_RELAY_MAX_CONN", int, server.MAX_CONN),
            "conn_timeout": get("STONER_RELAY_CONN_TIMEOUT", float, float(server.CONN_TIMEOUT))}


if __name__ == "__main__":
    raise SystemExit(main())
