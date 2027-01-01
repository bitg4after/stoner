# 권한 확인·질문 대기 원격 해소 v1

Claude 세션이 권한 확인 창이나 질문에서 멈추면 Telegram 으로 알리고, 버튼·답장으로 그 자리에서 답한다.
코드: `src/stoner/remote.py` (hook·listen 양쪽), 채널: `channels/telegram.py`.

## 흐름

```
Claude ──PermissionRequest hook──▶ remote_ask (recorded: 무슨 도구·명령인지)
       ──PreToolUse(guard ask)──▶ remote_ask (recorded, 같은 창이면 PermissionRequest 와 한 행)
       ──Notification hook───────▶ queued   (확인 창이 6초 넘게 그대로 / 입력 대기)
stoner listen ──flush──▶ (dispatcher 가 살아 있으면) dispatcher 에 넘김     (forwarded, 아래 "dispatcher 중계")
stoner listen ──flush──▶ Telegram 메시지 + [허용][거부] 또는 보기 버튼        (sent)
Telegram 버튼 ──▶ listen 확인 ──▶ 세션 터미널(cmux 탭·herdr pane·Orca 터미널)에 키 입력 ──▶ 메시지를 결과로 바꾸고 버튼 내림 (done)
Telegram 답장 ──▶ listen 확인 ──▶ 세션 입력창에 입력·전송 (사용자 말 그대로)              (done)
```

- hook 은 Python 전용 `stoner hook-notify claude` (`entry.py` 가 CLI 를 거치지 않고 바로 실행). 출력 없이 끝나므로 결정을 내리지 않음 → 컴퓨터 화면에는 평소처럼 확인 창이 뜨고, 컴퓨터에서 답하면 그것으로 끝
- `PermissionRequest` 는 동기(timeout 5초), `Notification` 은 async
- stoner guard 가 PreToolUse 에서 `ask` 를 낸 창(`사용자 확인 필요 …`)에는 PermissionRequest 가 오지 않을 수 있어 guard 가 직접 recorded 로 기록함 (`remote.record_guard_ask`, Claude 세션만). 키는 도구 이름·입력(`waittab.input_key`)이라 PermissionRequest 가 와도 같은 행을 쓰고, 자리 비움 기록이 오면 guard 행은 skipped
- 채널 작업 판정(`from_channel`)은 failover 가 다시 넘긴 일(발신자 `stoner` 의 handoff)도 포함
- Claude 는 확인 창이 약 6초 응답 없을 때 `permission_prompt` 알림을 냄 → 컴퓨터 앞에서 바로 답하면 Telegram 으로 안 감

## 종류

| kind | 언제 | Telegram |
|---|---|---|
| permission | 도구 권한 확인 (Bash·Edit·WebFetch·MCP·계획 승인 등) | 도구·명령 요약 + [허용][거부] |
| choice | `AskUserQuestion` 질문 하나·하나 고르기 | 질문 + 보기 버튼. 여러 질문·여러 개 고르기는 버튼 없이 알림만 |
| question | `idle_prompt`(마지막 말에 `?`), `agent_needs_input`, `elicitation_dialog` | 마지막 assistant 말(1500자) + "답장하면 입력" |

`idle_prompt` 는 턴이 끝나고 60초 입력이 없을 때 오는데, 마지막 말이 질문일 때만 보내고 같은 턴에는 한 번만 보낸다.

보내는 세션 (`remote.from_channel`): 채널에서 시작한 작업만 — dispatcher(지금·예전), 채널 메시지(`external:`)나 dispatcher 가 넘긴 일을 받은 세션. 컴퓨터 앞에서 직접 대화하는 세션은 보내지 않음. 자리 비움(`remote_away`) 중이면 모든 세션.

## 키 입력

| 답 | cmux | herdr | Orca |
|---|---|---|---|
| 화면 읽기 | `cmux read-screen --surface <id> --lines 40` | `herdr pane read <pane> --source visible --lines 40` | `orca terminal read --terminal <handle> --screen --limit 40 --json` |
| 허용 | `cmux send --force --surface <id> 1` | `herdr pane send-text <pane> 1` | `orca terminal send --terminal <handle> --text 1` |
| 거부 | `cmux send-key --force --surface <id> escape` | `herdr pane send-keys <pane> esc` | `orca terminal send --terminal <handle> --text $'\x1b'` (`--enter` 없으면 제어 바이트가 그대로 감) |
| 보기 n | `cmux send --force --surface <id> n` | `herdr pane send-text <pane> n` | `orca terminal send --terminal <handle> --text n` |
| 답장 | `cmux paste --surface <id> --submit -- <글>` (`--force` 없음: 쓰던 글·확인 창이 있으면 cmux 가 거절) | `herdr agent prompt <pane> <글>` (확인 창(blocked)이면 herdr 가 거절. 쓰던 글은 못 가림) | `orca terminal send --terminal <handle> --text <글> --enter` (Orca 가 확인 창에서 거절하는지 확인 못 해서, 화면에 확인 창이 보이면 stoner 가 안 보냄. handle 은 자식 프로세스에 물려지므로 그 입력 대기 글이 화면에 보일 때만 보냄. 쓰던 글은 못 가림) |

cmux 는 확인 창 안에 넣는 키라 `--force` 가 필요하다 (창이 열려 있으면 기본으로 거절).

터미널 찾기 (`adapters.terminal_of`): 프로세스 tty 와 같은 cmux 탭(`adapters.cmux_surface_of`. `cmux new-workspace --command` 로 띄운 탭은 cmux tree 에 tty 가 없어서, 그 탭에 tty 가 없을 때만 프로세스 환경(`ps eww`)의 `CMUX_SURFACE_ID`. herdr pane 안(`HERDR_ENV=1`)이면 안 씀) → 없으면 `herdr agent list` 에서 세션 ID 로 찾은 pane, 이어지기 전 옛 세션 ID(`continued_in`)의 pane 도 후보 (`adapters.herdr_panes`). herdr 안 세션은 tty 가 herdr pane 것이라 cmux 탭과 맞지 않는다. 둘 다 없으면 프로세스 환경의 `ORCA_TERMINAL_HANDLE` (`adapters.orca_terminal_of`, `ps eww`). Orca 안에서 띄운 herdr 의 세션은 Orca handle 을 물려받으므로 herdr 를 먼저 본다. 백그라운드로 옮긴 세션(`--fork-session`)은 herdr 가 실제 pane 을 옛 ID 로, 새 ID 를 다른 대화 pane 으로 알 수 있어서, 후보가 여럿이면 답할 때 그 확인 창·보기·입력 대기 글이 화면에 보이는 pane 하나만 고름. 못 고르면 입력 대기 답은 넣지 않음.

cmux 가 비밀번호 모드(`socketControlMode: "password"`)이면 위 명령은 CLI 가 찾은 비밀번호(`CMUX_SOCKET_PASSWORD` → cmux 설정에 저장한 값)로 붙음. stoner 쪽 설정은 없음. 키체인 저장·확인 절차는 [설치 가이드](../install.ko.md#cmux-소켓-비밀번호-키체인) 참고

## 안전

버튼을 눌러도 아래를 모두 통과해야 키를 넣는다.

- 누른 사람: 허용 user_id, 1:1 대화 (`ingress.route` 의 기존 판정)
- 같은 대화·같은 메시지의 버튼, 1회용 토큰(16자 hex), 상태가 `sent`
- 만료 전: 기본 10분 (`remote_answer_ttl_sec`), 답장은 1시간. 웹은 예외: 지금 떠 있는 창을 보고 누르고 아래 화면 확인을 똑같이 거치므로 창이 떠 있는 동안 답함 (`remote.lasting`; hook 이 기다리는 요청·dispatcher 가 올린 Codex 창은 제 기한대로)
- 기록 뒤 그 세션에 hook 활동이 없음 → 있으면 컴퓨터에서 이미 답한 것(`stale`). 답장은 다음 프롬프트가 없었는지로 판정
- 화면에 확인 창이 보임 (`Do you want`·`Would you like`·`proceed?`, 보기는 보기 글자)
- 세션 터미널(cmux 탭·herdr pane·Orca 터미널)을 알아야 함 (모르면 채널로 알리지 않음. 자리 비움(hook 이 답함)·위험 작업 경고는 예외). hook 이 기록한 `cmux_surface` 는 쓰지 않음 — herdr 안 세션 등에서 바깥 탭 값을 물려받을 수 있음
- 다른 사람이 보낸 말(`peer`, Slack relay 사람 간 메시지)은 답장으로 입력하지 않음
- 지금 떠 있는 확인 창이 기록한 그 요청의 창임 (`claude_dialog.py`). 화면 전체가 아니라 창 안만 봄: 도구 여러 개를 함께 부르면 대화에는 명령이 모두 보이고 창은 하나씩 뜸
  - Bash·MCP·WebFetch·WebSearch 는 창의 명령 칸 전체가 기록과 같아야 함. 줄바꿈·빈 줄·빈칸을 구분하고, 줄이 꽉 찬 자리에서만 접힌 줄로 봄. 안 보이는 글자는 창에 `<U+200B>` 처럼 나옴. 파일 도구는 작업 폴더로 푼 파일 경로가 같아야 함. 계획 승인은 창 머리글과 질문
  - 창 테두리는 첫 칸에서 시작하는 줄만 인정함 (창 안의 글은 들여 써서, 파일 내용이나 계획에 테두리를 그려 넣어도 속지 않음)
  - 마지막 프롬프트 뒤의 다른 열린 요청 가운데 그 창일 수 있는 것이 있으면(같은 파일을 고치는 요청 둘, 빈칸만 다른 명령 등) 보내지 않음. 빼는 것은 답이 실제로 들어간 요청(`done` + `answered_at`)과 끝난 도구의 요청(`remote_ask.closed_at`, 그 도구의 PostToolUse 때 적음)뿐이고, 만료·넘어감·건너뜀으로 닫은 요청의 창은 그대로 떠 있을 수 있어 넣음. 계획은 새 계획이 오면 앞 계획을 뺌(다시 발급한 버튼도 처음 요청한 때로 비교). 같은 명령을 여러 폴더에서 불렀는데 `cd` 때문에 어느 것이 끝났는지 모르면 끝남을 적지 않음. 디스패처 자동 거부만은 화면과 맞는 요청이 있으면 가릴 수 없어도 거부함
  - 창이 길어 위쪽이 안 보이면 200줄까지 다시 읽음. 그래도 안 보이거나 창 모양을 모르는 도구(`Skill`·`Grep` 등)면 허용은 보내지 않음 (버튼도 거부만). 거부는 그 창일 수 있는 다른 요청이 없을 때만 보냄
  - 함께 부른 도구 하나가 끝나면 대기(`session_wait`)를 아직 답하지 않은 다른 창의 것으로 넘김
  - 누르기 직전에 화면을 한 번 더 읽어 다시 비교. 다르면 키를 넣지 않고 "화면의 확인 창이 이 요청인지 확인하지 못해 보내지 않음"으로 알림. 요청은 닫지 않아 그 창 차례가 오면 다시 답할 수 있음
  - 웹·채널 버튼·위험 확인 코드·묶음 승인·dispatcher 답·자동 거부가 모두 같은 확인을 거침. 마지막으로 읽은 뒤 키가 들어가기까지의 짧은 틈은 막지 못함

위험 패턴이면 버튼을 달지 않고 내용도 가린다 (도구 이름과 분류만):

| 분류 | 예 |
|---|---|
| 삭제 | `rm`, `rmdir`, `git clean`, `git branch -D`, `drop table`, `delete from`, `-delete` |
| push·merge | `git push/merge/rebase/reset/restore`, `gh pr merge/create/close`, `gh api` |
| 강제 | `--force`, `--hard`, `--no-verify` |
| 권한·시스템 | `sudo`, `chmod`, `chown`, `launchctl`, `security`, `crontab` |
| 비밀값 | token, secret, password, api key, `.env`, `.ssh`, keychain, `.pem` |
| 원격 실행 | `curl … \| sh`, `eval` |
| 종료 | `kill`, `pkill`, `shutdown` |

PermissionRequest 기록 없이 알림만 오면(무슨 일인지 모름) 버튼 없이 알리기만 한다.

### 작업 폴더 안 편집 (`confine.py`, `remote.classify`)

`비밀값` 분류는 판정이 아니라 가리기라서 명령·에이전트 설명·파일 경로의 낱말(token·secret 등)만으로도 걸린다.
걸린 분류가 `비밀값` **하나뿐**이고 하는 일이 그 세션 자신의 작업 폴더 안에서 끝나면 분류를 지워 일반 버튼을 담는다. 모르면 지금처럼 가림.

- 작업 폴더: 에이전트 런타임이 hook 에 넘긴 지금 cwd 의 git 저장소 맨 위 폴더. 작업 이력(`session_worktree`)은 쓰지 않음 (도구 입력 글자에서 뽑은 경로도 담겨서 실제로 그곳에서 작업했는지 확인되지 않음). 설치된 stoner checkout(`<stoner_home>/src` 가 가리키는 곳·지금 도는 stoner 코드의 저장소), stoner 폴더·데이터 폴더(지금·예전 위치), `~/.claude`·`~/.codex`·`~/.gemini`·`~/.config`·`~/Library`(launchd 포함), 비밀값 폴더, 홈 폴더 자체를 품거나 그 안에 있는 저장소는 제외. 경로는 모두 stoner 설정(`store`)에서 얻음
- 파일 도구(Edit·Write·MultiEdit·NotebookEdit): 대상이 작업 폴더 안(링크는 따라간 실제 경로), `.git` 밖, 에이전트 지시·자동 실행 파일(`CLAUDE.md`·`.envrc`·`.git/hooks` 등)·비밀값 파일(`.env`·`credentials.json`·`*.pem` 등)이 아님
- Bash: 조각마다 읽기 전용 명령(`readonly.py` 와 같은 판정) 또는 경로가 다 보이는 쓰기 — `cp`·`mv`(재귀·링크 옵션 없이), `mkdir`·`touch`·`tee`(값 없는 짧은 옵션만), `sed -i`(사본 없이: `-i ''`, macOS 가 아니면 맨 `-i`; `w`·`e`·`r`·`-f` 없음), `cat`·`tee` 의 heredoc, `>`·`>>` — 이고 쓰는 곳이 모두 위 조건을 만족. 명령 치환·변수·셸 펼침(`*`)·인터프리터·`uv run`·`pytest` 같은 코드 실행·네트워크·`eval`·백그라운드·모르는 명령은 해당 안 됨
- 쓰는 곳은 그 순간의 실제 대상으로 봄: 링크를 따라간 경로와 링크 자체(부모만 따라간 경로) 둘 다 위 조건을 만족해야 하고, 링크 수 2 이상(하드링크)인 기존 파일은 해당 안 됨. `cp`·`mv` 대상이 폴더면 `<폴더>/<원본 이름>` 을 봄. `mv` 는 원본도 봄 (폴더·링크 옮기기는 해당 안 됨)
- `cd` 는 그 뒤가 실제로 그 폴더에서 돈다고 확정될 때만 따라감 (`a || cd x && …`, `cd x; …` 등은 해당 안 됨)
- 비밀값 모양(`runask.has_secret`: `TOKEN=…` 대입·`Authorization:`·`--token x`·주소 속 비밀번호 등, `redact`: 봇·GitHub 토큰 등)이 실제로 들어 있으면 해당 안 됨 (채널에 보이면 안 되므로)
- 행동 분류(삭제·push·강제·권한·원격 실행·종료)가 같이 걸리면 그대로 (지우는 것은 `비밀값` 뿐)

### 승인 저장소 신뢰 (`store.approvals_trusted`)

채널 답과 '같은 종류 허용' 은 stoner DB 의 행(`remote_ask.answer`·`remote_grant`)으로 hook 에 전해진다. 그런데 작업 세션이 그 DB 파일에 직접 쓸 수 있으면 (Codex workspace-write 의 쓰기 허용 폴더에 `~/.stoner` 가 든 경우 등 — `guard.self_protect` 는 도구 hook 판정이라 파일 쓰기 자체를 막지 못함) 행 하나로 사용자 승인을 꾸밀 수 있다. 그래서 DB 행을 근거로 allow 를 내는 두 길은 `store.approvals_trusted()` 가 True 일 때만 켠다. **지금은 늘 False** (설정도 같은 DB 에 있어 설정으로는 켜지 않음). 작업 세션이 고칠 수 없는 승인 저장소와 hook 실행 경계가 생기면 그것을 확인해 켠다.

- 같은 종류 허용: `grant.enabled` 가 False → 버튼을 달지 않고, 버튼 누름(`g`)도 받지 않고, 남은 `remote_grant` 행도 쓰지 않음. 쓰는 곳 두 군데 모두: PreToolUse(`guard.check`, Rust hook 은 살아 있는 행이 있으면 Python 으로 넘기고 Python 이 무시)와 자리 비움 중 Codex PermissionRequest(`remote._allow_codex_grant`, 이 함수도 `approvals_trusted()` 를 따로 확인). Codex PreToolUse 는 메일 전달만 하고 허용을 내지 않음 (두 구현 같은 결과, `tests/test_hook_contract.py`)
- Codex 자리 비움(`mode = away`): 기록은 하되 채널 답을 기다리지 않음 → 결정 없이 끝나 Codex 확인 창. 그 기록은 같은 트랜잭션에서 `skipped` 로 닫아(`queued` 가 커밋되는 순간이 없음) listen 이 버튼을 보내거나 dispatcher 에 넘기지 않음. listen 도 예전 버전이 남긴 그런 행은 버튼 없이 `skipped`: `queued`·dispatcher 에 넘긴 `forwarded`(넘긴 메시지도 만료)·dispatcher 글에 붙은 것(`ask_msg`) 모두. 게시 공통 길(`remote.post`)에서도 닫음. 이미 보낸 예전 버튼은 만료 전후 모두 답을 남기지 않음 (`remote._away_deferred`). 답을 기다리는 `remote.wait_decision` 도 들어가자마자 `approvals_trusted()` 를 확인해, 부르는 쪽과 관계없이 DB 답으로 allow 를 내지 않음. hook 입력만 보고 정하는 거부(위험 작업·잘린 명령)는 그대로
- Claude 자리 비움(`away-key`)·터미널 모드: 답이 DB 행이 아니라 listen 이 확인한 버튼 콜백에서 바로 키 입력으로 가므로 그대로

### 같은 종류 허용 (`grant.py`)

지금은 꺼져 있음 (위 승인 저장소 신뢰). 아래는 켜졌을 때의 동작.

자리 비움(`mode = away`, hook 이 그 요청 token 을 기다리다 결정을 돌려주는 길 — Codex) 권한 확인 글에만 두 번째 줄 버튼 `[이 세션 30분 같은 종류 허용]` (`ra:<token>:g`). 누르면 그 요청에 hook 결정 allow 를 돌려주고,
그때만 `remote_grant` 에 (세션, 종류, 누른 사람, 만료)를 남긴다. 그 뒤 같은 세션의 같은 종류 도구 호출은 만료까지 자리 비움 중 Codex 의 PermissionRequest hook 이 확인 창 없이 허용하고 데이터 폴더 `grant-allow.log` 에 한 줄씩 남김 (시각·세션·grant 번호·종류·누른 사람·허용 시각·명령. 명령은 도구 입력 원문을 자르지 않고 비밀값 모양만 가려 JSON 글자로 — 줄바꿈·heredoc 본문도 한 줄 안에). **기록을 못 남기면 자동 허용하지 않고** 평소 확인 창으로 감. 사용자는 채널 `/grant log` 로 최근 기록을 봄.

- 만드는 길은 사용자 버튼뿐: listen 이 받은 버튼 누름(허용 사용자·peer 아님·relay 잠금·보낸 글·같은 대화·`sent` 상태 — 허용·거부 버튼과 같은 검증) → `remote.answer_button`. 이 버튼은 게시한 글 ID 와 누른 사람이 꼭 있어야 함
- 터미널 모드(키 입력으로 답함 — Claude 자리 비움 `away-key` 포함)에는 버튼을 달지 않고 받지도 않음: 화면 글자로 창을 골라 키를 넣어서, 키를 받은 창이 채널에 보낸 바로 그 요청이라는 런타임 보장(요청 ID)이 없음. `/pending` 으로 다시 발급한 버튼(터미널 모드뿐)에도 없음
- 에이전트 명령·MCP 도구로 만들거나 늘리거나 읽는 길은 없음. 표는 stoner 데이터 보호(`guard.self_protect`) 안이고 `stoner query` 로 읽을 수 있는 표(`query.TABLES`)에 없음. 자동 허용 사유(에이전트에게 보임)에도 종류·누른 사람을 싣지 않음. 에이전트가 쓸 수 있는 것은 끄기(`stoner grant --clear [세션]`)뿐
- 버튼을 달지 않음·받지 않음: 위험 분류(작업 폴더 안 편집 판정 뒤)·잘린 명령, dispatcher 세션, 보호 중인 세션(다른 사람·relay 요청), `remote_grant off`, 종류를 못 정하는 것
- 종류 (`grant.category`) — **쓰기 효과가 없는 Bash 만**, 위 '작업 폴더 안 편집' 과 같은 판정(`confine.scan`)을 지나고 쓰는 조각(쓰기 명령·`sed -i`·`>` 리다이렉트)이 하나도 없을 때
  - Bash(읽기만): 명령 이름 묶음. 파이프 뒤 `grep`·`head` 같은 짧은 읽기 명령과 `cd` 는 뺌. 새 명령도 쓰기 없이 같은 판정을 지나고 묶음이 허용한 묶음 안에 들면 같은 종류 (`find · stat` 허용은 `stat` 도 덮음, `find` 허용은 `find … > f` 를 덮지 않음)
  - 읽는 곳도 그 worktree 안만: 도는 폴더(`cd` 뒤)·옵션이 아닌 인자·`--opt=값`·`<` 입력이 모두 그 안 (`confine.scan` 이 조각마다 알려 줌. 2단계 일반 버튼은 사람이 보므로 밖 읽기도 됨). 허용 행에 판정한 worktree(`remote_grant.root`, 확인 기록은 `remote_ask.grant_root`)를 남기고, 쓸 때 지금 cwd 의 worktree 가 같아야 덮음
  - `git` 은 읽기 전용이어도 늘 뺌 (`grant._NEVER`, `confine._reads_inside`): 실제로 읽는 곳(공용 git 폴더·설정의 `core.worktree`·`include`·`GIT_*` 환경 변수 등)과 색인(`.git/index`) 고쳐 쓰기를 git 을 흉내 내지 않고 확정할 수 없음. **후속 과제**: 신뢰할 수 있는 승인 설계로 '같은 종류 허용' 을 다시 켤 때 git 을 넣을지 따로 정함. git 메타데이터를 못 읽거나 utf-8 로 못 풀어도 일반 권한 요청 기록은 끊기지 않음 (`readonly._gitfile_dirs`)
  - 줄 수 없음: 쓰기 전부(파일 도구 편집·쓰는 Bash — 검사와 실행 사이에 링크·폴더가 바뀌어도 실행 시점에 경로를 강제할 수 없음. 2단계 일반 버튼으로 매번 사람이 봄), 코드를 실행하는 것(`uv run`·`pytest`·`make`·`npm`·인터프리터 — 그 코드가 무엇을 할지 모름), WebFetch(같은 호스트라도 경로·질의로 내보낼 수 있음), MCP 도구(같은 도구라도 인자마다 효과가 다름), stoner 를 부르는 명령, 돈·거래 낱말
- 쓸 때도 다시 판정: 보호 중인 세션·dispatcher·stoner 보호에 걸림·위험 분류·1500자 넘는 명령이면 허용이 있어도 평소대로 확인
- 이어진 세션: `continued_in` 을 끝까지 따라간 모든 ID 의 허용을 봄 (`store.session_chain`·Rust `CHAIN` 모두 64단계까지)
- Rust hook(`stoner-hook`)은 살아 있는 허용·보호 표시가 이어진 세션 어디에든 있으면 PreToolUse 를 Python 으로 넘김 (`tests/test_hook_contract.py` 에서 두 경로가 같은 결과, 여러 단계 이력 포함)
- 시간: 30분 (`remote_grant_min` 으로 1~30분, 늘릴 수 없음). 끄기: 채널 `/grant clear` · `stoner grant --clear [세션|all]`. 목록: 채널 `/grant`·`/pending`. 최근 자동 허용: 채널 `/grant log`

### 위험 작업 → 사용자 승인 전용 대화 (`runask.py`)
[사용자 승인 원격 실행](user-run-v1.md)을 쓸 수 있는 상태(`run_enabled`·`run_chat`·`run_dirs`·`run_allowed_users` 터미널 승인, 환경변수·CA 확인 통과)이고
승인 전용 대화에 봇과 사용자만 있으면, 평소 모드의 **Bash** 위험 권한 확인은 일반 대화·dispatcher 에는 지금처럼 가린 알림 + "승인 전용 대화로 보냄" 한 줄만,
승인 전용 대화에는 세션·분류와 **명령 원문**(`remote_ask.command`, 에이전트 설명 없음)·1회용 6자리 코드를 올린다.

- 대상은 Bash 만: 파일 도구(Write·Edit 등)는 경로만 있고 넣을 내용이 안 보이며, MCP·WebFetch 는 화면 대조가 확인 창 문구뿐이라 제외 (지금처럼 가린 알림)
- 허용 `/run <코드>` · 거부 `/run no <코드>`. 코드만 입력은 거부 (`no` 를 빠뜨린 거부가 허용이 되지 않게, 코드는 그대로). `/run` 과 같은 검증(채널 허용 사용자 → 설정 승인 → 승인 전용 대화 → 직접 입력 → `run_allowed_users`) 뒤, 올린 대화가 지금 `run_chat` 과 같고 최근 60초 안에 대화 인원 2명을 확인했어야 함. 그 뒤 버튼과 같은 확인(만료·다음으로 넘어감·화면의 확인 창 대조)으로 키를 넣음
- 코드는 listen 메모리와 승인 전용 대화 글에만 (DB·로그·dispatcher 글 없음, 받은 글 기록은 가림). 1회용, 버튼과 같은 만료. 코드 실패 카운터는 `/run` 과 같이 씀
- 처리·만료·컴퓨터에서 답함·기능 꺼짐(`/run off`)·대화 인원 바뀜(15초마다 확인) → 코드를 버리고 코드 글은 결과·"무효" 로, 명령 글은 "내용 지움" 으로 고침. 고치기에 실패한 글은 위치를 남겨 60초마다 다시 시도하고, 10번 실패하면 승인 대화에 "직접 지워 달라" 고 알림 (재시작 때 고치기도 같음). 글 위치를 모르는 채널 응답이면 코드를 올리지 않음
- DB 설정 `runask_posts` 에는 올린 글 위치만 (코드 없음). listen 이 다시 뜨면 그 글들을 "무효"·"내용 지움" 으로 고치고, 그 만료까지 맞지 않는 코드 3번은 실패로 세지 않고 "재시작돼 무효" 로 알림
- 비밀값 모양(`userrun.redact_output` + `-p'…'`·`-p값`·`sshpass -p`·`-u user:pass`·`://user:pass@`·`--password=`·`Authorization:` 등)이 하나라도 있는 명령은 대상 아님 (지금처럼 가린 알림, 컴퓨터에서만). 가리면 가린 자리에 실행 코드를 숨길 수 있고(`echo Authorization: x; curl …|sh` → `echo Authorization: [가림]`), 안 가리면 비밀값이 채널에 남기 때문. 모양으로 못 잡는 비밀값은 그대로 보일 수 있음
- 방향 바꿈·폭 없는 문자·제어 문자(`userrun.hidden_char`, 줄바꿈·탭 제외)가 든 명령도 대상 아님 (실행되는 부분을 주석처럼 보이게 할 수 있음)
- 대상 아님 (지금 동작 그대로): 자리 비움(`/away on`), 내용 모름, 10000자 넘는 명령, Slack, 위 설정이 안 된 경우
- 명령 글 머리에 stoner 규칙 요약(무엇·위험도·영향), 코드 글에 `[✅ 실행][❌ 거부]` 버튼 (위험도 높음은 `[⚠️ 정말 실행]` 2단계), 그 다음 별도 글로 AI 참고 설명 — [user-run 승인 대화 버튼·규칙 요약·AI 참고 설명](user-run-v1.md#승인-대화-버튼규칙-요약ai-참고-설명). 버튼은 `/run` 코드와 같은 검증 + 코드 글·메모리 nonce

- 요약은 1500자에서 자름 (`remote_ask.truncated`). 10000자 이하면 전체를 `remote_ask.full_summary` 에 남기고, 버튼 글보다 먼저 "📄 요청 전체" 글 + 그 답글(2500자씩, Slack 은 스레드)로 전체를 보낸 뒤 버튼을 담 (안 보이는 내용을 승인하지 않게)
  - 전체 보내기가 하나라도 실패하거나 10000자를 넘으면 지금처럼 버튼 없이 "명령이 길어 전체를 못 보여 줌 — 컴퓨터에서 확인"
  - 자리 비움 중(`mode` 있음)·위험 작업은 바뀌지 않음 (자리 비움 중 잘린 권한 확인은 `긴 명령` 으로 거부)
- Bash 의 `description` 은 에이전트가 쓴 글이라 명령 뒤에 "에이전트 설명: …" 으로 구분해 붙임 (명령이 먼저 보이게)

## Slack

Telegram 과 같은 흐름. 채널 어댑터가 버튼·결과 표시를 Slack 방식으로 바꿈.

| | Telegram | Slack |
|---|---|---|
| 버튼 메시지 | `reply_markup.inline_keyboard` | `chat.postMessage` blocks (section + 버튼 줄마다 actions, 값 = `ra:<token>:<답>`) |
| 버튼 누름 받기 | `callback_query` | `block_actions` — app 모드는 Socket Mode `interactive` envelope, relay 모드는 relay 가 받아(Socket Mode 또는 `POST /slack/interactive`) 누른 사람 대기열로 ([relay v1](relay-v1.md#보내기-대행)) |
| 누른 사람에게 결과 | `answerCallbackQuery` | `chat.postEphemeral` (그 사람에게만 보임) |
| 버튼 내리기 | `editMessageText` | `chat.update` (blocks 를 본문 하나로) |
| 알림 본문 | 머리·내용·버튼·안내를 한 메시지로 | 첫 글은 머리(`💬 입력 대기`·`❓ 질문`·`🔐 권한 확인`)·버튼·안내만, 질문 내용·명령은 그 글의 스레드 답글 (채널·DM 목록에 길게 안 보이게). 위험 작업은 내용을 가리므로 답글 없음. 답글 전송 실패는 로그만 |
| 입력 대기 답장 | 알림 메시지에 답장 | 알림 글의 스레드에 답글 |

Slack 앱 설정에서 Interactivity 를 켜야 함 ([manifest](../../src/stoner/channels/slack/manifest.json)). 새 스코프는 필요 없음 (`chat:write`). Socket Mode 면 Request URL 불필요, relay 를 Events API 로 띄웠으면 Request URL = `https://<relay>/slack/interactive`.
누른 사람 판정은 ingress 의 허용 user_id 그대로. relay 는 이 relay 에 연결된 사람이 자기 대화의 버튼을 누른 것만 넘김.

## 버튼 메시지 정리

listen 이 3초마다 확인해서 만료되거나(⌛ 만료) 컴퓨터에서 처리된(✅ 컴퓨터에서 처리됨) 메시지의 버튼을 내린다. 답하면 결과(✅ 허용함 / 🚫 거부함 / ✅ 보냄: 보기)로 바꾼다.

## 만료된 버튼 다시 받기

버튼은 `remote_answer_ttl_sec`(10분) 뒤 만료되지만 화면의 창은 그대로 열려 있을 수 있음. 그 창이 아직 열려 있으면 같은 질문을 새 token 으로 다시 발급한다 (`reissue`).

- 조건: 권한 확인·보기 질문만, 자리 비움(hook 결정) 아님, 위험 작업 아님, 잘린 명령은 전체 내용이 기록된 것만, 상태가 `recorded`·`forwarded`·`sent`·`expired`·`stale`·`failed`(채널이 끊겨 못 보냄) (답한 것은 거절. 이미 다시 발급한 token 이면 그 창의 마지막 token 으로 이어짐), 그 뒤 세션 hook 활동 없음, 세션 터미널을 알고 화면에 기록한 그 창이 떠 있음 (버튼 누를 때와 같은 확인)
- 새 행은 버튼 시간이 새로 시작되고 `origin_at` 에 처음 창이 뜬 시각을 남김 ('다음으로 넘어감' 판정과 디스패처 감시의 창 열린 시간은 처음 시각 기준). 옛 token 은 `reissued` 로 닫혀 옛 버튼은 계속 안 됨. 승인은 여전히 사용자 버튼으로만
- 하위 에이전트의 요청(hook 입력의 `agent_id` 를 `remote_ask.agent_id` 에 기록)의 창은 본 대화가 넘어가도 떠 있음. 대기 기록(`session_wait`)은 세션에 하나라 본 대화의 프롬프트·Stop·다른 창에 풀리거나 덮임 → 이 요청은 활동이 아니라 화면으로 판단. 버튼은 어떤 확인 창이든 떠 있거나 화면을 못 읽는 동안 닫지 않고, 키(허용·거부)는 머리글이 ` · from the … agent` 인 창이 떠 있을 때만. 그 창이 이 요청의 것인지는 버튼을 다시 줄 때와 키를 넣기 직전에 대조. 도구가 끝났거나(`closed_at`) 같은 요청이 다시 왔거나 세션이 끝났으면 닫힌 것. 만료된 요청의 화면은 1분에 한 번만 봄
- 하위 에이전트의 창이 떠 있는 동안 그 세션의 대기(`session_wait`)도 열어 둠 (`remote.keep_subagent_waits`, listen 회차): 웹·할 일표·감시가 모두 이 기록을 봄. 본 대화가 풀었으면 창을 화면에서 확인한 뒤 처음 뜬 시각으로 다시 열고, 창이 사라지면 풂. 본 대화의 대기가 열려 있으면 건드리지 않고, 디스패처 세션은 뺌 (일하는 중에 막힌 것으로 보고 교체하지 않게)
- 받는 법: 채널 `/pending` (listen 이 직접 처리, LLM 안 거침) — 세션마다 마지막 창 하나씩 목록을 보여 주고 다시 발급한 것은 다음 flush 가 dispatcher 를 거치지 않고 채널로 바로 보냄. 위험 작업은 "원격으로 답할 수 없음 · 컴퓨터에서만", 터미널을 모르면 그 이유를 보여 줌. 컴퓨터에서만 답할 수 있는 줄에는 탭 위치(`workspace › 탭 제목`)를 붙임. dispatcher 는 같은 `stoner send --ask <옛 token>` 으로 다시 붙이면 됨 (새 token 은 stderr 에 알림)
- 승인 전용 대화로 코드가 나갔던 위험 확인(`runask.py`)이 시간이 지나 만료되면, `/pending` 이 화면에 그 창이 그대로 있는지 확인한 뒤 새 코드를 승인 전용 대화로 보냄. 대상 조건(Bash·비밀값 없음)·대화 인원 확인·1회용·만료는 처음 코드와 같고, 새 행에도 위험 분류가 남아 일반 버튼이 되지 않음. 다른 창이 떠 있거나 화면을 못 읽으면 코드를 내지 않음. 취소된 요청(코드 여러 번 틀림·버튼 바뀜·`/run off`)과 listen 이 다시 뜨기 전의 요청은 컴퓨터에서만 답함 (만료 여부는 listen 메모리에만 둠). dispatcher 가 올린 Codex 확인창은 dispatcher 가 다시 올려야 함
- Codex 승인 대기는 그 대화를 보여 주는 탭이 없다고 확인되면(`codextab.look` 이 gone) '컴퓨터에서 확인' 으로 보이지 않음. 끝나지 않은 일이 있으면 "열린 탭 없음" 과 handoff ID 를 보여 주고, 없으면 목록에서 뺌. cmux·프로세스·대화 목록 중 하나라도 못 읽거나 애매하면 지금처럼 보임
- 새 버튼 글을 올리면 앞 글의 버튼은 내림 ("새 확인 버튼을 보냄") → 한 창에 쓸 수 있는 버튼 글은 하나
- listen 재시작: 앞 listen 이 보낸 버튼으로는 허용할 수 없으므로, 만료 전이고 그 창이 아직 화면에 떠 있으면 새 버튼을 한 번 보냄 (`remote.restore`). 화면을 못 읽었으면 1분 뒤 다시 봄. 원격 승인 세션으로 버튼을 붙인 위험 작업은 그 세션이 끝났으므로 `/pending` 으로 받음
- 만료 알림: 채널로 보낸 버튼이 만료될 때 그 창이 아직 화면에 열려 있으면 버튼 글을 "⌛ 만료 — 창은 아직 열려 있음. /pending 으로 새 버튼" 으로 고치고 새 글을 한 번 보냄 (고치기만으로는 휴대폰 알림이 없음. 만료는 한 행에 한 번만 일어나서 중복 없음). dispatcher 자신의 창은 `stoner watchdog` 이 `failover_deny_sec` 에 자동 거부하므로 이 알림을 보내지 않음
- 만료된 옛 버튼을 누르면 "⌛ 만료 — /pending 을 보내면 …" 으로 답함

## dispatcher 중계

사용자가 dispatcher 하고만 대화하게, 살아 있는 dispatcher 가 있으면 질문·위험 작업을 채널에 바로 올리지 않고 dispatcher 에 먼저 넘김. 버튼으로 답하는 권한 확인만은 채널로 바로 보냄 (2026-12-24 사용자 결정: 거치면 폰까지 중간 15초, 최대 2분). 권한 확인도 모두 거치게 되돌리려면 `stoner config set remote_via_dispatcher on`. 승인은 여전히 사용자가 stoner 버튼을 눌러야만 됨.

```
queued ──flush──▶ dispatcher 에 stoner 메시지 (event·wake, "[원격 질문 · 종류] 세션 · token <token>")   (forwarded)
dispatcher ── stoner send --to channel:<채널> --ask <token> "요약" ──▶ 요약 글 + 그 아래 stoner 가 만든 실제 내용·버튼 글 (sent)   (권한 확인·질문)
dispatcher ── stoner send --to channel:<채널> "요약" ──▶ 요약 글만 (forwarded 유지)   (입력 대기)
사용자 버튼 ──▶ 위 "흐름" 과 같은 확인 (같은 대화·같은 글·1회용·만료·허용 사용자·화면 확인)
사용자 글 답 ──▶ dispatcher ── stoner remote answer <token> <답> --ref <답 메시지 id> ──▶ 질문·입력 대기에만 입력
```

- 넘기는 조건: 설정 `remote_via_dispatcher` 가 `off` 아님 (`buttons` 면 버튼으로 답하는 권한 확인은 빼고) + `session_role` 의 dispatcher 가 살아 있음 + 계정이 막히지 않음 (`account.blocked`). 아니면 지금처럼 채널로 바로
- 넘긴 메시지: token·세션 이름·종류·도구·내용·보기. 잘린 명령은 "버튼 없음" 표시. 위험 작업은 채널 글에서는 지금처럼 내용을 가리지만, dispatcher 에 넘기는 글에는 판단·추천용으로 비밀값을 가린 전문과 구조화 요약(종류·대상 원격/브랜치/PR/저장소·force 여부·작업 폴더)을 붙임 (`dangerbrief.py`, 끄기 `remote_dispatcher_danger_detail off`). 전문은 Bash 명령(긴 명령은 기록이 없어 "전문 없음")이나 다른 도구의 입력 요약이고, 이어쓰기를 합친 전체에 `runask.mask` + 넓은 가림(변수 할당값 전부·비밀값 이름 뒤 낱말·긴 값·base64·Cookie 류 헤더 등)을 한 best-effort 가림. 탐지(`suspects`)는 가림보다 넓게 해서 걸리면 "⚠ 비밀값 포함 의심 (이유)" 와 "사용자에게 노출 사실과 대응(키 교체·env 파일로 옮기기)을 알릴 것, 값은 옮기지 말 것" 을 붙임: 워커가 확인창에 비밀값을 올렸다면 이미 노출된 것이라 숨기기보다 알아채고 대응하게 함. force 는 예·아니오·모름: 셸 -c·변수·치환·별칭·xargs 처럼 규칙이 분석 못 하는 꼴과 긴 명령은 모름(확인 불가), --mirror·--delete·:브랜치·--prune·gh api DELETE 는 예. 넘긴 글 머리에 "전문·대상·폴더를 채널 글·--ask 본문·턴 요약에 옮기지 말 것" 경고를 넣고 dispatcher 원칙에도 같은 줄이 있음. 승인 경로는 바뀌지 않음: 위험 작업은 여전히 버튼이 없고 사용자가 승인 전용 대화의 /run 코드나 컴퓨터에서만 답함
- 되돌림: dispatcher 가 `FORWARD_WAIT`(120초) 안에 안 가져가거나(전달 기록 없음) 넘긴 뒤 dispatcher 가 사라지면 채널로 바로 보냄 (붙이기 전만). 넘긴 메시지는 만료시켜서 늦게 전달되지 않게 함
- 바로 보낼지는 일의 종류로 정함 (`actkind.py`). 명령을 낱말로 나눠(`bash -c` 안·`$(…)`·`xargs`·`find -exec`·같은 글에서 정한 변수까지) 표에서 찾음:
  - **위험한 종류** → dispatcher 를 거침. 삭제·덮어쓰기, 배포·게시, 밖으로 보내기, 비밀값 읽기, 설정·자동 실행 파일, git 기록 바꾸기, 프로그램 설치, 권한·시스템 설정, 원격 서버 실행, 받은 코드 실행, 결제·거래. 글의 첫 줄에 "⚠️ 종류: …" 를 적음 (긴 명령은 먼저 가는 전문 글의 첫 줄에도). 작업 세션 hook 이 답을 기다리는 확인(`mode=hook`, 기본 90초)은 기다림이 짧아 위험한 종류도 바로 보내고, 같은 첫 줄로 알림
  - **스크립트·코드 실행** → 바로 보내되 무엇을 실행하는지 적음: "스크립트 실행: run.sh", "작업 폴더 밖 스크립트 실행: ~/x/run.sh", "명령에 적힌 코드 실행: python3". 작업 폴더는 그 세션 cwd 의 저장소 전체이고, `cd` 로 옮기거나 링크를 거쳐도 실제 위치로 봄. 같은 저장소의 다른 worktree 에 있으면 밖이라고 하지 않고 worktree 이름을 붙임("스크립트 실행: other/run.sh"). 저장소와 그 폴더가 서로를 가리킬 때만. 파일 안의 동작은 보지 않음. 같은 명령에서 내려받은 것을 실행하면 "받은 코드 실행"(위험). 앞선 다른 명령에서 받은 것은 알 수 없음
  - `make <대상>`·`npm run <이름>` 도 "스크립트 실행: make clean-all" 처럼 이름을 적음 (이름이 deploy·release 등이면 배포·게시)
  - **알아보지 못함**(표에 없는 명령) → 바로 보내되 "종류를 알아보지 못함: 명령을 읽고 눌러 주세요" 를 적음
  - **보통 일**(시험·빌드·읽기·작업 폴더 안 편집) → 바로 보냄. 안전하다고 적지는 않음
  - 일의 양에 상한이 있음: 명령 속의 명령 5겹, 단계 20,000(낱말 하나·읽은 글 50자마다 하나), 변수를 채운 낱말 4,000자. 넘으면 "종류를 알아보지 못함" 으로 dispatcher 를 거침. 판정은 listen 관리 스레드에서 돌고 명령은 작업 세션이 쓰므로, 어떤 글이 와도 원격 응답이 멈추지 않게
  - 한계: 명령 글자만 봄. 별칭(`alias ls='rm -rf'`)·`PATH` 로 바꿔치기한 이름, 스크립트 파일 안의 동작, `sed` 의 `w` 로 쓰는 파일, 폴더째 뒤지는 `grep -r KEY ~` 는 알아내지 못함
  - 위의 위험 분류(`DANGER`: 내용 가림·버튼 없음)와는 다른 판정. 여기서만 걸린 것은 dispatcher 를 거칠 뿐 내용과 버튼은 그대로임. `DANGER` 에 걸린 것은 원격 승인 세션 중이어도 dispatcher 를 거침
- 바로 보내기(`buttons`, 기본)·대신 보내기(`remote_relay_max_sec`): 위험한 종류·버튼 없는 것·질문은 대상이 아님. 보내기 직전에 그 요청이 이미 처리됐는지 다시 보고, 처리됐으면 보내지 않음. 보낸 뒤 dispatcher 에는 "이미 보냄" 을 깨우지 않고(`priority: low`) 알림. 보내다 실패하면(갔는지 모름) 다시 보내지 않고 dispatcher 를 한 번 깨워 알림 → `--ask` 로 새 버튼을 보냄. 대신 보낸 지 2분 안에 dispatcher 의 첫 `--ask` 가 오면 엇갈린 것으로 보고 글만 보냄 (버튼 글은 한 창에 하나)
- `--ask` (MCP `send` 는 `asks`): channel 주소 글에만, `forwarded` 상태 token 만 (이미 처리된 것은 거절, 이미 보냈거나 만료된 것은 창이 아직 열려 있으면 [다시 발급](#만료된-버튼-다시-받기)). 여러 개면 token 마다 버튼 글 하나. 버튼 글은 dispatcher 요약이 아니라 기록에서 만들므로 dispatcher 가 내용을 바꿔 써도 사용자는 실제 명령을 보고 누름. 입력 대기도 붙이면 "답장하면 입력" 글이 올라가서 그 글에 단 답장은 바로 세션으로 가지만, 버튼이 없어 dispatcher 요약과 같은 내용이 두 번 보이므로 dispatcher 안내(프롬프트·넘김 메시지)는 입력 대기에 붙이지 말라고 함 → 요약 글만 보내고 사용자 글 답은 `stoner remote answer` 로 넘김
- `stoner remote answer` 는 선택지 질문과 입력 대기에서 쓴다. `--ref` 는 질문을 넘긴 뒤 허용 목록 사용자가 채널로 직접 보낸 메시지여야 한다. 입력 대기에는 그 메시지에 적힌 말을 그대로 넘긴다.
- 선택지 질문을 원 요청에 돌려보낼 때는 dispatcher 가 원 요청 ID로 `--reply <id>` 하고 `--ask <token>` 을 붙인다. 사용자가 글로 선택하려면 같은 대화에서 선택 버튼이 달린 질문 글에 보기 번호나 이름 하나만 답장한다. 키를 보내기 전에 만료 여부와 세션 진행 상태를 검사하고, 질문 문구와 보기가 작업 세션 화면에 있는지 확인한다.
- Claude 일반 선택 질문은 현재 턴에 실제로 전달된 활성 인계가 하나일 때 그 인계의 원 요청자와 Telegram 대화에 묶인다. 인계 귀속이 불명확하면 컴퓨터에서 답한다. 새 질문이 기록되면 이전 질문의 버튼은 사용할 수 없고 재발급도 되지 않는다. 화면에 이전 메뉴 아래 다른 입력이 열려 있거나 키 전달 결과를 확인할 수 없으면 컴퓨터에서 현재 질문과 응답 상태를 확인한다.
- 붙이지도 답하지도 않으면 버튼과 같은 시간이 지나 만료. 자리 비움 키 입력(away-key)은 넘긴 채로도 위험·잘린 작업은 바로, 답이 없으면 만료 때 Esc(거부)
- Rust `stoner-mcp` 는 `asks` 가 있으면 Python 으로 넘김

## 자리 비움 (`/away on|off`)

Telegram `/away on` 이면 6초를 기다리지 않고 권한 확인이 뜨는 즉시 보낸다. 답이 없으면(기본 10분) 거부, 위험 작업은 바로 거부.
거부는 먼저 창을 닫아 보고 결과대로 알린다. 그 요청의 창을 찾지 못하면 20초 동안 다시 시도하고, 그래도 못 닫으면 "거부함"이 아니라 닫지 못했다고, 창이 이미 없으면 닫혀 있다고 알린다.

위험 패턴은 차단 목록이라 `python -c`, 스크립트 실행, 파일을 쓰고 나중에 실행하는 2단계는 못 잡는다. 그래서 자리 비움 중 원격 허용은 허용 목록(`remote_away_policy=safe`, 기본)에 맞는 것만 버튼을 달고, 나머지는 바로 거부함 (분류 `허용 목록 밖`, 잘린 요약은 `긴 명령`):

| 허용 | 조건 |
|---|---|
| 읽기 도구 | `Read`·`Grep`·`Glob`·`LS`·`NotebookRead`, 계획 승인(`ExitPlanMode`) |
| 파일 편집 | `Edit`·`Write`·`MultiEdit`·`NotebookEdit` 의 경로가 그 세션 worktree(`session_worktree`)·hook `cwd` 안 |
| Bash | 단일 명령 (`;`·`&`·`\|`·`<`·`>`·`$(`·백틱·줄바꿈 없음) 이고 앞 낱말이 `ls` `cat` `head` `tail` `wc` `grep` `rg` `pwd` `git status\|diff\|log\|show` `pytest` `uv run pytest` 또는 `remote_safe_commands` 에 추가한 것 |

`pytest` 는 저장소 코드(conftest 등)를 실행하므로 worktree 안 편집과 이어지면 결국 코드 실행이 됨 (자주 쓰여서 기본 목록에 둔 편의 쪽 선택). `remote_away_policy=legacy` 면 예전처럼 위험 패턴만 거름 (잘린 요약 거부는 그대로).
`/away off` 면 전역 자리 비움 모드가 끝남 (기다리던 hook 은 결정 없이 끝나 화면 확인 창으로). stoner 가 띄운 Codex 작업 세션에는 아래 기본 동작이 적용됨.

에이전트마다 답하는 길이 다르다 (2026-11-10 실제 확인):

| 에이전트 | PermissionRequest hook 결정 | 자리 비움에서 답하는 길 |
|---|---|---|
| Claude Code 2.1.319·2.1.345 (대화형) | 읽기는 하지만 **따르지 않음** (allow·deny 모두 확인 창이 그대로. 2.1.345 재확인 2026-12-11: hook 과 확인 창이 동시에 뜨고, 0초·8초 뒤 allow 모두 무시. `-p` 비대화형은 따름. PreToolUse 의 `permissionDecision: allow` 는 대화형에서도 따름) | 바로 보내고 버튼 → 터미널 키 입력. 만료·위험 작업은 listen 이 Esc. cmux 탭·herdr pane·Orca 터미널 중 하나 필요 |
| Codex 0.166 (TUI) | **따름** (allow → 바로 실행, deny → "Blocked by hook" + 사유) | hook 이 Telegram 답을 기다렸다가 allow/deny 를 돌려줌. 탭 불필요. **지금은 꺼짐** — 승인 저장소를 믿을 수 있을 때만 (위 승인 저장소 신뢰), 그 전에는 위험·잘림 거부만 하고 Codex 확인 창 |
| Codex (ChatGPT 앱 안) | 같은 바이너리·같은 hooks.json 이라 따를 것으로 봄 (앱 화면은 직접 확인 못 함) | 위와 같음 |

- Codex hook 입력은 Claude 와 같은 모양 (`tool_name: "Bash"`, `tool_input.command·description`)
- hook 기다림 상한: 설치 timeout 660초 - 30초 여유, 그리고 `remote_answer_ttl_sec` 중 짧은 쪽
- 출력: `{"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"|"deny", "message": …, "updatedInput": …}}}`. 질문 하나·하나 고르기(AskUserQuestion)는 allow + `updatedInput.answers`

## PreToolUse 직접 답 (`hookdecide.py`)

Claude 대화형은 PermissionRequest 결정을 따르지 않지만 PreToolUse 의 `permissionDecision` 은 따른다 (위 표). 그래서 stoner 가 띄운 Claude 작업 세션은 **확인창이 뜨기 전에** PreToolUse hook 이 답을 기다려 직접 허용·거부한다 (사용자 결정 2026-12-12, 방향 1).

- 대상: `STONER_HOOK_DECIDE=1` 로 띄운 Claude 작업 세션 (`ingress.LaunchProfile.argv(worker=True)`)이고 `spawned_work` 에 열린 기록이 있는 세션. dispatcher·사용자 세션·Codex 는 그대로. 설치: `PreToolUse` 에 matcher `Bash|Edit|Write|MultiEdit|NotebookEdit|WebFetch|mcp__.*`, timeout 660초, 명령 앞에 `[ "$STONER_HOOK_DECIDE" = 1 ] || exit 0;` (표지 없는 세션은 Python 을 띄우지 않음). guard 의 PreToolUse hook(5초 감시 시계)은 그대로 따로 돎
- 확인창 예측(`would_prompt`): 권한 모드 `default`·`acceptEdits` 만. 관리·사용자·프로젝트(cwd 에서 git 루트까지) 설정의 `permissions` 를 읽어 deny·ask 규칙에 맞으면 기다리지 않음(ask 는 hook allow 로 못 넘김), allow 규칙·Claude 읽기 전용 명령(일부 목록)에 맞으면 안 물을 것으로 봄. Bash 는 `&& || ; |` 로 나눠 모든 조각이 허용이어야 안 물음, 치환·리다이렉트·환경 변수 접두사는 물음. 편집은 `acceptEdits` 면 cwd 안은 안 물음. 그 밖의 도구·모르는 모양은 기다리지 않음. 세션 중 '다시 묻지 않음' 으로 늘어난 규칙(설정 파일에 안 남은 것)은 모름 → 그때는 한 번 원격으로 더 물음. auto 모드는 분류기 판단이라 예측하지 않음 (기존 키 입력)
- guard 가 판정을 내는 호출·보호 중인 세션은 기다리지 않음: 같은 이벤트의 hook 결정은 deny > ask > allow 로 합쳐져 guard 의 ask 를 여기 allow 로 못 넘김
- 기다림: `remote_ask` 를 `mode=hook`·`queued` 로 기록 (자리 비움 허용 목록은 적용 안 함) → listen 이 채널에 [허용][거부] (탭이 없어도 버튼, 글에 "N초 안에 답이 없으면 탭 확인 창으로"), 웹 '내 답 필요' 에도 바로 보임. `remote_hook_wait_sec`(기본 90, 최대 600, 0 이면 끔) 동안 1초마다 묻고 답이 오면 `allow`·`deny`, 결정 없이 끝나면(시간 초과·행이 닫힘·SIGTERM/SIGHUP/SIGINT 로 끊김) 행을 `timeout` 으로 닫음 → 평소 확인창과 기존 키 입력 길. 대기 상태는 `queued`·`posting`(listen 이 채널에 올리는 중)·`forwarded`·`sent`. SIGKILL 처럼 정리할 틈이 없으면 listen 이 그 토큰의 마지막 `get` 시각을 보고 5초 넘게 없었으면 `put` 을 `gone` 으로 거절 → 버튼은 `timeout` '⌛ 만료' 로 닫힘 (거짓 '✅ 허용함' 없음). 기다리는 동안 할 일표에 '권한 확인' 대기로 보이고(탭은 옮기지 않음) 끝나면 풂
- 위험 작업(`remote.classify`): 원격 승인 세션 중일 때만 기다림 (listen 소켓 `waive` 로 서명된 답을 받아 확인). 아니면 기록하지 않고 바로 결정 없음 → 평소 확인창·PermissionRequest 기록·승인 전용 대화 `/run` 코드 길
- 답의 근거: **listen 메모리만**. 채널 버튼·웹·dispatcher 답은 `remote._answer` 가 listen 소켓(`hook-decide.sock`)에 `put` (listen 키로 HMAC) → listen 은 처음 받은 답만 둠 → hook 은 `get` 응답이 nonce·token·답에 묶인 지금 listen 키의 HMAC 일 때만 믿음. 키(`hook-decide.key`, 0600)는 listen 이 뜰 때마다 새로 만들고 끝나면 지움. listen 이 없으면 기다리지 않고, 넘기지 못한 답은 "listen 에 답을 넘기지 못함" 으로 알림. DB 의 `remote_ask.answer`·`state` 는 기록·표시용이고 hook 은 그것으로 허용하지 않음 (기다림을 멈추는 데만 씀). 같은 계정 프로세스가 키 파일을 읽어 답을 꾸미는 것은 `workapprove`·`guard_exception` 과 같은 전제로 막지 못함

## 원격 승인 세션 (`approval_session.py`)

허용 사용자가 채널 1:1 대화로 말을 보내면(버튼 누름·전달된 글·다른 사람 말·relay 모드는 아님) `remote_approval_hours`(기본 8, 최대 24, 0 이면 끔) 동안 그 채널의 **위험 권한 확인도 일반 확인처럼** 보낸다: 내용(비밀값 글자만 가림, 아래 "가린 곳이 있는 명령")과 [허용][거부] 버튼, dispatcher 중계도 같음. 승인 전용 대화의 `/run` 코드로 보내지 않는다. 버튼 답은 다른 확인과 같은 키 입력 경로.

- 보안 모델 (사용자 결정 2026-12-11): 메신저 계정이 탈취됐다면 `/run` 코드도 같은 메신저로 받으므로 건별 확인의 이득이 작다. '최근에 사용자가 그 채널에서 직접 말을 걸었음' 을 근거로 삼고 시간으로 끊는다
- 근거는 **listen 메모리에만** (DB 에 두지 않음 — 작업 세션이 DB 행으로 꾸미지 못하게). listen 이 다시 뜨면 사라지고 다음 말에서 새로 시작
- 말할 때마다 늘리지 않음. 끝나면 다음 말이 새로 시작하고 "🔓 원격 승인 세션 시작 — … 까지" 를 따로 한 글로 알림
- `/approval` 남은 시간, `/revoke` 바로 끝냄 (두 명령은 세션을 새로 시작하지 않음). 승인 전용 대화(그룹)에 쓴 말과 1:1 대화의 `/run` 으로는 시작하지 않고, `/revoke` 는 그 대화에서도 받음
- DB 의 `danger` 는 그대로 두고 게시할 때만 일반 확인으로 바꿈 (`remote._waived`). 글에 "⚠️ 위험 패턴(종류) — 원격 승인 세션 중이라 버튼으로 답함" 한 줄 (글의 첫 줄)
- 그대로인 것: 자리 비움(`mode` 있는 행), 잘린 명령(버튼 없음), 작업 세션 자체의 위험 명령 차단(guard·bypass 가드)

## 웹 탭 화면 (`tabscreen.py`)

웹 '내 답 필요' 의 각 확인에 **탭 화면 보기**: `GET /api/sessions/<id>/screen` 이 그 세션 터미널(cmux·herdr·Orca) 화면 40줄을 그대로(비밀값 모양만 가림) 돌려주고, `POST /api/sessions/<id>/keys` `{hash, key}` 로 키를 넣는다. 키: `1`–`9`·`y`·`n`·`enter`·`up`·`down` 만 (자유 글·Tab 없음 — 쓰기 웹 토큰은 같은 계정 작업 세션도 읽을 수 있어 확인창 답 범위로 좁힘). dispatcher·보호 중인 세션 탭은 403 `protectedSession`.

- `n` 은 **거부**: 권한 확인창이 떠 있으면(`top_risk.asks_permission`) 거부 단추와 같은 키(Esc, 새 단축키 줄 창은 `ctrl+x d`)를 넣고 `decision: n` 을 남김. 늘 한 번에 됨. 보낸 뒤 화면을 다시 읽어(`remote.refuse`, 최대 1.5초) 창이 닫혔을 때만 거부로 적음. 그대로면 `sent: false`, `error: stillOpen` 이고 `web_screen_key` 에 `answered: false`. 웹의 거부 단추(`/answer`)도 같음. 12-25 실측: Claude 2.1.358 창은 Esc 에 닫히고 글자 `n`·`y` 에는 반응 없음, Codex 0.179.0 은 Esc·`n` 둘 다 닫힘. 작업 중인 화면이나 질문 창에서는 글자 `n` 그대로 (Esc 는 도는 턴을 멈추므로)
- 넣기 직전 화면을 다시 읽어 **보여 준 화면과 해시가 정확히 같을 때만** 넣음 (sha256, 줄 끝 공백·끝 빈 줄만 무시). 다르면 넣지 않고 새 화면·해시를 돌려줌 → 비슷한 창 오입력·'창 없음' 거짓 실패 대신 사용자가 지금 화면을 보고 다시 누름
- 화면의 창이 위험하거나 가린 곳이 있거나 읽을 수 없으면(`top_risk.of_screen`: 기록과 같은 창이면 그 기록, Codex 는 hook 이 남긴 원문, 없으면 화면의 명령을 `actkind`·`DANGER` 로), `n`·위·아래를 뺀 모든 키(`tabscreen.allows`. 보기 글이 'No' 여도 같음: 작업 세션이 자기 터미널에 가짜 보기나 가짜 창을 쓸 수 있어 글을 믿지 않음)는 `confirm`('허용'·`allow`)이 있어야 넣음. 없으면 `sent: false`, `error: confirmDanger`
- 화면의 창이 기록한 요청 하나와 확실히 같고(`remote._is_open`) 고른 번호의 보기 줄이 화면에 하나뿐이며 Yes·No 로 시작하면 `remote.keyed` 가 `_answer` 와 같게 `done`·`answer` 를 적고 `web_approval` 도 남김. `y` 처럼 뜻이 확실하지 않은 키나 다른 창이면 키만 넣고 답으로 적지 않음
- Codex 창의 허용도 닫힌 것을 확인한 뒤에만 답으로 적음. 그 대기에 다른 명령이 없으면 명령이 도는 동안 '내 답 필요'에서 빠짐(`waittab._answered_by_key`)
- 기록이 없는 창(Codex)에 한 답은 `web_screen_key` 에 `decision` 과 `asked`(비밀값을 가린 명령)로 남고, 연결된 브라우저의 기록·대화·내 응답에 나옴
- remote_ask 기록이 없거나 여러 개인 창(Codex·MCP·여러 보기 질문 등)도 답할 수 있음
- 쓰기 모드에서만 (보기 전용 모드는 405). 화면 읽기·키 입력은 DB 쓰기 잠금 밖에서, 기록(`event_log` `web_screen_key`)·알림만 짧은 트랜잭션
- 웹 권한 답(`/answer`)과 웹이 띄운 Codex 대화(`/api/codex`)도 같은 `top_risk` 로 위험 작업 허용에 `confirm`('허용'·`allow`) 재입력이 필요하고, 위험 작업의 보기·글 답은 403 `permissionAtTerminal` (main 과 같음)

### 가린 곳이 있는 명령 (`shellmask.py`·`hiddenask.py`)

밖에서는 채널이 유일한 답할 길이라 버튼을 빼지 않는다 (사용자 결정 2026-12-24). 대신 무엇이 실행되는지 보이게 하고 두 번 누르게 한다.

- `shellmask.hide`: 무엇이 비밀값인지는 `incident`·`runask` 의 규칙, 어디서 끝나는지는 셸 문법으로 정한다. 따옴표 밖의 값은 그 낱말까지만 가려 뒤의 `|` `;` `&&` 줄바꿈 리다이렉트와 `$(…)`·백틱은 보인다. 더 큰 따옴표 안·heredoc·짝이 안 맞는 글처럼 끝을 모르면 넓게 가린다. 규칙은 원문의 자리만 정하고 글은 마지막에 한 번 만들어, 가린 곳 수는 실제로 지운 곳의 수다 (명령에 든 `[가림]` 글자는 세지 않음)
- `unsure` → 글에 "가린 곳 안에서도 명령이 실행될 수 있음" 한 줄: 끝을 모를 때, 가린 글에 실행될 글자가 있을 때, 가린 값을 담은 변수가 다시 쓰일 때(`token=…; . $token`. `curl` 에 넘기는 것은 뺌), 셸·`eval`·`xargs`·파일이나 인터프리터의 `-c`·`-e` 로 들어갈 때, 명령 자리에 변수가 올 때, 비밀값인지 프로그램 이름인지 모를 때(`sudo ./sk-…`)
- Bash 가 아닌 도구는 `shellmask.hide_data`: JSON 은 키 이름으로 값 전체를, 주소·머리말은 같은 규칙으로 가림. 명령에서 가린 값은 에이전트 설명에서도 지움
- 프로그램마다 비밀값이 오는 자리가 달라 모두 알 수는 없음 (`shellmask._PLACES` 에 흔한 것). 모르는 모양은 그대로 보임
- 비밀값을 보일지 덜 보일지 고를 때는 늘 덜 보이는 쪽. 자르기 전에 가리고(`remote.shown`), 전체 기록이 없는 긴 명령은 끝의 잘린 낱말을 뺌
- 허용하면 실행되는 것이 잘려 보이면 버튼이 없음 (`remote.too_long`, 가리고 풀어 쓴 글의 길이로 셈). 길면 전문을 먼저 올리고 버튼을 붙임
- 허용은 버튼과 함께 보낸 글의 요청에만 (`remote.refused`, 묶음 승인도 같음): 보낼 때의 요청을 listen 메모리에 두고(`hiddenask.posted`), 누를 때 기록이 다르면 거절. listen 이 다시 떠 모르면 권한 확인은 모두 `/pending` 으로 새 버튼을 받음. 원격 승인 세션이 끝나면(`/revoke` 포함) 그 세션이라서 붙인 버튼도 허용은 안 됨. 거부는 늘 받음
- 글에 보이는 명령은 화면의 창과 견주는 바로 그 값 (`remote._asked`). 위험 여부는 보낼 때 명령으로 다시 봄. 제목·도구 이름은 한 줄 60자까지. 채널이 글을 자를 길이면 버튼이 없고, Slack 에서 명령 답글을 못 올리면 버튼을 내림
- 질문의 보기 버튼은 권한 확인에 답하지 못함: 번호는 허용이 아니고, 화면이 권한 창이거나 물음과 첫 보기(`Yes`)가 권한 창과 똑같으면 화면과 맞지 않는 것으로 봄
- 묶음 승인에는 가린 곳이 있거나 긴 명령을 넣지 않음 (개별 글에서만)
- [허용] → 답하지 않고 새 글로 "가린 곳이 N군데 있습니다. 그래도 허용할까요?" [취소][그래도 허용] (`rh:<token>:<y|n>:<일회용 값>`). [거부]는 한 번에
- 두 번째 버튼은 그 token·대화·처음 누른 사람에게만, 60초 안에 한 번. 일회용 값은 listen 메모리에만. 그사이 기록된 명령이 달라졌거나 원격 승인 세션이 끝났으면 거절. 화면 확인·키 입력은 다른 버튼과 같은 `remote._answer`
- 승인 세션 전에 버튼 없이 알린 위험 확인은(권한이 넓어지는 변경), 세션이 열린 뒤 `/pending` 이 창이 아직 떠 있는지 보고 새 버튼을 줌

## 답 결과 알림 (`answered.py`)

확인창에 답한 결과를 그 창을 띄운 세션과 살아 있는 dispatcher 에 `event` 메시지(발신 `stoner`, 6시간)로 남긴다: 누가(웹·채널·dispatcher·웹 탭 화면), 무엇을(허용·거부·보기), 결과(허용함·만료·화면에 창 없음·명령 다름·터미널 모름·키 입력 실패), 도구·명령 앞부분(비밀값 가림). `remote._answer` 가 창을 닫는 모든 결과와 닫지 못한 실패, 웹 탭 화면 키. 답이 창에 들어가지 않은 결과(만료·터미널 모름·명령 다름·키 입력 실패 등)는 그 세션에 보내지 않고 dispatcher 에만, 허락이나 거부가 아니라고 적어 보낸다. dispatcher 가 답한 것(`answer_forwarded`)은 dispatcher 에게 되돌려 보내지 않음. 알림 실패는 답 처리에 영향 없음 (사건으로만 남김).

## Codex 작업 세션

In the default worker path, a trusted Codex `PermissionRequest` hook records approval-wait status and returns immediately. The listener posts a status-only notice to the configured private conversation. The user reviews and answers the request in the native Codex prompt. `/pending` shows the local wait, and `remote_answer off` stops automatic notices. Listener startup and shutdown discard queued notices and invalidate any buttons from the previous worker implementation. An explicitly enabled global away mode retains its existing behavior.

Worker approval buttons are deferred until the worker sandbox can exclude writes to the stoner data directory.

On SIGTERM, the listener waits for its management thread to finish before invalidating queued worker notices. Startup also invalidates notices left by a forced stop. The direct-link Stop button is unavailable during a Codex approval wait.

Legacy remote approval callbacks require both the posted message ID and the callback's message ID to match in the same conversation.

## 설정

| 키 | 기본 | 뜻 |
|---|---|---|
| `remote_answer` | on | off 면 기록·전송 안 함 |
| `remote_answer_ttl_sec` | 600 | 버튼 유효 시간 (자리 비움에서는 답을 기다리는 시간) |
| `remote_hook_wait_sec` | 90 | stoner 가 띄운 Claude 작업 세션에서 PreToolUse hook 이 답을 기다리는 시간 (초, 최대 600, 0 이면 끔) |
| `remote_away` | 꺼짐 | 자리 비움. Telegram `/away on\|off` 로 바꿈 |
| `remote_away_policy` | `safe` | 자리 비움 중 원격 허용 범위. `safe`: 위 허용 목록만 · `legacy`: 위험 패턴만 거름 |
| `remote_safe_commands` | | `safe` 가 허용할 읽기 전용 명령 추가 (쉼표로, 앞 낱말 일치. 예: `make lint,npm test`) |
| `remote_via_dispatcher` | `buttons` | `buttons`: 버튼으로 답하는 권한 확인만 채널로 바로, 위험 작업·질문·급하지 않은 알림은 dispatcher 를 거침 · `on`: 모두 거침 (v0.2.27 까지의 기본) · `off`: 모두 바로 |
| `remote_relay_max_sec` | 0 (끔) | `remote_via_dispatcher on` 일 때만 뜻이 있음. 버튼으로 답하는 권한 확인을 dispatcher 가 이만큼(초) 보내지 않으면 stoner 가 대신 보냄 |
| `remote_dispatcher_danger_detail` | on | 위험 작업을 dispatcher 에 넘길 때 비밀값을 가린 전문·구조화 요약을 붙임. off 면 예전처럼 위험 이름만 |
| `remote_grant` | on | off 면 '같은 종류 허용' 버튼을 달지 않고 남은 허용도 쓰지 않음 (지금은 승인 저장소 신뢰가 꺼져 있어 on 이어도 꺼짐) |
| `remote_grant_min` | 30 | '같은 종류 허용' 시간 (분, 1~30) |

## 저장

`remote_ask` 테이블 (`store.py`). state: recorded → queued → (forwarded →) sent → done | stale | expired | failed. 7일 지난 기록은 지운다.
dispatcher 중계: `forwarded_at`·`forward_msg`(dispatcher 에 넘긴 메시지), `ask_msg`(버튼을 붙일 dispatcher 채널 글).
`grant_kind`·`grant_root`: '같은 종류 허용' 버튼을 달 수 있으면 그 종류와 판정한 worktree. `remote_grant`: 사용자가 준 허용 (세션·종류·누른 사람·token·만료·끈 시각·worktree).

## 범위 밖 (v1)

- 버튼(`send_buttons`)이 없는 채널에는 보내지 않음 (`ingress.remote_flush`)
- Slack 에서 `/away on|off`: Slack 은 `/` 로 시작하는 글을 slash command 로 보고 막음. 지금은 `stoner config set remote_away on|off`
- 여러 질문·여러 개 고르기 질문의 버튼
- 자리 비움이 아닐 때의 Codex (Notification hook 이 없음)
