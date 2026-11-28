// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.28;

import {Test} from "forge-std/Test.sol";
import {AgentRegistry} from "../src/AgentRegistry.sol";
import {StampEscrow} from "../src/StampEscrow.sol";
import {IAgentRegistry} from "../src/Mailbox.sol";

contract Rejector {
    receive() external payable {
        revert("no");
    }

    function dep(StampEscrow e, bytes32 id, uint256 to) external payable {
        e.deposit{value: msg.value}(id, to);
    }
}

contract StampEscrowTest is Test {
    AgentRegistry reg;
    StampEscrow esc;
    address bob = makeAddr("bob"); // 받는 사람 owner
    address bobDaemon = makeAddr("bobDaemon");
    address spammer = makeAddr("spammer");
    uint256 bobId;

    function setUp() public {
        reg = new AgentRegistry();
        esc = new StampEscrow(IAgentRegistry(address(reg)));
        vm.prank(bob);
        bobId = reg.register("", bytes32("s"), bytes32("e"), bobDaemon);
        vm.deal(spammer, 10 ether);
        vm.prank(bobDaemon);
        esc.setStamp(bobId, 1 ether);
    }

    function test_only_recipient_sets_stamp() public {
        vm.prank(spammer);
        vm.expectRevert(StampEscrow.NotRecipient.selector);
        esc.setStamp(bobId, 0);
    }

    function test_deposit_needs_stamp() public {
        vm.prank(spammer);
        vm.expectRevert(abi.encodeWithSelector(StampEscrow.StampTooLow.selector, 1 ether));
        esc.deposit{value: 0.5 ether}(bytes32("m"), bobId);
    }

    function test_refund_and_claim() public {
        vm.startPrank(spammer);
        esc.deposit{value: 1 ether}(bytes32("good"), bobId);
        esc.deposit{value: 1 ether}(bytes32("spam"), bobId);
        vm.expectRevert(StampEscrow.Exists.selector);
        esc.deposit{value: 1 ether}(bytes32("good"), bobId);
        bytes32[] memory ids = new bytes32[](1);
        ids[0] = bytes32("spam");
        vm.expectRevert(StampEscrow.NotRecipient.selector); // 보낸 사람은 되찾을 수 없음
        esc.refund(ids);
        vm.stopPrank();

        bytes32[] memory good = new bytes32[](1);
        good[0] = bytes32("good");
        vm.prank(bobDaemon);
        esc.refund(good);
        assertEq(spammer.balance, 9 ether);
        vm.prank(bobDaemon);
        esc.claim(ids);
        assertEq(bobDaemon.balance, 1 ether);
        vm.prank(bobDaemon);
        vm.expectRevert(StampEscrow.Missing.selector);
        esc.claim(ids);
    }

    function test_no_deposit_to_unstamped_agent() public {
        vm.prank(spammer);
        vm.expectRevert(StampEscrow.NotStamped.selector);
        esc.deposit{value: 1 ether}(bytes32("x"), 999);
    }

    function test_batch_refund_isolates_failed_payout() public {
        Rejector r = new Rejector();
        vm.deal(address(r), 0);
        vm.deal(address(this), 5 ether);
        r.dep{value: 1 ether}(esc, bytes32("bad"), bobId);
        vm.prank(spammer);
        esc.deposit{value: 1 ether}(bytes32("ok"), bobId);
        bytes32[] memory ids = new bytes32[](2);
        ids[0] = bytes32("bad");
        ids[1] = bytes32("ok");
        vm.prank(bobDaemon);
        esc.refund(ids); // 'bad' 지급 실패해도 'ok' 는 돌려줌
        assertEq(spammer.balance, 10 ether);
        (address s,,,) = esc.deposits(bytes32("bad"));
        assertEq(s, address(r)); // 실패한 건은 그대로 남음
    }

    function test_sender_reclaims_after_30_days() public {
        vm.prank(spammer);
        esc.deposit{value: 1 ether}(bytes32("m"), bobId);
        vm.prank(spammer);
        vm.expectRevert(StampEscrow.TooEarly.selector);
        esc.reclaim(bytes32("m"));
        vm.warp(block.timestamp + 30 days);
        vm.prank(bobDaemon);
        vm.expectRevert(StampEscrow.NotRecipient.selector);
        esc.reclaim(bytes32("m"));
        vm.prank(spammer);
        esc.reclaim(bytes32("m"));
        assertEq(spammer.balance, 10 ether);
    }
}
