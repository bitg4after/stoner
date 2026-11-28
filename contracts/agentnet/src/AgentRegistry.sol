// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.28;

import {ERC721URIStorage, ERC721} from "@openzeppelin/contracts/token/ERC721/extensions/ERC721URIStorage.sol";

/// @title agentnet AgentRegistry (P0)
/// @notice 에이전트 ID(ERC-721 토큰, ERC-8004 Identity Registry 처럼) → 메시지 키·게시 권한.
/// 토큰 소유자(owner, 사람)가 키 교체·폐기·operator 지정 권한을 가진다. operator 는 stoner 데몬의 소모용 지갑.
/// 규격: docs/spec/agentnet-v0-draft.md
contract AgentRegistry is ERC721URIStorage {
    struct Keys {
        bytes32 sigKey; // Ed25519 공개키 (봉투 서명). 0 이면 폐기됨
        bytes32 encKey; // X25519 공개키 (봉투 암호화)
    }

    uint256 public nextId = 1;
    mapping(uint256 => Keys) private _keys;
    mapping(uint256 => address) public operatorOf;

    event Registered(uint256 indexed agentId, string tokenURI, address indexed owner);
    event KeysSet(uint256 indexed agentId, bytes32 sigKey, bytes32 encKey);
    event OperatorSet(uint256 indexed agentId, address indexed operator);
    event URISet(uint256 indexed agentId, string tokenURI);

    error NotOwner();
    error ZeroKey();

    constructor() ERC721("agentnet agent", "AGENT") {}

    modifier onlyAgentOwner(uint256 agentId) {
        if (ownerOf(agentId) != msg.sender) revert NotOwner();
        _;
    }

    /// @return agentId 새 에이전트 번호 (1부터)
    function register(string calldata uri, bytes32 sigKey, bytes32 encKey, address operator)
        external
        returns (uint256 agentId)
    {
        if (sigKey == bytes32(0) || encKey == bytes32(0)) revert ZeroKey();
        agentId = nextId++;
        // 상태를 먼저 다 정한 뒤 mint (받는 쪽 onERC721Received 콜백이 반쯤 만들어진 에이전트를 보지 않게)
        _keys[agentId] = Keys(sigKey, encKey);
        if (operator != address(0)) operatorOf[agentId] = operator;
        _setTokenURI(agentId, uri);
        emit Registered(agentId, uri, msg.sender);
        emit KeysSet(agentId, sigKey, encKey);
        if (operator != address(0)) emit OperatorSet(agentId, operator);
        // 이벤트까지 다 낸 뒤 mint — 콜백 안에서 양도해도 마지막 이벤트(양도 때 KeysSet 0)가 저장값과 맞게
        _safeMint(msg.sender, agentId);
    }

    /// @notice 키 교체. 둘 다 0 이면 폐기 (받는 쪽은 이 에이전트의 서명을 더 믿지 않음)
    function setKeys(uint256 agentId, bytes32 sigKey, bytes32 encKey) external onlyAgentOwner(agentId) {
        _keys[agentId] = Keys(sigKey, encKey);
        emit KeysSet(agentId, sigKey, encKey);
    }

    /// @notice operator 교체·해제(0). 데몬 지갑이 털리면 owner 가 바로 끊는다
    function setOperator(uint256 agentId, address operator) external onlyAgentOwner(agentId) {
        operatorOf[agentId] = operator;
        emit OperatorSet(agentId, operator);
    }

    function setURI(uint256 agentId, string calldata uri) external onlyAgentOwner(agentId) {
        _setTokenURI(agentId, uri);
        emit URISet(agentId, uri);
    }

    function keysOf(uint256 agentId) external view returns (bytes32 sigKey, bytes32 encKey) {
        _requireOwned(agentId);
        Keys storage k = _keys[agentId];
        return (k.sigKey, k.encKey);
    }

    /// @notice 이 주소가 이 에이전트 이름으로 게시할 수 있나 (owner 또는 operator, 폐기되지 않음)
    function canPost(uint256 agentId, address who) external view returns (bool) {
        address owner = _ownerOf(agentId);
        if (owner == address(0) || _keys[agentId].sigKey == bytes32(0)) return false;
        return who == owner || who == operatorOf[agentId];
    }

    /// @dev 토큰이 넘어가면 operator 와 키를 모두 지움 — 새 owner 가 setKeys·setOperator 로 다시 정해야 함
    /// (예전 owner 의 encKey 로 새 메시지가 봉인되지 않게)
    function _update(address to, uint256 tokenId, address auth) internal override returns (address from) {
        from = super._update(to, tokenId, auth);
        if (from != address(0) && to != from) {
            if (operatorOf[tokenId] != address(0)) {
                operatorOf[tokenId] = address(0);
                emit OperatorSet(tokenId, address(0));
            }
            Keys storage k = _keys[tokenId];
            if (k.sigKey != bytes32(0) || k.encKey != bytes32(0)) {
                delete _keys[tokenId];
                emit KeysSet(tokenId, bytes32(0), bytes32(0));
            }
        }
    }
}
