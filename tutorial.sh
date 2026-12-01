#!/bin/sh
# stoner 튜토리얼: 온보딩 안내 프롬프트를 보이지 않는 지시문으로 넣어 Claude Code 또는 Codex 세션을 엶. stoner 를 설치하기 전에도 쓸 수 있음.
#   tutorial.sh [claude|codex]   (없으면 설치된 것 중 claude → codex 순)
# 언어: STONER_LANG > stoner 설정 lang > 시스템 LANG(ko 로 시작하면 한국어) 순
set -e
SRC=$(cd "$(dirname "$0")" && pwd)
AGENT=${1:-}
if [ -z "$AGENT" ]; then
  for a in claude codex; do command -v "$a" >/dev/null 2>&1 && { AGENT=$a; break; }; done
fi
case "$AGENT" in
  claude|codex) command -v "$AGENT" >/dev/null 2>&1 || { echo "$AGENT 명령을 찾을 수 없음"; exit 1; } ;;
  "") echo "Claude Code(claude) 또는 Codex(codex) 가 필요함"; exit 1 ;;
  *) echo "사용법: tutorial.sh [claude|codex]"; exit 1 ;;
esac
LANG_CODE=${STONER_LANG:-}
if [ -z "$LANG_CODE" ] && command -v stoner >/dev/null 2>&1; then
  LANG_CODE=$(stoner config get lang 2>/dev/null | awk '$1=="lang" && $2!="-" {print $2}')
fi
if [ -z "$LANG_CODE" ]; then
  case "${LC_ALL:-${LANG:-}}" in ko*) LANG_CODE=ko ;; *) LANG_CODE=en ;; esac
fi
if [ "$LANG_CODE" = ko ]; then LANG_NAME="한국어"; SUFFIX=".ko"; START="stoner 튜토리얼 시작할게요"
else LANG_NAME="English"; SUFFIX=""; START="Let's start the stoner tutorial"; fi
PROMPT=$(sed -e "s#{{SRC}}#$SRC#g" -e "s#{{LANG_NAME}}#$LANG_NAME#g" -e "s#{{README_SUFFIX}}#$SUFFIX#g" "$SRC/tutorial/prompt.md")
# 안내 프롬프트는 대화에 보이지 않는 지시문으로 넣고, 화면에는 짧은 첫 메시지만 보임
if [ "$AGENT" = claude ]; then
  exec claude --append-system-prompt "$PROMPT" "$START"
fi
# Codex: -c 값은 TOML 로 읽으므로 JSON 문자열로 감쌈 (TOML 기본 문자열과 호환, 여러 줄·따옴표 그대로)
VALUE=$(printf '%s' "$PROMPT" | "${STONER_TUTORIAL_PYTHON:-python3}" -c 'import json,sys; print(json.dumps(sys.stdin.read(), ensure_ascii=False))')
exec codex -c "developer_instructions=$VALUE" "$START"
