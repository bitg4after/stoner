#!/bin/sh
# 운영 stoner(~/.stoner, Telegram listen)에 agentnet 켜기. 이 브랜치가 ~/stoner(main)에 merge 된 뒤에만.
#
#   sh scripts/agentnet/enable-live.sh [NETWORK]          # 기본 base-sepolia
#
# 하는 일: ~/.stoner/venv 에 agentnet 의존성 → stoner net init (키는 macOS 키체인 stoner-agentnet-*) → 데몬 지갑 주소 출력.
# 하지 않는 일: 등록(가스 필요)·listen 재시작 — 아래 안내대로 직접.
set -eu
NETWORK=${1:-base-sepolia}
HOME_DIR=${STONER_HOME:-$HOME/.stoner}
SRC=$(readlink "$HOME_DIR/src" 2>/dev/null || echo "$HOME/stoner")
CONF="$SRC/scripts/agentnet/$NETWORK.json"
PATH="$PATH:/opt/homebrew/bin:$HOME/.local/bin"

[ -f "$SRC/src/stoner/agentnet/net.py" ] || { echo "운영 소스($SRC)에 agentnet 이 없음 → 브랜치 merge·pull 먼저"; exit 1; }
[ -f "$CONF" ] || { echo "배포 정보 없음: $CONF"; exit 1; }
if [ -n "${STONER_NET_KEYFILE:-}" ]; then echo "STONER_NET_KEYFILE 이 설정돼 있음 — 운영은 키체인을 씀. unset 뒤 다시"; exit 1; fi

if command -v uv >/dev/null 2>&1; then
    uv pip install -q --python "$HOME_DIR/venv/bin/python" -e "$SRC[agentnet]"
else
    "$HOME_DIR/venv/bin/pip" install -q -e "$SRC[agentnet]"
fi
"$HOME_DIR/venv/bin/stoner" net init --conf "$CONF"
cat <<EOT

다음 (직접):
  1. 위 데몬 지갑에 가스·수수료 넣기 (또는 owner 금고: scripts/agentnet/vault.py → stoner net vault <주소>)
  2. stoner net register --name "<이름>"        # ERC-8004 에이전트 등록 → agentRef 를 상대에게
  3. stoner listen --restart                      # listen 이 체인 받기·Telegram 승인 버튼·게시를 맡음
  4. 보내기: stoner send --to net:<상대 agentRef> "…"  → Telegram [보내기] 확인
EOT
