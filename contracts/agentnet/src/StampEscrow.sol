// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.28;

import {IAgentRegistry} from "./Mailbox.sol";

/// @title agentnet StampEscrow (P3 선택 확장, 기본 꺼짐)
/// @notice 연락이 많이 오는 에이전트가 모르는 상대의 첫 연락에 '우표'를 요구. 보낸 사람이 맡기고, 받는 사람이
///  [승인] → refund(돌려줌) / [거절]·[차단] → claim(가져감). 만료 뒤엔 받는 사람만 claim (보낸 사람이 되찾으면 스팸 억제가 사라짐).
///  Mailbox 수수료와는 별개 — 받는 사람이 stamp 를 0 으로 두면 이 컨트랙트는 안 쓰임.
contract StampEscrow {
    struct Deposit {
        address sender;
        uint96 amount;
        uint256 toAgent;
        uint64 at;
    }

    uint256 public constant EXPIRY = 7 days;
    /// @notice 받는 사람이 이만큼 정산하지 않으면 보낸 사람이 되찾을 수 있음 (받는 쪽 키를 잃는 등으로 영영 묶이지 않게)
    uint256 public constant RECLAIM_AFTER = 30 days;
    /// @notice 지급 한 건에 넘기는 가스 (EOA·평범한 지갑 컨트랙트 수신에 충분)
    uint256 public constant PAY_GAS = 50_000;
    IAgentRegistry public immutable registry; // canPost(agentId, who) = 그 에이전트의 owner·operator
    mapping(uint256 => uint256) public stampOf; // 받는 에이전트 → 요구 우표
    mapping(bytes32 => Deposit) public deposits; // 봉투 id → 맡긴 우표

    event StampSet(uint256 indexed agentId, uint256 amount);
    event Deposited(bytes32 indexed msgId, uint256 indexed toAgent, address sender, uint256 amount);
    event Refunded(bytes32 indexed msgId, address to, uint256 amount);
    event Claimed(bytes32 indexed msgId, address to, uint256 amount);
    event Reclaimed(bytes32 indexed msgId, address to, uint256 amount);
    event PayoutFailed(bytes32 indexed msgId, address to, uint256 amount);

    error NotRecipient();
    error StampTooLow(uint256 required);
    error Exists();
    error Missing();
    error TransferFailed();
    error NotStamped();
    error TooEarly();

    constructor(IAgentRegistry registry_) {
        registry = registry_;
    }

    function setStamp(uint256 agentId, uint256 amount) external {
        if (!registry.canPost(agentId, msg.sender)) revert NotRecipient();
        stampOf[agentId] = amount;
        emit StampSet(agentId, amount);
    }

    function deposit(bytes32 msgId, uint256 toAgent) external payable {
        uint256 need = stampOf[toAgent];
        if (need == 0) revert NotStamped(); // 우표를 걸지 않은(=정산할 수 없을 수 있는) 상대에게는 맡기지 못함
        if (msg.value < need) revert StampTooLow(need);
        if (deposits[msgId].sender != address(0)) revert Exists();
        deposits[msgId] = Deposit(msg.sender, uint96(msg.value), toAgent, uint64(block.timestamp));
        emit Deposited(msgId, toAgent, msg.sender, msg.value);
    }

    /// @notice 받는 사람이 반가운 연락이라 돌려줌. 한 건의 지급이 실패해도·이미 정산된 id 가 섞여도 나머지는 진행
    /// (한 건만 줄 때는 없거나 권한이 없으면 되돌림 — 클라이언트가 이유를 알게)
    function refund(bytes32[] calldata ids) external {
        for (uint256 i = 0; i < ids.length; i++) {
            (bool ok, Deposit memory d) = _take(ids[i], ids.length == 1);
            if (ok && _pay(ids[i], d, d.sender)) emit Refunded(ids[i], d.sender, d.amount);
        }
    }

    /// @notice 받는 사람이 가져감 (거절·차단·무시). 받는 곳 = 부른 사람 (그 에이전트의 owner·operator)
    function claim(bytes32[] calldata ids) external {
        for (uint256 i = 0; i < ids.length; i++) {
            (bool ok, Deposit memory d) = _take(ids[i], ids.length == 1);
            if (ok && _pay(ids[i], d, msg.sender)) emit Claimed(ids[i], msg.sender, d.amount);
        }
    }

    /// @notice 보낸 사람이 되찾음 — 받는 쪽이 RECLAIM_AFTER 동안 정산하지 않았을 때만
    function reclaim(bytes32 id) external {
        Deposit memory d = deposits[id];
        if (d.sender == address(0)) revert Missing();
        if (d.sender != msg.sender) revert NotRecipient();
        if (block.timestamp < d.at + RECLAIM_AFTER) revert TooEarly();
        delete deposits[id];
        if (!_pay(id, d, d.sender)) revert TransferFailed();
        emit Reclaimed(id, d.sender, d.amount);
    }

    function _take(bytes32 id, bool strict) private returns (bool, Deposit memory d) {
        d = deposits[id];
        if (d.sender == address(0)) {
            if (strict) revert Missing();
            return (false, d);
        }
        if (!registry.canPost(d.toAgent, msg.sender)) {
            if (strict) revert NotRecipient();
            return (false, d);
        }
        delete deposits[id];
        return (true, d);
    }

    /// @dev 지운 뒤 보냄. 실패하면 맡긴 상태로 되돌리고 false (일괄 처리 전체를 되돌리지 않음)
    function _pay(bytes32 id, Deposit memory d, address to) private returns (bool ok) {
        (ok,) = to.call{value: d.amount, gas: PAY_GAS}(""); // 받는 쪽이 가스를 다 태워 일괄 처리를 막지 못하게
        if (!ok) {
            deposits[id] = d;
            emit PayoutFailed(id, to, d.amount);
        }
    }
}
