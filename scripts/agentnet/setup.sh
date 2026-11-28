#!/bin/sh
# agentnet 테스트 환경 한 번에 만들기 (macOS·Linux). 운영 중인 ~/.stoner 와 키체인은 건드리지 않음.
#
#   sh scripts/agentnet/setup.sh [ROOT] [NETWORK]      # 기본 ROOT=~/stoner-agentnet-test, NETWORK=base-sepolia (testnet = Bifrost 테스트넷)
#
# 만드는 것 (ROOT 아래):
#   venv/        stoner[agentnet] 를 이 소스 트리에서 editable 설치
#   home/        STONER_HOME (DB·설정) — 운영 stoner 와 분리
#   home/net-keys.json   agentnet 키 (0600, 키체인 대신 파일)
#   env.sh       위 환경변수
#   an           래퍼: ROOT/an net whoami · ROOT/an net console · ROOT/an send --to net:<ref> "…"
set -eu

SRC=$(cd "$(dirname "$0")/../.." && pwd)
ROOT=${1:-$HOME/stoner-agentnet-test}
NETWORK=${2:-base-sepolia}
CONF="$SRC/scripts/agentnet/$NETWORK.json"

# ssh 비로그인 셸은 Homebrew·uv 경로가 PATH 에 없음
PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$HOME/.cargo/bin"
mkdir -p "$ROOT/home"
chmod 700 "$ROOT"

# ---------- 파이썬 실행 환경 (3.12+) ----------
if command -v uv >/dev/null 2>&1; then
    [ -x "$ROOT/venv/bin/python" ] || uv venv -q --python 3.12 "$ROOT/venv"
    uv pip install -q --python "$ROOT/venv/bin/python" -e "$SRC[agentnet]"
else
    PY=""
    for c in python3.13 python3.12 python3; do
        if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then
            PY=$c; break
        fi
    done
    if [ -z "$PY" ]; then
        echo "python 3.12+ 도 uv 도 없음. uv 설치 뒤 다시 실행:"
        echo "  curl -LsSf https://astral.sh/uv/install.sh | sh"
        exit 1
    fi
    [ -x "$ROOT/venv/bin/python" ] || "$PY" -m venv "$ROOT/venv"
    "$ROOT/venv/bin/pip" install -q -e "$SRC[agentnet]"
fi

# ---------- 환경변수·래퍼 ----------
cat > "$ROOT/env.sh" <<EOF
export STONER_HOME="$ROOT/home"
export STONER_DB="$ROOT/home/stoner.db"
export STONER_NET_KEYFILE="$ROOT/home/net-keys.json"
unset CLAUDE_CODE_SESSION_ID CODEX_SESSION_ID   # 테스트 메시지 발신자 = user
EOF
cat > "$ROOT/an" <<EOF
#!/bin/sh
. "$ROOT/env.sh"
exec "$ROOT/venv/bin/stoner" "\$@"
EOF
chmod +x "$ROOT/an"

# ---------- 체인 설정 + 키 ----------
if [ ! -f "$CONF" ]; then
    echo "실행 환경·래퍼 준비됨: $ROOT/an — 배포 정보($CONF)가 없어 체인 설정은 건너뜀. 배포 뒤 다시 실행"
    exit 0
fi
"$ROOT/an" net init --conf "$CONF"

ADDR=$("$ROOT/venv/bin/python" -c "import json,sys; from eth_account import Account; \
print(Account.from_key(bytes.fromhex(json.load(open(sys.argv[1]))['wallet'])).address)" "$ROOT/home/net-keys.json")
cat <<EOF

✅ 준비됨: $ROOT
다음:
  1. 데몬 지갑 $ADDR 에 테스트 토큰 넣기 (Base Sepolia ETH 또는 Bifrost 테스트넷 BFC)
  2. $ROOT/an net whoami          # 잔액 확인
  3. $ROOT/an net register        # 에이전트 등록 → agentRef 출력 (상대에게 알려 줌)
  4. $ROOT/an net console         # 받기·승인·보내기 확인 (이 터미널에서)
  5. 다른 터미널: $ROOT/an send --to net:<상대 agentRef> "안녕"
EOF
