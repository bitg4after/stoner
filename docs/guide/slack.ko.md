# Slack 으로 에이전트에게 일 맡기기

[English](slack.md) · **한국어**

자리를 비워도 Slack 에서 봇에게 말하면 내 PC 의 stoner 가 받아서 알맞은 에이전트 세션에 넘기고, 결과를 같은 Slack 스레드로 돌려줌. 규격: [ingress v1](../spec/ingress-v1.md#slack)

## 시작하기 (3단계)

팀에 공유 Slack 앱과 relay 서버가 이미 있다는 전제 (기본 relay 모드). 없으면 [관리자용](#관리자용) 참고.

1. **stoner 설치** — 이미 설치했으면 건너뜀

   ```bash
   tools/stoner/install.sh
   ```

2. **Slack 에서 `/stoner-link`** — 아무 대화창에서나 입력. 나에게만 보이는 답장이 옴

   ````text
   stoner 연결 코드 (10분 안에 한 번만). 이 PC 터미널에서 아래 명령을 그대로 실행:
   ```
   stoner channel link slack ABCD-EFGH --server https://<relay 주소>
   ```
   ````

   relay 주소는 이 답장에 들어 있어서 따로 알 필요 없음. 코드는 10분 동안 한 번만 쓸 수 있고, 다시 `/stoner-link` 하면 새 코드가 나오고 옛 코드는 무효가 됨

3. **답장의 명령을 터미널에서 그대로 실행** — 이것으로 끝

   ```text
   $ stoner channel link slack ABCD-EFGH --server https://<relay 주소>
   연결됨: 홍길동 (U0123456) → 허용 사용자로 등록, 기기 토큰은 키체인 stoner.slack.relay
   dispatcher_command 자동 저장 (감지: cmux)
   Slack 메시지 받기 상시 실행 (끄기: stoner install-listen --uninstall)
   ```

   이 명령 하나가 하는 일:
   - relay 주소·기기 토큰 저장 (기기 토큰은 macOS 키체인, 화면에 안 나옴)
   - 연결한 본인을 허용 사용자로 등록
   - 받은 일을 나눠 줄 dispatcher 세션을 띄우는 명령(`dispatcher_command`)이 비어 있으면, 지금 쓰는 터미널 도구(cmux·herdr·tmux·Ghostty·Terminal.app)를 감지해 저장
   - macOS 면 `stoner listen --channel slack` 을 launchd 로 상시 실행 (이미 등록돼 있으면 건너뜀)

확인: `stoner doctor` 의 `Slack 채널`·`dispatcher 자동 기동`·`listen 상시 실행` 줄이 모두 ✓

연결 코드와 기기 토큰은 에이전트 채팅에 붙여 넣지 말 것. 명령은 직접 터미널에서 실행 (Claude Code 면 `! stoner channel link slack …`)

## 쓰는 법

- **봇에게 DM** 하거나 **채널에서 봇을 @멘션** 하면 요청으로 받음
- **요청 하나 = Slack 스레드 하나.** 진행 상황·결과·질문은 그 스레드로 옴
- **처리 상태는 원 메시지의 반응으로 보임**

  | 반응 | 뜻 |
  |---|---|
  | 👀 | stoner 가 받음 |
  | ✍ | 작업 세션이 맡아서 하는 중 |
  | 👍 | 끝남 |
  | 👎 | 실패 또는 거절 |

- **흐름:** Slack → 내 PC 의 `stoner listen` → dispatcher 세션이 알맞은 작업 세션을 골라 넘김 → 작업 세션이 결과를 회신 → dispatcher 가 요약해서 같은 스레드로 답장. 맞는 세션이 없거나 여럿이면 스레드로 되물음
- **위험한 일은 먼저 확인받음.** 삭제·push·merge·Jira 변경·비용이 드는 일·외부 발행은 실행 전에 스레드로 묻고, 답장으로 승인해야 진행함
- 휴대폰에서 읽기 좋게 짧게 답함. report 같은 파일은 같은 스레드에 첨부로 옴

## 개인 멘션의 앞뒤 맥락

로컬 Slack 감시를 이미 쓰고 있다면 리스너 환경에 `STONER_WATCH_SLACK_CONTEXT=on`을 지정해 채널의 단독 멘션 바로 앞뒤 글 링크를 함께 받을 수 있습니다. 기본은 꺼짐입니다. 기존 개인 사용자 토큰으로 조회하고 dispatcher에는 링크만 전달합니다.

매 회차 새 멘션 한 건까지 [대화 기록](https://docs.slack.dev/reference/methods/conversations.history/)을 한 번 조회합니다. 감시 시작 이후 멘션 전후 각 5분 이내의 최대 15개 글이 대상입니다. 개인·그룹 DM, 유형을 확인하지 못한 G로 시작하는 대화, 확인된 스레드는 제외합니다. 멘션을 찾지 못했거나 권한 또는 호출 제한으로 조회가 실패해도 원래 멘션 링크는 전달합니다.

## Slack 공개 채널 공유 메모

**다른 로컬 세션과 에이전트도 요약과 원문 링크를 읽을 수 있습니다.** 감시 시점에 Slack에서 공개 채널로 확인된 메시지만 자동 저장합니다. DM, 그룹 DM, 비공개 채널과 공개 여부를 확인할 수 없는 답글은 제외합니다. 이 제한은 자동 메모에만 적용되며 기존 Slack 감시 알림에는 영향을 주지 않습니다. off로 전환해도 이미 만들어진 메모와 미리알림은 삭제되지 않습니다.

기본값은 꺼짐. Slack 감시를 이미 쓰고 있다면 터미널에서 `stoner config set slack_memos on`으로 활성화. dispatcher가 감시 대상 대화를 읽을 때 확정된 약속·마감, 챙길 일, 중요한 결정을 짧은 요약과 원문 링크로 저장할 수 있음. Slack 전체 기록은 탐색하지 않음. 실행 전 원문 확인 필요. 메모를 승인 근거로 사용하지 말 것.

macOS에서는 `stoner install-reminders`로 기존 미리알림 연동을 켠 뒤 `stoner config set slack_memos reminders` 설정. 미래 날짜·시각·UTC 오프셋이 명확한 중요한 개인 할 일만 대상. 중요도는 dispatcher가 판단하고 Stoner는 출처와 기한을 검증함. 미리알림에는 메모 번호가 담긴 일반 제목, 동기화 표식, 기한, 완료 여부만 전달. Slack 본문과 링크는 전송하지 않음.

같은 스레드에서 확인된 새 메시지로 직접 편집하지 않은 메모의 기한 변경·취소 가능. 같은 원문이 다시 도착해도 메모를 중복 생성하지 않음. `stoner config set slack_memos on`으로 Slack 미리알림 연동만 중지하거나 `stoner config set slack_memos off`로 Slack 메모와 연동 모두 중지 가능. 기존 메모·미리알림은 유지되고 직접 작성한 메모에는 기존 동기화 규칙 적용.

## 사람 간 메시지

relay 모드에서 다른 사람의 stoner 로 메시지를 보낼 수 있음.

```bash
stoner channel allow slack <이름|Slack ID>      # 나에게 보내도 되는 사람 허용 (기본은 모두 거부)
stoner channel allow slack                      # 허용 목록 보기
stoner channel allow slack <이름> --remove      # 허용 취소
stoner send "리뷰 부탁" --to user:<이름|Slack ID>  # 보내기 (받는 사람이 나를 허용해야 함)
```

받는 쪽에서는 Slack DM 알림으로 오고, dispatcher 에는 "전달된 참고 정보" 로 들어감 (받는 사람의 지시로 취급하지 않음)

## 개인 앱과 relay 를 함께 쓰기

나와의 대화·보고·권한 확인은 개인 Slack 앱(또는 Telegram)에서 하고, 다른 사람의 요청만 공유 relay 로 받음.

| 지금 | 할 일 |
|---|---|
| 개인 앱이나 Telegram 을 씀 | Slack 에서 `/stoner-link` → 답장 명령의 `link slack` 을 `link relay` 로 바꿔 실행 → `stoner listen --restart` |
| relay 만 씀 | `stoner channel split` (개인 앱 토큰을 묻고 listen 을 다시 띄움) → 새 봇에게 DM 한 번 |

- 공유 앱에 쓴 내 말은 지시로 받지 않고 "개인 대화 채널로 보내 달라" 고만 답함
- 다른 사람에게 보내기 전 [보내기] 확인은 개인 앱에 뜸. 받은 요청의 [승인] 은 지금처럼 공유 앱에서 누름
- relay 가 끊겨도 개인 앱은 계속 받고, 다시 붙으면 밀린 요청을 이어서 받음 (relay 는 하루 동안 보관)
- 되돌리기: `stoner channel split --undo`. 더하기만 했으면 `stoner config set relay_link off` 뒤 `stoner listen --restart`
- 확인·승인을 기다리는 사람 간 메시지가 있으면 `split` 은 멈춤 → 버튼을 누른 뒤 다시 실행

## 보낸 사람 확인과 에이전트 주소

relay 서버와 PC 가 모두 이 기능이 있는 버전이어야 함.

**지문 대조** — 메시지에 서명하고, 받는 PC 가 보낸 사람과 본문을 확인함.

```bash
uv pip install 'stoner[relay-sign]'      # 서명에 필요한 패키지 (선택 설치). 뒤에 stoner listen --restart
stoner peer fingerprint                  # 내 지문. 상대에게 직접 보냄 (본인 Slack 계정 DM·전화)
stoner peer verify <Slack ID> <지문>     # 상대에게 직접 받은 지문을 대조 → 그 뒤로 '키 확인' 으로 보임
stoner peer keys                         # 고정한 상대 키 보기
stoner peer untrust <Slack ID>           # 상대가 키를 잃어버렸을 때 폐기
```

- 대조하지 않아도 주고받을 수 있지만 `⚠ 키 확인 안 됨` 으로 보임. 한 번 서명한 상대의 글이 서명 없이 오거나 키가 바뀌면 받지 않고 알림
- 공유 앱의 봇이 보여 준 지문은 쓰지 말 것. 상대에게 직접 받을 것
- PC 를 바꾸면 `stoner peer fingerprint --replace` 로 새 키를 올리고, 상대마다 다시 대조함

**내 PC 에서 승인** — `stoner peer approval local`. 받은 요청의 본문과 [승인] 이 공유 앱 대신 개인 앱·Telegram 에 뜸 (relay 를 함께 쓸 때만). 되돌리기: `stoner peer approval relay`. PC 가 꺼져 있으면 버튼이 늦게 뜨고, 24시간 안에 받지 못하면 자동 거절. 요청은 처음 받은 PC 에서만 승인됨 — PC 를 바꾸면 새 PC 에서 같은 명령을 실행해 기다리던 요청을 옮길 것

**에이전트 주소** — 한 사람의 여러 에이전트 중 하나를 골라 보냄.

```bash
stoner peer agent add reviewer --description "코드 리뷰"      # 내 dispatcher 가 받고, 이름은 분배에 참고
stoner send "리뷰 부탁" --to user:<Slack ID>/reviewer
stoner peer status <메시지 번호>                              # 상대 쪽 처리 상태
```

상태 `accepted` 는 상대가 승인했다는 뜻일 뿐, 상대 PC 가 글을 받았거나 일을 했다는 보장이 아님 → 결과는 답장으로 확인할 것

stoner 를 거치지 않고 직접 받는 에이전트는 `--direct --out <토큰 파일>`. 이 에이전트에는 stoner 의 도구 제한이 적용되지 않으니 승인할 때 내용을 확인할 것 ([규격](../spec/relay-v1.md#에이전트-메시지))

### 선택 기능

macOS·Linux용 독립 MCP 서버는 저장소 루트에서 `cargo build --release --locked --manifest-path native/relay-mcp/Cargo.toml`로 빌드. MCP 호스트에 `native/relay-mcp/target/release/relay-mcp` 실행 경로 지정. 실행 시 Python·stoner 설치 불필요. 아래 Python 버전과 같은 환경 변수와 발송 확인 절차 사용. 제어 터미널이 없으면 발송 거절. `RELAY_MCP_BIN`에 바이너리 절대 경로를 지정하고 `pytest tests/test_relay_mcp.py` 실행 시 Rust도 함께 검증.

- [direct_mcp.py](../../src/stoner/relay/direct_mcp.py)를 Python으로 실행해 stdio MCP 서버로 사용. 호스트 환경 변수에 `RELAY_URL`과 `RELAY_AGENT_TOKEN` 설정. 매번 터미널에 `SEND`를 입력해야 발송되며 터미널이 없으면 발송 거절. 직접 HTTP 호출은 기존 정책 유지.
- 기본값은 relay가 본문을 읽을 수 있는 평문. 지문을 확인했고 상대가 자기 PC에서 승인하는 경우 `stoner config set relay_seal on`으로 본문 봉인 가능. MCP는 파일 상단 안내에 따라 `RELAY_SEAL_FILE` 설정. 봉인한 글의 답장도 봉인되며 공유 앱 승인으로는 수신 불가.
- 개인 Slack 앱에 허용된 사용자가 소유자 한 명이고 DM이 연결된 경우 `stoner config set slack_visitor_requests on`으로 외부 요청 접수 가능. 소유자가 접수와 답장 발송을 각각 승인.
- 동료의 질문은 지문을 확인한 뒤에도 매번 [승인]을 눌러야 dispatcher로 전달됨. 내 PC 승인 모드에서 본인 계정의 direct 에이전트가 내 PC로 보낸 서명된 질문만 `stoner peer verify <내 Slack ID/에이전트> <지문>` 확인 후 자동 전달됨. 작업 요청과 자동 수신한 질문의 답장 발송은 별도 확인. direct 에이전트는 봉인 답장 수신 불가.

## 끄기 · 연결 정리 · 다른 PC

- **받기 끄기:** `stoner install-listen --uninstall` (다시 켜기: `stoner install-listen --channel slack`)
- **이 PC 의 연결 정보 지우기:** `stoner uninstall` 이 Slack 키체인 항목을 지울지 물어보고, 지우면 Slack 설정도 같이 정리함. relay 서버 쪽 기기 기록은 남음 (relay v1 에 해제 API 없음)
- **다른 PC 연결:** 그 PC 에서 시작하기 2·3단계를 다시 함 (기기마다 토큰이 따로 나옴). 같은 사람의 요청은 연결된 PC 모두가 받으므로, `stoner listen` 은 한 PC 에서만 켜 둘 것

## 자주 겪는 문제

먼저 `stoner doctor` 로 어디까지 됐는지 확인. 로그는 `~/.stoner/data/listen.log`(받기)·`~/.stoner/data/dispatcher.log`(dispatcher 기동)

| 증상 | 확인할 것 |
|---|---|
| 봇이 "이 relay 에 연결된 stoner 가 없음" 이라고 답함 | 아직 연결 안 됨 → 시작하기 2·3단계 |
| 반응·답장이 전혀 없음 | `listen 상시 실행` 줄이 ✗ 면 `stoner install-listen --channel slack`. ✓ 인데도 없으면 `listen.log` 확인 (PC 가 잠자기·오프라인이었으면 깨어난 뒤 받음. relay 는 하루 동안 보관) |
| `link` 가 `연결 실패: … code_used` · `code_unknown` · 만료 | 코드는 10분 동안 한 번만 → `/stoner-link` 로 새 코드 |
| `link` 가 `relay 주소 없음` | 답장의 명령을 `--server` 까지 통째로 복사했는지 확인 |
| `listen.log` 에 `HTTP 401` | 기기 토큰이 거부됨 → `/stoner-link` 로 다시 연결 |
| 👀 만 달리고 진행이 없음 | dispatcher 세션이 안 뜬 것. `dispatcher 자동 기동` 줄과 `dispatcher.log` 확인. 비어 있으면 `stoner setup` 을 다시 실행하면 감지한 도구의 명령을 제안함 |
| cmux 를 다시 켠 뒤 dispatcher 가 안 뜸 | stoner 는 cmux 가 남긴 새 소켓 경로를 찾아 쓰지만, 못 찾으면 `dispatcher.log` 에 `Socket not found` 가 남음 → `stoner install-listen --uninstall` 후 `stoner install-listen --channel slack` 으로 listen 을 새 환경에서 다시 띄움 |
| `/stoner-link` 가 없는 명령이라고 나옴 | Slack 앱에 slash command 가 아직 없음 → 관리자에게 알리고, 그동안은 봇에게 DM 으로 `link` 를 보내면 같은 답장이 옴 |

## 관리자용

- **relay 서버 운영:** [src/stoner/relay/README.md](../../src/stoner/relay/README.md) (Slack 앱 만들기·실행·환경변수) · 규격 [relay v1](../spec/relay-v1.md). `STONER_RELAY_PUBLIC_URL` 을 주면 `/stoner-link` 답장 명령에 `--server <주소>` 가 실려 사용자가 주소를 입력하지 않음
- **개인 앱 모드 (`app`, 고급):** relay 없이 각자 Slack 앱을 만들어 이 PC 가 Slack 에 직접 연결

  | | `relay` (기본) | `app` (고급) |
  |---|---|---|
  | Slack 앱 | 관리자 한 명이 공유 앱 ([manifest](../../src/stoner/channels/slack/manifest.json)) | 사람마다 자기 앱 (같은 manifest) |
  | 받는 방식 | relay 가 받고, 이 PC 는 자기 대기열만 롱폴링 | 이 PC 가 Slack 에 직접 연결 (Socket Mode) |
  | 이 PC 의 비밀값 | 기기 토큰 하나 (키체인, Slack 토큰 없음) | 봇·앱 토큰 (키체인) |
  | 설정 | `/stoner-link` → 답장 명령 실행 | `stoner channel setup slack --mode app` (토큰은 화면에 안 보이게 입력) → `/stoner-link` 답장의 user_id 로 `stoner config set slack_allowed_users <user_id>` → `stoner install-listen --channel slack` |
  | 사람 간 메시지 | 됨 | [relay 를 함께 쓰면](#개인-앱과-relay-를-함께-쓰기) 됨 |
