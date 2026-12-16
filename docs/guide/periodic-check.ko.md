# Dispatcher 주기 점검

`stoner check`는 점검 결과를 터미널에 출력합니다. GitHub는 로그인된 `gh`로 열린 PR을 조회하고, 다른 저장소를 포함하려면 `--repo OWNER/REPO`를 반복합니다. 차익 점검은 `--bfc-export`로 지정한 로컬 SQLite 사본과 일보 발송 접수 기록을 사용합니다.

| 점검 | 기준 |
| --- | --- |
| 승인 | 종료 또는 재개된 세션을 제외한 Claude·Codex 권한 대기 10분 초과. 기록된 탭과 도구 또는 실행 파일 이름을 표시합니다. |
| 배정 | 기존 lease 만료·정리 후보와 열린 배정의 epoch 3 이상. watchdog에 이미 기록된 lease 후보는 점검 결과에 표시합니다. |
| 열린 PR | CI 실패, 리뷰 대기, 병합 충돌. Draft의 리뷰는 제외합니다. |
| 목표 | 미완료 핵심 결과가 있고 새 핵심 결과나 완료가 7일 이상 없을 때. |
| 차익 | 09:10 KST 이후 전일 일보 발송 접수 누락, 최신 사본의 halt, 전일 검증된 정산 순익 음수. 발송 접수는 Stoner 메시지 ID가 남은 단계입니다. |
| 결정 대기 | 기존 할 일표와 pending 메모의 3일 초과 기준. |
| listen | 최근 폴링 오류 또는 10분 넘게 갱신되지 않은 폴링. 새 listener는 메시지가 없는 정상 폴링도 5분 단위로 기록합니다. 이전 버전 로그에 폴링 근거가 없으면 상태는 미확인입니다. |

`--notify`는 새 항목을 한 통의 내부 메시지로 묶어 dispatcher를 깨웁니다. 상태 파일은 Stoner 데이터 폴더의 `periodic-check.json`입니다. 이전 알림과 같은 상태인 항목은 건너뜁니다. 조회 실패 중에는 목록이 복구될 때까지 해당 소스의 이전 상태를 유지합니다. 메시지 접수 전 오류가 나면 다음 회차에 재시도합니다. 접수 직후 프로세스가 강제 종료되면 상태 파일 저장 전에 중단되어 재전송될 수 있습니다.

`--summary`는 Claude Sonnet으로 진행·수익·대기 결정을 요약하고 Stoner의 `reports/` 폴더에 HTML을 저장합니다. `--telegram`을 함께 쓰면 설정된 Telegram 목적지에 파일을 첨부합니다. 발송 로그의 접수 ID와 채널 도착은 서로 다른 단계입니다.

## 개인 PR 리뷰 알림

로그인한 `gh` 계정 기준으로 열린 PR을 조회하며 Draft는 제외함. 내 PR 중 승인 완료 및 GitHub 상태가 CLEAN인 건은 바로 머지 가능, 충돌 없이 리뷰가 필요한 건은 리뷰 대기, 나머지는 확인 필요로 표시함. 받은 리뷰 요청은 내 댓글이나 리뷰 기록 유무로 구분함. 경과일은 한국 시간 기준.

기본은 터미널 출력. 매일 알림을 받으려면 스케줄러에 아래 명령과 `--slack`을 함께 등록. 비공개 PR 제목과 링크도 포함되므로 기존 report 웹훅의 수신 채널 확인 필요.

```sh
stoner pr-digest --repo OWNER/REPO --repo OWNER/OTHER
```

## macOS 등록 명령안

아래 명령은 설치본에 `stoner check`가 있고 macOS의 시간대가 Asia/Seoul인 환경을 기준으로 합니다. launchd가 시스템 현지 시간으로 09:00과 22:00을 해석합니다. 실제 등록 전에 파일 생성 명령과 `plutil`로 내용을 검토합니다.

```sh
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
agents="$HOME/Library/LaunchAgents"
bfc="$HOME/.local/state/bfc-arbitrage-remote"
mkdir -p "$agents"

stoner check --notify --bfc-export "$bfc" --print-launch-agent > "$agents/dev.stoner.periodic-check.plist"
stoner check --summary --telegram --bfc-export "$bfc" --model sonnet --print-launch-agent > "$agents/dev.stoner.periodic-summary.plist"
plutil -lint "$agents/dev.stoner.periodic-check.plist" "$agents/dev.stoner.periodic-summary.plist"

launchctl bootstrap "gui/$(id -u)" "$agents/dev.stoner.periodic-check.plist"
launchctl bootstrap "gui/$(id -u)" "$agents/dev.stoner.periodic-summary.plist"
```

Claude가 기본 경로에 없으면 요약 plist를 출력할 때 `--claude /절대/경로/claude`를 지정합니다. 별도 작업 저장소는 두 plist 출력 명령 모두에 `--repo`로 지정합니다. `--print-launch-agent`는 plist를 표준 출력에 쓰므로 등록 없이 확인할 수 있습니다.
