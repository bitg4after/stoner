# 역할과 목표의 적극도 / Role and goal autonomy

일반 역할은 보통, 목표 오케스트레이터는 높음으로 시작한다. 목표별 설정이 역할 기본값보다 우선한다.
담당 세션이 있는 역할과 열린 목표에 적용한다. 목표 태그만 붙은 워커는 오케스트레이터가 아니다.
목표 담당자가 보낸 진행 중인 직접 handoff는 최대 보통까지 전파한다. 워커에게 별도 역할이 있으면 그 역할이 우선한다.

| 종류 | 예 | 낮음 low | 보통 normal | 높음 high |
|---|---|---|---|---|
| 되돌릴 수 있는 작업 진행 | 워커 기동·엔진 선택·리뷰 반영 | 물음 | 스스로 | 스스로 |
| 방향 선택 | 추천안 분명한 A/B·다음 단계·우선순위 | 물음 | 물음 | 결정→기록→알림 |
| 범위·자원 | 조사 트랙 추가·일정·실험 범위 | 물음 | 물음 | 기록·알림 후 이의 없으면 기본 30분 뒤 진행 (비용 드는 경우 제외) |

**항상 사용자 명시 승인이 필요하다.** 주문·비용 지출·계좌, merge·삭제·강제 push·release, 외부 게시·제출,
Jira 변경, 기본 브랜치 push, 승인 범위 없는 작업 브랜치 push·PR, 키·설정 변경, 서버 재시작·clear-halt·accept-exposure에는 이의 대기 규칙을 적용하지 않는다.
적극도는 권한을 부여하지 않는다. 정책 표와 승인 목록은 코드에서 고정한다. 실제 도구 사용은 기존 승인 절차를 따른다.
30분 대기와 알림은 에이전트가 수행한다.

```sh
stoner role show dispatcher
stoner role set dispatcher --autonomy normal
stoner role set goal-orchestrator --autonomy high --report-hours 3
stoner goal set demo --autonomy low
stoner goal show demo
stoner decision add --goal demo "A부터 검증" --why "의존성이 적음" --undo "B로 복귀"
stoner decision list --goal demo
```

dispatcher 자신의 적극도와 보고 간격은 사용자가 터미널에서만 바꿀 수 있다. 그 밖의 설정은 사용자 확인 후 터미널이나 dispatcher에서 바꾼다.
세션 시작 시 같은 정책의 반복 주입은 생략하되 compact·clear·resume 뒤에는 다시 주입한다. 설정이 바뀌면 담당 세션에 알리고, 진행 중인 인계로 상속받은 워커에게도 자기 정책이 달라지면 알린다. 인계와 수신함에서는 정책을 다시 볼 수 있다.
결정 목록은 최신 50건까지 표시한다. 에이전트는 담당 역할에만 기록하고 해당 역할의 이전 담당자가 남긴 기록도 작성자와 함께 조회할 수 있다. 역할을 넘기는 명령과 분리해 실행한다.
MCP 전용 세션은 routine의 memo 작업에 kind=note, 제목 `[decision goal:demo] A부터 검증`,
본문에 이유와 복구 방법을 넣는다. dispatcher의 제목은 `[decision dispatcher] 결정 내용`이다.
높음 역할을 감시기가 처음 확인한 시점부터 기본 3시간마다(1~24시간) 담당 세션에 보고를 요청한다.
담당자는 진행 요약과 직전 구간에 자신이 남긴 결정 건수를 dispatcher 또는 승인된 채널로 보낸다. 보통은 결과만 보고한다.
dispatcher 에게 보내는 요청에는 지난 보고 뒤 자동으로 닫은 작업 세션 탭의 제목과 다시 열기 명령도 싣는다. 다른 변화가 없어도 닫은 탭이 있으면 요청한다.

## English

Roles default to normal. Goal orchestrators default to high. A goal can override the level and reporting interval independently.
Use the commands above with an open goal. Policy changes preserve role ownership. Direct workers inherit the goal policy
up to normal during an active handoff unless they have their own role. Only the lead receives watchdog reminders. The lead is told when the policy changes, and so are inheriting workers when their own policy changes. Reminders count only decisions the lead wrote.

| Decision | Examples | Low | Normal | High |
|---|---|---|---|---|
| Reversible work | Launch workers, select engines, apply review feedback | Ask | Proceed | Proceed |
| Direction | Choose between approaches, order priorities | Ask | Ask | Decide, record and notify |
| Scope or resources | Add research, adjust schedule or experiments | Ask | Ask | Record and notify, then wait 30 minutes for objections (no spending) |

Always obtain explicit approval for orders, spending, account operations, merges, deletion, force pushes, releases,
Jira changes, default-branch pushes, work-branch pushes and PRs outside approved scope, external posts or submissions, key or settings changes, server restarts, clear-halt and accept-exposure.
No level grants permissions. Agents handle the objection window and notifications. The watchdog reminds high-level
owners to report progress and the decision count to the dispatcher or an approved channel every three hours by default.
The dispatcher request also lists the work session tabs closed since the last report with the command to reopen each one, and is sent for them even when nothing else changed.
Only the user at a terminal can change dispatcher policy. Active owners receive policy updates. Repeat starts suppress identical guidance except on compact, clear or resume.
Decision lists show up to 50 recent notes. Agents can record only for their own role and list that role’s entries across owner changes, with authors. MCP sessions can save the same record with routine memo, kind note,
title `[decision goal:demo] Choice` and a body explaining the rationale and rollback.
