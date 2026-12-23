# stoner 둘러보기

[English](tour.md) · **한국어**

모든 화면은 가상의 예시 데이터(`scripts/demo_data.py`)로 찍었음. 실제 회사·사람 정보는 들어 있지 않음. 화면마다 쓰는 명령은 [사용법](../README.ko.md#사용법), 밑에서 일어나는 일은 [아키텍처](architecture.ko.md).

## 1. 현황 — 무슨 일이 어디서 진행 중인지

`stoner top` 의 세션 탭: 살아 있는 세션과 각 세션이 작업 중인 worktree
![top 세션](images/top-sessions.png)

**할 일**에서 `◆ #이름`은 목표 담당 세션을 뜻합니다. **세션** 탭은 목표별로 **◆ 목표 담당**과 **↳ 워커**를 묶고 핵심 결과 달성 수와 기한을 보여 줍니다. 담당 세션 상세에서 목표 이름을 선택하고 Enter를 누르면 핵심 결과를 하나씩 볼 수 있습니다. 담당 세션이 꺼진 목표는 **담당 미접속**, 담당자를 지정하지 않은 목표는 **미배정**으로 표시합니다.

![목표별 담당 세션, 워커와 핵심 결과](images/top-goal-sessions.png)

웹에서는 **할 일** 옆의 **목표**를 누르고 `#목표이름`을 검색하세요. **목표 담당** 필터로 담당자만 볼 수 있습니다.

![웹에서 목표별로 묶인 세션](images/web-ui/goal-sessions.png)

작업 탭: 티켓마다 Jira 상태·정리 판정·PR. 활성 세션이 있는 작업은 ◖ 표시
![top 작업](images/top-work.png)

작업 상세: 그 티켓에서 일한 세션과 worktree, PR, 메모, 이벤트
![top 작업 상세](images/top-work-detail.png)

세션 상세: 세션이 만든 PR, 남긴 메모, 주고받은 메시지
![top 세션 상세](images/top-session-detail.png)

`stoner status`: 같은 현황을 터미널·에이전트용 글로
![stoner status](images/cli-status.png)

## 2. 소통 — 세션 사이 메시지와 메모

메시지 탭: handoff·답장과 전달 상태
![top 메시지](images/top-messages.png)

메모 탭과 메모 남기기 (`n`): 첫 줄이 제목, 여러 줄·커서 이동
![top 메모](images/top-memos.png)
![메모 남기기](images/top-memo-new.png)

밖에서: Telegram·Slack 은 `stoner listen` 으로 ([채널](channels.ko.md)), 다른 사람의 stoner 는 [agentnet](agentnet.ko.md) 으로.

## 3. 정리 — 끝난 worktree 치우기

`stoner clean --ai`는 summarizer가 설정되어 있으면 미리보기에 AI 추천을 추가함. 설정이 없으면 기본 미리보기를 보여 줌. `--apply`를 붙이면 정리 대상을 지움.
![stoner clean --ai](images/cli-clean.png)

## 4. 회고 — 한 주 동안 한 일

`stoner report weekly`: 요약, 요일별 활동, 진행 중·완료·해야 할 일
![report](images/report-work.png)

티켓 줄을 펼치면 한 일·완료·진행·할 것, PR, 세션, 커밋
![report 펼치기](images/report-expanded.png)

요일 막대로 그날만 보기 / 세션 화면 / 해야 할 일 (열린 메모 · 다음 할 일 · Jira 백로그)
![report 요일](images/report-day.png)
![report 세션](images/report-sessions.png)

더 길게 돌아보려면 `stoner report receipt --open`: 최근 30일을 영수증 모양으로 — 프롬프트·세션, 일한 날, 잔디밭, 시간대·요일 막대, PR·티켓, `--summarize` 면 집중한 일·어려웠던 일·배운 것.
![report 해야 할 일](images/report-todo.png)

색 팔레트는 만들 때마다 무작위 (기본 Sage 40%) — 예: Tokyo Night, White · Coral
![report Tokyo Night](images/report-pal-tokyonight.png)
![report White Coral](images/report-pal-whitecoral.png)

## 설정

언어 · TUI 스타일 · 색상 팔레트 · 레포별 운영 브랜치
![top 설정](images/top-settings.png)
