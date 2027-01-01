# 설치와 설정

[English](install.md) · **한국어**

Git checkout 설치에 필요한 것: macOS 또는 Linux, Python 3.12 이상, git, [uv](https://docs.astral.sh/uv/), Claude Code 또는 Codex 중 하나 이상.
(선택) Rust·C 컴파일러 — Rust 스캐너·hook·MCP 빌드용. 없으면 설치 중에 Rust 설치를 물어보고, 거절해도 Python 방식으로 동작함.

## 처음이면: 튜토리얼부터

Claude Code 나 Codex 가 있으면, 에이전트와 함께 설치부터 따라 해 보는 튜토리얼이 제일 쉬움. 설치 여부를 먼저 확인해서 설치돼 있으면 건너뛰고, sync·status·top·메모·report·clean 을 한 단계씩 직접 해 보며 익힘. 지금 쓰는 방식을 보고 worktree 로 일하기 같은 방식도 권해 줌.

```bash
~/stoner/tutorial.sh                  # 설치 전 (아래처럼 받은 뒤). claude → codex 순으로 찾음
stoner tutorial                                                        # 설치 후
```

언어는 stoner 설정(`stoner config set lang en`)·`STONER_LANG`·시스템 언어를 따름. 지우는 명령(`clean --apply`·`uninstall`)은 튜토리얼이 실행하지 않고 안내만 함.

진짜 기록이 아직 적거나 정리·메시지를 실제로 눌러 보고 싶으면 **연습용 환경**을 씀 (튜토리얼이 필요할 때 제안함). 가상 회사 ACME 의 레포·worktree·세션·PR 을 데이터 폴더 `practice/` 에 만들고, 그 안에서만 명령을 돌려서 진짜 레포·데이터·설정은 건드리지 않음.

```bash
stoner practice start                 # 연습용 환경 만들기
stoner practice clean --apply         # 그 안에서 실행 (status·report weekly --open·memo·send·top 등)
stoner practice end                   # 지우기
```

## Homebrew로 설치

```bash
brew install bitg4after/tap/stoner
stoner setup                             # 작업 폴더를 직접 정하려면: --root ~/code
```

setup에서 에이전트 훅·MCP·스킬을 등록함. Codex 설정을 적용하기 전에는 각각 동의를 받음. `stoner setup --dry-run`은 요약을 보여 주고 `stoner setup --dry-run --verbose`는 전체 변경 내역과 점검 결과를 보여 줌. 미리보기 중 stoner의 로컬 DB가 초기화될 수 있음.

Homebrew는 Rust를 빌드 의존성으로 설치하고, 설치·업그레이드 시 훅·대기자·MCP 서버·worktree 스캐너를 소스에서 빌드함. Rust 툴체인이 준비된 Apple Silicon 테스트 환경에서 Stoner 빌드는 약 30초 걸림. 첫 툴체인 다운로드와 기기 성능에 따라 시간이 더 걸릴 수 있음. Cargo 빌드가 실패한 구성 요소는 Python으로 동작함. agentnet Python extras가 필요하면 Git checkout 방식으로 설치.

일반 터미널에서 `stoner update`를 실행하면 Homebrew 패키지를 업그레이드하고 hook·MCP·스킬 등록을 갱신함. 예약 리포트와 미리알림을 포함한 기존 launchd 작업의 인자와 환경을 유지함. 로드된 작업을 새 바이너리로 다시 시작하고, 등록돼 있지만 내려간 리스너도 띄운 뒤 `stoner doctor --compact` 결과를 표시함. 등록이 실패하면 이전 Homebrew 링크와 등록을 복구한 뒤 영향을 받은 작업을 다시 시작함.

열려 있는 Claude Code 세션에서 `/mcp` → **stoner → Reconnect**를 선택하면 stdio 서버를 다시 연결할 수 있음. MCP 등록 명령이 바뀌었으면 세션을 다시 시작해 새 등록을 읽음.

Git checkout에서 터미널로 `stoner update`를 실행하고 Stoner formula를 쓸 수 있으면 전환을 제안함. 전환에 동의하면 패키지를 설치하고 등록을 갱신함. Git checkout 경로에서도 변경을 받으면 등록된 리스너를 다시 띄운 뒤 `stoner doctor --compact`를 실행함. 비대화형 실행이거나, Homebrew를 쓸 수 없거나, 전환 제안을 거절하면 Git 업데이트 경로로 진행함.

전환 중 등록 실패 시 이전 등록 복구 및 checkout 실행 파일 유지. 이전 데이터와 키체인 보존. 사용자 지정 경로를 지원하는 Homebrew 실행 파일은 등록을 완료하지 못하거나 환경 변수 없이 실행돼도 기록된 `STONER_HOME`과 `STONER_DB` 경로를 사용함. 전환 뒤 옛 실행 파일이 먼저 검색되면 출력된 PATH 안내 적용.

`stoner update --check`는 현재 tap 정보로 설치된 패키지의 새 버전 확인. tap 정보 갱신은 `brew update` 사용.

이 기능이 들어가기 전 checkout은 기존 `stoner update`로 새 코드를 먼저 받은 뒤 같은 명령을 다시 실행. 이전 Homebrew 버전에서는 `brew upgrade bitg4after/tap/stoner`를 한 번 실행해 이 기능을 받음.

제거할 때는 먼저 `stoner uninstall --keep-data`로 에이전트 설정과 launchd 등록을 해제하고, `brew uninstall bitg4after/tap/stoner`를 실행.

## Git checkout에서 설치

이 레포를 계속 둘 곳에 받아서 **main 브랜치** checkout 에서 `install.sh` 를 실행함. 작업 브랜치 worktree 에서 설치하면 그 worktree 를 지울 때(`stoner clean` 등) stoner 도 같이 깨짐.

```bash
git clone https://github.com/bitg4after/stoner.git ~/stoner
~/stoner/install.sh                      # 작업 폴더를 직접 정하려면: ~/stoner/install.sh --root ~/code
```

`install.sh` 가 하는 일 (여러 번 실행해도 결과가 같음):

1. 설치 위치 표시 — 기본 `~/.stoner`. 다른 곳은 `STONER_HOME=<폴더> ~/stoner/install.sh` (소스 폴더·git 레포·임시 폴더는 막음)
2. `~/.stoner/venv` 에 실행 환경을 만들고 이 소스를 설치 (`-e` 라 소스를 받기만 하면 코드가 바뀜)
3. `stoner setup` 실행 — 아래 순서로 진행하고, 묻는 것은 Enter 로 기본값 선택 가능
   - 예전 설치(uv tool)가 있으면 옮김 (아래 "예전 방식에서 옮기기")
   - 명령 링크 `~/.local/bin/stoner` 생성
   - **작업 폴더 확인**: 최근 Claude·Codex 세션이 작업한 레포가 가장 많이 모인 폴더를 추정해 보여 줌 → Enter 로 확정 또는 다른 경로 입력. stoner 는 이 폴더 아래 3단계까지 레포를 찾음 (`app/.bare` + `app/main` 같은 묶음 폴더 포함)
   - **Rust 바이너리 빌드**(스캐너·hook·MCP) — Rust 가 없으면 rustup 공식 스크립트로 설치할지 물음
   - Claude·Codex 에 hook·MCP·스킬 등록 — Codex hook 등록, 스킬 연결, MCP 서버 등록은 각각 동의를 받음. 두 에이전트의 [일상 MCP 권한](#codex-mcp-일상-도구)은 첫 등록 때 적용 대상을 보여 줌. 예전 Python 전용 hook·MCP 명령은 아래 "Rust hook·MCP" 의 명령으로 바꿈
   - (cmux 설치 시) 에이전트의 cmux 명령 중 읽기·탭 이름 바꾸기·알림/표시를 Claude 에서 자동 승인할지 물음 (`~/.claude/settings.json` `permissions.allow`, `stoner uninstall` 이 stoner 가 넣은 규칙만 뺌). 다른 탭에 입력을 넣는 `send`·`send-key`, `agent`, `--command` 로 아무 명령이나 띄울 수 있는 `new-surface`·`new-workspace`·`new-split`·`new-pane`, 아무 URL 을 여는 `open`, `browser`(eval·cookies 등), `close-*`·`rpc` 등은 계속 확인
   - (Codex 가 설치된 경우) workspace-write sandbox 설정과 위험 명령 확인 규칙의 변경 내용을 보여 주고 각각 적용할지 물음 ([Codex workspace-write sandbox](#codex-workspace-write-sandbox))
   - (macOS) **10분마다 sync 등록**할지 물음
   - 점검 결과(`stoner doctor` 와 같음) 출력
   - 처음 `stoner sync`(worktree·PR·Jira) → 최근 14일 대화 기록 가져오기(세션·worktree·PR) → **레포별 운영 브랜치 확인 화면**
4. 끝나면 이미 떠 있는 에이전트 세션을 다시 시작 (hook·MCP 가 붙음). `stoner status`·`stoner top` 으로 확인

setup 으로 넘길 수 있는 인자: `--root <폴더>`, `--schedule`(묻지 않고 주기 sync 등록), `--apply-codex-sandbox`(sandbox 설정·확인 규칙 적용에 동의), `--no-codex-sandbox`(sandbox 설정·확인 규칙 제안 건너뜀), `--no-codex-approve`(Codex MCP 최초 등록에서 일상 도구 기본 승인 생략), `--no-claude-approve`(Claude hook 등록 시 일상 도구 승인 생략), `--no-import`(처음 sync·기록 가져오기 건너뜀), `--days N`(가져올 기간, 기본 14일), `--relay <URL>`(회사가 운영하는 Slack relay 주소. 주면 채널을 묻지 않음).

채널 선택: 아직 연결된 채널이 없으면 대화형 setup 이 어디서 쓰는지 물음. **개인**: Telegram 개인 봇(기본) 또는 Slack 개인 앱. **회사·팀**: Slack 공용 relay(기본), Slack 개인 앱, Telegram. 선택은 기존 설정(`slack_mode`, `slack_relay_url`)만 채우고 다음 단계를 안내하며, 별도 모드 값은 저장하지 않음. 이미 연결된 채널이나 정해 둔 `slack_mode` 는 그대로 둠. 회사는 `stoner setup --relay https://…` 를 나눠 주면 직원이 주소를 입력하지 않아도 됨. `--relay` 주소가 잘못되면 아무것도 바꾸기 전에 멈추고, 직접 입력한 주소가 잘못되면 다시 물음.
`~/.local/bin` 이 PATH 에 없으면 점검에서 "stoner 명령 (PATH)" 가 ✗ 로 나옴 → 셸 설정에 추가 필요.
에이전트 프로세스가 떠 있는 동안은 며칠 쉬어도 살아 있는 세션으로 봄 (가져온 세션 포함). Claude Code 는 `~/.claude/sessions/<pid>.json` 의 pid·시작 시각, Codex 는 실행 중인 `codex` 프로세스가 열어 둔 대화 파일(`~/.codex/sessions/**/rollout-*.jsonl`)로 판정. 이 파일들을 못 읽으면 hook 기록(종료 기록 없음 + 기록된 pid 생존)으로 판정. `stoner sync` 가 결과를 DB 에 반영.

## Codex MCP 일상 도구

MCP 최초 등록 화면에는 `status`, `inbox`, `who`, `search`, `memos`, `task`, `ack`, `routine`이 표시됨. 등록에 동의하면 도구별 승인도 한 번에 저장함. 기본 승인을 건너뛰려면 `stoner setup --no-codex-approve`를 사용. 이미 서버가 등록된 경우 setup을 다시 실행해도 승인 설정은 유지함. 새 등록을 읽으려면 Codex를 재시작.

`routine`에는 현재 세션 ID와 작업을 전달함. 세션이나 dispatcher로 내부 메시지·회신(`send`), 일반 메모(`memo`, `memo_edit`, `memo_done`), 태그 조회·붙이기·떼기(`tag`), 목표 조회·근거 체크(`goal`)를 지원함. 외부 메시지, 새 세션 실행, 승인 메모 변경, 태그 정의, 목표 관리는 각각 전용 도구의 기존 승인 흐름을 따름. ACK는 handoff 상태를 갱신하며 연결된 채널의 반응에도 반영될 수 있음.

Codex에서 진단 기록은 기존 셸 정책에 따라 `stoner log`와 `stoner query`로 확인함. 쓰기 작업과 보호 요청은 기존 권한 확인을 따름.

## Claude MCP와 CLI 권한

Claude `PreToolUse` hook 최초 등록 때도 일상 MCP 도구 8개를 보여 주고 동의를 받음. 동의하면 보호 표시가 없고 `fast_read=allow`인 세션에서 hook이 자동 승인함. `stoner setup --no-claude-approve`로 제안을 생략할 수 있음. 기존 Stoner hook의 선택과 Claude의 사용자·관리형 ask/deny 규칙은 그대로 적용됨.

Claude의 `fast_read`는 기존 status·search·log·query 외에 지원되는 할 일·태그·목표·메모 CLI 조회 형태도 인식함. 일상 업데이트와 내부 회신은 MCP를 사용. 보호된 CLI 작업에는 기존 Claude 권한이 적용됨.

## Codex workspace-write sandbox

목표는 작업 폴더 안의 일상 작업(파일 수정·테스트·git·gh·aws 조회)은 승인 창 없이 돌고, push·merge·삭제·비밀값 조회만 확인받는 것. 원격에서 Codex 세션이 승인 창에 멈추는 일을 줄임.

setup은 `~/.codex/config.toml` (또는 `$CODEX_HOME/config.toml`)의 변경 내용을 먼저 보여 줌. 최상위 `sandbox_mode = "workspace-write"`·`approval_policy = "on-request"` 가 없으면 추가하고, `sandbox_mode = "read-only"` 는 workspace-write 로 바꾸자고 제안함. 사용자가 이미 고른 더 넓은 값(`danger-full-access`, `approval_policy = "never"`)과 `approvals_reviewer` 는 그대로 둠. 외부 네트워크 접근을 열고, 설정한 작업 폴더와 설치 checkout의 공유 Git 디렉터리(있는 경우)를 쓰기 목록에 추가함. Codex의 임시 경로 제외 설정은 그대로 적용됨. 테스트에 임시 폴더가 필요하면 작업 폴더의 전용 하위 디렉터리를 `TMPDIR`로 지정. 같은 설정을 읽는 모든 `workspace-write` 세션에 적용됨. Git 조회와 프로젝트 테스트에는 각 세션에서 유효한 sandbox 정책이 적용됨. Codex CLI 0.172.0에서는 공유 Git 디렉터리에 쓰기 권한이 있어도 linked worktree의 `FETCH_HEAD`가 보호될 수 있음. 원격 추적 브랜치를 갱신하려면 worktree에서 `git fetch --no-write-fetch-head origin`을 쓰거나 `git -C <기준-checkout> fetch origin`을 실행.

전용 작업 폴더는 `stoner setup --root <폴더>` 로 지정. `STONER_ROOT` 를 설정했다면 그 값을 전용 폴더로 지정. 파일시스템 루트, 홈, 에이전트 설정 폴더, 기본 `~/.stoner` 와 실제 stoner 설치 폴더 전체에 대한 신규 권한은 거절하며 같은 경로를 가리키는 심볼릭 링크에도 같은 기준을 적용함. 기존 `writable_roots`에 보호 경로를 포함하거나 상대 경로를 사용한 항목이 있으면 `stoner doctor`가 해당 항목을 표시하고 사용자가 설정을 검토할 때까지 sandbox 변경을 보류함.

sandbox·확인 규칙 적용 질문의 기본값은 예 (Enter 로 적용, diff 를 먼저 보여 줌). 제안 자체를 건너뛰려면 `--no-codex-sandbox`. 터미널 입력이 없는 비대화형 설치는 묻지 않고 건너뛰므로, 비대화형 설치에서 해당 변경에 동의하려면 `install.sh` 또는 `stoner setup`에 `--apply-codex-sandbox`를 넘김. `stoner setup --dry-run`으로 미리 볼 수 있음. 기존 설정은 백업하고 접근 제어를 보존하며, 파일이 도중에 바뀌거나 접근 제어를 보존할 수 없으면 적용을 건너뜀. 스크립트에서 각 기능을 등록하려면 `stoner install-hooks`, `stoner install-skill`, `stoner install-mcp`를 각각 실행. PATH에 Codex CLI가 있으면 `stoner install-mcp`가 필요한 경우 설정 파일을 새로 만듦. 변경 후 Codex를 다시 시작.

이어서 `rules/stoner-confirm.rules` 를 따로 보여 주고 추가할지 물음. `git push`·`git reset --hard`·`git clean`·`git branch -D`·`git worktree remove`·`gh pr merge|close`·`gh repo delete|archive`·`gh release create|delete`·`rm -r`·`aws s3 rm|rb`·`kubectl delete`·`security find-*-password` 를 `prompt` 로 둠. Codex 는 맞는 규칙 중 가장 엄격한 결정을 따르므로 다른 규칙 파일이 `git` 전체를 허용해도 이 명령들은 계속 확인받음 (Codex CLI 0.173.0 `codex execpolicy check` 로 확인). `approvals_reviewer = "auto_review"` 를 쓰면 확인 요청은 자동 검토를 먼저 거침. 명령 앞부분이 일치할 때만 걸리므로 `git -C <경로> push` 처럼 앞에 옵션을 붙인 형태는 못 잡음. 파일을 손으로 고쳤으면 `stoner doctor` 가 표시하고, setup 이 덮어쓰기 전에 백업함.

`gh pr` 조회는 sandbox 안에서 실행. `stoner doctor`는 실행 파일 경로를 지정하지 않은 `gh pr` 조회 등 기존 규칙의 흔한 위험 명령 허용을 검토할 수 있도록 경고함.

작업 세션에서 GitHub 플러그인을 끄려면 `codex -c 'plugins."github@openai-curated".enabled=false'`로 작업 세션을 시작. 해당 플러그인 ID에 실행 단위로 적용하는 옵션이며 설치 환경의 ID가 다르면 그 값을 사용할 것.

## 예전 방식(uv tool)에서 옮기기

`uv tool install -e …` 로 설치해 쓰던 경우, 위와 같이 `~/stoner/install.sh` 를 한 번 실행하면 됨 (`stoner update` 도 같은 일을 함).

- 데이터 `~/.local/share/stoner` 를 `~/.stoner/data` 로 옮김 (복사가 아니라 이동, 터미널이면 먼저 확인받음)
- 주기 sync·자동 report 의 로그 경로를 새 위치로 고침
- 예전 uv tool 설치를 지우고 `~/.local/bin/stoner` 링크를 새 설치로 바꿈
- 작업 폴더·운영 브랜치 등 설정은 DB 에 있어서 그대로 이어짐

## 다른 레포 안 사본(vendored copy)에서 옮기기

다른 레포 안에 복사해 둔 stoner (예: 모노레포의 `tools/stoner` 폴더)로 설치했다면 `stoner update` 만으로는 이 레포로 넘어오지 못함: update 는 그 checkout 이 따라가는 브랜치를 fast-forward 할 뿐이고, 두 이력은 서로 이어지지 않음. 이 경우 `stoner update` 가 안내를 보여 줌. 한 번만 이렇게 옮기면 됨:

```bash
stoner update --source https://github.com/bitg4after/stoner.git   # ~/stoner 에 clone (다른 곳은 --dir <폴더>)
stoner update --source ~/stoner                                   # 이미 받아 둔 checkout 을 써도 됨
```

- 터미널에서만 진행 (다른 소스의 `install.sh` 를 실행하므로 에이전트가 대신 실행할 수 없고, guard 도 확인함). 옛·새 소스를 보여 주고 받기 전에 물은 뒤 clone (이미 있는 폴더는 같은 URL 의 깨끗한 clone 일 때만, 먼저 최신으로 받음), 설치할 커밋을 보여 주고 새 소스의 `install.sh` 실행
- 이 명령이 생기기 전 사본에는 `--source` 가 없음: `git clone https://github.com/bitg4after/stoner.git ~/stoner && sh ~/stoner/install.sh` 로 같은 일을 함
- `~/.stoner/venv` 를 새 소스로 다시 설치하고 `~/.stoner/src` 와 스킬 링크(`~/.claude/skills/stoner`·`~/.codex/skills/stoner`)를 새 소스로 바꿈 — 옛 사본을 가리키는 스킬 링크는 깨진 것이어도 바꿈
- 데이터(`~/.stoner/data`)·설정·hook·MCP·launchd·키체인 항목은 그대로. DB 스키마는 표·열을 더하기만 해서 두 버전 모두 읽을 수 있음
- 옮긴 뒤 `stoner update` 는 새 checkout 의 `origin/main` 을 따라감. MCP 서버는 에이전트 세션을 다시 시작해야 바뀜
- 되돌리기: `sh <옛 소스>/install.sh` (옛 경로는 화면에 나오고 설정 `previous_source` 에도 남음)
- `dispatcher_command` 를 직접 지정해 썼다면 preset 으로 바꿀 것 (`stoner config set dispatcher_command preset:<도구>`). 관리 세션은 기본 실행 틀이 필요함

## 최소 프리셋 (코어만)

`stoner setup --preset minimal` 은 코어만 켭니다: 작업 장부(할 일·세션·worktree), 우편함(handoff·배달·확인), 그리고 검증된 텔레그램 대화에서 버튼으로 답하는 권한 승인. 확장은 꺼 둡니다: `report`, `goals`, `clean`, `search`, `agentnet`, `practice`(`tutorial` 포함).

- 찾은 에이전트의 hook, MCP 서버, 스킬은 평소처럼 등록합니다. 주기 sync 예약을 묻지 않고, 운영 기준 확인 화면을 열지 않고, 선택 패키지를 설치하지 않습니다.
- 먼저 미리보기: `stoner setup --preset minimal --dry-run` 이 관련 hook·서비스·질문·선택 패키지를 보여 줍니다.
- 텔레그램: 봇 토큰을 키체인 항목 `stoner.telegram` 에 넣고 `stoner install-listen --channel telegram` ([채널](channels.ko.md)). 실행 승인 전용 대화(`run_chat`)는 나중에 따로 하는 단계이고, 기본 대화의 버튼으로는 등록 실행을 승인할 수 없습니다.
- 꺼진 확장을 부르면 한 줄 안내를 출력하고 종료 코드 2 로 끝납니다. 예: `'report' 확장이 꺼져 있음 — 켜기: stoner feature enable report`. 꺼진 확장의 MCP 도구(`report`·`goal`·`search`)는 도구 목록에서 빠지고(Python·Rust 서버 모두), 불러도 같은 한 줄로 답합니다. `report` 가 꺼져 있어도 기존 report 예약 해제(`stoner install-schedule --report … --uninstall`)는 되고, 주간 report 권유는 나오지 않습니다.
- `stoner feature` 로 확장 목록을 보고, `stoner feature enable <이름>` / `disable <이름>` 으로 켜고 끕니다. 꺼도 기록은 남습니다. `stoner setup --preset full` 이면 모두 다시 켜집니다.
- 기존 설치에서 `--preset`을 생략하면 현재 기능 선택을 유지합니다. 사용자 설정이 이미 있는 설치에 변경이 필요한 프리셋을 실제 적용할 때는 설치 구조를 준비하고 DB를 연 뒤, 프리셋 관련 설정을 바꾸기 전에 본인만 읽을 수 있는 스냅샷을 저장합니다. `data/backups/settings/settings-<시각>.json`에 `setup_preset`, `setup_manifest`, `features`, `setup_progress`, `root`를 담고, 없던 키는 `null`로 기록합니다.
- 프리셋 자체는 기존 예약을 유지합니다. setup의 예약 단계는 `--schedule`을 주면 `--preset minimal`에서도 주기 sync를 등록합니다. `--schedule` 없이 macOS에서 실제 setup을 실행할 때, 기존 sync 예약이 없고 프리셋을 생략했거나 `--preset full`을 선택했으면 등록 여부를 묻습니다.
- setup 이 중간에 멈추면 다음 `stoner setup --preset …` 이 끝나지 않은 단계를 알리고 이어서 끝냅니다.

macOS에서 `install-listen`은 상태 조회에 실패하거나 다른 채널이 등록돼 있으면 서비스와 plist를 그대로 둡니다. 등록 명령이 시간 초과되면 상태를 다시 조회합니다. 미등록이 확인될 때만 같은 plist로 최대 다섯 번 재시도합니다. 설치와 소스 업데이트는 수신 서비스의 새 PID와 시작 시각, 코드 위치와 버전을 확인합니다. 확인에 실패하면 종료 코드 1과 함께 해당 채널의 재설치 명령을 안내합니다. 메시지 전달 여부는 별도로 확인하세요.

**v0.2.31 롤백 주의** — 답을 기다리며 배정 기한이 멈춘 상태에서 구버전으로 돌아가면 답이 와도 기한이 비어 있을 수 있습니다. 구버전에서는 담당 워커가 원래 handoff에 `working` ACK를 보내 재개하세요. v0.2.31로 복귀하면 다음 점검에서 대기가 끝난 배정의 기한을 복구합니다.

### 엔진 전달 영수증 (선택)

엔진 전달 영수증은 기본으로 꺼져 있습니다. 사용할 경로를 켜려면 사용자 터미널에서 `stoner config set engine_contract_codex_queue on`을 실행하고 화면에 나온 번호를 입력하세요. 다른 경로의 키는 `engine_contract_cmux_message`와 `engine_contract_herdr_prompt`입니다. 이미 `on`으로 저장됐지만 승인 대기 중이라면 `stoner config approve engine_contract_codex_queue`(또는 해당 키)를 실행하고 번호를 입력하세요. 되돌리려면 같은 키를 `off`로 바꿉니다. [엔진 어댑터 v1](spec/engine-adapter-v1.md)을 참고하세요.

## 설치 뒤 바꾸기

- 작업 폴더: `stoner setup --root <폴더>`
- 상태 점검: `stoner doctor`
- Rust 바이너리(스캐너·hook·MCP)만 다시: `stoner install-scanner`

## 설치되는 위치

stoner 것은 모두 `~/.stoner/` 안에 둠 (다른 곳에 두려면 `STONER_HOME`).

```
~/.stoner/
├── venv/   실행 환경 (소스를 -e 로 설치) + Rust 바이너리 bin/stoner-scan·stoner-hook·stoner-wait·stoner-mcp
├── data/   DB·report·로그·요약 캐시·설정 백업(backups/)
└── src     소스 폴더로 가는 링크
```

`~/.stoner` 밖에 두는 것은 다른 프로그램이 정한 위치라 옮길 수 없는 것뿐임.

| 위치 | 내용 | 제거 |
|---|---|---|
| `~/.local/bin/stoner` | PATH 용 명령 링크 하나 | 지움 |
| `~/.claude/settings.json`·`~/.codex/hooks.json`·`~/.codex/config.toml` | stoner hook·MCP 항목만 추가 (원본은 `data/backups/`) | stoner 항목만 빼서 원래대로 |
| `~/.claude/skills/stoner`·`~/.codex/skills/stoner` | 스킬 링크 | 지움 |
| `~/Library/LaunchAgents/dev.stoner.*.plist` | 주기 sync·자동 report (등록한 경우) | 지움 |
| 받은 소스 폴더 | 코드. 기준 브랜치 checkout 에 둘 것 — 작업 브랜치·임시 폴더면 setup·doctor 가 경고 | 남김 |

Rust 빌드는 임시 폴더에서 하고 지움. setup 이 설치한 Rust(`~/.cargo`)는 다른 용도로도 쓸 수 있어서 남김.

## 업데이트·제거

```bash
stoner update        # Homebrew 전환 제안 또는 기존 설치 업데이트
stoner update --check   # 받지 않고 새 버전이 있는지만 확인
stoner uninstall     # 에이전트 설정의 stoner 항목·launchd·명령 링크·~/.stoner 제거. 데이터(~/.stoner/data) 삭제는 따로 물음
stoner uninstall --keep-data   # 데이터 폴더는 남김
stoner uninstall --dry-run     # 지울 항목만 보여 줌
```

새 버전 알림: 주기 sync(없으면 `top`·`status`)가 하루 한 번 소스 checkout 의 upstream(예: `origin/main`)에 stoner 소스를 바꾼 커밋이 있는지 확인하고, 있으면 `top` 머리줄·`status` 요약·`doctor` 에 `↑ 업데이트 있음 0.1.1 → 0.1.2 · stoner update` 를 보여 줌. 자동으로 받지는 않음.

업데이트 안전: stoner hook 은 모든 도구 호출마다 돌아서 소스가 변조되면 설치된 PC 에서 바로 실행됨.
- 받기 전에 실행 코드를 바꾸는 파일(hook·설치·`native/`·`scanner/`)을 `!` 로 따로 보여 주고, 터미널이면 `받을까? [y/N]` 을 물음
- `stoner config set update_channel release`: upstream 브랜치 대신 가장 새 `v*` 태그만 받음. 태그가 SSH 서명돼 있고 그 서명자가 **지금 설치된** `scripts/allowed_signers` 에 있어야 함
  (upstream 이 목록을 같이 바꿔도 통하지 않음). 서명 없음·모르는 서명자면 받지 않고 이유를 보여 줌. 기본은 `main`(예전처럼 upstream 브랜치) — 서명한 릴리스 태그와 `scripts/allowed_signers` 를 준비한 뒤 바꿀 것
- 의존성: Python 의존성 없음, Rust 는 `cargo build --locked` (Cargo.lock 고정)

hook 과 주기 sync 는 바로 새 코드로 돎. MCP 서버는 이미 떠 있는 에이전트 세션을 다시 시작해야 바뀜. `uninstall` 은 에이전트 설정에서 stoner 항목만 빼고, 소스 폴더는 그대로 둠.

## 필수와 선택

`stoner doctor` 로 언제든 다시 확인할 수 있음.

| 구분 | 항목 | 없으면 |
|---|---|---|
| 필수 | Python 3.12+, git, stoner 명령, Claude Code 또는 Codex, 작업 폴더, hook 등록 | 세션 기록이 안 남음 |
| 필수 (Codex 사용 시) | `~/.codex/config.toml` 의 `[features] hooks = true` + Codex 에서 stoner hook 신뢰 | Codex 세션 기록이 안 남음 |
| 선택 | MCP 서버 등록 (`stoner install-mcp`, Codex 에서 stoner 도구(읽기 도구 + 작업 세션의 send·ack)를 승인 없이 쓰려면 `--codex-approve`, 이미 등록돼 있어도 빠진 도구만 더함) | 에이전트가 메시지·메모·report 도구를 못 씀 (CLI 는 됨) |
| 선택 | 스킬 연결 | 에이전트가 stoner 사용법을 모름 |
| 선택 | [gh](https://cli.github.com/) | PR 상태·머지 감지·자동정리 판정 안 함, report 가 PR 본문·리뷰·바뀐 파일을 못 봄 |
| 선택 | twg (Atlassian CLI) | Jira 상태·티켓 제목 안 보임, report 가 티켓 설명·Jira 댓글·Jira 할 일을 못 봄 |
| 선택 | herdr (에이전트용 터미널 멀티플렉서) | Codex 알림·pane 이동·직접 입력 안 됨 |
| 선택 | Rust(cargo) + C 컴파일러, 스캐너 `stoner-scan` 빌드용 (아래 "Rust 스캐너") | worktree 스캔이 1.5배쯤 느림 (Python 방식으로 동작) |
| 선택 | 같은 Rust 로 hook·MCP 바이너리 `stoner-hook`·`stoner-wait`·`stoner-mcp` 빌드 (아래 "Rust hook·MCP") | hook·MCP 가 Python 으로 동작 (도구 호출마다 hook 이 20ms 쯤 더 걸리고, 세션마다 떠 있는 MCP·대기 프로세스가 각각 25~30MB 씀) |
| 선택 | 주기 sync (`stoner setup --schedule`) | `stoner sync` 를 직접 실행해야 PR·Jira 변경이 반영됨 |
| 선택 | `stoner config set jira_url https://<site>.atlassian.net/browse/` | `top` 에서 티켓을 브라우저로 못 엶 |
| 선택 | `stoner config set slack_webhook <URL>` | `report --slack` 못 씀 |
| 선택 | `stoner config set summarizer 'claude -p --model sonnet'` (`codex exec`·`gemini -p` 등 stdin 을 받는 CLI 면 됨) | `report --summarize` 요약 문단 못 씀 |

설정은 `stoner config` 로 보고 `stoner config set KEY VALUE` 로 바꿈 (`root`, `jira_url`, `slack_webhook`, `summarizer`, `lang`, `report_palette`).
report HTML 색은 기본으로 만들 때마다 팔레트 20개 중 하나를 무작위로 고름. 고정하려면 `stoner config set report_palette sage`(또는 `tokyonight`·`whitegithub` 등).
주간 report 권유: 월요일에 처음 시작하는 에이전트 세션에 `stoner report weekly --prev --open` 을 권하는 한 줄을 넣고, 에이전트가 사용자에게 전함. report 를 직접 만들지는 않음. 지난주 report 를 이미 만들었거나, `install-schedule --report weekly` 를 등록했거나, 다른 요일이면 안 보냄. 끄려면 `stoner config set report_nudge off`, 요일·시각은 `report_nudge_day`(`mon`~`sun`)·`report_nudge_at`(`HH:MM`, 그 시각 이후 첫 세션 시작 때 알림, 기본 `00:00`)로 바꿈.
표시 언어는 기본 한국어이고, `stoner config set lang en`(또는 `STONER_LANG=en`)으로 영어로 바꿈.

## herdr 서버 계속 켜 두기

herdr 탭은 모두 herdr 서버 하나의 자식이라, 서버가 죽으면 모든 탭의 에이전트가 함께 끝납니다. herdr에는 스스로 다시 켜지는 기능이 없습니다. macOS에서 `stoner install-herdr`를 실행하면 `herdr server`를 launchd에 등록해 로그인할 때 켜고, 꺼질 때마다 다시 켭니다.

- 이미 켜 둔 서버가 있으면 그대로 둡니다. 그 서버가 꺼지면 30초 안에 launchd가 이어받습니다
- `herdr server stop`은 끄기가 아니라 다시 켜기가 됩니다. 끄려면 `stoner install-herdr --uninstall`을 씁니다. launchd가 띄운 서버가 도는 중이면 모든 탭이 함께 닫히므로 `--force`가 필요합니다
- `stoner update`와 `stoner uninstall`은 도는 서버를 끄지 않습니다
- 다시 켜지면 herdr가 workspace·탭·폴더를 되살리고, 알고 있는 대화를 다시 엽니다
- stoner가 띄운 작업 세션과 디스패처는 `stoner resume-tab`으로 각자 제 탭에서, 처음 띄운 모델과 추론 강도로 돌아옵니다. 권한 확인 생략은 처음에 생략으로 띄웠고 그 폴더가 지금도 `worker_permission_bypass_dirs`에 승인돼 있을 때만 유지합니다. 기록을 읽지 못하면 기본 옵션으로, 권한을 확인하며 돌아옵니다. Codex는 승인 정책을 대화에 저장하므로 확인하는 정책을 명시해서 엽니다
- stoner가 닫은 세션, 맡은 일이 모두 끝난 세션, 다른 세션이 일을 이어받은 세션, 그새 역할을 넘긴 디스패처는 되살리지 않습니다. 일이 끝난 세션이면 대화를 다시 여는 명령을 디스패처에 알립니다
- 한 대화를 두 번 열지 않습니다. 다른 탭이나 옛 프로세스(10초 기다린 뒤), stoner가 띄우지 않은 Codex 데몬이 아직 열고 있으면 되살리지 않고 디스패처에 이어서 쓰는 법을 알립니다. 권한 확인 없이 돌던 Codex 대화를 데몬이 아직 쥐고 있는데 폴더 승인이 없어진 때도 같습니다. 열려 있는 대화는 새 정책을 무시할 수 있기 때문입니다
- 그 밖의 대화는 herdr가 직접 `claude --resume`·`codex resume`으로 엽니다. herdr 연동이 설치돼 있어야 합니다 (`herdr integration install claude`, `herdr integration install codex`)
- 등록해 두면 herdr 탭에서 사라진 작업 세션과 디스패처는 60초 동안 되살아나기를 기다린 뒤 재배정하거나 새로 띄웁니다

다시 켜져도 돌아오지 않는 것 (herdr 0.9.5에서 확인):

- 5초쯤 안에 새로 연 탭. herdr가 상태를 조금 늦게 저장합니다
- 진행 중이던 턴. 대화는 쉬는 상태로 열리고 다음 메시지를 받으면 이어집니다
- 직접 연 대화의 기동 옵션. herdr는 `claude --resume <ID>`만 실행합니다
- 직접 연 Codex 대화 가운데 데몬 하나를 같이 쓰는 것들. 모두 데몬을 처음 띄운 탭의 것으로 보고돼 마지막 대화 하나만 그 탭에서 돌아옵니다. 나머지는 `codex resume <ID>`로 다시 엽니다
- 탭에서 돌던 셸·서버·테스트

## cmux 소켓 비밀번호 (키체인)

cmux 기본값(`automation.socketControlMode: "cmuxOnly"`)은 cmux 안에서 띄운 프로세스의 소켓 연결만 받음. 백그라운드 `listen` 을 포함해 stoner 가 비밀번호로 cmux 에 닿게 하려면, 평문인 `cmux.json` 대신 macOS 키체인에 비밀번호를 둠.

stoner 에는 이 설정이 없음. 항상 cmux CLI 를 부르고, CLI 가 `--password` → `CMUX_SOCKET_PASSWORD` → cmux 설정에 저장된 비밀번호 순으로 찾음.

1. cmux 설정 → Automation 에서 비밀번호 저장 (권장). 또는 값이 어디에도 안 보이게 셸에서:
   ```bash
   security add-generic-password -U -s com.cmuxterm.app.socket-control -a local-socket-password -w "$(openssl rand -base64 24)"
   ```
   서비스·계정 이름은 cmux 바이너리의 문자열에서 가져옴. 이렇게 만든 항목을 cmux 가 읽는지는 아직 확인 안 됨
2. `~/.config/cmux/cmux.json` 을 백업하고 `"automation": {"socketControlMode": "password"}` 로 바꾼 뒤 `cmux reload-config`
3. macOS 가 cmux 의 키체인 항목 사용을 물으면 **항상 허용**. 아니면 백그라운드 호출(listen·watchdog)이 그 창을 기다리며 멈춤
4. 확인:
   - `cmux socket-status --json` 이 `"effective_mode": "password"`
   - `CMUX_SOCKET_PASSWORD` 없이 `cmux identify --json` 이 응답
   - 값은 출력하지 않고 항목만 확인: `security find-generic-password -s com.cmuxterm.app.socket-control -a local-socket-password`

되돌리려면 백업을 복원(또는 `socketControlMode` 를 `"cmuxOnly"` 로)하고 reload. CLI 가 멈추면 파일을 고치고 cmux 를 다시 시작.

참고:
- 처음 시도에서 모드를 바꾼 뒤 `cmux reload-config`·`cmux identify` 가 출력 없이 멈췄음. 원인은 확인 안 됨, 키체인 확인 창이 떠 있었을 가능성이 큼
- 비밀번호 모드는 접근 범위가 넓어짐: 비밀번호를 가진 로컬 프로세스는 누구나 cmux 를 조작할 수 있음

## Rust 스캐너

`sync`·`status`·`top` 이 worktree 를 스캔할 때 git 프로세스를 수백 번 띄우는 대신 Rust(libgit2) 실행 파일 `stoner-scan` 으로 읽음. 결과는 Python 방식과 같고, 없으면 Python 방식으로 동작함.

- `stoner setup` 이 빌드해서 `~/.stoner/venv/bin/stoner-scan` 에 넣음. Rust 가 없으면 rustup 공식 설치 스크립트로 설치할지 물어봄(`~/.cargo`). 거절하면 Python 방식
- `stoner update` 는 스캐너 소스가 바뀌었을 때만 다시 빌드. 직접 하려면 `stoner install-scanner`
- 옛 소스로 빌드한 스캐너는 쓰지 않음 (설치할 때 소스 지문을 남기고 비교함)
- 소스 폴더에서 바로 실행하지 않고 그 폴더로 복사함: macOS 에서 같은 파일이 소스 폴더 안에서는 1.6배쯤 느렸음 (보안 프로그램 영향으로 추정)
- 실행이 실패(종료코드≠0·120초 초과·JSON 오류)하면 그 호출만 Python 방식으로 넘어감. `STONER_SCAN=python` 이면 끔, `STONER_SCAN_BIN=<경로>` 로 다른 빌드 지정
- `stoner clean` 이 worktree 를 지우기 직전 다시 확인하는 단계는 항상 git 명령을 씀
- `stoner uninstall` 은 `stoner-scan` 을 지우고 Rust 자체는 남김

## Rust hook·MCP

에이전트 세션마다 늘 떠 있거나 자주 도는 세 가지를 Rust 로 처리함. 결과는 Python 과 같고(비교 테스트 `tests/test_native_compare.py`), Rust 가 처리 못 하는 요청은 같은 실행 환경의 Python(`~/.stoner/venv/bin/python`)에 그대로 넘김.

| 바이너리 | 대신하는 명령 | Rust 가 직접 처리 | Python 에 넘김 |
|---|---|---|---|
| `stoner-hook` | `stoner hook <agent>` (도구 호출마다) | 이미 기록된 세션의 기록·PR 기록·대기자 내림·대기 메시지 주입 | 첫 기록(ps 로 에이전트 pid·버전 찾음)·끝난 세션 되살림·주간 report 권유 확인(다음 확인 시각이 지났을 때만, 한 주에 한 번 정도)·예상 밖 입력 |
| `stoner-wait` | `stoner hook-wait claude` (Claude Stop 때 떠서 최대 7일 대기) | 대기·깨우기 전체 | 인자·환경변수가 예상과 다를 때 |
| `stoner-mcp` | `stoner mcp` (세션마다 하나) | initialize·tools/list, `inbox`·`ack`·`memo`·`memos`·`memo_edit`·`memo_done`, `send`(살아 있는 Claude 외 세션이 없을 때) | `who`(세션 생존 판정은 Python 한 곳에서만)·`status`·`report`·`search`(대화 검색 색인을 읽고 갱신함)·`bug_draft`, Claude 외 세션에 알림이 필요한 `send`, 오류 경로(없는 메모·알 수 없는 도구 등) |

- 세 바이너리 모두 DB 가 없거나 DB 스키마 버전이 빌드할 때와 다르면 Python 에 넘김 → Python 이 DB 를 만들거나 마이그레이션한 뒤부터 Rust 가 처리
- 문구·MCP 도구 정의의 정본은 `src/stoner/shared/*.json` 하나. Python 은 읽고 Rust 는 빌드할 때 넣음
- hook 등록 명령은 바이너리가 있으면 Rust, 없으면 Python 을 실행함: `[ -x …/stoner-hook ] && exec …/stoner-hook claude || exec …/stoner hook claude`. 바이너리를 지우거나 새로 빌드해도 에이전트 설정을 고칠 필요 없음
- MCP 등록 명령은 바이너리가 있으면 `~/.stoner/venv/bin/stoner-mcp`, 없으면 `stoner mcp`. `stoner setup`·`update`·`install-scanner` 가 이미 등록된 명령을 지금 상태에 맞게 바꿈 (Claude 는 지우고 다시 등록, Codex 는 `config.toml` 의 command·args 만)
- 소스·문구 JSON·DB 스키마가 바뀌면 다시 빌드. 다시 빌드를 못 하면(Rust 없음·빌드 실패) 옛 바이너리를 지워 Python 으로 동작
- Python 을 못 찾으면 hook 은 기록만 건너뛰고(`hook-errors.log`) 에이전트를 막지 않음. MCP 는 넘겨야 하는 요청에 JSON-RPC 오류로 알림

실측 (Apple M4 Pro macOS, 중앙값):

| 항목 | Python | Rust |
|---|---|---|
| hook 빠른 경로 (등록 명령 그대로, sh 포함) | 31.8ms · CPU 20.6ms | 11.5ms · CPU 4.9ms |
| hook 메시지 주입 | 41.4ms · CPU 30.5ms | 3.6ms · CPU 2.8ms |
| hook 최대 메모리 | 16.7MB | 3.5MB |
| MCP 시작 (initialize 응답까지) | 51ms | 4.9ms |
| MCP 대기 메모리 (RSS) | 30.8MB | 5.2MB |
| hook-wait 대기 메모리 (RSS) | 24.6MB | 4.7MB |
| hook-wait CPU (10초 대기) | 40~50ms | 10ms |

Python 에 넘기는 경로(hook 첫 기록·되살림, MCP `who`·`status`)는 Rust 시작 비용만큼 5~40ms 더 걸림.

## 문제 제보

stoner 는 오류와 느린 처리를 데이터 폴더의 `incidents.jsonl` 에 *사건* 으로 남김 (hook·MCP 도구·listen·처리 못 한 CLI 오류, 느림 = hook 800ms·MCP 도구 3초·listen 메시지 1건이나 관리 1회차 5초 이상 — `incident_slow_hook_ms`·`incident_slow_mcp_ms`·`incident_slow_listen_ms` 로 조정, 0 이면 끔). `stoner doctor` 에 최근 사건이 보임.

- `stoner bug "무슨 일이 있었나"` — 버전·커밋·설치 방식·OS·Python·Rust native·에이전트·설정 **키 이름**·최근 사건·로그의 오류 줄로 이슈 초안을 만들고, 토큰·설정값·stoner 밖 경로·사용자/호스트 이름·이메일·대화 ID·지갑·티켓 키를 가려 내 레포·폴더·회사 이름(worktree 폴더, `prod_guess` 레포, git 이메일 도메인, `bug_mask_words`)도 가려 `bug-drafts/` 에 저장(최근 30개만)하고 올릴 레포와 본문 전체를 보여 줌. `y` 면 `gh` 로 등록, `e` 면 초안을 먼저 고침. 설정 키는 알려진 키만 이름으로, 동적 키는 개수로(`prod_guess.* (16)`). 에이전트가 `stoner bug` 를 실행하면(`--dry-run`·`--list`·`--clear` 제외) 늘 권한 확인을 받음. 같은 사건의 이슈가 있으면 새로 만들지 않고 댓글을 제안. `gh` 가 없거나 로그인 안 됐으면 칸을 미리 채운 이슈 양식을 브라우저로 엶.
- `stoner bug --incident <지문>` — `doctor` 에 보이는 사건 하나를 제보. `--dry-run` 은 초안만. 터미널이 아니면(에이전트·스크립트) 초안만 만들고, 등록은 늘 사람이 함.
- `stoner bug --list [-v]` — 지문별로 묶은 사건, `stoner bug --clear <지문>` — 해결 표시.
- 텔레그램: `/bug <설명>` 이 올릴 레포와 가린 본문(2,500자까지, 나머지는 `[본문 보기]`, 에이전트 초안은 에이전트가 쓴 설명을 따로 보여 줌)을 `[이슈 올리기] [본문 보기] [취소]` 와 함께 보냄 (등록은 버튼으로만, 같은 사건 이슈가 있으면 `[그 이슈에 댓글]` 로 물음). 초안·gh 는 listen 의 작업 스레드에서, `/bug` 만 보내면 최근 사건 고르기. 에이전트는 MCP `bug_draft` 로 요청하고 올리기는 사용자가 함. `stoner config set incident_notify new` 면 새 사건마다 한 번 `[제보]` 버튼과 함께 알림.
- 보안 문제로 보이는 설명은 등록하지 않음 — [SECURITY.md](../SECURITY.md) 를 따를 것. `bug_repo` 로 올릴 레포를 바꿈 (기본 `bitg4after/stoner`).

## 운영체제

- 기본 기능(sync·status·top·report·clean·메시지·메모·MCP)은 macOS 와 Linux 에서 동작
- macOS 에서만 되는 것: 주기 sync·report 자동 생성(launchd), `top` 의 링크 복사(`pbcopy`)·브라우저 열기(`open`). `report --open` 은 Linux 에서 `xdg-open` 으로 엶
- herdr·cmux 연동은 해당 도구를 쓰는 경우에만
