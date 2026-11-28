# Claude 계정 알림 v1 (로그인 만료·사용 한도)

로그인 만료·사용 한도는 계정 공통이라 모든 Claude 세션이 한꺼번에 멈춘다. 세션마다가 아니라 계정에 한 번 알리고, 풀리면 한 번 더 알린다.
코드: `src/stoner/account.py` (hook·listen 양쪽), 연결: `remote.handle_hook`(hook), `ingress.account_watch`(listen 3초 주기).

## 왜 필요한가

2026-11-10 22:18 로그인이 만료되자 dispatcher 를 포함한 세션들이 `Login expired · Please run /login` 으로 멈췄고, 23:39 사용자가 `/login` 할 때까지 Telegram 4건이 답 없이 쌓였다.

- 멈춘 턴은 `Stop` 대신 `StopFailure` hook 으로 끝난다 → 깨우기 대기자(`stoner-wait`, Stop hook)가 안 뜬다 → 그 뒤 재촉(cmux 알림)이 와도 아무도 못 깨운다
- 그래서 재로그인 뒤에도 사용자가 그 탭에 뭔가 쳐야 밀린 메시지를 받는다

## 감지

| 경로 | 언제 | 잡는 것 |
|---|---|---|
| `StopFailure` hook (`stoner hook-notify claude`, async) | API 오류로 턴이 끝난 즉시 | `error` 로 종류를 나눔 (아래 표). 서버 쪽 해지처럼 로컬 만료 시각과 무관한 만료도 잡음 |
| `claude auth status --json` (listen, 기본 5분, 로그인이 막힌 동안 30초) | 도는 턴이 없어도 | `loggedIn: false` 또는 `loginExpiresAt` 이 지남 → 로그인 만료. 만료 24시간 전 → 미리 알림 |

| `StopFailure.error` | 종류 |
|---|---|
| `authentication_failed`, `oauth_org_not_allowed`, `cloud_credential_error`, `verification_required` | login (로그인 만료) |
| `rate_limit`, `billing_error`, `account_on_hold` | limit (사용 한도) |
| `overloaded`, `server_error`, `invalid_request`, `model_not_found`, `max_output_tokens`, `unknown` | 안 봄 (잠깐이거나 그 턴만의 문제) |

`StopFailure` 입력: `session_id`, `transcript_path`, `error`, `error_details`(선택), `last_assistant_message` (2.1.322 에서 확인).
hook 출력·종료 코드는 Claude 가 무시한다 (fire-and-forget). `remote_answer` 설정과 무관하게 기록한다.

## 알림

종류마다 한 건만 둔다 (`account_issue.kind` 기본 키). 다른 세션이 더 멈추면 세션 목록에만 더한다.

```
⚠️ [로그인 만료] Claude 세션이 멈춤 (22:18, 중계 (fbfd7d3b) 외 2)
컴퓨터에서 /login 필요. 그동안 온 메시지는 보관했다가 로그인 뒤 처리

⚠️ [사용 한도] Claude 세션이 멈춤 (23:37, 중계 (fbfd7d3b))
Your group's usage limit is set to $0 · run /usage-credits to ask your admin for a higher limit
한도가 풀리거나 늘어날 때까지 처리 못 함. 그동안 온 메시지는 보관

⏰ Claude 로그인이 12-09 19:48 에 만료됨 (5시간 남음). 미리 /login 해 두면 멈추지 않음

✅ [로그인 만료] 풀림 (23:39). 멈춘 동안 81분
밀린 메시지가 있는 세션 깨움: 중계 (fbfd7d3b)
```

## 막힌 동안

Claude 계정 문제로 인한 Telegram 대기 안내와 디스패처 재촉 중단은 Claude 디스패처에 적용한다. Codex 디스패처에는 평소대로 메시지를 전달하고 재촉한다.

- Telegram 으로 들어온 일반 메시지(dispatcher 행): 평소대로 보관·주소 지정하고, 👀 반응 대신 바로 답함
  `⚠️ 로그인 만료 상태 — 컴퓨터에서 /login 하면 이 메시지부터 처리 (#id)`
- Claude 세션의 dispatcher 재촉·"N분째 안 가져감" 알림, watchdog 깨우기·무응답 알림은 멈춤 (깨워도 못 받고, 알림이 세션 수만큼 쏟아지지 않게)

## 풀림

아래 중 하나면 풀린 것으로 보고 "✅ 풀림" 을 보낸다.

1. 멈춘 세션 transcript 에서 멈춘 위치(기록 때 파일 크기) 뒤에 오류 아닌 assistant 응답, 또는 `<local-command-stdout>Login successful`
2. 멈춘 뒤 hook 활동이 있던 다른 Claude 세션(최근 10개, 30초마다)의 transcript 끝 256KB 에서 멈춘 뒤 시각의 같은 줄 — 다른 탭에서 `/login` 하거나 새 세션을 연 경우
3. (로그인만) `claude auth status` 의 `loginExpiresAt` 이 멈췄을 때 값과 달라지고 미래 — 다시 로그인함. hook 으로 먼저 알게 되면 다음 회차에 바로 그때 값을 남긴다

1·2 로 풀렸는데 `claude auth status` 는 여전히 로그아웃·만료면, 그 결과(`loggedIn`·`loginExpiresAt`)를 기억해 같은 결과로는 다시 알리지 않는다 (`account_status_stale`). 데스크톱 앱처럼 CLI 로그인과 별개 인증을 쓰는 세션은 CLI 가 로그아웃이어도 정상이라, 다시 알리면 확인 주기(5분)마다 알림·풀림이 반복된다. 결과가 바뀌면(다시 로그인 등) 기억을 지우고 원래대로 판정한다. 그동안 실제 세션의 만료는 `StopFailure` hook 으로 잡는다.

풀리면 멈췄던 세션 중 밀린 깨울 메시지가 있는 세션을 watchdog 깨우기로 한 번 깨운다 (`wake_terminal` 이 켜져 있으면 입력창 입력). 그 세션의 watchdog 기록은 지워서 처음부터 다시 본다.
dispatcher 재촉·"N분째 안 가져감" 알림은 막힌 동안 쌓인 메시지의 나이를 풀린 시각(`account_resolved_at`)부터 센다 (풀리자마자 알림이 나지 않게).

## 설정

| 키 | 기본 | 뜻 |
|---|---|---|
| `account_status_sec` | 300 | `claude auth status` 확인 주기 (초, 0 이면 끔. 로그인이 막힌 동안은 30초) |
| `login_warn_hours` | 24 | 만료 이만큼 전에 미리 알림 (시간, 0 이면 끔) |

## 저장

```sql
CREATE TABLE account_issue (
    kind TEXT PRIMARY KEY,  -- login | limit | expiring(미리 알림, 막힌 상태 아님)
    error TEXT, detail TEXT,
    since REAL NOT NULL, last_at REAL NOT NULL,
    sessions TEXT,          -- JSON {session_id: [transcript_path, 그때 크기]}
    expires_at TEXT,        -- 그때 loginExpiresAt
    alerted_at REAL
);
```

풀리면 행을 지운다. `expiring` 은 만료 시각이 바뀌면(다시 로그인) 지운다.

## 재로그인 자동화 (조사만, 적용 안 함)

- `claude setup-token`: 구독 계정용 장기 토큰을 만든다 (`CLAUDE_CODE_OAUTH_TOKEN` 환경 변수로 씀). 브라우저 로그인 한 번이 필요하고, 모든 세션 환경에 변수를 넣어야 하며, 토큰 자체가 비밀값이라 보관 위치를 정해야 한다. team 플랜·조직 정책에서 허용되는지 미확인
- `claude auth login --sso`·`--console`: 대화형(브라우저)이라 무인 실행 불가
- `ANTHROPIC_API_KEY`: 만료는 없지만 과금 방식이 바뀜 (Console 사용량 과금)
- 사용 한도(`group_zero_credit_limit` 등)는 조직 관리자 설정이라 자동화 대상 아님

→ 인증 방식을 바꾸는 일이라 사용자 결정 전에는 하지 않는다. 지금은 미리 알림(24시간 전)으로 만료 전에 `/login` 하게 한다.

## 범위 밖 (v1)

- Codex 로그인 만료 (Codex 에 `StopFailure` 같은 hook 이 없음)
- 사용 한도가 풀리는 시각(`rate_limit_info.resetsAt`) 에 맞춘 자동 재시도
