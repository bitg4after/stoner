"""stoner channel setup slack · doctor 줄 · uninstall 정리. 키체인은 메모리 dict 로 바꿔 끼움."""
import json
import sys

import pytest

from stoner import channels, setup, store
from stoner.channels import keychain
from stoner.channels.slack import app as slack, cli as slack_cli, relay as slack_relay
from tests.slack_fake import APP, BOT


@pytest.fixture
def vault(monkeypatch):
    v = {}
    monkeypatch.setattr(keychain, "put", lambda s, a, val: v.__setitem__(s, val) or True)
    monkeypatch.setattr(keychain, "get", lambda s: v.get(s))
    monkeypatch.setattr(keychain, "exists", lambda s: s in v)
    monkeypatch.setattr(keychain, "delete", lambda s: v.pop(s, None) is not None)
    return v


def tty(monkeypatch, on: bool):
    monkeypatch.setattr(slack_cli, "_tty", lambda: on)


def test_manifest_has_socket_mode_scopes_and_events():
    m = json.loads(slack.MANIFEST.read_text())
    assert m["settings"]["socket_mode_enabled"] is True
    assert set(m["settings"]["event_subscriptions"]["bot_events"]) == {"message.im", "app_mention", "user_change"}
    assert {"chat:write", "reactions:write", "files:write", "im:history", "app_mentions:read", "users:read",
            "im:write"} <= set(m["oauth_config"]["scopes"]["bot"])


def test_setup_app_stores_tokens_without_printing_them(monkeypatch, vault, capsys):
    tty(monkeypatch, True)
    answers = iter([BOT, APP])
    monkeypatch.setattr(slack_cli.getpass, "getpass", lambda prompt: next(answers))
    slack_cli.setup("app", None)
    out = capsys.readouterr().out
    assert vault == {slack.KEYCHAIN_BOT: BOT, slack.KEYCHAIN_APP: APP}
    assert BOT not in out and APP not in out and str(slack.MANIFEST) in out
    conn = store.connect()
    assert store.get_setting(conn, "slack_mode", "") == "app"
    assert isinstance(channels.get("slack", conn), slack.SlackApp)
    assert slack_cli.status(conn) == (True, "app 모드", "")


def test_setup_app_rejects_wrong_token_shape_without_echo(monkeypatch, vault):
    tty(monkeypatch, True)
    monkeypatch.setattr(slack_cli.getpass, "getpass", lambda prompt: "xapp-wrong-kind-of-token-123456789")
    with pytest.raises(SystemExit) as e:
        slack_cli.setup("app", None)
    assert "xoxb-" in str(e.value) and "wrong-kind" not in str(e.value)
    assert vault == {}


def test_setup_without_terminal_does_not_ask_tokens(monkeypatch, vault, capsys):
    tty(monkeypatch, False)
    slack_cli.setup("app", None)
    assert "security add-generic-password -U -s stoner.slack.bot" in capsys.readouterr().out
    assert vault == {}
    ok, _detail, missing = slack_cli.status(store.connect())
    assert not ok and "bot" in missing and "app" in missing


def test_setup_default_asks_nothing_and_points_to_stoner_link(monkeypatch, vault, capsys):
    tty(monkeypatch, True)
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("물으면 안 됨"))
    monkeypatch.setattr(slack_cli.getpass, "getpass", lambda *a: pytest.fail("물으면 안 됨"))
    slack_cli.setup(None, None)
    assert "/stoner-link" in capsys.readouterr().out
    conn = store.connect()
    assert store.get_setting(conn, "slack_mode", "") == "" and vault == {}


def test_setup_relay_with_server_saves_url_and_reports_missing_link(monkeypatch, vault, capsys):
    tty(monkeypatch, True)
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("물으면 안 됨"))
    with pytest.raises(SystemExit):
        slack_cli.setup("relay", "relay.example.com")
    slack_cli.setup("relay", "https://relay.example.com/")
    assert "stoner channel link slack" in capsys.readouterr().out
    conn = store.connect()
    assert store.get_setting(conn, "slack_relay_url", "") == "https://relay.example.com"
    assert isinstance(channels.get("slack", conn), slack_relay.SlackRelay)
    ok, detail, _ = slack_cli.status(conn)
    assert not ok and "relay.example.com" in detail
    vault[slack_relay.KEYCHAIN_RELAY] = "srt_" + "a" * 43
    assert slack_cli.status(conn)[0]


def test_doctor_lists_slack_without_touching_keychain_when_unset(monkeypatch):
    def boom(service):
        raise AssertionError("keychain read")
    monkeypatch.setattr(keychain, "get", boom)
    row = next(c for c in setup.checks() if "Slack 채널" in c.name)
    assert not row.ok and not row.required and "/stoner-link" in row.missing_effect


def test_uninstall_deletes_keychain_and_settings_after_confirmation(vault, capsys):
    vault.update({slack.KEYCHAIN_BOT: BOT, slack.KEYCHAIN_APP: APP})
    conn = store.connect()
    with conn:
        store.set_setting(conn, "slack_mode", "app")
        store.set_setting(conn, "slack_allowed_users", "U1")
    slack_cli.uninstall(yes=False, dry_run=False, ask=lambda q: False)
    assert set(vault) == {slack.KEYCHAIN_BOT, slack.KEYCHAIN_APP} and "남김" in capsys.readouterr().out
    slack_cli.uninstall(yes=False, dry_run=True, ask=lambda q: True)
    assert len(vault) == 2  # dry-run 은 지우지 않음
    slack_cli.uninstall(yes=False, dry_run=False, ask=lambda q: True)
    assert vault == {}
    assert store.get_setting(conn, "slack_mode", "") == "" and store.get_setting(conn, "slack_allowed_users", "") == ""


def test_cli_parses_channel_commands(monkeypatch):
    from stoner import cli
    seen = {}
    monkeypatch.setattr(slack_cli, "setup", lambda mode, server: seen.update(setup=(mode, server)))
    monkeypatch.setattr(slack_cli, "link", lambda code, server, yes: seen.update(link=(code, server, yes)))
    monkeypatch.setattr(slack_cli, "peers", lambda *a: seen.update(peers=a))
    for argv in (["channel", "setup", "slack", "--mode", "relay", "--server", "http://r"],
                 ["channel", "link", "slack", "ABCD-EFGH"],
                 ["channel", "peers", "slack", "--mode", "whitelist", "--allow", "bob", "U1", "--block", "eve",
                  "--remove", "carol"]):
        monkeypatch.setattr(sys, "argv", ["stoner", *argv])
        cli.main()
    assert seen == {"setup": ("relay", "http://r"), "link": ("ABCD-EFGH", None, False),
                    "peers": ("whitelist", ["bob", "U1"], ["eve"], ["carol"])}


def test_send_accepts_user_address():
    from stoner import mailbox
    conn = store.connect()
    with conn:
        mid = mailbox.send(conn, kind="event", sender="s1", to_type="user", to_value="bob", body="x", now=1.0)
    assert conn.execute("SELECT to_type, to_value FROM message WHERE id = ?", (mid,)).fetchone() == ("user", "bob")


def test_check_base_allows_https_and_loopback_http_only():
    for ok in ("https://relay.example.com", "http://127.0.0.1:8787", "http://localhost:8787", "http://[::1]:8787"):
        assert slack_relay.check_base(ok) == ok
    for bad in ("http://relay.example.com", "http://10.0.0.5:8787", "http://127.0.0.1.example.com", "ftp://x", "relay.example.com"):
        with pytest.raises(channels.ChannelError):
            slack_relay.check_base(bad)


def test_setup_rejects_plain_http_to_remote_host(vault):
    with pytest.raises(SystemExit) as e:
        slack_cli.setup("relay", "http://relay.example.com")
    assert "https://" in str(e.value)
    assert store.get_setting(store.connect(), "slack_relay_url", "") == ""


def test_link_rejects_plain_http_to_remote_host_without_storing(monkeypatch, vault):
    monkeypatch.setattr(slack_relay, "link", lambda *a: pytest.fail("http 외부 주소로 요청하면 안 됨"))
    with pytest.raises(SystemExit) as e:
        slack_cli.link("ABCD-EFGH", "http://relay.example.com", yes=True)
    assert "https://" in str(e.value)
    conn = store.connect()
    assert vault == {} and conn.execute("SELECT count(*) FROM setting WHERE key LIKE 'slack_%'").fetchone() == (0,)


def test_stored_plain_http_url_blocks_requests(monkeypatch, vault):
    vault[slack_relay.KEYCHAIN_RELAY] = "srt_" + "a" * 43
    monkeypatch.setattr(slack_relay, "request", lambda *a, **k: pytest.fail("요청을 보내면 안 됨"))
    conn = store.connect()
    with conn:
        store.set_setting(conn, "slack_mode", "relay")
        store.set_setting(conn, "slack_relay_url", "http://relay.example.com")
    with pytest.raises(channels.ChannelError):
        slack_relay.from_settings(conn).receive(None, 0)


def test_request_does_not_follow_redirects_with_token():
    import http.server
    import threading
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            if self.path.startswith("/v1/"):
                self.send_response(302)
                self.send_header("Location", "/stolen")
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

        def log_message(self, *a):
            pass

    httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        with pytest.raises(slack_relay.RelayError) as e:
            slack_relay.request(f"http://127.0.0.1:{httpd.server_port}", "GET", "/v1/me", token="srt_" + "a" * 43)
        assert e.value.status == 302
        assert [p for p, _ in seen] == ["/v1/me"]
    finally:
        httpd.shutdown()
        httpd.server_close()


def _fake_link(monkeypatch):
    monkeypatch.setattr(slack_relay, "link", lambda base, code, dev: {"token": "srt_" + "b" * 43, "user_id": "UEVE",
                                                                      "user_name": "eve"})
    monkeypatch.setattr(slack_cli, "_ensure_dispatcher", lambda conn: None)
    monkeypatch.setattr(slack_cli, "_ensure_listen", lambda: None)


def test_link_declined_saves_nothing(monkeypatch, vault, capsys):
    _fake_link(monkeypatch)
    tty(monkeypatch, True)
    conn = store.connect()
    with conn:
        store.set_setting(conn, "slack_allowed_users", "UME")
    monkeypatch.setattr("builtins.input", lambda *a: "n")
    with pytest.raises(SystemExit):
        slack_cli.link("ABCD-EFGH", "https://relay.example.com")
    assert "eve (UEVE)" in capsys.readouterr().out
    assert vault == {} and store.get_setting(conn, "slack_allowed_users", "") == "UME"
    assert store.get_setting(conn, "slack_relay_url", "") == ""


def test_link_confirmed_saves(monkeypatch, vault):
    _fake_link(monkeypatch)
    tty(monkeypatch, True)
    monkeypatch.setattr("builtins.input", lambda *a: "y")
    slack_cli.link("ABCD-EFGH", "https://relay.example.com")
    assert vault[slack_relay.KEYCHAIN_RELAY] == "srt_" + "b" * 43
    assert store.get_setting(store.connect(), "slack_allowed_users", "") == "UEVE"


def test_link_without_terminal_needs_yes_before_using_code(monkeypatch, vault):
    monkeypatch.setattr(slack_relay, "link", lambda *a: pytest.fail("코드를 쓰기 전에 멈춰야 함"))
    tty(monkeypatch, False)
    with pytest.raises(SystemExit) as e:
        slack_cli.link("ABCD-EFGH", "https://relay.example.com")
    assert "--yes" in str(e.value) and vault == {}
