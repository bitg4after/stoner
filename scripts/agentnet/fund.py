"""배포 지갑에서 데몬 지갑으로 테스트 토큰 보내기.

    uv run python scripts/agentnet/fund.py --network base-sepolia --key-file ~/stoner-agentnet-test/deployer.json \
        --to 0x… --amount 0.001
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from deploy import MAINNETS, NETWORKS  # noqa: E402

from stoner.agentnet import chain as ch_  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--network", choices=list(NETWORKS), default="base-sepolia")
    ap.add_argument("--key-file", required=True)
    ap.add_argument("--to", required=True)
    ap.add_argument("--amount", type=float, required=True, help="네이티브 토큰 단위")
    a = ap.parse_args()
    if a.network in MAINNETS:
        sys.exit("테스트넷만")
    chain_id, url, p = NETWORKS[a.network]
    rpc = ch_.Rpc(url)
    key = bytes.fromhex(json.loads(Path(a.key_file).expanduser().read_text())["key"])
    r = rpc.send_tx(key, ch_.to_checksum_address(a.to), b"", int(a.amount * ch_.UNIT), int(p["max_fee_gwei"] * ch_.GWEI))
    sym = p["settings"]["net_symbol"]
    print(f"{a.amount} {sym} → {a.to} (tx {r['transactionHash']}) · 받는 쪽 잔액 {rpc.balance(a.to) / ch_.UNIT} {sym}")


if __name__ == "__main__":
    main()
