# 채널과 dispatcher

[English](channels.md) · **한국어**

`stoner listen` 이 Telegram·Slack 으로 받은 말을 메모함에 넣거나 dispatcher 세션에 넘기고, 결과를 같은 채널로 돌려줌. 규격: [ingress v1](spec/ingress-v1.md)

Slack 사용자용 안내 (시작·쓰는 법·사람 간 메시지·자주 겪는 문제·관리자용): [Slack 가이드](guide/slack.ko.md).

Slack 은 두 모드가 있음. 기본은 relay — Slack 에서 `/stoner-link` 를 치면 나오는 `stoner channel link slack <코드> …` 명령 하나로 연결 끝 (relay 주소·기기 토큰 저장, `dispatcher_command` 가 비었으면 감지값 저장, macOS 면 listen 상시 실행 등록). app 모드는 `stoner channel setup slack --mode app` 고급 옵션:

| | `app` — 내 Slack 앱 | `relay` — 공유 앱 + 중계 서버 |
|---|---|---|
| Slack 앱을 만드는 사람 | 각자 ([manifest](../src/stoner/channels/slack/manifest.json)) | 관리자 한 명 (같은 manifest) |
| 받는 방식 | 이 PC 가 Slack 에 직접 연결 (Socket Mode) | relay 가 받고, 이 PC 는 자기 대기열만 롱폴링 |
| 이 PC 의 비밀값 | 봇·앱 토큰 (macOS 키체인) | 기기 토큰 하나 (키체인, Slack 토큰 없음) |
| 설치 | `stoner channel setup slack --mode app` (토큰은 화면에 안 보이게 입력) → `stoner config set slack_allowed_users <내 user_id>` | Slack 에서 `/stoner-link` → 답장에 보이는 `stoner channel link slack <코드> [--server <주소>]` 를 그대로 실행 |
| 사람 간 메시지 | — | `stoner send "…" --to user:<Slack ID|이메일|이름>` (표시 이름은 바꿀 수 있어 ID·이메일 권장, 미리보기에 실제 ID 표시). 기본 전체 허용, 받는 쪽이 blacklist·whitelist 로 고를 수 있음 (`stoner top` 설정 또는 `stoner channel peers slack`). 보낼 때·받을 때 Slack DM 버튼으로 확인 |

봇 DM 과 채널 @멘션을 받고, 요청 하나가 Slack 스레드 하나가 되며 처리 상태는 반응으로 보임 (👀 → ✍ → 👍). relay 는 link 가 listen 상시 실행까지 등록함 (끄기 `stoner install-listen --uninstall`). app 모드는 `stoner listen --channel slack` (상시 실행은 `stoner install-listen --channel slack`). 받은 일은 dispatcher 세션이 나눠 주는데, 띄우는 명령(`dispatcher_command`)은 relay link 가 지금 쓰는 터미널 도구(cmux·herdr·tmux·Orca·Ghostty·Terminal.app, 겹치면 가장 안쪽)를 감지해 자동 저장하거나 `stoner setup` 이 설치된 도구 목록에서 고르게 함 ([ingress v1](spec/ingress-v1.md#dispatcher-기동)). 새 작업은 dispatcher 가 같은 도구로 새 작업 세션을 띄워 넘기고(`--to new`, 직접 쓴 명령이면 안 됨), 받는 세션에는 dispatcher 요약 옆에 사용자 원문이 함께 보임 ([사용자 요청 표시](spec/ingress-v1.md#사용자-요청-표시)). relay 띄우기: [src/stoner/relay/README.md](../src/stoner/relay/README.md) · 규격 [relay v1](spec/relay-v1.md)

dispatcher 고정 폴더·원칙 파일 ([ingress v1](spec/ingress-v1.md#dispatcher-기동)): 새 dispatcher 는 listen 이 띄우든, `stoner watchdog` 이 교체하든, `/dispatcher new` 로 띄우든 고정 폴더에서 stoner 기본 원칙([한국어](../src/stoner/dispatcher_principles.ko.md) · [English](../src/stoner/dispatcher_principles.en.md), `stoner role --principles` 로 출력)을 시작 안내문에 담고 뜨므로 따로 설정할 것이 없음. dispatcher 가 맡는 역할(받고·나눠 주고·확인받고·회신)의 정본이 이 기본 원칙임. 고정 폴더를 정하면 그 폴더에서 떠서 `CLAUDE.md`·메모리가 읽히고, 내 원칙 파일을 지정하면 기본 원칙 다음에 그 파일을 이어서 읽음 (어긋나면 내 파일이 우선). 내 원칙 파일 위치는 두 가지를 지킬 것:
- 그 폴더 안에 둠 (읽을 때 확인 창이 뜨지 않음)
- `~/.stoner` 아래는 피함 (guard 보호)

터미널에서 한 번 실행 (`config set` 은 에이전트 세션 안에서는 확인 창이 뜸):

```bash
mkdir -p ~/work/ops/.brief && $EDITOR ~/work/ops/.brief/DISPATCHER.md   # 기본 원칙(stoner role --principles)에 더할 것만 적음
grep -qx '.brief/' ~/work/ops/.git/info/exclude || echo '.brief/' >> ~/work/ops/.git/info/exclude   # 커밋에서 뺌
stoner config set dispatcher_cwd ~/work/ops
stoner config set dispatcher_principles .brief/DISPATCHER.md   # dispatcher_cwd 기준 상대 경로
```

그 폴더는 `claude` 로 한 번 열어 신뢰해 둘 것. 그러지 않으면 새 세션이 신뢰 확인 창에서 멈춤. 파일이나 폴더가 없어도 dispatcher 는 뜸 (작업 폴더에서, 또는 기본 원칙만으로). 대신 채널에 경고가 감. `stoner config set dispatcher_principles off` 면 원칙 없이 띄움. 내 시스템 사실(서버·한도·계정)은 원칙 파일이 아니라 그 폴더의 `CLAUDE.md` 에 둠.

Telegram 봇 토큰이 샜다고 의심되면 (listen 이 "다른 곳에서 이 봇 토큰으로 받는 중" 을 알리면): BotFather 에서 `/revoke` → `security add-generic-password -U -s stoner.telegram -a bot -w` 로 새 토큰 저장 → `stoner listen --restart`. 키체인 토큰은 같은 macOS 사용자의 프로세스가 읽을 수 있음 ([ingress v1](spec/ingress-v1.md#telegram))

listen 이 도는 동안 세션에 간 메시지를 그 세션이 못 가져가면 두 번 깨워 보고, 그래도 안 되면 채널로 이유를 알림 ([watchdog v1](spec/watchdog-v1.md)). Claude 세션이 권한 확인 창·질문에서 멈추면 Telegram·Slack 에서 버튼·답장으로 원격 답변 가능 ([remote-answer v1](spec/remote-answer-v1.md), 끄기 `stoner config set remote_answer off`). Slack 은 앱 설정에서 Interactivity 를 켜야 함. Codex 에서 stoner hook 을 신뢰하면(`/hooks`), stoner 가 띄운 Codex 작업 세션은 기본으로 설정된 Telegram 또는 Slack 1:1 대화에 승인 대기 상태를 알림. 요청 내용과 승인 여부는 Codex 화면에서 확인함. `/pending` 으로 대기 여부를 볼 수 있음. 이 경로의 원격 승인 버튼은 작업 세션 샌드박스에서 stoner 데이터 폴더 쓰기를 차단할 수 있게 된 뒤 별도 설계로 다룸. 자리 비움(`/away on`, Slack 은 `stoner config set remote_away on`)이면 Claude 확인 창은 바로 보내고, Codex 는 위험·잘린 것만 거부하고 나머지는 Codex 확인 창에 둠 (작업 세션이 stoner DB 에 쓸 수 있는 동안은 채널 답을 Codex 결정으로 쓰지 않음). dispatcher 가 살아 있으면 그 밖의 권한 확인·질문과 급하지 않은 알림은 dispatcher 가 먼저 받아 요약해 전하고, 버튼은 그 글 아래에 stoner 가 붙임 (승인은 사용자가 버튼으로만, 끄기 `stoner config set remote_via_dispatcher off`).

token 같은 낱말 때문에만 가려지던 확인은 그 세션 자신의 worktree 안 파일 편집이면 일반 버튼을 담음. `[이 세션 30분 같은 종류 허용]` 버튼은 같은 이유로 지금은 꺼 둠: 버튼을 달지 않고, 남은 허용 행도 PreToolUse·Codex PermissionRequest 어디서도 쓰지 않음 ([remote-answer v1](spec/remote-answer-v1.md#승인-저장소-신뢰-storeapprovals_trusted), 남은 것은 `/grant clear` 로 끔)

버튼과 남의 요청에 대한 보안: [보안](security.ko.md). 요청이 listen·dispatcher·작업 세션을 거치는 흐름: [아키텍처](architecture.ko.md#42-telegramslack-으로-온-요청).

## dispatcher 역할

📮 우체국 접수창구처럼, dispatcher 는 채널로 보낸 말을 받아 맞는 작업 세션에 맡기고 결과를 모아 알려 주는 세션 하나.

- 사용자가 채널로 보낸 말은 `from external:<채널>` 머리줄로 옴. `[전달된 메시지` 로 시작하면 다른 사람이 쓴 글이라 참고 정보로만 다룸
- 직접 작업하지 않고 나눠 줌: 새 일은 새 작업 세션(`--to new`)에, 이어지는 일은 그 일을 하던 세션에
- 결과는 같은 스레드로 회신(`stoner send --reply`). 다른 세션의 답장·질문·알림도 요약해서 전함
- 삭제·push·merge·티켓 변경·비용·외부 발행은 실행 전에 채널로 확인받음
- 채널 글 끝 서명은 기울임체 `▸ 📮 <세션 ID 앞 8자> · #<메시지 ID>`
- dispatcher 는 하나뿐. 멈추면 `stoner watchdog` 이 교체를 제안함

정확한 안내문은 `src/stoner/ingress.py` 의 `dispatcher_prompt()` (요지: [ingress v1](spec/ingress-v1.md#dispatcher-안내문-요지)). 사용자 원칙 파일로 덧붙일 수 있음 (위의 dispatcher 홈 폴더와 원칙).

## Telegram에서 Codex App Server 승인

설치된 Codex CLI(0.172.0에서 확인)와 운영자만 토큰을 아는 전용 Telegram 봇을 사용합니다. 먼저 그 봇의 개인 채팅을 열고, 프로젝트 디렉터리의 신뢰할 수 있는 터미널에서 Codex 턴을 하나 시작합니다.

```sh
stoner codex-telegram --telegram-user <본인의-숫자-user-id> '이 변경 검토해줘'
```

화면에 표시되지 않는 입력창에 봇 토큰을 넣고 프로세스를 켜 둡니다. 봇마다 프로세스 하나만 실행하고, 기존 Stoner listener는 별도 봇을 사용합니다. 기존 Codex 샌드박스와 사용자 승인 정책을 따릅니다.

같은 디렉터리에서 지원되는 로컬 셸 명령의 승인이 필요하면, 봇이 전체 명령과 **Allow once**(이번만 허용)와 요청에 따라 **Decline**(거절) 또는 **Cancel**(취소)을 표시합니다. 버튼을 누르면 두 버튼이 사라지고 결정 전달 상태가 표시됩니다. 이후 Codex가 보고한 실행 결과가 같은 카드에 표시됩니다. 카드는 2분 뒤 만료됩니다. 추가 권한, 네트워크, 파일 변경 등 안전하게 보여 줄 수 없는 승인 요청은 거절합니다. Telegram이나 App Server 연결이 끊기면 턴을 종료합니다. 이미 열려 있는 일반 터미널 세션은 기존 확인 창을 사용합니다.

Codex CLI 0.172.0에서 `stoner codex-telegram --plan --telegram-user <본인의-숫자-user-id> '선택지를 물어봐'`로 Plan 모드 턴을 시작할 수 있습니다. Telegram에서는 응답을 기다리는 질문 한 개의 두세 가지 선택지에 답할 수 있습니다. 자유 입력은 대화형 Codex에서 사용합니다. 비밀 입력이나 여러 질문처럼 지원하지 않는 질문이 오거나 카드가 만료되거나 전달되지 않으면 답변 없이 해당 턴을 종료합니다. 프롬프트를 검토한 뒤 대화형 Codex에서 새 턴을 시작하세요.

두 턴을 처리하는 전용 워커를 명시적으로 시작하려면 `--follow-up '두 번째 작업 실행'`과 `--worker-receipt /작업폴더/밖/worker.jsonl`을 함께 지정합니다. 첫 턴이 끝나고 거절되거나 답하지 않은 승인이 없을 때만 같은 App Server 스레드에서 후속을 시작합니다. 새 기록 경로를 지정하세요. 이 비공개 파일에는 전송·완료·카드 게시 기록이 남습니다. 원래 프롬프트는 별도로 보관하세요. 워커가 이전 기록을 읽거나 작업을 자동 재실행하는 일은 없으며, 운영자가 관리하는 디렉터리에서 기록을 확인해 후속을 결정합니다.

신뢰할 수 있는 터미널에서 `--shared-listen`을 추가하면 Stoner Telegram 수신 프로세스에서 App Server 워커 하나를 시작합니다. 기존 Stoner 봇 토큰과 설정된 비공개 대화의 사용자 ID를 사용하세요. 같은 봇을 수신하는 다른 listener는 먼저 종료해야 합니다. 워커가 끝나도 listener는 dispatcher 메시지를 계속 처리합니다. 승인 콜백은 해당 워커의 메모리에만 전달되며 워커 연결이 끊기면 무효화됩니다. 일반 모드로 돌아가려면 기존 방식으로 listener를 다시 시작하세요.
