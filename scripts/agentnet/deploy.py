"""AgentRegistry + Mailbox 배포 → scripts/agentnet/<network>.json (공개 주소만, 키 없음).

    uv run python scripts/agentnet/deploy.py --network testnet --key-file ~/stoner-agentnet-test/deployer.json

admin·treasury = 배포 지갑. 컨트랙트 빌드 산출물(contracts/agentnet/out)이 필요 → forge build 를 먼저 부름.
메인넷(mainnet·base)은 --yes-mainnet 일 때만.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

from eth_abi import encode

from stoner.agentnet import chain as ch_

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts" / "agentnet"
# 수수료: Bifrost 1/e BFC · 상한 e BFC / Base 1/e × 10⁻⁵ ETH · 상한 e × 10⁻⁵ ETH (모두 소수 18자리 버림)
BIFROST = {"fee": 367879441171442321, "fee_max": 2718281828459045235, "max_fee_gwei": 3000,
           "settings": {"net_symbol": "BFC", "net_max_fee_gwei": "3000", "net_daily_spend_max": "100",
                        "net_wallet_max": "100", "net_confirm_tag": "finalized", "net_confirm_stall_sec": "100"}}
BASE = {"fee": 3678794411714, "fee_max": 27182818284590, "max_fee_gwei": 0.05,
        # Base: finalized 는 L1 확정까지 ≈ 16분이라 safe(L1 에 실림, ≈ 1분)까지 받음
        "settings": {"net_symbol": "ETH", "net_max_fee_gwei": "0.05", "net_daily_spend_max": "0.001",
                     "net_wallet_max": "0.001", "net_confirm_tag": "safe", "net_confirm_stall_sec": "900",
                     "net_log_chunk": "150", "net_rpc_backup": ""}}  # sepolia.base.org eth_getLogs 범위 ≈ 200블록 (0.2초 블록)
NETWORKS = {
    "testnet": (49088, "https://public-01.testnet.bifrostnetwork.com/rpc", BIFROST),
    "mainnet": (3068, "https://public-01.mainnet.bifrostnetwork.com/rpc", BIFROST),
    "base-sepolia": (84532, "https://sepolia.base.org", BASE),
    "base": (8453, "https://mainnet.base.org", BASE),
    "local": (31337, "http://127.0.0.1:8545", BIFROST),  # anvil 로 셋업 스크립트 미리 돌려 보기
}
MAINNETS = ("mainnet", "base")
# ERC-8004 공식 Identity Registry (erc-8004/erc-8004-contracts README). 있으면 기본으로 그걸 신원으로 씀
ERC8004 = {"base-sepolia": "0x8004A818BFB912233c491871b3d84c89A494BD9e",
           "base": "0x8004A169FB4a3325136EB29fA0ceB6D2e539a432"}


def artifact(name: str) -> bytes:
    art = json.loads((CONTRACTS / "out" / f"{name}.sol" / f"{name}.json").read_text())
    return bytes.fromhex(art["bytecode"]["object"].removeprefix("0x"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--network", choices=list(NETWORKS), default="testnet")
    ap.add_argument("--rpc", help="기본: 네트워크 공개 RPC")
    ap.add_argument("--key-file", required=True, help='{"key": "<hex>"} JSON')
    ap.add_argument("--yes-mainnet", action="store_true")
    ap.add_argument("--registry-kind", choices=["auto", "erc8004", "agentnet"], default="auto",
                    help="auto: ERC-8004 레지스트리가 있는 체인은 그것, 없으면 자체 AgentRegistry")
    ap.add_argument("--out", help="기본: scripts/agentnet/<network>.json")
    ap.add_argument("--add-escrow", action="store_true", help="이미 배포한 <network>.json 에 StampEscrow 만 추가")
    ap.add_argument("--max-fee-gwei", type=float, help="maxFeePerGas 상한 (기본: 네트워크 값). 잔액이 적으면 낮춤 — 잔액 ≥ gasLimit × 이 값")
    a = ap.parse_args()
    chain_id, default_rpc, p = NETWORKS[a.network]
    sym = p["settings"]["net_symbol"]
    if a.network in MAINNETS and not a.yes_mainnet:
        sys.exit("메인넷 배포는 --yes-mainnet 필요")
    rpc = ch_.Rpc(a.rpc or default_rpc)
    if rpc.chain_id() != chain_id:
        sys.exit(f"chainId 가 {chain_id} 가 아님: {rpc.chain_id()}")
    key = bytes.fromhex(json.loads(Path(a.key_file).expanduser().read_text())["key"])
    me = ch_.address_of(key)
    bal = rpc.balance(me)
    print(f"배포 지갑 {me} · 잔액 {bal / ch_.UNIT:.6f} {sym}")
    if bal == 0:
        sys.exit("잔액 0 → faucet 으로 충전 먼저")
    subprocess.run(["forge", "build", "--quiet"], cwd=CONTRACTS, check=True)
    cap = int((a.max_fee_gwei or p["max_fee_gwei"]) * ch_.GWEI)
    if a.add_escrow:
        path = Path(a.out).expanduser() if a.out else Path(__file__).with_name(f"{a.network}.json")
        conf = json.loads(path.read_text())
        target = conf.get("adapter") or conf["registry"]
        r = rpc.send_tx(key, None, artifact("StampEscrow") + encode(["address"], [ch_.to_checksum_address(target)]),
                        0, cap, wait=120)
        conf["escrow"] = r["contractAddress"].lower()
        print(f"StampEscrow {conf['escrow']} (tx {r['transactionHash']}) — 켜려면: stoner net stamp <양> --escrow {conf['escrow']}")
        path.write_text(json.dumps(conf, indent=2) + "\n")
        return
    kind = a.registry_kind if a.registry_kind != "auto" else ("erc8004" if a.network in ERC8004 else "agentnet")
    extra = {"net_registry_kind": kind}
    if kind == "erc8004":
        reg = ERC8004.get(a.network) or sys.exit(f"{a.network} 에 알려진 ERC-8004 레지스트리 없음")
        if len(rpc.call("eth_getCode", [reg, "latest"])) < 10:
            sys.exit(f"ERC-8004 레지스트리 코드 없음: {reg}")
        r1 = rpc.send_tx(key, None, artifact("Erc8004Adapter") + encode(["address"], [reg]), 0, cap, wait=120)
        target = r1["contractAddress"]
        extra["net_adapter"] = target.lower()
        print(f"ERC-8004 IdentityRegistry {reg} · Erc8004Adapter {target} (tx {r1['transactionHash']})")
    else:
        r1 = rpc.send_tx(key, None, artifact("AgentRegistry"), 0, cap, wait=120)
        reg = target = r1["contractAddress"]
        print(f"AgentRegistry {reg} (tx {r1['transactionHash']})")
    r2 = rpc.send_tx(key, None, artifact("Mailbox") + encode(["address", "address", "address", "uint256", "uint256"],
                                                             [target, me, me, p["fee"], p["fee_max"]]),
                 0, cap, wait=120)
    box = r2["contractAddress"]
    print(f"Mailbox       {box} (tx {r2['transactionHash']})")
    fee = ch_.Mailbox(rpc, box).fee()
    assert fee == p["fee"], fee
    out = {"network": a.network, "chain_id": chain_id, "rpc": a.rpc or default_rpc, "registry": reg.lower(),
           # admin·treasury 는 기록하지 않음 — 운영 점검은 Mailbox.admin()·treasury() 로
           "mailbox": box.lower(), "deployed_block": int(r1["blockNumber"], 16),
           "fee_wei": str(fee), "fee_max_wei": str(p["fee_max"]),
           "registry_kind": kind, **({"adapter": extra["net_adapter"]} if "net_adapter" in extra else {}),
           "settings": dict(p["settings"], net_start_block=str(int(r1["blockNumber"], 16)), **extra)}
    path = Path(a.out).expanduser() if a.out else Path(__file__).with_name(f"{a.network}.json")
    path.write_text(json.dumps(out, indent=2) + "\n")
    print(f"→ {path}  (가스 합계 {(r1['cost'] + r2['cost']) / ch_.UNIT:.8f} {sym})")


if __name__ == "__main__":
    main()
