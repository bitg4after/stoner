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

Linux나 Git checkout 설치: [다른 설치 방법](#다른-설치-방법).

## 작업 하나의 처음과 끝

가짜 티켓 `DEMO-42`가 "누가 맡았나"에서 "끝남"까지 가는 흐름:

```bash
# 1. status: DEMO-42를 어느 세션·worktree가 맡았는지, PR 상태는 어떤지
stoner status DEMO-42

# 2. handoff: 그 티켓에서 일하는 세션에 작업 넘기기
stoner send "로그인 타임아웃 고치고 초안 PR 열기" --to ticket:DEMO-42 --kind handoff

# 3. 따라가기: 배달·확인·완료·답장
stoner log --msg <id>
```

비슷해 보이지만 뜻이 다른 세 가지:

| 보이는 것 | 뜻 |
|---|---|
| handoff **확인됨** (`accepted`) | 받는 세션이 일을 맡았습니다. 아직 작업이 끝난 것은 아닙니다 |
| PR **열림** | 리뷰할 코드가 있습니다. 머지되지 않았고 작업이 끝난 것도 아닙니다 |
| handoff **완료** (`completed`) | 받는 세션이 작업을 마쳤다고 알리고 결과를 답했습니다 (못 했으면 `failed`, 안 맡으면 `declined`) |

**4. 휴대폰에서 결정.** Claude Code 세션이 권한 확인 창이나 질문에서 멈추면 그 내용이 버튼과 함께 Telegram이나 Slack으로 오고, 누른 버튼이 답이 됩니다. Codex 작업 세션은 상태 알림을 보내고, 답은 Codex 자체 확인 창에서 합니다. 채널을 설정하고 `stoner listen`을 켜 두어야 합니다: [채널과 dispatcher](docs/channels.ko.md).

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
| **우편함** | 세션 사이 메시지: `event`, `handoff`(`submitted → accepted → working → completed`), `reply`. 받는 곳은 세션·티켓·worktree·에이전트·역할·채널. 다음 hook 때 주입하거나, 쉬는 세션을 깨워 전달 (Claude 는 `stoner-wait`, 그 밖은 herdr. `wake_terminal`(기본 켜짐)으로 cmux 탭·herdr pane·Orca 터미널에 고정 알림 문구 입력, 끄려면 `stoner config set wake_terminal off`) | `mailbox.py`, `adapters.py`, [message v1](docs/spec/message-v1.md) |
| **메모** | 나중에 할 일·기억할 것. 사용자·세션·채널이 남김. 종류 `pending`·`done`·`approved`, 열린 메모가 붙은 worktree 는 정리하지 않음 | `memo.py` |
| **채널과 dispatcher** | `stoner listen` 이 Telegram·Slack 을 우편함에 연결. 보낸 말은 *dispatcher* 세션(`role:dispatcher`)이 받아 직접 답하거나, 새 작업 세션을 띄워 넘김(`--to new`). 결과는 같은 스레드로 돌아옴 | `ingress.py`, `channels/`, [ingress v1](docs/spec/ingress-v1.md) |
| **원격 답변** | 세션이 권한 확인 창·질문에서 멈추면 채널로 버튼과 함께 보내고, 사용자가 누른 대로 답함 | `remote.py`, [remote-answer v1](docs/spec/remote-answer-v1.md) |
| **guard** | 다른 사람(다른 사용자·Slack relay·agentnet)이 쓴 요청을 받은 세션은 도구 사용이 제한됨: 비밀값 읽기 차단, 외부로 내보내기·되돌리기 어려운 일은 사용자 확인 | `guard.py`, `shellscan.py` |
| **감시** | `watchdog`(listen 안)은 메시지를 못 가져가는 세션을 깨워 보고 이유를 알림. `stoner watchdog`(launchd 1분마다, listen 과 별개)은 멈춘 dispatcher 를 감지해 교체를 제안. `account` 는 Claude 로그인 만료·사용 한도로 세션이 멈추면 알림 | `watchdog.py`, `failover.py`, `account.py` |
| **agentnet** (선택) | 다른 사람의 stoner 로 블록체인(주소록 + 우체국)을 거쳐 메시지 보내기. 서명·암호화, 양쪽 모두 사람이 승인 | `agentnet/`, `contracts/agentnet/`, [agentnet v0](docs/spec/agentnet-v0-draft.md) |
| **보기** | `status`·`top`(TUI)은 DB 만 읽어 바로 답함. `report` 는 하루·한 주 정리, `clean` 은 끝난 worktree 정리, `search` 는 지난 대화 찾기 | `report.py`, `top.py`, `digest.py`, `gc.py`, `search.py` |

### 원칙

- **로컬.** 데이터는 이 PC 의 `~/.stoner/data` 에만. 가입할 stoner 서비스는 없음. 서버는 팀 관리자가 띄우는 선택 기능 Slack relay 하나뿐
- **기록할 뿐 결정하지 않음.** stoner 는 기록·전달·상기만 함. 일은 에이전트와 사람이 하고, stoner 가 에이전트 세션을 띄우는 건 사용자가 그렇게 설정했을 때뿐 (dispatcher, `--to new`, report 요약)
- **에이전트를 막지 않음.** hook 이 실패해도 exit 0 과 `hook-errors.log` 만 남김. 바이너리가 없으면 Python 으로 동작
- **메시지는 지시가 아니라 정보.** 받은 메시지는 보낸 쪽과 함께 보임. 메시지 때문에 삭제·push·merge 하려면 사용자 확인. 사용자 요청으로 치는 것은 사용자 본인의 채널 메시지(`from external:<채널>`)와 dispatcher 가 사용자 원문을 달아 넘긴 handoff 뿐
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
| 계속 띄워 두고 보기 | `stoner top` — 할 일(요청 할 일표, 처음 열림)·세션·작업·이벤트·메시지·메모·설정 탭 |
| PR·Jira 상태 최신으로 맞추기 | `stoner sync` (주기 sync 를 켜 두면 10분마다 자동) |
| 이번 주·오늘 한 일 | `stoner report weekly` / `daily` (`--summarize` 요약 문장, `--open` 브라우저로, `--slack` Slack 으로) |
| 끝난 worktree 정리 | `stoner clean` (미리보기) → `stoner clean --apply` (`--ai` 면 AI 의견까지) |
| 메모 남기기·보기 | `stoner memo "배포 후 lag 확인"` / `stoner memo` / `stoner memo --show <ID>` (한 건 전체) (`--kind pending\|done\|approved`, `--by-kind` 로 종류별 보기. approved 는 `--source <24시간 안의 사용자 채널 메시지 ID> --until <최대 14일>` 필수. 열린 approved·pending 메모가 붙은 worktree 는 `stoner clean` 이 자동정리하지 않음) |
| 지난 대화 세션 찾기 | `stoner search 로그인 리팩터링` (세션 제목 + 사용자가 쓴 말 + 에이전트 답변, 다시 여는 명령까지) |
| 다른 세션에 메시지·작업 넘기기 | `stoner send "리뷰 부탁" --to ticket:ABC-123 [--kind handoff]` / `stoner inbox` |
| 보낸 메시지가 어디까지 갔는지 | `stoner log --msg <id>` (배달·확인·깨우기 시도·답장) / `stoner log --delivery` / agentnet 은 `stoner net status <id>` |
| 세션을 Orca 로 옮기기 | `stoner move --to orca <ID>` (`--dry-run` 으로 먼저 확인. 입력 대기 중인 세션만 — 옛 프로세스를 끝내고 Orca 터미널에서 대화를 이어 연 뒤 옛 탭을 닫음) |
| 레포별 운영 브랜치 확인 | `stoner prod-branch` (↑↓ 레포 · ←→ 값 · `i` 브랜치 이름 입력) |

`stoner top`의 메시지 탭은 전달 상태를 먼저 표시하고, 제목이 없으면 본문의 첫 내용 줄을 보여 줍니다. 이벤트 탭에서 `f`로 최근 이벤트 전체, 작업 변경, 시스템 이벤트를 바꿔 봅니다. Enter로 상세를 열고 연결된 작업 줄에서 Enter를 누르면 작업 상세로 이동합니다. 메모 탭에서 `f`로 열림, 완료, 전체를 바꿔 보고 `/`로 현재 보기의 메모 본문을 검색합니다. 빈 검색어로 Enter를 누르면 검색이 해제되고, Esc는 입력을 취소합니다. 승인 메모 상세에서 근거와 만료 시각을 볼 수 있습니다.

에이전트에게는 "지금 뭐 하고 있지", "메모해 둬", "주간 report 만들어 줘" 처럼 말하면 됨 (스킬·MCP 도구가 위 명령을 대신 씀).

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
