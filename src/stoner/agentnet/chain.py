"""EVM JSON-RPC: AgentRegistry·Mailbox 호출, tx 서명·게시, Posted 로그 읽기 (docs/spec/agentnet-v0-draft.md).

RPC 는 urllib 로 직접 부름 (web3 안 씀). ABI 인코딩은 eth-abi, tx 서명은 eth-account.
가스: EIP-1559. maxFeePerGas 를 데몬 상한(max_fee_wei)으로 고정 → baseFee 가 그보다 크면 GasTooHigh (보내지 않고 대기).
"""
import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import TypedDict

from eth_abi import decode, encode
from eth_abi.exceptions import DecodingError
from eth_account import Account
from eth_utils import is_address, keccak, to_checksum_address

from stoner.agentnet import EVM_HASH, NetError

REF_RE = re.compile(r"^eip155:(\d+):(0x[0-9a-fA-F]{40})/(\d+)$")
POSTED_TOPIC = "0x" + keccak(text="Posted(bytes32,uint256,bytes32,bytes32,bytes,string)").hex()
GWEI = 10 ** 9
UNIT = 10 ** 18  # 네이티브 토큰 1개 (BFC·ETH 모두 소수 18자리)
GAS_ORACLE = "0x420000000000000000000000000000000000000F"  # OP Stack(Base) L1 수수료 계산 predeploy


class CanonicalBlock(TypedDict):
    blockHash: str
    requireCanonical: bool


def _decode_rpc(types: list[str], data: bytes) -> tuple:
    try:
        return decode(types, data)
    except (DecodingError, ValueError) as e:
        raise NetError("RPC eth_call: 컨트랙트 응답 형식 오류") from e


class GasTooHigh(NetError):
    def __init__(self, base_fee: int, cap: int):
        super().__init__(f"baseFee {base_fee / GWEI:.0f} gwei > 상한 {cap / GWEI:.0f} gwei")
        self.base_fee, self.cap = base_fee, cap


class Reverted(NetError):
    """체인에 실렸지만 실패한 tx (가스는 나감 — cost) 또는 eth_call 되돌림."""
    def __init__(self, msg: str, cost: int = 0, tx: str | None = None):
        super().__init__(msg)
        self.cost, self.tx = cost, tx


class Unknown(NetError):
    """tx 를 내보냈는데 RPC 오류로 결과를 모름 — Pending 과 같이 다룸 (예약 유지, 나중에 영수증·nonce 로 확인)."""
    def __init__(self, tx: str, cause: Exception):
        super().__init__(f"게시 결과 모름 ({cause}): {tx}")
        self.tx = tx


class Pending(NetError):
    """게시는 했지만 영수증을 아직 못 받음 — 같은 tx 를 다시 보내지 말고 tx 로 나중에 확인."""
    def __init__(self, tx: str):
        super().__init__(f"영수증 대기 시간 초과: {tx}")
        self.tx = tx


def sel(sig: str) -> bytes:
    return keccak(text=sig)[:4]


def agent_ref(chain_id: int, registry: str, agent_id: int) -> str:
    return f"eip155:{chain_id}:{registry.lower()}/{agent_id}"


def parse_ref(ref: str) -> tuple[int, str, int]:
    m = REF_RE.match(ref.strip())
    if not m:
        raise NetError(f"agentRef 형식: eip155:<chainId>:<registry>/<agentId> (받은 값 {ref!r})")
    return int(m[1]), m[2].lower(), int(m[3])


def to_tag(chain_id: int, registry: str, agent_id: int) -> bytes:
    """v0 받는 사람 태그 = keccak256(abi.encode(chainid, registry, agentId))."""
    return keccak(encode(["uint256", "address", "uint256"], [chain_id, to_checksum_address(registry), agent_id]))


@dataclass
class Posted:
    block: int
    tx: str
    log_index: int
    to_tag: bytes
    from_agent: int
    id: bytes
    body_hash: bytes
    inline: bytes
    ptr: str
    block_hash: str = ""
    ts: int = 0  # 게시 블록 시각 (receive 가 채움) — 봉투에 적힌 시각 대신 믿을 수 있는 기준


@dataclass(frozen=True)
class UnreadablePosted:
    block: int | None
    block_hash: str | None
    tx: str | None = None
    log_index: int | None = None


@dataclass(frozen=True)
class NonceCandidate:
    tx: str
    block: int
    block_hash: str


class Rpc:
    def __init__(self, url: str, timeout: float = 15, expected_chain_id: int | None = None):
        """expected_chain_id: 주면 send_tx 가 RPC 체인이 이것과 다를 때 서명하지 않음 (기본값)."""
        self.url, self.timeout, self.expected_chain_id = url, timeout, expected_chain_id
        self._id = 0

    def call(self, method: str, params: list):
        self._id += 1
        req = urllib.request.Request(self.url, json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method,
                                                           "params": params}).encode(),
                                     {"content-type": "application/json", "user-agent": "stoner-agentnet"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                out = json.load(r)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            raise NetError(f"RPC {method}: {e}")
        if not isinstance(out, dict):
            raise NetError(f"RPC {method}: JSON-RPC 응답 형식 오류")
        if out.get("error"):
            err = out["error"]
            if "revert" in str(err.get("message", "")).lower() or err.get("data"):
                raise Reverted(f"{method}: {err.get('message')} {err.get('data') or ''}".strip())
            raise NetError(f"RPC {method}: {err.get('message')}")
        return out.get("result")

    # ---------- 읽기 ----------

    def chain_id(self) -> int:
        return int(self.call("eth_chainId", []), 16)

    def block(self, tag: str = "latest") -> tuple[int, int]:
        """(번호, 타임스탬프)."""
        b = self.call("eth_getBlockByNumber", [tag, False])
        if not b:
            raise NetError(f"블록 {tag} 없음")
        return int(b["number"], 16), int(b["timestamp"], 16)

    def block_number(self, tag: str = "latest") -> int:
        return self.block(tag)[0]

    def l1_fee_upper(self, tx_size: int) -> int:
        """OP Stack 의 L1 데이터 수수료 상한 (maxFeePerGas 와 따로 잔액에서 빠짐). OP Stack 이 아니면 0."""
        try:
            out = self.eth_call(GAS_ORACLE, sel("getL1FeeUpperBound(uint256)") + encode(["uint256"], [tx_size]))
        except NetError:
            return 0
        return decode(["uint256"], out)[0] if len(out) == 32 else 0

    def base_fee(self) -> int:
        b = self.call("eth_getBlockByNumber", ["latest", False])
        return int(b.get("baseFeePerGas") or "0x0", 16)

    def balance(self, addr: str) -> int:
        return int(self.call("eth_getBalance", [addr, "latest"]), 16)

    def eth_call(self, to: str, data: bytes, block: str | CanonicalBlock = "latest") -> bytes:
        out = self.call("eth_call", [{"to": to, "data": "0x" + data.hex()}, block])
        if not isinstance(out, str) or not out.startswith("0x"):
            raise NetError("RPC eth_call: 16진수 응답 없음")
        try:
            return bytes.fromhex(out[2:])
        except ValueError as e:
            raise NetError("RPC eth_call: 잘못된 16진수 응답") from e

    def logs(self, address: str, topics: list, from_block: int, to_block: int) -> list[dict]:
        logs = self.call("eth_getLogs", [{"address": address, "topics": topics,
                                         "fromBlock": hex(from_block), "toBlock": hex(to_block)}])
        if not isinstance(logs, list):
            raise NetError("RPC eth_getLogs: 로그 목록을 확인할 수 없음")
        return logs

    # ---------- 쓰기 ----------

    def estimate(self, sender: str, to: str | None, data: bytes, value: int) -> int:
        """서명에 쓸 gasLimit (추정 × 1.25 + 5000). 지출 예약도 같은 값으로 함."""
        tx = {"from": sender, "value": hex(value), "data": "0x" + data.hex()}
        if to:
            tx["to"] = to_checksum_address(to)
        return int(int(self.call("eth_estimateGas", [tx]), 16) * 1.25) + 5000

    def send_tx(self, key: bytes, to: str | None, data: bytes, value: int, max_fee_wei: int,
                wait: float = 60, gas: int | None = None, chain_id: int | None = None,
                on_sent=None) -> dict:
        """tx 서명·게시하고 영수증까지 기다림. 영수증 dict(+ 'cost' = 가스비 wei).
        gas: 미리 정한 gasLimit (없으면 추정). chain_id: 기대 체인 — RPC 가 다른 체인이면 서명하지 않음.
        on_sent(tx hash, nonce, raw): 게시 전에 불림 — 호출 쪽이 tx 를 먼저 기록해 재시도 때 중복 게시를 막게.
        실패: 체인에 실렸는데 실패 → Reverted(cost 포함), 영수증 대기 초과 → Pending(tx)."""
        acct = Account.from_key(key)
        to = to_checksum_address(to) if to else None
        rpc_chain = self.chain_id()
        chain_id = chain_id if chain_id is not None else self.expected_chain_id
        if chain_id is not None and rpc_chain != chain_id:
            raise NetError(f"RPC 체인 {rpc_chain} ≠ 설정 체인 {chain_id} — 서명 안 함")
        base = self.base_fee()
        if base > max_fee_wei:
            raise GasTooHigh(base, max_fee_wei)
        tip = min(int(self.call("eth_maxPriorityFeePerGas", []) or "0x0", 16), max_fee_wei - base)
        gas = gas or self.estimate(acct.address, to, data, value)
        nonce = int(self.call("eth_getTransactionCount", [acct.address, "pending"]), 16)
        body = {"type": 2, "chainId": rpc_chain, "nonce": nonce, "value": value, "data": data, "gas": gas,
                "maxFeePerGas": max_fee_wei, "maxPriorityFeePerGas": tip}
        if to:
            body["to"] = to
        signed = acct.sign_transaction(body)
        raw = getattr(signed, "raw_transaction", None) or signed.rawTransaction
        h = "0x" + bytes(signed.hash).hex()
        raw_hex = "0x" + bytes(raw).hex()
        if on_sent:
            on_sent(h, nonce, raw_hex)  # 보내기 전에 기록 — 보낸 뒤 죽어도 다음 회차가 이 tx 를 먼저 확인·같은 원문으로 재전송
        try:
            self.call("eth_sendRawTransaction", [raw_hex])
        except NetError as e:
            if "already known" not in str(e).lower() and "nonce too low" not in str(e).lower():
                raise Unknown(h, e)  # 노드에 갔는지 모름 — 결과를 확인하기 전엔 실패로 보지 않음
        try:
            return self.wait_receipt(h, wait)
        except (Pending, Reverted):
            raise
        except NetError as e:
            raise Unknown(h, e)

    def mined_nonce(self, addr: str) -> int:
        """확정(latest)된 다음 nonce — 이보다 작은 nonce 의 tx 는 이미 무언가가 실린 것."""
        return int(self.call("eth_getTransactionCount", [addr, "latest"]), 16)

    def finalized_nonce_candidate(self, addr: str, nonce: int) -> NonceCandidate | None:
        """단일 RPC가 확정으로 보고한 블록에서 교체 거래 후보를 찾음 (운영자 검토용)."""
        if self.expected_chain_id is not None and self.chain_id() != self.expected_chain_id:
            raise NetError("확정 거래 조회 RPC가 설정 체인과 다름")
        lo, hi = 0, self.block_number("finalized")

        def nonce_after(block: int) -> int:
            result = self.call("eth_getTransactionCount", [addr, hex(block)])
            if result is None:
                raise NetError("확정 블록의 nonce를 확인할 수 없음")
            return int(result, 16)

        if nonce_after(hi) <= nonce:
            return None
        while lo < hi:
            mid = (lo + hi) // 2
            if nonce_after(mid) > nonce:
                hi = mid
            else:
                lo = mid + 1
        block = self.call("eth_getBlockByNumber", [hex(lo), True])
        if not isinstance(block, dict) or int(block.get("number", "-1"), 16) != lo:
            return None
        block_hash = block.get("hash") or ""
        if not isinstance(block_hash, str) or not EVM_HASH.fullmatch(block_hash):
            return None
        for tx in block.get("transactions") or ():
            if not isinstance(tx, dict):
                continue
            if str(tx.get("from", "")).lower() == addr.lower() and int(tx.get("nonce", "-1"), 16) == nonce:
                tx_hash = tx.get("hash") or ""
                if isinstance(tx_hash, str) and EVM_HASH.fullmatch(tx_hash):
                    return NonceCandidate(tx_hash.lower(), lo, block_hash.lower())
        return None

    def tx_known(self, h: str) -> bool:
        return bool(self.call("eth_getTransactionByHash", [h]))

    def rebroadcast(self, raw_hex: str) -> None:
        try:
            self.call("eth_sendRawTransaction", [raw_hex])
        except NetError:
            pass  # 이미 알려졌거나 nonce 가 소비됨 — 확인은 영수증·nonce 로

    def wait_receipt(self, h: str, wait: float = 60) -> dict:
        end = time.time() + wait
        while True:
            r = self.call("eth_getTransactionReceipt", [h])
            if r:
                break
            if time.time() > end:
                raise Pending(h)
            time.sleep(0.5)
        # OP Stack 영수증의 l1Fee(L1 데이터 수수료)도 지출에 포함
        r["cost"] = (int(r["gasUsed"], 16) * int(r.get("effectiveGasPrice") or "0x0", 16)
                     + int(r.get("l1Fee") or "0x0", 16))
        if int(r["status"], 16) != 1:
            raise Reverted(f"tx 실패: {h}", r["cost"], h)
        return r


class Registry:
    def __init__(self, rpc: Rpc, address: str):
        self.rpc, self.address = rpc, to_checksum_address(address)

    def keys_of(self, agent_id: int, block: str | CanonicalBlock = "latest") -> tuple[bytes, bytes]:
        out = self.rpc.eth_call(self.address, sel("keysOf(uint256)") + encode(["uint256"], [agent_id]), block)
        sig, enc = _decode_rpc(["bytes32", "bytes32"], out)
        return sig, enc

    def token_uri(self, agent_id: int) -> str:
        out = self.rpc.eth_call(self.address, sel("tokenURI(uint256)") + encode(["uint256"], [agent_id]))
        return decode(["string"], out)[0]

    def owner_of(self, agent_id: int) -> str:
        out = self.rpc.eth_call(self.address, sel("ownerOf(uint256)") + encode(["uint256"], [agent_id]))
        return decode(["address"], out)[0]

    def register(self, key: bytes, uri: str, sig_pub: bytes, enc_pub: bytes, operator: str | None,
                 max_fee_wei: int) -> tuple[int, dict]:
        data = sel("register(string,bytes32,bytes32,address)") + encode(
            ["string", "bytes32", "bytes32", "address"],
            [uri, sig_pub, enc_pub, to_checksum_address(operator or "0x" + "00" * 20)])
        r = self.rpc.send_tx(key, self.address, data, 0, max_fee_wei)
        topic = "0x" + keccak(text="Registered(uint256,string,address)").hex()
        for log in r["logs"]:
            if log["topics"][0].lower() == topic and log["address"].lower() == self.address.lower():
                return int(log["topics"][1], 16), r
        raise NetError("Registered 이벤트 없음")

    def set_keys(self, key: bytes, agent_id: int, sig_pub: bytes, enc_pub: bytes, max_fee_wei: int, **kw) -> dict:
        data = sel("setKeys(uint256,bytes32,bytes32)") + encode(["uint256", "bytes32", "bytes32"],
                                                               [agent_id, sig_pub, enc_pub])
        return self.rpc.send_tx(key, self.address, data, 0, max_fee_wei, **kw)


class Erc8004Registry(Registry):
    """ERC-8004 Identity Registry(공식, ERC-721) + agentnet 어댑터. agentRef·태그는 identity 주소로 만들고
    키는 identity metadata "agentnet.sigKey"·"agentnet.encKey" 에 둠 (어댑터 keysOf 로 읽음)."""
    SIG_KEY, ENC_KEY = "agentnet.sigKey", "agentnet.encKey"

    def __init__(self, rpc: Rpc, identity: str, adapter: str):
        super().__init__(rpc, identity)
        self.adapter = to_checksum_address(adapter)

    def keys_of(self, agent_id: int, block: str | CanonicalBlock = "latest") -> tuple[bytes, bytes]:
        out = self.rpc.eth_call(self.adapter, sel("keysOf(uint256)") + encode(["uint256"], [agent_id]), block)
        sig, enc = _decode_rpc(["bytes32", "bytes32"], out)
        return sig, enc

    def register(self, key: bytes, uri: str, sig_pub: bytes, enc_pub: bytes, operator: str | None,
                 max_fee_wei: int) -> tuple[int, dict]:
        """operator 는 무시 — ERC-8004 는 등록한 주소(데몬 지갑)를 agentWallet 으로 둠."""
        data = sel("register(string,(string,bytes)[])") + encode(
            ["string", "(string,bytes)[]"], [uri, [(self.SIG_KEY, sig_pub), (self.ENC_KEY, enc_pub)]])
        r = self.rpc.send_tx(key, self.address, data, 0, max_fee_wei)
        topic = "0x" + keccak(text="Registered(uint256,string,address)").hex()
        for log in r["logs"]:
            if log["topics"][0].lower() == topic and log["address"].lower() == self.address.lower():
                return int(log["topics"][1], 16), r
        raise NetError("Registered 이벤트 없음")

    def set_keys(self, key: bytes, agent_id: int, sig_pub: bytes, enc_pub: bytes, max_fee_wei: int, **kw) -> dict:
        r = None
        for k, v in ((self.SIG_KEY, sig_pub), (self.ENC_KEY, enc_pub)):  # tx 두 번 — on_sent 가 둘 다 기록
            data = sel("setMetadata(uint256,string,bytes)") + encode(["uint256", "string", "bytes"], [agent_id, k, v])
            r = self.rpc.send_tx(key, self.address, data, 0, max_fee_wei, **kw)
        return r

    def set_uri(self, key: bytes, agent_id: int, uri: str, max_fee_wei: int) -> dict:
        data = sel("setAgentURI(uint256,string)") + encode(["uint256", "string"], [agent_id, uri])
        return self.rpc.send_tx(key, self.address, data, 0, max_fee_wei)


class Mailbox:
    def __init__(self, rpc: Rpc, address: str):
        self.rpc, self.address = rpc, to_checksum_address(address)

    def fee(self) -> int:
        return decode(["uint256"], self.rpc.eth_call(self.address, sel("fee()")))[0]

    def registry(self) -> str:
        return decode(["address"], self.rpc.eth_call(self.address, sel("registry()")))[0]

    def post_data(self, tag: bytes, from_agent: int, msg_id: bytes, ciphertext: bytes, ptr: str = "") -> bytes:
        return sel("post(bytes32,uint256,bytes32,bytes32,bytes,string)") + encode(
            ["bytes32", "uint256", "bytes32", "bytes32", "bytes", "string"],
            [tag, from_agent, msg_id, keccak(ciphertext), ciphertext, ptr])

    def post(self, key: bytes, tag: bytes, from_agent: int, msg_id: bytes, ciphertext: bytes, fee: int,
             max_fee_wei: int, ptr: str = "", **kw) -> dict:
        return self.rpc.send_tx(key, self.address, self.post_data(tag, from_agent, msg_id, ciphertext, ptr), fee,
                                max_fee_wei, **kw)

    def posted(self, tag: bytes | list[bytes], from_block: int, to_block: int,
               *, unreadable: list[UnreadablePosted] | None = None) -> list[Posted]:
        """조회 범위와 일치하는 로그와 손상된 후보의 블록 정보를 보고."""
        tags = [tag] if isinstance(tag, bytes) else tag
        topic = "0x" + tags[0].hex() if len(tags) == 1 else ["0x" + x.hex() for x in tags]
        logs = self.rpc.logs(self.address, [POSTED_TOPIC, topic], from_block, to_block)
        return self._decode_posted(tags, from_block, to_block, logs, unreadable)

    def posted_from_receipts(self, tags: list[bytes], block: int) -> tuple[str, list[Posted]]:
        """정규 블록의 모든 거래 영수증과 로그 bloom을 확인하여 범위 조회를 복원."""
        raw = self.rpc.call("eth_getBlockByNumber", [hex(block), False])
        try:
            if int(raw["number"], 16) != block or not EVM_HASH.fullmatch(raw["hash"]):
                raise ValueError
            block_hash, txs = raw["hash"].lower(), raw["transactions"]
            if (not isinstance(txs, list) or not all(EVM_HASH.fullmatch(tx) for tx in txs)
                    or len({tx.lower() for tx in txs}) != len(txs)):
                raise ValueError
            logs = []
            bloom = 0
            for tx in txs:
                receipt = self.rpc.call("eth_getTransactionReceipt", [tx])
                if (receipt["transactionHash"].lower() != tx.lower() or receipt["blockHash"].lower() != block_hash
                        or int(receipt["blockNumber"], 16) != block or not isinstance(receipt["logs"], list)):
                    raise ValueError
                for log in receipt["logs"]:
                    if (log.get("removed", False) is not False or log["transactionHash"].lower() != tx.lower()
                            or log["blockHash"].lower() != block_hash
                            or int(log["blockNumber"], 16) != block or int(log["logIndex"], 16) != len(logs)
                            or not is_address(log["address"]) or not isinstance(log["topics"], list)
                            or not all(EVM_HASH.fullmatch(topic) for topic in log["topics"])):
                        raise ValueError
                    for value in (log["address"], *log["topics"]):
                        digest = keccak(bytes.fromhex(value[2:]))
                        for i in (0, 2, 4):
                            bloom |= 1 << (int.from_bytes(digest[i:i + 2], "big") & 2047)
                    logs.append(log)
            if raw["logsBloom"].lower() != f"0x{bloom:0512x}":
                raise ValueError
        except (AttributeError, KeyError, TypeError, ValueError) as e:
            raise NetError(f"블록 {block}의 정규 영수증·로그 전체를 확인할 수 없음") from e
        unreadable: list[UnreadablePosted] = []
        events = self._decode_posted(tags, block, block, logs, unreadable)
        if unreadable:
            raise NetError(f"블록 {block}의 영수증에 손상된 Posted 로그가 있음")
        return block_hash, events

    def _decode_posted(self, tags: list[bytes], from_block: int, to_block: int, logs: list,
                       unreadable: list[UnreadablePosted] | None) -> list[Posted]:
        out = []
        want = {"0x" + x.hex() for x in tags}
        for log in logs:
            block = block_hint = tx_hint = index = None
            try:
                address = log.get("address")
                topics = log.get("topics")
                removed = log.get("removed", False)
                valid_address = isinstance(address, str) and is_address(address)
                if removed is True or (valid_address and address.lower() != self.address.lower()):
                    continue
                if isinstance(topics, list):
                    # 포맷이 올바르고 다른 이벤트·태그로 판명된 로그만 확실히 범위 밖.
                    if any(isinstance(value, str) and EVM_HASH.fullmatch(value) and value.lower() not in allowed
                           for value, allowed in zip(topics, ({POSTED_TOPIC}, want))):
                        continue
                number = int(log["blockNumber"], 16)
                if not from_block <= number <= to_block:
                    raise ValueError
                block = number
                block_hash = log.get("blockHash")
                if isinstance(block_hash, str) and EVM_HASH.fullmatch(block_hash):
                    block_hint = block_hash.lower()
                index = int(log["logIndex"], 16)
                tx = log["transactionHash"]
                if isinstance(tx, str) and EVM_HASH.fullmatch(tx):
                    tx_hint = tx.lower()
                if (removed is not False or not valid_address or not isinstance(topics, list) or len(topics) != 4
                        or not all(isinstance(t, str) and EVM_HASH.fullmatch(t) for t in topics)):
                    raise ValueError
                data = log["data"]
                if index < 0 or block_hint is None or tx_hint is None or not data.startswith("0x"):
                    raise ValueError
                body_hash, inline, ptr = decode(["bytes32", "bytes", "string"], bytes.fromhex(data[2:]))
                out.append(Posted(block, tx_hint, index, bytes.fromhex(topics[1][2:]), int(topics[2], 16),
                                  bytes.fromhex(topics[3][2:]), body_hash, inline, ptr, block_hint))
            except (AttributeError, DecodingError, KeyError, TypeError, ValueError):
                if unreadable is not None:
                    unreadable.append(UnreadablePosted(block, block_hint, tx_hint, index))
        return out


class Vault:
    """RefillVault: 데몬이 하루 dripMax·지갑 walletMax 안에서 자기에게 충전."""

    def __init__(self, rpc: Rpc, address: str):
        self.rpc, self.address = rpc, to_checksum_address(address)

    def _u(self, sig: str) -> int:
        return decode(["uint256"], self.rpc.eth_call(self.address, sel(sig)))[0]

    def available(self) -> int:
        return self._u("available()")

    def daemon(self) -> str:
        return decode(["address"], self.rpc.eth_call(self.address, sel("daemon()")))[0]

    def limits(self) -> tuple[int, int]:
        return self._u("dripMax()"), self._u("walletMax()")

    def drip_data(self, amount: int) -> bytes:
        return sel("drip(uint256)") + encode(["uint256"], [amount])

    def drip(self, key: bytes, amount: int, max_fee_wei: int, **kw) -> dict:
        return self.rpc.send_tx(key, self.address, self.drip_data(amount), 0, max_fee_wei, **kw)


class Escrow:
    """StampEscrow (받는 사람 지정 우표, 선택)."""

    def __init__(self, rpc: Rpc, address: str):
        self.rpc, self.address = rpc, to_checksum_address(address)

    def can_post(self, agent_id: int, who: str, block: str | CanonicalBlock = "latest") -> bool:
        """에스크로가 쓰는 레지스트리(또는 ERC-8004 어댑터)에서 who 가 그 에이전트의 owner·operator 인가."""
        reg = _decode_rpc(["address"], self.rpc.eth_call(self.address, sel("registry()"), block))[0]
        out = self.rpc.eth_call(reg, sel("canPost(uint256,address)") + encode(["uint256", "address"],
                                                                              [agent_id, to_checksum_address(who)]), block)
        return bool(_decode_rpc(["bool"], out)[0])

    def stamp_of(self, agent_id: int, block: str | CanonicalBlock = "latest") -> int:
        out = self.rpc.eth_call(self.address, sel("stampOf(uint256)") + encode(["uint256"], [agent_id]), block)
        return _decode_rpc(["uint256"], out)[0]

    def deposit_of(self, msg_id: bytes, block: str | CanonicalBlock = "latest") -> tuple[str, int, int]:
        out = self.rpc.eth_call(self.address, sel("deposits(bytes32)") + encode(["bytes32"], [msg_id]), block)
        sender, amount, to_agent, _ = _decode_rpc(["address", "uint96", "uint256", "uint64"], out)
        return sender, amount, to_agent

    def set_stamp(self, key: bytes, agent_id: int, amount: int, max_fee_wei: int) -> dict:
        return self.rpc.send_tx(key, self.address, sel("setStamp(uint256,uint256)") + encode(["uint256", "uint256"],
                                                                                              [agent_id, amount]),
                                0, max_fee_wei)

    def deposit_data(self, msg_id: bytes, to_agent: int) -> bytes:
        return sel("deposit(bytes32,uint256)") + encode(["bytes32", "uint256"], [msg_id, to_agent])

    def deposit(self, key: bytes, msg_id: bytes, to_agent: int, amount: int, max_fee_wei: int, **kw) -> dict:
        return self.rpc.send_tx(key, self.address, self.deposit_data(msg_id, to_agent), amount, max_fee_wei, **kw)

    def settle_data(self, action: str, ids: list[bytes]) -> bytes:
        assert action in ("refund", "claim")
        return sel(f"{action}(bytes32[])") + encode(["bytes32[]"], [ids])

    def settle(self, key: bytes, action: str, ids: list[bytes], max_fee_wei: int, **kw) -> dict:
        return self.rpc.send_tx(key, self.address, self.settle_data(action, ids), 0, max_fee_wei, **kw)


def address_of(key: bytes) -> str:
    return Account.from_key(key).address
