#!/bin/sh
# 이 브랜치(커밋된 HEAD)를 다른 PC 로 보내고 그곳에서 setup.sh 실행. GitHub push 없이 ssh 로만.
#
#   sh scripts/agentnet/push.sh [SSH_HOST] [ROOT] [NETWORK]   # SSH_HOST 필수, ROOT 기본 ~/stoner-agentnet-test (원격 기준), base-sepolia
#
# 원격 ROOT/src 를 매번 새로 덮어씀 (ROOT/home 의 키·DB 는 유지). 커밋 안 한 변경은 안 감.
set -eu

HOST=${1:?SSH_HOST 를 주세요 (~/.ssh/config 의 호스트 별칭)}
ROOT=${2:-'~/stoner-agentnet-test'}
NETWORK=${3:-base-sepolia}
SRC=$(cd "$(dirname "$0")/../.." && pwd)

cd "$SRC"
if [ -n "$(git status --porcelain -- src scripts contracts pyproject.toml)" ]; then
    echo "⚠ 커밋 안 한 변경이 있음 — HEAD($(git rev-parse --short HEAD)) 만 보냄"
fi
echo "→ $HOST:$ROOT/src  ($(git rev-parse --short HEAD))"
git archive --format=tar HEAD | ssh "$HOST" "rm -rf $ROOT/src && mkdir -p $ROOT/src && tar -x -C $ROOT/src"
ssh "$HOST" "sh $ROOT/src/scripts/agentnet/setup.sh $ROOT $NETWORK"

# 선택: 등록·금고 연결까지 (이미 등록돼 있으면 건너뜀)
#   REGISTER_NAME="my test stoner" VAULT=0x… sh scripts/agentnet/push.sh my-test-host
if [ -n "${REGISTER_NAME:-}" ]; then
    ssh "$HOST" "$ROOT/an net whoami | grep -q '^agentRef  : eip155' || $ROOT/an net register --name '$REGISTER_NAME'"
fi
if [ -n "${VAULT:-}" ]; then
    ssh "$HOST" "$ROOT/an net vault $VAULT"
fi
ssh "$HOST" "$ROOT/an net whoami | head -2"
