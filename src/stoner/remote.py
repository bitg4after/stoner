"""권한 확인·질문 대기를 채널(Telegram)에서 원격으로 해소. 규격: docs/spec/remote-answer-v1.md

- hook-notify (Claude hook, Python 전용, 결정을 내리지 않고 바로 끝남)
  - PermissionRequest: 무슨 도구·명령인지 기록만 (컴퓨터 화면에는 평소처럼 확인 창)
  - Notification: 확인 창이 6초 넘게 그대로(permission_prompt)거나 입력을 기다리면 채널로 보낼 차례에 넣음
- stoner listen: 보낼 차례인 것을 버튼과 함께 채널로 보내고, 버튼·답장을 받으면 확인 뒤 그 세션 터미널(cmux 탭·herdr pane·Orca 터미널)에 키를 넣음
  살아 있는 dispatcher 가 있으면 먼저 dispatcher 에 넘기고, dispatcher 가 채널 글에 --ask 로 붙이면 그 글 아래에 버튼을 담
위험한 명령(삭제·push·권한·비밀값 등)은 버튼을 달지 않고 컴퓨터에서 직접 하라고만 안내함 (내용도 가림)."""
import hashlib
import html
import json
import os
import re
import secrets
import sys
import time
from pathlib import Path

from stoner import actkind, adapters, dangerbrief, i18n, runask, store
from stoner.channels import split_text
from stoner.proc import run

_EN = {
    **actkind.EN,
    "⚠️ 종류: {kinds}": "⚠️ Kind: {kinds}",
    "❔ 종류를 알아보지 못함: 명령을 읽고 눌러 주세요": "❔ Kind not recognized: read the command before you press",
    "listen 에 답을 넘기지 못함 — 탭 확인 창에서 답해 주세요": "Could not hand the answer to listen — answer in the tab's prompt",
    "⌛ 만료 — 작업 세션이 더 기다리지 않음. 탭 확인 창에서 답해 주세요":
        "⌛ Expired — the working session stopped waiting. Answer in the tab's prompt",
    "작업 세션이 답을 기다리는 중 — {sec}초 안에 답이 없으면 탭 확인 창으로 넘어감":
        "The working session is waiting for this answer — after {sec} seconds without one it moves to the tab's prompt",
    "새 확인 버튼을 보냄": "A fresh confirmation button follows",
    "🔐 {name} 권한 확인": "🔐 {name} needs permission",
    "❓ {name} 질문": "❓ {name} asks",
    "💬 {name} 입력 대기": "💬 {name} is waiting for input",
    "도구: {tool}": "Tool: {tool}",
    "🛑 디스패처 확인 창 멈춤 — 답할 때까지 채널 요청이 처리되지 않음":
        "🛑 The dispatcher is stuck at this prompt — channel requests wait until it is answered",
    "⚠️ 위험 작업({kind}) — 원격으로는 답할 수 없음 (내용 가림·버튼 없음). 컴퓨터에서 직접 확인해 주세요":
        "⚠️ Risky action ({kind}) — cannot be answered remotely (details hidden, no buttons). Please answer on the computer",
    "⌛ 만료 — /pending 을 보내면 창이 아직 열려 있을 때 새 버튼을 받음":
        "⌛ Expired — send /pending to get new buttons while the prompt is still open",
    "⌛ 만료 — 창은 아직 열려 있음. /pending 으로 새 버튼": "⌛ Expired — prompt still open. /pending for new buttons",
    "⌛ {name} 확인 버튼 만료 — 창은 아직 열려 있음. /pending 을 보내면 새 버튼을 받음 (컴퓨터에서 답해도 됨)":
        "⌛ {name}: buttons expired but the prompt is still open. Send /pending for new buttons (or answer on the computer)",
    "{token}: 위험 작업·긴 명령은 원격으로 답할 수 없음 — 컴퓨터에서만":
        "{token}: risky actions and long commands cannot be answered remotely — computer only",
    "{token}: 창이 이미 닫힘 (그 세션이 다음으로 넘어감)": "{token}: the prompt is already closed (the session moved on)",
    "{token}: 세션 터미널을 몰라 버튼을 줄 수 없음 — 컴퓨터에서 확인":
        "{token}: session terminal unknown, so no buttons — answer on the computer",
    "{token}: 화면에 그 창이 없음": "{token}: that prompt is not on screen",
    "내용 모름": "unknown",
    "⚠️ {name}: 위험 작업({kind}) — 승인 전용 대화의 /run 코드로 답함":
        "⚠️ {name}: risky action ({kind}) — answer with the /run code in the approval conversation",
    "⚠️ 위험 작업({kind}) — 내용 가림·버튼 없음. 내용과 승인 코드는 사용자 승인 전용 대화로 보냄 "
    "(사용자가 거기서 /run 코드로 허용·거부) — 사용자에게는 이 안내 문장만 알릴 것":
        "⚠️ Risky action ({kind}) — details hidden, no buttons. The details and an approval code went to the user's "
        "approval conversation (the user allows or denies there with the /run code) — tell the user only this notice",
    "⚠️ {name}: 위험 작업({kind}) — 원격으로 답할 수 없음. 컴퓨터에서만":
        "⚠️ {name}: risky action ({kind}) — cannot be answered remotely. Computer only",
    "⏳ {name}: 곧 버튼 보냄 — {what}": "⏳ {name}: buttons on the way — {what}",
    "⚠️ {name}: {why}": "⚠️ {name}: {why}",
    "🔁 {name}: 새 버튼 보냄 — {what}": "🔁 {name}: new buttons sent — {what}",
    "열린 확인 창 없음": "No open permission prompts",
    "화면에서 같은 질문과 보기를 확인할 수 없음 — 컴퓨터에서 답해 주세요":
        "Could not verify the same question and options on screen — answer on the computer",
    "{old}: 버튼이 만료돼 새 token {new} 으로 다시 발급함": "{old}: buttons had expired — reissued as token {new}",
    "세션 터미널(cmux 탭·herdr pane·Orca 터미널)을 몰라 버튼 없음 — 컴퓨터에서 확인해 주세요":
        "Session terminal (cmux tab, herdr pane or Orca terminal) unknown, so no buttons — please answer on the computer",
    "버튼은 {min}분 동안 한 번만 쓸 수 있음": "Buttons work once, for {min} minutes",
    "이 메시지에 답장하면 그 세션 입력창에 넣고 보냄": "Reply to this message to type it into that session",
    "이 스레드에 답글을 달면 그 세션 입력창에 넣고 보냄": "Reply in this thread to type it into that session",
    "허용": "Allow", "거부": "Deny",
    "✅ 허용함": "✅ Allowed", "🚫 거부함": "🚫 Denied", "✅ 보냄: {label}": "✅ Sent: {label}",
    "⌛ 만료": "⌛ Expired", "✅ 컴퓨터에서 처리됨": "✅ Handled on the computer",
    "다른 곳에서 이미 답함 — 확인창이 남아 있으면 잠시 뒤 다시 답하세요": "Already answered elsewhere — if the prompt is still open, answer again in a moment",
    "이미 처리됐거나 만료됨": "Already handled or expired",
    "다른 대화의 버튼": "Button from another chat",
    "그 세션이 이미 다음으로 넘어감": "That session has already moved on",
    "화면에 확인 창이 없음": "No dialog on screen",
    "세션 터미널을 모름": "Session terminal unknown",
    "그 세션의 터미널을 찾지 못함 — 컴퓨터의 탭에서 답해 주세요": "The terminal of that session was not found — answer in its tab on the computer",
    "거부를 보냈지만 확인창이 아직 열려 있음 — 탭에서 확인하세요": "The denial was sent, but the prompt is still open. Check the tab",
    "거부를 보냈지만 창이 닫혔는지 화면을 읽지 못함 — 탭에서 확인하세요": "The denial was sent, but the screen could not be read to see whether the prompt closed. Check the tab",
    "이 터미널에는 이 창의 거부 키(ctrl+x d)를 보낼 수 없음 — 탭에서 거부해 주세요": "This terminal cannot take the denial keys of this prompt (ctrl+x d). Deny it in the tab",
    "키 입력 실패": "Key input failed",
    "키 입력 결과를 모름 — 컴퓨터에서 확인": "Key input result unknown — check on the computer",
    "입력함 → {name}": "Typed into {name}",
    "입력 못 함 (쓰던 글이나 확인 창이 있음)": "Could not type (draft or dialog open)",
    "입력 못 함 (그 세션 화면을 못 찾음)": "Could not type (session screen not found)",
    "계획 승인": "Plan approval",
    "자리 비움 중 — {min}분 안에 답이 없으면 거부": "Away mode — denied if there is no answer within {min} min",
    "⏳ {name}: Codex 승인 대기 — 컴퓨터에서 확인":
        "⏳ {name}: waiting for Codex approval — respond in the Codex prompt",
    "⏳ {name}: Codex 확인 창에서 승인 대기 — 사용자가 컴퓨터에서 답해야 함 (stoner 로는 답할 수 없음, 상태는 /pending)":
        "⏳ {name}: waiting in a Codex approval prompt — the user must answer at the computer "
        "(it cannot be answered through stoner; see /pending)",
    "⏳ {name}: Codex 승인 대기":
        "⏳ {name}: waiting for Codex approval",
    " (탭: {place})": " (tab: {place})",
    "⚠️ {name}: Codex 승인 대기 — 열린 탭 없음. 끝나지 않은 일({ids})은 dispatcher 가 다른 세션에 다시 배정해야 함":
        "⚠️ {name}: waiting for Codex approval — no open tab. The dispatcher has to reassign its unfinished work ({ids})",
    "🔁 {name}: 위험 작업({kind}) — 승인 전용 대화로 새 코드를 보냄 (그 대화에 다른 사람이 있으면 보내지 않음)":
        "🔁 {name}: risky action ({kind}) — sending a new code to the approval conversation (not if anyone else is in it)",
    "새 승인 코드를 승인 전용 대화로 보냄": "A new approval code went to the approval conversation",
    "⚠️ 위험 작업({kind}) — 자리 비움 중이라 거부함. 돌아와서 다시 요청해 주세요":
        "⚠️ Risky action ({kind}) — denied while away. Ask again when you are back",
    "자리 비움 중이라 위험 작업({kind})은 원격으로 허용하지 않음. 사용자가 돌아온 뒤 다시 요청할 것":
        "Risky action ({kind}) is not allowed remotely while the user is away. Ask again after they are back",
    "자리 비움 중 {min}분 동안 답이 없어 거부함": "Denied: no answer within {min} min while the user is away",
    "사용자가 원격으로 거부함": "The user denied this remotely",
    "⌛ 답이 없어 거부함": "⌛ No answer — denied",
    "자리 비움 해제 — 컴퓨터에서 확인": "Away mode off — answer on the computer",
    "명령이 길어 전체를 못 보여 줌 — 컴퓨터에서 확인해 주세요": "Too long to show in full — please answer on the computer",
    "에이전트 설명: {desc}": "Agent's description: {desc}",
    "긴 명령": "long command", "허용 목록 밖": "not on the allow list",
    "화면의 확인 창이 이 요청인지 확인하지 못해 보내지 않음 — 탭에서 확인하세요":
        "Not sent: could not confirm that the dialog on screen is for this request — check it in the tab",
    " (/pending 으로 지금 열린 창의 버튼을 받을 수 있음)": " (/pending gives you a button for the dialog that is open now)",
    "⚠️ 위험 작업({kind}) — 원격으로 허용하지 않음. 확인 창을 거부로 닫지 못함 — 컴퓨터에서 확인해 주세요":
        "⚠️ Risky action ({kind}) — not allowed remotely. The dialog could not be denied. Check it on the computer",
    "⚠️ 위험 작업({kind}) — 원격으로 허용하지 않음. 확인 창은 이미 닫혀 있음":
        "⚠️ Risky action ({kind}) — not allowed remotely. Its dialog is already closed",
    "그 창일 수 있는 다른 요청이 열려 있어 보내지 않음 — 탭에서 확인하세요":
        "Not sent: another open request could be the one on screen — check it in the tab",
    "이 도구의 확인 창은 원격으로 허용할 수 없음 — 허용은 탭에서": "This tool cannot be allowed remotely — allow it in the tab",
    "삭제": "delete", "push·merge": "push·merge", "강제": "force", "권한·시스템": "privilege·system",
    "비밀값": "secret", "원격 실행": "remote exec", "종료": "kill",
    "권한 확인": "permission", "질문": "question", "입력 대기": "input wait",
    "[원격 질문 · {kind}] {name} · token {token}": "[remote ask · {kind}] {name} · token {token}",
    "보기: {options}": "Options: {options}",
    "⚠️ 위험 작업({kind}) — 내용 가림·버튼 없음. 원격으로 답할 방법 없음 (컴퓨터에서만) — 사용자에게는 이 안내 문장만 알릴 것":
        "⚠️ Risky action ({kind}) — details hidden, no buttons. No way to answer remotely (computer only) — "
        "tell the user only this notice",
    "명령이 길어 버튼 없음 (컴퓨터에서 확인)": "Too long, so no buttons (answer on the computer)",
    "⚠️ 위험 패턴({kind}) — 원격 승인 세션 중이라 버튼으로 답함 (/revoke 로 끝냄)":
        "⚠️ Risky pattern ({kind}) — answered with buttons during the remote approval session (/revoke ends it)",
    "이 버튼으로는 허용할 수 없음 (보낸 뒤 요청이 바뀌었거나 listen 이 다시 뜸). /pending 으로 새 버튼을 받아 주세요":
        "This button can no longer allow it (the request changed after the message, or listen restarted). Send /pending for new buttons",
    "⚠️ {name}: 위험 작업({kind}) — 화면의 창이 이 요청인지 확인하지 못함. 컴퓨터에서 확인해 주세요":
        "⚠️ {name}: risky action ({kind}) — could not tell whether the prompt on the screen is this one. Check on the computer",
    "명령을 올리지 못해 버튼을 내림 — 컴퓨터에서 확인해 주세요":
        "The command could not be posted, so the buttons were removed — check on the computer",
    "🙈 비밀값 {n}군데를 가림. [허용]을 누르면 한 번 더 확인함": "🙈 {n} secret(s) hidden. Allow asks once more",
    "⚠️ 가린 곳 안에서도 명령이 실행될 수 있음": "⚠️ A command may also run inside a hidden part",
    "→ 밖이면 이 봇과의 1:1 대화에 아무 말이나 보낸 뒤 /pending 을 보내면 버튼을 받음":
        "→ Away from the computer: send any message to this bot in the 1:1 chat, then /pending, to get buttons",
    "📄 {name} 요청 전체 ({n}자) — 아래 답글에 이어짐": "📄 {name} full request ({n} chars) — continued in the replies below",
    "전체 내용은 바로 위 글(과 그 답글)에 있음 — 확인하고 누를 것":
        "The full request is in the message just above (and its replies) — read it before pressing",
    "→ 사용자에게 짧게 알리고 `stoner send --to channel:{channel} --ask {token} \"...\"` 로 버튼을 붙일 것. "
    "승인은 사용자가 버튼을 눌러야만 됨":
        "→ Tell the user briefly and attach the buttons with `stoner send --to channel:{channel} --ask {token} \"...\"`. "
        "Only the user's button press approves",
    "→ `--ask {token}` 로 질문을 붙일 것. 사용자가 그 질문 글에 답장하면 `stoner remote answer {token} <답> --ref <답 메시지 id>`":
        "→ Attach the question with `--ask {token}`. If the user replies to that question message, "
        "use `stoner remote answer {token} <answer> --ref <answer message id>`",
    "보기 답은 같은 대화에서 해당 질문 글에 답장한 메시지여야 함":
        "A choice answer must reply to that question message in the same conversation",
    "글로 답하려면 이 질문에 보기 번호 또는 이름만 답장해 주세요":
        "To answer in text, reply to this question with just the option number or label",
    "→ --ask 없이 답에 필요한 내용까지 요약해 알리고, 사용자가 글로 답하면 `stoner remote answer {token} <답> --ref <답 메시지 id>`":
        "→ Summarize it with what the user needs to answer, without --ask; when the user answers in text, "
        "`stoner remote answer {token} <answer> --ref <answer message id>`",
    "버튼이 만료돼도 창이 아직 열려 있으면 같은 --ask {token} 로 새 버튼이 발급됨 (사용자는 /pending 으로도 받음)":
        "If the buttons expire while the prompt is still open, the same --ask {token} issues new ones "
        "(the user can also send /pending)",
    "--ask 는 채널로 보내는 글에만": "--ask only works on messages to a channel",
    "없는 token: {token}": "unknown token: {token}",
    "{token}: 이미 채널로 보냈거나 처리됨": "{token}: already sent to the channel or handled",
    "{token}: 버튼은 stoner 가 이미 보냈거나 곧 보냄 → 이 글에는 붙이지 않음. 사용자가 못 받았다고 하면 --ask 를 한 번 더 쓸 것":
        "{token}: stoner has sent the buttons or is about to → not attached to this message. If the user did not get them, use --ask once more",
    "→ 버튼은 stoner 가 사용자에게 이미 보냄. 따로 알리거나 --ask 를 붙이지 말 것. 사용자가 못 받았다고 하면 "
    "`stoner send --to channel:{channel} --ask {token} \"...\"` 로 새 버튼을 보냄":
        "→ stoner already sent the buttons to the user. Do not announce it or attach --ask. If the user did not get them, "
        "`stoner send --to channel:{channel} --ask {token} \"...\"` sends new ones",
    "⚠️ stoner 가 버튼을 바로 보내려다 실패함 (갔는지 모름)": "⚠️ stoner tried to send the buttons itself and failed (they may have arrived)",
    "권한 확인은 사용자가 버튼으로만 답함 — --ask 로 버튼을 붙일 것":
        "Permission prompts are answered only by the user's button — attach buttons with --ask",
    "--ref 는 질문을 넘긴 뒤 사용자가 채널로 직접 보낸 메시지여야 함":
        "--ref must be a message the user sent on the channel after the ask was forwarded",
    "보기 답은 --ref 메시지에 적힌 하나의 보기 번호 또는 이름과 같아야 함":
        "The answer must match the single option number or label in the --ref message",
    "입력 대기 답은 사용자가 쓴 말 그대로 (--ref 메시지 안에 있어야 함)":
        "An input-wait answer must be the user's own words (found in the --ref message)",
    "dispatcher 판단": "dispatcher judgment",
    "Codex hook 이 기록한 대기 명령과 화면 명령이 같지 않음 (화면에 명령 전체가 안 보이거나 기록 없음) — 컴퓨터에서 확인":
        "The screen command does not match the pending command recorded by the Codex hook (not fully visible or "
        "not recorded) — answer on the computer",
    "명령 안에 확인창 머리글·보기 모양 줄이 있어 원격 승인 대상 아님 — 컴퓨터에서 확인":
        "The command contains prompt header or option shaped lines, so it cannot be approved remotely — answer on the computer",
    "escalate 는 dispatcher 세션만 쓸 수 있음": "Only the dispatcher session can escalate",
    "그 cmux 탭에서 도는 Codex 세션을 찾지 못함: {surface}": "No Codex session found running in cmux tab {surface}",
    "그 탭 화면에서 Codex 명령 확인창을 찾지 못함 (명령 실행 확인창만 올릴 수 있음)":
        "No Codex command approval prompt found on that tab (only command-run prompts can be escalated)",
    "명령에 비밀값 모양·숨은 문자가 있어 원격 승인 대상 아님 — 컴퓨터에서 확인":
        "The command contains a secret-like value or hidden characters, so it cannot be approved remotely — answer on the computer",
    "이미 올림 (token {token})": "Already escalated (token {token})",
    "올림 (token {token}) — listen 이 승인 전용 대화로 보냄 (사용자가 /run 코드·버튼으로 허용·거부)":
        "Escalated (token {token}) — listen sends it to the approval conversation (the user allows or denies with "
        "the /run code or buttons)",
    "화면의 확인창이 올린 때와 다름": "The prompt on screen differs from the escalated one",
    "확인창 선택이 '한 번 허용' 에 있지 않음 — 컴퓨터에서 확인":
        "The prompt's selection is not on 'allow once' — answer on the computer",
}
t = i18n.translator(_EN)

ENABLED = "remote_answer"           # off 면 채널로 안 보냄
AWAY = "remote_away"                # on 이면 자리 비움: PermissionRequest hook 이 채널 답을 기다렸다가 결정을 돌려줌
AWAY_POLICY = "remote_away_policy"  # safe(기본): 자리 비움 중 원격 허용은 safe() 에 맞는 것만 · legacy: 위험 패턴만 거름
SAFE_COMMANDS = "remote_safe_commands"  # safe() 가 허용할 읽기 전용 명령 추가 (쉼표로, 예: "make lint,npm test")
AWAY_HOOK_TIMEOUT = 660             # 설치하는 PermissionRequest hook timeout (초). 기다림은 이보다 AWAY_MARGIN 짧게
AWAY_MARGIN = 30.0
AWAY_POLL = 1.0
HOOK_AGENTS = ("claude", "codex")
TTL_KEY = "remote_answer_ttl_sec"
TTL = 600.0                         # 버튼 유효 시간
QUESTION_TTL = 3600.0               # 답장으로 입력할 수 있는 시간
STALE_SLACK = 1.0                   # 기록 시각과 hook 활동 시각의 오차
SUMMARY_MAX = 1500
FULL_MAX = 10000                    # 이보다 길면 전체를 채널로 보내지 않음 (글 여러 개로 도배) → 버튼 없음
FULL_PART = 2500                    # 전체 내용을 나눠 보낼 때 한 글 크기 (Slack section 상한 3000 아래)
TRANSCRIPT_TAIL = 256 * 1024
# buttons(기본, 2026-12-24 사용자 결정): 버튼으로 답하는 권한 확인만 채널로 바로, 나머지는 살아 있는 dispatcher 를 거침
# on: 모두 거침 (전의 기본) · off: 모두 바로 (권한 확인·질문·알림)
VIA_DISPATCHER = "remote_via_dispatcher"
VIA_DEFAULT = "buttons"
RELAY_MAX = "remote_relay_max_sec"  # 버튼으로 답하는 권한 확인을 dispatcher 가 이만큼 붙들고 있으면 stoner 가 대신 보냄. 0(기본)이면 끔
LATE_ASK = 120.0                    # 대신 보낸 뒤 이 안에 처음 온 --ask 는 그것을 모르고 보낸 것으로 봄 → 버튼을 또 만들지 않음
FORWARD_WAIT = 120.0                # dispatcher 가 넘긴 질문을 이만큼 안 가져가면 채널로 바로 보냄
# 창이 아직 열려 있으면 버튼을 다시 줄 수 있는 상태. stale(컴퓨터에서 처리됨·다음으로 넘어감으로 닫음)도: 그렇게 닫은
# 판정이 틀렸고 창이 실제로 열려 있으면(reissue 가 _moved_on·화면을 다시 봄) 답이 안 들어간 채로 남지 않게 다시 물음
# failed: 채널이 끊겨 버튼 글을 못 올림(갔는지 모름)
REISSUABLE = ("recorded", "forwarded", "sent", "expired", "stale", "failed")
PENDING_WINDOW = 86400.0            # /pending 이 보는 기간
CODEX_WORKER = "codex-worker"       # status only, including legacy rows created with this mode
HOOK = "hook"                       # PreToolUse hook 이 답을 기다리는 요청 (hookdecide.MODE)

# 위험 패턴 → 이름. 하나라도 맞으면 버튼 없음·내용 가림
DANGER = [
    ("삭제", re.compile(r"(^|[\s;&|(`])(rm|rmdir|unlink|shred|srm)\s|git\s+(clean|branch\s+-D|stash\s+drop)|"
                       r"\bdrop\s+(table|database|schema)\b|\bdelete\s+from\b|\btruncate\b|-delete\b|\bmkfs|\bdd\s+if=",
                       re.I)),
    # 하위 명령은 낱말 전체만 (merge-base·merge-tree 같은 읽기 명령 제외), git -C <경로>·-c k=v 같은 앞 옵션도 건너뜀
    ("push·merge", re.compile(r"git(?:\s+(?:-[Cc]\s+\S+|-{1,2}(?![Cc]\s)\w[\w-]*(?:=\S+)?))*\s+"
                              r"(?:(?:push|merge|rebase|reset|restore)(?![\w-])|checkout\s+--)|"
                              r"gh\s+(pr|repo|release)\s+(merge|delete|close|create)|gh\s+api\b", re.I)),
    ("강제", re.compile(r"--force\b|--force-with-lease|--no-verify|--hard\b", re.I)),
    ("권한·시스템", re.compile(r"(^|[\s;&|(`])(sudo|su|chmod|chown|launchctl|defaults\s+write|security|crontab|"
                             r"systemctl|diskutil|csrutil)\b", re.I)),
    # token: 열 이름 나열(SELECT token, …)·tokenizer 는 빼고 값·변수·옵션 꼴만 (GITHUB_TOKEN·--token·token=…)
    ("비밀값", re.compile(r"(?<![a-z])tokens?(?![a-z])(?!\s*[,)])(?!\s+(?:from|as)\b)|secret|passw|api[_-]?key|private[_-]?key|credential|\.env\b|\.ssh|id_rsa|keychain|"
                        r"\.pem\b|\.netrc|aws_|bearer", re.I)),
    ("원격 실행", re.compile(r"(curl|wget)[^|]*\|\s*(ba|z)?sh\b|\beval\b", re.I)),
    ("종료", re.compile(r"(^|[\s;&|(`])(kill|pkill|killall|shutdown|reboot)\b", re.I)),
]
DIALOG_MARKS = ("Do you want", "Would you like", "proceed?")  # Claude 확인 창 문구
DIALOG_TYPES = ("permission_prompt", "elicitation_dialog")  # 창이 떠 있다는 Notification (idle_prompt 는 쉬는 중이라 아님)
# 새 Claude 권한 창은 '하고 싶나요' 문구 없이 단축키 줄만 보임. 12-20 실측 두 가지:
#  - 'ctrl+x y this session · ctrl+x o once · ctrl+x d deny' 가 화면 맨 끝 (좁으면 줄바꿈)
#  - v2.1.353 auto mode 거부 카드: '╰ ctrl+x y always · ctrl+x o once · ctrl+x d deny · Learn more' 아래에
#    입력창(─ 줄 · ❯ · ─ 줄)과 상태줄 1~2줄
_DIALOG_FOOTER = re.compile(r"ctrl\+x y (?:this session|always) · ctrl\+x o once · ?ctrl\+x d deny(?: · learn more)?", re.I)
DIALOG_BOTTOM_LINES = 15
DIALOG_LINES = 200  # 바뀌는 줄이 많은 파일 고치기 창은 한 화면보다 긺
_BOX = "│┃|╭╰╮╯"
# 예전 Claude·Codex 창 문구. 'Press enter to confirm' 은 Codex 창에만 나오는 줄이라 그것만으로 창
_DIALOG_QUESTION_MARKS = DIALOG_MARKS
_DIALOG_SELF_MARKS = ("Press enter to confirm",)
# 창의 보기 줄 (❯ 1. Yes · › 1. Yes, proceed · 2. No) — 끝난 답변 속 'Would you like …?' 와 창을 가름
_DIALOG_OPTION = re.compile(r"^(?:[❯›>]\s*)?[1-9][.)]\s+\S")
_INPUT_RULE = re.compile(r"^[─━]{10,}")  # 입력창 위아래 가로줄 (오른쪽에 세션 제목이 붙기도 함)
STATUS_LINES = 3  # 입력창 아래 상태줄 (statusLine · 모드 줄)


def _input_line(line: str) -> bool:
    """대화 입력창 줄 (❯ · > 뒤 빈칸이나 입력 중인 글). 창의 보기 줄(❯ 1. Yes)은 아님."""
    return bool(re.match(r"^[❯>](?:\s|$)", line)) and not _DIALOG_OPTION.match(line)


def _input_box(lines: list[str]) -> bool:
    """lines 가 입력창 아래쪽 화면: 입력 줄(위 가로줄은 있어도 없어도, 여러 줄 입력이면 아래 가로줄까지) 뒤 상태줄 STATUS_LINES 줄 이하."""
    i = next((k for k, line in enumerate(lines) if _input_line(line)), None)
    if i is None or any(not _INPUT_RULE.match(x) for x in lines[:i]):
        return False
    rest = lines[i + 1:]
    # 여러 줄 입력: 입력 줄 아래 가로줄까지는 쓰는 중인 글. 가로줄 뒤만 상태줄
    rule = next((k for k, line in enumerate(rest) if _INPUT_RULE.match(line)), None)
    if rule is not None:
        rest = rest[rule + 1:]
    return len(rest) <= STATUS_LINES


def _footer_live(lines: list[str]) -> bool:
    """단축키 줄(1~3줄로 줄바꿈돼도)이 화면 맨 끝이거나, 그 아래가 가로줄로 시작하는 입력창·상태줄뿐 (살아 있는 창).
    대화 글 속 같은 글자·바로 뒤에 맨 입력 줄만 있는 지난 창은 아님."""
    for end in range(len(lines) - 1, -1, -1):
        for k in (1, 2, 3):
            if end - k + 1 < 0:
                break
            joined = " ".join(" ".join(lines[end - k + 1:end + 1]).split())
            if _DIALOG_FOOTER.fullmatch(joined):
                after = lines[end + 1:]
                return not after or (bool(_INPUT_RULE.match(after[0])) and _input_box(after))
    return False


def _bottom(screen: str | None) -> list[str]:
    """화면 맨 아래 DIALOG_BOTTOM_LINES 줄 (빈 줄·상자 테두리 글자 뺌)."""
    lines = [line.strip().strip(_BOX).strip() for line in (screen or "").splitlines() if line.strip()]
    return [line for line in lines[-DIALOG_BOTTOM_LINES:] if line]


def card_shown(screen: str | None) -> bool:
    """새 Claude 단축키 줄 창(auto mode 거부 카드 등)이 살아 있음. 이 창은 턴이 끝난 뒤(Stop)에도 떠 있고(12-20 실측),
    입력창이 살아 있어 Esc 가 창을 닫는다는 보장이 없음 → 거부는 화면에 적힌 ctrl+x d 로 (deny_card)."""
    return _footer_live(_bottom(screen))


def dialog_shown(screen: str | None) -> bool:
    """화면 맨 아래(빈 줄 빼고 DIALOG_BOTTOM_LINES 줄)에 확인 창이 떠 있는지 — 예전·새 Claude 형식, Codex 형식.
    hook 기록 없이 화면만으로 보는 감시(promptwatch·failover 자동 거부·lanes 대기 탭)용. 대소문자는 가리지 않음 (lanes 는 소문자 화면).
    - 새 Claude 형식: 단축키 줄이 화면 맨 끝이거나 그 아래가 입력창·상태줄뿐 (_footer_live)
    - 예전 Claude·Codex: 창 문구 줄 아래에 보기 줄(1. …)이 있어야 창. 그 아래에 입력창이 보이면 끝난 답변 속 질문·번호 목록
    - 작업 중 표시(watchdog.BUSY_MARKS): 창보다 아래에 있을 때만 작업 중 (창 위의 병렬 도구 스피너는 창을 가리지 않음,
      12-10 처럼 병렬 도구가 도는 동안 뜬 창을 놓치지 않게)"""
    from stoner import watchdog
    lines = _bottom(screen)
    if not lines:
        return False
    if _footer_live(lines):
        return True
    busy = max((i for i, line in enumerate(lines) if any(m in line.lower() for m in watchdog.BUSY_MARKS)), default=-1)
    for i in range(len(lines) - 1, busy, -1):
        low = lines[i].lower()
        if any(m.lower() in low for m in _DIALOG_SELF_MARKS):
            return True
        below = lines[i + 1:]
        if (any(m.lower() in low for m in _DIALOG_QUESTION_MARKS) and any(_DIALOG_OPTION.match(x) for x in below)
                and not any(_input_line(x) or "? for shortcuts" in x for x in below)):
            return True
    return False


def question_shown(screen: str | None) -> bool:
    """화면 맨 아래에 Claude 질문 창(AskUserQuestion)이 떠 있는지. 이 창은 확인 창 문구 없이 'Enter to select · …' 안내 줄로 끝남.
    그 아래에 입력창이 보이면 지난 글. dialog_shown 은 자동 거부의 근거라 질문 창을 넣지 않고 따로 둠."""
    lines = _bottom(screen)
    at = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].startswith("Enter to select")), None)
    return at is not None and not any(_input_line(x) for x in lines[at + 1:])


# 자리 비움 중 원격 허용이 가능한 것 (safe). 위험 패턴(DANGER)이 차단 목록이라 못 잡는 것(python -c, 스크립트 실행, 2단계)을 허용 목록으로 막음
DANGER_LONG, DANGER_UNSAFE = "긴 명령", "허용 목록 밖"
SAFE_READ_TOOLS = ("Read", "Grep", "Glob", "LS", "NotebookRead", "ExitPlanMode")
SAFE_EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
SAFE_BASH = ("ls", "cat", "head", "tail", "wc", "grep", "rg", "pwd", "git status", "git diff", "git log", "git show",
             "pytest", "uv run pytest")
_SHELL_META = re.compile(r"[;&|<>`\n]|\$\(")
_NUMBERED_CHOICE = re.compile(r"^(?:(❯|›)\s*)?([1-9][0-9]*)\.\s+(.+)$")
_SCREEN_NOISE = re.compile(r"[\s│┃╭╮╰╯─━|]+")


def away(conn) -> bool:
    return store.get_setting(conn, AWAY, "").strip().lower() in ("on", "1", "true", "yes")


def waits_on_channel(conn, sid: str, since: float) -> bool:
    """이 권한 대기를 채널에서 답할 수 있는지 (자리 비움 중 보낸 확인)."""
    return away(conn) and conn.execute(
        "SELECT 1 FROM remote_ask WHERE session_id = ? AND mode = 'away' AND created_at >= ? "
        "AND state IN ('queued', 'forwarded', 'sent') AND danger IS NULL", (sid, since)).fetchone() is not None


def enabled(conn) -> bool:
    return store.get_setting(conn, ENABLED, "on").strip().lower() not in ("off", "0", "false", "no")


def _worker_channel(conn, channel: str, thread: str | None) -> bool:
    from stoner import ingress
    if channel not in ("telegram", "slack") or not thread or not ingress.is_dm(channel, thread):
        return False
    if thread != ingress.default_thread(conn, channel) or not ingress.allowed_users(conn, channel):
        return False
    if channel == "telegram":
        return thread.isascii() and thread.isdecimal()
    if store.get_setting(conn, "slack_codex_approval_notices", "on").strip().lower() in ("off", "0", "false", "no"):
        return False
    return (
        not ingress.relay_channel(conn, channel)
        or store.get_setting(conn, ingress.RELAY_REMOTE, "off") == "on"
    )


def _queue_worker_notice(conn, sid: str, now: float, wait_key: str | None) -> None:
    # Launch bookkeeping is only used to suppress unrelated notifications. It grants no approval authority.
    if not conn.execute(
            "SELECT 1 FROM spawned_work WHERE session_id = ? AND closed_at IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM session_guard WHERE session_id = ?1) "
            "AND NOT EXISTS (SELECT 1 FROM session_role WHERE session_id = ?1 AND role NOT GLOB 'goal:?*')", (sid,)).fetchone():
        return
    if not any(_worker_channel(conn, channel, store.get_setting(conn, f"{channel}_chat", ""))
               for channel in ("telegram", "slack")):
        return
    # 대기 하나에 알림 하나: Codex 는 병렬 도구 호출마다 PermissionRequest 를 따로 보내서(수 ms 차이) 같은 대기에 두 번 옴.
    # 한 문장(INSERT ... WHERE NOT EXISTS)이라 동시에 뜬 두 hook 도 하나만 넣음
    # 빠른 재열림은 수신처에서 기존 발송을 확인하므로, 같은 대기에 들어온 새 키도 확인할 수 있게 큐에 남김.
    with conn:
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, summary, state, created_at, mode, worker_wait_key) "
                     "SELECT ?1, ?2, 'permission', '', 'queued', ?3, ?4, ?5 WHERE NOT EXISTS ("
                     "SELECT 1 FROM remote_ask r JOIN session_wait w USING (session_id) WHERE r.session_id = ?2 "
                     "AND r.mode = ?4 AND w.cleared_at IS NULL AND r.created_at >= w.since "
                     "AND (r.state = 'posting' OR (r.state = 'done' AND r.worker_notice_channel IS NOT NULL) "
                     "OR (r.state = 'queued' "
                     "AND (w.dispatcher_wait_since IS NULL OR r.worker_wait_key IS ?5))))",
                     (secrets.token_hex(8), sid, now, CODEX_WORKER, wait_key))


WAIT_SUBJECT = "codex-approval-wait"
WAIT_NOTICE_TTL = 6 * 3600
REVIEW_GRACE = 45.0


def review_wait(conn, sid, since, now):
    """Defer one dispatcher reminder while the person has this exact Codex screen open.
    This is not an answer. Never extend the grace period on refresh or on a different wait."""
    if not conn.execute(
        "SELECT 1 FROM session_wait w JOIN agent_session s USING(session_id) WHERE w.session_id=? "
        "AND w.since=? AND w.reason='permission' AND w.cleared_at IS NULL AND s.agent='codex' "
        "AND s.ended_at IS NULL AND s.continued_in IS NULL", (sid, since),
    ).fetchone():
        return False
    if conn.execute("SELECT 1 FROM event_log WHERE ts>=? AND kind='top_review' AND source='web' "
                    "AND summary=? AND json_valid(payload) AND json_extract(payload,'$.since')=?", (since, sid, since)).fetchone():
        return False
    conn.execute("INSERT INTO event_log(ts,kind,source,summary,payload) VALUES (?,'top_review','web',?,?)",
                 (now, sid, json.dumps({"since": since})))
    return True


def _codex_wait_key(payload: dict) -> str:
    # 재시도 때 바뀌는 호출 ID·설명은 빼고 같은 턴에서 같은 요청인지 확인. 원문은 저장하지 않음.
    tool = payload.get("tool_name")
    data = payload.get("tool_input", payload.get("tool_use_id"))
    if tool in ("Bash", "apply_patch") and isinstance(data, dict) and "command" in data:
        data = {name: value for name, value in data.items() if name != "description"}
    key = [payload.get("turn_id"), payload.get("cwd"), tool, data]
    return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()


def notify_dispatcher_of_waits(conn, now: float, delay: float, window: float) -> None:
    """지연 기준을 넘긴 Codex 작업 세션의 열린 승인 대기를 dispatcher 에 한 번 알림."""
    from stoner import ingress, mailbox

    candidates = (
        "SELECT w.session_id FROM session_wait w JOIN agent_session s USING (session_id) "
        "JOIN spawned_work sw USING (session_id) WHERE s.agent = 'codex' AND s.ended_at IS NULL "
        "AND s.continued_in IS NULL AND sw.closed_at IS NULL AND w.reason = 'permission' AND w.cleared_at IS NULL "
        "AND w.since <= ?1 AND w.since > ?2 AND NOT EXISTS (SELECT 1 FROM message m WHERE m.sender = w.session_id "
        "AND m.subject = ?3 AND m.created_at >= coalesce(w.dispatcher_wait_since, w.since)) "
        "AND NOT EXISTS (SELECT 1 FROM event_log e WHERE e.ts>?4 AND e.ts>=w.since "
        "AND e.kind='top_review' AND e.source='web' AND e.summary=w.session_id "
        "AND json_valid(e.payload) AND json_extract(e.payload,'$.since')=w.since)"
    )
    params = (now - delay, now - window, WAIT_SUBJECT, now - REVIEW_GRACE)
    if not conn.execute(candidates, params).fetchone():
        return
    # 잠금을 잡고 열린 대기와 이전 알림을 다시 확인. 여러 listen 회차와 대기를 푸는 훅 간 순서 경쟁 방지.
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        role = ingress.get_role(conn)
        if not role:
            return
        for (sid,) in conn.execute(candidates, params).fetchall():
            if role.session_id in store.session_chain(conn, sid):
                continue
            if mailbox._unguardable(conn, "session", role.session_id) and mailbox._guarded_send(conn, sid, now):
                continue
            mailbox.send(conn, kind="event", sender=sid, to_type="session", to_value=role.session_id, now=now,
                         subject=WAIT_SUBJECT, ttl=WAIT_NOTICE_TTL,
                         body=t("⏳ {name}: Codex 확인 창에서 승인 대기 — 사용자가 컴퓨터에서 답해야 함 "
                                "(stoner 로는 답할 수 없음, 상태는 /pending)", name=_name(conn, sid)))


def cancel_worker_notices(conn) -> None:
    """Discard queued notices and invalidate any legacy buttons at listener lifecycle boundaries."""
    with conn:
        conn.execute("UPDATE remote_ask SET state = CASE WHEN state IN ('queued', 'posting') THEN 'stale' "
                     "ELSE 'cancelled' END WHERE mode = ? AND state IN ('queued', 'posting', 'forwarded', 'sent')",
                     (CODEX_WORKER,))


def ttl(conn) -> float:
    try:
        return max(30.0, float(store.get_setting(conn, TTL_KEY, "") or TTL))
    except ValueError:
        return TTL


def live_dispatcher(conn, live=None) -> str | None:
    """권한 확인·질문·알림을 먼저 받을 dispatcher 세션. 설정 off·없음·죽음이면 None.
    Claude dispatcher 는 Claude 계정이 막혀 있으면 None."""
    if store.get_setting(conn, VIA_DISPATCHER, VIA_DEFAULT).strip().lower() in ("off", "0", "false", "no"):
        return None
    from stoner import account, ingress
    role = ingress.get_role(conn)
    if not role or not ingress.is_alive(conn, role.session_id, live):
        return None
    if account.tracks_session(conn, role.session_id) and account.blocked(conn):
        return None
    return role.session_id


SECRET = "비밀값"


def danger(text: str, command: str | None = None) -> str | None:
    """위험 분류 이름 (맞으면 채널 글의 내용을 가리고 버튼을 달지 않음), 없으면 None.
    command(Bash 명령)를 주면 행동 계열(삭제·push·강제·권한·원격 실행·종료)은 실제로 실행되는 글자만 봄 (shellscan strict:
    메시지 본문·따옴표 글·파일로 쓰는 heredoc 글 속 낱말로 가리지 않게). 비밀값은 판정이 아니라 채널로 새지 않게
    가리는 것이라 늘 전체 글자(명령·설명)로 봄."""
    found = dangers(text, command)
    return found[0] if found else None


def dangers(text: str, command: str | None = None) -> list[str]:
    """맞는 위험 분류 모두 (DANGER 순서)."""
    acts = secret_text = text
    if command is not None:
        from stoner import shellscan
        ran = shellscan.executed(command, strict=True, mentions=True)
        # 셸·인터프리터가 실행하는 글은 따옴표를 벗겨서도 봄 (bash -c 'rm …', echo 'rm …' | sh)
        acts = "\n".join([ran.command_text, *(re.sub(r"['\"]", " ", x) for x in ran.exec_texts)])
        secret_text = f"{text}\n{command}"
    from stoner import incident
    return [name for name, pattern in DANGER if pattern.search(secret_text if name == SECRET else acts)
            or name == SECRET and incident.hide_arguments(secret_text) != secret_text]


def classify(tool: str, data: dict, cwd: str | None, work, display: str | None = None) -> str | None:
    """권한 확인의 위험 분류 (record_permission·grant.match 가 같이 씀). danger 에서 걸린 것이 '비밀값' 하나뿐이고
    하는 일이 세션 자신의 작업 폴더 안에서 끝나면(confine) None → 일반 버튼. 비밀값 모양(토큰·주소 속 비밀번호 등)이
    실제로 들어 있으면 채널에 보이면 안 되므로 그대로 가림. work: confine.roots 로 구한 그 세션의 작업 폴더들."""
    data = data if isinstance(data, dict) else {}
    summary = summarize(tool, data)
    command = data.get("command") if tool == "Bash" and isinstance(data.get("command"), str) else None
    found = dangers(f"{display or tool}\n{summary}", command)
    if found == [SECRET] and work and _confined(tool, data, summary, cwd, work):
        return None
    return found[0] if found else None


def _confined(tool: str, data: dict, summary: str, cwd: str | None, work) -> bool:
    from stoner import confine
    from stoner.channels import redact
    if runask.mask(summary) != summary or redact(summary) != summary or masks(summary):
        return False
    if tool in SAFE_EDIT_TOOLS:
        return confine.edit(tool, data, cwd, work)
    if tool == "Bash":
        return confine.bash(data.get("command"), cwd, work)
    return False


def summarize(tool: str, data: dict) -> str:
    """확인 창에서 보이는 핵심 (Bash 명령, 고칠 파일, 주소 등). Bash 설명은 에이전트가 쓴 글이라 명령 뒤에 구분해 붙임."""
    if tool == "Bash":
        cmd = str(data.get("command", ""))
        desc = data.get("description")
        return f"{cmd}\n\n{t('에이전트 설명: {desc}', desc=desc)}" if desc else cmd
    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit", "Read"):
        return str(data.get("file_path") or data.get("notebook_path") or "")
    if tool == "WebFetch":
        return str(data.get("url", ""))
    if tool == "WebSearch":
        return str(data.get("query", ""))
    if tool == "ExitPlanMode":
        return str(data.get("plan", ""))
    return json.dumps(data, ensure_ascii=False)


def safe(conn, tool: str, data: dict, work_dirs=()) -> bool:
    """자리 비움 중 원격으로 허용해도 되는 것: 읽기 도구·계획 승인, work_dirs 안 파일 편집, 메타 문자 없는 단일 읽기 전용 Bash 명령."""
    if tool in SAFE_READ_TOOLS:
        return True
    if tool in SAFE_EDIT_TOOLS:
        raw = data.get("file_path") or data.get("notebook_path")
        if not isinstance(raw, str) or not raw:
            return False
        p = os.path.realpath(os.path.expanduser(raw))
        return any(p == d or p.startswith(d.rstrip("/") + "/") for d in map(os.path.realpath, work_dirs))
    if tool != "Bash":
        return False
    cmd = str(data.get("command", "")).strip()
    if not cmd or _SHELL_META.search(cmd):
        return False
    words = cmd.split()
    extra = [c.strip() for c in store.get_setting(conn, SAFE_COMMANDS, "").split(",") if c.strip()]
    return any(words[:len(a.split())] == a.split() for a in (*SAFE_BASH, *extra))


def _ledger(conn, now: float | None, *tokens) -> None:
    """M2a dual-write: the approval read model follows these remote_ask rows (display and audit only; nothing reads
    it to answer or grant). Same transaction as the legacy write."""
    from stoner import approval
    approval.follow(conn, approval.REMOTE, tokens, now)


def _clip(text: str, n: int = SUMMARY_MAX) -> str:
    text = text.strip()
    return text if len(text) <= n else text[: n - 1] + "…"


# ---------- hook (Claude → DB) ----------

def record_permission(conn, sid: str, payload: dict, now: float, mode: str | None = None) -> str | None:
    """PermissionRequest: 확인 창에 뜰 내용을 기록. 평소(state=recorded)는 Notification 이 오면 보낼 차례가 되고,
    자리 비움(mode=away: hook 이 결정, away-key: 키 입력)은 바로 보낼 차례(queued).
    같은 확인 창을 guard(PreToolUse ask, record_guard_ask)가 방금(GUARD_MERGE_SEC 안) 기록했으면 평소는 그 행을 그대로 쓰고,
    자리 비움은 이 행으로 대신함 (Notification 이 같은 창을 두 번 올리지 않게). 더 오래된 같은 명령의 recorded 행은
    컴퓨터에서 이미 답한 지난 창이라 합치지 않음 (옛 created_at 이면 _moved_on 이 새 창을 바로 stale 로 만듦)."""
    from stoner import waittab
    key = waittab.tool_key(payload)
    real_tool, cwd = str(payload.get("tool_name") or ""), payload.get("cwd")
    cwd = cwd if isinstance(cwd, str) and cwd else None
    if key:
        prev = conn.execute("SELECT token FROM remote_ask WHERE session_id = ? AND wait_key = ? AND kind = 'permission' "
                            "AND state = 'recorded' AND mode IS NULL AND created_at >= ? AND cwd IS ? ORDER BY created_at DESC LIMIT 1",
                            (sid, key, now - GUARD_MERGE_SEC, cwd)).fetchone()
        if prev and not mode:
            return prev[0]
        if prev:
            conn.execute("UPDATE remote_ask SET state = 'skipped' WHERE token = ?", (prev[0],))
    tool = str(payload.get("tool_name") or "")
    data = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    kind, options, summary = "permission", None, summarize(tool, data)
    if tool == "AskUserQuestion":
        qs = data.get("questions") or []
        kind = "choice"
        summary = "\n\n".join(str(q.get("question", "")) for q in qs if isinstance(q, dict))
        # 버튼은 질문 하나·하나만 고르는 경우만 (여러 질문·여러 개 고르기는 화면 이동이 필요)
        if len(qs) == 1 and isinstance(qs[0], dict) and not qs[0].get("multiSelect"):
            options = [str(o.get("label", "")) for o in qs[0].get("options") or [] if isinstance(o, dict)]
    elif tool == "ExitPlanMode":
        tool = t("계획 승인")
    command = data.get("command") if tool == "Bash" and isinstance(data.get("command"), str) else None
    # 길이는 승인 대상(Bash 는 명령)만 셈: 에이전트 설명은 승인 대상이 아니라 잘려도 됨 (명령이 앞이라 잘라도 명령은 남음)
    core = (command if command is not None else summary).strip()
    truncated = len(core) > SUMMARY_MAX
    kind_danger, grant_kind, grant_root = None, None, None
    if kind == "permission":
        from stoner import confine, grant
        work = confine.roots(conn, sid, cwd)
        kind_danger = classify(real_tool, data, cwd, work, display=tool)
        if not kind_danger and not truncated and len(work) == 1:
            grant_kind = grant.category(real_tool, data, cwd, work)
            grant_root = str(work[0]) if grant_kind else None
    # 잘린 뒷부분은 휴대폰에서 안 보이므로, 전체(full_summary)를 버튼 글보다 먼저 보낼 수 있을 때만 버튼을 담 (post)
    full = _clip(summary, FULL_MAX) if truncated and len(core) < FULL_MAX else None
    if mode in ("away", "away-key") and kind == "permission" and not kind_danger:  # 자리 비움: 원격 허용은 다 보이고 허용 목록에 맞는 것만
        if truncated:
            kind_danger = DANGER_LONG
        elif store.get_setting(conn, AWAY_POLICY, "safe").strip().lower() != "legacy":
            dirs = [r[0] for r in conn.execute("SELECT worktree_path FROM session_worktree WHERE session_id = ?", (sid,))]
            if not safe(conn, real_tool, data, dirs + ([cwd] if cwd else [])):
                kind_danger = DANGER_UNSAFE
    token = secrets.token_hex(8)
    request = owner = chat = None
    if kind == "choice" and not mode:
        request = _choice_handoff(conn, sid, now)
        if request:
            origin = _choice_origin(conn, {"choice_request": request, "created_at": now})
            if not origin:
                request = ""
            elif origin[0] == "telegram":
                channel, chat, user = origin
                owner = f"{channel}:{user}"
    conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, options, danger, state, "
                 "created_at, mode, truncated, full_summary, command, grant_kind, grant_root, wait_key, "
                 "choice_request, choice_author, thread_ref, cwd, agent_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (token, sid, kind, tool, _clip(summary), json.dumps(options, ensure_ascii=False) if options else None,
                  kind_danger, "queued" if mode else "recorded", now, mode, int(truncated), full,
                  command if command is not None and len(command) <= FULL_MAX else None,
                  None if kind_danger else grant_kind, None if kind_danger else grant_root, waittab.tool_key(payload),
                  request, owner, chat, cwd, agent[:200] if isinstance(agent := payload.get("agent_id"), str) and agent else None))
    _ledger(conn, now, token)
    return token


GUARD_MERGE_SEC = 3.0  # guard(PreToolUse) 기록 → 같은 창의 PermissionRequest 는 바로 이어 옴 (둘 다 창이 뜨기 전 동기 hook)


def record_guard_ask(payload: dict, now: float) -> str | None:
    """stoner guard(PreToolUse)가 ask 를 낸 Claude 확인 창을 기록. PreToolUse 가 띄운 창에는 PermissionRequest hook 이
    오지 않을 수 있어서(문서에 없음, 실측으로 remote_ask 가 비어 작업 세션이 failover 까지 멈춤) 여기서 recorded 로 남김 →
    Notification(permission_prompt)이 평소처럼 채널·dispatcher 로 올림. PermissionRequest 도 오면 같은 행을 씀.
    키는 PermissionRequest 와 같게 도구 이름·입력(input_key) 으로 (PermissionRequest 입력에는 tool_use_id 가 없음)."""
    sid = payload.get("session_id")
    if not isinstance(sid, str) or not sid:
        return None
    conn = store.connect()
    try:
        if not enabled(conn) or not store.session_exists(conn, sid):
            return None
        agent = conn.execute("SELECT agent FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
        if not agent or agent[0] != "claude":  # Codex 는 확인 창을 화면으로만 다룸 (_queue_worker_notice)
            return None
        from stoner import waittab
        shown = {k: v for k, v in payload.items() if k != "tool_use_id"}
        # 대기를 이 창의 도구 키로 엶: 안 열면 창이 떠 있는 동안 끝난 병렬 도구의 PostToolUse 가 대기를 닫아 창이 stale
        waittab.mark(conn, sid, "permission", now, move=False, tool_use_id=waittab.input_key(shown))
        with conn:
            return record_permission(conn, sid, shown, now)
    finally:
        conn.close()


def last_assistant_text(path: str | None) -> str:
    """대화 기록(jsonl) 끝에서 마지막 assistant 글."""
    if not path:
        return ""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - TRANSCRIPT_TAIL))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("type") != "assistant":
            continue
        content = (entry.get("message") or {}).get("content")
        texts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"] \
            if isinstance(content, list) else [content] if isinstance(content, str) else []
        text = "\n".join(x for x in texts if x).strip()
        if text:
            return text
    return ""


def looks_like_question(text: str) -> bool:
    tail = text.strip()[-300:]
    return "?" in tail or "？" in tail


def from_channel(conn, sid: str) -> bool:
    """채널(Slack·Telegram)에서 시작한 작업의 세션: dispatcher(지금·예전), 채널 메시지나 dispatcher 가 넘긴 일을 받은 세션.
    발신자 stoner 의 handoff(assignment: failover 재배정·수동 --reassign)도 원래 dispatcher·채널 일을 다시 넘긴 것이라 포함.
    컴퓨터 앞에서 직접 대화하는 세션의 확인 창까지 채널로 보내면 시끄러워서 거름 (자리 비움 중이면 전부 보냄)."""
    from stoner import ingress, mailbox
    ids = (sid, store.resolve_session(conn, sid))
    role = ingress.get_role(conn)
    if role and role.session_id in ids:
        return True
    rows = [d for (d,) in conn.execute(mailbox.DISPATCHERS)]
    dispatchers = set(rows) | {store.resolve_session(conn, d) for d in rows}  # 기록이 옛 ID 에 남은 이어진 세션까지
    if dispatchers & set(ids):
        return True
    return conn.execute(
        "SELECT 1 FROM delivery d JOIN message m ON m.id = d.message_id WHERE d.session_id IN (?, ?) "
        f"AND (m.sender LIKE 'external:%' OR (m.sender = 'stoner' AND m.kind = 'handoff') "
        f"OR m.sender IN ({','.join('?' * len(dispatchers))})) LIMIT 1",
        (*ids, *dispatchers)).fetchone() is not None


def on_notification(conn, sid: str, payload: dict, now: float) -> str | None:
    """보낼 차례에 넣은 token (없으면 None)."""
    if not away(conn) and not from_channel(conn, sid):
        return None
    ntype = str(payload.get("notification_type") or "")
    message = str(payload.get("message") or "")
    # 자리 비움으로 이미 보냈거나 결정함. PreToolUse hook 기다림(mode=hook)은 빼고 봄: 시간이 지나 결정 없이 끝나면 그 뒤에
    # 평소 확인 창이 뜨는데, 그 행 때문에 이 Notification 까지 버리면 창이 채널에 다시 안 올라감 (작업 세션이 몇 시간 멈춤)
    if conn.execute("SELECT 1 FROM remote_ask WHERE session_id = ? AND mode IS NOT NULL AND mode != ? AND created_at > ?",
                    (sid, HOOK, now - ttl(conn) - AWAY_MARGIN)).fetchone():
        return None
    if ntype == "permission_prompt" or (not ntype and "permission" in message.lower()):
        rows = _rows(conn, "session_id = ? AND state = 'recorded' AND kind != 'question' AND created_at > ? "
                     "ORDER BY created_at DESC", (sid, now - ttl(conn)))
        if rows:
            row = rows[0]
            if len(rows) > 1 and (term := _surface(conn, sid)):  # 함께 부른 도구: 창은 하나씩 뜸 → 지금 떠 있는 것
                screen = _dialog_screen(term)
                row = next((x for x in rows if _shows(x, screen)), row)
            conn.execute("UPDATE remote_ask SET state = 'queued' WHERE token = ?", (row["token"],))
            return row["token"]
        token = secrets.token_hex(8)  # PermissionRequest 기록이 없으면 무슨 일인지 몰라 버튼 없이 알리기만
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, danger, state, created_at) "
                     "VALUES (?, ?, 'permission', NULL, ?, '?', 'queued', ?)", (token, sid, _clip(message), now))
        _ledger(conn, now, token)
        return token
    if ntype in ("elicitation_dialog", "agent_needs_input", "idle_prompt"):
        row = conn.execute("SELECT token FROM remote_ask WHERE session_id = ? AND state = 'recorded' AND kind = 'choice' "
                           "AND created_at > ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                           (sid, now - ttl(conn))).fetchone()
        if row:
            conn.execute("UPDATE remote_ask SET state = 'queued' WHERE token = ?", (row[0],))
            return row[0]
        text = last_assistant_text(payload.get("transcript_path"))
        if ntype == "idle_prompt" and not looks_like_question(text):
            return None  # 그냥 끝난 턴은 알리지 않음
        last = conn.execute("SELECT last_prompt_at FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
        since = last[0] if last and last[0] else 0
        if conn.execute("SELECT 1 FROM remote_ask WHERE session_id = ? AND kind = 'question' AND created_at >= ?",
                        (sid, since)).fetchone():
            return None  # 이번 턴은 이미 알림
        token = secrets.token_hex(8)
        conn.execute("INSERT INTO remote_ask (token, session_id, kind, summary, state, created_at) "
                     "VALUES (?, ?, 'question', ?, 'queued', ?)", (token, sid, _clip(text or message, SUMMARY_MAX), now))
        return token
    return None


def decision(behavior: str, message: str | None = None, updated_input: dict | None = None) -> str:
    """PermissionRequest hook 출력 (Claude·Codex 같은 모양)."""
    d: dict = {"behavior": behavior}
    if message:
        d["message"] = message
    if updated_input is not None:
        d["updatedInput"] = updated_input
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": d}}, ensure_ascii=False)


def wait_decision(conn, token: str, payload: dict, deadline: float, sleep=time.sleep, clock=time.time) -> str | None:
    """자리 비움: 채널 버튼 답을 기다려 결정 JSON 을 돌려줌. 자리 비움을 끄면 결정 없이(평소 확인 창) 돌아감.
    답은 DB 행(remote_ask.answer)으로 오고 작업 세션이 그 행을 쓸 수 있음 → 승인 저장소를 믿을 수 없으면
    (store.approvals_trusted) 부르는 쪽과 관계없이 결정 없이 돌아감."""
    if not store.approvals_trusted():
        return None
    minutes = int(ttl(conn) // 60)
    while True:
        row = conn.execute("SELECT state, answer, kind, options FROM remote_ask WHERE token = ?", (token,)).fetchone()
        if not row:
            return None
        state, answer, kind, options = row
        if state == "done":
            if kind == "choice":
                labels = json.loads(options) if options else []
                data = dict(payload.get("tool_input") or {})
                qs = data.get("questions") or []
                if not (answer and answer.isdigit() and 1 <= int(answer) <= len(labels) and qs):
                    return None
                data["answers"] = {str(qs[0].get("question", "")): labels[int(answer) - 1]}
                return decision("allow", updated_input=data)
            if answer == "y":
                return decision("allow")
            return decision("deny", t("사용자가 원격으로 거부함"))
        if state not in ("queued", "forwarded", "sent"):
            return None
        if not away(conn):
            with conn:
                conn.execute("UPDATE remote_ask SET state = 'cancelled' WHERE token = ?", (token,))
                _ledger(conn, clock(), token)
            return None
        if clock() >= deadline:
            with conn:
                conn.execute("UPDATE remote_ask SET state = 'timeout' WHERE token = ?", (token,))
                _ledger(conn, clock(), token)
            return decision("deny", t("자리 비움 중 {min}분 동안 답이 없어 거부함", min=minutes))
        sleep(AWAY_POLL)


def _allow_codex_grant(conn, sid: str, payload: dict, now: float) -> bool:
    """자리 비움 중 Codex PermissionRequest 를 살아 있는 '같은 종류 허용' 행으로 허용할지.
    허용 행은 작업 세션이 DB 에 직접 써서 만들 수 있으므로 승인 저장소를 믿을 수 있을 때만 (store.approvals_trusted —
    지금은 늘 False). grant.enabled 도 같은 관문을 보지만, 이 allow 경로에서 따로 한 번 더 확인함."""
    from stoner import confine, grant, guard

    if not store.approvals_trusted():
        return False
    tool, data, cwd = payload.get("tool_name"), payload.get("tool_input"), payload.get("cwd")
    if tool != "Bash" or not isinstance(data, dict) or not isinstance(cwd, str) or not grant.enabled(conn):
        return False
    ids = tuple(store.session_chain(conn, sid))
    if guard.is_dispatcher(conn, *ids) or any(guard.guarded(conn, session) for session in ids):
        return False
    grants = grant.live(conn, *ids, now=now)
    if not grants or guard.self_protect(tool, data, cwd, principles=guard.principles_path(conn)):
        return False
    hit = grant.match(grants, tool, data, cwd, confine.roots(conn, sid, cwd))
    return bool(hit and grant.audit(sid, *hit, tool, data))


def handle_hook(agent: str, payload: dict, now: float, sleep=time.sleep, clock=time.time) -> str | None:
    """hook 출력(자리 비움 결정 JSON) 또는 None. 기록만 할 때도 None."""
    sid = payload.get("session_id")
    if agent not in HOOK_AGENTS or not sid:
        return None
    conn = store.connect()
    try:
        event = payload.get("hook_event_name")
        is_away = event == "PermissionRequest" and away(conn)
        codex_request = agent == "codex" and event == "PermissionRequest"
        wait_key = None
        if event == "StopFailure":  # API 오류로 턴이 끝남 → 로그인 만료·사용 한도면 기록 (account.py, 원격 해소 설정과 무관)
            from stoner import account
            account.record_failure(conn, sid, payload, now)
            return None
        if event == "PermissionRequest" or (event == "Notification" and payload.get("notification_type") in DIALOG_TYPES):
            # 확인 창이 떴으면 세션은 쉬는 중이 아님. 지난 Stop 의 깨우기 대기자가 살아 있으면(프롬프트 없이 다음 턴이
            # 시작된 경우) 창이 열린 동안 메시지를 '전달됨' 으로 가져가 버려서 감시(watchdog·failover)에서 빠짐 → 내림
            with conn:
                adapters.stop_waiter(conn, sid)
            if store.session_exists(conn, sid):  # 사용자 응답 대기 → 할 일표 표시·탭 옮기기 (원격 해소 설정과 무관)
                if codex_request and is_away and enabled(conn) and _allow_codex_grant(conn, sid, payload, now):
                    return decision("allow")
                from stoner import waittab
                question = payload.get("tool_name") == "AskUserQuestion" or payload.get("notification_type") == "elicitation_dialog"
                # Claude: PermissionRequest 는 동기(창이 hook 뒤에 뜸) → 기록만. 탭 옮기기는 async Notification 에서.
                # Codex 는 Notification hook 이 없어서 PermissionRequest 에서 바로 옮김 (창은 그 뒤에 뜨므로 되돌리기와 겹치지 않음)
                move = event == "Notification" or codex_request
                wait_key = _codex_wait_key(payload) if codex_request and not question else None
                waittab.mark(conn, sid, "question" if question else "permission", now, move=move,
                             tool_use_id=waittab.tool_key(payload) if event == "PermissionRequest" else None,
                             dispatcher_key=wait_key)
                if codex_request and not question:
                    _record_codex_command(conn, sid, payload, now)
        if not enabled(conn) or not store.session_exists(conn, sid):
            return None
        if is_away and agent == "claude":
            # Claude 대화형 화면은 PermissionRequest hook 의 결정(allow·deny)을 따르지 않음 (2.1.319 에서 확인) →
            # 기다리지 않고 바로 보내고, 버튼은 키 입력으로 답함. 답이 없거나 위험 작업이면 listen 이 Esc(거부)
            with conn:
                record_permission(conn, sid, payload, now, mode="away-key")
            return None
        if is_away:
            with conn:  # 기록과 skipped 를 한 트랜잭션으로: 그 사이 listen 이 queued 로 읽어 버튼을 보내지 않게
                token = record_permission(conn, sid, payload, now, mode="away")
                kind, danger, opts, truncated = conn.execute(
                    "SELECT kind, danger, options, truncated FROM remote_ask WHERE token = ?", (token,)).fetchone()
                deferred = _away_deferred({"mode": "away", "danger": danger, "truncated": truncated})
                if deferred:
                    conn.execute("UPDATE remote_ask SET state = 'skipped' WHERE token = ?", (token,))
                    _ledger(conn, now, token)
            if danger:  # 위험 작업은 기다리지 않고 거부 (채널에는 사유만 알림)
                return decision("deny", t("자리 비움 중이라 위험 작업({kind})은 원격으로 허용하지 않음. "
                                          "사용자가 돌아온 뒤 다시 요청할 것", kind=t(danger)))
            if truncated:  # 잘려서 버튼이 없는 질문 → 답을 받을 수 없음
                return decision("deny", t("명령이 길어 전체를 못 보여 줌 — 컴퓨터에서 확인해 주세요"))
            if deferred or (kind == "choice" and not opts):
                return None  # Codex 확인 창에 맡김 (_away_deferred) · 버튼으로 못 고르는 질문은 평소처럼
            deadline = now + min(ttl(conn), AWAY_HOOK_TIMEOUT - AWAY_MARGIN)
            return wait_decision(conn, token, payload, deadline, sleep, clock)
        if agent != "claude":
            if event == "PermissionRequest" and payload.get("tool_name") != "AskUserQuestion":
                _queue_worker_notice(conn, sid, now, wait_key)
            return None  # Codex retains the native prompt on the default path
        with conn:
            if event == "PermissionRequest":
                record_permission(conn, sid, payload, now)
            elif event == "Notification" and not away(conn):
                on_notification(conn, sid, payload, now)
        return None
    finally:
        conn.close()


def hook_main(agent: str) -> None:
    """자리 비움 결정이 있으면 그 JSON 만 출력. 그 밖에는 출력 없이 끝남 → 결정 없음(평소 확인 창)."""
    if os.environ.get("STONER_NO_RECORD"):
        sys.exit(0)
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        if os.environ.get("STONER_REMOTE_DEBUG"):  # hook 입력 모양 확인용 (Codex 등)
            with (store.db_path().parent / "remote-debug.jsonl").open("a") as f:
                f.write(json.dumps({"agent": agent, "keys": sorted(payload), "tool_name": payload.get("tool_name"),
                                    "tool_input_keys": sorted(payload.get("tool_input") or {})
                                    if isinstance(payload.get("tool_input"), dict) else None}) + "\n")
        output = handle_hook(agent, payload, time.time())
        if output:
            print(output)
    except Exception:
        import traceback
        from stoner import incident
        from stoner.channels import redact
        incident.record_exc("hook-notify")
        log = store.db_path().parent / "hook-errors.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a") as f:
            f.write(redact(f"{time.strftime('%F %T')} hook-notify\n{traceback.format_exc()}\n"))
    sys.exit(0)


# ---------- listen (DB → 채널, 채널 → 세션) ----------

def _name(conn, sid: str) -> str:
    row = conn.execute("SELECT title FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    title = _one_line(row[0]) if row and row[0] else ""
    return f"{title} ({sid[:8]})" if title else sid[:8]


def _one_line(text: str, n: int = 60) -> str:
    """작업 세션이 정한 이름(제목·도구)을 글 머리에 쓸 때: 한 줄·n 자까지, 비밀값과 안 보이는 문자를 뺌.
    길거나 여러 줄이면 그 아래의 명령이 밀려나 잘리거나, 다른 요청처럼 꾸밀 수 있음."""
    from stoner import incident, userrun
    text = "".join(c for c in " ".join(text[:4 * n].split()) if not userrun.hidden_char(c))
    text = incident.scrub_credentials(text)
    return text if len(text) <= n else text[:n - 1] + "…"


def dispatcher_stuck(conn, sid: str) -> str | None:
    """그 세션이 지금 디스패처면 '디스패처가 확인 창에 멈춤' 한 줄 (디스패처 자신의 확인 창은 받을 세션이 없어 사용자가 알아야 함)."""
    from stoner import ingress
    role = ingress.get_role(conn)
    if role and role.session_id == sid:
        return t("🛑 디스패처 확인 창 멈춤 — 답할 때까지 채널 요청이 처리되지 않음")
    return None


def _surface(conn, sid: str, ask: dict | None = None) -> adapters.Term | None:
    """ask(remote_ask 행)를 주면 herdr pane 후보가 여럿일 때 그 질문·확인 창이 화면에 보이는 pane 으로 고름."""
    # 키를 넣을 터미널이라 기록된 cmux_surface(물려받은 값일 수 있음) 대신 프로세스 tty·herdr·Orca 로 찾음
    row = conn.execute("SELECT pid FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    pick = (lambda term: _on_screen(ask, _dialog_screen(term))) if ask else None
    return adapters.terminal_of(row[0] if row else None, sid, pick)


def _on_screen(row: dict, screen: str) -> bool:
    """그 행의 확인 창·보기·입력 대기 글이 화면에 보이는지. 입력 대기는 기록한 글의 한 줄(마크다운 기호 무시, 앞 30자)."""
    if row["kind"] == "permission":
        return _shows(row, screen)
    if row["kind"] == "choice":
        from stoner import claude_dialog
        options = json.loads(row["options"]) if row["options"] else []
        prompt = " ".join((row.get("full_summary") or row["summary"] or "").split())
        lines = [line.strip(" │┃|") for line in screen.splitlines()]
        numbered = [_NUMBERED_CHOICE.fullmatch(line) for line in lines]
        # Keep the prompt separate from scrollback. For ordinary choices require the menu at the bottom.
        active = next((i for i in reversed(range(len(lines))) if numbered[i] and numbered[i][1]), None)
        if active is None or not prompt or not options:
            return False
        if claude_dialog.asks_permission(screen) or claude_dialog.asks_like_permission(prompt, options):
            return False  # 질문으로 꾸민 기록이 권한 확인 창을 허용하지 않게
        start = active
        while start and numbered[start - 1]:
            start -= 1
        end = active + 1
        while end < len(lines) and numbered[end]:
            end += 1
        if _normal_choice(row) and any(line.strip("╰╯└┘─━ ") for line in lines[end:]):
            return False
        menu = numbered[start:end]
        actual = [(m[2], " ".join(m[3].split())) for m in menu]
        expected = [(str(i), " ".join(label.split())) for i, label in enumerate(options, 1)]
        if actual != expected or sum(bool(m[1]) for m in menu) != 1:
            return False
        heading = []
        for line in reversed(lines[:start]):
            if not line:
                if heading:
                    break
                continue
            heading.insert(0, line)
            visible_prompt = " ".join(" ".join(heading).split())
            if len(visible_prompt) >= len(prompt):
                return visible_prompt == prompt
        return False
    seen = _norm_screen(screen)
    lines = (_norm_screen(re.sub(r"[*`#>]", "", x))[:30] for x in (row["summary"] or "").splitlines())
    return any(len(x) >= 10 and x in seen for x in lines)


def _allowable(row: dict) -> bool:
    """화면의 창을 알아볼 수 있어 원격으로 허용할 수 있는 도구인지."""
    from stoner import claude_dialog
    return claude_dialog.known(row["tool_name"] or "")


def compose(conn, row: dict, threaded: bool = False, full_shown: bool = False) -> tuple[str, list[list[tuple[str, str]]]]:
    """(본문, 버튼 줄). 버튼 데이터: ra:<token>:<y|n|번호>.
    threaded: 질문 내용·명령을 빼고 머리·버튼·안내만 (내용은 호출 쪽이 detail() 을 그 글의 스레드 답글로 보냄).
    full_shown: 잘린 요청의 전체 내용을 호출 쪽이 이 글보다 먼저 보냄 (_post_full) → 잘렸어도 버튼을 담."""
    name, token = _name(conn, row["session_id"]), row["token"]
    minutes = int(ttl(conn) // 60)
    if row["kind"] == "question":
        head = t("💬 {name} 입력 대기", name=name)
        if threaded:
            return "\n".join([head, "", t("이 스레드에 답글을 달면 그 세션 입력창에 넣고 보냄")]), []
        return "\n".join([head, "", row["summary"], "", t("이 메시지에 답장하면 그 세션 입력창에 넣고 보냄")]), []
    head = t("🔐 {name} 권한 확인", name=name) if row["kind"] == "permission" else t("❓ {name} 질문", name=name)
    lines = [head]
    if stuck := dispatcher_stuck(conn, row["session_id"]):
        lines.append(stuck)
    if row["kind"] == "permission" and row["tool_name"]:
        lines.append(t("도구: {tool}", tool=_one_line(row["tool_name"])))
    is_away = row.get("mode") in ("away", "away-key")
    if row["danger"]:
        kind = t(row["danger"]) if row["danger"] != "?" else shown(row)[:200]
        lines += ["", t("⚠️ 위험 작업({kind}) — 원격으로 허용하지 않음. 확인 창을 거부로 닫지 못함 — 컴퓨터에서 확인해 주세요", kind=kind)
                  if row.get("denied") is False else
                  t("⚠️ 위험 작업({kind}) — 원격으로 허용하지 않음. 확인 창은 이미 닫혀 있음", kind=kind)
                  if row.get("denied", True) is None else
                  t("⚠️ 위험 작업({kind}) — 자리 비움 중이라 거부함. 돌아와서 다시 요청해 주세요", kind=kind) if is_away
                  else t("⚠️ 위험 작업({kind}) — 원격으로는 답할 수 없음 (내용 가림·버튼 없음). 컴퓨터에서 직접 확인해 주세요",
                         kind=kind)]
        from stoner import approval_session
        if not is_away and row["kind"] == "permission" and not row.get("mode") and approval_session.hours(conn) > 0:
            lines.append(t("→ 밖이면 이 봇과의 1:1 대화에 아무 말이나 보낸 뒤 /pending 을 보내면 버튼을 받음"))
        if not is_away and runask.offered(token):
            lines.append(runask.t("→ 내용·승인 코드는 승인 전용 대화로 보냄 (거기서 /run 코드로 허용·거부)"))
        return "\n".join(lines), []
    risk = _risk_line(row)
    if risk:  # 위험 표시는 늘 첫 줄 (알림 미리보기에 먼저 보이게)
        lines.insert(0, risk)
    if line := (_act_line(row) or "").removeprefix(risk or "").strip():
        lines.append(line)
    if row["kind"] == "permission" and (parts := hidden(row)).hidden:
        lines.append(t("🙈 비밀값 {n}군데를 가림. [허용]을 누르면 한 번 더 확인함", n=parts.hidden))
        if parts.unsure:
            lines.append(t("⚠️ 가린 곳 안에서도 명령이 실행될 수 있음"))
    if full_shown:
        lines += ["", t("전체 내용은 바로 위 글(과 그 답글)에 있음 — 확인하고 누를 것")]
    elif not threaded:
        lines += ["", detail(row)]
    if too_long(row) and not full_shown:
        return "\n".join(lines + ["", t("명령이 길어 전체를 못 보여 줌 — 컴퓨터에서 확인해 주세요")]), []
    buttons: list[list[tuple[str, str]]] = []
    options = json.loads(row["options"]) if row["options"] else []
    if row.get("mode") not in ("away", HOOK) and not _surface(conn, row["session_id"]):  # hook 이 답하면(away·hook) 탭이 필요 없음
        lines += ["", t("세션 터미널(cmux 탭·herdr pane·Orca 터미널)을 몰라 버튼 없음 — 컴퓨터에서 확인해 주세요")]
    elif row["kind"] == "permission" and row.get("mode") not in ("away", HOOK) and not _allowable(row):
        lines += ["", t("이 도구의 확인 창은 원격으로 허용할 수 없음 — 허용은 탭에서")]
        buttons = [[(t("거부"), f"ra:{token}:n")]]
    elif row["kind"] == "permission":
        buttons = [[(t("허용"), f"ra:{token}:y"), (t("거부"), f"ra:{token}:n")]]
        if _grantable(conn, row):  # 허용 + 같은 세션·같은 종류를 정한 시간 동안 자동 허용 (grant.py)
            from stoner import grant
            buttons.append([(grant.label(conn), f"ra:{token}:g")])
    elif options:
        buttons = [[(f"{i}. {label}"[:60], f"ra:{token}:{i}")] for i, label in enumerate(options, 1)]
        if row["forwarded_at"]:
            lines += ["", t("글로 답하려면 이 질문에 보기 번호 또는 이름만 답장해 주세요")]
    if buttons:
        if row.get("mode") == HOOK:
            from stoner import hookdecide
            lines += ["", t("작업 세션이 답을 기다리는 중 — {sec}초 안에 답이 없으면 탭 확인 창으로 넘어감",
                            sec=int(hookdecide.wait_seconds(conn)))]
        else:
            lines += ["", t("자리 비움 중 — {min}분 안에 답이 없으면 거부", min=minutes) if is_away
                      else t("버튼은 {min}분 동안 한 번만 쓸 수 있음", min=minutes)]
    return "\n".join(lines), buttons


def detail(row: dict) -> str:
    """질문 내용·명령. 위험 작업은 내용을 가리므로 보내지 않음 (호출 쪽이 빈 글이면 건너뜀)."""
    if row["danger"]:
        return ""
    body = shown(row) if row["kind"] == "permission" else row["summary"]
    return _fence(body) if row["kind"] == "permission" and body else body


def _fence(body: str) -> str:
    """코드 블록으로 감쌈. 안에 든 ``` 가 블록을 일찍 닫아 뒷부분이 서식으로 바뀌지 않게 사이에 폭 없는 공백을 넣음."""
    return "```\n" + body.replace("```", "`\u200b``") + "\n```"


def _rows(conn, where: str, args=()) -> list[dict]:
    cur = conn.execute(f"SELECT * FROM remote_ask WHERE {where}", args)
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _moved_on(conn, row: dict) -> bool:
    """기록 뒤 그 세션에 hook 활동이 있었으면(컴퓨터에서 답함·다음 턴) 원격 답은 무효.
    다시 발급한 버튼은 처음 창이 뜬 시각(origin_at) 기준.
    창이 열린 동안에도 병렬 도구·백그라운드 작업의 PostToolUse 가 last_seen_at 을 올림 → 이 창과 함께 연 대기
    (waittab)가 아직 안 풀렸으면 넘어가지 않은 것. 대기는 그 도구 실행(같은 키의 PostToolUse)·프롬프트·Stop·세션 끝에만 풀림.
    예외는 그 대기가 바로 이 창의 것(키 wait_key 가 같고 창보다 먼저 열림)이고 세션이 살아 있을 때만:
    풀리지 않고 남은 앞 창의 대기나 끝난 세션은 근거가 되지 않음."""
    if row.get("closed_at") or _asked_again(conn, row):
        return True  # 그 도구가 이미 끝남
    origin = row.get("origin_at") or row["created_at"]
    r = conn.execute("SELECT last_seen_at, ended_at, continued_in, last_prompt_at FROM agent_session WHERE session_id = ?",
                     (row["session_id"],)).fetchone()
    if _normal_choice(row) and (_choice_closed(conn, row) or (r and (r[3] or 0) > origin)):
        return True  # 보기 창: 다음 메뉴가 떴거나 사용자가 새 프롬프트를 보냄
    if r and (r[1] is not None and r[1] >= origin or r[2]):
        return True  # 창이 뜬 뒤 세션이 끝났거나 다른 세션으로 이어짐 (시간 허용치와 관계없이)
    if not (r and r[0] > origin + STALE_SLACK):
        return False
    if row["kind"] != "permission" or not row.get("wait_key"):
        return True
    return not conn.execute(
        "SELECT 1 FROM session_wait WHERE session_id = ? AND cleared_at IS NULL AND reason = 'permission' "
        "AND tool_use_id = ? AND since <= ?",
        (row["session_id"], row["wait_key"], origin + STALE_SLACK)).fetchone()


def _edit(ch, row: dict, suffix: str, log) -> None:
    edit = getattr(ch, "edit_message", None)
    if not edit or not row.get("external_id"):
        return
    from stoner import userrun
    if userrun.waiting_post(row["external_id"]):  # 위치·글이 모두 DB 값 (userrun.waiting_post)
        log("remote edit: 승인 대기 중인 요청의 글이라 고치지 않음")
        return
    text, _ = compose_sent(row)
    try:
        edit(row["thread_ref"], row["external_id"], f"{text}\n\n{suffix}")
    except Exception as e:  # 고치기 실패는 알림만 빠짐
        log(f"remote edit 실패: {type(e).__name__}: {e}")


def compose_sent(row: dict) -> tuple[str, list]:
    """보낸 뒤 고칠 때 쓰는 본문 (버튼 없음). 보낼 때 본문을 그대로 남겨 둠."""
    return row.get("sent_text") or "", []


def _choice_handoff(conn, sid: str, now: float) -> str | None:
    """Return the turn's recorded handoff, '' for unclear ownership, or None with no handoff."""
    from stoner import mailbox

    bound = conn.execute(
        "SELECT m.id FROM agent_session s JOIN message m ON m.id = s.choice_turn_request "
        "JOIN delivery d ON d.message_id = m.id AND d.session_id = s.session_id "
        "WHERE s.session_id = ? AND s.ended_at IS NULL AND m.kind = 'handoff' AND d.status = 'delivered' "
        "AND d.delivered_at <= ? AND m.state IN ('submitted', 'accepted', 'working')",
        (sid, now),
    ).fetchone()
    if bound:
        return bound[0]
    if conn.execute(
        "SELECT 1 FROM delivery d JOIN message m ON m.id = d.message_id "
        "WHERE d.session_id = ? AND d.status = 'delivered' AND m.kind = 'handoff' LIMIT 1", (sid,),
    ).fetchone() or any(m.kind == "handoff" and m.state in ("submitted", "accepted", "working")
                        for m in mailbox.pending_for(conn, sid, now)):
        return ""
    return None


# Compare original questions only. A reissued token keeps its original timestamp.
# rowid breaks ties when two records have the same hook timestamp.
_NEWER_CHOICE = (
    "SELECT 1 FROM remote_ask newer WHERE newer.session_id = remote_ask.session_id AND newer.kind = 'choice' "
    "AND newer.mode IS NULL AND newer.origin_at IS NULL AND "
    "(newer.created_at > COALESCE(remote_ask.origin_at, remote_ask.created_at) OR "
    "(newer.created_at = COALESCE(remote_ask.origin_at, remote_ask.created_at) AND newer.rowid > remote_ask.rowid))"
)


def _choice_closed(conn, row: dict) -> bool:
    """Check the captured handoff and the original question generation."""
    request = row["choice_request"]
    if request == "" or request != _choice_handoff(conn, row["session_id"], row.get("origin_at") or row["created_at"]):
        return True
    if request and not _choice_origin(conn, row):
        return True
    return conn.execute(
        f"SELECT 1 FROM remote_ask WHERE token = ? AND EXISTS ({_NEWER_CHOICE})", (row["token"],),
    ).fetchone() is not None


def _choice_origin(conn, row: dict, attachment: str | None = None) -> tuple[str, str, str] | None:
    """Find the channel identity behind the handoff, before looking at the attachment reply."""
    from stoner import ingress, mailbox

    def source(mid):
        seen = set()
        while mid and mid not in seen and len(seen) < 50:
            seen.add(mid)
            msg = conn.execute("SELECT kind, sender, refs, reply_to, created_at FROM message WHERE id = ?",
                               (mid,)).fetchone()
            if not msg:
                return None
            kind, sender, refs, reply_to, created = msg
            if sender.startswith("external:") and created <= (row.get("origin_at") or row["created_at"]):
                channel = sender.removeprefix("external:")
                inbound = conn.execute("SELECT thread_ref, author_id FROM inbound "
                                       "WHERE channel = ? AND message_id = ? AND forwarded = 0",
                                       (channel, mid)).fetchone()
                if inbound and inbound[1] in ingress.allowed_users(conn, channel):
                    return channel, *inbound
                return None
            verified = mailbox.verified_channel_request(conn, kind, sender, json.loads(refs or "[]"))
            mid = verified[1] if verified else reply_to
        return None

    request = row["choice_request"]
    return source(attachment if request is None else request)


def _normal_choice(row: dict) -> bool:
    return row["kind"] == "choice" and not row.get("mode")


def _choice_owner(row: dict, thread_ref: str, author: str | None) -> bool:
    owner = row.get("choice_author")
    return bool(owner and owner == author and row["thread_ref"] == thread_ref)


class HiddenParts(Exception):
    """허용을 눌렀지만 가린 곳이 있음 → 한 번 더 확인 (hiddenask). args[0] 은 그 행."""


def hidden(row: dict):
    """권한 요청에서 가려야 하는 곳 (shellmask.Masked). Bash 는 셸로 읽고, 다른 도구는 글로 봄."""
    from stoner import shellmask
    if _oversize(row):
        return shellmask.Masked("…", 1, True)
    text = _asked(row)
    return shellmask.hide(text) if row["tool_name"] == "Bash" else shellmask.hide_data(text)


def _asked(row: dict) -> str:
    """허용하면 실행되는 것. 화면의 창과 견주는 바로 그 값(claude_dialog)이라, 보인 것과 다른 창에는 키가 안 들어감."""
    from stoner import claude_dialog
    if row["tool_name"] == "Bash":
        return claude_dialog._command(row)[0].strip()
    return row.get("full_summary") or row["summary"] or ""


def _oversize(row: dict) -> bool:
    """hook 이 남길 수 없는 길이 (DB 는 작업 세션도 씀). 가리는 데 오래 걸리지 않게 읽지 않고 버튼을 뺌."""
    return any(len(row.get(k) or "") > FULL_MAX + 10 for k in ("command", "summary", "full_summary"))


DESC_MAX = 600             # 에이전트 설명은 승인 대상이 아니라 이만큼만
SHOWN_MAX = 2 * FULL_MAX   # 가리고 풀어 쓴 전문이 이보다 길면 채널에 올리지 않음 → 버튼 없음


def _shown_parts(row: dict) -> tuple[str, str]:
    """(허용하면 실행되는 것, 그 뒤 에이전트가 쓴 설명). 비밀값 글자만 가리고, 안 보이는 문자는 코드로 (줄바꿈·탭은 그대로).
    자르기 전에 가림: 잘린 비밀값은 규칙에 안 걸림."""
    from stoner import shellmask, userrun
    if _oversize(row):
        return "…", ""
    asked, text, rest = _asked(row), row.get("full_summary") or row["summary"] or "", ""
    parts = hidden(row)
    core = parts.text
    if row["kind"] == "permission" and row["tool_name"] == "Bash":
        if text.startswith(asked):
            rest = text[len(asked):]
            if len(rest) > DESC_MAX or rest.endswith("…"):
                rest = re.sub(r"\S*$", "…", rest[:DESC_MAX])  # 잘린 낱말은 비밀값의 앞부분일 수 있음
            for value in sorted((v for v in parts.values if len(v) >= 4), key=len, reverse=True):
                rest = rest.replace(value, shellmask.HIDE)
            rest = runask.mask(rest)
        if row.get("truncated") and not row.get("command") and not row.get("full_summary"):  # 전체가 기록에 없음
            core = shellmask.hide(re.sub(r"\S+\s*$", "…", asked)).text
    core, rest = (re.sub(r"[^\x20-\x7e\n\t]", lambda m: f"\\u{{{ord(m[0]):04x}}}" if userrun.hidden_char(m[0]) else m[0], x)
                  for x in (core, rest))
    return core, rest


def too_long(row: dict) -> bool:
    """허용하면 실행되는 것이 버튼 글 하나에 다 안 들어감 (가리고 풀어 쓰면 길어질 수 있어 보낼 글로 셈)."""
    return bool(row.get("truncated")) or row["kind"] == "permission" and _oversize(row) or row["kind"] == "permission" and len(_shown_parts(row)[0]) > SUMMARY_MAX


def shown(row: dict, full: bool = False) -> str:
    """채널에 보일 요청 글. full 이 아니면 SUMMARY_MAX 까지: 잘릴 수 있는 것은 설명뿐이고, 명령이 잘릴 만하면 too_long 이라 버튼이 없음."""
    core, rest = _shown_parts(row)
    return core + rest if full else _clip(core + rest)


def masks(text: str | None) -> bool:
    """비밀값 모양이 있는 글인지."""
    from stoner import incident
    return incident.scrub_credentials(text or "") != (text or "")


def _waived(row: dict, channel: str | None, now: float) -> dict:
    """원격 승인 세션(approval_session.py) 중인 채널이면 위험 권한 확인도 일반 버튼으로: danger 를 비우고 무슨 위험인지는
    waived 에 남김 (화면 표시용, DB 는 그대로). 자리 비움(hook 결정)·Codex 알림 행은 그대로.
    가린 곳이 있는 명령도 풀되 허용은 두 번 눌러야 함 (hiddenask)."""
    from stoner import approval_session
    if row.get("danger") and row["kind"] == "permission" and row.get("mode") in (None, HOOK) \
            and approval_session.active(channel, now) is not None:
        return {**row, "danger": None, "waived": row["danger"]}
    return row


def post(conn, ch, row: dict, thread_ref: str, now: float, log=lambda *_: None) -> None:
    """한 질문을 버튼과 함께 채널로 보내고 보낸 글을 기록 (버튼 확인은 이 글 기준)."""
    if not row["danger"] and row["kind"] == "permission" and not row.get("mode") and row["tool_name"] == "Bash" and not _oversize(row):
        # danger 는 작업 세션도 쓸 수 있는 DB 값 → 위험하지 않다는 말은 보낼 때 명령으로 다시 확인 ('비밀값' 뿐이면 작업 폴더 안의 일)
        if found := [x for x in dangers(f"Bash\n{row['summary']}", _asked(row)) if x != SECRET]:
            row = {**row, "danger": found[0]}
            with conn:
                conn.execute("UPDATE remote_ask SET danger = ? WHERE token = ?", (found[0], row["token"]))
    row = _waived(row, ch.name, now)
    if row.get("mode") == CODEX_WORKER:
        return  # advisory notices never use the button or dispatcher attachment path
    if _away_deferred(row):  # 모든 게시 길(queued·dispatcher 가 --ask 로 붙인 것)의 공통 관문: 답할 수 없는 버튼을 만들지 않음
        with conn:
            conn.execute("UPDATE remote_ask SET state = 'skipped' WHERE token = ?", (row["token"],))
            _ledger(conn, now, row["token"])
        return
    telegram_choice = _normal_choice(row) and ch.name == "telegram"
    if _normal_choice(row):
        if _moved_on(conn, row):
            return
        origin = _choice_origin(conn, row, row["ask_msg"]) if not row["choice_author"] else None
        owner = row["choice_author"]
        if owner:
            if owner.split(":", 1)[0] != ch.name:
                return
            thread_ref = row["thread_ref"]
        elif origin:
            channel, thread_ref, author = origin
            if channel != ch.name:
                return
            owner = f"{channel}:{author}"
        elif telegram_choice:
            from stoner import ingress
            allowed = ingress.allowed_users(conn, ch.name)
            if len(allowed) != 1 or row["ask_msg"] or row["choice_request"]:
                return
            owner = f"{ch.name}:{next(iter(allowed))}"
        if telegram_choice:
            from stoner import ingress
            if owner.split(":", 1)[1] not in ingress.allowed_users(conn, ch.name):
                return
            # Commit before the network request. A crash or an unconfirmed post never retries this token.
            with conn:
                if not conn.in_transaction:
                    conn.execute("BEGIN IMMEDIATE")
                if _moved_on(conn, row):
                    return
                claimed = conn.execute(
                    "UPDATE remote_ask SET state = 'posting', sent_at = ?, thread_ref = ?, choice_author = ? "
                    f"WHERE token = ? AND state = ? AND ask_msg IS ? AND NOT EXISTS ({_NEWER_CHOICE})",
                    (now, thread_ref, owner, row["token"], row["state"], row["ask_msg"]),
                ).rowcount
            if not claimed:
                return
    if not _deny_first(conn, row, now):  # 거부했다고 먼저 알리지 않음
        return
    # hook(작업 세션이 listen 서명 답을 기다림)도 평소처럼 전문을 먼저 올리고 버튼을 담. 자리 비움은 그대로 (잘리면 거부)
    full = bool(too_long(row) and (row.get("full_summary") or not row.get("truncated")) and not row["danger"] and row.get("mode") in (None, HOOK)
                and getattr(ch, "send_buttons", None) and _post_full(conn, ch, row, thread_ref, log))
    # Slack 은 질문 전문(표·확인 항목)·명령이 채널·DM 목록에 길게 보이지 않게 머리 글 + 스레드 답글로 나눔
    body = detail(row) if ch.name == "slack" and not full else ""
    threaded = bool(body)
    text, buttons = compose(conn, row, threaded, full)
    send = getattr(ch, "send_buttons", None)
    if buttons and row["kind"] == "permission" and _posted_size(ch, text) > POST_MAX:  # 채널이 글 끝을 자르면 명령이 안 보임
        text, buttons = _clip(text, POST_MAX // 5) + "\n\n" + t("명령이 길어 전체를 못 보여 줌 — 컴퓨터에서 확인해 주세요"), []
    actionable = bool(send and buttons) or row["kind"] == "question"
    try:
        ext = send(thread_ref, text, buttons) if send and buttons else ch.reply(thread_ref, text, None)
        if actionable and not ext:
            raise ValueError("channel did not return a message ID")
    except Exception as e:
        log(f"remote 보내기 실패: {type(e).__name__}: {e}")
        with conn:
            conn.execute("UPDATE remote_ask SET state = 'failed' WHERE token = ?", (row["token"],))
            _ledger(conn, now, row["token"])
        return
    if threaded:
        try:
            ch.reply(thread_ref, body, ext)
        except Exception as e:  # 머리 글은 이미 갔으므로 다시 보내지 않음 (답글 라우팅은 머리 글 기준)
            log(f"remote 상세 보내기 실패: {type(e).__name__}: {e}")
            if actionable and row["kind"] == "permission":  # 명령이 안 보이는 버튼은 쓸 수 없게
                with conn:
                    conn.execute("UPDATE remote_ask SET state = 'failed', thread_ref = ?, external_id = ?, sent_at = ? WHERE token = ?",
                                 (thread_ref, ext, now, row["token"]))
                    _ledger(conn, now, row["token"])
                _edit(ch, {**row, "thread_ref": thread_ref, "external_id": ext, "sent_text": text, "sent_channel": ch.name},
                      t("명령을 올리지 못해 버튼을 내림 — 컴퓨터에서 확인해 주세요"), log)
                return
    if row.get("origin_at"):  # 다시 발급한 것: 앞 글의 버튼을 내림 → 한 창에 쓸 수 있는 버튼 글은 하나
        for old in _rows(conn, "session_id = ? AND kind = ? AND state = 'reissued' AND COALESCE(origin_at, created_at) = ? "
                         "AND summary = ? AND wait_key IS ? AND external_id IS NOT NULL AND sent_channel = ? "
                         "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                         (row["session_id"], row["kind"], row["origin_at"], row["summary"], row.get("wait_key"), ch.name)):
            if not row["danger"]:
                _edit(ch, old, t("새 확인 버튼을 보냄"), log)
            elif runask.offered(row["token"]):
                _edit(ch, old, t("새 승인 코드를 승인 전용 대화로 보냄"), log)
    if actionable:
        from stoner import hiddenask
        hiddenask.posted(row, ch.name)
    state = "sent" if actionable else "done"
    with conn:
        conn.execute("UPDATE remote_ask SET state = ?, sent_at = ?, thread_ref = ?, external_id = ?, sent_text = ?, sent_channel = ? "
                     "WHERE token = ?", (state, now, thread_ref, ext, text, ch.name, row["token"]))
        _ledger(conn, now, row["token"])


def _post_worker_notice(conn, ch, row: dict, now: float, thread_ref: str | None, log) -> None:
    if not _worker_channel(conn, ch.name, thread_ref):
        return
    sid = row["session_id"]
    eligible = enabled(conn) and now - row["created_at"] < ttl(conn)
    # 실제 발송할 채널과 대화가 정해진 뒤, 같은 키의 이전 발송 영수증을 확인하고 원자적으로 발송을 선점.
    with conn:
        claimed = conn.execute(
            """
            UPDATE remote_ask SET state = CASE WHEN ? AND EXISTS (
                SELECT 1 FROM session_wait w JOIN agent_session s USING (session_id)
                WHERE w.session_id = remote_ask.session_id
                  AND w.reason = 'permission' AND w.cleared_at IS NULL AND w.since <= remote_ask.created_at
                  AND s.ended_at IS NULL AND s.continued_in IS NULL
                  AND NOT EXISTS (
                    SELECT 1 FROM remote_ask r WHERE r.session_id = w.session_id AND r.mode = remote_ask.mode
                      AND r.created_at >= w.since
                      AND (r.state = 'posting' OR (r.state = 'done' AND r.worker_notice_channel IS NOT NULL))
                  )
                  AND NOT EXISTS (
                    SELECT 1 FROM remote_ask r WHERE r.session_id = w.session_id AND r.mode = remote_ask.mode
                      AND r.created_at >= w.dispatcher_wait_since AND r.created_at < w.since
                      AND r.worker_wait_key = w.dispatcher_wait_key AND r.worker_wait_key = remote_ask.worker_wait_key
                      AND r.state = 'done' AND r.worker_notice_channel = ? AND r.thread_ref = ?
                      AND r.sent_at IS NOT NULL AND r.external_id IS NOT NULL
                  )
            ) THEN 'posting' ELSE 'stale' END
            WHERE token = ? AND state = 'queued' RETURNING state
            """,
            (eligible, ch.name, thread_ref, row["token"]),
        ).fetchone()
    if claimed != ("posting",):
        return
    name = sid[:8] if re.fullmatch(r"[A-Za-z0-9-]+", sid) else "Codex"
    try:
        external_id = ch.reply(thread_ref, t("⏳ {name}: Codex 승인 대기 — 컴퓨터에서 확인", name=name), None)
        if not external_id:
            raise ValueError("channel did not return a message ID")
    except Exception as e:
        with conn:
            conn.execute("UPDATE remote_ask SET state = 'failed' WHERE token = ? AND state = 'posting'", (row["token"],))
        log(f"Codex approval notice failed: {type(e).__name__}: {e}")
        return
    with conn:
        conn.execute("UPDATE remote_ask SET state = 'done', sent_at = ?, worker_notice_channel = ?, thread_ref = ?, external_id = ? "
                     "WHERE token = ? AND state = 'posting'", (now, ch.name, thread_ref, external_id, row["token"]))


POST_MAX = 2900   # 버튼 글 하나의 길이. Slack section 상한 3000, Telegram 은 3896 에서 자름


def _posted_size(ch, text: str) -> int:
    return len(html.escape(text, quote=False)) if ch.name == "slack" else len(text)


def _post_full(conn, ch, row: dict, thread_ref: str, log) -> bool:
    """잘린 요청의 전체 내용을 버튼 글보다 먼저 보냄: 머리 글 + 그 답글(Slack 스레드)로 나눠서. 다 보냈으면 True.
    하나라도 실패하면 False → 버튼 없이 보냄 (안 보이는 내용을 승인하지 않게)."""
    full = shown(row, full=True)
    if len(full) > SHOWN_MAX or _oversize(row):
        return False
    try:
        title = t("📄 {name} 요청 전체 ({n}자) — 아래 답글에 이어짐", name=_name(conn, row["session_id"]), n=len(full))
        head = ch.reply(thread_ref, "\n".join(filter(None, [_risk_line(row), title])), None)
        for part in split_text(full, FULL_PART):
            ch.reply(thread_ref, _fence(part) if row["kind"] == "permission" else part, head)
    except Exception as e:
        log(f"remote 전체 내용 보내기 실패: {type(e).__name__}: {e}")
        return False
    return True


KIND_NAMES = {"permission": "권한 확인", "choice": "질문", "question": "입력 대기"}


def forward_text(conn, row: dict, channel: str, sent: bool | None = None) -> str:
    """dispatcher 에 넘길 질문. 위험 작업은 채널 글과 달리 비밀값을 가린 전문·요약을 붙임 (dangerbrief, 설정으로 끔).
    sent: stoner 가 버튼을 바로 보냈으면 True, 보내려다 실패했으면 False."""
    kind = KIND_NAMES.get(row["kind"], row["kind"])
    lines = [t("[원격 질문 · {kind}] {name} · token {token}", kind=t(kind), name=_name(conn, row["session_id"]),
               token=row["token"])]
    brief = bool(row["danger"]) and row["kind"] == "permission" and dangerbrief.enabled(conn)
    if brief or (row.get("waived") and dangerbrief.enabled(conn)):  # 머리에 (원격 승인 세션으로 푼 위험 작업도): 아래 전문·대상·폴더가 채널·턴 요약(텔레그램으로 감)으로 퍼지지 않게
        lines.append(dangerbrief.warning())
    if row["kind"] == "permission" and row["tool_name"]:
        lines.append(t("도구: {tool}", tool=_one_line(row["tool_name"])))
    if line := _act_line(row):
        lines.append(line)
    if row["danger"]:
        if runask.offered(row["token"]):  # 코드는 넣지 않음 (승인 전용 대화에만)
            lines.append(t("⚠️ 위험 작업({kind}) — 내용 가림·버튼 없음. 내용과 승인 코드는 사용자 승인 전용 대화로 보냄 "
                           "(사용자가 거기서 /run 코드로 허용·거부) — 사용자에게는 이 안내 문장만 알릴 것", kind=t(row["danger"])))
        else:
            lines.append(t("⚠️ 위험 작업({kind}) — 내용 가림·버튼 없음. 원격으로 답할 방법 없음 (컴퓨터에서만) — 사용자에게는 이 안내 문장만 알릴 것",
                           kind=t(row["danger"]) if row["danger"] != "?" else shown(row)[:200]))
            from stoner import approval_session
            if row["kind"] == "permission" and not row.get("mode") and approval_session.hours(conn) > 0:
                lines.append(t("→ 밖이면 이 봇과의 1:1 대화에 아무 말이나 보낸 뒤 /pending 을 보내면 버튼을 받음"))
        if brief:  # dispatcher 전용: 가린 전문·요약 (채널 글은 그대로 가림)
            kinds = dangers(f"{row['tool_name'] or ''}\n{row['summary']}", row.get("command"))
            lines += dangerbrief.lines(row, kinds or ([row["danger"]] if row["danger"] != "?" else []), row.get("cwd"))
    else:
        lines += ["", shown(row) if row["kind"] == "permission" else row["summary"]]
        if row["options"]:
            lines.append(t("보기: {options}", options=" · ".join(
                f"{i}. {label}" for i, label in enumerate(json.loads(row["options"]), 1))))
        if too_long(row) and not ((row.get("full_summary") or not row.get("truncated")) and row.get("mode") in (None, HOOK)):
            lines.append(t("명령이 길어 버튼 없음 (컴퓨터에서 확인)"))
    lines.append("")
    if sent:
        lines.append(t("→ 버튼은 stoner 가 사용자에게 이미 보냄. 따로 알리거나 --ask 를 붙이지 말 것. 사용자가 못 받았다고 하면 "
                       "`stoner send --to channel:{channel} --ask {token} \"...\"` 로 새 버튼을 보냄", channel=channel, token=row["token"]))
        return "\n".join(lines)
    if sent is False:
        lines.append(t("⚠️ stoner 가 버튼을 바로 보내려다 실패함 (갔는지 모름)"))
    if row["kind"] == "permission":
        lines.append(t("→ 사용자에게 짧게 알리고 `stoner send --to channel:{channel} --ask {token} \"...\"` 로 버튼을 붙일 것. "
                       "승인은 사용자가 버튼을 눌러야만 됨", channel=channel, token=row["token"]))
        lines.append(t("버튼이 만료돼도 창이 아직 열려 있으면 같은 --ask {token} 로 새 버튼이 발급됨 (사용자는 /pending 으로도 받음)",
                       token=row["token"]))
    elif row["kind"] == "question":  # 입력 대기는 버튼이 없어 --ask 로 붙이면 요약과 같은 내용이 한 번 더 올라감
        lines.append(t("→ --ask 없이 답에 필요한 내용까지 요약해 알리고, 사용자가 글로 답하면 `stoner remote answer {token} <답> --ref <답 메시지 id>`",
                       token=row["token"]))
    else:
        lines.append(t("→ `--ask {token}` 로 질문을 붙일 것. 사용자가 그 질문 글에 답장하면 "
                       "`stoner remote answer {token} <답> --ref <답 메시지 id>`",
                       token=row["token"]))
    return "\n".join(lines)


def act(row: dict) -> actkind.Verdict | None:
    """권한 확인이 무슨 종류의 일인지 (actkind). 판정하다 오류가 나면 None, 상한을 넘으면 over → 바로 보내지 않고 dispatcher 를 거침."""
    try:
        from stoner import confine
        cwd = row.get("cwd")
        root = confine.git_root(Path(cwd)) if cwd else None  # 하위 폴더에서 일해도 저장소 전체가 작업 폴더
        return actkind.judge(row["tool_name"] or "", _asked(row), cwd, [root or cwd] if cwd else None)
    except Exception:  # 판정은 글자를 읽는 것뿐이라 어떤 명령이 와도 확인 창을 보내는 일이 멈추면 안 됨
        return None


def _risk_line(row: dict) -> str | None:
    """위험한 일이면 글의 첫 줄에 둘 표시."""
    if row.get("waived"):
        return t("⚠️ 위험 패턴({kind}) — 원격 승인 세션 중이라 버튼으로 답함 (/revoke 로 끝냄)", kind=t(row["waived"]))
    found = act(row) if row["kind"] == "permission" and not row["danger"] else None
    return t("⚠️ 종류: {kinds}", kinds=" · ".join(t(k) for k in found.kinds)) if found and found.kinds else None


ACT_NAMES, ACT_NAME_MAX = 3, 80  # 글에 적는 스크립트 수 · 이름 길이


def _act_line(row: dict) -> str | None:
    """글에 붙이는 종류. 표에서 다 찾은 보통 일이면 없음 (안전하다고 적지 않음). 스크립트·코드는 무엇을 실행하는지 말함."""
    if row["kind"] != "permission" or row["danger"] or row.get("waived"):  # 위험 분류 줄이 따로 있음
        return None
    found = act(row)
    lines = [line] if (line := _risk_line(row)) else []
    for where in dict.fromkeys(w for w, _ in found.runs) if found else ():
        names = [_one_line(name)[-ACT_NAME_MAX:] for w, name in found.runs if w == where]
        more = f" +{len(names) - ACT_NAMES}" if len(names) > ACT_NAMES else ""
        lines.append(t(where, names=dangerbrief.scrub(", ".join(names[:ACT_NAMES])) + more))
    if not found or not found.known and not found.kinds:
        lines.append(t("❔ 종류를 알아보지 못함: 명령을 읽고 눌러 주세요"))
    return "\n".join(lines) or None


def _buttoned(ch, row: dict) -> bool:
    """설명 없이도 기록만으로 버튼 글을 만들 수 있는 권한 확인. 위험 작업(원격 승인 세션으로 푼 것·actkind 가 위험으로 본 것도)·
    버튼 없는 것·질문은 dispatcher 를 거침."""
    if row["kind"] != "permission" or row["danger"] or row.get("waived") or _oversize(row):
        return False
    found = act(row)
    return (found is not None and not found.over and not found.kinds and not row.get("mode") and bool(row["tool_name"])
            and bool(getattr(ch, "send_buttons", None)) and bool(row.get("full_summary") or not too_long(row) or not row.get("truncated")))


def relay_max(conn) -> float:
    try:
        return max(0.0, float(store.get_setting(conn, RELAY_MAX, "0")))
    except ValueError:
        return 0.0


def _tell_sent(conn, ch, disp: str, row: dict, now: float) -> None:
    """바로·대신 보낸 결과를 dispatcher 에 한 번 알림. 갔으면 깨우지 않고(다음 턴에 봄), 못 보냈으면 깨워서 --ask 로 새 버튼을 보내게 함.
    못 보낸 것은 failed 로 둠: 다시 넘긴 상태로 되돌리면 채널이 막힌 동안 RELAY_MAX 마다 또 보냄."""
    from stoner import ingress, mailbox
    state = conn.execute("SELECT state FROM remote_ask WHERE token = ?", (row["token"],)).fetchone()[0]
    if state not in ("sent", "done", "failed"):
        return
    body = forward_text(conn, row, ch.name, sent=state != "failed")
    with conn:
        if state != "failed":
            mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=disp, body=body, now=now, priority="low")
        else:
            ingress.tell(conn, disp, body, now)


def restore(conn, ch, now: float, log=lambda *_: None) -> None:
    """listen 이 다시 뜬 뒤: 앞 listen 이 보낸 버튼으로는 허용할 수 없으므로(hiddenask.seen), 창이 아직 화면에 떠 있으면 새 버튼을
    보낼 차례에 넣음. 창마다 한 번. 상시 실행(listen)만 부름: --once 는 끝나면 그 버튼도 못 써서 부를 때마다 새 글이 됨."""
    from stoner import hiddenask
    if not getattr(ch, "send_buttons", None) or not enabled(conn):
        return
    screens: dict = {}
    for row in _rows(conn, "state = 'sent' AND kind = 'permission' AND mode IS NULL AND danger IS NULL AND sent_channel = ? "
                     "AND created_at > ? ORDER BY created_at", (ch.name, now - ttl(conn))):
        if hiddenask.seen(row) or 0 <= now - _LOOKED.get(row["token"], 0) < LOOK_SEC:
            continue
        _LOOKED[row["token"]] = now  # 화면을 못 읽었으면 LOOK_SEC 뒤에 다시
        if not _renotify(conn, row, screens):
            continue
        try:
            with conn:
                new = reissue(conn, row, now)
        except ValueError:
            continue
        log(f"remote: listen 이 다시 떠 새 버튼을 보냄 {row['token']} → {new}")


def flush(conn, ch, now: float, thread_ref: str | None, log=lambda *_: None, *, live=None) -> None:
    """보낼 차례인 것을 dispatcher 에 넘기거나 채널로 보내고, 만료·컴퓨터에서 처리된 것은 버튼을 내림."""
    # M2a/M2c: every permission row still kept (7-day retention). Each write dual-writes itself, here and in the
    # answer/reissue paths outside this pass; the catch-up at the end re-projects these and marks anything it still has
    # to add as 'sync', so a missed dual-write, a decision included, raises the missing-event rate (caught_by_sync)
    touched = {r[0] for r in conn.execute("SELECT token FROM remote_ask WHERE kind = 'permission'")}
    screens: dict = {}  # 이번 회차에 읽은 화면
    try:
        keep_subagent_waits(conn, now, screens)
    except Exception as e:  # 표시만 늦음: 버튼·만료 정리는 계속
        log(f"subagent wait error: {type(e).__name__}: {e}")
    disp = None
    if conn.execute("SELECT 1 FROM remote_ask WHERE state IN ('queued', 'forwarded') "
                    "AND mode IS NOT ? LIMIT 1", (CODEX_WORKER,)).fetchone():
        disp = live_dispatcher(conn, live)
    longest = relay_max(conn) if disp else 0.0
    direct = store.get_setting(conn, VIA_DISPATCHER, VIA_DEFAULT).strip().lower() == "buttons"
    for row in _rows(conn, "state = 'forwarded' AND mode IS NOT ?", (CODEX_WORKER,)):
        if _away_deferred(row):  # 예전 버전이 dispatcher 에 넘긴 것: 답할 길이 없음 → 닫고 넘긴 메시지도 만료
            with conn:
                conn.execute("UPDATE remote_ask SET state = 'skipped' WHERE token = ?", (row["token"],))
                _ledger(conn, now, row["token"])
                if row["forward_msg"]:
                    conn.execute("UPDATE message SET expires_at = ? WHERE id = ? AND (expires_at IS NULL OR expires_at > ?)",
                                 (now, row["forward_msg"], now))
            continue
        if row["ask_msg"] is not None:
            if getattr(ch, "send_buttons", None):
                sent = conn.execute("SELECT channel, thread_ref FROM outbound WHERE message_id = ? AND status = 'sent'",
                                    (row["ask_msg"],)).fetchone()
                if sent and sent[1]:
                    channel = sent[0]
                    if _normal_choice(row):
                        origin = _choice_origin(conn, row, row["ask_msg"])
                        channel = origin[0] if origin else channel
                    if ch.name == channel and not _moved_on(conn, row) and now - row["created_at"] < ttl(conn):
                        post(conn, ch, row, sent[1], now, log)
            continue
        picked = conn.execute("SELECT 1 FROM delivery WHERE message_id = ?", (row["forward_msg"],)).fetchone()
        late = 0 < longest <= now - row["forwarded_at"] and _buttoned(ch, _waived(row, ch.name, now))
        if disp and row["session_id"] != disp and not late and (picked or now - row["forwarded_at"] < FORWARD_WAIT):
            continue
        with conn:  # dispatcher 가 안 가져감·사라짐 → 아래에서 채널로 바로. 넘긴 메시지는 늦게 전달되지 않게 만료
            queued = conn.execute("UPDATE remote_ask SET state = 'queued' WHERE token = ? AND state = 'forwarded' "
                                  "AND ask_msg IS NULL", (row["token"],)).rowcount
            if queued:
                _ledger(conn, now, row["token"])
                conn.execute("UPDATE message SET expires_at = ? WHERE id = ?", (now, row["forward_msg"]))
    for row in _rows(conn, "state = 'queued' AND mode = ?", (CODEX_WORKER,)):
        _post_worker_notice(conn, ch, row, now, thread_ref, log)
    for row in _rows(conn, "state = 'queued' AND mode IS NOT ?", (CODEX_WORKER,)):
        if _normal_choice(row) and _moved_on(conn, row):
            with conn:
                conn.execute("UPDATE remote_ask SET state = 'skipped' WHERE token = ? AND state = 'queued'",
                             (row["token"],))
            continue
        target_thread = thread_ref or (row["thread_ref"] if row["choice_author"] else None)
        if not target_thread:
            continue
        row = _waived(row, ch.name, now)  # 원격 승인 세션 중: 위험 작업도 일반 확인처럼 (dispatcher 중계·버튼)
        if row["danger"] and not row.get("mode"):  # 위험 작업: 쓸 수 있으면 승인 전용 대화에 전체 내용·코드 (runask.py)
            runask.offer(conn, ch, row, now, log)
        # 터미널을 모르면 원격으로 답할 수 없음 → 알리지 않음 (자리 비움은 hook 이 답함, 위험 작업은 경고라 알림)
        # hook 이 Codex 확인 창에 맡긴 자리 비움 요청(_away_deferred)도: 예전 hook·늦은 커밋으로 queued 여도 버튼 없음
        if _away_deferred(row) or (row.get("mode") not in ("away", HOOK) and not row["danger"]
                                   and not _surface(conn, row["session_id"])):
            with conn:
                conn.execute("UPDATE remote_ask SET state = 'skipped' WHERE token = ?", (row["token"],))
                _ledger(conn, now, row["token"])
            continue
        if not _deny_first(conn, row, now):
            continue
        buttoned = _buttoned(ch, row)
        if buttoned and _passed(conn, row, screens):  # 보내기 직전에: 그 사이 컴퓨터에서 답했으면 버튼을 보내지 않음
            with conn:
                if conn.execute("UPDATE remote_ask SET state = 'stale' WHERE token = ? AND state = 'queued'", (row["token"],)).rowcount:
                    _ledger(conn, now, row["token"])
            continue
        # dispatcher 자신의 확인 창은 dispatcher 가 그 창에 멈춰 있어 넘겨도 처리 못 함 → 채널로 바로
        # hook 이 기다리는 요청(mode=hook)은 기다림(기본 90초)이 dispatcher 대기(FORWARD_WAIT)보다 짧아 채널로 바로
        if disp and row["session_id"] != disp and not row["forwarded_at"] and row.get("mode") != HOOK:
            if direct and buttoned:
                post(conn, ch, row, target_thread, now, log)
                _tell_sent(conn, ch, disp, row, now)
                continue
            from stoner import ingress
            with conn:
                mid = ingress.tell(conn, disp, forward_text(conn, row, ch.name), now)
                forwarded = conn.execute("UPDATE remote_ask SET state = 'forwarded', forwarded_at = ?, forward_msg = ? "
                                         "WHERE token = ? AND state = 'queued'", (now, mid, row["token"])).rowcount
                if forwarded:
                    _ledger(conn, now, row["token"])
            continue
        post(conn, ch, row, target_thread, now, log)
        if longest and buttoned and row["forward_msg"]:  # 늦어서 대신 보냄
            _tell_sent(conn, ch, disp, row, now)
    from stoner import hiddenask
    for token, text in hiddenask.settled().items():  # 두 번째 확인으로 끝난 요청: 첫 글의 버튼을 내림
        for row in _rows(conn, "token = ?", (token,)):
            _edit(ch, row, text, log)
    limit = ttl(conn)
    for token in [k for k, at in _LOOKED.items() if now - at > PENDING_WINDOW]:
        del _LOOKED[token]
    try:
        remind = float(store.get_setting(conn, "remote_remind_sec", "600"))
    except ValueError:
        remind = 600
    if remind > 0 and thread_ref and enabled(conn):
        # The default button TTL may expire just before the first reminder is due.
        for row in _rows(conn, "state IN ('sent', 'expired') AND kind IN ('permission', 'choice') AND mode IS NULL "
                         "AND sent_channel = ? AND thread_ref = ? AND origin_at IS NULL AND sent_at <= ? "
                         "AND created_at > ? AND danger IS NULL AND truncated = 0",
                         (ch.name, thread_ref, now - remind, now - PENDING_WINDOW)):
            if row.get("agent_id") and _moved_on(conn, row):  # 만료된 행은 하루 동안 남음 → 화면은 드문드문
                if now - _LOOKED.get(row["token"], 0) < LOOK_SEC:
                    continue
                _LOOKED[row["token"]] = now
            if not _renotify(conn, row, screens):
                continue
            try:
                with conn:
                    token = reissue(conn, row, now, state="recorded")
            except ValueError:
                continue
            touched.add(token)
            post(conn, ch, _rows(conn, "token = ?", (token,))[0], thread_ref, now, log)
    for row in _rows(conn, "state IN ('timeout', 'cancelled')"):  # 자리 비움 hook 이 끝낸 것
        timeout = row["state"] == "timeout"
        with conn:
            # hook 이 거부를 돌려줌 → 창이 없음. closed_at 이 없으면 만료된 버튼처럼 아직 기다리는 것으로 보임
            conn.execute("UPDATE remote_ask SET state = ?, closed_at = COALESCE(closed_at, ?) WHERE token = ?",
                         ("expired" if timeout else "stale", now if timeout and row.get("mode") == "away" else None, row["token"]))
            _ledger(conn, now, row["token"])
        if row.get("mode") == CODEX_WORKER:
            if row["thread_ref"] == thread_ref and _worker_channel(conn, ch.name, thread_ref):
                _edit(ch, {**row, "sent_text": ""}, t("⌛ 만료"), log)
        else:
            _edit(ch, row, t("⌛ 답이 없어 거부함") if timeout else t("자리 비움 해제 — 컴퓨터에서 확인"), log)
    # A choice whose key delivery is unknown (press timed out) stays 'sending' so it is never typed twice.
    # Close it once the button would have expired, so it does not stay open forever.
    for row in _rows(conn, "state = 'sending' AND created_at <= ?", (now - limit,)):
        if row.get("choice_author") and row["choice_author"].split(":", 1)[0] != ch.name:
            continue
        with conn:
            changed = conn.execute("UPDATE remote_ask SET state = 'stale' WHERE token = ? AND state = 'sending'",
                                   (row["token"],)).rowcount
            if changed:
                _ledger(conn, now, row["token"])
        if changed:
            _edit(ch, row, t("키 입력 결과를 모름 — 컴퓨터에서 확인"), log)
    for row in _rows(conn, "state IN ('sent', 'forwarded')"):
        if row.get("choice_author") and row["choice_author"].split(":", 1)[0] != ch.name:
            continue
        if row.get("mode") == CODEX_WORKER:
            continue  # old button rows are inert and cleaned up on listener startup
        is_away = row.get("mode") == "away"
        life = QUESTION_TTL if row["kind"] == "question" else limit + (AWAY_MARGIN * 2 if is_away else 0)
        if row.get("mode") == "away-key" and now - row["created_at"] > life and not _passed(conn, row, screens):
            denied = _deny_on_screen(conn, row)  # 자리 비움 중 답이 없음 → 기본 거부
            with conn:
                if not conn.execute(f"UPDATE remote_ask SET state = 'expired', closed_at = ? WHERE token = ? AND state = ? AND (? OR {_FREE})",
                                    (now if denied else row.get("closed_at"), row["token"], row["state"], denied, time.time() - CLAIM_SEC)).rowcount:
                    continue  # 그 사이 사용자가 답했거나 답하는 중
                _ledger(conn, now, row["token"])
            _edit(ch, row, t("⌛ 답이 없어 거부함") if denied else t("⌛ 만료"), log)
            continue
        renotify = False
        if now - row["created_at"] >= life:
            new, suffix = "expired", t("⌛ 만료")
            renotify = bool(row.get("sent_at")) and _renotify(conn, row, screens)  # 사용자가 버튼을 본 것만
            if renotify:
                suffix = t("⌛ 만료 — 창은 아직 열려 있음. /pending 으로 새 버튼")
        elif row["kind"] != "question" and not is_away and _moved_on(conn, row):
            if _behind_another(conn, row) and (screen := _session_screen(conn, row["session_id"], screens)) is not None and (
                    not screen.strip() or dialog_shown(screen)):
                continue  # 아직 창이 떠 있거나 화면을 못 읽음 → 다음 회차에 다시 봄
            if _subagent_open(conn, row, screens):
                continue
            new, suffix = "stale", t("✅ 컴퓨터에서 처리됨")
        else:
            continue
        with conn:
            changed = conn.execute("UPDATE remote_ask SET state = ? WHERE token = ? AND state = ?",
                                   (new, row["token"], row["state"])).rowcount
            if changed:
                _ledger(conn, now, row["token"])
        if not changed:
            continue
        _edit(ch, row, suffix, log)
        where = row.get("thread_ref") or thread_ref
        if renotify and where:  # 버튼을 고친 것만으로는 휴대폰에 알림이 안 감 → 새 글 1회 (만료는 한 번만 일어남)
            try:
                ch.reply(where, t("⌛ {name} 확인 버튼 만료 — 창은 아직 열려 있음. /pending 을 보내면 새 버튼을 받음 "
                                  "(컴퓨터에서 답해도 됨)", name=_name(conn, row["session_id"])), None)
            except Exception as e:
                log(f"remote 만료 알림 실패: {type(e).__name__}: {e}")
    try:
        runask.flush(conn, ch, now, log)
    except Exception as e:  # 여기서 문제가 나도 나머지 정리는 계속
        log(f"risky ask flush error: {type(e).__name__}: {e}")
    with conn:
        conn.execute("DELETE FROM remote_ask WHERE created_at < ?", (now - 7 * 86400,))
        expired = [r[0] for r in conn.execute(
            "UPDATE remote_ask SET state = 'expired' WHERE state = 'recorded' AND created_at < ? RETURNING token",
            (now - QUESTION_TTL,))]
        _ledger(conn, now, *expired)
        # Guarded catch-up of the kept rows (never blocks the clean-up above or the rest of the listen loop).
        # Never deletes ledger rows: a closed item the 7-day clean-up removed is not drift (approval.mismatches).
        # Chunked so a large week stays under SQLite's bound-variable limit (~80 ms per 10,000 rows when unchanged)
        from stoner import approval
        tokens = sorted(touched)
        for i in range(0, len(tokens), 5000):
            approval.catch_up(conn, approval.REMOTE, tokens[i:i + 5000], now)


LOOK_SEC = 60.0
_LOOKED: dict[str, float] = {}  # 토큰 → 본 대화가 넘어간 하위 에이전트 요청의 화면을 마지막으로 본 때


def _renotify(conn, row: dict, screens: dict | None = None) -> bool:
    """만료된 버튼의 창이 아직 열려 있어 '/pending 으로 새 버튼' 을 알릴지. 다시 줄 수 없는 것(위험·긴 명령·자리 비움)과
    stoner watchdog 이 곧 자동 거부할 dispatcher 자신의 창(failover_deny_sec)은 알리지 않음."""
    if row["kind"] == "question" or row.get("mode") or row["danger"] or (row.get("truncated") and not row.get("full_summary")):
        return False
    from stoner import failover, ingress
    role = ingress.get_role(conn)
    if role and role.session_id == row["session_id"] and failover.setting(conn, "failover_deny_sec") > 0:
        return False
    return _open_on_screen(conn, row, screens)


def _screen(term: adapters.Term, lines: int = 40) -> str:
    if term.kind == "herdr":
        return run(["herdr", "pane", "read", term.id, "--source", "visible", "--lines", str(lines)], timeout=5) or ""
    if term.kind == "orca":
        out = run(["orca", "terminal", "read", "--terminal", term.id, "--screen", "--limit", str(lines), "--json"],
                  timeout=5)
        try:
            return "\n".join(json.loads(out)["result"]["terminal"]["tail"]) if out else ""
        except (ValueError, KeyError, TypeError):
            return ""
    exe = adapters.cmux_cli()
    return (run([exe, "read-screen", "--surface", term.id, "--lines", str(lines)], timeout=5,
                env=adapters._cmux_env()) or "") if exe else ""


def _cmux(*args: str) -> bool:
    exe = adapters.cmux_cli()
    return bool(exe) and run([exe, *args], timeout=10, env=adapters._cmux_env()) is not None


def _herdr(*args: str) -> bool:
    return run(["herdr", *args], timeout=10) is not None


def _orca(term: adapters.Term, text: str, enter: bool = False) -> bool:
    return run(["orca", "terminal", "send", "--terminal", term.id, "--text", text, *(["--enter"] if enter else [])],
               timeout=10) is not None


def escape(term: adapters.Term) -> bool:
    if term.kind == "herdr":
        return _herdr("pane", "send-keys", term.id, "esc")
    if term.kind == "orca":
        return _orca(term, "\x1b")  # --enter 없이 보내면 제어 바이트가 그대로 감
    return _cmux("send-key", "--force", "--surface", term.id, "escape")


def close(term: adapters.Term, *, workspaces: set[str] | None = None) -> bool:
    """그 터미널(cmux 탭·herdr pane·Orca 터미널)을 닫음. 거기서 도는 에이전트 프로세스도 같이 끝남 (cmux 는 그래서 --force 필요)
    → 닫아도 되는 세션인지는 부르는 쪽이 확인 (failover.close_old)."""
    if term.kind == "herdr":
        if workspaces is not None:
            from stoner import worktree_tabs
            if not worktree_tabs.herdr_managed(term.id, workspaces):
                return False
        return _herdr("pane", "close", term.id)
    if term.kind == "orca":
        return run(["orca", "terminal", "close", "--terminal", term.id, *_orca_tab_flag(term.id)], timeout=10) is not None
    args = _cmux_close_args(term.id, workspaces)
    return bool(args) and _cmux(*args)


def _cmux_close_args(surface: str, workspaces: set[str] | None = None) -> list[str] | None:
    """그 탭을 닫는 cmux 명령 인자. 탭이 있는 workspace·창을 늘 밝힘 — cmux 밖(launchd 감시기)에서는 workspace 를 안 주면
    close-surface 가 거절하고("requires --workspace or --window"), cmux 안에서는 부른 쪽 workspace 로 해석됨.
    workspace 의 마지막 탭은 close-surface 가 거절해서 그 workspace 를 닫음 (worktree_tabs 와 같음).
    고정(pinned) workspace 의 마지막 탭은 workspace 를 지우지 않게 닫지 않음. 탭을 못 찾으면 None."""
    exe = adapters.cmux_cli()
    out = run([exe, "--json", "--id-format", "both", "tree", "--all"], timeout=5, env=adapters._cmux_env()) if exe else None
    try:
        data = json.loads(out) if out else {}
    except ValueError:
        return None
    return cmux_close_args(data, surface, workspaces)


def cmux_close_args(data: dict, surface: str, workspaces: set[str] | None) -> list[str] | None:
    for win in data.get("windows") or []:
        for ws in win.get("workspaces") or []:
            if workspaces is not None and ws.get("title") not in workspaces:
                continue
            ids = [x.get("id") for pane in ws.get("panes") or [] for x in pane.get("surfaces") or []]
            if surface not in ids or not ws.get("id") or not win.get("id"):
                continue
            where = ["--workspace", ws["id"], "--window", win["id"]]
            if ids == [surface]:
                return None if ws.get("pinned") else ["close-workspace", *where, "--force"]
            return ["close-surface", "--force", "--surface", surface, *where]
    return None


def _orca_tab_flag(handle: str) -> list[str]:
    """Orca 탭에 그 터미널 하나뿐이면 탭째 닫음(--tab, 안 붙이면 빈 탭이 남음). 분할된 다른 pane 이 있으면 그 pane 만."""
    out = run(["orca", "terminal", "list", "--json"], timeout=5)
    try:
        terms = json.loads(out)["result"]["terminals"] if out else []
    except (ValueError, KeyError, TypeError):
        return []
    tab = next((x.get("tabId") for x in terms if x.get("handle") == handle), None)
    return ["--tab"] if tab and sum(x.get("tabId") == tab for x in terms) == 1 else []


def press(term: adapters.Term, kind: str, choice: str) -> bool | None:
    """확인 창에 키 입력. cmux 는 확인 창 안이라 --force 필요 (창이 열려 있으면 기본으로 거절)."""
    if kind == "permission" and choice == "n":
        return escape(term)
    if kind == "permission" and choice != "y":
        return False
    key = "1" if kind == "permission" else choice
    if term.kind == "herdr":
        sent = _herdr("pane", "send-text", term.id, key)
    elif term.kind == "orca":
        sent = _orca(term, key)
    else:
        sent = _cmux("send", "--force", "--surface", term.id, key)
    # Adapter failures include timeouts after delivery. Only a known non-delivery can be retried.
    return sent if sent or kind != "choice" else None


def type_in(term: adapters.Term, text: str) -> bool:
    """입력창에 글을 넣고 보냄. 쓰던 글·확인 창이 있으면 cmux 가 거절 (--force 안 씀),
    herdr 는 확인 창(blocked)일 때 거절. Orca 는 확인 창에서 거절하는지 확인 못 해서 화면에 확인 창이 보이면
    안 보냄 (herdr·Orca 모두 쓰던 글은 못 가림)."""
    if term.kind == "herdr":
        return _herdr("agent", "prompt", term.id, text)
    if term.kind == "orca":
        return not any(m in _screen(term) for m in DIALOG_MARKS) and _orca(term, text, enter=True)
    return _cmux("paste", "--surface", term.id, "--submit", "--", text)


DENY_WAIT = 20.0   # 자리 비움 중 거부할 창을 못 찾으면 이만큼 다시 시도한 뒤 못 닫았다고 알림
DENY_SETTLE = 1.0  # 단축키 거부 뒤 화면이 바뀔 때까지 기다리는 초


def _typed(screen: str) -> str:
    """화면 맨 아래 입력창에 쓰여 있는 글 (입력 줄이 없으면 빈 문자열)."""
    line = next((x for x in reversed(_bottom(screen)) if _input_line(x)), "")
    return line[1:].strip()


def deny_card(term: adapters.Term) -> bool:
    """새 Claude 단축키 줄 창을 화면에 적힌 거부 키(ctrl+x d)로 거부. cmux 만 — herdr·Orca 는 키 조합을 확인 못 해서 안 보냄
    (보냈다고 '거부함' 으로 잘못 알리지 않게)."""
    if term.kind != "cmux":
        return False
    return _cmux("send-key", "--force", "--surface", term.id, "ctrl+x") and _cmux("send-key", "--force", "--surface", term.id, "d")


REFUSE_WAITS = (0.15, 0.25, 0.4, 0.7)  # 12-25 실측: Claude·Codex 창은 Esc 뒤 0.1초쯤에 닫힘
REFUSED = {"open": "거부를 보냈지만 확인창이 아직 열려 있음 — 탭에서 확인하세요",
           "unknown": "거부를 보냈지만 창이 닫혔는지 화면을 읽지 못함 — 탭에서 확인하세요",
           "unsupported": "이 터미널에는 이 창의 거부 키(ctrl+x d)를 보낼 수 없음 — 탭에서 거부해 주세요",
           "unsent": "키 입력 실패"}


def _same_prompt(before: str, after: str) -> bool:
    """거부를 보내기 전의 창이 아직 떠 있는지. 가를 수 없으면 떠 있다고 봄."""
    from stoner import claude_dialog
    if not dialog_shown(before):
        return _norm_screen(before).split() == _norm_screen(after).split()
    if not dialog_shown(after):
        return False
    codex = codex_dialog(before), codex_dialog(after)
    if all(codex):
        return codex[0]["hash"] == codex[1]["hash"]
    claude = claude_dialog.read(before), claude_dialog.read(after)
    return not all(claude) or claude[0] == claude[1]


def after_key(term: adapters.Term, screen: str, lines: int = 40) -> tuple[str, str]:
    """screen 의 창에 답을 보낸 뒤 정말 닫혔는지 다시 읽음: (closed · open · unknown(못 읽음), 지금 화면)."""
    after = ""
    for wait in REFUSE_WAITS:
        time.sleep(wait)
        after = _screen(term, lines)
        if after.strip() and not _same_prompt(screen, after):
            return "closed", after
    return "open" if after.strip() else "unknown", after


def refuse(term: adapters.Term, screen: str, lines: int = 40) -> str:
    """screen 에 떠 있는 권한 확인창을 거부하고 정말 닫혔는지 다시 읽음: closed · open · unknown(못 읽음) · unsupported · unsent."""
    card = card_shown(screen)
    if card and term.kind != "cmux":
        return "unsupported"
    if not (deny_card(term) if card else press(term, "permission", "n")):
        return "unsent"
    went, after = after_key(term, screen, lines)
    if went != "closed" and card and _typed(after) == _typed(screen) + "d":  # ctrl+x 가 안 먹음 (_deny_claimed 와 같음)
        _cmux("send-key", "--force", "--surface", term.id, "backspace")
    return went


def _deny_on_screen(conn, row: dict, shared: bool = False) -> bool:
    """그 세션 화면에 기록한 확인 창이 떠 있고 그 뒤 활동이 없으면 거부. 했으면 True.
    예전 형식은 Esc. 새 단축키 줄 창(card_shown)은 ctrl+x d 를 보내고 화면을 다시 읽어 창이 사라졌을 때만 True
    (입력창이 살아 있는 카드라 Esc 는 창을 닫지 못할 수 있음 — 안 닫혔는데 '거부함' 으로 알리지 않게)."""
    claim = _claim(conn, row)  # 사용자가 지금 답하는 중이면 거부하지 않음
    if not claim:
        return False
    denied = False
    try:
        denied = _deny_claimed(conn, row, shared)
        return denied
    finally:
        _release(conn, row, claim, linger=denied)  # 부른 쪽이 결과를 적기 전에 웹에서 답하지 않게


def _deny_claimed(conn, row: dict, shared: bool) -> bool:
    surface = _surface(conn, row["session_id"], row)
    if not surface or _passed(conn, row):
        return False
    open_now, screen = _confirmed(conn, row, surface, deny=True, shared=shared)
    if not open_now or not _still_mine(conn, row):
        return False
    if not card_shown(screen):
        return press(surface, "permission", "n")
    if not deny_card(surface):
        return False
    time.sleep(DENY_SETTLE)
    after = _screen(surface)
    if not after.strip():
        return False  # 다시 읽기 실패 — 닫혔는지 모름 ('거부함' 으로 알리지 않음)
    if card_shown(after):
        # ctrl+x 가 안 먹으면 'd' 가 입력창에 들어감 → 그 한 글자만 지움 (거부를 다시 시도할 때 쌓이지 않게)
        if _typed(after) == _typed(screen) + "d":
            _cmux("send-key", "--force", "--surface", surface.id, "backspace")
        return False
    return True


def _norm_screen(text: str) -> str:
    return _SCREEN_NOISE.sub("", text)


def _shows(row: dict, screen: str, any_format: bool = False) -> bool:
    """지금 떠 있는 확인 창이 기록한 그 요청의 창인지 (창 안의 명령·파일이 기록과 같을 때만, claude_dialog).
    any_format: 새 단축키 줄 창(card_shown)도 봄. 키를 넣기 전에는 다른 요청까지 보는 _is_open 을 쓸 것."""
    from stoner import claude_dialog
    dialog = claude_dialog.read(screen)
    return dialog is not None and (any_format or not dialog.card) and claude_dialog.matches(row, dialog) is True


def _dialog_screen(term: adapters.Term) -> str:
    """확인 창이 떠 있는 화면. 창이 길어 위쪽이 잘렸으면 더 길게 다시 읽음."""
    from stoner import claude_dialog
    screen = _screen(term)
    return _screen(term, DIALOG_LINES) if dialog_shown(screen) and claude_dialog.read(screen) is None else screen


def _is_open(conn, row: dict, screen: str, deny: bool = False, shared: bool = False) -> bool:
    """이 화면에 키를 넣어도 이 요청에 답하는 것인지. 창이 기록과 같고, 그 창일 수 있는 다른 요청(_rivals)이 없을 때만.
    deny: 창 모양을 모르는 도구나 잘린 창·기록도, 열린 요청이 이것 하나면 거부는 함 — 허용은 안 함.
    shared: 창이 기록과 같으면 다른 요청의 창일 수 있어도 됨 (디스패처 자동 거부만)."""
    from stoner import claude_dialog
    dialog = claude_dialog.read(screen)
    if dialog is None:
        same = None if deny and dialog_shown(screen) else False
    else:
        same = claude_dialog.matches(row, dialog) if deny or not dialog.card else False
    if same is False or same is None and not deny:
        return False
    if same is None and row.get("agent_id") and not _from_subagent(screen):
        return False  # 하위 에이전트의 것이라는 머리글이 안 보이는 창은 본 대화의 것일 수 있음. Esc 는 본 대화를 멈춤
    return shared and same is True or not _rivals(conn, row, screen)


def _rivals(conn, row: dict, screen: str) -> bool:
    """떠 있는 창의 것일 수도 있는 다른 열린 요청이 있는지 (같은 파일을 고치는 요청 둘, 빈칸만 다른 명령 등).
    마지막 프롬프트 뒤에 기록한 것을 모두 봄: 대기(session_wait)는 Stop 이나 새 창으로 바뀌어도 앞 창이 떠 있을 수 있음.
    하위 에이전트의 창(머리글 ' · from the … agent')은 프롬프트를 넘겨서도 떠 있을 수 있어 한 시간 전 것까지 봄.
    빼는 것은 답이 실제로 들어간 것(done + answered_at — 키 입력에 실패하면 done 이 안 됨)과 끝난 것뿐: 만료·넘어감·건너뜀으로
    닫은 요청의 창은 그대로 떠 있을 수 있음."""
    from stoner import claude_dialog, waittab
    if conn is None:
        return False
    dialog, asked = claude_dialog.read(screen), row.get("origin_at") or row["created_at"]  # 다시 발급한 버튼도 처음 요청한 때로
    older = dialog is not None and " · from the " in dialog.title
    others = _rows(conn, "session_id = ?1 AND token <> ?2 AND kind = 'permission' AND (wait_key IS NOT ?3 OR cwd IS NOT ?4) "
                   "AND NOT (state = 'done' AND answered_at IS NOT NULL) AND closed_at IS NULL AND state <> 'reissued' AND (created_at >= ?5 OR created_at >= "
                   "COALESCE((SELECT last_prompt_at FROM agent_session WHERE session_id = ?1), 0) - ?6)",
                   (row["session_id"], row["token"], row.get("wait_key"), row.get("cwd"),
                    asked - 3600 if older else float("inf"), STALE_SLACK))
    if row["tool_name"] in ("계획 승인", _EN["계획 승인"]) and not older:
        # 계획 창은 본 대화만 하나씩 띄움 → 새 계획이 왔으면 앞 계획의 창은 닫힌 것 ('계속 계획' 은 끝남 기록이 없음)
        others = [x for x in others if x["tool_name"] != row["tool_name"]
                  or (x.get("origin_at") or x["created_at"]) > asked - waittab.TOGETHER_SEC]
    # cwd 를 모르는 옛 기록은 같은 폴더로 봄
    return any(dialog is None or claude_dialog.could_be({**x, "cwd": x.get("cwd") or row.get("cwd")}, dialog) for x in others)


def _confirmed(conn, row: dict, term: adapters.Term, deny: bool = False, shared: bool = False) -> tuple[bool, str]:
    """(이 요청의 창이 떠 있는지, 마지막으로 읽은 화면). 누르기 직전에 한 번 더 읽음: 확인하는 사이 컴퓨터에서 답해 다음 창으로
    바뀌었을 수 있음."""
    screen = _dialog_screen(term)
    if _is_open(conn, row, screen, deny, shared):
        screen = _dialog_screen(term)
        return _is_open(conn, row, screen, deny, shared), screen
    return False, screen


def _behind_another(conn, row: dict) -> bool:
    """대기가 아직 열려 있음: 함께 부른 다른 도구가 끝나 활동이 생겼을 뿐, 이 창은 뒤에서 차례를 기다릴 수 있음."""
    return row["kind"] == "permission" and not row.get("closed_at") and not _asked_again(conn, row) and conn.execute(
        "SELECT 1 FROM session_wait w JOIN agent_session s USING (session_id) WHERE session_id = ? AND w.cleared_at IS NULL "
        "AND w.reason = 'permission' AND w.since <= ? AND s.ended_at IS NULL AND s.continued_in IS NULL",
        (row["session_id"], row["created_at"] + STALE_SLACK)).fetchone() is not None


def _asked_again(conn, row: dict) -> bool:
    """하위 에이전트의 같은 요청(도구·입력·폴더)이 다시 와서 열려 있는지 → 앞의 것은 끝난 것으로 봄. 거부·중단에는 끝남 기록이
    없고, 대기의 키가 같아 대기로는 둘을 못 가름. 다시 온 것에 답했거나 끝났으면 앞의 것이 아직 떠 있을 수 있음 (두 하위 에이전트)."""
    return bool(row.get("agent_id")) and conn.execute(
        "SELECT 1 FROM remote_ask WHERE session_id = ? AND wait_key IS ? AND cwd IS ? AND token <> ? AND created_at > ? "
        "AND closed_at IS NULL AND NOT (state = 'done' AND answered_at IS NOT NULL)",
        (row["session_id"], row.get("wait_key"), row.get("cwd"), row["token"], row["created_at"] + GUARD_MERGE_SEC)).fetchone() is not None


def _session_screen(conn, sid: str, screens: dict) -> str | None:
    """그 세션의 화면. 한 회차에 세션마다 한 번만 읽음. 터미널을 모르면 None."""
    if sid not in screens:
        surface = _surface(conn, sid)
        screens[sid] = _dialog_screen(surface) if surface else None
    return screens[sid]


def _subagent_screen(conn, row: dict, screens: dict | None = None) -> str | None:
    """하위 에이전트가 띄운 요청이면 지금 화면, 아니면(본 대화의 요청·끝난 요청) None. 본 대화는 그 창과 관계없이 다음으로 넘어가고,
    대기 기록은 세션에 하나라 그때 풀리거나 다른 창의 것이 됨 → 이 요청은 활동이 아니라 화면으로 판단.
    screens: 한 번에 여러 요청을 볼 때 세션마다 한 번만 읽음."""
    if not row.get("agent_id") or row["kind"] != "permission" or row.get("mode") not in (None, "away-key") or row.get("closed_at"):
        return None
    sid = row["session_id"]
    if conn.execute("SELECT 1 FROM agent_session WHERE session_id = ? AND ended_at IS NULL AND continued_in IS NULL", (sid,)).fetchone() is None \
            or _asked_again(conn, row):
        return None
    return _session_screen(conn, sid, {} if screens is None else screens)


def _subagent_open(conn, row: dict, screens: dict | None = None) -> bool:
    """그 창이 아직 떠 있거나 다른 창 뒤에서 차례를 기다릴 수 있는지 (버튼을 닫지 않을 근거일 뿐, 키를 넣을 근거는 아님).
    화면을 못 읽으면 모르는 것이라 열린 것으로 봄."""
    screen = _subagent_screen(conn, row, screens)
    return screen is not None and (not screen.strip() or dialog_shown(screen))


SETTLE_SEC = 30.0      # hook 이 연 대기의 창이 뜨기를 기다리는 시간
WAIT_LOOK_SEC = 10.0   # 하위 에이전트 창의 대기를 맞출 때 같은 세션의 화면을 다시 보는 간격. 오래된 요청뿐이면 LOOK_SEC
_WAIT_LOOKED: dict[str, float] = {}


def keep_subagent_waits(conn, now: float, screens: dict | None = None) -> None:
    """하위 에이전트의 확인 창이 화면에 떠 있는 동안 그 세션의 대기를 열어 둠 → 웹·할 일표·탭 레인·감시가 모두 '내 답 필요' 로 봄.
    대기는 세션에 하나라 본 대화의 프롬프트·Stop 이 풀고, 거부·중단에는 풀어 줄 hook 이 없음 → listen 이 화면에 맞춤.
    디스패처는 뺌: 본 대화가 일하는 중인데 '확인 창에 막힘' 으로 보고 교체하지 않게."""
    from stoner import claude_dialog, ingress, waittab
    role, screens = ingress.get_role(conn), {} if screens is None else screens
    asked: dict[str, list[dict]] = {}
    for row in _rows(conn, "agent_id IS NOT NULL AND kind = 'permission' AND wait_key IS NOT NULL AND created_at > ? "
                           "AND (closed_at IS NULL OR state = 'expired' AND mode = 'away-key') "  # stoner 가 거부한 것도: 대기를 풀어야 함
                           "AND state <> 'reissued' AND (mode IS NULL OR mode = 'away-key') "  # hook 이 답을 기다리는 동안에는 창이 없음
                           "AND session_id IN (SELECT session_id FROM agent_session WHERE ended_at IS NULL AND continued_in IS NULL) "
                           "ORDER BY created_at DESC", (now - PENDING_WINDOW,)):
        asked.setdefault(row["session_id"], []).append(row)
    for sid in [sid for sid in _WAIT_LOOKED if sid not in asked]:
        del _WAIT_LOOKED[sid]
    for sid, rows in asked.items():
        since, key, cleared, main = conn.execute(
            "SELECT w.since, w.tool_use_id, w.cleared_at, MAX(COALESCE(s.last_prompt_at, 0), COALESCE(s.turn_ended_at, 0)) "
            "FROM agent_session s LEFT JOIN session_wait w USING (session_id) WHERE s.session_id = ?", (sid,)).fetchone()
        mine = cleared is None and key in {row["wait_key"] for row in rows}  # 답한 것도: 거부에는 대기를 풀어 줄 hook 이 없음
        if since is None or cleared is None and not (mine and (main > since or now - since > SETTLE_SEC)):
            continue  # 본 대화의 창이 대기 중이거나, hook 이 방금 연 대기라 창이 아직 안 떴을 수 있음
        if role and role.session_id == sid:
            if mine and main > since:  # 다시 연 뒤 디스패처가 된 세션
                waittab.clear(conn, sid, now)
            continue
        waiting = [row for row in rows if not row["closed_at"] and not (row["state"] == "done" and row["answered_at"] is not None)]
        if not waiting and not mine:
            continue
        every = WAIT_LOOK_SEC if mine or now - rows[0]["created_at"] < ttl(conn) else LOOK_SEC
        if now - _WAIT_LOOKED.get(sid, 0) < every and not (cleared is not None and main > _WAIT_LOOKED.get(sid, 0)):
            continue
        _WAIT_LOOKED[sid] = now
        screen = _session_screen(conn, sid, screens)
        if not (screen or "").strip():
            continue  # 못 읽음 → 모름
        dialog = claude_dialog.read(screen)
        shown_row = next((row for row in waiting if claude_dialog.matches(row, dialog) is not False), None) if _from_subagent(screen) else None
        if shown_row and (not mine or shown_row["wait_key"] != key):
            waittab.reopen(conn, sid, shown_row.get("origin_at") or shown_row["created_at"], shown_row["wait_key"], key if mine else None)
        elif mine and not dialog_shown(screen):
            waittab.clear(conn, sid, now)


def _from_subagent(screen: str) -> bool:
    """떠 있는 창이 하위 에이전트의 것인지 (머리글 ' · from the … agent')."""
    from stoner import claude_dialog
    dialog = claude_dialog.read(screen)
    return dialog is not None and " · from the " in dialog.title


def _passed(conn, row: dict, screens: dict | None = None) -> bool:
    """이 요청의 창이 지나갔는지. 뒤에서 차례를 기다릴 수 있으면 아님 → 화면을 보고 판단할 것."""
    return _moved_on(conn, row) and not _behind_another(conn, row) and not _from_subagent(_subagent_screen(conn, row, screens) or "")


def _other_dialog(conn, row: dict, screens: dict) -> bool:
    """본 대화가 넘어간 하위 에이전트 요청인데 떠 있는 창은 다른 요청의 것임 (화면을 다시 읽지 않고 거름)."""
    from stoner import claude_dialog
    if not row.get("agent_id") or not _moved_on(conn, row) or not (screen := _subagent_screen(conn, row, screens)):
        return False
    dialog = claude_dialog.read(screen)
    return dialog is None or claude_dialog.matches(row, dialog) is False


def _deny_first(conn, row: dict, now: float) -> bool:
    """자리 비움 중 위험·잘린 작업: 화면의 창을 먼저 거부하고 결과를 row['denied'] 에 남김 (True 거부함 · None 이미 닫힘 ·
    False 못 닫음). 아직 알릴 때가 아니면 False: 창이 안 떴거나 다른 창이 앞에 있음 → 다음 회차에 다시."""
    if "denied" in row or row.get("mode") != "away-key" or not (row["danger"] or row.get("truncated")):
        return True
    row["denied"] = _deny_on_screen(conn, row)
    if not row["denied"]:
        if _passed(conn, row):
            row["denied"] = None
        elif now - row["created_at"] < DENY_WAIT:
            return False
        elif (term := _surface(conn, row["session_id"])) and (screen := _screen(term)).strip() and not dialog_shown(screen):
            row["denied"] = None
    return True


def _open_on_screen(conn, row: dict, screens: dict | None = None) -> bool:
    """기록한 그 창이 아직 그 세션 화면에 떠 있고 그 뒤 활동이 없음. 터미널을 모르면 False."""
    screens = {} if screens is None else screens
    surface = None if _passed(conn, row, screens) or _other_dialog(conn, row, screens) else _surface(conn, row["session_id"], row)
    if not surface:
        return False
    screen = _dialog_screen(surface)
    if row["kind"] == "permission" and not _allowable(row):  # 창 모양을 모르는 도구: 거부 버튼만 다시 줌
        return not card_shown(screen) and _is_open(conn, row, screen, deny=True)
    return _on_screen(row, screen)


class Closed(ValueError):
    """다시 발급하려는 창이 이미 닫혔거나 화면에 없음."""


def reissue(conn, row: dict, now: float, state: str = "queued", ask_msg: str | None = None) -> str:
    """버튼이 만료됐어도 그 창이 아직 열려 있으면 같은 질문을 새 token 으로 (버튼 시간을 새로). 옛 token 은 'reissued' 로 닫음.
    답했거나 닫힌 창·위험 작업·긴 명령·입력 대기(답장으로 답함)·자리 비움은 거절 (ValueError). 승인은 여전히 사용자 버튼으로만.
    새 행은 forwarded_at 을 채워서 listen 이 dispatcher 에 다시 넘기지 않고 채널로 바로 보냄."""
    token = row["token"]
    recover_post = row["choice_author"] and (row["state"] == "failed" or
                   (row["state"] == "posting" and now - row["sent_at"] > ttl(conn)))
    told = row.get("waived") and row["state"] == "done" and row["answered_at"] is None  # 버튼 없이 알리기만 한 위험 작업
    if row["kind"] not in ("permission", "choice") or row.get("mode") or not (row["state"] in REISSUABLE or recover_post or told):
        raise ValueError(t("{token}: 이미 채널로 보냈거나 처리됨", token=token))
    if row["danger"] or (row.get("truncated") and not row.get("full_summary")):  # 긴 명령은 전체를 먼저 올릴 수 있을 때만 (post)
        raise ValueError(t("{token}: 위험 작업·긴 명령은 원격으로 답할 수 없음 — 컴퓨터에서만", token=token))
    if _passed(conn, row):
        raise Closed(t("{token}: 창이 이미 닫힘 (그 세션이 다음으로 넘어감)", token=token))
    if not _surface(conn, row["session_id"]):
        raise ValueError(t("{token}: 세션 터미널을 몰라 버튼을 줄 수 없음 — 컴퓨터에서 확인", token=token))
    if not _open_on_screen(conn, row):
        raise Closed(t("{token}: 화면에 그 창이 없음", token=token))
    current = f" AND NOT EXISTS ({_NEWER_CHOICE})" if _normal_choice(row) else ""
    if not conn.execute("UPDATE remote_ask SET state = 'reissued' WHERE token = ? AND state = ?" + current,
                        (token, row["state"])).rowcount:
        raise Closed(t("{token}: 이미 채널로 보냈거나 처리됨", token=token))
    new = secrets.token_hex(8)
    conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, options, state, created_at, origin_at, "
                 "forwarded_at, ask_msg, grant_kind, wait_key, choice_author, thread_ref, choice_request, command, cwd, "
                 "danger, truncated, full_summary, agent_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (new, row["session_id"], row["kind"], row["tool_name"], row["summary"], row["options"], state, now,
                  row.get("origin_at") or row["created_at"], now, ask_msg,
                  None,  # grant_kind: 다시 발급하는 것은 터미널 모드뿐이라 '같은 종류 허용' 버튼 없음 (_grantable)
                  row.get("wait_key"),
                  row["choice_author"], row["thread_ref"] if row["choice_author"] else None, row["choice_request"],
                  row.get("command"), row.get("cwd"), row.get("waived"), row.get("truncated") or 0, row.get("full_summary"),
                  row.get("agent_id")))
    _ledger(conn, now, token, new)
    return new


def pending(conn, now: float, thread_ref: str | None = None, author: str | None = None) -> str:
    """채널 고정 명령 /pending (listen 이 처리, LLM 안 거침): 열린 확인 창 목록. 버튼이 만료됐어도 창이 아직 열려 있으면
    새 버튼을 보낼 차례에 넣음 (다음 flush 가 채널로 바로 보냄)."""
    states = ("queued", *REISSUABLE)
    # 위험 작업은 버튼 없이 알리기만 해서 바로 done (답은 없음) → 목록에는 '컴퓨터에서만' 으로 보임
    rows = _rows(conn, f"kind != 'question' AND (state IN ({','.join('?' * len(states))}) "
                       "OR (state = 'done' AND danger IS NOT NULL AND answered_at IS NULL) "
                       "OR (choice_author IS NOT NULL AND (state = 'failed' OR (state = 'posting' AND sent_at < ?)))) "
                       "AND created_at > ? ORDER BY created_at DESC", (*states, now - ttl(conn), now - PENDING_WINDOW))
    lines, seen, screens = [], set(), {}
    from stoner import approval
    # M2c: with the remote source shown from the ledger, the open asks are listed from its rows in inbox order (the
    # same as the task board). Buttons are still checked against remote_ask (answer_button) and the reissue below
    # still runs from the source rows; only the per-ask "queued" listing moves to the ledger lines. A 'sent' ask whose
    # button expired therefore shows twice on purpose: its ledger line and the "new button sent" note below.
    ledger = approval.mode(conn, approval.REMOTE) == approval.LEDGER
    if ledger:
        lines += [approval.line(i, _name(conn, i["requested_by"]) if i.get("requested_by") else None)
                  for i in approval.open_items(conn, approval.REMOTE, approval.LEDGER)]
    from stoner import codextab, tasks
    looks, channel = codextab.Looks(), (author or "").partition(":")[0]

    def at(place: str) -> str:
        return t(" (탭: {place})", place=_one_line(place, 80)) if place else ""

    def tab(row: dict) -> str:
        return at(looks.place(_surface(conn, row["session_id"], row)))

    for sid, since in conn.execute(
            "SELECT w.session_id, w.since FROM session_wait w JOIN agent_session s USING (session_id) "
            "WHERE w.cleared_at IS NULL AND w.reason = 'permission' AND s.agent = 'codex' "
            "AND s.ended_at IS NULL AND s.continued_in IS NULL AND w.since > ? ORDER BY w.since DESC",
            (now - PENDING_WINDOW,)):
        seen.add(sid)
        if waits_on_channel(conn, sid, since):
            lines.append(t("⏳ {name}: Codex 승인 대기", name=_name(conn, sid)))
            continue
        found = codextab.look(conn, sid, looks)
        if found.state != codextab.GONE:
            lines.append(t("⏳ {name}: Codex 승인 대기 — 컴퓨터에서 확인", name=_name(conn, sid)) + at(found.place))
        elif left := tasks.unfinished(conn, sid, now):  # 답할 탭이 없음: 일이 남았을 때만 알림
            lines.append(t("⚠️ {name}: Codex 승인 대기 — 열린 탭 없음. 끝나지 않은 일({ids})은 dispatcher 가 다른 세션에 다시 배정해야 함",
                           name=_name(conn, sid), ids=" ".join(f"#{x}" for x in left[:5])))
    for row in rows:
        if _normal_choice(row) and author is not None:
            if row["choice_author"] and not _choice_owner(row, thread_ref, author):
                continue
            if not row["choice_author"] and (origin := _choice_origin(conn, row, row["ask_msg"])):
                asked_in, chat, user = origin
                if (thread_ref, author) != (chat, f"{asked_in}:{user}"):
                    continue
            elif not row["choice_author"] and author.startswith("telegram:"):
                from stoner import ingress
                allowed = ingress.allowed_users(conn, "telegram")
                if (row["ask_msg"] or row["choice_request"] or len(allowed) != 1
                        or (row["thread_ref"] and row["thread_ref"] != thread_ref)):
                    continue
            if _choice_closed(conn, row):
                continue
        if row["session_id"] in seen:
            continue
        if row["choice_author"] and row["state"] == "sent" and now - row["created_at"] < ttl(conn):
            continue
        if row.get("mode") or _passed(conn, row, screens) or _other_dialog(conn, row, screens):
            continue
        name = _name(conn, row["session_id"])
        if not _behind_another(conn, row) and not row.get("agent_id"):  # 함께 부른 도구가 있으면 앞 창이 따로 떠 있을 수 있음 → 다음 행도 봄
            seen.add(row["session_id"])
        row = _waived(row, channel, now)  # 원격 승인 세션 중이면 위험 작업도 새 버튼을 받음
        if row["danger"]:
            kind = t(row["danger"]) if row["danger"] != "?" else t("내용 모름")
            if runask.offered(row["token"]):
                lines.append(t("⚠️ {name}: 위험 작업({kind}) — 승인 전용 대화의 /run 코드로 답함", name=name, kind=kind))
                continue
            if channel and runask.renewable(conn, channel, row):
                try:
                    if row["state"] != "queued":  # queued: 이미 보낼 차례임
                        # 코드가 만료됨 → 같은 창이 떠 있을 때만 새로. 위험 분류는 새 행에 그대로 남아 일반 버튼이 되지 않음
                        runask.renew(row["token"], reissue(conn, {**row, "danger": None, "waived": row["danger"]}, now))
                    seen.add(row["session_id"])
                    lines.append(t("🔁 {name}: 위험 작업({kind}) — 승인 전용 대화로 새 코드를 보냄 (그 대화에 다른 사람이 있으면 보내지 않음)",
                                   name=name, kind=kind))
                    continue
                except Closed:
                    screen = _session_screen(conn, row["session_id"], screens) or ""
                    if screen.strip() and not dialog_shown(screen):
                        continue  # 화면을 읽었고 확인 창이 없음
                except ValueError:
                    pass
            lines.append(t("⚠️ {name}: 위험 작업({kind}) — 원격으로 답할 수 없음. 컴퓨터에서만", name=name, kind=kind) + tab(row))
            continue
        what = shown({**row, "command": None, "full_summary": None, "truncated": 0}).strip().splitlines()[0][:60] if row["summary"] else ""  # 목록 한 줄. 버튼 글에는 명령이 보임
        what = f"{row['tool_name']} · {what}" if row["kind"] == "permission" and row["tool_name"] else what
        if row["state"] == "queued":
            if not ledger:
                lines.append(t("⏳ {name}: 곧 버튼 보냄 — {what}", name=name, what=what))
            continue
        try:
            reissue(conn, row, now)  # route 가 연 트랜잭션 안 (reissue 는 거절할 때 아무것도 안 씀)
        except Closed:
            surface = _surface(conn, row["session_id"], row) if row.get("waived") else None
            if surface and dialog_shown(_screen(surface)):  # 창은 떠 있는데 이 요청의 것인지 화면으로 확인하지 못함 (길어서 위쪽이 잘림 등)
                lines.append(t("⚠️ {name}: 위험 작업({kind}) — 화면의 창이 이 요청인지 확인하지 못함. 컴퓨터에서 확인해 주세요",
                               name=name, kind=t(row["waived"])) + tab(row))
            continue
        except ValueError as e:
            lines.append(t("⚠️ {name}: {why}", name=name, why=str(e).partition(": ")[2] or e) + tab(row))
            continue
        seen.add(row["session_id"])
        lines.append(t("🔁 {name}: 새 버튼 보냄 — {what}", name=name, what=what))
    from stoner import grant
    lines += grant.lines(conn, now)  # 살아 있는 '같은 종류 허용'
    return "\n".join(dict.fromkeys(lines)) if lines else t("열린 확인 창 없음")


def _away_deferred(row: dict) -> bool:
    """Codex 자리 비움(away) 요청 중 hook 이 채널 답을 기다리지 않고 Codex 확인 창에 맡기는 것.
    채널 답은 DB 행(remote_ask.answer)으로 hook 에 가는데, 작업 세션이 DB 에 직접 쓸 수 있으면 그 행으로 allow 를
    받아 낼 수 있음 → store.approvals_trusted() 가 아니면 그런 요청에는 버튼을 만들지도 받지도 않음.
    위험·잘린 것은 hook 입력만 보고 거부하므로 사유 알림만 그대로 보냄."""
    return row.get("mode") == "away" and not row.get("danger") and not row.get("truncated") \
        and not store.approvals_trusted()


def _grantable(conn, row: dict) -> bool:
    """이 권한 확인에 '같은 종류 허용' 버튼을 달거나 그 버튼을 받아도 되는지 (grant.py 의 줄 수 없는 것).
    자리 비움(away) 모드만: hook 이 그 token 을 기다리다 결정을 돌려주므로 누른 버튼이 바로 그 요청에 묶임.
    터미널 모드는 화면 글자로 창을 고르고 키를 넣어서, 키를 받은 창이 채널 요청과 같다는 런타임 보장이 없음."""
    if row["kind"] != "permission" or not row.get("grant_kind") or not row.get("grant_root") or row["danger"] \
            or row.get("truncated"):
        return False
    if row.get("mode") != "away":
        return False
    from stoner import grant, guard
    sid = row["session_id"]
    ids = (sid, store.resolve_session(conn, sid))
    return grant.enabled(conn) and not guard.is_dispatcher(conn, *ids) and not any(guard.guarded(conn, i) for i in ids)


def refused(row: dict, choice: str, now: float) -> str | None:
    """채널에 보낸 글로 이 답을 받을 수 없는 까닭 (없으면 None). 거부는 늘 받음. DB 의 행은 작업 세션도 바꿀 수 있어,
    무엇을 보냈는지는 listen 메모리(hiddenask)로 봄."""
    from stoner import approval_session, hiddenask
    if row["kind"] == "permission" and choice == "n":
        return None
    seen = hiddenask.seen(row)
    if seen is None and row["kind"] == "permission" or seen is not None and not seen.same:
        return t("이 버튼으로는 허용할 수 없음 (보낸 뒤 요청이 바뀌었거나 listen 이 다시 뜸). /pending 으로 새 버튼을 받아 주세요")
    if seen and seen.risky and approval_session.active(seen.channel, now) is None:
        return hiddenask.t("원격 승인 세션이 끝나 허용하지 않았습니다. 이 대화에 말을 보낸 뒤 /pending 을 보내 주세요.")
    return None


def answer_button(conn, thread_ref: str, button_ext: str | None, data: str, now: float,
                  author: str | None = None) -> tuple[str, str | None]:
    """버튼 누름 처리. (누른 사람에게 보일 짧은 글, 버튼 메시지를 바꿀 전체 본문 또는 None).
    author: 누른 사람 (채널:사용자 ID). '같은 종류 허용'(g) 기록에 남김.
    가린 곳이 있는 명령의 [허용]은 답하지 않고 HiddenParts (ingress 가 hiddenask 로 한 번 더 물음)."""
    try:
        _, token, choice = data.split(":", 2)
    except ValueError:
        return t("이미 처리됐거나 만료됨"), None
    rows = _rows(conn, "token = ?", (token,))
    if not rows or rows[0].get("mode") == CODEX_WORKER:
        return t("이미 처리됐거나 만료됨"), None
    row = rows[0]
    if not button_ext or not row["external_id"]:
        return t("이미 처리됐거나 만료됨"), None
    if row["external_id"] != button_ext or row["thread_ref"] != thread_ref:
        return t("다른 대화의 버튼"), None
    if _normal_choice(row) and (row["choice_author"] or (author or "").startswith("telegram:")):
        if not _choice_owner(row, thread_ref, author):
            return t("다른 대화의 버튼"), None
    if row["state"] == "expired" and row["kind"] != "question":
        return t("⌛ 만료 — /pending 을 보내면 창이 아직 열려 있을 때 새 버튼을 받음"), None
    if row["state"] == "timeout" and row.get("mode") == HOOK:
        return t("⌛ 만료 — 작업 세션이 더 기다리지 않음. 탭 확인 창에서 답해 주세요"), None
    if row["state"] != "sent" or row["kind"] == "question":
        return t("이미 처리됐거나 만료됨"), None
    if why := refused(row, choice, now):
        return why, None
    if row["kind"] == "permission" and choice != "n" and hidden(row).hidden:
        raise HiddenParts(row)
    if choice != "g":
        return _answer(conn, row, choice, now)
    # 같은 종류 허용: 이 확인을 허용(y)하고, 실제로 허용됐을 때만 허용(grant)을 남김. 만드는 길은 이 버튼뿐 (grant.py)
    # 게시한 글 ID·누른 사람이 꼭 있어야 함 (없는 콜백으로는 오래가는 허용을 만들지 않음)
    if not _grantable(conn, row) or not author:
        return t("이미 처리됐거나 만료됨"), None
    toast, edit = _answer(conn, row, "y", now)  # away: 답만 남기고 hook 이 그 요청에 allow 를 돌려줌 (키 입력 없음)
    if conn.execute("SELECT state, answer FROM remote_ask WHERE token = ?", (token,)).fetchone() != ("done", "y"):  # 웹에서 거부했을 수도
        return toast, edit
    from stoner import grant
    until = grant.create(conn, row["session_id"], row["grant_kind"], author or "?", token, now, row["grant_root"])
    text = grant.t("✅ 허용함 · {name} 의 '{kind}' 를 {min}분 동안 자동 허용 (끄기: /grant clear)",
                   name=_name(conn, row["session_id"]), kind=row["grant_kind"], min=int(round((until - now) / 60)))
    return text, f"{row.get('sent_text') or ''}\n\n{text}".strip()


def lasting(row: dict) -> bool:
    """웹에서는 창이 떠 있는 동안 답할 수 있는 요청인지. 채널 버튼의 만료(ttl)는 오래된 글의 버튼을 나중에 누르는 것을 막는 것이고,
    웹은 지금 떠 있는 창을 보고 누르며 _answer 가 키를 넣기 직전에 화면의 창이 이 요청인지 다시 봄.
    hook 이 기다리는 것(mode)·dispatcher 가 올린 Codex 창(screen_hash)은 제 기한이 있음."""
    return row["kind"] in ("permission", "choice") and not row.get("mode") and not row.get("screen_hash")


CLAIM_SEC = 60.0  # 키를 넣다 죽은 프로세스의 차례는 이만큼 지나면 풀림. 더 걸린 쪽은 누르기 직전에 멈춤 (_still_mine)
LINGER_SEC = 2.0  # 결과를 따로 적지 않는 키를 넣은 뒤 차례를 더 쥐는 시간 (화면이 바뀌기 전에 다른 곳에서 또 누르지 않게)
_FREE = "(answer IS NULL OR answer NOT LIKE 'claim:%' OR CAST(substr(answer, 7) AS REAL) < ?)"


def _claim(conn, row: dict) -> str | None:
    """이 권한 요청에 키를 넣을 차례를 잡고 row['claim'] 에 남김. 다른 프로세스(웹·listen)가 이미 답했거나 답하는 중이면 None.
    state 는 그대로 둠: 답하는 동안에도 창은 열려 있어 목록·대기·다른 요청 찾기(_rivals)에서 빠지면 안 됨.
    화면은 잡은 뒤에 읽을 것: 앞에서 잡았던 쪽이 키를 넣었는지 모르고 놓았어도(시간 초과 등) 창이 아직 떠 있을 때만 누르게."""
    import uuid
    now = time.time()
    mine = f"claim:{now:.3f}:{uuid.uuid4().hex}"
    got = conn.execute(f"UPDATE remote_ask SET answer = ? WHERE token = ? AND state = ? AND answered_at IS NULL AND {_FREE}",
                       (mine, row["token"], row["state"], now - CLAIM_SEC)).rowcount
    _commit(conn)
    if not got:
        return None
    if conn.execute("PRAGMA busy_timeout").fetchone()[0] < 10000:  # 키를 넣은 뒤 결과를 못 적으면 안 됨 (웹은 0.4초만 기다림)
        conn.execute("PRAGMA busy_timeout = 10000")
    row["claim"] = mine
    return mine


def _commit(conn) -> None:
    """차례는 바로 커밋: 다른 프로세스에 보이고, 화면을 읽고 키를 넣는 동안 DB 를 잠그지 않음. listen 이 받은 말 하나를 한
    트랜잭션으로 묶는 감싸개(ingress._OneTx) 안에서도 — 뒤가 되돌려져도 차례가 남아 다시 받은 같은 답이 키를 또 넣지 않음."""
    getattr(conn, "_conn", conn).commit()


def _still_mine(conn, row: dict) -> bool:
    """누르기 직전: 화면을 읽는 데 오래 걸렸거나 맥이 잠들었다 깨서 차례가 풀렸으면 누르지 않음."""
    claim = row.get("claim")
    return not claim or time.time() - float(claim.split(":")[1]) < CLAIM_SEC and conn.execute(
        "SELECT 1 FROM remote_ask WHERE token = ? AND answer = ?", (row["token"], claim)).fetchone() is not None


def _release(conn, row: dict, claim: str, linger: bool = False) -> None:
    """차례를 돌려줌 → 버튼을 다시 누를 수 있음. 답을 적은 행은 answer 가 이미 바뀌어 그대로."""
    after = f"claim:{time.time() - CLAIM_SEC + LINGER_SEC:.3f}:{claim.split(':', 2)[2]}" if linger else None
    conn.execute("UPDATE remote_ask SET answer = ? WHERE token = ? AND answer = ?", (after, row["token"], claim))
    _commit(conn)
    row.pop("claim", None)


def claim_screen(conn, sid: str) -> list[dict] | None:
    """화면 키를 넣기 전에 그 세션의 열린 권한 요청을 모두 잡음 (없으면 빈 목록 — Codex 창은 기록이 없음).
    다른 곳에서 답하는 중이거나 방금 답해 화면이 아직 안 바뀌었을 수 있으면 None."""
    recent = time.time() - 3600
    if conn.execute("SELECT 1 FROM remote_ask WHERE session_id = ? AND kind = 'permission' AND state = 'done' AND answered_at > ?",
                    (sid, time.time() - LINGER_SEC)).fetchone():
        return None
    held = []
    for row in _rows(conn, "session_id = ? AND kind = 'permission' AND closed_at IS NULL AND state <> 'reissued' AND answered_at IS NULL "
                     "AND created_at > ?", (sid, recent)):
        if not _claim(conn, row):
            release_screen(conn, held)
            return None
        held.append(row)
    return held


def release_screen(conn, held: list[dict], linger: bool = False) -> None:
    """linger: 창을 닫는 키가 들어갔으면 잠시 더 쥠. 화면이 다시 그려지기 전에 한 번 더 누른 키가 다음 창에 들어가지 않게."""
    for row in held:
        _release(conn, row, row["claim"], linger)


def keyed(conn, row: dict, choice: str) -> bool:
    """화면 키(tabscreen)로 답한 요청을 _answer 와 같게 적음. 안 적으면 허용한 명령이 도는 동안 아직 답을 기다리는 것처럼 보임."""
    now = time.time()
    done = conn.execute("UPDATE remote_ask SET state = 'done', answered_at = ?, answer = ? WHERE token = ? AND answer = ?",
                        (now, choice, row["token"], row["claim"])).rowcount
    if done:
        _ledger(conn, now, row["token"])
    _commit(conn)
    return bool(done)


def _answer(conn, row: dict, choice: str, now: float, source: str = "channel") -> tuple[str, str | None]:
    """_press_answer 를 부름. 화면에 키를 넣는 권한 답은 먼저 차례를 잡음: 웹과 채널에서 거의 동시에 답하면 키가 두 번 나가,
    둘째 키가 바로 뒤에 뜬 다른 확인 창을 허용할 수 있었음."""
    if row["kind"] != "permission" or choice not in ("y", "n") or row.get("mode") in (HOOK, "away"):
        return _press_answer(conn, row, choice, now, source)  # 키를 넣지 않거나, 보기 질문처럼 따로 잡음
    claim = _claim(conn, row)
    if not claim:
        return t("다른 곳에서 이미 답함 — 확인창이 남아 있으면 잠시 뒤 다시 답하세요"), None
    try:
        return _press_answer(conn, row, choice, now, source)
    finally:
        _release(conn, row, claim)


def _press_answer(conn, row: dict, choice: str, now: float, source: str) -> tuple[str, str | None]:
    """확인한 버튼·dispatcher 가 넘긴 보기 답을 화면에 넣음 (만료·다음으로 넘어감·화면 확인 포함).
    source: 누가 답했는지 (channel·web·dispatcher). 창을 닫는 결과마다 그 세션·dispatcher 에 알림 (answered.announce)."""
    token = row["token"]

    def close(state: str, text: str) -> tuple[str, str]:
        expected = "sending" if durable_choice and state == "done" else row["state"]
        # 차례를 잡은 답은 그동안 hook·flush 가 state 를 바꿨어도 적음 (키는 이미 들어감)
        if not conn.execute("UPDATE remote_ask SET state = ?, answered_at = ?, answer = ? WHERE token = ? AND (state = ? OR answer = ?)",
                            (state, now, choice, token, expected, row.get("claim"))).rowcount:
            return t("이미 처리됐거나 만료됨"), None
        _ledger(conn, now, token)
        from stoner import answered
        answered.announce(conn, row["session_id"], source, _answer_label(row, choice), text, now,
                          what=" ".join(filter(None, (row.get("tool_name"), shown(row)))),
                          entered=state == "done")
        return text, f"{row.get('sent_text') or ''}\n\n{text}".strip()

    if row["kind"] == "permission" and choice not in ("y", "n"):  # 보기 번호가 허용 키가 되지 않게
        return t("이미 처리됐거나 만료됨"), None
    if _away_deferred(row):  # 이미 보낸 예전 버튼: hook 은 기다리지 않음 → 만료 전후 모두 답을 남기지 않음
        return t("이미 처리됐거나 만료됨"), None
    durable_choice = _normal_choice(row) and bool(row.get("choice_author"))
    late = source == "web" and lasting(row)
    asked = "expired" if late and row["state"] == "expired" else "sent"  # 보기 질문을 받는 상태
    if row["kind"] == "choice" and not durable_choice:
        claim = conn.execute("UPDATE remote_ask SET state = state WHERE token = ? AND state = ?", (token, asked))
        if not claim.rowcount:
            return t("이미 처리됐거나 만료됨"), None
    if durable_choice and not conn.execute(
        "SELECT 1 FROM remote_ask WHERE token = ? AND state = ?", (token, asked),
    ).fetchone():
        return t("이미 처리됐거나 만료됨"), None
    if now - row["created_at"] > ttl(conn) and not late:
        return close("expired", t("⌛ 만료 — /pending 을 보내면 창이 아직 열려 있을 때 새 버튼을 받음"))
    options = json.loads(row["options"]) if row["options"] else []
    if row.get("mode") == HOOK:  # PreToolUse hook 이 기다리는 중 → 답을 listen 메모리로 (hookdecide). 창·키 입력 없음
        if row["kind"] != "permission" or choice not in ("y", "n"):
            return t("이미 처리됐거나 만료됨"), None
        from stoner import hookdecide
        handed = hookdecide.put(token, choice)
        if handed == "gone":  # hook 이 끊겼거나 시간이 지나 더 기다리지 않음 → 답이 어디에도 안 들어감
            return close("timeout", t("⌛ 만료 — 작업 세션이 더 기다리지 않음. 탭 확인 창에서 답해 주세요"))
        if handed != "ok":
            return _unanswered(conn, row, choice, source, t("listen 에 답을 넘기지 못함 — 탭 확인 창에서 답해 주세요"), now), None
        return close("done", t("✅ 허용함") if choice == "y" else t("🚫 거부함"))
    if row.get("mode") == "away":  # hook 이 기다리는 중 → 답만 남기면 hook 이 결정을 돌려줌 (키 입력 없음)
        if row["kind"] == "choice":
            if not (choice.isdigit() and 1 <= int(choice) <= len(options)):
                return t("이미 처리됐거나 만료됨"), None
            return close("done", t("✅ 보냄: {label}", label=options[int(choice) - 1]))
        if choice not in ("y", "n"):
            return t("이미 처리됐거나 만료됨"), None
        return close("done", t("✅ 허용함") if choice == "y" else t("🚫 거부함"))
    if _passed(conn, row):
        if _subagent_open(conn, row):  # 본 대화의 창이 앞에 떠 있거나 화면을 못 읽음: 뒤에 이 창이 있을 수 있어 닫지 않음
            return _unanswered(conn, row, choice, source, t("화면의 확인 창이 이 요청인지 확인하지 못해 보내지 않음 — 탭에서 확인하세요"), now), None
        return close("stale", t("그 세션이 이미 다음으로 넘어감"))
    # 화면으로 못 고르면 첫 후보로 아래 화면 확인을 거쳐 이유(창 없음·명령 다름)를 알림
    surface = _surface(conn, row["session_id"], row) or _surface(conn, row["session_id"])
    if not surface:
        return _unanswered(conn, row, choice, source, t("그 세션의 터미널을 찾지 못함 — 컴퓨터의 탭에서 답해 주세요"), now), None
    if row.get("screen_hash"):  # dispatcher 가 올린 Codex 확인창: 같은 탭·같은 본문 해시일 때만 키 (escalate)
        return _answer_escalated(conn, row, choice, surface, close)
    if row["kind"] == "choice" and not (choice.isdigit() and 1 <= int(choice) <= len(options)):
        return t("이미 처리됐거나 만료됨"), None
    screen = _dialog_screen(surface)
    visible = _on_screen(row, screen) if row["kind"] == "choice" else dialog_shown(screen)
    if not visible:
        text = "화면에서 같은 질문과 보기를 확인할 수 없음 — 컴퓨터에서 답해 주세요" if row["kind"] == "choice" else "화면에 확인 창이 없음"
        return close("stale", t(text))
    # 요청은 닫지 않음 — 앞 창이 먼저 떠 있을 뿐이면 그 창이 끝난 뒤 다시 답할 수 있음
    if row["kind"] == "permission":
        open_now, screen = _confirmed(conn, row, surface, deny=choice == "n")
        if not open_now or card_shown(screen):  # 카드는 거부 키가 달라 자동 거부(_deny_on_screen)만
            if _shows(row, screen):
                text = t("그 창일 수 있는 다른 요청이 열려 있어 보내지 않음 — 탭에서 확인하세요")
            else:
                text = t("화면의 확인 창이 이 요청인지 확인하지 못해 보내지 않음 — 탭에서 확인하세요")
                if source == "channel" and _allowable(row) and not card_shown(screen):
                    text += t(" (/pending 으로 지금 열린 창의 버튼을 받을 수 있음)")
            return _unanswered(conn, row, choice, source, text, now), None
    if durable_choice:
        # Recheck turn ownership after reading the terminal and before claiming the keypress.
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        if _moved_on(conn, row):
            return close("stale", t("그 세션이 이미 다음으로 넘어감"))
        # A result rollback must not make the original button usable again.
        if not conn.execute("UPDATE remote_ask SET state = 'sending' WHERE token = ? AND state = ? "
                            f"AND NOT EXISTS ({_NEWER_CHOICE})",
                            (token, asked)).rowcount:
            return t("이미 처리됐거나 만료됨"), None
        conn.commit()
    if not _still_mine(conn, row):
        return t("다른 곳에서 이미 답함 — 확인창이 남아 있으면 잠시 뒤 다시 답하세요"), None
    if source == "web" and row["kind"] == "permission" and choice == "n":
        if (went := refuse(surface, screen)) != "closed":
            return _unanswered(conn, row, choice, source, t(REFUSED[went]), now), None
        return close("done", t("🚫 거부함"))
    delivered = press(surface, row["kind"], choice)
    if not delivered:
        if durable_choice and delivered is False:
            with conn:
                conn.execute("UPDATE remote_ask SET state = ? WHERE token = ? AND state = 'sending'", (asked, token))
        return _unanswered(conn, row, choice, source, t("키 입력 실패"), now), None
    if row["kind"] == "permission":
        return close("done", t("✅ 허용함") if choice == "y" else t("🚫 거부함"))
    return close("done", t("✅ 보냄: {label}", label=options[int(choice) - 1]))


def _unanswered(conn, row: dict, choice: str, source: str, text: str, now: float) -> str:
    """창을 닫지 못한 답(터미널 모름·키 입력 실패)도 결과를 알림. 알림 쓰기는 짧은 트랜잭션으로."""
    from stoner import answered
    with conn:
        answered.announce(conn, row["session_id"], source, _answer_label(row, choice), text, now,
                          what=" ".join(filter(None, (row.get("tool_name"), shown(row)))),
                          entered=False)
    return text


def _answer_label(row: dict, choice: str) -> str:
    """알림에 쓸 답 이름: 권한은 허용·거부, 보기는 그 보기 글."""
    if row["kind"] == "permission":
        return t("허용") if choice == "y" else t("거부")
    options = json.loads(row["options"]) if row.get("options") else []
    return options[int(choice) - 1] if choice.isdigit() and 1 <= int(choice) <= len(options) else choice


def question_for(conn, thread_ref: str, reply_to_ext: str | None):
    """'입력 대기' 알림에 단 답장이면 그 remote_ask 행, 아니면 None."""
    if not reply_to_ext:
        return None
    # Slack 은 알림 글의 스레드로 답하므로 답장의 thread_ref 가 '채널:알림 ts' (Telegram 은 같은 chat_id)
    rows = _rows(conn, "kind = 'question' AND thread_ref IN (?, ?) AND external_id = ?",
                 (thread_ref, thread_ref.partition(":")[0], reply_to_ext))
    return rows[0] if rows else None


def posted_ask(conn, thread_ref: str, external_id: str | None) -> dict | None:
    """채널에 올린 권한 확인·질문 글(버튼 글)이면 그 remote_ask 행 (가장 최근 것), 아니면 None."""
    if not external_id:
        return None
    rows = _rows(conn, "thread_ref IN (?, ?) AND external_id = ? AND mode IS NOT ? ORDER BY created_at DESC",
                 (thread_ref, thread_ref.partition(":")[0], external_id, CODEX_WORKER))
    return rows[0] if rows else None


def answer_reply(conn, thread_ref: str, reply_to_ext: str | None, text: str, now: float) -> str | None:
    """'입력 대기' 알림에 단 답장이면 그 세션 입력창에 넣고 결과 글을, 아니면 None (평소처럼 dispatcher 로)."""
    row = question_for(conn, thread_ref, reply_to_ext)
    if not row:
        return None
    return _type_answer(conn, row, text, now)


def went_on(conn, sid: str, asked: float) -> bool:
    """질문을 올린 뒤 그 세션에 새 말이 들어갔는지: 터미널에서 답했거나 다른 일로 넘어가 이 질문에는 더 답할 수 없음."""
    last = conn.execute("SELECT last_prompt_at FROM agent_session WHERE session_id = ?", (sid,)).fetchone()
    return bool(last and last[0] and last[0] > asked + STALE_SLACK)


def _type_answer(conn, row: dict, text: str, now: float) -> str:
    if row["state"] not in ("sent", "forwarded") or now - row["created_at"] > QUESTION_TTL:
        return t("이미 처리됐거나 만료됨")
    if went_on(conn, row["session_id"], row["created_at"]):
        conn.execute("UPDATE remote_ask SET state = 'stale' WHERE token = ?", (row["token"],))
        return t("그 세션이 이미 다음으로 넘어감")
    surface = _surface(conn, row["session_id"], row)
    if not surface:
        # 후보 pane 중 그 글이 보이는 곳을 못 고름 → 다른 세션에 넣지 않게 입력 안 함
        return t("입력 못 함 (그 세션 화면을 못 찾음)") if _surface(conn, row["session_id"]) else t("세션 터미널을 모름")
    # Orca handle 은 자식 프로세스에 물려져 다른 대화의 터미널일 수 있음 → 그 질문이 화면에 보일 때만 넣음
    if surface.kind == "orca" and not _on_screen(row, _screen(surface)):
        return t("입력 못 함 (그 세션 화면을 못 찾음)")
    # 사용자 본인 말이라 그대로 입력. 채널로 온 글이라 터미널 입력처럼 relay 표시를 풀지 않게 기록
    from stoner import guard, mailbox
    guard.typed(conn, row["session_id"], now)
    if not type_in(surface, text):
        return t("입력 못 함 (쓰던 글이나 확인 창이 있음)")
    conn.execute("UPDATE remote_ask SET state = 'done', answered_at = ?, answer = ? WHERE token = ?",
                 (now, text[:mailbox.BODY_LIMIT], row["token"]))  # 웹의 대화·기록이 보낸 글을 그대로 보임
    return t("입력함 → {name}", name=_name(conn, row["session_id"]))


# ---------- Codex 위험 확인창 올리기 (stoner remote escalate) ----------
# Codex 탭의 명령 확인창은 hook 결정으로 답할 수 없고 화면 키로만 답함. dispatcher 가 안전한 것은 직접 처리하고
# 위험해서 사용자를 기다릴 것만 명시적으로 올리면, 그 탭 화면의 확인창 본문을 읽어 위험 확인(runask)과 같은 승인 전용 대화로 보냄.
# 승인 근거는 사용자 /run 코드·버튼뿐 (코드는 listen 메모리에만). 기록(remote_ask 행)은 누구나 쓸 수 있는 DB 라 믿지 않음:
# 올릴 때(runask.offer)와 키 넣기 직전(_answer_escalated) 모두 listen 이 그 탭 화면을 다시 읽어 본문 해시·명령이 기록과 같을 때만.

CODEX_RUN_HEAD = "Would you like to run the following command?"
CODEX_ONCE = ("Yes, proceed", "Yes, just this once")     # 한 번만 허용 (Enter 로 고름)
CODEX_NO = ("No, and tell Codex what to do differently", "No, continue without running it")  # 마지막 보기 (거부)
CODEX_FOOTER = "Press enter to confirm"
ESCALATED = "dispatcher 판단"                            # 위험 패턴에 안 걸렸지만 dispatcher 가 위험하다고 올린 것
ESCALATE_LINES = 80
_CODEX_OPTION = re.compile(r"^(?:([›❯>])\s*)?([1-9])\.\s+(.+?)$")
_BOX_EDGE = re.compile(r"^\s*[│┃]\s?|\s?[│┃]\s*$")


def codex_dialog(screen: str) -> dict | None:
    """화면의 (맨 아래) Codex 명령 확인창: {command, hash, selected, options}. 없거나 모양이 다르면 None.
    hash 는 머리글부터 보기까지 본문(선택 표시 제외) — 다른 명령·다른 보기·다른 사유면 달라짐."""
    lines = [_BOX_EDGE.sub("", x).rstrip() for x in screen.splitlines()]
    # 명령 본문(heredoc·문자열)에 머리글·보기 모양 줄을 넣어 보여 줄 명령·선택을 속일 수 있음 (PR #201 리뷰) →
    # 머리글은 화면에 하나만, 보기는 맨 아래 연속 블록(뒤로는 빈 줄·바닥글만)만, 본문 안에 보기 모양 줄이 있으면 거절
    heads = [i for i, x in enumerate(lines) if x.strip() == CODEX_RUN_HEAD]
    if len(heads) != 1:
        return None
    start = heads[0]
    end = len(lines)
    while end > start and (not lines[end - 1].strip() or lines[end - 1].strip().startswith(CODEX_FOOTER)):
        end -= 1
    first = end
    while first > start + 1 and _CODEX_OPTION.match(lines[first - 1].strip()):
        first -= 1
    if first == end:
        return None
    options = [_CODEX_OPTION.match(x.strip()) for x in lines[first:end]]
    if [m[2] for m in options] != [str(i) for i in range(1, len(options) + 1)] or sum(bool(m[1]) for m in options) != 1:
        return None
    if len(options) < 2 or not options[0][3].startswith(CODEX_ONCE) or not options[-1][3].startswith(CODEX_NO):
        return None
    body = lines[start + 1:first]
    if any(_CODEX_OPTION.match(x.strip()) for x in body):
        return None
    at = next((i for i, x in enumerate(body) if x.lstrip().startswith("$ ")), None)
    if at is None:
        return None
    indent = len(body[at]) - len(body[at].lstrip())
    cmd = [body[at].lstrip()[2:]] + [x[indent:] if x[:indent].strip() == "" else x.lstrip() for x in body[at + 1:]]
    while cmd and not cmd[-1].strip():
        cmd.pop()
    command = "\n".join(cmd).strip()
    if not command:
        return None
    texts = [" ".join(m[3].split()) for m in options]
    block = "\n".join([CODEX_RUN_HEAD, *(x.strip() for x in body), *(f"{m[2]}. {x}" for m, x in zip(options, texts))])
    return {"command": command, "hash": hashlib.sha256(block.encode()).hexdigest(),
            "selected": next(x for m, x in zip(options, texts) if m[1]), "options": texts}


PENDING_KEEP = 86400.0


def _record_codex_command(conn, sid: str, payload: dict, now: float) -> None:
    """Codex PermissionRequest 의 Bash 명령 원문을 남김 (escalate 가 화면 명령과 맞춰 보고, 승인 글에는 이 원문을 보임)."""
    from stoner import waittab
    data, key = payload.get("tool_input"), waittab.tool_key(payload)
    command = data.get("command") if isinstance(data, dict) else None
    if payload.get("tool_name") != "Bash" or not isinstance(command, str) or not command.strip() or not key:
        return
    with conn:
        conn.execute("DELETE FROM codex_pending_command WHERE created_at < ?", (now - PENDING_KEEP,))
        conn.execute("INSERT OR REPLACE INTO codex_pending_command (session_id, tool_key, command, created_at) "
                     "VALUES (?, ?, ?, ?)", (sid, str(key), command, now))


def _same_command(recorded: str, shown: str) -> bool:
    """hook 원문과 화면 명령이 같은지. 화면은 긴 줄을 접고 들여 쓰므로 공백만 무시함 (글자는 하나도 빠지면 안 됨)."""
    return bool(shown.strip()) and "".join(recorded.split()) == "".join(shown.split())


def _forged_lines(command: str) -> bool:
    """확인창 머리글·명령 줄·보기·바닥글 모양 줄이 든 명령 (화면 파싱을 속일 수 있음 → 원격 승인 대상 아님)."""
    for line in command.splitlines():
        x = line.strip()
        if x == CODEX_RUN_HEAD or x.startswith("$ ") or x.startswith(CODEX_FOOTER) or _CODEX_OPTION.match(x):
            return True
    return False


def _hook_pending(conn, sid: str, shown: str, key: str | None = None) -> tuple[str, str] | None:
    """그 세션의 열린 확인 대기 중 hook 이 기록한 (키, 원문) 가운데 화면 명령과 같은 것 (key 를 주면 그 키만).
    열린 대기가 없거나 같은 것이 없으면 None → 거절 (fail-closed)."""
    rows = conn.execute(
        "SELECT c.tool_key, c.command FROM codex_pending_command c JOIN session_wait w USING (session_id) "
        "WHERE c.session_id = ? AND w.cleared_at IS NULL AND w.reason = 'permission' AND c.created_at >= w.since "
        "ORDER BY c.created_at DESC", (sid,)).fetchall()
    found = [(k, c) for k, c in rows if (key is None or k == key) and _same_command(c, shown)]
    return found[0] if found else None


def _codex_on(conn, surface: str) -> str | None:
    """그 cmux 탭에서 (프로세스 tty 기준으로) 도는 살아 있는 Codex 세션. 하나가 아니면 None."""
    found = [sid for (sid,) in conn.execute(
        "SELECT session_id FROM agent_session WHERE agent = 'codex' AND ended_at IS NULL AND continued_in IS NULL")
        if _surface(conn, sid) == adapters.Term("cmux", surface)]
    return found[0] if len(found) == 1 else None


def escalated_dialog(conn, row: dict) -> dict | None:
    """올린 확인창이 지금도 그 탭 화면에 그대로 있으면 그 확인창, 아니면 None (탭이 바뀜·본문 해시 다름·명령 다름)."""
    surface = _surface(conn, row["session_id"])
    if not row.get("escalated_surface") or surface != adapters.Term("cmux", row["escalated_surface"]):
        return None
    d = codex_dialog(_screen(surface, lines=ESCALATE_LINES))
    if not d or d["hash"] != row.get("screen_hash") or not _matches_record(conn, row, d):
        return None
    return d


def _matches_record(conn, row: dict, d: dict) -> bool:
    """화면 명령이 행의 명령(hook 원문)과 같고, 그 hook 기록이 아직 열린 대기에 있음."""
    command = row.get("command") or ""
    return (_same_command(command, d["command"]) and not _forged_lines(command)
            and _hook_pending(conn, row["session_id"], d["command"], row.get("wait_key")) == (row.get("wait_key"), command))


def _answer_escalated(conn, row: dict, choice: str, surface: adapters.Term, close) -> tuple[str, str | None]:
    if choice not in ("y", "n") or surface != adapters.Term("cmux", row.get("escalated_surface") or ""):
        return close("stale", t("화면의 확인창이 올린 때와 다름"))
    d = codex_dialog(_screen(surface, lines=ESCALATE_LINES))
    if not d:
        return close("stale", t("화면에 확인 창이 없음"))
    if d["hash"] != row["screen_hash"] or not _matches_record(conn, row, d):
        return close("stale", t("화면의 확인창이 올린 때와 다름"))
    if not _still_mine(conn, row):
        return t("다른 곳에서 이미 답함 — 확인창이 남아 있으면 잠시 뒤 다시 답하세요"), None
    if choice == "y":
        if not d["selected"].startswith(CODEX_ONCE):
            return close("stale", t("확인창 선택이 '한 번 허용' 에 있지 않음 — 컴퓨터에서 확인"))
        sent = _cmux("send-key", "--force", "--surface", surface.id, "enter")
    else:
        sent = escape(surface)  # Codex: Esc = 'No, and tell Codex what to do differently'
    if not sent:
        return t("키 입력 실패"), None
    return close("done", t("✅ 허용함") if choice == "y" else t("🚫 거부함"))


def escalate(conn, surface: str, note: str | None, now: float, caller: str | None) -> str:
    """dispatcher 가 Codex 탭의 위험 확인창을 사용자 승인 대화로 올림. 결과 글 (못 올리면 ValueError).
    올리기만 함: 허용·거부는 사용자가 승인 전용 대화의 /run 코드·버튼으로만 (runask)."""
    from stoner import mailbox
    if not caller or not mailbox.is_dispatcher(conn, caller):
        raise ValueError(t("escalate 는 dispatcher 세션만 쓸 수 있음"))
    sid = _codex_on(conn, surface)
    if not sid:
        raise ValueError(t("그 cmux 탭에서 도는 Codex 세션을 찾지 못함: {surface}", surface=surface))
    d = codex_dialog(_screen(adapters.Term("cmux", surface), lines=ESCALATE_LINES))
    if not d:
        raise ValueError(t("그 탭 화면에서 Codex 명령 확인창을 찾지 못함 (명령 실행 확인창만 올릴 수 있음)"))
    # 화면 파싱만 믿지 않음 (명령이 화면보다 길면 진짜 머리글이 밀려나 명령 안 가짜 확인창이 보일 수 있음, PR #201 리뷰 2차):
    # Codex hook 이 받은 대기 중 명령 원문과 화면 명령이 같을 때만. 승인 글·위험 분류·키 직전 확인 모두 hook 원문 기준
    hit = _hook_pending(conn, sid, d["command"])
    if not hit:
        raise ValueError(t("Codex hook 이 기록한 대기 명령과 화면 명령이 같지 않음 (화면에 명령 전체가 안 보이거나 기록 없음) "
                           "— 컴퓨터에서 확인"))
    key, command = hit
    if _forged_lines(command):
        raise ValueError(t("명령 안에 확인창 머리글·보기 모양 줄이 있어 원격 승인 대상 아님 — 컴퓨터에서 확인"))
    if runask.has_secret(command) or runask._hidden(command):
        raise ValueError(t("명령에 비밀값 모양·숨은 문자가 있어 원격 승인 대상 아님 — 컴퓨터에서 확인"))
    if len(command) > FULL_MAX:
        raise ValueError(t("명령이 길어 전체를 못 보여 줌 — 컴퓨터에서 확인해 주세요"))
    old = conn.execute("SELECT token FROM remote_ask WHERE session_id = ? AND screen_hash = ? AND answered_at IS NULL "
                       "AND state IN ('queued', 'sent', 'done') AND created_at > ?",
                       (sid, d["hash"], now - ttl(conn))).fetchone()
    if old:
        return t("이미 올림 (token {token})", token=old[0])
    found = dangers(command, command)
    token = secrets.token_hex(8)
    # forwarded_at: dispatcher 가 올린 것이라 dispatcher 에 다시 넘기지 않고 채널로 바로 (가린 알림 + 승인 대화)
    conn.execute("INSERT INTO remote_ask (token, session_id, kind, tool_name, summary, danger, state, created_at, "
                 "forwarded_at, command, wait_key, escalated_surface, screen_hash, escalate_note) "
                 "VALUES (?, ?, 'permission', 'Bash', ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?)",
                 (token, sid, _clip(command), found[0] if found else ESCALATED, now, now, command,
                  key, surface, d["hash"], _clip(note or "", 200) or None))
    _ledger(conn, now, token)
    return t("올림 (token {token}) — listen 이 승인 전용 대화로 보냄 (사용자가 /run 코드·버튼으로 허용·거부)", token=token)


def escalate_main(surface: str, note: str | None) -> None:
    from stoner import mailbox
    conn = store.connect()
    try:
        with conn:
            print(escalate(conn, surface, note, time.time(), mailbox.caller_session(conn)))
    except ValueError as e:
        raise SystemExit(str(e))
    finally:
        conn.close()


# ---------- dispatcher 중계 ----------

def _newest(conn, row: dict) -> dict:
    """다시 발급한 token 이면 그 창의 마지막 것. dispatcher 는 처음 받은 token 만 앎 (알림·/pending·재시작으로도 새로 발급됨)."""
    if row["state"] != "reissued":
        return row
    later = _rows(conn, "session_id = ? AND kind = ? AND origin_at = ? AND summary = ? AND wait_key IS ? AND state <> 'reissued' "
                  "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                  (row["session_id"], row["kind"], row.get("origin_at") or row["created_at"], row["summary"], row.get("wait_key")))
    return later[0] if later else row


def attach_asks(conn, message_id: str, tokens, to_type: str, now: float | None = None, notes: list[str] | None = None) -> list[str]:
    """dispatcher 가 채널로 보내는 글(message_id) 아래에 넘겨받은 질문의 실제 내용·버튼을 달게 함 (flush_outbound → post_asks).
    버튼 글은 stoner 가 기록에서 만들므로 dispatcher 가 요약을 바꿔 써도 사용자는 실제 명령을 보고 누름.
    이미 보낸 버튼이 만료됐어도 그 창이 아직 열려 있으면 새 token 으로 다시 발급해서 붙임 (reissue). 붙인 token 목록.
    notes: 버튼을 붙이지 않은 이유를 담을 곳."""
    if not tokens:
        return []
    if to_type != "channel":
        raise ValueError(t("--ask 는 채널로 보내는 글에만"))
    attached = []
    for asked in dict.fromkeys(tokens):
        token = asked
        rows = _rows(conn, "token = ?", (token,))
        if not rows:
            raise ValueError(t("없는 token: {token}", token=token))
        if rows[0].get("mode") == CODEX_WORKER:
            raise ValueError(t("{token}: 이미 채널로 보냈거나 처리됨", token=token))
        rows = [_newest(conn, rows[0])]
        token = rows[0]["token"]
        late = time.time() if now is None else now
        soon = rows[0]["state"] == "queued" and rows[0]["kind"] == "permission" and not rows[0]["danger"]
        if soon or rows[0]["state"] == "sent" and rows[0]["forward_msg"] and not rows[0]["ask_msg"] \
                and late - rows[0]["sent_at"] < LATE_ASK:  # 한 창에 버튼 글은 하나: 글만 보냄
            conn.execute("UPDATE remote_ask SET ask_msg = ? WHERE token = ? AND state = 'sent'", (message_id, token))
            attached.append(asked)
            if notes is not None:
                notes.append(t("{token}: 버튼은 stoner 가 이미 보냈거나 곧 보냄 → 이 글에는 붙이지 않음. 사용자가 못 받았다고 하면 --ask 를 한 번 더 쓸 것",
                               token=asked))
            continue
        if rows[0]["state"] == "forwarded":
            row = rows[0]
            if _normal_choice(row) and _choice_closed(conn, row):
                raise Closed(t("이미 처리됐거나 만료됨"))
            unattached = " AND ask_msg IS NULL" if _normal_choice(row) else ""
            if not conn.execute("UPDATE remote_ask SET ask_msg = ? WHERE token = ? AND state = 'forwarded'" + unattached,
                                (message_id, token)).rowcount:
                raise Closed(t("이미 처리됐거나 만료됨"))
            attached.append(token)
            continue
        attached.append(reissue(conn, rows[0], time.time() if now is None else now, "forwarded", message_id))
    return attached


def post_asks(conn, ch, message_id: str, thread_ref: str, now: float, log=lambda *_: None) -> None:
    """dispatcher 글을 보낸 뒤 같은 대화에 --ask 로 붙인 질문마다 버튼 글 하나."""
    for row in _rows(conn, "ask_msg = ? AND state = 'forwarded'", (message_id,)):
        post(conn, ch, row, thread_ref, now, log)


def _norm_text(text: str) -> str:
    return " ".join(text.split()).lower()


def answer_forwarded(conn, token: str, answer: str, ref: str, now: float) -> str:
    """stoner remote answer: dispatcher 가 사용자의 글 답을 질문·입력 대기에 넘김. 권한 확인은 사용자 버튼으로만.
    ref 는 질문을 dispatcher 에 넘긴 뒤 허용 목록 사용자가 채널로 직접 보낸 메시지(전달·다른 사람 말 아님).
    입력 대기는 답이 그 메시지 안에 있어야 함 (dispatcher 가 지어낸 말을 세션에 넣지 못하게). 못 넘기면 ValueError."""
    from stoner import ingress
    rows = _rows(conn, "token = ?", (token,))
    if not rows:
        raise ValueError(t("없는 token: {token}", token=token))
    row = rows[0]
    if row.get("mode") == CODEX_WORKER:
        raise ValueError(t("이미 처리됐거나 만료됨"))
    if row["kind"] == "permission":
        raise ValueError(t("권한 확인은 사용자가 버튼으로만 답함 — --ask 로 버튼을 붙일 것"))
    if row["state"] not in ("forwarded", "sent") or not row["forwarded_at"]:
        raise ValueError(t("이미 처리됐거나 만료됨"))
    msg = conn.execute("SELECT sender, created_at FROM message WHERE id = ?", (ref.lstrip("#"),)).fetchone()
    channel = msg[0].removeprefix("external:") if msg and msg[0].startswith("external:") else None
    src = conn.execute("SELECT author_id, forwarded, text, thread_ref, reply_to_ext FROM inbound "
                       "WHERE channel = ? AND message_id = ?",
                       (channel, ref.lstrip("#"))).fetchone() if channel else None
    if not src or src[1] or src[0] not in ingress.allowed_users(conn, channel) or msg[1] <= row["forwarded_at"]:
        raise ValueError(t("--ref 는 질문을 넘긴 뒤 사용자가 채널로 직접 보낸 메시지여야 함"))
    if ingress.relay_channel(conn, channel) \
            and store.get_setting(conn, ingress.RELAY_REMOTE, "off") != "on":
        raise ValueError(ingress.t("relay 모드에서는 꺼져 있음 — 켜기: stoner config set slack_relay_remote on"))
    if row["kind"] == "question":
        if not answer.strip() or _norm_text(answer) not in _norm_text(src[2] or ""):
            raise ValueError(t("입력 대기 답은 사용자가 쓴 말 그대로 (--ref 메시지 안에 있어야 함)"))
        return _type_answer(conn, row, answer, now)
    target = posted_ask(conn, src[3], src[4])
    if row["state"] != "sent" or not target or target["token"] != token or (
        _normal_choice(row) and (row["choice_author"] or channel == "telegram")
        and not _choice_owner(row, src[3], f"{channel}:{src[0]}")
    ):
        raise ValueError(t("보기 답은 같은 대화에서 해당 질문 글에 답장한 메시지여야 함"))
    choice, said = _norm_text(answer), _norm_text(src[2] or "")
    options = json.loads(row["options"]) if row["options"] else []
    labels = [(str(i), _norm_text(label)) for i, label in enumerate(options, 1)]
    selected = [(number, label) for number, label in labels if said and said in (number, f"{number}번", label)]
    if len(selected) != 1 or choice not in selected[0]:
        raise ValueError(t("보기 답은 --ref 메시지에 적힌 하나의 보기 번호 또는 이름과 같아야 함"))
    return _answer(conn, row, selected[0][0], now, source="dispatcher")[0]


def answer_main(token: str, answer: str, ref: str) -> None:
    conn = store.connect()
    try:
        with conn:
            print(answer_forwarded(conn, token, answer, ref, time.time()))
    except ValueError as e:
        raise SystemExit(str(e))
