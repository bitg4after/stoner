# TUI: 대상자별 메시지 보기 + 메시지 계보 (설계)

상태: 1단계 설계 (구현 전, 사용자 확인 대기) · 2026-12-05 · goal #stoner-ui-ux · 요청 telegram #d8e4c09a

> 사용자 원문: "tui를 대상자마다 구분해서 볼 수 있게 설계해야 할 것 같음. 즉, all / agent / user(external) 이런식으로
> 구분하고, 해당 메세지들의 리니지를 볼 수 있도록까지."

## 1. 지금 구조 (origin/main 056007a 기준)

- `stoner top` = `src/stoner/top.py`. `frame()` 이 구역(Section) 목록을 만들고 curses 와 `--once` 가 같이 씀.
  탭: 할 일 · 세션 · 작업 · 이벤트 · **메시지** · 메모 · 설정.
- 메시지 탭: `message_items()` 가 `message` 를 최근순 30개(`limits["메시지"]`) 읽어 열
  `전달 · 제목 · 보낸 쪽 → 받는 쪽 · 시각 · 종류` 로 보여 줌 (`priority_columns=True`, 좁으면 뒤 열부터 줄임).
  **거르기 없음** — 사용자 채널 대화와 세션 간 handoff·event 가 한 목록에 섞임.
- 상세(`detail(kind="message")`): 헤더·본문·refs 문자열·delivery 목록. refs·reply_to 는 **글자로만** 보이고 따라갈 수 없음.
- 이벤트·메모·할 일 탭은 이미 `f` 로 거르기를 돌림 (`EVENT_FILTERS`, `MEMO_FILTERS`, `TASK_FILTERS`). 같은 문법을 씀.
- CLI 쪽 `trail._related()` (`stoner log --msg`) 가 "이 메시지에 대한 답장 + 이 메시지를 ref 로 단 메시지" 한 단계만 찾음.

## 2. 대상자 분류 (DB 필드만으로)

본문 글은 보지 않음 (본문은 누구나 쓸 수 있어 위조 가능). `message.sender`, `message.to_type`, `message.to_value` 와
`inbound`·`outbound` 행만 씀. 순수 함수 하나로 둠:

```python
def audience(sender: str, to_type: str) -> Literal["user", "agent"]:
    if sender.startswith("external:") or sender == "user":   # 사용자(또는 사람)가 보낸 말
        return "user"
    if to_type in ("channel", "user", "net"):                  # 사람·채널·agentnet 으로 나가는 말
        return "user"
    return "agent"   # session · role · ticket · worktree · agent · broadcast (sender 가 세션 또는 'stoner')
```

| 필터 | 포함 | SQL 조건 (목록 쿼리 WHERE, LIMIT 전에 적용) |
|---|---|---|
| `all` (기본) | 전부 | 없음 |
| `user` | 사용자에게서 온 말 + 사용자에게 간 답장 | `sender LIKE 'external:%' OR sender = 'user' OR to_type IN ('channel','user','net')` |
| `agent` | 세션 간·stoner 내부 | 위의 부정 |

user 안에서 방향·출처를 보조 표시(분류는 바꾸지 않음):

| 표시 | 판정 |
|---|---|
| `⇢ 받음` | `sender = external:<ch>` 이고 `inbound.forwarded = 0` |
| `⇢ 전달` | `inbound.forwarded = 1` (사용자가 다른 사람 글을 전달 — 원 작성자는 사용자 아님) |
| `⇢ net` | `sender = external:net` (agentnet 으로 받아 승인) |
| `⇠ 답장` | `to_type = channel` (outbound 상태 `sent`/`failed`/없음=대기 를 전달 열에) |
| `⇠ 사람` | `to_type = user` (Slack relay 로 다른 사람 stoner 에) |

agent 안의 보조 표시: `sender = 'stoner'` 이면 `시스템`, `to_type = role` 이고 본문이 `[경유 요청 →` 로 시작하면 `경유`
(표시만 — 분류는 필드 기준 agent 유지. 경유 요청은 dispatcher 에게 가는 말이기 때문).

결정: 3분류는 사용자 요청 그대로(all/agent/user). `system` 을 넷째 필터로 두지 않고 agent 안의 표시로만 둠.

## 3. 계보(lineage): 어떤 필드로 잇는가

실제 스키마에서 찾은 연결 (강함 = DB 가 보장, 약함 = 관례·글자):

| 간선 | 필드 | 방향 | 세기 |
|---|---|---|---|
| 답장 | `message.reply_to → message.id` (`idx_message_reply_at`) | 자식→부모 | 강함 |
| 근거(ref) | `message.refs` JSON `["#<id>"]` → `message.id` | handoff → 원 요청 | 강함 (dispatcher 가 단 것) |
| 터미널 근거 | `refs` 의 `#<id>` → `terminal_prompt.id` | handoff → dispatcher 터미널 입력 | 강함 |
| 채널 원문 | `inbound.message_id → message.id` (+channel, external_id, thread_ref) | 사용자 글 → stoner 메시지 | 강함 |
| 채널 안 답장 | `inbound.reply_to_ext = outbound.external_id` (같은 channel) | 사용자가 봇 글에 답장 → 그 봇 글의 message | 강함 |
| 메모로 감 | `inbound.memo_id → memo.id` | 사용자 글 → 메모 | 강함 |
| 할 일 묶음 | `task.source_id`(원 요청 msg) · `task.handoff_id` · `assignment(task_id, epoch, handoff_id, session_id)` | 원 요청 → handoff(epoch n) | 강함 |
| 경유 | role:dispatcher 본문 머리줄 `[경유 요청 → X · 답장 #<id>]` | 워커 → dispatcher → 채널 | **약함** (점선 `┄`) |

트리 만들기 (`src/stoner/lineage.py` 새 모듈, `trail._related` 를 이리로 옮겨 `stoner log --msg` 와 공유):

1. **뿌리 찾기**: 선택한 메시지에서 위로 — `reply_to` → `refs` 의 첫 메시지 → (채널이면) `inbound.reply_to_ext` 로 이어진 outbound
   message. 깊이 20 상한, 방문 집합으로 순환 막음. 위로 더 못 가면 그 노드가 뿌리. 뿌리가 `external:` 메시지면 inbound 원문을 머리에.
2. **아래로 펼치기**: 뿌리부터 BFS — `reply_to = ?`(인덱스) · `refs LIKE '%"#?"%'`(전체 훑기라 `created_at >= 뿌리 시각` 과
   `created_at <= 뿌리+14일` 로 범위 제한) · 같은 channel 의 `inbound.reply_to_ext = 이 메시지의 outbound.external_id`.
   노드 수 상한 200, 넘으면 `… N개 더` 한 줄.
3. 노드 하나 = 메시지 하나(또는 inbound 원문·터미널 입력·메모 가짜 노드). 간선 종류를 머리 글자로: `↳답` `↳근거` `↳채널` `┄경유`.
4. 할 일 이어짐: 노드가 handoff 면 `assignment` 로 `task #366 · epoch 1` 을 붙이고, 같은 task 의 다른 epoch handoff 도 형제로.

결정: 2단계는 **스키마 변경 없음** (읽기만). 경유 간선이 약한 것은 4절 열린 질문으로 남김.

## 4. 화면과 키

- 메시지 탭에서 `f` = `all → user → agent → all` (이벤트·메모 탭과 같은 키). 탭 이름에 필터 표시: `메시지 · 사용자 12`.
  필터는 App 상태(`self.msg_audience`)에만 — 설정에 저장 안 함(다른 `f` 들과 같게). 커서는 0 으로.
- 목록 → `Enter/→` 상세(지금과 같음) → 상세에서 `t` = 계보 트리. 목록에서 바로 `t` 도 됨.
- 계보 화면: `↑↓` 노드 이동, `Enter/→` 그 메시지 상세(history push), `Esc/←` 뒤로, `Home` 뿌리, `End` 마지막, `g` 받는 세션 pane 으로.
  선택한 메시지 줄은 `▶` 와 sel 색.
- 상세 화면의 refs·reply_to 줄을 Item(`kind="message"`)으로 바꿔 Enter 로 따라가게 (작은 덤, 같은 PR).

### 80열 (ko)

```
 할일 3 │ 세션 5 │ 작업 4 │ 이벤트 │ 메시지 · 사용자 12 │ 메모 2 │ 설정
┌ 메시지 · 사용자만 ─────────────────────────────────────────────────────────────┐
│ 전달     방향     제목                               보낸→받는         시각  │
│▶확인1/1  ⇢받음    ui ux 관련해서 tui를 대상자마다…   telegram → 2833b4 14:02 │
│ 발송     ⇠답장    TUI 대상자별 보기 설계 문서 완료…  2833b4 → telegram 15:40 │
│ 실패     ⇠답장    PR #157 머지 결과                  2833b4 → telegram 13:11 │
│ 확인1/1  ⇢전달    [전달된 메시지] 견적 요청…         telegram → 2833b4 12:50 │
└──────────────────────────────────────────────────────────────────────────────┘
 f 대상(전체·사용자·에이전트)  →/Enter 상세  t 계보  ↑↓ 선택  ← 탭으로  q 종료
```

```
┌ 계보 · #d8e4c09a ────────────────────────────────────────────────────────────┐
│ telegram 원문 12-05 14:02  "ui ux 관련해서 tui를 대상자마다 구분해서…"       │
│ #d8e4c09a  event  external:telegram → 2833b4b8 (dispatcher)   확인 1/1       │
│ ├↳근거 #fca4b69e handoff/accepted  2833b4 → 7c1e09 · task #366 epoch 1      │
│ │  └↳답 #a1b2c3d4 reply  7c1e09 → 2833b4  "docs/design/tui-audience…"       │
│ │     ┄경유 #e5f60718 role:dispatcher → channel:telegram                     │
│ └↳답 ▶#b7c8d9e0 reply  2833b4 → telegram  발송 15:40                        │
└──────────────────────────────────────────────────────────────────────────────┘
 Enter 메시지 상세  ↑↓ 이동  Home 뿌리  g 세션 이동  Esc 뒤로  q 종료
```

### 80열 (en, `STONER_LANG=en`)

```
 Tasks 3 │ Sessions 5 │ Work 4 │ Events │ Messages · user 12 │ Memos 2 │ Settings
┌ Messages · user only ────────────────────────────────────────────────────────┐
│ status   dir      title                              from→to           time  │
│▶acked1/1 ⇢in      ui ux 관련해서 tui를 대상자마다…   telegram → 2833b4 14:02 │
│ sent     ⇠reply   TUI audience view design done…     2833b4 → telegram 15:40 │
│ failed   ⇠reply   PR #157 merge result               2833b4 → telegram 13:11 │
└──────────────────────────────────────────────────────────────────────────────┘
 f audience(all·user·agent)  →/Enter detail  t lineage  ↑↓ select  q quit
```

계보 화면 en 간선 글자: `↳reply` `↳ref` `↳chan` `┄relay`, 머리 `telegram original`.

### 48열 (좁은 화면: 방향은 한 글자, 보낸→받는·시각 열 생략 — 기존 priority_columns 규칙)

```
 메시지·사용자 12 ◂▸
┌ 메시지 · 사용자만 ───────────────────────────┐
│▶확인 ⇢ ui ux 관련해서 tui를 대상자마다 구분…│
│ 발송 ⇠ TUI 대상자별 보기 설계 문서 완료…    │
│ 실패 ⇠ PR #157 머지 결과                    │
└──────────────────────────────────────────────┘
 f 대상  t 계보  ↑↓  q
```

```
┌ 계보 #d8e4c09a ──────────────────────────────┐
│ tg 원문 "ui ux 관련해서 tui를 대상자마…"     │
│ #d8e4c09a event tg→2833b4                    │
│ ├근거 #fca4b69e handoff t#366/e1             │
│ │ └답 #a1b2c3d4 reply                        │
│ └답 ▶#b7c8d9e0 reply →tg 발송               │
└──────────────────────────────────────────────┘
```

en 48열: `acked ⇢` / `sent ⇠`, 간선 `ref`/`reply`, `tg original`.

### 132열 (넓은 화면: 대상자 열·티켓·종류까지, 계보는 오른쪽 미리보기 창)

```
┌ 메시지 · 전체 ─────────────────────────────────────────────────┐┌ 계보 미리보기 #d8e4c09a ─────────────────────────────────┐
│ 전달     대상   방향   제목                       보낸→받는  시각 ││ tg 원문 14:02 "ui ux 관련해서 tui를…"                    │
│▶확인1/1  사용자 ⇢받음  ui ux 관련해서 tui를 대상… tg→2833b4 14:02 ││ #d8e4c09a event tg → 2833b4                             │
│ 확인1/1  에이전트 →    TUI 대상자별 보기(all/…    2833b4→7c1e 14:05 ││ ├↳근거 #fca4b69e handoff/accepted task#366 e1           │
│ 대기     에이전트 시스템 reassign task #360       stoner→role 14:07 ││ │ └↳답 #a1b2c3d4 reply 7c1e→2833b4                     │
│ 발송     사용자 ⇠답장  TUI 대상자별 보기 설계 …   2833b4→tg 15:40 ││ └↳답 #b7c8d9e0 reply 2833b4→tg 발송 15:40               │
└────────────────────────────────────────────────────────────────┘└──────────────────────────────────────────────────────────┘
 f 대상  →/Enter 상세  t 계보(전체 화면)  ↑↓ 선택  ← 탭으로  r 갱신  q 종료
```

미리보기 창은 `cols >= 120` 이고 메시지 탭일 때만 (기존 상세 분할 폭 `detail_w` 재사용). 작은 화면에선 `t` 로 전체 화면.
en 132열은 `audience` 열 값 `user`/`agent`, 방향 `⇢in`/`⇠reply`/`system`.

## 5. 테스트 계획 (test-first)

먼저 실패하는 테스트를 쓰고 구현. 모두 `tests/` 의 기존 `db` fixture(tmp `STONER_DB`) 위에서 — 실제 DB 안 씀.

`tests/test_lineage.py` (새):
1. `audience()` 표: sender×to_type 조합 (external:telegram→session=user, session→channel=user, session→user=user,
   external:net=user, session→session=agent, stoner→role=agent, session→role(경유)=agent, sender='user'=user).
2. 목록 SQL 필터가 `audience()` 와 같은 결과 (같은 조합을 DB 에 넣고 비교 — 두 정의가 갈라지지 않게).
3. 뿌리 찾기: reply 사슬 3단 → 뿌리. refs 로 이어진 handoff → 원 요청. 순환(reply_to 가 서로를 가리킴) → 멈춤.
4. 아래로 펼치기: 답장·근거·채널 답장(`inbound.reply_to_ext` = `outbound.external_id`)·메모 노드가 모두 나옴, 간선 종류 맞음.
5. task/epoch: 같은 task 두 epoch handoff 가 형제로, 라벨 `task #N · epoch k`.
6. 상한: 노드 201개 → 200 + `… 1개 더`. 14일 밖의 ref 는 안 나옴.
7. 경유 간선은 `weak=True` 로만, 본문 머리줄이 `#id` 를 안 가리키면 간선 없음.
8. `trail._related` 를 옮긴 뒤 `stoner log --msg` 출력이 그대로 (기존 trail 테스트 통과).

`tests/test_top.py` (추가):
9. `frame(..., msg_audience="user")` 의 메시지 구역에 agent 메시지가 없고 탭 이름에 `사용자 N`.
10. `f` 키가 메시지 탭에서 `all→user→agent→all` 로 돌고 커서 0, 다른 탭의 `f` 동작은 그대로.
11. 상세에서 `t` → 계보 화면, Enter → 그 메시지 상세(history push), Esc 두 번 → 목록.
12. 48·80·132열 `render_text`/`tui_shot` 스냅샷 (ko·en): 줄이 폭을 넘지 않음, 48열에서 방향 한 글자.
13. 상세의 refs·reply_to 줄이 Enter 로 열림.

## 6. 기존 동작 영향 · compare.sh

- 기본 필터가 `all` 이라 켜자마자 보이는 목록은 지금과 같음. 열 하나(방향)가 늘지만 `priority_columns` 로 좁으면 빠짐.
- 바뀌는 것: 메시지 탭 `f`·`t` 키 추가, 상세의 refs 줄이 선택 가능해짐, 132열 미리보기 창, `stoner log --msg` 는 같은 출력(모듈만 이동).
- 스키마·쓰기 경로·전달·guard 변경 없음 → compare.sh 의 send/inbox/ack/guard 시나리오 출력은 **같아야 함** (차이 0 이 통과 조건).
- compare.sh 에는 지금 `top` 시나리오가 없음 → 2단계 PR 에 `top --once --cols 80` (ko) 한 장면 추가 제안
  (base 에는 방향 열이 없어 차이가 나는 게 정상 — 그 줄만 기대 차이로 적음).
- 성능: 계보는 `t` 를 누를 때만 계산 (목록 새로고침 주기에 안 들어감). refs LIKE 는 14일 범위로 제한.

## 7. 열린 질문 (2단계 전 사용자 확인)

1. 경유 간선이 약함: 워커 → `role:dispatcher` 경유 요청과, dispatcher 가 그걸 요약해 채널로 보낸 답장 사이에 DB 연결이 없음.
   (a) 지금처럼 머리줄 글자로 점선 표시만, (b) dispatcher 원칙에 "경유 전달은 `--reply <경유요청 id>`" 를 넣어 강한 간선으로,
   (c) 3단계에서 `message.via` 열 추가. 추천은 (b) — 스키마 변경 없이 바로 강해짐.
   **결정(2026-12-05): (b)**. 구현하며 고침: `stoner send --reply` 는 `--to` 를 무시하고 원 발신자(작업 세션)로 돌려보내서
   채널로 못 감 → 원칙은 "`--to channel:… --ref '#<경유 요청 ID>'`" 로 넣음. 계보에서는 경유 요청 → 채널 답장이 `↳근거`(강함)로 이어짐.
2. 터미널 근거 노드에 dispatcher 터미널 입력 원문 첫 줄을 보일지 (top 은 사용자 본인 화면이라 보이는 쪽을 추천).
3. 2단계를 PR 하나로 할지(필터+계보) 둘로 나눌지 — 추천은 셋: ① 메시지 필터·방향 열 ② lineage 모듈·메시지 계보 화면
   ③ 이벤트·메모 탭 확장(8절).
4. 이벤트 탭 필터를 기존 `변경/시스템` 과 한 바퀴로 합칠지(8.2 추천) — 따로 두면 키가 둘 필요.

## 8. 다른 탭으로 확장 (범위 추가, telegram #d3772693)

> 사용자 원문: "메세지뿐 아니라 다른것들도 이런것도 그런구성으로 볼 수 있게 (세션 태스크 이런거제외하고)"

### 8.1 적용 범위

| 탭 | 적용 | 이유 |
|---|---|---|
| 메시지 | ○ (1~7절) | |
| 이벤트 | ○ | 사용자 승인·채널 알림·세션 요청·sync 변경이 섞여 있음 |
| 메모 | ○ | 사용자가 직접·채널로 남긴 메모와 세션이 남긴 메모가 섞여 있음 |
| 세션 · 할 일 | ✕ | 사용자 지시로 제외 |
| 작업(티켓·worktree) | ✕ | 대상자 개념이 없는 작업 단위 목록 (할 일과 같은 성격). 대신 이벤트 계보의 노드로 나옴 |
| 설정 | ✕ | 기록이 아님 |

공통 모양: 탭마다 `f` 로 대상자 거르기, `t` 로 계보 트리, 트리 안 `Enter` 는 그 노드 종류의 상세(메시지·이벤트·메모·작업)로.
계보 노드는 종류를 가진 하나의 모델 `Node(kind, id)` — `message | inbound | terminal | memo | event | run | op | unit | pr` —
라서 메시지 계보와 이벤트·메모 계보가 같은 트리에서 이어짐 (예: 메모의 근거 메시지 → 그 메시지의 handoff → 결과 PR).

### 8.2 탭별 대상자 분류 기준 (DB 필드만)

| 탭 | user | agent | 그 밖 (all 에만) |
|---|---|---|---|
| 메시지 `message` | `sender LIKE 'external:%'` · `sender='user'` · `to_type IN ('channel','user','net')` | 나머지 (session·role·ticket·worktree·agent·broadcast, sender `stoner` 포함) | — |
| 이벤트 `event_log` | `json_extract(payload,'$.approved_by')` 또는 `'$.decided_by'` 가 있음 (사용자가 채널에서 승인·거부) · `source='listen'` (채널로 알림·사용자 입력 처리) | `source IN ('guard','watchdog')` · `kind IN ('user_run','operation_request')` 이면서 `source != 'listen'` (세션이 등록·요청) | `변경`: `kind IN WORK_CHANGE_EVENTS` (Jira·PR·worktree) · `시스템`: 나머지 (gc·health·schema·sync) |
| 메모 `memo` | `author IS NULL` (top·터미널에서 직접) · `EXISTS inbound WHERE memo_id = memo.id` (채널 글이 메모로) · `kind='approved'` (근거 `source` 가 사용자 채널 메시지로 검증된 것만 저장됨) | `author` 가 세션 ID 이고 위에 안 걸림 | — |

이벤트 탭 `f` 순서: `전체 → 사용자 → 에이전트 → 변경 → 시스템 → 전체` (지금의 `EVENT_FILTERS = (None, True, False)` 를
`("all","user","agent","change","system")` 로 넓힘 — 변경·시스템 거르기는 지금과 같은 SQL).
**구현하며 고침 (2026-12-05)**: 넷을 서로 겹치지 않게 함 (사용자 > 에이전트 > 변경 > 시스템 순으로 먼저 맞는 쪽).
옛 `시스템만` 은 "변경이 아닌 전부" 라 사용자·에이전트 이벤트도 섞여, 첫 열 표시(사용자)와 거르기 이름(시스템)이 어긋났기 때문.
guard·watchdog 은 이벤트 탭에 안 나오는 `health.v1.*` 로만 남아서 에이전트 판정에서 뺌.
메모 탭 `f` 는 지금 상태(`열림/완료/모든 상태`) 거르기라 대상자는 **`a` 키**로 따로: `전체 → 사용자 → 에이전트`
(상태와 대상자는 서로 다른 축이라 한 바퀴로 합치면 6가지가 돼 헷갈림). 제목에 둘 다: `메모 · 열림 · 사용자`.

### 8.3 탭별 계보 연결 필드

| 시작 노드 | 위로(근거) | 아래로(결과) | 옆으로(같은 묶음) |
|---|---|---|---|
| 이벤트 `user_run` | `payload.$.id` → `user_run.requester`(등록 세션) | `user_run.approved_by`·`approved_ext`(승인한 채널 글) → `exit_code`·`output_path` | 같은 `$.id` 의 user_run 이벤트 전부 (등록→알림→승인→실행→끝, 시각순) |
| 이벤트 `operation_request` | `operation_request.source_message` → **메시지 계보**로 이어짐 · `requester` 세션 | `result_ref` → 보낸 채널 글 또는 handoff 메시지 | 같은 `$.id` 이벤트 |
| 이벤트 `approval_batch` | `payload.$.batch` → 묶음 카드, `$.approved_by` | `payload.$.ref` → run/op 노드 | 같은 batch 의 다른 항목 |
| 이벤트 sync 변경 (`pr_*`, `jira_status_changed`, `worktree_*`) | `work_unit_id` → 작업 노드 → 그 작업에 붙은 handoff (`work_tag.source = 'msg:<handoff ID>'`) → 메시지 계보 | `pull_request`(url·state) | 같은 `work_unit_id` 이벤트 (`idx_event_log_unit`, 14일) |
| 이벤트 guard·watchdog | `payload` 의 session·message ID → 세션·메시지 노드 | — | 같은 세션의 guard/watchdog 이벤트 |
| 메모 | `memo.source` → 메시지 계보(승인 근거) · `inbound.memo_id` → 채널 원문 · `author` → 세션 | `journal_entry.source = 'memo:<id>'` (dispatcher 저널이 가리킴) | 같은 `work_unit_id` 의 메모·이벤트 |

트리 규칙은 3절과 같음 (깊이 20·노드 200·14일·순환 막기, 계산은 `t` 누를 때만). 간선 머리 글자 추가:
`↳승인` `↳결과` `↳작업` `↳PR` `↳저널` (en: `↳approved` `↳result` `↳unit` `↳PR` `↳journal`).
payload JSON 의 키가 없거나 깨졌으면 그 간선만 빼고 노드는 보임 (예외로 트리 전체를 못 그리게 하지 않음).

### 8.4 화면 (80열 ko / en)

```
 할일 3 │ 세션 5 │ 작업 4 │ 이벤트 · 사용자 │ 메시지 12 │ 메모 2 │ 설정
┌ 최근 이벤트 · 사용자만 ──────────────────────────────────────────────────────┐
│ 대상   종류      내용                                   작업          시각   │
│▶사용자 실행      run #a1f3 approved by telegram:7001    -             15:02  │
│ 사용자 요청      operation #9c2e approved (attachment)  -             14:58  │
│ 사용자 승인묶음  batch 41 run a1f3: approved            -             14:57  │
└──────────────────────────────────────────────────────────────────────────────┘
 f 거르기(전체·사용자·에이전트·변경·시스템)  →/Enter 상세  t 계보  q 종료
```

```
┌ 계보 · 이벤트 operation #9c2e ───────────────────────────────────────────────┐
│ telegram 원문 14:50 "보고서 pdf 로 보내줘"                                    │
│ #4d5e6f70 event external:telegram → 2833b4 (dispatcher)                       │
│ └↳근거 op #9c2e attachment  요청 3f9a12 (세션)                                │
│    ├ 14:56 created · 14:58 ▶approved by telegram:7001                         │
│    └↳결과 #8a9b0c1d channel:telegram  발송 14:58                              │
└──────────────────────────────────────────────────────────────────────────────┘
```

```
┌ Memos · open · user ─────────────────────────────────────────────────────────┐
│ state·kind       body                                   unit     ID   source │
│▶open approved    stoner 머지 승인 (PR #157까지)         stoner   #88  telegram│
│ open note        내일 리뷰 순서 다시 볼 것               -        #87  direct │
└──────────────────────────────────────────────────────────────────────────────┘
 / search  f state  a audience(all·user·agent)  t lineage  n new  q quit
```

48열: 대상 열을 `사`/`에` 한 글자(en `U`/`A`)로, 작업·남긴 곳 열은 기존 priority_columns 규칙대로 생략.
132열: 메시지 탭과 같이 오른쪽에 계보 미리보기 창.

### 8.5 테스트 추가 (5절에 이어서)

14. 이벤트 분류 표: approved_by 있는 user_run=user, source=guard=agent, pr_merged=change(user/agent 필터에 안 나옴), health=system.
    SQL 필터와 파이썬 판정이 같은지 같은 행으로 비교.
15. 이벤트 `f` 5단 순환, 변경·시스템 결과가 지금(`True`/`False`) 과 같은 행 (회귀).
16. 메모 분류: author NULL·inbound.memo_id·approved = user, 세션 note = agent. 메모 `a` 3단 순환이 `f` 상태 거르기와 독립.
17. 계보: operation_request.source_message 가 메시지 트리로 이어짐, result_ref handoff 노드. user_run 같은 `$.id` 이벤트 묶음.
    sync 이벤트 → 작업 → `work_tag msg:<id>` handoff. 메모 source → 메시지, journal_entry `memo:<id>` → 저널 노드.
18. payload 가 깨진 JSON 인 이벤트도 트리가 그려짐 (그 간선만 빠짐).
19. 48·80·132열 ko·en 스냅샷에 이벤트·메모 탭 추가.

영향: 이벤트 탭의 `f` 가 3단 → 5단 (처음 두 번 누르면 지금은 `변경만` 이 나오던 자리에 `사용자` 가 나옴 — 바뀌는 동작이라
CHANGELOG 에 적음). 메모 탭은 새 키 `a` 만 추가, 기존 키 그대로. 스키마 변경 없음.

## 9. 리뷰 반영 (사용자, 2026-12-06): 위 가로 탭 · 누가 누구에게

사용자 리뷰: "전체 사용자 에이전트는 상단(가로)탭으로. 메세지 이벤트 메모는 사이드(위아래)탭으로." 그리고 "리니지의 핵심은
누가 누구에게 어떤 메세지가 오고가는가임. 메세지 식별값이 중요한게 아님. 즉, TUI는 메세지가 중요."

- 대상자 = 목록 위 가로 탭 하나 (`App.audience`). 메시지·이벤트·메모 세 옆 탭에 함께 걸림. 4·8절의 탭별 `f`(메시지)·`a`(메모)
  대상자 키는 없앰. 이벤트 `f` 는 남은 두 종류(변경·시스템)만: 전체 → 변경 → 시스템, 위 탭이 전체일 때만 걸림.
- 키: `Tab`·`Shift-Tab` = 위 가로 탭 ("tab 으로 이동"). 옆 탭은 `]`·`[` (또는 `←` 뒤 `↑↓`). 대상자가 없는 옆 탭(할 일·세션·작업·
  설정)에서도 가로 탭은 보이되 흐리게, "위 탭은 메시지·이벤트·메모에 적용" 안내.
- 계보 줄 = `보낸 쪽 → 받는 쪽  "메시지"  상태  시각`. `#id`·kind/state·task·epoch 는 빼고, ID 는 Item.ref 로만 남겨 Enter 로 엶.
  이름: session_role 의 역할 > agent_session.title > ID 앞 8자, 채널·사람은 `사용자 (채널)`. 메시지 목록도 같은 이름.
- 목록에서 `보낸 쪽 → 받는 쪽` 열을 방향 열 앞으로 (좁으면 뒤 열부터 빠지므로). 계보 미리보기는 목록 칸 120칸 이상일 때만.

### 9.1 둘째 리뷰: 최대한 간소화 · 성능

사용자: "리니지에서 누가누가에게 가는지 최대한 간소화해서 메세지를 많이 보여줄 수 있도록" + "쿼리나 tui 성능이슈도 같이 파악".

- 계보 줄 = `가지 간선글자 보낸쪽→받는쪽 메시지`. 간선 이름은 글자 하나(`↳`근거 `↩`답 `⇠`채널 `┄`경유 `✎`메모 …)로, 이름은 맨 위
  범례 한 줄(그 트리에 나온 것만, 미리보기에선 뺌). 따옴표·시각·전달 수·작업 넘김 표시는 빼고, 채널 발송 실패만 `✗실패`.
  메시지는 40자 상한 대신 화면 끝까지(`LINEAGE_TEXT` 200). 이름은 짧게: 채널 이름 없이 `사용자`, 제목 14칸(넘으면 `…`), 모르는 세션 6자.
  누가→누구 칸은 강조색 칸(Item.cells)으로 메시지와 갈림. 채널 원문이 뿌리 메시지와 같은 말이면 출처 줄 생략. 계보를 열면 커서는 ▶ 줄.
- 성능 (합성 DB 메시지 9만·이벤트 30만, `top.frame` 5초마다):
  | 항목 | 전 | 후 | 원인 · 고침 |
  |---|---|---|---|
  | 메시지 목록 | 120 ms | <1 ms | `ORDER BY created_at` 전체 정렬 → `idx_message_created` |
  | 이벤트 목록 | 81 ms | <1 ms | `ORDER BY ts` 전체 정렬 → `idx_event_log_ts` |
  | 계보 트리(가운데) | 307 ms | 23 ms | 노드마다 `reply_to`(부분 색인 밖)·창 `LIKE`·`inbound.reply_to_ext` 전체 훑기 → `idx_message_reply_to`·`idx_inbound_reply_ext`·창을 트리마다 한 번(`lineage.window`) |
  | frame 전체 | 303 ms | ~100 ms | 남은 ~90 ms 는 `agents._codex_live` 의 `ps`+`lsof` (이 PR 전부터, 따로 다룰 것) |
  미리보기는 줄을 옮길 때마다 계보를 다시 그리므로 트리 비용이 곧 스크롤 반응. 색인 넷은 표·열 변경 없이 스키마 버전만 바뀜.

### 9.2 셋째 리뷰: 실제 DB 로 보면 여전히 느림

- 원인: 보기 명령은 실제 DB 복사본을 worktree 코드로 엶. 설치된 stoner 가 worktree 의 `store.py` 보다 나중에 받은 것이면
  `_newer_code_owns_schema` 가 참이라 스키마를 안 맞추고 넘어가서, 복사본에 새 색인 넷이 생기지 않음 → 위 표의 "전" 숫자 그대로.
  보기 명령에 `touch src/stoner/store.py` 를 넣어 worktree 코드가 복사본 스키마를 맞추게 함 (반영 후 실제 DB 는 새 코드가 맞추므로 상관없음).
- 색인 없는 합성 DB: 계보 미리보기 중간 353 ms·최대 732 ms (줄 옮길 때마다), Tab 한 번 216 ms + frame 전체 320 ms.
  색인 있으면 미리보기 2.5 ms, Tab 2 ms.
- Tab·메모 `f` 는 `feed_sections` 만 다시 읽음 (`App.reload_feeds`). 전에는 frame 전체(`ps`·`lsof` ~90 ms 포함)를 다시 읽음.

### 9.3 넷째 리뷰: 미리보기 안에서 고르기 · 이벤트 흐름 · 할 일 회신 줄

사용자: 메시지에서 → 는 상세 대신 계보 미리보기로 들어가 ↑↓ 로 고르고, 한 번 더 → 면 상세(다른 메시지로 갔다 와도 돌아옴).
이벤트는 보여 줄 정보가 적으니 할 일·세션·작업 오른쪽에 흐르는 창으로만. 할 일의 reply·next 는 `ㄴ`·화살표로 그 작업과 이어 보이게.

- 미리보기 초점 (`App.pfocus`·`pcursor`·`pref`): 넓은 메시지 탭(미리보기가 그려진 때)에서만 → 가 미리보기로. 시작은 ▶ 줄.
  ↑↓ 는 열 수 있는 줄(메시지·메모·이벤트)만 밟음. →·Enter 는 그 노드 상세를 히스토리 없이 열어서, 상세에서 Esc 로 다 빠져나오면
  미리보기 그 줄로 돌아옴(새로고침으로 미리보기가 다시 계산돼도 같은 (kind, ref) 줄을 다시 찾음). ←·Esc 는 목록, 그 밖의 키(Tab·[ ]·q)는
  목록으로 돌아와서 처리. 좁으면 → 는 전처럼 바로 상세.
- 이벤트 흐름 (`stream_section`, `App.stream`): 옆 탭의 이벤트 구역은 App 에서 뺌 (`frame` 은 `--once` 출력용으로 그대로 냄). 흐름은
  변경을 앞으로 끌어올리지 않고 시간순, 위 탭 대상자를 따름, 60개, 오늘이면 시각만·아니면 날짜. 목록 칸 120칸 이상일 때만 오른쪽에
  (좁으면 목록에 자리를 줌). 선택은 안 됨 — 이벤트 상세·계보는 메시지·메모 계보의 이벤트 줄에서 엶. 이벤트 탭의 `f`(변경·시스템)는 없어짐.
- 할 일 회신 줄 (`Item.sub`): 회신·다음 단계는 마지막 열 대신 다음 줄 `└ 다음: …`·`└ 회신: …`, 제목 열 아래에 맞춤(`meta.sub_col`).
  고른 항목은 두 줄 다 강조. 두 줄짜리 항목이 섞여도 고른 항목이 화면 안에 오게 첫 항목을 거슬러 정함. `--once` 출력에도 같은 줄.

### 9.4 다섯째 리뷰: 승인은 따로 · 사용자 메모의 뜻

사용자: 승인 내역은 따로 두는 게 맞음. 사용자 메모에는 사용자가 기록을 원해 남긴 것과, 대화를 보고 에이전트가 사용자를 위해
남겨 두는 것이 있어야 함. (고른 안: 명시 표시 칸 추가, 승인은 옆 탭 신설)

- 승인 탭 (`approvals_section`, meta `approvals`): 메모 탭 다음, 설정 앞. `memo.APPROVED_SQL`(종류 칸 approved, 종류 칸이 빈 옛 메모는
  본문 머리표 `[APPROVED]`·`[승인]`)로 고름. 열(상태 · 허락한 범위 · 작업 · 기한 · 근거 · ID · 남긴 곳), 끝난 것도 남김(열린 것 먼저),
  50개. 모두 사용자 승인이라 위 대상자 탭이 안 걸림. 항목 kind 는 `memo` 라 Enter 상세·`t` 계보·`x` 끝냄이 그대로. `e`·`n` 안내는 안 냄
  (승인을 고치려면 새 사용자 메시지 근거가 필요).
- 메모 탭은 `NOT APPROVED_SQL` 로 승인을 뺌. 대상자 user 기준을 8.2 에서 바꿈: `author IS NULL` · 채널 글이 메모로 · **`for_user = 1`**
  (`kind='approved'` 는 뺌).
- `memo.for_user` (INTEGER NOT NULL DEFAULT 0, 마이그레이션): `memo.add(for_user=)`, CLI `stoner memo --for-user`, MCP `memo` 의
  `for_user`(routine 허용 인자에도). 목록 줄·`--show` 에 `사용자용`, top 의 '남긴 곳' 은 `세션 → 사용자`. `Memo.special` 에 넣어서 Rust
  `stoner-mcp` 는 이 메모를 그릴 때·`for_user` 인자가 있을 때 Python 에 넘김. 고치기(`--edit`·`memo_edit`)로 표시를 바꾸는 길은 아직 없음.
- 스킬 안내: 사용자가 메모를 부탁했거나 대화를 보고 사용자가 나중에 볼 것(결정·약속·챙길 일)이면 `for_user`, 에이전트 자신의 작업
  기록·대기 메모에는 붙이지 않음.

### 9.5 여섯째 리뷰: 승인은 이벤트와 한 흐름으로 (9.4 의 승인 탭을 거둠)

사용자: 승인은 이벤트 성격이 짙음 → 따로 탭이 아니라 이벤트와 같이 봄. 채널 버튼 승인·거부(`approved_by`·`decided_by`)는 이미
흐름의 사용자 사건이고, 승인 메모는 기한이 있는 '상태' 라서 두 가지를 이렇게 나눔:

- 흐름 (`grant_events` → `stream_section`): 승인 메모마다 생김(`✓ 허락 … (~기한 · ← #근거)`) · 끝남(`■ 끝남`, done_at) 또는
  만료(`⌛ 만료 … — 다시 물을 것`, until_at 이 지났고 안 끝냄)를 사용자 사건으로 넣고 event_log 줄과 시각으로 합쳐 정렬, 60개.
  위 탭 전체·사용자에만 (에이전트엔 없음). 요청(에이전트) 줄 바로 위에 결정(사용자) 줄이 붙어 보임.
- 지금 유효한 것 (`live_grants` → 요약 줄 meta `grants`·`grants_expired`): `✓ 허락 N`(살아 있음: 안 끝냄 + 기한 없음·안 지남),
  `⌛ 만료 M`(안 끝냄 + 기한 지남, 있을 때만 경고색 칩). 흐름은 지나가 버리므로 "지금 무엇을 허락해 둔 상태인가" 는 여기서.
- 목록·계보: 옆 탭 대신 메모 탭 `f` 의 넷째 단계 `approved`(`MEMO_FILTERS`). 상태와 상관없이, 대상자 탭 안 걸림, 제목 뒤에
  `(~기한 · ← #근거)`. `t` 계보·`x` 끝냄. 다른 세 단계(열림·완료만·모든 상태)에는 승인 메모가 안 나옴.
