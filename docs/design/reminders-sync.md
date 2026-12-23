# stoner 사용자 메모 ↔ macOS 미리알림(Reminders) 연동 — 설계

> 사용자 원문 (telegram #87ac8eb5): "스토너 메모를 맥의 미리알림 앱과 연동하는기능을 하면 좋을 것 같은데? (대신 사용자 메모만)"

기능은 **opt-in** 이며 켜지 않으면 기존 동작 변화 0. 1단계 구현: `src/stoner/reminders.py`·`reminders_osa.py`·`reminders.applescript`.

## 결정 (2026-12-06, 사용자 터미널 #063b3a67) — 구현은 이 절을 따름

| 항목 | 결정 | 근거 |
|---|---|---|
| 대상 판정 (#174 보완, dispatcher #7430c5bd) | **종류가 아니라 작성 주체로 거름**: 사람이 직접 남긴 근거가 있는 메모만 (`memo.HUMAN_SQL`) | 열린 pending 대부분이 dispatcher·에이전트 메모라 종류로 거르면 미리알림이 에이전트 메모로 덮임. `author` 가 비었다는 것만으로는 사람으로 안 봄 — 세션을 모르는 MCP·Rust MCP·옛 메모도 비어 있음. 근거: 새 칸 `memo.origin` = `top`(TUI 입력) · `terminal`(세션 없음 + 에이전트 표지 없는 TTY, `guard_exception.person_at_terminal`) · `channel`(채널 /memo), 또는 `inbound.memo_id`. 세션이 origin 을 주장해도 author 가 있으면 저장 안 함. 근거 없는 옛 메모는 안 보냄 (채널 /memo 로 들어온 것만 inbound 로 인정) |
| approved 메모 | **보내지 않음** (설정으로도 켜지 않음) | 사용자 결정. 할 일이 아니라 허락 범위이고, 폰 체크가 허락 철회로 읽힐 위험·허락 문구가 iCloud 에 올라가는 문제를 없앰. 사용자가 기록하려고 남긴 메모(note·pending)만 |
| 실행 방식 | **메모 저장을 막지 않는 비동기** | 사용자 결정. `memo.add`·`edit`·`done` 이 저장(커밋)한 뒤 켜져 있으면 별도 프로세스(`stoner reminders sync --quiet`, 새 세션·입출력 없음)를 띄우고 바로 돌아옴. 띄우기·미리알림 호출이 실패해도 메모 저장은 그대로, 실패한 op 의 연결은 안 바꿔 다음 회차에 다시 |
| 역방향 범위 | 추천안 B: **완료 체크만** | 닫는 방향 1비트라 안전. 미리알림에서 새 항목 → 메모는 iCloud 기기 전부가 stoner 입력 경로가 되는 새 신뢰 경계라 2단계 |
| 목록 계정·제목 | 추천안: **기본 계정(보통 iCloud) + 본문 첫 줄(redact, 80자)** | 폰에서 보는 것이 이 기능의 목적. 둘째 줄부터·세션·경로·근거는 안 보냄. 내용을 숨기려면 `reminders_title=id`. 목록은 **늘 미리알림 앱의 기본 계정 안**에서 찾고 만듦 — `reminders_list` 는 이름만 정하고 계정은 못 고름. iCloud 에 안 올리려면 미리알림 앱 설정에서 기본 계정을 "나의 Mac에" 로 바꿀 것 (설치 때도 이렇게 안내). 계정을 따로 고르는 설정은 Known gaps |
| 주기 | 추천안: **5분 launchd** (+ 위 비동기 즉시 반영) | 즉시 반영은 비동기 kick 이 맡고, launchd 회차는 실패·권한 창·Rust MCP 등 Python 밖에서 바뀐 메모를 따라잡는 재시도 역할. 5분이면 Reminders.app 을 자주 깨우지 않음 |

Codex 1차 리뷰(#525760be) 반영:
- 사람 근거는 **지금 본문**에 묶임: `memo.origin_hash`(origin 을 붙인 때의 본문 해시). 근거 없이 본문을 고치면(Python·Rust MCP·세션) 해시가 달라져 대상에서 빠지고 미리알림에서 지움. 사람이 고치면(`stoner memo --edit` 사람 터미널, top) 다시 묶음. top 도 `person_at_terminal` 일 때만 근거. 옛 채널 /memo 메모는 받은 원문에 지금 본문이 그대로 있을 때만.
- 제목 가림: `userrun.redact_output`(Bearer·API 키 할당·AWS·JWT·GitHub 등) + 32자 넘는 이름 없는 토큰. 실패 출력에는 메모 번호·코드만.
- 목록은 기본 계정(`default account`) 안에서만 찾고 만듦. 저장된 `list_id` 와 다르면 사용자 삭제가 아니라 새 목록에 다시 만듦 (옛 목록 항목은 그대로 남음).
- 메모 칸은 `stoner #ID · <만들기 표식>`. 표식은 만들기마다 새로 뽑아 `reminder_create` 에 먼저 적고, 복구는 표식이 정확히 하나 맞을 때만, 그 회차에는 체크를 가져오지 않음 → 다른 DB 의 같은 번호 메모와 섞이지 않음.
- 체크 가져오기는 한 트랜잭션(`BEGIN IMMEDIATE`) 안에서 연결·종류·사람 근거·계획 때 본 상태를 다시 확인. 만들기·고치기도 적용 직전에 다시 읽어 바뀌었으면 이번 회차에서 뺌 (적용과 osascript 사이의 짧은 틈은 남음 → 다음 회차가 바로잡음).
- `--dry-run` 은 아무것도 안 씀: relink 는 예정만, 목록이 없으면 `peek` 로 만들지 않음.
- op 실패는 `reminder_fail` 에 메모별로 기록하고 다음 시도를 늦춤 (5분부터 두 배, 최대 6시간). 5번 연속이면 `reminders_stuck` health + 조치 필요 안내. 종료 코드 2. purge 는 지우기에 성공했거나 이미 없는 것의 연결만 지움.
- `install-reminders` 는 launchd 등록이 성공한 뒤에만 켬. 재설치가 실패하면 이전 plist 로 되돌림.
- 테스트는 detached 자식을 절대 띄우지 않음 (conftest `_no_detached_reminders`) + osascript 어댑터는 pytest 환경에서 거부.

Codex 2차 리뷰(#f05490ac) 반영:
- **업그레이드 첫 동기화가 미리알림을 지우지 않음**: 연결된 메모에 사람 근거가 없으면(이전 버전에서 올라와 `origin_hash` 가 빔, 근거 없는 편집) 지우지도 고치지도 않고 **보류**. 새 본문은 안 보내고(유출 없음) 사용자 항목도 안 지움(손실 없음). 지우는 것은 메모가 사라졌거나 종류가 대상에서 빠졌을 때(approved·done)뿐.
- 본문을 직접 준 편집만 새 근거 (기한·종류만 고친 사람은 본문 작성자가 아님). 옛 채널 근거는 `/memo [티켓]` 머리를 뗀 원문과 본문이 **정확히 같을 때**만.
- 계정: 위 표대로 문서·설치 안내를 구현에 맞춤.
- 만들다 멈춘 요청(`reminder_create`)은 목적지 목록 이름도 적음. 설정을 바꾼 뒤엔 옛 목록에서 표식이 맞는 항목을 지우고 새로 만듦 (B 에 두 개 안 생김). 메모가 대상에서 빠졌으면 표식이 맞는 고아 항목을 지움. purge 도 이 고아를 지움.
- 지우기도 적용 직전에 메모·연결을 다시 확인 (그새 다시 대상이 됐으면 안 지움).
- 미리보기는 dirty 신호를 소비하지 않고 오류를 health 에 남기지 않음.
- purge 는 (정리, 실패) 수를 돌려주고 `install-reminders --uninstall --purge` 는 실패가 있으면 종료 코드 1.
- 재설치와 이전 등록 복구가 모두 실패하면 연동을 끄고(5분 회차가 없으니 즉시 반영도 끔) 따로 알림.

Codex 3차 리뷰(#1c6db822) 반영 — 모두 '원격 생성 직후 연결 기록 전 중단':
- 고아 정리(회차·옛 목록·purge)도 표식이 **정확히 하나**일 때만 지움. 둘 이상이면 사용자 복사본일 수 있어 아무것도 안 지우고 표식을 남김(보류, purge 는 실패로 셈).
- 연결 복구 때 사용자가 미리알림에서 이미 완료했으면 **완료 쪽을 따름**: 원격 체크는 그대로 두고 연결만 잇고, 다음 회차가 보통 경로(다시 확인·충돌 규칙)로 메모에 가져옴. 미완료 메모와 미완료 항목은 그대로. 연결 전 메모가 완료인 경우는 후보가 아님(열린 메모만 읽음).
- 이미 연결된 메모의 목록이 바뀌었으면 새로 만들기 전에 새 목록의 미완료 만들기 표식부터 대조: 하나면 그걸로 잇고, 둘 이상이면 보류.

### Known gaps (기능은 기본 off)

- **실기기 미검증**: 실제 미리알림·iCloud·TCC 권한·launchd 동작은 아직 안 돌려 봄 (0단계 스파이크). 첫 사용 전에 사람이 임시 목록으로 한 번 확인할 것.
- **계정 선택 없음**: 늘 기본 계정. 계정을 따로 고르는 `reminders_account` 는 후속.
- **보류된 연결**: 근거를 잃은 메모의 미리알림은 마지막으로 보낸 제목으로 남음. 사람이 본문을 다시 고치거나(`stoner memo --edit`, top) `--relink` 해야 다시 이어짐. 보류 목록을 보여 주는 명령은 후속.
- **적용과 osascript 사이의 틈**: 적용 직전 다시 확인한 뒤 osascript 가 쓰는 짧은 사이의 변경은 다음 회차가 바로잡음.
- **같은 표식 항목이 둘 이상**(사람이 복제 등): 어느 것이 원본인지 몰라 잇지도 새로 만들지도 않음.
- 목록을 바꾼 뒤 **연결된** 옛 목록 항목은 지우지 않고 남김 (사용자가 쓰던 목록일 수 있어서).

구현에서 설계와 달라진 점:
- `reminder_link` 에 `pushed_done` 칸 추가 — 마지막으로 맞춘 완료 여부. 체크를 어느 쪽이 바꿨는지 가리는 데 해시보다 정확함 (해시는 제목·기한만).
- 설치는 기존 관례대로 `stoner install-reminders [--every 300] [--dry-run] [--uninstall [--purge]]` (설계 문서의 `install reminders` 대신). 켜면 `reminders_enabled=1` (stoner config 로는 못 켬).
- 동시 실행: 데이터 폴더 `reminders.lock`(flock). 이미 돌고 있으면 새 프로세스는 바로 끝나고, 돌던 쪽이 `reminders.dirty` 표시를 보고 한 번 더 돎 (최대 3회).
- `approved` 다시 열기 규칙(2절)은 approved 를 안 보내므로 필요 없음. kind 가 approved 로 바뀐 메모는 대상에서 빠져 미리알림에서 지움.
- 0단계 스파이크(권한 귀속)는 실제 미리알림을 건드리지 않는다는 조건으로 아직 안 함 — 3.4 의 ⚠️ 그대로. 메모를 터미널에서 바꾸면 kick 프로세스의 권한은 터미널 앱 기준으로 물을 수 있음.

## 0. 요약 (추천안)

1. **대상**: TUI 메모 탭의 `user` 판정(`docs/design/tui-audience-lineage.md` 8.2, PR #162)과 **같은 함수**를 씀. 그중 열린 `note`·`pending` 만 기본으로 보내고, `approved`(허락 범위)는 기본 제외, `done` 종류(끝난 일 기록)는 안 보냄.
2. **방향**: 1단계는 **stoner → 미리알림 + 완료 체크만 되돌림** (미리알림에서 체크 → `memo --done`). 미리알림에서 새로 만든 항목 → 메모 생성은 2단계(별도 결정).
3. **수단**: `osascript`(AppleScript, `on run argv` 로 값 전달) 한 번 호출에 한 주기 분량을 묶어 처리. EventKit 은 서명된 앱 번들·Info.plist 사용 문구가 필요해 지금 배포 방식(uv/homebrew Python + Rust 네이티브)과 맞지 않음 → 3단계 후보.
4. **실행**: 새 launchd 에이전트 `stoner reminders sync` (기본 300초). 기존 `sync`·`listen` 안에 넣지 않음 — Reminders.app 이 느리거나 권한 창이 떠도 sync·텔레그램이 멈추지 않게.
5. **매핑**: 새 표 `reminder_link` (메모 ID ↔ 미리알림 ID). 기존 표는 그대로, `CREATE TABLE IF NOT EXISTS` 추가만. 보내는 필드는 **본문 첫 줄(80자, `channels.redact` 적용) + `stoner #ID` + 기한(until_at)** 뿐.

## 1. "사용자 메모" 판정

### 1.1 판정식 — TUI 8.2 와 같게

```
user(memo) :=  memo.author IS NULL                                  -- top·터미널에서 직접
            OR EXISTS (SELECT 1 FROM inbound i WHERE i.memo_id = memo.id)  -- 채널 글이 메모로
            OR memo.kind = 'approved'                                -- 근거 source 가 사용자 채널 메시지로 검증된 것만 저장됨
```

- 구현은 TUI 와 **하나의 함수/SQL 조각**을 공유 (`memo.audience_sql()` 같은 이름으로 `memo.py` 에 두고 TUI·reminders 가 함께 import).
  둘이 따로 구현되면 TUI 에 "사용자" 로 보이는데 미리알림에 안 가는(또는 반대) 어긋남이 생김. PR #162 가 먼저 머지되면 거기서 빼내고, 아니면 이 기능 PR 이 함수를 만들고 #162 가 씀.
- `author` 가 세션 ID 인 메모는 위 셋에 안 걸리면 agent → **절대 안 보냄**.

### 1.2 종류별 보낼지 (기본값)

| kind | 기본 | 이유 |
|---|---|---|
| `note` | 보냄 | 사용자가 남긴 할 일·기억할 것 — 미리알림 용도와 맞음 |
| `pending` | 보냄 | 기다리는 일. 미리알림에서 보이면 좋음 |
| `approved` | **안 보냄** (설정으로 켬) | 할 일이 아니라 "에이전트에게 미리 준 허락 범위". 미리알림에서 체크 = 허락 철회가 되는데 사용자가 그 의미로 누른다는 보장이 없음. 또 허락 범위 문구(레포·PR 번호)가 iCloud 에 올라감 |
| `done` | 안 보냄 | 이미 끝난 일의 기록 |

본문 머리표로 정해지는 kind(`body_kind`)도 `Memo.kind` 를 그대로 씀 (저장 칸이 비어도 같은 판정).

### 1.3 상태별

- 열린 메모만 **새로** 만듦. 켜는 순간 이미 닫힌 메모는 안 보냄 (첫 실행에 수백 건이 쏟아지지 않게).
- 이미 연결된 메모가 닫히면 → 미리알림도 완료로.

## 2. 방향: 단방향 + 완료만 역방향 (추천)

| 안 | 장점 | 단점 |
|---|---|---|
| A. 단방향 stoner → 미리알림 | 가장 단순, 충돌 없음 | 폰에서 체크해도 stoner 메모는 열린 채 → 다음 주기에 다시 미완료로 돌려야 하나? 사용자에겐 "체크가 안 먹는" 경험 |
| **B. A + 완료 체크 역방향** (추천) | 폰에서 체크 → `memo --done` 이 자연스러움. 닫는 방향이라 안전 | 완료 해제·삭제 처리 규칙 필요 (아래) |
| C. 완전 양방향 (제목 수정·새 항목도 가져옴) | 미리알림을 메모 입력창으로 씀 | iCloud 에 로그인한 모든 기기가 stoner 입력 경로가 됨 → 새 신뢰 경계. 제목 충돌 규칙 필요 |

B 의 규칙 (stoner 가 SSOT, 미리알림은 보기 + 체크 버튼):

| 일어난 일 | 처리 |
|---|---|
| 미리알림에서 완료 체크 | `memo.done(id, now)` (사람이 한 일이라 `author` 는 안 바꿈). event_log `memo_done` `source='reminders'` 남김 |
| 미리알림에서 완료 해제 | note·pending: `memo.done(undo=True)`. **approved: 다시 열지 않음** — `done(undo)` 는 마지막 변경 뒤의 사용자 메시지 근거가 필요(`_checked`)한데 미리알림 체크는 그 근거가 아님. 미리알림을 다시 완료로 돌리고 event_log 에 "approved 메모는 채널에서 다시 허락" 남김 |
| 미리알림에서 제목 수정 | 무시하고 stoner 본문으로 덮어씀 (다음 주기). 단 덮어쓰기는 stoner 쪽 `changed_at` 이 바뀌었거나 보낸 해시와 다를 때만 → 사용자가 고친 제목이 매 주기 깜빡이지 않게, 실제로는 "stoner 쪽이 바뀌면 이김" |
| 미리알림에서 삭제 | 메모는 **열린 채 둠** (삭제 ≠ 끝냄). `reminder_link.removed_at` 적고 다시 만들지 않음. `stoner reminders sync --relink ID` 로 되살림 |
| 미리알림 "stoner" 목록에 사람이 새 항목 추가 | 1단계: 손대지 않음 (가져오지도 지우지도 않음). 2단계 결정 대상 |
| 같은 주기에 양쪽이 다 바뀜 (stoner 에선 열기, 미리알림에선 체크) | 마지막 sync 이후 stoner `changed_at` 과 미리알림 `modification date` 중 늦은 쪽. 같으면 stoner |

## 3. 연동 수단

### 3.1 비교

| | EventKit (Swift/ObjC, Rust objc2) | **osascript (AppleScript)** | Shortcuts (`shortcuts run`) |
|---|---|---|---|
| 권한 | "미리알림" 전체 접근(TCC). macOS 14+ `requestFullAccessToReminders` — **Info.plist 의 `NSRemindersFullAccessUsageDescription` 이 없으면 요청 자체가 거부/종료**. Python 인터프리터에선 불가, Rust 바이너리면 `__TEXT,__info_plist` 섹션을 넣고 서명해야 함 | "자동화 → Reminders" (Apple Events, TCC). 처음 한 번 확인 창 | 단축어마다 권한 + 사용자가 단축어를 직접 만들어 둬야 함 |
| 서명 | 사실상 필요 (ad-hoc 이라도 업데이트마다 권한 재요청 위험) | 불필요 (`/usr/bin/osascript` 는 Apple 서명) | 불필요 |
| 안정 ID | `calendarItemIdentifier` | `id of reminder` (`x-apple-reminder://<UUID>`) | 꺼내기 번거로움 |
| 속도 | 빠름 | 느림 (목록 하나 수십 건이면 1~3초, 수백 건이면 더) — 우리 목록 크기면 충분 | 느림 |
| 배포 영향 | homebrew·uv 설치물에 서명 단계 추가 | 없음 | 단축어 배포 필요 |

**추천: osascript.** 대상이 "stoner" 목록 하나·열린 사용자 메모 수십 건이라 속도 문제가 없고, 서명·번들 없이 지금 배포 그대로 됨.
EventKit 은 목록이 커지거나 변경 알림(`EKEventStoreChangedNotification`)으로 즉시 반영이 필요해지면 `native/` 에 3단계로.

### 3.2 호출 방식 (보안·가드 관점)

- 스크립트는 **패키지에 들어 있는 고정 파일** (`src/stoner/reminders.applescript`) 을 `osascript <파일> <json>` 으로 실행. 메모 본문을 스크립트 문자열에 끼워 넣지 않음 (`ingress.py` 의 `on run argv` 방식과 같음) → 본문 속 따옴표로 AppleScript 주입 불가.
- 입력: 한 주기 분량 작업을 JSON 하나로 (`{"list":"stoner","ops":[{"op":"upsert","memo":88,"rid":null,"title":"...","due":...,"done":false}, ...]}`), 출력: 목록 전체 현재 상태 JSON (`rid, completed, modified, title, notes`). AppleScript 의 JSON 처리는 `use framework "Foundation"` 의 `NSJSONSerialization` 사용.
- 한 주기 = osascript **두 번** (읽기 1 + 쓰기 1). 항목마다 프로세스를 띄우지 않음.
- 이 호출은 launchd 가 띄운 stoner 프로세스 안에서 일어나므로 Claude 세션의 guard(PreToolUse) 대상이 아님. 세션이 Bash 로 osascript 를 치는 경로는 만들지 않음 (guard 는 지금처럼 osascript 를 다른 언어 실행으로 봄).
- 시간 제한 30초. 넘으면 그 주기는 건너뛰고 health 이벤트.

### 3.3 실행 위치: 별도 launchd (추천)

| 안 | 판단 |
|---|---|
| 기존 `stoner sync` launchd 에 끼움 | ✕ — Reminders.app 기동·권한 창 대기로 sync 가 늦어지면 PR·Jira 반영과 status 가 같이 늦어짐 |
| `listen` 안에서 | ✕ — listen 이 멈추면 텔레그램 승인이 다 멈춤. 또 listen 은 채널을 안 쓰는 사용자에겐 안 떠 있음 |
| **새 launchd `com.stoner.reminders`** | ○ — `install.schedule_plist` 와 같은 모양 (`StartInterval` 300, `RunAtLoad`, `Umask 0o077`, 같은 PATH 구성). 실패해도 다른 기능 영향 없음 |

Python에서 사용자 메모를 저장한 직후에는 비동기 동기화를 요청함. launchd 회차는 실패나 Rust MCP에서 바뀐 메모를 따라잡음.

설치·해제: `stoner install-reminders [--every 300] [--dry-run]` / `stoner install-reminders --uninstall`. launchd는 작업 등록 시 `RunAtLoad`에 따라 첫 실행을 요청합니다.

### 3.4 최소 권한

- 요구하는 권한은 **자동화 → Reminders** 하나. 전체 디스크 접근·손쉬운 사용·연락처 등 없음.
- 설치가 성공하면 `stoner install-reminders`가 처음 뜨는 미리알림 제어 확인 창에서 허용하라고 안내합니다. 동기화 중 osascript가 권한 거부(`-1743`)를 반환하면 health 이벤트를 기록하고 표준 오류로 시스템 설정 → 개인정보 보호 및 보안 → 자동화에서 권한을 켜는 방법을 안내합니다. 같은 오류는 한 시간에 한 번만 기록합니다.
- homebrew 설치에서는 권한이 `Cellar/stoner/<버전>/libexec/bin/stoner-cli` 에 잡힙니다. 경로에 버전이 들어 있고 adhoc 서명이라 업그레이드할 때마다 macOS 가 다시 묻습니다. 답할 때까지 동기화는 30초 뒤 `timeout` 으로 끝나고, 허용하면 다음 회차부터 이어집니다.
  ⚠️ 이 귀속(어느 실행 파일로 권한이 잡히는지)은 uv 설치·homebrew 설치 각각 **구현 전 스파이크로 확인** 할 것.
- 목록 밖은 건드리지 않음: 모든 쓰기는 `list "stoner"` 안의, `reminder_link` 에 있는 rid 에만. 목록이 없으면 만들고, 같은 이름이 둘 이상이면 아무것도 안 하고 오류.

## 4. 목록·매핑·수명

### 4.1 목록

- 이름 기본 `stoner` (설정 `reminders.list`). 목록 ID 를 `reminder_link.list_id` 와 설정에 적어 두고, 이름이 바뀌어도 ID 로 찾음.
- 계정: 기본은 미리알림 앱의 **기본 계정** (보통 iCloud). "나의 Mac에" 로컬 계정을 고르면 iCloud 에 안 올라감 → 5절·사용자 결정 3.

### 4.2 중복 방지 키 — 새 표 (스키마 추가)

```sql
-- 메모 ↔ 미리알림 연결 (reminders.py). 메모 하나에 미리알림 하나
CREATE TABLE IF NOT EXISTS reminder_link (
    memo_id         INTEGER PRIMARY KEY,   -- memo.id
    reminder_id     TEXT NOT NULL UNIQUE,  -- x-apple-reminder://UUID
    list_id         TEXT NOT NULL,
    pushed_hash     TEXT NOT NULL,         -- 마지막으로 보낸 (title, due, done) 해시
    pushed_at       REAL NOT NULL,
    seen_modified   REAL,                  -- 마지막으로 읽은 미리알림 modification date
    removed_at      REAL                   -- 미리알림에서 지워짐 (다시 만들지 않음)
);
```

- 기존 표 변경 없음 → `MIGRATIONS` 손대지 않음. `SCHEMA` 에 표 하나 추가라 `SCHEMA_VERSION` 은 바뀌지만 `CREATE TABLE IF NOT EXISTS` 만 실행되는 무해한 변경.
- 대안 "미리알림 메모 칸에 `stoner #88` 만 두고 표 없이 매칭": 스키마는 안 바뀌지만 사용자가 메모 칸을 고치면 연결이 끊기고 중복 생성 → 표를 주 키로 쓰고, `notes` 의 `stoner #88` 은 **복구용 보조**(표가 비었을 때 기존 항목 재연결)로만.
- 쓰기 순서: 미리알림 생성 → rid 받음 → 같은 트랜잭션에서 `reminder_link` INSERT. 생성 후 DB 쓰기 전에 죽으면 다음 주기에 `notes` 의 `stoner #ID` 로 찾아 재연결 (중복 생성 방지).

### 4.3 수정·삭제·만료

| stoner 쪽 | 미리알림 쪽 |
|---|---|
| 본문 고침 (`memo --edit`) | 해시가 바뀌면 제목 갱신 |
| `--done` | 완료 표시 |
| `--done --undo` | 완료 해제 |
| kind 가 바뀌어 대상에서 빠짐 (예: note → approved 이고 approved 꺼짐) | 미리알림 **삭제**, link 지움 |
| 메모 행이 사라짐 (지금 코드엔 `DELETE FROM memo` 없음, 방어용) | 미리알림 삭제, link 지움 |
| `approved` 만료 (`until_at` 지남, approved 켠 경우만) | 기한을 `until_at` 으로 넣어 두므로 미리알림이 알아서 "기한 지남" 으로 보여 줌. 완료로 바꾸지 않음 (stoner 도 만료 ≠ 끝남) |
| 기능 끔 (`uninstall reminders`) | 기본: launchd 만 내리고 목록·link 는 둠. `--purge` 면 link 에 있는 항목만 지우고 link 비움 (목록 자체·사람이 넣은 항목은 안 지움) |

## 5. 보안 (iCloud 동기화)

미리알림은 대개 iCloud 로 Apple 서버·다른 기기에 복제되고, 공유 목록이면 다른 사람에게도 보임. stoner 메모는 로컬 0600 DB 에만 있던 데이터라 **보내는 순간 신뢰 범위가 넓어짐**.

| 필드 | 보냄? | 비고 |
|---|---|---|
| 본문 첫 줄 | ○ 제목으로, 최대 80자, `channels.redact()` 적용 (토큰·URL 속 계정·긴 키 가림) | 둘째 줄부터는 안 보냄 (긴 메모에 붙인 로그·명령 출력 차단) |
| `stoner #ID` | ○ 미리알림 메모 칸 | 복구용. 그 밖 내용 없음 |
| `until_at` | ○ 기한 | approved 켠 경우에만 의미 |
| `author`·`source`(근거 메시지 ID)·채널 원문·`worktree_path`·`work_unit_id` | ✕ | 세션 ID·경로·티켓 키는 할 일 보기에 필요 없음 |

추가 안전장치:
- **제목 숨김 모드** 설정 `reminders.title = body | id` — `id` 면 제목이 `stoner 메모 #88` 뿐 (폰에선 "할 게 있다" 만 알고 내용은 stoner 에서).
- 목록이 **공유된 목록**이면(AppleScript 로 공유 여부를 못 읽으면 읽을 수 있는 범위에서) 경고만 하고 계속 — 공유 판정이 확실할 때만 멈춤.
- 로그(`reminders.log`, 0600)에는 메모 ID·rid·op 만, 본문 안 남김.
- 역방향(미리알림 → stoner)은 **완료 여부 1비트만** 받음. 미리알림 제목·메모 칸 텍스트를 stoner 에 쓰거나 실행하지 않음 → iCloud 쪽이 오염돼도 메모 본문·approved 허락이 바뀌지 않음.

## 6. 모듈 구성 (구현 시)

```
src/stoner/reminders.py          계획(plan)·적용(apply) 순수 함수 + Adapter 프로토콜
src/stoner/reminders_osa.py      OsaAdapter: osascript 호출, JSON in/out
src/stoner/reminders.applescript 고정 스크립트 (읽기·쓰기 두 진입점)
cli.py                           `stoner reminders sync [--dry-run] [--relink ID]`, install/uninstall reminders
install.py                       reminders_plist() — schedule_plist 와 같은 모양
store.py                         reminder_link 표
memo.py                          audience 판정 공유 함수 (TUI 와 함께)
```

핵심은 `plan(memos, links, remote) -> list[Op]` 를 **부수효과 없는 함수**로 두는 것: 테스트 대부분이 여기서 끝나고 osascript 는 얇게.

```python
class Adapter(Protocol):
    def snapshot(self, list_name: str) -> RemoteList        # rid, completed, modified, title, notes
    def apply(self, list_name: str, ops: list[Op]) -> list[Result]   # 생성된 rid 돌려줌
```

## 7. 테스트 계획 (test-first, 실 미리알림 안 건드림)

모든 테스트는 `FakeAdapter`(메모리 안 dict) 로. `OsaAdapter` 는 `subprocess.run` 을 가짜로 바꿔 **넘기는 argv·JSON 모양**만 확인. 실제 Reminders.app 을 여는 테스트는 `@pytest.mark.manual` 로 기본 제외하고, 돌릴 때는 임시 목록 이름(`stoner-test-<uuid>`) + 끝나면 그 목록만 지움.
DB 는 기존 `_isolated_db` 픽스처, 수동 확인은 `STONER_DB`·`STONER_HOME`·`HOME` 을 임시 폴더로 직접 지정.

1. 대상 판정: author NULL·inbound.memo_id·approved = user, 세션 note = agent. **TUI 의 판정 함수와 같은 행 집합**인지 비교 (#162 와 공유 함수 회귀).
2. 기본 종류 필터: note·pending 만 생성, approved 는 설정 켤 때만, done 종류 안 보냄. 켜는 순간 닫힌 메모 생성 안 함.
3. agent 메모(세션 ID author)는 어떤 설정에서도 op 가 안 생김.
4. 멱등: 같은 상태로 `plan` 두 번 → 두 번째 op 0개. 해시 같으면 갱신 안 함.
5. 본문 고침 → 제목 갱신 1회. 둘째 줄·81자 이후 안 보냄. redact 적용(가짜 토큰이 `[토큰 가림]`). `title=id` 모드면 본문 0글자 전송.
6. 미리알림 완료 → `memo.done`, event_log `source='reminders'`. 완료 해제 → note 는 undo, **approved 는 undo 안 되고 미리알림을 다시 완료로 되돌리는 op**.
7. 미리알림에서 삭제 → 메모 열린 채, `removed_at` 설정, 다음 주기에 재생성 안 함. `--relink` 로 재생성.
8. 사람이 목록에 넣은 항목(link 없음, notes 에 `stoner #` 없음) → 읽기만, op 없음.
9. 충돌: 같은 주기 양쪽 변경 → 늦은 쪽, 동률이면 stoner.
10. 크래시 복구: apply 가 rid 를 만든 뒤 DB 쓰기 전 예외 → 다음 주기에 notes `stoner #ID` 로 재연결, 중복 생성 0.
11. 메모가 대상에서 빠짐(kind 변경) → 삭제 op + link 제거.
12. osascript 실패: 타임아웃·`-1743`(권한 거부)·목록 이름 중복 → 쓰기 0, health 이벤트, 프로세스 종료코드 0 아닌 값. DB 변경 없음.
13. AppleScript 주입: 본문에 `"`·`\`·`end tell`·개행 → argv JSON 으로만 전달되는지 (스크립트 문자열에 본문 없음).
14. launchd plist: `StartInterval`·`Umask 0o077`·PATH 가 `schedule_plist` 와 같은 규칙, `--dry-run` 은 파일 안 씀.
15. **기존 동작 영향 0**: 기능 끈 상태에서 `memo add/done/edit`·`sync`·`listen`·TUI 메모 탭 테스트 전부 그대로 통과, `reminder_link` 표가 비어 있어도 아무 경로도 그 표를 읽지 않음 (reminders 모듈 밖에서 import 0 — import 그래프 테스트).

## 8. 단계

| 단계 | 내용 |
|---|---|
| 0. 스파이크 | uv·homebrew 설치 각각에서 launchd → osascript → Reminders 권한 귀속 확인, AppleScript 로 목록 계정·공유 여부를 어디까지 읽을 수 있는지 확인. 결과를 이 문서 3.4 에 적음 |
| 1 | 2절 B (단방향 + 완료 역방향), osascript, launchd 300초, 표 추가 |
| 2 (선택) | 미리알림에서 새로 만든 항목 → `note` 메모 (author NULL, kind 고정 note, 머리표 무시해서 approved 로 해석 불가). `WatchPaths` 즉시 반영 |
| 3 (선택) | EventKit 네이티브 어댑터 (`native/`, Info.plist 섹션 + 서명), 변경 알림 기반 |

## 9. 사용자가 정할 것

1. **approved 메모도 보낼지** — 추천: 안 보냄 (허락 범위가 iCloud 에 올라가고, 폰 체크가 허락 철회가 됨).
2. **역방향 범위** — 추천: 완료 체크만 (B). 미리알림에서 새 항목 → 메모 생성(2단계)을 원하는지.
3. **목록 계정·제목** — iCloud 기본 계정 + 본문 첫 줄(redact) 이 추천이지만, 폰에서 안 봐도 되면 "나의 Mac에" 로컬 계정, 폰에서 보되 내용은 숨기려면 제목 `stoner 메모 #ID` 모드.
4. **주기** — 추천 5분. 더 빨라야 하면 2단계 즉시 반영.
