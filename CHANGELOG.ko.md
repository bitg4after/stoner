# Changelog

[English](CHANGELOG.md) · **한국어**

버전 규칙: [Semantic Versioning](https://semver.org/lang/ko/). 형식: [Keep a Changelog](https://keepachangelog.com/ko/1.1.0/).

## [Unreleased]

## [0.2.5] - 2026-12-10

### 추가

- 작업 단위 승인: 승인 전용 대화에서 `/run allow <저장소> <종류> <기간> [세션]`으로 범위 안의 push·merge·release·tag 명령을 기한(최대 24시간)까지 명령별 `/run` 코드 없이 실행. `/run allow clear [ID]`·`/run off`로 거두고 `/run allow list`로 확인. 가드 검사를 분류별로 끌 수 있음. (#220)
- TUI와 웹 설정 탭에 `fast_read`·`guard_evaluator`·`guard_exceptions`·`attach_dirs`를 다루는 Stoner 설정 화면 추가. 승인이 필요한 설정은 계속 터미널 확인을 거침. (#221)
- 웹 할 일 화면이 사용자가 처리할 일을 먼저 표시: **Needs you** 칩, **⚠ Quiet** 필터, 제목 아래 대기 이유. (#224)

### 변경

- `stoner top`의 기본 웹 화면을 쓰기 모드로 실행. 변경과 메시지 전송을 막으려면 `--read-only` 사용. (#225)
- `stoner top`이 웹 화면을 백그라운드로 띄우고 주소를 출력한 뒤 브라우저를 엶. 다시 실행하면 기존 화면을 재사용하고 `stoner top --web-stop`으로 종료. (#221)
- 디스패처 원칙: 판단이 분명하면 진행하고, 정보 부족·영향이 큰 것만 추천안과 함께 질문하며, 사용자 쪽 막힘에 적극 개입. (#223)
- `stoner update`가 본인 터미널에서 확인 번호 입력을 더 요구하지 않음. (#222)

### 수정

- 읽기 전용 웹 화면의 리포트 탭에서도 주간 HTML 리포트 발행 가능. 할 일·메모·메시지·설정 변경은 쓰기 모드에서 가능. (#218)
- 표 기반 가드를 켠 일반 작업 세션에서 읽기 전용 `stoner query` 명령에 설정된 읽기 전용 확인 방식을 적용합니다. (#219)
- `brew upgrade` 뒤 listen 자동 재시작, `launchctl bootstrap` EIO 재시도, 멈춘 listen을 watchdog이 재시작. (#222)

## [0.2.4] - 2026-12-09

### 추가

- 선택 대기 중인 회신의 번호가 매겨진 선택지 표시. 구조화된 선택지는 터미널 할 일 상세, 상태 보드, Slack 회신, 표시를 허용한 경우 로컬 웹 화면에서 확인 가능.

- `stoner top` 기본 화면으로 실시간 갱신·필터·관련 링크·반응형 상세를 지원하는 로컬 웹 화면 제공. 터미널 화면은 `--tui`, 쓰기 모드는 `--write`로 선택 가능.
- 쓰기 모드에서 할 일 상태·태그 편집, 새 태그 등록, 제목이 있는 메모 작성·편집, 세션 메시지 전송, 표시 설정 변경, 주간 HTML 리포트 발행·이력 확인 가능.

- 디스패처 주기 점검 및 요약 리포트 선택 지원. (#210)
- 일반·경량 작업 세션의 기본 엔진을 각각 설정 가능. (#212)

### 변경

- CLI `--title` 또는 MCP `title`로 한 줄 제목과 본문을 작성·편집. 목록에는 제목과 본문 줄 수 표시. 기존 메모는 첫 줄을 제목으로 사용하며 상세에서 전체 내용 확인 가능.

### 수정

- 채널 요청을 작업 세션에 넘길 때 기동 보고는 디스패처에게만 반환합니다. 채널에는 디스패처가 직접 보낸 답장이 전달됩니다.
- cmux에서 세션을 옮길 때 선택한 탭 유지. Herdr의 깨우기·이동·재개된 세션 위치 처리 개선. (#208, #214)
- Claude 장애 전환 전 프로세스 종료 확인. 작업 탭 자동 닫기 전 배정과 PR 상태 재확인. (#204, #211)
- 가드 검사와 원격 승인에서 명령의 리터럴 인자를 동일한 기준으로 판정. (#206, #207, #209)

## [0.2.3] - 2026-12-07

### 변경

- 터미널에서 `stoner update`를 실행하면 Homebrew 설치는 `brew upgrade`로 업데이트할 수 있습니다. Git checkout은 화면에 표시된 확인 번호를 입력하면 Homebrew로 이전할 수 있습니다. 훅·MCP·스킬·기존 백그라운드 작업을 갱신하며, 등록에 실패하면 이전 설치 구성을 복구합니다. (#200)

### 추가

- dispatcher는 `stoner remote escalate --surface <uuid>`로 cmux 탭에 열린 Codex 위험 명령 확인창을 사용자 승인 전용 대화로 보낼 수 있습니다. Stoner는 Codex 훅 기록과 확인창이 일치하는지 확인하고, 같은 창이 계속 열려 있을 때만 사용자의 코드 또는 버튼 응답을 반영합니다. (#201)

### 수정

- Python과 Rust MCP 서버가 클라이언트 연결 시 설치된 Stoner 버전을 표시합니다. (#197)
- 텔레그램 선택지 답변을 원래 질문, 요청자, 메뉴, 턴에 연결합니다. 늦은 답변이 새 질문에 입력되는 문제를 고쳤으며, 대기 중인 compact 요청은 계속 추적합니다. 일반 프롬프트는 Rust 훅에서도 처리합니다. (#198)
- 키 입력 여부를 확인할 수 없을 때 영어 설정에서도 안내를 영어로 표시합니다. (#199)

## [0.2.2] - 2026-12-07

### 변경

- Homebrew 설치 시 Rust 훅, 대기자, MCP 서버, worktree 스캐너를 빌드합니다. Cargo는 잠금 파일에 기록된 의존성을 사용하며, 빌드로 인해 설치 시간이 늘어날 수 있습니다. Rust 빌드가 실패하면 해당 기능은 Python 구현으로 동작합니다. (#195)
- Homebrew로 0.2.1 이하에서 업그레이드한 뒤 `stoner setup`을 한 번 실행하면 Rust 연동을 Homebrew의 고정 경로로 다시 등록합니다. (#195)

## [0.2.1] - 2026-12-07

### 추가

- `stoner top`의 전체·사용자·에이전트 탭에서 메시지, 이벤트, 메모를 대상자별로 거를 수 있습니다. 메시지 목록에는 보낸 사람과 받은 사람이 표시됩니다. (#162)
- 메시지에서 `t`를 누르면 원래 요청부터 인계와 답장까지 트리로 따라갈 수 있습니다. 넓은 화면에서는 미리보기로 이동해 원하는 메시지를 열 수 있습니다. (#162)
- 기한이 있는 허락의 생성·만료·종료를 요청 및 승인 결정과 같은 이벤트 흐름에서 볼 수 있습니다. 요약 줄에는 유효한 허락과 만료됐지만 아직 열린 허락의 수가 표시됩니다. (#162)
- `stoner memo --for-user`로 남긴 메모는 사용자 화면에 표시됩니다. 메모에서 `f`로 승인 필터를 선택하면 허락의 기한과 근거를 확인할 수 있습니다. (#162)

### 수정

- Home, End, 페이지 이동 키가 현재 선택한 목록이나 메시지 트리 안에서 움직입니다. 작성 시각이 같은 메시지는 Python과 Rust 받은편지함 모두 입력 순서로 표시됩니다. (#162)

## [0.2.0] - 2026-12-07

### 추가

- `stoner setup --preset minimal`로 작업 장부, 우편함, 텔레그램 승인만 설정할 수 있습니다. 필요한 확장은 나중에 `stoner feature`로 켤 수 있습니다. (#106, #182)
- 일을 다시 넘기면 현재 담당자가 상태를 갱신하고 이전 담당자의 늦은 답장은 검토할 수 있게 보관합니다. 자동 인계는 켰을 때 기존 워커 복구를 먼저 시도하고, 실패가 확인된 경우 선택한 엔진과 최신 인계 내용을 유지해 재배정합니다. (#112, #117, #126, #154, #164, #181, #190, #191)
- `stoner approval`에서 실행 요청과 원격 권한 요청을 함께 볼 수 있습니다. 반복 승인은 활성화하면 승인받은 범위와 횟수 안에서 적용합니다. 실행 프로필은 승인한 스크립트의 인터프리터와 보조 명령을 고정합니다. (#118, #124, #139, #142, #127)
- 일지에서 dispatcher가 마무리할 일을 보고, `stoner health`에서 인계·깨우기·승인 지표를 확인할 수 있습니다. macOS에서는 직접 작성한 메모 중 조건에 맞는 항목을 미리알림에 연동할 수 있습니다. (#128, #111, #185, #174)

### 변경

- v0.2.0에 맞춰 한·영 README, 설치·아키텍처·채널·보안 가이드와 Stoner 스킬 문서를 갱신했습니다. (#192)
- 확인된 dispatcher 배정을 받은 Claude Code·Codex 워커에게 수락 즉시 착수하도록 안내합니다. cmux에서 쉬고 있는 Codex 워커는 직접 배정으로 깨울 수 있고, 워커가 가져갈 때까지 인계를 대기에 둡니다. `send --require`로 배정 전에 워커가 선언한 기능을 확인할 수 있습니다. (#119, #137, #141, #183, #184, #134, #165, #167, #169)
- 선택적으로 켜는 전달 경로는 재시작 후에도 전달 기록을 유지하며, 앞선 시도에 효과가 없었다고 확인된 경우에만 다음 경로를 사용합니다. 선택적으로 켜는 guard 정책은 승인 판단 근거를 안내하고 승인 대화에서 일회 예외를 받을 수 있습니다. (#166, #168, #170, #171, #173, #179, #145, #152)
- 상태 화면에서 사흘 넘게 기다린 결정을 보여 줍니다. 열린 승인에는 알림이 한 번 오고, 조건에 맞는 실행 요청은 모아서 승인할 수 있습니다. (#89, #92, #99)

### 수정

- 현재 프로세스와 세션으로 dispatcher 신원을 확인합니다. 병렬 도구가 끝나도 열린 권한 확인창을 유지하고, 승인이 필요한 설정의 실제 적용 상태를 표시합니다. (#175, #176, #186, #187)
- 재시작 뒤에도 AgentNet 지출과 승인 상태를 일관되게 유지하고, 콘솔 승인·첨부·위임 검사를 강화했습니다. 일시적으로 DB가 잠겨도 listen을 계속 실행합니다. (#188, #189, #177)

### 상세 변경 내역

- 쉬는 Codex 워커의 직접 배정은 Codex hook이 가져갈 때까지 대기합니다. 감시기는 빈 입력창, 현재 세션의 PID, 해당 터미널의 foreground를 확인한 뒤 cmux로 깨웁니다. 초안이나 확인창이 있으면 재시도를 보류합니다. 붙여넣었을 수 있으나 제출을 확인할 수 없으면 메시지를 대기에 두고 탭 확인을 알립니다.
- 최소 설치 프리셋 (L1, docs/design/l1.md). `stoner setup --preset minimal` 은 코어(작업 장부·우편함·텔레그램으로 답하는 승인)만 켜고 확장 `report`·`goals`·`clean`·`search`·`agentnet`·`practice` 는 꺼 둡니다. 주기 sync 질문과 운영 기준 확인 화면도 건너뜁니다. 꺼진 확장 명령은 `'report' 확장이 꺼져 있음 — 켜기: stoner feature enable report` 같은 한 줄을 출력하고 종료 코드 2 로 끝나며, 꺼진 확장의 MCP 도구는 Python·Rust 서버 모두 `tools/list` 에서 빠지고 불러도 같은 식으로 답합니다. 꺼져 있으면 listen 이 agentnet 을 불러오지 않고, 이미 올라간 agentnet 승인 카드로도 보류 건을 넘기지 않습니다. `report` 가 꺼져 있어도 `--uninstall` 로 report 예약은 해제할 수 있고, 주간 report 권유는 나오지 않습니다. 새 `stoner feature [list|enable|disable] <이름>` 으로 기록을 지우지 않고 확장을 켜고 끄며(바꿀 때마다 쓰기 트랜잭션 하나라 동시에 바꿔도 잃지 않음), `--preset full` 이면 모두 다시 켜집니다. 고른 값은 `setup_preset`·`setup_manifest`·`features` 설정에 남습니다. 이 설정이 없는 설치와 `--preset` 없는 `stoner setup` 은 전과 똑같이 동작합니다. 설정이 있는 설치에서 프리셋을 고르면 setup 이 무엇이든 바꾸기 전에 `data/backups/settings/` 에 설정 스냅샷(권한 0600)을 남기고(프리셋 setup 이 바꾸는 키 `setup_preset`·`setup_manifest`·`features`·`setup_progress`·`root` 만 담아 다른 설정·비밀값은 복사하지 않음) 기존 예약은 건드리지 않습니다. 프리셋과 `--dry-run` 을 함께 주면 hook·서비스·질문·선택 패키지를 보여 줍니다. 프리셋 setup 이 중간에 끊기면 다음 실행이 끝나지 않은 단계를 알립니다. docs/install.ko.md 의 '최소 프리셋' 참고.
- 수정 (#264): 터미널 승인(`guard_evaluator`·`guard_exceptions`·`assignment_failover`·M8 스위치의 `stoner config approve`)이 셸에 `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS` 같은 기능 토글을 둔 사람을 더 이상 거부하지 않음. Claude Code·Codex·stoner 가 에이전트 세션에 실제로 넣는 변수만 표지로 봄 (`CLAUDECODE`·`CLAUDE_CODE_SESSION_ID`·`CODEX_THREAD_ID`·`STONER_LAUNCH_ID` 등, 목록은 `docs/design/m4.md`). 에이전트 세션 안에서는 여전히 거부. 거부 사유에 찾은 표지 변수 이름을 보여 줌 (값은 보여 주지 않음).
- 수정 (#265): `assignment_failover` 를 켜도 켜기 전에 이미 세션이 끝난 할 일에 새 세션을 띄우지 않음. 승인 시각 뒤 흔적이 없는 배정만 표시해 두고, 할 일표에 '정리 필요'로만 보이며 재배정·알림은 없음 (승인 뒤 넘긴 일·다시 살아난 담당은 기존대로 재배정). 새 `stoner send --kind handoff --supersedes <할 일>` (지금 dispatcher 세션에서만): dispatcher 가 같은 일을 새 세션에 넘길 때 옛 할 일을 '대체됨'으로 닫아 failover 가 같은 일에 워커를 또 띄우지 않게 함. `stoner close` 는 닫은 세션의 열린 배정이 어떻게 될지와 대체 표시 방법을 알려 줌. failover 가 꺼져 있으면 바뀌는 것 없음.
- L4(엔진 계약, 기본 꺼짐): 활성화 전 남아 있던 두 가지를 닫았습니다. (1) legacy 다음 경로가 메시지를 알리는 중이면(fallback 점유가 `sending`) hook 전달과 MCP 실행 연결은 그 메시지를 건너뜁니다. hook 은 이제 우편함 읽기·점유 확인·전달 기록을 한 쓰기 트랜잭션에서 하므로, 그 경로의 알림에는 그 경로가 실제로 전달하는 메시지만 들어갑니다. Rust hook 은 이런 호출을 Python 에 넘깁니다. (2) fallback 점유자의 토큰 뒤에 프로세스 시작 시각이 들어갑니다(`pid:토큰@시작`). 이전 빌드도 같은 pid 를 읽습니다. 새 프로세스 없이 읽습니다(macOS 는 `sysctl`, Linux 는 `/proc`). pid 가 재사용됐거나 끝났는데 회수 전(좀비)인 프로세스의 점유가 10분 lease 끝까지 남지 않습니다. 같은 프로세스가 확실히 살아 있는 송신자는 lease 뒤 10분까지 `sending` 점유를 유지하므로 늦은 성공을 hook 이 다시 보여 주지 않고, 그 뒤에는 멈춘 것으로 보고 hook 전달로 넘깁니다. lease 를 넘긴 점유를 처음 만난 push 나 hook 이 dispatcher 에 송신 pid 와 함께 한 번 알립니다. 신원을 확인할 수 없는 점유자(이전 빌드·시작 시각을 못 읽음)는 lease 규칙을 따릅니다. 모든 대상이 꺼져 있으면 전달 동작은 그대로입니다.
- 수정(#176 회귀): DB 에 `lang=en` 이어도 Rust MCP 가 Python 에 넘긴 요청(모르는 메서드·잘못된 인자)이 한국어로 답했습니다. 표시 언어를 읽기 전용(`mode=ro`) 연결로 읽었는데, 마지막 연결이 닫혀 `-wal`·`-shm` 이 지워진 WAL DB 는 이 연결로 열리지 않았습니다. 이제 `mode=rw` 로 엽니다. 여전히 DB 를 만들거나 스키마를 바꾸지 않습니다.
- 사용자 메모를 macOS 미리알림에서 볼 수 있습니다. 기본은 꺼져 있고 `stoner install-reminders` 로 켜고 `--uninstall` 로 끕니다(`--purge` 를 붙이면 연결된 미리알림 항목도 지웁니다). 사람이 직접 남긴 메모 중 note·pending 종류만 보냅니다. 사람이 직접 남겼다는 근거가 있어야 합니다: `stoner top` 에서 입력했거나, 에이전트 표지가 없는 터미널에서 `stoner memo` 로 쳤거나, 채널 `/memo` 로 보낸 메모입니다. 이 근거는 새 `memo.origin` 칸에 남기고, 채널 메모는 `inbound` 기록으로도 확인합니다. 남긴 세션이 없어도 근거가 없는 메모(MCP·옛 메모 등)는 보내지 않습니다. 근거는 지금 본문에 묶입니다(`memo.origin_hash`). 나중에 MCP·에이전트가 본문을 고치면 그 미리알림은 보류합니다. 고치지도 지우지도 않으므로, 새 본문이 나가지 않고 사용자의 미리알림도 사라지지 않습니다. 미리알림을 지우는 것은 메모가 없어졌거나 종류가 note·pending 에서 빠졌을 때뿐입니다. 목록은 늘 미리알림 기본 계정 안에서 찾습니다. 로컬에만 두려면 미리알림 설정에서 기본 계정을 '나의 Mac에' 로 바꾸면 됩니다. 제목에서는 흔한 자격 증명 모양을 가립니다. 실패한 항목은 점점 늦춰 다시 하고, 다섯 번 연속 실패하면 알립니다. `--dry-run` 은 아무것도 쓰지 않고, `install-reminders` 는 launchd 등록이 성공한 뒤에만 기능을 켭니다. 승인(approved) 메모·끝난 일 기록·에이전트 메모는 보내지 않습니다. 미리알림에는 메모 첫 줄(비밀값 가림, 80자까지), 메모 칸의 `stoner #ID`, 기한만 들어갑니다. `reminders_title=id` 로 두면 번호만 보냅니다. 미리알림에서 체크하면 메모가 닫히고, 체크를 풀면 다시 열립니다. 그 밖의 것은 미리알림에서 가져오지 않습니다. 메모 저장은 미리알림을 기다리지 않습니다: 바뀐 직후 별도 프로세스가 반영하고, launchd 작업(`dev.stoner.reminders`, 5분마다)이 실패한 것을 다시 합니다. 연결은 새 `reminder_link` 표에 남깁니다. 기능을 끈 상태에서는 메모 동작이 바뀌지 않습니다. 설계: `docs/design/reminders-sync.md`.
- 2026-12-06 재설계 기능 동작 테스트 후속 4건:
  - guard: 표시 없는 세션에서 `stoner log --file <이름>` 을 반복문·파이프 안에서 불러도 확인창을 띄우지 않습니다. 정해진 로그의 끝부분을 비밀값을 가려 보여 주는 읽기 전용 명령이고, 안내문이 권하는 명령입니다. legacy 와 M4 table 판정이 같은 규칙을 쓰므로 둘 다 바뀝니다. 다른 사람의 요청 표시가 붙은 세션은 그대로 차단하고, `stoner query` 는 그대로 확인합니다.
  - `stoner config get` 이 승인이 필요한 설정의 승인 여부와 실제 적용값을 함께 보여 줍니다. 예: `capability_routing enforce (승인 안 됨 → 실제 warn)`. 승인 안 된 명령 설정은 `(승인 안 됨 → 쓰지 않음)` 으로 보입니다. 승인이 필요 없는 값과 비어 있는 값은 예전과 같습니다.
  - `stoner doctor`: listen 이 설치본과 다른 코드로 돌면 "listen 상시 실행 (launchd)" 줄을 ✗ 로 바꾸고 근거를 보여 줍니다. 근거는 plist 의 `PYTHONPATH`, 다른 실행 파일, 설치본 cli 가 쓰지 않는 인자, 실행 중인 listen 이 남긴 모듈 경로·버전 차이입니다. 그다음 `stoner install-listen --channel <채널>` 을 안내합니다. listen 은 시작할 때 `listen.lock` 옆 `listen-code.json` 에 모듈 경로와 버전을 남깁니다.
  - M2 gate: 누락률을 전체 기간이 아니라 최근 `approval_gate_window_days` 일(기본 7) 안의 전이로만 셉니다. 그래서 지난 배포 문제로 생긴 누락이 원장 전환을 영구히 막지 않습니다. 개수·상태 불일치 조건은 그대로입니다. 거부 문구에 몇 일 창인지 함께 나옵니다. 설계: docs/design/m2.md.
  - PR #176 리뷰 7건 반영:
    - `stoner log --file` 은 로그 파일만 읽고 DB 를 열거나 만들거나 마이그레이션하지 않습니다. 표시 언어도 DB 를 읽기 전용으로 열어 읽고, DB 를 만들거나 마이그레이션하지 않습니다.
    - `config get` 은 아무것도 기록하지 않습니다. 예전에는 승인 판정이 기존 명령 승인의 일회 이전을 실행할 수 있었습니다.
    - `run_ai_explain`·`run_enabled` 는 함께 필요한 설정이 없거나, 승인되지 않았거나, 설명 명령의 도구가 켜져 있으면 `(승인됨 → 실제 off: <설정> …)` 로 보입니다.
    - doctor 는 다른 stoner 패키지를 불러오는 `PYTHONPATH` 항목만 문제로 봅니다. 실행 명령은 전체가 정확히 `listen --channel <알려진 채널>` 인지 봅니다.
    - wheel 설치에서는 설치된 패키지 메타데이터로 listen 버전을 남깁니다. 버전을 모르면 같다고 보지 않고 알립니다.
    - M2: 보관 기간이 지난 닫힌 원격 항목은 원본이 실제로 지워졌을 때만 원장 개수에서 뺍니다. gate 는 원본과 원장 개수가 같아야 열립니다.
    - `listen-code.json` 은 새 임시 파일에 쓴 뒤 원자적으로 바꿉니다. 그 경로가 심볼릭 링크면 가리키는 파일을 쓰지 않고 링크를 바꾸며, 쓰다 멈춰도 마지막 정상 기록이 남습니다.

- L2 설계 초안([docs/design/l2.md](docs/design/l2.md)): listen·failover·dispatcher 를 항상 켜진 노드로 옮기고, append-only 이벤트 로그와 머신별 복제본을 두는 안입니다. 문서만 추가했고 동작은 바뀌지 않습니다.

- L4 2단계: 엔진 계약으로 전달 방식 하나씩 실제 전달을 맡길 수 있습니다. 설정은 `engine_contract_codex_queue`·`engine_contract_cmux_message`·`engine_contract_herdr_prompt` 이고 기본값은 `off` 입니다. `on` 은 M4 와 같은 터미널 승인을 거쳐야 쓰입니다. 모두 off 면 `adapters.push` 는 그대로이고 receipt 도 남기지 않습니다. receipt 는 이제 DB 에 저장합니다(업그레이드 때 `engine_receipt`·`engine_event` 표 생성). 그래서 재시작 뒤 같은 요청은 다시 보내지 않고 기록을 돌려줍니다. delivery 기록의 adapter 이름과 메시지 ID 는 기존과 같습니다. legacy 다음 방식으로 넘기는 것은 효과 없음이 확인된 허용 사유에서만, 요청마다 한 호출자만 합니다. 애매한 요청은 재조회를 기다립니다. 대상을 끄면 다시 실행되는 요청은 없습니다.
- L4 PR #170 리뷰 7건 반영:
  - 시간이 지났다는 것만으로 효과 없음으로 보지 않습니다. 확인되지 않은 요청은 다시 보내지 않고, hook 전달 등으로 delivery 기록이 생기면 끝나며, dispatcher 에 한 번 알립니다.
  - 응답을 잃은 경우(타임아웃·0 아닌 종료·신호)는 `unknown` 으로 남기고 fallback 하지 않습니다. 명령이 시작조차 못 한 경우만 효과 없음입니다(`proc.run_outcome`).
  - 끝나지 않은 요청이 있는 세션에는 새로 보내지 않습니다. 새 메일·경로 변경·대상 끄기 뒤에도 그 요청의 전달 방식·요청 ID·봉투로 먼저 복구합니다(`engine_contract.recover`).
  - 우편함 반영이 끝난 뒤에만 전달 완료로 표시하고 Codex 대기자를 해제합니다. 반영에 실패하면 DB 쓰기만 다시 합니다.
  - push 봉투에 handoff 의 작업과 epoch 를 담고, 우편함 반영 때 배정을 하나씩 다시 확인합니다.
  - 요구 능력이 있는 send 는 수신자별 M8 경로를 저장합니다(`engine_route`). 전달할 때 저장한 요구 능력으로 다시 판정하고 제출 때 경로를 남깁니다.
  - ACK 와 이벤트 기록을 한 트랜잭션에서 커밋해, 반복되거나 동시에 온 이벤트도 한 번만 적용됩니다.
  - 나중에 온 receipt 가 resume 의 이어진 세션을 채웁니다. 끝난 receipt·이벤트·경로 기록은 14일 뒤 지웁니다.
- L4 PR #170 2차 리뷰 6건 반영:
  - 메시지를 원자적으로 점유합니다. 겹치는 push 는 이미 전달됐거나 점유된 메시지를 빼므로 같은 메시지를 두 번 알리지 않습니다.
  - 주기 정리가 호출자의 열린 트랜잭션을 커밋하지 않습니다(모두 off 일 때의 회귀 수정).
  - 확인되지 않은 메시지만 보류하고, 그 세션의 다른 메일은 그대로 보냅니다. 보류한 메시지는 만료·삭제·전달되면 풀립니다.
  - dispatcher 가 없으면 알림을 미뤘다가 생긴 뒤 한 번 보냅니다. 알림과 통지 표시는 한 트랜잭션에 씁니다.
  - 보관 정리는 아직 전달될 수 있는 미완료 wake, 결과 세션을 기다리는 resume, 미전달 메일의 경로를 남깁니다.
  - 실행 시점에 요구 능력이 없으면 M8 모드를 따릅니다. `enforce` 는 거절하고 그 사실을 기록합니다. `warn`·`off` 는 계약 경로로 보내 효과를 추적합니다.
  - 시험 HEAD 6e074ae 의 DB 도 업그레이드됩니다. 인덱스보다 열을 먼저 추가합니다.
- L4 대체 전송 범위(PR #170 3차 리뷰): 계약 경로가 넘긴 뒤 legacy 다음 방식은 효과 없음이 확인된 그 요청의 메시지만 보냅니다. 다른 push 가 이미 큐에 넣었거나 아직 미확인으로 잡고 있는 메시지를 호출자가 처음 읽은 목록대로 다시 넣지 않습니다(`engine_contract.deliver_scoped`).
- L4 #171 머지 후 점검 2건 (둘 다 계약 경로를 켰을 때만, 기본 off 동작은 그대로):
  - 시험판(6e074ae) DB 를 올리면 미확정 receipt 의 수신 세션·봉투를 검증 가능한 근거로 복원합니다. 근거는 request ID(`push:<세션>:<해시>`)·저장된 receipt 의 세션·메시지 해시이고, 봉투는 저장된 fingerprint 를 그대로 재현할 때만 다시 만듭니다. 그래서 미확정 A 는 업그레이드 뒤에도 점유되고 새 push 는 B 만 보냅니다. 검증할 수 없는 줄은 그 줄일 수 있는 세션들에 대해 그 줄의 메시지만 보류합니다. 그 메시지는 다시 알리지 않고, 다른 메일은 그대로 보내며, dispatcher 에 한 번 알립니다. 그 메시지가 전달·만료되면 저절로 풀립니다. receipt 를 읽을 수 없어도 읽히는 메시지 ID 는 버리지 않고, prune 도 그 줄 때문에 멈추지 않습니다.
  - fallback 을 넘겨받은 호출은 원장에 점유를 남깁니다(새 열 `fallback_owner`·`fallback_until`·`fallback_state`). 겹친 push 는 다음 요청 번호(`#1`)를 만들지 않고 대기하므로 cmux 가 두 번 가지 않습니다.
    - 다음 경로를 실행하기 직전에 점유를 자기 토큰으로 `claimed` → `sending` 비교 교체해야 합니다. 그래서 10분 만료를 넘겨 멈췄던 호출은 후임이 점유를 무효화했으면 보내지 않습니다.
    - 실행됐을 수 있는 다음 경로는 미확정으로 남아 어느 경로로도 다시 보내지 않습니다. 응답 유실·예외·보내는 중 프로세스 종료가 여기에 해당합니다. 실행 전 실패가 확인된 경우에만 메시지를 풀어 줍니다.
    - 명령 실행 중 만료돼 다른 호출이 `unknown` 으로 바꿔 둔 점유도, 원래 소유자가 보고한 최종 결과(`ok`·`not_run`)로 고칩니다. 알릴 dispatcher 가 없어 통지하지 못한 `unknown` 은 dispatcher 가 생긴 뒤 한 번 알립니다.
    - 송신을 시작하는 트랜잭션에서 남은 메시지를 다시 구해 그 목록으로 알림을 만듭니다. 그래서 직전에 hook 이 전달한 메시지를 다시 알리지 않습니다.
    - 직전 빌드(63b1788, 상태 열 없음)가 남긴 점유는 업그레이드 때뿐 아니라 이후 복구할 때도 미확정으로 봅니다. 업그레이드 뒤에도 돌던 구버전 작업자가 쓴 줄과, 스키마 번호가 같은 중간 빌드를 거친 줄이 여기에 해당합니다.
    - 남은 한계는 `docs/design/l4.md` "Known gaps" 에 적었습니다.
- L4 활성화 전 리뷰 9건 반영:
  - 어댑터를 부르기 전에 예약을 남겨, 두 프로세스나 재시작에서도 중복 발신이 없습니다. 재시도 전에는 재조회합니다.
  - fallback 사유를 명시 목록으로 정했고, legacy 전송은 요청마다 한 호출자만 맡습니다.
  - 그룹 수신자마다 요청 ID 를 따로 둡니다. 같은 키에 다른 봉투가 오면 `request_conflict` 이고, 그룹 ACK 는 전달 기록으로 판정합니다.
  - receipt 상태 전이표를 정했습니다. 만료 요청은 기록하지 않고, 효과 없음이 확인된 요청은 receipt 로 바꾸지 않으며, handoff 상태는 앞으로만 갑니다.
  - 직접 결과와 우편함 쓰기 때 현재 배정을 다시 확인하고, 효과는 `stale_target` 으로 남깁니다.
  - resume 은 이어진 세션을 보존합니다. 그 세션을 모르면 `accepted` 로 남고, resume 대상에는 종료된 세션도 됩니다.
  - 다른 스레드에서 같은 요청을 기다리는 쪽은 자기 기한에 돌아옵니다. 모든 종료 경로에서 깨우고, `declaration()` 은 잠금 밖에서 읽습니다.
  - 입력 칸은 쓰기 전에 검사합니다. 어댑터 메타데이터나 반환값 처리에 실패하면 고정 오류 코드로 남습니다.
  - 요청에 M8 이 판정한 어댑터와 버전을 기록하고, 실행 시점에 어긋나면 `route_mismatch` 입니다.
- M8: MCP `send` 에 `require`(능력 목록, 짧은 이름 가능)를 추가했습니다. CLI `send --require` 와 같은 판정·모드를 씁니다. `warn` 이면 보내고, 결과에 경고 줄을 붙이고, dispatcher 에 알립니다. 이 경고는 같은 묶음 키로 CLI 경고와 합쳐집니다. `enforce` 면 메시지를 만들지 않고 거절합니다. `to=new` 와 함께 쓰면 거절하고, routine send 에는 쓸 수 없습니다. Rust `stoner-mcp` 는 이런 send 를 Python 에 넘깁니다. `docs/design/m8.md` 는 #165·#167 에서 구현한 강제 동작 기준으로 고쳤습니다.
- 성능: lease failover 의 감시 기록 정리가 이제 후보마다 열린 배정을 전부 다시 훑지 않고 `task_id` 인덱스로 한 번씩 찾습니다. 조회 수는 그대로입니다.

- L4 후속(#166 2차 리뷰). 아직 실제 전달에는 연결하지 않습니다. 이제 어댑터 콜백은 요청 잠금 밖에서 돕니다. core 가 요청을 진행 중으로 먼저 등록하므로 콜백 안에서 수신 확인을 보고해도 교착하지 않고, 먼저 온 수신 확인이 콜백의 반환값보다 우선합니다. handoff 상태 확인과 ACK 갱신은 한 쓰기 트랜잭션에서 합니다. timeout 뒤 재조회가 `occurred` 로 답해도 처음 요청의 세션·작업·epoch 가 아직 지금 대상일 때만 기록합니다. 늦게 온 수신 확인과 같은 검사입니다.

- L4: 엔진 어댑터 계약 v1(`stoner-engine/1`)을 정의합니다. 아직 실제 전달에는 연결하지 않습니다. 네 연산(`wake`·`ask`·`resume`·`report`), 봉투, effect 칸이 붙은 결과 8가지, receipt 를 정합니다 (`docs/spec/engine-adapter-v1.md`). 참조 fake 어댑터, 공개 픽스처, 적합성 테스트가 함께 들어갑니다. 테스트는 정확한 대상, 같은 request ID 반복, timeout 뒤 늦은 receipt, 미지원 능력, 효과 전·후 끊김, 모르는 버전, 교체된 세션·epoch, 오류 가림을 다룹니다. 최소한의 서드파티 어댑터가 core 수정 없이 handoff 를 끝냅니다. 기존 Claude/Codex 전달은 shadow 로만 비교합니다(`shadow_wake` 는 전달 방식과 알림 문구만 계산하고 깨우거나 전달 표시를 하지 않음). push·hook·`codex queue` 동작은 그대로입니다.
- M1c-2: 배정 failover (기본 꺼짐). listen 감시 회차마다 작업 세션의 활성 배정을 봄. 살아 있는데 lease 가 끝난 세션은 먼저 한 번 깨우고, 그 뒤 활동이 보이면 같은 epoch 에 새 lease 를 줌 (`assignment.revive`). 세션 종료, `assignment_resume_sec`(기본 600) 동안 응답 없음, 기동 실패는 확정 실패. `assignment_failover` 가 꺼져 있으면(기본) dispatcher 에 할 일·epoch 마다 '재배정 후보' 알림 한 번만 가고 나머지는 그대로. `on` 은 사람이 터미널에서 화면의 숫자를 따라 쳐야 켜짐. 그러면 실패한 epoch 에 대한 compare-and-swap 으로 재배정하고 launch intent 를 남긴 뒤 회차마다 새 작업 세션 하나를 띄움. 불확실한 launch 는 재조정만 하고 두 번 띄우지 않음. 인계 handoff 에 원 요청과 그 ID·마지막 상태·메모·최근 회신·미답 질문을 인용함. S9 승인 카드를 거치는 `--reassign` 전달은 후속. 애매하면 재배정하지 않음. 세션에 닿지 않은 깨우기, 맥 절전, 관측할 수 없는 생존 상태(프로세스 목록 실패·pid 미상)는 실패로 세지 않음. 응답 대기는 깨우기가 닿은 때부터 listener 활성 시간으로 셈. 일이 여럿인 세션은 그 일에 대한 회신으로만 되살림. 켜기 승인은 M4 와 같은 터미널 절차. 꺼져 있을 때는 launch intent 를 바꾸지 않음. 후보 알림 기록은 그 배정이 끝날 때까지 남김. 다시 띄울 때 원 프로젝트 폴더를 이어 줌. 한 회차의 조회 수는 배정 수에 따라 늘지 않음. 회차 도중 들어온 활동은 재배정 트랜잭션에서 다시 확인함. 프로세스 목록에서 빠진 세션이라도 pid 가 살아 있거나 목록이 일부만 모였으면(`LiveSessions.partial`: 쓰는 도중인 Claude 등록 파일을 건너뜀) 소유권을 유지함. Codex 가 다음 턴에 읽는 cmux 알림은, 직접 깨우기든 저장된 `cmux-message` 전달이든 응답 대기를 시작시키지 않음. 후보 알림은 메시지 한도에 맞게 나누고, 실제 저장된 후보만 알린 것으로 기록함.
- M8 강제 후속(#165 리뷰): `--require` 를 단 전송은 판정·저장·재판정을 한 쓰기 트랜잭션에서 하므로 그 사이 다른 세션이 등록되지 못하고, 저장 직후 재판정은 메시지의 실제 수신자로 판정합니다. `enforce` 에서 `--require` 를 단 handoff 를 그룹 주소(`agent:`·`ticket:`·`worktree:`·broadcast)로 보내면 거절하고 `session:` 으로 고를 수 있는 세션을 보여 줍니다. 그룹 주소는 읽는 때 수신자가 정해져서 나중에 들어온 세션이 검증 없이 배정을 받을 수 있기 때문입니다. 정보성 event 와 `warn` 은 그대로입니다. dispatcher 경고는 앞 경고가 아직 전달되지 않았고 발신자·주소·부족 능력·부족한 수신자가 같을 때만(순서 무관) 묶고, 부족한 수신자가 바뀌면 새 경고를 보냅니다.
- M8 강제: `stoner send --require <능력>` 은 이제 `--explain` 없이도 새 배정을 검사합니다 (`wake`·`resume`·`ask` 줄임도 됩니다). `--explain` 과 같은 판정을 쓰며, `--explain` 결과에 `enforcement` 칸(모드·명시 대상 모드·판정)이 생겼습니다. 새 설정 `capability_routing` 은 `off`·`warn`(기본)·`enforce` 입니다. `warn` 은 보내고, 부족한 능력과 대안을 보여 주고, dispatcher 에 event 로 알립니다 (dispatcher 가 보낸 것이면 알리지 않음). `enforce` 는 메시지를 만들지 않고 거절하며 대안을 보여 줍니다. M4 의 `guard_evaluator` 처럼 사람이 터미널에서 화면의 숫자를 따라 입력해 승인했을 때만 적용되고, 아니면 `warn` 으로 동작합니다. 명시 대상(`session:`)은 `capability_routing_explicit=enforce` 도 같은 방식으로 승인해야 거절되고, 기본은 `enforce` 에서도 경고만 합니다. 수동 우편함으로 가는 정보성 event, 세션 없는 주소, `--require` 없는 전송은 거절하지 않습니다. `--require` 와 `--to new` 를 함께 쓰면 거절합니다 (아직 없는 세션은 판정할 수 없음). `warn`·`off` 로 되돌리기는 승인이 필요 없고 이미 보낸 메시지는 그대로입니다. 그룹 주소(`agent:`·`ticket:`·`worktree:`·broadcast)는 실제로 받을 열린 세션 모두를 기준으로 판정하고, `--explain` 에 부족한 세션을 보여 줍니다. `warn` 은 그대로 그룹 전체에 보냅니다. 우편함이 handoff 로 저장하는 event(dispatcher 가 handoff 를 ref 로 단 경우)는 handoff 로 판정합니다. 같은 발신자·주소·부족 능력의 dispatcher 경고는 10분 안에서 횟수를 단 한 건으로 묶습니다. 대안은 `--to session:` 에 그대로 쓸 수 있는 ID 로 보여 주고, 그 능력을 지원한다고 선언된 곳이 없으면 새 세션을 권하지 않고 그렇게 알립니다. 일반 `--explain` 출력에도 보냈을 때의 판정이 나옵니다.
- 보안: guard 잔여 후속. 모든 세션의 자기 보호가 이제 세 경우에 더 확인을 냅니다. `bash -c`·`eval` 문자열 안에서도 같습니다. 판정 표 버전은 `m4.2` 입니다.
  - 명령 이름이 변수·치환인 명령 (`c=rm; $c -rf x`·`cmd="git push"; $cmd`·`"$c"`·`$(echo rm) -rf x`·`eval "$c"`). 바로 앞 문장에서 글자 그대로 대입한 변수(`PY=python3; "$PY" -m pytest -q`)는 값으로 펼쳐 직접 쓴 명령과 같게 판정합니다. 그 사이에 다른 문장(`source`·`eval`·함수·서브셸)이 끼거나 그 밖의 값이면 확인합니다. `eval "$(pyenv init -)"` 는 그대로 통과합니다. 인터프리터 코드는 인터프리터가 실제로 실행되는 자리에서만 찾고(`echo` 인자는 아님), 래퍼 옵션은 프로그램마다 따로 읽으며(`sudo -n`·`xargs -n 1`) 모르는 옵션은 보수적으로 봅니다. 출력만 하는 글(`print("os.environ")`)은 코드로 보지 않지만, 식을 실행하는 문자열(f-string·`#{}`·`${}`)은 코드로 봅니다. Python 에서 `open` 에 넘긴 변수는 문법 분석으로 문자열 글자 하나임이 확정될 때만 글자 그대로로 봅니다. 파일·프로세스 호출은 첫 인자만이 아니라 모든 인자가 글자 그대로여야 하므로, 실행 중에 읽은 값(`readline()` 등)이 `rename`·`copy`·쓰기의 목적지가 되면 확인합니다.
  - 판정할 수 없는 인터프리터 코드 (`python -c`·`node -e`·`ruby -e`·`perl -e`·`php -r`·`deno eval`). 코드에 셸 변수가 들어 있거나, 파일·프로세스를 다루면서 경로를 실행 중에 만들거나 글자 그대로가 아닌 경로를 넘기는 경우입니다. 파일을 다루는 코드 안의 문자열은 셸 명령처럼 다시 판정하므로 `open("<데이터 경로>")` 는 확인을 냅니다. 평범한 코드(`print(1)`·`json.load(sys.stdin)`·`perl -ne`)는 확인을 내지 않습니다. 기준은 `docs/design/m4.md` 에 있습니다.
  - glob 옵션 값 가운데의 변수(`zsh -o extended$g`·`set -o extended$g`·`zsh --extended$g`)도 glob 옵션 신호로 봅니다 (#155 후속).
  - Rust hook 은 이런 모양을 Python 에 넘깁니다.
- 수정: 원격 실행 설정(`run_enabled`·`run_chat`·`run_dirs`·`run_allowed_users`)의 `stoner config set`·`config approve` 가 이제 숫자를 기다리는 동안 DB 쓰기 잠금을 잡지 않습니다. #152 와 같은 방식입니다. 숫자를 입력한 뒤 값과 변경 세대가 그대로일 때만 승인합니다.
- 보안: #157 후속. Rust hook 은 이제 Python 판정의 내용 있는 답을 PreToolUse 판정일 때만 전달합니다. `hookEventName` 이 `PreToolUse` 이고 `permissionDecision` 이 `allow`·`deny`·`ask` 중 하나여야 하고, 오류로 끝난 Python 판정은 `deny` 만 전달합니다. 나머지는 확인을 냅니다. 정상 종료한 판정의 무응답은 지금처럼 반대가 없다는 뜻입니다. 마감이 지나면 감시 시계가 Python 프로세스 그룹을 끝내기 전에 응답권부터 잡으므로, 그룹 종료로 풀려난 위임 경로가 먼저 답하지 못합니다. 마감 확인은 따로 쓰고, 호출자의 출력이 이미 가득 차 있어도 hook 은 길어야 0.2초 뒤에 끝납니다. 마감에 이르면 프로세스 종료는 감시 시계만 맡습니다. 일반 경로는 끝내지 않고 기다리므로, 출력을 읽을 수 있으면 마감 확인이 늘 나갑니다.
- M4 후속: 판정 표를 쓰려면 사람의 승인이 필요합니다. `guard_evaluator=table` 은 에이전트 표지(`CLAUDECODE`·`CLAUDE_CODE_*`·`CODEX_*`·`STONER_LAUNCH_ID`)가 없는 터미널에서 사람이 화면의 숫자를 따라 입력해 승인했을 때만 적용됩니다. 그 터미널에서 `stoner config set` 을 하거나 `stoner config approve guard_evaluator` 를 실행합니다. TTY 라는 것만으로는 승인되지 않으며, 세션이나 스크립트가 쓴 값이면 지금 판정기(legacy)를 그대로 씁니다. 값을 쓸 때마다 이전 승인이 지워지므로 `legacy` 로 바꿨다가 되돌려도 다시 승인된 것으로 보지 않습니다. `legacy` 는 승인이 필요 없습니다. 그래서 #145 이후 승인 없이 넣은 `table` 값은 승인할 때까지 legacy 로 돌아갑니다.
- M4 후속: guard 일회 예외를 listen 에 연결합니다. 기본은 꺼져 있습니다. `guard_evaluator=table` 과 `guard_exceptions=on` 을 둘 다 위와 같이 승인해야 켜집니다.
  - 판정 표가 Bash 명령에 확인을 띄우면 에이전트는 `stoner exception request '<명령>'` 을 실행할 수 있습니다.
  - 그러면 listen 이 승인 전용 대화에 카드(operation request kind `guard-exception`)를 올립니다. 카드에는 규칙·가린 사유·가린 명령 전체와 [한 번 허용]·[거절] 버튼이 있고 코드는 없습니다. 코드를 입력해서는 예외가 만들어지지 않습니다.
  - 실행 승인 버튼의 확인을 모두 통과한 누름만 받습니다: 허용 사용자, 승인 대화, 그 카드 글, 1회용 nonce, 바꿔치지 않은 버튼, 최근 인원 확인. 그때만 listen 이 판정을 다시 계산해 메모리에 한 번 쓸 예외를 만듭니다.
  - 예외는 그 카드·세션·규칙(세션 출처 포함)·정책 버전에 묶입니다. 또 명령 전체·실제 cwd·모든 리터럴 낱말과 리다이렉트 대상을 푼 실제 경로·inode 를 묶은 키에도 묶입니다. 그래서 규칙이 같은 다른 명령이나 다른 곳을 가리키게 바뀐 링크는 계속 확인합니다. glob·변수·명령 치환이 있는 명령은 예외 대상이 아닙니다. 예외는 10분 뒤 만료됩니다.
  - hook 은 DB 옆 0600 소켓으로 listen 에 묻습니다. listen 은 뜰 때마다 데이터 폴더에 새 키를 쓰고, 답에 hook 의 nonce 와 요청을 묶은 HMAC 을 붙입니다. 키가 없거나 HMAC 이 맞지 않으면 확인을 유지합니다.
  - 예외를 쓰면 guard 가 막지 않을 뿐이며, hook 은 아무것도 출력하지 않고 Claude Code 자체 권한 확인은 그대로입니다.
  - 예외가 켜져 있으면 Rust hook 이 Bash 호출을 모두 Python 에 넘깁니다. 그래서 배포 바이너리에서도 확인 → 한 번 건너뜀 → 다시 확인 순서로 동작합니다.
  - 거부(deny)·incomplete 해석·dispatcher·끝난 세션, 그리고 보호 중인 세션이 있을 때의 요청은 예외를 받지 못합니다. CLI 와 소켓으로는 예외를 만들 수 없습니다.
  - 두 설정의 승인이 바뀌면(소진할 때 확인), listen 이 다시 시작되면, 정책 버전이 바뀌면 남은 예외가 모두 사라집니다.
  - 예외를 쓰면 명령 글 없이 `event_log` 에 기록합니다.
  - 한계: guard 를 거치지 않고 키 파일을 읽는 같은 사용자 프로세스는 listen 대신 답할 수 있습니다.
- 보안: 아주 크거나 느린 명령은 아직 guard 를 지나갈 수 있던 것을 고칩니다. `bash -c '…'` 안의 깊은 경로 5천 개나 낱말 1만 2천 개는 판정에 약 8초가 걸렸습니다. hook 이 timeout(5초)을 넘기면 Claude Code 가 명령을 그대로 실행합니다. 이제 heredoc 본문을 뺀 명령이 낱말 1만 개나 20만 바이트를 넘으면(`MAX_COMMAND_WORDS`·`MAX_COMMAND_BYTES`, 셸이 실행하는 문자열도) 분석하지 않고 확인을 냅니다. hook 전체 감시 시계도 판정이 너무 오래 걸리면 확인을 냅니다. Python 은 `check_in_time` 이 `WATCHDOG_SECONDS`(3.2초)에서 판정을 멈춥니다. Rust hook 은 경로 풀기가 1.5초를 넘으면 Python 에 넘기고, Rust hook 의 감시 스레드는 입력을 읽기 전에 시작합니다. 그래서 호출자가 표준 입력을 늦게 닫아도 4.3초는 hook 시작부터 셉니다. PreToolUse 호출이나, 그때까지 입력을 다 못 읽은 호출에서 판정을 아직 내보내지 않았으면 확인을 냅니다. 이 시계는 Rust 자체 판정, Python 에 입력 쓰기, 출력 읽기, 종료 대기를 모두 덮습니다. 그런 다음 Python 프로세스 그룹(Python 이 띄운 하위 프로세스 포함)을 끝내고 종료합니다. 감시 시계는 답하기 전에 프로세스 그룹부터 끝냅니다. 답은 출력에 바로 쓰고 기다리지 않고 종료하므로, 호출자가 출력을 읽지 않아도 마감을 넘기지 않습니다. 판정은 계측보다 먼저 내보냅니다. PreToolUse 판정이 실패하면 이제 확인을 냅니다. 전에는 아무것도 내보내지 않아 명령이 그대로 통과했습니다. Python 을 실행하지 못할 때, Python 판정이 오류로 끝날 때(deny 를 냈으면 그대로 전달), 출력이 JSON 객체가 아니거나 `permissionDecision` 이 올바르지 않을 때, Python hook 에서 예외가 났을 때(이제 Python hook 이 직접 확인을 냄), Rust hook 자체 판정에서 DB 오류가 났을 때가 모두 해당합니다. 정상 종료한 판정의 무응답은 지금처럼 반대가 없다는 뜻입니다. Python 감시 시계의 신호는 이제 `Exception` 을 상속하지 않으므로, 판정 안의 `except Exception` 에 흡수되지 않습니다. 호출 쪽이 이미 걸어 둔 타이머는 남은 시간·반복 주기 그대로 되살립니다. Python 시계는 주 스레드에서만 걸리고, hook 은 늘 주 스레드에서 부릅니다. 다른 경우에는 `**` 마감과 Rust 감시 시계만 시간을 제한합니다. 다른 hook 이벤트는 그대로입니다.
- 보안: 셸 문자열로 실행하는 명령(`bash -c 'cat ../h/app/data/db.sqlite'`, `zsh -c 'cat ../h/a*/data/db.sqlite'`, `eval 'cat …'`)은 guard 가 문자열을 한 낱말로만 봐서 그 안 경로를 풀지 않았고, 그래서 확인 없이 stoner DB 를 읽을 수 있던 것을 고칩니다. 이제 `sh`·`bash`·`zsh`·`ksh`·`dash`·`fish` 의 `-c`(`-lc` 나 다른 옵션 뒤, `--rcfile x` 처럼 값을 받는 옵션 뒤의 `-c` 도) 문자열, `eval` 뒤 낱말, 표준 입력·`<(…)` 로 셸에 넣는 글(`bash <<< '…'`, `echo '…' | sh`, `bash <(echo '…')`, `source <(…)`, `echo '…' | xargs -I{} sh -c '{}'`)을 꺼내 같은 규칙으로 셸 명령으로 다시 판정합니다(네 단계까지). 넣는 글이 `echo`·`printf` 가 아닌 곳에서 오거나(`curl … | sh`), 문자열을 읽을 수 없거나(안 닫힌 따옴표, `$'…'`), 너무 많거나(명령 전체 64개) 깊으면 확인을 냅니다. 판정 전체(안쪽 문자열까지)는 `**` 예산 하나와 마감 시간 하나(`MAX_GUARD_SECONDS` 3초, Python·Rust hook 모두)를 나눠 쓰고, 마감 시간을 넘기면 확인을 냅니다. 그래서 느린 판정이 hook timeout(5초)을 넘겨 Claude Code 가 그대로 실행하는 일이 더는 생기지 않습니다. Rust hook 은 이런 명령을 모두 Python 에 넘깁니다.

- 보안: glob 옵션 검사를 셸이 다시 이어 붙이는 철자(`setopt extended\_glob`, `setopt extended''glob`, `"zsh" -o extendedglob`, `z\sh -o …`), 변수·치환으로 넘긴 옵션(`setopt ${o}glob`, `setopt $o`, `zsh -o $o`, `shopt -s $o`, `options[$o]=on`), `nocaseglob` 에서 고정 폴더 이름을 다른 대소문자로 쓰기(`cat ../h/APP/data/db.sqli?e`)로 피할 수 있던 것을 고칩니다. 이제 guard 는 셸 따옴표·`\` 를 벗기고 줄 이음을 zsh 처럼 글자 없이 이어 붙인 뒤(`setopt extended\<줄바꿈>glob`) 옵션 명령과 이름을 찾고, 옵션 인자에 변수·치환이 있으면 옵션을 켠 것으로 봅니다. `zsh`·`bash`·`sh` 호출은 `-c`·스크립트 이름 앞의 옵션 낱말만 보므로 `bash -c "curl -o $out …"` 를 셸 옵션으로 보지 않습니다. 대소문자 무시 옵션이 켜져 있으면 고정 조각도 대소문자 무시로 맞추고, `(#i)`·`(#a1)` 같은 zsh glob 플래그 뒤에서는 낱말의 나머지를 넓힙니다. Rust hook 도 같은 신호를 보고 이런 명령을 Python 에 넘깁니다.
- #119 후속 (#244): handoff 안내를 메시지를 읽는 곳에도 붙이고, '이번 턴에서 바로 시작' 은 착수해야 할 handoff 에만 씁니다. hook 이 넣는 우편함 본문, `stoner inbox`, MCP `inbox` 도구(Python 과 Rust `stoner-mcp`)는 submitted·accepted handoff 가 보이면 끝에 ack 안내(accepted 또는 declined, 끝나면 completed)를 붙입니다(`stoner inbox --all` 은 생략). 그중 확인된 dispatcher 배정이거나 사용자가 채널로 직접 보낸 요청(`from external:<채널>`)인 handoff 는 ID 를 밝힌 둘째 줄로 accepted 로 맡았으면 이번 턴에서 바로 시작하라고 안내합니다. 다른 에이전트의 handoff 는 지금처럼 참고 정보라 ack 안내만 받습니다. 첫 깨우기·재깨우기 알림도 같은 규칙을 따릅니다(#119 는 모든 handoff 에 착수 안내를 붙였음): 착수할 handoff 의 ID 를 밝히고, ack 는 열린 handoff 에만 요구하므로 다른 수신자가 이미 끝낸 broadcast handoff 에는 더 묻지 않습니다. 감시기 재깨우기 알림은 깨울 대상으로 고른 바로 그 메시지로 만들어, 총수·handoff 수·배정 수·착수 수에 broadcast 같은 다른 메시지가 섞이지 않습니다. 스키마 변경은 없습니다.
- 보안: glob 옵션을 켠 명령이 작업 폴더 밖을 가리키거나(`setopt extendedglob; cat ../h/^zz/data/db.sqlite`), 옵션을 다른 방법으로 켜면(`set -4`(GLOB_DOTS), `options[extendedglob]=on`, 셸을 옵션과 함께 부름 — `zsh -o extendedglob -c '…'`, `zsh --extendedglob`, `zsh -4`, `bash -O extglob -c '…'`) 아직 확인 없이 stoner DB 를 읽을 수 있던 것을 고칩니다. 이제 guard 가 이 신호를 모두 보고, glob 글자가 든 낱말을 넓혀(glob 글자가 든 조각은 `*`, `**`·안 닫힌 묶음·`$` 가 든 조각은 여러 단계 `**`) 고정 접두 폴더부터 숨김 이름까지 펼친 뒤, 데이터로 풀리거나 너무 많으면 확인을 냅니다. Rust hook 은 이런 명령을 Python 에 넘깁니다. `**` 예산은 명령 전체에 한 번 씁니다: `MAX_GLOB_DIRS` 는 실제로 읽은 폴더 수이고, 새 `MAX_GLOB_VISITS`(100,000)가 모든 낱말이 본 폴더 수의 합을 막으므로 `**` 낱말 6개가 폴더 3,600개를 봐도 더는 확인이 나지 않습니다.

- 보안: Claude Code 는 Bash 명령을 zsh 로 실행하는데, zsh 전용 glob 으로는 표시 없는 세션이 아직 확인 없이 stoner DB 를 읽을 수 있던 것을 고칩니다: 묶음 고르기 `cat (r|x)l`, 숫자 범위 `cat r<->`, 여러 단계 `cat **/y`, zsh 가 `[.x.]` 를 글자로 읽는 대괄호(`cat [r[:alpha:][.x.]l`). Python guard 는 zsh 를 부르지 않고(glob 한정자로 코드가 실행될 수 있음) 명령 글에서 이 문법을 읽습니다. 묶음은 고를 것마다 낱말로 나누고(낱말 하나에 64개를 넘으면 `*`), 숫자 범위는 `[0-9]*`, 마지막이 아닌 `**`·`***` 조각은 숨김이 아닌 모든 아래 폴더를 훑으며 zsh 처럼 `***` 만 폴더 링크를 따라갑니다. 대괄호는 bash 와 zsh 읽기 둘 다로 펼칩니다. 어느 것도 zsh 보다 좁게 맞지 않으며, 맞은 것이 데이터 폴더로 풀릴 때만 확인합니다. 묶음 둘레의 따옴표·`\` 는 셸처럼 지웁니다(`"r"(l|x)`, `\r(l|x)`, `(r|x)'l'`). heredoc 본문은 빼고 보므로 heredoc 으로 `print(x)` 가 든 파일을 쓰는 명령은 그대로입니다. heredoc 은 셸 토큰으로 찾습니다: 따옴표 안(여러 줄로 이어져도)·`$((…))`·`((…))` 산술·`#` 주석 뒤의 `<<` 는 heredoc 이 아니고, 끝 표시 줄이 없는 heredoc 은 빼지 않습니다. glob 옵션을 바꾸는 명령(`extendedglob`·`globdots`·`kshglob`·`caseglob` 등을 쓰는 `setopt`·`unsetopt`·`emulate`, bash `shopt`·`set -o`)에 glob 글자가 있으면, 그런 glob(`^zz`·`rl##`·`+(r)l`·`R*`)은 거의 무엇이든 맞을 수 있으므로 cwd 아래(숨김 폴더 포함)에 데이터 폴더로 풀리는 것이 있으면 확인합니다. Rust hook 은 묶음·숫자 범위·`[.`·`[=`·옵션 명령이 있으면 Python 에 넘기고, `**` 는 직접 훑습니다. `**` 낱말이 몇 개든 한 호출에 폴더마다 아래 폴더 목록을 한 번만 읽고, `**` 낱말 하나는 5천 폴더, 모두 합쳐 2만 폴더까지 봅니다. 넘으면 Rust 는 넘기고 Python 은 확인하므로, 5천 폴더에서 `**` 낱말 1천 개가 1분 넘게 걸리던 것이 약 0.3초가 됩니다.

- 보안: 표시 없는 세션이 glob 으로 링크 이름을 쓰면(`cat r*`, `cat [r]l`, `cat no*s.txt`, `cat ../h/ap*/data/db.sqlite`) Python guard 와 Rust hook 모두 확인 없이 stoner DB 를 읽게 두던 것을 고칩니다. 이제 둘 다 `*`·`?`·`[` 가 든 낱말을 `glob.glob` 처럼 cwd 에서 펼치고(숨김 이름은 조각이 `.` 으로 시작할 때만, 이름만 보고 파일 내용은 안 읽음) 맞은 것을 다른 경로처럼 판정합니다. bash 대괄호 문법은 bash 처럼 읽습니다: 맨 앞 `^` 는 `!` 처럼 부정이고(`cat [^x]l`), POSIX 클래스·동치 클래스·조합 기호가 든 묶음(`[[:alpha:]]`·`[[=r=]]`·`[[.r.]]`)은 아무 글자 하나에 맞아 bash 보다 좁게 맞지 않습니다. 폴더 목록은 glob 낱말이 몇 개든 한 호출에 폴더마다 한 번만 읽습니다. 아무것도 안 맞거나 데이터 폴더 밖만 맞으면 그대로입니다. 서로 다른 glob 낱말이 1천 개를 넘거나 맞은 것이 모두 합쳐 5천 개를 넘으면 Rust hook 은 Python 에 넘기고 Python guard 는 확인합니다. glob 낱말 2만 개에 몇 초 걸리던 것이 약 0.3초가 됩니다. Python guard 가 cwd 에서 찾아보는 점·슬래시 없는 낱말의 상한을 2만에서 5천으로 낮춥니다(Rust hook 도 같은 상한). 최악 지연이 약 2.5초에서 약 0.7초로 줄어듭니다.
- M2c gate 가 놓친 remote 결정도 잽니다. listen 이 회차마다 열린 것만이 아니라 보존 중인(7일) remote 권한 요청을 모두 다시 투영하므로, 원장 이중 기록 없이 쓰인 y/n 답·재발급이 누락률에 잡히지 않는 상태 차이로만 남지 않고 remote 의 누락률을 올립니다(catch-up 이 메운 누락으로 표시). 어느 쪽이든 전환은 계속 거부되며, legacy 모드 동작은 그대로이고 스키마 변경은 없습니다.
- M4: Bash 명령의 typed guard 판정 표(`stoner.guard_policy`)를 추가합니다. 기본은 꺼져 있습니다. `shellscan.parse` 는 실행되는 단순 명령마다 argv·리터럴 여부·리다이렉트·인터프리터 입력을 돌려주고, 못 읽거나 동적인 문법은 incomplete 로 표시합니다. 판정 표는 기존 guard 규칙(이제 `send.outbound@marked`·`self.listen@dispatcher` 처럼 이름이 붙음)을 실제로 실행되는 글자에만 적용합니다. 메시지 글·heredoc 글, 그리고 `grep`·`rg`·`git log`/`show`/`diff` 의 따옴표로 감싼 검색어를 먼저 뺍니다. 파이프 묶음마다, 그리고 줄 전체로 판정해 가장 강한 것을 고릅니다(deny > ask > allow). 그래서 `grep -rn 'git push' docs`·`git log -S 'git push'`·`grep -n '~/.ssh/id_ed25519' notes.md`·`grep 'launchctl setenv' docs` 같은 검색은 더 묻지 않습니다. 그 명령을 실제로 실행하면 지금처럼 ask·deny 입니다. 못 읽거나 동적인 문법은 원문으로 지금 판정을 그대로 씁니다. 표의 allow 는 막을 이유가 없다는 뜻일 뿐 자동 승인이 아닙니다. hook 은 아무것도 출력하지 않고, allow 출력은 지금처럼 읽기 전용 빠른 경로만 냅니다. 사유에는 규칙 이름과 실행되는 대상이 들어가며 비밀값 모양은 가리고 설정한 언어를 따릅니다. 지금 판정기를 계속 쓰며, `stoner config set guard_evaluator table` 로 hook 이 표를 쓰고 `legacy` 로 되돌립니다. `guard_policy.shadow` 는 라벨 붙은 입력으로 두 판정을 비교해 원래 건수만 보고하고 명령 글은 남기지 않습니다. 일회 예외는 메모리 저장소로만 구현하며 꺼 둡니다. M3 범위 승인(확인된 버튼 콜백·listen 예약)에 연결하는 것은 후속 작업입니다. 확인된 버튼 결정으로만 만들어지고 한 번만 쓰입니다. 요청·세션·규칙·대상 지문·정책 버전에 묶이고 10분 뒤 만료됩니다. 거부와 incomplete 해석에는 쓸 수 없고, 재시작이나 정책 버전 교체로 사라지며 표를 바꾸지 않습니다.
- pid 가 다른 프로세스에 재사용돼도 끝난 Codex 브리지의 승인 카드가 승인 원장에 계속 열려 있지 않습니다. listen 이 등록된 브리지를 처음 볼 때 프로세스 시작 시각을 기록하고, 그 pid 가 같은 시작 시각으로 실행 중일 때만 브리지가 살아 있다고 보므로, 주인 없는 카드는 catch-up 이 메운 누락으로 닫힙니다. 브리지는 등록 시각도 함께 남기므로(프로세스를 더 띄우지 않음), listen 이 처음 보기 전에 pid 가 재사용된 경우도 가려냅니다: 등록 뒤에 시작한 프로세스는 브리지가 아닙니다. `ps` 를 읽지 못하거나 두 시각이 모두 없는 이 변경 전 등록은 예전처럼 pid 확인만으로 판정합니다.
- M3 범위 반복 승인을 보호 동작 하나에 추가합니다: lease 로 보호한 `git push --force-with-lease=<ref>:<sha> <remote> <커밋 sha>:<ref>`. 올릴 커밋은 `HEAD`·브랜치 이름이 아닌 전체 sha 여야 하므로, 한 번의 사용은 판정한 바로 그 커밋에 묶입니다. 승인 한 번은 실행 한 번입니다: 같은 push 를 다시 보내면 횟수를 쓰지 않고 평소처럼 확인합니다. PostToolUse·PostToolUseFailure 의 push 결과를 listen 에 알리며, 실패한 push 도 횟수를 돌려주지 않습니다. 에이전트가 `stoner scope request "<push 명령>" [--uses N] [--hours H]`로 요청하면, 승인 전용 대화에 저장소·remote·가린 push URL·전체 ref·횟수·지역 기한이 담긴 카드가 올라갑니다. 허용 사용자가 그 대화에 코드를 입력하면 listen 이 대상을 다시 계산하고 자기 메모리에만 범위를 만듭니다. 횟수는 1~10회, 기한은 최대 14일입니다. 범위는 세션, 저장소 identity(같은 자리에 다시 만든 저장소는 다름), remote 이름과 git 이 실제로 push 할 URL(`pushurl`·`pushInsteadOf` 반영), 전체 브랜치 ref, 그 세션의 열린 할 일 배정에 묶이므로 재배정되면 더 이상 일치하지 않습니다. 확정할 수 없는 명령은 덮지 않습니다: force·lease 없는 push, refspec 여럿·와일드카드, URL remote, 이어 붙인 명령, 전역 옵션, 환경 변수 접두사, `--receive-pack`·`--exec`, `receivepack`·`vcs`·`core.sshCommand`, 프로그램으로 된 credential helper, `<transport>::` URL, `pre-push`·`reference-transaction` 훅, 훅 환경의 `GIT_*` 변수(편집기·페이저·작성자 설정 제외). guard 는 push 후보마다 0600 Unix 소켓으로 listen 에 묻고, native hook 은 이제 `git … push` 명령과 그 결과를 모두 Python 에 넘깁니다. `scope_matching` 기본값 `compare` 는 확인창을 그대로 두고 listen 이 피했을 확인창과 범위 밖 push 를 셉니다. `on`(터미널 승인 필요)은 예약된 한 번만 허용합니다. listen 을 잃거나 답이 이 동작에 묶이지 않으면 허용하지 않고, 보호 중 세션과 dispatcher 는 범위로 허용하지 않습니다. `off` 는 한 번씩 확인하는 방식으로 되돌립니다. `/run revoke <범위 ID>`·`/run off` 로 거두고 `/run` 에 살아 있는 범위가 보입니다. 발급·사용·거둠·만료·재시작은 승인 원장에 출처 `scope` 로 거울처럼 남고(URL 비밀값·명령 원문 없음) 어떤 권한도 주지 않습니다. listen 이 다시 뜨면 모든 범위가 사라지고 열린 원장 행은 `revoked`(예약만 하고 결과가 없던 것이 있으면 `execution-unknown`)로 닫힙니다. 스키마 변경은 없고, 옛 버전으로 되돌리면 `scope` 행이 `stoner approval` 의 원본 차이로 보일 뿐입니다.
- 보안: 표시 없는 세션이 점·슬래시 없는 이름의 심볼릭 링크(`ln -s <db> rl; cat rl`)로 stoner DB 를 읽으면 Python guard 와 Rust hook 모두 확인 없이 넘기던 것을 고칩니다. 경로 낱말은 `/`·`.`·`~` 가 있어야 했기 때문입니다. 이제 둘 다 Bash 명령의 나머지 낱말도 cwd 에서 lstat 한 번씩 찾아보고, 있으면(링크·링크 사슬·데이터 폴더 링크) 다른 경로처럼 풀어 판정합니다. 평범한 파일, 다른 곳을 가리키는 링크, 없는 이름은 그대로입니다. 이런 낱말이 서로 다른 것으로 2만 개를 넘으면 일부만 보지 않고 Rust hook 은 Python 에 넘기고 Python guard 는 확인합니다.
- M2c 승인함 전환 gate 가 검사하는 값을 실제로 잽니다. listen 이 회차마다 최근 run·S9 요청을 다시 투영하고 주인 없는 Codex 항목을 (기한 2분 뒤, 그 카드를 띄운 브리지가 더는 실행 중이 아닐 때만) 닫으므로, 이중 기록이 놓친 쓰기가 그 소스의 누락률을 올려 `stoner approval source <kind> ledger` 를 계속 거부합니다. 이런 catch-up 이 없는 소스는 누락률을 '측정 안 됨'(`stoner approval inbox --json` 의 `measured: false`)으로 보이고 전환할 수 없습니다. 스키마 변경으로 import 가 다시 돌 때, 이미 원장 행이 있는 소스에 채운 전이는 비교를 깨끗하게 만드는 대신 누락으로 셉니다. 소스의 첫 import 만 예외입니다. Codex 텔레그램 브리지는 승인 카드를 monotonic 마감뿐 아니라 wall-clock 마감에도 닫고 최소 5초마다 확인하므로, 맥이 잠든 동안 열려 있던 카드는 원장에 보이는 시각을 넘겨 계속 누를 수 있는 상태로 남지 않고 깨어난 직후 만료됩니다 (Codex 에는 거절이 감).
- dispatcher 작업 배정 표시 후속(#137 리뷰). 사용자가 한 번 승인하는 작업 폴더 밖 `--to new` 실행(S9)은 요청 시점의 보낸 쪽 확인 결과를 요청 payload 에 저장하고, 승인 뒤 띄울 때 그 값을 씁니다. 전에는 워커가 `--from` 으로 dispatcher 를 적어 만든 요청도 승인 뒤 표시를 받았습니다. 이 변경 전에 만든 요청은 확인 안 됨으로 다룹니다. 우편함 머리말은 표시를 '머리줄 끝' 이 아니라 `from <발신자> · dispatcher 작업 배정` 으로 설명합니다. 사용자 요청 handoff 에는 뒤에 채널·터미널 원문 표시가 이어지기 때문입니다. Codex 알림은 "새 메시지는 모두 … 표시" 로 씁니다. 새 세션 ID 로 이어진 dispatcher(옛 ID·새 ID 모두 표시 유지)와, 이어짐 기록 전 `/clear`(새 ID 를 적은 송신은 표시 없음)를 테스트로 고정합니다.
- 테스트만: guard 판정을 typed policy table 로 설명하는 M4(`docs/design/m4.md`)의 `tests/test_guard_policy.py` 를 추가합니다. 회귀 테스트는 지금 guard 동작을 고정합니다. 실제 실행은 ask·deny 판정을 유지하고, 자기 보호는 모든 세션에서 확인하며 dispatcher 에서는 거부합니다. 해가 없는 구성 요소가 있어도 비밀값 읽기나 push 가 섞인 줄은 풀리지 않고, 읽기 전용 자동 허용은 섞인 줄을 허용하지 않습니다. 못 읽는 문법은 원문으로 판정하고, hook 출력 모양은 그대로입니다. 표시가 붙은 세션에서 Rust hook 은 Python 과 같은 판정을 냅니다. 표시 없는 세션이 심볼릭 링크나 상대 경로로 DB 를 읽으면 Python 은 확인합니다. strict xfail 테스트는 M4 인터페이스를 정합니다. `shellscan.parse` 는 typed 명령을 돌려줍니다. 행동·대상 분류·세션 출처로 찾는 순서 있는 규칙 표가 deny > ask > allow 로 판정을 합칩니다. `grep 'git push'` 같은 언급은 allow 이고 실제 실행은 판정을 유지합니다. 표의 allow 는 자동 승인이 아니며, hook 의 allow 출력은 읽기 전용 빠른 경로만 냅니다. 규칙 ID 는 고정되고, 사유는 대상을 보여 주되 비밀값을 가리며 언어 설정을 따릅니다. 미리 보기와 hook 은 같은 규칙을 씁니다. 그림자 비교는 S5 corpus 와 라벨을 붙인 언급·실행 쌍을 원래 건수로 세며 원문 명령을 남기지 않고, 보호 사례를 새로 허용하지 않으며 기존 판정기보다 오탐이 적어야 합니다. 바꾸기 전까지 기존 판정기를 유지합니다. 일회 예외는 M3 전까지 꺼 둡니다. 따로 시험할 때 일회 예외는 확인된 버튼으로만 만들어지고, 동시에 써도 한 번만 쓰입니다. 요청·세션·대상에 묶이며, 맞지 않는 시도는 예외를 쓰지 않고, 정확히 10분에 만료됩니다. 강한 거부와 모호한 해석에는 예외가 없습니다. 재시작과 정책 버전 교체로 만료되고, 위조한 원장 행은 hook 판정을 바꾸지 않으며, 예외로 고친 결과가 표를 바꾸지 않습니다. Rust 바이너리가 있을 때만 도는 별도 strict xfail 테스트(`raises=AssertionError`)는 Rust hook 이 이 DB 읽기를 명령 모양 10가지 모두에서 Python 으로 넘기지 않는다는 것을 보여 주며, Rust prefilter 를 고치면 바로 통과로 바뀝니다. 동작 변경은 없습니다.
- M8 후속: `adapters.push`가 세션별 깨우기 방식을 `stoner send --explain`과 같은 함수 `adapters.wake_route`로 정합니다. 그래서 미리보기와 실제 전달이 따로 갈라질 수 없습니다. 전달 동작은 바뀌지 않습니다(비교 시나리오 33개가 이전 main 과 같음). `--explain --to new:<폴더>`가 세션을 띄우지 않는지, 턴 중인 Codex, 죽은 pid, 만료된 Codex 대기자를 테스트로 고정합니다.
- M2c 승인함 전환. `stoner approval source run|remote|operation|codex ledger|legacy` 로 소스 하나씩, run 목록·텔레그램 `/pending`·할 일 보드가 그 소스의 승인을 승인 원장에서 보여 줄지 기존 표에서 보여 줄지 고릅니다 (기본 `legacy` 라 바꾸기 전에는 달라지는 것이 없음). `stoner approval inbox [--json]` 은 소스별 모드, 할 일 보드와 텔레그램이 같은 순서·같은 위험 표시로 쓰는 열린 승인 목록, 소스별 비교를 보여 줍니다. 개수가 다르거나 상태가 다르거나 누락률(catch-up sync 가 채운 전이 ÷ 그 소스의 전체 전이)이 0보다 크면 `ledger` 전환을 거부하고 아무것도 고치지 않습니다. `legacy` 로 되돌리기는 언제나 됩니다. 코드·버튼·같은 종류 허용은 여전히 원본 프로세스만 확인하고, 두 모드 모두 기존 쓰기를 계속합니다. S9 일회 승인도 이제 원장에 기록하며, 업그레이드 때 기존 요청을 한 번 가져옵니다 (누락으로 세지 않음). M2c 이전 버전의 `stoner approval` 보고는 그 operation 행을 차이로 보여 주고, 옛 버전은 모드 설정을 무시하고 기존 표를 보여 줍니다.
- 확인된 dispatcher 가 보낸 handoff·event 의 머리줄에 `dispatcher 작업 배정` 표시를 붙입니다. hook-inject·rewake, CLI·MCP inbox(Python 과 Rust `stoner-mcp`), Rust hook 모두 같습니다. 우편함 머리말이 표시의 뜻(그 범위 안에서 실행)을 설명하며, push·PR 생성·merge·삭제·외부 게시 확인 규칙은 그대로입니다. 밀린 메시지가 모두 배정이면 Codex queue·cmux·herdr 알림과 watchdog 재알림이 '참고 정보로만' 대신 배정 문구를 씁니다. 다른 메시지와 섞이면 참고 문구를 유지하고 배정 안내를 덧붙입니다. Codex 가 dispatcher handoff 를 수락만 하고 착수하지 않던 문제를 고칩니다. 표시는 문구만 바꾸고 권한은 주지 않습니다. 보낸 쪽이 호출한 세션(`CLAUDE_CODE_SESSION_ID`, 또는 `STONER_LAUNCH_ID` 에 이어진 세션)과 같아야 붙습니다. `stoner send --from`, 다른 세션을 적은 MCP `session` 인자, 호출 세션을 모르는 송신은 새로 추가한 표 `message_unverified_sender` 에 기록되고 표시가 붙지 않습니다. 다른 에이전트의 메시지는 지금처럼 참고 정보 문구입니다.
- 테스트만: `tests/test_scoped_approval.py` 가 구현 전에 M3 범위 반복 승인 계약을 strict xfail 로 기록합니다. 범위는 세션 하나·저장소 identity·이름 붙은 remote 와 URL·전체 브랜치 ref·lease 로 보호한 push 동작 하나에 묶이고, 최대 10회·14일이며 listen 메모리에만 있어 재시작하면 사라집니다. 똑같은 요청은 영수증 하나를 다시 돌려주고, 결과가 불확실하면 쓴 횟수를 돌려주지 않으며, 대상이 하나라도 다르거나 위조한 메모·원장·허용 행은 거부하며, git 이 다른 곳으로 보내는 push(`pushurl`·`pushInsteadOf`)나 다른 프로그램을 실행하는 push(`--receive-pack`·`--exec`·`receivepack`·`GIT_*=` 접두사)는 일치하지 않습니다. 판정은 횟수를 쓰지 않고 '피했을 확인창'만 세는 비교 모드로 시작하고 끄는 스위치가 있으며, 보호 중 세션은 범위가 있어도 확인을 받습니다. native prefilter 는 모든 push 후보를 Python 에 넘겨야 합니다. 회귀 테스트는 지금 동작(일반 세션 push 에 stoner 판정 없음, 보호 중 세션은 확인, git 은 세션 허용 대상 아님)을 고정합니다.
- M2c 승인함을 소스별로 원장 표시와 기존 표시 사이에서 전환할 때 원본 승인 검사와 묶음 멤버별 기한을 유지하는 테스트를 추가했습니다.
- 보안: 표시 없는 세션이 심볼릭 링크·상대 경로로 stoner DB 를 읽을 때 Rust hook 이 확인 없이 넘기던 것을 고칩니다. Rust hook 은 도구 입력 글자에 `stoner` 나 데이터 폴더 경로가 있을 때만 Python guard 에 넘겨서, Python guard 는 확인을 내는 `cat notes.txt`(DB 링크)·`cat ../h/app/data/db.sqlite` 가 조용히 지나갔습니다. 이제 Rust hook 도 Python guard 처럼 Bash 명령의 경로 낱말(다른 도구는 `file_path`·`notebook_path`·`path`)의 `$HOME`·`~` 를 펴고 cwd 에 붙인 뒤 lstat·readlink 만으로 링크를 풀어, 결과가 stoner 홈·데이터 폴더·DB 경로 안이거나 `stoner` 가 들어 있거나 링크를 못 풀면 Python 에 넘깁니다. 줄 이음은 Python guard 처럼 이어 붙여 보고, `$'…'`·`$"…"` 따옴표가 있거나 서로 다른 경로 낱말이 2만 개를 넘는 명령은 풀지 않고 넘깁니다. v0.1.2 에도 같은 격차가 있습니다. 다른 곳으로 풀리는 호출은 전처럼 Rust 가 끝내고, 읽기 전용 빠른 허용은 여전히 입력 글자에 낱말이 있어야 하므로 새로 자동 허용되는 것은 없습니다.
- M8(explain-only): `stoner send --explain [--require 능력 ...] [--json]`이 보내지 않고 받을 곳만 미리 보여 줍니다. 주소가 닿는 열린 세션마다 엔진, 깨우기 방식(`claude-rewake`·`codex-queue`·`cmux-message`·`herdr-prompt` 또는 없음. `adapters.push`와 같은 판정으로, cmux 는 기록된 surface 가 아니라 tty 로 찾음), 부족한 능력을 보여 주고, 추천 대상·대안(dispatcher 같은 역할 세션은 추천하지 않음)·다음 행동(`send`, 정보성 event 면 `send_passive`, `select_capable_session`, 채널·사람·agentnet 주소에 요구 능력을 주면 `not_applicable`)을 붙입니다. dispatcher 경유로 주소가 바뀌면 `routed_from`과 경유 안내로 원래 주소를 보여 줍니다. 능력은 `wake@idle`·`resume@exited`·`ask.present`·`observe.permission`·`observe.question`이며 각각 L4 연산에 대응하고, 코드(`stoner.engine_capabilities`)에 supported·unsupported·unknown 과 근거 테스트, 검증한 어댑터 버전으로 선언합니다. 검증 안 된 어댑터 버전이나 깨우기 방식이 없으면 unknown 입니다. 선언과 지금 살아 있는지는 따로 봅니다: 종료된 세션이나 `codex` CLI 가 없으면 대상이 eligible 아님. 미리보기는 메시지를 만들지 않고 전달 경로를 부르지 않으며 대기자 칸도 그대로 둡니다. 요구 능력 강제는 아직 없고, `--explain` 없는 `--require`·`--json`과 `--explain --to new`는 거부합니다. 선언은 어떤 권한도 주지 않습니다.
- 할 일 배정에 listener 가 깨어 있던 시간으로 재는 lease 가 붙습니다 (설정 `assignment_lease_sec`, 기본 2시간. 맥이 잠든 시간·listen 이 멈춘 시간은 세지 않음). lease 가 끝나면 그 세션은 해당 할 일에 읽기만 할 수 있습니다. ACK·`stoner task set`·heartbeat 은 만료된 `epoch N` 을 알리고 0이 아닌 코드로 끝나며, 늦은 회신은 `held_replies` 에 보류됩니다. `stoner task heartbeat <id> --epoch <n>` (MCP `task` 도구의 `heartbeat` 동작)이 할 일 하나를 갱신하고, 받아들여진 ACK·회신과 배정이 딱 하나인 세션의 도구 호출도 갱신합니다. 만료된 lease 는 무엇으로도 되살아나지 않습니다. lease 를 0으로 두면 lease 가 꺼지고 이미 준 lease 도 만료되지 않습니다. 재배정(옛 epoch 에 대한 compare-and-swap)은 새 세션에 원 요청과 최근 회신을 자료로 인용한 `stoner` handoff 를 보내며, 그 handoff 에 대한 회신은 dispatcher 로 갑니다. 만료된 배정을 자동으로 재배정하지는 아직 않습니다: dispatcher 가 handoff 로 다시 맡길 때까지 `stoner task` 에 'lease 만료' 로, `stoner task --json` 의 `expired_assignments` 에 보이고, 거부 문구는 워커에게 dispatcher 에게 알리라고(`stoner send --to role:dispatcher`) 안내합니다. `stoner task --json` 에 `launch_intents` 가, `stoner health` 에 거부된 지난·만료 배정 쓰기와 보류 회신 수가 붙습니다.
- 테스트만: dispatcher 가 보낸 handoff·event 를 작업 배정으로 표시하는 동작(hook-inject, Codex queue 알림, CLI inbox, MCP inbox)의 strict xfail 테스트와 설계 메모(`docs/design/dispatcher-assignment-notice.md`)를 추가합니다. Codex 가 '참고 정보로만' 문구를 dispatcher 배정에도 적용해 handoff 를 수락만 하고 착수하지 않았습니다. 표시는 문구만 바꾸고 권한은 주지 않습니다. 보낸 쪽이 호출한 세션 자신과 일치할 때만 붙으므로 `--from`·MCP `session` 인자로 dispatcher 를 적어도 표시가 붙지 않습니다. watchdog 의 Codex 재알림 경로도 다룹니다. dispatcher 가 아닌 발신자의 메시지는 지금처럼 참고 정보 문구를 유지하는지 회귀 테스트로 고정합니다. 동작 변경은 없습니다.

- 선택해서 쓰는 M7 실행 프로필을 추가합니다. `stoner run profile preview`는 지금 로그인 환경에서 프로필에 넣을 수 있는 도우미 폴더와 언어 설정을 보여 주고, 넣지 않는 로더 훅·패키지 인덱스·셸 주입 변수는 이름만 표시합니다. `stoner run profile save`는 터미널에서만 새 개정을 저장합니다(설치된 Python 3.12 직접 지정만, venv·uv 제외). `stoner run request --profile 이름`은 실행기, 스크립트가 리터럴로 부르는 도우미, Python 설치 prefix 전체의 manifest를 고정합니다. manifest에는 표준 라이브러리(pyc·확장 모듈 포함), `libpython`, 프레임워크의 `Python`·`Python.app`이 들어가고 `site-packages`만 빠집니다. 동적·전이·이름 충돌·서드파티 의존성은 등록 때 거부합니다. 동적 의존성은 리터럴 호출 검사로 따라갈 수 없는 실행입니다. 예를 들어 star import, `getattr`·`exec`·`eval`·`__import__`·`__builtins__`, dunder 속성, 프로세스 모듈을 다른 데 넘기기, `shutil.os` 같은 접근, `sys.modules`, 그리고 `multiprocessing`·`importlib`·`ctypes`·`pickle` 같은 모듈입니다. 전이 의존성은 `/usr/lib`·`/System`(Linux는 시스템 lib 폴더) 밖의 라이브러리·rpath·로더를 읽는 바이너리 도우미입니다. Homebrew 바이너리는 대부분 여기에 해당합니다. 이 검사는 실행 때 다시 합니다. 승인 글에 경로와 해시를 보여 주고, 쓸 수 있는 폴더, 같은 계정의 변경, Python 설치 밖 라이브러리, 정적 검사의 한계를 경고합니다. 실행 때 listen은 도우미를 새 0700 임시 폴더에 복사해 다시 해시하고, 실행기와 manifest를 다시 확인한 뒤 `python -I -S -B`로 띄웁니다. PATH는 시스템 폴더와 그 임시 폴더뿐이며 끝나면 폴더를 지웁니다. 하나라도 다르거나 프로필 개정이 바뀌면 실행하지 않습니다. 프로필 없이 등록한 요청은 기존 고정 시스템 환경 그대로입니다. M7 이전 버전으로 되돌리기 전에는 `stoner run profile drain`으로 프로필로 등록한 열린 요청을 취소합니다.
- 실행 승인이 켜져 있으면 허용 폴더 밖이라 거부된 첨부와 작업 폴더 밖이라 거부된 `--to new:` 띄우기가 일회 승인 요청이 됩니다. 거부 줄 끝에 요청 ID가 붙고, 승인 전용 대화에 전체 경로·크기·SHA-256·보낼 곳·비밀값을 가린 미리 보기가 올라갑니다. 10분 안에 `/run <코드>`를 입력하면 바이트·폴더 identity·보낼 곳·승인 대화를 다시 확인한 뒤 그 대상만 한 번 실행합니다. 비밀 파일은 요청이 되지 않고, 보내다 끊긴 것은 `execution-unknown`으로 남기고 다시 보내지 않습니다.
- `stoner journal`이 dispatcher 의 열린 약속(교훈·결정·handoff·승인 범위 참조)을 원본 기록을 가리키는 항목으로 보관합니다. 원본이 아직 열린 검토된 항목은 첫 시작·자동 교체·승격 때 원칙 아래 '열린 약속'에 인용으로 한 번씩 들어가며, 개수 제한을 넘으면 생략 수를 표시합니다. 에이전트 표시(`--session`, Claude·Codex 환경, stoner launch id)가 하나도 없을 때만 터미널로 보며, 에이전트가 넣은 항목은 터미널에서 검토하기 전까지 unverified 로 빠지고 에이전트는 자기가 남긴 검토 전 항목만 보관할 수 있습니다. `check`는 원본을 다시 읽고(기한을 넘긴 미응답 handoff 는 expired) 저널 항목은 어떤 권한도 주지 않습니다. `import --preview/--select`로 기존 메모의 고른 줄을 파일을 바꾸지 않고 가져오고, `export --json`으로 모든 항목을 내보내며, `stoner config set dispatcher_journal off`로 이전 안내문으로 바로 돌아갑니다.
- 테스트가 실제 사용자 DB 를 열 수 없게 합니다. pytest 안(`PYTEST_CURRENT_TEST` 또는 `_pytest` 로드)에서 `store.connect()`·읽기 전용 query 열기·검색 색인이 실제 홈의 `~/.stoner`, `~/.local/share/stoner`, 설치 표시 파일로 찾은 설치 폴더 안 경로(심볼릭 링크를 푼 위치 포함)를 파일을 만들기 전에 `RealDBInTest` 로 거부합니다. 실제 홈은 `HOME` 이 아니라 계정 정보에서 읽습니다. `tests/conftest.py` 가 격리 fixture 를 `__all__` 로 내보내 테스트 폴더 밖에서 `from tests.conftest import *` 해도 격리됩니다. 이 가드로 테스트 수집 중 `mcp_server` import 가 모듈 수준 `store.work_root()` 로 실제 DB 를 열고 스키마까지 올릴 수 있던 것을 찾아, 테스트 세션은 `pytest_configure` 에서 `STONER_DB` 를 임시 경로로 둡니다.
- M2b: `stoner codex-telegram` 이 승인 카드를 승인 원장에 출처 `codex` 로 기록합니다(카드 표시, 텔레그램 결정, 만료, Codex 에서 닫힘, 연결 끊김). 결정은 Codex 에 답을 보낸 뒤, 카드에 표시하기 전에 기록하며 원장 쓰기는 그림자라 실패해도 답을 막지 않습니다. 행에는 짧은 주제·대상 digest·실제 시각만 남고 명령 원문과 버튼 nonce 는 남지 않으며 어떤 권한도 만들지 않습니다. 질문과 카드 없이 자동 거절된 요청은 기록하지 않습니다. 브리지가 죽어 열린 채 남은 카드는 기한이 지난 뒤 sync 가 expired 로 바꾸고 따라잡기로 표시합니다. codex 항목은 `stoner approval` 의 원본 차이에 나오지 않으며 /pending·run 목록·할 일표는 그대로입니다.
- Codex 원장의 대상 digest 를 일반 sha256 대신 설치마다 한 번 만드는 키(설정 표에 저장)로 HMAC 합니다. 짧은 명령을 추측 해시로 원장 행이나 내보낸 결과에서 되찾을 수 없습니다. 설치 키를 읽지 못하면 그 턴에만 쓰는 키를 쓰고 digest 를 `hmac-sha256-ephemeral:` 로 표시합니다. `stoner codex-telegram` 의 원장 기록은 DB 가 바쁘면 최대 0.25초만 기다려, 카드 수정과 다음 Codex 메시지 처리가 최대 3초 늦어지지 않게 합니다. 시간이 지나 못 쓴 기록은 메모리 큐에 두고 다음 이벤트 때와 턴 끝에 한 번 더 순서대로 다시 쓰므로, DB 가 잠긴 동안 내린 결정도 기록되고 나중에 expired 로 바뀌지 않습니다. 턴마다 이벤트·지연·쓰기 실패·버림 건수를 `health.v1.approval_ledger_write` 관측으로 남깁니다. 운영자 안내는 턴마다 한 번입니다.
- 읽기 전용 `stoner who [--tag <태그>]` 명령을 추가합니다. MCP `who` 도구와 같은 살아 있는 세션 목록을 보여 주므로, 이미 `stoner who` 를 안내하던 send 오류·guard 안내·dispatcher 원칙 문서가 실제 명령을 가리킵니다. guard 는 계속 확인창 없이 허용합니다.

- handoff 깨우기 알림에 accepted 로 맡았으면 같은 턴에서 바로 작업을 시작하라는 안내를 더합니다. Codex 세션이 handoff 를 accepted 로 맡은 턴을 상태 그대로, 넘긴 쪽에 보낸 메시지 없이 끝내면 넘긴 쪽에 그 handoff 에 대한 자동 회신을 한 번 보내 작업이 시작되지 않았을 수 있다고 알립니다 (#244).

- M2a 승인 읽기 모델을 추가합니다. `approval`·추가 전용 `approval_transition` 표가 실행 요청과 원격 권한 확인을 같은 상태 어휘로 투영하며, 업그레이드 때 한 번 가져오고 이후 기존 기록과 함께 씁니다. `stoner approval [--json]`은 목록과 지금의 원본 차이를 보여 주고 동기화하거나 쓰지 않습니다. 원장 행은 어떤 권한도 만들지 않으며 /pending·run 목록·할 일표는 그대로입니다.
- `stoner health [--date|--prev] [--format text|json]`가 지역 달력 한 주의 handoff 첫 수락, 실행 만료·실패, 승인 결정 시간·열린 나이, 담당 변경, 깨우기 실패, guard 확인창을 원래 건수와 함께 보여 줍니다. 기록이 없던 기간은 측정 안 됨으로 표시하고, 주간 JSON·HTML 보고서에도 같은 결과가 들어갑니다.
- 할 일 `assignment` 표를 추가하고 검증된 열린 할 일에 epoch 1을 한 번 채웁니다. `stoner task --json`에 `assignment_conflicts`·`assignment_mismatches` 그림자 비교가 붙고, 할 일표와 handoff 동작은 그대로입니다.
- 할 일을 넘기고, 다시 넘기고, 담당을 바꾸고, 끝낼 때마다 배정도 함께 기록하며, 마지막 epoch의 세션만 할 일을 바꿀 수 있습니다. 밀려난 세션의 handoff ACK와 `stoner task set`은 아무것도 바꾸지 않고 지금 epoch(`epoch N`)을 알리며 0이 아닌 코드로 끝납니다. 그 세션의 늦은 회신은 전달하지 않고 본문이 다른 것마다 한 건씩 `stoner task --json`의 `held_replies`에 남겨 dispatcher가 검토하며, 전송도 0이 아닌 코드로 끝납니다. `stoner inbox`, 두 MCP inbox, hook 전달의 handoff에 `task #<id> · epoch <n>`이 붙습니다. 옛 할 일 여러 개에 이어진 handoff나 여러 할 일에 이어진 후속 메시지에 대한 회신은 거부합니다. 관계없는 메일은 그대로입니다.
- `send --to session:`은 첫 hook 대기 중인 세션의 전체 ID도 받습니다. 앞부분은 8자 이상이어야 하며 겹치면 후보 ID를 보여 줍니다. 과거 미수신 주소는 `log --msg`에 받는 이 0명으로 표시합니다.
- 3일 넘게 기다리는 선택 대기 작업과 PENDING 메모를 `status` 맨 위와 당일 보고서에 오래된 순으로 표시합니다.
- `run` 등록 전 최소 PATH의 정적 명령·지원 Python 구문·고정 `/dev/fd`·pipefail/head 조합을 검사하고, 검사 시간 초과는 등록 오류로 알립니다. 승인 대화에 만료 5분 전 알림을 보냅니다.
- `stoner memo list` 오입력 안내에 `--text` 사용법이 표시되며 `stoner memo --text list`로 해당 낱말을 그대로 저장할 수 있습니다. 빈 값과 공백만 있는 값은 거부합니다.
- `stoner close --stale`로 완료되어 닫기 가능한 백그라운드 작업 탭을 미리 봅니다.
- 두 엔진의 작업 안내문과 데이터 보호 메시지가 stoner 명령·MCP 조회 경로와 `stoner query --tables`를 안내합니다.
- 낮음·중간 위험 실행 요청을 설정한 시간 동안 모아 검토하고 묶음에서 개별 거부할 수 있습니다. 실행 승인 기본 유효 시간은 30분입니다.
- 열린 확인창에 10분 뒤 같은 대화로 버튼을 한 번 다시 보내고 `status` 할 일표에 승인 대기 세션을 표시합니다.
- 전송 검증 실패는 CLI 첫 줄에 `전송 실패`와 원인이 표시되고 종료 코드 1을 반환합니다. MCP도 답장 주소가 없으면 오류를 반환합니다.

- 검색어와 heredoc 본문에 쓰인 stoner 명령 이름 때문에 보호 표시 세션이 멈추는 오탐을 줄였습니다.

- guard 회귀 코퍼스를 추가하고 보호 표시 세션에서 표 목록과 기본 상태·로그 조회를 허용합니다.

## [0.1.2] - 2026-12-04

### 추가
- 주간 report 권유: 월요일에 처음 시작하는 에이전트 세션에 지난주 report(`stoner report weekly --prev --open`)를 권하는 한 줄을 넣고, 에이전트가 사용자에게 전함. report 를 직접 만들지는 않고, 지난주 report 를 이미 만들었거나 `install-schedule --report weekly` 를 등록했거나 그 주에 이미 알렸으면 안 보냄. 기본 켬, `stoner config set report_nudge off` 로 끄고 `report_nudge_day`(`mon`~`sun`)·`report_nudge_at`(`HH:MM`)로 때를 바꿈. Rust hook 은 다음 확인 시각만 보고, 지났을 때 확인을 Python 에 넘김
- Codex 승인 창 줄이기: setup 이 `sandbox_mode = "workspace-write"`·`approval_policy = "on-request"` 를 함께 제안하고, push·merge·삭제·비밀값 조회는 계속 확인받도록 `rules/stoner-confirm.rules` 를 따로 제안함. 기존 파일은 덮어쓰기 전에 차이를 보여 주고 백업함. `stoner doctor` 가 빠진 값과 규칙을 표시하고, 질문 기본값은 예(대화형), `--no-codex-sandbox` 로 제안을 건너뜀.
- 할 일표 '선택 대기' 자동 전환: 작업 세션이 넘겨받은 handoff 에 질문으로 끝나는 회신을 보내고 턴을 마치면 감시기 회차가 선택 대기(`ask-reply`)로 기록 → 할 일표에 `회신 질문 대기`, 대기 탭 옮기기도 같이. 답이 들어가 새 턴이 시작되면 다시 진행 중. 레인 설정과 상관없이 늘 켜짐 (Claude·Codex). 작업 세션 안내문·dispatcher 원칙·스킬에 규칙을 더함 (손으로 바꾸는 건 dispatcher 가 직접 맡은 할 일뿐)
- 대기 탭 옮기기(`wait_tab`)를 `stoner setup`·`doctor` 에 한 줄로 보이고 끄는 법을 안내, tutorial 에도 안내. Orca 는 기본으로 안 함 (`wait_tab on` 으로 직접 켜면 예전처럼 제목 앞 ⏳)
- `stoner codex-telegram`(직접 켜서 씀): Codex App Server 턴 하나를 돌리며 로컬 셸 명령 승인 요청을 Telegram DM 카드로 보내 1회 승인·서버가 주는 거절/취소로 답함. 지정 사용자·개인 대화·원래 카드에서만 받고, 결정을 보내면 버튼을 지우고 카드에 명령 결과를 표시. `--plan` 은 막고 기다리는 선택 질문 하나(선택지 2~3개)를 보내 고른 선택지를 그대로 돌려줌. 질문을 안전하게 못 보이거나 카드가 만료되거나 전달이 실패하면 추측하지 않고 턴을 멈춤 (#69, #72)
- 사용자 답을 기다리는 PENDING 메모 드러내기: `stoner status`·MCP status 보드에 "사용자 답 대기" 블록(오래된 순, 만료된 질문 표시)과 7일 넘게 그대로인 PENDING 메모 개수. `stoner memo --stale [일수]` 로 목록. 연결된 채널 질문이 인용 답장 없이 만료되고 하루 지나면 watchdog 이 dispatcher 에 한 번 알림 (14일 범위). `stoner memo list` 처럼 한 단어 하위 명령은 메모로 저장하지 않고 안내만. dispatcher 원칙: PENDING 메모에 질문 `#ID` 를 적고 답이 오면 닫기 (#83)
- `slack_codex_approval_notices` 설정(기본 켜짐): `off` 면 Slack 스레드로 Codex 승인 대기 알림을 보내지 않음. Telegram 은 그대로 (#81)
- dispatcher 터미널에 사용자가 직접 입력한 요청을 `UserPromptSubmit` hook 이 `terminal_prompt` 에 ID 와 함께 기록. handoff 에 `--ref '#<id>'` 를 붙이면 받는 세션에 `사용자 원문 참고 · 터미널 #<id>` 와 원문 줄을 보임. 채널 원문과 같은 방식으로 판정 (Python·Rust) (#76)

### 변경
- `stoner top` 메시지 탭에서 전달 상태와 미리보기를 먼저 표시하고 갱신 시 선택한 메시지를 유지합니다. 이벤트 탭은 최근 작업 변경을 먼저 보여 주고 시스템 이벤트 필터와 연결 작업 상세를 제공합니다. 메모 탭은 상태와 종류를 표시하고 상태 필터와 본문 검색을 제공하며, 승인 메모 상세에 근거와 만료 시각을 표시합니다.
- 감시기 회차가 `stoner-wait` 안 탭 중 완료된 작업 세션만이 아니라 기다리는 게 아닌 탭을 모두 상태 레인(진행 중·유휴·완료)으로 꺼냄 — 손으로 넣은 탭, 기다림이 풀렸는데 남은 탭 포함 ([session-lanes](docs/spec/session-lanes-v1.md)). 아직 기다리는 탭, waittab 이 되돌릴 탭, 화면에 확인 창·선택지가 있거나 원격 승인이 남은 탭, 디스패처, 보고 있는 탭은 그대로. 유휴·완료로 보낼 탭은 턴이 끝나고 `lane_idle_after_sec` 이 지난 뒤에 꺼냄 (질문 글로 다시 들어오지 않게). 손으로 둘 탭은 레인이 안 건드리는 `stoner-dispatcher`·사용자 workspace 에 둘 것
- Claude dispatcher 메모리에만 있던 런타임 무관 규칙을 dispatcher 기본 원칙으로 옮겨 Codex dispatcher 도 받음: 현황 보고는 넘긴 일과 직접 한 일을 함께, 조회한 출처와 안 보이는 범위를 밝힘. 리뷰 지적 수정은 PR 상태·head 를 확인한 뒤 작성 세션으로 (리뷰 메시지에 `--reply` 하면 리뷰 세션으로 감) (#75)
- dispatcher 원칙: 읽기만 하는 중복·오래된 참고 알림은 건별 `ack` 생략. 받은 handoff 의 수락·완료 ack 는 그대로 (#66)
- Codex 작업 세션의 승인 창이 watchdog 지연(기본 15초)을 넘겨 열려 있으면 dispatcher 에 한 번 알림. 같은 승인의 병렬 hook·짧은 재시도는 묶음 (#68)
- 자동 닫기가 끝난 작업 세션이라도 할 일표에 열린 요청(working·review·waiting-user·waiting-session)이 있거나 직접 만든 PR 이 닫히거나 머지되지 않았으면 탭을 남김 (PR 상태를 모르면 남김) (#78)
- listen 관리 회차와 cmux 탭 복귀가 빨라짐: cmux·프로세스 조회 중복을 줄이고 빈 관리 회차의 SQLite 쓰기 생략. `stoner bug --list -v` 에 단계별 시간(스레드 CPU·DB·외부 프로세스·채널) 표시 (#67)
- `stoner inbox` 가 안 읽은 채널 요청을 맨 위에 두고, 같은 발신자·제목의 반복 event 는 `같은 알림 N건 더` 와 ID 를 붙여 한 줄로 접음. `--all` 은 그대로. 깨운 메시지에 handoff 가 있으면 accepted·declined 를 남기라는 한 줄 추가 (#76)
- guard: dispatcher 는 보호 표시를 받지도 넘기지도 않고 도구 제한도 받지 않음. 메시지의 refs·reply_to 가 보호 메시지를 가리킬 때만 받은 세션에 표시가 붙음 (`guard_on_ref` trigger). 보호 요청을 Codex 로 넘기는 것은 계속 거부. dispatcher 원칙: 채널 요청은 짧은 말·불만이라도 답하고 ack, 멈춤 요청에 설정을 바로 바꾸지 않음, inbox 를 잘라 읽지 않음 (#76)

### 수정
- 같은 승인 요청이 10초 안에 다시 열리면 Codex 승인 대기 직접 알림이 두 번 가던 문제. 상태 알림에 단 답장은 원격 답이 아니라 채널 글로 처리 (#70)
- 완료된 작업 세션이 `stoner-wait` 에 남아 있던 문제: 승인이 풀리면 대기 중인 이동을 취소하고 진행 중이던 이동이 끝나면 탭을 되돌림. hook 복귀가 세 번 실패하면 watchdog 이 완료된 관리 세션을 꺼냄 (#73)
- dispatcher 깨우기 감시가 Claude 가 아닌 세션에 전달할 수 없는 guard 요청까지 '확인 안 된 요청'으로 세던 문제. 이제 전달 가능한 요청만 셈 (역할 승계는 미처리 요청 전부 유지) (#80)
- SessionStart hook 이 안 돈 Codex 작업 세션도 첫 MCP 호출 때 예약 ID(`STONER_LAUNCH_ID`)를 실제 세션 ID 와 이어 밀린 메시지를 바로 배달 (Rust MCP 는 Python 에 넘김) (#76)

## [0.1.1] - 2026-12-02

처음 태그를 붙인 릴리스로 2026-12-02 GitHub Release·Homebrew tap 에 게시함. 아래 [0.1.0] 전까지의 내용이 모두 들어 있음. "2026-11-06 버전 올림" 아래는 버전 번호를 올릴 때 적은 목록.

### 추가
- `stoner setup`에 터미널 폭에 맞춰 배치하는 배너를 추가함. `setup --dry-run`은 요약을, `--verbose`는 전체 변경 내역을 보여 줌. `doctor --compact`로 연동 상태와 확인할 항목만 볼 수 있음.
- Codex MCP를 처음 등록할 때 일상 도구의 기본 승인을 미리 보여 주고 등록 동의와 함께 적용함. 새 `routine` 도구는 내부 발송, 일반 메모, 태그·목표의 일상 작업을 지원함. `stoner setup --no-codex-approve`로 기본 승인을 생략할 수 있으며 재실행 시 기존 도구 승인은 유지함.
- Claude 최초 setup에도 일상 MCP 도구 승인 선택을 추가함. 동의하면 보호 표시가 없는 세션에서 hook이 적용하며, `--no-claude-approve`로 건너뜀. 기존 hook의 선택과 ask/deny 정책을 유지하고, `fast_read`가 지원되는 할 일·태그·목표·메모 CLI 조회도 처리함.
- Homebrew의 `bitg4after/tap`에서 Python CLI를 설치하고 업데이트할 수 있음. 설치 후 `stoner setup`으로 훅·MCP·스킬을 등록. 선택 기능인 Rust 바이너리는 Git checkout 설치에서 제공.
- 목표: `stoner goal`·MCP `goal` — 태그 하나에 바라는 상태·핵심 결과(1~5)·기한을 붙임. `goal add` 는 정의된 태그면 목표로 올리고(이미 묶인 작업이 따라옴) 없으면 태그도 만듦. 핵심 결과는 근거와 함께 `goal check` (어느 세션이나), 만들기·고치기·`done`·`drop` 은 dispatcher·터미널만, `drop` 해도 태그는 남음. 에픽 키는 선택. `tag rename` 은 목표가 따라가고, 둘 다 목표인 merge·열린 목표 태그의 retire 는 거부. `status`·`report` 위쪽에 목표 블록(핵심 결과 n/m·근거·D-n·작업량)과 목표 없는 태그의 작업량 줄. dispatcher 원칙에 목표 정하기 절차를 더함
- 작업 세션 상태 4가지와 탭 레인 (`lane_tabs`, 기본 on): 선택 대기·진행 중·유휴·완료. cmux 탭을 `stoner-wait`·`stoner-running`·`stoner-idle` workspace 에 모음 (완료는 유휴 안에서 탭 이름 앞 `✓ `, 실패만이면 `✗ `). 진행 중 ↔ 유휴는 감시기 회차가 맞춤 — 턴이 끝나고 `lane_idle_after_sec`(30초) 조용하면 유휴로, 유휴 탭의 턴이 `lane_running_after_sec`(10초) 넘으면 진행 중으로. 선택 대기에서 풀린 탭은 원래 자리가 레인(옛 `stoner-work` 포함)이면 원래 자리 대신 그때 상태의 레인으로 감 (답한 뒤 다시 섞이던 문제). 턴이 질문으로 끝난 글도 선택 대기로 봄 (`ask-text`, `lane_ask_text`). 레인 workspace 는 미리 만들어 고정하고 비어도 안 닫음, 옛 `stoner-work` 는 `stoner-idle` 로 이름을 바꿈, 새 작업 세션은 `stoner-running` 에 열림. herdr 는 pane 을 옮기고 Orca·그 밖 터미널은 이름 앞 `▶ `·`✓ `. 보고 있는 탭은 안 옮기고 모든 이동은 포커스 없이. 턴 끝(`Stop`·`SessionEnd`)을 `agent_session.turn_ended_at` 에 기록 (Python·Rust hook). 할 일표·`stoner top` 이름을 진행 중·선택 대기·유휴·완료로 맞추고, 진행 중인데 주인 세션이 멈춘 줄은 유휴로 보임. 판단층(신호 → 상태)은 순수 함수로 떼어 나중에 plugin·외부 프로그램으로 바꿀 수 있게 함, `stoner lanes --json` 으로 신호·결과 확인 ([session-lanes](docs/spec/session-lanes-v1.md))
- `stoner inbox`·MCP `inbox`·새 메시지 알림에 handoff 태그를 제목 아래 `tags: #a #b` 줄로 표시
- 묶음 승인: 열린 승인이 2건 이상이면 승인 전용 대화에 항목마다 위험도를 단 글 하나와 `[✅ 낮음·중간 N건 모두 승인]` 버튼을 올림. `/run` 스크립트·승인 대화의 위험 확인·일반 대화의 권한 확인 버튼이 대상이고, 높음은 늘 따로. 버튼 검증은 하나씩 승인과 같음 (승인 사용자·승인 전용 대화·1회용 nonce·버튼 모양·최근 인원 확인). 누를 때 항목마다 다시 확인해 만료·처리됨·화면의 창이 바뀐 것은 건너뜀. 스크립트는 줄을 세워 하나씩. 항목마다 `approval_batch` 기록을 남기고 개별 글은 고쳐 버튼을 내림. `/pending`·`/run` 을 보내면 묶음 글을 다시 올림 ([user-run](docs/spec/user-run-v1.md#묶음-승인-batchpy))
- 할 일 태그·정의된 태그: 할 일표 줄(요청 하나)에도 태그가 붙어 worktree 없이 끝난 일도 태그를 가짐 (`send --tag` 가 할 일 줄에 같이 붙이고 받은 세션이 만진 작업으로 전파, `tag add|rm --task`). 손으로 붙이는 태그는 정의된 이름만 (`stoner tag def`·`send --tag-new '이름=설명'`, 정의는 dispatcher·터미널만, 정의 안 된 이름은 비슷한 태그와 함께 거부). 되돌리기는 `tag rename`·`merge`·`retire` (옛 이름은 별칭). 처음 쓸 때 기존 손 태그를 정의 목록에 옮김. Jira 에 없다고 확인된 티켓 키는 거부하고 `tag add --ticket` 은 티켓 제목을 같이 보임. `status --tag`·`--json`·`top` 할 일 탭(`t` 키)에서 태그로 거름
- 자동 작업 태그: sync 가 worktree 작업에 레포·브랜치 종류(`feat`·`fix`…)·짧은 브랜치 주제·PR 번호(`pr-28`) 태그를 붙이고, handoff 는 받는 worktree·티켓, refs·제목·본문에서 레포·PR·티켓 태그를 뽑아 `--tag` 뒤에 합침 (손으로 준 태그가 앞이고 버리지 않음, 자동 태그는 5개까지, 뗀 태그는 다시 안 붙음). handoff 태그가 그 세션이 다음 handoff 를 받은 뒤 처음 손댄 worktree 에는 붙지 않음. dispatcher 원칙에 handoff 마다 주제 태그 한두 개를 붙이라고 더함
- Codex 설치 시 hook과 스킬 등록에 각각 동의를 받고 임시 경로 제외를 보존함. 기존 쓰기 경로에 검토가 필요한 항목이 있으면 sandbox 변경을 보류하고 doctor는 흔한 위험 명령을 허용하는 규칙을 경고함.
- stoner 가 띄운 Codex 작업 세션은 설정된 1:1 대화에 승인 대기 상태를 알림. 승인은 Codex 화면에서 받음. `/pending` 과 watchdog 에 승인 대기가 표시되고, 대기가 끝나면 watchdog 이 깨우기를 재개함. 신뢰된 Codex 훅은 `PreToolUse` 에서도 우편함을 확인함. 인계 제목과 채널 출처 표시를 서로 다른 줄에 표시함.
- Orca 지원 보강: `stoner close`·작업 세션 자동 닫기·`stoner clean --apply` 가 Orca 터미널을 닫음 (탭에 터미널 하나뿐이면 탭째). `stoner top` 의 g 이동·직접 입력이 Orca 터미널로 감. 감시기가 Orca 세션 화면으로 작업 중을 판정하고, `wake_terminal` 을 켜면 Orca 터미널에 고정 알림 문구를 넣어 깨움. `stoner setup` 에 Orca CLI 항목
- `stoner move --to orca <세션>…` (`--dry-run`): cmux 탭·herdr pane 에서 입력 대기 중인 세션을 Orca 터미널로 옮김 (옛 프로세스 종료 → 같은 폴더에서 resume → 옛 탭 닫기)
- 끝난 작업 세션 탭 자동 닫기: `--to new` 로 띄운 작업 세션이 넘겨받은 일을 모두 끝냈고(completed·failed·declined) 그 뒤 `work_close_sec`(기본 1800초, 0 이면 끔) 동안 활동이 없으면 감시기(`stoner watchdog`)가 `stoner close` 와 같은 판정으로 탭을 닫고 채널에 다시 열기 명령과 함께 알림. 응답 대기 중·마지막 글이 질문(`?`·`까요`)으로 끝남(Claude 대화 기록을 못 읽으면 질문으로 봄)·그 세션이 작업한 worktree·시작 폴더에 커밋 안 한 변경이 있으면 닫지 않음 (기준 checkout 은 추적 파일 수정만 봄). 처음 돌 때 `spawned_work` 기록이 없던 버전에서 띄운 작업 세션(디스패처 handoff 뒤 30초 안에 시작한 세션)을 한 번 채워 넣음. 작업 세션 안내문에 끝나면 completed, 남은 결정이 없으면 선택 질문을 남기지 말 것을 더함. `/clear` 등으로 세션 ID 가 이어진 작업 세션도 띄운 기록을 따라가 `stoner close` 로 닫힘
- `stoner top` 요청 할 일표: 맨 위 탭 "할 일 N" (top 을 켜면 먼저 열림) 에 `stoner task` 할 일표를 상태별(사용자 응답 대기 · 작업 중 · 리뷰 · 다른 세션 대기 · 최근 끝남)로 묶어 보여 줌. 줄마다 번호·제목·맡은 세션·마지막 변경·대기/조용 표시·다음 할 일(없으면 마지막 회신). `f` 상태 거르기, `g` 맡은 세션 탭으로 이동 (세션과 같은 herdr → cmux 경로), `c` 세션 ID 복사, Enter 상세에서 원 요청·마지막 회신 전문. 배너에 진행·응답 대기 수
- Codex 깨우기 (`codex-queue`): Codex 턴이 끝나면(Stop) 쉬는 중으로 기록하고, 깨울 메시지가 오면 listen 이 `codex queue --thread <세션> --resume` 로 고정 알림 문구를 넣음 (본문은 `stoner inbox` 로 읽게 함). Codex 데몬이 받아 열린 화면이 있으면 거기서, 없으면 데몬에서 새 턴을 시작하고 턴 중이면 끝난 뒤 실행 — 데몬 pid 라 tty·터미널을 못 찾던 세션도 깨움. watchdog 도 Codex 는 같은 방식으로 깨움. cmux 의 codex shim 은 `codex queue` 를 막아서 건너뛰고 실제 codex 를 씀
- 응답 대기 탭 모으기를 herdr 에도: 그 pane(탭)을 `stoner-wait` workspace 로 옮겼다가 원래 workspace 로 되돌림 (탭 이름 기억, herdr 자동 이름은 고정 안 함, 탭 순서는 원래 workspace 끝으로). 분할된 탭·workspace 에 하나뿐인 탭·보고 있는 탭은 예전처럼 pane 이름 ⏳. Orca 는 터미널을 옮길 수 없어 탭 제목 앞에 ⏳
- herdr에서 보고 있던 대기 탭에 답하면 기본으로 다음 대기 탭을 선택함 (`wait_tab_after next`). 남은 대기 탭이 없거나 `follow`로 설정하면 되돌린 탭을 따라감. 권한 대기는 도구가 끝날 때 풀리고, 보고 있는 탭이어도 바로 되돌림. 탭 이동과 복귀는 `waittab.log`에 기록함.
- `stoner status` 맨 위에 사용자 요청 할 일표 (`stoner status --board` 는 휴대폰 답장용으로 할 일표만, `--json`, MCP `status` 의 `board`): 채널 요청 한 건 = 한 줄, 맡은 세션·상태(`working`·`review`·`waiting-user`·`waiting-session`·`done`·`failed`·`declined`)·다음 할 일·마지막 회신. 열린 일은 상태별로, 그 아래 하루 안에 끝난 일. 이미 있는 신호로만 만들고 바꿈 — dispatcher 가 확인된 채널 요청을 넘기거나(`send --kind handoff --ref '#<id>'`) 받을 때(`ack --state accepted|working`), 넘겨받은 세션 자신의 ack·답장 — 직접 고치기(맡은 세션·dispatcher·터미널)는 `stoner task set <id> --state … --next "…"`·`stoner task add` (MCP `task`). 할 일표도 주인 세션 hook 활동도 `task_stale_min` 분(기본 30) 없으면 '조용' 표시, 주인 세션이 끝났으면 표시. Rust MCP 서버는 refs 있는 handoff·답장·state 있는 ack 를 Python 에 넘겨 할 일표가 같이 기록됨
- dispatcher 터미널에 직접 입력한 요청도 할 일표에 한 줄: dispatcher 가 refs 없이 보낸 handoff 로 줄이 생기고(제목 = subject 나 본문 첫 줄, 맡은 세션 = 받는 세션) 채널 요청처럼 그 세션의 ack·답장으로 바뀜. dispatcher 가 보낸 handoff 만 인정해서 다른 세션은 사용자 요청 줄을 만들 수 없음. Rust MCP 서버는 handoff 를 모두 Python 에 넘김
- 사용자 응답을 기다리는 탭 옮기기: 권한 확인·질문 창이 뜨면(`PermissionRequest`, `Notification` permission_prompt·elicitation_dialog) 그 세션을 대기로 기록하고(할 일표에 `waiting-user`, 동기 `PermissionRequest` hook 에서는 기록만) async `Notification` hook 에서 cmux 탭을 `stoner-wait` workspace(`wait_workspace`)로 옮김, 다음 프롬프트·Stop·권한을 물은 그 도구 실행에 원래 workspace·자리로 되돌림 (되돌리기에 실패하면 다음 hook 에서 다시, 답한 직후 늦게 온 알림은 무시, 끝난 세션의 대기는 sync 가 지움, Codex 는 Notification hook 이 없어 기록만). workspace 에 탭이 하나뿐이거나 사용자가 보고 있는 탭은 옮기지 않음 (하나뿐인 탭은 제목 앞에 `⏳ `). herdr pane 은 이름, 그 밖의 터미널은 창 제목 앞에 `⏳ `. 실패해도 hook 을 막지 않음, 끄기는 `wait_tab off`. Rust hook 은 대기 기록이 있을 때만 그 이벤트를 Python 에 넘김
- 무거운 원격 승인 줄이기: 명령·설명·파일 경로에 token 같은 낱말이 있다는 이유로만 `비밀값` 에 걸린 권한 확인은, 실제로 하는 일이 그 세션의 지금 폴더(에이전트 런타임이 넘긴 cwd, 작업 이력은 쓰지 않음)의 git worktree 안에서 끝나면 일반 텔레그램 버튼을 담 — 그 안의 파일 도구 편집, 또는 읽기 전용 명령과 경로가 다 보이는 쓰기(`cp`·`mv`·`mkdir`·`touch`·`tee`·`sed -i`·heredoc·`>`)로만 된 Bash. 설치된 stoner checkout·stoner·데이터 폴더·에이전트 설정 폴더·`~/.config`·`~/Library` 는 worktree 로 보지 않음 (경로는 stoner 설정에서). 판단 못 하는 것(코드 실행·변수·치환·네트워크)과 비밀값 모양이 든 명령은 그대로 가림 ([remote-answer](docs/spec/remote-answer-v1.md#작업-폴더-안-편집-confinepy-remoteclassify))
- hook 결정으로 답하는 자리 비움 권한 확인(Codex)에 `[이 세션 30분 같은 종류 허용]` 버튼: 그 요청을 허용하고 만료까지 같은 세션의 같은 종류 호출을 자리 비움 중 Codex PermissionRequest hook 이 확인 없이 허용. 키 입력으로 답하는 터미널 모드(Claude 자리 비움 포함)에는 없음 — 키를 받는 창을 채널 요청에 묶을 수 없어서. 줄 수 있는 것은 그 worktree 안 읽기만 하는 Bash 뿐(같은 명령 이름, `git` 하위 명령은 읽기 전용 검사와 같은 해석이라 `git -C dir log` 는 `git log`). 쓰기는 실행 시점에 경로를 강제할 수 없어 허용하지 않고 매번 일반 버튼. 코드 실행(`uv run`·`pytest`·`make`·인터프리터)·WebFetch·MCP 도구도 매번 확인. 하나씩 `grant-allow.log` 에 명령 전체(비밀값 가림, 줄바꿈은 JSON 글자로)를 남기고 못 남기면 자동 허용하지 않음 (`/grant log` 로 최근 것). 허용은 게시한 글 ID 가 있는 확인된 채널 버튼으로만 생기고, 에이전트는 끄기만 가능(`stoner grant --clear`)하며 허용 내용을 볼 수 없음. 줄 수 없음: 위험·가린 확인, 삭제, push·merge, stoner 를 부름, 돈·거래 낱말, dispatcher·보호 중인 세션. `/grant` 목록, `/grant clear` 끄기, `/pending` 에도 보임. 설정 `remote_grant`(on)·`remote_grant_min`(30, 최대 30) ([remote-answer](docs/spec/remote-answer-v1.md#같은-종류-허용-grantpy))
- 채널·에이전트에서 버그 제보 (3단계): 텔레그램 `/bug <설명>` (dispatcher 를 거치지 않고 listen 이 처리) 이 올릴 레포와 가린 본문 미리보기(에이전트 초안은 에이전트가 쓴 설명을 따로)를 `[이슈 올리기] [본문 보기] [취소]` 버튼과 함께 보냄. `/bug` 만 보내면 최근 사건을 버튼으로. 등록은 버튼을 눌렀을 때 한 번만, 같은 사건 이슈가 있으면 새로 만들지 않고 `[그 이슈에 댓글]` 로 물음. gh 로 못 올리면 칸을 채운 양식 주소를 보냄. 초안 만들기·gh 호출은 listen 의 작업 스레드에서 (회신·승인이 멈추지 않음). MCP 도구 `bug_draft` 로 에이전트가 초안을 요청 (1시간 3개) — 올리기는 사용자만. 선택 설정 `incident_notify new` 면 처음 보는 사건을 한 번 `[제보]` 버튼과 함께 알림 (기본 끔). 요약에 올릴 레포를 보여 주고 `bug_repo` 가 바뀌면 채널에 알림
- `stoner bug "무슨 일이 있었나"` (버그 제보 2단계): 환경·알려진 설정 키 이름(동적 키는 개수만)·최근 사건·로그 오류 줄로 이슈 초안을 만들고 내 레포·폴더·회사 이름·`bug_mask_words` 까지 가려, 올릴 레포와 본문 전체를 보여 준 뒤 터미널에서 `y` 를 눌러야만 `gh` 로 등록 (에이전트는 늘 권한 확인) (`e` 는 먼저 편집). 같은 사건 이슈가 있으면 댓글 제안, `gh` 가 없거나 로그인 안 됐으면 칸을 채운 이슈 양식을 엶. `--incident <지문>`·`--dry-run`, 터미널이 아니면 초안만, 보안 문제로 보이면 SECURITY.md 안내. 같은 칸의 이슈 양식 `.github/ISSUE_TEMPLATE/bug.yml`, 설정 `bug_repo` ([설치 문서](docs/install.ko.md#문제-제보))
- 사건 기록 (버그 제보 1단계): hook(Python·Rust)·권한 확인 알림 hook·MCP 도구·listen·CLI 의 처리 못 한 예외와 느린 처리(hook 800ms·MCP 도구 3초·listen 메시지 1건이나 관리 1회차 5초 이상, 단계별 시간 포함)를 데이터 폴더의 `incidents.jsonl` 에 남김 (`database is locked` 도 남도록 DB 가 아닌 파일, 돌릴 때 잠가서 동시에 써도 잃지 않고, 같은 오류가 반복되면 traceback 은 하루 한 번만). 쓸 때 봇·GitHub·Anthropic·OpenAI·AWS 토큰·JWT·Bearer·`password=` 꼴 값·URL 키·stoner 밖 경로(따옴표·`file:`·공백·상대 경로 포함)·사용자·호스트 이름·이메일·대화·그룹 ID·지갑·티켓 키·세션 ID 를 가리고, 읽을 때 지문으로 묶음. `stoner doctor` 에 최근 7일 상위 5개, `stoner bug` 로 목록(`-v` 는 최근 traceback 포함), `stoner bug --clear <지문>` 으로 해결 표시 (다시 나면 재발 표시). 기준: `incident_slow_hook_ms`·`incident_slow_mcp_ms`·`incident_slow_listen_ms` (0 이면 끔). 기존 `hook-errors.log` 는 그대로
- 작업 태그: `stoner tag [add|rm] <태그>… [--ticket KEY]`, MCP `tag`, handoff 에 `send --tag` (받은 세션이 그 뒤 작업한 작업에 붙음). `stoner status --tag`, MCP `status`/`who` 의 tag 로 거르기, status·who·top 에 `#태그` 표시 ([message v1](docs/spec/message-v1.md))
- Orca 터미널 안 세션도 원격 답변 (버튼·답장): 세션 터미널을 cmux 탭 → herdr pane → Orca 터미널(`ORCA_TERMINAL_HANDLE`) 순으로 찾음. 입력 대기 답은 그 글이 Orca 화면에 보일 때만, `orca terminal send` 는 guard 확인 ([remote-answer v1](docs/spec/remote-answer-v1.md))
- mise 설정 파일(`mise[.<env>][.local].toml`·`.mise…`, `.mise/`·`mise/`(`~/.config/mise` 포함) 폴더의 `config…toml`)도 `.envrc` 처럼 자동 실행 파일로 봄: `[hooks]`·`[tasks]` 가 폴더에 들어올 때 코드를 실행하므로 쓰기 전에 확인
- Slack 사용자용 가이드 [docs/guide/slack.ko.md](docs/guide/slack.ko.md)
- 승인 전용 대화: 승인 글(스크립트 실행·위험 권한 확인)에 `[✅ 실행][❌ 거부]` 버튼 — 코드 입력과 같은 검증 + 그 버튼 글·메모리 1회용 nonce, 위험도 높음은 `[⚠️ 정말 실행]` 2단계, 코드 직접 입력도 그대로, `run_buttons off` 로 끔. 글 머리에 stoner 규칙 요약(무엇·위험도 낮/중/높·영향과 되돌림, 명령 글자로만), 에이전트 요약은 "에이전트 주장 (확인 안 됨)" 으로 표시. 그 다음 별도 글로 AI 참고 설명 (버튼 없음·승인에 영향 없음, 입력은 원문만, 규칙 '높음' 인데 '안전' 이면 경고, 승인된 `summarizer` 필요, `run_ai_explain off` 로 끔) ([user-run](docs/spec/user-run-v1.md#승인-대화-버튼규칙-요약ai-참고-설명))
- 위험 분류(삭제·push·권한·비밀값 등)에 걸린 Bash 권한 확인을 사용자 승인 전용 대화(`run_chat`)로: 명령 원문(에이전트 설명 없음)과 1회용 코드를 올리고 (처리·만료 뒤 글 내용은 지움, 비밀값 모양이 든 명령은 대상 아님) `/run <코드>`(허용)·`/run no <코드>`(거부)로 답함. 일반 대화·dispatcher 에는 지금처럼 가린 알림만. 원격 실행이 꺼져 있거나 승인 전용 대화가 없으면 지금 동작 그대로 ([remote-answer](docs/spec/remote-answer-v1.md))

### 변경
- `wake_terminal` 기본값을 켜짐으로 바꿈: 깨울 대기자가 없는 쉬는 세션도 cmux 탭·herdr pane·Orca 터미널에 고정 알림 문구를 넣어 깨움 (고정 문구만, cmux 는 쓰던 글·확인 창이 있으면 거절, herdr 는 idle pane 만). 직접 `off` 로 둔 설정은 그대로 꺼짐. `stoner setup`·`stoner doctor` 에 켜짐과 끄는 방법(`stoner config set wake_terminal off`) 표시. 세션 무응답 알림은 꺼 둔 경우에만 다시 켜는 방법을 안내

### 수정
- cmux에서 대기 탭을 자동으로 되돌릴 때 기존 workspace와 새로 만든 workspace 모두 `--focus false`를 사용함. 복귀 도중 사용자가 다른 탭을 선택해도 그 선택을 유지하고, 보고 있던 탭 자체가 이동하면 cmux가 이후 선택을 처리함.
- Claude·Codex의 활성 dispatcher는 cmux·herdr에서 대기, 복귀, 레인 재분류 중에도 현재 workspace에 머무름.
- cmux에서 띄운 Codex 디스패처가 시작 시 훅 검토를 기다리면 채널에 workspace를 알리고 자동 교체를 보류함. 원래 세션이 등록되면 대기 요청을 그 세션으로 보냄.
- `/run`·권한 승인 카드의 위험도가 거의 늘 '높음'이던 것을 의미 있게 고침. 높음은 정말 위험한 것만: 임시 폴더 밖 삭제·force push·`reset --hard`·이력 덮어쓰기·PR merge·저장소 관리·sudo·launchd·stoner·ssh·에이전트 설정·launchd 파일 쓰기·비밀값·받은 코드 실행·안을 못 보는 셸·다른 언어 실행·이름을 알 수 없는 명령·운영 서버 ssh·거래·송금. 중간은 보통 쓰기·네트워크·뒤에서 도는 작업·안이 보이는 `sh -c`·테스트 실행·`cmux send`·`stoner update`·`send`·`close`. 낮음은 읽기만 하는 것과 cmux 키 누르기 승인 묶음. 모르는 프로그램은 그대로 알리고 설명하지만 그것만으로는 중간. 명령 낱말은 셸 파서로 나눠서 주석·echo/printf 글·파일로 쓰는 heredoc 글·셸 내장(`set`·`export`·`for`·`[ ]` …)·변수 대입·검색어를 명령으로 세지 않음
- 셸 파싱(`shellscan`)이 따옴표 대입(`LOG="$HOME/x"`)·배열(`A=(…)`)·here-string(`<<<"$x"`)·산술(`$((…))`) 하나 때문에 읽기를 포기하지 않음. 예전엔 그때 주석·파일로 쓰는 글까지 원문 전체를 판정해서, 주석이나 쓰는 파일에만 있는 `~/.stoner`·`stoner query` 로 guard 가 확인을 물었음. 인터프리터가 실행하는 코드는 그대로 전부 판정
- 요청 할 일표가 실제 상황과 어긋나던 것: 주인 세션이 끝난 줄은 저장 상태(손으로 둔 `waiting-user` 등)와 상관없이 "세션 끝남 · 확인 필요" 로 따로 묶음 (`stoner top` `f` 거르기에도). '조용' 표시는 권한·질문 창이 떠 있을 때만 빼고 판정해서, 손으로 `waiting-user` 로 둔 줄도 오래 그대로면 표시됨. Codex 주인은 대화들이 같이 쓰는 app-server 데몬 pid 대신 sync 의 종료 기록으로 끝남을 판정
- `stoner task add|set --handoff <id>` (MCP `task` 의 `handoff`): 손으로 넣은 줄을 handoff 에 이어 넘겨받은 세션의 ack·답장을 따라가게 함 (add 는 맡은 세션을 안 주면 받은 세션)
- 업데이트 뒤 한 번, 이어진 dispatcher 를 못 알아보던 동안 줄이 안 생긴 최근 72시간 dispatcher handoff 를 할 일표에 채움: 채널 요청 refs 가 있으면 원 요청 줄에, 같은 세션 앞 손으로 넣은 줄이 있으면 그 줄에 잇고, 나머지는 ack 상태를 따른 새 줄
- worktree 가 티켓 작업이 된 뒤 `stoner tag` 목록에 같은 작업이 티켓·옛 경로로 두 번 나오던 문제 수정
- `stoner install-mcp --codex-approve` (`--codex-approve-readonly` 의 새 이름, 옛 이름도 됨)가 stoner 가 이미 등록돼 있어도 빠진 Codex 도구 승인(MCP 작업 세션 변경 뒤의 `send`·`ack`)만 더함. 여러 번 실행해도 같고 `--dry-run` 도 됨. 플래그 없이 터미널이 아닌 곳(`/run` 등)에서 돌리면 전에는 승인 질문을 조용히 건너뛰었는데, 이제 빠진 도구와 추가하는 플래그를 알려 줌
- 턴 중인 Codex 세션에 온 답장이 묻히지 않음. 전에는 cmux agent 알림으로 보내고 '전달됨' 으로 기록했는데 Codex 는 그 알림을 읽지 않아서 `PostToolUse` 주입도 턴 끝의 `codex queue` 도 그 메시지를 건너뜀. 이제 프롬프트 hook 이 도는 Codex 는 그런 메시지를 그대로 두고, Codex `Stop` hook 이 바로 `stoner deliver` 를 띄워 턴이 끝나면 `codex queue` 로 전달
- 넘겨받은 일이 열려 있는 작업 세션이 터미널에 질문을 남기고 턴을 끝내면 (Codex `Stop` 의 `last_assistant_message` 가 `?`·`까요` 로 끝남) 그 질문(끝 400자)을 handoff 발신자에게 회신으로 보냄. 같은 턴에 그 발신자에게 이미 회신했으면 보내지 않음
- stoner 가 띄운 Codex 작업 세션이 Codex 확인 창에서 멈추면 dispatcher 에도 깨우는 알림 하나 (대기 하나에 하나, 병렬 도구 호출이어도). 전에는 사용자 채널에만 알림
- Codex 작업 세션은 CLI 대신 stoner MCP 도구(`inbox`·`ack`·`send`, `session` 지정)를 쓰고, `stoner install-mcp` 가 읽기 도구와 함께 `send`·`ack` 도 Codex 에서 승인 없이 쓰게 등록. MCP 서버는 Codex sandbox 밖에서 돌아서 나중에 `~/.stoner` 를 Codex 쓰기 허용 폴더에서 빼도 확인 창이 늘지 않음. 기존 Codex 설정에는 `stoner install-mcp`(또는 `stoner setup`)를 다시 실행하면 두 도구가 추가됨
- `send --to new --engine codex` 로 띄운 Codex 작업 세션 이름이 넘긴 일의 제목(subject, 없으면 첫 줄)으로 나옴. 전에는 모든 작업 세션이 같은 안내문에서 지은 Codex 자동 제목("Stoner 작업 세션 처리")이었음. 이름은 `spawned_work.title` 에 남겨 기동 자리표시와 실제 스레드에 옮기고, 제목 갱신에서 `session_index.jsonl` 보다 먼저 쓰며, Codex 안내문 첫 줄에도 넣어 Codex 자체 목록에서도 구분됨. Claude 작업 세션은 `--name` 그대로, 안내문도 그대로
- Codex 확인 창이 떠 있는 동안 탭이 대기 workspace 로 옮겨짐. 탭 옮기기가 Codex 에 없는 `Notification` hook 에서만 돌아서 Codex 대기는 기록만 되고 옮겨지지 않았음. 이제 Codex 는 확인 창이 뜨기 전 `PermissionRequest` hook 에서 옮김
- "Codex 승인 대기" 알림이 대기 하나에 하나만 감. Codex 는 병렬 도구 호출마다 수 ms 간격으로 `PermissionRequest` 를 보내서 한 대기에 알림이 두 번 갔음. 같은 대기에 보낼·보낸 알림이 있으면 다음 것은 넣지 않음 (만료·실패한 것은 세지 않음)
- 끝난 handoff 를 상태 없이 다시 확인(`ack`, CLI·MCP)해도 확인 시각을 옮기지 않음. 하루 넘게 지난 예전 기록의 완료 항목이 할 일표 최근 완료에 다시 보이지 않고, 끝난 작업 세션 탭 닫기도 다시 읽기 때문에 늦춰지지 않음.
- Rust hook(`stoner-hook`)도 SessionStart 에서 resume 한 세션의 터미널 기록(`env_stack`·`cmux_surface`)을 지금 값으로 바꿈 (Python hook 과 같게). 전에는 Rust hook 을 설치하면 다른 터미널(cmux → Orca)에서 resume 한 세션이 `who`·`top` 에 옛 터미널로 보였음.
- 작업 세션이 쓸 수 있는 행으로 승인하지 않음: Codex workspace-write 의 쓰기 허용 폴더에 `~/.stoner` 가 들 수 있어서, 에이전트가 stoner DB 에 허용 행이나 '허용' 답을 직접 써 넣을 수 있었음. 작업 세션이 고칠 수 없는 승인 저장소가 생기기 전까지(`store.approvals_trusted`, 지금은 꺼짐. 설정도 같은 DB 라 설정으로는 못 켬) `[이 세션 같은 종류 허용]` 버튼을 달지 않고, 남은 허용 행은 Python·Rust hook 모두, PreToolUse 에서도 Codex 자리 비움 PermissionRequest 에서도 쓰지 않음. Codex 자리 비움도 채널 답을 기다리지 않고 Codex 확인 창으로 감. 기록과 닫기를 한 트랜잭션으로 해서 listen 이 그 요청에 버튼을 보내지 않음. 예전 버전이 남긴 그런 요청(대기·dispatcher 에 넘김·dispatcher 글에 붙음)은 버튼 없이 닫고, 이미 보낸 버튼의 답은 만료 직후에도 받지 않음. hook 입력만 보고 정하는 거부(위험·잘림)는 그대로. 다시 켜질 때를 위해 허용은 준 worktree 안 읽기만 덮음 — `cd`·인자 경로·`<` 입력이 그 밖이면 빼고, 허용 행에 그 폴더를 남김. git 은 읽기 전용이어도 늘 뺌 — 실제로 읽는 곳(공용 git 폴더·`core.worktree`·include·`GIT_*` 변수)과 색인 고쳐 쓰기를 git 을 흉내 내지 않고 확정할 수 없어서. 신뢰할 수 있는 승인 설계로 다시 켤 때 정할 후속 과제. git 메타데이터를 못 읽거나 못 풀어도 일반 권한 요청 기록은 끊기지 않음 ([remote-answer](docs/spec/remote-answer-v1.md#승인-저장소-신뢰-storeapprovals_trusted))
- Codex 초기 설정에서 기본 stoner 설치 경로와 사용자 지정 설치 경로를 모두 새 쓰기 권한에서 제외. PATH 에 Codex CLI 가 있으면 `stoner install-mcp` 는 없는 Codex 설정 파일을 새로 만듦.
- role 기록은 옛 세션 ID 에 남고 이어진 새 세션 ID(fork·resume 으로 `continued_in` 합쳐짐)로 일하는 dispatcher 를 할 일표가 다시 알아봄: `stoner task set` (CLI·MCP·dispatcher 입력창의 `!`) 이 '맡은 세션·dispatcher·터미널에서만 고칠 수 있음' 으로 거부하지 않고, 그 dispatcher 의 handoff 로 할 일 줄이 다시 생김 (Python·Rust MCP 서버)
- `stoner clean`은 `twg` 미설치로 Jira 조회를 건너뛴 경우를 안내하고, PR 조회에 실패한 레포 이름을 표시함. 해당 레포의 worktree는 AI 정리 후보에서 제외함. `--ai`를 요청했는데 summarizer 설정이 없으면 AI 의견 없이 정리를 계속함.
- Python MCP 서버의 `status` 도구가 늘 `cannot access local variable 'report'` 로 실패하던 문제 (지역 변수가 모듈 이름을 가림, 새 사건 기록으로 발견). Rust MCP 없이 설치한 경우 해당
- 새 세션 ID 로 이어진 dispatcher(fork·resume 으로 `continued_in` 합쳐짐)가 역할·띄운 기록을 잃지 않음: 합칠 때 `session_role`·`spawned_session` 도 새 ID 로 옮기고, 예전에 합쳐져 옛 ID 에 남은 기록은 다음 `stoner sync`·`stoner top` 갱신 때 옮김. guard·확인 창 전달도 이어진 세션을 따라감: 이어진 dispatcher 에 확인 창 대신 거부·'같은 종류 허용' 버튼 안 줌을 적용하고, 그 dispatcher 와 그 dispatcher 가 일을 넘긴 세션의 확인 창이 다시 채널로 감
- 과거 인계 기록을 복구할 때 인계 이후 변경된 항목은 저장된 상태를 유지함. 복구한 항목은 `stoner status`와 `stoner top`에 완료 시각의 상한을 표시하므로 며칠 전에 전달한 작업도 최근 완료 목록에 표시될 수 있음.
- `stoner search`: 표시 시각·최근 순·`--days` 를 마지막 대화 글 시각으로 판정 (세션을 열기만 해도 바뀌는 파일 mtime 때문에 오래된 대화가 최근으로 보이던 문제). 스킬 설명에 지난 세션 찾기 안내
- `stoner clean` 탭 닫기: `--command` 로 띄워 cmux tree 에 tty 가 없는 탭은 그 탭에 기록된 세션 프로세스의 tty 로 찾음 (herdr 안 세션·tty 있는 탭에는 기록값을 안 씀). 에이전트와 같은 프로세스 그룹(MCP 서버 등)은 탭을 남길 사유가 아님. workspace 의 마지막 cmux 탭은 workspace 를 닫음 (close-surface 가 거절함)
- 백그라운드로 옮긴 dispatcher(Claude `--fork-session`, 새 세션 ID)를 다음 입력 전까지 못 깨우던 문제: 옛 ID 의 대기자는 옛 ID 앞 메시지만 보고, 새 세션은 다음 턴이 끝나야 대기자가 생김. 이제 `stoner listen` 이 이어진 Claude dispatcher 가 쉬는데 대기자가 없으면 `STALE_SEC` 을 기다리지 않고 재촉하고, 다음 입력 전까지 메시지를 못 받는다고 채널에 알림. `wake_terminal on` 이면 그 세션 화면을 보여 주는 탭(`claude attach <id>` 또는 옛 세션 창)에 고정 알림 문구를 입력
- 소스 폴더를 옮긴 뒤 `stoner setup`·`install-skill` 이 옛 소스를 가리키는 스킬 링크를 "다른 파일 있음" 으로 건너뛰고 깨진 링크에서는 실패해서, 에이전트가 계속 옛 스킬을 읽던 문제. 다른 위치의 stoner 스킬(`…/skills/stoner`)을 가리키는 링크와 그 모양의 깨진 링크는 지금 소스로 바꿈. 그 밖의 파일·링크는 그대로
- 터미널 Claude CLI 만 로그아웃이고 세션(데스크톱 앱 등)은 정상일 때 "로그인 만료" 알림과 "풀림" 이 5분마다 반복되던 문제: 세션 정상 응답으로 풀린 뒤 `claude auth status` 결과가 그대로면 같은 결과로는 다시 알리지 않음. 결과가 바뀌면(다시 로그인 등) 원래대로 판정, 실제 세션 만료는 `StopFailure` hook 으로 잡음 ([규격](docs/spec/account-v1.md#풀림))
- 다른 터미널에서 resume 한 세션(cmux → Orca 등)이 옛 env_stack·cmux_surface 를 그대로 써서 who 가 cmux 로 보여 주고 top 이 옛 cmux 탭으로 이동하려던 문제: SessionStart 때 지금 값으로 바꿈
- 고정(pinned) cmux workspace 의 마지막 탭은 workspace 를 닫지 않고 남김
- 감시기(launchd)가 cmux 탭을 못 닫던 문제: cmux 밖에서는 `close-surface` 에 workspace 를 줘야 해서(`requires --workspace or --window`) 끝난 작업 세션·옛 디스패처 탭 닫기가 조용히 실패함. 이제 탭이 있는 workspace·창을 찾아 붙이고, workspace 의 마지막 탭이면 그 workspace 를 닫음
- Slack relay 요청 표시(`peer = relay`)가 세션 전체에 남아, 그 뒤 사용자가 터미널에서 직접 시킨 일도 제한되던 문제 (dispatcher 가 Codex 세션에 일을 못 넘김): 사용자가 직접 입력한 프롬프트(UserPromptSubmit)가 오면 그 세션의 relay 표시를 풂. 그 턴이나 다음에 relay 메시지가 다시 전달되면 다시 붙음. stoner 가 입력창에 넣은 깨우기 알림·채널 답장은 사용자 입력으로 보지 않음 (새 테이블 `typed_prompt`). 다른 사람 요청 표시는 그대로 세션 단위
- dispatcher 가 입력 대기에도 `--ask` 를 붙여 요약과 같은 내용이 두 번 올라가던 문제: 입력 대기는 버튼이 없으므로 안내문·넘김 메시지가 `--ask` 없이 답에 필요한 내용까지 요약하라고 함 ([규격](docs/spec/remote-answer-v1.md))
- guard 오판 줄임: `base64 -d` 는 출력이 실행될 수 없는 모양(맨 바깥 파이프 끝에서 보기·파일 쓰기)만 외부로 내보내기 확인에서 뺌 (`bash -c "$(…)"`·`<<<`·`<(…)` 등 나머지는 그대로 확인). 터미널에 입력 넣기(`herdr agent prompt`·`cmux send`·`tmux send-keys` 등)는 확인 — 표시가 붙은 세션이 자기 pane 에 프롬프트를 넣어 relay 표시를 풀지 못하게. 자기 세션 ID 의 `tool-results`·`scratchpad` 폴더는 worktree 밖 확인에서 제외 ([relay v1](docs/spec/relay-v1.md))
- 원격 답이 백그라운드로 옮긴 세션의 엉뚱한 herdr pane 으로 가던 문제: pane 후보가 여럿이면 그 질문·확인 창이 화면에 보이는 pane 을 고르고, 못 고르면 입력하지 않음. 터미널을 모르는 세션의 질문은 원격으로 답할 수 없어 채널에 올리지 않음 (자리 비움·위험 작업 경고는 그대로) ([규격](docs/spec/remote-answer-v1.md))
- 승인 버튼·규칙 요약·AI 설명 (#8 보안 리뷰 후속): 규칙 요약이 `/bin/rm -rf`·`$'\x72\x6d'`·`python3 - <<EOF`·`bash x.sh`·`trash`·`docker system prune`·`npx`/`uvx`·`stoner config set` 등을 낮음으로 보던 것 — 확실한 읽기 전용만 낮음, 모르는 명령은 최소 중간, 삭제·다른 셸/언어 실행·이름을 알 수 없는 명령은 높음 ("조회·읽기로 보임" 문구 뺌). AI 설명은 기본 꺼짐, 켜기(`run_ai_explain`)와 명령(`run_explain_command`, report 의 `summarizer` 안 씀)은 터미널 승인 필요, 빈 임시 폴더·최소 환경변수에서 실행 (claude 명령은 `--tools ""` 필수). 글에 지금 붙은 버튼이 stoner 가 단 것과 다르면 누름을 받지 않고 요청을 취소 (봇 토큰이 새면 버튼만 바꿔칠 수 있음). AI 설명의 stoner 글 흉내 줄은 빼고 나머지는 `┆` 로 시작, 스크립트 실행의 AI 설명 글도 요청이 닫히면 지움
- guard 우회 막기 (사후 리뷰): `cat stoner send "<경로>"`·`cat stoner query "<DB 경로>"` 처럼 다른 명령의 인자로 나온 `stoner send` 뒤 따옴표 경로를 메시지 글로 빼서 비밀값·DB 직접 읽기가 통과하던 문제 (메시지 명령은 명령 이름 자리의 `stoner` 와 `uv run`·`uvx`·`pipx run` 바로 뒤의 `stoner` 만). `stoner log --fil listen`·`send --fro x`·`guard --of all` 처럼 옵션 줄임말로 옵션 이름 판정을 우회하던 문제 — stoner CLI 의 모든 하위 명령에서 옵션 줄임말을 받지 않음 (`--file`·`--from` 처럼 전체 이름을 써야 함)
- 채널 답장 줄 `[답장 → …]`: 전달한 제3자 글·승인한 다른 사람의 글·agentnet 으로 받은 글에 답장하면 '사용자가 보낸 글' 로 표시되고 전달 표시가 빠지던 문제 (이제 `사용자가 전달한 글 (원문 작성자는 사용자가 아님)` 등). 서명 `· #id` 로 대상을 찾는 것은 봇이 올린 글이고 그 메시지를 그 채널로 보낸 기록이 있을 때만. 세션 제목은 줄바꿈·괄호·따옴표를 정리하고 줄여서 넣음
- 문서: agentnet 답장은 [보내기] 확인 없이 바로 체인에 게시됨(건당 ≈ 0.44 BFC, 승인한 그 에이전트에게 받은 세션이 보내는 답장·handoff 영수증)을 docs/agentnet 에 맞게 적고, dispatcher 안내문에 `from external:net` 은 사용자 본인이 아님을 명시
- 이미 있던 표에 새로 넣은 열(#54 의 `user_run.tell_output`, #53 의 `spawned_work.closed_at`)이 기존 DB 에 생기지 않아, `stoner update` 뒤 listen 로그에 3초마다 `run flush error: OperationalError: no such column: tell_output` 이 남던 문제. 다음 시작 때 두 열을 넣음
- agentnet 보안 검토·재리뷰 2회 반영 ([agentnet v0](docs/spec/agentnet-v0-draft.md#보안-검토-반영-2026-11-25)): 보내기는 게시 계획에 묶음 (최대 비용 선예약, tx 를 보내기 전 기록, 결과를 모르면 예약·계획 유지, 같은 원문만 재전송 — 중복 게시·장부 누락 없음, 확인 화면에 조각 수·수수료·최대 합계·첨부 해시와 제목·본문 전부). 받기는 이벤트 단위 격리, 보낸 에이전트별 중복 제거(받은 id `<봉투 id>.<보낸 에이전트>`), 게시 블록 시각 기준 위임·만료 검사, 첨부 16개·1MB, 보조 RPC 로그는 블록 해시가 같을 때만. init·서명은 배포 정보의 체인과 대조하고 배포별 상태·장부(`@chainId:registry:mailbox`), 키 교체는 단계별 기록·복구, 콘솔은 분리한 테스트 프로필에서만, net 상태 명령은 guard 확인. 컨트랙트(AgentRegistry 양도 때 키 지움·StampEscrow 정산 격리·30일 회수)는 새 배포에만 적용. 반영 전에 보류 중이던 agentnet 알림의 버튼은 동작하지 않음
- Claude 사용 한도·로그인 만료 동안 `stoner listen` 이 재촉과 watchdog 을 통째로 멈춰, Codex dispatcher (와 직접 연결된 Codex 세션)를 깨우지 않아 사용자 메시지가 한도가 풀릴 때까지 기다리던 문제. 계정 막힘은 이제 Claude 세션에만 적용. `wake_terminal` 이 켜져 있으면 쉬는 Codex dispatcher 입력창에 고정 문구를 넣음 (늦은 메시지가 여러 개여도 한 회차에 한 번)
- listen 이 dispatcher 를 띄우지 못하면(사용자 지정 `dispatcher_command` 거부, Codex dispatcher 로 넘길 수 없는 보호 요청 등) 로그만 남기고 재시도해 아무도 모르던 문제. 이제 이유마다 한 번 채널에 `⚠️ dispatcher 띄우기 실패: <이유>` 를 알림 (dispatcher 가 Codex 였으면 `/dispatcher new claude` 안내 포함). 같은 이유로 재시도할 때는 다시 알리지 않음
- 로그 비밀값 가림: agentRef(`eip155:<chainId>:0x…/<번호>`)의 `<chainId>:0x<주소>` 를 봇 토큰으로 잘못 가려 listen 로그에서 받는 에이전트가 안 보이던 문제 (공개 주소라 남김). 주소 속 계정(`user:pass@`)과 경로·쿼리의 긴 키(RPC API 키·webhook 주소)는 가림 (`agentnet 보조 RPC 실패 (<주소>)` 줄 등)
- 승인 메모(#38)를 아무 세션이나 나중에 넓히거나 늘릴 수 있던 문제: approved 메모를 고치거나(본문·종류·근거·`--until`) approved 로 바꾸려면 그 메모의 마지막 변경 뒤에 사용자가 보낸 메시지를 근거로 붙여야 함 (새 칸 `changed_at`: 고침·닫음·다시 엶, Rust MCP 도 적음). 닫힌 승인을 다시 여는 것(`--undo`)도 같은 검사, 근거 메시지 하나는 메모 하나에만 (`<채널>:<ID>` 표기도 같은 메시지로 봄). 근거는 받은 지 `memo_source_max_age_sec`(기본 24시간) 안이어야 하고, 승인에는 `memo_approved_max_sec`(기본 14일) 안의 `--until` 이 꼭 필요 (채널 `/memo [APPROVED]` 는 그 최대 기한). 두 설정은 줄이는 쪽만 반영 (더 큰 값·`inf`·`nan` 은 기본값). 승인 거두기(다른 종류로 바꾸기)는 근거 없이 됨. 아무 작업에도 붙지 않은 열린 approved·pending 메모에 "붙은 작업 없음" 표시 (`stoner clean` 에서 지키는 worktree 가 없음)
- 원격 권한 알림의 위험 분류 오탐: 삭제·push·강제·권한·원격 실행·종료는 실제로 실행되는 명령만 봄 (메시지 본문·따옴표 글·`cat`·`tee` 로 쓰는 heredoc 글·에이전트 설명 속 낱말로 내용을 가리고 버튼을 빼지 않음, 셸·인터프리터가 실행하는 글은 따옴표를 벗겨서도 봄). 비밀값 가림과 자리 비움의 긴 명령·허용 목록 규칙은 그대로
- guard 우회 막기 (shellscan): 산술 명령 `(( x = 1<<EOF ))` 의 `<<` 를 heredoc 으로 잘못 읽어 다음 줄의 실행 명령을 판정에서 빼던 문제, 명령 이름이 변수(`"$SHELL" <<'EOF'`, `read a <<'EOF'` 뒤 `$a`)이거나 글을 변수에 담는 명령(`read`·`mapfile`·`readarray`·`printf -v`)이면 heredoc·인자를 빼지 않음, 따옴표로 감싼 옵션(`"--from=x"`·`"--attach=경로"`)을 메시지 본문으로 보던 문제
- 권한 버튼이 만료되면 창이 열려 있어도 원격으로 다시 받을 방법이 없던 문제 ([규격](docs/spec/remote-answer-v1.md#만료된-버튼-다시-받기)): Telegram `/pending` (listen 이 직접 처리, 디스패처 안 거침) 이 세션마다 열린 창을 보여 주고, 기록한 그 창이 화면에 아직 떠 있고 그 뒤 활동이 없으면 새 token·새 시간으로 버튼을 다시 보냄. dispatcher 는 `stoner send --ask <옛 token>` 으로 같은 일을 함. 답했거나 닫힌 창·위험 작업·긴 명령·자리 비움은 그대로 거절, 승인은 사용자 버튼으로만. 보낸 버튼이 만료될 때 창이 아직 화면에 있으면 채널에 `/pending` 안내 글 1회. 위험 작업 알림에 "원격으로는 답할 수 없음" 을 분명히 적음
- `stoner watchdog` 의 디스패처 확인 창 자동 거부가 거의 동작하지 않던 문제: listen 이 먼저 버튼을 만료(expired)시키면 열린 창에서 빠졌음 → expired 도 열린 창으로 봄 (화면 확인은 그대로). 다시 발급한 창의 열린 시각은 처음 시각
- dispatcher 중계에서 kind 를 빠뜨려 쉬는 세션이 깨어나지 않던 문제: dispatcher 세션으로 가는 event 는 `priority: wake` 로, dispatcher 가 handoff 를 `--ref` 로 달아 세션에 넘기는 event 는 handoff 로 보냄. dispatcher 안내문 7번에 다른 세션 중계는 `--kind handoff` 명시
- guard 오탐: Bash 명령은 실제로 실행되는 글자만 판정. `stoner send`·`memo`·`report` 본문, `echo`·`printf`, `git commit -m`, `gh --title·--body` 의 따옴표 인자와 셸·인터프리터가 아닌 명령의 heredoc 글 속 낱말로 확인 창이 뜨지 않음 (그 안의 `$(…)`·백틱·변수는 그대로 판정, 리다이렉트 대상은 남김, 문법을 못 읽으면 예전처럼 전체 판정). DB 인터프리터 검사는 셸·인터프리터가 실제로 실행하는 글에만
- Stop 깨우기 대기자가 살아 있는 채로 프롬프트 없이 다음 턴이 시작돼 확인 창에 멈추면, 그동안 온 메시지를 '전달됨' 으로 가져가 감시에서 빠지던 문제: 권한 확인(PermissionRequest·permission_prompt·elicitation_dialog) hook 에서 대기자를 내림
- stoner 자기 보호(모든 세션)가 listen 다시 띄우기(`stoner listen --restart`, `launchctl … dev.stoner.*`), launchd 환경변수 바꾸기(`launchctl setenv|unsetenv`), 설치된 stoner 코드(설치가 링크하는 소스 checkout 포함)·launchd 가 띄우는 `stoner` 실행 파일·`dev.stoner.*` plist 쓰기에도 확인을 받음: 데이터 폴더를 건드리지 않고 listen 이 실행하는 것을 바꾸는 길. 키체인의 `stoner.*` 항목을 다루거나 키체인 전체를 내보내는 `security` 명령도 확인 (봇 토큰이 있으면 승인 요청 글을 고칠 수 있음)

- 채널에서 '답장' 으로 보낸 말이 무엇에 대한 답장인지 받는 세션이 몰라 되묻던 문제 ([ingress v1](docs/spec/ingress-v1.md#저장)): Telegram 에서 특정 글에 답장하면 우편함 메시지 본문 첫 줄에 `[답장 → #<id> · <보낸 쪽> 가 <시각> 에 보낸 글 "<앞부분>"]` 을 붙임. 대상이 권한 확인·질문 버튼 글이면 `원격 질문 token <token>`(위험 작업은 내용 없이), `--ask` 로 질문을 붙인 글이면 그 token 도, stoner 기록에 없는 글(감시 알림·나눠 보낸 글의 뒷부분 등)이면 Telegram 이 준 원문 앞부분(끝 서명의 `#id` 로 메시지를 찾음), 일부만 인용했으면 그 인용도. hook 주입·깨우기·MCP `inbox` 에 그대로 보이고 `stoner inbox` 는 안내 줄(`[…]`) 다음의 첫 본문 줄까지 보여 줌. dispatcher 안내문 1번에 설명 추가
### 추가
- `stoner update --source <git URL|폴더> [--dir <폴더>]`: 다른 레포 안에 복사해 둔 stoner(vendored copy)로 설치한 것을 한 번에 다른 checkout 으로 옮김. URL 이면 기본 `~/stoner` 에 clone (이미 있는 폴더는 같은 URL 의 깨끗한 clone 일 때만), 새 소스의 `install.sh` 가 `~/.stoner/venv` 를 다시 설치하고 `~/.stoner/src`·스킬 링크를 바꿈. 데이터·설정·hook·MCP·launchd 는 그대로. 되돌리기용 옛 경로(`sh <옛 소스>/install.sh`)를 보여 주고 설정 `previous_source` 에 남김. vendored 사본에서 그냥 `stoner update` 를 하면 이 안내를 보여 줌 ([설치](docs/install.ko.md#다른-레포-안-사본vendored-copy에서-옮기기)). 터미널에서만 진행하고 받기 전에 물음 (다른 곳의 `install.sh` 를 실행하므로, guard 도 확인).
- `stoner clean` 이 지운 worktree 에 붙은 터미널 탭(herdr pane·cmux 탭)도 닫음: 셸·프로세스 cwd 가 그 worktree 안이거나 그 worktree 를 마지막으로 작업한 세션이 도는 탭. 지금 명령을 실행한 탭, 에이전트가 아닌 프로그램이 도는 탭, 작업 중이거나 권한 확인·질문을 기다리는 에이전트 탭, 끝나지 않은 세션(쉬는 dispatcher 등)의 탭, 화면에 작업 중 표시나 보내지 않은 입력이 있는 cmux 탭은 남김. dry-run 은 목록만, `--apply` 는 실제로 지운 worktree 의 탭만 닫음
- `stoner close <세션 ID 또는 앞 8자 이상>…`: stoner 가 띄운 세션의 터미널 탭(cmux 탭·herdr pane)을 닫음 — 에이전트 세션은 탭을 직접 못 닫아서(cmux 탭 닫기는 Claude 권한 확인에 걸림) stoner 가 대신 닫고, 닫아도 되는지는 stoner 가 기록으로 확인. 닫는 것은 ① stoner 가 띄운 기록이 있는 세션만 (`--to new` 작업 세션 = 새 표 `spawned_work`, 디스패처 = `spawned_session`. 사용자가 직접 연 탭·지금 디스패처는 안 닫음) ② 작업 세션은 끝났을 때만 (그 세션 앞 handoff 가 모두 completed·failed·declined, 못 받은 메시지 없음. 옛 디스패처는 못 받은 메시지를 지금 디스패처로 옮긴 뒤) ③ 쉬고 있을 때만 (프로세스 목록으로 확인한 그 세션의 화면에 작업 중·확인 창 표시가 없고 `watchdog_busy_sec` 안 hook 활동이 없음). 못 닫으면 세션마다 이유를 보여 주고 종료 코드 1. 닫으면 그 탭의 에이전트도 끝나고 `claude --resume <ID>` (Codex 세션은 `codex resume <ID>`) 로 다시 열 수 있음. 한 번 닫은 세션은 다시 닫지 않음 (`closed_at` — 다시 연 탭은 사용자 탭). 이 변경 전에 띄운 작업 세션은 기록이 없어 닫지 않음. dispatcher 안내문 10번에 사용법 추가
- dispatcher 읽기 경로 ([message v1](docs/spec/message-v1.md#기록-조회)): `~/.stoner` 의 DB·로그를 직접 열지 않고 필요한 것만 명령으로 봄. `stoner net status [<메시지 id|tx|봉투 id>]` — agentnet 발송의 확인·게시 상태, tx 해시, 영수증 블록·Posted 이벤트·확인 블록(`net_confirm_tag`), 받는 쪽 답(답장·handoff 영수증, 승인 전 글 내용은 안 보임). 키·지갑은 읽지 않고 읽기 RPC 두 번만 (`--offline` 은 DB 만). `stoner log --msg <id>` — 메시지 한 건의 배달 기록(받는 세션 생존·깨우기 대기자, 배달 어댑터·걸린 시간·ack, 감시의 깨우기 횟수·한 일·알림, 채널·agentnet 발송 상태·오류, 답장·넘긴 메시지, listen 로그의 그 메시지 줄), `stoner log --delivery [-n N] [--session <ID 앞부분>]` — 최근 메시지의 배달 상태 한 줄씩, `stoner log --file listen|watchdog|dispatcher|sync|report|hook-errors [-n N] [--grep 글]` — stoner 로그 끝부분 (이름으로만 고름, 토큰·주소 속 키 가림), `stoner query "SELECT …"` — 읽기 전용 SQL (SQLite authorizer 로 SELECT 한 문장과 허용한 표·열만: 메시지·배달·발송·세션·감시 기록. `setting`·`remote_ask`·`memo` 등은 못 읽고 승인 전 받은 글 `inbound.text` 는 NULL, `--tables`·`--json`·`--limit`). guard 는 풀지 않음: dispatcher 가 DB·로그 파일을 직접 여는 것은 그대로 거부하고 위 명령을 안내함 (sqlite3 CLI 는 `-readonly` 여도 `readfile()`·`fsdir()`·`.shell` 로 다른 파일을 읽고 명령을 실행하며, 같은 파일에 설정·보류 중인 받은 글이 있어서 예외를 두지 않음). `stoner query`·`stoner log --file` 은 dispatcher 만 확인 없이 쓰고 다른 세션은 확인(표시가 붙은 세션은 차단). dispatcher 안내문 11번 추가
- 사용자 승인 원격 실행 ([규격](docs/spec/user-run-v1.md), 기본 꺼짐): 에이전트가 `stoner run request <경로> --summary "…"` 로 스크립트를 등록하면 stoner listen 이 승인 전용 대화(`run_chat`, dispatcher 대화와 다른 대화)에 경로·크기·sha256·내용(첨부 파일)과 1회용 6자리 코드를 올리고, 승인 사용자(`run_allowed_users`)가 그 대화에 `/run <코드>` 를 입력해야만 listen 이 실행해 종료 코드·출력 끝부분을 회신 (등록한 세션에도 알림). 모델·세션·dispatcher 를 거치지 않음: 검증은 `ingress.route` 맨 앞에서 하고 승인 전용 대화의 말은 우편함으로 넘기지 않음, 실행을 시작하는 CLI·MCP 명령 없음. 코드와 실행할 바이트는 listen 메모리에만 고정 (DB 를 고쳐도 실행되거나 내용이 바뀌지 않음, 코드는 DB·로그에 안 남김), 실행 직전 원래 파일 sha256 을 다시 확인해 다르면 거부, 1회용·만료(`run_ttl_sec` 기본 30분)·제한 시간(`run_timeout_sec` 기본 10분)·한 번에 하나·코드 5번 틀리면 열린 요청 모두 취소. 허용 폴더(`run_dirs`) 안의 내 소유 `#!` 글자 파일(256KB 이하)만. `run_enabled`·`run_chat`·`run_dirs`·`run_allowed_users` 는 터미널에서 넣은 값만 쓰고 (`stoner config approve`), 바뀌면 채널로 알림. 채널 `/run`(목록)·`/run cancel <ID>`·`/run stop`·`/run off`(끄기, 다시 켜기는 터미널에서만), `stoner run list|show|cancel`. 기록은 새 표 `user_run`·`event_log`·데이터 폴더 `runs/<ID>/`. 보이는 것 = 실행되는 것: 첨부는 고정한 바이트로 올리고, 실행은 `#!` 의 실행기에 listen 만 쥔 파이프로 내용을 넘김 (`<실행기> /dev/fd/N`, 그래서 `$0` 은 파일 경로가 아님 → `STONER_RUN_SOURCE` 를 씀). 디스크에서 다시 읽지 않음. 실행 환경변수는 `HOME`·`USER`·`LOGNAME`·`SHELL`(listen 의 환경이 아니라 계정 정보에서)·`PATH=/usr/bin:/bin:/usr/sbin:/sbin`·`LANG`·`LC_*`·`TMPDIR`·`STONER_RUN_*` 만 (listen 의 환경은 `launchctl setenv` 로 바꿀 수 있어 `BASH_ENV`·`PYTHONPATH` 같은 값이 넘어가면 승인 글에 없는 코드가 실행됨). 결과 글의 출력 끝부분은 다른 프로세스가 덧붙일 수 있는 기록 파일이 아니라 listen 이 파이프로 받은 것. Bot API 통신은 root 소유 시스템 CA 묶음(`/etc/ssl/cert.pem` 등)만 믿고 (Python 기본 묶음은 pyenv·Homebrew 설치에서 사용자가 쓸 수 있음), 없으면 원격 실행을 끔. 거부: 경로·내용에 제어·방향 바꿈·폭 없는 문자, 승인 전용 대화에 봇과 나 말고 다른 사람 (승인 요청 전과 출력 올리기 전에 확인), listen 이 `STONER_TELEGRAM_API`·`STONER_TELEGRAM_TOKEN`·`STONER_TEST`·프록시·인증서 묶음 환경변수와 함께 뜬 경우, 보호 표시 세션이 열려 있는 동안의 모든 등록 (`--from` 은 스스로 적는 값이라 살아 있는 다른 세션 ID·`user` 를 구별할 수 없음). listen 이 다시 뜨면 알린 요청은 다시 알리지 않고 닫음 (다시 등록 → 새 ID). 터미널에서 `run_*` 값을 승인할 때 화면의 숫자를 따라 치게 하고, 터미널이 아닌 `config set` 은 그 값의 승인 기록을 지움. 출력 끝부분은 흔한 비밀값 모양을 가림 (그래도 가려지지 않는다고 볼 것), `--no-output` 이면 등록한 세션에 출력을 보내지 않음, 승인·닫힘도 `event_log` 에 남김. Telegram 만
- 보호 중인 세션의 MCP 예외 ([relay v1](docs/spec/relay-v1.md)): 새 설정 `remote_safe_mcp` 에 쉼표로 적은 MCP 도구(이름 전체 일치)는 이름에 `execute`·`send` 같은 낱말이 있어도 외부로 내보내기 확인을 안 함. 예: `stoner config set remote_safe_mcp mcp__claude_ai_Datadog__execute_code`. 바뀌면 listen 이 채널로 알림
- `stoner setup`: cmux 가 설치돼 있으면 에이전트의 cmux 명령 중 읽기·탭 이름 바꾸기·알림/표시를 Claude 자동 승인 규칙(`~/.claude/settings.json` `permissions.allow`)으로 넣을지 보여 주고 물음 (터미널이 아니면 건너뜀). `send`·`send-key`·`agent`, `--command`·`--layout` 으로 아무 명령·에이전트나 띄울 수 있는 `new-surface`·`new-workspace`·`new-split`·`new-pane`, 아무 URL 을 여는 `open`, `browser`(eval·cookies·storage 등), `close-*`·`rpc`·`set-hook`·`sudo` 등은 넣지 않음. 넣은 규칙을 기록해 두고 `stoner uninstall` 이 그것만 뺌 (사용자가 직접 넣은 같은 규칙은 남김)
- dispatcher 띄우기 도구 고르기 ([ingress v1](docs/spec/ingress-v1.md#dispatcher-기동)): `stoner setup` 이 설치된 도구 목록을 보여 주고 번호로 고르게 함 (기본 = 감지한 도구). 저장은 `preset:<도구>` (`stoner channel link` 자동 저장도 같음) — 코드 틀이 고쳐지면 바로 반영. Orca 틀 추가 (`orca terminal create`). 감지는 겹쳐 있으면 가장 안쪽 도구 (cmux 안의 herdr 는 herdr). cmux 작업 세션(`--to new`)은 있는 `stoner-work` workspace 에 탭으로 더함 (없을 때만 새 workspace)
- 여러 줄 메모 보기: 첫 줄만 보여 주는 곳(`stoner status`·채널 `/memos`·남김/고침/끝냄 확인 줄·`stoner top` 메모 목록)에 `(+N줄)` 표시. `stoner memo --show <ID>` 로 한 건 전체를 줄바꿈 그대로 봄 (머리줄: 상태·종류·작업·남긴 세션·근거·기한). `stoner memo`·`--by-kind` 는 터미널에서 볼 때 긴 줄을 화면 폭에 맞게 들여써서 접고 여러 줄 메모 사이에 빈 줄을 넣음 (파이프·에이전트 출력과 MCP `memos` 는 그대로). `stoner top` 메모 상세도 긴 줄을 칸 폭에 맞게 접음 (예전엔 화면 밖으로 잘림)
- stoner 에 든 기본 dispatcher 원칙 ([ingress v1](docs/spec/ingress-v1.md#dispatcher-기동)): `dispatcher_principles` 가 비었으면 새 dispatcher 의 시작 안내문(규칙 뒤·시작 순서 앞)에 stoner 일반 원칙([한국어](src/stoner/dispatcher_principles.ko.md) · [English](src/stoner/dispatcher_principles.en.md), 표시 언어에 맞춤)을 글 그대로 넣음. 설치만 하면 적용되고, 읽을 파일이 없어 확인 창도 없음. `dispatcher_principles` 에 내 파일을 지정하면 기본 원칙 다음에 그 파일을 이어서 읽음 (어긋나면 내 파일이 기본 원칙보다 우선, 번호 규칙은 둘 다보다 우선). 지정한 파일이 없으면 이제 원칙 없이가 아니라 기본 원칙만으로 띄움 (채널 경고는 그대로). `off` 면 원칙 없이 띄움. `stoner role --principles` 는 기본 원칙을 출력 (내 파일엔 더할 것만), `stoner setup` 점검에 쓰는 원칙이 보임
- 메모 종류·근거·기한: `stoner memo --kind approved|pending|done|note --source <메시지 ID> --until <2026-11-22|3d>` (MCP `memo`·`memo_edit` 의 `kind`·`source`·`until`). `approved` 는 근거가 허용 사용자가 채널로 직접 보낸 메시지일 때만 남음 (stoner listen 기록으로 확인, 전달·다른 사람·세션 메시지와 본문 글은 안 됨, `[APPROVED]` 머리표만으로도 못 남김. 채널 `/memo [APPROVED] …` 는 그 글이 근거). 기한이 지난 승인은 `⌛ 만료 — 다시 물을 것`, 근거 없는 옛 승인은 `근거 없음` 으로 표시하고 기한을 늘리려면 근거를 다시 붙여야 함. 종류 칸이 없는 옛 메모는 본문 머리표로 종류를 봄 (없으면 note). `stoner memo --by-kind` (MCP `memos` 의 `by_kind`) 로 열린 메모를 종류별로 보고, 새 dispatcher 시작 순서 ① 도 이걸로 바뀜. `stoner clean` 은 열린 approved·pending 메모가 붙은 worktree(남길 때 그 폴더에 있었거나 같은 티켓)를 자동정리·AI 추천·묶음 삭제에서 빼고 판단 필요의 `열린 승인·대기 메모` 묶음에 메모와 함께 보여 줌. done 메모·모두 닫힌 메모는 끝났을 수 있다는 참고로만 보여 주고 `--ai` 근거에도 넣음 (그것만으로 지우지 않음). 만료된 승인 메모는 clean 끝에 따로 보여 줌
- dispatcher 고정 폴더·원칙 파일 ([ingress v1](docs/spec/ingress-v1.md#dispatcher-기동)): `dispatcher_cwd` 로 새 dispatcher(listen·`stoner watchdog` 교체·`/dispatcher new`)가 고정 폴더에서 떠서 그 폴더의 `CLAUDE.md`·메모리가 읽힘. `dispatcher_principles`(`dispatcher_cwd` 기준 상대 경로 가능)가 있으면 시작 안내문에 "먼저 그 파일을 읽고 따를 것, 위 규칙과 어긋나면 위 규칙" 을 넣음. 폴더·파일이 없어도 띄우고 채널에 경고, 폴더 밖 파일은 읽을 때 확인 창이 뜰 수 있어 경고. 두 설정 모두 변경 알림 대상. 권장 위치(`<dispatcher_cwd>/.brief/DISPATCHER.md`)와 설정 방법은 README. dispatcher 안내문 끝에 시작 순서를 늘 넣음 (원칙 파일 다음): ① `stoner memo` 로 열린 메모 확인 (`[APPROVED]` 미리 허락한 범위·`[PENDING]` 기다리는 일·`[DONE]` 끝난 일 — 머리표는 언어와 상관없이 영어) ② `stoner inbox --all --since 24h` 로 최근 24시간을 훑고 `handoff/submitted` 로 남은 `external:` 요청 처리. 새 옵션 `stoner inbox --since <24h|90m|2d>` (최대 500건), `--all` 은 `external:<채널>` 발신자를 끝까지 보여 줌
- 디스패처가 확인 창에 멈추지 않게: stoner guard 판정이 dispatcher 세션이면 확인(ask) 대신 거부(deny)하고 다른 방법(stoner inbox --all·status·who·search, 작업 세션에 넘기기, `.brief/`)을 알려 줌. `stoner watchdog` 이 디스패처의 권한 확인 창이 10분(`failover_deny_sec`, 0 이면 끔) 넘게 열려 있으면 화면에서 그 창을 확인한 뒤 Esc 로 거부하고 채널·디스패처에 알림. Telegram `/dispatcher` (상태) · `/dispatcher new` (새 디스패처로 교체, 쿨다운 무시) · `/dispatcher back` (직전 디스패처가 살아 있으면 되돌림) — listen 이 직접 처리해 디스패처를 거치지 않음
- 디스패처 장애 감시 `stoner watchdog` (등록 `stoner install-watchdog [--channel telegram]`, launchd 1분마다): listen·dispatcher·LLM 을 거치지 않고 돎. (a) 디스패처 확인 창이 5분 넘게 열림(hook 기록·cmux 화면) (b) 사용자 요청이 밀렸는데 디스패처 세션이 없거나 프로세스 없음 (c) 사용자 채널 요청이 5분 넘게 ack·상태 변경·답장 없음 — 하나라도면 채널로 이유와 함께 바로 알림(같은 사건은 1시간마다 다시). 알림의 [교체] 버튼을 누르면(`failover_grace_sec` 를 켜면 그 시간 뒤 자동으로 — 아래 '변경') `dispatcher_command` 로 새 디스패처를 띄워 역할을 넘기고 밀린 요청(이미 전달됐지만 처리 안 된 것 포함)을 옮긴 뒤 알림. 옛 세션은 끄지 않고 역할만 뗌(깨우지 않는 알림 한 건). DB 리스로 감시기 하나만, 역할이 그대로일 때만 교체, 자동 교체는 교체 뒤 30분 쿨다운·띄우기 실패면 5분 뒤 재시도. 설정 `failover_alert_sec`·`failover_dialog_sec`·`failover_grace_sec`(기본 0 = 버튼으로만)·`failover_cooldown_sec`·`failover_realert_sec`. `--dry-run` 은 판정만. dispatcher 안내문 10번: 보호 폴더에 쓰지 않기, 지시서는 작업 폴더 `.brief/`, 리포트는 `send --attach`
- dispatcher 가 새 작업은 새 작업 세션을 띄워 넘김 ([ingress v1](docs/spec/ingress-v1.md#작업-세션-띄우기---to-new)): `stoner send --kind handoff --to new "..."` (`--to new:<작업 폴더 아래 경로>`, MCP `send` 의 `to` 도 같은 값). dispatcher 만 쓸 수 있고, 메시지를 `session:<새 ID>` 로 기록한 뒤 `dispatcher_command` 도구의 작업 세션 틀(`stoner-work`)로 띄움. 직접 쓴 틀·미승인 값이면 오류, 띄우기 실패면 메시지도 남기지 않음. dispatcher 안내문 3번: 새 조사·새 작업은 `--to new`, 기존 세션에는 그 세션 작업과 직접 관련된 요청만 `session:<ID>`, `ticket:`·`worktree:`·`agent:`·`broadcast` 로는 안 넘김
- dispatcher 가 넘긴 사용자 채널 요청 표시 ([ingress v1](docs/spec/ingress-v1.md#사용자-요청-표시)): handoff 의 `--ref '#<원 메시지 id>'` 가 허용 사용자가 채널로 dispatcher 에게 보낸 요청이면 받는 세션의 머리줄에 `사용자 요청 · <채널> #<id> 경유` 와 원문(500자까지)을 붙임 (stoner 가 DB 로 확인, 본문 안 글은 무효). 받는 세션은 원문과 맞는 범위에서 사용자 요청으로 처리, 삭제·push·merge·Jira 변경·비용·외부 발행은 여전히 회신으로 확인
- 권한 확인·질문·입력 대기를 dispatcher 가 중계 ([규격](docs/spec/remote-answer-v1.md#dispatcher-중계)): 살아 있는 dispatcher 가 있으면 채널에 바로 올리지 않고 dispatcher 에 token·세션·도구·내용·보기를 넘김 (위험 작업은 내용 가림). dispatcher 가 `stoner send --ask <token>` (MCP `send` 의 `asks`) 으로 글에 붙이면 그 아래에 stoner 가 기록에서 만든 실제 내용·버튼 글을 올리고, 버튼 확인은 지금과 같음. 승인은 사용자가 버튼을 눌러야만 됨. 질문·입력 대기는 `stoner remote answer <token> <답> --ref <사용자 메시지 id>` 로 사용자 글 답을 넘길 수 있음 (권한 확인 안 됨, 넘긴 뒤 허용 사용자가 직접 보낸 메시지만, 입력 대기 답은 그 메시지 안의 말 그대로만). dispatcher 가 120초 안에 안 가져가거나 사라지면 채널로 바로. 끄기 `stoner config set remote_via_dispatcher off`
- `stoner update` 뒤에도 옛 코드로 떠 있는 프로세스 ([규격](docs/spec/stale-v1.md)): `stoner top` 은 입력이 없을 때 새 코드로 스스로 다시 실행 (탭·선택 유지). `stoner update` 끝에 옛 코드로 떠 있는 stoner 프로세스(MCP 서버·Stop 대기자·옛 설치) 목록과 세션·조치를 보여 주고, `stoner status` 에도 있으면 한 줄. 옛 코드가 DB 스키마 버전을 되돌리지 않음 (새 설정 `schema_code_time`) — 되돌리면 Rust hook·MCP 가 모든 요청을 Python 으로 넘겼음
- 작업 세션 발신은 dispatcher 경유 ([message v1](docs/spec/message-v1.md#dispatcher-경유)): dispatcher 가 있으면 작업 세션의 `stoner send`·MCP `send` 중 채널·사람·external 답장·다른 세션 행은 `role:dispatcher` 로 가고 머리줄 `[경유 요청 → <원래 받는 곳>]` 을 붙임. dispatcher 가 요약해 전달. 첨부는 경로로 넘김. 예외: dispatcher 본인, 받는 곳이 이미 dispatcher, 직접 대화 연결의 답장, `--from user`. 끄기 `stoner config set route_via_dispatcher off`. 본문이 `message_warn_chars`(기본 600)자를 넘으면 보내되 보낸 세션에 경고
- `stoner listen --restart`: launchd 로 상시 실행 중인 listen 을 다시 띄움 (새 코드 반영). 이미 실행 중이라 못 띄울 때 안내에도 표시. `stoner update` 는 변경을 받으면 상시 실행 listen 을 알아서 다시 띄움 (예전엔 업데이트 뒤에도 옛 코드로 계속 돎)
- 다른 사람의 요청을 받은 세션의 도구 제한 ([relay v1](docs/spec/relay-v1.md#받은-세션-제한)): 승인한 peer 요청을 받은 세션과 그 세션이 일을 넘긴 세션은 비밀값 읽기를 막고(`~/.aws`·`~/.ssh`·`.env`·키체인 명령 등), 외부로 내보내기(`git push`·`gh` 쓰기·`curl` 업로드·쓰기 MCP 도구 등)·되돌리기 어려운 일·에이전트 지시·자동 실행 파일(`CLAUDE.md`·`.claude/`·셸 설정 등) 쓰기는 확인을 받음. 새 Claude hook `PreToolUse` (동기, `stoner update` 가 등록), 새 표 `message_guard`·`session_guard`. 보기·풀기 `stoner guard [--off <세션 ID|all>]`. 원래 요청한 사람에게 하는 답장은 [보내기] 확인 없이 감. Codex 는 제한 미적용
- 사람 간 메시지 승인을 relay 에서 ([relay v1](docs/spec/relay-v1.md#사람-간-메시지)): relay 가 보류하고 받는 사람 DM 에 [✅ 승인]·[✖ 거절]·[⛔ 차단] 을 직접 닮. 승인 전 원문은 받는 사람 PC 로 오지 않음, PC 가 꺼져 있어도 휴대폰에서 승인, 기기가 여럿이어도 버튼은 한 번. 24시간 무응답이면 자동 거절, 거절·차단·만료는 보낸 사람에게 "전달되지 않음" 만 알림. 새 표 `hold` (MySQL 이면 `mysql_schema.sql` 먼저 실행). relay 를 먼저 올려야 함
- 사람 간 메시지 사용자 승인 ([relay v1](docs/spec/relay-v1.md#사람-간-메시지)): 받은 메시지는 우편함에 넣지 않고 보관, Slack DM 의 [✅ 승인] 을 눌러야 dispatcher 로 감 ([✖ 거절]·[⛔ 차단] — 차단은 blacklist 에 넣음). 나가는 `--to user:` 메시지는 DM 미리보기의 [📤 보내기] 를 눌러야 relay 로 보냄. 승인은 사용자 본인이 누른 버튼으로만 인정하므로 에이전트가 승인을 대신할 수 없음. 알림 본문의 `<!channel>`·`<@U…>` 는 글자로만 보임 (테스트 추가)
- 사람 간 메시지 받는 사람 정책: 기본 전체 허용, `blacklist`(목록에 있는 사람만 막음)·`whitelist`(목록에 있는 사람만 받음) 선택. `stoner top` 설정 › 사람 간 메시지(←→ 로 모드, Enter 로 목록 입력) 또는 `stoner channel peers slack [--mode …] [--allow …] [--block …] [--remove …]`. relay 에 저장 (새 경로 `GET·POST /v1/peer`, 새 표 `deny`·`peer_mode` — MySQL 이면 `mysql_schema.sql` 먼저 실행). `stoner channel allow` 는 `peers --allow` 로 바뀜
- relay 사람 간 메시지 서버 정책 ([relay v1](docs/spec/relay-v1.md#서버-정책)): `STONER_RELAY_PEER_POLICY=whitelist|blacklist`·`STONER_RELAY_PEER_RULES`(이메일 패턴 `*@example.com`·Slack ID)·`STONER_RELAY_PEER_BLOCK`(기본 `deleted,guest,external`). 정책이 있으면 받는 사람 정책과 둘 다 통과해야 함 (AND). 보낸 사람 계정은 `users.info` 로 봄 (1시간 캐시). 이메일 규칙은 Slack 앱에 `users:read.email` 스코프 추가 후 재설치 필요 (manifest 반영). 정책이 없으면 기존 동작 그대로
- MCP `send` 도구의 `to` 설명에 `role:dispatcher`·`channel:`·`user:` 주소 추가 (CLI 도움말과 같게)
- 채널 대화 ↔ 세션 직접 연결 ([규격](docs/spec/ingress-v1.md#직접-연결)): 회신 뒤 `🔗 <세션> 와 직접 대화` 버튼을 누르면 그 대화(Slack 스레드, Telegram 1:1 대화)의 말이 dispatcher 를 거치지 않고 그 세션으로 감. `⏹ 중단`(cmux 탭에 Esc)·`↩ dispatcher 로` 버튼. 우편함 머리말이 `from external:<채널>` 메시지를 사용자 본인 말로 다루라고 알려 줌. dispatcher 는 채널 요청을 넘길 때 `--ref '#<요청 id>'` 를 붙임. Slack 버튼 글은 스레드 안에 올라가고, 스레드 안 버튼 누름은 그 스레드로 이어짐 (relay 서버도 갱신 필요)
- 자리 비움 모드 (OSS stoner #9 반영, Telegram `/away on|off`·`stoner config set remote_away on|off`): 권한 확인을 6초 기다리지 않고 바로 보내고, 답이 없으면(10분) 거부, 위험 작업은 바로 거부
  - Codex(터미널·앱): `PermissionRequest` hook 이 채널 답을 기다렸다가 허용·거부를 돌려줌 (탭·키 입력 불필요). `stoner update` 가 Codex 에도 hook 등록
  - Claude: 대화형 화면이 hook 결정을 따르지 않아(2.1.319 확인) 버튼 → cmux 키 입력, 만료·위험 작업은 Esc
  - `PermissionRequest` hook timeout 을 660초로 (기다림 상한)
- 권한 확인·질문 원격 답변을 Slack 에서도 ([규격](docs/spec/remote-answer-v1.md#slack)): 버튼 글(blocks)·버튼 누름(`block_actions`)·누른 사람에게만 보이는 결과(`chat.postEphemeral`)·버튼 내리기(`chat.update`), 입력 대기는 알림 글 스레드에 답글
  - app 모드: Socket Mode `interactive` envelope 로 받음. Slack 앱 설정에서 Interactivity 켜기 필요 (manifest 반영, 새 스코프 없음)
  - relay 모드: relay 가 버튼 누름을 받아(Socket Mode 또는 `POST /slack/interactive`) 누른 사람 대기열로. 새 경로 `POST /v1/buttons`·`/v1/edit`·`/v1/ephemeral` ([relay v1](docs/spec/relay-v1.md)). relay 서버를 먼저 올려야 함
- 무응답 세션 감시 ([규격](docs/spec/watchdog-v1.md), OSS stoner #6 반영): `stoner listen` 이 세션에 간 깨울 메시지(wake·handoff·reply)를 그 세션이 못 가져가면
  - 5초 뒤 깨우기, 5초 뒤 한 번 더, 그래도 10초 안에 안 가져가면 listen 채널(Telegram·Slack)·보낸 세션에 이유와 함께 한 번 알림. 가져가면 "✅ 가져감"
  - 이유: 세션 종료 / 깨울 대기자 없음(8시간 넘게 쉼) / 대기자가 있는데 안 가져감. 바쁜 세션(최근 hook 활동, 화면이 작업 중)은 판정 안 함
  - 깨우기: 프로세스 tty 로 찾은 cmux 탭에 `cmux agent message` 고정 문구, 재워진(hibernate) 탭은 다시 살림. hook 이 기록한 surface 는 물려받은 값일 수 있어 알림 대상으로 안 씀. cmux 호출은 `fix_cmux_socket` 환경으로
  - `wake_terminal` 을 켜면(기본 꺼짐) 입력창에 고정 문구를 넣고 보냄 (`cmux paste --submit`: 쓰던 글·확인 창이 있으면 cmux 가 거절). herdr 는 idle pane 만
  - handoff 를 받고 30분 넘게 확인·답·상태 변경이 없어도 한 번 알림
  - 시간은 `stoner config set watchdog_wake_sec|watchdog_alert_sec|watchdog_stall_sec|watchdog_busy_sec` 로 바꿈
- 권한 확인·질문 대기 원격 해소 ([규격](docs/spec/remote-answer-v1.md), OSS stoner #7 반영): Claude 세션이 확인 창·질문에서 멈추면 Telegram 으로 알리고 버튼·답장으로 답함
  - hook 추가: `PermissionRequest`(무슨 도구·명령인지 기록, 결정은 안 내림)·`Notification`(확인 창이 6초 넘게 그대로거나 입력 대기). `stoner update` 가 등록
  - 권한: [허용][거부] 버튼 → 그 cmux 탭에 `1`·Esc 입력. 질문 하나·하나 고르기는 보기 버튼, 입력 대기(마지막 말이 질문)는 그 Telegram 메시지에 답장하면 입력창에 넣고 보냄
  - 키를 넣기 전 확인: 허용 user·같은 대화·1회용 버튼·10분 만료·컴퓨터에서 이미 답하지 않음·화면에 확인 창이 보임. 키를 넣을 탭은 프로세스 tty 로 찾음 (기록된 surface 안 씀)
  - 삭제·push·merge·force·sudo·비밀값 등 위험 패턴은 버튼 없이 내용을 가리고 "컴퓨터에서 직접" 안내
  - 만료·컴퓨터에서 처리된 메시지는 버튼을 내리고 결과 표시. `remote_answer off` 로 끔
  - 버튼 없는 채널은 건너뜀. 다른 사람(peer) 메시지는 답장으로 입력하지 않음
- `stoner listen` 이 도는 동안 Mac 잠자기를 막음 (`caffeinate -i -s -w <listen pid>`, listen 이 끝나면 같이 끝남). 잠들면 채널 long poll 이 멈춰서 응답이 몇 분씩 밀렸음. 전원 연결 중에만 시스템 잠자기를 막고, 덮개를 닫으면 못 막음. caffeinate 가 없으면(macOS 아님) 건너뜀
- `stoner setup` 이 ingress 설정도 함: `dispatcher_command` 가 비어 있으면 setup 을 실행한 환경의 터미널 도구(cmux → herdr → tmux → macOS Ghostty → Terminal.app 순)에 맞는 틀을 제안해 y 면 저장 (터미널이 아니면 묻지 않고 저장). Slack·Telegram 채널이 연결돼 있으면 `stoner install-listen` 설치를 물음 (터미널이 아니면 안내만). `stoner doctor` 에 `dispatcher 자동 기동`·`listen 상시 실행` 줄
- `dispatcher_command` 치환값 `{script}`: `{cwd}` 로 가서 `claude --session-id …` 를 띄우는 파일 경로 (실행되면 스스로 지움). 명령을 셸에 입력하는 도구(herdr `pane run`·Terminal.app `do script`)용 — dispatcher 안내문이 든 명령은 2KB 를 넘어 macOS 한 줄 입력 한도(1024바이트)에 걸림
- Slack slash command `/stoner-link` ([manifest](src/stoner/channels/slack/manifest.json) 에 명령과 `commands` 스코프 추가): relay 모드는 친 사람에게만 보이는 일회용 연결 코드로 답장 (Socket Mode 는 ack payload, Events API 는 `POST /slack/commands`), app 모드는 user_id 와 `slack_allowed_users` 등록 명령으로 답장. 명령이 아직 없는 앱을 위해 DM `link` 도 그대로 됨
- 튜토리얼: 선택 단계 "Slack 으로 에이전트에게 일 맡기기" (모드 고르기, `/stoner-link`, listen 상시 실행, dispatcher 가 뜨는 방식)
- ingress Slack 채널 ([규격](docs/spec/ingress-v1.md#slack)): `stoner listen --channel slack` 이 봇 DM 과 채널 @멘션을 받음. 요청 하나 = Slack 스레드 하나, 회신은 Slack 서식(mrkdwn)에 서명은 작은 context 줄, 파일은 같은 스레드로, 처리 상태는 반응(👀 → ✍ → 👍 / 👎). 표준 라이브러리만 씀 (의존성 추가 없음)
  - `stoner channel setup slack [--mode app|relay]` 에서 두 모드 중 고름: `app` = 내 Slack 앱([manifest](src/stoner/channels/slack/manifest.json)) + Socket Mode (WebSocket 클라이언트를 표준 라이브러리로 직접 구현), `relay` = 공유 앱 하나 + 각 PC 가 롱폴링하는 중계 서버
  - app 모드: 봇·앱 토큰은 `STONER_SLACK_BOT_TOKEN`·`STONER_SLACK_APP_TOKEN` > macOS 키체인(`stoner.slack.bot`·`stoner.slack.app`). 입력은 화면에 안 보이고 `security -i` 표준 입력으로 저장. 이벤트는 바로 ack, Slack 재전송은 `event_id` 로 거르고, 끊긴 동안 놓친 DM 은 다시 연결할 때 `conversations.history` 로 보충
  - relay 모드: 새 relay 서버 `python -m stoner.relay serve` (http.server + SQLite, [relay v1 규격](docs/spec/relay-v1.md), [실행 방법](src/stoner/relay/README.md)). 일회용 코드로 연결(봇에게 DM `link` → `stoner channel link slack <코드>`), 기기 토큰은 서버에 해시만 남고 자기 사용자 대기열만 읽음. 회신·반응·파일은 relay 가 대신 보냄
  - relay 저장소 MySQL 선택: `--store mysql`(`STONER_RELAY_STORE=mysql`) + `STONER_RELAY_MYSQL_*`. 드라이버(pymysql)는 extra `relay-mysql` 에만 있어 stoner CLI 는 의존성 0 그대로. 서버는 표를 만들지 않음 — [mysql_schema.sql](src/stoner/relay/mysql_schema.sql) 로 미리 만들고 앱 계정은 SELECT·INSERT·UPDATE·DELETE 만. 이미지: [Dockerfile](Dockerfile)
  - 사람 간 메시지: `stoner send "…" --to user:<이름|Slack ID>` (새 주소 `user:`). 받는 사람이 먼저 허용해야 함(`stoner channel allow slack <이름>`, 기본 거부). 받는 쪽 dispatcher 에는 전달된 참고 정보로, Slack 에는 DM 알림으로 감
  - `stoner doctor` 에 Slack 줄, `stoner uninstall` 은 Slack 키체인 항목을 물어본 뒤 지우고 Slack 설정도 정리
- 외부 채널 ingress v1 ([규격](docs/spec/ingress-v1.md)): `stoner listen` 이 Telegram 으로 받은 말을 우편함·메모함에 넣고 dispatcher 세션이 다른 세션에 나눠 줌. 회신은 Telegram 으로
  - 받기: getUpdates long polling (공개 URL 불필요), 허용 user_id 의 1:1 대화만, 같은 메시지 중복 처리 없음
  - 명령: `/memo [티켓] 내용` · `/memos` · `/to <주소> 내용` · `/help`. 그 외는 `role:dispatcher` 로 handoff
  - 새 주소 `role:dispatcher`(맡은 세션으로 바뀜)·`channel:telegram`(사용자에게 보냄). `external:` 발신 메시지에 `--reply` 하면 채널로 감
  - `stoner role set|unset|show dispatcher`, dispatcher 가 없거나 죽으면 `dispatcher_command` 로 띄우고 못 받은 메시지를 옮김. 메시지를 안 가져가면 herdr·cmux 로 재촉
  - `stoner install-listen` 으로 launchd 상시 실행
  - dispatcher 는 하나만: 살아 있는 dispatcher 가 있으면 `role set` 거부(`--force` 로 넘기면 옛 세션에 알리고 새 요청만 옮김), `stoner listen` 은 DB 하나에 하나(lock), 늦게 뜬 기동 세션에는 "역할 없음" 알림(기록은 DB 라 listen 재시작 뒤에도 이어짐), 다시 띄우기 간격 2배씩
- `stoner top`: `g` 세션 이동이 herdr pane 이 없으면 cmux 로 이동 (hook 이 기록한 cmux surface 의 창·workspace 를 골라 포커스). 세션 상세에 cmux 위치 표시
- `stoner top`: worktree 기록이 없는(git 저장소 밖에서 뜬) 살아 있는 세션도 세션 목록에 표시, 역할을 맡은 세션은 `[dispatcher]` 표시
- `external:` 발신자는 `stoner listen` 만 쓸 수 있음 (CLI `--from`·MCP `session` 으로 사용자 사칭 불가, Rust MCP 도 같음)
- Telegram 답장 서식: 본문의 간단한 마크다운(`# 제목`, `- 항목`, `**굵게**`, `` `코드` ``, 코드 블록)을 이스케이프한 뒤 Telegram HTML 로 바꾸고, 서명은 빈 줄 뒤 짧은 기울임 한 줄(세션 제목 전체 대신 `— dispatcher · #id`). Telegram 이 서식을 거부하면 같은 조각을 글자 그대로 다시 보냄
- Telegram 으로 파일 보내기: `stoner send --reply <id> --attach <경로>` (여러 번 가능, channel 주소만). report 폴더·`attach_dirs` 안의 파일만(링크는 실제 경로 기준), 50MB 이하. 보낼 때 다시 확인하고 못 보내는 파일은 안내로 대신
- dispatcher 로 간 요청은 "접수 #id" 글 대신 원 메시지에 반응: 👀 접수 → ✍ accepted·working → 👍 completed, 👎 failed·declined (`stoner ack --state` 를 따라 바뀜). 반응을 못 달면 글로 대신
- `stoner report` 에 기준 checkout(레포 원래 폴더)·작업 폴더 밖 레포의 일도 넣음: 그 폴더에서 일한 세션, 내 커밋, 세션이 만들거나 본 PR(`stoner sync` 가 worktree 스캔으로 못 찾는 `session_pr` 주소를 `gh pr view` 로 채움), 기간 안에 바뀐 커밋 안 한 파일. 티켓·커밋이 없는 레포도 메모만 남지 않음. 에이전트 자체 폴더(`~/.claude`·`~/.codex` 등)는 뺌. 프로젝트별 지표 줄 설계 초안: [docs/spec/report-metrics-draft.md](docs/spec/report-metrics-draft.md)
- hook·hook-wait·MCP 서버의 Rust 구현 (`native/` → `stoner-hook`·`stoner-wait`·`stoner-mcp`). 결과는 Python 과 같고, 처리 못 하는 요청은 같은 실행 환경의 Python 에 넘김
  - hook: 이미 기록된 세션의 도구 호출·메시지 주입을 Rust 로 처리 (등록 명령 기준 31.8ms → 11.5ms, CPU 20.6ms → 4.9ms). 첫 기록·되살림은 Python
  - hook-wait: 대기 메모리 24.6MB → 4.7MB
  - MCP: 대기 메모리 30.8MB → 5.2MB, 시작 51ms → 4.9ms. `who`·`status`·`report` 와 오류 경로는 Python
  - DB 가 없거나 스키마 버전이 다르면 Python 에 넘김. Python 을 못 찾으면 hook 은 에이전트를 막지 않고, MCP 는 JSON-RPC 오류로 알림
  - `stoner setup`·`update`·`install-scanner` 가 스캐너와 함께 빌드해 `~/.stoner/venv/bin` 에 설치. 소스·문구·DB 스키마가 바뀌면 다시 빌드하고, 다시 빌드를 못 하면 옛 바이너리를 지움
  - hook 명령은 바이너리가 있으면 Rust, 없으면 Python 을 실행하는 셸 명령으로 등록. 예전 Python 전용 명령은 setup·update 때 바뀜
  - MCP 등록은 바이너리가 있으면 `stoner-mcp`, 없으면 `stoner mcp`. 이미 등록된 명령이 다르면 Claude·Codex 모두 맞춤
  - `stoner doctor` 에 Rust hook·MCP 상태 표시
- 업데이트 알림을 에이전트 세션에도: 새 stoner 커밋이 있으면 Claude·Codex 세션 시작(SessionStart) hook 이 `[stoner] stoner 업데이트 있음 (변경 N개)` 를 넣어 에이전트가 사용자에게 알리게 함. 여러 세션에 반복되지 않게 하루 한 번(`update_notified_at`). hook 은 원격을 보지 않고 주기 sync·`top`·`status` 가 저장한 확인 결과만 읽음. Python·Rust hook 동일
- Python·Rust 가 같이 쓰는 문구·MCP 도구 정의를 `src/stoner/shared/*.json` 한 곳에 둠 (화면 출력은 그대로)
- 비교 테스트 `tests/test_native_compare.py`: Rust 바이너리가 있으면 MCP 요청·hook 이벤트·hook-wait 시나리오의 응답·출력·DB 변경이 Python 과 같은지 확인. hook 약속 테스트도 양쪽 구현으로 돎
- `stoner search <낱말…>` 과 MCP `search` 도구: 지난 Claude·Codex 대화 세션을 세션 제목·사용자가 직접 쓴 말·에이전트 답변에서 찾음 (모든 낱말 포함, 대소문자 무시). 순서는 제목 > 사용자 글 하나에 모든 낱말(1,500자 이하) > 사용자 글에 흩어짐 > 답변에서만 맞음(`(답변)` 표시). 흩어진 경우는 낱말이 가까운 글들에 모인 대화부터, 그다음 최근 순. 결과마다 맞은 말 일부와 다시 여는 명령(`codex resume <id>` / `cd <위치> && claude -r <id>`). 도구 입출력·thinking·slash 명령·system-reminder·AGENTS.md 처럼 자동으로 들어간 글과 하위 에이전트 세션(Codex guardian 검토·Claude sidechain 등)과 stoner 가 summarizer 로 부른 세션(report 요약·clean --ai)은 뺌. 지금 대화도 뺌. `--days N`·`--agent claude|codex`·`--limit`
  - 대화 기록 파일마다 읽은 위치(byte)를 저장한 색인(`data/search.db`)에서 찾고, 새로 붙은 부분만 이어 읽음. 첫 검색(또는 `stoner sync`)만 기록 전체를 읽고 이후는 0.1~0.2초. 파일이 교체·잘림·다시 쓰이면 그 파일만 처음부터. 색인은 캐시라 지워도 다시 만들어짐
  - 낱말 자리에 `a|b` 로 여러 표현을 줄 수 있음 (하나만 맞으면 됨). 비슷한 말·영어/한글·어간은 검색을 부르는 에이전트가 넣도록 MCP 도구 설명에 안내
  - 결과마다 맞은 글이 속한 구간의 머리 글(`구간:`)을 같이 보여 줌. 구간은 세션 시작·대화 압축 뒤·30분 넘게 쉬었다가 다시 쓴 곳에서 나뉨
  - 결과마다 그 세션이 실제로 작업한 작업 단위(`작업:` 티켓 키·제목, 티켓이 없으면 브랜치, 최근 2개)를 보여 줌. 읽기만 한 worktree 와 기준 checkout 은 빼고, 맞춤에는 쓰지 않음. 맞는 대화가 여럿이라 고를 수 없으면 후보를 보여 주고 사용자에게 묻도록 MCP 도구 설명에 안내
  - 분기 세션(Codex `forked_from_id`, Claude 는 첫 사용자 글의 시각·내용이 같은 세션)이 원래 세션에서 물려받은 글로만 맞으면 원래 세션 아래 `분기:` 로 묶음
- Claude 계정 알림 ([규격](docs/spec/account-v1.md)): 로그인 만료·사용 한도는 모든 세션을 한꺼번에 멈추므로 `stoner listen` 이 세션별이 아니라 계정에 한 번 Telegram 으로 알리고, 풀리면 한 번 더 알림
  - 감지: Claude `StopFailure` hook (API 오류로 턴이 끝남: `authentication_failed`·`rate_limit` 등) + 5분마다 `claude auth status` (도는 턴이 없어도 만료를 잡음)
  - `loginExpiresAt` 24시간 전 미리 알림 (`login_warn_hours`)
  - 막힌 동안 들어온 Telegram 메시지에는 "로그인 만료 — /login 후 처리" 를 바로 답함 (메시지는 보관). dispatcher 재촉·watchdog 알림은 멈춤
  - 멈춘 세션(또는 다른 최근 세션)에 `Login successful`·정상 응답이 보이거나 `claude auth status` 의 만료 시각이 바뀌면 풀림. 그때 밀린 메시지가 있는 멈춘 세션을 깨움 (`StopFailure` 뒤에는 깨우기 대기자가 없어 그냥 두면 사용자가 칠 때까지 못 받음)

### 변경
- dispatcher 가 채널에 보내는 글의 서명을 기울임체 `▸ 📮 <id8> · #<msg>` 로 표시 — 📮 가 요청을 받아 나눠 주는 창구(dispatcher)를 뜻하고, 폰에서 한 줄에 들어감. 모든 세션 서명의 앞머리가 `—` 에서 `▸` 로 바뀜, 다른 세션은 역할·제목 표시 그대로 (이름·설정·명령은 그대로)
- **호환성 깨짐:** dispatcher 와 `--to new` 로 띄우는 세션은 기본 실행 틀(`dispatcher_command = preset:<도구>`)이 필요함. 실행 프로필(엔진·모델·추론 강도)을 인수로 넘기므로 승인된 사용자 지정 `dispatcher_command` 는 실행 전에 거부 ("관리 세션은 기본 실행 틀이 필요함"). 직접 지정한 명령을 쓰고 있었다면 preset 으로 바꿀 것. 그 전까지 listen 은 채널에 `⚠️ dispatcher 띄우기 실패` 를 한 번 알리고 재시도함
- 관리 세션 실행 프로필: dispatcher·`--to new` 세션을 엔진별 모델·추론 강도로 띄움 (Claude `opus`/`medium`, Codex `gpt-6.2-sol`/`medium`), 기동 보고에 모델 표시. 기본값 외 모델은 원본 채널 요청 첫 줄에 `모델: <ID>` 가 있을 때만
- 디스패처를 불필요하게 다시 띄우지 않기 (`stoner watchdog`): ① 교체 전 통신 확인 — '응답 없음' 을 알릴 때마다 그 디스패처를 고정 문구로 깨워 보고, 그 뒤 hook 활동이 생겼으면 통신이 되는 것으로 보고 자동 교체를 미룸. [교체] 버튼은 그때나 깨운 지 `failover_ping_sec`(기본 30초, 0 이면 확인 없이 교체)이 안 됐을 때 바로 바꾸지 않고, 그 사실("깨운 뒤 다시 움직임 (마지막 활동 N 전)" 등)과 `🔁 그래도 교체` · `⏳ 그대로 기다림` 버튼을 단 글을 한 번 더 보냄 — 통신은 되는데 일을 못 하는 디스패처도 있어서 막지 않고 사용자가 정함. 깨우지 못했으면(재촉 수단 없음) 확인 없이 교체. 확인 창에 멈췄거나 죽은 디스패처는 깨우지 않고 바로 교체, `/dispatcher new` 는 확인 없이 교체 ② 맥 절전 — 감시기가 `failover_sleep_gap_sec`(기본 180초, 0 이면 끔) 넘게 못 돌았으면 자다 깬 것으로 보고 그 뒤 `failover_alert_sec` 동안은 판정하지 않음 (자던 시간을 '응답 없음'·자동 교체 유예로 세지 않고, 그동안 "정상으로 돌아옴" 도 보내지 않음) ③ 옛 디스패처 탭 닫기 — 지금 디스패처가 살아 있고 이상이 없고 역할을 맡은 지 `failover_close_sec`(기본 600초, 0 이면 안 닫음)이 지나면, 그만큼 쉬고 있는 옛 디스패처의 터미널 탭(cmux 탭·herdr pane)을 닫고 채널에 알림 (다시 열기 `claude --resume <ID>`, Codex 는 `codex resume <ID>`). stoner 가 디스패처로 띄운 기록이 있는 세션만, 프로세스 목록으로 확인한 그 세션의 화면에 작업 중·확인 창 표시가 없을 때만, 못 받은 메시지는 닫기 전에 지금 디스패처로 옮김. 그 전에는 `/dispatcher back` 으로 되돌릴 수 있음. 한 번 닫은 세션은 다시 닫지 않음 (새 열 `spawned_session.closed_at` — 사용자가 `claude --resume` 으로 다시 열면 같은 세션 ID 라서, 그 뒤로는 사용자 탭으로 봄)
- 디스패처 이상 알림(`stoner watchdog`)이 묻지 않고 교체하지 않음: 알림에 `🔁 새 디스패처로 교체` · `⏳ 그대로 기다림` 버튼을 달고 사용자가 [교체] 를 눌러야만 새 디스패처로 바꿈 (안 누르면 교체 없음, 같은 사건은 `failover_realert_sec` 마다 버튼과 함께 다시 알림). 누름은 listen 이 직접 처리하고(디스패처·LLM 안 거침), 그 알림의 디스패처가 지금도 역할을 맡고 있고 지금도 이상일 때만 따름 (지난 알림의 버튼으로 멀쩡한 디스패처를 바꾸지 않음, 쿨다운은 `/dispatcher new` 처럼 안 봄). stoner 가 올린 글의 버튼·허용 사용자만. 버튼을 못 다는 채널이나 버튼 글이 실패하면 글만 보내고 `/dispatcher new` 를 안내, `dispatcher_command` 가 미승인·미설정이면 버튼 없이 이유만. `failover_grace_sec` 기본값 600 → 0 (0 = 버튼으로만). 0 보다 크게 두면 예전처럼 그 시간 뒤 자동 교체하되 알림에 버튼도 달려서 [교체] 는 바로 교체, [그대로 기다림] 은 그 사건의 자동 교체를 취소
- 1500자가 넘어 잘린 권한 확인·질문에도 버튼을 담 ([규격](docs/spec/remote-answer-v1.md#종류)): 10000자 이하면 버튼 글보다 먼저 "📄 요청 전체" 글과 그 답글(Slack 은 스레드)로 전체를 보냄. 전체 보내기 실패·10000자 초과·자리 비움 중·위험 작업은 지금처럼 버튼 없음. 새 열 `remote_ask.full_summary`
- 채널 메시지 서명에 보낸 세션 표시 ([ingress v1](docs/spec/ingress-v1.md)): `— <역할 또는 세션 제목> · <세션 ID 앞 8자> · #<메시지 ID>` (예: `— fix-login · fbfd7d3b · #54e3292e`). 어느 세션이 보냈는지 구분하고 그 세션과 바로 이야기하기 쉽게. 역할·제목이 없으면 ID 부분만, 제목은 여전히 24자에서 자름
- 권한 확인·질문·입력 대기를 채널로 보내는 세션을 채널에서 시작한 작업으로 좁힘 ([규격](docs/spec/remote-answer-v1.md#종류)): dispatcher 와, 채널 메시지나 dispatcher 가 넘긴 일을 받은 세션만. 컴퓨터 앞에서 직접 대화하는 세션 것은 안 보냄. 자리 비움 중이면 지금처럼 모든 세션
- 급하지 않은 알림(무응답 세션, 계정 알림)은 살아 있는 dispatcher 가 있으면 채널 대신 dispatcher 에 보내 요약해 전하게 함 ([ingress v1](docs/spec/ingress-v1.md#알림-경로)). dispatcher 무응답·띄우기 실패·`dispatcher_command` 미승인·민감 설정 변경·봇 토큰 가로채기, 계정이 막힌 동안의 알림은 지금처럼 채널로 바로
- 원격 답변(권한 버튼·질문 보기·입력 대기 답글)과 직접 연결 `⏹ 중단` 이 herdr pane 안 세션에서도 동작 ([규격](docs/spec/remote-answer-v1.md#키-입력)). 지금까지는 tty 가 맞는 cmux 탭이 없어 "버튼 없음" 으로 나왔음. 터미널은 tty 가 같은 cmux 탭을 먼저 찾고, 없으면 세션 ID 로 herdr pane(`herdr agent list`). 키는 `herdr pane send-text`·`send-keys esc`, 답글은 `herdr agent prompt` 로 넣음
- Rust 바이너리(스캐너·hook·MCP·wait) 빌드 완료 메시지에 걸린 시간 표시 (`… 설치 (21초): …`). 빌드 안내 문구를 실제에 맞춰 "20초 안팎" 으로. hook·wait·MCP 릴리스 빌드에서 LTO·단일 코드젠 제거 (처음부터 빌드 21초 → 16초, 바이너리 약 0.3MB 커지고 hook 실행 약 0.8ms 느려짐)
- 모든 Claude 세션에 stoner 자기 보호 ([relay v1](docs/spec/relay-v1.md#받은-세션-제한)): 받은 세션 표시와 상관없이 stoner 데이터 폴더·DB 를 건드리는 도구 호출, `sqlite3`·`python` 등으로 `stoner.db` 를 여는 명령, 설치 폴더 쓰기, `stoner config set`·`role set`·`channel`·`guard --off` 는 사용자 확인을 받음. `stoner listen` 은 허용 사용자·`dispatcher_command`·`summarizer`·`slack_relay_url` 등 민감 설정이 바뀌면(DB 를 직접 고친 경우 포함) 채널에 `⚠️ 설정 변경` 알림 ([ingress v1](docs/spec/ingress-v1.md#dispatcher-기동))
- Slack relay 모드 기본 제한 ([relay v1](docs/spec/relay-v1.md#relay-모드-기본-제한)): relay 를 장악하면 응답을 위조할 수 있어서, 권한 확인·질문 버튼·입력 대기 답장·직접 연결·중단 버튼을 기본으로 처리하지 않음 (새 설정 `slack_relay_remote`, 기본 `off`. 켜기 `stoner config set slack_relay_remote on`). relay 로 온 사용자 본인 메시지를 받은 세션(dispatcher 와 넘겨받은 세션)에도 받은 세션 제한 표시를 붙임 (새 설정 `slack_relay_guard`, 기본 `on`, 풀기 `stoner guard --off`). 규격·relay README 에 "relay 는 연결된 PC 와 같은 신뢰 등급" 운영 요건 추가. app 모드·Telegram 은 그대로
- Slack relay 주소는 `https://` 만 ([relay v1](docs/spec/relay-v1.md#연결-link)): `http://` 는 `127.0.0.1`·`localhost`·`::1` 만 허용 (link·setup 이 거부, 저장된 옛 `http://` 외부 주소도 요청 전에 막음). relay 의 3xx 리다이렉트를 따라가지 않음 (기기 토큰이 다른 주소로 실리지 않게). `stoner channel link slack` 은 저장 전에 relay 가 알려 준 계정을 보여 주고 `[y/N]` 확인 (터미널이 아니면 `--yes`). relay 서버는 루프백이 아닌 주소에 바인드하면 앞단 TLS 필수 경고
- Claude 깨우기 대기자(Stop hook `asyncRewake`)가 머무는 시간을 8시간 → 7일로 ([규격](docs/spec/watchdog-v1.md)): 주말을 넘겨 쉰 세션도 hook 만으로 깨움. `stoner update` 가 이미 설치된 hook 의 timeout 도 고침. Claude Code 는 hook timeout 을 `setTimeout` 에 그대로 넘겨 약 24.8일을 넘으면 대기자가 바로 죽으므로 그 안에서 고름. Rust `stoner-wait` 도 같은 값
- Slack 원격 답변 알림을 짧게 ([규격](docs/spec/remote-answer-v1.md#slack)): 입력 대기·질문·권한 확인 모두 첫 글은 머리(`💬 <세션> 입력 대기` 등)·버튼·안내만, 질문 내용(진행 상황 표·확인 항목)·명령은 그 글의 스레드 답글로. 버튼·답글로 답하는 방식은 그대로. Telegram 은 그대로, relay 서버 갱신 불필요
- Slack relay 연결을 인증 코드 한 번으로: `stoner channel link slack <코드>` 하나가 relay 모드·주소·기기 토큰을 저장하고, `dispatcher_command` 가 비었으면 감지값을 묻지 않고 저장, macOS 면 listen 상시 실행(launchd)까지 등록 (이미 있으면 건너뜀, 끄기 `stoner install-listen --uninstall`). `channel setup` 을 먼저 하지 않아도 됨
- relay 서버 `STONER_RELAY_PUBLIC_URL`(`--public-url`): 주면 `/stoner-link` 답장이 `stoner channel link slack <코드> --server <주소>` 명령을 코드 블록으로 보여 줘 복사해 그대로 실행. 클라이언트에는 기본 relay 주소를 두지 않음
- `stoner channel setup slack` 은 묻지 않고 `/stoner-link` 안내만 함. 내 Slack 앱·토큰은 `--mode app` 고급 옵션으로만
- `stoner setup` 이 listen 상시 실행 등록을 묻지 않음 (Slack relay 는 link 가 등록, 그 밖의 채널은 안내 줄만)

### 수정
- 대화를 새 세션 ID 로 옮긴 뒤 옛 ID 로 다시 열어 이어 쓰면 옛 ID 를 끝난 세션에 계속 합쳐 두던 문제: 대화 기록에서 이어짐 표시 뒤에 대화가 더 있으면 합치지 않고, 이미 합친 옛 ID 로 프롬프트가 오면 연결을 끊고 살림. 그동안 그 세션으로 보낸 답장·메시지가 끝난 세션으로 가고 응답 없음 경고가 났음 (이미 옮겨진 기록은 그대로 둠)
- 보호 표시 세션(dispatcher·넘겨받은 세션)이 report 를 저장·첨부하지 못하던 문제 ([relay v1](docs/spec/relay-v1.md#받은-세션-제한)): `~/.stoner/data/reports` 는 보호 대상에서 뺌. DB·로그·백업은 그대로 막고, 사유를 "비밀값 읽기" 대신 "stoner 데이터 읽기·쓰기" 로 표시 (쓰기도 "reading secrets" 로 나와 헷갈렸음)
- relay 로 받은 본인 요청 때문에 보호 중인 세션(dispatcher·넘겨받은 세션)의 확인·차단 문구가 "다른 사람의 요청을 받은 세션" 으로 나오던 문제: "Slack relay 로 받은 요청이라 보호 중인 세션" 으로 따로 표시. `stoner guard` 목록 제목도 맞춤
- stoner 가 띄운 dispatcher 의 확인 창에 Slack 버튼이 안 달리고 재촉도 안 되던 문제 ([규격](docs/spec/remote-answer-v1.md#키-입력)): `cmux new-workspace --command` 로 띄운 탭은 cmux tree 에 tty 가 없어서 탭을 못 찾았음. tty 로 못 찾으면 프로세스 환경의 `CMUX_SURFACE_ID` 를 씀 (그 탭에 tty 가 없을 때만, herdr pane 안이면 안 씀)
- stoner 자기 보호가 `ls ~/.stoner` 같은 목록 조회에도 확인을 받아 dispatcher 가 확인 창에 멈추던 문제 ([relay v1](docs/spec/relay-v1.md#받은-세션-제한)): `ls`·`stat`·`du`·`tree` 와 Glob·LS 도구는 확인 안 함. 내용 읽기·쓰기·파이프·명령 치환이 섞이면 그대로 확인
- `stoner update` 공급망 ([README](README.ko.md)): 받기 전에 실행 코드를 바꾸는 파일(hook·설치·`native/`·`scanner/`)을 따로 보여 주고 터미널이면 확인. 새 설정 `update_channel=release` 는 가장 새 `v*` 태그를 지금 설치된 `scripts/allowed_signers` 로 SSH 서명 확인한 뒤에만 받음 (업데이트 알림도 그 태그 기준). 기본은 `main`(예전 동작). `pull --ff-only` 대신 `fetch` → 확인 → `merge --ff-only`
- 셸로 실행하는 설정(`dispatcher_command`·`summarizer`)을 DB 만 고쳐 바꿀 수 있던 문제 ([ingress v1](docs/spec/ingress-v1.md#dispatcher-기동)): 사람이 확인한 값의 해시(`<키>_approved`)와 다르면 실행하지 않고 채널로 알림. 승인은 `stoner setup`·`channel link` 의 코드 틀, 터미널에서 친 `stoner config set`, 새 `stoner config approve <키>`(터미널에서만)로만. 업데이트 전부터 있던 값은 처음 한 번 승인으로 봄. `dispatcher_command = preset:cmux` 처럼 코드 틀 이름으로 지정 가능 (승인 불필요). 셸 문법이 없는 틀은 셸 없이 실행, `dispatcher.log` 에 실행한 명령 기록
- Telegram 봇 토큰 보호 ([ingress v1](docs/spec/ingress-v1.md#telegram)): `STONER_TELEGRAM_API`·`STONER_SLACK_API` 는 루프백 주소이거나 `STONER_TEST=1` 일 때만 따름 (오염된 환경변수가 토큰을 다른 서버로 보내지 않게, 그 밖에는 경고 한 번 뒤 기본 주소). `getUpdates` 가 409(다른 곳에서 같은 토큰으로 받는 중)면 기본 대화로 "토큰 유출 의심 → BotFather /revoke" 알림 (한 시간에 한 번). listen 로그·`hook-errors.log` 에 토큰 모양 문자열을 가림. README 에 재발급 절차·키체인 한계
- 비활성화된 Slack 계정의 relay 기기 토큰이 계속 동작하던 문제 ([relay v1](docs/spec/relay-v1.md#기기-토큰-관리)): 인증 때마다 `users.info`(1시간 캐시)를 보고 `STONER_RELAY_AUTH_BLOCK`(기본 `deleted`, `guest`·`external` 추가 가능)에 걸리면 401 + 기기 토큰 전부 폐기·대기열·보류 정리. Slack `user_change` 이벤트로 바로 반영 (manifest 봇 이벤트에 `user_change` 추가 — 이미 만든 앱은 App Manifest 반영 필요). `users.info` 가 실패하면 마지막 값으로 계속 동작
- 사람 간 메시지 받는 사람을 바꿀 수 있는 표시 이름으로 찾던 문제 ([relay v1](docs/spec/relay-v1.md#사람-간-메시지)): 보내기 미리보기에 relay 가 확정한 Slack ID·이메일을 보여 주고 [보내기] 는 그 ID 로 보냄 (새 경로 `GET /v1/resolve`, 로컬 `outbound.resolved_user`). 이름은 relay 가 기록한 이름과 지금 Slack 이름이 둘 다 맞는 사람이 한 명일 때만 확정, 기록한 이름은 `users.info` 를 볼 때마다 갱신. `user:alice@example.com` 이메일 주소 지정 (봇에 `users:read.email` 필요, 없으면 400 `email_unsupported`). 받는 쪽 알림에 보낸 사람 이메일도. relay 서버를 먼저 올려야 함 (옛 relay 면 예전처럼 이름으로)
- relay 남용·서비스 거부 ([relay v1](docs/spec/relay-v1.md#요청-제한)): 사용자별 요청 제한 — `/v1/send` 분당 5·시간당 30, 같은 받는 사람 분당 2, 받는 사람의 승인 대기 20건이면 거부, 회신·버튼·수정·반응 분당 60, 파일 분당 10 (넘으면 429 `rate_limited` + `Retry-After`, `STONER_RELAY_RATE_*`·`STONER_RELAY_HOLD_MAX` 로 조정). `/v1/send` 본문 4,000자 상한. link 실패 집계는 `STONER_RELAY_TRUSTED_PROXIES` 에 든 프록시에서 온 연결만 `X-Forwarded-For` 를 씀 (리버스 프록시 뒤 배포는 이 값을 설정해야 사람별로 셈). 소켓 읽기 타임아웃 70초, 동시 연결 500 (넘으면 503), 기기 토큰 하나의 동시 `/v1/inbox` 2개. 메모리 기록 크기 상한. 로컬은 429 를 다음 회차에 다시 보냄
- Slack 공유 채널에서 relay 대화 권한이 채널 단위라, 같은 채널에서 봇을 멘션한 다른 사람이 내 봇 글을 고치거나(`/v1/edit`) 내 스레드에 글·버튼을 올리고, 그 버튼을 내가 누르면 값이 내 stoner 로 들어가던 문제 ([relay v1](docs/spec/relay-v1.md#보내기-대행)): 공유 채널은 그 사람이 멘션한 스레드에만 보내기, 수정은 자기 기기가 올린 글만, 버튼 누름은 버튼 글 주인 것만 (새 relay 표 `conversation_thread`·`posted` — MySQL 이면 `mysql_schema.sql` 먼저 실행, 업그레이드 전 채널 대화는 다시 멘션해야 회신 가능). 로컬은 stoner 가 올린 글의 직접 연결 버튼만 받음 (새 표 `button_post`). relay 서버를 먼저 올려야 함
- 원격 권한 승인 화면이 실제 명령과 다를 수 있던 문제 ([remote-answer v1](docs/spec/remote-answer-v1.md#안전)): 1500자에서 잘린 요약에는 버튼을 달지 않고 자리 비움이면 바로 거부. Bash `description` 은 명령 뒤에 "에이전트 설명:" 으로 구분. 자리 비움 중 원격 허용은 허용 목록만 (새 설정 `remote_away_policy` 기본 `safe` — 읽기 도구·worktree 안 편집·`git status`·`pytest` 같은 단일 읽기 전용 명령, 추가는 `remote_safe_commands`, 예전 동작은 `legacy`). 키를 넣기 전·자리 비움 Esc 전에 화면 확인 창에 기록한 명령(첫 줄 앞 60자)·파일 이름이 있는지 확인, 다르면 `stale`
- 받은 세션 제한 우회 ([relay v1](docs/spec/relay-v1.md#받은-세션-제한)): 표시가 붙은 세션이 `stoner send --from <다른 값>`·`CLAUDE_CODE_SESSION_ID` 바꾸기·MCP `send` 의 다른 `session` 으로 발신자를 바꿔 표시 전파를 끊던 문제 — 차단(`deny`). 표시가 붙은 세션이 stoner 를 부른 뒤 10초 안에 생긴 메시지는 발신자와 상관없이 표시를 받음 (새 표 `guard_pending`). 표시가 붙을 메시지는 Codex 세션·`agent:codex` 로 보내지 않고 오류, broadcast 등으로 간 것도 Codex 는 받지 않음. 표시가 붙은 세션의 인터프리터 한 줄 실행(`python -c`·`node -e` 등)과 worktree 밖 파일 도구 경로는 확인(`ask`). 비밀값 차단 문구가 "차단 (…): 비밀값 읽기: …" 로 바뀜
- relay 기기 토큰이 영구 유효하고 폐기·목록이 없던 문제 ([relay v1](docs/spec/relay-v1.md#기기-토큰-관리)): 새 경로 `GET /v1/devices`·`POST /v1/devices/revoke`·`POST /v1/rotate`, 로컬 `stoner channel devices slack [--revoke <id> | --revoke-others]`. link 때마다 Slack DM 에 "🔌 새 기기 연결" + [이 기기 끊기] (기기 주인이 누를 때만 폐기). 30일(`STONER_RELAY_DEVICE_IDLE_TTL`) 안 쓴 토큰은 폐기, listen 이 7일마다 토큰을 회전(옛 토큰은 5분 유예). 요청마다 `last_ip` 기록. relay 표 `device` 에 열 추가 — SQLite 는 자동, MySQL 은 `mysql_schema.sql` 머리의 업그레이드 ALTER 먼저 실행. relay 서버를 먼저 올려야 함
- 데이터 폴더가 누구나 읽을 수 있던 문제 (`~/.stoner/data` 755, `stoner.db`·로그 644 — 채널 메시지 본문·설정이 들어 있음): 새 DB 폴더는 0700, `stoner.db`(`-wal`·`-shm` 포함)는 0600 으로 만들고, launchd 등록(listen·주기 sync·자동 report)은 plist 에 `Umask` 077 을 넣고 로그를 0600 으로 먼저 만듦. 기존 설치는 `stoner setup`·`stoner update`·`stoner doctor` 때(그리고 스키마가 바뀔 때) 데이터 폴더의 group·other 권한을 자동으로 뺌 (`stoner setup` 은 한 줄 알림). relay 서버 SQLite DB 도 새로 만들 때 0600
- Slack 채널에서 봇을 @멘션하면 그 채널이 기본 대화가 돼서 세션 무응답·dispatcher 알림과 사람 간 메시지 [보내기] 확인이 채널로 가던 문제. 기본 대화는 DM 으로만 바꾸고, 채널에서 온 요청에 대한 알림도 DM 으로 보냄 (dispatcher 답장은 그대로 그 스레드로)
- relay 서버: 본문을 읽기 전에 에러로 끝난 요청(인증 실패 등)의 남은 본문을 처리. keep-alive 연결에 남아 앞단 프록시가 연결을 재사용할 때 다음 요청이 HTTP 501 로 실패하던 문제 (작으면 읽어 버리고, 크거나 길이를 모르면 연결을 닫음)
- watchdog: 한 번 알린 세션은 옛 메시지가 남아 있는 한 새 메시지가 와도 다시 깨우지 않던 문제 (알린 뒤 새 메시지가 오면 깨우기부터 다시, OSS stoner #8 반영)
- Claude 깨우기 대기자가 8시간이 다 돼 끝날 때 "대기 중" 표시(`waiter_token`)를 안 지워서, 아무도 못 깨우는 세션이 대기 중으로 보이던 문제. 끝나는 시각(`waiter_until`)도 기록 (Python·Rust, OSS stoner #6 반영)
- dispatcher·Codex 알림이 엉뚱한 cmux 탭으로 가던 문제: hook 이 기록한 `CMUX_SURFACE_ID` 대신 에이전트 프로세스의 tty 와 같은 cmux 탭(`cmux tree` 의 `tty`)으로 보냄. 기록값은 물려받은 값일 수 있어서(herdr 안 세션은 herdr 를 띄운 탭) 쉬는 dispatcher 가 깨지 않고 Slack 요청이 15분 넘게 밀린 일이 있었음. cmux 탭을 못 찾으면 herdr 로
- cmux 호출(dispatcher 띄우기·cmux 알림·`stoner top` 의 g 이동): 물려받은 `CMUX_SOCKET_PATH` 파일이 없고(cmux 가 다른 소켓 이름으로 재시작) `~/.local/state/cmux/last-socket-path` 의 경로가 있으면 그 경로로 실행 (`Socket not found` 로 실패하던 것)
- 살아 있는 세션을 hook 기록 대신 실행 중인 에이전트 프로세스 기준으로 판정
  - Claude Code: `~/.claude/sessions/<pid>.json` — pid 가 살아 있고 그 프로세스 시작 시각이 `procStart` 와 같아야 함 (재사용된 pid 구분)
  - Codex: 실행 중인 `codex` 프로세스가 열어 둔 대화 파일(`rollout-*-<세션 ID>.jsonl`). `lsof` 한 번으로 찾음
  - 오래 쉬었지만 프로세스가 떠 있는 세션(가져온 세션, 새 프로세스로 다시 연 세션 포함)이 `who`·`status`·`top` 에 나옴
  - 창을 닫은 Codex 대화가 공용 app-server 프로세스가 살아 있다는 이유로 계속 활성으로 남던 문제 수정
  - 백그라운드로 옮겨 세션 ID 가 바뀐 대화는 이어받은 세션으로 셈
  - `stoner sync` 가 판정 결과를 DB 종료 기록에 반영
  - 파일·`ps`·`lsof` 를 못 쓰면 기존 방식(종료 기록 없음 + 기록된 pid 생존)으로 판정
- `stoner scan` 을 `--json` 없이 실행하면 항상 `UnboundLocalError` 로 죽던 문제 (반복 변수가 번역 함수 `t` 를 가림)

### 바뀜
- `/run` 코드 글을 모바일에서 복사하기 쉽게: 실행·위험 확인 허용·거부 명령을 명령만 든 코드 블록으로 따로 보냄 (Telegram 은 블록의 복사 버튼으로 명령만 복사).

### 2026-11-06 버전 올림

#### 추가
- Rust 스캐너 `stoner-scan` (libgit2): worktree 스캔을 git 프로세스 수백 번 대신 한 프로세스로 처리
  - `stoner setup`·`update` 가 빌드해 `~/.stoner/venv/bin` 에 설치. 따로 하려면 `stoner install-scanner`
  - Rust 가 없으면 rustup 공식 설치를 물어봄. 없거나 실패하면 Python 방식으로 동작 (결과 같음)
  - 소스 지문이 다른(옛 소스로 빌드한) 스캐너는 쓰지 않음
- 튜토리얼: `tutorial.sh`(설치 전)·`stoner tutorial`(설치 후)이 온보딩 프롬프트를 넣어 Claude Code·Codex 세션을 엶. 설치 확인·설치부터 sync·top·메모·report·clean 까지 한 단계씩 같이 해 보고, 관찰한 상태에 맞춰 worktree 방식 등을 권함 (특정 ADE 는 권하지 않음, 지우는 명령은 실행하지 않음)
- 연습용 환경 `stoner practice start | <명령> | end`: 가상 회사 ACME 의 예시 데이터로 정리(`clean --apply`)·report·메시지를 진짜 데이터와 섞이지 않게 해 봄. 튜토리얼이 기록이 적거나 지우는 기능을 해 보고 싶을 때 제안함
- `install.sh`: `~/.stoner` 에 실행 환경을 만들고 `stoner setup` 실행. 설치 위치를 보여 주고, `STONER_HOME` 을 소스 폴더·git 레포·임시 폴더로 주면 막음
- `stoner update`: 소스 `git pull --ff-only` → 의존성이 바뀌면 다시 설치 → hook·MCP·스킬·스캐너 다시 확인
- 새 버전 알림: 하루 한 번 소스 checkout 의 upstream 에 stoner 소스 변경이 있는지 확인해 `top`·`status`·`doctor` 에 표시 (`stoner update --check` 로 바로 확인). 자동으로 받지는 않음
- `stoner uninstall` (별칭 `remove`): stoner 가 넣은 것만 해제. 데이터 삭제는 따로 물어봄 (`--keep-data`·`--yes`·`--dry-run`)
- 작업 폴더 추정: `--root` 없이 setup 하면 최근 Claude·Codex 세션이 작업한 레포가 가장 많은 폴더를 추정해 확인받음. 레포가 없는 폴더면 다시 물음
- setup·doctor 경고: stoner 소스가 작업 브랜치 checkout·임시 폴더에 있으면 알림
- setup: macOS 에서 주기 sync 가 없으면 등록할지 물어봄
- cmux 안의 Codex 에 `cmux agent message` 로 메시지 알림
- README 로고, 활동 단계별 영문 스크린샷(가상 예시 데이터)과 캡처 스크립트

#### 변경
- 설치 구조를 `~/.stoner/` 한곳으로 모음 (`venv/` 실행 환경 + 스캐너, `data/` DB·report·로그·설정 백업, `src` 소스 링크). 밖에는 `~/.local/bin/stoner` 링크 하나
  - 예전 설치(uv tool + `~/.local/share/stoner`)는 setup·update 때 데이터를 옮기고 launchd 로그 경로를 고치고 uv tool 설치를 지움
- worktree 탐색: 작업 폴더 아래 3단계까지 내려가며 레포를 찾음 (bare 레포 묶음 폴더, 작업 폴더 자체가 레포인 경우 포함)
- 기본 작업 폴더를 `~/PycharmProjects` 고정에서 흔한 작업 폴더(`~/code`·`~/src`·`~/Projects` 등)로
- Python 스캔 속도 약 2배: `git status` 를 worktree 마다 한 번만, 스레드 수를 `min(8, CPU 코어 수)` 로
- 에이전트 설정 백업을 설정 폴더 옆 `.bak-stoner` 대신 데이터 폴더 `backups/` 에 남김 (처음 원본 `.orig`, 바로 전 `.last`)
- report 돌 이스터에그: 한 번 화내면 차분하게 가라앉고, 그 뒤로는 계속 눌러도 다시 화내지 않음
- 영문 report 라벨 정리 (대문자, 개수 표기, 펼친 줄 라벨 폭)

#### 수정
- `stoner clean`: 한글 등 비ASCII 파일명만 바꾼 미푸시 커밋을 "이미 반영됨" 으로 잘못 판정해 지워도 된다고 볼 수 있던 문제 (git 출력을 `-z` 로 받음)
- hook: 에이전트 프로세스를 못 찾은 세션이 도구 호출마다 `ps` 를 최대 6번 띄우던 문제 (다시 찾기는 세션 시작·프롬프트 입력 때만)
- uninstall 뒤 빈 `"hooks"` 키·stoner 가 만든 `~/.codex/hooks.json` 이 남던 문제
- Rust 빌드 결과(약 100MB)가 소스 폴더에 남던 문제 (임시 폴더에서 빌드 후 삭제)
- clean 출력의 상태 열이 한글 폭 때문에 어긋나던 문제
- status 에서 긴 티켓 상태(예: In Progress)가 제목과 붙어 나오던 문제

## [0.1.0] - 2026-11-05

### 추가
- 첫 공개: 에이전트 세션·worktree·티켓·PR 현황 SSOT
- `stoner sync`·`status`·`log`·`top`(TUI)·`report`(daily·weekly, HTML·Markdown·Slack)·`clean`
- 세션 간 메시지·handoff, 메모, MCP 서버, Claude·Codex hook, `stoner setup`·`doctor`·`import`
