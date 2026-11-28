"""Slack 채널. 규격은 docs/spec/ingress-v1.md 의 Slack 절. 모드(설정 slack_mode)는 relay 면 stoner channel link, app 이면 stoner channel setup slack --mode app 이 정함.

- app.py: Web API·서식 변환·이벤트 해석·Socket Mode, 개인 앱 모드 어댑터 (relay 서버도 같이 씀)
- relay.py: 중계 서버 모드 어댑터 (relay 서버 롱폴링)
- cli.py: channel setup·link·allow, doctor 줄, uninstall 정리
- manifest.json: Slack 앱 manifest (두 모드 공용)"""


def from_settings(conn):
    from stoner import store
    if store.get_setting(conn, "slack_mode", "") == "relay":
        from stoner.channels.slack import relay
        return relay.from_settings(conn)
    from stoner.channels.slack import app
    return app.from_settings(conn)
