# Dispatcher inbox 감시 설계 (#353, #354)

## 실행과 설정

기존 listen 장기 실행 시 전용 스레드 하나에서 주기적으로 조회. 수신 루프·watchdog 지연 방지. 별도 데몬은 설치·감시가 더 필요하고 sync만 사용하면 작업 폴더 밖의 리뷰 요청과 개인 DM 누락. 웹훅은 외부 서버·권한이 필요해 우선 로컬 조회 선택.

listen 프로세스의 환경 변수 예시 (변경 후 재시작)

- STONER_WATCH 미지정 시 local 기본 켜짐. 매 회차 아래 사용 기록을 확인해 외부 감시 자동 추가
- STONER_WATCH=local 로 외부 자동 추가 끄기. 빈 값 또는 off 로 전체 끄기. local,pr,jira,slack 중 쉼표로 지정한 항목만 감시
- STONER_WATCH_REPOS=owner/repo,owner/other 로 PR 범위 제한
- STONER_WATCH_SECONDS=300 (최소 60초), STONER_WATCH_BATCH=10 (한 묶음 최대 20건)
- #354의 개인 앱·회사 relay 선택은 전송 경로 설정. 어느 쪽도 개인 데이터 조회 동의로 간주하지 않음

## 외부 감시 자동 추가 조건

- PR — gh 설치 및 sync에 열린 PR이나 최근 30일 내 갱신된 PR이 있는 GitHub 저장소. 저장소별 한 번씩 조회. STONER_WATCH_REPOS 지정 시 해당 범위만 허용
- Jira — acli 설치 및 Jira 상태가 확인된 열린 작업 단위가 있을 때
- Slack — 로컬 키체인에 stoner.slack.user 등록 시. 봇·relay 사용만으로는 켜지지 않음
- 해당 조건을 만족하는 동안 조회. 첫 조회 성공 시 dispatcher에 소스별 한 줄 알림. 재시작 후에도 기존 기준선이 있으면 알림 생략. 로그인·토큰·설정 변경 없음

## 흐름과 소음 제어

1. 소스별로 마지막 성공 상태를 읽고 쓰기 잠금 밖에서 조회
2. 첫 PR·Jira 목록은 기준선으로만 저장. 내부 불일치는 처음부터 알림. Slack은 켠 뒤 새 글만 대상
3. 바뀐 항목만 묶어 mailbox의 event로 role:dispatcher에 전달. 상태 저장과 발송은 같은 SQLite 트랜잭션. 재시작 후에도 중복 방지
4. 실패 시 기존 상태 보존, 소스와 오류 유형만 로그에 남기고 간격을 늘려 가며 재시도 (최대 1시간). 다른 소스 계속 처리
5. 본문·명령·토큰 수집 최소화. 식별자와 상태만 전달. 자동 작업 배정·할 일 종료·메모 수정 없음

## 범위와 권한

- local — 열린 할 일 담당 세션 종료, sync에 병합 기록이 있는 세션 PR과 대기 작업, 30일 이상 미갱신 메모 확인. 같은 세션의 다른 PR일 수 있어 확인 후보로만 표시
- pr — 기존 gh 로그인으로 내 PR 및 리뷰 요청 조회. 목록에서 빠진 PR은 개별 조회로 병합·종료 확인. 그 조회가 실패한 PR만 다음 회차로 미루고 나머지 변경은 전달. 리뷰·CI 실패·충돌 상태 비교
- jira — 기존 acli 로그인으로 현재 담당한 열린 티켓 상태 조회. 목록에서 빠진 티켓이 있을 때만 완료된 티켓을 한 번 더 조회해 마지막 상태 확인. 미사용 시 호출 없음
- slack — #353의 개인 앱 사용자 토큰(xoxp)만 로컬에서 사용. 봇 토큰·relay로 대체 금지. [검색](https://docs.slack.dev/reference/methods/search.messages/)에 search:read, [스레드 조회](https://docs.slack.dev/reference/methods/conversations.replies/)에 대화 유형별 channels:history, groups:history, im:history, mpim:history 필요. [워크스페이스 앱 승인 정책](https://slack.com/help/articles/202035138-Add-apps-to-your-Slack-workspace)에 따라 관리자 승인·재설치 필요 가능. 실제 조직 승인 여부 미확인. 수집 글은 참고용으로만 취급

## 운영상 한계

- 설정 예시 — listen 실행 환경에 `STONER_WATCH=local,pr`, `STONER_WATCH_REPOS=bitg4after/stoner` 지정. Jira·Slack 호출 없음. 기존 listen 서비스가 셸 변수를 상속하지 않으면 서비스 실행 환경에 지정 필요
- 소스별로 묶음 크기만큼 나눠 발송. 기존 dispatcher 깨우기 규칙 적용. 감시를 껐다 켜면 직전 성공 시점과 비교. 조회 사이에 생겼다가 사라진 변화는 누락 가능
- PR은 저장소별로 열린 항목 조회. 리뷰 요청 해제 시 추적 종료. Jira는 현재 담당 목록 기준이라 담당 해제·접근 권한 상실은 목록 이탈로만 표시
- Slack은 macOS 키체인 서비스 `stoner.slack.user`의 기존 사용자 토큰만 조회. DM은 `to:me`, 멘션은 사용자 ID 검색. 검색 지연을 고려해 10분을 겹쳐 읽고 채널·시각으로 중복 제거. 본문 대신 원문 링크 전달
- 연결된 stoner 앱과의 DM은 제외. 사용자가 그 대화에 쓴 글은 listen이 직접 받음. 봇 토큰의 `auth.test`가 돌려준 사용자 ID·봇 ID로 구분하고, 로컬에 봇 토큰이 없거나 조회에 실패하면 구분하지 못해 그대로 전달
- 첫 조회 시 최근 7일간 본인이 글을 남긴 대화에서 스레드 후보 수집. 이후 마지막 참여 후 7일간 추적. [호출 제한](https://docs.slack.dev/reference/methods/conversations.replies/)을 고려해 회차당 한 후보씩 순환하므로 후보 수에 비례해 지연 가능. 권한 오류 시 DM·멘션은 계속 전달하고 스레드 오류는 첫 회에 표시
- 조회 실패 시 해당 소스의 기존 상태 유지. 로그에는 예외 종류만 기록. 연속 실패하면 재시도 간격을 두 배씩 최대 1시간까지 늘리고, 3번째 실패와 복구 때 dispatcher에 한 번씩 알림. 알린 상태는 저장하므로 재시작해도 반복하지 않음. 긴 장애 뒤에는 복구돼도 다음 재시도까지 최대 1시간 늦을 수 있음. 실제 gh·acli 계정 전환 시 이전 목록과 비교될 수 있으므로 한 설치에서 같은 계정 사용 권장
