import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

from stoner import account, adapters, agents, assignment, classify, external, failover, gc, git_scan, guard, hook, hooks_install, i18n, incident, install, journal, lanes, mailbox, memo, nudge, report, shared, snapshot, store, tasks, titles, trail, userrun, waittab, watchdog
from stoner.agentnet import inbox as net_inbox
from stoner import engine_capabilities, engine_contract, model_policy
from stoner import guard_exception as exception_mod
from stoner import lease_failover
from stoner import scope as scope_mod
from stoner import workapprove
from stoner import sync as sync_mod

_EN = {
    "소식함 켜기 (on | off, 기본 off)": "Enable news digest (on | off, default off)",
    "소식함 요약 명령 (기본 claude -p --model sonnet)": "News command (default claude -p --model sonnet)",
    "권한 생략 모드: auto(기본, 승인된 폴더에서 자동) | explicit(--bypass 를 쓸 때만)":
        "worker permission mode: auto (default, automatic in approved directories) | explicit (requires --bypass)",
    "승인된 폴더에서 이 작업 세션의 권한 확인을 생략 (--to new)":
        "skip permission prompts for this worker in an approved directory (--to new)",
    "새 작업 세션 기본 엔진: claude(기본) | codex": "default engine for new working sessions: claude (default) | codex",
    "원래 작업 폴더에서 종료된 Codex 또는 Claude dispatcher 재개":
        "Resume the stopped Codex or Claude dispatcher from its original directory",
    "새 작업 세션 기본 모델 (비우면 엔진 기본값)": "default worker model (otherwise the engine default)",
    "--light 작업 세션 엔진: claude | codex (비우면 worker_engine)":
        "engine for --light workers: claude | codex (otherwise worker_engine)",
    "--light 작업 세션 모델 (비우면 같은 엔진의 기본 설정 사용)":
        "model for --light workers (otherwise defaults for the same engine)",
    "--to new에 가벼운 작업 세션 설정 사용": "use the light working-session settings for --to new",
    "{key}={value} 는 승인이 필요 없음": "{key}={value} needs no approval",
    "승인 안 함 (에이전트 세션·스크립트가 아닌 터미널에서 화면의 숫자를 입력해야 함)":
        "not approved (type the number shown, in a terminal that is not an agent session or script)",
    "{key} 저장. 승인 안 됨 → 사람이 터미널에서 stoner config approve {key}":
        "{key} saved. Not approved → a person runs stoner config approve {key} in a terminal",
    "guard Bash 판정기: legacy(기본) · table(M4 판정 표, 검색어·메시지 글은 묻지 않음, 터미널 승인 필요)":
        "guard Bash evaluator: legacy (default), table (M4 policy table; searches and message text do not prompt; "
        "needs terminal approval)",
    "guard 확인 한 번 건너뛰기 요청 (승인 전용 대화에서 사람이 승인해야 만들어짐)":
        "request skipping one guard check (created only when a person approves it in the approval conversation)",
    "지금 폴더에서 이 명령의 guard 확인을 10분 안에 한 번 건너뛰게 해 달라고 요청":
        "ask to skip the guard check for this command in the current folder once within 10 minutes",
    "확인이 뜬 명령 그대로": "the exact command that was checked",
    "내가 만든 일회 승인 요청 관리": "manage one-time approval requests you made",
    "일회 승인 요청을 거둠 (카드가 열려 있거나 승인 뒤 실행 전일 때, 요청한 세션만)":
        "withdraw a one-time approval request (while its card is open or approved but not run yet; requester only)",
    "요청 ID (거부 문구 끝의 '일회 승인 요청 #<ID>')": "request ID (the 'one-time approval request #<ID>' in the refusal)",
    "요청한 세션 ID (기본: 지금 세션)": "requesting session ID (default: this session)",
    "일회 승인 요청 #{id} 취소함 (listen 이 카드를 무효로 고치고 실행하지 않음)":
        "one-time approval request #{id} canceled (listen voids its card and does not run it)",
    "일회 예외 요청 #{id}: 승인 전용 대화에서 사용자가 10분 안에 승인하면 이 명령의 guard 확인을 한 번 건너뜀":
        "one-time exception request #{id}: if the user approves it in the approval conversation within 10 minutes, "
        "the guard check for this command is skipped once",
    "Claude 읽기 전용 판정: allow(기본) · quiet(Claude 에 맡김) · off(끔)":
        "Claude read-only decisions: allow (default), quiet (defer to Claude), off",
    "승인 원장 전환 gate 의 누락률을 셀 최근 기간 (일, 기본 7)":
        "recent period the approval-ledger switch gate counts the missing-event rate over (days, default 7)",
    "메모 없음": "no memos", "메모 남기기·보기. 'stoner memo --title 제목 내용' 으로 남기고, 인자 없이 열린 메모 목록":
        "leave or list memos. 'stoner memo --title <title> <text>' to leave one; no arguments lists open memos",
    "남길 내용 (없으면 목록)": "text to leave (lists memos when empty)",
    "남길 때: 이 티켓에 붙임 (없으면 지금 worktree 의 티켓) / 볼 때: 이 티켓 메모만":
        "when leaving: attach to this ticket (default: the current worktree's) / when listing: only this ticket",
    "메모 끝냄": "mark a memo done", "메모 내용을 새 내용으로 바꿈": "replace a memo's text", "끝낸 메모 되돌림 (승인 메모는 --source 새 근거 필요)": "reopen a done memo (an approval needs a new --source)", "끝낸 메모도 보기": "include done memos",
    "메모 한 건 전체를 줄바꿈 그대로 보기": "show one memo in full, line breaks kept",
    "남길 때: 대화를 보고 사용자를 위해 남기는 메모로 표시 (top 의 사용자 메모)":
        "when leaving: mark it as left for the user from the conversation (a user memo in top)",
    "메모 종류 (볼 때: 이 종류만). approved 는 --source 필수": "memo kind (when listing: only this kind). approved needs --source",
    "근거 메시지 ID (approved 는 사용자가 채널로 보낸 메시지여야 함)":
        "source message ID (for approved, a message the user sent on a channel)",
    "이때까지 유효 (2026-11-22 또는 24h·3d), 지나면 만료": "valid until (2026-11-22 or 24h·3d); expires after",
    "열린 메모를 종류별로 보기 (만료된 승인 표시)": "list open memos grouped by kind (marks expired approvals)",
    "며칠(기본 7) 넘게 그대로인 PENDING 메모를 오래된 순으로 보기 (닫지는 않음)": (
        "list pending memos unchanged for more than DAYS (default 7), oldest first (never closes them)"),
    "--until 형식: 2026-11-22 또는 24h·3d": "--until format: 2026-11-22 or 24h·3d",
    "내용으로 찾기": "search by text","남기는 세션 ID (Claude 는 자동, Codex 는 세션 시작 때 받은 ID)":
        "session leaving the memo (automatic for Claude; for Codex, the ID given at session start)",
    "지난 대화 세션 찾기 (세션 제목 + 사용자가 직접 쓴 말 + 에이전트 답변)": "find past conversation sessions (session title + what the user typed + agent replies)",
    "찾을 낱말 (모두 포함한 대화만, a|b 는 둘 중 하나)": "words to find (only conversations containing all of them, a|b means either)",
    "최근 며칠 안에 바뀐 대화만": "only conversations changed in the last N days",
    "운영 기준 저장함": "production rules saved", "  (추정)": "  (guessed)",
    "새 레포 운영 기준 추정: {repos} → stoner prod-branch 로 확인": "guessed production rule for new repos: {repos} → check with stoner prod-branch",
    "레포별 운영 기준 보기·고치기 (↑↓ 레포 · ←→ 값). 인자로 바로 지정도 됨": "view·edit production rule per repo (↑↓ repo · ←→ value), or pass REPO VALUE",
    "prod·main 등 브랜치 이름 / title (PR 제목에 PROD) / - (운영 없음)": "branch name like prod·main / title (PROD in PR title) / - (no production)",
    "레포별 운영 기준을 추정했음. Enter 를 누르면 확인·수정 화면을 엶 (↑↓ 레포 · ←→ 값) ": "guessed the production rule per repo. Press Enter to review (↑↓ repo · ←→ value) ",
    "하위 명령처럼 보이는 낱말도 메모로 저장": "save literal memo text, including a subcommand word",
    "--title 은 메모를 남기거나 고칠 때만 사용": "--title is for creating or editing a memo",
    "메모 제목 한 줄 (생략하면 내용의 첫 줄)": "one-line memo title (defaults to the first line of the text)",
    "메모 내용이 비어 있음": "memo text is empty",
    "--text 와 위치 인자 중 하나로 메모 내용 지정": "supply memo text either positionally or with --text",
    "전송 실패: {reason}": "send failed: {reason}",
    "--explain 은 --to new 를 지원하지 않음": "--explain does not support --to new",
    "보내면: {verdict} (capability_routing={mode}, 명시 대상 {explicit})":
        "on send: {verdict} (capability_routing={mode}, explicit targets {explicit})",
    "답장에 선택지 첨부 (question·options)": "attach structured choices to a reply (question and options)",
    "--json 은 --explain 과 함께만": "--json works only with --explain",
    "--reassign 은 --kind handoff 에만": "--reassign works only with --kind handoff",
    "--supersedes 는 --kind handoff 에만": "--supersedes works only with --kind handoff",
    "--follow-up 은 --kind handoff 에만": "--follow-up works only with --kind handoff",
    "--follow-up 은 이미 할 일을 맡은 session:<id> 에만 (--to new 와 같이 못 씀)":
        "--follow-up works only with a session:<id> that already holds the task (not with --to new)",
    "받는 세션이 이미 맡은 할 일 번호: 이 handoff 를 새 할 일이 아니라 그 할 일의 후속 지시(멈춤·안내·추가 지시)로 붙임 — 새 할 일 "
    "줄·배정·lease 없음, 받는 화면에 '할 일 #N 의 후속 지시'. handoff 만, 지금 dispatcher 세션에서 session:<id> 하나에만. 없으면 "
    "dispatcher handoff 는 새 할 일":
        "task number the receiving session already holds: attach this handoff to that task as a follow-up (stop, a "
        "pointer, more detail) instead of a new task. No task row, assignment or lease of its own; the receiver sees "
        "'follow-up for task #N'. Handoff only, from the current dispatcher session, to one session:<id>. Without it "
        "a dispatcher handoff is a new task",
    "--supersedes 는 작업 폴더 밖 기동(일회 승인 카드)과 함께 쓸 수 없음 — 승인 카드를 만들지 않음. 작업 폴더 안에서 띄우거나 "
    "--supersedes 없이 보낸 뒤 옛 할 일을 따로 닫을 것":
        "--supersedes cannot be combined with a launch outside the work root (one-time approval card); no card was made. "
        "Launch inside the work root, or send without --supersedes and close the old task separately",
    "이 handoff 가 대체하는 옛 할 일 번호 (handoff 만, 지금 dispatcher 세션에서만, 여러 번). 옛 할 일은 '대체됨'(declined)으로 "
    "닫히고 배정이 끝나 assignment_failover 가 다시 띄우지 않음. 같은 사용자 원문을 다른 세션에 넘겨 이어 맡길 때는 --reassign":
        "task number this handoff supersedes (handoff only, current dispatcher session only, repeatable). The old task is "
        "closed as superseded (declined) and its assignment ends, so assignment_failover does not relaunch it. To move "
        "a task that cites the same user request to another session, use --reassign",
    "미리보기 (보내지 않음): {address} · 필요 능력 {required}": "preview (not sent): {address} · required {required}",
    "부족: {caps}": "missing: {caps}",
    "추천 대상: {target} · 다음: {action}": "suggested target: {target} · next: {action}",
    "대안: {ids}": "alternatives: {ids}",
    "보내지 않고 받을 세션·엔진 능력만 미리보기 (M8 explain-only)":
        "preview recipients and engine capabilities without sending (M8 explain-only)",
    "받을 세션에 필요한 능력 (wake·resume·ask 줄임 가능, 여러 번 가능). "
    "capability_routing 설정에 따라 경고(기본)·거절, --explain 이면 미리보기만":
        "capability the receiving session needs (short names wake, resume, ask; repeatable). Warns (default) or "
        "refuses per the capability_routing setting; with --explain only previews",
    "--explain 결과를 JSON 으로": "print the --explain result as JSON",
    "worktree·PR·Jira·에이전트 현황 조회 (읽기 전용)": "show worktree, PR, Jira and agent status (read-only)",
    "스캔 결과를 DB 에 반영 + 변경 이벤트 기록 + PR·Jira 변경 알림": "write scan results to the DB + record change events + notify on PR/Jira changes",
    "완료 작업 정리 (기본 dry-run)": "clean up finished work (dry-run by default)",
    "자동정리 대상 삭제 (git worktree remove, --force 없음)": "remove auto-clean targets (git worktree remove, no --force)",
    "확인필요 대상을 하나씩 물어보고 삭제": "ask about needs-review targets one by one and remove",
    "판단 필요 대상을 묶음별로 물어보고 삭제": "ask about items that need judgment by group and remove",
    "판단 필요 항목에 AI 의견 붙이기. AI 가 지워도 된다고 했고 잃을 것도 없는 항목은 정리 대상에 넣음. "
    "열린 에이전트 탭(cmux·herdr·Orca)도 판정해 --apply 면 '닫아도 됨'만 닫음":
        "attach AI opinions to items needing judgment; items the AI says to remove and that lose nothing join the cleanup. "
        "Also judges open agent tabs (cmux, herdr, Orca); with --apply only 'safe to close' tabs are closed",
    "{key} 저장. 터미널이 아니라 실행 전에 확인 필요 → stoner config approve {key}":
        "saved {key}. Not a terminal, so it must be reviewed before it runs → stoner config approve {key}",
    "{key} 저장. 승인 안 됨 → 터미널에서 stoner config approve {key}":
        "saved {key}. Not approved → run stoner config approve {key} in a terminal",
    "승인할 설정 아님: {key} ({keys})": "not a setting that needs approval: {key} ({keys})",
    "(승인됨)": "(approved)",
    "(승인됨 → 실제 {value})": "(approved → actually {value})",
    "(승인 안 됨 → 실제 {value})": "(not approved → actually {value})",
    "(승인 안 됨 → 쓰지 않음)": "(not approved → not used)",
    "(승인됨 → 실제 {value}: {why})": "(approved → actually {value}: {why})",
    "{key} 없음": "{key} is not set",
    "{key} 승인 안 됨": "{key} is not approved",
    "{key} 도구가 켜져 있음 (claude 는 --tools \"\")": "{key} has tools enabled (claude needs --tools \"\")",
    "config approve 는 터미널에서만 (에이전트·스크립트가 승인하지 못하게)":
        "config approve works only in a terminal (so agents and scripts cannot approve)",
    "이 명령을 실행해도 됨? [y/N] ": "OK to run this command? [y/N] ", "승인 안 함": "not approved", "{key} 승인": "approved {key}",
    "summarizer 없음 → AI 판단 생략. 설정: stoner config set summarizer '<명령>' (예: claude -p)":
        "no summarizer → skipping AI judgment. Configure with stoner config set summarizer '<command>' (e.g. claude -p)",
    "AI 판단 중: 판단 필요 {n}건 ({cmd})": "AI judging {n} items ({cmd})",
    "AI 판단 실패 → 의견 없이 보여 줌": "AI judgment failed → showing without opinions",
    "작업 현황 (DB 만 읽음, 즉시 응답)": "work status (reads the DB only, instant)",
    "살아 있는 에이전트 세션 목록 (MCP who 와 같음, 읽기만)": "live agent sessions (same as MCP who, read only)",
    "이 태그가 붙은 작업 단위에서 작업한 세션만": "only sessions that worked on a work unit with this tag",
    "특정 작업 단위 상세 (티켓 키)": "details for one work unit (ticket key)",
    "티켓 없는 작업만 (티켓화 대상)": "only work without a ticket (needs a ticket)",
    "이벤트 이력": "event history",
    "이벤트 이력 · 메시지 배달 기록(--msg·--delivery) · stoner 로그(--file)": "event history · message delivery records (--msg, --delivery) · stoner logs (--file)",
    "메시지 한 건의 배달 기록: 받는 세션 상태·배달·확인·깨우기 시도·발송·답장": "delivery record of one message: recipient state, delivery, ack, wake attempts, sending, replies",
    "최근 메시지의 배달 상태를 한 줄씩 (-n 건)": "delivery state of recent messages, one per line (-n rows)",
    "--delivery 를 이 세션(ID 앞부분)이 보내거나 받은 것만": "limit --delivery to messages this session (ID prefix) sent or received",
    "stoner 로그의 마지막 -n 줄 (비밀값 모양은 가림)": "last -n lines of a stoner log (secret-looking values hidden)",
    "--file 에서 이 글자가 든 줄만": "with --file, only lines containing this text",
    "메시지·배달 기록을 읽기 전용 SQL 로 조회 (SELECT 한 문장, 허용한 표만: --tables)": "query message and delivery records with read-only SQL (one SELECT, allowed tables only: --tables)",
    "읽을 수 있는 표와 열 보기": "list the readable tables and columns",
    "최대 행 수 (기본 200)": "maximum rows (default 200)",
    "시각 열을 숫자(unix 초) 그대로": "keep time columns as numbers (unix seconds)",
    "Claude Stop hook(asyncRewake) 대기자: 깨울 메시지가 오면 세션을 깨움": "Claude Stop hook (asyncRewake) waiter: wakes the session when a message arrives",
    "대기 중인 깨울 메시지를 herdr 로 다시 전달 시도": "retry delivering pending wake messages via herdr",
    "Claude 권한 확인·입력 대기 hook: 채널로 원격 해소할 내용을 기록":
        "Claude permission/input-wait hook: record what to answer remotely over the channel",
    "off 면 권한 확인·입력 대기를 채널로 안 보냄 (기본 on)": "off: do not send permission prompts or input waits to the channel (default on)",
    "buttons(기본): 버튼으로 답하는 권한 확인만 채널로 바로, 위험 작업·질문·알림은 dispatcher 를 거침 · on: 모두 거침 · off: 모두 바로":
        "buttons (default): permission prompts answered with buttons go straight to the channel; risky commands, questions and "
        "notices go via the dispatcher · on: everything goes via the dispatcher · off: everything goes straight",
    "remote_via_dispatcher on 일 때: 버튼으로 답하는 권한 확인을 dispatcher 가 이만큼(초) 보내지 않으면 stoner 가 대신 보냄 (기본 0 = 끔)":
        "with remote_via_dispatcher on: seconds after which stoner itself sends a permission prompt with buttons that the dispatcher has not sent (default 0 = off)",
    "dispatcher 가 넘겨받은 질문의 실제 내용·버튼을 이 글 아래에 붙임 (channel 주소만, 여러 번 가능)":
        "post the real details and buttons of an ask the dispatcher received under this message (channel addresses only, repeatable)",
    "권한 확인·질문 원격 해소 (dispatcher 용)": "remote answers to permission prompts and questions (for the dispatcher)",
    "사용자가 글로 한 답을 질문·입력 대기에 넘김 (권한 확인은 안 됨)":
        "forward the user's text answer to a question or input wait (not permission prompts)",
    "보기 번호·이름 또는 사용자가 쓴 말 그대로": "option number or name, or the user's exact words",
    "그 답이 담긴 사용자 채널 메시지 ID": "ID of the user's channel message holding that answer",
    "--stale 또는 세션 ID 중 하나만 지정": "provide --stale or session IDs",
    "끝난 탭의 닫기 후보와 안 닫는 이유 미리보기": "preview finished tabs that can close and why the others stay open",
    "열린 확인창 재알림 간격 (초, 기본 600, 0이면 끔)": "open prompt reminder delay (seconds, default 600, 0 disables)",
    "권한 확인 버튼 유효 시간 (초, 기본 600)": "how long permission buttons stay valid (seconds, default 600)",
    "stoner 가 띄운 Claude 작업 세션의 권한 확인을 hook 이 채널·웹 답을 기다려 직접 허용·거부하는 시간(초). "
    "지나면 평소 확인 창. 0 이면 끔 (기본 90)":
        "seconds the hook waits for a channel/web answer to allow or deny a permission prompt itself in Claude working "
        "sessions stoner started; after that the usual prompt shows. 0 turns it off (default 90)",
    "Claude PreToolUse hook: stoner 작업 세션의 권한 확인을 채널·웹 답으로 허용·거부":
        "Claude PreToolUse hook: allow or deny permission prompts of stoner working sessions from channel/web answers",
    "채널 원격 승인 세션 길이 (시간, 기본 8, 최대 24, 0이면 끔 — 그동안 위험 작업도 버튼)":
        "channel remote approval session length (hours, default 8, max 24, 0 = off; risky actions get buttons meanwhile)",
    "자리 비움 중 원격 허용 범위 safe(기본: 읽기·worktree 안 편집·읽기 전용 명령만)|legacy(위험 패턴만 거름)":
        "remote approvals while away: safe (default: reads, edits inside the worktree, read-only commands) | legacy (only risky patterns are refused)",
    "자리 비움 중 원격 허용할 읽기 전용 명령 추가 (쉼표로, 예: make lint)":
        "extra read-only commands that may be approved remotely while away (comma-separated, e.g. make lint)",
    "on 이면 자리 비움: 권한 확인을 채널 답으로 결정 (Telegram /away on|off)":
        "on: away mode, permission prompts are decided by your channel answer (Telegram /away on|off)",
    "MCP 서버 (stdio) — Claude·Codex 공통 에이전트 API": "MCP server (stdio) — agent API shared by Claude and Codex",
    "{flag} 는 웹 화면에서만 사용 가능": "{flag} is only available in web mode",
    "웹에서 변경과 메시지 전송 허용 (기본)": "Enable edits and message sending in the web dashboard (default)",
    "웹에서 변경과 메시지 전송을 막음": "Disable edits and message sending in the web dashboard",
    "브라우저에서 보기 (기본)": "Use the web dashboard (default)",
    "내 응답 먼저 열기 (--once 로 대기 목록만 출력)": "Open Needs you first (--once prints pending items only)",
    "--responses 는 --keys 또는 --once --write 와 함께 쓸 수 없음": "--responses does not support --keys or --once --write",
    "새 임시 Codex 대화와 함께 웹 열기": "Open a foreground dashboard with a new temporary Codex thread",
    "--codex 는 --read-only·--once·--keys 와 함께 쓸 수 없음": "--codex cannot be used with --read-only, --once or --keys",
    "터미널 화면으로 보기": "Use the terminal dashboard",
    "실행 중인 웹 화면 종료": "Stop running web dashboards",
    "--web-stop 은 --write·--read-only·--once·--keys 와 함께 쓸 수 없음":
        "--web-stop cannot be used with --write, --read-only, --once or --keys",
    "--web 은 --once·--keys 와 함께 쓸 수 없음": "--web cannot be used with --once or --keys",
    "--web 갱신 주기는 양수여야 함": "--web requires a positive interval",
    "현황 웹·터미널 화면 (주기 갱신)": "Web and terminal dashboards (auto-refresh)",
    "갱신 주기 초 (기본 5)": "refresh interval in seconds (default 5)",
    "한 화면만 출력하고 종료": "print one screen and exit",
    "터미널이 보내는 키 확인 (단축키가 안 먹을 때)": "show the keys your terminal sends (when shortcuts do not work)",
    "--once 출력 폭": "--once output width",
    "에이전트 hook 진입점 (stdin JSON)": "agent hook entry point (stdin JSON)",
    "Claude·Codex hook 설정에 stoner 추가 (기존 hook 유지)": "add stoner to the Claude/Codex hook config (existing hooks kept)",
    "launchd 로 주기 sync 등록 (PR·Jira 이벤트 감지)": "register periodic sync via launchd (detects PR/Jira events)",
    "초 (기본 600)": "seconds (default 600)",
    "Claude·Codex 에 stoner MCP 서버 등록": "register the stoner MCP server with Claude and Codex",
    "stoner 스킬을 ~/.claude/skills, ~/.codex/skills 에 링크": "link the stoner skill into ~/.claude/skills and ~/.codex/skills",
    "Codex 에서 stoner 도구(읽기 도구 + 작업 세션의 send·ack)를 승인 없이 쓰게 함. 이미 등록돼 있어도 빠진 도구만 더함":
        "let Codex use stoner tools (read-only tools plus send/ack for working sessions) without approval; "
        "adds only the missing ones, also when stoner is already registered",
    "묻지 않고 승인 설정을 건너뜀": "skip the approval setting without asking",
    "메시지 보내기 (stoner message v1)": "send a message (stoner message v1)",
    "해당 메시지를 보낸 세션에 답장 (자기가 보낸 메시지면 그 메시지의 받는 곳으로)":
        "reply to the session that sent this message (for your own message, to its recipient)",
    "기본: 현재 세션 ID, 없으면 user": "default: current session ID, else user",
    "받은 메시지 목록": "list received messages",
    "모든 메시지": "all messages",
    "이 기간 안에 온 것만 (예: 24h·90m·2d, 숫자만이면 시간). 주면 최대 500건":
        "only messages within this period (e.g. 24h, 90m, 2d; a bare number means hours). Up to 500 when given",
    "기간 형식: 24h·90m·2d": "period format: 24h, 90m, 2d",
    "메시지 확인 처리 (handoff 는 상태 변경 가능)": "acknowledge a message (handoff state can be changed)",
    "스캔: {root}  worktree {n}개  Jira {jira}": "scan: {root}  {n} worktrees  Jira {jira}",
    "조회 실패/생략 → 자동정리 판정 안 함": "lookup failed/skipped → no auto-clean verdicts",
    "PR 조회 실패: {repos} → 해당 레포는 자동정리 판정 안 함": "PR lookup failed: {repos} → no auto-clean verdicts for these repos",
    "[실행 중 에이전트] {n}": "[running agents] {n}",
    "[세션이 사용 중인 worktree] {n}  (hook 기록 기준)": "[worktrees in use by sessions] {n}  (from hook records)",
    "티켓 없는 worktree (기준 브랜치 제외): {n}개 → 티켓화 필요": "worktrees without ticket (excl. base branches): {n} → need tickets",
    "Jira 조회 실패": "Jira lookup failed",
    "검색 색인 실패 {err}": "search index failed {err}",
    "PR 조회 실패 {repos}": "PR lookup failed {repos}",
    "변경 없음": "no changes",
    "sync 완료: worktree {n}개 · {summary}": "sync done: {n} worktrees · {summary}",
    " · 주의: {warn}": " · warning: {warn}",
    "Jira 조회 생략 (twg 미설치) → Jira 상태에 따른 자동정리 판정 생략":
        "Jira lookup skipped (twg is not installed) → skipping cleanup decisions based on Jira status",
    "Jira 조회 실패 → Jira 상태에 따른 자동정리 판정 생략":
        "Jira lookup failed → skipping cleanup decisions based on Jira status",
    "PR 조회 실패: {repos} → 해당 레포의 PR 기반 자동정리 판정 생략":
        "PR lookup failed: {repos} → skipping PR-based auto-clean decisions for these repositories",
    "메시지 {id} 없음": "message {id} not found",
    "보낸 쪽({sender})이 세션이 아니라 답장 불가": "cannot reply: sender ({sender}) is not a session",
    "세션을 알 수 없음 → --session 또는 --all": "unknown session → use --session or --all",
    "세션을 알 수 없음 → --session": "unknown session → use --session",
    "범위 반복 승인 요청 (승인 전용 대화에서 사람이 승인해야 만들어짐)":
        "request a scoped repeat approval (created only when a person approves it in the approval conversation)",
    "이 저장소의 push 하나를 정한 횟수·기한까지 확인 없이 허용해 달라고 요청":
        "ask to allow one push of this repository without a prompt, a set number of times until a deadline",
    "횟수 (1~10, 기본 3)": "uses (1..10, default 3)",
    "기한 (시간, 최대 336, 기본 4)": "deadline in hours (at most 336, default 4)",
    "요청하는 세션 ID (기본: 지금 세션)": "requesting session ID (default: this session)",
    "범위 승인 요청 #{id}: 승인 전용 대화에서 사용자가 10분 안에 승인하면 범위가 생김 (scope_matching on 일 때만 허용)":
        "scoped approval request #{id}: the scope is created if the user approves it in the approval conversation "
        "within 10 minutes (pushes are allowed only with scope_matching on)",
    "작업 폴더": "work folder", "Jira 티켓 주소 앞부분 (…/browse/)": "Jira ticket URL prefix (…/browse/)",
    "report 를 보낼 Slack webhook": "Slack webhook for reports", "표시 언어 ko|en": "display language ko|en",
    "report HTML 색: random(기본, 만들 때마다 무작위) · sage · latte · tokyonight · whitegithub 등":
        "report HTML colors: random (default, picked each time) · sage · latte · tokyonight · whitegithub …",
    "모르는 팔레트: {v} (random · {names})": "unknown palette: {v} (random · {names})",
    "처음 설치: 작업 폴더 저장 + hook·MCP·스킬 등록 + 점검 (여러 번 실행해도 됨)":
        "first-time setup: save work folder + register hooks, MCP, skill + check (safe to re-run)",
    "worktree 를 찾을 작업 폴더 (없으면 세션 기록으로 추정해서 물음)": "work folder where worktrees are found (guessed from session history and confirmed if omitted)",
    "Codex sandbox 설정 제안에 명시적으로 동의해 적용": "explicitly approve and apply the proposed Codex sandbox settings",
    "Codex sandbox·확인 규칙 제안을 건너뜀": "skip the Codex sandbox and confirmation rule proposals",
    "새 Codex MCP 등록에 일상 도구 기본 승인을 추가하지 않음":
        "skip default routine-tool approvals when registering Codex MCP for the first time",
    "새 Claude hook에 일상 도구 기본 승인을 추가하지 않음":
        "skip default routine-tool approvals when registering the Claude hook for the first time",
    "10분마다 sync 도 등록 (macOS launchd)": "also register sync every 10 minutes (macOS launchd)",
    "회사가 운영하는 Slack relay 주소. 주면 채널을 묻지 않고 Slack relay 로 설정":
        "Slack relay URL run by your company. With it, setup skips the channel question and uses the Slack relay",
    "minimal: 코어(장부·우편함·승인·텔레그램)만 켜고 확장은 끔 · full: 모두. 안 주면 지금 설정 그대로":
        "minimal: core only (ledger, mailbox, approvals, Telegram), extensions off · full: everything. "
        "Omit to keep the current setup",
    "확장 켜기·끄기 (report·goals·clean·search·agentnet·practice). 인자 없이 목록":
        "turn extensions on or off (report, goals, clean, search, agentnet, practice). No arguments lists them",
    "설치 상태 점검 (필수·선택 항목)": "check installation (required and optional items)",
    "연동 상태와 확인할 항목만 표시": "show integration status and items that need attention",
    "stoner bug 가 공개 본문에서 더 가릴 낱말 (쉼표로, 회사·제품·고객 이름 등)": "extra words stoner bug masks in the public body (comma separated: company, product, customer names)",
    "new 면 처음 보는 사건(오류·느림)을 채널에 한 번 알림 + [제보] 버튼 (기본 끔)": "new = post each never-seen incident (error, slow path) to the channel once with a [Report] button (default off)",
    "stoner bug 가 이슈를 올릴 GitHub 레포 (owner/name, 기본 bitg4after/stoner)": "GitHub repo stoner bug files issues to (owner/name, default bitg4after/stoner)",
    "버그 제보 (초안 미리보기 → 확인하면 GitHub 이슈) · 최근 사건 보기": "report a bug (preview a draft → GitHub issue on confirm) · list recent incidents",
    "무슨 일이 있었나 (없으면 물어봄)": "what happened (asked if omitted)",
    "이 사건(지문 앞부분 가능)을 주제로 제보": "report this incident (fingerprint prefix ok)",
    "초안 파일만 만들고 올리지 않음": "only write the draft file, do not file",
    "보안 문제처럼 보여도 공개 이슈로 진행": "file a regular issue even if it looks like a security problem",
    "지문별로 묶은 최근 사건": "recent incidents grouped by fingerprint",
    "이 지문(앞부분 가능)을 해결 표시 — 다시 나면 재발로 보임": "mark this fingerprint (prefix ok) resolved — shown as recurred if it happens again",
    "단계별 시간과 최근 traceback 표시": "show stage timings and the latest traceback",
    "Homebrew 또는 Git으로 업데이트하고 등록 다시 확인":
        "update via Homebrew or Git and refresh registrations",
    "hook·MCP·스킬·launchd 해제 + stoner 명령 제거. 데이터 폴더는 따로 물음":
        "remove hooks, MCP, skill and launchd entries plus the stoner command. Asks separately about the data folder",
    "묻지 않고 진행 (데이터 폴더도 지움, --keep-data 와 같이 쓰면 남김)":
        "do not ask (also deletes the data folder unless --keep-data)",
    "데이터 폴더(~/.stoner/data)는 남김": "keep the data folder (~/.stoner/data)",
    "받지 않고 새 버전이 있는지만 확인": "only check whether a new version exists, without pulling",
    "다른 소스로 옮겨 설치 (예: 다른 레포 안 사본 → 독립 레포). URL 이면 --dir(기본 ~/stoner)에 clone":
        "reinstall from another source (e.g. a copy inside another repo → the standalone repo). A URL is cloned into --dir (default ~/stoner)",
    "--source 가 URL 일 때 clone 할 폴더 (기본 ~/stoner)": "folder to clone into when --source is a URL (default ~/stoner)",
    "연습용 환경: start 로 만들고, 그 안에서 stoner 명령 실행 (예: practice clean --apply), end 로 지움":
        "practice environment: start builds it, run stoner commands inside it (e.g. practice clean --apply), end removes it",
    "에이전트(Claude·Codex)와 함께 설치부터 report·clean 까지 따라 해 보는 튜토리얼 세션":
        "a tutorial session where an agent (Claude or Codex) walks you through install, report, clean and more",
    "기본: 설치된 것 중 claude → codex": "default: claude, then codex, whichever is installed",
    "Rust 바이너리(스캐너 stoner-scan·hook·MCP) 빌드 후 stoner 설치 환경에 넣음 (소스가 그대로면 건너뜀)":
        "build the Rust binaries (scanner stoner-scan, hook, MCP) into the stoner install (skipped when the source is unchanged)",
    "Rust 가 없어도 설치를 묻지 않음": "do not offer to install Rust when it is missing",
    "처음 sync·기록 가져오기 건너뜀": "skip the first sync and history import",
    "미리보기에서 전체 변경 내역과 점검 결과 표시": "show full changes and diagnostics in the preview",
    "가져올 지난 기록 기간 (기본 14일)": "how far back to import (default 14 days)",
    "에이전트 대화 기록에서 지난 세션·worktree·PR 기록 가져오기 (여러 번 실행해도 됨)":
        "import past sessions, worktrees and PRs from agent conversation logs (safe to re-run)",
    "설정 보기·바꾸기": "show or change settings",
    "sync 대신 report 자동 생성 등록 (daily 매일, weekly 매주 월요일, 직전 기간)":
        "register automatic report instead of sync (daily every day, weekly every Monday, previous period)",
    "report 생성 시각 HH:MM (기본 09:00)": "report time HH:MM (default 09:00)",
    "report 를 Slack 으로도 보냄": "also send the report to Slack",
    "report 에 AI 요약 문단 추가": "add an AI summary paragraph to the report",
    "daily·weekly report (DB 만 읽음, 최신 상태는 sync 먼저) · receipt 작업 영수증":
        "daily/weekly report (reads the DB only; run sync first for fresh state) · receipt: work receipt",
    "receipt: 첫날 YYYY-MM-DD (기본 마지막 날부터 30일 전)": "receipt: first day YYYY-MM-DD (default 30 days back from the last day)",
    "receipt: 마지막 날 YYYY-MM-DD (기본 오늘)": "receipt: last day YYYY-MM-DD (default today)",
    "receipt: 기간 일수 (--to 대신)": "receipt: number of days (instead of --to)",
    "receipt 는 --slack·--date·--prev 를 받지 않음 (--from·--to·--days)": "receipt takes no --slack, --date or --prev (use --from, --to, --days)",
    "--from·--to·--days 는 receipt 에서만 씀": "--from, --to and --days are for receipt only",
    "receipt: 자주 쓴 짧은 프롬프트 표시 (기본 꺼짐, 비밀값·이름 꼴은 걸러도 원문이 찍힘)":
        "receipt: show frequent short prompts (off by default; secret- and name-like text is filtered, but this prints prompt text)",
    "receipt: OS 사용자명 표시 (기본 꺼짐)": "receipt: show the OS username (off by default)",
    "--short-prompts·--show-user 는 receipt 에서만 씀": "--short-prompts and --show-user are for receipt only",
    "승인 읽기 모델(run·원격 확인)과 원본과의 차이 (DB 만 읽음, 고치지 않음)":
        "approval read model (runs and remote asks) and its differences from the source (reads the DB only, fixes nothing)",
    "소스별로 고른 표시(legacy·ledger)의 열린 승인과 전환 전 비교 (DB 만 읽음)":
        "open approvals as each source's selected presentation (legacy or ledger) shows them, and the pre-switch "
        "comparison (reads the DB only)",
    "승인 표시 소스 하나를 원장(ledger)이나 기존(legacy)으로 바꿈 (원장 전환은 개수·상태·누락률이 원본과 같을 때만, 권한은 바뀌지 않음)":
        "show one approval source from the ledger or the legacy tables (switching to the ledger needs equal counts "
        "and states and no missed events; authority does not change)",
    "Claude·Codex 사용 한도 사용률 (5시간·주간, 읽기만)": "Claude and Codex usage-limit levels (5-hour and weekly, read only)",
    "statusline 뒤 -- <명령>: 이미 쓰던 statusLine 명령을 같은 입력으로 돌려 그 출력을 보여 줌":
        "after statusline, -- <command>: run your existing statusLine command on the same input and show its output",
    "statusline: Claude Code statusLine 명령으로 등록 (사용률만 캐시에 저장) · tokens: 모델별 토큰 사용량 (옵션은 tokens --help)":
        "statusline: register as the Claude Code statusLine command (caches only the usage levels) · "
        "tokens: token usage per model (options: tokens --help)",
    "handoff·승인·실행·깨우기 건강 지표 (지역 달력 한 주, DB 만 읽음)":
        "handoff, approval, run and wake health for one local calendar week (reads the DB only)",
    "지난주": "previous week",
    "기준 날짜 YYYY-MM-DD (기본 오늘)": "reference date YYYY-MM-DD (default today)",
    "직전 기간 (어제·지난주)": "previous period (yesterday / last week)",
    "파일로 저장 ({date}·{kind} 치환 가능)": "save to file ({date} and {kind} are substituted)",
    "Slack webhook 으로 보냄": "send via Slack webhook",
    "HTML 로 저장하고 브라우저로 엶 (저장 위치 기본 ~/.stoner/data/reports)":
        "save as HTML and open in the browser (default folder ~/.stoner/data/reports)",
    "work: 어떤 일을 했고 하고 있는가 (기본) · status: 상태·변화": "work: what was done and is in progress (default) · status: state and changes",
    "AI 요약 문단 추가 (summarizer 기본값은 dispatcher 엔진에 따름)":
        "add an AI summary paragraph (summarizer defaults to the dispatcher engine)",
    "report 요약 문단을 쓸 명령 (stdin 프롬프트 → stdout, 예: claude -p)": "command that writes the report summary (prompt on stdin → stdout, e.g. claude -p)",
    "바뀐 점 (CHANGELOG). 인자 없이 지금 버전": "What changed (CHANGELOG). Without arguments, the installed version",
    "이 버전의 바뀐 점 (예: 0.2.5, Unreleased)": "Changes in this version (e.g. 0.2.5, Unreleased)",
    "이 버전 다음부터 지금까지": "Everything after this version",
    "top 도구의 AI 진단 명령 (stdin 점검 결과·로그 → stdout, 기본값은 dispatcher 엔진에 따름)":
        "AI diagnosis command for top's tools (checks and logs on stdin → stdout, defaults to the dispatcher engine)",
    "stoner listen 이 받을 Telegram user_id (쉼표로 여럿)": "Telegram user_ids stoner listen accepts (comma separated)",
    "dispatcher 가 없을 때 stoner listen 이 띄울 명령 ({session_id} {prompt} {cwd} {claude} 치환)":
        "command stoner listen runs when there is no dispatcher ({session_id} {prompt} {cwd} {claude} substituted)",
    "새 dispatcher 를 띄울 고정 폴더 ({cwd}, 그 폴더의 CLAUDE.md·메모리가 읽힘. 비우면 작업 폴더)":
        "fixed folder a new dispatcher starts in ({cwd}; its CLAUDE.md and memory are loaded; empty = work folder)",
    "새 dispatcher 가 시작하면 먼저 읽을 내 원칙 파일 (상대 경로는 dispatcher_cwd 기준. 비우면 stoner 기본 원칙, off 면 끔)":
        "your principles file a new dispatcher reads first (relative to dispatcher_cwd; empty = stoner's default principles, off = none)",
    "send --attach 로 채널에 보낼 수 있는 폴더 (report 폴더 외 추가, 콜론으로 여럿)":
        "extra folders send --attach may send to a channel (besides the report folder, colon separated)",
    "채널로 보낼 파일 (channel 주소만, report 폴더·attach_dirs 안, 여러 번 가능)":
        "file to send to the channel (channel addresses only, inside the report folder or attach_dirs, repeatable)",
    "Slack 채널 설정 안내 (기본 relay 는 channel link 하나로 끝). --mode app: 내 Slack 앱 토큰 (고급)":
        "Slack channel setup hints (the default relay needs only channel link). --mode app: your own Slack app tokens (advanced)",
    "relay 연결: Slack 에서 /stoner-link 로 받은 코드": "link to the relay with the code from /stoner-link in Slack",
    "다른 relay 서버 주소 (/stoner-link 답장 명령에 실려 옴)": "another relay server URL (included in the /stoner-link reply command)",
    "relay 가 알려 준 계정을 묻지 않고 연결 (터미널이 아닐 때)": "link without confirming the account reported by the relay (when not a terminal)",
    "사람 간 메시지 받기 정책 (relay, 기본 전체 허용. 인자 없으면 보기)":
        "who may message you (relay, everyone by default; no options shows it)",
    "blacklist: 목록에 없는 사람 모두 받음 (기본) · whitelist: 목록에 있는 사람만":
        "blacklist: accept everyone not listed (default) · whitelist: accept only listed people",
    "whitelist 에 넣음 (이름|Slack ID)": "add to the whitelist (name|Slack ID)",
    "blacklist 에 넣음 (이름|Slack ID)": "add to the blacklist (name|Slack ID)",
    "두 목록에서 모두 뺌": "remove from both lists",
    "이 Slack 계정에 연결된 기기 보기·끊기 (relay)": "list or revoke devices linked to this Slack account (relay)",
    "이 기기 연결을 끊음": "revoke this device",
    "이 기기만 남기고 모두 끊음": "revoke every device except this one",
    "외부 채널 설정 (Slack)": "set up external channels (Slack)",
    "relay 서버 주소": "relay server URL",
    "stoner listen 이 받을 Slack user_id (쉼표로 여럿)": "Slack user_ids stoner listen accepts (comma separated)",
    "slack: relay 하나로 받음 · relay: 지금 쓰는 개인 앱·Telegram 과 함께 받음":
        "slack: receive over the relay only · relay: receive together with the app or Telegram you use now",
    "relay 하나로 받던 것을 개인 Slack 앱(나와의 대화) + relay(다른 사람 요청)로 나눔":
        "separate relay-only receiving into your own Slack app (your chat) + the relay (requests from others)",
    "나누기 전으로 되돌림": "go back to how it was before the split",
    "local 이면 받은 요청을 개인 앱·Telegram 에서 승인 (바꾸기: stoner peer approval relay|local, 기본 relay)":
        "local: approve received requests in your own app or Telegram (change with stoner peer approval relay|local, default relay)",
    "on 이면 개인 앱·Telegram 과 함께 relay 로 다른 사람 요청도 받음 (켜기: stoner channel link relay, 기본 off)":
        "on: receive requests from others over the relay together with your own app or Telegram (set by stoner channel link relay, default off)",
    "relay_link 로 연결한 내 Slack user_id (stoner channel link relay 가 채움)":
        "my Slack user_id linked with relay_link (filled by stoner channel link relay)",
    "주 채널이 이미 relay 라 함께 쓸 수 없음 → 개인 앱으로 나누기: stoner channel split":
        "the main channel already is the relay, so it cannot be added → separate it from your own app: stoner channel split",
    "Slack 채널 모드 app|relay (relay: stoner channel link, app: stoner channel setup slack --mode app)": "Slack channel mode app|relay (relay: stoner channel link, app: stoner channel setup slack --mode app)",
    "Slack relay 서버 주소": "Slack relay server URL",
    "Slack 공개 채널 요약·링크를 다른 로컬 에이전트와 공유. off(기본, 기존 메모·미리알림 유지) | on(메모) | reminders(확정 기한도 연동, stoner install-reminders 필요)":
        "Share Slack public channel summaries and links with other local agents. off (default, keeps existing memos and reminders) | on (memos) | reminders (sync confirmed deadlines, requires stoner install-reminders)",
    "on 이면 relay 모드에서도 권한 확인 버튼·입력 대기 답장·직접 연결을 처리 (기본 off)":
        "on: handle permission buttons, input-wait replies and direct links in relay mode too (default off)",
    "off 면 Slack의 Codex 승인 대기 상태 알림 끔 (기본 on)":
        "off: mute Codex approval-wait status notices in Slack (default on)",
    "off 면 relay 로 온 명령을 받은 세션에 도구 제한 표시를 안 붙임 (기본 on)":
        "off: do not guard sessions that receive commands via the relay (default on)",
    "외부 채널(Telegram)에서 받은 말을 우편함·메모함에 넣고 dispatcher 에 분배, 회신은 채널로 (ingress v1)":
        "take messages from an external channel (Telegram) into the mailbox/memos, dispatch them, and send replies back (ingress v1)",
    "한 회차만 (기다리지 않음)": "one round only (no waiting)",
    "상시 실행 중인 listen 을 다시 띄움 (업데이트 반영)": "restart the always-on listen (picks up updates)",
    "세션 역할 보기·맡기·내려놓기 (dispatcher)": "show, assign or release a session role (dispatcher)",
    "작업 세션 상태 (선택 대기·진행 중·유휴·완료) 와 탭 레인 보기": "show working-session states (waiting, running, idle, done) and tab lanes",
    "세션마다 판단층 입력(signals)과 결과를 JSON 으로": "print each session's judge input (signals) and result as JSON",
    "stoner 가 띄운 세션의 터미널 탭 닫기 (끝난 작업 세션·옛 dispatcher, 쉬는 중일 때만)":
        "close the terminal tab of a session stoner spawned (finished working sessions and old dispatchers, only while idle)",
    "세션 ID 또는 앞부분 (8자 이상)": "session ID or its prefix (8+ characters)",
    "cmux 탭·herdr pane 의 세션을 Orca 터미널로 옮김 (입력 대기 중인 세션만, 대화는 resume 으로 이어짐)":
        "move a session from a cmux tab or herdr pane to an Orca terminal (idle sessions only; the conversation resumes)",
    "옮기지 않고 옮길 수 있는지만 보기": "only check whether it can be moved",
    "닫음: {name} — {text}": "closed: {name} — {text}",
    "안 닫음: {name} — {text}": "not closed: {name} — {text}",
    "launchd 로 stoner listen 상시 실행 등록": "register stoner listen to run always via launchd",
    "디스패처 장애 감시 한 회차: 이상이면 채널 알림, 오래 가면 새 디스패처로 교체 (launchd 가 1분마다)":
        "one dispatcher watchdog round: alert the channel on trouble, replace the dispatcher if it lasts (launchd, every minute)",
    "판정만 보여 줌 (알림·교체 안 함)": "only show the verdict (no alert, no replacement)",
    "launchd 로 디스패처 장애 감시(stoner watchdog) 1분마다 실행 등록":
        "register the dispatcher watchdog (stoner watchdog) to run every minute via launchd",
    "사용자 메모 → macOS 미리알림 한 회차 (켜기: stoner install-reminders)":
        "one round of user memos → macOS Reminders (turn on: stoner install-reminders)",
    "할 일만 보여 줌 (메모·미리알림 안 바꿈)": "only show what would change (memos and Reminders untouched)",
    "미리알림에서 지운 메모를 다음 회차에 다시 만듦": "create the reminder again on the next round for a memo deleted in Reminders",
    "launchd 로 사용자 메모 → 미리알림 연동 켜기 (기본 5분마다 + 메모를 바꿀 때 바로)":
        "turn on user memos → Reminders via launchd (every 5 minutes by default, plus right after a memo changes)",
    "herdr 탭에서 stoner 가 띄운 세션을 처음 옵션으로 되살림 (herdr 가 다시 켜질 때 부름)":
        "reopen a session stoner launched in a herdr tab with its original options (herdr calls it after a restart)",
    "launchd 로 herdr 서버 상시 실행 등록 (죽으면 다시 켜짐)": "keep the herdr server running with launchd (restarts it if it dies)",
    "도는 서버도 내리고 적용 (모든 herdr 탭이 꺼짐)": "apply even to a running server (ends all herdr tabs)",
    "--uninstall 과 함께: 연결된 미리알림 항목만 지움 (목록·직접 넣은 항목은 그대로)":
        "with --uninstall: delete only the linked reminders (the list and items you added stay)",
    "미리알림에 보낼 목록 이름 (기본 stoner)": "Reminders list to sync user memos to (default stoner)",
    "미리알림 제목: body(기본, 본문 첫 줄·비밀값 가림) | id(stoner 메모 #ID 만)":
        "Reminders title: body (default, first memo line with secrets masked) | id (only 'stoner memo #ID')",
    "다른 사람의 요청을 받아 도구가 제한된 세션 보기·풀기": "show or lift tool limits on sessions that received another person's request",
    "이 세션의 제한을 풂 (사용자가 직접 실행)": "lift the limits on this session (run it yourself)",
    "채널 버튼으로 준 '같은 종류 허용' 끄기 (목록은 채널 /grant · /pending)":
        "turn off 'allow this kind' grants given with the channel button (list them with /grant or /pending on the channel)",
    "살아 있는 허용을 끔 (세션을 주면 그 세션만)": "turn off live grants (only that session when given)",
    "살아 있는 dispatcher 가 있어도 넘겨받음 (옛 세션에 알림)": "take over even if a dispatcher is live (the old session is told)",
    "stoner 기본 dispatcher 원칙을 출력 (내 원칙 파일은 이 뒤에 이어 읽힘)":
        "print stoner's default dispatcher principles (your own principles file is read right after them)",
    "이 태그가 붙은 작업·할 일만": "only work and requests with this tag",
    "작업 태그 (handoff 만, 여러 번, 정의된 태그만). 할 일 줄과 받은 세션이 작업한 작업에 붙음":
        "tag (handoff only, repeatable, defined tags only). Lands on the request row and the work the receiving session does",
    "맞는 태그가 없을 때 새 태그를 만들어 같이 붙임 (handoff 만, dispatcher·터미널만): '이름=설명'":
        "when no tag fits, create one and attach it (handoff only, dispatcher or terminal): 'name=description'",
    "--ref 로 단 사용자 원문의 할 일을 다른 세션이 아직 살아서 맡고 있어도 이 handoff 의 받는 세션이 넘겨받음 "
    "(앞 세션의 답장·완료는 보류·거부됨). 없으면 같은 원문을 단 다른 일은 따로 한 줄. 현재 dispatcher 세션에서, "
    "session:<id> 하나에 보낼 때만 (작업 폴더 밖 --to new 와는 같이 못 씀)":
        "take over the request row of the user message cited with --ref even though another session still holds it "
        "live (that session's replies and completion are then held or refused). Without it, other work citing the "
        "same message gets a row of its own. Only from the current dispatcher session, to one session:<id> "
        "(not with --to new outside the work root)",
    "작업·할 일 태그. 인자 없이 태그 목록, add/rm 붙이기·떼기, def/show 정의·보기, rename/merge/retire 되돌리기":
        "work and request tags. No args lists tags; add/rm attach or detach, def/show define or view, rename/merge/retire undo",
    "add/rm: 태그 이름들 · def: 이름 설명… · rename/merge: 옛 이름 새 이름":
        "add/rm: tag names · def: name description… · rename/merge: old name new name",
    "이 작업에 (없으면 지금 worktree 의 작업)": "on this work (default: the current worktree's work)",
    "add/rm: 할 일 줄에 (여러 번)": "add/rm: on this request row (repeatable)",
    "def: 이미 있는 태그의 설명 고침": "def: change an existing tag's description",
    "태그 없음": "no tags",
    "목표: 태그 + 바라는 상태·핵심 결과·기한. 인자 없이 목록, add(기존 태그는 목표로 올림)·set·show·check·done·drop":
        "goals: a tag plus desired state, key results and due date. No args lists them; add (promotes an existing tag), "
        "set, show, check, done, drop",
    "목표 이름 (= 태그 이름)": "goal name (= tag name)",
    "dispatcher 저널: 시작 안내문에 넣을 열린 약속. 인자 없이 목록, add·review·archive·check·import·export":
        "dispatcher journal: open commitments for the startup prompt. No args lists them; "
        "add, review, archive, check, import, export",
    "review·archive·check: 항목 번호 · import: 파일": "review/archive/check: entry number · import: file",
    "add·import: 종류 (import 기본 lesson)": "add/import: kind (import default lesson)",
    "add: 원본 기록 <종류>:<ID> (handoff·memo·grant·note)": "add: source record <kind>:<id> (handoff, memo, grant, note)",
    "add: 한 줄 요약 (비밀값은 가려짐)": "add: one-line summary (secret values are masked)",
    "대체·보관된 항목까지": "include superseded and archived entries",
    "import: 고를 줄 번호만 보기 (아무것도 안 씀)": "import: only list numbered lines (writes nothing)",
    "import: 이 번호의 줄만 가져오기": "import: import only these line numbers",
    "에이전트 세션 ID (Codex 등). 주면 에이전트로 보고 검토 전(unverified)으로 남김":
        "agent session ID (Codex etc.). Given, the caller counts as an agent and entries stay unverified",
    "add·set: 바라는 상태 한 문장 · check: 핵심 결과 번호": "add/set: one-sentence desired state · check: key result number",
    "기한 YYYY-MM-DD (add 에서 필수)": "due date YYYY-MM-DD (required for add)",
    "핵심 결과 (여러 번, 1~5개, 3~5개 권장). set 에서는 더하기": "key result (repeatable, 1–5, 3–5 recommended). Adds on set",
    "set: 이 번호의 핵심 결과 빼기 (여러 번)": "set: drop the key result with this number (repeatable)",
    "Jira 에픽 키 (선택, set 에서 \"\" 면 뗌)": "Jira epic key (optional; \"\" on set removes it)",
    "check: 근거 (PR URL·명령 결과·메모, 필수)": "check: evidence (PR URL, command output or note; required)",
    "사용자 요청 할 일표만 (휴대폰 답장용)": "only the user request board (short, for a phone reply)",
    "할 일표를 JSON 으로": "the request board as JSON",
    "사용자 요청 할 일표: 인자 없이 보기, set 으로 상태·다음 할 일 고치기, add 로 직접 추가, heartbeat 로 내 배정 lease 갱신":
        "user request board: no args shows it, set changes state or next step, add creates one by hand, "
        "heartbeat renews my assignment's lease",
    "set·heartbeat: 할 일 번호 또는 원 채널 메시지·handoff ID":
        "set, heartbeat: task number, or the source channel message / handoff ID",
    "heartbeat: 받은 handoff 의 epoch (inbox 의 'task #<id> · epoch <n>')":
        "heartbeat: the epoch of the handoff you received (inbox line 'task #<id> · epoch <n>')",
    "add: 제목": "add: title",
    "다음 할 일 한 줄 (빈 글자면 지움)": "next step, one line (empty clears it)",
    "맡은 세션 ID": "owning session ID",
    "add: 원 채널 메시지 ID": "add: source channel message ID",
    "이 handoff 의 ack·답장을 따라가게 연결 (add 기본 맡은 세션: 받은 세션)": "follow this handoff's acks and replies (add default owner: its recipient)",
}
t = i18n.translator(_EN)

TIER_ORDER = [classify.AUTO, classify.ASK, classify.ACTIVE, classify.PROTECT]


def _days(ts: float | None, now: float) -> str:
    return "-" if ts is None else f"{int((now - ts) // 86400)}d"


def _pr_summary(prs: list[external.PullRequest]) -> str:
    mark = {"MERGED": "✓", "OPEN": "○", "CLOSED": "✗"}
    return " ".join(f"#{p.number}{mark[p.state]}{p.base}" for p in sorted(prs, key=lambda p: p.number)) or "-"


def cmd_scan(args: argparse.Namespace) -> None:
    snap = snapshot.gather(Path(args.root).expanduser(), args.idle_days, not args.no_pr, not args.no_jira)
    root, now, jira_ok, pr_failed, running, session_live = (
        snap.root, snap.now, snap.jira_ok, snap.pr_failed, snap.running, snap.session_live)
    rows = [(r.wt, r.prs, r.ticket, r.last_active_at, r.verdict) for r in snap.rows]

    if args.json:
        print(json.dumps([{
            "tier": v.tier, "reasons": v.reasons, "repo": wt.repo, "path": str(wt.path),
            "branch": wt.branch, "ticket": wt.ticket_key, "jira_status": t.status if t else None,
            "local": git_scan.local_state(wt), "prs": [p.url for p in prs], "last_active_at": last,
        } for wt, prs, t, last, v in rows], ensure_ascii=False, indent=2))
        return

    print(t("스캔: {root}  worktree {n}개  Jira {jira}", root=root, n=len(rows),
            jira="OK" if jira_ok else t("조회 실패/생략 → 자동정리 판정 안 함")))
    if pr_failed:
        print(t("PR 조회 실패: {repos} → 해당 레포는 자동정리 판정 안 함", repos=", ".join(pr_failed)))
    print()
    print(t("[실행 중 에이전트] {n}", n=len(running)))
    for a in sorted(running, key=lambda a: str(a.cwd)):
        print(f"  {a.agent:<7}{a.version or '?':<10}{'>'.join(a.env_stack) or '-':<14}"
              f"{git_scan.extract_ticket(str(a.cwd)) or '-':<10}{a.cwd}")
    print()
    print(t("[세션이 사용 중인 worktree] {n}  (hook 기록 기준)", n=len(session_live)))
    for path, sessions in sorted(session_live.items()):
        names = ", ".join(f"{agent} {version or '?'}({env or '-'})" for _, agent, version, env in sessions)
        print(f"  {git_scan.extract_ticket(path) or '-':<10}{path}  ← {names}")
    print()

    by_tier = defaultdict(list)
    for row in rows:
        by_tier[row[4].tier].append(row)
    for tier in TIER_ORDER:
        group = sorted(by_tier[tier], key=lambda r: (r[0].ticket_key or "~", str(r[0].path)))
        print(f"[{classify.tier_label(tier)}] {len(group)}")
        for wt, prs, ticket, last, v in group:
            path = wt.path.relative_to(root) if root in wt.path.parents else wt.path
            print(f"  {wt.ticket_key or '-':<10}{(ticket.status if ticket else '-'):<12}{_days(last, now):>5}  "
                  f"{str(path):<48} {git_scan.local_state(wt):<16} {_pr_summary(prs)}"
                  + (f"  ← {i18n.tr('; '.join(v.reasons))}" if v.reasons else ""))
        print()

    untracked = sum(1 for wt, *_, v in rows if not wt.ticket_key and v.tier != classify.PROTECT)
    print(t("티켓 없는 worktree (기준 브랜치 제외): {n}개 → 티켓화 필요", n=untracked))


def cmd_sync(args: argparse.Namespace) -> None:
    snap = snapshot.gather(Path(args.root).expanduser(), args.idle_days)
    conn = store.connect()
    with conn:
        counts = sync_mod.sync(conn, snap)
    if snap.jira_ok:  # 커밋 메시지에서 처음 본 티켓 키를 확인해 두면 report 가 Jira 없이 분류함
        from stoner import tickets
        counts.update(tickets.refresh_from_commits(conn))
        counts.update(tickets.refresh_descriptions(conn))  # report 요약이 티켓 내용까지 보도록
        counts.update(tickets.refresh_todo(conn))  # report 의 시작해야 할 일
    if shutil.which("gh"):
        with conn:  # 기준 checkout·작업 폴더 밖에서 만든 PR (세션 기록으로만 앎). 다른 레포 조회 실패와 상관없이
            counts.update(sync_mod.session_prs(conn, time.time()))
    if not snap.pr_failed:
        from stoner import tickets
        counts.update(tickets.refresh_pr_details(conn))  # report 요약이 PR 본문·리뷰·바뀐 파일까지 보도록
    titles.refresh(conn)
    from stoner import prod
    with conn:
        guessed = prod.guess_new(conn)  # 처음 본 레포의 운영 기준 추정 (확인은 stoner prod-branch)
    _push(conn)
    from stoner import updates
    updates.check(conn, time.time())  # 하루 한 번만 실제로 원격을 받아 봄 (주기 sync 가 알림 갱신을 맡음)
    updates.notify_dispatcher(conn, time.time())  # 업데이트가 있으면 하루 한 번 dispatcher 에게
    from stoner import search
    try:  # 대화 검색 색인을 미리 맞춰 둠 (첫 검색이 대화 기록 원본을 다 읽지 않게). 캐시라 실패해도 sync 는 끝냄
        search.refresh()
        index_error = None
    except Exception as e:  # 실패하면 검색할 때 다시 맞춤
        index_error = f"{type(e).__name__}: {e}"
    if not args.quiet:
        warn = []
        if index_error:
            warn.append(t("검색 색인 실패 {err}", err=index_error))
        if not snap.jira_ok:
            warn.append(t("Jira 조회 실패"))
        if snap.pr_failed:
            warn.append(t("PR 조회 실패 {repos}", repos=",".join(snap.pr_failed)))
        summary = ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or t("변경 없음")
        print(t("sync 완료: worktree {n}개 · {summary}", n=len(snap.rows), summary=summary)
              + (t(" · 주의: {warn}", warn="; ".join(warn)) if warn else ""))
        if guessed:
            rules = prod.rules(conn)
            print(t("새 레포 운영 기준 추정: {repos} → stoner prod-branch 로 확인",
                    repos=", ".join(f"{r} {prod.label(rules[r])}" for r in guessed)))


def cmd_prod_branch(args: argparse.Namespace) -> None:
    from stoner import prod
    conn = store.connect()
    with conn:
        prod.guess_new(conn)
    if args.repo:
        if args.value is None:
            raise SystemExit("stoner prod-branch REPO VALUE  (VALUE: prod·main … / title / -)")
        prod.save(conn, {args.repo: prod.TITLE if args.value in ("title", prod.TITLE) else args.value})
    elif sys.stdin.isatty() and sys.stdout.isatty():
        if prod.edit(conn):
            print(t("운영 기준 저장함"))
            return
    for repo, rule, fixed, _ in prod.table(conn):
        print(f"  {repo:<28} {prod.label(rule)}{'' if fixed else t('  (추정)')}")


def cmd_gc(args: argparse.Namespace) -> None:
    root = Path(args.root).expanduser()
    snap = snapshot.gather(root, args.idle_days)
    if snap.jira_cli_missing:
        print(t("Jira 조회 생략 (twg 미설치) → Jira 상태에 따른 자동정리 판정 생략"))
    elif not snap.jira_ok:
        print(t("Jira 조회 실패 → Jira 상태에 따른 자동정리 판정 생략"))
    if snap.pr_failed:
        print(t("PR 조회 실패: {repos} → 해당 레포의 PR 기반 자동정리 판정 생략",
                repos=", ".join(sorted(snap.pr_failed))))
    opinions = None
    command = None
    if args.ai:
        from stoner import gcjudge, worklog
        conn = store.connect()
        command = worklog.summarizer(conn)
        conn.close()
        if command:
            ask = [r for r in snap.rows if r.verdict.tier == classify.ASK]
            print(t("AI 판단 중: 판단 필요 {n}건 ({cmd})", n=len(ask), cmd=command))
            opinions = gcjudge.judge(ask, command)
            if ask and not opinions:
                print(t("AI 판단 실패 → 의견 없이 보여 줌"))
        else:
            print(t("summarizer 없음 → AI 판단 생략. 설정: stoner config set summarizer '<명령>' (예: claude -p)"))
        print()
    gc.run(snap, args.apply, args.interactive, root, opinions, take_likely=opinions is not None)
    if command:  # worktree 와 상관없이 열린 에이전트 탭 전부 판정 (--apply 면 '닫아도 됨'만 닫음)
        from stoner import tabjudge
        tabjudge.run(args.apply, command)
    conn = store.connect()
    with conn:
        sync_mod.sync(conn, snapshot.gather(root, args.idle_days) if (args.apply or args.interactive) else snap)


def cmd_status(args: argparse.Namespace) -> None:
    report.cli_status(root=args.root, ticket=args.ticket, untracked=args.untracked,
                      json_output=args.json, tag=args.tag, board=args.board, show_all=args.all)


def cmd_task(args: argparse.Namespace) -> None:
    from stoner import assignment, tasks
    conn, now = store.connect(), time.time()
    try:
        if args.action == "heartbeat":  # M1c: renew this session's lease on one task/epoch (own transaction)
            print(tasks.heartbeat(conn, args.id or "", args.epoch, _current_session(None)))
            return
        with conn:
            if args.action == "set":
                task = tasks.update(conn, args.id, now, state=args.state, next_step=args.next, owner=args.owner,
                                    title=args.title, caller=_current_session(None), handoff=args.handoff)
                print(f"#{task.id} {task.title} · {task.state}" + (f" · {task.next_step}" if task.next_step else ""))
                return
            if args.action == "add":
                tid = tasks.add(conn, " ".join(args.words), now, owner=args.owner or _current_session(None),
                                state=args.state or "working", next_step=args.next, source_id=args.source,
                                handoff_id=args.handoff)
                print(f"#{tid}")
                return
    except (KeyError, ValueError) as e:
        assignment.record_refusal(conn, e, now)  # M6: a refused stale or expired writer
        raise SystemExit(e.args[0])
    print(tasks.as_json(conn, now) if args.json else tasks.render(conn, now))


def cmd_tag(args: argparse.Namespace) -> None:
    from stoner import tags
    conn = store.connect()
    if not args.action:
        print(tags.listing(conn, store.work_root()) or t("태그 없음"))
        return
    try:
        print(tags.command(conn, args.action, args.tags, time.time(), caller=_current_session(None),
                           root=store.work_root(), cwd=os.getcwd(), ticket=args.ticket, task_refs=args.task,
                           edit=args.edit))
    except ValueError as e:
        raise SystemExit(str(e))


def cmd_goal(args: argparse.Namespace) -> None:
    from stoner import goals
    conn = store.connect()
    text = " ".join(args.text) if args.text else None
    try:
        from stoner import autonomy
        if args.autonomy or args.report_hours is not None:
            if args.action != "set" or not args.name or any((text, args.due, args.kr, args.kr_rm, args.evidence,
                                                             args.epic is not None)):
                raise ValueError("goal set NAME --autonomy LEVEL [--report-hours N]")
            role = "goal:" + goals._require_open(conn, args.name)["name"]
            print(autonomy.configure(conn, role, args.autonomy, args.report_hours, mailbox.caller_session(conn)))
            return
        print(goals.command(conn, args.action, args.name, time.time(), caller=_current_session(None),
                            root=store.work_root(), desired=None if args.action == "check" else text, due=args.due,
                            krs=args.kr, epic=args.epic, kr_rm=args.kr_rm, seq=text if args.action == "check" else None,
                            evidence=args.evidence))
        if args.action == "show":
            print(autonomy.describe(conn, "goal:" + goals.get(conn, args.name)["name"]))
    except ValueError as e:
        raise SystemExit(str(e))


def cmd_log(args: argparse.Namespace) -> None:
    if args.file:  # 로그 파일만 읽음: DB 를 열지 않음 (guard 가 읽기 전용으로 허용하는 근거, #176 리뷰 1)
        print(trail.tail(args.file, args.n, args.grep))
        return
    conn = store.connect()
    if args.msg:
        out = trail.message(conn, args.msg, time.time())
        if out is None:
            raise SystemExit(trail.t("메시지 #{id} 없음", id=args.msg.strip().lstrip("#")))
        print(out)
    elif args.delivery:
        print(trail.deliveries(conn, args.n, time.time(), args.session))
    else:
        print(report.log(conn, args.n, args.ticket))


def _current_session(explicit: str | None) -> str | None:
    return explicit or os.environ.get("CLAUDE_CODE_SESSION_ID")


def cmd_scope(args: argparse.Namespace) -> None:
    """M3: 범위 반복 승인 요청만 (만들기·늘리기는 승인 전용 대화의 사람만, listen 메모리에)."""
    session = _current_session(args.session)
    if not session:
        raise SystemExit(t("세션을 알 수 없음 → --session"))
    from stoner import oprequest
    conn = store.connect()
    try:
        rid = oprequest.request_scope(conn, session, os.getcwd(), args.push_command, args.uses, args.hours, time.time())
    except ValueError as e:
        raise SystemExit(str(e))
    finally:
        conn.close()
    print(t("범위 승인 요청 #{id}: 승인 전용 대화에서 사용자가 10분 안에 승인하면 범위가 생김 (scope_matching on 일 때만 허용)",
            id=rid))


def cmd_exception(args: argparse.Namespace) -> None:
    """M4: 일회 예외 요청만 (만들기는 승인 전용 대화의 사람만, listen 메모리에)."""
    session = _current_session(args.session)
    if not session:
        raise SystemExit(t("세션을 알 수 없음 → --session"))
    from stoner import oprequest
    conn = store.connect()
    try:
        rid = oprequest.request_exception(conn, session, os.getcwd(), args.guarded_command, time.time())
    except ValueError as e:
        raise SystemExit(str(e))
    finally:
        conn.close()
    print(t("일회 예외 요청 #{id}: 승인 전용 대화에서 사용자가 10분 안에 승인하면 이 명령의 guard 확인을 한 번 건너뜀", id=rid))


def cmd_request(args: argparse.Namespace) -> None:
    """일회 승인 요청을 요청한 세션이 거둠 (카드가 열려 있거나 승인됐지만 아직 실행 전일 때)."""
    session = _current_session(args.session)
    if not session:
        raise SystemExit(t("세션을 알 수 없음 → --session"))
    from stoner import oprequest
    conn = store.connect()
    try:
        oprequest.cancel(conn, args.request_id, session, time.time())
    except ValueError as e:
        raise SystemExit(str(e))
    finally:
        conn.close()
    print(t("일회 승인 요청 #{id} 취소함 (listen 이 카드를 무효로 고치고 실행하지 않음)", id=args.request_id.lstrip("#")))


def _tag_new_notice(conn, spec: str | None) -> None:
    if spec:  # 새로 만든 태그 한 줄 알림 (dispatcher 가 사용자 응답에 붙임)
        from stoner import tags
        print(tags.new_notice(conn, tags.parse_new(spec)[0]))


def _body_from_file(path: str) -> str:
    """--body-file 본문. 비밀 파일·보호 폴더는 거부 (guard 가 cat 으로 막는 파일을 이 길로 채널에 내보내지 않게)."""
    if path == "-":
        return sys.stdin.read().rstrip("\n")
    from stoner import oprequest
    p = Path(path).expanduser()
    try:
        real = p.resolve(strict=True)
    except (OSError, RuntimeError) as e:
        raise ValueError(t("파일을 읽을 수 없음: {err}", err=e)) from e
    if oprequest.sensitive(real) or oprequest.sensitive(p.absolute()):
        raise ValueError(t("비밀 파일·보호 폴더는 --body-file 로 보낼 수 없음: {path}", path=path))
    return real.read_text(encoding="utf-8").rstrip("\n")


def cmd_send(args: argparse.Namespace) -> None:
    def failed(reason: str) -> SystemExit:
        return SystemExit(t("전송 실패: {reason}", reason=reason))

    if getattr(args, "body_file", None) is not None:
        if args.body is not None:
            raise failed(t("본문과 --body-file 중 하나만"))
        try:
            args.body = _body_from_file(args.body_file)
        except (OSError, ValueError) as e:
            raise failed(str(e))
    if args.body is None:
        raise failed(t("본문이나 --body-file 이 필요함"))

    if args.require and args.to.partition(":")[0] == "new" and not args.reply:  # new · new:<폴더> 둘 다
        raise failed(engine_capabilities.t(engine_capabilities.REQUIRE_WITH_NEW))
    if args.bypass and (args.reply or args.to.partition(":")[0] != "new"):
        raise failed("--bypass requires --to new")
    if args.choices is not None and not args.reply:
        raise failed("--choices requires --reply")
    try:
        choices = json.loads(args.choices) if args.choices is not None else None
        if args.choices is not None and choices is None:
            raise ValueError("choices must be an object")
    except ValueError as e:
        raise failed(str(e))
    if args.json and not args.explain:
        raise failed(t("--json 은 --explain 과 함께만"))
    if args.goal_orchestrator is not None:
        if args.reply or not args.to or args.to.partition(":")[0] not in ("new", "session"):
            raise failed("--goal-orchestrator requires --to new or session:<id>")
        if args.explain or args.follow_up is not None:
            raise failed("--goal-orchestrator cannot be combined with --explain or --follow-up")
    if args.reassign and (args.kind != "handoff" or args.reply):
        raise failed(t("--reassign 은 --kind handoff 에만"))
    if args.supersedes and (args.kind != "handoff" or args.reply):
        raise failed(t("--supersedes 는 --kind handoff 에만"))
    if args.follow_up is not None and (args.kind != "handoff" or args.reply):
        raise failed(t("--follow-up 은 --kind handoff 에만"))
    if args.follow_up is not None and args.to.partition(":")[0] == "new":
        raise failed(t("--follow-up 은 이미 할 일을 맡은 session:<id> 에만 (--to new 와 같이 못 씀)"))
    conn = store.connect()
    sender = args.sender or _current_session(None) or "user"
    changes_owner = args.reassign or args.supersedes or args.follow_up is not None
    lineage = mailbox._ancestors(os.getpid()) if changes_owner else None
    verified = mailbox.sender_verified(conn, sender, lineage, warn_legacy=not changes_owner)
    if not verified and args.kind in mailbox.ASSIGNMENT_KINDS and not args.reply:
        verified = mailbox.codex_cli_sender_verified(conn, sender, lineage)
    kind, to_type, to_value = args.kind, "broadcast", None
    if args.reply:
        orig = conn.execute("SELECT sender FROM message WHERE id = ?", (args.reply,)).fetchone()
        if not orig:
            raise failed(t("메시지 {id} 없음", id=args.reply))
        try:
            target = mailbox.reply_target(conn, args.reply, sender)
        except ValueError as e:  # 자기 메시지인데 받는 곳도 자기 자신 (#233)
            raise failed(str(e))
        if not target:
            raise failed(t("보낸 쪽({sender})이 세션이 아니라 답장 불가", sender=orig[0]))
        kind, (to_type, to_value, orig_ticket) = "reply", target
        args.ticket = args.ticket or orig_ticket
    elif args.to != "broadcast":
        to_type, _, to_value = args.to.partition(":")
        if to_type == "new" and args.explain:
            raise failed(t("--explain 은 --to new 를 지원하지 않음"))
        if to_type == "new":
            from stoner import ingress, remote
            try:
                if args.attach:
                    raise ValueError(mailbox.t("첨부는 channel 주소로 보낼 때만"))
                if args.ask:
                    raise ValueError(remote.t("--ask 는 채널로 보내는 글에만"))
                msg_id, report = ingress.handoff_new(conn, sender, to_value, args.body, time.time(), kind=kind,
                                                  subject=args.subject, ticket_key=args.ticket, refs=args.ref,
                                                  priority=args.priority, engine=args.engine, model=args.model,
                                                  effort=args.effort, light=args.light, bypass=args.bypass, tags=args.tag, tag_new=args.tag_new,
                                                  sender_verified=verified, reassign=args.reassign, supersedes=args.supersedes, lineage=lineage,
                                                  scope=args.scope, goal_orchestrator=args.goal_orchestrator)
            except ValueError as e:
                note = ""
                if isinstance(e, ingress.OutsideRoot) and args.reassign:  # 승인 카드가 재배정 의도를 못 실어서 카드 전에 거절
                    note = " · " + mailbox.t(mailbox.REASSIGN_OUTSIDE_ROOT)
                elif isinstance(e, ingress.OutsideRoot) and args.scope:  # 카드가 승인 범위를 못 실음
                    note = " · " + mailbox.t(mailbox.SCOPE_OUTSIDE_ROOT)
                elif isinstance(e, ingress.OutsideRoot) and args.supersedes:  # 카드가 대체 대상을 못 실음 (#181 리뷰 7)
                    note = " · " + t("--supersedes 는 작업 폴더 밖 기동(일회 승인 카드)과 함께 쓸 수 없음 — 승인 카드를 "
                                     "만들지 않음. 작업 폴더 안에서 띄우거나 --supersedes 없이 보낸 뒤 옛 할 일을 따로 닫을 것")
                elif isinstance(e, ingress.OutsideRoot) and not args.tag_new:  # S9: 사용자가 승인 대화에서 한 번 허락할 수 있게
                    from stoner import oprequest
                    note = oprequest.refusal_note(oprequest.request_launch(
                        conn, sender, str(e.path), args.body, time.time(), subject=args.subject, ticket_key=args.ticket,
                        refs=tuple(args.ref or ()), priority=args.priority, engine=e.profile.engine, model=e.profile.model,
                        effort=e.profile.effort, profile_in_card=True, tags=tuple(args.tag or ()), sender_verified=verified))
                raise failed(str(e) + note)
            print(msg_id)
            print(report)
            _tag_new_notice(conn, args.tag_new)
            _push(conn)
            return
        if to_type == "worktree":
            root = hook.worktree_root(Path(to_value).expanduser())
            to_value = str(root) if root else to_value
    if args.engine or args.model:
        raise failed("--engine, --model require --to new")
    if args.effort:
        raise failed("--effort requires --to new")
    if args.light:
        raise failed("--light requires --to new")
    if args.explain:
        _explain_send(conn, args, sender, kind, to_type, to_value, failed)
        return
    plan = None
    try:
        r = mailbox.via_dispatcher(conn, sender, to_type, to_value, args.body, args.reply, args.attach)
        herdr = adapters.herdr_agents() if args.require else None  # 외부 명령은 쓰기 잠금 밖에서
        now, tag_names = time.time(), args.tag
        if args.goal_orchestrator is not None:
            from stoner import goals
            lead = goals.orchestrator_target(conn, sender, kind, r.to_type, r.to_value, verified)
        with conn:
            if args.goal_orchestrator is not None:
                tag_names = [*tag_names, goals.register_orchestrator(conn, args.goal_orchestrator, lead, now, replace=True)]
            if args.require:
                # M8 강제: explain 과 같은 판정. 판정·저장·재판정을 한 쓰기 트랜잭션에서 (그 사이 다른 연결이 세션을
                # 등록하지 못함). refuse 면 메시지를 만들지 않음 (예외로 되돌림)
                if not conn.in_transaction:
                    conn.execute("BEGIN IMMEDIATE")
                plan = _capability_plan(conn, args, sender, kind, to_type, to_value, r, herdr)
                _refuse_if(plan, failed)
            if (not verified and kind == "handoff" and r.to_type == "session" and not changes_owner
                    and not args.scope and not args.ref and not args.ask and args.goal_orchestrator is None
                    and os.environ.get("STONER_DISPATCH_RESUME")):
                from stoner import dispatcher_resume
                verified = dispatcher_resume.verified(conn, sender, r.to_value)
                if not verified:
                    raise ValueError(dispatcher_resume.t("재개 세션을 확인할 수 없어 배정하지 않았습니다. 하위 작업이 끝난 뒤 다시 시도하세요."))
            ask_notes: list[str] = []
            msg_id = mailbox.send(conn, kind=kind, sender=sender, to_type=r.to_type, to_value=r.to_value, body=r.body,
                                  now=now, subject=args.subject, ticket_key=args.ticket, refs=args.ref,
                                  reply_to=args.reply, priority=args.priority, attach=r.attach, tags=tag_names,
                                  tag_new=args.tag_new, sender_verified=verified, reassign=args.reassign,
                                  supersedes=args.supersedes, lineage=lineage, choices=choices,
                                  follow_up=args.follow_up, scope=args.scope, notes=ask_notes)
            from stoner import remote
            attached = remote.attach_asks(conn, msg_id, args.ask, r.to_type, notes=ask_notes)
            if plan:
                # 저장 직후 실제 수신자로 다시 판정 (판정 뒤 들어온 세션도 이 메시지를 받으므로)
                plan = _capability_plan(conn, args, sender, kind, to_type, to_value, r, herdr)
                _refuse_if(plan, failed)
                engine_capabilities.record_plan(conn, msg_id, plan)  # L4 가 실행 시점에 이 판정으로 다시 확인
                if plan["enforcement"]["verdict"] == "warn":
                    _capability_warning(conn, plan, sender)
    except ValueError as e:
        from stoner import assignment
        if isinstance(e, assignment.Held):  # 보류는 전송 실패가 아니라 dispatcher 검토 대기: 안내 그대로, 종료 코드는 0 아님
            raise SystemExit(str(e))
        note = ""
        if (isinstance(e, mailbox.OutsideAttachDirs) and r.to_type == "channel" and len(args.attach or ()) == 1
                and not (args.reply or args.ask or args.tag_new)):  # S9: 첨부 하나만, 채널 기본 대화로
            from stoner import oprequest
            note = oprequest.refusal_note(oprequest.request_attachment(
                conn, sender, r.to_value, str(e.path), args.body, time.time(),
                source=args.ref[0].lstrip("#") if args.ref else None))
        raise failed(str(e) + note)
    print(msg_id)
    _tag_new_notice(conn, args.tag_new)
    for old, new in zip(dict.fromkeys(args.ask or []), attached):
        if old != new:
            print(remote.t("{old}: 버튼이 만료돼 새 token {new} 으로 다시 발급함", old=old, new=new), file=sys.stderr)
    from stoner import codextab
    closed = codextab.send_notice(conn, kind, r.to_type, r.to_value)
    for line in [*ask_notes, *([closed] if closed else []), *([r.notice] if r.notice else [])]:
        print(line, file=sys.stderr)
    if r.to_type != "top":
        _push(conn)


def _capability_plan(conn, args, sender, kind, to_type, to_value, r, herdr=None) -> dict:
    """explain 과 강제가 같이 쓰는 판정 (MCP send require 도 같은 engine_capabilities.send_plan)."""
    return engine_capabilities.send_plan(conn, sender=sender, kind=kind, to_type=to_type, to_value=to_value, routed=r,
                                         required=args.require, refs=args.ref, herdr=herdr)


def _refuse_if(plan: dict, failed) -> None:
    if reason := engine_capabilities.refusal(plan):
        raise failed(reason)


def _capability_warning(conn, plan: dict, sender: str) -> None:
    """warn: 보낸 뒤 경고를 stderr 로(매번), dispatcher 알림은 engine_capabilities.warn_dispatcher (MCP 와 같은 묶음 키)."""
    print(engine_capabilities.warning_line(plan), file=sys.stderr)
    engine_capabilities.warn_dispatcher(conn, plan, sender)


def _explain_send(conn, args, sender, kind, to_type, to_value, failed) -> None:
    """M8 explain-only: 평소 send 가 닿을 곳과 요구 능력 충족 여부만 보여 줌. 메시지·전달·대기자 변경 없음."""
    try:
        r = mailbox.via_dispatcher(conn, sender, to_type, to_value, args.body, args.reply, args.attach)
    except ValueError as e:
        raise failed(str(e))
    plan = _capability_plan(conn, args, sender, kind, to_type, to_value, r)
    if args.json:
        print(json.dumps(plan, ensure_ascii=False))
        return
    print(t("미리보기 (보내지 않음): {address} · 필요 능력 {required}",
            address=plan["address"], required=", ".join(plan["required"]) or "-"))
    if plan["notice"]:
        print(plan["notice"])
    for rec in plan["recipients"]:
        print(f"  {rec['session_id'][:8]} {rec['engine']}/{rec['transport'] or '-'} "
              + (t("부족: {caps}", caps=", ".join(rec["missing"])) if rec["missing"] else "ok"))
    print(t("추천 대상: {target} · 다음: {action}", target=plan["target"] or "-", action=plan["next_action"]))
    if plan["alternatives"]:
        print(t("대안: {ids}", ids=", ".join(plan["alternative_refs"])))
    if plan["required"]:
        e = plan["enforcement"]
        print(t("보내면: {verdict} (capability_routing={mode}, 명시 대상 {explicit})",
                verdict=e["verdict"], mode=e["mode"], explicit=e["explicit_mode"]))


def _push(conn, session=None) -> None:
    """Claude 외 세션(herdr)에 깨울 메시지 알림. Claude 는 rewake 대기자·hook-inject 가 처리."""
    with conn:
        results = adapters.push(conn, time.time(), session=session) if session else adapters.push(conn, time.time())
    for sid, result in results:
        print(f"  {sid[:8]}: {result}")


def cmd_deliver(args: argparse.Namespace) -> None:
    _push(store.connect(), args.session)


def _duration(value: str) -> float:
    """'24h'·'90m'·'2d'·'30s' → 초. 숫자만이면 시간."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*", value.lower())
    if not m:
        raise argparse.ArgumentTypeError(t("기간 형식: 24h·90m·2d"))
    return float(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400, "": 3600}[m.group(2)]


def _preview(body: str) -> list[str]:
    """받은 메시지 목록에 보일 줄: 본문 첫 줄. stoner 가 앞에 붙인 안내 줄(`[답장 → …]`·`[전달된 메시지 …]`·`[경유 요청 …]`)이면
    그 뒤 첫 본문 줄까지 (안내 줄만 보이고 정작 한 말이 가려지지 않게)."""
    out = []
    for line in body.splitlines():
        out.append(line)
        if not (line.startswith("[") and line.rstrip().endswith("]")) or len(out) >= 3:
            break
    return out or [""]


def _inbox_order(rows: list) -> list[tuple]:
    """받은 메시지 목록 순서: 안 읽은 채널 요청 → 안 읽은 나머지 → 읽은 것 (같은 묶음 안은 최신 순).
    같은 발신·제목의 event 는 최신 한 건만 남기고 나머지 ID 를 붙임 (반복 알림이 채널 요청을 밀어내지 않게).
    (메시지, 전달 시각, 확인 시각, 접힌 ID 목록) 목록."""
    rank = lambda r: 2 if r[2] else 0 if r[0].sender.startswith(mailbox.EXTERNAL_PREFIX) else 1
    out, kept = [], {}
    for m, delivered, acked in sorted(rows, key=rank):
        key = (m.sender, m.subject or m.body.split("\n", 1)[0], bool(acked)) if m.kind == "event" else None
        if key in kept:
            kept[key].append(m.id)
            continue
        out.append((m, delivered, acked, []))
        if key:
            kept[key] = out[-1][3]
    return out


def cmd_inbox(args: argparse.Namespace) -> None:
    session = None if args.all else _current_session(args.session)
    if not session and not args.all:
        raise SystemExit(t("세션을 알 수 없음 → --session 또는 --all"))
    conn = store.connect()
    since = getattr(args, "since", None)
    rows = mailbox.inbox(conn, session, 500, time.time() - since) if since else mailbox.inbox(conn, session)
    rows = [(*r, []) for r in rows] if args.all else _inbox_order(rows)
    for m, delivered, acked, folded in rows:
        status = shared.text("cli.inbox_all" if args.all else "mcp.read" if acked else "mcp.unread")
        when = time.strftime("%m-%d %H:%M", time.localtime(m.created_at))
        to = m.to_type + (f":{m.to_value}" if m.to_value else "")
        suffix, original = mailbox.head_marks(conn, m)
        sender = m.sender if m.sender.startswith(mailbox.EXTERNAL_PREFIX) else m.sender[:8]  # 채널 요청은 채널 이름까지
        print(f"#{m.id} {when} [{m.kind}/{m.state}] {status:<4} {mailbox.display_sender(sender)} → {mailbox.display_line(to)}"
              + suffix + (f"\n{original}" if original else ""))
        for line in mailbox.metadata_lines(m.ticket_key, m.subject, m.tags):
            print(line)
        for line in _preview(m.body):
            print(f"    {line}")
        if m.kind == "reply":
            from stoner import reply_choices
            if choices := reply_choices.for_message(conn, m.id):
                print(f"    {reply_choices.heading()}")
                for line in reply_choices.display(choices).splitlines():
                    print(f"    {line}")
        if task_line := mailbox.assignment_line(conn, m):
            print(task_line)
        if line := mailbox.scope_line(conn, m):
            print(line)
        if folded:
            print("    " + shared.text("cli.inbox_folded", n=len(folded),
                              ids=" ".join(f"#{i}" for i in folded[:10]) + (" …" if len(folded) > 10 else "")))
    # #244: 깨우기 알림을 받은 Codex 가 읽는 곳. 열린 handoff 의 ack·착수 안내 (--all 은 남의 것도 섞여 생략)
    if not args.all:
        from stoner import autonomy
        if any(m.kind == "handoff" for m, *_ in rows) and (policy := autonomy.context(conn, session)):
            print(policy)
        for line in mailbox.handoff_lines(conn, [m for m, *_ in rows]):
            print(line)


def cmd_memo(args: argparse.Namespace) -> None:
    from stoner import memo
    conn = store.connect()
    now = time.time()
    try:
        until = memo.parse_until(args.until, now) if args.until else None
    except ValueError:
        raise SystemExit(t("--until 형식: 2026-11-22 또는 24h·3d"))
    title = getattr(args, "title", None)
    if title is not None and (any(value is not None for value in (args.done, args.undo, args.show, args.stale, args.search))
                              or args.by_kind or args.all):
        raise SystemExit(t("--title 은 메모를 남기거나 고칠 때만 사용"))
    if args.done is not None or args.undo is not None:
        try:
            m = memo.done(conn, args.done if args.done is not None else args.undo, now, undo=args.undo is not None,
                          source=args.source, until=until)
        except (KeyError, ValueError) as e:
            raise SystemExit(e.args[0])
        print(memo.line(m, now, store.work_root()))
        return
    literal = getattr(args, "literal", None)
    if literal is not None and args.text:
        raise SystemExit(t("--text 와 위치 인자 중 하나로 메모 내용 지정"))
    text = literal.strip() if literal is not None else " ".join(args.text).strip()
    if literal is not None and not text and title is None:
        raise SystemExit(t("메모 내용이 비어 있음"))
    hint = memo.long_line_hint(text, title)
    try:
        content = memo.with_title(text, title)
    except ValueError as e:
        raise SystemExit(str(e))
    # 사람이 터미널에서 직접 친 것만 origin=terminal (세션 없음 + 에이전트 표지 없는 TTY, guard_exception 과 같은 판정)
    human = "terminal" if _current_session(args.session) is None and exception_mod.person_at_terminal() else None
    if args.edit is not None:
        try:
            m = memo.edit(conn, args.edit, content, kind=args.kind, source=args.source, until=until, now=now, origin=human)
        except (KeyError, ValueError) as e:
            raise SystemExit(e.args[0])
        print(memo.line(m, now, store.work_root()))
        if hint:
            print(hint, file=sys.stderr)
        return
    if title is None and literal is None and text and memo.command_word(text):
        raise SystemExit(memo.t("'{word}' 는 메모로 남기지 않음 — 하위 명령이 아님. 목록: stoner memo (--by-kind·--stale·--all), "
                                "한 건: --show ID, 닫기: --done ID, 고치기: --edit ID. 이 낱말을 저장하려면 stoner memo --text {word}",
                                word=text))
    if content and title is None:  # 새 메모는 제목 필수 (고치기·예전 메모는 그대로)
        raise SystemExit(memo.t("새 메모는 제목 필수 → stoner memo --title \"한 줄 제목\" \"내용\""))
    if content:
        try:
            mid = memo.add(conn, content, now, author=_current_session(args.session), ticket=args.ticket, cwd=os.getcwd(),
                           kind=args.kind, source=args.source, until=until, origin=human,
                           for_user=getattr(args, "for_user", False))
        except ValueError as e:
            raise SystemExit(e.args[0])
        print(memo.line(memo.get(conn, mid), now, store.work_root()))
        if hint:
            print(hint, file=sys.stderr)
        return
    # 터미널에서 볼 때만 화면 폭에 맞게 접음 (파이프·에이전트는 줄을 그대로 받음)
    cols = shutil.get_terminal_size().columns if sys.stdout.isatty() else 0
    if args.show is not None:
        m = memo.get(conn, args.show)
        if not m:
            raise SystemExit(memo.t("메모 #{id} 없음", id=args.show))
        print(memo.full(m, now, store.work_root(), cols))
        return
    if args.stale is not None:
        print(memo.stale_listing(conn, now, args.stale, store.work_root(), cols))
        return
    if args.by_kind:
        print(memo.by_kind(conn, now, store.work_root(), ticket=args.ticket, cols=cols))
        return
    rows = memo.find(conn, include_done=args.all, unit=args.ticket, query=args.search, kind=args.kind)
    if rows:
        print(memo.listing(rows, now, store.work_root(), cols))
    if not rows:
        print(t("메모 없음"))


def cmd_ack(args: argparse.Namespace) -> None:
    session = _current_session(args.session)
    if not session:
        raise SystemExit(t("세션을 알 수 없음 → --session"))
    conn = store.connect()
    try:
        with conn:
            mailbox.ack(conn, args.id, session, time.time(), args.state)
    except ValueError as e:  # M1b: 지난 배정의 ACK (assignment.Stale·Ambiguous), M1c: 만료(Expired) — 아무것도 안 바뀜
        from stoner import assignment
        assignment.record_refusal(conn, e, time.time())
        raise SystemExit(str(e))
    print(shared.text("mcp.acked", id=args.id) + (f" → {args.state}" if args.state else ""))


CONFIG_KEYS = {"summarizer": "report 요약 문단을 쓸 명령 (stdin 프롬프트 → stdout, 예: claude -p)", "doctor_command": "top 도구의 AI 진단 명령 (stdin 점검 결과·로그 → stdout, 기본값은 dispatcher 엔진에 따름)","root": "작업 폴더", "jira_url": "Jira 티켓 주소 앞부분 (…/browse/)", "slack_webhook": "report 를 보낼 Slack webhook",
               "lang": "표시 언어 ko|en",
               "reminders_list": "미리알림에 보낼 목록 이름 (기본 stoner)",
               "reminders_title": "미리알림 제목: body(기본, 본문 첫 줄·비밀값 가림) | id(stoner 메모 #ID 만)",
               "report_palette": "report HTML 색: random(기본, 만들 때마다 무작위) · sage · latte · tokyonight · whitegithub 등",
               "telegram_allowed_users": "stoner listen 이 받을 Telegram user_id (쉼표로 여럿)",
               "slack_allowed_users": "stoner listen 이 받을 Slack user_id (쉼표로 여럿)",
               "slack_memos": "Slack 공개 채널 요약·링크를 다른 로컬 에이전트와 공유. off(기본, 기존 메모·미리알림 유지) | on(메모) | reminders(확정 기한도 연동, stoner install-reminders 필요)",
               "slack_mode": "Slack 채널 모드 app|relay (relay: stoner channel link, app: stoner channel setup slack --mode app)",
               "slack_relay_url": "Slack relay 서버 주소",
               "relay_link": "on 이면 개인 앱·Telegram 과 함께 relay 로 다른 사람 요청도 받음 (켜기: stoner channel link relay, 기본 off)",
               "relay_seal": "on 이면 지문을 대조한 상대에게만 본문 봉인 후 보냄 (기본 off)",
               "slack_visitor_requests": "on 이면 개인 앱의 외부 요청을 보류하고 소유자에게 승인 요청 (기본 off)",
               "relay_allowed_users": "relay_link 로 연결한 내 Slack user_id (stoner channel link relay 가 채움)",
               "relay_approval": "local 이면 받은 요청을 개인 앱·Telegram 에서 승인 (바꾸기: stoner peer approval relay|local, 기본 relay)",
               "slack_relay_remote": "on 이면 relay 모드에서도 권한 확인 버튼·입력 대기 답장·직접 연결을 처리 (기본 off)",
               "slack_codex_approval_notices": "off 면 Slack의 Codex 승인 대기 상태 알림 끔 (기본 on)",
               "slack_relay_guard": "off 면 relay 로 온 명령을 받은 세션에 도구 제한 표시를 안 붙임 (기본 on)",
               "dispatcher_command": "dispatcher 가 없을 때 stoner listen 이 띄울 명령 ({session_id} {prompt} {cwd} {claude} 치환)",
               "worker_engine": "새 작업 세션 기본 엔진: claude(기본) | codex",
               "worker_model": "새 작업 세션 기본 모델 (비우면 엔진 기본값)",
               "worker_light_engine": "--light 작업 세션 엔진: claude | codex (비우면 worker_engine)",
               "worker_light_model": "--light 작업 세션 모델 (비우면 같은 엔진의 기본 설정 사용)",
               "worker_permission_mode": "권한 생략 모드: auto(기본, 승인된 폴더에서 자동) | explicit(--bypass 를 쓸 때만)",
               "worker_permission_bypass_dirs": "이 폴더(하위 포함)에서 띄우는 작업 세션은 권한 확인 생략: Claude bypassPermissions, "
                                                "Codex --ask-for-approval never (sandbox 유지). JSON 목록이나 쉼표로 여럿, 기본 빈 목록. 터미널 승인 필요",
               "trusted_roots": "root 밖이지만 send --to new 로 작업 세션을 띄워도 되는 폴더(하위 포함). JSON 목록이나 쉼표로 여럿, "
                                "기본 빈 목록. 터미널 승인 필요 (일회 승인 카드의 /run always <코드> 로도 더함)",
               "dispatcher_cwd": "새 dispatcher 를 띄울 고정 폴더 ({cwd}, 그 폴더의 CLAUDE.md·메모리가 읽힘. 비우면 작업 폴더)",
               "dispatcher_principles": "새 dispatcher 가 시작하면 먼저 읽을 내 원칙 파일 (상대 경로는 dispatcher_cwd 기준. 비우면 stoner 기본 원칙, off 면 끔)",
               "attach_dirs": "send --attach 로 채널에 보낼 수 있는 폴더 (report 폴더 외 추가, 콜론으로 여럿)",
               "bug_repo": "stoner bug 가 이슈를 올릴 GitHub 레포 (owner/name, 기본 bitg4after/stoner)",
               "bug_mask_words": "stoner bug 가 공개 본문에서 더 가릴 낱말 (쉼표로, 회사·제품·고객 이름 등)",
               "incident_notify": "new 면 처음 보는 사건(오류·느림)을 채널에 한 번 알림 + [제보] 버튼 (기본 끔)",
               "update_channel": "stoner update 가 받는 곳 main(기본: upstream 브랜치)|release(서명 확인한 v* 태그만)",
               **{k: help_ for k, (_, help_) in watchdog.SETTINGS.items()},
               **mailbox.SETTINGS,
               **net_inbox.SETTINGS,
               watchdog.WAKE_TERMINAL: watchdog.WAKE_TERMINAL_HELP,
               guard.FAST_READ: "Claude 읽기 전용 판정: allow(기본) · quiet(Claude 에 맡김) · off(끔)",
               "approval_gate_window_days": "승인 원장 전환 gate 의 누락률을 셀 최근 기간 (일, 기본 7)",
               "guard_evaluator": "guard Bash 판정기: legacy(기본) · table(M4 판정 표, 검색어·메시지 글은 묻지 않음, 터미널 승인 필요)",
               "remote_answer": "off 면 권한 확인·입력 대기를 채널로 안 보냄 (기본 on)",
               "remote_remind_sec": "열린 확인창 재알림 간격 (초, 기본 600, 0이면 끔)",
               "remote_answer_ttl_sec": "권한 확인 버튼 유효 시간 (초, 기본 600)",
               "remote_approval_hours": "채널 원격 승인 세션 길이 (시간, 기본 8, 최대 24, 0이면 끔 — 그동안 위험 작업도 버튼)",
               "remote_hook_wait_sec": "stoner 가 띄운 Claude 작업 세션의 권한 확인을 hook 이 채널·웹 답을 기다려 직접 허용·거부하는 시간(초). "
                                       "지나면 평소 확인 창. 0 이면 끔 (기본 90)",
               "remote_away": "on 이면 자리 비움: 권한 확인을 채널 답으로 결정 (Telegram /away on|off)",
               "remote_away_policy": "자리 비움 중 원격 허용 범위 safe(기본: 읽기·worktree 안 편집·읽기 전용 명령만)|legacy(위험 패턴만 거름)",
               "remote_safe_commands": "자리 비움 중 원격 허용할 읽기 전용 명령 추가 (쉼표로, 예: make lint)",
               "remote_safe_mcp": "보호 중인 세션에서 외부로 내보내기 확인 없이 쓸 MCP 도구 (쉼표로, 이름 전체 일치)",
               "remote_via_dispatcher": "buttons(기본): 버튼으로 답하는 권한 확인만 채널로 바로, 위험 작업·질문·알림은 dispatcher 를 거침 · on: 모두 거침 · off: 모두 바로",
               "remote_relay_max_sec": "remote_via_dispatcher on 일 때: 버튼으로 답하는 권한 확인을 dispatcher 가 이만큼(초) 보내지 않으면 stoner 가 대신 보냄 (기본 0 = 끔)",
               "remote_dispatcher_danger_detail": "위험 작업 권한 확인을 dispatcher 에 넘길 때 비밀값을 가린 전문·요약(종류·대상·force·작업 폴더)을 붙임 (기본 on, 채널 글은 늘 가림)",
               **{k: help_ for k, (_, help_) in account.SETTINGS.items()},
               **{k: help_ for k, (_, help_) in failover.SETTINGS.items()},
               **{k: help_ for k, (_, help_) in memo.SETTINGS.items()},
               **{k: help_ for k, (_, help_) in tasks.SETTINGS.items()},
               **{k: help_ for k, (_, help_) in assignment.SETTINGS.items()},
               **{k: help_ for k, (_, help_) in lease_failover.SETTINGS.items()},
               **{k: help_ for k, (_, help_) in waittab.SETTINGS.items()},
               **{k: help_ for k, (_, help_) in lanes.SETTINGS.items()},
               **{k: help_ for k, (_, help_) in model_policy.SETTINGS.items()},
               **{k: help_ for k, (_, help_) in nudge.SETTINGS.items()},
               **{k: help_ for k, (_, help_) in incident.SETTINGS.items()},
               **{k: help_ for k, (_, help_) in journal.SETTINGS.items()},
               **{k: help_ for k, (_, help_) in scope_mod.SETTINGS.items()},
               **{k: help_ for k, (_, help_) in exception_mod.SETTINGS.items()},
               **{k: help_ for k, (_, help_) in workapprove.SETTINGS.items()},
               **{k: help_ for k, (_, help_) in engine_capabilities.SETTINGS.items()},
               **{k: help_ for k, (_, help_) in engine_contract.SETTINGS.items()},
               "news_digest": "소식함 켜기 (on | off, 기본 off)",
               "news_summarizer": "소식함 요약 명령 (기본 claude -p --model sonnet)",
               **userrun.SETTINGS}
# 사람이 터미널에서 승인한 값만 쓰는 설정: 셸로 실행하는 명령 + 사용자 승인 원격 실행의 켜기·대화·폴더·승인 사용자
# + M3 범위 판정 켜기 (scope_matching=on 은 승인된 값일 때만 허용, compare·off 는 승인 없이도 그대로)
# + M4 판정 표·일회 예외 켜기 (guard_evaluator=table·guard_exceptions=on 은 승인된 값일 때만, legacy·off 는 그대로)
# + M8 능력 강제 (capability_routing·capability_routing_explicit=enforce 는 승인된 값일 때만, 아니면 warn)
# + M1c-2 배정 failover 켜기 (assignment_failover=on 은 승인된 값일 때만 새 세션을 띄움, off 는 그대로)
# + L4 전달 방식별 계약 경로 켜기 (engine_contract_*=on 은 승인된 값일 때만, off 는 기존 push 그대로)
WORKER_BYPASS = "worker_permission_bypass_dirs"  # ingress.WORKER_BYPASS (cli 는 ingress 를 늦게 읽음)
TRUSTED_ROOTS = "trusted_roots"  # ingress.TRUSTED_ROOTS: 같은 터미널 숫자 승인
DIR_LISTS = (WORKER_BYPASS, TRUSTED_ROOTS)
APPROVED_KEYS = (*store.APPROVED_COMMANDS, "news_summarizer", *userrun.NUMBERED, scope_mod.SETTING, guard.EVALUATOR, exception_mod.SETTING,
                 *engine_capabilities.ENABLING, lease_failover.SETTING, *engine_contract.ENABLING, *workapprove.ENABLING,
                 *DIR_LISTS)
# 에이전트 표지 없는 터미널에서 화면의 숫자를 따라 쳐야 승인되는 설정 → 승인이 필요한 켜는 값 (M4 와 같은 경로)
# assignment_failover 는 같은 절차(approve_at_terminal)를 자기 분기에서 씀 (값 검증·off 처리가 달라서)
# + 작업 단위 승인의 분류별 끄기 (guard.<분류>=off 는 승인된 값일 때만, on 은 그대로)
NUMBER_APPROVED = {**exception_mod.ENABLING, **engine_capabilities.ENABLING, **engine_contract.ENABLING,
                   **workapprove.ENABLING}


def _approved(conn, key: str, value: str) -> bool:
    """표시용 승인 판정: 쓰기 없음 (store.command_approved 는 처음 부를 때 승인 이전을 기록함, #176 리뷰 2)."""
    return store.command_approved_view(conn, key, value)


def _effective(conn, key: str) -> str | None:
    """켜는 값에 승인이 필요한 설정의 실제 적용값. 각 모듈의 판정(guard.evaluator·guard_exception.enabled·
    engine_capabilities.mode·scope.mode·lease_failover.enabled·engine_contract.enabled_targets)과 같은 규칙을
    쓰기 없는 승인 판정으로 다시 계산 (같음은 tests/test_config_effective.py 가 확인). 값을 그대로 쓰는 설정은 None."""
    get = store.get_setting
    if key == guard.EVALUATOR:
        value = get(conn, key, "legacy").strip()
        return "table" if value == "table" and _approved(conn, key, value) else "legacy"
    if key == exception_mod.SETTING:
        value = get(conn, key, "off").strip()
        on = value == "on" and _approved(conn, key, value) and _effective(conn, guard.EVALUATOR) == "table"
        return "on" if on else "off"
    if key in (engine_capabilities.MODE, engine_capabilities.EXPLICIT):
        allowed = engine_capabilities.MODES if key == engine_capabilities.MODE else engine_capabilities.EXPLICIT_MODES
        value = get(conn, key, engine_capabilities.SETTINGS[key][0]).strip()
        if value not in allowed or (value == engine_capabilities.ENABLING[key] and not _approved(conn, key, value)):
            return "warn"
        return value
    if key == scope_mod.SETTING:
        value = get(conn, key, "compare").strip().lower()
        if value == "off":
            return "off"
        return "on" if value == "on" and _approved(conn, key, get(conn, key, "")) else "compare"
    if key == lease_failover.SETTING:
        raw = get(conn, key, "")
        return "on" if raw.strip().lower() == "on" and _approved(conn, key, raw) else "off"
    if key in workapprove.ENABLING:
        return workapprove.effective(conn, key, _approved)
    if key in engine_contract.ENABLING:
        value = get(conn, key, "off").strip()
        return "on" if value == "on" and _approved(conn, key, value) else "off"
    return None


# 켜기 설정이 실제로 쓰이려면 함께 승인돼 있어야 하는 설정 (#176 리뷰 3)
_NEEDS = {"run_ai_explain": ("run_explain_command",), userrun.ENABLED: ()}
_ON = ("on", "1", "true", "yes")


def _blocked_by(conn, key: str) -> str | None:
    """승인된 켜기 값이 다른 설정 때문에 쓰이지 않는 이유 (없으면 None). 채널·TLS 처럼 실행할 때만 보는 조건은 빼고
    설정만 봄. 원격 실행은 실행 진입점과 같은 판정(userrun.load, 채널 없이·쓰기 없는 승인 판정)을 그대로 씀
    (#176 2차 리뷰 ①)."""
    from stoner import explain
    if key == userrun.ENABLED:
        return userrun.load(conn, approved=_approved)[1]
    for dep in _NEEDS.get(key, ()):
        value = store.get_setting(conn, dep, "").strip()
        if not value:
            return t("{key} 없음", key=dep)
        if not _approved(conn, dep, store.get_setting(conn, dep, "")):
            return t("{key} 승인 안 됨", key=dep)
        if dep == "run_explain_command" and not explain.tools_off(value):
            return t("{key} 도구가 켜져 있음 (claude 는 --tools \"\")", key=dep)
    return None


def _approval_note(conn, key: str, value: str) -> str:
    """config get 의 저장값 옆 표시: 승인 여부와, 저장값과 다르면 실제 적용값. 승인이 필요 없는 값·빈 값은 ''
    (2026-12-06 동작 테스트: capability_routing=enforce 가 승인 안 돼 warn 으로 돌았는데 저장값만 보였음).
    아무것도 기록하지 않음."""
    raw = value.strip()
    if key not in APPROVED_KEYS or not raw:
        return ""
    effective = _effective(conn, key)
    if effective is None:  # 명령·원격 실행 설정: 승인한 값만 씀 (off 는 승인과 무관)
        if raw.lower() == "off":
            return ""
        if not _approved(conn, key, value):
            return t("(승인 안 됨 → 쓰지 않음)")
        on = raw.lower() == "on" if key == "run_ai_explain" else raw.lower() in _ON  # explain.command · userrun.load 기준
        if key in _NEEDS and on and (why := _blocked_by(conn, key)):
            return t("(승인됨 → 실제 {value}: {why})", value="off", why=why)
        return t("(승인됨)")
    enabling = NUMBER_APPROVED.get(key, "on")
    if raw.lower() != enabling:  # 끄는 값·기본값은 승인 없이 그대로 쓰임
        return ""
    if not _approved(conn, key, value):
        return t("(승인 안 됨 → 실제 {value})", value=effective)
    return t("(승인됨)") if effective == enabling else t("(승인됨 → 실제 {value})", value=effective)


def _why_suffix() -> str:
    """터미널 승인을 못 한 이유 (표지 변수 이름만, #264). 사람이 터미널에 있었으면 (숫자가 틀림 등) 빈 글자."""
    why = exception_mod.blocker()
    return f" ({why})" if why else ""


def _not_approved() -> str:
    return t("승인 안 함 (에이전트 세션·스크립트가 아닌 터미널에서 화면의 숫자를 입력해야 함)") + _why_suffix()


def _approve(conn, key: str) -> None:
    """셸로 실행하는 설정의 지금 값을 승인. 터미널에서 사람이 값을 보고 y 를 눌러야 함."""
    if key not in APPROVED_KEYS:
        raise SystemExit(t("승인할 설정 아님: {key} ({keys})", key=key, keys=" · ".join(APPROVED_KEYS)))
    if key in NUMBER_APPROVED:  # M4 판정 표·일회 예외·M8 강제: 에이전트 표지 없는 터미널에서 숫자를 따라 칠 때만
        value = store.get_setting(conn, key, "")
        if value != NUMBER_APPROVED[key]:
            raise SystemExit(t("{key}={value} 는 승인이 필요 없음", key=key, value=value or "-"))
        if not exception_mod.approve_at_terminal(conn, key, value):  # 숫자를 기다리는 동안 쓰기 잠금 없음
            raise SystemExit(_not_approved())
        print(t("{key} 승인", key=key))
        return
    if key in DIR_LISTS:  # 권한 생략 폴더·추가 작업 루트: 같은 터미널 숫자 승인 (빈 값은 승인이 필요 없음)
        value = store.get_setting(conn, key, "")
        if not value.strip():
            raise SystemExit(t("{key}={value} 는 승인이 필요 없음", key=key, value="-"))
        if not exception_mod.approve_at_terminal(conn, key, value):
            raise SystemExit(_not_approved())
        print(t("{key} 승인", key=key))
        return
    if key == lease_failover.SETTING:  # M1c-2 배정 failover: M4 와 같은 터미널 승인 (에이전트 표지 없음·숫자·값 세대 대조)
        value = store.get_setting(conn, key, "")
        if value != "on":
            raise SystemExit(t("{key}={value} 는 승인이 필요 없음", key=key, value=value or "-"))
        if not exception_mod.approve_at_terminal(conn, key, value):  # 숫자를 기다리는 동안 쓰기 잠금 없음
            raise SystemExit(_not_approved())
        print(t("{key} 승인", key=key))
        return
    if not sys.stdin.isatty():
        raise SystemExit(t("config approve 는 터미널에서만 (에이전트·스크립트가 승인하지 못하게)"))
    value = store.get_setting(conn, key, "")
    if key in userrun.NUMBERED:  # 값을 보여 주고 화면의 숫자를 따라 치게 함 (숫자를 기다리는 동안 쓰기 잠금 없음)
        if not userrun.approve_at_terminal(conn, key, value):
            raise SystemExit(t("승인 안 함"))
        print(t("{key} 승인", key=key))
        return
    print(f"{key} = {value or '-'}")
    if input(t("이 명령을 실행해도 됨? [y/N] ")).strip().lower() != "y":
        raise SystemExit(t("승인 안 함"))
    store.approve_setting(conn, key)
    print(t("{key} 승인", key=key))


def slack_lane_conflict(conn) -> bool:
    from stoner.channels.slack import cli as slack_cli
    return slack_cli.lane_conflict(conn)


def _config_key(key: str) -> str:
    if key.startswith(("autonomy.", "report_hours.")):
        raise SystemExit("use role set ROLE --autonomy LEVEL or goal set NAME --autonomy LEVEL (--report-hours N)")
    return key


def cmd_config(args: argparse.Namespace) -> None:
    if args.action in ("set", "unset") and args.key:
        _config_key(args.key)
    if args.action == "set" and args.key == "news_summarizer":
        from stoner import news
        if not news.COMMAND.fullmatch(args.value):
            raise SystemExit("news_summarizer: claude -p --model MODEL")
    conn = store.connect()
    with conn:
        if args.action == "set":
            if args.key == "lang":
                i18n.set_lang(conn, args.value)
            elif args.key == "worker_permission_mode":
                from stoner.ingress import WORKER_PERMISSION_MODES
                if args.value not in WORKER_PERMISSION_MODES:
                    raise SystemExit(f"{args.key}: {' | '.join(WORKER_PERMISSION_MODES)}")
                store.set_setting(conn, args.key, args.value)
            elif args.key in ("worker_engine", "worker_light_engine"):
                from stoner.ingress import DEFAULT_MODELS
                if args.value not in DEFAULT_MODELS:
                    raise SystemExit(f"{args.key}: {' | '.join(DEFAULT_MODELS)}")
                store.set_setting(conn, args.key, args.value)
            elif args.key in model_policy.SETTINGS:
                try:
                    model_policy.validate(args.key, args.value)
                except ValueError as e:
                    raise SystemExit(str(e)) from None
                store.set_setting(conn, args.key, args.value)
            elif args.key in ("worker_model", "worker_light_model"):
                from stoner.ingress import WORKER_MODELS, worker_launch_profile
                if not any(args.value in models for models in WORKER_MODELS.values()):
                    try:
                        profile, _ = worker_launch_profile(conn, None, args.value, args.key == "worker_light_model")
                    except ValueError as exc:
                        raise SystemExit(f"{args.key}: {exc}") from exc
                    print(profile.worker_model_label(), file=sys.stderr)
                store.set_setting(conn, args.key, args.value)
            elif args.key == guard.FAST_READ:
                value = (args.value or "").strip().lower()
                if value not in guard.FAST_READ_MODES:
                    raise SystemExit(f"{guard.FAST_READ}: {' | '.join(guard.FAST_READ_MODES)}")
                store.set_setting(conn, guard.FAST_READ, value)
            elif args.key == "report_palette":
                from stoner import palettes
                value = palettes.slug(args.value)
                if value != "random" and value not in palettes.NAMES:
                    raise SystemExit(t("모르는 팔레트: {v} (random · {names})", v=args.value, names=" · ".join(palettes.NAMES)))
                store.set_setting(conn, args.key, value)
            elif args.key == guard.EVALUATOR and args.value not in ("legacy", "table"):
                raise SystemExit("guard_evaluator: legacy | table")
            elif args.key == exception_mod.SETTING and args.value not in ("off", "on"):
                raise SystemExit("guard_exceptions: off | on")
            elif args.key == engine_capabilities.MODE and args.value not in engine_capabilities.MODES:
                raise SystemExit(f"{args.key}: {' | '.join(engine_capabilities.MODES)}")
            elif args.key == engine_capabilities.EXPLICIT and args.value not in engine_capabilities.EXPLICIT_MODES:
                raise SystemExit(f"{args.key}: {' | '.join(engine_capabilities.EXPLICIT_MODES)}")
            elif args.key in engine_contract.SETTINGS and args.value not in engine_contract.TARGET_VALUES:
                raise SystemExit(f"{args.key}: {' | '.join(engine_contract.TARGET_VALUES)}")
            elif (args.key == "news_digest" or args.key in workapprove.SETTINGS) and args.value not in ("on", "off"):
                raise SystemExit(f"{args.key}: on | off")
            elif args.key in DIR_LISTS:
                from stoner import ingress
                # 값이 바뀌면 이전 승인은 늘 지움. 빈 목록이 아니면 터미널 숫자 승인 뒤에만 씀 (ingress.bypass_dirs) —
                # 작업 세션이 이 값을 넓혀 스스로 권한 생략을 얻지 못하게
                try:
                    dirs = ingress.parse_bypass_dirs(args.value, args.key)
                except ValueError as e:
                    raise SystemExit(str(e)) from e
                value = json.dumps(dirs, ensure_ascii=False) if dirs else ""
                store.set_setting(conn, args.key, value)
                exception_mod.forget(conn, args.key)
                if value and not exception_mod.approve_at_terminal(conn, args.key, value):
                    print(t("{key} 저장. 승인 안 됨 → 터미널에서 stoner config approve {key}", key=args.key)
                          + _why_suffix())
            elif args.key == lease_failover.SETTING:
                if args.value not in ("off", "on"):
                    raise SystemExit(f"{lease_failover.SETTING}: off | on")
                # 값이 바뀌면 이전 승인·기다리던 승인은 늘 지움. 켜는 값만 승인: M4 와 같은 절차 (approve_at_terminal —
                # 새 값을 커밋한 뒤 쓰기 잠금 없이 숫자를 기다리고, 입력 뒤 값·대기 표지가 그대로일 때만 승인)
                store.set_setting(conn, args.key, args.value)
                exception_mod.forget(conn, args.key)
                if args.value == "on":
                    if not exception_mod.approve_at_terminal(conn, args.key, args.value):
                        print(t("{key} 저장. 승인 안 됨 → 터미널에서 stoner config approve {key}", key=args.key)
                              + _why_suffix())
            elif args.key == "reminders_title" and args.value not in ("body", "id"):
                raise SystemExit("reminders_title: body | id")
            elif args.key == "slack_memos" and args.value not in ("off", "on", "reminders"):
                raise SystemExit("slack_memos: off | on | reminders")
            elif args.key in ("relay_link", "relay_seal", "slack_visitor_requests") and args.value not in ("off", "on"):
                raise SystemExit(f"{args.key}: off | on")
            elif args.key == "relay_link" and args.value == "on" and slack_lane_conflict(conn):
                raise SystemExit(t("주 채널이 이미 relay 라 함께 쓸 수 없음 → 개인 앱으로 나누기: stoner channel split"))
            elif args.key == "relay_approval":  # relay 와 이 PC 를 함께 바꿔야 함
                raise SystemExit("stoner peer approval relay|local")
            elif args.key == "update_channel" and args.value not in ("main", "release"):
                raise SystemExit(t("update_channel: main | release"))
            elif args.key == nudge.DAY and args.value.strip().lower() not in nudge.DAYS:
                raise SystemExit(f"{nudge.DAY}: {' | '.join(nudge.DAYS)}")
            elif args.key == nudge.AT and not nudge.parse_at(args.value):
                raise SystemExit(f"{nudge.AT}: HH:MM")
            elif args.key in NUMBER_APPROVED:
                store.init_approvals(conn)
                exception_mod.stage_numbered_setting(conn, args.key, args.value)
                if args.value == NUMBER_APPROVED[args.key] and not exception_mod.approve_at_terminal(conn, args.key, args.value):
                    print(t("{key} 저장. 승인 안 됨 → 사람이 터미널에서 stoner config approve {key}", key=args.key)
                          + _why_suffix())
            else:
                if args.key in APPROVED_KEYS:
                    store.init_approvals(conn)
                store.set_setting(conn, args.key, args.value)
                if args.key in userrun.NUMBERED:
                    # 승인 기록은 터미널에서 값을 확인한 때만 남기고, 아니면 지움: 예전 승인 기록이 남아 있으면 세션이
                    # 값을 껐다가(off) 같은 값(on)으로 되돌리는 것만으로 다시 승인된 것처럼 됨.
                    # 새 값·이전 승인 무효화는 숫자를 묻기 전에 커밋됨 (approve_at_terminal, #152 와 같은 방식)
                    off = args.key == userrun.ENABLED and args.value.strip().lower() not in ("on", "1", "true", "yes") \
                        or args.key == userrun.TOP_APPROVE and args.value.strip().lower() not in ("button", "auth")
                    userrun.forget_approval(conn, args.key)
                    if not off and not userrun.approve_at_terminal(conn, args.key, args.value):
                        print(t("{key} 저장. 승인 안 됨 → 터미널에서 stoner config approve {key}", key=args.key))
                elif args.key in APPROVED_KEYS:
                    if sys.stdin.isatty():  # 사람이 터미널에서 친 값만 승인 (에이전트·스크립트가 바꾼 값은 실행 전에 확인)
                        store.approve_setting(conn, args.key)
                    else:
                        print(t("{key} 저장. 터미널이 아니라 실행 전에 확인 필요 → stoner config approve {key}", key=args.key))
        elif args.action == "approve":
            _approve(conn, args.key)
        elif args.action == "unset":
            conn.execute("DELETE FROM setting WHERE key = ?", (args.key,))
            if args.key in userrun.NUMBERED:  # 승인 기록도 지움 (같은 값을 터미널 없이 다시 넣어도 승인으로 보지 않게)
                userrun.forget_approval(conn, args.key)
            if args.key in NUMBER_APPROVED:
                exception_mod.forget(conn, args.key)
            if args.key == lease_failover.SETTING:
                exception_mod.forget(conn, args.key)
        if args.action in ("set", "unset") and args.key in nudge.SETTINGS:
            nudge.reset(conn)
    keys = [args.key] if args.key else list(CONFIG_KEYS)
    for key in keys:
        value = guard.fast_read_mode(conn) if key == guard.FAST_READ else store.get_setting(conn, key, "")
        if key == "slack_memos" and not value:
            value = "off"
        elif key == "slack_webhook" and value:
            value = value[:30] + "…"  # webhook 주소는 비밀값이라 앞부분만
        elif note := _approval_note(conn, key, value):
            value = f"{value} {note}"
        print(f"{key:<18} {value or '-':<50} {config_help(key)}")


def config_help(key: str) -> str:
    """config 키 설명 (지금 언어). 설명은 키를 정의한 모듈의 번역표로."""
    tr = watchdog.t if key in watchdog.SETTINGS or key == watchdog.WAKE_TERMINAL \
        else mailbox.t if key in mailbox.SETTINGS else account.t if key in account.SETTINGS \
        else failover.t if key in failover.SETTINGS else memo.t if key in memo.SETTINGS \
        else tasks.t if key in tasks.SETTINGS else waittab.t if key in waittab.SETTINGS \
        else model_policy.t if key in model_policy.SETTINGS \
        else lanes.t if key in lanes.SETTINGS else nudge.t if key in nudge.SETTINGS \
        else net_inbox.t if key in net_inbox.SETTINGS else userrun.t if key in userrun.SETTINGS \
        else incident.t if key in incident.SETTINGS else journal.t if key in journal.SETTINGS \
        else scope_mod.t if key in scope_mod.SETTINGS \
        else lease_failover.t if key in lease_failover.SETTINGS \
        else exception_mod.t if key in exception_mod.SETTINGS \
        else workapprove.t if key in workapprove.SETTINGS \
        else engine_capabilities.t if key in engine_capabilities.SETTINGS \
        else engine_contract.t if key in engine_contract.SETTINGS else t
    return tr(CONFIG_KEYS[key])


class _Parser(argparse.ArgumentParser):
    """옵션 줄임말(argparse 접두어 허용) 금지. guard 가 옵션 이름 글자로 판정하므로 줄임말이 통하면 우회됨
    (`stoner log --fil listen` → --file · `stoner send --fro x` → --from · `stoner guard --of all` → --off).
    add_subparsers 가 parser_class=type(self) 를 써서 하위 명령 파서도 모두 이 클래스."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)


def cmd_move(args: argparse.Namespace) -> None:
    """stoner move --to orca <세션>…: 하나라도 못 옮기면 종료 코드 1."""
    from stoner import move
    conn = store.connect()
    failed = False
    for ref in args.sessions:
        ok, name, text = move.move(conn, ref, args.dry_run)
        print(f"{name} — {text}")
        failed = failed or not ok
    if failed:
        raise SystemExit(1)


def cmd_close(args: argparse.Namespace) -> None:
    """stoner close <세션>…: 닫아도 되는지는 tabs.close 가 기록으로 확인. 하나라도 못 닫으면 종료 코드 1."""
    from stoner import tabs
    conn = store.connect()
    if args.stale:
        if args.sessions:
            raise SystemExit(t("--stale 또는 세션 ID 중 하나만 지정"))
        print(*tabs.stale_lines(conn, time.time()), sep="\n")
        return
    if not args.sessions:
        raise SystemExit(t("--stale 또는 세션 ID 중 하나만 지정"))
    failed = False
    for ref in args.sessions:
        ok, name, text = tabs.close_ref(conn, ref, time.time())
        print(t("닫음: {name} — {text}", name=name, text=text) if ok else t("안 닫음: {name} — {text}", name=name, text=text))
        failed = failed or not ok
        found = tabs.find(conn, ref) if ok else []
        notice = lease_failover.close_notice(conn, found[0]) if len(found) == 1 else None
        if notice:  # #265 ②: 닫은 세션에 열린 배정이 남음 — 재배정될지·대체 표시 방법
            print(notice)
    if failed:
        raise SystemExit(1)


def top_web_requested() -> bool:
    if sys.argv[1:2] != ["top"]:
        return False
    # Match argparse's unambiguous abbreviations here before building the localized parser.
    flags = [arg for arg in sys.argv[2:] if arg.startswith("--") and len(arg) > 2]
    return any(option.startswith(arg) for arg in flags for option in ("--web", "--web-stop")) or not any(
        option.startswith(arg) for arg in flags for option in ("--tui", "--once", "--keys")
    )


def main() -> None:
    if top_web_requested():
        from stoner import top_web

        with i18n.using_language(top_web.startup_language()):
            _main()
        return
    if sys.argv[1:2] == ["status"]:
        with i18n.using_language(i18n.lang()):
            _main()
        return
    _main()


def _main() -> None:
    parser = _Parser(prog="stoner")
    sub = parser.add_subparsers(dest="command", required=True)
    scan = sub.add_parser("scan", help=t("worktree·PR·Jira·에이전트 현황 조회 (읽기 전용)"))
    scan.add_argument("--root")
    scan.add_argument("--idle-days", type=int, default=14)
    scan.add_argument("--no-pr", action="store_true")
    scan.add_argument("--no-jira", action="store_true")
    scan.add_argument("--json", action="store_true")
    sync_p = sub.add_parser("sync", help=t("스캔 결과를 DB 에 반영 + 변경 이벤트 기록 + PR·Jira 변경 알림"))
    sync_p.add_argument("--root")
    sync_p.add_argument("--idle-days", type=int, default=14)
    sync_p.add_argument("--quiet", action="store_true")
    gc_p = sub.add_parser("clean", aliases=["gc"], help=t("완료 작업 정리 (기본 dry-run)"))
    gc_p.add_argument("--apply", action="store_true", help=t("자동정리 대상 삭제 (git worktree remove, --force 없음)"))
    gc_p.add_argument("--interactive", action="store_true", help=t("판단 필요 대상을 묶음별로 물어보고 삭제"))
    gc_p.add_argument("--ai", action="store_true",
                      help=t("판단 필요 항목에 AI 의견 붙이기. AI 가 지워도 된다고 했고 잃을 것도 없는 항목은 정리 대상에 넣음. "
                             "열린 에이전트 탭(cmux·herdr·Orca)도 판정해 --apply 면 '닫아도 됨'만 닫음"))
    gc_p.add_argument("--root")
    gc_p.add_argument("--idle-days", type=int, default=14)
    status_p = sub.add_parser("status", help=t("작업 현황 (DB 만 읽음, 즉시 응답)"))
    status_p.add_argument("ticket", nargs="?", help=t("특정 작업 단위 상세 (티켓 키)"))
    status_p.add_argument("--all", action="store_true")
    status_p.add_argument("--untracked", action="store_true", help=t("티켓 없는 작업만 (티켓화 대상)"))
    status_p.add_argument("--tag", help=t("이 태그가 붙은 작업·할 일만"))
    status_p.add_argument("--root")
    status_p.add_argument("--board", action="store_true", help=t("사용자 요청 할 일표만 (휴대폰 답장용)"))
    status_p.add_argument("--json", action="store_true", help=t("할 일표를 JSON 으로"))
    who_p = sub.add_parser("who", help=t("살아 있는 에이전트 세션 목록 (MCP who 와 같음, 읽기만)"))
    who_p.add_argument("--tag", help=t("이 태그가 붙은 작업 단위에서 작업한 세션만"))
    from stoner import tasks as tasks_mod
    task_p = sub.add_parser("task", help=t("사용자 요청 할 일표: 인자 없이 보기, set 으로 상태·다음 할 일 고치기, add 로 직접 추가, "
                                           "heartbeat 로 내 배정 lease 갱신"))
    task_p.add_argument("action", nargs="?", choices=["list", "set", "add", "heartbeat"], default="list")
    task_p.add_argument("id", nargs="?", help=t("set·heartbeat: 할 일 번호 또는 원 채널 메시지·handoff ID"))
    task_p.add_argument("--epoch", type=int, help=t("heartbeat: 받은 handoff 의 epoch (inbox 의 'task #<id> · epoch <n>')"))
    task_p.add_argument("words", nargs="*", help=t("add: 제목"))
    task_p.add_argument("--state", choices=list(tasks_mod.STATES))
    task_p.add_argument("--next", help=t("다음 할 일 한 줄 (빈 글자면 지움)"))
    task_p.add_argument("--owner", help=t("맡은 세션 ID"))
    task_p.add_argument("--title")
    task_p.add_argument("--source", metavar="MSG_ID", help=t("add: 원 채널 메시지 ID"))
    task_p.add_argument("--handoff", metavar="MSG_ID", help=t("이 handoff 의 ack·답장을 따라가게 연결 (add 기본 맡은 세션: 받은 세션)"))
    task_p.add_argument("--json", action="store_true")
    log_p = sub.add_parser("log", help=t("이벤트 이력 · 메시지 배달 기록(--msg·--delivery) · stoner 로그(--file)"))
    log_p.add_argument("-n", type=int, default=30)
    log_p.add_argument("--ticket")
    log_p.add_argument("--msg", metavar="MSG_ID", help=t("메시지 한 건의 배달 기록: 받는 세션 상태·배달·확인·깨우기 시도·발송·답장"))
    log_p.add_argument("--delivery", action="store_true", help=t("최근 메시지의 배달 상태를 한 줄씩 (-n 건)"))
    log_p.add_argument("--session", help=t("--delivery 를 이 세션(ID 앞부분)이 보내거나 받은 것만"))
    log_p.add_argument("--file", choices=list(trail.LOGS), help=t("stoner 로그의 마지막 -n 줄 (비밀값 모양은 가림)"))
    log_p.add_argument("--grep", metavar="TEXT", help=t("--file 에서 이 글자가 든 줄만"))
    query_p = sub.add_parser("query", help=t("메시지·배달 기록을 읽기 전용 SQL 로 조회 (SELECT 한 문장, 허용한 표만: --tables)"))
    query_p.add_argument("sql", nargs="?")
    query_p.add_argument("--tables", action="store_true", help=t("읽을 수 있는 표와 열 보기"))
    query_p.add_argument("--limit", type=int, default=200, help=t("최대 행 수 (기본 200)"))
    query_p.add_argument("--json", action="store_true")
    query_p.add_argument("--raw", action="store_true", help=t("시각 열을 숫자(unix 초) 그대로"))
    wait_p = sub.add_parser("hook-wait", help=t("Claude Stop hook(asyncRewake) 대기자: 깨울 메시지가 오면 세션을 깨움"))
    wait_p.add_argument("agent", choices=agents.AGENT_TYPES)
    decide_p = sub.add_parser("hook-decide", help=t("Claude PreToolUse hook: stoner 작업 세션의 권한 확인을 채널·웹 답으로 허용·거부"))
    decide_p.add_argument("agent", choices=["claude"])
    notify_p = sub.add_parser("hook-notify", help=t("Claude 권한 확인·입력 대기 hook: 채널로 원격 해소할 내용을 기록"))
    notify_p.add_argument("agent", choices=agents.AGENT_TYPES)
    delivery = sub.add_parser("deliver", help=t("대기 중인 깨울 메시지를 herdr 로 다시 전달 시도"))
    delivery.add_argument("--session", metavar="ID")
    sub.add_parser("mcp", help=t("MCP 서버 (stdio) — Claude·Codex 공통 에이전트 API"))
    top_p = sub.add_parser("top", help=t("현황 웹·터미널 화면 (주기 갱신)"))
    display = top_p.add_mutually_exclusive_group()
    display.add_argument("--web", action="store_true", help=t("브라우저에서 보기 (기본)"))
    display.add_argument("--responses", action="store_true", help=t("내 응답 먼저 열기 (--once 로 대기 목록만 출력)"))
    display.add_argument("--codex", action="store_true", help=t("새 임시 Codex 대화와 함께 웹 열기"))
    display.add_argument("--web-stop", action="store_true", help=t("실행 중인 웹 화면 종료"))
    display.add_argument("--tui", action="store_true", help=t("터미널 화면으로 보기"))
    access = top_p.add_mutually_exclusive_group()
    access.add_argument("--write", action="store_true", help=t("웹에서 변경과 메시지 전송 허용 (기본)"))
    access.add_argument("--read-only", action="store_true", help=t("웹에서 변경과 메시지 전송을 막음"))
    top_p.add_argument("-n", "--interval", type=int, default=5, help=t("갱신 주기 초 (기본 5)"))
    top_p.add_argument("--once", action="store_true", help=t("한 화면만 출력하고 종료"))
    top_p.add_argument("--cols", type=int, default=160, help=t("--once 출력 폭"))
    top_p.add_argument("--root")
    top_p.add_argument("--keys", action="store_true", help=t("터미널이 보내는 키 확인 (단축키가 안 먹을 때)"))
    hook_p = sub.add_parser("hook", help=t("에이전트 hook 진입점 (stdin JSON)"))
    hook_p.add_argument("agent", choices=agents.AGENT_TYPES)
    install_p = sub.add_parser("install-hooks", help=t("Claude·Codex hook 설정에 stoner 추가 (기존 hook 유지)"))
    install_p.add_argument("--dry-run", action="store_true")
    listen_p = sub.add_parser("listen", help=t("외부 채널(Telegram)에서 받은 말을 우편함·메모함에 넣고 dispatcher 에 분배, 회신은 채널로 (ingress v1)"))
    from stoner import channels
    listen_p.add_argument("--channel", default="telegram", choices=list(channels.NAMES))
    listen_p.add_argument("--once", action="store_true", help=t("한 회차만 (기다리지 않음)"))
    listen_p.add_argument("--restart", action="store_true", help=t("상시 실행 중인 listen 을 다시 띄움 (업데이트 반영)"))
    resume_help = t("원래 작업 폴더에서 종료된 Codex 또는 Claude dispatcher 재개")
    sub.add_parser("resume-dispatcher", help=resume_help, description=resume_help)
    rw = sub.add_parser("resume-tab", help=t("herdr 탭에서 stoner 가 띄운 세션을 처음 옵션으로 되살림 (herdr 가 다시 켜질 때 부름)"))
    rw.add_argument("session")
    role_p = sub.add_parser("role", help=t("세션 역할 보기·맡기·내려놓기 (dispatcher)"))
    role_p.add_argument("action", nargs="?", choices=["show", "set", "unset"], default="show")
    role_p.add_argument("role", nargs="?", metavar="dispatcher|goal-orchestrator|goal:NAME", default="dispatcher")
    role_p.add_argument("--session")
    decision = sub.add_parser("decision", help="record or list autonomy decisions")
    decision.add_argument("action", choices=["add", "list"])
    decision.add_argument("text", nargs="?")
    target = decision.add_mutually_exclusive_group()
    target.add_argument("--goal")
    target.add_argument("--role", default="dispatcher")
    decision.add_argument("--why")
    decision.add_argument("--undo")
    role_p.add_argument("--force", action="store_true", help=t("살아 있는 dispatcher 가 있어도 넘겨받음 (옛 세션에 알림)"))
    role_p.add_argument("--principles", action="store_true", help=t("stoner 기본 dispatcher 원칙을 출력 (내 원칙 파일은 이 뒤에 이어 읽힘)"))
    lanes_p = sub.add_parser("lanes", help=t("작업 세션 상태 (선택 대기·진행 중·유휴·완료) 와 탭 레인 보기"))
    lanes_p.add_argument("--json", action="store_true", help=t("세션마다 판단층 입력(signals)과 결과를 JSON 으로"))
    close_p = sub.add_parser("close", help=t("stoner 가 띄운 세션의 터미널 탭 닫기 (끝난 작업 세션·옛 dispatcher, 쉬는 중일 때만)"))
    close_p.add_argument("--stale", action="store_true", help=t("끝난 탭의 닫기 후보와 안 닫는 이유 미리보기"))
    close_p.add_argument("sessions", nargs="*", metavar="SESSION", help=t("세션 ID 또는 앞부분 (8자 이상)"))
    mv = sub.add_parser("move", help=t("cmux 탭·herdr pane 의 세션을 Orca 터미널로 옮김 (입력 대기 중인 세션만, 대화는 resume 으로 이어짐)"))
    mv.add_argument("--to", required=True, choices=["orca"])
    mv.add_argument("--dry-run", action="store_true", help=t("옮기지 않고 옮길 수 있는지만 보기"))
    mv.add_argument("sessions", nargs="+", metavar="SESSION", help=t("세션 ID 또는 앞부분 (8자 이상)"))
    gp = sub.add_parser("guard", help=t("다른 사람의 요청을 받아 도구가 제한된 세션 보기·풀기"))
    gp.add_argument("--off", metavar="SESSION|all", help=t("이 세션의 제한을 풂 (사용자가 직접 실행)"))
    grp = sub.add_parser("grant", help=t("채널 버튼으로 준 '같은 종류 허용' 끄기 (목록은 채널 /grant · /pending)"))
    grp.add_argument("--clear", nargs="?", const="all", metavar="SESSION|all", required=True,
                     help=t("살아 있는 허용을 끔 (세션을 주면 그 세션만)"))
    il = sub.add_parser("install-listen", help=t("launchd 로 stoner listen 상시 실행 등록"))
    il.add_argument("--channel", default="telegram", choices=list(channels.NAMES))
    il.add_argument("--dry-run", action="store_true")
    il.add_argument("--uninstall", action="store_true")
    wd = sub.add_parser("watchdog", help=t("디스패처 장애 감시 한 회차: 이상이면 채널 알림, 오래 가면 새 디스패처로 교체 (launchd 가 1분마다)"))
    wd.add_argument("--channel", default="telegram", choices=list(channels.NAMES))
    wd.add_argument("--dry-run", action="store_true", help=t("판정만 보여 줌 (알림·교체 안 함)"))
    iw = sub.add_parser("install-watchdog", help=t("launchd 로 디스패처 장애 감시(stoner watchdog) 1분마다 실행 등록"))
    iw.add_argument("--channel", default="telegram", choices=list(channels.NAMES))
    iw.add_argument("--dry-run", action="store_true")
    iw.add_argument("--uninstall", action="store_true")
    ih = sub.add_parser("install-herdr", help=t("launchd 로 herdr 서버 상시 실행 등록 (죽으면 다시 켜짐)"))
    ih.add_argument("--dry-run", action="store_true")
    ih.add_argument("--uninstall", action="store_true")
    ih.add_argument("--force", action="store_true", help=t("도는 서버도 내리고 적용 (모든 herdr 탭이 꺼짐)"))
    rem = sub.add_parser("reminders", help=t("사용자 메모 → macOS 미리알림 한 회차 (켜기: stoner install-reminders)"))
    rem.add_argument("reminders_cmd", choices=["sync"])
    rem.add_argument("--dry-run", action="store_true", help=t("할 일만 보여 줌 (메모·미리알림 안 바꿈)"))
    rem.add_argument("--relink", type=int, metavar="ID", help=t("미리알림에서 지운 메모를 다음 회차에 다시 만듦"))
    rem.add_argument("--quiet", action="store_true")
    ir = sub.add_parser("install-reminders", help=t("launchd 로 사용자 메모 → 미리알림 연동 켜기 (기본 5분마다 + 메모를 바꿀 때 바로)"))
    ir.add_argument("--every", type=int, default=300, metavar="SEC")
    ir.add_argument("--dry-run", action="store_true")
    ir.add_argument("--uninstall", action="store_true")
    ir.add_argument("--purge", action="store_true", help=t("--uninstall 과 함께: 연결된 미리알림 항목만 지움 (목록·직접 넣은 항목은 그대로)"))
    chan = sub.add_parser("channel", help=t("외부 채널 설정 (Slack)"))
    chan_sub = chan.add_subparsers(dest="channel_cmd", required=True)
    cs = chan_sub.add_parser("setup", help=t("Slack 채널 설정 안내 (기본 relay 는 channel link 하나로 끝). --mode app: 내 Slack 앱 토큰 (고급)"))
    cs.add_argument("name", choices=["slack"])
    cs.add_argument("--mode", choices=["app", "relay"])
    cs.add_argument("--server", help=t("relay 서버 주소"))
    cl = chan_sub.add_parser("link", help=t("relay 연결: Slack 에서 /stoner-link 로 받은 코드"))
    cl.add_argument("name", choices=["slack", "relay"], help=t("slack: relay 하나로 받음 · relay: 지금 쓰는 개인 앱·Telegram 과 함께 받음"))
    cl.add_argument("code")
    cl.add_argument("--server", help=t("다른 relay 서버 주소 (/stoner-link 답장 명령에 실려 옴)"))
    cl.add_argument("--yes", action="store_true", help=t("relay 가 알려 준 계정을 묻지 않고 연결 (터미널이 아닐 때)"))
    csp = chan_sub.add_parser("split", help=t("relay 하나로 받던 것을 개인 Slack 앱(나와의 대화) + relay(다른 사람 요청)로 나눔"))
    csp.add_argument("--undo", action="store_true", help=t("나누기 전으로 되돌림"))
    cp = chan_sub.add_parser("peers", help=t("사람 간 메시지 받기 정책 (relay, 기본 전체 허용. 인자 없으면 보기)"))
    cp.add_argument("name", choices=["slack"])
    cp.add_argument("--mode", choices=["blacklist", "whitelist"],
                    help=t("blacklist: 목록에 없는 사람 모두 받음 (기본) · whitelist: 목록에 있는 사람만"))
    cp.add_argument("--allow", nargs="+", default=[], metavar="USER", help=t("whitelist 에 넣음 (이름|Slack ID)"))
    cp.add_argument("--block", nargs="+", default=[], metavar="USER", help=t("blacklist 에 넣음 (이름|Slack ID)"))
    cp.add_argument("--remove", nargs="+", default=[], metavar="USER", help=t("두 목록에서 모두 뺌"))
    cd = chan_sub.add_parser("devices", help=t("이 Slack 계정에 연결된 기기 보기·끊기 (relay)"))
    cd.add_argument("name", choices=["slack"])
    cdx = cd.add_mutually_exclusive_group()
    cdx.add_argument("--revoke", metavar="ID", help=t("이 기기 연결을 끊음"))
    cdx.add_argument("--revoke-others", action="store_true", help=t("이 기기만 남기고 모두 끊음"))
    from stoner import peer_cli
    peer_cli.add_parser(sub)
    prs = sub.add_parser("pr-digest", help="Show my open PRs and incoming review requests")
    prs.add_argument("--repo", action="append", required=True, metavar="OWNER/REPO")
    prs.add_argument("--slack", action="store_true", help=t("Slack webhook 으로 보냄"))
    check_p = sub.add_parser("check", help="Read-only periodic checks, with optional notification or HTML summary")
    check_p.add_argument("--repo", action="append", default=[], help="GitHub OWNER/REPO (repeatable; default bitg4after/stoner)")
    check_p.add_argument("--bfc-export", type=Path, help="local BFC SQLite export directory")
    check_mode = check_p.add_mutually_exclusive_group()
    check_mode.add_argument("--notify", action="store_true", help="wake the dispatcher once for new findings")
    check_mode.add_argument("--summary", action="store_true", help="write an HTML summary to the report directory")
    check_p.add_argument("--claude", default="claude", help="Claude executable for --summary")
    check_p.add_argument("--model", default="sonnet", help="Claude model for --summary")
    check_p.add_argument("--telegram", action="store_true", help="attach the HTML summary to Telegram")
    check_p.add_argument("--print-launch-agent", action="store_true", help="print the macOS schedule plist to stdout")
    sched = sub.add_parser("install-schedule", help=t("launchd 로 주기 sync 등록 (PR·Jira 이벤트 감지)"))
    sched.add_argument("--interval", type=int, default=600, help=t("초 (기본 600)"))
    sched.add_argument("--dry-run", action="store_true")
    sched.add_argument("--uninstall", action="store_true")
    sched.add_argument("--report", choices=["daily", "weekly"],
                       help=t("sync 대신 report 자동 생성 등록 (daily 매일, weekly 매주 월요일, 직전 기간)"))
    sched.add_argument("--at", default="09:00", help=t("report 생성 시각 HH:MM (기본 09:00)"))
    sched.add_argument("--slack", action="store_true", help=t("report 를 Slack 으로도 보냄"))
    sched.add_argument("--summarize", action="store_true", help=t("report 에 AI 요약 문단 추가"))
    rep = sub.add_parser("report", help=t("daily·weekly report (DB 만 읽음, 최신 상태는 sync 먼저) · receipt 작업 영수증"))
    rep.add_argument("kind", choices=["daily", "weekly", "receipt"])
    rep.add_argument("--date", help=t("기준 날짜 YYYY-MM-DD (기본 오늘)"))
    rep.add_argument("--prev", action="store_true", help=t("직전 기간 (어제·지난주)"))
    rep.add_argument("--format", choices=["text", "md", "html", "json", "slack"], default="text")
    rep.add_argument("--out", help=t("파일로 저장 ({date}·{kind} 치환 가능)"))
    rep.add_argument("--slack", action="store_true", help=t("Slack webhook 으로 보냄"))
    rep.add_argument("--open", action="store_true", dest="open_",
                     help=t("HTML 로 저장하고 브라우저로 엶 (저장 위치 기본 ~/.stoner/data/reports)"))
    rep.add_argument("--view", choices=["work", "status"], default="work",
                     help=t("work: 어떤 일을 했고 하고 있는가 (기본) · status: 상태·변화"))
    rep.add_argument("--summarize", action="store_true",
                     help=t("AI 요약 문단 추가 (summarizer 기본값은 dispatcher 엔진에 따름)"))
    rep.add_argument("--from", dest="from_", help=t("receipt: 첫날 YYYY-MM-DD (기본 마지막 날부터 30일 전)"))
    rep.add_argument("--to", help=t("receipt: 마지막 날 YYYY-MM-DD (기본 오늘)"))
    rep.add_argument("--days", type=int, help=t("receipt: 기간 일수 (--to 대신)"))
    rep.add_argument("--short-prompts", action="store_true",
                     help=t("receipt: 자주 쓴 짧은 프롬프트 표시 (기본 꺼짐, 비밀값·이름 꼴은 걸러도 원문이 찍힘)"))
    rep.add_argument("--show-user", action="store_true", help=t("receipt: OS 사용자명 표시 (기본 꺼짐)"))
    ap = sub.add_parser("approval", help=t("승인 읽기 모델(run·원격 확인)과 원본과의 차이 (DB 만 읽음, 고치지 않음)"))
    ap.add_argument("--json", action="store_true")
    ap_sub = ap.add_subparsers(dest="approval_cmd")
    ap_in = ap_sub.add_parser("inbox", help=t("소스별로 고른 표시(legacy·ledger)의 열린 승인과 전환 전 비교 (DB 만 읽음)"))
    ap_in.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    ap_src = ap_sub.add_parser("source", help=t("승인 표시 소스 하나를 원장(ledger)이나 기존(legacy)으로 바꿈 "
                                                "(원장 전환은 개수·상태·누락률이 원본과 같을 때만, 권한은 바뀌지 않음)"))
    ap_src.add_argument("kind", choices=["run", "remote", "operation", "codex"])
    ap_src.add_argument("mode", choices=["ledger", "legacy"])
    scp = sub.add_parser("scope", help=t("범위 반복 승인 요청 (승인 전용 대화에서 사람이 승인해야 만들어짐)"))
    scp_sub = scp.add_subparsers(dest="scope_action", required=True)
    scr = scp_sub.add_parser("request", help=t("이 저장소의 push 하나를 정한 횟수·기한까지 확인 없이 허용해 달라고 요청"))
    scr.add_argument("push_command", help="git push --force-with-lease=<ref>:<sha> <remote> <commit-sha>:<ref>")
    scr.add_argument("--uses", type=int, default=3, help=t("횟수 (1~10, 기본 3)"))
    scr.add_argument("--hours", type=float, default=4.0, help=t("기한 (시간, 최대 336, 기본 4)"))
    scr.add_argument("--session", help=t("요청하는 세션 ID (기본: 지금 세션)"))
    exc = sub.add_parser("exception", help=t("guard 확인 한 번 건너뛰기 요청 (승인 전용 대화에서 사람이 승인해야 만들어짐)"))
    exc_sub = exc.add_subparsers(dest="exception_action", required=True)
    exr = exc_sub.add_parser("request", help=t("지금 폴더에서 이 명령의 guard 확인을 10분 안에 한 번 건너뛰게 해 달라고 요청"))
    exr.add_argument("guarded_command", help=t("확인이 뜬 명령 그대로"))
    exr.add_argument("--session", help=t("요청하는 세션 ID (기본: 지금 세션)"))
    rq = sub.add_parser("request", help=t("내가 만든 일회 승인 요청 관리"))
    rq_sub = rq.add_subparsers(dest="request_action", required=True)
    rqc = rq_sub.add_parser("cancel", help=t("일회 승인 요청을 거둠 (카드가 열려 있거나 승인 뒤 실행 전일 때, 요청한 세션만)"))
    rqc.add_argument("request_id", help=t("요청 ID (거부 문구 끝의 '일회 승인 요청 #<ID>')"))
    rqc.add_argument("--session", help=t("요청한 세션 ID (기본: 지금 세션)"))
    us = sub.add_parser("usage", help=t("Claude·Codex 사용 한도 사용률 (5시간·주간, 읽기만)"))
    us.add_argument("action", nargs="?", choices=["show", "statusline", "tokens"], default="show",
                    help=t("statusline: Claude Code statusLine 명령으로 등록 (사용률만 캐시에 저장) · "
                           "tokens: 모델별 토큰 사용량 (옵션은 tokens --help)"))
    us.add_argument("--json", action="store_true")
    us.add_argument("then", nargs=argparse.REMAINDER,
                    help=t("statusline 뒤 -- <명령>: 이미 쓰던 statusLine 명령을 같은 입력으로 돌려 그 출력을 보여 줌"))
    hl = sub.add_parser("health", help=t("handoff·승인·실행·깨우기 건강 지표 (지역 달력 한 주, DB 만 읽음)"))
    hl.add_argument("--date", help=t("기준 날짜 YYYY-MM-DD (기본 오늘)"))
    hl.add_argument("--prev", action="store_true", help=t("지난주"))
    hl.add_argument("--format", choices=["text", "json"], default="text")
    mcp_i = sub.add_parser("install-mcp", help=t("Claude·Codex 에 stoner MCP 서버 등록"))
    mcp_i.add_argument("--dry-run", action="store_true")
    approve = mcp_i.add_mutually_exclusive_group()
    approve.add_argument("--codex-approve", "--codex-approve-readonly", dest="codex_approve", action="store_true",
                         default=None, help=t("Codex 에서 stoner 도구(읽기 도구 + 작업 세션의 send·ack)를 승인 없이 쓰게 함. "
                                              "이미 등록돼 있어도 빠진 도구만 더함"))
    approve.add_argument("--no-codex-approve", dest="codex_approve", action="store_false",
                         help=t("묻지 않고 승인 설정을 건너뜀"))
    skill = sub.add_parser("install-skill", help=t("stoner 스킬을 ~/.claude/skills, ~/.codex/skills 에 링크"))
    skill.add_argument("--dry-run", action="store_true")
    send = sub.add_parser("send", help=t("메시지 보내기 (stoner message v1)"))
    send.add_argument("body", nargs="?")
    send.add_argument("--body-file", metavar="PATH",
                      help=t("본문을 파일에서 읽음 (- 는 표준 입력). 긴 지시문은 파일로 넘겨 명령을 짧게 — 원격 승인 버튼이 붙음"))
    send.add_argument("--to", default="broadcast",
                      help="session:<id> | ticket:<KEY> | worktree:<path> | agent:<claude|codex> | role:dispatcher | "
                           "channel:telegram|slack | user:<name|SlackID>[/<agent>] (Slack relay) | net:<agentRef> (agentnet) | broadcast | "
                           "new[:<cwd>] (dispatcher)")
    send.add_argument("--kind", choices=["event", "handoff"], default="event")
    send.add_argument("--subject")
    send.add_argument("--ticket")
    send.add_argument("--tag", action="append", default=[],
                      help=t("작업 태그 (handoff 만, 여러 번, 정의된 태그만). 할 일 줄과 받은 세션이 작업한 작업에 붙음"))
    send.add_argument("--tag-new", metavar="NAME=DESC",
                      help=t("맞는 태그가 없을 때 새 태그를 만들어 같이 붙임 (handoff 만, dispatcher·터미널만): '이름=설명'"))
    send.add_argument("--ref", action="append", default=[])
    send.add_argument("--scope", default="", metavar="push,pr",
                      help=t("handoff 승인 범위: 작업 브랜치 push·PR 생성. 확인된 dispatcher 가 사용자 원문 --ref 와 함께 줄 때만 기록, "
                             "받는 쪽에 '승인 범위' 줄이 붙어 그 안에서는 다시 묻지 않음"))
    send.add_argument("--goal-orchestrator", metavar="NAME", help=shared.text("mcp.send_goal_orchestrator"))
    send.add_argument("--reassign", action="store_true",
                      help=t("--ref 로 단 사용자 원문의 할 일을 다른 세션이 아직 살아서 맡고 있어도 이 handoff 의 받는 세션이 넘겨받음 "
                             "(앞 세션의 답장·완료는 보류·거부됨). 없으면 같은 원문을 단 다른 일은 따로 한 줄. 현재 dispatcher 세션에서, "
                             "session:<id> 하나에 보낼 때만 (작업 폴더 밖 --to new 와는 같이 못 씀)"))
    send.add_argument("--supersedes", action="append", type=int, default=[], metavar="TASK",
                      help=t("이 handoff 가 대체하는 옛 할 일 번호 (handoff 만, 지금 dispatcher 세션에서만, 여러 번). 옛 할 일은 "
                             "'대체됨'(declined)으로 닫히고 배정이 끝나 assignment_failover 가 다시 띄우지 않음. 같은 사용자 "
                             "원문을 다른 세션에 넘겨 이어 맡길 때는 --reassign"))
    send.add_argument("--follow-up", type=int, metavar="TASK",
                      help=t("받는 세션이 이미 맡은 할 일 번호: 이 handoff 를 새 할 일이 아니라 그 할 일의 후속 지시(멈춤·안내·추가 "
                             "지시)로 붙임 — 새 할 일 줄·배정·lease 없음, 받는 화면에 '할 일 #N 의 후속 지시'. handoff 만, 지금 "
                             "dispatcher 세션에서 session:<id> 하나에만. 없으면 dispatcher handoff 는 새 할 일"))
    send.add_argument("--engine", choices=["claude", "codex"], help="engine for --to new (overrides worker settings)")
    send.add_argument("--model", help="model for --to new (overrides settings; unconfigured alternate models require the original request)")
    send.add_argument("--effort", choices=["low", "medium", "high", "xhigh"],
                      help="reasoning effort for --to new (default medium, or the usage policy's choice; xhigh only when given here)")
    send.add_argument("--bypass", action="store_true",
                      help=t("승인된 폴더에서 이 작업 세션의 권한 확인을 생략 (--to new)"))
    send.add_argument("--light", action="store_true", help=t("--to new에 가벼운 작업 세션 설정 사용"))
    send.add_argument("--reply", metavar="MSG_ID", help=t("해당 메시지를 보낸 세션에 답장 (자기가 보낸 메시지면 그 메시지의 받는 곳으로)"))  # external:<채널> 이면 그 채널로
    send.add_argument("--choices", metavar="JSON", help=t("답장에 선택지 첨부 (question·options)"))
    send.add_argument("--priority", choices=["normal", "wake"], default="normal")
    send.add_argument("--from", dest="sender", help=t("기본: 현재 세션 ID, 없으면 user"))
    send.add_argument("--attach", action="append", default=[], metavar="PATH",
                      help=t("채널로 보낼 파일 (channel 주소만, report 폴더·attach_dirs 안, 여러 번 가능)"))
    send.add_argument("--ask", action="append", default=[], metavar="TOKEN",
                      help=t("dispatcher 가 넘겨받은 질문의 실제 내용·버튼을 이 글 아래에 붙임 (channel 주소만, 여러 번 가능)"))
    send.add_argument("--explain", action="store_true",
                      help=t("보내지 않고 받을 세션·엔진 능력만 미리보기 (M8 explain-only)"))
    send.add_argument("--require", action="append", default=[], metavar="CAPABILITY",
                      choices=(*engine_capabilities.CAPABILITIES, *engine_capabilities.ALIASES),
                      help=t("받을 세션에 필요한 능력 (wake·resume·ask 줄임 가능, 여러 번 가능). "
                             "capability_routing 설정에 따라 경고(기본)·거절, --explain 이면 미리보기만"))
    send.add_argument("--json", action="store_true", help=t("--explain 결과를 JSON 으로"))
    rem =sub.add_parser("remote", help=t("권한 확인·질문 원격 해소 (dispatcher 용)"))
    rem_sub = rem.add_subparsers(dest="remote_cmd", required=True)
    ra = rem_sub.add_parser("answer", help=t("사용자가 글로 한 답을 질문·입력 대기에 넘김 (권한 확인은 안 됨)"))
    ra.add_argument("token")
    ra.add_argument("answer", help=t("보기 번호·이름 또는 사용자가 쓴 말 그대로"))
    ra.add_argument("--ref", required=True, metavar="MSG_ID", help=t("그 답이 담긴 사용자 채널 메시지 ID"))
    re_p = rem_sub.add_parser("escalate", help=t("Codex 탭의 위험 확인창을 사용자 승인 전용 대화로 올림 (허용·거부는 사용자만)"))
    re_p.add_argument("--surface", required=True, metavar="UUID", help=t("그 Codex 세션의 cmux 탭(surface) UUID"))
    re_p.add_argument("--reason", help=t("사용자에게 보일 dispatcher 메모 (짧게)"))
    inbox_p = sub.add_parser("inbox", help=t("받은 메시지 목록"))
    inbox_p.add_argument("--session")
    inbox_p.add_argument("--all", action="store_true", help=t("모든 메시지"))
    inbox_p.add_argument("--since", type=_duration, metavar="24h",
                         help=t("이 기간 안에 온 것만 (예: 24h·90m·2d, 숫자만이면 시간). 주면 최대 500건"))
    ack_p = sub.add_parser("ack", help=t("메시지 확인 처리 (handoff 는 상태 변경 가능)"))
    ack_p.add_argument("id")
    ack_p.add_argument("--state", choices=list(mailbox.HANDOFF_STATES[1:]))
    ack_p.add_argument("--session")
    setup_p = sub.add_parser("setup", help=t("처음 설치: 작업 폴더 저장 + hook·MCP·스킬 등록 + 점검 (여러 번 실행해도 됨)"))
    setup_p.add_argument("--root", dest="setup_root", help=t("worktree 를 찾을 작업 폴더 (없으면 세션 기록으로 추정해서 물음)"))
    setup_p.add_argument("--schedule", action="store_true", help=t("10분마다 sync 도 등록 (macOS launchd)"))
    setup_p.add_argument("--apply-codex-sandbox", action="store_true",
                         help=t("Codex sandbox 설정 제안에 명시적으로 동의해 적용"))
    setup_p.add_argument("--no-codex-sandbox", action="store_true",
                         help=t("Codex sandbox·확인 규칙 제안을 건너뜀"))
    setup_p.add_argument("--no-codex-approve", action="store_true",
                         help=t("새 Codex MCP 등록에 일상 도구 기본 승인을 추가하지 않음"))
    setup_p.add_argument("--no-claude-approve", action="store_true",
                         help=t("새 Claude hook에 일상 도구 기본 승인을 추가하지 않음"))
    setup_p.add_argument("--dry-run", action="store_true")
    setup_p.add_argument("--verbose", action="store_true", help=t("미리보기에서 전체 변경 내역과 점검 결과 표시"))
    setup_p.add_argument("--no-import", action="store_true", help=t("처음 sync·기록 가져오기 건너뜀"))
    setup_p.add_argument("--days", type=int, default=14, help=t("가져올 지난 기록 기간 (기본 14일)"))
    setup_p.add_argument("--relay", metavar="URL",
                         help=t("회사가 운영하는 Slack relay 주소. 주면 채널을 묻지 않고 Slack relay 로 설정"))
    setup_p.add_argument("--preset", choices=["minimal", "full"],
                         help=t("minimal: 코어(장부·우편함·승인·텔레그램)만 켜고 확장은 끔 · full: 모두. 안 주면 지금 설정 그대로"))
    feat_p = sub.add_parser("feature", help=t("확장 켜기·끄기 (report·goals·clean·search·agentnet·practice). 인자 없이 목록"))
    feat_p.add_argument("action", nargs="?", choices=["list", "enable", "disable"], default="list")
    feat_p.add_argument("name", nargs="?")
    changelog_p = sub.add_parser("changelog", help=t("바뀐 점 (CHANGELOG). 인자 없이 지금 버전"))
    changelog_p.add_argument("version", nargs="?", help=t("이 버전의 바뀐 점 (예: 0.2.5, Unreleased)"))
    changelog_p.add_argument("--since", metavar="VERSION", help=t("이 버전 다음부터 지금까지"))
    doctor_p = sub.add_parser("doctor", help=t("설치 상태 점검 (필수·선택 항목)"))
    doctor_p.add_argument("--compact", action="store_true", help=t("연동 상태와 확인할 항목만 표시"))
    bug_p = sub.add_parser("bug", help=t("버그 제보 (초안 미리보기 → 확인하면 GitHub 이슈) · 최근 사건 보기"))
    bug_p.add_argument("description", nargs="*", help=t("무슨 일이 있었나 (없으면 물어봄)"))
    bug_p.add_argument("--incident", metavar="FP", help=t("이 사건(지문 앞부분 가능)을 주제로 제보"))
    bug_p.add_argument("--dry-run", action="store_true", help=t("초안 파일만 만들고 올리지 않음"))
    bug_p.add_argument("--not-security", action="store_true", help=t("보안 문제처럼 보여도 공개 이슈로 진행"))
    bug_p.add_argument("--list", action="store_true", help=t("지문별로 묶은 최근 사건"))
    bug_p.add_argument("--clear", metavar="FP", help=t("이 지문(앞부분 가능)을 해결 표시 — 다시 나면 재발로 보임"))
    bug_p.add_argument("--days", type=int, default=7)
    bug_p.add_argument("-v", "--verbose", action="store_true", help=t("단계별 시간과 최근 traceback 표시"))
    sc = sub.add_parser("install-scanner", help=t("Rust 바이너리(스캐너 stoner-scan·hook·MCP) 빌드 후 stoner 설치 환경에 넣음 (소스가 그대로면 건너뜀)"))
    sc.add_argument("--dry-run", action="store_true")
    sc.add_argument("--no-rust-install", action="store_true", help=t("Rust 가 없어도 설치를 묻지 않음"))
    prac = sub.add_parser("practice", help=t("연습용 환경: start 로 만들고, 그 안에서 stoner 명령 실행 (예: practice clean --apply), end 로 지움"))
    prac.add_argument("args", nargs=argparse.REMAINDER)
    tut = sub.add_parser("tutorial", help=t("에이전트(Claude·Codex)와 함께 설치부터 report·clean 까지 따라 해 보는 튜토리얼 세션"))
    tut.add_argument("agent", nargs="?", choices=["claude", "codex"], help=t("기본: 설치된 것 중 claude → codex"))
    upd = sub.add_parser("update", help=t("Homebrew 또는 Git으로 업데이트하고 등록 다시 확인"))
    upd.add_argument("--check", action="store_true", help=t("받지 않고 새 버전이 있는지만 확인"))
    upd.add_argument("--quiet", action="store_true")
    upd.add_argument("--source", metavar="URL|PATH",
                     help=t("다른 소스로 옮겨 설치 (예: 다른 레포 안 사본 → 독립 레포). URL 이면 --dir(기본 ~/stoner)에 clone"))
    upd.add_argument("--dir", help=t("--source 가 URL 일 때 clone 할 폴더 (기본 ~/stoner)"))
    un = sub.add_parser("uninstall", aliases=["remove"],
                        help=t("hook·MCP·스킬·launchd 해제 + stoner 명령 제거. 데이터 폴더는 따로 물음"))
    un.add_argument("--yes", action="store_true", help=t("묻지 않고 진행 (데이터 폴더도 지움, --keep-data 와 같이 쓰면 남김)"))
    un.add_argument("--keep-data", action="store_true", help=t("데이터 폴더(~/.stoner/data)는 남김"))
    un.add_argument("--dry-run", action="store_true")
    imp = sub.add_parser("import", help=t("에이전트 대화 기록에서 지난 세션·worktree·PR 기록 가져오기 (여러 번 실행해도 됨)"))
    imp.add_argument("--days", type=int, default=14, help=t("가져올 지난 기록 기간 (기본 14일)"))
    mp = sub.add_parser("memo", help=t("메모 남기기·보기. 'stoner memo --title 제목 내용' 으로 남기고, 인자 없이 열린 메모 목록"))
    mp.add_argument("--text", dest="literal", metavar="TEXT", help=t("하위 명령처럼 보이는 낱말도 메모로 저장"))
    mp.add_argument("--title", help=t("메모 제목 한 줄 (생략하면 내용의 첫 줄)"))
    mp.add_argument("text", nargs="*", help=t("남길 내용 (없으면 목록)"))
    mp.add_argument("--ticket", help=t("남길 때: 이 티켓에 붙임 (없으면 지금 worktree 의 티켓) / 볼 때: 이 티켓 메모만"))
    mp.add_argument("--done", type=int, metavar="ID", help=t("메모 끝냄"))
    mp.add_argument("--undo", type=int, metavar="ID", help=t("끝낸 메모 되돌림 (승인 메모는 --source 새 근거 필요)"))
    mp.add_argument("--edit", type=int, metavar="ID", help=t("메모 내용을 새 내용으로 바꿈"))
    mp.add_argument("--show", type=int, metavar="ID", help=t("메모 한 건 전체를 줄바꿈 그대로 보기"))
    mp.add_argument("--all", action="store_true", help=t("끝낸 메모도 보기"))
    mp.add_argument("--search", help=t("내용으로 찾기"))
    mp.add_argument("--session", help=t("남기는 세션 ID (Claude 는 자동, Codex 는 세션 시작 때 받은 ID)"))
    mp.add_argument("--kind", choices=["approved", "pending", "done", "note"],
                    help=t("메모 종류 (볼 때: 이 종류만). approved 는 --source 필수"))
    mp.add_argument("--source", metavar="MSG_ID", help=t("근거 메시지 ID (approved 는 사용자가 채널로 보낸 메시지여야 함)"))
    mp.add_argument("--until", metavar="DATE", help=t("이때까지 유효 (2026-11-22 또는 24h·3d), 지나면 만료"))
    mp.add_argument("--for-user", action="store_true",
                    help=t("남길 때: 대화를 보고 사용자를 위해 남기는 메모로 표시 (top 의 사용자 메모)"))
    mp.add_argument("--by-kind", action="store_true", help=t("열린 메모를 종류별로 보기 (만료된 승인 표시)"))
    mp.add_argument("--stale", type=float, nargs="?", const=memo.STALE_DAYS, metavar="DAYS",
                    help=t("며칠(기본 7) 넘게 그대로인 PENDING 메모를 오래된 순으로 보기 (닫지는 않음)"))
    tg = sub.add_parser("tag", help=t("작업·할 일 태그. 인자 없이 태그 목록, add/rm 붙이기·떼기, def/show 정의·보기, "
                                      "rename/merge/retire 되돌리기"))
    tg.add_argument("action", nargs="?", choices=["add", "rm", "def", "show", "retire", "rename", "merge"])
    tg.add_argument("tags", nargs="*", help=t("add/rm: 태그 이름들 · def: 이름 설명… · rename/merge: 옛 이름 새 이름"))
    tg.add_argument("--ticket", help=t("이 작업에 (없으면 지금 worktree 의 작업)"))
    tg.add_argument("--task", action="append", default=[], metavar="ID", help=t("add/rm: 할 일 줄에 (여러 번)"))
    tg.add_argument("--edit", action="store_true", help=t("def: 이미 있는 태그의 설명 고침"))
    gp = sub.add_parser("goal", help=t("목표: 태그 + 바라는 상태·핵심 결과·기한. 인자 없이 목록, add(기존 태그는 목표로 올림)·set·show·check·done·drop"))
    gp.add_argument("action", nargs="?", choices=["add", "set", "show", "check", "done", "drop"])
    from stoner import autonomy
    for command in (gp, role_p):
        command.add_argument("--autonomy", choices=autonomy.LEVELS)
        command.add_argument("--report-hours", type=int, metavar="N")
    gp.add_argument("name", nargs="?", help=t("목표 이름 (= 태그 이름)"))
    gp.add_argument("text", nargs="*", help=t("add·set: 바라는 상태 한 문장 · check: 핵심 결과 번호"))
    gp.add_argument("--due", help=t("기한 YYYY-MM-DD (add 에서 필수)"))
    gp.add_argument("--kr", action="append", default=[], help=t("핵심 결과 (여러 번, 1~5개, 3~5개 권장). set 에서는 더하기"))
    gp.add_argument("--kr-rm", action="append", default=[], metavar="N", help=t("set: 이 번호의 핵심 결과 빼기 (여러 번)"))
    gp.add_argument("--epic", help=t("Jira 에픽 키 (선택, set 에서 \"\" 면 뗌)"))
    gp.add_argument("--evidence", help=t("check: 근거 (PR URL·명령 결과·메모, 필수)"))
    jp = sub.add_parser("journal", help=t("dispatcher 저널: 시작 안내문에 넣을 열린 약속. 인자 없이 목록, "
                                          "add·review·archive·check·import·export"))
    jp.add_argument("action", nargs="?", choices=["add", "review", "archive", "check", "import", "export"])
    jp.add_argument("target", nargs="?", help=t("review·archive·check: 항목 번호 · import: 파일"))
    jp.add_argument("--kind", choices=list(journal.KINDS), help=t("add·import: 종류 (import 기본 lesson)"))
    jp.add_argument("--source", help=t("add: 원본 기록 <종류>:<ID> (handoff·memo·grant·note)"))
    jp.add_argument("--summary", help=t("add: 한 줄 요약 (비밀값은 가려짐)"))
    jp.add_argument("--all", action="store_true", help=t("대체·보관된 항목까지"))
    jp.add_argument("--json", action="store_true")
    jp.add_argument("--preview", action="store_true", help=t("import: 고를 줄 번호만 보기 (아무것도 안 씀)"))
    jp.add_argument("--select", metavar="N[,N]", help=t("import: 이 번호의 줄만 가져오기"))
    jp.add_argument("--session", help=t("에이전트 세션 ID (Codex 등). 주면 에이전트로 보고 검토 전(unverified)으로 남김"))
    sp = sub.add_parser("search", help=t("지난 대화 세션 찾기 (세션 제목 + 사용자가 직접 쓴 말 + 에이전트 답변)"))
    sp.add_argument("words", nargs="+", help=t("찾을 낱말 (모두 포함한 대화만, a|b 는 둘 중 하나)"))
    sp.add_argument("--days", type=int, help=t("최근 며칠 안에 바뀐 대화만"))
    sp.add_argument("--agent", choices=["claude", "codex"])
    sp.add_argument("--limit", type=int, default=20)
    pb = sub.add_parser("prod-branch", help=t("레포별 운영 기준 보기·고치기 (↑↓ 레포 · ←→ 값). 인자로 바로 지정도 됨"))
    pb.add_argument("repo", nargs="?")
    pb.add_argument("value", nargs="?", help=t("prod·main 등 브랜치 이름 / title (PR 제목에 PROD) / - (운영 없음)"))
    from stoner.agentnet import cli as net_cli
    net_cli.add_parser(sub)
    userrun.add_parser(sub, _duration)
    codex_telegram_p = sub.add_parser("codex-telegram", help="Run a Codex App Server turn with Telegram command approvals")
    codex_telegram_p.add_argument("--telegram-user", required=True, help="Telegram user ID in the bot’s private chat")
    codex_telegram_p.add_argument("--plan", action="store_true", help="Start a Plan mode turn with choice questions")
    codex_telegram_p.add_argument("prompt", help="Prompt for this Codex turn")
    config_p = sub.add_parser("config", help=t("설정 보기·바꾸기"))
    config_p.add_argument("action", nargs="?", choices=["get", "set", "unset", "approve"], default="get")
    config_p.add_argument("key", nargs="?", type=_config_key, choices=list(CONFIG_KEYS))
    config_p.add_argument("value", nargs="?")
    args = parser.parse_args()
    if args.command == "top" and args.responses:
        from stoner import top_web

        if args.keys or (args.once and args.write):
            top_p.error(t("--responses 는 --keys 또는 --once --write 와 함께 쓸 수 없음"))
        if args.once:
            top_web.responses_once(args.root, args.cols)
        elif args.interval <= 0:
            top_p.error(t("--web 갱신 주기는 양수여야 함"))
        else:
            top_web.run(args.root, args.interval, writable=not args.read_only, responses=True)
        return
    if args.command == "top" and args.codex:
        from stoner import top_codex

        if args.read_only or args.once or args.keys:
            top_p.error(t("--codex 는 --read-only·--once·--keys 와 함께 쓸 수 없음"))
        if args.interval <= 0:
            top_p.error(t("--web 갱신 주기는 양수여야 함"))
        top_codex.run(args.root, args.interval)
        return
    if args.command == "top" and args.web_stop:
        from stoner import top_web

        if args.write or args.read_only or args.once or args.keys:
            top_p.error(t("--web-stop 은 --write·--read-only·--once·--keys 와 함께 쓸 수 없음"))
        top_web.stop()
        return
    if args.command == "top" and (args.write or args.read_only) and (args.tui or args.once or args.keys):
        top_p.error(t("{flag} 는 웹 화면에서만 사용 가능", flag="--write" if args.write else "--read-only"))
    if args.command == "top" and (args.web or not (args.tui or args.once or args.keys)):
        from stoner import top_web

        if args.once or args.keys:
            top_p.error(t("--web 은 --once·--keys 와 함께 쓸 수 없음"))
        if args.interval <= 0:
            top_p.error(t("--web 갱신 주기는 양수여야 함"))
        top_web.run(args.root, args.interval, writable=not args.read_only)
        return
    from stoner import features
    if gate := features.gate_command(args.command, report=getattr(args, "report", None),
                                     uninstall=bool(getattr(args, "uninstall", False))):
        print(gate, file=sys.stderr)  # 꺼진 확장: 조용히 실패하지 않고 켜는 법 한 줄
        raise SystemExit(2)
    if hasattr(args, "root") and not args.root:
        args.root = store.work_root()
    if args.command in ("doctor", "who", "report") and sys.stdout.isatty():
        from stoner import changelog  # 업그레이드 뒤 사람이 터미널에서 처음 부른 명령에서 한 번 (hook·launchd 는 tty 아님)
        conn = store.connect()
        try:
            if note := changelog.whats_new(conn):
                print(note + "\n", file=sys.stderr)
        finally:
            conn.close()
    if args.command == "resume-dispatcher":
        from stoner import dispatcher_resume
        try:
            dispatcher_resume.run(store.connect())
        except (ValueError, OSError) as e:
            raise SystemExit(str(e))
    elif args.command == "resume-tab":
        from stoner import herdr_resume
        try:
            herdr_resume.run(store.connect(), args.session)
        except (ValueError, OSError, sqlite3.Error) as e:
            raise SystemExit(str(e))
    elif args.command == "codex-telegram":
        from stoner import codex_telegram
        codex_telegram.main(args)
    elif args.command == "scan":
        cmd_scan(args)
    elif args.command == "hook":
        hook.main(args.agent)
    elif args.command == "task":
        if args.action == "add" and args.id:
            args.words = [args.id, *args.words]
        cmd_task(args)
    elif args.command == "hook-wait":
        adapters.hook_wait_main(args.agent, adapters.default_timeout())
    elif args.command == "hook-decide":
        from stoner import hookdecide
        hookdecide.main(args.agent)
    elif args.command == "hook-notify":
        from stoner import remote
        remote.hook_main(args.agent)
    elif args.command == "deliver":
        cmd_deliver(args)
    elif args.command == "top":
        from stoner import top
        root = str(Path(args.root).expanduser())
        if args.keys:
            import curses
            os.environ.setdefault("ESCDELAY", "25")
            curses.wrapper(top.key_probe)
        else:
            from stoner import updates
            conn = store.connect()
            updates.check_in_background(conn, time.time())  # 주기 sync 가 없으면 여기서 하루 한 번 확인
            conn.close()
            print(top.once(root, args.cols)) if args.once else top.run(root, args.interval)
    elif args.command == "mcp":
        from stoner import mcp_server
        mcp_server.main()
    elif args.command == "install-hooks":
        hooks_install.install(args.dry_run)
    elif args.command == "sync":
        cmd_sync(args)
    elif args.command in ("clean", "gc"):
        cmd_gc(args)
    elif args.command == "status":
        cmd_status(args)
    elif args.command == "who":
        from stoner import mcp_server  # 안내 문구·원칙 문서가 가리키는 `stoner who`: MCP who 와 같은 출력
        conn = store.connect()
        try:
            print(mcp_server._who(conn, time.time(), args.tag))
        finally:
            conn.close()
    elif args.command == "log":
        cmd_log(args)
    elif args.command == "query":
        from stoner import query
        raise SystemExit(query.main(args.sql, args.tables, args.limit, args.json, args.raw))
    elif args.command == "pr-digest":
        from stoner import pr_digest
        pr_digest.run(args.repo, args.slack)
    elif args.command == "check":
        from stoner import periodic_check
        if args.telegram and not args.summary:
            parser.error("--telegram requires --summary")
        if args.print_launch_agent and not (args.notify or args.summary):
            parser.error("--print-launch-agent requires --notify or --summary")
        try:
            periodic_check.main(args)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise SystemExit(f"check: {type(exc).__name__} · 점검 후속 작업 실패") from None
    elif args.command == "install-schedule":
        if args.report:
            install.install_report_schedule(args.report, args.at, args.slack, args.dry_run, args.uninstall,
                                            args.summarize)
        else:
            install.uninstall_schedule() if args.uninstall else install.install_schedule(args.interval, args.dry_run)
    elif args.command == "report" and args.kind == "receipt":
        from datetime import date
        from stoner import receipt
        if args.slack or args.date or args.prev:
            raise SystemExit(t("receipt 는 --slack·--date·--prev 를 받지 않음 (--from·--to·--days)"))
        receipt.run(date.fromisoformat(args.from_) if args.from_ else None,
                    date.fromisoformat(args.to) if args.to else None, args.days, args.format, args.out,
                    args.summarize, args.open_, short_prompts=args.short_prompts, show_user=args.show_user)
    elif args.command == "report":
        from datetime import date
        from stoner import digest
        if args.from_ or args.to or args.days:
            raise SystemExit(t("--from·--to·--days 는 receipt 에서만 씀"))
        if args.short_prompts or args.show_user:
            raise SystemExit(t("--short-prompts·--show-user 는 receipt 에서만 씀"))
        digest.run(args.kind, date.fromisoformat(args.date) if args.date else date.today(), args.prev, args.format,
                   args.out, args.slack, args.view, args.summarize, args.open_)
    elif args.command == "approval":
        from stoner import approval
        if args.approval_cmd == "inbox":
            approval.inbox_main(args.json)
        elif args.approval_cmd == "source":
            sys.exit(approval.source_main(args.kind, args.mode))
        else:
            approval.main(args.json)
    elif args.command == "scope":
        cmd_scope(args)
    elif args.command == "exception":
        cmd_exception(args)
    elif args.command == "request":
        cmd_request(args)
    elif args.command == "usage":
        from stoner import usage
        now = time.time()
        if args.action == "statusline":
            then = args.then[1:] if args.then[:1] == ["--"] else args.then
            usage.statusline(sys.stdin, sys.stdout, usage.cache_path(), now, then=then or None)
        elif args.action == "tokens":
            from stoner import token_usage
            token_usage.main(args.then, as_json=args.json)
        else:
            snap = usage.read_all(now)
            if args.json:
                print(json.dumps(snap, ensure_ascii=False, indent=1))
            else:
                print("\n".join([usage.report(snap, now), *model_policy.report_lines(snap, now)]))
    elif args.command == "health":
        from datetime import date
        from stoner import health
        health.run(date.fromisoformat(args.date) if args.date else date.today(), args.prev, args.format)
    elif args.command == "install-mcp":
        install.install_mcp(args.dry_run, args.codex_approve)
    elif args.command == "install-skill":
        install.install_skill(args.dry_run)
    elif args.command == "send":
        cmd_send(args)
    elif args.command == "remote":
        from stoner import remote
        if args.remote_cmd == "escalate":
            remote.escalate_main(args.surface, args.reason)
        else:
            remote.answer_main(args.token, args.answer, args.ref)
    elif args.command == "run":
        userrun.main(args)
    elif args.command == "listen":
        if args.restart:
            raise SystemExit(0 if install.restart_listen() else 1)
        from stoner import ingress
        ingress.run(args.channel, args.once)
    elif args.command == "decision":
        from stoner import goals
        conn = store.connect()
        try:
            role = "goal:" + goals._require(conn, args.goal)["name"] if args.goal else args.role
            caller = mailbox.caller_session(conn)
            if caller is not None and not (mailbox.sender_verified(conn, caller) or
                                           mailbox.codex_cli_sender_verified(conn, caller)):
                raise ValueError("결정 기록·조회 세션을 확인할 수 없음")
            if caller is None and not exception_mod.person_at_terminal():
                raise ValueError("결정 기록·조회는 사용자 터미널 또는 담당 세션에서만 가능")
            if args.action == "list":
                print(autonomy.decisions(conn, role, caller))
            else:
                print(autonomy.record(conn, role, args.text, args.why, args.undo, caller, time.time()))
        except ValueError as e:
            raise SystemExit(str(e))
    elif args.command == "role":
        from stoner import ingress
        if args.role not in ("dispatcher", "goal-orchestrator") and (
            args.action != "unset" or not args.role.startswith("goal:") or args.principles
        ):
            raise SystemExit("expected dispatcher, goal-orchestrator or role unset goal:NAME")
        if args.autonomy or args.report_hours is not None:
            if args.action != "set" or args.force or args.session or args.principles:
                raise SystemExit("role set ROLE --autonomy LEVEL [--report-hours N]")
            try:
                conn = store.connect()
                print(autonomy.configure(conn, args.role, args.autonomy, args.report_hours, mailbox.caller_session(conn)))
            except ValueError as e:
                raise SystemExit(str(e))
        elif args.role == "goal-orchestrator":
            if args.action != "show" or args.principles or args.force or args.session:
                raise SystemExit("role set goal-orchestrator --autonomy LEVEL")
            print(autonomy.describe(store.connect(), args.role))
        elif args.principles:
            print(ingress.default_principles())
        else:
            ingress.role_main(args.action, args.role, args.session, args.force)
            if args.action == "show":
                print(autonomy.describe(store.connect(), args.role))
    elif args.command == "close":
        cmd_close(args)
    elif args.command == "lanes":
        conn = store.connect()
        print(lanes.signals_json(conn, time.time()) if args.json else lanes.render(conn, time.time()))
    elif args.command == "move":
        cmd_move(args)
    elif args.command == "guard":
        from stoner import guard
        guard.main(args.off)
    elif args.command == "grant":
        from stoner import grant
        grant.main(args.clear)
    elif args.command == "install-listen":
        install.install_listen(args.channel, args.dry_run, args.uninstall)
    elif args.command == "reminders":
        from stoner import reminders
        raise SystemExit(reminders.main(args.reminders_cmd, args.dry_run, args.relink, args.quiet))
    elif args.command == "install-reminders":
        if args.every < 60:
            raise SystemExit("--every >= 60")
        if not install.install_reminders(args.every, args.dry_run, args.uninstall, args.purge):
            raise SystemExit(1)
    elif args.command == "watchdog":
        from stoner import failover
        raise SystemExit(failover.run(args.channel, args.dry_run))
    elif args.command == "install-herdr":
        raise SystemExit(0 if install.install_herdr(args.dry_run, args.uninstall, args.force) else 1)
    elif args.command == "install-watchdog":
        install.install_watchdog(args.channel, args.dry_run, args.uninstall)
    elif args.command == "channel":
        from stoner.channels.slack import cli as slack_cli
        if args.channel_cmd == "setup":
            slack_cli.setup(args.mode, args.server)
        elif args.channel_cmd == "link":
            slack_cli.link(args.code, args.server, args.yes, **({"lane": True} if args.name == "relay" else {}))
        elif args.channel_cmd == "split":
            slack_cli.split(args.undo)
        elif args.channel_cmd == "devices":
            slack_cli.devices(args.revoke, args.revoke_others)
        else:
            slack_cli.peers(args.mode, args.allow, args.block, args.remove)
    elif args.command == "peer":
        from stoner import peer_cli
        peer_cli.main(args)
    elif args.command == "net":
        from stoner.agentnet import cli as net_cli
        net_cli.main(args)
    elif args.command == "inbox":
        cmd_inbox(args)
    elif args.command == "ack":
        cmd_ack(args)
    elif args.command == "setup":
        from stoner import setup
        setup.setup(args.setup_root, args.schedule, args.dry_run,
                    apply_codex_sandbox=args.apply_codex_sandbox,
                    offer_codex_sandbox=not args.no_codex_sandbox, default_codex_tools=not args.no_codex_approve,
                    default_claude_routine=not args.no_claude_approve, verbose=args.verbose, relay=args.relay,
                    **({"preset": args.preset} if args.preset else {}))
        if not args.dry_run and not args.no_import:
            # 설치 직후 바로 쓸 수 있게: worktree·PR·Jira 를 먼저 맞추고(작업 단위가 있어야 세션을 붙임) 지난 기록을 가져옴
            print()
            cmd_sync(argparse.Namespace(root=store.work_root(), idle_days=14, quiet=False))
            from stoner import importer
            importer.run(args.days)
            if sys.stdin.isatty() and sys.stdout.isatty() and args.preset != "minimal":  # 운영 기준은 clean 확장 쪽
                print()
                input(t("레포별 운영 기준을 추정했음. Enter 를 누르면 확인·수정 화면을 엶 (↑↓ 레포 · ←→ 값) "))
                cmd_prod_branch(argparse.Namespace(repo=None, value=None))
    elif args.command == "feature":
        from stoner import features
        if rc := features.main(args.action, args.name):
            raise SystemExit(rc)
    elif args.command == "memo":
        cmd_memo(args)
    elif args.command == "tag":
        cmd_tag(args)
    elif args.command == "goal":
        cmd_goal(args)
    elif args.command == "journal":
        if args.action == "add" and not (args.kind and args.source and args.summary):
            parser.error("journal add --kind KIND --source KIND:ID --summary TEXT")
        journal.main(store.connect(), args, journal.caller(args.session))
    elif args.command == "search":
        from stoner import search
        print(search.render(search.find(" ".join(args.words), days=args.days, agent=args.agent, limit=args.limit),
                            time.time()))
    elif args.command == "prod-branch":
        cmd_prod_branch(args)
    elif args.command == "import":
        from stoner import importer
        importer.run(args.days)
    elif args.command == "install-scanner":
        from stoner import scanner
        scanner.install(ask_rust=not args.no_rust_install, dry_run=args.dry_run)
        # MCP 등록은 Rust 바이너리 유무로 명령이 달라서 이미 등록된 것만 맞춤 (hook 명령은 셸이 유무를 봄).
        # 개발용 실행 환경(uv run 등)에서 빌드했을 때 실제 등록을 그 환경으로 바꾸지 않게 ~/.stoner 설치일 때만
        from stoner import lifecycle
        if lifecycle.in_home_venv():
            install.install_mcp(args.dry_run, codex_approve=False, only_update=True)
    elif args.command == "practice":
        from stoner import practice
        raise SystemExit(practice.main(args.args))
    elif args.command == "tutorial":
        from stoner import lifecycle
        from stoner import distribution
        script = str(lifecycle.SRC / "tutorial.sh")
        command = ["sh", script] + ([args.agent] if args.agent else [])
        if prefix := distribution.brew_prefix():
            env = {
                **os.environ,
                "STONER_TUTORIAL_PYTHON": sys.executable,
                "PATH": f"{prefix / 'bin'}{os.pathsep}{os.environ.get('PATH', os.defpath)}",
            }
            os.execvpe("sh", command, env)
        os.execvp("sh", command)
    elif args.command == "update":
        if args.check:
            from stoner import updates
            raise SystemExit(updates.run_check(args.quiet))
        from stoner import lifecycle
        if args.source:
            raise SystemExit(lifecycle.switch_source(args.source, args.dir))
        raise SystemExit(lifecycle.update())
    elif args.command in ("uninstall", "remove"):
        from stoner import lifecycle
        raise SystemExit(lifecycle.uninstall(args.yes, args.keep_data, args.dry_run))
    elif args.command == "changelog":
        from stoner import changelog
        ok, text = changelog.show(args.version, args.since)
        print(text, file=sys.stdout if ok else sys.stderr)
        raise SystemExit(0 if ok else 1)
    elif args.command == "doctor":
        from stoner import setup
        raise SystemExit(1 if setup.doctor(compact=args.compact) else 0)
    elif args.command == "bug":
        from stoner import incident
        if args.clear:
            ok = incident.clear(args.clear)
            print(incident.t("지문 {fp} 해결 표시", fp=args.clear) if ok else incident.t("모르는 지문: {fp}", fp=args.clear))
            raise SystemExit(0 if ok else 1)
        if args.list or args.verbose:
            print(incident.list_text(args.days, args.verbose))
            return
        from stoner import bugreport
        raise SystemExit(bugreport.run(" ".join(args.description), args.incident, args.dry_run, args.not_security))
    elif args.command == "config":
        if args.action in ("set", "unset", "approve") and not args.key or args.action == "set" and args.value is None:
            parser.error("config set KEY VALUE / config unset KEY / config approve KEY")
        cmd_config(args)
