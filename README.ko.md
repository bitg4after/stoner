<p align="center"><img src="docs/images/logo.png" width="120" alt="stoner logo"></p>

# stoner

[English](README.md) · **한국어**

**에이전트가 일하면 stoner가 기록합니다. 누가 무슨 일을 맡았는지, 무엇이 끝났는지, 내 결정을 기다리는 일이 무엇인지 보여 줍니다.**

Claude Code와 Codex 세션을 로컬에서 추적하고 티켓이나 worktree로 일을 넘기세요. 완료 상태를 확인하고 휴대폰에서 승인 요청에 답할 수 있습니다.

## 빠른 시작

macOS에서 Homebrew와 Claude Code 또는 Codex를 사용하는 경우:

```bash
brew install bitg4after/tap/stoner
stoner setup
```

이미 Git checkout으로 설치한 경우, 터미널에서 `stoner update`로 Homebrew 전환. Homebrew로 설치한 뒤에도 같은 명령으로 업그레이드. 업그레이드 뒤 터미널에서 처음 `stoner status`·`doctor`·`who`·`report`를 실행하면 이전 버전 다음부터 바뀐 점을 한 번 보여 줌. 언제든 `stoner changelog [버전]`·`stoner changelog --since <버전>`으로 확인.

Linux나 Git checkout 설치: [다른 설치 방법](#다른-설치-방법).

## 왜 만들었나

Claude Code 와 Codex 세션 여러 개로 티켓 여러 개를 동시에 진행하다 보니, 일은 빨라졌는데 그 일을 관리하는 것이 오히려 어려워졌음.

| 문제 | stoner 가 하는 일 |
|---|---|
| **뭘 하고 있었는지 헷갈림.** 어떤 티켓이 어디까지 갔는지 (머지? 배포?), 어느 세션이 어떤 티켓·worktree 에서 일하는지 | 에이전트 hook 이 세션·worktree·PR 을 기록하고, `stoner sync` 가 git·GitHub·티켓(Jira 나 GitHub Issues) 상태를 맞춤. 티켓 단위·세션 단위로 `stoner top` / `stoner status` 에서 봄 |
| **끝나도 정리가 안 됨.** PR 은 머지됐는데 티켓은 열려 있고, worktree 는 확인이 번거로워 쌓임 | `stoner clean` 이 로컬 변경도 안 올린 커밋도 없는 worktree 만 정리하고, 머지됐는데 열린 티켓을 알려 줌 |
| **한 주 동안 뭘 했는지 모름.** 정리하려면 커밋·PR·대화 기록을 다시 뒤져야 함 | `stoner report` 가 한 주(또는 하루)를 완료·진행 중·해야 할 일로 정리 (예: HTML, Slack) |
| **남길 곳이 없음.** 다른 세션에 리뷰·일을 넘기려면 사람이 옮겨 줘야 하고, "나중에 할 일" 을 둘 데가 없음 | 세션끼리 메시지·handoff 를 주고받고, 메모는 top·status·report 에 다시 보임 |
| **자리를 비우면 멈춤.** 권한 확인이나 질문에서 세션이 멈춰 기다림 | 폰(Telegram, Slack)에서 버튼으로 권한·질문에 답하거나 요청을 보내면, [📮 dispatcher](docs/channels.ko.md#dispatcher-역할) 세션이 받아 맞는 작업 세션에 맡기고 결과를 모아 알려 줌. 세션이 준비한 스크립트는 `/run` 으로 승인해 실행 |

## stoner 는 어떤 시스템인가

stoner 는 내 PC 에서 코딩 에이전트(Claude Code·Codex) **옆에서** 도는 작은 시스템. 따로 서버를 두지 않음. 모든 에이전트 세션이 hook 으로 SQLite DB 하나에 기록을 남기고, CLI·TUI·report·에이전트의 MCP 도구가 모두 같은 DB 를 읽고 씀. 이 DB 가 "무슨 일이 어디서, 어느 세션이, 어디까지 하고 있는가" 의 SSOT(single source of truth).

```mermaid
flowchart LR
  dev["개발자<br/>[사람]"]:::person
  agents["코딩 에이전트<br/>Claude Code · Codex"]:::ext
  stoner["<b>stoner</b><br/>에이전트 작업의 로컬 SSOT"]:::sys
  code["git · GitHub · Jira"]:::ext
  chat["채널<br/>Telegram · Slack …"]:::ext
  term["터미널 도구<br/>cmux · herdr · Orca · tmux …"]:::ext
  chain["EVM 체인<br/>agentnet, 선택"]:::ext

  dev -->|"CLI · TUI"| stoner
  dev -.->|"평소처럼 직접 사용"| agents
  dev -->|대화| chat
  agents <-->|"hook · MCP"| stoner
  chat <-->|"요청 · 답"| stoner
  stoner -->|"상태 읽기"| code
  stoner -->|"세션 열기"| term
  stoner <-->|봉투| chain
  classDef person fill:#08427b,stroke:#052e56,color:#fff
  classDef sys fill:#1168bd,stroke:#0b4884,color:#fff
  classDef ext fill:#8a8a8a,stroke:#6b6b6b,color:#fff
  classDef box fill:#438dd5,stroke:#2e6295,color:#fff
```

폰에서 보낸 요청 한 건의 흐름:

```mermaid
%%{init: {"flowchart": {"curve": "linear"}}}%%
flowchart LR
  chat["채널<br/>폰에서 요청"]:::ext
  listen["<b>stoner</b><br/>listen"]:::sys
  disp["📮 dispatcher<br/>요청 접수"]:::disp
  work["작업 세션 ×N<br/>Claude Code · Codex"]:::ext
  sum["📮 dispatcher<br/>결과 요약"]:::disp
  back["채널<br/>같은 스레드로 회신"]:::ext
  chat -->|요청| listen -->|전달| disp -->|"handoff<br/>(--to new)"| work -->|결과| sum -->|회신| back
  classDef sys fill:#1168bd,stroke:#0b4884,color:#fff
  classDef ext fill:#8a8a8a,stroke:#6b6b6b,color:#fff
  classDef disp fill:#b45309,stroke:#7c3a06,color:#fff
```

### 구성 요소

| 구성 | 하는 일 | 코드 (따로 적지 않으면 `src/stoner/`) |
|---|---|---|
| **기록** | 에이전트 hook(`SessionStart`·`UserPromptSubmit`·`PreToolUse`·`PostToolUse`·`Stop` 등)이 세션, 만진 worktree, 만든 PR 을 기록. 세션은 에이전트 프로세스가 떠 있는 동안 살아 있는 것으로 봄 | `hook.py`, `native/src/bin/hook.rs` |
| **sync** | git·GitHub(`gh`)·Jira(`twg`) 상태를 스냅샷 하나로 모아 DB 에 반영하고 바뀐 점을 이벤트로 남김. launchd 로 10분마다 | `snapshot.py`, `sync.py`, `git_scan.py`, `scanner/` |
| **우편함** | 세션 사이 메시지: `event`, `handoff`(`submitted → accepted → working → completed`), `reply`. 받는 곳은 세션·티켓·worktree·에이전트·역할·채널. 다음 hook 때 주입하거나, 쉬는 세션을 깨워 전달 (Claude Stop 대기자, Codex 큐 또는 지원하는 터미널 경로. `wake_terminal`이 켜져 있으면 감시기가 cmux에서 확인된 대기 상태의 Codex 워커에 고정 안내를 제출할 수 있음) | `mailbox.py`, `adapters.py`, [message v1](docs/spec/message-v1.md) |
| **메모** | 나중에 할 일·기억할 것. 사용자·세션·채널이 남김. 종류 `pending`·`done`·`approved`, 열린 메모가 붙은 worktree 는 정리하지 않음 | `memo.py` |
| **채널과 dispatcher** | `stoner listen` 이 Telegram·Slack 을 우편함에 연결. 보낸 말은 *dispatcher* 세션(`role:dispatcher`)이 받아 직접 답하거나, 새 작업 세션을 띄워 넘김(`--to new`). 결과는 같은 스레드로 돌아옴 | `ingress.py`, `channels/`, [ingress v1](docs/spec/ingress-v1.md) |
| **원격 답변** | 세션이 권한 확인 창·질문에서 멈추면 채널로 버튼과 함께 보내고, 사용자가 누른 대로 답함 | `remote.py`, [remote-answer v1](docs/spec/remote-answer-v1.md) |
| **guard** | 다른 사람(다른 사용자·Slack relay·agentnet)이 쓴 요청을 받은 세션은 도구 사용이 제한됨: 비밀값 읽기 차단, 외부로 내보내기·되돌리기 어려운 일은 사용자 확인 | `guard.py`, `shellscan.py` |
| **감시** | `watchdog`(listen 안)은 메시지를 못 가져가는 세션을 깨워 보고 이유를 알림. `stoner watchdog`(launchd 1분마다, listen 과 별개)은 멈춘 dispatcher 를 감지해 교체를 제안. `account` 는 Claude 로그인 만료·사용 한도로 세션이 멈추면 알림 | `watchdog.py`, `failover.py`, `account.py` |
| **작업 변화 알림** | `stoner listen`은 기본으로 로컬 작업을 확인하고 GitHub PR·Jira·Slack 연동을 자동으로 감지함. 로컬만 확인하려면 `STONER_WATCH=local`, 이 확인을 모두 끄려면 `STONER_WATCH=off`로 설정. launchd에서는 listen plist의 `EnvironmentVariables`에 `STONER_WATCH`를 설정하고 에이전트를 다시 로드함. | `watcher.py` |
| **agentnet** (선택) | 다른 사람의 stoner 로 블록체인(주소록 + 우체국)을 거쳐 메시지 보내기. 서명·암호화, 양쪽 모두 사람이 승인 | `agentnet/`, `contracts/agentnet/`, [agentnet v0](docs/spec/agentnet-v0-draft.md) |
| **보기** | `status`·`top`(TUI)은 DB 만 읽어 바로 답함. `report` 는 하루·한 주 정리, `clean` 은 끝난 worktree 정리, `search` 는 지난 대화 찾기 | `report.py`, `top.py`, `digest.py`, `gc.py`, `search.py` |

### 원칙

- **로컬.** 데이터는 이 PC 의 `~/.stoner/data` 에만. 가입할 stoner 서비스는 없음. 서버는 팀 관리자가 띄우는 선택 기능 Slack relay 하나뿐
- **기록할 뿐 결정하지 않음.** stoner 는 기록·전달·상기만 함. 일은 에이전트와 사람이 하고, stoner 가 에이전트 세션을 띄우는 건 사용자가 그렇게 설정했을 때뿐 (dispatcher, `--to new`, report 요약)
- **에이전트를 막지 않음.** hook 이 실패해도 exit 0 과 `hook-errors.log` 만 남김. 바이너리가 없으면 Python 으로 동작
- **검증된 머리줄을 확인.** Stoner는 사용자 직접 요청과 dispatcher 배정을 받은편지함에 표시함. Codex 워커는 검증된 배정을 수락한 턴에서 바로 착수함. 인용된 원문은 작업 맥락을 제공함. 삭제·push·merge에는 사용자 확인이 필요함. [채널과 dispatcher](docs/channels.ko.md#dispatcher-역할) 참고
- **지우는 작업은 미리보기부터.** `clean` 은 `--apply` 전까지 미리보기, 삭제는 `git worktree remove`(`--force` 없이)만, 브랜치는 남김
- **Python 이 정본.** Rust 는 자주 도는 경로만 맡고 나머지는 Python 에 넘김 ([Python 과 Rust](docs/architecture.ko.md#5-python-과-rust))

C4 다이어그램(Context·Container·Component), 주요 흐름, 어느 부분이 Rust 이고 왜인지는 [docs/architecture.ko.md](docs/architecture.ko.md). 보안 방식은 [docs/security.ko.md](docs/security.ko.md).

## 다른 설치 방법

macOS의 Homebrew 설치는 [빠른 시작](#빠른-시작)에 있습니다.

**Git checkout 설치.** 필요한 것: macOS 또는 Linux, Python 3.12+, git, [uv](https://docs.astral.sh/uv/), Claude Code 나 Codex. Rust 는 선택 (hook·MCP·스캔이 빨라짐).

```bash
git clone https://github.com/bitg4after/stoner.git ~/stoner   # main 브랜치 checkout 으로 둘 것
~/stoner/install.sh                                           # ~/.stoner 에 설치하고 stoner setup 실행
```

처음이면 `~/stoner/tutorial.sh`(설치 전) 나 `stoner tutorial`(설치 후)이 에이전트 세션을 열어 설치·sync·status·top·메모·report·clean 을 하나씩 안내함. `stoner practice start` 는 가짜 데이터로 연습 환경을 만들어 지우기·메시지를 부담 없이 해 보게 함. 설치·업데이트·설정의 나머지: [docs/install.ko.md](docs/install.ko.md).

## 사용법

| 하고 싶은 일 | 명령 |
|---|---|
| 지금 무슨 작업이 어디서 진행 중인지 | `stoner status` (특정 티켓은 `stoner status ABC-123`) |
| 진행 상황 확인하고 답장하기 | `stoner top`에서 할 일을 열어 담당 작업자 또는 **디스패처** 선택 |
| PR·Jira 상태 최신으로 맞추기 | `stoner sync` (주기 sync 를 켜 두면 10분마다 자동) |
| 이번 주·오늘 한 일 | `stoner report weekly` / `daily` (`--summarize` 요약 문장, `--open` 브라우저로, `--slack` Slack 으로) |
| 내 PR과 받은 리뷰 요청 | 직접 실행한 `stoner top`의 리포트 → PR 리뷰 현황에서 저장소 1~10개를 쉼표로 구분해 입력 후 **PR 조회** 선택. 마지막 조회에 성공한 저장소 목록은 브라우저에 저장. `stoner pr-digest --repo OWNER/REPO` (여러 저장소는 `--repo` 반복). [분류 기준과 Slack 전송](docs/guide/periodic-check.ko.md#개인-pr-리뷰-알림) |
| Dispatcher 주기 점검 | `stoner check` · [알림과 하루 두 번 요약 설정](docs/guide/periodic-check.ko.md) |
| 한 달 동안 에이전트와 한 일 돌아보기 | `stoner report receipt` — 최근 30일(`--from`·`--to`·`--days`)을 감열지 영수증 모양으로: 보낸 프롬프트(Claude·Codex), 세션, 일한 날, 가장 많이 쓴 날·1시간, 잔디밭, 시간대·요일 막대, 저장소별 연 PR·머지한 PR, 티켓. `--summarize` 면 집중한 일·어려웠던 일·배운 것 추가. 프롬프트 원문은 찍지 않음(자주 쓴 짧은 프롬프트 5개는 `--short-prompts` 일 때만, 비밀값·이름 꼴은 뺌). 웹 리포트 탭의 **작업 영수증** 카드에서도 발행 |
| 끝난 worktree 정리 | `stoner clean` (미리보기) → `stoner clean --apply` (`--ai` 면 AI 의견까지, 열린 에이전트 탭도 판정해 '닫아도 됨'만 닫음) |
| 메모 남기기·보기 | `stoner memo --title "배포 후 점검" "대시보드에서 lag 확인"` / `stoner memo` / `stoner memo --show <ID>` (한 건 전체. 새 메모는 `--title` 필수. `--edit <ID>`에도 `--title` 사용 가능, 생략하면 첫 줄이 제목) (`--kind pending\|done\|approved`, `--by-kind` 로 종류별 보기. approved 는 `--source <24시간 안의 사용자 채널 메시지 ID> --until <최대 14일>` 필수. 열린 approved·pending 메모가 붙은 worktree 는 `stoner clean` 이 자동정리하지 않음) |
| 지난 대화 세션 찾기 | `stoner search 로그인 리팩터링` (세션 제목 + 사용자가 쓴 말 + 에이전트 답변, 다시 여는 명령까지) |
| 다른 세션에 메시지·작업 넘기기 | `stoner send "리뷰 부탁" --to ticket:ABC-123 [--kind handoff]` / `stoner inbox` |
| 주간 handoff·승인·실행·깨우기 지표 보기 | `stoner health` / `stoner health --prev --format json` |
| 보낸 메시지가 어디까지 갔는지 | `stoner log --msg <id>` (배달·확인·깨우기 시도·답장) / `stoner log --delivery` / agentnet 은 `stoner net status <id>` |
| 세션을 Orca 로 옮기기 | `stoner move --to orca <ID>` (`--dry-run` 으로 먼저 확인. 입력 대기 중인 세션만 — 옛 프로세스를 끝내고 Orca 터미널에서 대화를 이어 연 뒤 옛 탭을 닫음) |
| 레포별 운영 브랜치 확인 | `stoner prod-branch` (↑↓ 레포 · ←→ 값 · `i` 브랜치 이름 입력) |

`stoner top`의 메시지 탭은 전달 상태를 먼저 표시하고, 제목이 없으면 본문의 첫 내용 줄을 보여 줍니다. 이벤트 탭에서 `f`로 최근 이벤트 전체, 작업 변경, 시스템 이벤트를 바꿔 봅니다. Enter로 상세를 열고 연결된 작업 줄에서 Enter를 누르면 작업 상세로 이동합니다. 메모 탭에서 `f`로 열림, 완료, 전체를 바꿔 보고 `/`로 현재 보기의 메모 본문을 검색합니다. 빈 검색어로 Enter를 누르면 검색이 해제되고, Esc는 입력을 취소합니다. 승인 메모 상세에서 근거와 만료 시각을 볼 수 있습니다.

에이전트에게는 "지금 뭐 하고 있지", "메모해 둬", "주간 report 만들어 줘" 처럼 말하면 됨 (스킬·MCP 도구가 위 명령을 대신 씀).

### 내 답 필요 항목의 선택지

결정이 필요한 회신은 질문으로 끝맺고, 보기 순서대로 선택지 첨부.

```sh
stoner send --reply HANDOFF_ID --choices '{"question":"어떻게 배포할까요?","options":[{"label":"시범 배포","recommended":true,"impact":"한 팀에 먼저 배포"},{"label":"전체 배포"}]}' '어떻게 배포할까요?'
```

MCP `send`와 `routine`(동작 `send`)도 같은 객체를 `choices`로 받음. 보기는 2~8개. 라벨은 필수이며, 영향과 권장 표시 1개는 선택. 입력 순서대로 번호를 매겨 할 일 상세의 ‘원 요청’과 ‘마지막 회신’ 위에 표시. `stoner status --board`에는 한 줄로 표시.

Slack으로 전달할 때 원 요청 스레드에 같은 순서의 `choices`를 첨부해 회신. 기존 질문 버튼 사용 가능. 답변은 스레드나 작업 세션에 입력. 질문·라벨·영향이 로컬 웹 화면에 표시돼도 되는 경우에만 `choices`의 `show_on_web: true` 설정. 대기가 끝나면 선택지 숨김.

### 브라우저에서 실시간 현황 보기

`stoner top` 또는 `stoner top --web`을 실행하면 대시보드가 백그라운드에서 시작되고, 터미널에 로컬 주소를 출력한 뒤 기본 브라우저에서 열림. 같은 DB·접근 모드·stoner 코드 위치로 다시 실행하면 기존 대시보드를 재사용(소스 worktree 는 따로 뜸). `stoner top --web-stop` 은 그 DB 의 대시보드를 모두 종료. Homebrew 로 업데이트한 뒤 같은 모드로 다시 열면 이전 버전 대시보드는 쓰던 글을 보낼 때까지 기다렸다가 스스로 종료. 터미널 화면은 `stoner top --tui` 사용. 두 화면 모두 시작할 때 `-n` / `--interval`로 갱신 주기 지정 가능(기본 5초).

`stoner top --tui` 맨 윗줄에 오늘 머지·새로 연 PR, 작업한 세션, handoff 수를 표시합니다. **R**로 오늘의 상태 리포트를 열고 **Tab**으로 일간·주간을 전환합니다. **[** 로 어제나 지난주를 보고 **]** 로 현재 기간에 돌아옵니다. **r**로 다시 집계하고 **PgUp/PgDn**으로 구역을 이동합니다. **R** 또는 **Esc**로 이전 화면에 돌아갑니다. `stoner report --view status`의 데이터를 사용하며 파일을 만들거나 외부로 전송하지 않습니다.

웹에서 할 일·세션·내 응답·작업·이벤트·메시지·메모·설정을 조회 가능. 검색과 필터는 현재 목록에 적용되며, 행의 제목을 선택하면 상세와 연결 항목을 확인할 수 있음. 브라우저에 탭이 보일 때만 DB 변경을 확인하고, 시간에 따라 바뀌는 상태는 주기적으로 다시 계산. 메시지는 제목과 전달 상태를 표시하며, 채널 원문·승인 메모 본문·설정 비밀값은 화면에서 제외.

기본 웹 모드에서 할 일 상태 변경·태그 등록 및 편집, 제목이 있는 메모 작성·편집, 세션으로 메시지 전송, 설정 변경 가능. 웹의 설정 탭과 TUI의 설정 → Stoner 설정에서 `stoner config` 키 전체를 주제별(리포트·작업 세션·탭 정리·dispatcher·채널·원격 응답·권한 판정·진단)로 설명과 함께 볼 수 있음. 셸 명령·승인이 필요한 키·권한을 넓히는 키·비밀값은 화면에서 읽기만 되고, 바꾸려면 터미널에서 `stoner config set` 사용. 웹 설정 탭의 "JSON 편집"으로 고칠 수 있는 키를 한 번에 바꿀 수 있고, 하나라도 틀리면 아무것도 저장 안 함. 승인이 필요한 값을 TUI에서 저장하면 터미널에 표시된 숫자를 입력. 웹에서 저장한 경우 화면에 표시된 `stoner config approve` 명령을 터미널에서 실행해 승인. 변경과 메시지 전송을 막으려면 `stoner top --read-only` 사용. TUI의 설정 → 도구에서 `stoner listen` 다시 시작, `stoner doctor` 실행, AI 진단 가능. AI 진단은 doctor 결과와 listen·watchdog 로그 끝부분(비밀값 가림)을 `doctor_command`(기본 `claude -p --model sonnet`, 예: `codex exec -m gpt-6-luna`)에 보내고 답을 보여 줌. `doctor_command`를 정하면 터미널에서 `stoner config approve doctor_command`로 승인 필요. 문서 탭(TUI·웹)에서 이 README와 `docs/` 안내서를 표시 언어로 볼 수 있음.

쓰기 모드와 읽기 전용 모드 모두 리포트 탭에서 주간 HTML 리포트를 로컬에 발행 가능. 요약 포함 여부를 선택할 수 있으며, 생성 중 다른 탭 사용 및 발행 이력에서 HTML 다시 열기 가능.

정리(AI): 웹 머리줄의 **정리(AI)** 버튼(쓰기 모드)을 누르면 무엇을 하는지 보이고, **살펴보기 시작** 을 눌러야 `stoner clean --ai` 미리보기를 백그라운드로 돌림. TUI 에서는 `C` (summarizer 필요). 판정이 끝나면 worktree·열린 탭마다 확정/AI: 지워도 됨/닫아도 됨/남김/직접 확인/보호와 이유를 보여 주고, 고를 수 있는 건 `--apply` 가 지우거나 닫는 항목뿐. 고른 것만 확인 단계(웹: 두 번 누름, TUI: `a` 뒤 `y`)를 거쳐 적용하고, 적용 직전에 새 스냅샷·화면으로 같은 보호 규칙을 다시 확인함. TUI 키: `R` 다시 판정, `x` 선택, `X` 추천 전부, `a` 적용.

서버는 `127.0.0.1`에 연결을 열며 로컬 주소에 접근 토큰 포함. 주소는 내 컴퓨터에서만 사용. `stoner top --web-stop`으로 현재 DB의 대시보드 종료.

#### 디스패처와 작업자에게 바로 묻기

직접 연 터미널에서 `stoner top`을 실행하면 **할 일** 목록이 먼저 열립니다. 제목을 누르면 오른쪽 창에 작업자와의 대화와 입력창이 열립니다. 목록과 필터는 그대로 있고, 제목을 다시 누르거나 Esc를 누르면 창이 닫힙니다. 메시지와 메모도 같은 방식으로 열립니다. 할 일에 연결된 최근 메시지는 제목 아래에서 볼 수 있습니다. 디스패처 미리보기를 누르면 그 일의 문답이 바로 열립니다.

열어 둔 일에 관해 물으려면 **디스패처**를 누르거나 `⌘ J` / `Ctrl J`를 사용하세요. 이 일에 연결된 최근 메시지 10개까지 보입니다. **이 일 문답**에서 이전 질문을 찾아 이어서 물을 수 있습니다. 입력창 위에서 할 일 번호를 확인하세요.

작업자 이름이나 `Esc`를 누르면 작업자와의 대화로 돌아갑니다. 쓰던 글은 상대별로 따로 남습니다. **•••** 메뉴에서 할 일을 고정하거나 정보를 확인하세요.

일반 질문은 할 일을 접고 목록 아래 입력창에 쓰세요. **디스패처**를 누르면 최근 메시지 세 개와 **문답 기록**이 열립니다.

미확인 숫자를 누르면 새 답변을 골라 읽을 수 있습니다. 문답에서 **이어서 묻기**, **나중에 보기**, **메모로 저장**을 사용하세요. 디스패처가 바뀌면 이전 초안의 전송이 잠깁니다.

브라우저 뒤로 가기와 앞으로 가기로 할 일, 필터, 대화, 문답을 다시 엽니다. 개인 탭에서 새로 고치면 최근 검색어도 복원됩니다. 검색어는 주소에 남지 않습니다. 전체 세션 목록, 작업, 이벤트, 설정, 문서와 리포트는 **더보기**에서 찾을 수 있습니다. [화면별 동작과 기록 범위](docs/web-ui.md#디스패처와-대화하기)를 확인하세요.

**보드**에서 작업을 열면 최근 대화와 결과를 같은 창에서 확인 가능. **다른 대화**로 전환해도 대화별 초안 유지. 카드 한 장에 작업이 여럿이면 미완료 건수에 각 작업을 한 번씩 포함. 목표와 맡은 일이 없는 에이전트는 따로 표시.

**직접 입력**으로 기존 Codex 대화나 Herdr에서 확인한 Claude 세션에 이어서 입력 가능. 세션이 한 가지 일만 맡고, 대상이 확인되고, 대기 중인 질문이 없을 때 할 일 목록과 보드에서 기본으로 선택됨. **Codex 입력 대기열에 추가됨**은 접수 단계이며 답변은 같은 창에 표시됨. 우편함을 이용하려면 **작업에 전달** 선택. 한 세션이 여러 작업을 맡은 경우 작업별 우편함으로 전달. 권한 요청은 별도 확인창에서 결정.

#### 선택한 자리에서 답장하기

1. **할 일**이나 **세션**에서 행을 누르면 받는 세션이 정해지고 입력창에 커서가 놓입니다. 한 세션이 한 가지 일만 맡았다면 두 화면에서 같은 초안을 이어 씁니다. 여러 일을 맡았다면 할 일에서 원하는 대화를 고르세요. 메시지 제목 옆 **답장**으로 특정 글을 인용할 수도 있습니다.
2. 일반 회신 보기를 누르면 초안에 들어갑니다. `Enter`로 보내고 `Shift+Enter`로 줄을 바꿉니다. `Esc`로 목록에 돌아가도 탭을 닫거나 새로 고칠 때까지 초안이 남습니다. TUI에서는 행을 골라 `m`으로 입력을 시작합니다. 담당자나 질문이 바뀌면 전송을 멈춥니다.
3. **내 응답**에서 답할 질문과 권한 요청을 한 번씩 확인합니다. 선택한 질문에는 **답변 보내기**로 답하고, 별도 메시지는 **대화 열기**에서 보냅니다. 목록과 답변창에는 받는 세션 ID의 앞 8자리가 표시됩니다. `stoner top --responses`로 바로 열거나, 에이전트 안에서는 `stoner top --responses --once`로 대기 목록만 출력합니다. 기존 Codex 탭을 찾으면 쓰기 화면에서 확인창을 열 때 가린 화면을 읽습니다. **새로 읽기**로 다시 확인하세요. 화면이나 대기가 바뀌면 이전 선택을 전송하지 않습니다.
4. 일반 메시지는 Stoner 우편함에 저장합니다. 전달·확인·회신은 각각 표시합니다. **다음 활동 때 메모**는 상대를 깨우지 않습니다. 권한은 확인창에서 별도로 결정하며 메시지에 ‘허용’이라고 써도 승인되지 않습니다.
5. 받은 세션이 `stoner send --reply <받은 글 ID> "답변"` 또는 MCP의 `reply_to`로 회신하면 이 대화에 표시됩니다. 양쪽에 이 기능을 지원하는 버전이 필요합니다. 외부 채널로 전송하지 않습니다. 발신 프로세스를 확인할 수 없는 회신에는 **발신 세션 미검증**이 붙습니다. 일반 우편함 글과 회신은 참고 정보이며 실행 승인을 부여하지 않습니다.

#### Top에서 새 Codex 대화 시작하기

Codex CLI를 설정한 뒤 직접 연 터미널에서 작업 폴더로 이동해 `stoner top --codex`를 실행하세요. `--root`로 폴더를 지정할 수도 있습니다. 새 임시 대화 하나가 목록 맨 위에 뜹니다. 기존 Codex 세션은 원래 연결을 유지합니다.

- **새 요청**이나 **계획부터 검토**로 시작합니다. 작업 중에는 **현재 작업에 보완**하거나 **지금 일 다음에 하기**로 예약할 수 있습니다. 예약은 한 건까지 가능하고 취소할 수 있습니다. 앞 작업이 성공해야 시작됩니다.
- Codex 질문은 보기 버튼을 누르면 즉시 답합니다. 직접 입력을 받는 질문에는 글로 답할 수 있습니다. 명령 승인은 한 번이 기본입니다. 일부 단순 조회만 **반복 허용 범위 보기**에서 같은 턴·폴더·명령에 한해 첫 승인 포함 최대 3회, 15분까지 허용할 수 있습니다. 언제든 철회할 수 있습니다. 요청이 2분 안에 처리되지 않으면 명령을 거부하거나 질문 연결을 닫습니다.
- 이 화면은 실행한 터미널에서 `Ctrl+C`로 종료합니다. 임시 대화·예약·반복 허용은 프로세스 안에서만 유지됩니다. 실행한 작업이 파일에 남긴 변경은 유지됩니다.

## 문서

| 주제 | 문서 |
|---|---|
| 아키텍처 — C4 컨텍스트·컨테이너·컴포넌트, 주요 흐름, Python 과 Rust | [docs/architecture.ko.md](docs/architecture.ko.md) |
| 기능 둘러보기 — top·status·clean·report 화면 | [docs/tour.ko.md](docs/tour.ko.md) |
| 설치와 설정 — setup·update·uninstall, 필수·선택 항목, Rust 빌드, 운영체제 | [docs/install.ko.md](docs/install.ko.md) |
| 채널과 dispatcher — Telegram, Slack(app·relay), dispatcher 설정, 원격 답변 | [docs/channels.ko.md](docs/channels.ko.md) |
| agentnet — 체인으로 다른 사람의 stoner 에 닿는 방식과 쓰는 법 | [docs/agentnet.ko.md](docs/agentnet.ko.md) |
| 보안 — 신뢰 경계, guard, 원격 답변 확인 절차, 비밀값, 업데이트 안전 | [docs/security.ko.md](docs/security.ko.md) |
| 규격 — message·ingress·relay·remote answer·watchdog·account·stale·agentnet | [docs/spec/](docs/spec/) |
| 기여하기 — 브랜치·커밋 메시지·테스트·PR | [CONTRIBUTING.ko.md](CONTRIBUTING.ko.md) |
| 변경 기록 | [CHANGELOG.ko.md](CHANGELOG.ko.md) |

## 이름 유래

John Williams 의 소설 『Stoner』(1965)에서 따온 이름. 대마초 상습자를 뜻하는 영어 속어와는 관계없음.

- 소설은 미주리 농가 출신 William Stoner 가 평생 대학에서 영문학을 가르치며 사는 이야기
- 주인공은 주목받지 못하고 불행한 일도 많이 겪지만, 맡은 일을 끝까지 묵묵히 해냄. 소설가 John McGahern 은 재출간본 서문에서 이 책을 "a novel about work" 라고 평함
- 이 도구도 앞에 드러나지 않고 상태와 이력을 꾸준히 남겨서, 모든 작업이 기댈 수 있는 기록이 되는 것을 목표로 함

## 라이선스

Apache-2.0 — [LICENSE](LICENSE)
