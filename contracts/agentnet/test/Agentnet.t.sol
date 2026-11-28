// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.28;

import {Test} from "forge-std/Test.sol";
import {AgentRegistry} from "../src/AgentRegistry.sol";
import {Mailbox, IAgentRegistry} from "../src/Mailbox.sol";

contract RejectEth {
    receive() external payable {
        revert("no");
    }
}

contract Receiver {
    AgentRegistry reg;
    bool public sawKeys;
    address public sawOperator;

    constructor(AgentRegistry r) {
        reg = r;
    }

    function go() external returns (uint256) {
        return reg.register("u", bytes32("s"), bytes32("e"), address(0xBEEF));
    }

    function onERC721Received(address, address, uint256 id, bytes calldata) external returns (bytes4) {
        (bytes32 s,) = reg.keysOf(id);
        sawKeys = s != bytes32(0);
        sawOperator = reg.operatorOf(id);
        return this.onERC721Received.selector;
    }
}

contract AgentnetTest is Test {
    uint256 constant FEE = 367879441171442321; // 1/e BFC
    uint256 constant FEE_MAX = 2718281828459045235; // e BFC

    AgentRegistry reg;
    Mailbox box;
    address admin = makeAddr("admin");
    address treasury = makeAddr("treasury");
    address alice = makeAddr("alice"); // owner
    address aliceDaemon = makeAddr("aliceDaemon"); // operator
    address bob = makeAddr("bob");
    uint256 aliceId;
    uint256 bobId;

    event Posted(
        bytes32 indexed toTag,
        uint256 indexed fromAgent,
        bytes32 indexed id,
        bytes32 bodyHash,
        bytes inlineCiphertext,
        string ptr
    );

    function setUp() public {
        reg = new AgentRegistry();
        box = new Mailbox(IAgentRegistry(address(reg)), admin, treasury, FEE, FEE_MAX);
        vm.prank(alice);
        aliceId = reg.register("https://alice.example/agent.json", bytes32("aSig"), bytes32("aEnc"), aliceDaemon);
        vm.prank(bob);
        bobId = reg.register("", bytes32("bSig"), bytes32("bEnc"), address(0));
        vm.deal(alice, 100 ether);
        vm.deal(aliceDaemon, 100 ether);
        vm.deal(bob, 100 ether);
    }

    function _tag(uint256 agentId) internal view returns (bytes32) {
        return keccak256(abi.encode(block.chainid, address(reg), agentId));
    }

    // ---------- registry ----------

    function test_register_assigns_sequential_ids_and_keys() public view {
        assertEq(aliceId, 1);
        assertEq(bobId, 2);
        assertEq(reg.ownerOf(aliceId), alice);
        (bytes32 s, bytes32 e) = reg.keysOf(aliceId);
        assertEq(s, bytes32("aSig"));
        assertEq(e, bytes32("aEnc"));
        assertEq(reg.operatorOf(aliceId), aliceDaemon);
        assertEq(reg.tokenURI(aliceId), "https://alice.example/agent.json");
    }

    function test_register_rejects_zero_keys() public {
        vm.expectRevert(AgentRegistry.ZeroKey.selector);
        reg.register("", bytes32(0), bytes32("e"), address(0));
    }

    function test_only_owner_changes_keys_and_operator() public {
        vm.prank(aliceDaemon);
        vm.expectRevert(AgentRegistry.NotOwner.selector);
        reg.setKeys(aliceId, bytes32("x"), bytes32("y"));
        vm.prank(aliceDaemon);
        vm.expectRevert(AgentRegistry.NotOwner.selector);
        reg.setOperator(aliceId, aliceDaemon);
    }

    function test_canPost_owner_and_operator_only() public view {
        assertTrue(reg.canPost(aliceId, alice));
        assertTrue(reg.canPost(aliceId, aliceDaemon));
        assertFalse(reg.canPost(aliceId, bob));
        assertFalse(reg.canPost(999, alice));
    }

    function test_revoked_keys_block_posting() public {
        vm.prank(alice);
        reg.setKeys(aliceId, bytes32(0), bytes32(0));
        assertFalse(reg.canPost(aliceId, aliceDaemon));
        assertFalse(reg.canPost(aliceId, alice));
    }

    function test_transfer_clears_operator_and_keys() public {
        vm.prank(alice);
        reg.transferFrom(alice, bob, aliceId);
        assertEq(reg.operatorOf(aliceId), address(0));
        (bytes32 sk, bytes32 ek) = reg.keysOf(aliceId);
        assertEq(sk, bytes32(0));
        assertEq(ek, bytes32(0)); // 예전 encKey 로 봉인되지 않음
        assertFalse(reg.canPost(aliceId, aliceDaemon));
        assertFalse(reg.canPost(aliceId, bob)); // 새 owner 도 키를 정하기 전엔 못 씀
        vm.prank(bob);
        reg.setKeys(aliceId, bytes32("bS"), bytes32("bE"));
        assertTrue(reg.canPost(aliceId, bob));
    }

    function test_state_ready_before_mint_callback() public {
        Receiver r = new Receiver(reg);
        uint256 id = r.go();
        assertTrue(r.sawKeys());
        assertEq(r.sawOperator(), address(0xBEEF));
        assertEq(reg.ownerOf(id), address(r));
    }

    // ---------- mailbox ----------

    function test_fee_max_set_per_chain() public {
        Mailbox base = new Mailbox(IAgentRegistry(address(reg)), admin, treasury, 3678794411714, 27182818284590);
        assertEq(base.FEE_MAX(), 27182818284590);
        vm.prank(admin);
        vm.expectRevert(Mailbox.FeeTooHigh.selector);
        base.scheduleFee(27182818284591);
    }

    function test_constants() public view {
        assertEq(box.FEE_MAX(), 2718281828459045235);
        assertEq(box.fee(), FEE);
    }

    function test_post_emits_and_collects_fee() public {
        bytes memory ct = hex"deadbeef";
        vm.expectEmit(address(box));
        emit Posted(_tag(bobId), aliceId, bytes32("id1"), keccak256(ct), ct, "");
        vm.prank(aliceDaemon);
        box.post{value: FEE}(_tag(bobId), aliceId, bytes32("id1"), keccak256(ct), ct, "");
        assertEq(address(box).balance, FEE);
    }

    function test_receiver_needs_no_balance() public {
        address poorBob = makeAddr("poorBob");
        vm.prank(poorBob);
        uint256 poorId = reg.register("", bytes32("s"), bytes32("e"), address(0));
        assertEq(poorBob.balance, 0);
        vm.prank(aliceDaemon);
        box.post{value: FEE}(_tag(poorId), aliceId, bytes32("id"), bytes32(0), hex"01", "");
        assertEq(poorBob.balance, 0);
    }

    function test_post_rejects_non_operator() public {
        vm.prank(bob);
        vm.expectRevert(Mailbox.NotOperator.selector);
        box.post{value: FEE}(_tag(bobId), aliceId, bytes32("id"), bytes32(0), "", "");
    }

    function test_post_rejects_wrong_fee() public {
        vm.startPrank(aliceDaemon);
        vm.expectRevert(abi.encodeWithSelector(Mailbox.WrongFee.selector, FEE));
        box.post{value: FEE - 1}(_tag(bobId), aliceId, bytes32("id"), bytes32(0), "", "");
        vm.expectRevert(abi.encodeWithSelector(Mailbox.WrongFee.selector, FEE));
        box.post{value: FEE + 1}(_tag(bobId), aliceId, bytes32("id"), bytes32(0), "", "");
        vm.stopPrank();
    }

    function test_post_rejects_oversized_inline() public {
        bytes memory big = new bytes(16385);
        vm.prank(aliceDaemon);
        vm.expectRevert(Mailbox.InlineTooLarge.selector);
        box.post{value: FEE}(_tag(bobId), aliceId, bytes32("id"), bytes32(0), big, "");
    }

    function test_fee_change_waits_7_days() public {
        vm.prank(admin);
        box.scheduleFee(1 ether);
        assertEq(box.fee(), FEE);
        vm.warp(block.timestamp + 7 days - 1);
        assertEq(box.fee(), FEE);
        vm.warp(block.timestamp + 1);
        assertEq(box.fee(), 1 ether);
        vm.prank(aliceDaemon);
        box.post{value: 1 ether}(_tag(bobId), aliceId, bytes32("id"), bytes32(0), "", "");
        assertEq(box.pendingAt(), 0);
        assertEq(box.fee(), 1 ether);
    }

    function test_fee_cannot_exceed_max() public {
        vm.prank(admin);
        vm.expectRevert(Mailbox.FeeTooHigh.selector);
        box.scheduleFee(2718281828459045236);
        vm.expectRevert(Mailbox.FeeTooHigh.selector);
        new Mailbox(IAgentRegistry(address(reg)), admin, treasury, 2718281828459045236, FEE_MAX);
    }

    function test_cancel_fee() public {
        vm.startPrank(admin);
        box.scheduleFee(2 ether);
        box.cancelFee();
        vm.stopPrank();
        vm.warp(block.timestamp + 8 days);
        assertEq(box.fee(), FEE);
    }

    function test_only_admin() public {
        vm.startPrank(bob);
        vm.expectRevert(Mailbox.NotAdmin.selector);
        box.scheduleFee(1);
        vm.expectRevert(Mailbox.NotAdmin.selector);
        box.setTreasury(bob);
        vm.expectRevert(Mailbox.NotAdmin.selector);
        box.setAdmin(bob);
        vm.stopPrank();
    }

    function test_withdraw_goes_to_treasury_only() public {
        vm.prank(aliceDaemon);
        box.post{value: FEE}(_tag(bobId), aliceId, bytes32("id"), bytes32(0), "", "");
        vm.prank(bob); // 아무나 불러도 treasury 로만 감
        box.withdraw();
        assertEq(treasury.balance, FEE);
        assertEq(address(box).balance, 0);
    }

    function test_withdraw_reverts_if_treasury_rejects() public {
        RejectEth r = new RejectEth();
        vm.prank(admin);
        box.setTreasury(address(r));
        vm.prank(aliceDaemon);
        box.post{value: FEE}(_tag(bobId), aliceId, bytes32("id"), bytes32(0), "", "");
        vm.expectRevert(Mailbox.TransferFailed.selector);
        box.withdraw();
        assertEq(address(box).balance, FEE);
    }

    function test_gas_post_2kb_inline() public {
        bytes memory ct = new bytes(2048);
        for (uint256 i = 0; i < ct.length; i++) ct[i] = bytes1(uint8(i % 251 + 1));
        vm.prank(aliceDaemon);
        uint256 g = gasleft();
        box.post{value: FEE}(_tag(bobId), aliceId, bytes32("id"), keccak256(ct), ct, "");
        emit log_named_uint("post 2KB execution gas (calldata/intrinsic not included)", g - gasleft());
    }
}
