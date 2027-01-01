import hashlib
import hmac
import os
import secrets
import sqlite3
import time
import zlib
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS watch_news (
    id INTEGER PRIMARY KEY,
    event_key TEXT NOT NULL UNIQUE,
    is_dm INTEGER NOT NULL DEFAULT 0,
    url TEXT NOT NULL,
    content TEXT NOT NULL,
    received REAL NOT NULL,
    category TEXT,
    summary TEXT,
    classified REAL
);
CREATE INDEX IF NOT EXISTS watch_news_received ON watch_news(received, id);
CREATE INDEX IF NOT EXISTS watch_news_category ON watch_news(category, id);
CREATE TABLE IF NOT EXISTS watcher_state (
    source TEXT PRIMARY KEY,
    snapshot TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_session (
    session_id      TEXT PRIMARY KEY,
    agent           TEXT NOT NULL,
    agent_version   TEXT,
    env_stack       TEXT,
    start_cwd       TEXT,
    pid             INTEGER,
    owner           TEXT,
    host            TEXT,
    started_at      REAL NOT NULL,
    last_seen_at    REAL NOT NULL,
    last_prompt_at  REAL,
    ended_at        REAL,
    turn_ended_at   REAL
);
-- 안 끝난 세션 (top·제목 갱신·살아 있는 세션 보기). 끝난 세션이 계속 쌓임
CREATE INDEX IF NOT EXISTS idx_agent_session_open ON agent_session(session_id) WHERE ended_at IS NULL;
-- hook 이 본 PR 생성 (gh pr create 결과 URL 등). 세션 → 만든 PR
CREATE TABLE IF NOT EXISTS session_pr (
    session_id      TEXT NOT NULL,
    url             TEXT NOT NULL,
    created_at      REAL NOT NULL,
    PRIMARY KEY (session_id, url)
);
-- 사용자 설정 (언어·TUI 스타일 등). TUI 설정 탭과 CLI 가 공유
CREATE TABLE IF NOT EXISTS setting (
    key             TEXT PRIMARY KEY,
    value           TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS session_worktree (
    session_id      TEXT NOT NULL,
    worktree_path   TEXT NOT NULL,
    first_seen_at   REAL NOT NULL,
    last_seen_at    REAL NOT NULL,
    touches         INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (session_id, worktree_path)
);
CREATE INDEX IF NOT EXISTS idx_session_worktree_path ON session_worktree(worktree_path);
CREATE TABLE IF NOT EXISTS message (
    id              TEXT PRIMARY KEY,
    kind            TEXT NOT NULL,
    sender          TEXT NOT NULL,
    to_type         TEXT NOT NULL,
    to_value        TEXT,
    ticket_key      TEXT,
    subject         TEXT,
    body            TEXT NOT NULL,
    refs            TEXT,
    reply_to        TEXT,
    priority        TEXT NOT NULL DEFAULT 'normal',
    state           TEXT NOT NULL,
    created_at      REAL NOT NULL,
    expires_at      REAL,
    state_ack_at    REAL,
    reply_choices   TEXT,
    batch_until     REAL
);
CREATE INDEX IF NOT EXISTS idx_message_reply_at ON message(reply_to, created_at) WHERE kind = 'reply';
-- top 메시지 목록(최근 순)·계보 근거·경유 창(created_at 범위)·계보 답장 가지(reply_to, 종류 무관)
CREATE INDEX IF NOT EXISTS idx_message_created ON message(created_at);
CREATE INDEX IF NOT EXISTS idx_message_reply_to ON message(reply_to) WHERE reply_to IS NOT NULL;
-- 주소별 목록: listen 관리 회차가 3초마다 부르는 역할 대기·세션 미전달·채널 발송 (없으면 매번 message 전체를 훑음).
-- 식 인덱스라 이 식(to_type || ':' || to_value)을 그대로 쓴 질의만 씀: 다른 질의의 계획·같은 시각 행 순서는 그대로
CREATE INDEX IF NOT EXISTS idx_message_addr ON message(to_type || ':' || to_value, created_at);
-- user 주소 발송(flush_peer). to_type = 'user' 질의만 씀
CREATE INDEX IF NOT EXISTS idx_message_user ON message(created_at) WHERE to_type = 'user';
-- 미전달 메시지 세기 (top 배너). 만료된 것이 대부분이라 없으면 매번 message 전체를 훑음.
-- 식으로 걸어 둠: expires_at 에 바로 걸면 listen 의 만료 질의가 이것을 골라 처리 순서가 바뀜
CREATE INDEX IF NOT EXISTS idx_message_open_until ON message(COALESCE(expires_at, 1e18));
CREATE TABLE IF NOT EXISTS delivery (
    message_id      TEXT NOT NULL,
    session_id      TEXT NOT NULL,
    adapter         TEXT NOT NULL,
    status          TEXT NOT NULL,
    delivered_at    REAL NOT NULL,
    acked_at        REAL,
    PRIMARY KEY (message_id, session_id)
);
-- 세션이 받은 메시지 (waittab.refused·answers.woken·tags.settle)
CREATE INDEX IF NOT EXISTS idx_delivery_session ON delivery(session_id, delivered_at);
CREATE TABLE IF NOT EXISTS work_unit (
    id              TEXT PRIMARY KEY,   -- 티켓 키, 티켓 없으면 'untracked:<worktree path>'
    ticket_key      TEXT,
    parent_key      TEXT,
    parent_type     TEXT,
    title           TEXT,
    jira_status     TEXT,
    jira_category   TEXT,
    origin          TEXT NOT NULL,      -- ticket | untracked
    owner           TEXT,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    closed_at       REAL
);
CREATE TABLE IF NOT EXISTS worktree (
    path            TEXT PRIMARY KEY,
    repo            TEXT NOT NULL,
    branch          TEXT,
    work_unit_id    TEXT NOT NULL,
    local_state     TEXT,
    tier            TEXT,
    reasons         TEXT,
    last_active_at  REAL,
    first_seen_at   REAL NOT NULL,
    last_seen_at    REAL NOT NULL,
    removed_at      REAL
);
CREATE TABLE IF NOT EXISTS pull_request (
    url             TEXT PRIMARY KEY,
    repo            TEXT NOT NULL,
    number          INTEGER NOT NULL,
    head            TEXT NOT NULL,
    base            TEXT NOT NULL,
    state           TEXT NOT NULL,
    work_unit_id    TEXT NOT NULL,
    first_seen_at   REAL NOT NULL,
    updated_at      REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS event_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              REAL NOT NULL,
    work_unit_id    TEXT,
    kind            TEXT NOT NULL,
    summary         TEXT NOT NULL,
    payload         TEXT,
    source          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_event_log_unit ON event_log(work_unit_id, ts);
CREATE INDEX IF NOT EXISTS idx_event_log_ts ON event_log(ts);  -- top 이벤트 탭 (최근 순)
-- 커밋 메시지에서 본 키를 Jira 에 확인한 결과 (tickets.verify). found=0 은 티켓이 아닌 글자(UTF-8 등)
CREATE TABLE IF NOT EXISTS ticket_check (
    key             TEXT PRIMARY KEY,
    found           INTEGER NOT NULL,
    checked_at      REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS memo (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    body            TEXT NOT NULL,
    author          TEXT,               -- 남긴 세션 ID (사람이 직접 남기면 NULL)
    work_unit_id    TEXT,               -- 관련 작업 단위 (티켓 키 등)
    worktree_path   TEXT,               -- 남길 때 있던 worktree
    created_at      REAL NOT NULL,
    done_at         REAL
    -- 마이그레이션으로 붙는 칸: kind(approved|pending|done|note, 없으면 본문 머리표로 봄), source(근거 메시지 ID),
    -- until_at(이때까지 유효, 지나면 만료), changed_at(마지막으로 고친 때: 승인 메모를 고칠 근거는 이보다 뒤의 사용자 메시지),
    -- origin(사람이 직접 남긴 경로 top|terminal|channel, 세션·MCP·옛 메모는 NULL), origin_hash(그때 본문 해시),
    -- for_user(1: 에이전트가 대화를 보고 사용자를 위해 남긴 메모 — top 의 사용자 메모)
);
-- Retain each observed link once, including superseded links, to prevent replay after edits.
CREATE TABLE IF NOT EXISTS slack_memo_event (
    url TEXT PRIMARY KEY,
    thread_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    memo_id INTEGER NOT NULL REFERENCES memo(id) ON DELETE CASCADE
);
-- 사용자 메모 ↔ macOS 미리알림 (reminders.py, 기본 꺼짐). 메모 하나에 미리알림 하나. reminders 모듈 밖에서는 안 읽음
CREATE TABLE IF NOT EXISTS reminder_link (
    memo_id         INTEGER PRIMARY KEY,   -- memo.id
    reminder_id     TEXT NOT NULL UNIQUE,  -- 미리알림 항목 ID (x-apple-reminder://…)
    list_id         TEXT NOT NULL,
    pushed_hash     TEXT NOT NULL,         -- 마지막으로 보낸 (제목, 기한) 해시
    pushed_done     INTEGER NOT NULL DEFAULT 0,  -- 마지막으로 맞춘 완료 여부 (어느 쪽이 체크를 바꿨는지 가림)
    pushed_at       REAL NOT NULL,
    seen_modified   REAL,                  -- 마지막으로 읽은 미리알림 수정 시각
    removed_at      REAL                   -- 미리알림에서 지워짐 (다시 만들지 않음, stoner reminders sync --relink ID)
);
-- 미리알림 만들기 요청마다 붙이는 고유 표식 (메모 칸 'stoner #ID · token'). 만든 뒤 연결을 쓰기 전에 멈췄을 때
-- 이 표식이 정확히 하나 맞는 항목만 다시 잇는다 (다른 DB 의 같은 번호 메모와 섞이지 않게)
CREATE TABLE IF NOT EXISTS reminder_create (
    memo_id         INTEGER PRIMARY KEY,
    token           TEXT NOT NULL,
    created_at      REAL NOT NULL,
    list_name       TEXT NOT NULL DEFAULT ''  -- 만들려던 목록 (설정을 바꾼 뒤 멈춘 요청은 그 목록에서 정리)
);
-- 미리알림 op 가 실패한 메모: 다음 시도 시각을 늦춤. 연속 실패가 많으면 조치 필요로 알림 (reminders.STUCK_AFTER)
CREATE TABLE IF NOT EXISTS reminder_fail (
    memo_id         INTEGER PRIMARY KEY,
    count           INTEGER NOT NULL,
    error           TEXT NOT NULL,          -- 짧은 오류 코드만 (본문 없음)
    next_at         REAL NOT NULL
);
-- 작업 태그 (tags.py). 작업 단위 하나에 여러 개. source: 붙인 경로 (cli·mcp·msg:<handoff ID>·이전 작업 단위 ID)
CREATE TABLE IF NOT EXISTS work_tag (
    work_unit_id    TEXT NOT NULL,
    tag             TEXT NOT NULL,
    source          TEXT,
    created_at      REAL NOT NULL,
    removed_at      REAL,               -- 뗀 때 (지우지 않고 남겨서 handoff 태그가 다시 붙지 않게)
    PRIMARY KEY (work_unit_id, tag)
);
CREATE INDEX IF NOT EXISTS idx_work_tag_tag ON work_tag(tag);
-- 정의된 태그 (tags.py): 손으로 붙이는 주제 태그 목록. description: 범위·그 태그의 규칙. decided_via: 만든 경로
-- (dispatcher·terminal·seed). retired_at: 더는 못 붙임. merged_into: 이 이름을 합친 태그 (rename·merge, 옛 이름은 별칭)
-- 자동 태그(레포·브랜치 종류·PR·티켓 키)는 여기 없음
CREATE TABLE IF NOT EXISTS tag_def (
    name            TEXT PRIMARY KEY,
    description     TEXT NOT NULL,
    created_by      TEXT,
    decided_via     TEXT,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    retired_at      REAL,
    merged_into     TEXT
);
-- 할 일 줄(task) 태그. 손 태그만 (자동 태그는 작업 단위에만). source: msg:<handoff ID>·cli·mcp
CREATE TABLE IF NOT EXISTS task_tag (
    task_id         INTEGER NOT NULL,
    tag             TEXT NOT NULL,
    source          TEXT,
    created_at      REAL NOT NULL,
    removed_at      REAL,
    PRIMARY KEY (task_id, tag)
);
CREATE INDEX IF NOT EXISTS idx_task_tag_tag ON task_tag(tag);
CREATE INDEX IF NOT EXISTS idx_task_tag_created ON task_tag(created_at);  -- 최근에 붙은 것 (tags.settle since)
-- 목표 (goals.py): 정의된 태그 하나에 바라는 상태·기한·핵심 결과를 붙인 것. name = tag_def.name (rename·merge 때 따라감).
-- epic_key: Jira 에픽 (선택). state: open·done·dropped (done·dropped 해도 태그는 남음). decided_via: dispatcher·terminal
CREATE TABLE IF NOT EXISTS goal (
    name            TEXT PRIMARY KEY,
    desired_state   TEXT NOT NULL,
    due_at          REAL NOT NULL,
    epic_key        TEXT,
    state           TEXT NOT NULL DEFAULT 'open',
    created_by      TEXT,
    decided_via     TEXT,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    closed_at       REAL
);
-- 목표의 핵심 결과. 체크하면 done_at·evidence(필수)·by_session. 고쳐 쓴 옛 줄은 지우지 않고 removed_at
CREATE TABLE IF NOT EXISTS goal_key_result (
    goal            TEXT NOT NULL,
    seq             INTEGER NOT NULL,
    text            TEXT NOT NULL,
    created_at      REAL NOT NULL,
    done_at         REAL,
    evidence        TEXT,
    by_session      TEXT,
    removed_at      REAL,
    PRIMARY KEY (goal, seq)
);
-- ingress v1 (docs/spec/ingress-v1.md): 외부 채널에서 받은 말. (channel, external_id) 로 중복 수신 방지
CREATE TABLE IF NOT EXISTS inbound (
    channel         TEXT NOT NULL,
    external_id     TEXT NOT NULL,
    thread_ref      TEXT NOT NULL,
    author_id       TEXT NOT NULL,
    author_name     TEXT,
    text            TEXT NOT NULL,
    reply_to_ext    TEXT,
    forwarded       INTEGER NOT NULL DEFAULT 0,
    status          TEXT NOT NULL,      -- routed | memo | command | rejected
    message_id      TEXT,
    memo_id         INTEGER,
    received_at     REAL NOT NULL,
    PRIMARY KEY (channel, external_id)
);
CREATE INDEX IF NOT EXISTS idx_inbound_message ON inbound(message_id);
-- 계보의 채널 답장 가지 (stoner 가 보낸 글 outbound.external_id ← 사용자가 채널에서 단 답장)
CREATE INDEX IF NOT EXISTS idx_inbound_reply_ext ON inbound(channel, reply_to_ext) WHERE reply_to_ext IS NOT NULL;
-- 채널로 보낸 stoner 메시지 (to channel:<채널>)
-- relay 에이전트 메시지 (relay_trust.py, docs/spec/relay-v1.md#서명과-키-확인). 상대의 고정한 공개키
CREATE TABLE IF NOT EXISTS visitor_request (
    ref          TEXT PRIMARY KEY,
    owner        TEXT NOT NULL,
    home         TEXT NOT NULL,
    destination  TEXT NOT NULL,
    card         TEXT
);
CREATE TABLE IF NOT EXISTS visitor_reply (
    message_id   TEXT PRIMARY KEY,
    ref          TEXT NOT NULL,
    body         TEXT NOT NULL,
    card         TEXT NOT NULL,
    state        TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS relay_peer_key (
    address         TEXT NOT NULL,      -- U… | U…/에이전트
    fingerprint     TEXT NOT NULL,
    sign_pub        TEXT NOT NULL,
    seal_pub        TEXT NOT NULL,
    state           TEXT NOT NULL,      -- pinned | verified | blocked | replaced | revoked
    first_seen      REAL NOT NULL,
    changed_at      REAL NOT NULL,
    PRIMARY KEY (address, fingerprint)
);
-- 이미 받은 서명한 글 (보낸 키, 서명 안의 id). 글이 만료될 때까지 보관
CREATE TABLE IF NOT EXISTS relay_seen (
    fingerprint     TEXT NOT NULL,
    message_id      TEXT NOT NULL,
    expires_at      REAL NOT NULL,
    PRIMARY KEY (fingerprint, message_id)
);
CREATE TABLE IF NOT EXISTS relay_message (
    direction       TEXT NOT NULL,      -- in | out
    ref             TEXT NOT NULL,      -- in: inbound.external_id, out: message.id
    relay_id        TEXT,
    address         TEXT,               -- in: 회신할 주소 U… | U…/에이전트
    sender          TEXT,               -- in: 화면에 보일 보낸 쪽과 확인 수준
    to_agent        TEXT,
    kind            TEXT,
    refused         TEXT,               -- in: 받지 않은 이유
    route           TEXT,               -- in: 받을 때 정한 승인 위치 relay | local. 설정을 바꿔도 이 글은 그대로
    key_fp          TEXT,               -- in: 서명을 확인한 키의 지문 (없으면 서명 없이 받음)
    expires_at      REAL,               -- in: 이 시각이 지나면 승인 안 됨
    round           INTEGER,            -- in: local — 배달 회차. 다른 PC 에 다녀오면 새 회차로 다시 옴 (ref 도 다름)
    approved_at     REAL,               -- in: local — 사용자가 [승인] 을 누른 때 (relay 확인 전)
    card_thread     TEXT,               -- in: 주 채널에 올린 승인 글
    card            TEXT,
    request         TEXT,               -- out: 보낸 요청 JSON (다시 보낼 때 같은 것)
    state           TEXT,               -- in: relay 에 알린 상태
    notified_at     REAL,
    created_at      REAL NOT NULL,
    PRIMARY KEY (direction, ref)
);
CREATE TABLE IF NOT EXISTS outbound (
    message_id      TEXT PRIMARY KEY,
    channel         TEXT NOT NULL,
    thread_ref      TEXT,
    external_id     TEXT,
    status          TEXT NOT NULL,      -- sent | failed
    attempts        INTEGER NOT NULL DEFAULT 0,
    error           TEXT,
    updated_at      REAL NOT NULL
);
-- channel:<채널> 메시지에 붙인 파일 (stoner send --attach). 보낼 때 허용 폴더·크기를 다시 확인
CREATE TABLE IF NOT EXISTS message_attachment (
    message_id      TEXT NOT NULL,
    path            TEXT NOT NULL,
    PRIMARY KEY (message_id, path)
);
CREATE TABLE IF NOT EXISTS channel_cursor (
    channel         TEXT PRIMARY KEY,
    cursor          TEXT,
    updated_at      REAL NOT NULL
);
-- stoner listen 이 띄운 dispatcher 세션. 안 살아나서 다른 세션으로 바꾸면 replaced_at,
-- 그 뒤 늦게 떠서 "역할 없음" 을 알리면 notified_at (listen 이 재시작해도 이어서 봄)
-- 권한 확인·질문 대기의 원격 해소 (remote.py). state: recorded → queued → (forwarded →) sent → done|stale|expired|failed
-- forwarded: dispatcher 에 넘김 (forward_msg). dispatcher 가 채널 글(ask_msg)에 붙이면 그 글 뒤에 버튼을 보냄
CREATE TABLE IF NOT EXISTS remote_ask (
    token           TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL,
    kind            TEXT NOT NULL,      -- permission | choice | question
    tool_name       TEXT,
    summary         TEXT NOT NULL,
    options         TEXT,               -- choice 보기 JSON
    danger          TEXT,               -- 위험 패턴 이름 (있으면 버튼 없음·내용 가림)
    state           TEXT NOT NULL,
    created_at      REAL NOT NULL,
    sent_at         REAL,
    thread_ref      TEXT,
    external_id     TEXT,
    sent_text       TEXT,
    answered_at     REAL,
    answer          TEXT,
    command         TEXT,               -- Bash 명령 원문 (에이전트 설명 없이, FULL_MAX 이하만). 위험 확인을 승인 대화에 보일 때 씀
    grant_kind      TEXT,               -- '같은 종류 허용' 버튼을 달 수 있으면 그 종류 (grant.category)
    grant_root      TEXT                -- 그 종류를 판정한 작업 폴더 (허용은 이 폴더 안 읽기에만 씀)
);
CREATE INDEX IF NOT EXISTS idx_remote_ask_session ON remote_ask(session_id, state);
-- '이 세션 30분 같은 종류 허용' (grant.py). 사용자 채널 버튼 누름(remote.answer_button)으로만 생김. stoner query 로 못 읽음
CREATE TABLE IF NOT EXISTS remote_grant (
    id              INTEGER PRIMARY KEY,
    session_id      TEXT NOT NULL,
    category        TEXT NOT NULL,      -- grant.category (예: 'Bash: uv run pytest', 'Edit: <worktree>')
    granted_by      TEXT NOT NULL,      -- 누른 사람 (채널:사용자 ID)
    token           TEXT,               -- 그 버튼의 remote_ask token
    created_at      REAL NOT NULL,
    expires_at      REAL NOT NULL,
    revoked_at      REAL,
    root            TEXT                -- 허용을 준 작업 폴더 (다른 폴더에서는 덮지 않음)
);
CREATE INDEX IF NOT EXISTS idx_remote_grant_session ON remote_grant(session_id, expires_at);
-- 무응답 세션 감시 (watchdog.py). wake: ref=세션, 깨우기 횟수·알린 시각 / stall: ref=메시지, 알린 시각
CREATE TABLE IF NOT EXISTS watchdog (
    kind            TEXT NOT NULL,
    ref             TEXT NOT NULL,
    since           REAL NOT NULL,
    attempts        INTEGER NOT NULL DEFAULT 0,
    attempt_at      REAL,
    alerted_at      REAL,
    tried           TEXT,
    PRIMARY KEY (kind, ref)
);
-- Claude 계정 문제 (account.py). kind: login | limit | expiring, 종류마다 한 건 (계정 공통)
CREATE TABLE IF NOT EXISTS account_issue (
    kind            TEXT PRIMARY KEY,
    error           TEXT,
    detail          TEXT,
    since           REAL NOT NULL,
    last_at         REAL NOT NULL,
    sessions        TEXT,           -- JSON {session_id: [transcript_path, 그때 크기]}
    expires_at      TEXT,           -- claude auth status 의 loginExpiresAt (그때 값)
    alerted_at      REAL
);
CREATE TABLE IF NOT EXISTS spawned_session (
    session_id      TEXT PRIMARY KEY,
    spawned_at      REAL NOT NULL,
    replaced_at     REAL,
    notified_at     REAL
);
-- 예약 ID와 Codex가 SessionStart에서 할당한 실제 ID를 연결하기 위한 일회용 예약
CREATE TABLE IF NOT EXISTS codex_launch (
    launch_id       TEXT PRIMARY KEY,
    cwd             TEXT NOT NULL,
    expires_at      REAL NOT NULL
);
-- stoner 가 `--to new` 로 띄운 작업 세션 (tabs.py). 탭을 닫아도 되는 세션인지 볼 때 씀 (spawned_session 은 디스패처만).
-- closed_at: stoner 가 그 탭을 닫은 시각 (spawned_session 에도 같은 열). 한 번 닫은 세션은 다시 닫지 않음 —
-- 사용자가 claude --resume 으로 다시 열면 같은 세션 ID 라서, 그 뒤로는 사용자가 연 탭
-- launch_expires_at: Codex 기동 예약(codex_launch)의 만료 시각. 그때까지 SessionStart 가 없으면 기동 실패 —
-- 예약 행은 다음 Codex 기동이 지우므로 결과는 여기 남김 (assignment._launching)
CREATE TABLE IF NOT EXISTS spawned_work (
    session_id      TEXT PRIMARY KEY,
    spawned_at      REAL NOT NULL,
    closed_at       REAL,
    title           TEXT,
    launch_expires_at REAL,
    engine          TEXT,
    cwd             TEXT
);
-- Automatic replacements keep the current owner until this launch registers.
CREATE TABLE IF NOT EXISTS assignment_launch_attempt (
    task_id         INTEGER NOT NULL,
    epoch           INTEGER NOT NULL,
    attempts        INTEGER NOT NULL,
    launch_id       TEXT UNIQUE,
    started_at      REAL NOT NULL,
    retry_at        REAL NOT NULL,
    owner           TEXT NOT NULL,
    owner_seen_at   REAL,
    lease_until     REAL,
    approval_id     TEXT,
    engine          TEXT NOT NULL,
    cwd             TEXT NOT NULL,
    PRIMARY KEY (task_id, epoch)
);
-- 역할을 맡은 세션 (v1: dispatcher)
CREATE TABLE IF NOT EXISTS session_role (
    role            TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL,
    assigned_at     REAL NOT NULL,
    spawned_at      REAL
);
-- A resumed dispatcher never becomes a generic launch alias. A role change revokes its binding.
CREATE TABLE IF NOT EXISTS dispatcher_resume (
    session_id TEXT PRIMARY KEY, assigned_at REAL NOT NULL, cwd TEXT NOT NULL,
    pid INTEGER NOT NULL, start_id TEXT NOT NULL, digest TEXT NOT NULL,
    expires_at REAL NOT NULL, claimed INTEGER NOT NULL DEFAULT 0
);
CREATE TRIGGER IF NOT EXISTS dispatcher_resume_drop AFTER DELETE ON session_role WHEN OLD.role='dispatcher'
BEGIN DELETE FROM dispatcher_resume WHERE session_id=OLD.session_id; END;
CREATE TRIGGER IF NOT EXISTS dispatcher_resume_change AFTER UPDATE OF session_id,assigned_at ON session_role
WHEN OLD.role='dispatcher'
BEGIN DELETE FROM dispatcher_resume WHERE session_id=OLD.session_id; END;
CREATE TRIGGER IF NOT EXISTS dispatcher_resume_end AFTER UPDATE OF ended_at ON agent_session
WHEN NEW.ended_at IS NOT NULL
BEGIN DELETE FROM dispatcher_resume WHERE session_id=OLD.session_id; END;
-- 채널 대화 ↔ 세션 직접 연결. 연결된 대화의 말은 dispatcher 대신 그 세션으로
CREATE TABLE IF NOT EXISTS channel_link (
    channel         TEXT NOT NULL,
    thread_ref      TEXT NOT NULL,
    session_id      TEXT NOT NULL,
    created_at      REAL NOT NULL,
    PRIMARY KEY (channel, thread_ref)
);
-- 직접 연결 버튼을 올린 글 (direct.py). 그 글의 버튼 누름만 받음 — 공유 채널에서 남이 만든 버튼 값이 들어오지 않게
CREATE TABLE IF NOT EXISTS button_post (
    channel         TEXT NOT NULL,
    external_id     TEXT NOT NULL,
    created_at      REAL NOT NULL,
    PRIMARY KEY (channel, external_id)
);
-- 사용자 승인 원격 실행 (userrun.py, docs/spec/user-run-v1.md): 요청 접수·상태·실행 기록.
-- 코드와 실행할 내용은 알림을 올린 listen 프로세스의 메모리에만 있음 → 이 표를 고쳐도 실행되거나 실행 내용이 바뀌지 않음
-- state: requested → announced → running → done|failed|timeout|stopped|error / refused|expired|canceled|lost
CREATE TABLE IF NOT EXISTS user_run (
    id              TEXT PRIMARY KEY,
    path            TEXT NOT NULL,      -- 심볼릭 링크를 따라간 실제 경로
    sha256          TEXT NOT NULL,      -- 등록할 때 내용
    size            INTEGER NOT NULL,
    summary         TEXT NOT NULL,      -- 등록한 쪽이 쓴 한 줄 (확인 안 된 글)
    requester       TEXT NOT NULL,      -- 등록한 세션 ID (세션 밖이면 user)
    state           TEXT NOT NULL,
    created_at      REAL NOT NULL,
    expires_at      REAL NOT NULL,
    announced_at    REAL,
    boot            TEXT,               -- 알림을 올린(코드를 가진) listen 프로세스
    channel         TEXT,
    thread_ref      TEXT,               -- 승인 전용 대화
    external_id     TEXT,               -- 코드가 적힌 채널 글
    attempts        INTEGER NOT NULL DEFAULT 0,
    approved_by     TEXT,               -- 코드를 입력한 채널 사용자 (<채널>:<user_id>)
    approved_at     REAL,
    approved_ext    TEXT,               -- 코드를 입력한 채널 메시지
    started_at      REAL,
    finished_at     REAL,
    pid             INTEGER,
    exit_code       INTEGER,
    output_path     TEXT,
    error           TEXT,
    tell_output     INTEGER NOT NULL DEFAULT 1, -- 0 이면 등록한 세션에 출력을 보내지 않음 (결과만)
    -- M7 실행 프로필 (runprofile.py, docs/design/m7.md). 프로필 없이 등록한 요청은 모두 NULL (기존 최소 환경 그대로)
    run_env         TEXT,               -- 프로필 이름
    run_env_revision INTEGER,           -- 등록 때 마지막 개정 (실행 때도 마지막 개정이어야 함)
    run_env_digest  TEXT,               -- 그 개정의 내용 해시
    run_env_pins    TEXT                -- 등록 때 고정한 실행기·도우미·표준 라이브러리 해시 (JSON, 알림 때 다시 만들어 비교)
);
-- M7 실행 프로필: 이름·개정마다 한 줄 (앞 개정도 남김). 저장은 터미널에서만 (stoner run profile save)
CREATE TABLE IF NOT EXISTS run_profile (
    name            TEXT NOT NULL,
    revision        INTEGER NOT NULL,
    python          TEXT NOT NULL,      -- Python 3.12 실행기의 실제 경로
    dirs            TEXT NOT NULL,      -- 도우미를 찾을 폴더 (JSON 목록, 절대·실제 경로)
    locale          TEXT NOT NULL,      -- 넘길 언어 설정 (JSON)
    digest          TEXT NOT NULL,
    created_at      REAL NOT NULL,
    PRIMARY KEY (name, revision)
);
-- S9 일회 승인 (oprequest.py, docs/design/s9-approval-path.md): 거부된 첨부·launch 하나를 승인 전용 대화에서 한 번 허락받음.
-- 표시·감사용. 코드와 실행할 대상(바이트·폴더 identity·보낼 곳)은 카드를 올린 listen 메모리에만 → 이 표를 고쳐도 승인되지 않음.
-- state: requested → presented → approved(result_ref 가 있으면 완료) / declined / expired / revoked / execution-unknown
CREATE TABLE IF NOT EXISTS operation_request (
    id                TEXT PRIMARY KEY,
    kind              TEXT NOT NULL,      -- attachment | launch
    requester         TEXT NOT NULL,      -- 거부된 세션 ID
    canonical_subject TEXT NOT NULL,      -- 심볼릭 링크를 따라간 실제 경로 (파일·폴더)
    destination       TEXT NOT NULL,      -- <채널>:<대화> (attachment) · new:<엔진> (launch)
    payload_digest    TEXT NOT NULL,      -- 파일 바이트 또는 넘길 일 payload 의 sha256
    created_at        REAL NOT NULL,
    expires_at        REAL NOT NULL,      -- created_at + 10분
    state             TEXT NOT NULL,
    source_message    TEXT,               -- 이 일을 시킨 채널 요청 메시지 (있으면)
    result_ref        TEXT,               -- 실행 결과 (보낸 채널 글 · handoff 메시지 ID)
    payload           TEXT,               -- 버전 있는 JSON (파일 내용·코드 없음)
    boot              TEXT,               -- 카드를 올린 listen 프로세스
    thread_ref        TEXT,               -- 승인 전용 대화
    external_id       TEXT,               -- 카드 글
    attempts          INTEGER NOT NULL DEFAULT 0,
    decided_by        TEXT,               -- 코드를 입력한 채널 사용자
    decided_at        REAL,
    error             TEXT
);
-- 다른 사람의 요청을 받은 세션의 도구 제한 (guard.py). 사용자가 승인한 peer 요청 메시지에 표시를 붙이면
-- 그 메시지를 받은 세션 → 그 세션이 보낸 메시지 → 그 메시지를 받은 세션으로 trigger 가 따라 붙임 (Rust 경로도 같이 적용됨).
-- dispatcher 는 예외 (아래 guard_on_delivery)
CREATE TABLE IF NOT EXISTS message_guard (
    message_id      TEXT NOT NULL,
    peer            TEXT NOT NULL,      -- 원래 요청한 사람 (Slack 사용자 ID)
    PRIMARY KEY (message_id, peer)
);
-- 보낸 쪽을 확인하지 못한 메시지: stoner send --from·MCP session 인자의 발신자가 호출한 세션(CLAUDE_CODE_SESSION_ID·
-- STONER_LAUNCH_ID)과 다르거나 호출 세션을 모름. dispatcher 작업 배정 표시를 붙이지 않음 (문구만, 권한 근거 아님).
-- 여기 없는 메시지는 확인됐거나 stoner 내부가 보낸 것. Rust stoner-mcp 는 이런 송신을 Python 에 넘김
CREATE TABLE IF NOT EXISTS message_unverified_sender (
    message_id      TEXT PRIMARY KEY
);
-- handoff 승인 범위 (send --scope): 확인된 dispatcher 가 사용자 원문 ref 를 붙여 넘긴 handoff 만. scope = 'push'·'pr' 를
-- 쉼표로 (정한 순서). 받는 쪽 머리줄 아래 '승인 범위' 줄의 근거 (mailbox.scope_line, Rust mailbox.rs scope_line)
CREATE TABLE IF NOT EXISTS handoff_scope (
    message_id      TEXT PRIMARY KEY,
    scope           TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS session_guard (
    session_id      TEXT NOT NULL,
    peer            TEXT NOT NULL,
    since           REAL NOT NULL,
    PRIMARY KEY (session_id, peer)
);
-- dispatcher 세션(역할 기록과 그 다음 이어진 ID)은 표시를 받지도 넘기지도 않음. 보호 요청은 dispatcher 가 넘긴 메시지의
-- refs(`#<id>`)·reply_to 가 표시 메시지를 가리킬 때만 따라감 (guard_on_ref). 스키마가 바뀔 때만 돌아서 옛 정의를 지우고 다시 만듦
DROP TRIGGER IF EXISTS guard_on_delivery;
CREATE TRIGGER guard_on_delivery AFTER INSERT ON delivery
WHEN EXISTS (SELECT 1 FROM message_guard WHERE message_id = NEW.message_id)
 AND NEW.session_id NOT IN (SELECT session_id FROM session_role WHERE role = 'dispatcher' UNION
     SELECT a.continued_in FROM agent_session a JOIN session_role r ON r.session_id = a.session_id
     WHERE r.role = 'dispatcher' AND a.continued_in IS NOT NULL)
BEGIN
    INSERT OR IGNORE INTO session_guard (session_id, peer, since)
    SELECT NEW.session_id, peer, NEW.delivered_at FROM message_guard WHERE message_id = NEW.message_id;
END;
DROP TRIGGER IF EXISTS guard_on_send;
CREATE TRIGGER guard_on_send AFTER INSERT ON message
WHEN EXISTS (SELECT 1 FROM session_guard WHERE session_id = NEW.sender)
 AND NEW.sender NOT IN (SELECT session_id FROM session_role WHERE role = 'dispatcher' UNION
     SELECT a.continued_in FROM agent_session a JOIN session_role r ON r.session_id = a.session_id
     WHERE r.role = 'dispatcher' AND a.continued_in IS NOT NULL)
BEGIN
    INSERT OR IGNORE INTO message_guard (message_id, peer)
    SELECT NEW.id, peer FROM session_guard WHERE session_id = NEW.sender;
END;
CREATE TRIGGER IF NOT EXISTS guard_on_ref AFTER INSERT ON message
WHEN NEW.reply_to IS NOT NULL OR NEW.refs LIKE '%#%'
BEGIN
    INSERT OR IGNORE INTO message_guard (message_id, peer)
    SELECT NEW.id, g.peer FROM message_guard g WHERE g.message_id = NEW.reply_to OR g.message_id IN
        (SELECT ltrim(value, '#') FROM json_each(CASE WHEN json_valid(NEW.refs) THEN NEW.refs ELSE '[]' END));
END;
-- 발신자 값은 세션이 바꿀 수 있음 (--from·환경변수·DB 직접). 표시가 붙은 세션이 stoner 를 부르면 PreToolUse hook 이
-- guard_pending 에 남기고, 그 뒤 10초(guard.PENDING_SEC) 안에 생긴 메시지는 발신자와 상관없이 그 세션의 표시를 받음
CREATE TABLE IF NOT EXISTS guard_pending (
    session_id      TEXT PRIMARY KEY,
    at              REAL NOT NULL
);
CREATE TRIGGER IF NOT EXISTS guard_on_pending AFTER INSERT ON message
WHEN EXISTS (SELECT 1 FROM guard_pending WHERE at >= NEW.created_at - 10)
BEGIN
    INSERT OR IGNORE INTO message_guard (message_id, peer)
    SELECT NEW.id, g.peer FROM guard_pending p JOIN session_guard g ON g.session_id = p.session_id
    WHERE p.at >= NEW.created_at - 10;
END;
-- 사용자 요청 할 일표 (tasks.py). 채널 요청 한 건 = 한 줄. source_id: 사용자 채널 메시지(dispatcher 가 받은 것),
-- handoff_id: 그 요청을 넘긴 마지막 handoff. state: working|review|waiting-user|waiting-session|done|failed|declined
CREATE TABLE IF NOT EXISTS task (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id       TEXT UNIQUE,
    handoff_id      TEXT,
    channel         TEXT,
    title           TEXT NOT NULL,
    owner           TEXT,
    state           TEXT NOT NULL,
    next_step       TEXT,
    note            TEXT,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    done_at         REAL,
    manual_state_at REAL,
    title_origin    TEXT
);
CREATE INDEX IF NOT EXISTS idx_task_handoff ON task(handoff_id);
CREATE INDEX IF NOT EXISTS idx_task_owner ON task(owner, state);
-- 할 일표: 열린 것과 최근 끝난 것만 (tasks.board)
CREATE INDEX IF NOT EXISTS idx_task_state ON task(state);
CREATE INDEX IF NOT EXISTS idx_task_done ON task(done_at);
-- 사용자 응답을 기다리는 세션 (waittab.py): 권한 확인·질문 창이 뜬 때 기록, 다음 프롬프트·그 도구 실행·Stop 에 풂.
-- 풀면 cleared_at 만 남김 (답한 뒤 늦게 온 Notification 이 다시 대기로 찍지 않게). 기다리는 중 = cleared_at IS NULL.
-- mode: 탭을 어떻게 옮겼는지 (pending | cmux-move | cmux-title | herdr-title | tty-title | none), 풀 때 그대로 되돌림.
-- restore_failures: 탭 되돌리기 실패 횟수 (1~2 면 다음 hook 에서 다시 시도). tool_use_id: 권한 확인한 도구 (그 도구 실행만 풂)
CREATE TABLE IF NOT EXISTS session_wait (
    session_id      TEXT PRIMARY KEY,
    since           REAL NOT NULL,
    reason          TEXT,
    mode            TEXT,
    target          TEXT,
    origin          TEXT,
    origin_index    INTEGER,
    old_title       TEXT,
    tool_use_id     TEXT,
    cleared_at      REAL,
    restore_failures INTEGER NOT NULL DEFAULT 0,
    reply_id        TEXT
);
-- Codex PermissionRequest hook 이 받은 대기 중 명령 원문 (remote.escalate 가 화면 명령과 맞춰 봄). stoner query 로 못 읽음
CREATE TABLE IF NOT EXISTS codex_pending_command (
    session_id      TEXT NOT NULL,
    tool_key        TEXT NOT NULL,      -- waittab.tool_key (tool_use_id)
    command         TEXT NOT NULL,
    created_at      REAL NOT NULL,
    PRIMARY KEY (session_id, tool_key)
);
-- 작업 세션 탭을 마지막으로 둔 레인 (lanes.py): running | idle | done. 처음 자리 잡기·이름 표시를 한 번만 하려고 씀
CREATE TABLE IF NOT EXISTS session_lane (
    session_id      TEXT PRIMARY KEY,
    lane            TEXT NOT NULL,
    at              REAL NOT NULL
);
-- stoner 가 세션 입력창에 채널 답장을 넣은 시각 (guard.typed). 그 프롬프트를 사용자 터미널 입력으로 보지 않게 (guard.on_prompt)
CREATE TABLE IF NOT EXISTS typed_prompt (
    session_id      TEXT PRIMARY KEY,
    at              REAL NOT NULL
);
-- dispatcher 터미널에서 사용자가 직접 입력한 프롬프트 (guard.record_prompt, UserPromptSubmit hook 만 씀).
-- dispatcher 가 handoff 에 --ref '#<id>' 로 붙이면 받는 세션에 원문을 보임 (mailbox.verified_terminal_request). stoner query 로 못 읽음
CREATE TABLE IF NOT EXISTS terminal_prompt (
    id              TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL,
    text            TEXT NOT NULL,
    at              REAL NOT NULL
);
-- 할 일 배정 (assignment.py, docs/design/m1.md). 시도마다 epoch 하나. M1b 부터 task.owner 와 같이 씀(dual-write)·
-- ACK·완료·task set·회신을 지금 배정으로 막음(fencing). 끝난 행(ended_at)도 남김. 진행 중 배정은 할 일마다 하나, handoff 하나는 한 배정에만
CREATE TABLE IF NOT EXISTS assignment (
    task_id         INTEGER NOT NULL,
    epoch           INTEGER NOT NULL,
    session_id      TEXT NOT NULL,
    handoff_id      TEXT,
    assigned_at     REAL NOT NULL,
    lease_until_active_tick REAL,
    ended_at        REAL,
    reason          TEXT,
    verified_dispatcher_handoff_id TEXT,
    lease_paused_at REAL,
    PRIMARY KEY (task_id, epoch)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_assignment_handoff ON assignment(handoff_id) WHERE handoff_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_assignment_active ON assignment(task_id) WHERE ended_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_assignment_session ON assignment(session_id);  -- 할 일 줄마다 맡은 세션의 배정 (lanes.handed_over)
-- dispatcher 저널 (journal.py, docs/design/m5.md). 원본 기록(handoff·memo·grant)을 가리키는 포인터와 짧은 요약만.
-- 상태는 원본이 정하고 렌더·check 때마다 다시 읽음. 검토된(reviewed) 현재 항목은 종류·출처마다 하나. 옛 코드는 무시하고 지우지 않음
CREATE TABLE IF NOT EXISTS journal_entry (
    id              INTEGER PRIMARY KEY,
    kind            TEXT NOT NULL,      -- lesson | decision | handoff | scope
    source          TEXT NOT NULL,      -- <종류>:<ID> (handoff:ab12cd34 · memo:12 · grant:3 · note:<이름> · import:<해시>)
    summary         TEXT NOT NULL,      -- 비밀값을 가린 한 줄
    status          TEXT NOT NULL,      -- unverified | reviewed | superseded | archived
    author          TEXT,               -- 남긴 에이전트 세션 ID (터미널이면 NULL)
    created_at      REAL NOT NULL,
    reviewed_at     REAL,
    closed_at       REAL,
    supersedes_id   INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_journal_current ON journal_entry(kind, source) WHERE status = 'reviewed';
-- 승인 읽기 모델 (approval.py, docs/design/m2.md). M2a: user_run·remote_ask 를 같은 상태 어휘로 투영한 표시·감사용 그림자.
-- M2c: S9 operation_request 도 투영 (이 줄이 스키마 버전을 바꿔 기존 DB 는 한 번 다시 가져옴, origin import).
-- 이 표를 읽어 실행·응답·허용을 하는 곳은 없음 (권한은 listen 메모리와 원본 행 확인에만). 코드·명령·카드 글은 넣지 않음
CREATE TABLE IF NOT EXISTS approval (
    id              INTEGER PRIMARY KEY,
    source_kind     TEXT NOT NULL,      -- run | remote | operation | codex
    source_id       TEXT NOT NULL,      -- user_run.id | remote_ask.token (식별자일 뿐 권한 증표 아님)
    subject         TEXT,
    scope           TEXT,               -- 대상 digest
    risk            TEXT,
    requested_by    TEXT,
    created_at      REAL,
    shown_at        REAL,
    expires_at      REAL,
    state           TEXT NOT NULL,      -- requested|presented|approved|declined|expired|revoked|execution-unknown
    decided_at      REAL,
    actor_ref       TEXT,
    receipt_ref     TEXT,
    UNIQUE (source_kind, source_id)
);
CREATE TABLE IF NOT EXISTS approval_transition (
    approval_id     INTEGER NOT NULL,
    source_event_id TEXT NOT NULL,
    state           TEXT NOT NULL,
    at              REAL NOT NULL,      -- 원본 시각 (없으면 기록한 시각)
    UNIQUE (approval_id, source_event_id)
);
-- 지난 배정 세션의 늦은 회신 (assignment.hold). 전달·할 일 반영 없이 dispatcher 검토용으로만 보관 (stoner task --json held_replies).
-- 같은 원 메시지·할 일·epoch·세션·본문의 재전송은 한 건만 (본문이 다르면 각각 남김: body_hash = sha256(body))
CREATE TABLE IF NOT EXISTS held_reply (
    reply_to        TEXT NOT NULL,
    task_id         INTEGER NOT NULL,
    epoch           INTEGER NOT NULL,
    session_id      TEXT NOT NULL,
    body_hash       TEXT NOT NULL,
    body            TEXT NOT NULL,
    held_at         REAL NOT NULL,
    PRIMARY KEY (reply_to, task_id, epoch, session_id, body_hash)
);
-- dispatcher 가 `send --follow-up <할 일>` 로 맡은 세션에 붙인 후속 지시 (tasks.attach_follow_up). 새 할 일·배정·lease 없음.
-- 할 일의 후속 지시 이력이자, 받는 세션 화면의 '할 일 #N 의 후속 지시' 줄과 oprequest._taken 이 대상 할 일을 찾는 근거
CREATE TABLE IF NOT EXISTS task_followup (
    message_id      TEXT PRIMARY KEY,
    task_id         INTEGER NOT NULL,
    created_at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_followup_task ON task_followup(task_id);  -- 할 일의 후속 지시 (tasks._REPLIES)
-- M1c 활성 시간 시계 (assignment.tick). 행 하나: stoner listen 이 깨어 있던 누적 초와 마지막 표본 시각.
-- 표본 사이가 failover_sleep_gap_sec 이하일 때만 더함 (맥 절전·listen 정지·시계 되돌림은 안 셈). lease 는 이 값 기준
CREATE TABLE IF NOT EXISTS active_clock (
    id              INTEGER PRIMARY KEY CHECK (id = 1),
    active          REAL NOT NULL,
    sampled_at      REAL NOT NULL
);
-- M1c 띄우기 의도 (assignment.intend_launch). 새 세션을 띄우기 전에 (할 일, epoch) 하나에 한 줄.
-- 다시 시도할 때 이 줄을 먼저 보고 두 번 띄우지 않음. state: pending → launched | failed
CREATE TABLE IF NOT EXISTS launch_intent (
    id              TEXT PRIMARY KEY,
    task_id         INTEGER NOT NULL,
    epoch           INTEGER NOT NULL,
    state           TEXT NOT NULL,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    UNIQUE (task_id, epoch)
);
-- L4 요청 원장 (engine_contract.DbLedger). 키 (어댑터, 연산, request ID) 하나에 한 줄: 어댑터를 부르기 전에 예약
-- (receipt 가 timeout·unknown·in_flight) → 결과로 바꿈. messages: wake 의 메시지 ID JSON, fingerprint: 같은 요청인지,
-- route: M8 이 판정한 어댑터·버전·요구 능력, reflected: 우편함 반영 끝, fallback: legacy 전송을 맡은 호출자가 있음,
-- session_id·envelope: 복구할 때 같은 봉투로 이어 가려고 (설정·경로가 바뀌어도), notified: 미확정을 dispatcher 에 알림
-- fallback_owner·fallback_until·fallback_state: legacy 다음 경로를 맡은 호출자("pid:토큰")·점유 만료·상태.
-- claimed(맡음, 다음 경로 전) → sending(다음 경로 실행 직전에 자기 토큰으로 바꿈) → done(전달·계약 요청으로 넘김) ·
-- void(실행 못 함 확인 또는 만료·죽은 프로세스의 claimed 를 후임이 무효화) · unknown(실행됐을 수 있음: 다시 보내지 않음)
CREATE TABLE IF NOT EXISTS engine_receipt (
    adapter         TEXT NOT NULL,
    operation       TEXT NOT NULL,
    request_id      TEXT NOT NULL,
    receipt         TEXT NOT NULL,
    messages        TEXT NOT NULL DEFAULT '[]',
    fingerprint     TEXT,
    route           TEXT,
    reflected       INTEGER NOT NULL DEFAULT 0,
    fallback        INTEGER NOT NULL DEFAULT 0,
    session_id      TEXT,
    envelope        TEXT,
    notified        INTEGER NOT NULL DEFAULT 0,
    fallback_owner  TEXT,
    fallback_until  REAL,
    fallback_state  TEXT,
    updated_at      REAL NOT NULL,
    PRIMARY KEY (adapter, operation, request_id)
);
-- M8 이 보낼 때 판정한 수신자별 경로 (send --require·MCP require). L4 가 실행할 때 이 요구 능력으로 다시 판정하고 근거로 남김
CREATE TABLE IF NOT EXISTS engine_route (
    message_id      TEXT NOT NULL,
    session_id      TEXT NOT NULL,
    transport       TEXT,
    adapter_version TEXT,
    required        TEXT NOT NULL,
    decided_at      REAL NOT NULL,
    PRIMARY KEY (message_id, session_id)
);
-- L4 report receipt 이벤트 (중복 제거). 이벤트 ID 는 수신 세션·메시지·상태에 묶임
CREATE TABLE IF NOT EXISTS engine_event (
    adapter         TEXT NOT NULL,
    event_id        TEXT NOT NULL,
    session_id      TEXT NOT NULL,
    message_id      TEXT NOT NULL,
    state           TEXT NOT NULL,
    receipt         TEXT NOT NULL,
    at              REAL NOT NULL,
    PRIMARY KEY (adapter, event_id)
);
"""

# 기존 DB 에 없는 컬럼을 추가하는 최소 마이그레이션
MIGRATIONS = [("message", "batch_until", "REAL"), ("watchdog", "attempt_at", "REAL"),
              ("agent_session", "messaging_socket", "TEXT"), ("worktree", "is_base", "INTEGER NOT NULL DEFAULT 0"),
              ("agent_session", "waiter_token", "TEXT"), ("pull_request", "title", "TEXT"),
              ("agent_session", "title", "TEXT"), ("agent_session", "continued_in", "TEXT"),
              ("agent_session", "pid_start_id", "TEXT"),
              ("session_worktree", "worked_at", "REAL"), ("work_unit", "parent_title", "TEXT"),
              ("pull_request", "created_at", "REAL"), ("pull_request", "merged_at", "REAL"),
              ("pull_request", "github_updated_at", "REAL"),
              ("work_unit", "description", "TEXT"), ("work_unit", "description_at", "REAL"),
              ("work_unit", "todo", "INTEGER NOT NULL DEFAULT 0"), ("work_unit", "comments", "TEXT"),
              ("pull_request", "body", "TEXT"), ("pull_request", "reviews", "TEXT"), ("pull_request", "files", "TEXT"),
              ("pull_request", "details_at", "REAL"), ("agent_session", "cmux_surface", "TEXT"),
              ("inbound", "reaction", "TEXT"), ("agent_session", "waiter_until", "REAL"), ("remote_ask", "mode", "TEXT"),
              ("remote_ask", "truncated", "INTEGER NOT NULL DEFAULT 0"), ("outbound", "resolved_user", "TEXT"), ("outbound", "resolved_name", "TEXT"),
              ("remote_ask", "forwarded_at", "REAL"), ("remote_ask", "forward_msg", "TEXT"), ("remote_ask", "ask_msg", "TEXT"),
              ("remote_ask", "origin_at", "REAL"), ("memo", "kind", "TEXT"), ("memo", "source", "TEXT"),
              ("memo", "until_at", "REAL"), ("memo", "changed_at", "REAL"), ("remote_ask", "full_summary", "TEXT"),
              ("spawned_session", "closed_at", "REAL"), ("spawned_work", "closed_at", "REAL"),
              ("user_run", "tell_output", "INTEGER NOT NULL DEFAULT 1"), ("remote_ask", "command", "TEXT"),
              ("message", "tags", "TEXT"), ("message", "reply_choices", "TEXT"), ("session_wait", "reply_id", "TEXT"),
              ("session_wait", "tool_use_id", "TEXT"), ("session_wait", "cleared_at", "REAL"),
              ("session_wait", "restore_failures", "INTEGER NOT NULL DEFAULT 0"), ("remote_ask", "grant_kind", "TEXT"),
              ("message", "state_ack_at", "REAL"), ("task", "manual_state_at", "REAL"), ("task", "title_origin", "TEXT"),
              ("remote_ask", "choice_author", "TEXT"), ("remote_ask", "choice_request", "TEXT"),
              ("remote_ask", "grant_root", "TEXT"), ("remote_grant", "root", "TEXT"), ("spawned_work", "title", "TEXT"),
              ("agent_session", "turn_ended_at", "REAL"), ("session_wait", "dispatcher_wait_key", "TEXT"),
              ("session_wait", "dispatcher_wait_since", "REAL"), ("remote_ask", "worker_wait_key", "TEXT"),
              ("remote_ask", "worker_notice_channel", "TEXT"), ("remote_ask", "sent_channel", "TEXT"),
              ("user_run", "run_env", "TEXT"), ("user_run", "run_env_revision", "INTEGER"),
              ("user_run", "run_env_digest", "TEXT"), ("user_run", "run_env_pins", "TEXT"),
              ("spawned_work", "launch_expires_at", "REAL"),
              ("spawned_work", "engine", "TEXT"), ("spawned_work", "cwd", "TEXT"),
              # L4 #170 시험 설치(6e074ae)의 engine_receipt 에는 없던 열
              ("engine_receipt", "session_id", "TEXT"), ("engine_receipt", "envelope", "TEXT"),
              ("engine_receipt", "notified", "INTEGER NOT NULL DEFAULT 0"),
              ("engine_receipt", "fallback_owner", "TEXT"), ("engine_receipt", "fallback_until", "REAL"),
              ("engine_receipt", "fallback_state", "TEXT"),
              # 이 확인 창과 함께 연 대기(session_wait.tool_use_id)의 키 (waittab.tool_key) — 그 창이 아직 열려 있는지 볼 때
              ("remote_ask", "wait_key", "TEXT"), ("remote_ask", "closed_at", "REAL"),
              # dispatcher 가 올린 Codex 위험 확인창 (remote.escalate): 그 cmux 탭과 화면 확인창 본문 해시. 키는 같은 탭·같은 해시일 때만
              ("remote_ask", "escalated_surface", "TEXT"), ("remote_ask", "screen_hash", "TEXT"),
              ("remote_ask", "escalate_note", "TEXT"),
              # 확인 창을 연 세션의 작업 폴더 (dangerbrief: dispatcher 에 보이는 위험 작업 요약)
              ("remote_ask", "cwd", "TEXT"),
              # 확인 창을 띄운 하위 에이전트 (hook 입력의 agent_id). 비면 본 대화 (remote._subagent_open)
              ("remote_ask", "agent_id", "TEXT"),
              # 사람이 직접 남긴 메모의 경로 (memo.HUMAN_ORIGINS: top·terminal·channel). 비면 근거 없음 → 미리알림에 안 보냄
              ("memo", "origin", "TEXT"),
              # origin 을 붙인 때의 본문 해시 (memo.body_hash). 다른 경로가 본문을 바꾸면 달라져 사람 근거가 사라짐
              ("memo", "origin_hash", "TEXT"), ("reminder_create", "list_name", "TEXT NOT NULL DEFAULT ''"),
              ("inbound", "peer", "INTEGER NOT NULL DEFAULT 0"),
              ("relay_message", "sealed", "INTEGER NOT NULL DEFAULT 0"),
              # Do not backfill from the pre-review dispatcher_handoff_id, which did not verify the original task link.
              ("assignment", "verified_dispatcher_handoff_id", "TEXT"),
              # 할 일이 waiting-user 인 동안 lease 를 멈춘 시각 (assignment.sync). 멈춘 동안 lease_until_active_tick 은 NULL
              ("assignment", "lease_paused_at", "REAL"),
              # 1: 에이전트가 대화를 보고 사용자를 위해 남긴 메모 (top 의 사용자 메모)
              ("memo", "for_user", "INTEGER NOT NULL DEFAULT 0"),
              # 텔레그램 보기 답을 그 Claude 턴을 연 handoff 에만 묶음 (remote._choice_origin)
              ("agent_session", "choice_turn_request", "TEXT"), ("spawned_work", "handoff_id", "TEXT"),
              # 작업 세션을 띄운 도구 (launchcheck: 안 떴으면 cmux 로 한 번 다시). 비면 확인하지 않음
              ("spawned_work", "launcher", "TEXT"),
              # 기동 옵션 (herdr_resume.options: 엔진·모델·추론 강도·권한 확인 생략). herdr 서버가 다시 켜질 때 같은 옵션으로 되살림
              ("spawned_work", "options", "TEXT"),
              ("agent_session", "claude_stop_pending", "INTEGER NOT NULL DEFAULT 0"),
              # 처음 실제 작업(파일 수정·커밋 등)을 본 시각 (hook.did_work) → 직접 연 세션의 할 일 줄 (tasks.add_direct)
              ("agent_session", "work_at", "REAL")]
# 이미 있는 표에 열을 더하면 CREATE TABLE 만 고쳐서는 기존 DB 에 안 생김 (IF NOT EXISTS) → 여기에도 꼭 넣을 것
# 마이그레이션으로 생기는 열에 거는 인덱스는 열을 더한 뒤에 만듦 (SCHEMA 에 두면 옛 표에서 열이 없어 실패)
POST_MIGRATION = (
    "CREATE INDEX IF NOT EXISTS engine_receipt_session ON engine_receipt (session_id)",
    "CREATE INDEX IF NOT EXISTS idx_session_worktree_worked ON session_worktree(worked_at) WHERE worked_at IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_handoff_ack ON message(state_ack_at) WHERE kind='handoff' AND state_ack_at IS NOT NULL",
)
# SCHEMA·MIGRATIONS 가 바뀌면 값도 바뀌어서 다음 connect 때 테이블·컬럼을 다시 맞춤 (따로 올릴 필요 없음)
SCHEMA_VERSION = zlib.crc32((SCHEMA + repr(MIGRATIONS) + repr(POST_MIGRATION)).encode()) & 0x7FFFFFFF


def _owner() -> str:
    import getpass
    return getpass.getuser()


def _host() -> str:
    import socket
    return socket.gethostname()


HOME_MARKER = ".stoner-home"


def stoner_home() -> Path:
    """stoner 설치·데이터를 모두 두는 폴더 (기본 ~/.stoner). venv/·data/·src(소스 링크) 가 들어감.
    STONER_HOME 으로 다른 곳에 설치했으면 hook 처럼 환경변수 없이 도는 프로세스도 같은 곳을 쓰게
    실행 환경(…/venv)의 상위 폴더 표시 파일로 찾음."""
    if os.environ.get("STONER_HOME"):
        return Path(os.environ["STONER_HOME"]).expanduser()
    import sys
    parent = Path(sys.prefix).parent
    if (parent / HOME_MARKER).exists():
        return parent
    from stoner.distribution import brew_data_path
    return brew_data_path("STONER_HOME") or _default_stoner_home(Path.home())


def _default_stoner_home(home: Path) -> Path:
    return home / ".stoner"


def _legacy_data_dir(home: Path) -> Path:
    return home / ".local/share/stoner"


def legacy_data_dir() -> Path:
    return _legacy_data_dir(Path.home())


class RealDBInTest(RuntimeError):
    """테스트 중에 실제 사용자 데이터 폴더의 DB 를 열려고 함 (격리 fixture 가 빠진 테스트·probe)."""


def real_home() -> Path:
    """HOME 환경 변수와 무관한 이 사용자의 실제 홈 (테스트가 HOME 을 바꿔도 그대로)."""
    import pwd
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def _in_test() -> bool:
    """pytest 안(또는 pytest 가 띄운 하위 프로세스)인지. 운영 프로세스는 pytest 를 import 하지 않음."""
    import sys
    return bool(os.environ.get("PYTEST_CURRENT_TEST")) or "_pytest" in sys.modules


def real_data_dirs() -> list[Path]:
    """격리 없이 열면 실제 사용자 데이터가 되는 폴더: 실제 홈의 기본·예전 위치와, 설치 표시 파일로 찾은 설치 폴더.
    경로 계산은 stoner_home·legacy_data_dir 와 같은 함수를 실제 홈으로 부름."""
    import sys
    home = real_home()
    dirs = [_default_stoner_home(home), _legacy_data_dir(home)]
    installed = Path(sys.prefix).parent
    if (installed / HOME_MARKER).exists():
        dirs.append(installed)
    return dirs


def refuse_real_db_in_tests(path: Path) -> None:
    """테스트 중에 실제 데이터 폴더 안의 DB 를 열려 하면 RealDBInTest. 2026-12 사고: probe 테스트가 conftest 의
    격리 fixture 없이 돌아 실제 DB 의 설정을 덮음. 심볼릭 링크·상대 경로도 실제 위치로 풀어 비교."""
    if not _in_test():
        return
    target = Path(os.path.realpath(path))
    for d in real_data_dirs():
        if target.is_relative_to(os.path.realpath(d)) or Path(path).is_relative_to(d):
            raise RealDBInTest(f"refusing to open the real stoner DB during tests: {path} "
                               "(isolate STONER_DB, STONER_HOME and HOME, e.g. the tests/conftest.py fixture)")


def data_dir() -> Path:
    """DB·report·로그·캐시·설정 백업. 예전 위치(~/.local/share/stoner)에만 데이터가 있으면 setup 이 옮기기 전까지 그곳을 씀
    (옮기기 전에 새 코드의 hook 이 빈 DB 를 새로 만들어 버리면 옮길 때 충돌하므로)."""
    new = stoner_home() / "data"
    if not new.exists() and legacy_data_dir().is_dir():
        return legacy_data_dir()
    return new


def db_path() -> Path:
    from stoner.distribution import brew_data_path
    return Path(os.environ.get("STONER_DB") or brew_data_path("STONER_DB") or data_dir() / "stoner.db")


def approvals_trusted() -> bool:
    """이 DB 의 행을 사용자 승인의 근거로 믿어도 되는지. 지금은 늘 False.
    작업 세션(특히 Codex workspace-write 의 writable_roots 에 ~/.stoner 가 든 경우)이 DB 파일에 직접 쓸 수 있어서,
    행 하나로 '같은 종류 허용'(remote_grant)을 만들거나 늘리고, 자리 비움 hook 이 기다리는 요청에 답(remote_ask.answer)을
    적어 allow 를 받아 낼 수 있음. 그래서 DB 행을 근거로 allow 를 내는 두 길 — '같은 종류 허용'(grant.enabled)과
    Codex 자리 비움의 채널 답 결정(remote.handle_hook) — 은 이 값이 True 일 때만 켬. 작업 세션이 고칠 수 없는
    승인 저장소와 hook 실행 경계가 생기면 그것을 확인해 True 를 돌려주게 바꿈. 설정값도 같은 DB 에 있어 설정으로는 켜지 않음."""
    return False


def backup(path: Path) -> None:
    """에이전트 설정을 고치기 전 사본을 데이터 폴더 backups/ 에 남김 (설정 폴더에 .bak 파일을 흩뿌리지 않으려고).
    <이름>.orig 는 stoner 가 처음 고치기 전 원본이라 덮어쓰지 않고, <이름>.last 는 바로 전 상태."""
    if not path.is_file():
        return
    import shutil
    home = Path.home()
    name = str(path.relative_to(home) if path.is_relative_to(home) else path.name).replace("/", "__")
    folder = db_path().parent / "backups"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not (folder / f"{name}.orig").exists():
        shutil.copy2(path, folder / f"{name}.orig")
    shutil.copy2(path, folder / f"{name}.last")


# 이 코드(store.py)를 받은 시각. 스키마 버전이 CRC 라 크기로 신구를 못 가리므로, user_version 을 쓴 코드의 이 값을
# 설정 schema_code_time 에 같이 남겨 더 옛 코드가 버전을 되돌리지 않게 함 (규격: docs/spec/stale-v1.md)
CODE_TIME = os.stat(__file__).st_mtime
SCHEMA_CODE_TIME = "schema_code_time"


def _newer_code_owns_schema(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute("SELECT value FROM setting WHERE key = ?", (SCHEMA_CODE_TIME,)).fetchone()
    except sqlite3.OperationalError:  # 표가 아직 없음 (새 DB)
        return False
    try:
        return bool(row) and float(row[0]) > CODE_TIME + 1
    except ValueError:
        return False


def secure_data_dir() -> int:
    """데이터 폴더(DB 폴더)를 사용자 전용으로: 폴더·파일의 group·other 권한을 뺌 (실행 비트는 유지). 좁힌 항목 수.
    채널로 주고받은 메시지 본문·설정이 DB 에 있음 (보안 #21)."""
    root = db_path().parent
    n = 0
    for dirpath, _dirs, files in os.walk(root):
        for p in [dirpath] + [os.path.join(dirpath, f) for f in files]:
            st = os.lstat(p)
            if not os.path.islink(p) and st.st_mode & 0o077:
                os.chmod(p, st.st_mode & 0o7700)
                n += 1
    return n


def _enable_wal(conn: sqlite3.Connection, timeout: float = 3) -> None:
    """옛 형식(rollback journal) DB 를 두 프로세스가 같이 열면 WAL 전환이 교착 회피로 busy_timeout 을 안 기다리고
    바로 locked 를 냄. 이미 WAL 이면 바로 끝남."""
    import time
    deadline = time.monotonic() + timeout
    while True:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) or time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def _backfill_inbound_peer(conn: sqlite3.Connection) -> None:
    """Recover peer provenance for older routed rows from the wrapper added at approval."""
    from stoner.ingress import _PEER_HEAD
    from stoner.peer import legacy_approved_body
    rows = conn.execute(
        "SELECT i.channel, i.external_id, i.author_name, i.author_id, i.text, m.body "
        "FROM inbound i JOIN message m ON m.id = i.message_id "
        "WHERE i.status = 'routed' AND i.forwarded = 0 AND m.sender = 'external:' || i.channel "
        "AND (instr(m.body, ?) = 1 OR instr(m.body, ?) = 1)",
        _PEER_HEAD,
    ).fetchall()
    # The inbound row holds the original text. A user quoting the wrapper would have it in that text, too.
    conn.executemany(
        "UPDATE inbound SET peer = 1 WHERE channel = ? AND external_id = ?",
        [(channel, ext) for channel, ext, name, uid, raw, body in rows if legacy_approved_body(name, uid, raw, body)],
    )


def _backfill_launch_expiry(conn: sqlite3.Connection) -> None:
    """launch_expires_at 이 생기기 전에 기록된 Codex 기동: 아직 남은 예약(codex_launch)의 만료 시각을 기동 기록에 옮김
    (스키마 올리기 트랜잭션 안, 여러 번 해도 같음). 업그레이드 전에 예약이 이미 지워진 기동은 옮길 값이 없음 →
    assignment._launching 이 spawned_at + CODEX_LAUNCH_TTL 을 기동 기한으로 봄."""
    conn.execute("UPDATE spawned_work AS w SET launch_expires_at = COALESCE(w.launch_expires_at, c.expires_at), "
                 "engine = COALESCE(w.engine, 'codex'), cwd = COALESCE(w.cwd, c.cwd) "
                 "FROM codex_launch AS c WHERE c.launch_id = w.session_id")


def _backfill_assignments(conn: sqlite3.Connection) -> None:
    """M1a 그림자 배정 채우기 (assignment.backfill). 그림자일 뿐이라 실패해도 스키마 올리기·hook 은 막지 않음
    (다음 스키마 변경 때 다시 시도)."""
    from stoner import assignment
    conn.execute("SAVEPOINT assignment_backfill")
    try:
        assignment.backfill(conn)
    except Exception:  # noqa: BLE001 — shadow data must never block connect
        conn.execute("ROLLBACK TO assignment_backfill")
    conn.execute("RELEASE assignment_backfill")


def _restore_engine_receipts(conn: sqlite3.Connection) -> None:
    """L4 시험판(6e074ae) receipt 에 없던 session_id·envelope 를 검증 가능한 근거로 채움 (engine_contract.restore_receipts).
    못 채운 줄은 그대로 두고, 실행 때 그 세션의 계약 전송을 막음. 실패해도 connect 는 막지 않음 (그 경우도 실행 때 막힘)."""
    from stoner import engine_contract
    conn.execute("SAVEPOINT engine_receipt_restore")
    try:
        engine_contract.restore_receipts(conn)
    except Exception:  # noqa: BLE001 — unrestored rows are blocked at run time instead
        conn.execute("ROLLBACK TO engine_receipt_restore")
    conn.execute("RELEASE engine_receipt_restore")


def _import_approvals(conn: sqlite3.Connection) -> None:
    """승인 읽기 모델 가져오기 (approval.sync, M2a run·remote + M2c operation). 원본 ID 마다 한 번, 다시 돌려도 같음.
    그림자라 실패해도 막지 않음. origin 이 import 라 M2c 누락률(caught_by_sync)에 세지 않음."""
    from stoner import approval
    conn.execute("SAVEPOINT approval_import")
    try:
        approval.sync(conn, time.time(), origin="import")
    except Exception:  # noqa: BLE001 — shadow data must never block connect
        conn.execute("ROLLBACK TO approval_import")
    conn.execute("RELEASE approval_import")


def connect_readonly(*, timeout: float) -> sqlite3.Connection:
    path = db_path().absolute()
    refuse_real_db_in_tests(path)
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=timeout)


def connect(own_schema: bool = False, *, timeout: float = 3) -> sqlite3.Connection:
    """own_schema: stoner update·setup 이 지금 코드를 기준으로 스키마를 다시 맞출 때 (더 새 코드 기록이 있어도).
    그때와 스키마가 바뀔 때 데이터 폴더 권한도 좁힘 (hook 이 자주 열어서 매번은 안 함).
    timeout: 잠금 대기 상한(초). 그림자 기록처럼 늦으면 건너뛰는 편이 나은 곳은 짧게 줌."""
    path = db_path()
    refuse_real_db_in_tests(path)  # 폴더·파일을 만들기 전에
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists():  # SQLite 는 -wal·-shm 을 DB 파일과 같은 권한으로 만듦
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
    if own_schema:
        secure_data_dir()
    # 여러 에이전트 hook 이 동시에 쓰므로 WAL + busy_timeout
    conn = sqlite3.connect(path, timeout=timeout)
    _enable_wal(conn, timeout)
    # 스키마가 지난번과 같으면 테이블 생성·마이그레이션 확인을 건너뜀 (hook 이 자주 열기 때문)
    if conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
        # update 전부터 떠 있는 옛 프로세스: 새 코드가 맞춘 스키마를 그대로 씀 (표·열 추가만 하므로 옛 코드도 읽고 쓸 수 있음).
        # 버전을 되돌리면 Rust hook·MCP 가 계속 Python 으로 넘기고, 새 Python 이 다시 올리는 일이 반복됨
        if not own_schema and _newer_code_owns_schema(conn):
            return conn
        if not own_schema:
            secure_data_dir()
        # 여러 프로세스가 같이 올려도 열 추가·backfill 이 한 번씩만 되게 쓰기 잠금 안에서 함 (executescript 는 끝에 commit 안 함)
        conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
        for table, column, ctype in MIGRATIONS:
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            if column not in cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ctype}")
                if (table, column) == ("inbound", "peer"):
                    _backfill_inbound_peer(conn)
        for statement in POST_MIGRATION:
            conn.execute(statement)
        _backfill_launch_expiry(conn)
        _backfill_assignments(conn)
        _restore_engine_receipts(conn)
        _import_approvals(conn)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.execute("INSERT INTO setting (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (SCHEMA_CODE_TIME, repr(CODE_TIME)))
        conn.commit()
    # M6: 이 코드가 DB 를 처음 연 때부터 계측 (스키마가 그대로인 기존 DB 도, 첫 관측과 별개).
    # hook 이 자주 열어서 기본 키 한 줄만 보고, 표시가 없을 때만 health 를 불러옴
    try:
        started = conn.execute("SELECT 1 FROM setting WHERE key = 'health_v1_started'").fetchone()
    except sqlite3.Error:
        started = True
    if not started:
        from stoner import health
        health.ensure_started(conn, time.time())
    return conn


CODEX_LAUNCH_TTL = 3600


def reserve_codex_launch(conn, launch_id: str, cwd: str, now: float) -> None:
    # After sleep the trust dialog may still be open. Keep the row for unstarted's next
    # screen check, without extending the deadline or allowing an expired claim here.
    conn.execute(
        "DELETE FROM codex_launch WHERE expires_at < ? AND (expires_at <= 0 OR NOT EXISTS ("
        "SELECT 1 FROM spawned_work w WHERE w.session_id=codex_launch.launch_id AND w.closed_at IS NULL "
        "AND w.engine='codex' AND (EXISTS (SELECT 1 FROM assignment a WHERE a.handoff_id=w.handoff_id "
        "AND a.session_id=w.session_id AND a.ended_at IS NULL) OR EXISTS (SELECT 1 FROM assignment_launch_attempt "
        "WHERE launch_id=w.session_id))))", (now,))
    conn.execute("INSERT INTO codex_launch VALUES (?, ?, ?)", (launch_id, str(Path(cwd).resolve()), now + CODEX_LAUNCH_TTL))


def claim_codex_launch(conn, launch_id: str, session_id: str, cwd: str, now: float) -> bool:
    """예약 ID 를 실제 Codex 세션 ID 로 이음. 이었으면 True."""
    from stoner import assignment, lease_failover
    if launch_id == session_id:
        return False
    assignment.begin(conn)
    reserved = conn.execute(
        "SELECT 1 FROM codex_launch l WHERE launch_id = ? AND cwd = ? AND expires_at >= ? "
        # An earlier trust prompt may have extended a reservation before the handoff ended.
        "AND NOT EXISTS (SELECT 1 FROM spawned_work w JOIN assignment a ON a.handoff_id=w.handoff_id "
        "WHERE w.session_id=l.launch_id AND (a.ended_at IS NOT NULL OR a.session_id<>l.launch_id))",
        (launch_id, str(Path(cwd).resolve()), now),
    ).fetchone()
    if not reserved or lease_failover.claim_replacement(conn, launch_id, session_id, cwd, "codex", now) is False:
        return False
    conn.execute("DELETE FROM codex_launch WHERE launch_id = ?", (launch_id,))
    # Codex has no launch-time name option and auto-titles every worker from the same generic prompt,
    # so the handoff title stoner gave the launch names both the placeholder and the native thread.
    title = conn.execute("SELECT title FROM spawned_work WHERE session_id = ?", (launch_id,)).fetchone()
    title = title[0] if title else None
    conn.execute(
        "INSERT INTO agent_session (session_id, agent, started_at, last_seen_at, ended_at, continued_in, title) "
        "VALUES (?, 'codex', ?, ?, ?, ?, ?)",
        (launch_id, now, now, now, session_id, title),
    )
    if title:
        conn.execute("UPDATE agent_session SET title = ? WHERE session_id = ?", (title, session_id))
    conn.execute("UPDATE message SET to_value = ? WHERE to_type = 'session' AND to_value = ?", (session_id, launch_id))
    conn.execute("UPDATE session_role SET session_id = ? WHERE session_id = ?", (session_id, launch_id))
    conn.execute("UPDATE spawned_session SET session_id = ? WHERE session_id = ?", (session_id, launch_id))
    conn.execute("UPDATE spawned_work SET session_id = ? WHERE session_id = ?", (session_id, launch_id))
    conn.execute("UPDATE task SET owner = ? WHERE owner = ?", (session_id, launch_id))
    return True


def session_exists(conn: sqlite3.Connection, session_id: str) -> bool:
    return conn.execute("SELECT 1 FROM agent_session WHERE session_id = ?", (session_id,)).fetchone() is not None


def session_state(conn, session_id: str) -> tuple | None:
    """(ended_at, pid, continued_in). 기록 없으면 None."""
    return conn.execute("SELECT ended_at, pid, continued_in FROM agent_session WHERE session_id = ?",
                        (session_id,)).fetchone()


def revive_session(conn, session_id: str, pid: int | None) -> None:
    conn.execute("UPDATE agent_session SET ended_at = NULL, pid = COALESCE(?, pid), "
                 "pid_start_id = COALESCE(?, pid_start_id) WHERE session_id = ?",
                 (pid, _session_process_start(pid), session_id))


def reopen_continued(conn, session_id: str, pid: int | None) -> None:
    """다른 세션으로 이어졌다고 합친 옛 ID 를 사용자가 다시 열어 쓰면 연결을 끊고 살림.
    이미 새 세션으로 옮긴 기록(worktree·PR·메시지)은 그대로 둠."""
    conn.execute("UPDATE agent_session SET continued_in = NULL, ended_at = NULL, pid = COALESCE(?, pid), "
                 "pid_start_id = COALESCE(?, pid_start_id) WHERE session_id = ?",
                 (pid, _session_process_start(pid), session_id))


def set_terminal_env(conn, session_id: str, env_stack: list[str], cmux_surface: str | None) -> None:
    """세션이 도는 터미널 기록(env_stack·cmux_surface)을 지금 값으로. cmux 밖이면 cmux_surface 를 비움."""
    conn.execute("UPDATE agent_session SET env_stack = ?1, cmux_surface = ?2 WHERE session_id = ?3 "
                 "AND (env_stack IS NOT ?1 OR cmux_surface IS NOT ?2)",
                 (">".join(env_stack), cmux_surface, session_id))


def session_in_herdr(conn, session_id: str) -> bool:
    row = conn.execute("SELECT env_stack FROM agent_session WHERE session_id = ?", (session_id,)).fetchone()
    return bool(row and (row[0] or "").split(">")[-1] == "herdr")


def _session_process_start(pid: int | None) -> str | None:
    from stoner.proc import start_id

    # NULL on a recorded PID means the row predates process verification.
    # An empty value records a failed probe and must never take the legacy path.
    return (start_id(pid) or "") if pid else None


def insert_session(conn, session_id, agent, version, env_stack, cwd, pid, now) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO agent_session "
        "(session_id, agent, agent_version, env_stack, start_cwd, pid, pid_start_id, owner, host, started_at, last_seen_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (session_id, agent, version, ">".join(env_stack), cwd, pid, _session_process_start(pid), _owner(), _host(), now, now),
    )


def touch_session(conn, session_id, now, prompt=False, ended=False, socket_path=None, cmux_surface=None,
                  turn_end=False) -> None:
    """turn_end: 턴이 끝남 (Stop·SessionEnd) → turn_ended_at. 턴 시작은 last_prompt_at (lanes.py 가 둘을 비교)."""
    conn.execute(
        "UPDATE agent_session SET last_seen_at = ?, "
        "last_prompt_at = CASE WHEN ? THEN ? ELSE last_prompt_at END, "
        "ended_at = CASE WHEN ? THEN ? ELSE ended_at END, "
        "turn_ended_at = CASE WHEN ? THEN ? ELSE turn_ended_at END, "
        "messaging_socket = COALESCE(?, messaging_socket), "
        "cmux_surface = COALESCE(?, cmux_surface) WHERE session_id = ?",
        (now, prompt, now, ended, now, turn_end, now, socket_path, cmux_surface, session_id),
    )


def merge_session(conn, old: str, new: str, when: float) -> bool:
    """같은 대화가 새 세션 ID 로 이어졌을 때 옛 세션의 기록을 새 세션으로 합침. 새 세션이 아직 기록 전이면 False.
    옛 세션 행은 continued_in 만 남긴 채 종료로 둠. herdr 가 pane 을 옛 ID 로 알고 있고,
    옛 ID 로 오는 메시지도 새 세션으로 보내야 해서 연결 정보로 씀."""
    if not session_exists(conn, new):
        return False
    conn.execute(
        "INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, touches, worked_at) "
        "SELECT ?, worktree_path, first_seen_at, last_seen_at, touches, worked_at FROM session_worktree WHERE session_id = ? "
        "ON CONFLICT(session_id, worktree_path) DO UPDATE SET "
        "first_seen_at = MIN(first_seen_at, excluded.first_seen_at), "
        "last_seen_at = MAX(last_seen_at, excluded.last_seen_at), touches = touches + excluded.touches, "
        "worked_at = NULLIF(MAX(COALESCE(worked_at, 0), COALESCE(excluded.worked_at, 0)), 0)", (new, old))
    conn.execute("INSERT OR IGNORE INTO session_guard (session_id, peer, since) "
                 "SELECT ?, peer, since FROM session_guard WHERE session_id = ?", (new, old))
    for table in ("session_pr", "delivery"):  # 새 세션에 같은 행이 이미 있으면 옮기지 않고 아래에서 지움
        conn.execute(f"UPDATE OR IGNORE {table} SET session_id = ? WHERE session_id = ?", (new, old))
    for table in ("session_worktree", "session_pr", "delivery"):
        conn.execute(f"DELETE FROM {table} WHERE session_id = ?", (old,))
    # --to new 로 띄운 기록도 이어진 세션으로 (안 옮기면 /clear 등으로 ID 가 바뀐 작업 세션은 stoner close 가 못 닫음)
    conn.execute("UPDATE OR IGNORE spawned_work SET session_id = ? WHERE session_id = ?", (new, old))
    move_dispatcher_records(conn, old, new)
    conn.execute("UPDATE message SET sender = ? WHERE sender = ?", (new, old))
    conn.execute("UPDATE message SET to_value = ? WHERE to_type = 'session' AND to_value = ?", (new, old))
    conn.execute("UPDATE task SET owner = ? WHERE owner = ?", (new, old))
    conn.execute(
        "UPDATE agent_session AS n SET started_at = MIN(n.started_at, o.started_at), "
        "last_prompt_at = NULLIF(MAX(COALESCE(n.last_prompt_at, 0), COALESCE(o.last_prompt_at, 0)), 0), "
        "work_at = COALESCE(o.work_at, n.work_at), "
        "title = COALESCE(n.title, o.title) FROM agent_session AS o WHERE o.session_id = ? AND n.session_id = ?",
        (old, new))
    conn.execute("UPDATE agent_session SET continued_in = ?, ended_at = COALESCE(ended_at, ?) WHERE session_id = ?",
                 (new, when, old))
    return True


DISPATCHER_TABLES = ("session_role", "spawned_session")


def move_dispatcher_records(conn, old: str, new: str) -> int:
    """역할(session_role)·디스패처로 띄운 기록(spawned_session)을 이어진 세션 ID 로.
    안 옮기면 이어진 dispatcher 를 dispatcher 로 못 알아봄 (guard·확인 창 전달·할 일표)."""
    return sum(conn.execute(f"UPDATE OR IGNORE {table} SET session_id = ? WHERE session_id = ?", (new, old)).rowcount
               for table in DISPATCHER_TABLES)


def fix_continued_dispatcher_records(conn) -> int:
    """merge_session 이 역할·띄운 기록을 옮기기 전에 합쳐진 세션의 기록을 지금 이어지는 세션 ID 로 (옮긴 행 수).
    한 번 옮기면 다음부터는 할 일 없음."""
    n = 0
    for table in DISPATCHER_TABLES:
        rows = conn.execute(f"SELECT t.session_id FROM {table} t CROSS JOIN agent_session a ON a.session_id = t.session_id "
                            "WHERE a.continued_in IS NOT NULL").fetchall()
        for (old,) in rows:
            new = resolve_session(conn, old)
            if new != old:
                n += move_dispatcher_records(conn, old, new)
    return n


SESSION_PREFIX_MIN = 8


def expand_session(conn, ref: str) -> str:
    """세션 ID 앞부분(8자 이상)을 기록된 전체 세션 ID 로 풂. 정확히 있는 ID·맞는 게 없는 값은 그대로.
    여러 세션과 맞으면 ValueError (어느 세션인지 모르는 채 저장하면 아무도 못 받음)."""
    if len(ref) < SESSION_PREFIX_MIN or session_exists(conn, ref):
        return ref
    rows = conn.execute("SELECT session_id FROM agent_session WHERE substr(session_id, 1, ?) = ? ORDER BY session_id LIMIT 2",
                        (len(ref), ref)).fetchall()
    if len(rows) > 1:
        candidates = ", ".join(row[0] for row in rows)
        raise ValueError(f"session prefix {ref} matches several sessions (e.g. {candidates}) — use the full session ID")
    return rows[0][0] if rows else ref


def resolve_session(conn, session_id: str) -> str:
    """합쳐진 옛 세션 ID 면 지금 이어지는 세션 ID 로 바꿈."""
    seen = {session_id}
    while True:
        row = conn.execute("SELECT continued_in FROM agent_session WHERE session_id = ?", (session_id,)).fetchone()
        if not row or not row[0] or row[0] in seen:
            return session_id
        session_id = row[0]
        seen.add(session_id)


def session_chain(conn, session_id: str) -> list[str]:
    """session_id 부터 continued_in 을 끝까지 따라간 ID 들 (resolve_session 의 경로 전체, native hook.rs CHAIN 과 같음)."""
    chain = [session_id]
    while len(chain) < 65:
        row = conn.execute("SELECT continued_in FROM agent_session WHERE session_id = ?", (chain[-1],)).fetchone()
        if not row or not row[0] or row[0] in chain:
            break
        chain.append(row[0])
    return chain


def touch_worktrees(conn, session_id, paths, now, worked=()) -> None:
    """worked: paths 중 실제로 작업한 worktree (hook.work_paths). 나머지는 참고로만 본 것이라 worked_at 을 안 바꿈."""
    worked = {str(p) for p in worked}
    conn.executemany(
        "INSERT INTO session_worktree (session_id, worktree_path, first_seen_at, last_seen_at, worked_at) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(session_id, worktree_path) DO UPDATE SET last_seen_at = excluded.last_seen_at, "
        "touches = touches + 1, worked_at = COALESCE(excluded.worked_at, worked_at)",
        [(session_id, str(p), now, now, now if str(p) in worked else None) for p in paths],
    )


def _alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def live_ids(conn, live) -> dict[str, int]:
    """프로세스 기준 살아 있는 세션 ID → pid (live: agents.live_sessions 결과). 다른 세션으로 이어진 옛 ID(continued_in)는
    이어받은 세션 ID 로 바꿈: 백그라운드로 옮긴 뒤에도 옛 대화창 프로세스가 옛 ID 로 남아 있는 경우가 있음.
    이어받은 세션의 프로세스도 살아 있으면 그 pid 를 씀."""
    ids: dict[str, int] = {}
    for sid, pid in live.pids.items():
        current = resolve_session(conn, sid)
        if current == sid or current not in ids:
            ids[current] = pid
    return ids


def is_live(live, ids: dict[str, int], agent: str, session_id: str, ended: float | None, pid: int | None) -> bool:
    """live 목록을 만든 에이전트는 목록에 있는지만 봄 (오래 쉬어도 활성, 종료 기록이 있어도 프로세스가 있으면 활성).
    목록을 못 만든 에이전트는 기존 방식(종료 기록 없음 + 기록된 pid 생존)."""
    if agent in live.agents:
        return session_id in ids
    return ended is None and _alive(pid)


def reconcile_sessions(conn, live, now: float) -> dict[str, int]:
    """sync 때 live 목록을 DB 종료 기록에 반영. 목록에 있는데 종료로 남은 세션은 되살리고(pid 도 갱신),
    목록에 없는데 살아 있는 것으로 남은 세션은 종료 처리. 다른 세션으로 합쳐진 옛 세션은 건드리지 않음."""
    if not live.agents:
        return {}
    pids = live_ids(conn, live)
    counts = {"session_revived": 0, "session_ended": 0}
    marks = ",".join("?" * len(live.agents))
    rows = conn.execute(f"SELECT session_id, ended_at, pid FROM agent_session WHERE continued_in IS NULL "
                        f"AND agent IN ({marks})", sorted(live.agents)).fetchall()
    for sid, ended, pid in rows:
        if sid in pids and (ended is not None or pid != pids[sid]):
            # A liveness sighting doesn't bind a process to an agent hook.
            conn.execute("UPDATE agent_session SET ended_at = NULL, pid = ?, "
                         "pid_start_id = CASE WHEN pid IS ? THEN pid_start_id ELSE '' END WHERE session_id = ?",
                         (pids[sid], pids[sid], sid))
            counts["session_revived"] += ended is not None
        elif sid not in pids and ended is None:
            conn.execute("UPDATE agent_session SET ended_at = ? WHERE session_id = ?", (now, sid))
            counts["session_ended"] += 1
    # 목록에서 잠시 빠져도 PID 가 미상이거나 프로세스가 남아 있으면 관리 워커의 cmux 복귀 기록을 보존한다.
    # PID 생존은 삭제를 미루는 데만 쓰고 탭 소유 확인에는 쓰지 않는다.
    waits = conn.execute(
        "SELECT w.session_id, s.pid, w.mode = 'cmux-move' AND w.target IS NOT NULL "
        "AND b.session_id IS NOT NULL AND b.closed_at IS NULL FROM session_wait w "
        "JOIN agent_session s USING (session_id) LEFT JOIN spawned_work b USING (session_id) "
        "WHERE s.ended_at IS NOT NULL",
    ).fetchall()
    conn.executemany("DELETE FROM session_wait WHERE session_id = ?",
                     [(sid,) for sid, pid, moved_worker in waits if not moved_worker or (pid and not _alive(pid))])
    conn.execute("DELETE FROM session_wait WHERE cleared_at < ?", (now - 86400,))
    return {k: v for k, v in counts.items() if v}


PROTECT_HOURS = 24


def worktree_usage(now: float | None = None, live=None) -> tuple[dict[str, float], dict[str, list[tuple]]]:
    """(worktree → 마지막 사용 시각, worktree → 지금 그 worktree 에서 작업 중인 세션 목록). DB 가 없으면 빈 값.
    작업 중 = 살아 있는 세션이 PROTECT_HOURS 안에 그 worktree 에서 실제로 작업함(worked_at).
    참고만 한 worktree 나, 오래전에 작업하고 그대로 떠 있는 세션은 정리를 막지 않음.
    (Codex 는 대화들이 데몬 pid 하나를 같이 써서 pid 만으로는 계속 살아 있는 것으로 보임)
    live: agents.live_sessions() 결과. 없으면 여기서 구함."""
    import time
    if not db_path().exists():
        return {}, {}
    now = now or time.time()
    if live is None:
        from stoner import agents
        live = agents.live_sessions()
    conn = connect()
    rows = conn.execute(
        "SELECT w.worktree_path, w.last_seen_at, w.worked_at, s.session_id, s.agent, s.agent_version, s.env_stack, "
        "s.pid, s.ended_at FROM session_worktree w JOIN agent_session s USING (session_id)"
    ).fetchall()
    ids = live_ids(conn, live)
    conn.close()
    last: dict[str, float] = {}
    used: dict[str, list[tuple]] = {}
    for path, seen, worked, sid, agent, version, env, pid, ended in rows:
        last[path] = max(last.get(path, 0), seen)
        if worked and worked >= now - PROTECT_HOURS * 3600 and is_live(live, ids, agent, sid, ended, pid):
            used.setdefault(path, []).append((sid, agent, version, env))
    return last, used


# 설정한 root 가 없을 때 쓰는 흔한 작업 폴더 이름. 없으면 홈 폴더 (setup 은 세션 기록으로 먼저 추정함: setup.guess_root)
COMMON_ROOTS = ("~/code", "~/src", "~/Projects", "~/projects", "~/workspace", "~/dev", "~/Developer", "~/repos",
                "~/git", "~/PycharmProjects", "~/IdeaProjects")


def default_root() -> Path:
    for d in COMMON_ROOTS:
        if Path(d).expanduser().is_dir():
            return Path(d).expanduser()
    return Path.home()


def work_root() -> str:
    """worktree 를 찾을 작업 폴더. STONER_ROOT > 설정 root(stoner setup) > 흔한 작업 폴더 > 홈."""
    root = os.environ.get("STONER_ROOT")
    if not root and db_path().exists():
        conn = connect()
        try:
            root = get_setting(conn, "root", "")
        finally:
            conn.close()
    return str(Path(root).expanduser() if root else default_root())


def get_setting(conn: sqlite3.Connection, key: str, default: str) -> str:
    row = conn.execute("SELECT value FROM setting WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO setting (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (key, value))


# 셸 명령으로 실행하는 설정. 사람이 확인한 값의 sha256 을 <키>_approved 에 두고, 실행 직전에 지금 값과 맞는지 봄 (보안 #24).
# 같은 사용자 권한이면 해시도 고칠 수 있어서 완전히 막지는 못하고, 설정값만 바꾸는 주입을 막음
APPROVED_COMMANDS = ("dispatcher_command", "summarizer", "run_ai_explain", "run_explain_command", "doctor_command")
APPROVAL_INIT = "command_approval_init"


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def approve_setting(conn: sqlite3.Connection, key: str) -> None:
    """지금 값을 승인함. 사람이 직접 하는 경로(setup·channel link 의 코드 틀, 터미널의 config set·approve)에서만 부름.
    <키>_approval_id 는 승인할 때마다 새 값 (같은 값을 다시 승인해도 바뀜): 승인에 묶인 것(M4 일회 예외)이 세대를 비교함.
    <키>_approved_at: 승인한 시각 (lease_failover 가 '켜기 전에 끝난 배정'을 가르는 기준, #265)."""
    set_setting(conn, f"{key}_approved", _digest(get_setting(conn, key, "")))
    set_setting(conn, f"{key}_approval_id", secrets.token_hex(8))
    set_setting(conn, f"{key}_approved_at", repr(time.time()))


def init_approvals(conn: sqlite3.Connection) -> None:
    """한 번만: 이 확인이 생기기 전부터 있던 값은 승인한 것으로 봄 (업데이트 뒤 dispatcher 가 멈추지 않게).
    config set 은 새 값을 쓰기 전에 불러서, 그 새 값이 여기에 묻어가지 않게 함."""
    if not get_setting(conn, APPROVAL_INIT, ""):
        with conn:
            for k in APPROVED_COMMANDS:
                if get_setting(conn, k, "") and not get_setting(conn, f"{k}_approved", ""):
                    approve_setting(conn, k)
            set_setting(conn, APPROVAL_INIT, "1")


def command_approved(conn: sqlite3.Connection, key: str, value: str) -> bool:
    init_approvals(conn)
    return hmac.compare_digest(get_setting(conn, f"{key}_approved", ""), _digest(value))


def command_approved_view(conn: sqlite3.Connection, key: str, value: str) -> bool:
    """command_approved 와 같은 답을 쓰기 없이 (config get 표시용, #176 리뷰 2). 아직 init_approvals 전이면
    그것이 승인으로 옮길 값(APPROVED_COMMANDS 의 지금 값)을 승인된 것으로 봄 — 실제 이전은 쓰는 경로에서만."""
    stored = get_setting(conn, f"{key}_approved", "")
    if not get_setting(conn, APPROVAL_INIT, "") and key in APPROVED_COMMANDS and not stored:
        current = get_setting(conn, key, "")
        if current:
            stored = _digest(current)
    return hmac.compare_digest(stored, _digest(value))
