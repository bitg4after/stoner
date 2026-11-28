#!/bin/sh
# stoner 설치: ~/.stoner (STONER_HOME) 에 실행 환경을 만들고 stoner setup 실행. 여러 번 실행해도 됨.
#   ~/.stoner/venv  Python 실행 환경 (이 소스를 -e 로 설치, Rust 스캐너도 여기 bin/)
#   ~/.stoner/data  DB·report·로그·설정 백업
#   ~/.stoner/src   이 소스 폴더로 가는 링크
# 밖에 두는 것은 PATH 용 링크 ~/.local/bin/stoner 하나 (setup 이 만듦). 인자는 stoner setup 으로 넘김 (예: --root ~/code)
set -e
SRC=$(cd "$(dirname "$0")" && pwd)
if [ -n "$STONER_HOME" ]; then
  # 다른 위치를 줬을 때만 검사: 소스·git 레포 안이면 정리(stoner clean·git clean)에 같이 지워질 수 있고, 임시 폴더는 재부팅 때 사라짐
  mkdir -p "$STONER_HOME"; STONER_HOME=$(cd "$STONER_HOME" && pwd -P)
  case "$STONER_HOME/" in
    "$SRC"/*|/tmp/*|/private/tmp/*|/var/folders/*|/private/var/folders/*)
      echo "STONER_HOME=$STONER_HOME 은 쓸 수 없음 (소스 폴더 안이거나 임시 폴더) → 기본값 ~/.stoner 를 권장"; exit 1 ;;
  esac
  if git -C "$STONER_HOME" rev-parse --git-dir >/dev/null 2>&1; then
    echo "STONER_HOME=$STONER_HOME 은 git 레포 안임 → 레포 정리 때 같이 지워질 수 있어서 기본값 ~/.stoner 를 권장"; exit 1
  fi
fi
STONER_HOME=${STONER_HOME:-$HOME/.stoner}
echo "설치 위치: $STONER_HOME (기본값 권장. 바꾸려면 STONER_HOME=<폴더> 로 다시 실행)"
command -v uv >/dev/null 2>&1 || { echo "uv 가 필요함: https://docs.astral.sh/uv/getting-started/installation/"; exit 1; }
uv venv --quiet --allow-existing --python ">=3.12" "$STONER_HOME/venv"
uv pip install --quiet --python "$STONER_HOME/venv/bin/python" -e "$SRC"
[ "$STONER_HOME" = "$HOME/.stoner" ] || export STONER_HOME  # 기본값이 아닐 때만 setup 에 넘김 (hook 은 .stoner-home 표시로 찾음)
exec "$STONER_HOME/venv/bin/stoner" setup "$@"
