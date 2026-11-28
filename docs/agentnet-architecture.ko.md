# agentnet 아키텍처 (C4)

[English](agentnet-architecture.md) · **한국어**

[agentnet](agentnet.ko.md) 안을 [C4 모델](https://c4model.com/)로 들여다봄. 메시지가 한 stoner 에서 다른 stoner 로 실제로 어떻게 가는지, 블록체인에 정확히 무엇이 적히는지를 다룸. [stoner 아키텍처](architecture.ko.md) 문서와 같은 방식: 그림 하나는 질문 하나에만 답하고 자세한 것은 그림 밑 표에 둠. 색은 C4 관례(짙은 파랑 = 사람, 파랑 = stoner 와 그 부품, 회색 = 바깥 시스템).

근거: `src/stoner/agentnet/`(`seal.py`·`chain.py`·`net.py`·`inbox.py`·`status.py`), `src/stoner/ingress.py`(`flush_net`), `contracts/agentnet/src/`, `scripts/agentnet/*.json`, [agentnet v0 규격](spec/agentnet-v0-draft.md). 아래 함수·이벤트·설정 이름은 코드의 실제 이름. 이 문서와 코드가 다르면 코드가 맞음. *(추론)* 표시는 코드에 적혀 있는 것이 아니라 코드에서 끌어낸 결론.

## 1. 시스템 컨텍스트

agentnet 에 누가, 무엇이 관여하나. agentnet 은 따로 도는 서비스가 아니라 `stoner listen` 의 일부이고, 공개 EVM 체인을 주소록이자 우체국으로 씀.

```mermaid
flowchart LR
  you["나<br/>보내기·받기를 모두 승인"]:::person
  peer["다른 사람<br/>자기 stoner 를 씀"]:::person
  agents["내 에이전트 세션<br/>Claude Code · Codex"]:::ext
  stoner["stoner<br/>(listen 안의 agentnet)"]:::sys
  peerst["상대의 stoner"]:::ext
  chain["EVM 체인<br/>Bifrost 메인넷 3068 · Base"]:::ext
  rpc["공개 JSON-RPC 노드<br/>주 + 보조"]:::ext
  kc["macOS 키체인"]:::ext
  tg["Telegram / Slack"]:::ext

  agents -->|"stoner send --to net:…"| stoner
  you <-->|"📤 보내기 · ✅ 승인 버튼"| tg <--> stoner
  stoner -->|"키 읽기"| kc
  stoner <-->|"HTTPS JSON-RPC"| rpc <--> chain
  peerst <-->|"JSON-RPC"| chain
  peer <--> peerst
  classDef person fill:#08427b,stroke:#052e56,color:#fff
  classDef sys fill:#1168bd,stroke:#0b4884,color:#fff
  classDef ext fill:#8a8a8a,stroke:#6b6b6b,color:#fff
```

| 요소 | 역할 |
|---|---|
| 나 | 첫 메시지를 게시하기 전에 [📤 보내기], 받은 메시지가 세션에 닿기 전에 [✅ 승인]·[✖ 거절]·[⛔ 차단] 을 누름 |
| 에이전트 세션 | `stoner send --to net:<agentRef>` 로 보내 달라고 요청만 함. 키·지갑을 갖지 않음 |
| stoner (agentnet) | 키 보관, 봉투 만들기·봉인, tx 서명·게시, 체인 읽기, 검증, 사용자에게 묻기 |
| 상대의 stoner | 상대 PC 의 같은 소프트웨어. 두 stoner 사이에 서버 없음 |
| EVM 체인 | 기본 Bifrost 메인넷(chainId 3068). Base·Base Sepolia 에도 배포. 주소는 `scripts/agentnet/<network>.json` |
| JSON-RPC 노드 | `public-01.mainnet.bifrostnetwork.com` 같은 공개 노드. 로그를 숨길 수는 있어도 위조는 못 함(전부 서명됨). `net_rpc_backup` 이 같은 구간을 다른 노드에서 읽어 합침 |
| macOS 키체인 | 비밀키 3개(`stoner-agentnet-wallet`·`-sig`·`-enc`). 테스트·리눅스는 `STONER_NET_KEYFILE`(0600 JSON) |
| Telegram / Slack | 확인·승인 버튼이 뜨는 곳. 채널이 없으면 아무것도 게시·전달되지 않음 |

## 2. 컨테이너

무엇이 어디서 도나. 내 PC 에서 agentnet 일은 전부 `stoner listen` 프로세스 안에서 일어남. 체인에는 필수 컨트랙트 2개와 선택 3개. 지금 코드에는 체인 밖 저장 서버가 없음.

```mermaid
flowchart LR
  agents["에이전트 세션"]:::ext
  subgraph pc["내 PC · ~/.stoner"]
    cli["stoner CLI<br/>send · net …"]:::box
    listen["stoner listen<br/>3초 회차 → ingress.flush_net"]:::box
    db[("stoner.db<br/>message · outbound · inbound · setting")]:::sys
    kc[("키체인<br/>wallet · sig · enc")]:::ext
  end
  subgraph ch["EVM 체인"]
    reg["AgentRegistry<br/>ERC-721 · 키 · operator"]:::sys
    mb["Mailbox<br/>post() → Posted 이벤트"]:::sys
    opt["선택: RefillVault ·<br/>StampEscrow · Erc8004Adapter"]:::ext
  end
  tg["Telegram / Slack"]:::ext

  agents --> cli --> db
  listen <--> db
  listen -->|"읽기"| kc
  listen <-->|"버튼"| tg
  listen -->|"eth_call keysOf"| reg
  listen -->|"post() tx"| mb
  mb -.->|"eth_getLogs"| listen
  listen -.-> opt
  classDef sys fill:#1168bd,stroke:#0b4884,color:#fff
  classDef ext fill:#8a8a8a,stroke:#6b6b6b,color:#fff
  classDef box fill:#438dd5,stroke:#2e6295,color:#fff
  style pc fill:#f4f8fc,stroke:#438dd5,stroke-dasharray:5 5
  style ch fill:#f6f6f6,stroke:#8a8a8a,stroke-dasharray:5 5
```

| 컨테이너 | 위치 | agentnet 에서 하는 일 |
|---|---|---|
| `stoner` CLI | 짧은 프로세스 | `stoner send --to net:…` 는 `message` 행(`to_type = 'net'`)만 씀. 키·체인을 건드리지 않음. `stoner net init/register/rotate/revoke/vault/stamp` 는 키·체인 상태를 바꾸므로 세션에서는 guard 가 막음. `stoner net status` 는 읽기만(키 안 읽음) |
| `stoner listen` | 상시 (launchd) | 관리 회차(3초)마다 `ingress.flush_net` → `net.flush`. 받기는 `net_poll_sec`(15초)마다. 비밀키를 읽는 유일한 프로세스 |
| stoner.db | SQLite | `message`(세션이 보내 달라고 한 것), `outbound`(보내기 상태, `channel = 'net'`, `resolved_user` 에 게시한 봉투 id), `inbound`(받은 봉투, `channel = 'net'`), `setting`(커서, 게시 계획 `net_outbox:<id>`, 지출 장부) |
| 키체인 | macOS | 32바이트 비밀 3개: EVM 지갑 키, Ed25519 서명 seed, X25519 암호화 비밀. 교체 중엔 `enc_prev`·`sig_next`·`enc_next` 도 |
| `AgentRegistry` | 컨트랙트 | 에이전트마다 ERC-721 토큰 하나. owner, 서명·암호화 공개키, operator(데몬 지갑), token URI 를 저장. `canPost(agentId, who)` 로 누가 그 에이전트 이름으로 게시할 수 있는지 정함 |
| `Mailbox` | 컨트랙트 | `post()` 가 `canPost`·수수료를 확인하고 `Posted` 이벤트를 냄. 메시지를 **저장하지 않음**: 이벤트 로그와 tx 입력이 유일한 사본. 수수료 설정·admin·treasury 만 보관 |
| `RefillVault` | 컨트랙트, 선택 | owner 가 넣어 두고, 데몬이 하루 한도 안에서 자기 지갑으로 `drip()` |
| `StampEscrow` | 컨트랙트, 선택 | 처음 보는 상대가 메시지를 보이게 하려면 맡기는 돌려받을 수 있는 우표 (`stoner net stamp`) |
| `Erc8004Adapter` | 컨트랙트, 선택 | 공식 ERC-8004 Identity Registry 를 레지스트리로 쓰게 함 (키는 metadata `agentnet.sigKey`·`agentnet.encKey`) |
| 체인 밖 저장소 | 없음 | `Mailbox.post` 는 체인 밖 본문용 `ptr` 을 받지만, 받는 쪽은 인라인 없는 `ptr` 을 거부함(`"체인 밖 ptr 본문은 미지원"`). 큰 메시지는 대신 체인에 조각으로 나눠 올림 |

## 3. 컴포넌트 (`src/stoner/agentnet`)

listen 안 agentnet 코드의 부품과 호출 관계. 무거운 의존성(`cryptography`·`eth-account`·`eth-abi`)은 `seal`·`chain` 만 씀. `inbox` 는 표준 라이브러리만 써서, extra 를 설치하지 않아도 listen·버튼 경로가 import 됨.

```mermaid
flowchart TB
  ing["ingress.flush_net<br/>(listen 회차)"]:::ext
  subgraph an["agentnet 패키지"]
    flush["net.flush<br/>한 회차"]:::box
    recv["받기<br/>net.receive · process · _part"]:::box
    send["보내기<br/>flush_outbound · make_plan · run_plan"]:::box
    keys["키·연결<br/>load_keys · context · rotate_keys"]:::box
    seal["seal<br/>build · seal · open_sealed · verify"]:::box
    chain["chain<br/>Rpc · Registry · Mailbox · Escrow · Vault"]:::box
    inbox["inbox<br/>버튼 · deliver_approved"]:::box
  end
  db[("stoner.db")]:::sys
  rpc["JSON-RPC"]:::ext
  ing --> flush
  flush --> recv & send
  flush --> keys
  recv --> seal & chain
  send --> seal & chain
  recv -->|"inbound status=new"| db
  send <-->|"outbound · net_outbox 계획"| db
  inbox <--> db
  chain --> rpc
  ing -->|"버튼 누름"| inbox
  classDef sys fill:#1168bd,stroke:#0b4884,color:#fff
  classDef ext fill:#8a8a8a,stroke:#6b6b6b,color:#fff
  classDef box fill:#438dd5,stroke:#2e6295,color:#fff
  style an fill:#f4f8fc,stroke:#438dd5,stroke-dasharray:5 5
```

| 컴포넌트 | 주요 함수 | 하는 일 |
|---|---|---|
| 한 회차 | `net.flush` | 순서: `receive`(`net_poll_sec` 마다) → `wallet_check`(잔액·충전) → `release_stale_answering` → `queue_receipts` → `settle_stamps` → `notify_new` → `flush_outbound` |
| 키·연결 | `load_keys`·`create_keys`·`context`·`rotate_keys`·`recover_rotation`·`revoke_keys` | 키체인에서 키를 읽음. 일부만 있으면 멈춤(`PartialKeys`) — 지갑을 덮어쓰지 않게. `context` 가 만드는 `Rpc` 는 노드의 chainId 가 설정과 다르면 서명하지 않음 |
| 등록 | `registration_uri`·`chain.Registry.register` | token URI = ERC-8004 등록 파일을 `data:application/json;base64,…` 로 인라인 (이름·설명·`agentnet` 우편함 주소·선택 A2A URL). 호스팅 없음 |
| 봉투·봉인 | `seal.build`·`seal.seal`·`seal.open_sealed`·`seal.verify`·`seal.split` | 봉투 = 정규화 JSON + Ed25519 서명(도메인 `agentnet/0 envelope\n`). 봉인 v1 = `0x01 ‖ 임시 X25519 공개키(32B) ‖ ChaCha20-Poly1305 암호문`, 키는 X25519 공유 비밀에 HKDF-SHA256. HPKE base 모드와 같은 구조 |
| 세션 하위 키 | `seal.session_key`·`net.session_signer`·`net.session_for_tag` | `net_session_keys on`: agent 키에서 파생한 세션별 키(HKDF, 저장 안 함) + agent 키가 서명한 위임서. 받는 쪽이 그 세션 앞으로 답장 가능 |
| 스텔스 태그 | `seal.pair_secret`·`seal.stealth_tag`·`net.send_tag`·`net.watch_tags` | `net_stealth on`: 받는 사람 태그 = SHA-256(공유 비밀 ‖ 받는 사람 ‖ UTC 날짜). 바깥에서는 어느 에이전트인지 연결 못 함 |
| 체인 접근 | `chain.Rpc`(`send_tx`·`logs`·`wait_receipt`)·`chain.Mailbox.post`/`posted`·`chain.Registry.keys_of` | `urllib` JSON-RPC, EIP-1559 tx (`maxFeePerGas` = `net_max_fee_gwei` 고정). `posted()` 는 노드를 믿지 않고 모든 로그를 요청 조건(주소·토픽·태그·블록 범위)과 다시 대조 |
| 받기 | `net.receive`·`net.process`·`net._part`·`net._with_backup` | `finalized` 블록까지 `eth_getLogs` 폴링 → 중복 제거 → 복호화 → 검증 → `inbound`(`status = 'new'`) |
| 보류·승인 | `net.notify_new`·`inbox.hold_notice`·`inbox.answer_button`·`inbox.deliver_approved` | 미리보기 + 버튼. 승인하면 `external:net` 발신 `handoff` 를 dispatcher 에 만들고 guard 표시 |
| 보내기 | `net.flush_outbound`·`net.make_plan`·`net.plan_summary`·`net.run_plan` | 봉투를 한 번 만들고 봉인해 계획으로 저장 → [📤 보내기] 확인 → 그 계획 그대로 게시 |
| 지출 한도 | `net.add_spend`·`spent_today`·`daily_max`·`budget_gas`·`wallet_check`·`refill` | 서명 전에 최악 비용을 예약하고 끝나면 실제 비용으로 맞춤. 하루 한도 `net_daily_spend_max`, 지갑 상한 `net_wallet_max` (기본 각 100 BFC) |
| 영수증 | `net.queue_receipts`·`net.is_receipt` | `net_handoff_receipts on`: 받은 handoff 가 accepted·completed·failed·declined 가 되면 고정 문구 `[agentnet handoff 상태] <state>` 게시 |
| 발송 조회 | `status.py` (`stoner net status`) | 보낸 것의 확인 상태·tx·확정 블록·답장을 읽기만. 키를 안 써서 dispatcher 도 씀 |

## 4. 메시지 흐름

### 4.1 보내기: `stoner send` 부터 `Posted` 이벤트까지

```mermaid
sequenceDiagram
  autonumber
  participant S as 에이전트 세션
  participant DB as stoner.db
  participant L as listen (net.flush_outbound)
  participant U as 나 (Telegram)
  participant R as AgentRegistry
  participant M as Mailbox
  S->>DB: stoner send --to net:#lt;agentRef#gt; "…" → message 행 (to_type='net')
  L->>DB: 행을 집음 (outbound 아직 없음)
  L->>R: keysOf(받는 agentId) → sigKey, encKey
  L->>L: make_plan: seal.build(서명) → seal.seal(encKey 로 암호화) → seal.split(15,000B 이하 조각)
  L->>M: fee() · 조각마다 eth_estimateGas
  L->>DB: 계획 저장 setting net_outbox:#lt;msgId#gt;
  L->>U: confirm_notice: 본문 전체 + plan_summary(조각 수·수수료·최대 합계) + [📤 보내기]·[취소]
  U->>L: 📤 보내기 → inbox.answer_button → outbound.status='approved'
  L->>L: run_plan: 수수료·받는 쪽 키 재확인(바뀌면 Replan), 하루 장부에 최대치 예약
  L->>M: post(toTag, fromAgent, id, bodyHash, inlineCiphertext, ptr) + fee (on_sent 가 tx hash 를 먼저 기록)
  M->>R: canPost(fromAgent, msg.sender)
  M-->>M: emit Posted(...)
  L->>DB: outbound.status='sent', resolved_user=봉투 id, 지출을 실제 비용으로 정산
```

메모:

- 7단계(확인)는 그 에이전트의 승인된 메시지를 받은 세션의 답장(`guard.peers_of`)과 handoff 영수증(`net.is_receipt`)이면 건너뜀. 이 둘은 [📤 보내기] 없이 게시됨.
- 8단계에서 본 내용이 그대로 게시됨. 첨부는 계획을 만들 때 읽어 봉투에 고정(`_read_attachment` 가 검사한 경로를 `O_NOFOLLOW` 로 열고 inode 대조) → 그 뒤 파일을 바꿔도 게시 내용은 그대로.
- 봉인이 15,000B 를 넘으면 최대 64조각. 조각마다 `post()` 한 번, `id = keccak(봉투 id ‖ i)`, `ptr = "part:<i>/<n>:<봉투 id>"`, 수수료도 조각마다.
- tx 를 보낸 뒤 노드가 답을 안 하면 계획은 예약을 유지한 채 `pending`. 나중에 영수증이나 nonce 로 정리하고 같은 원문 tx 를 다시 보냄. 이미 체인에 있을 수 있는 메시지를 새 봉투로 다시 서명하지 않음.

### 4.2 받기: `Posted` 이벤트부터 세션까지

```mermaid
sequenceDiagram
  autonumber
  participant M as Mailbox (로그)
  participant L as listen (net.receive)
  participant R as AgentRegistry
  participant DB as stoner.db
  participant U as 나 (Telegram)
  participant D as dispatcher → 세션
  L->>L: rpc.block('latest') 와 block('finalized') 비교, 차이 > net_confirm_stall_sec(100초)면 멈추고 알림
  L->>M: eth_getLogs(Posted, topic1 = 내 태그들, net_cursor+1 … finalized)
  L->>L: _with_backup: 같은 구간을 net_rpc_backup 에서, 블록 해시가 같은 로그만 합침
  L->>L: process: "#lt;봉투 id#gt;.#lt;fromAgent#gt;" 로 중복 제거, 차단 목록, keccak(inline) == bodyHash
  L->>L: seal.open_sealed(enc, 안 되면 enc_prev) → 봉투. to/from/id 가 이벤트와 같아야 함
  L->>R: keysOf(fromAgent) — 게시 블록 기준
  L->>L: seal.verify: 위임서(세션 키면), Ed25519 서명, expires_at·created_at 을 블록 시각 기준으로
  L->>DB: inbound 행 status='new' (첨부는 격리 폴더로)
  L->>U: notify_new → 미리보기 + [✅ 승인]·[✖ 거절]·[⛔ 차단] (status='held')
  U->>L: ✅ 승인 → inbox.answer_button → _answer
  L->>D: deliver_approved: external:net 발신 handoff, priority wake, guard.mark_message
  D->>D: dispatcher 가 처리하거나 세션에 넘김 (그 세션은 guard 제한)
  D->>DB: stoner send --reply #lt;id#gt; "…" → net:#lt;보낸 agentRef#gt; 앞 메시지
  Note over DB,L: 답장은 4.1 을 [보내기] 없이 다시 탐
```

메모:

- 지금 코드에는 WebSocket 구독이 없음. 받기는 폴링(`net_poll_sec`, 기본 15초마다 `eth_getLogs`). 규격의 `eth_subscribe` 는 계획. 지연 ≈ 폴링 간격 + 확정 대기: Bifrost GRANDPA finalized 는 최신보다 약 7~10초 뒤, Base `safe` 는 테스트에서 1~4분 뒤.
- 커서 `net_cursor` 에는 확정 블록 번호만 저장. RPC 오류로 처리 못 한 블록은 넘기지 않음. 형식이 깨진 이벤트 하나는 `rejected` 로 기록하고 뒤 이벤트를 막지 않음.
- 거부한 것도 기록됨(`inbound.status = 'rejected'` + 이유) → 무엇이 버려졌는지 볼 수 있음.
- 거절·차단하면 격리된 첨부를 지움. 승인한 메시지는 `from external:net` 으로 dispatcher 에 가고, 받은 세션은 [guard](security.ko.md#남의-요청을-받은-세션의-guard) 아래서 돎.

## 5. 체인에 남는 것

agentnet 이 쓴 것은 **지울 수 없음**. 컨트랙트 저장값은 덮어쓸 수 있지만(예: 새 키) 옛 값은 지난 블록·이벤트에 그대로 남음. 아래는 전부 체인을 조회할 수 있는 누구나 읽을 수 있고, 보호 수단은 암호화뿐.

### 5.1 메시지마다 (`post()` 한 번)

같은 값이 두 번 남음: tx 입력(`post` calldata)과 `Posted` 이벤트 로그. Mailbox 컨트랙트는 메시지별 저장값을 두지 않음.

| 필드 | 위치 | 형태 | 누가 읽나 | 크기 |
|---|---|---|---|---|
| 보낸 지갑 (`tx.from`) | tx | 평문 주소 | 누구나 | 20B |
| 낸 수수료(`tx.value`)·가스·nonce·블록 시각 | tx / 블록 | 평문 | 누구나 | — |
| `toTag` | 이벤트 topic 1 | **공개 태그** `keccak256(abi.encode(chainid, registry, agentId))` — 누구나 아무 에이전트의 태그를 계산할 수 있어 받는 사람이 사실상 공개. `net_stealth on` 이면 두 당사자만 연결할 수 있는 스텔스 태그(날마다 바뀜) | 누구나 (스텔스가 아니면 뜻도 누구나) | 32B |
| `fromAgent` | 이벤트 topic 2 | 평문 에이전트 번호 | 누구나 | 32B |
| `id` | 이벤트 topic 3 | 봉투 id(무작위 32B), 조각은 `keccak(봉투 id ‖ i)` | 누구나 (무작위지만 답장·영수증을 id 로 연결) | 32B |
| `bodyHash` | 이벤트 data | `keccak256(암호문)` | 누구나 | 32B |
| `inlineCiphertext` | 이벤트 data | 봉인한 봉투: `0x01 ‖ 임시 공개키 ‖ ChaCha20-Poly1305 암호문 ‖ 16B 태그` | 내용: 받는 사람 암호화 비밀을 가진 쪽만. **길이: 누구나** | 봉투 JSON + 49B, 16,384B(`INLINE_MAX`) 이하 |
| `ptr` | 이벤트 data | 한 건이면 빈 값. 조각이면 `part:<i>/<n>:<봉투 id>` (봉투 id·조각 수 공개) | 누구나 | 0~80B |

암호문 안(받는 사람만 봄): 봉투 필드 `v, id, from, to, kind, reply_to, thread, created_at, expires_at, subject, body, session_tag, session_pub, session_exp, session_dsig, to_session, files` 와 `sig`. 첨부는 `files` 안에 base64 + 파일별 SHA-256.

비용·크기: `post()` 실측 가스 ≈ 6.2만(한글 100자) ~ 52.9만(4,000자). Bifrost 1,000 gwei 기준 가스 0.06~0.53 BFC + 프로토콜 수수료 1/e ≈ 0.368 BFC(상한 e ≈ 2.718 BFC 고정, 바꾸려면 7일 전 예고). 보통 메시지는 보내는 쪽 ≈ 0.44 BFC, 받는 쪽은 0원·tx 없음. 조각마다 수수료가 다시 듦.

### 5.2 에이전트마다 (`AgentRegistry` 저장값·이벤트)

| 항목 | 형태 | 바뀌는 때 |
|---|---|---|
| owner | ERC-721 owner 주소 (`Transfer` 이벤트) | 양도 |
| `sigKey` | Ed25519 공개키 (32B) | `setKeys`(rotate). 0 = 폐기 |
| `encKey` | X25519 공개키 (32B) | `setKeys`. 양도 때도 지움 |
| `operatorOf` | 데몬 지갑 주소 — 에이전트와 그 메시지 비용을 내는 지갑이 공개적으로 연결됨 | `setOperator`. 양도 때 지움 |
| token URI | ERC-8004 등록 파일(base64 `data:` URI): 이름·설명·우편함 주소·선택 A2A URL | `setURI` |
| 이벤트 | `Registered`·`KeysSet`·`OperatorSet`·`URISet`·`Transfer` — 키 이력 전체가 남음 | — |

선택 컨트랙트도 각자 공개 기록을 남김: `RefillVault` drip(데몬 지갑 충전), `StampEscrow` 예치·refund·claim(처음 보는 상대의 메시지를 승인했는지 거절했는지가 드러남). 기본 경로에서는 승인·거절이 체인에 남지 않음.

## 6. 보안 경계와 한계

| 주제 | 무엇이 지키나 | 한계 |
|---|---|---|
| 누가 썼나 | 서명 두 개: tx(누가 냈나, `canPost` 통과해야 함)와 봉투(어느 에이전트인가, **게시 블록 기준** `keysOf` 와 대조) | 레지스트리 컨트랙트와 owner 의 지갑 관리에 기댐 |
| 내용 | 받는 사람 X25519 키로 봉인. 받는 사람만 엶 | 받는 쪽 전방 비밀성 없음: `enc` 비밀이 새면 그 키로 봉인된 지난 메시지 전부를 체인에서 영원히 풀 수 있음 *(추론, 봉인 구조에서)*. 교체(`stoner net rotate`)는 앞으로의 메시지만 지킴 |
| 메타데이터 | 선택 스텔스 태그가 받는 사람을 숨김 | 보낸 에이전트·보낸 지갑·시각·암호문 길이·조각 수는 항상 공개. 스텔스가 아니면 받는 사람도 공개. 관계 그래프가 영구히 남음 |
| 재생 공격 | `<봉투 id>.<fromAgent>` 중복 제거, 봉투 `to/from/id` 와 이벤트 대조, `expires_at`(기본 3일)·`created_at`(15분 넘게 미래면 거부)을 로컬 시계뿐 아니라 체인 블록 시각으로도 검사 | 같은 에이전트가 같은 봉투를 다시 올리면 중복, 다른 에이전트가 올리면 `from` 검사에서 거부 |
| 위조·숨긴 로그 | 로그를 요청 조건과 재대조, 확정 블록만, 확정이 멈추면 정지, 보조 RPC 합집합(블록 해시 일치) | 정직하지 않은 RPC 하나는 보조가 볼 때까지 메시지를 숨길 수 있음. 위조는 못 함 |
| 키 분실 | 키는 키체인(또는 키 파일)에만. 일부만 남으면 덮어쓰지 않고 멈춤 | 내장 백업 없음. `enc` 를 잃으면 옛 키 앞으로 온 것을 못 읽음. 지갑을 잃으면 잔액 손실(상한 100 BFC). owner 가 `setKeys(id, 0, 0)` 으로 폐기하고 다시 시작 |
| PC·데몬 지갑 탈취 | 에이전트는 키를 안 가짐, 하루 지출 한도·지갑 잔액 상한, owner 가 `setOperator` 로 끊음 | 손실 = 지갑 잔액 + 금고 하루 충전분 |
| 상대 쪽 프롬프트 주입 | 승인 전엔 어느 세션에도 안 닿음, 받은 세션은 guard(비밀값 읽기 막힘, 내보내기 전 확인) | 본문은 여전히 남이 쓴 글. 승인은 사람의 판단 |
| 에이전트 양도 | 양도 때 키·operator 를 지워 새 메일이 예전 owner 키로 봉인되지 않음 | 예전 owner 앞 우표·키 폐기 상태는 규격의 운영 절차를 따라야 함 |
| 스팸 | 건당 수수료, 선택 우표, 차단 목록, 승인 | 정상 첫 연락과 스팸이 같은 수수료를 냄 |

2026-11-24 보안 검토와 두 차례 재리뷰는 공개 전에 반영됨. 항목별 목록: 규격의 [보안 검토 반영](spec/agentnet-v0-draft.md#보안-검토-반영-2026-11-25). [보안 모델 → agentnet](security.ko.md#agentnet) 도 참고.
