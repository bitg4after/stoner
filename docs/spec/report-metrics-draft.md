# report 프로젝트 지표 끼워 넣기 (설계 초안, 미구현)

티켓·PR 이 없는 레포(예: 차익거래 봇)는 커밋·세션만으로는 "무엇을 해냈는지" 가 잘 안 보임. 레포가 자기 지표(손익·체결 수 등)를 report 의 그 레포 항목에 몇 줄 붙일 수 있게 함.

## 모양

- 레포에 `.stoner/report.d/<이름>` 실행 파일을 둠
- report 를 만들 때 그 레포 항목(`repo:<이름>` 또는 티켓 항목의 worktree)마다 실행
  - 입력 환경 변수: `STONER_REPORT_KIND`(daily·weekly), `STONER_REPORT_START`·`STONER_REPORT_END`(epoch 초), `STONER_REPORT_LABEL`
  - 작업 폴더: 레포 폴더
  - 출력: 표준 출력 한 줄 = 지표 한 줄 (최대 10줄, 줄당 200자). 예: `실현 손익 +29,600원 · 체결 41건`
  - 시간 제한 20초, 실패·시간 초과면 그 레포만 "지표 못 가져옴" 표시
- 항목에 `metrics` 로 붙고, HTML 은 머리줄 아래 작은 칩, Markdown 은 `- 지표: …` 한 줄, summarizer 입력에도 포함

## 안전

레포 안의 스크립트를 report 가 자동으로 실행하는 것이라, 남이 만든 레포를 clone 하기만 해도 코드가 돌 수 있음. 그래서 허용한 레포만 실행함.

- `stoner config set report_metrics_repos <경로:경로>` 에 사용자가 직접 넣은 레포만 실행
- 실행 파일은 그 레포 안의 실제 경로(링크를 따라간 뒤)여야 함
- 출력은 글자로만 다루고 HTML 이스케이프

## 범위 밖

- 지표 그래프·추세 (기간별 값 저장은 나중에)
- 원격(Slack) 전송 때 지표 숨기기 옵션
