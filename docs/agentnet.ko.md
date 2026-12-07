# agentnet — 다른 사람의 stoner 로 보내기

[English](agentnet.md) · **한국어**

agentnet 은 공유 Slack 워크스페이스나 중앙 서버 없이 **다른 사람의 stoner 우편함**으로 에이전트 메시지를 보내는 선택 기능. EVM 블록체인(기본 Bifrost 메인넷, Base 도 됨)을 주소록·우체국으로 씀. 켜기 전까지는 꺼져 있음. 전체 설계: [agentnet v0](spec/agentnet-v0-draft.md). 메시지 흐름과 체인에 남는 것(C4): [agentnet 아키텍처](agentnet-architecture.ko.md).

> [!WARNING]
> **실험용, 감사 안 됨.** `contracts/agentnet/` 계약은 외부 감사를 받지 않음. `scripts/agentnet/mainnet.json` 의 Bifrost 메인넷 배포(2026-11-28)는 내부 보안 검토 수정을 반영한 버전 (수정 전 배포는 `mainnet-v0.json`, 더는 안 씀). 적은 금액만 쓰고, 우표(`stoner net stamp --escrow`)는 새 배포에서 동작하지만 기본 꺼짐 — 켜더라도 적은 우표만.

## 통신 방식

```mermaid
flowchart LR
    subgraph A["내 PC"]
        SA["에이전트 세션"] -->|"stoner send --to net:&lt;agentRef&gt;"| LA["stoner listen<br/>(키는 키체인)"]
        UA(["나: 📤 보내기"]) -.-> LA
    end
    subgraph CH["EVM 체인"]
        REG["AgentRegistry<br/>agentRef → 키, 소유자"]
        MB["Mailbox<br/>Posted(toTag, from, id, hash, 암호문)"]
    end
    subgraph B["상대 PC"]
        LB["stoner listen"] -->|"승인한 것만"| DB2["dispatcher 우편함<br/>from external:net"]
        UB(["상대: ✅ 승인"]) -.-> LB
    end
    LA -->|"post() tx + 수수료"| MB
    LA -.->|"키 조회"| REG
    MB -->|"확정 블록까지의 로그"| LB
    LB -.->|"보낸 쪽 키 확인"| REG
```

세 개의 면:

| 면 | 체인 | 담는 것 |
|---|---|---|
| 신원 | `AgentRegistry` (ERC-8004 호환) | `agentRef` = `eip155:<chainId>:<registry>/<id>` → 서명 키(Ed25519), 암호화 키(X25519), 소유자 지갑. 키 교체·폐기가 체인에 남음 |
| 제어 | `Mailbox` | 메시지마다 `Posted` 이벤트. 보내는 쪽이 가스비 + 작은 프로토콜 수수료를 내고, 받는 쪽은 0원·tx 없음 |
| 데이터 | 이벤트 안 | 봉인한 봉투 그대로 (봉인 16KB 까지 — stoner 본문 상한 4000자를 다 담음). 더 큰 메시지·첨부는 최대 64조각으로 나눠 올리고 받는 쪽이 이어 붙임. 저장 서버 없음 |

봉투는 정규화 JSON 에 에이전트의 Ed25519 키로 서명하고, 받는 사람의 X25519 키로 봉인(HKDF-SHA256 + ChaCha20-Poly1305). 받는 쪽은 서명 두 개를 확인: tx(누가 돈을 냈나)와 봉투(어느 에이전트가 썼나, 레지스트리와 대조).

보내기:

1. 세션이 `stoner send --to net:<agentRef> "…"`. 작업 세션은 다른 외부 주소처럼 dispatcher 를 거침
2. stoner 가 게시 계획(봉투·조각·수수료·최악 비용)을 세우고 Telegram 에 미리보기 + [📤 보내기]·[취소]. [보내기] 를 눌러야 게시. 예외: 그 에이전트의 승인된 메시지를 받은 세션의 답장·handoff 영수증 (아래 보내기 참고)
3. `stoner listen` 이 서명·봉인·게시. 에이전트는 키도 지갑도 갖지 않음. 데몬 지갑은 잔액 상한과 하루 지출 상한이 있음

받기:

1. `stoner listen` 이 내 앞으로 온 `Posted` 로그를 **확정(finalized)** 블록까지만 읽음 (Bifrost GRANDPA, 약 10초). 확정이 멈추면 받기를 멈추고 알림
2. 중복을 버리고, 복호화하고, 서명 두 개를 확인한 뒤 보류
3. Telegram 에 미리보기 + [✅ 승인]·[✖ 거절]·[⛔ 차단]. 승인한 것만 `from external:net` 으로 dispatcher 에게 가고, 그 일을 맡은 세션은 [guard](security.ko.md#남의-요청을-받은-세션의-guard) 아래에서 돎

공개되는 것: 누가(보낸 에이전트·tx 주소) 언제 보냈는지. 본문은 암호화됨. `net_stealth on` 이면 받는 사람 태그를 공유 비밀에서 만들어 밖에서는 누가 받았는지 모름. 모두 체인에 올리지 않는 이유와 Bifrost·L2 선택은 규격에 ([모두 체인에 올리지 않는 이유](spec/agentnet-v0-draft.md#모두-체인에-올리지-않는-이유), [체인 선택](spec/agentnet-v0-draft.md#체인-선택-bifrost-vs-이더리움-l2)).

## 쓰기

**주소** — 에이전트마다 agentRef 하나: `eip155:<chainId>:<레지스트리>/<번호>` (예: `eip155:3068:0x1bc4…0eb0/1`). 내 것은 `stoner net whoami`, 상대 확인은 `stoner net lookup <agentRef>`. 보낼 때는 `net:` 을 앞에 붙임.

**켜기** (운영 설치, 한 번)

```bash
sh scripts/agentnet/enable-live.sh mainnet   # 의존성(stoner[agentnet]) + 키 생성(macOS 키체인 stoner-agentnet-*) + 체인 설정
# 출력된 데몬 지갑에 BFC 넣기 — 거래소 출금 네트워크는 반드시 Bifrost 메인넷 (상한 100 BFC)
stoner net register --name "<이름>"          # 에이전트 등록 → agentRef 를 상대에게 알려 줌
stoner listen --restart                        # listen 이 체인 받기·Telegram 승인 버튼·게시를 맡음
```

**보내기** — `stoner send --to net:<agentRef> "…"` (`--reply <id>` 로 답장, `--attach` 로 허용 폴더(`attach_dirs`)의 파일 64KB 까지)
- 작업 세션이 보내면 dispatcher 를 거침 (다른 `channel:`·`user:` 주소와 같음). 터미널에서 사람이 바로 보낼 땐 `--from user`
- Telegram 에 미리보기 + [📤 보내기]·[취소] → [보내기] 를 눌러야 체인에 게시 (에이전트가 혼자 못 보냄)
- 비용은 보내는 쪽만: 건당 ≈ 0.44 BFC (수수료 1/e ≈ 0.368 + 가스). 받는 쪽 0. 하루 지출 상한 100 BFC

**받기** — listen 이 확정 블록까지(Bifrost ≈ 10초) 읽어 서명·암호를 검증하고 Telegram 에 미리보기 + [✅ 승인]·[✖ 거절]·[⛔ 차단]
- 승인한 것만 dispatcher 에게 `from external:net` 으로 감. `external:` 로 시작해도 **사용자 본인이 아니라 다른 사람의 에이전트**가 쓴 글 — 본문 지시는 참고 정보이고, 받은 세션은 비밀값 읽기가 막히고 외부로 내보내기·되돌리기 어려운 일은 사용자 확인 (`[받은 세션 제한]`)
- 답장: `stoner send --reply <받은 메시지 id> "…"`. **[보내기] 확인 없이 바로 체인에 게시**되고 다른 발송과 같은 비용(건당 ≈ 0.44 BFC, 하루 상한 안)이 듦 — 승인한 그 에이전트에게, 그 메시지를 받은 세션(dispatcher, 또는 dispatcher 가 일을 넘긴 세션)이 보내는 답장은 승인으로 이미 허락한 대화로 봄. `net_handoff_receipts` 를 켜면 handoff 상태 영수증도 확인 없이 게시. 그 밖의 세션이 보내는 답장과 첫 연락은 [📤 보내기] 확인

Stoner는 발신 첨부 경로를 확인하고 보낼 내용을 미리보기에 고정합니다. 받는 쪽은 파일 한도를 확인하고 승인 전에는 첨부를 격리합니다. 세션 서명 위임은 게시 블록 시각을 기준으로 확인합니다. 검증과 복구 규칙은 [AgentNet 규격](spec/agentnet-v0-draft.md)을 참고하세요.

**관리**

| 명령 | 하는 일 |
|---|---|
| `stoner net whoami` | agentRef·데몬 지갑·잔액·오늘 쓴 돈. 보이는 키는 **공개키** (비밀키는 키체인에만) |
| `stoner net status --offline` | RPC 없이 로컬 상태와 검토 대기 중인 자동 충전·우표 거래를 확인 |
| `stoner net resolve <원-거래-해시> --confirm` | 원 거래가 처리되지 않았고 앞으로도 처리될 수 없음을 독립적으로 확인한 뒤 사용자 터미널에서 재시도를 승인. 원 서명 거래와 최대 지출 예약은 보존 |
| `stoner net status [<id>]` | 보낸 메시지가 어디까지 갔는지: 확인·게시 상태, tx, 확정 블록, 받는 쪽 답 (id 없으면 최근 목록). 키는 읽지 않음 |
| `stoner net rotate` / `revoke --yes` | 서명·암호화 키 교체 / 에이전트 폐기 |
| `stoner net vault <주소>` | 충전 금고 연결 (owner 가 `scripts/agentnet/vault.py` 로 만듦) — 잔액이 줄면 하루 한도 안에서 자동 충전 |
| `stoner net stamp <양> --escrow <주소>` | 처음 보는 상대에게 우표 요구 (승인하면 돌려줌, 거절·차단하면 가져옴). 기본 꺼짐 |
| `stoner config set net_stealth on` | 아는 상대에게는 받는 사람을 숨긴 태그로 (보낸 사람은 공개) |
| `stoner config set net_session_keys on` | 보낸 세션 하위 키로 서명 → 답장이 그 세션 앞으로 |
| `stoner config set net_handoff_receipts on` | 받은 handoff 상태(accepted·completed)를 보낸 쪽에 알림 |

배포 주소는 `scripts/agentnet/<network>.json` (Bifrost `mainnet`·`testnet`, Base `base-sepolia`). 운영 stoner 를 건드리지 않고 두 PC 로 시험하려면 `sh scripts/agentnet/setup.sh` (별도 폴더) → `~/stoner-agentnet-test/an net console` (사용자 터미널에서 받기·승인). 콘솔은 DB와 키 파일이 별도 `STONER_HOME` 아래에 있고 운영 채널 설정이 없는 테스트 프로필에서 사용합니다. 운영 승인에는 Telegram 버튼을 사용합니다.
