"""stoner top: DB(SSOT)를 몇 초마다 읽어 보여주는 TUI. 항목을 골라 상세 화면으로 들어가고, 세션 pane 으로 이동.
상태를 바꾸는 동작은 sync 실행·herdr·cmux 포커스 이동·브라우저 열기·클립보드 복사·세션에 메시지 보내기뿐 (삭제 없음)."""
import curses
import json
import os
import select
import sqlite3
import subprocess
import sys
import time
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from stoner import adapters, agents, classify, goals, guard_exception, i18n, lanes, lineage, mailbox, memo, peer, prod, report, stale, store, tags, tasks, titles, top_config, top_docs, top_message, top_tools, model_policy, updates, usage, waittab

_EN = {
    "저장하고 정상 종료 후 재개하세요.": "Save first. Resume after exit only.",
    "대기나 Stop만으로는 전환되지 않습니다.": "Waiting or Stop alone is insufficient.",
    "재개 기록 있음 · 배정 시마다 다시 검증": "Resume recorded. Identity is checked on each send.",
    "같은 대화를 재개합니다. Goal은 변경하지 않습니다.": "Resume the same conversation. Goals stay unchanged.",
    "Mac 터미널에서 시작 위치로 이동한 뒤 실행하세요.": "In a Mac terminal, go to the original working directory and run",
    "세션 ID와 경로를 직접 확인한 뒤 승인하세요.": "Check the session ID and paths, then confirm in person.",
    "기존 작업자에게 보내는 일반 CLI 배정만 검증합니다.": "Only plain CLI assignments to existing workers are checked.",
    "MCP 발신 인증·권한 위임 미지원": "No MCP identity or permission grants.",
    "Telegram 권한 승인 미지원": "No Telegram approvals here.",
    "Telegram 승인은 별도 App Server 실행에서만 지원합니다.": "Telegram approvals require a separate App Server run.",
    "R 리포트": "R Report", "R/Esc 닫기": "R/Esc Close", "Tab 일간·주간": "Tab Day/Week",
    "[ 이전": "[ Previous", "] 현재": "] Current", "리포트": "Report",
    "리포트를 읽을 수 없음": "Could not read the report",
    "오늘 PR 머지 {m} · 새 PR {o} · 작업한 세션 {s} · handoff {h}":
        "Today {m} PRs merged · {o} opened · {s} sessions worked · {h} handoffs",
    "작업 세션 권한 생략 폴더": "Worker folders without permission prompts",
    " (승인 안 됨 → 쓰지 않음)": " (not approved → unused)",
    " (형식 오류 → 쓰지 않음)": " (invalid value → unused)",
    "바꾸기: stoner config set {key} '[\"~/폴더\"]' (터미널 승인) · 이 폴더에서 띄운 작업 세션은 확인창 없이 실행":
        "change: stoner config set {key} '[\"~/folder\"]' (terminal approval) · workers started there run without prompts",
    "Stoner 설정": "Stoner configuration",
    "도구": "Tools", "설정 › 도구": "Settings › Tools", "listen 다시 시작·doctor 점검·AI 진단": "Restart listen · doctor · AI diagnosis",
    "실행 중…": "Running…", "결과 있음": "Result ready",
    "기본: {command}": "Default: {command}", "설정한 명령 (승인됨)": "Configured command (approved)",
    "설정한 명령 · 승인 필요: stoner config approve {key}": "Configured command · needs approval: stoner config approve {key}",
    "listen 다시 시작": "Restart listen",
    "Enter: 채널 수신(stoner listen)을 끄고 바로 다시 띄움 (launchd)":
        "Enter: stop channel listening (stoner listen) and start it again (launchd)",
    "doctor 점검": "Doctor check", "Enter: stoner doctor 실행 (설치·연동 점검)": "Enter: run stoner doctor (install and integration checks)",
    "AI 진단": "AI diagnosis",
    "Enter: doctor 결과·listen·watchdog 로그를 AI 에게 보내 원인과 고칠 방법을 받음":
        "Enter: send doctor results and listen/watchdog logs to an AI for causes and fixes",
    "doctor 결과 보기": "View doctor result", "AI 진단 결과 보기": "View AI diagnosis",
    "AI 진단 명령 바꾸기": "Change the AI diagnosis command",
    "AI 진단을 쓰려면 dispatcher 엔진의 CLI 를 설치하거나 doctor_command 를 설정하세요":
        "Install the dispatcher engine's CLI or set doctor_command to use AI diagnosis",
    "Stoner 설정 › doctor 진단 (doctor_command)": "Stoner configuration › Doctor (doctor_command)",
    "doctor 결과": "Doctor result", "AI 진단 결과": "AI diagnosis", "결과 없음": "No result",
    "doctor 점검 시작 · 끝나면 결과 줄이 생김": "Doctor started · a result row appears when done",
    "AI 진단 시작 · 끝나면 결과 줄이 생김": "AI diagnosis started · a result row appears when done",
    "이미 실행 중": "Already running",
    "m 메시지": "m message", "할 일 줄에서 m": "Press m on a task row",
    "맡은 세션 없음 → 보낼 곳 없음": "No owning session → nowhere to send",
    "맡은 세션이 끝남 → 보낼 수 없음": "The owning session ended → cannot send",
    "문서": "Docs", "파일": "File", "길이": "Length", "{n}줄": "{n} lines", "문서 없음": "No docs",
    "설정 › Stoner 설정": "Settings › Stoner configuration",
    "설정 › Stoner 설정 › {name}": "Settings › Stoner configuration › {name}",
    "‹ Stoner 설정으로": "‹ Stoner configuration", "{n}개 · 고칠 수 있음 {m}": "{n} · {m} editable",
    "top·report·알림 글의 언어": "language of top, reports and notices",
    "목록 모양 (배지·패널·표)": "list look (badge, panel, table)",
    "터미널 화면 색 (report 색은 Stoner 설정 › 리포트)": "terminal colors (report colors: Stoner configuration › Report)",
    "stoner config 전체를 주제별로 (리포트·작업 세션·탭 정리·dispatcher 등)":
        "every stoner config key by topic (report, work sessions, tab lanes, dispatcher, …)",
    "←→ 값 고르기": "←→ choose value",
    "폴더 입력 (콜론으로 구분)": "Enter folders (colon-separated)",
    "저장할 수 없는 값": "Invalid setting value",
    "설정이 바뀜. 다시 열어 주세요": "Setting changed. Reopen it and try again",
    "{key} 저장": "Saved {key}",
    "새 버전 받음 → 입력이 없으면 다시 실행": "new version installed → restarting when idle",
    # 목록·요약
    "(티켓없음)": "(no ticket)", "없음": "none", "참고만": "looked only",
    "(참고 {n}곳)": "(looked at {n})", "참고 {n}곳": "looked at {n}", "작업한 세션 없는 worktree": "worktrees no session worked in",
    "작업한 worktree (최근 순)": "worktrees worked in (latest first)", " 외 {n}곳": " and {n} more",
    "  참고만 한 곳 {n}곳: {paths}": "  looked only at {n}: {paths}",
    "세션 {n}": "Sessions {n}", "작업 {n}": "Work {n}", "이벤트": "Events", "메시지 {n}": "Messages {n}",
    "설정": "Settings",
    # 할 일표
    "할 일 {n}": "Tasks {n}", "요청 할 일 {n}": "Requested tasks {n}", " · 거름: {state}": " · filter: {state}",
    "이 상태 할 일 없음 — f 로 거르기 바꾸기": "no tasks in this state — f to change filter",
    "⚠ 위험 확인 ({name})": "⚠ Risky ({name})", "그 세션 탭에서 확인": "check that session's tab",
    "그림 파일을 만들지 못함: {err}": "Could not write the diagram file: {err}",
    "번호": "No.", "맡은 세션": "Owner", "표시": "Flags", "다음·회신": "Next / reply",
    "할 일 진행 {open} · 내 답 필요 {wait} · 멈춤 {idle}": "tasks open {open} · needs you {wait} · stopped {idle}",
    "할 일": "Tasks", "내 답 필요": "needs you",
    "할 일 #{ref}": "Task #{ref}",
    "#{id}  {state}  ·  채널 {channel}": "#{id}  {state}  ·  channel {channel}",
    "만듦 {created}  ·  마지막 변경 {updated}  ·  끝남 {done}": "created {created}  ·  updated {updated}  ·  done {done}",
    "맡은 세션   {title} ({sid})  — Enter 상세 · g 이동": "Owner       {title} ({sid})  — Enter details · g focus",
    "열린 할 일 없음\ndispatcher 나 세션에 일을 맡기면 여기에 보임": "No open tasks\nGive work to the dispatcher or a session and it appears here",
    "켜진 세션 없음\n새 탭에서 claude 나 codex 를 켜면 보임\n켰는데 안 보이면 stoner doctor 로 설치 확인":
        "No sessions are running\nStart claude or codex in a new tab and it appears here\nIf it does not, check the setup with stoner doctor",
    "최근 7일 동안 따로 만든 worktree 에서 한 작업 없음\n세션이 worktree 에서 일하면 여기에 보임":
        "No work in a separate worktree in the last 7 days\nWork appears here when a session uses a worktree",
    "메시지 없음\n나와 세션, 세션끼리 보낸 메시지가 보임": "No messages yet\nMessages to, from and between sessions appear here",
    "메모 없음": "No memos",
    "이 대상의 메시지 없음 — Tab 으로 바꾸기": "No messages here — press Tab to change the group",
    "찾기는 메모 탭에서만 됨 · 지난 대화는 stoner search <말>": "Search is in the Memos tab · past conversations: stoner search <words>",
    "이 화면에서 안 쓰는 키": "That key does nothing here",
    "→ 로 목록에 들어간 뒤 누르세요": "Press → to enter the list first",
    "이 태그의 열린 할 일 없음 — t 로 태그 바꾸기": "No open tasks with this tag — t to change tag",
    "이 태그의 이 상태 할 일 없음 — t 로 태그, f 로 상태 바꾸기": "No tasks with this tag in this state — t to change tag, f state",
    "열린 메모 없음 — f 로 상태 바꾸기": "No open memos — f to change state",
    "이 상태 메모 없음 — f 로 상태 바꾸기": "No memos in this state — f to change state",
    "이 대상의 이 상태 메모 없음 — Tab 으로 대상, f 로 상태 바꾸기": "None for this audience and state — Tab for audience, f for state",
    "이 대상의 메모 없음 — Tab 으로 바꾸기": "No memos for this audience — Tab to change it",
    "아직 일어난 일 없음\n세션 시작·끝, 메시지, PR 이 쌓임": "Nothing yet\nSessions, messages and PRs are listed here",
    "이 대상의 이벤트 없음": "No events for this audience",
    "맡은 세션   없음": "Owner       none", "다음 할 일  {text}": "Next        {text}",
    "원 요청": "Original request", "마지막 회신": "Last reply",
    "원 메시지 #{source}  ·  handoff #{handoff}": "source #{source}  ·  handoff #{handoff}",
    "맡은 세션 없음": "no owner session", "f 거르기": "f filter", "t 태그": "t tag",
    "태그        {tags}": "tags        {tags}",
    "살아 있는 세션 {n}": "Live sessions {n}", "작업 (● 활성 세션) {n}": "Work (● live session) {n}",
    "목표 {n}": "Goals {n}", "목표 담당": "Goal lead", "작업자": "Worker",
    "목표 #{name}": "Goal #{name}", "목표 담당 미배정": "Goal lead unassigned", "목표 담당 미접속": "Goal lead offline",
    "핵심 결과 {done}/{total} · 기한 {due}": "Key results {done}/{total} · Due {due}",
    "완료": "done", "승인": "Approval", "완료 기록": "Record", "기록": "Note", "대기 작업": "Pending",
    "완료만": "Done only", "모든 상태": "All states", "상태·종류": "State · Kind",
    "승인 근거 {source}": "Approval source {source}", "만료 시각 {date}": "Expires {date}",
    "만료됨 {date}": "expired {date}", "기한 기록 없음": "No expiry recorded",
    "메모 검색": "Search memos", "본문에서 찾을 단어": "Find text in memo bodies",
    "메모 검색 취소": "Memo search cancelled", "/ 검색": "/ search", "f 상태": "f state",
    "새 승인 근거가 필요합니다": "New approval source needed",
    "Enter 검색": "Enter search", "검색": "search", "검색 결과 없음": "No matching memos",
    "만료": "expired", "확인 {n}/{total}": "seen {n}/{total}", "확인함": "seen", "전달 {n}곳": "sent to {n}", "전달 완료": "delivered",
    "보낸 쪽 → 받는 쪽": "From → To", "제목 없음": "Untitled",
    "방향": "Dir", "받음": "in", "전달됨": "fwd", "답장": "reply", "사람": "person", "경유": "relay", "발송": "sent", "실패": "failed",
    "전체": "All", "Tab 대상(전체·사용자·에이전트)": "Tab audience (all·user·agent)", "[ ] 탭": "[ ] tabs",
    "위 탭은 메시지·메모·이벤트 흐름에 적용": "top tabs apply to messages, memos and the event stream",
    "승인은 모두 사용자 허락이라 위 탭이 걸리지 않음": "approvals all come from the user, so the top tabs do not apply",
    "→ 계보 미리보기": "→ lineage preview", "Enter 상세": "Enter details", "↑↓ 계보 줄": "↑↓ lineage lines",
    "PgUp/PgDn 한 화면": "PgUp/PgDn one screen",
    "→/Enter 메시지 상세": "→/Enter message details", "← 목록으로": "← back to list",
    "계보 · {who}": "Lineage · {who}", "t 계보": "t lineage", "x 거부": "x deny", "a 승인": "a approve", "Enter 메시지 상세": "Enter message details",
    "답": "reply", "근거": "ref", "채널": "chan", "결과": "result",
    "{channel} 원문": "{channel} original", "{channel} 원문 (전달됨)": "{channel} original (forwarded)",
    "사용자 터미널": "user terminal", "… {n}개 더": "… {n} more", "계보 없음": "no lineage",
    "계보 미리보기": "Lineage preview",
    "요청": "requested by", "저널": "journal", "계보 · 이벤트": "Lineage · event", "계보 · 메모": "Lineage · memo",
    "실행 요청": "run request", "작업 요청": "operation request",
    "이벤트 · 변경": "Events · change", "이벤트 · 시스템": "Events · system", "사용자": "User",
    "변경": "Change", "시스템": "System", "변경만": "Changes", "시스템만": "System",
    "이벤트 #{ref}": "Event #{ref}", "출처 {source} · 종류 {kind}": "Source {source} · type {kind}",
    "→/Enter 작업 {unit} 열기": "→/Enter open work {unit}", "→/Enter 작업 상세": "→/Enter work details",
    "최근 이벤트": "Recent events", "메시지": "Messages",
    "없음 (첫 sync 는 backfill 이라 표시 안 함)": "none (the first sync is a backfill and is hidden)",
    "세션 {n} ({agents})": "sessions {n} ({agents})", "작업 {n}개": "work {n}",
    "정리 자동 {auto} / 확인 {ask}": "cleanup auto {auto} / review {ask}",
    "미전달 메시지 {n}": "undelivered {n}", "마지막 sync {ago}": "last sync {ago}",
    "대기": "pending", "전달{n}": "sent {n}", "/확인{n}": "/acked {n}",
    # 표 머리글
    "ID": "ID", "에이전트": "Agent", "버전": "Version", "환경": "Env", "마지막": "Last",
    "worktree": "Worktrees", "티켓": "Ticket", "상태": "Status", "정리": "Cleanup", "제목": "Title",
    "시각": "Time", "작업": "Work", "내용": "Text", "종류": "Kind", "보낸 쪽": "From", "받는 쪽": "To",
    "전달": "Delivery", "항목": "Setting", "값": "Value", "설명": "Note",
    # 설정
    "언어": "Language", "TUI 스타일": "TUI style", "색상 팔레트": "Color palette",
    "터미널 기본": "Terminal", "선명": "Vivid", "팔레트: {v}": "Palette: {v}", "p 팔레트": "p palette",
    "Enter/→ 로 바꾸기 · 어디서든 p 로 다음 팔레트": "Enter/→ to change · press p anywhere for next palette",
    "한국어": "한국어", "English": "English",
    "배지": "badge", "패널": "panel", "표": "table",
    "Enter/→ 로 바꾸기 · 모든 stoner 출력에 적용": "Enter/→ to change · applies to all stoner output",
    "Enter/→ 로 바꾸기 · 배지: 색 배지 / 패널: 테두리 / 표: 머리글": "Enter/→ to change · badge: colored badges / panel: borders / table: headers",
    "언어: {v}": "Language: {v}", "TUI 스타일: {v}": "TUI style: {v}",
    # 상세
    "(sync 전)": "(not synced)", "세션 · worktree": "sessions · worktrees",
    "작업 {ref}": "Work {ref}", "세션 {ref}": "Session {ref}", "기록 없음": "no record",
    "세션 ID      {ref}": "Session ID   {ref}",
    "에이전트      {agent} {version}  ({env})  pid {pid}": "Agent        {agent} {version}  ({env})  pid {pid}",
    "시작 위치     {cwd}": "Started in   {cwd}",
    "시작 · 마지막 {started} · {seen}  (마지막 프롬프트 {prompt})":
        "Start · last {started} · {seen}  (last prompt {prompt})",
    "상태          {state}": "State        {state}", "종료": "ended", "활성": "active",
    "herdr        {where}": "herdr        {where}", "herdr 밖 세션": "outside herdr", "  → g 로 이동": "  → g to focus",
    "합쳐짐        → {sid}  (같은 대화가 이 세션 ID 로 이어짐, Enter 로 열기)":
        "Merged into  → {sid}  (same conversation continues under this session ID, Enter to open)",
    "이전 ID       {ids}  (같은 대화, 기록 합침)": "Earlier IDs  {ids}  (same conversation, records merged)",
    "{n}회": "{n}x",
    "PR (hook 기록)": "PRs (seen by hook)",
    "허락": "Granted", "끝남": "ended", "다시 물을 것": "ask again", "기한 없음": "no deadline", "근거 없음": "no source",
    "허락 {n} · 만료 {m}": "granted {n} · expired {m}",
    " (추정)": " (guessed)", "메모": "Memos", "메모 {n}": "Memos {n}", "직접": "you", "남긴 곳": "from", "남긴 곳     직접 (top 또는 터미널)": "from        you (top or terminal)",
    "없음 — stoner memo '내용' 또는 에이전트에게 '메모해 둬'":
        "none — stoner memo '<text>' or ask an agent to note it",
    "이 세션이 남긴 메모 {n}": "memos left by this session {n}", "메모 #{ref}": "memo #{ref}",
    "끝남 {ago}": "done {ago}", "열림": "open", "#{id}  {state}  ·  남김 {ago}  — e 고치기 · x 끝냄·되돌림":
        "#{id}  {state}  ·  left {ago}  — e edit · x done·reopen",
    "worktree    {path}": "worktree    {path}", "남긴 세션   {sid}  (Enter 로 열기)": "left by     {sid}  (Enter to open)",
    "메모 #{id} 끝냄": "memo #{id} done", "메모 #{id} 되돌림": "memo #{id} reopened",
    "Enter 메모 열기": "Enter open memo", "＋ 새 메모  — Enter 또는 n": "＋ new memo  — Enter or n",
    "메모 {n}  — Enter 로 이 작업에 새 메모": "Memos {n}  — Enter for a new memo on this work",
    "메모 취소": "memo cancelled", "메모 #{id} 고침": "memo #{id} updated", "메모 #{id} 수정": "edit memo #{id}",
    "e 고치기": "e edit", "빈 메모": "empty memo", "메모 #{id} 남김": "memo #{id} saved",
    "작업 없음": "no work", "{n}자": "{n} chars", "새 메모": "new memo", "저장": "save", "줄바꿈": "newline",
    "이동": "move", "취소": "cancel", "작업에 붙이지 않은 메모": "not attached to any work",
    "첫 줄은 목록에 보이는 제목, 그 아래에 자세한 내용": "first line shows in the list; details below",
    "Enter 저장 · Shift+Enter 줄바꿈 · ←→↑↓ 이동 · Esc 취소": "Enter save · Shift+Enter newline · ←→↑↓ move · Esc cancel", "Enter/n 새 메모": "Enter/n new memo", "n 새 메모": "n new memo", "x 끝냄·되돌림": "x done·reopen", "x 끝냄": "x done", "↑↓ 선택": "↑↓ select", "‹ 설정으로": "‹ settings", "Enter·← 로 돌아가기": "Enter·← to go back",
    "설정 › 운영 브랜치": "Settings › production branch", "설정 › 사람 간 메시지": "Settings › messages from people",
    "사람 간 메시지": "messages from people", "받기 정책": "receive policy",
    "Enter 로 열기 · 다른 사람이 stoner 로 보내는 메시지를 누구에게 받을지": "Enter to open · who may message you through stoner",
    "Enter 로 편집 → ←→ 로 blacklist·whitelist · Esc 로 끝": "Enter to edit → ←→ blacklist/whitelist · Esc to finish",
    "blacklist: 목록에 없는 사람 모두 받음 (비면 전체 허용)": "blacklist: everyone not listed (empty = everyone)",
    "whitelist: 목록에 있는 사람만 받음": "whitelist: only listed people",
    "Enter 로 입력 · 이름이나 Slack ID, 쉼표로 여럿": "Enter to type · names or Slack IDs, comma separated",
    "relay 서버에서 정책을 못 읽음: {err}": "could not read the policy from the relay: {err}",
    "받기 정책: {v}": "receive policy: {v}", "이름·ID 입력 (쉼표로)": "type names or IDs (comma separated)", "다시 탐지": "re-detect", "운영 브랜치 설정": "production branch",
    "레포 {n}개": "{n} repos", " · 추정 {n}": " · {n} guessed",
    "Enter 로 열기 · 운영 PR(최종 반영)으로 볼 기준": "Enter to open · which PRs count as shipped",
    "Enter 로 편집 → ←→ 로 고르기 · i 브랜치 이름 입력 · Esc 로 끝": "Enter to edit → ←→ pick · i type branch · Esc done",
    "실행": "run", "← 설정으로": "← settings", "Enter 열기": "Enter open",
    "Enter: 정하지 않은 레포를 지금 PR·브랜치로 다시 추정 (새 레포는 sync 때 추가)":
        "Enter: re-guess repos you have not set, from current PRs·branches (new repos come with sync)",
    "운영 기준 다시 추정: 레포 {n}개": "re-guessed production rules: {n} repos",
    "운영 기준 {repo}: {v}": "production {repo}: {v}", "브랜치 이름 입력": "type branch name",
    "Enter 저장": "Enter save", "←→↑↓ 이동": "←→↑↓ move", "i 브랜치 이름 입력": "i type branch",
    "{title} {n}/{total}개 · 운영 PR 만  — Enter 로 전체 보기": "{title} {n}/{total} · production only  — Enter for all",
    "{title} {n}개  — Enter 로 운영 PR 만 보기": "{title} {n}  — Enter for production only",
    "  없음 (hook 이 PR 생성을 본 적 없음)": "  none (hook has not seen a PR being created)",
    "같은 브랜치의 다른 PR {n}개 (이 세션 PR 제외)":
        "{n} other PRs on the same branches (excluding this session's)",
    "제목          {title}": "Title        {title}",
    "  — Enter 로 펼치기": "  — Enter to expand", "Enter/→ 펼치기·접기": "Enter/→ expand·collapse",
    "메시지 (받음·보냄)  — Enter 로 이 세션에 보내기": "Messages (received·sent)  — Enter to send to this session",
    "보냄": "sent", "받음({adapter})": "received({adapter})", "  없음": "  none",
    "세션 {ref} · {agent}": "Session {ref} · {agent}", "메시지 #{ref}": "Message #{ref}",
    "답장 대상": "Reply to", "회신 #{ref} 전문  (Enter 로 열기)": "Full reply #{ref}  (Enter to open)", "(Enter 로 열기)": "(Enter to open)",
    "생성 {created}  ·  만료 {expires}": "Created {created}  ·  expires {expires}", "제목: {subject}": "Subject: {subject}",
    "  확인 {ago}": "  acked {ago}", "  미확인": "  not acked", "  아직 전달 안 됨": "  not delivered yet",
    # 동작 결과
    "herdr 밖 세션이라 이동 불가": "session is outside herdr, cannot focus",
    "herdr·Orca·cmux 밖 세션이라 이동 불가": "session is outside herdr, Orca and cmux, cannot focus",
    "Orca {where} 로 이동": "focused Orca {where}",
    "Orca         {where}": "Orca         {where}",
    "cmux {where} 로 이동": "focused cmux {where}",
    "cmux         {where}": "cmux         {where}",
    "cmux 에서 못 찾음 (창이 닫혔을 수 있음)": "not found in cmux (the tab may be closed)",
    "위치          herdr·Orca·cmux 밖 세션": "location     outside herdr, Orca and cmux",
    "{pane} 로 이동": "focused {pane}", "이동 실패: {err}": "focus failed: {err}",
    "티켓 없는 작업": "work has no ticket", "열기 {url}": "opened {url}", "열기 실패: {err}": "open failed: {err}",
    "복사됨 {text}": "copied {text}", "복사 실패: {err}": "copy failed: {err}",
    "열 수 없는 항목": "nothing to open", "보내기 취소": "send cancelled", "빈 메시지": "empty message",
    "답 보냄 · 읽으면 할 일 목록에 표시됨": "Answer sent · the task list shows when it is read",
    "#{mid} 보냄 · 우편함 저장, 수신 미확인": "#{mid} queued · receipt pending",
    "보내지 않음 · 허용·거부라면 확인창에서 답하세요 · 할 말이면 한 번 더 보내기 · 초안 유지":
        "Not sent yet · to allow or deny, use the prompt · to send it as a message, send again · draft kept",
    "확인창이 닫혀 보내지 않음 · 다시 보내면 메시지로 감 · 초안 유지": "The prompt has closed · not sent · send again to send it as a message · draft kept",
    "허용·거부는 메시지로 보낼 수 없음 · 확인창에서 답하세요 · 초안 유지": "Allow or deny cannot be sent as a message · answer in the prompt · draft kept",
    "대상 변경 또는 종료 · 전송 안 함 · 초안 유지": "Target changed or ended · not sent · draft kept",
    "저장 실패 · 초안 유지": "Could not save · draft kept",
    "초안 보관": "Draft kept", "Esc 초안 보관": "Esc keep draft",
    "확인 대기·보호 세션에는 직접 입력할 수 없음": "Cannot type into a waiting or protected session",
    "이 메시지는 세션에 답장할 수 없음": "This message has no local session to reply to",
    "m 답장": "m reply", "도착": "arrived",
    "herdr·Orca 밖 세션이라 직접 입력 불가 — Tab 으로 stoner 메시지로 바꿔서 보내기":
        "session is outside herdr and Orca, cannot type into it — press Tab to send as a stoner message",
    "Orca 입력 실패 (확인 창이 열려 있을 수 있음)": "Orca input failed (a prompt may be open)",
    "입력 실패: {err}": "input failed: {err}", "{pane} 에 직접 입력함": "typed into {pane}",
    "이동할 대상 없음": "nothing to focus", "복사할 대상 없음": "nothing to copy",
    "stoner 메시지": "stoner message", "직접 입력": "type directly",
    "sync 중…": "syncing…",
    # 하단 키 안내 (키 · 설명)
    "Esc 뒤로": "Esc back", "↑↓ 이동": "↑↓ move", "PgUp/PgDn 구역 이동": "PgUp/PgDn move by section",
    "Home/End 처음/끝": "Home/End top/bottom", "q 종료": "q quit",
    "Enter 전체 ↔ 운영 PR 만": "Enter all ↔ production PRs only",
    "Enter/g PR 열기": "Enter/g open PR", "Enter 브라우저에서 그림 보기": "Enter view diagram in browser", "c PR 링크 복사": "c copy PR link",
    "Enter/g 세션 이동": "Enter/g focus session", "g 세션 이동": "g focus session", "c ID 복사": "c copy ID", "g pane 이동": "g focus pane",
    "g 티켓 열기": "g open ticket", "c URL 복사": "c copy URL", "Enter 보내기": "Enter send",
    "↑↓ 탭 선택": "↑↓ pick tab", "→/Enter 목록으로": "→/Enter to list", "r 갱신": "r refresh", "s sync": "s sync",
    "← 탭으로": "← tabs", "↑↓ PgUp/PgDn 선택": "↑↓ PgUp/PgDn select", "→/Enter 상세": "→/Enter details",
    "g 이동/열기": "g focus/open", "c 복사": "c copy", "C 정리(AI)": "C cleanup (AI)", "→/Enter 바꾸기": "→/Enter change",
    "Shift+Enter 줄바꿈": "Shift+Enter newline", "⌥⌫ 단어": "⌥⌫ word",
    "⌘⌫ 줄 삭제": "⌘⌫ line", "Tab 방식 전환(stoner 메시지 ↔ 직접 입력)": "Tab switch (stoner message ↔ direct input)",
    "Esc 취소": "Esc cancel", "에이전트 작업 현황": "agent work status", "세션": "sessions",
    "확인 필요": "review", "미전달": "undelivered", "←→ 값 바꾸기": "←→ change value", "Enter/Esc 완료": "Enter/Esc done",
    "Enter 편집": "Enter edit", "PgUp/PgDn 처음/끝 탭": "PgUp/PgDn first/last tab", "Enter 로 편집 → ←→ 로 바꾸기 · Esc 로 끝 · 어디서든 p":
        "Enter to edit → ←→ to change · Esc to finish · p anywhere",
    "Enter 로 편집 → ←→ 로 바꾸기 · Esc 로 끝": "Enter to edit → ←→ to change · Esc to finish",
    "눌러 보기: PgUp PgDn Home End ↑↓←→ (q 종료)": "Press keys: PgUp PgDn Home End ↑↓←→ (q to quit)",
    "모름": "unknown", "curses 가 못 바꿔서 stoner 가 직접 해석": "curses did not map it, stoner decodes it",
    "curses 가 바로 인식": "recognised by curses",
}
t = i18n.translator(_EN)

# 한글 입력 상태에서 눌린 키(두벌식)를 영문 키로 바꿔서 단축키가 그대로 동작하게 함
KO_KEYS = dict(zip("ㅂㅈㄷㄱㅅㅛㅕㅑㅐㅔㅁㄴㅇㄹㅎㅗㅓㅏㅣㅋㅌㅊㅍㅠㅜㅡ", "qwertyuiopasdfghjklzxcvbnm"))
KO_KEYS["ㄲ"] = "R"
# 세션 상세의 보내기 입력창 방식. stoner: 우편함(받는 쪽은 참고 정보로 받음), herdr: 그 herdr pane·Orca 터미널에 사용자 프롬프트로 직접 입력
COMPOSE_MODES = {"stoner": "stoner 메시지", "herdr": "직접 입력", "memo": "메모"}
# 입력창에서 줄바꿈으로 받는 키 시퀀스. 터미널은 기본적으로 Shift+Enter 를 Enter 와 똑같이 보내서,
# 입력창이 열려 있는 동안 kitty 키보드 프로토콜(CSI > 1 u)을 켜서 Shift+Enter 를 구분해 받음
KITTY_ON, KITTY_OFF = b"\x1b[>1u\x1b[?2004h", b"\x1b[?2004l\x1b[<u"
NEWLINE_SEQS = {"\x1b[13;2u",      # kitty: Shift+Enter
                "\x1b[27;2;13~",   # xterm modifyOtherKeys: Shift+Enter
                "\x1b\r", "\x1b\n"}  # Alt(Option)+Enter, 또는 Shift+Enter 를 ESC+Enter 로 보내게 설정한 터미널
# Option+Backspace: 앞 단어 지우기 (ESC+DEL, kitty Alt+Backspace, Ctrl+W)
WORD_DELETE_SEQS = {"\x1b\x7f", "\x1b\b", "\x1b[127;3u", "\x17", "\x1b[119;5u"}
# Cmd+Backspace: 줄 처음까지 지우기 (터미널이 Ctrl+U 로 보내는 경우가 많음, kitty Super+Backspace, kitty Ctrl+U)
LINE_DELETE_SEQS = {"\x15", "\x1b[127;9u", "\x1b[117;5u"}
# 터미널·멀티플렉서(herdr 등)가 보내는 형식이 terminfo 와 다르면 curses 가 키로 못 바꾸고 ESC + 글자들로 넘김.
# 그런 경우를 위해 흔히 쓰는 형식을 직접 키로 바꿈 (normal·application 커서 모드, xterm·rxvt·vt 형식)
ESC_KEYS = {
    "\x1b[5~": curses.KEY_PPAGE, "\x1b[6~": curses.KEY_NPAGE,
    "\x1b[H": curses.KEY_HOME, "\x1bOH": curses.KEY_HOME, "\x1b[1~": curses.KEY_HOME, "\x1b[7~": curses.KEY_HOME,
    "\x1b[F": curses.KEY_END, "\x1bOF": curses.KEY_END, "\x1b[4~": curses.KEY_END, "\x1b[8~": curses.KEY_END,
    "\x1b[A": curses.KEY_UP, "\x1bOA": curses.KEY_UP, "\x1b[B": curses.KEY_DOWN, "\x1bOB": curses.KEY_DOWN,
    "\x1b[C": curses.KEY_RIGHT, "\x1bOC": curses.KEY_RIGHT, "\x1b[D": curses.KEY_LEFT, "\x1bOD": curses.KEY_LEFT,
    "\x1b[Z": curses.KEY_BTAB,
}
# 키보드에 Home/End/PgUp/PgDn 이 없거나 터미널이 가로채는 경우의 대체 키 (less·vim 과 같은 배치)
KEY_ALIASES = {4: curses.KEY_NPAGE, 21: curses.KEY_PPAGE,  # Ctrl+D / Ctrl+U
               ord("<"): curses.KEY_HOME, ord(">"): curses.KEY_END}
CANCEL_SEQS = {"\x1b", "\x1b[27u"}  # Esc (kitty 프로토콜이 켜지면 Esc 는 CSI 27 u 로 옴)

STYLES = ("badge", "panel", "table")
STYLE_LABELS = {"badge": "배지", "panel": "패널", "table": "표"}
LANG_LABELS = {"ko": "한국어", "en": "English"}
LANGS_NEXT = {"ko": "en", "en": "ko"}

# ---------- 색 ----------
HUES = ("red", "green", "yellow", "blue", "magenta", "cyan", "muted", "orange")
PALETTE = {hue: n for n, hue in enumerate(HUES, 1)}  # 색 → curses pair 번호 (칩은 +10, 선택 줄 30, 바탕 31)
# 선명: 데이터 종류마다 색 (이전 방식, 그대로 유지)
ROLE_VIVID = {
    "agent:claude": "yellow", "agent:codex": "green", "agent:gemini": "blue",
    "state:OPEN": "green", "state:MERGED": "magenta", "state:CLOSED": "red",
    f"tier:{classify.ACTIVE}": "green", f"tier:{classify.ASK}": "yellow",
    f"tier:{classify.AUTO}": "cyan", f"tier:{classify.PROTECT}": "blue",
    "jira:done": "green", "jira:indeterminate": "blue", "jira:new": "muted",
    "msg:handoff": "magenta", "msg:event": "cyan", "msg:reply": "green",
    "live": "green", "accent": "cyan", "id": "muted", "time": "muted", "muted": "muted",
    "ok": "green", "warn": "yellow", "brand": "magenta", "badge": "cyan", "key": "cyan", "code": "green",
}
# 테마 팔레트 공통 규칙. 같은 색은 팔레트가 달라도 같은 뜻:
#   초록 = 살아 있음·진행 중·OPEN·완료, 보라 = MERGED·작업 넘기기, 빨강 = CLOSED·실패, 노랑 = 확인 필요,
#   파랑 = 커서·티켓 키·진행 중 티켓, 회색 = 시각·ID·버전 같은 보조 정보, 보호(할 일 없음)도 회색.
#   PR 상태는 GitHub 와 같은 색. 에이전트 종류는 가장 중요한 구분이라 claude 주황 / codex 청록 / gemini 파랑
ROLE_THEMED = {
    "agent:claude": "orange", "agent:codex": "cyan", "agent:gemini": "blue",
    "state:OPEN": "green", "state:MERGED": "magenta", "state:CLOSED": "red",
    f"tier:{classify.ACTIVE}": "green", f"tier:{classify.ASK}": "yellow",
    f"tier:{classify.AUTO}": "cyan", f"tier:{classify.PROTECT}": "muted",
    "jira:done": "green", "jira:indeterminate": "blue", "jira:new": "muted",
    "msg:handoff": "magenta", "msg:event": "cyan", "msg:reply": "green",
    "live": "green", "accent": "blue", "id": "muted", "time": "muted", "muted": "muted",
    "ok": "green", "warn": "yellow", "err": "red", "brand": "magenta", "badge": "blue", "key": "blue", "code": "cyan",
}
# 테마 팔레트: 각 테마의 공식 색표에서 바탕(bg)·본문(text)·보조 글자(muted)·선택 줄(sel)·색을 가져옴.
# 바탕을 직접 칠해서 터미널 테마와 상관없이 대비가 유지됨. 보조 글자는 바탕 대비 4.5:1 이상이 되는 단계를 고름.
# 터미널 기본·선명은 바탕을 칠하지 않고 터미널 테마의 16색을 씀
PALETTES = {
    "terminal": {"label": "터미널 기본", "roles": "themed"},
    "vivid": {"label": "선명", "roles": "vivid"},
    "catppuccin": {"label": "Catppuccin Mocha", "roles": "themed", "bg": "#1e1e2e", "text": "#cdd6f4",
                   "muted": "#a6adc8", "sel": "#45475a", "red": "#f38ba8", "green": "#a6e3a1", "yellow": "#f9e2af",
                   "blue": "#89b4fa", "magenta": "#cba6f7", "cyan": "#94e2d5", "orange": "#fab387"},
    "tokyonight": {"label": "Tokyo Night", "roles": "themed", "bg": "#1a1b26", "text": "#c0caf5",
                   "muted": "#9aa5ce", "sel": "#3b4261", "red": "#f7768e", "green": "#9ece6a", "yellow": "#e0af68",
                   "blue": "#7aa2f7", "magenta": "#bb9af7", "cyan": "#7dcfff", "orange": "#ff9e64"},
    "nord": {"label": "Nord", "roles": "themed", "bg": "#242933", "text": "#eceff4", "muted": "#a3abbd",
             "sel": "#4c566a", "red": "#bf616a", "green": "#a3be8c", "yellow": "#ebcb8b", "blue": "#88c0d0",
             "magenta": "#b48ead", "cyan": "#8fbcbb", "orange": "#d08770"},
    "gruvbox": {"label": "Gruvbox Dark", "roles": "themed", "bg": "#282828", "text": "#ebdbb2", "muted": "#bdae93",
                "sel": "#504945", "red": "#fb4934", "green": "#b8bb26", "yellow": "#fabd2f", "blue": "#83a598",
                "magenta": "#d3869b", "cyan": "#8ec07c", "orange": "#fe8019"},
    "github_dark": {"label": "GitHub Dark", "roles": "themed", "bg": "#0d1117", "text": "#e6edf3",
                    "muted": "#9198a1", "sel": "#1f3a5f", "red": "#ff7b72", "green": "#3fb950", "yellow": "#d29922",
                    "blue": "#58a6ff", "magenta": "#bc8cff", "cyan": "#39c5cf", "orange": "#ffa657"},
    "github_light": {"label": "GitHub Light", "roles": "themed", "bg": "#ffffff", "text": "#1f2328",
                     "muted": "#59636e", "sel": "#ddf4ff", "chip_fg": "#ffffff", "red": "#cf222e", "green": "#1a7f37",
                     "yellow": "#9a6700", "blue": "#0969da", "magenta": "#8250df", "cyan": "#1b7c83",
                     "orange": "#bc4c00"},
}
PALETTE_ORDER = tuple(PALETTES)
BADGE_ROLES = ("agent", "state", "tier", "jira", "msg", "badge")  # 배지 스타일에서 칩(색 배경)으로 그리는 역할
# 터미널 기본·선명의 256색 칩·선택 줄: 어두운 배경 + 밝은 글자를 직접 지정
CHIP_256 = {"red": (217, 52), "green": (157, 22), "yellow": (229, 58), "blue": (153, 17),
            "magenta": (219, 53), "cyan": (159, 23), "muted": (250, 238), "orange": (223, 94)}
SEL_256 = (255, 24)  # 선택 줄: 흰 글자 + 짙은 파랑 배경
_colors_on = False
_rich = False  # 256색 사용 가능 (테마 팔레트·칩·선택색)
_palette = "terminal"
_screen = None  # 바탕색을 칠할 화면 (curses 실행 중에만)


def memo_origin() -> str | None:
    """top 에서 쓴 메모의 사람 근거: 에이전트 표지 없는 터미널에서만 'top' (guard_exception.person_at_terminal 과 같은 판정).
    아니면 근거 없음 → 미리알림에 안 보냄."""
    from stoner import guard_exception
    return "top" if guard_exception.person_at_terminal() else None


def hex256(code: str) -> int:
    """#rrggbb → 가장 가까운 xterm 256색 번호 (6×6×6 색 큐브와 회색 24단계 중)."""
    r, g, b = (int(code[i:i + 2], 16) for i in (1, 3, 5))
    levels = (0, 95, 135, 175, 215, 255)

    def near(v):
        return min(range(6), key=lambda i: abs(levels[i] - v))
    ci = (near(r), near(g), near(b))
    cube = (levels[ci[0]], levels[ci[1]], levels[ci[2]])
    gi = max(0, min(23, round((sum((r, g, b)) / 3 - 8) / 10)))
    gray = 8 + gi * 10

    def dist(c):
        return (c[0] - r) ** 2 + (c[1] - g) ** 2 + (c[2] - b) ** 2
    if dist((gray, gray, gray)) < dist(cube):
        return 232 + gi
    return 16 + 36 * ci[0] + 6 * ci[1] + ci[2]


def init_colors(screen=None) -> None:
    global _colors_on, _rich, _screen
    _screen = screen
    if not curses.has_colors():
        return
    curses.start_color()
    curses.use_default_colors()
    _rich = curses.COLORS >= 256 and curses.COLOR_PAIRS >= 32
    _colors_on = True
    apply_palette(_palette)


def themed(name: str | None = None) -> dict | None:
    """바탕을 직접 칠하는 테마 팔레트면 그 색표, 아니면 None. 256색이 안 되는 터미널에서는 늘 None."""
    pal = PALETTES[name or _palette]
    return pal if "bg" in pal and (_rich or not _colors_on) else None


def apply_palette(name: str) -> None:
    """팔레트 선택. curses 가 켜져 있으면 색 pair 와 바탕을 다시 정의 (화면의 같은 pair 도 바로 바뀜)."""
    global _palette
    _palette = name if name in PALETTES else "terminal"
    if not _colors_on:
        return
    theme = themed()
    base = {"red": curses.COLOR_RED, "green": curses.COLOR_GREEN, "yellow": curses.COLOR_YELLOW,
            "blue": curses.COLOR_BLUE, "magenta": curses.COLOR_MAGENTA, "cyan": curses.COLOR_CYAN,
            "orange": curses.COLOR_YELLOW}  # 16색에는 주황이 없어서 노랑으로
    bg = hex256(theme["bg"]) if theme else -1
    for hue, n in PALETTE.items():
        if theme:
            fg = hex256(theme[hue])
        else:
            fg = base.get(hue, 8 if curses.COLORS >= 16 else curses.COLOR_WHITE)  # muted: 밝은 검정(회색)
        curses.init_pair(n, fg, bg)
        if _rich:
            # 테마: 색 칩 + 바탕색 글자 (밝은 테마는 흰 글자). 그 밖: 어두운 칩 + 밝은 글자
            chip = (hex256(theme.get("chip_fg", theme["bg"])), hex256(theme[hue])) if theme else CHIP_256[hue]
            curses.init_pair(10 + n, *chip)
    if _rich:
        curses.init_pair(30, *((hex256(theme["text"]), hex256(theme["sel"])) if theme else SEL_256))
    if theme:
        curses.init_pair(31, hex256(theme["text"]), bg)
    if _rich:
        # 떠 있는 상자(메모 입력)의 바탕: 화면 바탕과 글자색을 조금 섞은 색. 테마가 없으면 어두운 회색 카드
        if theme:
            surface = hex256(blend(theme["bg"], theme["text"], 0.10))
            fg = {k: hex256(theme[k]) for k in ("text", "muted", "blue", "cyan", "magenta", "green", "yellow", "red", "orange")}
        else:
            surface, fg = 236, {"text": 255, "muted": 246, "blue": 111, "cyan": 117, "magenta": 183, "green": 114,
                                "yellow": 222, "red": 210, "orange": 216}
        for i, name in enumerate(("text", "muted", "blue", "cyan", "magenta", "green", "yellow", "red", "orange")):
            curses.init_pair(40 + i, fg[name], surface)
    if _screen is not None:
        _screen.bkgd(" ", curses.color_pair(31) if theme else 0)


def wrap_lines(text: str, pos: int, w: int) -> tuple[list[tuple[str, bool]], tuple[int, int]]:
    """입력 글을 w 칸 폭의 화면 줄로 접음 (띄어쓰기 기준, 공백이 없으면 글자 단위). 한글은 두 칸.
    반환: [(화면 줄, 첫 줄(제목)의 일부인지)], 커서의 (화면 줄, 칸)."""
    vis, cur, start = [], (0, 0), 0
    for n, logical in enumerate(text.split("\n")):
        segs, i = [], 0
        while True:
            j, used = i, 0
            while j < len(logical) and used + width(logical[j]) <= w:
                used += width(logical[j])
                j += 1
            if j >= len(logical):
                segs.append((i, len(logical)))
                break
            k = logical.rfind(" ", i, j)
            j = k + 1 if k > i else max(j, i + 1)
            segs.append((i, j))
            i = j
        for a, b in segs:
            end_here = (a, b) == segs[-1]
            if start + a <= pos < start + b or (end_here and pos == start + b):
                cur = (len(vis), width(logical[a:pos - start]))
            vis.append((logical[a:b], n == 0))
        start += len(logical) + 1
    return vis, cur


def blend(a: str, b: str, ratio: float) -> str:
    """#rrggbb 두 색을 ratio 만큼 섞음 (0 = a, 1 = b)."""
    ca, cb = ([int(c[i:i + 2], 16) for i in (1, 3, 5)] for c in (a, b))
    return "#" + "".join(f"{round(x + (y - x) * ratio):02x}" for x, y in zip(ca, cb))


SURFACE_HUES = ("text", "muted", "blue", "cyan", "magenta", "green", "yellow", "red", "orange")


def surface_attr(role: str | None = None, bold: bool = False) -> int:
    """떠 있는 상자 안 글자: 상자 바탕 + 역할 색. 256색이 안 되면 바탕 없이 역할 색만."""
    hue = (role_hue(role) if role else None) or "text"
    if not _rich:
        return (role_attr(role) if role else curses.A_NORMAL) | (curses.A_BOLD if bold else 0)
    return curses.color_pair(40 + SURFACE_HUES.index(hue if hue in SURFACE_HUES else "text")) | \
        (curses.A_BOLD if bold else 0)


def role_hue(role: str) -> str | None:
    table = ROLE_VIVID if PALETTES[_palette]["roles"] == "vivid" else ROLE_THEMED
    return table.get(role) or table.get(role.split(":")[0])


def role_attr(role: str) -> int:
    if role == "strong":  # 문서의 **굵게**
        return curses.A_BOLD
    color = role_hue(role)
    if not color:
        return curses.A_NORMAL
    if not _colors_on:
        return curses.A_DIM if color == "muted" else curses.A_NORMAL
    attr = curses.color_pair(PALETTE[color])
    if role in ("brand", "key", "accent"):
        attr |= curses.A_BOLD
    return attr


def chip_attr(role: str) -> int:
    color = role_hue(role) or "muted"
    if _rich:
        return curses.color_pair(10 + PALETTE[color]) | curses.A_BOLD
    return (curses.color_pair(PALETTE[color]) if _colors_on else 0) | curses.A_REVERSE | curses.A_BOLD


def sel_attr() -> int:
    return (curses.color_pair(30) | curses.A_BOLD) if _rich else (curses.A_REVERSE | curses.A_BOLD)


# 왼쪽 탭 아이콘 (세션·작업·이벤트·메시지·설정)
TAB_ICONS = ("◉", "▤", "◷", "✉", "✎", "⚙")

# 귀여운 요소: 헤더 오른쪽의 돌멩이 마스코트. 상태에 따라 표정이 바뀌고 가끔 눈을 깜빡임
MASCOT = {"idle": "( •ᴗ• )", "blink": "( -ᴗ- )", "mail": "( °ᴗ°)✉", "happy": "( ˘ᴗ˘ )♪",
          "sync": ("( •ᴗ•  )", "(  •ᴗ• )")}


def mascot(now: float, syncing: bool, pending: int, happy_until: float) -> str:
    if syncing:
        return MASCOT["sync"][int(now * 3) % 2]
    if now < happy_until:
        return MASCOT["happy"]
    if pending:
        return MASCOT["mail"]
    return MASCOT["blink"] if now % 5 < 0.3 else MASCOT["idle"]


def is_badge(role: str) -> bool:
    return role.split(":")[0] in BADGE_ROLES


@dataclass
class Item:
    text: str
    kind: str | None = None  # session | goal | unit | message | setting | pr | compose | None(선택 불가)
    ref: str | None = None
    bold: bool = False
    cells: list[tuple[str, str]] | None = None  # (글자, 역할) 열 목록. 스타일마다 색·정렬을 다르게 그림
    sub: str | None = None  # 바로 아래 '└ ' 줄로 붙는 이어지는 말 (할 일의 회신·다음 단계)
    sep: str = " "  # cells 사이에 넣는 글자 (문서 본문은 조각을 붙여 그려서 "")
    ask: str | None = None  # 지금 확인창이 묻는 것. 화면에서만 sub 대신 그림 (--once 출력에는 안 넣음, remote_ask 는 query 로도 막혀 있음)
    brief: str | None = None  # 좁은 세션 목록에서 제목 칸에 쓰는 글 (목표 이름은 위 줄에 있어서 뺌)
    group: tuple[str, str] | None = None  # 좁은 할 일 목록에서 묶음 위에 그리는 (이름, 역할)


def cell_item(cells: list[tuple[str, str]], kind=None, ref=None, bold=False) -> Item:
    return Item("  ".join(c for c, _ in cells if c), kind, ref, bold, cells)


@dataclass
class Section:
    title: str
    items: list[Item] = field(default_factory=list)
    selectable: bool = True
    tab: str = ""  # 왼쪽 탭에 표시할 짧은 이름
    headers: list[str] | None = None  # 표 스타일의 열 머리글
    priority_columns: bool = False  # 상태와 본문을 우선하고 보조 열은 공간이 남을 때 표시
    meta: dict = field(default_factory=dict)  # 요약 구역의 숫자들 (상단 배너용)


def width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def fit(text: str, cols: int) -> str:
    """표시 폭 기준으로 자름. 한글·전각 문자는 2칸."""
    out, used = [], 0
    for c in text:
        w = 2 if unicodedata.east_asian_width(c) in "WF" else 1
        if used + w > cols:
            break
        out.append(c)
        used += w
    return "".join(out)


def pad(text: str, cols: int) -> str:
    text = fit(text, cols)
    return text + " " * (cols - width(text))


def _live_sessions(sessions) -> dict[str, dict]:
    live: dict[str, dict] = {}
    for path, by_sid in sessions.items():
        for sid, s in by_sid.items():
            if s["live"]:
                entry = live.setdefault(sid, {**s, "paths": [], "looked": 0})
                entry["seen"] = max(entry["seen"], s["seen"])
                # 실제로 작업한 worktree 만 보여 줌. 읽기만 한 곳은 개수로만
                if s["worked"]:
                    entry["paths"].append(path)
                else:
                    entry["looked"] += 1
    return live


TIER_ORDER = (classify.ACTIVE, classify.ASK, classify.AUTO, classify.PROTECT)


def settings_section(conn, page: str | None = None) -> Section:
    """설정 탭. page="prod" 면 운영 브랜치 설정 하위 화면 (레포별)."""
    headers = [t("항목"), t("값"), t("설명")]
    if page == "config":
        items = [cell_item([(t("‹ 설정으로"), "accent"), ("", ""), (t("Enter·← 로 돌아가기"), "muted")], "setting", "page:")]
        for gid, name, keys in top_config.groups():
            editable = sum(1 for key in keys if key in top_config.SETTINGS)
            items.append(cell_item([(name, "accent"), (t("{n}개 · 고칠 수 있음 {m}", n=len(keys), m=editable), "badge"),
                                    (", ".join(keys[:4]) + (" …" if len(keys) > 4 else ""), "muted")],
                                   "setting", f"page:config:{gid}"))
        return Section(t("설정 › Stoner 설정"), items, tab=t("설정"), headers=headers)
    if page and page.startswith("config:"):
        gid = page.split(":", 1)[1]
        name, keys = next(((n, k) for g, n, k in top_config.groups() if g == gid), ("?", []))
        items = [cell_item([(t("‹ Stoner 설정으로"), "accent"), ("", ""), (t("Enter·← 로 돌아가기"), "muted")],
                           "setting", "page:config")]
        for key in keys:
            value, editable = top_config.shown(conn, key)
            if editable:
                raw, current = top_config.current(conn, key)
                note = top_config.approval_note(conn, key, current, raw)
                ref = f"config:{key}"
            else:
                note, ref = top_config.read_only_note(key), f"config_ro:{key}"
            items.append(cell_item([("   " + key, "accent" if editable else "muted"), (value, "badge"),
                                    (top_config.describe(key) + (f" · {note}" if note else ""), "muted")], "setting", ref))
        return Section(t("설정 › Stoner 설정 › {name}", name=name), items, tab=t("설정"), headers=headers)
    rules, fixed = prod.rules(conn), prod.confirmed(conn)
    repos = sorted(prod.repo_paths(conn))
    if page == "prod":
        items = [cell_item([(t("‹ 설정으로"), "accent"), ("", ""), (t("Enter·← 로 돌아가기"), "muted")], "setting", "page:")]
        for repo in repos:
            rule = rules.get(repo, prod.NONE)
            items.append(cell_item([(repo, "accent"),
                                    (prod.label(rule) + ("" if repo in fixed else t(" (추정)")), "badge"),
                                    (t("Enter 로 편집 → ←→ 로 고르기 · i 브랜치 이름 입력 · Esc 로 끝"), "muted")],
                                   "setting", f"prod:{repo}"))
        items.append(cell_item([(t("다시 탐지"), "accent"), (t("실행"), "badge"),
                                (t("Enter: 정하지 않은 레포를 지금 PR·브랜치로 다시 추정 (새 레포는 sync 때 추가)"), "muted")],
                               "setting", "prod_redetect"))
        return Section(t("설정 › 운영 브랜치"), items, tab=t("설정"), headers=headers)
    if page == "peer":
        return _peer_settings(conn, headers)
    if page == "tools":
        return _tools_settings(conn, headers)
    lang = i18n.lang()
    style = store.get_setting(conn, "tui_style", "badge")
    palette = store.get_setting(conn, "palette", "terminal")
    palette = palette if palette in PALETTES else "terminal"
    items = [
        cell_item([(t("언어"), "accent"), (t(LANG_LABELS[lang]), "badge"),
                   (t("top·report·알림 글의 언어") + " · " + t("Enter 로 편집 → ←→ 로 바꾸기 · Esc 로 끝"), "muted")],
                  "setting", "lang"),
        cell_item([(t("TUI 스타일"), "accent"), (t(STYLE_LABELS[style]), "badge"),
                   (t("목록 모양 (배지·패널·표)") + " · " +t("Enter 로 편집 → ←→ 로 바꾸기 · Esc 로 끝"), "muted")],
                  "setting", "style"),
        cell_item([(t("색상 팔레트"), "accent"), (t(PALETTES[palette]["label"]), "badge"),
                   (t("터미널 화면 색 (report 색은 Stoner 설정 › 리포트)") + " · "
                    + t("Enter 로 편집 → ←→ 로 바꾸기 · Esc 로 끝 · 어디서든 p"), "muted")], "setting", "palette"),
    ]
    # 레포별 운영 기준 (clean·top·report 가 같이 씀). 하위 화면에서 레포마다 고침
    guessed = sum(1 for repo in repos if repo not in fixed)
    items.append(cell_item([(t("운영 브랜치 설정"), "accent"),
                            (t("레포 {n}개", n=len(repos)) + (t(" · 추정 {n}", n=guessed) if guessed else ""), "badge"),
                            (t("Enter 로 열기 · 운영 PR(최종 반영)으로 볼 기준"), "muted")], "setting", "page:prod"))
    from stoner import ingress  # 권한 생략 폴더: 여기서는 보기만 (바꾸기는 터미널 숫자 승인이 필요한 stoner config set)
    raw = store.get_setting(conn, ingress.WORKER_BYPASS, "")
    try:
        shown, note = ", ".join(ingress.parse_bypass_dirs(raw)), t(" (승인 안 됨 → 쓰지 않음)")
    except ValueError:  # 형식이 틀린 값은 ingress.bypass_dirs 가 빈 목록으로 다룸
        shown, note = raw.strip(), t(" (형식 오류 → 쓰지 않음)")
    approved = bool(shown) and note != t(" (형식 오류 → 쓰지 않음)") \
        and store.command_approved_view(conn, ingress.WORKER_BYPASS, raw)
    items.append(cell_item([(t("작업 세션 권한 생략 폴더"), "accent"),
                            ((shown + ("" if approved else note)) if shown else t("없음"), "badge"),
                            (t("바꾸기: stoner config set {key} '[\"~/폴더\"]' (터미널 승인) · 이 폴더에서 띄운 작업 세션은 확인창 없이 실행",
                               key=ingress.WORKER_BYPASS), "muted")], "setting", "page:"))
    relay = store.get_setting(conn, "slack_mode", "") == "relay" or store.get_setting(conn, "relay_link", "") == "on"
    items.append(cell_item([(t("사람 간 메시지"), "accent"),
                            (peer.label(peer.cached(conn)) if relay else peer.t("relay 모드에서만"), "badge"),
                            (t("Enter 로 열기 · 다른 사람이 stoner 로 보내는 메시지를 누구에게 받을지"), "muted")],
                           "setting", "page:peer" if relay else "page:"))
    items.append(cell_item([(t("Stoner 설정"), "accent"), ("", ""),
                            (t("stoner config 전체를 주제별로 (리포트·작업 세션·탭 정리·dispatcher 등)") + " · " + t("Enter 열기"),
                             "muted")], "setting", "page:config"))
    items.append(cell_item([(t("도구"), "accent"), ("", ""),
                            (t("listen 다시 시작·doctor 점검·AI 진단") + " · " + t("Enter 열기"), "muted")],
                           "setting", "page:tools"))
    return Section(t("설정"), items, tab=t("설정"), headers=headers)


def _tools_settings(conn, headers) -> Section:
    """설정 › 도구. doctor·AI 진단은 뒤에서 돌고, 끝나면 결과 줄이 생김 (Enter 로 보기)."""
    def state(name):
        return t("실행 중…") if name in top_tools.RUNNING else t("결과 있음") if name in top_tools.RESULTS else t("실행")

    setting = store.get_setting(conn, top_tools.COMMAND, "")
    try:
        resolved = top_tools.command(conn, read_only=True)
    except PermissionError:
        command = t("설정한 명령 · 승인 필요: stoner config approve {key}", key=top_tools.COMMAND)
    else:
        if not resolved:
            command = t("AI 진단을 쓰려면 dispatcher 엔진의 CLI 를 설치하거나 doctor_command 를 설정하세요")
        elif setting.strip():
            command = t("설정한 명령 (승인됨)")
        else:
            command = t("기본: {command}", command=resolved)
    items = [
        cell_item([(t("‹ 설정으로"), "accent"), ("", ""), (t("Enter·← 로 돌아가기"), "muted")], "setting", "page:"),
        cell_item([(t("listen 다시 시작"), "accent"), (t("실행"), "badge"),
                   (t("Enter: 채널 수신(stoner listen)을 끄고 바로 다시 띄움 (launchd)"), "muted")], "setting", "tool:listen"),
        cell_item([(t("doctor 점검"), "accent"), (state("doctor"), "badge"),
                   (t("Enter: stoner doctor 실행 (설치·연동 점검)"), "muted")], "setting", "tool:doctor"),
        cell_item([(t("AI 진단"), "accent"), (state("ai"), "badge"),
                   (t("Enter: doctor 결과·listen·watchdog 로그를 AI 에게 보내 원인과 고칠 방법을 받음") + " · " + command,
                    "muted")], "setting", "tool:ai"),
    ]
    for name, label in (("doctor", t("doctor 결과 보기")), ("ai", t("AI 진단 결과 보기"))):
        if name in top_tools.RESULTS:
            items.append(cell_item([(label, "accent"), ("", ""), (t("Enter 열기"), "muted")], "tool", name))
    items.append(cell_item([(t("AI 진단 명령 바꾸기"), "accent"), ("", ""),
                            (t("Stoner 설정 › doctor 진단 (doctor_command)"), "muted")], "setting", "page:config:doctor"))
    return Section(t("설정 › 도구"), items, tab=t("설정"), headers=headers)


def _peer_settings(conn, headers) -> Section:
    """설정 › 사람 간 메시지. 값은 relay 에서 읽어 둔 사본 (열 때·고칠 때 갱신)."""
    policy = peer.cached(conn) or {"mode": "blacklist", "allow": [], "deny": []}
    mode = policy.get("mode") or "blacklist"
    items = [
        cell_item([(t("‹ 설정으로"), "accent"), ("", ""), (t("Enter·← 로 돌아가기"), "muted")], "setting", "page:"),
        cell_item([(t("받기 정책"), "accent"), (f"{mode} · {peer.label(policy)}", "badge"),
                   (t("Enter 로 편집 → ←→ 로 blacklist·whitelist · Esc 로 끝"), "muted")], "setting", "peer_mode"),
    ]
    for which, name, desc in (("deny", "blacklist", t("blacklist: 목록에 없는 사람 모두 받음 (비면 전체 허용)")),
                              ("allow", "whitelist", t("whitelist: 목록에 있는 사람만 받음"))):
        active = (which == "allow") == (mode == "whitelist")
        items.append(cell_item([(name + (" ●" if active else ""), "accent"),
                                (", ".join(peer.names(policy.get(which) or [])) or "-", "badge"),
                                (desc + " · " + t("Enter 로 입력 · 이름이나 Slack ID, 쉼표로 여럿"), "muted")],
                               "setting", f"peer_list:{which}"))
    return Section(t("설정 › 사람 간 메시지"), items, tab=t("설정"), headers=headers)


TASK_FILTERS = (None, *tasks.VIEW_STATES, "backlog", "done")  # f 로 도는 순서 (None = 전체)
TASK_ROLE = {"waiting-user": "warn", tasks.OWNER_ENDED: "warn", tasks.IDLE: "warn", "working": "ok", "review": "badge",
             "waiting-session": "muted", "backlog": "muted", "done": "muted"}


def waiting_for(conn, sid: str, now: float) -> str:
    """열린 확인창이 묻는 것 한 줄 (도구 · 명령이나 질문). 그 창의 기록을 찾지 못하면 빈 글.
    세션에는 답이 끝난 옛 질문이나 앞 창의 기록도 남아 있어 지금 대기의 도구 ID, 없으면 대기 시작 시각으로 고름."""
    from stoner import remote, top_web_data
    wait = conn.execute("SELECT since, reason, tool_use_id FROM session_wait WHERE session_id = ? AND cleared_at IS NULL",
                        (sid,)).fetchone()
    if wait and wait[1] == lanes.REPLY_REASON:
        return _asking_reply(conn, sid)[1]
    if not wait and (asked := tasks.question_since(conn, sid, now)) is not None:  # 채널에 올린 질문
        row = conn.execute("SELECT summary FROM remote_ask WHERE session_id = ? AND kind = 'question' AND created_at = ?", (sid, asked)).fetchone()
        return " ".join(top_web_data._text(row[0]).split())
    if not wait or wait[1] not in ("permission", "question"):
        return ""
    since, reason, key = wait
    rows = remote._rows(conn, "session_id = ? AND kind = ? AND state <> 'reissued' AND answered_at IS NULL "
                        "AND (wait_key = ? OR (created_at >= ? AND (wait_key IS NULL OR ? IS NULL))) "
                        "ORDER BY wait_key IS ? DESC, created_at DESC, rowid DESC LIMIT 1",
                        (sid, "permission" if reason == "permission" else "choice", key, since - remote.STALE_SLACK, key, key))
    if not rows:
        return ""
    row = rows[0]
    ask = top_web_data._ask_fields(row["kind"], row["tool_name"], row["summary"], row["options"], row["danger"], row["command"])
    if ask.get("secret"):  # 삭제와 비밀값이 섞인 명령도. 가림 규칙이 못 잡는 모양이 있어 명령은 그 탭에서만 봄
        ask["summary"] = t("그 세션 탭에서 확인")
    said = " · ".join(" ".join(part.split()) for part in (ask["tool"], ask["summary"]) if part.strip())
    return t("⚠ 위험 확인 ({name})", name=ask["danger"]) + " · " + said if row["danger"] else said


def _asking_reply(conn, sid: str) -> tuple[str | None, str]:
    """회신으로 물은 대기: (회신 ID, 묻는 말 한 줄). 그 세션이 보낸 회신일 때만. 묻는 말을 못 찾으면 빈 글."""
    from stoner import top_web_data
    row = conn.execute("SELECT m.id, m.body FROM session_wait w JOIN message m ON m.id = w.reply_id WHERE w.session_id = ? "
                       "AND w.cleared_at IS NULL AND w.reason = ? AND m.kind = 'reply' AND m.sender = w.session_id",
                       (sid, lanes.REPLY_REASON)).fetchone()
    if not row:
        return None, ""
    text = top_web_data._question_text(row[1])
    return row[0], top_web_data.asked_line(text, top_web_data._decisions(text))


def _asked_about(conn, task) -> bool:
    """맡은 세션의 회신 질문이 이 할 일에 대한 것인지. 한 세션이 여러 일을 맡으면 다른 일의 질문일 수 있음."""
    return conn.execute("SELECT 1 FROM session_wait w JOIN message m ON m.id = w.reply_id WHERE w.session_id = ? "
                        "AND w.cleared_at IS NULL AND m.reply_to = ?", (task.owner, task.handoff_id)).fetchone() is not None


def wait_label(row, now: float) -> str:
    return _wait_label(row.wait_reason, row.wait_since, now)


def _wait_label(reason: str, since: float | None, now: float) -> str:
    return tasks.t("{reason} 대기 {when}", reason=tasks.t(tasks.WAIT_LABEL.get(reason, reason)),
                   when=tasks._dur(now - (since or now)))


def wait_lines(conn, sid: str, now: float) -> tuple[str, str | None] | None:
    """세션 목록 아랫줄: (대기 이유, 화면에서만 보이는 이유 · 묻는 내용). 기다리지 않으면 None."""
    wait = conn.execute("SELECT reason, since FROM session_wait WHERE session_id = ? AND cleared_at IS NULL", (sid,)).fetchone()
    if not wait or waittab.answered(conn, sid):
        return None
    label, asked = _wait_label(*wait, now), waiting_for(conn, sid, now)
    return label, f"{label} · {asked}" if asked else None


def wait_detail(conn, sid: str, label: str, reason: str, now: float, cols: int) -> list:
    """상세 화면의 대기 구역: 이유와 묻는 내용 전체. 기록이 없으면 그 탭을 보라고 안내."""
    lines = ["", heading(label)]
    if reason in ("permission", "question"):
        asked = waiting_for(conn, sid, now) or t("그 세션 탭에서 확인")
        lines += [x for raw in asked.splitlines() for x in (memo.wrap("  " + raw, cols, "    ") if cols else ["  " + raw])]
    elif reason == lanes.REPLY_REASON:
        reply_id, asked = _asking_reply(conn, sid)
        if asked:
            lines += memo.wrap("  " + asked, cols, "    ") if cols else ["  " + asked]
        if reply_id:
            lines.append(Item("  " + t("회신 #{ref} 전문  (Enter 로 열기)", ref=reply_id), "message", reply_id))
    return lines


def task_tags(conn, now: float) -> list[str]:
    """할 일 탭 t 로 도는 태그: 지금 보드 줄에 붙은 태그"""
    open_rows, done_rows = tasks.board(conn, now, include_reply=False, recent=None)
    return sorted({n for r in open_rows + done_rows for n in r.tags})


def task_section(conn, now: float, state_filter: str | None = None, tag_filter: str | None = None) -> Section:
    """요청 할 일표 (tasks.board). 상태별로 묶고, 묶음 첫 줄에만 상태 이름을 보여 줌 (모든 줄이 선택 가능하게)."""
    open_rows, done_rows, states, totals = tasks.workspace(conn, now, tag_filter, done_replies=state_filter in (None, "done"))
    _, leads = goals.role_summary(conn)
    if state_filter in (tasks.OWNER_ENDED, "waiting-session"):  # more specific than a board column
        groups = [(state_filter, [r for r in open_rows if r.shown_state == state_filter])]
    else:
        groups = [(s, [r for r in open_rows if states[r.task.id] == s]) for s in tasks.BOARD_STATES] + [("done", done_rows)]
    items = []
    for state, rows in groups:
        if state_filter and state != state_filter:
            continue
        label = tasks.t("최근 완료") if state == "done" else tasks.t(tasks.LABELS[state])
        for i, r in enumerate(rows):
            task = r.task
            if r.wait_reason:
                flag = wait_label(r, now)
            elif r.owner_ended:
                flag = tasks.t("⚠ 세션 끝남")
            elif r.shown_state == "waiting-session":
                flag = tasks.t(tasks.LABELS[r.shown_state])
            elif said := tasks.answer_label(r, now):
                flag = said
            else:
                flag = tasks.quiet_label(r, now)
            nxt = tasks.t("다음: {text}", text=task.next_step) if task.next_step else \
                tasks.t("회신: {text}", text=task.note) if task.note else ""
            done = state == "done"
            owner = r.owner_title or (task.owner or "-")[:8]
            if not done and not r.owner_ended and task.owner in leads:
                owner = f"◆ #{leads[task.owner]} · {owner}"
            item = cell_item([
                (f"{label} {len(rows)}" if i == 0 else "", TASK_ROLE[state]),
                (f"{tasks.DONE_MARK[task.state]} #{task.id}" if done else f"#{task.id}", "id"),
                (task.title + (f"  {tasks._tag_label(r)}" if r.tags else ""), ""),
                (fit(owner, 24), "muted"),
                (tasks.completion_label(r, now) if done else report.ago(r.active_at or task.updated_at, now), "time"),
                (flag, "" if not flag else "warn" if r.wait_reason or flag.startswith("⚠") else "ok"),
            ], "task", str(task.id), bold=state == "waiting-user")
            item.sub = nxt.replace("\n", " ") or None  # 회신·다음 단계는 그 할 일 바로 아래 '└' 줄로
            if r.wait_reason in ("permission", "question") or (
                    r.wait_reason == lanes.REPLY_REASON and _asked_about(conn, task)):  # 지금 답할 내용이 지난 회신보다 먼저
                item.ask = waiting_for(conn, task.owner, now) or None
            item.group = (f"{label} {len(rows)}", TASK_ROLE[state])
            items.append(item)
    if not items:
        items = [Item(text) for text in t(
            "이 태그의 이 상태 할 일 없음 — t 로 태그, f 로 상태 바꾸기" if tag_filter and state_filter else
            "이 태그의 열린 할 일 없음 — t 로 태그 바꾸기" if tag_filter else
            "이 상태 할 일 없음 — f 로 거르기 바꾸기" if state_filter else
            "열린 할 일 없음\ndispatcher 나 세션에 일을 맡기면 여기에 보임").split("\n")]
    from stoner import news
    if not tag_filter and not state_filter and news.enabled(conn):
        rows = news.inbox(conn)
        ko = i18n.lang() == "ko"
        labels = {"urgent": "긴급", "work": "업무", "ignore": "무시", "pending": "요약 전", "failed": "요약 못 함"}
        counts = news.counts(conn)
        total, ignored = sum(counts.values()), counts.get("ignore", 0)
        title = f"소식함 전체 {total} · 무시 {ignored}" if ko else f"News · Total {total} · Ignored {ignored}"
        if total > len(rows):
            title += f" · 최근 {len(rows)}건" if ko else f" · Latest {len(rows)}"
        items.append(Item(title, bold=True))
        for row in rows:
            label = labels[row["category"]] if ko else row["category"]
            items.append(Item(f"{label} · {row['url']}", sub=row["summary"]))
    shown = tasks.t("최근 완료") if state_filter == "done" else tasks.t(tasks.LABELS.get(state_filter, ""))
    return Section(t("요청 할 일 {n}", n=len(open_rows)) + (t(" · 거름: {state}", state=shown) if state_filter else "")
                   + (f" · #{tag_filter}" if tag_filter else ""),
                   items, tab=t("할 일 {n}", n=len(open_rows)),
                   headers=[t("상태"), t("번호"), t("제목"), t("맡은 세션"), t("마지막"), t("표시")],
                   meta={"board": True, "sub_col": 2, "open": totals["open"], "waiting": totals["waiting-user"], "idle": totals[tasks.IDLE]})


def _group_sessions(groups, rows):
    """Keep one actionable row per session. A shared worker sits under its earliest due goal."""
    items = []
    for group in groups:
        name, owner = group["name"], group["owner"]
        if owner and owner in rows:
            item = rows.pop(owner)
        else:
            status = t("목표 담당 미배정") if group["status"] == "unassigned" else t("목표 담당 미접속") if not owner else owner[:8]
            item = Item("◇ " + t("목표 #{name}", name=name) + " · " + status, "goal", name, bold=True)
        progress = t("핵심 결과 {done}/{total} · 기한 {due}", done=group["done"], total=group["total"], due=group["due"])
        progress += " · " + goals.task_counts(group, compact=True)
        said, item.sub = item.sub, f"{item.sub} · {progress}" if item.sub else progress
        if item.ask:  # 이유 · 진행 · 묻는 내용. 긴 명령이 진행과 기한을 밀어내지 않게
            item.ask = item.sub + item.ask.removeprefix(said)
        items.append(item)
        for sid in group["workers"]:
            if sid in rows:
                items.append(rows.pop(sid))
    return items + list(rows.values())


def _session_seen(seen, prompt, turn_end):
    """쉬고 있을 때는 주기적으로 갱신되는 생존 시각과 실제 마지막 활동을 구분한다."""
    return turn_end if turn_end is not None and (prompt is None or prompt <= turn_end) else seen


def session_work_sections(conn, now: float, root: str, session_limit: int | None, work_limit: int, *,
                          read_only: bool = False, processes=None, settle_since: float | None = None):
    """Session and work lists shared by the terminal and browser."""
    root = root.rstrip("/") + "/"
    procs = agents.live_sessions() if processes is None else processes
    units, wts, prs, sessions = report._load(conn, procs, live_only=True)
    categories = dict(conn.execute("SELECT id, jira_category FROM work_unit"))
    live = _live_sessions(sessions)
    # worktree 기록이 없는 세션(git 저장소 밖에서 뜬 dispatcher 등)도 살아 있으면 보여 줌
    for sid, s in report.pathless_live(conn, procs).items():
        live.setdefault(sid, {**s, "paths": [], "looked": 0})
    names = {}
    for sid, title, prompt, turn_end in conn.execute(
            "SELECT session_id, title, last_prompt_at, turn_ended_at FROM agent_session WHERE ended_at IS NULL"):
        names[sid] = title
        if sid in live:
            live[sid]["seen"] = _session_seen(live[sid]["seen"], prompt, turn_end)
    roles = dict(conn.execute("SELECT session_id, role FROM session_role WHERE role NOT GLOB 'goal:*'"))
    unit_tags = tags.read_by_unit(conn, wts) if read_only else tags.by_unit(conn, settle_since, wts)
    path_unit = {w["path"]: u for u, ws in wts.items() for w in ws if not w["is_base"]}

    groups = goals.session_groups(conn, live, now)
    leads = {}
    for group in groups:
        owner = group["owner"]
        if owner:
            leads.setdefault(owner, len(leads))
        for sid in ([owner] if owner else []) + group["workers"]:
            live[sid].setdefault("goals", []).append(group["name"])
    rows = {}
    order = sorted(live, key=lambda sid: (leads.get(sid, len(leads)), -live[sid]["seen"], sid))
    for sid in order[:session_limit]:
        s = live[sid]
        touched = ", ".join(sorted({p.removeprefix(root) for p in s["paths"]})) or "-"
        if s["looked"]:
            touched += "  " + t("(참고 {n}곳)", n=s["looked"])
        mine = tags.label(sorted({n for p in s["paths"] for n in unit_tags.get(path_unit.get(p), [])}))
        prefix = f"[{roles[sid]}] " if sid in roles else ""
        if s.get("goals"):
            label = ("◆ " + t("목표 담당")) if sid in leads else ("↳ " + t("작업자"))
            prefix = label + " " + tags.label(s["goals"]) + " · "
        name = (names.get(sid) or "-") + (f" {mine}" if mine else "")
        s["display_title"] = prefix + name
        rows[sid] = cell_item([
            (sid[:8], "id"), (s["agent"], f"agent:{s['agent']}"),
            (fit(s["display_title"], 56 if s.get("goals") else 36), "accent" if sid in leads else ""),
            (s["version"] or "?", "muted"),
            (s["env"] or "-", "muted"), (report.ago(s["seen"], now), "time"), (touched, ""),
        ], "session", sid, bold=sid in leads)
        name = name if names.get(sid) else sid[:8] + name.removeprefix("-")  # ID 열이 없는 폭에서도 알아볼 수 있게
        if sid in leads:
            rows[sid].brief = f"◆ {tags.label(s['goals'])} · {name}"
        elif s.get("goals"):  # 첫 목표 아래에 놓임. 다른 목표만 덧붙임
            rows[sid].brief = "↳ " + (f"{tags.label(s['goals'][1:])} · " if s["goals"][1:] else "") + name
        else:
            rows[sid].brief = prefix + name
        if not read_only and (waits := wait_lines(conn, sid, now)):
            rows[sid].sub, rows[sid].ask = waits
    session_items = _group_sessions(groups, rows)

    def last_of(u):
        return max((w["last"] or 0 for w in wts[u]), default=0)

    def has_live(u):
        """참고로만 본 세션·끝난 티켓은 ● 로 안 셈 (report.working_live 와 같은 기준)."""
        return not report.is_closed(units[u]) and report.working_live(report._unit_sessions(wts[u], sessions))

    def touched_live(u):
        return any(sid in live for w in wts[u] for sid in sessions.get(w["path"], {}))

    # 작업 단위: 활성 세션이 있거나 7일 내 활동, 기준 checkout 제외. 끝난 티켓은 맨 뒤로
    active = [u for u in units if wts[u] and not all(w["is_base"] for w in wts[u])
              and (touched_live(u) or last_of(u) >= now - 7 * 86400)]
    work_items = []
    for u in sorted(active, key=lambda u: (report.is_closed(units[u]), not has_live(u), -last_of(u)))[:work_limit]:
        unit = units[u]
        tiers = defaultdict(int)
        for w in wts[u]:
            tiers[w["tier"]] += 1
        top_tier = min(tiers, key=lambda x: TIER_ORDER.index(x) if x in TIER_ORDER else 9)
        tier_text = " ".join(f"{i18n.tr(x)}{n}" for x, n in tiers.items())
        title = unit["title"] or unit["id"].removeprefix("untracked:").removeprefix(root)
        live_mark = has_live(u)
        work_items.append(cell_item([
            ("●" if live_mark else " ", "live"), (unit["ticket_key"] or t("(티켓없음)"), "accent"),
            (unit["jira_status"] or "-", f"jira:{categories.get(u) or ''}"), (report.ago(last_of(u), now), "time"),
            (f"wt{len(wts[u])}", "muted"), (tier_text, f"tier:{top_tier}"),
            (title + (f"  {tags.label(unit_tags[u])}" if unit_tags.get(u) else ""), ""),
            (" ".join(prs[u][-4:]) or "-", "muted"),
        ], "unit", u, bold=live_mark))

    goal_count = " · " + t("목표 {n}", n=len(groups)) if groups else ""
    session_section = Section(t("살아 있는 세션 {n}", n=len(live)) + goal_count, session_items or [
        Item(text) for text in t("켜진 세션 없음\n새 탭에서 claude 나 codex 를 켜면 보임\n켰는데 안 보이면 stoner doctor 로 설치 확인").split("\n")], tab=t("세션 {n}", n=len(live)),
                              headers=[t("ID"), t("에이전트"), t("제목"), t("버전"), t("환경"), t("마지막"), t("worktree")],
                              meta={"sessions": True, "goals": groups})
    work_section = Section(t("작업 (● 활성 세션) {n}", n=len(active)), work_items or [
        Item(text) for text in t("최근 7일 동안 따로 만든 worktree 에서 한 작업 없음\n세션이 worktree 에서 일하면 여기에 보임").split("\n")], tab=t("작업 {n}", n=len(active)),
                           headers=["", t("티켓"), t("상태"), t("마지막"), "wt", t("정리"), t("제목"), "PR"], meta={"work": True})
    return session_section, work_section, live, active, units, wts


def frame(conn, now: float, root: str, limits: dict[str, int] | None = None,
          settings_page: str | None = None, task_filter: str | None = None,
          task_tag: str | None = None, event_filter: str | None = "all",
          memo_filter: str = "open", memo_query: str = "", msg_audience: str = "all",
          memo_audience: str = "all", settle_since: float | None = None) -> list[Section]:
    """목록 화면 구역들. curses 와 --once 출력이 공유. settle_since: 작업 태그를 이 뒤에 작업한 세션 것만 정리 (tags.settle)."""
    limits = {"세션": None, "작업": 40, "이벤트": 30, "메시지": 30, **(limits or {})}
    session_section, work_section, live, active, units, wts = session_work_sections(conn, now, root, limits["세션"], limits["작업"], settle_since=settle_since)

    events, messages, memos = feed_sections(conn, now, root, limits, event_filter, memo_filter, memo_query,
                                            msg_audience, memo_audience)

    tiers_all = defaultdict(int)
    for u in units:
        if wts[u] and not all(w["is_base"] for w in wts[u]):
            for w in wts[u]:
                tiers_all[w["tier"]] += 1
    agents = defaultdict(int)
    for s in live.values():
        agents[s["agent"]] += 1
    last_sync = conn.execute("SELECT MAX(last_seen_at) FROM worktree").fetchone()[0]
    pending = conn.execute(
        "SELECT COUNT(*) FROM message m WHERE COALESCE(expires_at, 1e18) > ? AND NOT EXISTS "
        "(SELECT 1 FROM delivery d WHERE d.message_id = m.id)", (now,)).fetchone()[0]
    summary = cell_item([
        ("stoner", "brand"),
        (t("세션 {n} ({agents})", n=len(live), agents=", ".join(f"{a} {n}" for a, n in agents.items()) or "-"), ""),
        (t("작업 {n}개", n=len(active)), ""),
        (t("정리 자동 {auto} / 확인 {ask}", auto=tiers_all[classify.AUTO], ask=tiers_all[classify.ASK]),
         "warn" if tiers_all[classify.ASK] else ""),
        (t("미전달 메시지 {n}", n=pending), "warn" if pending else ""),
        (t("마지막 sync {ago}", ago=report.ago(last_sync, now)), "muted"),
    ] + ([("🎁 " + update, "warn")] if (update := updates.notice(conn)) else []))
    board = task_section(conn, now, task_filter, task_tag)
    if not task_tag and task_filter in (None, "waiting-user"):
        from stoner import top_run
        board.items[:0] = top_run.items(conn, now)
    summary.cells.insert(1, (t("할 일 진행 {open} · 내 답 필요 {wait} · 멈춤 {idle}", open=board.meta["open"],
                               wait=board.meta["waiting"], idle=board.meta.get("idle", 0)),
                             "warn" if board.meta["waiting"] else ""))
    grants, grants_expired = live_grants(conn, now)
    summary.cells.insert(-1, (t("허락 {n} · 만료 {m}", n=grants, m=grants_expired), "warn" if grants_expired else ""))
    snap = usage.cached(now)
    usage_chips = usage.chips(snap, now)
    if policy_chip := model_policy.chip(conn, snap, now):
        usage_chips.append(policy_chip)
    summary.cells[-1:-1] = usage_chips
    summary.text = "  ".join(c for c, _ in summary.cells if c)
    return [
        Section("stoner", [summary], selectable=False, meta={
            "sessions": len(live), "agents": dict(agents), "work": len(active), "auto": tiers_all[classify.AUTO],
            "ask": tiers_all[classify.ASK], "pending": pending, "last_sync": last_sync, "now": now,
            "tasks": board.meta["open"], "waiting": board.meta["waiting"], "grants": grants,
            "grants_expired": grants_expired, "usage": usage_chips}),
        board,
        session_section,
        work_section,
        events,
        messages,
        memos,
        settings_section(conn, settings_page),
        docs_section(),
    ]


def docs_section() -> Section:
    """문서 탭: README·docs 를 지금 언어로 주제별로. Enter 로 본문."""
    items = []
    for _, topic, docs in top_docs.topics():
        items.append(cell_item([(f"▾ {topic}", "brand"), ("", ""), ("", "")]))  # 주제 머리줄 (고를 수 없음)
        items += [cell_item([("   " + title, "accent"), (str(Path(base).parent / found.name), "muted"),
                             (t("{n}줄", n=len(found.read_text(errors="replace").splitlines())), "badge")], "doc", base)
                  for base, title, found in docs]
    if not items:
        items = [cell_item([(t("문서 없음"), "muted"), ("", ""), ("", "")])]
    return Section(t("문서"), items, tab=t("문서"), headers=[t("문서"), t("파일"), t("길이")])


WORK_CHANGE_EVENTS = ("jira_status_changed", "pr_opened", "pr_merged", "pr_closed", "pr_state_changed",
                      "worktree_removed", "worktree_gc")
# 이벤트 대상자 (설계 8.2). 서로 겹치지 않는 넷: 사용자 > 에이전트 > 변경 > 시스템 순으로 먼저 맞는 쪽.
# 사용자: 채널에서 사용자가 승인·거부했거나(payload approved_by·decided_by) stoner listen 이 채널 쪽에서 남긴 것.
# Top 버튼으로 승인된 실행(approved_by = top:button)은 누가 눌렀는지 모르므로 사용자로 치지 않음.
# 에이전트: 세션이 등록한 실행 요청·작업 요청. 변경: Jira·PR·worktree. 시스템: 나머지 (sync 알림 등)
EVENT_CLASS_LABELS = {"user": ("사용자", "accent"), "agent": ("에이전트", "accent"), "change": ("변경", "accent"),
                      "system": ("시스템", "muted")}
REQUEST_EVENTS = ("user_run", "operation_request")
UNCONFIRMED = "top:button"
_EVENT_USER_SQL = (f"(COALESCE({lineage._json_key('approved_by')}, '') <> '{UNCONFIRMED}' AND (source = 'listen' "
                   f"OR {lineage._json_key('approved_by')} IS NOT NULL OR {lineage._json_key('decided_by')} IS NOT NULL))")


def _in(values) -> str:
    return "(" + ", ".join(f"'{v}'" for v in values) + ")"


def event_audience(kind: str, source: str, payload: str | None) -> str:
    p = lineage._payload(payload)
    if p.get("approved_by") != UNCONFIRMED and (source == "listen" or p.get("approved_by") is not None or p.get("decided_by") is not None):
        return "user"
    if kind in REQUEST_EVENTS:
        return "agent"
    return "change" if kind in WORK_CHANGE_EVENTS else "system"


def event_audience_sql(name: str | None) -> str:
    """event_audience 와 같은 판정의 WHERE 조건. 'all'·None 이면 전부."""
    user, agent, change = _EVENT_USER_SQL, f"kind IN {_in(REQUEST_EVENTS)}", f"kind IN {_in(WORK_CHANGE_EVENTS)}"
    return {"user": user,
            "agent": f"(NOT {user} AND {agent})",
            "change": f"(NOT {user} AND NOT {agent} AND {change})",
            "system": f"(NOT {user} AND NOT {agent} AND NOT {change})"}.get(name or "all", "1")


def feed_sections(conn, now: float, root: str, limits: dict[str, int] | None = None,
                  event_filter: str | None = "all", memo_filter: str = "open", memo_query: str = "",
                  msg_audience: str = "all", memo_audience: str = "all") -> tuple[Section, Section, Section]:
    """이벤트·메시지·메모 구역. 위 탭(대상)·거르기를 바꿀 때는 이것만 다시 읽음 (frame 전체는 ps·lsof 를 돌림)."""
    limits = {"이벤트": 30, "메시지": 30, "메모": 50, **(limits or {})}
    root = root.rstrip("/") + "/"
    msg_items = message_items(conn, now, limits["메시지"], msg_audience)
    messages = Section(t("메시지"), msg_items or [Item(text) for text in t(
        "메시지 없음\n나와 세션, 세션끼리 보낸 메시지가 보임" if msg_audience == "all" else "이 대상의 메시지 없음 — Tab 으로 바꾸기").split("\n")], tab=t("메시지 {n}", n=len(msg_items)),
                       headers=[t("전달"), t("제목"), t("보낸 쪽 → 받는 쪽"), t("방향"), t("시각"), t("종류")],
                       priority_columns=True, meta={"messages": True})
    return (event_section(conn, root, limits["이벤트"], event_filter), messages,
            memo_section(conn, now, root, limits["메모"], memo_filter, memo_query, memo_audience))


def event_section(conn, root: str, limit: int, event_filter: str | None) -> Section:
    rows = conn.execute(
        f"""WITH recent AS (
            SELECT id, ts, work_unit_id, summary, kind, source, payload,
                   kind IN {_in(WORK_CHANGE_EVENTS)} AS is_change
            FROM event_log WHERE source != 'backfill' AND kind NOT LIKE 'health.v1.%'
                 AND {event_audience_sql(event_filter)}
            ORDER BY ts DESC, id DESC LIMIT ?
        )
        SELECT id, ts, work_unit_id, summary, kind, source, payload FROM recent
        ORDER BY is_change DESC, ts DESC, id DESC""", (limit,))
    items = []
    for eid, ts, uid, summary, kind, source, payload in rows:
        label, role = EVENT_CLASS_LABELS[event_audience(kind, source, payload)]
        items.append(cell_item([
            (t(label), role), (i18n.tr(summary), ""),
            ((uid or "-").removeprefix("untracked:").removeprefix(root), "accent"),
            (time.strftime("%m-%d %H:%M", time.localtime(ts)), "time"),
        ], "event", str(eid)))
    title, tab = t("최근 이벤트"), t("이벤트")
    if event_filter in ("change", "system"):  # 사용자·에이전트는 위 가로 탭이 보여 줌
        title += " · " + t({"change": "변경만", "system": "시스템만"}[event_filter])
        tab = t({"change": "이벤트 · 변경", "system": "이벤트 · 시스템"}[event_filter])
    none = "아직 일어난 일 없음\n세션 시작·끝, 메시지, PR 이 쌓임" if event_filter in (None, "all") else "없음"
    return Section(title, items or [Item(text) for text in t(none).split("\n")], tab=tab, priority_columns=True,
                   headers=[t("종류"), t("내용"), t("작업"), t("시각")], meta={"events": True})


STREAM_LIMIT = 60


def stream_section(conn, root: str, audience: str = "all", limit: int = STREAM_LIMIT) -> Section:
    """할 일·세션·작업 오른쪽에 흐르는 이벤트: 최근 것부터 시간순 (변경을 앞으로 끌어올리지 않음). 위 탭 대상자를 따름.
    허락(승인 메모)이 생김·만료·끝남도 사용자 사건으로 섞음 — 승인은 따로 탭을 두지 않고 요청 이벤트와 한 흐름으로 봄."""
    rows = conn.execute(
        f"""SELECT id, ts, summary, kind, source, payload FROM event_log
            WHERE source != 'backfill' AND kind NOT LIKE 'health.v1.%' AND {event_audience_sql(audience)}
            ORDER BY ts DESC, id DESC LIMIT ?""", (limit,))
    entries = []  # (시각, 대상자 이름, 대상자 색, 내용, 내용 색, kind, ref)
    for eid, ts, summary, kind, source, payload in rows:
        label, role = EVENT_CLASS_LABELS[event_audience(kind, source, payload)]
        entries.append((ts, label, role, i18n.tr(summary).replace("\n", " "), "", "event", str(eid)))
    if audience in ("all", "user"):
        label, role = EVENT_CLASS_LABELS["user"]
        now = time.time()
        entries += [(ts, label, role, text, tone, "memo", str(mid)) for ts, text, tone, mid in grant_events(conn, now, limit)]
    entries.sort(key=lambda e: e[0], reverse=True)
    today = time.strftime("%m-%d")
    items = []
    for ts, label, role, text, tone, kind, ref in entries[:limit]:
        day = time.strftime("%m-%d", time.localtime(ts))
        items.append(cell_item([(time.strftime("%H:%M", time.localtime(ts)) if day == today else day, "time"),
                                (t(label), role), (text, tone)], kind, ref))
    none = "아직 일어난 일 없음\n세션 시작·끝, 메시지, PR 이 쌓임" if audience == "all" else "이 대상의 이벤트 없음"
    return Section(t("이벤트"), items or [Item(text) for text in t(none).split("\n")], selectable=False, meta={"stream": True})


def event_detail(conn, ref: str, root: str, cols: int) -> tuple[str, list]:
    title = t("이벤트 #{ref}", ref=ref)
    row = conn.execute(
        "SELECT e.ts, e.kind, e.summary, e.source, u.id FROM event_log e "
        "LEFT JOIN work_unit u ON u.id = e.work_unit_id WHERE e.id = ?", (ref,),
    ).fetchone()
    if not row:
        return title, [t("기록 없음")]
    ts, kind, summary, source, uid = row
    lines = []
    if uid:
        name = uid.removeprefix("untracked:").removeprefix(root)
        lines.append(Item(t("→/Enter 작업 {unit} 열기", unit=name), "open_unit", uid))
    lines += [heading(t("내용")), *memo.wrap(i18n.tr(summary), cols), "",
              time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)),
              t("출처 {source} · 종류 {kind}", source=source, kind=kind)]
    return title, lines


def message_title(subject: str | None, body: str) -> str:
    from stoner import top_message
    for text in (top_message.own_subject(subject) or "", body):
        for line in text.splitlines():
            if title := " ".join(line.split()):
                return title
    return t("제목 없음")


# 메시지 대상자 (docs/design/tui-audience-lineage.md 2절). 본문은 안 보고 sender·to_type 만으로 가름
# 위 가로 탭. 메시지·이벤트·메모 옆 탭이 같은 대상자로 거름 (Tab·Shift-Tab)
AUDIENCES = ("all", "user", "agent")
AUDIENCE_LABELS = {"all": "전체", "user": "사용자", "agent": "에이전트"}
USER_TO_TYPES = ("channel", "user", "net", "top")
_USER_SQL = ("(m.sender LIKE 'external:%' OR m.sender = 'user' OR m.to_type IN ("
             + ", ".join(f"'{x}'" for x in USER_TO_TYPES) + "))")
# mailbox.via_dispatcher 가 붙이는 경유 요청 머리줄 (보낼 때 언어로 써서 둘 다 봄). 표시만, 분류엔 안 씀
RELAY_HEADS = ("[경유 요청 → ", "[relay request → ")


def message_audience(sender: str, to_type: str) -> str:
    """'user': 사용자(사람)가 보낸 말이거나 채널·사람·agentnet 으로 나가는 말. 나머지(세션 간·stoner 내부)는 'agent'."""
    if sender.startswith(mailbox.EXTERNAL_PREFIX) or sender == "user" or to_type in USER_TO_TYPES:
        return "user"
    return "agent"


def audience_sql(audience: str) -> str:
    """message_audience 와 같은 판정의 WHERE 조건 (message 별칭 m). LIMIT 전에 거르려고 SQL 로 둠."""
    return {"user": _USER_SQL, "agent": f"NOT {_USER_SQL}"}.get(audience, "1")


def session_name(title: str | None, role: str | None = None) -> str:
    """Return the session's role or normalized title, without an ID fallback."""
    return role or " ".join((title or "").split())


def session_titles(conn, ids) -> dict[str, str]:
    """이 세션들의 제목 (없으면 빠짐). 지난 세션이 수천 개라 보일 것만 읽음."""
    return dict(conn.execute("SELECT session_id, title FROM agent_session WHERE title IS NOT NULL AND title != '' "
                             "AND session_id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(i for i in ids if i)),)))


def party_names(conn, ids=None) -> dict[str, str]:
    """세션 ID → 사람이 읽는 이름: 역할(dispatcher 등) > 세션 제목. 계보·메시지 목록의 '누가 → 누구에게'. ids: 이 세션들만."""
    names = {}
    try:
        titles = conn.execute("SELECT session_id, title FROM agent_session WHERE title IS NOT NULL AND title != ''") \
            if ids is None else session_titles(conn, ids).items()
        names.update((sid, fit(session_name(title), 16)) for sid, title in titles)
    except sqlite3.OperationalError:  # title 열이 없는 옛 DB
        pass
    names.update(conn.execute("SELECT session_id, role FROM session_role"))
    return names


def party(value: str | None, names: dict[str, str], to_type: str | None = None, short: bool = False) -> str:
    """보낸 쪽(sender) 또는 받는 쪽(to_type·to_value) 이름. 사용자·채널은 '사용자 (채널)', 세션은 역할·제목, 모르면 앞 8자.
    short: 계보 줄용으로 짧게 — 채널 이름 없이 '사용자', 제목은 14칸, 모르는 세션은 앞 6자."""
    value = value or ""
    if to_type == "top":
        return t("사용자") + " (Top)"
    if value == mailbox.EXTERNAL_PREFIX + "net" or to_type == "net":
        return "net"
    if to_type in ("channel", "user") or value == "user" or value.startswith(mailbox.EXTERNAL_PREFIX):
        channel = "" if value == "user" or short else value.removeprefix(mailbox.EXTERNAL_PREFIX).split(":")[0]
        return t("사용자") + (f" ({channel})" if channel and channel != "user" else "")
    if to_type in (None, "session"):
        name = names.get(value)
        if name and short and width(name) > 14:
            return fit(name, 13) + "…"
        return name if name else (mailbox.display_sender(value)[:6 if short else 8] or "?")
    return mailbox.display_sender(value)[:12 if short else 16] if value else to_type


def message_direction(sender: str, to_type: str, body: str, forwarded) -> tuple[str, str]:
    """(방향 글자, 방향 이름): 사용자 쪽이면 ⇢ 받음·전달·net / ⇠ 답장·사람·net, 아니면 시스템·경유·→. 보조 표시."""
    if message_audience(sender, to_type) == "user":
        if sender == mailbox.EXTERNAL_PREFIX + "net":
            return "⇢", "net"
        if sender.startswith(mailbox.EXTERNAL_PREFIX) or sender == "user":
            return "⇢", t("전달됨" if forwarded else "받음")
        return "⇠", t({"user": "사람", "net": "net"}.get(to_type, "답장"))
    if sender == "stoner":
        return "", t("시스템")
    if to_type == "role" and body.startswith(RELAY_HEADS):
        return "", t("경유")
    return "", "→"


def message_status(now: float, expires, delivered: int, acked: int, sent) -> tuple[str, str]:
    if sent == "sent":
        return t("발송"), "ok"
    if sent == "failed":
        return t("실패"), "warn"
    if acked:
        return t("확인함") if delivered == 1 else t("확인 {n}/{total}", n=acked, total=delivered), "ok"
    if delivered:
        return t("전달 완료") if delivered == 1 else t("전달 {n}곳", n=delivered), "accent"
    if expires is not None and expires <= now:
        return t("만료"), "muted"
    return t("대기"), "warn"


def _clock(ts: float, now: float) -> str:
    """오늘이면 시:분, 다른 날이면 월-일. 폭은 같음."""
    day = time.localtime(ts)
    return time.strftime("%H:%M" if day[:3] == time.localtime(now)[:3] else "%m-%d", day)


def message_items(conn, now: float, limit: int, audience: str = "all") -> list[Item]:
    rows = conn.execute(
        "SELECT m.id, m.created_at, m.kind, m.sender, m.to_type, m.to_value, m.subject, m.body, m.expires_at, "
        "(SELECT COUNT(*) FROM delivery d WHERE d.message_id = m.id), "
        "(SELECT COUNT(*) FROM delivery d WHERE d.message_id = m.id AND d.acked_at IS NOT NULL), "
        "(SELECT MAX(i.forwarded) FROM inbound i WHERE i.message_id = m.id), "
        "(SELECT o.status FROM outbound o WHERE o.message_id = m.id) "
        f"FROM message m WHERE {audience_sql(audience)} ORDER BY m.created_at DESC, m.id DESC LIMIT ?", (limit,)).fetchall()
    items = []
    names = party_names(conn, {party for row in rows for party in (row[3], row[5])})
    for mid, ts, kind, sender, to_type, to_value, subject, body, expires, delivered, acked, forwarded, sent in rows:
        glyph, direction = message_direction(sender, to_type, body, forwarded)
        status, role = (t("도착"), "ok") if to_type == "top" else message_status(now, expires, delivered, acked, sent)
        items.append(cell_item([
            (f"{status} {glyph}" if glyph else status, role), (message_title(subject, body), ""),
            # 누가 → 누구에게 를 방향보다 앞에 (좁으면 뒤 열부터 빠짐)
            (f"{party(sender, names)} → {party(to_value, names, to_type)}", ""),
            (direction, "accent" if glyph else "muted"),
            (_clock(ts, now), "time"), (kind, f"msg:{kind}"),
        ], "message", mid))
    return items


# 계보 간선 → (줄 앞 글자 하나, 범례 이름). 줄에는 글자만 두고 이름은 화면 맨 위 범례 한 줄로 (메시지 칸을 넓게)
LINEAGE_EDGES = {"reply": ("↩", "답"), "ref": ("↳", "근거"), "chan": ("⇠", "채널"), "relay": ("┄", "경유"),
                 "memo": ("✎", "메모"), "result": ("⇒", "결과"), "approved": ("✓", "승인"), "journal": ("≡", "저널"),
                 "unit": ("▤", "작업"), "pr": ("↗", "PR")}
LINEAGE_TEXT = 200  # 계보 줄의 메시지 글자 상한 (화면 폭에서 잘림)
# 계보 노드 종류 → 줄의 Item 종류 (Enter 로 여는 상세). 없으면 선택만 되고 열리지 않음
LINEAGE_ITEM_KINDS = {"message": "message", "memo": "memo", "event": "event", "unit": "open_unit", "pr": "pr"}
# 목록·상세 항목 종류 → t 로 여는 계보 상세 종류
LINEAGE_OF = {"message": "lineage", "event": "event_lineage", "memo": "memo_lineage"}


def _first_line(text: str | None, n: int = 40) -> str:
    return fit(" ".join((text or "").split()), n)


def _origin_text(o: "lineage.Node") -> str:
    """출처 줄: 사용자가 처음 한 말 (채널 원문 또는 터미널 입력). ID·시각 없이 어디서 + 그 말."""
    if o.kind == "inbound":
        who = f"{t('사용자')} ({o.info['channel']})"
        head = t("{channel} 원문 (전달됨)" if o.info.get("forwarded") else "{channel} 원문", channel=who)
    else:
        head = t("사용자 터미널")
    return f"{head} {_first_line(o.info.get('text'), LINEAGE_TEXT)}"


def lineage_node_cells(node: "lineage.Node", marked: bool, names: dict[str, str] | None = None,
                       prefix: str = "") -> list[tuple[str, str]]:
    """계보 트리 한 줄의 칸: [(가지 그림+간선 글자, muted), (누가→누구, accent), (메시지, 기본)].
    메시지는 '보낸쪽→받는쪽 메시지' 만 — 간선은 글자 하나(이름은 범례), ID·따옴표·시각·종류 없이 남은 칸을 메시지에 줌
    (줄이 가리키는 메시지는 Item.ref 로 남아 Enter 로 열림). 누가→누구는 색으로 메시지와 갈림. 처음 연 노드는 ▶."""
    names = names or {}
    lead = prefix + (LINEAGE_EDGES[node.edge][0] if node.edge in LINEAGE_EDGES else "")
    info = node.info
    mark = "▶" if marked else ""
    if node.kind == "memo":
        who = party(info["author"], names, short=True) if info.get("author") else t("사용자")
        return [(lead, "muted"), (f"{mark}{t('메모')} {who}", "accent"), (_first_line(info.get("body"), LINEAGE_TEXT), "")]
    if node.kind in ("inbound", "terminal"):
        return [(lead, "muted"), ("", ""), (_origin_text(node), "")]
    if node.kind == "event":
        when = time.strftime("%m-%d %H:%M", time.localtime(info.get("ts") or 0))
        return [(lead, "muted"), (f"{mark}{when}", "time"),
                (_first_line(i18n.tr(info.get("summary") or ""), LINEAGE_TEXT), "")]
    if node.kind == "group":
        label = t({"user_run": "실행 요청", "operation_request": "작업 요청"}.get(info.get("kind"), info.get("kind") or ""))
        who = f" · {t('요청')} {party(info['requester'], names, short=True)}" if info.get("requester") else ""
        return [(lead, "muted"), (f"{label}{who}", "accent"), ("", "")]
    if node.kind == "unit":
        return [(lead, "muted"), (f"{t('작업')} {node.id}", "accent"), ("", "")]
    if node.kind == "pr":
        return [(lead, "muted"), (f"PR #{info.get('number')}", "accent"), (info.get("state", ""), "")]
    if node.kind == "journal":
        return [(lead, "muted"), (f"{t('저널')} {info.get('kind')}/{info.get('status')}", "accent"),
                (_first_line(info.get("summary"), LINEAGE_TEXT), "")]
    sender = party(info.get("sender"), names, short=True)
    to = party(info.get("to_value"), names, info.get("to_type"), short=True)
    text = _first_line(message_title(info.get("subject"), info.get("body") or ""), LINEAGE_TEXT)
    failed = f"✗{t('실패')} " if info.get("sent") == "failed" else ""  # 채널로 못 보낸 것만 표시
    return [(lead, "muted"), (f"{mark}{sender}→{to}", "accent"), (failed + text, "warn" if failed else "")]


def lineage_node_text(node: "lineage.Node", marked: bool, names: dict[str, str] | None = None, prefix: str = "") -> str:
    return " ".join(text for text, _ in lineage_node_cells(node, marked, names, prefix) if text)


def _same_text(a: str | None, b: str | None) -> bool:
    return " ".join((a or "").split()) == " ".join((b or "").split())


def tree_lines(tree: "lineage.Tree", marked: tuple[str, str], names: dict[str, str] | None = None) -> list:
    """계보 트리를 상세 화면 줄로. 맨 위는 이 트리에 나온 간선 글자의 범례 한 줄. marked: 처음 연 (노드 종류, ID) — 그 줄에 ▶.
    채널 원문이 뿌리 메시지와 같은 말이면(그대로 전달) 출처 줄을 따로 두지 않음."""
    rows = lineage.flatten(tree)
    edges = dict.fromkeys(LINEAGE_EDGES[node.edge] for _, node in rows if node.edge in LINEAGE_EDGES)
    lines: list = ["  ".join(f"{glyph}{t(label)}" for glyph, label in edges)] if edges else []
    o, r = tree.origin, tree.root
    if o is not None and not (o.kind == "inbound" and r.kind == "message"
                              and _same_text(o.info.get("text"), r.info.get("body"))):
        lines.append(Item(_origin_text(o), bold=True))
    for prefix, node in rows:
        cells = lineage_node_cells(node, (node.kind, node.id) == marked, names, prefix)
        text = " ".join(c for c, _ in cells if c)
        lines.append(Item(text, LINEAGE_ITEM_KINDS.get(node.kind), node.id, bold=node.kind == "group", cells=cells))
    if tree.more:
        lines.append(t("… {n}개 더", n=tree.more))
    return lines


def lineage_lines(conn, mid: str) -> tuple[str, list]:
    """메시지 계보 화면 (설계 3·4절): 출처(채널 원문·터미널 입력) → 뿌리 메시지 → 근거·답장·채널 답장·경유 가지.
    메시지 줄은 Enter 로 그 메시지 상세, 메모 줄은 메모 상세."""
    tree = lineage.tree(conn, mid)
    if not tree:
        return t("메시지 #{ref}", ref=mid), [t("기록 없음")]
    names = party_names(conn)
    info = tree.root.info
    who = (f"{party(info.get('sender'), names, short=True)}→"
           f"{party(info.get('to_value'), names, info.get('to_type'), short=True)}")
    return t("계보 · {who}", who=who), tree_lines(tree, ("message", mid), names)


def event_lineage_lines(conn, eid: str) -> tuple[str, list]:
    """이벤트 계보 화면 (설계 8.3): 같은 실행·작업 요청·승인 묶음, 근거 메시지 계보, 결과, 같은 작업의 handoff·PR·이벤트."""
    tree = lineage.event_tree(conn, eid)
    if not tree:
        return t("이벤트 #{ref}", ref=eid), [t("기록 없음")]
    return t("계보 · 이벤트"), tree_lines(tree, ("event", str(eid)), party_names(conn))


def memo_lineage_lines(conn, memo_id: str) -> tuple[str, list]:
    """메모 계보 화면 (설계 8.3): 채널 출처, 승인 근거 메시지 계보, 저널, 같은 작업의 메모·이벤트."""
    tree = lineage.memo_tree(conn, memo_id)
    if not tree:
        return t("메모 #{ref}", ref=memo_id), [t("기록 없음")]
    return t("계보 · 메모"), tree_lines(tree, ("memo", str(memo_id)), party_names(conn))


# 메모 탭 f: 열림 → 완료만 → 모든 상태 → 승인 (승인 메모는 앞의 셋에 안 나오고 '승인' 에서만, 상태 상관없이)
MEMO_FILTERS = ("open", "done", "all", "approved")
MEMO_KINDS = {"approved": "승인", "pending": "대기 작업", "done": "완료 기록", "note": "기록"}
# 메모 대상자 (설계 8.2): 사람이 직접(top·터미널) 남김 · 채널 글이 메모로 감 · 에이전트가 대화를 보고 사용자를 위해
# 남김(for_user). 승인 메모는 이벤트 흐름(stream_section)·요약 줄(live_grants)·메모 탭 '승인' 거르기로
_MEMO_USER_SQL = "(author IS NULL OR for_user = 1 OR id IN (SELECT memo_id FROM inbound WHERE memo_id IS NOT NULL))"


def memo_audience_sql(name: str) -> str | None:
    return {"user": _MEMO_USER_SQL, "agent": f"NOT {_MEMO_USER_SQL}"}.get(name)


def _memo_status(m, now: float) -> tuple[str, str]:
    if m.done_at is not None:
        return t("완료"), "muted"
    if m.kind == "approved" and m.expired(now):
        return t("만료"), "warn"
    return t("열림"), "accent"


def memo_section(conn, now: float, root: str, limit: int, state: str, query: str, audience: str = "all") -> Section:
    if state == "approved":  # 모두 사용자 허락이라 위 대상자 탭은 안 걸림
        rows = memo.find(conn, include_done=True, query=query, literal_query=True, limit=limit,
                         where_sql=memo.APPROVED_SQL)
    else:
        where = " AND ".join(w for w in (f"NOT {memo.APPROVED_SQL}", memo_audience_sql(audience)) if w)
        rows = memo.find(conn, include_done=state != "open", done_only=state == "done",
                         query=query, literal_query=True, limit=limit, where_sql=where)
    titles = session_titles(conn, {m.author for m in rows})
    # 승인은 사용자 채널 메시지가 근거라 top 에서 새로 남기지 않음 → '＋ 새 메모' 줄 없음
    items = [] if state == "approved" else [Item(t("＋ 새 메모  — Enter 또는 n"), "memo_new", "")]
    for m in rows:
        status, role = _memo_status(m, now)
        text = memo.summary(m.body)
        if m.kind == "approved":
            text += f"  ({_grant_note(m, now)})"
        items.append(cell_item([
            (f"{status} {t(MEMO_KINDS.get(m.kind, m.kind))}", role), (text, ""),
            (_memo_unit(m, root), "accent"), (f"#{m.id}", "id"),
            (report.ago(m.created_at, now), "time"), (memo_source(m, titles), "muted"),
        ], "memo", str(m.id)))
    if not rows:
        items.append(Item(t("검색 결과 없음" if query else "메모 없음" if state == "all" and audience == "all" else
                            "이 대상의 메모 없음 — Tab 으로 바꾸기" if state == "all" else
                            "이 대상의 이 상태 메모 없음 — Tab 으로 대상, f 로 상태 바꾸기" if audience != "all" and state != "approved" else
                            "열린 메모 없음 — f 로 상태 바꾸기" if state == "open" else
                            "이 상태 메모 없음 — f 로 상태 바꾸기")))
    title = t("메모")
    if state != "open":
        title += " · " + t({"done": "완료만", "all": "모든 상태", "approved": "승인"}[state])
    if query:
        title += f" · /{query}"
    return Section(title, items, tab=t("메모 {n}", n=len(rows)), priority_columns=True,
                   headers=[t("상태·종류"), memo.t("제목"), t("작업"), t("ID"), t("시각"), t("남긴 곳")],
                   meta={"memos": True})


def _grant_note(m, now: float) -> str:
    """허락(승인 메모) 뒤에 붙는 기한·근거: '~12-08 02:13 · ← #m1'."""
    until = t("기한 없음") if m.until is None else time.strftime("~%m-%d %H:%M", time.localtime(m.until))
    return f"{until} · " + (f"← #{m.source}" if m.source else t("근거 없음"))


def live_grants(conn, now: float) -> tuple[int, int]:
    """요약 줄: (살아 있는 허락 수, 끝내지 않았는데 기한이 지난 허락 수 — 다시 물을 것)."""
    live, expired = conn.execute(
        f"SELECT COALESCE(SUM(until_at IS NULL OR until_at > ?), 0), COALESCE(SUM(until_at <= ?), 0) FROM memo "
        f"WHERE done_at IS NULL AND {memo.APPROVED_SQL}", (now, now)).fetchone()
    return live, expired


def grant_events(conn, now: float, limit: int) -> list[tuple[float, str, str, int]]:
    """이벤트 흐름에 섞을 허락(승인 메모) 사건: (시각, 표시, 색, 메모 ID). 생김 · 끝남(끝냈으면) 또는 만료(기한 지났으면)."""
    out = []
    for m in memo.find(conn, include_done=True, limit=limit, where_sql=memo.APPROVED_SQL):
        title = memo.summary(m.body).replace("\n", " ")
        out.append((m.created_at, f"✓ {t('허락')} {title}  ({_grant_note(m, now)})", "ok", m.id))
        if m.done_at is not None:
            out.append((m.done_at, f"■ {t('끝남')} {title}", "muted", m.id))
        elif m.expired(now):
            out.append((m.until, f"⌛ {t('만료')} {title} — {t('다시 물을 것')}", "warn", m.id))
    return out


def memo_source(m, titles: dict[str, str]) -> str:
    """남긴 곳: 세션이면 세션 제목(없으면 ID 앞 8자리), top·터미널에서 직접 남겼으면 '직접'.
    세션이 사용자를 위해 남긴 메모(for_user)는 뒤에 '→ 사용자'."""
    if not m.author:
        return t("직접")
    name = fit(titles.get(m.author) or m.author[:8], 24)
    return f"{name} → {t('사용자')}" if m.for_user else name


def _field(name: str, value: str) -> str:
    """상세의 '이름  값' 줄. 값이 같은 칸에서 시작하게 (한글은 두 칸)."""
    return name + " " * max(2, 12 - width(name)) + value


def _unit_line(name: str, shown: str, unit: str | None):
    """작업·티켓 줄. 기록된 작업이면 Enter 로 작업 상세를 엶."""
    return Item(_field(name, f"{shown}  " + t("(Enter 로 열기)")), "open_unit", unit) if unit else _field(name, shown)


def _party_line(conn, name: str, value: str | None, to_type: str | None = None):
    """메시지의 보낸 쪽·받는 쪽. 아는 세션이면 역할·제목과 ID 앞 8자를 보이고 Enter 로 세션 상세를 엶."""
    if to_type in (None, "session") and value:
        row = conn.execute("SELECT title, (SELECT role FROM session_role WHERE session_id = s.session_id ORDER BY role LIMIT 1) "
                           "FROM agent_session s WHERE session_id = ?", (value,)).fetchone()
        if row:
            return Item(_field(name, f"{value[:8]}  {session_name(*row) or '-'}"), "open_session", value)  # 긴 제목이 ID 를 밀지 않게
    raw = to_type + (f":{value}" if value else "") if to_type else mailbox.display_sender(value)
    return _field(name, raw)


def _memo_unit(m, root: str) -> str:
    return (m.unit or "-").removeprefix("untracked:").removeprefix(root.rstrip("/") + "/")


def memo_lines(memos, now: float) -> list:
    """상세 화면의 메모 줄. Enter 로 메모 상세, x 로 끝냄."""
    return [Item(f"  {'✓' if m.done_at else '·'} #{m.id} {report.ago(m.created_at, now)}  {memo.summary(m.body)}",
                 "memo", str(m.id)) for m in memos]


# ---------- 상세 화면 ----------

def heading(text: str, kind=None, ref=None) -> Item:
    return Item(text, kind, ref, bold=True)


def pr_item(url: str, number: int | None, title: str | None, base: str | None, state: str | None,
            unit: str | None) -> Item:
    """[번호] 제목 → 대상브랜치 상태 [티켓]. 선택 후 c 로 PR 링크 복사."""
    number = number or url.rstrip("/").rsplit("/", 1)[-1]
    ticket = "-" if not unit or unit.startswith("untracked:") else unit
    target = [(base, "accent"), (state, f"state:{state}")] if base else [(t("(sync 전)"), "muted")]
    cells = [("", ""), (f"[{number}]", "id"), (title or "-", ""), ("→", "muted"), *target, (f"[{ticket}]", "accent")]
    return Item(f"  [{number}] {title or '-'} → {f'{base} {state}' if base else t('(sync 전)')} [{ticket}]",
                "pr", url, cells=cells)


PROD_PR = "prod_pr"  # 상세 화면 PR 구역을 운영 대상 PR 만 보이게 하는 토글 (상세를 옮겨도 유지)


def production(conn, prs: list) -> list:
    """운영 PR 만. 운영 기준은 레포마다 다름 (stoner prod-branch, prod.py)."""
    rules = prod.rules(conn)
    repo = dict(conn.execute("SELECT url, repo FROM pull_request"))
    return [pr for pr in prs if prod.is_prod(rules.get(repo.get(pr[0])), pr[3], pr[2])]


def pr_section(conn, title: str, prs: list, expanded: frozenset, empty: str) -> list:
    """제목 줄(Enter 로 전체 ↔ 운영 PR 만) + PR 줄."""
    prod_only = PROD_PR in expanded
    shown = production(conn, prs) if prod_only else prs
    if prod_only:
        label = t("{title} {n}/{total}개 · 운영 PR 만  — Enter 로 전체 보기",
                  title=title, n=len(shown), total=len(prs))
    else:
        label = t("{title} {n}개  — Enter 로 운영 PR 만 보기", title=title, n=len(prs))
    return [heading(label, "fold", PROD_PR)] + ([pr_item(*pr) for pr in shown] or [empty])


def _unit_detail(conn, ref: str, now: float, root: str, expanded: frozenset = frozenset()) -> tuple[str, list]:
    unit = conn.execute("SELECT ticket_key, title, jira_status, jira_category, parent_key, parent_type "
                        "FROM work_unit WHERE id = ?", (ref,)).fetchone()
    name = ref.removeprefix("untracked:").removeprefix(root)
    lines: list = []
    if unit:
        key, title, status, category, parent, ptype = unit
        lines.append(Item("", cells=[(key or t("(티켓없음)"), "accent"), (status or "-", f"jira:{category or ''}"),
                                     (title or "", ""), (f"({ptype or ''} {parent})" if parent else "", "muted"),
                                     (tags.label(tags.by_unit(conn).get(ref)), "muted")]))
        lines[-1].text = "  ".join(c for c, _ in lines[-1].cells if c)
    # 한 세션이 여러 worktree 를 만지는 경우가 많아서 세션 → worktree 순으로 보여 줌
    wts = {path: (local, tier, reasons) for path, local, tier, reasons in conn.execute(
        "SELECT path, local_state, tier, reasons FROM worktree WHERE work_unit_id = ? AND removed_at IS NULL", (ref,))}

    def worktree_item(path: str, label: str, touches: int | None = None) -> Item:
        local, tier, reasons = wts[path]
        cells = [(label, "muted"), (path.removeprefix(root), ""), (local or "-", "muted"),
                 (i18n.tr(tier) or "-", f"tier:{tier}"), (i18n.tr("; ".join(json.loads(reasons or "[]"))), "muted"),
                 (t("{n}회", n=touches) if touches else "", "muted")]
        return Item("  ".join(c for c, _ in cells if c), "worktree", path, cells=cells)

    sessions: dict[str, dict] = {}
    live = agents.live_sessions()
    ids = store.live_ids(conn, live)
    for sid, agent, title, pid, ended, path, seen, touches, worked in conn.execute(
            "SELECT s.session_id, s.agent, s.title, s.pid, s.ended_at, sw.worktree_path, sw.last_seen_at, sw.touches, "
            "sw.worked_at "
            "FROM session_worktree sw JOIN agent_session s USING (session_id) JOIN worktree w ON w.path = sw.worktree_path "
            "WHERE w.work_unit_id = ? AND w.removed_at IS NULL", (ref,)):
        s = sessions.setdefault(sid, {"agent": agent, "title": title,
                                      "alive": store.is_live(live, ids, agent, sid, ended, pid),
                                      "seen": 0, "touches": 0, "paths": [], "worked": False, "looked": 0})
        s["seen"], s["touches"] = max(s["seen"], seen or 0), s["touches"] + touches
        s["worked"] = s["worked"] or worked is not None
        if worked is not None:  # 실제로 작업한 worktree 만 아래에 펼침. 읽기만 한 곳은 개수로만
            s["paths"].append((seen or 0, path, touches))
        else:
            s["looked"] += 1
    lines += ["", heading(t("세션 · worktree"))]
    for sid, s in sorted(sessions.items(), key=lambda kv: (not kv[1]["alive"], -kv[1]["seen"])):
        alive = s["alive"]
        cells = [("session", "muted"), (sid[:8], "id"), (s["agent"], f"agent:{s['agent']}"), (fit(s["title"] or "-", 36), ""),
                 (t("활성") if alive else t("종료"), "live" if alive else "muted"),
                 (report.ago(s["seen"], now), "time"), (t("{n}회", n=s["touches"]), "muted"),
                 (t("참고만") if not s["worked"] else (t("참고 {n}곳", n=s["looked"]) if s["looked"] else ""), "muted")]
        lines.append(Item("  ".join(c for c, _ in cells if c), "open_session", sid, bold=alive, cells=cells))
        lines += [worktree_item(path, "    ㄴ worktree", touches) for _, path, touches in sorted(s["paths"], reverse=True)]
    if not sessions:
        lines.append(t("  없음"))
    untouched = sorted(set(wts) - {path for s in sessions.values() for _, path, _ in s["paths"]})
    if untouched:
        lines += ["", heading(t("작업한 세션 없는 worktree"))] + [worktree_item(path, "worktree") for path in untouched]
    prs = conn.execute("SELECT url, number, title, base, state, work_unit_id FROM pull_request "
                       "WHERE work_unit_id = ? ORDER BY number DESC", (ref,)).fetchall()
    lines += [""] + pr_section(conn, "PR", prs, expanded, t("  없음"))
    memos = memo.find(conn, unit=ref, limit=20)
    lines += ["", heading(t("메모 {n}  — Enter 로 이 작업에 새 메모", n=len(memos)), "memo_new", ref)] + memo_lines(memos, now)
    lines += ["", heading(t("최근 이벤트"))]
    events = conn.execute("SELECT id, ts, summary FROM event_log WHERE work_unit_id = ? ORDER BY ts DESC LIMIT 50",
                          (ref,)).fetchall()
    for eid, ts, summary in events:
        cells = [("", ""), (time.strftime('%m-%d %H:%M', time.localtime(ts)), "time"), (i18n.tr(summary), "")]
        lines.append(Item("  ".join(c for c, _ in cells if c), "event", str(eid), cells=cells))  # Enter 로 전문
    if not events:
        lines.append(t("  없음"))
    return t("작업 {ref}", ref=name), lines


def _dispatcher_guide(conn, sid, agent, ended, cols: int) -> list:
    """Display only. A recorded resume does not authenticate the current process."""
    rows = []
    if ended is None and conn.execute(
            "SELECT 1 FROM dispatcher_resume d JOIN session_role r USING(session_id, assigned_at) "
            "JOIN agent_session s USING(session_id, pid) WHERE r.role='dispatcher' AND d.session_id=? "
            "AND d.claimed=1 AND d.start_id=s.pid_start_id AND d.cwd=s.start_cwd", (sid,)).fetchone():
        rows.append(t("재개 기록 있음 · 배정 시마다 다시 검증"))
    else:
        if ended is None:
            rows.extend([t("저장하고 정상 종료 후 재개하세요."), t("대기나 Stop만으로는 전환되지 않습니다.")])
        rows.extend([t("같은 대화를 재개합니다. Goal은 변경하지 않습니다."),
                     t("Mac 터미널에서 시작 위치로 이동한 뒤 실행하세요."),
                     "stoner role show", "stoner resume-dispatcher", t("세션 ID와 경로를 직접 확인한 뒤 승인하세요.")])
    if agent == "codex":
        rows.extend([t("기존 작업자에게 보내는 일반 CLI 배정만 검증합니다."), t("MCP 발신 인증·권한 위임 미지원"),
                     t("Telegram 권한 승인 미지원"), t("Telegram 승인은 별도 App Server 실행에서만 지원합니다.")])
    return ["", heading(f"{agent.capitalize()} · dispatcher"), *(line for row in rows for line in memo.wrap(row, cols))]


def detail(conn, kind: str, ref: str, now: float, root: str, herdr: dict | None = None,
           expanded: frozenset = frozenset(), cmux: dict | None = None, cols: int = 0,
           orca: dict | None = None) -> tuple[str, list]:
    """(제목, 본문 줄). 줄은 str 또는 Item(PR·세션처럼 동작 대상이 있는 줄, 색 있는 줄). herdr 는 세션 pane 표시용.
    expanded: 펼친 접이식 구역 이름 (기본은 모두 접힘). cmux: 세션 ID → cmux 위치(adapters.cmux_locate) 표시용.
    orca: 세션 ID → Orca 터미널 handle 표시용.
    cols: 본문 칸 폭 — 있으면 메모 본문의 긴 줄을 그 폭에 맞게 접음 (없으면 줄 그대로)."""
    root = root.rstrip("/") + "/"
    if kind == "clean":  # C: 정리(AI) — stoner clean --ai 미리보기·고른 것 적용 (top_clean)
        from stoner import top_clean
        return top_clean.t("정리(AI)"), top_clean.tui_lines(now)
    if kind == "run":
        from stoner import top_run
        return top_run.detail(conn, ref, now, cols)
    if kind == "tool":
        title = t("doctor 결과") if ref == "doctor" else t("AI 진단 결과")
        return title, [line for raw in (top_tools.RESULTS.get(ref) or t("결과 없음")).splitlines()
                       for line in memo.wrap(raw, cols)]
    if kind == "doc":
        title = dict((base, name) for base, name, _ in top_docs.available()).get(ref, ref)
        text = top_docs.read(ref)
        if text is None:
            return title, [t("문서 없음")]
        # 줄마다 역할 색 조각. mermaid 블록 줄은 Enter 로 브라우저에서 그림 (ref = 원문)
        return title, [Item("".join(c for c, _ in cells), "mermaid" if source else None, source, cells=cells or None, sep=sep)
                       for cells, source, sep in top_docs.terminal(text, cols)]
    if kind == "unit":
        return _unit_detail(conn, ref, now, root, expanded)
    if kind == "goal":
        goal = goals.get(conn, ref)
        return t("목표 #{name}", name=ref), goals.render(conn, goal, now, group=goals.ownership(conn, now).get(ref)) if goal else [t("기록 없음")]
    if kind in ("session", "open_session"):
        row = conn.execute("SELECT agent, agent_version, env_stack, start_cwd, pid, started_at, last_seen_at, "
                           "last_prompt_at, ended_at, title, continued_in, turn_ended_at "
                           "FROM agent_session WHERE session_id = ?",
                           (ref,)).fetchone()
        if not row:
            return t("세션 {ref}", ref=ref[:8]), [t("기록 없음")]
        agent, version, env, cwd, pid, started, seen, prompt, ended, title, continued, turn_end = row
        if not ended:
            seen = _session_seen(seen, prompt, turn_end)
        info = (herdr or {}).get(ref)
        surface = conn.execute("SELECT cmux_surface FROM agent_session WHERE session_id = ?", (ref,)).fetchone()
        surface = surface[0] if surface else None
        if info:  # herdr pane → Orca 터미널 → cmux surface 순 (g 로 이동하는 순서와 같음)
            place = t("herdr        {where}", where=info['pane_id'] + ' · ' + info.get('agent_status', '?')) \
                + t("  → g 로 이동")
        elif (orca or {}).get(ref):
            place = t("Orca         {where}", where=orca[ref]) + t("  → g 로 이동")
        elif surface:
            found = (cmux or {}).get(ref)
            place = t("cmux         {where}", where=found["title"]) + t("  → g 로 이동") if found \
                else t("cmux         {where}", where=t("cmux 에서 못 찾음 (창이 닫혔을 수 있음)"))
        else:
            place = t("위치          herdr·Orca·cmux 밖 세션")
        wait = None if ended or continued else conn.execute(
            "SELECT reason, since FROM session_wait WHERE session_id = ? AND cleared_at IS NULL", (ref,)).fetchone()
        show_resume = agent == "codex" or (agent == "claude" and ended is not None)
        dispatcher = show_resume and not continued and conn.execute(
            "SELECT 1 FROM session_role WHERE role='dispatcher' AND session_id=?", (ref,)).fetchone()
        identity = t("세션 ID      {ref}", ref=ref)
        directory = t("시작 위치     {cwd}", cwd=cwd or "-")
        # Keep the complete comparison values visible before terminal confirmation.
        id_lines = memo.wrap(ref, cols) if dispatcher and cols and width(identity) > cols else [identity]
        lines = [
            *(Item(part, "session", ref) for part in id_lines),
            t("제목          {title}", title=title or "-"),
            t("에이전트      {agent} {version}  ({env})  pid {pid}", agent=agent, version=version or "?",
              env=env or "-", pid=pid or "-"),
            *(memo.wrap(directory, cols) if dispatcher else [directory]),
            t("시작 · 마지막 {started} · {seen}  (마지막 프롬프트 {prompt})", started=report.ago(started, now),
              seen=report.ago(seen, now), prompt=report.ago(prompt, now)),
            t("상태          {state}", state=t("종료") if ended else t("활성")),
            place,
            *(wait_detail(conn, ref, _wait_label(*wait, now), wait[0], now, cols) if wait else []),
        ]
        if dispatcher:
            lines += _dispatcher_guide(conn, ref, agent, ended, cols)
        _, leads = goals.role_summary(conn)
        if name := leads.get(ref):
            lines.insert(2, Item("◆ " + t("목표 담당") + " #" + name + "  →", "goal", name, bold=True))
        # 대화를 백그라운드로 옮기면 같은 대화가 새 세션 ID 로 이어지고, 기록은 새 세션으로 합쳐 둠
        if continued:
            lines.append(Item(t("합쳐짐        → {sid}  (같은 대화가 이 세션 ID 로 이어짐, Enter 로 열기)", sid=continued[:8]),
                              "open_session", continued))
        previous = [r[0][:8] for r in conn.execute(
            "SELECT session_id FROM agent_session WHERE continued_in = ? ORDER BY started_at", (ref,))]
        if previous:
            lines.append(t("이전 ID       {ids}  (같은 대화, 기록 합침)", ids=", ".join(previous)))
        lines += ["", heading(t("작업한 worktree (최근 순)"))]
        looked = []
        for path, last, touches, worked in conn.execute(
                "SELECT worktree_path, last_seen_at, touches, worked_at FROM session_worktree WHERE session_id = ? "
                "ORDER BY COALESCE(worked_at, last_seen_at) DESC", (ref,)):
            if worked is None:  # 읽기만 한 곳은 아래 한 줄로만
                looked.append(path.removeprefix(root))
                continue
            unit = conn.execute("SELECT work_unit_id FROM worktree WHERE path = ?", (path,)).fetchone()
            label = unit[0].removeprefix("untracked:").removeprefix(root) if unit else "-"
            lines.append(f"  {pad(report.ago(worked, now), 9)} {t('{n}회', n=touches):>5}  {path.removeprefix(root)}  [{label}]")
        if looked:
            shown = ", ".join(looked[:5]) + (t(" 외 {n}곳", n=len(looked) - 5) if len(looked) > 5 else "")
            lines.append(t("  참고만 한 곳 {n}곳: {paths}", n=len(looked), paths=shown))
        made = conn.execute(
            "SELECT sp.url, p.number, p.title, p.base, p.state, p.work_unit_id FROM session_pr sp "
            "LEFT JOIN pull_request p ON p.url = sp.url WHERE sp.session_id = ? ORDER BY sp.created_at DESC",
            (ref,)).fetchall()
        lines += [""] + pr_section(conn, t("PR (hook 기록)"), made, expanded,
                                   t("  없음") if made else t("  없음 (hook 이 PR 생성을 본 적 없음)"))
        related = conn.execute(
            "SELECT DISTINCT p.url, p.number, p.title, p.base, p.state, p.work_unit_id FROM session_worktree sw "
            "JOIN worktree w ON w.path = sw.worktree_path AND w.is_base = 0 "
            "JOIN pull_request p ON p.work_unit_id = w.work_unit_id AND p.head = w.branch "
            "WHERE sw.session_id = ? AND p.url NOT IN (SELECT url FROM session_pr WHERE session_id = ?) "
            "ORDER BY p.number DESC", (ref, ref)).fetchall()
        # 이 세션이 만든 PR 은 위에 있으므로 빼고, 다른 세션·사람이 같은 브랜치에 올린 PR 만. 기본은 접어 둠
        opened = "related_pr" in expanded
        title_text = ("▾ " if opened else "▸ ") + t("같은 브랜치의 다른 PR {n}개 (이 세션 PR 제외)",
                                                     n=len(related)) + ("" if opened else t("  — Enter 로 펼치기"))
        lines += ["", heading(title_text, "fold", "related_pr")]
        if PROD_PR in expanded:
            related = production(conn, related)
        if opened:
            lines += [pr_item(*pr) for pr in related] or [t("  없음")]
        memos = memo.find(conn, author=ref, include_done=True, limit=20)
        if memos:
            lines += ["", heading(t("이 세션이 남긴 메모 {n}", n=len(memos)))] + memo_lines(memos, now)
        lines += ["", heading(t("메시지 (받음·보냄)  — Enter 로 이 세션에 보내기"), "compose", ref)]
        rows = conn.execute(
            "SELECT m.id, m.created_at, m.kind, m.state, m.sender, m.subject, m.body, d.adapter FROM message m "
            "LEFT JOIN delivery d ON d.message_id = m.id AND d.session_id = ? "
            "WHERE d.session_id IS NOT NULL OR m.sender = ? ORDER BY m.created_at DESC LIMIT 30", (ref, ref)).fetchall()
        for mid, ts, mkind, state, sender, subject, body, adapter in rows:
            direction = t("보냄") if sender == ref else t("받음({adapter})", adapter=adapter)
            lines.append(Item(f"  {time.strftime('%m-%d %H:%M', time.localtime(ts))} #{mid} {mkind}/{state} "
                              f"{direction}  {message_title(subject, body)}", "compose", ref))
        if not rows:
            lines.append(Item(t("  없음"), "compose", ref))
        return t("세션 {ref} · {agent}", ref=ref[:8], agent=agent), lines
    if kind == "event":
        return event_detail(conn, ref, root, cols)
    if kind == "lineage":
        return lineage_lines(conn, ref)
    if kind == "event_lineage":
        return event_lineage_lines(conn, ref)
    if kind == "memo_lineage":
        return memo_lineage_lines(conn, ref)
    if kind == "message":
        row = conn.execute("SELECT kind, state, sender, to_type, to_value, ticket_key, subject, body, refs, reply_to, "
                           "priority, created_at, expires_at FROM message WHERE id = ?", (ref,)).fetchone()
        if not row:
            return t("메시지 #{ref}", ref=ref), [t("기록 없음")]
        mkind, state, sender, to_type, to_value, ticket, subject, body, refs, reply_to, priority, created, expires = row
        lines = [
            f"#{ref}  {mkind}/{state}  priority {priority}",
            _party_line(conn, t("보낸 쪽"), sender),
            _party_line(conn, t("받는 쪽"), to_value, to_type),
        ]
        for tid, title in conn.execute("SELECT id, title FROM task WHERE handoff_id = ? OR source_id = ? ORDER BY id LIMIT 5",
                                       (ref, ref)):
            lines.append(Item(_field(t("할 일 #{ref}", ref=tid), title), "open_task", str(tid)))

        def known(mid: str | None) -> bool:  # 이 DB 에 있는 메시지면 Enter 로 따라감
            return bool(mid) and conn.execute("SELECT 1 FROM message WHERE id = ?", (mid,)).fetchone() is not None

        if ticket:
            unit = conn.execute("SELECT id FROM work_unit WHERE ticket_key = ? OR id = ? LIMIT 1", (ticket, ticket)).fetchone()
            lines.append(_unit_line(t("티켓"), ticket, unit and unit[0]))
        if reply_to:
            reply_line = _field(t("답장 대상"), f"#{reply_to}")
            lines.append(Item(reply_line, "message", reply_to) if known(reply_to) else reply_line)
        lines += [
            t("생성 {created}  ·  만료 {expires}", created=time.strftime('%m-%d %H:%M', time.localtime(created)),
              expires=time.strftime('%m-%d %H:%M', time.localtime(expires)) if expires else '-'),
            "", t("제목: {subject}", subject=subject or "-"), "",
        ]
        lines += [line for raw in body.splitlines() for line in memo.wrap(raw, cols)]
        if json.loads(refs or "[]"):
            lines += ["", heading("refs:")]
            for r in json.loads(refs):
                rid = r.removeprefix("#") if isinstance(r, str) else ""
                lines.append(Item(f"  {r}", "message", rid) if rid != r and known(rid) else f"  {r}")
        lines += ["", heading(t("전달"))]
        rows = conn.execute("SELECT session_id, adapter, delivered_at, acked_at FROM delivery WHERE message_id = ?",
                            (ref,)).fetchall()
        for sid, adapter, delivered, acked in rows:
            lines.append(Item(f"  {sid[:8]}  {adapter}  {report.ago(delivered, now)}"
                              + (t("  확인 {ago}", ago=report.ago(acked, now)) if acked else t("  미확인")),
                              "session", sid))
        if not rows:
            lines.append(t("  아직 전달 안 됨"))
        return t("메시지 #{ref}", ref=ref), lines
    if kind == "task":
        return _task_detail(conn, ref, now, cols)
    if kind == "memo":
        m = memo.get(conn, int(ref))
        if not m:
            return t("메모 #{ref}", ref=ref), [t("기록 없음")]
        state = t("끝남 {ago}", ago=report.ago(m.done_at, now)) if m.done_at else t("열림")
        lines = [
            t("#{id}  {state}  ·  남김 {ago}  — e 고치기 · x 끝냄·되돌림", id=m.id, state=state,
              ago=report.ago(m.created_at, now)),
            f"{t('종류')} · {t(MEMO_KINDS.get(m.kind, m.kind))}",
        ]
        if m.kind == "approved":
            source = f"#{m.source}" if m.source else memo.t("근거 없음")
            lines.append(t("승인 근거 {source}", source=source))
            if m.until is None:
                lines.append(t("기한 기록 없음"))
            else:
                date = time.strftime("%Y-%m-%d %H:%M", time.localtime(m.until))
                lines.append(t("만료됨 {date}" if m.expired(now) else "만료 시각 {date}", date=date))
        unit = m.unit and conn.execute("SELECT id FROM work_unit WHERE id = ?", (m.unit,)).fetchone()
        lines += [_unit_line(t("작업"), _memo_unit(m, root), unit and unit[0]),
                  t("worktree    {path}", path=(m.path or "-").removeprefix(root))]
        if m.author:
            lines.append(Item(t("남긴 세션   {sid}  (Enter 로 열기)", sid=m.author), "open_session", m.author))
        else:
            lines.append(t("남긴 곳     직접 (top 또는 터미널)"))
        lines += ["", heading(memo.t("제목")), *memo.body_lines(m, cols=cols, stop=1)]
        if body := memo.body_lines(m, cols=cols, skip=1):
            lines += ["", heading(memo.t("본문")), *body]
        return t("메모 #{ref}", ref=ref), lines
    return "?", []


def _task_detail(conn, ref: str, now: float, cols: int = 0) -> tuple[str, list]:
    row = tasks.detail(conn, int(ref), now)
    if not row:
        return t("할 일 #{ref}", ref=ref), [t("기록 없음")]
    task = row.task
    state = tasks.workspace(conn, now, include_reply=False)[2].get(task.id, row.shown_state) if task.state in tasks.OPEN_STATES else row.shown_state
    owner_title = row.owner_title
    if row.wait_reason == lanes.REPLY_REASON and not _asked_about(conn, task):  # 같은 세션의 다른 할 일에 대한 질문
        waits = ["", heading(wait_label(row, now))]
    else:
        waits = wait_detail(conn, task.owner, wait_label(row, now), row.wait_reason, now, cols) if row.wait_reason else []

    def body(text: str) -> list[str]:
        return [x for raw in text.splitlines() for x in (memo.wrap("  " + raw, cols, "    ") if cols else ["  " + raw])]
    lines = [t("#{id}  {state}  ·  채널 {channel}", id=task.id, state=tasks.t(tasks.LABELS[state]), channel=task.channel or "-"),
             t("만듦 {created}  ·  마지막 변경 {updated}  ·  끝남 {done}", created=report.ago(task.created_at, now),
               updated=report.ago(task.updated_at, now), done=tasks.completion_label(row, now))]
    if task.owner:
        lines.append(Item(t("맡은 세션   {title} ({sid})  — Enter 상세 · g 이동", title=owner_title or "-", sid=task.owner[:8]),
                          "open_session", task.owner))
    else:
        lines.append(t("맡은 세션   없음"))
    lines.append(t("다음 할 일  {text}", text=task.next_step or "-"))
    if row.tags:
        lines.append(t("태그        {tags}", tags=tasks._tag_label(row)))
    lines += waits
    req = tasks._channel_request(conn, task.source_id) if task.source_id else None
    origin = req[2] if req else next(iter(conn.execute(
        "SELECT body FROM message WHERE id IN (?, ?) ORDER BY created_at LIMIT 1", (task.source_id, task.handoff_id))), [None])[0]
    reply = row.reply
    if row.choices:
        from stoner import reply_choices
        lines += ["", heading(reply_choices.heading())] + body(reply_choices.display(row.choices))
    lines += ["", heading(t("원 요청"))] + (body(origin) if origin else [t("  없음")])
    lines += ["", heading(t("마지막 회신"))] + (body(reply) if reply else [t("  없음")])
    lines += ["", t("원 메시지 #{source}  ·  handoff #{handoff}", source=task.source_id or "-", handoff=task.handoff_id or "-")]
    return t("할 일 #{ref}", ref=ref) + f" · {task.title}", lines


def delete_word(text: str) -> str:
    """끝의 공백과 그 앞 단어를 지움. 지금 줄이 비어 있으면 줄바꿈 하나만 지움."""
    if text.endswith("\n"):
        return text[:-1]
    text = text.rstrip(" \t")
    i = len(text)
    while i > 0 and not text[i - 1].isspace():
        i -= 1
    return text[:i]


def delete_line(text: str) -> str:
    """지금 줄을 처음까지 지움. 이미 비어 있으면 줄바꿈 하나만 지움."""
    if text.endswith("\n"):
        return text[:-1]
    return text[:text.rfind("\n") + 1]


def _blank(line) -> bool:
    return not (line.text if isinstance(line, Item) else line).strip()


def section_bounds(lines: list, i: int) -> tuple[int, int]:
    """상세 화면에서 i 번 줄이 속한 구역(빈 줄로 나뉜 덩어리)의 (첫 줄, 끝 줄)."""
    start, end = i, i
    while start > 0 and not _blank(lines[start - 1]):
        start -= 1
    while end < len(lines) - 1 and not _blank(lines[end + 1]):
        end += 1
    return start, end


def jump_section(lines: list, i: int, direction: int) -> int:
    """PgDn 은 다음 구역 첫 줄, 마지막 구역에서는 맨 아래 줄.
    PgUp 은 지금 구역 첫 줄, 이미 첫 줄이면 이전 구역 첫 줄."""
    start, end = section_bounds(lines, i)
    if direction < 0 and i != start:
        return start
    j = end + 1 if direction > 0 else start - 1
    while 0 <= j < len(lines) and _blank(lines[j]):
        j += direction
    if not 0 <= j < len(lines):
        return len(lines) - 1 if direction > 0 else i
    return j if direction > 0 else section_bounds(lines, j)[0]


def session_surface(session_id: str) -> str | None:
    """hook 이 기록한 그 세션의 cmux surface (CMUX_SURFACE_ID). cmux 밖 세션이면 None."""
    conn = store.connect()
    try:
        row = conn.execute("SELECT cmux_surface FROM agent_session WHERE session_id = ?", (session_id,)).fetchone()
    finally:
        conn.close()
    return row[0] if row and row[0] else None


def session_orca(session_id: str) -> str | None:
    """그 세션 에이전트 프로세스의 Orca 터미널 handle. 프로세스가 없거나 Orca 밖이면 None."""
    conn = store.connect()
    try:
        row = conn.execute("SELECT pid FROM agent_session WHERE session_id = ?", (session_id,)).fetchone()
    finally:
        conn.close()
    return adapters.orca_terminal_of(row[0]) if row and row[0] and store._alive(row[0]) else None


def focus_session(session_id: str, herdr: dict, surface: str | None = None, orca: str | None = None) -> str:
    """herdr 에 그 세션 pane 이 있으면 herdr, 없으면 Orca 터미널, 그것도 없고 cmux surface 를 알면 cmux 로 이동.
    herdr 를 Orca 보다 먼저 보는 건 Orca 안에서 띄운 herdr 의 세션도 Orca handle 을 물려받기 때문."""
    info = herdr.get(session_id)
    if info:
        r = subprocess.run(["herdr", "agent", "focus", info["pane_id"]], capture_output=True, text=True)
        return t("{pane} 로 이동", pane=info["pane_id"]) if r.returncode == 0 else \
            t("이동 실패: {err}", err=r.stderr.strip()[:60])
    if orca:
        r = subprocess.run(["orca", "terminal", "switch", "--terminal", orca], capture_output=True, text=True)
        return t("Orca {where} 로 이동", where=orca) if r.returncode == 0 else \
            t("이동 실패: {err}", err=r.stderr.strip()[:60])
    if surface:
        ok, where = adapters.cmux_focus(surface)
        return t("cmux {where} 로 이동", where=where) if ok else t("이동 실패: {err}", err=where[:60])
    return t("herdr·Orca·cmux 밖 세션이라 이동 불가")


def normalize_key(key: int | str) -> int:
    """get_wch 결과(문자 또는 KEY_* 정수)를 handle 이 쓰는 정수 키로."""
    if isinstance(key, str):
        return ord(KO_KEYS.get(key, key)) if len(key) == 1 else -1
    return key


def ticket_url(unit_id: str) -> str | None:
    """Jira 주소는 STONER_JIRA_URL > 설정 jira_url (예: https://<site>.atlassian.net/browse/). 없으면 열지 않음."""
    if unit_id.startswith("untracked:"):
        return None
    base = os.environ.get("STONER_JIRA_URL")
    if not base:
        conn = store.connect()
        try:
            base = store.get_setting(conn, "jira_url", "")
        finally:
            conn.close()
    return base.rstrip("/") + "/" + unit_id if base else None


def open_ticket(unit_id: str) -> str:
    url = ticket_url(unit_id)
    if not url:
        return t("티켓 없는 작업")
    return open_url(url)


def open_url(url: str) -> str:
    try:
        r = subprocess.run(["open", url], capture_output=True, text=True)
    except OSError as e:
        return t("열기 실패: {err}", err=e.strerror or e)
    return t("열기 {url}", url=url) if r.returncode == 0 else t("열기 실패: {err}", err=r.stderr.strip()[:60])


def copy(text: str) -> str:
    r = subprocess.run(["pbcopy"], input=text, capture_output=True, text=True)
    return t("복사됨 {text}", text=text) if r.returncode == 0 else t("복사 실패: {err}", err=r.stderr.strip()[:60])


# ---------- 그리기 도구 ----------

def put(stdscr, y: int, x: int, text: str, attr: int, maxw: int) -> int:
    """maxw 칸 안에서 그림. 다음 x 반환."""
    if maxw <= 0:
        return x
    text = fit(text, maxw)
    if text:
        stdscr.addstr(y, x, text, attr)
    return x + width(text)


def box(stdscr, y: int, x: int, h: int, w: int, title: str = "", focus: bool = False) -> None:
    """둥근 테두리. 제목은 위 테두리에. 커서가 있는 패널은 테두리를 강조색으로."""
    line = role_attr("accent") if focus else role_attr("muted")
    put(stdscr, y, x, "╭" + "─" * (w - 2) + "╮", line, w)
    for yy in range(y + 1, y + h - 1):
        put(stdscr, yy, x, "│", line, 1)
        put(stdscr, yy, x + w - 1, "│", line, 1)
    put(stdscr, y + h - 1, x, "╰" + "─" * (w - 2) + "╯", line, w)
    if title:
        put(stdscr, y, x + 2, f" {title} ", curses.A_BOLD | (role_attr("accent") if focus else 0), w - 4)


def cell_width(text: str, role: str, style: str) -> int:
    return width(text) + (2 if style == "badge" and is_badge(role) and text.strip() else 0)


def col_widths(items: list[Item], headers: list[str] | None, style: str, w: int, *, goal_titles=False) -> list[int] | None:
    """열 너비는 최대 32칸. 목표 역할이 붙은 세션은 제목도 읽히도록 56칸까지 쓴다."""
    rows = [it.cells for it in items if it.cells]
    if not rows:
        return None
    n = max(len(r) for r in rows)
    widths = []
    for i in range(n - 1):
        cand = [cell_width(r[i][0], r[i][1], style) for r in rows if i < len(r)]
        if headers and i < len(headers):
            cand.append(width(headers[i]))
        widths.append(min(56 if goal_titles and i == 2 else 32, max(cand, default=0)))
    widths.append(max(1, w - sum(widths) - (n - 1)))
    return widths


def priority_widths(section: Section, style: str, w: int) -> list[int] | None:
    """Give the main text the remaining width, adding metadata while it leaves room for a preview."""
    rows = [item.cells for item in section.items if item.cells]
    if not rows or w < 2:
        return None
    def natural_width(i: int) -> int:
        natural = max(cell_width(*row[i], style) for row in rows)
        if style == "table":
            natural = max(natural, width(section.headers[i]))
        return min(32, natural)

    lead = min(natural_width(0), max(1, w - 10))
    preview = w - lead - 1
    trailing = []
    for i in range(2, len(section.headers)):
        size = natural_width(i)
        if preview - size - 1 < 24:
            break
        trailing.append(size)
        preview -= size + 1
    return [lead, preview, *trailing]


def narrow_messages(section: Section, style: str, w: int) -> tuple[list[Item], list[str], list[int] | None]:
    """시각 열까지 들어가지 않는 폭이면 방향·종류를 빼고 시각을 넣음. 보낸 쪽 → 받는 쪽도 안 들어가는 폭이면 그것도 뺌
    (상세에 있음)."""
    widths = priority_widths(section, style, w)
    rows = [it.cells for it in section.items if it.cells]
    if not widths or len(widths) > 4:
        return section.items, section.headers, widths
    clock = max([cell_width(*row[4], style) for row in rows] + [width(section.headers[4]) if style == "table" else 0])
    for keep, trailing, least in (((0, 1, 2, 4), [*widths[2:3], clock], 18), ((0, 1, 4), [clock], 16)):
        preview = w - widths[0] - sum(trailing) - len(trailing) - 1
        if len(trailing) == len(keep) - 2 and preview >= least:
            items = [Item(it.text, it.kind, it.ref, it.bold, [it.cells[i] for i in keep], it.sub, it.sep) if it.cells else it
                     for it in section.items]
            return items, [section.headers[i] for i in keep], [widths[0], preview, *trailing]
    return section.items, section.headers, widths


BOARD_WIDE = 104  # 할 일 목록이 이보다 좁으면 묶음 이름과 대기 이유를 따로 한 줄씩 그림


def board_widths(items: list[Item], headers: list[str] | None, style: str, w: int) -> list[int] | None:
    """넓은 할 일 목록: 대기 이유까지 다 보이게 두고 남는 폭을 제목에."""
    widths = col_widths(items, headers, style, w)
    if not widths or len(widths) < 6:
        return widths
    flag = max((cell_width(*it.cells[5], style) for it in items if it.cells), default=0)
    widths[5] = min(32, max(flag, width(headers[5]) if headers else 0))
    widths[2] = max(1, w - sum(widths) + widths[2] - 5)
    return widths


def narrow_board(items: list[Item], w: int) -> tuple[list[Item], list[str]]:
    """좁은 할 일 목록: 한 줄은 번호·제목·마지막, 아랫줄은 대기 이유부터. 담당 세션은 상세에 있음 (목표 담당 표시만 남김)."""
    result = []
    for it in items:
        if not it.cells:
            result.append(it)
            continue
        _, number, title, owner, last, flag = it.cells
        lead = owner[0].split(" · ")[0] if owner[0].startswith("◆") else ""
        cells = [number, title] + ([last] if w >= 48 else [])
        result.append(Item(it.text, it.kind, it.ref, it.bold, cells, " · ".join(filter(None, (flag[0], lead, it.ask or it.sub))) or None,
                           it.sep, group=it.group))
    return result, [t("번호"), t("제목")] + ([t("마지막")] if w >= 48 else [])


def narrow_sessions(items: list[Item], w: int) -> tuple[list[Item], list[str]]:
    """좁은 세션 목록: 제목이 먼저, 폭이 되면 에이전트·마지막, 더 되면 worktree. ID·버전·환경은 상세에 있음."""
    keep = (1, 5) if w >= 48 else ()
    if w >= 72 and any(it.cells and it.cells[6][0] != "-" for it in items):
        keep += (6,)
    result = [Item(it.text, it.kind, it.ref, it.bold, [(it.brief or it.cells[2][0], it.cells[2][1])]
                   + [(fit(it.cells[i][0], 20), it.cells[i][1]) if i == 6 else it.cells[i] for i in keep],
                   it.ask or it.sub, it.sep) if it.cells else it for it in items]
    return result, [t("제목")] + ([t("에이전트"), t("마지막"), t("worktree")][:len(keep)])


def narrow_widths(items: list[Item], headers: list[str], style: str, w: int, flex: int = 1) -> list[int] | None:
    rows = [it.cells for it in items if it.cells]
    if not rows:
        return None
    sizes = [max(width(headers[i]) if style == "table" else 0, *(cell_width(*row[i], style) for row in rows))
             for i in range(len(headers))]
    sizes[flex] = max(1, w - sum(sizes) + sizes[flex] - len(sizes) + 1)
    return sizes


def put_cells(stdscr, y, x, w, cells, style, widths=None, sep=" ", base=0, plain=False) -> None:
    """열 하나씩 역할 색으로 그림. 배지 스타일은 배지 역할을 칩으로. plain 이면(선택 줄) 색 없이 base 만."""
    if not cells:
        return
    end = x + w
    for i, (text, role) in enumerate(cells):
        if x >= end:
            break
        if widths is None and not text:
            continue
        room = end - x
        if widths is not None:
            room = min(room, widths[i] if i < len(widths) else room)
        if style == "badge" and is_badge(role) and text.strip() and not plain:
            nx = put(stdscr, y, x, f" {text} ", chip_attr(role), room)
        else:
            nx = put(stdscr, y, x, text, base | (0 if plain else role_attr(role)), room)
        if widths is not None:
            nx = put(stdscr, y, nx, " " * (x + room - nx), base, x + room - nx)
        if i < len(cells) - 1:
            x = put(stdscr, y, nx, sep, base | (0 if plain or not sep.strip() else role_attr("muted")), end - nx)
        else:
            x = nx


def draw_item(stdscr, y, x, w, item: Item, style: str, widths, selected: bool) -> None:
    """선택 줄은 왼쪽에 강조 막대 + 선택색 배경."""
    if selected:
        base = sel_attr()
        put(stdscr, y, x - 1, "▎", role_attr("accent"), 1)
        put(stdscr, y, x, " " * w, base, w)
    else:
        base = curses.A_BOLD if item.bold else 0
    if item.cells:
        put_cells(stdscr, y, x, w, item.cells, style, widths if widths else None, sep=item.sep, base=base, plain=selected)
    else:
        attr = base | (role_attr("accent") if item.bold and not selected else 0)
        put(stdscr, y, x, item.text, attr, w)


def draw_banner(stdscr, y, x, w, meta: dict, face: str) -> None:
    """두 줄 배너.
    1줄: ◆ stoner 칩 · 오늘 요약(report 를 껐으면 설명) ……… 마스코트 · 시각
    2줄: 현황 칩들 (값이 있으면 뜻 색, 없으면 회색) + 에이전트별 세션 수"""
    nx = put(stdscr, y, x, " ◆ stoner ", chip_attr("brand"), w)
    clock = time.strftime("%H:%M")
    right = x + w - width(clock)
    put(stdscr, y, nx + 2, meta.get("today") or t("에이전트 작업 현황"), role_attr("muted"),
        max(0, right - 4 - width(face) - nx - 2))
    put(stdscr, y, right, clock, curses.A_BOLD, width(clock))
    put(stdscr, y, right - 2 - width(face), face, role_attr("brand"), width(face))
    if not meta:
        return
    now = meta.get("now") or time.time()
    stale = meta.get("last_sync") is None or now - meta["last_sync"] > 1800  # 30분 넘게 sync 안 됨
    chips = [
        (f"☐ {t('할 일')} {meta.get('tasks', 0)}", "badge" if meta.get("tasks") else "muted"),
        (f"⏸ {t('내 답 필요')} {meta.get('waiting', 0)}", "warn" if meta.get("waiting") else "muted"),
        (f"● {t('세션')} {meta['sessions']}", "ok" if meta["sessions"] else "muted"),
        (f"▤ {t('작업')} {meta['work']}", "badge" if meta["work"] else "muted"),
        (f"△ {t('확인 필요')} {meta['ask']}", "warn" if meta["ask"] else "muted"),
        (f"✉ {t('미전달')} {meta['pending']}", "warn" if meta["pending"] else "muted"),
        (f"✓ {t('허락')} {meta.get('grants', 0)}", "ok" if meta.get("grants") else "muted"),
        *([(f"⌛ {t('만료')} {meta['grants_expired']}", "warn")] if meta.get("grants_expired") else []),
        (f"⟳ sync {report.ago(meta['last_sync'], now)}", "warn" if stale else "muted"),
        *meta.get("usage", []),
    ]
    cx = x
    for text, role in chips:
        if cx + width(text) + 2 > x + w:
            break
        cx = put(stdscr, y + 1, cx, f" {text} ", chip_attr(role), x + w - cx) + 1
    # 에이전트별 세션 수는 칩 뒤에 에이전트 색 글자로
    for agent, n in sorted(meta.get("agents", {}).items(), key=lambda kv: -kv[1]):
        label = f"{agent} {n}"
        if cx + width(label) + 2 > x + w:
            break
        cx = put(stdscr, y + 1, cx + 1, label, role_attr(f"agent:{agent}") | curses.A_BOLD, x + w - cx - 1)


# ---------- 출력 ----------

def render_text(sections: list[Section], cols: int = 160) -> str:
    out = []
    for sec in sections:
        out.append(f"── {sec.title} " + "─" * max(0, cols - width(sec.title) - 4))
        for item in sec.items:
            out.append(fit(item.text, cols))
            if item.sub:
                out.append(fit(f"    └ {item.sub}", cols))
    return "\n".join(out)


def once(root: str, cols: int) -> str:
    conn = store.connect()
    try:
        return render_text(frame(conn, time.time(), root, {"세션": 12, "작업": 15, "이벤트": 10, "메시지": 8}), cols)
    finally:
        conn.close()


def same_row(before: list, index: int, after: list) -> int:
    """새로 읽은 목록에서 고르고 있던 줄의 자리. 가리키는 것(종류·ref)이 같은 줄, 없으면 같은 줄 번호.
    같은 것을 가리키는 줄이 여러 개면 그중 몇 번째였는지까지 맞춤."""
    index = max(0, min(index, len(before) - 1))
    if not after:
        return 0

    def key(line):
        return (line.kind, line.ref) if isinstance(line, Item) and line.kind and line.ref else None

    if before and (wanted := key(before[index])):
        nth = sum(key(line) == wanted for line in before[:index])
        found = [i for i, line in enumerate(after) if key(line) == wanted]
        if found:
            return found[min(nth, len(found) - 1)]
    return min(index, len(after) - 1)


class App:
    """왼쪽 탭으로 구역을 고르고, 오른쪽에서 목록 ↔ 상세 화면을 오감. 상세에서 다른 상세로 들어가면 ← 로 되돌아옴."""

    def __init__(self, root: str, interval: int):
        self.root, self.interval = root, interval
        self.notice = False  # message 가 누른 키의 결과가 아니라 저절로 뜬 안내 → 키 안내를 가리지 않음
        self.sections: list[Section] = []
        self.style = "badge"
        self.active = 1  # 0 은 요약(선택 불가)
        self.on_tabs = False  # True 면 커서가 왼쪽 탭에 있음
        self.cursor = defaultdict(int)
        self.report_lines: list[str] = []
        self.report_prev = False
        self.detail: tuple[str, list, str, str] | None = None  # (제목, 줄, kind, ref)
        self.history: list[tuple[tuple, int, int]] = []  # 상세 → 상세로 들어갈 때 이전 화면 (detail, dcursor, scroll)
        self.scroll = 0  # 상세 화면의 첫 표시 줄
        self.dcursor = 0  # 상세 화면의 선택 줄
        self.message = ""
        self.last = 0.0
        self.syncing: subprocess.Popen | None = None
        self.herdr: dict = {}
        self.cmux: dict = {}  # 세션 ID → cmux 위치 (세션 상세를 열 때 조회)
        self.orca: dict = {}  # 세션 ID → Orca 터미널 handle (세션 상세를 열 때 조회)
        self.detail_w = 0  # 상세 화면 본문 칸 폭 (그릴 때 정해짐, 메모 본문 접기에 씀)
        self.compose: dict | None = None  # 보내기 입력창 {sid, text, mode}
        self.run_armed: tuple | None = None  # 실행 요청 상세에서 a·x 를 한 번 누름 (키, 요청 ID, 화면의 sha256, 시각)
        self.draft_times, self.writing_since, self.told_closed = {}, 0.0, ("", 0.0)
        self.drafts = {}  # process-local, keyed by destination and assignment, never persisted
        self.kitty = False  # 터미널에 kitty 키보드 프로토콜을 켜 둔 상태인지
        self.visible: dict[int, int] = {}  # 구역별로 마지막에 그린 줄 수 (PgUp/PgDn 이동 폭)
        self.editing: str | None = None  # 편집 중인 설정 키 (lang·style·palette·prod:<레포>)
        self.config_original: str | None = None
        self.typing: str | None = None  # 운영 브랜치 이름 입력 중인 글자
        self.settings_page: str | None = None  # 설정 탭의 하위 화면 (prod = 운영 브랜치 설정)
        self.task_filter: str | None = None  # 할 일 탭에서 f 로 고른 상태 (None = 전체)
        # 위 가로 탭 (Tab·Shift-Tab): 전체 · 사용자 · 에이전트. 메시지·이벤트·메모 옆 탭에 함께 적용
        self.audience = "all"
        self.memo_filter = "open"
        self.memo_query = ""
        self.preview: tuple[str | None, list] | None = None  # 넓은 화면의 계보 미리보기 (메시지 ID, 줄)
        self.preview_shown = False  # 마지막으로 그린 메시지 목록 옆에 미리보기가 있었는지 (→ 로 들어갈 수 있는지)
        self.pfocus = False  # 커서가 계보 미리보기 안에 있음 (↑↓ 로 노드, → 로 상세)
        self.pcursor = 0  # 미리보기 안의 선택 줄
        self.prows = 10  # 미리보기에 그려지는 줄 수 (PgUp·PgDn 한 화면, draw_preview 가 맞춤)
        self.pref: tuple[str, str] | None = None  # 그 줄의 (kind, ref): 미리보기를 다시 계산해도 같은 노드에 머묾
        # 이벤트는 옆 탭 대신 할 일·세션·작업 오른쪽에 흐르는 창 (위 탭 대상자를 따름)
        self.stream = Section(t("이벤트"))
        self.task_tag: str | None = None  # 할 일 탭에서 t 로 고른 태그 (None = 전체)
        self.repaint = False  # 스타일·언어를 바꾸면 화면 전체를 다시 그림 (부분 갱신 시 한글 폭 때문에 깨짐)
        self.last_view = None  # 마지막으로 그린 화면 (바뀌면 전체를 다시 그림)
        self.pending = 0  # 미전달 메시지 수 (마스코트 표정)
        self.happy_until = 0.0  # 복사·열기·보내기 성공 뒤 잠깐 웃는 얼굴
        self.expanded: set[str] = set()  # 상세 화면에서 펼친 접이식 구역 (새 상세를 열면 다시 접힘)
        # stoner update 로 코드가 바뀌면 스스로 다시 실행 (옛 코드로 계속 돌면 DB 스키마·화면이 어긋남)
        self.code_time = stale.code_mtime()
        self.last_input = time.time()
        self.restart = False
        self.watch: sqlite3.Connection | None = None  # DB 가 바뀌었는지만 묻는 연결 (_mark)
        self.read_mark: tuple | None = None  # 마지막으로 다 읽기 직전의 표시와 시각
        self.read_at = self.settled_at = 0.0
        self._resume()

    QUIET_RELOAD = 30    # DB 가 그대로여도 이만큼(초)마다 다시 읽음: '3분 전', 기한, 프로세스 종료처럼 시간이 지나면 달라지는 것
    SETTLE_EVERY = 600   # 작업 태그를 처음부터 다시 맞추는 간격(초). 그 사이에는 최근 하루 안에 작업한 세션만

    RESUME_ENV = "STONER_TOP_RESUME"
    RESTART_IDLE = 5       # 마지막 입력 뒤 이만큼(초) 지나야 다시 실행
    RESTART_IDLE_DETAIL = 60  # 상세 화면을 보는 중이면 더 기다림 (다시 실행하면 상세는 닫힘)

    def _resume(self) -> None:
        """다시 실행 전 탭·선택을 이어받음."""
        raw = os.environ.pop(self.RESUME_ENV, None)
        if not raw:
            return
        try:
            state = json.loads(raw)
            self.active, self.on_tabs = int(state["active"]), bool(state["on_tabs"])
            self.cursor.update({int(k): int(v) for k, v in state["cursor"].items()})
            self.settings_page = state.get("settings_page")
            if state.get("audience") in AUDIENCES:
                self.audience = state["audience"]
        except (ValueError, KeyError, TypeError):
            pass

    def resume_state(self) -> str:
        return json.dumps({"active": self.active, "on_tabs": self.on_tabs, "cursor": dict(self.cursor),
                           "settings_page": self.settings_page, "audience": self.audience})

    def restart_due(self, now: float) -> bool:
        """코드가 바뀌었고 입력 중이 아니며 한동안 입력이 없음."""
        if stale.code_mtime() <= self.code_time + 1:
            return False
        busy = (self.typing is not None or self.compose is not None or bool(self.drafts) or self.editing is not None
                or (self.syncing is not None and self.syncing.poll() is None))
        idle = self.RESTART_IDLE_DETAIL if self.detail else self.RESTART_IDLE
        if busy or now - self.last_input < idle:
            self.message, self.notice = t("새 버전 받음 → 입력이 없으면 다시 실행"), True
            return False
        return True

    def _mark(self) -> tuple | None:
        """화면 내용이 바뀌면 달라지는 값. 다른 연결이 커밋할 때만 바뀌는 PRAGMA data_version 과 파일 자체(되돌리기로 갈아 끼움),
        DB 에 안 남는 도구(doctor·AI 진단)의 실행 중 표시와 결과. 모르면 None."""
        try:
            stat = os.stat(store.db_path())
            file = (stat.st_dev, stat.st_ino)
            if self.watch is None or not self.read_mark or self.read_mark[0] != file:
                if self.watch is not None:
                    self.watch.close()
                self.watch = store.connect()
            return file, self.watch.execute("PRAGMA data_version").fetchone()[0], frozenset(top_tools.RUNNING), dict(top_tools.RESULTS)
        except (OSError, sqlite3.Error):
            return None

    def refresh(self) -> None:
        """주기 갱신: 지난번 읽은 뒤 바뀐 것이 없으면 시각만 고침. 정리(AI)는 상태가 파일에 있고 초를 세므로 열려 있으면 늘 읽음."""
        mark = self._mark()
        if mark is None or mark != self.read_mark or (self.detail and self.detail[2] == "clean") or not 0 <= time.time() - self.read_at < self.QUIET_RELOAD:
            self.reload()
        else:
            self.last = time.time()

    def reload_feeds(self) -> None:
        """위 탭·거르기를 바꿨을 때: 이벤트·메시지·메모 구역만 다시 읽음 (커서는 호출한 쪽이 맞춰 둠)."""
        if not self.sections:
            return self.reload(reset_cursor=True)
        self.preview = None
        conn = store.connect()
        try:
            _, *fresh = feed_sections(conn, time.time(), self.root, {"이벤트": 0}, memo_filter=self.memo_filter,
                                      memo_query=self.memo_query, msg_audience=self.audience,
                                      memo_audience=self.audience)
            self.stream = stream_section(conn, self.root, self.audience)
        finally:
            conn.close()
        for sec in fresh:
            key = next(k for k in ("messages", "memos") if sec.meta.get(k))
            i = next((i for i, s in enumerate(self.sections) if s.meta.get(key)), None)
            if i is not None:
                self.sections[i] = sec
                self.cursor[i] = min(self.cursor[i], max(0, len(sec.items) - 1))

    def reload(self, reset_cursor: bool = False) -> None:
        self.preview = None  # 새 메시지·답장이 붙었을 수 있어 미리보기도 다시
        self.read_mark, self.read_at = self._mark(), time.time()  # 읽기 전에 남겨야 읽는 동안 바뀐 것을 다음에 다시 읽음
        whole = bool(self.sections) and not 0 <= self.read_at - self.settled_at < self.SETTLE_EVERY  # 첫 화면은 기다리지 않게
        conn = store.connect()
        try:
            self.style = store.get_setting(conn, "tui_style", "badge")
            palette = store.get_setting(conn, "palette", "terminal")
            if palette != _palette:
                apply_palette(palette)
            titles.refresh(conn)
            previous = self.sections
            # 이벤트 구역은 옆 탭으로 두지 않고 흐름 창(self.stream)으로 (frame 은 --once 출력용으로 그대로 냄)
            self.sections = [s for s in frame(conn, time.time(), self.root, {"이벤트": 0},
                                              settings_page=self.settings_page, task_filter=self.task_filter,
                                              task_tag=self.task_tag, memo_filter=self.memo_filter,
                                              memo_query=self.memo_query, msg_audience=self.audience,
                                              memo_audience=self.audience,
                                              settle_since=None if whole else self.read_at - 86400) if not s.meta.get("events")]
            if whole:
                self.settled_at = self.read_at
            self.sections[0].meta["today"] = self.today_line(conn)
            self.stream = stream_section(conn, self.root, self.audience)
            for index, before in enumerate(previous):
                keeps = before.priority_columns or any(before.meta.get(k) for k in ("sessions", "board", "work"))
                if not keeps or not before.items or (reset_cursor and index == self.active):
                    continue
                self.cursor[index] = same_row(before.items, self.cursor[index], self.sections[index].items)
            self.pending = self.sections[0].meta["pending"]
            if self.detail and self.detail[2] != "report":
                _, before, kind, ref = self.detail
                title, lines = detail(conn, kind, ref, time.time(), self.root, self.herdr, frozenset(self.expanded),
                                     self.cmux, self.detail_w, self.orca)
                self.detail = (title, lines, kind, ref)
                at = same_row(before, self.dcursor, lines)
                self.scroll = max(0, self.scroll + at - self.dcursor)  # 위에 줄이 끼어도 보던 자리 그대로
                self.dcursor = at
        finally:
            conn.close()
        self.last = time.time()

    def open_detail(self, kind: str, ref: str, push: bool = False) -> None:
        if kind == "session":
            self.herdr = adapters.herdr_agents()
            handle = None if ref in self.herdr else session_orca(ref)
            self.orca = {ref: handle} if handle else {}
            surface = None if ref in self.herdr or handle else session_surface(ref)
            self.cmux = {ref: where} if surface and (where := adapters.cmux_locate(surface)) else {}
        conn = store.connect()
        try:
            self.expanded &= {PROD_PR}  # 접이식 구역은 다시 접고, 운영 PR 만 보기는 유지
            title, lines = detail(conn, kind, ref, time.time(), self.root, self.herdr, frozenset(self.expanded),
                                     self.cmux, self.detail_w, self.orca)
        finally:
            conn.close()
        if push and self.detail:
            self.history.append((self.detail, self.dcursor, self.scroll))
        elif not push:
            self.history = []
        self.detail, self.scroll, self.dcursor = (title, lines, kind, ref), 0, 0
        if kind in LINEAGE_OF.values():  # 계보는 처음 연 노드(▶) 줄에 커서 (맨 위 범례 줄이 아니라)
            self.dcursor = next((i for i, line in enumerate(lines)
                                 if isinstance(line, Item) and line.kind and "▶" in line.text), 0)

    @staticmethod
    def today_line(conn) -> str | None:
        """상단 배너의 오늘 요약 한 줄. report 확장을 껐으면 None."""
        from datetime import date
        from stoner import digest, features
        if not features.is_enabled(conn, "report"):
            return None
        d = digest.brief(conn, date.today())
        return t("오늘 PR 머지 {m} · 새 PR {o} · 작업한 세션 {s} · handoff {h}",
                 m=d["pr_merged"], o=d["pr_opened"], s=d["sessions"], h=d["handoffs"])

    def show_report(self, kind: str, prev: bool = False) -> None:
        """Build the status report on request, without running exports, reminders or a summarizer."""
        from datetime import date
        from stoner import digest, features
        now = time.time()
        conn = store.connect()
        title = t("리포트")
        try:
            if not features.is_enabled(conn, "report"):
                lines = [features.hint("report")]
            else:
                start, end, label = digest.period(kind, date.fromtimestamp(now), prev)
                data = digest.build(conn, kind, start, end, label, now)
                if kind == "daily" and not prev:
                    data["overdue_decisions"] = tasks.overdue_decisions(conn, now)
                title, *lines = digest.render_text(data).splitlines()
                title += time.strftime("  ·  %H:%M", time.localtime(now))
        except (sqlite3.Error, ValueError):
            lines = [t("리포트를 읽을 수 없음")]
        finally:
            conn.close()
        if self.detail and self.detail[2] != "report":
            self.history.append((self.detail, self.dcursor, self.scroll))
        self.report_prev = prev
        self.report_lines = lines
        self.detail = (title, self.report_rows(), "report", kind)
        self.scroll = self.dcursor = 0

    def report_rows(self) -> list:
        rows = []
        for raw in self.report_lines:
            if not rows and not raw:
                continue
            for line in memo.wrap(raw, self.detail_w):
                rows.append(heading(line) if line and not raw.startswith((" ", "-")) else line)
        return rows

    def back(self) -> None:
        if self.history:
            self.detail, self.dcursor, self.scroll = self.history.pop()
            self.reload()
        else:
            self.detail = None

    def open_selected(self) -> None:
        item = self.selected()
        if item and item.kind == "memo_new":
            self.new_memo(item.ref or None)
            return
        if item and item.kind == "setting" and item.ref.startswith("page:"):
            self.open_settings_page(item.ref.split(":", 1)[1] or None)
            return
        if item and item.kind == "setting" and item.ref == "prod_redetect":
            conn = store.connect()
            try:
                self.message = t("운영 기준 다시 추정: 레포 {n}개", n=prod.redetect(conn))
            finally:
                conn.close()
            self.reload()
            return
        if item and item.kind == "setting" and item.ref.startswith("tool:"):
            self.run_tool(item.ref.split(":", 1)[1])
            return
        if item and item.kind == "setting" and item.ref.startswith("config_ro:"):
            key = item.ref.split(":", 1)[1]
            self.message = f"🔒 {top_config.read_only_reason(key)} · {top_config.read_only_note(key)}"
            return
        if item and item.kind == "setting" and item.ref.startswith("config:"):
            key = item.ref.split(":", 1)[1]
            conn = store.connect()
            try:
                self.config_original, value = top_config.current(conn, key)
            finally:
                conn.close()
            self.editing, self.typing = item.ref, value if value is not None else top_config.SETTINGS[key][0]
            return
        if item and item.kind == "setting" and item.ref.startswith("peer_list:"):
            self.editing = item.ref  # 목록은 바로 글자 입력 (지금 목록을 채워 둠)
            conn = store.connect()
            try:
                current = (peer.cached(conn) or {}).get(item.ref.split(":", 1)[1]) or []
            finally:
                conn.close()
            self.typing = ",".join(peer.names(current))
            return
        if item and item.kind == "setting":
            self.editing = item.ref  # 설정 편집: ←→ 로 값 바꾸고 Enter·Esc 로 끝냄
            return
        if not item or not item.kind:
            self.message = t("열 수 없는 항목")
            return
        self.open_detail(item.kind, item.ref)

    def run_tool(self, name: str) -> None:
        if name == "listen":
            _, text = top_tools.restart_listen()
            self.message = text.splitlines()[-1] if text else ""
        elif name == "doctor":
            started = top_tools.start("doctor", top_tools.doctor_report)
            self.message = t("doctor 점검 시작 · 끝나면 결과 줄이 생김") if started else t("이미 실행 중")
        else:
            conn = store.connect()
            try:
                command = top_tools.command(conn)
            except PermissionError as exc:
                self.message = str(exc)
                return
            finally:
                conn.close()
            if not command:
                self.message = t("AI 진단을 쓰려면 dispatcher 엔진의 CLI 를 설치하거나 doctor_command 를 설정하세요")
                return
            started = top_tools.start("ai", lambda: top_tools.diagnose(command, top_tools.doctor_report()))
            self.message = t("AI 진단 시작 · 끝나면 결과 줄이 생김") if started else t("이미 실행 중")
        self.reload()

    def save_config(self, key: str, value: str) -> bool:
        if not top_config.valid(key, value):
            self.message = t("저장할 수 없는 값")
            return False
        conn = store.connect()
        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                raw, _ = top_config.current(conn, key)
                if raw != self.config_original:
                    self.message = t("설정이 바뀜. 다시 열어 주세요")
                    return True
                numbered = top_config.needs_number(key, value)
                if raw != value:
                    top_config.stage(conn, key, value)
                if numbered and not store.command_approved_view(conn, key, value) and guard_exception.person_at_terminal():
                    curses.def_prog_mode()
                    curses.endwin()
                    try:
                        guard_exception.approve_at_terminal(conn, key, value)
                    finally:
                        curses.reset_prog_mode()
                        self.repaint = True
                self.message = top_config.approval_note(conn, key, value, value) or t("{key} 저장", key=key)
        finally:
            conn.close()
        return True

    def config_key(self, key: int, text: str | None) -> None:
        setting = self.editing.split(":", 1)[1]
        choices = top_config.SETTINGS[setting][1]
        if key == 27 or (key in (10, 13, curses.KEY_ENTER) and self.save_config(setting, self.typing)):
            self.typing = self.editing = self.config_original = None
            self.reload()
        elif choices and key in (curses.KEY_LEFT, curses.KEY_RIGHT):
            index = choices.index(self.typing)
            self.typing = choices[(index + (1 if key == curses.KEY_RIGHT else -1)) % len(choices)]
        elif not choices and key in (curses.KEY_BACKSPACE, 127, 8):
            self.typing = self.typing[:-1]
        elif not choices and text and text.isprintable() and len(self.typing) < top_config.TEXT_LIMIT:
            self.typing += text

    def open_settings_page(self, page: str | None) -> None:
        """설정 하위 화면 열기·닫기. 닫으면 커서는 들어갔던 줄로."""
        previous, self.settings_page = self.settings_page, page
        if page == "peer":
            self._peer_call()
        self.reload()
        items = self.sections[self.active].items
        self.cursor[self.active] = next((i for i, it in enumerate(items) if it.ref == f"page:{previous}"),
                                        1 if page else 0)

    def _peer_call(self, fn=None) -> None:
        """relay 의 받는 사람 정책 읽기(fn 없음)·고치기. 실패는 아래 줄 알림으로."""
        from stoner.channels import ChannelError
        from stoner.channels.slack import relay as slack_relay
        conn = store.connect()
        try:
            ch = slack_relay.from_settings(conn)
            policy = fn(conn, ch) if fn else peer.sync_policy(conn, ch)
            if fn:
                self.message = t("받기 정책: {v}", v=f"{policy['mode']} · {peer.label(policy)}")
        except (ChannelError, OSError) as e:
            self.message = t("relay 서버에서 정책을 못 읽음: {err}", err=e)
        finally:
            conn.close()

    def change_setting(self, key: str, step: int = 1) -> None:
        """설정값을 다음(step=1)·이전(step=-1) 값으로. 저장 후 화면 전체를 다시 그림."""
        def shift(options, current):
            return options[(options.index(current) + step) % len(options) if current in options else 0]

        conn = store.connect()
        try:
            if key == "peer_mode":
                current = (peer.cached(conn) or {}).get("mode") or "blacklist"
                self._peer_call(lambda c, ch: peer.sync_policy(c, ch, mode=shift(peer.MODES, current)))
            elif key.startswith("prod:"):
                repo = key.split(":", 1)[1]
                current = prod.rules(conn).get(repo, prod.NONE)
                value = shift(prod.choices(prod.repo_paths(conn).get(repo, ""), current), current)
                prod.save(conn, {repo: value})
                self.message = t("운영 기준 {repo}: {v}", repo=repo, v=prod.label(value))
            elif key == "lang":
                value = shift(i18n.LANGS, i18n.lang())
                i18n.set_lang(conn, value)
                self.message = t("언어: {v}", v=t(LANG_LABELS[value]))
            elif key == "palette":
                value = shift(PALETTE_ORDER, store.get_setting(conn, "palette", "terminal"))
                with conn:
                    store.set_setting(conn, "palette", value)
                self.message = t("팔레트: {v}", v=t(PALETTES[value]["label"]))
            else:
                value = shift(STYLES, store.get_setting(conn, "tui_style", "badge"))
                with conn:
                    store.set_setting(conn, "tui_style", value)
                self.message = t("TUI 스타일: {v}", v=t(STYLE_LABELS[value]))
        finally:
            conn.close()
        self.repaint = True
        self.reload()

    def selected(self) -> Item | None:
        sec = self.sections[self.active] if self.active < len(self.sections) else None
        if not sec or not sec.items:
            return None
        self.cursor[self.active] = min(self.cursor[self.active], len(sec.items) - 1)
        return sec.items[self.cursor[self.active]]

    def memo_key(self, raw: int | str) -> None:
        """메모 레터박스의 키. 커서(pos) 위치에 넣고 지우며, 화살표·Home/End 로 커서를 옮김."""
        c = self.compose
        text, pos = c["text"], c.get("pos", len(c["text"]))
        key = ESC_KEYS.get(raw, raw) if isinstance(raw, str) else raw
        start = text.rfind("\n", 0, pos) + 1  # 지금 줄의 처음
        end = text.find("\n", pos)
        end = len(text) if end < 0 else end
        if raw in NEWLINE_SEQS:
            if c["mode"] == "memo":
                text, pos = text[:pos] + "\n" + text[pos:], pos + 1
        elif raw in WORD_DELETE_SEQS or raw in LINE_DELETE_SEQS:
            before = (delete_word if raw in WORD_DELETE_SEQS else delete_line)(text[:pos])
            text, pos = before + text[pos:], len(before)
        elif raw in CANCEL_SEQS:
            self.compose = None
            self.message = t("메모 검색 취소" if c["mode"] == "memo_search" else "메모 취소")
            return
        elif key == curses.KEY_LEFT:
            pos = max(0, pos - 1)
        elif key == curses.KEY_RIGHT:
            pos = min(len(text), pos + 1)
        elif key == curses.KEY_HOME:
            pos = start
        elif key == curses.KEY_END:
            pos = end
        elif key in (curses.KEY_UP, curses.KEY_DOWN):  # 같은 칸 위치로 윗줄·아랫줄
            col = pos - start
            if key == curses.KEY_UP and start > 0:
                prev = text.rfind("\n", 0, start - 1) + 1
                pos = min(prev + col, start - 1)
            elif key == curses.KEY_DOWN and end < len(text):
                nxt_end = text.find("\n", end + 1)
                pos = min(end + 1 + col, len(text) if nxt_end < 0 else nxt_end)
        elif raw in ("\n", "\r", curses.KEY_ENTER):
            self.send_compose()
            return
        elif raw in ("\x7f", "\b", curses.KEY_BACKSPACE):
            if pos:
                text, pos = text[:pos - 1] + text[pos:], pos - 1
        elif key == curses.KEY_DC or raw == "\x1b[3~":
            text = text[:pos] + text[pos + 1:]
        elif isinstance(raw, str) and raw.startswith("\x1b"):
            pass
        elif isinstance(raw, str) and raw.isprintable():
            text, pos = text[:pos] + raw + text[pos:], pos + len(raw)
        c["text"], c["pos"] = text, pos

    def compose_key(self, raw: int | str) -> None:
        """입력창이 열려 있을 때의 키. 한글을 그대로 받아야 하므로 normalize_key 를 거치지 않음."""
        c = self.compose
        # Bracketed paste: line breaks and tabs are text, never send or switch to terminal input.
        if raw == "\x1b[200~":
            c["paste"] = []
            return
        if "paste" in c:
            if raw == "\x1b[201~":
                pasted = "".join(c.pop("paste")).replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
                if c["mode"] == "memo_search":
                    pasted = pasted.replace("\n", " ")
                pos = c.get("pos", len(c["text"]))
                c["text"] = c["text"][:pos] + pasted + c["text"][pos:]
                if "pos" in c:
                    c["pos"] += len(pasted)
            elif isinstance(raw, str) and (raw.isprintable() or raw in ("\r", "\n", "\t")):
                c["paste"].append(raw)
            return
        if c["mode"] in {"memo", "memo_search"}:
            self.memo_key(raw)
            return
        if raw in NEWLINE_SEQS:
            c["text"] += "\n"
        elif raw in WORD_DELETE_SEQS:
            c["text"] = delete_word(c["text"])
        elif raw in LINE_DELETE_SEQS:
            c["text"] = delete_line(c["text"])
        elif raw in CANCEL_SEQS:
            if c["text"]:
                self.drafts[self.draft_key(c)], self.draft_times[self.draft_key(c)] = c["text"], self.writing_since
            self.compose, self.message = None, t("초안 보관") if c["text"] else t("보내기 취소")
        elif isinstance(raw, str) and raw.startswith("\x1b"):
            pass  # 그 밖의 키 시퀀스는 무시
        elif raw in ("\n", "\r", curses.KEY_ENTER):
            self.send_compose()
        elif raw == "\t" and c["mode"] != "memo":
            c["mode"] = "herdr" if c["mode"] == "stoner" else "stoner"
        elif raw in ("\x7f", "\b", curses.KEY_BACKSPACE):
            c["text"] = c["text"][:-1]
        elif isinstance(raw, str) and raw.isprintable():
            c["text"] += raw

    def prompted(self, conn, sid: str, text: str) -> bool:
        """Whether a permission prompt was open while this was written, unless the notice about it was already shown for these words
        and no other prompt came since."""
        told, at = self.told_closed
        return (text != told or top_message.prompt_after(conn, sid, at)) and top_message.prompted_since(conn, sid, self.writing_since)

    def sure(self, conn, sid: str, text: str) -> bool:
        """Whether the user was asked about these words, and no other prompt came since."""
        told, at = self.told_closed
        return text == told and not top_message.prompt_after(conn, sid, at)

    def send_compose(self) -> None:
        c = self.compose
        text = c["text"].strip()
        if text and text == self.told_closed[0] and time.time() - self.told_closed[1] < 1:
            self.told_closed = (text, time.time())  # a double press is not a second thought, nor is a key that is held
            return
        if c["mode"] == "memo_search":
            self.memo_query, self.compose = text, None
            self.cursor[self.active] = 0
            self.reload(reset_cursor=True)
            items = self.sections[self.active].items  # 첫 메모로 ('＋ 새 메모' 줄이 없는 '승인' 거르기에서도)
            self.cursor[self.active] = next((i for i, it in enumerate(items) if it.kind == "memo"), 0)
            return
        if not text:
            self.message = t("빈 메모") if c["mode"] == "memo" else t("빈 메시지")
            return
        if c["mode"] == "memo":
            conn = store.connect()
            try:
                if c.get("edit"):
                    mid = memo.edit(conn, c["edit"], text, origin=memo_origin()).id
                else:
                    mid = memo.add(conn, text, time.time(), ticket=c["unit"], origin=memo_origin())
            except ValueError as e:  # [APPROVED] 머리표인데 사용자 메시지 근거가 없음 등
                self.message = str(e)
                return
            finally:
                conn.close()
            self.message = t("메모 #{id} 고침", id=mid) if c.get("edit") else t("메모 #{id} 남김", id=mid)
        else:
            conn = store.connect()
            try:
                if c["mode"] == "stoner":
                    with conn:
                        mid, wake = top_message.send(conn, c["sid"], text, time.time(), subject=text[:40],
                                                     reply_to=c.get("reply_to"), bound=c.get("binding"), quote=c.get("quote"),
                                                     prompted=self.prompted(conn, c["sid"], text), sure=self.sure(conn, c["sid"], text))
                    answered = conn.execute("SELECT json_extract(payload, '$.answered.task') FROM event_log WHERE kind = 'top_message' "
                                            "AND summary = ? ORDER BY rowid DESC LIMIT 1", (mid,)).fetchone()[0]
                else:
                    from stoner import guard
                    sid = c["sid"]
                    top_message.check(conn, sid, c.get("reply_to"), c.get("binding"), c.get("quote"))
                    if guard.is_dispatcher(conn, sid) or guard.guarded(conn, sid) or conn.execute(
                        "SELECT 1 FROM session_wait WHERE session_id=? AND reason IN ('permission','question') "
                        "AND cleared_at IS NULL", (sid,),
                    ).fetchone():
                        self.message = t("확인 대기·보호 세션에는 직접 입력할 수 없음")
                        return
                    top_message.check_decision(conn, sid, text, self.prompted(conn, sid, text), self.sure(conn, sid, text))
            except top_message.PromptClosed:
                self.told_closed = (text, time.time())  # the same words again are a message
                self.message = t("확인창이 닫혀 보내지 않음 · 다시 보내면 메시지로 감 · 초안 유지")
                return
            except top_message.MaybeDecision:
                self.told_closed = (text, time.time())
                self.message = t("보내지 않음 · 허용·거부라면 확인창에서 답하세요 · 할 말이면 한 번 더 보내기 · 초안 유지")
                return
            except top_message.DecideInPrompt:
                self.told_closed = ("", 0.0)
                self.message = t("허용·거부는 메시지로 보낼 수 없음 · 확인창에서 답하세요 · 초안 유지")
                return
            except top_message.StaleTarget:
                self.message = t("대상 변경 또는 종료 · 전송 안 함 · 초안 유지")
                return
            except (sqlite3.Error, ValueError):
                self.message = t("저장 실패 · 초안 유지")
                return
            finally:
                conn.close()
            if c["mode"] == "stoner":
                if wake:
                    adapters.deliver_later(c["sid"])
                # 질문에 답한 것은 목록이 읽음·다시 시작을 보여 줌 (tasks.answer_label)
                self.message = t("답 보냄 · 읽으면 할 일 목록에 표시됨") if answered else \
                    t("#{mid} 보냄 · 우편함 저장, 수신 미확인", mid=mid)
        if c["mode"] == "herdr":
            info = adapters.herdr_agents().get(c["sid"])
            handle = None if info else session_orca(c["sid"])
            if handle:  # 확인 창이 화면에 보이면 remote.type_in 이 안 보냄
                from stoner import remote
                if not remote.type_in(adapters.Term("orca", handle), text):
                    self.message = t("Orca 입력 실패 (확인 창이 열려 있을 수 있음)")
                    return
                self.message = t("{pane} 에 직접 입력함", pane=handle)
            elif not info:
                self.message = t("herdr·Orca 밖 세션이라 직접 입력 불가 — Tab 으로 stoner 메시지로 바꿔서 보내기")
                return
            else:
                r = subprocess.run(["herdr", "agent", "prompt", info["pane_id"], text], capture_output=True, text=True)
                if r.returncode != 0:
                    self.message = t("입력 실패: {err}", err=r.stderr.strip()[:60])
                    return
                self.message = t("{pane} 에 직접 입력함", pane=info["pane_id"])
        self.compose = None
        self.cheer()
        self.reload()

    def target(self) -> tuple[str | None, str | None]:
        """g·c·Enter 가 적용될 대상: 상세 화면에서 대상이 있는 줄(PR·세션) → 상세 화면 항목 → 목록 선택 항목 순."""
        line = self.detail_line()
        if line and line.kind in ("pr", "session", "open_session"):
            return ("session" if line.kind == "open_session" else line.kind), line.ref
        item = self.selected()
        kind, ref = self.detail[2:] if self.detail else (item.kind, item.ref) if item else (None, None)
        if kind == "task":  # 할 일의 g·c 는 맡은 세션 대상
            conn = store.connect()
            try:
                task = tasks.get(conn, int(ref))
            finally:
                conn.close()
            return ("session", task.owner) if task and task.owner else ("task", ref)
        return kind, ref

    def detail_line(self) -> Item | None:
        if not self.detail or not self.detail[1]:
            return None
        self.dcursor = min(self.dcursor, len(self.detail[1]) - 1)
        line = self.detail[1][self.dcursor]
        return line if isinstance(line, Item) else None

    def cheer(self) -> None:
        if not any(word in self.message for word in ("실패", "불가", "없음", "failed", "cannot", "nothing")):
            self.happy_until = time.time() + 2.5

    @staticmethod
    def draft_key(c):
        bound = c.get("binding", {})
        return (c["sid"], c.get("reply_to"), bound.get("task"), bound.get("epoch"), bound.get("question"), c.get("quote"))

    def message_session(self, sid, **extra):
        if not extra:
            conn = store.connect()
            try:
                marks = ",".join("?" for _ in tasks.OPEN_STATES)
                owned = conn.execute(f"SELECT id FROM task WHERE owner=? AND state IN ({marks}) LIMIT 2",
                                     (sid, *tasks.OPEN_STATES)).fetchall()
                if len(owned) == 1 and (task := tasks.get(conn, owned[0][0])) and task.owner == sid:
                    extra = {"reply_to": task.handoff_id, "binding": top_message.binding(conn, task)}
            finally:
                conn.close()
        c = {"sid": sid, "text": "", "mode": "stoner", **extra}
        c["text"] = self.drafts.pop(self.draft_key(c), "")
        # A bare yes is not sent when a permission prompt was open at any time while it was written.
        self.writing_since, self.told_closed = self.draft_times.pop(self.draft_key(c), time.time()), ("", 0.0)
        self.compose = c

    def reply_message(self, mid):
        conn = store.connect()
        try:
            sid = top_message.quote_target(conn, mid)
        finally:
            conn.close()
        if sid:
            self.message_session(sid, quote=mid)
        else:
            self.message = t("이 메시지는 세션에 답장할 수 없음")

    def message_task(self) -> None:
        """할 일 → 맡은 세션에 메시지 (원 handoff 에 이어서). 맡은 세션이 없거나 끝났으면 이유만."""
        item = self.selected()
        kind, ref = self.detail[2:] if self.detail else (item.kind, item.ref) if item else (None, None)
        if kind != "task":
            self.message = t("할 일 줄에서 m")
            return
        conn = store.connect()
        try:
            task = tasks.get(conn, int(ref))
            session = top_message.live(conn, task.owner) if task and task.owner else None
            bound = top_message.binding(conn, task) if session else None
        finally:
            conn.close()
        if not task or not task.owner:
            self.message = t("맡은 세션 없음 → 보낼 곳 없음")
        elif not session:
            self.message = t("맡은 세션이 끝남 → 보낼 수 없음")
        elif task.state in tasks.DONE_STATES:
            self.message = t("대상 변경 또는 종료 · 전송 안 함 · 초안 유지")
        else:
            self.message_session(task.owner, reply_to=task.handoff_id, binding=bound)

    def go(self) -> None:
        kind, ref = self.target()
        if kind == "pr":
            self.message = open_url(ref)
        elif kind == "session":
            herdr = adapters.herdr_agents()
            self.message = focus_session(ref, herdr, session_surface(ref), None if ref in herdr else session_orca(ref))
        elif kind == "unit":
            self.message = open_ticket(ref)
        elif kind == "task":
            self.message = t("맡은 세션 없음")
        else:
            self.message = t("이동할 대상 없음")
        self.cheer()

    def copy_target(self) -> None:
        kind, ref = self.target()
        if kind in ("pr", "session"):
            self.message = copy(ref)
        elif kind == "unit":
            url = ticket_url(ref)
            self.message = copy(url) if url else t("티켓 없는 작업")
        elif kind == "task":
            self.message = t("맡은 세션 없음")
        else:
            self.message = t("복사할 대상 없음")
        self.cheer()

    def move(self, delta: int) -> None:
        """한 칸 이동. 구역 끝을 넘으면 옆 구역으로 넘어감 (요약 구역 0 은 건너뜀)."""
        cur = self.cursor[self.active] + delta
        if cur >= len(self.sections[self.active].items):
            if self.active < len(self.sections) - 1:
                self.active += 1
                self.cursor[self.active] = 0
        elif cur < 0:
            if self.active > 1:
                self.active -= 1
                self.cursor[self.active] = len(self.sections[self.active].items) - 1
        else:
            self.cursor[self.active] = cur

    def page(self, direction: int, rows: int) -> None:
        """탭 안에서 한 화면씩. 탭 끝(처음)에서는 그대로 — 다른 탭으로 넘어가지 않음 (탭 이동은 [ ]·←)."""
        n = len(self.sections[self.active].items)
        cur = self.cursor[self.active]
        step = max(1, self.visible.get(self.active, rows // 2) - 1)
        self.cursor[self.active] = max(0, min(n - 1, cur + direction * step))

    def handle(self, key: int, rows: int, *, text: str | None = None) -> bool:
        """False 면 종료."""
        self.notice = False
        if self.typing is not None and self.editing.startswith("config:"):
            if text is None and 32 <= key <= 0x10FFFF and not curses.KEY_MIN <= key <= curses.KEY_MAX:
                text = chr(key)
            if text and text.isprintable():
                key = -1
            self.config_key(key, text)
            return True
        if self.typing is not None:  # 운영 브랜치 이름·사람 간 메시지 목록 직접 입력
            if key in (10, 13, curses.KEY_ENTER) and self.editing and self.editing.startswith("peer_list:"):
                which = self.editing.split(":", 1)[1]
                refs = [r.strip() for r in self.typing.split(",") if r.strip()]
                self._peer_call(lambda c, ch: peer.set_list(c, ch, which, refs))
                self.typing = self.editing = None
                self.reload()
            elif key in (10, 13, curses.KEY_ENTER):
                name = self.typing.strip()
                if name:
                    conn = store.connect()
                    try:
                        repo = self.editing.split(":", 1)[1]
                        prod.save(conn, {repo: name})
                        self.message = t("운영 기준 {repo}: {v}", repo=repo, v=name)
                    finally:
                        conn.close()
                    self.reload()
                self.typing = None
            elif key == 27:
                self.typing = None
                if (self.editing or "").startswith("peer_list:"):
                    self.editing = None
            elif key in (curses.KEY_BACKSPACE, 127, 8):
                self.typing = self.typing[:-1]
            elif 32 < key < 127:
                self.typing += chr(key)
            return True
        key = KEY_ALIASES.get(key, key)
        reporting = self.detail and self.detail[2] == "report"
        if key == ord("R") and not self.editing:
            if reporting:
                self.back()
            else:
                self.show_report("daily")
            return True
        if reporting and key in (9, ord("["), ord("]"), ord("r")):
            period = self.detail[3]
            if key == 9:
                period = "weekly" if period == "daily" else "daily"
            prev = self.report_prev if key in (9, ord("r")) else key == ord("[")
            self.show_report(period, prev)
            return True
        if self.detail:
            if key in (27, curses.KEY_LEFT, curses.KEY_BACKSPACE, 127, ord("h")):
                self.back()
                return True
            if key == ord("q"):
                return False
            if key == ord("p"):
                self.change_setting("palette")
                return True
            last = max(0, len(self.detail[1]) - 1)
            line = self.detail_line()
            if self.detail[2] == "clean":
                from stoner import top_clean
                if top_clean.tui_key(self, key, line):
                    return True
            if self.detail[2] == "run":
                from stoner import top_run
                if top_run.tui_key(self, key):
                    return True
            if key in (curses.KEY_DOWN, ord("j")):
                self.dcursor = min(last, self.dcursor + 1)
            elif key in (curses.KEY_UP, ord("k")):
                self.dcursor = max(0, self.dcursor - 1)
            elif key in (curses.KEY_NPAGE, ord(" ")):
                self.dcursor = jump_section(self.detail[1], self.dcursor, 1)
            elif key == curses.KEY_PPAGE:
                self.dcursor = jump_section(self.detail[1], self.dcursor, -1)
            elif key == curses.KEY_HOME:
                self.dcursor = 0
            elif key == curses.KEY_END:
                self.dcursor = last
            elif key in (10, 13, curses.KEY_ENTER, curses.KEY_RIGHT, ord("l")) and line and line.kind == "fold":
                self.expanded ^= {line.ref}
                self.reload()
            elif key in (10, 13, curses.KEY_ENTER, curses.KEY_RIGHT, ord("l")) and line and line.kind == "memo":
                self.open_detail("memo", line.ref, push=True)
            elif (key in (10, 13, curses.KEY_ENTER) and line and line.kind == "memo_new") or \
                    (key == ord("n") and self.detail[2] == "unit"):
                self.new_memo(self.detail[3])
            elif key == ord("x") and (self.detail[2] == "memo" or (line and line.kind == "memo")):
                self.toggle_memo(self.detail[3] if self.detail[2] == "memo" else line.ref)
            elif key == ord("e") and (self.detail[2] == "memo" or (line and line.kind == "memo")):
                self.edit_memo(line.ref if line and line.kind == "memo" else self.detail[3])
            elif key == ord("m") and self.detail[2] == "task":
                self.message_task()
            elif key == ord("m") and self.detail[2] == "session":
                self.message_session(self.detail[3])
            elif key == ord("m") and self.detail[2] == "message":
                self.reply_message(self.detail[3])
            elif key == ord("m") and line and line.kind in ("session", "open_session"):  # 작업 상세의 세션 줄
                self.message_session(line.ref)
            elif key in (10, 13, curses.KEY_ENTER, curses.KEY_RIGHT, ord("l")) and line and line.kind in ("message", "event", "goal"):
                self.open_detail(line.kind, line.ref, push=True)
            elif key == ord("t") and (target := self.lineage_target(line)):
                self.open_detail(*target, push=True)
            elif key in (10, 13, curses.KEY_ENTER, curses.KEY_RIGHT, ord("l")) and line and line.kind in ("open_session", "open_unit", "open_task"):
                self.open_detail(line.kind.removeprefix("open_"), line.ref, push=True)
            elif key in (10, 13, curses.KEY_ENTER) and line and line.kind == "mermaid":
                try:
                    self.message = open_url(str(top_docs.mermaid_page(line.ref)))
                except OSError as e:  # 디스크 가득 참·권한 없음
                    self.message = t("그림 파일을 만들지 못함: {err}", err=e.strerror or e)
            elif key in (10, 13, curses.KEY_ENTER):
                if line and line.kind in ("pr", "session"):
                    self.go()
                elif line and line.kind == "compose":
                    self.message_session(line.ref)
            elif key == ord("g"):
                self.go()
            elif key == ord("c"):
                self.copy_target()
            else:
                self.unused(key)
            return True
        if key == ord("q"):
            return False
        if self.editing:
            if key == ord("i") and self.editing.startswith("prod:"):
                self.typing = ""
                return True
            if key in (curses.KEY_LEFT, ord("h")):
                self.change_setting(self.editing, -1)
            elif key in (curses.KEY_RIGHT, ord("l"), ord(" ")):
                self.change_setting(self.editing, 1)
            elif key in (27, 10, 13, curses.KEY_ENTER):
                self.editing = None
            elif key in (curses.KEY_UP, curses.KEY_DOWN, ord("j"), ord("k")):
                self.editing = None
                self.move(1 if key in (curses.KEY_DOWN, ord("j")) else -1)
            return True
        last = len(self.sections) - 1
        if self.pfocus and self.preview_key(key):
            return True
        self.pfocus = False  # 미리보기 밖의 키(Tab·[ ]·q …)는 목록으로 돌아와서 처리
        if key == ord("p"):
            self.change_setting("palette")
        elif key in (9, curses.KEY_BTAB):  # Tab·Shift-Tab: 위 가로 탭 (전체 · 사용자 · 에이전트)
            step = 1 if key == 9 else -1
            self.audience = AUDIENCES[(AUDIENCES.index(self.audience) + step) % len(AUDIENCES)]
            for i, sec in enumerate(self.sections):
                if sec.meta.get("messages") or sec.meta.get("events") or sec.meta.get("memos"):
                    self.cursor[i] = 0
            self.reload_feeds()
        elif key == ord("]"):  # 옆 탭 (위아래) 다음·이전
            self.active = self.active % last + 1
        elif key == ord("["):
            self.active = (self.active - 2) % last + 1
        elif self.on_tabs:
            if key in (curses.KEY_DOWN, ord("j")):
                self.active = min(last, self.active + 1)
            elif key in (curses.KEY_UP, ord("k")):
                self.active = max(1, self.active - 1)
            elif key in (curses.KEY_NPAGE, curses.KEY_END):  # 탭은 몇 개 안 되므로 PgDn·End 는 마지막 탭
                self.active = last
            elif key in (curses.KEY_PPAGE, curses.KEY_HOME):
                self.active = 1
            elif key in (curses.KEY_RIGHT, ord("l"), 10, 13, curses.KEY_ENTER):
                self.on_tabs = False
            else:
                self.unused(key)
        elif key in (curses.KEY_LEFT, ord("h"), 27) and self.settings_page \
                and self.sections[self.active].tab == t("설정"):
            # 하위 화면에서는 ←·Esc 가 한 단계 위로 (주제 → Stoner 설정 → 설정)
            self.open_settings_page("config" if self.settings_page.startswith("config:") else None)
        elif key in (curses.KEY_LEFT, ord("h")):
            self.on_tabs = True
        elif key in (curses.KEY_DOWN, ord("j")):
            self.move(1)
        elif key in (curses.KEY_UP, ord("k")):
            self.move(-1)
        elif key == curses.KEY_NPAGE:
            self.page(1, rows)
        elif key == curses.KEY_PPAGE:
            self.page(-1, rows)
        elif key == curses.KEY_HOME:
            self.cursor[self.active] = 0
        elif key == curses.KEY_END:
            self.cursor[self.active] = max(0, len(self.sections[self.active].items) - 1)
        elif key in (curses.KEY_RIGHT, ord("l")) and self.preview_shown and self.selected() \
                and self.selected().kind == "message":
            self.enter_preview()  # 넓은 메시지 탭: → 는 계보 미리보기로 (Enter 는 바로 상세)
        elif key in (10, 13, curses.KEY_ENTER, curses.KEY_RIGHT, ord("l"), ord(" ")):
            if key != ord(" ") or (self.selected() and self.selected().kind == "setting"):
                self.open_selected()
        elif key == ord("g"):
            self.go()
        elif key == ord("c"):
            self.copy_target()
        elif key == ord("C"):  # 정리(AI): 처음이면 미리보기를 백그라운드로 시작
            from stoner import top_clean
            self.clean_confirm = False
            if not top_clean.status():
                top_clean.start(self.root)
            self.open_detail("clean", "")
        elif key == ord("x") and self.selected() and self.selected().kind == "memo":
            self.toggle_memo(self.selected().ref)
        elif key == ord("e") and self.selected() and self.selected().kind == "memo":
            self.edit_memo(self.selected().ref)
        elif key == ord("n") and self.sections[self.active].meta.get("memos") and self.memo_filter != "approved":
            self.new_memo(None)
        elif key == ord("/") and self.sections[self.active].meta.get("memos"):
            self.compose = {"text": self.memo_query, "mode": "memo_search"}
        elif key == ord("f") and self.sections[self.active].meta.get("memos"):
            self.memo_filter = MEMO_FILTERS[(MEMO_FILTERS.index(self.memo_filter) + 1) % len(MEMO_FILTERS)]
            self.cursor[self.active] = 0
            self.reload_feeds()
        elif key == ord("t") and self.selected() and self.selected().kind in LINEAGE_OF:
            self.open_detail(LINEAGE_OF[self.selected().kind], self.selected().ref)
        elif key == ord("f") and self.sections[self.active].meta.get("board"):
            self.task_filter = TASK_FILTERS[(TASK_FILTERS.index(self.task_filter) + 1) % len(TASK_FILTERS)]
            self.cursor[self.active] = 0
            self.reload()
        elif key == ord("m") and self.sections[self.active].meta.get("board"):
            self.message_task()
        elif key == ord("m") and self.selected() and self.selected().kind == "session":
            self.message_session(self.selected().ref)
        elif key == ord("m") and self.selected() and self.selected().kind == "message":
            self.reply_message(self.selected().ref)
        elif key == ord("t") and self.sections[self.active].meta.get("board"):
            conn = store.connect()
            try:
                names = [None, *task_tags(conn, time.time())]
            finally:
                conn.close()
            self.task_tag = names[(names.index(self.task_tag) + 1) % len(names)] if self.task_tag in names else None
            self.cursor[self.active] = 0
            self.reload()
        else:
            self.unused(key)
        return True

    def unused(self, key: int) -> None:
        """눌러도 아무 일이 없는 글자 키라고 알림."""
        if self.on_tabs and not self.detail and 32 < key < 127:
            self.message = t("→ 로 목록에 들어간 뒤 누르세요")
        elif key == ord("/"):
            self.message = t("찾기는 메모 탭에서만 됨 · 지난 대화는 stoner search <말>")
        elif 32 < key < 127:
            self.message = t("이 화면에서 안 쓰는 키")

    def lineage_target(self, line: Item | None) -> tuple[str, str] | None:
        """상세 화면에서 t: 메시지·이벤트·메모 상세면 그 계보, 아니면 선택 줄이 가리키는 메시지·이벤트·메모의 계보."""
        if self.detail[2] in LINEAGE_OF:
            return LINEAGE_OF[self.detail[2]], self.detail[3]
        if line and line.kind in LINEAGE_OF:
            return LINEAGE_OF[line.kind], line.ref
        return None

    # ---------- 계보 미리보기 안에서 고르기 (넓은 메시지 탭) ----------

    def ensure_preview(self) -> list:
        """선택한 메시지의 계보 미리보기 줄 (선택이 바뀌었거나 새로고침 뒤에만 다시 계산). 고른 노드는 계속 따라감."""
        item = self.selected()
        ref = item.ref if item and item.kind == "message" else None
        if not self.preview or self.preview[0] != ref:
            lines: list = []
            if ref:
                conn = store.connect()
                try:
                    lines = lineage_lines(conn, ref)[1]
                finally:
                    conn.close()
                if lines and isinstance(lines[0], str):  # 좁은 창이라 범례 줄은 빼고 메시지를 한 줄 더
                    lines = lines[1:]
            self.preview = (ref, lines)
            if self.pfocus:
                self.pcursor = next((i for i, line in enumerate(lines) if self._pickable(line)
                                     and (line.kind, line.ref) == self.pref), min(self.pcursor, max(0, len(lines) - 1)))
        return self.preview[1]

    @staticmethod
    def _pickable(line) -> bool:
        return isinstance(line, Item) and bool(line.kind) and bool(line.ref)

    def preview_item(self) -> Item | None:
        lines = self.ensure_preview()
        line = lines[self.pcursor] if 0 <= self.pcursor < len(lines) else None
        return line if self._pickable(line) else None

    def enter_preview(self) -> None:
        lines = self.ensure_preview()
        picks = [i for i, line in enumerate(lines) if self._pickable(line)]
        if not picks:
            self.message = t("계보 없음")
            return
        self.pfocus = True
        self.pcursor = next((i for i in picks if "▶" in lines[i].text), picks[0])
        self.pref = (lines[self.pcursor].kind, lines[self.pcursor].ref)

    def preview_key(self, key: int) -> bool:
        """미리보기 안의 키. 처리했으면 True (아니면 목록으로 돌아가 그 키를 처리)."""
        lines = self.ensure_preview()
        picks = [i for i, line in enumerate(lines) if self._pickable(line)]
        key = KEY_ALIASES.get(key, key)
        if key in (curses.KEY_HOME, curses.KEY_END, curses.KEY_PPAGE, curses.KEY_NPAGE):
            # 처음·끝·한 화면도 계보 줄 안에서만 (목록·다른 탭으로 새지 않음)
            if picks:
                if key in (curses.KEY_HOME, curses.KEY_END):
                    self.pcursor = picks[0] if key == curses.KEY_HOME else picks[-1]
                else:
                    down = key == curses.KEY_NPAGE
                    step = max(1, self.prows - 1)
                    ahead = [i for i in picks if (self.pcursor < i <= self.pcursor + step if down
                                                  else self.pcursor - step <= i < self.pcursor)]
                    beyond = [i for i in picks if (i > self.pcursor if down else i < self.pcursor)]
                    if ahead or beyond:  # 한 화면 안에서 가장 먼 줄, 없으면 그 방향 가장 가까운 줄
                        self.pcursor = (ahead[-1] if down else ahead[0]) if ahead else \
                            (beyond[0] if down else beyond[-1])
                self.pref = (lines[self.pcursor].kind, lines[self.pcursor].ref)
            return True
        if key in (curses.KEY_UP, ord("k"), curses.KEY_DOWN, ord("j")) and picks:
            down = key in (curses.KEY_DOWN, ord("j"))
            nxt = [i for i in picks if (i > self.pcursor if down else i < self.pcursor)]
            if nxt:
                self.pcursor = nxt[0] if down else nxt[-1]
                self.pref = (lines[self.pcursor].kind, lines[self.pcursor].ref)
            return True
        if key in (curses.KEY_RIGHT, ord("l"), 10, 13, curses.KEY_ENTER):
            line = self.preview_item()
            if line and line.kind in ("message", "memo", "event"):
                self.open_detail(line.kind, line.ref)  # Esc 로 닫으면 미리보기 이 줄로 돌아옴
            else:
                self.message = t("열 수 없는 항목")
            return True
        if key in (curses.KEY_LEFT, ord("h"), 27):
            self.pfocus = False
            return True
        return False

    def edit_memo(self, ref: str) -> None:
        """기존 메모를 같은 입력 상자로 고침 (지금 내용을 채워서 엶, 커서는 끝)."""
        conn = store.connect()
        try:
            m = memo.get(conn, int(ref))
        finally:
            conn.close()
        if m:
            self.compose = {"sid": None, "text": m.body, "pos": len(m.body), "mode": "memo", "unit": m.unit, "edit": m.id}

    def new_memo(self, unit: str | None) -> None:
        """메모 입력창 열기. unit 이 있으면 그 작업에 붙음."""
        self.compose = {"sid": None, "text": "", "mode": "memo", "unit": unit or None}

    def toggle_memo(self, ref: str) -> None:
        """메모 끝냄 ↔ 되돌림."""
        conn = store.connect()
        try:
            m = memo.get(conn, int(ref))
            if m:
                m = memo.done(conn, m.id, undo=m.done_at is not None)
                self.message = t("메모 #{id} 끝냄", id=m.id) if m.done_at else t("메모 #{id} 되돌림", id=m.id)
        except ValueError:
            self.message = t("새 승인 근거가 필요합니다")
        finally:
            conn.close()
        self.reload()

    # ---------- 그리기 ----------

    def keys_hint(self) -> list[str]:
        if self.compose and self.compose["mode"] == "memo_search":
            return [t("Enter 검색"), t("Esc 취소")]
        if self.compose and self.compose["mode"] == "memo":
            return [t("Enter 저장"), t("Shift+Enter 줄바꿈"), t("←→↑↓ 이동"), t("⌥⌫ 단어"), t("⌘⌫ 줄 삭제"), t("Esc 취소")]
        if self.compose:
            return [t("Enter 보내기"), t("Shift+Enter 줄바꿈"), t("⌥⌫ 단어"), t("⌘⌫ 줄 삭제"),
                    t("Tab 방식 전환(stoner 메시지 ↔ 직접 입력)"), t("Esc 초안 보관")]
        if self.detail and self.detail[2] == "report":
            return [t("R/Esc 닫기"), t("Tab 일간·주간"), t("] 현재") if self.report_prev else t("[ 이전"),
                    t("r 갱신"), t("↑↓ 이동"), t("PgUp/PgDn 구역 이동"), t("q 종료")]
        if self.detail:
            line = self.detail_line()
            extra = {"pr": [t("Enter/g PR 열기"), t("c PR 링크 복사")],
                     "session": [t("Enter/g 세션 이동"), t("m 메시지"), t("c ID 복사")],
                     "open_unit": [t("→/Enter 작업 상세")], "open_task": [t("→/Enter 상세")], "goal": [t("→/Enter 상세")],
                     "open_session": [t("→/Enter 상세"), t("g pane 이동"), t("c ID 복사")],
                     "compose": [t("Enter 보내기")], "fold": [t("Enter/→ 펼치기·접기")],
                     "prod": [t("Enter 전체 ↔ 운영 PR 만")], "memo": [t("Enter 메모 열기"), t("e 고치기"), t("x 끝냄·되돌림")],
                     "memo_new": [t("Enter/n 새 메모")], "message": [t("Enter 메시지 상세"), t("t 계보")],
                     "event": [t("→/Enter 상세"), t("t 계보")], "mermaid": [t("Enter 브라우저에서 그림 보기")]}.get(
                "prod" if line and line.ref == PROD_PR else (line.kind if line else None)) or \
                {"session": [t("g pane 이동"), t("c ID 복사")], "unit": [t("g 티켓 열기"), t("c URL 복사"), t("n 새 메모")],
                 "memo": [t("e 고치기"), t("x 끝냄·되돌림"), t("t 계보")], "message": [t("t 계보")],
                 "event": [t("t 계보")], "run": [t("a 승인"), t("x 거부")]}.get(
                    self.detail[2], [])
            reply = [t("m 답장")] if self.detail[2] in ("task", "session", "message") else []
            return [t("Esc 뒤로"), *reply, t("↑↓ 이동"), t("PgUp/PgDn 구역 이동"), t("Home/End 처음/끝"), *extra, t("q 종료")]
        if self.on_tabs:
            return [t("↑↓ 탭 선택"), t("PgUp/PgDn 처음/끝 탭"), t("→/Enter 목록으로"), t("r 갱신"), t("s sync"), t("q 종료")]
        item = self.selected()
        if self.typing is not None and self.editing.startswith("config:"):
            choices = top_config.SETTINGS[self.editing.split(":", 1)[1]][1]
            return [t("←→ 값 고르기") if choices else t("폴더 입력 (콜론으로 구분)"), t("Enter 저장"), t("Esc 취소")]
        if self.typing is not None:
            what = t("이름·ID 입력 (쉼표로)") if (self.editing or "").startswith("peer_list:") else t("브랜치 이름 입력")
            return [what, t("Enter 저장"), t("Esc 취소")]
        if self.editing:
            extra = [t("i 브랜치 이름 입력")] if self.editing.startswith("prod:") else []
            return [t("←→ 값 바꾸기"), *extra, t("Enter/Esc 완료"), t("q 종료")]
        aud = [t("Tab 대상(전체·사용자·에이전트)"), t("[ ] 탭")]
        if self.pfocus:
            return [t("↑↓ 계보 줄"), t("Home/End 처음/끝"), t("PgUp/PgDn 한 화면"), t("→/Enter 메시지 상세"),
                    t("← 목록으로"), *aud, t("q 종료")]
        if self.sections and self.sections[self.active].meta.get("messages") and self.preview_shown:
            return [t("m 답장"), *aud, t("→ 계보 미리보기"), t("Enter 상세"), t("t 계보"), t("↑↓ 이동"), t("r 갱신"), t("q 종료")]
        if self.sections and self.sections[self.active].meta.get("messages"):
            return [t("m 답장"), *aud, t("→/Enter 상세"), t("t 계보"), t("↑↓ 이동"), t("r 갱신"), t("q 종료")]
        if self.sections and self.sections[self.active].meta.get("memos") and self.memo_filter == "approved":
            extra = [t("→/Enter 상세"), t("t 계보"), t("x 끝냄·되돌림")] if item and item.kind == "memo" else []
            return [t("[ ] 탭"), t("/ 검색"), t("f 상태"), *extra, t("↑↓ 선택"), t("q 종료")]
        if self.sections and self.sections[self.active].meta.get("memos"):
            extra = [t("→/Enter 상세"), t("t 계보"), t("e 고치기"), t("x 끝냄·되돌림")] if item and item.kind == "memo" else []
            return [*aud, t("/ 검색"), t("f 상태"), t("n 새 메모"), *extra, t("↑↓ 선택"), t("q 종료")]
        if self.sections and self.sections[self.active].meta.get("board"):
            return [t("← 탭으로"), t("[ ] 탭"), t("↑↓ 선택"), t("→/Enter 상세"), t("g 세션 이동"), t("m 메시지"), t("c ID 복사"), t("f 거르기"),
                    t("t 태그"), t("r 갱신"), t("q 종료")]
        if item and item.kind == "setting":
            back = t("← 설정으로") if self.settings_page else t("← 탭으로")
            action = t("Enter 열기") if item.ref.startswith("page:") or item.ref == "prod_redetect" else t("Enter 편집")
            return [back, t("↑↓ 이동"), action, t("q 종료")]
        reply = [t("m 메시지")] if item and item.kind == "session" else []
        return [t("← 탭으로"), *reply, t("[ ] 탭"), t("↑↓ PgUp/PgDn 선택"), t("Home/End 처음/끝"), t("→/Enter 상세"), t("g 이동/열기"),
                t("c 복사"), t("p 팔레트"), t("C 정리(AI)"), t("r 갱신"), t("s sync"), t("q 종료")]

    def face(self) -> str:
        return mascot(time.time(), bool(self.syncing and self.syncing.poll() is None), self.pending, self.happy_until)

    def draw(self, stdscr) -> None:
        """스타일별 틀(요약·탭·내용 영역)을 그린 뒤, 내용(목록 또는 상세)과 하단 키 안내를 그림."""
        # 화면이 바뀌면(상세 열기·닫기, 탭, 설정 하위 화면, 입력창) 전체를 다시 그림. 부분 갱신만 하면 한글 폭 때문에
        # curses 가 아는 화면과 터미널 화면이 어긋나 이전 화면 글자가 남는 경우가 있음
        view = (self.detail[0] if self.detail else None, self.active, self.on_tabs, self.settings_page,
                self.compose is not None)
        if self.repaint or view != self.last_view:
            stdscr.clear()
            self.repaint = False
            self.last_view = view
        else:
            stdscr.erase()
        rows, cols = stdscr.getmaxyx()
        # 막대·아이콘·여백. 화면이 좁으면 탭은 아이콘만 두고 본문에 폭을 줌 (이름은 본문 제목에 있음)
        side = 4 if cols < self.ICON_TABS_W else max(width(sec.tab) for sec in self.sections[1:]) + 6
        panel = self.style == "panel"
        if panel:
            box(stdscr, 0, 0, 4, cols)
            draw_banner(stdscr, 1, 2, cols - 4, self.sections[0].meta, self.face())
            top = 4
        else:
            draw_banner(stdscr, 0, 1, cols - 2, self.sections[0].meta, self.face())
            top = 3
        body_h = rows - 1 - top  # 요약 아래부터 상태줄 위까지
        title = self.detail[0] if self.detail else self.sections[self.active].title
        content_focus = not self.on_tabs or bool(self.detail)
        if panel:
            box(stdscr, top, 0, body_h, side + 1, focus=not content_focus)
            box(stdscr, top, side + 1, body_h, cols - side - 1, title, focus=content_focus)
            tab_y, tab_x, tab_w = top + 1, 1, side - 1
            y0, x0, h, w = top + 1, side + 4, body_h - 2, cols - side - 6
        else:
            put(stdscr, 2, 0, "─" * (cols - 1), role_attr("muted"), cols - 1)
            for y in range(top, rows - 1):
                put(stdscr, y, side, "│", role_attr("muted"), 1)
            tab_y, tab_x, tab_w = top, 0, side - 1
            nx = put(stdscr, top, side + 3, title, curses.A_BOLD, cols - side - 4)
            put(stdscr, top, nx + 1, "─" * cols, role_attr("muted"), cols - 2 - nx)
            y0, x0, h, w = top + 1, side + 3, body_h - 1, cols - side - 4
        for i, sec in enumerate(self.sections[1:], 1):
            y = tab_y + 2 * (i - 1) + (0 if panel else 1)
            if y >= top + body_h - (1 if panel else 0):
                break
            is_active = i == self.active
            icon = TAB_ICONS[i - 1] if i - 1 < len(TAB_ICONS) else "·"
            if is_active and self.on_tabs and not self.detail:
                put(stdscr, y, tab_x, pad(f" {icon} {sec.tab}", tab_w), sel_attr(), tab_w)
            elif is_active:
                put(stdscr, y, tab_x, "▎", role_attr("accent"), 1)
                nx = put(stdscr, y, tab_x + 1, f"{icon} ", role_attr("accent"), tab_w - 1)
                put(stdscr, y, nx, sec.tab, curses.A_BOLD | role_attr("accent"), tab_x + tab_w - nx)
            else:
                nx = put(stdscr, y, tab_x + 1, f"{icon} ", role_attr("muted"), tab_w - 1)
                put(stdscr, y, nx, sec.tab, curses.A_NORMAL, tab_x + tab_w - nx)
        if self.detail:
            if w != self.detail_w:  # 폭이 정해지거나 바뀌면 메모 본문을 그 폭으로 다시 접음
                self.detail_w = w
                if self.detail[2] == "report":
                    self.detail = (title, self.report_rows(), "report", self.detail[3])
                elif self.detail[2] in {"memo", "message", "event", "doc", "tool", "task", "session", "open_session"}:
                    self.rewrap_detail()
            self.draw_detail(stdscr, y0, x0, h, w)
        else:
            self.draw_list(stdscr, y0, x0, h, w)
        cursor = None
        if self.compose and self.compose["mode"] in {"memo", "memo_search"}:
            cursor = self.draw_letterbox(stdscr, rows, cols)
        elif self.compose:
            cursor = self.draw_compose(stdscr, rows, cols)
        self.draw_status(stdscr, rows - 1, cols)
        try:
            curses.curs_set(1 if self.compose else 0)
        except curses.error:  # curses 미초기화(테스트) 또는 커서 표시 미지원 터미널
            pass
        if cursor:
            stdscr.move(*cursor)
        stdscr.refresh()

    # 목록 칸이 이만큼 넓으면 메시지 탭 오른쪽에 계보 미리보기. 목록에 '누가 → 누구에게' 열이 남을 만큼 넓을 때만
    PREVIEW_MIN_W = 120
    ICON_TABS_W = 72

    def draw_preview(self, stdscr, y0, x0, h, w) -> None:
        """메시지 탭 오른쪽 창: 선택한 메시지의 계보. → 로 들어오면 고른 줄을 강조하고 그 줄이 보이게 내림."""
        lines = self.ensure_preview()
        for y in range(h):
            put(stdscr, y0 + y, x0 - 2, "│", role_attr("muted"), 1)
        put(stdscr, y0, x0, t("계보 미리보기"), curses.A_BOLD | (role_attr("accent") if self.pfocus else 0), w)
        rows = max(0, h - 1)
        self.prows = max(1, rows)  # PgUp·PgDn 한 화면 크기
        first = max(0, self.pcursor - rows + 1) if self.pfocus else 0
        for i, line in enumerate(lines[first:first + rows]):
            draw_item(stdscr, y0 + 1 + i, x0, w, line if isinstance(line, Item) else Item(line), self.style, None,
                      self.pfocus and first + i == self.pcursor)

    def draw_stream(self, stdscr, y0, x0, h, w) -> None:
        """할 일·세션·작업 오른쪽 창: 최근 이벤트가 위에서부터 흐름 (5초마다 새로고침)."""
        for y in range(h):
            put(stdscr, y0 + y, x0 - 2, "│", role_attr("muted"), 1)
        put(stdscr, y0, x0, self.stream.title, curses.A_BOLD, w)
        widths = col_widths(self.stream.items, None, self.style, w)
        for i, item in enumerate(self.stream.items[:max(0, h - 1)]):
            draw_item(stdscr, y0 + 1 + i, x0, w, item, self.style, widths, False)

    def draw_audience_tabs(self, stdscr, y, x, w, applies: bool, note: str = "위 탭은 메시지·메모·이벤트 흐름에 적용") -> None:
        """목록 위 가로 탭: 전체 · 사용자 · 에이전트 (Tab 으로 바꿈). 대상자가 없는 화면에서는 흐리게 + 안내(note)."""
        end = x + w
        for a in AUDIENCES:
            label = f" {t(AUDIENCE_LABELS[a])} "
            if a == self.audience:
                attr = sel_attr() if applies else curses.A_BOLD | role_attr("muted")
            else:
                attr = curses.A_NORMAL if applies else role_attr("muted")
            x = put(stdscr, y, x, label, attr, end - x)
            x = put(stdscr, y, x, " ", curses.A_NORMAL, end - x)
        if not applies:
            put(stdscr, y, x + 1, t(note), role_attr("muted"), end - x - 1)

    def draw_list(self, stdscr, y0, x0, h, w) -> None:
        sec = self.sections[self.active]
        wide = w >= self.PREVIEW_MIN_W
        stream = wide and any(sec.meta.get(k) for k in ("board", "sessions", "work"))
        self.preview_shown = bool(sec.meta.get("messages")) and wide
        if not self.preview_shown:
            self.pfocus = False
        if h > 3:  # 위 가로 탭은 모든 목록 위에 (Tab 이 어디서나 대상자를 바꾸므로 늘 보이게)
            if sec.meta.get("memos") and self.memo_filter == "approved":
                self.draw_audience_tabs(stdscr, y0, x0, w, False, "승인은 모두 사용자 허락이라 위 탭이 걸리지 않음")
            else:
                self.draw_audience_tabs(stdscr, y0, x0, w, stream or bool(sec.meta.get("messages") or sec.meta.get("memos")))
            y0, h = y0 + 2, h - 2
        if self.preview_shown or stream:
            pw = min(64, w * 2 // 5)
            (self.draw_preview if self.preview_shown else self.draw_stream)(stdscr, y0, x0 + w - pw, h, pw)
            w -= pw + 3
        items, headers, sub_col = sec.items, sec.headers, sec.meta.get("sub_col")
        narrow = bool(sec.meta.get("board") or sec.meta.get("sessions")) and w < BOARD_WIDE
        if narrow and sec.meta.get("sessions"):
            items, headers = narrow_sessions(items, w)
            widths = narrow_widths(items, headers, self.style, w, flex=0)
        elif narrow:
            items, headers = narrow_board(items, w)
            sub_col = 1
            widths = narrow_widths(items, headers, self.style, w)
        elif sec.meta.get("board"):
            widths = board_widths(items, headers if self.style == "table" else None, self.style, w)
        elif sec.meta.get("messages"):
            items, headers, widths = narrow_messages(sec, self.style, w)
        else:
            widths = (priority_widths(sec, self.style, w) if sec.priority_columns else
                      col_widths(items, headers if self.style == "table" else None, self.style, w,
                                 goal_titles=bool(sec.meta.get("goals"))))
        if self.style == "table" and headers and widths:
            put_cells(stdscr, y0, x0, w, [(hd, "muted") for hd in headers], "table", widths, base=curses.A_BOLD)
            put(stdscr, y0 + 1, x0, "─" * w, role_attr("muted"), w)
            y0, h = y0 + 2, h - 2
        cur = self.cursor[self.active]
        # 항목마다 1줄, 이어지는 말(sub)이 있으면 2줄. 고른 항목이 화면 맨 아래에 오도록 위로 거슬러 첫 항목을 정함
        # 좁은 할 일 목록은 묶음이 시작되는 항목과 맨 위에 그린 항목 위에 묶음 이름 한 줄이 더 붙음
        opens = [narrow and bool(it.group) and (j == 0 or items[j - 1].group != it.group) for j, it in enumerate(items)]
        subs = [it.sub if narrow else it.ask or it.sub for it in items]
        rows_of = [1 + bool(subs[j]) + opens[j] for j, it in enumerate(items)]
        top_line = lambda j: int(narrow and bool(items[j].group) and not opens[j])  # noqa: E731
        first, used = min(cur, max(0, len(items) - 1)), 0
        if items:
            used = rows_of[first]
            while first > 0 and used + rows_of[first - 1] + top_line(first - 1) <= h:
                first -= 1
                used += rows_of[first]
        sub_x = x0
        if widths and sub_col:
            sub_x += sum(widths[:sub_col]) + sub_col
        elif sec.meta.get("sessions"):
            sub_x += 2
        y, drawn = y0, 0
        for j, item in enumerate(items[first:], first):
            room = y0 + h - y - 1 - (bool(subs[j]) if j == cur else 0)  # 고른 항목은 묶음 이름보다 이유 줄이 먼저
            if narrow and item.group and (opens[j] or j == first) and room > 0:
                put(stdscr, y, x0, item.group[0], curses.A_BOLD | role_attr(item.group[1]), w)
                y += 1
            if y >= y0 + h or (opens[j] and j != cur and room <= 0):  # 이름 없이 그리면 앞 묶음의 할 일로 보임
                break
            selected = sec.selectable and j == cur and not self.on_tabs
            if item.kind == "setting" and item.ref == self.editing and item.cells:
                # 편집 중인 값은 ◀ 값 ▶ 로 표시하고 강조
                cells = list(item.cells)
                cells[1] = (f"✎ {self.typing}▏", "warn") if self.typing is not None else (f"◀ {cells[1][0]} ▶", "warn")
                item = Item(item.text, item.kind, item.ref, item.bold, cells)
                selected = False
            draw_item(stdscr, y, x0, w, item, self.style, widths, selected)
            y, drawn = y + 1, drawn + 1
            if subs[j] and y < y0 + h:
                base = sel_attr() if selected else 0
                if selected:
                    put(stdscr, y, x0 - 1, "▎", role_attr("accent"), 1)
                    put(stdscr, y, x0, " " * w, base, w)
                nx = put(stdscr, y, sub_x, "└ ", base | (0 if selected else role_attr("muted")), x0 + w - sub_x)
                put(stdscr, y, nx, subs[j], base, x0 + w - nx)
                y += 1
        self.visible[self.active] = max(1, drawn)

    def rewrap_detail(self) -> None:
        _, _, kind, ref = self.detail
        conn = store.connect()
        try:
            title, lines = detail(conn, kind, ref, time.time(), self.root, self.herdr, frozenset(self.expanded),
                                  self.cmux, self.detail_w, self.orca)
        finally:
            conn.close()
        self.detail = (title, lines, kind, ref)

    def draw_detail(self, stdscr, y0, x0, h, w) -> None:
        _, lines, _, _ = self.detail
        self.dcursor = min(self.dcursor, max(0, len(lines) - 1))
        # 선택 줄이 화면 안에 있도록 첫 표시 줄 조정
        self.scroll = min(max(self.scroll, self.dcursor - h + 1), self.dcursor)
        for i, line in enumerate(lines[self.scroll:self.scroll + h]):
            item = line if isinstance(line, Item) else Item(line)
            draw_item(stdscr, y0 + i, x0, w, item, self.style, None, self.scroll + i == self.dcursor)

    def draw_letterbox(self, stdscr, rows, cols) -> tuple[int, int]:
        """메모 입력 상자: 화면 가운데에 뜬 카드. 머리(배지·대상 작업) / 본문(첫 줄 굵게, 긴 줄은 접음) / 바닥(키 안내·글자 수)."""
        c = self.compose
        searching = c["mode"] == "memo_search"
        bw, bh = max(30, min(cols - 6, 92)), 9 if searching else max(9, min(rows - 4, 20))
        x0, y0 = (cols - bw) // 2, max(1, (rows - bh) // 2)
        pad_x = 3
        inner_w, body_top, body_h = bw - 2 - pad_x * 2, y0 + 4, bh - 7
        text, pos = c["text"], c.get("pos", len(c["text"]))
        vis, cur = wrap_lines(text, pos, inner_w)
        scroll = max(0, cur[0] - body_h + 1)

        edge, bg = surface_attr("accent", bold=True), surface_attr()
        inside = bw - 2

        def fill(y):
            put(stdscr, y, x0, "│", edge, 1)
            put(stdscr, y, x0 + 1, " " * inside, bg, inside)
            put(stdscr, y, x0 + bw - 1, "│", edge, 1)

        put(stdscr, y0, x0, "╭" + "─" * inside + "╮", edge, bw)
        for y in range(y0 + 1, y0 + bh - 1):
            fill(y)
        put(stdscr, y0 + bh - 1, x0, "╰" + "─" * inside + "╯", edge, bw)
        # 머리: ✎ 새 메모 배지 + 대상 작업(키 · 제목)
        x = x0 + 1 + pad_x
        if searching:
            badge = f" / {t('메모 검색')} "
        elif c.get("edit"):
            badge = f" ✎ {t('메모 #{id} 수정', id=c['edit'])} "
        else:
            badge = f" ✎ {t('새 메모')} "
        put(stdscr, y0 + 1, x, badge, chip_attr("badge"), inner_w)
        x += width(badge) + 2
        unit = c.get("unit")
        if unit:
            conn = store.connect()
            try:
                row_ = conn.execute("SELECT title FROM work_unit WHERE id = ?", (unit,)).fetchone()
            finally:
                conn.close()
            key = unit.removeprefix("untracked:").removeprefix(self.root.rstrip("/") + "/")
            x = put(stdscr, y0 + 1, x, key, surface_attr("accent", bold=True), x0 + 1 + pad_x + inner_w - x)
            if row_ and row_[0]:
                put(stdscr, y0 + 1, x + 2, row_[0], surface_attr("muted"), x0 + 1 + pad_x + inner_w - x - 2)
        elif not searching:
            put(stdscr, y0 + 1, x, t("작업에 붙이지 않은 메모"), surface_attr("muted"), x0 + 1 + pad_x + inner_w - x)
        put(stdscr, y0 + 2, x0 + 1 + pad_x, "─" * inner_w, surface_attr("muted"), inner_w)
        # 본문
        bx = x0 + 1 + pad_x
        for k in range(body_h):
            n = scroll + k
            if n < len(vis):
                content, is_title = vis[n]
                put(stdscr, body_top + k, bx, content, surface_attr(bold=is_title), inner_w)
        if not text:
            prompt = t("본문에서 찾을 단어" if searching else "첫 줄은 목록에 보이는 제목, 그 아래에 자세한 내용")
            put(stdscr, body_top, bx, prompt, surface_attr("muted"), inner_w)
        if scroll:
            put(stdscr, body_top - 1, bx + inner_w - 3, "▲", surface_attr("muted"), 3)
        # 바닥: 키 안내 (키는 강조, 설명은 흐리게) + 글자 수
        fy = y0 + bh - 2
        x = bx
        hints = ([("⏎", "검색"), ("esc", "취소")] if searching else
                 [("⏎", "저장"), ("⇧⏎", "줄바꿈"), ("←→↑↓", "이동"), ("esc", "취소")])
        for key, desc in hints:
            x = put(stdscr, fy, x, key, surface_attr("key", bold=True), bx + inner_w - x)
            x = put(stdscr, fy, x, f" {t(desc)}   ", surface_attr("muted"), bx + inner_w - x)
        count = t("{n}자", n=len(text))
        put(stdscr, fy, bx + inner_w - width(count), count, surface_attr("muted"), width(count))
        return body_top + cur[0] - scroll, bx + cur[1]

    def draw_compose(self, stdscr, rows, cols) -> tuple[int, int]:
        c = self.compose
        target = (c["unit"] or t("작업 없음")).removeprefix("untracked:").removeprefix(self.root.rstrip("/") + "/") \
            if c["mode"] == "memo" else c["sid"][:8]
        if c.get("binding"):
            target += f" · #{c['binding']['task']}"
        prompt = f" [{t(COMPOSE_MODES[c['mode']])}] → {target}: "
        if width(prompt) >= cols - 2:
            prompt = "> "
        room = max(0, cols - 2 - width(prompt))
        shown = c["text"].split("\n")[-6:]  # 최근 6줄까지
        for n, line in enumerate(shown):
            line = fit(line[::-1], room)[::-1]
            shown[n] = line
            head = prompt if n == 0 else " " * width(prompt)
            put(stdscr, rows - 1 - len(shown) + n, 0, pad(head + line, cols - 1),
                sel_attr(), cols - 1)
        return rows - 2, min(cols - 2, width(prompt + shown[-1]))

    def draw_status(self, stdscr, y, cols) -> None:
        """키 안내: 키는 강조색, 설명은 보통 글자. 오른쪽에 시각·sync 상태·최근 동작 결과."""
        put(stdscr, y, 0, " " * (cols - 1), curses.A_NORMAL, cols - 1)
        x = 1
        is_memo_view = self.detail[2] == "memo" if self.detail else self.sections[self.active].meta.get("memos")
        hints = self.keys_hint()
        if not self.detail and not self.compose and not self.editing and self.typing is None:
            hints.insert(1, t("R 리포트"))
        if self.message and not self.notice and self.typing is None and x + sum(width(h) + 2 for h in hints) + width(self.message) + 12 > cols:
            # 같이 안 들어가면 방금 누른 결과가 먼저 (다음 키를 누르면 키 안내가 돌아옴)
            put(stdscr, y, x, self.message, role_attr("warn"), cols - 1 - x)
            return
        if self.message and is_memo_view:
            x = put(stdscr, y, x, self.message + "  ", role_attr("warn"), cols - 1 - x)
            message = ""
        else:
            message = self.message
        for hint in hints:
            if self.detail and self.detail[2] == "report" and x + width(hint) >= cols:
                break
            key, _, desc = hint.partition(" ")
            x = put(stdscr, y, x, key, role_attr("key"), cols - 1 - x)
            x = put(stdscr, y, x, f" {desc}  ", role_attr("muted"), cols - 1 - x)
        sync_state = f"  {t('sync 중…')}" if self.syncing and self.syncing.poll() is None else ""
        right = f"{time.strftime('%H:%M:%S', time.localtime(self.last))}{sync_state}"
        if message:
            right = f"{message}  {right}"
        rx = max(x, cols - 1 - width(right))
        put(stdscr, y, rx, right, role_attr("warn") if message else role_attr("muted"), cols - 1 - rx)

    def read_escape(self, stdscr) -> str:
        """Esc 뒤에 바로 이어 들어온 문자를 모아 키 시퀀스 하나로. curses 가 모르는 시퀀스는 한 글자씩 오기 때문."""
        seq = "\x1b"
        stdscr.timeout(0)
        try:
            while True:
                try:
                    ch = stdscr.get_wch()
                except curses.error:
                    break
                if not isinstance(ch, str):
                    break
                seq += ch
                if len(seq) == 2 and ch not in "[O":  # ESC + 한 글자 (Alt+키)
                    break
                if len(seq) > 2 and (ch.isalpha() or ch == "~"):
                    break
        finally:
            stdscr.timeout(200)
        return seq

    def run(self, stdscr) -> None:
        try:
            self._run(stdscr)
        finally:
            if self.kitty:
                os.write(sys.stdout.fileno(), KITTY_OFF)

    def _run(self, stdscr) -> None:
        init_colors(stdscr)
        curses.curs_set(0)
        stdscr.timeout(200)
        stdscr.keypad(True)
        self.reload()
        self.draw(stdscr)
        drawn_face = None
        # 터미널이 사라지면 get_wch 가 기다리지 않고 바로 실패함. 보통은 SIGHUP 으로 끝나지만 nohup 처럼 무시하는 부모 아래에서는
        # 쉬지 않고 돌며 CPU 하나를 다 씀
        terminal = os.isatty(0)
        while True:
            try:
                raw = stdscr.get_wch()
            except curses.error:  # timeout 동안 입력 없음
                if terminal and hung_up():
                    return
                raw = None
            key = normalize_key(raw) if raw is not None else -1
            if raw is not None:
                self.last_input = time.time()
            if raw == "\x1b" and self.compose is None:
                seq = self.read_escape(stdscr)
                key = ESC_KEYS.get(seq, 27 if seq == "\x1b" else -1)  # 모르는 시퀀스는 무시 (Esc 로 오인 안 함)
            redraw = False
            if raw is not None and self.compose is not None:
                self.message = ""
                self.compose_key(self.read_escape(stdscr) if raw == "\x1b" else raw)
                if self.compose and "paste" in self.compose:
                    continue
                redraw = True
            elif key != -1:
                self.message = ""
                if key == ord("s") and self.typing is None and (self.syncing is None or self.syncing.poll() is not None):
                    self.syncing = subprocess.Popen(["stoner", "sync", "--quiet"], stdout=subprocess.DEVNULL,
                                                    stderr=subprocess.DEVNULL)
                elif key == ord("r") and self.typing is None and not (self.detail and self.detail[2] == "report"):
                    self.reload()
                elif not self.handle(key, stdscr.getmaxyx()[0], text=raw if isinstance(raw, str) else None):
                    return
                redraw = True
            if time.time() - self.last >= self.interval:
                if self.restart_due(time.time()):
                    self.restart = True
                    return
                self.refresh()
                redraw = True
            if (self.compose is not None) != self.kitty:  # 입력창 열고 닫을 때 kitty 프로토콜 켜고 끔
                self.kitty = self.compose is not None
                os.write(sys.stdout.fileno(), KITTY_ON if self.kitty else KITTY_OFF)
            face = self.face()
            # 바뀐 게 있을 때만 다시 그림 (매 루프마다 그리면 출력이 쌓여 터미널이 막힐 수 있음). 마스코트 표정도 변화로 봄
            if redraw or face != drawn_face:
                self.draw(stdscr)
                drawn_face = face


def hung_up() -> bool:
    """표준 입력의 터미널이 닫혔는지. macOS 의 isatty 는 닫힌 뒤에도 참이라 poll 로 봄. POLLIN 없이 물으면 macOS 는 POLLHUP 을 안 알려 줌."""
    poll = select.poll()
    poll.register(0, select.POLLIN)
    return any(event & (select.POLLHUP | select.POLLERR | select.POLLNVAL) for _, event in poll.poll(0))


def key_probe(stdscr) -> None:
    """stoner top --keys: 터미널이 보내는 키를 그대로 보여줌. 단축키가 안 먹을 때 원인 확인용. q 로 종료."""
    curses.curs_set(0)
    stdscr.keypad(True)
    stdscr.timeout(200)
    names = {v: k for k, v in vars(curses).items() if k.startswith("KEY_") and isinstance(v, int)}
    seen: list[str] = []
    probe = App("", 5)
    terminal = os.isatty(0)
    while True:
        stdscr.erase()
        rows, cols = stdscr.getmaxyx()
        put(stdscr, 0, 0, t("눌러 보기: PgUp PgDn Home End ↑↓←→ (q 종료)"), curses.A_BOLD, cols - 1)
        for i, line in enumerate(seen[-(rows - 2):]):
            put(stdscr, 1 + i, 0, line, curses.A_NORMAL, cols - 1)
        stdscr.refresh()
        try:
            raw = stdscr.get_wch()
        except curses.error:
            if terminal and hung_up():
                return
            continue
        if raw == "q":
            return
        if raw == "\x1b":
            seq = probe.read_escape(stdscr)
            mapped = ESC_KEYS.get(seq)
            seen.append(f"{seq!r:<16} → {names.get(mapped, 'ESC' if seq == chr(27) else t('모름'))}  "
                        f"({t('curses 가 못 바꿔서 stoner 가 직접 해석')})" if mapped else f"{seq!r:<16} → ?")
        elif isinstance(raw, int):
            seen.append(f"{names.get(raw, raw)!s:<16} ({t('curses 가 바로 인식')})")
        else:
            alias = KEY_ALIASES.get(ord(raw)) if len(raw) == 1 else None
            seen.append(f"{raw!r:<16}" + (f" → {names.get(alias)}" if alias else ""))


def run(root: str, interval: int) -> None:
    # curses 는 Esc 뒤에 방향키 시퀀스가 오는지 기본 1초 기다림 → 뒤로 가기가 굼떠서 줄임
    os.environ.setdefault("ESCDELAY", "25")
    app = App(root, interval)
    curses.wrapper(app.run)
    if app.restart:  # curses 를 정리한 뒤 같은 인자로 새 코드 실행
        os.environ[App.RESUME_ENV] = app.resume_state()
        os.execv(sys.executable, [sys.executable, *sys.argv])


def default_root() -> str:
    return store.work_root()
