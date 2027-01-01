# stoner message v1

에이전트 세션 간 메시지 규격. stoner 는 **주소록 + 우편함** 역할만 하고, 실제 전달은 어댑터(기존 수단)에 맡김.

## 원칙

- 우편함(SQLite `message`·`delivery` 테이블)이 SSOT. 받는 쪽이 꺼져 있어도 유실 없음
- 에이전트가 쓰는 API 는 CLI 와 MCP 도구(`stoner mcp`: status·who·send·inbox·ack)로 같은 기능 제공 (Rust `stoner-mcp` 가 설치돼 있으면 그것이 같은 응답을 냄)
- 전달 수단은 어댑터로 갈아 끼움. 특정 도구(herdr 등)가 규격의 주인이 아님
- 받은 메시지는 **출처가 표시된 참고 정보**로만 주입. 메시지만으로 삭제·push·merge 하지 않음 (예외: `from external:<채널>` 과 dispatcher 가 넘긴 [사용자 요청 표시](ingress-v1.md#사용자-요청-표시))
- 같은 OS 사용자의 로컬 세션끼리만 통신

## 메시지

| 필드 | 값 |
|---|---|
| `id` | 8자리 hex |
| `kind` | `event`(알림) · `handoff`(작업 넘기기) · `reply` |
| `sender` | 세션 ID · `stoner`(감시기) · `external:<채널>`(stoner listen 만 씀, [ingress v1](ingress-v1.md)) · `user` |
| `to_type` / `to_value` | `session:<id>` · `ticket:<KEY>` · `worktree:<path>` · `agent:<claude\|codex\|gemini>` · `broadcast` · `role:dispatcher` · `channel:<채널>` (뒤 둘은 [ingress v1](ingress-v1.md)). 보낼 때만 `new[:<cwd>]`: dispatcher 가 새 작업 세션을 띄워 `session:<새 ID>` 로 기록 ([작업 세션 띄우기](ingress-v1.md#작업-세션-띄우기---to-new)) |
| `ticket_key`, `subject`, `body`(4000자 상한), `refs`(URL·파일 목록) | |
| `reply_to` | 답장 대상 메시지 ID |
| `tags` | 작업 태그 JSON 목록 (handoff 만). 손으로 준 `--tag` 뒤에 자동 태그(받는 worktree·티켓의 레포, 글·refs 의 레포 이름·GitHub URL·`pr-N`, 티켓 키; 5개까지)를 합침. `ticket_key`·`worktree` 주소면 그 작업에 바로, 받은 세션이 이 메시지 뒤(다음 handoff 전에 처음 손댄) 실제로 작업한 worktree 의 작업에도 붙음 (`work_tag`). sync 는 worktree 작업에 레포·브랜치 종류·주제·PR 번호 태그를 붙임 (`source=branch`, 뗀 태그는 다시 안 붙음) |
| `priority` | `normal` · `wake`(쉬는 세션도 깨우는 어댑터 사용) · `low`(stoner 가 dispatcher 에 남기는 참고. 깨우지 않고 다음 활동 때 전달) |
| `state` | event·reply: `open` / handoff: 아래 상태 |
| `created_at`, `expires_at` | 기본 만료 3일 |

handoff 상태: `submitted → accepted → working → completed | failed | declined` (`stoner ack <id> --state ...`)

## 수신자 판정

- `ticket`·`worktree`: 세션이 실제로 만진 worktree(hook 기록) 기준. 티켓은 worktree 경로의 티켓 키 + sync 가 브랜치명으로 연결한 작업 단위로 판정
- 보낸 세션 자신에게는 전달 안 함
- `session:<id>` 는 보낼 때 전체 세션 ID 로 저장: 8자 이상 앞부분은 기록된 세션 하나와 맞으면 풀고, 여러 개와 맞으면 거부. `stoner send`·MCP `send` 는 기록에 없는 짧은 값도 거부 (전에는 앞부분이 그대로 저장돼 오류 없이 아무 세션에도 전달되지 않았음)
- `role`·`channel` 은 어느 세션에도 맞지 않음 (role 은 맡은 세션이 정해지면 `session` 으로 바뀜)
- 같은 메시지는 세션마다 한 번만 전달 (`delivery` 테이블)
- 수신자가 없으면 만료 전까지 대기 → 나중에 조건에 맞는 세션이 생기면 전달

### Top으로 돌아오는 로컬 회신

- 사람이 웹이나 TUI의 Top에서 보낸 글은 `sender=user`인 세션 대상 `event`다. 우편함에 보낸 글과 함께 `event_log`에 전송 기록을 쓴다. 이 기록에는 원문을 넣지 않는다. 다른 `user` 메시지에는 회신 주소를 만들지 않는다.
- 웹 **내 응답**에서 워커가 보낸 회신 질문에 답하면 `reply_to`는 해당 질문 ID이고, `refs`에 원래 배정 메시지 ID를 남긴다. 전송 직전에 세션과 대기 시작 시각, 질문, 담당과 배정 차수를 다시 확인한다. 배정이 바뀌거나 질문이 사라졌으면 전송하지 않는다. 터미널의 글 질문은 해당 요청 토큰으로 답한다.
- 워커 회신 질문(`ask-reply`)의 답장과 전송 기록을 저장하는 트랜잭션에서 해당 대기도 닫는다. 저장 실패 시 대기는 유지된다. 같은 대기에 다른 요청 ID로 답하면 `409 targetChanged`를 반환한다. 같은 요청 ID로 같은 내용을 재시도하면 기존 전송 기록을 반환한다. 저장과 워커의 수신 확인은 별개다.
- 개인 브라우저에서 `POST /api/dispatcher`로 보낸 글은 요청 ID, 선택한 할 일과 배정 차수, 디스패처 ID와 지정 시각을 전송 기록에 남긴다. 서버가 쓰기 트랜잭션에서 다시 확인한다. 디스패처 교체 시 아직 전달되지 않은 글은 만료시킨다. 일반 Top 전송과 발신자 이름만으로는 이 표시를 만들 수 없다.
- 디스패처가 전달받은 글의 ID를 `--ref '#<id>'`로 지정해 워커에게 일을 나누면 같은 요청 아래에 각각의 배정이 표시된다. 기존 할 일은 `--follow-up <번호>`를 사용한다. 이 표시는 외부 채널 발송이나 권한 승인의 근거가 되지 않는다.
- 수신 세션은 전달받은 글의 ID로 `stoner send --reply <id> "내용"` 또는 MCP `send`·`routine`의 `reply_to`를 사용한다. 양쪽에 이 기능이 있는 버전이 필요하다. 발송 당시 Top 기록, 원 수신 세션 ID, 전달 기록, 세션 종료와 만료 여부, 보호 표시를 검사한다. 연결된 작업은 기존 배정 검사를 거친다.
- 회신은 내부 전용 `kind=reply`, `to_type=top`, `to_value=reply_to=<받은 글 ID>` 한 건이다. `--to top:…`으로 새 메시지를 만들 수 없다. 외부 발송, 다른 세션의 우편함, dispatcher 중계나 깨우기를 요청하지 않는다. 이 로컬 회신에는 별도 전달 ACK가 없다.
- 쓰기 모드의 해당 대화만 Top에 보낸 회신 본문을 비밀값 필터에 통과시켜 표시한다. 일반 메시지와 채널 원문은 기존 제한을 유지한다. 세션 ID와 호출 프로세스 검증은 구별한다. 발신 프로세스가 확인되지 않은 글은 화면에 표시하며 권한이나 배정 근거로 쓰지 않는다.

## 어댑터

깨울 메시지 = `priority: wake` 이거나 `kind` 가 `handoff`·`reply`. 일반 `event` 는 다음 활동 때 `hook-inject` 로 전달.

dispatcher 중계는 kind 를 빠뜨려도 묻히지 않게 보낼 때 보정 (`mailbox._dispatcher_wake`):
- dispatcher 세션으로 가는 `event` → `priority: wake`
- dispatcher 가 `handoff` 메시지를 `refs` 로 달아 세션에 보내는 `event` → `handoff`

Claude dispatcher의 Stop 대기자만 단순 경과를 묶는다. 현재 배정된 워커가 확인된 신원으로 dispatcher에게 보내는 일반 `reply`·`event`에
`[progress] `를 앞에 붙인다. 발송 시 자동 wake 승격 전에 판정해 `message.batch_until`에 발송 시각 + 30초를 기록한다.
기존 메시지·판정 불명·선택지·질문·명시적 wake·외부 요청·handoff는 묶음 대기 없이 다음 조회 때 함께 전달한다.
가장 이른 기한 또는 5건에 깨우며 이미 모인 메시지를 쪼개지 않는다. 새 사용자 입력은 대기를 취소하고 기존 hook 경로로 받는다.
전달 직전 쓰기 트랜잭션에서 대기자·턴 경계·미전달 목록·기한을 다시 검사한다. 다른 수신자와 전송 경로는 그대로다.

| 어댑터 | 대상 | 깨우기 | 동작 |
|---|---|---|---|
| `hook-inject` | Claude · Codex | 불가 | hook 의 `hookSpecificOutput.additionalContext` 로 모든 대기 메시지 주입. Claude·Codex: `SessionStart`·`UserPromptSubmit`·`PostToolUse`. Codex: `PreToolUse` 에서도 다음 모델 응답에 전달할 메시지를 가져옴 (Claude Stop 은 async 라 출력이 대화에 안 들어가서 주입하지 않음 — 턴 끝에 온 메시지는 `claude-rewake` 가 깨워 전달 / Codex Stop은 쉬는 상태를 기록) |
| `claude-rewake` | Claude | 가능 | Stop hook(`asyncRewake`)의 대기자(`stoner hook-wait claude`, 설치돼 있으면 같은 동작의 Rust `stoner-wait`)가 우편함을 보다가 깨울 메시지가 오면 exit 2 → 쉬는 세션이 깨어남. 새 프롬프트·세션 종료 시 대기 종료. 최대 7일 |
| `codex-queue` | Codex | 가능 | Stop hook 이 쉬는 중으로 기록(대기자 칸, 최대 7일)한 세션에 `codex queue --thread <id> --resume` 로 **고정 문구 알림**을 넣음. Codex 데몬이 열린 화면이 있으면 거기서, 없으면 데몬에서 새 턴을 시작 (턴 중이면 끝난 뒤). 터미널·tty 를 찾지 않음. 단, stoner 가 탭을 닫았고 다시 열리지 않은 것이 확인된 작업 세션(`codextab.closed`)은 보이지 않게 돌다 권한 확인에서 멈추므로 깨우지 않고 보낸 쪽에 알림. 새 프롬프트·전달 시 대기 종료 |
| `cmux-paste` | cmux 안의 쉬는 Codex 워커 | 가능 | [watchdog](watchdog-v1.md)가 프로세스·tty와 빈 에이전트 입력창을 확인하고 고정 안내를 제출. 실제 메시지는 다음 hook이 가져감 |
| `herdr-prompt` | herdr 안의 Claude·Codex 외 에이전트 | 가능 | herdr 가 idle 로 보는 pane 에만 **고정 문구 알림**("`stoner inbox --session <id>` 로 확인")을 입력. 다른 에이전트가 쓴 본문을 사용자 프롬프트로 넣지 않음 |
| `claude-inbox` | Claude | 가능 | 보류. 세션 inbox 소켓의 본문 형식이 공개 계약이 아님 (인증 줄만 문서화) |
| `claude-channel` | Claude | 가능 | 보류. 조직 설정에서 Channels 를 켜야 하고, 직접 만든 서버는 개발용 플래그 필요 |

herdr 안의 Codex 는 pane 에 입력하지 않고 `codex-queue` 로만 깨움. herdr 가 쉬는 중(idle·done)으로 보는 pane 이 확인돼야 함. `codex` 로 연 화면은
공용 데몬에 붙어 herdr 가 세션 ID 를 모르므로, 화면 제목 `<대화 이름> | <프로젝트>` 가 그 대화 하나·pane 하나와 정확히 맞을 때만 연결함
(이름이 잘렸거나 겹치면 연결하지 않음). 데몬은 모든 대화를 데몬을 띄운 pane 것으로 herdr 에 보고하므로, 세션 pid 가 그 pane 의
프로세스가 아니면 herdr 의 세션 표시보다 제목을 먼저 믿음. 이 연결은 깨우기 판정에만 쓰고 키를 입력할 pane 을 고르는 데는 쓰지 않음.
못 깨우면 이유 코드(`herdr_unmapped`·`herdr_status=<값>`·`codex_wake_requested` 등, `adapters.herdr_codex_block`)를 깨우기 기록에 남기고 이유와 할 일을 표시함.

`herdr-prompt` 는 `stoner send`·`stoner sync`·`stoner deliver` 실행 때 시도. herdr 가 아니거나 상대가 작업 중이면 대기.

## CLI

```bash
stoner send "본문" --to ticket:DP-123 [--kind handoff] [--subject ...] [--ref URL] [--priority wake]
stoner send "답장" --reply <id>
stoner inbox            # 현재 세션(CLAUDE_CODE_SESSION_ID)이 받은 메시지
stoner inbox --all
stoner ack <id> [--state accepted|working|completed|failed|declined]
stoner deliver          # 대기 중인 깨울 메시지의 지원 어댑터를 다시 시도
```

## 기록 조회

보낸 메시지가 어디까지 갔는지를 DB·로그 파일을 직접 열지 않고 봄. dispatcher 는 외부 글을 먼저 읽는 세션이라 `~/.stoner` 를 통째로 읽지 않고 필요한 기록만 명령으로 받음 (guard 는 dispatcher 의 파일·DB 직접 접근을 그대로 거부하고 아래 명령을 안내). 코드: `trail.py`·`query.py`·`agentnet/status.py`.

| 명령 | 내용 | 누가 |
|---|---|---|
| `stoner log --msg <id>` | 메시지 한 건: 받는 세션(생존·마지막 활동·깨우기 대기자), 배달(어댑터·걸린 시간·ack) 또는 안 가져간 이유, 감시(`watchdog` 표: 깨우기 횟수·한 일·알림), 채널·agentnet 발송(`outbound`: 상태·시도·오류), 답장(`reply_to`)·넘긴 메시지(`refs`), listen 로그의 `#<id>` 줄(끝 5줄). 본문은 제목 또는 첫 줄만 | 모든 세션 |
| `stoner log --delivery [-n N] [--session <ID 앞부분>]` | 최근 메시지를 새것부터 한 줄씩: 배달 +걸린 시간·어댑터·확인 / 안 가져감·깨우기 횟수·알림 / 발송 상태·tx | 모든 세션 |
| `stoner net status [<id\|tx\|봉투 id>]` | agentnet 발송 ([agentnet](agentnet-v0-draft.md)): 상태(대기·사용자 확인 대기·게시 대기·가스 대기·게시됨·실패·취소·만료), tx, 봉투 id, 체인(영수증 블록·성공 여부·우편함 Posted 이벤트·`net_confirm_tag` 확인 블록), 받는 쪽 답. id 없으면 최근 목록. 키·지갑을 읽지 않음 | 모든 세션 |
| `stoner log --file <이름> [-n N] [--grep 글]` | stoner 로그 끝부분 (`listen`·`watchdog`·`dispatcher`·`sync`·`report`·`hook-errors`, 끝 2MB 안에서). 경로는 못 주고, 토큰·주소 속 계정·긴 키는 가려서 보여 줌 | 모든 세션 (읽기 전용이라 반복문·파이프 안에서도 확인 없음, 표시 세션은 차단) |
| `stoner query "SELECT …"` | 읽기 전용 SQL. `--tables` 로 읽을 수 있는 표·열, `--limit`(기본 200행), `--json`, `--raw`(시각을 숫자 그대로) | dispatcher (위와 같음) |

- **받는 쪽이 읽었는지**: agentnet 에는 읽음 확인이 없음. 내 봉투에 대한 답(받은 봉투의 `reply_to`)이 왔는지만 보여 줌 — 승인 대기·승인함(`#<우편함 id>`)·거절함, 고정 문구 handoff 영수증이면 그 상태값. 승인 전 글의 내용은 보여 주지 않음
- **`stoner query` 가 막는 것** (SQLite authorizer: 글자가 아니라 SQLite 가 구문 분석한 결과로 판정, 따옴표·별칭·하위 질의·`WITH`·가상 표로 못 돌아감): SELECT 한 문장만, 표는 `message`·`delivery`·`outbound`·`message_attachment`·`inbound`·`message_guard`·`session_guard`·`agent_session`·`session_role`·`spawned_session`·`watchdog`·`event_log` (+ 표·열 이름만 있는 `sqlite_master`). `setting`(webhook·RPC 주소 등)·`remote_ask`·`memo` 와 나머지 표, 쓰기·`ATTACH`·`PRAGMA`·트랜잭션은 거부. `inbound.text`(승인 전 받은 글)는 NULL 로 읽힘 — 승인한 글은 `message.body` 에 있음. DB 는 `mode=ro` 로 열고 5초 넘으면 끊음. 재귀 `WITH RECURSIVE` 로 만든 이름에 `count(*)` 는 거부됨 (`count(<열>)` 로)
- **sqlite3 CLI 를 허용하지 않는 이유**: `-readonly` 여도 `readfile('<경로>')`·`fsdir()` 로 다른 파일(키·자격증명)을 읽고 `.shell` 로 명령을 실행하며, 같은 DB 파일에 설정과 보류 중인 받은 글이 있음. 명령에 적힌 글자로는 가릴 수 없어서 guard 예외를 두지 않고 위 명령을 둠

## dispatcher 경유

dispatcher 역할을 맡은 세션이 있으면 작업 세션의 발신은 dispatcher 를 거친다 (사용자에게 여러 경로로 장황한 메시지가 가지 않게). `stoner send`·MCP `send` 에만 적용하고, stoner listen·watchdog 같은 내부 발신은 그대로다. 코드: `mailbox.via_dispatcher`.

- 작업 세션이 `channel:*`·`user:*`·external 답장·다른 세션·worktree·ticket·agent·broadcast 로 보내면 `role:dispatcher` 로 바꾸고 본문 첫 줄에 원래 받는 곳을 남긴다
  `[경유 요청 → channel:telegram · 답장 #1a2b3c4d]`
- 첨부는 보내지 않고 `첨부: <경로>` 줄로 넘긴다 (dispatcher 가 `--attach` 로 보냄)
- 보낸 세션에는 `dispatcher 경유: … → role:dispatcher` 를 보여 준다 (CLI 는 stderr, MCP 는 결과 끝)
- 예외 (주소 그대로): dispatcher 가 없음(listen 을 안 쓰는 환경), `route_via_dispatcher=off`, 발신자가 세션이 아님(`--from user` 등), dispatcher 본인, 받는 곳이 dispatcher·`role:*`·자기 자신, 사용자가 채널에서 이 세션으로 바로 보낸 말(직접 대화 연결·`/to`)에 대한 답장
- 안내용이지 보안 경계는 아니다 (`--from user` 로 우회 가능)

본문이 `message_warn_chars`(기본 600, 0 이면 끔)자를 넘으면 그대로 보내되 보낸 세션에 줄이라는 경고를 보여 준다.

| 설정 | 기본 | 뜻 |
|---|---|---|
| `route_via_dispatcher` | on | off 면 작업 세션이 채널·다른 세션으로 바로 보냄 |
| `message_warn_chars` | 600 | 이 글자 수를 넘는 본문에 경고 |
