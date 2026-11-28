"""owner 가 데몬용 충전 금고(RefillVault) 만들기 + 넣기. owner 키로 실행 (운영은 하드웨어 지갑 — 이 스크립트는 테스트넷용).

    uv run python scripts/agentnet/vault.py --network base-sepolia --owner-key-file ~/stoner-agentnet-test/deployer.json \
        --daemon 0x… --fund 0.002                    # 한도 기본 = 네트워크 하루 지출·지갑 상한
그다음 데몬 쪽: an net vault <금고 주소>
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

from eth_abi import encode

sys.path.insert(0, str(Path(__file__).parent))
from deploy import CONTRACTS, MAINNETS, NETWORKS, artifact  # noqa: E402

from stoner.agentnet import chain as ch_  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--network", choices=list(NETWORKS), default="base-sepolia")
    ap.add_argument("--owner-key-file", required=True)
    ap.add_argument("--daemon", required=True)
    ap.add_argument("--drip-max", type=float, help="하루 꺼낼 수 있는 양 (기본: net_daily_spend_max)")
    ap.add_argument("--wallet-max", type=float, help="데몬 지갑 상한 (기본: net_wallet_max)")
    ap.add_argument("--fund", type=float, default=0, help="만들고 바로 넣을 양")
    a = ap.parse_args()
    if a.network in MAINNETS:
        sys.exit("메인넷 금고는 하드웨어 지갑으로 직접 (이 스크립트는 테스트넷만)")
    chain_id, url, p = NETWORKS[a.network]
    rpc = ch_.Rpc(url)
    key = bytes.fromhex(json.loads(Path(a.owner_key_file).expanduser().read_text())["key"])
    owner = ch_.address_of(key)
    drip = int((a.drip_max or float(p["settings"]["net_daily_spend_max"])) * ch_.UNIT)
    cap = int((a.wallet_max or float(p["settings"]["net_wallet_max"])) * ch_.UNIT)
    subprocess.run(["forge", "build", "--quiet"], cwd=CONTRACTS, check=True)
    fee = int(p["max_fee_gwei"] * ch_.GWEI)
    r = rpc.send_tx(key, None, artifact("RefillVault") + encode(["address", "address", "uint256", "uint256"],
                                                                [owner, ch_.to_checksum_address(a.daemon), drip, cap]),
                    0, fee, wait=120)
    vault = r["contractAddress"]
    sym = p["settings"]["net_symbol"]
    print(f"RefillVault {vault} · owner {owner} · daemon {a.daemon} · 하루 {drip / ch_.UNIT} {sym} · 지갑 상한 {cap / ch_.UNIT} {sym}")
    if a.fund:
        rpc.send_tx(key, vault, b"", int(a.fund * ch_.UNIT), fee)
        print(f"넣음 {a.fund} {sym} → 금고 잔액 {rpc.balance(vault) / ch_.UNIT} {sym}")
    print(f"데몬 쪽: an net vault {vault}")


if __name__ == "__main__":
    main()
