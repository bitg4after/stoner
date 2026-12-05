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
2. 터미널 근거 노드에 dispatcher 터미널 입력 원문 첫 줄을 보일지 (top 은 사용자 본인 화면이라 보이는 쪽을 추천).
3. 2단계를 PR 하나로 할지(필터+계보) 둘로 나눌지 — 추천은 둘: ① 필터·방향 열 ② lineage 모듈·계보 화면.
