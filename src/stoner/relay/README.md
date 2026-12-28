# stoner Slack relay

Slack 중계 서버 모드용 서버. 공유 Slack 앱 하나를 이 서버가 붙잡고, 각자의 PC 에서 `stoner listen --channel slack` 이 자기 대기열만 롱폴링함.
HTTP 규격: [docs/spec/relay-v1.md](../../../docs/spec/relay-v1.md). 표준 라이브러리만 씀 (http.server + SQLite, 단일 프로세스). 배포용으로 MySQL 저장소 선택 가능 (아래 "MySQL 저장소").

## 로컬 실행

1. Slack 앱 만들기: https://api.slack.com/apps → Create New App → From a manifest → [slack/manifest.json](../channels/slack/manifest.json)
   - Basic Information → App-Level Tokens → `connections:write` 로 앱 토큰(xapp-) 만들기 (Socket Mode 용)
   - Install App → 봇 토큰(xoxb-) 복사
   - 이미 만든 앱이면 manifest 의 `/stoner-link`(slash command)·`commands` 스코프를 App Manifest 에 반영하고 Reinstall to Workspace (안 하면 DM `link` 만 됨)
   - 사람 간 메시지 정책에 이메일 규칙을 쓰면 `users:read.email` 스코프도 반영하고 Reinstall (봇 토큰이 바뀌면 `STONER_RELAY_BOT_TOKEN` 도 교체)
2. 서버 띄우기 (비밀값은 환경변수로만. 명령 인자는 `ps` 에 보임):

   ```bash
   cd ~/stoner
   read -rs STONER_RELAY_BOT_TOKEN && export STONER_RELAY_BOT_TOKEN   # xoxb-… (화면에 안 보임)
   read -rs STONER_RELAY_APP_TOKEN && export STONER_RELAY_APP_TOKEN   # xapp-…
   uv run python -m stoner.relay serve --bind 127.0.0.1:8787 --db ~/stoner-relay.sqlite
   ```

3. 각 PC:

   ```bash
   # Slack 에서 /stoner-link  → 나에게만 보이는 답장으로 실행할 명령 (옛 앱 설정이면 봇에게 DM: link)
   stoner channel link slack ABCD-EFGH --server http://127.0.0.1:8787   # 같은 PC. 다른 PC 면 https://<주소>
   # 연결·dispatcher_command·listen 상시 실행(macOS launchd)까지 끝. 끄기: stoner install-listen --uninstall
   ```

4. 확인: `curl -s http://127.0.0.1:8787/healthz` → `{"ok": true}`

## 설정 (환경변수)

| 변수 | 기본 | 뜻 |
|---|---|---|
| `STONER_RELAY_BOT_TOKEN` | (필수) | 봇 토큰 xoxb- |
| `STONER_RELAY_APP_TOKEN` | | 앱 토큰 xapp- (Socket Mode, 기본) |
| `STONER_RELAY_EVENTS` | `socket` | `socket` · `http`(Events API) · `none` |
| `STONER_RELAY_SIGNING_SECRET` | | Events API 서명 비밀값 (`http` 일 때 필수). Slack 앱 Event Subscriptions Request URL = `https://<주소>/slack/events`, Slash Commands `/stoner-link` Request URL = `https://<주소>/slack/commands`, Interactivity Request URL = `https://<주소>/slack/interactive` |
| `STONER_RELAY_PUBLIC_URL` | | stoner 가 붙을 이 서버의 공개 주소 (`--public-url`). 주면 `/stoner-link` 답장 명령에 `--server <주소>` 가 실려 사용자가 주소를 따로 입력하지 않음 |
| `STONER_RELAY_BIND` | `127.0.0.1:8787` | 바인드 주소 |
| `STONER_RELAY_STORE` | `sqlite` | 저장소 `sqlite` · `mysql` (`--store`) |
| `STONER_RELAY_DB` | `relay.sqlite` | SQLite DB 경로 (기기 토큰·코드는 해시만 저장, 새 파일은 0600 으로 만듦) |
| `STONER_RELAY_MYSQL_HOST` · `_PORT` · `_USER` · `_PASSWORD` · `_DATABASE` | · `3306` · · · `stoner_relay` | `mysql` 일 때 접속 정보 (HOST·USER·PASSWORD 필수) |
| `STONER_RELAY_ITEM_TTL` · `STONER_RELAY_CODE_TTL` | 86400 · 600 | 대기열 보관 · link 코드 유효 시간 (초) |
| `STONER_RELAY_PEER_POLICY` | | 사람 간 메시지 서버 정책 `whitelist` · `blacklist`. 있으면 개인 허용 목록 대신 이것만으로 판정 ([relay v1 서버 정책](../../../docs/spec/relay-v1.md#서버-정책)) |
| `STONER_RELAY_PEER_RULES` | | 정책 규칙. 이메일 패턴·Slack ID 를 쉼표로 (예: `*@example.com`) |
| `STONER_RELAY_PEER_BLOCK` | `deleted,guest,external` | 정책과 상관없이 막을 계정 종류 (빈 값이면 안 막음) |
| `STONER_RELAY_AUTH_BLOCK` · `STONER_RELAY_ACCOUNT_TTL` | `deleted` · 3600 | 이 종류 계정(비활성화 등)의 기기 토큰은 인증 때 폐기 · `users.info` 캐시 (초). 이미 만든 앱이면 manifest 의 봇 이벤트 `user_change` 를 반영해야 비활성화가 바로 반영됨 |
| `STONER_RELAY_TRUSTED_PROXIES` | | 앞단 리버스 프록시 주소·CIDR (쉼표로). 프록시 뒤에 둘 때 설정해야 link 실패를 사람(실제 주소)별로 셈 |
| `STONER_RELAY_RATE_SEND` · `_SEND_TO` · `_WRITE` · `_FILE` · `STONER_RELAY_HOLD_MAX` | `5/60,30/3600` · `2/60` · `60/60` · `10/60` · 20 | 사용자별 요청 제한 ([relay v1 요청 제한](../../../docs/spec/relay-v1.md#요청-제한)) |
| `STONER_RELAY_MAX_CONN` · `STONER_RELAY_CONN_TIMEOUT` | 500 · 70 | 동시 연결 상한 · 소켓 읽기 타임아웃 (초) |

## MySQL 저장소

Pod 재시작에도 기기 토큰·대기열이 남아야 하는 배포용. 드라이버는 extra `relay-mysql` 에만 있음 (stoner CLI 는 의존성 0).

- 서버는 표를 만들지 않음. 관리자 계정으로 [mysql_schema.sql](mysql_schema.sql) 을 먼저 실행 (MySQL 8.0+). 표가 없으면 서버가 표 이름을 대며 멈춤
- 서버를 올릴 때도 이 파일을 **먼저** 다시 실행할 것 (없는 표만 더함). 옛 서버는 새 표를 안 쓰므로 순서대로 하면 끊기지 않고, 이전 버전으로 되돌려도 표는 그대로 둬도 됨
- 에이전트 메시지가 있는 버전에서 이전 버전으로 되돌릴 때: `/v1/send` 의 보류와 이미 승인된 대기열은 옛 서버가 그대로 이어 받음. 공유 앱에 올라간 에이전트 메시지 버튼은 눌러도 처리되지 않고, 내 PC 에서 승인할 메시지는 아무 기기에도 안 나감(기기별로 따로 저장). 새 버전으로 다시 올리면 24시간 안의 것은 이어짐
- 앱 계정 권한은 그 DB 의 `SELECT, INSERT, UPDATE, DELETE` 만
- replica 는 1개만. 롱폴링 깨우기(`threading.Condition`)와 Socket Mode 연결이 프로세스 안에 있어서 여러 개면 새 항목을 늦게 받음
- **배포할 때도 두 서버가 겹치지 않게 할 것** — 옛 서버를 완전히 내린 뒤 새 서버를 올림 (Kubernetes 면 `strategy: Recreate`. 기본값 `RollingUpdate` 는 잠깐 둘이 같이 돎). 확인과 저장을 프로세스 안의 잠금으로 묶기 때문. 겹쳐도 메시지 상태는 읽은 때와 같을 때만 바꾸지만, 끊긴 기기 확인·승인 위치·받는 기기까지는 보장하지 못함. 내려간 동안 PC 는 다시 연결을 시도하고 메시지는 DB 에 남음
- 테스트: `STONER_RELAY_TEST_MYSQL=user:password@host:port uv run --extra relay-mysql pytest tests/test_relay.py` — 서버마다 새 DB 를 만들어 같은 블랙박스 테스트를 MySQL 로 돌림

```bash
docker run -d --rm --name relay-mysql -e MYSQL_ROOT_PASSWORD=test -p 13306:3306 mysql:8.0
STONER_RELAY_TEST_MYSQL=root:test@127.0.0.1:13306 uv run --extra relay-mysql pytest tests/test_relay.py
```

## 이미지

[Dockerfile](../../../Dockerfile) — 빌드 컨텍스트는 저장소 루트 (`docker build -t stoner-relay .`).
`--bind 0.0.0.0:8787` 로 뜨고 저장소·토큰은 위 환경변수로.

## 주의

- **relay 는 연결된 PC 와 같은 신뢰 등급**: stoner 는 relay 응답을 서명 없이 믿으므로, relay 를 장악하면 연결된 모든 PC 에 사용자 권한으로 명령을 넣을 수 있음. 접근자를 최소로, 접근·배포 감사 로그를 남기고, 봇 토큰·DB 접속 정보는 비밀값 저장소에만 둘 것. 로컬은 relay 모드에서 원격 권한 승인·입력 대기 답장·직접 연결을 기본으로 끄고(`slack_relay_remote`) relay 로 온 명령을 받은 세션을 제한함(`slack_relay_guard`) — [relay v1 기본 제한](../../../docs/spec/relay-v1.md#relay-모드-기본-제한)
- 서버는 평문 HTTP. 다른 PC 에서 붙게 하려면 TLS 를 앞단(리버스 프록시)에 두고 `https://` 주소로 연결할 것 (기기 토큰이 헤더로 오감). stoner 는 `127.0.0.1`·`localhost`·`::1` 이 아닌 `http://` 주소를 거부하고 리다이렉트를 따라가지 않음
- 기기 폐기: 지금은 DB 에서 직접 지움 — `sqlite3 relay.sqlite "DELETE FROM device WHERE user_id = 'U…'"` (MySQL 도 같은 SQL)
