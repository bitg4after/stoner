// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.28;

import {Test} from "forge-std/Test.sol";
import {ERC721} from "@openzeppelin/contracts/token/ERC721/ERC721.sol";
import {Erc8004Adapter, IERC8004Identity} from "../src/Erc8004Adapter.sol";
import {Mailbox, IAgentRegistry} from "../src/Mailbox.sol";

/// @dev ERC-8004 IdentityRegistry v2 의 동작 중 어댑터가 기대는 부분만 흉내 (실제 레지스트리 상대 검증은 tests/test_agentnet.py 의 fork 테스트)
contract MockIdentity is ERC721 {
    uint256 public next = 1;
    mapping(uint256 => mapping(string => bytes)) internal meta;
    mapping(uint256 => address) internal wallet;

    constructor() ERC721("AgentIdentity", "AGENT") {}

    struct MetadataEntry {
        string metadataKey;
        bytes metadataValue;
    }

    function register(string memory, MetadataEntry[] memory md) external returns (uint256 id) {
        id = next++;
        _safeMint(msg.sender, id);
        wallet[id] = msg.sender;
        for (uint256 i = 0; i < md.length; i++) meta[id][md[i].metadataKey] = md[i].metadataValue;
    }

    function setMetadata(uint256 id, string memory k, bytes memory v) external {
        require(isAuthorizedOrOwner(msg.sender, id), "Not authorized");
        meta[id][k] = v;
    }

    function getMetadata(uint256 id, string memory k) external view returns (bytes memory) {
        return meta[id][k];
    }

    function isAuthorizedOrOwner(address spender, uint256 id) public view returns (bool) {
        address o = ownerOf(id);
        return spender == o || isApprovedForAll(o, spender) || getApproved(id) == spender;
    }

    function getAgentWallet(uint256 id) external view returns (address) {
        return wallet[id];
    }

    function setWallet(uint256 id, address w) external {
        wallet[id] = w;
    }
}

contract Erc8004AdapterTest is Test {
    MockIdentity idr;
    Erc8004Adapter adapter;
    Mailbox box;
    address alice = makeAddr("alice");
    address daemon = makeAddr("daemon");
    address stranger = makeAddr("stranger");
    uint256 id;

    function setUp() public {
        idr = new MockIdentity();
        adapter = new Erc8004Adapter(IERC8004Identity(address(idr)));
        box = new Mailbox(IAgentRegistry(address(adapter)), address(this), address(this), 3678794411714, 27182818284590);
        MockIdentity.MetadataEntry[] memory md = new MockIdentity.MetadataEntry[](2);
        md[0] = MockIdentity.MetadataEntry("agentnet.sigKey", abi.encodePacked(bytes32("sig")));
        md[1] = MockIdentity.MetadataEntry("agentnet.encKey", abi.encodePacked(bytes32("enc")));
        vm.prank(alice);
        id = idr.register("data:,", md);
        vm.deal(daemon, 1 ether);
        vm.deal(alice, 1 ether);
        vm.deal(stranger, 1 ether);
    }

    function test_keys_from_metadata() public view {
        (bytes32 s, bytes32 e) = adapter.keysOf(id);
        assertEq(s, bytes32("sig"));
        assertEq(e, bytes32("enc"));
    }

    function test_owner_operator_wallet_can_post() public {
        assertTrue(adapter.canPost(id, alice));
        assertFalse(adapter.canPost(id, daemon));
        vm.prank(alice);
        idr.setApprovalForAll(daemon, true);
        assertTrue(adapter.canPost(id, daemon));
        address w = makeAddr("wallet");
        idr.setWallet(id, w);
        assertTrue(adapter.canPost(id, w));
        assertFalse(adapter.canPost(id, stranger));
    }

    function test_missing_or_bad_keys_block() public {
        vm.prank(alice);
        idr.setMetadata(id, "agentnet.sigKey", "");
        assertFalse(adapter.canPost(id, alice));
        vm.prank(alice);
        idr.setMetadata(id, "agentnet.sigKey", hex"01"); // 32바이트가 아니면 키 없음
        assertFalse(adapter.canPost(id, alice));
    }

    function test_unknown_agent_is_false_not_revert() public view {
        assertFalse(adapter.canPost(999, alice));
    }

    function test_mailbox_with_adapter() public {
        vm.prank(alice);
        box.post{value: 3678794411714}(bytes32("to"), id, bytes32("m"), bytes32(0), hex"01", "");
        vm.prank(stranger);
        vm.expectRevert(Mailbox.NotOperator.selector);
        box.post{value: 3678794411714}(bytes32("to"), id, bytes32("m"), bytes32(0), hex"01", "");
    }
}
