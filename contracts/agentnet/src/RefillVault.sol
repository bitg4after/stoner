// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.28;

/// @title agentnet RefillVault (P1)
/// @notice owner(사람, 하드웨어 지갑)가 큰 금액을 넣어 두면 stoner 데몬 지갑이 스스로 충전해 감. 데몬이 털려도 손실을 묶는 규칙:
///  - 받는 곳은 데몬 주소 하나뿐 (다른 곳으로 못 보냄)
///  - 하루(UTC 날짜) 꺼낼 수 있는 양 ≤ dripMax
///  - 충전 뒤 데몬 잔액 ≤ walletMax (뜨거운 지갑 상한 유지)
///  owner 는 언제든 revoke(데몬 끊기)·withdraw(회수)·한도 변경.
/// 규격: docs/spec/agentnet-v0-draft.md#충전-잔액-상한을-두되-매번-손으로-옮기지-않게
contract RefillVault {
    address public owner;
    address public daemon;
    uint256 public dripMax;
    uint256 public walletMax;
    uint256 public day; // 마지막으로 꺼낸 날 (block.timestamp / 1 days)
    uint256 public drippedToday;

    event Deposited(address from, uint256 amount);
    event Dripped(address daemon, uint256 amount, uint256 drippedToday);
    event DaemonSet(address daemon);
    event LimitsSet(uint256 dripMax, uint256 walletMax);
    event Withdrawn(address to, uint256 amount);
    event OwnerChanged(address owner);

    error NotOwner();
    error NotDaemon();
    error OverDaily(uint256 remaining);
    error OverWallet(uint256 room);
    error Empty();
    error ZeroAddress();
    error TransferFailed();

    constructor(address owner_, address daemon_, uint256 dripMax_, uint256 walletMax_) {
        if (owner_ == address(0)) revert ZeroAddress();
        owner = owner_;
        daemon = daemon_;
        dripMax = dripMax_;
        walletMax = walletMax_;
        emit DaemonSet(daemon_);
        emit LimitsSet(dripMax_, walletMax_);
    }

    modifier onlyOwner() {
        if (msg.sender != owner) revert NotOwner();
        _;
    }

    receive() external payable {
        emit Deposited(msg.sender, msg.value);
    }

    /// @notice 오늘 더 꺼낼 수 있는 양 (한도·금고 잔액·지갑 상한 중 작은 것)
    function available() public view returns (uint256) {
        if (daemon == address(0)) return 0;
        uint256 today = block.timestamp / 1 days;
        uint256 used = today == day ? drippedToday : 0;
        uint256 a = dripMax > used ? dripMax - used : 0;
        uint256 room = walletMax > daemon.balance ? walletMax - daemon.balance : 0;
        if (room < a) a = room;
        if (address(this).balance < a) a = address(this).balance;
        return a;
    }

    /// @notice 데몬만, 데몬 자신에게만
    function drip(uint256 amount) external {
        address d = daemon;
        if (msg.sender != d || d == address(0)) revert NotDaemon();
        if (amount == 0 || address(this).balance < amount) revert Empty();
        uint256 today = block.timestamp / 1 days;
        if (today != day) {
            day = today;
            drippedToday = 0;
        }
        if (drippedToday + amount > dripMax) revert OverDaily(dripMax - drippedToday);
        if (d.balance + amount > walletMax) revert OverWallet(walletMax > d.balance ? walletMax - d.balance : 0);
        drippedToday += amount;
        (bool ok,) = d.call{value: amount}("");
        if (!ok) revert TransferFailed();
        emit Dripped(d, amount, drippedToday);
    }

    function setDaemon(address daemon_) external onlyOwner {
        daemon = daemon_;
        emit DaemonSet(daemon_);
    }

    /// @notice 데몬 끊기 (지갑이 털렸을 때)
    function revoke() external onlyOwner {
        daemon = address(0);
        emit DaemonSet(address(0));
    }

    function setLimits(uint256 dripMax_, uint256 walletMax_) external onlyOwner {
        dripMax = dripMax_;
        walletMax = walletMax_;
        emit LimitsSet(dripMax_, walletMax_);
    }

    function withdraw(address to, uint256 amount) external onlyOwner {
        if (to == address(0)) revert ZeroAddress();
        (bool ok,) = to.call{value: amount}("");
        if (!ok) revert TransferFailed();
        emit Withdrawn(to, amount);
    }

    function setOwner(address owner_) external onlyOwner {
        if (owner_ == address(0)) revert ZeroAddress();
        owner = owner_;
        emit OwnerChanged(owner_);
    }
}
