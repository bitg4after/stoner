# stoner 아키텍처 (C4)

[English](architecture.md) · **한국어**

stoner 를 [C4 모델](https://c4model.com/)로 설명함: 시스템 컨텍스트, 컨테이너, 컴포넌트, 그리고 코드 수준 메모 몇 가지. 그림 하나는 질문 하나에만 답하고 상자는 아홉 개 안팎으로 둠. 나머지는 그림 밑 표에 있어 글만 읽어도 됨. 그림은 GitHub 가 그려 주는 Mermaid flowchart·sequence 이고 색은 C4 관례를 따름: 짙은 파랑은 사람, 파랑은 stoner 와 그 부품, 회색은 바깥 시스템. 그림 원본은 [docs/diagrams/](diagrams/) 에 한 벌만 있고, 이 문서와 README 에는 `scripts/sync_diagrams.py` 가 복사해 넣음 (원본을 고친 뒤 실행).

근거: `src/stoner`·`native/`·`scanner/`·`contracts/agentnet/` 의 코드와 [docs/spec](spec/) 규격. 이 문서와 규격이 다르면 규격과 코드가 맞음.

## 1. 시스템 컨텍스트

누가 stoner 를 쓰고, stoner 가 무엇과 이야기하는가. 여기서 stoner 는 상자 하나이고, 그 안은 다음 그림에서 봄.

<!-- diagram:context -->
```mermaid
flowchart LR
  dev["개발자<br/>[사람]"]:::person
  agents["코딩 에이전트<br/>Claude Code · Codex"]:::ext
  stoner["<b>stoner</b><br/>에이전트 작업의 로컬 SSOT"]:::sys
  code["git · GitHub · Jira"]:::ext
  chat["Telegram · Slack"]:::ext
  term["터미널 도구<br/>cmux · herdr · tmux …"]:::ext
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
<!-- /diagram -->

| 요소 | stoner 와의 관계 |
|---|---|
| 개발자 | 유일한 사용자. 현황을 보고, 채널 알림을 받고, 지우거나 돈이 드는 일은 직접 승인 |
| 코딩 에이전트 | hook 으로 stoner 에 기록을 남기고, MCP 도구·스킬로 stoner 를 쓰고, stoner 로부터 메시지를 받음 |
| git·GitHub·Jira | 코드·PR·티켓의 원천. stoner 는 상태를 복사해 올 뿐 PR·티켓을 바꾸지 않음 |
| Telegram / Slack | 터미널 앞에 없을 때 stoner 에 닿는 선택 수단 |
| 터미널 도구 | dispatcher·작업 세션을 열고, pane 으로 이동하거나 입력할 때 씀 |
| EVM 체인 | 선택 기능 agentnet 의 주소록·우체국 |
| 다른 사람 | Slack relay 나 agentnet 으로만, 그리고 사용자가 승인한 뒤에만 닿음 (그림에 없음) |
| macOS 서비스 | launchd 가 sync·listen·watchdog·정기 보고서를 돌리고, 키체인이 채널 토큰과 agentnet 키를 보관 (그림에 없음) |

## 2. 컨테이너

따로 실행되거나 따로 배포되는 단위. 그림이 답하는 질문은 "이 PC 에서 무엇이 돌고, 서로 어디서 만나나" — 전부 SQLite 파일 하나에서 만남. 경계 안은 내 OS 사용자로 돔. 그림에서 뺀 것은 표에 있음: 대기자는 hook 과, watchdog 은 listen 과 한 상자로 그렸고, 스캐너·검색 색인·Slack relay·agentnet 컨트랙트는 그리지 않음.

<!-- diagram:containers -->
```mermaid
flowchart LR
  agents["에이전트 세션<br/>Claude Code · Codex"]:::ext
  subgraph local["이 PC · ~/.stoner"]
    hook["hook + 대기자<br/>Rust, 안 되면 Python"]:::box
    mcp["MCP 서버<br/>세션마다 하나"]:::box
    cli["CLI · TUI<br/>stoner …"]:::box
    db[("stoner.db<br/>SQLite SSOT")]:::sys
    sync["sync<br/>launchd · 10분"]:::box
    listen["listen + watchdog<br/>launchd"]:::box
  end
  code["git · GitHub · Jira"]:::ext
  chat["Telegram · Slack"]:::ext

  agents <-->|"이벤트 · 깨우기"| hook --> db
  agents -->|도구| mcp --> db
  cli --> db
  code -->|상태| sync --> db
  chat <--> listen <--> db
  classDef person fill:#08427b,stroke:#052e56,color:#fff
  classDef sys fill:#1168bd,stroke:#0b4884,color:#fff
  classDef ext fill:#8a8a8a,stroke:#6b6b6b,color:#fff
  classDef box fill:#438dd5,stroke:#2e6295,color:#fff
  style local fill:#f4f8fc,stroke:#438dd5,stroke-dasharray:5 5
```
<!-- /diagram -->

| 컨테이너 | 형태 | 띄우는 주체 | 메모 |
|---|---|---|---|
| hook | 에이전트 이벤트마다 짧은 프로세스 | 에이전트 설정 (`~/.claude/settings.json`, `~/.codex/hooks.json`) | `[ -x stoner-hook ] && exec stoner-hook … \|\| exec stoner hook …`. 항상 exit 0 |
| 깨우기 대기자 | 쉬는 Claude 세션마다 하나 | Claude Stop hook (`asyncRewake`) | 쉬는 Claude 세션을 깨우는 유일한 수단. 상한 7일 |
| MCP 서버 | 에이전트 세션마다 하나 | 에이전트 MCP 등록 | Rust 가 inbox·ack·memo·send 빠른 경로를 맡고 나머지는 Python 에 넘김 |
| CLI·TUI | 필요할 때 | 사용자, 에이전트, 스킬 | `top` 은 몇 초마다 DB 를 다시 읽음 |
| search.db | 파일 | `stoner search` | stoner.db 옆의 대화 검색 색인. 캐시라 지워도 다시 만듦 (`search_index.py`) |
| 주기 sync | 600초마다 | launchd (macOS) | hook 이 읽는 "업데이트 있음" 결과도 여기서 씀 |
| 스캐너 | sync·status·top 때 | Python `git_scan` | 없거나 옛 소스로 빌드된 것(지문 다름)이면 건너뜀 |
| listen | 상시, launchd 가 다시 띄움 | `stoner install-listen`, `channel link` | 3초 주기 관리 루프 |
| failover 감시 | 60초마다 | launchd | DB 리스를 잡은 하나만 판정 |
| stoner.db | 파일 | — | `~/.stoner/data/stoner.db` (`STONER_DB` 로 바꿈). 스키마 버전은 스키마의 CRC, 다르면 Rust 가 Python 에 넘김 |
| Slack relay | 서버 | 관리자 | 연결한 PC 와 같은 신뢰 수준으로 운영해야 함 ([relay v1](spec/relay-v1.md)) |
| agentnet 컨트랙트 | 체인 | 네트워크마다 한 번 배포 | 주소는 `scripts/agentnet/<network>.json` |

## 3. 컴포넌트

### 3.1 Python 패키지 (`src/stoner`)

그림은 두지 않음: 거의 모든 모듈이 `store` 와 DB 하고만 이야기해서, 상자·화살표 그림이 이 표보다 더 알려 주는 게 없음.

| 컴포넌트 | 모듈 | 주요 테이블 | 규격 |
|---|---|---|---|
| store | `store.py` | 스키마, 마이그레이션, 설정 | — |
| 기록 | `hook.py`, `agents.py`, `titles.py`, `importer.py` | `agent_session`, `session_worktree`, `session_pr` | — |
| 스냅샷·sync | `snapshot.py`, `sync.py`, `git_scan.py`, `scanner.py`, `tickets.py`, `prod.py` | `worktree`, `work_unit`, `pull_request`, `event_log`, `ticket_check` | — |
| 우편함 | `mailbox.py`, `adapters.py`, `trail.py`, `query.py` | `message`, `delivery`, `message_attachment` | [message v1](spec/message-v1.md) |
| 메모 | `memo.py` | `memo` | — |
| ingress | `ingress.py`, `channels/`, `direct.py`, `external.py`, `peer.py` | `inbound`, `outbound`, `channel_cursor`, `channel_link`, `session_role`, `spawned_session`, `spawned_work`, `button_post` | [ingress v1](spec/ingress-v1.md), [relay v1](spec/relay-v1.md) |
| 원격 답변 | `remote.py` | `remote_ask` | [remote-answer v1](spec/remote-answer-v1.md) |
| guard | `guard.py`, `shellscan.py` | `message_guard`, `session_guard`, `guard_pending` (배달·보내기 때 트리거가 채움) | [relay v1](spec/relay-v1.md#받은-세션-제한) |
| 감시 | `watchdog.py`, `failover.py`, `account.py`, `stale.py` | `watchdog`, `account_issue` | [watchdog v1](spec/watchdog-v1.md), [account v1](spec/account-v1.md), [stale v1](spec/stale-v1.md) |
| agentnet | `agentnet/` | `inbound`·`outbound` 을 채널 `net` 으로 씀 | [agentnet v0](spec/agentnet-v0-draft.md) |
| 화면 | `report.py`, `top.py`, `digest.py`, `worklog.py`, `search.py`, `search_index.py` | 읽기만 | — |
| 정리 | `gc.py`, `gcjudge.py` | 스냅샷 판정을 씀 | — |
| 설치·수명 | `setup.py`, `install.py`, `hooks_install.py`, `lifecycle.py`, `updates.py` | — | — |
| 공용 정의 | `shared/*.json` | 문구와 MCP 도구 스키마, Rust 에도 내장 | — |

### 3.2 Rust crate

Rust 바이너리와 Python 이 일을 나누는 방식: 자주 도는 경로만 Rust 가 맡고 나머지는 Python 에 넘김 ([6절](#6-코드-수준-메모) 참고).

<!-- diagram:rust -->
```mermaid
flowchart LR
  subgraph native["native/ · Rust"]
    bins["stoner-hook<br/>stoner-wait<br/>stoner-mcp"]:::box
    lib["공용 lib<br/>db · 우편함 · 문구"]:::box
  end
  py["Python stoner<br/>정본"]:::sys
  scan["stoner-scan<br/>Rust · libgit2"]:::box
  db[("stoner.db")]:::sys

  bins --> lib -->|rusqlite| db
  lib -.->|"넘김<br/>python -I"| py
  py --> db
  py -->|"실행, JSON 읽기"| scan
  classDef person fill:#08427b,stroke:#052e56,color:#fff
  classDef sys fill:#1168bd,stroke:#0b4884,color:#fff
  classDef ext fill:#8a8a8a,stroke:#6b6b6b,color:#fff
  classDef box fill:#438dd5,stroke:#2e6295,color:#fff
  style native fill:#f4f8fc,stroke:#438dd5,stroke-dasharray:5 5
```
<!-- /diagram -->

## 4. 주요 흐름

### 4.1 다른 세션에 메시지 보내기

<!-- diagram:flow-message -->
```mermaid
sequenceDiagram
  participant A as 세션 A
  participant DB as stoner.db
  participant W as stoner-wait
  participant B as 세션 B (쉬는 중)
  A->>DB: send --to ticket:ABC-1 (handoff)
  W->>DB: 우편함 확인
  W-->>B: exit 2 → 메시지를 들고 깨어남
  B->>DB: ack accepted … completed
  B->>DB: send --reply
```
<!-- /diagram -->

- 받는 세션은 hook 기록(`session_worktree`)으로 정함. 그래서 `ticket:ABC-1` 은 그 티켓에서 일한 세션에 닿음
- 일하는 중인 세션은 대기자가 필요 없음: 다음 hook 이 메시지를 컨텍스트로 넣어 줌
- herdr 안의 Codex 등은 대기자 대신 쉬는 pane 에 고정 문구 알림을 입력함. 아무도 가져가지 않으면 listen 안의 `watchdog` 이 두 번 깨워 보고 채널에 알림 ([watchdog v1](spec/watchdog-v1.md)).

### 4.2 Telegram·Slack 으로 온 요청

<!-- diagram:flow-request -->
```mermaid
sequenceDiagram
  participant U as 사용자
  participant L as listen
  participant D as dispatcher
  participant S as 작업 세션
  U->>L: 메시지
  L-->>U: 👀
  L->>D: role:dispatcher 로 (없으면 띄움)
  D->>S: handoff --to new
  S->>D: 답장
  D->>L: 요청에 답장
  L-->>U: 같은 스레드로 답, 👍
```
<!-- /diagram -->

화살표는 전부 stoner.db 를 거침 (요청은 `inbound`, 답은 `outbound` 로 남음). 살아 있는 dispatcher 가 없으면 listen 이 `dispatcher_cwd` 에서 `dispatcher_command` 로 띄움. dispatcher 의 handoff 에는 사용자 원문이 붙고, 새 작업 세션은 같은 터미널 도구로 열림. 규격: [ingress v1](spec/ingress-v1.md).

### 4.3 dispatcher 교체 (failover)

`stoner watchdog`(launchd, 1분마다)은 DB 리스를 잡은 뒤 세 신호를 봄: 확인 창이 너무 오래 열림, 사용자 요청이 밀렸는데 dispatcher 프로세스 없음, 사용자 요청에 ack·상태·답장이 너무 오래 없음. 채널에 [교체]·[그대로 기다림] 버튼으로 알리고, 누르거나(또는 직접 켠 유예 시간이 지나야) 교체함. 교체는 새 dispatcher 를 띄워 역할과 밀린 요청을 옮기고, 옛 세션은 끄지 않고 역할만 뗌. 감시가 오래 못 돌았으면 맥이 잤다고 보고 판정을 미룸. 자세한 건 `src/stoner/failover.py` 모듈 설명.

### 4.4 권한 확인 원격 답변

<!-- diagram:flow-remote-answer -->
```mermaid
sequenceDiagram
  participant C as Claude 세션
  participant L as listen
  participant U as 사용자
  C->>L: 권한 확인 창 (hook 이 기록)
  L->>U: 확인 내용 + [허용] [거부]
  U->>L: 누름
  L->>C: pane 에 키 입력
```
<!-- /diagram -->

- `PermissionRequest` hook 이 확인 창을 기록(`remote_ask`)하고, 몇 초 뒤에도 열려 있으면 `Notification` hook 이 줄에 올림
- dispatcher 가 살아 있으면 요약은 dispatcher 가 쓰고 버튼은 stoner 가 붙임
- 자리 비움 모드에서는 pane 에 입력하는 대신 기다리던 `PermissionRequest` hook 이 결정을 직접 돌려줌

규격: [remote-answer v1](spec/remote-answer-v1.md).

## 5. Python 과 Rust

stoner 는 Python 패키지(`src/stoner`, Python 3.12+, 표준 라이브러리만. agentnet 만 선택 의존성)이고, 옆에 Rust crate 두 개와 agentnet 용 Solidity 컨트랙트가 있음.

| 코드 | 언어 | 결과물 | 역할 |
|---|---|---|---|
| `src/stoner/` | Python | `stoner` 명령 | 전부. 동작의 정본 |
| `scanner/` | Rust (`git2`/libgit2, `rayon`) | `stoner-scan` | `sync`·`status`·`top` 의 worktree 스캔 |
| `native/` | Rust (SQLite 를 묶은 `rusqlite`, `serde_json`) | `stoner-hook`·`stoner-wait`·`stoner-mcp` | hook·Claude 깨우기 대기자·MCP 서버의 자주 도는 경로 |
| `contracts/agentnet/` | Solidity (Foundry) | 체인 컨트랙트 | agentnet AgentRegistry·Mailbox |

Rust 는 전부 선택. Rust 가 있으면 `stoner setup` 이 빌드하고(없으면 설치를 제안), 없거나 빌드·호출이 실패하면 같은 결과의 Python 경로가 돎. 문구·MCP 도구 정의는 `src/stoner/shared/*.json` 하나를 같이 쓰고, `tests/test_native_compare.py` 가 Rust 와 Python 의 응답·출력·DB 변화가 같은지 확인함.

**Rust 를 쓴 이유**

두 crate 모두 라이브러리를 프로세스 안에서 직접 써야 하는 곳임 — 스캐너는 libgit2(`git2`), hook·대기자·MCP 는 SQLite(`rusqlite`, 묶음 빌드). Rust 는 둘 다 바인딩이 성숙했고, 런타임 없는 작은 단일 바이너리로 나와서 세션마다 떠 있어도 메모리가 5MB 안팎임.

- **스캐너:** 스캔 한 번에 `git` 프로세스를 수백 개 띄우던 것을 `stoner-scan` 이 libgit2 와 스레드로 한 프로세스에서 읽음. 없으면 스캔이 약 1.5배 느림
- **hook·대기자·MCP:** 모든 에이전트 세션에서 상시 떠 있거나 자주 도는 세 가지 — hook 은 도구 호출마다, 대기자는 쉬는 Claude 세션마다 최대 7일, MCP 서버는 세션마다 하나씩 뜸. 그래서 자주 도는 경로만 Rust 로 같은 결과를 내고 나머지는 Python 에 넘김. 측정값 (Apple M4 Pro, 중앙값):

| | Python | Rust |
|---|---|---|
| 도구 호출당 hook (시간 · CPU) | 31.8ms · 20.6ms | 11.5ms · 4.9ms |
| MCP 시작 · 대기 메모리 | 51ms · 30.8MB | 4.9ms · 5.2MB |
| 대기자 대기 메모리 | 24.6MB | 4.7MB |

빌드·동작 상세는 설치 문서의 [Rust 스캐너](install.ko.md#rust-스캐너)·[Rust hook·MCP](install.ko.md#rust-hookmcp).

## 6. 코드 수준 메모

- **Python 정본, Rust 빠른 경로.** Rust 처리 함수는 `Result<_, Delegate>` 를 돌려주고, `Delegate`(DB 없음·스키마 버전 다름·예상 밖 입력·오류 경로)면 같은 venv 의 Python 이 같은 요청을 처리함 (`native/src/python.rs`: 바이너리 옆의 `python` 을 `-I` 로 실행해 `PYTHONPATH` 의 다른 stoner 가 끼어들지 않게). `tests/test_native_compare.py` 가 둘을 돌려 응답·출력·DB 변화를 비교
- **스키마 버전.** `store.SCHEMA_VERSION` 은 스키마 글과 마이그레이션의 CRC. Python 이 Rust 빌드에 넘기고(`STONER_SCHEMA_VERSION`), DB 와 다르면 Rust 가 넘김. Python 이 마이그레이션하면 다음 요청부터 다시 Rust 가 맡음
- **문구·도구 정의는 한 곳.** `src/stoner/shared/strings.json`·`mcp_tools.json` 을 Python 이 읽고 Rust 는 `include_str!` 로 넣음
- **트리거로 붙는 guard.** 메시지에 "남의 요청" 표시(`message_guard`)를 하면 SQLite 트리거가 그 메시지를 배달받은 세션(`session_guard`)과 그 세션이 보내는 메시지에 표시를 옮김. 발신자 값을 바꿔도 표시가 떨어지지 않음
- **hook 은 막지 않음.** `hook.py` 는 어떤 오류에도 exit 0, 출력은 주입 JSON 뿐 (`PreToolUse` 에서는 guard 판정)
