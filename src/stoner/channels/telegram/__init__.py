"""Telegram 채널. 규격은 docs/spec/ingress-v1.md 의 Telegram 절.

- bot.py: Bot API(getUpdates 롱폴링·sendMessage·반응·파일·인라인 버튼), 서식 변환, 토큰(환경변수 > 키체인)"""


def from_settings(conn):
    from stoner.channels.telegram import bot
    return bot.from_settings(conn)
