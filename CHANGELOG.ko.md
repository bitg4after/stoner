# Changelog

[English](CHANGELOG.md) · **한국어**

버전 규칙: [Semantic Versioning](https://semver.org/lang/ko/). 형식: [Keep a Changelog](https://keepachangelog.com/ko/1.1.0/).

## [Unreleased]

### 추가
- 작업 태그: `stoner tag [add|rm] <태그>… [--ticket KEY]`, MCP `tag`, handoff 에 `send --tag` (받은 세션이 그 뒤 작업한 작업에 붙음). `stoner status --tag`, MCP `status`/`who` 의 tag 로 거르기, status·who·top 에 `#태그` 표시 ([message v1](docs/spec/message-v1.md))
- Orca 터미널 안 세션도 원격 답변 (버튼·답장): 세션 터미널을 cmux 탭 → herdr pane → Orca 터미널(`ORCA_TERMINAL_HANDLE`) 순으로 찾음. 입력 대기 답은 그 글이 Orca 화면에 보일 때만, `orca terminal send` 는 guard 확인 ([remote-answer v1](docs/spec/remote-answer-v1.md))
- mise 설정 파일(`mise[.<env>][.local].toml`·`.mise…`, `.mise/`·`mise/`(`~/.config/mise` 포함) 폴더의 `config…toml`)도 `.envrc` 처럼 자동 실행 파일로 봄: `[hooks]`·`[tasks]` 가 폴더에 들어올 때 코드를 실행하므로 쓰기 전에 확인
- Slack 사용자용 가이드 [docs/guide/slack.ko.md](docs/guide/slack.ko.md)
- 승인 전용 대화: 승인 글(스크립트 실행·위험 권한 확인)에 `[✅ 실행][❌ 거부]` 버튼 — 코드 입력과 같은 검증 + 그 버튼 글·메모리 1회용 nonce, 위험도 높음은 `[⚠️ 정말 실행]` 2단계, 코드 직접 입력도 그대로, `run_buttons off` 로 끔. 글 머리에 stoner 규칙 요약(무엇·위험도 낮/중/높·영향과 되돌림, 명령 글자로만), 에이전트 요약은 "에이전트 주장 (확인 안 됨)" 으로 표시. 그 다음 별도 글로 AI 참고 설명 (버튼 없음·승인에 영향 없음, 입력은 원문만, 규칙 '높음' 인데 '안전' 이면 경고, 승인된 `summarizer` 필요, `run_ai_explain off` 로 끔) ([user-run](docs/spec/user-run-v1.md#승인-대화-버튼규칙-요약ai-참고-설명))
- 위험 분류(삭제·push·권한·비밀값 등)에 걸린 Bash 권한 확인을 사용자 승인 전용 대화(`run_chat`)로: 명령 원문(에이전트 설명 없음)과 1회용 코드를 올리고 (처리·만료 뒤 글 내용은 지움, 비밀값 모양이 든 명령은 대상 아님) `/run <코드>`(허용)·`/run no <코드>`(거부)로 답함. 일반 대화·dispatcher 에는 지금처럼 가린 알림만. 원격 실행이 꺼져 있거나 승인 전용 대화가 없으면 지금 동작 그대로 ([remote-answer](docs/spec/remote-answer-v1.md))

### 수정
- `stoner search`: 표시 시각·최근 순·`--days` 를 마지막 대화 글 시각으로 판정 (세션을 열기만 해도 바뀌는 파일 mtime 때문에 오래된 대화가 최근으로 보이던 문제). 스킬 설명에 지난 세션 찾기 안내
- `stoner clean` 탭 닫기: `--command` 로 띄워 cmux tree 에 tty 가 없는 탭은 그 탭에 기록된 세션 프로세스의 tty 로 찾음 (herdr 안 세션·tty 있는 탭에는 기록값을 안 씀). 에이전트와 같은 프로세스 그룹(MCP 서버 등)은 탭을 남길 사유가 아님. workspace 의 마지막 cmux 탭은 workspace 를 닫음 (close-surface 가 거절함)
- 터미널 Claude CLI 만 로그아웃이고 세션(데스크톱 앱 등)은 정상일 때 "로그인 만료" 알림과 "풀림" 이 5분마다 반복되던 문제: 세션 정상 응답으로 풀린 뒤 `claude auth status` 결과가 그대로면 같은 결과로는 다시 알리지 않음. 결과가 바뀌면(다시 로그인 등) 원래대로 판정, 실제 세션 만료는 `StopFailure` hook 으로 잡음 ([규격](docs/spec/account-v1.md#풀림))
- Slack relay 요청 표시(`peer = relay`)가 세션 전체에 남아, 그 뒤 사용자가 터미널에서 직접 시킨 일도 제한되던 문제 (dispatcher 가 Codex 세션에 일을 못 넘김): 사용자가 직접 입력한 프롬프트(UserPromptSubmit)가 오면 그 세션의 relay 표시를 풂. 그 턴이나 다음에 relay 메시지가 다시 전달되면 다시 붙음. stoner 가 입력창에 넣은 깨우기 알림·채널 답장은 사용자 입력으로 보지 않음 (새 테이블 `typed_prompt`). 다른 사람 요청 표시는 그대로 세션 단위
- dispatcher 가 입력 대기에도 `--ask` 를 붙여 요약과 같은 내용이 두 번 올라가던 문제: 입력 대기는 버튼이 없으므로 안내문·넘김 메시지가 `--ask` 없이 답에 필요한 내용까지 요약하라고 함 ([규격](docs/spec/remote-answer-v1.md))
- guard 오판 줄임: `base64 -d` 는 출력이 실행될 수 없는 모양(맨 바깥 파이프 끝에서 보기·파일 쓰기)만 외부로 내보내기 확인에서 뺌 (`bash -c "$(…)"`·`<<<`·`<(…)` 등 나머지는 그대로 확인). 터미널에 입력 넣기(`herdr agent prompt`·`cmux send`·`tmux send-keys` 등)는 확인 — 표시가 붙은 세션이 자기 pane 에 프롬프트를 넣어 relay 표시를 풀지 못하게. 자기 세션 ID 의 `tool-results`·`scratchpad` 폴더는 worktree 밖 확인에서 제외 ([relay v1](docs/spec/relay-v1.md))
- 원격 답이 백그라운드로 옮긴 세션의 엉뚱한 herdr pane 으로 가던 문제: pane 후보가 여럿이면 그 질문·확인 창이 화면에 보이는 pane 을 고르고, 못 고르면 입력하지 않음. 터미널을 모르는 세션의 질문은 원격으로 답할 수 없어 채널에 올리지 않음 (자리 비움·위험 작업 경고는 그대로) ([규격](docs/spec/remote-answer-v1.md))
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
- `stoner clean` 이 지운 worktree 에 붙은 터미널 탭(herdr pane·cmux 탭)도 닫음: 셸·프로세스 cwd 가 그 worktree 안이거나 그 worktree 를 마지막으로 작업한 세션이 도는 탭. 지금 명령을 실행한 탭, 에이전트가 아닌 프로그램이 도는 탭, 작업 중이거나 권한 확인·질문을 기다리는 에이전트 탭, 끝나지 않은 세션(쉬는 dispatcher 등)의 탭, 화면에 작업 중 표시나 보내지 않은 입력이 있는 cmux 탭은 남김. dry-run 은 목록만, `--apply` 는 실제로 지운 worktree 의 탭만 닫음
- `stoner close <세션 ID 또는 앞 8자 이상>…`: stoner 가 띄운 세션의 터미널 탭(cmux 탭·herdr pane)을 닫음 — 에이전트 세션은 탭을 직접 못 닫아서(cmux 탭 닫기는 Claude 권한 확인에 걸림) stoner 가 대신 닫고, 닫아도 되는지는 stoner 가 기록으로 확인. 닫는 것은 ① stoner 가 띄운 기록이 있는 세션만 (`--to new` 작업 세션 = 새 표 `spawned_work`, 디스패처 = `spawned_session`. 사용자가 직접 연 탭·지금 디스패처는 안 닫음) ② 작업 세션은 끝났을 때만 (그 세션 앞 handoff 가 모두 completed·failed·declined, 못 받은 메시지 없음. 옛 디스패처는 못 받은 메시지를 지금 디스패처로 옮긴 뒤) ③ 쉬고 있을 때만 (프로세스 목록으로 확인한 그 세션의 화면에 작업 중·확인 창 표시가 없고 `watchdog_busy_sec` 안 hook 활동이 없음). 못 닫으면 세션마다 이유를 보여 주고 종료 코드 1. 닫으면 그 탭의 에이전트도 끝나고 `claude --resume <ID>` (Codex 세션은 `codex resume <ID>`) 로 다시 열 수 있음. 한 번 닫은 세션은 다시 닫지 않음 (`closed_at` — 다시 연 탭은 사용자 탭). 이 변경 전에 띄운 작업 세션은 기록이 없어 닫지 않음. dispatcher 안내문 10번에 사용법 추가
- dispatcher 읽기 경로 ([message v1](docs/spec/message-v1.md#기록-조회)): `~/.stoner` 의 DB·로그를 직접 열지 않고 필요한 것만 명령으로 봄. `stoner net status [<메시지 id|tx|봉투 id>]` — agentnet 발송의 확인·게시 상태, tx 해시, 영수증 블록·Posted 이벤트·확인 블록(`net_confirm_tag`), 받는 쪽 답(답장·handoff 영수증, 승인 전 글 내용은 안 보임). 키·지갑은 읽지 않고 읽기 RPC 두 번만 (`--offline` 은 DB 만). `stoner log --msg <id>` — 메시지 한 건의 배달 기록(받는 세션 생존·깨우기 대기자, 배달 어댑터·걸린 시간·ack, 감시의 깨우기 횟수·한 일·알림, 채널·agentnet 발송 상태·오류, 답장·넘긴 메시지, listen 로그의 그 메시지 줄), `stoner log --delivery [-n N] [--session <ID 앞부분>]` — 최근 메시지의 배달 상태 한 줄씩, `stoner log --file listen|watchdog|dispatcher|sync|report|hook-errors [-n N] [--grep 글]` — stoner 로그 끝부분 (이름으로만 고름, 토큰·주소 속 키 가림), `stoner query "SELECT …"` — 읽기 전용 SQL (SQLite authorizer 로 SELECT 한 문장과 허용한 표·열만: 메시지·배달·발송·세션·감시 기록. `setting`·`remote_ask`·`memo` 등은 못 읽고 승인 전 받은 글 `inbound.text` 는 NULL, `--tables`·`--json`·`--limit`). guard 는 풀지 않음: dispatcher 가 DB·로그 파일을 직접 여는 것은 그대로 거부하고 위 명령을 안내함 (sqlite3 CLI 는 `-readonly` 여도 `readfile()`·`fsdir()`·`.shell` 로 다른 파일을 읽고 명령을 실행하며, 같은 파일에 설정·보류 중인 받은 글이 있어서 예외를 두지 않음). `stoner query`·`stoner log --file` 은 dispatcher 만 확인 없이 쓰고 다른 세션은 확인(표시가 붙은 세션은 차단). dispatcher 안내문 11번 추가
- 사용자 승인 원격 실행 ([규격](docs/spec/user-run-v1.md), 기본 꺼짐): 에이전트가 `stoner run request <경로> --summary "…"` 로 스크립트를 등록하면 stoner listen 이 승인 전용 대화(`run_chat`, dispatcher 대화와 다른 대화)에 경로·크기·sha256·내용(첨부 파일)과 1회용 6자리 코드를 올리고, 승인 사용자(`run_allowed_users`)가 그 대화에 `/run <코드>` 를 입력해야만 listen 이 실행해 종료 코드·출력 끝부분을 회신 (등록한 세션에도 알림). 모델·세션·dispatcher 를 거치지 않음: 검증은 `ingress.route` 맨 앞에서 하고 승인 전용 대화의 말은 우편함으로 넘기지 않음, 실행을 시작하는 CLI·MCP 명령 없음. 코드와 실행할 바이트는 listen 메모리에만 고정 (DB 를 고쳐도 실행되거나 내용이 바뀌지 않음, 코드는 DB·로그에 안 남김), 실행 직전 원래 파일 sha256 을 다시 확인해 다르면 거부, 1회용·만료(`run_ttl_sec` 기본 30분)·제한 시간(`run_timeout_sec` 기본 10분)·한 번에 하나·코드 5번 틀리면 열린 요청 모두 취소. 허용 폴더(`run_dirs`) 안의 내 소유 `#!` 글자 파일(256KB 이하)만. `run_enabled`·`run_chat`·`run_dirs`·`run_allowed_users` 는 터미널에서 넣은 값만 쓰고 (`stoner config approve`), 바뀌면 채널로 알림. 채널 `/run`(목록)·`/run cancel <ID>`·`/run stop`·`/run off`(끄기, 다시 켜기는 터미널에서만), `stoner run list|show|cancel`. 기록은 새 표 `user_run`·`event_log`·데이터 폴더 `runs/<ID>/`. 보이는 것 = 실행되는 것: 첨부는 고정한 바이트로 올리고, 실행은 `#!` 의 실행기에 listen 만 쥔 파이프로 내용을 넘김 (`<실행기> /dev/fd/N`, 그래서 `$0` 은 파일 경로가 아님 → `STONER_RUN_SOURCE` 를 씀). 디스크에서 다시 읽지 않음. 실행 환경변수는 `HOME`·`USER`·`LOGNAME`·`SHELL`(listen 의 환경이 아니라 계정 정보에서)·`PATH=/usr/bin:/bin:/usr/sbin:/sbin`·`LANG`·`LC_*`·`TMPDIR`·`STONER_RUN_*` 만 (listen 의 환경은 `launchctl setenv` 로 바꿀 수 있어 `BASH_ENV`·`PYTHONPATH` 같은 값이 넘어가면 승인 글에 없는 코드가 실행됨). 결과 글의 출력 끝부분은 다른 프로세스가 덧붙일 수 있는 기록 파일이 아니라 listen 이 파이프로 받은 것. Bot API 통신은 root 소유 시스템 CA 묶음(`/etc/ssl/cert.pem` 등)만 믿고 (Python 기본 묶음은 pyenv·Homebrew 설치에서 사용자가 쓸 수 있음), 없으면 원격 실행을 끔. 거부: 경로·내용에 제어·방향 바꿈·폭 없는 문자, 승인 전용 대화에 봇과 나 말고 다른 사람 (승인 요청 전과 출력 올리기 전에 확인), listen 이 `STONER_TELEGRAM_API`·`STONER_TELEGRAM_TOKEN`·`STONER_TEST`·프록시·인증서 묶음 환경변수와 함께 뜬 경우, 보호 표시 세션이 열려 있는 동안의 모든 등록 (`--from` 은 스스로 적는 값이라 살아 있는 다른 세션 ID·`user` 를 구별할 수 없음). listen 이 다시 뜨면 알린 요청은 다시 알리지 않고 닫음 (다시 등록 → 새 ID). 터미널에서 `run_*` 값을 승인할 때 화면의 숫자를 따라 치게 하고, 터미널이 아닌 `config set` 은 그 값의 승인 기록을 지움. 출력 끝부분은 흔한 비밀값 모양을 가림 (그래도 가려지지 않는다고 볼 것), `--no-output` 이면 등록한 세션에 출력을 보내지 않음, 승인·닫힘도 `event_log` 에 남김. Telegram 만
- 보호 중인 세션의 MCP 예외 ([relay v1](docs/spec/relay-v1.md)): 새 설정 `remote_safe_mcp` 에 쉼표로 적은 MCP 도구(이름 전체 일치)는 이름에 `execute`·`send` 같은 낱말이 있어도 외부로 내보내기 확인을 안 함. 예: `stoner config set remote_safe_mcp mcp__claude_ai_Datadog__execute_code`. 바뀌면 listen 이 채널로 알림
- `stoner setup`: cmux 가 설치돼 있으면 에이전트의 cmux 명령 중 읽기·탭 이름 바꾸기·알림/표시를 Claude 자동 승인 규칙(`~/.claude/settings.json` `permissions.allow`)으로 넣을지 보여 주고 물음 (터미널이 아니면 건너뜀). `send`·`send-key`·`agent`, `--command`·`--layout` 으로 아무 명령·에이전트나 띄울 수 있는 `new-surface`·`new-workspace`·`new-split`·`new-pane`, 아무 URL 을 여는 `open`, `browser`(eval·cookies·storage 등), `close-*`·`rpc`·`set-hook`·`sudo` 등은 넣지 않음. 넣은 규칙을 기록해 두고 `stoner uninstall` 이 그것만 뺌 (사용자가 직접 넣은 같은 규칙은 남김)
- dispatcher 띄우기 도구 고르기 ([ingress v1](docs/spec/ingress-v1.md#dispatcher-기동)): `stoner setup` 이 설치된 도구 목록을 보여 주고 번호로 고르게 함 (기본 = 감지한 도구). 저장은 `preset:<도구>` (`stoner channel link` 자동 저장도 같음) — 코드 틀이 고쳐지면 바로 반영. Orca 틀 추가 (`orca terminal create`). 감지는 겹쳐 있으면 가장 안쪽 도구 (cmux 안의 herdr 는 herdr). cmux 작업 세션(`--to new`)은 있는 `stoner-work` workspace 에 탭으로 더함 (없을 때만 새 workspace)
- 여러 줄 메모 보기: 첫 줄만 보여 주는 곳(`stoner status`·채널 `/memos`·남김/고침/끝냄 확인 줄·`stoner top` 메모 목록)에 `(+N줄)` 표시. `stoner memo --show <ID>` 로 한 건 전체를 줄바꿈 그대로 봄 (머리줄: 상태·종류·작업·남긴 세션·근거·기한). `stoner memo`·`--by-kind` 는 터미널에서 볼 때 긴 줄을 화면 폭에 맞게 들여써서 접고 여러 줄 메모 사이에 빈 줄을 넣음 (파이프·에이전트 출력과 MCP `memos` 는 그대로). `stoner top` 메모 상세도 긴 줄을 칸 폭에 맞게 접음 (예전엔 화면 밖으로 잘림)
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

## [0.1.1] - 2026-11-06

### 추가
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

### 변경
- 설치 구조를 `~/.stoner/` 한곳으로 모음 (`venv/` 실행 환경 + 스캐너, `data/` DB·report·로그·설정 백업, `src` 소스 링크). 밖에는 `~/.local/bin/stoner` 링크 하나
  - 예전 설치(uv tool + `~/.local/share/stoner`)는 setup·update 때 데이터를 옮기고 launchd 로그 경로를 고치고 uv tool 설치를 지움
- worktree 탐색: 작업 폴더 아래 3단계까지 내려가며 레포를 찾음 (bare 레포 묶음 폴더, 작업 폴더 자체가 레포인 경우 포함)
- 기본 작업 폴더를 `~/PycharmProjects` 고정에서 흔한 작업 폴더(`~/code`·`~/src`·`~/Projects` 등)로
- Python 스캔 속도 약 2배: `git status` 를 worktree 마다 한 번만, 스레드 수를 `min(8, CPU 코어 수)` 로
- 에이전트 설정 백업을 설정 폴더 옆 `.bak-stoner` 대신 데이터 폴더 `backups/` 에 남김 (처음 원본 `.orig`, 바로 전 `.last`)
- report 돌 이스터에그: 한 번 화내면 차분하게 가라앉고, 그 뒤로는 계속 눌러도 다시 화내지 않음
- 영문 report 라벨 정리 (대문자, 개수 표기, 펼친 줄 라벨 폭)

### 수정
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
