// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.28;

/// @notice ERC-8004 Identity Registry 중 agentnet 이 쓰는 부분 (erc-8004-contracts IdentityRegistryUpgradeable v2.0.0)
interface IERC8004Identity {
    function ownerOf(uint256 agentId) external view returns (address);
    function getMetadata(uint256 agentId, string memory metadataKey) external view returns (bytes memory);
    function isAuthorizedOrOwner(address spender, uint256 agentId) external view returns (bool);
    function getAgentWallet(uint256 agentId) external view returns (address);
}

/// @title agentnet ERC-8004 어댑터
/// @notice Mailbox 가 보는 canPost 를 ERC-8004 Identity Registry 로 판정. 에이전트 신원은 공식 레지스트리(ERC-721)를 그대로 쓰고
/// agentnet 키는 그 metadata 에 둔다: "agentnet.sigKey"(Ed25519 32바이트), "agentnet.encKey"(X25519 32바이트).
/// 게시할 수 있는 주소 = owner · 승인된 operator(approve·setApprovalForAll) · agentWallet(owner 가 서명으로 지정한 지갑).
/// sigKey 를 비우거나 0 으로 바꾸면 폐기.
contract Erc8004Adapter {
    string public constant SIG_KEY = "agentnet.sigKey";
    string public constant ENC_KEY = "agentnet.encKey";

    IERC8004Identity public immutable identity;

    constructor(IERC8004Identity identity_) {
        identity = identity_;
    }

    function keysOf(uint256 agentId) public view returns (bytes32 sigKey, bytes32 encKey) {
        return (_word(identity.getMetadata(agentId, SIG_KEY)), _word(identity.getMetadata(agentId, ENC_KEY)));
    }

    function canPost(uint256 agentId, address who) external view returns (bool) {
        try identity.ownerOf(agentId) returns (address) {}
        catch {
            return false; // 없는 에이전트
        }
        (bytes32 sigKey,) = keysOf(agentId);
        if (sigKey == bytes32(0)) return false;
        return identity.isAuthorizedOrOwner(who, agentId) || identity.getAgentWallet(agentId) == who;
    }

    /// @dev metadata 값이 정확히 32바이트일 때만 키로 봄 (그 밖은 0 = 없음)
    function _word(bytes memory b) private pure returns (bytes32 w) {
        if (b.length != 32) return bytes32(0);
        assembly {
            w := mload(add(b, 32))
        }
    }
}
