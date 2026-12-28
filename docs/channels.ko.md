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
| 사람 간 메시지 | — | `stoner send "…" --to user:<Slack ID\|이메일\|이름>` (표시 이름은 바꿀 수 있어 ID·이메일 권장, 미리보기에 실제 ID 표시). 기본 전체 허용, 받는 쪽이 blacklist·whitelist 로 고를 수 있음 (`stoner top` 설정 또는 `stoner channel peers slack`). 보낼 때·받을 때 Slack DM 버튼으로 확인 |

봇 DM 과 채널 @멘션을 받고, 요청 하나가 Slack 스레드 하나가 되며 처리 상태는 반응으로 보임 (👀 → ✍ → 👍). relay 는 link 가 listen 상시 실행까지 등록함 (끄기 `stoner install-listen --uninstall`). app 모드는 `stoner listen --channel slack` (상시 실행은 `stoner install-listen --channel slack`). 받은 일은 dispatcher 세션이 나눠 주는데, 띄우는 명령(`dispatcher_command`)은 relay link 가 지금 쓰는 터미널 도구(cmux·herdr·tmux·Orca·Ghostty·Terminal.app, 겹치면 가장 안쪽)를 감지해 자동 저장하거나 `stoner setup` 이 설치된 도구 목록에서 고르게 함 ([ingress v1](spec/ingress-v1.md#dispatcher-기동)). 새 작업은 dispatcher 가 같은 도구로 새 작업 세션을 띄워 넘기고(`--to new`, 직접 쓴 명령이면 안 됨), 받는 세션에는 dispatcher 요약 옆에 사용자 원문이 함께 보임 ([사용자 요청 표시](spec/ingress-v1.md#사용자-요청-표시)). relay 띄우기: [src/stoner/relay/README.md](../src/stoner/relay/README.md) · 규격 [relay v1](spec/relay-v1.md)

내 앱(또는 Telegram)과 relay 를 함께 쓸 수 있음: 나와의 대화는 내 앱, 다른 사람의 요청은 relay ([안내](guide/slack.ko.md#개인-앱과-relay-를-함께-쓰기)).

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

일반 작업의 엔진과 모델은 `stoner config set worker_engine claude` 또는 `codex`, `stoner config set worker_model opus`처럼 지정합니다. 가벼운 작업용 `worker_light_engine`과 `worker_light_model`에는 각각 `claude`와 `sonnet`, 또는 `codex`와 `gpt-6-luna`를 지정할 수 있습니다. `stoner send --kind handoff --to new --light "…"` 또는 MCP `send`의 `"light": true`로 가벼운 작업 설정을 선택합니다. 작업 폴더별로 권한 확인을 생략하려면 `worker_permission_bypass_dirs` 를 씁니다 ([보안 방식](security.ko.md#권한-확인-생략-작업-폴더)).

개별 handoff에서 CLI `--engine`과 `--model` 또는 MCP `engine`과 `model`을 명시하면 우선 적용합니다. 경량 엔진이 비어 있으면 일반 엔진을, 경량 모델이 비어 있고 엔진이 같으면 일반 모델을 사용합니다. 모델을 따로 정하지 않으면 Claude 작업 세션은 `opus`를 사용하고 Codex 작업 세션은 Codex 자체 설정을 따릅니다. 기동 보고에 **기본 설정 사용**이 표시되면 Codex가 실행 시 모델을 고릅니다. 설정은 `stoner config unset <키>`로 지웁니다.

작업 세션은 두 엔진 모두 기본 추론 강도 `medium`으로 시작하며, Codex가 모델을 고를 때도 같습니다. 개별 handoff에서 `--effort low|medium|high|xhigh`(MCP `effort`)로 다른 강도를 고를 수 있고, `worker_model_policy`가 고른 강도보다 우선합니다. 엔진이 지원하지 않는 강도는 기동 전에 거부하고, 기동 보고에 적용한 강도가 표시됩니다. 자동 재배정으로 다시 띄운 세션은 기본 모델과 강도로 돌아갑니다. 예: `stoner send --kind handoff --to new --model claude-opus-5-6 --effort xhigh "…"`. 지속 모드(Persistent)가 필요하면 해당 Codex 세션에서 직접 켜세요.

`stoner config set worker_model_policy auto` 이면 `--model` 을 명시하지 않은 새 작업 세션은 남은 사용량(`stoner usage`)에 따라 모델과 추론 강도를 고릅니다. 남은 양이 적고 초기화가 멀면 낮추고, 넉넉하고 초기화가 가까우면 올리며, `--light` 작업은 가벼운 단계를 씁니다. 기동 보고에 이유가 표시됩니다. 정책은 `xhigh` 를 고르지 않습니다. `suggest` 는 추천만 보여 줍니다. 규칙은 터미널 전용 키 `usage_down_rules`·`usage_up_rules`·`usage_down_on_pace`·`usage_light_left_pct` 입니다.

Codex 작업 세션에 `gpt-6.3-astra`를 지정할 수 있습니다. 새 모델이 Stoner 목록에 없으면 해당 엔진을 먼저 `codex`로 설정하세요. 올바른 형식의 미등록 모델 ID에는 경고가 표시되며 실제 사용 가능 여부는 제공자와 계정에 따릅니다. 모델 형식 오류와 알려진 다른 엔진의 모델은 기동 전에 거부합니다. 기존 허용 모델이나 설정에 없는 모델을 개별 요청에서 지정하려면 원본 채널 요청 첫 줄에 `모델: <ID>` 또는 `model: <ID>`가 있어야 합니다. 기본 Claude 모델의 전체 ID(`claude-opus-5-6`)는 `opus`와 같게 보아 이 줄이 없어도 됩니다.

### 폴더별 권한 확인 생략 (`worker_permission_bypass_dirs`)

`stoner send --to new` 로 띄우는 작업 세션은 작업 폴더가 이 목록 안(하위 폴더 포함)이면 권한 확인 없이 시작합니다. 기본은 빈 목록이라 모든 세션이 지금처럼 확인합니다. 기동할 때마다 지정하려면 `stoner config set worker_permission_mode explicit`를 사용합니다. 확인된 dispatcher는 승인된 폴더에서 `stoner send --kind handoff --to new:<cwd> --bypass "…"`로 그 워커의 권한 확인을 생략할 수 있습니다. 이 옵션은 작업 루트 내 보호 표시 없는 요청에 적용됩니다. 승인된 폴더에 자동으로 적용하려면 모드를 `auto`로 되돌립니다.

```
stoner config set worker_permission_bypass_dirs '["~/stoner", "~/stoner-wt"]'   # 쉼표로 나눠도 됨
```

- 목록 안: Claude 는 `--permission-mode bypassPermissions`, Codex 는 `--ask-for-approval never --sandbox workspace-write` 로 띄웁니다. Codex sandbox 는 그대로라 작업 폴더·`writable_roots` 밖 쓰기는 막히고, 막힌 명령은 확인 대신 실패합니다.
- 목록 밖(다른 저장소·서버 작업 등)과 dispatcher 는 지금과 같습니다. failover 로 다시 띄우는 세션도 같은 폴더 기준을 따릅니다.
- 폴더는 심볼릭 링크와 `..` 를 풀어 실제 경로로 비교합니다. `~/stoner-wt2` 는 `~/stoner-wt` 안이 아닙니다. 상대 경로와 홈 폴더·그 상위 폴더(`/`, `/Users` 등)는 받지 않습니다.
- 값은 에이전트 표지 없는 터미널에서 화면의 숫자를 따라 쳐야 승인되고(`stoner config approve worker_permission_bypass_dirs`), 승인 전이나 값이 바뀐 뒤에는 쓰지 않습니다. 작업 세션이 값을 넓혀 스스로 권한 생략을 얻을 수 없게 하기 위함입니다. `stoner top` 설정 화면과 웹 대시보드 설정에서도 고칠 수 있으며 승인은 같은 터미널 절차입니다.

stoner guard hook 은 권한 생략 세션에서도 그대로 돕니다. stoner 데이터·설정 보호 확인창은 0.2.9 에서 빠졌고, 평소 Claude Code 확인 창이 막던 것 중 "PR 까지" 를 넘는 것 — 비밀값 읽기, 작업 폴더 밖 쓰기·삭제, 에이전트 설정(`~/.claude`·`~/.codex`·셸 rc) 쓰기, merge·릴리스, 기본 브랜치 push·강제 push — 은 guard 가 거부합니다 ([보안 방식](security.ko.md#권한-확인-생략-작업-폴더)). 다른 사람의 요청을 받은 세션의 제한도 그대로입니다.

위험과 범위: 목록 안 폴더에서는 파일 수정, 셸 명령, 작업 브랜치 push, PR 생성 같은 일반 작업이 확인 없이 진행됩니다. 그 저장소를 "PR 까지 자율" 로 맡겨도 되는 폴더만 넣으세요. merge·main push·릴리스는 Claude 세션에서는 guard 가 막고, Codex 세션에서는 작업 지시·리뷰·branch protection 으로 지켜야 합니다. Claude Code 설정의 `permissions.deny` 규칙은 권한 생략 모드에서도 적용되므로 꼭 막을 명령은 거기에 두세요. Claude Code 가 권한 생략 모드를 처음 쓸 때 경고 확인을 물을 수 있으니 컴퓨터에서 한 번 수락해 두세요.

정확한 안내문은 `src/stoner/ingress.py` 의 `dispatcher_prompt()` (요지: [ingress v1](spec/ingress-v1.md#dispatcher-안내문-요지)). 사용자 원칙 파일로 덧붙일 수 있음 (위의 dispatcher 홈 폴더와 원칙).

Stoner가 표시한 `dispatcher 작업 배정` 머리줄은 검증된 handoff를 뜻합니다. 워커 failover가 자동으로 넘긴 배정에도 표시됩니다. Codex 워커는 MCP `inbox`로 확인하고 `ack`로 수락한 턴에 바로 착수합니다. handoff에 회신한 뒤 완료로 표시합니다. 채널·터미널 원문 인용은 작업 맥락을 제공하며, 보호된 작업은 신뢰할 수 있는 채널에서 사용자에게 확인합니다.

답장에는 배정 표시가 붙지 않습니다. dispatcher가 완료된 일의 handoff나 워커의 직접 회신에 `--reply`로 답하면 발신자에게만 안내가 표시됩니다. 받는 쪽이 답장을 지시로 보지 않을 수 있으니 추가 작업은 새 handoff로 보내세요.

`waiting-user`와 `waiting-session` 상태에서는 배정 기한이 멈춥니다. 대기가 풀리면 같은 배정에 새 기한을 줍니다. 자동 재배정이 켜져 있으면 48시간 넘게 기다렸어도 새 기한이 만료될 때 담당을 한 번 깨웁니다. 48시간 넘게 활동이 없던 담당의 종료를 확인하면 종료 사실만 알립니다. 자동 재배정 승인 전에 끝난 일은 정리 목록에만 남습니다.

새 Codex 워커가 **Trust this folder?** 창에서 멈추면 알림에 적힌 cmux 탭에서 폴더를 확인하세요. 신뢰할 때만 **Trust and continue**를 고르고 Enter를 누르세요. Stoner는 해당 창을 식별하는 동안 기동 예약을 유지하고 선택지를 대신 누르지 않습니다.

감시기는 cmux에서 쉬는 Codex 워커의 프로세스와 빈 에이전트 입력창을 확인한 뒤 고정 안내를 제출할 수 있습니다. 작성 중인 입력이나 권한 확인 창이 있으면 기다립니다. 큐 접수와 cmux 제출, hook의 메시지 수신, 워커의 handoff 수락은 각각 따로 확인합니다. 자세한 조건은 [watchdog v1](spec/watchdog-v1.md)을 참고하세요.

## Telegram에서 Codex App Server 승인

설치된 Codex CLI(0.172.0에서 확인)와 운영자만 토큰을 아는 전용 Telegram 봇을 사용합니다. 먼저 그 봇의 개인 채팅을 열고 **Start**를 누릅니다. 프로젝트 디렉터리의 신뢰할 수 있는 터미널에서 Codex 턴을 하나 시작합니다. Stoner는 Codex를 시작하기 전에 숫자 Telegram 사용자 ID로 대화를 확인합니다.

```sh
stoner codex-telegram --telegram-user <본인의-숫자-user-id> '이 변경 검토해줘'
```

화면에 표시되지 않는 입력창에 봇 토큰을 넣고 프로세스를 켜 둡니다. 봇마다 프로세스 하나만 실행하고, 기존 Stoner listener는 별도 봇을 사용합니다. 기존 Codex 샌드박스와 사용자 승인 정책을 따릅니다.

같은 디렉터리에서 지원되는 로컬 셸 명령의 승인이 필요하면, 봇이 전체 명령과 **Allow once**(이번만 허용)와 요청에 따라 **Decline**(거절) 또는 **Cancel**(취소)을 표시합니다. 버튼을 누르면 두 버튼이 사라지고 결정 전달 상태가 표시됩니다. 이후 Codex가 보고한 실행 결과가 같은 카드에 표시됩니다. 카드는 2분 뒤 만료됩니다. 추가 권한, 네트워크, 파일 변경 등 안전하게 보여 줄 수 없는 승인 요청은 거절합니다. Telegram이나 App Server 연결이 끊기면 턴을 종료합니다. 이미 열려 있는 일반 터미널 세션은 기존 확인 창을 사용합니다.

Codex CLI 0.172.0에서 `stoner codex-telegram --plan --telegram-user <본인의-숫자-user-id> '선택지를 물어봐'`로 Plan 모드 턴을 시작할 수 있습니다. Telegram에서는 응답을 기다리는 질문 한 개의 두세 가지 선택지에 답할 수 있습니다. 자유 입력은 대화형 Codex에서 사용합니다. 비밀 입력이나 여러 질문처럼 지원하지 않는 질문이 오거나 카드가 만료되거나 전달되지 않으면 답변 없이 해당 턴을 종료합니다. 프롬프트를 검토한 뒤 대화형 Codex에서 새 턴을 시작하세요.

Codex Telegram 승인 원장은 `stoner approval`로 확인합니다. 이 턴의 결정은 Telegram 카드에서 내립니다.

## cmux 탭의 Codex 위험 확인창 올리기

작업 탭의 안전한 Codex 확인창은 지금처럼 dispatcher 가 처리합니다. 실제 홈·DB 변경, 삭제, push, 외부 게시, 설치처럼 위험한 명령 확인창이고 사용자가 컴퓨터 앞에 없으면, dispatcher 가 그 확인창 하나만 사용자에게 올릴 수 있습니다.

```bash
stoner remote escalate --surface <cmux-surface-uuid> --reason "main 강제 push"
```

Stoner 는 그 탭 화면에서 Codex `Would you like to run the following command?` 확인창을 읽고, Codex `PermissionRequest` hook 이 그 세션에 기록한 대기 중 명령과 맞춰 봅니다 (Codex 에서 stoner hook 을 신뢰해야 함). 줄바꿈으로 생긴 공백만 무시하고 같은 명령일 때만 올리며, 기록이 없거나 다르면 거절합니다. 그 hook 명령 원문과 확인창 본문 해시를 기록합니다. listen 이 명령 원문과 1회용 `/run` 코드(버튼을 켜 두었으면 **실행**·**거부** 버튼도)를 Claude 위험 확인과 같은 사용자 승인 전용 대화로 보냅니다 ([user-run v1](spec/user-run-v1.md)). 일반 대화에는 내용을 가린 알림만 갑니다. 에이전트가 쓴 `Reason:` 줄은 보이지 않고, dispatcher 의 `--reason` 만 dispatcher 메모로 보입니다.

- 허용·거부는 사용자의 코드·버튼으로만 합니다. dispatcher 는 올리기만 하고 승인할 수 없습니다. 명령은 dispatcher 세션이 아닌 호출을 거절하고, 다른 길로 DB 에 쓴 기록도 믿지 않습니다 (다음 항목).
- 올리기 전과 키를 넣기 직전에 listen 이 같은 탭을 다시 읽습니다. 확인창 본문 해시와 명령이 올린 것과 같고, hook 기록이 아직 열린 요청이며, 그 세션이 아직 그 탭에서 돌 때만 키를 넣습니다. 그래서 화면보다 긴 명령은 올릴 수 없습니다. 다르면 stale 로 닫고 아무 키도 넣지 않습니다.
- 허용은 선택이 '한 번 허용'(`Yes, proceed`)에 있을 때만 Enter 를 누릅니다. 거부는 Esc(`No, and tell Codex what to do differently`)입니다.
- 코드는 1회용이고 원격 답 TTL 이 지나면 만료되며, 승인 전용 대화의 승인 사용자 입력만 받습니다. 같은 확인창은 한 번만 올라갑니다.
- 비밀값 모양·숨은 문자가 있는 명령, 파일 편집 확인창, 그 밖의 확인창은 올리지 않습니다. 명령 본문에 확인창 머리글이나 번호 보기(`1. …`) 모양 줄이 있어도 올리지 않습니다. 그런 줄로 명령 일부를 가리거나 선택을 속일 수 있기 때문입니다. 보기는 화면 맨 아래 블록이어야 하고 `Yes, proceed` 로 시작해 `No, …` 보기로 끝나야 합니다. 이런 확인창은 컴퓨터에서 답하세요.
