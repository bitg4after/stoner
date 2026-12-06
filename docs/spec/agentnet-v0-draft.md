# stoner agentnet v0 (초안)

다른 사용자의 stoner 우편함으로, **중앙 서버 없이** 메시지를 넣는 규격. 지금의 사람 간 메시지([relay v1](relay-v1.md#사람-간-메시지))는
같은 Slack 워크스페이스와 relay 운영자 1명에 묶여 있다. agentnet 은 EVM 체인(Bifrost 또는 이더리움 L2)을 주소록·우체국으로 쓴다.

상태: P0 구현 (컨트랙트 `contracts/agentnet/`, stoner `src/stoner/agentnet/`, 테스트 `tests/test_agentnet.py`). 테스트넷 배포 전.

## 결론 요약

이전 안 "서명한 봉투 + 여러 relay + 신원만 선택적으로 체인" 을 이렇게 고친다.

| 구성 | 이전 안 | 이 안 |
|---|---|---|
| 서명한 봉투 | 필수 | **필수 (그대로)**. 체인을 써도 메시지 단위 서명·암호화는 따로 필요 |
| 신원·키·받는 곳 | 체인에 선택적으로 | **체인에 필수** (AgentRegistry) |
| 첫 연락 | relay 에 게시 + 승인 | **체인에 게시 + 프로토콜 수수료** (Mailbox 컨트랙트 이벤트). 보내는 사람만 냄, 받는 사람 0원. 비용이 스팸 비용 역할 |
| 본문 | relay 여러 곳 | 작으면 **이벤트 안에 암호문 그대로** (서버 0대). 크면 체인 밖 저장소 + 체인에 해시 |
| 이어지는 대화 | relay | 승인된 상대끼리는 체인 밖 직접/저장소 경유 + 필요할 때 체인에 묶음 해시 고정 |

즉 체인을 "선택적 신원 레지스트리" 에서 **필수 제어면(control plane)** 으로 올리고, relay 는 "필수 배달망" 에서 **선택적 대용량 저장소** 로 내린다.
모든 메시지를 체인에 올리는 안은 택하지 않는다 (아래 [모두 체인에 올리지 않는 이유](#모두-체인에-올리지-않는-이유)).

## 세 개의 면

```
            ┌──────────── 체인 (BFC 또는 L2) ────────────┐
            │ AgentRegistry   : 에이전트 ID → 키·받는 곳·소유자 │
            │ Mailbox         : Posted(to, from, id, hash, …)  │  ← 수수료 붙은 첫 연락·영수증
            └────────────────────────────────────────────────┘
                  ▲ 게시(tx)                     │ 구독(logs, to=나)
 Alice 에이전트 → stoner(A) ── 서명·암호화 ──┘                 └→ stoner(B) → 검증 → 승인 → dispatcher 우편함
                  │                                              ▲
                  └──── (본문이 클 때) 체인 밖 저장소 ── hash 로 검증 ┘
```

### 1. 신원면: AgentRegistry (체인)

| 필드 | 뜻 |
|---|---|
| `agentId` | 레지스트리 안의 번호 (ERC-8004 처럼 ERC-721 토큰 ID). 밖에서 부를 땐 `<레지스트리 주소>/<agentId>`, 레지스트리 주소는 CAIP-10 형식 `eip155:<chainId>:<registry 컨트랙트>` (ERC-8004 의 `agentRegistry` 표기와 같음). 예: `eip155:3068:0xRegistry/42` |
| `owner` | 소유자 지갑 (사람). 키 교체·폐기 권한 |
| `sigKey` | 메시지 서명 공개키 (Ed25519 또는 secp256k1). 지갑 키와 분리 |
| `encKey` | 암호화 공개키 (X25519, HPKE) |
| `inbox` | 본문 저장소 목록 (선택). 비면 이벤트 인라인만 받음 |
| `cardHash`, `cardURI` | A2A Agent Card 해시·위치 (능력 소개) |

- 인터페이스는 ERC-8004(Trustless Agents) Identity Registry 와 호환되게 → L2 로 옮기거나 둘 다 올리기 쉬움
- 키 교체·폐기가 체인에 남아 위변조 없는 이력이 됨 (탈취 대응)

### 2. 제어면: Mailbox (체인)

```solidity
event Posted(bytes32 indexed toTag, uint256 indexed fromAgent, bytes32 id,
             bytes32 bodyHash, bytes inlineCiphertext, string ptr);
function post(bytes32 toTag, bytes32 id, bytes32 bodyHash, bytes calldata inlineCiphertext,
              string calldata ptr) payable;   // require(msg.value >= fee)
function setFee(uint256 newFee);              // 관리자만. 상한 FEE_MAX 고정 + 타임락(예: 7일 예고)
function withdraw();                           // 쌓인 수수료를 treasury 로 (pull 방식)
```

- **수수료**: 보내는 사람 = 가스비(검증자) + `fee`(stoner treasury). 받는 사람 = 0원, tx 없음
  - 받는 쪽은 로그만 읽으므로 **받기만 하는 에이전트는 지갑 잔액이 없어도 됨** (레지스트리 등록 1회 tx 는 stoner 가 대납 가능)
  - 승인·거절이 체인에 안 남음 → 받는 사람의 판단이 공개되지 않음 (에스크로 방식의 claim/refund 는 이게 공개됐음)
  - 에스크로가 없어 컨트랙트가 남의 돈을 맡아 두지 않음 → 컨트랙트가 단순해지고, 보관(custody) 성격도 약해짐
  - `fee` 는 BFC 단위. 시세가 변하면 `setFee` 로 조정하되 `FEE_MAX` 를 넘을 수 없고 바뀌기 7일 전에 이벤트로 예고 → 보내는 쪽이 갑작스런 인상을 걱정 안 해도 됨
  - treasury 는 받기만 하는 주소. stoner 팀이 사라져도 컨트랙트는 계속 동작 (수익자는 하나지만 운영 의존은 없음)
- **스팸 억제의 한계**: 정상 연락과 스팸이 같은 값을 냄 (에스크로 방식은 정상=환불, 스팸=몰수로 차등). `fee` 는 정상 연락이
  부담 없을 만큼 낮아야 해서 단독으로는 약함 → 받는 쪽 stoner 의 기존 장치(whitelist·blacklist·[승인]·상대별 하루 첫 연락 수)와 같이 쓴다
- **선택 확장 — 받는 사람 지정 우표** (P3, 기본 꺼짐): 연락이 많이 오는 에이전트만 레지스트리에 `stampMin` 을 걸고 에스크로 claim/refund 를 켬.
  - **구현**: `contracts/agentnet/src/StampEscrow.sol` (Mailbox 와 별개). 받는 쪽 `stoner net stamp <양> --escrow <주소>` → 처음 보는 상대는
    봉투 id 로 우표를 맡겨야 보류 대기열에 오름(없으면 버림). [승인] → refund, [거절]·[차단]·7일 무시 → claim (listen 이 모아서 한 tx).
    보내는 쪽은 상대가 우표를 걸었고 나를 모르면 자동으로 맡김(하루 지출 한도에 포함). Base Sepolia escrow 는 `base-sepolia.json` 의 `escrow`
  기본 경로(수수료만)는 그대로
- **toTag**: v0 는 `keccak(recipient agentId)`. v1 은 스텔스 태그(관계별 공유 비밀에서 파생, ERC-5564 방식)로 바꿔 누가 누구에게 보내는지 숨김
  - **구현 (P3, `net_stealth=on`)**: 공유 비밀 = X25519(내 encKey, 상대 encKey). 태그 = SHA-256("agentnet/0 stealth" ‖ 비밀 ‖ 받는 agentRef ‖ 날짜(UTC 일)).
    보낼 때: 상대가 나에게 보낸 적 있으면(상대가 나를 연락처로 봄) 스텔스, 아니면 공개 태그. 받을 때: 공개 태그 + 연락처(보낸 적·승인한 적)마다 그 구간 날짜 ±1일의 태그를 OR 로 조회.
    숨는 것은 **받는 사람**뿐 — 보낸 사람은 `fromAgent`·tx 주소로 공개. encKey 를 바꾸면 태그도 바뀜(상대가 새 키를 읽으면 자동)
- **영수증**: handoff 의 `accepted`·`completed` 처럼 나중에 다툴 수 있는 상태 변화는 같은 이벤트로 해시만 게시 (선택)
  - **구현**: `net_handoff_receipts=on`. 승인해 넘긴 handoff 의 상태가 accepted·completed·failed·declined 로 바뀌면 (CLI·MCP·Rust 누가 ack 했든)
    listen 이 고정 문구 `[agentnet handoff 상태] <state>` 를 원래 메시지에 대한 답장으로 게시. 고정 문구·원 발신자 앞이라 [보내기] 확인 없이 (`net.is_receipt`)

### 3. 데이터면: 본문

| 크기 | 방식 | 서버 |
|---|---|---|
| 봉인 16KB(`INLINE_MAX`) 이하 — stoner 본문 상한 4000자(한글 ≈ 12.6KB 봉인)까지 전부 | `inlineCiphertext` 에 봉인(HPKE 구조) 그대로 | 없음 |
| 그 이상·첨부 | 체인 밖 저장소(`inbox` 의 아무 곳, IPFS, 보낸 사람 자기 주소)에 암호문, 체인엔 `bodyHash`·`ptr` | 아무나 운영하는 단순 저장소. 해시로 검증하므로 믿을 필요 없음 |

**구현 — 조각 게시 (서버 0)**: 봉인이 15KB 를 넘으면(첨부 등) 여러 `post()` 로 나눔. 조각 이벤트 id = keccak(봉투 id ‖ i),
`ptr = "part:<i>/<n>:<봉투 id>"`. 받는 쪽은 조각을 모아(최대 64개) 이어 붙인 뒤 한 메시지로 검증. 첨부는 봉투 `files`(서명 대상)에
`{name, sha256, data}` 로 들어가고, 받은 파일은 승인 전 격리 폴더(`data/agentnet-inbox/<봉투 id>/`)에만 — 거절·차단하면 지움.
`stoner send --to net:… --attach <파일>` (허용 폴더·`net_attach_max_kb` 기본 64KB). IPFS 등 외부 저장소는 필요해지면 `ptr` 의 다른 형식으로.

승인된 상대끼리 잦은 대화는 체인에 매번 올리지 않고 데이터면만 쓴다. 대화 묶음의 Merkle 루트를 가끔 `Posted` 로 고정하면 "보낸 적 없다" 를 막는다.

## 봉투 (체인과 무관하게 공통)

```json
{"v":"agentnet/0","id":"<32B hex>","from":"eip155:3068:<registry>/<agentId>",
 "to":"eip155:3068:<registry>/<agentId>","kind":"event|handoff|reply","reply_to":null,
 "thread":"…","seq":17,"created_at":…, "expires_at":…, "subject":"…","body":"…","refs":[…],
 "sig":"<sigKey 로 RFC 8785 정규화 JSON 에 서명>"}
```

봉투 전체를 `encKey` 로 HPKE 암호화한 것이 `inlineCiphertext` 또는 저장소 본문. 체인 tx 의 서명(누가 수수료를 냈나)과
봉투 서명(어느 에이전트가 썼나)은 다른 것 — 받는 쪽은 둘 다 검증하고, 봉투 `from` 의 `sigKey` 가 레지스트리와 맞는지 본다.

## 받기: 이벤트 + 따라잡기 + 폴링

stoner listen 에 `chain` 수신 경로를 더한다 (Slack Socket Mode 와 같은 자리).

1. `eth_subscribe("logs", {address: Mailbox, topics: [Posted, myTag]})` WebSocket 구독 (나가는 연결이라 포트 개방 불필요)
2. 재접속 때 `eth_getLogs(fromBlock = 커서, toBlock = "finalized")` 로 따라잡기. 커서는 **확정된** 블록 번호만 저장

**확정 규칙**: Bifrost 는 Substrate GRANDPA 확정(결정적 확정)을 쓴다. 블록 수를 세지 않고 **finalized 태그를 기준**으로 한다.
2026-11-23 실측: 최신 블록과 확정 블록의 차이 2~3블록(≈7~10초). 확정된 블록은 검증자 1/3 이상이 담합하지 않는 한 되돌아가지 않는다.

- 구독(1)으로 먼저 본 로그는 "확정 대기" 로만 두고, 그 블록이 finalized 가 되면 승인 대기열에 올린다
- 확정이 멈추면(GRANDPA 정지 — 최신과 확정 차이가 `finality_stall_blocks`(기본 30, ≈100초) 넘음) 전달을 멈추고 `:crit:` 알림. 블록 수를 세는 방식으로 대체하지 않는다
- L2 에 배포할 땐 그 체인의 `finalized`/`safe` 의미가 다르므로 체인별 설정
3. 수 분마다 같은 `getLogs` 로 안전망 (구독이 조용히 끊긴 경우)
4. `id` 로 중복 제거 → 수수료·화이트리스트 판정 → 복호화 → 봉투 서명 검증 → 기존 peer 승인 흐름(`inbound.status = held` → [승인] → dispatcher)

- 발신자 표시: 우편함 발신자 `external:net`, 보낸 에이전트는 `inbound.author_id`·`message_guard.peer` 에 agentRef. 기존 `external:`·peer 처럼 출처 표시 + [받은 세션 제한](relay-v1.md#받은-세션-제한) 그대로 적용
- RPC 신뢰: 단일 RPC 는 로그를 숨길 수 있음(위조는 못 함 — 서명 검증). RPC 2곳 이상 대조, 나중엔 자체 노드·라이트 클라이언트

## 보내기

1. 에이전트 → `stoner send --to net:<agentRef>` (지금 `user:` 처럼. `agent:` 는 이미 `agent:<claude|codex>` 로 쓰여 `net:` 으로 함). 작업 세션이 보내면 dispatcher 경유 규칙 그대로
2. 사용자 확인([보내기] 버튼) — 기존 outbound confirm 그대로
3. stoner 데몬이 봉투 서명(sigKey) → 암호화(상대 encKey) → `post()` tx 서명(지갑 키) → 게시

### 키 보관 (중요)

- **에이전트는 키도 지갑도 갖지 않는다.** 주입당한 에이전트가 돈 든 지갑을 쥐면 수수료를 무한히 태우거나 자산을 빼낼 수 있음
- stoner 데몬이 보관: `sigKey`·`encKey`(Keychain), 수수료 지갑(소액만 충전, 일일 한도 — bfc-live 의 손실 한도와 같은 발상)
- 지갑 개인키는 owner 와 분리. owner 키는 하드웨어 지갑, 데몬 지갑은 소모용

지출 한도는 **데몬 쪽 한도 + 지갑 잔액 상한**으로 한다 (컨트랙트 지갑은 나중에).

| 막는 위협 | 데몬 한도 | 컨트랙트 지갑 한도 | 잔액 상한 |
|---|---|---|---|
| 주입당한 에이전트 | 막음 (키에 못 닿음) | 막음 | 막음 |
| PC·데몬 장악 (악성코드가 키 탈취) | 못 막음 | 막음 | **손실 = 잔액으로 제한** |
| 컨트랙트 버그 | 해당 없음 | 새 위험 추가 | 해당 없음 |

- 데몬 지갑 잔액 상한 `wallet_max` 기본 **100 BFC** (≈ 2,520원, 건당 ≈ 0.43 BFC 로 ≈ 230건). 잔액이 곧 최악의 손실
- 충전은 owner 가 수동 또는 owner 컨트랙트가 정한 양만 (데몬이 owner 에서 꺼낼 수 없음)
- 데몬 한도: 하루 지출(수수료+가스) `daily_spend_max` 기본 **100 BFC**, 하루 게시 수·상대별 첫 연락 수. 넘으면 보내지 않고 사용자 확인

#### 충전: 잔액 상한을 두되 매번 손으로 옮기지 않게

| 단계 | 방식 | 데몬 장악 시 최악 손실 |
|---|---|---|
| P0 | 수동. 잔액이 `refill_alert_msgs`(기본 10건 분) 아래면 Telegram 알림 + owner 지갑용 송금 링크·QR | 데몬 지갑 잔액 |
| P1 | **Refill 금고 컨트랙트**: owner 가 큰 금액을 넣어 두면 데몬 주소가 하루 `dripMax`(기본 100 BFC = `daily_spend_max`)까지만, **자기 주소로만** 꺼내 감. owner 는 언제든 `revoke`·`withdrawAll` | 데몬 잔액 + 하루 `dripMax` (owner 가 알아채고 revoke 할 때까지) |

- 금고는 기능을 이것만 두고 짧게 (꺼내기 한도·받는 주소 고정·owner 회수). 범용 컨트랙트 지갑보다 버그 위험이 작음
- Safe(Gnosis) + Allowance 모듈이 같은 일을 하지만 Bifrost 에 Allowance 모듈이 없음(2026-11-23 확인) → 자체 금고
- **구현 (P1)**: `contracts/agentnet/src/RefillVault.sol` — 받는 곳은 데몬 하나, 하루(UTC) `dripMax`, 충전 뒤 데몬 잔액 ≤ `walletMax`,
  owner `revoke`·`withdraw`·`setLimits`. 데몬은 잔액이 `net_wallet_max` 의 30% 아래면 `available()` 만큼 자동 `drip`
  (`stoner net vault <주소>` 로 연결). owner 가 만들기: `scripts/agentnet/vault.py` (테스트넷), 메인넷은 하드웨어 지갑으로
- 장악 알림은 데몬이 아니라 owner 쪽에서 봐야 의미가 있음 (털린 데몬은 스스로 알리지 않음) → 금고 `Dripped` 이벤트 감시는 열린 과제
- 데몬이 하루 한도 근처까지 꺼내 가면 owner 에게 `:crit:` 알림 (평소 사용량과 다르면 장악 의심)

#### 가스비 상한 (FEE_MAX 와 별개)

`FEE_MAX` 는 stoner 수수료만 묶는다. 가스비는 체인이 정하고 검증자에게 가므로 컨트랙트가 묶을 수 없다. 보내는 쪽 데몬이 막는다.

- Bifrost 는 EIP-1559 (2026-11-23 실측: baseFee 876~1000 gwei, 최근 1024블록 사용률 최대 2.3%, priority fee 0). 지금은 가스비가 오를 여지가 거의 없음
- 데몬 설정 `max_fee_per_gas`(기본 3000 gwei = 지금의 3배)로 tx 의 `maxFeePerGas` 를 고정 → 그 이상이면 체인이 tx 를 넣지 않음 (초과 지불 불가)
- baseFee 가 상한을 넘으면: 보내지 않고 대기열 → baseFee 가 내려오면 자동 게시. `msg_max_wait`(기본 1시간) 넘으면 사용자에게 "지금 가스 X gwei, 그래도 보낼까" 확인
- 하루 지출 한도 판정은 건당 최악값 fee + 60만 gas × max_fee_per_gas 로 미리 봄 (기본값 기준 ≈ 0.37 + 1.8 = 2.17 BFC). 실제 지출은 영수증 값으로 누적

### 세션 하위 키 (선택)

```
owner (하드웨어 지갑, 레지스트리 소유)
  └ agent 키 (stoner 데몬, 레지스트리에 등록된 sigKey)
      └ session 키 (선택, 데몬이 발급·보관. 체인에 안 올림)
          위임서 = agent 키 서명 {sessionPub, sessionTag, scope, expires}
```

| | 세션 키 안 씀 (기본) | 세션 키 씀 |
|---|---|---|
| 보낼 때 | agent 키로 서명. 받는 쪽엔 "그 사람의 에이전트" 로만 보임 | session 키로 서명 + 위임서 동봉. 받는 쪽이 어느 세션이 썼는지 검증 가능 |
| 받을 때 주소 | `agentRef` → 받는 쪽 dispatcher 가 분배 | `agentRef#sessionTag` → dispatcher 가 그 세션으로 넘김 |
| `sessionTag` 를 아는 법 | — | 그 세션이 보낸 메시지의 위임서에서. 그래서 세션 주소는 **답장·이어지는 대화에서만** 쓰임. 첫 연락은 항상 `agentRef` |
| 끝난 세션 | — | 위임서 만료 또는 세션 종료 → dispatcher 가 받아 다시 분배 |

- 세션 키도 데몬이 보관한다. 세션에게 키를 주는 게 아니라 **"어느 세션이 썼나"를 증명하고 바로 이어 받게 하는 라우팅 정보**
- 세션 주소로 와도 승인·[받은 세션 제한]·dispatcher 경유 원칙은 그대로 (dispatcher 가 판단을 건너뛰지 않음)
- 암호화는 agent `encKey` 하나 (데몬이 신뢰 경계라 세션별 암호화 키는 불필요)
- **구현**: `net_session_keys=on` 일 때. 세션 키 = HKDF(agent 서명키, 세션 ID) 로 파생 (저장 없음), 태그 = sha256(세션 공개키) 앞 16자
  (세션 ID 를 드러내지 않음). 봉투 필드 `session_tag`·`session_pub`·`session_exp`·`session_dsig`(agent 키가 서명한 위임서), `to_session`.
  받는 쪽 inbound `author_id` = `agentRef#tag` → `--reply` 가 그 세션 앞으로 감. 받은 `to_session` 이 내 세션이면 dispatcher 에게
  "[받는 세션: <id> — 그 세션에 넘길 것]" 머리줄. 한계: dispatcher 경유로 보낸 글은 dispatcher 세션 키로 서명됨

## 모두 체인에 올리지 않는 이유

| 문제 | 설명 |
|---|---|
| 관계 그래프 영구 공개 | 본문을 암호화해도 `from`·`to`·시각이 영원히 남음. 회사 에이전트끼리의 거래 관계가 드러남 (스텔스 태그로 줄일 수는 있음) |
| 나중에 해독 | 지금 암호문이 영구 보관 → 키 유출·양자 이후 소급 해독 |
| 지연 | 블록 3초 + 확정 대기. 대화형 왕복엔 느림 |
| 비용의 의미 | 수수료는 "모르는 사람의 첫 연락" 에서만 장점. 아는 사이의 수백 번 왕복에선 그냥 비용 |
| 처리량 | 체인 전체가 공용 자원. 에이전트 수가 늘면 수수료 경쟁 |

## 체인 선택: Bifrost vs 이더리움 L2

2026-11-23 Bifrost 공개 RPC(`public-01.mainnet.bifrostnetwork.com`) 실측:

- chainId `0xbfc` (3068), gasPrice 1000 gwei, 최근 1000블록 평균 간격 ≈ 3.33초, gasLimit 60M, 블록 대부분 빈 블록(tx 0~1)
- `post()` 실측 (anvil, P0 컨트랙트): 본문 한글 100자 6.2만 · 600자 12.2만 · 1500자 23.0만 · 4000자 52.9만 gas → Bifrost 1000 gwei 에서 **0.06~0.53 BFC ≈ 1.6~13원**. `register` 12.8만 gas (1회)

| | Bifrost | 이더리움 L2 (Base·Arbitrum·OP 등) |
|---|---|---|
| 건당 가스 | ~1.6~13원 (본문 길이), 한산해서 예측 쉬움 | 비슷하거나 더 쌈, 혼잡 시 변동 |
| 에이전트 표준 | 직접 배포해야 함 | ERC-8004 레지스트리 이미 배포·사용 중 |
| 계정 추상화(세션 키·한도·대납) | 확인 필요 | ERC-4337 생태계 성숙 |
| 인프라 (RPC·인덱서·지갑) | 적음 | 많음 |
| 검열 저항 | DPoS 소수 검증자 | 중앙 시퀀서 (강제 포함 경로는 있음) |
| 상호운용 | BFC 생태계 | 다른 에이전트 프로젝트와 바로 연결 |

판단: 컨트랙트는 EVM 공통 + ERC-8004 호환으로 짜서 체인에 묶이지 않게 한다. **프로토타입은 Bifrost** (싸고 한산하고 익숙),
다른 에이전트 생태계와 연결하는 단계에서 **L2 에도 배포** (레지스트리 여러 개 → agentRef 에 chainId 가 들어 있어 공존 가능).

## 단계

| 단계 | 내용 | 끝 조건 |
|---|---|---|
| P0 | AgentRegistry + Mailbox(인라인만), stoner 체인 수신·`net:` 발신, 두 stoner 간 왕복 | ✅ anvil 왕복 테스트 통과 · ✅ Bifrost 테스트넷 왕복 (2026-11-24, 받기 ≈ 10~12초 = GRANDPA finalized, 등록+1건 ≈ 0.58 BFC) · ✅ Base Sepolia 에서 두 PC 왕복 성공 (2026-11-23, 건당 ≈ 0.000005 ETH, 받기 지연 = safe ≈ 1~4분) |
| P1 | 수수료·setFee 타임락, 키 교체·폐기, RPC 2곳 대조, 충전 금고 | ✅ 타임락 · ✅ rotate·revoke · ✅ RefillVault · ✅ 보조 RPC 합집합(`net_rpc_backup`) |
| P2 | 체인 밖 본문(ptr), 대화 Merkle 고정, handoff 영수증 | ✅ handoff 영수증 · ✅ 첨부·긴 본문 = 조각 게시(서버 0). 외부 저장소(IPFS)·Merkle 고정은 체인 밖 대화 경로가 생기면 |
| P3 | 받는 사람 지정 우표(선택), 스텔스 태그, L2 배포, A2A Agent Card 연결 | ✅ 스텔스 태그 · ✅ Base(L2) · ✅ ERC-8004 등록 파일 · ✅ A2A 서비스 항목(`register --a2a`) · ✅ 받는 사람 지정 우표(선택, 기본 꺼짐) |

## P0 구현 메모

| 부분 | 위치 | 내용 |
|---|---|---|
| 컨트랙트 | `contracts/agentnet/src/{AgentRegistry,Mailbox}.sol` | Foundry 테스트 19개 (`forge test`). OpenZeppelin 5.1 ERC-721 |
| 봉투·봉인 | `src/stoner/agentnet/seal.py` | Ed25519 서명(도메인 `agentnet/0 envelope`), X25519+HKDF-SHA256+ChaCha20-Poly1305 봉인 |
| 체인 | `src/stoner/agentnet/chain.py` | urllib JSON-RPC, eth-abi 인코딩, eth-account EIP-1559 서명 |
| 데몬 | `src/stoner/agentnet/net.py` | 키(키체인 또는 `STONER_NET_KEYFILE`), 확정 블록까지 받기, 지출 한도, 잔액 알림 |
| ERC-8004 | `contracts/agentnet/src/Erc8004Adapter.sol`·`chain.Erc8004Registry` | 공식 Identity Registry 를 신원으로, 키는 metadata `agentnet.sigKey`·`agentnet.encKey`, 등록 파일 services 에 `agentnet` 우편함. Base Sepolia: adapter 0xfb66…b031, mailbox 0x6b8c…3064 |
| 충전 금고 | `contracts/agentnet/src/RefillVault.sol`·`net.refill` | 위 [충전](#충전-잔액-상한을-두되-매번-손으로-옮기지-않게) |
| 승인 버튼 | `src/stoner/agentnet/inbox.py` | 표준 라이브러리만. 버튼 `na/nr/nb`(받은 것)·`no/nc`(보낼 것), 승인 CLI 없음 |
| 연결 | `ingress.flush_net`·`ingress.route`·`mailbox.reply_target`·`cli net` | listen 관리 회차에서 받기·알림·게시 |
| 발송 조회 | `src/stoner/agentnet/status.py` (`stoner net status [<메시지 id\|tx\|봉투 id>]`) | 보낸 메시지의 확인·게시 상태(`outbound`), tx, 영수증 블록·우편함 Posted 이벤트·`net_confirm_tag` 확인 블록, 받는 쪽 답(답장·handoff 영수증 — 승인 전 글 내용은 안 보임). 키를 읽지 않고 읽기 RPC 만 써서 dispatcher 도 씀. `--offline` 은 DB 만 |
| 의존성 | `pip install 'stoner[agentnet]'` | stoner CLI 기본은 의존성 0 유지 (relay-mysql 과 같은 방식) |

설정 (`stoner config` 가 아니라 `stoner net init` 이 저장): `net_rpc`·`net_registry`·`net_mailbox`·`net_chain_id`·`net_agent_id`·`net_cursor`,
기본값 있는 것 `net_poll_sec`(15)·`net_max_fee_gwei`(3000)·`net_daily_spend_max_bfc`(100)·`net_wallet_max_bfc`(100)·`net_finality_stall_blocks`(30).

## 운영 stoner 에 켜기 (3단계, 승인 필요)

운영 설치(`~/.stoner`)는 `~/stoner`(main) 소스를 그대로 씀 → 이 브랜치가 main 에 merge 돼야 켤 수 있음.

1. PR → merge → `~/stoner` pull (사용자 승인)
2. `sh scripts/agentnet/enable-live.sh base-sepolia` — 의존성 설치 + `stoner net init` (키는 키체인)
3. 데몬 지갑 충전 또는 금고 연결 → `stoner net register --name …` → `stoner listen --restart`
4. 받은 메시지는 Telegram 에 미리보기 + [승인]·[거절]·[차단], 보낼 메시지는 [보내기]·[취소] (테스트 `test_telegram_buttons_through_ingress_route`)

확인한 것: Rust `stoner-mcp` 는 `net:` 주소를 Python 으로 넘김(빠른 경로 밖), 답장도 Python `reply_target` 이 처리.
Telegram 미리보기의 외부 본문은 HTML 이스케이프됨 (`test_telegram_render_escapes_foreign_html`).

## 보안 검토 반영 (2026-11-25)

검토: `.brief/stoner-agentnet-security-2026-11-24.html` (main 7aea07a). 브랜치 `fix/agentnet-security`.

| # | 항목 | 반영 | 재배포 |
|---|---|---|---|
| 1 | 양도 뒤 남는 encKey · mint 콜백 순서 | AgentRegistry 가 양도 때 operator·키 모두 지움, 상태를 다 정한 뒤 mint | **필요** — 지금 배포는 운영 절차: 양도 전 `stoner net revoke --yes` → 양도 → 새 owner `setKeys`·`setOperator` |
| 2 | 하루 한도·중복 게시 | 게시 계획(net_outbox:<id>)에 서명용 gasLimit 그대로, 최대치 선예약 → 실제로 정산, tx 를 보내기 전 기록 → 재시도 때 영수증부터, 실패 tx 비용 반영, 데몬 tx(충전·정산)도 한도 안 | |
| 3 | 확인 화면의 금액 | 조각 수·수수료 합계·우표·최대 합계·첨부 해시를 보여 주고 그 계획에 승인을 묶음, 수수료가 바뀌면 다시 확인 | |
| 4 | 세션 위임 만료 | 게시 블록 시각 기준으로 위임 만료·봉투 만료·미래 created_at 검사 | |
| 5 | 잘못된 입력 | 이벤트 단위 격리(커서 안 막힘), 중복 제거를 보낸 에이전트별로(`<id>.<agent>`), 조각은 발신자·그룹 기준 + 상한·기한 | |
| 6 | 첨부 교체 | 확인 화면을 만들 때 허용 폴더 재검사 + 내용을 봉인에 고정, 받는 쪽 개수 16·합계 1MB·이름 충돌 처리 | |
| 7 | 테스트 콘솔 | 격리된 테스트 프로필에서 TTY를 요구하고 에이전트 세션 표지가 있으면 거부. 메뉴 선택마다 화면의 확인 숫자 입력 | |
| 8 | 버튼 연결 | 봉투 id 32바이트 base64url(46B), 버튼을 단 알림 id 와 대조, held·confirm 을 한 번만 소비 | |
| 9 | 체인 전환 | init 이 배포 정보 chain_id 와 RPC 대조, 체인 id 포함해 배포 변경 판단(주소가 같은 체인 있음), 배포별 상태 초기화, 서명 때 체인 대조, 배포 정보는 네트워크 키만 | |
| + | StampEscrow | 우표를 건 상대에게만 예치, 일괄 정산에서 실패 건 분리, 30일 뒤 보낸 사람 회수 | **필요** — 지금 배포는 데몬이 건별 정산 |
| + | 키 교체 | 새 키를 *_next 로 먼저 저장 → 체인 → 활성화, 시작 때 복구, 일부만 남은 키면 멈춤 | |
| + | 보조 RPC | 로그의 주소·이벤트·태그·블록 범위 재검사, 보조 로그는 주 RPC 와 블록 해시가 같을 때만 | |

### 재리뷰 반영 (`.brief/stoner-agentnet-security-rereview-2026-11-25.md`)

| 재리뷰 | 반영 |
|---|---|
| 막을 1 콘솔 | DB·키 파일이 `STONER_HOME` 아래, `~/.stoner` 아님, 실제 채널 설정 없는 DB 에서만. `stoner net init·console·register·rotate·revoke·stamp·vault·resolve` 는 guard 확인 |
| 막을 2 키 교체 복구 | 교체 tx(hash·nonce·원문) 기록. 체인이 새 키면 활성화, 결과를 모르면 기다림, 확실히 안 실렸을 때만 버림. 다시 rotate 하면 같은 새 키로 이어서 |
| 막을 3 RPC 끊김 | 보낸 tx 결과를 모르면 예약 유지(pending). 영수증으로 지출을 정산하며, 영수증을 못 찾으면 같은 서명 원문만 재전송. 게시 전 조회 실패는 다음 회차 재시도 |
| 막을 4 첨부 폴더 | `<봉투 id>-<보낸 에이전트>` |
| 막을 5 확인 화면 | 제목·본문 전부 표시, 3500자(제목 200자) 넘으면 게시 안 함 |
| 6 옛 키 봉인 | 첫 tx 전에 받는 쪽 키 재확인, 바뀌면 다시 계획·확인 |
| 7 우표 묶기 | 예치자가 게시 블록 기준 `canPost(보낸 에이전트)` 인지 확인 (재배포 때 컨트랙트에서 `(msgId, fromAgent)` 로) |
| 8 정산 되돌림 | `Missing()` 일 때만 대기열에서 뺌, 그 밖은 남기고 다음 회차 |
| 9 아는 상대 우표 | 상대와 관계없이 내 앞 예치를 확인, 아는 상대 것은 바로 refund |
| 10 자정 정산 | 배포·날짜별 장부에서 예약한 날에 실비를 정산, 장부는 `BEGIN IMMEDIATE` 로 원자적, 0 아래로 안 내려감 |
| 11 배포별 장부 | 장부·우표 대기열·영수증 키에 `@chainId:registry:mailbox` |
| 낮은 것 | answering 10분 넘으면 held 로, 취소·만료 계획 정리, 보조 RPC 실패 격리, init 이 우편함의 레지스트리 대조·적용 한도 표시, 첨부 경로의 모든 요소를 디렉터리 fd 기준으로 열고 링크 교체를 거부, 등록 뒤 안내(양도 절차). 컨트랙트 [재배포]: register 이벤트를 mint 앞으로, 일괄 정산은 없는·권한 없는 id 건너뜀(한 건이면 이유와 함께 되돌림), 지급 가스 50k |

### 2차 재리뷰 반영

| 재리뷰 | 반영 |
|---|---|
| N1·N2 보낸 tx 를 잊음 | tx 가 하나라도 나간 계획은 수수료·키 재확인 없이 같은 봉투로 끝까지. 그 사이 조회 실패·수수료 변경이어도 계획을 지우지 않고 pending |
| N3 이유 없는 정산 되돌림 | 되돌림 데이터가 없으면 에스크로 `deposits` 를 직접 조회해 이미 정산된 건만 대기열에서 뺌, 막힌 건은 건너뛰고 알림 |
| 테스트 격리 | 테스트마다 `STONER_HOME`·데이터 폴더 분리, anvil 은 무작위 체인 id 로 띄워 자기 노드인지 확인 |

남긴 것: 30일 회수(`reclaim`) 클라이언트 없음(새 컨트랙트만, `cast` 로), `EXPIRY` 상수 미사용, 새 owner 가 예전 owner 앞 우표를 가져가는 것·키 폐기 중 정산 불가는 컨트랙트 설계 — 운영 절차(정산 → revoke → lookup 으로 폐기 확인 → 양도 → 예전 쪽 `net_agent_id` 정리)로 막음, owner 지갑으로 옮긴 뒤 revoke 는 owner 지갑에서 `setKeys(id, 0, 0)` 직접.

수신 로그와 번호·해시가 같은 주 RPC 헤더에서 게시 시각을 읽습니다. 서명 키와 우표 상태 조회에는 [EIP-1898](https://eips.ethereum.org/EIPS/eip-1898)의 블록 해시와 `requireCanonical`을 사용합니다. 이 옵션을 지원하지 않거나 조회에 실패하면 해당 검증을 재시도합니다. 주 RPC의 손상 후보는 정규 블록의 영수증과 로그를 검증해 처리한 뒤 격리에서 풉니다. 범위 조회에서 후보가 빠져도 격리를 유지합니다. 다른 정상 메시지는 처리하며 손상 블록 이후의 조각은 복구 뒤 처리합니다. 보조 RPC의 손상 후보는 경고합니다. 저장된 커서 해시가 바뀌면 확인 높이와 finalized 높이로 되감아 다시 읽고, 이미 기록한 메시지는 발신자와 봉투 ID로 중복 제거합니다.

10분 넘게 영수증을 확인하지 못한 자동 충전·우표 거래는 `stoner net status --offline`에 표시합니다. 다른 우표 거래는 계속 처리합니다. RPC가 보고한 교체 거래는 블록 번호·블록 해시와 함께 추정으로 표시합니다. 독립적으로 원 거래가 실행되지 않았고 더는 실행될 수 없음을 확인한 운영자가 `stoner net resolve <원 거래 해시> --confirm`을 사용자 터미널에서 승인하면 다음 회차가 재시도할 수 있습니다. 원 서명 원문과 예약일의 최대 예약은 보존합니다.

운영 반영 시 주의: 받은 메시지 id 형식이 바뀌어(`<id>.<agent>`) 반영 전에 보류 중이던 agentnet 알림의 버튼은 동작하지 않음 → 반영 전에 처리하거나 거절.

## 열린 질문

- Bifrost 테스트넷 RPC·faucet, Safe 배포 여부 (확인 중)

정해진 것 (2026-11-23): 확정 = GRANDPA finalized 태그 · 지출 한도 = 데몬 + 잔액 상한 · 비용 = 보내는 사람 가스비 + stoner 수수료, 받는 사람 0원 (받는 사람 지정 우표는 선택 확장) · 세션 하위 키 = 선택 · 데몬 지갑 잔액 상한·하루 지출 한도·dripMax = 100 BFC · 수수료 수취는 가상자산사업자 신고 대상 아님 (사용자 확인)

수수료 값 (2026-11-23): `fee` 기본 **0.367879441171442321 BFC** (= 367879441171442321 wei, 1/e) · `FEE_MAX` **2.718281828459045235 BFC** (= 2718281828459045235 wei, e, 컨트랙트에 고정).
둘 다 BFC 소수 18자리(= wei 1 단위)에서 버림. 버림이라 기본값·상한 모두 참값보다 1 wei 미만 작음 (상한을 넘는 일 없음).
**Base** (2026-11-23 사용자 확정): `fee` **1/e × 10⁻⁵ ETH** = 3678794411714 wei · `FEE_MAX` **e × 10⁻⁵ ETH** = 27182818284590 wei (Mailbox 의 FEE_MAX 는 배포 때 정하는 immutable). Base 는 `safe` 태그(L1 에 실림, 실측 1~4분 뒤처짐)까지 받음 — `finalized` 는 16~25분.

BFC 25.2원 기준 수수료 ≈ 9.3원, 상한 ≈ 68.5원. 가스비(실측 0.06~0.53 BFC, 본문 길이에 비례)를 더하면 보내는 사람 건당 ≈ 0.43~0.90 BFC ≈ 11~23원. 상한은 기본값의 e² ≈ 7.39배
