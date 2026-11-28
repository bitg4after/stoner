# stoner Slack relay 서버 이미지 (--store mysql 용 pymysql 포함). 빌드 컨텍스트: 레포 루트
# docker build -t stoner-relay .
FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.11.9 /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_PROJECT_ENVIRONMENT=/opt/venv

# 의존성 레이어를 소스와 나눠 캐시. relay 이미지에만 relay-mysql extra 설치
COPY pyproject.toml uv.lock LICENSE ./
RUN uv sync --frozen --no-dev --extra relay-mysql --no-install-project
COPY src/ ./src/
RUN uv sync --frozen --no-dev --extra relay-mysql --no-editable

FROM python:3.12-slim

COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" PYTHONUNBUFFERED=1

# SQLite DB 파일 자리 — 배포 시 여기에 영구 볼륨을 붙임
RUN mkdir /data && chown 65534 /data
WORKDIR /data
USER 65534
EXPOSE 8787
# 저장소·Slack 토큰 등 설정은 환경변수 (src/stoner/relay/README.md)
CMD ["python", "-m", "stoner.relay", "serve", "--bind", "0.0.0.0:8787"]
