// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.28;

interface IAgentRegistry {
    function canPost(uint256 agentId, address who) external view returns (bool);
}

/// @title agentnet Mailbox (P0)
/// @notice 다른 사람의 stoner 우편함으로 가는 첫 연락·영수증을 이벤트로 게시. 보내는 사람만 수수료를 내고 받는 사람은 tx 가 없다.
/// 컨트랙트는 남의 돈을 맡아 두지 않는다 (쌓인 수수료는 누구나 treasury 로 내보낼 수 있음).
/// 규격: docs/spec/agentnet-v0-draft.md
contract Mailbox {
    /// @notice 수수료 상한 (배포 때 정하고 바꿀 수 없음). Bifrost: e BFC = 2718281828459045235,
    /// Base: e × 10⁻⁵ ETH = 27182818284590 (둘 다 소수 18자리 버림)
    uint256 public immutable FEE_MAX;
    /// @notice 수수료 변경 예고 기간
    uint256 public constant FEE_DELAY = 7 days;
    /// @notice 이벤트에 그대로 싣는 암호문 상한 (넘으면 체인 밖 저장소 + ptr)
    uint256 public constant INLINE_MAX = 16384;

    IAgentRegistry public immutable registry;
    address public admin;
    address public treasury;

    uint256 private _fee;
    uint256 public pendingFee;
    uint256 public pendingAt; // 0 이면 예고 없음

    event Posted(
        bytes32 indexed toTag,
        uint256 indexed fromAgent,
        bytes32 indexed id,
        bytes32 bodyHash,
        bytes inlineCiphertext,
        string ptr
    );
    event FeeScheduled(uint256 newFee, uint256 effectiveAt);
    event FeeCanceled();
    event AdminChanged(address admin);
    event TreasuryChanged(address treasury);
    event Withdrawn(address to, uint256 amount);

    error NotAdmin();
    error NotOperator();
    error WrongFee(uint256 expected);
    error FeeTooHigh();
    error InlineTooLarge();
    error ZeroAddress();
    error TransferFailed();

    constructor(IAgentRegistry registry_, address admin_, address treasury_, uint256 fee_, uint256 feeMax_) {
        if (address(registry_) == address(0) || admin_ == address(0) || treasury_ == address(0)) revert ZeroAddress();
        if (fee_ > feeMax_) revert FeeTooHigh();
        FEE_MAX = feeMax_;
        registry = registry_;
        admin = admin_;
        treasury = treasury_;
        _fee = fee_;
    }

    modifier onlyAdmin() {
        if (msg.sender != admin) revert NotAdmin();
        _;
    }

    /// @notice 지금 적용되는 수수료 (예고된 변경이 시각을 지났으면 새 값)
    function fee() public view returns (uint256) {
        return (pendingAt != 0 && block.timestamp >= pendingAt) ? pendingFee : _fee;
    }

    /// @param toTag 받는 사람 태그. v0: keccak256(abi.encode(chainid, registry, agentId))
    /// @param fromAgent 보내는 에이전트. msg.sender 가 그 owner 또는 operator 여야 함
    /// @param id 봉투 id (받는 쪽 중복 제거용)
    /// @param bodyHash 암호문(인라인 또는 ptr 이 가리키는 것)의 keccak256
    function post(
        bytes32 toTag,
        uint256 fromAgent,
        bytes32 id,
        bytes32 bodyHash,
        bytes calldata inlineCiphertext,
        string calldata ptr
    ) external payable {
        if (!registry.canPost(fromAgent, msg.sender)) revert NotOperator();
        uint256 f = fee();
        if (msg.value != f) revert WrongFee(f);
        if (inlineCiphertext.length > INLINE_MAX) revert InlineTooLarge();
        _settleFee();
        emit Posted(toTag, fromAgent, id, bodyHash, inlineCiphertext, ptr);
    }

    /// @notice 수수료 변경 예고. FEE_DELAY 뒤부터 적용. 다시 부르면 이전 예고를 덮음
    function scheduleFee(uint256 newFee) external onlyAdmin {
        if (newFee > FEE_MAX) revert FeeTooHigh();
        _settleFee();
        pendingFee = newFee;
        pendingAt = block.timestamp + FEE_DELAY;
        emit FeeScheduled(newFee, pendingAt);
    }

    function cancelFee() external onlyAdmin {
        _settleFee();
        if (pendingAt != 0) {
            pendingAt = 0;
            pendingFee = 0;
            emit FeeCanceled();
        }
    }

    function setAdmin(address admin_) external onlyAdmin {
        if (admin_ == address(0)) revert ZeroAddress();
        admin = admin_;
        emit AdminChanged(admin_);
    }

    function setTreasury(address treasury_) external onlyAdmin {
        if (treasury_ == address(0)) revert ZeroAddress();
        treasury = treasury_;
        emit TreasuryChanged(treasury_);
    }

    /// @notice 쌓인 수수료를 treasury 로. 누구나 부를 수 있음 (받는 곳이 고정이라)
    function withdraw() external {
        uint256 amount = address(this).balance;
        address to = treasury;
        (bool ok,) = to.call{value: amount}("");
        if (!ok) revert TransferFailed();
        emit Withdrawn(to, amount);
    }

    /// @dev 시각이 지난 예고를 확정값으로 옮김
    function _settleFee() private {
        if (pendingAt != 0 && block.timestamp >= pendingAt) {
            _fee = pendingFee;
            pendingAt = 0;
            pendingFee = 0;
        }
    }
}
