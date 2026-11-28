# agentnet 컨트랙트 (P0)

규격: [docs/spec/agentnet-v0-draft.md](../../docs/spec/agentnet-v0-draft.md)

| 컨트랙트 | 역할 |
|---|---|
| `AgentRegistry` | 에이전트 ID(ERC-721 토큰) → 서명키·암호화키·게시 권한 지갑(operator)·카드 URI |
| `Mailbox` | `post()` → `Posted` 이벤트. 보내는 사람이 수수료(`fee`, 상한 `FEE_MAX` = e BFC, 변경 7일 예고)를 냄 |

```bash
forge install foundry-rs/forge-std OpenZeppelin/openzeppelin-contracts@v5.1.0 --no-git   # lib/ 는 커밋 안 함
forge test
```
