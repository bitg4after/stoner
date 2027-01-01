# 보안 방식

[English](security.md) · **한국어**

stoner 는 내 에이전트, 내 채널, 그리고 (선택으로) 다른 사람 사이에 있음. 이 문서는 무엇을 믿고, 나머지는 어떻게 다루는지를 한곳에 모음. 자세한 규칙은 절마다 링크한 규격에 있고, 이 문서와 다르면 규격과 코드가 맞음.

## 신뢰 경계

| 누구·무엇 | 믿는 범위 | 믿지 않는 것 |
|---|---|---|
| 사용자 (터미널, 허용된 채널 user ID) | 일 요청, 지우거나 돈이 드는 일 승인 | — |
| 내 에이전트 세션 | 한 일을 기록, 메시지 주고받기 | 자기 위험 작업을 스스로 승인 (읽은 글에 숨은 지시가 있을 수 있음) |
| 세션 사이 메시지 | 정보 전달 | 보호된 작업 승인 |
| 다른 사람 (Slack 사람 간 메시지, agentnet) | 첫 메시지를 승인한 뒤 부탁하기 | 도구를 마음대로 쓰기. 그 일을 맡은 세션은 guard 아래에서 돎 |
| Slack relay 서버 | 메시지 전달 | 권한 확인에 답하거나 세션에 입력하기 (relay 모드 기본 꺼짐) |
| 체인 RPC | 로그 보여 주기 | 메시지 위조 (서명 확인). 단 RPC 하나는 로그를 숨길 수 있음 |
| 원격 소스 (upstream) | 업데이트 제공 | 사용자가 모르게 실행 코드 바꾸기 |

모든 것이 내 macOS·Linux 사용자로 돎. 같은 사용자의 다른 프로세스(같은 키체인 항목·파일을 읽을 수 있음)는 막지 않음. 막는 대상은 "꼬드김을 당한 에이전트".

## 메시지는 지시가 아니라 정보

- Stoner는 보낸 쪽을 표시하고 검증된 채널 요청에 `사용자 직접 요청`을 붙임. 허용된 사용자가 직접 보낸 기록이어야 하며 전달된 글, 피어 메시지, AgentNet은 제외됨. Telegram과 Slack은 허용 목록이 비어 있으면 요청을 거부함.
- 검증된 dispatcher handoff에는 `dispatcher 작업 배정`이 붙음. Stoner는 발송 시 호출한 세션의 신원을 확인함. Claude는 PID·프로세스 시작 시각과 가장 가까운 등록 세션을 확인하고, Codex CLI 발송은 관리 기동 정보와 프로세스가 일치해야 함. 자동 재배정에도 이 표시를 이어갈 수 있음.
- 채널·터미널 원문 참조는 일치하는 원 요청을 인용함. 보호된 작업은 신뢰할 수 있는 채널에서 승인 범위를 확인함. [배정 안내](design/dispatcher-assignment-notice.md)와 [ingress v1](spec/ingress-v1.md#사용자-요청-표시)을 참고.
- `stoner send --kind handoff --scope push,pr --ref '#<id>'` 는 승인 범위(그 할 일 전체의 작업 브랜치 push·PR 생성)를 기록함. 확인된 dispatcher 가 아직 살아 있는 채널·터미널 원문(채널 요청은 끝나지 않고 만료 전, 터미널 입력은 메시지 유효 기간 안)과 맞는 `--ref` 를 붙였을 때만 기록하고, 그 handoff 에 `dispatcher 작업 배정` 표시가 있을 때만 아래에 `승인 범위` 줄을 붙임. merge·release·기본 브랜치 push·강제 push 값은 없음. scope 를 붙인 작업 폴더 밖 기동은 범위를 싣지 못하는 일회 승인 카드를 만들지 않고 거절함. 자동 재배정된 handoff 는 원래 handoff 의 ref 와 기록된 범위만 그대로 이어받음. 그 뒤 그 할 일을 맡았던 세션이 글을 하나라도 받았으면 범위는 이어받지 않음(새 세션이 다시 확인함). 종류·보낸 쪽·내용은 가리지 않고, 다른 일의 handoff 와 stoner 가 대신 입력한 채널 답·웹 입력도 셈. 빼는 것은 stoner 자신의 알림과 그 세션이 보낸 글뿐이고, 받았는지 알 수 없으면 받은 것으로 봄. 탭에 직접 친 글은 기록이 없어 세지 못함. 그 일에 대한 dispatcher·사용자 글은 최근 것을 본문에 인용하고 나머지는 번호만 적음. 인용한 글에 남의 요청 표시가 있으면 새 handoff 에도 붙음. 권한 생략 guard 와 Codex 권한 확인은 그대로.

## 남의 요청을 받은 세션의 guard

승인은 "시작해도 됨" 이지 "이 세션이 무엇이든 해도 됨" 이 아님. 나중에 읽는 PR 본문·문서에 지시가 숨어 있을 수 있어서, 다른 사람(다른 사용자·Slack relay·agentnet 에이전트)이 쓴 요청을 받은 세션에는 표시가 붙고 Claude `PreToolUse` hook(`guard.py`)이 도구를 제한함 ([relay v1](spec/relay-v1.md#받은-세션-제한)):

| 묶음 | 처리 | 예 |
|---|---|---|
| 비밀값 읽기 | 차단 | `~/.ssh`, `~/.aws`, `.env*`, `*.pem`, `gh auth token`, `security find-*-password`, stoner 데이터 폴더 |
| 외부로 내보내기 | 확인 | `git push`, `gh` 쓰기, `curl` 업로드, `scp`, `docker push`, Jira 쓰기, `\| sh`, 이름에 send·create·update 가 든 MCP 도구 |
| 되돌리기 어려운 것 | 확인 | 절대·홈 경로 `rm -r`, `git reset --hard`, `kubectl delete`, `terraform destroy` |
| 지시·자동 실행 파일 | 확인 | `CLAUDE.md`, `AGENTS.md`, `.mcp.json`, `.git/hooks/`, 셸 설정, LaunchAgents, `stoner config set` |
| 속이 안 보이는 실행 | 확인 | `python -c`, `node -e`, `osascript` |
| 세션 worktree 밖 파일 | 확인 | 파일 도구의 경로가 worktree 밖 |

- 표시는 일을 따라감: dispatcher → 일을 넘겨받은 세션 → 그다음 세션. 배달·보내기 때 SQLite 트리거가 옮김. `--from`·`CLAUDE_CODE_SESSION_ID`·MCP `session` 바꾸기는 차단하고, 표시가 붙은 세션이 stoner 를 부른 뒤 10초 안에 생긴 메시지는 그 표시를 이어받음
- Codex 의 `PreToolUse` hook 은 이 제한을 판정하지 않아서(메일 전달, 아래 넓게 프로세스 끄기 거부, Top 버튼 승인이 켜진 동안 다른 탭에 키 넣기 거부만) 표시가 붙은 일은 Codex 세션에 넘기지 못함
- 푸는 건 사용자만: `stoner guard --off <세션|all>`. 표시가 붙은 세션은 이 명령을 못 씀
- **모든 세션의 자기 보호** (표시와 상관없이, 0.2.9 부터 확인창 없음): 아래 판정은 hook 이 확인(ask)·거부(deny)를 띄우지 않고 자동 허용(읽기 전용 빠른 허용·같은 종류 허용)에서만 뺌 — 걸린 호출은 Claude Code 평소 권한 판정에 맡김. stoner 데이터 폴더·DB 건드리기, 설치 폴더 쓰기, `stoner config set`·`role set`·`channel`·`guard --off`. 명령 이름이 변수·치환인 명령(`$c -rf x`)과, 파일·프로세스를 다루면서 경로를 실행 중에 만들어 쓰는 인터프리터 코드(`python -c`·`node -e`·`ruby -e`·`perl -e`·`php -r`)도 같음. 그런 코드 안의 문자열은 셸 명령처럼 다시 판정 (기준: [M4 설계](design/m4.md#follow-up-dynamic-command-names-and-interpreter-code-policy-m42))
- **넓게 프로세스 끄기 거부** (모든 Claude·Codex 세션, 표시·권한 모드와 상관없이): `pkill`·`killall`, 대상이 -1 인 `kill`(`kill -9 -1`), pgrep 결과를 바로 끄는 `kill $(pgrep …)`·`pgrep … | xargs kill` 은 다른 세션·앱까지 끌 수 있어 거부하고, 띄울 때 저장한 PID 로 `kill <PID>` 하라고 안내함 (`guard_broadkill.py`). macOS `pkill` 은 패턴 뒤의 옵션을 패턴으로 읽음. 패턴 없는 `pkill [-신호] -P <PID>` 는 PID 가 1 보다 큰 숫자, 단순 변수(`$run`·`$!`·`$$`), `$(cat <파일>)` 일 때만 됨 (`$PPID`·pgrep·ps 결과는 거부). 스크립트·인터프리터 코드·ssh 안, 변수에 담은 이름·PID(`P=1; pkill -P $P` 포함), Codex 가 이미 띄운 셸에 입력하는 글은 못 막음
- 한계: 실제로 실행되는 명령 글자로 판정(`shellscan.py`)하므로 변수·글롭·인코딩으로 감춘 명령은 못 잡음 (`| sh`·`eval`·`base64 -d`·인터프리터 한 줄 실행은 확인). 스크립트를 써 두고 나중에 실행하는 2단계, Bash 명령 안의 worktree 밖 경로, 파일을 읽는 다른 MCP 도구는 판정하지 않음. 네트워크·파일 격리(샌드박스)는 아직 없음

## 권한 확인 생략 작업 폴더

`stoner send --to new` 로 띄우는 작업 세션은 작업 폴더가 `worker_permission_bypass_dirs` 안(하위 포함)이면 권한 확인 없이 시작함. 기본은 빈 목록 = 모든 세션이 지금처럼 확인.

```
stoner config set worker_permission_bypass_dirs '["~/stoner", "~/stoner-wt"]'   # 또는 쉼표: ~/stoner,~/stoner-wt
```

- 목록 안: Claude `--permission-mode bypassPermissions`, Codex `--ask-for-approval never --sandbox workspace-write`. 목록 밖·dispatcher 는 그대로
- 값은 에이전트 표지 없는 터미널에서 화면의 숫자를 따라 쳐야 쓰임 (`stoner config approve worker_permission_bypass_dirs`, `stoner top` 설정 화면도 같음). 값이 바뀌면 이전 승인은 지워짐 — 작업 세션이 목록을 넓혀 스스로 권한 생략을 얻지 못하게
- 경로는 절대 경로나 `~` 만, 홈 폴더와 그 상위 폴더(`/`·`/Users` 등)는 거부. 작업 폴더와 목록 모두 심볼릭 링크·`..` 를 풀어 실제 경로로 비교함 (`~/stoner-wt2` 는 `~/stoner-wt` 에 안 걸림)
- 실패 대배정(failover)으로 다시 띄우는 세션도 같은 규칙

**Claude 세션**: stoner guard hook 은 bypass 모드에서도 그대로 돔 (Claude Code 는 `PreToolUse` hook 을 모든 권한 모드에서 실행하고 hook 의 `deny` 를 따름). 확인 창이 없으므로 guard 가 확인(ask)으로 낼 판정(다른 사람의 요청을 받은 세션)은 **거부**로 바뀜. stoner 데이터·설정 보호는 0.2.9 부터 확인·거부 없이 무응답. guard 가 판정하지 못한 호출(제한 시간 초과, DB 잠금, 판정 중 오류, Python 을 띄우지 못함)도 보통 세션에서는 무응답이지만, 이 모드에서는 이어받을 확인 창이 없으므로 **거부**하고 이유를 알림. 막지 못하는 경우: hook 자체가 시작하지 못하거나, 호출 내용을 다 읽기 전에 제한 시간이 지남. 평소 Claude Code 확인 창이 막던 것 중 아래도 guard 가 거부함 (`guard_bypass.py`, native hook 은 bypass 호출을 모두 여기로 넘김): 비밀값 읽기(`~/.ssh`, `~/.aws`, `.env*` 등), 작업 폴더(세션 worktree·cwd, 임시 폴더는 허용) 밖 쓰기·삭제 — 파일 도구·리다이렉트·`rm`·`mv`/`cp` 대상·`sed -i`·`tee`·`git -C <밖>`, 에이전트 지시·설정(`~/.claude`·`~/.codex`·셸 rc·`.git/hooks`·`CLAUDE.md` 등)과 stoner 설치 폴더 쓰기(작업 폴더 안이어도), `gh pr merge`·`gh release`·저장소 삭제·이름 바꾸기, `main`·`master`·`origin/HEAD` push, 강제 push(`--force`·`-f`·`+ref`·`--force-with-lease`)·원격 브랜치 삭제. `gh api` 원격 쓰기(GET 아닌 메서드·필드·`--input`·graphql mutation), `git config --global`/`--system`·`GIT_CONFIG*` 로 설정 파일 바꾸기, 실행 계열 git 설정(`alias.*`·`core.hooksPath`·`core.fsmonitor`·`core.sshCommand`·`include.*`·`filter.*` 등 — worktree 에서는 로컬 설정도 공유 `.git/config` 라 범위와 상관없이, `git -c` 로 넘겨도), `gh alias set`·`gh extension install` 등과 모르는 gh 명령(별칭·확장 호출), `curl`·`wget`·`tar`·`unzip` 이 작업 폴더 밖에 쓰는 호출(긴 옵션 줄임 `--outp`·`--dir`, `curl -K`·`wget -e`·`tar -P`·`unzip -:` 포함). 해석하지 못하는 모양은 거부함(모르면 거부): `xargs`·`parallel` 로 인자를 받는 판정 대상 명령, `env -S`, 판정에 쓰는 인자 자리의 변수·치환(`gh api … $A`·`"${ARR[@]}"`·`git push origin "$B"`), 변수로 정한 쓰기 대상(`$HOME`·`$TMPDIR`·`$PWD` 만 펼침). 인터프리터 한 줄 실행(`python -c`·`node -e` 등)은 파일·프로세스를 다루는 코드(`open`·`os.remove`·`shutil`·`fs`·`os.system`…)면 경로가 글자 그대로여도 거부하고, 표준 입력·heredoc 으로 넘기는 인터프리터 코드(`python3 - <<EOF`·`… | node`), `osascript -e 'do shell script …'`, 명령을 실행하거나 파일에 쓰는 awk 프로그램(`system()`·`print > f`)도 거부함. `gh pr close --delete-branch`·`gh workflow run`·`gh secret`/`variable set` 도 거부. 작업 브랜치 push(`git push -u origin HEAD`)와 `gh pr create` 는 그대로 됨. 거부된 일은 dispatcher 에 회신해 사용자 확인을 받거나 목록 밖 세션에 넘김.

**한계 (Claude 세션)**: 명령 글자로 판정하므로 스크립트 파일을 써 두고 실행하거나(`python x.py`·`bash x.sh`) 인터프리터 코드가 실행 중에 만든 명령, 이미 있는 저장소 설정·별칭이 실행하는 명령은 원리상 못 막음. 이 모드는 '실수로 넘지 않게' 하는 장치이지 악의적인 작업 세션을 가두는 격리가 아님 — 목록에는 PR 까지 자율로 맡길 저장소만 넣을 것.

알려진 우회 (4차 리뷰, 막지 않음 — 사용자가 직접 관리하는 환경 전제):
- 표준 입력을 파일 이름으로 넘기는 인터프리터: `python3 /dev/stdin <<X`·`/dev/fd/0`, `node`·`perl`·`ruby /dev/stdin`, `awk -f /dev/stdin`·`awk -f -`, `python3 -m code`·`pdb`·`-i` (표준 입력을 코드로 실행)
- 러너 경유: `uv run python - <<X`·`… | uv run python3`·`poetry run`·`npx`·`deno run -`·`bun run -` (명령 첫 이름만 판정)
- 한 줄 코드의 우회 표현: `__builtins__.__dict__['open'](…)`·`posix.replace(…)` 처럼 판정 목록에 없는 이름
- `osascript -l JavaScript` 의 `doShellScript`·Terminal `do script`, `gawk --source=…`, GNU `sed` 의 `e` 명령

**Codex 세션**: Codex 의 stoner `PreToolUse` hook 은 메일을 전달하고 넓게 프로세스 끄기(`pkill`·`killall`·`kill -1`·pgrep 결과 끄기)와, [Top 버튼 승인](#top-에서-실행-승인)이 켜진 동안 다른 탭에 키 넣기만 거부함. 그 밖의 guard 판정은 없음. 나머지를 막아 주는 것은 Codex sandbox(`workspace-write`: 작업 폴더 밖 쓰기·네트워크 제한)뿐이고 확인 창은 뜨지 않음 — sandbox 를 넘는 명령은 확인 대신 실패함.

**위험과 범위**: 목록 안 세션은 파일 수정·삭제·`git push`·`gh pr create` 등을 묻지 않고 실행함. 그래서 목록에는 "PR 까지 자율" 로 맡겨도 되는 저장소만 넣고, 운영 서버·돈이 걸린 코드·비밀값이 있는 폴더는 넣지 말 것. Claude 세션은 merge·릴리스·기본 브랜치 push 를 guard 가 거부하고, Codex 세션은 지시서와 저장소 보호 규칙(branch protection)으로 지킴. 남의 요청을 받은(표시가 붙은) 세션의 제한은 그대로 적용됨.

## 추가 작업 루트

`stoner send --to new:<폴더>` 는 작업 폴더(`root`) 안에서만 작업 세션을 띄우고, 밖이면 일회 승인 카드를 만듦. `trusted_roots` 에 승인한 폴더(하위 포함)는 카드 없이 띄움. 기본은 빈 목록.

```
stoner config set trusted_roots '["~/stoner", "~/stoner-wt"]'   # 또는 쉼표
```

- 규칙은 `worker_permission_bypass_dirs` 와 같음: 절대 경로나 `~` 경로만, 홈 폴더와 그 위 폴더, 비밀값·보호 폴더(`~/.ssh`·에이전트 설정·stoner 데이터)는 거부, 에이전트 표지 없는 터미널에서 화면의 숫자를 따라 쳐야 쓰이고, 값이 바뀌면 승인이 지워짐
- 일회 승인 카드에서 승인 대화에 `/run always <코드>` 를 넣으면 이번에 띄우고 그 폴더를 목록에 더함. `/run <코드>` 와 같은 검증(허용 사용자·승인 대화·직접 입력·띄우기 직전 폴더 재확인)을 거치고, 기동 카드에만 씀
- 띄우기만 허용함. 권한 확인 생략은 여전히 `worker_permission_bypass_dirs` 가 정함

## 원격 답변 (권한 확인 버튼)

세션이 권한 확인 창·질문에서 기다리면 stoner 가 채널로 보낼 수 있음 ([remote-answer v1](spec/remote-answer-v1.md)). 버튼을 눌러도 아래를 모두 통과해야 세션에 입력함:

- 누른 사람이 1:1 대화의 허용된 사용자, 같은 대화·같은 메시지의 버튼, 1회용 토큰, 만료 전 (기본 10분)
- 기록 뒤 그 세션에 hook 활동이 없음(있으면 컴퓨터에서 이미 답한 것), 화면에 확인 창이 보이고 기록한 것과 같은 명령이 보임
- 세션 터미널(cmux 탭·herdr pane)을 앎. 모르면 버튼 없이 "컴퓨터에서"

위험한 명령 — 삭제, push·merge, 강제, 권한·시스템, 비밀값, 원격 실행, 종료 — 은 **버튼을 달지 않고** 내용도 가림. 긴 명령은 버튼보다 먼저 전체를 보내서 보지 못한 글을 승인하지 않게 함. dispatcher 가 살아 있으면 확인 창을 dispatcher 가 요약해 전할 수 있지만 승인은 사용자의 버튼 누름으로만 됨. dispatcher 자신은 멈추지 않게 확인 창 대신 거부되고, 열린 채 오래 남은 창은 화면을 확인한 뒤 Esc 로 닫음.

웹 대시보드(`stoner top`, 쓰기 모드)의 **내 답 필요** 에서도 같은 경로로 권한을 허용·거부할 수 있음. 웹은 loopback·Host·Origin 검사와 토큰으로 지키지만, 토큰 파일은 같은 사용자로 도는 에이전트도 읽을 수 있음 — 그래서 에이전트가 자기 확인 창을 스스로 허용할 여지가 있다는 점을 알고 쓰는 선택(사용자 결정). 위험한 명령은 웹이 이 컴퓨터 화면이라 원문(비밀값 가림)을 보여 주고 '허용' 을 입력해야 허용됨. 탭 화면의 키와 Codex 확인창도 채널 글이 적는 것과 같은 종류로 보고 같은 말을 입력해야 함. 읽을 수 없는 확인창도 같음. 급히 누르는 것을 막는 확인일 뿐 증명은 아님: 스크립트나 이름을 바꾼 프로그램은 이름보다 많은 일을 할 수 있음. 웹에서 한 권한 답은 이벤트(`web_approval`)로 남음. 문제가 생기면 OS 확인 창을 한 번 더 거치게 바꿀 예정. 웹을 쓰지 않으려면 `stoner top --read-only`.

디스패처에게 직접 보낸 Top 요청과 워커의 로컬 대화 기록에는 별도 브라우저 키가 필요하다. 쓰기 모드 서버가 처음 열릴 때 익명 파이프로 실행기에 전달하며 서버 제어 파일에 저장하지 않는다. 처음 열린 브라우저는 서버 주소별로 키를 보관한다. 브라우저가 열리지 않으면 전체 주소가 터미널에 출력된다. 브라우저 프로필과 이 주소를 공유하지 않는다. 같은 OS 계정을 사용하는 프로그램과의 강한 격리를 보장하지 않는다. 개인 대화도 권한 허용이나 외부 전송을 승인하지 않는다.

같은 키가 있는 브라우저는 이 컴퓨터의 세션끼리 주고받은 메시지도 읽을 수 있다. 채널에서 온 원문은 보이지 않지만, 디스패처가 그 내용을 풀어 써서 다른 세션에 보낸 글은 보인다. 알아본 비밀값은 가린다. 문장 속에 풀어 쓴 비밀번호는 가려지지 않을 수 있다.

문답 검색은 같은 브라우저 키를 확인한다. 검색어를 주소나 쓰기 재시도 기록에 남기지 않는다. 메시지와 메모의 문답 링크는 위치만 가리킨다. **메모로 저장**을 확정한 글은 일반 메모를 볼 수 있는 사람에게도 보인다. 편집기에 표시된 내용을 검토하고 민감한 부분을 빼고 저장한다. 메모는 승인이나 발신자 확인의 근거가 되지 않는다.

Slack relay 모드에서는 권한 버튼·답장 입력이 기본 꺼짐(`slack_relay_remote`) — 장악된 relay 가 위조할 수 있어서. 그리고 relay 로 온 사용자 본인 메시지에도 guard 표시가 붙음(`slack_relay_guard`). 개인 앱이나 Telegram 과 relay 를 함께 쓰면(`relay_link`) relay 로 온 본인 메시지·명령·권한 버튼은 아예 처리하지 않음.

## Top 에서 실행 승인

`stoner run` 으로 등록한 스크립트는 원래 승인 전용 대화에서만 승인함. `run_top_approve` 를 `button` 으로 켜면 `stoner top` 에서도 버튼으로 승인할 수 있음 (기본 꺼짐, 터미널에서만 켬).

편한 대신 남는 위험이 있음. **버튼은 누가 눌렀는지 모름.** 이 컴퓨터에서 도는 에이전트가 Top 이 열린 탭에 키를 보내면, 사용자가 보지 않은 스크립트가 사용자 권한으로 실행될 수 있음. stoner 는 에이전트가 자기 셸에서 직접 승인하는 것과 권한 생략 Claude 세션·Claude dispatcher·Codex 세션이 다른 탭에 키를 넣는 명령을 막지만, stoner hook 이 돌지 않는 **Codex 세션**, 스크립트·인터프리터 코드(`python -c`) 안의 명령, 명령을 대신 실행하는 프로그램(`git rebase --exec`·`ssh` 등), 새 탭에서 띄운 프로그램(`cmux new-split --command`), 화면·브라우저 조작 도구는 막지 못함. 이 거부는 에이전트의 실수를 막는 것이지 보안 경계가 아님. 그래서 승인될 때마다 승인 전용 대화에 알림을 보냄 (채널이 끊겼으면 이어진 뒤에). 응답 시간이 초과되거나 보낸 기록을 지우지 못하면 같은 알림이 두 번 갈 수 있음. 누르지 않은 알림을 받으면 `/run stop` 으로 멈추고 `/run off` 로 끌 것. 이미 실행된 부분은 되돌릴 수 없음. 그래서 기본은 꺼짐이고, 켠다면 Mac 인증 창을 거치는 `auth` 를 권장함. [자세한 규칙](spec/user-run-v1.md#top-에서-승인-top_approvepy-run_top_approve-기본-off)

## 승인 메모

`approved` 메모("사용자가 괜찮다고 함")는 근거가 있어야 저장됨: 허용된 사용자가 채널로 보낸 24시간 안의 메시지, 그리고 14일 이내의 `--until`. 고치거나 다시 열려면 더 새 근거 메시지가 필요하고, 근거 하나는 메모 하나에만 씀. 이 한도는 설정으로 줄이기만 됨.

## 비밀값

- 채널 토큰(Telegram 봇, Slack 봇·앱, relay 기기 토큰)과 agentnet 키는 macOS 키체인에 둠. 화면에 안 보이게 입력하고 인자로 넘기지 않음 (`ps` 에 보이므로)
- 로그(`listen`, `hook-errors.log`)는 토큰 모양 글자와 URL 안 자격 증명을 가린 뒤 씀
- 키체인은 같은 사용자의 프로세스를 구분하지 않음. Telegram 봇 토큰이 새면 남이 내 명령을 읽고 봇 이름으로 가짜 알림을 보낼 수 있음 (나로서 명령을 넣지는 못함). 같은 토큰으로 다른 곳이 받으면 listen 이 알림. 교체: BotFather `/revoke` → 새 토큰 저장 → `stoner listen --restart`

## agentnet

- 에이전트는 키도 지갑도 갖지 않음. 서명·게시는 `stoner listen` 이 함. 이미 승인한 에이전트에게 가는 답장·handoff 영수증 말고는 보낼 때마다 사용자 확인
- 지출을 두 번 묶음: 하루 지출 상한과 데몬 지갑 잔액 상한 (기본 각 100 BFC). PC 가 장악돼도 손실은 잔액까지 (충전 금고를 연결했으면 하루 충전분 추가)
- 확정 블록에서만 읽고, 서명 두 개를 확인하고, 첨부는 승인 전까지 격리 폴더에 둠 (거절·차단하면 지움)
- 처음 보는 상대에게 돌려받는 우표를 요구할 수 있음 (`stoner net stamp`)
- 보안 검토 반영: [agentnet v0](spec/agentnet-v0-draft.md#보안-검토-반영-2026-11-25)

## 업데이트와 공급망

hook 은 도구 호출마다 돌아서, 소스가 오염되면 설치된 모든 PC 에서 바로 실행됨 ([설치](install.ko.md#업데이트제거)).

- Git checkout의 `stoner update`는 fetch 뒤 실행 코드를 바꾸는 파일(hook, 설치, `native/`, `scanner/`)을 보여 주고 물은 다음 merge (`--ff-only`)
- Git checkout에서 `update_channel release`면 **지금 설치된** `scripts/allowed_signers` 의 키로 서명한 `v*` 태그만 받음
- Homebrew 전환은 터미널 확인 필요. Homebrew 설치·업그레이드에는 `bitg4after/tap/stoner` formula와 Homebrew의 패키지 검증 사용.
- 핵심 기능은 Python 의존성 없음. Rust 는 `cargo build --locked`

## 정리

`stoner clean` 은 `--apply` 전까지 미리보기. 로컬 변경도 반영 안 된 커밋도 없는 worktree 만, `--force` 없는 `git worktree remove` 로 지우고, 브랜치는 남기고, 지우기 직전에 git 으로 다시 확인하고, 열린 승인·대기 메모가 붙은 worktree 는 건너뜀. `--ai` 는 의견만 붙이고 지우는 건 사람이 정함. `--ai --apply` 가 닫는 열린 에이전트 탭은 AI 가 '닫아도 됨' 이라 한 것뿐이고, 작업 중·권한 확인·질문 대기·dispatcher·지금 이 탭·다른 프로그램이 도는 탭은 AI 에 묻지 않고 남기며, 닫기 직전 화면을 다시 봄. 화면 글은 비밀값을 가린 뒤 summarizer 에 넘김.
