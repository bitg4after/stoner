# stoner relay v1

Slack 중계 서버 모드의 HTTP 규격. 공유 Slack 앱 하나를 relay 서버가 붙잡고, 사람마다 자기 PC 의 `stoner listen` 이 relay 를 롱폴링함.
채널 쪽 동작(받은 말 → 우편함, 회신·반응·파일)은 [ingress v1](ingress-v1.md) 의 Slack 절을 따르고, 이 문서는 relay 와 로컬 stoner 사이만 정함.

현재 구현은 Python 표준 라이브러리(`python -m stoner.relay serve`, [src/stoner/relay](../../src/stoner/relay)). 다른 언어로 옮길 때는 이 규격과
블랙박스 테스트([tests/test_relay.py](../../tests/test_relay.py), `STONER_RELAY_CMD` 로 서버 명령을 바꿔 끼움)를 기준으로 함.

## 원칙

- 기기 토큰 하나 = Slack 사용자 한 명. 그 사람의 대기열만 읽고, 그 사람이 대화한 곳에만 보냄
- 서버에는 비밀값의 해시만 저장 (기기 토큰·link 코드). 오류 응답·로그에 토큰을 넣지 않음
- 받은 말은 서버 대기열에 TTL(기본 24시간) 동안 보관. 로컬은 커서로 읽고 서버는 읽었다고 지우지 않음 (몇 번을 다시 읽어도 같은 결과, 중복은 로컬 `inbound` 키가 거름)
- 사람 간 메시지는 받는 사람 정책(기본 전체 허용, blacklist·whitelist 선택)과 서버 정책(`STONER_RELAY_PEER_*`, 있으면)을 둘 다 통과해야 함
- Slack 호출은 서버가 공유 앱의 봇 토큰으로 대신 함. 로컬에는 Slack 토큰이 없음
- **신뢰 가정** ([서명과 키 확인](#서명과-키-확인)·승인 위치 `local` 을 쓰지 않을 때): 로컬은 relay 응답(대기열 항목의 작성자·`private`·`peer`·`approved`·버튼 값)을 서명 없이 믿음. relay 를 장악하면(서버·TLS 종료 프록시·평문 구간)
  연결된 모든 PC 에 사용자 권한으로 명령을 넣고, 나가는 답장·첨부를 모두 볼 수 있음. 그래서 relay 는 연결된 PC 와 같은 신뢰 등급으로 운영함 —
  접근자 최소화, 접근·배포 감사 로그, 봇 토큰·DB 접속 정보는 비밀값 저장소에만. 로컬은 [relay 모드 기본 제한](#relay-모드-기본-제한)으로 피해 범위를 줄임.
  운영 키 등 고권한 비밀값이 있는 PC 는 relay 대신 app 모드(개인 Slack 앱)나 Telegram 을 쓸 것

## 연결 (link)

```
Slack: /stoner-link (slash command, 아무 대화에서나)
  → relay: 일회용 코드 8자 (헷갈리는 0·O·1·I 뺌, XXXX-XXXX 로 보여 줌), 10분 유효, 한 번만. 새 코드를 받으면 쓰지 않은 옛 코드는 무효
  → 친 사람에게만 보이는 답장(ephemeral)으로 실행할 명령을 코드 블록에: stoner channel link slack <코드> [--server <공개 주소>]
     (--server 는 서버에 STONER_RELAY_PUBLIC_URL 이 있을 때만). Socket Mode 는 envelope ack 의 payload, Events API 는 응답 본문 {"text"}
로컬: stoner channel link slack <코드> [--server URL]   (주소: --server > 저장된 slack_relay_url)
  → POST /v1/link → 기기 토큰 발급 (서버에는 sha256 만)
  → 받은 계정 `<이름> (<user_id>)` 을 보여 주고 `이 계정으로 연결? [y/N]` — 거절하면 아무것도 저장 안 함
     (터미널이 아니면 --yes 필요, 없으면 코드를 쓰기 전에 멈춤)
  → 로컬은 macOS 키체인 stoner.slack.relay 에 저장, slack_mode=relay·slack_relay_url 저장, slack_allowed_users 를 본인 ID 로
  → dispatcher_command 가 비었으면 감지값 저장, macOS 면 listen 상시 실행(launchd) 등록 (이미 있으면 건너뜀)
```

- 봇에게 DM 으로 정확히 `link` 를 보내도 같은 코드를 DM 으로 답장 (slash command 를 추가하지 않은 옛 앱 설정용)
- 연결 안 된 사용자가 DM·멘션하면 대기열에 넣지 않고 "`/stoner-link` 로 연결" 안내를 10분에 한 번 답장
- link 실패(없음·사용함·만료)가 주소(IP)당 10분에 10번을 넘으면 429. 주소는 접속 주소이고, 그 주소가 `STONER_RELAY_TRUSTED_PROXIES` 에 들 때만
  `X-Forwarded-For` 를 오른쪽부터 보고 첫 비신뢰 주소를 씀 (리버스 프록시 뒤에서 한 사람의 실패로 전원이 막히지 않게. 설정이 없으면 헤더 무시)
- relay 주소는 `https://` 만. `http://` 는 이 PC 안(`127.0.0.1`·`localhost`·`::1`)만 허용 — link·setup 이 거부하고, 저장된 옛 `http://` 외부 주소도 요청 전에 막음
- 로컬은 3xx 리다이렉트를 따라가지 않음 (오류로 처리. 기기 토큰이 다른 주소로 다시 실리지 않게)
- link 성공 때마다 그 사람 DM 에 "🔌 새 기기 연결: <기기 이름> · <시각>" + [🔌 이 기기 끊기] (버튼 값 `dv:<기기 id>`). 누른 사람이 그 기기 주인일 때만 relay 가 바로 폐기, 다른 사람이 누르면 무시

## 기기 토큰 관리

- 기기마다 토큰과 별개인 `id`(무작위 16 hex)를 둠. 목록·폐기는 이 id 로 하고 본인 기기만 보임
- **폐기**: `POST /v1/devices/revoke` `{"id"}` 또는 `{"all_others": true}` (지금 쓰는 기기만 남김). 남의 기기 id 는 없는 것과 같게 404 `device_unknown`.
  로컬: `stoner channel devices slack [--revoke <id> | --revoke-others]`
- **만료**: 마지막 사용(`last_seen`, 없으면 연결 시각)이 `STONER_RELAY_DEVICE_IDLE_TTL`(기본 30일)보다 오래면 지우고 401. 로컬은 401 이면 `/stoner-link` 안내
- **회전**: `POST /v1/rotate` → 새 토큰. 옛 토큰은 `STONER_RELAY_ROTATE_GRACE`(기본 5분) 동안만 더 통함. 로컬 listen 이 7일마다 불러 키체인을 바꿈
  (`slack_relay_rotated_at`. `STONER_SLACK_RELAY_TOKEN` 환경변수 토큰이면 안 함). 받기 쪽은 옛 토큰이 401 이 나면 키체인에서 다시 읽음
- **계정 상태**: 인증 때마다 그 사람의 `users.info`(1시간 캐시, `STONER_RELAY_ACCOUNT_TTL`)를 보고 `STONER_RELAY_AUTH_BLOCK`(기본 `deleted`,
  값은 [서버 정책](#서버-정책)의 `STONER_RELAY_PEER_BLOCK` 과 같은 종류)에 걸리면 401 + 그 사람의 기기 토큰 전부 폐기, 대기열·보류 메시지(받는 쪽·보낸 쪽) 정리, 서버 로그 한 줄.
  Slack `user_change` 이벤트(봇 이벤트 구독)가 오면 캐시를 바로 바꾸고 같은 판정 — 퇴사·비활성화가 1시간 캐시를 기다리지 않음.
  `users.info` 가 실패하면 마지막 값(없으면 막지 않음)을 1분 동안 씀 — Slack 장애로 전원이 끊기지 않게
- **주소 기록**: 요청마다 `last_seen`·`last_ip`(앞단의 마지막 `X-Forwarded-For`, 없으면 접속 주소) 갱신. 주소가 바뀌면 서버 로그에 한 줄. 참고용 (탐지·차단에 쓰지 않음)

## 인증

`/v1/link` 와 `/healthz` 를 뺀 `/v1/*` 는 `Authorization: Bearer <기기 토큰>` 필요. 기기 토큰 모양: `srt_` + URL-safe base64 43자.

## 오류

본문은 항상 JSON `{"error": "<코드>", "message": "<설명>"}`.

| 상태 | `error` | 뜻 |
|---|---|---|
| 400 | `bad_request` | JSON 깨짐·필드 누락·잘못된 값 (자기에게 보내기 포함) |
| 400 | `bad_cursor` | 커서가 정수가 아님 |
| 400 | `email_unsupported` | 이메일로 받는 사람을 찾으려는데 봇 토큰에 `users:read.email` 스코프가 없음 |
| 401 | `unauthorized` | 기기 토큰 없음·틀림·폐기됨·만료됨·계정이 비활성화 등으로 막힘 |
| 401 | `bad_signature` | Events API 서명 틀림·5분 넘음 |
| 403 | `forbidden_thread` | 이 사용자의 대화가 아닌 곳에 보내기·반응·파일 |
| 403 | `not_allowed` | 서버 정책 또는 받는 사람 정책에 막힘 (사람 간 메시지) |
| 404 | `not_found` | 없는 경로 (Events API 를 안 켰을 때 `/slack/events` 포함) |
| 404 | `code_unknown` | 없는 link 코드 |
| 404 | `device_unknown` | 이 사용자의 기기 중에 그 id 없음 |
| 400 | `payload_mismatch` | 서명한 글(`payload`)의 안쪽 값이 요청·토큰과 다름 |
| 403 | `forbidden_agent` · `forbidden_device` | 에이전트 토큰(기기 토큰)으로는 못 쓰는 경로 |
| 409 | `wrong_round` | 다른 기기에 다녀와 다시 배달된 메시지의 상태를 그 전 회차로 알림 |
| 403 | `approval_required` · `wrong_device` · `forbidden_state` | 주인 승인 전인 메시지의 상태를 바꾸려 함 · 이 메시지를 가진 기기가 아님 · 그 쪽이 바꿀 수 없는 상태 |
| 404 | `agent_unknown` · `message_unknown` · `key_unknown` | 없는 에이전트 · 내가 주고받지 않은 메시지 · 공개키가 없거나 볼 수 없는 상대 |
| 409 | `id_conflict` · `final` · `loop_limit` | 같은 `id` 로 다른 내용 · 이미 끝난(또는 지나간, 그사이 바뀐) 상태 · 답장이 8번 넘게 이어짐 |
| 409 | `name_taken` · `name_reserved` · `too_many_agents` | 에이전트 등록 거절 |
| 404 | `user_unknown` | 연결된 사람 중에 그 이름·이메일·ID 로 한 사람이 정해지지 않음. `/v1/resolve` 는 `"candidates"`(맞는 사람 수, 같은 이름이 여럿이면 2 이상)를 더함 |
| 409 | `code_used` | 이미 쓴 link 코드 |
| 410 | `code_expired` | 유효 시간이 지난 link 코드 |
| 411 | `length_required` | `Content-Length` 없음 |
| 413 | `too_large` | JSON 1MB · 파일 50MB 초과 |
| 429 | `rate_limited` | link 실패가 너무 많음 · [요청 제한](#요청-제한) 초과 · 받는 사람의 승인 대기가 가득 참. `Retry-After` 헤더(초) |
| 500 | `internal` | 서버 내부 오류 (내부 문구는 응답에 안 넣음) |
| 502 | `slack_error` | Slack 호출 실패 (`message` 에 Slack 오류 코드) |
| 503 | `busy` | 동시 연결 상한(`STONER_RELAY_MAX_CONN`) 초과. 바로 닫음 |
| 503 | `try_again` | 같은 `id` 의 앞 요청이 아직 처리되는 중 (`/v1/messages`). 잠시 뒤 같은 요청을 다시 보낼 것 |

### 요청 제한

사용자(Slack ID)별 메모리 슬라이딩 창. 프로세스 하나 기준이라 서버를 여럿 띄우면 서버마다 따로 셈.

| 경로 | 기본 | 환경변수 |
|---|---|---|
| `POST /v1/send` | 분당 5 · 시간당 30 | `STONER_RELAY_RATE_SEND` |
| `POST /v1/send` 같은 받는 사람 | 분당 2 | `STONER_RELAY_RATE_SEND_TO` |
| `POST /v1/reply`·`/v1/buttons`·`/v1/edit`·`/v1/react`·`/v1/ephemeral` | 분당 60 (합쳐서) | `STONER_RELAY_RATE_WRITE` |
| `POST /v1/file` | 분당 10 | `STONER_RELAY_RATE_FILE` |

- 값 형식 `횟수/초` 를 쉼표로 여럿 (예: `5/60,30/3600`). 빈 값이면 제한 없음. 잘못된 값이면 서버가 시작하지 않고 종료 코드 2
- 받는 사람 한 명의 승인 대기(hold)가 `STONER_RELAY_HOLD_MAX`(기본 20)건이면 그 사람에게 새 `/v1/send` 는 429
- `/v1/messages` 도 `/v1/send` 와 같은 횟수·승인 대기 수에 합쳐 셈. 에이전트를 여럿 만들어도 주인 한 사람 몫
- `/v1/send` 의 `text` 는 4,000자까지 (로컬 우편함 본문 상한과 같음). 넘으면 400
- 로컬은 429 를 다시 해볼 수 있는 실패로 둠 (`outbound.status = failed`, 다음 회차에 다시. 5번까지)
- 소켓 읽기 타임아웃 `STONER_RELAY_CONN_TIMEOUT`(기본 70초, 롱폴링 50초보다 길게): 헤더·본문을 보내다 멈춘 연결을 닫음
- 기기 토큰 하나의 동시 `/v1/inbox` 는 2개. 3번째가 오면 가장 오래 기다린 것을 빈 응답(`items: []`, 커서 그대로)으로 끝냄

## 경로

| 메서드 · 경로 | 요청 | 응답 (200) |
|---|---|---|
| `GET /healthz` | | `{"ok": true}` |
| `POST /v1/link` | `{"code": "ABCD-EFGH", "device": "<기기 이름>"}` (대소문자·`-` 무시) | `{"token", "user_id", "user_name"}` |
| `GET /v1/me` | | `{"user_id", "user_name", "devices": <연결된 기기 수>}` |
| `GET /v1/devices` | | `{"devices": [{"id", "name", "created_at", "last_seen", "last_ip", "current": bool}…]}` (본인 것만) |
| `POST /v1/devices/revoke` | `{"id"}` 또는 `{"all_others": true}` | `{"revoked": <지운 수>}` |
| `POST /v1/rotate` | | `{"token"}` (옛 토큰은 유예 뒤 무효) |
| `GET /v1/inbox?cursor=<정수>&timeout=<초>` | `timeout` 0~50 (넘으면 50) | `{"items": [항목…], "cursor": "<마지막 seq>"}` |
| `POST /v1/reply` | `{"thread_ref", "text", "reply_to_ext"?, "footer"?}` | `{"external_id"}` |
| `POST /v1/react` | `{"external_id", "emoji"}` (`👀`·`✍`·`👍`·`👎` 또는 Slack 이모지 이름) | `{}` |
| `POST /v1/file?thread_ref=&filename=&reply_to_ext=` | 본문 = 파일 바이트 | `{"file_id"}` |
| `POST /v1/buttons` | `{"thread_ref", "text", "buttons": [[[글, 값]…]…]}` (원격 답변 버튼, 새 글) | `{"external_id"}` |
| `POST /v1/edit` | `{"external_id", "text"}` (본문을 바꾸고 버튼을 내림) | `{}` |
| `POST /v1/ephemeral` | `{"channel", "text"}` (기기 주인에게만 보이는 글) | `{}` |
| `GET /v1/resolve?to=<이름\|이메일\|Slack ID>` | | `{"user_id", "name", "email"?}` (정책 판정 없이 받는 사람만 확정, 이메일은 스코프가 있을 때만) |
| `POST /v1/send` | `{"to": "<이름\|이메일\|Slack ID>", "text", "footer"?}` | `{"external_id", "user_id"}` |
| `GET /v1/peer` | | `{"mode": "blacklist"\|"whitelist", "allow": [{"user_id", "name"}…], "deny": [...]}` (받는 사람 정책) |
| `POST /v1/peer` | `{"mode"?, "allow_add"?, "allow_remove"?, "deny_add"?, "deny_remove"?}` (목록은 이름\|ID) | `GET /v1/peer` 와 같음 (바뀐 뒤) |
| `GET /v1/allow` | | `{"users": [{"user_id", "name"}]}` (whitelist 목록, 옛 클라이언트용) |
| `POST /v1/allow` | `{"add": [이름\|ID…], "remove": [이름\|ID…]}` | `{"users": [...]}` (whitelist 를 고친 뒤 목록, 옛 클라이언트용) |
| `POST /slack/events` | Slack Events API (선택, `--events http`) | `url_verification` 이면 `{"challenge"}`, 그 외 `{}` |
| `POST /slack/interactive` | Slack 버튼 누름 (선택, `--events http`, form `payload=`) | `{}` |

### 대기열 (`/v1/inbox`)

- 커서보다 큰 `seq` 를 오래된 순으로 최대 100개. 없으면 `timeout` 초까지 기다렸다가 새 항목이 오면 바로 돌려줌, 끝까지 없으면 빈 목록과 같은 커서
- 커서가 서버의 마지막 번호보다 크면(서버 DB 를 새로 만듦) 0 으로 보고 처음부터
- 로컬 클라이언트의 HTTP 타임아웃은 `timeout + 10` 초

항목 필드 = ingress `Inbound` 와 같은 이름 (`channel` 은 빼고 `seq` 를 더함):

| 필드 | 값 |
|---|---|
| `seq` | 서버 번호 (커서) |
| `external_id` | `채널ID:ts` |
| `thread_ref` | `채널ID:스레드ts` (스레드가 아니면 그 메시지 ts) |
| `home_ref` | 채널 ID (회신할 곳이 없을 때 새 글을 보낼 대화) |
| `author_id` · `author_name` | 보낸 Slack 사용자 ID · 표시 이름 |
| `text` | 본문 (멘션 `<@봇>` 은 뺌, `&amp;` 등은 풀어 둠) |
| `reply_to_ext` | 스레드 답글이면 스레드 첫 글의 `external_id` |
| `forwarded` | Slack 공유 메시지면 true |
| `private` | 봇에게 직접 건 말(DM·@멘션)이면 true. relay 는 그것만 넣으므로 항상 true |
| `peer` | 다른 사람이 `/v1/send` 로 보낸 메시지면 true |
| `approved` | peer 메시지를 받는 사람이 relay 의 [승인] 을 눌러 넘어온 것이면 true |
| `callback_id` | 버튼 누름이면 `채널:사용자` (이때 `external_id` = `cb:채널:action_ts`, `thread_ref` = 채널 ID, `text` = 버튼 값, `reply_to_ext` = 버튼 글). 아니면 없음 |

### 보내기 대행

- 보내기 범위 (아니면 403 `forbidden_thread`):
  - DM(채널 ID `D…`): 그 사람이 DM 한 대화, 또는 사람 간 메시지 알림을 받은 DM 이면 대화 전체
  - 공유 채널: 그 사람이 봇을 멘션한 **스레드만** (`conversation_thread`). 스레드 없이 채널에 새 글·버튼은 안 됨. `/v1/ephemeral` 은 그 채널에 그런 스레드가 하나라도 있으면 (받는 사람은 늘 기기 주인)
  - `/v1/edit` 는 공유 채널이면 그 사람 기기가 relay 로 올린 글만 (`posted`, 7일 보관). `/v1/react` 는 그 글, 그 사람이 멘션한 스레드 첫 글, 대기열에 있는 그 사람 글
  - 같은 채널에서 다른 사람이 봇을 멘션해도 내 스레드·내 글을 고치거나 버튼을 올릴 수 없음
- 서식·나눠 보내기·`footer`(context 블록)·스레드 규칙은 [ingress v1 Slack 절](ingress-v1.md#slack) 과 같음. 서버가 변환함
- 반응은 처리 상태 반응 하나만 남게 앞 반응을 지우고 새로 담
- 파일: `files.getUploadURLExternal` → 업로드 → `files.completeUploadExternal` (스레드에 공유)

## 사람 간 메시지

```
A 의 stoner: stoner send "리뷰 부탁" --to user:bob     (ingress v1 주소 확장 user:<이름|이메일|Slack ID>)
  → A 의 stoner listen 이 GET /v1/resolve 로 받는 사람을 확정 (outbound.resolved_user = Slack ID)
  → A 의 Slack DM 에 미리보기 "받는 사람: bob (UBOB, bob@…)" + [📤 보내기] [취소]  (outbound.status = confirm)
  → A 가 [보내기] 를 누른 뒤에만 POST /v1/send, to = 확정한 Slack ID  (approved → sent)
     미리보기 글은 그때마다 고침: "📤 보내는 중 → bob (UBOB)" → "📨 bob (UBOB) 에게 보냄 — 받는 사람이 [승인] 을 눌러야 …"
     (마지막 시도까지 실패면 "❌ 못 보냄", [보내기] 없이 메시지가 만료되면 "⌛ … 안 보냄 (만료)", outbound.status = expired)
     outbound.thread_ref·resolved_name 에 미리보기 대화·확정한 이름을 둠. 누른 사람에게만 보이는 같은 글은 따로 안 보냄
  → relay: bob 의 받는 사람 정책 AND 서버 정책 (아니면 403 not_allowed)
  → bob 의 Slack DM 으로 "📨 alice (UALICE, alice@…) 이 stoner 로 보냄 + 본문" 알림 (이메일은 스코프가 있을 때만)
  → relay 가 보류 (hold 표). 알림 스레드에 [✅ 승인] [✖ 거절] [⛔ 차단] (버튼 값 pq:<보류 ID>:a|r|b). 대기열에는 아직 안 넣음
bob 이 relay 버튼을 누름 (relay 가 직접 판정, 누른 사람 = 받는 사람 본인일 때만. 그 외는 무시)
  → [승인]: bob 대기열에 peer 항목 (approved = true, thread_ref = 그 알림 메시지)
     → B 의 stoner listen 이 dispatcher 우편함으로. 본문 앞에
       "[전달된 메시지 — 사용자가 승인함. 원문 작성자는 다른 사람(alice, UALICE), 사용자 본인 아님 …]"
  → [거절]: 버림 / [차단]: 버리고 alice 를 bob 의 blacklist 에 넣고 whitelist 에서 뺌 (어느 모드든 막힘)
  → 답 없이 보관 기간(STONER_RELAY_ITEM_TTL, 기본 24시간)이 지나면 자동 거절
  → [승인] 은 alice DM 에 "📬 bob 이 승인함 → 그 사람 dispatcher 로 전달됨" (#286)
  → 거절·차단·만료는 alice DM 에 "bob 이 자기 dispatcher 로 넘기지 않음 (거절 또는 24시간 안에 승인 없음), 본문은 그 사람
    Slack DM 에 올라가 있었음" 만 알림 (셋을 구분하지 않아 차단 여부를 드러내지 않음. 본문은 보낼 때 이미 bob DM 에 보이므로
    '전달되지 않음' 이라고 하지 않음). 만료 처리는 누구든 /v1/inbox 를 받을 때와
    버튼을 누를 때 돎. 기한이 지난 뒤 누른 [승인] 은 전달하지 않고 만료로 닫음
  /memo 등 명령·권한 버튼·입력 대기 답장으로는 쓰이지 않음
```

- 승인 전 원문은 relay(hold)에만 있고 받는 사람 PC 로 오지 않음. PC 가 꺼져 있어도 휴대폰에서 승인할 수 있고, 기기가 여럿이어도 버튼은 한 번만 뜸
- 보류를 모르는 옛 relay 가 approved 없이 넘긴 peer 항목은 listen 이 PC 에서 보관(inbound.status = held)하고 같은 버튼을 따로 닮

- **승인은 코드로만**: 승인·보내기는 B(A) 본인이 Slack 버튼을 누른 것만 인정함. 받기 승인은 relay 가 누른 Slack 사용자 ID 로,
  보내기 확인은 listen 이 허용 사용자(`slack_allowed_users`)로 판정함. 에이전트(dispatcher 포함)가 "승인됐다" 고 말하거나 보내도 승인이 아님
- 승인 전에는 dispatcher 를 포함한 어느 세션도 원문을 받지 않음 (프롬프트 주입 표면은 사용자가 원문을 읽고 승인한 뒤에만 생김)
- 나가는 `user:` 메시지는 보낸 쪽(사람·에이전트)과 상관없이 확인을 거침. 주입된 지시로 비밀값·코드가 밖으로 나가는 것을 마지막에 막음.
  예외: 승인한 요청을 받은 세션(아래 받은 세션 제한)이 그 요청을 보낸 사람에게 하는 답장은 확인 없이 보냄
- 확인받을 대화(`slack_chat`, 사용자가 봇에게 DM 한 적이 있어야 생김)가 없으면 보내지 않고 포기 (`outbound.status = unconfirmed`)

- 받는 사람 주소는 Slack ID·이메일을 권장. 표시 이름은 본인이 바꿀 수 있어서, 먼저 같은 이름으로 연결한 다른 사람에게 갈 수 있음
  - 이름: relay 가 기록한 이름(연결 때, 그 뒤 `users.info` 를 볼 때마다 갱신)이 맞고, 그 사람의 지금 Slack 이름(표시·실명·사용자명, 1시간 캐시)도 맞는
    연결된 사람이 정확히 한 명일 때만 확정 (대소문자·`@` 무시). 여럿이면 404 — ID·이메일로
  - 이메일: `users.lookupByEmail` (봇 토큰에 `users:read.email` 필요, 없으면 400 `email_unsupported`)
  - 미리보기에 확정한 Slack ID·이메일을 보여 주고, [보내기] 는 그 ID 로 보냄 (확인과 보내기 사이에 이름이 바뀌어도 대상 고정).
    `/v1/resolve` 가 없는 옛 relay 면 예전처럼 이름만 보이고 이름으로 보냄
- 받는 사람 정책 (사람마다 relay 에 저장, 한쪽 방향):
  - `blacklist` (기본): blacklist 목록에 없는 사람은 모두 받음. 목록이 비면 전체 허용
  - `whitelist`: whitelist 목록에 있는 사람만 받음
  - 두 목록은 따로 남아 있어 모드를 바꿔도 지워지지 않음
  - 고치기: `stoner top` 설정 › 사람 간 메시지, 또는 `stoner channel peers slack [--mode blacklist|whitelist] [--allow …] [--block …] [--remove …]`
- **기본 전체 허용 근거**: 받은 말은 승인 전에 어느 세션에도 들어가지 않으므로(보관 → 사용자 버튼), 보낼 수 있는 사람을 미리 좁히지 않아도
  프롬프트 주입 표면이 없음. 게스트·외부 연결(Slack Connect) 계정은 서버 정책(`STONER_RELAY_PEER_BLOCK`)으로 막음
- 알림 본문은 서식 변환 때 `<`·`>`·`&` 를 이스케이프하므로 `<!channel>`·`<@U…>` 같은 멘션·링크 문법은 글자로만 보이고, 링크 미리보기(unfurl)는 끔
### 서버 정책

`STONER_RELAY_PEER_POLICY` 가 있으면 받는 사람 정책(`/v1/peer`)과 **둘 다** 통과해야 보낼 수 있음 (AND). 서버 정책은 회사 밖·게스트 등을 막는 바깥 울타리, 받는 사람 정책은 각자 고르는 것.

| 변수 | 값 |
|---|---|
| `STONER_RELAY_PEER_POLICY` | `whitelist`(규칙에 맞는 사람만) · `blacklist`(규칙에 맞는 사람만 막음). 비우면 정책 없음 |
| `STONER_RELAY_PEER_RULES` | 쉼표로 여럿. Slack 사용자 ID(`U…`·`W…`) 또는 이메일 패턴(`*` 와일드카드, 대소문자 무시). 예: `*@example.com,U0123ABCD` |
| `STONER_RELAY_PEER_BLOCK` | 규칙과 상관없이 막을 계정 종류. `deleted`(비활성화) · `guest`(`is_restricted`·`is_ultra_restricted`) · `external`(`is_stranger`, 또는 봇과 다른 `team_id`). 기본은 셋 다, 빈 값이면 안 막음 |

- 보낸 사람 계정은 보낼 때마다 `users.info` 로 봄 (1시간 캐시). 비활성화 계정은 인증 단계([계정 상태](#기기-토큰-관리))에서 먼저 막힘
- 이메일은 봇 토큰에 `users:read.email` 스코프가 있어야 읽힘. 없으면 이메일 규칙은 아무에게도 안 맞음 (whitelist 는 Slack ID 규칙에 있는 사람만 통과, blacklist 는 이메일로 못 막음)
- 정책 값이 잘못되면(모르는 모드·종류, whitelist·blacklist 인데 규칙 없음) 서버가 시작하지 않고 종료 코드 2
- Enterprise Grid 처럼 한 조직 안에 팀이 여럿이면 `external` 이 다른 팀 사람도 막음. 그럴 땐 `STONER_RELAY_PEER_BLOCK=deleted,guest`

- B 의 dispatcher 가 회신하면 B 자신의 Slack DM 스레드(알림 메시지)로 감. A 에게 답하려면 B 도 `--to user:alice` 로 보냄
- 로컬에서 `user:` 메시지가 거부(400·403·404)되면 다시 시도하지 않음 (`outbound.status = failed`). 429 는 다음 회차에 다시. 취소하면 `canceled`

### 에이전트 메시지

`/v1/send` 에 에이전트 주소·종류·답장·상태를 더한 경로. 받는 사람 정책·서버 정책·승인은 같고, 기존 경로의 요청·응답은 바뀌지 않음.

| 경로 | 토큰 | 하는 일 |
|---|---|---|
| `GET /v1/agents[?user=<ID>]` | 둘 다 | 내 에이전트 전부, 또는 보낼 수 있는 상대의 이름·설명 |
| `POST /v1/agents` `{name, kind, description}` · `POST /v1/agents/revoke` `{name}` | 기기 | 등록 · 폐기. 사람당 10개, 폐기한 이름은 90일 동안 다시 못 씀 |
| `POST /v1/messages` | 둘 다 | 보내기 → `{"id", "state"}` |
| `GET /v1/messages/<id>` · `POST /v1/messages/<id>/state` `{state, round?}` | 둘 다 | 상태 보기 · 바꾸기. 주고받은 당사자가 아니면 404 |
| `GET /v1/agent/inbox?cursor=&timeout=` | 에이전트 | 자기 대기열 롱폴링 (`/v1/inbox` 와 같은 규칙) |
| `POST /v1/keys` `{sign, seal}` · `GET /v1/keys?user=<ID>[&agent=<이름>]` | 둘 다 | 내 공개키 올리기 · 상대 공개키 받기 |
| `POST /v1/approval` `{place}` | 기기 | 승인 위치 `relay`(기본)·`local`. 빈 요청이면 보기만 |

- **주소**: `<Slack ID>/<에이전트 이름>`. 이름은 `[a-z0-9][a-z0-9-]{0,31}`. 로컬에서는 `stoner send --to user:<Slack ID|이메일>/<이름>`
- **종류**: `stoner`(주인 PC 의 dispatcher 가 받고 이름은 분배 힌트) · `direct`(자기 토큰으로 직접 받음. [받은 세션 제한](#받은-세션-제한)이 적용되지 않으므로 승인할 때 내용을 확인할 것)
- **에이전트 토큰**은 위 표의 "둘 다"·"에이전트" 경로와 `/v1/rotate` 만 됨. 나머지는 403 `forbidden_agent`. 계정이 막히면 기기 토큰과 함께 폐기
- **요청**: `id`(보낸 쪽이 만든 소문자 UUID), `to`(Slack ID), `to_agent`, `kind`(`question`·`task`·`reply`), `text`, `context_id`, `reply_to`. 같은 `id`·같은 내용은 처음 결과를 돌려주고 한 번만 보냄. 답을 못 받았거나 5xx 면 같은 `id` 로 다시 보낼 것 — 저장한 뒤 승인 글을 올리기 전에 서버가 멈췄던 메시지는 이때 이어서 올림 (앞 요청이 아직 올리는 중이면 503 `try_again`)
- relay 가 채우는 값: `from`, `from_agent`, `from_trust`(`person` · `agent` 토큰으로 확인 · `claimed` 기기 토큰으로 보내며 이름을 적음), `auto`(사람이 확인하지 않고 나감), `hops`, `created_at`, `expires_at`(3일)
- **상태**: `held` → `accepted` → `working` → `completed`·`failed`. 거절·차단·승인 없이 만료는 모두 `declined`, 보낸 쪽이 거두면 `canceled`. 승인됐는데 24시간 안에 안 가져가면 `failed`. 끝난 상태는 못 바꿈
  - `accepted` 는 수신 승인(본인 에이전트 질문 자동 수신 포함)을 뜻할 뿐, PC 나 에이전트가 글을 받았거나 일을 시작했다는 보장이 아님. 실행 여부는 답장이나 `working`·`completed`·`failed` 로 확인할 것
  - 받는 쪽의 상태 보고는 그 메시지를 가진 기기만 할 수 있음: 승인한 기기, 공유 앱에서 승인했으면 처음 가져간 기기 (다르면 403 `wrong_device`). `direct` 는 그 에이전트 토큰만
- 받는 stoner 에는 `/v1/inbox` 항목의 `relay` 필드로 위 값이 옴. 이 필드를 모르는 옛 클라이언트에는 보통의 사람 간 메시지로 보임
- 감사 기록 `audit`: 시각·누가·무엇을·메시지 `id`·본문 SHA-256. 본문은 남기지 않음. 90일

**승인 위치 `local`**: relay 는 공유 앱에 본문도 버튼도 올리지 않고, 고른 기기의 `/v1/inbox` 로만 `approved: false` 로 넘김. 그 PC 가 개인 앱·Telegram 에 본문과 [승인]·[거절]·[차단]을 올리고 결과를 상태로 알림. `relay_link` 를 쓸 때만 켤 수 있음 (`stoner peer approval local`). 이때 PC 는 `approved: true` 로 온 항목과 relay 로 온 버튼 누름도 승인으로 치지 않음. `direct` 에이전트 앞 메시지는 늘 공유 앱에서 승인함

- 동료가 보낸 질문은 지문을 확인했어도 매번 승인 필요. 본인 계정의 `direct` 에이전트가 소유자 PC로 보낸 `question`만 단일 소유자 ID와 검증된 지문·서명이 일치하면 버튼 없이 수신. 작업 실행이나 답장 발송에 대한 승인으로 사용하지 말 것
- 같은 계정으로 보내는 메시지는 `direct` 에이전트에서 소유자 PC로 보내는 요청과 PC에서 수신한 요청의 원래 에이전트로 보내는 답장만 허용. 공유 앱 승인 모드에서는 본인 질문도 수동 승인
- 메시지마다 승인할 기기가 정해짐. 다른 기기에는 보이지 않고, 그 기기의 연결이 끊기면 아무도 승인하지 못한 채 만료됨
- 다른 PC 에서 `local` 을 고르면 기다리던 메시지를 그 PC 로 다시 배달하고, 앞 PC 의 승인은 403 `wrong_device`. 다시 배달할 때마다 회차(`relay.round`, `external_id` 뒤의 번호)가 커지고, 모든 상태 보고는 받은 회차를 함께 보내야 함 (다르면 409 `wrong_round`) — 처음 PC 로 돌아온 메시지는 새 승인 글로 뜨고, 그 전에 누른 승인은 안 통함. 그 PC 에서 이미 전달했거나 거절이 확정된 메시지는 다시 와도 받지 않음. `relay` 로 바꾸면 이미 온 것은 그 PC 에서만 승인하고 새 메시지부터 공유 앱으로 감
- [승인] 을 누르면 PC 가 먼저 `accepted` 를 보내고, relay 가 받아들인 뒤에만 dispatcher 로 넘김 (거둔 글·만료된 글·다른 PC 로 옮긴 글은 닫힘). relay 의 응답만으로는 승인되지 않음 — 누른 기록, 기한, 키 상태를 PC 가 다시 확인함
- PC 의 대화 창구가 공유 relay 하나뿐이면 (`channel split --undo` 등) `local` 로 받은 메시지는 본문 없이 있다는 것만 알리고 둠. 공유 앱으로 온 버튼 누름도 안 통함. 개인 앱·Telegram 을 연결하면 그쪽에 승인 글이 뜸
- 보내는 사이에 받는 쪽이 승인 위치·기기를 바꾸거나 주소를 폐기하거나 상대를 막으면, 메시지를 저장하는 순간의 설정을 따름
- 공유 앱에 이미 올라간 요청이 있는데 `local` 로 바꾸면, 공유 앱의 [승인] 은 확정하지 않고 그 PC 로 넘기기만 함 (그 PC 에서 다시 승인). [거절]·[차단] 은 그대로 통함
- PC 의 대화 창구를 바꾸면(개인 앱 ↔ Telegram) 기다리는 요청의 승인 글을 새 창구에 다시 올림

#### 지키는 규칙

에이전트 메시지(`/v1/messages`)와 `local` 로 받은 `/v1/send` 가 지키는 것. `tests/test_relay_order.py` 가 기기 2대로 무작위 순서를 돌려 검사함.

1. **확정은 한 곳에서 한 번**: 메시지 하나는 승인 위치 하나, 기기 하나, 회차 하나에서만 확정되고 dispatcher 에는 많아야 한 번 전달됨. 공유 앱에서 승인한 메시지는 처음 가져간 기기의 것이 되고 다른 기기에는 안 감
2. **끊긴 뒤에는 아무것도 안 됨**: 끊은 기기, 폐기한 주소, 교체하고 유예(5분)가 지난 토큰으로는 그 뒤에 메시지를 받거나 무엇을 만들거나 다른 기기를 끊을 수 없음. 인증을 이미 통과한 요청과 열려 있던 조회도 401
3. **옛 회차·다른 기기는 못 바꿈**: 다시 배달되기 전의 카드·승인·거절·작업 보고는 새 회차의 상태에 영향이 없고, 메시지를 가지지 않은 기기의 보고도 안 통함. PC 가 누른 거절도 relay 가 받아들이기 전에는 확정이 아니라서, 새 회차가 오면 다시 물음
4. **조용히 사라지지 않음**: 확정되지 않은 메시지는 승인할 수 있는 버튼이 어딘가에 있거나, 다른 PC 에서 `stoner peer approval local` 로 가져올 수 있음. 기한이 지나면 `declined` 로 닫고 보낸 사람에게 알림. 승인 글을 올리기 전에 서버가 멈췄으면 보낸 쪽이 같은 요청을 다시 보낼 때 이어지고, 다시 안 보내면 24시간 뒤 닫힘

지키는 방법:

- 토큰으로 메시지·에이전트·키·승인 위치·기기·받는 사람 정책을 바꾸는 일은 `Messages.acting` 안에서 함: 잠금 + 트랜잭션 + 처음 인증한 그 토큰이 지금도 통하는지
- 메시지 상태는 `Messages._finish` 만 바꿈 (만료·폐기로 닫는 것 포함): 읽은 때와 상태·승인 위치·회차가 같을 때만. 받는 쪽 보고는 그 전에 `Messages._holder` 가 기기와 회차를 확인
- 상태가 아닌 기록은 따로 저장함: 가져간 기기(`claim`)와 시각은 조회의 연결 확인과 같은 잠금 안에서, 올린 승인 글의 위치·올리지 못한 메시지 지우기·감사 기록은 이미 받아들인 요청의 마무리로
- Slack 에 바로 쓰는 경로(`/v1/reply`·`/v1/edit` 등)는 본문을 읽은 직후에만 토큰을 다시 확인함

한계:

- 전달은 '많아야 한 번' 이라, 확정된 뒤 그 기기가 글을 받기 전에 끊기면 전달되지 않음 (다른 기기로 넘기면 두 번 전달될 수 있음). 보낸 쪽에는 `accepted` 로 남음
- 공유 앱에 본문을 올리는 도중에 `local` 로 바꾸면 이미 올라간 본문은 지우지 않음 (승인만 PC 로 옮김)
- 끊기 전에 이미 저장했거나 Slack 에 올리기 시작한 글은 되돌리지 않음 (끊기 전에 보낸 것으로 봄)
- 서버 프로세스는 한 번에 하나여야 함. 배포할 때도 겹치지 않게 할 것 ([MySQL 저장소](../../src/stoner/relay/README.md#mysql-저장소))

### 서명과 키 확인

받는 PC 가 relay 와 상관없이 보낸 사람과 본문을 확인함. `uv pip install 'stoner[relay-sign]'`(cryptography) 를 설치한 PC 의 `stoner listen` 이 키를 만들어 공개키를 relay 에 올리고, 그 뒤 보내는 글에 서명함. 비밀키는 키체인 `stoner.relay.sign` 에만 있음.

```json
{"id": "<UUID>", "to": "U0123ABCD", "to_agent": "reviewer", "reply_to": null,
 "payload": "<base64url: 메시지 JSON>", "key": "<보낸 사람의 지문>", "sig": "<base64url: 서명>"}
```

- Ed25519. 서명 대상은 `stoner-relay/1 message` + 줄바꿈 + `payload` 를 푼 바이트 그대로 (정렬 규칙 없음)
- 안쪽 JSON: `id`, `from`, `from_agent`, `to`, `to_agent`, `kind`, `text`, `context_id`, `reply_to`, `auto`, `created_at`, `expires_at`. relay 는 바깥 값과 다르면 400, 받는 PC 는 안쪽만 믿음
- **지문**: `stoner-relay/1 fingerprint` + 줄바꿈 + 주소 + 줄바꿈 + 서명 공개키 + 암호화 공개키의 SHA-256 앞 128비트 (base32 소문자 26자). 암호화 키는 아직 쓰지 않음
- 키는 사람마다 하나. 다른 PC 가 먼저 올린 키가 있으면 덮어쓰지 않음 (`stoner peer fingerprint --replace` 로 바꿈)

| 상대 키 | 받기 | 화면 |
|---|---|---|
| 없음 | 사람이 승인 | `⚠ 키 없음` |
| 처음 받아 고정함 | 고정한 키의 서명이 맞아야 하고, 사람이 승인 | `⚠ 키 확인 안 됨` |
| 지문까지 대조함 | 위와 같음 | `키 확인` |
| 바뀜·지문이 다름·폐기 | 받지 않고 알림. 새 지문을 대조하면 풀림 (폐기한 키는 다시 안 받음) | `🚫` |

받는 순서: ① 고정한 키가 있는데 서명이 없거나 다른 키면 거부 ② 서명, 안쪽의 받는 사람·`id`·`reply_to`·에이전트가 배달된 값과 같은지 ③ 만료, 15분 넘게 미래, 이미 받은 `(키, id)` 면 거부 ④ 통과한 글만 보관·승인. 거부한 것도 `inbound.status = 'rejected'` 와 이유(`relay_message.refused`)로 남김. 승인을 기다리는 사이에 키를 폐기하거나 지문이 다르다고 나오면 이미 올라간 승인 글도 닫음.

지문은 상대에게 **직접** 받을 것 (본인 Slack 계정의 DM·전화). relay 나 공유 앱의 봇이 보여 준 지문으로는 대조하지 말 것.

**회신**: 다른 사람의 요청을 받은 세션이 그 사람에게 보내는 답장은 [보내기] 확인을 생략함. 에이전트(`<Slack ID>/<이름>`)가 보낸 요청이면 그 주소로, 그 요청에 단 답장(`stoner send --reply <id>`)일 때만 생략하고, 같은 주인의 다른 에이전트로 가는 글은 확인받음.

### 받은 세션 제한

승인은 "이 요청을 시작해도 됨" 이지 "이 세션이 무엇이든 해도 됨" 이 아님. 승인한 뒤 읽는 PR 본문·문서에 숨은 지시까지는 승인할 때 볼 수 없어서,
다른 사람의 요청을 받은 세션은 도구 사용을 제한함 (`guard.py`, Claude `PreToolUse` hook).

- **표시가 붙는 세션**: 승인한 peer 요청 메시지를 받은 세션, 그 세션이 보낸 메시지를 받은 세션(handoff), 다시 그 다음 세션 …
  (로컬 DB `message_guard`·`session_guard` 와 trigger 로 따라감. 대화가 새 세션 ID 로 이어져도 따라감)
- **dispatcher 예외**: dispatcher 세션(`session_role` 의 dispatcher 와 그 다음 이어진 ID)은 표시를 받지 않고, 보낸 메시지에 자기 표시를 물려주지 않음.
  표시가 남아 있어도 도구 제한을 받지 않음 (사용자가 직접 쓰는 세션). 대신 메시지의 `refs`(`#<id>`)·`reply_to` 가 표시 메시지를 가리키면
  그 표시가 메시지에 따라붙음 (`guard_on_ref`, 발신자와 상관없이) → dispatcher 가 보호 요청을 `--ref` 로 넘긴 세션만 제한됨.
  `--ref` 없이 요약만 넘기면 받은 세션에 표시가 붙지 않으므로, dispatcher 는 보호 요청을 넘길 때 원 메시지를 ref 로 붙여야 함
- **발신자 바꾸기 막기**: 발신자 값(`--from`·`CLAUDE_CODE_SESSION_ID`·MCP `session`)은 세션이 바꿀 수 있어서, 표시가 붙은 세션이 `stoner send` 에
  `--from <다른 값>`·`CLAUDE_CODE_SESSION_ID` 바꾸기·`env -u`/`-i` 를 쓰거나 MCP `send` 의 `session` 이 hook 이 아는 세션과 다르면 차단(`deny`).
  또 표시가 붙은 세션이 stoner 를 부르면(`stoner …` 명령·MCP `send`) hook 이 `guard_pending` 에 남기고, 그 뒤 10초 안에 생긴 메시지는 발신자와 상관없이
  그 세션의 표시를 받음 (DB 에 직접 넣은 메시지 포함. 그 사이 다른 세션이 보낸 메시지에도 붙을 수 있음 — 제한이 넓어지는 쪽)
- **Claude 세션에만 넘김**: 표시가 붙을 메시지를 도구 제한 hook 이 없는 에이전트(Claude 외, 지금은 Codex)의 세션·`agent:` 주소로 보내면 보내지 않고
  보낸 쪽에 "보호 중인 요청은 Claude 세션에만 넘길 수 있음" 오류. broadcast·ticket·worktree 주소로 간 표시 메시지도 Claude 외 세션은 받지 않음
- **풀림**: 사용자가 `stoner guard --off <세션 ID|all>` 로 직접 풂. 세션이 끝나면 새 세션은 표시 없이 시작함 (같은 ID 로 resume 하면 대화 맥락이 그대로라 표시도 남음).
  relay 표시(`peer = relay`, 사용자 본인 Slack 요청)는 요청 단위: 사용자가 직접 입력한 프롬프트(`UserPromptSubmit`)가 오면 그 세션의 relay 표시를 풂 (메일 주입 전에 풀어서, 그 턴에 relay 메시지가 전달되면 다시 붙음). stoner 가 입력창에 넣은 글은 사용자 입력이 아님 — 깨우기 알림(고정 머리말 `[stoner 알림 —`)과 `입력 대기` 채널 답장(넣기 전에 `typed_prompt` 기록, 30초). 대화 맥락에 앞선 Slack 요청·읽은 글이 남는 위험은 사용자가 직접 입력한 턴이라 받아들임. 핸드폰 Claude 앱 Remote Control 프롬프트도 사용자 입력으로 봄. 다른 사람 요청 표시는 세션 단위 유지
  표시가 붙은 세션이 `stoner guard --off` 를 실행하는 것은 막음. 목록 보기는 `stoner guard`

| 묶음 | 처리 | 대상 (명령·경로에 적힌 글자로 판정) |
|---|---|---|
| 비밀값 읽기 | 차단 (`deny`) | `~/.aws` `~/.ssh` `~/.gnupg` `~/.kube/config` `~/.docker/config.json` `~/.netrc` `~/.git-credentials` `~/.npmrc` `~/.pypirc` `~/.config/gh` `~/.claude/.credentials*` `~/.codex/auth.json` stoner 폴더, 파일 이름 `.env*`(`.env.example` 등 제외) `credentials*` `secrets*` `*.pem` `*.key` `id_rsa*` 등 / `security find-*-password` `gh auth token` `aws configure get` `aws secretsmanager get-secret-value` `kubectl get secret` `op read` `printenv` `env`(인자 없음) `$…TOKEN` 류 변수 |
| 외부로 내보내기 | 확인 (`ask`) | `git push`, `gh pr/issue/release` 쓰기, `gh api` 쓰기, `curl`·`wget` 본문·업로드, `scp`·`rsync`(원격)·`nc`, `aws s3 cp/sync/mv`, `docker push`·`npm publish` 등, `twg`·`acli` 쓰기, `\| sh`·`eval`, `base64 -d` 디코딩 (출력이 실행될 수 없는 모양만 제외: 맨 바깥 파이프 끝에서 보기·파일 쓰기 `… \| base64 -d [\| jq·head 등] [> 파일]`. 변수 대입은 `${x:-}`·`$($x)`·`${!y}` 처럼 실행될 길이 많아 제외 안 함), 터미널에 입력 넣기 (`herdr agent prompt\|send-keys`·`herdr pane send-text\|send-keys\|run`·`cmux send\|send-key\|send-text`·`tmux send-keys`·`orca terminal send`, 중간 전역 옵션 포함 — 자기 pane 에 넣으면 사용자 입력으로 보여 relay 표시가 풀리고, 다른 pane 에 넣으면 표시 없이 일을 시킴), 이름에 send·create·update 같은 낱말이 있는 MCP 도구 (stoner MCP 와 설정 `remote_safe_mcp` 에 이름 전체를 쉼표로 적은 도구 제외) |
| 되돌리기 어려운 것 | 확인 | 절대·홈·상위 경로 `rm -r`, `git reset --hard`·`branch -D`·`clean -f`, `kubectl apply/delete/…`, `terraform apply/destroy`, `helm install/upgrade/…`, `aws … delete-*` |
| 지시·자동 실행 파일 쓰기 | 확인 | `CLAUDE.md` `AGENTS.md` `GEMINI.md` `.mcp.json` `.envrc` `.claude/` `.codex/` `.git/hooks/` `.git/config` `~/.gitconfig` 셸 설정(`~/.zshrc` 등) `~/Library/LaunchAgents/` 에 Edit·Write 또는 셸 쓰기, `stoner config set`·`channel`·`role set` 등 |
| 대상이 글자로 안 드러나는 실행 | 확인 | 인터프리터 한 줄 실행 `python -c` `node -e`/`--eval` `ruby -e` `perl -e` `php`·`deno`·`bun` 의 `-c`/`-e`, `osascript`, `swift -e` |
| worktree 밖 파일 | 확인 | `Read`·`Grep`·`Glob`·`Edit`·`Write` 등 파일 도구의 경로가 그 세션의 worktree(`session_worktree`)·hook `cwd` 밖 (Bash 명령 안 경로는 안 봄. 자기 세션 ID 의 `~/.claude/projects/*/<세션 ID>/tool-results`·`/tmp/claude-*/*/<세션 ID>/scratchpad` 는 제외) |

- **모든 세션의 stoner 자기 보호** (표시와 상관없이): stoner 데이터 폴더·DB(`stoner.db*`)를 경로로 건드리는 Bash·Read·Edit·Write 등, `sqlite3`·`python`·`ruby`·`node`·`perl` 명령에 `stoner.db` 가 적힌 경우, stoner 설치 폴더(`venv` 등)에 쓰기, `stoner config set`·`role set|unset`·`channel`·`guard --off` 는 확인(`ask`). 이름·크기만 보는 `ls`·`stat`·`du`·`tree`(파이프·리다이렉트·명령 치환이 없을 때)와 Glob·LS 도구는 데이터 폴더여도 확인 안 함. 표시가 붙은 세션은 위 표대로 더 엄하게(데이터 폴더 읽기는 차단, 사유는 "stoner 데이터 읽기·쓰기". 봇·기기 토큰은 키체인에 있어서 비밀값이 아니라 대화 원문·실행 설정 보호). report 폴더(`data/reports`)는 채널로 보내려고 만든 결과물이라 모든 세션에서 보호 대상 아님. Rust `stoner-hook` 은 도구 입력·cwd 에 `stoner` 글자나 stoner 폴더 경로가 있을 때만 Python 에 넘김
- **기록을 읽는 stoner 명령** (`stoner query`·`stoner log --file`, [기록 조회](message-v1.md#기록-조회)): DB·로그 내용을 읽어 주므로 dispatcher 세션만 그대로 두고, 다른 세션은 `stoner query` 만 확인(`ask`, 단순 조회는 읽기 전용 빠른 경로가 먼저 허용), 표시가 붙은 세션은 둘 다 차단(`deny`, "stoner 데이터 읽기·쓰기"). `stoner log --file` 은 정해진 로그의 끝부분을 가려 보여 주는 읽기 전용 명령이라 표시 없는 세션에서는 반복문·파이프 안에서도 확인하지 않음 (2026-12-06 동작 테스트의 오탐). dispatcher 가 DB·로그 파일을 직접 열면 표시와 상관없이 거부하고 이 명령들을 안내 (dispatcher 는 확인이 거부로 바뀜). `stoner query` 의 SQL 은 셸이 실행하는 글이 아니라 다른 규칙의 판정에서 빠지고(그 안의 `$(…)`·변수는 판정), 무엇을 읽을 수 있는지는 stoner 가 SQLite authorizer 로 따로 막음
- 허용: 내 다른 로컬 세션으로 handoff (표시는 따라감), 원래 요청한 사람에게 답장 (`--to user:<그 사람 ID>`, 확인 없이). 그 밖의 사람에게는 기존처럼 [보내기] 확인
- "확인" 은 Claude 권한 확인 창으로 뜸. 자리 비움 모드면 그 확인이 채널 버튼으로 옴 (`PermissionRequest` 흐름)
- 성능: Rust `stoner-hook` 은 표시만 보고 끝냄 (표시 없는 세션 약 3ms). 표시가 붙은 세션만 Python 이 판정
- 한계: 명령에 적힌 글자로 판정하므로 변수·글롭·인코딩으로 감춘 명령은 못 잡음 (`| sh`·`eval`·`base64 -d`(허용 모양 밖)·인터프리터 한 줄 실행은 확인).
  스크립트 파일을 쓰고 나중에 실행하는 2단계, Bash 명령 안의 worktree 밖 경로, 파일을 읽는 다른 MCP 도구(stoner 외 read·get·fetch 류)는 판정하지 않음.
  비밀값 이름 규칙에 없는 비밀 파일(프로젝트 고유 키 파일, 설정 파일 안 API 키)은 worktree 안이면 읽힘. Codex 에는 이 hook 을 등록하지 않아서 표시가 붙은 일은 넘기지 못하게 함 (위).
  네트워크·파일 격리(샌드박스·worktree 사본) 실행은 아직 없음

### relay 모드 기본 제한

relay 가 위조할 수 있는 입력이 세션 키 입력·사용자 본인 명령으로 바로 이어지지 않게 `slack_mode=relay` 에서만 적용 (app 모드·Telegram 은 그대로).

| 설정 | 기본 | 동작 |
|---|---|---|
| `slack_relay_remote` | `off` | `off` 면 권한 확인·질문 버튼(`ra:`), 직접 연결·중단 버튼(`dl:`·`dx:`), 입력 대기 알림에 단 답장을 처리하지 않고 "relay 모드에서는 꺼져 있음 — 켜기: `stoner config set slack_relay_remote on`" 으로 답함. 알림 자체는 그대로 보냄. `↩ dispatcher 로`(`du:`)·사람 간 메시지 버튼(`po:` 등)은 그대로 |
| `slack_relay_guard` | `on` | relay 로 온 사용자 본인 메시지에도 [받은 세션 제한](#받은-세션-제한) 표시(`peer = relay`)를 붙임. 받은 dispatcher 와 그 세션이 일을 넘긴 세션이 제한을 받음. `off` 면 붙이지 않음 |

- `relay` 표시는 사람 ID 가 아니므로 "요청한 사람에게 답장은 확인 없이" 예외에 쓰이지 않음 (`--to user:relay` 도 [보내기] 확인을 거침)

### 주 채널과 함께 받기 (`relay_link`)

`relay_link=on` 이면 `stoner listen` 이 주 채널(`slack_mode=app` 의 개인 앱 또는 Telegram)과 relay 를 함께 받음. 서버는 바뀌지 않음.

- 로컬 채널 이름은 `relay`. 커서(정수)·받은 기록·허용 사용자(`relay_allowed_users`)를 주 채널과 따로 둠. 받기는 스레드·DB 연결·재시도가 따로라 한쪽 장애가 다른 쪽을 막지 않음
- 처리하는 것은 사람 간 메시지(`peer`)와 그 [승인]·[거절]·[차단] 버튼(`pa:`·`pr:`·`pb:`)뿐. 사용자 본인 메시지는 `ignored` 로 남기고 안내만 함. `po:`·`ra:`·`dl:` 등 다른 버튼과 명령(`/memo` 등)은 처리하지 않음
- `user:` 메시지의 미리보기·결과는 주 채널에, `/v1/resolve`·`/v1/send` 는 relay 로. 버튼 글 하나에 다 안 들어가는 긴 본문은 버튼 앞에 전체를 먼저 올림
- 받은 요청(`external:relay`)에 `--reply` 하면 보낸 사람(`user:<ID>`)에게 감
- 주 채널이 이미 relay(`slack_mode=relay`)면 같은 대기열을 두 번 읽게 되므로 켜지 않음
- `stoner channel split [--undo]`: listen 을 끄고 잠금을 쥔 채, 설정과 커서(`slack` ↔ `relay`)를 한 트랜잭션으로 바꾼 뒤 다시 띄움. 바꾸기 전 대화(`slack_threads_since` 이전)로는 회신하지 않고 기본 대화로 보냄 (새 봇은 옛 봇의 DM 에 쓸 수 없음). 커서를 쓰기 직전에 끊겨 다시 온 항목은 두 이름 모두에서 중복을 확인함

## Slack 이벤트 받기

| 방식 | 설정 | 비고 |
|---|---|---|
| Socket Mode (기본) | `STONER_RELAY_APP_TOKEN` (xapp-, `connections:write`) | 공개 주소 불필요. [ingress v1 의 WebSocket 구현](ingress-v1.md#slack) 공용 |
| Events API (선택) | `--events http` + `STONER_RELAY_SIGNING_SECRET`, Slack 앱 Request URL = `https://<relay>/slack/events` | `X-Slack-Signature` v0 검증, 5분 넘은 요청 거부, `event_id` 로 중복 거름, 3초 안에 응답하고 처리는 따로 |

받는 이벤트: `message.im`(봇 DM), `app_mention`(채널 멘션). 봇 글·편집·삭제는 버림. DM 본문이 정확히 `link` 면 코드 답장만 하고 대기열에 안 넣음.
버튼 누름(`block_actions`, [remote-answer](remote-answer-v1.md#slack))은 Socket Mode 면 `interactive` envelope 로, Events API 면 `POST /slack/interactive`(같은 서명 확인)로 받음. 이 relay 에 연결된 사람이 자기 대화의 버튼을 누른 것만 그 사람 대기열에 넣음 (항목에 `callback_id` = `채널:사용자`). 공유 채널이면 그 버튼 글을 누른 사람 자신의 기기가 올렸어야 함 (`posted`) — A 가 올린 버튼을 B 가 누르면 아무 대기열에도 안 넣음. 판정·키 입력은 그 사람 stoner 가 함.
slash command `/stoner-link` 는 Socket Mode 면 `slash_commands` envelope 로, Events API 면 `POST /slack/commands`(form 인코딩, 같은 서명 확인)로 받음. 다른 명령은 답장 없이 ack 만.

## 저장 (SQLite · MySQL)

표 구성은 같음. MySQL 은 [mysql_schema.sql](../../src/stoner/relay/mysql_schema.sql) (서버가 만들지 않음, 미리 실행).
나중에 더한 열(`device.id`·`last_ip`·`old_hash`·`old_until`)은 SQLite 면 시작할 때 서버가 더하고, MySQL 은 파일 머리의 업그레이드 ALTER 를 먼저 실행 (없으면 서버가 열 이름을 대며 멈춤).

```sql
member (user_id PRIMARY KEY, name, dm_channel, linked_at)
device (token_hash PRIMARY KEY, user_id, name, created_at, last_seen,
        id, last_ip, old_hash, old_until)                                   -- 기기 토큰 sha256, 회전 전 토큰 sha256·유예 끝
link_code (code_hash PRIMARY KEY, user_id, created_at, expires_at, used_at) -- 코드 sha256
item (seq INTEGER PRIMARY KEY AUTOINCREMENT, user_id, external_id, data, created_at, UNIQUE (user_id, external_id))
conversation (user_id, channel_id)                                          -- 보내기를 허용할 DM
conversation_thread (user_id, channel_id, thread_ts)                        -- 보내기를 허용할 공유 채널 스레드 (그 사람이 멘션한 것)
posted (external_id PRIMARY KEY, user_id, created_at)                       -- relay 가 대신 올린 글의 주인 (수정·반응·버튼 누름 판정, 7일)
allow (user_id, allowed_user)                                               -- user_id 의 whitelist
deny (user_id, denied_user)                                                 -- user_id 의 blacklist
peer_mode (user_id PRIMARY KEY, mode)                                       -- blacklist | whitelist (없으면 blacklist)
hold (id PRIMARY KEY, user_id, sender, data, button_ext, created_at)         -- 받는 사람 승인을 기다리는 사람 간 메시지
seen_event (event_id PRIMARY KEY, at)                                       -- Events API 중복 (1일)
agent (address PRIMARY KEY, user_id, name, kind, description, created_at, revoked_at)  -- 에이전트 주소 '<Slack ID>/<이름>'
agent_token (token_hash PRIMARY KEY, user_id, name, …)                      -- direct 에이전트 토큰 sha256
agent_key (address PRIMARY KEY, sign_pub, seal_pub, created_at)             -- 공개키
agent_item (seq, address, message_id UNIQUE, data, created_at)              -- direct 에이전트의 대기열
agent_message (id PRIMARY KEY, digest, 주고받은 쪽, kind, state, place, …)     -- 메시지 상태
approval (user_id PRIMARY KEY, …)                                           -- 승인 위치 local 과 그 기기
audit (…)                                                                   -- 감사 기록 (본문 없음, 90일)
```

## 실행 설정 (환경변수)

| 변수 | 기본 | 뜻 |
|---|---|---|
| `STONER_RELAY_BOT_TOKEN` | (필수) | 공유 앱 봇 토큰 xoxb- |
| `STONER_RELAY_APP_TOKEN` | | Socket Mode 앱 토큰 xapp- |
| `STONER_RELAY_SIGNING_SECRET` | | Events API 서명 비밀값 (`--events http`) |
| `STONER_RELAY_BIND` | `127.0.0.1:8787` | 바인드 주소 (`--bind`) |
| `STONER_RELAY_STORE` | `sqlite` | 저장소 `sqlite` · `mysql` (`--store`) |
| `STONER_RELAY_DB` | `relay.sqlite` | SQLite DB 경로 (`--db`) |
| `STONER_RELAY_MYSQL_HOST` · `_PORT` · `_USER` · `_PASSWORD` · `_DATABASE` | · `3306` · · · `stoner_relay` | MySQL 접속 (`--store mysql`) |
| `STONER_RELAY_EVENTS` | `socket` | `socket` · `http` · `none` (`--events`) |
| `STONER_RELAY_ITEM_TTL` · `STONER_RELAY_CODE_TTL` | 86400 · 600 | 대기열·link 코드 유효 시간 (초) |
| `STONER_RELAY_DEVICE_IDLE_TTL` · `STONER_RELAY_ROTATE_GRACE` | 2592000 · 300 | 안 쓴 기기 토큰 폐기까지·회전 뒤 옛 토큰 유예 (초) |
| `STONER_RELAY_PEER_POLICY` · `_RULES` · `_BLOCK` | · · `deleted,guest,external` | 사람 간 메시지 서버 정책 ([서버 정책](#서버-정책)) |
| `STONER_RELAY_AUTH_BLOCK` | `deleted` | 기기 토큰을 폐기할 계정 종류 (`deleted`·`guest`·`external`, 빈 값이면 안 막음) ([계정 상태](#기기-토큰-관리)) |
| `STONER_RELAY_ACCOUNT_TTL` | 3600 | `users.info` 캐시 (초) |
| `STONER_RELAY_RATE_SEND` · `_SEND_TO` · `_WRITE` · `_FILE` | `5/60,30/3600` · `2/60` · `60/60` · `10/60` | 사용자별 요청 제한 ([요청 제한](#요청-제한)) |
| `STONER_RELAY_HOLD_MAX` | 20 | 받는 사람 한 명의 승인 대기 상한 |
| `STONER_RELAY_TRUSTED_PROXIES` | | 신뢰하는 앞단 프록시 주소·CIDR (쉼표로). 여기서 온 연결만 `X-Forwarded-For` 를 link 실패 집계에 씀 |
| `STONER_RELAY_MAX_CONN` · `STONER_RELAY_CONN_TIMEOUT` | 500 · 70 | 동시 연결 상한 · 소켓 읽기 타임아웃 (초) |

비밀값은 명령 인자로 받지 않음 (`ps` 에 보임). TLS 는 앞단(리버스 프록시 등)에서 — 서버 자체는 평문 HTTP. 루프백이 아닌 주소에 바인드하면 시작 로그에 앞단 TLS 필수 경고 한 줄.

## 범위 밖 (v1)

- 여러 워크스페이스
- 같은 토큰이 서로 다른 주소에서 동시에 롱폴링할 때 DM 알림 (지금은 주소 변경을 서버 로그에만 남김)
- 연결 안 된 동안 놓친 Slack 이벤트 보충 (Socket Mode 가 끊긴 사이 이벤트는 Slack 재전송에 맡김)
- 실제 배포 구성 (프로세스 관리·TLS·백업)
