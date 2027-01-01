"""사용자 승인 원격 실행 (user run v1). 규격은 docs/spec/user-run-v1.md.

에이전트가 스크립트를 등록하면(`stoner run request`) stoner listen 이 승인 전용 대화에 경로·sha256·내용(첨부 파일)과
1회용 코드를 올리고, 승인 사용자가 그 대화에 코드를 입력하면 listen 이 그 스크립트를 실행해 종료 코드와 출력 끝부분을
회신함. 모델·세션·dispatcher 를 거치지 않음.

지키는 것:
- 실행은 listen 이 채널에서 직접 받은 입력(ingress.route → channel_command)으로만 시작됨. CLI·MCP·우편함 메시지·DB 값으로는
  시작되지 않음 (실행을 시작하는 명령이 없고, DB 의 상태 값을 보고 실행하는 흐름도 없음)
- 코드와 실행할 내용(경로·sha256·바이트)은 알림을 올린 listen 프로세스의 메모리(_pins)에만 있음. DB 의 user_run 은
  접수·상태·기록용이라 고쳐도 실행 내용·코드가 바뀌지 않음. 코드는 DB·로그에 남기지 않음 (받은 글도 가려서 기록)
- 사용자에게 보이는 것(글·첨부 파일)과 실행되는 것은 메모리의 같은 바이트. 디스크에 쓴 것을 다시 읽어 보내거나 실행하지 않음:
  첨부는 바이트로 올리고, 실행은 `#!` 의 실행기를 listen 이 직접 띄워 내용을 파이프로 넘김 (데이터 폴더의 파일은 기록용)
- 승인 전용 대화에 들어온 말은 전부 여기서 끝나고 우편함·dispatcher 로 넘어가지 않음
- 켜기·대화·폴더·승인 사용자 설정은 승인 기록이 있는 값일 때만 씀 (store.command_approved). 기본은 꺼짐
- listen 의 채널 주소·토큰·통신 경로가 환경변수로 바뀌어 있으면 쓰지 않음 (가짜 채널 서버가 코드를 보고 승인도 하게 됨)

막지 못하는 것: 같은 사용자 권한으로 stoner 소스·DB(설정과 승인 기록)·launchd 등록을 고치는 프로세스 (규격의 한계 참고)."""
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import signal
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from stoner import i18n, runprofile, runsummary, store
from stoner.channels import ChannelError, Inbound, redact

_EN = {
    "Top 에서 실행 승인: button(누르면 실행, 누가 눌렀는지 확인 안 함) | auth(지문 또는 Mac 암호) (기본 off, 켜기는 터미널에서 승인 필요)":
        "approve runs in Top: button (runs when pressed, without checking who pressed) | auth (Touch ID or the Mac password) (default off, turning it on needs terminal approval)",
    "Top 버튼으로 승인돼 실행함 (누가 눌렀는지는 확인 안 됨): {result}": "run after approval with the button in Top (who pressed it was not checked): {result}",
    "사용자가 승인해 실행함: {result}": "run after the user's approval: {result}",
    "출력 끝부분:\n{tail}\n전체 출력: {log}": "end of output:\n{tail}\nfull output: {log}",
    "(출력은 이 세션에 보내지 않음: --no-output 으로 등록함)": "(output is not sent to this session: registered with --no-output)",
    "Top 에서 거부": "denied in Top",
    "웹 Top 에서 거부": "denied in Top on the web",
    "실행 환경 검사 시간 초과": "run environment preflight timed out",
    "시스템 Python 버전을 확인할 수 없음": "could not determine the system Python version",
    "Python {version} 구문 오류 (줄 {line})": "Python {version} syntax error (line {line})",
    "pipefail 과 head 파이프라인은 SIGPIPE 로 실패할 수 있음": "head in a pipefail pipeline may fail with SIGPIPE",
    "고정 /dev/fd 경로는 실행 환경에서 달라질 수 있음": "a fixed /dev/fd path may differ in the run environment",
    "실행 PATH에서 찾을 수 없는 명령: {names}": "commands missing from the run PATH: {names}",
    "⌛ #{id} 만료됨 — 만료된 요청 모두 다시 받기: `/run again`": "⌛ #{id} expired — get every expired request again: `/run again`",
    "실행 요청 #{id}이 5분 이내 만료됩니다": "Run request #{id} expires in five minutes or less",
    "묶음 승인 모으기 시간 (초, 기본 120)": "batch approval collection window (seconds, default 120)",
    "on 이면 사용자 승인 원격 실행을 씀 (기본 off, 터미널에서 승인 필요)":
        "on: enable user-approved remote runs (default off; must be approved in a terminal)",
    "실행 승인 전용 대화 telegram:<대화 ID> (dispatcher 와 쓰는 대화와 달라야 함, 터미널에서 승인 필요)":
        "conversation used only for run approvals, telegram:<chat id> (must differ from the dispatcher chat; "
        "must be approved in a terminal)",
    "등록할 수 있는 스크립트 폴더 (콜론으로 여럿, 터미널에서 승인 필요)":
        "folders whose scripts may be registered (colon separated; must be approved in a terminal)",
    "실행을 승인할 수 있는 채널 user_id (쉼표로 여럿, 채널 허용 목록에도 있어야 함, 터미널에서 승인 필요)":
        "channel user_ids that may approve runs (comma separated; must also be in the channel allowlist; "
        "must be approved in a terminal)",
    "실행 요청 유효 시간 (초, 기본 1800)": "how long a run request stays valid (seconds, default 1800)",
    "실행 제한 시간 (초, 기본 600. 넘으면 중단)": "run time limit (seconds, default 600; stopped when exceeded)",
    "꺼져 있음": "off",
    "{key} 설정 없음": "{key} is not set",
    "{key} 가 터미널에서 승인한 값과 다름 (터미널에서 stoner config approve {key})":
        "{key} differs from the value approved in a terminal (run stoner config approve {key} in a terminal)",
    "run_chat 형식: telegram:<대화 ID>": "run_chat format: telegram:<chat id>",
    "run_chat 채널({ch})이 listen 채널({channel})과 다름": "run_chat channel ({ch}) differs from the listen channel ({channel})",
    "run_chat 이 dispatcher 와 쓰는 기본 대화와 같음 → 실행 승인 전용 대화를 따로 지정":
        "run_chat is the same conversation used with the dispatcher → set a separate conversation for run approvals",
    "run_dirs 에 있는 폴더가 없음": "none of the run_dirs folders exist",
    "파일 없음: {path}": "no such file: {path}",
    "허용 폴더 밖 ({dirs}): {path}": "outside the allowed folders ({dirs}): {path}",
    "열 수 없음: {path} ({err})": "cannot open: {path} ({err})",
    "일반 파일이 아님: {path}": "not a regular file: {path}",
    "소유자가 다른 파일: {path}": "file owned by another user: {path}",
    "다른 사용자가 고칠 수 있는 파일 (chmod go-w): {path}": "file writable by other users (chmod go-w): {path}",
    "너무 큼 ({kb}KB > {max}KB): {path}": "too large ({kb}KB > {max}KB): {path}",
    "첫 줄이 #! 로 시작해야 함 (무엇으로 실행할지)": "the first line must start with #! (what runs it)",
    "#! 의 실행기가 절대 경로의 실행 파일이 아님: {exe}": "the #! interpreter is not an executable at an absolute path: {exe}",
    "#! 의 env 가 {name} 을 찾을 수 없음 (실행 PATH: {path}) → 절대 경로로 적을 것":
        "env in the #! line cannot find {name} (run PATH: {path}) → write an absolute path",
    "경로에 보이지 않는 문자(U+{code})가 있음: {path}": "the path contains an invisible character (U+{code}): {path}",
    "내용 {line}번째 줄에 보이지 않는 문자(U+{code})가 있음 (줄바꿈은 LF 만): {path}":
        "line {line} contains an invisible character (U+{code}) (line breaks must be LF): {path}",
    "환경변수 {name} 로 채널 주소·토큰·통신 경로가 바뀌어 있음":
        "environment variable {name} changes the channel address, token or network path",
    "다른 사람의 요청을 처리 중인 세션이 열려 있는 동안은 실행을 등록할 수 없음 (그 세션이 끝난 뒤 다시 등록)":
        "no run can be registered while a session handling another person's request is open (register again after it ends)",
    "TLS 신뢰 파일(CA 묶음)을 root 만 바꿀 수 있는 곳에서 찾지 못함":
        "no TLS trust file (CA bundle) found in a place only root can change",
    "이 채널은 대화 인원을 확인할 수 없음": "this channel cannot report how many people are in the conversation",
    "이 채널은 파일을 내용 그대로 보낼 수 없음": "this channel cannot send the file content as is",
    "승인 전용 대화에 {n}명이 있음 (봇과 나, {want}명이어야 함)":
        "the approval conversation has {n} members (must be {want}: the bot and you)",
    "⚠️ #{id} 승인 요청을 올리지 않음: {why}": "⚠️ approval request #{id} was not posted: {why}",
    "listen 이 다시 시작돼 코드가 사라짐 → 다시 받기 `/run again`": "listen restarted and the code is gone → get it again with `/run again`",
    "승인했지만 앞 실행이 길어 차례 전에 만료": "approved, but it expired before its turn because an earlier run took long",
    "실행 안 됨 — 사용자가 승인했지만 앞 실행이 길어 차례 전에 만료됨. 사용자가 `/run again` 으로 다시 받을 수 있음 → 다시 등록하지 말 것": "not run — approved, but it expired before its turn because an earlier run took long. The user can get it again with `/run again` → do not register it again",
    "listen 이 다시 시작돼 코드가 사라짐 → stoner 가 곧 새 ID 로 다시 올림. 올렸는지 못 올렸는지 알려 줄 때까지 다시 등록하지 말 것":
        "listen restarted and the code is gone → stoner posts it again under a new ID soon. Do not register it again until you hear whether that worked",
    "listen 이 다시 시작됨 → 새로 올릴 수 있으면 아래에 올림": "listen restarted → posted again below if possible",
    "실행 안 됨 — listen 이 다시 시작돼 코드가 사라짐 → 다시 등록 (사용자가 먼저 `/run again` 으로 받으면 안 해도 됨)":
        "not run — listen restarted and the code is gone → register again (not needed if the user gets it again with `/run again` first)",
    "사용자가 거부·취소함: {why} → 같은 스크립트를 다시 등록하지 말고, 다른 방법을 찾거나 사용자에게 물을 것":
        "the user refused or canceled it: {why} → do not register the same script again; find another way or ask the user",
    "실행 안 됨 — 답 없이 만료됨. 사용자가 `/run again` 으로 다시 받을 수 있고, 그러면 새 ID 로 알려 줌 → 다시 등록하지 말고 기다리거나 다른 일을 할 것":
        "not run — it expired unanswered. The user can get it again with `/run again`, and you will be told the new ID → do not register "
        "it again; wait or do other work",
    "실행 안 됨 — 승인 요청을 채널에 올리지 못함 (사용자가 거부한 것이 아니라 아직 못 봄): {err} → 사용자가 `/run again` 으로 받거나, "
    "채널이 돌아온 뒤 다시 등록":
        "not run — the approval request could not be posted (the user has not refused it, they have not seen it): {err} → the user can "
        "get it with `/run again`, or register it again once the channel is back",
    "실행 결과를 모름: listen 이 다시 시작됨. 아직 돌고 있을 수 있음 → 다시 등록하지 말고 출력과 실제 상태를 먼저 확인할 것. 출력: {log}":
        "the result is unknown: listen restarted. The script may still be running → do not register it again; check its output and the "
        "actual state first. Output: {log}",
    "최근: #{id} `{name}` {result} · {at}": "recent: #{id} `{name}` {result} · {at}",
    "✅ 종료 코드 0": "✅ exit code 0", "❌ 종료 코드 {code}": "❌ exit code {code}", "⏱ 제한 시간 넘어 중단": "⏱ stopped at the time limit",
    "⏹ 사용자가 중단": "⏹ stopped by the user", "⚠️ 결과를 모름": "⚠️ result unknown",
    "아직 실행 안 됨 — 바뀐 글의 [⚠️ 정말 실행] 을 누르거나 코드를 입력": "not run yet — press [⚠️ Really run] in the updated post or type the code",
    "(보내다 끊김 — 아래에 다시 올림)": "(sending was cut off — posted again below)",
    "이 대화의 말은 dispatcher 에 전달되지 않음 (승인 전용). 부탁·질문은 봇과의 1:1 대화에 보내기.\n":
        "messages here do not reach the dispatcher (approvals only). Send requests and questions in the one-to-one chat with the bot.\n",
    "실행 안 됨 — 취소: {why} (이 요청을 거부한 것은 아님) → 다시 등록하기 전에 사용자에게 물을 것":
        "not run — canceled: {why} (this request itself was not refused) → ask the user before registering it again",
    "실행 안 됨 — 코드가 {n}번 틀려 열린 요청이 모두 취소됨 (거부한 것은 아님). 사용자가 `/run again` 으로 다시 받을 수 있음 → 다시 등록하지 말 것":
        "not run — {n} wrong codes canceled every open request (it was not refused). The user can get it again with `/run again` → do not "
        "register it again",
    "🚫 실행 안 됨": "🚫 not run",
    "(결과 글을 제때 못 보냄)": "(this result could not be sent in time)",
    "listen 이 다시 시작됐지만 스크립트는 계속 돌고 있음 → 다시 등록하지 말고 기다릴 것. 끝나면 알려 줌":
        "listen restarted, but the script is still running → do not register it again; wait. You will be told when it ends",
    "🔄 #{id}: listen 이 다시 시작됨. 스크립트는 계속 돌고 있음 → 끝나면 알림. 중단: `/run stop`":
        "🔄 #{id}: listen restarted. The script is still running → you will be told when it ends. Stop it: `/run stop`",
    "제한 시간을 넘어 중단됨. 출력: {log}": "stopped at the time limit. Output: {log}",
    "⏱ #{id} 제한 시간을 넘어 중단함": "⏱ #{id} stopped at the time limit",
    " (출력이 더 있을 수 있음)": " (there may be more output)",
    "전달 프로세스가 시작하지 못함": "the relay process did not start",
    "⚠️ #{id} 결과를 모름 · 전달 프로세스가 죽어 중간에 멈췄을 수 있음 → 실제로 됐는지 확인 · {sec}":
        "⚠️ #{id} result unknown · the relay process died, so the script may have stopped half way → check whether it worked · {sec}",
    "#{id} 의 프로세스를 지금 확인하지 못해 중단 신호를 보내지 않음 → 잠시 뒤 다시":
        "could not check the process of #{id} just now, so no stop signal was sent → try again in a moment",
    "사용자가 중단함. 출력: {log}": "stopped by the user. Output: {log}",
    "⏹ #{id} 중단함": "⏹ #{id} stopped",
    "끝났지만 결과를 모름: 도는 사이 listen 이 다시 시작됨 → 다시 등록하지 말고 실제 상태를 먼저 확인할 것. 출력: {log}":
        "it ended, but the result is unknown: listen restarted while it ran → do not register it again; check the actual state first. "
        "Output: {log}",
    "⚠️ #{id}: 끝났지만 도는 사이 listen 이 다시 시작돼 종료 코드를 모름 → 실제로 됐는지 확인. 출력: {log}":
        "⚠️ #{id}: it ended, but listen restarted while it ran, so the exit code is unknown → check whether it worked. "
        "Output: {log}",
    "승인됨 · 차례 대기": "approved · waiting its turn",
    "#{id} 처리됨": "#{id} handled",
    "출력은 올리지 않음: {why}": "output not posted: {why}",
    "결과(종료 코드)만 이 세션에 알리고 출력은 보내지 않음 (출력에 비밀값이 나올 수 있을 때)":
        "tell this session only the result (exit code), not the output (when the output may contain secrets)",
    "이 값으로 원격 실행 설정을 승인하려면 {number} 입력: ": "To approve this value for remote runs, type {number}: ",
    "글자 파일(UTF-8)만: {path}": "text files (UTF-8) only: {path}",
    "원격 실행을 쓸 수 없음: {why}. 사용자가 터미널에서 설정해야 함 (docs/spec/user-run-v1.md)":
        "remote runs are unavailable: {why}. The user must set it up in a terminal (docs/spec/user-run-v1.md)",
    "다른 사람의 요청을 처리 중인 세션은 실행을 등록할 수 없음": "a session handling another person's request cannot register a run",
    "--summary 필요: 무엇을 왜 실행하는지 한 줄": "--summary required: one line on what runs and why",
    "열린 실행 요청이 이미 {n}건 (최대 {max}) → 먼저 처리되거나 취소돼야 함":
        "{n} run requests are already open (max {max}) → they must be handled or cancelled first",
    "🔐 실행 승인 요청 #{id}": "🔐 Run approval request #{id}",
    "파일: `{path}`": "file: `{path}`",
    "크기 {size} · {n}줄 · sha256 `{sha}`": "size {size} · {n} lines · sha256 `{sha}`",
    "등록한 쪽 (스스로 적은 값, 확인 안 됨): {who}": "registered by (self-declared, unverified): {who}",
    "에이전트 주장 (확인 안 됨): {summary}": "agent's claim (unverified): {summary}",
    "#{id} 내용·요약을 확인한 뒤 [✅ 실행] 을 누르거나 아래 명령을 복사해 이 대화에 입력:":
        "#{id} After checking the content and summary, press [✅ Run] or copy the command below and send it here:",
    "✅ 실행": "✅ Run", "❌ 거부": "❌ Deny", "⚠️ 정말 실행": "⚠️ Really run",
    "⚠️ 위험도 높음 — 원문·요약을 다시 확인한 뒤 [⚠️ 정말 실행]": "⚠️ High risk — check the original and summary again, then [⚠️ Really run]",
    "위험도 높음 — 한 번 더 확인": "High risk — confirm once more",
    "이미 끝난 요청의 버튼 (처리됨·만료) — 지금 상태: /run": "This request has already ended (handled or expired) — see /run",
    "stoner 가 올린 버튼이 아님": "Not a button posted by stoner",
    "버튼 승인이 꺼짐 (run_buttons off) — 코드를 입력": "Button approval is off (run_buttons off) — type the code",
    "승인 대화 인원을 아직 확인하지 못함 — 잠시 뒤 다시 누름": "The approval conversation's members are not confirmed yet — press again shortly",
    "❌ #{id} 거부함 (버튼)": "❌ #{id} denied (button)",
    "사용자가 채널에서 거부 (버튼)": "denied by the user in the channel (button)",
    "승인 대화 인원이 바뀜": "the approval conversation's members changed",
    "버튼이 바뀜 — 봇 토큰 유출 의심, 요청 취소": "the buttons were changed — bot token may have leaked; request cancelled",
    "🧹 AI 참고 설명 지움 (요청 닫힘)": "🧹 AI reference note removed (request closed)",
    "on 이면 승인 대화의 실행 승인 글에 [✅ 실행][❌ 거부] 버튼을 닮 (기본 on, 끄면 코드 입력만)":
        "on: put [✅ Run][❌ Deny] buttons on approval posts in the approval conversation (default on; off = code only)",
    "on 이면 승인 글 다음에 AI 참고 설명을 별도 글로 붙임 (기본 off, 켜기는 터미널에서 승인 필요)":
        "on: add an AI reference note as a separate post after the approval post (default off; turning on needs terminal approval)",
    "AI 참고 설명 명령 (stdin → stdout, 도구 없이: claude -p --tools \"\" --strict-mcp-config, 터미널 승인 필요)":
        "command for the AI reference note (stdin → stdout, without tools: claude -p --tools \"\" --strict-mcp-config; "
        "needs terminal approval)",
    "실행: `{exe}` · 작업 폴더 `{cwd}` · PATH `{path}` · 제한 시간 {limit}":
        "runs with `{exe}` · in `{cwd}` · PATH `{path}` · time limit {limit}",
    "⚠️ 실행기 `{exe}` 는 root 소유가 아니라서 바뀔 수 있음": "⚠️ interpreter `{exe}` is not owned by root, so it can be replaced",
    "⚙️ 지금 설정 (바뀌었거나 listen 이 다시 뜬 뒤 첫 요청이라 보여 줌) — 허용 폴더: {dirs} · 승인 사용자: {users}":
        "⚙️ current settings (shown because they changed or this is the first request since listen started) — "
        "allowed folders: {dirs} · approvers: {users}",
    "내용 (전체 {n}줄):": "content (all {n} lines):",
    "내용 앞부분 ({shown}/{n}줄) — 전체는 첨부 파일로 확인:": "start of the content ({shown}/{n} lines) — see the attached file for all of it:",
    "내용 (이어서 {i}/{n}):": "content (continued {i}/{n}):",
    "#{id} 내용을 확인한 뒤 실행하려면 아래 명령을 복사해 이 대화에 입력:":
        "#{id} after checking the content, copy the command below and send it here to run it:",
    "만료 {at}": "expires {at}",
    "취소: `/run cancel {id}`": "cancel: `/run cancel {id}`",
    "{n}분": "{n} min", "{n}초": "{n}s", "{n}시간": "{n} h",
    "만료: {when} ({left} 뒤)": "Expires: {when} (in {left})",
    "⚠️ --ttl {asked} 대신 {left} 뒤인 {when} 에 만료됨 (설정 run_ttl_sec {limit} 보다 길게는 안 됨. 같은 내용의 열린 요청이면 그 만료 그대로)":
        "⚠️ Expires at {when}, in {left}, not after --ttl {asked} (never longer than run_ttl_sec, {limit}; an open request with the same content "
        "keeps its expiry)",
    "#{id} 코드 무효: {why}": "#{id} code void: {why}",
    "만료": "expired", "취소됨": "cancelled",
    "원격 실행이 꺼짐 ({why})": "remote runs are off ({why})",
    "등록 뒤 파일이 바뀜 (등록 sha256 {old} → 지금 {new})": "the file changed after registration (registered sha256 {old} → now {new})",
    "채널로 승인 요청을 보내지 못함: {err}": "could not send the approval request to the channel: {err}",
    "[stoner run] #{id} {what}": "[stoner run] #{id} {what}",
    "실행 안 됨 — {why} (사용자가 거부한 것은 아님) → 원인을 고친 뒤 다시 등록": "not run — {why} (the user did not refuse it) → fix the cause, then register it again",
    "실행 안 됨 — 만료 (사용자가 코드를 입력하지 않음)": "not run — expired (the user did not enter the code)",
    "실행 안 됨 — 취소: {why}": "not run — cancelled: {why}",
    "실행 결과를 확인하지 못함 (listen 이 다시 시작됨). 출력: {log}":
        "result unknown (listen restarted). output: {log}",
    "⚠️ #{id}: listen 이 다시 시작돼 실행 결과를 확인하지 못함. 실행 중이었으면 계속 돌고 있을 수 있음. 출력: {log}":
        "⚠️ #{id}: listen restarted, so the run's result is unknown. It may still be running. Output: {log}",
    "거부: {why}": "refused: {why}",
    "직접 입력한 글만 받음 (전달·버튼·다른 사람의 메시지는 안 됨)":
        "only text you type yourself (no forwards, buttons or other people's messages)",
    "실행을 승인할 수 있는 사용자가 아님": "you are not allowed to approve runs",
    "실행 승인은 지정한 승인 전용 대화에서만 받음": "run approvals are accepted only in the dedicated approval conversation",
    "이 대화 = {ref}\n승인 전용 대화로 쓰려면 터미널에서: stoner config set run_chat {ref}":
        "this conversation = {ref}\nto use it for run approvals, in a terminal: stoner config set run_chat {ref}",
    "사용법: /run <코드> (실행·위험 확인 허용) · /run no <코드> (위험 확인 거부) · /run (열린 요청) · /run again [ID] (만료된 요청 다시 받기) · "
    "/run cancel <ID> · /run stop (실행 중단) · /run revoke <범위 ID> · /run allow (작업 단위 승인) · /run off (기능 끄기)":
        "usage: /run <code> (run, or allow a risky prompt) · /run no <code> (deny a risky prompt) · /run (open requests) · /run again [ID] (get expired requests again) · "
        "/run cancel <ID> · /run stop (stop the run) · /run revoke <scope ID> · /run allow (work approval) · /run off (turn it off)",
    "사용법: /run revoke <범위 ID>": "usage: /run revoke <scope ID>",
    "/run always 는 작업 폴더 밖 새 작업 세션 카드의 코드에만 씀":
        "/run always only works with the code of a card for launching a worker outside the work folder",
    "🔒 범위 #{id} 거둠": "🔒 revoked scope #{id}",
    "#{id} 살아 있는 범위 아님": "#{id} is not a live scope",
    "열린 실행 요청 없음": "no open run requests",
    "#{id} {state} · `{path}` · 만료 {at}": "#{id} {state} · `{path}` · expires {at}",
    "승인 대기": "waiting for approval", "알림 준비 중": "being announced", "실행 중": "running",
    "맞는 코드 없음 (열린 요청 {n}건)": "no matching code ({n} open requests)",
    "코드를 {n}번 틀려 열린 요청을 모두 취소함 → 다시 받기 `/run again`": "{n} wrong codes, so every open request was cancelled → get them again with `/run again`",
    "코드 {n}번 틀림": "{n} wrong codes",
    "#{id} 만료됨 → 다시 등록 필요": "#{id} expired → register again",
    "다른 실행(#{id})이 진행 중 → 끝난 뒤 다시 입력 (코드는 그대로)": "another run (#{id}) is in progress → enter it again afterwards (the code stays valid)",
    "#{id} 는 취소됐거나 이미 처리됨": "#{id} was cancelled or already handled",
    "▶️ #{id} 실행 시작": "▶️ #{id} started",
    "▶️ #{id} 실행 시작: `{path}` (sha256 `{sha}`)\n끝나면 결과를 여기로 보냄 · 중단: /run stop":
        "▶️ #{id} started: `{path}` (sha256 `{sha}`)\nThe result will be posted here · stop: /run stop",
    "🚫 #{id} 취소함": "🚫 #{id} cancelled", "#{id} 열린 요청 아님": "#{id} is not an open request",
    "사용자가 채널에서 취소": "cancelled by the user on the channel",
    "사용법: /run cancel <ID>": "usage: /run cancel <ID>",
    "⏹ #{id} 중단 신호 보냄 (안 멈추면 /run stop 한 번 더 → 강제 종료)":
        "⏹ stop signal sent to #{id} (if it keeps running, /run stop once more → force kill)",
    "실행 중인 것 없음": "nothing is running",
    "🔒 원격 실행 끔. 열린 요청 {n}건 취소. 다시 켜기는 터미널에서만: stoner config set run_enabled on":
        "🔒 Remote runs turned off. {n} open requests cancelled. Turn back on only in a terminal: stoner config set run_enabled on",
    "사용자가 채널에서 끔 (/run off)": "turned off by the user on the channel (/run off)",
    "🚫 #{id} 실행 안 함: {why}": "🚫 #{id} not run: {why}",
    "⚠️ #{id} 실행 못 함: {why}": "⚠️ #{id} could not run: {why}",
    "✅ #{id} 끝남 · 종료 코드 0 · {sec}": "✅ #{id} finished · exit code 0 · {sec}",
    "❌ #{id} 실패 · 종료 코드 {code} · {sec}": "❌ #{id} failed · exit code {code} · {sec}",
    "⏱ #{id} 제한 시간({limit}) 넘어 중단 · {sec}": "⏱ #{id} stopped at the time limit ({limit}) · {sec}",
    "⏹ #{id} 사용자가 중단 · {sec}": "⏹ #{id} stopped by the user · {sec}",
    "실행을 시작하지 못함 (listen 내부 오류) → 다시 등록 필요": "the run could not be started (listen internal error) → register again",
    "(출력 없음)": "(no output)", "전체 출력: `{log}`": "full output: `{log}`",
    "원격 실행: 켜짐 · 승인 대화 {chat} · 폴더 {dirs} · 승인 사용자 {users}":
        "remote runs: on · approval chat {chat} · folders {dirs} · approvers {users}",
    "원격 실행: 쓸 수 없음 — {why}": "remote runs: unavailable — {why}",
    "실행 요청 없음": "no run requests",
    "#{id} 등록함. stoner listen 이 승인 전용 대화에 내용과 코드를 올림 — 실행은 사용자가 그 대화에 코드를 입력해야만 됨 "
    "(에이전트는 코드를 볼 수 없고 실행을 시작할 수 없음). 결과는 이 세션으로 알려 줌":
        "#{id} registered. stoner listen posts the content and a code in the approval conversation — it runs only when the "
        "user types the code there (agents cannot see the code or start the run). The result will be sent to this session",
    "실행 요청 #{id} 없음": "no run request #{id}",
    "사용자 승인 원격 실행: 스크립트를 등록하면 사용자가 채널의 승인 전용 대화에 코드를 입력해야 stoner listen 이 실행 (모델을 거치지 않음)":
        "user-approved remote runs: register a script; stoner listen runs it only after the user types the code in the "
        "approval conversation on the channel (no model involved)",
    "스크립트 등록 (실행은 사용자 승인 뒤 listen 이 함)": "register a script (listen runs it after the user approves)",
    "허용 폴더(run_dirs) 안의 스크립트 경로": "path of a script inside the allowed folders (run_dirs)",
    "무엇을 왜 실행하는지 한 줄 (채널에 '에이전트가 쓴 요약' 으로 보임)":
        "one line on what runs and why (shown on the channel as the agent's summary)",
    "요청 유효 시간 (예: 30m, 설정 run_ttl_sec 보다 길게는 안 됨)": "how long the request is valid (e.g. 30m; never longer than run_ttl_sec)",
    "등록하는 세션 ID (기본: 현재 세션)": "registering session ID (default: current session)",
    "실행 요청 목록 (열린 것, --all 은 끝난 것까지)": "list run requests (open ones; --all includes finished)",
    "끝난 요청까지": "include finished requests",
    "요청 한 건 상세 (상태·승인·결과·출력 끝부분)": "one request in detail (state, approval, result, end of output)",
    "더는 필요 없어지면 거두기: `stoner run cancel {id}`": "If it is no longer needed, withdraw it: `stoner run cancel {id}`",
    "이 요청으로 바뀌는 앞 요청을 거둠 (여러 번). 만료된 것도 사용자가 다시 받을 수 없게 됨":
        "withdraw the earlier request this one replaces (repeatable). The user can no longer get it again, even if it had expired",
    "더는 필요 없는 요청 거두기: 열린 것은 취소, 만료된 것은 사용자가 다시 받을 수 없게 함":
        "withdraw a request that is no longer needed: an open one is cancelled, an expired one can no longer be got again",
    "거두는 세션 ID (기본: 현재 세션)": "session ID that withdraws it (default: the current session)",
    "거두는 이유 한 줄 (기록에 남음)": "why it is withdrawn, one line (kept in the log)",
    "#{id} 거둘 것이 없음 (이미 실행 중이거나 끝났거나, 다시 받을 수 있는 시간이 지남)":
        "#{id} nothing to withdraw (it is running or done, or can no longer be got again)",
    "새 요청으로 바뀜": "replaced by a new request", "#{id} 거둠 (새 요청으로 바뀜)": "#{id} withdrawn (replaced by a new request)",
    "세션·CLI 에서 취소": "cancelled from a session or the CLI",
    "#{id} 취소함": "#{id} cancelled",
    # M7 실행 프로필
    "--locale 은 KEY=VALUE": "--locale takes KEY=VALUE",
    "Python 3.12 실행기 절대 경로 (venv·uv 아님)": "absolute path of a Python 3.12 interpreter (not a venv or uv)",
    "⚠️ Python 설치 `{prefix}` 를 같은 계정이 바꿀 수 있음 — 실행 직전에 manifest 로 다시 확인. "
    "설치 밖 라이브러리(확장 모듈이 읽는 openssl 등)는 고정하지 않음":
        "⚠️ The same account can modify the Python installation `{prefix}`; the manifest is checked again right before "
        "launch. Libraries outside the installation (such as the openssl that extension modules load) are not pinned",
    "⚠️ 스크립트가 부르는 프로그램은 정적 검사로 찾은 리터럴 호출만 고정함 — 표준 라이브러리 안의 다른 경로로 숨긴 실행은 "
    "막지 못할 수 있으니 승인 전에 스크립트를 확인":
        "⚠️ Only literal calls found by a static scan are pinned; a launch hidden through another path in the standard "
        "library may not be caught, so review the script before approving",
    "⚠️ 같은 계정의 다른 프로세스는 마지막 확인과 실행 사이에 파일을 바꿀 수 있음 (0700 임시 폴더는 다른 계정만 막음). "
    "받아들일 수 없으면 프로필 없이 고정 시스템 환경으로 등록":
        "⚠️ Another process of the same account can change files between the last check and use (the 0700 staging folder "
        "only keeps other accounts out). If that is not acceptable, register without a profile to keep the fixed system environment",
    "⚠️ 선택한 폴더 `{dir}` 는 에이전트(같은 계정)가 바꿀 수 있음 — 실행 때 경로·해시가 다르면 거부":
        "⚠️ The agent (same account) can modify the selected directory `{dir}`; launch is refused if a path or hash differs",
    "넘길 언어 설정 (여러 번, LANG·LC_*). 없으면 이 셸의 값": "locale to pass (repeatable, LANG and LC_*); defaults to this shell's values",
    "넣지 않는 값 (이름만):": "excluded values (names only):",
    "도우미 `{name}` ← `{path}` · sha256 `{sha}`": "helper `{name}` ← `{path}` · sha256 `{sha}`",
    "도우미 폴더 후보 (PATH, 시스템 폴더 제외):": "candidate helper directories (PATH, without the system directories):",
    "도우미를 찾을 폴더 (여러 번, 예: /opt/homebrew/bin)": "directory to search for helpers (repeatable, e.g. /opt/homebrew/bin)",
    "승인하지 않아 저장하지 않음": "not approved; nothing saved",
    "실행 프로필 `{name}` 개정 {rev} · digest `{digest}`": "run profile `{name}` revision {rev} · digest `{digest}`",
    "실행 프로필 {name} 없음 (터미널에서 stoner run profile save)": "no run profile named {name} (save one in a terminal: stoner run profile save)",
    "실행 프로필 {name} 의 실행기·도우미·표준 라이브러리가 등록 뒤 바뀜 → 다시 등록 필요":
        "the interpreter, helpers or standard library of run profile {name} changed after registration; register again",
    "실행 프로필 {name} 이 등록 뒤 바뀌었거나 없음 (개정 {rev}) → 다시 등록 필요":
        "run profile {name} changed or is missing since registration (revision {rev}); register again",
    "실행 프로필 {name} 이 승인 뒤 바뀜 (개정 {rev}) → 다시 등록 필요": "run profile {name} changed after approval (revision {rev}); register again",
    "실행 프로필 없음": "no run profiles",
    "실행 프로필 정리 (되돌리기 전 stoner run profile drain)": "run profile drain (stoner run profile drain before a rollback)",
    "실행 프로필: 로그인 환경 미리 보기·저장(터미널에서만)·되돌리기 전 정리":
        "run profiles: preview the login environment, save (terminal only), drain before a rollback",
    "실행 프로필로 실행기·도우미·표준 라이브러리를 고정해 등록 (stoner run profile)":
        "register with a run profile that pins the interpreter, helpers and standard library (stoner run profile)",
    "실행: `{python} -I -S -B` (sha256 `{sha}`) · 작업 폴더 `{cwd}` · PATH `{path}:<0700 임시 폴더>` · 제한 시간 {limit}":
        "Runs: `{python} -I -S -B` (sha256 `{sha}`) · working dir `{cwd}` · PATH `{path}:<0700 staging folder>` · time limit {limit}",
    "언어 설정:": "locale:",
    "언어 설정: {locale}": "locale: {locale}",
    "이 셸의 환경에서 프로필에 넣을 수 있는 값 (값을 실행·저장하지 않음, 제외한 값은 이름만)":
        "values from this shell's environment that a profile can use (nothing runs or is saved; excluded values show names only)",
    "저장: stoner run profile save <이름> --python <python3.12 절대 경로> --dir <폴더> (터미널에서)":
        "save: stoner run profile save <name> --python <absolute python3.12 path> --dir <directory> (in a terminal)",
    "Python 설치 `{prefix}` (site-packages 제외) · 파일 {n}개 · manifest `{sha}`":
        "Python installation `{prefix}` (without site-packages) · {n} files · manifest `{sha}`",
    "프로필 {name} 개정 {rev} 저장 (digest {digest}). 등록: stoner run request <스크립트> --profile {name}":
        "saved profile {name} revision {rev} (digest {digest}). Register: stoner run request <script> --profile {name}",
    "프로필 목록 (이름마다 마지막 개정)": "list profiles (latest revision of each name)",
    "프로필 새 개정 저장 (터미널에서 숫자를 따라 쳐야 함)": "save a new profile revision (type the shown number in a terminal)",
    "프로필 저장은 터미널에서만 (run 설정과 같음)": "profiles can be saved only in a terminal (like the run settings)",
    "프로필로 등록한 열린 요청 {n}건 취소: {ids}": "cancelled {n} open profiled requests: {ids}",
    "프로필로 등록한 열린 요청을 모두 취소 (M7 이전 버전으로 되돌리기 전)":
        "cancel every open request registered with a profile (before rolling back to a pre-M7 version)",
}
t = i18n.translator(_EN)

ENABLED, CHAT, DIRS, USERS = "run_enabled", "run_chat", "run_dirs", "run_allowed_users"
TTL_KEY, TIMEOUT_KEY = "run_ttl_sec", "run_timeout_sec"
# 터미널에서 사람이 승인한 값일 때만 쓰는 설정 (store.command_approved). cli 의 config set·approve 가 같이 봄
APPROVED = (ENABLED, CHAT, DIRS, USERS)
TOP_APPROVE = "run_top_approve"     # Top 에서 승인 (top_approve.py). 없어도 원격 실행은 되므로 APPROVED(load 가 모두 요구)와 따로 둠
NUMBERED = (*APPROVED, TOP_APPROVE)  # 터미널에서 숫자를 따라 쳐야 승인되는 설정
SETTINGS = {
    ENABLED: "on 이면 사용자 승인 원격 실행을 씀 (기본 off, 터미널에서 승인 필요)",
    CHAT: "실행 승인 전용 대화 telegram:<대화 ID> (dispatcher 와 쓰는 대화와 달라야 함, 터미널에서 승인 필요)",
    DIRS: "등록할 수 있는 스크립트 폴더 (콜론으로 여럿, 터미널에서 승인 필요)",
    USERS: "실행을 승인할 수 있는 채널 user_id (쉼표로 여럿, 채널 허용 목록에도 있어야 함, 터미널에서 승인 필요)",
    "run_batch_window_sec": "묶음 승인 모으기 시간 (초, 기본 120)",
    TTL_KEY: "실행 요청 유효 시간 (초, 기본 1800)",
    TIMEOUT_KEY: "실행 제한 시간 (초, 기본 600. 넘으면 중단)",
    "run_buttons": "on 이면 승인 대화의 실행 승인 글에 [✅ 실행][❌ 거부] 버튼을 닮 (기본 on, 끄면 코드 입력만)",
    TOP_APPROVE: "Top 에서 실행 승인: button(누르면 실행, 누가 눌렀는지 확인 안 함) | auth(지문 또는 Mac 암호) (기본 off, 켜기는 터미널에서 승인 필요)",
    "run_ai_explain": "on 이면 승인 글 다음에 AI 참고 설명을 별도 글로 붙임 (기본 off, 켜기는 터미널에서 승인 필요)",
    "run_explain_command": "AI 참고 설명 명령 (stdin → stdout, 도구 없이: claude -p --tools \"\" --strict-mcp-config, 터미널 승인 필요)",
}
WATCHED = tuple(SETTINGS)          # 바뀌면 listen 이 채널로 알림 (ingress.WATCHED_SETTINGS)
SUPPORTED = ("telegram",)          # Slack relay 는 relay 가 글을 위조할 수 있어 안 받음, Slack app 은 v1 에서 확인 안 함
# listen 이 이런 환경변수와 함께 떠 있으면 채널 주소·토큰·통신 경로가 바뀔 수 있음 (루프백 가짜 API, 프록시 + 다른 인증서 묶음)
# → 승인 요청과 코드가 다른 서버로 가고 그 서버가 '사용자 입력' 을 만들어 줄 수 있으므로 기능을 끔
ENV_BLOCK = ("STONER_TELEGRAM_API", "STONER_TELEGRAM_TOKEN", "STONER_TEST", "HTTPS_PROXY", "https_proxy", "ALL_PROXY",
             "all_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR")
RUN_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"  # 스크립트에 넘기는 PATH (사용자가 쓸 수 있는 폴더를 넣지 않음. 더 필요하면 스크립트가 정함)
MEMBERS = 2                        # 승인 전용 대화 인원: 봇과 사용자
TTL, TTL_MIN, TTL_MAX = 1800.0, 60.0, 86400.0
TIMEOUT, TIMEOUT_MIN, TIMEOUT_MAX = 600.0, 5.0, 14400.0
MAX_BYTES = 256 * 1024             # 스크립트 크기 상한 (사람이 읽고 승인할 수 있는 크기)
MAX_PENDING = 5                    # 열린 요청 수 상한 (승인 요청 도배 방지)
OUTPUT_WAIT = 2.0                  # 실행이 끝난 뒤 파이프에 남은 출력을 기다리는 시간 (백그라운드 자식이 파이프를 쥐고 있으면 그만큼만)
MAX_FAILS, FAIL_WINDOW = 5, 600.0  # 이 시간 안에 코드를 이만큼 틀리면 열린 요청을 모두 취소
ANNOUNCE_WAITS = (0.0, 10.0, 60.0, 180.0, 300.0)  # 승인 요청을 못 올렸을 때 다시 해 볼 때까지 (맥이 막 깨어났거나 잠깐 끊긴 동안 버리지 않게)
ANNOUNCE_ATTEMPTS = len(ANNOUNCE_WAITS) + 1
UNSENT_KEEP = 6 * 3600.0           # 못 보낸 결과 글을 이만큼 다시 보내 봄
EDIT_RETRY = 30.0                    # 못 고친 글을 다시 고쳐 보는 간격
UNTOLD = "run_untold"               # 결과 글을 아직 못 보낸 요청 ID 목록 (설정, JSON). listen 이 다시 떠도 결과를 알리게
RECENT_SEC = 24 * 3600.0           # `/run` 에 보일 최근 실행

SUMMARY_MAX = 200
INLINE_MAX = 9000                  # 이보다 짧은 내용은 채널 글로 전부 보여 줌 (그보다 길면 앞부분 + 첨부 파일)
PART = 2500                        # 내용 한 토막. 채널이 글을 나누면 코드 블록이 깨지므로 글 하나를 POST_MAX 안으로
POST_MAX = 3300
PREVIEW_LINES = 25
TAIL_BYTES, TAIL_LINES, TAIL_CHARS = 16 * 1024, 40, 2500
CLAIM_GRACE = 30.0                 # 코드를 받은 뒤 이 안에 실행 스레드가 안 뜨면 자리를 비움
KILL_WAIT = 5.0
OPEN = ("requested", "announced")
COLUMNS = ("id, path, sha256, size, summary, requester, state, created_at, expires_at, announced_at, boot, channel, "
           "thread_ref, external_id, attempts, approved_by, approved_at, approved_ext, started_at, finished_at, pid, "
           "exit_code, output_path, error, tell_output, run_env, run_env_revision, run_env_digest, run_env_pins")
RUN_RE = re.compile(r"^/run(?:@\w+)?(?:\s+(.*))?$", re.S | re.I)
_CODE_RE = re.compile(r"[\d\s-]+")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[@-Z\\-_]")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
REDACTED = "/run ••••••"
UNSENT = "unsent"                   # 승인 글을 못 올려 닫은 요청의 error 앞부분 (rerun.py 가 다시 받을 수 있게 함)
DENIED_AT = {"top": "Top 에서 거부", "web": "웹 Top 에서 거부"}  # Top 에서 거부한 요청의 error (top_run.deny). 채널 글도 이 말로 고침
GONE = "listen 이 다시 시작돼 코드가 사라짐 → 다시 받기 `/run again`"  # 이 이유로 닫힌 요청은 다시 받을 수 있음 (rerun.py)
BUTTON = "rb"                       # 승인 대화 버튼 데이터 'rb:<r|a>:<요청 ID·token>:<1회용 nonce>:<y|Y|n>' (64바이트 안)
BUTTONS_KEY = "run_buttons"            # 받은 글 기록(inbound.text)에 코드 대신 남기는 글
_ODD = re.compile(r"[^\x20-\x7e]")  # 아스키 글자 밖 (보이지 않는 문자 검사 후보)
_HIDDEN = ("Cc", "Cf", "Zl", "Zp", "Co", "Cs", "Cn")  # 제어·서식(방향 바꿈·폭 없는 문자)·줄 구분·사용자 영역·미할당 문자
# 범주로는 글자·결합 문자지만 화면에 안 보이거나 빈칸처럼 보이는 것 (채움 문자·이체 선택자·점자 빈칸·띄어쓰기 변형)
_BLANKISH = re.compile("[\u00a0\u034f\u115f\u1160\u1680\u17b4\u17b5\u180b-\u180f\u2000-\u200a\u202f\u205f"
                       "\u2800\u3000\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]")
# 출력 끝부분에서 가리는 흔한 비밀값 모양 (전부는 못 가림 → 규격: 출력은 가려지지 않는다고 볼 것)
SECRET = "[비밀값 가림]"
_CUT_KEYS = [  # 끝부분만 남은 출력에는 키의 시작이나 끝이 잘려 있을 수 있음 → 짝이 없어도 가림
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S), SECRET),
    (re.compile(r"\A.*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.S), SECRET),  # 시작 줄이 잘린 키의 나머지
]
_SHAPES = [
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), SECRET),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{2,}\.[A-Za-z0-9_-]*"), SECRET),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 " + SECRET),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,})"), SECRET),
    (re.compile(r"(?i)\b([A-Z0-9_.-]*(?:secret|token|passw(?:or)?d|api[_-]?key|access[_-]?key|private[_-]?key|credential)"
                r"[A-Z0-9_.-]*)(\s*[=:]\s*)(\"[^\"\n]*\"|'[^'\n]*'|[^\s\[]\S*)"), r"\1\2" + SECRET),
]


@dataclass
class Config:
    channel: str
    chat: str               # 승인 전용 대화 (채널 안의 대화 ID)
    dirs: list[Path]
    users: set[str]
    ttl: float
    timeout: float


@dataclass
class Pin:
    """알림을 올릴 때 listen 이 메모리에 고정한 실행 내용. 사용자가 본 것과 실행되는 것이 같게 함."""
    id: str
    code: str = field(repr=False)
    path: str
    sha256: str
    content: bytes = field(repr=False)
    snapshot: Path
    channel: str
    thread_ref: str
    expires_at: float
    requester: str
    summary: str
    external_id: str | None = None
    tell_output: bool = True            # 등록한 세션에 출력 끝부분도 알릴지 (--no-output 이면 결과만)
    nonce: str | None = field(default=None, repr=False)  # 버튼의 1회용 값 (메모리에만, 2단계 확인 때 바뀜)
    armed: bool = False                 # 위험도 높음: [✅ 실행] 을 한 번 눌러 [⚠️ 정말 실행] 을 기다리는 중
    level: str = "낮음"                 # runsummary 위험도
    post: str = field(default="", repr=False)  # 코드 글 본문 (2단계 확인 때 버튼만 바꿔 다시 씀)
    shown: str = field(default="", repr=False)  # 지금 코드 글에 단 버튼 (markup_of). 누를 때 채널이 알려 준 버튼과 같아야 함

    expiry_warned: bool = False
    confirmed: bool = True              # 사용자임을 확인한 승인 (채널·인증). Top 버튼은 False: '사용자가 승인' 이라고 적지 않음
    posts: list[str] = field(default_factory=list)  # 내용을 올린 글들 (코드 글은 external_id)
    first: tuple[str, str] | None = field(default=None, repr=False)  # 확인 단계로 넘어가기 전의 (nonce, 버튼 모양)
    env: runprofile.Pins | None = field(default=None, repr=False)  # M7: 알릴 때 고정한 실행기·도우미·표준 라이브러리


@dataclass
class Hit:
    """채널 입력을 여기서 처리했다는 뜻 (우편함·dispatcher 로 안 넘김). claim 이 있으면 그 실행을 시작함."""
    reply: str | None
    claim: Pin | None = None
    callback: str | None = None         # 버튼 누른 사람에게 보일 짧은 글
    edit: str | None = None             # 누른 버튼 글을 이 본문으로 바꿈 (buttons 가 없으면 버튼을 내림)
    buttons: list = field(default_factory=list)


@dataclass
class _Slot:
    id: str
    reserved: float                     # time.monotonic()
    started: bool = False
    proc: "subprocess.Popen | _Adopted | None" = None
    stopped: bool = False
    told: bool = True                  # 이어받았다고 알렸는지 (DB 가 잠겨 실패하면 다음 회차에)
    late_at: float | None = None       # 이어받은 실행이 제한 시간을 넘겨 처음 멈추게 한 때 (time.monotonic())


OLD_CODE_TRIES = 3                      # listen 이 다시 뜬 뒤 옛 코드일 수 있는 입력을 실패로 세지 않는 횟수 (runask.RESTART_GRACE_TRIES 와 같음)
_old_code_left = OLD_CODE_TRIES
BOOT = uuid.uuid4().hex                 # 이 프로세스 (listen 이 다시 뜨면 바뀜 → 옛 코드는 무효)
_lock = threading.RLock()
_pins: dict[str, Pin] = {}
_claimed: set[str] = set()              # 이 프로세스가 코드를 받아 실행으로 넘긴 요청 (다시 알리지 않음)
_retired: list[Pin] = []                # 채널에서 닫은 요청: 다음 관리 회차에 코드 글을 '무효' 로 고침
_fails: list[float] = []
_slot: _Slot | None = None
_swept = False
_recalled = False
_unsent: list[tuple[float, str, str, str, str | None]] = []  # 못 보낸 결과 글 (시각, 요청 ID, 대화, 글, 답할 글). 다음 관리 회차들이 다시 보냄
_unedited: list[list] = []  # 못 고친 글 [대화, 글, 새 본문, 그만둘 때, 다음 시도] (뒤 둘은 time.monotonic()): 끝난 요청의 버튼·코드가 살아 있는 것처럼 남지 않게
_retry_at: dict[str, float] = {}         # 승인 요청을 못 올린 요청 → 다시 해 볼 시각
_warned: dict[str, tuple[str, str]] = {}  # 요청 ID → (대화, 만료 임박 글). 요청이 닫히면 고침
_notes: dict[str, tuple[str, str]] = {}  # 요청 ID → (대화, AI 참고 설명 글). 요청이 닫히면 지움
_shown: str | None = None               # 마지막으로 승인 요청 글에 보여 준 설정 (바뀌면·listen 이 다시 뜨면 다시 보여 줌)


def reset() -> None:
    """메모리 상태를 비움 (listen 을 새로 띄운 것과 같음). 테스트용."""
    global BOOT, _old_code_left, _slot, _swept, _shown, _recalled
    with _lock:
        BOOT = uuid.uuid4().hex
        _old_code_left = OLD_CODE_TRIES
        _pins.clear()
        _notes.clear()
        _warned.clear()
        _unsent.clear()
        _unedited.clear()
        _retry_at.clear()
        _claimed.clear()
        _retired.clear()
        _fails.clear()
        _slot, _swept, _shown, _recalled = None, False, None, False
    from stoner import batch, explain, oprequest, rerun, runask, top_approve
    rerun.reset()
    top_approve.reset()
    runask.reset()
    explain.reset()
    batch.reset()
    oprequest.reset()


def _log(msg: str) -> None:
    from stoner import ingress
    ingress._log(msg)


# ---------- 설정 ----------

def _num(conn, key: str, default: float, low: float, high: float) -> float:
    try:
        return min(max(float(store.get_setting(conn, key, "") or default), low), high)
    except ValueError:
        return default


def env_override() -> str | None:
    """이 프로세스의 채널 주소·토큰·통신 경로를 바꾸는 환경변수가 있으면 그 이름."""
    return next((name for name in ENV_BLOCK if os.environ.get(name)), None)


def load(conn: sqlite3.Connection, channel: str | None = None,
         approved=None) -> tuple[Config | None, str | None]:
    """(쓸 수 있는 설정, None) 또는 (None, 못 쓰는 이유). 켜기·대화·폴더·승인 사용자는 승인 기록이 있는 값이어야 함.
    channel 을 주면 listen 프로세스의 판정: 그 채널이 맞는지와 환경변수(env_override)·TLS 신뢰 파일도 봄.
    channel 없이는 설정·폴더만 보는 판정 (네트워크 없음). config get 은 approved=store.command_approved_view 로
    같은 판정을 쓰기 없이 씀 (#176 2차 리뷰 ①: 표시와 실행이 어긋나지 않게). 기본은 store.command_approved."""
    approved = approved or store.command_approved
    if store.get_setting(conn, ENABLED, "").strip().lower() not in ("on", "1", "true", "yes"):
        return None, t("꺼져 있음")
    if channel and (name := env_override()):
        return None, t("환경변수 {name} 로 채널 주소·토큰·통신 경로가 바뀌어 있음", name=name)
    if channel == "telegram":  # 채널 통신이 사용자가 바꿀 수 있는 CA 묶음을 믿으면 가로챈 서버가 '사용자 입력' 을 만들 수 있음
        from stoner.channels.telegram import bot
        if not bot.system_ca():
            return None, t("TLS 신뢰 파일(CA 묶음)을 root 만 바꿀 수 있는 곳에서 찾지 못함")
    for key in APPROVED:
        value = store.get_setting(conn, key, "")
        if not value.strip():
            return None, t("{key} 설정 없음", key=key)
        if not approved(conn, key, value):
            return None, t("{key} 가 터미널에서 승인한 값과 다름 (터미널에서 stoner config approve {key})", key=key)
    ch, _, chat = store.get_setting(conn, CHAT, "").strip().partition(":")
    if ch not in SUPPORTED or not chat.strip():
        return None, t("run_chat 형식: telegram:<대화 ID>")
    if channel and ch != channel:
        return None, t("run_chat 채널({ch})이 listen 채널({channel})과 다름", ch=ch, channel=channel)
    if chat == store.get_setting(conn, f"{ch}_chat", "").split(":", 1)[0]:
        return None, t("run_chat 이 dispatcher 와 쓰는 기본 대화와 같음 → 실행 승인 전용 대화를 따로 지정")
    dirs = [Path(d.strip()).expanduser().resolve() for d in store.get_setting(conn, DIRS, "").split(":") if d.strip()]
    dirs = [d for d in dirs if d.is_dir()]
    if not dirs:
        return None, t("run_dirs 에 있는 폴더가 없음")
    users = {u.strip() for u in store.get_setting(conn, USERS, "").replace(" ", ",").split(",") if u.strip()}
    return Config(ch, chat.strip(), dirs, users, _num(conn, TTL_KEY, TTL, TTL_MIN, TTL_MAX),
                  _num(conn, TIMEOUT_KEY, TIMEOUT, TIMEOUT_MIN, TIMEOUT_MAX)), None


def runs_dir() -> Path:
    return store.db_path().parent / "runs"


def _new_file(folder: Path, name: str) -> tuple[int, Path]:
    """데이터 폴더 안에 사용자 전용 새 파일을 열어 (fd, 경로). 이름 앞에 무작위 값을 붙이고 이미 있으면(링크·FIFO 포함) 실패
    → 미리 만들어 둔 것에 쓰지 않음. 여기 쓴 것은 기록용이고 listen 이 경로로 다시 읽지 않음."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = os.lstat(folder)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise OSError(f"not a private folder: {folder}")
    if stat.S_IMODE(st.st_mode) != 0o700:  # mkdir 의 mode 는 umask 를 따름 (좁은 umask 면 0600 → 안에 못 만듦)
        os.chmod(folder, 0o700)
    path = folder / f"{secrets.token_hex(4)}-{name}"
    return os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), path


# ---------- 파일 확인 ----------

def hidden_char(text: str, allow: str = "") -> tuple[int, str] | None:
    """보이지 않거나 화면 표시를 바꾸는 첫 문자 (위치, 문자): 제어 문자(ESC·CR·백스페이스 등), 방향 바꿈·폭 없는 문자,
    줄·문단 구분 문자, 미할당·사용자 영역 문자, 빈칸처럼 보이는 채움·이체 선택자·띄어쓰기 변형. 없으면 None.
    allow: 봐줄 문자 (내용의 줄바꿈·탭). 이 파이썬의 유니코드 표에 없는 새 글자(최신 이모지 등)는 Cn 이라 걸리고,
    NBSP(U+00A0) 같은 띄어쓰기 변형도 걸림 — 붙여 넣은 명령에 섞이면 원격 허용·전문 표시가 거부됨 (의도된 동작)."""
    for m in _ODD.finditer(text):
        c = m.group(0)
        if c not in allow and (unicodedata.category(c) in _HIDDEN or _BLANKISH.match(c)):
            return m.start(), c
    return None


def interpreter(data: bytes) -> list[str]:
    """첫 줄 `#!` → 실행기와 인자 (macOS 처럼 빈칸으로 나눔). 실행기는 절대 경로의 실행 파일. 아니면 ValueError.
    `#!/usr/bin/env <이름>` 은 RUN_PATH 에서 찾을 수 있어야 함."""
    first = data.split(b"\n", 1)[0]
    args = first[2:].decode("utf-8", "replace").split() if first.startswith(b"#!") else []
    if not args:
        raise ValueError(t("첫 줄이 #! 로 시작해야 함 (무엇으로 실행할지)"))
    if not args[0].startswith("/") or not os.path.isfile(args[0]) or not os.access(args[0], os.X_OK):
        raise ValueError(t("#! 의 실행기가 절대 경로의 실행 파일이 아님: {exe}", exe=_plain(args[0])))
    if Path(args[0]).name == "env" and len(args) > 1 and not args[1].startswith("-") and "=" not in args[1]:
        import shutil
        if not shutil.which(args[1], path=RUN_PATH):
            raise ValueError(t("#! 의 env 가 {name} 을 찾을 수 없음 (실행 PATH: {path}) → 절대 경로로 적을 것",
                               name=_plain(args[1]), path=RUN_PATH))
    return args


def runner(args: list[str]) -> tuple[str, bool]:
    """(실제로 실행될 실행기 경로, root 가 아닌 사용자가 바꿀 수 있는지). 알림에 보여 줌."""
    exe = args[0]
    if Path(exe).name == "env" and len(args) > 1 and not args[1].startswith("-") and "=" not in args[1]:
        import shutil
        exe = shutil.which(args[1], path=RUN_PATH) or args[1]
    try:
        st = os.stat(exe)
        loose = st.st_uid != 0 or bool(st.st_mode & 0o022)
    except OSError:
        loose = True
    return exe, loose


def inspect(cfg: Config, path: str) -> tuple[Path, bytes, str]:
    """등록·실행할 수 있는 파일이면 (실제 경로, 내용, sha256). 아니면 ValueError(이유).
    심볼릭 링크를 따라간 실제 경로로 허용 폴더를 확인하고, 그 뒤 마지막 요소가 링크로 바뀌었으면 열지 않음.
    경로와 내용에 보이지 않는 문자가 있으면 거부 (알림 글에 보이는 것과 실제가 달라짐)."""
    try:
        p = Path(path).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise ValueError(t("파일 없음: {path}", path=_clean(path, 300))) from None
    if bad := hidden_char(str(p)):
        raise ValueError(t("경로에 보이지 않는 문자(U+{code})가 있음: {path}", code=f"{ord(bad[1]):04X}", path=_clean(str(p), 300)))
    if not any(p.is_relative_to(d) for d in cfg.dirs):
        raise ValueError(t("허용 폴더 밖 ({dirs}): {path}", dirs=", ".join(map(str, cfg.dirs)), path=p))
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        raise ValueError(t("열 수 없음: {path} ({err})", path=p, err=e.strerror or e)) from None
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):  # 폴더·FIFO·장치
        os.close(fd)
        raise ValueError(t("일반 파일이 아님: {path}", path=p))
    with os.fdopen(fd, "rb") as f:
        if st.st_uid != os.getuid():
            raise ValueError(t("소유자가 다른 파일: {path}", path=p))
        if st.st_mode & 0o022:
            raise ValueError(t("다른 사용자가 고칠 수 있는 파일 (chmod go-w): {path}", path=p))
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(t("너무 큼 ({kb}KB > {max}KB): {path}", kb=max(st.st_size, len(data)) // 1024,
                           max=MAX_BYTES // 1024, path=p))
    try:
        text = data.decode("utf-8")
    except ValueError:
        raise ValueError(t("글자 파일(UTF-8)만: {path}", path=p)) from None
    try:
        interpreter(data)
    except ValueError as e:
        raise ValueError(f"{e}: {p}") from None
    if bad := hidden_char(text, allow="\n\t"):
        raise ValueError(t("내용 {line}번째 줄에 보이지 않는 문자(U+{code})가 있음 (줄바꿈은 LF 만): {path}",
                           line=text.count("\n", 0, bad[0]) + 1, code=f"{ord(bad[1]):04X}", path=p))
    return p, data, hashlib.sha256(data).hexdigest()


# ---------- 등록 (에이전트·CLI) ----------

def _probe(argv: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(argv, cwd="/", env={"PATH": RUN_PATH}, capture_output=True, text=True, timeout=5)
    except subprocess.TimeoutExpired as exc:
        raise ValueError(t("실행 환경 검사 시간 초과")) from exc


def preflight(data: bytes) -> None:
    """Check literal dependencies using the minimal run environment. Never execute the submitted file."""
    import ast
    from stoner import shellscan

    exe, _ = runner(interpreter(data))
    name = Path(exe).name
    source = data.decode("utf-8")
    if name.startswith("python"):
        # Probe only the system interpreter or use the version of this process.
        # A user-supplied executable may perform arbitrary work even for --version.
        if Path(exe).resolve() == Path(sys.executable).resolve():
            version = sys.version_info[:2]
        elif exe == "/usr/bin/python3":
            result = _probe([exe, "-I", "-S", "--version"])
            match = re.fullmatch(r"Python (3)\.(\d+)\.\d+.*", result.stdout.strip())
            if not match:
                raise ValueError(t("시스템 Python 버전을 확인할 수 없음"))
            version = tuple(map(int, match.groups()))
        else:
            return
        try:
            ast.parse(source, feature_version=min(version, sys.version_info[:2]))
        except SyntaxError as exc:
            raise ValueError(t("Python {version} 구문 오류 (줄 {line})",
                               version=".".join(map(str, version)), line=exc.lineno)) from None
        return
    if name not in ("sh", "bash", "zsh", "dash"):
        return
    try:
        commands, _ = shellscan.lex(source)
    except shellscan.Unparsed:
        return
    names = set()
    piped = pipefail = False
    # A script can define functions, source another file or set its own PATH.
    # Only reject missing external names while command lookup is known statically.
    known_path = not re.search(r"(?:\bPATH=|\bfunction\s|\w+\s*\(\s*\)|^\s*(?:source|\.)\s)", source, re.M)
    for command in commands:
        words = [w.value for w in command.words if isinstance(w, shellscan.Word)]
        if not words:
            continue
        first = words[0]
        if first == "set" and "pipefail" in words:
            pipefail = "+o" not in words
        if pipefail and piped and Path(first).name == "head":
            raise ValueError(t("pipefail 과 head 파이프라인은 SIGPIPE 로 실패할 수 있음"))
        piped = command.sep == "|"
        if first not in ("echo", "printf") and any(w.startswith("/dev/fd/") for w in words):
            raise ValueError(t("고정 /dev/fd 경로는 실행 환경에서 달라질 수 있음"))
        if known_path and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.+-]*", first):
            names.add(first)
    # Query the OS-provided shell, with a fixed program and names supplied only as positional args.
    shell = "/bin/" + name
    if names and os.path.isfile(shell):
        query = 'for name do command -v "$name" >/dev/null || printf "%s\\n" "$name"; done'
        result = _probe([shell, "-c", query, "preflight", *sorted(names)])
        if result.stdout.strip():
            raise ValueError(t("실행 PATH에서 찾을 수 없는 명령: {names}", names=", ".join(result.stdout.splitlines())))


def _clean(text: str, limit: int = SUMMARY_MAX) -> str:
    """에이전트가 쓴 글을 한 줄로: 줄바꿈·제어 문자·보이지 않는 문자·서식 문자(`·*)를 없애 stoner 가 쓴 줄처럼 보이지 않게 함."""
    text = "".join(" " if unicodedata.category(c) in _HIDDEN else c for c in text)
    text = " ".join(text.replace("`", "'").replace("*", "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _rows(conn: sqlite3.Connection, where: str, args=()) -> list[dict]:
    names = [c.strip() for c in COLUMNS.split(",")]
    return [dict(zip(names, r)) for r in conn.execute(f"SELECT {COLUMNS} FROM user_run WHERE {where}", args)]


def _event(conn: sqlite3.Connection, now: float, run_id: str, what: str, source: str = "listen", **payload) -> None:
    """실행 기록 한 줄 (event_log): 접수·알림·승인·닫힘·결과. 코드는 넣지 않음. 커밋은 부른 쪽."""
    conn.execute("INSERT INTO event_log (ts, work_unit_id, kind, summary, payload, source) VALUES (?, NULL, 'user_run', ?, ?, ?)",
                 (now, f"run #{run_id} {what}", json.dumps({"id": run_id, **payload}, ensure_ascii=False), source))
    # M2a dual-write: every state change writes this record, so the approval read model follows here (display only)
    from stoner import approval
    approval.follow(conn, approval.RUN, [run_id], now)


def request(conn: sqlite3.Connection, path: str, summary: str, requester: str, now: float,
            ttl: float | None = None, tell_output: bool = True, profile: str | None = None) -> str:
    """실행 요청을 접수함 (실행하지 않음). 요청 ID. 안 되면 ValueError(이유).
    requester 는 부른 쪽이 스스로 적는 값이라 확인할 수 없음 (알림에도 그렇게 표시).
    tell_output: False 면 등록한 세션에는 결과(종료 코드)만 알리고 출력은 보내지 않음.
    profile: M7 실행 프로필 이름. 그 마지막 개정으로 실행기·도우미·표준 라이브러리를 고정함 (runprofile.pin)."""
    cfg, why = load(conn)
    if not cfg:
        raise ValueError(t("원격 실행을 쓸 수 없음: {why}. 사용자가 터미널에서 설정해야 함 (docs/spec/user-run-v1.md)", why=why))
    from stoner import mailbox
    if mailbox._guarded_send(conn, requester, now):  # 다른 사람(Slack relay)의 요청을 받은 세션과 그 뒤를 이은 세션
        raise ValueError(t("다른 사람의 요청을 처리 중인 세션은 실행을 등록할 수 없음"))
    # 그런 세션이 열려 있는 동안은 누구 이름으로도 등록 못 함: 등록자(--from)는 스스로 적는 값이라 그 세션이 다른 세션 ID·user 를
    # 적으면 구별할 수 없음 (재리뷰 2026-11-27 C)
    if conn.execute("SELECT 1 FROM session_guard g JOIN agent_session s ON s.session_id = g.session_id "
                    "WHERE s.ended_at IS NULL LIMIT 1").fetchone():
        raise ValueError(t("다른 사람의 요청을 처리 중인 세션이 열려 있는 동안은 실행을 등록할 수 없음 (그 세션이 끝난 뒤 다시 등록)"))
    summary = _clean(summary)
    if not summary:
        raise ValueError(t("--summary 필요: 무엇을 왜 실행하는지 한 줄"))
    prof = pins = None
    if profile is not None:
        prof = runprofile.get(conn, profile)
        if prof is None:
            raise ValueError(t("실행 프로필 {name} 없음 (터미널에서 stoner run profile save)", name=_clean(profile, 60)))
    p, data, sha = inspect(cfg, path)
    if prof is not None:
        pins = runprofile.pin(prof, data)
    else:
        preflight(data)
    marks = ",".join("?" * len(OPEN))
    same = conn.execute(f"SELECT id FROM user_run WHERE path = ? AND sha256 = ? AND state IN ({marks}) AND expires_at > ? "
                        "AND run_env IS ? AND run_env_revision IS ?",
                        (str(p), sha, *OPEN, now, prof.name if prof else None, prof.revision if prof else None)).fetchone()
    if same:  # 같은 내용의 열린 요청 → 알림을 또 올리지 않음
        return same[0]
    n = conn.execute(f"SELECT COUNT(*) FROM user_run WHERE state IN ({marks}) AND expires_at > ?", (*OPEN, now)).fetchone()[0]
    if n >= MAX_PENDING:
        raise ValueError(t("열린 실행 요청이 이미 {n}건 (최대 {max}) → 먼저 처리되거나 취소돼야 함", n=n, max=MAX_PENDING))
    life = min(max(ttl or cfg.ttl, TTL_MIN), cfg.ttl)
    while True:
        run_id = secrets.token_hex(3)
        if not conn.execute("SELECT 1 FROM user_run WHERE id = ?", (run_id,)).fetchone():
            break
    conn.execute("INSERT INTO user_run (id, path, sha256, size, summary, requester, state, created_at, expires_at, tell_output, "
                 "run_env, run_env_revision, run_env_digest, run_env_pins) VALUES (?, ?, ?, ?, ?, ?, 'requested', ?, ?, ?, ?, ?, ?, ?)",
                 (run_id, str(p), sha, len(data), summary, requester, now, now + life, int(tell_output),
                  prof.name if prof else None, prof.revision if prof else None, prof.digest if prof else None,
                  pins.to_json() if pins else None))
    _event(conn, now, run_id, "requested", source="cli", path=str(p), sha256=sha, requester=requester,
           **({"run_env": prof.name, "run_env_revision": prof.revision} if prof else {}))
    return run_id


def cancel(conn: sqlite3.Connection, run_id: str, now: float, why: str | None = None, tell: bool = False,
           source: str = "listen", refused: bool = False, told: str | None = None, wake: bool = True, **audit) -> bool:
    """열린 요청을 닫음 (누구나: 줄이는 쪽이라 안전). 커밋은 부른 쪽.
    listen 안에서 부르면 그 코드를 바로 버리고, 다른 프로세스(CLI)에서 부르면 listen 이 다음 회차에 버림.
    tell: 등록한 세션에 알림. refused: 사용자가 이 요청을 거부·취소함 (아니면 사용자 뜻이 아님을 적음). told: 알릴 글을 직접 정함.
    audit: 기록(event_log)에 더할 값."""
    run_id = run_id.lstrip("#")
    why = why or t("세션·CLI 에서 취소")
    marks = ",".join("?" * len(OPEN))
    done = conn.execute(f"UPDATE user_run SET state = 'canceled', finished_at = ?, error = ? WHERE id = ? AND state IN ({marks})",
                        (now, why, run_id, *OPEN)).rowcount == 1
    with _lock:
        pin = _pins.pop(run_id, None)
        if pin:
            _retired.append(pin)
    if done:
        _event(conn, now, run_id, "canceled", source=source, why=why, **audit)
    if done and tell:
        row = conn.execute("SELECT requester FROM user_run WHERE id = ?", (run_id,)).fetchone()
        told = told or (t("사용자가 거부·취소함: {why} → 같은 스크립트를 다시 등록하지 말고, 다른 방법을 찾거나 사용자에게 물을 것", why=why)
                        if refused else t("실행 안 됨 — 취소: {why} (이 요청을 거부한 것은 아님) → 다시 등록하기 전에 사용자에게 물을 것", why=why))
        _tell(conn, row[0], run_id, told, now, wake=wake)  # 깨움: 결과를 기다리며 쉬는 세션이 멈춰 있지 않게
    return done


# ---------- 알림 (listen 관리 흐름) ----------

def _dur(sec: float) -> str:
    return t("{n}분", n=int(sec // 60)) if sec >= 120 else t("{n}초", n=int(sec))


def _span(sec: float) -> str:
    """2시간 · 1시간 30분 · 45분 · 50초"""
    minutes = int(sec // 60 + (sec % 60 > 59))
    if minutes < 60:
        return _dur(sec if minutes < 2 else minutes * 60)
    hours = t("{n}시간", n=minutes // 60)
    return f"{hours} {t('{n}분', n=minutes % 60)}" if minutes % 60 else hours


def _size(n: int) -> str:
    return f"{n / 1024:.1f}KB" if n >= 1024 else f"{n}B"


def _plain(text: str) -> str:
    return text.replace("`", "'")


def copyable(command: str) -> str:
    """명령 한 줄만 담은 코드 블록. Telegram 은 <pre> 에 복사 버튼을 달고, 눌러도 명령만 복사됨 (Slack 도 블록 하나).
    코드·ID 처럼 숫자·영문만 넣음 — 보내지는 않으므로 직접 입력 검증은 그대로."""
    return "```\n" + command + "\n```"


def _fence(body: str) -> str:
    return "```\n" + body.replace("```", "`​``") + "\n```"


def _clock(ts: float) -> str:
    return time.strftime("%H:%M", time.localtime(ts))


def _parts(text: str, limit: int = PART) -> list[str]:
    """줄 경계에서 limit 글자 안팎으로 나눔 (한 줄이 더 길면 그 줄을 자름)."""
    parts, cur = [], ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) > limit:
            parts.append(cur)
            cur = ""
        cur += line
    if cur:
        parts.append(cur)
    return [p.rstrip("\n") for p in parts]


def _settings_shown(cfg: Config) -> str:
    return "|".join([cfg.channel, cfg.chat, ":".join(map(str, cfg.dirs)), ",".join(sorted(cfg.users))])


def summarize(content: bytes) -> "runsummary.Summary":
    """스크립트 내용의 규칙 요약. #! 실행기가 셸이 아니면 셸 낱말로만 본다고 적고 최소 '중간'."""
    exe, _ = runner(interpreter(content))
    name = Path(exe.split()[0]).name if exe else ""
    shell = re.fullmatch(r"(ba|z|da|k|c|tc)?sh", name) is not None
    return runsummary.analyze(content.decode("utf-8", "replace"), not_shell=None if shell else (name or "?"))


def buttons_on(conn: sqlite3.Connection) -> bool:
    return store.get_setting(conn, BUTTONS_KEY, "on").strip().lower() != "off"


def new_nonce() -> str:
    return secrets.token_urlsafe(9)


def approve_buttons(kind: str, ref: str, nonce: str, armed: bool = False) -> list[list[tuple[str, str]]]:
    """승인 대화 코드 글의 버튼. armed: 위험도 높음 2단계 ([⚠️ 정말 실행])."""
    base = f"{BUTTON}:{kind}:{ref}:{nonce}"
    if armed:
        return [[(t("⚠️ 정말 실행"), f"{base}:Y"), (t("❌ 거부"), f"{base}:n")]]
    return [[(t("✅ 실행"), f"{base}:y"), (t("❌ 거부"), f"{base}:n")]]


def markup_of(buttons: list | None) -> str:
    """버튼 줄 → 비교용 글 (Telegram parse_callback 의 Inbound.markup 과 같은 모양)."""
    return json.dumps([[[label, data] for label, data in row] for row in buttons or []], ensure_ascii=False)


def markup_ok(m: Inbound, shown: str, data: str) -> bool:
    """누른 글에 지금 붙은 버튼이 stoner 가 단 것과 같고, 누른 데이터가 그 안에 있는지.
    봇 토큰이 새면 글은 그대로 두고 버튼만 바꿔칠 수 있음 ([❌ 거부] 이름에 허용 데이터) → 다르면 받지 않음."""
    if not m.markup or not shown or not hmac.compare_digest(m.markup.encode(), shown.encode()):
        return False
    try:
        rows = json.loads(shown)
    except ValueError:
        return False
    return any(len(b) == 2 and b[1] == data for row in rows for b in row)


def post_code(ch, thread_ref: str, text: str, buttons: list | None) -> str | None:
    """코드 글을 올림 (버튼을 달 수 있으면 달고)."""
    send = getattr(ch, "send_buttons", None)
    if buttons and send:
        return send(thread_ref, text, buttons)
    return ch.reply(thread_ref, text, None)


def armed_text(post: str) -> str:
    return post + "\n\n" + t("⚠️ 위험도 높음 — 원문·요약을 다시 확인한 뒤 [⚠️ 정말 실행]")


def compose(conn: sqlite3.Connection, pin: Pin, cfg: Config, show_settings: bool = False,
            buttons: bool = False, origin: "list[str] | tuple" = ()) -> tuple[list[str], str]:
    """(내용 글들, 코드 글). 코드는 마지막 글 하나에만 둠 (닫힐 때 그 글을 고침).
    show_settings: 지금 허용 폴더·승인 사용자도 보여 줌 (설정이 바뀌었거나 listen 이 다시 뜬 뒤 첫 요청 — 몰래 넓힌 것을 알게)."""
    from stoner import ingress
    text = pin.content.decode("utf-8", "replace")
    lines = text.splitlines()
    exe, loose = runner(interpreter(pin.content))
    head = [t("🔐 실행 승인 요청 #{id}", id=pin.id), *origin,
            t("파일: `{path}`", path=_plain(pin.path)),
            t("크기 {size} · {n}줄 · sha256 `{sha}`", size=_size(len(pin.content)), n=len(lines), sha=pin.sha256[:16]),
            t("등록한 쪽 (스스로 적은 값, 확인 안 됨): {who}", who=_clean(ingress._sender_label(conn, pin.requester), 60)),
            t("에이전트 주장 (확인 안 됨): {summary}", summary=pin.summary)]
    head += runsummary.lines(summarize(pin.content))
    if pin.env is not None:
        head += _profile_lines(pin, cfg)
    else:
        head.append(t("실행: `{exe}` · 작업 폴더 `{cwd}` · PATH `{path}` · 제한 시간 {limit}", exe=_plain(exe),
                      cwd=_plain(str(Path(pin.path).parent)), path=RUN_PATH, limit=_dur(cfg.timeout)))
    if loose and pin.env is None:
        head.append(t("⚠️ 실행기 `{exe}` 는 root 소유가 아니라서 바뀔 수 있음", exe=_plain(exe)))
    if show_settings:
        head.append(t("⚙️ 지금 설정 (바뀌었거나 listen 이 다시 뜬 뒤 첫 요청이라 보여 줌) — 허용 폴더: {dirs} · 승인 사용자: {users}",
                      dirs=_plain(", ".join(map(str, cfg.dirs))), users=", ".join(sorted(cfg.users))))
    if len(text) <= INLINE_MAX:
        parts = _parts(text) or [""]
        bodies = [t("내용 (전체 {n}줄):", n=len(lines)) + "\n" + _fence(parts[0])]
        bodies += [t("내용 (이어서 {i}/{n}):", i=i, n=len(parts)) + "\n" + _fence(p) for i, p in enumerate(parts[1:], 2)]
    else:
        shown = lines[:PREVIEW_LINES]
        bodies = [t("내용 앞부분 ({shown}/{n}줄) — 전체는 첨부 파일로 확인:", shown=len(shown), n=len(lines)) + "\n"
                  + _fence("\n".join(shown)[:PART])]
    first = "\n".join([*head, "", bodies[0]])
    # 머리와 첫 토막이 한 글에 안 들어가면 (경로가 아주 긴 경우 등) 머리만 먼저
    posts = [first, *bodies[1:]] if len(first) <= POST_MAX else ["\n".join(head)[:POST_MAX], *bodies]
    ask = (t("#{id} 내용·요약을 확인한 뒤 [✅ 실행] 을 누르거나 아래 명령을 복사해 이 대화에 입력:", id=pin.id) if buttons
           else t("#{id} 내용을 확인한 뒤 실행하려면 아래 명령을 복사해 이 대화에 입력:", id=pin.id))
    code = "\n".join([ask,
                      copyable(f"/run {pin.code}"), t("만료 {at}", at=_clock(pin.expires_at)),
                      t("취소: `/run cancel {id}`", id=pin.id)])
    return posts, code


def _new_code() -> str:
    from stoner import oprequest, runask
    with _lock:
        used = {p.code for p in _pins.values()} | runask.codes() | oprequest.codes()
    while True:
        code = f"{secrets.randbelow(10 ** 6):06d}"
        if code not in used:
            return code


def _tell(conn: sqlite3.Connection, requester: str, run_id: str, what: str, now: float, wake: bool = False) -> None:
    """등록한 세션에 알림 (세션이 아니면 안 함). 코드는 넣지 않음. 커밋은 부른 쪽."""
    if not store.session_exists(conn, requester):
        return
    from stoner import mailbox
    mailbox.send(conn, kind="event", sender="stoner", to_type="session", to_value=requester, now=now,
                 body=t("[stoner run] #{id} {what}", id=run_id, what=what), priority="wake" if wake else "normal")


def reader(conn: sqlite3.Connection, requester: str) -> str:
    """등록한 세션에 알릴 것을 받을 세션: 그 세션이 끝났으면 지금 dispatcher (없으면 그대로). 쓰기 트랜잭션 밖에서 부름."""
    if not conn.execute("SELECT 1 FROM agent_session WHERE session_id = ? AND ended_at IS NOT NULL AND continued_in IS NULL",
                        (requester,)).fetchone():
        return requester
    from stoner import remote
    return remote.live_dispatcher(conn) or requester


def waiting_post(external_id: str | None) -> bool:
    """지금 승인을 기다리는 요청의 내용·코드 글인지. DB 에서 읽은 위치의 글을 고치기 전에 봄: 다른 프로세스가 DB 를 꾸며
    사용자가 읽고 승인할 내용을 바꾸지 못하게. 요청은 닫은 뒤에 고치므로 자기 글이라는 예외는 두지 않음 (ID 도 DB 값)."""
    from stoner import oprequest, runask
    with _lock:
        waiting = [*_pins.values(), *runask._asks.values(), *oprequest._pins.values()]
        return any(external_id == p.external_id or external_id in getattr(p, "posts", ()) for p in waiting)


def _retire(ch, thread_ref: str | None, external_id: str | None, run_id: str, why: str, log) -> None:
    """코드가 적힌 글을 '무효' 로 바꿈 (못 바꾸는 채널이면 그대로 둠 — 코드는 이미 메모리에서 지워짐)."""
    edit = getattr(ch, "edit_message", None)
    with _lock:
        note = _notes.pop(run_id, None)
    if edit and note:
        try:
            edit(note[0], note[1], t("🧹 AI 참고 설명 지움 (요청 닫힘)"))
        except ChannelError as e:
            log(f"run #{run_id} ai note: {e}")
    if not (edit and thread_ref and external_id):
        return
    # external_id 와 ID 는 DB 값: 꾸민 행으로 지금 승인 대기 중인 다른 요청의 내용·코드 글을 덮지 못하게
    if waiting_post(external_id) or not re.fullmatch(r"[0-9a-z]{1,16}", run_id):
        log(f"run {_clean(run_id, 20)}: 다른 요청의 글이거나 잘못된 ID → 고치지 않음")
        return
    _edit_or_keep(ch, thread_ref, external_id, t("#{id} 코드 무효: {why}", id=run_id, why=why), run_id, log)


def _close(conn: sqlite3.Connection, ch, row: dict, state: str, why: str, told: str, now: float, log,
           wake: bool = False, post: str | None = None, repost: bool = False) -> bool:
    """열린 요청을 닫음: 상태·기록·코드 버림·코드 글 고침·등록한 세션에 알림. post: 코드 글에 남길 말 (없으면 why). repost: 새 ID 로 다시 올릴 계획도 적음."""
    marks = ",".join("?" * len(OPEN))
    with conn:
        n = conn.execute(f"UPDATE user_run SET state = ?, finished_at = ?, error = ? WHERE id = ? AND state IN ({marks})",
                         (state, now, why, row["id"], *OPEN)).rowcount
        if n == 1:
            _event(conn, now, row["id"], state, why=why)
            _tell(conn, row["requester"], row["id"], told, now, wake)
            if repost:
                from stoner import rerun
                rerun.plan(conn, row["id"], now)
    with _lock:
        pin = _pins.pop(row["id"], None)
    if n != 1:
        return False
    _retire(ch, row["thread_ref"], pin.external_id if pin else row["external_id"], row["id"], post or why, log)
    log(f"run #{row['id']} → {state}: {why}")
    return True


def crowd(ch, thread_ref: str) -> str | None:
    """승인 전용 대화에 봇과 사용자만 있으면 None, 아니면 이유 (내용·코드·출력을 다른 사람이 보게 됨).
    인원을 알 수 없는 채널도 이유. 채널 호출이 실패하면 ChannelError."""
    count = getattr(ch, "member_count", None)
    if count is None:
        return t("이 채널은 대화 인원을 확인할 수 없음")
    n = count(thread_ref)
    return None if n == MEMBERS else t("승인 전용 대화에 {n}명이 있음 (봇과 나, {want}명이어야 함)", n=n, want=MEMBERS)


def _profile_pins(conn: sqlite3.Connection, row: dict, data: bytes) -> runprofile.Pins | None:
    """M7: 프로필로 등록한 요청이면 listen 이 고정 값을 직접 다시 만들어 등록 때 값과 비교 (승인 글·실행은 이 값만 씀).
    프로필이 없어졌거나 개정·내용이 바뀌었으면 ValueError — 프로필로 등록한 요청은 절대 기본 환경으로 실행하지 않음."""
    if row.get("run_env") is None and row.get("run_env_revision") is None and row.get("run_env_digest") is None:
        return None
    name = row.get("run_env") or "?"
    prof = runprofile.current(conn, name, row.get("run_env_revision"), row.get("run_env_digest"))
    if prof is None:
        raise ValueError(t("실행 프로필 {name} 이 등록 뒤 바뀌었거나 없음 (개정 {rev}) → 다시 등록 필요",
                           name=_clean(name, 60), rev=row.get("run_env_revision")))
    pins = runprofile.pin(prof, data)
    if not hmac.compare_digest(pins.to_json(), row.get("run_env_pins") or ""):
        raise ValueError(t("실행 프로필 {name} 의 실행기·도우미·표준 라이브러리가 등록 뒤 바뀜 → 다시 등록 필요", name=prof.name))
    return pins


def _profile_lines(pin: Pin, cfg: Config) -> list[str]:
    """M7 승인 글: 고정한 경로·해시와 경고 (같은 계정이 바꿀 수 있는 폴더, 확인과 실행 사이의 남은 위험)."""
    env = pin.env
    prof = env.profile
    lines = [t("실행 프로필 `{name}` 개정 {rev} · digest `{digest}`", name=prof.name, rev=prof.revision, digest=prof.digest[:16]),
             t("실행: `{python} -I -S -B` (sha256 `{sha}`) · 작업 폴더 `{cwd}` · PATH `{path}:<0700 임시 폴더>` · 제한 시간 {limit}",
               python=_plain(prof.python), sha=env.python_sha[:16], cwd=_plain(str(Path(pin.path).parent)), path=RUN_PATH,
               limit=_dur(cfg.timeout)),
             t("Python 설치 `{prefix}` (site-packages 제외) · 파일 {n}개 · manifest `{sha}`", prefix=_plain(env.prefix),
               n=len(env.manifest), sha=env.manifest_sha[:16])]
    lines += [t("도우미 `{name}` ← `{path}` · sha256 `{sha}`", name=h.name, path=_plain(h.path), sha=h.sha256[:16])
              for h in env.helpers]
    if prof.locale:
        lines.append(t("언어 설정: {locale}", locale=", ".join(f"{k}={v}" for k, v in prof.locale.items())))
    for d in prof.dirs:
        if runprofile.writable(d):
            lines.append(t("⚠️ 선택한 폴더 `{dir}` 는 에이전트(같은 계정)가 바꿀 수 있음 — 실행 때 경로·해시가 다르면 거부",
                           dir=_plain(d)))
    if any(runprofile.writable(p) for p in (env.prefix, Path(env.prefix) / runprofile.STDLIB, prof.python)):
        lines.append(t("⚠️ Python 설치 `{prefix}` 를 같은 계정이 바꿀 수 있음 — 실행 직전에 manifest 로 다시 확인. "
                       "설치 밖 라이브러리(확장 모듈이 읽는 openssl 등)는 고정하지 않음", prefix=_plain(env.prefix)))
    lines.append(t("⚠️ 스크립트가 부르는 프로그램은 정적 검사로 찾은 리터럴 호출만 고정함 — 표준 라이브러리 안의 다른 경로로 숨긴 실행은 "
                   "막지 못할 수 있으니 승인 전에 스크립트를 확인"))
    lines.append(t("⚠️ 같은 계정의 다른 프로세스는 마지막 확인과 실행 사이에 파일을 바꿀 수 있음 (0700 임시 폴더는 다른 계정만 막음). "
                   "받아들일 수 없으면 프로필 없이 고정 시스템 환경으로 등록"))
    return lines


def _announce(conn: sqlite3.Connection, ch, cfg: Config, row: dict, now: float, log) -> None:
    """파일을 다시 읽어 등록한 해시와 맞으면 내용을 메모리에 고정하고, 승인 전용 대화에 내용·코드를 올림.
    글·첨부 파일·실행은 모두 여기서 고정한 같은 바이트 (첨부는 디스크를 거치지 않고 바이트로 올림)."""
    global _shown

    def refuse(why) -> None:
        _close(conn, ch, row, "refused", str(why), t("실행 안 됨 — {why} (사용자가 거부한 것은 아님) → 원인을 고친 뒤 다시 등록", why=why), now, log, wake=True)

    def failed(e: ChannelError) -> None:
        for ext in posted:  # 코드 없이 남은 글을 승인 요청으로 읽지 않게
            try:
                if edit := getattr(ch, "edit_message", None):
                    edit(cfg.chat, ext, t("(보내다 끊김 — 아래에 다시 올림)"))
            except ChannelError:
                break
        if row["attempts"] + 1 >= ANNOUNCE_ATTEMPTS:
            _close(conn, ch, row, "refused", f"{UNSENT}: {e}",
                   t("실행 안 됨 — 승인 요청을 채널에 올리지 못함 (사용자가 거부한 것이 아니라 아직 못 봄): {err} → 사용자가 `/run again` 으로 받거나, "
                     "채널이 돌아온 뒤 다시 등록", err=e), now, log, wake=True)
        else:
            _retry_at[row["id"]] = now + ANNOUNCE_WAITS[row["attempts"]]
            with conn:
                conn.execute("UPDATE user_run SET attempts = attempts + 1 WHERE id = ?", (row["id"],))

    posted: list[str] = []
    send_file = getattr(ch, "send_document", None)
    if send_file is None:
        return refuse(t("이 채널은 파일을 내용 그대로 보낼 수 없음"))
    try:
        many = crowd(ch, cfg.chat)
    except ChannelError as e:
        return failed(e)
    if many:
        refuse(many)
        try:  # 다른 사람이 있는 대화라 경로·내용 없이 이유만
            ch.reply(cfg.chat, t("⚠️ #{id} 승인 요청을 올리지 않음: {why}", id=row["id"], why=many), None)
        except ChannelError as e:
            log(f"run #{row['id']}: {e}")
        return
    try:
        p, data, sha = inspect(cfg, row["path"])
        if str(p) != row["path"] or not hmac.compare_digest(sha, row["sha256"]):
            raise ValueError(t("등록 뒤 파일이 바뀜 (등록 sha256 {old} → 지금 {new})", old=row["sha256"][:16], new=sha[:16]))
        env = _profile_pins(conn, row, data)
    except (ValueError, OSError) as e:
        return refuse(e)
    name = re.sub(r"[^\w.-]", "_", p.name) or "script"
    try:  # 기록용 사본 (보내거나 실행할 때 다시 읽지 않음)
        fd, snapshot = _new_file(runs_dir() / row["id"], name)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    except OSError as e:
        return refuse(e)
    # 만료는 지금 설정의 유효 시간 안으로 (DB 의 만료·등록 시각을 고쳐 늘리지 못하게)
    expires = min(row["expires_at"], row["created_at"] + cfg.ttl, now + cfg.ttl)
    pin = Pin(id=row["id"], code=_new_code(), path=str(p), sha256=sha, content=data, snapshot=snapshot,
              channel=cfg.channel, thread_ref=cfg.chat, expires_at=expires, requester=row["requester"],
              summary=_clean(row["summary"]), tell_output=bool(row["tell_output"]), env=env)
    shown = _settings_shown(cfg)
    use_buttons = buttons_on(conn) and bool(getattr(ch, "send_buttons", None))
    from stoner import rerun
    posts, code = compose(conn, pin, cfg, show_settings=shown != _shown, buttons=use_buttons,
                          origin=rerun.origin_lines(conn, row, now))
    summary = summarize(data)
    pin.level, pin.post = summary.level, code
    if use_buttons:
        pin.nonce = new_nonce()
    try:
        for post in posts:
            if ext := ch.reply(pin.thread_ref, post, None):
                posted.append(ext)
        send_file(pin.thread_ref, name, data)  # 전체 내용. 못 보내면 코드를 올리지 않음
        buttons = approve_buttons("r", pin.id, pin.nonce) if pin.nonce else None
        pin.shown = markup_of(buttons) if buttons else ""
        pin.posts = posted
        pin.external_id = post_code(ch, pin.thread_ref, code, buttons)
    except ChannelError as e:
        return failed(e)
    _shown = shown
    with conn:
        n = conn.execute("UPDATE user_run SET state = 'announced', announced_at = ?, boot = ?, channel = ?, thread_ref = ?, "
                         "external_id = ? WHERE id = ? AND state = 'requested'",
                         (now, BOOT, pin.channel, pin.thread_ref, pin.external_id, row["id"])).rowcount
        if n == 1:
            _event(conn, now, pin.id, "announced", path=pin.path, sha256=pin.sha256, requester=pin.requester,
                   expires_at=pin.expires_at)
    if n != 1:  # 보내는 사이 취소됨
        _retire(ch, pin.thread_ref, pin.external_id, pin.id, _gone_why(conn, pin.id), log)
        return
    with _lock:
        _pins[pin.id] = pin
    log(f"run #{pin.id} 승인 요청 보냄: {pin.path} sha256 {pin.sha256[:16]}")
    from stoner import explain  # 승인 글 다음 별도 글 (다음 관리 회차에 아직 열려 있으면 올림)
    explain.start(conn, "r", pin.id, data.decode("utf-8", "replace"), runsummary.high(summary), what="script", log=log)


def _sweep_lost(conn: sqlite3.Connection, ch, now: float, log) -> None:
    """이전 listen 이 띄운 실행. 프로세스마다 한 번. 아직 돌고 있으면 자리를 이어받아 (다른 실행이 겹치지 않고 /run stop 이 닿게)
    끝날 때까지 지켜보고, 아니면 결과를 모르므로 다시 실행하지 않고 'lost' 로 닫고 알림.
    확인이나 기록에 실패하면 (ps 실패, DB 잠김) 끝난 것으로 치지 않고 다음 회차에 다시 봄."""
    global _swept, _slot
    if _swept:
        return
    unsure = False
    for row in _rows(conn, "state = 'running' AND (boot IS NULL OR boot != ?)", (BOOT,)):
        with _lock:
            mine = _slot if _slot is not None and _slot.id == row["id"] else None
        if mine and mine.told:
            continue
        alive = True if mine else _still_running(row)
        if alive is False:
            _lose(conn, ch, row, now, log)
        if alive is not True:
            unsure = unsure or alive is None
            continue
        with _lock:
            if _slot is not None and not mine:  # 그 사이 다른 실행이 시작됨 → 자리가 나면 이어받음
                unsure = True
                continue
            slot = _slot = mine or _Slot(row["id"], time.monotonic(), started=True, proc=_Adopted(int(row["pid"]), row["started_at"]), told=False)
        with conn:
            _tell(conn, row["requester"], row["id"],
                  t("listen 이 다시 시작됐지만 스크립트는 계속 돌고 있음 → 다시 등록하지 말고 기다릴 것. 끝나면 알려 줌"), now)
        slot.told = True
        log(f"run #{row['id']} 이어서 지켜봄 (pid {row['pid']})")
        if row["thread_ref"]:
            _post_or_keep(conn, ch, now, log, row["id"], row["thread_ref"], t(
                "🔄 #{id}: listen 이 다시 시작됨. 스크립트는 계속 돌고 있음 → 끝나면 알림. 중단: `/run stop`", id=row["id"])
                + f"\n`{_plain(_clean(Path(row['path']).name, 60))}`", None)
    _swept = not unsure


def _lose(conn: sqlite3.Connection, ch, row: dict, now: float, log, state: str = "lost") -> None:
    """이전 listen 이 띄운 실행을 닫음: 종료 코드를 모름 ('lost'), 사용자가 중단함 ('stopped'), 제한 시간 넘김 ('timeout')."""
    where = row["output_path"] or "-"
    if state != "lost":
        told = t("사용자가 중단함. 출력: {log}", log=where) if state == "stopped" else t("제한 시간을 넘어 중단됨. 출력: {log}", log=where)
        said = t("⏹ #{id} 중단함", id=row["id"]) if state == "stopped" else t("⏱ #{id} 제한 시간을 넘어 중단함", id=row["id"])
    elif row["pid"]:
        told = t("끝났지만 결과를 모름: 도는 사이 listen 이 다시 시작됨 → 다시 등록하지 말고 실제 상태를 먼저 확인할 것. 출력: {log}", log=where)
        said = t("⚠️ #{id}: 끝났지만 도는 사이 listen 이 다시 시작돼 종료 코드를 모름 → 실제로 됐는지 확인. 출력: {log}",
                 id=row["id"], log=where)
    else:  # 막 띄우는 순간 listen 이 끝나 번호가 안 남음: 도는지도 모름
        told = t("실행 결과를 모름: listen 이 다시 시작됨. 아직 돌고 있을 수 있음 → 다시 등록하지 말고 출력과 실제 상태를 먼저 확인할 것. 출력: {log}", log=where)
        said = t("⚠️ #{id}: listen 이 다시 시작돼 실행 결과를 확인하지 못함. 실행 중이었으면 계속 돌고 있을 수 있음. 출력: {log}",
                 id=row["id"], log=where)
    with conn:
        if conn.execute("UPDATE user_run SET state = ?, finished_at = ? WHERE id = ? AND state = 'running'",
                        (state, now, row["id"])).rowcount != 1:
            return
        _event(conn, now, row["id"], state)
        _tell(conn, reader(conn, row["requester"]), row["id"], told, now, wake=True)
    log(f"run #{row['id']} → {state}")
    if row["thread_ref"]:
        _post_or_keep(conn, ch, now, log, row["id"], row["thread_ref"],
                      said + f"\n`{_plain(_clean(Path(row['path']).name, 60))}`", None)  # 무엇의 결과인지


def _watch_adopted(conn: sqlite3.Connection, ch, now: float, log) -> None:
    """이어받은 실행이 끝났는지. 제한 시간은 처음 시작한 때부터 세고, 도는 사이 원격 실행을 꺼도(/run off) 그대로 적용함.
    자리는 기록한 뒤에 비움: DB 가 잠겨 실패하면 다음 회차에 다시 함."""
    global _slot
    with _lock:
        slot = _slot
    if slot is None or not isinstance(slot.proc, _Adopted):
        return
    rows = _rows(conn, "id = ?", (slot.id,))
    if slot.proc.poll() is None:
        limit = _num(conn, TIMEOUT_KEY, TIMEOUT, TIMEOUT_MIN, TIMEOUT_MAX)
        if rows and now - (rows[0]["started_at"] or now) > limit:
            slot.late_at = slot.late_at or time.monotonic()  # 정리할 틈을 주고 (SIGTERM) 그래도 안 끝나면 SIGKILL
            _kill(slot.proc, signal.SIGKILL if time.monotonic() - slot.late_at > KILL_WAIT else signal.SIGTERM)
        return
    if slot.stopped or slot.late_at:
        _kill(slot.proc, signal.SIGKILL)  # 멈추게 한 실행은 남은 자식까지
    if rows:
        _lose(conn, ch, rows[0], now, log, "stopped" if slot.stopped else "timeout" if slot.late_at else "lost")
    with _lock:
        if _slot is slot:
            _slot = None


def _sweep_unstarted(conn: sqlite3.Connection, ch, now: float, log) -> None:
    """코드는 받았는데 실행 스레드로 넘어가지 못한 요청 (받기 회차가 중간에 실패): 자리를 비우고, 실행하지 않고 닫고 알림.
    자리를 비운 뒤 늦게 뜬 실행 스레드는 execute 가 DB 상태를 보고 실행하지 않음."""
    global _slot
    with _lock:
        if _slot and not _slot.started and time.monotonic() - _slot.reserved > CLAIM_GRACE:
            _slot = None
        holding = _slot.id if _slot else None
    for row in _rows(conn, "state = 'running' AND boot = ? AND started_at IS NULL", (BOOT,)):
        if row["id"] == holding:
            continue
        why = t("실행을 시작하지 못함 (listen 내부 오류) → 다시 등록 필요")
        with conn:
            n = conn.execute("UPDATE user_run SET state = 'error', finished_at = ?, error = ? WHERE id = ? "
                             "AND state = 'running' AND started_at IS NULL", (now, why, row["id"])).rowcount
            if n == 1:
                _event(conn, now, row["id"], "error", why=why)
                _tell(conn, row["requester"], row["id"], t("실행 안 됨 — {why} (사용자가 거부한 것은 아님) → 원인을 고친 뒤 다시 등록", why=why), now, wake=True)
        if n == 1 and row["thread_ref"]:
            log(f"run #{row['id']} → error: {why}")
            _post_or_keep(conn, ch, now, log, row["id"], row["thread_ref"], t("⚠️ #{id} 실행 못 함: {why}", id=row["id"], why=why), None)


def _gone_why(conn: sqlite3.Connection, run_id: str) -> str:
    """다른 프로세스가 닫은 요청의 코드 글에 적을 말. DB 의 글은 그대로 옮기지 않고 정해 둔 말과 같을 때만 그 말을 씀."""
    row = conn.execute("SELECT error FROM user_run WHERE id = ? AND state = 'canceled'", (run_id,)).fetchone()
    said = next((why for why in DENIED_AT.values() if row and row[0] in (why, _EN[why])), None)
    return t(said) if said else t("취소됨")


def flush(conn: sqlite3.Connection, ch, now: float, log=_log) -> None:
    """listen 관리 흐름 한 회차: 새 요청 알림, 만료·취소 정리. 기능이 꺼졌으면 열린 요청을 모두 닫음.
    알린 요청인데 메모리에 코드가 없으면 (listen 이 다시 뜸) 다시 알리지 않고 닫음 — 다시 알리려면 DB 의 해시를 믿어야 하고,
    같은 #ID 로 다른 내용이 올라갈 수 있음. 다시 등록하면 새 ID 로 올라감.
    실행은 하지 않음 (실행은 channel_command 가 받은 코드로만)."""
    cfg, why = load(conn, ch.name)
    _sweep_lost(conn, ch, now, log)
    _watch_adopted(conn, ch, now, log)
    if not _swept:  # 앞 실행이 아직 도는지 모름 → 겹치지 않게 새 요청도 아직 올리지 않음 (다음 회차에 다시 봄)
        return
    _sweep_unstarted(conn, ch, now, log)
    marks = ",".join("?" * len(OPEN))
    rows = _rows(conn, f"state IN ({marks}) ORDER BY created_at", OPEN)
    with _lock:
        claimed = set(_claimed)
        gone = [p for p in _pins.values() if p.id not in {r["id"] for r in rows} | claimed]
        for p in gone:  # CLI 로 취소했거나 DB 에서 닫힌 요청 → 코드 버림
            del _pins[p.id]
        gone += _retired  # 채널에서 닫은 요청 (코드는 그때 이미 버림)
        _retired.clear()
    for p in gone:
        _retire(ch, p.thread_ref, p.external_id, p.id, _gone_why(conn, p.id), log)
    from stoner import batch, rerun
    waiting = batch.queued()
    for row in rows:
        if row["id"] in claimed:
            continue
        with _lock:
            pin = _pins.get(row["id"])
        if cfg is None:
            off = t("원격 실행이 꺼짐 ({why})", why=why)
            _close(conn, ch, row, "canceled", off, t("실행 안 됨 — 취소: {why}", why=off), now, log)
        elif (pin.expires_at if pin else row["expires_at"]) <= now:
            queued = batch.unqueue(row["id"])  # 승인은 만료를 넘겨 늘리지 않음. 대신 답이 없었다고 하지 않음
            _close(conn, ch, row, "expired", t("승인했지만 앞 실행이 길어 차례 전에 만료") if queued else t("만료"),
                   t("실행 안 됨 — 사용자가 승인했지만 앞 실행이 길어 차례 전에 만료됨. 사용자가 `/run again` 으로 다시 받을 수 있음 → 다시 등록하지 말 것") if queued
                   else t("실행 안 됨 — 답 없이 만료됨. 사용자가 `/run again` 으로 다시 받을 수 있고, 그러면 새 ID 로 알려 줌 → 다시 등록하지 말고 "
                          "기다리거나 다른 일을 할 것") + " " + t("더는 필요 없어지면 거두기: `stoner run cancel {id}`", id=row["id"]), now, log)
        elif pin is None and row["state"] == "announced":
            gone_why = t(GONE)
            if rerun.can_repost(conn, row, now):  # 사용자가 누르지 않아도 새 ID 로 다시 올림 (파일이 그대로일 때만)
                _close(conn, ch, row, "canceled", gone_why, t("listen 이 다시 시작돼 코드가 사라짐 → stoner 가 곧 새 ID 로 다시 올림. 올렸는지 못 올렸는지 알려 줄 때까지 다시 등록하지 말 것"),
                       now, log, post=t("listen 이 다시 시작됨 → 새로 올릴 수 있으면 아래에 올림"), repost=True)
            else:
                _close(conn, ch, row, "canceled", gone_why, t("실행 안 됨 — listen 이 다시 시작돼 코드가 사라짐 → 다시 등록 "
                                                             "(사용자가 먼저 `/run again` 으로 받으면 안 해도 됨)"), now, log, wake=True)
        elif pin is None:
            if not now < _retry_at.get(row["id"], 0) <= now + max(ANNOUNCE_WAITS):
                _announce(conn, ch, cfg, row, now, log)
        elif row["id"] in waiting:
            pass  # 이미 승인하고 차례를 기다림: '곧 만료' 로 재촉하지 않음
        elif not pin.expiry_warned and pin.expires_at - now <= 300 and pin.thread_ref == cfg.chat:
            if pin.channel == ch.name and not crowd(ch, pin.thread_ref):
                warned = ch.reply(pin.thread_ref, t("실행 요청 #{id}이 5분 이내 만료됩니다", id=pin.id)
                                  + f" · `{_plain(_clean(Path(pin.path).name, 60))}`", pin.external_id)
                pin.expiry_warned = True
                if warned:
                    with _lock:
                        _warned[pin.id] = pin.thread_ref, warned
    _settle_warnings(conn, ch, log)
    global _recalled
    if cfg is not None and not _recalled:
        _recalled = True
        _recall_untold(conn, cfg, now)
    from stoner import top_approve
    top_approve.send_owed(conn, ch, log)  # 결과 글보다 먼저
    _send_unsent(conn, ch, now, log)
    _post_notes(ch, log)
    from stoner import oprequest  # S9 일회 승인: 실행·만료·카드 (실패해도 run 관리는 계속)
    try:
        oprequest.flush(conn, ch, now, log)
    except Exception as e:
        log(f"operation flush error: {type(e).__name__}: {e}")
    # M2c catch-up for run, S9 and orphaned codex items: what it has to add is the missing-event rate that gates
    # the inbox switch (remote has its own in remote.flush). Shadow writes only, guarded inside.
    from stoner import approval
    try:
        with conn:
            approval.reconcile(conn, now)
    except Exception as e:
        log(f"approval catch-up error: {type(e).__name__}: {e}")


def _untold(conn: sqlite3.Connection, run_id: str, add: bool) -> None:
    with conn:
        ids = [i for i in _untold_ids(conn) if i != run_id] + ([run_id] if add else [])
        store.set_setting(conn, UNTOLD, json.dumps(ids[-20:]))


def _untold_ids(conn: sqlite3.Connection) -> list[str]:
    try:
        ids = json.loads(store.get_setting(conn, UNTOLD, "") or "[]")
    except ValueError:
        return []
    return [i for i in ids if isinstance(i, str)] if isinstance(ids, list) else []


def _keep(conn: sqlite3.Connection, now: float, run_id: str, thread: str, text: str, reply_to: str | None) -> None:
    with _lock:
        _unsent.append((now, run_id, thread, text, reply_to))
    _untold(conn, run_id, add=True)


def _post_or_keep(conn, ch, now: float, log, run_id: str, thread: str, text: str, reply_to: str | None) -> None:
    """결과 글을 보내고, 못 보내면 남겨 두고 나중에 다시 보냄."""
    try:
        ch.reply(thread, text, reply_to)
    except ChannelError as e:
        log(f"run #{run_id}: {e}")
        _keep(conn, now, run_id, thread, text, reply_to)


def _recall_untold(conn: sqlite3.Connection, cfg: Config, now: float) -> None:
    """이전 listen 이 결과 글을 못 보낸 채 끝난 요청: 글은 메모리와 함께 사라졌으므로 기록에서 한 줄을 다시 만듦 (출력은 파일에만)."""
    with _lock:
        have = {x[1] for x in _unsent}
    for run_id in _untold_ids(conn):
        if run_id in have:
            continue
        rows = _rows(conn, "id = ? AND started_at IS NOT NULL AND finished_at > ?", (run_id, now - UNSENT_KEEP * 4))
        if rows:
            with _lock:
                _unsent.append((now, run_id, cfg.chat, _late_text(rows[0]), None))
        else:
            _untold(conn, run_id, add=False)


def _shorten(conn: sqlite3.Connection, now: float, late: list) -> None:
    """오래 못 보낸 결과 글(맥이 밤새 잠듦): 출력은 버리고 결과 한 줄만 남김. 그것도 하루를 넘기면 그만둠."""
    for _, run_id, thread, _, _ in late:
        rows = _rows(conn, "id = ? AND started_at IS NOT NULL AND finished_at > ?", (run_id, now - UNSENT_KEEP * 4))
        if rows:
            with _lock:
                _unsent.append((now, run_id, thread, _late_text(rows[0]), None))
        else:
            _untold(conn, run_id, add=False)


def _late_text(row: dict) -> str:
    return "\n".join([t("(결과 글을 제때 못 보냄)"), _outcome(row), t("전체 출력: `{log}`", log=_plain(_clean(row["output_path"] or "-")))])


def _edit_or_keep(ch, thread: str, ext: str, text: str, run_id: str, log) -> None:
    try:
        ch.edit_message(thread, ext, text)
    except ChannelError as e:
        log(f"run #{run_id}: {e}")
        edit_later(thread, ext, text)


def edit_later(thread: str, ext: str, text: str) -> None:
    """채널 글을 다음 관리 회차에 고침 (부른 쪽이 네트워크를 기다리지 않게)."""
    with _lock:
        _unedited.append([thread, ext, text, time.monotonic() + UNSENT_KEEP, 0.0])
        del _unedited[:-50]


def _send_unsent(conn: sqlite3.Connection, ch, now: float, log) -> None:
    """못 보낸 결과 글을 다시 보냄. 결과를 모르면 사용자가 배포 같은 일을 한 번 더 시킬 수 있음. 한 회차에 하나, 실패하면 다음 회차."""
    with _lock:
        late = [x for x in _unsent if now - x[0] >= UNSENT_KEEP]
        _unsent[:] = [x for x in _unsent if x not in late]
        clock = time.monotonic()
        _unedited[:] = [f for f in _unedited if f[3] > clock]
        fix = next((f for f in _unedited if f[4] <= clock), None)
    _shorten(conn, now, late)
    with _lock:
        item = _unsent[0] if _unsent else None
    if fix:
        try:
            if not waiting_post(fix[1]):
                ch.edit_message(*fix[:3])
            done = True
        except ChannelError as e:
            log(f"run 글 고치기: {e}")
            fix[4] = clock + EDIT_RETRY
            done = "HTTP 400" in str(e)  # 지워졌거나 고칠 수 없는 글: 다시 해도 같음. 그 밖에는 나중에 (결과 글은 막지 않음)
        with _lock:
            if done and fix in _unedited:
                _unedited.remove(fix)
    if item is None:
        return
    _, run_id, thread, text, reply_to = item
    try:
        if crowd(ch, thread):  # 출력이 든 글일 수 있음 → 둘만 있을 때만
            return
        ch.reply(thread, text, reply_to)
    except ChannelError as e:
        log(f"run 결과 글: {e}")
        return
    with _lock:
        if item in _unsent:
            _unsent.remove(item)
    _untold(conn, run_id, add=False)


def _settle_warnings(conn, ch, log) -> None:
    """닫힌 요청의 '5분 이내 만료' 글을 고침. 자리를 비운 사이 대화 맨 아래에 남는 글이라, 만료됐으면 다시 받는 방법을 보임."""
    with _lock:
        closed = {i: _warned.pop(i) for i in list(_warned) if i not in _pins}
    edit = getattr(ch, "edit_message", None)
    for run_id, (thread, ext) in closed.items() if edit else ():
        rows = _rows(conn, "id = ?", (run_id,))
        _edit_or_keep(ch, thread, ext, t("⌛ #{id} 만료됨 — 만료된 요청 모두 다시 받기: `/run again`", id=run_id)
                      if rows and rows[0]["state"] == "expired" else t("#{id} 처리됨", id=run_id), run_id, log)


def _post_notes(ch, log) -> None:
    """다 만든 AI 참고 설명을 올림 (그 요청이 아직 열려 있을 때만, 버튼 없음)."""
    from stoner import explain
    for run_id, text in explain.take("r"):
        with _lock:
            pin = _pins.get(run_id)
        if pin is None:
            continue
        try:
            ext = ch.reply(pin.thread_ref, text, None)
        except ChannelError as e:
            log(f"run #{run_id} ai note: {e}")
            continue
        if ext:
            with _lock:
                _notes[run_id] = (pin.thread_ref, ext)


# ---------- 채널 입력 (listen 받기 흐름, ingress.route 맨 앞) ----------

def _conversation(m: Inbound) -> str:
    return (m.home_ref or m.thread_ref).split(":", 1)[0]


def _refuse(why: str, m: Inbound | None = None) -> Hit:
    """실행 없이 이유를 회신. 누가 어디서 왜 거부됐는지 listen 로그에 남김 (코드는 남기지 않음)."""
    if m is not None:
        _log(f"run 거부: {m.channel} user {m.author_id} 대화 {_conversation(m)} ({m.external_id}): {why}")
    return Hit(t("거부: {why}", why=why))


def _live_code(text: str) -> bool:
    if not _CODE_RE.fullmatch(text):
        return False
    from stoner import oprequest, runask
    digits = re.sub(r"\D", "", text)
    with _lock:
        return any(hmac.compare_digest(c, digits)
                   for c in [*(p.code for p in _pins.values()), *runask.codes(), *oprequest.codes()])


def channel_command(conn: sqlite3.Connection, m: Inbound, now: float) -> Hit | None:
    """채널에서 받은 말이 실행 승인 쪽 입력이면 여기서 끝냄 (Hit). 아니면 None → 평소대로 분류.
    route 의 맨 앞, 우편함·dispatcher 보다 먼저 부름. Hit 이면 그 말은 모델 쪽으로 넘어가지 않음.
    - 승인 전용 대화의 말: 전부 여기서 처리 (명령이 아니어도)
    - 다른 대화의 /run·살아 있는 코드: 거부 (코드가 dispatcher 로 넘어가지 않게)
    검증: 채널 허용 사용자 → 기능 켜짐·승인된 설정 → 승인 전용 대화 → 승인 사용자 → 직접 입력 → 코드·만료·1회용."""
    text = m.text.strip()
    cmd = RUN_RE.match(text)
    chat = store.get_setting(conn, CHAT, "").strip()
    in_chat = not m.private and bool(chat) and chat == f"{m.channel}:{_conversation(m)}"
    arg = (cmd.group(1) or "").strip() if cmd else text
    live = _live_code(arg) or _live_code(" ".join(arg.split()[1:]))
    button = bool(m.callback_id) and text.partition(":")[0] == BUTTON
    if not (cmd or in_chat or live or button):
        return None
    from stoner import ingress
    if m.author_id not in ingress.allowed_users(conn, m.channel):
        return None  # 낯선 사람: 평소처럼 거부 (답하지 않음)
    if in_chat and re.fullmatch(r"/revoke(?:@\w+)?", text, re.I) and not (m.forwarded or m.callback_id or m.peer):
        from stoner import approval_session  # 끝내기는 줄이는 쪽이라 승인 설정과 상관없이 여기서도 받음 (/run off 처럼)
        return Hit(approval_session.revoke(m.channel))
    word = arg.split()[0].lower() if arg else ""
    direct = not (m.forwarded or m.callback_id)
    cfg, why = load(conn, m.channel)
    if m.private and cfg is None and not live and not button and word != "off":
        return None  # 이 기능을 안 쓰는 환경: /run 으로 시작하는 평소 말은 그대로 dispatcher 로
    if not cmd or live or (arg and word not in ("again", "cancel", "stop", "off", "help")):
        m.text = REDACTED  # 코드일 수 있는 글은 받은 글 기록에 남기지 않음
    if m.peer or ingress.relay_channel(conn, m.channel):
        return _refuse(t("직접 입력한 글만 받음 (전달·버튼·다른 사람의 메시지는 안 됨)"), m)
    if button:
        return _press(conn, m, cfg, why, in_chat, text, now)
    if word == "off" and direct and (m.private or in_chat):  # 끄기는 줄이는 쪽이라 승인 설정과 상관없이 받음
        return _turn_off(conn, m, now)
    if not in_chat and not m.private and cmd and direct:  # 봇을 넣은 다른 그룹: 승인 전용 대화로 등록할 값을 알려 줌
        return Hit(t("이 대화 = {ref}\n승인 전용 대화로 쓰려면 터미널에서: stoner config set run_chat {ref}",
                     ref=f"{m.channel}:{_conversation(m)}"))
    if cfg is None:
        return _refuse(t("원격 실행이 꺼짐 ({why})", why=why), m)
    if not in_chat:
        return _refuse(t("실행 승인은 지정한 승인 전용 대화에서만 받음"), m)
    if not direct:
        return _refuse(t("직접 입력한 글만 받음 (전달·버튼·다른 사람의 메시지는 안 됨)"), m)
    if m.author_id not in cfg.users:
        return _refuse(t("실행을 승인할 수 있는 사용자가 아님"), m)
    if not arg:
        from stoner import batch
        batch.repost()  # 묶음 승인 글도 맨 아래에 다시 (다음 관리 회차)
        from stoner import rerun
        rerun.repost()
        return Hit("\n".join(filter(None, (pending_text(conn), *recent_lines(conn, now), rerun.line(conn, now)))))
    if word == "again":  # 만료된 요청 다시 받기: 승인이 아니라 새 요청으로 다시 올림 (rerun.py)
        from stoner import rerun
        rest = arg.split()[1:]
        return Hit(_usage()) if len(rest) > 1 else rerun.again(conn, now, rest[0] if rest else None, m.external_id)
    if word == "cancel":
        ids = arg.split()[1:]
        if len(ids) != 1:
            return Hit(t("사용법: /run cancel <ID>"))
        from stoner import rerun
        done = rerun.drop(conn, ids[0], now, f"{m.channel}:{m.author_id}", t("사용자가 채널에서 취소"), source="listen", refused=True)
        return Hit(t("🚫 #{id} 취소함", id=ids[0].lstrip("#")) if done else t("#{id} 열린 요청 아님", id=ids[0].lstrip("#")))
    if word == "stop":
        return Hit(stop())
    if word == "revoke":  # M3 범위 거두기 (줄이는 쪽)
        from stoner import scope
        ids = arg.split()[1:]
        if len(ids) != 1:
            return Hit(t("사용법: /run revoke <범위 ID>"))
        done = scope.revoke(ids[0].lstrip("#"), now, conn)
        return Hit(t("🔒 범위 #{id} 거둠", id=ids[0].lstrip("#")) if done else t("#{id} 살아 있는 범위 아님", id=ids[0].lstrip("#")))
    if word == "allow":  # 작업 단위 승인 (workapprove.py): 이 검증(승인 대화·직접 입력·승인 사용자)을 지난 입력만
        from stoner import workapprove
        return Hit(workapprove.channel_command(conn, arg.split()[1:], f"{m.channel}:{m.author_id}", now))
    if word == "always":  # 작업 폴더 밖 기동 카드: 이번에 띄우고 그 폴더를 추가 작업 루트로 (oprequest, trusted_roots)
        rest = " ".join(arg.split()[1:])
        if not _CODE_RE.fullmatch(rest):
            return Hit(_usage())
        return _claim(conn, m, cfg, re.sub(r"\D", "", rest), now, explicit=True, always=True)
    if word in ("no", "deny"):  # 위험 권한 확인 거부 (runask.py)
        rest = " ".join(arg.split()[1:])
        if not _CODE_RE.fullmatch(rest):
            return Hit(_usage())
        return _claim(conn, m, cfg, re.sub(r"\D", "", rest), now, deny=True, explicit=True)
    if word == "help" or not _CODE_RE.fullmatch(arg):
        return Hit(_usage() if cmd else t("이 대화의 말은 dispatcher 에 전달되지 않음 (승인 전용). 부탁·질문은 봇과의 1:1 대화에 보내기.\n") + _usage())
    return _claim(conn, m, cfg, re.sub(r"\D", "", arg), now, explicit=bool(cmd))


def _usage() -> str:
    return t("사용법: /run <코드> (실행·위험 확인 허용) · /run no <코드> (위험 확인 거부) · /run (열린 요청) · /run again [ID] (만료된 요청 다시 받기) · "
             "/run cancel <ID> · /run stop (실행 중단) · /run revoke <범위 ID> · /run allow (작업 단위 승인) · /run off (기능 끄기)")


def _tap(why: str, m: Inbound) -> Hit:
    """버튼 누름 거부: 누른 사람에게 짧게만 (대화에 글을 남기지 않음). 로그에는 누가·어디서·왜."""
    _log(f"run 버튼 거부: {m.channel} user {m.author_id} 대화 {_conversation(m)} ({m.external_id}): {why}")
    return Hit(None, callback=t("거부: {why}", why=why))


def _press(conn: sqlite3.Connection, m: Inbound, cfg: Config | None, off: str | None, in_chat: bool, data: str,
           now: float) -> Hit:
    """승인 대화 버튼 ([✅ 실행]·[⚠️ 정말 실행]·[❌ 거부]). 코드 입력과 같은 검증 + 버튼 글·1회용 nonce·최근 인원 확인.
    데이터: rb:<r|a|b|g|e>:<요청 ID·token·묶음 ID>:<nonce>:<y|Y|n> (b 는 n<순서>, e 는 y<순서> 도. r = 스크립트 실행, a = 위험 권한 확인, b = 묶음 승인,
    g = M4 일회 예외 카드, e = 만료된 요청 다시 받기)."""
    parts = data.split(":")
    if len(parts) != 5 or parts[1] not in ("r", "a", "b", "g", "e") or (
            parts[4] not in ("y", "Y", "n") and not (parts[1] == "b" and re.fullmatch(r"n[0-9]{1,3}", parts[4]))
            and not (parts[1] == "e" and re.fullmatch(r"y[0-9]{1,2}", parts[4]))):
        return _tap(t("stoner 가 올린 버튼이 아님"), m)
    if cfg is None:
        return _tap(t("원격 실행이 꺼짐 ({why})", why=off), m)
    if not in_chat:
        return _tap(t("실행 승인은 지정한 승인 전용 대화에서만 받음"), m)
    if m.author_id not in cfg.users:
        return _tap(t("실행을 승인할 수 있는 사용자가 아님"), m)
    if not buttons_on(conn):
        return _tap(t("버튼 승인이 꺼짐 (run_buttons off) — 코드를 입력"), m)
    _, kind, ref, nonce, act = parts
    from stoner import runask
    if kind == "a":
        return runask.press(conn, m, cfg, ref, nonce, act, now, _tap, data)
    if kind == "b":
        from stoner import batch
        return batch.press(conn, m, cfg, ref, nonce, act, now, _tap, data)
    if kind == "e":
        from stoner import rerun
        return rerun.press(conn, m, cfg, ref, nonce, act, now, _tap, data)
    if kind == "g":  # M4 일회 예외 카드 (oprequest kind 'guard-exception')
        from stoner import oprequest
        return oprequest.press(conn, m, cfg, ref, nonce, act, now, _tap, data)
    with _lock:
        pin = _pins.get(ref)
        first = pin is not None and pin.armed and bool(pin.first) and m.reply_to_ext == pin.external_id \
            and hmac.compare_digest(pin.first[0], nonce) and markup_ok(m, pin.first[1], data)
        if first and act == "y":  # 느린 화면에서 첫 버튼을 또 누름, 또는 글 고치기가 실패함 → 실행하지 않고 확인 단계를 다시 보임
            return Hit(None, callback=t("아직 실행 안 됨 — 바뀐 글의 [⚠️ 정말 실행] 을 누르거나 코드를 입력"), edit=armed_text(pin.post),
                       buttons=approve_buttons("r", pin.id, pin.nonce, armed=True))
        if first and act == "n":
            nonce, pin.shown = pin.nonce, pin.first[1]  # 거부는 옛 버튼으로도 받음
        if (pin is None or not pin.nonce or not hmac.compare_digest(pin.nonce, nonce) or not m.reply_to_ext
                or m.reply_to_ext != pin.external_id or (act == "Y") != pin.armed and act != "n"):
            return _tap(t("이미 끝난 요청의 버튼 (처리됨·만료) — 지금 상태: /run"), m)
        tampered = not markup_ok(m, pin.shown, data)
        if act == "n" or tampered:
            pin.nonce = None
    if tampered:  # 버튼이 몰래 바뀜 (봇 토큰 유출 의심) → 요청을 무효로
        why = t("버튼이 바뀜 — 봇 토큰 유출 의심, 요청 취소")
        cancel(conn, ref, now, why, tell=True)
        _log(f"run #{ref} 버튼 바뀜 감지: {m.channel}:{m.author_id} ({m.external_id})")
        return Hit(None, callback=t("거부: {why}", why=why))
    if act == "n":
        why = t("사용자가 채널에서 거부 (버튼)")
        cancel(conn, ref, now, why, tell=True, refused=True)
        with _lock:  # 이 글은 바로 고침 (flush 가 같은 글을 다시 고치지 않게)
            _retired[:] = [p for p in _retired if p.id != ref]
        _log(f"run #{ref} 거부 (버튼): {m.channel}:{m.author_id} ({m.external_id})")
        return Hit(None, callback=t("❌ #{id} 거부함 (버튼)", id=ref), edit=t("❌ #{id} 거부함 (버튼)", id=ref))
    if not runask.crowd_fresh(now):
        return _tap(t("승인 대화 인원을 아직 확인하지 못함 — 잠시 뒤 다시 누름"), m)
    if act == "y" and pin.level == runsummary.HIGH:
        with _lock:
            pin.first = pin.nonce, pin.shown
            pin.nonce, pin.armed = new_nonce(), True
            buttons = approve_buttons("r", pin.id, pin.nonce, armed=True)
            pin.shown = markup_of(buttons)
        return Hit(None, callback=t("위험도 높음 — 한 번 더 확인"), edit=armed_text(pin.post), buttons=buttons)
    hit = _start(conn, m, cfg, pin, now)
    if hit.claim is None:
        return Hit(None, callback=hit.reply)
    return Hit(None, claim=hit.claim, callback=t("▶️ #{id} 실행 시작", id=pin.id), edit=hit.reply)


def _claim(conn: sqlite3.Connection, m: Inbound, cfg: Config, code: str, now: float, deny: bool = False,
           explicit: bool = True, always: bool = False) -> Hit:
    """코드가 맞으면 그 요청을 1회용으로 가져감 (메모리에서 지우고 DB 를 running 으로). 실행은 start_claimed 가 함.
    위험 권한 확인 코드면 (runask.py) 그 확인 창에 허용·거부 키를 넣음. deny 는 위험 확인 코드에만."""
    from stoner import runask
    if why := runask.check(code, now, explicit):  # 코드만 입력·인원 미확인: 코드는 그대로, 실패로 안 셈
        return _refuse(why, m)
    if always:  # 작업 폴더 밖 기동 카드의 코드만 받음 (다른 살아 있는 코드는 쓰지 않고 그대로 둠)
        from stoner import oprequest
        if op := oprequest.take(conn, m, cfg, code, now, False, always=True):
            with _lock:
                _fails.clear()
            return op
        if _live_code(code):
            return Hit(t("/run always 는 작업 폴더 밖 새 작업 세션 카드의 코드에만 씀"))
        with _lock:
            return _failed(conn, m, now)  # 틀린 코드: /run <코드> 와 같이 실패로 셈
    if ask := runask.take(code):
        with _lock:
            _fails.clear()
        _log(f"risky ask {ask.token} {'거부' if deny else '허용'}: {m.channel}:{m.author_id} ({m.external_id})")
        return Hit(runask.answer(conn, m.channel, cfg.chat, ask, deny, now))
    from stoner import oprequest  # S9 일회 승인 (거부된 첨부·launch)
    if op := oprequest.take(conn, m, cfg, code, now, deny):
        with _lock:
            _fails.clear()
        return op
    with _lock:
        pin = None if deny else next((p for p in _pins.values() if hmac.compare_digest(p.code, code)), None)
        if pin is None and (why := runask.restart_grace(now)):  # 재시작으로 사라진 옛 위험 확인 코드일 수 있음
            from stoner import rerun
            return _refuse("\n".join(filter(None, (why, rerun.code_hint(conn)))), m)
        if pin is None:
            return _failed(conn, m, now)
        return _start(conn, m, cfg, pin, now)


def _failed(conn: sqlite3.Connection, m: Inbound, now: float) -> Hit:
    """맞는 코드 없음: 실패로 셈. FAIL_WINDOW 안에 MAX_FAILS 번이면 열린 요청을 모두 취소. _lock 을 잡고 부름."""
    global _old_code_left
    from stoner import oprequest, rerun, runask
    hint = rerun.code_hint(conn)
    if hint and _old_code_left > 0:  # 재시작 앞의 코드일 수 있음: 몇 번까지는 실패로 세지 않음 (새로 올린 요청이 취소되지 않게)
        _old_code_left -= 1
        return _refuse("\n".join((t("맞는 코드 없음 (열린 요청 {n}건)", n=len(_pins) + len(runask.codes())), hint)), m)
    _fails[:] = [f for f in _fails if now - f < FAIL_WINDOW] + [now]
    if len(_fails) >= MAX_FAILS:
        n = len(_fails)
        _fails.clear()
        ids = list(_pins)
        for run_id in ids:
            cancel(conn, run_id, now, t("코드 {n}번 틀림", n=n), tell=True, told=t(
                "실행 안 됨 — 코드가 {n}번 틀려 열린 요청이 모두 취소됨 (거부한 것은 아님). 사용자가 `/run again` 으로 다시 받을 수 있음 → 다시 등록하지 말 것", n=n))
        runask.cancel_all(t("코드 {n}번 틀림", n=n))
        oprequest.revoke_all(conn, t("코드 {n}번 틀림", n=n), now)
        return _refuse(t("코드를 {n}번 틀려 열린 요청을 모두 취소함 → 다시 받기 `/run again`", n=n), m)
    return _refuse("\n".join(filter(None, (t("맞는 코드 없음 (열린 요청 {n}건)", n=len(_pins) + len(runask.codes())), hint))), m)


def _start(conn: sqlite3.Connection, m: Inbound, cfg: Config, pin: Pin, now: float) -> Hit:
    """코드·버튼이 맞은 요청을 1회용으로 가져감 (메모리에서 지우고 DB 를 running 으로)."""
    if why := begin(conn, pin, m.channel, cfg.chat, f"{m.channel}:{m.author_id}", m.external_id, now):
        return _refuse(why, m)
    return Hit(t("▶️ #{id} 실행 시작: `{path}` (sha256 `{sha}`)\n끝나면 결과를 여기로 보냄 · 중단: /run stop",
                 id=pin.id, path=_plain(pin.path), sha=pin.sha256[:16]), claim=pin)


def begin(conn: sqlite3.Connection, pin: Pin, channel: str, chat: str, approver: str, approved_ext: str | None,
          now: float, **audit) -> str | None:
    """승인된 요청을 1회용으로 가져가 실행 자리를 잡음 (메모리에서 지우고 DB 를 running 으로). 못 하면 이유.
    _start(코드·버튼)와 batch(묶음 승인 줄)가 같이 씀. audit: 승인 기록(event_log)에 더할 값 (via='batch' 등)."""
    global _slot
    with _lock:
        if _pins.get(pin.id) is not pin:
            return t("#{id} 는 취소됐거나 이미 처리됨", id=pin.id)
        if pin.expires_at <= now:
            del _pins[pin.id]
            return t("#{id} 만료됨 → 다시 등록 필요", id=pin.id)
        if pin.channel != channel or pin.thread_ref != chat:  # 알린 뒤 승인 대화 설정이 바뀜
            del _pins[pin.id]
            return t("#{id} 는 취소됐거나 이미 처리됨", id=pin.id)
        if _slot is not None:  # 자리는 실행이 끝나거나 _sweep_unstarted 가 비울 때까지 (시간이 지났다고 둘이 돌지 않게)
            return t("다른 실행(#{id})이 진행 중 → 끝난 뒤 다시 입력 (코드는 그대로)", id=_slot.id)
        n = conn.execute("UPDATE user_run SET state = 'running', approved_by = ?, approved_at = ?, approved_ext = ? "
                         "WHERE id = ? AND state = 'announced'", (approver, now, approved_ext, pin.id)).rowcount
        del _pins[pin.id]
        if n != 1:
            return t("#{id} 는 취소됐거나 이미 처리됨", id=pin.id)
        # 승인 시점 기록 (받은 글 기록과 같은 트랜잭션): 누가·어느 메시지로·무엇을
        _event(conn, now, pin.id, "approved", approved_by=approver, approved_ext=approved_ext, path=pin.path,
               sha256=pin.sha256, requester=pin.requester, **audit)
        _claimed.add(pin.id)
        _fails.clear()
        _slot = _Slot(pin.id, time.monotonic())
    _log(f"run #{pin.id} 승인: {approver} ({approved_ext}) {pin.path} sha256 {pin.sha256[:16]}"
         + (f" {audit}" if audit else ""))
    return None


def _turn_off(conn: sqlite3.Connection, m: Inbound, now: float) -> Hit:
    store.set_setting(conn, ENABLED, "off")
    # 승인 기록도 지움: 남겨 두면 값만 on 으로 되돌려도 (터미널 없이) 예전에 승인한 값과 맞아 다시 켜짐
    conn.execute("DELETE FROM setting WHERE key = ?", (f"{ENABLED}_approved",))
    with _lock:
        ids = set(_pins)
    marks = ",".join("?" * len(OPEN))
    ids |= {r[0] for r in conn.execute(f"SELECT id FROM user_run WHERE state IN ({marks})", OPEN)}
    n = sum(cancel(conn, run_id, now, t("사용자가 채널에서 끔 (/run off)"), tell=True) for run_id in ids)
    from stoner import runask
    n += runask.cancel_all(t("사용자가 채널에서 끔 (/run off)"))
    from stoner import oprequest
    n += oprequest.revoke_all(conn, t("사용자가 채널에서 끔 (/run off)"), now)
    from stoner import scope
    n += scope.revoke_all(now, conn)  # M3 범위도 함께 거둠
    from stoner import workapprove
    n += workapprove.revoke(conn, None, now)  # 작업 단위 승인도
    _log(f"run 끔: {m.channel} user {m.author_id} ({m.external_id})")
    return Hit(t("🔒 원격 실행 끔. 열린 요청 {n}건 취소. 다시 켜기는 터미널에서만: stoner config set run_enabled on", n=n))


def pending_text(conn: sqlite3.Connection) -> str:
    """열린 요청 목록 (코드는 없음 — 코드는 승인 요청 글에만)."""
    names = {"requested": t("알림 준비 중"), "announced": t("승인 대기"), "running": t("실행 중")}
    from stoner import approval, batch, oprequest, runask, scope
    queued = batch.queued()
    # M2c: with the run source shown from the ledger, open requests come from its rows (display only: the code typed
    # is still checked against this listen's in-memory pin). A running script is execution, not an approval.
    ledger = approval.mode(conn, approval.RUN) == approval.LEDGER
    shown = ("running",) if ledger else ("requested", "announced", "running")
    rows = _rows(conn, f"state IN ({','.join('?' * len(shown))}) ORDER BY created_at", shown)
    opened = [approval.line(i) for i in approval.open_items(conn, approval.RUN, approval.LEDGER)] if ledger else []
    return "\n".join([*opened, *(t("#{id} {state} · `{path}` · 만료 {at}", id=r["id"], state=t("승인됨 · 차례 대기") if r["id"] in queued else names[r["state"]],
                                   path=_plain(r["path"]), at=_clock(r["expires_at"])) for r in rows),
                      *runask.open_lines(conn), *oprequest.open_lines(conn),
                      *scope.lines(time.time())]) or t("열린 실행 요청 없음")


def _outcome(r: dict) -> str:
    said = {"done": t("✅ 종료 코드 0"), "timeout": t("⏱ 제한 시간 넘어 중단"), "stopped": t("⏹ 사용자가 중단"),
            "lost": t("⚠️ 결과를 모름"), "refused": t("🚫 실행 안 됨"), "error": t("🚫 실행 안 됨")}
    return t("최근: #{id} `{name}` {result} · {at}", id=r["id"], name=_plain(_clean(Path(r["path"]).name, 60)), at=_clock(r["finished_at"]),
             result=said.get(r["state"]) or t("❌ 종료 코드 {code}", code="?" if r["exit_code"] is None else r["exit_code"]))


def recent_lines(conn: sqlite3.Connection, now: float) -> list[str]:
    """`/run` 에 붙일 최근 실행 (결과 글을 놓쳤거나 못 받았을 때 여기서 확인)."""
    return [_outcome(r) for r in _rows(conn, "started_at IS NOT NULL AND finished_at > ? ORDER BY finished_at DESC LIMIT 3",
                                       (now - RECENT_SEC,))]


def busy() -> str:
    """실행 중이거나 승인돼 차례를 기다리는 스크립트 (없으면 빈 글). 자동 업그레이드 재시작을 미룸."""
    from stoner import batch
    with _lock:
        return ", ".join(dict.fromkeys(f"#{i}" for i in ([_slot.id] if _slot else []) + sorted(batch.queued())))


def stop() -> str:
    """실행 중인 스크립트(프로세스 묶음)에 종료 신호. 이미 보냈는데 안 멈췄으면 강제 종료."""
    with _lock:
        slot = _slot
        if not (slot and slot.proc and slot.proc.poll() is None):
            return t("실행 중인 것 없음")
        if not _kill(slot.proc, signal.SIGKILL if slot.stopped else signal.SIGTERM):
            return t("#{id} 의 프로세스를 지금 확인하지 못해 중단 신호를 보내지 않음 → 잠시 뒤 다시", id=slot.id)
        slot.stopped = True
        return t("⏹ #{id} 중단 신호 보냄 (안 멈추면 /run stop 한 번 더 → 강제 종료)", id=slot.id)


# ---------- 실행 (listen 프로세스 안, 코드를 받은 뒤) ----------

def _kill(proc: "subprocess.Popen | _Adopted", sig: int) -> bool:
    """보냈으면 True (이어받은 실행은 그 프로세스가 맞는지 확인하지 못하면 보내지 않음)."""
    try:
        if isinstance(proc, _Adopted):
            return proc.signal(sig)
        os.killpg(proc.pid, sig)  # start_new_session 으로 띄워 pid = 프로세스 묶음
    except (ProcessLookupError, PermissionError):
        pass
    return True


def child_env(pin: Pin, staging: Path | None = None) -> dict[str, str]:
    """스크립트에 넘길 환경: 넘길 것만 고름 (재리뷰 2026-11-27 A). listen 의 환경은 `launchctl setenv` 로 바꿀 수 있어서
    BASH_ENV·PYTHONPATH·NODE_OPTIONS 같은 값이 넘어가면 승인 글에 없는 코드가 먼저 실행됨.
    HOME·USER·LOGNAME·SHELL 은 환경변수가 아니라 계정 정보에서, PATH 는 시스템 폴더로 고정
    (listen 의 PATH 에는 ~/.local/bin 처럼 사용자가 쓸 수 있는 폴더가 앞에 있어 실행기·명령이 바뀔 수 있음).
    언어 설정(LANG·LC_*)과 TMPDIR 만 listen 의 값을 씀. 더 필요한 값은 스크립트가 직접 정함 (사용자가 내용에서 봄)."""
    import pwd
    me = pwd.getpwuid(os.getuid())
    env = {k: v for k, v in os.environ.items() if k in ("LANG", "TMPDIR") or k.startswith("LC_")}
    env.update(HOME=me.pw_dir, USER=me.pw_name, LOGNAME=me.pw_name, SHELL=me.pw_shell or "/bin/sh", PATH=RUN_PATH,
               STONER_RUN_ID=pin.id, STONER_RUN_SOURCE=pin.path)
    if (pins := getattr(pin, "env", None)) is not None:  # M7: 언어 설정은 프로필 값만, PATH 는 시스템 폴더 + 고정한 도우미를 복사한 임시 폴더
        env = {k: v for k, v in env.items() if k not in ("LANG", "LANGUAGE") and not k.startswith("LC_")}
        env.update(pins.profile.locale)
        if staging is not None:
            env["PATH"] = f"{RUN_PATH}{os.pathsep}{staging}"
    return env


def redact_output(text: str, cut: bool = True) -> str:
    """출력에서 채널 토큰과 흔한 비밀값 모양을 가림. 모양이 정해진 것만 가릴 수 있음.
    cut: 잘렸을 수 있는 글 (개인 키의 시작·끝 표시가 하나만 있어도 그 앞이나 뒤를 모두 가림)."""
    for pattern, shown in (*(_CUT_KEYS if cut else ()), *_SHAPES):
        text = pattern.sub(shown, text)
    return redact(text)


def tail_text(data: bytes) -> str:
    """출력 끝부분: 색·제어 문자를 빼고 비밀값 모양을 가림."""
    text = data.decode("utf-8", "replace")
    text = _CONTROL.sub("", _ANSI.sub("", text.replace("\r\n", "\n").replace("\r", "\n")))
    text = "".join("" if c not in "\n\t" and unicodedata.category(c) in _HIDDEN else c for c in text)
    text = "\n".join(redact_output(text).strip("\n").splitlines()[-TAIL_LINES:])
    return text[-TAIL_CHARS:]


def tail(path: Path) -> str:
    """CLI (stoner run show) 용: 출력 파일의 끝부분."""
    try:
        with path.open("rb") as f:
            f.seek(max(0, path.stat().st_size - TAIL_BYTES))
            return tail_text(f.read())
    except OSError:
        return ""


def _finish(conn: sqlite3.Connection, pin: Pin, state: str, now: float, exit_code: int | None = None,
            error: str | None = None, output: Path | None = None) -> None:
    with conn:
        conn.execute("UPDATE user_run SET state = ?, finished_at = ?, exit_code = ?, error = ?, "
                     "output_path = COALESCE(?, output_path) WHERE id = ?",
                     (state, now, exit_code, error, str(output) if output else None, pin.id))
        row = conn.execute("SELECT approved_by, approved_ext, started_at FROM user_run WHERE id = ?", (pin.id,)).fetchone()
        _event(conn, now, pin.id, f"{state}: {pin.path}", path=pin.path, sha256=pin.sha256, state=state, exit_code=exit_code,
               error=error, requester=pin.requester, approved_by=row[0] if row else None,
               approved_ext=row[1] if row else None, started_at=row[2] if row else None,
               output=str(output) if output else None)


RELAY = Path(__file__).with_name("runrelay.py").read_text(encoding="utf-8").split('"""', 2)[2]
# 뜰 때 읽어 둠 (업그레이드가 설치 폴더를 지워도 씀). 설명글은 뺌: 프로세스 목록에 그대로 보임
RELAY_START = 10.0                 # 전달 프로세스가 내용을 다 받았다고 알릴 때까지 기다리는 시간


class _Relay:
    """전달 프로세스(runrelay.py)와 스크립트에 넘길 두 파이프. 만들어지면 내용을 다 받은 상태. 못 만들면 OSError.
    script: 실행기가 읽을 내용, out: 스크립트의 stdout·stderr. 스크립트를 띄운 뒤 close() 로 이쪽 것을 닫음."""

    def __init__(self, content: bytes, log_fd: int):
        from stoner import distribution
        self.script, feed = os.pipe()
        output, self.out = os.pipe()
        self.end = bytearray()
        self.lock = threading.Lock()
        try:
            try:
                self.proc = subprocess.Popen(
                    [distribution.python(), "-I", "-S", "-c", RELAY, str(len(content)), str(feed), str(output), str(log_fd)],
                    pass_fds=(feed, output, log_fd), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    env={}, cwd="/", start_new_session=True)
            finally:
                os.close(feed)
                os.close(output)
            late = threading.Timer(RELAY_START, self.proc.kill)  # 멈춰 있으면 끝내서 아래 쓰기·읽기를 풂
            late.start()
            try:
                with self.proc.stdin as f:
                    f.write(content)
                ready = os.read(self.proc.stdout.fileno(), 1)
            except OSError:
                ready = b""
            finally:
                late.cancel()
            if ready != b"+":
                self.proc.kill()
                self.proc.wait()
                self.proc.stdout.close()
                raise OSError(t("전달 프로세스가 시작하지 못함"))
        except OSError:
            self.close()
            raise
        self.thread = threading.Thread(target=self._pump, daemon=True)
        self.thread.start()

    def close(self) -> None:
        os.close(self.script)
        os.close(self.out)

    def _pump(self) -> None:
        with self.proc.stdout as src:
            while chunk := os.read(src.fileno(), 65536):
                with self.lock:
                    self.end += chunk
                    del self.end[:-TAIL_BYTES]
        self.proc.wait()

    def tail(self, wait: float) -> bytes:
        """지금까지 받은 끝부분. 실행이 끝난 뒤 남은 출력을 wait 초까지 기다림 (백그라운드로 남은 자식이 파이프를 쥐고 있을 수 있음)."""
        self.thread.join(wait)
        with self.lock:
            return bytes(self.end)

    def broken(self) -> bool:
        """스크립트가 끝났을 때: 전달 프로세스가 먼저 죽었는지. 그러면 내용이 잘렸거나 출력에서 죽었을 수 있어 종료 코드를 믿지 못함."""
        self.thread.join(0.3)
        return self.proc.poll() not in (None, 0)


class _Adopted:
    """이전 listen 이 띄워 아직 도는 실행. 자식이 아니라 종료 코드는 알 수 없고, 살아 있는지와 중단만 다룸.
    자식이 아니면 끝난 뒤 번호가 다른 프로세스에 갈 수 있음 → 볼 때와 신호를 보낼 때마다 처음 확인한 시작 시각과 맞춰 봄."""

    def __init__(self, pid: int, started_at: float):
        self.pid, self.started_at = pid, started_at
        self.born: float | None = None  # 처음 확인한 시작 시각

    def poll(self) -> int | None:
        """묶음이 아니라 스크립트 자신을 봄: 뒤에 남긴 자식(서버 등)까지 기다리면 자리가 안 비고 제한 시간에 그 자식을 죽임."""
        return -1 if self._mine() is False else None

    def _mine(self) -> bool | None:
        born = _born(self.pid)
        if not born:
            return born
        if self.born is None:
            if abs(born - self.started_at) >= 60:
                return False
            self.born = born
        return abs(born - self.born) < 3

    def signal(self, sig: int) -> bool:
        """묶음에 신호. 번호가 다른 프로세스에 갔거나 확인하지 못하면 보내지 않음. 스크립트가 끝났어도 남은 자식에게는 보냄."""
        if self._mine() is not True:
            try:
                os.kill(self.pid, 0)
                return False
            except ProcessLookupError:  # 우두머리만 끝남: 묶음이 남아 있는 동안 그 번호는 새 프로세스에 가지 않음
                pass
            except PermissionError:
                return False
        os.killpg(self.pid, sig)
        return True


def _born(pid: int) -> float | bool | None:
    """묶음의 우두머리인 프로세스가 시작한 시각. 없거나 우두머리가 아니면 False, 확인하지 못하면 None."""
    try:
        with contextlib.suppress(PermissionError):  # 스크립트가 exec sudo 로 바뀌었을 수 있음
            os.kill(pid, 0)
        out = subprocess.run(["/bin/ps", "-o", "pgid=,etime=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout.split()
    except ProcessLookupError:
        return False
    except (OSError, OverflowError, subprocess.SubprocessError):
        return None
    if len(out) != 2:
        return None
    if out[0] != str(pid):
        return False
    days, _, clock = out[1].rpartition("-")
    age = int(days or 0) * 86400
    for unit, part in zip((1, 60, 3600), reversed(clock.split(":"))):
        age += unit * int(part)
    return time.time() - age  # 회차가 시작된 시각이 아니라 지금 시각: 앞 단계가 오래 걸리면 (채널 시간 초과) 어긋남


def _still_running(row: dict) -> bool | None:
    """DB 에 적힌 pid 가 정말 그 실행인지: 묶음의 우두머리이고 시작 시각이 맞음. 확인하지 못하면 None.
    명령은 안 봄: 스크립트가 exec 로 바꿀 수 있음."""
    if not row["pid"] or not row["started_at"]:
        return False
    born = _born(int(row["pid"]))
    return abs(born - row["started_at"]) < 60 if born else born


def execute(conn: sqlite3.Connection, ch, pin: Pin, reply_to_ext: str | None, log=_log, clock=time.time) -> str:
    """코드를 받은 요청을 실행하고 결과를 승인 전용 대화와 등록한 세션에 알림. 끝난 상태.
    실행 직전에 원래 파일을 다시 읽어 알림 때 고정한 sha256 과 다르면 실행하지 않음 (등록 뒤 고친 것).
    실행: `#!` 의 실행기를 직접 띄우고 고정한 바이트를 파이프(/dev/fd/N)로 넘김. 실행할 내용이 파일로 놓이지 않아서
    확인 뒤·실행 중에 다른 프로세스가 바꾸거나 덧붙일 수 없음."""
    global _slot
    with _lock:  # 코드를 받을 때 잡은 자리가 그대로일 때만 (늦게 뜬 스레드가 자리를 비운 뒤 실행하지 않게)
        slot = _slot if _slot is not None and _slot.id == pin.id and not _slot.started else None
        if slot:
            slot.started = True
    with conn:
        begun = slot is not None and conn.execute(
            "UPDATE user_run SET started_at = ? WHERE id = ? AND state = 'running' AND started_at IS NULL",
            (clock(), pin.id)).rowcount == 1
    if not begun:
        log(f"run #{pin.id}: 실행 안 함 (자리가 없거나 이미 닫힌 요청)")
        with _lock:
            if slot is not None and _slot is slot:
                _slot = None
        return "error"
    folder = runs_dir() / pin.id
    out_fd, output, staging = None, None, None

    def say(text: str) -> None:
        _post_or_keep(conn, ch, clock(), log, pin.id, pin.thread_ref, text, reply_to_ext)

    def tell(what: str) -> None:
        target = reader(conn, pin.requester)  # 다시 받은 요청은 등록한 세션이 이미 끝났을 수 있음
        with conn:
            _tell(conn, target, pin.id, what, clock(), wake=True)

    try:
        cfg, why = load(conn, pin.channel)
        try:
            if cfg is None:
                raise ValueError(t("원격 실행이 꺼짐 ({why})", why=why))
            p, _, sha = inspect(cfg, pin.path)
            if str(p) != pin.path or not hmac.compare_digest(sha, pin.sha256):
                raise ValueError(t("등록 뒤 파일이 바뀜 (등록 sha256 {old} → 지금 {new})", old=pin.sha256[:16], new=sha[:16]))
            if not hmac.compare_digest(hashlib.sha256(pin.content).hexdigest(), pin.sha256):
                raise ValueError(t("등록 뒤 파일이 바뀜 (등록 sha256 {old} → 지금 {new})", old=pin.sha256[:16], new="?"))
            argv = interpreter(pin.content)
            if pin.env is not None:  # M7: 프로필 개정 → 도우미 복사·재해시 → 실행기·표준 라이브러리를 실행 바로 전에 다시 확인
                prof = pin.env.profile
                if runprofile.current(conn, prof.name, prof.revision, prof.digest) is None:
                    raise ValueError(t("실행 프로필 {name} 이 승인 뒤 바뀜 (개정 {rev}) → 다시 등록 필요", name=prof.name,
                                       rev=prof.revision))
                staging = runprofile.stage(pin.env)
                runprofile.verify(pin.env, argv[0])
                argv = [prof.python, "-I", "-S", "-B"]
        except (ValueError, OSError) as e:
            _finish(conn, pin, "refused", clock(), error=str(e))
            say(t("🚫 #{id} 실행 안 함: {why}", id=pin.id, why=e))
            tell(t("실행 안 됨 — {why} (사용자가 거부한 것은 아님) → 원인을 고친 뒤 다시 등록", why=e))
            log(f"run #{pin.id} → refused: {e}")
            return "refused"
        started = clock()
        relay = None
        try:
            out_fd, output = _new_file(folder, "output.log")
            relay = _Relay(pin.content, out_fd)
            proc = subprocess.Popen([*argv, f"/dev/fd/{relay.script}"], pass_fds=(relay.script,), cwd=str(Path(pin.path).parent),
                                    env=child_env(pin, staging), stdin=subprocess.DEVNULL, stdout=relay.out, stderr=subprocess.STDOUT,
                                    start_new_session=True)
        except OSError as e:
            if relay:
                relay.close()
            _finish(conn, pin, "error", clock(), error=str(e), output=output)
            say(t("⚠️ #{id} 실행 못 함: {why}", id=pin.id, why=e))
            tell(t("실행 안 됨 — {why} (사용자가 거부한 것은 아님) → 원인을 고친 뒤 다시 등록", why=e))
            log(f"run #{pin.id} → error: {e}")
            return "error"
        relay.close()
        with _lock:
            slot.proc = proc
        with conn:
            conn.execute("UPDATE user_run SET pid = ?, output_path = ? WHERE id = ?", (proc.pid, str(output), pin.id))
        log(f"run #{pin.id} 실행: {pin.path} sha256 {pin.sha256[:16]} pid {proc.pid}")
        timed_out = False
        try:
            code = proc.wait(cfg.timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill(proc, signal.SIGTERM)
            try:
                proc.wait(KILL_WAIT)
            except subprocess.TimeoutExpired:
                pass
        if timed_out or slot.stopped:  # 멈추게 한 실행: 묶음에 남은 자식까지 끝냄 (스스로 끝난 실행의 자식은 그대로 둠)
            _kill(proc, signal.SIGKILL)
            code = proc.wait()
        elapsed = clock() - started
        sec = _dur(elapsed) if elapsed >= 120 else f"{elapsed:.1f}s"
        if timed_out:
            state, line = "timeout", t("⏱ #{id} 제한 시간({limit}) 넘어 중단 · {sec}", id=pin.id, limit=_dur(cfg.timeout), sec=sec)
        elif slot.stopped and code != 0:
            state, line = "stopped", t("⏹ #{id} 사용자가 중단 · {sec}", id=pin.id, sec=sec)
        elif relay.broken():
            state, line = "lost", t("⚠️ #{id} 결과를 모름 · 전달 프로세스가 죽어 중간에 멈췄을 수 있음 → 실제로 됐는지 확인 · {sec}", id=pin.id, sec=sec)
        elif code == 0:
            state, line = "done", t("✅ #{id} 끝남 · 종료 코드 0 · {sec}", id=pin.id, sec=sec)
        else:
            state, line = "failed", t("❌ #{id} 실패 · 종료 코드 {code} · {sec}", id=pin.id, code=code, sec=sec)
        line += f" · `{_plain(_clean(Path(pin.path).name, 60))}`"  # 잠금 화면에서도 무엇의 결과인지 보이게
        _finish(conn, pin, state, clock(), exit_code=None if state == "lost" else code, output=output)
        # 출력은 전달 프로세스에게서 파이프로 받은 것 (기록 파일은 다른 프로세스가 덧붙일 수 있어 다시 읽지 않음)
        shown = tail_text(relay.tail(OUTPUT_WAIT)) or t("(출력 없음)")
        where = t("전체 출력: `{log}`", log=_plain(str(output)))
        if relay.thread.is_alive():  # 남은 자식이 파이프를 쥐고 있거나 전달이 멈춤
            where += t(" (출력이 더 있을 수 있음)")
        try:
            many = crowd(ch, pin.thread_ref)
        except ChannelError as e:  # 지금 끊김: 출력까지 남겨 두고, 다시 보낼 때 인원을 확인함
            log(f"run #{pin.id}: {e}")
            many = None
            _keep(conn, clock(), pin.id, pin.thread_ref, "\n".join([line, _fence(shown), where]), reply_to_ext)
        else:
            if not many:
                say("\n".join([line, _fence(shown), where]))
        if many:  # 알린 뒤 대화에 다른 사람이 들어옴 → 출력은 올리지 않음
            say("\n".join([line, t("출력은 올리지 않음: {why}", why=many), where]))
        approved = t("사용자가 승인해 실행함: {result}", result=line) if pin.confirmed \
            else t("Top 버튼으로 승인돼 실행함 (누가 눌렀는지는 확인 안 됨): {result}", result=line)
        if pin.tell_output:
            tell(approved + "\n" + t("출력 끝부분:\n{tail}\n전체 출력: {log}", tail=shown[-1200:], log=output))
        else:
            tell(approved + "\n" + t("(출력은 이 세션에 보내지 않음: --no-output 으로 등록함)"))
        log(f"run #{pin.id} → {state} (exit {code})")
        return state
    finally:
        if out_fd is not None:
            os.close(out_fd)
        if staging is not None:  # M7: 끝났거나 중간에 멈춘 실행 모두
            import shutil
            shutil.rmtree(staging, ignore_errors=True)
        with _lock:
            if _slot is slot:
                _slot = None


def _run_thread(channel: str, pin: Pin, reply_to_ext: str | None, log) -> None:
    global _slot
    try:
        from stoner import channels
        conn = store.connect()
        execute(conn, channels.get(channel, conn), pin, reply_to_ext, log)
    except Exception as e:  # 실행 스레드가 죽어도 listen 은 계속 돎
        log(f"run #{pin.id} error: {type(e).__name__}: {e}")
        with _lock:
            if _slot and _slot.id == pin.id:
                _slot = None


def start_claimed(channel: str, done, log=_log) -> None:
    """받기 한 회차(ingress.step) 뒤: 이번에 코드가 맞은 요청을 실행 스레드로 넘김. 넘겨받는 것은 메모리의 Pin 뿐."""
    for m, r in done:
        pin = getattr(r, "run", None)
        if isinstance(pin, Pin):  # 버튼으로 승인했으면 결과를 그 버튼 글에 답장으로
            reply_to = m.reply_to_ext if m.callback_id else m.external_id
            threading.Thread(target=_run_thread, args=(channel, pin, reply_to, log), daemon=True).start()


# ---------- 설정 승인 (터미널) ----------

def at_terminal() -> bool:
    """입력·출력·오류가 모두 터미널에 붙어 있음 (파이프·파일로 돌린 호출은 아님)."""
    return all(f is not None and f.isatty() for f in (sys.stdin, sys.stdout, sys.stderr))


def confirm(key: str, value: str) -> bool:
    """run_* 설정 값을 승인 기록으로 남겨도 되는지: 터미널에서 값을 보여 주고 화면의 숫자를 따라 치게 함.
    터미널이 아니거나 입력이 없거나 틀리면 False.
    실수와 단순한 주입(파이프·`script` 로 감싼 호출)을 막는 정도임: 같은 사용자 권한으로 pty 를 직접 다루거나 실제 터미널에
    키를 넣는 프로세스는 통과할 수 있음 (규격의 한계)."""
    if not at_terminal():
        return False
    number = f"{secrets.randbelow(10 ** 4):04d}"
    print(f"{key} = {value or '-'}")
    try:
        typed = input(t("이 값으로 원격 실행 설정을 승인하려면 {number} 입력: ", number=number))
    except (EOFError, KeyboardInterrupt, OSError):
        return False
    return hmac.compare_digest(typed.strip().encode(), number.encode())


def forget_approval(conn: sqlite3.Connection, key: str) -> None:
    """승인 기록을 지움 (같은 값을 터미널 없이 다시 넣어도 승인으로 보지 않게). 기다리던 터미널 승인(대기 표지)도 무효.
    커밋은 부른 쪽."""
    conn.execute("DELETE FROM setting WHERE key IN (?, ?)", (f"{key}_approved", f"{key}_approval_pending"))


def approve_at_terminal(conn: sqlite3.Connection, key: str, value: str) -> bool:
    """터미널 숫자 확인(confirm)으로 지금 값(value)을 승인. 숫자를 기다리는 동안 DB 쓰기 잠금을 잡지 않음 (#152 리뷰와 같은
    방식, guard_exception.approve_at_terminal): 지금까지의 변경(새 값·이전 승인 무효화)과 대기 표지를 먼저 커밋하고, 입력 뒤
    짧은 트랜잭션에서 값과 대기 표지(그 사이 값을 다시 쓰면 forget_approval 이 지움 = 변경 세대)가 그대로일 때만 승인."""
    pending = f"{key}_approval_pending"
    token = secrets.token_hex(8)
    with conn:  # 부른 쪽의 트랜잭션(새 값·forget_approval)까지 함께 커밋
        store.set_setting(conn, pending, token)
    if not confirm(key, value):
        return False
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        same = store.get_setting(conn, key, None) == value and store.get_setting(conn, pending, "") == token
        if same:
            store.approve_setting(conn, key)
            conn.execute("DELETE FROM setting WHERE key = ?", (pending,))
    return same


# ---------- CLI ----------

def status_line(conn: sqlite3.Connection) -> str:
    cfg, why = load(conn)
    if cfg is None:
        return t("원격 실행: 쓸 수 없음 — {why}", why=why)
    return t("원격 실행: 켜짐 · 승인 대화 {chat} · 폴더 {dirs} · 승인 사용자 {users}", chat=f"{cfg.channel}:{cfg.chat}",
             dirs=", ".join(map(str, cfg.dirs)), users=", ".join(sorted(cfg.users)))


def _line(r: dict) -> str:
    when = time.strftime("%m-%d %H:%M", time.localtime(r["created_at"]))
    result = "" if r["exit_code"] is None else f" exit {r['exit_code']}"
    return f"#{r['id']} {when} [{r['state']}{result}] {r['path']}  sha256 {r['sha256'][:16]}  ← {r['requester'][:8]}"


def add_parser(sub, duration) -> None:
    rn = sub.add_parser("run", help=t("사용자 승인 원격 실행: 스크립트를 등록하면 사용자가 채널의 승인 전용 대화에 코드를 입력해야 "
                                      "stoner listen 이 실행 (모델을 거치지 않음)"))
    rs = rn.add_subparsers(dest="run_cmd", required=True)
    rq = rs.add_parser("request", help=t("스크립트 등록 (실행은 사용자 승인 뒤 listen 이 함)"))
    rq.add_argument("path", help=t("허용 폴더(run_dirs) 안의 스크립트 경로"))
    rq.add_argument("--summary", required=True, help=t("무엇을 왜 실행하는지 한 줄 (채널에 '에이전트가 쓴 요약' 으로 보임)"))
    rq.add_argument("--ttl", type=duration, metavar="30m", help=t("요청 유효 시간 (예: 30m, 설정 run_ttl_sec 보다 길게는 안 됨)"))
    rq.add_argument("--no-output", action="store_true",
                    help=t("결과(종료 코드)만 이 세션에 알리고 출력은 보내지 않음 (출력에 비밀값이 나올 수 있을 때)"))
    rq.add_argument("--from", dest="sender", help=t("등록하는 세션 ID (기본: 현재 세션)"))
    rq.add_argument("--replaces", action="append", default=[], metavar="ID",
                    help=t("이 요청으로 바뀌는 앞 요청을 거둠 (여러 번). 만료된 것도 사용자가 다시 받을 수 없게 됨"))
    rq.add_argument("--profile", metavar="NAME", help=t("실행 프로필로 실행기·도우미·표준 라이브러리를 고정해 등록 (stoner run profile)"))
    pf = rs.add_parser("profile", help=t("실행 프로필: 로그인 환경 미리 보기·저장(터미널에서만)·되돌리기 전 정리"))
    ps = pf.add_subparsers(dest="profile_cmd", required=True)
    ps.add_parser("preview", help=t("이 셸의 환경에서 프로필에 넣을 수 있는 값 (값을 실행·저장하지 않음, 제외한 값은 이름만)"))
    sv = ps.add_parser("save", help=t("프로필 새 개정 저장 (터미널에서 숫자를 따라 쳐야 함)"))
    sv.add_argument("name")
    sv.add_argument("--python", required=True, help=t("Python 3.12 실행기 절대 경로 (venv·uv 아님)"))
    sv.add_argument("--dir", dest="dirs", action="append", default=[], metavar="DIR",
                    help=t("도우미를 찾을 폴더 (여러 번, 예: /opt/homebrew/bin)"))
    sv.add_argument("--locale", action="append", default=[], metavar="KEY=VALUE",
                    help=t("넘길 언어 설정 (여러 번, LANG·LC_*). 없으면 이 셸의 값"))
    ps.add_parser("list", help=t("프로필 목록 (이름마다 마지막 개정)"))
    ps.add_parser("drain", help=t("프로필로 등록한 열린 요청을 모두 취소 (M7 이전 버전으로 되돌리기 전)"))
    ls = rs.add_parser("list", help=t("실행 요청 목록 (열린 것, --all 은 끝난 것까지)"))
    ls.add_argument("--all", action="store_true", help=t("끝난 요청까지"))
    sh = rs.add_parser("show", help=t("요청 한 건 상세 (상태·승인·결과·출력 끝부분)"))
    sh.add_argument("id")
    cn = rs.add_parser("cancel", help=t("더는 필요 없는 요청 거두기: 열린 것은 취소, 만료된 것은 사용자가 다시 받을 수 없게 함"))
    cn.add_argument("id")
    cn.add_argument("--from", dest="sender", help=t("거두는 세션 ID (기본: 현재 세션)"))
    cn.add_argument("--why", help=t("거두는 이유 한 줄 (기록에 남음)"))


def replace(conn: sqlite3.Connection, ids: list[str], now: float, by: str) -> list[str]:
    """새 요청이 대신하는 앞 요청들을 거둠 (등록과 같은 트랜잭션). 화면에 보일 줄들. 모르는 ID 면 ValueError."""
    from stoner import rerun
    out = []
    for run_id in (i.lstrip("#") for i in ids):
        if not _rows(conn, "id = ?", (run_id,)):
            raise ValueError(t("실행 요청 #{id} 없음", id=run_id))
        done = rerun.drop(conn, run_id, now, by, t("새 요청으로 바뀜"))
        out += [t("#{id} 거둠 (새 요청으로 바뀜)", id=i) for i in done] or [t("#{id} 거둘 것이 없음 (이미 실행 중이거나 끝났거나, 다시 받을 수 있는 시간이 지남)", id=run_id)]
    return out


def drain(conn: sqlite3.Connection, now: float) -> list[str]:
    """M7 되돌리기 전: 프로필로 등록한 열린 요청을 모두 취소 (옛 runner 는 프로필을 모르고 기본 환경으로 실행하므로). 커밋은 부른 쪽."""
    marks = ",".join("?" * len(OPEN))
    ids = [r[0] for r in conn.execute(f"SELECT id FROM user_run WHERE state IN ({marks}) AND (run_env IS NOT NULL OR "
                                      "run_env_revision IS NOT NULL OR run_env_digest IS NOT NULL) ORDER BY created_at", OPEN)]
    return [run_id for run_id in ids
            if cancel(conn, run_id, now, t("실행 프로필 정리 (되돌리기 전 stoner run profile drain)"), tell=True, source="cli")]


def profile_main(conn: sqlite3.Connection, args, now: float) -> None:
    if args.profile_cmd == "preview":
        shown = runprofile.preview(os.environ)
        print(t("도우미 폴더 후보 (PATH, 시스템 폴더 제외):"))
        print("\n".join(f"  {d}" for d in shown["dirs"]) or "  -")
        print(t("언어 설정:") + " " + (", ".join(f"{k}={v}" for k, v in shown["locale"].items()) or "-"))
        if shown["excluded"]:
            print(t("넣지 않는 값 (이름만):"))
            print("\n".join(f"  {why}" for why in shown["excluded"].values()))
        print(t("저장: stoner run profile save <이름> --python <python3.12 절대 경로> --dir <폴더> (터미널에서)"))
    elif args.profile_cmd == "save":
        if not at_terminal():
            raise SystemExit(t("프로필 저장은 터미널에서만 (run 설정과 같음)"))
        locale = {}
        for item in args.locale:
            key, sep, value = item.partition("=")
            if not sep:
                raise SystemExit(t("--locale 은 KEY=VALUE"))
            locale[key] = value
        if not args.locale:
            locale = runprofile.preview(os.environ)["locale"]
        try:
            runprofile._platform()
            python = runprofile.python_path(args.python)
            dirs = runprofile._dirs(args.dirs)
            locale = runprofile._locale(locale)
        except ValueError as e:
            raise SystemExit(str(e))
        shown = f"python={python} dirs={':'.join(dirs) or '-'} locale={','.join(f'{k}={v}' for k, v in locale.items()) or '-'}"
        if not confirm(f"run profile {args.name}", shown):
            raise SystemExit(t("승인하지 않아 저장하지 않음"))
        try:
            with conn:
                saved = runprofile.save(conn, args.name, str(python), dirs, locale, now)
        except ValueError as e:
            raise SystemExit(str(e))
        print(t("프로필 {name} 개정 {rev} 저장 (digest {digest}). 등록: stoner run request <스크립트> --profile {name}",
                name=saved.name, rev=saved.revision, digest=saved.digest[:16]))
    elif args.profile_cmd == "list":
        rows = runprofile.listing(conn)
        print("\n".join(f"{p.name} r{p.revision} {p.digest[:16]} python={p.python} dirs={':'.join(p.dirs) or '-'}"
                        for p in rows) or t("실행 프로필 없음"))
    elif args.profile_cmd == "drain":
        with conn:
            ids = drain(conn, now)
        print(t("프로필로 등록한 열린 요청 {n}건 취소: {ids}", n=len(ids), ids=", ".join(f"#{i}" for i in ids) or "-"))


def main(args) -> None:
    conn = store.connect()
    now = time.time()
    if args.run_cmd == "request":
        sender = args.sender or os.environ.get("CLAUDE_CODE_SESSION_ID") or "user"
        try:
            with conn:  # 등록이 안 되면 앞 요청도 거두지 않음
                notes = replace(conn, args.replaces, now, sender)
                run_id = request(conn, args.path, args.summary, sender, now, args.ttl, tell_output=not args.no_output,
                                 profile=args.profile)
        except ValueError as e:
            raise SystemExit(str(e))
        print("\n".join(notes), end="\n" if notes else "")
        expires = conn.execute("SELECT expires_at FROM user_run WHERE id = ?", (run_id,)).fetchone()[0]
        when = time.strftime("%m-%d %H:%M", time.localtime(expires))
        if args.ttl and expires < now + args.ttl - 1:  # 설정보다 길게 부탁함 (또는 이미 열린 같은 요청)
            print(t("⚠️ --ttl {asked} 대신 {left} 뒤인 {when} 에 만료됨 (설정 run_ttl_sec {limit} 보다 길게는 안 됨. 같은 내용의 열린 요청이면 그 만료 그대로)",
                    asked=_span(args.ttl), left=_span(expires - now), when=when, limit=_span(_num(conn, TTL_KEY, TTL, TTL_MIN, TTL_MAX))))
        else:
            print(t("만료: {when} ({left} 뒤)", when=when, left=_span(expires - now)))
        print(t("#{id} 등록함. stoner listen 이 승인 전용 대화에 내용과 코드를 올림 — 실행은 사용자가 그 대화에 코드를 입력해야만 됨 "
                "(에이전트는 코드를 볼 수 없고 실행을 시작할 수 없음). 결과는 이 세션으로 알려 줌", id=run_id))
    elif args.run_cmd == "profile":
        profile_main(conn, args, now)
    elif args.run_cmd == "list":
        print(status_line(conn))
        rows = _rows(conn, "1 = 1 ORDER BY created_at DESC LIMIT 50" if args.all
                     else "state IN ('requested', 'announced', 'running') ORDER BY created_at DESC")
        print("\n".join(map(_line, rows)) or t("실행 요청 없음"))
    elif args.run_cmd == "show":
        rows = _rows(conn, "id = ?", (args.id.lstrip("#"),))
        if not rows:
            raise SystemExit(t("실행 요청 #{id} 없음", id=args.id.lstrip("#")))
        r = rows[0]
        print(_line(r))
        for key in ("summary", "sha256", "expires_at", "announced_at", "approved_by", "approved_at", "approved_ext",
                    "started_at", "finished_at", "pid", "exit_code", "error", "output_path"):
            value = r[key]
            if value is None:
                continue
            if key.endswith("_at"):
                value = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(value))
            print(f"  {key}: {value}")
        if r["output_path"] and (shown := tail(Path(r["output_path"]))):
            print(shown)
    elif args.run_cmd == "cancel":
        from stoner import rerun
        with conn:
            done = rerun.drop(conn, args.id, now, args.sender or os.environ.get("CLAUDE_CODE_SESSION_ID") or "user", _clean(args.why or "") or None)
        if not done:
            raise SystemExit(t("#{id} 거둘 것이 없음 (이미 실행 중이거나 끝났거나, 다시 받을 수 있는 시간이 지남)", id=args.id.lstrip("#")))
        print("\n".join(t("#{id} 취소함", id=i) for i in done))
