# 작업 세션 상태 4가지와 탭 레인 v1 (lanes)

작업 세션을 **선택 대기 · 진행 중 · 유휴 · 완료** 네 상태로 나누고, cmux 탭을 상태별 workspace 에 모은다.
코드: `src/stoner/lanes.py`, `waittab.py`(선택 대기 탭), `failover.run`(감시기 회차), `tasks.py`·`top.py`(표시).

## 왜

2026-12-01 에 `stoner-work` 하나에 탭이 31개까지 쌓였다. 끝난 Q&A, 사용자가 직접 연 탭, 질문으로 끝나 자동 닫기에서 빠진 탭이 한데 섞였다.
게다가 `stoner-wait` 로 옮긴 탭은 답한 뒤 **원래 자리(stoner-work)** 로 돌아가서 다시 섞였다 (`waittab._cmux_back` 이 옮기기 전 workspace 로만 되돌림).
탭 위치로는 지금 일하는 중인지, 끝났는지, 다음 지시를 기다리는지 알 수 없었다.

## 목표 오케스트레이터

열린 목표의 `role:goal:<name>` 담당자는 진행·유휴·완료 상태가 바뀌어도 `stoner-goal`에 두고 탭에 상태 표시와 `#목표명`, 세션 ID 앞 8자리를 표시한다.

확인된 dispatcher는 작업 루트 안에서 `send --kind handoff --to new --goal-orchestrator demo` (MCP send의 `goal_orchestrator`)로 담당자를 기동한다.
기동과 같은 트랜잭션에서 목표 태그를 붙이고 `session_role`에 `goal:demo`를 등록한다. 기존 담당자의 종료 또는 기동 실패가 확인되면 재등록할 수 있다.
기동 중이거나 생존 여부가 불확실하면 기존 담당자를 유지한다.
이미 떠 있는 세션으로 바꿀 때는 `send --kind handoff --to session:<id> --goal-orchestrator demo`를 쓴다. dispatcher가 세션을 직접 지정했으므로 기존 담당자의 생존 여부와 관계없이 교체한다.
받는 세션이 살아 있지 않거나 다른 목표의 담당자면 거절한다. 역할 등록 없이 첫 인계 제목으로 판정되던 담당자도 함께 대체하고, 종료 기록이 없는 옛 담당자에게는 깨우지 않는 알림을 남긴다.
담당자를 등록하거나 자동 failover로 역할이 옮겨가면 다른 세션 앞으로 남은 그 목표의 미배달 정기 보고 요청을 만료시킨다. 새 담당자는 자기 주기로 새로 받는다.
터미널이나 확인된 현재 dispatcher는 `stoner role unset goal:demo`로 등록을 해제할 수 있다. 세션 자체는 종료하지 않는다.
목표 이름을 바꾸면 역할 이름도 바꾸고 목표를 닫으면 역할을 해제한다. 자동 failover는 역할을 준 인계(없으면 최초 인계)를 넘겨받은 세션이 기동을 확인한 시점에 역할을 옮긴다.
`goals.orchestrator_goal(conn, sid)`는 열린 목표 이름 또는 `None`을 반환한다.
역할 등록 전의 세션은 최초 handoff 제목 또는 첫 줄(예: `goal demo 오케스트레이터`)과 태그가 가리키는 열린 목표가 하나일 때만 같은 방식으로 배치한다.
같은 태그를 받은 하위 워커는 평소대로 이동한다. 이 판정으로 권한을 부여하지 않는다.
선택 대기가 우선이며 답한 뒤에도 담당자면 목표 레인으로 돌아간다. 개인 workspace와 dispatcher는 그대로 둔다.

## 상태

| 상태 | 코드 | 판단 근거 | cmux workspace |
|---|---|---|---|
| 선택 대기 | `wait` | 소유한 할 일이 `waiting-user`, 권한·질문 창(`session_wait` 열림 또는 Claude 턴 중 화면 하단에 확인 창 — `remote.dialog_shown`: 맨 끝의 `ctrl+x y this session · ctrl+x o once · ctrl+x d deny` 또는 보기 줄이 달린 예전 Claude·Codex 창) 또는 턴이 질문으로 끝난 글(`reason=ask-text`)·handoff 회신(`reason=ask-reply`) | `stoner-wait` |
| 진행 중 | `running` | 턴 진행 중: `last_prompt_at > turn_ended_at` | `stoner-running` |
| 완료 | `done` | 턴 끝 + 넘겨받은 handoff 가 모두 completed·failed·declined, 또는 맡은 일이 다른 세션으로 넘어감 (넘겨짐) | `stoner-idle`, 탭 이름 앞 `✓ ` (completed 가 없으면 `✗ `, 넘겨짐은 `↪ `) |
| 유휴 | `idle` | 그 밖. handoff 없이 직접 연 세션은 완료를 몰라서 늘 유휴 | `stoner-idle` |

- 겹치면 위가 이김. 권한 창은 턴 안에서 뜨므로 선택 대기가 진행 중보다 위
- 완료 보고 뒤 사용자가 그 탭에 다시 지시하면 진행 중 → 턴이 끝나면 다시 완료 (handoff 상태는 그대로라)
- 완료 탭은 마지막 활동 또는 완료 ACK 시각 중 늦은 때부터 `work_close_sec`(기본 1800초) 뒤에 자동 종료를 검토한다 (`tabs.close_done`). 닫은 세션은 dispatcher 정기 보고에서 알리고, 정기 보고를 받는 dispatcher 가 없으면 채널로 바로 알린다. 알리기 전에 사용자가 다시 연 세션은 뺀다.
- 닫기를 막는 작성 PR 의 상태는 `stoner sync` 를 기다리지 않고 직접 확인한다 (`tabs.check_prs`, `gh pr view`). `stoner close --stale` 과 웹에서 탭 하나를 닫을 때는 그 자리에서, 감시기는 회차마다 PR 하나씩, 같은 PR 은 한 시간에 한 번. 14일 넘게 조용하거나 끝난 세션의 PR 은 감시기가 묻지 않는다. 이유는 `열려 있음`·`gh 로 읽지 못함`·`아직 확인하지 않음` 으로 나눠 보여 준다. 웹의 끝난 탭 목록은 감시기가 남긴 기록만 본다.
- 할 일표에서 세션이 맡은 요청이 진행·리뷰·응답 대기 중이면 탭을 유지한다. 그 세션이 등록한 실행 요청이 승인 대기·실행 중이어도 유지한다. 탭을 닫기 직전에도 새 배정이 없는지 확인한다. PR 생성 기록(`session_pr`)의 상태가 열려 있거나 확인되지 않으면 탭을 유지하고, 이 PR들은 일반 동기화 조회 기간을 넘겨도 확인한다. 캐시가 `CLOSED`이면 다시 열렸는지 GitHub에 확인하고, 그 몇 초 사이에 온 일·입력이 없는지 검사를 처음부터 다시 한 뒤 자동으로 닫는다. `MERGED`는 캐시로 판정한다.
- 대화의 PR 링크·태그와 worktree 방문은 담당 배정의 근거에서 제외한다. 생성 기록이 빠진 PR의 후속 담당은 할 일표에 배정한다. 조회·결과 보고를 마친 워커는 기존 유휴·대기 조건을 충족하면 자동 종료될 수 있다.

### 턴 기록

- 시작: `UserPromptSubmit` → `agent_session.last_prompt_at` (전부터 있던 열). `--to new` 로 띄운 세션의 첫 프롬프트가 기록되기 전이면 `started_at`
- 끝: `Stop`·`SessionEnd` → `agent_session.turn_ended_at` (새 열). Python `hook.py`·Rust `hook.rs` 모두 같은 UPDATE 에서 씀 (추가 쿼리 없음)
- 수동으로 `waiting-user`를 지정한 시각(`manual_state_at`, 없으면 생성 시각) 뒤에 시작한 턴이 열려 있으면 그 할 일의 대기 표시는 무시함. 실제 권한·질문 창은 여전히 우선함.
- cmux 탭 이동·이름 변경 직전에는 잠금 밖에서 권한 창 하단을 다시 읽고, 잠금 안에서 턴 기록이 그대로인지 또는 대기 기록·할 일이 유효한지 확인함.
- 턴이 끝난 뒤(Stop)에도 새 단축키 줄 카드(auto mode 거부, `remote.card_shown`)가 화면에 떠 있으면 선택 대기 (12-20 실측: 카드는 Stop 뒤에 뜸). 끝난 턴 화면은 세션마다 `lanes.CARD_EVERY`(60초)에 한 번만 읽음
- Esc 로 끊거나 API 오류(`StopFailure`)로 끝나면 Stop 이 안 옴 → 턴이 열린 채 `lane_stuck_sec`(600초) 동안 hook 이 없고 화면에 `esc to interrupt` 가 없으면 끝난 턴으로 봄. 오래 도는 도구는 화면으로 진행 중 유지

### 질문으로 끝난 글 (`ask-text`)

- 감시기 회차가, 턴이 끝나고 `lane_idle_after_sec` 동안 새 턴이 없고 마지막 assistant 글이 `?`·`？`·`까요` 로 끝나거나 마지막 문단이 승인 요청('허용해 주면 진행'·'push 승인 필요'·'waiting for your approval' 등, `lanes.APPROVAL_ASK`)이면 `waittab.mark(reason="ask-text")` — 탭은 waittab 이 `stoner-wait` 로 옮김
- 레인이 관리하는 Claude 세션만 (Codex 는 대화 기록 형식이 달라 안 봄), 같은 턴에 한 번만 (그 턴 끝 뒤에 기록된 대기가 있으면 안 찍음)
- 대화 기록을 못 읽으면 안 물은 것으로 봄. 풀림은 다른 대기와 같음 (`UserPromptSubmit` 등)
- 할 일표 표시: `질문 글 대기`. 끄기: `lane_ask_text off`

### 탭 이름

레인이 관리하는 탭(레인 workspace·`stoner-wait` 안)은 감시기 회차마다 `lanes.tab_title` 로 이름을 맞춤:
`<상태 표시> <할 일 한 줄> · <세션 8자리>`. 같은 일을 재배정받은 세션이 여럿이어도 세션 8자리로 구별됨.

- 할 일 한 줄: 넘겨받은 handoff (열린 것 먼저, 그다음 최근)의 제목, 없으면 본문에서 지시 머리줄(`[dispatcher / 사용자 터미널 #… "…"]`)과 `문제:`·`할 일:` 같은 칸 이름을 뺀 첫 줄 (`ingress.work_title`, 40자). handoff 가 없으면 띄울 때 제목·세션 제목
- 상태 표시: `🔐 <무엇> 승인 · ` (권한 대기 — `git push` → `push 승인`, `gh pr create` → `PR 생성 승인`, merge·`gh api`·`rm`, 그 밖 Bash 는 첫 낱말(실행 파일 이름)만, 도구는 이름. 위험 분류(`remote_ask.danger`)가 있으면 `위험 작업 승인(<분류>)`, 비밀값이 섞인 명령은 `명령 승인` — 명령 원문은 탭 이름에 안 씀) · `❓ 질문 대기 · ` · `❓ 답 대기 · ` (질문 글·회신 질문) · `▶ ` 작업 중 · `⏸ ` 쉼 · `✓ ` 끝남 · `✗ ` 실패 · `↪ ` 넘겨짐
- 권한 대기의 '무엇'은 그 대기 뒤에 기록된 `remote_ask` (kind=permission) 의 명령·도구 이름

### 넘겨졌거나 끝난 세션의 질문은 대기 아님

맡은 일이 끝났거나(`completed`·`failed`) 넘겨진(`handed`) 세션의 질문 글(`ask-text`)·회신 질문(`ask-reply`)은 사용자가 답할 일이 아니라 선택 대기로 보지 않음:
`judge` 가 대기로 판단하지 않고, `ask_text`·`ask_replies` 가 새로 기록하지 않으며, 이미 열린 기록은 감시기 회차(`lanes.release_stale_ask`)가 풀어 탭을 상태 레인(`stoner-idle`, `↪ `/`✓ `)으로 되돌림. 권한·질문 창(`permission`·`question`)은 화면을 막고 있어 그대로 대기.

### 질문으로 끝난 handoff 회신 (`ask-reply`)

- 감시기 회차(`failover.run`, `lanes.reconcile` 앞)가 `lanes.ask_replies` 로: 받은 handoff(아직 안 끝남)에 그 세션이 보낸 마지막 회신이 `?`·`？`·`까요` 로 끝나거나 마지막 문단이 승인 요청이고, 그 회신이 마지막 턴 안에 있고, 턴이 끝난 뒤 `lane_idle_after_sec` 동안 새 턴이 없으면 `waittab.mark(reason="ask-reply")`
- 레인 설정(`lane_tabs`·`lane_ask_text`)과 상관없이 늘 함 (할 일표 상태 전환은 코어 기능). Claude·Codex 모두 (대화 기록이 아니라 stoner 메시지를 봄). dispatcher 는 뺌, 같은 턴에 한 번만
- 보통 새 턴이 시작되면(`UserPromptSubmit`) 풀림. Top **내 응답**에서 워커의 원 질문에 답하면 중복 전송을 막기 위해 우편함 저장과 함께 대기를 닫음. 이미 옮긴 탭은 다음 hook에서 `wait_tab` 복원 절차를 따름
- 할 일표 표시: `회신 질문 대기`

### 닫은 턴이 질문으로 끝남 (#236 ⑤)

- 감시기 회차가 `lanes.closed_with_question` 로: 세션이 handoff 를 `completed`·`failed` 로 닫은 턴(ACK 시각이 그 턴 안)이 끝나고 `lane_idle_after_sec` 동안 새 턴이 없는데, 대화 기록의 마지막 assistant 글이 질문으로 끝나면 그 handoff 를 보낸 세션(보통 dispatcher)에 `event` 로 알림: 세션 이름·handoff id·상태와 글 끝부분(400자, 비밀값 모양 가림). 회신에는 '완료' 만 적고 결정 요청은 터미널에만 남긴 경우를 잡음
- 닫은 세션은 대기로 보지 않으므로(`ask-text` 는 끝난 세션을 안 봄) 대기 표시·탭 옮기기는 하지 않고 알리기만. Claude 작업 세션만(대화 기록을 읽음), dispatcher 는 뺌, 그 턴에 한 번만(`watchdog` kind `closed-question`, since = 턴 끝). 레인 설정과 상관없이 늘 함

## 옮기기

| 언제 | 누가 | 무엇 |
|---|---|---|
| 권한·질문 창이 뜸 | hook (`waittab.mark`, async Notification) | 진행 중·유휴·목표 workspace 에서만 `stoner-wait` 로 |
| 답함 | hook (`waittab.clear`) | 원래 자리가 레인 workspace(`stoner-running`·`stoner-idle`·`stoner-goal`·옛 `stoner-work`)면 **원래 자리 대신 그때 상태의 레인으로** (턴이 열려 있으면 진행 중, 아니면 유휴·완료). 사용자 workspace 에서 온 탭은 예전처럼 원래 자리·순서로 |
| 진행 중 ↔ 유휴·완료, ✓ 표시, 질문 글 | 감시기 회차 (`lanes.reconcile`, launchd 60초, `failover.run` 의 `close_done` 앞) | 아래 타이머 |

출렁임 막기:

- 진행 중 → 유휴: 턴이 끝나고 `lane_idle_after_sec`(30초) 동안 새 턴이 없을 때. 회차가 60초라 실제로는 30~90초 뒤
- 유휴 → 진행 중: 턴이 `lane_running_after_sec`(10초) 넘게 이어질 때 — 짧은 한 턴은 안 옮김

### 대상

- cmux와 herdr의 자동 이동은 설정된 진행 중·유휴·목표·대기 workspace 안에서만 시작한다. 기본 이름은 `stoner-running`, `stoner-idle`, `stoner-goal`, `stoner-wait`이다.
- 감시기 자동 종료와 AI 정리도 이 네 workspace 안의 탭만 대상으로 삼는다. 종료 직전에 소속을 다시 확인하고 확인할 수 없으면 건너뛴다.
- 그 밖의 workspace 에서는 새 작업도 옮기지 않는다. 승인·질문 대기는 기록만 한다.
- `stoner-wait` 안 탭: 기다리는 동안은 waittab 이 맡음. 기다리는 게 아닌 탭(손으로 넣음·기다림이 풀렸는데 남음·되돌리기 포기)은 누가 옮겼든 상태 레인으로 꺼냄. 단 아래면 그대로 (다음 회차에 다시)
  - 대기가 열려 있거나 waittab 이 되돌리는 중 (`session_wait` 가 `waittab.PENDING_SQL` — 풀림 뒤 `restore_failures` 1~2). 되돌리기가 끝났거나(0) 포기한(3) 기록은 막지 않음
  - 화면에 확인 창·선택지가 있거나 비어 있음 (hook 이 놓친 대기), 원격 승인(`remote_ask`)이 남음
  - 유휴·완료로 보낼 탭인데 화면이 작업 중이거나, 턴이 끝나고 `lane_idle_after_sec` 이 안 지남 (질문 글 판단 전 — 꺼냈다가 바로 다시 들어오지 않게)
  - 탭 주인 세션을 확정 못 함 (tty·`cmux_surface` 불일치, 한 탭에 여러 세션), 끝난 세션
  - 옮기기 직전에 다시 확인해 상태가 바뀌었으면 그만둠. workspace 의 마지막 탭이면 빈 셸 탭을 먼저 더함
- 지금 디스패처, 사용자 workspace(`stoner-dispatcher` 포함)의 탭은 안 건드림 → 손으로 둘 탭은 여기에
- `session_lane(session_id, lane, at)`: 마지막으로 둔 상태 — 처음 자리 잡기·이름 표시를 한 번만 하려고 씀

### workspace 고정

- 회차마다 `stoner-running`·`stoner-wait`·`stoner-idle`·`stoner-goal` 이 없으면 `new-workspace --focus false` 로 만들고 `workspace-action pin` 으로 고정 (사이드바 순서가 안 바뀌게)
- 옛 `stoner-work` 이름은 그대로 둔다.
- 직접 만든 게 아닌 workspace(이름을 바꾼 것·작업 세션 틀이 만든 것)는 처음 고정할 때 빈 셸 탭을 하나 더함 → 마지막 작업 탭이 나가도 workspace 가 안 사라짐
- 레인을 켜면 빈 `stoner-wait` 도 닫지 않음 (cmux·herdr)
- 새 작업 세션은 `stoner-running` 에 열림 (`ingress.WORK_TEMPLATES["cmux"]` 의 `{workspace}` = `lanes.spawn_workspace`, 레인을 끄면 예전처럼 `stoner-work`)

## 판단층 (확장 자리)

상태 판단은 나중에 가벼운 plugin 이나 외부 프로그램으로 바꿀 수 있게 따로 떼어 둠.

```
신호 모으기 signals()  ──Signals(값만, JSON 가능)──▶  판단 JUDGE(Signals) → "wait"|"running"|"idle"|"done"
  DB·화면을 읽음                                       DB·터미널·시계를 안 봄 (기본: judge)
마지막 글 ──▶ 질문 판단 ASKS(글) → bool (기본: asks_question)
```

- 쓰는 쪽(탭 옮기기·waittab 되돌리기·할 일표·`stoner lanes`)은 모두 `lanes.lane_for` → `JUDGE` 를 거침 → 판단만 바꾸면 전부 따라감
- 판단기가 모르는 값을 내면 유휴로 봄 (탭이 엉뚱한 데로 안 가게). 옮기기·포커스·보고 있는 탭 보호는 판단층 밖에 있어서 판단기를 바꿔도 그대로
- `stoner lanes --json`: 관리하는 세션마다 `signals`·`state` — 다른 판단기를 만들거나 기본 판단과 견줄 때 씀
- 이번에 안 한 것: 설정으로 판단기를 고르는 로더 (예: `lane_judge = cmd:<프로그램>` 에 Signals JSON 을 stdin 으로 주고 상태 한 줄을 받음, 시간 넘김·오류면 기본 판단). 붙일 때 이 계약을 그대로 씀

`Signals` v3 (v3에서 `waiting-user`와 현재 레인 `wait` 추가. `SIGNALS_VERSION`, 필드·값을 바꾸면 올림. v2: `handoff` 에 `handed`):

| 필드 | 뜻 |
|---|---|
| `v` | 신호 버전 (3) |
| `now` | 판단 시각 (epoch 초, 이하 시각 모두 같음) |
| `wait_reason` | 열린 대기의 이유 `permission`·`question`·`ask-text`·`ask-reply`·`waiting-user`, 없으면 null |
| `turn_started_at` | 마지막 프롬프트 (띄운 작업 세션은 기록 전이면 세션 시작), 없으면 null |
| `turn_ended_at` | 마지막 Stop·SessionEnd, 없으면 null |
| `last_seen_at` | 마지막 hook |
| `handoff` | 넘겨받은 handoff: `open` · `completed`(모두 끝, 하나라도 completed) · `failed`(모두 실패·거절) · `handed`(맡은 할 일의 뒤 배정이 다른 세션이거나 대체됐고 지금 맡은 배정·상관없는 열린 handoff 가 없음, v2) · null(없음) |
| `current` | 지금 레인 `running`·`idle`·`done`·`wait`, 처음이거나 모르면 null (타이머 안 씀) |
| `screen_busy` | 턴이 열린 채 `stuck_sec` 넘게 조용할 때만 본 화면의 작업 중 표시, 그 밖 null |
| `idle_after_sec` · `running_after_sec` · `stuck_sec` | 설정값 |

## 터미널별

| 터미널 | 선택 대기 | 진행 중·유휴 | 완료 |
|---|---|---|---|
| cmux | `stoner-wait` 로 (전부터) | `move-surface --focus false` 로 레인 workspace 에 | `rename-tab` 으로 이름 앞 `✓ `/`✗ ` (다른 상태로 가면 뗌) |
| herdr | 전부터 pane move. 답하면 원래 workspace 가 레인이면 레인으로 | `pane move --new-tab --workspace … --no-focus` (없으면 `--new-workspace --label`). 분할된 탭·보고 있는 탭은 안 옮김. 고정은 안 함 | `pane rename` 으로 `✓ `/`✗ ` |
| Orca | 이름 앞 `⏳ ` (전부터) | 옮길 수 없음 → 진행 중이면 이름 앞 `▶ ` | `✓ `/`✗ ` |
| 그 밖 (tty) | 창 제목 `⏳ ` (전부터) | 진행 중이면 `▶ ` | `✓ `/`✗ ` |

- herdr·Orca·tty 는 cmux 밖에 있는 `spawned_work` 세션과 레인이 자리 잡은 세션만 봄

## 표시 이름

| 곳 | 전 | 후 |
|---|---|---|
| 할 일표 라벨 | 작업 중 · 사용자 응답 대기 · 끝남 · 최근 끝남 | **진행 중 · 내 답 필요 · 완료 · 최근 완료**, 보기 전용 **유휴** 추가 |
| 할 일 보기 상태 | 저장 상태 그대로 | `working` 인데 주인 세션 턴이 끝나고 조용하면 `idle` 로 보임 (일은 안 끝났는데 멈춘 세션). 턴 기록이 없는 세션은 그대로 |
| 묶음 순서 | 내 답 필요, 세션 끝남, 진행 중, … | 내 답 필요, 세션 끝남, **유휴**, 진행 중, 리뷰, 다른 세션 대기 |
| `stoner top` 배너 | 할 일 진행 n · 응답 대기 n | 할 일 진행 n · 내 답 필요 n · 유휴 n |
| `stoner lanes` (새) | - | 레인이 관리하는 살아 있는 세션의 상태 표 (`--json`: 판단층 입력과 결과) |

- 저장값(`working`·`waiting-user`·`done`)·handoff 상태·JSON 키는 그대로. `shown_state` 에 `idle` 값이 더해짐

## 설정 (`stoner config`)

| 키 | 기본 | 뜻 |
|---|---|---|
| `lane_tabs` | `on` | off 면 진행 중·유휴 옮기기·✓ 표시·질문 글 안 함, 답한 탭은 원래 자리로, 새 작업 세션은 `stoner-work` 에 |
| `lane_running_workspace` | `stoner-running` | 진행 중 탭 workspace |
| `lane_idle_workspace` | `stoner-idle` | 유휴·완료 탭 workspace |
| `wait_workspace` | `stoner-wait` | 그대로 |
| `lane_idle_after_sec` | `30` | 턴이 끝나고 이만큼 새 턴이 없으면 유휴로 |
| `lane_running_after_sec` | `10` | 유휴 탭의 턴이 이만큼 이어지면 진행 중으로 |
| `lane_stuck_sec` | `600` | 턴이 열린 채 hook 이 이만큼 없고 화면도 작업 중이 아니면 끝난 턴 |
| `lane_ask_text` | `on` | 질문으로 끝난 글을 선택 대기로 |
| `lane_move_max` | `8` | 한 회차에 옮기는 탭 최대 수 |

## 위험과 대책

| 위험 | 대책 |
|---|---|
| 입력 중인 탭이 옮겨짐 | 보고 있는 탭(선택된 workspace 의 선택된 탭)은 안 옮김 — 다음 회차에 |
| 포커스 뺏김 | 이동·workspace 만들기·셸 탭 더하기 모두 `--focus false` (테스트로 고정) |
| 보던 workspace 의 탭 목록이 한꺼번에 바뀜 | 선택된 workspace 에서는 한 회차에 하나만, 전체는 `lane_move_max` |
| hook 지연 | 턴 끝 기록은 기존 UPDATE 에 열 하나. 옮기기는 감시기에서만 (선택 대기는 전처럼 async hook) |
| hook 과 감시기가 같은 탭을 동시에 옮김 | 둘 다 `waittab.lock`. 감시기는 대기 중인 세션·waittab 이 되돌릴 탭을 건너뜀 |
| 질문 글 오판 | 다음 프롬프트에 풀림. `lane_ask_text off` |
| 직접 연 세션이 유휴에 쌓임 | 이번엔 표시만 (자동 닫기 안 함) |
| 감시기가 안 돎 | 선택 대기는 hook 이라 영향 없음, 다음 회차에 따라잡음. `stoner lanes` 로 확인 |

## 테스트

- `tests/test_lanes.py`: 상태 우선순위 표, Esc 로 끊긴 턴, 타이머, hook 의 턴 끝 기록, **답한 탭이 원래 자리(stoner-work·stoner-idle) 대신 진행 중 레인으로 감** (이 변경 전 코드에서 실패하는 재현 테스트), 사용자 workspace 탭은 원래 자리로, `lane_tabs off`, herdr, 옛 workspace 이름 바꾸기·고정·셸 탭·`--focus false`, 진행 중 → 완료(✓) → 다시 진행 중, 보고 있는 탭·사용자 workspace 건너뜀, 처음 자리 잡기 한 번, `lane_move_max`, 질문 글 한 턴 한 번·못 읽으면 안 찍음, 할 일표 유휴, `stoner-wait` 안 기다리지 않는 탭(완료·handoff 진행 중·손으로 넣은 직접 연 세션·다시 진행 중)을 상태 레인으로 꺼냄 (이 변경 전 코드에서 실패), 꺼내면 안 되는 탭(확인 창·선택지·작업 중 화면·원격 승인·주인 불명·디스패처·보고 있음·되돌리는 중)
- 판단층: `judge` 표 테스트 (DB 없이), Signals JSON 왕복, `JUDGE`·`ASKS` 교체, 모르는 결과는 유휴, 작업 중 표시는 오래 조용한 열린 턴에서만 판단
- `tests/test_native_compare.py`: Rust·Python hook 의 `turn_ended_at` 기록 비교
- 기존 `test_waittab.py` 의 원래 자리 되돌리기 테스트는 사용자 workspace(`내 작업`) 기준으로, 빈 대기 workspace 닫기는 `lane_tabs off` 로
