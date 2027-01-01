# 무응답 세션 감시 v1 (watchdog)

세션에 보낸 깨울 메시지를 그 세션이 못 가져가면 다시 깨워 보고, 그래도 안 되면 사용자에게 알린다.
`stoner listen` 관리 흐름(3초 주기)에서 돈다. 코드: `src/stoner/watchdog.py`.

## 왜 못 깨어나나

쉬는 Claude 세션을 깨우는 수단은 Stop hook 의 rewake 대기자(`stoner-wait`) 하나다.
대기자는 hook 시간 제한 때문에 7일 뒤 끝나고, 다음 턴이 와야 다시 뜬다. 그래서 7일 넘게 쉰 세션은 메시지가 와도 아무도 못 깨운다.
7일은 Claude Code 상한(hook timeout 을 `setTimeout` ms 로 넘김 → 2³¹−1 ms, 약 24.8일. 넘으면 1 ms 로 바뀌어 대기자가 바로 죽음) 안에서 고른 값이다 (이전 8시간).
`cmux agent message` 도 받는 쪽 hook 이 돌아야 읽히므로 쉬는 세션에서는 대기열에 머문다.

v1 전에는 대기자가 시간이 다 돼 끝날 때 `waiter_token` 을 안 지워서, 그런 세션도 "대기 중" 으로 보였다.
이제는 끝날 때 지우고, 끝나는 시각(`agent_session.waiter_until`)을 남긴다 (프로세스가 강제로 죽어 못 지워도 만료를 알 수 있게).

## 대상

- 세션 주소(`session:<id>`)로 간 깨울 메시지: `priority=wake` 이거나 `handoff`·`reply`, 만료 전, 24시간 안, 자기가 보낸 것 아님
- 그 세션 앞으로 전달 기록(`delivery`)이 없음
- 지금 dispatcher 역할 세션은 뺌 (dispatcher 관리 흐름이 따로 재촉·알림)
- 다른 세션으로 이어진(`continued_in`) 옛 세션은 뺌

## 판정

세션의 cmux 탭은 프로세스 tty 로 찾고, 맞는 tty 가 없으면 tty 가 비어 있는 탭을 프로세스 환경의 `CMUX_SURFACE_ID` 로 찾는다. 이 값은 그 탭 안의 tmux 등에서 뜬 다른 세션도 물려받으므로, 조상 프로세스를 거슬러 같은 tty 가 cmux 앱까지 바로 이어질 때만 쓴다(남의 탭에 글을 넣지 않게). stoner 가 `cmux new-workspace --command` 로 띄운 탭은 cmux 목록에 tty 가 없다.

| 상태 | 기준 | 처리 |
|---|---|---|
| 바쁨 | 대기자 표시 없음 + 최근 hook 활동(`watchdog_busy_sec`, 기본 60초) 또는 화면에 `esc to interrupt` | 판정 안 함. 다음 hook(도구 사용·턴 끝)에서 받음. **도는 도구 하나가 끝나기 전에는 넣을 방법이 없음** — 5분짜리 명령이면 최대 5분 늦음 |
| 바쁨 (화면을 못 읽는 Claude) | 턴이 열려 있고(`last_prompt_at > turn_ended_at`) 최근 hook 활동이 `lane_stuck_sec`(기본 10분) 안 | 판정 안 함. 그 뒤에도 '쉬는 중' 이라고 하지 않고 `턴이 끝났다는 기록 없음` 으로 알림 (긴 작업인지 Esc 로 멈췄는지 구분 못 함) |
| Codex 승인 대기 | `PermissionRequest` 에서 기록한 `session_wait` 가 열려 있고, 화면이 작업 중(`esc to interrupt`)이면서 확인 창 문구가 없는 경우가 아님 (화면을 못 읽으면 기록만 봄) | 자동 입력을 건너뛰고, 오래된 미전달 메시지 또는 미착수 handoff 에 `/pending` 안내 표시 |
| Claude 확인 창 대기 | 대기자가 없고 `session_wait`(reason `permission`·`question`)가 열려 있으며 그 뒤 턴이 끝나지 않았고, 화면 맨 아래에 확인 창(`remote.dialog_shown`)이나 질문 창(`remote.question_shown`)이 보임 (화면을 못 읽으면 기록만 봄) | 깨우지 않고, 오래된 미전달 메시지에 `확인 창 대기 — 답하면 전달 (hook-inject)` 안내 표시. 창이 안 보이면 다른 상태로 판정 |
| Codex 작업 중 (확인 창 없음) | 위 `session_wait` 는 열려 있지만 화면이 작업 중이고 확인 창 문구가 없음. 승인한 긴 명령이 도는 동안 `PostToolUse` 전까지 기록이 남는 경우 | 자동 입력을 건너뛰고, `작업 중 — 다음 도구 호출 때 받음` 안내 표시 |
| 대기자 있음 | `waiter_token` 있고 `waiter_until` 이 미래 | 보통 3초 안에 가져감. 5초 넘으면 아래 흐름 |
| 대기자 없음 | 쉬는데 대기자 표시가 없거나 만료 | 아래 흐름 |
| 종료 | 프로세스 없음 | cmux 탭을 알면 재워진 탭 살리기 한 번, 아니면 바로 알림 |

## 흐름 (세션마다)

1. 가장 오래된 메시지가 `watchdog_wake_sec`(기본 5초) 지남 → 깨우기 1회
2. 다시 `watchdog_wake_sec` 지남 → 깨우기 2회
3. 다시 `watchdog_alert_sec`(기본 10초) 지남 → 알림 (세션마다 한 번)
   - 살아 있는 Claude 세션이고 dispatcher 가 있으면(받는 세션이 dispatcher 자신이 아니면) 알리기 전에 dispatcher 에게 "앱 세션 메시지로 깨워 달라" event(`priority=wake`, 세션 ID 포함)를 한 번 보내고 `watchdog_app_wake_sec`(기본 300초) 더 기다림. 그래도 안 가져가면 알림, '시도' 에 `dispatcher 에 앱 깨우기 요청` 이 붙음 (#285: stoner 는 세션이 Claude 데스크톱 앱 안에 있는지 모르지만 dispatcher 는 앱 기능으로 깨울 수 있음)
4. 그 세션이 메시지를 가져가면 기록을 지우고, 알렸던 경우 "✅ 가져감" 알림

깨어남 신호는 전달 기록이 생기는 것(대기자·hook 주입) 또는 hook 활동(→ 바쁨으로 판정)이다. 둘 다 1~3초 안에 남는다.

## 깨우기

본문은 넣지 않는다. 고정 문구(`[stoner 알림 — 사용자가 직접 입력한 것 아님] 새 메시지 N건 도착. stoner inbox …`)만 쓴다.

0. Stop hook이 쉬는 중으로 기록한 Codex 워커의 직접 주소 메시지는 조건이 맞으면 감시기가 깨움. `wake_terminal`이 켜져 있고, cmux가 빈 에이전트 입력창을 보고하며, 현재 세션 PID와 저장 PID, 프로세스 소유자·foreground 그룹 및 cmux tty가 모두 맞아야 `cmux paste --submit`으로 고정 문구를 보냄. 상태 조회 실패나 대상 변경 시 자동 입력이 불가하다고 알림. 초안과 확인창이 있으면 시도 횟수 차감 없이 다음 회차에 다시 확인함. 제출 결과를 확인할 수 없으면 같은 메시지를 다시 붙이지 않고 사용자에게 알림. 이 경로의 전달 기록은 다음 hook이 메시지를 가져갈 때 남음. 이 경로 밖에서는 기존 Codex 큐를 사용하며, 큐 명령 성공은 큐 접수를 뜻함.

   앞선 붙여넣기나 제출이 미확인인 동안 새로 도착한 메시지는 계속 대기합니다. 감시기는 새 메시지 ID와 보류 이유를 알리며 같은 탭에 다시 입력하지 않습니다.

   **알려진 한계.** Stoner는 `surface.input_state`를 두 번 확인하고 어느 조회든 실패하면 입력을 생략합니다. 두 조회가 성공한 직후 cmux CLI 자체의 최종 조회만 일시적으로 실패하면, cmux의 `send`와 `paste`는 조회 오류에도 쓰기를 진행할 수 있습니다. [cmux CLI 상태 확인](https://github.com/manaflow-ai/cmux/blob/12023d89feb5425c766ba05e8d8e4cfc176e3991/CLI/CMUXCLI%2BPaste.swift#L297-L328)

   cmux는 붙여넣기 후 Enter를 보내기까지 약 150ms를 기다리고 surface 객체와 세대를 확인합니다. 이 구간에 입력창이나 확인창이 바뀌었는지는 재확인하지 않습니다. 입력 상태 응답에는 초안 본문이 없어 별도 Enter 명령을 보내기 전 Stoner가 붙인 글인지 확인할 수 없습니다. [cmux 입력 상태 계약](https://github.com/manaflow-ai/cmux/blob/12023d89feb5425c766ba05e8d8e4cfc176e3991/docs/cli-contract.md#draft-guard) · [cmux 제출 구현](https://github.com/manaflow-ai/cmux/blob/12023d89feb5425c766ba05e8d8e4cfc176e3991/Sources/TerminalController.swift#L15822-L15860)
1. 살아 있는 세션은 프로세스 tty(`ps -o tty=`)와 `cmux tree` 의 surface tty 를 맞춰 탭을 찾음. 같은 tty 가 여럿이면 세션 제목으로 고르고, 그래도 하나가 아니면 건너뜀. hook 이 기록한 surface 는 물려받은 값일 수 있어(herdr 안 세션 등) 알림·화면 읽기에 쓰지 않고, 기록이 비었을 때만 찾은 값으로 채움
2. 탭을 찾으면 `cmux agent message` (Codex 등은 이걸로 읽음, Claude 는 다음 hook 까지 대기열)
3. `wake_terminal` 이 켜져 있으면(기본 켜짐) 입력창에 같은 문구를 넣고 보냄
   - cmux: Codex는 0번의 확인 절차를 거칩니다. 다른 엔진은 `cmux paste --surface <id> --submit`을 사용하며, cmux는 초안과 질문·권한 확인 창을 감지하면 거절합니다.
   - herdr: idle pane 에만 `herdr agent prompt`. cmux 탭이 없는 Codex에서도 큐 실패 시 herdr 또는 Orca의 기존 대체 경로를 사용합니다.
   - 사용자가 그 탭에 직접 친 것과 같아서 쉬는 Claude 도 새 턴을 시작한다. 7일 넘게 쉰 세션을 깨우는 유일한 수단
4. 프로세스가 없고 surface 가 cmux 에 남아 있으면 `cmux agent-hibernation wake <surface>`

깨우기는 메시지를 전달 처리하지 않는다. 세션이 깨어나 hook 으로 받으면 끝난다.

## 알림

한 회차의 알림은 한 메시지로 묶어 listen 이 붙은 채널(Telegram·Slack)에 보낸다. 대화는 첫 메시지의 `reply_to` 를 거슬러 찾고, 없으면 기본 대화.
메시지를 보낸 쪽이 세션이면 그 세션에도 `event` 로 같은 내용을 보낸다 (깨우지 않음 — 채널 알림과 겹치지 않게).

```
⚠️ 세션 무응답: <제목> (<id 8자리>)
메시지 N건 (#id …) <경과>째 안 가져감
이유: 세션 종료됨 | 턴이 끝났다는 기록 없음 — 긴 작업 중이거나 Esc 로 멈춤 | 쉬는 중이고 자동으로 못 깨움 — 그 탭에 아무 글이나 입력하면 받음 (마지막 활동 X 전) | 깨울 대기자가 있는데 안 가져감 | 쉬는 중, 알림을 안 읽음
시도: cmux 탭 찾음, cmux 알림, …
할 수 있는 것: …
```

## 안 뜬 작업 세션 다시 띄우기 (`launchcheck.py`)

띄우는 명령이 성공해도 탭 안에서 아무것도 돌지 않거나 직후에 herdr 서버가 죽으면, 세션은 없는데 일은 맡긴 것으로 남는다. herdr 에 띄운 작업 세션(`spawned_work.launcher`)만 cmux 로 한 번 다시 띄운다. 다른 도구는 대상이 아니다.

- 확인은 실행 파일로 한다. 실행 파일의 첫 줄이 자기 이름을 `<파일>.<pid>` 로 바꾸고, 바꾸는 데 성공한 쪽만 에이전트를 시작한다(`exec` 라 pid 가 같음). 파일이 그대로면 시작 안 함, 그 pid 가 살아 있으면 시작함, 없으면 시작한 뒤 끝난 것이다
- 시작한 뒤 끝난 것은 시작한 지 30초(`QUICK_SEC`) 안에 본 것만 바로 다시 띄운다. 더 지난 것은 hook 기록 없이 일을 했을 수 있어 다시 띄우지 않고 dispatcher 를 깨워 한 일이 있는지 확인하게 한다. 재배정으로 띄운 세션이면 그 시도를 끝내지 않고 기동 창이 지나기를 기다린다
- 다시 띄우기 전에 실행 파일의 이름을 바꾼다. 늦게 뜬 첫 탭은 파일이 없어 시작하지 못하고, 첫 탭이 먼저 시작했으면 이름 바꾸기가 실패해 다시 띄우지 않는다. 세션 ID·handoff·배정은 그대로다
- 프로세스가 살아 있으면(시작 창에서 멈춤 등) 건드리지 않는다 → 아래 `unstarted.py` 가 알린다
- 시점: herdr 가 꺼져 있거나 탭을 만들지 못했으면 바로, 실행 파일이 그대로면 `watchdog_launch_sec` 뒤. 세션마다 한 번만 (`watchdog` 표의 `relaunch`)
- cmux 로도 안 뜨면 실행 파일을 치우고 dispatcher 를 깨워 두 까닭과 다시 넘기는 법을 알린다. 채널에도 한 번 알린다. 재배정으로 띄운 세션이면 그 시도를 끝내 다음 시도를 잡는다

### 디스패처

디스패처도 herdr 에서 안 뜨면 cmux 로 한 번 다시 띄운다(`relaunch_dispatcher`, listen 의 `ingress.manage`). 둘이 되지 않는 것이 먼저다.

- herdr 가 꺼진 것을 띄우기 전에 알면 처음부터 cmux 로 띄운다. 아직 시작한 것이 없어 겹치지 않는다
- 띄운 뒤에는 첫 탭이 돌고 있지 않은 것이 확실할 때만(실행 파일이 그대로거나, 시작한 지 30초 안에 끝남) 같은 세션 ID 로 다시 띄운다. 역할은 그대로 하나다. 확실하지 않으면 그대로 기다린다
- 새 세션 ID 로 띄울 때는 앞서 띄운 실행 파일을 치워 늦게 시작하지 못하게 한다
- 옛 디스패처가 herdr 탭에 있었고 launchd 가 herdr 서버를 다시 켜도록 등록돼 있으면 60초 동안 새로 띄우지 않는다(자동 교체 포함). 사용자가 누른 `/dispatcher new` 는 기다리지 않는다. 그 뒤 옛 디스패처가 되살아나려 해도 역할이 넘어갔으면 `stoner resume-tab` 이 거절한다

### herdr 서버가 다시 켜질 때 (`herdr_resume.py`)

실행 파일은 자기가 도는 herdr 탭을 끝에 적는다. 세션이 등록되면 listen 이 그 탭에 `stoner resume-tab <세션 ID>` 를 재개 명령으로 맡기고(`herdr pane report-agent-session`) 실행 파일을 지운다. herdr 가 아직 에이전트를 못 알아보면 10분까지 다시 해 본다.

- herdr 에는 세션 ID 만 맡기고 옵션은 재개할 때 정한다. 권한 확인 생략은 `spawned_work.options` 에 생략으로 남았고 지금도 그 폴더가 승인돼 있고 보호 표시가 없을 때만 붙인다. 기록이 깨졌거나 없으면 기본 옵션과 권한 확인으로 연다
- Codex 는 대화에 저장된 승인 정책을 재개 때 이어받는다(0.180.0 소스 `persisted_resume_settings.rs`). 생략하지 않을 때는 `--ask-for-approval on-request --sandbox workspace-write` 를 명시한다. 데몬이 쥔 대화는 턴이 돌거나 다른 화면이 붙어 있으면 명시한 값을 무시하므로(`thread_processor.rs`) 되살리지 않고 알린다
- 되살리는 프로세스는 `watchdog` 표(`herdr-resume`)에 pid 와 시작 시각을 적어 차례를 갖는다. `exec` 라 에이전트와 같은 프로세스여서, 살아 있는 동안 다른 탭은 같은 세션을 열지 못한다
- 옛 프로세스나 앞서 되살린 프로세스가 끝나는 중이면 10초까지 기다린다. pid 는 시작 시각까지 같아야 같은 프로세스로 본다. 기다리는 사이에 역할·닫힘·폴더 승인이 바뀔 수 있으므로, 열려 있지 않은 것을 본 뒤 다시 검사해 그대로일 때만 연다
- 맡은 일이 모두 끝난 세션, 다른 화면이나 stoner 가 띄우지 않은 Codex 데몬이 연 대화는 되살리지 않는다. 까닭과 이어서 여는 명령을 dispatcher 에 알린다. 대화가 다른 곳에 열려 있으면 까닭만 알린다. 권한 생략이 되살아날 수 있는 Codex 대화면 확인하는 정책을 넣은 명령을 적는다
- 디스패처·goal 역할을 맡은 세션은 맡은 일이 끝났어도 되살린다
- 에이전트의 셸에서 부르면 거절한다
- 승인된 폴더 안에서 DB 를 직접 고치면 생략으로 되살릴 수 있다. 폴더 승인 기록도 같은 DB 라 새 작업 세션을 띄울 때와 같은 한계다

## 시작하지 못한 작업 세션 (`unstarted.py`)

Claude 가 시작 창(새 MCP 서버 고르기, 폴더 신뢰 등)에 멈추면 hook 이 아직 돌지 않아 세션 기록이 없다. 위 판정은 세션 기록이 있어야 하므로 이런 세션을 보지 못한다.

cmux에서 새로 띄운 Codex 작업 탭에는 기동 ID 앞 8자리를 붙인다. 일치하는 탭이 하나이고 화면 끝의 `Trust this folder?` 창에 번호가 있는 `Trust and continue`와 `Open restricted` 선택지, 선택 커서가 보일 때만 기동 예약을 연장한다. 화면을 읽은 뒤에도 현재 배정과 담당을 다시 확인한다. 재배정용 탭은 기존 배정과 승인도 유효해야 등록 기한을 연장한다. 최초 안내는 한 번만 보내고 탭 이름과 선택 방법만 적는다. 화면 내용은 보내지 않는다.

- 대상: stoner 가 띄웠고(`spawned_work`, 24시간 안) 맡은 handoff 가 열려 있는데 첫 입력(`last_prompt_at`)도 끝난 턴(`turn_ended_at`)도 없는 세션. Codex 는 기동 예약(`launch_expires_at`)이 끝난 뒤부터
- 프로세스는 명령 인자 `--session-id` 로 찾고, 그 탭의 화면 끝 8줄을 비밀값을 가려 알림에 붙인다. 창 문구로 찾지 않으므로 새 시작 창도 잡는다. 화면이 작업 중이면 알리지 않고 1분 뒤 다시 본다. Codex 는 명령 인자에 세션 ID 가 없어 프로세스를 찾지 못하므로, 없다고 하지 않고 탭을 직접 확인하라고 알린다
- 세션마다 한 번 채널과 일을 넘긴 세션에 알린다. 키는 넣지 않는다: MCP 서버를 켤지·폴더를 믿을지는 사용자가 정한다
- `stoner close --stale` 끝에도 `시작 못 함` 으로 보이고, `stoner log --msg` 는 받는 세션을 `띄웠지만 아직 시작 안 함` 으로 적는다

## 받고 미착수 (stall)

handoff 가 전달됐는데 `watchdog_stall_sec`(기본 1800초) 넘게 확인(`stoner ack`)·그 세션의 답(`reply_to`)·상태 변경이 없으면 메시지마다 한 번 알린다. 0 이면 끔.

## 자기 자신에게 간 메시지 (#233)

보낸 세션 자신의 주소로 간 깨울 메시지(`handoff`·`reply`·`priority=wake`)는 자기 메시지라 전달하지 않으므로 위 '대상'에서 빠지고 배달 0건으로 남는다. 이런 메시지는 메시지마다 한 번(`kind=self-addressed`) 보낸 세션과 dispatcher 에 알린다. dispatcher 가 없거나 보낸 쪽이 dispatcher 면 채널로 알린다. (`send --reply` 는 자기 메시지에 답하면 원 메시지의 받는 곳으로 보내고, 그 받는 곳도 자기 자신이면 거절하므로 새로 생기지는 않음 — 다른 경로·옛 버전으로 생긴 것을 잡는 안전망)

## 설정

| 키 | 기본 | 뜻 |
|---|---|---|
| `watchdog_wake_sec` | 5 | 깨운 뒤 다시 확인하기까지 |
| `watchdog_alert_sec` | 10 | 두 번 깨운 뒤 알리기까지 |
| `watchdog_stall_sec` | 1800 | 받고 미착수 알림 (0 = 끔) |
| `watchdog_busy_sec` | 60 | 최근 hook 활동을 바쁨으로 볼 범위 |
| `watchdog_launch_sec` | 30 | herdr 에 띄운 작업 세션·디스패처가 이만큼 지나도 시작하지 않았으면 cmux 로 한 번 다시 띄움 (0 이면 이 확인을 끔) |
| `watchdog_unstarted_sec` | 180 | 띄운 작업 세션이 첫 지시를 받지 못한 채 이만큼 지나면 알림 (0 이면 끔) |
| `watchdog_app_wake_sec` | 300 | 살아 있는 Claude 세션: dispatcher 에게 앱으로 깨워 달라고 한 뒤 알리기까지 (0 = 부탁 없이 바로 알림) |
| `wake_terminal` | 켜짐 | 입력창에 고정 문구 입력. 설정이 없거나 비었으면 켜짐, `off` 로 직접 끈 값은 유지 |

## 저장

```sql
CREATE TABLE watchdog (
    kind TEXT NOT NULL,   -- wake: ref=세션 / stall·self-addressed: ref=메시지
    ref TEXT NOT NULL,
    since REAL NOT NULL,  -- 가장 오래된 메시지 시각 (stall: 전달 시각)
    attempts INTEGER NOT NULL DEFAULT 0,
    attempt_at REAL,
    alerted_at REAL,
    tried TEXT,           -- 해 본 깨우기 수단
    PRIMARY KEY (kind, ref)
);
-- agent_session.waiter_until REAL: 대기자가 끝나는 시각
```

listen 이 재시작해도 이어서 본다. 48시간 지난 기록은 지운다.

## 범위 밖 (v1)

- 알림에 화면 마지막 줄 첨부 (화면이 외부로 나가는 문제로 보류)
- Telegram 에서 바로 재시작·재배정 명령 (지금은 dispatcher 에게 말로 요청)

## 확인 창 멈춤 알림 (promptwatch)

코드: `src/stoner/promptwatch.py`. 같은 감시 회차(`ingress.watch`)에서 돈다.

hook 길(`remote.py`: PermissionRequest·Notification → 채널 버튼)은 Notification 누락, 끝난 PreToolUse 기다림 기록에 묻힘, 터미널을 몰라 건너뜀, 버튼 만료 뒤 재알림 없음(위험 작업·dispatcher 자신의 창), 새 Claude 권한 창 형식 같은 이유로 빠질 수 있다. 그래서 따로 본다.

- 대상: 살아 있는 dispatcher · stoner 가 띄운 작업 세션(`spawned_work`) · 채널 일을 받은 세션(`remote.from_channel`). 자리 비움(`remote_away`)이면 전부
- 대기 시작: 열린 `session_wait`(reason `permission`·`question`)의 `since`. 대기 뒤 턴이 끝났으면 남은 기록으로 보고 무시. 기록이 없으면 턴이 열린 채 hook 활동이 60초 넘게 없는 세션의 화면 맨 아래 15줄에 확인 창(`remote.dialog_shown`: 예전 Claude 문구 · 새 Claude 단축키 줄 `ctrl+x o once · ctrl+x d deny` · Codex 문구)이 보이면 마지막 활동 시각. 화면은 세션마다 60초에 한 번만 읽음. 이 감시는 채널 회신·승인 버튼을 보내는 스레드에서 돌므로 한 회차에 화면 읽기는 0.5초(`READ_BUDGET`)까지만 새로 시작하고, 남은 세션은 다음 회차에 봄. 읽는 순서는 미뤄진 시간에 가산을 더한 값이 큰 순: 디스패처와 확인 창이 떠 있다고 아는 세션은 600초(`WAITING_FIRST`), 마지막으로 읽은 뒤 움직였거나 처음 보는 세션은 300초(`MOVED_FIRST`). 가산이 정해져 있어 나머지 세션도 오래 미뤄지면 먼저 읽음. cmux 탭 목록은 회차마다 한 번만 읽음(못 읽었으면 다시). `listen --once` 는 다음 회차가 없어 끝까지 읽음
- `watchdog_prompt_sec`(기본 300초, 0 이면 끔) 넘으면 채널에 한 번 (`ingress.notify`, dispatcher 를 거치지 않음)
- 대기 하나에 알림 하나: `watchdog` 표 `kind=prompt-wait`(ref=세션, since=대기 시작). 대기가 풀리거나 다른 대기로 바뀌면 지움
- 그 대기를 이미 채널 글로 올렸으면(`remote_ask.sent_at`) 따로 안 보냄. dispatcher 자신의 창은 예외로 늘 알리되, stoner watchdog(failover)이 그 사건을 이미 알렸으면 안 보냄. failover 가 돌고 있으면(마지막 회차가 `LEASE_SEC` 안) dispatcher 창은 `failover_dialog_sec` + 180초 뒤에만 봄 — 교체 버튼이 달린 failover 알림이 먼저 가고, 그걸 못 본 창만 여기서 알림
- hook 기록은 PostToolUse 에만 풀려서 터미널에서 허용한 뒤 도구가 오래 돌면 계속 열려 있음 → 알릴 때가 됐는데 화면이 작업 중(`esc to interrupt`, 확인 창 없음)이면 대기로 보지 않음
- 화면으로만 본 대기는 세션이 그대로 조용한 동안 새로 읽은 화면에서 3번 연달아 안 보여야 풀린 것으로 봄 (한 번 읽기 실패로 같은 창을 다시 알리지 않게)
- `remote.dialog_shown`: 새 Claude 단축키 줄(`ctrl+x y this session|always · ctrl+x o once · ctrl+x d deny`, 끝에 `· Learn more` 가 붙기도)은 화면 맨 끝이거나(줄바꿈돼도), 그 아래가 가로줄로 시작하는 입력창(`─` 줄 · `❯` · `─` 줄)과 상태줄 3줄 이하뿐일 때만 창 (v2.1.353 auto mode 거부 카드 실측). 그 밖의 글·맨 입력 줄만 뒤에 있으면 지난 창. 예전 Claude·Codex 창 문구는 그 아래에 보기 줄(`1. …`)이 있고 입력창(`❯`·`>`·`? for shortcuts`)이 없어야 창 (끝난 답변 속 'Would you like …?'·번호 목록 오탐 방지). 작업 중 표시는 창보다 아래에 있을 때만 작업 중 — 창 위의 병렬 도구 스피너는 창을 가리지 않음. 대소문자는 가리지 않음. failover 자동 거부(Esc)와 lanes 대기 탭 판정(`stoner-wait`)도 이 판정을 씀 (허용 키 입력은 새 형식에서 확인 전이라 그대로)
- 새 단축키 줄 카드(`remote.card_shown`)는 턴이 끝난 뒤(Stop)에도 떠 있음 (12-20 실측) → Stop 뒤 조용한 세션도 화면을 읽어 카드면 대기로 봄 (예전 형식 창은 Stop 뒤면 남은 글). 자동 거부는 카드면 `ctrl+x d`(cmux 만) 뒤 `DENY_SETTLE` 초 뒤 화면을 다시 읽어 카드가 사라졌을 때만 거부함으로 침 (빈 화면 = 읽기 실패는 미확인. 카드가 남았고 입력창에 'd' 만 늘었으면 backspace 로 지움)
- failover: 창 기록 뒤 활동 시각이 올랐어도 그 창의 대기가 안 풀렸으면 '확인 창' 으로 알리지만, 버튼 없는 교체(`failover_dialog_replace_sec`)의 근거로는 쓰지 않음
