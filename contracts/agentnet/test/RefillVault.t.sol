// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.28;

import {Test} from "forge-std/Test.sol";
import {RefillVault} from "../src/RefillVault.sol";

contract RefillVaultTest is Test {
    RefillVault v;
    address owner = makeAddr("owner");
    address daemon = makeAddr("daemon");
    address thief = makeAddr("thief");

    function setUp() public {
        vm.warp(1_800_000_000);
        v = new RefillVault(owner, daemon, 100 ether, 100 ether);
        vm.deal(owner, 1000 ether);
        vm.prank(owner);
        (bool ok,) = address(v).call{value: 500 ether}("");
        assertTrue(ok);
    }

    function test_daemon_drips_to_itself_within_limits() public {
        assertEq(v.available(), 100 ether);
        vm.prank(daemon);
        v.drip(60 ether);
        assertEq(daemon.balance, 60 ether);
        assertEq(v.available(), 40 ether); // 하루 한도 40, 지갑 여유 40
    }

    function test_only_daemon() public {
        vm.prank(thief);
        vm.expectRevert(RefillVault.NotDaemon.selector);
        v.drip(1 ether);
        vm.prank(owner);
        vm.expectRevert(RefillVault.NotDaemon.selector);
        v.drip(1 ether);
    }

    function test_daily_limit_resets_next_day() public {
        v = new RefillVault(owner, daemon, 30 ether, 100 ether);
        vm.deal(address(v), 500 ether);
        vm.startPrank(daemon);
        v.drip(30 ether);
        vm.expectRevert(abi.encodeWithSelector(RefillVault.OverDaily.selector, 0));
        v.drip(1);
        vm.warp(block.timestamp + 1 days);
        v.drip(30 ether);
        vm.stopPrank();
        assertEq(daemon.balance, 60 ether);
    }

    function test_wallet_cap() public {
        vm.deal(daemon, 90 ether);
        vm.prank(daemon);
        vm.expectRevert(abi.encodeWithSelector(RefillVault.OverWallet.selector, 10 ether));
        v.drip(20 ether);
        assertEq(v.available(), 10 ether);
    }

    function test_compromised_daemon_loses_at_most_one_day() public {
        // 털린 데몬이 매번 다 써 버려도 하루 dripMax 만큼만
        v = new RefillVault(owner, daemon, 10 ether, 100 ether);
        vm.deal(address(v), 500 ether);
        vm.startPrank(daemon);
        v.drip(10 ether);
        payable(thief).transfer(10 ether);
        vm.expectRevert(abi.encodeWithSelector(RefillVault.OverDaily.selector, 0));
        v.drip(10 ether);
        vm.stopPrank();
        vm.prank(owner);
        v.revoke();
        vm.warp(block.timestamp + 1 days);
        vm.prank(daemon);
        vm.expectRevert(RefillVault.NotDaemon.selector);
        v.drip(1 ether);
        assertEq(address(v).balance, 490 ether);
    }

    function test_owner_controls() public {
        vm.startPrank(thief);
        vm.expectRevert(RefillVault.NotOwner.selector);
        v.withdraw(thief, 1);
        vm.expectRevert(RefillVault.NotOwner.selector);
        v.setDaemon(thief);
        vm.expectRevert(RefillVault.NotOwner.selector);
        v.setLimits(1000 ether, 1000 ether);
        vm.stopPrank();
        vm.prank(owner);
        v.withdraw(owner, 500 ether);
        assertEq(address(v).balance, 0);
        assertEq(v.available(), 0);
    }
}
